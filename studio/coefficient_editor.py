"""Edit the empirical optical response table in actual frequency order."""
import math,re,json,csv
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog
from array_wave import LENS,FS
from trap_feedback import read_config,DEFAULT,project_calibration

def config(win):
    return dict(loop=int(win.loops.get()),alpha=float(win.options['alpha'].get()),
                ratio_switch=float(win.switch.get()),ki_fine=float(win.ki.get()),pause_awg=float(win.settle.get()),
                flip=win.flip.get(),corrected=win.target.get()=='按系数修正')

def targets(coeff):
    if not coeff or any(not math.isfinite(v) or v<=0 for v in coeff):raise ValueError('系数应为正数')
    normalized=[v/min(coeff) for v in coeff]
    if not all(map(math.isfinite,normalized)):raise ValueError('系数比值过大')
    m=sum(1/v for v in normalized)/len(coeff)
    return [(v,100/v/m) for v in normalized]

def edit(win):
    if win.busy:return
    top=tk.Toplevel(win)
    top.title('逐频光强修正系数')
    top.transient(win)
    top.geometry('830x620');top.minsize(750,470)
    top.bind('<Escape>',lambda e:top.destroy())
    def row():
        b=ttk.Frame(top);b.pack(fill='x',padx=10,pady=4)
        return b
    ttk.Label(row(),text='相机等强度忽略本表。按系数修正时，程序使各点的相机光强 × 系数相等。').pack(anchor='w')
    ttk.Label(row(),text='系数越大，该点相机目标越低。例如系数为 2 和 1 时，两点目标光强之比为 1∶2。目标列以全表均值为 100%。').pack(anchor='w')
    ttk.Label(row(),text='原始系数可直接编辑。相对系数 = 原始系数 / 全表最小值。整体缩放不影响校准。频率按实际合成值匹配。').pack(anchor='w')
    title=row()
    ttk.Label(title,text='系数表名称').pack(side='left')
    table_name=tk.StringVar(value=win.profile_name.get())
    ttk.Entry(title,textvariable=table_name,width=32).pack(side='left',padx=6)
    ttk.Label(title,text='修改已有数据后会保留原表，可输入新名称。').pack(side='left')
    tools=row()
    header=row()
    foot=ttk.Frame(top);foot.pack(side='bottom',fill='x',padx=10,pady=8)
    msg=ttk.Label(top,wraplength=755);msg.pack(side='bottom',anchor='w',padx=10)
    area=ttk.Frame(top);area.pack(fill='both',expand=True,padx=10)
    cv=tk.Canvas(area,highlightthickness=0)
    sb=ttk.Scrollbar(area,command=cv.yview)
    sb.pack(side='right',fill='y');cv.pack(side='left',fill='both',expand=True)
    cv.config(yscrollcommand=sb.set)
    grid=ttk.Frame(cv);wid=cv.create_window(0,0,window=grid,anchor='nw')
    cv.bind('<Configure>',lambda e:cv.itemconfigure(wid,width=e.width))
    grid.bind('<Configure>',lambda e:cv.config(scrollregion=cv.bbox('all')))
    for j,(name,weight) in enumerate(zip(['行','频率 MHz','原始系数 C','相对系数','相机目标 %'],[5,20,23,17,17])):
        for item in (header,grid):item.columnconfigure(j,weight=weight,uniform='c')
        ttk.Label(header,text=name,anchor='center').grid(row=0,column=j,sticky='ew')
    rows=[]
    def read():
        freq=[float(item[0].get()) for item in rows]
        coeff=[float(item[1].get()) for item in rows]
        if not 2<=len(freq)<=128 or len({round(x*1e6,4) for x in freq})!=len(freq) or not all(0<x<=200 for x in freq):
            raise ValueError('需要 2–128 个不重复的有效频率 (0,200] MHz')
        targets(coeff)
        return freq,coeff
    def update(*_):
        try:
            freq,coeff=read()
            for (_,_,a,b),(k,t) in zip(rows,targets(coeff)):
                a.config(text=f'{k:.6f}');b.config(text=f'{t:.3f}')
            msg.config(text=f'{len(freq)} 个频点。应用只更新校准参数，不会启动板卡或更改正在播放的波形。')
        except (ValueError,OverflowError) as exc:
            for _,_,a,b in rows:a.config(text='—');b.config(text='—')
            msg.config(text=str(exc))
    def fill(freq,coeff):
        if not 2<=len(freq)<=128:raise ValueError('需 2–128 行')
        rows.clear()
        for widget in grid.winfo_children():widget.destroy()
        for i,(f,c) in enumerate(zip(freq,coeff)):
            ttk.Label(grid,text=str(i+1),anchor='center').grid(row=i,column=0,sticky='ew')
            vs=[tk.StringVar(value=str(v)) for v in (f,c)]
            for col,v in enumerate(vs,1):
                ent=ttk.Entry(grid,textvariable=v,width=9,justify='right')
                ent.grid(row=i,column=col,sticky='ew',padx=3,pady=1)
                v.trace_add('write',update)
            labels=[ttk.Label(grid,anchor='center') for _ in range(2)]
            for j,l in enumerate(labels,3):l.grid(row=i,column=j,sticky='ew')
            rows.append((*vs,*labels))
        cv.yview_moveto(0);update()
    top.bind('<MouseWheel>',lambda e:cv.yview_scroll(-int(e.delta/120),'units'))
    def match():
        f,c=read();mapping={round(x*1e6,4):y for x,y in zip(f,c)}
        e=win.page.editors[int(win.options['channel'].get()[-1])]
        step=FS/LENS[win.page.length.get()]
        hz=[round(float(x[0])*1e6/step)*step for x in e.raw()]
        vals=[mapping.get(round(x,4),'') for x in hz]
        fill([x/1e6 for x in hz],vals)
        if '' in vals:msg.config(text='未匹配的频率留空，请输入系数或选择全部设为 1。')
    def paste():
        data=[re.split(r'[，,;\s]+',line.strip()) for line in top.clipboard_get().splitlines() if line.strip()]
        if not data:raise ValueError('剪贴板为空')
        if all(len(a)==1 for a in data) and len(data)==len(rows):fill([v[0].get() for v in rows],[a[0] for a in data])
        elif all(len(a)==2 for a in data):fill(*zip(*data))
        else:raise ValueError('请粘贴等行数的单列系数，或频率 MHz 与系数两列')
    def copy():
        f,c=read();top.clipboard_clear();top.clipboard_append('\n'.join(f'{x}\t{y}' for x,y in zip(f,c)))
    def import_table():
        file=filedialog.askopenfilename(parent=top,filetypes=[('频率与系数','*.csv *.json')])
        if not file:return
        path=Path(file)
        if path.suffix.lower()=='.json':
            data=read_config(path)
            fill(data['frequency_MHz'],data['calibration_fct'])
        else:
            with path.open(encoding='utf-8-sig',newline='') as stream:
                data=[r for r in csv.reader(stream) if r]
            if data and data[0][:2]==['frequency_MHz','calibration_fct']:data=data[1:]
            if not data or any(len(r)!=2 for r in data):raise ValueError('需要频率 MHz 和系数两列')
            fill(*zip(*data))
        table_name.set(path.stem)
    def export_table():
        f,c=read()
        path=filedialog.asksaveasfilename(parent=top,defaultextension='.csv',filetypes=[('频率与系数 CSV','*.csv')])
        if not path:return
        with open(path,'w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.writer(stream)
            writer.writerow(['frequency_MHz','calibration_fct']);writer.writerows(zip(f,c))
        msg.config(text='已导出当前系数表 '+Path(path).name+'，没有改变当前校准。')
    def apply(save=False):
        f,c=read()
        name=table_name.get().strip()
        if not name:raise ValueError('请填写系数表名称')
        profiles=dict(win.profiles)
        def changed(key):
            return profiles[key]['frequency_MHz']!=f or profiles[key]['calibration_fct']!=c
        base=name
        j=1
        while name in profiles and changed(name):
            name=f'{base} ({j})';j+=1
        if name not in profiles:profiles[name]=dict(source='AOD Studio',frequency_MHz=f,calibration_fct=c)
        data=project_calibration(dict(win.capture_profile(),profiles=profiles,selected=name,corrected=True))
        if save:
            file=filedialog.asksaveasfilename(parent=top,initialdir=str(DEFAULT.parent),defaultextension='.json',filetypes=[('阵列与校准配置','*.json')])
            if not file:return
            project=dict(win.page.config_data(),calibration=data)
            Path(file).write_text(json.dumps(project,ensure_ascii=False,indent=2),encoding='utf8')
        win.page.calibration_state=data
        win.profiles=profiles
        win.profile_box.config(values=list(profiles))
        win.profile_name.set(name)
        win.select_profile()
        win.note.config(text=('已保存阵列及校准配置。' if save else '已应用至当前会话，保存阵列配置后可复用。')+f'已启用 {name}。')
        top.destroy()
    def safe(fn):
        try:fn()
        except Exception as exc:msg.config(text=str(exc))
    for label,fn in [('匹配当前通道',match),('全部设为 1',lambda:fill([v[0].get() for v in rows],[1]*len(rows))),('导入系数',import_table),('导出系数 CSV',export_table),('复制两列',copy),('粘贴',paste)]:
        ttk.Button(tools,text=label,command=lambda fn=fn:safe(fn)).pack(side='left',padx=3)
    for label,fn in [('取消',top.destroy),('保存系数到阵列配置…',lambda:apply(True)),('仅应用',apply)]:
        ttk.Button(foot,text=label,command=lambda fn=fn:safe(fn)).pack(side='right',padx=3)
    fill(win.calibration['frequency_MHz'],win.calibration['calibration_fct'])
    top.grab_set()
    return top

