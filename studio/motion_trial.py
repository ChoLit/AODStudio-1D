"""Single-shot 1D comparisons. Never called from the X0 listener."""
import csv,ctypes as c,math,zlib,time
from pathlib import Path
from types import SimpleNamespace as NS
from generator import allocate
from move_bank import CURVES
from selection_compare import SURVIVE

SHAPES=CURVES
TIME=('固定时间','限制峰值速度','限制峰值加速度','同时限制速度和加速度')
PHASE=('匹配静态相位','自然累积')
END=('恢复完整 S0','仅保持选中目标')
AMP=('静态逐点插值','二次最小二乘拟合','独立标定 CSV')
ARMS=('正常重排','原位等时保持','仅清空后恢复')
def read_table(file):
    with open(file,encoding='utf-8-sig',newline='') as f:
        rows=csv.reader(f)
        if next(rows,[])!=['frequency_MHz','amplitude_DAC']:raise ValueError('CSV 表头应为 frequency_MHz,amplitude_DAC')
        return [(float(x)*1e6,float(y)) for x,y in rows]

def table_for(tones,mode,cal):
    pts=sorted((f,a) for f,a,_ in tones)
    lo,hi=pts[0][0],pts[-1][0]
    if mode==1:
        if len(pts)<3:raise ValueError('二次拟合至少需要三个频点')
        data=[(2*(f-lo)/(hi-lo)-1,y) for f,y in pts]
        mat=[[sum(x**(i+j) for x,y in data) for j in range(3)]+[sum(y*x**i for x,y in data)] for i in range(3)]
        for i in range(3):
            j=max(range(i,3),key=lambda j:abs(mat[j][i]))
            mat[i],mat[j]=mat[j],mat[i]
            if abs(mat[i][i])<1e-12:raise ValueError('频点过近，无法稳定拟合')
            mat[i]=[v/mat[i][i] for v in mat[i]]
            for j in range(3):
                if i!=j:mat[j]=[v-mat[j][i]*w for v,w in zip(mat[j],mat[i])]
        a,b,d=[row[-1] for row in mat]
        pts=[(lo+(hi-lo)*i/2048,a+b*x+d*x*x) for i in range(2049) for x in [i/1024-1]]
    elif mode==2:
        pts=cal
        if not pts or pts[0][0]>lo or pts[-1][0]<hi:raise ValueError('独立标定须覆盖移动轴全部频点')
    if not 2<=len(pts)<=65536 or any(not (0<f<=200e6 and 0<a<=32767) for f,a in pts) or any(a[0]>=b[0] for a,b in zip(pts,pts[1:])):
        raise ValueError('请检查拟合或标定值，频率需递增，振幅在 (0,32767] DAC 内')
    return pts

def prepare(page):
    p=page.plan
    if not p or page.key!=page.snapshot() or not page.bank or page.bank.spec!=page.spec():
        raise ValueError('请先按①预计算，选择虚拟装载，再按②查表 / 预览')
    return getattr(p,'baseline',p)

