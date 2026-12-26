"""Camera feedback for simultaneous tones and for time-integrated line drawings."""
import math
from statistics import mean,median,pstdev
from grid_measure import estimate


def axis_fit(raw,alpha):
    # Find row and column gains in linear intensity. Their common scale cancels.
    adjusted,residual=estimate(raw)
    ratio=[[math.log(a/b) for a,b in zip(aa,bb)] for aa,bb in zip(adjusted,raw)]
    overall=mean(map(mean,ratio))
    return dict(x_scale=[math.exp(alpha*(mean(col)-overall)) for col in zip(*ratio)],
                y_scale=[math.exp(alpha*(mean(row)-overall)) for row in ratio],residual=residual)


def adaptive_fit(raw,alpha,previous,ridge=.01):
    # Secant in log amplitude. Common channel normalization cancels.
    result=axis_fit(raw,1.)
    before,delta=previous
    prior=axis_fit(before,1.)
    for key,move in zip(('x_scale','y_scale'),delta):
        scales=[]
        for now,old,d in zip(result[key],prior[key],move):
            error=math.log(now)
            change=math.log(old)-error
            # Ridge prior I ~ A**2 for weak excitation and noisy late rounds.
            slope=(d*change+2*ridge**2)/(d*d+ridge**2)
            gain=min(2.5,3/max(.8,slope))
            if slope<=0 or error*math.log(old)<0:gain=.65
            step=max(-.10,min(.10,alpha*gain*error))
            scales.append(math.exp(step))
        result[key]=scales
    return result


