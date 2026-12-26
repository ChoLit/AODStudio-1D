"""Saved project waveforms and offline S1 previews. No driver or live buffer access."""
import hashlib,os,re
from pathlib import Path
from tkinter import ttk,simpledialog,messagebox
import project_store as db
import wave_files as wf
from route_cache import Cache


def preview_path(sha):
    if not re.fullmatch('[a-f0-9]{64}',sha):raise ValueError('S1 预览编号无效')
    return wf.ROOT/'s1_previews'/('S01_'+sha+'.bin')


def put_preview(sha,raw):
    path=preview_path(sha)
    if hashlib.sha256(raw).hexdigest()!=sha:raise ValueError('S1 波形校验失败')
    path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists():wf.atomic(path,raw)
    elif hashlib.sha256(path.read_bytes()).hexdigest()!=sha:raise ValueError('已有 S1 快照损坏，请核对文件')


def route_rows(route,items):
    key=route.get('cache','')
    entries={}
    if re.fullmatch('[a-f0-9]{64}',key):
        root=wf.ROOT/'route_cache'/key
        entries=Cache(root).entries
    def cached(i,j):
        name=entries.get(f'{i}-{j}',{}).get('name','')
        if re.fullmatch(r'S\d+_(go|back|hold)_[0-9A-F]{8}\.bin',name):return root/name
    steps=route['steps']
    for j,row in enumerate(steps,1):
        yield 2*j,f'去程 {j-1} → {j}',cached(j-1,j)
        if route['whole']:
            target=items[row['id']]
            yield 2*j+1,'保持 · '+target['name'],db.path(target)
        else:yield 2*j+1,f'保持 {j}',cached(j,j)
    n=len(steps)
    if route.get('direct')=='jump':return
    if route.get('direct'):
        yield 2*n+2,f'返程 {n} → 0',cached(n,0)
    else:
        for i in range(n,0,-1):
            yield 2*n+2+n-i,f'返程 {i} → {i-1}',cached(i,i-1)


