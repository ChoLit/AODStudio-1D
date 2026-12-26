"""Read-only grid analysis, sharing the camera settings with the 1D panel."""
import csv
from queue import Queue
from threading import Thread
import tkinter as tk
from plot_view import Plot,Series,Raster,Heat,PeakMarks
from tkinter import ttk, filedialog
from array_wave import build
from camera_io import acquire, auto_expose
from diagnostics import log
from grid_measure import measure_grid, synthetic
from plot_scale import ticks
from uniform_settings import choose,NAMES
from trap_feedback import locate
from spot_math import measure
from camera_io import simulate
import statistics as st

def line_data(frame,hz,bits,radius,flip,integrated=True,search_radius=4,trace=None):
    centers=locate(frame,None,hz,flip,search_radius,trace)
    ends=[centers[hz.index(v)] for v in (min(hz),max(hz))]
    rows,_,cv=measure(frame,hz,[1]*len(hz),ends,radius,.3,(1<<bits)-1,locked=centers,integrate=integrated,square=integrated)
    values=[row[3] for row in rows]
    avg=st.mean(values)
    return dict(points=[[row[:4] for row in rows]],raw=[values],avg=avg,rms=st.pstdev(values)/avg,
                cv=cv,peak_error=max(abs(x/avg-1) for x in values))



