"""Array-specific numeric observations. Never put these in shared waveform caches."""
from datetime import datetime
import wave_files as wf


def best_record(job):
    i=job.best[1]
    row,objective,_=job.rows[i]
    return dict(background=job.opt.get('background','局部背景'),rms=row[1],raw=row[-1],mean=row[3],ms=row[6],
                corrected=bool(job.opt.get('coeff')),metric=job.opt.get('metric',''),radius=job.radius,
                measured_at=datetime.now().isoformat(timespec='seconds'),best_round=i,
                ids=job.ids,hz=job.axes,roi=job.area,points=job.best_points,
                coefficients=job.opt.get('coeff'),objective=objective,
                history=[r for r,_,_ in job.rows],reason=job.reason)


def output_identity(page):
    playing=getattr(page,'playing_editor',None)
    return getattr(page,'epoch',0),wf.key(playing) if playing else None


def remember_check(grid,area,metric,options,search):
    page=grid.win.page
    key=wf.key(grid.cfg)
    if grid.source not in ('模拟','图像文件'):
        epoch,actual=grid.output_at_capture
        if (epoch,actual)!=output_identity(page):
            return '输出在采集期间改变，未关联阵列'
        if actual and actual!=key:
            # Before backfill the editor may still contain the initial amplitudes.
            u=page.uniform_panel
            if not u.best or wf.key(u.best)!=actual or wf.key(u.snapshot)!=key:
                return '输出与编辑阵列不同，未关联阵列'
            key=actual
        if actual is None and getattr(page,'manager',None) and page.manager.app.player.running:
            return '当前输出无法核对，未关联阵列'
    else:
        actual=None
    data=grid.data
    result=dict(key=key,source=grid.source,verified=bool(actual),ids=grid.ids,
                hz=[axis for axis in grid.freq if axis],only_y=grid.only_y,
                roi=area,metric=metric,radius=int(options[0]),flags=list(options[1:]),
                search_radius=int(search),ms=grid.snapshot.get('ms'),frames=grid.frame[4],
                **{k:data[k] for k in ('measured_at','estimated_sites','avg','rms','cv','peak_error','points','raw')})
    if key!=wf.key(grid.cfg):
        u.best_check=result
        return '已关联待回填的最佳波形'
    page.check_record=result
    u=getattr(page,'uniform_panel',None)
    if u and u.best and wf.key(u.best)==key and u.snapshot==grid.cfg:
        u.best_check=result
    return '已关联当前阵列' if actual else '按编辑表关联，未核对输出'


def check_for(page,key):
    record=getattr(page,'check_record',None)
    if record and record['key']==key:return record


def current_coeff(profile,cfg,packet):
    if not profile:return None
    from uniform_settings import choose
    from light_shift import resolve
    try:
        ids=choose(cfg,*profile['axes'])
        table=profile['tables'].get(str(ids))
        if not table:return None
        hz=[packet[3][i] for i in ids]
        return dict(ids=ids,hz=hz,values=resolve(table,hz),enabled=profile['flags'][3])
    except (ValueError,KeyError,IndexError,TypeError,ArithmeticError):
        return None


def rows(item):
    yield ['记录','通道','频率1 MHz','频率2 MHz','像素 X','像素 Y','背景','扣背景光强','系数','修正后光强']
    for field,label in [('coefficients','编辑系数'),('check','光强检查'),('metrics','最佳轮')]:
        d=item.get(field)
        if not d or 'hz' not in d:continue
        hz=d['hz']
        axes=' / '.join('CH'+str(k) for k in d['ids'])
        for j,line in enumerate(d.get('points') or d.get('values',[])):
            for i,v in enumerate(line):
                row=[label,axes,hz[0][i]/1e6,hz[1][j]/1e6 if len(hz)>1 else '']
                if field=='coefficients':
                    yield row+['','','','',v,'']
                    continue
                x,y=v[:2]
                if field=='check':
                    tail=[v[2],d['raw'][j][i],'','']
                else:
                    c=d['coefficients']
                    tail=['',v[2],c[j][i] if c else 1,d['objective'][j][i]]
                yield row+[x+d['roi'][0],y+d['roi'][1]]+tail


