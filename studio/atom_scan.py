"""One AWG owner. The GUI never polls the board or generates a trigger."""
import json,random,threading,time
from pathlib import Path
from types import SimpleNamespace as NS
import atom_input as ai
import atom_scan_stats as stats
import move_bank as mb
import preflight,project_store
from occupancy_event import OccupancyEvent
from selection_compare import ALGORITHMS,FIRST,costs

def prepare(page):
    a=page.app
    m=a.move
    if (page.session or m.active or m.working or a.directed.working or a.busy or a.closing or
        a.player.owned or a.player.running or a.inspect_tab.busy or a.inspect_tab.floating or a.uniform.cameras.scanning):
        raise ValueError('请先停止其他板卡及相机任务')
    if a.directed.current():raise ValueError('扫描前请取消重排列后执行搬运')
    cfg=a.arr.config_data()
    first=a.arr.upload_file()
    s=m.spec()
    data,mask,_,axes=first
    if (s['ch'] or s['count']!=25 or mask!=3 or tuple(data.order)!=(0,1) or len(axes[0])!=25
        or any(x>=y for x,y in zip(axes[0],axes[0][1:])) or data.rate!=s['rate']
        or len(data)!=2*s['period']):
        raise ValueError('需要 CH0 升序 25 点和 CH1 的双通道静态阵列')
    import zlib
    if zlib.crc32(data)!=data.wave_crc:raise ValueError('初态 CRC 异常')
    sha=project_store.ensure(cfg,first,a.arr.meta)
    bank=NS(first=first,spec=s,path=mb.path_for(cfg,s),sha=sha)
    opts=dict(count=0,start=0,algorithm=FIRST,drive=m.vars['drive'].get(),
              auto=m.vars['auto'].get(),calibration=m.calibration)
    return Scan(bank,cfg,opts,page.options())

