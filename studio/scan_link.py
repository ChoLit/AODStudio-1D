"""Local single-camera handshake. No network, executable commands or remote save paths."""
import hashlib,json,os,time,uuid
from pathlib import Path

def location(address):
    key=hashlib.sha256(json.dumps(list(address),ensure_ascii=False).encode()).hexdigest()
    path=Path(os.environ['LOCALAPPDATA'])/'PyBSI_AOD'/'sync-v1'/key
    path.mkdir(parents=True,exist_ok=True)
    return path

def send(path,**msg):
    tmp=path.with_suffix('.'+uuid.uuid4().hex)
    try:
        tmp.write_text(json.dumps(dict(msg,stamp=time.time()),ensure_ascii=False),encoding='utf8')
        for attempt in range(4):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt==3:raise
                time.sleep(.005)
    finally:tmp.unlink(missing_ok=True)

def recv(path):
    try:
        data=json.loads(path.read_text(encoding='utf8'))
        return data if isinstance(data,dict) else {}
    except (FileNotFoundError,PermissionError,ValueError):return {}

def fresh(msg,seconds=5):
    stamp=msg.get('stamp')
    return type(stamp) in (float,int) and abs(time.time()-stamp)<seconds



class Heartbeat:
    """Only a fresh, correctly identified publication renews the lease."""
    def __init__(self,label,token,limit):
        self.label=label
        self.token=token
        self.limit=limit
        self.deadline=time.monotonic()+limit
        self.missed=0
    def read(self,path):
        msg=recv(path)
        now=time.monotonic()
        if not msg:
            self.missed+=1
            if self.missed==1:print(self.label+' 状态暂不可读，等待新心跳',flush=True)
            if now>=self.deadline:
                raise ValueError(f'{self.label} 状态文件连续不可读，超过心跳期限 {self.limit}s，{path.name}')
            return {}
        if msg.get('token')!=self.token:raise ValueError(self.label+' 会话标识变化，已停止')
        if not fresh(msg,self.limit):
            raise ValueError(f'{self.label} 心跳过期或系统时钟变化，限制 {self.limit}s')
        self.deadline=now+self.limit-abs(time.time()-msg['stamp'])
        if self.missed:
            print(f'{self.label} 心跳恢复，跳过 {self.missed} 次读取',flush=True)
            self.missed=0
        return msg

class Client:
    def __init__(self,address,frames,*,job=None):
        self.path=location(address)
        m=recv(self.path/'camera.json')
        if not fresh(m) or m.get('state') not in ('idle','complete','error'):
            raise ValueError('请在同机 PyBSI 开启 AOD 自动联动，检查共享地址及相机空闲状态')
        self.frames=frames
        self.token=m['token']
        self.health=Heartbeat('PyBSI',self.token,12)
        self.job=job or uuid.uuid4().hex
        self.started=time.monotonic()
        self.last=0
        self.command('prepare')
    def command(self,action):
        send(self.path/'aod.json',action=action,token=self.token,job=self.job,frames=self.frames)
        self.last=time.monotonic()
    def poll(self):
        m=self.health.read(self.path/'camera.json')
        if time.monotonic()-self.last>.8:self.command('prepare')
        if not m:return {}
        if m.get('job')!=self.job or m.get('state')=='starting':
            if time.monotonic()-self.started>30:raise ValueError('等待相机启动超时')
            return {}
        if m['state'] not in ('armed','complete'):raise ValueError(m.get('reason') or '相机已停止')
        return m
