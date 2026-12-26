"""Fixed RF headroom. No hardware access or changes to per-tone weights."""
import random
from selection_compare import algorithm
from move_plan import generate
from diagnostics import log

FULL=32767
MARGIN=1.10
TRIALS=50
SEED=6622

def estimate(bank,cfg,opts,notify,cancel):
    s=bank.spec
    prob=float(opts['prob'])/100
    targets=opts.get('targets')
    if targets is not None and not targets:raise ValueError('请先点选目标位置')
    count,start=(len(targets),0) if targets is not None else (int(opts['count']),int(opts['start']))
    drive=float(opts['drive'])
    n,ch=s['count'],s['ch']
    if not 0<prob<=1:raise ValueError('统计需要大于 0 且不超过 100% 的装载率')
    if not 0<=count<=n or not 0<=start<=n or max(1,start)+count>n+1:
        raise ValueError('目标数量或起点超出阵列')
    g,m,r=[x*1e6/s['rate'] for x in s['steps']]
    rng=random.Random(SEED)
    results={}
    samples=[]
    for i in range(TRIALS):
        if cancel():raise ValueError('已取消统计')
        src=tuple(j for j in range(n) if rng.random()<prob)
        if src and len(src)>=count and max(1,start)+(count or len(src))<=n+1:
            if src not in results:
                results[src]=generate(cfg,ch,src,count,start,m,g,r,s['kind'],s['ramp'],drive,
                                      bank=bank,measure_only=True,targets=targets,algorithm=algorithm(opts),calibration=opts.get('calibration'))
            samples.append(results[src])
        if i%5==4:notify(f'随机装载峰值统计 {i+1}/{TRIALS}')
    if not samples:raise ValueError('没有满足目标的装载样本，请检查装载率和目标区')
    static=bank.meta['axes'][ch]['peak_codes']
    move=max(x for x,y in samples)
    final=max(y for x,y in samples)
    peak=max(static,move,final)
    stats=dict(valid=len(samples),unique=len(results),move=move,final=final,peak=peak,
               over=sum(max(pair)>=32767.5 for pair in samples))
    log.info('HEADROOM seed=%s trials=%s settings=%s library=%s stats=%s',SEED,TRIALS,opts,bank.path,stats)
    return stats