def synth(base,bank,opt):
    before=time.perf_counter()
    data,mask,spans,axes=base.first
    rate=base.rate;ch=base.ch;n=base.period
    if bank.first is not base.first or not base.restore or zlib.crc32(data)!=data.wave_crc:
        raise ValueError('起始波形已变化，请重新查表')
    tones=data.tone_rows[ch]
    kind=SHAPES.index(opt['curve']);r=float(opt['ramp'])/100 if kind==3 else .15
    mode=TIME.index(opt['time']);arm=ARMS.index(opt['arm'])
    natural=PHASE.index(opt['phase']);keep=END.index(opt['end'])
    if natural and not keep:raise ValueError('自然相位须配合保持目标，直接回 S0 可能造成相位跳变')
    if arm==2 and keep:raise ValueError('仅清空对照须恢复完整 S0')
    if not 0<r<=.5:raise ValueError('单侧加速占比须在 (0,50]%')
    if kind==2 and mode in (2,3):raise ValueError('线性扫频端点速度突变，不能限制峰值加速度')
    mode_amp=AMP.index(opt['amp'])
    pts=table_for(tones,mode_amp,opt.get('cal'))
    table=(c.c_double*(2*len(pts)))(*(v for f,a in pts for v in (f/rate,a)))
    def samples(us):
        if not 0<=us<=40960:raise ValueError('时间须在 0–40960 µs')
        return math.ceil(us*rate/32e6)*32
    g,wait=[samples(float(opt[k])) for k in ('gate','clear')]
    rel=0 if keep else samples(float(opt['release']))
    if (mode_amp or base.drive!=100) and (not g or (not keep and not rel)):
        raise ValueError('改变振幅时需设置非零渐关，恢复 S0 还需非零恢复时间')
    pairs=sorted(base.moves.items(),key=lambda x:tones[x[0]][0])
    dist=max(abs(tones[i][0]-tones[j][0]) for i,j in pairs)/1e6
    vmax=float(opt['v']) if mode in (1,3) else math.inf
    amax=float(opt['a']) if mode in (2,3) else math.inf
    if not 0<vmax or not 0<amax or (mode in (1,3) and not math.isfinite(vmax)) or (mode in (2,3) and not math.isfinite(amax)):
        raise ValueError('速度、加速度上限须为有限正数')
    duration=float(opt['us']) if arm!=2 else 1.
    if not 1<=duration<=40960:raise ValueError('时间或自适应下限须为 1–40960 µs')
    if mode and arm!=2:
        # Estimate with normalized derivatives. Verify discrete differences again after closure.
        v=(1.875,1.5,1,1/(1-r),math.pi/2,math.pi/math.tanh(2),2*math.sqrt(math.pi)/math.erf(2))[kind]
        a=(10/math.sqrt(3),6,0,1/(r*(1-r)),math.pi**2/2,17,22)[kind]
        duration=max(duration,dist*v/vmax,math.sqrt(dist*a/amax))
    m=samples(duration)
    if arm==1 and mode:
        # Match the finished dynamic shot, including any phase-related extension.
        m=synth(base,bank,dict(opt,arm=ARMS[0])).steps[1]-wait
    if arm==2:
        if not wait:raise ValueError('仅清空对照需要非零清空等待')
        m,wait=wait,0
    if arm:pairs=[(i,i) for i,j in pairs]
    if opt.get('algorithm')==SURVIVE and not arm and (mode or m!=base.steps[1]-bank.spec.get('clear_samples',0)):
        raise ValueError('预测存活率算法只能使用标定时长')
    width=len(data.order)
    render=c.CDLL(str(Path(__file__).with_name('motion_trial.dll'))).render
    render.argtypes=[c.c_void_p]*3+[c.c_int]*9+[c.c_double,c.c_void_p,c.c_int,c.c_void_p,c.c_int,c.c_double,c.c_double,c.c_void_p,c.c_void_p,c.c_int]
    for attempt in range(12):
        total=g+wait+m+rel
        pad=-total%bank.cycle
        frames=total+pad
        if frames<192 or total*1e6/rate>40960:raise ValueError('S1 需至少 192 点，补齐前总长不超过 40960 µs')
        out=allocate(frames,mask,rate,sum(1<<j for j in data.order))
        end=allocate(n,mask,rate,sum(1<<j for j in data.order)) if keep else None
        rows=[];final_tones=[]
        for i,j in pairs:
            f,_,p=tones[i];h,_,q=tones[j]
            start=math.remainder(p,math.tau)/math.tau
            free=start+((g+wait)*f+m*(f+h)/2+(rel+pad)*h)/rate
            goal=math.remainder(free if natural else q/math.tau,1)
            delta=0 if natural else math.remainder(free-goal,1)
            rows.extend((f/rate,h/rate,start,goal,delta))
            final_tones.append((h,goal*math.tau))
        count=len(pairs);points=min(601,m)
        stats=(c.c_double*5)();trace=(c.c_double*(points*count*2))()
        rc=render(data,out,end,width,data.order.index(ch),n,g,wait,m,rel,pad,kind,r,
                  (c.c_double*len(rows))(*rows),count,table,len(pts),base.drive/100,min(.5-1e-12,200e6/rate),stats,trace,points)
        if rc==-3:raise ValueError(f'第 {stats[0]:.0f} 点达到 {stats[1]:.0f} DAC，已拒绝生成。降低搬运振幅后重新查表')
        if rc==-2:raise ValueError('补偿后频率越界或交叉，请延长时间或更换相位策略')
        if rc:raise ValueError(f'合成失败 {rc}')
        speed=stats[3]*(rate/1e6)**2;accel=stats[4]*(rate/1e6)**3
        scale=max(speed/vmax,math.sqrt(accel/amax))
        if scale<=1 or arm:break
        m=32*math.ceil(m*min(2,scale*1.01)/32)
    else:raise ValueError('相位补偿后无法满足限值，请调高时间下限')
    if arm and scale>1:raise ValueError('原位相位修正超出限值，请增加时间或使用固定时间对照')
    out.wave_crc=zlib.crc32(out)
    final=base.first
    if keep:
        end.wave_crc=zlib.crc32(end)
        last=list(axes);last[ch]=[h for h,q in final_tones]
        end.tone_rows=list(data.tone_rows)
        end.tone_rows[ch]=tuple((h,trace[2*((points-1)*count+j)+1],q) for j,(h,q) in enumerate(final_tones))
        final=(end,mask,spans,last)
    peak=max(stats[0],base.static_peak if not keep and pad else 0)
    values=dict(vars(base))
    values.update(restore=not keep,frames=frames,padding=pad,final=final,segments=(data,out,final[0]),steps=(g,wait+m,rel),
        moves=dict(pairs),kind=kind,ramp=r,raw=peak,peak=peak,stage='对照段',peak_us=stats[2]*1e6/rate,
        end_peak=stats[1] if keep else base.static_peak,end_scale=1.,baseline=base,trial=dict(opt),clear=wait,clear_only=arm==2,
        samples=points,trace=trace,speed=speed,accel=accel,distance=dist,ms=(time.perf_counter()-before)*1000)
    return NS(**values)

