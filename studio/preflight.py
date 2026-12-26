"""Startup checks only. No handles opened, no AWG calls or trigger polling."""
import ctypes as c
from pathlib import Path
from types import SimpleNamespace as NS
import atom_input as ai
from directed import goals,edge_count,return_label
from move_plan import wave_crc
import wave_files as wf

def targets(m,n):
    selected=m.target_key()
    if selected is not None:
        if not selected or any(i<0 or i>=n for i in selected):
            raise ValueError('请点选目标，或点「恢复连续」')
        return f'点选 {len(selected)} 个'
    try:count,start=(int(m.vars[k].get()) for k in ('count','start'))
    except ValueError:raise ValueError('数量与起点须为整数') from None
    if not 0<=count<=n or not 0<=start<=n or max(start,1)+count>n+1:
        raise ValueError(f'请核对数量和起点，目标不可超过第 {n} 格')
    if not count:return '随装载数变化'
    left=start or (n-count)//2+1
    return f'第 {left}–{left+count-1} 格'

def config(page):
    app=page.app
    m=app.move
    bank=m.bank
    checks={}
    def check(key,fn):
        try:checks[key]=(True,fn())
        except (ValueError,KeyError,TypeError,IndexError,OverflowError,AttributeError,OSError) as exc:
            checks[key]=(False,str(exc))
    def static():
        key=wf.key(app.arr.config_data())
        if not bank or bank.spec['static']!=key:
            raise ValueError('静态段未载入或阵列参数已修改，请复用匹配库')
        return f"{bank.spec['period']*1000/bank.spec['rate']:g} ms"
    def library():
        if not bank or bank.spec!=m.spec():raise ValueError('请点击「① 预计算 / 复用」匹配当前参数')
        s=bank.spec
        if not 0<bank.cycle<=s['period']:raise ValueError('波形周期无效，请重新加载')
        if not 0<float(m.vars['drive'].get())<=100:raise ValueError('搬运振幅须大于 0 且不超过 100%')
        from selection_compare import algorithm,FIRST,costs
        name=algorithm({k:v.get() for k,v in m.vars.items()})
        if name!=FIRST:costs(bank,name,m.calibration)
        return f"{s['count']**2} 条轨迹"
    def route():
        r=app.directed.current()
        software=hasattr(page,'trigger_mode') and page.trigger_mode.get()=='软件触发'
        unit='次点击' if software else '沿'
        if not r:return f'未启用 · 1 {unit}'
        if hasattr(page,'run_mode') and page.run_mode.get()=='单次':
            raise ValueError('定向搬运需切换为连续模式，或先取消勾选定向搬运')
        if not getattr(r,'whole',False):
            values={k:v.get() for k,v in m.vars.items()}
            if tuple(r.start)!=goals(bank,values,m.target_key()):raise ValueError('目标已变化，请重新预计算定向路线')
        return f'{return_label(r.direct)} · {edge_count(r)} {unit}'
    def interface():
        if hasattr(page,'loading_mode') and page.loading_mode.get()=='手动装载':return '手动装载'
        page.options()
        if hasattr(page,'trigger_mode') and page.trigger_mode.get()=='软件触发':return 'X0 输入'
        if not bank:raise ValueError('加载移动库后再核对 C 内核')
        import original_core
        original_core.validate(NS(bank=bank,targets=None,c_trigger=True))
        return '配置有效'
    check('静态',static)
    check('移动库',library)
    check('目标',lambda:targets(m,len(m.order)))
    check('定向',route)
    check('C / 接口',interface)
    return checks

