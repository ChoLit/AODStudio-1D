"""Single row of spots. Coordinates are pixel centres, origin top left."""
import math, statistics as st

from trap_feedback import factors

def measure(frame,hz,amps,ends,radius,exponent,saturation,integrate=True,legacy=False,locked=None,square=False):
    w,h,sums,peaks,count=frame
    if len(hz)<2 or len(set(hz))!=len(hz) or min(amps)<=0:raise ValueError('需要至少两个不同频率，振幅均大于零')
    if not 0<exponent<=1 or not 1<=radius<=100:raise ValueError('指数 (0,1]，半径 1–100 px')
    coeff=factors(hz,legacy)
    (x,y),(u,v)=ends
    r=radius
    d=math.dist(*ends)
    order=sorted(range(len(hz)),key=hz.__getitem__)
    freq=sorted(hz)
    span=freq[-1]-freq[0]
    gap=d*min(b-a for a,b in zip(freq,freq[1:]))/span
    if gap<=2*r:raise ValueError('积分区域重叠，请减小半径或重新选取两端')
    values=[None]*len(hz)
    centres=[]
    for k,i in enumerate(order):
        t=(hz[i]-freq[0])/span
        px,py=round(x+(u-x)*t),round(y+(v-y)*t)
        def disk(a,b,r=r,box=False):
            if a<r or a>=w-r or b<r or b>=h-r:raise ValueError(f'第 {i+1} 行光斑区域越界')
            for dx in range(-r,r+1):
                for dy in range(-r,r+1):
                    if box or dx*dx+dy*dy<=r*r:
                        j=(b+dy)*w+a+dx
                        yield sums[j]/count,a+dx,b+dy,peaks[j]
        if locked is not None:
            a,b=locked[i]
        else:
            search=max(1,min(12,int((gap-1)/2)))
            _,a,b,_=max(disk(px,py,search))
            if math.hypot(a-px,b-py)>=search-.25:
                raise ValueError(f'频点表第 {i+1} 行峰值在搜索边缘，预测 ({px},{py})，检测 ({a},{b})，请自动寻峰或重选两端')
        if centres and math.dist(centres[-1],(a,b))<=2*r:raise ValueError('定位后积分区域重叠')
        if square and any(max(abs(a-cx),abs(b-cy))<=2*(r+3) for cx,cy in centres):
            raise ValueError('光斑积分或背景区域重叠，请减小测量半宽')
        centres.append((a,b))
        pixels=list(disk(a,b,box=square))
        if max(p[3] for p in pixels)>=saturation:raise ValueError(f'第 {i+1} 行存在饱和像素，请降低曝光再拍')
        if square:
            if min(a,b,w-1-a,h-1-b)<r+3:raise ValueError('背景框超出图像边界')
            ring=[z for z,xx,yy,_ in disk(a,b,r+3,True) if max(abs(xx-a),abs(yy-b))>=r+2]
        else:
            outer=min(8 if r<5 else r,int((gap-1)/2),a,b,w-1-a,h-1-b)
            if outer<3:raise ValueError('光斑边缘背景区域不足')
            ring=[z for z,xx,yy,_ in disk(a,b,outer) if (xx-a)**2+(yy-b)**2>=(outer-1)**2]
        bg=st.median(ring)
        peak=max(p[0] for p in pixels)-bg
        noise=1.4826*st.median(abs(z-bg) for z in ring)
        if peak<=max(3,6*noise) or sum(p[0]-bg>.15*peak for p in pixels)<3:
            raise ValueError(f'第 {i+1} 行信号过弱或疑似坏点')
        intensity=sum(p[0]-bg for p in pixels) if integrate else peak
        if intensity<=0:raise ValueError(f'第 {i+1} 行扣背景后光强无效')
        values[i]=(a,b,bg,intensity,intensity*coeff[i])
    signals=[row[4] for row in values]
    avg=st.mean(signals)
    corrected=[amp*(avg/s)**exponent for amp,s in zip(amps,signals)]
    return values,corrected,st.stdev(signals)/avg

