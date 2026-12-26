import os, time, zlib
from diagnostics import begin, log
logfile=begin()
import tkinter as tk
from plot_view import Plot,Series,Raster,Heat
from tkinter import ttk, filedialog, messagebox
from dataclasses import asdict
import json, sys, threading, queue
from generator import *
from spectrum import discover_cards,card_label,MODEL,Player, STATUS, READY, TRIGGERED, RATE
from static_page import StaticPage
from calibration_history import uploaded

COLORS=['#004b99','#b54d00','#007044','#752590']
root=tk.Tk()
root.withdraw()
import native_lib,studio_config
root.title('AOD Studio 1.21.0 - 一维重排列 - Spectrum M4i.6622-x8')
from pathlib import Path
app_dir=Path(__file__).resolve().parent
if (app_dir/'AODStudio.ico').exists():
    root.iconbitmap(default=str(app_dir/'AODStudio.ico'))
def manual():
    path=app_dir/'操作说明.html'
    if not path.is_file():
        messagebox.showerror('找不到操作说明',f'请将「操作说明.html」放回 AODStudio.exe 所在目录。\n{app_dir}',parent=root)
        return
    try:
        os.startfile(str(path))
    except OSError as exc:
        messagebox.showerror('无法打开操作说明',f'请用浏览器打开以下文件。\n{path}\n{exc}',parent=root)
menu=tk.Menu(root)
help_menu=tk.Menu(menu,tearoff=False)
help_menu.add_command(label='操作说明与补丁升级',command=manual)
help_menu.add_command(label='关于 AOD Studio',command=lambda:messagebox.showinfo('关于 AOD Studio','AOD Studio 1.21.0  ·  Windows x64\n一维重排列工作台\n© 2026 Hao Lab @ GSCAEP\n第三方组件权利归各自权利人所有。',parent=root))
menu.add_cascade(label='帮助',menu=help_menu)
root.config(menu=menu)
root.geometry(f'1150x{min(835,max(690,root.winfo_screenheight()-85))}');root.minsize(1010,690)
style=ttk.Style()
if 'winnative' in style.theme_names():style.theme_use('winnative')
log.info('Tk=%s theme=%s',root.tk.call('info','patchlevel'),style.theme_use())
root.report_callback_exception=lambda *exc: log.error('Tk callback',exc_info=exc)
def strip(title='',pad=10,parent=root,**kw):
    w=ttk.LabelFrame(parent,text=title,padding=(6,5)) if title else ttk.Frame(parent)
    w.pack(fill='x',padx=pad,**kw)
    return w
def label(p,t,**kw):return ttk.Label(p,text=t,**kw)
def button(p,t,fn):return ttk.Button(p,text=t,command=fn)
def open_log():
    os.startfile(str(logfile.parent))

player=Player()
cancel=threading.Event()
results=queue.Queue()
busy=closing=False
preview=None
preview_key=preview_crc=None
timer=None
quick_revision=0
def tell(text,error=False):
    history.add(text,error)
    status.config(text=text,foreground='#a00000' if error else 'SystemWindowText')
def dirty(*_):
    global timer,quick_revision
    quick_revision+=1
    if timer:root.after_cancel(timer)
    timer=root.after(170,refresh) if book.select()==str(quick) else None
    if player.running and not busy:tell('编辑快速测试不会改变板卡输出。')
def read():
    rows=[]
    for i,vs in enumerate(fields):
        on=vs[0].get(); w=vs[1].get()
        active=enabled_fields(w)
        try:values=[float(v.get()) if on and k in active else 0 for k,v in enumerate(vs[2:],2)]
        except ValueError:raise ValueError(f'CH{i} 参数需要有效数字')
        rows.append(Channel(on,w,*values))
    return rows

def enabled_fields(w):
    if w=='直流':return {4}
    return {2,3,4,5}|({'方波':{6},'脉冲':{7}}.get(w,set()))

def refresh():
    global timer,preview,preview_key,preview_crc
    if timer:root.after_cancel(timer)
    timer=None
    for vs,controls in zip(fields,editors):
        use=enabled_fields(vs[1].get())
        for j,ctrl in enumerate(controls,2):
            ctrl.config(state='normal' if vs[0].get() and j in use else 'disabled')
    try:
        n=frames(LENGTH[duration.get()],rate_hz())
        rows=read()
        key=(tuple(rows),n,rate_hz(),selected_layout)
        if preview is None or key!=preview_key:
            packet=generate(rows,n,rate_hz(),selected_layout)
            preview_crc=packet[0].wave_crc=zlib.crc32(packet[0])
            preview_key=key
            preview=packet
        else:packet=preview
        data,mask,ranges,hz=packet
        for i,v in enumerate(hz):
            actual[i].config(text=f'{v:,.3f}'.rstrip('0').rstrip('.') if mask>>i&1 else '关闭')
        note.config(text=f'{data.rate/1e6:g} MS/s     ·     {n:,} 点 / 路     ·     步进 {data.rate/n:g} Hz     ·     {len(data.order)} 路交织  {c.sizeof(data)/1048576:.2f} MiB')
        if not busy and player.running: tell('请在顶部核对已生成波形和板卡播放状态。')
        if not busy and not player.running:
            warn='    |    高频边沿受采样和模拟带宽限制' if any(r.enabled and r.wave not in ('直流','正弦波') and r.hz>data.rate/16 for r in rows) else ''
            tell('数字预览  ·  请核对实际频率和负载'+warn)
    except (ValueError,OverflowError) as e:
        preview=None
        note.config(text='')
        for a in actual:a.config(text='—')
        tell(str(e),True)
    draw()
    return preview

