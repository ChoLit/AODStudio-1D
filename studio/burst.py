from native_lib import Native,resolve
"""Camera adapters yield (width, height, unpacked raw counts in row-major order)."""
from array import array
import ctypes as c
import time, math
from diagnostics import log

from pathlib import Path
fast=Native('fast.dll')
P,I=c.c_void_p,c.c_int
fast.accumulate14.argtypes=[P,P,I,I]
fast.mean16.argtypes=[P,P,I,I]
fast.mean16.restype=None
fast.locate.argtypes=[P,I,I,I,I,I]

_view=Native('camera_view.dll')
_view.collect_max.argtypes=[P,P,I,I]
_view.collect_max.restype=None

from contextlib import contextmanager
@contextmanager
def camera(settings):
    from devices import open_pco,basler
    def peak_map(count,size):
        if count>1 and settings.get('roi_mode','全图')!='全图':return array('H',[0])*size
        return None
    if (settings.get('camera_id') or {}).get('vendor')=='Basler':
        with basler(settings) as frames:
            def take(ms,count):
                sums=None
                top=0
                for w,h,raw in frames(ms,count):
                    if sums is None:
                        take.pixel_max=peak_map(count,w*h)
                        size=(w,h)
                        sums=array('I',[0])*(w*h)
                    if size!=(w,h) or len(raw)!=w*h:raise ValueError('Basler 图像尺寸变化')
                    if take.pixel_max is not None:_view.collect_max(raw.buffer_info()[0],take.pixel_max.buffer_info()[0],w*h,0)
                    top=max(top,fast.accumulate14(raw.buffer_info()[0],sums.buffer_info()[0],len(sums),0))
                if top>=1<<settings['bits']:raise ValueError('Basler 数据超出有效位')
                return w,h,sums,top,count
            yield take
        return
    from native_lib import resolve,PCO
    lib=resolve(PCO)
    word=c.c_uint16
    handle=c.c_void_p
    ref=c.byref
    h=handle()
    def call(name,*args):
        code=getattr(lib,'PCO_'+name)(*args)
        if code:raise RuntimeError(f'PCO_{name} 0x{code & 0xffffffff:08X}')
    def get(name):
        value=word()
        call(name,h,ref(value))
        return value.value
    def cleanup(name,*args):
        try:call(name,h,*args)
        except Exception:log.exception('PCO cleanup %s',name)
    bits=settings['bits']
    open_pco(lib,h,settings)
    allocated=started=changed=False
    try:
        if get('GetRecordingState'):raise ValueError('相机正采集，请先停止其他采集程序')
        if get('GetTriggerMode')!=0:raise ValueError('请将相机设为 Auto Sequence 自由运行')
        alignment=get('GetBitAlignment')
        if alignment not in (0,1):raise ValueError('未知像素对齐方式')
        delay,exp,db,eb=c.c_uint32(),c.c_uint32(),word(),word()
        call('GetDelayExposureTime',h,ref(delay),ref(exp),ref(db),ref(eb))
        w,y,mw,my=word(),word(),word(),word()
        call('GetSizes',h,ref(w),ref(y),ref(mw),ref(my))
        width,height=w.value,y.value
        log.info('PCO size=%dx%d alignment=%d bits=%d exposure_ms=%s',width,height,alignment,bits,settings.get('ms','per-burst'))
        if not width*height:raise ValueError('相机尺寸无效')
        number=c.c_int16(-1)
        data=c.POINTER(word)()
        event=handle()
        size=2*width*height
        if bits<=8:raise ValueError('PCO 连续采集需要 16 位容器，请确认相机输出格式')
        last_ms=None
        def burst(ms,count):
            nonlocal allocated,started,changed,last_ms
            if ms!=last_ms:
                call('SetDelayExposureTime',h,0,round(ms*1000),1,1)
                changed=True
                last_ms=ms
            call('ArmCamera',h)
            if not allocated:
                call('AllocateBuffer',h,ref(number),size,ref(data),ref(event))
                allocated=True
            sums=array('I',[0])*(width*height)
            top=0
            burst.pixel_max=peak_map(count,width*height)
            call('SetRecordingState',h,1)
            started=True
            for _ in range(count):
                if settings['cancel'].is_set():raise RuntimeError('已取消')
                if not c.windll.kernel32.ResetEvent(event):raise c.WinError()
                call('AddBufferEx',h,0,0,number,width,height,bits)
                status=c.windll.kernel32.WaitForSingleObject(event,5000+int(ms))
                if status:raise RuntimeError(f'PCO 等待图像失败，状态 {status}')
                driver,buffer=c.c_uint32(),c.c_uint32()
                call('GetBufferStatus',h,number,ref(buffer),ref(driver))
                if driver.value:raise RuntimeError(f'PCO 图像缓冲错误 0x{driver.value:08X}')
                if burst.pixel_max is not None:_view.collect_max(data,burst.pixel_max.buffer_info()[0],width*height,0 if alignment else 16-bits)
                peak=fast.accumulate14(data,sums.buffer_info()[0],len(sums),0 if alignment else 16-bits)
                if peak>=(1<<bits):raise ValueError('PCO 位对齐错误')
                top=max(top,peak)
            call('SetRecordingState',h,0)
            call('CancelImages',h)
            started=False
            log.info('PCO burst ms=%s frames=%d top=%s',ms,count,top)
            return width,height,sums,top,count
        yield burst
    finally:
        if started:
            cleanup('SetRecordingState',0)
            cleanup('CancelImages')
        if allocated:cleanup('FreeBuffer',number)
        if changed:cleanup('SetDelayExposureTime',delay,exp,db,eb)
        cleanup('CloseCamera')

