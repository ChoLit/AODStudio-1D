"""Camera adapters yield (width, height, unpacked raw counts in row-major order)."""
from array import array
import ctypes as c
import time, math
from diagnostics import log

def pco(settings):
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
    from devices import open_pco
    open_pco(lib,h,settings)
    allocated=started=changed=False
    try:
        if get('GetRecordingState'):raise ValueError('相机正采集，请先停止其他采集程序')
        if get('GetTriggerMode')!=0:raise ValueError('请将相机设为 Auto Sequence 自由运行')
        alignment=get('GetBitAlignment')
        if alignment not in (0,1):raise ValueError('未知像素对齐方式')
        delay,exp,db,eb=c.c_uint32(),c.c_uint32(),word(),word()
        call('GetDelayExposureTime',h,ref(delay),ref(exp),ref(db),ref(eb))
        call('SetDelayExposureTime',h,0,round(settings['ms']*1000),1,1)
        changed=True
        call('ArmCamera',h)
        w,y,mw,my=word(),word(),word(),word()
        call('GetSizes',h,ref(w),ref(y),ref(mw),ref(my))
        width,height=w.value,y.value
        log.info('PCO size=%dx%d alignment=%d bits=%d exposure_ms=%s',width,height,alignment,bits,settings['ms'])
        if not width*height:raise ValueError('相机尺寸无效')
        number=c.c_int16(-1)
        data=c.POINTER(word)()
        event=handle()
        size=2*width*height
        call('AllocateBuffer',h,ref(number),size,ref(data),ref(event))
        allocated=True
        call('SetRecordingState',h,1)
        started=True
        for i in range(settings['frames']):
            if settings.get('cancel') and settings['cancel'].is_set():raise RuntimeError('已取消')
            if i:time.sleep(settings['interval']/1000)
            if not c.windll.kernel32.ResetEvent(event):raise c.WinError()
            call('AddBufferEx',h,0,0,number,width,height,bits)
            status=c.windll.kernel32.WaitForSingleObject(event,5000+int(settings['ms']))
            if status:raise RuntimeError(f'PCO 等待图像失败，状态 {status}')
            driver,buffer=c.c_uint32(),c.c_uint32()
            call('GetBufferStatus',h,number,ref(buffer),ref(driver))
            if driver.value:raise RuntimeError(f'PCO 图像缓冲错误 0x{driver.value:08X}')
            frame=array('H')
            frame.frombytes(c.string_at(data,size))
            if not alignment and bits<16:
                frame=array('H',(x>>(16-bits) for x in frame))
            yield width,height,frame
    finally:
        if started:
            cleanup('SetRecordingState',0)
            cleanup('CancelImages')
        if allocated:cleanup('FreeBuffer',number)
        if changed:cleanup('SetDelayExposureTime',delay,exp,db,eb)
        cleanup('CloseCamera')

def binary_pgm(stream):
    # P5 stores 16-bit pixels most significant byte first, with no rescaling.
    import sys
    def number():
        word=bytearray()
        while True:
            ch=stream.read(1)
            if not ch:raise ValueError('PGM 文件头不完整')
            if ch==b'#':
                stream.readline()
                if word:break
            elif ch.isspace():
                if word:
                    if ch==b'\r' and stream.peek(1)[:1]==b'\n':stream.read(1)
                    break
            else:word.extend(ch)
        return int(word)
    w,h,maximum=number(),number(),number()
    if min(w,h)<1 or not 1<=maximum<=65535:raise ValueError('PGM 尺寸或灰度范围无效')
    raw=stream.read()
    if len(raw)!=w*h*(1 if maximum<256 else 2):raise ValueError('PGM 像素数与尺寸不符')
    pixels=array('H')
    if maximum<256:pixels.extend(iter(raw))
    else:
        pixels.frombytes(raw)
        if sys.byteorder=='little':pixels.byteswap()
    if max(pixels)>maximum:raise ValueError('PGM 超出标注灰度范围')
    return w,h,pixels


