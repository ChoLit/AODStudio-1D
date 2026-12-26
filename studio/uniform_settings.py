"""Settings shared by the one- and two-axis measurement workflow."""
import csv, re
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
import tkinter as tk
from auto25 import channels
from light_shift import METHODS,INPUTS,resolve,validate

NAMES=['自动','CH0','CH1','CH2','CH3']
def choose(cfg,x,y):
    active=[i for i,a in enumerate(cfg['channels']) if a['enabled'] and len(a['points'])>1]
    if x=='自动' and y=='自动':return channels(cfg)
    def pick(s,other):
        if s=='无':return None
        if s!='自动':return int(s[-1])
        left=[k for k in active if f'CH{k}'!=other]
        if len(left)>1:raise ValueError('多频通道不唯一，请明确选择 X 和 Y')
        return left[0] if left else None
    a,b=pick(x,y),pick(y,x)
    if a is None:raise ValueError('请先选择 X 轴多频通道')
    return channels(cfg,[a] if b is None else [a,b])

PARAMS=[
 ('fine','二维最小二乘阈值 %',12,0,100),
 ('adaptive','二维割线法阈值 %',10,0,100),
 ('ridge','割线法正则尺度',.01,.00001,1),
 ('switch','一维 PI 阈值 %',2,.1,10),
 ('ki','一维积分增益 Ki',.25,0,1),
 ('limit','单频变化上限 %',20,1,20),
 ('patience','连续未改善轮数',3,1,100),
 ('settle','切换后等待 s',.15,.05,2)]

def params(values):
    result={}
    for key,label,default,lo,hi in PARAMS:
        v=(int if key=='patience' else float)(values.get(key,default))
        if not lo<=v<=hi:raise ValueError(f'{label} 范围 {lo}–{hi}')
        result[key]=v
    if result['adaptive']>result['fine']:raise ValueError('割线法阈值不能高于最小二乘阈值')
    return result

def coefficients(win,ids,axes):
    if not win.correct.get():return None
    table=win.tables.get(str(ids))
    return resolve(table,axes)

