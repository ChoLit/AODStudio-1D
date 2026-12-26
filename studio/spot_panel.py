import tkinter as tk
from plot_view import Plot,Series,Raster,Heat
from tkinter import ttk,filedialog
from array import array
from pathlib import Path
from threading import Thread
from queue import Queue
import json,math,os
from camera_io import simulate,acquire,auto_expose
from trap_feedback import locate
from spot_math import measure
from array_wave import build
from diagnostics import log
from plot_scale import ticks
from calibration_history import History,mark

SETTINGS=Path(os.getenv('LOCALAPPDATA',str(Path.home())))/'AODStudio'/'camera.json'
SOURCES=('PCO pixelfly USB','图像文件','自定义','模拟')
def open_camera(page):
    win=getattr(page,'camera',None)
    if win and win.winfo_exists():win.lift();return
    page.camera=Camera(page)

class Camera(tk.Toplevel):
    def __init__(self,page):
        super().__init__(page)
        self.page=page
        page.camera=self
        self.title('光斑幅度校准 · 一维阵列')
        self.minsize(920,600)
        self.busy=False
        self.frame=None
        self.ends=[]
        self.locked_centers=None
        self.result=None
        self.protocol('WM_DELETE_WINDOW',self.close)
        self.bind('<Escape>',self.on_escape)
        self.options={}
        parent=self
        def bar():
            b=ttk.Frame(parent);b.pack(fill='x',padx=8,pady=3)
            return b
        def field(label,key,value,width,items=None):
            ttk.Label(b,text=label).pack(side='left')
            var=self.options[key]=tk.StringVar(value=value)
            ctrl=ttk.Combobox(b,textvariable=var,state='readonly',values=items,width=width) if items else ttk.Entry(b,textvariable=var,width=width)
            ctrl.pack(side='left',padx=(3,9))
        def button(label,fn):
            obj=ttk.Button(b,text=label,command=fn)
            obj.pack(side='left',padx=3)
            return obj
        b=bar()
        field('相机','source',SOURCES[0],18,SOURCES)
        field('曝光 ms','ms','0.1',7)
        field('帧数','frames','3',4)
        field('帧间等待 ms','interval','500',6)
        field('有效位','bits','14',4)
        self.auto_exp=tk.BooleanVar(value=True)
        ttk.Checkbutton(b,text='自动曝光',variable=self.auto_exp).pack(side='left')
        self.options['dll']=tk.StringVar()
        b=bar()
        self.switch_mode=button('切换到二维光强检查',self.toggle_mode)
        self.mode_hint=ttk.Label(b,text='一维阵列')
        self.mode_hint.pack(side='left',padx=6)
        parent=self.one=ttk.Frame(self)
        self.one.pack(fill='both',expand=True)
        self.two=None
        b=bar()
        field('校准通道','channel','CH0',5,['CH0','CH1','CH2','CH3'])
        field('反馈步长 α','alpha','0.3',5)
        ttk.Label(b,text='光强目标  ').pack(side='left')
        self.target_bar=b
        b=bar()
        field('单次分析   测量','method','圆内积分',9,['圆内积分','峰值'])
        field('半径 px','radius','7',4)
        field('整路峰值归一化','norm','保持峰值',16,['保持峰值','16 位满幅','无'])
        self.norm_help=ttk.Label(b)
        self.norm_help.pack(side='left')
        def explain(*_):
            detail={'保持峰值':'按同一比例缩放所有音，保持原波形的最大绝对值。',
                    '16 位满幅':'整路绝对峰值设为 32767 DAC × 总增益。',
                    '无':'仅更新各频点振幅，不再对整路波形缩放。'}
            self.norm_help.config(text=detail.get(self.options['norm'].get(),''))
        self.options['norm'].trace_add('write',explain);explain()
        try:
            saved=json.loads(SETTINGS.read_text(encoding='utf8'))
            if saved.get('norm')=='旧版 8190':saved['norm']='保持峰值'
            self.auto_exp.set(saved.get('auto_exposure',True))
            for k in self.options:
                if k in saved:self.options[k].set(saved[k])
        except (OSError,ValueError,TypeError):pass
        idx=page.book.index('current')
        choices=[i for i,e in enumerate(page.editors) if page.active[i].get() and len(e.rows)>1]
        self.options['channel'].set('CH'+str(choices[0] if choices and idx not in choices else idx))
        try:self.options['radius'].set(max(1,min(100,int(self.options['radius'].get()))))
        except ValueError:self.options['radius'].set('7')
        self.geometry('1120x750')
        b=bar()
        from trap_ui import controls
        controls(self,b)
        b=bar()
        self.capture_button=button('采集 / 导入',self.capture)
        button('自动寻峰',self.find_peaks)
        button('重选两端',self.reset)
        button('单次分析',self.analyze)
        self.apply_button=button('回填振幅',self.apply)
        button('存记录',self.report)
        button('存均值图',self.save_image)
        button('保存最佳阵列',self.save_best)
        self.flip.trace_add('write',lambda *_:self.reset() if self.frame else None)
        self.note=ttk.Label(bar(),text='载入与实拍对应的静态阵列，选择待校准通道。模拟数据仅供预览。')
        self.note.pack(anchor='w')
        self.canvas=Plot(self.one,bg='#202020',height=300,highlightthickness=0)
        self.tabs=ttk.Notebook(self.one)
        self.tabs.pack(side='bottom',fill='x',padx=8,pady=4)
        self.history=History(self.tabs,page)
        self.tabs.add(self.history,text='迭代过程与结果')
        self.canvas.pack(fill='both',expand=True,padx=8)
        self.canvas.bind('<Motion>',self.pointer)
        self.canvas.bind('<ButtonPress-1>',self.press)
        self.canvas.bind('<B1-Motion>',self.drag)
        self.canvas.bind('<ButtonRelease-1>',self.release)
        self.canvas.bind('<Button-3>',lambda e:self.full())
        self.canvas.bind('<Configure>',lambda e:self.draw())
        b=ttk.Frame(self.tabs)
        self.tabs.add(b,text='本次逐点明细')
        cols=['表行','频率 MHz','中心 x,y','背景','实测光强','相对均值 %','原 DAC','新 DAC','变化 %']
        self.table=ttk.Treeview(b,show='headings',columns=cols,height=8)
        for k in cols:
            self.table.heading(k,text=k)
            self.table.column(k,anchor='center',width=60 if k=='表行' else 103)
        scroll=ttk.Scrollbar(b,command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        self.table.pack(side='left',expand=True,fill='x')
        for k,v in self.options.items():
            v.trace_add('write',lambda *_,key=k:self.clear(key))
        self.clear()
    def toggle_mode(self):
        if self.busy:return
        if self.two is None:
            from grid_panel import GridPanel
            self.two=GridPanel(self)
        if self.one.winfo_manager():
            self.one.pack_forget()
            self.two.pack(fill='both',expand=True)
            self.title('光斑校准 · 二维光强检查')
            self.switch_mode.config(text='返回一维校准')
            self.mode_hint.config(text='二维只测光强，不使用修正系数，不更新板卡。')
        else:
            self.two.pack_forget()
            self.one.pack(fill='both',expand=True)
            self.title('光斑幅度校准 · 一维阵列')
            self.switch_mode.config(text='切换到二维光强检查')
            self.mode_hint.config(text='一维阵列')

    def on_escape(self,event=None):
        if self.busy and self.halt.instate(['!disabled']):
            self.halt.invoke()
        return 'break'

    def close(self):
        if self.busy:self.note.config(text='正在采集，结束后可关闭。');return
        try:self.page.calibration_state=self.capture_profile()
        except (ValueError,OverflowError) as exc:
            from tkinter import messagebox
            if not messagebox.askyesno('参数无效',f'{exc}。放弃未保存的校准参数并关闭？',parent=self):return
        self.destroy()
    def camera_settings(self):
        d={k:self.options[k].get() for k in ("source","dll","ms","frames","interval","bits")}
        for k in ['frames','interval','bits']:d[k]=int(d[k])
        d['ms']=float(d['ms'])
        if not (1<=d['frames']<=100 and 0<=d['interval']<=5000 and 8<=d['bits']<=16 and .001<=d['ms']<=60000):
            raise ValueError('帧数 1–100，间隔 0–5000 ms，有效位 8–16，曝光 0.001–60000 ms')
        d['auto_exposure']=self.auto_exp.get() and d['source'] in ('PCO pixelfly USB','自定义')
        return d
    def settings(self):
        d={k:v.get() for k,v in self.options.items()}
        d.update(self.camera_settings())
        d['alpha']=float(d['alpha'])
        d['radius']=int(d['radius'])
        d['legacy']=self.calibration if self.target.get()=='按系数修正' else None
        return d
    def save(self):
        try:
            d=self.camera_settings()
            SETTINGS.parent.mkdir(parents=True,exist_ok=True)
            SETTINGS.write_text(json.dumps({k:d[k] for k in ('source','dll')},ensure_ascii=False,indent=2),encoding='utf8')
            self.mode_hint.config(text='已记住本机相机接口和驱动位置。曝光等参数随阵列配置保存。')
        except Exception as exc:self.mode_hint.config(text=str(exc))
    def error(self,exc):
        self.note.config(text=str(exc)[:135])
        log.warning('CAMERA %s',exc)
    def clear(self,key=None):
        self.result=None
        self.apply_button.config(state='disabled')
        self.table.delete(*self.table.get_children())
        if key in ('source','bits','channel','frames','ms','interval','dll'):
            self.frame=None;self.ends=[]
        self.canvas.delete('marks')
        if not self.frame:self.canvas.delete('all')
        self.note.config(text='请重新分析光斑。' if self.frame else '采集前请确认通道和频点表对应当前图像。模拟数据仅供预览。')
    def reset(self):
        self.locked_centers=None;self.ends=[];self.clear();self.draw()
    def capture(self):
        if self.busy:return
        try:
            d=self.settings()
            self.ch=int(d['channel'][-1])
            self.captured_editor=getattr(self.page,'playing_editor',None)
            self.capture_epoch=getattr(self.page,'epoch',0)
            self.frame=None;self.reset()
            self.original=self.page.config_data()
            params,pts=self.page.editors[self.ch].read()
            if not self.page.active[self.ch].get() or len(pts)<2 or min(p[1] for p in pts)<=0:
                raise ValueError('请选择启用且至少有两个频点的通道，每行振幅须大于零')
            self.params=params
            self.points=pts
            p,m=self.synth([a for f,a,ph in pts])
            self.hz=p[3][self.ch]
            self.amps=[a for f,a,ph in pts]
            self.peak=m['axes'][self.ch]['peak_codes']
            if d['source']=='图像文件':
                paths=filedialog.askopenfilenames(parent=self,filetypes=[('单色灰度图','*.tif *.tiff *.png *.bmp *.pgm *.asc')])
                if not paths:return
                d['paths']=list(paths)
            self.snapshot=self.settings()
            self.input=d
            if d['source']=='模拟':
                w,h,img=simulate(self.hz,self.amps)
                self.ends=[(30,40),(w-31,40)]
                self.ready((w,h,img,img,1));self.analyze();return
            self.busy=True;self.capture_button.config(state='disabled')
            self.note.config(text='采集中…')
            self.tabs.select(self.history)
            q=Queue()
            def work():
                try:
                    if d['auto_exposure']:
                        d['ms']=auto_expose(d,lambda msg:q.put(msg),acquire)
                    q.put(acquire(d))
                except Exception as exc:
                    log.exception('CAMERA acquisition')
                    q.put(exc)
            Thread(target=work,daemon=False).start()
            def poll():
                if q.empty():self.after(80,poll);return
                result=q.get()
                if isinstance(result,str):
                    self.note.config(text=result);self.after(80,poll);return
                self.busy=False;self.capture_button.config(state='normal')
                try:
                    if isinstance(result,Exception):raise result
                    if self.settings()!=self.snapshot:raise ValueError('采集设置已变化，请重新采集')
                    if d['auto_exposure']:self.options['ms'].set(str(d['ms']))
                    self.ready(result)
                    self.find_peaks()
                except Exception as exc:self.error(exc)
            poll()
        except Exception as exc:self.error(exc)
    def synth(self,amps):
        axes=[None]*4;points=[None]*4
        axes[self.ch]=self.params
        points[self.ch]=[(f,a,ph) for (f,_,ph),a in zip(self.points,amps)]
        return build('editable',self.original['length'],axes,points,self.original.get('fs_Hz',512000000),limits=[a.get('max_dac',32767) for a in self.original['channels']])
    def ready(self,frame):
        self.frame=frame
        w,h,sums,peaks,n=frame
        self.top=max(1,max(sums))
        self.full()
        self.note.config(text=f'{w} × {h}，{n} 帧，最大像素 {max(peaks)}。请依次点选最低频和最高频光斑。')
        log.info('CAMERA frame settings=%s w=%d h=%d n=%d max=%d',self.input,w,h,n,max(peaks))
    def find_peaks(self):
        if not self.frame or self.busy:return
        if self.input.get('method')=='TrapControl 3x3':
            self.note.config(text='自动迭代已锁定峰位，单次分析请重新采集');return
        self.reset()
        try:
            if max(self.frame[3])>=(1<<self.input['bits'])-1:raise ValueError('图像存在饱和像素，请降低曝光重拍')
            centers=locate(self.frame,None,self.hz,self.flip.get())
            self.locked_centers=centers
            self.ends=[centers[self.hz.index(f)] for f in (min(self.hz),max(self.hz))]
            self.draw()
            self.note.config(text=f'已自动定位 {len(centers)} 个峰。请核对编号，点击单次分析。方向不对时切换低频方向后重新寻峰。')
            log.info('AUTOPEAK single %s',centers)
        except Exception as exc:self.error(f'{exc}。可按低频、高频顺序手动点选两端。')
    def save_best(self):
        result=getattr(self.page,'best_real',None)
        if not result:
            self.note.config(text='本次程序尚无完成的实机自动迭代，模拟结果不能作为实测阵列保存。');return
        cv,n,editor=result
        f=filedialog.asksaveasfilename(parent=self,defaultextension='.json',initialfile=f'best_iter{n}_{cv*100:.3f}pct.json',filetypes=[('静态阵列','*.json')])
        if f:
            try:
                Path(f).write_text(json.dumps(editor,ensure_ascii=False,indent=2),encoding='utf8')
                self.note.config(text=f'已保存最近一次实机最佳阵列（第 {n} 轮，{cv:.3%}），可在静态阵列页直接载入。')
            except OSError as exc:self.error(exc)
    def full(self):
        if not self.frame:return
        self.view=(0,0,*self.frame[:2]);self.draw()
    def pointer(self,e):
        if not self.frame or not hasattr(self,'scale'):return
        x,y=self.pos(e.x,e.y)
        self.canvas.delete('readout')
        w,_,sums,_,n=self.frame
        if self.left<=e.x<self.left+self.photo.width() and self.upper<=e.y<self.upper+self.photo.height():
            self.canvas.create_text(8,8,anchor='nw',text=f'({x}, {y}) px   {sums[y*w+x]/n:.1f} ADU',fill='white',tags='readout')
    def press(self,e):
        self.start=(e.x,e.y)
    def drag(self,e):
        self.canvas.delete('box')
        self.canvas.create_rectangle(*self.start,e.x,e.y,outline='yellow',tags='box')
    def pos(self,x,y):
        a,b,u,v=self.view
        return (max(a,min(u-1,int((x-self.left)/self.scale+a))),
                max(b,min(v-1,int((y-self.upper)/self.scale+b))))
    def release(self,e):
        if self.busy:return
        self.canvas.delete('box')
        if not self.frame:return
        x,y=self.pos(*self.start);u,v=self.pos(e.x,e.y)
        if math.dist(self.start,(e.x,e.y))>10:
            if abs(x-u)>4 and abs(y-v)>4:self.view=min(x,u),min(y,v),max(x,u)+1,max(y,v)+1
        else:
            self.locked_centers=None
            if len(self.ends)==2:self.ends=[]
            self.ends.append((u,v));self.clear()
        self.draw()
    def draw(self):
        if not self.frame:return
        cv=self.canvas;cv.delete('all')
        a,b,u,v=self.view
        cw,ch=cv.winfo_width(),cv.winfo_height()
        if cw<150 or ch<75:return
        scale=self.scale=min((cw-124)/(u-a),(ch-48)/(v-b))
        w=max(1,int((u-a)*scale));h=max(1,int((v-b)*scale))
        self.left=(cw-w)//2;self.upper=(ch-h)//2
        width,_,sums,_,_=self.frame
        xs=[a+int(j/scale) for j in range(w)]
        rows=[(b+int(i/scale))*width for i in range(h)]
        gain=255/self.top**.5
        pixels=bytes(min(255,int(gain*sums[row+x]**.5)) for row in rows for x in xs)
        self.photo=tk.PhotoImage(data=f'P5 {w} {h} 255\n'.encode()+pixels,format='PPM')
        cv.attach((self.left,self.upper,self.left+w,self.upper+h),Raster('相机像素',self.frame,0,self.top/self.frame[4],region=(a,u,b,v)))
        cv.create_image(self.left,self.upper,image=self.photo,anchor='nw')
        L,T=self.left,self.upper
        def label(x,y,txt,anchor):
            cv.create_text(x,y,text=txt,anchor=anchor,fill='white',font=('Segoe UI',8))
        cv.create_line(L-1,T,L-1,T+h,L+w,T+h,fill='white')
        for val in ticks(a,u-1,max(1,w//50),True):
            x=L+(val-a+.5)*scale
            cv.create_line(x,T+h,x,T+h+4,fill='white')
            label(x,T+h+5,str(val),'n')
        for val in ticks(b,v-1,max(1,h//28),True):
            y=T+(val-b+.5)*scale
            cv.create_line(L-5,y,L,y,fill='white')
            label(L-7,y,str(val),'e')
        label(L+w+20,T+h,'X (px)','w')
        label(L-8,T-16,'Y (px)','e')
        centres=[(p[0],p[1]) for p in self.result['values']] if self.result else (self.locked_centers or self.ends)
        for i,(x,y) in enumerate(centres):
            if not (a<=x<u and b<=y<v):continue
            X=self.left+(x-a+.5)*scale;Y=self.upper+(y-b+.5)*scale
            r=(1.5 if 'iteration' in self.result else self.result['settings']['radius'])*scale if self.result else 6
            cv.create_oval(X-r,Y-r,X+r,Y+r,outline='#40ff60',tags='marks')
            if len(centres)*14<max(w,h) or i%5==0 or i==len(centres)-1:
                cv.create_text(X+r+14 if h>w else X,Y if h>w else Y-r-9,text=i+1 if self.result or self.locked_centers else ['低','高'][i],fill='yellow',tags='marks')
    def analyze(self):
        if self.frame and self.input.get('method')=='TrapControl 3x3':
            self.error('自动迭代帧使用独立背景。单次分析请重新采集。');return
        self.clear()
        try:
            if not self.frame or len(self.ends)!=2:raise ValueError('请先采集，再点选两端光斑')
            d=self.settings()
            if 'paths' in self.input:d['paths']=self.input['paths']
            values,new,cv=measure(self.frame,self.hz,self.amps,self.ends,d['radius'],d['alpha'],
                    (1<<d['bits'])-1 if d['source']!='模拟' else 16383,d['method']=='圆内积分',d['legacy'],self.locked_centers)
            if d['norm']!='无':
                from phase_control import calculate,MANUAL,normalize
                points=[(f,a,ph) for (f,_,ph),a in zip(self.points,new)]
                gain=self.params[3]
                trial=calculate(points,self.original['length'],gain,MANUAL,rate=self.original.get('fs_Hz',512000000))
                new=(normalize(trial,points,gain,self.original['channels'][self.ch].get('max_dac',32767))['amps'] if d['norm']=='16 位满幅'
                     else [a*self.peak/trial['peak_after'] for a in new])
            _,m=self.synth(new)
            maximum=m['axes'][self.ch]['peak_codes']
            mean=sum(v[4] for v in values)/len(values)
            for i,((x,y,bg,s,t),old,a) in enumerate(zip(values,self.amps,new)):
                self.table.insert('','end',values=(i+1,f'{self.hz[i]/1e6:.7f}',f'{x},{y}',f'{bg:.1f}',f'{s:.1f}',f'{100*t/mean:.2f}',f'{old:.3f}',f'{a:.3f}',f'{100*(a/old-1):+.2f}'))
            import statistics as stats
            raw=[v[3] for v in values]
            self.result=dict(raw_cv=stats.stdev(raw)/stats.mean(raw),columns=["x","y","background","raw_minus_background","corrected"],frames_used=self.frame[-1],settings=d,ends=self.ends.copy(),values=values,cv=cv,actual_Hz=self.hz,original=self.original,new_DAC=new,peak_codes=maximum)
            log.info('CAMERA analysis %s',self.result)
            if self.capture_epoch!=getattr(self.page,'epoch',0):self.captured_editor=None
            self.record=self.history.add(self.result,self.captured_editor)
            self.tabs.select(self.history)
            sim=d['source']=='模拟'
            self.note.config(text=('模拟，仅预览。' if sim else '请核对圈号与表行。')+f'相机 {self.result["raw_cv"]:.2%}，目标 {cv:.2%}，波形峰值 {self.peak:.0f} → {maximum:.0f} DAC。校准效果需重新拍摄确认。')
            if not sim:self.apply_button.config(state='normal')
            self.draw()
        except Exception as exc:self.error(exc)
    def apply(self):
        if not self.result or 'iteration' in self.result or self.result['settings']['source']=='模拟':return
        if self.page.config_data()!=self.original:
            self.error('阵列已修改，请重新采集');return
        rows=self.page.editors[self.ch].raw()
        for row,amp in zip(rows,self.result['new_DAC']):row[1]=repr(amp)
        self.page.editors[self.ch].replace(rows)
        self.page.book.select(self.ch)
        self.apply_button.config(state='disabled')
        self.record['applied']=self.page.config_data()
        mark(self.page,self.record,'已回填，待上传')
        self.tabs.select(self.history)
        self.note.config(text='已回填本路振幅。请生成静态数据，停止旧输出后重新上传并复测。')
        log.info('CAMERA applied CH%d',self.ch)
    def save_image(self):
        if not self.frame:
            self.note.config(text='请先采集图像');return
        if self.input['source']=='模拟':
            self.note.config(text='模拟图仅供预览');return
        f=filedialog.asksaveasfilename(parent=self,defaultextension='.pgm',filetypes=[('16 位均值图','*.pgm')])
        if not f:return
        try:
            w,h,sums,_,n=self.frame
            pixels=array('H',((v+n//2)//n for v in sums))
            pixels.byteswap()  # Windows little-endian to PGM big-endian
            with open(f,'wb') as out:
                out.write(f'P5\n{w} {h}\n65535\n'.encode())
                pixels.tofile(out)
            self.note.config(text='已保存未拉伸的 16 位均值图。单帧饱和信息仅保留在原采集中。')
        except OSError as exc:self.error(exc)
    def report(self):
        if not self.result:return
        f=filedialog.asksaveasfilename(parent=self,defaultextension='.json',filetypes=[('校准记录','*.json')])
        if f:
            try:Path(f).write_text(json.dumps(self.result,ensure_ascii=False,indent=2),encoding='utf8')
            except OSError as exc:self.error(exc)