def draw(*_):
    if not quick_preview.get():return
    scope.delete('all')
    if preview is None:return
    data,mask,ranges,hz=preview
    w,h=scope.winfo_width(),scope.winfo_height()
    if w<200 or h<80:return
    left,right=154,w-85
    for i in range(4):
        y=(i+.5)*h/4-6
        color=COLORS[i] if mask>>i&1 else '#678198'
        scope.create_line(left,y,right,y,fill='#aaaaaa',dash=(2,4))
        scope.create_text(17,y-10,text=f'CH{i}   {fields[i][1].get()}',fill=color,anchor='w')
        if not mask>>i&1:
            scope.create_text(17,y+11,text='输出关闭',anchor='w',fill=color);continue
        f=hz[i]
        count=min(len(data)//len(data.order),round(3*data.rate/f) if f else 512)
        count=max(count,2)
        half=h*.067
        fmt=('Segoe UI',8)
        for sign in (-1,0,1):
            v=y-sign*half
            scope.create_text(left-6,v,text=str(sign*ranges[i]),anchor='e',font=fmt)
            scope.create_line(left,v,right,v,fill='#d8e1e6')
        for k in range(6):
            x=left+(right-left)*k/5
            scope.create_line(x,y-half,x,y+half+2,fill='#b5c5d0')
            scope.create_text(x,y+half+9,text=f'{k*(count-1)*1e6/data.rate/5:.4g}',font=fmt)
        scope.create_text(right+39,y,text='mV',font=fmt)
        scope.create_text(right+39,y+half+9,text='µs',font=fmt)
        # A bounded number of points covers three cycles, also at low frequency.
        scope.attach((left,y-half,right,y+half),Series(f'CH{i}  时间 (µs) / 电压 (mV，50 Ω)',count,1e6/data.rate,
            lambda j,i=i:data[len(data.order)*j+data.order.index(i)]*ranges[i]/32767,'mV',color=color),(-ranges[i],ranges[i]))
        indices=range(0,count,max(1,count//2200))
        pts=[]
        for j in indices:
            pts.extend((left+(right-left)*j/(count-1),y-data[len(data.order)*j+data.order.index(i)]/32767*half))
        scope.create_line(*pts,fill=color,width=1.7)

def start(action):
    global busy,timer,current_source,pending_editor
    if busy or player.running:return
    if action!='probe' and book.select() in (str(manager),str(uniform),str(inspect_tab),str(checks),str(move),str(listener),str(directed)):
        tell('请使用阵列均匀化页内的实机按钮，或返回静态阵列页上传',True)
        return
    started=time.perf_counter()
    is_array=book.select()==str(arr)
    is_pattern=book.select()==str(pattern)
    source='图案扫描' if is_pattern else '静态阵列' if is_array else '快速测试'
    log.info('REQUEST action=%s source=%s device=spcm%s duration=%s',action,source,device.get(),'4.416 ms' if is_pattern else arr.length.get() if is_array else duration.get())
    packet=None
    if action!='probe' and is_pattern:
        packet=pattern.packet
        if packet is None:
            tell('请先导入图片并等待图案波形生成完成',True);return
        if action=='play':
            if not messagebox.askokcancel('确认图案扫描',f'{device.get()}\n{pattern.info()}\n'
                f'CH0 ±{packet[2][0]} mV，CH1 ±{packet[2][1]} mV（50 Ω）。CH2、CH3 关闭。请核查放大器输入功率。\n'
                '逐行扫描仅用于显示，不能维持静态光镊。确认光路和频段后播放。',default='cancel',parent=root):return
            if packet is not pattern.packet or book.select()!=str(pattern) or busy or player.running:return
    elif action!='probe' and is_array:
        packet=arr.packet
        if not packet:
            log.info('REQUEST_SKIPPED action=%s reason=static_data_missing_or_changed',action)
            tell('请先在静态阵列页生成当前数据',True);return
        try:packet=arr.upload_file()
        except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
            tell(f'内存波形不可用。{exc}',True)
            return
    elif action!='probe':
        # Snapshot populated data only on an exact match, including enabled flags.
        try:hit=preview is not None and (tuple(read()),frames(LENGTH[duration.get()],rate_hz()),rate_hz(),selected_layout)==preview_key
        except (ValueError,OverflowError):hit=False
        if hit and timer:root.after_cancel(timer);timer=None
        packet=preview if hit else refresh()
        if packet is None:
            log.warning('Validation failed: %s',status['text'])
            return
        log.info('PREVIEW cache_hit=%s elapsed_ms=%.3f',hit,(time.perf_counter()-started)*1000)
    if packet:
        log.info('SETTINGS %s',json.dumps(packet[0].pattern if is_pattern else arr.meta if is_array else [asdict(v) for v in read()],ensure_ascii=False))
        log.info('WAVE fs=%d frames=%d bytes=%d mask=0x%X range_mV=%s actual_Hz=%s CRC32=%08X',
                 packet[0].rate,len(packet[0])//len(packet[0].order),c.sizeof(packet[0]),packet[1],packet[2],packet[3],packet[0].wave_crc if is_pattern else arr.crc if is_array else preview_crc)
    if action=='play' and not packet[1]:log.warning('All outputs disabled');tell('请至少开启一路',True);return
    index=board_index()
    devicebox.configure(state='disabled')
    if action=='play':
        pending_editor=arr.meta['editor'] if is_array else None
        if is_array:packet[0].playing_uid=arr.managed_id
        current_source=source+(' '+(arr.array_name.get() or '未命名') if is_array else '')+'  '+', '.join(f'CH{i}' for i in range(4) if packet[1]>>i&1)
    board.config(text=f'spcm{index}   正在处理…')
    cancel.clear();busy=True
    tell({'play':'正在上传…','probe':'正在检测…','prepare':'预初始化中，输出关闭…'}[action])
    for ctrl in (play,probe,prepare,release):ctrl.config(state='disabled')
    def work():
        try:
            if action=='probe':sn=player.probe(index)
            elif action=='prepare':sn=player.prepare(index,packet,cancel)
            else:sn=player.play(index,packet,cancel)
            elapsed=(time.perf_counter()-started)*1000
            log.info('REQUEST_DONE action=%s elapsed_ms=%.3f',action,elapsed)
            msg=f'M4i.6622-x8   SN {sn}   spcm{index}   '
            if action=='prepare':msg+='预初始化完成，四路输出关闭'
            elif packet:msg+='循环播放中    '+', '.join(f'CH{i}' for i in range(4) if packet[1]>>i&1)
            else:msg+='连接成功'
            msg+=f'    {elapsed:.1f} ms'
            log.info(msg)
            results.put((msg,False))
        except Exception as e:
            log.exception('FAILED action=%s',action)
            results.put((str(e),True))
    threading.Thread(target=work,daemon=False).start()
    root.after(10,poll)
def poll():
    global busy
    if results.empty():root.after(10,poll);return
    busy=False
    msg,error=results.get()
    if not error and player.running and not cancel.is_set():
        arr.epoch=getattr(arr,'epoch',0)+1
        uploaded(arr,pending_editor)
    tell(msg,error)
    board_status()
    if not player.running:
        for ctrl in (play,probe,prepare,release):ctrl.config(state='normal')
    if book.select() in (str(manager),str(uniform),str(inspect_tab),str(checks),str(move),str(listener),str(directed)):tab_switch()
    if closing or cancel.is_set():
        if error and '取消' not in msg:
            if closing:close()
        else:stop()
def disconnect():
    if busy or player.running:return
    player.disconnect()
    board_status()
    tell('已断开，其他程序可以使用板卡')
def board_status():
    show_replay_mode()
    if busy:return
    devicebox.config(state='disabled' if player.connected else 'readonly')
    if not player.connected:
        waves.verify=None
        board.config(text='未连接   /   可离线生成数据')
        return
    try:
        label_now=card_label(player.index,MODEL,player.serial)
        if device.get()!=label_now:
            device.set(label_now)
            player.expected[player.index]=(MODEL,player.serial)
            devicebox.config(values=[label_now if v.startswith(str(player.index)+'：') else v for v in devicebox['values']])
        state=player.io.get(STATUS)
        running=bool(state&TRIGGERED and not state&READY)
        waves.verify=running if player.running else bool(state&READY)
        mode='播放中  '+current_source if running and player.running else '空闲' if state&READY else '设备忙'
        if player.running and not running:mode='播放状态异常，请检查输出'
        rate=f'{player.config[RATE]/1e6:g} MS/s' if RATE in player.config else '未初始化'
        board.config(text=f'spcm{player.index}   M4i.6622-x8   SN {player.serial}   {rate}   {mode}   0x{state:08X}   {time.strftime("%H:%M:%S")}')
        log.info('STATUS device=%s serial=%s status=0x%08X mode=%s',player.index,player.serial,state,mode)
    except Exception as exc:
        waves.verify=False
        board.config(text=f'状态读取失败：{str(exc)[:85]}')
        log.exception('Status read failed')
def monitor():
    board_status()
    root.after(3000,monitor)
def stop():
    cancel.set()
    log.info('STOP requested busy=%s running=%s',busy,player.running)
    arr.playing_editor=None
    arr.epoch=getattr(arr,"epoch",0)+1
    if getattr(arr,'loop_cancel',None) is not None:arr.loop_cancel.set()
    if busy:
        if move.active:move.fire.set()
        if getattr(inspect_tab,'dark_busy',False):inspect_tab.stop_live()
        tell('正在取消，等待驱动返回…');return
    try:
        if closing:player.disconnect()
        else:player.stop()
        tell('已停止，四路输出关闭，保留连接' if player.connected else '无活动连接')
    except Exception as e:
        log.exception('Stop failed')
        tell(str(e),True)
        messagebox.showerror('请核查板卡实际输出',str(e))
    for ctrl in (play,probe,prepare,release):ctrl.config(state='normal')
    board_status()
    if book.select() in (str(manager),str(uniform),str(inspect_tab),str(checks),str(move),str(listener),str(directed)):
        for ctrl in (play,prepare):ctrl.config(state='disabled')
    if closing:
        inspect_tab.stop_live()
        if inspect_tab.busy:root.after(80,stop)
        else:log.info('EXIT');root.destroy()
def close():
    global closing
    move.abort.set()
    closing=True;stop()
def load_rows(rows):
    for vs,r in zip(fields,rows):
        for v,x in zip(vs,asdict(r).values()):v.set(x)
    sync_outputs()
def save():studio_config.save(sys.modules[__name__])
def load():studio_config.load(sys.modules[__name__])
def configure_program():
    if busy or inspect_tab.busy or uniform.cameras.scanning:
        tell('请等待当前任务、预览或扫描结束');return
    native_lib.settings(root)
current_source=''
bar=strip('板卡连接',pady=5)
device=tk.StringVar(value='0：未扫描 / SN —')
def board_index():return int(device.get().split('：')[0])
def list_cards():
    global busy
    if busy or player.connected:
        tell('请先停止并断开板卡再扫描')
        return
    busy=True
    devicebox.config(state='disabled')
    tell('正在扫描本地板卡…')
    q=queue.Queue()
    def work():
        try:q.put(discover_cards())
        except Exception as exc:q.put(exc)
    def done():
        global busy
        if q.empty():return root.after(50,done)
        busy=False
        found=q.get()
        if isinstance(found,Exception) or not found:
            tell('未找到可打开的板卡，保留原选择。'+(str(found) if isinstance(found,Exception) else ''),True)
        else:
            old=board_index()
            labels={i:card_label(i,*v) for i,v in found.items()}
            player.expected=found
            devicebox.config(values=list(labels.values()))
            device.set(labels.get(old,next(iter(labels.values()))))
            tell(f'找到 {len(labels)} 块板卡，请核对型号和序列号')
        board_status()
        if closing:close()
    threading.Thread(target=work,daemon=True).start()
    done()
duration=tk.StringVar(value='1 ms')
label(bar,'板卡编号').pack(side='left')
devicebox=ttk.Combobox(bar,textvariable=device,values=[f'{i}：未扫描 / SN —' for i in range(16)],width=29,state='readonly')
devicebox.pack(side='left',padx=5)
button(bar,'扫描板卡',list_cards).pack(side='left',padx=2)
rate_var=tk.StringVar(value='512')
selected_rate=FS
selected_layout=0
layout_var=tk.StringVar(value=LAYOUTS[0])
def rate_hz():return selected_rate
quick_boxes=[]
def sync_outputs():
    arr.sync_outputs()
    for i,(vs,box) in enumerate(zip(fields,quick_boxes)):
        if selected_layout:vs[0].set(bool(selected_layout & (1<<i)))
        box.state(['disabled' if selected_layout else '!disabled'])
def set_rate(rate,layout,*,edit_only=False):
    global selected_rate,selected_layout,preview,preview_key
    rate_var.set(str(selected_rate//1000000))
    layout_var.set(LAYOUTS[selected_layout])
    if layout not in LAYOUTS:raise ValueError("交织通道无效")
    frames(524288,rate)
    if (rate,layout)==(selected_rate,selected_layout):return
    if (busy or player.running) and not edit_only:raise ValueError('请先停止播放和校准再切换采样率或交织通道')
    selected_layout=layout
    layout_var.set(LAYOUTS[layout])
    selected_rate=int(rate)
    rate_var.set(str(selected_rate//1000000))
    preview=preview_key=None
    sync_outputs()
    arr.regrid()
    pattern.changed()
    if book.select()==str(quick):dirty()
    else:tell('已更改编辑参数，当前输出不变')
    log.info('SAMPLING rate=%d DAC=16 layout=%s',selected_rate,LAYOUTS[layout])
def select_rate(event):
    try:set_rate(int(rate_var.get())*1000000,next(k for k,v in LAYOUTS.items() if v==layout_var.get()))
    except ValueError as exc:tell(str(exc),True)
settingsbar=strip()
for title,action in [('程序设置…',configure_program),('导出总配置…',save),('导入总配置…',load)]:
    button(settingsbar,title,action).pack(side='right',padx=3)
label(settingsbar,'采样率').pack(side='left')
rate_box=ttk.Combobox(settingsbar,textvariable=rate_var,values=RATES,width=5,state='readonly')
rate_box.pack(side='left',padx=3)
rate_box.bind('<<ComboboxSelected>>',select_rate)
label(settingsbar,'MS/s  16 bit   交织').pack(side='left')
layout_box=ttk.Combobox(settingsbar,textvariable=layout_var,values=list(LAYOUTS.values()),width=17,state='readonly')
layout_box.pack(side='left',padx=4)
layout_box.bind('<<ComboboxSelected>>',select_rate)
probe=button(bar,'连接板卡',lambda:start('probe'));probe.pack(side='left')
prepare=button(bar,'预初始化',lambda:start('prepare'));prepare.pack(side='left',padx=4)
release=button(bar,'断开板卡',disconnect);release.pack(side='left')
button(bar,'刷新状态',board_status).pack(side='left',padx=4)
button(bar,'日志',open_log).pack(side='right',padx=4)
button(bar,'帮助',manual).pack(side='right',padx=4)
board_row=strip()
replay_label=label(board_row,'AWG · Sequence 分段回放｜软件触发｜连续循环')
replay_label.pack(side='right')
board=label(board_row,'未连接   /   可离线生成数据')
board.pack(side='left')
segment_row=strip(pady=1)
segment_title=label(segment_row,'段导航')
segment_title.pack(side='left',padx=(0,6))
import segment_check
import wave_analysis
ttk.Button(segment_row,text='波形分析…',command=lambda:wave_analysis.open_dialog(sys.modules[__name__])).pack(side='left',padx=4)
ttk.Button(segment_row,text='分段试播…',command=lambda:segment_check.open_dialog(listener)).pack(side='left',padx=4)
def scan_dialog():
    import atom_scan
    if busy and not getattr(listener.session,'scan',False):return tell('请先结束当前任务')
    book.select(listener)
    atom_scan.open_dialog(listener)
ttk.Button(segment_row,text='初态保温…',command=scan_dialog).pack(side='left',padx=4)
segment_canvas=tk.Canvas(segment_row,height=64,highlightthickness=0,bg='SystemButtonFace',cursor='hand2')
segment_scroll=ttk.Scrollbar(segment_row,orient='horizontal',command=segment_canvas.xview)
segment_canvas.config(xscrollcommand=segment_scroll.set)
segment_canvas.pack(fill='x',expand=True)
from wave_status import WaveStatus
waves=WaveStatus(root,sys.modules[__name__])
book=ttk.Notebook(root)
arr=StaticPage(book)
arr.rate_hz=rate_hz
arr.set_rate=set_rate
arr.set_editor_rate=lambda rate,layout:set_rate(rate,layout,edit_only=True)
arr.layout=lambda:selected_layout
quick=ttk.Frame(book)
book.add(arr,text='  静态阵列  ')
from project_page import ProjectPage
manager=arr.manager=ProjectPage(book,sys.modules[__name__])
book.add(manager,text=' 阵列管理 ')
bar=strip(parent=quick,pady=6)
label(bar,'循环长度').pack(side='left')
ttk.Combobox(bar,textvariable=duration,values=list(LENGTH),width=10,state='readonly').pack(side='left',padx=6)
quick_preview=tk.BooleanVar(value=False)
def toggle_preview():
    if quick_preview.get():
        scope.pack(side='bottom',before=quick_controls,fill='x',padx=10)
        quick_controls.reserve(scope,202,480,46)
        draw()
    else:scope.pack_forget()
ttk.Checkbutton(bar,text='波形预览',variable=quick_preview,command=toggle_preview).pack(side='left')
button(bar,'恢复示例',lambda:load_rows(defaults())).pack(side='right',padx=4)
from viewport import Viewport
quick_controls=Viewport(quick)
table=strip('通道参数',parent=quick_controls.body)
fields=[];editors=[];actual=[]
for j,t in enumerate(['启用','波形','频率 Hz','幅度 mVpp','偏置 mV','相位 °','占空比 %','脉宽 ns','实际频率 Hz']):
    table.columnconfigure(j,weight=1)
    label(table,t).grid(row=0,column=j,pady=7)
for i,r in enumerate(defaults()):
    vs=[tk.BooleanVar(value=r.enabled)]+[tk.StringVar(value=x) for x in list(asdict(r).values())[1:]]
    fields.append(vs);editors.append([])
    box=ttk.Checkbutton(table,text=f'CH{i}',variable=vs[0])
    box.grid(row=i+1,column=0,padx=6)
    quick_boxes.append(box)
    ttk.Combobox(table,values=TYPES,textvariable=vs[1],state='readonly',width=8).grid(row=i+1,column=1,padx=3,pady=5,sticky='ew')
    for j in range(2,8):
        e=ttk.Entry(table,textvariable=vs[j],width=12 if j==2 else 8,justify='right')
        e.grid(row=i+1,column=j,padx=4,pady=5,sticky='ew')
        editors[-1].append(e)
    a=label(table,'—');a.grid(row=i+1,column=8,padx=6);actual.append(a)
    for v in vs:v.trace_add('write',dirty)
duration.trace_add('write',dirty)
label(strip(parent=quick_controls.body,pady=6),'幅度按 50 Ω 标注，高阻负载电压可能加倍。脉冲偏置为低电平，其余交流波形偏置为中点。').pack(side='left')
from self_check import History,Checks
history=History(root)
def remember_action(event):
    w=event.widget
    if isinstance(w,ttk.Button) and w!=history.toggle and not w.instate(['disabled']):
        history.add('点击 · '+str(w['text']))
root.bind_all('<ButtonPress-1>',remember_action,add='+')
foot=strip(pady=4)
foot.pack_configure(side='bottom')
play=button(foot,'上传并循环播放',lambda:start('play'))
play.pack(side='right',padx=4)
button(foot,'停止全部  Esc',stop).pack(side='right',padx=6)
status=label(foot,'',wraplength=680,justify='left');status.pack(side='left')
line=strip(parent=quick_controls.body,pady=(0,5))
label(line,'选通道并设置参数 → 预览 → 核对负载后上传。悬停读数，滚轮放大。').pack(side='left')
note=label(line,'');note.pack(side='right')
scope=Plot(quick,bg='SystemWindow',relief='sunken',bd=1,highlightthickness=0,height=260)
book.pack(fill='both',expand=True,padx=10,pady=5)
def grid_claim(job):
    global busy
    if busy:raise ValueError('主程序忙，请先等当前操作结束')
    if player.running and not job.prior:raise ValueError('请先停止快速测试或图案输出')
    if player.running and not job.live:raise ValueError('模拟前请先停止输出')
    if inspect_tab.busy:raise ValueError('请先停止光强检查的实时预览或等待采集完成')
    if getattr(arr,'camera',None) and arr.camera.winfo_exists():
        if arr.camera.busy:raise ValueError('相机正在采集，请稍后再试')
        arr.camera.close()
        if arr.camera.winfo_exists():raise ValueError('请先关闭光强检查窗口')
    busy=True
    cancel.clear()
    job.stop=cancel
    arr.loop_cancel=job.cancel
    uniform.cameras.lock_region(True)
    inspect_tab.freeze.state(['disabled'])
    inspect_tab.gridview.method.state(['disabled'])
    for tab in (arr,quick,pattern):book.tab(tab,state='disabled')
    for ctrl in (play,probe,prepare,release,devicebox):ctrl.config(state='disabled')
    board.config(text='阵列均匀化实机运行中，Esc 停止全部' if job.live else '阵列均匀化离线模拟中')

def grid_finish(job):
    global busy,current_source
    busy=False
    arr.loop_cancel=None
    uniform.cameras.lock_region(False)
    inspect_tab.offer_area(inspect_tab.last_area)
    inspect_tab.gridview.method.state(['!disabled'])
    for tab in (arr,quick,pattern):book.tab(tab,state='normal')
    if job.live:
        arr.epoch=getattr(arr,'epoch',0)+1
        arr.playing_editor=job.output if player.running else None
        if player.running:current_source='阵列均匀化 最佳实测' if job.result else '静态阵列 原波形'
    if closing or cancel.is_set():
        stop()
        return
    if not player.running:
        for ctrl in (play,probe,prepare,release):ctrl.config(state='normal')
    board_status()
    tab_switch()

from uniform_panel import UniformPanel
uniform=UniformPanel(book,arr,lambda:(player,board_index(),busy),grid_claim,grid_finish)
book.add(uniform,text='  阵列均匀化  ')
from inspection import Inspection
inspect_tab=Inspection(book,arr,uniform.cameras)
book.add(inspect_tab,text='  光强检查  ')
from pattern_page import Pattern
pattern=Pattern(book,sys.modules[__name__])
book.add(pattern,text='  图案  ')
from move_page import MovePage
move=MovePage(book,sys.modules[__name__])
book.add(move,text='  一维重排列设置  ')
from listening import ListenPage
listener=ListenPage(book,sys.modules[__name__])
from directed_page import DirectedPage
directed=DirectedPage(book,sys.modules[__name__])
book.add(directed,text='  一维定向搬运  ')
book.add(listener,text='  重排列  ')
book.add(quick,text='  快速测试  ')
arr.inspection=inspect_tab
arr.nav_update=listener.schedule_paint
uniform.cameras.locked=lambda:inspect_tab.busy or uniform.job is not None
inspect_tab.bind('<Escape>',lambda e:stop() if inspect_tab.floating else None)
def dark_claim():
    global busy
    if busy or closing or uniform.cameras.scanning:raise ValueError('请先等待板卡或相机操作结束')
    if not player.running or player.active_packet is None:raise ValueError('自动扣背景需先用本程序播放波形')
    if not messagebox.askokcancel('自动拍摄背景',
        f'spcm{player.index} / SN {player.serial}   {current_source}\n'
        '锁定曝光后将短暂关闭四路输出，可能丢失原子。拍摄 3 帧背景后重新播放原波形，起始相位将重置。\n'
        '本次预览持续扣除该背景。停止预览仍恢复原波形，Esc 停止全部且不恢复。是否继续？',
        parent=inspect_tab,default='cancel'):return None
    if busy or closing or not player.running:raise ValueError('播放状态已变化')
    busy=True
    cancel.clear()
    history.add('自动扣背景 · 正在锁定曝光并采集背景')
    return player,cancel

def dark_finish():
    global busy
    busy=False
    if closing or cancel.is_set():stop();return
    if not player.running:
        arr.playing_editor=None
        for ctrl in (play,probe,prepare,release):ctrl.config(state='normal')
    board_status()
    tab_switch()
    history.add('背景采集结束 · '+('原波形播放中' if player.running else '未确认恢复，请核查板卡'),not player.running)

inspect_tab.dark_claim=dark_claim
inspect_tab.dark_finish=dark_finish
def check_claim(opt):
    global busy
    if busy or player.running or closing:raise ValueError('请先结束当前任务并停止播放')
    if inspect_tab.busy or inspect_tab.floating or uniform.cameras.scanning:raise ValueError('请先停止采集、结束扫描并将光强检查放回标签页')
    index=board_index()
    opt['device']=device.get()
    if opt['wave'] or opt['prepare'] or opt['output'] or opt['link']:
        try:opt['cfg']=arr.config_data()
        except Exception as exc:opt['array_error']=str(exc)
    if opt['camera_test'] or opt['link']:
        try:
            native_lib.resolve('fast.dll')
            d=inspect_tab.camera_settings()
            if d['source'] not in ('PCO pixelfly USB','Basler'):raise ValueError('请在光强检查页将来源设为所选相机')
            d.update(auto_exposure=False,frames=1,roi_mode='全图',roi=None)
            opt['camera']=d
        except Exception as exc:opt['camera_error']=str(exc)
    busy=True
    cancel.clear()
    for tab in (arr,quick,pattern,uniform,inspect_tab):book.tab(tab,state='disabled')
    for ctrl in (play,probe,prepare,release,devicebox):ctrl.config(state='disabled')
    return player,index,cancel

def check_finish():
    global busy
    busy=False
    for tab in (arr,quick,pattern,uniform,inspect_tab):book.tab(tab,state='normal')
    for ctrl in (probe,release):ctrl.config(state='normal')
    if closing:stop();return
    board_status()
    tab_switch()

checks=Checks(book,check_claim,check_finish,history)
book.add(checks,text='  实机自检  ')
history.watch({'静态阵列':arr.info,'均匀化':uniform.msg,'光强检查':inspect_tab.gridview.status,'图案':pattern.note})
def show_replay_mode():
    if move.active or (not player.running and book.select() in (str(move),str(listener),str(directed))):
        replay_label.config(text='AWG · Sequence 分段回放｜'+(move.phase if move.active else ('连续监听' if book.select()==str(listener) else '手动切换')))
        return
    # A tab change never changes a running output.
    if player.running and player.confirmed:
        loops=player.confirmed[1]
        detail=f'已启动 {loops} 周期' if loops else '已启动无限循环'
    elif book.select()==str(checks):detail='输出自检限次循环'
    elif book.select()==str(inspect_tab):detail='检查不主动上传'
    else:detail='上传后无限循环'
    quick_mode=(not player.sequence) if player.running else book.select()==str(quick)
    mode='STD_SINGLE 板载回放' if quick_mode else 'Sequence 分段回放'
    replay_label.config(text='AWG · '+mode+'｜软件触发｜'+detail)

def tab_switch(*_):
    show_replay_mode()
    if not move.active:listener.paint(-1)
    if book.select() in (str(move),str(listener),str(directed)):
        play.config(text='请在页内启动',state='disabled')
        prepare.config(state='disabled')
        if book.select()==str(listener):listener.refresh()
        elif book.select()==str(directed):directed.refresh()
        else:move.changed()
        if move.detached:tell('仅编辑下次任务 · 当前运行段及输出不变')
        return
    if book.select()==str(manager):
        play.config(text='载入后在静态页播放',state='disabled')
        prepare.config(state='disabled')
        manager.refresh()
        return
    if book.select()==str(checks):
        play.config(text='请在页内自检',state='disabled')
        prepare.config(state='disabled')
        if not busy:tell('实机自检 · 默认不输出，可选择是否保存诊断文件。')
        return
    if book.select()==str(inspect_tab):
        play.config(text='请在页内检查',state='disabled')
        prepare.config(state='disabled')
        if not busy:tell('光强检查 · 此处统一设置 ROI。浮窗预览时可返回静态阵列或快速测试调整输出。')
        return
    is_grid=book.select()==str(uniform)
    if not busy and not player.running:
        for ctrl in (play,prepare):ctrl.config(state='disabled' if is_grid else 'normal')
    if is_grid:
        uniform.describe()
        play.config(text='请在页内启动')
        if not busy:tell('阵列均匀化：完成后保持最佳输出，回填后可导出总配置')
        return
    if book.select()==str(pattern):
        play.config(text='上传图案并循环播放')
        if not busy:tell('图案 · 扫描周期 4.416 ms，独立使用 CH0 和 CH1。更换图片不会改变当前播放。')
        return
    if book.select()==str(quick) and preview is None:dirty()
    play.config(text='上传静态阵列并播放' if book.select()==str(arr) else '上传快速测试并播放')
    if not busy and not player.running:tell('静态阵列：先生成数据，再导出或播放' if book.select()==str(arr) else '快速测试：设置通道参数后上传')
def claim_loop(sim):
    global busy
    if busy:raise ValueError('板卡忙，请稍后再试')
    if not sim and not player.running:raise ValueError('当前静态阵列未播放')
    if sim and player.running:raise ValueError('请停止输出后再模拟')
    index=board_index()
    busy=True;cancel.clear()
    for ctrl in (play,probe,prepare,release,devicebox):ctrl.config(state='disabled')
    board.config(text='TrapControl 模拟中' if sim else 'TrapControl 自动迭代中，主界面 Esc 停止全部')
    arr.loop_cancel=threading.Event()
    return player,index,arr.loop_cancel
def finish_loop(sim,editor,restored=False):
    global busy,current_source
    busy=False;arr.loop_cancel=None
    if not sim:
        arr.epoch=getattr(arr,'epoch',0)+1
        arr.playing_editor=editor
        if editor is not None:
            arr.restore_config(editor);arr.make()
            current_source='静态阵列  '+('已恢复迭代前波形' if restored else 'TrapControl 最佳实测')
    if closing or cancel.is_set():stop();return
    if not player.running:
        for ctrl in (play,probe,prepare,release):ctrl.config(state='normal')
    board_status()
arr.claim_loop=claim_loop
arr.finish_loop=finish_loop
arr.hard_stop=cancel
arr.stop_all=stop
book.bind('<<NotebookTabChanged>>',tab_switch)
scope.bind('<Configure>',draw)
root.bind('<Escape>',lambda _:stop());root.protocol('WM_DELETE_WINDOW',close)
if '--release-check' in sys.argv:
    import ctypes
    import light_shift
    for lib in app_dir.glob('*.dll'):
        ctypes.CDLL(str(lib))
    arr.restore_config(json.loads((app_dir/'configs/25x1.json').read_text(encoding='utf-8-sig')))
    assert light_shift.iterate_shifts([[1,2]], [[-2,-3]], [[10,20]]) == [[1,3]]
    assert (app_dir/'操作说明.html').is_file() and (app_dir/'AODStudio.ico').is_file()
    import tempfile, wave_files
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as tmp, patch.object(wave_files,'ROOT',Path(tmp)):
        manager.startup()
        root.update_idletasks()
    log.info('RELEASE CHECK PASS')
    root.destroy()
elif '--test' in sys.argv:
    refresh()
    book.select(quick)
    assert preview[1:3]==(15,[80,80,80,100])
    fields[0][0].set(False);assert refresh()[1]==14
    fields[3][-1].set('9999');assert refresh() is None
    load_rows(defaults());assert refresh()
    from verify import Fake
    import time
    player=Player(Fake())
    assert isinstance(play,ttk.Button)
    play.invoke()
    until=time.monotonic()+3
    while busy and time.monotonic()<until:
        root.update()
        time.sleep(.01)
    assert player.running and not busy
    monitor()
    stop()
    assert not player.running and player.connected
    cached=preview
    assert refresh() is cached
    def click(btn):
        btn.invoke()
        until=time.monotonic()+3
        while busy and time.monotonic()<until:
            root.update()
            time.sleep(.01)
        assert not busy
    click(probe)
    assert player.connected
    fields[2][5].set('30')
    click(play)
    assert player.running and cached is not preview
    stop()
    release.invoke()
    click(prepare)
    assert player.connected and not player.running
    click(play)
    assert player.running
    stop()
    release.invoke()
    assert not player.connected
    book.select(arr)
    click(probe)
    assert player.connected and not player.config
    assert 'template' not in arr.config_data()
    assert all(e.raw()==[['100','32767','0']] for e in arr.editors)
    from unittest.mock import patch
    from static_page import CONFIG_DIR
    def load_table(name):
        path=CONFIG_DIR/(name+'.json')
        with patch.object(filedialog,'askopenfilename',return_value=str(path)):
            arr.load_config()
        saved=json.loads(path.read_text())
        assert (arr.project_data() if 'calibration' in saved else arr.config_data())==saved
        assert arr.packet is None
        arr.make()
    load_table('25x1')
    initial=arr.config_data()
    e=arr.editors[0]
    assert e.steps.get()=='996' and e.denominator==1024 and e.decimals==10
    assert '0.97265625 MHz' in e.interval.get()
    e.uniform()
    assert [float(x[0]) for x in e.raw()]==[float(x[0]) for x in initial['channels'][0]['points']]
    old=e.raw()
    arr.length.set('10.24 ms')
    assert e.raw()==old and e.steps.get()=='996'
    assert e.denominator==10240 and e.decimals==11 and '0.097265625 MHz' in e.interval.get()
    assert e.valid_reference('88.00009765625') and not e.valid_reference('88.000097656251')
    e.center.set('88.00010');e.uniform()
    assert e.center.get()=='88.00009765625'
    assert abs(float(e.raw()[13][0])-float(e.raw()[12][0])-.097265625)<1e-12
    assert [r[1:] for r in old]==[r[1:] for r in e.raw()]
    longcfg=arr.config_data()
    arr.restore_config(initial);arr.restore_config(longcfg)
    assert arr.config_data()==longcfg and e.steps.get()=='996'
    arr.length.set('1.024 ms')
    assert e.center.get()=='88' and e.reference['validate']=='key'
    e.step_entry.insert('end','.5')
    assert e.steps.get()=='996'
    from frequency_list import MODES,frequencies
    assert frequencies(MODES[3],88,'996 -996',10240)==[88,88.097265625,88]
    print('Grid, spacing steps, reference precision and legacy config PASS')
    load_table('30x4')
    from array_wave import build
    from static_test import preset
    assert bytes(arr.packet[0])==bytes(build('30x4','1.024 ms',preset('30x4'))[0][0])
    load_table('25x1')
    assert arr.packet[1]==3 and arr.spec is None
    assert bytes(arr.packet[0])==bytes(build('25x1','1.024 ms',preset('25x1'))[0][0])
    arr.preview.set(True);arr.show()
    assert max(arr.spec)>100
    arr.axis.set('CH1');arr.show()
    assert abs(arr.spec[104064]-4096)<1
    arr.preview.set(False);arr.show()
    click(play)
    assert player.running and player.io.reg[30091]==1 and player.io.reg[30291]==0
    book.select(quick);board_status()
    assert '静态阵列' in board['text']
    stop();release.invoke()
    assert not player.connected
    book.select(arr);arr.active[0].set(False);arr.active[1].set(False)
    arr.active[2].set(True);arr.active[3].set(True)
    e=arr.editors[2]
    e.count.set('3');e.resize()
    e.rows[0][0][0].set('100.0123')
    e.rows[0][0][1].set('750.5')
    e.rows[0][0][2].set('1.570796')
    d=arr.config_data()
    arr.active[0].set(True)
    arr.restore_config(dict(d,template='25x1'))
    assert arr.config_data()==d
    arr.active[2].set(False)
    arr.restore_config(json.loads(json.dumps(d)))
    assert arr.config_data()==d
    arr.make()
    assert arr.packet[1]==12 and arr.meta['axes'][2]['count']==3 and arr.meta['axes'][3]['count']==1
    click(play);assert player.running and player.io.reg[30091]==0 and player.io.reg[30391]==1
    stop();release.invoke()
    e.rows[0][0][2].set('2.5')
    assert arr.packet is None
    arr.make()
    assert arr.meta['axes'][2]['tones'][0][2]==2.5
    from frequency_list import MODES,frequencies
    OLD=json.loads(CONFIG_DIR.with_name('nonuniform.json').read_text())
    f=frequencies(MODES[2],OLD['f'][0],'919 919 1622 1406 '+'919 '*7)
    assert f==OLD['f']
    old=e.raw()
    e.update_frequencies(f)
    assert e.raw()[0][1:]==old[0][1:]
    load_table('NonUniform_12_X')
    assert arr.packet[1]==1 and arr.packet[3][0]==[v*1e6 for v in f]
    assert arr.meta['axes'][0]['base_amplitudes']==OLD['ampScale']
    assert [t[2] for t in arr.meta['axes'][0]['tones']]==OLD['w0']
    e=arr.editors[0]
    e.uniform()
    assert len(set(float(q[0]) for q in e.raw()))==12
    load_table('25x1')
    from spot_panel import Camera
    from trap_ui import start as run_loop
    with patch('spot_panel.SETTINGS',Path('not_present_test.json')):
        cam=arr.camera=Camera(arr)
    cam.withdraw()
    cam.options['source'].set('模拟')
    cam.target.set('按系数修正')
    baseline=arr.config_data()
    run_loop(cam)
    until=time.monotonic()+15
    while busy and time.monotonic()<until:
        root.update()
        time.sleep(.01)
    assert not busy and len(arr.measurements)==20,cam.note['text']
    assert baseline==arr.config_data() and not player.running
    assert len(cam.history.tree.get_children())==20
    assert any(r['state']=='模拟最优' for r in arr.measurements)
    assert any(r['mode']=='PI 精调' for r in arr.measurements)
    # An intentional loop abort restores the exact packet; main window Esc must not restart it.
    cam.options['source'].set('PCO pixelfly USB')
    click(play)
    initial_crc=arr.crc
    def interrupted(cfg,d,p,index,token,send):
        p.stop()
        if token.wait(3):raise RuntimeError('已取消')
        raise AssertionError('test timed out')
    assert cam.on_escape()=='break' and player.running
    for action in ('button','escape','stop'):
        hard=action=='stop'
        with patch('trap_ui.run',side_effect=interrupted),patch('trap_ui.messagebox.askokcancel',return_value=True),patch.object(player,'play',wraps=player.play) as played:
            run_loop(cam)
            assert busy,cam.note['text']
            if hard:stop()
            elif action=='escape':
                assert cam.on_escape()=='break' and cam.on_escape()=='break'
            else:cam.halt.invoke()
            until=time.monotonic()+6
            while busy and time.monotonic()<until:
                root.update()
                time.sleep(.01)
            assert not busy and player.running!=hard,cam.note['text']
            if hard:assert not played.called
            else:
                assert zlib.crc32(played.call_args.args[1][0])==initial_crc==arr.crc
                assert arr.playing_editor==baseline
    print('Abort restores original CRC, hard stop does not replay PASS')
    for layout in (2,5,10,15,0):
        set_rate(FS,layout)
        if layout:
            for variables in (arr.active,[vs[0] for vs in fields]):
                assert sum(1<<i for i,v in enumerate(variables) if v.get())==layout
        assert all(box.instate(['disabled' if layout else '!disabled']) for box in arr.output_boxes+quick_boxes)
    layout_var.set('CH0+CH1+CH2+CH3')
    rate_var.set('320')
    select_rate(None)
    arr.length.set('0.256 ms')
    arr.preview.set(True)
    arr.make()
    assert arr.packet[0].order==(0,1,2,3) and arr.meta['frames']==81920
    assert arr.spec is not None and arr.config_data()['dma_mask']==15
    assert arr.config_data()['fs_Hz']==320000000
    set_rate(FS,0)
    assert arr.packet is None and arr.spec is None
    root.destroy();print('GUI and mock upload PASS')
else:
    if __name__=="__main__":manager.guard(manager.startup)
    if __name__=='__main__' and '--atom-scan' in sys.argv:
        import atom_scan
        root.after(250,lambda:(book.select(listener),atom_scan.open_dialog(listener)))
    tab_switch();root.after(3000,monitor);root.deiconify();root.mainloop()


