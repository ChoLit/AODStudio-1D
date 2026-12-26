import os,queue,threading,time
import tkinter as tk
from tkinter import ttk,messagebox
from tkinter.scrolledtext import ScrolledText
import check_run
from diagnostics import log

class History(ttk.Frame):
    def __init__(self,parent):
        super().__init__(parent)
        self.pack(side='bottom',fill='x',padx=10,pady=2)
        self.box=ScrolledText(self,height=3,wrap='word',state='disabled',font='TkDefaultFont')
        self.box.pack(side='right',fill='both',expand=True)
        self.box.tag_config('err',foreground='#a00000')
        self.toggle=ttk.Button(self,text='展开记录',width=10,command=self.expand)
        self.toggle.pack(side='left',padx=(0,5))
        self.last=''
    def expand(self):
        large=int(self.box['height'])>3
        self.box.config(height=3 if large else 10)
        self.toggle.config(text='展开记录' if large else '收起记录')
        self.box.see('end-2c')
    def add(self,msg,error=False):
        if not msg or msg==self.last:return
        self.last=msg
        b=self.box
        b.config(state='normal')
        b.insert('end',time.strftime('%H:%M:%S  ')+msg.replace('\n',' ')+'\n','err' if error else '')
        if int(b.index('end').split('.')[0])>1002:b.delete('1.0','2.0')
        b.see('end-2c')
        b.config(state='disabled')
    def watch(self,labels):
        last={k:v['text'] for k,v in labels.items()}
        def poll():
            for k,v in labels.items():
                msg=v['text']
                if last[k]!=msg:
                    last[k]=msg
                    if msg and not msg.startswith('实时  '):self.add(k+' · '+msg,'失败' in msg or '异常' in msg)
            self.after(200,poll)
        poll()

