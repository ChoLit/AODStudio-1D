"""One-dimensional software loading with explicit, separate hardware actions."""
import tkinter as tk
from tkinter import ttk,messagebox,filedialog
import os,json,time
from pathlib import Path
import move_bank as mb, wave_files as wf, headroom as hr
import random,queue,threading,math,ctypes as c
from diagnostics import log
from plot_view import Plot,Series
from plot_scale import axes
from move_plan import CURVES,generate,progress
from sequence_replay import run

class MovePage(ttk.Frame):
    def __init__(self,book,app):
        super().__init__(book,padding=6)
        self.app=app
        self.occupied=set()
        self.targets=None
        self.axis_key=None
        self.plan=self.key=self.bank=None
        self.stats=self.stats_key=None
        self.abort=threading.Event()
        self.active=self.working=self.online=False
        self.detached=False
        self.phase=""
        self.vars={}
        from viewport import Viewport
        self.controls=Viewport(self)
        body=self.controls.body
        def line():
            row=ttk.Frame(body);row.pack(fill='x',pady=2);return row
        def field(row,key,label,value,width=6,choices=None):
            v=self.vars[key]=tk.StringVar(value=value)
            ttk.Label(row,text=label).pack(side='left')
            if choices:widget=ttk.Combobox(row,values=choices,textvariable=v,state='readonly',width=width)
            else:widget=ttk.Entry(row,textvariable=v,width=width)
            widget.pack(side='left',padx=(3,9))
            if key in ('count','start'):
                v.trace_add('write',self.continuous)
            else:v.trace_add('write',self.changed)
        def btn(row,text,cmd):
            b=ttk.Button(row,text=text,command=cmd);b.pack(side='left',padx=3);return b
        self.source=ttk.Label(body);self.source.pack(anchor='w')
        self.rows=[]
        a=line();self.rows.append(a)
        field(a,'ch','移动通道','CH0',5,[f'CH{i}' for i in range(4)])
        from selection_compare import FIRST
        self.calibration=None
        for key,default in [('prob','55'),('count','0'),('start','0'),('algorithm',FIRST)]:
            v=self.vars[key]=tk.StringVar(value=default)
            v.trace_add('write',self.continuous if key in ('count','start') else self.changed)
        self.random_btn=btn(a,'随机装载',self.randomize)
        btn(a,'算法与目标设置 →',lambda:self.app.book.select(self.app.listener))
        self.selection_label=ttk.Label(a)
        self.selection_label.pack(side='left',padx=6)
        ttk.Label(a,text='低频 → 高频，点击上排改装载，下排改目标').pack(side='left')
        self.sites=tk.Canvas(body,height=66,bg='white',highlightthickness=0)
        self.sites.pack(fill='x')
        self.sites.bind('<Configure>',self.draw_sites)
        self.sites.bind('<Button-1>',self.toggle)
        b=line();self.rows.append(b)
        field(b,'curve','轨迹',CURVES[0],10,CURVES)
        field(b,'ramp','梯形单侧加速 %','15',4)
        field(b,'us','移动长度 µs','1000',7)
        field(b,'gate','渐关 µs (0 直关)','0',5)
        field(b,'release','恢复 µs (0 直开)','0',5)
        field(b,'drive','搬运振幅 %','100',5)
        a=line()
        self.rows.append(a)
        field(a,'clear','清空等待 µs','0',7)
        self.formula=ttk.Label(a)
        self.formula.pack(side='left')
        a=line();self.rows.append(a)
        self.pre=btn(a,'① 预计算 / 复用',self.prepare)
        btn(a,'载入成套库…',self.choose_bank)
        btn(a,'单条轨迹',self.view_pair)
        btn(a,'打开目录',self.open_folder)
        self.bank_note=ttk.Label(a);self.bank_note.pack(side='left',padx=4)
        self.cancel_btn=btn(a,'取消计算',self.abort.set)
        self.cancel_btn.state(['disabled'])
        a=line();self.rows.append(a)
        self.live_start=btn(a,'实机在线测试 · 先播段 0',lambda:self.upload(live=True))
        self.rescan=btn(a,'重新统计',lambda:self.prepare(rescan=True))
        self.report=ttk.Label(a)
        self.report.pack(side='left',padx=5)
        a=line()
        self.make=btn(a,'② 查表 / 预览',self.build)
        from motion_trial import dialog
        btn(a,'波形对照…',lambda:dialog(self))
        self.arm=btn(a,'③ 实机上传并播放初始阵列',self.upload)
        self.go=btn(a,'④ 开始搬运',self.trigger)
        self.arm.state(['disabled']);self.go.state(['disabled'])
        ttk.Label(a,text='随机的是占据位置，实机输出真实射频。停止全部 / Esc 关断。').pack(side='left')
        self.note=ttk.Label(body,text='只读取静态阵列编辑表。使用均匀化结果前请先回填。')
        self.note.pack(anchor='w')
        a=ttk.Frame(self);a.pack(side='bottom',before=self.controls,fill='x',pady=2)
        self.vars['auto']=tk.BooleanVar(value=False)
        self.auto=ttk.Checkbutton(a,text='超限自动降幅（可选）',variable=self.vars['auto'])
        self.auto.pack(side='right')
        self.vars['auto'].trace_add('write',self.changed)
        self.mode=ttk.Combobox(a,state='readonly',width=17,values=('搬运轨迹','初始静态','移动波形','最终阵列'))
        self.mode.current(0);self.mode.pack(side='left')
        self.mode.bind('<<ComboboxSelected>>',self.draw)
        self.summary=ttk.Label(a);self.summary.pack(side='left',padx=10)
        self.cv=Plot(self,bg='white',height=140,highlightthickness=0)
        self.cv.pack(side='bottom',before=self.controls,fill='x')
        self.controls.reserve(self.cv,135,440,48)
        self.cv.bind('<Configure>',self.draw)
        self.bind('<Map>',self.changed)
        self.changed()
    def spec(self):
        v={k:x.get() for k,x in self.vars.items()}
        from project_archive import motion_spec
        return motion_spec(self.app.arr.config_data(),v)
    def view_pair(self):
        b=self.bank
        try:
            if not b or b.spec!=self.spec():raise ValueError('请先加载匹配的波形库')
        except ValueError as exc:return self.note.config(text=str(exc))
        top=tk.Toplevel(self);top.title('预计算单条轨迹 · '+b.path.name)
        top.geometry('860x440')
        row=ttk.Frame(top,padding=5);row.pack(fill='x')
        n=b.spec['count'];m=b.spec['steps'][1]
        rate=b.spec['rate'];freq=b.first[3][b.spec['ch']]
        fields=[]
        for text,index in [('起点表行',1),('终点表行',n)]:
            ttk.Label(row,text=text).pack(side='left')
            v=tk.StringVar(value=str(index));fields.append(v)
            ttk.Spinbox(row,from_=1,to=n,width=5,textvariable=v).pack(side='left',padx=6)
        pos=tk.DoubleVar(value=0)
        bar=ttk.Frame(top);bar.pack(fill='x')
        ttk.Label(bar,text='时域窗口位置').pack(side='left')
        scroll=ttk.Scale(bar,from_=0,to=1,variable=pos)
        scroll.pack(side='left',expand=True,fill='x')
        cv=Plot(top,bg='white');cv.pack(fill='both',expand=True)
        label=ttk.Label(row)
        def draw(*_):
            cv.delete('all')
            try:
                i,j=[int(v.get())-1 for v in fields]
                if not 0<=min(i,j)<=max(i,j)<n:raise ValueError
            except ValueError:
                label.config(text=f'请输入 1–{n} 的行号');return
            w,h=cv.winfo_width(),cv.winfo_height()
            if w<260 or h<185:return
            start=(i*n+j)*m
            label.config(text=f'{freq[i]/1e6:.8f} → {freq[j]/1e6:.8f} MHz    {m:,} 点   {m*1e6/rate:g} µs')
            # Plot the requested profile and the stored (not regenerated) DAC samples.
            unit=b.unit
            kind=b.spec['kind'];r=b.spec['ramp']/100
            hold=b.spec.get('clear_samples',0)
            f=lambda k:(freq[i]+(freq[j]-freq[i])*progress(max(0.,(k*m/1000-hold)/(m-hold)),kind,r))/1e6
            margin=max(.01,abs(f(0)-f(1000))*.05)
            y=(min(f(0),f(1000))-margin,max(f(0),f(1000))+margin)
            series=Series('名义 f (MHz) / 时间 (µs)',1001,(m-1)*1e3/rate,f,'MHz')
            box=(75,25,w-25,h//2-30)
            series.draw(cv,box,(*series.bounds,*y));cv.attach(box,series,y)
            length=min(m,1024)
            offset=round(pos.get()*(m-length))
            table=memoryview(b.maps['moves.bin'][2*(start+offset):2*(start+offset+length)]).cast('h')
            series=Series('moves.bin 样本 (DAC) / 时间 (µs)',length,1e6/rate,lambda k:table[k]*unit,'DAC',x0=offset*1e6/rate)
            box=(75,h//2+24,w-25,h-30)
            bound=1.1*max(a for _,a,_ in b.first[0].tone_rows[b.spec['ch']])+1
            end=min(m-1,1023)
            series.draw(cv,box,(0,end,-bound,bound));cv.attach(box,series,(-bound,bound))

        ttk.Button(row,text='查看',command=draw).pack(side='left')
        label.pack(side='left',padx=5)
        scroll.config(command=draw)
        cv.bind('<Configure>',draw)
        top.bind('<Return>',draw)
        cv.bind('<Destroy>',lambda _:cv.plots.clear())
        top.canvas=cv
        return top
    def open_folder(self):
        try:
            folder=mb.path_for(self.app.arr.config_data(),self.spec())
            if not folder.is_dir():folder=folder.parent
        except ValueError:folder=wf.ROOT
        wf.ROOT.mkdir(exist_ok=True)
        os.startfile(folder if folder.is_dir() else wf.ROOT)
    def edit_blocked(self):
        # Only hosted sessions have their own immutable inputs and assembly pool.
        return (self.app.closing or self.working or self.app.directed.working
                or ((self.app.busy or self.active) and not self.detached))
    def choose_bank(self,name=None,*,managed=None,editor=None):
        if self.edit_blocked():return self.app.tell('请等待当前计算或独占任务结束',True)
        name=name or filedialog.askopenfilename(parent=self,initialdir=wf.ROOT,filetypes=[('移动波形库','bank.json')])
        if not name:return
        try:
            if isinstance(name,tuple):
                source,path=name
            elif Path(name).name=='bank.json':
                path=Path(name).resolve()
                source=path.parent.parent/'static.json'
            else:
                source,path=name,None
            cfg,source=wf.static_source(source)
            if editor is not None:
                if wf.key(editor)!=wf.key(cfg):raise ValueError('所选阵列与波形库不一致')
                cfg=editor
            if path is None:
                active=[i for i,a in enumerate(cfg['channels']) if a['enabled'] and len(a['points'])>1]
                if not active:raise ValueError('初始阵列须有多频通道')
                v={k:x.get() for k,x in self.vars.items()}
                ch=int(v['ch'][-1])
                if ch not in active:ch=active[0]
                from project_archive import motion_spec
                s=motion_spec(cfg,dict(v,ch=f'CH{ch}'))
                candidates=[]
                for file in source.parent.glob('*/bank.json'):
                    spec=json.loads(file.read_text(encoding='utf8'))['spec']
                    if mb.compact(spec):candidates.append(file)
                path=mb.path_for(cfg,s)/'bank.json'
                if not managed and not path.exists() and len(candidates)==1:path=candidates[0]
                if not managed and not path.exists() and len(candidates)>1:raise ValueError('有多套移动库，请在初始阵列列表选择对应行')
                if not path.exists():
                    size=sum(mb.sizes(s).values())/2**20
                    if not messagebox.askokcancel('建立初始阵列库',f'{managed or source.name} 尚无匹配库。使用当前重排列设置，CH{ch}，预计 {size:.1f} MiB。生成后载入，不启动板卡。',parent=self):return
                    self.prepare((cfg,s),source=source,create=True)
                    return
            path=Path(path).resolve()
            s=json.loads(path.read_text(encoding='utf8'))['spec']
            if mb.path_for(cfg,s).resolve()!=path.parent:raise ValueError('请选择 wave_sets 内原始配套目录')
            g,m,r=[v*1e6/s['rate'] for v in s['steps']]
            from project_archive import motion_spec
            hold=s.get('clear_samples',0)*1e6/s['rate']
            m-=hold
            if motion_spec(cfg,dict(ch=f"CH{s['ch']}",us=m,gate=g,release=r,curve=CURVES[s['kind']],ramp=s['ramp'],clear=hold))!=s:raise ValueError('旧库未改动，请预计算轻量轨迹库')
            if not messagebox.askokcancel('载入波形库',f"{managed or source.name} 将替换静态表及移动参数，CH{s['ch']}，{s['count']} 点，移动 {m:g} µs，等待 {hold:g} µs。不会启动板卡。",parent=self):return
            self.prepare((cfg,s),source=source)
        except Exception as exc:self.note.config(text=str(exc))
    def target_key(self):
        return None if self.targets is None else tuple(sorted(self.targets))
    def stat_key(self):
        return self.spec(),tuple(self.vars[k].get() for k in ('prob','count','start','drive','algorithm')),self.target_key()
    def update_reserve(self):
        self.rescan.state(['disabled'])
        if self.working or (self.active and not self.detached):return
        try:
            s=self.spec()
            if not self.bank or s!=self.bank.spec:raise ValueError
            self.rescan.state(['!disabled'])
            if not self.stats or self.stats_key!=self.stat_key():
                self.report.config(text='统计参数已变化，请重新统计')
                return
            v=self.stats;ch=s['ch']
            status=f"有效 {v['valid']}/{hr.TRIALS}，超限 {v['over']}，最大 {v['peak']:.0f} DAC"
            static=self.bank.meta['axes'][ch]['peak_codes']
            if v['peak']*hr.MARGIN>hr.FULL:
                status+=f'   建议初始实际峰值 ≤ {math.floor(static*hr.FULL/(hr.MARGIN*v["peak"]))} DAC'
            self.report.config(text=status)
        except (ValueError,KeyError,OverflowError):
            self.report.config(text='沿用静态阵列设置，加载库后统计峰值')
    def prepare(self,load=None,rescan=False,*,source=None,create=False):
        if self.edit_blocked():return
        try:
            cfg,s=load or (self.app.arr.config_data(),self.spec())
            if not load and self.app.arr.packet:
                import project_store as store
                page=self.app.arr
                store.ensure(cfg,page.upload_file(),page.meta)
                source=page.packet[0].wave_path
            if not (wf.folder(cfg)/'static.json').is_file():raise ValueError('请先生成静态数据或载入阵列')
            size=sum(mb.sizes(s).values())
            if not load and size>2**30 and not mb.path_for(cfg,s).exists():
                if not messagebox.askokcancel('波形库大小',f'本套将新增 {size/2**30:.2f} GiB，继续预计算？',parent=self):return
        except Exception as exc:
            self.note.config(text=str(exc));return
        self.plan=self.key=None
        self.stats=self.stats_key=None
        opts={k:self.vars[k].get() for k in ('prob','count','start','drive','algorithm')}
        opts['calibration']=self.calibration
        opts['targets']=None if load else self.target_key()
        cached=self.bank if rescan and self.bank and self.bank.spec==s else None
        self.report.config(text='准备统计未降幅的移动段及恢复初态…')
        self.cv.delete('all');self.summary.config(text='')
        self.working=True
        self.lock(True)
        self.abort.clear()
        q=queue.Queue()
        def task():
            try:
                bank=cached or mb.open_bank(cfg,s,create or not load,q.put,self.abort.is_set,source=source)
                try:stats=hr.estimate(bank,cfg,opts,q.put,self.abort.is_set)
                except ValueError as exc:
                    if self.abort.is_set():raise
                    stats=str(exc)
                q.put((bank,stats))
            except Exception as exc:
                log.exception('BANK prepare');q.put(exc)
        def poll():
            while not q.empty():
                item=q.get()
                if isinstance(item,str):
                    self.note.config(text=item);continue
                try:
                    if isinstance(item,Exception):raise item
                    item,stats=item
                    if load:
                        if self.app.closing or (self.app.busy and not self.detached):raise ValueError('任务状态已改变，未替换编辑表')
                        self.app.arr.use_saved(cfg,(item.first,item.meta,item.sha))
                        g,m,r=[x*1e6/s['rate'] for x in s['steps']]
                        hold=s.get('clear_samples',0)*1e6/s['rate']
                        for k,v in dict(ch='CH'+str(s['ch']),us=m-hold,clear=hold,gate=g,release=r,curve=CURVES[s['kind']],ramp=s['ramp']).items():
                            self.vars[k].set(str(v))
                        self.occupied.clear();self.targets=None
                    if s!=self.spec():raise ValueError('编辑表已变化，请重新匹配波形库')
                    self.bank=item
                    self.app.listener.schedule_paint()
                    if self.app.book.select()==str(self.app.directed):self.after_idle(self.app.directed.refresh)
                    msg='已校验并加载 '+item.path.name+'。请随机装载或点选后查表。'
                    if isinstance(stats,str):msg+='  '+stats
                    else:
                        self.stats=stats
                        self.stats_key=(s,tuple(opts[k] for k in ('prob','count','start','drive','algorithm')),opts['targets'])
                    log.info('BANK ready %s',item.path)
                except Exception as exc:
                    self.bank=None;msg=str(exc)
                self.working=False
                callback=getattr(self,'after_bank',None)
                self.after_bank=None
                if callback and self.bank:
                    def done():
                        try:callback()
                        except Exception as exc:messagebox.showerror('恢复方案失败',str(exc),parent=self.app.root)
                    self.after_idle(done)
                elif callback and not self.bank:messagebox.showerror('方案载入失败',msg,parent=self.app.root)
                self.lock(False)
                self.changed()
                self.note.config(text=msg)
                if load and self.app.book.select()==str(self.app.directed):
                    self.app.directed.note.config(text=('已载入初始波形 '+item.first[0].wave_path.name+'，请选择本步目标。') if self.bank else msg)
                return
            self.after(40,poll)
        threading.Thread(target=task,daemon=False).start();poll()
    def snapshot(self):
        return self.app.arr.config_data(),tuple(sorted(self.occupied)),tuple(v.get() for v in self.vars.values()),self.target_key(),self.calibration
    def sync(self):
        cfg=self.app.arr.config_data()
        ch=int(self.vars['ch'].get()[-1])
        axis=cfg['channels'][ch]
        key=ch,[row[0] for row in axis['points']]
        if key!=self.axis_key:
            self.occupied.clear()
            self.targets=None
            self.axis_key=key
        try:self.order=sorted(range(len(key[1])),key=lambda k:float(key[1][k]))
        except ValueError:self.order=[]
        self.source.config(text=("仅编辑下次任务 · " if self.detached else "")+f"静态编辑表   CH{ch}  {len(self.order)} 点   ±{axis['span']} mV   G={str(axis['gain'])[:10]}%    最大 DAC {axis.get('max_dac',32767)}    初始 / 最终周期 {cfg['length']}    {self.app.rate_hz()/1e6:g} MS/s    仅使用已回填的参数")
        self.draw_sites()
    def loading(self):
        return self.active and not self.detached and self.online and self.phase=='在线装载' and not self.app.cancel.is_set()
    def changed(self,*_):
        if self.active and not self.detached and not self.loading():return
        self.sync()
        self.selection_label.config(text=self.vars['algorithm'].get()+' · 装载 '+self.vars['prob'].get()+'%')
        self.formula.config(text=mb.formula(CURVES.index(self.vars['curve'].get()),self.vars['ramp'].get())+'  ＋最短相位差五次平滑补偿')
        try:
            spec=self.spec()
            matched=bool(self.bank and self.bank.spec==spec)
            size=sum(mb.sizes(spec).values())/1048576
            state='已加载' if matched else '已保存 · 点击复用' if mb.path_for(self.app.arr.config_data(),spec).is_dir() else '待预计算'
            self.bank_note.config(text=f"{state}   {spec['count']**2} 条   {spec['steps'][1]:,} 点/条   {size:.1f} MiB")
            self.live_start.state(['!disabled' if matched and not self.working and not self.active else 'disabled'])
            self.make.state(['!disabled' if matched and not self.working else 'disabled'])
        except (ValueError,OverflowError,KeyError):
            self.live_start.state(['disabled'])
            self.bank_note.config(text='请核对静态阵列和轨迹参数')
            self.make.state(['disabled'])
        self.update_reserve()
        if self.snapshot()!=self.key:
            if self.plan:self.app.listener.schedule_paint()
            self.plan=None
            self.arm.state(['disabled'])
            self.summary.config(text='')
            self.cv.delete('all')
            self.note.config(text='段 0 循环中，点 ② 重新查表后在线写入。' if self.loading() else '请按当前静态阵列和装载位置生成波形。均匀化结果须先回填。')
    def randomize(self):
        if self.working or (self.active and not self.detached and not self.loading()):return
        self.sync()
        try:
            p=float(self.vars['prob'].get())/100
            if not 0<=p<=1:raise ValueError
        except ValueError:return self.note.config(text='装载率请输入 0–100%')
        self.occupied={i for i in self.order if random.random()<p}
        self.changed()
    def continuous(self,*_):
        self.targets=None
        self.changed()
    def clear_targets(self):
        if self.working or (self.active and not self.detached):return
        self.targets=set()
        self.changed()
    def goal(self):
        if self.targets is not None:return self.targets
        try:
            n=int(self.vars['count'].get()) or len(self.occupied)
            start=int(self.vars['start'].get())
        except ValueError:return set()
        left=start-1 if start else (len(self.order)-n)//2
        if n<=0 or left<0 or left+n>len(self.order):return set()
        return set(self.order[left:left+n])
    def toggle(self,e):
        if self.working or (self.active and not self.detached and not self.loading()) or not self.order:return
        k=int((e.x-8)//self.pitch)
        if not 0<=k<len(self.order):return
        if e.y<=24:selection=self.occupied
        elif e.y>=42:
            self.targets=self.goal()
            selection=self.targets
        else:return
        selection.symmetric_difference_update([self.order[k]])
        self.changed()
    def draw_sites(self,*_):
        cv=self.sites;cv.delete('all')
        self.pitch=max(1,(cv.winfo_width()-130)/max(1,len(self.order)))
        d=min(9,self.pitch*.39)
        goal=self.goal()
        for j,i in enumerate(self.order):
            x=8+(j+.5)*self.pitch
            for y,points,color in [(13,self.occupied,'#0078d4'),(53,goal,'#008346')]:
                cv.create_oval(x-d,y-d,x+d,y+d,outline=color,fill=color if i in points else 'white')
            if j%max(1,math.ceil(23/self.pitch))==0:cv.create_text(x,33,text=j+1)
        label='点选' if self.targets is not None else '连续'
        cv.create_text(cv.winfo_width()-58,13,text=f'装载 {len(self.occupied)}/{len(self.order)}')
        cv.create_text(cv.winfo_width()-58,53,text=f'{label}目标 {len(goal)}',fill='#008346' if len(goal)<=len(self.occupied) else '#b00000')
    def lock(self,on):
        if self.loading() and not on:
            self.random_btn.state(['!disabled'])
            self.make.state(['!disabled'])
            self.arm.state(['!disabled' if self.plan else 'disabled'])
            return
        on=on or (self.active and not self.detached) or self.working
        listener=getattr(self.app,'listener',None)
        if listener:
            for widget in listener.selection_controls:widget.state(['disabled' if on or (listener.session and not self.detached) else '!disabled'])
        for row in self.rows:
            for w in row.winfo_children():w.state(['disabled' if on else '!disabled'])
        self.auto.state(['disabled' if on else '!disabled'])
        self.make.state(['disabled' if on else '!disabled'])
        self.cancel_btn.state(['!disabled' if self.working else 'disabled'])
        self.arm.state(['disabled' if self.active or on or not self.plan else '!disabled'])
        if self.active:
            self.live_start.state(['disabled'])
            if self.detached and not on:self.changed()
        if not on:self.update_reserve()
    def build(self):
        if self.working or (self.active and not self.detached and not self.loading()):return
        session=self.fire if self.active and not self.detached else None
        self.sync()
        self.plan=None
        self.cv.delete('all');self.summary.config(text='')
        key=self.snapshot()
        v={k:x.get() for k,x in self.vars.items()}
        if key[3] is not None:v.update(count=0,start=0,targets=key[3])
        bank=self.bank
        self.working=True
        self.lock(True)
        self.cancel_btn.state(['disabled'])
        self.note.config(text='正在查表叠加…')
        q=queue.Queue()
        def task():
            try:
                log.info('MOVE input loaded=%s options=%s static=%s',key[1],v,key[0])
                begin=time.perf_counter()
                result=generate(key[0],int(v['ch'][-1]),key[1],int(v['count']),int(v['start']),
                    float(v['us'])+float(v['clear']),float(v['gate']),float(v['release']),CURVES.index(v['curve']),float(v['ramp']),float(v['drive']),v['auto'],bank=bank,targets=key[3],algorithm=v['algorithm'],calibration=key[4])
                result.ms=(time.perf_counter()-begin)*1000
                log.info('LOOKUP %s AVX2=%s ms=%.3f',result.library,result.simd,result.ms)
                result.file='内存重排段'
                q.put(result)
            except Exception as exc:
                log.exception('MOVE generation');q.put(exc)
        def poll():
            if q.empty():return self.after(30,poll)
            item=q.get()
            self.working=False
            if session is not None and (session is not self.fire or not self.loading()):
                self.lock(False)
                if not self.active:self.changed()
                return
            if isinstance(item,Exception):self.note.config(text=str(item))
            elif key!=self.snapshot():self.changed()
            else:
                self.key,self.plan=key,item
                self.app.listener.schedule_paint()
                g,m,r=[n*1e6/item.rate for n in item.steps]
                self.note.config(text=f'装载 {len(key[1])}，保留 {len(item.moves)}，起始关闭 {len(item.drop)}   |   关 / 等 / 移 / 恢复 {g:g}/{item.clear*1e6/item.rate:g}/{m-item.clear*1e6/item.rate:g}/{r:g} µs  补齐 {item.padding*1e6/item.rate:g} µs  共 {item.frames:,} 点/路   查表组合 {item.ms:.2f} ms')
                limited=item.drive<item.requested-1e-9 or item.end_scale<1
                self.summary.config(text=f'CH{item.ch} {item.stage}峰值 {item.raw:.0f} → 全段 {item.peak:.0f} DAC   搬运振幅 {item.requested:g}% → {item.drive:.2f}%   最终比例 {item.end_scale:.2%}',foreground='#a34600' if limited else '#145928')
                log.info('MOVE peak stage=%s t_us=%.4f raw=%.3f actual=%.3f drive_pct=%.5f final_factor=%.7f',item.stage,item.peak_us,item.raw,item.peak,item.drive,item.end_scale)
                log.info('MOVE ch=%d loaded=%s moves=%s drop=%s options=%s frames=%s',item.ch,key[1],item.moves,item.drop,v,item.steps)
                self.draw()
            self.lock(False)
            if not self.plan:self.make.state(['!disabled' if self.bank else 'disabled'])
        threading.Thread(target=task,daemon=True).start();poll()
    def draw(self,*_):
        cv=self.cv;cv.delete('all')
        w,h=cv.winfo_width(),cv.winfo_height()
        p=self.plan
        if not p or not hasattr(p,"steps") or w<400 or h<96:return
        mode=self.mode.current()
        g,m,r=p.steps
        if mode==0 and hasattr(p,'trial'):
            from motion_trial import plot
            return plot(cv,p)
        if mode==0:
            freq=[x/1e6 for x in p.first[3][p.ch]]
            us=1e6/p.rate
            margin=(max(freq)-min(freq))*.06
            X,Y=axes(cv,(68,26,w-30,h-28),(0,(g+m+r)*us),(min(freq)-margin,max(freq)+margin),'名义轨迹 MHz / 时间 µs   蓝：保留   橙：起始关闭')
            for t in (g,g+m):cv.create_line(X(t*us),26,X(t*us),h-28,dash=(2,3),fill='#888888')
            for i in p.drop:cv.create_line(X(0),Y(freq[i]),X(g*us),Y(freq[i]),fill='#d37508',width=2)
            wait=getattr(p,'clear',0)
            for i,j in p.moves.items():
                pts=[X(0),Y(freq[i])]
                for k in range(101):
                    q=progress(k/100,p.kind,p.ramp)
                    pts.extend((X((g+wait+(m-wait)*k/100)*us),Y(freq[i]+(freq[j]-freq[i])*q)))
                cv.create_line(*pts,X((g+m+r)*us),Y(freq[j]),fill='#0067ac',width=2)
            return
        buf=p.segments[mode-1]
        width=len(buf.order);k=buf.order.index(p.ch)
        n=len(buf)//width
        center=g+(m+getattr(p,'clear',0))//2 if mode==2 else 0
        start=max(0,center-256)
        time=Series('时间 µs / DAC',min(512,n-start),1e6/p.rate,lambda i:buf[(start+i)*width+k],'DAC',x0=start*1e6/p.rate)
        box=(60,27,w//2-16,h-28)
        time.draw(cv,box,(*time.bounds,-32767,32767));cv.attach(box,time,(-32767,32767))
        from array_wave import lib
        length=524288
        pos=max(0,min(n-length,center-length//2))
        ptr=c.addressof(buf)+2*pos*width
        frames=n-pos
        if mode==2 and frames<length:
            padded=(c.c_int16*(width*length))()
            c.memmove(c.addressof(padded)+2*width*((length-frames)//2),ptr,2*frames*width)
            ptr=c.addressof(padded);frames=length
        spec=(c.c_double*(length//2))()
        if lib.spectrum(ptr,k,spec,width,frames):return
        freq=p.first[3][p.ch];step=p.rate/length
        bounds=max(0,(min(freq)-3e6)/step),min(len(spec)-1,(max(freq)+3e6)/step)
        plot=Series('局部 FFT  MHz / dBFS' if mode==2 else 'FFT  MHz / dBFS',len(spec),step/1e6,
            lambda i:20*math.log10(max(1e-5,spec[i]/32767)),'dBFS',limits=bounds,spectrum=True,color='#006653')
        box=(w//2+52,27,w-24,h-28)
        plot.draw(cv,box,(*bounds,-100,0));cv.attach(box,plot,(-100,0))
    def submit_live(self):
        p=self.plan
        if not self.loading() or self.working or not p or self.key!=self.snapshot():return
        if not messagebox.askokcancel('在线写入 Segment 1、2',self.voltages(p)+
                '\n保持段 0 循环，仅写入搬运段。写入失败将尝试关断输出。\n写完仍需手动点击“开始搬运”。',
                default='cancel',parent=self):return
        if not self.loading() or p is not self.plan or self.key!=self.snapshot():return
        self.phase='在线写入'
        self.lock(True)
        self.app.show_replay_mode()
        self.note.config(text='段 0 循环中，正在写入段 1 并检查状态…')
        self.updates.put_nowait(p)
    def voltages(self,p):
        scale=p.first[2][p.ch]/32767
        return (f'CH{p.ch} 初始 / 搬运 / 最终峰值约 {p.static_peak*scale:.1f} / {p.peak*scale:.1f} / {p.end_peak*scale:.1f} mVp'
                f'\n搬运振幅 {p.requested:g}% → {p.drive:.2f}%，末态比例 {p.end_scale:.2%}。')
    def upload(self,live=False,external=None,host=None):
        page=host if host is not None else self
        a=self.app
        if self.working:return
        if self.active:
            if not live and not self.detached:self.submit_live()
            return
        self.changed()
        if not live and not self.plan:return
        if a.busy or a.player.running or a.inspect_tab.busy or a.inspect_tab.floating or a.uniform.cameras.scanning:
            return a.tell('请先停止播放、停止相机任务并收回光强浮窗',True)
        scan=getattr(external,'scan',False)
        p=external.bank if external else self.bank if live else self.plan
        key=self.snapshot()
        if live and not scan and (not p or self.make.instate(['disabled'])):return
        ranges='  '.join(f'CH{i} ±{span} mV' for i,span in enumerate(p.first[2]) if p.first[1]>>i&1)
        index=a.board_index()
        if live:
            detail='仅上传初始段 0 并立即循环输出。随后可模拟装载、查表、在线写入段 1。\n首次验证请接示波器和适当衰减，勿装载原子。运行中写入可能中断输出，异常时尝试关断。'
        elif hasattr(p,'trial'):
            from motion_trial import report
            detail=report(p)+'\n'+self.voltages(p)+'\n点击开始后执行一次。'+('恢复全部初始光镊。' if p.restore else '仅保持目标光镊，其他频点不恢复，直到停止。')
        else:detail=self.voltages(p)+'\n上传两段后立即循环播放初始阵列。点击开始搬运后恢复全部初始光镊。'
        if external:
            detail=('立即循环输出静态段 0。仅选中光镊参与搬运，未选光镊按渐关设置关闭。先稳定占据数据，X0 高电平更新。写好后给 EXT0 上升沿。'
                    '\n自动搬运一次后恢复全部初始光镊。请先断开功放并用示波器验证，异常将尝试关断。')
        if host is not None:
            source='点击「提交装载」，不读取 X0。' if external.local else external.source+('，X0 高电平读取一次，回低后可再读。' if external.c_trigger else '，X0 先低后高读取 PyBSI。')
            action='就绪后给 EXT0 上升沿，每个等待步骤只给一次。禁止在上传期间触发。' if external.hardware else '就绪后点击「触发搬运」，不使用 EXT0。'
            finish='每轮返回初态后继续监听。' if external.repeat else '单次完成后保持初态至手动停止。'
            detail=(external.mode_label+'，立即输出静态阵列。'+source+action+'\n仅选中光镊参与搬运，未选光镊按渐关设置关闭。'+finish+'首次测试请断开功放并接示波器。')
            if external.route:
                from directed import edge_count
                route=external.route
                freqs=[f/1e6 for node in route.nodes for f,a,phase in node]
                detail+=f'\n一维定向搬运已启用，每轮共 {edge_count(route)} 次触发。目标频段 {min(freqs):.9g}–{max(freqs):.9g} MHz。'
                if getattr(route,'whole',False):
                    detail+='\n完整阵列，保留空阱。过渡峰值 '+', '.join(f'CH{k} {v} DAC ({v*ranges_mv/32767:.1f} mV)' for k,v in route.peaks.items() for ranges_mv in [p.first[2][k]])
                    detail+='\n按两端实际振幅过渡，不应用重排列搬运增益。请核对峰值与功放限值。'
                else:detail+='\n仅搬运指定原子，未选频点在首步关闭。'
                detail+='\n各构型保持至下一次触发。'
                if route.direct=='jump':detail+='末沿直接切回初态，无返程扫频，输出可能跳变。'
                elif getattr(route,'direct',None):
                    t,k,r=route.direct
                    detail+=f'独立扫频直返，{t:g} µs，{CURVES[k]}。'
                else:detail+='按原路逐步返回。'
                if route.outside:detail+='\n注意，频率超出原静态范围，请先确认射频链路允许。'
        if getattr(external,'c_trigger',False):
            detail+=f'\n{self.vars["algorithm"].get()}，目标 {external.targets if external.targets is not None else (external.count or "全部")}。重复或不足帧跳过。X1 将驱动低电平，确认没有外部驱动冲突。'
        if getattr(external,'c_trigger',False):
            detail+=f'\n原生 C++ · EXT0 上升沿，SDK 默认值。禁止在上传期间触发。'
        if external:
            import preflight
            report=(f'初态 SHA256 {p.sha}\n确认后持续输出并开放本机脚本接口，允许脚本提交外触发搬运计划。取消测量、扫完、关闭小窗均不关断。\n搬运振幅 {external.drive:g}% ，超限自动降幅 {external.opts["auto"]}。仅按扫描表执行，不使用点选目标。' if scan else preflight.report(external))
            if host is not None:host.record('[启动前检查] '+report)
            detail+='\n'+report
        if not messagebox.askokcancel('确认启动真实 AWG',f'{a.device.get()}   {ranges}（50 Ω）\n{detail}\n实机输出真实射频，Esc 关断全部输出。',default='cancel',parent=self):return
        if a.busy or a.player.running or a.book.select()!=str(page) or key!=self.snapshot() or a.board_index()!=index:return
        if self.working or a.directed.working:return
        if external and not scan:
            if external.editor_bank is not self.bank or external.editor_route is not a.directed.current():return
        elif p is not (external.bank if scan else self.bank if live else self.plan):return
        if scan and (a.arr.upload_file() is not p.first or a.directed.current()):return
        if a.closing or a.inspect_tab.busy or a.inspect_tab.floating or a.uniform.cameras.scanning:return
        self.detached=host is not None
        if host is not None:host.lock(external)
        self.online=live
        updates=self.updates=queue.Queue(maxsize=1) if live and not external else None
        if live and not self.detached:
            self.plan=self.key=None
            self.cv.delete('all');self.summary.config(text='')
            self.arm.config(text='③ 在线写入段 1')
        self.active=a.busy=True
        a.waves.verify=None
        self.lock(not self.detached)
        if self.detached:self.arm.config(text='运行中 · 仅预览')
        a.cancel.clear()
        self.fire=threading.Event()
        self.phase='准备中'
        self.note.config(text='正在上传初始段 0…' if live else '正在上传单次波形…')
        a.arr.playing_editor=None
        a.arr.epoch=getattr(a.arr,'epoch',0)+1
        editable={str(page),str(a.manager)}
        if self.detached:editable.update((str(self),str(a.directed),str(a.arr)))
        self.tabs=[t for t in a.book.tabs() if t not in editable and a.book.tab(t,'state')=='normal']
        for tab in self.tabs:a.book.tab(tab,state='disabled')
        for ctrl in (a.devicebox,a.play,a.prepare,a.release,a.probe):ctrl.config(state='disabled')
        a.show_replay_mode()
        q=queue.Queue()
        def report(event):
            if isinstance(event,tuple) and event[0]=='terminal' and host is None:return
            if scan:external.event(event)
            if host is not None and event=='external_ready':
                plan=external.plan
                bits=''.join('1' if i in external.occupied else '0' for i in range(external.n))
                event=(event,bits,plan.ready_ms,len(plan.moves),len(plan.drop))
            q.put(event)
        def work():
            try:run(a.player,index,p,self.fire,a.cancel,report,updates=updates,external=external)
            except Exception as exc:
                log.exception('SEQUENCE failed');q.put(exc)
            else:q.put('done')
            finally:
                if scan:external.close()
        def poll():
            if q.empty():return self.after(20,poll)
            item=q.get()
            if host is not None and not isinstance(item,Exception) and item!='done':
                host.event(item)
                return self.after(0,poll)
            if isinstance(item,tuple) and item[0]=='rejected':
                log.warning('X0 rejected %s',item[1]);self.note.config(text=item[1]+'，等待 X0 再次低→高')
                return self.after(10,poll)
            if item=='external_ready':
                self.plan=external.plan;self.occupied=set(external.occupied);self.draw_sites()
                if getattr(external,'original_address',None):self.cv.delete('all')
                else:self.draw()
                self.summary.config(text=f'读到 X0 至就绪 {self.plan.ready_ms:.3f} ms，保留 {len(self.plan.moves)}，释放 {len(self.plan.drop)}')
            states={
                'x0':('等待 X0','初态循环中，等待 X0 高电平。请保持 PyBSI 数据稳定。'),
                'external_ready':('外触发就绪','已就绪，请给 EXT0 上升沿。'),
                'loading':('在线装载','已回读段 0 循环。随机装载或点选上下排 → ② 查表 → ③ 在线写入。'),
                'initial':('初始静态','初始阵列正在循环，点击“开始搬运”切换。'),
                'armed':('在线就绪','段 1 DMA 完成，仍在 Step 0。请检查示波器后点击“开始搬运”。'),
                'moving':('搬运中','已请求在段边界切换…'),
                'final':('已回初态','Step 2 复用段 0，保持输出。停止后可重新装载。')}
            if isinstance(item,str) and item in states:
                self.phase,msg=states[item]
                if not live and item=='final' and not p.restore:
                    self.phase,msg='保持目标','Step 2 正在循环目标阵列，未恢复 S0。停止后可重新装载。'
                if live and item=='armed':
                    msg=f'在线更新含校验 {self.plan.update_ms:.2f} ms。'+msg
                if live and not external and item=='final':
                    seen='已采到 Step 1' if self.plan.saw_step1 else '轮询未采到 Step 1'
                    msg=f'写跳转到回读 Step 2 耗时 {self.plan.confirm_ms:.2f} ms（含轮询），{seen}。保持初态。'
                a.current_source='一维重排列 '+self.phase
                a.board.config(text=f'spcm{index}  SN {a.player.serial}   Sequence  {self.phase}')
                a.show_replay_mode()
                if item=='loading':self.lock(False)
                if item in ('initial','armed') and not a.cancel.is_set():self.go.state(['!disabled'])
                self.note.config(text=msg)
                return self.after(10,poll)
            if live:
                self.updates=None
                if not self.detached and (external or self.working):self.plan=self.key=None
            self.active=a.busy=self.online=self.detached=False
            self.arm.config(text='③ 实机上传并播放初始阵列')
            self.go.state(['disabled']);self.lock(False)
            for tab in self.tabs:a.book.tab(tab,state='normal')
            for ctrl in (a.prepare,a.release,a.probe):ctrl.config(state='normal')
            failed=isinstance(item,Exception)
            msg=str(item) if failed else '已停止一维重排列'
            if failed and live:
                msg='在线测试中止，请核查实际输出。'+msg
            if host is not None:host.lock(None);host.record(msg)
            a.board_status();a.tab_switch()
            self.note.config(text=msg);a.tell(msg,failed)
            if a.closing:a.stop()
        threading.Thread(target=work,daemon=False).start();poll()
    def trigger(self):
        if not self.active or self.detached or self.phase not in ('初始静态','在线就绪') or self.app.cancel.is_set():return
        if self.key!=self.snapshot():return self.app.tell('静态设置已变化，请先停止并重新生成',True)
        self.go.state(['disabled'])
        log.info('SEQUENCE manual move request')
        self.fire.set()
