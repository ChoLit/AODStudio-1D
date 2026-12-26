"""HB5: persistent parameter-only queue. Run with Python 3.13+."""
import argparse, base64, json, socket, sqlite3, threading, time, uuid
from pathlib import Path
import lan_measure as lan
from scan_controls import ARMS, ALL_SITES, EMPTY, CENTER
from scan_link import recv, fresh

HOME = Path(__file__).resolve().parent
FILES = lan.FILES + ('lan_plan.json',)
FINISHED = ('complete','error','cancelled','interrupted')


def validate(config, address):
    if not isinstance(config,dict) or len(json.dumps(config,ensure_ascii=False).encode()) > 100000:
        raise ValueError('计划格式或大小无效')
    for block in config.get('blocks',[config]):
        if (block['mapping'],block['offset']) != address or type(block['offset']) != int:
            raise ValueError('共享地址与实验端不一致')
        if not all(type(block[k]) == list for k in ('methods','targets','move_us','clear_us')):
            raise ValueError('请用参数列表')
    cfg, plan = lan.schedule_of(config)
    for m,n,u,c in plan:
        if m in ALL_SITES:
            if n != 1 or c != 0:raise ValueError('EFG 使用 targets=[1] 占位、clear_us=[0]')
        elif m==CENTER and n!=1:raise ValueError('全装载居中使用 targets=[1] 占位')
        elif m in ARMS and n != 8:raise ValueError('ABCD 目标数须为 8')
    return cfg, plan


def identifier(value):
    if not isinstance(value,str) or uuid.UUID(value).hex != value:
        raise ValueError('需要完整任务号')
    return value


