"""PyBSI occupancy, row order matches the old C array. Never create the producer's mapping."""
import ctypes as c
import time,queue
from selection_compare import algorithm
from move_plan import generate

NAME='global_share_memory'
X0_MODE,ASYNCIO,EXT_MODE,EXT_LEVEL=600200,47220,40510,42320
EXT0,RISING,ASYNC_IN,FORCE,ON_TRIGGER=2,1,1,16,0x40000000

def parse(text,n):
    if len(text)!=n or any(x not in '01' for x in text):
        raise ValueError(f'请按静态表行序提供恰好 {n} 个 0/1')
    return tuple(i for i,b in enumerate(text) if b=='1')

def snapshot(name=NAME,offset=0,*,with_meta=False):
    size=49 if with_meta else 25
    if not name.strip() or chr(0) in name or not 0<=offset<=0xffffffff:
        raise ValueError('请检查映射名和字节偏移')
    # Windows views must start on an allocation granularity boundary.
    import mmap
    delta=offset%mmap.ALLOCATIONGRANULARITY

    k=c.WinDLL('kernel32',use_last_error=True)
    k.OpenFileMappingW.argtypes=[c.c_ulong,c.c_int,c.c_wchar_p]
    k.OpenFileMappingW.restype=c.c_void_p
    k.MapViewOfFile.argtypes=[c.c_void_p,c.c_ulong,c.c_ulong,c.c_ulong,c.c_size_t]
    k.MapViewOfFile.restype=c.c_void_p
    k.UnmapViewOfFile.argtypes=[c.c_void_p]
    k.CloseHandle.argtypes=[c.c_void_p]
    h=k.OpenFileMappingW(4,False,name) # FILE_MAP_READ
    if not h:raise OSError(f'无法打开 {name}，请检查 PyBSI 和登录会话。WinError {c.get_last_error()}')
    try:
        p=k.MapViewOfFile(h,4,0,offset-delta,delta+size)
        if not p:raise OSError(f'映射长度不足或访问失败，WinError {c.get_last_error()}')
        try:
            a=c.string_at(p+delta,size)
            b=c.string_at(p+delta,size)
            if a!=b:raise ValueError('占据数据正在变化，请重新发送就绪信号')
            text=a[:25].decode('ascii')
            parse(text,25)
            if with_meta:
                import struct
                tag,index,stamp=struct.unpack_from('<8sQQ',a,25)
                if tag!=b'BSI_META' or not index or not stamp:raise ValueError('需要带帧号的 PyBSI_AOD')
                return text,index,stamp
            return text
        finally:k.UnmapViewOfFile(p)
    finally:k.CloseHandle(h)

class External:
    local=False
    repeat=False
    route=None
    c_trigger=False
    def __init__(self,bank,cfg,options,targets,reader=snapshot):
        if (not self.local and bank.spec['count']!=25) or bank.spec['version']!=2:
            raise ValueError('PyBSI 需要 25 点回初态库')
        self.n=bank.spec['count']
        self.reader=reader
        self.occupied=None
        self.plan=None
        self.bank=bank
        self.cfg=cfg
        self.targets=targets
        self.opts=options.copy()
        self.count,self.start=(0,0) if targets is not None else (int(options['count']),int(options['start']))
        self.drive=float(options['drive'])
        if not 0<self.drive<=100 or not 0<=self.count<=self.n or not 0<=self.start<=self.n or max(1,self.start)+self.count>self.n+1 or targets==():
            raise ValueError('请核对搬运振幅及连续或点选目标')
        # Reserve two alternating segment buffers before accepting events.
        # Large custom sequences allocate on demand to cap idle memory use.
        if hasattr(bank,'buffers'):
            from move_plan import validate_spec
            s=bank.spec
            g,m,r=s['steps']
            us=lambda n:n*1e6/s['rate']
            validate_spec(bank,cfg,s['ch'],us(m),us(g),us(r),s['kind'],s['ramp'],True)
            length=g+m+r
            length+=-length%bank.cycle
            size=length*len(bank.first[0].order)*2+4095
            if size<=16*1024**2:
                for _ in range(2-len(bank.buffers)):
                    bank.buffers.append(c.create_string_buffer(size))
    def wait(self,read,position,stop,notify):
        low=self.c_trigger  # runTrapArray accepts an initial high
        check_at=0.
        notify('x0')
        while not stop.is_set():
            if self.local:
                try:self.text=self.inbox.get(timeout=.05)
                except queue.Empty:
                    if position()!=0:raise RuntimeError('等待本地装载时离开初态')
                    continue
                high=low=True
            else:high=bool(read(ASYNCIO)&1)
            if not high:low=True
            if high and low:
                low=False
                self.t0=time.perf_counter()
                try:
                    text=self.reader()
                    if text is None:continue
                    self.occupied=parse(text,self.n)
                    self.read_ms=(time.perf_counter()-self.t0)*1000
                    s=self.bank.spec
                    g,m,r=[x*1e6/s['rate'] for x in s['steps']]
                    self.plan=generate(self.cfg,s['ch'],self.occupied,self.count,self.start,m,g,r,s['kind'],s['ramp'],
                                       self.drive,self.opts['auto'],bank=self.bank,targets=self.targets,realtime=True,selected_only=self.c_trigger,algorithm=algorithm(self.opts),calibration=self.opts.get('calibration'))
                    if self.route and not getattr(self.route,"whole",False) and set(self.plan.moves.values())!=set(self.route.start):
                        raise ValueError('实际重排列终点与一维定向搬运起点不符')
                    self.plan.ms=(time.perf_counter()-self.t0)*1000-self.read_ms
                    return self.plan
                except (ValueError,OSError) as exc:
                    notify(('rejected',str(exc)))
            now=time.monotonic()
            if now>=check_at:
                if position()!=0:raise RuntimeError('等待装载时意外离开静态段')
                check_at=now+.1
            time.sleep(0)

class Local(External):
    local=True
    repeat=True
    def __init__(self,*args):
        self.inbox=queue.Queue(maxsize=1)
        super().__init__(*args,reader=lambda:self.text)
