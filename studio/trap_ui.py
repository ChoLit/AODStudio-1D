import tkinter as tk
from tkinter import ttk,messagebox
from threading import Thread
from queue import Queue
from trap_feedback import run,project_calibration
from diagnostics import log
from calibration_history import mark
import coefficient_editor

def controls(win,b):
    def field(label,name,default,width):
        ttk.Label(b,text=label).pack(side='left')
        var=tk.StringVar(value=default)
        setattr(win,name,var)
        ttk.Entry(b,textvariable=var,width=width).pack(side='left',padx=(2,7))
    field('自动迭代   轮数','loops','20',4)
    field('PI 阈值','switch','0.02',5)
    field('Ki','ki','0.25',5)
    field('等待 s','settle','0.15',5)
    win.flip=tk.BooleanVar()
    win.target=tk.StringVar(value='相机等强度')
    win.profile_name=tk.StringVar()
    ttk.Combobox(win.target_bar,textvariable=win.target,values=['相机等强度','按系数修正'],state='readonly',width=12).pack(side='left')
    ttk.Label(win.target_bar,text='  系数表 ').pack(side='left')
    win.profile_box=ttk.Combobox(win.target_bar,textvariable=win.profile_name,state='readonly',width=22)
    win.profile_box.pack(side='left')
    def select_profile(event=None):
        name=win.profile_name.get()
        win.calibration=win.profiles[name]
        win.target.set('按系数修正')
        win.note.config(text='已选 '+name+'，下次分析或迭代生效。'+('尚无原子光移复测，仅供试验。' if '1.asc' in name else ''))
        log.info('CALIBRATION profile=%s',name)
    def use(data):
        win.profiles=dict(data['profiles'])
        win.profile_box.config(values=list(win.profiles))
        win.profile_name.set(data['selected'])
        win.calibration=win.profiles[data['selected']]
        for name,key in [('switch','ratio_switch'),('ki','ki_fine'),('loops','loop'),('settle','pause_awg')]:
            getattr(win,name).set(data[key])
        win.options['alpha'].set(data['alpha'])
        win.flip.set(data['flip'])
        win.target.set('按系数修正' if data['corrected'] else '相机等强度')
        for k,v in data.get('camera',{}).items():
            if k in ('ms','frames','interval','bits','channel','method','radius','norm'):win.options[k].set(v)
            elif k=='auto_exposure':win.auto_exp.set(v)
    def capture():
        data=coefficient_editor.config(win)
        camera={k:v.get() for k,v in win.options.items() if k not in ('dll','source','alpha')}
        camera['auto_exposure']=win.auto_exp.get()
        return project_calibration(dict(data,profiles=dict(win.profiles),selected=win.profile_name.get(),camera=camera))
    win.capture_profile=capture
    win.load_profile=use
    win.select_profile=select_profile
    use(win.page.calibration_state)
    win.profile_box.bind('<<ComboboxSelected>>',select_profile)
    ttk.Button(win.target_bar,text='编辑 / 导入导出系数…',command=lambda:coefficient_editor.edit(win)).pack(side='left',padx=3)
    win.target.trace_add('write',lambda *_:win.clear())
    ttk.Checkbutton(b,text='低频在下/右',variable=win.flip).pack(side='left')
    ttk.Button(b,text='TrapControl 自动迭代',command=lambda:start(win)).pack(side='left',padx=4)
    win.halt=ttk.Button(b,text='中止并恢复  Esc',state='disabled')
    win.halt.pack(side='left')
    ttk.Label(b,text='  3×3 积分，保持初始绝对峰值').pack(side='left')

