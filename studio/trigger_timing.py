"""Offline timing model of the external-trigger C sequence. All durations in samples."""
import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

@dataclass(frozen=True)
class Edge:
    number:int
    label:str
    wait:int
    motion:int|None
    hold:int
    period:int
    frames:int
    lead:int
    sweep:int
    recover:int
    step:int
    next_step:int
    @property
    def pad(self):return self.frames-self.lead-self.sweep-self.recover
    @property
    def bound(self):return self.period+self.frames
    @property
    def path(self):
        return f'{self.step} → '+(f'{self.step+1} → ' if self.motion is not None else '')+str(self.next_step)

def build(bank,route=None):
    jump=bool(route and route.direct=="jump")
    s=bank.spec
    rate=s['rate']
    g,m,r=s['steps']
    frames=g+m+r+(-(g+m+r)%bank.cycle)
    edges=[Edge(1,'重排列',0,1,0,s['period'],frames,g,m,r,0,2 if route else 0)]
    if route:
        if route.bank is not bank:raise ValueError('路线与重排列库不匹配')
        segs={x.index:x for x in route.segments}
        legs=route.legs
        if not legs:raise ValueError('定向路线为空')
        hold=0
        def cycle(i):return segs[i].frames if i else s['period']
        for i,leg in enumerate(legs,1):
            seg=segs[leg.move]
            gate=seg.trace[2]
            edges.append(Edge(i+1,leg.label,hold,leg.move,leg.hold,cycle(hold),seg.frames,
                              gate,seg.sweep,gate,2*i,2*i+2 if leg.hold else 0))
            hold=leg.hold
        if jump:
            edges.append(Edge(len(edges)+1,'直接切回初态',hold,None,0,cycle(hold),0,0,0,0,2*len(edges),0))
    if any(e.pad<0 or e.period<=0 for e in edges) or edges[-1].next_step:
        raise ValueError('段长度或返程配置异常')
    return rate,edges

def fmt(frames,rate):
    return f'{frames*1000000/rate:.6f}'.rstrip('0').rstrip('.')

def assess(edge,interval,last=False):
    if last:return '本轮结束'
    if interval is None:return '外部控制'
    if interval<=edge.frames:return '无余量或过早'
    if interval<=edge.bound:return '可能过早'
    return '有理论余量'

def write_csv(path,rate,edges,interval):
    with open(path,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['EXT0沿','动作','STEP路径','等待逻辑段','移动逻辑段','保持逻辑段','采样率_Hz','移动段点数',
                    '等待周期_us','前沿_us','扫频_us','后沿_us','补齐_us','播放_us','含一周期等待_us','假设沿间隔_us','下一沿评估'])
        for e in edges:
            w.writerow([e.number,e.label,e.path,e.wait,e.motion,e.hold,rate,e.frames,
                        *(fmt(v,rate) for v in (e.period,e.lead,e.sweep,e.recover,e.pad,e.frames,e.bound)),
                        '' if interval is None else fmt(interval,rate),assess(e,interval,e==edges[-1])])

def open_dialog(page):
    app=page.app
    m=app.move
    try:
        if app.closing or m.working or app.directed.working:
            raise ValueError('请等待波形计算完成后再预览编辑中的时序')
        if not m.bank or m.spec()!=m.bank.spec:raise ValueError('请先在一维重排列设置中预计算或复用匹配的移动库')
        route=app.directed.current()
        from directed import return_label
        if route and not getattr(route,'whole',False):
            from directed import goals
            if tuple(route.start)!=goals(m.bank,{k:v.get() for k,v in m.vars.items()},m.target_key()):
                raise ValueError('目标已变化，请重新预计算定向路线')
        rate,edges=build(m.bank,route)
        mode='普通重排' if not route else return_label(route.direct)
        return Preview(app.root,rate,edges,mode)
    except ValueError as exc:app.tell(str(exc),True)

