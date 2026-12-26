"""Explicit isolated segment checks. Never attach to a listening session."""
import tkinter as tk
from tkinter import ttk,messagebox
from types import SimpleNamespace as NS
import queue,threading,zlib
import sequence_replay
from diagnostics import log

def audition_plan(route,seg):
    base,mask,ranges,axes=route.bank.first
    def packet(node):
        if not node:return route.bank.first
        hold=next(s for s in route.segments if s.src==s.dst==node)
        hz=list(axes)
        if getattr(route,'whole',False):
            for ch in base.order:
                if mask>>ch&1:hz[ch]=[t[0] for t in hold.buf.tone_rows[ch]]
        else:hz[route.bank.spec['ch']]=[t[0] for t in route.nodes[node]]
        return hold.buf,mask,ranges,hz
    first=packet(seg.src)
    if not seg.sweep:return first
    last=packet(seg.dst)
    return NS(first=first,final=last,segments=(first[0],seg.buf,last[0]),restore=False,
              frames=seg.frames,period=route.bank.spec['period'],steps=(seg.sweep,),rate=base.rate)

# Spectrum spcm_core regs.py: enhanced status, trigger comparator (EXT0).
ENHANCED_STATUS=200900
TRIGGER_COMPARATOR=0x40000000

def hardware_plan(p):
    if not isinstance(p,tuple):return p
    # A static test starts on zero DAC codes, never on the selected waveform.
    import ctypes as c
    from generator import allocate
    data,mask,spans,axes=p
    width=len(data.order)
    n=len(data)//width
    zero=allocate(n,mask,data.rate,sum(1<<i for i in data.order))
    if zero.order!=data.order or c.sizeof(zero)!=c.sizeof(data):raise ValueError('试播通道不匹配')
    zero.wave_crc=zlib.crc32(zero)
    return NS(first=(zero,mask,spans,axes),final=p,segments=(zero,data,data),
              restore=False,frames=n,period=n,steps=(n,),rate=data.rate)

class PulseTest:
    def __init__(self,probe=False):
        self.probe=probe
        self.detail=''
        self.rearm=threading.Event()
        self.clear=threading.Event()

    def watch(self,player,plan,position,read,stop,notify):
        import atom_input as ai
        import time
        sq=sequence_replay
        io=player.io
        threshold=read(ai.EXT_LEVEL)
        retry=0.
        seen=set()
        error=''
        previous=None
        gap=0.
        report=0.
        log.info('EXT0_MON probe=%s threshold_mV=%d',self.probe,threshold)
        for reg in (40110,40120):
            try:log.info('EXT0_MON reg=%d raw=%d',reg,read(reg))
            except (KeyError,RuntimeError) as exc:log.warning('EXT0_MON reg=%d unavailable %s',reg,exc)
        prev=[None,None]
        edges=[0,0]
        shots=0
        phase='armed'
        last=None
        next_report=0.
        deadline=0.
        def set_step(i,value):
            io.put(sq.STEP+i,value)
        hold=sq.step(0,0)
        final=sq.step(0 if plan.restore else 2,2)
        arm=sq.step(0,1)|(ai.ON_TRIGGER<<32)
        # The setup FORCE starts only the isolated waiting step.
        if stop.is_set():return
        set_step(0,arm)
        while not stop.is_set():
            now=time.monotonic()
            pos=position()
            if self.clear.is_set():
                self.clear.clear()
                edges=[0,0];shots=0;last=None;seen.clear();gap=0.;previous=None;report=0.
            if phase=='armed' and pos in (1,2):
                shots+=1
                phase='moving'
                player.active_packet=player.confirmed=None
                deadline=now+1+(plan.frames+plan.period)/plan.rate
            if phase=='moving' and pos==2:
                phase='final'
                player.active_packet=plan.final
                player.confirmed=(plan.final,0)
            if phase=='final' and self.rearm.is_set() and pos==2:
                self.rearm.clear()
                if stop.is_set():return
                set_step(0,hold)
                set_step(2,hold)
                phase='reset'
                deadline=now+1+plan.period/plan.rate
                player.active_packet=player.confirmed=None
            if phase=='reset' and pos==0:
                if stop.is_set():return
                set_step(2,final)
                player.active_packet=plan.first
                player.confirmed=(plan.first,0)
                set_step(0,arm)
                phase='armed'
            if pos not in {'armed':(0,), 'moving':(1,), 'final':(2,), 'reset':(2,)}[phase]:
                raise RuntimeError(f'硬件试播步骤异常 {pos}')
            if phase in ('moving','reset') and now>deadline:raise RuntimeError('硬件试播步骤切换超时')
            x=bool(read(ai.ASYNCIO)&1)
            ext=None
            raw='—'
            if now>=retry:
                try:
                    value=read(ENHANCED_STATUS)&0xffffffff
                    raw=f'0x{value:08X}'
                    ext=bool(value&TRIGGER_COMPARATOR)
                    if error:log.info('EXT0_MON read recovered')
                    error=''
                    seen.add(ext)
                except (KeyError,RuntimeError) as exc:
                    if not error:log.warning('EXT0_MON reg=200900 read failed %s',exc)
                    error=str(exc) or type(exc).__name__
                    retry=now+1
            if previous is not None:gap=max(gap,1000*(now-previous))
            previous=now
            for i,v in enumerate((x,ext)):
                if v and prev[i] is False:edges[i]+=1
                prev[i]=v
            snapshot=('inputs',phase,x,ext,*edges,shots,threshold)
            changed=last is None or phase!=last[1]
            if changed or now>=report or (snapshot!=last and now>=next_report):
                levels='低和高' if len(seen)==2 else '仅高' if True in seen else '仅低' if seen else '无'
                self.detail=f'200900  {raw} · 已采到 {levels} · 最大轮询间隔 {gap:.2f} ms'
                if error:self.detail+=' · 读取失败 '+error[:60]
                if changed or now>=report:
                    log.info('EXT0_MON phase=%s step=%s shots=%d edges=%d %s',phase,pos,shots,edges[1],self.detail)
                    report=now+1

                notify(snapshot);last=snapshot;next_report=now+.04
            time.sleep(.0005)