def verify(ext):
    """Validate final buffers before the output confirmation, including single-shot mode."""
    bank=ext.bank
    s=bank.spec
    data=bank.first[0]
    if (data.rate!=s['rate'] or len(data)!=s['period']*len(data.order)
        or wave_crc(data,bank)!=data.wave_crc):
        raise ValueError('静态段 CRC 或尺寸异常，请重新加载静态阵列')
    g,m,r=s['steps']
    if not 0<bank.cycle<=s['period'] or s['period']%bank.cycle:raise ValueError('静态周期与移动库不符')
    pad=-(g+m+r)%bank.cycle
    if s.get('format')!='compact-cal-v1' or bank.layout[0]!=pad or (g+r and bank.edges is None):
        raise ValueError('移动库版本或过渡数据不匹配，请重新预计算')
    if len(bank.maps['moves.bin'])!=2*s['count']**2*m:raise ValueError('移动库尺寸异常，请重新加载')
    from selection_compare import algorithm,FIRST,costs
    if algorithm(ext.opts)!=FIRST:costs(bank,algorithm(ext.opts),ext.opts.get('calibration'))
    if ext.local or not ext.c_trigger:
        if algorithm(ext.opts)!=FIRST:
            freq=bank.first[3][0]
            if (s['version']!=2 or s['ch']!=0 or tuple(data.order)!=(0,1) or len(freq)!=25
                or any(a>=b for a,b in zip(freq,freq[1:]))):
                raise ValueError('新算法需要 CH0 升序 25 点和 CH0+CH1 回初态库')
        for seg in getattr(ext.route,'segments',()):
            if wave_crc(seg.buf,bank)!=seg.buf.wave_crc:raise ValueError(f'定向段 S{seg.index} 校验失败')
    else:
        import original_core as oc
        oc.validate(ext)
        if not 192<=g+m+r+pad<2**29 or (g+m+r+pad)%32:raise ValueError('重排列段长度不符合 C 内核要求')
        oc.route_table(ext)
        try:
            dll,entry=oc.kernel(ext)
            for symbol in (entry,'streamRead','streamOpen','streamClose','streamStop','streamLost'):
                getattr(dll,symbol)
            getattr(bank.lib,'assembleCompact')
            dll.streamOpen.argtypes=[oc.I];dll.streamOpen.restype=oc.P
            dll.streamClose.argtypes=[oc.P];dll.streamClose.restype=None
            stream=dll.streamOpen(c.sizeof(oc.Report))
            if not stream:raise ValueError('C 内核与计时接口不匹配，请核对 DLL 版本')
            dll.streamClose(stream)
        except (OSError,AttributeError) as exc:
            hint='，可切回原版 C 再检查' if algorithm(ext.opts)!=FIRST else ''
            raise ValueError('C 内核或波形 DLL 无法加载，请核对程序版本'+hint) from exc
    return f'静态 CRC、移动库结构、{len(getattr(ext.route,"segments",()))} 个定向段已核对'

def frame_status(ext):
    try:
        bits=ai.snapshot(*ext.original_address)
        n=len(ai.parse(bits,ext.n))
    except (ValueError,OSError) as exc:
        return '提醒：当前无有效 PyBSI 帧，启动后可再写入。'+str(exc)
    need=len(ext.targets) if ext.targets is not None else ext.count
    if not n or n<need:return f'提醒：当前占据 {n}，少于所需 {need or 1}，本帧将被拒绝'
    if not need and ext.start and ext.start+n-1>ext.n:
        return '提醒：按当前装载数会超出目标范围，请检查起点'
    return f'PyBSI 只读快照有效，当前占据 {n}/{ext.n}，实际以 X0 时重新读取为准'

def report(ext):
    from selection_compare import algorithm,SURVIVE
    info=algorithm(ext.opts)+' · '+verify(ext)
    bank=ext.bank
    static=getattr(bank.first[0],'wave_path',None)
    info+=f'\n初态 {static or "内存"} · 移动库 {getattr(bank,"path","内存")}'
    if ext.route:
        targets=[Path(p).name for k,p in sorted(getattr(ext.route,'files',{}).items()) if k>=3 and k%2]
        info+='\n目标 '+(' → '.join(targets[:3]) if targets else '按定向路线生成')
        if len(targets)>3:info+=f' … 共 {len(targets)} 个'
    if ext.c_trigger:
        cpu=getattr(ext,'cpu',None)
        info+='\n执行 CPU '+('自动' if cpu is None else str(cpu))
    if ext.opts.get('calibration') and algorithm(ext.opts)==SURVIVE:
        curve=ext.opts['calibration']
        info+=f' · 校准 {curve[0][0]:g} µs，0–{curve[-1][1]:g} MHz，{len(curve)} 点'
    interface='本地提交占据，不读取 PyBSI' if ext.local else frame_status(ext)
    info=getattr(ext,'mode_label','')+' · '+info
    signals=[] if ext.local else ['X0']
    if getattr(ext,'hardware',not ext.local):signals.append('EXT0')
    hardware='板卡能力及输出配置在确认后核对。'+('、'.join(signals)+' 实际信号仍需实测。' if signals else '')
    return f'离线核对通过 · {info}\n{interface}\n{hardware}'
