"""Plan ordered moves from the static editor only. All indices here are zero-based."""
import ctypes as c
import math,zlib
from types import SimpleNamespace
from generator import allocate
from move_bank import CURVES,spec
def wave_crc(buf,bank):
    lib=getattr(bank,'lib',None)
    if isinstance(buf,c.Array) and hasattr(lib,'crcWave'):
        result=c.c_uint32()
        if lib.crcWave(buf,c.sizeof(buf),c.byref(result)):return result.value
    return zlib.crc32(buf)

def progress(u,kind,r):
    if kind==0:return u**3*(10-15*u+6*u*u)
    if kind==1:return u*u*(3-2*u)
    if kind==2:return u
    if kind in (5,6):
        fn=math.tanh if kind==5 else math.erf
        return .5-.5*fn(2*math.cos(math.pi*u))/fn(2)
    if kind==4:return (1-math.cos(math.pi*u))/2
    if u<r:return u*u/(2*r*(1-r))
    if u>1-r:return 1-(1-u)**2/(2*r*(1-r))
    return (u-r/2)/(1-r)

def custom_plan(freq,order,src,targets):
    goal=set(targets)
    if not goal or not goal.issubset(order):raise ValueError('请点选有效的目标位置')
    if len(goal)>len(src):raise ValueError('装载不足，请减少目标数量或重新装载')
    # Scan possible final positions in order. Targets are mandatory. An excess
    # atom may remain only at its own source, preserving order until release.
    def solve(bound=None):
        states={0:(0,())}
        for site in order:
            required=site in goal
            nxt={} if required else states.copy()
            for k,(cost,path) in states.items():
                if k==len(src) or (not required and src[k]!=site):continue
                d=abs(freq[src[k]]-freq[site])
                if bound is not None and d>bound:continue
                score=max(cost,d) if bound is None else cost+d
                if k+1 not in nxt or score<nxt[k+1][0]:
                    nxt[k+1]=(score,path+(site,))
            states=nxt
        if len(src) not in states:raise ValueError('无法在保留多余原子的同时无交叉搬运')
        return states[len(src)]
    bound,_=solve()
    _,ends=solve(bound)
    return ({i:j for i,j in zip(src,ends) if j in goal},
            [i for i,j in zip(src,ends) if j not in goal])

def plan(freq,occupied,count,start,targets=None):
    order=sorted(range(len(freq)),key=freq.__getitem__)
    rank={i:k for k,i in enumerate(order)}
    if not occupied or not set(occupied)<=set(order):raise ValueError('请随机装载或点选至少一个原子')
    src=sorted(set(occupied),key=rank.__getitem__)
    if targets is not None:return custom_plan(freq,order,src,targets)
    if count==0:count=len(src)
    if not 1<=count<=len(src):raise ValueError('装载不足，请减少目标数量或重新装载')
    left=(len(order)-count)//2 if start==0 else start-1
    if left<0 or left+count>len(order):raise ValueError('目标区超出阵列，起点按频率从低到高编号')
    goal=order[left:left+count]
    # Keep all excess atoms stationary outside the target block until release.
    choices=[]
    for k in range(len(src)-count+1):
        if k and rank[src[k-1]]>=left:continue
        if k+count<len(src) and rank[src[k+count]]<left+count:continue
        dist=[abs(freq[a]-freq[b]) for a,b in zip(src[k:k+count],goal)]
        choices.append((max(dist),sum(dist),k))
    if not choices:raise ValueError('无法在保留多余原子的同时无交叉搬运')
    k=min(choices)[2]
    return dict(zip(src[k:k+count],goal)),src[:k]+src[k+count:]

def validate_spec(bank,cfg,ch,us,gate,release,kind,ramp,restore):
    # Cache only a verified snapshot. Editing a row, timing, or the bank itself
    # forces the full canonical validation again, including the static key.
    args=(ch,us,gate,release,kind,ramp,restore)
    cached=getattr(bank,'checked_spec',None)
    if cached and cached[0]==args and cached[1]==cfg and cached[2]==bank.spec:return
    expected=spec(cfg,ch,us,gate,release,kind,ramp,restore=restore)
    if bank.spec.get('clear_samples'):
        hold=bank.spec['clear_samples']
        if not restore or hold%32 or hold<=0 or expected['steps'][1]-hold<32:raise ValueError('清空等待长度异常')
        expected['clear_samples']=hold
    if bank.spec!=expected:raise ValueError('波形库与静态表或轨迹不匹配，请先预计算或加载匹配库')
    if hasattr(bank,'buffers'):
        from copy import deepcopy
        bank.checked_spec=(args,deepcopy(cfg),expected)

from selection_compare import FIRST,MINIMUM,compare,costs,ALGORITHMS