def run(player,index,p,fire,cancel,notify,pulse_test=None):
    buffers=(p[0],) if isinstance(p,tuple) else p.segments
    for buf in buffers:
        if zlib.crc32(buf)!=buf.wave_crc:raise ValueError('波形校验失败，请重新生成')
    if cancel.is_set():return
    if pulse_test is not None:
        plan=hardware_plan(p)
        if pulse_test.probe:
            if not isinstance(p,tuple):raise ValueError('自检仅使用 S0 的采样配置')
            zero,_,ranges,axes=plan.first
            plan.first=plan.final=(zero,0,ranges,axes)
            plan.segments=(zero,zero,zero)
        sequence_replay.run(player,index,plan,fire,cancel,notify,pulse_test=pulse_test)
    elif isinstance(p,tuple):
        try:
            player.play(index,p,cancel)
            notify('loop')
            cancel.wait()
        finally:
            if player.owned or player.running:player.stop()
    else:sequence_replay.run(player,index,p,fire,cancel,notify)

def available(a):
    m,d=a.move,a.directed
    items={}
    if m.bank and m.bank.spec==m.spec():
        items[0]=('初始静态',m.bank.first)
        if m.plan and m.snapshot()==m.key:items[1]=('重排列 · 虚拟装载',m.plan)
        if d.route and d.route.bank is m.bank and d.key==d.signature():
            for s in d.route.segments:items[s.index]=(s.label,audition_plan(d.route,s))
    elif a.arr.packet:items[0]=('初始静态',a.arr.upload_file())
    if not items:raise ValueError('请先生成静态波形或加载搬运库')
    return items

