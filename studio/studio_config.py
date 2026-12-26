"""One editable experiment, independent of device connections and driver paths."""
from copy import deepcopy
from pathlib import Path
from tkinter import filedialog,messagebox
import json
from generator import LENGTH,TYPES,FS,LAYOUTS,RATES
from phase_control import METHODS
from uniform_settings import NAMES,params
from static_page import CONFIG_DIR
from diagnostics import log

def snapshot(app):
    a,w,v=app.arr,app.uniform,app.inspect_tab
    data=deepcopy(a.project_data())
    data.update(format='AODStudio/1',fs_Hz=app.rate_hz(),dma_mask=app.selected_layout,
        uniform=w.profile(),phase=[[e.phase_type.get(),e.sweeps.get()] for e in a.editors],
        quick=dict(duration=app.duration.get(),rows=[[x.get() for x in row] for row in app.fields]),
        inspection=v.profile(),
        save_results=w.save_results.get(),save_diagnostics=app.checks.save_results.get())
    data["pattern"]=app.pattern.profile()
    if isinstance(data['calibration'].get('camera'),dict):data['calibration']['camera'].pop('dll',None)
    return deepcopy(data)

def check(b,reason):
    if not b:raise ValueError(reason)

def validate_inspection(v):
    device=v.get('device')
    if device is not None:
        check(isinstance(device,dict) and device.get('vendor') in ('PCO','Basler') and
              all(isinstance(device.get(k),str) and device[k].strip() for k in ('serial','model')),'相机标识无效')
    check(v.get('metric','方形积分') in ('方形积分','峰值') and type(v.get('dark',False)) is bool,'光强检查设置无效')
    check(1<=int(v.get('search_radius',4))<=20 and 1<=int(v['radius'])<=50,'光强检查半径无效')
    check(1<=int(v.get('pattern_cycles',1))<=32,'图案曝光周期数应为 1–32')
    mode,x,y,w,h=v['roi']
    check(mode in ('手动','自动','全图'),'无效的 ROI 模式')
    if mode=='手动':check(min(int(x),int(y))>=0 and min(int(w),int(h))>0,'手动 ROI 无效')
    o=v['options']
    check(o['source'] in ('所选相机','图像文件','自定义','模拟') and 8<=int(o['bits'])<=16 and .001<=float(o['ms'])<=60000 and 1<=int(o['frames'])<=100 and 0<=int(o['interval'])<=5000,'相机参数无效')
    check(len(v['channels'])==2 and all(ch in NAMES+['无'] for ch in v['channels']) and len(v['flags'])==3,'光强检查通道设置无效')

def validate(d):
    check(isinstance(d,dict),'请选择 AOD Studio 配置')
    check(d.get('fs_Hz',FS) in [r*1000000 for r in RATES] and d.get('dma_mask',0) in LAYOUTS,'采样率或交织设置无效')
    if 'channels' in d:
        check(len(d['channels'])==4 and all(type(ch['enabled'])==bool and 1<=len(ch['points'])<=128 and all(len(row)==3 for row in ch['points']) for ch in d['channels']),'阵列需要四路，每路 1–128 行三列数据')
    if 'channels' not in d or 'quick' in d:
        q=d.get('quick',d)
        check(q['duration'] in LENGTH and len(q['rows'])==4 and all(len(row)==8 and type(row[0])==bool and row[1] in TYPES for row in q['rows']),'快速测试配置格式无效')
    if 'pattern' in d:
        from pattern_page import profile_valid
        profile_valid(d['pattern'])
    if 'uniform' in d:
        u=d['uniform']
        from field import BACKGROUND_MODES
        check(u.get('background',BACKGROUND_MODES[0]) in BACKGROUND_MODES,'无效的背景模式')
        params(u['tuning'])
        check(1<=int(u['fields'].get('search_radius',4))<=20 and 1<=int(u['fields']['radius'])<=7,'均匀化半径无效')
        check(len(u['axes'])==2 and u['axes'][0] in NAMES and u['axes'][1] in NAMES+['无'] and len(u['flags'])==5,'均匀化通道设置不正确')
        check(u.get('metric','方形积分') in ('圆内积分','方形积分','峰值'),'无效的光强算法')
    if 'phase' in d:
        check(len(d['phase'])==4 and all(t in METHODS and 1<=int(n)<=20 for t,n in d['phase']),'相位搜索参数无效')
    if 'inspection' in d:
        validate_inspection(d['inspection'])
    if d.get('format')=='AODStudio/1':
        check(all(k in d for k in ('quick','inspection','channels','uniform','phase','calibration')),'总配置不完整')

