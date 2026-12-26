"""Offline analysis only. Rows follow Y tones, columns follow X tones."""
import csv
import math
import statistics as st
import sys


def cv(values):
    return st.stdev(values) / st.mean(values)


def analyze(raw, alpha=0.3):
    """Use background-subtracted intensities, without light-shift factors."""
    if len(raw)<2 or len(raw[0])<2 or any(len(row)!=len(raw[0]) for row in raw):
        raise ValueError('需要完整的二维光强矩阵，至少 2×2')
    if not 0 < alpha <= 0.5:
        raise ValueError('步长应在 (0, 0.5] 内')
    values=[v for row in raw for v in row]
    if any(not math.isfinite(v) or v<=0 for v in values):
        raise ValueError('扣背景后各点光强必须为有限正数')
    logs=[[math.log(v) for v in row] for row in raw]
    mu=st.mean(map(st.mean,logs))
    x=[st.mean(col)-mu for col in zip(*logs)]
    y=[st.mean(row)-mu for row in logs]
    residual=[math.exp(v-mu-u-t) for row,t in zip(logs,y) for v,u in zip(row,x)]
    return dict(cv=cv(values),row_cv=cv(list(map(st.mean,raw))),
                col_cv=cv(list(map(st.mean,zip(*raw)))),residual_cv=cv(residual),
                peak_error=max(abs(v/st.mean(values)-1) for v in (min(values),max(values))),
                x_scale=[math.exp(-alpha*u) for u in x],
                y_scale=[math.exp(-alpha*t) for t in y])


def report(label,result):
    print(f"{label}  全阵列 {result['cv']:.3%}  行均值 {result['row_cv']:.3%}  "
          f"列均值 {result['col_cv']:.3%}  最大偏差 {result['peak_error']:.3%}  "
          f"模型残差 CV {result['residual_cv']:.3%}")


def simulate(coupling):
    import json
    from pathlib import Path
    from trap_feedback import wave,amplitudes
    cfg=json.loads((Path(__file__).parent/'configs'/'30x4.json').read_text(encoding='utf-8-sig'))
    axes=[a['points'] for a in cfg['channels'][:2]]
    base=[[float(p[1]) for p in axis] for axis in axes]
    frequencies=wave(cfg)[3]
    print(f'30×4 仿真，局部交叉项幅度 {coupling:.1%}')
    for step in range(9):
        # Synthetic response at the initial drive, scaled by relative RF amplitudes.
        rx,ry=[[(float(p[1])/a)**2 for p,a in zip(axis,ref)] for axis,ref in zip(axes,base)]
        raw=[[10000*ax*ay*math.exp(.22*math.sin(.4*i)+.14*math.cos(1.4*j)
              +coupling*math.sin(.7*i)*math.cos(math.pi*j))
              for i,ax in enumerate(rx)] for j,ay in enumerate(ry)]
        result=analyze(raw)
        if step in (0,1,4,8):report(f'{step} 次更新',result)
        if step==8:break
        for ch,key in enumerate(('x_scale','y_scale')):
            weights=[float(p[1])*s for p,s in zip(axes[ch],result[key])]
            new=amplitudes(cfg,ch,[w/sum(weights) for w in weights])
            for point,a in zip(axes[ch],new):point[1]=str(a)
        packet=wave(cfg)
        assert packet[3]==frequencies
    return result


if __name__=='__main__':
    if len(sys.argv)==2:
        with open(sys.argv[1],encoding='utf-8-sig',newline='') as f:
            raw=[list(map(float,row)) for row in csv.reader(f)]
        report('输入矩阵',analyze(raw))
    else:
        pure=simulate(0)
        assert pure['cv']<.001
        coupled=simulate(.06)
        assert coupled['cv']>.03 and abs(coupled['cv']-coupled['residual_cv'])<.001
