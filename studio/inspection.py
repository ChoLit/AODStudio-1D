"""Dockable, read-only inspection and bounded continuous camera preview."""
import json,threading,queue,time
import tkinter as tk
from tkinter import ttk
from contextlib import nullcontext
from grid_panel import GridPanel
from spot_panel import Camera, SETTINGS
from camera_controls import area_for,crop
from camera_io import acquire,simulate
from burst import camera
from diagnostics import log

def open_camera(page):
    page.inspection.show()

def take_background(player,hard_stop,token,take,ms,bits):
    from spectrum import STATUS,READY,TRIGGERED,ENABLE
    index,packet=player.index,player.active_packet
    status=player.io.get(STATUS)
    if not player.running or packet is None or status&READY or not status&TRIGGERED:
        raise RuntimeError('板卡播放状态异常，未拍摄背景')
    if token.is_set() or hard_stop.is_set():raise RuntimeError('已取消')
    player.stop()
    try:
        if not player.io.get(STATUS)&READY or any(player.io.get(ENABLE+100*i) for i in range(4)):
            raise RuntimeError('关断回读异常，不恢复输出，请核查板卡')
    except Exception:
        hard_stop.set()
        raise
    try:
        if token.wait(.12) or hard_stop.is_set():raise RuntimeError('已取消')
        frame=take(ms,3)
        if frame[3]>=(1<<bits)-1:raise ValueError('背景饱和，请降低曝光')
        log.info('DARK frames=%s exposure_ms=%s peak=%s',frame[4],ms,frame[3])
        return frame
    finally:
        if not hard_stop.is_set():
            try:player.play(index,packet,hard_stop)
            except Exception as exc:raise RuntimeError('原波形恢复失败，请核查板卡。'+str(exc)) from exc
            if hard_stop.is_set():player.stop()
            else:token.wait(.12)

def subtract_frame(frame,dark):
    from array import array
    w,h,z,_,n=frame
    if dark[:2]!=(w,h) or len(z)!=len(dark[2]):raise ValueError('背景尺寸变化，请重新启动预览')
    m=dark[4]
    values=array('I',(v if (v:=a*m-b*n)>0 else 0 for a,b in zip(z,dark[2])))
    return w,h,values,max(values)/(n*m),n*m