class GridPanel(ttk.Frame):
    def __init__(self,win):
        super().__init__(win,padding=8)
        self.win=win
        self.marks=None
        self.frame=self.data=None
        self.controls=ttk.Frame(self)
        self.controls.pack(fill='x')
        bar=self.controls
        page=win.page
        ids=[i for i,e in enumerate(page.editors) if page.active[i].get() and len(e.rows)>1]
        ids+= [i for i in range(4) if i not in ids]
        self.channels=[]
        for label,i in zip(('X','Y'),ids):
            ttk.Label(bar,text=label).pack(side='left')
            var=tk.StringVar(value='自动')
            self.channels.append(var)
            ttk.Combobox(bar,textvariable=var,values=NAMES+['无'],
                         state='readonly',width=5).pack(side='left',padx=4)
        self.flags=[]
        for label in ('X 沿竖直','X 低频在右/下','Y 低频在下/右'):
            var=tk.BooleanVar()
            self.flags.append(var)
            ttk.Checkbutton(bar,text=label,variable=var,command=self.remeasure).pack(side='left')
        ttk.Label(bar,text='寻峰半径 px').pack(side='left')
        self.search_radius=tk.StringVar(value='4')
        ttk.Entry(bar,width=4,textvariable=self.search_radius).pack(side='left')
        ttk.Label(bar,text='  测量半宽 px').pack(side='left')
        self.radius=tk.StringVar(value='4')
        ttk.Entry(bar,width=4,textvariable=self.radius).pack(side='left')
        for title,fn in [('采集 / 导入',self.capture),('重新寻峰',self.remeasure),('导出光强 CSV',self.export)]:
            ttk.Button(bar,text=title,command=fn).pack(side='left',padx=3)
        self.metric=getattr(getattr(page,'uniform_panel',None),'metric',None) or tk.StringVar(value='方形积分')
        self.metric.trace_add('write',self.clear)
        self.status=ttk.Label(self,text='载入对应的静态频率表，检查通道和增频方向。')
        self.status.pack(anchor='w',pady=4)
        self.image=Plot(self,bg='#202020',height=150,highlightthickness=0)
        self.image.pack(fill='both',expand=True)
        self.image.bind('<Configure>',lambda e:self.draw_image())
        if hasattr(win,'cameras'):
            self.image.bind('<ButtonPress-1>',self.begin_box)
            self.image.bind('<B1-Motion>',self.drag_box)
            self.image.bind('<ButtonRelease-1>',self.end_box)
        self.box=None
        ttk.Label(self,text='热力图和光强 RMS 均不使用均匀化修正系数。对比时请看均匀化表中的“原始 RMS %”。').pack(anchor='w')
        self.info=ttk.Label(self)
        self.info.pack(anchor='w',pady=4)
        line=ttk.Frame(self)
        line.pack(fill='x')
        self.absolute=tk.BooleanVar(value=True)
        ttk.Checkbutton(line,text='热力图显示 ADU',variable=self.absolute,command=self.draw_heat).pack(side='left')
        self.showfit=tk.BooleanVar()
        if hasattr(win,'switch_mode'):ttk.Checkbutton(line,text='显示双轴调节后的估计残差（模型）',variable=self.showfit,command=self.draw_heat).pack(side='left')
        if not hasattr(win,'switch_mode'):
            ttk.Button(line,text='保存均值图…',command=self.save_image).pack(side='right')
        ttk.Label(line,text='光强算法').pack(side='left')
        self.method=ttk.Combobox(line,textvariable=self.metric,values=('方形积分','峰值'),width=8,state='readonly')
        self.method.pack(side='left',padx=3)
        self.method.bind('<<ComboboxSelected>>',lambda e:self.remeasure())
        ttk.Button(line,text='放大热力图',command=self.open_heat).pack(side='left')
        self.readout=ttk.Label(line)
        self.readout.pack(side='left',padx=8)
        self.heat=Plot(self,height=150,bg='white',highlightthickness=0)
        self.heat.pack(fill='both',expand=True)
        self.heat.bind('<Configure>',lambda e:self.draw_heat())
        self.heat.bind('<Motion>',self.inspect,add='+')
        for v in self.channels+[win.options[k] for k in ('source','bits','dll','frames','ms','interval')]:
            v.trace_add('write',self.invalidate)
        self.search_radius.trace_add("write",self.clear)
        self.radius.trace_add('write',self.clear)

    def clear(self,*_):
        self.marks=None
        self.data=None
        self.heat.delete('all')
        self.image.delete('marks')
        for _,plot,_ in self.image.plots:plot.marks=None
        self.info.config(text='')
        self.readout.config(text='')
        if self.frame:self.status.config(text='请重新寻峰')

    def invalidate(self,*_):
        if hasattr(self.win,'offer_area'):self.win.offer_area(None)
        self.frame=self.full_frame=None
        self.clear()
        self.image.delete('all')
        self.status.config(text='请采集 / 导入与当前阵列对应的图像')

    def settings(self):
        page=self.win.page
        d=self.win.camera_settings()
        x,y=[v.get() for v in self.channels]
        if x==y=='无':raise ValueError('X、Y 至少选择一个测量通道')
        self.only_y=x=='无'
        ids=choose(page.config_data(),y,'无') if self.only_y else choose(page.config_data(),x,y)
        self.ids=ids
        axes=[None]*4
        rows=[None]*4
        for i in ids:
            axes[i],rows[i]=page.editors[i].read()
            if not page.active[i].get() or len(rows[i])<2 or min(p[1] for p in rows[i])<=0:
                raise ValueError(f'CH{i} 需启用且至少有两个频点，各振幅须大于零')
        hz=build('editable',page.length.get(),axes,rows,page.rate_hz(),page.layout(),[a.get('max_dac',32767) for a in page.config_data()['channels']])[0][3]
        return d,(hz[ids[0]],hz[ids[1]] if len(ids)>1 else [])

    def capture(self):
        if self.win.busy:return
        if getattr(getattr(self.win.page,'uniform_panel',None),'job',None):
            self.error('均匀化正在运行，请先结束迭代')
            return
        try:
            d,freq=self.settings()
            if d['source']=='图像文件':
                d['paths']=filedialog.askopenfilenames(parent=self.win,filetypes=[('灰度图','*.tif *.tiff *.png *.bmp *.pgm *.asc')])
                if not d['paths']:return
            self.invalidate()
            from datetime import datetime
            self.measured_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            self.cfg=self.win.page.config_data()
            from array_records import output_identity
            self.output_at_capture=output_identity(self.win.page)
            self.freq=freq
            self.source=d['source']
            self.bits=d['bits']
            self.snapshot=self.win.camera_settings()
            self.status.config(text='正在采集…')
            self.run(d)
        except Exception as exc:self.error(exc)

    def error(self,exc):
        self.status.config(text=str(exc)[:120])
        log.warning('GRID %s',exc)

    def remeasure(self):
        if self.win.busy or not self.frame:return
        self.clear()
        if self.cfg!=self.win.page.config_data():
            self.invalidate()
            self.error('阵列已改变，请重新采集')
            return
        self.run(None)

    def run(self,d):
        q=Queue()
        win=self.win
        frame=self.frame
        original_frame=getattr(self,'full_frame',None)
        metric=self.metric.get()
        integrated=metric=='方形积分'
        self.method.state(['disabled'])
        search=self.search_radius.get()
        options=(self.radius.get(),*[v.get() for v in self.flags])
        cfg=self.cfg
        freq=self.freq
        trace={}
        win.busy=True
        if hasattr(win,'switch_mode'):win.switch_mode.state(['disabled'])
        for child in self.controls.winfo_children():child.state(['disabled'])
        def worker():
            try:
                if not search.isdecimal() or not 1<=int(search)<=20:raise ValueError('寻峰半径应为 1–20 px')
                if not options[0].isdecimal() or not 1<=int(options[0])<=50:raise ValueError('测量半宽应为 1–50 px')
                if d:
                    if d['source']=='模拟':
                        if not freq[1]:
                            w,h,z=simulate(freq[0],[1]*len(freq[0]))
                            from array import array
                            z=array('H',(round(v*(1<<d['bits'])/16384) for v in z))
                            result=w,h,z,z,1
                        else:
                            result=synthetic(*(freq[::-1] if options[1] else freq),bits=d['bits'])
                    else:
                        if d['auto_exposure']:d['ms']=auto_expose(d,lambda msg:q.put(('msg',msg)),acquire)
                        result=acquire(d)
                else:result=frame
                from camera_controls import area_for,crop
                original=result if d or original_frame is None else original_frame
                area=area_for(result,dict(d,search_radius=int(search),radius=int(options[0])),len(freq[0])*max(1,len(freq[1])),trace) if d else (*self.offset,*result[:2])
                if d:result=crop(original,area)
                auto=(d or self.snapshot).get('roi_mode')=='自动' and result is not original
                def analyse(image):
                    trace.clear()
                    if freq[1]:return measure_grid(image,*freq,self.bits,int(options[0]),*options[1:],integrated=integrated,search_radius=int(search),trace=trace)
                    return line_data(image,freq[0],self.bits,int(options[0]),options[3 if self.only_y else 2],integrated,int(search),trace)
                try:
                    try:
                        data=analyse(result)
                        retry=auto and trace.get('estimated')
                    except ValueError:
                        if not auto:raise
                        retry=True
                    if retry:
                        log.info('CHECK incomplete auto ROI %s, retry full frame',area)
                        result=original
                        area=(0,0,*result[:2])
                        data=analyse(result)
                finally:q.put(('frame',(result,area,original if auto else None)))
                q.put(('done',data))
            except Exception as exc:q.put(('error',exc))
        def poll():
            if q.empty():return self.after(40,poll)
            kind,item=q.get()
            if kind=='msg':
                self.status.config(text=item)
                return self.after(10,poll)
            if kind=='frame':
                self.pending=item
                return self.after(10,poll)
            win.busy=False
            self.method.state(['!disabled'])
            if hasattr(win,'switch_mode'):win.switch_mode.state(['!disabled'])
            for child in self.controls.winfo_children():child.state(['!disabled'])
            try:
                if search!=self.search_radius.get() or options[0]!=self.radius.get() or metric!=self.metric.get() or cfg!=win.page.config_data() or self.snapshot!=win.camera_settings():
                    self.invalidate()
                    raise ValueError('阵列或相机设置已变化，请重新采集')
                if d and d['auto_exposure']:
                    win.options['ms'].set(str(d['ms']))
                    self.snapshot=win.camera_settings()
                if self.pending is not None:
                    self.frame,area,self.full_frame=self.pending
                    self.offset=area[:2]
                    if hasattr(win,'offer_area'):win.offer_area(area)
                    self.pending=None
                    self.top=max(1,max(self.frame[2]))
                    self.marks=PeakMarks(trace,self.ids,freq,int(options[0]),square=integrated)
                    self.draw_image()
                if kind=='error':
                    if self.marks:self.info.config(text=self.marks.text+'   绿色定位，黄色候选，青色估算，红叉未通过。本帧光强无效')
                    raise item
                item.update(measured_at=self.measured_at,estimated_sites=bool(trace.get('estimated')))
                self.data=item
                from array_records import remember_check
                association=remember_check(self,area,metric,options,search)
                if not self.heat.winfo_manager():self.heat.pack(fill='both',expand=True)
                fx,fy=freq
                dims=f'1 × {len(fx)}' if self.only_y else f'{len(fx)} × {len(fy) or 1}'
                self.status.config(text=f'{self.source}   {dims}  ROI {area}   {self.frame[4]} 帧   峰值 {max(self.frame[3])} ADU   {self.marks.text}，编号按频点表顺序。{association}')
                self.info.config(text=f"光强 RMS {item['rms']:.3%}     样本 CV {item['cv']:.3%}     平均{metric} {item['avg']:.2f} ADU    最大偏差 {item['peak_error']:.3%}")
                log.info('CHECK search_px=%s radius_px=%s metric=%s source=%s Hz=%s RMS=%.6f raw=%s',search,options[0],metric,self.source,freq,item['rms'],item['raw'])
                self.draw_image()
                self.draw_heat()
            except Exception as exc:self.error(exc)
        self.pending=None
        Thread(target=worker,daemon=False).start()
        poll()

    def begin_box(self,event):
        if not self.frame or not hasattr(self,'transform'):return
        self.box=(event.x,event.y,*self.transform)
    def drag_box(self,event):
        if not self.box:return
        self.image.delete('box')
        self.image.create_rectangle(*self.box[:2],event.x,event.y,outline='#31ff89',tags='box')
    def end_box(self,event):
        if not self.box:return
        a,b,left,top,scale,w,h,ox,oy=self.box
        self.box=None
        self.image.delete('box')
        x1,x2=sorted(max(0,min(w,round((v-left)/scale))) for v in (a,event.x))
        y1,y2=sorted(max(0,min(h,round((v-top)/scale))) for v in (b,event.y))
        if min(x2-x1,y2-y1)<5:return
        self.win.set_area((ox+x1,oy+y1,x2-x1,y2-y1))

    def draw_image(self):
        cv=self.image
        cv.delete('all')
        if not self.frame:return
        ox,oy=getattr(self,'offset',(0,0))
        w,h,z,_,_=self.frame
        W,H=cv.winfo_width(),cv.winfo_height()
        scale=min((W-130)/w,(H-50)/h)
        if scale<=0:return
        dw,dh=max(1,int(w*scale)),max(1,int(h*scale))
        left,top=(W-dw)//2,(H-dh)//2
        from comparison import render
        pixels=render(z,w,h,1,dw,dh,0,self.top)
        self.photo=tk.PhotoImage(data=f'P6 {dw} {dh} 255\n'.encode()+pixels,format='PPM')
        self.transform=(left,top,scale,w,h,ox,oy)
        cv.attach((left,top,left+dw,top+dh),Raster('相机像素',self.frame,0,self.top/self.frame[4],(ox,oy),marks=self.marks))
        cv.create_image(left,top,image=self.photo,anchor='nw')
        cv.create_line(left,top,left,top+dh,left+dw,top+dh,fill='white')
        for v in ticks(0,w-1,max(1,dw//60),True):
            cv.create_text(left+v*scale,top+dh+11,text=v+ox,fill='white')
        for v in ticks(0,h-1,max(1,dh//30),True):
            cv.create_text(left-5,top+v*scale,text=v+oy,anchor='e',fill='white')
        cv.create_text(left+dw+32,top+dh,text='X (px)',fill='white')
        cv.create_text(left,top-13,text='Y (px)',fill='white')
        if self.box:
            x,y=self.image.winfo_pointerxy()
            self.image.create_rectangle(*self.box[:2],x-cv.winfo_rootx(),y-cv.winfo_rooty(),outline='#31ff89',tags='box')
        if self.marks:self.marks.draw(cv,(left,top,left+dw,top+dh),(0,w,0,h))

    def open_heat(self):
        if not self.data:return
        from plot_view import show_snapshot
        self.draw_heat()
        if self.heat.plots:
            _,plot,bounds=self.heat.plots[0]
            show_snapshot(self.heat,plot,bounds)

    def draw_heat(self):
        cv=self.heat
        cv.delete('all')
        self.readout.config(text='移动鼠标查看频率、像素位置及实测光强')
        if not self.data:return
        fit=self.showfit.get() and 'fitted' in self.data
        absolute=self.absolute.get() and not fit
        raw=self.data['fitted' if fit else 'raw']
        if self.only_y:raw=list(zip(*raw))
        avg=sum(map(sum,raw))/(len(raw)*len(raw[0]))
        limit=max(.01,max(abs(v/avg-1) for row in raw for v in row))
        dx=(cv.winfo_width()-170)/len(raw[0])
        dy=(cv.winfo_height()-60)/len(raw)
        dx,dy=max(.01,dx),max(.01,dy)
        self.step=dx,dy
        fx,fy=self.freq
        only_y=self.only_y
        def extra(i,j):
            if only_y:i,j=j,i
            return f'   {fx[i]/1e6:.8g} MHz'+(f' / {fy[j]/1e6:.8g} MHz' if fy else '')
        estimated={(j,i) if only_y else (i,j) for i,j in self.marks.estimated} if self.marks else set()
        heat=Heat('估计残差' if fit else self.metric.get(),raw,avg,limit,extra,absolute,estimated)
        cv.attach((60,30,60+dx*len(raw[0]),30+dy*len(raw)),heat)
        def color(t):
            k=round(245-165*abs(t))
            return '#%02x%02x%02x'%((245,k,k) if t>0 else (k,k,245))
        for j,row in enumerate(raw):
            y=30+j*dy
            if j%max(1,int(19/dy+.99))==0:cv.create_text(43,y+dy/2,text=j+1)
            for i,val in enumerate(row):
                x=60+i*dx
                if not j and i%max(1,int(28/dx+.99))==0:cv.create_text(x+dx/2,17,text=i+1)
                t=val/avg-1
                cv.create_rectangle(x,y,x+dx,y+dy,fill=color(t/limit),outline='white' if min(dx,dy)>6 else '')
                if (i,j) in estimated:
                    cv.create_rectangle(x+1,y+1,x+dx-1,y+dy-1,outline='#00bdcd',width=2,tags='estimated')
                label=f'{val:.0f}' if absolute else f'{t*100:+.0f}'
                if dx>max(27,7*len(label)) and dy>15:cv.create_text(x+dx/2,y+dy/2,text=label,font=('Segoe UI',8),tags='intensity')
        cv.create_text(25,15,text='Y / X')
        cv.create_text(cv.winfo_width()/2,cv.winfo_height()-14,text=('实测光强 (ADU)' if absolute else ('估计残差' if fit else '光强')+' 相对均值偏差 (%)')+'    横轴 X 表行，纵轴 Y 表行 · 青框为估算位置')
        for i,t in enumerate((1,.5,0,-.5,-1)):
            x,y=cv.winfo_width()-95,30+i*(cv.winfo_height()-64)/4
            cv.create_rectangle(x,y-7,x+15,y+7,fill=color(t),outline='')
            cv.create_text(x+20,y,text=f'{avg*(1+limit*t):.0f}' if absolute else f'{limit*t:+.1%}',anchor='w')

    def inspect(self,event):
        if not self.data or not hasattr(self,'step'):return
        i,j=int((event.x-60)//self.step[0]),int((event.y-30)//self.step[1])
        fx,fy=self.freq
        if self.only_y:i,j=j,i
        if 0<=i<len(fx) and 0<=j<(len(fy) or 1):
            x,y,bg,v=self.data['points'][j][i]
            x+=self.offset[0];y+=self.offset[1]
            ytext=f'Y{j+1} {fy[j]/1e6:.8f} MHz' if fy else ''
            self.readout.config(text=f"{'Y' if self.only_y else 'X'}{i+1} {fx[i]/1e6:.8f} MHz   {ytext}   ({x},{y}) px   背景 {bg:.1f} ADU   {self.metric.get()} {v:.1f} ADU   {v/self.data['avg']-1:+.2%}")

    def save_image(self):
        if self.win.busy or not self.frame:return
        f=filedialog.asksaveasfilename(parent=self.win,defaultextension='.pgm',initialfile='simulation.pgm' if self.source=='模拟' else 'mean.pgm')
        if not f:return
        try:
            from array import array
            w,h,z,_,n=self.frame
            pixels=array('H',((v+n//2)//n for v in z))
            pixels.byteswap()
            with open(f,'wb') as out:
                out.write(f'P5\n{w} {h}\n65535\n'.encode())
                pixels.tofile(out)
            self.status.config(text='已保存未拉伸的 16 位均值图')
        except OSError as exc:self.error(exc)

    def export(self):
        if self.win.busy or not self.data:return
        if self.cfg!=self.win.page.config_data():
            self.invalidate()
            self.error('阵列已改变，请重新采集')
            return
        path=filedialog.asksaveasfilename(parent=self.win,initialfile=('simulation' if self.source=='模拟' else 'intensity')+'.csv',defaultextension='.csv',filetypes=[('光强矩阵','*.csv')])
        if path:
            try:
                with open(path,'w',encoding='utf-8-sig',newline='') as f:csv.writer(f).writerows(zip(*self.data['raw']) if self.only_y else self.data['raw'])
                self.status.config(text=f'已导出扣背景{self.metric.get()}光强矩阵，按 Y 表行、X 表列排列。')
            except OSError as exc:self.error(exc)
