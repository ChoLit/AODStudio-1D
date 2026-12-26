"""Choose arrays by wave filename, frequency, and channel instead of a hashed folder."""
import json
import tkinter as tk
from tkinter import ttk,filedialog
import wave_files as wf

def entries(bank=False):
    for folder in wf.ROOT.glob('static_*'):
        try:
            desc=json.loads((folder/'static.json').read_text(encoding='utf-8-sig'))

            axes=desc['meta']['axes']
            details=[]
            for a in axes:
                if a['enabled']:
                    fs=[t[0]/1e6 for t in a['tones']]
                    details.append(f"CH{a['channel']} × {len(fs)}   {min(fs):.7g}–{max(fs):.7g}")
            banks=[]
            if bank:
                for p in folder.glob('*/bank.json'):
                    try:
                        spec=json.loads(p.read_text(encoding='utf8'))['spec']
                        if spec.get('format')=='compact-cal-v1':
                            banks.append((p,f"CH{spec['ch']} · {spec['steps'][1]*1e6/spec['rate']:g} µs · {p.parent.name[-6:]}"))
                    except (OSError,KeyError,TypeError,ValueError,ZeroDivisionError):continue
            for wave in folder.glob('*.bin'):
                if not wave.is_file():continue
                for p,note in banks or [(None,'待建库' if bank else folder.name[7:17])]:
                    yield wave.stat().st_mtime,(wave,p) if bank else wave,(wave.name,'     '.join(details),note)
        except (OSError,ValueError,IndexError,TypeError,KeyError,AttributeError):continue

def choose(parent,bank=False,title=None):
    dialog=tk.Toplevel(parent)
    dialog.title(title or ('选择初始静态阵列 A' if bank else '选择目标静态阵列'))
    dialog.transient(parent.winfo_toplevel())
    body=ttk.Frame(dialog,padding=10)
    body.pack(fill='both',expand=True)
    filtertext=tk.StringVar()
    ttk.Label(body,text='按名称、频率或编号筛选。双击一行选用。').pack(anchor='w')
    search=ttk.Entry(body,textvariable=filtertext)
    search.pack(fill='x',pady=5)
    frame=ttk.Frame(body)
    frame.pack(fill='both',expand=True)
    tree=ttk.Treeview(frame,columns=('file','tones','id'),show='headings',selectmode='browse',height=13)
    for k,title,width in [('file','波形文件',260),('tones','通道、点数与频段（MHz）',400),('id','移动库' if bank else '配置编号',180)]:
        tree.heading(k,text=title)
        tree.column(k,width=width)
    scroll=ttk.Scrollbar(frame,command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right',fill='y')
    tree.pack(fill='both',expand=True)
    data=sorted(entries(bank),key=lambda item:item[0],reverse=True)
    result=[]
    def render(*_):
        tree.delete(*tree.get_children())
        for i,(_,p,values) in enumerate(data):
            if filtertext.get().lower() in ' '.join(values).lower():tree.insert('','end',iid=str(i),values=values)
    def accept(*_):
        if tree.selection():
            result.append(data[int(tree.selection()[0])][1])
            dialog.destroy()
    def browse():
        path=filedialog.askopenfilename(parent=dialog,initialdir=wf.ROOT,filetypes=[('初始波形或移动库','*.bin static.json bank.json')] if bank else [('静态阵列','*.bin static.json')])
        if path:
            result.append(path)
            dialog.destroy()
    filtertext.trace_add('write',render)
    render()
    tree.bind('<Double-1>',accept)
    tree.bind('<Return>',accept)
    ttk.Button(body,text='浏览文件…',command=browse).pack(side='left',pady=6)
    ttk.Button(body,text='选用',command=accept).pack(side='right')
    ttk.Button(body,text='取消',command=dialog.destroy).pack(side='right',padx=4)
    if not data:ttk.Label(body,text='没有匹配项，请先生成静态数据'+('和重排列库' if bank else '')+'。').pack(side='left')
    dialog.grab_set()
    search.focus_set()
    parent.wait_window(dialog)
    return result[0] if result else None