class Queue:
    # lan.serve dispatches requests serially. Only the measurement worker runs concurrently.
    def __init__(self, cfg, database):
        self.local = cfg
        self.service = lan.Service(cfg)
        self.db = sqlite3.connect(database,check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                job TEXT PRIMARY KEY, config TEXT, state TEXT, total INTEGER,
                done INTEGER DEFAULT 0, reason TEXT DEFAULT '', folder TEXT, created INTEGER)""")
            self.db.execute("UPDATE jobs SET state='interrupted', reason='服务中断，请核对时序后新建任务' WHERE state='running'")
        self.active = None

    def refresh(self):
        s = self.service
        if self.active and not s.worker.is_alive():
            with self.db:
                self.db.execute('UPDATE jobs SET state=?,done=?,reason=?,folder=? WHERE job=?',
                    (s.state if s.state in FINISHED else 'interrupted',s.count,s.reason[:500],
                     str(s.folder.resolve()) if s.folder else None,self.active))
            self.active = None

    def close(self):
        if self.active:
            self.service.cancel.set()
            self.service.worker.join()
            self.refresh()
        self.db.close()

    def row(self, job):
        item = self.db.execute('SELECT * FROM jobs WHERE job=?',(identifier(job),)).fetchone()
        if not item:raise ValueError('找不到任务')
        return item

    def info(self, row):
        result = {k:row[k] for k in ('job','state','total','done','created','reason')}
        if row['job']==self.active:
            with self.service.lock:
                result.update(state=self.service.state,done=self.service.count,reason=self.service.reason[:500])
        return result

    def start(self, row):
        if self.active or row['state']!='queued':raise ValueError('已有任务在执行或该任务不在队列中')
        s = lan.Service(self.local)
        config = json.loads(row['config'])
        cfg,plan = validate(config,s.address)
        b = recv(s.path/'board.json')
        cam = recv(s.path/'camera.json')
        if not fresh(b) or b.get('state') not in ('idle','done','error') or b.get('controls')!='ABCDE1':
            raise ValueError('请核对 EFG 工作台、保温、脚本接口和空闲状态')
        if not fresh(cam) or cam.get('state') not in ('idle','complete','error'):
            raise ValueError('请检查 PyBSI 自动联动和空闲状态')
        if any(m==CENTER for m,_,_,_ in plan) and not b.get('center_all'):
            raise ValueError('请安装全装载居中工作台补丁')
        spec = b['spec']
        rate = spec['rate']
        g,_,r = spec['steps']
        for m,_,u,c in set(plan):
            if any(abs(x*rate/32e6-round(x*rate/32e6))>1e-7 for x in (u,c)) or u+c+(g+r)*1e6/rate>40960:
                raise ValueError('时间未对齐 32 样本或总时长超限')
            if m in ALL_SITES and (g or r or abs(u*rate/1e6-spec['period'])>1e-6):
                raise ValueError('EFG 需要一个完整静态周期、零渐关和零恢复')
            if m==EMPTY and b.get('drive')!=100:raise ValueError('仅关空阱需要 100% 搬运振幅')
        s.job = row['job']
        s.total = len(plan)
        s.state = 'starting'
        s.worker = threading.Thread(target=s.run,args=(cfg,plan,config))
        with self.db:
            self.db.execute("UPDATE jobs SET state='running' WHERE job=?",(s.job,))
        self.service,self.active = s,s.job
        try:s.worker.start()
        except Exception:
            s.state='error'
            s.reason='线程启动失败'
            self.refresh()
            raise

    def api(self,msg):
        self.refresh()
        action = msg['action']
        job = msg.get('job')
        if action=='list':
            offset=msg.get('offset',0)
            if type(offset)!=int or offset<0:raise ValueError('偏移无效')
            rows=self.db.execute('SELECT * FROM jobs ORDER BY rowid DESC LIMIT 50 OFFSET ?',(offset,))
            return dict(active=self.active,jobs=[self.info(r) for r in rows])
        if action=='enqueue':
            job=identifier(job)
            config=msg['config']
            _,plan=validate(config,self.service.address)
            encoded=json.dumps(config,sort_keys=True,ensure_ascii=False,allow_nan=False)
            existing=self.db.execute('SELECT config FROM jobs WHERE job=?',(job,)).fetchone()
            if existing:
                if existing[0]!=encoded:raise ValueError('任务号已用于不同计划')
            else:
                if self.db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]>=100:
                    raise ValueError('等待队列已满')
                with self.db:
                    self.db.execute("INSERT INTO jobs(job,config,state,total,created) VALUES(?,?,'queued',?,?)",
                                    (job,encoded,len(plan),int(time.time())))
            return self.info(self.row(job))
        if action=='status':
            out=self.service.api(dict(action='status'))
            out.update(version='HB5.1',center_all=recv(self.service.path/'board.json').get('center_all',False),mapping=self.service.address,active=self.active)
            if job or self.active:out.update(self.info(self.row(job or self.active)))
            else:out.update(job=None,state='idle',done=0,total=0,reason='')
            return out
        row=self.row(job)
        if action=='plan':return dict(config=json.loads(row['config']))
        if action=='start':
            if msg.get('timing_stopped') is not True:raise ValueError('先停时序、保持 X0 低并确认下轮从 F1 开始')
            self.start(row)
        elif action=='cancel':
            if self.active==job:self.service.api(dict(action='cancel',job=job))
            elif row['state']=='queued':
                with self.db:self.db.execute("UPDATE jobs SET state='cancelled' WHERE job=?",(job,))
            else:raise ValueError('任务已结束')
        elif action=='fetch':
            if row['state']!='complete' or msg['name'] not in FILES:raise ValueError('结果不可用')
            pos=msg['offset']
            if type(pos)!=int or pos<0:raise ValueError('偏移无效')
            root=Path(row['folder'])
            path=root/msg['name']
            if path.resolve().parent!=root or path.is_symlink():raise ValueError('结果路径异常')
            with path.open('rb') as f:
                f.seek(pos)
                return dict(data=base64.b64encode(f.read(131072)).decode())
        else:raise ValueError('不支持的操作')
        return self.info(self.row(job))


def main():
    parser=argparse.ArgumentParser(description='HB5 远程测量队列')
    parser.add_argument('action',choices='serve preview enqueue list plan status start watch cancel fetch'.split())
    parser.add_argument('--key',type=Path,default=HOME.parent/'pairing.key')
    parser.add_argument('--host',default=lan.HOST)
    parser.add_argument('--plan',type=Path,default=HOME/'measurement.json')
    parser.add_argument('--job')
    parser.add_argument('--offset',type=int,default=0)
    parser.add_argument('--timing-stopped',action='store_true')
    parser.add_argument('--out',type=Path,default=HOME/'results')
    args=parser.parse_args()
    action=args.action
    if action in ('serve','preview','enqueue'):
        config=json.loads(args.plan.read_text('utf-8-sig'))
        cfg,plan=lan.schedule_of(config)
        if action=='preview':
            validate(config,(cfg['mapping'],cfg['offset']))
            print(len(plan),'轮',3*len(plan),'帧',cfg['mapping'],cfg['offset'])
            return
    ctx=lan.context(args.key.read_bytes(),action=='serve')
    if action=='serve':
        with socket.socket() as sock:
            if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            sock.bind((args.host,lan.PORT))
            sock.listen(6)
            queue=Queue(cfg,HOME/'tasks.sqlite3')
            print('HB5.1',args.host,lan.PORT,queue.service.address,'常驻服务已启动，入队后需单独放行',flush=True)
            try:lan.serve(sock,ctx,queue,threading.Event())
            except KeyboardInterrupt:pass
            finally:queue.close()
        return
    def call(op,**kw):return lan.request(args.host,lan.PORT,ctx,action=op,**kw)
    job=args.job
    if action=='enqueue':
        job=identifier(job or uuid.uuid4().hex)
        print('任务号',job,'连接中断时请用同一任务号重试',flush=True)
        reply=call(action,job=job,config=config)
    elif action=='list':reply=call(action,offset=args.offset)
    elif action=='status':reply=call(action,job=job)
    else:
        identifier(job)
        if action=='fetch':
            dest=args.out/job
            dest.mkdir(parents=True,exist_ok=True)
            for name in FILES:
                tmp=dest/(name+'.part')
                with tmp.open('wb') as f:
                    while True:
                        chunk=base64.b64decode(call('fetch',job=job,name=name,offset=f.tell())['data'],validate=True)
                        if not chunk:break
                        f.write(chunk)
                tmp.replace(dest/name)
            print(dest)
            return
        if action=='start':reply=call(action,job=job,timing_stopped=args.timing_stopped)
        elif action=='watch':
            notified=False
            while True:
                reply=call('status',job=job)
                if reply['state'] in FINISHED:break
                print(reply['state'],reply['done'],'/',reply['total'],reply['board'],reply['camera'],flush=True)
                if (not notified and reply['active']==job and reply['state']=='ready' and reply['done']==0
                        and reply['board']=='ready' and reply['camera']=='armed'):
                    print('本批已就绪，若尚未开时序，可从 F1 启动一次。',flush=True)
                    notified=True
                time.sleep(2)
        else:reply=call(action,job=job)
    print(json.dumps(reply,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
