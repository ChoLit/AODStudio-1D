"""Original runTrapArray continuous path. No Python per-shot waveform generation."""
import ctypes as c
import threading
from collections import deque
from types import SimpleNamespace
from pathlib import Path
from diagnostics import log
import shot_audit
from move_plan import wave_crc
I,U,P,D=c.c_int32,c.c_uint32,c.c_void_p,c.c_double
class Report(c.Structure):
    _fields_=[('ticks',c.c_int64*7),('code',I),('dest',I*25),('bits',c.c_char*26)]
class TimingStats:
    """Observer-only statistics. The C producer copies raw clock readings once per upload."""
    labels=('读取与选点','波形合成','上传准备','DMA','发布','总计')
    def __init__(self):
        self.count=0
        self.sums=[0.]*6
        self.maximum=0.
        self.recent=deque(maxlen=100)
    def add(self,ticks):
        hz,start,planned,generated,dma_start,dma_done,end=ticks
        points=(start,planned,generated,dma_start,dma_done,end)
        if hz<=0 or any(a>b for a,b in zip(points,points[1:])):return None
        ms=tuple((b-a)*1000/hz for a,b in zip(points,points[1:]))+((end-start)*1000/hz,)
        self.count+=1
        self.sums=[s+x for s,x in zip(self.sums,ms)]
        self.maximum=max(self.maximum,ms[-1])
        self.recent.append(ms[-1])
        return ms
    def format(self,values):
        return '  '.join(f'{k} {v:.3f}' for k,v in zip(self.labels,values))+' ms'
    def summary(self):
        n=len(self.recent)
        ordered=sorted(self.recent)
        p95=ordered[(95*n-1)//100]
        p99=ordered[(99*n-1)//100]
        return (f'[计时均值 · {self.count} 次] '+self.format(v/self.count for v in self.sums)
                +f'  总耗时峰值 {self.maximum:.3f} ms  近 {n} 次 P95 {p95:.3f} ms  P99 {p99:.3f} ms')

class Buffer(c.Structure):
    _fields_=[('data',P),('frames',I)]
class Leg(c.Structure):
    _fields_=[('move',I),('hold',I)]

def route_table(ext):
    route=ext.route
    if not route:return None
    if route.bank is not ext.bank or not ext.repeat:raise ValueError('定向搬运库与重排不匹配')
    if not getattr(route,'whole',False):
        from directed import goals
        if tuple(route.start)!=goals(ext.bank,ext.opts,ext.targets):raise ValueError('请按当前重排目标重新预计算定向路线')
    jump=route.direct=='jump'
    legs=route.legs
    if not 1<=len(legs)<=4094:raise ValueError('定向步骤数无效')
    ids=sorted({i for leg in legs for i in (leg.move,leg.hold) if i})
    mapping={0:0,**{i:k+1 for k,i in enumerate(ids)}}
    buffers=(Buffer*len(ids))()
    for k,i in enumerate(ids):
        seg=route.segments[i-2]
        b=seg.buf
        if (i<2 or i!=seg.index or tuple(b.order)!=(0,1) or b.rate!=ext.bank.spec['rate']
            or c.sizeof(b)!=4*seg.frames or not 192<=seg.frames<2**29 or seg.frames%32
            or wave_crc(b,ext.bank)!=b.wave_crc):
            raise ValueError(f'定向段 S{i} 校验失败')
        buffers[k]=Buffer(c.addressof(b),seg.frames)
    items=(Leg*len(legs))(*(Leg(mapping[x.move],mapping[x.hold]) for x in legs))
    return buffers,items,legs,jump

class Task(c.Structure):
    _fields_=[(name,P) for name in 'h set wide get get64 dma err'.split()]+[('stream',P)]+[
        (name,P) for name in 'assemble data moves basis rotation'.split()]+[('name',c.c_wchar_p),
        ('unit',D),('drive',D),('ms',D),('offset',U)]+[
        (name,I) for name in 'index rate x y period g m r cycle frames count start automatic repeat'.split()]+[
        ('target',I*25),('dest',I*25),('reg',I),('rc',U),('bits',c.c_char*26),('buffers',P),('route',P)]+[
        (name,I) for name in 'segments legs dynamic maxseg jump'.split()]

from selection_compare import algorithm,MINIMUM,FIRST,costs

from contextlib import contextmanager

def cpu_choices():
    process,system=c.c_size_t(),c.c_size_t()
    k=c.windll.kernel32
    k.GetProcessAffinityMask.argtypes=[P,c.POINTER(c.c_size_t),c.POINTER(c.c_size_t)]
    if not k.GetProcessAffinityMask(-1,c.byref(process),c.byref(system)):return []
    return [i for i in range(c.sizeof(process)*8) if process.value>>i&1]

@contextmanager
def pinned(cpu):
    if cpu is None:
        yield
        return
    if cpu not in cpu_choices():raise ValueError('指定 CPU 不可用')
    bind=c.windll.kernel32.SetThreadAffinityMask
    bind.argtypes=[P,c.c_size_t]
    bind.restype=c.c_size_t
    previous=bind(-2,1<<cpu)
    if not previous:raise OSError('无法设置执行线程亲和性')
    try:yield
    finally:
        if not bind(-2,previous):log.warning('线程亲和性恢复失败')

def kernel(ext):
    optimized=algorithm(ext.opts)!=FIRST
    path=Path(__file__).with_name('original_select.dll' if optimized else 'original_core.dll')
    return c.CDLL(str(path.resolve())),('selectedV2' if optimized else 'originalV2')

def validate(ext):
    bank=ext.bank
    data,mask,ranges,axes=bank.first
    s=bank.spec
    if not ext.c_trigger or s['ch']!=0 or mask!=3 or tuple(data.order)!=(0,1) or s['count']!=25:
        raise ValueError('原版内核需要 CH0 搬运 25 点、CH0+CH1 双通道。')
    if not c.windll.kernel32.IsProcessorFeaturePresent(40):raise ValueError('原版内核需要 AVX2')
    if ext.targets is not None and (not ext.targets or len(ext.targets)>25 or
        sorted(set(ext.targets))!=list(ext.targets) or not all(0<=i<25 for i in ext.targets)):
        raise ValueError('目标必须为 0–24 范围的有序格点')
    if not all(axes[0][i]<axes[0][i+1] for i in range(24)):
        raise ValueError('原版按表行从左至右选取，请按频率递增排列 CH0。')
    return bank

def run(player,ext,stop,notify,cleanup):
    bank=validate(ext)
    data,mask,ranges,axes=bank.first
    s=bank.spec
    n=s['period']
    g,m,r=s['steps']
    total=g+m+r
    frames=total+(-total%bank.cycle)
    if not (n>0 and 0<bank.cycle<=n and n%bank.cycle==0 and n%32==frames%32==0
            and n>=192 and 192<=frames<2**29 and n<2**29 and c.sizeof(data)==n*4
            and data.rate==s['rate'] and wave_crc(data,bank)==data.wave_crc):
        raise ValueError('静态波形或段长度校验失败')
    io=player.io
    dll,symbol=kernel(ext)
    execute=getattr(dll,symbol)
    extra=()
    if symbol=='selectedV2':
        name=algorithm(ext.opts)
        grid=(c.c_int64*625)(*costs(bank,name,ext.opts.get('calibration')))
        extra=(grid,int(name==MINIMUM))
    execute.argtypes=[c.POINTER(Task),I]+([c.POINTER(c.c_int64),I] if extra else [])
    execute.restype=I
    t=Task()
    t.h=io.h
    for name,f in zip(('set','wide','get','get64','dma','err','assemble'),
                      (io.set32,io.set64,io.get32,io.get64,io.transfer,io.err,bank.lib.assembleCompact)):
        setattr(t,name,c.cast(f,P))
    t.data=c.addressof(data)
    if not s.get('format') or int(bank.layout[0])!=frames-total:raise ValueError('请重新预计算轻量库')
    t.basis=c.addressof(bank.edges) if bank.edges is not None else None
    t.rotation=c.addressof(bank.layout)
    for key,size in [('moves',625*m*2)]:
        buf=bank.maps[key+'.bin']
        if len(buf)!=size:raise ValueError('波形库尺寸错误 '+key)
        setattr(t,key,c.addressof(c.c_char.from_buffer(buf)))
    t.name,t.offset=ext.original_address
    t.index=player.index
    t.rate=data.rate
    t.x,t.y=ranges[:2]
    t.period,t.g,t.m,t.r,t.cycle,t.frames=n,g,m,r,bank.cycle,frames
    t.unit,t.drive,t.automatic=bank.unit,ext.drive/100,int(bool(ext.opts['auto']))
    t.count=len(ext.targets) if ext.targets is not None else ext.count
    t.start=ext.start
    t.target[0]=-1
    if ext.targets is not None:t.target[:t.count]=ext.targets
    t.repeat=int(ext.repeat)
    t.dynamic,t.maxseg=1,2 if t.repeat else 4
    route=route_table(ext)
    if route:
        buffers,legs,actions,jump=route
        t.segments,t.legs,t.jump=len(buffers),len(legs),int(jump)
        t.dynamic=len(buffers)+1
        t.maxseg=max(4,1<<t.dynamic.bit_length())
        t.buffers,t.route=c.addressof(buffers),c.addressof(legs)
    errors=[]
    timings=TimingStats()
    def line(msg,step=None):
        log.info('ORIGINAL_C %s',msg)
        notify(('terminal',msg) if step is None else ('terminal',msg,step))
    history=deque(maxlen=12)
    def dispatch(report):
        history.append(report.code)
        code=report.code
        if code==1:line(f'[SDK] bSpcMSetupTrigExternal  EXT0 ↑ 1500/800 mV  DC · 高阻  回读通过')
        elif code==2:line(f'[DMA] S0 {n} samples · X0 输入 / X1 输出置低')
        elif code==3:
            player.running=True
            player.active_packet=bank.first
            player.confirmed=(bank.first,0)
            line('[START] AtomPhase · FORCE × 1' if route else '[START] runTrapArray · FORCE × 1')
            notify('x0')
        elif code==5:
            ext.occupied=tuple(i for i,b in enumerate(report.bits) if b==49)
            moves={i:j for i,j in enumerate(report.dest) if j>=0}
            drop=[i for i in ext.occupied if i not in moves]
            ms=timings.add(report.ticks)
            ext.plan=SimpleNamespace(moves=moves,drop=drop,frames=frames,ready_ms=ms[-1] if ms else float('nan'),timing_ms=ms,
                                     file=algorithm(ext.opts)+' · 实时搬运段',segments=(data,SimpleNamespace(wave_crc=None),data))
            notify('external_ready')
            detail=f'[计时 {timings.count} · X0 → 就绪] '+timings.format(ms) if ms else '[本轮计时不可用]'
            spans=[abs(axes[0][i]-axes[0][j])/1e6 for i,j in moves.items()]
            if hasattr(ext,'audit'):
                try:shot_audit.record(ext,bytes(report.bits).decode('ascii','replace'),moves,spans,ms)
                except Exception:log.exception('选点对比记录失败')
            detail+=f'\n[选点] {algorithm(ext.opts)} · 最大 {max(spans,default=0):.6f} MHz · 合计 {sum(spans):.6f} MHz · 原位 {sum(d==0 for d in spans)}'
            log.info('REARRANGE algorithm=%s bits=%s moves0=%s max_MHz=%s sum_MHz=%s timing_ms=%s',
                     algorithm(ext.opts),bytes(report.bits).decode('ascii','replace'),moves,max(spans,default=0),sum(spans),ms)
            line(detail+f'\n[X0 → DMA] 物理段 {t.dynamic} {frames} samples  moves0={moves}  drop0={drop}')
            if ms and timings.count%10==0:line(timings.summary())
        elif code==6:line('[STEP 1] 已观察到板卡进入搬运步骤',1)
        elif code==7:line('[STEP 0] 已观察到返回初态',0)
        elif code==8:
            if route:line('[AtomPhase] Step 0 · 已返回初始阵列',0)
            notify('final')
        elif code==14:
            line(f'[AtomPhase] 已预装 {t.segments} 段，重排写物理段 {t.dynamic}，每轮 {1+t.legs+t.jump} 个上升沿')
        elif code>=100:
            pos=code-100
            if pos%2:
                line(f'[STEP {pos}] '+('重排列' if pos==1 else actions[(pos-3)//2].label),pos)
                notify('moving')
            else:
                edge=pos//2
                label=actions[edge-1].label if edge<=len(actions) else '直接切回初态'
                line(f'[STEP {pos}] 保持 · 等待 EXT0 第 {edge+1} 沿',pos)
                notify(('hold',edge,label))
        elif code==9:notify('x0')
        elif code>=10:
            bits=bytes(report.bits) if extra else None
            log.warning('X0 reject=%s bits=%r recent_events=%s',code,bits,list(history))
            notify(('rejected',{10:'未读到稳定的 25 位占据',11:'占据与上一帧相同',12:'装载不足',13:'波形超出 DAC 量程'}[code]))
    line(f'[OPEN] 原版 C 适配 · SN {player.serial} · {t.rate} Hz · {algorithm(ext.opts)}')
    for name,params,result_type in [('streamOpen',[I],P),('streamRead',[P,c.POINTER(Report)],I),
                                    ('streamStop',[P],None),('streamClose',[P],None),('streamLost',[P],U)]:
        fn=getattr(dll,name)
        fn.argtypes=params
        fn.restype=result_type
    stream=t.stream=dll.streamOpen(c.sizeof(Report))
    if not stream:raise RuntimeError('无法初始化原生监测缓冲区')
    finished=threading.Event()
    def interrupt():
        # Independent of the observer, including slow logging or a full ring.
        while not finished.is_set():
            if stop.wait(.025):
                dll.streamStop(stream)
                break
    def observe():
        report=Report()
        gap=False
        try:
            while True:
                closed=finished.is_set()
                if dll.streamRead(stream,c.byref(report)):
                    if not gap and dll.streamLost(stream):
                        gap=True
                        if ext.repeat:notify(('monitor_gap','监测记录缺失，本次统计已暂停，板卡独立执行'))
                    if not gap:dispatch(report)
                elif closed:break
                else:finished.wait(.005)
            lost=dll.streamLost(stream)
            if timings.count:line(timings.summary())
            if lost:line(f'[监测] 缓冲区已满，丢失 {lost} 条记录，本次统计不完整')
        except BaseException as exc:
            errors.append(exc)
            dll.streamStop(stream)
    threads=[]
    result=None
    def release():
        finished.set()
        for thread in threads:thread.join()
        dll.streamClose(stream)
        if result:
            log.error('REARRANGE failure=%d reg=%d rc=%d bits=%r dest=%s events=%s',
                      result,t.reg,t.rc,bytes(t.bits),list(t.dest),list(history))
        if not player.owned:
            player.running=False
            player.active_packet=player.confirmed=None
        if errors:
            import sys
            if sys.exc_info()[0] is None:raise errors[0]
            log.error('Observer error during shutdown: %s',errors[0])
    cleanup.append(release)
    try:
        for job in (interrupt,observe):
            thread=threading.Thread(target=job,name='AWG-'+job.__name__,daemon=True)
            thread.start()
            threads.append(thread)
        if stop.is_set():return
        with pinned(getattr(ext,'cpu',None)):
            result=execute(c.byref(t),c.sizeof(t),*extra)
    finally:
        finished.set()
    if result==1:io.check(t.rc,f'原版 C · 寄存器 {t.reg}')
    if result:raise RuntimeError({2:'SDK 初始化或合成失败',3:f'寄存器 {t.reg} 回读不符',4:'板卡运行状态异常',
        5:'更新时未回到初态',6:'原版 DLL 接口或 AVX2 不匹配',7:'AVX2 求和与宽位校验不符'}.get(result,'原版内核异常'))
