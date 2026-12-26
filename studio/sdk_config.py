"""Bind the bundled Spectrum SDK configuration helpers on the existing handle."""
import ctypes as c
from pathlib import Path
from diagnostics import log
P,I,U,L=c.c_void_p,c.c_int32,c.c_uint32,c.c_int64
class Setup(c.Structure):
    _fields_=[(k,P) for k in 'h set wide get get64 err'.split()]+[
        (k,I) for k in 'index rate channels mask ch0 ch1 ch2 ch3 segments external reg'.split()]+[
        ('rc',U),('frames',L),('loops',L)]

def configure(io,index,rate,channels,mask,ranges,segments,external=False,frames=0,loops=0):
    dll=c.CDLL(str(Path(__file__).with_name('original_core.dll').resolve()))
    fn=dll.sdkConfigure
    fn.argtypes=[c.POINTER(Setup),I]
    fn.restype=I
    s=Setup(io.h,*(c.cast(f,P) for f in (io.set32,io.set64,io.get32,io.get64,io.err)),
            index,rate,channels,mask,*ranges,segments,int(external),0,0,frames,loops)
    result=fn(c.byref(s),c.sizeof(s))
    if result==1:io.check(s.rc,f'SDK 配置 reg={s.reg}')
    if result:raise RuntimeError(f'Spectrum SDK 初始化失败 ({result})，请核对型号、时钟与通道配置')
    log.info('SDK_CONFIG rate=%d channels=%d mask=%d segments=%d trigger=%s',rate,channels,mask,segments,'EXT0' if external else 'software')
    if external:
        for reg,value in ((40110,0),(40120,0),(42320,1500),(42330,800),(40510,1),(40410,2)):
            actual=io.get(reg)
            if actual!=value:raise RuntimeError(f'EXT0 寄存器 {reg} 回读 {actual}，SDK 预期 {value}')