def files(settings):
    for name in settings['paths']:
        if str(name).lower().endswith('.pgm'):
            with open(name,'rb') as f:
                if f.read(2)==b'P5':
                    yield binary_pgm(f)
                    continue
        if str(name).lower().endswith('.asc'):
            data=array('H')
            width=height=0
            with open(name,encoding='utf-8-sig') as f:
                for line in f:
                    row=line.split()
                    if not row:continue
                    if not width:width=len(row)
                    if width!=len(row):raise ValueError('ASC 各行像素数不一致')
                    data.extend(map(int,row))
                    height+=1
            if not height:raise ValueError('ASC 图像为空')
            yield width,height,data
            continue
        try:from PIL import Image,ImageSequence
        except ImportError:raise ValueError('导入灰度图需安装 Pillow，运行 python -m pip install Pillow')
        with Image.open(name) as src:
            for im in ImageSequence.Iterator(src):
                if im.mode not in ('L','I;16','I;16L','I;16B','I'):
                    raise ValueError('需要未经伽马处理的单通道灰度图')
                yield im.width,im.height,array('H',im.getdata())

def simulate(hz,amps,base=None):
    # Fixed optical response at each frequency, with I proportional to RF amplitude squared.
    order=sorted(range(len(hz)),key=hz.__getitem__)
    gaps=[hz[j]-hz[i] for i,j in zip(order,order[1:])]
    length=30*(hz[order[-1]]-hz[order[0]])/min(gaps)
    if length>12000:raise ValueError('模拟频率跨度过大')
    width=round(length)+61
    img=array('H',[100])*(width*81)
    for k,i in enumerate(order):
        x=30+round(30*(hz[i]-min(hz))/min(gaps))
        peak=8000*(1+.28*math.cos(k*1.3))*(amps[i]/(base or amps)[i])**2
        for dx in range(-10,11):
            for dy in range(-10,11):
                img[(40+dy)*width+x+dx]+=round(peak*math.exp(-(dx*dx+dy*dy)/8))
    return width,81,img

def acquire(settings):
    src=settings['source']
    if src=='Basler':
        from devices import basler_frames
        stream=basler_frames(settings)
    elif src=='PCO pixelfly USB':stream=pco(settings)
    elif src=='图像文件':stream=files(settings)
    elif src=='自定义':
        try:from camera_custom import frames
        except ModuleNotFoundError as exc:
            if exc.name!='camera_custom':raise
            raise ValueError('请按 camera_custom_example.py 新建 camera_custom.py 并实现 frames 接口') from exc
        stream=frames(settings)
    else:raise ValueError('未知相机接口')
    count=0
    try:
        for w,h,frame in stream:
            if count==0:
                width,height=w,h
                sums=array('I',[0])*(w*h)
                peaks=array('H',[0])*(w*h)
            if (w,h)!=(width,height) or len(frame)!=w*h or count>=100:
                raise ValueError('图像尺寸不一致或帧数超过 100')
            if max(frame)>=(1<<settings['bits']):raise ValueError('像素值超出有效位数，请检查位数和对齐方式')
            for j,v in enumerate(frame):
                sums[j]+=v
                if v>peaks[j]:peaks[j]=v
            count+=1
    finally:
        if hasattr(stream,'close'):stream.close()
    if not count:raise ValueError('未获得图像')
    return width,height,sums,peaks,count



def auto_expose(settings,notify,read=acquire):
    # Probe with illuminated traps. Keep exposure fixed across signal and background.
    full=(1<<settings['bits'])-1
    ms=round(min(5.,max(.01,settings['ms'])),3)
    for attempt in range(8):
        if settings.get('cancel') and settings['cancel'].is_set():raise RuntimeError('已取消')
        probe=read(dict(settings,ms=ms,frames=1,interval=0))
        if settings.get('roi_mode')=='手动':
            from camera_controls import area_for,crop
            probe=crop(probe,area_for(probe,settings))
        top=max(probe[3])
        msg=f'自动曝光 {attempt+1} / 8   {ms:g} ms   峰值 {top} / {full}'
        log.info('AUTOEXP %s',msg)
        notify(msg)
        fraction=top/full
        if .40<=fraction<=.68:return ms
        gain=.4 if fraction>=.98 else min(4.,.54/max(fraction,.001))
        nxt=round(max(.01,min(5.,ms*gain)),3)
        if nxt==ms:
            if .2<=fraction<=.75:return ms
            break
        ms=nxt
    raise ValueError('自动曝光未找到合适亮度，请检查是否有光、坏点或杂散光，或取消自动曝光后手动设置')
