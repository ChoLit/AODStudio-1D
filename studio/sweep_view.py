"""Motion settings and frequency traces for offline inspection."""
import tkinter as tk
from tkinter import ttk
import math,colorsys
from move_bank import CURVES,formula
from move_plan import progress

def configure(page):
    if page.app.move.edit_blocked():return
    if not page.steps:return page.build()
    bank=page.app.move.bank
    if not bank:return page.build()
    spec=bank.spec
    try:direct=page.return_spec()
    except ValueError as exc:page.note.config(text=str(exc));return
    rows=[[s.us,*(s.curve or (spec['kind'],spec['ramp']))] for s in page.steps]
    top=tk.Toplevel(page)
    top.title('一维定向搬运 · 预计算')
    top.transient(page.winfo_toplevel())
    top.grab_set()
    top.bind('<Escape>',lambda e:top.destroy())
    box=ttk.Frame(top,padding=14);box.pack()
    hint='每步去程和返程共用曲线与时间。到达后保持，等待下一次触发。'
    if direct=='jump':hint='仅生成去程。末端保持至下一次触发，直接切回初态，无返程扫频，输出可能跳变。'
    elif direct:
        us_back,k_back,r_back=direct
        extra=f'（单侧 {r_back:g}%）' if k_back==3 else ''
        hint=f'下方仅设置去程。末端等触发后直接返回初态，{us_back:g} µs，{CURVES[k_back]}{extra}。'
    ttk.Label(box,text=hint).pack(anchor='w')
    line=ttk.Frame(box);line.pack(fill='x',pady=10)
    step=ttk.Combobox(line,values=[f'{i} → {i+1}' if direct else f'{i} ↔ {i+1}' for i in range(len(rows))],width=9,state='readonly')
    kind=ttk.Combobox(line,values=CURVES,state='readonly',width=12)
    us=tk.StringVar();ramp=tk.StringVar()
    duration=ttk.Entry(line,textvariable=us,width=10)
    accel=ttk.Entry(line,textvariable=ramp,width=7)
    for title,w in zip(('步骤','曲线','时间 µs','单侧加速 %'),(step,kind,duration,accel)):
        ttk.Label(line,text=title).pack(side='left',padx=4);w.pack(side='left')
    cv=tk.Canvas(box,width=640,height=155,bg='white',highlightthickness=0);cv.pack(fill='x')
    note=ttk.Label(box,wraplength=630);note.pack(anchor='w',pady=8)
    def changed(*_):
        k=kind.current()
        if k<0:return
        accel.config(state='normal' if k==3 else 'disabled')
        rows[step.current()]=[us.get(),k,ramp.get()]
        cv.delete('all')
        try:
            t,_,r=validate(rows[step.current()])
            actual=round(t*spec['rate']/32e6)*32e6/spec['rate']
            cv.create_line(*[v for j in range(301) for v in (24+2*j,125-110*progress(j/300,k,r/100))],fill='#09679b',width=3)
            cv.create_text(22,140,text='0 µs')
            cv.create_text(624,140,anchor='e',text=f'{actual:g} µs')
            cv.create_text(24,15,anchor='w',text='归一化位移 · 补偿前')
            note.config(text=formula(k,r))
        except ValueError as e:note.config(text=str(e))
    def validate(row):
        t,k,r=row
        t=float(t);r=float(r) if k==3 else 15.
        if not 1<=t<=40960 or not 0<r<=50:raise ValueError('时间 1–40960 µs，单侧加速占比大于 0 且不超过 50%')
        return t,k,r
    def load(*_):
        t,k,r=rows[step.current()]
        kind.current(k);us.set(t);ramp.set(r);changed()
    def apply(all_steps=False):
        try:
            if all_steps:
                row=rows[step.current()]
                validate(row)
                rows[:]=[row[:] for _ in rows]
                note.config(text='已套用到全部步骤，点击生成后生效。');return
            values=[validate(row) for row in rows]
        except ValueError as e:note.config(text=str(e));return
        if page.app.move.edit_blocked() or page.app.move.bank is not bank:return top.destroy()
        for st,(t,k,r) in zip(page.steps,values):
            st.us=str(t);st.curve=(k,r)
        top.destroy();page.invalidate();page.render(page.index);page.build()
    step.bind('<<ComboboxSelected>>',load);kind.bind('<<ComboboxSelected>>',changed)
    for v in (us,ramp):v.trace_add('write',changed)
    step.current(page.index);load()
    bar=ttk.Frame(box);bar.pack(fill='x')
    for label,fn in [('仅套用全部去程' if direct else '时间与曲线套用全部',lambda:apply(True)),('确认并生成',apply),('取消',top.destroy)]:
        ttk.Button(bar,text=label,command=fn).pack(side='left',padx=3)
    return top

