"""Machine-local DLL locations. Project files never control executable paths."""
import ctypes as c
import os,json,threading,tempfile
from pathlib import Path
from tkinter import ttk,filedialog,messagebox
import tkinter as tk
from diagnostics import log

HOME=Path(__file__).resolve().parent
CACHE=Path(os.getenv('LOCALAPPDATA',str(Path.home())))/'AODStudio'/'program.json'
PCO='SC2_Cam.dll'
AWG='spcm_win64.dll'
SYMBOLS={
    PCO:('PCO_OpenCamera','PCO_CloseCamera','PCO_GetSizes','PCO_ArmCamera'),
    AWG:('spcm_hOpen','spcm_vClose','spcm_dwGetParam_i32','spcm_dwSetParam_i32','spcm_dwSetParam_i64','spcm_dwGetErrorInfo_i32','spcm_dwDefTransfer_i64'),
    'signal16.dll':('synth','multitone','spectrum','multitone_stats_version'),
    'phase16.dll':('phase_search',),
    'fast.dll':('mean16','locate','accumulate14','candidates','preview'),
    'camera_view.dll':('render_camera','collect_max')}
_lock=threading.RLock()
_loaded={}
_errors={}

def paths():
    try:
        raw=json.loads(CACHE.read_text(encoding='utf-8-sig'))['dll']
        return {k:v for k,v in raw.items() if k in SYMBOLS and isinstance(v,str) and Path(v).is_absolute() and Path(v).name.lower()==k.lower()}
    except (OSError,ValueError,KeyError,TypeError,AttributeError):return {}

def remember(name,path):
    with _lock:
        saved=paths()
        if saved.get(name)==str(path):return
        saved[name]=str(path)
        save_section('dll',saved)
        log.info('DLL saved %s = %s',name,path)

def load_program():
    try:
        data=json.loads(CACHE.read_text(encoding='utf-8-sig'))
        if isinstance(data,dict):return data
    except (OSError,ValueError):pass
    return {}

def save_section(key,value):
    with _lock:
        data=load_program()
        data[key]=value
        CACHE.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf8',dir=CACHE.parent,delete=False) as f:
            json.dump(data,f,ensure_ascii=False,indent=2)
        os.replace(f.name,CACHE)

def candidates(name):
    saved=paths().get(name)
    if saved:yield Path(saved)
    if name in (PCO,AWG):
        if name==PCO:
            try:
                old=json.loads(CACHE.with_name('camera.json').read_text(encoding='utf-8-sig')).get('dll')
                if old and Path(old).is_absolute() and Path(old).name.lower()==name.lower():yield Path(old)
            except (OSError,ValueError,AttributeError,TypeError):pass
        yield Path(os.environ['SystemRoot'])/'System32'/name
    yield HOME/name
    yield HOME/'dll'/name
    yield HOME/'bin'/name
    if name not in (PCO,AWG):return
    for d in os.get_exec_path():
        if Path(d).is_absolute():yield Path(d)/name
    vendor=('PCO*','Excelitas*') if name==PCO else ('Spectrum*',)
    for var in ('ProgramW6432','ProgramFiles','ProgramFiles(x86)'):
        if not os.getenv(var):continue
        for pattern in vendor:
            for base in Path(os.environ[var]).glob(pattern):
                if base.is_dir():yield from base.rglob(name)

def _load(name,path):
    lib=(c.WinDLL if name in (PCO,AWG) else c.CDLL)(str(path))
    for symbol in SYMBOLS[name]:getattr(lib,symbol)
    return lib

