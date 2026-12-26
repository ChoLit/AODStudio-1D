"""Static array session and amplitude updates, no device I/O at import."""
from array import array
from copy import deepcopy
from pathlib import Path
from datetime import datetime
from statistics import mean
import time
import csv, json, math, hashlib, sys, threading
from array_wave import build
from grid_measure import relative_rms
from intensity_2d import analyze
from spectrum import Player
from diagnostics import log

HOME = Path(__file__).resolve().parent


def amps(cfg,ch):
    from array_wave import limited_gain
    axis=cfg['channels'][ch]
    if str(axis.get('max_dac',32767))=='32767':return [float(row[1]) for row in axis['points']]
    pts=[tuple(map(float,row)) for row in axis['points']]
    gain=float(axis['gain'])
    actual=limited_gain(pts,cfg['length'],cfg.get('fs_Hz',512000000),gain,axis.get('max_dac',32767))
    return [a*(actual/gain) for _,a,_ in pts]


def packet_for(cfg):
    axes,points=[],[]
    for channel in cfg['channels']:
        rows=[tuple(map(float,row)) for row in channel['points']] if channel['enabled'] else []
        axes.append((len(rows),1.,1.,float(channel['gain']),int(channel['span'])) if rows else None)
        points.append(rows)
    return build('editable',cfg['length'],axes,points,cfg.get('fs_Hz',512000000),cfg.get('dma_mask',0),[a.get('max_dac',32767) for a in cfg['channels']])


def channels(cfg,selected=None):
    ids=[i for i,a in enumerate(cfg['channels']) if a['enabled'] and len(a['points'])>1]
    if selected is not None:
        if any(k not in ids for k in selected):raise ValueError('所选轴必须是已启用的多频通道')
        ids=list(selected)
    if len(ids) not in (1,2) or len(set(ids))!=len(ids):raise ValueError('请选择一个或两个不同的多频通道')
    return ids


def synth(cfg,selected=None):
    ids=channels(cfg,selected)
    packet,meta=packet_for(cfg)
    return packet,[(meta['axes'][i]['peak_codes'],meta['axes'][i]['rms_codes']) for i in ids]


def prepare_wave(cfg,options,limits,candidates=None,cancelled=lambda:False):
    """Apply constraints before the first exposure and after each feedback step."""
    from phase_control import AUTO,MANUAL,Cancelled,calculate,normalize
    ids=channels(cfg,options.get('ids'))
    full=options.get('full_peak',False)
    search=options.get('low_papr',False)
    initial=candidates is None
    if initial:candidates=[amps(cfg,ch) for ch in ids]
    new=deepcopy(cfg)
    for ch,values,(peak,rms) in zip(ids,candidates,limits):
        if cancelled():raise Abort()
        axis=new['channels'][ch]
        gain=float(axis['gain'])
        # Keep the trial coefficients in range. The common multiplier cancels.
        scale=10000/max(values)
        pts=[(float(row[0]),v*scale,float(row[2])) for row,v in zip(axis['points'],values)]
        try:
            metrics=calculate(pts,new['length'],gain,AUTO if search else MANUAL,
                              rounds=options.get('phase_rounds',3) if search else 1,
                              notify=lambda percent:cancelled(),rate=new.get('fs_Hz',512000000))
        except Cancelled as exc:raise Abort() from exc
        if cancelled():raise Abort()
        if full:
            corrected=normalize(metrics,pts,gain,axis.get('max_dac',32767))['amps']
        else:
            scale*=min((peak-.5)/metrics['peak_after'],(rms-.05)/metrics['rms'])
            if initial:scale=min(1.,scale)
            corrected=[v*scale for v in values]
        if search:
            log.info('CH%d phase search PAPR %.5f -> %.5f dB for same weights',
                     ch,metrics['db_before'],metrics['db_after'])
        for row,value,phase in zip(axis['points'],corrected,metrics['phases']):
            row[1]=repr(value) if full else f'{value:.9f}'
            if search:row[2]=repr(phase)
        if not initial:
            limit=options.get('limit',20)/100
            if any(abs(b/a-1)>limit for a,b in zip(amps(cfg,ch),amps(new,ch))):
                raise ValueError(f'单频振幅变化超过 {limit:.1%}，请检查图像或减小步长')
    packet,stats=synth(new,ids)
    if full:
        for ch,(p,r) in zip(ids,stats):
            target=int(new['channels'][ch].get('max_dac',32767))*float(new['channels'][ch]['gain'])/100
            if abs(p-target)>.50001:raise ValueError(f'CH{ch} 满幅归一化校验失败')
    elif any(p>p0 or r>r0 for (p,r),(p0,r0) in zip(stats,limits)):
        raise ValueError('候选波形超出初始峰值或 RMS')
    return new,packet,stats


