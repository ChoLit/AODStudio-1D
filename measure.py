"""Standalone measurement controller. No driver handles or GUI automation."""
import argparse,json,math,random,sys,time,uuid,itertools
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'studio'))
from scan_link import Client,location,send,recv,fresh,Heartbeat
from selection_compare import ALGORITHMS
from atom_scan_stats import report

def plan(config):
    names=dict(zip(['first','minimum','total','keep','survive'],ALGORITHMS))
    from scan_controls import KEYS
    names.update(KEYS)
    keys={'methods','targets','move_us','clear_us','repeat','seed','age_ms','timeout_ms','mapping','offset'}
    if set(config)!=keys:raise ValueError('请核对配置字段 '+str(set(config)^keys))
    methods=[names[x] for x in config['methods']]
    ns=config['targets']
    if any(type(n)!=int or not 1<=n<=25 for n in ns):raise ValueError('目标数需为 1–25 的整数')
    times,holds=config['move_us'],config['clear_us']
    if any(type(x) not in (float,int) or not math.isfinite(x) or x<0 for x in times+holds) or not times or min(times)<1:
        raise ValueError('无效移动或清空时间')
    for key,limit in [('repeat',100000),('age_ms',5000),('timeout_ms',60000)]:
        if type(config[key])!=int or not 1<=config[key]<=limit:raise ValueError('配置超范围 '+key)
    axes=(methods,ns,times,holds)
    if any(not a or len(set(a))!=len(a) for a in axes):raise ValueError('参数列表为空或有重复项')
    if math.prod(map(len,axes))*config['repeat']>100000:raise ValueError('单次最多 100000 轮')
    if max(times)+max(holds)>40960:raise ValueError('移动加清空时间超限')
    rng=random.Random(config['seed'])
    block=list(itertools.product(*axes))
    schedule=[]
    for _ in range(config['repeat']):
        rng.shuffle(block)
        schedule.extend(block)
    return schedule

def measure(config,schedule,*,progress=None,cancel=None):
    address=(config['mapping'],config['offset'])
    path=location(address)
    board=recv(path/'board.json')
    if not fresh(board) or board.get('state') not in ('idle','done','error'):
        raise ValueError('请在工作台启动初态保温与脚本接口，并等待空闲')
    if not fresh(recv(path/'camera.json')):raise ValueError('请在 PyBSI 启用 AOD 自动联动')
    token=board['token']
    health=Heartbeat('AOD',token,8)
    job=uuid.uuid4().hex
    file=path/('plan-'+job+'.json')
    send(file,token=token,schedule=schedule,age_ms=config['age_ms'],timeout_ms=config['timeout_ms'],seed=config['seed'])
    def command(action):send(path/'control.json',action=action,job=job,token=token)
    action='prepare'
    camera=None
    last=0
    started=time.monotonic()
    seen=None
    complete=False
    try:
        while True:
            if cancel is not None and cancel.is_set():raise ValueError('操作员取消测量')
            now=time.monotonic()
            if now-last>.75:
                command(action)
                last=now
            state=health.read(path/'board.json')
            if not state:
                if camera:camera.poll()
                time.sleep(.1)
                continue
            if state.get('job')!=job:
                if seen is not None:raise ValueError('AOD 任务号变化，停止测量')
                if now-started>5:raise ValueError('工作台未接受本任务，请检查是否已有其他任务')
                time.sleep(.1)
                continue
            stage=state['state']
            if stage in ('error','stopping','offline'):raise ValueError(state.get('reason') or '工作台已停止')
            if stage=='prepared' and camera is None:
                camera=Client(address,len(schedule)*3,job=job)
            reply=camera.poll() if camera else {}
            if reply.get('state')=='armed' and action!='arm':
                action='arm'
                command(action)
            if reply.get('state')=='complete':
                if stage=='done':
                    folder=Path(state['folder'])
                    if folder.parent.resolve()!=Path(reply['root']).resolve():raise ValueError('结果目录与相机归档不符')
                    complete=True
                    print('保存完成',folder,flush=True)
                    (folder/'measurement.json').write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf8')
                    print(report(folder),flush=True)
                    return folder
                if not hasattr(camera,'finished_at'):camera.finished_at=now
                if now-camera.finished_at>3:raise ValueError('相机已结束，AOD 轮次未完成')
            if (stage,state['done'])!=seen:
                seen=stage,state['done']
                if progress:progress(stage,state['done'],len(schedule))
                message={'building':'正在准备波形库','prepared':'等待 PyBSI','arming':'等待 X0 低电平',
                         'ready':'双方已就绪，可以启动外部时序' if not state['done'] else '测量进行中',
                         'done':'等待 PyBSI 完成保存'}[stage]
                print(message,state['done'],'/',len(schedule),flush=True)
            time.sleep(.12)
    finally:
        if not complete:
            try:command('cancel')
            finally:
                if camera:camera.command('cancel')
        file.unlink(missing_ok=True)

def main():
    parser=argparse.ArgumentParser(description='AOD + PyBSI 外部时序测量')
    parser.add_argument('config',nargs='?',type=Path,default=HERE/'measurement.json')
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--run',action='store_true')
    group.add_argument('--report',type=Path)
    args=parser.parse_args()
    if args.report:
        print(report(args.report))
        return
    cfg=json.loads(args.config.read_text(encoding='utf-8-sig'))
    schedule=plan(cfg)
    print(f"{len(schedule)} 轮，PyBSI {3*len(schedule)} 帧。移动 {cfg['move_us']} µs，清空等待 {cfg['clear_us']} µs。",flush=True)
    if args.run:measure(cfg,schedule)
    else:print('计划预览，未连接程序。加 --run 执行。')

if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:sys.exit('测量已取消，请停止外部时序并核对初态输出')
    except Exception as exc:sys.exit('测量错误 · '+str(exc))
