"""M4i.6622-x8 sequence replay. Only the board worker accesses the driver."""
import time,zlib,queue
from diagnostics import log
import spectrum as sp

FEATURES,SEQUENCE_FEATURE,SEQUENCE=sp.Sequence.FEATURES,sp.Sequence.SEQUENCE_FEATURE,sp.Sequence.SEQUENCE
STEP,MAXSEG,WRITESEG,STARTSTEP,SIZE,POSITION=(sp.Sequence.STEP,sp.Sequence.MAXSEG,sp.Sequence.WRITESEG,
                                           sp.Sequence.STARTSTEP,sp.Sequence.SIZE,sp.Sequence.POSITION)
step=sp.Sequence.step

def run(player,index,plan,fire,stop,notify,*,updates=None,external=None,pulse_test=None):
    """For live updates pass a verified bank first, then one assembled plan via updates."""
    import atom_input as ai
    live=updates is not None or external is not None
    restore=getattr(plan,'spec',{}).get('version')==2 if live else getattr(plan,'restore',False)
    if external and (not restore or external.bank is not plan or updates is not None):raise ValueError('外触发配置不符')
    if restore and not live and (plan.final is not plan.first or plan.segments[2] is not plan.first[0]):raise ValueError('未复用初始段')
    if pulse_test is not None and live:raise ValueError('硬件试播不能与在线监听共用')
    hardware=pulse_test is not None or (external and getattr(external,'hardware',not external.local))
    route=getattr(external,'route',None)
    if route and (route.bank is not plan or not restore or not external.repeat):
        raise ValueError('一维定向搬运必须匹配当前连续监听库')
    if route:
        actions=list(route.legs)
        if route.direct=='jump':
            # The final hold links directly to the shot boundary. No dummy sweep.
            from types import SimpleNamespace
            actions.append(SimpleNamespace(label='直接切回初态',move=None,hold=0))
    classic=bool(getattr(external,'c_trigger',False))
    if classic and not hardware:
        raise ValueError('原版触发需要 X0 + EXT0 重排列')
    bank=plan if live else None
    if player.running or player.owned:raise RuntimeError('请先停止当前输出')
    data,mask,ranges,_=plan.first
    width=len(data.order)
    rate=data.rate
    if live:log.info('SEQUENCE live bank=%s static_sha256=%s',bank.path,bank.sha)
    log.info('SEQUENCE path=%s rate=%d crc0=%08X', 'live' if live else 'preload',rate,data.wave_crc)
    channels=sum(1<<i for i in data.order)
    initial_frames=len(data)//width
    if len(data)%width or initial_frames<192 or initial_frames%32:
        raise RuntimeError('初始静态段长度无效')
    cleanup=[]
    dma_attempted=False
    try:
        serial=player.identify(index)
        io=player.io
        if not io.get(sp.STATUS)&sp.READY:raise RuntimeError('板卡未空闲，未接管')
        if not io.get(FEATURES)&SEQUENCE_FEATURE:raise RuntimeError('板卡未授权 Sequence Replay')
        if stop.is_set():return
        player.owned=True
        player.config.clear()
        player.confirmed=None
        if classic:
            import original_core
            dma_attempted=True
            original_core.run(player,external,stop,notify,cleanup)
            return
        io.put(sp.CMD,sp.RESET)
        settings={sp.TIMEOUT:5000,sp.CLOCK:1,sp.RATE:rate,sp.CLOCKOUT:0,
                  sp.CHANNELS:channels,sp.MODE:SEQUENCE,MAXSEG:route.maxseg if route else 4,STARTSTEP:0,sp.TRIG_OR:1,sp.TRIG_AND:0}
        if hardware:
            settings.update({sp.TRIG_OR:ai.EXT0,ai.X0_MODE:ai.ASYNC_IN,ai.EXT_MODE:ai.RISING})
            settings.update({40110:0,40120:0,42320:1500,42330:800,40460:0,40461:0,40480:0,40481:0})
        for i,span in enumerate(ranges):
            settings[sp.AMP+100*i]=span
            settings[sp.ENABLE+100*i]=(mask>>i)&1
            settings[sp.LEVEL+i]=16
        if isinstance(io,sp.Driver):
            from sdk_config import configure
            configure(io,index,rate,channels,mask,ranges,settings[MAXSEG],bool(hardware))
        else:
            for reg,value in settings.items():io.put(reg,value)
        if external and not external.local and not hardware:
            # PyBSI uses X0 as a digital input independently of the replay trigger.
            io.put(ai.X0_MODE,ai.ASYNC_IN)
            if io.get(ai.X0_MODE)!=ai.ASYNC_IN:raise RuntimeError('X0 输入模式回读失败')
        # SqeRep2D2::vDoTrapArraySetup and Spectrum Sequence.write_setup:
        # transfer segment data first, then publish steps. No standalone WRITESETUP.
        log.info('SEQUENCE restore=%s external=%s final_segment=%d',restore,bool(external),0 if restore else 2)
        log.info('SEQUENCE fix02 DMA-first frames=%d maxseg=%d start=0 mask=%x',initial_frames,settings[MAXSEG],channels)
        read=getattr(io,'get_quiet',io.get)
        def check(reg,value,reader=io.get):
            actual=reader(reg)
            if actual!=value:raise RuntimeError(f'寄存器 {reg} 回读 {actual}，预期 {value}')
        for reg in (sp.CHANNELS,sp.MODE,sp.RATE,MAXSEG,STARTSTEP,sp.TRIG_OR):
            check(reg,settings[reg])
        if hardware:
            for reg in (ai.X0_MODE,ai.EXT_MODE,ai.EXT_LEVEL):
                if reg in settings:check(reg,settings[reg])
            log.info('EXT0 rising threshold=%s mV',io.get(ai.EXT_LEVEL))
        check(sp.CHCOUNT,width)
        check(sp.BPS,2)
        for i in range(4):
            for reg in (sp.AMP+100*i,sp.ENABLE+100*i):check(reg,settings[reg])
        from move_plan import wave_crc
        def validate(k,buf,*,check_crc=True):
            if len(buf)%width:raise RuntimeError(f'Segment {k} 交织长度异常')
            n=len(buf)//width
            if n%32 or n<192 or buf.order!=data.order or buf.rate!=data.rate or (check_crc and wave_crc(buf,bank)!=buf.wave_crc):
                raise RuntimeError(f'Segment {k} 样本校验失败')
        def transfer(k,buf):
            nonlocal dma_attempted
            n=len(buf)//width
            begin=time.perf_counter()
            log.info('SEQUENCE DMA begin seg=%d bytes=%d',k,2*len(buf))
            io.put(WRITESEG,k)
            io.put(SIZE,n)
            io.define(buf)
            dma_attempted=True
            io.put(sp.CMD,sp.DMA|sp.WAIT)
            log.info('SEQUENCE serial=%s seg=%d n=%d order=%s ranges=%s crc=%s dma_ms=%.3f',serial,k,n,buf.order,ranges,'skipped' if buf.wave_crc is None else f'{buf.wave_crc:08X}',1000*(time.perf_counter()-begin))
        for k,buf in enumerate((data,) if live else plan.segments[:2 if restore else 3]):
            validate(k,buf)
            if stop.is_set():return
            transfer(k,buf)
        if stop.is_set():return
        if route:
            for idx,seg in enumerate(route.segments,2):
                if stop.is_set():return
                if seg.index!=idx:raise RuntimeError('一维定向搬运段号错位')
                validate(idx,seg.buf)
                transfer(idx,seg.buf)
            log.info('DIRECTED preload %d segments, EXT0 count=%d',len(route.segments),1+len(actions))
        io.put(STEP,step(0,0))
        if not live:
            io.put(STEP+2,step(0 if restore else 2,2))
            io.put(STEP+1,step(1,2))
        if stop.is_set():return
        log.info('SEQUENCE steps ready, start with software trigger')
        io.put(sp.CMD,sp.START|sp.TRIGGER)
        if hardware:io.put(sp.CMD,ai.FORCE)
        def position():
            state=read(sp.STATUS)
            if state&(sp.READY|0xC00) or not state&sp.TRIGGERED:
                raise RuntimeError(f'Sequence 运行或数据传输异常，状态 0x{state:X}')
            return read(POSITION)&0xffff
        end=time.monotonic()+1
        while not stop.is_set():
            status=io.get(sp.STATUS)
            if status&sp.TRIGGERED and not status&sp.READY:break
            if time.monotonic()>end:raise RuntimeError('未确认启动 Sequence')
            stop.wait(.005)
        if stop.is_set():return
        if position()!=0:raise RuntimeError('未停留在初始段')
        player.running=True
        player.active_packet=plan.first
        player.confirmed=(plan.first,0)
        if pulse_test is not None:
            pulse_test.watch(player,plan,position,read,stop,notify)
            return
        idle=0
        while not stop.is_set():
            # Alternate two holding steps on the identical static segment.
            # A completed shot remains observable even if polling misses step 1.
            dest=2-idle
            if live:
                def verify_initial(stage):
                    pos=position()
                    log.info('SEQUENCE live %s step=%d',stage,pos)
                    if pos!=idle:raise RuntimeError(f'{stage} 意外离开等待步骤 {idle}，当前 Step {pos}')
                    player.check_replay(bank.first,stage,compact=True)
                    check(sp.MODE,SEQUENCE,read)
                    check(sp.RATE,rate,read)
                verify_initial('initial')
                if external:plan=external.wait(read,lambda:position()-idle,stop,notify)
                else:
                    notify('loading')
                    while not stop.is_set():
                        try:
                            plan=updates.get(timeout=.1)
                            break
                        except queue.Empty:
                            if position()!=idle:raise RuntimeError('等待在线波形时离开 Step 0')
                if stop.is_set():return
                if fire.is_set():raise RuntimeError('在线更新前收到异常搬运请求')
                s=bank.spec
                frames=sum(s['steps'])
                if restore:
                    frames+=-frames%bank.cycle
                if (getattr(plan,'restore',False)!=restore or (restore and plan.final is not bank.first)
                    or plan.first is not bank.first or plan.library!=bank.path or plan.rate!=rate
                    or plan.ch!=s['ch'] or plan.period!=s['period'] or tuple(plan.steps)!=tuple(s['steps'])
                    or len(plan.segments)!=3 or plan.segments[0] is not data
                    or plan.segments[2] is not plan.final[0] or plan.final[1:3]!=plan.first[1:3]
                    or len(plan.segments[1])!=frames*width or len(plan.segments[2])!=len(data)):
                    raise RuntimeError('在线波形与正在播放的静态段不匹配')
                begin=time.perf_counter()
                # Only freshly synthesized occupancy updates bypass the two
                # repeat scans. Preloads and manually queued plans still verify.
                for k,buf in enumerate(plan.segments[:2 if restore else 3]):
                    validate(k,buf,check_crc=external is None)
                checked=time.perf_counter()
                for k in range(1,2 if restore else 3):
                    if stop.is_set():return
                    # After DMA 1 and before DMA 2 are adjacent: recheck position,
                    # without repeating a full configuration read on the same thread.
                    if k==1:verify_initial('before DMA 1')
                    elif position()!=idle:raise RuntimeError('段 2 写入前已离开初始段')
                    if stop.is_set():return
                    transfer(k,plan.segments[k])
                    if stop.is_set():return
                    verify_initial(f'after DMA {k}')
                # Only publish unreachable steps after all transfers have completed.
                io.put(STEP+dest,step(0 if restore else 2,dest))
                if route:
                    # 0/2 are alternating shot boundaries. 3,5,... hold, 4,6,... sweep.
                    for i,leg in enumerate(actions):
                        h=3+2*i
                        hold=0 if i==0 else actions[i-1].hold
                        following=dest if i==len(actions)-1 else h+2
                        if leg.move is not None:io.put(STEP+h+1,step(leg.move,following))
                        target=h+1 if leg.move is not None else dest
                        io.put(STEP+h,(step(hold,target)|(ai.ON_TRIGGER<<32)) if hardware else step(hold,h))
                io.put(STEP+1,step(1,3 if route else dest))
                verify_initial('armed')
                if stop.is_set():return
                if fire.is_set():raise RuntimeError('在线更新期间收到异常搬运请求')
                plan.update_ms=1000*(time.perf_counter()-begin)
                log.info('SEQUENCE live armed update_ms=%.3f crc=%s validation_ms=%.3f',plan.update_ms,'skipped' if external is not None else 'checked',1000*(checked-begin))
                if not external:notify('armed')
            else:notify('initial')
            observed=0
            if hardware:
                if stop.is_set():return
                io.put(STEP+idle,step(0,1)|(ai.ON_TRIGGER<<32))
                plan.ready_ms=1000*(time.perf_counter()-external.t0)
                log.info('EXT0 armed source=%s detected_to_ready_ms=%.3f occupied=%s','manual' if external.local else 'X0',plan.ready_ms,external.occupied)
                notify('external_ready')
                scan=getattr(external,'scan',False)
                while not stop.is_set():
                    observed=position()
                    if observed!=idle:break
                    if scan and external.expired():
                        # Remove the armed link, then allow a pending boundary to retire.
                        io.put(STEP+idle,step(0,idle))
                        stop.wait(.003+2*plan.period/rate)
                        if stop.is_set():return
                        observed=position()
                        if observed==idle:
                            verify_initial('disarmed')
                            external.disarmed()
                        break
                    stop.wait(.001)
                if stop.is_set():return
                if scan and observed==idle:continue
                if not route and observed not in (1,dest):raise RuntimeError('外触发步骤异常')
                start=time.monotonic()
            else:
                if external:
                    plan.ready_ms=1000*(time.perf_counter()-external.t0)
                    notify('external_ready')
                while not fire.wait(.2):
                    if stop.is_set():return
                    if position()!=idle:raise RuntimeError('触发前意外离开初始段')
                if stop.is_set():return
                if position()!=idle:raise RuntimeError('初始段回读异常')
                if live:verify_initial('before jump')
                if stop.is_set():return
                # Only now make the two completed segments reachable.
                start=time.monotonic()
                io.put(STEP+idle,step(0,1))
            notify('moving')
            if route:
                fire.clear()
                player.active_packet=player.confirmed=None
                last=-1
                deadline=start+1+(plan.frames+plan.period)/rate
                while not stop.is_set():
                    k=position()
                    if k==dest:break
                    if k==1 or (not hardware and last<0 and k==idle):
                        if last>=0:raise RuntimeError('一维定向搬运步骤意外回退')
                    elif 3<=k<3+2*len(actions):
                        if k<last:raise RuntimeError('一维定向搬运步骤回退')
                        i=(k-3)//2
                        leg=actions[i]
                        if k!=last:
                            last=k
                            log.info('DIRECTED step=%d edge=%d action=%s',k,i+1 if k%2 else i+2,leg.label)
                            if k%2:
                                deadline=None
                                notify(('hold',i+1,leg.label))
                            else:
                                deadline=time.monotonic()+1+route.segments[leg.move-2].frames/rate
                        if not hardware and k%2 and fire.is_set() and deadline is None:
                            if stop.is_set():return
                            fire.clear()
                            segment=0 if not i else actions[i-1].hold
                            io.put(STEP+k,step(segment,k+1 if leg.move is not None else dest))
                            deadline=time.monotonic()+1+(plan.period+(route.segments[leg.move-2].frames if leg.move is not None else 0))/rate
                    else:raise RuntimeError(f'一维定向搬运步骤异常 {k}')
                    if deadline is not None and time.monotonic()>deadline:raise RuntimeError('定向移动段超时')
                    stop.wait(.001)
                if stop.is_set():return
                player.active_packet=plan.final
                player.confirmed=(plan.final,0)
                player.check_replay(plan.final,'directed return')
                log.info('DIRECTED final step=%d expected_edges=%d',dest,len(actions)+1)
                notify('final')
                idle=dest
                fire.clear()
                continue
            # A Windows 1 ms timed wait can last a full timer tick. Bound active
            # polling to the expected transition window; never spin on a timeout.
            fast_until=start+min(.003,(plan.period+getattr(plan,"frames",sum(plan.steps)))/plan.rate+.0003)
            polls=0
            saw_move=observed==1
            end=start+1+(2*plan.period+getattr(plan,"frames",sum(plan.steps)))/plan.rate
            while not stop.is_set():
                k=position()
                polls+=1
                if k==1:saw_move=True
                if k==dest:break
                if k not in (idle,1) or time.monotonic()>end:raise RuntimeError(f'未进入最终段，当前步骤 {k}')
                if time.monotonic()>=fast_until or polls>=1024:stop.wait(.001)
            if stop.is_set():return
            elapsed=1000*(time.monotonic()-start)
            if live:
                plan.confirm_ms=elapsed
                plan.saw_step1=saw_move
            log.info('SEQUENCE final confirmed after jump request or first external observation in %.3f ms (includes polling) saw_step1=%s polls=%d',elapsed,saw_move,polls)
            player.active_packet=plan.final
            player.confirmed=(plan.final,0)
            if live:player.check_replay(plan.final,'final output')
            notify('final')
            if not external or not external.repeat:break
            idle=dest
            fire.clear()
            log.info('SEQUENCE restored holding step=%d segment=0',idle)
        while not stop.wait(.25):
            if position()!=2:raise RuntimeError('最终段状态异常')
    finally:
        try:
            if player.owned:
                # Do not resubmit a Sequence setup via the standard replay stop path.
                try:
                    # No file logging or observer joins ahead of shutdown.
                    put=getattr(io,'put_quiet',io.put) if classic else io.put
                    get=getattr(io,'get_quiet',io.get) if classic else io.get
                    stop_error=None
                    if dma_attempted:
                        try:put(sp.CMD,sp.STOP|sp.ABORT)
                        except Exception as exc:stop_error=exc
                    put(sp.CMD,sp.RESET)
                    state=get(sp.STATUS)
                    enables=[get(sp.ENABLE+100*i) for i in range(4)]
                    if stop_error:log.error('SEQUENCE stop/abort failed before reset: %s',stop_error)
                    log.info('SEQUENCE reset status=0x%X enables=%s',state,enables)
                    if not state&sp.READY or any(enables):raise RuntimeError('复位后未确认空闲或关断')
                except Exception as exc:
                    player.shutdown_error=True
                    player._close()
                    raise RuntimeError('Sequence 复位关断未确认，请检查输出。'+str(exc)) from exc
                player.running=player.owned=player.shutdown_error=False
                player.active_packet=player.confirmed=None
        finally:
            player.config.clear()
            player.last_scan=False
            for release in cleanup:release()
