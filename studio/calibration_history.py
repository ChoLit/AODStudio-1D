"""Track confirmed uploads independently of edits to the static waveform."""
from datetime import datetime
from tkinter import ttk,filedialog
import tkinter as tk
from plot_view import Plot,Series,Raster,Heat
from pathlib import Path
import json
from diagnostics import log
from plot_scale import axes

def mark(page,row,state):
    row['state']=state
    row['events'].append([datetime.now().isoformat(timespec='seconds'),state])
    log.info('CALIBRATION #%d %s CV=%.6f',row['id'],state,row['cv'])
    win=getattr(page,'camera',None)
    if win and win.winfo_exists() and hasattr(win,'history'):win.history.refresh()

def uploaded(page,editor):
    page.playing_editor=editor
    for row in reversed(getattr(page,'measurements',[])):
        if row['state']=='已回填，待上传' and row.get('applied')==editor:
            mark(page,row,'已上传，待复测')
            break

class History(ttk.Frame):
    def __init__(self,book,page):
        super().__init__(book)
        self.page=page
        if not hasattr(page,'measurements'):page.measurements=[]
        self.rows=page.measurements
        bar=ttk.Frame(self);bar.pack(fill='x')
        self.summary=ttk.Label(bar,text='尚无分析记录。每次采集后分析，上传后需重新拍摄。')
        self.summary.pack(side='left')
        ttk.Button(bar,text='导出全部记录',command=self.save).pack(side='right')
        cols=('编号','时间','通道','来源','点数','相机 CV','目标 CV','进度')
        self.tree=ttk.Treeview(self,show='headings',columns=cols,height=5)
        for k,n in zip(cols,(38,70,45,66,38,75,75,130)):
            self.tree.heading(k,text=k)
            self.tree.column(k,width=n,anchor='center')
        self.tree.pack(side='left',fill='both',expand=True)
        scr=ttk.Scrollbar(self,command=self.tree.yview)
        self.tree.config(yscrollcommand=scr.set);scr.pack(side='left',fill='y')
        self.chart=Plot(self,width=365,height=145,bg='white',highlightthickness=0)
        self.chart.pack(side='left',fill='both',expand=True)
        self.curve=Plot(self,width=225,height=145,bg='white',highlightthickness=0)
        self.curve.pack(side='left',fill='both',expand=True)
        self.chart.config(width=215)
        self.curve.bind('<Configure>',self.draw)
        self.tree.bind('<<TreeviewSelect>>',self.draw)
        self.chart.bind('<Configure>',self.draw)
        self.refresh()
    def add(self,result,editor):
        d=result['settings']
        row=dict(result,id=len(self.rows)+1,time=datetime.now().strftime('%H:%M:%S'),events=[])
        prev=None
        if 'iteration' in row:
            if row['iteration']>1:row['previous']=self.rows[-1]['id']
            self.rows.append(row)
            mark(self.page,row,f"第 {row['iteration']} 轮 · {row['mode']}")
            return row
        if d['source'] in ('PCO pixelfly USB','自定义') and editor==row['original']:
            for r in reversed(self.rows):
                if r['state']=='已上传，待复测' and r.get('applied')==editor and all(
                    d.get(k)==r['settings'].get(k) for k in ('source','channel','method','radius','legacy','bits','ms')):
                    prev=r;break
        if prev:
            row['previous']=prev['id']
            mark(self.page,prev,f'已复测 → #{row["id"]}')
        self.rows.append(row)
        mark(self.page,row,'模拟预览' if d['source']=='模拟' else '已分析，待回填')
        return row
    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        for row in self.rows:
            d=row['settings']
            self.tree.insert('','end',iid=str(row['id']),values=(row['id'],row['time'],d['channel'],d['source'].split()[0],len(row['values']),f"{row['raw_cv']:.2%}",f"{row['cv']:.2%}",row['state']))
        if self.rows:
            key=str(len(self.rows));self.tree.selection_set(key);self.tree.see(key);self.draw()
    def draw(self,*_):
        sel=self.tree.selection()
        if not sel:return
        row=self.rows[int(sel[0])-1];chain=[row]
        while 'previous' in chain[-1]:chain.append(self.rows[chain[-1]['previous']-1])
        chain.reverse()
        desc=' → '.join(f"{r['cv']:.2%}" for r in chain[-5:])
        self.summary.config(text=f"#{row['id']}   {row['state']}    目标不均匀度 {desc}")
        plot=self.curve;plot.delete('all')
        W,H=plot.winfo_width(),plot.winfo_height()
        ratios=[r['cv'] for r in chain]
        if W<100 or H<80:return
        end=max(2,len(chain))
        ix=lambda n:sorted({1,n,(n+1)//2}) if n>1 else [1]
        X,Y=axes(plot,(44,25,W-14,H-35),(1,end),(0,max(.01,max(ratios)*108)),'不均匀度 (%) / 轮次',labels=ix(len(chain)))
        plot.attach((44,25,W-14,H-35),Series('轮次 / 不均匀度 (%)',len(ratios),1,lambda i:ratios[i]*100,'%',1,
            limits=(0,end-1),second=lambda i:min(ratios[:i+1])*100),(0,max(.01,max(ratios)*108)))
        for best,color in [(False,'#1868be'),(True,'#be531a')]:
            pts=[]
            low=1e99
            for j,cv in enumerate(ratios):
                low=min(low,cv)
                x=X(j+1)
                y=Y((low if best else cv)*100)
                pts.extend([x,y])
                plot.create_oval(x-2,y-2,x+2,y+2,fill=color,outline='')
            if len(pts)>2:plot.create_line(*pts,fill=color,width=2,dash=(4,2) if best else ())
        plot.create_text(W/2,H-10,text=f'蓝 实测  橙 最优 {min(ratios):.2%}',font=('Segoe UI',8))
        c=self.chart;c.delete('all')
        w=c.winfo_width();h=c.winfo_height()
        if w<50 or h<30:return
        level=[v[4] for v in row['values']]
        avg=sum(level)/len(level)
        X,Y=axes(c,(52,25,w-12,h-24),(.5,len(level)+.5),(0,max(level)*1.06),'光强 (a.u.) / 频点编号',labels=ix(len(level)))
        c.attach((52,25,w-12,h-24),Series('频点编号 / 光强',len(level),1,level.__getitem__,'a.u.',1,
            limits=(-.5,len(level)-.5),bars=True),(0,max(level)*1.06))
        for i,v in enumerate(level,1):
            c.create_rectangle(X(i-.42),Y(0),X(i+.42),Y(v),fill='#287983' if v>=avg else '#678cb9',outline='')
        c.create_line(X(.5),Y(avg),X(len(level)+.5),Y(avg),fill='#bb4c19',dash=(4,2))
    def save(self):
        f=filedialog.asksaveasfilename(parent=self,defaultextension='.json',filetypes=[('迭代记录','*.json')])
        if f:
            try:Path(f).write_text(json.dumps(self.rows,ensure_ascii=False,indent=2),encoding='utf8')
            except OSError as e:self.summary.config(text=str(e))

