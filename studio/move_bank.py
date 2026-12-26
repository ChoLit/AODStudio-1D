"""Persistent TrapControlApp N by N motion tables. All large files are mapped, not copied."""
import ctypes as c
from concurrent.futures import ThreadPoolExecutor
import csv,hashlib,json,math,mmap,os,shutil,tempfile
from pathlib import Path
from types import SimpleNamespace
from array_wave import LENS
from generator import FS,frames
import wave_files as wf

CURVES=('五次平滑','三次平滑','线性','梯形速度','正弦 S 形','TANH','ERF')
def formula(kind,ramp):
    curves=('10u³ − 15u⁴ + 6u⁵','3u² − 2u³','u',
            f'u²/[2a(1−a)]  |  (u−a/2)/(1−a)  |  1−(1−u)²/[2a(1−a)]    a={ramp}%  断点 a、1−a',
            '(1−cos(πu))/2','½−tanh(2 cos πu)/(2 tanh 2)','½−erf(2 cos πu)/(2 erf 2)')
    return 'u = n/(N−1)    f = f₀ + (f₁−f₀) s(u)    s(u) = '+curves[kind]

def spec(cfg,ch,us,gate,release,kind,ramp,*,restore=False):
    if not 0<=ch<4 or not cfg['channels'][ch]['enabled']:raise ValueError('请先在静态阵列启用移动通道')
    if not all(map(math.isfinite,(us,gate,release,ramp))) or us<1 or min(gate,release)<(0 if restore else 1) or us+gate+release>40960:
        raise ValueError('搬运至少 1 µs，渐变可设为 0，合计不超过 40960 µs')
    if kind not in range(len(CURVES)) or not 0<ramp<=50:raise ValueError('单侧加速占比须在 (0,50]%')
    rate=cfg.get('fs_Hz',FS)
    steps=[round(x*rate/32e6)*32 for x in (gate,us,release)]
    if restore and (sum(steps)<192 or any(t>0 and k==0 for t,k in zip((gate,us,release),steps))):
        raise ValueError('重排列段至少 192 点，非零渐变需能对齐到 32 点')
    count=len(cfg['channels'][ch]['points'])
    if not 2<=count<=128:raise ValueError('移动轴需 2–128 个频点')
    result=dict(version=2 if restore else 1,static=wf.key(cfg),ch=ch,rate=rate,period=frames(LENS[cfg['length']],rate),
                count=count,steps=steps,kind=kind,ramp=float(ramp) if kind==3 else 15.)

    if restore:result['format']='compact-cal-v1'
    return result

def compact(s):
    return s.get('format')=='compact-cal-v1'

