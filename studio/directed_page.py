"""One row per atom, one duration per simultaneous sweep."""
import tkinter as tk
from tkinter import ttk
import array_chooser
from move_bank import CURVES
from directed import direct_settings,return_mode,return_label,edge_count,RETURN_MODES
from pathlib import Path
import wave_files as wf
import threading,queue,json,math,re
from types import SimpleNamespace as NS
from directed import goals,compile_route,compile_full,target_file,check_target,save_segments

class DirectedPage(ttk.Frame):
    def __init__(self,book,app):
        super().__init__(book,padding=8)
        self.app=app
        self.route=self.key=self.origin=None
        self.working=False
        self.steps=[];self.drafts={};self.index=0
        self.enabled=tk.BooleanVar()
        self.enabled.trace_add('write',lambda *_:self.app.listener.schedule_paint())
        self.whole=tk.BooleanVar()
        from viewport import Viewport
        self.form=Viewport(self)
        body=self.form.body
        def row():
            w=ttk.Frame(body);w.pack(fill='x',pady=3);return w
        def btn(label,fn):ttk.Button(bar,text=label,command=fn).pack(side='left',padx=3)
        bar=row()
        ttk.Checkbutton(bar,text='重排列后执行一维定向搬运',variable=self.enabled).pack(side='left')
        for name,flag in [('指定原子终点',False),('完整阵列 · 选择目标静态阵列',True)]:
            ttk.Radiobutton(bar,text=name,variable=self.whole,value=flag,command=self.switch).pack(side='left',padx=4)
        from sweep_view import configure
        btn('预计算并检查',lambda:configure(self))
        btn('保存方案路径',lambda:app.manager.guard(app.manager.save_route))
        btn('恢复路径',lambda:app.manager.guard(app.manager.restore_route))
        btn('旧版载入',lambda:self.file(True))
        self.info=ttk.Label(bar);self.info.pack(side='right')
        bar=row()
        self.pick=ttk.Combobox(bar,width=12,state='readonly')
        self.pick.pack(side='left')
        self.pick.bind('<<ComboboxSelected>>',lambda e:self.render(self.pick.current()))
        btn('新增下一步',self.insert)
        btn('删除本步',self.remove)
        ttk.Label(bar,text='本步搬运时间 µs').pack(side='left',padx=(18,4))
        self.duration=ttk.Entry(bar,width=10);self.duration.pack(side='left')
        ttk.Label(bar,text='到达后循环保持，等待下一次触发。').pack(side='left',padx=10)
        bar=row()
        self.return_drafts={}
        self.direct=tk.IntVar(value=0)
        self.back_us=tk.StringVar(value='1000')
        self.back_curve=tk.StringVar(value=CURVES[0])
        self.back_ramp=tk.StringVar(value='15')
        ttk.Label(bar,text='返程方式').pack(side='left')
        for value,label in enumerate(RETURN_MODES):
            ttk.Radiobutton(bar,text=label,variable=self.direct,value=value).pack(side='left',padx=4)
        self.back_box=ttk.Frame(bar)
        for label,w in [('直返时间 µs',ttk.Entry(self.back_box,textvariable=self.back_us,width=9)),
                        ('曲线',ttk.Combobox(self.back_box,textvariable=self.back_curve,values=CURVES,state='readonly',width=11))]:
            ttk.Label(self.back_box,text=label).pack(side='left',padx=4);w.pack(side='left')
        ttk.Label(self.back_box,text='单侧加速 %').pack(side='left',padx=4)
        self.back_accel=ttk.Entry(self.back_box,textvariable=self.back_ramp,width=6)
        self.back_accel.pack(side='left')
        self.back_label=ttk.Label(bar,text='去程与对应返程共用曲线和时间。')
        self.back_label.pack(side='left',padx=8)
        examples=ttk.Frame(body)
        examples.pack(fill='x',pady=(0,3))
        ttk.Label(examples,text='示例  ·  第 1 次触发在 A 重排，第 2、3、4 次依次到 B、C、D。到 D 后，每个箭头代表再触发一次。',foreground='#415569').pack(anchor='w')
        choices=ttk.Frame(examples)
        choices.pack(fill='x',pady=(2,0))
        self.return_examples=[]
        for i,(path,detail) in enumerate((
                ('D → C → B → A','逐站返回，每站等待下一沿'),
                ('D → A','一次扫频回 A，途中不停留'),
                ('D → A','直接切换，不扫频，输出可能跳变'))):
            choices.columnconfigure(i,weight=1,uniform='return')
            example=tk.Label(choices,text=f'{RETURN_MODES[i]}  ·  共 {7 if i==0 else 5} 次触发\n{path}    {detail}',
                             anchor='w',justify='left',padx=7,pady=4,cursor='hand2',highlightthickness=1)
            example.grid(row=0,column=i,sticky='ew',padx=2)
            example.bind('<Button-1>',lambda event,k=i:self.direct.set(k) if not self.app.move.edit_blocked() and self.direct.get()!=k else None)
            self.return_examples.append(example)
        self.highlight_return()
        self.setting_return=False
        for var in (self.direct,self.back_us,self.back_curve,self.back_ramp):
            var.trace_add('write',self.return_changed)
        bar=row()
        self.manual_bar=bar
        ttk.Label(bar,text='搬运到 (MHz)').pack(side='left')
        self.dest=tk.StringVar()
        self.destbox=ttk.Entry(bar,textvariable=self.dest,width=48)
        self.destbox.pack(side='left',fill='x',expand=True,padx=6)
        self.destbox.bind('<Return>',lambda e:self.apply_dest())
        self.apply_button=ttk.Button(bar,text='填入本步终点',command=self.apply_dest)
        self.apply_button.pack(side='left')
        ttk.Button(bar,text='查看重排列起点设置',command=lambda:app.book.select(app.move)).pack(side='left',padx=4)
        self.file_bar=bar=ttk.Frame(body)
        btn('选择初始静态阵列 A…',self.pick_initial)
        self.initial=ttk.Label(bar)
        self.initial.pack(side='left',padx=5)
        btn('选择目标静态阵列…',self.pick_target)
        self.file_label=ttk.Label(bar)
        self.file_label.pack(side='left',padx=4)
        self.note_row=row()
        self.note=ttk.Label(self.note_row,text='请先指定固定的重排列目标。')
        self.note.pack(side='left')
        head=row();self.headers=[]
        for i,title in enumerate(['原子编号','起点 (MHz)','指定终点 (MHz)','实际终点 (MHz)']):
            head.columnconfigure(i,weight=1,uniform='c')
            label=ttk.Label(head,text=title,anchor='center',relief='groove',padding=5)
            label.grid(row=0,column=i,sticky='ew');self.headers.append(label)
        box=ttk.Frame(body);box.pack(fill='both',expand=True)
        cv=self.cv=tk.Canvas(box,highlightthickness=0,height=200)
        sb=ttk.Scrollbar(box,command=cv.yview);sb.pack(side='right',fill='y')
        cv.config(yscrollcommand=sb.set);cv.pack(fill='both',expand=True)
        self.gridbox=ttk.Frame(cv)
        for i in range(4):self.gridbox.columnconfigure(i,weight=1,uniform='c')
        win=cv.create_window(0,0,window=self.gridbox,anchor='nw')
        cv.bind('<Configure>',lambda e:cv.itemconfigure(win,width=e.width))
        self.gridbox.bind('<Configure>',lambda e:cv.config(scrollregion=cv.bbox('all')))
        cv.bind('<MouseWheel>',self.wheel)
        self.gridbox.bind('<MouseWheel>',self.wheel)
    def return_spec(self):
        if self.direct.get()==2:return "jump"
        if not self.direct.get():return None
        return direct_settings((self.back_us.get(),CURVES.index(self.back_curve.get()),self.back_ramp.get()))
    def highlight_return(self):
        for i,w in enumerate(self.return_examples):
            selected=i==self.direct.get()
            bg,fg,border=('#fff0dc','#8c420c','#c87826') if i==2 else ('#e1f2fc','#07517d','#3782b6')
            w.config(bg=bg if selected else '#f4f6f8',fg=fg if selected else '#425568',
                     highlightbackground=border if selected else '#d8e0e6')
    def return_changed(self,*_):
        if self.setting_return:return
        self.highlight_return()
        if self.direct.get()==1:
            self.back_label.pack_forget()
            self.back_box.pack(side='left',padx=6)
            self.back_accel.config(state='normal' if self.back_curve.get()==CURVES[3] else 'disabled')
        else:
            self.back_box.pack_forget()
            jump=self.direct.get()==2
            self.back_label.config(text='末沿直接切回初态，输出可能跳变。' if jump else '去程与对应返程共用曲线和时间。',
                                   foreground='#a34811' if jump else '#354960')
            self.back_label.pack(side='left',padx=8)
        if self.origin is not None:
            self.return_drafts[self.origin]=(self.direct.get(),self.back_us.get(),self.back_curve.get(),self.back_ramp.get())
        self.invalidate()
    def restore_return(self,values):
        self.setting_return=True
        try:
            for var,value in zip((self.direct,self.back_us,self.back_curve,self.back_ramp),values):
                var.set(value)
        finally:self.setting_return=False
        self.return_changed()
    def set_return(self,spec):
        spec=direct_settings(spec)
        us,k,r=spec if return_mode(spec)==1 else (1000,0,15)
        self.restore_return((return_mode(spec),str(us),CURVES[k],str(r)))
    def switch(self):
        self.invalidate()
        self.origin=None
        self.refresh()
    def pick_initial(self):
        if self.app.move.edit_blocked():return
        try:
            if self.app.manager.choose(True):return
        except Exception as exc:self.note.config(text=str(exc));return
        name=array_chooser.choose(self,True)
        if name:
            self.app.move.choose_bank(name)
            self.note.config(text=self.app.move.note['text'] if not self.app.move.working else '正在校验初始波形和移动库…')
    def pick_target(self):
        if self.app.move.edit_blocked():return
        try:
            self.refresh()
            if not self.steps:raise ValueError('请先在静态阵列页设置有效的初始阵列')
            if self.app.manager.choose(False):return
            path=array_chooser.choose(self)
            if not path:return
            self.set_target(path)
        except Exception as exc:self.note.config(text=str(exc))
    def set_target(self,path):
        packet,_,sha=target_file(path)
        path=packet[0].wave_path
        _,bank,_=self.context()
        if bank:check_target(bank.first,packet)
        step=self.steps[self.index]
        step.uid=None
        step.target=(str(Path(path).resolve()),sha)
        step.tones=packet[0].tone_rows
        self.invalidate()
        self.render(self.index)
        self.app.listener.schedule_paint()
        previous=self.steps[self.index-1].target if self.index else None
        start_sha=(previous[1] if previous else None) if self.index else getattr(bank,'sha',None)
        self.note.config(text='本步起点与目标的波形完全相同，不会产生位移。请核对所选频率。' if sha==start_sha else '已载入目标，按每路频率从低到高一一配对。请核对各路频率、有效 DAC 振幅及相位，再预计算。')
    def show_target(self,step):
        _,bank,_=self.context()
        source=self.steps[self.index-1].tones if self.index else (bank.first[0].tone_rows if bank else None)
        target=step.tones
        self.file_label.config(text=self.app.manager.caption(Path(step.target[0]),getattr(step,'uid',None)) if step.target else '本步尚未选择目标静态阵列')
        self.initial.config(text='A  '+(self.app.manager.caption(bank.first[0].wave_path,self.app.arr.managed_id) if bank else '请先加载初始阵列库'))
        def fmt(t):
            f,a,p=t
            return (f'{f/1e6:.12g}',f'{a:.5g} / {p:.6g}')
        idx=0
        for ch in range(4):
            a=sorted(source[ch]) if source else []
            b=sorted(target[ch]) if target else []
            for k in range(max(len(a),len(b))):
                x,u=fmt(a[k]) if k<len(a) else ('—','—')
                y,v=fmt(b[k]) if k<len(b) else ('—','—')
                for col,value in enumerate((f'CH{ch} · {k+1}',x,y,u+' → '+v)):
                    label=ttk.Label(self.gridbox,text=value,anchor='center',padding=(1,4))
                    label.grid(row=idx,column=col,sticky='ew')
                    label.bind('<MouseWheel>',self.wheel)
                idx+=1
        if not idx:
            ttk.Label(self.gridbox,text='先载入初始阵列 A 的重排列库，再为每步选择目标 static.json。所有光镊同步移动，包含空阱。',padding=14).grid(row=0,column=0,columnspan=4)
    def full_file(self,b,load):
        path=b.path/'directed_arrays.json'
        if load:
            obj=json.loads(path.read_text(encoding='utf8'))
            if obj['sha']!=b.sha or not obj['steps']:raise ValueError('初始静态波形不符或步骤为空')
            rows=[]
            for item in obj['steps']:
                folder=item['folder']
                if not re.fullmatch('static_[0-9a-f]{20}',folder):raise ValueError('目标目录无效')
                filename=item.get('file','static.json')
                if not filename or Path(filename).name!=filename:raise ValueError('目标文件名无效')
                name=wf.ROOT/folder/filename
                packet,_,sha=target_file(name,item['sha'])
                check_target(b.first,packet)
                step=self.step(item['us'])
                step.curve=tuple(item['curve']) if item.get('curve') else None
                step.target=(str(packet[0].wave_path.resolve()),sha)
                step.tones=packet[0].tone_rows
                rows.append(step)
            self.steps[:]=rows
            self.set_return(obj.get('direct'))
            self.invalidate();self.render(0)
        else:
            _,targets=self.params()
            wf.atomic(path,json.dumps(dict(sha=b.sha,direct=self.return_spec(),steps=[dict(folder=Path(n).parent.name,file=Path(n).name,sha=sha,us=us,curve=st.curve)
                for st,(n,sha,us) in zip(self.steps,targets)]),indent=2).encode())
        self.note.config(text='已载入整阵列路径，请重新预计算。' if load else '已保存整阵列路径到初始库。')
    def wheel(self,e):
        if self.gridbox.winfo_height()>self.cv.winfo_height():
            self.cv.yview_scroll(-1 if e.delta>0 else 1,'units')
        return 'break'
    def invalidate(self,*_):
        was_ready=self.route is not None
        self.route=self.key=None
        if was_ready and not self.app.listener.session:self.app.listener.paint(-1)
        self.app.listener.schedule_paint()
        self.note.config(text='编辑后请预计算。下一步从本步实际终点出发，返程自动生成。')
    def context(self):
        m=self.app.move
        spec=m.spec();ch=spec['ch']
        v={k:w.get() for k,w in m.vars.items()}
        b=m.bank if m.bank and m.bank.spec==spec else None
        if b:freq=b.first[3][ch]
        else:
            axis=self.app.arr.config_data()['channels'][ch]
            freq=[float(p[0])*1e6 for p in axis['points']]
        if self.whole.get():
            return (ch,spec['period'],spec['rate'],spec['static'],tuple(freq)),b,v
        ids=goals(NS(spec=spec,first=(None,None,None,{ch:freq})),v,m.target_key())
        origin=(ch,spec['period'],spec['rate'],ids,tuple(freq[i] for i in ids))
        return origin,b,v
    def actual(self,text):
        try:
            freq=float(text)*1e6
            n,rate=self.origin[1:3]
            k=round(freq*n/rate)
            if not 0<k<n/2 or not 0<freq<=200e6 or freq>=rate/2 or k*rate/n>200e6:return '无效'
            return f'{k*rate/n/1e6:.14g}'
        except (ValueError,OverflowError):return '无效'
    def positions(self,index):
        pos=[self.actual(str(f/1e6)) for f in self.origin[-1]]
        for step in self.steps[:index]:
            pos=[self.actual(x) if x is not None else p for x,p in zip(step.ends,pos)]
        return pos
    def step(self,us,ends=None):
        return NS(us=str(us),curve=None,target=None,tones=None,ends=[None]*len(self.origin[-1]) if ends is None else list(ends))
    def render(self,index):
        self.index=index
        full=self.whole.get()
        self.manual_bar.pack_forget();self.file_bar.pack_forget()
        (self.file_bar if full else self.manual_bar).pack(before=self.note_row,fill='x',pady=3)
        titles=['通道 · 频点','起点 MHz','目标 MHz','振幅 DAC / 相位 rad（起 → 终）'] if full else ['原子编号','起点 (MHz)','指定终点 (MHz)','实际终点 (MHz)']
        for label,title in zip(self.headers,titles):label.config(text=title)
        if full:self.initial.config(text='');self.file_label.config(text='')
        for w in self.gridbox.winfo_children():w.destroy()
        self.pick.config(values=[f'第 {i+1} 步' for i in range(len(self.steps))])
        self.inputs=[];self.starts=[];self.outputs=[]
        self.dest.set('')
        self.cv.yview_moveto(0)
        if not self.steps:
            self.pick.set('');self.duration.config(textvariable='',state='disabled')
            self.apply_button.config(text='按终点个数固定重排目标')
            self.hint=ttk.Label(self.gridbox,justify='center',anchor='center',padding=16)
            self.hint.grid(row=0,column=0,columnspan=4,sticky='ew')
            return
        self.apply_button.config(text='填入本步终点')
        self.pick.current(index)
        step=self.steps[index]
        self.timevar=tk.StringVar(value=step.us)
        self.duration.config(textvariable=self.timevar,state='normal')
        def timing(*_):
            step.us=self.timevar.get();self.invalidate()
        self.timevar.trace_add('write',timing)
        if full:return self.show_target(step)
        for i,start in enumerate(self.positions(index)):
            self.starts.append(start)
            value=step.ends[i] if step.ends[i] is not None else start
            end=tk.StringVar(value=value);self.inputs.append(end)
            result=tk.StringVar(value=self.actual(value));self.outputs.append(result)
            def changed(*_,i=i,end=end,result=result):
                step.ends[i]=end.get()
                result.set(self.actual(end.get()))
                self.invalidate()
            end.trace_add('write',changed)
            widgets=[ttk.Label(self.gridbox,text=str(i+1),anchor='center'),
                     ttk.Label(self.gridbox,text=start,anchor='center'),
                     ttk.Entry(self.gridbox,textvariable=end,justify='center'),
                     ttk.Label(self.gridbox,textvariable=result,anchor='center')]
            for col,w in enumerate(widgets):
                w.grid(row=i,column=col,sticky='ew',pady=3,padx=5)
                w.bind('<MouseWheel>',self.wheel)
            widgets[2].bind('<FocusIn>',self.reveal)
    def reveal(self,e):
        y=e.widget.winfo_y();h=self.gridbox.winfo_height()
        if h<=self.cv.winfo_height():return
        if y<self.cv.canvasy(0) or y+e.widget.winfo_height()>self.cv.canvasy(self.cv.winfo_height()):
            self.cv.yview_moveto(max(0,(y-self.cv.winfo_height()/2)/h))
    def apply_dest(self):
        m=self.app.move
        if m.edit_blocked():
            self.note.config(text='请等待当前任务结束再设置终点。');return
        try:
            values=[v for v in re.split(r'[,，、;；\s]+',self.dest.get().strip()) if v]
            if not values:raise ValueError('请在“搬运到”输入频率，例如 86.5, 88, 89.5')
            m.sync()
            s=m.spec()
            n,rate=s['period'],s['rate']
            try:
                fs=[float(v)*1e6 for v in values]
                bins=[round(f*n/rate) for f in fs]
            except (ValueError,OverflowError):raise ValueError('请填写有效的 MHz 数值，用逗号或空格分隔')
            if any(not 0<f<=200e6 or not 0<k<n/2 or k*rate/n>200e6 for f,k in zip(fs,bins)):
                raise ValueError('终点频率须为正、不超过 200 MHz 且低于采样率的一半')
            if any(a>=b for a,b in zip(bins,bins[1:])):
                raise ValueError('按低到高填写，实际终点不能重叠或交叉')
            if not self.steps:
                if m.target_key() or int(m.vars['count'].get())!=0:
                    self.context()
                    raise ValueError('重排目标已改变，请重新打开一维定向搬运页')
                start=int(m.vars['start'].get())
                if start<0 or max(1,start)+len(values)-1>s['count']:
                    raise ValueError('终点数量超过可用静态位置，请核对重排列起点和数量')
                m.vars['count'].set(str(len(values)))
                self.refresh()
                if not self.steps:return
            if len(values)!=len(self.inputs):
                raise ValueError(f'已固定 {len(self.inputs)} 个原子，请输入相同数量的终点，或先修改重排列目标。')
            for field,value in zip(self.inputs,values):field.set(value)
            self.dest.set('')
            self.note.config(text=f'已填入第 {self.index+1} 步的 {len(values)} 个终点。请核对起点和实际终点，再预计算。')
        except Exception as exc:self.note.config(text=str(exc))
    def refresh(self):
        try:
            self.app.move.sync()
            origin,b,v=self.context()
            if self.origin!=origin:
                self.invalidate()
                self.origin=origin
                self.steps=self.drafts.setdefault(origin,[self.step(v['us'])])
                self.restore_return(self.return_drafts.get(origin,(False,'1000',CURVES[0],'15')))
                self.render(0)
            if self.route and (self.route.bank is not b or self.key!=self.signature()):self.invalidate()
            self.info.config(text=f'CH{origin[0]}    {len(origin[-1])} 个原子 · 低频到高频')
            if self.whole.get():
                self.info.config(text='保留所有光镊')
                self.initial.config(text='A  '+(self.app.manager.caption(b.first[0].wave_path,self.app.arr.managed_id) if b else '未载入'))
                if self.steps and not self.working and not self.route:
                    self.render(self.index)
            if not b:self.note.config(text='可先编辑，生成波形前请在一维重排列设置页加载匹配库。')
        except Exception as e:
            self.origin=None;self.steps=[]
            self.invalidate();self.render(0);self.info.config(text='');self.note.config(text=str(e))
            m=self.app.move
            if not self.whole.get() and not m.target_key() and m.vars['count'].get().strip()=='0' and m.order:
                self.note.config(text='重排目标数为 0，尚未固定。输入全部终点后，点击右侧按钮同步固定重排列目标数。')
                self.hint.config(text='在上方“搬运到”输入每个原子的终点频率（MHz），从低到高用逗号或空格分隔。\n例如 86.5, 88, 89.5 对应 3 个原子。起点沿用重排列的起点设置，默认居中。\n如需不连续的起点，请先在“一维重排列设置”下排点选。')
            else:self.hint.config(text=str(e))
    def insert(self):
        if not self.steps:return
        st=self.step(self.steps[self.index].us);st.curve=self.steps[self.index].curve
        self.steps.insert(self.index+1,st)
        self.invalidate();self.render(self.index+1)
    def remove(self):
        if len(self.steps)<=1:return
        self.steps.pop(self.index);self.invalidate();self.render(min(self.index,len(self.steps)-1))
    def params(self):
        origin,b,v=self.context()
        if not b or self.app.move.working:raise ValueError('请先预计算或加载一维重排列库')
        if origin!=self.origin or not self.steps:raise ValueError('起点已变化，请重新打开一维定向搬运页')
        lines=[]
        if self.whole.get():
            for j,step in enumerate(self.steps,1):
                if not step.target:raise ValueError(f'请先选择第 {j} 步目标静态阵列')
                us=float(step.us)
                if not 1<=us<=40960:raise ValueError(f'第 {j} 步时间须在 1–40960 µs')
                lines.append((*step.target,us))
            return b,tuple(lines)
        pos=self.positions(0)
        for j,step in enumerate(self.steps,1):
            ends=[x if x is not None else p for x,p in zip(step.ends,pos)]
            pos=[self.actual(x) for x in ends]
            if '无效' in pos:raise ValueError(f'第 {j} 步原子 {pos.index("无效")+1} 的终点无效')
            if any(float(a)>=float(b) for a,b in zip(pos,pos[1:])):raise ValueError(f'第 {j} 步实际终点重叠或交叉，请按低频到高频填写')
            try:us=float(step.us)
            except ValueError:raise ValueError(f'第 {j} 步时间无效')
            if not 1<=us<=40960:raise ValueError(f'第 {j} 步搬运时间应在 1–40960 µs')
            lines.append(str(us)+' | '+', '.join(x.strip() for x in ends))
        return b,v,origin[3],'\n'.join(lines)
    def curves(self):return tuple(st.curve for st in self.steps)
    def signature(self):
        args=self.params()
        if self.whole.get():return 'full',args[0].path,args[1],self.curves(),self.return_spec()
        bank,v,ids,text=args
        return bank.path,ids,v['drive'],text,self.curves(),self.return_spec()
    def current(self):
        if not self.enabled.get():return None
        if self.working or not self.route or self.route.bank is not self.app.move.bank or self.key!=self.signature():
            raise ValueError('已启用一维定向搬运，请先在一维定向搬运页按当前参数预计算')
        return self.route
    def file(self,load):
        try:
            origin,b,v=self.context()
            if not b or origin!=self.origin:raise ValueError('请先加载匹配库')
            if self.whole.get():return self.full_file(b,load)
            ids=origin[3];path=b.path/'directed.json'
            if load:
                obj=json.loads(path.read_text(encoding='utf8'))
                if tuple(obj['start'])!=ids or obj['sha']!=b.sha:raise ValueError('保存的起点或静态波形不符')
                rows=[]
                for line in obj['text'].splitlines():
                    if not line.strip():continue
                    us,fs=line.split('|')
                    ends=re.split('[,，\\s]+',fs.strip())
                    if len(ends)!=len(ids):raise ValueError('原子数量不符')
                    rows.append(self.step(us.strip(),ends))
                if not rows:raise ValueError('没有搬运步骤')
                for st,c in zip(rows,obj.get('curves',[])):st.curve=tuple(c) if c else None
                self.steps[:]=rows
                self.set_return(obj.get('direct'))
                self.invalidate();self.render(0)
            else:
                _,_,_,text=self.params()
                path.write_text(json.dumps(dict(start=ids,sha=b.sha,direct=self.return_spec(),text=text,curves=self.curves()),ensure_ascii=False,indent=2),encoding='utf8')
            self.note.config(text='已载入，请预计算' if load else '已保存到本库')
        except Exception as exc:self.note.config(text=str(exc))
    def build(self):
        if self.app.move.edit_blocked():return
        try:args=self.params();key=self.signature();curves=self.curves();direct=self.return_spec()
        except Exception as e:self.note.config(text=str(e));return
        self.invalidate();self.working=True
        self.note.config(text='正在离线生成去程和保持波形…' if direct=='jump' else '正在离线生成去程、保持和返程波形…')
        q=queue.Queue()
        compile_fn=compile_full if self.whole.get() else compile_route
        def task():
            try:
                from route_cache import Cache,location
                cache=Cache(location(args,curves,direct))
                result=compile_fn(*args,curves=curves,direct=direct,cache=cache,cancel=lambda:self.app.closing)
                q.put(cache.save(result,lambda:self.app.closing))
            except Exception as exc:q.put(exc)
        def poll():
            if q.empty():return self.after(30,poll)
            self.working=False
            r=q.get()
            try:
                if isinstance(r,Exception):raise r
                if self.signature()!=key or r.bank is not self.app.move.bank:raise ValueError('参数已改变，请重新生成')
                self.route=r;self.key=key
                if not self.app.listener.session:self.app.listener.paint(-1)
                extra=('过渡峰值 '+', '.join(f'CH{k} {v} DAC' for k,v in r.peaks.items())+'。') if getattr(r,'whole',False) else ''
                mode=return_label(direct)
                self.note.config(text=f'{mode} · 含重排列共 {edge_count(r)} 次触发，复用 {r.hits} 段。'+extra+('超出原频段，请核对射频链路。' if r.outside else ''))
            except Exception as exc:self.note.config(text=str(exc))
        threading.Thread(target=task,daemon=True).start();poll()

