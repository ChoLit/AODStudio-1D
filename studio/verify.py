from generator import *
from spectrum import *
from dataclasses import replace
from threading import Event
import unittest

class Fake:
    def __init__(self):
        self.reg={2120:0x1000,TYPE:MODEL,SERIAL:42,STATUS:READY,CHCOUNT:4,BPS:2}
        self.log=[];self.fail=None
    def connect(self,index): self.log.append(('open',index))
    def disconnect(self): self.log.append(('close',))
    def put(self,r,v):
        self.log.append((r,v))
        if (r,v)==self.fail:raise RuntimeError('test failure')
        self.reg[r]=v
        if (r,v)==(CMD,RESET):
            self.reg[STATUS]=READY
            for i in range(4):self.reg[ENABLE+100*i]=0
        if r==CHANNELS:self.reg[CHCOUNT]=v.bit_count()
        if r==CMD and v==START|TRIGGER:self.reg[STATUS]=TRIGGERED
        if r==CMD and v==STOP|ABORT:self.reg[STATUS]=READY
    def get(self,r):return self.reg[r]
    def define(self,data):self.log.append(('define',c.sizeof(data)))

class Tests(unittest.TestCase):
    def setUp(self):
        self.rows=defaults()
        self.packet=generate(self.rows,512000)
        self.io=Fake()
        self.p=Player(self.io)
    def test_interleave_and_duty(self):
        d,mask,ranges,f=self.packet
        self.assertEqual(c.addressof(d)%4096,0)
        self.assertEqual(len(d),2048000)
        self.assertEqual(list(d[:4]),[0,-20479,20479,32767])
        self.assertEqual(d[4*128],20479)
        self.assertEqual(d[1+128*4],20479)
        self.assertEqual(sum(v>0 for v in d[2:2048:4]),256)
        self.assertIn(sum(v>0 for v in d[3:2048:4]),(51,52))
        self.assertEqual(d[:2048],d[-2048:])
    def test_dc_phase_off(self):
        rows=[replace(self.rows[0],deg=90,hz=1000123),replace(self.rows[1],enabled=False),
              replace(self.rows[2],wave='直流',offset=-300),replace(self.rows[3],wave='锯齿波')]
        d,m,r,f=generate(rows,512000)
        self.assertEqual((m,f[0]),(13,1000000))
        self.assertEqual(list(d[:4]),[20479,0,-32767,-20479])
        self.assertFalse(any(d[1::4]))
    def test_invalid(self):
        for kw in [dict(pp=5001),dict(offset=-2500),dict(hz=0),dict(hz=float('nan')),dict(hz=201e6),dict(wave='脉冲',width_ns=1)]:
            with self.assertRaises(ValueError):generate([replace(self.rows[0],**kw)]+self.rows[1:],512000)
    def test_probe_and_wrong_card(self):
        self.assertEqual(self.p.probe(0),42)
        self.assertTrue(self.p.connected)
        self.io.reg[TYPE]=123
        with self.assertRaises(RuntimeError):self.p.play(0,self.packet,Event())
        self.assertEqual(self.io.log,[('open',0),('close',)])
        self.assertFalse(self.p.connected)
    def test_replay(self):
        self.assertEqual(self.p.play(0,self.packet,Event()),42)
        self.assertEqual(self.io.log[-3:],[('define',4096000),(CMD,DMA|WAIT),(CMD,START|TRIGGER)])
        self.assertEqual(self.io.reg[MEM],512000)
        self.assertEqual(self.io.reg[LOOPS],0)
        self.p.stop()
        for i in range(4):self.assertEqual(self.io.reg[ENABLE+100*i],0)
        self.assertTrue(self.p.connected)
        self.p.disconnect()
        self.assertEqual(self.io.log[-1],('close',))
    def test_replay_guard(self):
        self.p.play(0,self.packet,Event())
        self.p.check_replay(self.packet,'ok')
        self.io.reg[STATUS]=READY|TRIGGERED
        with self.assertRaisesRegex(RuntimeError,'板卡未持续播放'):
            self.p.check_replay(self.packet,'stopped')
        self.io.reg[STATUS]=TRIGGERED
        self.io.reg[ENABLE]=0
        with self.assertRaisesRegex(RuntimeError,'通道使能异常'):
            self.p.check_replay(self.packet,'disabled')
        self.assertEqual(self.io.log.count((CMD,START|TRIGGER)),1)
        self.p.stop()
    def test_after_feedback_failure(self):
        for source in ('pattern','uniform'):
            self.p.play(0,self.packet,Event())
            self.p.stop_after_failure(source)
            assert not self.p.running and self.p.connected and not self.p.config
            self.io.log.clear()
            self.p.play(0,self.packet,Event())
            assert self.io.log[0]==(CMD,RESET)
            for ch,mv in enumerate(self.packet[2]):
                assert (AMP+100*ch,mv) in self.io.log
            self.p.check_replay(self.packet,'recovered')
            self.p.stop()
    def test_warm(self):
        self.p.play(0,self.packet,Event())
        self.p.stop()
        self.io.log.clear()
        self.p.play(0,self.packet,Event())
        self.assertEqual(self.io.log[:4],[(ENABLE+100*i,1) for i in range(4)])
        self.assertEqual(self.io.log[4:],[(CMD,APPLY),('define',4096000),(CMD,DMA|WAIT),(CMD,START|TRIGGER)])
        self.p.disconnect()
        self.assertFalse(self.p.connected)
    def test_prepare(self):
        self.p.prepare(0,self.packet,Event())
        self.assertNotIn((CMD,START|TRIGGER),self.io.log)
        self.assertFalse(any(x[0]=='define' for x in self.io.log))
        for i in range(4): self.assertEqual(self.io.reg[ENABLE+i*100],0)
        self.assertTrue(self.p.connected)
        self.io.log.clear()
        rows=self.rows.copy()
        rows[1]=replace(rows[1],enabled=False)
        rows[2]=replace(rows[2],pp=500)
        self.p.play(0,generate(rows,51200),Event())
        self.assertNotIn((CMD,RESET),self.io.log)
        self.assertIn((MEM,51200),self.io.log)
        self.assertIn((AMP+200,250),self.io.log)
        self.assertEqual(self.io.reg[ENABLE+100],0)
        self.assertEqual(self.io.log[-3],('define',409600))
        self.p.disconnect()
    def test_switch(self):
        self.p.prepare(0,self.packet,Event())
        self.p.play(1,self.packet,Event())
        self.assertEqual(self.io.log.count((CMD,RESET)),2)
        self.assertIn(('close',),self.io.log)
        self.p.disconnect()
    def test_fail_reconnect(self):
        self.p.prepare(0,self.packet,Event())
        self.io.fail=(CMD,DMA|WAIT)
        with self.assertRaises(RuntimeError): self.p.play(0,self.packet,Event())
        self.assertFalse(self.p.connected)
        self.io.fail=None
        self.p.play(0,self.packet,Event())
        self.assertEqual(self.io.log.count((CMD,RESET)),2)
        self.io.fail=(CMD,STOP|ABORT)
        with self.assertLogs('AODStudio',level='ERROR'):
            with self.assertRaises(RuntimeError): self.p.stop()
        self.assertFalse(self.p.connected)
    def test_failure(self):
        self.io.fail=(CMD,DMA|WAIT)
        with self.assertRaises(RuntimeError):self.p.play(0,self.packet,Event())
        self.assertNotIn((CMD,START|TRIGGER),self.io.log)
        self.assertIn((CMD,STOP|ABORT),self.io.log)
    def test_cancel(self):
        flag=Event();self.io.define=lambda d:flag.set()
        with self.assertRaises(RuntimeError):self.p.play(0,self.packet,flag)
        self.assertNotIn((CMD,START|TRIGGER),self.io.log)
    def test_busy(self):
        self.io.reg[STATUS]=TRIGGERED
        with self.assertRaises(RuntimeError):self.p.play(0,self.packet,Event())
        self.assertNotIn((CMD,RESET),self.io.log)
    def test_none(self):
        with self.assertRaises(ValueError):
            self.p.play(0,generate([replace(r,enabled=False) for r in self.rows],51200),Event())
        self.assertFalse(self.io.log)
if __name__=='__main__':unittest.main()

