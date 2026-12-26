"""Read-only plot snapshots; all coordinates refer to the input arrays."""
import math
from array import array
import tkinter as tk
from tkinter import ttk
from plot_scale import ticks,axes

def clamp(x,a,b):return min(b,max(a,x))

class Series:
    def __init__(self,title,n,step,value,unit,x0=0,limits=None,color='#005193',spectrum=False,second=None,bars=False):
        self.title,self.step,self.value,self.unit=title,step,value,unit
        self.n,self.x0,self.color,self.spectrum,self.second,self.bars=n,x0,color,spectrum,second,bars
        self.bounds=limits or (0,n-1)
    def read(self,x,y):
        i=clamp(round(x),0,self.n-1)
        text=f'{self.x0+i*self.step:.10g}  →  {self.value(i):.7g} {self.unit}'
        if self.second:text+=f'   最佳 {self.second(i):.6g} {self.unit}'
        return text
    def draw(self,c,box,view):
        a,b,low,high=view
        X,Y=axes(c,box,(self.x0+a*self.step,self.x0+b*self.step),(low,high),self.title)
        w=int(box[2]-box[0])
        first,last=max(0,math.ceil(a)),min(self.n-1,math.floor(b))
        stride=max(1,math.ceil((last-first+1)/w))
        for func,color in [(self.value,self.color),(self.second,'#c45216')]:
            if not func:continue
            pts=[]
            for j in range(first,last+1,stride):
                if stride==1:ids=[j]
                else:
                    group=range(j,min(last+1,j+stride))
                    ids=[max(group,key=func)]
                    if not self.spectrum:ids=sorted([min(group,key=func),*ids])
                for i in ids:
                    x=X(self.x0+i*self.step)
                    y=Y(clamp(func(i),low,high))
                    if self.bars or self.spectrum:
                        c.create_line(x,Y(low),x,y,fill=color,width=max(1,.72*w/(b-a)) if self.bars else 1)
                    else:
                        pts.extend((x,y))
                        if b-a<70:c.create_oval(x-2,y-2,x+2,y+2,fill=color,outline='')
            if len(pts)>2:c.create_line(*pts,fill=color,width=1.4)

class PeakMarks:
    def __init__(self,trace,ids,axes,radius,square=False):
        self.square=square
        self.radius=radius
        self.grid=trace.get('grid',{})
        self.missing=trace.get('missing',{})
        self.estimated=trace.get('estimated',{})
        self.found=[] if self.grid or self.missing else trace.get('found',[])
        self.axes=[axis for axis in axes if axis]
        self.ids=ids
        self.corners=[]
        limits=[{axis.index(min(axis)),axis.index(max(axis))} for axis in self.axes]
        for (i,j),(x,y) in {**self.grid,**self.missing,**self.estimated}.items():
            ij=(i,j)[:len(ids)]
            if all(k in ends for k,ends in zip(ij,limits)):
                label='('+','.join(str(k+1) for k in ij)+')'
                self.corners.append((x,y,label))
        count=len(self.grid) if self.grid or self.missing else len(self.found)
        target=math.prod(map(len,self.axes))
        channels=', '.join(f'CH{k}' for k in ids)
        self.text=f'({channels})   '+('定位峰' if self.grid or self.missing else '候选峰')+f' {count}/{target}'
        if self.estimated:self.text+=f'   估算 {len(self.estimated)}'
        if self.missing:self.text+=f'   未通过 {len(self.missing)}'
    def draw(self,c,box,view):
        l,t,r,b=box
        x0,x1,y0,y1=view
        sx,sy=(r-l)/(x1-x0),(b-t)/(y1-y0)
        def pos(x,y):return l+(x+.5-x0)*sx,t+(y+.5-y0)*sy
        def inside(x,y):return x0<=x<x1 and y0<=y<y1
        for group,color in ((self.found,'#ffbf29'),(self.grid.values(),'#54ef70'),(self.estimated.values(),'#00deff'),(self.missing.values(),'#ff4747')):
            for x,y in group:
                if not inside(x,y):continue
                a,d=pos(x,y)
                rx,ry=max(2,self.radius*sx),max(2,self.radius*sy)
                if color=='#ff4747':
                    for sign in (-1,1):c.create_line(a-rx,d-sign*ry,a+rx,d+sign*ry,fill=color,width=2,tags='marks')
                elif self.square:
                    rx,ry=(self.radius+.5)*sx,(self.radius+.5)*sy
                    c.create_rectangle(a-rx,d-ry,a+rx,d+ry,outline=color,tags='marks')
                else:c.create_oval(a-rx,d-ry,a+rx,d+ry,outline=color,tags='marks')
        if not self.corners:return
        cx=sum(x for x,y,_ in self.corners)/len(self.corners)
        cy=sum(y for x,y,_ in self.corners)/len(self.corners)
        for x,y,label in self.corners:
            if not inside(x,y):continue
            a,d=pos(x,y)
            dx=1 if x>=cx else -1
            dy=1 if y>=cy else -1
            px=clamp(a+dx*(26+self.radius*sx),l+23,r-23) if r-l>=70 else a+dx*30
            py=clamp(d+dy*(13+self.radius*sy),t+8,b-8) if b-t>=40 else d+dy*14
            c.create_line(a,d,px,py,fill='#ffe858',tags='marks')
            item=c.create_text(px,py,text=label,fill='#fff16b',font=('Segoe UI',9,'bold'),tags=('marks','corner'))
            bg=c.create_rectangle(*c.bbox(item),fill='#182330',outline='',tags='marks')
            c.tag_lower(bg,item)

