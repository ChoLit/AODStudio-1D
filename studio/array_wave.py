from native_lib import Native,resolve
import ctypes as c
import csv, json, math, hashlib
from pathlib import Path
from generator import FS,frames,allocate


PRESETS=json.loads(Path(__file__).with_name('presets.json').read_text())
CUSTOM='等幅自定义'
from generator import LENGTH
LENS={k:v for k,v in LENGTH.items() if v%(256*512)==0}
lib=Native('signal16.dll')
lib.multitone.argtypes=[c.c_void_p,c.c_int,c.c_int,c.c_int,c.POINTER(c.c_int)]+[c.POINTER(c.c_double)]*3+[c.c_int]
lib.multitone.restype=c.c_int

def dac_limit(value):
    try:limit=int(str(value))
    except ValueError:limit=0
    if not 1<=limit<=32767:raise ValueError('最大 DAC 请输入 1–32767 的整数')
    return limit

def limited_gain(rows,length,rate,gain,limit):
    # Manual amplitudes below the limit stay untouched, including legacy 8190 tables.
    limit=dac_limit(limit)
    if limit==32767:return gain
    if not 0<gain<=100:raise ValueError('预留 DAC 余量时总振幅应在 (0,100]% 内')
    if sum(row[1] for row in rows)<=limit:return gain
    from phase_control import calculate,MANUAL
    peak=calculate(rows,length,100,MANUAL,rate=rate)['peak_after']
    return gain*limit/peak if peak>limit else gain

