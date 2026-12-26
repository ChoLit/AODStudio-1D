"""Offline PyBSI pairing. No camera or AWG access."""
import csv,json,math,sys
from collections import Counter,defaultdict
from datetime import datetime
from pathlib import Path

def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def ns(value):
    return round(datetime.fromisoformat(value).timestamp()*1e6)*1000

def experiment(root):
    m=load(root/'experiment.json')
    if not (m['mode']=='Sequence' and m['cycle']==3 and m['frames_per_setting']%3==0
            and m['analysis'] and m['shared_memory'] and m['outputs'][2]):
        raise ValueError('PyBSI 需 Sequence、3 帧/周期、每组整周期、原子分析、共享内存及逐帧 0/1 保存')
    return m

def frames(root):
    rows={}
    path=root/'occupancy.csv'
    if not path.exists():return rows
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        if [k for k in reader.fieldnames or [] if k.startswith('ID')]!=[f'ID{i}' for i in range(25)]:
            raise ValueError('需 ID0 至 ID24 共 25 个阱')
        for row in reader:
            try:i=int(row['global_index'])
            except (ValueError,TypeError):continue
            if i in rows:
                rows[i]=None
                continue
            try:
                bits=''.join(row[f'ID{k}'] for k in range(25))
                if len(bits)!=25 or set(bits)-set('01') or None in row:raise ValueError()
                rows[i]=(int(row['local_index']),int(row['var_index']),ns(row['timestamp']),bits)
            except (ValueError,TypeError):rows[i]=None
    return rows

def classify(s,rows,dup,size):
    i=s['frame']
    static=s['status']=='static'
    if static:
        from scan_controls import STATIC,BASELINE
        if s['method'] not in (STATIC,BASELINE) or s.get('segment_frames')!=0:return '静态对照不匹配'
    elif s['status'] not in ('returned','short'):return s['status']
    if i in dup:return '重复尝试'
    if i not in rows:return '缺 F1'
    if i+1 not in rows:return '缺 F2'
    if not rows[i] or not rows[i+1]:return '重复或损坏帧'
    l,v,t,b=rows[i]
    k,w,u,c=rows[i+1]
    if not (v==w and l+1==k<=size and 1<=l and l%3==1 and v*size+l==i and b==s['bits']):
        return '帧号或占据不符'
    if not (0<=s['publish_ns']-t<=500_000_000 and s['publish_ns']<=s['x0_ns']<u):
        return '时间不符'
    s['F2']=c
    if s['status']=='short':return '装载不足'
    if not static and not s['x0_ns']<=s['ready_ns']<=s['returned_ns']<u:return 'F2 时序未确认'
    from scan_controls import ALL_SITES
    from scan_controls import CENTER
    if s['method']==CENTER:
        src=[j for j,x in enumerate(b) if x=='1']
        start=(25-len(src))//2
        goal=list(range(start,start+len(src)))
        if not src or s['N']!=len(src) or s['targets']!=goal or {int(k):v for k,v in s['moves'].items()}!=dict(zip(src,goal)):
            return '全装载居中与 F1 不符'
    if s['method'] in ALL_SITES:
        sites=[j for j,val in enumerate(b) if val=='1']
        if s['targets']!=sites or s['N']!=len(sites) or {int(k):v for k,v in s['moves'].items()}!={j:j for j in sites}:
            return '原位对照与 F1 不符'
    s['filled']=sum(c[j]=='1' for j in s['targets'])
    s['outside']=c.count('1')-s['filled']
    s['exact']=int(s['outside']==0 and s['filled']==s['N'])
    return '成功' if s['filled']==s['N'] else '失败'

def ratio(a,b):return a/b if b else ''

def summary(group):
    counts=Counter(s['result'] for s in group)
    x=counts['成功']
    n=x+counts['失败']
    short=counts['装载不足']
    low=high=''
    if n:
        z=1.95996398454
        mid=(x+z*z/2)/(n+z*z)
        half=z*math.sqrt(x*(1-x/n)+z*z/4)/(n+z*z)
        low,high=max(0,mid-half),min(1,mid+half)
    return [len(group),short,len(group)-n-short,n,x,ratio(x,n),low,high,
            ratio(sum(s.get('filled',0) for s in group),n*group[0]['N']) if group else '',
            ratio(x,len(group)),sum(s.get('outside',0)>0 for s in group),
            ratio(sum(s.get('outside',0) for s in group),n),
            ratio(sum(s.get('exact',0) for s in group),n)]

def save(path,header,rows):
    tmp=path.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    tmp.replace(path)

def report(folder):
    folder=Path(folder)
    cfg=load(folder/'scan.json')
    root=folder.parent
    m=experiment(root)
    if m['started']!=cfg['started']:raise ValueError('PyBSI 实验目录不匹配')
    rows=frames(root)
    shots=[json.loads(line) for line in (folder/'shots.jsonl').read_text(encoding='utf8').splitlines()]
    dup={i for i,n in Counter(s['frame'] for s in shots).items() if n>1}
    groups=defaultdict(list)
    by_load=defaultdict(list)
    from scan_controls import DYNAMIC
    for item in cfg['schedule']:
        if item[0] not in DYNAMIC:groups[tuple(item)]
    for s in shots:
        s['result']=classify(s,rows,dup,m['frames_per_setting'])
        key=(s['method'],s['N'])+((s['move_us'],) if 'move_us' in s else ())
        if len(cfg['schedule'][0])==4:key+=(s['clear_us'],)
        groups[key].append(s)
        by_load[key+(s['loaded'],)].append(s)
    cols='method N move_us clear_us loaded frame result filled outside exact bits F2 targets moves drive ready_ms publish_ns x0_ns ready_ns returned_ns status'.split()
    save(folder/'detail.csv',cols,([json.dumps(s[k]) if k in ('bits','F2') and k in s else s.get(k,'') for k in cols] for s in shots))
    for table,file,extra in [(groups,'summary',[]),(by_load,'by_load',['F1装载数'])]:
        header=['算法','目标数']+['移动时间us','清空等待us'][:len(cfg['schedule'][0])-2]+extra+['尝试','装载不足','无效','有效','成功','满阵概率','Wilson下限95%','Wilson上限95%','平均填充率','成功数/全部尝试','区外有原子轮数','平均区外占据数','目标全满且区外空概率']
        save(folder/(file+'.csv'),header,([*k,*summary(table[k])] for k in sorted(table)))
    return str(dict(Counter(s['result'] for s in shots)))+'  PyBSI '+m['status']

if __name__=='__main__':print(report(sys.argv[1]))
