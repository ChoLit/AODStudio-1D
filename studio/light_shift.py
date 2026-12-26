"""Evaluate one fixed calibration on the actual AWG frequency grid (Hz)."""
from bisect import bisect_right
from math import fsum,isfinite

METHODS=('逐点系数','一次拟合','二次拟合','线性插值','PCHIP 插值')
INPUTS=('相对系数','光移绝对值')

def validate(matrix,axes):
    cols=len(axes[0])
    rows=1 if len(axes)==1 else len(axes[1])
    if len(matrix)!=rows or any(len(r)!=cols for r in matrix):
        raise ValueError(f'需要 {rows} 行 × {cols} 列，行对应 Y，列对应 X')
    values=[[float(x) for x in r] for r in matrix]
    if any(not isfinite(x) or x<=0 for r in values for x in r):
        raise ValueError('光移或系数必须为有限正数，请检查输入及拟合结果')
    return values

def _slopes(x,y):
    h=[b-a for a,b in zip(x,x[1:])]
    d=[(b-a)/s for a,b,s in zip(y,y[1:],h)]
    if len(d)==1:return d*2
    def end(a,b,p,q):
        v=((2*a+b)*p-a*q)/(a+b)
        if v*p<=0:return 0.
        return 3*p if p*q<0 and abs(v)>3*abs(p) else v
    slopes=[end(h[0],h[1],d[0],d[1])]
    for a,b,p,q in zip(h,h[1:],d,d[1:]):
        u,v=2*b+a,b+2*a
        slopes.append((u+v)/(u/p+v/q) if p*q>0 else 0.)
    return slopes+[end(h[-1],h[-2],d[-1],d[-2])]

def _curve(freq,values,target,method):
    x,y=zip(*sorted(zip(freq,values)))
    if min(target)<x[0] or max(target)>x[-1]:
        raise ValueError(f'当前频率超出标定范围 {x[0]/1e6:.12g}–{x[-1]/1e6:.12g} MHz，禁止外推')
    if method in METHODS[1:3]:
        # Orthogonal basis 1, z, z²-a-bz on the centered and scaled grid.
        n=len(x)
        if method==METHODS[2] and n<3:raise ValueError('二次拟合每轴至少需要 3 个标定频点')
        mean=fsum(x)/n
        def scale(t):return (t-mean)/(x[-1]-x[0])
        z=list(map(scale,x))
        ss=fsum(v*v for v in z)
        c0=fsum(y)/n
        c1=fsum(u*v for u,v in zip(y,z))/ss
        a,b=ss/n,fsum(v**3 for v in z)/ss
        def quad(v):return v*v-a-b*v
        c2=0.
        if method==METHODS[2]:
            norm=fsum(quad(v)**2 for v in z)
            if norm<1e-24:raise ValueError('标定频率过于接近，无法可靠拟合')
            c2=fsum((u-c0-c1*v)*quad(v) for u,v in zip(y,z))/norm
        return [c0+c1*v+c2*quad(v) for v in map(scale,target)]
    slopes=_slopes(x,y) if method==METHODS[4] else None
    result=[]
    for t in target:
        i=min(len(x)-2,bisect_right(x,t)-1)
        h=x[i+1]-x[i]
        u=(t-x[i])/h
        if slopes is None:v=(1-u)*y[i]+u*y[i+1]
        else:
            v=((1+2*u)*(1-u)**2*y[i]+u*u*(3-2*u)*y[i+1]
               +h*u*(1-u)*((1-u)*slopes[i]-u*slopes[i+1]))
        result.append(v)
    return result

def _calculate(table,axes):
    if not table:raise ValueError('请先设置当前通道的光强修正系数')
    source=table['axes']
    method=table.get('method',METHODS[0])
    kind=table.get('input',INPUTS[0])
    if method not in METHODS or kind not in INPUTS:raise ValueError('未知光移标定方式')
    if len(source)!=len(axes) or len(axes) not in (1,2):raise ValueError('标定轴数不匹配')
    if method==METHODS[0] and source!=axes:raise ValueError('逐点修正表与当前频率或顺序不匹配，请更新表格或选择拟合')
    for axis in [*source,*axes]:
        if len(axis)<2 or len(set(axis))!=len(axis) or not all(isfinite(f) and f>0 for f in axis):
            raise ValueError('每轴至少需要两个不同的有效正频率，不能有重复频点')
    values=validate(table['values'],source)
    if kind==INPUTS[1]:
        base=min(map(min,values))
        values=[[v/base for v in row] for row in values]
    if method==METHODS[0]:return validate(values,axes)
    out=[_curve(source[0],row,axes[0],method) for row in values]
    if len(axes)==2:
        columns=[_curve(source[1],col,axes[1],method) for col in zip(*out)]
        out=list(zip(*columns))
    return validate(out,axes)

def resolve(table,axes):
    data=_calculate(table,axes)
    edit=table.get('manual')
    if edit and edit['axes']==axes:
        for i,j,v in edit['points']:
            if not (isinstance(i,int) and isinstance(j,int) and 0<=i<len(data) and 0<=j<len(data[i])):
                raise ValueError('手动系数位置越界')
            data[i][j]=float(v)
    return validate(data,axes)

def shift_magnitudes(shifts,axes):
    values=[[float(v) for v in row] for row in shifts]
    if all(v<0 for row in values for v in row):
        values=[[-v for v in row] for row in values]
    if any(v<=0 or not isfinite(v) for row in values for v in row):
        raise ValueError('请使用已扣参考的同号非零光移，或与阱深成正比的正数')
    return validate(values,axes)

def _normalized(matrix,axes):
    matrix=validate(matrix,axes)
    base=min(map(min,matrix))
    return validate([[v/base for v in row] for row in matrix],axes)

def iterate_shifts(previous,shifts,axes):
    # After equalization, I_i * previous_i is approximately constant.
    old=validate(previous,axes)
    values=shift_magnitudes(shifts,axes)
    return _normalized([[c*v for c,v in zip(weights,row)] for weights,row in zip(old,values)],axes)
