"""AOD Studio automation API. No device access or GUI on import."""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from threading import Event
import json
import math
import zlib
from . import generator as gen
from . import spectrum as sp
from .auto25 import packet_for,save_json
from .array_wave import export
from .wave_status import compare,header,crc
from .devices import scan_cameras
from .survey import StudioSurvey
from .burst import camera as camera_session
from .uniform_settings import choose,params
from .light_shift import resolve

__version__='1.21.0'
__all__=['AWG','Waveform','load_config','save_config','example_config','generate','list_boards',
         'list_cameras','capture','uniformize','UniformResult']

def load_config(path):
    """Read Studio project, legacy array, quick setup, or array.json."""
    d=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    d=d.get('editor',d)
    if not ('channels' in d or 'rows' in d):raise ValueError('Expected a Studio configuration')
    return d

def example_config(name='25x1'):
    if name not in ('25x1','30x4','NonUniform_12_X','survey_reference'):raise ValueError('Unknown example')
    return load_config(Path(__file__).with_name('configs')/(name+'.json'))

def save_config(path,config):
    return save_json(Path(path),config)

@dataclass(frozen=True,repr=False,eq=False)
class Waveform:
    _packet: tuple
    _metadata: dict
    _config: dict
    @property
    def samples(self):
        """Read-only zero-copy view of interleaved signed 16-bit samples."""
        return memoryview(self._packet[0]).cast('B').cast('h').toreadonly()
    @property
    def config(self):return deepcopy(self._config)
    @property
    def metadata(self):return deepcopy(self._metadata)
    @property
    def sample_rate(self):return self._packet[0].rate
    @property
    def order(self):return self._packet[0].order
    @property
    def frames(self):return len(self._packet[0])//len(self.order)
    @property
    def crc32(self):return crc(self._packet)
    def matches(self,other):
        return isinstance(other,Waveform) and header(self._packet)==header(other._packet) and self.crc32==other.crc32
    def __repr__(self):
        return f'Waveform(rate={self.sample_rate}, frames={self.frames}, order={self.order}, crc32={self.crc32:08X})'
    def export(self,path):
        """Export static array in Studio format, or quick interleaved binary."""
        if 'axes' in self._metadata:export(self._packet,dict(self.metadata,editor=self.config),Path(path))
        else:
            with Path(path).open('xb') as f:f.write(self.samples)

def generate(config,*,source='static'):
    """Generate without changing config. Amplitudes are base DAC codes before gain."""
    d=deepcopy(config)
    if source=='static':
        if len(d['channels'])!=4:raise ValueError('Four channel entries required')
        for ch in d['channels']:
            if type(ch['enabled']) is not bool:raise ValueError('Invalid channel enable')
            if ch['enabled'] and (not ch['points'] or int(ch['count'])!=len(ch['points'])):
                raise ValueError('Check enabled channel tone count')
        packet,meta=packet_for(d)
    elif source=='quick':
        q=d.get('quick',d)
        rows=[]
        for enabled,kind,*v in q['rows']:
            if type(enabled) is not bool:raise ValueError('Invalid channel enable')
            use={2} if kind=='直流' else {0,1,2,3}|{'方波':{4},'脉冲':{5}}.get(kind,set())
            rows.append(gen.Channel(enabled,kind,*(float(x) if enabled and k in use else 0 for k,x in enumerate(v))))
        rate=d.get('fs_Hz',gen.FS)
        packet=gen.generate(rows,gen.frames(gen.LENGTH[q['duration']],rate),rate,d.get('dma_mask',0))
        meta=dict(mask=packet[1],ranges_mV=packet[2],actual_Hz=packet[3])
    else:raise ValueError("source must be 'static' or 'quick'")
    return Waveform(packet,meta,d)

def list_boards():
    return sp.discover_cards()

def list_cameras():
    """Return (device dictionaries, scan warnings)."""
    return scan_cameras(None)

def capture(device,*,exposure_ms,bits=14,frames=1,cancel=None):
    """Return (width,height,sums,peak,frame_count); divide sums by frame_count for ADU."""
    if not device or device.get('vendor') not in ('PCO','Basler'):raise ValueError('Select a camera from list_cameras()')
    if not (.001<=exposure_ms<=60000 and 8<=bits<=16 and 1<=frames<=100):raise ValueError('Invalid camera settings')
    d=dict(camera_id=device,ms=exposure_ms,bits=bits,cancel=cancel or Event(),roi_mode='全图')
    with camera_session(d) as take:return take(exposure_ms,frames)

