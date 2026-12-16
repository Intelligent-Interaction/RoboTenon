"""Isolated dispatch tests. Do not load or call the hardware SDK."""
import json, ast, unittest, time, secrets, threading, tempfile
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock,patch
import numpy as np
import jog,hold

class TestHold(unittest.TestCase):
    def setUp(self):
        self.period=hold.PERIOD
        hold.PERIOD=.25
        self.addCleanup(setattr,hold,'PERIOD',self.period)
        src=ast.parse(Path(__file__).with_name('server.py').read_text())
        fn=[n for n in src.body if isinstance(n,ast.FunctionDef) and n.name in ('require','cancel','finish','action','plan','watch_hold','watch_joint','watch_base')]
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        r=self.r=Mock()
        r.get_transform.side_effect=lambda *args:([0,0,0,0,0,0,1],time.time_ns())
        r.get_joint_positions.side_effect=lambda g,n:[0.]*({'head':2,'leg':5}.get(g[0] if isinstance(g,list) else g,7))
        r.get_joint_states.return_value=[SimpleNamespace(position=0.,velocity=0.)]*7
        r.stop_trajectory_execution.return_value=r.execute_joint_trajectory.return_value='ok'
        r.set_base_velocity.return_value='ok'
        self.s=s=dict(json=json,owner='',active=None,last_result='',busy=0,moving=False,clock=time.monotonic,time=time,secrets=secrets,GUARD=True,
            ControlStatus=SimpleNamespace(SUCCESS='ok'),jog=jog,hold=hold,np=np,r=r,lock=threading.Lock(),threading=threading,
            Trajectory=SimpleNamespace,TrajectoryPoint=SimpleNamespace,JointCommand=SimpleNamespace,
            fault=Path(self.tmp.name)/'fault',live=Mock(return_value=True),audit=Mock(),done=threading.Event(),
            JOINT_GROUPS=hold.JOINT_GROUPS,
            limits=dict({a+'_joint'+str(i):[-3,3] for a in jog.ARMS for i in range(1,8)},
                head_joint1=[-1.5,1.5],head_joint2=[-.2,.49],leg_joint1=[0,.94],leg_joint2=[0,2.58],
                leg_joint3=[0,2.33],leg_joint4=[-1.59,1.59],leg_joint5=[-.16,.16]),
            solve=lambda a,i,step:np.full(7,step*3))
        exec(compile(ast.Module(body=fn,type_ignores=[]),'server.py','exec'),s)
        self.action=s['action']
        self.cmd=dict(op='begin',group='left_arm',kind='tool',axis=0,step=-1,speed=1.,stamp=time.time())
    def tearDown(self):
        self.s['done'].set()
        if self.s['active']:self.action(dict(op='lock'))
        self.tmp.cleanup()
    def arm(self):
        self.cmd['token']=self.action(dict(op='arm',protocol='hold-v1'))['token']
    def begin(self):
        self.arm()
        d=self.action(self.cmd)
        self.msg=dict(token=self.cmd['token'],id=d['id'])
    def pulse(self,i=1):
        self.action(dict(self.msg,op='pulse',seq=i,stamp=time.time()))
    def test_inflight_lag(self):
        h=hold.Hold(dict(self.cmd,speed=.5),'test',np.zeros((2,3)))
        h.started=100.
        h.distance=1.375
        measured=np.array([[-.3236,-.0239,-.1023],[0,0,0]])
        self.assertAlmostEqual(h.expected(100.021),1.25572917)
        h.check(measured,100.021)
        with self.assertRaisesRegex(ValueError,'实际进度异常'):
            h.check(measured,100.25)
    def test_other_guards_during_segment(self):
        h=hold.Hold(dict(self.cmd,speed=.5),'test',np.zeros((2,3)))
        h.started=100.
        h.distance=.125
        for pos in [[.36,0,0],[-.58,0,0],[0,0,-.66],[np.nan,0,0]]:
            with self.assertRaises(ValueError):h.check(np.array([pos,[0,0,0]]),100.02)
        with self.assertRaises(ValueError):h.check(np.array([[0,0,0],[0,.71,0]]),100.02)
    def test_no_timer(self):
        self.arm()
        self.s['clock']=lambda:time.monotonic()+3600
        d=self.action(self.cmd)
        self.assertTrue(d['id'])
        self.r.execute_joint_trajectory.assert_not_called()
    def test_existing_fault(self):
        self.s['fault'].write_text('deviation')
        with self.assertRaises(ValueError):self.arm()
        self.r.execute_joint_trajectory.assert_not_called()
    def test_reject(self):
        self.arm()
        for p in [dict(axis=6),dict(group='head'),dict(step=2),dict(kind='joint'),dict(stamp=0),dict(speed=500),dict(op='move')]:
            with self.assertRaises(ValueError):self.action(dict(self.cmd,**p))
        self.r.execute_joint_trajectory.assert_not_called()
    def test_takeover(self):
        self.begin()
        d=self.action(self.cmd)
        self.assertTrue(d['id'])
        self.assertNotEqual(d['id'],self.msg['id'])
        self.r.execute_joint_trajectory.assert_not_called()
    def test_head_joint(self):
        self.arm()
        d=self.action(dict(op='begin',group='head',kind='joint',axis=1,step=1,speed=5.,stamp=time.time()))
        self.msg=dict(token=self.cmd['token'],id=d['id'])
        self.pulse()
        time.sleep(.08)
        path=self.r.execute_joint_trajectory.call_args[0][0]
        self.assertEqual(path.joint_groups,['head'])
        self.assertAlmostEqual(path.points[-1].joint_command_vec[1].position,hold.JOINT_RATE[('head',1)]*hold.JOINT_PERIOD)
        self.action(dict(self.msg,op='release'))
    def test_arm_j7(self):
        self.arm()
        d=self.action(dict(op='begin',group='left_arm',kind='joint',axis=6,step=1,speed=6.,stamp=time.time()))
        self.msg=dict(token=self.cmd['token'],id=d['id'])
        self.pulse()
        time.sleep(.08)
        path=self.r.execute_joint_trajectory.call_args[0][0]
        self.assertEqual(path.joint_groups,['left_arm'])
        self.assertAlmostEqual(path.points[-1].joint_command_vec[6].position,hold.JOINT_RATE[('left_arm',6)]*hold.JOINT_PERIOD)
        self.action(dict(self.msg,op='release'))
    def test_base_velocity(self):
        self.arm()
        d=self.action(dict(op='begin',group='base',kind='base',axis=2,step=1,speed=10.,stamp=time.time()))
        self.msg=dict(token=self.cmd['token'],id=d['id'])
        self.pulse()
        time.sleep(.08)
        self.r.set_base_velocity.assert_called()
        self.action(dict(self.msg,op='release'))
        self.r.set_base_velocity.assert_any_call([0.,0.,0.],[0.,0.,0.])
    def test_quick_release(self):
        self.begin()
        self.action(dict(self.msg,op='release'))
        with self.assertRaises(ValueError):self.pulse()
        self.r.execute_joint_trajectory.assert_not_called()
    def test_speed_and_release(self):
        self.begin()
        for i in range(1,8):self.pulse(i);time.sleep(.05)
        self.action(dict(self.msg,op='release'))
        self.assertEqual(self.r.execute_joint_trajectory.call_count,2)
        path=self.r.execute_joint_trajectory.call_args[0][0]
        self.assertEqual(path.joint_groups,['left_arm'])
        self.assertAlmostEqual(path.points[-1].joint_command_vec[0].position,-.00075)
        self.r.stop_trajectory_execution.assert_called_once()
        self.assertTrue(self.s['owner'])
        self.assertFalse(self.s['fault'].exists())
    def test_loss(self):
        self.begin();self.pulse();time.sleep(.32)
        self.r.stop_trajectory_execution.assert_called_once()
        self.assertFalse(self.s['owner'])
        self.assertFalse(self.s['moving'])
    def test_deviation(self):
        self.begin();self.pulse();time.sleep(.06)
        self.r.get_transform.side_effect=lambda *args:([0,0,-.00068,0,0,0,1],time.time_ns())
        time.sleep(.08)
        self.assertTrue(self.s['fault'].exists())
        self.r.stop_trajectory_execution.assert_called_once()
        self.assertFalse(self.s['owner'])
    def test_replay(self):
        self.begin(); self.pulse()
        with self.assertRaises(ValueError):self.pulse()
        self.action(dict(op='stop'))
        self.assertFalse(self.s['owner'])
    def test_guard_off_ignores_feedback(self):
        h=hold.Hold(dict(self.cmd,speed=.5),'test',np.zeros((2,3)))
        h.started=100.
        h.distance=1.375
        hold.GUARD=False
        self.addCleanup(setattr,hold,'GUARD',True)
        h.check(np.array([[-.3236,-.0239,-.1023],[0,.9,0]]),100.25)
        self.assertAlmostEqual(h.latest,.3236)
if __name__=='__main__':unittest.main()
