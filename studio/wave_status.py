"""Read-only views of editor data and the packet confirmed by the replay driver."""
import tkinter as tk
from tkinter import ttk
import zlib

def channels(mask):
    return ','.join(f'CH{i}' for i in range(4) if mask>>i&1) or '无通道'

def crc(packet):
    data=packet[0]
    if not hasattr(data,'wave_crc'):data.wave_crc=zlib.crc32(data)
    return data.wave_crc

def header(packet):
    data,mask,ranges,_=packet
    return (data.rate,len(data)//len(data.order),data.order,mask,tuple(ranges))

def compare(a,b):
    for key,l,r in zip(('采样率','循环点数','交织','通道','量程'),header(a),header(b)):
        if l!=r:return key+'不同'
    if a[0] is not b[0] and crc(a)!=crc(b):return '数字样本不同'
    return '波形一致'

def brief(packet):
    rate,count,order,mask,spans=header(packet)
    return f'{channels(mask)}  {1000*count/rate:g} ms'

def details(packet):
    rate,count,order,mask,spans=header(packet)
    return (f'{rate/1e6:g} MS/s   {count:,} 点/路   交织 {order}   CRC32 {crc(packet):08X}\n'
            +'   '.join(f'CH{i} ±{spans[i]} mV' for i in range(4) if mask>>i&1))

def packet_rows(packet):
    data,mask,ranges,hz=packet
    if hasattr(data,'pattern'):
        for ch in (0,1):
            yield (ch,1),(f'{min(hz[ch])/1e6:.4f}–{max(hz[ch])/1e6:.4f}',str(int(data.pattern['peak'][ch])),'逐行','图案 · 峰值 DAC')
    elif hasattr(data,'tone_rows'):
        for i,tones in enumerate(data.tone_rows):
            for j,(f,amp,phase) in enumerate(tones,1):
                yield (i,j),(f'{f/1e6:.12g}',f'{amp:.10g}',f'{phase:.10g}','正弦')
    elif hasattr(data,'quick_rows'):
        for i,row in enumerate(data.quick_rows):
            if not row.enabled:continue
            extra=f'{row.wave}  偏置 {row.offset:g} mV'
            if row.wave=='方波':extra+=f'  {row.duty:g}%'
            if row.wave=='脉冲':extra+=f'  {row.width_ns:g} ns'
            yield (i,1),(f'{hz[i]/1e6:.12g}',f'{row.pp:g}',f'{row.deg:g}',extra)

def editor_rows(app,quick):
    if quick:
        for i,vs in enumerate(app.fields):
            if not vs[0].get():continue
            _,shape,hz,amp,offset,deg,duty,ns=[v.get() for v in vs]
            try:freq=f'{float(hz)/1e6:.12g}'
            except ValueError:freq='未定'
            yield (i,1),(freq,amp,deg,f'{shape}  偏置 {offset} mV')
    else:
        for i,e in enumerate(app.arr.editors):
            if not app.arr.active[i].get():continue
            for j,(f,amp,phase) in enumerate(e.raw(),1):
                try:amp=f'{float(amp)*float(e.gain.get())/100:.10g}'
                except ValueError:amp='未定'
                yield (i,j),(f,amp,phase,'正弦')

class WaveStatus(ttk.Frame):
    def __init__(self,parent,app):
        super().__init__(parent)
        self.app=app
        self.window=None
        self.shown=None
        self.verify=None
        self.columnconfigure((0,1),weight=1,uniform='side')
        self.edit=ttk.Label(self)
        self.playing=ttk.Label(self)
        self.state=ttk.Label(self,width=21,anchor='center')
        self.edit.grid(row=0,column=0,sticky='w')
        self.playing.grid(row=0,column=1,sticky='w')
        self.state.grid(row=0,column=2,padx=4)
        ttk.Button(self,text='对比详情…',command=self.open).grid(row=0,column=3)
        self.pack(fill='x',padx=10,pady=2)
        self.after(100,self.tick)

    def tick(self):
        try:self.refresh()
        finally:self.after(200,self.tick)

    def refresh(self):
        a=self.app
        p=a.player
        quick=a.book.select()==str(a.quick)
        pattern=a.book.select()==str(a.pattern)
        edit=a.pattern.packet if pattern else a.arr.packet
        if quick:edit=a.preview if a.timer is None else None
        kind='图案扫描' if pattern else '快速测试' if quick else '静态阵列'
        desc=brief(edit) if edit else '待生成' if not quick else '待更新或参数无效'
        self.edit.config(text=f'编辑  ·  {kind}   {desc}'+('  已生成' if edit else ''))
        active=p.confirmed
        live=active[0] if active and p.running else None
        source=''
        color='#505050'
        if live:
            source='自检限时' if active[1] else '图案扫描' if hasattr(live[0],'pattern') else '快速测试' if hasattr(live[0],'quick_rows') else '静态阵列'
            if a.uniform.job and a.uniform.job.live:source='均匀化迭代'
            elif not a.busy and a.current_source.startswith('阵列均匀化'):source='均匀化最佳'
            if getattr(getattr(a,'move',None),'active',False):source='一维重排列 · '+a.move.phase
            board=source+'   '+brief(live)
            color='#9a4700'
            if self.verify is False and not a.busy:
                board='状态未确认 · '+source
                msg='请核查板卡'
                color='#a00000'
            elif a.busy:msg='任务进行中'
            elif quick!=hasattr(live[0],'quick_rows') or pattern!=hasattr(live[0],'pattern'):msg='编辑来源不同'
            elif source=='均匀化最佳' and a.uniform.best and not a.uniform.apply.instate(['disabled']) and not edit:msg='最佳波形未回填'
            elif not edit:msg='待生成后核对'
            else:
                msg=compare(edit,live)
                if msg=='波形一致':color='#006637'
                elif source=='均匀化最佳' and a.uniform.best and not a.uniform.apply.instate(['disabled']):msg='最佳波形未回填'
        elif p.shutdown_error:
            board='关断未确认'
            msg='请核查板卡'
            color='#a00000'
        elif a.busy:
            board='任务中 · 暂无确认播放'
            msg='等待确认'
        elif self.verify is False and p.connected:
            board='状态未确认'
            msg='请核查板卡'
            color='#a00000'
        else:
            board='未播放' if p.connected else '未连接'
            msg='未上传播放' if edit else '—'
        self.playing.config(text='板卡  ·  '+board)
        self.state.config(text=msg,foreground=color)
        if self.window and self.window.winfo_exists():
            key=(quick,pattern,a.pattern.revision,id(edit),id(active),board,msg,a.arr.revision,a.quick_revision)
            if key!=self.shown:
                self.render(quick,edit,live,board,msg,pattern,kind)
                self.shown=key

    def open(self):
        if self.window and self.window.winfo_exists():
            self.window.lift()
            return
        top=self.window=tk.Toplevel(self)
        top.title('波形对比 · 只读')
        top.geometry('1080x490')
        top.minsize(720,300)
        top.bind('<Escape>',lambda e:self.app.stop())
        self.shown=None
        self.title=ttk.Label(top,padding=8)
        self.title.pack(anchor='w')
        panels=ttk.Panedwindow(top,orient='horizontal')
        panels.pack(fill='both',expand=True,padx=8)
        self.tables=[]
        for side in ('编辑表','板卡播放'):
            f=ttk.LabelFrame(panels,text=side,padding=5)
            panels.add(f,weight=1)
            meta=ttk.Label(f)
            meta.pack(anchor='w')
            t=ttk.Treeview(f,show='headings',columns=('id','f','amp','phase','shape'))
            for k,name,w in zip(t['columns'],('通道 / 行','MHz','振幅','初相','波形 / 参数'),(68,98,80,80,145)):
                t.heading(k,text=name)
                t.column(k,width=w,minwidth=40,anchor='center')
            t.tag_configure('different',background='#fff0ce')
            sb=ttk.Scrollbar(f,orient='vertical',command=t.yview)
            t.configure(yscrollcommand=sb.set)
            sb.pack(side='right',fill='y')
            t.pack(fill='both',expand=True)
            self.tables.append((meta,t))
        ttk.Label(top,padding=8,text='黄色表示该行参数不同。静态振幅含总增益（DAC），初相 rad。快速测试为 mVpp、°。播放参数来自已确认启动的上传数据，模拟输出需仪器测量。').pack(anchor='w')
        self.refresh()

    def render(self,quick,edit,live,board,msg,pattern,kind):
        self.title.config(text=f'{kind}   /   {board}     {msg}')
        left=dict(packet_rows(edit) if edit else [] if pattern else editor_rows(self.app,quick))
        right=dict(packet_rows(live)) if live else {}
        for (meta,t),data,other,pkt,empty in zip(self.tables,(left,right),(right,left),(edit,live),
                ('输入值 · 未生成，频率尚未量化','无已确认的播放参数')):
            meta.config(text=details(pkt) if pkt else empty+'\n')
            t.delete(*t.get_children())
            for key,row in data.items():
                i,j=key
                tag=('different',) if live and other.get(key)!=row else ()
                t.insert('','end',values=(f'CH{i} / {j}',*row),tags=tag)