def open_dialog(owner):
    a=owner.app
    def guard():
        if (a.busy or a.closing or a.player.running or a.player.owned or a.move.working or a.move.active
            or a.directed.working or a.inspect_tab.busy or a.inspect_tab.floating or a.uniform.cameras.scanning):
            raise ValueError('请先停止输出、监听及相机任务，等待计算完成并收回浮窗')
    try:guard();items=available(a)
    except Exception as exc:return a.tell(str(exc),True)
    top=tk.Toplevel(a.root);top.title('分段试播 · 软件与硬件')
    top.transient(a.root);top.grab_set()
    box=ttk.Frame(top,padding=16);box.pack()
    mode=tk.StringVar(value='software')
    modes=ttk.Frame(box);modes.pack(fill='x',pady=(0,10))
    radios=[]
    for label,value in [('软件试播','software'),('硬件试播 · EXT0 上升沿','hardware'),('EXT0 自检 · 输出禁用','probe')]:
        radio=ttk.Radiobutton(modes,text=label,variable=mode,value=value,command=lambda:refresh())
        radio.pack(side='left',padx=(0,16));radios.append(radio)
    items.setdefault(1,('重排列 · 虚拟装载',None))
    keys=sorted(items)
    pick=ttk.Combobox(box,state='readonly',width=54,values=[f'S{k}   {name}' for k,(name,p) in items.items()])
    pick.pack(fill='x')
    last=getattr(owner,'last_segment',0)
    pick.current(keys.index(last) if last in keys else 0)
    note=ttk.Label(box,wraplength=540,justify='left');note.pack(anchor='w',pady=10)
    inputs=ttk.LabelFrame(box,text='外部输入 · 只读监测',padding=10)
    settings=ttk.Frame(inputs);settings.pack(fill='x')
    ttk.Label(settings,text='EXT0 上升沿  ·  ').pack(side='left')
    actual=ttk.Label(settings,text='SDK 默认');actual.pack(side='left')
    rows=[]
    for title in ('X0 · 仅监测','EXT0 · 比较器'):
        line=ttk.Frame(inputs);line.pack(fill='x',pady=(8,0))
        ttk.Label(line,text=title,width=16).pack(side='left')
        lamp=ttk.Label(line,text='—',width=13);lamp.pack(side='left')
        count=ttk.Label(line,text='观测上升沿  —');count.pack(side='left')
        rows.append((lamp,count))
    line=ttk.Frame(inputs);line.pack(fill='x',pady=8)
    accepted=ttk.Label(line,text='EXT0 已触发  —',foreground='#075b83');accepted.pack(side='left')
    clear=ttk.Button(line,text='计数清零',state='disabled',command=lambda:pulse.clear.set())
    clear.pack(side='right')
    detail=ttk.Label(inputs,wraplength=510)
    detail.pack(anchor='w')
    ttk.Label(inputs,wraplength=510,text='EXT0 显示比较器位，恒低或不可读不能排除触发。短脉冲可能漏采。每次就绪仅统计一次离开等待步骤。').pack(anchor='w')
    state=ttk.Label(box,text='尚未输出',wraplength=520);state.pack(anchor='w',pady=6)
    bar=ttk.Frame(box);bar.pack(fill='x',pady=8)
    events=queue.Queue()
    active=closing=False
    pulse=None
    def hardware():return mode.get()!='software'
    def probe():return mode.get()=='probe'
    def describe(p):
        if probe():return '自检使用 S0 采样配置，全部模拟输出禁用，三段均为零码。就绪后给 EXT0 上升沿。'
        static=isinstance(p,tuple)
        data,mask,spans,_=p if static else p.first
        buf=data if static else p.segments[1]
        if hardware():
            action=('先输出零码，收到 EXT0 后循环所选静态段' if static else
                    '先输出起点，收到 EXT0 后执行一次并保持终点')
        else:action='立即循环所选段' if static else '先保持起点，点击「执行一次」后保持终点'
        if not static and hasattr(p,'moves'):
            mode='EXT0 上升沿' if hardware() else '点击「执行一次」'
            mode_text='先输出初始阵列，'+mode+('后重排列一次并恢复初态' if p.restore else '后仅保持目标阵列，重新等待会切回初态')
            if hasattr(p,'trial'):mode_text+=' · '+p.trial['arm']+' · '+p.trial['phase']
            action=mode_text+f'。虚拟装载 {len(p.moves)+len(p.drop)}，保留 {len(p.moves)}，释放 {len(p.drop)}'
        ranges='   '.join(f'CH{i} ±{v} mV' for i,v in enumerate(spans) if mask>>i&1)
        return f'{action}。' + ('' if not static and hasattr(p,'moves') else '保持至停止。') + f'\n{ranges}\n内存波形   CRC {buf.wave_crc:08X}   {len(buf)//len(buf.order)*1e6/buf.rate:g} µs'
    def finish_lookup():
        if not top.winfo_exists():return
        if a.move.working:
            top.after(30,finish_lookup);return
        controls(False)
        try:
            if not a.move.plan or a.move.key!=a.move.snapshot():raise ValueError(a.move.note['text'])
            items[1]=available(a)[1]
            refresh()
        except Exception as exc:
            begin.state(['disabled'])
            note.config(text='S1 计算失败，请返回一维重排列设置核对参数。')
            state.config(text=str(exc))
    def refresh(*_):
        if probe():pick.current(keys.index(0))
        pick.config(state='disabled' if probe() else 'readonly')
        detail.config(text='')
        if hardware():inputs.pack(fill='x',before=state)
        else:inputs.pack_forget()
        trigger.config(text=('重新等待 EXT0' if probe() or (keys[pick.current()]==1 and getattr(items[1][1],'restore',True)) else '返回并重新等待') if hardware() else '执行一次')
        begin.config(text='上传并等待 EXT0…' if hardware() else '上传并试播…')
        state.config(text='尚未输出')
        accepted.config(text='EXT0 已触发  —')
        actual.config(text='SDK 默认')
        for lamp,count in rows:
            lamp.config(text='—',foreground='#555555');count.config(text='观测上升沿  —')
        k=keys[pick.current()]
        begin.state(['disabled'])
        if k==1:
            m=a.move
            try:
                if not m.bank or m.bank.spec!=m.spec():
                    raise ValueError('请先在「一维重排列设置」预计算或载入匹配的移动库。')
                m.sync()
                if not m.occupied:raise ValueError('请先在「一维重排列设置」点选上排装载位置或点击「随机装载」。')
                if not m.plan or m.key!=m.snapshot():
                    if active:raise ValueError('装载已改变，请重新选择 S1。')
                    note.config(text='正在按重排列页的虚拟装载查表合成 S1，不启动板卡…')
                    m.build()
                    controls(True);halt.state(['disabled'])
                    top.after(30,finish_lookup)
                    return
                items[1]=available(a)[1]
            except Exception as exc:
                note.config(text=str(exc));return
        note.config(text=describe(items[k][1]))
        if not active:begin.state(['!disabled'])
    def controls(running):
        pick.config(state='disabled' if running or probe() else 'readonly')
        for widget in [*radios,begin]:widget.state(['disabled' if running else '!disabled'])
        halt.state(['!disabled' if running else 'disabled'])
        trigger.state(['disabled']);clear.state(['disabled'])
    def stop():
        if active:
            a.stop();state.config(text='正在停止…')
            for widget in (trigger,clear,halt):widget.state(['disabled'])
    def close(*_):
        nonlocal closing
        closing=True
        if active:stop()
        else:top.destroy()
    def poll():
        nonlocal active
        while not events.empty():
            e=events.get()
            if isinstance(e,Exception) or e=='done':
                active=False
                controls(False)
                for lamp,_ in rows:lamp.config(text='停止监测',foreground='#555555')
                if closing or a.closing or isinstance(e,Exception):top.destroy()
                else:state.config(text='已停止输出，可重新试播')
                a.check_finish()
                if isinstance(e,Exception) and not a.closing:messagebox.showerror('试播失败，请核查输出',str(e))
                return
            if a.cancel.is_set():continue
            if isinstance(e,tuple):
                _,phase,x,ext,nx,ne,shots,threshold=e
                detail.config(text=pulse.detail)
                actual.config(text=f'回读 {threshold} mV')
                for (lamp,count),high,n in zip(rows,(x,ext),(nx,ne)):
                    lamp.config(text='不可读' if high is None else '高电平' if high else '低电平',
                                foreground='#087245' if high else '#555555')
                    count.config(text='观测上升沿  '+('—' if high is None else str(n)))
                accepted.config(text=f'EXT0 已触发  {shots} 次')
                clear.state(['!disabled'])
                trigger.state(['!disabled' if phase=='final' and not pulse.rearm.is_set() else 'disabled'])
                if pulse.probe and phase=='final':
                    state.config(text='自检通过 · 已到步骤 2，模拟输出仍禁用')
                    continue
                state.config(text={'armed':'已就绪 · 等待 EXT0 上升沿','moving':'已触发 · 正在过渡',
                                   'final':'已触发 · 重排列结束，已恢复初态' if keys[pick.current()]==1 and items[1][1].restore else '已触发 · 保持所选静态段或过渡终点','reset':'正在返回等待段'}[phase])
            else:
                if e=='initial':trigger.state(['!disabled'])
                state.config(text={'initial':'保持起点，等待软件指令','moving':'正在过渡','loop':'循环输出中','final':'重排列结束，已恢复初态' if keys[pick.current()]==1 and items[1][1].restore else '保持终点，等待停止'}.get(e,e))
        a.root.after(30,poll)
    def execute():
        if not active or a.cancel.is_set():return
        if pulse is not None:
            if not pulse.probe and (keys[pick.current()]!=1 or not items[1][1].restore) and not messagebox.askokcancel('返回并重新等待','将直接切回起点或零码，可能产生输出跳变。确认后等待下一次 EXT0 上升沿。',parent=top,default='cancel'):return
            if not active or a.cancel.is_set():return
            pulse.rearm.set()
        else:fire.set()
        trigger.state(['disabled'])
    fire=threading.Event()
    def start():
        nonlocal active,pulse
        if active:return
        k=keys[pick.current()]
        name,p=items[k]
        if p is None:return
        device=a.device.get()
        pulse=PulseTest(probe()) if hardware() else None
        info=('X0 仅监测，EXT0 按 SDK 默认上升沿触发。请先停止外部脉冲，等就绪再发。' if pulse else '不使用 X0 或 EXT0。')
        if not messagebox.askokcancel('确认试播输出',f'{device}\nS{k} {name}\n{describe(p)}\n{info}\n首次验证请断开功放并接示波器。',parent=top,default='cancel'):return
        try:
            guard()
            current=available(a)[k][1]
            if device!=a.device.get() or describe(current)!=describe(p) or (k and current is not p and
                any(x is not y for x,y in zip(current.segments if hasattr(current,'segments') else current[:1],
                                              p.segments if hasattr(p,'segments') else p[:1]))):
                raise ValueError('设备或波形已改变，请重新选择')
            player,index,cancel=a.check_claim(dict(wave=False,prepare=False,output=False,link=False,camera_test=False))
        except Exception as exc:state.config(text=str(exc));return
        active=True
        detail.config(text='')
        fire.clear();controls(True)
        accepted.config(text='EXT0 已触发  —')
        for lamp,count in rows:
            lamp.config(text='—');count.config(text='观测上升沿  —')
        a.arr.epoch=getattr(a.arr,'epoch',0)+1;a.arr.playing_editor=None
        a.current_source='EXT0 自检 · 输出禁用' if pulse and pulse.probe else f'分段试播 S{k} {name}'
        a.board.config(text=a.current_source+' · '+device)
        state.config(text='正在上传…')
        def worker():
            try:run(player,index,p,fire,cancel,events.put,pulse)
            except Exception as exc:events.put(exc)
            else:events.put('done')
        threading.Thread(target=worker,daemon=True).start();poll()
    begin=ttk.Button(bar,command=start)
    trigger=ttk.Button(bar,state='disabled',command=execute)
    halt=ttk.Button(bar,text='停止输出',state='disabled',command=stop)
    for b in (begin,trigger,halt,ttk.Button(bar,text='停止并关闭',command=close)):b.pack(side='left',padx=4)
    pick.bind('<<ComboboxSelected>>',refresh);refresh()
    top.protocol('WM_DELETE_WINDOW',close);top.bind('<Escape>',close)
    return top
