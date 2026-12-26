import tkinter as tk
from tkinter import ttk
import math,re
from decimal import Decimal
from array_wave import LENS,FS,dac_limit
from frequency_list import dialog
import phase_control as phases

def compact_entry(entry,source,digits):
    # Keep the full string in the model. Rendering and focus must never edit it.
    display=tk.StringVar(entry)
    entry.configure(textvariable=display)
    entry.display=display
    updating=False
    def render(*_):
        nonlocal updating
        if updating:return
        raw=source.get()
        try:
            value=float(raw)
            compact=f'{value:.{digits}f}'
            if not math.isfinite(value) or (value and not float(compact)):compact=raw
        except ValueError:compact=raw
        updating=True
        try:display.set(compact)
        finally:updating=False
    def edit(*_):
        nonlocal updating
        if updating:return
        updating=True
        try:source.set(display.get())
        finally:updating=False
    token=source.trace_add('write',render)
    display.trace_add('write',edit)
    entry.bind('<FocusOut>',render,add='+')
    entry.bind('<Return>',render,add='+')
    entry.bind('<Destroy>',lambda e:source.trace_remove('write',token),add='+')
    render()

class ToneEditor(ttk.Frame):
    def __init__(self,parent,index,owner):
        super().__init__(parent,padding=5)
        self.index=index
        self.owner=owner
        self.rows=[]
        self.hidden={}
        self.loading=False
        self.count=tk.StringVar()
        self.gain=tk.StringVar(value='100')
        self.max_dac=tk.StringVar(value='32767')
        self.span=tk.StringVar(value='80')
        self.center=tk.StringVar()
        self.steps=tk.StringVar()
        self.interval=tk.StringVar()
        self.grid_note=tk.StringVar()
        bar=ttk.Frame(self);bar.pack(fill='x')
        def field(p,title,v,width):
            ttk.Label(p,text=title).pack(side='left')
            entry=ttk.Entry(p,textvariable=v,width=width,justify='right')
            entry.pack(side='left',padx=(3,8))
            return entry
        def button(p,text,fn):
            ttk.Button(p,text=text,command=lambda:self.guard(fn)).pack(side='left',padx=(0,7))
        field(bar,'频点数',self.count,5)
        button(bar,'调整数量',self.resize)
        compact_entry(field(bar,'总振幅 %',self.gain,10),self.gain,4)
        field(bar,'满量程 ±mV',self.span,6)
        button(bar,'复制频点表',self.copy)
        button(bar,'粘贴频点表',self.paste)
        ttk.Label(bar,text='最大 DAC').pack(side='left')
        ttk.Combobox(bar,textvariable=self.max_dac,values=(32767,16383,8190),width=6).pack(side='left',padx=4)
        ttk.Label(bar,text='调低可为重排列峰值预留余量').pack(side='left')
        fill=ttk.Frame(self);fill.pack(fill='x',pady=4)
        self.reference=field(fill,'参考 MHz',self.center,16)
        self.reference.configure(validate='key',validatecommand=(self.register(self.valid_reference),'%P'))
        self.reference.bind('<FocusOut>',lambda _:self.snap())
        self.reference.bind('<Return>',lambda _:self.guard(self.uniform))
        self.step_entry=field(fill,'间隔',self.steps,8)
        self.step_entry.configure(validate='key',validatecommand=(self.register(lambda s:not s or (s.isascii() and s.isdigit() and len(s)<=7)),'%P'))
        self.step_entry.bind('<Return>',lambda _:self.guard(self.uniform))
        ttk.Label(fill,textvariable=self.interval).pack(side='left',padx=(0,10))
        self.steps.trace_add('write',self.update_interval)
        self.update_interval()
        button(fill,'等间隔计算',self.uniform)
        button(fill,'非均匀频率…',lambda:dialog(self))
        button(fill,'仅设等幅',self.equalize)
        line=ttk.Frame(self);line.pack(fill='x',pady=(0,3))
        self.phase_type=tk.StringVar(value=phases.AUTO)
        self.sweeps=tk.StringVar(value='3')
        ttk.Label(line,text='相位类型').pack(side='left')
        ttk.Combobox(line,textvariable=self.phase_type,values=phases.METHODS,width=21,state='readonly').pack(side='left',padx=6)
        ttk.Label(line,text='搜索轮数').pack(side='left')
        steps=ttk.Spinbox(line,textvariable=self.sweeps,from_=1,to=20,width=4,state='normal')
        steps.pack(side='left',padx=5)
        self.phase_type.trace_add('write',lambda *_:steps.config(state='normal' if self.phase_type.get()==phases.AUTO else 'disabled'))
        button(line,'计算并预览相位…',lambda:phases.preview(self))
        ttk.Label(line,text='应用时按最大 DAC × 总振幅比例归一化。').pack(side='left')
        ttk.Label(self,textvariable=self.grid_note).pack(anchor='w',pady=(0,3))
        box=ttk.Frame(self);box.pack(fill='both',expand=True)
        top=ttk.Frame(box);top.grid(row=0,column=0,sticky='ew')
        self.cv=tk.Canvas(box,highlightthickness=0,height=106,width=720,bg='SystemWindow')
        self.cv.grid(row=1,column=0,sticky='nsew')
        scroll=ttk.Scrollbar(box,command=self.cv.yview)
        scroll.grid(row=1,column=1,sticky='ns')
        self.cv.config(yscrollcommand=scroll.set)
        box.columnconfigure(0,weight=1);box.rowconfigure(1,weight=1)
        self.body=ttk.Frame(self.cv)
        win=self.cv.create_window((0,0),anchor='nw',window=self.body)
        self.cv.bind('<Configure>',lambda e:self.cv.itemconfigure(win,width=e.width))
        self.body.bind('<Configure>',lambda e:self.cv.config(scrollregion=self.cv.bbox('all')))
        for i,(text,w) in enumerate(zip(['编号','设定频率 MHz','振幅 DAC','初相 rad','实际频率 MHz','误差 Hz'],[5,23,18,18,22,14])):
            for group in (top,self.body):group.columnconfigure(i,weight=w,uniform='cols')
            ttk.Label(top,text=text,anchor='center').grid(row=0,column=i,sticky='ew')
        for v in (self.count,self.gain,self.span,self.max_dac):v.trace_add('write',self.changed)
    @property
    def denominator(self):
        return LENS[self.owner.length.get()] * 1_000_000 // FS
    @property
    def decimals(self):
        return -(Decimal(1)/Decimal(self.denominator)).normalize().as_tuple().exponent
    def valid_reference(self,text):
        return bool(re.fullmatch(r'[0-9]{0,3}(?:[.][0-9]{0,%d})?'%self.decimals,text))
    def anchor(self):
        try:v=float(self.center.get())
        except ValueError:raise ValueError('请输入参考频率 MHz')
        if not 0<v<=200 or round(v*self.denominator)==0:raise ValueError('参考频率超出可用范围')
        return round(v*self.denominator)
    def snap(self):
        try:k=self.anchor()
        except ValueError:return
        self.center.set(f'{k/self.denominator:.{self.decimals}f}'.rstrip('0').rstrip('.'))
    def delta(self):
        text=self.steps.get()
        if not text.isdigit() or not 1<=int(text)<=200*self.denominator:
            raise ValueError('间隔请输入正整数步数，实际间隔不能超过 200 MHz')
        return int(text)
    def spacing_hz(self):
        # The configuration format stores Hz for cross-version compatibility.
        try:return f'{self.delta()*1_000_000/self.denominator:.8f}'.rstrip('0').rstrip('.')
        except ValueError:return ''
    def load_hz(self,hz):
        try:k=round(float(hz)*self.denominator/1_000_000)
        except (ValueError,OverflowError):k=0
        self.steps.set(str(k) if 0<k<=200*self.denominator else '')
    def update_interval(self,*_):
        d=self.denominator
        try:value=f'{self.delta()/d:.{self.decimals}f}'.rstrip('0').rstrip('.')
        except ValueError:value='—'
        self.interval.set(f'/ {d} MHz  =  {value} MHz')
        self.grid_note.set(f'频率步进 {1_000_000/d:.7f}'.rstrip('0').rstrip('.')+' Hz。参考频率自动对齐最近格点。切换循环长度保留间隔步数，点击“等间隔计算”更新频点表。')
    def guard(self,fn):
        try:fn()
        except (ValueError,OverflowError,tk.TclError) as e:self.owner.info.config(text=f'CH{self.index}  {e}')
    def changed(self,*_):
        if not self.loading:self.owner.invalidate()
    def actual(self,j):
        fields,actual,err=self.rows[j]
        try:
            hz=float(fields[0].get())*1e6
            grid=FS/LENS[self.owner.length.get()]
            value=round(hz/grid)*grid
            actual.config(text=f'{value/1e6:.{self.decimals}f}'.rstrip('0').rstrip('.'))
            err.config(text=f'{value-hz:+.4f}')
        except (ValueError,OverflowError):
            actual.config(text='—');err.config(text='—')
        self.changed()
    def focus(self,e):
        y=e.widget.winfo_y(); h=e.widget.winfo_height()
        if y<self.cv.canvasy(0) or y+h>self.cv.canvasy(self.cv.winfo_height()):
            self.cv.yview_moveto(y/max(1,self.body.winfo_height()))
    def replace(self,values,reset=True):
        if not 1<=len(values)<=128:raise ValueError('频点数应在 1 至 128 之间')
        if reset:self.hidden.clear()
        self.loading=True
        for widget in self.body.winfo_children():widget.destroy()
        self.rows=[]
        self.count.set(len(values))
        for j,row in enumerate(values):
            ttk.Label(self.body,text=str(j+1),anchor='center').grid(row=j,column=0,sticky='ew')
            fields=[tk.StringVar(value=str(val)) for val in row]
            for col,v in enumerate(fields,1):
                e=ttk.Entry(self.body,textvariable=v,justify='right',width=8)
                if col>1:compact_entry(e,v,4 if col==2 else 8)
                e.grid(row=j,column=col,sticky='ew',padx=2,pady=1)
                e.bind('<FocusIn>',self.focus)
                e.bind('<MouseWheel>',lambda ev:self.cv.yview_scroll(-int(ev.delta/120),'units'))
                v.trace_add('write',lambda *_,r=j:self.actual(r))
            a=ttk.Label(self.body,anchor='center');a.grid(row=j,column=4,sticky='ew')
            b=ttk.Label(self.body,anchor='center');b.grid(row=j,column=5,sticky='ew')
            self.rows.append((fields,a,b));self.actual(j)
        self.cv.yview_moveto(0)
        self.loading=False
        self.changed()
    def raw(self):return [[v.get() for v in fields] for fields,_,_ in self.rows]
    def size(self):
        n=int(self.count.get())
        if not 1<=n<=128:raise ValueError('频点数应在 1 至 128 之间')
        return n
    def resize(self):
        n=self.size()
        old=self.raw()
        if n==len(old):return
        for j in range(n,len(old)):self.hidden[j]=old[j]
        values=old[:n]
        for j in range(len(old),n):
            if j in self.hidden:values.append(self.hidden[j])
            else:values.append([(round(float(values[-1][0])*self.denominator)+self.delta())/self.denominator,32767/n,0])
        if len(old)==1 and n>1 and old[0][1]=='32767' and not self.hidden:
            values[0][1]=32767/n
        self.replace(values,False)
    def uniform(self):
        n=self.size()
        k=self.anchor()
        delta=self.delta()
        self.snap()
        self.update_frequencies([(k+(i-(n-1)//2)*delta)/self.denominator for i in range(n)])
    def update_frequencies(self,values):
        grid=FS/LENS[self.owner.length.get()]
        bins=[round(v*1e6/grid) for v in values]
        if min(bins)<=0 or max(bins)*grid>200e6 or max(bins)*grid>=self.owner.rate_hz()/2:raise ValueError('频率越界')
        if len(set(bins))!=len(bins):raise ValueError('有频点量化到相同频率，请加长循环或修改频率')
        rows=self.raw()
        n=len(values)
        if len(rows)==1 and n>1 and rows[0][1]=='32767':rows[0][1]=32767/n
        self.replace([[v]+(rows[i][1:] if i<len(rows) else [32767/n,0]) for i,v in enumerate(values)])
    def equalize(self):
        n=self.size()
        if n!=len(self.rows):raise ValueError('请先调整数量')
        amplitude=str(dac_limit(self.max_dac.get())/n)
        for fields,_,_ in self.rows:fields[1].set(amplitude)
    def set_phases(self,values,amps):
        if len(values)!=len(self.rows):raise ValueError('相位数量不匹配')
        self.loading=True
        try:
            for (fields,_,_),phi,a in zip(self.rows,values,amps):
                fields[2].set(str(phi));fields[1].set(str(a))
        finally:self.loading=False
        self.changed()
    def copy(self):
        self.clipboard_clear()
        self.clipboard_append('\n'.join('\t'.join(row) for row in self.raw()))
    def paste(self):
        data=[]
        for line in self.clipboard_get().strip().splitlines():
            row=line.replace(',',' ').split()
            if not row:continue
            if len(row)!=3 or not all(math.isfinite(float(x)) for x in row):
                raise ValueError('需要三列数值：MHz、DAC、rad')
            data.append(row)
        self.replace(data)
    def read(self):
        if self.size()!=len(self.rows):raise ValueError(f'CH{self.index} 请先点“调整数量”')
        points=[]
        for i,row in enumerate(self.raw(),1):
            try:points.append(tuple(map(float,row)))
            except ValueError:raise ValueError(f'CH{self.index} 第 {i} 行请输入数字')
        return (len(points),points[0][0],1.,float(self.gain.get()),int(self.span.get())),points