def show(owner,seg):
    k,r,g,total,channels=seg.trace
    m,rate=seg.sweep,seg.buf.rate
    top=tk.Toplevel(owner)
    owner.graph=top
    top.title(f'S{seg.index} · {seg.label} · 计算轨迹 · CRC {seg.buf.wave_crc:08X}')
    top.bind('<Escape>',lambda e:owner.app.stop() if owner.app.busy or owner.app.player.running else top.destroy())
    bar=ttk.Frame(top,padding=8);bar.pack(fill='x')
    ch=ttk.Combobox(bar,state='readonly',values=[f'CH{i}' for i in channels],width=6);ch.current(0);ch.pack(side='left')
    tone=ttk.Combobox(bar,state='readonly',width=26);tone.pack(side='left',padx=6)
    full=tk.BooleanVar(value=False)
    ttk.Checkbutton(bar,text='显示整段',variable=full,command=lambda:draw()).pack(side='left')
    name=CURVES[k]+(f' {r:g}%' if k==3 else '')
    ttk.Label(bar,text=f'{name}   扫频 {m*1e6/rate:g} µs   整段 {seg.frames*1e6/rate:g} µs').pack(side='right')
    cv=tk.Canvas(top,width=820,height=420,bg='white',highlightthickness=0);cv.pack(fill='both',expand=True)
    info=ttk.Label(top,padding=7,text='含相位补偿的计算频率 · 指向曲线查看数值 · 灰区为扫频以外时段');info.pack(anchor='w')
    def pairs():return channels[list(channels)[ch.current()]]
    def select(*_):
        tone.config(values=['全部频点']+[f'{j+1}  {a[0]/1e6:g} → {b[0]/1e6:g}' for j,(a,b) in enumerate(pairs())])
        tone.current(0);draw()
    def draw(*_):
        cv.delete('all')
        left,right,up,low=108,max(180,cv.winfo_width()-44),36,max(100,cv.winfo_height()-52)
        start,end=(0,seg.frames) if full.get() else (g,g+m)
        def x(i):return left+(right-left)*(i-start)/(end-start)
        def smooth(u):return u**3*(10+u*(-15+6*u))
        samples=[g+round(j*(m-1)/600) for j in range(601)]
        samples=sorted(set([start,end]+samples+[g+m]))
        traces=[]
        for j,(a,b) in enumerate(pairs(),1):
            if tone.current() and tone.current()!=j:continue
            df=b[0]/rate-a[0]/rate
            err=math.remainder(a[2]-b[2]+math.tau*df*(total-g-m),math.tau)/math.tau
            if hasattr(seg,'aligned'):
                cycles=lambda phase:math.remainder(phase,math.tau)/math.tau
                err=math.remainder(cycles(a[2])-cycles(b[2])+a[0]/rate*(g+m)+df*total+b[0]/rate*(seg.frames-g-m),1) if seg.aligned else 0
            def f(i):
                if i<0:return a[0]
                if i>=m:return b[0]
                return a[0]+rate*(df*progress(i/(m-1),k,r/100)-err*(smooth((i+1)/m)-smooth(i/m)))
            traces.append((j,[f(i-g)/1e6 for i in samples]))
        lo=min(min(v) for _,v in traces);hi=max(max(v) for _,v in traces)
        pad=max(.00001,(hi-lo)*.07);lo-=pad;hi+=pad
        def y(v):return low-(low-up)*(v-lo)/(hi-lo)
        for a,b in [(start,g),(g+m,end)]:
            if b>a:cv.create_rectangle(x(a),up,x(b),low,fill='#edf1f6',outline='')
        for j in range(7):
            v=lo+(hi-lo)*j/6;i=start+(end-start)*j/6
            cv.create_line(left,y(v),right,y(v),fill='#dbe3eb')
            cv.create_text(left-8,y(v),anchor='e',text=f'{v:.6f}')
            cv.create_text(x(i),low+15,text=f'{(i-start)*1e6/rate:.3f}')
        cv.create_text(left,16,anchor='w',text='频率 / MHz')
        cv.create_text((left+right)/2,low+37,text=('段内' if full.get() else '扫频')+'时间 / µs')
        for j,values in traces:
            color='#%02x%02x%02x'%tuple(int(c*255) for c in colorsys.hsv_to_rgb((.55+j*.618)%1,.83,.68))
            cv.create_line(*[v for i,h in zip(samples,values) for v in (x(i),y(h))],fill=color,width=2)
        def hover(e):
            i=min(range(len(samples)),key=lambda i:abs(x(samples[i])-e.x))
            j,values=min(traces,key=lambda item:abs(y(item[1][i])-e.y))
            info.config(text=f'{ch.get()}   #{j}   段内 {(samples[i])*1e6/rate:.4f} µs     {values[i]:.8f} MHz    ·  计算采样点，非实测')
        cv.bind('<Motion>',hover)
    ch.bind('<<ComboboxSelected>>',select);tone.bind('<<ComboboxSelected>>',draw)
    cv.bind('<Configure>',draw);select()

def show_plan(owner,plan):
    from types import SimpleNamespace
    if hasattr(plan,'trial'):
        from motion_trial import dialog
        owner.graph=dialog(owner.app.move,plan)
        return
    g,m,_=plan.steps
    wait=getattr(plan,'clear',0)
    g+=wait;m-=wait
    tones=plan.first[0].tone_rows[plan.ch]
    pairs=tuple((tones[i],tones[j]) for i,j in sorted(plan.moves.items()))
    if not pairs:return
    seg=SimpleNamespace(index=1,label='重排列 · 保留的原子',frames=plan.frames,sweep=m,
                        buf=plan.segments[1],trace=(plan.kind,plan.ramp*100,g,m/2,{plan.ch:pairs}),
                        aligned=plan.restore)
    show(owner,seg)
