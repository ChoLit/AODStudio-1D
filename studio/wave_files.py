"""Persistence and validation for explicitly saved arrays and motion caches."""
from pathlib import Path
import re,os,hashlib,json,zlib,tempfile
from generator import allocate,frames,FS
from array_wave import LENS,dac_limit,limited_gain

ROOT=Path(__file__).resolve().parent/'wave_sets'

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()).hexdigest()

def key(cfg):
    active=[]
    for a in cfg['channels']:
        if not a['enabled']:
            active.append(None)
            continue
        if int(a['count'])!=len(a['points']):raise ValueError('请先在静态阵列调整频点数量')
        active.append([float(a['gain']),int(a['span']),[list(map(float,row)) for row in a['points']]])
        limit=dac_limit(a.get('max_dac',32767))
        if limit!=32767:active[-1].append(limit)
    return digest([1,cfg['length'],cfg.get('fs_Hz',FS),cfg.get('dma_mask',0),active])

def folder(cfg):return ROOT/('static_'+key(cfg)[:20])

def atomic(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        temp=Path(f.name)
        try:f.write(data)
        except Exception:
            f.close();temp.unlink(missing_ok=True);raise
    try:os.replace(temp,path)
    finally:temp.unlink(missing_ok=True)

def binary_path(directory,desc=None):
    directory=Path(directory)
    if desc is None:desc=json.loads((directory/'static.json').read_text(encoding='utf8'))
    name=desc.get('wave_file','static.bin')
    if not isinstance(name,str) or not re.fullmatch(r'[\w -]+\.bin',name):
        raise ValueError('静态波形文件名不合法')
    return directory/name

def display_name(path):
    return path.parent.name[7:17]+'/static.bin' if path.name=='static.bin' else path.name

def static_source(path,*,external=False):
    """Return the selected binary and editor. Validate bytes in load_static."""
    path=Path(path).resolve()
    if path.name!='static.json' and path.suffix.lower()!='.bin':
        raise ValueError('请选择静态波形 .bin 或 static.json')
    side=path.parent/'static.json'
    if not side.is_file():
        raise ValueError('此目录缺少 static.json，无法取得频率、相位和量程，请使用完整静态阵列目录')
    desc=json.loads(side.read_text(encoding='utf-8-sig'))
    cfg=desc['editor']
    if not external and path.parent!=folder(cfg).resolve():
        raise ValueError('请将完整的 static_配置编号 目录放在当前程序的 wave_sets 下')
    if path.name=='static.json':path=binary_path(path.parent,desc)
    cfg['array_name']=source_name(path,desc)
    return cfg,path

def source_name(path,desc):
    if path.name==desc.get('wave_file','static.bin'):
        return desc['editor'].get('array_name','')
    label=path.stem.removesuffix('_'+desc['key'][:10])
    return '' if label=='static' else label

def save_static(cfg,packet,meta):
    path=folder(cfg)
    path.mkdir(parents=True,exist_ok=True)
    raw=memoryview(packet[0]).cast('B')
    desc=dict(key=key(cfg),sha256=hashlib.sha256(raw).hexdigest(),editor=cfg,meta=meta)
    label=cfg.get('array_name','').strip() or 'static'
    if not re.fullmatch(r'[\w -]{1,24}',label):
        raise ValueError('阵列名限 24 字符，可使用中文、字母、数字、空格、短横线与下划线')
    desc['wave_file']=label+'_'+desc['key'][:10]+'.bin'
    atomic(binary_path(path,desc),raw)
    atomic(path/'static.json',json.dumps(desc,ensure_ascii=False,indent=2).encode())
    packet[0].wave_path=binary_path(path,desc)
    return desc['sha256']

def load_static(cfg,expected=None,*,source=None,external=False):
    path=Path(source).parent if external else folder(cfg)
    desc=json.loads((path/'static.json').read_text(encoding='utf-8-sig'))
    meta=desc['meta']
    rate=cfg.get('fs_Hz',FS)
    n=frames(LENS[cfg['length']],rate)
    mask=sum(1<<i for i,a in enumerate(cfg['channels']) if a['enabled'])
    if desc['key']!=key(cfg) or key(desc['editor'])!=key(cfg) or meta['frames']!=n or meta['mask']!=mask or meta['fs_Hz']!=rate:
        raise ValueError('静态配置不一致，请重新生成')
    data=allocate(n,mask,rate,cfg.get('dma_mask',0))
    if list(data.order)!=meta['dma_channels']:raise ValueError('静态文件交织顺序不符')
    raw=memoryview(data).cast('B')
    wave=binary_path(path,desc) if source is None else Path(source).resolve()
    if wave.resolve().parent!=path.resolve() or wave.suffix.lower()!='.bin':
        raise ValueError('请选择本静态配置目录中的波形文件')
    data.wave_path=wave
    with wave.open('rb') as f:
        if f.readinto(raw)!=len(raw) or f.read(1):raise ValueError('静态文件长度错误')
    sha=hashlib.sha256(raw).hexdigest()
    if sha!=desc['sha256'] or (expected and sha!=expected):raise ValueError(f'{wave.name} 的波形内容校验失败，请选择对应阵列或重新生成')
    spans=[int(a['span']) if a['enabled'] else 80 for a in cfg['channels']]
    rows=[]
    for a in cfg['channels']:
        tones=[]
        if a['enabled']:
            pts=[tuple(map(float,row)) for row in a['points']]
            gain=limited_gain(pts,cfg['length'],rate,float(a['gain']),a.get('max_dac',32767))
            for f,amp,phase in pts:
                tones.append((round(float(f)*1e6*n/rate)*rate/n,amp*gain/100,float(phase)))
        rows.append(tuple(tones))
    data.tone_rows=tuple(rows)
    data.wave_crc=zlib.crc32(data)
    return (data,mask,spans,[[x[0] for x in row] for row in rows]),meta,sha
