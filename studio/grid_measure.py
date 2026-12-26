"""Camera-only 2D measurements. Coordinates in image pixels, rows in Y table order."""
from array import array
from math import exp, sin, cos, dist, isfinite
from statistics import mean, median, pstdev
from intensity_2d import analyze


def relative_rms(matrix):
    data = [v for row in matrix for v in row]
    return pstdev(data) / mean(data)


def estimate(matrix):
    # Fit unit target in intensity space by alternating positive least squares.
    # Assumes fixed optical response and arbitrary independent axis gains.
    data = [list(row) for row in matrix]
    previous = relative_rms(data)
    for _ in range(60):
        for axis in range(2):
            scaled = []
            for row in data:
                gain = sum(row) / sum(v*v for v in row)
                scaled.append([v*gain for v in row])
            data = list(zip(*scaled))
        current = relative_rms(data)
        if abs(previous-current) < 1e-9:
            break
        previous = current
    return data, current


def positions(freq):
    seq = sorted(freq)
    if len(seq)<2 or len(set(seq))!=len(seq) or not all(map(isfinite,seq)):
        raise ValueError('每轴至少需要两个不同的实际频率')
    return [(v-seq[0])/(seq[-1]-seq[0]) for v in freq]


def synthetic(fx,fy,angle=.065,bits=14):
    xs,ys=positions(fx),positions(fy)
    def span(a):
        seq=sorted(a)
        return 20/min(b-a for a,b in zip(seq,seq[1:]))
    dx,dy=span(xs),span(ys)
    c,s=cos(angle),sin(angle)
    w,h=round(dx*abs(c)+dy*abs(s))+44,round(dx*abs(s)+dy*abs(c))+44
    if w*h>12000000:raise ValueError('模拟图过大，请减小频率跨度或增大最小间隔')
    img=array('H',[12])*(w*h)
    for j,t in enumerate(ys):
        for i,u in enumerate(xs):
            x=round(w/2+(u-.5)*dx*c-(t-.5)*dy*s)
            y=round(h/2+(u-.5)*dx*s+(t-.5)*dy*c)
            peak=(1<<bits)*.45*exp(.2*sin(9*u)+.14*cos(4*t)+.08*sin(13*u+6*t))
            for a in range(-7,8):
                for b in range(-7,8):
                    img[(y+b)*w+x+a]+=round(peak*exp(-(a*a+b*b)/4.5))
    return w,h,img,img,1


def enough(count,total):
    return 85*total<100*count<=100*total