def apply(app,d):
    a,w,v=app.arr,app.uniform,app.inspect_tab
    if 'channels' in d:
        a.restore_config(d)
        a.book.select(next((i for i,var in enumerate(a.active) if var.get()),0))
    else:app.set_rate(d.get('fs_Hz',FS),d.get('dma_mask',0))
    if 'phase' in d:
        for e,(method,n) in zip(a.editors,d['phase']):
            e.phase_type.set(method)
            e.sweeps.set(n)
    if 'quick' in d or 'rows' in d:
        q=d.get('quick',d)
        app.duration.set(q['duration'])
        for vs,row in zip(app.fields,q['rows']):
            for var,val in zip(vs,row):var.set(val)
    app.sync_outputs()
    if 'inspection' in d:
        v.restore_settings(d['inspection'])
    if 'pattern' in d:app.pattern.restore(d['pattern'])
    if 'save_results' in d:w.save_results.set(d['save_results'])
    if 'save_diagnostics' in d:app.checks.save_results.set(d['save_diagnostics'])

def restore(app,raw):
    if app.busy or app.player.running or app.inspect_tab.busy or app.uniform.cameras.scanning:
        raise ValueError('请先停止播放、采集或扫描，等待当前任务完成')
    d=raw.get('editor',raw)
    validate(d)
    original=snapshot(app)
    try:apply(app,d)
    except Exception:
        apply(app,original)
        raise
    app.preview=app.preview_key=None
    app.scope.delete('all')
    app.arr.invalidate()
    app.arr.restore_record(d)
    app.inspect_tab.gridview.invalidate()
    if app.book.select()==str(app.quick):app.dirty()
    return '总配置' if 'quick' in d else '静态阵列' if 'channels' in d else '快速测试'

def load(app):
    path=filedialog.askopenfilename(parent=app.root,initialdir=str(CONFIG_DIR),filetypes=[('总配置或旧版配置','*.json')])
    if not path:return
    try:
        kind=restore(app,json.loads(Path(path).read_text(encoding='utf-8-sig')))
        app.tell(f'已导入{kind}  {Path(path).name}，请核对设备和波形，未上传。')
        log.info('PROJECT imported %s %s',kind,Path(path).name)
    except Exception as exc:messagebox.showerror('导入配置失败',str(exc),parent=app.root)

def save(app):
    try:
        data=snapshot(app)
        validate(data)
        if app.player.running and getattr(app.arr,'playing_editor',None) and app.arr.config_data()!=app.arr.playing_editor:
            if not messagebox.askokcancel('编辑表与播放波形不同','导出的是当前编辑表。若要保存均匀化最佳波形，请取消并先回填。继续导出编辑表？',parent=app.root,default='cancel'):return
        path=filedialog.asksaveasfilename(parent=app.root,initialdir=str(CONFIG_DIR),defaultextension='.json',filetypes=[('AOD Studio 总配置','*.json')])
        if not path:return
        from auto25 import save_json
        save_json(Path(path),data)
        app.tell('已导出总配置  '+Path(path).name)
        log.info('PROJECT exported %s',Path(path).name)
    except Exception as exc:messagebox.showerror('导出配置失败',str(exc),parent=app.root)