def build(name,length,axes,points=None,rate=FS,layout=0,limits=None):
    n=frames(LENS[length],rate)
    if len(axes) not in (2,4) or (points is None and len(axes)!=2):
        raise ValueError('需要双轴或四通道配置')
    if points is not None and len(points)!=len(axes):raise ValueError('频点配置缺失')
    mask=sum(1<<i for i,a in enumerate(axes) if a is not None)
    if not mask:raise ValueError('至少启用一个输出通道')
    data=allocate(n,mask,rate,layout)
    order=data.order
    ranges=[80]*4
    freq=[[],[],[],[]]
    meta=dict(preset=name,frames=n,fs_Hz=rate,grid_Hz=rate/n,dac_bits=16,dma_bytes=c.sizeof(data),dma_channels=list(order),format='int16 little endian',
              channel_order=[f'CH{i}' for i in order],mask=mask,axes=[])
    for idx,params in enumerate(axes):
        if params is None:
            meta['axes'].append(dict(channel=idx,enabled=False,count=0,tones=[]))
            continue
        count,center,spacing,gain,span=params
        if not all(map(math.isfinite,(center,spacing,gain))) or not 1<=count<=128 or not 0<gain<=400 or not 80<=span<=2500:
            raise ValueError('数量 1–128，振幅比例 0–400%（不含 0），量程 80–2500 mV')
        if points is None and (not 0<center<=200 or not 0<spacing<=200e6):raise ValueError('中心频率或间隔无效')
        label=f'CH{idx}'
        if points is not None:
            if len(points[idx])!=count:raise ValueError(f'{label} 频率数量与表格不一致')
            bins=[];amps=[];phases=[];requested=[]
            for row,(mhz,amp,phase) in enumerate(points[idx],1):
                if not all(math.isfinite(v) for v in (mhz,amp,phase)) or not 0<mhz<=200 or not 0<=amp<=32767:
                    raise ValueError(f'{label} 第 {row} 行：频率 (0,200] MHz，振幅 0–32767，相位须为有限数')
                k=round(mhz*1e6*n/rate)
                if k<=0 or k>=n//2 or mhz*1e6>=rate/2 or k*rate/n>200e6:raise ValueError(f'{label} 第 {row} 行实际频率越界，须低于采样率的一半')
                if k in bins:raise ValueError(f'{label} 第 {bins.index(k)+1} 和 {row} 行量化到同一频率，请加长周期或修改频率')
                bins.append(k);amps.append(amp);phases.append(phase);requested.append(mhz*1e6)
        elif name==CUSTOM:
            amps=[32767/count]*count
            phases=[(-math.pi*j*(j-1)/count)%(2*math.pi) for j in range(count)]
        else:
            base=PRESETS[name][idx]
            if (count,center,spacing)!=(base['count'],base['center'],base['spacing']):
                raise ValueError('旧版标定仅适用于原阵列，请切换至等幅自定义')
            amps=base['amps']; phases=base['phases']
        if points is None:
            step=round(spacing*n/rate)
            anchor=round(center*1e6*n/rate)
            bins=[anchor+(i-(count-1)//2)*step for i in range(count)]
            if (not step and count>1) or min(bins)<=0 or max(bins)*rate/n>200e6 or max(bins)>=n//2:
                raise ValueError('频率重叠或超出 0–200 MHz，请调整间隔或点数')
            requested=[k*rate/n for k in bins]
        steps={b-a for a,b in zip(bins,bins[1:])}
        step_hz=next(iter(steps))*rate/n if len(steps)==1 else None
        base_amps=list(amps)
        if limits is not None:
            gain=limited_gain(points[idx],length,rate,gain,limits[idx])
        amps=[v*gain/100 for v in amps]
        stats=(c.c_double*2)()
        rc=lib.multitone(c.addressof(data),n,order.index(idx),count,(c.c_int*count)(*bins),
            (c.c_double*count)(*amps),(c.c_double*count)(*phases),stats,len(order))
        if rc==-2:
            peak=stats[0]
            if peak>=32767.5:
                limit=math.floor(gain*32767/peak*10000)/10000
                raise ValueError(f'CH{idx} 超量程，合成峰值 {peak:.4f} DAC，超过 32767 达 {100*(peak/32767-1):.5f}%。'
                                 f'保持相位时请将总振幅降至 {limit:.4f}% 或更低，然后重新生成。')
            raise ValueError(f'CH{idx} 超量程，请降低总振幅。使用随附 signal16.dll 可查看峰值。')
        if rc==-3:raise ValueError(f'CH{idx} 量化后全为零，请检查振幅和相位')
        if rc==-4:raise ValueError(f'CH{idx} 合成出现非有限数，请检查输入')
        if rc:raise ValueError(f'CH{idx} 合成失败，返回码 {rc}，请检查采样点数、频率和可用内存')
        ranges[idx]=span
        freq[idx]=[k*rate/n for k in bins]
        meta['axes'].append(dict(channel=idx,enabled=True,count=count,center_MHz=center if points is None else None,spacing_Hz=spacing if points is None else None,
            actual_spacing_Hz=step_hz,scale_percent=gain,range_mV=span,
            frequency_mode='individual' if points is not None else 'grid',
            requested_Hz=requested,base_amplitudes=base_amps,
            peak_codes=stats[0],rms_codes=stats[1],peak_mV=stats[0]*span/32767,
            tones=list(zip(freq[idx],amps,phases))))
    data.tone_rows=tuple(tuple(axis['tones']) for axis in meta['axes'])
    return (data,mask,ranges,freq),meta

def export(packet,meta,out):
    out.mkdir(parents=True,exist_ok=False)
    raw=memoryview(packet[0]).cast('B')

    order=packet[0].order
    stride=len(order)
    dma=f'AWG{stride}.bin'
    files={dma:[f'CH{i}' for i in order]}
    for ch in range(4):
        if packet[1]>>ch&1:
            key=f'CH{ch}.bin'
            files[key]=[f'CH{ch}']
            with (out/key).open('wb') as f:
                f.write(raw.cast('h')[order.index(ch)::stride].tobytes())
    if packet[1]&3==3:
        files['AODSample1.bin']=['CH0','CH1']
        with (out/'AODSample1.bin').open('wb') as f:
            f.write(raw.cast('i')[::stride//2].tobytes())
    with (out/dma).open('wb') as f:f.write(raw)
    with (out/'tones.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['channel','site','frequency_Hz','amplitude_DAC','phase_rad','requested_Hz','base_DAC'])
        for ch,a in enumerate(meta['axes']):
            for j,t in enumerate(a['tones'],1):w.writerow([ch,j,*t,a['requested_Hz'][j-1],a['base_amplitudes'][j-1]])
    info=dict(meta,files=files,dma_file=dma)
    info['sha256']={}
    for name in files:
        digest=hashlib.sha256()
        with (out/name).open('rb') as stream:
            for chunk in iter(lambda:stream.read(1048576),b''):digest.update(chunk)
        info['sha256'][name]=digest.hexdigest()
    (out/'array.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf8')

