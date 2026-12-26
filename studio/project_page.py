"""Named arrays, project routes and managed cache maintenance."""
from pathlib import Path
from types import SimpleNamespace as NS
from tkinter import ttk,messagebox,simpledialog,filedialog
import tkinter as tk
import json
import project_store as db
import wave_files as wf
import move_bank as mb

def playing_array(player,items):
    packet=getattr(player,'active_packet',None) if player.running else None
    if not packet:return None
    buf=packet[0]
    key=getattr(buf,'project_key',None)
    if not key:return None
    uid=getattr(buf,'playing_uid',None)
    if uid in items and items[uid]['key']==key:return uid
    return next((k for k,item in items.items() if item['key']==key),None)

class ProjectPage(ttk.Frame):
    def __init__(self,book,app):
        super().__init__(book,padding=12)
        self.app=app
        self.items={}
        def row():
            bar=ttk.Frame(self);bar.pack(fill='x',pady=4)
            return bar
        def button(title,cmd):
            ttk.Button(bar,text=title,command=lambda:self.guard(cmd)).pack(side='left',padx=3)
        bar=row()
        ttk.Label(bar,text='实验方案  ').pack(side='left')
        self.project=ttk.Combobox(bar,state='readonly',width=24)
        self.project.pack(side='left')
        self.project.bind('<<ComboboxSelected>>',lambda _:self.guard(self.switch))
        button('新建方案',lambda:self.switch(True))
        button('重命名方案',self.rename_project)
        button('清理未引用缓存…',self.clean)
        self.playing=ttk.Label(bar,foreground='#086345',wraplength=320);self.playing.pack(side='right')
        bar=row()
        def file_menu(title,entries):
            control=ttk.Menubutton(bar,text=title,direction='below')
            menu=tk.Menu(control,tearoff=False)
            for caption,fn in entries:
                if not fn:menu.add_separator()
                else:menu.add_command(label=caption,command=lambda f=fn:self.guard(f))
            control.configure(menu=menu)
            control.pack(side='left',padx=3)
        file_menu('导入',[
            ('完整方案 → 新建方案（.aodproject）',self.import_plan),
            ('单个阵列 → 加入当前方案（.bin + static.json）',self.import_old),
            ('',None),('浏览本地波形库 → 仅载入编辑',self.load_local)])
        file_menu('导出',[
            ('完整方案（.aodproject）',self.export_plan),
            ('表中选定的单个阵列（.bin + static.json）',self.export_array),
            ('',None),('静态编辑页的工程数据（BIN、CSV、array.json）',self.export_editor)])
        button('设为默认方案',self.set_default)
        self.default_text=ttk.Label(bar,foreground='#075b83',wraplength=260)
        self.default_text.pack(side='left',padx=6)
        ttk.Label(bar,text='  迁移或备份用完整方案。单个阵列包含系数及已关联的测量记录。').pack(side='left')
        from project_waves import WaveList
        self.views=ttk.Notebook(self)
        self.views.pack(fill='both',expand=True,pady=3)
        arrays=ttk.Frame(self.views)
        self.wave_list=WaveList(self.views,self)
        self.views.add(arrays,text='  静态阵列  ')
        self.views.add(self.wave_list,text='  重排列与搬运波形  ')
        self.views.bind('<<NotebookTabChanged>>',lambda e:self.refresh() if self.views.select()==str(self.wave_list) else None)
        bar=ttk.Frame(arrays)
        bar.pack(fill='x',pady=4)
        for label,fn in [('载入编辑',self.open),('重命名',self.rename),
                         ('复制',self.duplicate),('删除',self.delete),
                         ('设为初态',self.set_initial),('设为搬运目标…',self.set_target),('比较两项',self.compare),('详情',self.details)]:
            button(label,fn)
        ttk.Label(arrays,text='双击载入编辑。指定用途直接保存到当前方案，不切换输出。Ctrl 选两项可逐点比较。').pack(anchor='w',pady=4)
        frame=ttk.Frame(arrays);frame.pack(fill='both',expand=True)
        self.tree=t=ttk.Treeview(frame,show='headings',columns=list('abcdefghi'),height=7)
        for key,title,width in zip('abcdefghi',['阵列名','通道 × 点数','中心 MHz','间隔 kHz','±mV','光强口径','平均光强','RMS %','方案用途'],[145,115,115,115,75,78,90,75,138]):
            t.heading(key,text=title);t.column(key,width=width,minwidth=65,anchor='center')
        t.tag_configure('used',foreground='#075b83')
        t.tag_configure('active',background='#ccf1df')
        t.bind('<Double-1>',lambda e:self.guard(self.open) if t.identify_row(e.y) else None)
        horizontal=ttk.Scrollbar(frame,orient='horizontal',command=t.xview)
        horizontal.pack(side='bottom',fill='x');t.configure(xscrollcommand=horizontal.set)
        scroll=ttk.Scrollbar(frame,command=t.yview)
        t.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y');t.pack(fill='both',expand=True)
        self.status=ttk.Label(arrays,wraplength=1040)
        self.status.pack(anchor='w',pady=7)
        t.bind('<<TreeviewSelect>>',self.describe)
        bar=row()
        self.scope=ttk.Combobox(bar,state='readonly',width=25,values=('仅静态阵列','静态阵列 + 一维重排列','重排列 + 一维定向搬运'))
        self.scope.current(1)
        self.scope.pack(side='left',padx=3)
        button('保存当前方案',self.save_plan)
        button('恢复方案设置',self.restore_route)
        button('清除定向搬运设置',self.clear_route)
        ttk.Label(bar,text='  保存编辑页设置，不切换输出，不保存扫描脚本的临时参数。').pack(side='left')
        self.route_text=ttk.Label(self,foreground='#154768',wraplength=1050)
        self.route_text.pack(anchor='w',pady=5)
        ttk.Label(self,text='光强口径指均匀化最佳轮的统计方式。乘系数 = 相机光强 × 光移相对系数。无记录表示未关联最佳轮。').pack(anchor='w')
    def startup(self):
        data=db.read()
        name=data.get('default',data['active'])
        if name not in data['projects']:name=data['active']
        if name!=data['active'] or name!=data.get('default'):
            with db.edit() as data:
                data['active']=data['default']=name
        self.refresh()
        project=db.current(data)
        items=project['arrays']
        if not items:return
        route=project.get('route') or project.get('motion')
        uid=route['initial'] if route else project.get('initial',next(iter(items)))
        self.load_item(uid)
        self.tree.selection_set(uid)
        self.app.directed.enabled.set(False)
    def set_default(self):
        with db.edit() as data:
            data['default']=data['active']
        self.refresh()
        self.status.config(text='下次启动将选择「'+data['default']+'」，载入方案初态或首个阵列，不自动执行。')
    def load_local(self):
        a=self.app
        before=a.arr.packet
        a.arr.load_saved()
        if a.arr.packet is not None and a.arr.packet is not before:a.book.select(a.arr)
    def export_editor(self):
        a=self.app
        a.arr.upload_file()
        a.arr.save()
    def export_array(self):
        from datetime import datetime
        item=self.items[self.selected()]
        cfg,(packet,meta,sha)=db.load(item)
        directory=filedialog.askdirectory(parent=self,title=f"导出「{item['name']}」到新目录，保留 BIN 和 static.json")
        if not directory:return
        key=item['key']
        dest=Path(directory)/datetime.now().strftime('static_%Y%m%d_%H%M%S_%f')
        dest.mkdir()
        filename='static_'+key[:10]+'.bin'
        desc=dict(key=key,sha256=sha,editor=cfg,meta=meta,wave_file=filename)
        desc['array_record']={k:item.get(k) for k in ('key','sha','metrics','uniform','check','coefficients','inspection')}
        wf.atomic(dest/filename,memoryview(packet[0]).cast('B'))
        wf.atomic(dest/'static.json',json.dumps(desc,ensure_ascii=False,indent=2).encode())
        wf.load_static(cfg,sha,source=dest/filename,external=True)
        self.status.config(text=f"已导出「{item['name']}」。请一并保留 BIN 和 static.json · {dest}")
    def export_plan(self):
        import project_archive
        path=filedialog.asksaveasfilename(parent=self,title='仅导出已保存阵列与方案设置，不含草稿和移动库',defaultextension='.aodproject',filetypes=[('实验方案','*.aodproject')])
        if path:
            project_archive.export(path)
            self.status.config(text='已导出已保存的阵列和方案设置 · '+path)
    def import_plan(self):
        import project_archive
        path=filedialog.askopenfilename(parent=self,filetypes=[('实验方案','*.aodproject')])
        if not path:return
        name=simpledialog.askstring('导入为新方案','新方案名（保留当前方案和编辑内容，导入后可在下拉框切换）',initialvalue=Path(path).stem[:48],parent=self)
        if name is None:return
        project_archive.import_plan(path,name)
        self.refresh()
        self.status.config(text='已导入。请在方案下拉框选择「'+name.strip()+'」。')
    def idle(self,allow_play=False):
        a=self.app
        if a.closing:raise ValueError('工作台正在关闭')
        if allow_play:return
        if a.busy or a.move.working or a.move.active or a.directed.working or a.inspect_tab.busy or a.player.running:
            raise ValueError('请先停止输出和采集，等待当前任务完成')
    def guard(self,fn):
        try:
            # Only file/metadata operations may run with the AWG owned.
            if fn in (self.restore_route,self.open):
                if self.app.move.edit_blocked():raise ValueError('请等待当前计算或独占任务结束')
                return fn()
            self.idle(allow_play=fn in (self.save_plan,self.save_route,self.set_default,
                                      self.export_plan,self.export_array,self.export_editor,self.details,
                                      self.rename,self.duplicate,self.delete,self.compare,
                                      self.set_initial,self.set_target,self.clear_route))
            return fn()
        except Exception as e:
            self.refresh()
            messagebox.showerror('阵列管理',str(e),parent=self)
    def refresh(self):
        try:
            data=db.read()
            self.project.configure(values=list(data['projects']))
            if getattr(self,'scope_project',None)!=data['active']:
                p=db.current(data)
                self.scope.current(2 if p.get('route') else 0 if p.get('initial') else 1)
                self.scope_project=data['active']
            self.project.set(data['active'])
            self.default_text.config(text='启动默认 · '+data.get('default',data['active']))
            project=db.current(data)
            self.items=project['arrays']
            roles=db.refs(project)
            t=self.tree
            selected=t.selection()
            t.delete(*t.get_children())
            player=self.app.player
            playing_uid=playing_array(player,self.items)
            for uid,item in self.items.items():
                m=item.get('metrics')
                axes=item['axes']
                cols=[' / '.join(col) for col in zip(*[
                    (f'{i}×{n}',f'{(lo+hi)/2:.8g}',item.get('spacing',{}).get(str(i),'—'),str(span))
                    for i,n,lo,hi,span in axes])]
                active=playing_uid==uid
                t.insert('','end',iid=uid,values=[('▶ ' if active else '')+item['name'],*cols,
                    ('乘系数' if m['corrected'] else '相机原值') if m else '无记录',
                    f"{m['mean']:.5g}" if m else '—',f"{m['rms']:.3f}" if m else '—',
                    '、'.join(roles.get(uid,[]))],tags=('active',) if active else ('used',) if uid in roles else ())
            t.selection_set([k for k in selected if k in self.items])
            self.describe()
            a=self.app
            self.playing.config(text=('播放中 · '+(a.current_source or '当前任务')) if a.player.running else '输出已停止')
            r=project.get('route')
            motion=project.get('motion')
            label='先在静态阵列页保存阵列。仅做重排列时，无需配置定向搬运。'
            if project.get('initial'):
                label='已保存静态初态 · '+self.items[project['initial']]['name']
            if motion:
                v=motion['options']
                label=f"已保存重排列 · {self.items[motion['initial']]['name']} · {v['algorithm']} · 移动 {v['us']} µs · 清空等待 {v.get('clear',0)} µs"

            if r:
                nodes=[self.items[r['initial']]['name']]+[self.items[x['id']]['name'] if x.get('id') else f'终点 {j}' for j,x in enumerate(r['steps'],1)]
                from directed import return_label
                label='已保存 · '+return_label(r.get('direct'))+'   '+' → '.join(nodes+([nodes[0]] if r.get('direct') else nodes[-2::-1]))+'     恢复后请核对并预计算，不自动播放。'
            self.route_text.config(text=label)
            if self.views.select()==str(self.wave_list):self.wave_list.refresh(project)
        except Exception as e:
            self.status.config(text=f'方案读取失败 · {e}')
            self.wave_list.info.config(text=f'方案读取失败 · {e}')
    def describe(self,*_):
        if not hasattr(self,'items'):return
        keys=self.tree.selection()
        info=f'{len(self.items)} 个阵列 · 保存或另存为请在静态阵列页操作。'
        if len(keys)==1 and keys[0] in self.items:
            it=self.items[keys[0]]
            info='   '.join(f'CH{i}  {lo:.10g}–{hi:.10g} MHz' for i,n,lo,hi,span in it['axes'])
            m=it.get('metrics')
            if it.get('check'):info+=f"   光强检查 {it['check']['rms']:.3%}"
            if it.get('coefficients'):info+='   已存系数'
            if m:info+=f"   曝光 {m['ms']:g} ms   {m.get('metric','')} {m.get('radius','')} px   原始 RMS {m['raw']:.3f}%"
        self.status.config(text=info)
    def selected(self,n=1):
        keys=self.tree.selection()
        if len(keys)!=n:raise ValueError(f'请选择 {n} 个阵列')
        return keys if n!=1 else keys[0]
    def switch(self,new=False):
        name=self.project.get()
        if new:
            name=simpledialog.askstring('新建方案','方案名称',parent=self)
            if name is None:return
            name=db.valid(name)
        data=db.read()
        if not new and name==data['active']:return
        if self.app.directed.steps and any(st.target or any(st.ends) for st in self.app.directed.steps):
            if not messagebox.askokcancel('切换方案','将清空当前路径草稿，保留静态编辑表。若要保留路径请先取消并保存。',default='cancel',parent=self):
                self.project.set(data['active']);return
        with db.edit() as data:
            if new:
                if name in data['projects']:raise ValueError('方案已存在')
                data['projects'][name]=dict(arrays={})
            if name not in data['projects']:raise ValueError('未找到方案')
            data['active']=name
        a=self.app
        a.arr.managed_id=None
        a.directed.enabled.set(False);a.directed.invalidate()
        a.directed.return_drafts.clear();a.directed.drafts.clear();a.directed.steps=[];a.directed.origin=None
        a.move.plan=a.move.bank=a.move.key=a.move.stats=a.move.stats_key=None
        a.move.occupied.clear();a.move.targets=None
        a.move.changed();a.listener.schedule_paint()
        self.refresh()
        self.status.config(text='已切换方案。当前静态编辑表保留，未自动载入或输出。')
    def rename_project(self):
        name=simpledialog.askstring('重命名方案','新名称',parent=self)
        if not name:return
        name=db.valid(name)
        with db.edit() as data:
            if name in data['projects']:raise ValueError('方案已存在')
            if data.get('default')==data['active']:data['default']=name
            data['projects'][name]=data['projects'].pop(data['active'])
            data['active']=name
        self.refresh()
    def restore_profile(self,it):
        a=self.app
        a.arr.check_record=it.get('check')
        a.arr.metrics=it.get('metrics')
        from copy import deepcopy
        profile=deepcopy(it.get('uniform'))
        if profile:profile['fields'].pop('dll',None)
        v=a.inspect_tab
        a.arr.uniform_panel.restore(profile,keep_camera=v.busy or v.cameras.scanning)
        v.restore_settings(it.get('inspection'))
        if v.pending_profile:
            a.arr.info.config(text='已载入阵列，正在使用的相机设置将在采集或扫描结束后切换。')
        elif not it.get('inspection'):
            a.arr.info.config(text=a.arr.info['text']+' · 旧阵列无完整相机设置，请核对 ROI、相机和曝光。')
        elif v.cameras.requested:
            a.arr.info.config(text='已载入阵列，保存的相机未匹配。请在光强检查页扫描并核对序列号。')
    def open(self):
        uid=self.selected();it=self.items[uid]
        a=self.app
        if not messagebox.askokcancel('载入编辑',f"用「{it['name']}」替换静态编辑表？未保存的编辑将丢失。",parent=self):return
        self.load_item(uid)
        a.book.select(a.arr)
    def load_item(self,uid):
        a=self.app;it=self.items[uid]
        cfg,loaded=db.load(it)
        a.arr.use_saved(cfg,loaded)
        self.restore_profile(it)
        if it.get('original'):
            motion=db.current(db.read()).get('motion_defaults',dict(ch='CH0',us='1024',curve=mb.CURVES[0]))
            for k in ('ch','us','curve'):a.move.vars[k].set(motion[k])
        a.arr.managed_id=uid;a.arr.metrics=it.get('metrics')
    def save(self,as_new=False,*,best=False):
        a=self.app;page=a.arr
        try:
            self.idle(True)
            from array_records import check_for
            u=page.uniform_panel
            if best and (u.job or not u.best or not u.best_metrics):raise ValueError('尚无可保存的实测最佳阵列')
            if not best and not page.packet:raise ValueError('请先生成当前波形')
            chosen=u.best if best else None
            data=db.read();project=db.current(data)
            name=page.array_name.get().strip()
            if best:name=(chosen.get('array_name') or '阵列')[:42]+'-最佳'
            if as_new or not name:
                name=simpledialog.askstring('另存为' if as_new else '保存阵列',f"方案「{data['active']}」中的阵列名称",initialvalue=name,parent=self)
                if not name:return
            name=db.valid(name)
            uid=db.named(project,name)
            if best:
                from auto25 import packet_for
                if chosen is not u.best or u.job:return
                cfg=dict(chosen,array_name=name)
                packet,meta=packet_for(cfg)
                meta['editor']=cfg
                metrics,profile=u.best_metrics,u.run_profile
                inspection=u.run_inspection
                check=check_for(page,wf.key(cfg)) or u.best_check
            else:
                cfg=page.config_data()
                packet,meta=page.upload_file(),page.meta
                metrics,profile=page.metrics,u.profile()
                inspection=a.inspect_tab.profile()
                if a.inspect_tab.pending_profile:
                    profile['fields']['ms']=inspection['options']['ms']
                    profile['flags'][-1]=inspection['auto']
                    profile['metric']=inspection['metric']
                if u.best and not u.job and u.run_origin==page.managed_id and wf.key(u.best)==wf.key(cfg) and u.snapshot==cfg and not u.apply.instate(['disabled']):
                    metrics=u.best_metrics
                check=check_for(page,wf.key(cfg))
                if u.best and u.best_metrics and u.run_origin==page.managed_id and u.snapshot==cfg and wf.key(u.best)!=wf.key(cfg) and not u.apply.instate(['disabled']):
                    if not messagebox.askokcancel('最佳波形未回填','当前编辑表仍是均匀化前的波形。继续仅保存编辑表？要保存实测结果，请取消并在均匀化页选择「保存最佳阵列」。',parent=self):return
            if uid:
                old=project['arrays'][uid]
                updated,alias=db.replacement(project,uid,cfg,packet)
                note=''
                if alias:
                    note=f'旧设置与新波形不兼容。原方案引用将保留在「{alias}」，新波形使用「{name}」。'
                elif updated:
                    note='本方案引用将指向新波形。下次使用前请核对并预计算。'
                elif uid in db.refs(project):
                    note='本方案对该阵列的引用将保留。'
                prompt=f"方案「{data['active']}」已有阵列「{old['name']}」。用{'最佳轮' if best else '当前编辑页'}的波形和设置覆盖它？\n{note}\n不改变当前播放，也不影响其他方案。"
                if not messagebox.askokcancel('确认覆盖同名阵列',prompt,parent=self,default='cancel'):return
            if best and (chosen is not u.best or u.job):return
            if not best and (cfg!=page.config_data() or page.upload_file() is not packet):
                raise ValueError('确认期间编辑内容已变化，未覆盖。请重新保存')
            uid,dup=db.save(name,cfg,packet,meta,metrics,uid,profile=profile,check=check,inspection=inspection,
                expected=(data['active'],project))
            if best:
                self.refresh()
                self.tree.selection_set(uid)
                u.msg.config(text=f"已保存最佳波形及测量记录到 {data['active']} / {name}，未改变编辑表和输出")
                return uid
            if getattr(a.player,'active_packet',None) is packet and a.player.running:
                # Bind first save to the existing output, never rebind on Save As.
                previous=getattr(packet[0],'playing_uid',None)
                if project['arrays'].get(previous,{}).get('key')!=wf.key(cfg):
                    packet[0].playing_uid=uid
            page.managed_id=uid
            # The editor name is part of the armed manual trigger snapshot.
            if not (a.move.active or a.busy):page.array_name.set(name.strip())
            page.info.config(text=f"已保存到 {data['active']} / {name}"+(' · 已复用相同波形' if dup else ''))
            if not a.move.active:a.listener.schedule_paint()
            self.refresh()
            return uid
        except Exception as exc:messagebox.showerror('保存失败',str(exc),parent=page)
    def import_old(self):
        source=filedialog.askopenfilename(parent=self,initialdir=wf.ROOT,title='选择单个阵列的 BIN 或同目录 static.json',filetypes=[('静态阵列',('*.bin','static.json'))])
        if not source:return
        cfg,p=wf.static_source(source,external=True)
        name=simpledialog.askstring('导入单个阵列','加入当前方案，阵列名称',initialvalue=cfg.get('array_name') or p.stem,parent=self)
        if name:
            uid,_=db.import_file(source,name)
            self.refresh();self.tree.selection_set(uid)
    def set_initial(self):
        self.assign(False)
    def set_target(self):
        self.assign(True)
    def assign(self,target):
        uid=self.selected()
        data=db.read()
        project=db.current(data)
        items=project['arrays']
        if items!=self.items or data['active']!=self.project.get():
            raise ValueError('阵列列表已变化，请重新选择')
        task=project.get('route') or project.get('motion') or {}
        step=None
        if target:
            steps=task.get('steps',[])
            if not task.get('whole') or not steps:
                raise ValueError('当前方案没有已保存的完整阵列路径。请先在一维定向搬运页设置并保存路径。')
            step=1 if len(steps)==1 else simpledialog.askinteger('指定搬运目标',
                f'输入要替换的去程步骤编号（1–{len(steps)}）',minvalue=1,maxvalue=len(steps),parent=self)
            if step is None:return
            old=steps[step-1]['id']
            role=f'第 {step} 步目标'
        else:
            old=task.get('initial') or project.get('initial')
            role='初态'
        if old==uid:
            self.status.config(text=f'所选阵列已经是{role}。')
            return
        proposal=db.assign_role(project,uid,step)
        change=f"「{items[old]['name']}」 → " if old else ''
        tip='下次请恢复方案设置，核对参数并预计算。' if task else '下次恢复方案时载入新初态。'
        if not messagebox.askokcancel('指定方案用途',
            f"方案「{data['active']}」的{role}：{change}「{items[uid]['name']}」\n立即保存，不改变当前编辑表、运行任务或输出。{tip}",parent=self):return
        with db.edit() as current:
            if current['active']!=data['active'] or db.current(current)!=project:
                raise ValueError('确认期间方案已变化，未更改用途')
            current['projects'][data['active']]=proposal
        self.scope.current(2 if project.get('route') else 1 if task else 0)
        self.refresh()
        self.status.config(text=f"已将「{items[uid]['name']}」设为{role}。{tip}")
    def duplicate(self):
        self.rename(True)
    def rename(self,copy=False):
        import uuid
        uid=self.selected()
        name=simpledialog.askstring('复制阵列' if copy else '重命名','阵列名称',initialvalue=self.items[uid]['name']+(' 副本' if copy else ''),parent=self)
        if not name:return
        name=db.valid(name)
        with db.edit() as data:
            items=db.current(data)['arrays']
            if data['active']!=self.project.get() or items.get(uid)!=self.items.get(uid):
                raise ValueError('阵列已变化，请重新选择')
            if not copy and items[uid]['name']==name:return
            if any(x['name'].casefold()==name.casefold() and (copy or k!=uid) for k,x in items.items()):raise ValueError('名称已存在')
            dest=uuid.uuid4().hex if copy else uid
            items[dest]=dict(items[uid],name=name)
        self.refresh()
        if self.app.arr.managed_id==dest:
            # An armed manual step compares the complete editor snapshot, including its name.
            original=self.app.arr.array_name.get()
            def sync_name():
                a=self.app
                if a.closing or a.arr.managed_id!=dest or a.arr.array_name.get()!=original:return
                if a.move.active or a.busy or a.move.working or a.directed.working:
                    self.after(400,sync_name)
                    return
                item=self.items.get(dest)
                if item:a.arr.array_name.set(item['name'])
            sync_name()
        self.tree.selection_set(dest);self.tree.see(dest);self.app.listener.schedule_paint()
    def delete(self):
        uid=self.selected()
        def check_use():
            player=self.app.player
            if playing_array(player,self.items)==uid:
                raise ValueError('该阵列正在播放，请先切换输出。其他未使用的阵列可直接删除。')
            if uid in self.in_use():raise ValueError('当前移动库或路径草稿正在使用该阵列，请先切换移动库或移除该步骤')
            if uid in db.refs(db.current(db.read())):raise ValueError('该阵列已被方案引用，请先指定其他初态或目标')
        check_use()
        if not messagebox.askokcancel('删除阵列',f"从本方案移除「{self.items[uid]['name']}」？其他方案不受影响。",default='cancel',parent=self):return
        check_use()
        with db.edit() as data:
            p=db.current(data)
            if data['active']!=self.project.get() or p['arrays'].get(uid)!=self.items.get(uid):
                raise ValueError('确认期间阵列已变化，未删除')
            if uid in db.refs(p):raise ValueError('该阵列已被方案引用，请先保存其他初态或清除对应搬运设置')
            del p['arrays'][uid]
        if self.app.arr.managed_id==uid:self.app.arr.managed_id=None
        self.refresh()
    def details(self):
        it=self.items[self.selected()]
        cfg,loaded=db.load(it)
        from array_records import details
        details(self,it,f"{db.path(it)}\nSHA256 {it['sha']}\nCRC32 {loaded[0][0].wave_crc:08X}\n采样率 {loaded[0][0].rate/1e6:g} MS/s")
    def compare(self):
        from itertools import zip_longest
        ids=self.selected(2)
        names=[self.items[i]['name'] for i in ids]
        rows=[db.load(self.items[i])[1][0][0].tone_rows for i in ids]
        top=tk.Toplevel(self);top.title('逐点比较 · '+' → '.join(names))
        ttk.Label(top,text='  按频率从低到高配对。   A  '+names[0]+'     B  '+names[1],padding=8).pack(anchor='w')
        tree=ttk.Treeview(top,columns=list('abcdefgh'),show='headings',height=18)
        for k,label in zip('abcdefgh',['通道 / 序号','A MHz','B MHz','Δ kHz','A DAC','B DAC','A rad','B rad']):
            tree.heading(k,text=label);tree.column(k,width=115,anchor='center')
        tree.tag_configure('diff',background='#fff1cd')
        for ch,(a,b) in enumerate(zip(*rows)):
            for j,(x,y) in enumerate(zip_longest(sorted(a),sorted(b)),1):
                fmt=lambda t,k:'—' if not t else f'{t[k]/(1e6 if not k else 1):.10g}'
                tree.insert('','end',values=[f'CH{ch} · {j}',fmt(x,0),fmt(y,0),f'{(y[0]-x[0])/1000:.8g}' if x and y else '—',fmt(x,1),fmt(y,1),fmt(x,2),fmt(y,2)],tags=('diff',) if x!=y else ())
        scroll=ttk.Scrollbar(top,command=tree.yview);scroll.pack(side='right',fill='y')
        tree.config(yscrollcommand=scroll.set);tree.pack(fill='both',expand=True)

    def match(self,path,items,preferred=None):
        if not isinstance(path,Path):return None
        for key in [preferred,*items]:
            if key in items and db.location(items[key]).resolve()==path.parent.resolve():return key
    def in_use(self):
        a=self.app;items=db.current(db.read())['arrays']
        ids=set()
        if a.move.bank:ids.add(self.match(a.move.bank.first[0].wave_path,items,a.arr.managed_id))
        for steps in a.directed.drafts.values():
            for step in steps:
                if step.target:ids.add(self.match(Path(step.target[0]),items,getattr(step,'uid',None)))
        return ids
    def labels(self,result,route):
        try:items=db.current(db.read())['arrays']
        except Exception:return
        if not items:return
        steps=self.app.directed.steps
        for i,path in list(result.items()):
            pref=self.app.arr.managed_id if i==0 else None
            if i>=3 and i%2 and (i-3)//2<len(steps):pref=getattr(steps[(i-3)//2],'uid',None)
            uid=self.match(path,items,pref)
            if uid:result[i]=items[uid]['name']
        if route:
            nodes={0:result.get(0,'A')}
            for seg in route.segments:
                if not seg.sweep:
                    if not getattr(route,'whole',False):result[seg.index]=f'终点 {seg.dst}'
                    nodes[seg.dst]=result[seg.index]
            for seg in route.segments:
                if seg.sweep:result[seg.index]=f'{nodes[seg.src]} → {nodes[seg.dst]}'
    def choose(self,initial):
        items=db.current(db.read())['arrays']
        if not items:return False
        a=self.app;d=a.directed
        dialog=tk.Toplevel(d);dialog.title('初始阵列 A' if initial else '本步目标阵列')
        dialog.transient(a.root);dialog.grab_set()
        ttk.Label(dialog,text='从当前实验方案选用，双击确认。',padding=8).pack(anchor='w')
        t=ttk.Treeview(dialog,columns=('name','axis','same'),show='headings',height=10)
        for col,label,width in [('name','阵列名',195),('axis','实际频段 MHz',420),('same','与初始比较',115)]:
            t.heading(col,text=label);t.column(col,width=width)
        scroll=ttk.Scrollbar(dialog,command=t.yview);t.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        t.pack(fill='both',expand=True,padx=8)
        for uid,it in items.items():
            desc='   '.join(f'CH{i}×{n}  {lo:.8g}–{hi:.8g}' for i,n,lo,hi,span in it['axes'])
            same=not initial and a.move.bank and a.move.bank.sha==it['sha']
            t.insert('','end',iid=uid,values=[it['name'],desc,'相同波形' if same else ''])
        pick=[]
        def accept(*_):
            if t.selection():pick.append(t.selection()[0]);dialog.destroy()
        t.bind('<Double-1>',accept);t.bind('<Return>',accept)
        ttk.Button(dialog,text='浏览旧版文件…',command=lambda:(pick.append(None),dialog.destroy())).pack(side='left',padx=8,pady=8)
        ttk.Button(dialog,text='选用',command=accept).pack(side='right',padx=8)
        ttk.Button(dialog,text='取消',command=dialog.destroy).pack(side='right')
        dialog.wait_window()
        if not pick:return True
        if pick[0] is None:return False
        uid=pick[0];it=items[uid]
        cfg,loaded=db.load(it)
        path=loaded[0][0].wave_path
        if initial:
            a.move.choose_bank(path,managed=it['name'],editor=cfg)
            d.note.config(text='正在载入 '+it['name'] if a.move.working else a.move.note['text'])
            if a.move.working:
                def done():
                    self.restore_profile(it)
                    a.arr.managed_id=uid;a.arr.array_name.set(it['name']);a.arr.metrics=it.get('metrics')
                    d.refresh();a.listener.schedule_paint()
                a.move.after_bank=done
        else:
            d.set_target(path)
            d.steps[d.index].uid=uid
            d.render(d.index)
        return True
    def caption(self,path,uid=None):
        items=db.current(db.read())['arrays']
        key=self.match(path,items,uid)
        return items[key]['name'] if key else wf.display_name(path)
    def save_plan(self):
        mode=self.scope.current()
        if mode==2:return self.save_route()
        a=self.app;m=a.move;arr=a.arr
        arr.upload_file()
        cfg=arr.config_data()
        project=db.current(db.read())
        uid=arr.managed_id
        item=project['arrays'].get(uid)
        if not item or item['key']!=wf.key(cfg) or item['sha']!=arr.static_hash:
            if not messagebox.askokcancel('保存当前阵列','编辑页波形尚未保存到本方案。先另存为新阵列，再保存方案设置？不会改变输出。',parent=self):return
            if not self.save(True):return
            project=db.current(db.read())
            uid=arr.managed_id
            item=project['arrays'][uid]
            cfg=arr.config_data()
            if item['key']!=wf.key(cfg) or item['sha']!=arr.static_hash:
                raise ValueError('保存期间编辑表发生变化，请重新保存方案')
        motion=None
        if mode==1:
            from project_archive import validate_motion
            if not (a.busy or m.active or a.player.running):m.sync()
            motion=dict(initial=uid,bank=mb.path_for(cfg,m.spec()).name,
                options={k:v.get() for k,v in m.vars.items()},targets=m.target_key(),calibration=m.calibration)
            validate_motion(motion,cfg)
        previous=(project.get('route') or project.get('motion') or project).get('initial')
        if previous and previous!=uid and not messagebox.askokcancel('确认更换已保存的初态',
            f"将用编辑页的「{item['name']}」替换已指定的初态「{project['arrays'][previous]['name']}」。继续保存？",parent=self,default='cancel'):return
        if project.get('route') or (not motion and project.get('motion')):
            if not messagebox.askokcancel('保存当前方案',f"将保存「{self.scope.get()}」，移除本方案未选中的重排列或定向搬运设置。所有静态阵列保留。",default='cancel',parent=self):return
        with db.edit() as data:
            p=db.current(data)
            if p!=project:raise ValueError('方案已变化，请刷新后再保存')
            for k in ('initial','route','motion'):p.pop(k,None)
            if motion:p['motion']=motion
            else:p['initial']=uid
        self.refresh()
        self.status.config(text='已保存 · '+self.scope.get()+' · '+item['name'])
    def save_route(self):
        a=self.app;d=a.directed;m=a.move
        if not (a.busy or m.active or a.player.running):d.refresh()
        args=d.params()
        bank=args[0]
        with db.edit() as data:
            project=db.current(data);items=project['arrays']
            initial=self.match(bank.first[0].wave_path,items,a.arr.managed_id)
            if not initial or items[initial]['sha']!=bank.sha:raise ValueError('请先把初始阵列保存到当前方案')
            rows=[]
            for step in d.steps:
                row=dict(us=step.us,curve=step.curve,ends=step.ends)
                if d.whole.get():
                    uid=self.match(Path(step.target[0]),items,getattr(step,'uid',None))
                    if not uid or items[uid]['sha']!=step.target[1]:raise ValueError('请先导入或保存本路径中的所有目标阵列')
                    row['id']=uid
                rows.append(row)
            from route_cache import location
            route=dict(initial=initial,bank=bank.path.name,whole=d.whole.get(),steps=rows,direct=d.return_spec(),cache=location(args,d.curves(),d.return_spec()).name,
                       options={k:v.get() for k,v in m.vars.items()},targets=m.target_key(),calibration=m.calibration)
            from project_archive import validate_motion
            validate_motion(route,a.arr.config_data())
            previous=(project.get('route') or project.get('motion') or project).get('initial')
            if project.get('route') or (previous and previous!=initial):
                if not messagebox.askokcancel('保存路径',f"使用「{items[initial]['name']}」作为初态，替换本方案的搬运设置？",parent=self.app.root,default='cancel'):return
            project.pop('initial',None);project.pop('motion',None)
            project['route']=route
        self.scope.current(2)
        d.note.config(text='路径与重排列设置已保存到当前方案，未改变输出。')
        self.refresh()
        self.status.config(text='已保存重排列与定向搬运设置，未改变输出。')
    def clear_route(self):
        if not db.current(db.read()).get('route'):
            self.status.config(text='未保存定向搬运设置，初态与重排列设置保持不变。')
            return
        if messagebox.askokcancel('清除定向搬运设置','仅移除已存定向路径，保留初态、重排列设置和全部阵列。当前草稿不变。',default='cancel',parent=self):
            with db.edit() as data:
                p=db.current(data)
                r=p.pop('route')
                p['motion']={k:r[k] for k in ('initial','bank','options','targets','calibration') if k in r}
            self.scope.current(1)
            self.refresh()
    def restore_route(self):
        a=self.app;m=a.move;d=a.directed
        project=db.current(db.read());route=project.get('route');items=project['arrays']
        r=route or project.get('motion')
        uid=r['initial'] if r else project.get('initial',next(iter(items),None))
        if not uid:raise ValueError('当前方案还没有保存阵列')
        if not messagebox.askokcancel('恢复方案设置','将替换当前编辑内容并禁用定向搬运。不会启动板卡。',parent=a.root):return
        if not r:
            self.load_item(uid)
            d.enabled.set(False);d.invalidate()
            m.plan=m.bank=m.key=m.stats=m.stats_key=None
            m.occupied.clear();m.targets=None;m.changed()
            self.scope.current(0);a.book.select(a.arr);a.listener.schedule_paint()
            return
        from project_archive import validate_motion
        it=items[uid]
        cfg,loaded=db.load(it)
        s=validate_motion(r,cfg)
        v=r['options']
        def apply_motion():
            self.restore_profile(it)
            a.arr.managed_id=uid;a.arr.array_name.set(it['name']);a.arr.metrics=it.get('metrics')
            for k,value in v.items():m.vars[k].set(value)
            m.calibration=tuple(map(tuple,r['calibration'])) if r.get('calibration') else None
            a.listener.curve_button.config(text=f'校准 {m.calibration[0][0]:g} µs…' if m.calibration else '导入存活率 CSV…')
            m.targets=None if r['targets'] is None else set(r['targets'])
            m.changed()
            a.listener.schedule_paint()
        if not route:
            d.enabled.set(False);d.invalidate()
            a.arr.use_saved(cfg,loaded)
            m.plan=m.bank=m.key=m.stats=m.stats_key=None
            m.occupied.clear()
            apply_motion()
            self.scope.current(1)
            a.book.select(m)
            if (mb.path_for(cfg,s)/'bank.json').is_file():
                m.prepare()
            else:m.note.config(text='已恢复重排列设置。未找到匹配库，请点击「① 预计算 / 复用」。')
            return
        from directed import direct_settings
        direct=direct_settings(r.get('direct'))
        steps=[]
        for row in r['steps']:
            st=NS(us=row['us'],curve=tuple(row['curve']) if row['curve'] else None,ends=list(row['ends']),target=None,tones=None)
            if r['whole']:
                st.uid=row['id'];target=items[st.uid]
                _,(packet,_,sha)=db.load(target)
                from directed import check_target
                check_target(loaded[0],packet)
                st.target=(str(packet[0].wave_path.resolve()),sha);st.tones=packet[0].tone_rows
            steps.append(st)
        def finish():
            apply_motion()
            self.scope.current(2)
            d.whole.set(r['whole']);d.switch()
            if not d.origin:raise ValueError(d.note['text'])
            d.steps[:]=steps;d.set_return(direct);d.render(0);d.invalidate()
            a.book.select(d);a.listener.schedule_paint()
            d.note.config(text='已恢复方案，请核对参数并预计算。确认后手动勾选执行。')
        d.enabled.set(False);d.invalidate()
        m.prepare((cfg,s),source=loaded[0][0].wave_path,create=True)
        if m.working:
            m.after_bank=finish
            self.status.config(text='正在校验或重建移动库…')
        else:raise ValueError(m.note['text'])
    def protected(self):
        a=self.app
        paths=set()
        if a.directed.route:paths.add(getattr(a.directed.route,'cache',None))
        for b in [a.move.bank,getattr(a.directed.route,'bank',None)]:
            if b:paths.update([b.path,b.path.parent])
        if a.arr.packet:paths.add(wf.folder(a.arr.config_data()))
        for steps in a.directed.drafts.values():
            for st in steps:
                if st.target:paths.add(Path(st.target[0]).parent)
        return paths
    def clean(self):
        self.idle()
        candidates=dict(db.cache_candidates(db.read(),self.protected()))
        if not candidates:return self.status.config(text='没有可清理的缓存。保留旧版文件、打开的库和方案引用。')
        size=sum(p.stat().st_size for files in candidates.values() for p in files)
        if not messagebox.askokcancel('清理自动缓存',f'将删除 {len(candidates)} 个未使用的自动缓存目录，共 {size/1048576:.2f} MiB。\\n保留已保存阵列、方案路径、当前库及旧版文件。',default='cancel',parent=self):return
        self.idle()
        count=0
        with db.edit() as data:
            for folder,files in list(db.cache_candidates(data,self.protected())):
                if folder not in candidates or set(files)!=set(candidates[folder]):continue
                for p in files:p.unlink()
                folder.rmdir();count+=1
        self.status.config(text=f'已清理 {count} 个缓存目录。')