def start(win):
    if win.busy:return
    page=win.page
    try:
        d=win.settings()
        d.update(loops=int(win.loops.get()),switch=float(win.switch.get()),ki=float(win.ki.get()),
            settle=float(win.settle.get()),flip=win.flip.get(),fct=win.calibration if win.target.get()=='按系数修正' else None,method='TrapControl 3x3',
            norm='保持初始绝对峰值',legacy=False,frames=3,interval=0)
        if d['source']=='图像文件':raise ValueError('静态文件不能用于闭环，请选相机或模拟')
        sim=d['source']=='模拟'
        cfg=page.config_data()
        ch=int(d['channel'][-1])
        if not cfg['channels'][ch]['enabled']:raise ValueError('请启用所选通道')
        if sim:
            for e,a in zip(page.editors,cfg['channels']):
                if a['enabled']:e.read()
        else:
            if not page.packet or getattr(page,'playing_editor',None)!=cfg:
                raise ValueError('请先生成并播放与当前配置一致的静态阵列')
            from trap_feedback import factors,Feedback
            factors(page.packet[3][ch],d['fct'])
            Feedback(d['alpha'],d['switch'],d['ki'])
            if len(page.packet[3][ch])<2 or min(float(row[1]) for row in cfg['channels'][ch]['points'])<=0:
                raise ValueError('请选择各行振幅均大于零的多音通道')
            if not 1<=d['loops']<=200 or not .05<=d['settle']<=2:raise ValueError('轮数 1–200，等待 0.05–2 s')
            if not messagebox.askokcancel('开始实机自动迭代',
                f"将停止全部输出采背景，随后重新播放并循环更新 {d['channel']}。每次上传所有通道会短暂停止。"
                f"\n曝光 {'自动' if d['auto_exposure'] else str(d['ms'])+' ms'}，{d['loops']} 轮，低频在{'下' if d['flip'] else '上'}，目标 {win.target.get()}。系数表 {win.profile_name.get() if d['fct'] else '未使用'}。"
                "\n结束时播放最佳实测配置。本窗口 Esc 中止并恢复原波形。主界面 Esc 或设备异常会停止全部输出。",parent=win):return
        player,index,cancel=page.claim_loop(sim)
    except Exception as exc:win.error(exc);return
    win.busy=True
    win.frame=None;win.reset()
    win.tabs.select(win.history)
    before=page.packet
    def abort():
        win.halt.config(state='disabled')
        win.note.config(text='正在中止，等待当前操作结束…')
        cancel.set()
    win.halt.config(state='normal',command=abort)
    win.note.config(text='正在启动 TrapControl…')
    win.halt.focus_set()
    locked=[]
    def lock(parent):
        for child in parent.winfo_children():
            if isinstance(child,tk.Toplevel):continue
            if isinstance(child,(ttk.Button,ttk.Entry,ttk.Checkbutton,ttk.Radiobutton,ttk.Spinbox)) and child!=win.halt:
                if not child.instate(['disabled']):locked.append(child);child.state(['disabled'])
            else:lock(child)
    lock(win)
    lock(page.master)
    q=Queue(maxsize=2)
    def worker():
        try:
            best=run(cfg,d,player,index,cancel,lambda kind,arg:q.put((kind,arg)))
            q.put(('done',best))
        except Exception as exc:
            if cancel.is_set() and str(exc)=='已取消':
                q.put(('cancelled',None));return
            log.exception('TRAP stopped')
            if not sim:
                try:player.stop()
                except Exception as e:exc=e
            q.put(('error',str(exc)))
    def restore():
        try:
            if not sim:
                player.stop()
                if page.hard_stop.is_set():raise RuntimeError('已停止全部输出')
                player.play(index,before,page.hard_stop)
            q.put(('restored',None))
        except Exception as exc:
            log.exception('TRAP restore failed')
            q.put(('error','恢复未确认，请检查板卡：'+str(exc)))
    def show(data):
        result,frame=data
        win.frame=frame;win.input=d
        win.result=result;win.original=result['original'];win.ch=ch
        win.top=max(1,max(frame[2]))
        win.ends=[]
        if result['iteration']==1:win.view=(0,0,*frame[:2])
        win.record=win.history.add(result,None)
        win.tabs.select(win.history)
        win.table.delete(*win.table.get_children())
        avg=sum(v[4] for v in result['values'])/len(result['values'])
        for i,(x,y,bg,s,t) in enumerate(result['values']):
            old=float(win.original['channels'][ch]['points'][i][1]);new=result['new_DAC'][i]
            win.table.insert('','end',values=(i+1,f"{result['actual_Hz'][i]/1e6:.7f}",f'{x},{y}',f'{bg:.1f}',f'{s:.1f}',f'{100*t/avg:.2f}',f'{old:.3f}',f'{new:.3f}',f'{100*(new/old-1):+.2f}'))
        win.draw()
        win.note.config(text=f"{d['source']}  第 {result['iteration']} / {d['loops']} 轮   {result['mode']}   相机 {result['raw_cv']:.3%}    目标 {result['cv']:.3%}    最优 {result['best_cv']:.3%} @ 第 {result['best_iter']} 轮")
    def poll():
        if q.empty():win.after(45,poll);return
        kind,val=q.get()
        if kind in ('status','round','exposure'):
            try:
                if kind=='status':win.note.config(text=val)
                elif kind=='exposure':win.options['ms'].set(str(val));d['ms']=val
                else:show(val)
            except Exception:
                log.exception('TRAP display error')
                page.stop_all()
            win.after(15,poll);return
        if kind in ('cancelled','done') and cancel.is_set() and not page.hard_stop.is_set():
            win.halt.config(state='disabled')
            win.note.config(text='正在恢复迭代前的波形…')
            Thread(target=restore,daemon=False).start()
            return win.after(20,poll)
        win.busy=False
        for item in locked:
            if item.winfo_exists():item.state(['!disabled'])
        win.halt.config(state='disabled')
        win.apply_button.config(state='disabled')
        if kind=='restored' and not page.hard_stop.is_set():
            text='已中止模拟。' if sim else '已中止，正在播放迭代前的原波形。'
            log.info('TRAP %s',text)
            win.note.config(text=text)
            page.finish_loop(sim,cfg,restored=True)
        elif kind=='done' and not cancel.is_set():
            cv,n,editor=val
            if not sim:
                page.best_real=(cv,n,dict(editor,calibration=win.capture_profile()))
            text=f"完成 {d['loops']} 轮。最佳实测 {cv:.3%}，第 {n} 轮。"+('模拟未改动阵列。' if sim else '已应用并播放。点“保存最佳阵列”供下次载入。')
            mark(page,page.measurements[-d['loops']+n-1],'模拟最优' if sim else '最佳已播放')
            log.info('TRAP %s',text)
            win.note.config(text=text)
            page.finish_loop(sim,editor)
        else:
            win.error(val if kind=='error' else '已停止全部输出')
            page.finish_loop(sim,None)
    Thread(target=worker,daemon=False).start()
    poll()

