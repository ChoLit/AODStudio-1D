from directed import return_label,edge_count
"""Continuous shot control. All Tk access stays on the UI thread."""
import tkinter as tk
from tkinter import ttk
import time
from pathlib import Path
import wave_files as wf
import atom_input as ai
import native_lib
from diagnostics import log
from directed_page import draw_map

class ListenPage(ttk.Frame):
    def __init__(self,book,app):
        super().__init__(book,padding=10)
        self.app=app
        self.session=None
        saved=native_lib.load_program().get('pybsi',{})
        if not isinstance(saved,dict):saved={}
        from viewport import Viewport
        self.options_view=Viewport(self)
        def row():
            box=ttk.Frame(self.options_view.body);box.pack(fill='x',pady=4);return box
        def button(box,label,cmd):
            b=ttk.Button(box,text=label,command=cmd);b.pack(side='left',padx=4);return b
        def field(box,label,key,default,width):
            ttk.Label(box,text=label).pack(side='left')
            var=tk.StringVar(value=saved.get(key,default))
            w=ttk.Entry(box,textvariable=var,width=width);w.pack(side='left',padx=6)
            self.controls.append(w)
            return var
        self.controls=[]
        from collections import deque
        import shot_audit
        self.audit=deque(maxlen=5000)
        box=row()
        button(box,'启动前检查',self.inspect_task)
        self.controls.append(button(box,'实机选点对比…',lambda:shot_audit.show(self)))
        self.readiness={}
        for label in ('静态','移动库','目标','定向','C / 接口'):
            tag=ttk.Label(box,text=label+' · 待核对',padding=(6,2))
            tag.pack(side='left',padx=2)
            self.readiness[label]=tag
        self.info=ttk.Label(row());self.info.pack(side='left')
        box=row()
        self.name=field(box,'共享内存名称','name',ai.NAME,31)
        self.offset=field(box,'字节偏移','offset',0,9)
        for field_var in (self.name,self.offset):
            field_var.trace_add('write',self.schedule_check)
        import atom_scan
        button(box,'初态保温 / 脚本接口…',lambda:atom_scan.open_dialog(self))
        import trigger_timing
        button(box,'实验触发时序…',lambda:trigger_timing.open_dialog(self))
        self.controls.extend([button(box,'保存接口',self.save),button(box,'只读快照',self.peek)])
        box=row()
        def mode(label,values):
            ttk.Label(box,text=label).pack(side='left')
            var=tk.StringVar(value=values[0])
            w=ttk.Combobox(box,textvariable=var,values=values,state='readonly',width=9)
            w.pack(side='left',padx=(3,8))
            self.controls.append(w)
            var.trace_add('write',self.mode_changed)
            return var
        self.loading_mode=mode('装载来源',('PyBSI','手动装载'))
        self.trigger_mode=mode('搬运触发',('外部 EXT0','软件触发'))
        self.run_mode=mode('运行模式',('连续','单次'))
        self.launch=button(box,'启动重排列',self.start)
        self.controls.append(self.launch)
        self.stop=button(box,'停止并关断输出',app.stop)
        self.stop.state(['disabled'])
        self.mode_hint=ttk.Label(row(),foreground='#875000');self.mode_hint.pack(side='left')
        from selection_compare import ALGORITHMS
        from original_core import cpu_choices
        box=row()
        m=app.move
        ttk.Label(box,text='选点算法').pack(side='left')
        self.selector=ttk.Combobox(box,textvariable=m.vars['algorithm'],values=ALGORITHMS,width=18,state='readonly')
        self.selector.pack(side='left',padx=5)
        self.curve_button=button(box,'导入存活率 CSV…',self.load_calibration)
        ttk.Label(box,text='随机装载率 %').pack(side='left')
        prob=ttk.Entry(box,textvariable=m.vars['prob'],width=5)
        prob.pack(side='left',padx=4)
        randomize=button(box,'随机装载',self.random_bits)
        ttk.Label(box,text='PyBSI 执行 CPU').pack(side='left')
        self.cpu=ttk.Combobox(box,width=6,state='readonly',values=['自动',*cpu_choices()])
        self.cpu.current(0)
        self.cpu.pack(side='left',padx=4)
        self.selection_controls=[self.selector,self.curve_button,prob,randomize]
        self.controls.append(self.cpu)
        self.controls.extend(self.selection_controls)
        m.vars['algorithm'].trace_add('write',self.schedule_check)
        self.target_editor(row)
        self.mode_changed()
        box=row()
        ttk.Label(box,text='本地占据（静态表行序）').pack(side='left')
        self.bits=tk.StringVar()
        ttk.Entry(box,textvariable=self.bits,width=36).pack(side='left')
        button(box,'取设置页装载',self.copy_bits)
        self.controls.append(button(box,'应用到设置页',self.apply_bits))
        self.send=button(box,'提交装载',self.submit)
        self.fire=button(box,'触发搬运',self.trigger)
        self.send.state(['disabled']);self.fire.state(['disabled'])
        self.status=ttk.Label(row(),text='未启动');self.status.pack(side='left')
        self.monitoring=False
        self.stats=ttk.Label(row());self.stats.pack(side='left')
        self.edges=self.attempts=self.edge_index=0
        self.uploads=self.done=self.bad=self.unknown=0
        self.last_step=None
        self.pending=False
        self.update_monitor()
        self.highlight=-1
        self.segments=app.segment_canvas
        self.segments.bind('<Configure>',lambda e:self.paint(self.highlight))
        panel=tk.Frame(self,bg='#101822')
        panel.pack(side='bottom',before=self.options_view,fill='x',pady=(4,0))
        panel.pack_propagate(False)
        self.options_view.reserve(panel,123,520,24)
        head=tk.Frame(panel,bg='#1c2a39')
        head.pack(fill='x')
        self.badge=tk.Label(head,text='●  IDLE',bg='#1c2a39',fg='#a2afc2',font=('Consolas',10,'bold'))
        self.badge.pack(side='left',padx=10,pady=4)
        tk.Label(head,text='重排列任务终端',bg='#1c2a39',fg='#ecf3fc').pack(side='left')
        self.follow=tk.BooleanVar(value=True)
        for text,cmd in [('清屏',self.clear_console),('复制全部',self.copy_console)]:
            tk.Button(head,text=text,command=cmd,bg='#1c2a39',fg='#ccd9e8',bd=0,padx=9).pack(side='right')
        tk.Checkbutton(head,text='自动滚动',variable=self.follow,bg='#1c2a39',fg='#ccd9e8',
                       selectcolor='#102130',activebackground='#1c2a39',activeforeground='white',
                       command=lambda:self.history.see('end') if self.follow.get() else None).pack(side='right')
        bar=ttk.Scrollbar(panel)
        bar.pack(side='right',fill='y')
        self.history=tk.Text(panel,height=7,state='disabled',wrap='char',padx=10,pady=6,
            font=('Consolas',10),bg='#101822',fg='#d5e3f1',selectbackground='#30557a',
            relief='flat',spacing3=3,yscrollcommand=bar.set)
        self.history.pack(fill='both',expand=True)
        bar.config(command=self.history.yview)
        for tag,color in [('time','#8299b0'),('ok','#69e6ad'),('warn','#ffcd75'),
                          ('err','#ff9292'),('info','#7dccff')]:
            self.history.tag_configure(tag,foreground=color)
        self.record('EXT0 仅统计 STEP 回读确认的动作，可能漏计，无法直接测量物理脉冲。已发布只表示 DMA 完成，短暂的 Step 1 可能漏采。')
    def clear_console(self):
        self.history.config(state='normal')
        self.history.delete('1.0','end')
        self.history.config(state='disabled')
    def copy_console(self):
        self.clipboard_clear()
        self.clipboard_append(self.history.get('1.0','end-1c'))
    def target_editor(self,row):
        m=self.app.move
        box=row()
        ttk.Label(box,text='目标阵列').pack(side='left',padx=(0,10))
        for key,label in [('count','数量 (0 全部)'),('start','起点 (0 居中)')]:
            ttk.Label(box,text=label).pack(side='left')
            field=ttk.Entry(box,width=5,textvariable=m.vars[key])
            field.pack(side='left',padx=(4,10))
            self.controls.append(field)
            self.selection_controls.append(field)
            m.vars[key].trace_add('write',self.schedule_check)
            m.vars[key].trace_add('write',lambda *_:self.after_idle(self.draw_targets))
        for label,fn in [('恢复连续',m.continuous),('清空目标',m.clear_targets)]:
            b=ttk.Button(box,text=label,command=lambda f=fn:self.edit_target(f))
            b.pack(side='left',padx=3)
            self.controls.append(b)
            self.selection_controls.append(b)
        self.target_label=ttk.Label(box,foreground='#00694c')
        self.target_label.pack(side='left',padx=8)
        self.target_pitch=1
        self.target_canvas=tk.Canvas(self.options_view.body,height=38,bg='#f5f8fb',highlightthickness=0,cursor='hand2')
        self.target_canvas.pack(fill='x')
        self.target_canvas.bind('<Configure>',self.draw_targets)
        self.target_canvas.bind('<Button-1>',self.pick_target)
    def edit_target(self,action):
        m=self.app.move
        if m.edit_blocked():return
        action()
        self.draw_targets()
        self.schedule_check()
    def pick_target(self,e):
        m=self.app.move
        i=int((e.x-6)//self.target_pitch)
        if not 0<=i<len(m.order):return
        def toggle():
            if m.targets is None:
                m.targets=set() if m.vars['count'].get().strip()=='0' else set(m.goal())
            m.targets.symmetric_difference_update([m.order[i]])
            m.changed()
        self.edit_target(toggle)
    def draw_targets(self,*_):
        m=self.app.move
        cv=self.target_canvas
        cv.delete('all')
        n=len(m.order)
        self.target_pitch=max(1,(cv.winfo_width()-12)/max(n,1))
        auto=m.targets is None and m.vars['count'].get().strip()=='0'
        selected=set() if auto else m.goal()
        text=('按实际装载数量生成' if auto else ('点选' if m.targets is not None else '连续')+f' · {len(selected)} 个')
        if not n:text='请先生成静态阵列'
        elif not auto and not selected:text='请点选格点或检查目标范围'
        self.target_label.config(text=('下次任务 · ' if self.session else '')+text+'   点击格点切换，编号从 1 开始')
        cv.config(cursor='hand2')
        for j,k in enumerate(m.order):
            x=6+(j+.5)*self.target_pitch
            r=min(7,self.target_pitch*.37)
            cv.create_oval(x-r,11-r,x+r,11+r,fill='#07866b' if k in selected else 'white',outline='#07866b' if k in selected else '#8598a9')
            if j%max(1,int(26/self.target_pitch+.99))==0:cv.create_text(x,28,text=str(j+1),fill='#33475b')
    def schedule_paint(self):
        if getattr(self,'paint_pending',False):return
        self.paint_pending=True
        def run():
            self.paint_pending=False
            if not self.session:self.paint(-1)
        self.after_idle(run)
    def filenames(self,route):
        a=self.app
        result=dict(getattr(route,'files',{}))
        drafts=0
        try:
            bank=self.session.bank if self.session else a.move.bank
            if self.session or (bank and bank.spec==a.move.spec()):
                result[0]=bank.first[0].wave_path
            elif a.arr.packet:
                result[0]=getattr(a.arr.packet[0],'wave_path','内存 · '+(a.arr.array_name.get() or '未命名'))
            page=getattr(a,'directed',None)
            if page and not route and not self.session and page.whole.get() and page.steps and page.origin==page.context()[0]:
                drafts=len(page.steps)
                for j,step in enumerate(page.steps):
                    if step.target:result[3+2*j]=Path(step.target[0])
        except (AttributeError,IndexError,OSError,KeyError,ValueError,TypeError):pass
        plan=self.session.plan if self.session else a.move.plan
        if not self.session and plan and a.move.key!=a.move.snapshot():plan=None
        result[1]='等待装载'
        if plan and (not self.session or self.ready):
            crc=plan.segments[1].wave_crc
            result[1]=getattr(plan,'file',None) or ('实时重排列 · 内存' if crc is None else f'在线内存 · {crc:08X}')
        if self.session and hasattr(self.session,'segment_labels'):
            result.update(self.session.segment_labels)
        elif hasattr(a,'manager'):
            a.manager.labels(result,route)
            if self.session:self.session.segment_labels={k:v for k,v in result.items() if k!=1}
        return result,drafts
    def paint(self,index):
        self.highlight=index
        route=None
        if self.session:route=self.session.route
        elif hasattr(self.app,'directed') and not self.app.move.active:
            route=self.app.directed.route
            if route:
                try:
                    if route.bank is not self.app.move.bank or self.app.directed.signature()!=self.app.directed.key:route=None
                except (ValueError,KeyError,OverflowError):route=None
        self.app.segment_title.config(text='运行段' if self.session else '段导航')
        self.files,drafts=self.filenames(route)
        enabled=bool(route) if self.session else hasattr(self.app,'directed') and self.app.directed.enabled.get()
        w,count=draw_map(self.segments,route,index,lambda k:self.navigate(route,k),self.files,drafts,enabled=enabled,direct=drafts and self.app.directed.direct.get())
        scroll=self.app.segment_scroll
        if w*count+4>max(480,self.segments.winfo_width())+.5:
            if not scroll.winfo_manager():scroll.pack(side='bottom',fill='x',before=self.segments)
        elif scroll.winfo_manager():scroll.pack_forget()
        if index>=0:
            self.segments.xview_moveto(max(0,index/count-.04))
    def navigate(self,route,k):
        a=self.app
        self.last_segment=k
        if getattr(self,'graph',None) and self.graph.winfo_exists():self.graph.destroy()
        if k==1:
            plan=self.session.plan if self.session else a.move.plan
            if getattr(self.session,'original_address',None):
                self.record('原版 C 直接写入板卡，未保留搬运段预览。')
                return
            if plan and (self.session or a.move.key==a.move.snapshot()):
                from sweep_view import show_plan
                show_plan(self,plan)
        if route and 2<=k<len(route.segments)+2 and route.segments[k-2].sweep:
            from sweep_view import show
            show(self,route.segments[k-2])
        target=a.arr if k==0 else self if k==1 else a.directed
        if a.busy or a.book.tab(target,'state')=='disabled':
            self.segment_info(route,k)
            return
        a.book.select(target)
        def selected():
            if a.book.select()!=str(target) or a.busy:return
            if k>=2:
                target.refresh()
                if route and target.route is route and k-2<len(route.segments):
                    seg=route.segments[k-2]
                    target.render(max(seg.src,seg.dst)-1)
                elif target.steps:
                    target.render(min((k-2)//2,len(target.steps)-1))
                if target.steps and not target.whole.get():target.destbox.focus_set()
            self.segment_info(route,k)
        self.after_idle(selected)
    def segment_info(self,route,k):
        if k==0:detail='初始静态，最后一步恢复全部静态光镊'
        elif k==1:detail='第 1 次触发执行重排列，波形随装载变化'
        elif not route or k-2>=len(route.segments):detail='一维定向搬运 · 填写终点频率和时间，预计算后自动分配移动、保持和返程段'
        else:
            seg=route.segments[k-2]
            edges=', '.join(str(i+2) for i,x in enumerate(route.legs) if k in (x.move,x.hold))
            detail=f'{seg.label} · 触发 {edges} · {seg.frames:,} 点 · {seg.frames*1e6/seg.buf.rate:g} µs · 峰值 {seg.peak} DAC · CRC {seg.buf.wave_crc:08X}'
        if k>=2 and not self.session and not self.app.directed.enabled.get():detail='未启用 · 仅预览 · '+detail
        path=self.files.get(k)
        self.app.tell(f'Segment {k}   '+(str(path)+'   ' if path else '')+detail)
    def refresh(self):
        if self.session:return
        m=self.app.move
        m.changed()
        self.draw_targets()
        self.show_config()
        if self.app.directed.enabled.get():
            try:
                r=self.app.directed.current()
                self.status.config(text=f'定向搬运 · {return_label(r.direct)} · 每轮 {edge_count(r)} 次触发')
            except ValueError as e:self.status.config(text=str(e))
        else:self.status.config(text='未启用一维定向搬运，每轮 1 次触发')
        self.paint(-1)
        try:
            if not m.bank or m.bank.spec!=m.spec():raise ValueError('请先生成静态数据并预计算匹配的移动库')
            s=m.spec()
            self.info.config(text=f"CH{s['ch']} · {s['count']} 点 · 移动 {(s['steps'][1]-s.get('clear_samples',0))*1e6/s['rate']:g} µs · 等待 {s.get('clear_samples',0)*1e6/s['rate']:g} µs · {m.bank.path.name}")
            if not self.bits.get():self.copy_bits()
        except Exception as e:self.info.config(text=str(e))
    def random_bits(self):
        m=self.app.move
        if m.edit_blocked():return
        try:
            if not 0<=float(m.vars['prob'].get())<=100:raise ValueError
        except ValueError:return self.record('装载率请输入 0–100%')
        m.randomize()
        if not self.session:self.copy_bits()
    def load_calibration(self):
        from tkinter import filedialog
        from selection_compare import load_curve
        m=self.app.move
        if m.edit_blocked():return
        path=filedialog.askopenfilename(parent=self,title='校准表 · us,distance_MHz,survival',filetypes=[('CSV','*.csv')])
        if not path:return
        try:curve=load_curve(path)
        except (OSError,ValueError) as exc:return self.record('导入失败 · '+str(exc))
        if m.edit_blocked():return
        m.calibration=curve
        m.stats=m.stats_key=None
        m.changed()
        self.curve_button.config(text=f'校准 {curve[0][0]:g} µs…')
        self.record(f'已导入 {Path(path).name}，{len(curve)} 点，覆盖 0–{curve[-1][1]:g} MHz')
        self.schedule_check()
    def copy_bits(self):
        m=self.app.move
        self.bits.set(''.join('1' if i in m.occupied else '0' for i in range(len(m.order))))
    def apply_bits(self):
        m=self.app.move
        if m.edit_blocked():return
        try:
            m.sync()
            m.occupied=set(ai.parse(self.bits.get(),len(m.order)))
            m.changed()
            self.record('已更新设置页装载，未提交搬运')
        except ValueError as exc:self.record(str(exc))
    def record(self,text,detail=False):
        from datetime import datetime
        if not detail:
            log.info("LISTEN %s",text)
            self.status.config(text=text.splitlines()[0] if text else '')
        tag=('err' if any(x in text for x in ('失败','中止','拒绝','异常','错误')) else
             'ok' if text.startswith(('[STEP','[START','已就绪','已停止')) else
             'warn' if '等待' in text else 'info')
        self.history.config(state='normal')
        self.history.insert('end',datetime.now().strftime('%H:%M:%S.%f')[:-3]+'  ','time')
        self.history.insert('end',text+'\n',tag)
        extra=int(self.history.index('end-1c').split('.')[0])-1001
        if extra>0:self.history.delete('1.0',f'{extra+1}.0')
        if self.follow.get():self.history.see('end')
        self.history.config(state='disabled')
    def options(self):
        name=self.name.get().strip()
        offset=int(self.offset.get())
        if not name or chr(0) in name or not 0<=offset<=0xffffffff:raise ValueError('请检查映射名和偏移')
        return name,offset
    def save(self):
        try:
            name,offset=self.options()
            native_lib.save_section('pybsi',dict(name=name,offset=offset))
            self.record('接口已保存到本机程序设置')
        except Exception as e:self.record(str(e))
    def peek(self):
        try:
            text=ai.snapshot(*self.options()[:2])
            self.bits.set(text);self.record('只读快照 '+text+'，未提交搬运')
        except Exception as e:self.record(str(e))
    def schedule_check(self,*_):
        if self.session or getattr(self,'check_queued',False):return
        self.check_queued=True
        def update():
            self.check_queued=False
            if not self.session and self.winfo_ismapped():self.show_config()
        self.after_idle(update)
    def show_config(self):
        import preflight
        checks=preflight.config(self)
        for key,(ok,value) in checks.items():
            tag=self.readiness[key]
            tag.config(text=key+' · '+(value if ok else '需处理'),
                       foreground='#125f47' if ok else '#a33b15',
                       background='#e3f3ed' if ok else '#fff0df')
        return checks
    def mode_changed(self,*_):
        local=self.loading_mode.get()=='手动装载'
        hw=self.trigger_mode.get()=='外部 EXT0'
        source='点击「提交装载」，不读取 X0' if local else ('X0 高电平读取 PyBSI' if hw else 'X0 先低后高读取 PyBSI')
        action='就绪后给 EXT0 上升沿' if hw else '就绪后点击「触发搬运」'
        end='单次完成后保持初态' if self.run_mode.get()=='单次' else '连续运行'
        self.mode_hint.config(text=f'{source} → {action} · {end} · 实际输出射频，Esc 关断')
        self.cpu.state(['!disabled' if hw and not local and not self.session else 'disabled'])
        self.schedule_check()
    def prepare_task(self,local=None,single=None,*,check_only=False):
        if local is None:
            local=self.loading_mode.get()=='手动装载'
            hardware=self.trigger_mode.get()=='外部 EXT0'
            single=self.run_mode.get()=='单次'
        else:
            # Existing callers select the original paired modes explicitly.
            hardware=not local
        a=self.app
        m=a.move
        if m.working or a.directed.working or a.closing:
            raise ValueError('请等待当前计算结束')
        if not check_only and (self.session or m.active or a.busy or a.player.owned or a.player.running
                               or a.inspect_tab.busy or a.inspect_tab.floating or a.uniform.cameras.scanning):
            raise ValueError('请先停止输出、监听和相机任务，收回光强浮窗并等待计算完成')
        self.refresh()
        issues=[f'{k} · {v}' for k,(ok,v) in self.show_config().items()
                if not ok and not (local and k=='C / 接口')]
        if issues:raise ValueError('；'.join(dict.fromkeys(issues)))
        if not check_only:a.board_index()
        options={k:v.get() for k,v in m.vars.items()}
        options['calibration']=m.calibration
        # The mmap tables and completed route segments are read-only. Never
        # recycle the same S1 scratch buffers in a preview and a live session.
        from copy import copy,deepcopy
        from collections import deque
        bank=copy(m.bank)
        bank.buffers=deque(maxlen=2)
        args=(bank,deepcopy(a.arr.config_data()),deepcopy(options),m.target_key())
        if local:session=ai.Local(*args)
        else:
            name,offset=self.options()
            session=ai.External(*args,reader=lambda:ai.snapshot(name,offset))
            session.cpu=None if self.cpu.get()=='自动' else int(self.cpu.get())
            session.source=f'{name} + {offset} 字节'
            session.original_address=(name,offset)
        session.editor_bank=m.bank
        session.editor_route=a.directed.current()
        session.route=copy(session.editor_route)
        if session.route:session.route.bank=bank
        if single and session.route:raise ValueError('单次重排列请先取消勾选「重排列后执行搬运」或切换为连续模式')
        session.repeat=not single
        session.hardware=hardware
        session.c_trigger=not local and hardware
        session.mode_label=' · '.join(('手动装载' if local else 'PyBSI','外部 EXT0' if hardware else '软件触发','单次' if single else '连续'))
        return session
    def inspect_task(self):
        try:
            import preflight
            session=self.prepare_task(check_only=True)
            result='编辑设置 · 不改变当前输出 · '+preflight.report(session)
            self.record('[启动前检查] '+result)
        except Exception as exc:self.record('启动前检查失败 · '+str(exc))
    def start(self,local=None,single=None):
        try:
            session=self.prepare_task(local,single)
            self.app.move.upload(True,session,self)
        except Exception as exc:self.record('启动前检查失败 · '+str(exc))
    def update_monitor(self):
        if getattr(self,'monitor_gap',False):return
        step='—' if self.last_step is None else str(self.last_step)
        self.stats.config(text=f'X0 处理 {self.attempts}    DMA 发布 {self.uploads}    EXT0 步骤确认 {self.edges}       已确认回初态 {self.done}    待确认 {int(self.pending)}    未确认 {self.unknown}    拒绝 {self.bad}    最近回读 STEP {step}')
    def confirm_edge(self,index):
        # Count distinct observed move/hold pairs only. Never infer skipped steps.
        if index>self.edge_index:
            self.edges+=1
            self.edge_index=index
    def close_pending(self,reason):
        if self.pending:
            self.unknown+=1
            self.pending=False
            self.record(f'[第 {self.uploads} 轮] {reason}，未确认完整执行。短步骤可能漏采。')
    def lock(self,session):
        if self.monitoring:
            if not self.monitor_gap:self.audit.extend(getattr(self.session,'audit',()))
            self.close_pending('任务结束')
            self.update_monitor()
        self.monitoring=bool(session and getattr(session,'c_trigger',False) and not session.local)
        if self.monitoring:
            from collections import deque
            session.audit=deque(maxlen=self.audit.maxlen)
            self.monitor_gap=False
            self.edges=self.attempts=self.edge_index=0
            self.uploads=self.unknown=0
            self.pending=False
            self.last_step=None
        self.badge.config(text=('●  SqeRep2D2' if getattr(session,'original_address',None) else '●  C++' if getattr(session,'c_trigger',False) else '●  RUN') if session else '●  IDLE',
                          fg='#69e6ad' if session else '#a2afc2')
        self.session=session
        self.app.segment_title.config(text='运行段' if session else '段导航')
        if session:
            self.mode_hint.config(text='运行中 · 段导航显示当前任务；编辑、预计算与启动前检查仅针对下次任务。')
        self.draw_targets()
        self.ready=False
        self.paint(-1)
        for w in self.controls:w.state(['disabled' if session else '!disabled'])
        if not session:
            self.mode_changed()
            if self.app.move.working:self.app.move.lock(True)
        self.stop.state(['!disabled' if session else 'disabled'])
        self.fire.state(['disabled']);self.send.state(['disabled'])
        if session:
            self.done=self.bad=0
            if self.monitoring:self.update_monitor()
            else:self.stats.config(text='')
            self.record('正在启动 '+getattr(session,'mode_label',getattr(session,'source','本地测试')))
    def submit(self):
        try:
            text=self.bits.get()
            ai.parse(text,self.session.n)
            self.session.inbox.put_nowait(text)
            self.send.state(['disabled'])
        except ValueError as e:self.record(str(e))
    def trigger(self):
        if not self.session or getattr(self.session,'hardware',not self.session.local) or self.fire.instate(['disabled']):return
        self.fire.state(['disabled']);self.app.move.fire.set()
    def event(self,event):
        if isinstance(event,tuple) and event[0]=='monitor_gap':
            self.monitor_gap=True
            self.stats.config(text=event[1])
            self.record(event[1])
            return
        if isinstance(event,tuple) and event[0]=='terminal':
            if self.monitoring and self.monitor_gap:return
            if self.monitoring and len(event)==3:
                pos=self.last_step=event[2]
                if self.pending:
                    if pos==0 and self.entered:
                        route=getattr(self.session,'route',None)
                        if route and getattr(route,'direct',None)=='jump':self.confirm_edge(len(route.legs)+2)
                        self.pending=False
                        self.done+=1
                        self.paint(0)
                        self.record(f'[第 {self.uploads} 轮] 板卡已回到 STEP 0')
                    elif pos>0:
                        self.confirm_edge((pos+1)//2)
                        self.entered=True
                        if pos==1:self.paint(1)
                        self.status.config(text=event[1])
                self.update_monitor()
            self.record(event[1],True)
            return
        if self.monitoring and self.monitor_gap:return
        local=self.session.local
        hardware=getattr(self.session,'hardware',not local)
        classic=getattr(self.session,'c_trigger',False) and not getattr(self.session,'route',None)
        signal='X0 低→高'
        if getattr(self.session,'c_trigger',False):signal='X0 高电平（原生 C++）'
        if self.monitoring and isinstance(event,tuple) and event[0] in ('external_ready','rejected'):
            self.attempts+=1
            self.edge_index=0
            self.close_pending('收到下一帧')
            if event[0]=='external_ready':
                self.uploads+=1
                self.pending=True
                self.entered=False
                self.last_step=None
        if event=='x0' and self.monitoring and self.pending:
            self.record('X0 已回低，等待本轮 STEP 回读。若已发 EXT0，请勿重复触发。')
            return
        if event=='x0':self.ready=False
        if event in ('x0','final'):self.paint(0)
        elif event=='moving':self.paint(-1)
        if event=='x0':
            text='初态循环中，等待本地提交' if local else '初态循环中，等待 '+signal
            if classic and self.done:text='X0 已回低 · 等待下一次更新（触发执行以 STEP 回读为准）'
            if local:self.send.state(['!disabled'])
        elif isinstance(event,tuple) and event[0]=='hold':
            _,count,label=event
            self.paint(0 if count==1 else self.session.route.legs[count-2].hold)
            text=f'已完成第 {count} 次触发，第 {count+1} 次执行 {label}。'+('等待 EXT0' if hardware else '点击触发搬运')
            if not hardware:self.fire.state(['!disabled'])
        elif event=='moving':text='已观察到离开等待步骤' if hardware else '已请求搬运'
        elif event=='final':
            self.fire.state(['disabled'])
            if not self.monitoring:self.done+=1
            text='已回到初态，继续监听' if local else '已回到初态，等待 X0 回低后重新装载'
            if not getattr(self.session,'repeat',True):
                if self.monitoring and self.pending:
                    self.pending=False
                    self.done+=1
                    self.confirm_edge(1)
                    self.last_step=2
                text='单次完成，Step 2 保持初态，停止后可重新启动'
        elif event[0]=='rejected':
            self.bad+=1
            text='拒绝本帧，保持初态。'+event[1]+('，请重新提交' if local else '，等待下一次 '+signal)
            if local:self.send.state(['!disabled'])
        else:
            _,bits,ms,count,drop=event
            self.ready=True
            self.paint(0)
            text=('已就绪，请给 EXT0 上升沿' if hardware else '已就绪，请触发搬运')+f' · {ms:.3f} ms · {bits} · 保留 {count}，释放 {drop}'
            if classic:text+=' · 仅选中光镊参与搬运'
            if not hardware:self.fire.state(['!disabled'])
        if self.monitoring:
            self.update_monitor()
            if isinstance(event,tuple) and event[0]=='external_ready':text=f'[第 {self.uploads} 轮] '+text
        else:self.stats.config(text=f'完成 {self.done} 轮    拒绝 {self.bad} 帧')
        self.record(text)
        self.app.move.phase=text.split('，')[0].split(' · ')[0]
        self.app.show_replay_mode()
        self.app.tell(text)