class Raster:
    def __init__(self,title,frame,low,high,offset=(0,0),lut=None,region=None,marks=None):
        self.marks=marks
        self.title,self.frame,self.low,self.high,self.offset,self.lut=title,frame,low,high,offset,lut
        self.bounds=region or (0,frame[0],0,frame[1])
    def read(self,x,y):
        x,y=int(x),int(y)
        w,h,z,_,n=self.frame
        return f'X {x+self.offset[0]}   Y {y+self.offset[1]} px   {z[y*w+x]/n:.2f} ADU'
    def paint(self,c,box,v):
        from comparison import render,sqrt_palette
        l,t,r,b=box
        x,u,y,q=v
        w,h,z,_,n=self.frame
        sub=z
        if v!=(0,w,0,h):
            sub=array(z.typecode)
            for j in range(y,q):sub.extend(z[j*w+x:j*w+u])
        pixels=render(sub,u-x,q-y,n,r-l,b-t,self.low,self.high,self.lut or sqrt_palette)
        c.photo=tk.PhotoImage(data=f'P6 {r-l} {b-t} 255\n'.encode()+pixels,format='PPM')
        c.create_image(l,t,anchor='nw',image=c.photo)
        if self.marks:self.marks.draw(c,box,v)

class Heat(Raster):
    def __init__(self,title,rows,avg,limit,extra=None,absolute=False,estimated=()):
        self.absolute,self.estimated=absolute,estimated
        self.title,self.rows,self.avg,self.limit,self.extra=title,rows,avg,limit,extra
        self.bounds=(0,len(rows[0]),0,len(rows))
        self.offset=(1,1)
    def read(self,x,y):
        i,j=int(x),int(y)
        v=self.rows[j][i]
        hint="估算位置 · " if (i,j) in self.estimated else ""
        return hint+f'X {i+1}   Y {j+1}   {v:.6g} ADU  {v/self.avg-1:+.2%}'+(self.extra(i,j) if self.extra else '')
    def paint(self,c,box,v):
        l,t,r,b=box
        x,u,y,q=v
        dx,dy=(r-l)/(u-x),(b-t)/(q-y)
        for j in range(y,q):
            for i in range(x,u):
                val=self.rows[j][i]/self.avg-1
                k=round(245-165*min(1,abs(val)/self.limit))
                color='#%02x%02x%02x'%((245,k,k) if val>0 else (k,k,245))
                a,d=l+(i-x)*dx,t+(j-y)*dy
                c.create_rectangle(a,d,a+dx,d+dy,fill=color,outline='white' if min(dx,dy)>5 else '')
                if (i,j) in self.estimated:
                    c.create_rectangle(a,d,a+dx,d+dy,outline='#00bdcd',width=2)
                label=f'{self.rows[j][i]:.0f}' if self.absolute else f'{val:+.1%}'
                if dx>max(36,8*len(label)) and dy>18:c.create_text(a+dx/2,d+dy/2,text=label)

