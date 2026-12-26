from native_lib import Native,resolve
from pathlib import Path
import ctypes as c
import math

from dataclasses import dataclass

FS=512_000_000
TYPES=('正弦波','三角波','方波','脉冲','锯齿波','直流')
DLL=Native('signal16.dll')
DLL.synth.argtypes=[c.c_void_p]+[c.c_int]*4+[c.c_double]*4+[c.c_int]*2
DLL.synth.restype=c.c_int

@dataclass(frozen=True)
class Channel:
    enabled: bool
    wave: str
    hz: float
    pp: float
    offset: float
    deg: float
    duty: float
    width_ns: float

def defaults():
    return [Channel(True,w,f,100,0,0,50,100) for w,f in zip(TYPES,[1e6,2e6,1e6,1e6])]

RATES=(512,448,400,384,320,256)

# Reference frame counts at FS. One cycle always has an integral duration in µs.
LENGTH={f'{us/1000:g} ms':us*512 for us in (100,256,512,1000,1024,2048,4096,8192,10000,10240,20480,40960)}
def frames(n,rate):
    if rate not in [v*1000000 for v in RATES]:raise ValueError('采样率无效')
    return n*int(rate)//FS

LAYOUTS={0:'自动'}
for m in (1,2,4,8,3,5,9,6,10,12,15):
    LAYOUTS[m]='+'.join(f'CH{i}' for i in range(4) if m>>i&1)

def allocate(n,mask,rate,layout=0,*,pool=None):
    if not 0<=mask<=15:raise ValueError('输出通道无效')
    if layout not in LAYOUTS:raise ValueError('交织通道设置无效')
    if layout and mask&~layout:raise ValueError('交织通道必须包含所有启用输出，请调整交织或选择自动')
    order=tuple(i for i in range(4) if (layout or mask)>>i&1)
    if len(order) not in (1,2):order=tuple(range(4))
    count=n*len(order)
    size=count*2+4095
    backing=None
    if pool is not None:
        try:backing=pool.pop()
        except IndexError:pass
    if backing is None or c.sizeof(backing)!=size:backing=c.create_string_buffer(size)
    data=(c.c_int16*count).from_buffer(backing,-c.addressof(backing)%4096)
    if pool is not None:
        # The view owns the block until the last consumer releases it (including
        # memoryviews and ctypes pointers). Only full-overwrite callers opt in.
        import weakref
        weakref.finalize(data,pool.append,backing).atexit=False
    data.order=order
    data.rate=rate
    return data

def generate(rows,n,rate=FS,layout=0):
    if len(rows)!=4 or n not in [frames(x,rate) for x in LENGTH.values()]:
        raise ValueError('请选择合法的记录长度')
    mask=sum(1<<i for i,r in enumerate(rows) if r.enabled)
    data=allocate(n,mask,rate,layout)
    ranges=[]; actual=[]
    for i,r in enumerate(rows):
        def reject(msg):raise ValueError(f'CH{i}  {msg}')
        if not r.enabled:
            actual.append(0);ranges.append(80);continue
        shape=TYPES.index(r.wave)
        if not all(math.isfinite(x) for x in (r.hz,r.pp,r.offset,r.deg,r.duty,r.width_ns)):
            reject('参数必须为有限数值')
        dc=shape==5
        if not dc and not 0<r.hz<=200e6:reject('频率须在 0 至 200 MHz 之间')
        k=0 if dc else round(r.hz*n/rate)
        if not dc and k==0:reject('频率过低，请延长记录')
        hz=k*rate/n
        if not dc and (k>=n//2 or r.hz>=rate/2):reject('频率须低于采样率的一半')
        if hz>200e6:reject('实际频率超过 200 MHz')
        if not dc and r.pp<=0:reject('峰峰值必须大于零')
        pp=0 if dc else r.pp
        low,high=(r.offset,r.offset+pp) if shape==3 else (r.offset-pp/2,r.offset+pp/2)
        if low< -2500 or high>2500:reject('输出电平必须在 ±2500 mV 内（50 Ω）')
        amplitude=max(80,math.ceil(max(abs(low),abs(high))))
        duty=r.width_ns*1e-9*hz if shape==3 else r.duty/100 if shape==2 else .5
        if shape in (2,3) and min(duty,1-duty)*rate/hz<1-1e-10:
            reject('高低电平都必须至少占一个采样点，检查脉宽或占空比')
        rc=DLL.synth(c.addressof(data),n,data.order.index(i),shape,k,(r.deg%360)/360,duty,pp,r.offset,amplitude,len(data.order))
        if rc:reject('DAC 越界')
        if not dc and pp*32767/amplitude<2:reject('幅度太小')
        actual.append(hz);ranges.append(amplitude)
    data.quick_rows=tuple(rows)
    return data,mask,ranges,actual


