"""Portable plans. Only read named data members, never extract user paths."""
from pathlib import Path
import hashlib,json,re,zipfile,tempfile,os,uuid
import project_store as db
import wave_files as wf
from auto25 import packet_for

def export(path):
    data=db.read()
    project=db.current(data)
    dest=Path(path)
    if dest.suffix.lower()!='.aodproject':raise ValueError('请保存为 .aodproject 文件')
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as f:tmp=Path(f.name)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            configs={}
            for it in project['arrays'].values():
                key=it['key']
                if key in configs:continue
                cfg,(packet,_,_)=db.load(it)
                configs[key]=cfg
                z.writestr(key+'.bin',bytes(packet[0]))
            from project_waves import preview_path
            for key in project.get('previews',{}):
                raw=preview_path(key).read_bytes()
                if hashlib.sha256(raw).hexdigest()!=key:raise ValueError('S1 预览文件与方案不一致')
                z.writestr('previews/'+key+'.bin',raw)
            doc=dict(version=1,name=data['active'],project=project,configs=configs)
            z.writestr('project.json',json.dumps(doc,ensure_ascii=False,allow_nan=False))
        os.replace(tmp,dest)
    finally:tmp.unlink(missing_ok=True)

def motion_spec(cfg,v):
    import move_bank as mb
    import math
    hold=float(v.get('clear','0'))
    if not math.isfinite(hold) or not 0<=hold<=40960:raise ValueError('清空等待时间无效')
    s=mb.spec(cfg,int(v['ch'][-1]),float(v['us']),float(v['gate']),float(v['release']),mb.CURVES.index(v['curve']),float(v['ramp']),restore=True)
    if hold:
        n=32*round(hold*s['rate']/32e6)
        if not n or abs(n*1e6/s['rate']-hold)>1e-7:raise ValueError('清空等待需对齐 32 个采样点')
        s['steps'][1]+=n
        s['clear_samples']=n
        if sum(s['steps'])*1e6/s['rate']>40960:raise ValueError('等待与搬运合计超出 40960 µs')
    return s

def validate_motion(r,cfg):
    import move_bank as mb
    from selection_compare import algorithm,FIRST
    v=r['options']
    v.setdefault('algorithm',FIRST)
    v.setdefault('clear','0')
    algorithm(v)
    if set(v)!=set('ch prob count start curve ramp us gate release drive auto algorithm clear'.split()) or v['ch'] not in ('CH0','CH1','CH2','CH3'):
        raise ValueError('重排列设置缺失或不兼容')
    s=motion_spec(cfg,v)
    if r['bank']!=mb.path_for(cfg,s).name:raise ValueError('移动库参数不匹配')
    if not 0<float(v['drive'])<=100 or not 0<=float(v['prob'])<=100:raise ValueError('振幅或装载概率无效')
    t=r['targets'];n=s['count']
    if t is not None:
        if not t or any(type(i)!=int or not 0<=i<n for i in t) or len(set(t))!=len(t):raise ValueError('请核对点选目标')
    else:
        count,start=int(v['count']),int(v['start'])
        if min(start,count)<0 or max(1,start)+count>n+1 or start>n:raise ValueError('请核对目标范围')
    curve=r.get('calibration')
    if curve is not None:
        import math
        if len(curve)<2 or curve[0][1]!=0:raise ValueError('存活率校准表无效')
        last=-1
        for us,dist,p in curve:
            if not (all(map(math.isfinite,(us,dist,p))) and us==curve[0][0]>0 and dist>last and 0<p<=1):
                raise ValueError('存活率校准表无效')
            last=dist
    return s

def validate_route(r,items,configs):
    from directed import direct_settings
    direct_settings(r.get('direct'))
    validate_motion(r,configs[items[r['initial']]['key']])
    if 'cache' in r and not re.fullmatch('[0-9a-f]{64}',r['cache']):raise ValueError('路径编号无效')
    for row in r['steps']:
        if r['whole'] and row['id'] not in items:raise ValueError('缺少目标阵列')
        if not isinstance(row['ends'],list) or not 0<float(row['us'])<=40960:raise ValueError('路径参数无效')

def import_plan(path,name):
    name=db.valid(name)
    with zipfile.ZipFile(path) as z,db.edit() as data:
        if name in data['projects']:raise ValueError('方案已存在，请另取名称')
        if z.getinfo('project.json').file_size>32*1024**2:raise ValueError('方案索引过大')
        doc=json.loads(z.read('project.json'))
        if doc['version']!=1:raise ValueError('方案版本不兼容')
        project=doc['project'];items=project['arrays'];configs=doc['configs']
        if 'motion_defaults' in project and project['motion_defaults']!=dict(ch='CH0',us='1024',curve='五次平滑'):
            raise ValueError('原版移动参数不匹配')
        if project.get('initial') is not None and project['initial'] not in items:raise ValueError('缺少方案初态')
        if project.get('motion'):
            motion=project['motion']
            validate_motion(motion,configs[items[motion['initial']]['key']])
        if project.get('route'):validate_route(project['route'],items,configs)
        seen={}
        for uid,it in items.items():
            if not re.fullmatch('[a-f0-9]{32}',uid):raise ValueError('阵列编号无效')
            it['name']=db.valid(it['name'])
            db.location(it)
            key=it['key'];cfg=configs[key]
            # Old archives have one editor per waveform. Keep it even if this
            # machine already has a different editor for the same BIN.
            editor=it.setdefault('editor',cfg)
            if len(editor['channels'])!=4 or any(not 1<=len(a['points'])<=128 or
                    any(len(row)!=3 for row in a['points']) for a in editor['channels']) or wf.key(editor)!=key:
                raise ValueError('阵列编辑设置与波形编号不一致')
            if len(cfg['channels'])!=4 or any(not 1<=len(a['points'])<=128 for a in cfg['channels']) or wf.key(cfg)!=key:
                raise ValueError('配置与编号不一致')
            if key not in seen:
                info=z.getinfo(key+'.bin')
                if info.file_size>256*1024**2:raise ValueError('单个静态波形过大')
                packet,meta=packet_for(cfg)
                if bytes(packet[0])!=z.read(info):raise ValueError('BIN 与配置不一致')
                sha=hashlib.sha256(packet[0]).hexdigest()
                if it['sha']!=sha:raise ValueError('波形校验失败')
                db.ensure(cfg,packet,meta)
                seen[key]=(sha,db.summary(packet),db.spacing(packet))
            sha,it['axes'],it['spacing']=seen[key]
            if it['sha']!=sha:raise ValueError('波形校验失败')
            if it.get('inspection') is not None:
                from studio_config import validate_inspection
                validate_inspection(it['inspection'])
            m=it.get('metrics')
            if m:
                m['ms']=float(m['ms']);m['raw']=float(m['raw']);m['corrected']
                m['mean']=float(m['mean']);m['rms']=float(m['rms'])
        from project_waves import preview_path,put_preview
        for key,entry in project.get('previews',{}).items():
            preview_path(key)
            entry['name']=db.valid(entry['name'])
            info=z.getinfo('previews/'+key+'.bin')
            if not 0<info.file_size<=256*1024**2 or info.file_size!=2*entry['frames']*len(entry['channels']):
                raise ValueError('S1 预览长度错误')
            if entry['rate']<=0 or not all(isinstance(x,int) and 0<=x<128 for x in entry['occupied']):
                raise ValueError('S1 预览参数错误')
            put_preview(key,z.read(info))
        data['projects'][name]=project
