"""Measure a fixed pair of tone tables without selecting or resizing the grid."""
import math,statistics as st
from array import array
from burst import fast
from auto25 import amps,channels
from diagnostics import log

BACKGROUND_MODES=('局部背景','实拍背景','实拍背景＋局部残余')
STEP=996/1024
def predicted(i,j,nx,ny,step=STEP):
    u=(i-(nx-1)/2)*step/STEP
    v=(j-(ny-1)/2)*step/STEP
    return 498.69+.4382*u+22.98*v,460.39+22.785*u-1.42*v

def measure(frame,nx,ny,r=6,ref=None,step=STEP,geometry=None,report=None,bits=14,integrate=True,search_radius=None,axes=None,trace=None,*,light=None,dark=None,local=True):
    if search_radius is not None and not 1<=search_radius<=20:raise ValueError("寻峰半径应为 1–20 px")
    w,h,z,top,count=frame
    if top>=(1<<bits)-1:raise ValueError('画面饱和，请减小曝光')
    if min(w,h)<2*r+7 or z.typecode!='I' or len(z)!=w*h:raise ValueError('相机图像格式错误')
    outer=r+3
    region,ring=[],[]
    def overlaps(p,q):
        if integrate:return max(abs(p[0]-q[0]),abs(p[1]-q[1]))<=2*outer
        return math.dist(p,q)<=2*outer
    for a in range(-outer,outer+1):
        for b in range(-outer,outer+1):
            if integrate:
                distance=max(abs(a),abs(b))
                if distance<=r:region.append(a*w+b)
                elif distance>=r+2:ring.append(a*w+b)
            else:
                d=a*a+b*b
                if d<=r*r:region.append(a*w+b)
                if (r+2)**2<=d<=outer**2:ring.append(a*w+b)
    # Peak registration uses nonnegative pixels. Photometry keeps signed differences.
    if dark is not None:
        if light is None or len(light)!=len(z) or len(dark)!=len(z):raise ValueError('背景与亮帧尺寸不同')
        def value(i):return light[i]-dark[i]
    else:value=z.__getitem__
    def intensity(x,y):
        k=y*w+x
        samples=[value(k+d) for d in ring]
        level=st.median(samples)
        noise=st.median(abs(t-level) for t in samples)
        bg=level if local else 0
        signal=(sum(value(k+d) for d in region)-len(region)*bg)/count
        peak=sum(value(k+a+b) for a in (-w,0,w) for b in (-1,0,1))/9-level
        if signal>0 and peak>max(12*count,8*noise):
            return signal if integrate else (max(value(k+d) for d in region)-bg)/count
        return 0.
    def model(i,j):
        if geometry is None:return predicted(i,j,nx,ny,step)
        u,v=i-(nx-1)/2,j-(ny-1)/2
        return tuple(z+a*u+b*v for z,a,b in zip(geometry['center'],geometry['CH0'],geometry['CH1']))
    # Grow outwards using measured offsets of adjacent inner sites.
    result={}
    def order(pair):
        i,j=pair
        return abs(i-(nx-1)/2)+abs(j-(ny-1)/2)
    for i,j in sorted(((i,j) for i in range(nx) for j in range(ny)),key=order):
        px,py=model(i,j)
        if ref is not None:
            px,py=ref[j][i][:2]
            radius=4
        else:
            nearby=[]
            for u,v in ((i+1,j),(i-1,j),(i,j+1),(i,j-1)):
                if (u,v) in result and result[u,v][2]>0:
                    a,b=model(u,v)
                    nearby.append((result[u,v][0]-a,result[u,v][1]-b))
            if nearby:
                px+=sum(p[0] for p in nearby)/len(nearby)
                py+=sum(p[1] for p in nearby)/len(nearby)
            radius=min(8,round(10*step/STEP))
        # One guard pixel allows peaks exactly on the requested boundary.
        if search_radius is not None:radius=search_radius+1
        px,py=round(px),round(py)
        result[i,j]=(px,py,0.)
        if min(px,py,w-1-px,h-1-py)<outer:continue
        k=fast.locate(z.buffer_info()[0],w,h,px,py,radius)
        x,y=k%w,k//w
        if k<0 or min(x,y,w-x-1,h-y-1)<outer or max(abs(x-px),abs(y-py))>=radius:continue
        result[i,j]=(x,y,intensity(x,y))
    bad=set()
    cells={}
    for key,(x,y,v) in result.items():
        if not v:continue
        a,b=x//(2*outer),y//(2*outer)
        for u in range(a-1,a+2):
            for t in range(b-1,b+2):
                for other in cells.get((u,t),[]):
                    if overlaps((x,y),result[other][:2]):bad.update((key,other))
        cells.setdefault((a,b),[]).append(key)
    if report is not None:
        report.update(rejected_before_overlap=sum(t[2]<=0 for t in result.values()),overlap=len(bad))
    for key in bad:result[key]=(*result[key][:2],0.)
    if axes and not bad:
        from grid_measure import enough,fill_positions
        good={key:p[:2] for key,p in result.items() if p[2]>0}
        if len(good)<nx*ny and enough(len(good),nx*ny):
            fitted=fill_positions(good,axes,None)
            guesses={key:p for key,p in fitted.items() if key not in good}
            if trace is not None:trace.setdefault('estimated',{}).update(guesses)
            for key,(x,y) in guesses.items():
                result[key]=(x,y,0.)
                if min(x,y,w-x-1,h-y-1)<outer:continue
                if any(overlaps((x,y),p) for other,p in fitted.items() if other!=key):continue
                result[key]=(x,y,intensity(x,y))
        if report is not None:report['estimated']=[list(k) for k in (trace or {}).get('estimated',{})]
    return [[result[i,j] for i in range(nx)] for j in range(ny)]

def fake(cfg,base,ms,count,selected=None):
    from array_wave import LENS,FS
    grid=FS/LENS[cfg['length']]
    # Model the actual output frequencies. Normalize the overall camera response
    # once against the initial per-axis RMS, not separately for each tone.
    hz=[[round(float(row[0])*1e6/grid)*grid for row in ch['points']] for ch in [cfg['channels'][k] for k in channels(cfg,selected)]]
    uv=[[(f-(max(axis)+min(axis))/2)/(1e6*STEP) for f in axis] for axis in hz]
    w,h=1392,1040
    z=array('I',[200*count])*(w*h)
    kernels=[(w*a+b,math.exp(-(a*a+b*b)/9)) for a in range(-7,8) for b in range(-7,8)]
    gains=[]
    for ch in channels(cfg,selected):
        scale=st.mean(v*v for v in amps(base,ch))
        gains.append([v*v/scale for v in amps(cfg,ch)])
    if len(uv)==1:
        uv.append([0])
        gains.append([1])
    for i,u in enumerate(uv[0]):
        for j,v in enumerate(uv[1]):
            x,y=predicted(u,v,1,1)
            response=math.exp(.19*math.sin(.4*u)+.22*math.cos(.7*v)+.055*math.sin(.8*u+.4*v))
            value=min(16383.,ms*1500*response*gains[0][i]*gains[1][j])
            k=round(x)+w*round(y)
            if 8<=x<w-8 and 8<=y<h-8:
                for d,t in kernels:z[k+d]+=round(value*t)*count
    return w,h,z,max(z)//count,count
