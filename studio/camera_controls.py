"""Shared camera identity, right-aligned ADC depth and software crop."""
import tkinter as tk
from tkinter import ttk
import threading,queue
from devices import scan_cameras
from grid_measure import peaks

DEFAULT='PCO（默认设备）'
class Cameras:
    def __init__(self,root,dll):
        self.root=root
        self.dll=dll
        self.name=tk.StringVar(value=DEFAULT)
        self.bits=tk.StringVar(value='14')
        self.entries={}
        self.requested=None
        self.boxes=[]
        self.scanning=False
        self.locked=lambda:False
        self.message=tk.StringVar()
        self.roi=[tk.StringVar(value=v) for v in ('全图','0','0','1392','1040')]
    def controls(self,row,include_bits=True):
        ttk.Label(row,text='相机设备').pack(side='left')
        box=ttk.Combobox(row,textvariable=self.name,values=[DEFAULT],width=34,state='readonly')
        box.pack(side='left',padx=3)
        box.bind('<<ComboboxSelected>>',self.selected)
        self.boxes.append(box)
        ttk.Button(row,text='扫描相机',command=self.scan).pack(side='left')
        if include_bits:
            ttk.Label(row,text='  有效位').pack(side='left')
            ttk.Spinbox(row,from_=8,to=16,textvariable=self.bits,width=3).pack(side='left')
        ttk.Label(row,textvariable=self.message,wraplength=350).pack(side='left',padx=5)
    def selected(self,*_):
        self.requested=None
        self.message.set('请核对相机和有效位数')
    def identity(self):
        entry=self.entries.get(self.name.get()) or self.requested
        if entry and entry.get('serial'):
            return {k:str(entry.get(k,'')) for k in ('vendor','model','serial')}
        return None
    def restore_device(self,device):
        # Resolve the portable identifier only against this machine's scan.
        self.requested=device
        if not device:
            self.name.set(DEFAULT)
            self.message.set('默认 PCO 未绑定序列号，请扫描并核对设备')
            return
        matches=[name for name,d in self.entries.items()
                 if d['vendor']==device['vendor'] and str(d['serial'])==device['serial']]
        if len(matches)==1:
            self.name.set(matches[0])
            self.requested=None
            self.message.set('已匹配保存的相机，请核对有效位数')
        else:
            self.name.set(f"待匹配 {device['vendor']} / SN {device['serial']}")
            self.message.set('保存的相机未匹配，请扫描相机或手动选择')
    def roi_text(self):
        mode,x,y,w,h=[v.get() for v in self.roi]
        if mode=='手动':return f'手动 X={x} Y={y} 宽={w} 高={h} px'
        return '全图' if mode=='全图' else '自动（每次独立寻框）'

    def set_region(self,area):
        for var,value in zip(self.roi[1:],area):var.set(str(value))
        self.roi[0].set('手动')

    def region(self,row):
        ttk.Label(row,text='软件 ROI').pack(side='left')
        mode=ttk.Combobox(row,textvariable=self.roi[0],values=('全图','自动','手动'),width=6,state='readonly')
        mode.pack(side='left',padx=3)
        self.region_controls=[mode]
        for name,v in zip(('X','Y','宽','高'),self.roi[1:]):
            ttk.Label(row,text=name).pack(side='left')
            e=ttk.Entry(row,textvariable=v,width=6)
            e.pack(side='left',padx=3)
            self.region_controls.append(e)
        self.roi[0].trace_add('write',lambda *_:self.lock_region(self.region_locked))
        self.lock_region(False)

    def lock_region(self,locked):
        self.region_locked=locked
        self.region_controls[0].state(['disabled' if locked else '!disabled'])
        manual=self.roi[0].get()=='手动'
        for e in self.region_controls[1:]:e.state(['!disabled' if manual and not locked else 'disabled'])
    def scan(self):
        if self.scanning or self.locked():
            self.message.set('请等待采集、迭代或扫描完成')
            return
        self.scanning=True
        self.message.set('正在扫描 PCO 和 Basler…')
        dll=self.dll.get()
        q=queue.Queue()
        def work():
            try:q.put(scan_cameras(dll))
            except Exception as exc:q.put(([],[str(exc)]))
        def done():
            if q.empty():return self.root.after(70,done)
            entries,notes=q.get()
            self.scanning=False
            wanted=self.identity()
            self.entries={f"{d['vendor']} {d['model']} / SN {d['serial']}":d for d in entries}
            names=list(self.entries) or [DEFAULT]
            for box in self.boxes:box.configure(values=names)
            if wanted:
                self.restore_device(wanted)
                return
            if self.name.get()==DEFAULT and len(names)==1:self.name.set(names[0])
            if self.name.get() not in names:self.name.set('请按序列号选择设备')
            self.message.set(f'找到 {len(entries)} 台，请核对有效位数' if entries else '未找到相机，请检查设备占用和驱动。缺少 DLL 可在“程序设置”中定位。')
        threading.Thread(target=work,daemon=True).start()
        done()
    def settings(self,physical=True):
        mode=self.roi[0].get()
        area=[int(v.get()) for v in self.roi[1:]] if mode=='手动' else None
        if area and (min(area[:2])<0 or min(area[2:])<1):raise ValueError('ROI 左上角从 0 开始，宽高应为正数')
        bits=int(self.bits.get())
        if not 8<=bits<=16:raise ValueError('相机有效位须为 8–16')
        d=dict(roi_mode=mode,roi=area,bits=bits)
        if physical:
            if self.scanning:raise ValueError('请等待相机扫描结束')
            if self.requested:
                raise ValueError(f"请扫描并匹配保存的相机 SN {self.requested['serial']}，或手动选择设备")
            label=self.name.get()
            if label!=DEFAULT and label not in self.entries:raise ValueError('请重新选择相机')
            d.update(camera_id=self.entries.get(label),camera_label=label)
        return d