def generate(cfg,ch,occupied,count=0,start=0,us=1000.,gate=None,release=None,kind=0,ramp=15.,drive=100.,automatic=False,*,bank,measure_only=False,targets=None,realtime=False,selected_only=False,algorithm=FIRST,calibration=None):
    restore=bool(bank and bank.spec['version']==2)
    if not bank:
        raise ValueError('波形库与静态表或轨迹不匹配，请先预计算或加载匹配库')
    if gate is None:gate=0. if restore else 50.
    if release is None:release=0. if restore else 50.
    validate_spec(bank,cfg,ch,us,gate,release,kind,ramp,restore)
    if not 0<drive<=100:raise ValueError('搬运振幅须在 (0,100]%')
    first,meta=bank.first,bank.meta
    data,mask,spans,axes=first
    rate,order=data.rate,data.order
    freq=axes[ch]
    if restore and len(freq)==25 and ch==0 and tuple(order)==(0,1) and list(freq)==sorted(freq):
        sources=sorted(set(occupied))
        take=len(targets) if targets is not None else count or len(sources)
        if not 1<=take<=len(sources) or not set(sources)<=set(range(25)):raise ValueError('装载不足或目标无效')
        moves,_=plan(freq,sources[:take],take,start,targets)
        if algorithm in ALGORITHMS[1:]:
            bins=[round(f*bank.spec['period']/rate) for f in freq]
            _,selected,goals=compare(bins,sources,moves.values(),costs(bank,algorithm,calibration),algorithm==MINIMUM)
            moves=dict(zip(selected,goals))
        elif algorithm!=FIRST:raise ValueError('未知重排列算法')
        drop=[i for i in sources if i not in moves]
    elif algorithm!=FIRST:raise ValueError('新算法需要 CH0 升序 25 点和 CH0+CH1 回初态库')
    else:moves,drop=plan(freq,occupied,count,start,targets)
    if restore:selected_only=True
    # -1 gates an unselected site off at entry. -2 keeps it through the sweep.
    if selected_only and not restore:raise ValueError('仅保留选中光镊需要回初态库')
    dest=[moves.get(i,-2 if i in drop and not selected_only else -1) for i in range(len(freq))]
    n=bank.spec['period']
    g,m,r=bank.spec['steps']
    total=g+m+r
    frames=total+(-total%bank.cycle if restore else 0)
    out=None if measure_only else allocate(frames,mask,rate,cfg.get('dma_mask',0),pool=getattr(bank,'buffers',None) if restore else None)
    end=None if measure_only or restore else allocate(n,mask,rate,cfg.get('dma_mask',0))
    stats=(c.c_double*7)()
    def ptr(name):return c.addressof(c.c_char.from_buffer(bank.maps[name]))
    assemble=bank.lib.assembleCompact if restore else bank.lib.assemble
    rc=assemble(out,end,data,bank.edges if restore else ptr('basis.bin'),ptr('moves.bin'),bank.layout if restore else ptr('rotation.bin'),
        (c.c_int*len(dest))(*dest),stats,n,len(order),order.index(ch),len(freq),g,m,r,bank.unit,drive/100,(4 if restore else 0)+(2 if measure_only else int(bool(automatic))))
    raw,allowed,t,peak,end_scale,end_raw,simd=stats
    if restore:end_raw=meta["axes"][ch]["peak_codes"]
    if measure_only:
        if rc:raise ValueError(f'统计合成失败 {rc}')
        return raw,end_raw
    if rc==-5:raise ValueError(f'最终静态段 CH{ch} 超量程 {end_raw:.1f} DAC，请预留固定余量或开启超限自动降幅')
    stage='空阱渐关' if t<g else '搬运' if t<g+m else '恢复初态' if restore else '释放'
    if rc==-2:raise ValueError(f'CH{ch} {stage}峰值 {raw:.1f} DAC 超量程，请预留固定余量或将搬运振幅降至 {math.floor(allowed*10000)/100:.2f}% 以下')
    if rc:raise ValueError(f'动态合成失败 {rc}，请检查静态及最终段的峰值')

    if restore:
        # Continue the exact original DAC sequence until its next complete boundary.
        if frames>total:
            size=2*len(order)
            c.memmove(c.addressof(out)+size*total,c.addressof(data)+size*(n-(frames-total)),size*(frames-total))
        final=first
        segments=(data,out,data)
        peak=max(peak,end_raw)
    else:
        final_axes=list(axes)
        final_axes[ch]=[freq[i] for i in sorted(moves.values())]
        final=(end,mask,spans,final_axes)
        segments=(data,out,end)
        end.wave_crc=zlib.crc32(end)
    out.wave_crc=None if realtime and restore else wave_crc(out,bank)
    return SimpleNamespace(restore=restore,frames=frames,padding=frames-total,first=first,final=final,segments=segments,ch=ch,period=n,steps=(g,m,r),clear=bank.spec.get('clear_samples',0),
        moves=moves,drop=drop,rate=rate,kind=kind,ramp=ramp/100,drive=allowed*100,requested=drive,end_scale=end_scale,raw=raw,stage=stage,peak_us=t*1e6/rate,
        peak=peak,static_peak=meta['axes'][ch]['peak_codes'],end_peak=round(end_raw*end_scale),simd=bool(simd),library=bank.path)