def projected_slots(values,freq,flip,center):
    """Match a projection to frequency slots, allowing interior and edge gaps."""
    from bisect import bisect_left
    seq=positions(freq)
    order=sorted(range(len(seq)),key=seq.__getitem__,reverse=flip)
    t=[1-seq[k] if flip else seq[k] for k in order]
    lo,hi=min(values),max(values)
    n=len(t)
    if hi-lo<2:raise ValueError('不能区分网格各轴')
    # Group tiny differences caused by pixel rounding before fitting endpoints.
    tol=max(1.6,.18*(hi-lo)*min(b-a for a,b in zip(t,t[1:])))
    groups=[]
    for v in sorted(values):
        if not groups or v-groups[-1][0]>tol:groups.append([])
        groups[-1].append(v)
    left,right=median(groups[0]),median(groups[-1])
    best=None
    budget=max(0,n-max(2,(85*n)//100+1))
    for skip in range(budget+1):
        for first in range(skip+1):
            last=n-1-(skip-first)
            scale=(right-left)/(t[last]-t[first])
            if scale<=0:continue
            start=left-t[first]*scale
            ids=[]
            errors=[]
            for g in groups:
                x=(median(g)-start)/scale
                j=min(n-1,bisect_left(t,x))
                if j and abs(t[j-1]-x)<abs(t[j]-x):j-=1
                pitch=min([abs(t[j]-t[k]) for k in (j-1,j+1) if 0<=k<n])
                ids.append(order[j])
                errors.append(abs(x-t[j])/pitch)
            if max(errors)>.42:continue
            score=(round(sum(e*e for e in errors)/len(errors)+skip*.0001,9),abs(start+scale/2-center))
            if best is None or score<best[0]:
                lookup={v:j for j,g in zip(ids,groups) for v in g}
                best=score,[lookup[v] for v in values]
    if best is None:raise ValueError('候选峰不能可靠匹配频率表')
    return best[1]

def complete_grid(found,axes,swap,flips,size,trace):
    w,h=size
    if len(axes)==1:
        dim=int(max(y for x,y in found)-min(y for x,y in found)>max(x for x,y in found)-min(x for x,y in found))
        ids=projected_slots([p[dim] for p in found],axes[0],flips[0],size[dim]/2)
        grid={(i,0):p for i,p in zip(ids,found)}
    else:
        # Estimate the two camera directions independently from nearby neighbours.
        def slope(d):
            ordered=sorted(found,key=lambda p:p[d])
            samples=[]
            for k in range(0,len(ordered),max(1,len(ordered)//400)):
                p=ordered[k]
                nearest=float('inf')
                for j in range(k+1,len(ordered)):
                    q=ordered[j]
                    dx=q[d]-p[d]
                    if dx>=nearest:break
                    dy=q[1-d]-p[1-d]
                    if abs(dy)<.55*dx and dx*dx+dy*dy<nearest*nearest:
                        nearest=(dx*dx+dy*dy)**.5
                        ratio=dy/dx
                if nearest<float('inf'):samples.append(ratio)
            if not samples:return 0.
            initial=median(samples)
            # Refine with longer baselines to suppress pixel rounding.
            ratios=[]
            for p in ordered[::max(1,len(ordered)//80)]:
                candidates=[]
                for q in ordered:
                    dx=q[d]-p[d]
                    if 25<dx<190 and abs(q[1-d]-p[1-d]-initial*dx)<5:
                        candidates.append((dx,(q[1-d]-p[1-d])/dx))
                if candidates:ratios.append(max(candidates)[1])
            if ratios:return median(ratios)
            return initial
        a,b=slope(0),slope(1)
        coords=[[x-b*y for x,y in found],[y-a*x for x,y in found]]
        centers=[(w-b*h)/2,(h-a*w)/2]
        labels=[projected_slots(coords[k^int(swap)],axis,flips[k],centers[k^int(swap)]) for k,axis in enumerate(axes)]
        grid=dict(zip(zip(*labels),found))
    if len(grid)!=len(found):raise ValueError('候选峰编号冲突')
    return fill_positions(grid,axes,trace)

def fill_positions(grid,axes,trace):
    from lattice import affine
    xs=positions(axes[0])
    ys=positions(axes[1]) if len(axes)>1 else [0]
    if len(ys)==1:
        t=mean(xs[i] for i,j in grid)
        den=sum((xs[i]-t)**2 for i,j in grid)
        if den==0:raise ValueError('无法推断直线方向')
        def fit(d):
            slope=sum((xs[i]-t)*p[d] for (i,j),p in grid.items())/den
            return mean(p[d] for p in grid.values())-t*slope,slope
        x0,a=fit(0);y0,b=fit(1)
        c=d=0
    else:
        x0,y0,a,b,c,d=affine([(xs[i],ys[j],x,y) for (i,j),(x,y) in grid.items()])
    missing={(i,j):(round(x0+a*u+c*v),round(y0+b*u+d*v))
             for i,u in enumerate(xs) for j,v in enumerate(ys) if (i,j) not in grid}
    if trace is not None:trace.update(grid=grid,estimated=missing)
    return {**grid,**missing}



def peaks(frame,expected,search_radius=4,trace=None,partial=False):
    if not 1<=search_radius<=20:raise ValueError("寻峰半径应为 1–20 px")
    r=search_radius
    w,h,z,_,n=frame
    sample=z[::max(1,len(z)//10000)]
    base=median(sample)
    floor=base+max(3*n,8*median(abs(v-base) for v in sample),.12*(max(z)-base))
    # Smooth only for localization. Clip neighbourhoods to valid 3x3 centers.
    offsets=[a+b*w for a in range(-1,2) for b in range(-1,2)]
    def score(k):
        return sum(int(z[k+d]) for d in offsets)
    found=[]
    if trace is not None:trace['found']=found
    for k,v in enumerate(z):
        if v<=floor:continue
        y,x=divmod(k,w)
        if not (4<=x<w-4 and 4<=y<h-4):continue
        level=score(k)
        if level<=9*floor or sum(z[k+d]>base+.15*(v-base) for d in offsets)<3:continue
        if any(score(k+d)>level for d in (-1,1,-w,w)):continue
        if x<5 or x>=w-5 or y<5 or y>=h-5:raise ValueError('候选光斑过于靠近图像边缘')
        if any((score(k+d),-d)>(level,0) for j in range(max(-r,1-y),min(r,h-2-y)+1)
               for d in range(j*w+max(-r,1-x),j*w+min(r,w-2-x)+1) if d):continue
        found.append((x,y))
        if len(found)>expected+100:raise ValueError('候选峰过多，请检查曝光和背景')
    if len(found)!=expected and not (partial and enough(len(found),expected)):
        raise ValueError(f'检测到 {len(found)} 个峰，预计 {expected} 个。请检查漏点、杂光、通道或曝光')
    return found


def measure_grid(frame,fx,fy,bits,radius=4,swap=False,flipx=False,flipy=False,integrated=True,search_radius=4,trace=None):
    w,h,z,high,n=frame
    if max(high)>=(1<<bits)-1:raise ValueError('存在饱和像素，请降低曝光或检查有效位')
    if not 1<=radius<=50:raise ValueError('测量半宽应为 1–50 px')
    xs,ys=positions(fx),positions(fy)
    found=peaks(frame,len(xs)*len(ys),search_radius,trace,partial=True)
    if len(found)<len(xs)*len(ys):
        grid=complete_grid(found,[fx,fy],swap,[flipx,flipy],(w,h),trace)
    else:
        # Extreme projections identify corners for near-horizontal/vertical arrays.
        def corner(a,b):
            return max(found,key=lambda p:a*p[0]+b*p[1])
        o,u,v,q=[corner(a,b) for a,b in [(-1,-1),(1,-1),(-1,1),(1,1)]]
        if swap:u,v=v,u
        ax,ay=u[0]-o[0],u[1]-o[1]
        bx,by=v[0]-o[0],v[1]-o[1]
        det=ax*by-ay*bx
        if not det or len({o,u,v,q})!=4:raise ValueError('无法确定网格四角，请检查方向和杂光')
        def match(t,seq,flip):
            if flip:t=1-t
            k=min(range(len(seq)),key=lambda i:abs(seq[i]-t))
            gap=min(abs(seq[k]-p) for i,p in enumerate(seq) if i!=k)
            if abs(seq[k]-t)>.35*gap:raise ValueError('峰位置偏离频率网格，请检查 X/Y 方向、翻转或杂光')
            return k
        grid={}
        for x,y in found:
            dx,dy=x-o[0],y-o[1]
            i=match((dx*by-dy*bx)/det,xs,flipx)
            j=match((dy*ax-dx*ay)/det,ys,flipy)
            if (i,j) in grid:raise ValueError('多个峰对应同一频点，请检查坐标方向')
            grid[i,j]=(x,y)
        if trace is not None:trace['grid']=grid
    outer=radius+3
    def overlaps(x,y,p):
        if integrated:return max(abs(x-p[0]),abs(y-p[1]))<=2*outer
        return dist((x,y),p)<=2*outer
    cells={}
    for x,y in grid.values():
        a,b=x//(2*outer+1),y//(2*outer+1)
        for k in range(a-1,a+2):
            for l in range(b-1,b+2):
                if any(overlaps(x,y,p) for p in cells.get((k,l),())):
                    raise ValueError('光斑积分或背景区域重叠，请减小测量半宽')
        cells.setdefault((a,b),[]).append((x,y))
    def integrate(i,j):
        x,y=grid[i,j]
        if min(x,y,w-x-1,h-y-1)<outer:raise ValueError('背景环超出图像边界')
        disk,ring=[],[]
        for a in range(-outer,outer+1):
            for b in range(-outer,outer+1):
                d=a*a+b*b
                val=z[(y+b)*w+x+a]/n
                if integrated:
                    distance=max(abs(a),abs(b))
                    if distance<=radius:disk.append(val)
                    elif distance>=radius+2:ring.append(val)
                elif d<=radius**2:disk.append(val)
                elif (radius+2)**2<=d<=outer**2:ring.append(val)
        bg=median(ring)
        signal=sum(disk)-bg*len(disk)
        if signal<=0 or max(disk)-bg<=max(3,9*median(abs(v-bg) for v in ring)):
            raise ValueError(f'已找到 {len(found)} 个峰，X{i+1} Y{j+1} 信号过低')
        return x,y,bg,signal if integrated else max(disk)-bg
    points=[[integrate(i,j) for i in range(len(xs))] for j in range(len(ys))]
    raw=[[p[3] for p in row] for row in points]
    residual,err=estimate(raw)
    return dict(analyze(raw),raw=raw,points=points,rms=relative_rms(raw),
                fitted=residual,fit_rms=err,avg=mean(map(mean,raw)))
