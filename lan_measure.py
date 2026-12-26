"""Standalone LAN measurement controller, Python >=3.13 with OpenSSL PSK."""
import argparse,base64,json,os,secrets,socket,ssl,struct,sys,threading,time,uuid
from pathlib import Path
import measure
from scan_link import location,recv,fresh

HOST='127.0.0.1'
PORT=48631
HOME=Path(__file__).resolve().parent
KEY=HOME/'pairing.key'
FILES=('summary.csv','by_load.csv','detail.csv','measurement.json','scan.json','shots.jsonl')
LIMIT=256*1024

def context(key,server):
    if len(key)!=32 or not getattr(ssl,'HAS_PSK',False):
        raise ValueError('需要支持 TLS-PSK 的 Python 3.13+ 和 32 字节配对文件')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version=ctx.maximum_version=ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers('DHE-PSK-AES256-GCM-SHA384:PSK-AES256-GCM-SHA384')
    ctx.options|=ssl.OP_NO_TICKET
    if server:ctx.set_psk_server_callback(lambda name:key if name=='aod-v1' else b'')
    else:
        ctx.check_hostname=False
        ctx.verify_mode=ssl.CERT_NONE
        ctx.set_psk_client_callback(lambda hint:('aod-v1',key))
    return ctx

def put(conn,data):
    buf=json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
    conn.sendall(struct.pack('!I',len(buf))+buf)

def get(conn,limit):
    def take(n):
        data=bytearray()
        while len(data)<n:
            chunk=conn.recv(min(65536,n-len(data)))
            if not chunk:raise ConnectionError('连接中断')
            data.extend(chunk)
        return data
    size=struct.unpack('!I',take(4))[0]
    if size>limit:raise ValueError('请求过长')
    return json.loads(take(size))

def schedule_of(config):
    blocks=config.get('blocks',[config])
    if 'blocks' in config and set(config)!={'blocks'}:raise ValueError('多段计划仅使用 blocks 字段')
    if not isinstance(blocks,list) or not 1<=len(blocks)<=100:raise ValueError('须有 1–100 段')
    cfg=blocks[0]
    plan=[]
    for block in blocks:
        for k in ('mapping','offset','age_ms','timeout_ms'):
            if block[k]!=cfg[k]:raise ValueError('各段的共享地址和超时须一致')
        if type(block['seed'])!=int:raise ValueError('seed 必须为整数')
        plan.extend(measure.plan(block))
        if len(plan)>100000:raise ValueError('总轮数超过 100000')
    if len({(u,c) for _,_,u,c in plan})>128:raise ValueError('一次最多 128 种波形时长组合')
    return cfg,plan

class Service:
    def __init__(self,local):
        self.address=(local['mapping'],local['offset'])
        self.path=location(self.address)
        self.state='idle'
        self.job=None
        self.used=False
        self.cancel=threading.Event()
        self.folder=None
        self.count=self.total=0
        self.reason=''
        self.lock=threading.RLock()
        self.worker=None

    def progress(self,stage,n,total):
        with self.lock:
            self.count=n
            if not self.cancel.is_set():self.state=stage

    def run(self,cfg,plan,config):
        try:
            folder=measure.measure(cfg,plan,progress=self.progress,cancel=self.cancel)
            (folder/'lan_plan.json').write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf8')
            with self.lock:
                self.folder=folder
                self.state='complete'
                self.count=self.total
        except Exception as exc:
            with self.lock:
                self.reason=str(exc)
                self.state='cancelled' if self.cancel.is_set() else 'error'
            print(self.state,self.reason,flush=True)

    def api(self,msg):
        with self.lock:
            action=msg['action']
            if action=='submit':
                if self.used:raise ValueError('本次授权已使用。先停止外部时序，核对 F1 后重新启动服务。')
                cfg,plan=schedule_of(msg['config'])
                if (cfg['mapping'],cfg['offset'])!=self.address:raise ValueError('共享地址须与实验端一致')
                board=recv(self.path/'board.json')
                cam=recv(self.path/'camera.json')
                if not all(fresh(m) and m.get('state') in ('idle','done','complete') for m in [board,cam]):
                    raise ValueError('请先开启 AOD 保温和 PyBSI 自动联动，确认两端空闲')
                if any(m=='E 仅关闭空阱' for m,_,_,_ in plan) and (board.get('controls')!='ABCDE1' or board.get('drive')!=100):
                    raise ValueError('仅关空阱需 ABCDE1 工作台和 100% 搬运振幅')
                rate=board['spec']['rate']
                g,_,r=board['spec']['steps']
                for u,c in {(u,c) for _,_,u,c in plan}:
                    if any(abs(x*rate/32e6-round(x*rate/32e6))>1e-7 for x in (u,c)) or u+c+(g+r)*1e6/rate>40960:
                        raise ValueError('时间未对齐 32 样本或总时长超限')
                self.used=True
                self.job=uuid.uuid4().hex
                self.total=len(plan)
                self.state='starting'
                self.worker=threading.Thread(target=self.run,args=(cfg,plan,msg['config']))
                self.worker.start()
            elif action=='cancel':
                if not self.job or self.job!=msg.get('job'):raise ValueError('请核对待取消的任务号')
                if self.state not in ('complete','error','cancelled'):
                    self.cancel.set()
                    self.state='cancelling'
            elif action=='fetch':
                if not self.folder or self.job!=msg.get('job'):raise ValueError('当前任务没有已完成的结果')
                name=msg['name']
                if name not in FILES+('lan_plan.json',):raise ValueError('不支持的结果项')
                pos=msg['offset']
                if type(pos)!=int or pos<0:raise ValueError('偏移无效')
                with (self.folder/name).open('rb') as f:
                    f.seek(pos)
                    return {'data':base64.b64encode(f.read(131072)).decode()}
            elif action!='status':raise ValueError('不支持的操作')
            def online(name):
                status=recv(self.path/name)
                return status.get('state') if fresh(status) else 'offline'
            board=recv(self.path/'board.json')
            return dict(mapping=self.address,board_reason=board.get('reason'),initial=board.get('initial'),spec=board.get('spec'),drive=board.get('drive'),ranges=board.get('ranges'),version='HB4',controls=recv(self.path/'board.json').get('controls'),state=self.state,job=self.job,done=self.count,total=self.total,reason=self.reason,
                        board=online('board.json'),camera=online('camera.json'))