def draw_map(cv,route,selected=-1,choose=None,files=None,drafts=0,direct=False,enabled=True):
    cv.delete('all')
    segs=route.segments if route else []
    from tkinter import font
    files=files or {}
    count=len(segs)+2 if route and getattr(route,'direct',None) else route.maxseg if route else max(4,2+drafts*2+(0 if direct==2 else 1 if direct else drafts))
    fontobj=font.nametofont('TkDefaultFont')
    names={i:(wf.display_name(p) if isinstance(p,Path) else p) for i,p in files.items()}
    w=max(146,(cv.winfo_width()-4)/count,max((fontobj.measure(n)+18 for n in names.values()),default=0))
    cv.config(scrollregion=(0,0,w*count+4,64))
    for i in range(count):
        title='初始静态' if i==0 else '相机重排列' if i==1 else segs[i-2].label if i-2<len(segs) else '定向路径' if not route else '空闲'
        if not route and drafts and i>=2:
            step=(i-2)//2+1
            title=(('去程 ' if i%2==0 else '保持 ')+str(step)) if i<2+2*drafts else '返程直达初态' if direct else '返程 '+str(3*drafts+2-i)
        color={'初始':'#cfe5fa','相机':'#fce0b8','保持':'#bde7d1','去程':'#dcd4fb','返程':'#fad2dd'}.get(title[:2],'#ededed')
        inactive=i>=2 and not enabled
        if inactive:color='#e1e3e5'
        tag='seg'+str(i)
        cv.create_rectangle(2+i*w,3,2+(i+1)*w,60,fill=color,outline='#005197' if selected==i else '#788793',width=3 if selected==i else 1,tags=tag)
        cv.create_text(2+(i+.5)*w,22,text=f'Segment {i}'+(' · 未启用' if inactive else '')+f'\n{title}',fill='#555d65' if inactive else '#000000',justify='center',tags=tag)
        subtitle=names.get(i,'待预计算' if title.startswith(('去程','保持','返程')) else '—')
        cv.create_text(2+(i+.5)*w,48,text=subtitle,fill='#59616a' if inactive else '#254766',tags=(tag,'filename'+str(i)))
        if choose:cv.tag_bind(tag,'<Button-1>',lambda e,k=i:choose(k))
    return w,count
