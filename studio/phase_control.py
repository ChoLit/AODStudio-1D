from native_lib import Native,resolve
"""Phase search and full-scale normalization. All evaluations use the actual AWG frequency bins."""
import ctypes as c
import math
from pathlib import Path
from queue import Queue
from threading import Thread,Event
import tkinter as tk
from tkinter import ttk
from array_wave import dac_limit,FS,LENS
from diagnostics import log
from generator import frames as frame_count

MANUAL='表内自定义'
ZERO='全零'
FORMULA='Schroeder 公式'
AUTO='自动搜索绝对峰值'
LEGACY='MATLAB 逐点扫描'
METHODS=(MANUAL,ZERO,FORMULA,AUTO,LEGACY)
PROGRESS=c.CFUNCTYPE(c.c_int,c.c_int,c.c_int)
class Cancelled(Exception):pass

def calculate(points,length,gain,method,rounds=3,notify=lambda v:False,rate=FS):
    n=len(points);frames=frame_count(LENS[length],rate)
    if not 1<=n<=128 or not 0<gain<=400 or method not in METHODS or not 1<=rounds<=20:
        raise ValueError('检查频点数量、总增益和搜索轮数（1–20）')
    bins=[];amps=[];original=[]
    for f,a,p in points:
        if not (0<f<=200 and 0<=a<=32767 and math.isfinite(p)):raise ValueError('请检查频率、振幅和相位')
        k=round(f*1e6*frames/rate)
        if k<=0 or k>=frames//2 or f*1e6>=rate/2 or k in bins:raise ValueError('频点量化后重叠或越界')
        bins.append(k);amps.append(a*gain/100);original.append(p)
    if not any(amps):raise ValueError('至少一个频点振幅须大于零')
    lib=resolve('phase16.dll')
    fn=lib.phase_search
    ptr=c.POINTER(c.c_double)
    fn.argtypes=[c.c_int,c.c_int,c.POINTER(c.c_int),ptr,ptr,c.c_int,c.c_int,ptr,PROGRESS]
    fn.restype=c.c_int
    def assess(phases,mode,start,span):
        values=(c.c_double*n)(*phases)
        stats=(c.c_double*3)()
        callback=PROGRESS(lambda j,total:int(bool(notify(start+span*j/total))))
        rc=fn(frames,n,(c.c_int*n)(*bins),(c.c_double*n)(*amps),values,mode,rounds,stats,callback)
        if rc==1:raise Cancelled()
        if rc:raise ValueError('相位计算失败，请检查参数和可用内存')
        return list(values),stats[1],stats[2]
    formula=[(-math.pi*j*(j-1)/n)%math.tau for j in range(n)]
    _,before,rms=assess(original,0,0,10)
    if method==AUTO:
        seed,peak,_=assess(formula,0,10,10)
        if peak>=before:seed=original
        result,after,_=assess(seed,1,20,80)
        if after>=before-1e-9*rms:result,after=original,before
    elif method==LEGACY:
        result,after,_=assess(original,2,10,90)
    elif method==MANUAL:
        result,after=original,before
    else:
        phases=formula if method==FORMULA else [0.]*n
        result,after,_=assess(phases,0,10,90)
    return dict(phases=[p%math.tau if p!=old else old for p,old in zip(result,original)],
                peak_before=before,peak_after=after,rms=rms,
                db_before=20*math.log10(before/rms),db_after=20*math.log10(after/rms))

def normalize(result,points,gain,limit=32767):
    if not 0<gain<=100:raise ValueError('满幅归一化要求总振幅比例在 (0,100]% 以内')
    target=dac_limit(limit)*gain/100
    if not result['peak_after']>0 or target<.5:raise ValueError('归一化目标过小')
    scale=target/result['peak_after']
    amps=[a*scale for _,a,_ in points]
    if max(amps)>32767+1e-7:raise ValueError('归一化后单频系数超出表格范围，请调整相位或采样率')
    result.update(amps=[min(32767.,a) for a in amps],target=target,scale=scale)
    return result

