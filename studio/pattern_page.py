"""Time-integrated CH0/CH1 line scan using the FieldLab raster kernel."""
import base64,ctypes as c,math,queue,threading,zlib
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
from generator import allocate,FS
from native_lib import resolve
from diagnostics import log
from plot_view import Plot,Series
from plot_scale import axes
from comparison import palette

N=184
LINE=12288
MODES=('自动','亮图案','暗图案')
DEFAULT=dict(mode='自动',cut='12',binary=False,flipx=False,flipy=False,center0='88',center1='101.625',span='24',gain='100',range0='2500',range1='2500',legacy_rms=False)
GDI_INPUT=c.c_uint64*4

def read_image(path):
    """Windows GDI+ decoder. Return a letterboxed BGRA thumbnail, preserving alpha."""
    gd=c.WinDLL('gdiplus.dll')
    token=c.c_size_t()
    opt=GDI_INPUT(1,0,0,0)
    ptr=c.c_void_p
    src,dest,g=ptr(),ptr(),ptr()
    def run(fn,*args):
        status=getattr(gd,fn)(*args)
        if status:raise ValueError(f'图片读取失败 ({fn} {status})，请使用 PNG、JPEG 或 BMP')
    run('GdiplusStartup',c.byref(token),c.byref(opt),None)
    try:
        run('GdipLoadImageFromFile',c.c_wchar_p(str(path)),c.byref(src))
        width,height=c.c_uint(),c.c_uint()
        run('GdipGetImageWidth',src,c.byref(width))
        run('GdipGetImageHeight',src,c.byref(height))
        w,h=width.value,height.value
        if not w or not h or w*h>64000000:raise ValueError('图片为空或超过 6400 万像素')
        scale=N/max(w,h)
        dw,dh=max(1,round(w*scale)),max(1,round(h*scale))
        buf=(c.c_ubyte*(4*N*N))()
        run('GdipCreateBitmapFromScan0',N,N,N*4,0x26200A,buf,c.byref(dest))
        run('GdipGetImageGraphicsContext',dest,c.byref(g))
        run('GdipSetInterpolationMode',g,7 if scale<1 else 5)
        run('GdipSetPixelOffsetMode',g,4)
        run('GdipDrawImageRectI',g,src,(N-dw)//2,(N-dh)//2,dw,dh)
        run('GdipFlush',g,1)
        return bytes(buf)
    finally:
        if g:gd.GdipDeleteGraphics(g)
        if dest:gd.GdipDisposeImage(dest)
        if src:gd.GdipDisposeImage(src)
        gd.GdiplusShutdown(token)

def target(buf,o):
    if len(buf)!=N*N*4:raise ValueError('缩略图数据不完整')
    cut=int(o['cut'])
    if not 0<=cut<=255 or o['mode'] not in MODES:raise ValueError('阈值范围 0–255')
    lum=[(29*b+150*g+77*r+128)//256 for b,g,r in zip(buf[::4],buf[1::4],buf[2::4])]
    alpha=buf[3::4]
    visible=[i for i,a in enumerate(alpha) if a>127]
    if not visible:raise ValueError('图片完全透明或透明度过高')
    xs=[i%N for i in visible]
    x0,x1=min(xs),max(xs)
    y0,y1=visible[0]//N,visible[-1]//N
    edge=[lum[i] for i in visible if i%N in (x0,x1) or i//N in (y0,y1)]
    # A mostly transparent canvas often has a bright opaque logo.
    translucent=len(visible)<.88*(x1-x0+1)*(y1-y0+1)
    dark=(sum(lum[i] for i in visible)/len(visible)<128 if translucent else sum(edge)/len(edge)>127)
    if o['mode']!='自动':dark=o['mode']=='暗图案'
    values=bytearray(N*N)
    for i,(v,a) in enumerate(zip(lum,alpha)):
        t=round((255-v if dark else v)*a/255)
        if t and t>=cut:values[i]=255 if o['binary'] else t
    if not any(values) and o['mode']=='自动' and dark and min(alpha)==0:
        return target(buf,dict(o,mode='亮图案'))
    if not any(values):raise ValueError('目标为空，请切换亮/暗图案或降低阈值')
    return bytes(values),('暗图案' if dark else '亮图案')

def synthesize(buf,o,rate,layout,correction=None,profile=None):
    if rate!=FS:raise ValueError('逐行扫描需要 512 MS/s，请先调整顶部采样率')
    if layout not in (0,3,15):raise ValueError('图案需 CH0 和 CH1，请选择自动、CH0+CH1 或四路交织')
    gain,span=float(o['gain']),float(o['span'])
    centers=[float(o[k]) for k in ('center0','center1')]
    if not 1<=gain<=100 or not 12<=span<=34:raise ValueError('幅度上限为 1–100%，跨度为 12–34 MHz')
    ranges=[int(o[k]) for k in ('range0','range1')]+[80,80]
    if not all(80<=v<=2500 for v in ranges):raise ValueError('两路量程均为 80–2500 mV')
    values,mode=target(buf,o)
    freq=[]
    for ch,center in enumerate(centers):
        width=span*(22.785/22.98 if ch else 1.)
        direction=-1 if o['flipx' if ch else 'flipy'] else 1
        if not 0<center-width/2<center+width/2<=200:raise ValueError('实际扫描频率需在 (0, 200] MHz')
        freq.append([(center+direction*width*(i/(N-1)-.5))*1e6 for i in range(N)])
    fast=resolve('fast.dll')
    raster=fast.raster
    raster.argtypes=[c.c_void_p,c.c_int,c.c_int]+[c.c_void_p]*6
    raster.restype=c.c_int
    def vec(items):return (c.c_double*len(items))(*items)
    cap=32767*gain/100
    # raster reserves two peak codes and one RMS code before rounding.
    limits=[cap,cap/2] if o['legacy_rms'] else [round(cap)+2,round(cap)+1]
    gx=gy=[1.]*N
    caps=limits*2
    if profile:
        validate_profile(profile)
        gx,gy=profile['weights']
        caps=[min(a,b) for a,b in zip(caps,profile['limits'])]
    stats=(c.c_double*6)()
    data=allocate(N*LINE,3,FS,15)
    rc=raster(data,N,N,vec(freq[0]),vec(freq[1]),vec(gx),
              vec([gy[k%N]*math.sqrt(v/255)*(correction[k] if correction is not None else 1.) for k,v in enumerate(values)]),vec(caps),stats)
    if rc:raise ValueError(f'逐行合成失败，错误码 {rc}')
    if layout!=15:
        packed=allocate(N*LINE,3,FS,3)
        memoryview(packed).cast('B').cast('i')[:]=memoryview(data).cast('B').cast('i')[::2]
        data=packed
    if any(not 0<stats[i]<=round(cap) or not 0<stats[i+1]<=limits[1] for i in (0,3)):
        raise ValueError('图案信号为空或超过幅度限制')
    data.wave_crc=zlib.crc32(data)
    data.pattern=dict(mode=mode,options=o.copy(),active=sum(v>0 for v in values),
                      peak=[stats[0],stats[3]],rms=[stats[1],stats[4]],line_us=24,period_ms=4.416)
    return (data,3,ranges,freq+[[],[]]),values

def migrate(options):
    if set(options)==set(DEFAULT)-{'range0','range1','legacy_rms'}:
        return dict(options,range0='80',range1='80',legacy_rms=True)
    return options

def validate_profile(profile):
    if len(profile['weights'])!=2 or any(len(a)!=N or not all(0<v<=32767 for v in a) for a in profile['weights']):
        raise ValueError('图案轴向振幅无效')
    if len(profile['limits'])!=4 or not all(2<v<=32767 for v in profile['limits']):
        raise ValueError('图案幅度约束无效')

def profile_valid(d):
    if d.get('raster'):validate_profile(d['raster'])
    d=dict(d,options=migrate(d['options']))
    if d.get('correction'):
        from pattern_feedback import decode
        decode(d['correction'])
    if set(d['options'])!=set(DEFAULT):raise ValueError('图案参数不完整')
    for k,v in DEFAULT.items():
        if not isinstance(d['options'][k],type(v)):raise ValueError('图案设置格式错误')
    raw=d['pixels']
    if raw and (not isinstance(raw,str) or len(raw)>181000 or len(base64.b64decode(raw,validate=True))!=N*N*4):
        raise ValueError('图案缩略图格式错误')

class Pattern(ttk.Frame):
    def __init__(self,parent,app):
        super().__init__(parent,padding=7)
        self.app=app
        self.packet=self.buf=self.values=None
        self.raster=None
        self.correction=None
        self.iterating=False
        self.revision=0
        self.timer=None
        self.running=self.pending=self.loading=False
        self.vars={k:(tk.BooleanVar(value=v) if isinstance(v,bool) else tk.StringVar(value=v)) for k,v in DEFAULT.items()}
        def row():
            f=ttk.Frame(self)
            f.pack(fill='x',pady=3)
            return f
        def entry(f,title,k,width=7):
            ttk.Label(f,text=title).pack(side='left')
            ttk.Entry(f,textvariable=self.vars[k],width=width).pack(side='left',padx=(4,12))
        f=row()
        ttk.Button(f,text='导入图片…',command=self.choose).pack(side='left',padx=3)
        ttk.Combobox(f,textvariable=self.vars['mode'],state='readonly',values=MODES,width=9).pack(side='left',padx=6)
        entry(f,'阈值 0–255','cut',5)
        for k,t in [('binary','二值化'),('flipx','左右翻转'),('flipy','上下翻转')]:
            ttk.Checkbutton(f,text=t,variable=self.vars[k]).pack(side='left',padx=6)
        ttk.Button(f,text='重新生成',command=self.changed).pack(side='left',padx=5)
        self.filename=ttk.Label(f,width=28)
        self.filename.pack(side='left')
        f=row()
        entry(f,'CH0 纵向中心 MHz','center0',10)
        entry(f,'CH1 横向中心 MHz','center1',10)
        entry(f,'纵向跨度 MHz','span')
        entry(f,'幅度上限 %','gain',5)
        ttk.Checkbutton(f,text='旧版 RMS 限制',variable=self.vars['legacy_rms']).pack(side='left')
        f=row()
        entry(f,'CH0 ±mV','range0',5)
        entry(f,'CH1 ±mV','range1',5)
        self.rounds=tk.StringVar(value='4')
        ttk.Label(f,text='反馈轮数').pack(side='left')
        ttk.Entry(f,textvariable=self.rounds,width=4).pack(side='left',padx=5)
        from pattern_feedback import start,show
        ttk.Button(f,text='FieldLab 迭代…',command=lambda:start(self)).pack(side='left',padx=5)
        ttk.Button(f,text='实拍对比',command=lambda:show(self)).pack(side='left')
        self.feedback=ttk.Label(f,text='512 MS/s，按 Esc 停止')
        self.feedback.pack(side='left',padx=6)
        ttk.Label(row(),text='直接播放使用上方设置。FieldLab 迭代沿用本次二维均匀化的视野、量程和振幅，完成后恢复静态阵列。周期 4.416 ms。').pack(side='left')
        self.note=ttk.Label(row(),text='等待导入图片。时间积分图案仅用于显示，不能作为静态光镊。')
        self.note.pack(anchor='w')
        body=ttk.Frame(self)
        body.pack(fill='both',expand=True)
        self.pics=[]
        for title in ('输入图片 · 等比例缩放','目标光强 · 时间积分示意'):
            f=ttk.LabelFrame(body,text=title)
            f.pack(side='left',fill='both',expand=True,padx=4)
            cv=tk.Canvas(f,width=210,height=190,bg='#171b21',highlightthickness=0)
            cv.pack(fill='both',expand=True)
            cv.bind('<Configure>',lambda e:self.draw())
            self.pics.append(cv)
        f=ttk.LabelFrame(body,text='波形预览 · 选择目标图中的一行')
        f.pack(side='left',fill='both',expand=True,padx=4)
        self.scope=Plot(f,width=375,height=190,bg='white',highlightthickness=0)
        self.scope.pack(fill='both',expand=True)
        self.scope.bind('<Configure>',lambda e:self.draw_scope())
        self.line=N//2
        self.pics[1].bind('<Button-1>',self.select_row)
        self.pics[1].bind('<Motion>',self.inspect)
        self.pics[1].bind('<MouseWheel>',self.zoom)
        self.pics[1].bind('<Button-3>',self.zoom)
        self.readout=ttk.Label(self,text='目标图悬停读数，单击选行。波形显示本行上升沿后的前 0.5 µs，滚轮放大。')
        self.readout.pack(anchor='w',pady=4)
        for v in self.vars.values():v.trace_add('write',self.changed)
    def profile(self):
        from pattern_feedback import encode
        return dict(raster=self.raster,correction=encode(self.correction),options={k:v.get() for k,v in self.vars.items()},pixels=base64.b64encode(self.buf).decode('ascii') if self.buf else '')
    def restore(self,d):
        profile_valid(d)
        self.loading=True
        try:
            for k,v in migrate(d['options']).items():self.vars[k].set(v)
            self.buf=base64.b64decode(d['pixels']) or None
            self.filename.config(text='来自总配置' if self.buf else '')
        finally:self.loading=False
        from pattern_feedback import decode
        self.changed()
        self.correction=decode(d.get('correction',''))
        self.raster=d.get('raster')
    def choose(self):
        f=filedialog.askopenfilename(parent=self,title='选择图案',filetypes=[('图片','*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff')])
        if f:self.load(f)
    def load(self,path):
        try:self.buf=read_image(Path(path).resolve())
        except Exception as exc:
            self.buf=None
            self.changed()
            self.filename.config(text='')
            self.note.config(text=str(exc),foreground='#a00000')
            return
        self.filename.config(text=Path(path).name)
        self.changed()
    def changed(self,*_):
        if self.loading:return
        self.readout.config(text='目标图悬停读数，单击选行。波形显示本行上升沿后的前 0.5 µs，滚轮放大。')
        self.raster=None
        self.correction=None
        self.frames={}
        if hasattr(self,'window') and self.window.winfo_exists():self.window.destroy()
        self.feedback.config(text='512 MS/s，按 Esc 停止')
        self.revision+=1
        self.packet=self.values=None
        if self.timer:self.after_cancel(self.timer)
        self.timer=None
        self.pending=False
        self.note.config(text='正在生成图案…' if self.buf else '请先导入图片',foreground='SystemWindowText')
        self.draw()
        self.draw_scope()
        if self.buf:self.timer=self.after(220,self.generate)
    def generate(self):
        self.timer=None
        if self.running:
            self.pending=True
            return
        self.running=True
        rev=self.revision
        args=(self.buf,{k:v.get() for k,v in self.vars.items()},self.app.rate_hz(),self.app.selected_layout,self.correction,self.raster)
        q=queue.Queue()
        def work():
            try:q.put(synthesize(*args))
            except Exception as exc:q.put(exc)
        def done():
            if q.empty():return self.after(40,done)
            self.running=False
            result=q.get()
            if rev==self.revision:
                if isinstance(result,Exception):
                    self.note.config(text=str(result),foreground='#a00000')
                    log.warning('PATTERN %s',result)
                else:
                    self.packet,self.values=result
                    m=self.packet[0].pattern
                    self.line=max(range(N),key=lambda j:sum(self.values[j*N:(j+1)*N]))
                    self.note.config(text=f"{m['mode']}   {m['active']} 个亮点   {self.info()}   CRC32 {self.packet[0].wave_crc:08X}")
                    log.info('PATTERN %s CRC32=%08X',m,self.packet[0].wave_crc)
                    self.draw()
                    self.draw_scope()
            if self.pending:
                self.pending=False
                self.generate()
        threading.Thread(target=work,daemon=True).start()
        done()
    def info(self):
        m=self.packet[0].pattern
        return '    '.join(f"CH{i}  {min(f)/1e6:.3f}–{max(f)/1e6:.3f} MHz  峰值 {m['peak'][i]*self.packet[2][i]/32767:.2f} mV" for i,f in enumerate(self.packet[3][:2]))
    def draw(self):
        for i,cv in enumerate(self.pics):
            cv.delete('all')
            if not self.buf or (i and not self.values):continue
            w,h=cv.winfo_width(),cv.winfo_height()
            if min(w,h)<10:continue
            if i:
                rgb=b''.join(palette[3*v:3*v+3].tobytes() for v in self.values)
            else:
                raw=self.buf
                rgb=bytes((raw[k+j]*raw[k+3]+38*(255-raw[k+3]))//255 for k in range(0,len(raw),4) for j in (2,1,0))
            src=tk.PhotoImage(data=f'P6 {N} {N} 255\n'.encode()+rgb,format='PPM')
            factor=max(1,min(5,min(w,h)//N))
            cv.photo=src.zoom(factor) if min(w,h)>=N else src.subsample(math.ceil(N/min(w,h)))
            size=cv.photo.width()
            x,y=(w-size)//2,(h-size)//2
            cv.create_image(x,y,anchor='nw',image=cv.photo)
            if i:
                self.box=x,y,size
                cv.create_line(x,y+(self.line+.5)*size/N,x+size,y+(self.line+.5)*size/N,fill='#00fadc',dash=(3,4))
    def point(self,e):
        if not self.values or not hasattr(self,'box'):return
        x,y,size=self.box
        i,j=(e.x-x)*N//size,(e.y-y)*N//size
        if 0<=i<N and 0<=j<N:return i,j
    def inspect(self,e):
        p=self.point(e)
        if p:
            i,j=p
            f=self.packet[3]
            self.readout.config(text=f'行 {j+1}  列 {i+1}    CH0 {f[0][j]/1e6:.6f} MHz   CH1 {f[1][i]/1e6:.6f} MHz    目标光强 {self.values[j*N+i]/255:.2%}')
    def select_row(self,e):
        if p:=self.point(e):
            self.line=p[1]
            self.draw()
            self.draw_scope()
    def zoom(self,e):
        point=self.point(e)
        if not point:return
        from plot_view import Raster,show_snapshot
        from array import array
        frame=(N,N,array('H',list(self.values)),255,1)
        plot=Raster('目标图案 · 灰度 0–255',frame,0,255,lut=palette)
        return show_snapshot(self.pics[1],plot,plot.bounds,point,getattr(e,"delta",0))
    def draw_scope(self):
        cv=self.scope
        cv.delete('all')
        if not self.packet:return
        data=self.packet[0]
        w,h=cv.winfo_width(),cv.winfo_height()
        if w<150 or h<150:return
        for ch in (0,1):
            box=(56,27+ch*h//2,w-24,(ch+1)*h//2-23)
            peak=32767
            title=f'CH{ch}  第 {self.line+1} 行  DAC / µs'
            X,Y=axes(cv,box,(4,4.5),(-peak,peak),title)
            base=self.line*LINE+2048
            def sample(j,ch=ch):return data[(base+j)*len(data.order)+ch]
            color=('#005193','#b54d00')[ch]
            cv.create_line(*[v for j in range(257) for v in (X(4+j/512),Y(sample(j)))],fill=color)
            cv.attach(box,Series(title,257,1/512,sample,'DAC',x0=4,color=color),(-peak,peak))