def resolve(name):
    with _lock:
        if name in _loaded:return _loaded[name][0]
    seen=set()
    error='未找到文件'
    for path in candidates(name):
        if path in seen:continue
        seen.add(path)
        try:
            if not path.is_file():continue
        except OSError:continue
        try:lib=_load(name,path)
        except (OSError,AttributeError) as exc:
            error=f'{path}  {exc}'
            log.warning('DLL unavailable %s',error)
            continue
        return register(name,path,lib)
    # Windows may also resolve an SDK on its own registered DLL search path.
    if name in (PCO,AWG):
        try:
            lib=_load(name,name)
            if isinstance(lib._handle,int):
                buf=c.create_unicode_buffer(32768)
                if c.windll.kernel32.GetModuleFileNameW(c.c_void_p(lib._handle),buf,len(buf)):
                    return register(name,Path(buf.value),lib)
            return lib
        except (OSError,AttributeError) as exc:
            if not seen or error=='未找到文件':error=str(exc)
    _errors[name]=error
    raise ValueError(f'{name} 不可用，请在程序设置中定位 64 位文件。{error}')

def register(name,path,lib):
    with _lock:
        _loaded[name]=(lib,path)
        _errors.pop(name,None)
        try:remember(name,path)
        except OSError as exc:
            log.exception('DLL path not saved')
            _errors[name]='本次可用，保存失败 '+str(exc)
    return lib

def choose(name,parent):
    filename=filedialog.askopenfilename(parent=parent,title=f'请选择 64 位 {name}',filetypes=[(name,name)])
    if not filename:return None
    path=Path(filename)
    try:
        if path.name.lower()!=name.lower() or not path.is_file():raise ValueError('文件名应为 '+name)
        lib=_load(name,path)
        if name in _loaded and path!=_loaded[name][1]:
            remember(name,path)
            _errors[name]='重启后生效'
            return _loaded[name][0]
        return register(name,path,lib)
    except (ValueError,OSError,AttributeError) as exc:
        messagebox.showerror('无法加载，请检查位数、版本及配套依赖',str(exc),parent=parent)
        return None

def settings(parent):
    top=tk.Toplevel(parent)
    top.title('程序设置')
    top.transient(parent)
    top.grab_set()
    f=ttk.Frame(top,padding=12)
    f.pack(fill='both',expand=True)
    f.columnconfigure(1,weight=1)
    ttk.Label(f,text='本机 DLL 路径 · 成功加载后自动保存。替换已加载的文件需重启程序。').grid(row=0,columnspan=5,sticky='w',pady=6)
    def row(i,name):
        text=tk.StringVar()
        status=tk.StringVar()
        def refresh():
            text.set(paths().get(name,str(_loaded[name][1]) if name in _loaded else ''))
            recorded='已记录' if text.get() and Path(text.get()).is_file() else '路径失效' if text.get() else '使用时搜索'
            status.set(_errors.get(name,'已加载' if name in _loaded else recorded)[:18])
        def search():
            try:resolve(name)
            except ValueError as exc:messagebox.showwarning('自动搜索失败',str(exc),parent=top)
            refresh()
        def select():
            choose(name,top)
            refresh()
        ttk.Label(f,text=name).grid(row=i,column=0,sticky='w')
        ttk.Entry(f,textvariable=text,width=62,state='readonly').grid(row=i,column=1,sticky='ew',padx=6,pady=4)
        ttk.Label(f,textvariable=status).grid(row=i,column=2,sticky='w')
        ttk.Button(f,text='自动搜索',command=search).grid(row=i,column=3,padx=4)
        ttk.Button(f,text='定位…',command=select).grid(row=i,column=4)
        refresh()
    for i,name in enumerate(SYMBOLS,1):row(i,name)
    ttk.Label(f,text='Basler 使用 pylon 和 pypylon。程序设置仅保存在本机，不随实验配置导出。').grid(row=8,columnspan=4,sticky='w',pady=8)
    ttk.Button(f,text='关闭',command=top.destroy).grid(row=8,column=4)
    return top

class Native:
    """Bind existing ctypes signatures on first use rather than during GUI import."""
    def __init__(self,name):self.name=name
    def __getattr__(self,key):
        if key not in SYMBOLS[self.name]:raise AttributeError(key)
        def call(*args):
            fn=getattr(resolve(self.name),key)
            fn.argtypes=call.argtypes
            fn.restype=call.restype
            setattr(self,key,fn)
            return fn(*args)
        call.restype=c.c_int
        setattr(self,key,call)
        return call
