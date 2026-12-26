"""Small labelled linear scales for Windows Tk canvases."""
import math

def ticks(lo,hi,count,integer=False):
    if hi<=lo:return [lo]
    d=(hi-lo)/max(1,count)
    power=10**math.floor(math.log10(d))
    step=next(x*power for x in (1,2,2.5,5,10,20) if x*power>=d)
    if integer:step=max(1,math.ceil(step))
    return [j*step for j in range(math.ceil(lo/step-1e-9),math.floor(hi/step+1e-9)+1)]

def axes(c,box,xlim,ylim,title,integer=False,labels=None):
    l,t,r,b=box
    x0,x1=xlim;y0,y1=ylim
    X=lambda x:l+(x-x0)*(r-l)/(x1-x0)
    Y=lambda y:b-(y-y0)*(b-t)/(y1-y0)
    font=('Segoe UI',8)
    c.create_text(l-35,t-14,anchor='w',text=title,font=font,fill='#244359')
    for x in labels if labels is not None else ticks(x0,x1,max(2,int((r-l)/56)),integer):
        u=X(x)
        c.create_line(u,t,u,b+3,fill='#dae2e8')
        c.create_text(u,b+12,text=f'{x:g}',font=font)
    for y in ticks(y0,y1,max(2,int((b-t)/24))):
        v=Y(y)
        c.create_line(l-3,v,r,v,fill='#d3dee4' if y else '#91a3b1')
        c.create_text(l-5,v,text=f'{y:.5g}',anchor='e',font=font)
    c.create_line(l,t,l,b,r,b,fill='#445d70')
    return X,Y