class Checks(ttk.Frame):
    def __init__(self,parent,claim,finish,history):
        super().__init__(parent,padding=10)
        self.claim,self.finish,self.history=claim,finish,history
        self.flags={}
        self.controls=[]
        self.path=None
        self.active=False
        def row():
            f=ttk.Frame(self)
            f.pack(fill='x',pady=4)
            return f
        def option(f,k,label,default=False):
            v=self.flags[k]=tk.BooleanVar(value=default)
            w=ttk.Checkbutton(f,text=label,variable=v)
            w.pack(side='left',padx=(0,16))
            self.controls.append(w)
        f=row()
        option(f,'board','板卡自检（只读）',True)
        option(f,'wave','波形自检',True)
        option(f,'camera_test','相机自检')
        option(f,'uniform','均匀化自检（1D / 2D 模拟）',True)
        f=row()
        option(f,'prepare','板卡预初始化')
        option(f,'output','静态阵列限时播放')
        option(f,'link','联动拍摄（含限时播放）')
        ttk.Label(f,text='时长 0.5–5 s').pack(side='left')
        self.save_results=tk.BooleanVar(value=True)
        self.duration=tk.StringVar(value='1')
        e=ttk.Entry(f,textvariable=self.duration,width=7)
        e.pack(side='left',padx=6)
        self.controls.append(e)
        save=ttk.Checkbutton(f,text='保存诊断文件',variable=self.save_results)
        save.pack(side='left',padx=6)
        self.controls.append(save)
        ttk.Label(row(),text='停止播放并收回浮窗 → 勾选项目 → 开始自检 → 打开诊断目录查看 ZIP。写入需确认，联动使用光强检查页相机和固定曝光。').pack(side='left')
        f=row()
        self.go=ttk.Button(f,text='开始自检',command=self.start)
        self.go.pack(side='left')
        self.controls.append(self.go)
        self.abort=ttk.Button(f,text='中止自检',state='disabled',command=self.stop)
        self.abort.pack(side='left',padx=8)
        self.open=ttk.Button(f,text='打开诊断目录',state='disabled',command=lambda:os.startfile(str(self.path.parent)))
        self.open.pack(side='right')
        self.note=ttk.Label(f,text='未运行')
        self.note.pack(side='left')
        self.box=ScrolledText(self,state='disabled',height=10,wrap='word',font='TkFixedFont')
        self.box.pack(fill='both',expand=True,pady=5)
        for k,color in [('FAIL','#a00000'),('PASS','#006536'),('SKIP','#855000')]:
            self.box.tag_config(k,foreground=color)
    def line(self,msg,state=''):
        self.box.config(state='normal')
        self.box.insert('end',msg+'\n',state)
        self.box.see('end')
        self.box.config(state='disabled')
    def stop(self):
        self.cancel.set()
        self.note.config(text='正在中止，请等待驱动返回…')
    def start(self):
        if self.active:return
        opt={k:v.get() for k,v in self.flags.items()}
        try:
            if not any(opt.values()):raise ValueError('请至少勾选一项')
            if opt['output'] or opt['link']:
                opt['duration']=float(self.duration.get())
                if not .5<=opt['duration']<=5:raise ValueError('播放时长 0.5–5 秒')
            opt['save_results']=self.save_results.get()
            player,index,self.cancel=self.claim(opt)
        except Exception as exc:
            self.line('无法开始 ...... FAIL  '+str(exc),'FAIL')
            self.history.add('自检未启动 · '+str(exc),True)
            return
        self.active=True
        self.box.config(state='normal')
        self.box.delete('1.0','end')
        self.box.config(state='disabled')
        self.note.config(text='正在自检…')
        self.history.add('开始自检')
        for w in self.controls:w.config(state='disabled')
        self.abort.config(state='normal')
        self.open.config(state='disabled')
        q=queue.Queue()
        def confirm(text):
            answer=queue.Queue()
            q.put(('ask',text,answer))
            while not self.cancel.is_set():
                try:return answer.get(timeout=.1)
                except queue.Empty:pass
            return False
        def emit(name,state,detail):q.put(('step',name,state,detail))
        def work():
            try:q.put(('end',*check_run.run(opt,player,index,self.cancel,emit,confirm)))
            except Exception as exc:
                log.exception('Self-check failed')
                q.put(('error',str(exc)))
        def poll():
            while not q.empty():
                event,*args=q.get()
                if event=='ask':
                    text,reply=args
                    ok=False
                    try:
                        if not self.cancel.is_set():ok=messagebox.askokcancel('确认实机自检',text,parent=self,default='cancel')
                    except tk.TclError:log.exception('Confirmation failed')
                    finally:reply.put(ok)
                elif event=='step':
                    name,state,detail=args
                    if state=='RUN':self.note.config(text='检查中 · '+name)
                    else:
                        self.line(f'{name} ...... {state}    {detail}',state)
                        self.history.add(f'自检 · {name}  {state}',state=='FAIL')
                else:
                    self.active=False
                    for w in self.controls:w.config(state='normal')
                    self.abort.config(state='disabled')
                    if event=='end':
                        self.path,report=args
                        if self.path:self.open.config(state='normal')
                        states=[r['result'] for r in report['steps']]
                        summary=('已中止' if report['cancelled'] else '自检结束')+'   '+'   '.join(f'{s} {states.count(s)}' for s in ('PASS','FAIL','SKIP'))
                        self.line('\n'+summary+('\n诊断文件  '+str(self.path.with_suffix('.zip')) if self.path else '\n未写入 results'))
                        failed='FAIL' in states
                    else:
                        summary='自检或归档失败 · '+args[0]
                        self.line(summary,'FAIL')
                        failed=True
                    self.note.config(text=summary[:65],foreground='#a00000' if failed else 'SystemWindowText')
                    self.history.add(summary,failed)
                    self.finish()
                    return
            self.after(60,poll)
        try:threading.Thread(target=work,daemon=True).start()
        except Exception as exc:q.put(('error',str(exc)))
        poll()
