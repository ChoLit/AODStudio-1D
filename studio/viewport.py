"""Scrollable controls above an independently sized preview or terminal."""
import tkinter as tk
from tkinter import ttk

class Viewport(ttk.Frame):
    def __init__(self,parent,width=32,height=32):
        super().__init__(parent)
        self.pack(fill='both',expand=True)
        self.rowconfigure(0,weight=1)
        self.columnconfigure(0,weight=1)
        c=self.canvas=tk.Canvas(self,width=width,height=height,highlightthickness=0,
                                bg=ttk.Style().lookup('TFrame','background') or 'SystemButtonFace')
        c.grid(row=0,column=0,sticky='nsew')
        self.v=ttk.Scrollbar(self,command=c.yview)
        self.h=ttk.Scrollbar(self,orient='horizontal',command=c.xview)
        c.config(yscrollcommand=self.v.set,xscrollcommand=self.h.set)
        self.body=ttk.Frame(c)
        self.win=c.create_window(0,0,window=self.body,anchor='nw')
        self.pending=False
        self.dock=None
        for w in (self,self.body,c,parent):w.bind('<Configure>',self.request,add='+')
        top=self.winfo_toplevel()
        top.bind('<MouseWheel>',self.wheel,add='+')
        top.bind('<FocusIn>',self.focus_child,add='+')
    def reserve(self,widget,minimum,maximum,extra=0):
        self.dock=(widget,minimum,maximum,extra)
        self.request()
    def request(self,*_):
        if not self.pending:
            self.pending=True
            self.after_idle(self.resize)
    def resize(self):
        self.pending=False
        if not self.winfo_exists():return
        body=self.body
        w,h=body.winfo_reqwidth(),body.winfo_reqheight()
        if self.dock:
            widget,mn,mx,extra=self.dock
            if widget.winfo_manager():
                target=max(mn,min(mx,self.master.winfo_height()-extra-h))
                if int(widget.cget('height'))!=target:widget.configure(height=target)
        width,height=self.winfo_width(),self.winfo_height()
        if width<2 or height<2:return
        for _ in range(2):
            x=w>width
            y=h>height
            width=self.winfo_width()-(self.v.winfo_reqwidth() if y else 0)
            height=self.winfo_height()-(self.h.winfo_reqheight() if x else 0)
        if w>width:self.h.grid(row=1,column=0,sticky='ew')
        else:self.h.grid_remove()
        if h>height:self.v.grid(row=0,column=1,sticky='ns')
        else:self.v.grid_remove()
        w,h=max(width,w),max(height,h)
        self.canvas.itemconfigure(self.win,width=w,height=h)
        self.canvas.config(scrollregion=(0,0,w,h))
    def inside(self,w):
        return w==self.canvas or str(w).startswith(str(self.body)+'.') or w==self.body
    def wheel(self,e):
        if not self.inside(e.widget) or not self.winfo_ismapped():return
        if isinstance(e.widget,(ttk.Combobox,tk.Text,ttk.Treeview)):return
        if isinstance(e.widget,tk.Canvas) and e.widget!=self.canvas and e.widget.cget('yscrollcommand'):return
        scroll=self.canvas.xview_scroll if e.state&1 else self.canvas.yview_scroll
        scroll(-1 if e.delta>0 else 1,'units')
    def focus_child(self,e):
        w=e.widget
        if not self.inside(w) or not self.winfo_ismapped():return
        c=self.canvas
        for axis,dim in [('x','width'),('y','height')]:
            pos=getattr(w,'winfo_root'+axis)()-getattr(self.body,'winfo_root'+axis)()
            size=getattr(w,'winfo_'+dim)()
            shown=getattr(c,'winfo_'+dim)()
            length=getattr(self.body,'winfo_'+dim)()
            start=getattr(c,'canvas'+axis)(0)
            if length<=shown or size>shown:continue
            if pos<start or pos+size>start+shown:
                getattr(c,axis+'view_moveto')(max(0,pos-(shown-size)//2)/length)