class Scan(ai.External):
    repeat=hardware=scan=True
    mode_label='持续初态 · PyBSI 扫描'
    def __init__(self,bank,cfg,opts,address):
        super().__init__(bank,cfg,opts,None)
        self.address=address
        self.source=f'{address[0]} + {address[1]}'
        self.message='等待初态回读'
        self.running=threading.Event()
        self.available=False
        self.finished=None
        self.folder=self.pending=None
        self.index=0
        self.schedule=[]
        self.guard=None
        self.failed=False

    def setup(self,stop):
        try:
            b=self.bank
            loaded=mb.open_bank(self.cfg,b.spec,True,cancel=stop.is_set,source=b.first[0].wave_path)
            if loaded.sha!=b.sha or loaded.first[1:3]!=b.first[1:3]:raise ValueError('库与保温初态不一致')
            loaded.first=b.first
            vars(b).update(vars(loaded))
            preflight.verify(self)
            ai.External.__init__(self,b,self.cfg,self.opts,None)
            self.message='初态保持中 · 移动库已核对'
            from copy import copy
            self.original=copy(b)
            self.available=True
            from board_link import Endpoint
            self.endpoint=Endpoint(self,stop)
            self.message='初态保持 · 本机脚本接口开放'
            self.endpoint.run()
        except Exception as exc:
            self.available=False
            self.message='初态保持中，扫描不可用 · '+str(exc)

    def libraries(self,times,clear,methods,cancel):
        import math
        s=self.original.spec
        unit=1e6/s['rate']
        g,m,r=s['steps']
        if not math.isfinite(clear) or clear<0:raise ValueError('清空等待不能为负')
        hold=32*round(clear/unit/32)
        if clear and not hold:raise ValueError('清空等待小于采样对齐步长')
        banks={}
        for us in times or [m*unit]:
            spec=mb.spec(self.cfg,0,us,g*unit,r*unit,s['kind'],s['ramp'],restore=True)
            actual=spec['steps'][1]*unit
            if actual in banks:raise ValueError('移动时间对齐后重复')
            if hold:
                spec['steps'][1]+=hold
                spec['clear_samples']=hold
            if sum(spec['steps'])*unit>40960:raise ValueError('每段总长不能超过 40960 µs')
            if cancel():raise ValueError('准备取消')
            self.message=f'初态保持 · 预计算 {actual:g} µs，清空等待 {hold*unit:g} µs'
            bank=self.original
            if spec!=s:
                bank=mb.open_bank(self.cfg,spec,True,cancel=cancel,source=self.original.first[0].wave_path)
                if bank.sha!=self.original.sha or bank.first[1:3]!=self.original.first[1:3]:
                    raise ValueError('库与初态不匹配')
                bank.first=self.original.first
            ext=ai.External(bank,self.cfg,self.opts,None)
            preflight.verify(ext)
            for method in methods:costs(bank,method,self.opts.get('calibration'))
            banks[actual]=bank
        return banks

    def begin(self,root,methods,counts,reps,age,timeout,banks=None,*,explicit=None,seed=42):
        if not self.available or self.running.is_set() or self.pending or self.failed:
            raise ValueError('请等待初态和移动库就绪，或先暂停当前扫描')
        if explicit is None and (not methods or not counts or not all(1<=n<=25 for n in counts) or not 1<=reps<=100000//(len(counts)*len(methods))):
            raise ValueError('请选择算法和 1–25 的目标数，总尝试数须在 1–100000')
        if not 1<=age<=5000 or not 1<=timeout<=60000:raise ValueError('请检查 F1 时效和 EXT0 超时（毫秒）')
        for method in methods:
            if method not in ALGORITHMS:raise ValueError('算法无效')
            if not banks:costs(self.original,method,self.opts.get('calibration'))
        meta=stats.experiment(root)
        if meta['status']!='running':raise ValueError('请选择正在等待外触发的 PyBSI 本次实验')
        rng=random.Random(seed)
        self.banks=banks
        block=[(m,n,t) for m in methods for n in counts for t in banks] if banks else [(m,n) for m in methods for n in counts]
        schedule=[]
        for _ in range(reps):
            rng.shuffle(block)
            schedule.extend(block)
        if explicit is not None:schedule=explicit
        if len(schedule)*3>meta['expected_frames']:raise ValueError('请增加 PyBSI 帧数，每次至少 3 帧')
        folder=root/('AOD_'+str(time.time_ns()))
        folder.mkdir()
        cfg=dict(started=meta['started'],schedule=schedule,seed=seed,address=self.address,
                 static_sha256=self.bank.sha,spec=self.original.spec,ranges=self.bank.first[2],
                 options=self.opts,age_ms=age,timeout_ms=timeout)
        if banks:cfg['timings']={str(k):v.spec for k,v in banks.items()}
        (folder/'scan.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2),encoding='utf8')
        (folder/'shots.jsonl').touch()
        if self.guard is None:self.guard=OccupancyEvent(*self.address)
        self.finished=None
        self.schedule,self.folder=schedule,folder
        self.index=self.last=0
        self.age=age*1000000
        self.timeout=timeout/1000
        self.total=meta['expected_frames']
        self.resume()

    def resume(self):
        if self.running.is_set() or self.pending or self.failed or self.index>=len(self.schedule):
            raise ValueError('没有可继续的暂停任务')
        self.low_seen=False
        self.since=time.time_ns()
        self.message='等待 X0 先低后高 · 请从新周期 F1 开始'
        self.running.set()

    def pause(self):
        self.running.clear()
        self.message='当前轮结束或撤防后暂停' if self.pending else '已暂停 · 初态保持'

    def finish(self,status):
        shot=self.pending
        if not shot:return
        shot['status']=status
        try:
            with (self.folder/'shots.jsonl').open('a',encoding='utf8') as f:
                f.write(json.dumps(shot,ensure_ascii=False)+'\n')
            self.index+=1
            self.message=f'初态保持 · {status} · F1 #{shot["frame"]}'
            if self.index==len(self.schedule):
                self.running.clear()
                self.finished=self.folder
                self.message='扫描完成 · 继续输出初态，请等 PyBSI 保存后汇总'
            elif not self.running.is_set():self.message+=' · 已暂停'
        except OSError as exc:
            self.running.clear()
            self.failed=True
            self.message='保存失败，扫描暂停 · '+str(exc)
        finally:self.pending=None

    def close(self):
        self.running.clear()
        self.available=False
        self.finish('关断或执行未确认')
        if self.guard:self.guard.close()

    def event(self,event):
        if event=='external_ready':
            self.pending.update(ready_ns=time.time_ns(),ready_ms=self.plan.ready_ms)
            self.deadline=time.monotonic()+self.timeout
            self.message='已就绪 · 等待 EXT0 上升沿'
        elif event=='final':
            self.pending['returned_ns']=time.time_ns()
            self.finish('returned')

    def expired(self):
        return not self.running.is_set() or time.monotonic()>=self.deadline or self.guard.wait(0)

    def disarmed(self):
        self.running.clear()
        self.finish('未确认 EXT0')

    def capture(self):
        self.t0=time.perf_counter()
        now=time.time_ns()
        value=self.guard.take(lambda:ai.snapshot(*self.address,with_meta=True))
        if not value:raise ValueError('无新发布的 F1')
        bits,i,stamp=value
        if not (self.since<=stamp<=now and now-stamp<=self.age and self.last<i<self.total and i%3==1):
            raise ValueError('F1 过期、重复或错序')
        if ((self.last or getattr(self,'automatic',False)) and i!=(self.last+3 if self.last else 1)):raise ValueError('F1 跳帧，请核对外部时序并新建扫描')
        self.last=i
        method,n,*times=self.schedule[self.index]
        if times:
            active=self.banks[tuple(times) if len(times)==2 else times[0]]
            vars(self.bank).clear()
            vars(self.bank).update(vars(active))
        self.occupied=ai.parse(bits,25)
        import scan_controls as ctrl
        if method in ctrl.DYNAMIC:n=len(self.occupied)
        left=(25-n)//2
        self.pending=dict(method=method,N=n,frame=i,bits=bits,x0_ns=now,publish_ns=stamp,
                          loaded=len(self.occupied),targets=list(range(left,left+n)))
        if times:self.pending.update(move_us=times[0],clear_us=self.bank.spec.get('clear_samples',0)*1e6/self.bank.spec['rate'])
        if method in ctrl.ALL_SITES:self.pending['targets']=list(self.occupied)
        if not n or len(self.occupied)<n:
            self.finish('short')
            return
        s=self.bank.spec
        g,m,r=[x*1e6/s['rate'] for x in s['steps']]
        sources=self.occupied
        goal=None
        algorithm=method
        if method==ctrl.CENTER:
            from selection_compare import TOTAL
            algorithm=TOTAL
            self.pending['selected']=list(self.occupied)
        if method in ctrl.ARMS:
            chosen=ctrl.prepare(self,method)
            if method in (ctrl.STATIC,ctrl.BASELINE):return
            if method in (ctrl.HOLD,ctrl.EMPTY):
                # Same eight scoring sites in all arms. E physically retains every F1 atom.
                sources=goal=self.occupied if method==ctrl.EMPTY else chosen
                n=len(sources)
                algorithm=FIRST
            else:algorithm=ctrl.MINIMUM
        if method not in (ctrl.SWITCH,ctrl.REPLAY):
            self.plan=ai.generate(self.cfg,0,sources,n,0,m,g,r,s['kind'],s['ramp'],
                                  self.drive,self.opts['auto'],bank=self.bank,realtime=True,selected_only=True,
                                  targets=goal,algorithm=algorithm,calibration=self.opts.get('calibration'))
        if method==ctrl.CENTER:
            if self.plan.moves!=dict(zip(self.occupied,self.pending['targets'])) or self.plan.drop:
                raise ValueError('全装载居中未覆盖全部 F1 原子或未按序居中')
            self.pending['segment_frames']=self.plan.frames
        if method in ctrl.ARMS:
            if method==ctrl.EMPTY:
                if self.plan.moves!={i:i for i in self.occupied} or self.plan.drop or abs(self.plan.drive-100)>1e-8:
                    raise ValueError('仅关闭空阱须保留全部已装载光镊且不降幅')
                self.pending['retained']=list(self.occupied)
            elif sorted(self.plan.moves)!=list(chosen):raise ValueError('对照组选点不匹配')
            self.pending['segment_frames']=self.plan.frames
        if sorted(self.plan.moves.values())!=self.pending['targets']:raise ValueError('目标不匹配')
        self.pending.update(moves=self.plan.moves,drive=self.plan.drive)
        if not self.running.is_set():
            self.finish('已暂停')
            return
        return self.plan

    def wait(self,read,position,stop,notify):
        if not hasattr(self,'loader'):
            self.message='初态保持中 · 后台准备移动库'
            self.loader=threading.Thread(target=self.setup,args=(stop,),daemon=True)
            self.loader.start()
        low=False
        check=0
        while not stop.is_set():
            if time.monotonic()>=check:
                if position()!=0:raise RuntimeError('保温时离开初态')
                check=time.monotonic()+.1
            if not self.running.is_set():
                low=False
                stop.wait(.01)
                continue
            if not read(ai.ASYNCIO)&1:low=self.low_seen=True
            elif low:
                low=False
                try:
                    plan=self.capture()
                    if plan:return plan
                except Exception as exc:
                    self.running.clear()
                    self.finish('生成失败')
                    self.message='已暂停，保持初态 · '+str(exc)
                    notify(('rejected',str(exc)))
            time.sleep(0)

def open_dialog(page):
    import tkinter as tk
    from tkinter import ttk,messagebox
    if hasattr(page,'scan_window'):
        page.scan_window.deiconify()
        page.scan_window.lift()
        return
    win=page.scan_window=tk.Toplevel(page)
    win.title('初态保温与测量接口')
    win.protocol('WM_DELETE_WINDOW',win.withdraw)
    def warm():
        try:
            ext=prepare(page)
            page.app.move.upload(True,ext,page)
        except Exception as exc:messagebox.showerror('初态保温',str(exc),parent=win)
    def cancel():
        s=page.session
        if getattr(s,'endpoint',None):
            s.endpoint.cancel.set()
            s.pause()
    def stop():
        if getattr(page.session,'scan',False):page.app.stop()
    win.bind('<Escape>',lambda e:stop())
    state=tk.StringVar()
    ttk.Label(win,textvariable=state,foreground='#006353',wraplength=540).pack(padx=14,pady=12)
    row=ttk.Frame(win)
    row.pack(padx=12)
    for text,fn in [('持续输出初态并开放脚本接口',warm),('取消测量并保温',cancel),('停止并关断 (Esc)',stop)]:
        ttk.Button(row,text=text,command=fn).pack(side='left',padx=3)
    ttk.Label(win,text='测量参数由外部脚本提供。请等待脚本提示后再启动时序。\n关闭小窗不停止输出。取消测量前请先停止时序。').pack(pady=12)
    def tick():
        s=page.session
        if getattr(s,'scan',False):
            state.set(f'{s.message}   {s.index}/{len(s.schedule)}')
            page.status.config(text=state.get())
        else:state.set('请核对初态、振幅、共享地址和外部触发。本机接口仅在保温会话中开放。')
        win.after(200,tick)
    tick()
