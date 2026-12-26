"""Frequency-only editing, independent of the amplitude and phase columns."""
import re
import tkinter as tk
from tkinter import ttk

MODES=('直接频率列表 MHz','首频 + 相邻间隔 Hz','首频 + 旧版间隔单位','首频 + 当前循环步数')
def frequencies(mode,first,text,denominator=1024):
    numbers=[float(x) for x in re.split(r'[,，;；\s]+',text.strip()) if x]
    if mode==MODES[0]:out=numbers
    else:
        if mode==MODES[3] and any(not x.is_integer() for x in numbers):raise ValueError('当前循环步数须为整数')
        scale=1e-6 if mode==MODES[1] else 1/(denominator if mode==MODES[3] else 1024)
        out=[float(first)]
        for delta in numbers:out.append(out[-1]+delta*scale)
    if not 1<=len(out)<=128 or not all(0<v<=200 for v in out):
        raise ValueError('频点数应为 1–128，频率应在 (0,200] MHz。')
    return out

def dialog(editor):
    top=tk.Toplevel(editor)
    top.title(f'CH{editor.index} 非均匀频率')
    top.transient(editor.winfo_toplevel());top.grab_set()
    panel=ttk.Frame(top,padding=12);panel.pack(fill='both',expand=True)
    mode=tk.StringVar(value=MODES[0])
    first=tk.StringVar(value=editor.raw()[0][0])
    bar=ttk.Frame(panel);bar.pack(fill='x')
    ttk.Combobox(bar,textvariable=mode,values=MODES,width=24,state='readonly').pack(side='left')
    ttk.Label(bar,text='    首频 MHz  ').pack(side='left')
    entry=ttk.Entry(bar,textvariable=first,width=18);entry.pack(side='left')
    ttk.Label(panel,text='直接输入 N 个频率，或首频与 N−1 个间隔。可用逗号、空格或换行分隔。').pack(anchor='w',pady=4)
    ttk.Label(panel,text=f'当前循环每步 1/{editor.denominator} MHz，旧版单位固定为 1/1024 MHz。支持正负间隔。').pack(anchor='w')
    box=tk.Text(panel,width=67,height=9,wrap='word',font=('Consolas',11));box.pack(fill='both',expand=True,pady=6)
    note=ttk.Label(panel,wraplength=530);note.pack(anchor='w')
    def replace(numbers):
        box.delete('1.0','end');box.insert('1.0',', '.join(map(str,numbers)))
    def current(*_):
        try:
            f=[float(r[0]) for r in editor.raw()]
            first.set(f[0])
            factor=1e6 if mode.get()==MODES[1] else (editor.denominator if mode.get()==MODES[3] else 1024)
            if mode.get()==MODES[3]:
                replace([round(b*factor)-round(a*factor) for a,b in zip(f,f[1:])])
            else:replace(f if mode.get()==MODES[0] else [round((b-a)*factor,9) for a,b in zip(f,f[1:])])
        except ValueError:replace([])
        entry.config(state='disabled' if mode.get()==MODES[0] else 'normal')
    def apply():
        try:
            f=frequencies(mode.get(),first.get(),box.get('1.0','end'),editor.denominator)
            editor.update_frequencies(f)
            top.destroy()
        except (ValueError,OverflowError) as exc:note.config(text=str(exc))
    mode.trace_add('write',current);current()
    note.config(text='按输入长度调整数量，保留同一行原振幅和相位。切换输入方式时重新读取当前表格。')
    foot=ttk.Frame(panel);foot.pack(fill='x',pady=(6,0))
    ttk.Button(foot,text='取消',command=top.destroy).pack(side='right')
    ttk.Button(foot,text='应用到频率列',command=apply).pack(side='right',padx=8)

