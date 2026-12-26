"""Ordered source selection. Native and preview paths share integer costs."""
import csv, math
from bisect import bisect_left

FIRST='原版 C（前 N 个）'
MINIMUM='最小搬运距离'
TOTAL='最小总距离'
KEEP='最大原位保留'
SURVIVE='最大预测存活率'
ALGORITHMS=(FIRST,MINIMUM,TOTAL,KEEP,SURVIVE)

def algorithm(options):
    name=options.get('algorithm',FIRST)
    if name not in ALGORITHMS:raise ValueError('未知重排列算法，请重新选择')
    return name

def load_curve(path):
    with open(path,encoding='utf-8-sig',newline='') as fp:
        rows=csv.DictReader(fp)
        if rows.fieldnames!=['us','distance_MHz','survival']:
            raise ValueError('CSV 表头必须为 us,distance_MHz,survival')
        points=[]
        for row in rows:
            if None in row or None in row.values():raise ValueError('校准表列数不正确')
            points.append(tuple(map(float,row.values())))
    if len(points)<2 or points[0][1]!=0:raise ValueError('至少两行，从 0 MHz 开始')
    last=-1
    for t,d,p in points:
        if not all(map(math.isfinite,(t,d,p))) or not (t==points[0][0]>0 and d>last and 0<p<=1):
            raise ValueError('需相同的正移动时间、递增的距离和 (0,1] 的存活概率')
        last=d
    return tuple(points)

def costs(bank,name,curve=None):
    s=bank.spec
    freq=bank.first[3][0]
    hz=s['rate']/s['period']
    bins=[round(f/hz) for f in freq]
    if len(bins)!=25 or any(a>=b for a,b in zip(bins,bins[1:])):
        raise ValueError('新算法需要 CH0 频率递增的 25 点')
    if name==SURVIVE:
        if not curve:raise ValueError('请在重排列页导入实测存活率 CSV')
        if abs(curve[0][0]*s['rate']/1e6-(s['steps'][1]-s.get('clear_samples',0)))>.5:
            raise ValueError('校准移动时间与移动库不符')
        ds=[row[1] for row in curve]
        if ds[-1]<(bins[-1]-bins[0])*hz/1e6:raise ValueError('校准表须覆盖全阵列扫频范围，禁止外推')
    def weight(delta):
        if name==KEEP:return delta+int(delta!=0)*(25*(bins[-1]-bins[0])+1)
        if name!=SURVIVE:return delta
        d=delta*hz/1e6
        j=max(1,bisect_left(ds,d))
        a,b=curve[j-1][2],curve[j][2]
        u=(d-ds[j-1])/(ds[j]-ds[j-1])
        return round(-math.log((1-u)*a+u*b)*1e9)
    return tuple(weight(abs(a-b)) for a in bins for b in bins)

def compare(freq,occupied,goals,weights=None,bottleneck=True):
    src,dst=sorted(set(occupied)),sorted(set(goals))
    if not dst or not set(src+dst)<=set(range(len(freq))) or len(src)<len(dst):
        raise ValueError('目标无效或装载不足')
    if any(a>=b for a,b in zip(freq,freq[1:])):raise ValueError('量化后频率须严格升序')
    n=len(dst)
    def cost(i,k):
        j=dst[k-1]
        return weights[i*len(freq)+j] if weights is not None else abs(freq[i]-freq[j])
    limit=[0]+[math.inf]*n
    if bottleneck:
        for i in src:
            for k in range(n,0,-1):
                limit[k]=min(limit[k],max(limit[k-1],cost(i,k)))
    best=[(0,())]+[None]*n
    for i in src:
        for k in range(n,0,-1):
            d=cost(i,k)
            if d>limit[n] or best[k-1] is None:continue
            total,path=best[k-1]
            candidate=total+d,path+(i,)
            if best[k] is None or candidate<best[k]:best[k]=candidate
    return tuple(src[:n]),best[n][1],tuple(dst)
