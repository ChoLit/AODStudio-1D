"""Project catalog. Array names and route references are separate from immutable samples."""
from pathlib import Path
import json,uuid,hashlib,re,os
from contextlib import contextmanager
import wave_files as wf

def catalog():
    return wf.ROOT/'projects.json'

def read():
    path=catalog()
    if not path.exists():return dict(active='默认方案',projects={'默认方案':dict(arrays={})})
    data=json.loads(path.read_text(encoding='utf8'))
    if data['active'] not in data['projects']:raise ValueError('请检查方案索引')
    return data

@contextmanager
def edit():
    wf.ROOT.mkdir(parents=True,exist_ok=True)
    lock=wf.ROOT/'.projects.lock'
    try:fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    except FileExistsError:raise ValueError('方案正在写入，请稍后再试')
    try:
        data=read()
        yield data
        wf.atomic(catalog(),json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False).encode())
    finally:
        os.close(fd)
        lock.unlink(missing_ok=True)

def current(data):return data['projects'][data['active']]
def valid(name):
    name=name.strip()
    if not name or len(name)>48 or not name.isprintable():raise ValueError('名称应为 1–48 个可显示字符')
    return name

def location(item):
    key=item['key']
    if not re.fullmatch('[0-9a-f]{64}',key):raise ValueError('阵列编号无效')
    return wf.ROOT/('static_'+key[:20])

def path(item):
    folder=location(item)
    return wf.binary_path(folder)

def load(item):
    shared,source=wf.static_source(path(item))
    cfg=dict(item.get('editor',shared),array_name=item['name'])
    if wf.key(cfg)!=item['key']:raise ValueError('阵列配置不一致')
    packet,meta,sha=wf.load_static(cfg,item['sha'],source=source)
    return cfg,(packet,dict(meta,editor=cfg),sha)

def ensure(cfg,packet,meta):
    sha=hashlib.sha256(packet[0]).hexdigest()
    folder=wf.folder(cfg)
    if (folder/'static.json').is_file():
        wf.load_static(cfg,sha)
    else:
        if folder.exists() and any(folder.iterdir()):raise ValueError('已有同编号目录但缺少配置，未覆盖')
        desc=dict(cfg,array_name='array')
        wf.save_static(desc,packet,meta)
        wf.atomic(folder/'.studio-cache',sha.encode())
    packet[0].wave_path=wf.binary_path(folder)
    return sha

def refs(project):
    route=project.get('route')
    if not route:
        motion=project.get('motion')
        if motion:return {motion['initial']:['重排列初态']}
        return {project['initial']:['初态']} if project.get('initial') else {}
    out={route['initial']:['初始 A']}
    for i,row in enumerate(route['steps'],1):
        if row.get('id'):out.setdefault(row['id'],[]).append(f'第{i}步')
    return out

def summary(packet):
    buf,mask,spans,axes=packet
    return [[i,len(fs),min(fs)/1e6,max(fs)/1e6,spans[i]] for i,fs in enumerate(axes) if fs and mask>>i&1]

def named(project,name):
    key=valid(name).casefold()
    return next((uid for uid,it in project['arrays'].items() if it['name'].casefold()==key),None)

def assign_role(project,uid,step=None):
    # Return a validated proposal. The editor and running task keep their own inputs.
    from copy import deepcopy
    from project_archive import motion_spec,validate_motion
    from move_bank import path_for
    from directed import check_target
    items=project['arrays']
    if uid not in items:raise ValueError('所选阵列已变化，请重新选择')
    field='route' if project.get('route') else 'motion'
    task=deepcopy(project.get(field))
    cfg,(packet,_,_)=load(items[uid])
    if step is not None:
        if not task or not task.get('whole') or not 1<=step<=len(task.get('steps',[])):
            raise ValueError('请先在一维定向搬运中保存完整阵列路径，再指定目标步骤')
        first=load(items[task['initial']])[1][0]
        check_target(first,packet)
        task['steps'][step-1]['id']=uid
    elif not task:
        return dict(project,initial=uid)
    else:
        spec=motion_spec(cfg,task['options'])
        if task.get('whole'):
            for target in {row['id'] for row in task['steps']}:
                check_target(packet,load(items[target])[1][0])
        elif task.get('steps'):
            old=load(items[task['initial']])[1][0]
            if spec['count']!=len(old[3][spec['ch']]):
                raise ValueError('新初态的搬运轴点数与定向路径不一致，请在搬运页重新设置路径')
        task['initial']=uid
        task['bank']=path_for(cfg,spec).name
        validate_motion(task,cfg)
    task.pop('cache',None)
    return dict(project,**{field:task})

def replacement(project,uid,cfg,packet):
    # The caller shows this plan before committing. Never modify the old catalog here.
    old=project['arrays'][uid]
    motion=project.get('route') or project.get('motion')
    if old['key']==wf.key(cfg) or not motion or uid not in refs(project):return None,None
    from copy import deepcopy
    from project_archive import motion_spec,validate_motion
    from move_bank import path_for
    from directed import check_target
    new=deepcopy(motion)
    try:
        if uid==new['initial']:
            spec=motion_spec(cfg,new['options'])
            if not new.get('whole') and new.get('steps') and spec['count']!=len(load(old)[1][0][3][spec['ch']]):
                raise ValueError('原定向路径的点数已变')
            new['bank']=path_for(cfg,spec).name
            validate_motion(new,cfg)
        if new.get('whole'):
            def get(k):
                return packet if k==uid else load(project['arrays'][k])[1][0]
            first=get(new['initial'])
            for k in {row['id'] for row in new['steps']}:check_target(first,get(k))
        new.pop('cache',None)
    except ValueError:
        names={it['name'].casefold() for it in project['arrays'].values()}
        i=1
        while True:
            suffix=' (旧版 '+str(i)+')'
            alias=old['name'][:48-len(suffix)]+suffix
            if alias.casefold() not in names:return None,alias
            i+=1
    return new,None

