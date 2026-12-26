"""TrapControlApp / run_calibration_core.m. No GUI or hardware side effects on import."""
from copy import deepcopy
import math,statistics as st
from array import array
from array_wave import build
from camera_io import acquire,simulate,auto_expose
from diagnostics import log

from pathlib import Path
import json
DEFAULT=Path(__file__).with_name('configs')/'25x1.json'
def project_calibration(data=None):
    if data is None:data=json.loads(DEFAULT.read_text(encoding='utf-8-sig'))['calibration']
    profiles=data['profiles']
    if not isinstance(profiles,dict) or data['selected'] not in profiles:raise ValueError('校准表选择无效')
    for name,table in profiles.items():
        if not name or not isinstance(table,dict):raise ValueError('修正系数表无效')
        validate_config({**table,**data})
    return data

def read_config(path=DEFAULT):
    data=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    data=data.get('editor',data)
    if 'calibration' in data:
        cfg=project_calibration(data['calibration'])
        data={**cfg['profiles'][cfg['selected']],**{k:v for k,v in cfg.items() if k not in ('profiles','selected','camera')}}
    return validate_config(data)

def validate_config(data):
    freq=data['frequency_MHz'];coeff=data['calibration_fct']
    if not 2<=len(freq)==len(coeff)<=128 or len({round(f*1e6,4) for f in freq})!=len(freq):raise ValueError('每个频率需对应一个系数')
    if not all(math.isfinite(x) and x>0 for x in freq+coeff):raise ValueError('频率和系数应为正数')
    if not (1<=data['loop']<=200 and .05<=data['pause_awg']<=2 and isinstance(data['flip'],bool) and isinstance(data['corrected'],bool)):
        raise ValueError('请检查校准轮数、等待时间和方向')
    Feedback(data['alpha'],data['ratio_switch'],data['ki_fine'])
    return data

def factors(hz,config):
    if not config:return [1.]*len(hz)
    scale=min(config['calibration_fct'])
    table={round(f*1e6,4):v/scale for f,v in zip(config['frequency_MHz'],config['calibration_fct'])}
    try:return [table[round(f,4)] for f in hz]
    except KeyError as exc:raise ValueError(f'校准配置缺少 {exc.args[0]/1e6:.9f} MHz 的系数，请改选相机等强度或载入匹配配置') from exc

class Feedback:
    def __init__(self,alpha,switch,ki):
        if not (.01<=alpha<=1 and .001<=switch<=.1 and 0<=ki<=1):raise ValueError('检查步长、切换阈值和积分增益')
        self.alpha,self.switch,self.ki=alpha,switch,ki
        self.ema=None
    def step(self,amps,r):
        if min(r)<=0:raise ValueError('扣背景后信号无效')
        target=st.mean(r)
        cv=st.stdev(r)/target
        beta=.7 if cv<self.switch else .3
        if self.ema is None:
            self.ema=list(r);self.integral=[0.]*len(r)
        else:self.ema=[beta*a+(1-beta)*b for a,b in zip(self.ema,r)]
        if cv>self.switch:
            mode='粗调'
            out=[a*(target/b)**self.alpha for a,b in zip(amps,self.ema)]
        else:
            mode='PI 精调'
            err=[math.log(target)-math.log(b) for b in self.ema]
            self.integral=[max(-3,min(3,i+e)) for i,e in zip(self.integral,err)]
            s=cv/self.switch
            out=[a*math.exp(self.alpha*s*e+self.ki*(1-s)*i) for a,e,i in zip(amps,err,self.integral)]
        return cv,mode,[a/sum(out) for a in out]