def report(p):
    us=1e6/p.rate
    gate,m,release=p.steps
    return (f"{p.trial['arm']} · {p.trial['curve']} · {p.trial['phase']} · {p.trial['end']}\n"
            f"渐关 {gate*us:g}   等待 {(m if p.trial['arm']==ARMS[2] else p.clear)*us:g}   "
            f"扫频 {(0 if p.trial['arm']==ARMS[2] else m-p.clear)*us:g}   恢复 {release*us:g}   补齐 {p.padding*us:g}   合计 {p.frames*us:g} µs\n"
            f"峰速 {p.speed:.6g} MHz/µs   峰加速度 {p.accel:.6g} MHz/µs²   S1 峰值 {p.peak:.0f} DAC   末态峰值 {p.end_peak:.0f} DAC")

def series(p):
    count=len(p.moves)
    n=p.steps[1]-p.clear
    for i in range(p.samples):
        idx=p.steps[0]+p.clear+i*(n-1)//(p.samples-1)
        yield idx*1e6/p.rate,tuple((p.trace[2*(i*count+j)]*p.rate/1e6,p.trace[2*(i*count+j)+1]) for j in range(count))

def export(p,path):
    with open(path,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['time_us','source_row','target_row','frequency_MHz','amplitude_DAC','trial','curve','phase','end','crc32'])
        pairs=sorted(p.moves.items(),key=lambda x:p.first[3][p.ch][x[0]])
        for t,row in series(p):
            for (i,j),(freq,amp) in zip(pairs,row):
                w.writerow([t,i+1,j+1,freq,amp,p.trial['arm'],p.trial['curve'],p.trial['phase'],p.trial['end'],f'{p.segments[1].wave_crc:08X}'])

