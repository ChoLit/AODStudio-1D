"""Published PyBSI frames only. No file I/O while the experiment runs."""
import csv
from collections import defaultdict
from datetime import datetime
from pathlib import Path

FIELDS=('时间','算法','移动库','占据','目标行(0基)','搬运映射(0基)','搬运增益%','自动降幅','执行CPU','最大MHz','合计MHz','原位数',
        '读取选点ms','合成ms','上传准备ms','DMAms','发布ms','总计ms')

def record(ext,bits,moves,spans,ms):
    from selection_compare import algorithm
    rows=getattr(ext,'audit',None)
    if rows is None or not ms:return
    pairs=sorted(moves.items())
    rows.append((datetime.now().isoformat(timespec='milliseconds'),algorithm(ext.opts),
        Path(ext.bank.path).name,bits,','.join(str(j) for i,j in pairs),
        ' '.join(f'{i}→{j}' for i,j in pairs),ext.drive,ext.opts.get('auto',False),
        getattr(ext,'cpu',None),max(spans,default=0),sum(spans),spans.count(0),*ms))

def summary(rows):
    # Compare only identical inputs. Repeated measurements are averaged per algorithm.
    groups=defaultdict(lambda:defaultdict(list))
    for r in rows:
        groups[r[2:5]+r[6:9]][r[1]].append(r)
    for key,by_algo in reversed(list(groups.items())):
        if len(by_algo)<2:continue
        for name,samples in by_algo.items():
            avg=lambda i:sum(x[i] for x in samples)/len(samples)
            yield (key[0],key[1],key[2],name,len(samples),*(f'{avg(i):.3f}' for i in [9,10,11,13,17]))

def show(page):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    rows=tuple(page.audit)
    if not rows:return page.record('暂无完整的 PyBSI 发布记录，请先完成重排列任务')
    win=tk.Toplevel(page)
    win.title('实机选点对比 · DMA 已发布，不表示已触发')
    def save():
        path=filedialog.asksaveasfilename(parent=win,defaultextension='.csv',filetypes=[('CSV','*.csv')])
        if path:
            try:
                with open(path,'w',newline='',encoding='utf-8-sig') as f:
                    writer=csv.writer(f)
                    writer.writerow(FIELDS)
                    # Preserve leading zeros and all 25 digits when opened in Excel.
                    writer.writerows((*r[:3],'bits:'+r[3],*r[4:]) for r in rows)
            except OSError as exc:messagebox.showerror('导出失败',str(exc),parent=win)
    ttk.Button(win,text=f'导出 {len(rows)} 条发布明细…',command=save).pack(anchor='e',padx=8,pady=5)
    note=ttk.Label(win,text='仅对比同库、占据、目标、增益和 CPU 相同的记录，各列为均值。行号从 0 开始。')
    note.pack(anchor='w',padx=8)
    cols=('移动库','占据','目标行','算法','次数','最大 MHz','合计 MHz','原位数','合成 ms','总计 ms')
    table=ttk.Treeview(win,columns=cols,show='headings',height=12)
    for label,w in zip(cols,[120,185,110,140,52,80,80,70,76,76]):
        table.heading(label,text=label)
        table.column(label,width=w,anchor='center')
    bar=ttk.Scrollbar(win,command=table.yview)
    bar.pack(side='right',fill='y')
    table.config(yscrollcommand=bar.set)
    table.pack(fill='both',expand=True)
    for values in summary(rows):table.insert('','end',values=values)
    if not table.get_children():note.config(text='暂无相同输入的多算法记录。切换算法后重复同一装载帧，或导出已有明细。')
