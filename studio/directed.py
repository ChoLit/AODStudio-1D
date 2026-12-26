"""Precompute a fixed, ordered, one-dimensional round trip before AWG start."""
import ctypes as c, math, re, zlib
from pathlib import Path
from types import SimpleNamespace as NS
from generator import allocate
from move_bank import CURVES,fill_profile


def goals(bank,options,targets):
    freq=bank.first[3][bank.spec['ch']]
    if targets is None:
        count=int(options['count'])
        if not 1<=count<=len(freq):raise ValueError('一维定向搬运需要固定的重排列目标，请点选或指定非零目标数')
        start=int(options['start'])
        left=(len(freq)-count)//2 if not start else start-1
        if not 0<=left<=len(freq)-count:raise ValueError('重排列起点越界')
        targets=sorted(range(len(freq)),key=freq.__getitem__)[left:left+count]
    if not targets or not set(targets)<=set(range(len(freq))):raise ValueError('请指定重排列目标')
    return tuple(sorted(targets,key=freq.__getitem__))

def profile_for(s,curves,index):
    if curves is None or curves[index] is None:return s['kind'],s['ramp']
    k,r=curves[index]
    if k not in range(len(CURVES)) or not 0<float(r)<=50:raise ValueError('无效曲线或加速占比')
    return int(k),float(r)

RETURN_MODES=('原路返回','独立扫频直返','末沿切回（无扫频）')
def return_mode(spec):
    return 2 if spec=='jump' else 1 if spec else 0

def return_label(spec):
    return RETURN_MODES[return_mode(spec)]

def edge_count(route):
    return 1+len(route.legs)+int(route.direct=='jump')

def direct_settings(value):
    """None retraces, a tuple programs a sweep, jump switches at the final boundary."""
    if value=="jump":return value
    if value is None:return None
    try:
        us,k,r=value
        us=float(us)
        if type(k) is not int or k not in range(len(CURVES)):raise ValueError
        r=float(r) if k==3 else 15.
        if not 1<=us<=40960 or not 0<r<=50:raise ValueError
    except (ValueError,TypeError,OverflowError):
        raise ValueError('直接返程时间须为 1–40960 µs，曲线有效，梯形单侧加速占比须大于 0 且不超过 50%') from None
    return us,k,r

def return_legs(lengths,rate,direct):
    if direct=="jump":return
    if direct is not None:
        yield len(lengths),0,round(direct[0]*rate/32e6)*32
    else:
        for i in range(len(lengths),0,-1):yield i,i-1,lengths[i-1]