def area_for(frame,settings,expected=None,trace=None):
    w,h,z,_,n=frame
    mode=settings.get('roi_mode','全图')
    if mode=='手动':
        x,y,a,b=settings['roi']
        if min(x,y)<0 or min(a,b)<1 or x+a>w or y+b>h:raise ValueError(f'手动 ROI 超出当前图像 {w} × {h}')
        return x,y,a,b
    if mode=='自动':
        if expected:
            try:xy=peaks(frame,expected,int(settings.get('search_radius',4)),trace=trace,partial=True)
            except ValueError:return 0,0,w,h
            if len(xy)<expected:return 0,0,w,h
        else:
            # Preview needs no frequency table. Ignore isolated hot pixels.
            from statistics import median
            base=median(z[::max(1,len(z)//8000)])
            floor=base+max(3*n,.12*(max(z)-base))
            xmin,ymin,xmax,ymax=w,h,-1,-1
            for i,v in enumerate(z):
                if v<=floor or not (0<i%w<w-1 and 0<i//w<h-1):continue
                if min(z[i-1],z[i+1],z[i-w],z[i+w])<=floor:continue
                y,x=divmod(i,w)
                xmin=min(xmin,x);ymin=min(ymin,y);xmax=max(xmax,x);ymax=max(ymax,y)
            if xmax<0:raise ValueError('未找到有效光斑')
            xy=[(xmin,ymin),(xmax,ymax)]
        xs,ys=zip(*xy)
        pad=max(40,int(settings.get('search_radius',4))+3,int(settings.get('radius',6))+8)
        x=max(0,min(xs)-pad);y=max(0,min(ys)-pad)
        return x,y,min(w,max(xs)+pad+1)-x,min(h,max(ys)+pad+1)-y
    return 0,0,w,h

def crop(frame,area):
    w,h,z,high,n=frame
    x,y,a,b=area
    if (x,y,a,b)==(0,0,w,h):return frame
    if x+a>w or y+b>h:raise ValueError('图像尺寸已改变，请重新采集')
    def part(src):
        out=src[:0]
        for j in range(y,y+b):out.extend(src[j*w+x:j*w+x+a])
        return out
    data=part(z)
    return a,b,data,part(high) if not isinstance(high,int) else max(data)/n,n