class WaveList(ttk.Frame):
    def __init__(self,book,page):
        super().__init__(book)
        self.page=page
        bar=ttk.Frame(self)
        bar.pack(fill='x',pady=4)
        for title,fn in [('刷新',page.refresh),('保存 S1 预览…',self.save),('重命名预览',self.rename),
                         ('移除预览',self.remove),('打开所在目录',self.folder)]:
            ttk.Button(bar,text=title,command=lambda f=fn:self.run(f)).pack(side='left',padx=3)
        ttk.Label(bar,text='  预览仅用于离线核对，实机 S1 仍按当轮装载生成。').pack(side='left')
        self.info=ttk.Label(self,wraplength=995)
        self.info.pack(side='bottom',anchor='w',pady=3)
        t=self.tree=ttk.Treeview(self,columns=list('abcdef'),show='headings',height=7)
        for k,title,width in zip('abcdef',['来源','段 / 用途','说明','文件名','大小 MiB','状态'],[105,112,230,292,80,120]):
            t.heading(k,text=title)
            t.column(k,width=width,minwidth=65)
        scroll=ttk.Scrollbar(self,command=t.yview)
        t.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        t.pack(fill='both',expand=True)
        t.bind('<<TreeviewSelect>>',self.describe)
        t.bind('<Double-1>',lambda e:self.run(self.folder) if t.identify_row(e.y) else None)
        self.paths={}
        self.previews={}

    def run(self,fn):
        try:
            self.page.idle(True)
            fn()
        except Exception as exc:messagebox.showerror('重排列与搬运波形',str(exc),parent=self)

    def draft(self):
        m=self.page.app.move
        if m.working or not m.plan or not m.bank or (m.active and not m.detached):return
        if getattr(m.plan,'file',None)!='内存重排段' or m.key!=m.snapshot() or m.plan.library!=m.bank.path:return
        return m.plan

    def refresh(self,project):
        t=self.tree
        t.delete(*t.get_children())
        self.paths.clear();self.previews.clear()
        self.info.config(text='选中查看路径。已落盘仅表示文件存在，执行前仍需校验。')
        def add(origin,role,note,path=None,status=None,preview=None):
            try:size=f'{path.stat().st_size/1048576:.3f}' if path and path.is_file() else ''
            except OSError:size=''
            state=status or ('已落盘' if size else '文件缺失' if path else '待预计算')
            filename=path.name if path else '—'
            if len(filename)>34:filename=filename[:19]+'…'+filename[-12:]
            row=t.insert('','end',values=(origin,role,note,filename,size,state))
            self.paths[row]=path
            if preview:self.previews[row]=preview
        items=project['arrays']
        saved=project.get('route') or project.get('motion')
        bank_path=cache=None
        if saved:
            initial=items[saved['initial']]
            if not re.fullmatch(r'CH[0-3]_[0-9]+x[0-9]+_[0-9.]+us_[0-9a-f]{16}',saved['bank']):raise ValueError('移动库路径无效')
            bank_path=db.location(initial)/saved['bank']
            add('已存方案','S0 初态',initial['name'],db.path(initial))
            add('已存方案','重排列库',saved['bank'],bank_path/'moves.bin',
                None if (bank_path/'bank.json').is_file() else '待预计算')
            add('已存方案','S1 重排列',saved['options']['algorithm'],status='逐轮生成')
            if project.get('route'):
                cache=saved.get('cache')
                for i,title,path in route_rows(saved,items):add('已存方案',f'S{i}',title,path)
                if saved.get('direct')=='jump':add('已存方案','返程','直接切回初态',status='复用 S0')
        a=self.page.app
        bank=a.move.bank
        if bank and bank.path!=bank_path:
            add('编辑页','重排列库',bank.path.name,bank.path/'moves.bin')
        plan=self.draft()
        if plan:add('编辑页','S1 预览',f'装载 {len(a.move.key[1])} · 搬运 {len(plan.moves)} 个',status='内存，可保存')
        route=a.directed.route
        if route and getattr(route,'cache',None) and route.cache.name!=cache:
            for seg in route.segments:add('编辑页',f'S{seg.index}',seg.label,route.files.get(seg.index))
        for key,entry in project.get('previews',{}).items():
            add('已存预览','S1',entry['name'],preview_path(key),preview=(key,entry))
        if not self.paths:self.info.config(text='尚无搬运波形。请先在一维重排列页预计算，或恢复已保存的方案。')

    def describe(self,*_):
        for row in self.tree.selection():
            path=self.paths.get(row)
            extra=''
            if row in self.previews:
                d=self.previews[row][1]
                extra=f"{d['initial']} · {d['algorithm']} · {d['frames']/d['rate']*1e6:g} µs · 装载行号 {', '.join(str(i+1) for i in d['occupied'])}\n"
                if d.get('trial'):
                    extra+=' · '.join(d['trial'][k] for k in ('arm','curve','phase','end'))+'\n'
            self.info.config(text=extra+str(path or '没有独立的磁盘文件'))

    def folder(self):
        rows=self.tree.selection()
        path=self.paths.get(rows[0]) if rows else None
        if not path or not path.resolve().is_relative_to(wf.ROOT.resolve()) or not path.parent.is_dir():raise ValueError('请选中已经落盘的文件')
        os.startfile(path.parent)

    def save(self):
        a=self.page.app
        plan=self.draft()
        if not plan:raise ValueError('请先在一维重排列页设置虚拟装载并执行「② 查表 / 预览」')
        name=simpledialog.askstring('保存 S1 预览','快照名称',parent=self)
        if not name:return
        name=db.valid(name)
        if plan is not self.draft():raise ValueError('预览已改变，请重新选择')
        raw=bytes(plan.segments[1])
        key=hashlib.sha256(raw).hexdigest()
        cfg,occupied,values,targets,calibration=a.move.key
        with db.edit() as data:
            if data['active']!=self.page.project.get():raise ValueError('当前方案已变化')
            entries=db.current(data).setdefault('previews',{})
            if key in entries:raise ValueError('相同 S1 已保存为「'+entries[key]['name']+'」')
            if any(e['name'].casefold()==name.casefold() for e in entries.values()):raise ValueError('预览名称已存在')
            put_preview(key,raw)
            entries[key]=dict(name=name,initial=cfg.get('array_name') or '未命名',static_key=wf.key(cfg),
                occupied=occupied,algorithm=a.move.vars['algorithm'].get(),rate=plan.rate,frames=plan.frames,
                channels=plan.first[0].order,ranges=plan.first[2],moves=plan.moves,targets=targets,calibration=calibration,
                options={k:v.get() for k,v in a.move.vars.items()})
            if hasattr(plan,'trial'):
                entries[key]['trial']=plan.trial
                entries[key]['steps']=list(plan.steps)
                entries[key]['clear_samples']=plan.clear
        self.page.refresh()

    def rename(self):self.change(False)
    def remove(self):self.change(True)
    def change(self,remove):
        rows=self.tree.selection()
        if len(rows)!=1 or rows[0] not in self.previews:raise ValueError('请选择一条已存 S1 预览')
        key,old=self.previews[rows[0]]
        if remove:
            if not messagebox.askokcancel('移除预览','仅从此方案移除「'+old['name']+'」，保留磁盘文件。',parent=self,default='cancel'):return
        else:
            name=simpledialog.askstring('重命名预览','快照名称',initialvalue=old['name'],parent=self)
            if not name:return
            name=db.valid(name)
        with db.edit() as data:
            entries=db.current(data).get('previews',{})
            if data['active']!=self.page.project.get() or entries.get(key)!=old:raise ValueError('方案已变化，请刷新')
            if remove:del entries[key]
            else:
                if any(k!=key and e['name'].casefold()==name.casefold() for k,e in entries.items()):raise ValueError('预览名称已存在')
                entries[key]['name']=name
        self.page.refresh()
