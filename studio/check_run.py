"""One diagnostic session. No Tk calls, no persistent changes to editor data."""
from pathlib import Path
from contextlib import ExitStack
from datetime import datetime
import logging, json, platform, sys, traceback, time, math, shutil, zlib, hashlib
from statistics import pstdev, mean
from diagnostics import log
import spectrum as sp

HOME=Path(__file__).resolve().parent

def feedback_check(line):
    from trap_feedback import Feedback
    from feedback import axis_fit
    raw=[[x*y for x in (.76,.96,1.16,1.29)] for y in ([1] if line else [.85,1,1.17])]
    if line:
        sx=Feedback(.4,.02,.25).step([1.]*4,raw[0])[2]
        sy=[1]
    else:
        fit=axis_fit(raw,.4)
        sx,sy=fit['x_scale'],fit['y_scale']
    before=sum(raw,[])
    after=[v*(a*b)**2 for row,b in zip(raw,sy) for v,a in zip(row,sx)]
    r,s=[100*pstdev(v)/mean(v) for v in (before,after)]
    if len(after)!=len(before) or not 0<=s<r:raise ValueError('模拟反馈未改善')
    return f'模拟光强 RMS {r:.2f}% → {s:.2f}%'

def run(opt,player,index,cancel,emit,confirm,root=None):
    path=(root or HOME/'results')/datetime.now().strftime('selfcheck_%Y%m%d_%H%M%S_%f')
    saving=opt.get("save_results",True)
    if saving:path.mkdir(parents=True)
    handler=logging.FileHandler(path/'session.log',encoding='utf8') if saving else logging.NullHandler()
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(handler)
    rows=[]
    report=dict(version='1.21.0',options=opt,index=index,steps=rows,python=sys.version,os=sys.platform)
    retained=player.connected
    writing=opt['prepare'] or opt['output'] or opt['link']
    packet=None
    def step(name,fn,skip='',mandatory=False):
        start=time.perf_counter()
        state='PASS'
        emit(name,'RUN','')
        try:
            if skip or (cancel.is_set() and not mandatory):
                state='SKIP'
                detail=skip or '已中止'
            else:detail=fn()
        except Exception as exc:
            state='FAIL'
            detail=str(exc) or type(exc).__name__
            report.setdefault('errors',[]).append(traceback.format_exc())
            log.exception('CHECK %s',name)
        rows.append(dict(name=name,result=state,detail=detail,ms=round((time.perf_counter()-start)*1000,2)))
        log.info('CHECK %s',rows[-1])
        emit(name,state,detail)
        return state=='PASS'

    def environment():
        report.update(os=platform.platform(),sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest()
            for pat in ('*.py','*.dll') for p in HOME.glob(pat)})
        return f"Studio 1.21.0 / Python {platform.python_version()} / {platform.machine()}"
    def quick():
        from generator import generate,defaults
        data,mask,_,_=generate(defaults(),51200)
        if mask!=15 or len(data)!=204800 or any(not any(data[i:4096:4]) for i in range(4)):
            raise ValueError('四路交织或输出数据异常')
        return f'正弦、三角、方波、脉冲 CRC32 {zlib.crc32(data):08X}'
    def waveform():
        nonlocal packet
        from auto25 import packet_for
        if 'array_error' in opt:raise ValueError(opt['array_error'])
        pkt,m=packet_for(opt['cfg'])
        data,mask,_,freq=pkt
        n=m['frames']
        report.update(wave=m,crc32=f'{zlib.crc32(data):08X}')
        notes=[]
        for i,a in enumerate(m['axes']):
            if not a['enabled']:continue
            if not 0<a['rms_codes']<=a['peak_codes']<=32768:raise ValueError(f'CH{i} 峰值或 RMS 异常')
            if any(abs(k-round(k))>1e-6 for k in (f*n/data.rate for f in freq[i])):raise ValueError(f'CH{i} 周期不闭合')
            a['PAPR_dB']=20*math.log10(a['peak_codes']/a['rms_codes'])
            notes.append(f"CH{i} {a['peak_mV']:.2f} mV峰值 / {a['PAPR_dB']:.2f} dB")
        packet=pkt
        return f"{n} 点/路，周期闭合，"+'，'.join(notes)
    def registers(key,mask):
        status=player.io.get(sp.STATUS)
        enabled=[player.io.get(sp.ENABLE+100*i) for i in range(4)]
        report[key]=dict(status=status,enable=enabled)
        if enabled!=[(mask>>i)&1 for i in range(4)]:raise RuntimeError(f'输出使能异常 {enabled}，请核查板卡')
        if mask:
            if not status&sp.TRIGGERED or status&sp.READY:raise RuntimeError('未处于播放状态')
        elif not status&sp.READY:raise RuntimeError('板卡未空闲')
        return f'状态 0x{status:X}，使能 {enabled}'
    def probe():
        if player.running or (retained and player.index!=index):raise RuntimeError('请先停止输出并核对所选板卡')
        report['serial']=player.probe(index)
        return f'M4i.6622-x8 / SN {player.serial}，'+registers('before',0)
    def prepare():
        try:
            player.prepare(index,packet,cancel)
            return registers('prepared',0)
        finally:report['prepare_ms']=player.last_timing.copy()
    cameras=ExitStack()
    take=None
    def camera_frame(key):
        nonlocal take
        from burst import camera
        if 'camera_error' in opt:raise ValueError(opt['camera_error'])
        d=opt['camera']
        if opt['link'] and d['ms']*.001+.2>=opt['duration']:
            raise ValueError('请缩短曝光或增加播放时长，预留至少 200 ms')
        if take is None:take=cameras.enter_context(camera(dict(d,cancel=cancel)))
        frame=take(d['ms'],1)
        w,h,z,top,n=frame
        if not w*h or len(z)!=w*h or n!=1:raise ValueError('相机帧无效')
        report[key]=dict(width=w,height=h,peak=top)
        frames[key]=frame
        return f"{d['camera_label']}，{w}×{h}，{d['ms']:g} ms，峰值 {top}"
    frames={}
    def replay():
        try:
            player.play_finite(index,packet,cancel,report['loops'])
            start=time.monotonic()
            info=registers('playing',packet[1])
            if opt['link'] and not cancel.wait(.15):
                camera_frame('lit')
                registers('exposed',packet[1])
            cancel.wait(max(0,report['seconds']-(time.monotonic()-start)))
            if cancel.is_set():raise RuntimeError('播放已中止')
            return f"{report['loops']} 周期，{report['seconds']:.4f} s，{info}"
        finally:
            try:player.stop()
            finally:report['play_ms']=player.last_timing.copy()
    def compare():
        dark,lit=frames['dark'],frames['lit']
        if dark[:2]!=lit[:2]:raise ValueError('前后图像尺寸不同')
        ceiling=(1<<opt['camera']['bits'])-1
        if max(dark[3],lit[3])>=ceiling:raise ValueError('图像饱和，请降低曝光')
        from statistics import median
        stride=max(1,len(lit[2])//8192)
        sample=[a-b for a,b in zip(lit[2][::stride],dark[2][::stride])]
        center=median(sample)
        noise=1.4826*median(abs(v-center) for v in sample)
        threshold=max(5,ceiling*.002,6*noise+max(center,0))
        count=sum(a-b>threshold for a,b in zip(lit[2],dark[2]))
        report['response']=dict(threshold=threshold,pixels=count)
        if count<4:raise ValueError('未检测到明显增亮，请检查光路、曝光或触发时序')
        return f'{count} 像素明显增亮（仅作光路响应判断）'
    def execute():
        step('运行环境',environment)
        if opt['wave']:step('快速波形 · 标准四路',quick)
        if opt['wave'] or writing:step('当前静态阵列',waveform)
        if opt['uniform']:
            step('一维均匀化',lambda:feedback_check(True))
            step('二维均匀化',lambda:feedback_check(False))
        board_ok=step('板卡自检',probe) if opt['board'] or writing else False
        cam_ok=step('相机自检 · 单帧',lambda:camera_frame('dark')) if opt['camera_test'] or opt['link'] else False
        if not writing:return
        reason='' if board_ok and packet else '板卡或静态阵列未通过'
        if opt['link'] and not cam_ok:reason='联动前相机自检未通过'
        playing=opt['output'] or opt['link']
        if not reason and not cancel.is_set():
            lines=[f'spcm{index}  M4i.6622-x8 / SN {player.serial}']
            if opt['prepare']:lines.append('预初始化将改写板卡配置，关闭全部输出。')
            if playing:
                m=report['wave']
                period=m['frames']/m['fs_Hz']
                loops=int(opt['duration']/period)
                if not 1<=loops<=0xfffff:raise ValueError('播放周期数无效')
                report.update(loops=loops,seconds=loops*period)
                lines.append(f"Sequence 播放当前静态阵列 {loops} 周期，共 {loops*period:.4f} 秒，按 50 Ω 估算")
                for i,f in enumerate(packet[3]):
                    if f:lines.append(f"CH{i}  {min(f)/1e6:g}–{max(f)/1e6:g} MHz  峰值 {m['axes'][i]['peak_mV']:.2f} mV  量程 ±{packet[2][i]} mV")
                if opt['link']:lines.append('播放期间拍摄一帧。')
                lines.append('确认负载、功放和光路允许上述输出。结束后关闭四路。')
            report['confirmation']=lines
            if not confirm('\n'.join(lines)):reason='未确认，未写入板卡'
        if opt['prepare'] and not step('板卡预初始化',prepare,reason):reason=reason or '预初始化未通过'
        if playing:
            played=step('DMA 与限时播放',replay,reason)
            if opt['link']:step('光路响应',compare,'' if played else '未完成联动拍摄')
        if 'play_ms' in report or 'prepare_ms' in report:
            def verify_off():
                if not player.connected:raise RuntimeError('连接已断开，关断回读不可用，请核查设备')
                return registers('after',0)
            step('关断回读',verify_off,mandatory=True)
    try:
        try:
            with cameras:execute()
        except Exception as exc:
            def failed(error=exc):raise error
            step('自检流程',failed,mandatory=True)
        finally:
            if not retained and player.connected and not player.running:
                step('释放临时连接',lambda:player.disconnect() or '已断开',mandatory=True)
        if not saving:
            report["cancelled"]=cancel.is_set()
            return None,report
        for key,frame in frames.items():
            from survey import save_pgm
            step('保存 '+key,lambda:save_pgm(path/(key+'.pgm'),frame) or key+'.pgm',mandatory=True)
        report['cancelled']=cancel.is_set()
        (path/'checks.txt').write_text('\n'.join(f"{r['name']} ...... {r['result']}    {r['detail']}" for r in rows),encoding='utf-8-sig')
        (path/'summary.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    finally:
        log.removeHandler(handler)
        handler.close()
    shutil.make_archive(str(path),'zip',path)
    return path,report
