"""Read-only offline analysis of final DMA buffers. Does not open a card."""
import ctypes as c
import csv, math, queue, threading, zlib
from pathlib import Path
from types import SimpleNamespace as NS
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

W,H=448,196
def packet(p):
    return p if isinstance(p,tuple) else p.first

def band(p,ch):
    axis=packet(p)[3][ch]
    f=[axis] if isinstance(axis,(float,int)) and axis else list(axis or ())
    if not isinstance(p,tuple):f+=list(p.final[3][ch])
    ny=packet(p)[0].rate/2e6
    if not f:return 0,ny
    a,b=min(f)/1e6,max(f)/1e6
    pad=max(2,(b-a)*.1)
    return max(0,a-pad),min(ny,b+pad)

def prepare(p):
    base,mask,span,_=packet(p)
    buffers=(base,) if isinstance(p,tuple) else p.segments
    width=len(base.order)
    for b in buffers:
        if b.rate!=base.rate or tuple(b.order)!=tuple(base.order) or len(b)%width or zlib.crc32(b)!=b.wave_crc:
            raise ValueError('段数据、交织顺序或 CRC 不一致，请重新生成')
    data=buffers[len(buffers)//2]
    frames=len(data)//width
    raw=memoryview(data).cast('B')
    context=0
    if len(buffers)>1:
        context=min(max(32,frames//10),round(base.rate*.0001),len(base)//width,len(buffers[-1])//width)
        size=context*width*2
        raw=b''.join((memoryview(base).cast('B')[-size:],raw,memoryview(buffers[-1]).cast('B')[:size]))
    else:raw=bytes(raw)
    return NS(raw=raw,frames=frames,order=tuple(base.order),span=span,fs=base.rate,context=context,
              marks=getattr(p,'steps',()),clear=getattr(p,'clear',0),clear_only=getattr(p,'clear_only',False),crc=data.wave_crc,mask=mask)

def measure(s,ch,n,lo,hi,view=None):
    if ch not in s.order or not s.mask&(1<<ch):raise ValueError('所选通道未启用')
    if n not in (256,512,1024,2048,4096,8192,16384):raise ValueError('FFT 长度不支持')
    if not 0<=lo<hi<=s.fs/2e6:raise ValueError(f'频率范围应在 0 到 {s.fs/2e6:g} MHz 内，且起点小于终点')
    if hi-lo<s.fs/n/1e6:raise ValueError('频段小于一个 FFT 频率间隔，请增大 FFT 长度或加宽频段')
    frames=s.frames+2*s.context
    left,right=view or (0,frames)
    if not 0<=left<right<=frames or len(s.raw)!=frames*2*len(s.order):raise ValueError('样本范围错误')
    dll=c.CDLL(str(Path(__file__).with_suffix('.dll')))
    fn=dll.analyze
    fn.argtypes=[c.c_char_p]+[c.c_int]*8+[c.c_double]*3+[c.c_void_p]*4
    fn.restype=c.c_int
    stats=(c.c_double*3)()
    traces=(c.c_double*(3*W))()
    mag=(c.c_float*(W*H))()
    bins=(c.c_int*(W*H))()
    scale=s.span[ch]/32767
    def run(a,b,columns,rows):
        if fn(s.raw,frames,len(s.order),s.order.index(ch),a,b,n,columns,rows,
              lo*1e6/s.fs,hi*1e6/s.fs,scale,stats,traces,mag,bins):raise ValueError('频谱计算失败')
        return NS(peak=int(stats[0]),rails=int(stats[1]),rms=stats[2],mw=stats[2]**2/50000)
    # Summary always describes the exact selected segment, excluding its neighbours.
    before=run(0,s.context,1,1) if s.context else None
    after=run(frames-s.context,frames,1,1) if s.context else None
    main=run(s.context,s.context+s.frames,1,1)
    sweep=waiting=recovery=gate=None
    if len(s.marks)==3:
        g,m,r=s.marks
        wait=m if s.clear_only else s.clear
        if g:gate=run(s.context,s.context+g,1,1)
        if wait:waiting=run(s.context+g,s.context+g+wait,1,1)
        if m>wait:sweep=run(s.context+g+wait,s.context+g+m,1,1)
        if r:recovery=run(s.context+g+m,s.context+g+m+r,1,1)
    visible=run(left,right,W,H)
    palette=[(9,20,39),(21,53,95),(29,127,165),(36,202,177),(250,219,96),(255,249,225)]
    colors=[]
    for i in range(256):
        k=min(4,i//51)
        colors.append(bytes(round(a+(b-a)*(i/51-k)) for a,b in zip(palette[k],palette[k+1])))
    ppm=f'P6\n{W} {H}\n255\n'.encode()+b''.join(colors[max(0,min(255,round((db(v)+90)*255/90)))] for v in mag)
    return NS(s=s,ch=ch,n=n,lo=lo,hi=hi,left=left,right=right,scale=scale,stats=main,sweep=sweep,gate=gate,waiting=waiting,recovery=recovery,
              before=before,after=after,visible=visible,traces=traces,mag=mag,bins=bins,ppm=ppm,colors=colors)

def db(v):return 20*math.log10(max(1e-12,v/32767))
def usec(d,i):return (d.left+(d.right-d.left)*i/W-d.s.context)*1e6/d.s.fs

def save_csv(d,path):
    with open(path,'w',newline='',encoding='utf-8-sig') as f:
        out=csv.writer(f)
        out.writerow(['CH','CRC32','start_us','end_us','min_DAC','max_DAC','power_mW_50ohm','band_peak_MHz','band_peak_DAC'])
        for x in range(W):
            j=max(range(x,W*H,W),key=d.mag.__getitem__)
            out.writerow([d.ch,f'{d.s.crc:08X}',usec(d,x),usec(d,x+1),*d.traces[x*3:x*3+3],
                          d.bins[j]*d.s.fs/1e6/d.n,d.mag[j]])

X=78
def draw(cv,d):
    cv.delete('all')
    def text(x,y,t,anchor='w',color='#b8cfe1'):
        cv.create_text(x,y,text=t,anchor=anchor,fill=color,font=('Microsoft YaHei UI',9))
    def line(*p,color='#284155',**kw):cv.create_line(*p,fill=color,**kw)
    def axis(top,height,lower,upper,steps):
        for j in range(steps+1):
            y=top+height*j/steps
            text(X-8,y,f'{upper-(upper-lower)*j/steps:.4g}','e')
            if top>200:line(X,y,X+2*W,y)
    cv.photo=tk.PhotoImage(master=cv,data=d.ppm,format='PPM').zoom(2,1)
    cv.create_image(X,25,image=cv.photo,anchor='nw')
    text(10,10,'MHz')
    axis(25,H,d.lo,d.hi,4)
    text(X,10,f'Hann · {d.n} 点   /   窗长 {d.n*1e6/d.s.fs:g} µs   /   频率间隔 {d.s.fs/d.n/1e3:g} kHz')
    text(X+2*W-245,10,'−90','e')
    for j in range(180):
        x=X+2*W-239+j
        line(x,5,x,16,color='#'+d.colors[round(255*j/179)].hex())
    text(X+2*W,10,'0 dBFS','e')
    peak=max(1,d.visible.peak)
    power=max(1e-9,max(d.traces[2::3]))
    text(10,237,'DAC')
    text(10,333,'mW')
    axis(252,62,-peak,peak,2)
    axis(348,64,0,power,2)
    voltage=[];watts=[]
    for k in range(W):
        x=X+k*2+1
        a,b,mw=d.traces[k*3:k*3+3]
        line(x,283-a*31/peak,x,283-b*31/peak,color='#5bc1f5',width=2)
        voltage.extend((x,283-(a+b)*15.5/peak))
        watts.extend((x,412-64*mw/power))
    line(*voltage,color='#5bc1f5')
    line(*watts,color='#54e0bd',width=2)
    for j in range(9):
        x=X+W*j/4
        text(x,428,f'{usec(d,W*j/8):.5g}','center')
    text(12,428,'µs')
    marks=[(0,'段首'),(d.s.frames,'段尾')]
    if len(d.s.marks)==3:
        g,m,r=d.s.marks
        if g and (d.s.clear or d.s.clear_only):marks.append((g,'清空等待'))
        if g+d.s.clear and not d.s.clear_only:marks.append((g+d.s.clear,'扫频开始'))
        if g+m<d.s.frames:marks.append((g+m,'恢复' if r else '补齐'))
    last=-100
    for i,name in sorted(marks):
        x=X+(d.s.context+i-d.left)*2*W/(d.right-d.left)
        if X<=x<=X+2*W:
            line(x,25,x,412,color='#ffb86c',dash=(3,4))
            if x-last>72:
                text(x,235,name,'e' if x>X+2*W-60 else 'w','#ffce8a')
                last=x

def snapshot(p):
    # Copy only published samples, never touch the board or modify DMA metadata.
    from copy import deepcopy
    copies={}
    def freeze(b):
        if id(b) not in copies:
            buf=(c.c_int16*len(b)).from_buffer_copy(b)
            buf.rate=b.rate
            buf.order=tuple(b.order)
            expected=getattr(b,'wave_crc',None)
            buf.wave_crc=zlib.crc32(buf) if expected is None else expected
            copies[id(b)]=buf
        return copies[id(b)]
    def static(item):
        b,mask,span,axes=item
        return freeze(b),mask,tuple(span),deepcopy(axes)
    if isinstance(p,tuple):return static(p)
    return NS(first=static(p.first),final=static(p.final),
              segments=tuple(freeze(b) for b in p.segments),steps=tuple(p.steps),clear=getattr(p,'clear',0),clear_only=getattr(p,'clear_only',False))

def open_dialog(app):
    from segment_check import available
    if app.closing:return
    previous=getattr(app,'analysis_window',None)
    if previous and previous.top.winfo_exists():
        previous.top.lift()
        if not previous.busy:previous.refresh()
        return previous
    def sources():
        live=app.player.active_packet if app.player.running else None
        recent=getattr(getattr(app.listener,'session',None),'plan',None) if app.move.active else None
        items=[]
        hint='可打开静态 BIN 文件'
        if live is not None:
            items.append(('输出',('打开时的播放波形快照',snapshot(live))))
        if recent is not None and getattr(recent,'segments',None):
            items.append(('最近',('最近生成的 S1 · 未核实触发',snapshot(recent))))
        try:
            for k,(name,plan) in available(app).items():
                if k==0 and live is not None and packet(plan)[0] is live[0]:continue
                items.append((k,(name+' · 预览',plan)))
        except Exception as exc:hint=str(exc)
        return items,hint
    items,hint=sources()
    app.analysis_window=Window(app.root,items,hint,sources)
    return app.analysis_window

class Window:
    def __init__(self,root,items,hint='',sources=None):
        self.sources=sources
        self.items=items
        self.busy=False
        self.d=self.source=self.last=None
        self.start=None
        self.view=None
        t=self.top=tk.Toplevel(root)
        t.title('波形分析 · 只读 DAC 样本')
        t.transient(root)
        t.protocol('WM_DELETE_WINDOW',self.close)
        t.bind('<Escape>',lambda e:self.close())
        from viewport import Viewport
        self.viewport=Viewport(t,min(1040,t.winfo_screenwidth()-60),min(670,t.winfo_screenheight()-100))
        def row():
            box=ttk.Frame(self.viewport.body);box.pack(fill='x',padx=10,pady=3);return box
        bar=row()
        self.pick=ttk.Combobox(bar,width=33,state='readonly')
        self.pick.pack(side='left')
        self.pick.bind('<<ComboboxSelected>>',self.select)
        self.controls=[self.pick]
        def button(label,action):
            w=ttk.Button(bar,text=label,command=action)
            w.pack(side='left',padx=3);self.controls.append(w)
        if sources:button('刷新快照',self.refresh)
        button('打开静态 BIN…',self.load)
        self.channel=ttk.Combobox(bar,state='readonly',width=5)
        self.channel.pack(side='left',padx=5)
        self.channel.bind('<<ComboboxSelected>>',self.reset_band)
        ttk.Label(bar,text='FFT').pack(side='left')
        self.fft=ttk.Combobox(bar,state='readonly',width=6,values=[256,512,1024,2048,4096,8192,16384])
        self.fft.set(4096);self.fft.pack(side='left',padx=4)
        self.fft.bind('<<ComboboxSelected>>',self.compute)
        self.controls.extend([self.channel,self.fft])
        button('导出 CSV…',self.export)
        bar=row()
        self.freq=[]
        for name in ['频段 MHz','至']:
            ttk.Label(bar,text=name).pack(side='left')
            v=ttk.Entry(bar,width=10);v.pack(side='left',padx=4)
            v.bind('<Return>',self.compute);self.freq.append(v);self.controls.append(v)
        button('应用频段',self.compute)
        button('自动频段',self.reset_band)
        button('全频',lambda:self.reset_band(full=True))
        button('完整时间',self.reset_time)
        ttk.Label(bar,text='横拖放大时间 · 右键还原').pack(side='left',padx=6)
        self.summary=ttk.Label(row(),text=hint,foreground='#115875')
        self.summary.pack(side='left')
        self.compare=ttk.Label(row(),text='S1 使用「一维重排列设置」中 ② 查表 / 预览 的结果')
        self.compare.pack(side='left')
        self.cv=tk.Canvas(self.viewport.body,width=1010,height=444,bg='#091427',highlightthickness=0)
        self.cv.pack(padx=8,pady=3)
        self.cv.bind('<Motion>',self.hover)
        self.cv.bind('<ButtonPress-1>',self.begin)
        self.cv.bind('<B1-Motion>',self.drag)
        self.cv.bind('<ButtonRelease-1>',self.zoom)
        self.cv.bind('<Button-3>',self.reset_time)
        self.info=ttk.Label(row(),text='移动鼠标查看频率、振幅和功率')
        self.info.pack(side='left')
        ttk.Label(row(),text='只读内存快照，不回读板卡，不跟随段切换。50 Ω 理想负载估算，非实测光功率。预览与实际播放可能不同。').pack(side='left')
        if items:self.populate(self.preferred())
    def preferred(self):
        if self.items[0][0] in ('输出','最近'):return 0
        return next((j for j,(k,_) in enumerate(self.items) if k==1),0)
    def refresh(self):
        if self.busy or not self.sources:return
        items,hint=self.sources()
        if not items:
            self.info.config(text='无新快照，保留原图。'+hint)
            return
        self.items=items
        self.populate(self.preferred())
    def close(self):
        if not self.busy:self.top.destroy()
    def populate(self,i):
        self.pick.config(values=[f'S{k}  {label}' if isinstance(k,int) else label for k,(label,p) in self.items])
        self.pick.current(i);self.select()
    def load(self):
        import wave_files as wf
        path=filedialog.askopenfilename(parent=self.top,filetypes=[('静态阵列','*.bin *.json')])
        if not path:return
        try:
            cfg,path=wf.static_source(path,external=True)
            p=wf.load_static(cfg,source=path,external=True)[0]
        except Exception as e:return messagebox.showerror('静态 BIN 读取失败',str(e),parent=self.top)
        self.items=[item for item in self.items if item[0] is not None]
        self.items.append((None,(path.name,p)));self.populate(len(self.items)-1)
    def select(self,e=None):
        self.view=None
        self.last=self.source=None
        self.p=self.items[self.pick.current()][1][1]
        b,mask,_,_=packet(self.p)
        self.channel.config(values=[f'CH{i}' for i in b.order if mask>>i&1])
        self.channel.current(0)
        self.reset_band()
    def reset_band(self,e=None,full=False):
        if not self.channel.get() or self.busy:return
        ch=int(self.channel.get()[-1])
        limits=(0,packet(self.p)[0].rate/2e6) if full else band(self.p,ch)
        for field,v in zip(self.freq,limits):
            field.delete(0,'end');field.insert(0,f'{v:.10g}')
        self.compute()
    def compute(self,e=None):
        if self.busy or not self.channel.get():return
        try:lo,hi=[float(v.get()) for v in self.freq]
        except ValueError:return self.info.config(text='请输入有效频段')
        ch=int(self.channel.get()[-1]);n=int(self.fft.get())
        self.busy=True
        self.d=None
        self.summary.config(text='正在校验并分析 DAC 数据…')
        self.compare.config(text='')
        self.cv.delete('all')
        for w in self.controls:w.state(['disabled'])
        q=queue.Queue()
        def work():
            try:
                source=self.source if self.p is self.last else prepare(self.p)
                q.put(measure(source,ch,n,lo,hi,self.view))
            except Exception as exc:q.put(exc)
        def poll():
            if q.empty():return self.top.after(20,poll)
            self.busy=False
            for w in self.controls:w.state(['!disabled'])
            d=q.get()
            if isinstance(d,Exception):
                self.summary.config(text='分析失败，请检查输入')
                return self.info.config(text=str(d))
            self.source,self.last,self.d=d.s,self.p,d
            s=d.s;a=d.stats
            self.summary.config(text=f'CH{d.ch}   {s.fs/1e6:g} MS/s   ±{s.span[ch]} mV   {s.frames:,} 点   {s.frames*1e6/s.fs:g} µs   CRC {s.crc:08X}    整段峰值 {a.peak} DAC    触顶 {a.rails} 点    RMS {a.rms:.4g} mV')
            parts=[f'整段均功率 {a.mw:.5g} mW']
            if d.before:
                parts.append(f'前段末尾 {d.before.mw:.5g} mW')
                if d.gate:parts.append(f'渐关 {d.gate.mw:.5g} mW')
                if d.waiting:parts.append(f'等待 {d.waiting.mw:.5g} mW')
                if d.sweep:
                    parts.append(f'扫频 {d.sweep.mw:.5g} mW')
                    if d.before.mw:parts.append(f'相对前段 {(d.sweep.mw/d.before.mw-1)*100:+.2f}%')
                if d.recovery:parts.append(f'恢复 {d.recovery.mw:.5g} mW')
                parts.append(f'后段开头 {d.after.mw:.5g} mW')
            self.compare.config(text='    '.join(parts),wraplength=940,foreground='#a03224' if a.rails else '#165f4e')
            self.info.config(text='移动鼠标查看频带峰值与功率。橙线标记边界。短于 FFT 窗长的变化会被平滑，边界处可能包含相邻段样本。')
            draw(self.cv,d)
        threading.Thread(target=work,daemon=True).start()
        poll()
    def export(self):
        if not self.d:return
        path=filedialog.asksaveasfilename(parent=self.top,defaultextension='.csv',filetypes=[('CSV','*.csv')])
        if path:
            try:save_csv(self.d,path)
            except OSError as exc:messagebox.showerror('导出失败',str(exc),parent=self.top)
    def hover(self,e):
        d=self.d
        self.cv.delete('cursor')
        if not d or not X<=e.x<X+2*W:return
        x=(e.x-X)//2;y=e.y-25
        a,b,mw=d.traces[x*3:x*3+3]
        t=f'{usec(d,x):.6g} ~ {usec(d,x+1):.6g} µs    DAC {int(a)} ~ {int(b)}    {mw:.5g} mW'
        if 0<=y<H:
            j=y*W+x
            v=d.mag[j]
            t+=f'    {d.bins[j]*d.s.fs/d.n/1e6:.7g} MHz    峰幅 {v:.4g} DAC / {v*d.scale:.4g} mV    {db(v):.1f} dBFS'
        self.info.config(text=t)
        self.cv.create_line(e.x,25,e.x,412,fill='white',tags='cursor')
    def begin(self,e):
        if self.d:self.start=max(0,min(2*W,e.x-X))
    def drag(self,e):
        if self.start is None:return
        self.cv.delete('selection')
        self.cv.create_rectangle(X+self.start,25,max(X,min(X+2*W,e.x)),412,outline='#fcd571',tags='selection')
    def zoom(self,e):
        self.cv.delete('selection')
        if self.start is None or not self.d:return
        a,b=sorted([self.start,max(0,min(2*W,e.x-X))])
        self.start=None
        d=self.d
        if b-a<5:return
        left,right=[d.left+round(i*(d.right-d.left)/(2*W)) for i in (a,b)]
        if right-left<32:return
        self.view=(left,right);self.compute()
    def reset_time(self,e=None):
        if not self.busy:self.view=None;self.compute()
