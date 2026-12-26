"""Local interface for an explicitly enabled, already warm AOD session."""
import threading,time,uuid
from pathlib import Path
from scan_link import location,send,recv,fresh
from selection_compare import ALGORITHMS,MINIMUM,TOTAL
from scan_controls import ARMS,SWITCH,ALL_SITES,CENTER

class Endpoint:
    def __init__(self,session,stop):
        self.s=session
        self.stop=stop
        self.path=location(session.address)
        self.token=uuid.uuid4().hex
        self.job=None
        self.state='idle'
        self.reason=''
        self.cancel=threading.Event()
        self.seen=set()
        self.result=[]
        self.folder=''
        self.heartbeat=0

    def status(self):
        s=self.s
        send(self.path/'board.json',controls='ABCDE1',center_all=True,token=self.token,job=self.job,state=self.state,reason=self.reason,
             folder=self.folder,done=s.index if self.folder else 0,total=len(s.schedule) if self.folder else 0,
             initial=s.original.sha,spec=s.original.spec,drive=s.drive,ranges=s.original.first[2])
        self.heartbeat=time.monotonic()

    def check(self,plan):
        if not isinstance(plan,list) or not 1<=len(plan)<=100000:raise ValueError('无效扫描长度')
        for method,n,us,clear in plan:
            if method in ALL_SITES:
                spec=self.s.original.spec
                if n!=1 or clear!=0 or spec['steps'][0] or spec['steps'][2] or abs(us*spec['rate']/1e6-spec['period'])>1e-6:
                    raise ValueError('全装载对照限定一个完整静态周期、零渐关、零恢复、零附加清空等待，目标数占位为 1')
            elif method==CENTER and n!=1:raise ValueError('全装载居中目标数占位为 1')
            elif method in ARMS and n!=8:raise ValueError('对照组需选择 8 个原子')
            if method not in ALGORITHMS+ARMS+(CENTER,) or type(n)!=int or not 1<=n<=25:
                raise ValueError('算法或目标数无效')
            if not (1<=us<=40960 and 0<=clear<=40960-us):raise ValueError('时间范围无效')
        return plan

    def build(self):
        try:
            banks={}
            for us,clear in sorted({(u,c) for _,_,u,c in self.plan}):
                methods={m for m,n,u,c in self.plan if (u,c)==(us,clear)}
                loaded=self.s.libraries([us],clear,{MINIMUM if m in ARMS else TOTAL if m==CENTER else m for m in methods},lambda:self.stop.is_set() or self.cancel.is_set())
                bank=next(iter(loaded.values()))
                hold=bank.spec.get('clear_samples',0)*1e6/bank.spec['rate']
                if abs(next(iter(loaded))-us)>1e-7 or abs(hold-clear)>1e-7:
                    raise ValueError('移动与清空时间需对齐 32 个样本')
                if SWITCH in methods and sum(bank.spec['steps'])>bank.spec['period']:raise ValueError('B 组超过一个周期')
                banks[us,clear]=bank
            self.result.append(banks)
        except Exception as exc:self.result.append(exc)

    def start(self,cmd):
        s=self.s
        self.last=time.monotonic()
        self.job=cmd['job']
        self.seen.add(self.job)
        if s.pending or s.running.is_set() or s.failed:raise ValueError('板卡任务尚未结束或写盘失败')
        self.reason=self.folder=''
        self.cancel.clear()
        config=recv(self.path/('plan-'+self.job+'.json'))
        if config.get('token')!=self.token:raise ValueError('扫描计划不匹配')
        self.plan=self.check(config['schedule'])
        from scan_controls import EMPTY
        if any(m==EMPTY for m,_,_,_ in self.plan) and self.s.drive!=100:
            raise ValueError('空阱对照需要 100% 搬运振幅')
        self.age,self.timeout=config['age_ms'],config['timeout_ms']
        self.seed=config.get('seed')
        self.result=[]
        self.state='building'
        self.worker=threading.Thread(target=self.build,daemon=True)
        self.worker.start()

    def arm(self,cmd):
        camera=recv(self.path/'camera.json')
        if not fresh(camera) or camera.get('state')!='armed' or camera.get('job')!=self.job:
            raise ValueError('相机未就绪或任务号不匹配')
        root=Path(camera['root'])
        from atom_scan_stats import experiment
        if experiment(root)['expected_frames']!=len(self.plan)*3:raise ValueError('帧数与扫描计划不匹配')
        s=self.s
        s.automatic=True
        s.begin(root,[],[],1,self.age,self.timeout,self.banks,explicit=self.plan,seed=self.seed)
        self.folder=str(s.folder)
        self.state='arming'

    def step(self):
        cmd=recv(self.path/'control.json')
        valid=cmd.get('token')==self.token and fresh(cmd,10)
        job=cmd.get('job')
        if self.state in ('idle','error','done'):
            if (valid and cmd.get('action')=='prepare' and isinstance(job,str) and
                len(job)==32 and all(x in '0123456789abcdef' for x in job) and job not in self.seen):
                self.start(cmd)
            return
        if self.state=='stopping':
            if not self.worker.is_alive() and not self.s.pending:
                self.result=[]
                self.state='error'
            return
        if valid and job==self.job:self.last=time.monotonic()
        if self.cancel.is_set() or (valid and job==self.job and cmd['action']=='cancel'):
            raise ValueError('测量已取消')
        if time.monotonic()-self.last>10:raise ValueError('测量脚本失去应答')
        if self.state=='building' and self.result:
            result=self.result.pop()
            if isinstance(result,Exception):raise result
            self.banks=result
            self.state='prepared'
            self.s.message='初态保持 · 等待相机'
        if self.state=='prepared' and valid and job==self.job and cmd['action']=='arm':
            self.arm(cmd)
        if self.state in ('arming','ready'):
            s=self.s
            if s.failed:raise ValueError(s.message)
            if s.index==len(self.plan) and not s.pending:self.state='done'
            elif not s.running.is_set() and not s.pending:raise ValueError(s.message)
            elif s.low_seen:self.state='ready'

    def run(self):
        try:
            while not self.stop.is_set():
                previous=self.state
                try:
                    self.step()
                    if previous!=self.state or time.monotonic()-self.heartbeat>.5:self.status()
                except Exception as exc:
                    self.reason=str(exc)
                    self.cancel.set()
                    self.s.pause()
                    self.s.message='初态保持 · '+self.reason
                    self.state='stopping' if hasattr(self,'worker') else 'error'
                    self.status()
                self.stop.wait(.08)
        finally:
            self.cancel.set()
            self.s.running.clear()
            self.state='offline'
            self.status()