def locate(frame,bg,hz,flip,search_radius=2,trace=None):
    if not 1<=search_radius<=20:raise ValueError("寻峰半径应为 1–20 px")
    w,h,z,_,n=frame
    if bg is None:
        pedestal=st.median(z[::max(1,len(z)//5000)])/n
        diff=[v/n-pedestal for v in z]
    else:
        if frame[:2]!=bg[:2]:raise ValueError('背景图尺寸不一致')
        b=bg[2];m=bg[4]
        diff=[v/n-t/m for v,t in zip(z,b)]
    if len(hz)<2 or len(set(hz))!=len(hz):raise ValueError('寻峰至少需要两个不重复的频点')
    cutoff=max(5,min(300,max(diff)*.12))
    peaks=[]
    for j,v in enumerate(diff):
        if v<cutoff:continue
        y,x=divmod(j,w)
        if 0<x<w-1 and 0<y<h-1 and all(v>=diff[j+k] for k in (-w-1,-w,-w+1,-1,1,w-1,w,w+1)):
            peaks.append((v,x,y))
    chosen=[]
    for _,x,y in sorted(peaks,reverse=True):
        if all(max(abs(x-u),abs(y-v))>search_radius for u,v in chosen):chosen.append((x,y))
        if len(chosen)==len(hz):break
    if trace is not None:trace['found']=chosen
    if len(chosen)!=len(hz) and len(chosen)*100>85*len(hz):
        from grid_measure import complete_grid
        grid=complete_grid(chosen,[hz],False,[flip],(w,h),trace)
        return [grid[i,0] for i in range(len(hz))]
    if len(chosen)!=len(hz):raise ValueError(f'只找到 {len(chosen)} 个峰，需要 {len(hz)} 个')
    axis=int(max(y for x,y in chosen)-min(y for x,y in chosen)>=max(x for x,y in chosen)-min(x for x,y in chosen))
    chosen.sort(key=lambda p:p[axis],reverse=flip)
    span=math.dist(chosen[0],chosen[-1])
    if not span:raise ValueError('未能确定阵列方向')
    order=sorted(range(len(hz)),key=hz.__getitem__)
    centers=[None]*len(hz)
    for j,i in enumerate(order):
        x,y=chosen[j]
        t=(hz[i]-min(hz))/(max(hz)-min(hz))
        expected=tuple(a+(b-a)*t for a,b in zip(chosen[0],chosen[-1]))
        if math.dist((x,y),expected)>max(5,span*.025):
            raise ValueError(f'频点表第 {i+1} 行峰位与阵列不符，请检查杂散光、漏点或手动选择两端')
        centers[i]=x,y
    if trace is not None:trace['grid']={(i,0):xy for i,xy in enumerate(centers)}
    return centers

def regions(frame,bg,centers,hz,bits,compensate):
    coeff=factors(hz,compensate)
    if frame[:2]!=bg[:2]:raise ValueError('图像尺寸已变化')
    w,h,z,peaks,n=frame
    rows=[]
    for i,(x,y) in enumerate(centers):
        js=[(y+dy)*w+x+dx for dy in (-1,0,1) for dx in (-1,0,1)]
        if max(peaks[j] for j in js)>=(1<<bits)-1:raise ValueError(f'第 {i+1} 点饱和，请降低曝光')
        b=sum(bg[2][j] for j in js)/bg[4]
        val=sum(z[j] for j in js)/n-b
        if val<=0 or max(z[j]/n-bg[2][j]/bg[4] for j in js)<300:raise ValueError(f'第 {i+1} 点丢失或过暗')
        factor=coeff[i]
        rows.append((x,y,b/9,val,val*factor))
    return rows

def wave(cfg):
    axes=[];points=[]
    for a in cfg['channels']:
        rows=[tuple(map(float,r)) for r in a['points']] if a['enabled'] else []
        axes.append((len(rows),1.,1.,float(a['gain']),int(a['span'])) if rows else None)
        points.append(rows)
    return build('editable',cfg['length'],axes,points,cfg.get('fs_Hz',512000000),cfg.get('dma_mask',0),[a.get('max_dac',32767) for a in cfg['channels']])[0]

def amplitudes(cfg,ch,weights,target):
    from phase_control import calculate,MANUAL
    axis=cfg['channels'][ch]
    points=[(float(row[0]),v,float(row[2])) for row,v in zip(axis['points'],weights)]
    peak=calculate(points,cfg['length'],float(axis['gain']),MANUAL,rate=cfg.get('fs_Hz',512000000))['peak_after']
    return [v*target/peak for v in weights]

def run(cfg,d,player,index,cancel,send):
    if cancel.is_set():raise RuntimeError('已取消')
    cfg=deepcopy(cfg)
    ch=int(d['channel'][-1]);axis=cfg['channels'][ch]
    sim=d['source']=='模拟'
    from auto25 import packet_for
    packet,info=packet_for(cfg)
    hz=packet[3][ch]
    target=info['axes'][ch]['peak_codes']
    del packet
    amps=[float(row[1]) for row in axis['points']]
    if len(hz)<2 or min(amps)<=0:raise ValueError('请选择启用的多音通道且各振幅大于零')
    factors(hz,d['fct'])
    fb=Feedback(d['alpha'],d['switch'],d['ki'])
    if not (1<=d['loops']<=200 and .05<=d['settle']<=2):raise ValueError('轮数 1–200，等待 0.05–2 s')
    def wait(seconds=0):
        if cancel.wait(0 if sim else seconds):raise RuntimeError('已取消')
    def play(editor):
        wait()
        if sim:return
        packet=wave(editor)
        player.stop();wait()
        player.play(index,packet,cancel)
        wait(d['settle'])
    base=amps.copy()
    def capture():
        wait()
        if sim:
            w,h,z=simulate(hz,amps,base)
            z=array('H',(z[y*w+x] for x in range(w) for y in range(h)))
            return h,w,z,z,1
        result=acquire(dict(d,frames=3,interval=0,cancel=cancel))
        wait()
        return result
    best=None
    if sim:
        w,h,*_=capture()
        dark=array('H',[100])*(w*h)
        bg=w,h,dark,dark,1
    else:
        if d.get('auto_exposure'):
            d=dict(d,ms=auto_expose(dict(d,cancel=cancel),lambda msg:send('status',msg),acquire))
            send('exposure',d['ms'])
            wait()
        player.stop()
        player.prepare(index,wave(cfg),cancel)
        send('status','已停止全部输出，采集背景…')
        wait(.5)
        bg=capture()
        log.info('TRAP background max=%d',max(bg[3]))
        if max(bg[3])>=500:send('status','背景最大值 ≥500，已记录警告，继续扣除背景')
    send('status','锁定峰位置…')
    play(cfg)
    wait(1)
    centers=locate(capture(),bg,hz,d['flip'])
    log.info('AUTOPEAK locked %s',centers)
    send('status',f'已锁定 {len(centers)} 个光斑，曝光 {d["ms"]:g} ms')
    for i in range(1,d['loops']+1):
        wait()
        frame=capture()
        vals=regions(frame,bg,centers,hz,14 if sim else d['bits'],d['fct'])
        raw=[v[3] for v in vals]
        cv,mode,weights=fb.step(amps,[v[4] for v in vals])
        new=amplitudes(cfg,ch,weights,target)
        if best is None or cv<best[0]:best=cv,i,deepcopy(cfg)
        result=dict(raw_cv=st.stdev(raw)/st.mean(raw),iteration=i,mode=mode,cv=cv,values=vals,new_DAC=new,original=deepcopy(cfg),actual_Hz=hz,
                    best_cv=best[0],best_iter=best[1],settings=d,frames_used=frame[-1])
        log.info('TRAP iteration %s',result)
        send('round',(result,frame))
        if i<d['loops']:
            amps=new
            for row,a in zip(axis['points'],amps):row[1]=repr(a)
            play(cfg)
    wait()
    if best[1]!=d['loops']:play(best[2])
    return best