def locate(box,v,x,y):
    l,t,r,b=box
    if l<=x<r and t<=y<b:
        a,u,d,q=v
        return a+(x-l)*(u-a)/(r-l),d+(y-t)*(q-d)/(b-t)

class Plot(tk.Canvas):
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw)
        self.plots=[]
        self.bind('<Motion>',self.hover,add='+')
        self.bind('<Leave>',lambda e:self.delete('cursor_value'))
        self.bind('<MouseWheel>',self.open)
        self.bind('<Button-3>',self.open)
    def delete(self,*tags):
        if 'all' in tags:self.plots.clear()
        super().delete(*tags)
    def attach(self,box,plot,yrange=None):
        v=(*plot.bounds,*yrange) if yrange else plot.bounds
        self.plots.append((box,plot,v))
    def hit(self,e):
        for box,plot,v in self.plots:
            p=locate(box,v,e.x,e.y)
            if p:return plot,v,p
    def hover(self,e):
        self.delete('cursor_value')
        hit=self.hit(e)
        if not hit:return
        plot,_,p=hit
        y=4 if e.y>self.winfo_height()/2 else self.winfo_height()-23
        text=self.create_text(self.winfo_width()/2,y,anchor='n',text=plot.read(*p),fill='white',tags='cursor_value')
        bg=self.create_rectangle(*self.bbox(text),fill='#143854',outline='',tags='cursor_value')
        self.tag_lower(bg,text)
    def open(self,e):
        hit=self.hit(e)
        if not hit:return
        plot,v,p=hit
        return show_snapshot(self,plot,v,p,getattr(e,'delta',0))

def show_snapshot(source,plot,bounds,point=None,delta=0):
    # One snapshot per workbench. Live redraws can replace the Raster object.
    root=source._root()
    win=getattr(root,'_snapshot_viewer',None)
    if win is None:
        win=Viewer(root,plot,bounds)
        root._snapshot_viewer=win
        def clear(event):
            if event.widget is win and root._snapshot_viewer is win:
                root._snapshot_viewer=None
        win.bind('<Destroy>',clear,add='+')
    else:
        same=(delta and win.source is source and win.full==bounds
              and type(win.plot) is type(plot) and win.plot.title==plot.title)
        win.plot=plot
        if not same:
            win.title('图像快照 · '+plot.title)
            win.full=win.view=bounds
            win.line=isinstance(plot,Series)
        if hasattr(win,'drag'):del win.drag
        win.note.config(text='移动鼠标读取数据')
        if win.state() in ('iconic','withdrawn'):win.deiconify()
        win.lift()
    win.source=source
    if point is not None and delta:
        win.zoom(point,.66 if delta>0 else 1.55)
    else:win.draw()
    return 'break'

