"""Assign lattice indices by local neighbours, then fit both camera vectors independently."""
import ctypes as c
import math
from collections import Counter,defaultdict,deque
from statistics import median
from burst import fast,P,I

fast.candidates.argtypes=[P,I,I,I,I,P,I]
fast.candidates.restype=I

class GridError(ValueError):pass


def affine(rows):
    n=len(rows)
    i0,j0,x0,y0=[sum(v)/n for v in zip(*rows)]
    ii=ij=jj=ix=iy=jx=jy=0.
    for i,j,x,y in rows:
        u,v=i-i0,j-j0
        ii+=u*u;ij+=u*v;jj+=v*v
        ix+=u*(x-x0);iy+=u*(y-y0)
        jx+=v*(x-x0);jy+=v*(y-y0)
    det=ii*jj-ij*ij
    if det<1e-6:raise GridError('候选点不能确定两条轴')
    ax,ay=(jj*ix-ij*jx)/det,(jj*iy-ij*jy)/det
    bx,by=(ii*jx-ij*ix)/det,(ii*jy-ij*iy)/det
    return x0-i0*ax-j0*bx,y0-i0*ay-j0*by,ax,ay,bx,by


def fit(frame,nx,ny,step,prior=None,pitches=None,trace=None):
    w,h,z,top,count=frame
    if (w,h)!=(1392,1040) or len(z)!=w*h or z.typecode!='I':raise GridError('图像格式错误')
    bg=median(z[::397])
    pitch=23.5*step
    px,py=pitches or (pitch,pitch)
    cap=12000
    buf=(I*cap)()
    n=fast.candidates(z.buffer_info()[0],w,h,int(.38*pitch),round(bg+max(count*10,(top*count-bg)*.023)),buf,cap)
    if n<0:raise GridError('背景干扰过多，无法提取网格')
    pool={(k%w,k//w) for k in buf[:n]}
    if trace is not None:trace['found']=list(pool)
    buckets=defaultdict(list)
    for x,y in pool:buckets[int(x//pitch),int(y//pitch)].append((x,y))
    # Camera CH0 points down, CH1 right. Each may independently deviate from nominal.
    edges=[(1,0,.02,1),(-1,0,-.02,-1),(0,1,1,-.062),(0,-1,-1,.062)]
    largest={}
    while pool:
        start=pool.pop()
        graph={(0,0):start}
        todo=deque([(0,0)])
        while todo:
            i,j=todo.popleft()
            x,y=graph[i,j]
            for di,dj,dx,dy in edges:
                label=(i+di,j+dj)
                if label in graph:continue
                a,b=x+dx*(px if di else py),y+dy*(px if di else py)
                left,up=int(a//pitch),int(b//pitch)
                best=None;limit=(.34*pitch)**2
                for l in range(left-1,left+2):
                    for u in range(up-1,up+2):
                        for t in buckets.get((l,u),()):
                            if t not in pool:continue
                            error=(t[0]-a)**2+(t[1]-b)**2
                            if error<limit:best=t;limit=error
                if best:
                    graph[label]=best
                    pool.remove(best)
                    todo.append(label)
        if len(graph)>len(largest):largest=graph
        if len(pool)<len(largest):break
    if len(largest)<max(12,nx*ny*.15):raise GridError(f'连续网格仅 {len(largest)} 点，无法可靠定标')
    offsets=[]
    for axis,total,other in ((0,nx,ny),(1,ny,nx)):
        counts=Counter(p[axis] for p in largest)
        supported=[k for k,v in counts.items() if v>=max(2,.25*other)]
        if not supported:raise GridError('轴边界缺少支持点')
        lo,hi=min(supported),max(supported)
        # A faint extra row of secondary maxima can extend a complete grid.
        # Accept only an unambiguous consecutive block, never infer a missing edge.
        if hi-lo+1>total:
            strong=[k for k,v in counts.items() if v>=.90*other]
            if (len(strong)==total and max(strong)-min(strong)+1==total
                    and all(v<.50*other for k,v in counts.items() if k not in strong)):
                lo,hi=min(strong),max(strong)
        if hi-lo+1==total:offsets.append((lo+hi)/2)
        elif prior is not None and hi-lo+1<=total+1:offsets.append(None)
        else:raise GridError(f'CH{axis} 可靠边界覆盖 {hi-lo+1}/{total}，无法确定绝对频点')
    if None in offsets:
        # With a clipped edge, only a previously anchored scan may fix the missing index.
        cx,cy=prior
        x0,y0,ax,ay,bx,by=affine([(i,j,x,y) for (i,j),(x,y) in largest.items()])
        det=ax*by-bx*ay
        uv=((by*(cx-x0)-bx*(cy-y0))/det,(ax*(cy-y0)-ay*(cx-x0))/det)
        for k in (0,1):
            if offsets[k] is None:
                off=round(uv[k]-.5)+.5
                if abs(off-uv[k])>.3:raise GridError('边缘不完整且参考中心漂移，无法核实编号')
                if max(abs(ij[k]-off) for ij in largest)> (nx if k==0 else ny)/2+3:
                    raise GridError('候选点超出预计边界过远')
                offsets[k]=off
    rows=[(i-offsets[0],j-offsets[1],x,y) for (i,j),(x,y) in largest.items()
          if abs(i-offsets[0])<nx/2 and abs(j-offsets[1])<ny/2]
    for _ in range(3):
        cx,cy,ax,ay,bx,by=affine(rows)
        errs=[math.hypot(x-cx-i*ax-j*bx,y-cy-i*ay-j*by) for i,j,x,y in rows]
        good=[v for e,v in zip(errs,rows) if e<.38*pitch]
        if len(good)==len(rows):break
        if len(good)<len(largest)*.7:raise GridError('网格残差过大，检查像差或频率顺序')
        rows=good
    angle=math.degrees(math.atan2(abs(ax*by-bx*ay),ax*bx+ay*by))
    if not (65<angle<115 and .75*px<ay<1.25*px and .75*py<bx<1.25*py):
        raise GridError('拟合方向或点距不可靠')
    if prior and math.dist(prior,(cx,cy))>.42*pitch:raise GridError('相邻扫描中心偏移过大，可能错位一个频点')
    return dict(center=[cx,cy],CH0=[ax,ay],CH1=[bx,by],angle_deg=angle,
                candidate_count=n,fit_count=len(rows),median_error_px=median(errs))