class AWG:
    """One explicit, synchronous board session. Use with; do not share across threads."""
    def __init__(self,index=0,*,serial=None):
        self.index=index
        self._player=sp.Player()
        if serial is not None:self._player.expected[index]=(sp.MODEL,int(serial))
        self._wave=None
    def __enter__(self):
        if self._player.connected:raise RuntimeError('Already connected')
        self._player.probe(self.index)
        return self
    def __exit__(self,*args):
        try:self._player.disconnect()
        finally:self._wave=None
    def _ready(self):
        p=self._player
        if not p.connected or p.running or not p.io.get(sp.STATUS)&sp.READY:raise RuntimeError('Connect an idle board first')
        if any(p.io.get(sp.ENABLE+100*i) for i in range(4)):raise RuntimeError('Outputs already enabled; check board before takeover')
    @property
    def playing(self):
        p=self._player
        if not p.running:return None
        state=p.io.get(sp.STATUS)
        if not state&sp.TRIGGERED or state&sp.READY or not self._wave or p.active_packet is not self._wave._packet:
            raise RuntimeError('Cannot confirm playback')
        return self._wave
    def status(self):
        p=self._player
        return dict(connected=p.connected,serial=p.serial,raw_status=p.io.get(sp.STATUS) if p.connected else None,
                    playing=self.playing,timing_ms=dict(p.last_timing),shutdown_error=p.shutdown_error)
    def prepare(self,wave):
        self._ready()
        return self._player.prepare(self.index,wave._packet,Event())
    def play(self,wave):
        """Start cyclic replay until stop() or context exit."""
        self._ready()
        self._player.play(self.index,wave._packet,Event())
        self._wave=wave
    def play_for(self,wave,seconds,*,cancel=None):
        """Blocking hardware-limited playback, duration rounded down to full periods."""
        self._ready()
        token=cancel or Event()
        loops=math.floor(seconds*wave.sample_rate/wave.frames)
        duration=loops*wave.frames/wave.sample_rate
        if duration<.1:raise ValueError('Allow at least 100 ms for start verification')
        try:
            self._player.play_finite(self.index,wave._packet,token,loops)
            token.wait(duration)
        finally:self.stop()
    def stop(self):
        try:self._player.stop()
        finally:self._wave=None

@dataclass(frozen=True)
class UniformResult:
    best_config: dict
    best_round: int
    rms_fraction: float
    history: tuple
    directory: Path|None

def uniformize(config,*,awg=None,camera=None,rounds=None,results=None,cancel=None):
    """Simulate by default. Supplying an open AWG and camera starts real closed-loop output."""
    if (awg is None)!=(camera is None):raise ValueError('Provide both awg and camera, or neither')
    live=awg is not None
    d=deepcopy(config)
    u=d.get('uniform',{})
    v=d.get('inspection',{})
    f=u.get('fields',{})
    ids=choose(d,*u.get('axes',['自动','自动']))
    wave=generate(d)
    hz=[wave._packet[3][i] for i in ids]
    vertical,flip,flipy,correct,auto=u.get('flags',[True,False,False,False,True])
    coeff=None
    if correct:
        table=u.get('tables',{}).get(str(ids))
        coeff=resolve(table,hz)
    del wave
    mode,*region=v.get('roi',['全图',0,0,0,0])
    opts=dict(params(u.get('tuning',{})),ids=ids,vertical=vertical,flip=flip,flipy=flipy,auto=auto,
              coeff=coeff,source='Python',device=awg.index if live else 0,camera_id=camera,
              camera_label=str(camera),bits=int(v.get('options',{}).get('bits',14)),roi_mode=mode,
              roi=list(map(int,region)) if mode=='手动' else None,save_results=results is not None,
              metric=u.get('metric','方形积分'),full_peak=u.get('full_peak',False),low_papr=u.get('low_papr',False),
              phase_rounds=int(u.get('phase_rounds',3)),alpha=float(f.get('alpha',.3)),
              search_radius=int(f.get('search_radius',4)),radius=int(f.get('radius',6)),target=float(f.get('target',5))/100,
              rounds=int(f.get('rounds',30) if rounds is None else rounds),ms=float(f.get('ms',.151)))
    if opts['metric']=='圆内积分':opts['metric']='方形积分'
    if not (1<=opts['rounds']<=100 and 1<=opts['search_radius']<=20 and 1<=opts['radius']<=7 and .001<=opts['ms']<=500 and
            .01<=opts['alpha']<=.5 and .001<=opts['target']<=.5 and 8<=opts['bits']<=16 and
            1<=opts['phase_rounds']<=20 and opts['metric'] in ('方形积分','峰值')):
        raise ValueError('Invalid feedback parameters')
    if opts['full_peak'] and any(not .5<=int(d['channels'][i].get('max_dac',32767))*float(d['channels'][i]['gain'])/100<=32767 for i in ids):
        raise ValueError('Check full-peak gain')
    if live:
        if camera.get('vendor') not in ('PCO','Basler'):raise ValueError('Select a camera from list_cameras()')
        awg._ready()
    events={}
    def notify(k,value):
        if k in ('end','archive_error'):events[k]=value
    job=StudioSurvey(live,opts,notify,awg._player if live else sp.Player(),fixed=d,
                     root=Path(results) if results is not None else None)
    if cancel is not None:job.cancel=cancel
    try:
        job.run()
        msg,error=events['end']
        if error or not job.result:raise RuntimeError(error or msg or 'Cancelled')
        if live:
            active=awg._player.active_packet
            result_wave=generate(job.result)
            if active is None or compare(active,result_wave._packet)!='波形一致':raise RuntimeError('Output differs from best result')
            awg._wave=Waveform(active,result_wave.metadata,deepcopy(job.result))
        if 'archive_error' in events:raise RuntimeError(events['archive_error'])
        return UniformResult(deepcopy(job.result),job.best[1],job.best[0],tuple(tuple(row[0]) for row in job.rows),
                             job.path if results is not None else None)
    except BaseException:
        if live:awg.stop()
        raise