def other_cycle(s,first):
    n=s['period']
    data=first[0]
    channels=[j for j in data.order if j!=s['ch']]
    bins=[round(f*n/s['rate']) for ch in channels for f in first[3][ch]]
    cycle=math.lcm(32,n//math.gcd(n,*bins))
    if cycle>=n or n%cycle:return n
    raw=memoryview(data).cast('B').cast('h')
    for ch in channels:
        lane=raw[data.order.index(ch)::len(data.order)]
        if lane[cycle:]!=lane[:-cycle]:return n
    return cycle

def sizes(s):
    n=s['count']
    if compact(s):return {'moves.bin':n*n*s['steps'][1]*2}
    return {'moves.bin':n*n*s['steps'][1]*2,'basis.bin':n*s['period']*8,'rotation.bin':16*n*n}

def path_for(cfg,s):
    return wf.folder(cfg)/("CH%d_%dx%d_%gus_"%(s['ch'],s['count'],s['count'],s['steps'][1]*1e6/s['rate'])+wf.digest(s)[:16])

def kernel():
    lib=c.CDLL(str(Path(__file__).with_name('motion_compact.dll')))
    P,I,D=c.c_void_p,c.c_int,c.c_double
    lib.crcWave.argtypes=[P,c.c_size_t,c.POINTER(c.c_uint32)]
    lib.basis.argtypes=[P,I,P]
    lib.profile.argtypes=[P,I,I,D]
    lib.trajectory.argtypes=[P,I,I,P,P,P,D,P]
    lib.alignedTrajectory.argtypes=lib.trajectory.argtypes
    lib.assemble.argtypes=[P]*8+[I]*7+[D,D,I]
    lib.calibratedTrajectory.argtypes=[P,I,I,P,P,P,D,P,I,I]
    lib.edgeSamples.argtypes=[P,I,I,I,P]
    lib.assembleCompact.argtypes=lib.assemble.argtypes
    return lib

def fill_profile(lib,buf,n,k,r):
    if k<5:return lib.profile(buf,n,k,r)
    fn=c.CDLL(str(Path(__file__).with_name('motion_trial.dll'))).trialProfile
    fn.argtypes=[c.c_void_p,c.c_int,c.c_int,c.c_double]
    return fn(buf,n,k,r)

def unit_for(tones):
    if min(a for _,a,_ in tones)<=0:raise ValueError('移动通道各频点振幅须为正')
    return max(1.,max(a for _,a,_ in tones)/32767.)

def make_files(folder,s,first,sha,notify,cancel):
    lib=kernel()
    ch,n,rate=s['ch'],s['count'],s['rate']
    g,m,r=s['steps']
    tones=first[0].tone_rows[ch]
    unit=unit_for(tones)
    src=[(c.c_double*3)(f/rate,a,math.remainder(phase,math.tau)/math.tau) for f,a,phase in tones]
    pad=0
    if compact(s):
        pad=-(g+m+r)%other_cycle(s,first)
        points=sorted((f/rate,a) for f,a,_ in tones)
        if len(set(f for f,a in points))!=n:raise ValueError('移动轴存在重复频率')
        table=(c.c_double*(2*n))(*(v for row in points for v in row))
    hold=s.get('clear_samples',0)
    sweep=m-hold
    prefixes=[]
    if hold:
        # Continue each selected source at its original phase after the fade.
        zero=(c.c_double*(hold+1))()
        for tone in src:
            dst=(c.c_int16*hold)()
            end=(c.c_double*3)(tone[0],tone[1],tone[2]+(g+hold)*tone[0])
            if lib.calibratedTrajectory(dst,g,hold,zero,tone,end,unit,table,n,0):
                raise ValueError('清空等待波形合成失败')
            prefixes.append(dst)
    profile=(c.c_double*(sweep+1))()
    if fill_profile(lib,profile,sweep,s['kind'],s['ramp']/100):raise ValueError('曲线参数错误')
    rotation=(c.c_double*(2*n*n))()
    hashes={}
    def write_rows(name,count,width,compute):
        digest=hashlib.sha256()
        workers=min(6,os.cpu_count() or 1,max(1,268435456//width))
        with (folder/name).open('wb') as f,ThreadPoolExecutor(workers) as pool:
            for start in range(0,count,workers):
                if cancel():raise ValueError('已取消预计算')
                for buf in pool.map(compute,range(start,min(start+workers,count))):
                    f.write(buf);digest.update(buf)
                notify(f'{name}  {min(count,start+workers)}/{count}')
        hashes[name]=digest.hexdigest()
    def base(i):
        buf=(c.c_float*(2*s['period']))()
        lib.basis(buf,s['period'],src[i])
        return buf
    def pair(idx):
        buf=(c.c_int16*m)()
        i,j=divmod(idx,n)
        if compact(s):
            if hold:c.memmove(buf,prefixes[i],2*hold)
            if lib.calibratedTrajectory(c.byref(buf,2*hold),g+hold,sweep,profile,src[i],src[j],unit,table,n,r+pad):
                raise ValueError(f'校准轨迹 {i+1} → {j+1} 生成失败')
            return buf
        trajectory=lib.alignedTrajectory if s["version"]==2 else lib.trajectory
        if trajectory(buf,g,m,profile,src[i],src[j],unit,c.byref(rotation,16*idx)):
            raise ValueError(f'轨迹 {i+1} → {j+1} 生成失败')
        return buf
    if not compact(s):write_rows('basis.bin',n,8*s['period'],base)
    write_rows('moves.bin',n*n,2*m,pair)
    if not compact(s):(folder/'rotation.bin').write_bytes(bytes(rotation))
    if not compact(s):hashes['rotation.bin']=hashlib.sha256(rotation).hexdigest()
    with (folder/'index.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['起点表行','终点表行','起点 MHz','终点 MHz','moves.bin 字节偏移','采样点数','DAC/单位','结束相位 rad'])
        for k in range(n*n):
            i,j=divmod(k,n)
            phase=tones[j][2]+math.tau*tones[j][0]*(g+m)/rate+math.atan2(rotation[2*k+1],rotation[2*k])
            if compact(s):phase=tones[j][2]-math.tau*tones[j][0]*(r+pad)/rate
            writer.writerow([i+1,j+1,tones[i][0]/1e6,tones[j][0]/1e6,k*2*m,m,unit,phase%math.tau])
    desc=dict(spec=s,static_sha256=sha,files=hashes,formula=formula(s['kind'],s['ramp']),
              curve=CURVES[s['kind']],sample='int16 little-endian',dac_per_code=unit,
              stage_us=[x*1e6/rate for x in s['steps']],algorithm='TrapControlApp: left cumulative frequency, linear amplitude, continuous exit phase')
    if s['version']==2:
        desc.update(algorithm='Cumulative frequency with smooth wrapped phase correction to the original static grid',
                    phase='phi[j] -= wrap(phi_exit - phi_target) * smooth5(j/N)')
    if compact(s):
        desc.update(algorithm='Piecewise linear amplitude vs calibrated frequency; smooth phase closure to S0',
                    phase='exit_phase=target_phase-2*pi*f_target*(recovery+padding)/rate',padding=pad)
    (folder/'bank.json').write_text(json.dumps(desc,ensure_ascii=False,indent=2),encoding='utf8')

def open_bank(cfg,s,create=False,notify=lambda msg:None,cancel=lambda:False,*,source=None):
    path=path_for(cfg,s)
    if s['version']==2 and not compact(s):raise ValueError('旧库保留在原目录。请点击预计算生成轻量库。')
    if not path.is_dir() and not create:raise ValueError('未找到匹配库，请先预计算')
    notify('校验静态波形…')
    first,meta,sha=wf.load_static(cfg,source=source)
    if not path.is_dir():
        need=sum(sizes(s).values())
        if need+16*1024**2>shutil.disk_usage(path.parent).free:raise ValueError(f'空间不足，波形库需要 {need/2**30:.2f} GiB')
        with tempfile.TemporaryDirectory(dir=path.parent,prefix='.building-') as tmp:
            temp=Path(tmp)/'bank'
            temp.mkdir()
            make_files(temp,s,first,sha,notify,cancel)
            if cancel():raise ValueError('已取消预计算')
            (temp/'.studio-bank').write_text('dev7')
            # Scan setup and the editor can finish the same cache concurrently.
            # Validate the winner's full manifest and hashes below.
            try:temp.rename(path)
            except FileExistsError:
                if not (path/'bank.json').is_file():raise
    info=json.loads((path/'bank.json').read_text(encoding='utf8'))
    if info['spec']!=s or info['static_sha256']!=sha:raise ValueError('静态文件与波形库不匹配')
    maps={}
    for name,length in sizes(s).items():
        notify('校验 '+name)
        file=path/name
        if file.stat().st_size!=length:raise ValueError(name+' 长度异常')
        with file.open('rb') as f:buf=mmap.mmap(f.fileno(),0,access=mmap.ACCESS_COPY)
        h=hashlib.sha256()
        for start in range(0,length,16*1024**2):
            if cancel():raise ValueError('已取消加载')
            h.update(memoryview(buf)[start:start+16*1024**2])
        if h.hexdigest()!=info['files'][name]:raise ValueError(name+' 校验失败，请移走损坏库后重建')
        maps[name]=buf
    cycle=s['period']
    lib=kernel()
    edges=layout=None
    if compact(s):
        cycle=other_cycle(s,first)
        g,m,r=s['steps']
        pad=-(g+m+r)%cycle
        if info.get('padding')!=pad:raise ValueError('静态相位周期与轨迹库不一致')
        layout=(c.c_double*1)(pad)
        if g+r:
            edges=(c.c_float*((g+r)*s['count']))()
            for i,(f,a,phase) in enumerate(first[0].tone_rows[s['ch']]):
                if cancel():raise ValueError('已取消加载')
                tone=(c.c_double*3)(f/s['rate'],a,math.remainder(phase,math.tau)/math.tau)
                if lib.edgeSamples(c.byref(edges,i*4*(g+r)),g,r,pad,tone):raise ValueError('短渐变生成失败')
    from collections import deque
    return SimpleNamespace(buffers=deque(maxlen=2),spec=s,cycle=cycle,path=path,first=first,meta=meta,maps=maps,sha=sha,lib=lib,edges=edges,layout=layout,
                           unit=unit_for(first[0].tone_rows[s['ch']]))