class Preview:
    def __init__(self,root,rate,edges,mode):
        self.rate,self.edges=rate,edges
        self.interval=None
        self.top=t=tk.Toplevel(root)
        t.title('实验触发时序 · 离线预览')
        t.transient(root);t.grab_set()
        t.bind('<Escape>',lambda e:t.destroy())
        def row():
            b=ttk.Frame(t);b.pack(fill='x',padx=12,pady=4);return b
        b=row()
        ttk.Label(b,text=f'{mode}    /    每轮 {len(edges)} 个 EXT0 上升沿    /    {rate/1e6:g} MS/s    /    移动段合计 {fmt(sum(e.frames for e in edges),rate)} µs（不含等待）',foreground='#135575').pack(side='left')
        ttk.Button(b,text='导出 CSV…',command=self.export).pack(side='right')
        ttk.Label(row(),text='初态成像  →  写入 25 位占据  →  X0 拉高  →  等待本轮 DMA 发布  →  X0 回低  →  第 1 个 EXT0 上升沿').pack(side='left')
        b=row()
        ttk.Label(b,text='假设相邻 EXT0 等间隔（µs）').pack(side='left')
        self.entry=ttk.Entry(b,width=12);self.entry.pack(side='left',padx=5)
        self.entry.bind('<Return>',self.evaluate)
        ttk.Button(b,text='核对间隔',command=self.evaluate).pack(side='left')
        ttk.Button(b,text='清除',command=self.clear).pack(side='left',padx=4)
        self.result=ttk.Label(b);self.result.pack(side='left',padx=6)
        b=row()
        titles=['沿','动作','STEP 路径','等待 → 移动 → 保持','等待周期 µs','扫频 µs','播放 µs','周期＋播放 µs','下一沿']
        widths=[44,132,128,160,98,80,80,114,112]
        self.tree=tr=ttk.Treeview(b,columns=titles,show='headings',height=min(7,len(edges)),selectmode='browse')
        for title,w in zip(titles,widths):
            tr.heading(title,text=title);tr.column(title,width=w,anchor='center',stretch=True)
        tr.tag_configure('risk',foreground='#a24218',background='#fff2dc')
        bar=ttk.Scrollbar(b,orient='vertical',command=tr.yview);bar.pack(side='right',fill='y')
        tr.configure(yscrollcommand=bar.set);tr.pack(fill='x',expand=True)
        for e in edges:
            motion='—' if e.motion is None else f'S{e.motion}'
            tr.insert('','end',iid=str(e.number),values=(e.number,e.label,e.path,f'S{e.wait} → {motion} → S{e.hold}',
                        *(fmt(v,rate) for v in (e.period,e.sweep,e.frames,e.bound)),''))
        tr.selection_set('1');tr.focus('1')
        tr.bind('<<TreeviewSelect>>',self.draw)
        b=row()
        self.title=ttk.Label(b,foreground='#115875');self.title.pack(side='left')
        self.delay=tk.IntVar(value=50)
        tk.Scale(b,from_=0,to=100,resolution=1,variable=self.delay,orient='horizontal',showvalue=False,
                 length=200,command=self.draw).pack(side='right')
        ttk.Label(b,text='模拟剩余周期  0 ~ 100%').pack(side='right')
        self.cv=tk.Canvas(t,width=980,height=210,highlightthickness=0,bg='#0d1c30')
        self.cv.pack(fill='x',padx=12,pady=3)
        self.cv.bind('<Configure>',self.draw)
        self.detail=ttk.Label(row());self.detail.pack(side='left')
        ttk.Label(row(),text='点击任一行查看该沿。S 为导航逻辑段。首沿以本轮就绪为前提，下一沿应在进入保持后发送。相机曝光由外部设备控制。').pack(side='left')
        ttk.Label(row(),text='按段边界切换估算，等待按 0 至一个循环周期建模，不含硬件触发延迟、重触发要求及抖动。预览不发送信号，不修改实验参数。',foreground='#80521b').pack(side='left')
        self.evaluate()
    def clear(self):
        self.entry.delete(0,'end')
        self.evaluate()
    def evaluate(self,event=None):
        raw=self.entry.get().strip()
        try:
            v=Decimal(raw) if raw else None
            if v is not None and (not v.is_finite() or not Decimal("0.000001")<=v<=Decimal('1e12')):raise ValueError()
        except (InvalidOperation,ValueError):
            self.result.config(text='请输入 0.000001 至 10¹² µs',foreground='#aa3917')
            return False
        self.interval=None if v is None else v*self.rate/1000000
        risks=0
        for e in self.edges:
            risk=e!=self.edges[-1] and self.interval is not None and self.interval<=e.bound
            risks+=risk
            self.tree.set(str(e.number),'下一沿',assess(e,self.interval,e==self.edges[-1]))
            self.tree.item(str(e.number),tags=('risk',) if risk else ())
        if len(self.edges)==1:msg='本轮仅一沿，下一轮需重新装载'
        elif v is None:msg='留空表示各保持段由外部独立控制'
        elif risks:msg=f'{risks} 处可能过早，详见标色行'
        else:msg='各沿间隔均有理论余量，实机仍需留裕量'
        self.result.config(text=msg,foreground='#aa3917' if risks else '#0b6c62')
        self.draw()
        return True
    def export(self):
        if not self.evaluate():return
        path=filedialog.asksaveasfilename(parent=self.top,defaultextension='.csv',filetypes=[('CSV','*.csv')])
        if path:
            try:write_csv(path,self.rate,self.edges,self.interval)
            except OSError as exc:messagebox.showerror('导出失败',str(exc),parent=self.top)
    def draw(self,*args):
        sel=self.tree.selection()
        if not sel:return
        e=self.edges[int(sel[0])-1]
        cv=self.cv;cv.delete('all')
        us=lambda x:fmt(x,self.rate)
        delay=round(e.period*self.delay.get()/100)
        end=delay+e.frames
        last=e==self.edges[-1]
        gap=None if last or self.interval is None else float(self.interval)
        self.title.config(text=f'第 {e.number} 沿 · {e.label}    模拟等待 {us(delay)} µs（{self.delay.get()}%）   进入 S{e.hold} 保持  +{us(end)} µs')
        right=max(900,cv.winfo_width())-35
        left=112
        limit=e.bound*1.18
        def x(t):return left+(right-left)*t/limit
        def txt(px,y,value,color='#c7dae8',anchor='w'):
            cv.create_text(px,y,text=value,fill=color,anchor=anchor,font=('Microsoft YaHei UI',9))
        def block(start,stop,label,color):
            if stop<=start:return
            a,b=x(start),x(stop)
            cv.create_rectangle(a,79,b,115,fill=color,outline='')
            if b-a>len(label)*15+8:txt((a+b)/2,97,label,'white','center')
        for i in range(6):
            t=i*limit/5
            cv.create_line(x(t),27,x(t),156,fill='#2c4054')
            txt(x(t),167,f'{t*1e6/self.rate:.5g}',anchor='center')
        txt(12,39,'EXT0 ↑');txt(12,96,'AWG');txt(12,140,'保持窗口');txt(12,167,'相对时间 µs')
        cv.create_line(left-18,50,left,50,left,26,left+18,26,left+18,50,right,50,fill='#60c9ff',width=2)
        txt(left,12,f'第 {e.number} 沿  ·  0 µs','#6ad3ff')
        block(0,delay,f'等 S{e.wait} 周期结束','#475b77')
        cursor=delay
        for length,label,color in [(e.lead,'前沿','#976135'),(e.sweep,'扫频','#126eaa'),(e.recover,'后沿','#976135'),(e.pad,'补齐','#59528b')]:
            block(cursor,cursor+length,label,color);cursor+=length
        block(end,limit,f'保持 S{e.hold}','#157266')
        cv.create_line(x(end),119,x(end),148,fill='#62ebbd',width=2)
        cv.create_line(x(end),139,right,139,arrow='last',width=2,fill='#62ebbd')
        if gap is not None:
            color='#ffa977' if gap<=e.bound else '#78e2cc'
            mark=x(min(gap,limit))
            cv.create_line(mark,24,mark,152,fill=color,width=2,dash=(5,3))
            txt(mark,65,f'假设下一沿 +{us(self.interval)} µs'+(' → 图外' if gap>limit else ''),color,
                'e' if mark>right-210 else 'w')
        elif last:txt(right,65,'回到初态 · 等待下一轮装载','#76e1bf','e')
        else:txt(right,65,'等待下一沿，保持时间不固定','#76e1bf','e')
        for i,(label,color) in enumerate([('等段边界','#70829c'),('前后沿','#cf884d'),('扫频','#238ac8'),('补齐','#8d80d6'),('保持','#2da38b')]):
            a=left+113*i
            cv.create_rectangle(a,188,a+12,199,fill=color,outline='')
            txt(a+18,193,label)
        txt(right,193,'图中脉冲宽度仅示意','#91aabd','e')
        msg=(f'S{e.motion} 共 {e.frames:,} 点/路    前沿 {us(e.lead)}  +  扫频 {us(e.sweep)}  +  后沿 {us(e.recover)}  +  补齐 {us(e.pad)}  =  {us(e.frames)} µs'
             if e.motion is not None else '本沿直接切回 S0，无扫频段，输出可能跳变。仍需等待当前保持段边界。')
        self.detail.config(text=msg)
