from contextlib import nullcontext
import csv,math,time,sys
from statistics import mean
from array import array
from auto25 import Session,Abort,channels,packet_for,synth,prepare_wave,update,save_json,relative_rms
from field import measure,fake,BACKGROUND_MODES
from burst import camera,fast
from lattice import fit,GridError
from diagnostics import log


def save_pgm(path,frame):
    w,h,z,_,n=frame
    data=array('H',[0])*len(z)
    fast.mean16(z.buffer_info()[0],data.buffer_info()[0],len(z),n)
    if sys.byteorder=='little':data.byteswap()
    path.write_bytes(f'P5\n{w} {h}\n65535\n'.encode()+data.tobytes())


class Survey(Session):
    @property
    def saving(self):
        return self.opt.get('save_results',True)

    def loop(self):
        if self.saving:
            self.path.mkdir(parents=True,exist_ok=True)
            self.send('path',self.path)
        self.sizes=[]
        self.device_serial=None
        o=self.opt
        self.background=o.get('background',BACKGROUND_MODES[0])
        if self.background not in BACKGROUND_MODES:raise ValueError('无效的背景模式')
        self.dark=None
        if o.get('metric','圆内积分')=='圆内积分':o['metric']='方形积分'
        if self.saving:save_json(self.path/'settings.json',dict(o,live=self.live))
        self.ms=o['ms']
        if not self.fixed:raise ValueError('请先设置静态阵列')
        if self.live:
            self.say('连接所选相机和板卡…')
            self.check()
            self.device_serial=self.player.serial if self.player.running else self.player.probe(o['device'])
            log.info('BOARD serial=%s',self.device_serial)
        self.bits=o.get('bits',14) if self.live else 14
        self.area=None
        ctx=camera(dict(o,cancel=self.cancel,bits=self.bits)) if self.live else nullcontext(None)
        with ctx as burst:
            self.burst=burst
            try:
                return self.exact()
            finally:
                if self.saving:save_json(self.path/'field.json',self.sizes)

    def capture(self,cfg,baseline,frames):
        self.check()
        t=time.perf_counter()
        if self.live:self.player.check_replay(self.playing_packet,'阵列拍摄前')
        try:
            result=self.burst(self.ms,frames) if self.live else fake(cfg,baseline,self.ms,frames,self.ids)
        except RuntimeError as exc:
            if str(exc)=='已取消' and self.cancel.is_set():raise Abort() from exc
            raise
        self.check()
        if self.live:
            log.info('ARRAY camera raw peak=%s ms=%g frames=%d',result[3],self.ms,frames)
            self.player.check_replay(self.playing_packet,'阵列拍摄后')
        if self.dark is not None and (self.dark[:2]!=result[:2] or len(result[2])!=len(self.dark[2]) or result[4]!=self.dark[4]):
            raise ValueError('亮帧与背景的图像尺寸或帧数不一致')
        from camera_controls import crop,area_for
        if self.area is None and (frames>1 or self.opt.get('roi_mode')=='手动'):
            self._peak_frame=result
            self.area=area_for(result,self.opt,math.prod(self.selected),getattr(self,'_trace',None))
            if hasattr(self,'_trace'):self._trace.clear()
            self.say(f'ROI (X,Y,宽,高) = {self.area}')
        if self.area is not None:
            self.original=result
            peak_map=getattr(self.burst,'pixel_max',None)
            if isinstance(peak_map,array):
                w,h,z,_,n=result
                w,h,z,high,n=crop((w,h,z,peak_map,n),self.area)
                result=w,h,z,max(high),n
            else:
                result=crop(result,self.area)
                # Without a per-pixel maximum map the mean cannot rule out a
                # saturated exposure. Preserve the sensor's original peak.
                if self.dark is not None and self.original[3]>=(1<<self.bits)-1:
                    raise ValueError('原始图像饱和，请降低曝光')
        log.info('capture frames=%d ms=%g peak=%d elapsed=%.3fs',frames,self.ms,result[3],time.perf_counter()-t)
        self.check()
        return result

    def expose(self,cfg):
        if not self.opt['auto']:return
        for _ in range(7):
            value=self.capture(cfg,cfg,1)[3]
            self.say(f'试曝光 {self.ms:g} ms，峰值 {value} / {(1<<self.bits)-1}')
            value=value*16383/((1<<self.bits)-1)
            if 2500<=value<=9500:return
            if self.ms>=10 and 500<=value<2500:return
            factor=.35 if value>=16383 else max(.25,min(5,5200/max(value-200,1)))
            self.ms=round(max(.005,min(10,self.ms*factor)),3)
        raise ValueError('自动曝光未找到有效亮度，请检查光路或手动设置')

    def prepare_dark(self,packet):
        if self.background==BACKGROUND_MODES[0]:return
        self.check()
        if self.live:
            from spectrum import STATUS,READY,ENABLE
            self.say(f'曝光已锁定 {self.ms:g} ms，关断输出并采集 3 帧背景…')
            self.player.check_replay(packet,'实拍背景前')
            self.player.stop()
            io=self.player.io
            if not io.get(STATUS)&READY or any(io.get(ENABLE+100*i) for i in range(4)):
                raise RuntimeError('关断回读异常，已中止背景采集，请核查板卡')
            if self.cancel.wait(.12):raise Abort()
            self.check()
            try:dark=self.burst(self.ms,3)
            except RuntimeError as e:
                if str(e)=='已取消' and self.cancel.is_set():raise Abort() from e
                raise
            self.check()
            if dark[3]>=(1<<self.bits)-1:raise ValueError('背景饱和，请降低曝光')
            if dark[4]!=3 or len(dark[2])!=dark[0]*dark[1]:raise ValueError('背景帧数据异常')
            self.play(packet)
        else:
            # field.fake uses a uniform 200 ADU pedestal per frame.
            dark=(1392,1040,array('I',[600])*(1392*1040),200,3)
        self.dark=dark
        self.dark_ms=self.ms
        log.info('ARRAY DARK mode=%s live=%s frames=3 exposure_ms=%g peak=%s',self.background,self.live,self.ms,dark[3])
        if self.saving:save_pgm(self.path/'background.pgm',dark)
        self.say(f'{self.background} · 锁定 {self.ms:g} ms，本次迭代共用 3 帧背景均值')

    def readgrid(self,cfg,base,size,name,ref=None):
        if not self.live:return self._readgrid(cfg,base,size,name,ref)
        initial_area=self.area
        try:
            result=self._readgrid(cfg,base,size,name,ref)
            if min(map(min,result[2]))>0:return result
            reason='光斑缺失'
        except ValueError as exc:
            if not isinstance(exc,GridError) and not any(t in str(exc) for t in ('个峰','光斑','峰位置','网格四角')):raise
            reason=str(exc)
        self.check()
        self.player.check_replay(self.playing_packet,'阵列漏点复核')
        log.warning('ARRAY retry name=%s reason=%s no waveform change',name,reason)
        self.say(f'{name} {reason}，板卡回读正常，保持当前波形重拍一次')
        if self.cancel.wait(max(.15,self.opt.get('settle',.15))):raise Abort()
        self.check()
        if not hasattr(self,"full_reference"):self.area=initial_area
        return self._readgrid(cfg,base,size,name,ref)

    def _readgrid(self,cfg,base,size,name,ref):
        self._trace={}
        self._peak_frame=None
        try:
            if ref is not None:ref=getattr(self,"full_reference",ref)
            shot=self.capture(cfg,base,3)
            auto=self.opt.get('roi_mode')=='自动' and shot[:2]!=self.original[:2]
            try:
                frame,points,raw=self._measure_frame(cfg,base,size,name,ref,shot)
                retry=auto and (self._trace.get('estimated') or min(map(min,raw))<=0)
            except ValueError:
                if not auto:raise
                retry=True
            if retry:
                self.say('自动 ROI 寻峰不完整，使用同一帧全图重新定位')
                self._trace={}
                self.area=(0,0,*self.original[:2])
                frame,points,raw=self._measure_frame(cfg,base,size,name,None,self.original)
                self.full_reference=points
        except ValueError:
            if self._peak_frame is not None:self.emit_peaks(name,True)
            raise
        estimated=self._trace.get('estimated',{})
        self._trace={'grid':{},'missing':{},'estimated':{}}
        for j,row in enumerate(points):
            for i,(x,y,value) in enumerate(row):
                key='missing' if value<=0 else 'estimated' if (i,j) in estimated else 'grid'
                self._trace[key][i,j]=(x,y)
        self.emit_peaks(name,bool(self._trace['missing']))
        return frame,points,raw

    def emit_peaks(self,name,failed):
        self.send('peaks',(name,self._peak_frame,self.ms,self._trace,self.ids,self.axes,self.radius,failed))

    def _measure_frame(self,cfg,base,size,name,ref,frame):
        light=dark=None
        if self.dark is not None:
            from camera_controls import crop
            if self.ms!=self.dark_ms or self.original[:2]!=self.dark[:2] or frame[4]!=self.dark[4]:
                raise ValueError('亮帧与背景的曝光、图像尺寸或帧数不一致')
            if frame[3]>=(1<<self.bits)-1:raise ValueError('原始图像饱和，请降低曝光')
            light=frame[2]
            dark=crop(self.dark,self.area)[2]
            if len(light)!=len(dark):raise ValueError('背景与测量区域不匹配')
            if self.saving:save_pgm(self.path/(name+'_light.pgm'),frame)
            pixels=array('I',(a-b if a>b else 0 for a,b in zip(light,dark)))
            frame=frame[0],frame[1],pixels,frame[3],frame[4]
        self._peak_frame=frame
        if self.saving:save_pgm(self.path/(name+'.pgm'),frame)
        if self.saving and self.original[:2]!=frame[:2]:save_pgm(self.path/(name+'_full.pgm'),self.original)
        if frame[:2]!=(1392,1040):self.regular=False
        if frame[3]>=(1<<self.bits)-1:raise ValueError('图像饱和，请降低曝光')
        self.send('photo',(name,frame,self.ms))
        self.check()
        t=time.perf_counter()
        report={}
        if ref is None:
            if self.line:
                from trap_feedback import locate
                centers=locate(frame,None,self.axes[0],self.live and self.opt.get('flip',False),self.opt.get('search_radius',4),self._trace)
                ref=[[(x,y,1) for x,y in centers]]
                self.geometry=dict(method='line',channel=self.ids[0],actual_hz=self.axes)
            elif self.regular:
                try:self.geometry=fit(frame,*size,self.step,pitches=self.pitches,trace=self._trace)
                except GridError:
                    if len(self._trace.get('found',()))*100<=85*math.prod(size):raise
                    self.regular=False
            if not self.line and not self.regular:
                # Register against quantized tone coordinates, retaining editor order.
                from grid_measure import measure_grid
                w,h,z,top,n=frame
                grid=measure_grid((w,h,z,[top],n),*self.axes,self.bits,self.radius,integrated=self.opt.get("metric")!="峰值",trace=self._trace,search_radius=self.opt.get('search_radius',4),swap=self.opt.get("vertical",True) if self.live else True,flipx=self.live and self.opt.get("flip",False),flipy=self.live and self.opt.get("flipy",False))
                ref=[[(x,y,val) for x,y,bg,val in row] for row in grid['points']]
                self.geometry=dict(method='frequency table',actual_hz=self.axes)
            if self.saving:save_json(self.path/(name+'_geometry.json'),self.geometry)
            log.info('GRID FIT %s %s',name,self.geometry)
        points=measure(frame,*size,self.radius,ref,self.step,self.geometry if self.regular else None,report,self.bits,self.opt.get("metric")!="峰值",search_radius=self.opt.get("search_radius",4),axes=self.axes,trace=self._trace,
                       light=light,dark=dark,local=self.background!=BACKGROUND_MODES[1])
        log.info('GRID REJECTIONS %s %s',name,report)
        raw=[[p[2] for p in row] for row in points]
        if self.saving:
            with (self.path/(name+'_intensity.csv')).open('w',newline='') as f:csv.writer(f).writerows(raw)
        if self.saving:save_json(self.path/(name+'_points.json'),dict(ms=self.ms,metric=self.opt.get("metric","方形积分"),points=points,geometry=self.geometry,rejections=report))
        log.info('%s analysis=%.3fs valid=%d/%d',name,time.perf_counter()-t,sum(v>0 for row in raw for v in row),math.prod(size))
        self.check()
        return frame,points,raw

    def optimize(self,current):
        o=self.opt
        record,base,packet,stats,frame,ref,raw=current
        size=record['chosen']
        cfg=base
        self.best=None
        self.rows=[]
        self.first_frame=frame
        self.send('reset_table',None)
        self.send('photo',('initial',frame,self.ms))
        if self.saving:save_pgm(self.path/'initial.pgm',frame)
        if self.saving:save_json(self.path/'initial.json',cfg)
        history=self.path/'history.csv'
        if self.saving:
            with history.open('w',encoding='utf-8-sig',newline='') as f:
                csv.writer(f).writerow(['轮次','RMS_%','最大偏差_%','目标均值','最暗_%','最亮_%','曝光_ms',*[f'CH{k}{key}' for k in self.ids for key in ('峰值','_RMS','_PAPR_dB')],'原始RMS_%'])
        reason=None
        previous=feedback=None
        if self.line:
            from trap_feedback import Feedback
            feedback=Feedback(o["alpha"],o.get("switch",2)/100,o.get("ki",.25))
        for i in range(o['rounds']+1):
            self.check()
            if i:
                self.say(f'{size[0]} × {size[1]} 第 {i} 轮更新，曝光 {self.ms:g} ms')
                self.play(packet)
                frame,points,raw=self.readgrid(cfg,base,size,f'{i:02d}',ref)
            if min(map(min,raw))<=0:raise ValueError("迭代中光斑丢失或漂移，请检查本轮图像")
            raw_score=relative_rms(raw)
            coeff=o.get('coeff')
            if coeff:
                raw=[[v*c for v,c in zip(row,weights)] for row,weights in zip(raw,coeff)]
            values=[v for row in raw for v in row]
            if any(not math.isfinite(v) or v<=0 for v in values):raise ValueError('目标量无效，请检查系数')
            avg=mean(values)
            score=relative_rms(raw)
            low,high=min(values)/avg,max(values)/avg
            row=[i,score*100,max(1-low,high-1)*100,avg,100*low,100*high,self.ms,*[v for p,r in stats for v in (p,r,20*math.log10(p/r))],raw_score*100]
            if self.saving:save_json(self.path/f'{i:02d}.json',cfg)
            if i==0:points=ref
            if self.saving:
                with (self.path/f'{i:02d}_sites.csv').open('w',encoding='utf8',newline='') as f:
                    out=csv.writer(f)
                    out.writerow([*[f'CH{ch}_MHz' for ch in self.ids],'x_px','y_px','ADU','coefficient','objective','relative_to_mean',*[f'CH{ch}_DAC' for ch in self.ids]])
                    for j,col in enumerate(points):
                        for k,(x,y,val) in enumerate(col):
                            sites=list(zip(self.ids,(k,j)))
                            out.writerow([*[packet[3][ch][t]/1e6 for ch,t in sites],x+self.area[0],y+self.area[1],val,coeff[j][k] if coeff else 1.,raw[j][k],raw[j][k]/avg,*[cfg['channels'][ch]['points'][t][1] for ch,t in sites]])
                with history.open('a',encoding='utf8',newline='') as f:csv.writer(f).writerow(row)
            if self.best is None or score<self.best[0]:
                self.best=score,i,cfg
                self.best_points=points
                self.best_frame=frame
                self.send('photo',('best',frame,self.ms))
            self.rows.append((row,raw,self.best[:2]))
            self.send('round',self.rows[-1])
            log.info('FIELD round=%s best=%s',row,self.best[:2])
            self.check()
            if score<=o['target']:reason='达到目标';break
            if i-self.best[1]>=o.get("patience",3):reason='连续未改善达到上限';break
            if i>=o['rounds']:reason='达到更新上限';break
            alpha=o['alpha']
            if o.get('low_papr'):self.say(f'第 {i+1} 轮：正在搜索低 PAPR 相位…')
            for retry in range(5):
                try:
                    fine=score<o.get("fine",12)/100
                    from auto25 import amps
                    adaptive=score<o.get("adaptive",10)/100 and previous is not None and self.best[1]==i
                    old=cfg
                    from copy import deepcopy
                    candidate=deepcopy(feedback)
                    cfg,packet,stats=update(cfg,raw,alpha,self.limits,fine,previous if adaptive else None,candidate,o,self.cancelled)
                    if self.line:
                        feedback=candidate
                        log.info('ARRAY update=TrapControl alpha=%g',alpha)
                        break
                    delta=[]
                    for ch in self.ids:
                        d=[math.log(b/a) for a,b in zip(amps(old,ch),amps(cfg,ch))]
                        center=mean(d)
                        delta.append([x-center for x in d])
                    previous=raw,delta
                    method='adaptive secant' if adaptive else 'linear least squares' if fine else 'log gains'
                    log.info('ARRAY update=%s alpha=%g',method,alpha)
                    break
                except ValueError as exc:
                    if '单频振幅变化超过' not in str(exc):raise
                    if retry==4:
                        if not (o.get('full_peak') or o.get('low_papr')):raise
                        reason='未找到满足单频变化限制的更新，保留最佳轮'
                        break
                    alpha/=2
                    log.info('减小步长 %g',alpha)
            if reason:break
        self.check()
        if self.saving:save_json(self.path/('best.json' if self.live else 'simulation_best.json'),self.best[2])
        if self.saving:save_pgm(self.path/'best.pgm',self.best_frame)
        if self.best[1]!=i:self.play(synth(self.best[2],self.ids)[0])
        self.check()
        if self.live:self.player.check_replay(self.playing_packet,'均匀化结束')
        self.last_round=i
        self.reason=reason
        return f'{size[0]} × {size[1]} {reason}，最佳第 {self.best[1]} 轮，RMS {self.best[0]:.3%}'