def dialog(win):
    from coefficient_sheet import Sheet,split_cells
    try:ids,axes=win.selection()
    except Exception as exc:
        messagebox.showerror('请检查通道',str(exc),parent=win)
        return
    top=tk.Toplevel(win)
    top.title('算法参数与光强修正系数')
    top.transient(win.winfo_toplevel())
    top.grab_set()
    top.geometry(f'{min(top.winfo_screenwidth()-60,1020)}x{min(top.winfo_screenheight()-90,740)}')
    box=ttk.Frame(top,padding=12)
    box.pack(fill='both',expand=True)
    grid=ttk.LabelFrame(box,text='反馈设置')
    grid.pack(fill='x')
    fields={}
    for i,(k,title,default,lo,hi) in enumerate(PARAMS):
        r,c=divmod(i,2)
        ttk.Label(grid,text=f'{title} ({lo}–{hi})').grid(row=r,column=c*2,sticky='w',padx=6)
        fields[k]=tk.StringVar(value=win.tuning.get(k,default))
        ttk.Entry(grid,textvariable=fields[k],width=10).grid(row=r,column=c*2+1,padx=6,pady=3)
    ttk.Label(box,text='二维低于各阈值时切换算法，填 0 关闭对应阶段。割线法仅在有上轮数据且本轮最优时启用。').pack(anchor='w',pady=3)
    cols=len(axes[0])
    rows=len(axes[1]) if len(ids)>1 else 1
    names='   '.join(f'{a} = CH{i}  {len(hz)} 点' for a,i,hz in zip('XY',ids,axes))
    ttk.Label(box,text=f'{names}     系数矩阵 {rows} 行 × {cols} 列，按静态表顺序，Y 行 X 列。').pack(anchor='w')
    use=tk.BooleanVar(value=win.correct.get())
    ttk.Checkbutton(box,text=f'按系数修正（目标量 = 扣背景后的{win.metric.get()} × 系数）。切换测量方式后请核对系数是否适用。',variable=use).pack(anchor='w')
    table=win.tables.get(str(ids))
    method=tk.StringVar(value=table.get('method',METHODS[0]) if table else METHODS[0])
    kind=tk.StringVar(value=table.get('input',INPUTS[0]) if table else INPUTS[0])
    modes=ttk.Frame(box)
    modes.pack(fill='x',pady=3)
    for label,var,items in [('计算方式',method,METHODS),('输入数据',kind,INPUTS)]:
        ttk.Label(modes,text=label).pack(side='left')
        ttk.Combobox(modes,textvariable=var,values=items,width=13,state='readonly').pack(side='left',padx=5)

    helptext=('一维可粘贴两列（MHz、数值），或按当前频率顺序输入一行或一列。' if rows==1 else
              '二维按 Y 行、X 列输入。首行填 0 和各 X 频率，每行首列填 Y 频率（MHz）。纯矩阵按当前阵列顺序。')
    ttk.Label(box,text=helptext).pack(anchor='w')
    manual={}
    note=ttk.Label(box)
    def hint():
        if manual:
            n=len(manual['points'])
            msg='当前阵列生效' if manual['axes']==axes else '频率已变，暂不使用'
            note.config(text=f'热力图有 {n} 处手动修正，{msg}。修改标定表或计算方式将清除手动修正。')
        else:note.config(text='预览可修改最终系数。标定表和手动修正随总配置保存。')
    def changed(*_):
        manual.clear()
        hint()
    sheet=Sheet(box,changed=changed)
    sheet.cv.configure(height=105)
    sheet.pack(fill='both',expand=True)
    note.pack(anchor='w')
    method.trace_add('write',changed)
    kind.trace_add('write',changed)
    def grid_data(source,values):
        x=[f/1e6 for f in source[0]]
        if rows==1:return list(zip(x,values[0]))
        return [[0,*x]]+[[y/1e6,*r] for y,r in zip(source[1],values)]
    def fill(source,values):
        sheet.set_data(grid_data(source,values))
        changed()
    def parse():
        sheet.commit()
        a=[r[:] for r in sheet.rows]
        source=axes
        def hz(f):return float(f)*1e6
        if rows==1:
            if a and a[0]==['frequency_MHz','calibration_fct']:a=a[1:]
            if len(a)>1 and all(len(r)==2 for r in a):
                source=[[hz(r[0]) for r in a]]
                a=[[r[1] for r in a]]
                if method.get()==METHODS[0] and len(source[0])==cols:
                    values={round(f,4):v for f,v in zip(source[0],a[0])}
                    if set(values)=={round(f,4) for f in axes[0]}:
                        source=axes
                        a=[[values[round(f,4)] for f in axes[0]]]
            elif len(a)==cols and all(len(r)==1 for r in a):a=[[r[0] for r in a]]
        elif len(a)>=3 and len(a[0])>=3 and float(a[0][0])==0:
            source=[list(map(hz,a[0][1:])),[hz(r[0]) for r in a[1:]]]
            a=[r[1:] for r in a[1:]]
        # Restore the exact AWG bin after the MHz text round trip.
        for i,axis in enumerate(source):
            bins={round(f,4):f for f in axes[i]}
            if source is not axes:source[i]=[bins.get(round(f,4),f) for f in axis]
        result=dict(axes=source,values=validate(a,source),method=method.get(),input=kind.get())
        if manual:result['manual']=manual.copy()
        return result
    def load():
        f=filedialog.askopenfilename(parent=top,filetypes=[('光强修正系数 CSV','*.csv')])
        if f:
            content=Path(f).read_text(encoding='utf-8-sig')
            a=split_cells(content)
            if a and a[0]==['frequency_MHz','calibration_fct']:a=a[1:]
            if rows==1 and len(a)==cols and all(len(r)==1 for r in a):a=[[r[0] for r in a]]
            if len(a)==rows and all(len(r)==cols for r in a):fill(axes,a)
            elif (rows==1 and len(a)>=2 and all(len(r)==2 for r in a)) or (rows>1 and len(a)>=3 and a[0][0]=='0'):
                sheet.set_data(a);changed()
            else:raise ValueError('请检查 CSV 行列数和频率表头')
    def export():
        data=resolve(parse(),axes)
        f=filedialog.asksaveasfilename(parent=top,defaultextension='.csv',filetypes=[('光强修正系数 CSV','*.csv')])
        if f:
            with open(f,'w',newline='',encoding='utf-8-sig') as stream:csv.writer(stream).writerows(data)
    def preview():
        source=parse()
        data=resolve(source,axes)
        base=resolve({k:v for k,v in source.items() if k!='manual'},axes)
        view=tk.Toplevel(top)
        view.title('系数热力图 · '+method.get())
        view.transient(top)
        ttk.Label(view,text='蓝色为低值，红色为高值。双击格子修改最终系数，点击“确认修改”后再在主窗口应用。',padding=8).pack(anchor='w')
        heat=Sheet(view,axes=axes)
        heat.cv.configure(width=min(view.winfo_screenwidth()-120,max(730,cols*103+122)),height=min(490,rows*39+37))
        heat.pack(fill='both',expand=True,padx=8)
        heat.set_data(data)
        def close():
            view.destroy()
            top.grab_set()
        def accept():
            if not heat.commit():return
            values=validate(heat.rows,axes)
            if method.get()==METHODS[0] and kind.get()==INPUTS[0]:
                fill(axes,values)
            else:
                changes=[[i,j,v] for i,row in enumerate(values) for j,v in enumerate(row) if v!=base[i][j]]
                manual.clear()
                if changes:manual.update(axes=axes,points=changes)
            use.set(True)
            hint()
            close()
        view.protocol('WM_DELETE_WINDOW',close)
        tools=ttk.Frame(view,padding=6)
        tools.pack(fill='x')
        ttk.Button(tools,text='还原计算值',command=lambda:heat.set_data(base)).pack(side='left')
        ttk.Button(tools,text='确认修改',command=accept).pack(side='right')
        ttk.Button(tools,text='取消',command=close).pack(side='right',padx=4)
        view.grab_set()
    def apply():
        tuning=params({k:v.get() for k,v in fields.items()})
        source=parse()
        if use.get():resolve(source,axes)
        win.tuning=tuning
        win.tables[str(ids)]=source
        win.correct.set(use.get())
        win.describe()
        top.destroy()
    def guard(fn):
        try:fn()
        except Exception as exc:messagebox.showerror('参数或系数无效',str(exc),parent=top)
    row=ttk.Frame(box)
    row.pack(fill='x',pady=4)
    def calibrate():
        from light_shift import iterate_shifts
        raw=resolve(parse(),axes)
        title='用本轮光移修正'
        detail='使用下表旧系数，含拟合、插值和手动修正。请确认上一轮已按这些系数均匀化。'
        if not use.get():detail+=' 当前未勾选系数修正。若上一轮未使用系数，请先全部置 1。'
        formula='新系数 = 旧系数 × 本轮光移绝对值，再将整表最小值归一化为 1。无需采集光强。'
        child=tk.Toplevel(top)
        child.title(title)
        child.transient(top)
        child.grab_set()
        ttk.Label(child,text=detail,wraplength=770,padding=6).pack(anchor='w')
        ttk.Label(child,text=formula+'\n请先扣除参考频率，整表使用相同单位。可从 Excel 粘贴一列或 Y 行 × X 列矩阵。',padding=6).pack(anchor='w')
        status=tk.StringVar(value='请按表中频率顺序填写光移，同一轮只修正一次。')
        class EntrySheet(Sheet):
            def put(self,data):
                if self.at[1]!=3 or any(len(r)!=1 for r in data):raise ValueError('请在光移列输入')
                super().put(data)
            def begin(self,char=None):
                if self.at[1]==3:super().begin(char)
            def paste(self):
                try:
                    a=split_cells(self.clipboard_get())
                    if len(a)==rows and all(len(r)==cols for r in a):a=[[v] for r in a for v in r]
                    if len(a)==rows*cols:self.select(0,3)
                    else:self.select(self.at[0],3)
                    self.put(a)
                except Exception as exc:status.set(str(exc))
        def values():
            a=[r[3] for r in data.rows]
            return iterate_shifts(raw,[a[j*cols:(j+1)*cols] for j in range(rows)],axes)
        def update():
            try:
                flat=[v for r in values() for v in r]
                status.set(f'系数范围 1 – {max(flat):.6g}。写入后可预览热力图，点击应用才生效。')
            except ValueError as exc:
                flat=['']*(rows*cols)
                status.set('请填齐全部光移，使用同号、有限、非零数值。')
            for r,v in zip(data.rows,flat):r[4]=f'{v:.9g}' if v!='' else ''
        data=EntrySheet(child,changed=update)
        data.headers=['X MHz','Y MHz','旧系数','本轮光移（输入）','新系数']
        data.cv.configure(width=805,height=min(435,child.winfo_screenheight()-385))
        data.pack(fill='both',expand=True,padx=6)
        data.set_data([[f'{x/1e6:.10g}',f'{axes[1][j]/1e6:.10g}' if rows>1 else '—',f'{raw[j][i]:.8g}','',''] for j in range(rows) for i,x in enumerate(axes[0])])
        data.select(0,3)
        data.cv.focus_set()
        ttk.Label(child,textvariable=status,padding=6).pack(anchor='w')
        def close():
            child.destroy()
            top.grab_set()
        def accept():
            try:
                if not data.commit():return
                now_ids,now_axes=win.selection()
                if now_ids!=ids or now_axes!=axes or resolve(parse(),axes)!=raw:
                    raise ValueError('频率、通道或旧系数已变化，请重新打开修正窗口')
                new=values()
            except Exception as exc:
                messagebox.showerror('请核对本轮测量',str(exc),parent=child)
                return
            method.set(METHODS[0])
            kind.set(INPUTS[0])
            fill(axes,new)
            use.set(True)
            note.config(text='已写入当前频点的逐点系数。请预览后点击应用，再运行均匀化。')
            close()
        child.protocol('WM_DELETE_WINDOW',close)
        bar=ttk.Frame(child,padding=5)
        bar.pack(fill='x')
        for label,fn in [('粘贴光移',data.paste),('写入系数表',accept),('取消',close)]:
            ttk.Button(bar,text=label,command=fn).pack(side='left',padx=4)
    ttk.Button(modes,text='用本轮光移修正…',command=lambda:guard(calibrate)).pack(side='left',padx=5)
    def reset():
        fill(axes,[[1]*cols for _ in range(rows)])
        kind.set(INPUTS[0])
        method.set(METHODS[0])
    for label,fn in [('全部置 1',reset),('导入系数 CSV',load),('预览系数',preview),('导出系数 CSV',export),('应用',apply),('取消',top.destroy)]:
        ttk.Button(row,text=label,command=lambda f=fn:guard(f)).pack(side='left',padx=2)
    if table:
        fill(table['axes'],table['values'])
        manual.update(table.get('manual',{}));hint()
    else:
        reset()
        use.set(False)
        note.config(text='尚未标定，当前显示全 1。请先载入或填写数据，勾选“按系数修正”后应用。')
