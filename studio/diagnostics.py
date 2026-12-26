"""Local per-session logs. No telemetry and no binary waveform dumps."""
import logging, sys, platform, os, tempfile, time, faulthandler
from pathlib import Path
from datetime import datetime

log=logging.getLogger('AODStudio')
def begin():
    name=('mock' if '--test' in sys.argv else 'awg')+datetime.now().strftime('_%Y%m%d_%H%M%S_')+str(os.getpid())+'.log'
    for directory in [Path(__file__).parent/'logs',
                      Path(os.environ.get('LOCALAPPDATA',tempfile.gettempdir()))/'AODStudio'/'logs',
                      Path(tempfile.gettempdir())/'AODStudio'/'logs']:
        try:
            directory.mkdir(parents=True,exist_ok=True)
            handler=logging.FileHandler(directory/name,encoding='utf-8')
            break
        except OSError:
            continue
    else:
        raise OSError('不能创建测试日志，请检查目录写权限')
    handler.setFormatter(logging.Formatter('%(asctime)s.%(msecs)03d %(levelname)s %(message)s','%Y-%m-%d %H:%M:%S'))
    log.addHandler(handler);log.setLevel(logging.INFO)
    faulthandler.enable(handler.stream)
    def crash(*exc):
        log.error('Unhandled exception',exc_info=exc)
        sys.__excepthook__(*exc)
    sys.excepthook=crash
    log.info('START studio 1.21.0 mode=%s Python=%s OS=%s timezone=%s',
             'MOCK' if '--test' in sys.argv else 'NORMAL',sys.version.split()[0],platform.platform(),time.strftime('%z'))
    return directory/name