def save(name,cfg,packet,meta,metrics=None,replace=None,profile=None,*,expected=None,check=None,inspection=None):
    name=valid(name)
    if inspection is not None:
        from studio_config import validate_inspection
        validate_inspection(inspection)
    with edit() as data:
        project=current(data);items=project['arrays']
        if expected is not None and (data['active'],project)!=expected:
            raise ValueError('确认期间方案已变化，未覆盖。请重新保存')
        if replace and replace not in items:raise ValueError('原阵列已改变')
        if any(v['name'].casefold()==name.casefold() and k!=replace for k,v in items.items()):
            raise ValueError('名称已存在，请另取名称或选择原阵列更新')
        key=wf.key(cfg)
        old=items.get(replace,{})
        if replace in refs(project) and old.get('key')!=key:
            if expected is None:raise ValueError('覆盖已引用的阵列需要确认')
            updated,alias=replacement(project,replace,cfg,packet)
            if alias:
                old['name']=alias
                replace=None
                old={}
            elif updated:
                project['route' if project.get('route') else 'motion']=updated
        sha=ensure(cfg,packet,meta)
        duplicate=any(v['sha']==sha for v in items.values())
        uid=replace or uuid.uuid4().hex
        if old.get('key')==key and old.get('sha')==sha:
            if not metrics:metrics=old.get('metrics')
            if not check:check=old.get('check')
        if check and check.get('key')!=key:raise ValueError('光强检查与阵列不一致')
        from array_records import current_coeff
        gaps_by_axis=spacing(packet)
        items[uid]=dict(name=name,key=key,editor=cfg,sha=sha,axes=summary(packet),spacing=gaps_by_axis,metrics=metrics,uniform=profile,check=check,inspection=inspection,coefficients=current_coeff(profile,cfg,packet),original=old.get("original",False) and key==old.get("key"))
    return uid,duplicate

def import_file(source,name):
    from auto25 import packet_for
    cfg,source=wf.static_source(source,external=True)
    packet,meta,sha=wf.load_static(cfg,source=source,external=True)
    if hashlib.sha256(packet_for(cfg)[0][0]).hexdigest()!=sha:raise ValueError('配置和波形不一致')
    record=json.loads((source.parent/'static.json').read_text('utf-8-sig')).get('array_record') or {}
    if record and (record.get('key')!=wf.key(cfg) or record.get('sha')!=sha):
        raise ValueError('测量记录与波形不一致')
    return save(name,cfg,packet,meta,metrics=record.get('metrics'),profile=record.get('uniform'),check=record.get('check'),inspection=record.get('inspection'))

def cache_candidates(data,protected):
    used=set(protected)
    for project in data['projects'].values():
        for item in project['arrays'].values():used.add(location(item))
        route=project.get('route') or project.get('motion')
        if route:
            used.add(location(project['arrays'][route['initial']])/route['bank'])
            if route.get('cache'):used.add(wf.ROOT/'route_cache'/route['cache'])
    for folder in (wf.ROOT/'route_cache').glob('*'):
        if folder in used or folder.resolve()!=folder.absolute() or not re.fullmatch('[0-9a-f]{64}',folder.name):continue
        try:
            doc=json.loads((folder/'segments.json').read_text(encoding='utf8'))
            if doc['id']!=folder.name:continue
            files=list(folder.iterdir())
            if all(p.is_file() and not p.is_symlink() and (p.name=='segments.json' or re.fullmatch(r'S[0-9]+_(go|back|hold)_[0-9A-F]{8}\.bin',p.name)) for p in files):
                yield folder,files
        except (OSError,ValueError,KeyError,TypeError):continue
    for folder in wf.ROOT.glob('static_*'):
        if not re.fullmatch('static_[0-9a-f]{20}',folder.name) or folder.resolve()!=folder.absolute():continue
        for bank in folder.glob('CH*'):
            if not bank.is_dir() or bank in used or bank.resolve()!=bank.absolute():continue
            if not (bank/'.studio-bank').is_file():continue
            allowed={'.studio-bank','bank.json','basis.bin','rotation.bin','moves.bin','index.csv'}
            files=list(bank.iterdir())
            if {p.name for p in files} in (allowed,allowed-{"basis.bin","rotation.bin"}) and all(p.is_file() and not p.is_symlink() for p in files):
                yield bank,files
        if folder in used or not (folder/'.studio-cache').is_file():continue
        files=list(folder.iterdir())
        if all(p.is_file() and not p.is_symlink() for p in files) and {p.name for p in files}=={
                '.studio-cache','static.json','array_'+folder.name[7:17]+'.bin'}:
            yield folder,files

def spacing(packet):
    spacing={}
    for ch,fs in enumerate(packet[3]):
        v=sorted(fs)
        if len(v)<2:continue
        gaps=[b-a for a,b in zip(v,v[1:])]
        spacing[str(ch)]=f'{gaps[0]/1000:.9g}' if max(gaps)-min(gaps)<1e-5 else '非均匀'
    return spacing
