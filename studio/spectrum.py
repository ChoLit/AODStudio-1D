"""Spectrum M4i.6622-x8 standard and sequence replay. Constants from Spectrum c_header/regs.h."""
import ctypes as c
from diagnostics import log
from pathlib import Path
import os
import time

CMD,STATUS,TYPE,SERIAL=100,110,2000,2030
BPS,CHANNELS,CHCOUNT=1120,11000,11001
MODE,MEM,LOOPS,RATE,CLOCKOUT,CLOCK=9500,10000,10020,20000,20110,20200
AMP,ENABLE,LEVEL,TRIG_OR,TRIG_AND,TIMEOUT=30010,30091,206020,40410,40430,295130
RESET,APPLY,START,TRIGGER,STOP,DMA,WAIT,ABORT=1,2,4,8,64,65536,131072,262144
READY,TRIGGERED=4,2
STD_SINGLE=0x100  # SPC_REP_STD_SINGLE, loops=0 repeats indefinitely
MODEL=0x76622
I,U,P,Q=c.c_int32,c.c_uint32,c.c_void_p,c.c_uint64

class Sequence:
    # Spectrum spcm_core/regs.py
    FEATURES,SEQUENCE_FEATURE,SEQUENCE=2120,0x1000,0x40000
    STEP,MAXSEG,WRITESEG,STARTSTEP,SIZE,POSITION=340000,349910,349920,349930,349940,349950
    
    @staticmethod
    def step(segment,next_step):
        # SPCSEQ_ENDLOOPALWAYS, loop count 1. A self-jump reloads the entry.
        return (1<<32)|(next_step<<16)|segment
    
class Driver:
    def __init__(self):
        from native_lib import resolve,AWG
        dll=resolve(AWG)
        def bind(name,ret,*args):
            func=getattr(dll,'spcm_'+name)
            func.restype=ret
            func.argtypes=list(args)
            return func
        self.open=bind('hOpen',P,c.c_char_p)
        self.close=bind('vClose',None,P)
        self.err=bind('dwGetErrorInfo_i32',U,P,P,P,P)
        self.get32=bind('dwGetParam_i32',U,P,I,c.POINTER(I))
        self.get64=bind('dwGetParam_i64',U,P,I,c.POINTER(c.c_int64))
        self.set32=bind('dwSetParam_i32',U,P,I,I)
        self.set64=bind('dwSetParam_i64',U,P,I,c.c_int64)
        self.transfer=bind('dwDefTransfer_i64',U,P,U,U,U,P,Q,Q)
        self.h=None
    def check(self,rc,op):
        if rc:
            buf=c.create_string_buffer(1024)
            self.err(self.h,None,None,buf)
            raise RuntimeError(f'{op} (0x{rc:X}) {buf.value.decode("mbcs","replace")}')
    def connect(self,index):
        log.info('OPEN /dev/spcm%d',index)
        self.h=self.open(f'/dev/spcm{index}'.encode())
        if not self.h:
            buf=c.create_string_buffer(1024)
            rc=self.err(None,None,None,buf)
            raise RuntimeError(f'无法打开 spcm{index} (0x{rc:X}) {buf.value.decode("mbcs","replace")}')
    def disconnect(self):
        if self.h:self.close(self.h)
        self.h=None
    def get(self,reg):
        value=self.get_quiet(reg)
        if reg!=STATUS:log.info('READ reg=%s value=%d',reg,value)
        return value
    def get_quiet(self,reg):
        if 340000<=reg<=348191:
            value=c.c_int64()
            self.check(self.get64(self.h,reg,c.byref(value)),f'读步骤 {reg}')
            return value.value & 0xffffffffffffffff
        v=I()
        self.check(self.get32(self.h,reg,c.byref(v)),f'读寄存器 {reg}')
        return v.value
    def put(self,reg,value):
        log.info('WRITE reg=%s value=%d',reg,value)
        self.put_quiet(reg,value)
    def put_quiet(self,reg,value):
        fn=self.set64 if reg in (MEM,LOOPS,RATE,349940) or 340000<=reg<=348191 else self.set32
        self.check(fn(self.h,reg,value),f'写寄存器 {reg} = {value}')
    def define(self,data):
        self.check(self.transfer(self.h,1000,0,0,c.addressof(data),0,c.sizeof(data)),'定义 DMA')