def plot(cv,p,amp=False):
    cv.delete('all')
    w,h=cv.winfo_width(),cv.winfo_height()
    if w<120 or h<90:return
    from plot_scale import axes
    data=list(series(p))
    lines=list(zip(*[[v[int(amp)] for v in row] for _,row in data]))
    lo=min(map(min,lines));hi=max(map(max,lines))
    margin=max(.0001,(hi-lo)*.08)
    x,y=axes(cv,(72,26,w-25,h-30),(0,p.frames*1e6/p.rate),(lo-margin,hi+margin),
             ('合成单音振幅 DAC' if amp else '含相位修正的频率 MHz')+' / 时间 µs · 仅显示选中分量，灰线为扫频边界')
    for t in (data[0][0],data[-1][0]):cv.create_line(x(t),26,x(t),h-30,dash=(3,3),fill='#8996a2')
    for k,line in enumerate(lines):
        coords=[v for (t,_),val in zip(data,line) for v in (x(t),y(val))]
        cv.create_line(*coords,fill=('#0075ad','#008466','#9b4d29','#7054a3')[k%4],width=2)

def dialog(page,view=None):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    import threading,queue
    try:base=view or prepare(page)
    except ValueError as e:return page.note.config(text=str(e))
    if not view and page.edit_blocked():return
    key=page.key;bank=page.bank
    original=page.plan
    top=tk.Toplevel(page)
    top.title('一维重排列 · 单次波形对照')
    top.geometry('970x660' if not view else '920x480')
    top.bind('<Escape>',lambda e:page.app.stop() if page.app.busy or page.app.player.running else top.destroy())
    box=ttk.Frame(top,padding=10);box.pack(fill='both',expand=True)
    result=view or (original if hasattr(original,'trial') else None)
    fields={}
    status=tk.StringVar(value=report(result) if result else '继承②的装载、配对、通道及实际搬运增益。先计算，再核对和应用。')
    showamp=tk.BooleanVar()
    def row():
        f=ttk.Frame(box);f.pack(fill='x',pady=3);return f
    def field(line,k,title,val,choices=(),width=10):
        ttk.Label(line,text=title).pack(side='left')
        v=fields[k]=tk.StringVar(value=val)
        opt=dict(textvariable=v,width=width)
        w=ttk.Combobox(line,state='readonly',values=choices,**opt) if choices else ttk.Entry(line,**opt)
        w.pack(side='left',padx=(4,12))
        return w
    def redraw(*_):
        if result:plot(cv,result,showamp.get())
    def save():
        if not result:return
        path=filedialog.asksaveasfilename(parent=top,defaultextension='.csv',filetypes=[('扫频采样','*.csv')])
        if path:
            try:export(result,path)
            except OSError as e:messagebox.showerror('导出失败',str(e),parent=top)
    if not view:
        ttk.Label(box,text='单次对照 · 使用②的虚拟装载。应用后可用③④或试播，连续监听与自动扫描仍使用标准库。再次点击②恢复标准波形。').pack(anchor='w')
        prev=getattr(original,'trial',{})
        line=row()
        for keyname,title,choices,default in [('arm','对照',ARMS,0),('curve','曲线',SHAPES,base.kind),('time','计时',TIME,0)]:
            field(line,keyname,title,prev.get(keyname,choices[default]),choices,21)
        line=row()
        for name,title,default in [('us','固定 / 最短 µs',page.vars['us'].get()),('v','峰速 MHz/µs','0.08'),('a','峰加速度 MHz/µs²','0.002'),('ramp','梯形单侧 %',base.ramp*100)]:
            field(line,name,title,prev.get(name,default))
        line=row()
        for name,title,choices in [('phase','相位',PHASE),('end','末态',END),('amp','振幅',AMP)]:
            field(line,name,title,prev.get(name,choices[0]),choices,18)
        line=row()
        for name,title in [('gate','渐关 µs'),('clear','清空等待 µs'),('release','恢复 µs')]:
            field(line,name,title,prev.get(name,page.vars[name].get()))
        cal=prev.get('cal',[])
        def load():
            nonlocal cal
            path=filedialog.askopenfilename(parent=top,filetypes=[('频率与振幅 CSV','*.csv')])
            if path:
                try:
                    points=read_table(path)
                    table_for(base.first[0].tone_rows[base.ch],2,points)
                except Exception as e:return messagebox.showerror('标定无效',str(e),parent=top)
                cal=points;fields['amp'].set(AMP[2])
                status.set(f'已载入 {len(cal)} 点，须重新计算。')
        ttk.Button(line,text='载入标定 CSV…',command=load).pack(side='left')
        ttk.Label(box,text='自然相位仅配合目标保持，此时忽略恢复时间。拟合或独立标定请设非零渐关和恢复。CSV 表头 frequency_MHz,amplitude_DAC').pack(anchor='w')
        ttk.Label(box,text='速度与加速度按实际频率差分核验。仅清空对照省去移动，匹配静态相位时原位段会有微小调频。超限拒绝输出。').pack(anchor='w')
    line=row()
    ttk.Checkbutton(line,text='单音振幅',variable=showamp,command=redraw).pack(side='right')
    ttk.Button(line,text='导出扫频 CSV…',command=save).pack(side='right',padx=5)
    ttk.Label(box,textvariable=status,wraplength=910,foreground='#155375').pack(anchor='w')
    cv=tk.Canvas(box,height=195,bg='white',highlightthickness=0)
    cv.pack(fill='both',expand=True,pady=6);cv.bind('<Configure>',redraw)
    if view:return top
    def settings():
        return dict({k:v.get() for k,v in fields.items()},cal=cal if fields['amp'].get()==AMP[2] else [],algorithm=page.vars['algorithm'].get())
    def valid():
        return (page.bank is bank and page.plan is original and page.snapshot()==key and page.key==key and
                not page.edit_blocked())
    def change(*_):
        nonlocal result
        result=None;cv.delete('all');apply.state(['disabled']);status.set('参数已变化，请重新计算')
    def calculate():
        nonlocal result
        if not valid():return status.set('工作台或预览已变化，请关闭重开')
        opt=settings()
        change();calc.state(['disabled']);status.set('正在合成和检查实际采样…')
        q=queue.Queue()
        def work():
            try:q.put(synth(base,bank,opt))
            except Exception as exc:q.put(exc)
        def poll():
            nonlocal result
            if not top.winfo_exists():return
            if q.empty():return top.after(35,poll)
            calc.state(['!disabled']);item=q.get()
            if not valid() or opt!=settings():return status.set('设置已变化，未应用。请重新计算')
            if isinstance(item,Exception):return status.set(str(item))
            result=item;status.set(report(item));redraw();apply.state(['!disabled'])
        threading.Thread(target=work,daemon=True).start();poll()
    def use():
        if not result or not valid() or result.trial!=settings():return status.set('设置已变化，请重新计算')
        page.plan=result
        page.arm.state(['disabled' if page.active else '!disabled'])
        page.mode.current(0)
        page.summary.config(text=f"单次对照 · {result.trial['arm']} · {result.trial['end']} · 峰值 {result.peak:.0f} DAC")
        page.note.config(text=report(result).splitlines()[1]+'   ②可还原标准预览')
        page.draw();page.app.listener.schedule_paint()
        top.destroy()
    calc=ttk.Button(line,text='计算对照',command=calculate);calc.pack(side='left')
    apply=ttk.Button(line,text='应用至单次预览',command=use,state='disabled');apply.pack(side='left',padx=6)
    ttk.Label(line,text='功率和频谱请在应用后打开「波形分析」选择 S1').pack(side='left')
    for v in fields.values():v.trace_add('write',change)
    return top

