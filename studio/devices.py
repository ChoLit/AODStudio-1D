"""Windows SC2 SDK enumeration and optional Basler pypylon adapter."""
import ctypes as c
from array import array
from contextlib import contextmanager
import time
from diagnostics import log

W,D=c.c_uint16,c.c_uint32
class OpenStruct(c.Structure):
    _pack_=1
    _fields_=[('size',W),('interface',W),('number',W),('at_interface',W),
              ('flags',W*10),('options',D*5),('ptr',c.c_void_p*6),('reserved',W*8)]

class CameraType(c.Structure):
    _pack_=1
    _fields_=[('size',W),('kind',W),('subtype',W),('pad',W),('serial',D),
              ('hw',D),('fw',D),('interface',W),('hw_desc',c.c_byte*622),
              ('fw_desc',c.c_byte*642),('reserved',W*39)]

def identity(lib,h):
    info=CameraType()
    info.size=c.sizeof(info)
    if lib.PCO_GetCameraType(h,c.byref(info)) or not info.serial:
        raise RuntimeError('无法核对 PCO 序列号')
    name=c.create_string_buffer(40)
    model=f'0x{info.kind:04X}'
    if hasattr(lib,'PCO_GetCameraName') and not lib.PCO_GetCameraName(h,name,40):
        model=name.value.decode('ascii','replace').strip() or model
    return dict(vendor='PCO',model=model,serial=str(info.serial),interface=info.interface)

def open_ex(lib,h,interface,index):
    spec=OpenStruct()
    spec.size=c.sizeof(spec)
    spec.interface=interface
    spec.number=spec.at_interface=index
    return lib.PCO_OpenCameraEx(c.byref(h),c.byref(spec))

def find_pco(dll=None):
    from native_lib import resolve,PCO
    lib=resolve(PCO)
    seen=set()
    for interface in (6,8,5,11,2,4,7,3,1):
        for index in range(64):
            h=c.c_void_p()
            rc=open_ex(lib,h,interface,index)
            if rc:
                if rc&0x80002001==0x80002001:continue
                break
            try:info=identity(lib,h)
            finally:lib.PCO_CloseCamera(h)
            if info['serial'] in seen:break
            seen.add(info['serial'])
            yield dict(info,index=index,interface=interface)

def open_pco(lib,h,settings):
    cam=settings.get('camera_id')
    if not cam:
        rc=lib.PCO_OpenCamera(c.byref(h),0)
        if rc:raise RuntimeError(f'PCO_OpenCamera 0x{rc & 0xffffffff:08X}')
        return
    if cam['vendor']!='PCO':raise ValueError('PCO 接口与所选设备不符')
    spec=OpenStruct()
    spec.size=c.sizeof(spec)
    spec.interface=0x8002
    spec.options[0],spec.options[1]=cam['interface'],int(cam['serial'])
    if lib.PCO_OpenCameraEx(c.byref(h),c.byref(spec)):
        # Older SC2 versions may only support opening by interface and index.
        if open_ex(lib,h,cam['interface'],cam['index']):raise RuntimeError('指定 PCO 无法打开，请重新扫描')
    try:
        actual=identity(lib,h)
        if actual['serial']!=cam['serial']:raise RuntimeError('PCO 序列号已变化，未采集，请重新扫描')
        log.info('PCO selected %s',actual)
    except Exception:
        lib.PCO_CloseCamera(h)
        raise

def pylon_api():
    try:from pypylon import pylon
    except ImportError as exc:raise RuntimeError('Basler 需要 pylon 驱动和 pypylon') from exc
    return pylon

def find_basler():
    factory=pylon_api().TlFactory.GetInstance()
    for d in factory.EnumerateDevices():
        if d.GetSerialNumber():
            yield dict(vendor='Basler',model=d.GetModelName(),serial=d.GetSerialNumber())

@contextmanager
def basler(settings):
    cam=settings.get('camera_id')
    if not cam or cam['vendor']!='Basler':raise ValueError('请先扫描并选择 Basler 相机')
    api=pylon_api()
    factory=api.TlFactory.GetInstance()
    matches=[d for d in factory.EnumerateDevices() if d.GetSerialNumber()==cam['serial'] and d.GetModelName()==cam['model']]
    if len(matches)!=1:raise RuntimeError('指定 Basler 不在线或不唯一，请重新扫描')
    device=api.InstantCamera(factory.CreateDevice(matches[0]))
    device.Open()
    exposure=None
    previous=None
    try:
        if device.GetDeviceInfo().GetSerialNumber()!=cam['serial']:raise RuntimeError('Basler 序列号不匹配')
        fmt=device.PixelFormat.GetValue()
        if fmt not in ('Mono8','Mono10','Mono12','Mono14','Mono16') or int(fmt[4:])!=settings['bits']:
            raise ValueError(f'当前像素格式 {fmt}，请选择未打包 Mono 格式并匹配有效位数')
        for key in ('ExposureAuto','GainAuto','TriggerMode'):
            if hasattr(device,key) and getattr(device,key).GetValue()!='Off':
                raise ValueError(f'请先关闭 Basler {key}')
        exposure=device.ExposureTime if hasattr(device,'ExposureTime') else device.ExposureTimeAbs
        previous=exposure.GetValue()
        log.info('Basler selected %s format=%s',cam,fmt)
        def frames(ms,count,interval=0):
            exposure.SetValue(ms*1000)
            for i in range(count):
                if settings.get('cancel') and settings['cancel'].is_set():raise RuntimeError('已取消')
                if i and interval:time.sleep(interval/1000)
                result=device.GrabOne(int(ms)+5000)
                try:
                    if not result.GrabSucceeded():raise RuntimeError('Basler 采集失败 '+result.GetErrorDescription())
                    img=result.Array
                    if img.ndim!=2:raise ValueError('要求单色原始图像')
                    h,w=img.shape
                    data=array('H')
                    data.frombytes(img.astype('<u2',copy=False).tobytes())
                    yield w,h,data
                finally:result.Release()
        yield frames
    finally:
        try:
            if previous is not None:exposure.SetValue(previous)
        finally:device.Close()

def basler_frames(settings):
    with basler(settings) as frames:
        yield from frames(settings['ms'],settings['frames'],settings['interval'])

def scan_cameras(dll):
    entries=[]
    notes=[]
    for label,fn in [('Basler',find_basler),('PCO',find_pco)]:
        try:entries.extend(fn())
        except Exception as exc:
            notes.append(f'{label} {exc}')
            log.warning('SCAN %s %s',label,exc)
    return entries,notes