class StudioSurvey(Survey):
    """Use the main window's player; never wait for a private hold/disconnect."""
    def __init__(self,live,opt,send,player,prior=None,fixed=None,root=None):
        super().__init__(live,opt,send,player,root)
        self.prior=prior
        self.fixed=fixed
        self.output=None
        self.result=None
        self.handler=None

    def exact(self):
        cfg=self.fixed
        packet,stats=synth(cfg,self.opt.get("ids"))
        self.limits=stats
        self.cancelled=lambda:self.cancel.is_set() or self.stop.is_set()
        if self.opt.get('low_papr') or self.opt.get('full_peak'):
            if self.saving:save_json(self.path/'input.json',cfg)
            if self.saving:save_json(self.path/'input_wave.json',dict(channels=channels(cfg,self.opt.get('ids')),peak_rms=stats))
            self.say('正在计算第 0 轮波形约束…')
            del packet
            cfg,packet,stats=prepare_wave(cfg,self.opt,self.limits,cancelled=self.cancelled)
            self.check()
        self.ids=channels(cfg,self.opt.get("ids"))
        self.line=len(self.ids)==1
        axes=[packet[3][k] for k in self.ids]
        size=(len(axes[0]),1) if self.line else tuple(map(len,axes))
        steps=validate_axes(cfg,axes,self.ids)
        self.axes=axes
        self.regular=not self.line and (not self.live or (self.opt.get("vertical",True) and not self.opt.get("flip") and not self.opt.get("flipy"))) and max(steps)<=2 and math.prod(size)>=12 and all(all(abs((b-a)/1e6-step)<1e-9 for a,b in zip(axis,axis[1:])) for axis,step in zip(axes,steps))
        self.step=min(steps)
        self.pitches=[23.5*v for v in steps]
        self.centers=[(min(v)+max(v))/2e6 for v in axes]
        self.radius=min(self.opt['radius'],math.floor(11*self.step)-3)
        self.selected=size
        if self.radius<1:raise GridError('光斑间距过小，无法容纳测量窗口和背景')
        self.say(f'校准当前 {size[0]} × {size[1]} 阵列，寻峰半径 {self.opt.get("search_radius",4)} px，实际测量半宽 {self.radius} px')
        self.play(packet)
        self.expose(cfg)
        self.prepare_dark(packet)
        frame,points,raw=self.readgrid(cfg,cfg,size,'scan_current')
        if min(map(min,raw))<=0:
            raise GridError('当前阵列存在漏点或重叠，请检查方向、曝光、寻峰和测量半宽，不会自动裁剪频点')
        rec=dict(name='scan_current',background=self.background,roi=self.area,channels=self.ids,geometry=self.geometry,step_MHz=self.step,
                 axis_min_steps_MHz=steps,actual_Hz=axes,scan=size,chosen=size,valid=math.prod(size),
                 frequency_MHz=[[min(v)/1e6,max(v)/1e6] for v in axes],
                 span_MHz=[(max(v)-min(v))/1e6 for v in axes],
                 radius=self.radius,search_radius=self.opt.get('search_radius',4),exposure_ms=self.ms)
        self.sizes.append(rec)
        self.send('selected',rec)
        if self.saving:save_json(self.path/'selected_field.json',rec)
        return self.optimize((rec,cfg,packet,stats,frame,points,raw))

    def run(self):
        import records
        state='error'
        error=None
        msg=''
        self.output=self.prior
        try:
            if self.saving:records.begin(self)
            try:
                msg=self.loop()
                self.check()
                self.send('finalizing',None)
                self.result=self.best[2]
                if self.live:self.output=self.result
                state='best_playing' if self.live else 'simulation'
            except Abort:
                state='cancelled'
                if self.live and self.claimed and not self.stop.is_set():
                    if self.prior:
                        self.play(packet_for(self.prior)[0],restore=True)
                        state='restored'
                    else:
                        self.player.stop()
                        self.output=None
                msg='已中止，恢复原静态输出' if self.live and self.output else '已取消'
        except Abort:
            state='stopped'
        except Exception as exc:
            error=str(exc)
            log.exception('Array calibration failed')
        finally:
            if self.live and (self.stop.is_set() or (error and self.claimed)):
                self.output=None
                try:
                    if error:self.player.stop_after_failure('uniform')
                    else:self.player.stop()
                except Exception as exc:error=(error or '')+' 关断失败，请检查板卡 '+str(exc)
            if self.stop.is_set():state='stopped'
            if self.handler:
                try:records.archive(self,'error' if error else state,error)
                except Exception as exc:
                    log.exception('Array archive')
                    self.send('archive_error',str(exc))
                finally:
                    log.removeHandler(self.handler)
                    self.handler.close()
            self.send('end',(msg,error))


def validate_axes(cfg,axes,selected=None):
    ids=channels(cfg,selected)
    if len(axes)!=len(ids):raise ValueError('频率表与工作通道不匹配')
    steps=[]
    for k,axis in zip(ids,axes):
        ch=cfg['channels'][k]
        if not 2<=len(axis)<=128 or len(axis)!=int(ch['count']):
            raise ValueError(f'CH{k} 需要 2 至 128 个频点，数量与频率表一致')
        if any(float(row[1])<=0 for row in ch['points']):raise ValueError('所有参与均匀化的振幅必须为正')
        ordered=sorted(axis)
        gap=min(b-a for a,b in zip(ordered,ordered[1:]))
        if gap<500000:raise ValueError(f'CH{k} 间距小于 0.5 MHz，当前相机定位与背景环可能重叠')
        steps.append(gap/1e6)
    return steps
