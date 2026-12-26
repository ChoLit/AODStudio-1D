"""Two-axis feedback in the main Studio window."""
import os,threading,queue
from copy import deepcopy
import tkinter as tk
from plot_view import Plot,Series,Raster,Heat,PeakMarks
from tkinter import ttk,messagebox
from native_lib import resolve,PCO
from comparison import Photos
from survey import StudioSurvey,validate_axes
from field import BACKGROUND_MODES
from auto25 import synth,channels
from diagnostics import log
import uniform_settings as settings

CURRENT='当前静态阵列（保持点数）'

class UniformPanel(ttk.Frame):
    def __init__(self,book,page,hardware,claim,finish):
        super().__init__(book,padding=7)
        self.page,self.hardware,self.claim,self.finish=page,hardware,claim,finish
        self.job=self.path=self.best=self.best_metrics=None
        self.pattern_reference=None
        self.tiles={}
        self.wave_rows={}
        self.fields={}
        self.controls=[]
        def bar():
            row=ttk.Frame(self)
            row.pack(fill='x',pady=3)
            return row
        def entry(label,key,value,width):
            ttk.Label(row,text=label).pack(side='left')
            v=self.fields[key]=tk.StringVar(value=value)
            e=ttk.Entry(row,textvariable=v,width=width)
            e.pack(side='left',padx=(3,9))
            self.controls.append(e)
        def btn(label,action):
            b=ttk.Button(row,text=label,command=action)
            b.pack(side='left',padx=3)
            return b
        row=bar()
        self.source=ttk.Label(row,width=28)
        self.source.pack(side='left')
        self.x=tk.StringVar(value='自动')
        self.y=tk.StringVar(value='自动')
        self.vertical=tk.BooleanVar(value=True)
        self.flip=tk.BooleanVar(value=False)
        self.flipy=tk.BooleanVar(value=False)
        self.correct=tk.BooleanVar(value=False)
        self.tables={}
        self.tuning=settings.params({})
        for label,var,choices in [('X',self.x,settings.NAMES),('Y',self.y,settings.NAMES+['无'])]:
            ttk.Label(row,text=label).pack(side='left')
            control=ttk.Combobox(row,textvariable=var,values=choices,state='readonly',width=6)
            control.pack(side='left',padx=3)
            control.bind('<<ComboboxSelected>>',self.describe)
            self.controls.append(control)
        for label,var in [('X 沿竖直',self.vertical),('X 低频在下/右',self.flip),('Y 低频在右/下',self.flipy),('按系数修正',self.correct)]:
            control=ttk.Checkbutton(row,text=label,variable=var,command=self.describe)
            control.pack(side='left',padx=3)
            self.controls.append(control)
        self.controls.append(btn('算法参数与光强修正系数…',lambda:settings.dialog(self)))
        row=bar()
        ttk.Label(row,text='光强算法').pack(side='left')
        self.metric=tk.StringVar(value='方形积分')
        metric=ttk.Combobox(row,textvariable=self.metric,values=('方形积分','峰值'),state='readonly',width=8)
        metric.pack(side='left',padx=4)
        self.controls.append(metric)
        entry('寻峰半径 px','search_radius',4,3)
        entry('步长','alpha',.3,5)
        entry('目标 RMS %','target',5,5)
        entry('最多更新','rounds',30,4)
        self.fields['ms']=tk.StringVar(value='.1')
        self.auto=tk.BooleanVar(value=True)
        ttk.Label(row,text='  3 帧/轮').pack(side='left')
        row=bar()
        entry('测量半宽上限 px','radius',6,3)
        ttk.Label(row,text='背景模式').pack(side='left',padx=(6,2))
        self.background=tk.StringVar(value=BACKGROUND_MODES[0])
        bg=ttk.Combobox(row,textvariable=self.background,values=BACKGROUND_MODES,width=18,state='readonly')
        bg.pack(side='left')
        self.controls.append(bg)
        self.hint=ttk.Label(row,wraplength=460)
        self.hint.pack(side='left',padx=5)
        from camera_controls import Cameras
        self.cameras=Cameras(self,tk.StringVar())
        row=bar()
        self.region_label=ttk.Label(row)
        self.region_label.pack(side='left')
        for v in self.cameras.roi:v.trace_add('write',self.show_region)
        self.show_region()
        self.controls.append(btn('前往光强检查',lambda:self.page.inspection.show()))
        self.full_peak=tk.BooleanVar(value=False)
        self.low_papr=tk.BooleanVar(value=False)
        for label,var in [('保持满幅 (最大 DAC × G)',self.full_peak),('优化相位降低 PAPR',self.low_papr)]:
            check=ttk.Checkbutton(row,text=label,variable=var,command=self.describe)
            check.pack(side='left',padx=4)
            self.controls.append(check)
        self.phase_rounds=tk.StringVar(value='3')
        ttk.Label(row,text='搜索轮数').pack(side='left')
        self.phase_box=ttk.Spinbox(row,from_=1,to=20,textvariable=self.phase_rounds,width=3)
        self.phase_box.pack(side='left',padx=3)
        self.controls.append(self.phase_box)
        self.defaults=deepcopy(self.profile())
        page.uniform_panel=self
        self.describe()
        row=bar()
        self.sim=btn('离线模拟',lambda:self.start(False))
        self.live=btn('实机均匀化…',lambda:self.start(True))
        self.abort=btn('中止并恢复',self.halt)
        self.apply=btn('回填最佳波形',self.transfer)
        self.save_best=btn('保存最佳阵列…',lambda:self.page.manager.save(True,best=True))
        self.save_results=tk.BooleanVar(value=True)
        save=ttk.Checkbutton(row,text='保存过程和结果',variable=self.save_results)
        save.pack(side='left',padx=3)
        self.controls.append(save)
        self.folder=btn('本次结果目录',lambda:os.startfile(self.path))
        self.controls.extend((self.sim,self.live))
        for button in (self.abort,self.apply,self.folder,self.save_best):button.state(['disabled'])
        ttk.Label(row,text='   Esc 停止全部，不恢复输出').pack(side='left')
        ttk.Label(self,text='读取静态阵列 → 选通道、方向和光强算法 → 模拟或实测。实测完成后可直接保存最佳阵列。导出最佳波形的总配置前，请先回填。').pack(anchor='w')
        self.msg=ttk.Label(bar(),text='方形积分边长为 2×半宽+1，取扣背景后的像素和，峰值取扣背景后的最大像素。切换后请核对修正系数。图上悬停读数，滚轮放大。')
        self.msg.pack(anchor='w')
        self.summary=ttk.Label(bar(),text='待测量')
        self.summary.pack(anchor='w')
        self.tabs=ttk.Notebook(self)
        self.tabs.pack(fill='both',expand=True)
        self.photos=Photos(self.tabs)
        self.peaks=Photos(self.tabs)
        self.peaks.caption='寻峰'
        self.last_marks=None
        hist=ttk.Frame(self.tabs)
        for w,name in [(self.photos,'初始与最佳图像'),(hist,'逐轮数据及热力图'),(self.peaks,'当前寻峰结果')]:
            self.tabs.add(w,text=name)
        self.wave_note=ttk.Label(hist)
        self.wave_note.pack(side='bottom',anchor='w')
        self.heat=Plot(hist,bg='white',width=435,highlightthickness=0)
        self.heat.pack(side='right',fill='both',expand=True)
        self.heat.bind('<Configure>',lambda e:self.draw())
        self.table=ttk.Treeview(hist,show='headings',columns=list(range(8)))
        for k,t in enumerate(['轮次','RMS %','最大偏差 %','平均 ADU','最暗 %','最亮 %','曝光 ms','原始 RMS %']):
            self.table.heading(k,text=t)
            self.table.column(k,width=[40,82,75,81,61,61,60,82][k],anchor='center')
        sb=ttk.Scrollbar(hist,command=self.table.yview)
        self.table.config(yscrollcommand=sb.set)
        self.table.pack(side='left',fill='y')
        sb.pack(side='left',fill='y')
        self.table.bind('<<TreeviewSelect>>',lambda e:self.draw())

    def show_region(self,*_):
        self.region_label.config(text='ROI · '+self.cameras.roi_text())

    def profile(self):
        return dict(background=self.background.get(),metric=self.metric.get(),full_peak=self.full_peak.get(),low_papr=self.low_papr.get(),phase_rounds=self.phase_rounds.get(),axes=[self.x.get(),self.y.get()],flags=[v.get() for v in (self.vertical,self.flip,self.flipy,self.correct,self.auto)],
                    tuning=self.tuning,tables=self.tables,fields={k:v.get() for k,v in self.fields.items() if k!='dll'})

    def restore(self,data,*,keep_camera=False):
        cfg=data or self.defaults
        mode=cfg.get('background',BACKGROUND_MODES[0])
        if mode not in BACKGROUND_MODES:raise ValueError('无效的背景模式')
        self.background.set(mode)
        keep_exposure=(self.fields['ms'].get(),self.auto.get())
        if not keep_camera:self.metric.set(cfg.get('metric','方形积分') if cfg.get('metric') in ('方形积分','峰值') else '方形积分')
        self.full_peak.set(cfg.get('full_peak',False))
        self.low_papr.set(cfg.get('low_papr',False))
        self.phase_rounds.set(cfg.get('phase_rounds','3'))
        self.x.set(cfg['axes'][0]);self.y.set(cfg['axes'][1])
        for var,value in zip((self.vertical,self.flip,self.flipy,self.correct,self.auto),cfg['flags']):
            if not (keep_camera and var is self.auto):var.set(value)
        self.tuning=settings.params(cfg['tuning'])
        self.tables=deepcopy(cfg['tables'])
        self.fields['search_radius'].set('4')
        for k,value in cfg['fields'].items():
            if k in self.fields and not (keep_camera and k=='ms'):self.fields[k].set(value)
        if not data and not keep_camera:
            self.fields['ms'].set(keep_exposure[0])
            self.auto.set(keep_exposure[1])
        self.describe()

    def ids(self,cfg):return settings.choose(cfg,self.x.get(),self.y.get())

    def selection(self):
        cfg=self.page.config_data()
        ids=self.ids(cfg)
        packet,_=synth(cfg,ids)
        return ids,[packet[3][k] for k in ids]

    def describe(self,*_):
        self.phase_box.config(state='normal' if self.low_papr.get() and not self.job else 'disabled')
        cfg=self.page.config_data()
        try:ids=self.ids(cfg)
        except ValueError as exc:
            self.source.config(text='请选择阵列通道')
            self.hint.config(text=str(exc))
            return
        self.source.config(text='  '.join(f"{a}=CH{k} ({len(cfg['channels'][k]['points'])} 点)" for a,k in zip('XY',ids)))
        self.hint.config(text=('目标 RMS 按各点光强 × 修正系数计算，原始 RMS 不含修正' if self.correct.get() else '未按系数修正，目标 RMS 与原始 RMS 相同')+('，满幅可能提高射频功率' if self.full_peak.get() else '，限制初始峰值与 RMS'))

    def halt(self):
        if self.job:
            self.job.cancel.set()
            self.abort.state(['disabled'])
            self.msg.config(text='正在中止，请等待当前驱动调用结束…')

    def options(self,device):
        d={k:v.get().strip() for k,v in self.fields.items()}
        for k in ('radius','search_radius','rounds'):d[k]=int(d[k])
        for k in ('alpha','target','ms'):d[k]=float(d[k])
        if not (.01<=d['alpha']<=.5 and .1<=d['target']<=50 and 1<=d['rounds']<=100 and
                .001<=d['ms']<=500 and 1<=d['search_radius']<=20 and 1<=d['radius']<=7):
            raise ValueError('步长 0.01–0.5，目标 0.1–50%，更新 1–100，曝光 0.001–500 ms，寻峰半径 1–20，测量半宽上限 1–7')
        d.update(background=self.background.get(),save_results=self.save_results.get(),metric=self.metric.get(),full_peak=self.full_peak.get(),low_papr=self.low_papr.get(),
                 phase_rounds=int(self.phase_rounds.get()) if self.low_papr.get() else 3)
        if not 1<=d['phase_rounds']<=20:raise ValueError('相位搜索轮数为 1–20')
        d['target']/=100
        d.update(device=device,flip=self.flip.get(),auto=self.auto.get(),source=CURRENT)
        fixed=deepcopy(self.page.config_data())
        ids=self.ids(fixed)
        packet,stats=synth(fixed,ids)
        if d['full_peak'] and any(not .5<=int(fixed['channels'][k].get('max_dac',32767))*float(fixed['channels'][k]['gain'])/100<=32767 for k in ids):
            raise ValueError('保持满幅要求所选通道总振幅比例大于 0、不超过 100%，且目标至少 0.5 DAC')
        hz=[packet[3][k] for k in ids]
        validate_axes(fixed,hz,ids)
        d.update(self.tuning,ids=ids,vertical=self.vertical.get(),flipy=self.flipy.get(),coeff=settings.coefficients(self,ids,hz))
        detail='\n'.join(f'CH{k}   {len(v)} 点   {min(v)/1e6:g} – {max(v)/1e6:g} MHz    量程 {packet[2][k]} mV' for k,v in enumerate(packet[3]) if v)
        detail+='\n反馈轴 '+', '.join(f'{a}=CH{k}' for a,k in zip('XY',ids))
        detail+='，'+d['metric']+'，'+(self.tables[str(ids)].get('method','逐点系数') if d['coeff'] else '相机等强度')
        detail+='\nX 低频在'+('下/右' if d['flip'] else '上/左')
        if len(ids)>1:detail+=('，X 竖直' if d['vertical'] else '，X 水平')+'，Y 低频在'+('右/下' if d['flipy'] else '左/上')
        if d['low_papr']:detail+=f"\n从第 0 轮起，每轮搜索相位 {d['phase_rounds']} 遍，可能改变光斑和互调。"
        if d['full_peak']:
            detail+='\n从第 0 轮起满幅输出，解除初始 RMS 上限。请核对功放和 AOD 功率。'
            for k,(peak,rms) in zip(ids,stats):
                target=int(fixed['channels'][k].get('max_dac',32767))*float(fixed['channels'][k]['gain'])/100
                detail+=f'\nCH{k} 峰值 {peak:.0f} → {target:.1f} DAC，约 {target*packet[2][k]/32767:.2f} mV 峰值'
        detail+='\n背景模式：'+d['background']
        if d['background']!=BACKGROUND_MODES[0]:
            detail+='\n确定曝光后会额外关断四路输出一次，拍 3 帧背景并恢复第 0 轮波形。可能丢失原子或改变热稳定状态。'
        return d,fixed,detail

    def start(self,live):
        if self.job:return
        try:
            player,device,busy=self.hardware()
            if busy:raise ValueError('主程序正在执行其他任务')
            if player.running and (not live or not getattr(self.page,'playing_editor',None)):
                raise ValueError('请先停止当前输出')
            d,fixed,detail=self.options(device)
            resolve('fast.dll')
            resolve('camera_view.dll')
            if d['low_papr']:resolve('phase16.dll')
            prior=deepcopy(self.page.playing_editor) if player.running else None
            d.update(self.cameras.settings(live))
            if live:
                if (d.get('camera_id') or {}).get('vendor')!='Basler':
                    resolve(PCO)
                detail+=f"\n{d['camera_label']}，{d['bits']} bit，ROI {d['roi_mode']} {d['roi'] or ''}"
            else:d['bits']=14
            if live:
                undo='恢复运行前的静态阵列' if prior else '关闭本次输出'
                if not messagebox.askokcancel('阵列均匀化 · 确认实机输出',
                    f"spcm{device}    {d['source']}\n{detail}\n其余未启用通道关闭。\n"
                    f"迭代切换会短暂停光。完成后保持最佳输出。\n中止将{undo}，Esc 关闭所有输出。",default='cancel',parent=self):return
            self.q=queue.Queue()
            job=StudioSurvey(live,d,lambda k,v:self.q.put((k,v)),player,prior,fixed)
            self.claim(job)
        except Exception as exc:
            self.msg.config(text=str(exc))
            messagebox.showerror('未启动阵列均匀化',str(exc),parent=self)
            return
        self.job=job
        self.show_region()
        self.snapshot=deepcopy(fixed)
        self.run_ids=d['ids']
        self.run_profile=deepcopy(self.profile())
        self.run_inspection=self.page.inspection.profile()
        self.run_origin=self.page.managed_id
        self.table.heading(1,text='目标 RMS %')
        self.table.heading(3,text='目标均值' if d['coeff'] else '平均 ADU')
        self.best=self.path=self.best_check=self.best_metrics=None
        self.archive_error=None
        for w in self.controls+[self.apply,self.folder,self.save_best]:w.state(['disabled'])
        self.abort.config(text=('中止并恢复' if prior else '中止并停播') if live else '取消模拟')
        self.abort.state(['!disabled'])
        self.peaks.reset(job.live)
        self.last_marks=None
        self.reset()
        self.summary.config(text='准备采集…')
        self.tabs.select(self.photos)
        threading.Thread(target=job.run,daemon=False).start()
        self.after(40,self.poll)

    def reset(self):
        self.photos.reset(self.job.live)
        self.table.delete(*self.table.get_children())
        self.tiles.clear()
        self.wave_rows.clear()
        self.wave_note.config(text='')
        self.heat.delete('all')

    def transfer(self):
        if self.job or not self.best or self.hardware()[2]:return
        current=self.page.config_data()
        if current!=self.snapshot or self.run_profile!=self.profile():
            messagebox.showwarning('静态阵列已改变','当前设置与校准前不同，未覆盖。请恢复原设置或重新校准。若已保存，可载入 best.json。',parent=self)
            return
        phase=self.run_profile['low_papr']
        fields_text='振幅和初相' if phase else '振幅'
        if not messagebox.askokcancel('回填最佳波形',f'仅更新参与均匀化通道的{fields_text}，不重复上传。',parent=self):return
        for k in self.run_ids:
            editor,channel=self.page.editors[k],self.best['channels'][k]
            for (fields,_,_),row in zip(editor.rows,channel['points']):
                fields[1].set(row[1])
                if phase:fields[2].set(row[2])
        self.apply.state(['disabled'])
        self.page.make()
        if self.page.packet and self.best_metrics:
            import wave_files
            if wave_files.key(self.best)==self.page.memory_key:
                self.page.metrics=self.best_metrics
                if self.best_check:self.page.check_record=self.best_check
        self.master.select(self.page)

    def poll(self):
        while not self.q.empty():
            k,v=self.q.get()
            if k=='end':
                job=self.job
                self.job=None
                for w in self.controls:w.state(['!disabled'])
                self.describe()
                self.abort.state(['disabled'])
                msg,error=v
                if not job.saving:msg+='（未写入 results）'
                if job.live and job.result and not error and not job.stop.is_set():
                    self.best=job.result
                    from array_records import best_record
                    self.best_metrics=best_record(job)
                    self.save_best.state(['!disabled'])
                    if not job.line and set(job.ids)=={0,1}:
                        from pattern_feedback import reference
                        self.pattern_reference=reference(job)
                    self.apply.state(['!disabled'])
                    msg+='，正在播放，可直接保存最佳阵列或回填后保存'
                if job.stop.is_set():msg='已请求停止全部输出'
                self.msg.config(text=error or msg+('' if job.live else '（离线模拟，不回填）'))
                if self.archive_error:self.summary.config(text='归档失败，原始结果仍在本次结果目录')
                self.finish(job)
                if error and not job.stop.is_set() and self.winfo_exists():messagebox.showerror('阵列均匀化失败',error,parent=self)
                return
            try:self.event(k,v)
            except Exception:
                log.exception('2D display failed')
                self.job.shutdown()
                self.msg.config(text='显示异常，已请求停止，请检查日志')
        self.after(40,self.poll)

    def event(self,k,v):
        if k=='path':
            self.path=v
            self.folder.state(['!disabled'])
        elif k=='selected':
            x,y,w,h=v['roi']
            self.region_label.config(text=f"本次 {self.job.opt['roi_mode']} ROI  X={x} Y={y} 宽={w} 高={h} px")
        elif k=='finalizing':
            self.abort.state(['disabled'])
            self.msg.config(text='正在归档，请等待…' if self.job.saving else '正在完成，本次不保存文件…')
        elif k=='archive_error':self.archive_error=v
        elif k=='status':self.msg.config(text=v)
        elif k=='reset_table':self.reset()
        elif k=='peaks':
            name,frame,ms,trace,ids,axes,radius,failed=v
            marks=self.last_marks=PeakMarks(trace,ids,axes,radius,square=self.job.opt.get("metric")!="峰值")
            self.peaks.frames['scan']=(frame,ms)
            self.peaks.marks['scan']=marks
            self.peaks.labels['scan']=marks.text
            self.peaks.draw()
            if failed:
                self.summary.config(text=f'{name}   {marks.text}   绿色为已配准峰，黄色为候选峰，青色为估算位置，红叉为未通过的位置')
                self.tabs.select(self.peaks)
        elif k=='photo':
            name,frame,ms=v
            if name in ('initial','best'):
                self.photos.frames[name]=(frame,ms)
                if self.last_marks:self.photos.marks[name]=self.last_marks
                if name=='initial':self.tabs.select(self.photos)
                self.photos.draw()
        elif k=='round':
            row,raw,best=v
            idx=str(row[0])
            self.tiles[idx]=(raw,row[3])
            self.wave_rows[idx]='      '.join(f'CH{k}  峰值 {row[7+3*j]:.0f} DAC   RMS {row[8+3*j]:.1f} DAC   PAPR {row[9+3*j]:.3f} dB' for j,k in enumerate(self.run_ids))
            self.table.insert('','end',iid=idx,values=[idx]+[f'{x:.3f}' for x in row[1:7]+[row[-1]]])
            self.table.selection_set(idx)
            self.table.see(idx)
            if idx=='0':self.photos.labels['initial']=f'第 0 轮   目标 RMS {row[1]:.3f}%'
            self.photos.labels['best']=f'第 {best[1]} 轮   目标 RMS {best[0]:.3%}'
            self.photos.draw()
            self.summary.config(text=self.job.opt.get('background',BACKGROUND_MODES[0])+' · '+('实测' if self.job.live else '模拟')+f'   {len(raw[0])} × {len(raw)}   第 {idx} 轮目标 RMS {row[1]:.3f}%    最佳第 {best[1]} 轮 {best[0]:.3%}    原始 RMS {row[-1]:.3f}%    最大偏差 {row[2]:.2f}%')

    def draw(self):
        c=self.heat
        c.delete('all')
        sel=self.table.selection()
        if not sel or sel[0] not in self.tiles:return
        self.wave_note.config(text=self.wave_rows[sel[0]])
        raw,avg=self.tiles[sel[0]]
        height,width=c.winfo_height(),c.winfo_width()
        dx=(width-62)/len(raw[0])
        dy=(height-70)/len(raw)
        if min(dx,dy)<1:return
        c.create_text(width/2,13,text=f'第 {sel[0]} 轮   偏差 ±25% 色标，红亮蓝暗')
        c.attach((48,45,width-14,height-25),Heat(f'第 {sel[0]} 轮 · 目标光强 / X、Y 表行',raw,avg,.25))
        for j,col in enumerate(raw):
            y=45+dy*j
            if j%max(1,round(20/dy))==0:c.create_text(33,y+dy/2,text=j+1)
            for i,v in enumerate(col):
                x=48+i*dx
                if not j and i%max(1,round(28/dx))==0:c.create_text(x+dx/2,34,text=i+1)
                d=100*(v/avg-1)
                k=round(250-154*min(1,abs(d)/25))
                color='#%02x%02x%02x'%((250,k,k) if d>=0 else (k,k,250))
                c.create_rectangle(x,y,x+dx,y+dy,outline='white',fill=color)
        c.create_text(12,height/2,text=f'Y CH{self.run_ids[1]} 表行' if len(raw)>1 else '单轴',angle=90)
        c.create_text(width/2,height-11,text=f'X CH{self.run_ids[0]} 表行')

