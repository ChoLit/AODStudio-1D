"""Camera feedback for time-integrated raster images."""
from array import array
import base64, math, threading, queue
from statistics import median, mean, pstdev
import tkinter as tk
from tkinter import messagebox
from burst import camera
from pattern_page import N,FS,synthesize
from diagnostics import log

def encode(c):
    return base64.b64encode(c.tobytes()).decode('ascii') if c is not None else ''

def decode(text):
    if not text:return None
    if not isinstance(text,str) or len(text)>181000:raise ValueError('图案反馈系数长度错误')
    c=array('f')
    c.frombytes(base64.b64decode(text,validate=True))
    if len(c)!=N*N or not all(.59<=v<=1.66 for v in c):raise ValueError('图案反馈系数无效')
    return c

def sample(frame,mapping,scale=1.):
    w,h,z,top,n=frame
    if top*scale>=15500:raise ValueError('徽章曝光过高')
    bg=median(z[::389])/n
    disk=[a*w+b for a in range(-2,3) for b in range(-2,3) if a*a+b*b<=4]
    signals={}
    core=[]
    for i,j,x,y,v in mapping:
        if not (2<=x<w-2 and 2<=y<h-2):raise ValueError('徽章采样区越界')
        intensity=sum(z[y*w+x+d] for d in disk)/(len(disk)*n)-bg
        signals[i,j]=intensity
        if v>=.75:core.append(intensity)
    level=median(core)
    if level*scale<35 or sum(x<.1*level for x in core)>.05*len(core):
        raise ValueError('笔画有效信号不足，请检查相机配准及曝光')
    return dict(rms=pstdev(core)/mean(core),avg=mean(core),median=level,
                count=len(core),bg=bg),signals


def improve(mapping,signals,stats,gains):
    # Smooth log errors along the illuminated mask. Preserve the target's anti-aliased edges.
    err={}
    for i,j,x,y,v in mapping:
        if v>=.55:
            ratio=max(.35,min(2.8,signals[i,j]/stats['median']))
            err[i,j]=-math.log(ratio)
    new={}
    kernel=[(u,v,math.exp(-(u*u+v*v)/3)) for u in range(-2,3) for v in range(-2,3)]
    for i,j,x,y,v in mapping:
        sw=total=0.
        for u,t,w in kernel:
            value=err.get((i+u,j+t))
            if value is not None:
                sw+=w
                total+=w*value
        step=max(-.20,min(.20,.27*total/sw)) if sw else 0.
        if stats['rms']<.10 and v>=.75:
            # Less spatial averaging once broad intensity variations are gone.
            step=max(-.12,min(.12,.40*err[i,j]+.20*step))
        new[i,j]=min(1.65,max(.60,gains.get((i,j),1.)*math.exp(step)))
    return new


def reference(job):
    from copy import deepcopy
    # Keep no frame buffers or driver handles. Points are relative to the measured ROI.
    points=[[(x+job.area[0],y+job.area[1]) for x,y,_ in row] for row in job.best_points]
    if job.ids[0]==1:points=list(zip(*points))
    return dict(cfg=deepcopy(job.result),points=points,area=job.area,size=job.original[:2],
                limits=[job.limits[job.ids.index(k)] for k in (0,1)],
                camera=job.opt.get('camera_id'),device=job.opt['device'],serial=job.device_serial,
                axes=[job.axes[job.ids.index(k)] for k in (0,1)])