def preview(editor):
    method=editor.phase_type.get()
    owner=editor.owner
    length=owner.length.get()
    params,points=editor.read()
    raw=editor.raw()
    rate=owner.rate_hz()
    span=editor.span.get()
    gain_text=editor.gain.get()
    limit=editor.max_dac.get()
    rounds=int(editor.sweeps.get()) if method==AUTO else 1
    win=tk.Toplevel(editor)
    win.title(f'CH{editor.index} 相位预览')
    win.transient(editor.winfo_toplevel())
    win.resizable(False,False)
    panel=ttk.Frame(win,padding=14);panel.pack()
    ttk.Label(panel,text=f'{method}    {len(points)} 个频点    {length}').pack(anchor='w')
    bar=ttk.Progressbar(panel,length=500,maximum=100)
    bar.pack(fill='x',pady=7)
    text=ttk.Label(panel,text='正在计算完整循环的峰值…',wraplength=500)
    text.pack(anchor='w')
    footer=ttk.Frame(panel);footer.pack(fill='x',pady=(8,0))
    cancelled=Event()
    queue=Queue()
    def abort():
        cancelled.set();win.destroy()
    def apply(result):
        if limit!=editor.max_dac.get() or rate!=owner.rate_hz() or span!=editor.span.get() or owner.length.get()!=length or raw!=editor.raw() or editor.count.get()!=str(len(raw)) or editor.gain.get()!=gain_text:
            text.config(text='参数已更改，请重新计算。');return
        editor.set_phases(result['phases'],result['amps'])
        owner.info.config(text=f"CH{editor.index}  {method}    峰值 {result['peak_before']:.1f} → {result['peak_after']:.1f} → {result['target']:.1f} DAC    PAPR {result['db_before']:.2f} → {result['db_after']:.2f} dB。请重新生成。")
        log.info('PHASE applied CH%d method=%s %s',editor.index,method,result)
        win.destroy()
    if hasattr(owner,'stop_all'):
        ttk.Button(footer,text='停止全部 Esc',command=owner.stop_all).pack(side='left')
    ttk.Button(footer,text='取消',command=abort).pack(side='right')
    accept=ttk.Button(footer,text='应用相位与归一化振幅',state='disabled')
    accept.pack(side='right',padx=5)
    win.protocol('WM_DELETE_WINDOW',abort)
    win.bind('<Destroy>',lambda ev:cancelled.set() if ev.widget==win else None)
    win.bind('<Escape>',lambda ev:editor.winfo_toplevel().event_generate('<Escape>'))
    win.grab_set()
    progress=[0.]
    def report(percent):
        progress[0]=percent
        return cancelled.is_set()
    def work():
        try:queue.put(calculate(points,length,params[3],method,rounds,report,rate))
        except Exception as exc:queue.put(exc)
    def poll():
        bar['value']=progress[0]
        if queue.empty():win.after(60,poll);return
        result=queue.get()
        if isinstance(result,Exception):text.config(text=str(result));return
        bar['value']=100
        msg=(f"绝对峰值  {result['peak_before']:.2f} → {result['peak_after']:.2f} DAC\n"
             f"PAPR  {result['db_before']:.3f} → {result['db_after']:.3f} dB\n")
        try:
            normalize(result,points,params[3],limit)
            msg+=(f"归一化后  {result['target']:.2f} DAC（约 {params[4]*result['target']/32767:.2f} mV 峰值）\n"
                  f"各频点振幅 × {result['scale']:.5g}，RMS {result['rms']:.1f} → {result['rms']*result['scale']:.1f} DAC。\n"
                  "只回填当前通道。射频功率可能上升，请检查量程和功放。")
            accept.config(state='normal',command=lambda:apply(result))
        except ValueError as exc:msg+=str(exc)
        text.config(text=msg)
        log.info('PHASE preview CH%d method=%s rounds=%d %s',editor.index,method,rounds,result)
    Thread(target=work,daemon=False).start()
    poll()

