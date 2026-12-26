from plot_scale import axes as plot_axes
from tkinter import ttk, messagebox, filedialog
import tkinter as tk
import wave_files,os
from plot_view import Plot,Series,Raster,Heat
from datetime import datetime
from array_wave import dac_limit,LENS,FS,build,export,lib
from pathlib import Path
import ctypes as c
import math, zlib, json
from tone_editor import ToneEditor
from trap_feedback import project_calibration
from diagnostics import log

lib.spectrum.argtypes=[c.c_void_p,c.c_int,c.POINTER(c.c_double),c.c_int,c.c_int]

CONFIG_DIR=Path(__file__).resolve().with_name("configs")

class StaticPage(ttk.Frame):
    def __init__(self,parent):
        super().__init__(parent,padding=8)
        self.packet=self.meta=None
        self.calibration_state=project_calibration()
        self.length=tk.StringVar(value='1.024 ms')
        from viewport import Viewport
        self.controls=Viewport(self)
        body=self.controls.body
        bar=ttk.Frame(body);bar.pack(fill='x')
        ttk.Label(bar,text='   循环长度').pack(side='left')
        ttk.Combobox(bar,textvariable=self.length,values=list(LENS),width=11,state='readonly').pack(side='left',padx=4)
        for title,fn in [('生成静态数据',self.make),('保存阵列',lambda:self.manager.save()),('另存为…',lambda:self.manager.save(True)),('阵列管理 · 导入导出',lambda:self.master.select(self.manager))]:
            ttk.Button(bar,text=title,command=fn).pack(side='left',padx=3)
        self.array_name=tk.StringVar()
        self.managed_id=None
        self.metrics=None
        ttk.Label(bar,text='阵列名').pack(side='left',padx=(8,3))
        ttk.Entry(bar,width=16,textvariable=self.array_name).pack(side='left')
        bar=ttk.Frame(body);bar.pack(fill='x',pady=4)
        ttk.Label(bar,text='启用输出').pack(side='left')
        self.active=[tk.BooleanVar(value=i<2) for i in range(4)]
        self.output_boxes=[]
        for i,v in enumerate(self.active):
            box=ttk.Checkbutton(bar,text=f'CH{i}',variable=v)
            box.pack(side='left',padx=5)
            self.output_boxes.append(box)
            v.trace_add('write',self.invalidate)
        self.storage=ttk.Label(bar)
        self.storage.pack(side='left',padx=6)
        ttk.Label(body,text='导入总配置或编辑频点 → 勾选输出通道 → 生成到内存 → 预览或上传。手动保存才加入当前方案。悬停读数，滚轮放大。均匀化后请先回填再导出总配置。').pack(anchor='w')
        self.book=ttk.Notebook(body)
        self.book.pack(fill='both',expand=True)
        self.editors=[ToneEditor(self.book,i,self) for i in range(4)]
        for i,e in enumerate(self.editors):self.book.add(e,text=f'    CH{i}    ')
        self.info=ttk.Label(body)
        self.info.pack(anchor='w',pady=2)
        bar=ttk.Frame(self);bar.pack(side='bottom',before=self.controls,fill='x',pady=3)
        self.preview=tk.BooleanVar(value=False)
        ttk.Checkbutton(bar,text='波形预览',variable=self.preview,command=self.show).pack(side='left')
        self.axis=tk.StringVar(value='CH0')
        for x in ['CH0','CH1','CH2','CH3']:ttk.Radiobutton(bar,text=x,value=x,variable=self.axis,command=self.show).pack(side='left',padx=5)
        ttk.Label(bar,text='时域前 1 µs    /    FFT 524288 点（短记录循环补齐），Hann 窗').pack(side='left',padx=12)
        self.canvas=Plot(self,bg='white',height=182,highlightthickness=1,highlightbackground='#aaa')
        self.canvas.bind('<Configure>',self.draw)
        self.length.trace_add('write',self.regrid)
        for e in self.editors:
            e.center.set('100')
            e.steps.set('996')
            e.replace([('100','32767','0')])
        self.invalidate()
    def regrid(self,*_):
        for e in self.editors:
            e.loading=True
            e.snap();e.update_interval()
            for j in range(len(e.rows)):e.actual(j)
            e.loading=False
        self.invalidate()
    def invalidate(self,*_):
        self.revision=getattr(self,'revision',0)+1
        from generator import frames,LAYOUTS
        mask=sum(1<<k for k,v in enumerate(self.active) if v.get())
        actual=self.layout() or (mask if mask in LAYOUTS else 15)
        n=frames(LENS[self.length.get()],self.rate_hz())
        note='交织缺少已启用通道' if mask&~actual else '交织 '+LAYOUTS[actual]
        self.storage.config(text=f'{note}    {n:,} 点/路    {n*actual.bit_count()*2/1048576:g} MiB    步进 {self.rate_hz()/n:.9g} Hz')
        self.packet=self.meta=self.spec=None
        self.metrics=None
        if hasattr(self,'nav_update'):self.nav_update()
        self.canvas.delete('all')
        self.info.config(text='生成前可直接编辑每个频点。修改设置后需重新生成。')
    def rate_hz(self):return getattr(self,'_rate',FS)
    def layout(self):return getattr(self,'_layout',0)
    def sync_outputs(self):
        layout=self.layout()
        for i,(v,box) in enumerate(zip(self.active,self.output_boxes)):
            if layout:v.set(bool(layout & (1<<i)))
            box.state(['disabled' if layout else '!disabled'])
    def set_rate(self,rate,layout):
        from generator import frames
        frames(524288,rate)
        self._layout=layout
        self._rate=int(rate)
        self.sync_outputs()
        self.regrid()
    def config_data(self):
        return dict(**({'array_name':self.array_name.get().strip()} if self.array_name.get().strip() else {}),length=self.length.get(),**({'dma_mask':self.layout()} if self.layout() else {}),**({'fs_Hz':self.rate_hz()} if self.rate_hz()!=FS else {}),channels=[
            dict(enabled=v.get(),points=e.raw(),count=e.count.get(),gain=e.gain.get(),span=e.span.get(),
                 **({'max_dac':e.max_dac.get()} if e.max_dac.get()!='32767' else {}),
                 center=e.center.get(),spacing=e.spacing_hz()) for e,v in zip(self.editors,self.active)])
    def project_data(self):
        window=getattr(self,'camera',None)
        if window and window.winfo_exists():self.calibration_state=window.capture_profile()
        data=dict(self.config_data(),calibration=self.calibration_state)
        if hasattr(self,'uniform_panel'):
            profile=self.uniform_panel.profile()
            if profile!=self.uniform_panel.defaults:data['uniform']=profile
        if self.metrics or getattr(self,'check_record',None):
            from array_records import check_for
            try:key=wave_files.key(data)
            except (ValueError,OverflowError):return data
            check=check_for(self,key)
            if self.metrics or check:data['array_record']=dict(key=key,metrics=self.metrics,check=check)
        return data
    def restore_record(self,d):
        record=d.get('array_record')
        if record and record.get('key')==wave_files.key(self.config_data()):
            self.metrics=record.get('metrics')
            self.check_record=record.get('check')
    def restore_config(self,d,static_only=False):
        self.managed_id=None
        self.check_record=None
        if 'calibration' in d:project_calibration(d['calibration'])

        channels=d['channels']
        if len(channels)!=4 or d['length'] not in LENS:raise ValueError('需要四通道配置')
        for a in channels:
            if type(a['enabled']) is not bool or not 1<=len(a['points'])<=128 or any(len(row)!=3 for row in a['points']):
                raise ValueError('每路需提供 1–128 行，每行三列')
            if a['enabled']:dac_limit(a.get('max_dac',32767))
            for k in ['count','gain','span','center','spacing']:str(a[k])
        self.array_name.set(d.get('array_name',''))
        setter=getattr(self,'set_editor_rate',self.set_rate) if static_only else self.set_rate
        setter(d.get('fs_Hz',FS),d.get('dma_mask',0))
        self.length.set(d['length'])
        for e,v,a in zip(self.editors,self.active,channels):
            v.set(a['enabled']);e.max_dac.set(a.get('max_dac',32767));e.replace(a['points'])
            for key in ('count','gain','span','center'):getattr(e,key).set(a[key])
            e.snap();e.load_hz(a['spacing'])
        self.sync_outputs()
        if static_only:return
        self.restore_record(d)
        if hasattr(self,'uniform_panel'):self.uniform_panel.restore(d.get('uniform'))
        if hasattr(self,'inspection') and not self.inspection.busy:self.inspection.load_profile(d)
        if 'calibration' in d:
            self.calibration_state=d['calibration']
            window=getattr(self,'camera',None)
            if window and window.winfo_exists():window.load_profile(self.calibration_state)
    def load_config(self):
        f=filedialog.askopenfilename(initialdir=str(CONFIG_DIR),filetypes=[('阵列配置','*.json')])
        if not f:return
        try:
            d=json.loads(Path(f).read_text(encoding='utf-8-sig'))
            self.restore_config(d.get('editor',d))
            self.book.select(next((i for i,v in enumerate(self.active) if v.get()),0))
            self.info.config(text=f'已载入 {Path(f).name}，请生成静态数据。')
            log.info('ARRAY config loaded file=%s',Path(f).name)
        except (ValueError,OSError,TypeError,KeyError,AttributeError,OverflowError) as exc:messagebox.showerror('载入失败',str(exc))
    def save_config(self):
        f=filedialog.asksaveasfilename(defaultextension='.json',filetypes=[('阵列配置','*.json')])
        if f:
            try:Path(f).write_text(json.dumps(self.project_data(),ensure_ascii=False,indent=2),encoding='utf8')
            except (OSError,ValueError,OverflowError) as exc:messagebox.showerror('保存失败',str(exc))
    def load_saved(self):
        from array_chooser import choose
        path=choose(self,title='载入静态阵列')
        if not path:return
        try:
            cfg,path=wave_files.static_source(path)
            if messagebox.askokcancel('载入静态文件','将替换静态编辑表及采样设置，不启动板卡。',parent=self):
                self.use_saved(cfg,wave_files.load_static(cfg,source=path))
        except Exception as exc:messagebox.showerror('载入失败',str(exc),parent=self)
    def use_saved(self,cfg,loaded):
        self.restore_config(cfg,static_only=True)
        if wave_files.key(self.config_data())!=wave_files.key(cfg):raise ValueError('当前编辑表与静态文件不符')
        self.packet,self.meta,self.static_hash=loaded
        self.memory_key=wave_files.key(cfg)
        self.packet[0].project_key=self.memory_key
        self.meta['editor']=self.config_data()
        self.crc=self.packet[0].wave_crc
        if hasattr(self,"nav_update"):self.nav_update()
        self.axis.set(next(f'CH{i}' for i,v in enumerate(self.active) if v.get()))
        self.info.config(text=f'已载入 {self.array_name.get() or self.packet[0].wave_path.name}    CRC32 {self.crc:08X}')
        self.show()
    def open_folder(self):
        path=wave_files.folder(self.config_data()) if self.packet else wave_files.ROOT
        path.mkdir(parents=True,exist_ok=True)
        os.startfile(path)
    def upload_file(self):
        import hashlib
        if not self.packet or wave_files.key(self.config_data())!=self.memory_key:
            raise ValueError('静态配置已变化，请重新生成')
        if hashlib.sha256(self.packet[0]).hexdigest()!=self.static_hash:
            raise ValueError('内存波形校验失败，请重新生成')
        log.info('STATIC upload memory sha256=%s',self.static_hash)
        return self.packet
    def make(self):
        previous=self.metrics
        self.invalidate()
        try:
            axes=[];points=[]
            for e,v in zip(self.editors,self.active):
                a,p=e.read() if v.get() else (None,None)
                axes.append(a);points.append(p)
            self.packet,self.meta=build('editable',self.length.get(),axes,points,self.rate_hz(),self.layout(),[e.max_dac.get() for e in self.editors])
            self.meta['editor']=self.config_data()
            import hashlib
            self.static_hash=hashlib.sha256(self.packet[0]).hexdigest()
            self.memory_key=wave_files.key(self.meta['editor'])
            self.packet[0].project_key=self.memory_key
            self.metrics=previous
            self.crc=self.packet[0].wave_crc=zlib.crc32(self.packet[0])
            notes=[f"CH{i}  {a['count']} 点 / {a['peak_codes']:.0f} DAC ≈ {a['peak_mV']:.2f} mV" for i,a in enumerate(self.meta['axes']) if a['enabled']]
            self.info.config(text='     '.join(notes)+f'    交织 CH{self.packet[0].order}  {c.sizeof(self.packet[0])/1048576:g} MiB   CRC32 {self.crc:08X}   已生成到内存')
            if not self.active[int(self.axis.get()[-1])].get():
                self.axis.set(next(f'CH{i}' for i,v in enumerate(self.active) if v.get()))
            if hasattr(self,'nav_update'):self.nav_update()
            log.info('ARRAY generated %s',self.meta)
            self.show()
        except (ValueError,OverflowError,OSError) as e:
            self.packet=self.meta=None
            self.info.config(text=f'生成失败，请检查输入。{e}')
    def save(self):
        if not self.packet:
            self.info.config(text='请先生成当前静态阵列');return
        directory=filedialog.askdirectory(title='导出当前编辑页的工程数据，仅供外部程序使用')
        if not directory:return
        path=Path(directory)/datetime.now().strftime('array_%Y%m%d_%H%M%S_%f')
        try:
            export(self.packet,dict(self.meta,editor=self.project_data()),path)
            messagebox.showinfo('导出完成',str(path))
        except (OSError,ValueError,OverflowError) as e:messagebox.showerror('导出失败',str(e))
    def show(self):
        if not self.preview.get():
            self.canvas.pack_forget()
            self.spec=None
            return
        self.canvas.pack(side='bottom',before=self.controls,fill='x')
        self.controls.reserve(self.canvas,146,220,56)
        if not self.packet:return
        self.canvas.delete('all')
        if not self.active[int(self.axis.get()[-1])].get():
            self.spec=None
            self.canvas.create_text(12,24,anchor='w',text='此通道未启用')
            return
        self.spec=(c.c_double*262144)()
        data=self.packet[0]
        if lib.spectrum(c.addressof(data),data.order.index(int(self.axis.get()[-1])),self.spec,len(data.order),self.meta['frames']):
            self.spec=None;return
        self.draw()
    def draw(self,*_):
        if self.spec is None or not self.packet or not self.preview.get():return
        cv=self.canvas
        cv.delete('all');w=cv.winfo_width()//2-24
        if w<50:return
        i=int(self.axis.get()[-1])
        a=self.meta['axes'][i]
        data=self.packet[0]
        width=cv.winfo_width()
        bottom=cv.winfo_height()-23
        if width<300 or bottom<45:return
        us=data.rate//1000000
        bound=32767
        X,Y=plot_axes(cv,(62,27,width//2-22,bottom),(0,1),(-bound,bound),f'CH{i}   时域    幅度 (DAC 码)  /  时间 (µs)    实际峰值 {a["peak_codes"]:.0f}')
        cv.create_line(*[v for j in range(us+1) for v in (X(j/us),Y(data[j*len(data.order)+data.order.index(i)]))],fill='#005193')
        cv.attach((62,27,width//2-22,bottom),Series(f'CH{i}  时间 (µs) / DAC 码',us+1,1/us,
            lambda j:data[j*len(data.order)+data.order.index(i)],'DAC'),(-bound,bound))
        start=max(0,min(t[0] for t in a['tones'])-2e6)/1e6
        end=min((max(t[0] for t in a['tones'])+2e6)/1e6,us/2)
        left=width//2+50
        w=width-22-left
        X,Y=plot_axes(cv,(left,27,left+w,bottom),(start,end),(-100,0),'频谱    幅度 (dBFS)  /  频率 (MHz)')
        spec=self.spec
        step=us/524288
        cv.attach((left,27,left+w,bottom),Series(f'CH{i}  频率 (MHz) / dBFS',len(spec),step,
            lambda k:20*math.log10(max(1e-5,spec[k]/32767)),'dBFS',limits=(start/step,min(len(spec)-1,end/step)),
            spectrum=True,color='#006653'),(-100,0))
        for j in range(w):
            l=int((start+(end-start)*j/w)*524288/us)
            h=int((start+(end-start)*(j+1)/w)*524288/us)
            db=20*math.log10(max(1e-5,max(self.spec[l:max(l+1,h)])/32767))
            if db>-100:cv.create_line(left+j,Y(-100),left+j,Y(min(0,db)),fill='#006653')