class Inspection(tk.Frame):
    def __init__(self,book,page,cameras):
        super().__init__(book)
        self.page=page
        self.cameras=cameras
        self.busy=self.floating=False
        self.cancel=None
        self.options={}
        try:saved=json.loads(SETTINGS.read_text(encoding='utf8'))
        except (OSError,ValueError):saved={}
        if saved.get('source') not in ('图像文件','自定义','模拟'):saved['source']='所选相机'
        row=ttk.Frame(self,padding=3)
        row.pack(fill='x')
        self.pin=tk.BooleanVar(value=False)
        ttk.Checkbutton(row,text='浮窗置顶',variable=self.pin,command=self.pin_window).pack(side='right')
        self.dock=ttk.Button(row,text='弹出浮窗',command=self.toggle)
        self.dock.pack(side='right',padx=3)
        self.live=ttk.Button(row,text='实时预览',command=self.start_live)
        self.live.pack(side='right',padx=3)
        for k,label,value,width in [('source','来源','所选相机',11),('ms','曝光 ms','.1',7),('frames','帧数',3,4),
                                     ('interval','帧间 ms',500,6)]:
            ttk.Label(row,text=label).pack(side='left')
            var=self.options[k]=tk.StringVar(value=saved.get(k,value))
            ctrl=ttk.Combobox(row,textvariable=var,values=('所选相机','图像文件','自定义','模拟'),state='readonly',width=width) if k=='source' else ttk.Entry(row,textvariable=var,width=width)
            ctrl.pack(side='left',padx=4)
        page.uniform_panel.fields['ms']=self.options['ms']
        page.uniform_panel.defaults['fields']['ms']=self.options['ms'].get()
        self.auto_exp=page.uniform_panel.auto
        ttk.Checkbutton(row,text='自动曝光',variable=self.auto_exp).pack(side='left')
        self.options.update(dll=cameras.dll,bits=cameras.bits)
        row=ttk.Frame(self,padding=3)
        row.pack(fill='x')
        cameras.controls(row)
        self.dark=tk.BooleanVar(value=False)
        self.dark_busy=False
        self.dark_box=ttk.Checkbutton(row,text='实时预览自动拍背景并扣除',variable=self.dark)
        self.dark_box.pack(side='left',padx=5)
        row=ttk.Frame(self,padding=3)
        row.pack(fill='x')
        cameras.region(row)
        self.freeze=ttk.Button(row,text='固定当前视野',command=self.freeze_area,state='disabled')
        self.freeze.pack(side='left',padx=3)
        self.pattern_cycles=tk.StringVar(value='1')
        ttk.Label(row,text='   图案曝光周期数').pack(side='left')
        ttk.Spinbox(row,from_=1,to=32,width=4,textvariable=self.pattern_cycles).pack(side='left',padx=3)
        ttk.Label(row,text='× 4.416 ms').pack(side='left')
        self.last_area=None
        self.mode_hint=ttk.Label(self,text='选通道后采集或预览，单轴时另一轴选“无”。曝光与自动曝光和阵列均匀化共用。图案反馈单独按周期曝光。可左拖框选 ROI，滚轮放大。')
        self.mode_hint.pack(anchor='w')
        self.gridview=GridPanel(self)
        self.gridview.pack(fill='both',expand=True)
        for var in [cameras.name,*cameras.roi]:var.trace_add('write',self.gridview.invalidate)
        self.load_profile(page.calibration_state)

    def offer_area(self,area):
        self.last_area=area
        self.freeze.state(['!disabled' if area and not self.cameras.region_locked else 'disabled'])

    def freeze_area(self):
        if self.last_area and not self.cameras.region_locked:
            self.set_area(self.last_area)

    def set_area(self,area):
        if self.cameras.region_locked:return
        self.stop_live()
        self.cameras.set_region(area)
        self.mode_hint.config(text=f'已固定手动 ROI {tuple(area)}，光强检查和均匀化共用。请重新采集或启动预览。')

    def camera_settings(self):
        d=Camera.camera_settings(self)
        physical=d['source']=='所选相机'
        d.update(self.cameras.settings(physical))
        if physical:
            d['source']='Basler' if (d['camera_id'] or {}).get('vendor')=='Basler' else 'PCO pixelfly USB'
            d['auto_exposure']=self.auto_exp.get()
        return d

    pending_profile=None
    def profile(self):
        if self.pending_profile is not None:
            from copy import deepcopy
            return deepcopy(self.pending_profile)
        g=self.gridview
        return dict(device=self.cameras.identity(),
                    options={k:v.get() for k,v in self.options.items() if k!='dll'},
                    auto=self.auto_exp.get(),dark=self.dark.get(),metric=g.metric.get(),
                    pattern_cycles=self.pattern_cycles.get(),roi=[v.get() for v in self.cameras.roi],
                    channels=[v.get() for v in g.channels],flags=[v.get() for v in g.flags],
                    search_radius=g.search_radius.get(),radius=g.radius.get())
    def restore_settings(self,data):
        self.pending_profile=None
        if not data:
            if not self.busy:self.load_profile({})
            self.mode_hint.config(text='此阵列未保存完整的光强检查设置，请核对当前相机、曝光和 ROI。')
            return
        if self.busy or self.cameras.scanning:
            self.pending_profile=data
            self.mode_hint.config(text='已载入阵列。当前采集或扫描结束后将恢复该阵列的相机与测量设置。')
            def retry():
                if self.pending_profile is not data:return
                if self.busy or self.cameras.scanning:self.after(100,retry)
                else:self.restore_settings(data)
            self.after(100,retry)
            return
        self.gridview.invalidate()
        g=self.gridview
        for k in ('source','bits','ms','interval','frames'):self.options[k].set(data['options'][k])
        self.auto_exp.set(data['auto'])
        self.pattern_cycles.set(data.get('pattern_cycles','1'))
        self.dark.set(data.get('dark',False))
        for var,value in zip(self.cameras.roi,data['roi']):var.set(value)
        for var,value in zip(g.channels+g.flags,data['channels']+data['flags']):var.set(value)
        g.radius.set(data['radius'])
        g.search_radius.set(data.get('search_radius','4'))
        if 'metric' in data:g.metric.set(data['metric'])
        if 'device' in data:self.cameras.restore_device(data['device'])
        self.mode_hint.config(text='已恢复相机和测量设置。'+('实时预览自动拍背景已勾选，确认后会短暂关断输出。' if self.dark.get() else '请核对设备、曝光与 ROI。'))
    def load_profile(self,data):
        self.pending_profile=None
        self.gridview.invalidate()
        uniform=self.page.uniform_panel
        for var,other in zip(self.gridview.channels+self.gridview.flags,
                              [uniform.x,uniform.y,uniform.vertical,uniform.flip,uniform.flipy]):
            var.set(other.get())

    def show(self):
        if self.floating:
            self.tk.call('wm','deiconify',self._w)
            self.tk.call('raise',self._w)
        else:self.master.select(self)

    def pin_window(self):
        if self.floating:self.tk.call('wm','attributes',self._w,'-topmost',int(self.pin.get()))
    def toggle(self):
        root=self.master.winfo_toplevel()
        if self.floating:
            root.wm_forget(self)
            self.master.insert(self.tab_index,self,text='  光强检查  ')
            self.master.select(self)
        else:
            self.master.select(self.page)
            self.tab_index=self.master.index(self)
            self.master.forget(self)
            root.wm_manage(self)
            self.tk.call('wm','title',self._w,'光强检查 · 实时预览')
            self.tk.call('wm','geometry',self._w,'1070x720')
            self.tk.call('wm','protocol',self._w,'WM_DELETE_WINDOW',self.register(self.toggle))
        self.floating=not self.floating
        self.pin_window()
        self.dock.config(text='放回标签页' if self.floating else '弹出浮窗')

    def stop_live(self):
        if self.cancel:self.cancel.set()

    def start_live(self):
        if self.cancel:
            self.stop_live()
            return
        if self.busy or self.page.uniform_panel.job:return
        try:
            from native_lib import resolve
            resolve('camera_view.dll')
            d=self.camera_settings()
            if d['ms']>500:raise ValueError('实时预览曝光请设为 500 ms 以内')
            if d['source']=='图像文件':raise ValueError('实时预览请选择相机或模拟')
            owner=None
            if self.dark.get():
                if d['source'] not in ('PCO pixelfly USB','Basler'):raise ValueError('自动拍背景仅适用于所选 PCO 或 Basler 相机')
                owner=self.dark_claim()
                if owner is None:return
        except Exception as exc:
            self.gridview.error(exc)
            return
        self.dark_busy=owner is not None
        released=threading.Event()
        self.dark_box.state(['disabled'])
        view=self.gridview
        view.invalidate()
        view.heat.pack_forget()
        view.status.config(text='正在启动预览…')
        self.busy=True
        self.cancel=token=threading.Event()
        d.update(cancel=token,frames=1,interval=0)
        self.live.config(text='停止预览')
        log.info('LIVE start %s',d)
        q=queue.Queue(maxsize=1)
        done=queue.Queue()
        def worker():
            try:
                mode=d['source']
                ctx=camera(d) if mode in ('Basler','PCO pixelfly USB') else nullcontext()
                with ctx as take:
                    area=dark=None
                    ms=d['ms']
                    adjust=8 if d['auto_exposure'] else 0
                    while not token.is_set():
                        if mode=='模拟':
                            w,h,z=simulate([1,2,3,4,5],[1]*5)
                            frame=w,h,z,max(z),1
                        elif mode=='自定义':
                            w,h,z,high,n=acquire(dict(d,ms=ms))
                            frame=w,h,z,max(high),n
                        else:frame=take(ms,1)
                        if area is None and d['roi_mode']=='手动':area=area_for(frame,d)
                        if adjust:
                            adjust-=1
                            peak=crop(frame,area)[3] if area else frame[3]
                            ratio=peak/((1<<d['bits'])-1)
                            if not .40<=ratio<=.68 and adjust:
                                ms=round(max(.005,min(10,ms*max(.3,min(4,.54/max(.001,ratio))))),3)
                                continue
                            adjust=0
                        if owner and dark is None:
                            try:dark=take_background(*owner,token,take,ms,d['bits'])
                            finally:released.set()
                            continue
                        warning=''
                        if area is None:
                            try:area=area_for(frame,d)
                            except ValueError:warning='未锁定 ROI，正在显示全图'
                        result=crop(frame,area) if area else frame
                        if dark is not None:
                            saturated=result[3]>=(1<<d['bits'])-1
                            result=subtract_frame(result,crop(dark,area) if area else dark)
                            warning+='  已扣背景'+('  原图饱和，请降低曝光' if saturated else '')
                        if not q.full():q.put((result,area,ms,warning))
                        token.wait(.04)
                done.put('')
            except Exception as exc:
                log.exception('LIVE camera')
                done.put('' if token.is_set() and str(exc)=='已取消' else str(exc))
        def poll():
            if self.dark_busy and (released.is_set() or not done.empty()):
                self.dark_busy=False
                self.dark_finish()
            try:
                if d!=dict(self.camera_settings(),cancel=token,frames=1,interval=0):token.set()
            except Exception:token.set()
            if not q.empty() and not token.is_set():
                frame,area,ms,warning=q.get()
                self.offer_area(area)
                view.frame=frame
                view.top=((1<<d['bits'])-1)*frame[4]
                if frame[3]>=(1<<d['bits'])-1:warning='饱和，请降低曝光'
                view.offset=area[:2] if area else (0,0)
                view.draw_image()
                view.status.config(text=f"实时  {d.get('camera_label',d['source'])}  {ms:g} ms  峰值 {frame[3]:g} ADU  ROI {area}  {warning}")
            if done.empty():
                self.after(35,poll)
                return
            if self.dark_busy:
                self.dark_busy=False
                self.dark_finish()
            error=done.get()
            log.info('LIVE end error=%s',error)
            self.busy=False
            self.dark_box.state(['!disabled'])
            self.cancel=None
            self.live.config(text='实时预览')
            view.heat.pack(fill='both',expand=True)
            view.invalidate()
            view.status.config(text=error or '实时预览已停止。请重新采集后分析。')
        try:threading.Thread(target=worker,daemon=False).start()
        except Exception as exc:done.put(str(exc))
        self.after(35,poll)