class Viewer(tk.Toplevel):
    def __init__(self,parent,plot,v):
        super().__init__(parent)
        self.title('图像快照 · '+plot.title)
        self.geometry('880x560')
        self.minsize(450,290)
        self.plot,self.full,self.view=plot,v,v
        self.line=isinstance(plot,Series)
        bar=ttk.Frame(self,padding=5)
        bar.pack(fill='x')
        ttk.Button(bar,text='复位',command=self.reset).pack(side='left')
        ttk.Label(bar,text='  滚轮缩放，曲线按 Ctrl + 滚轮缩放纵轴。左键拖动平移，双击复位。当前为快照。').pack(side='left')
        self.note=ttk.Label(self,text='移动鼠标读取数据',padding=5)
        self.note.pack(side='bottom')
        c=self.cv=tk.Canvas(self,bg='white',highlightthickness=0)
        c.pack(fill='both',expand=True)
        self.box=(0,0,0,0)
        c.bind('<Configure>',lambda e:self.draw())
        c.bind('<MouseWheel>',self.wheel)
        c.bind('<Motion>',self.motion)
        c.bind('<Button-1>',lambda e:setattr(self,'drag',(e.x,e.y,self.view,self.box)))
        c.bind('<B1-Motion>',self.pan)
        c.bind('<Double-Button-1>',lambda e:self.reset())
        self.bind('<Escape>',lambda e:self.destroy())
    def reset(self):
        self.view=self.full
        self.draw()
    def set_view(self,a,y,w,h):
        x0,x1,y0,y1=self.full
        w=clamp(w,min(2,x1-x0),x1-x0)
        h=clamp(h,(y1-y0)/1000 if self.line else min(2,y1-y0),y1-y0)
        a=clamp(a,x0,x1-w)
        y=clamp(y,y0,y1-h)
        self.view=(a,a+w,y,y+h) if self.line else tuple(map(round,(a,a+w,y,y+h)))
        self.draw()
    def zoom(self,p,f):
        a,b,y,q=self.view
        x,t=p
        g=1 if self.line else f
        self.set_view(x+(a-x)*f,t+(y-t)*g,(b-a)*f,(q-y)*g)
    def wheel(self,e):
        p=locate(self.box,self.view,e.x,e.y)
        if p:
            factor=.66 if e.delta>0 else 1.55
            if self.line and e.state&4:
                a,b,y,q=self.view
                center=y+q-p[1]
                self.set_view(a,center+(y-center)*factor,b-a,(q-y)*factor)
            else:self.zoom(p,factor)
        self.motion(e)
    def pan(self,e):
        if not hasattr(self,'drag'):return
        x,t,(a,b,y,q),(l,u,r,d)=self.drag
        if r>l and d>u:self.set_view(a+(x-e.x)*(b-a)/(r-l),y+(t-e.y)*(q-y)/(d-u)*(-1 if self.line else 1),b-a,q-y)
    def motion(self,e):
        c=self.cv
        c.delete('cross')
        p=locate(self.box,self.view,e.x,e.y)
        if not p:return
        self.note.config(text=self.plot.read(*p))
        l,t,r,b=self.box
        c.create_line(e.x,t,e.x,b,fill='#7493ac',dash=(3,3),tags='cross')
        c.create_line(l,e.y,r,e.y,fill='#7493ac',dash=(3,3),tags='cross')
    def draw(self):
        c=self.cv
        c.delete('all')
        W,H=c.winfo_width(),c.winfo_height()
        if W<150 or H<120:return
        self.box=70,34,W-38,H-36
        if self.line:
            self.plot.draw(c,self.box,self.view)
            return
        x,u,y,q=self.view
        if not isinstance(self.plot,Heat):
            scale=min((W-108)/(u-x),(H-70)/(q-y))
            w,h=max(1,round(scale*(u-x))),max(1,round(scale*(q-y)))
            l,t=(W+32-w)//2,(H-h)//2
            self.box=l,t,l+w,t+h
        l,t,r,b=self.box
        self.plot.paint(c,self.box,self.view)
        c.create_text(W/2,14,text=self.plot.title)
        ox,oy=self.plot.offset
        for i in ticks(x,u-1,max(1,(r-l)//65),True):
            c.create_text(l+(i-x+.5)*(r-l)/(u-x),b+14,text=i+ox)
        for j in ticks(y,q-1,max(1,(b-t)//28),True):
            c.create_text(l-8,t+(j-y+.5)*(b-t)/(q-y),text=j+oy,anchor='e')