def history(item):
    m=item.get('metrics') or {}
    if not m.get('history'):return
    columns=['轮次','目标 RMS %','最大偏差 %','目标均值','最低 %','最高 %','曝光 ms']
    for k in m['ids']:columns.extend([f'CH{k} 峰值 DAC',f'CH{k} RMS DAC',f'CH{k} PAPR dB'])
    yield columns+['原始 RMS %']
    yield from m['history']


def details(parent,item,description):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    import csv
    win=tk.Toplevel(parent)
    win.title(item['name']+' · 阵列详情')
    win.geometry('960x600')
    summary=[description]
    view=item.get('inspection')
    if view:
        cam=view.get('device')
        identity=f"{cam['vendor']} {cam['model']} / SN {cam['serial']}" if cam else '默认 PCO（未绑定）'
        o=view['options']
        summary.append(f"相机设置　{identity}　{o['bits']} bit　{o['ms']} ms　{'自动曝光' if view['auto'] else '手动曝光'}　{o['frames']} 帧　间隔 {o['interval']} ms")
        roi=view['roi']
        summary.append(f"光强检查　{o['source']}　ROI {' '.join(map(str,roi if roi[0]=='手动' else roi[:1]))}　寻峰 {view['search_radius']} px　测量半宽 {view['radius']} px")
    if item.get('uniform'):
        fields=item['uniform']['fields']
        summary.append(f"均匀化设置　{item['uniform'].get('background','局部背景')}　{item['uniform'].get('metric','方形积分')}　寻峰 {fields.get('search_radius',4)} px　测量半宽上限 {fields['radius']} px")
    c=item.get('coefficients')
    if c:summary.append('编辑系数　'+('已启用' if c['enabled'] else '未启用')+'，最佳轮另列当时实际使用的系数。')
    elif (item.get('uniform') or {}).get('tables'):summary.append('已保存系数设置，未记录当前频点的计算值。')
    else:summary.append('无编辑系数表')
    g=item.get('check')
    if g:
        summary.append(f"光强检查　{g['measured_at']}　{g['source']}　{g['metric']}　{g['ms']} ms　平均 {g['avg']:.6g}　原始 RMS {g['rms']:.3%}"+('' if g['verified'] else '　未核对输出')+('　含估算位置' if g['estimated_sites'] else ''))
    else:summary.append('无光强检查记录')
    m=item.get('metrics')
    if m:
        summary.append(f"均匀化　{m.get('measured_at','')}　最佳第 {m.get('best_round','—')} 轮　{m.get('background','局部背景')}　{m.get('metric','')}　{m['ms']} ms　半宽 {m.get('radius','—')} px　原始 RMS {m['raw']:.3f}%　目标 RMS {m['rms']:.3f}%　{m.get('reason','')}")
    else:summary.append('无均匀化记录')
    ttk.Label(win,text='\n'.join(summary),padding=10,wraplength=900).pack(anchor='w')
    book=ttk.Notebook(win)
    book.pack(fill='both',expand=True,padx=10,pady=8)
    def export(data):
        path=filedialog.asksaveasfilename(parent=win,defaultextension='.csv',filetypes=[('CSV','*.csv')])
        if path:
            try:
                with open(path,'w',encoding='utf-8-sig',newline='') as f:csv.writer(f).writerows(data)
            except OSError as exc:messagebox.showerror('导出失败',str(exc),parent=win)
    for title,source in [('逐点记录',rows),('均匀化迭代',history)]:
        data=list(source(item))
        if len(data)<2:continue
        frame=ttk.Frame(book)
        book.add(frame,text=title)
        frame.columnconfigure(0,weight=1);frame.rowconfigure(0,weight=1)
        tree=ttk.Treeview(frame,columns=data[0],show='headings')
        for col in data[0]:
            tree.heading(col,text=col);tree.column(col,width=108,stretch=False)
        for row in data[1:]:
            tree.insert('','end',values=[f'{v:.10g}' if isinstance(v,float) else v for v in row])
        tree.grid(row=0,column=0,sticky='nsew')
        for axis,r,k in [('y',0,1),('x',1,0)]:
            bar=ttk.Scrollbar(frame,orient='vertical' if axis=='y' else 'horizontal',command=getattr(tree,axis+'view'))
            tree.configure(**{axis+'scrollcommand':bar.set})
            bar.grid(row=r,column=k,sticky='ns' if axis=='y' else 'ew')
        ttk.Button(frame,text='导出本页 CSV',command=lambda d=data:export(d)).grid(row=2,column=0,sticky='e',pady=5)