def card_label(index,model,serial):
    name='M4i.6622-x8' if model==MODEL else f'Spectrum 0x{model:X}'
    return f'{index}：{name} / SN {serial}'

def discover_cards(driver=None):
    io=driver or Driver()
    found={}
    for index in range(16):
        try:
            io.connect(index)
            found[index]=(io.get(TYPE),io.get(SERIAL))
        except (OSError,RuntimeError) as exc:log.debug('Scan spcm%d %s',index,exc)
        finally:io.disconnect()
    return found

class Player:
    def __init__(self,backend=None):
        self.io=backend
        self.running=False
        self.owned=False
        self.connected=False
        self.index=self.serial=None
        self.config={}
        self.sequence=False
        self.last_scan=False
        self.active_packet=None
        self.confirmed=None
        self.shutdown_error=False
        self.last_timing={}
        self.expected={}
    def identify(self,index):
        if self.connected:
            if index==self.index:
                if self.io.get(TYPE)!=MODEL or self.io.get(SERIAL)!=self.serial:
                    raise RuntimeError('设备身份变化，请重新连接')
                return self.serial
            self.disconnect()
        if not self.io:self.io=Driver()
        self.io.connect(index)
        self.connected=True
        model=self.io.get(TYPE)
        if model!=MODEL:raise RuntimeError(f'型号 0x{model:X} 与 M4i.6622-x8 不符，未配置')
        self.index=index
        self.serial=self.io.get(SERIAL)
        if index in self.expected and self.expected[index]!=(model,self.serial):
            raise RuntimeError('板卡序列号与列表不符，请重新扫描板卡')
        log.info('IDENTIFIED device=spcm%d model=0x%X serial=%d',index,model,self.serial)
        return self.serial
    def probe(self,index):
        if self.running:raise RuntimeError('播放中')
        try:
            sn=self.identify(index)
            log.info("Connection retained for monitoring")
            return sn
        except Exception:
            self.disconnect()
            raise
    def _close(self):
        if self.connected:
            self.io.disconnect()
            log.info('CLOSE')
        self.active_packet=None
        self.confirmed=None
        self.connected=self.running=self.owned=False
        self.index=self.serial=None
        self.config.clear()
    def disconnect(self):
        try:self.stop()
        finally:self._close()
    def stop(self):
        if not self.owned:return
        begin=time.perf_counter()
        errors=[]
        log.info('STOP card, abort DMA, disable CH0..CH3')
        commands=[(CMD,STOP|ABORT)]
        if self.sequence:commands.append((CMD,RESET))
        else:commands.extend([(ENABLE+i*100,0) for i in range(4)]+[(CMD,APPLY)])
        for reg,val in commands:
            try:self.io.put(reg,val)
            except Exception as e:
                log.exception('Shutdown register failed reg=%d',reg)
                errors.append(str(e))
        self.active_packet=None
        self.confirmed=None
        self.running=self.owned=False
        if self.sequence:
            self.config.clear()
            try:
                if not self.io.get(STATUS)&READY or any(self.io.get(ENABLE+100*i) for i in range(4)):
                    errors.append('Sequence 复位后未确认关断')
            except Exception as exc:errors.append(str(exc))
        self.shutdown_error=bool(errors)
        if errors:
            self._close()
            raise RuntimeError('停止或关断未确认，请核查仪器。'+errors[0])
        if not self.sequence:self.config.update({ENABLE+i*100:0 for i in range(4)})
        log.info('STOP and output-disable commands accepted; retained spcm%d elapsed_ms=%.3f',
                 self.index,(time.perf_counter()-begin)*1000)
    def prepare(self,index,packet,cancel):
        return self._run(index,packet,cancel,True)
    def stop_after_failure(self,source):
        try:self.stop()
        finally:
            self.config.clear()
            log.warning('RECOVERY source=%s cleared config; next setup requires RESET + full register writes',source)

    def check_replay(self,packet,stage,*,compact=False):
        # Called on the same worker that owns the card, never by the GUI timer.
        if not (self.connected and self.running and self.owned and self.active_packet is packet):
            raise RuntimeError(f'{stage}：当前播放记录与本轮波形不符，已中止采集')
        read=getattr(self.io,'get_quiet',self.io.get) if compact else self.io.get
        state=read(STATUS)
        flags=[read(ENABLE+100*i) for i in range(4)]
        enabled=sum(int(v==1)<<i for i,v in enumerate(flags))
        expected=packet[1]
        log.info('REPLAY CHECK %s status=0x%08X enabled=%s expected=0x%X',stage,state,flags,expected)
        if state&READY or not state&TRIGGERED or enabled!=expected:
            raise RuntimeError(f'{stage}：板卡未持续播放或通道使能异常，状态 0x{state:X}，实际 0x{enabled:X}，预期 0x{expected:X}，请检查输出')
    def play(self,index,packet,cancel):
        return self._run(index,packet,cancel,False)
    def play_finite(self,index,packet,cancel,loops):
        if type(loops)!=int or not 1<=loops<=0xfffff:raise ValueError('自检循环次数无效')
        return self._run(index,packet,cancel,False,loops)
    def _run(self,index,packet,cancel,prepare,loops=0):
        if self.running:raise RuntimeError('先停止当前播放')
        data,mask,ranges,_=packet
        from generator import RATES
        order=getattr(data,'order',())
        rate=getattr(data,'rate',None)
        if rate not in [r*1000000 for r in RATES]:raise ValueError('采样率无效')
        active=tuple(i for i in range(4) if mask>>i&1)
        if len(order) not in (1,2,4) or order!=tuple(i for i in range(4) if i in order) or not set(active)<=set(order):raise ValueError('交织顺序无效')
        width=len(order)
        channels=sum(1<<i for i in order)
        if not prepare and not 1<=mask<=15:raise ValueError('至少开启一路')
        if not isinstance(data,c.Array) or data._type_!=c.c_int16 or len(data)%(32*width) or not len(data):
            raise ValueError('交织数据长度无效')
        if len(ranges)!=4 or any(not 80<=a<=2500 for a in ranges):
            raise ValueError('无效的输出量程')
        if prepare:mask=0
        sq=Sequence
        sequence=bool(loops) or not hasattr(data,'quick_rows')
        if sequence and len(data)//width<192:raise ValueError('Sequence 段至少需要 192 个采样点')
        warm=self.connected and self.index==index and bool(self.config) and self.sequence==sequence
        scan=hasattr(data,'pattern')
        transition=warm and self.last_scan and not scan
        if transition:
            log.info('SCAN EXIT: reset before non-raster upload')
            warm=False
        phase='warm' if warm else 'cold'
        begin=prev=time.perf_counter()
        timing=self.last_timing={}
        def mark(name):
            nonlocal prev
            now=time.perf_counter()
            timing[name]=(now-prev)*1000
            prev=now
        def checkpoint():
            if cancel.is_set():raise RuntimeError('已取消')
        try:
            serial=self.identify(index)
            io=self.io
            before=io.get(STATUS)
            mark('identify')
            log.info('BEFORE status=0x%08X path=%s',before,phase)
            if not before&READY:raise RuntimeError('板卡未空闲，未接管已有任务')
            checkpoint()
            prev=time.perf_counter()
            if sequence and not io.get(sq.FEATURES)&sq.SEQUENCE_FEATURE:
                raise RuntimeError('板卡未授权 Sequence Replay')
            if not warm:
                io.put(CMD,RESET)
                self.config.clear()
            self.sequence=sequence
            self.owned=True
            mark('reset')
            if warm:timing['reset']=0.0
            desired={TIMEOUT:5000,CHANNELS:channels,MODE:sq.SEQUENCE if sequence else STD_SINGLE,
                     CLOCK:1,RATE:rate,CLOCKOUT:0,TRIG_OR:1,TRIG_AND:0}
            if sequence:desired.update({sq.MAXSEG:4,sq.STARTSTEP:0})
            else:desired.update({MEM:len(data)//width,LOOPS:loops})
            for i,amplitude in enumerate(ranges):
                desired[LEVEL+i]=16
                desired[AMP+100*i]=amplitude
                desired[ENABLE+100*i]=(mask>>i)&1
            changed={r:v for r,v in desired.items() if self.config.get(r)!=v}
            log.info('CONFIG path=%s changed=%s',phase,list(changed))
            checkpoint()
            if changed and isinstance(io,Driver) and (not warm or any(r not in [ENABLE+100*i for i in range(4)] for r in changed)):
                from sdk_config import configure
                configure(io,index,rate,channels,mask,ranges,4 if sequence else 0,frames=len(data)//width,loops=loops)
            else:
                for reg,value in changed.items():io.put(reg,value)
            mark('configure')
            if changed and not sequence:io.put(CMD,APPLY)
            mark('apply')
            if not changed:timing['apply']=0.0
            checks=[(sq.MAXSEG,4),(sq.STARTSTEP,0),(TRIG_OR,1)] if sequence else [(MEM,len(data)//width)]
            for r,v in [(CHANNELS,channels),(CHCOUNT,width),(BPS,2),(RATE,rate)]+checks+[(AMP+i*100,a) for i,a in enumerate(ranges)]:
                if io.get(r)!=v:raise RuntimeError(f'寄存器 {r} 回读异常，未启动')
            if io.get(MODE)!=desired[MODE]:raise RuntimeError('播放模式回读不符，未启动')
            if not sequence and io.get(LOOPS)!=loops:
                raise RuntimeError('循环次数回读不符，未启动')
            for i in range(4):
                if io.get(ENABLE+100*i)!=((mask>>i)&1):
                    raise RuntimeError(f'CH{i} 使能回读异常，未启动')
            mark('verify')
            self.config=desired
            self.last_scan=scan
            checkpoint()
            log.info('REPLAY %s software_trigger loops=%d order=%s rate=%d frames=%d bytes=%d int16','SEQUENCE' if sequence else 'STD_SINGLE',loops,order,rate,len(data)//width,c.sizeof(data))
            if prepare:
                self.owned=False  # output enable registers are all zero
                return serial
            log.info('CONFIG verified. DMA begin bytes=%d',c.sizeof(data))
            prev=time.perf_counter()
            if getattr(data,'wave_crc',None) is not None or transition:
                from zlib import crc32
                digest=crc32(data)
                if digest!=getattr(data,'wave_crc',digest):raise RuntimeError('待上传波形 CRC 已改变，请重新生成')
                log.info('DMA SOURCE raster=%s frames=%d CRC32=%08X',scan,len(data)//width,digest)
            if sequence:
                io.put(sq.WRITESEG,0)
                io.put(sq.SIZE,len(data)//width)
            io.define(data)
            io.put(CMD,DMA|WAIT)
            if sequence:
                checkpoint()
                # END ends finite self-check in hardware. Otherwise hold Step 0.
                word=((0x80000000|loops)<<32) if loops else sq.step(0,0)
                io.put(sq.STEP,word)
                if io.get(sq.STEP)!=word:raise RuntimeError('Sequence 步骤回读不符，未启动')
            mark('dma')
            log.info('DMA complete elapsed_ms=%.3f',timing['dma'])
            checkpoint()
            prev=time.perf_counter()
            io.put(CMD,START|TRIGGER)
            for _ in range(50):
                if cancel.is_set():raise RuntimeError('已取消')
                state=io.get(STATUS)
                log.info('START readback status=0x%08X',state)
                if state&TRIGGERED and not state&READY:
                    mark('start')
                    self.active_packet=None if loops else packet
                    self.confirmed=(packet,loops)
                    self.shutdown_error=False
                    self.running=True
                    return serial
                time.sleep(.01)
            raise RuntimeError('没有确认板卡进入播放状态')
        except Exception as exc:
            log.info('Aborting setup: %s',exc)
            self.disconnect()
            raise
        finally:
            timing['total']=(time.perf_counter()-begin)*1000
            log.info('TIMING action=%s path=%s %s','prepare' if prepare else 'play',phase,
                     ' '.join(f'{k}_ms={v:.3f}' for k,v in timing.items()))


