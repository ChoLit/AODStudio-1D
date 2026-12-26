"""Small spreadsheet and numeric heat map. Only visible cells are drawn."""
import tkinter as tk
from tkinter import ttk,messagebox
import re, math

def split_cells(s):
    lines=[line for line in s.strip('\r\n').splitlines() if line.strip()]
    return [[v.strip() for v in re.split(r'[\t,，]',line)] if re.search(r'[\t,，]',line)
            else line.split() for line in lines]

def color(v,lo,hi):
    stops=((44,85,151),(139,202,221),(246,249,234),(255,204,119),(194,77,49))
    t=2 if hi==lo else min(4,max(0,(v-lo)/(hi-lo)*4))
    i=min(int(t),3)
    return '#%02x%02x%02x'%tuple(round(a+(b-a)*(t-i)) for a,b in zip(stops[i],stops[i+1]))

class Sheet(ttk.Frame):
    def __init__(self,master,*,axes=None,changed=lambda:None):
        super().__init__(master)
        self.axes=axes
        self.changed=changed
        self.heat=axes is not None
        self.rows=[]
        self.editor=None
        self.at=self.anchor=(0,0)
        self.history=[]
        self.h=39 if self.heat else 27
        self.w=103 if self.heat else 146
        self.left=120 if self.heat else 52
        self.top=33
        self.offset=[0,0]
        self.cv=cv=tk.Canvas(self,width=790,height=278,background='#fafbfc',highlightthickness=0,takefocus=True)
        self.v=ttk.Scrollbar(self,command=lambda *a:self.scroll(0,*a))
        self.b=ttk.Scrollbar(self,orient='horizontal',command=lambda *a:self.scroll(1,*a))
        cv.grid(row=0,column=0,sticky='nsew')
        self.v.grid(row=0,column=1,sticky='ns')
        self.b.grid(row=1,column=0,sticky='ew')
        self.columnconfigure(0,weight=1)
        self.rowconfigure(0,weight=1)
        self.info=ttk.Label(self)
        self.info.grid(row=2,column=0,sticky='w')
        cv.bind('<Configure>',lambda e:self.draw())
        cv.bind('<Button-1>',self.click)
        cv.bind('<B1-Motion>',self.drag)
        cv.bind('<Double-1>',lambda e:self.begin())
        cv.bind('<KeyPress>',self.key)
        cv.bind('<MouseWheel>',lambda e:self.scroll(int(bool(e.state&1)),'scroll',-1 if e.delta>0 else 1,'units'))
        for seq,fn in [('<<Copy>>',self.copy),('<<Paste>>',self.paste),('<Control-a>',self.all),('<Control-z>',self.undo)]:
            cv.bind(seq,lambda e,f=fn:f() or 'break')

    def set_data(self,data):
        if not data or not data[0] or any(len(r)!=len(data[0]) for r in data):
            raise ValueError('请检查粘贴或导入数据，每行列数应相同')
        self.cancel()
        self.rows=[list(map(str,r)) for r in data]
        self.offset=[0,0]
        self.at=self.anchor=(0,0)
        self.history.clear()
        self.draw()

    def sizes(self):
        return (max(1,(self.cv.winfo_height()-self.top)//self.h),
                max(1,(self.cv.winfo_width()-self.left)//self.w))
    def shape(self):return len(self.rows),len(self.rows[0])
    def bounds(self):
        a,b=self.anchor
        i,j=self.at
        return min(i,a),min(j,b),max(i,a),max(j,b)
    def draw(self):
        if not self.rows:return
        cv=self.cv
        cv.delete('cell')
        nr,nc=self.shape()
        if nc==2 and not self.heat:self.w=max(146,(cv.winfo_width()-self.left-2)//2)
        count=self.sizes()
        for k,(size,bar) in enumerate(((nr,self.v),(nc,self.b))):
            self.offset[k]=max(0,min(self.offset[k],size-count[k]))
            bar.set(self.offset[k]/size,min(1,(self.offset[k]+count[k])/size))
        r,c=self.offset
        a,b,d,e=self.bounds()
        def box(x,y,w,h,label,bg,fg='#1f3449',outline='#d5dee7',thick=1):
            cv.create_rectangle(x,y,x+w,y+h,fill=bg,outline=outline,width=thick,tags='cell')
            cv.create_text(x+w/2,y+h/2,text=label,fill=fg,font=('Segoe UI',9),tags='cell')
        if self.heat:
            values=[float(v) for row in self.rows for v in row]
            lo,hi=min(values),max(values)
        colwidth=self.w
        box(0,0,self.left,self.top,'Y / X MHz' if self.heat else '#','#dce5ef')
        for j in range(c,min(nc,c+count[1]+1)):
            x=self.left+(j-c)*colwidth
            if self.heat:title=f'{self.axes[0][j]/1e6:.9g}'
            elif hasattr(self,'headers'):title=self.headers[j]
            elif nc==2:title=['A   频率 MHz','B   标定值'][j]
            else:title='Y / X MHz' if j==0 else f'X {j}'
            box(x,0,colwidth,self.top,title,'#dce5ef')
        for i in range(r,min(nr,r+count[0]+1)):
            y=self.top+(i-r)*self.h
            name=(f'{self.axes[1][i]/1e6:.10g}' if len(self.axes)>1 else '系数') if self.heat else str(i+1)
            box(0,y,self.left,self.h,name,'#dce5ef')
            for j in range(c,min(nc,c+count[1]+1)):
                x=self.left+(j-c)*colwidth
                s=self.rows[i][j]
                sel=a<=i<=d and b<=j<=e
                bg=('#deefff' if sel else '#eef3f8' if not j or (not i and nc>2) else 'white')
                fg='#122d43'
                if self.heat:
                    v=float(s)
                    bg=color(v,lo,hi)
                    fg='white' if int(bg[3:5],16)<128 else fg
                    s=f'{v:.7g}'
                elif len(s)>17:s=s[:16]+'…'
                box(x,y,colwidth,self.h,s,bg,fg)
        i,j=self.at
        if r<=i<=r+count[0] and c<=j<=c+count[1]:
            x=self.left+(j-c)*colwidth
            y=self.top+(i-r)*self.h
            cv.create_rectangle(x+1,y+1,x+colwidth-1,y+self.h-1,outline='#0073ce',width=3,tags='cell')
        extra=f'   低 {lo:.6g}  →  高 {hi:.6g}' if self.heat else ''
        self.info.config(text=f'第 {i+1} 行，第 {j+1} 列    {self.rows[i][j]}{extra}     双击编辑 · Ctrl+C/V 复制粘贴 · Ctrl+Z 撤销')
    def scroll(self,k,action,v,*args):
        if not self.commit():return
        if action=='moveto':self.offset[k]=round(float(v)*self.shape()[k])
        else:self.offset[k]+=int(v)*(self.sizes()[k] if args and args[0]=='pages' else 1)
        self.draw()
    def select(self,i,j,extend=False):
        nr,nc=self.shape()
        self.at=(min(max(0,i),nr-1),min(max(0,j),nc-1))
        if not extend:self.anchor=self.at
        for k,(pos,count) in enumerate(zip(self.at,self.sizes())):
            self.offset[k]=max(pos-count+1,min(pos,self.offset[k]))
        self.draw()
    def position(self,e):
        return self.offset[0]+(e.y-self.top)//self.h,self.offset[1]+(e.x-self.left)//self.w
    def click(self,e):
        if not self.commit():return
        self.cv.focus_set()
        if e.y>=self.top and e.x>=self.left:self.select(*self.position(e),bool(e.state&1))
    def drag(self,e):
        if self.editor is None:self.select(*self.position(e),True)
    def all(self):
        self.anchor=(0,0)
        self.select(*self.shape(),True)
    def copy(self):
        a,b,d,e=self.bounds()
        self.clipboard_clear()
        self.clipboard_append('\n'.join('\t'.join(r[b:e+1]) for r in self.rows[a:d+1]))
    def paste(self):
        try:
            data=split_cells(self.clipboard_get())
            if not data:return
            if not self.heat and self.at==(0,0):
                n,m=self.shape()
                if m==2 and len(data)==1 and len(data[0])==n and n>2:data=[[v] for v in data[0]]
                if m==2 and len(data)==n and all(len(r)==1 for r in data):self.select(0,1)
                elif m>2 and len(data)==n-1 and len(data[0])==m-1:self.select(1,1)
                elif len(data)>=2 and ((m==2 and len(data[0])==2) or (m>2 and data[0][0]=='0')):
                    if len(data)!=n or len(data[0])!=m:
                        if messagebox.askyesno('替换标定表','粘贴区域尺寸不同，是否用这组数据替换完整标定表？',parent=self):
                            self.set_data(data);self.changed()
                        return
            self.put(data)
        except (ValueError,tk.TclError) as e:messagebox.showerror('无法粘贴',str(e),parent=self)
    def put(self,data):
        i,j=self.at
        n,m=self.shape()
        if i+len(data)>n or any(j+len(r)>m or len(r)!=len(data[0]) for r in data):
            raise ValueError('粘贴区域超出表格或列数不一致')
        if self.heat and any(not math.isfinite(float(s)) or float(s)<=0 for r in data for s in r):
            raise ValueError('系数必须为有限正数')
        self.history.append((self.at,[row[j:j+len(data[0])] for row in self.rows[i:i+len(data)]]))
        self.history=self.history[-32:]
        for k,row in enumerate(data):self.rows[i+k][j:j+len(row)]=row
        self.changed()
        self.draw()
    def undo(self):
        if not self.history:return
        pos,old=self.history.pop()
        self.select(*pos)
        self.put(old)
        self.history.pop()
    def cancel(self):
        if self.editor is not None:
            box=self.editor
            self.editor=None
            box.destroy()
            self.cv.focus_set()
    def commit(self):
        if self.editor is not None:
            try:self.put([[self.editor.get().strip()]])
            except ValueError:
                self.info.config(text='系数必须为有限正数，请更正或按 Esc 取消')
                self.editor.focus_set()
                return False
            self.cancel()
        return True
    def begin(self,char=None):
        if self.editor is not None:return
        i,j=self.at
        self.select(i,j)
        box=self.editor=ttk.Entry(self.cv,justify='center')
        box.place(x=self.left+(j-self.offset[1])*self.w,y=self.top+(i-self.offset[0])*self.h,width=self.w,height=self.h)
        box.insert(0,self.rows[i][j] if char is None else char)
        if char is None:box.select_range(0,'end')
        box.focus_set()
        def move(di,dj):
            if self.commit():self.select(i+di,j+dj)
            return 'break'
        box.bind('<Return>',lambda e:move(1,0))
        box.bind('<Tab>',lambda e:move(0,1))
        box.bind('<Escape>',lambda e:self.cancel())
        box.bind('<FocusOut>',lambda e:self.commit() if self.editor is box else None)
    def key(self,e):
        if e.state&4:return
        shifts={'Up':(-1,0),'Down':(1,0),'Left':(0,-1),'Right':(0,1),'Tab':(0,1)}
        if e.keysym in shifts:
            a,b=shifts[e.keysym]
            self.select(self.at[0]+a,self.at[1]+b,bool(e.state&1))
        elif e.keysym in ('Return','F2'):self.begin()
        elif e.char and e.char in '0123456789.-+':self.begin(e.char)
        else:return
        return 'break'