def serve(sock,ctx,service,stop):
    sock.settimeout(.4)
    while not stop.is_set():
        if hasattr(service,'refresh'):service.refresh()
        try:conn,_=sock.accept()
        except TimeoutError:continue
        try:
            with conn:
                conn.settimeout(4)
                with ctx.wrap_socket(conn,server_side=True) as stream:
                    try:reply=service.api(get(stream,LIMIT))
                    except Exception as exc:reply={'error':str(exc)}
                    put(stream,reply)
        except OSError:continue

def request(host,port,ctx,**msg):
    with socket.create_connection((host,port),timeout=6) as sock:
        with ctx.wrap_socket(sock) as stream:
            put(stream,msg)
            reply=get(stream,LIMIT)
            if 'error' in reply:raise ValueError(reply['error'])
            return reply

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['serve','status','submit','watch','fetch','cancel','preview'])
    parser.add_argument('--plan',type=Path,default=HOME/'measurement.json')
    parser.add_argument('--job')
    parser.add_argument('--host',default=HOST)
    args=parser.parse_args()
    if args.action in ('preview','submit','serve'):
        config=json.loads(args.plan.read_text(encoding='utf-8-sig'))
        cfg,plan=schedule_of(config)
        if args.action!='serve':print(f'{len(plan)} 轮，{3*len(plan)} 帧')
        if args.action=='preview':return
    if args.action=='serve':
        if not KEY.exists():
            with KEY.open('xb') as f:f.write(secrets.token_bytes(32))
            print('已创建 pairing.key。请通过可信方式只复制到控制端同目录，不要上传。')
        service=Service(cfg)
        ctx=context(KEY.read_bytes(),True)
        with socket.socket() as sock:
            sock.bind((args.host,PORT))
            sock.listen(6)
            print(f'实验端 {args.host} TCP {PORT}，仅接受一批测量。请保持外部时序停止，直到双方就绪。',flush=True)
            try:serve(sock,ctx,service,threading.Event())
            except KeyboardInterrupt:
                service.cancel.set()
                if service.worker:service.worker.join()
        return
    ctx=context(KEY.read_bytes(),False)
    def call(action,**kw):return request(args.host,PORT,ctx,action=action,**kw)
    if args.action=='fetch':
        if not args.job or uuid.UUID(args.job).hex!=args.job:raise ValueError('请指定 --job 和完整任务号')
        dest=HOME/'results'/args.job
        dest.mkdir(parents=True,exist_ok=True)
        for name in FILES+('lan_plan.json',):
            tmp=dest/(name+'.part')
            with tmp.open('wb') as f:
                while True:
                    data=base64.b64decode(call('fetch',job=args.job,name=name,offset=f.tell())['data'])
                    if not data:break
                    f.write(data)
            tmp.replace(dest/name)
        print(dest)
        return
    if args.action=='cancel':
        print(call('cancel',job=args.job))
        return
    reply=call('submit',config=config) if args.action=='submit' else call('status')
    while True:
        print(json.dumps(reply,ensure_ascii=False),flush=True)
        if reply['state']=='ready' and reply['done']==0 and reply['camera']=='armed' and reply['board']=='ready':
            print('双方已就绪。若外部时序尚未启动，现在可从 F1 启动一次。',flush=True)
        if args.action=='status' or reply['state'] in ('complete','error','cancelled','idle'):break
        time.sleep(2)
        reply=call('status')

if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:print('已退出查看。远程任务仍由实验电脑执行。')
    except Exception as exc:sys.exit(str(exc))
