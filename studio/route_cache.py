"""Verified non-executable segment cache. A missing or damaged entry is a cache miss."""
from pathlib import Path
import json,hashlib
import wave_files as wf

def location(args,curves,direct=None):
    bank=args[0]
    if len(args)==2:
        data=['full',[(Path(p).parent.name,sha,float(us)) for p,sha,us in args[1]]]
    else:
        _,options,targets,text=args
        data=['sites',float(options['drive']),targets,text]
    key=[1,bank.sha,bank.spec,data,curves]
    if direct is not None:key.append(['direct',direct])
    return wf.ROOT/'route_cache'/wf.digest(key)

class Cache:
    def __init__(self,root):
        self.root=root
        self.entries={}
        self.hits=0;self.loaded=set()
        try:
            doc=json.loads((root/'segments.json').read_text(encoding='utf8'))
            if doc['id']==root.name and isinstance(doc['entries'],dict):
                self.entries={k:v for k,v in doc['entries'].items()
                              if isinstance(v,dict) and isinstance(v.get('name'),str)}
        except (OSError,ValueError,TypeError,KeyError):pass
    def read(self,i,j,buf,channels):
        try:
            entry=self.entries[f'{i}-{j}']
            name=entry['name']
            if Path(name).name!=name or not name.endswith('.bin'):return None
            raw=memoryview(buf).cast('B')
            with (self.root/name).open('rb') as f:
                if f.readinto(raw)!=len(raw) or f.read(1):return None
            peaks=entry['peaks']
            if not isinstance(peaks,list) or len(peaks)!=len(channels):return None
            if not all(type(p) is int and 0<=p<=32767 for p in peaks):return None
            if hashlib.sha256(raw).hexdigest()!=entry['sha']:return None
            self.hits+=1;self.loaded.add(f'{i}-{j}')
            return dict(zip(channels,peaks))
        except (OSError,ValueError,KeyError,TypeError):return None
    def save(self,route,cancel):
        root=self.root
        root.mkdir(parents=True,exist_ok=True)
        entries={}
        paths={0:route.bank.first[0].wave_path}
        for seg in route.segments:
            if cancel():raise ValueError('已取消')
            if hasattr(seg,'static_path'):
                paths[seg.index]=seg.static_path
                continue
            role='go' if seg.src<seg.dst else 'back' if seg.src>seg.dst else 'hold'
            name=f'S{seg.index:02d}_{role}_{seg.buf.wave_crc:08X}.bin'
            key=f'{seg.src}-{seg.dst}'
            path=root/name
            digest=hashlib.sha256(seg.buf).hexdigest()
            peaks=list(seg.peaks.values()) if hasattr(seg,'peaks') else [seg.peak]
            entries[key]=dict(name=name,sha=digest,peaks=peaks)
            if not path.exists() or key not in self.loaded:wf.atomic(path,memoryview(seg.buf).cast('B'))
            paths[seg.index]=path
        wf.atomic(root/'segments.json',json.dumps(dict(id=root.name,entries=entries),indent=2).encode())
        route.files=paths
        route.cache=root
        route.hits=self.hits
        return route