def update(cfg,raw,alpha,limits,fine=False,previous=None,feedback=None,options=None,cancelled=lambda:False):
    from feedback import axis_fit,adaptive_fit
    options=options or {}
    ids=channels(cfg,options.get('ids'))
    if len(ids)==1:
        feedback.alpha=alpha
        _,_,weights=feedback.step(amps(cfg,ids[0]),raw[0])
        candidates=[weights]
    else:
        if previous is not None:result=adaptive_fit(raw,alpha,previous,options.get("ridge",.01))
        else:result=axis_fit(raw,alpha) if fine else analyze(raw,alpha)
        candidates=[[a*s for a,s in zip(amps(cfg,ch),result[key])] for ch,key in zip(ids,('x_scale','y_scale'))]
    return prepare_wave(cfg,options,limits,candidates,cancelled)


def publish(tmp,path):
    # A reader without FILE_SHARE_DELETE can briefly block os.replace on Windows.
    for delay in (0,.03,.07,.15,.30,.50):
        if delay:time.sleep(delay)
        try:
            tmp.replace(path)
            return path
        except PermissionError:
            if delay==.50:raise
            log.warning('SAVE retry %s -> %s',tmp,path)


def save_json(path,obj):
    data=json.dumps(obj,ensure_ascii=False,indent=2).encode('utf8')
    # Run directories are exclusive to one writer. New snapshots need no rename.
    try:
        with path.open('xb') as f:f.write(data)
        return path
    except FileExistsError:pass
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix=path.name+'.',suffix='.tmp',delete=False) as f:
        tmp=Path(f.name)
        f.write(data)
    try:return publish(tmp,path)
    except PermissionError:
        recovery=path.with_name(f'{path.stem}.recovery-{time.time_ns()}.json')
        with recovery.open('xb') as f:f.write(data)
        log.error('SAVE locked %s; latest data saved as %s',path,recovery)
        raise PermissionError(f'文件持续被占用，最新数据已另存至 {recovery}') from None
    finally:
        try:tmp.unlink(missing_ok=True)
        except PermissionError:log.warning('SAVE temporary file remains %s',tmp)


class Abort(Exception):pass


class Session:
    def __init__(self,live,options,send,player=None,root=None):
        self.live=live
        self.opt=options
        self.send=send
        self.player=player if player is not None else (Player() if live else None)
        self.cancel=threading.Event()
        self.stop=threading.Event()
        self.claimed=False
        name=('live_' if live else 'simulation_')+datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        self.path=(root or HOME/'results')/name
        self.best=None

    def say(self,msg):
        log.info('%s %s',self.path.name,msg)
        self.send('status',msg)

    def check(self):
        if self.cancel.is_set() or self.stop.is_set():raise Abort()

    def shutdown(self):
        self.stop.set()
        self.cancel.set()

    def play(self,packet,restore=False):
        if not self.live:return
        token=self.stop if restore else self.cancel
        if token.is_set():raise Abort()
        self.claimed=True
        begin=time.perf_counter()
        log.info('ARRAY switch begin restore=%s running=%s',restore,self.player.running)
        self.player.stop()
        if token.is_set():raise Abort()
        try:
            self.player.play(self.opt['device'],packet,token)
        except RuntimeError as e:
            if str(e)=='已取消' and token.is_set():raise Abort() from e
            raise
        self.playing_packet=packet
        settle=self.opt.get("settle",.15)
        log.info('ARRAY switch commands_ms=%.3f settle_s=%g',(time.perf_counter()-begin)*1000,settle)
        if token.wait(settle):raise Abort()
        self.player.check_replay(packet,'静态波形切换后')

