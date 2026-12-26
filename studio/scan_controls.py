"""F1-matched diagnostic arms. Never change the GUI algorithm list."""
from types import SimpleNamespace
from selection_compare import compare,MINIMUM,costs
STATIC,SWITCH,HOLD,MOVE=ARMS=('A 静态保持','B 同波形切段','C 选中原位','D 正常重排')
KEYS=dict(zip(('static25','switch25','hold8','move8'),ARMS))

EMPTY='E 仅关闭空阱'
BASELINE='F 全装载静态'
REPLAY='G 全装载同波形切段'
ALL_SITES=(EMPTY,BASELINE,REPLAY)
ARMS=ARMS+ALL_SITES
KEYS.update(empty25=EMPTY,staticAll=BASELINE,switchAll=REPLAY)
CENTER='全装载居中'
KEYS['centerAll']=CENTER
DYNAMIC=ALL_SITES+(CENTER,)

def prepare(session,method):
    b=session.bank
    s=b.spec
    shot=session.pending
    data=b.first[0]
    bins=[round(f*s['period']/s['rate']) for f in b.first[3][0]]
    if method in ALL_SITES:
        src=dst=tuple(session.occupied)
    else:
        _,src,dst=compare(bins,session.occupied,shot['targets'],costs(b,MINIMUM),True)
    shot.update(selected=src,planned=dict(zip(src,dst)))
    if method!=MOVE:shot['targets']=list(src)
    if method in (STATIC,BASELINE):
        shot.update(moves=dict(zip(src,src)),drive=100,segment_frames=0)
        session.plan=None
        session.finish('static')
    elif method in (SWITCH,REPLAY):
        # S1 replays exactly one S0 period, including CH1. Reset on next capture.
        n=s['period']
        if sum(s['steps'])>n:raise ValueError('切段对照须在一个静态周期内')
        b.cycle=n
        session.plan=SimpleNamespace(restore=True,frames=n,period=n,first=b.first,final=b.first,
            segments=(data,data,data),ch=0,rate=s['rate'],steps=tuple(s['steps']),library=b.path,
            moves=dict(zip(src,src)),drop=[],drive=100,padding=n-sum(s['steps']))
    return src