def geometry(ref,options,settings):
    from bisect import bisect_right
    from auto25 import amps
    cfg=ref['cfg']
    if cfg.get('fs_Hz',FS)!=FS or any(c['enabled'] for c in cfg['channels'][2:]):
        raise ValueError('请用 512 MS/s、仅 CH0 和 CH1 输出的二维阵列完成均匀化')
    if settings['camera_id']!=ref['camera']:raise ValueError('相机与二维均匀化时不同，请重新测量')
    area=settings['roi'] if settings['roi_mode']=='手动' else ref['area']
    axes=ref['axes']
    span=min(34e6,*(max(h)-min(h) for h in axes))
    if span<12e6:raise ValueError('FieldLab 图案需要两个方向各至少 12 MHz 的实测跨度')
    opt=dict(options,span=str(span/1e6),legacy_rms=False)
    weights=[]
    indices=[]
    for ch,h in enumerate(axes):
        center=(max(h)+min(h))/2
        opt[f'center{ch}']=str(center/1e6)
        opt[f'range{ch}']=str(cfg['channels'][ch]['span'])
        a=amps(cfg,ch)
        order=sorted(range(len(h)),key=h.__getitem__)
        knots=sorted(h)
        sign=-1 if opt['flipx' if ch else 'flipy'] else 1
        width=span*(22.785/22.98 if ch else 1.)
        indices.append([])
        weights.append([])
        for i in range(N):
            hz=center+sign*(i/(N-1)-.5)*width
            k=min(len(h)-2,max(0,bisect_right(knots,hz)-1))
            t=(hz-knots[k])/(knots[k+1]-knots[k])
            pair=((order[k],1-t),(order[k+1],t))
            indices[ch].append(pair)
            weights[ch].append(sum(a[j]*v for j,v in pair))
    return opt,area,indices,weights

def coordinates(points,indices,values,area):
    # FieldLab bilinear interpolation, in frequency coordinates for irregular tables.
    result=[]
    for k,level in enumerate(values):
        if not level:continue
        i,j=divmod(k,N)
        x,y=[round(sum(points[q][p][d]*a*b for p,a in indices[0][i]
                       for q,b in indices[1][j]))-area[d] for d in range(2)]
        if not (2<=x<area[2]-2 and 2<=y<area[3]-2):raise ValueError('图案采样区越界，请检查 ROI')
        result.append((i,j,x,y,level/255))
    if not any(v>=.75 for *_,v in result):
        raise ValueError('图案缺少亮度达到 75% 的笔画，请先选择二值化或调整原图')
    return result



def run(player,index,cancel,settings,buf,packet,values,ref,rounds,cycles,send):
    from auto25 import packet_for
    from camera_controls import crop
    opt,area,indices,weights=geometry(ref,packet[0].pattern['options'],settings)
    mapping=coordinates(ref['points'],indices,values,area)
    layout=sum(1<<ch for ch in packet[0].order)
    scale=16383/((1<<settings['bits'])-1)
    def check():
        if cancel.is_set():raise RuntimeError('已停止图案反馈')
    def play(p):
        check()
        if player.running:player.stop()
        check()
        player.play(index,p,cancel)
        if cancel.wait(.15):check()
    def capture():
        check()
        player.check_replay(current,'图案拍摄前')
        frame=take(ms,3)
        check()
        player.check_replay(current,'图案拍摄后')
        if frame[:2]!=ref['size']:raise ValueError('相机尺寸变化，请重新均匀化')
        w,h,z,top,n=frame
        high=getattr(take,'pixel_max',None)
        w,h,z,high,n=crop((w,h,z,top if high is None else high,n),area)
        return w,h,z,high if isinstance(high,(float,int)) else max(high),n
    gains={}
    attenuation=1.
    def generate():
        profile=dict(weights=weights,limits=[v*attenuation for pair in ref['limits'] for v in pair])
        correction=array('f',[1.])*(N*N)
        for (i,j),v in gains.items():correction[i*N+j]=v
        out=synthesize(buf,opt,FS,layout,correction,profile)[0]
        return out,correction,profile
    best=None
    current=None
    ms=round(4.416*cycles,3)
    check()
    static=packet_for(ref['cfg'])[0]
    check()
    try:
        if not player.running:player.probe(index)
        if player.serial!=ref['serial']:raise ValueError('板卡与二维均匀化时不同')
        with camera(dict(settings,cancel=cancel,ms=ms,roi_mode='手动',roi=area)) as take:
            for trial in range(6):
                check()
                if current is None:
                    current,c,profile=generate()
                    play(current)
                ms=round(4.416*cycles,3)
                send('msg',f'图案试曝光 {ms:g} ms')
                frame=capture()
                log.info('FIELDLAB trial=%d ms=%s attenuation=%g peak=%d',trial,ms,attenuation,frame[3])
                if frame[3]*scale>=15500:
                    attenuation*=.72
                    current=None
                elif frame[3]*scale<1000 and cycles<8:cycles=min(8,cycles*2)
                else:break
            if current is None:raise ValueError('图案持续饱和，请降低量程')
            for i in range(rounds+1):
                check()
                if i:
                    current,c,profile=generate()
                    play(current)
                    frame=capture()
                try:metrics,signals=sample(frame,mapping,scale)
                except ValueError as exc:
                    if best is None:raise
                    log.warning('FIELDLAB rejected round=%d reason=%s',i,exc)
                    send('msg',str(exc))
                    break
                rms=metrics['rms']
                if not i:baseline=metrics['avg']
                log.info('FIELDLAB round=%d metric=%s CRC=%08X',i,metrics,current[0].wave_crc)
                if metrics['avg']<.8*baseline:break
                if best is None or rms<best[0]:
                    best=(rms,i,c,current,profile)
                    send('best',(i,rms,frame,ms))
                send('msg',f'第 {i} 轮 {rms:.2%}，最佳 {best[0]:.2%}')
                if i-best[1]>=2 or rms<.06:break
                gains=improve(mapping,signals,metrics,gains)
        check()
        play(static)
        player.check_replay(static,'FieldLab 返回最佳二维阵列')
        return best
    except Exception:
        log.exception('FIELDLAB abort before cleanup running=%s',player.running)
        player.stop_after_failure('pattern')
        raise


