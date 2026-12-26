from native_lib import Native,resolve
import tkinter as tk
from plot_view import Plot,Series,Raster,Heat
from burst import fast,P,I
from array import array
from pathlib import Path
from statistics import median
palette=array('B',Path(__file__).with_name('inferno.rgb').read_bytes())
if len(palette)!=768:raise ValueError('Inferno 色表不完整')

fast.preview.argtypes=[P,I,I,I,I,I,I,I,P,P]
fast.preview.restype=None

class Photos(Plot):
    def __init__(self,parent):
        super().__init__(parent,bg='white',highlightthickness=0)
        self.marks={}
        self.frames={}
        self.labels={}
        self.sqrt=True
        self.bind('<Configure>',lambda e:self.draw())

    def reset(self,live):
        self.marks={}
        self.frames={}
        self.labels={}
        self.mode='实拍' if live else '模拟'
        self.delete('all')

    def draw(self):
        self.delete('all')
        self.photos=[]
        if not self.frames:return
        w,h=self.winfo_width(),self.winfo_height()
        group=['initial','best'] if 'initial' in self.frames else ['scan']
        compact=h<240
        side=min(800,w//len(group)-68,h-(80 if compact else 125))
        if side<50:return
        maximum=max(self.frames[k][0][3] for k in group if k in self.frames)
        minimum=max(0,min(round(median(f[2][::509])/f[4]) for f,_ in self.frames.values()))
        maximum=max(minimum+1,maximum)
        lut=sqrt_palette if self.sqrt else palette
        for col,key in enumerate(group):
            if key not in self.frames:continue
            frame,ms=self.frames[key]
            width,height,sums,_,n=frame
            if len(sums)!=width*height or sums.typecode!='I':continue
            dw=max(1,round(side*width/max(width,height)))
            dh=max(1,round(side*height/max(width,height)))
            buf=render(sums,width,height,n,dw,dh,minimum,maximum,lut)
            photo=tk.PhotoImage(data=f'P6 {dw} {dh} 255\n'.encode()+buf,format='PPM')
            self.photos.append(photo)
            left=round((col+.5)*w/len(group)-dw/2)+8
            top=(28 if compact else 38)+(side-dh)//2
            title={'scan':getattr(self,'caption','全视野扫描'),'initial':'优化前','best':'最佳轮'}[key]
            self.create_text(left+dw/2,15,text=f'{self.mode}   {title}   '+self.labels.get(key,''),font=('Microsoft YaHei UI',10,'bold'))
            self.attach((left,top,left+dw,top+dh),Raster(title+' · ROI 像素',frame,minimum,maximum,lut=lut,marks=self.marks.get(key)))
            self.create_image(left,top,image=photo,anchor='nw')
            if key in self.marks:self.marks[key].draw(self,(left,top,left+dw,top+dh),(0,width,0,height))
            for p in range(5):
                self.create_text(left+p*dw/4,top+dh+12,text=round((width-1)*p/4))
                self.create_text(left-6,top+p*dh/4,text=round((height-1)*p/4),anchor='e')
            self.create_text(left+dw/2,top+dh+30,text=f'ROI X (px)      曝光 {ms:g} ms')
            self.create_text(left-39,top+dh/2,text='Y (px)',angle=90)
        if compact:return
        x=w/2-256
        for i in range(256):
            rgb=palette[3*i:3*i+3].tobytes().hex()
            self.create_rectangle(x+2*i,h-37,x+2*i+2,h-24,fill='#'+rgb,outline='')
        for i in range(5):
            self.create_text(x+128*i,h-12,text=round(minimum+(maximum-minimum)*(i/4)**(2 if self.sqrt else 1)))
        self.create_text(x-12,h-31,text='Inferno',anchor='e')
        self.create_text(x+524,h-31,text='ADU  ·  平方根色标' if self.sqrt else 'ADU  ·  线性色标',anchor='w')

import ctypes as c
view=Native('camera_view.dll')
view.render_camera.argtypes=[P,I,I,I,I,I,c.c_double,c.c_double,P,P]
view.render_camera.restype=None
sqrt_palette=array('B')
for value in range(256):
    k=round(255*(value/255)**.5)
    sqrt_palette.extend(palette[3*k:3*k+3])

def render(z,w,h,n,dw,dh,low,high,lut=sqrt_palette):
    if len(z)!=w*h or z.itemsize not in (2,4) or len(lut)!=768:raise ValueError('预览图像格式错误')
    out=array('B',[0])*(dw*dh*3)
    view.render_camera(z.buffer_info()[0],z.itemsize,w,h,dw,dh,low*n,high*n,lut.buffer_info()[0],out.buffer_info()[0])
    return out.tobytes()
