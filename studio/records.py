"""Per-run experiment archive. No network access."""
from datetime import datetime
import logging,zipfile,shutil,time,platform,sys,hashlib,json,csv
from auto25 import save_json,HOME,log,publish


def stamp():return datetime.now().astimezone().isoformat(timespec='milliseconds')


def begin(job):
    job.path.mkdir(parents=True,exist_ok=False)
    job.started=stamp()
    handler=logging.FileHandler(job.path/'session.log',encoding='utf8')
    handler.setFormatter(logging.Formatter('%(asctime)s.%(msecs)03d %(levelname)s %(message)s','%Y-%m-%d %H:%M:%S'))
    job.handler=handler
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.info('AOD Studio 1.21.0 live=%s OS=%s Python=%s options=%s',job.live,platform.platform(),sys.version,job.opt)
    if job.prior:save_json(job.path/'restore.json',job.prior)


def archive(job,state,error=None):
    summary=dict(program='AOD Studio 1.21.0',mode='live' if job.live else 'simulation',
        started=job.started,saved=stamp(),state=state,error=error,
        device_serial=getattr(job,'device_serial',None),device='M4i.6622-x8',
        camera=job.opt.get('camera_label','PCO'),bits=job.opt.get('bits',14),frames_per_measurement=3,
        centers_MHz=getattr(job,'centers',None),step_MHz=getattr(job,'step',None),
        field=getattr(job,'sizes',[]),termination=getattr(job,'reason',None),
        best_round=job.best[1] if job.best else None,best_rms_fraction=job.best[0] if job.best else None,
        source=job.opt['source'],background=job.opt.get('background','局部背景'),metric=job.opt.get('metric','方形积分'))
    if (job.path/'selected_field.json').is_file():
        summary['selected_field']=json.loads((job.path/'selected_field.json').read_text(encoding='utf8'))
    if (job.path/'crop_comparison.json').is_file():summary['crop']=json.loads((job.path/'crop_comparison.json').read_text(encoding='utf8'))
    if (job.path/'history.csv').is_file():
        with (job.path/'history.csv').open(encoding='utf-8-sig') as f:
            rows=list(csv.DictReader(f))
        if rows:
            summary['baseline']=rows[0]
            summary['best']=min(rows,key=lambda r:float(r['RMS_%']))
            summary['measurements']=len(rows)
    if not job.live:summary['camera']='synthetic'
    summary['code_sha256']={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in HOME.iterdir()
                            if p.suffix in ('.py','.dll') and p.is_file()}
    save_json(job.path/'summary.json',summary)
    dest=job.path.with_suffix('.zip')
    tmp=dest.with_suffix('.zip.part')
    job.handler.flush()
    with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED,compresslevel=1) as z:
        for p in sorted(job.path.rglob('*')):
            if job.stop.is_set() and job.live and job.player.running:job.player.stop()
            if p.is_file() and p.suffix!='.tmp':z.write(p,job.path.name+'/'+p.relative_to(job.path).as_posix())
    try:publish(tmp,dest)
    except PermissionError:
        dest=dest.with_name(f'{dest.stem}_final_{time.time_ns()}.zip')
        publish(tmp,dest)
        log.warning('Archive redirected to %s',dest)
    job.send('archive',dest)
    return dest