def show(page):
    from comparison import Photos
    if not getattr(page,'frames',None):
        page.feedback.config(text='尚无本次实拍结果')
        return
    if not hasattr(page,'window') or not page.window.winfo_exists():
        page.window=tk.Toplevel(page)
        page.window.title('图案反馈 · 实拍对比（同一色标）')
        page.window.geometry('960x530')
        page.photos=Photos(page.window)
        page.photos.pack(fill='both',expand=True)
    page.photos.reset(True)
    for key,(i,rms,frame,ms) in page.frames.items():
        page.photos.frames[key]=(frame,ms)
        page.photos.labels[key]=f'第 {i} 轮  RMS {rms:.2%}'
    page.photos.draw()
    page.window.lift()

def start(page):
    a=page.app
    if a.busy:return
    packet=page.packet
    try:
        if packet is None:raise ValueError('请先导入图片并等待波形生成')
        ref=a.uniform.pattern_reference
        if ref is None:raise ValueError('请先完成一次 CH0、CH1 二维实机均匀化。直接播放图片无需标定。')
        if a.player.running and getattr(a.arr,'playing_editor',None)!=ref['cfg']:
            raise ValueError('请先停止其他波形，再启动图案反馈')
        previous=a.player.active_packet
        rounds=int(page.rounds.get())
        cycles=int(a.inspect_tab.pattern_cycles.get())
        if not 1<=rounds<=20 or not 1<=cycles<=32:raise ValueError('反馈 1–20 轮，请在光强检查设置图案曝光 1–32 个周期')
        settings=a.inspect_tab.cameras.settings(True)
        index=a.board_index()
        if index!=ref['device']:raise ValueError('请使用完成二维均匀化的板卡')
        opts,roi,indices,_=geometry(ref,packet[0].pattern['options'],settings)
        coordinates(ref['points'],indices,page.values,roi)
        if not messagebox.askokcancel('FieldLab 图案反馈 · 确认实机输出',
                f"spcm{index}    {settings['camera_label']}    {settings['bits']} bit    ROI {roi}\n"
                f"复用二维实测坐标和幅度。CH0 ±{opts['range0']} mV，CH1 ±{opts['range1']} mV，CH2/3 关闭。\n"
                f"中心 {opts['center0']} / {opts['center1']} MHz，纵向跨度 {opts['span']} MHz。\n"
                f"直接拍图案，最多 {rounds} 轮，每次 3 帧，起始曝光 {4.416*cycles:g} ms。\n"
                "切换时会停光，请核对功率。完成后恢复最佳二维静态阵列，Esc 停播。",parent=page,default='cancel'):return
        if packet is not page.packet or index!=a.board_index() or settings!=a.inspect_tab.cameras.settings(True):return
        if a.busy or a.closing or a.player.active_packet is not previous or a.inspect_tab.busy or a.inspect_tab.floating:
            raise ValueError('请先结束其他任务和光强预览，将浮窗放回标签页')
    except Exception as exc:
        messagebox.showerror('无法启动反馈',str(exc),parent=page)
        return
    q=queue.Queue()
    page.frames={}
    if hasattr(page,'window') and page.window.winfo_exists():page.window.destroy()
    args=(a.player,index,a.cancel,settings,page.buf,packet,page.values,ref,rounds,cycles)
    a.busy=page.iterating=True
    a.cancel.clear()
    a.arr.playing_editor=None
    a.arr.epoch=getattr(a.arr,'epoch',0)+1
    for tab in (a.arr,a.quick,a.inspect_tab,a.uniform,a.checks):a.book.tab(tab,state='disabled')
    for ctrl in (a.play,a.prepare,a.probe,a.release,a.devicebox):ctrl.config(state='disabled')
    locked=[]
    for row in page.winfo_children():
        for ctrl in row.winfo_children():
            if ctrl.winfo_class() in ('TButton','TEntry','TCombobox','TCheckbutton'):
                locked.append(ctrl)
                ctrl.state(['disabled'])
    a.board.config(text='图案实拍反馈中，Esc 停止全部')
    def worker():
        try:
            result=run(*args,lambda k,v:q.put((k,v)))
            q.put(('done',result))
        except Exception as exc:
            log.exception('PATTERN feedback stopped')
            q.put(('error',str(exc)))
    def poll():
        if q.empty():return page.after(50,poll)
        kind,val=q.get()
        if kind in ('msg','best'):
            page.after(20,poll)
            if kind=='msg':
                page.feedback.config(text=val)
                a.tell(val)
            else:
                if not val[0]:page.frames['initial']=val
                page.frames['best']=val
                show(page)
            return
        a.busy=page.iterating=False
        for ctrl in locked:ctrl.state(['!disabled'])
        for tab in (a.arr,a.quick,a.inspect_tab,a.uniform,a.checks):a.book.tab(tab,state='normal')
        if a.cancel.is_set() or a.closing:
            page.feedback.config(text='已中止')
            a.stop()
            return
        if kind=='done':
            rms,i,page.correction,page.packet,page.raster=val
            page.loading=True
            try:
                for k,v in page.packet[0].pattern['options'].items():page.vars[k].set(v)
            finally:page.loading=False
            a.arr.playing_editor=ref['cfg']
            page.revision+=1
            a.current_source='二维均匀化最佳静态阵列'
            msg=f'最佳第 {i} 轮 RMS {rms:.2%}，已恢复静态阵列'
            page.note.config(text=f"{msg}   {page.info()}   CRC32 {page.packet[0].wave_crc:08X}")
            page.draw_scope()
        else:
            msg='反馈停止，请检查日志'
            for ctrl in (a.probe,a.release):ctrl.config(state='normal')
        page.feedback.config(text=msg)
        a.board_status()
        a.tab_switch()
        a.tell(msg if kind=='done' else val,kind=='error')
        if kind=='error':messagebox.showerror('图案反馈停止',val,parent=page)
    threading.Thread(target=worker,daemon=False).start()
    poll()