def compile_route(bank,options,targets,text,*,curves=None,direct=None,cache=None,cancel=lambda:False):
    s=bank.spec
    direct=direct_settings(direct)
    if s['version']!=2:raise ValueError('请加载回初态 v2 库')
    data,mask,_,axes=bank.first
    ch=s['ch'];rate=s['rate'];n=s['period'];g=s['steps'][0]
    width=len(data.order);channel=data.order.index(ch)
    start=goals(bank,options,targets)
    gain=float(options['drive'])/100
    if not 0<gain<=1:raise ValueError('搬运振幅应在 0–100% 之间')
    rows=data.tone_rows[ch]
    table=sorted(rows)
    def tone(f):
        a,p=min(table,key=lambda row:abs(row[0]-f))[1:]
        for (lo,al,_),(hi,ah,_) in zip(table,table[1:]):
            if lo<=f<=hi:
                a=al+(ah-al)*(f-lo)/(hi-lo)
                break
        return (f,a,p)
    nodes=[tuple(rows[i] for i in start)]
    lengths=[];errors=[];outside=False
    for j,line in enumerate(text.splitlines(),1):
        if not line.strip():continue
        try:
            us,fields=line.split('|')
            us=float(us)
            values=[float(x)*1e6 for x in re.split('[,，\\s]+',fields.strip())]
        except ValueError:raise ValueError(f'第 {j} 行格式应为 移动时间 µs | 频率1, 频率2, …（MHz）')
        if not 1<=us<=40960:raise ValueError(f'第 {j} 行扫频时间须为 1–40960 µs')
        if len(values)!=len(start):raise ValueError(f'第 {j} 行需 {len(start)} 个目标频率，每个原子一个')
        if any(not 0<x<rate/2 or x>200e6 for x in values):raise ValueError(f'第 {j} 行频率须为正、低于采样率一半且不超过 200 MHz')
        bins=[round(x*n/rate) for x in values]
        if any(not 0<k<n/2 or k*rate/n>200e6 for k in bins) or any(a>=b for a,b in zip(bins,bins[1:])):
            raise ValueError(f'第 {j} 行请按低到高排列，取整后不可重叠、越界或交叉')
        hz=[k*rate/n for k in bins]
        outside|=hz[0]<table[0][0] or hz[-1]>table[-1][0]
        errors.append(tuple(f-v for f,v in zip(hz,values)))
        nodes.append(tuple(tone(f) for f in hz))
        lengths.append(round(us*rate/32e6)*32)
    if not lengths:raise ValueError('请添加至少一个构型')
    if 3+2*(len(lengths)+(1 if direct else len(lengths)))>8192:raise ValueError('超过 AWG 步骤表容量')
    lib=c.CDLL(str(Path(__file__).with_name('directed16.dll')))
    lib.synth.argtypes=[c.c_void_p]*7+[c.c_int]*7+[c.c_double]
    def tones(group):
        return (c.c_double*(3*len(group)))(*(v for f,a,p in group for v in (f/rate,a,p)))
    segments=[]
    def make(label,i,j,m,initial=None,final=None):
        if cancel():raise ValueError('已取消')
        frames=((2*g+m+n-1)//n)*n if m else n
        buf=allocate(frames,mask,rate,sum(1<<k for k in data.order))
        cum=None
        if m:
            cum=(c.c_double*(m+1))()
            kind,ramp=direct[1:] if direct and j==0 else profile_for(s,curves,max(i,j)-1)
            if fill_profile(bank.lib,cum,m,kind,ramp/100):raise ValueError('扫频曲线无效')
        hit=cache.read(i,j,buf,[ch]) if cache else None
        peak=hit[ch] if hit else lib.synth(buf,data,initial,final,tones(nodes[i]),tones(nodes[j]),cum,
                       len(start),frames,n,width,channel,g,m,gain)
        if peak==-4:raise ValueError(label+' 相位补偿后频率交叉或越界，请增加频率间距或搬运时间')
        if peak<0:raise ValueError(label+(' 超过 32767 DAC，请降低静态增益或搬运振幅' if peak==-2 else ' 生成失败'))
        buf.wave_crc=zlib.crc32(buf)
        seg=NS(index=len(segments)+2,label=label,buf=buf,peak=peak,frames=frames,
               sweep=m,src=i,dst=j)
        if m:seg.trace=(kind,ramp,g,cum[m],{s['ch']:tuple(zip(nodes[i],nodes[j]))})
        segments.append(seg)
        return seg
    holds=[NS(index=0,buf=data)]
    legs=[]
    def leg(i,j,m):
        direction='去程' if i<j else '返程直达' if direct else '返程'
        label=f'{direction} {i}→{j}'
        seg=make(label,i,j,m,holds[i].buf,holds[j].buf)
        legs.append(NS(label=label,move=seg.index,hold=holds[j].index,node=j))
    for j,m in enumerate(lengths,1):
        holds.append(make(f'保持 {j}',j,j,0))
        leg(j-1,j,m)
        # Place the sweep before its hold in physical memory.
        hold,motion=segments[-2:]
        hold.index,motion.index=motion.index,hold.index
        segments[-2:]=[motion,hold]
        legs[-1].move,legs[-1].hold=motion.index,hold.index
    for i,j,m in return_legs(lengths,rate,direct):leg(i,j,m)
    return NS(bank=bank,start=start,segments=segments,legs=legs,nodes=nodes,errors=errors,
              maxseg=max(4,1<<(len(segments)+1).bit_length()),outside=outside,
              direct=direct,seconds=sum(seg.sweep for seg in segments)/rate)

def target_file(path,expected=None):
    """Keep the frequency metadata and bytes bound to the same saved static file."""
    import hashlib
    import wave_files as wf
    from auto25 import packet_for
    cfg,path=wf.static_source(path)
    packet,meta,sha=wf.load_static(cfg,expected,source=path)
    rebuilt,_=packet_for(cfg)
    if hashlib.sha256(rebuilt[0]).hexdigest()!=sha:
        raise ValueError('目标静态文件与编辑参数不一致，请重新生成')
    return packet,meta,sha

def check_target(first,packet):
    data,mask,spans,_=first
    other,enabled,ranges,_=packet
    if data.rate!=other.rate or len(data)!=len(other) or mask!=enabled or data.order!=other.order:
        raise ValueError('起点与目标的采样率、周期、启用通道和交织顺序必须一致')
    for ch in data.order:
        if not mask>>ch&1:continue
        if spans[ch]!=ranges[ch]:raise ValueError(f'CH{ch} 量程不一致，无法连续切换')
        before,after=data.tone_rows[ch],other.tone_rows[ch]
        if not before or len(before)!=len(after):raise ValueError(f'CH{ch} 频点数不同，完整阵列要求数量不变')
        for group in (before,after):
            if len(group)>128 or len(set(t[0] for t in group))!=len(group) or any(
                not (0<f<=200e6 and f<data.rate/2 and 0<a<=32767 and math.isfinite(p))
                for f,a,p in group):
                raise ValueError(f'CH{ch} 存在重复频点、无效频率、相位或振幅，请核对静态表')

def compile_full(bank,targets,*,curves=None,direct=None,cache=None,cancel=lambda:False):
    """Each target is (static.json path, pinned SHA256, sweep microseconds)."""
    s=bank.spec
    direct=direct_settings(direct)
    if s['version']!=2:raise ValueError('完整阵列需要回初态 v2 库')
    import hashlib
    if hashlib.sha256(bank.first[0]).hexdigest()!=bank.sha:
        raise ValueError('初始静态段已改变，请重新载入初始库')
    if not targets or 3+2*(len(targets)+(1 if direct else len(targets)))>8192:raise ValueError('目标步骤数量无效')
    base,mask,spans,_=bank.first
    rate,n=s['rate'],s['period']
    width=len(base.order)
    layout=sum(1<<ch for ch in base.order)
    lib=c.CDLL(str(Path(__file__).with_name('directed16.dll')))
    lib.full_lane.argtypes=[c.c_void_p]*6+[c.c_int]*6+[c.c_double]
    def tones(group):
        return (c.c_double*(3*len(group)))(*(v for f,a,p in sorted(group) for v in (f/rate,a,p)))
    segments=[];legs=[];holds=[NS(index=0,buf=base)];lengths=[]
    active=[ch for ch in base.order if mask>>ch&1]
    maxima={ch:0 for ch in active}
    def motion(i,j,m):
        if cancel():raise ValueError('已取消')
        label=('去程' if i<j else '返程直达' if direct else '返程')+f' {i}→{j}'
        src,dst=holds[i].buf,holds[j].buf
        frames=((m+n-1)//n)*n
        buf=allocate(frames,mask,rate,layout)
        cum=(c.c_double*(m+1))()
        kind,ramp=direct[1:] if direct and j==0 else profile_for(s,curves,max(i,j)-1)
        if fill_profile(bank.lib,cum,m,kind,ramp/100):raise ValueError('扫频曲线无效')
        hit=cache.read(i,j,buf,active) if cache else None
        peaks={}
        for lane,ch in enumerate(base.order):
            if ch not in active:continue
            if cancel():raise ValueError('已取消')
            a,b=src.tone_rows[ch],dst.tone_rows[ch]
            length=0 if sorted(a)==sorted(b) else m
            peak=hit[ch] if hit else lib.full_lane(buf,src,dst,tones(a),tones(b),cum,len(a),frames,n,width,lane,length,200e6/rate)
            if peak==-4:raise ValueError(f'{label} CH{ch} 相位补偿后频率交叉或越界，请增加时间或间距')
            if peak<0:raise ValueError(f'{label} CH{ch} '+('超过 32767 DAC，请降低两端振幅' if peak==-2 else '波形生成失败'))
            peaks[ch]=peak
            maxima[ch]=max(maxima[ch],peak)
        buf.wave_crc=zlib.crc32(buf)
        seg=NS(index=len(segments)+2,label=label,buf=buf,peak=max(peaks.values()),peaks=peaks,
               frames=frames,sweep=m,src=i,dst=j)
        seg.trace=(kind,ramp,0,cum[m],{ch:tuple(zip(sorted(src.tone_rows[ch]),sorted(dst.tone_rows[ch]))) for ch in active})
        segments.append(seg)
        legs.append(NS(label=label,move=seg.index,hold=holds[j].index,node=j))
    for j,(path,sha,us) in enumerate(targets,1):
        if cancel():raise ValueError('已取消')
        if not 1<=us<=40960:raise ValueError(f'第 {j} 步时间须在 1–40960 µs')
        packet,meta,_=target_file(path,sha)
        check_target(bank.first,packet)
        lengths.append(round(us*rate/32e6)*32)
        hold=NS(index=len(segments)+3,label=f'保持 {j}',static_path=packet[0].wave_path,buf=packet[0],frames=n,sweep=0,src=j,dst=j,
                peak=max(item['peak_codes'] for item in meta['axes'] if item['enabled']))
        holds.append(hold)
        motion(j-1,j,lengths[-1])
        segments.append(hold)
    for i,j,m in return_legs(lengths,rate,direct):motion(i,j,m)
    nodes=[tuple(t for ch in active for t in h.buf.tone_rows[ch]) for h in holds]
    outside=any(min(axis)<min(bank.first[3][ch]) or max(axis)>max(bank.first[3][ch])
                for h in holds[1:] for ch in active for axis in [[t[0] for t in h.buf.tone_rows[ch]]])
    return NS(bank=bank,segments=segments,legs=legs,nodes=nodes,whole=True,peaks=maxima,
              maxseg=max(4,1<<(len(segments)+1).bit_length()),outside=outside,direct=direct,seconds=sum(seg.sweep for seg in segments)/rate)

def save_segments(route,cancel=lambda:False):
    import wave_files as wf
    import json
    root=route.bank.path/'segments'
    root.mkdir(exist_ok=True)
    paths={0:route.bank.first[0].wave_path}
    for seg in route.segments:
        if cancel():raise ValueError('已取消')
        if hasattr(seg,'static_path'):
            path=seg.static_path
        else:
            role='go' if seg.src<seg.dst else 'back' if seg.src>seg.dst else 'hold'
            path=root/f'S{seg.index:02d}_{role}_{seg.buf.wave_crc:08X}.bin'
            wf.atomic(path,memoryview(seg.buf).cast('B'))
        paths[seg.index]=path
    route.files=paths
    manifest=[dict(segment=k,file=str(path.relative_to(wf.ROOT)),crc32=f'{buf.wave_crc:08X}',
                   frames=len(buf)//len(buf.order)) for k,path in paths.items()
                   for buf in [route.bank.first[0] if k==0 else route.segments[k-2].buf]]
    for seg,row in zip(route.segments,manifest[1:]):
        if seg.sweep:
            kind,ramp,g,_sum,_tones=seg.trace
            row.update(kind=kind,ramp_percent=ramp,gate_frames=g,sweep_frames=seg.sweep)
    wf.atomic(root/'segments.json',json.dumps(manifest,ensure_ascii=False,indent=2).encode())
    return route
