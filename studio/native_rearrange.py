"""Host bridge. Only waveform preparation and UI notifications cross into Python."""
import ctypes as c
import time
from pathlib import Path
import atom_input as ai
from selection_compare import algorithm
from move_plan import wave_crc,generate
from diagnostics import log

I,U,P,L=c.c_int32,c.c_uint32,c.c_void_p,c.c_int64
Event=c.CFUNCTYPE(I,I,c.POINTER(P),c.POINTER(I))
class Task(c.Structure):
    _fields_=[(k,P) for k in ('h','put','put64','get','dma')]+[('event',Event),('data',P)]+[
        (k,I) for k in ('frames','width','channels','mask','rate','level','repeat')]+[
        ('span',I*4),('reg',I),('rc',U)]

def run(player,external,stop,notify):
    io=player.io
    bank=external.bank
    data,mask,ranges,_=bank.first
    width=len(data.order)
    channels=sum(1<<i for i in data.order)
    if not mask or mask&~channels or len(ranges)!=4 or wave_crc(data,bank)!=data.wave_crc:
        raise ValueError('原生任务静态波形校验失败')
    dll=c.CDLL(str(Path(__file__).with_suffix('.dll').resolve()))
    execute=dll.runTrapArrayV1
    execute.argtypes=[c.POINTER(Task)]
    execute.restype=I
    error=[]
    level=external.level if external.level is not None else 1500
    def line(msg):
        log.info('C_NATIVE %s',msg)
        notify(('terminal',msg))
    def prepare(pp,nn):
        external.t0=time.perf_counter()
        try:
            text=external.reader()
            occ=ai.parse(text,external.n)
            external.read_ms=(time.perf_counter()-external.t0)*1000
            s=bank.spec
            g,m,r=[x*1e6/s['rate'] for x in s['steps']]
            plan=generate(external.cfg,s['ch'],occ,external.count,external.start,m,g,r,
                          s['kind'],s['ramp'],external.drive,external.opts['auto'],
                          bank=bank,targets=external.targets,realtime=True,selected_only=True,algorithm=algorithm(external.opts),calibration=external.opts.get('calibration'))
        except (ValueError,OSError) as exc:
            notify(('rejected',str(exc)))
            return 1
        buf=plan.segments[1]
        expected=2*s['steps'][0]+sum(s['steps'][1:])
        expected+=-expected%bank.cycle
        if (plan.first is not bank.first or plan.final is not bank.first or plan.library!=bank.path
            or plan.rate!=data.rate or plan.ch!=s['ch'] or plan.period!=s['period']
            or tuple(plan.steps)!=tuple(s['steps']) or plan.frames!=expected
            or not plan.restore or buf.order!=data.order or buf.rate!=data.rate or
            plan.frames*width*2!=c.sizeof(buf) or not 192<=plan.frames<2**31 or plan.frames%32):
            raise RuntimeError('搬运段与静态段不匹配')
        external.occupied=occ
        external.plan=plan  # retain the buffer through synchronous DMA and cleanup
        plan.ms=(time.perf_counter()-external.t0)*1000-external.read_ms
        pp[0]=c.addressof(buf)
        nn[0]=plan.frames
        return 0
    @Event
    def event(code,pp,nn):
        try:
            if stop.is_set():return -1
            if code==1:line(f'[CONFIG] EXT0 ↑  {level}/800 mV   TERM=0  ACDC=0  X0=IN  回读通过')
            elif code==2:line(f'[DMA] S0  {len(data)//width} samples  CRC={data.wave_crc:08X}  Step 0 → 1')
            elif code==3:
                player.running=True
                player.active_packet=bank.first
                player.confirmed=(bank.first,0)
                line('[START] FORCE × 1  已读到 Step 0')
                notify('x0')
            elif code==4:return prepare(pp,nn)
            elif code==5:
                p=external.plan
                p.ready_ms=(time.perf_counter()-external.t0)*1000
                notify('external_ready')
                line(f'[X0 → DMA] S1  {p.frames} samples  已发布  moves0={p.moves}  drop0={p.drop}')
            elif code==6:line('[STEP 1] 板卡已进入搬运步骤')
            elif code==7:line('[STEP 0] 已观察到返回初态')
            elif code==8:notify('final')
            elif code==9:notify('x0')
            return 0
        except BaseException as exc:
            error.append(exc)
            return -1
    t=Task(io.h,*(c.cast(f,P) for f in (io.set32,io.set64,io.get32,io.transfer)),
           event,c.addressof(data),len(data)//width,width,channels,mask,data.rate,
           level,int(external.repeat),(I*4)(*ranges))
    line(f'[OPEN] SN {player.serial}  {data.rate} Hz  CH {data.order}  原生 C++')
    result=execute(c.byref(t))
    if error:raise error[0]
    if result==1:io.check(t.rc,f'C++ 驱动调用 reg={t.reg}')
    if result:
        reason={2:f'寄存器回读不符 reg={t.reg}',3:'任务或缓冲区无效',4:'板卡状态或步骤异常',
                5:'启动超时',6:'更新时尚未返回初态'}.get(result,'原生模块异常')
        raise RuntimeError(f'C++ {reason}')
