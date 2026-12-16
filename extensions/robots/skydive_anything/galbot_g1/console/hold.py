"""A hold is a sequence of short, non-queued segments, never an open-ended command."""
import os
import time
import secrets
import threading
import numpy as np
import jog

PERIOD=float(os.environ.get('G1_PERIOD') or 1.)
# Measured share of a segment the controller actually completes before the next
# one replaces it. 1.0 sends the raw setpoint; 0.85 compensates the shortfall.
DUTY=float(os.environ.get('G1_DUTY') or 1.)
FIRST_POINT=.01
LEASE=.20
MIN_SPEED=.5
MAX_SPEED=100.
# Ceiling on how far a single trajectory segment may reach. Short segments make
# the controller spend most of each one accelerating, so the arm falls far short
# of the setpoint; 40 mm segments hold 96-98% from 5 to 100 mm/s.
STEP_CAP=float(os.environ.get('G1_STEP_CAP') or 40.)
# Test mode: server sets this False to skip feedback guards that abort a hold.
GUARD=True
# Slider mm/s mapped to arm rotation: 1 mm/s -> 0.01 rad/s.
ROT_SCALE=.01
# Joint-space moves. The controller tracks position and velocity together and
# runs about twice the nominal rate, so these are calibrated at half of the
# intended speed: head yaw/pitch ~0.35 rad/s, waist yaw/tilt ~0.22, leg lift ~0.08.
JOINT_GROUPS={'head':2,'leg':5,'left_arm':7,'right_arm':7}
JOINT_RATE={('head',0):.18,('head',1):.15,('leg',0):.04,('leg',1):.04,('leg',2):.04,('leg',3):.11,('leg',4):.11,
            ('left_arm',6):.15,('right_arm',6):.15}
JOINT_PERIOD=.5
BASE_PERIOD=.1

def segment(trajectory,point,command,arm,q,target,period=PERIOD):
    path=trajectory()
    path.joint_groups=[arm]
    # Feed the joint velocity the segment implies; leaving it at zero makes the
    # controller stop at every waypoint instead of carrying speed through.
    rate=(target-q)/period
    points=[]
    for i in range(11):
        p=point()
        p.time_from_start_second=FIRST_POINT+i*(period-FIRST_POINT)/10
        cmds=[]
        for j,v in enumerate(q+(target-q)*(i/10)):
            c=command()
            c.position=float(v)
            c.velocity=float(rate[j])
            cmds.append(c)
        p.joint_command_vec=cmds
        points.append(p)
    path.points=points
    return path

class Lease:
    """A press lease: the page renews it faster than LEASE or the hold stops."""
    def __init__(self,token):
        self.token=token
        self.id=secrets.token_hex(16)
        self.deadline=time.monotonic()+LEASE
        self.seq=0
        self.done=threading.Event()
        self.issued=False
        self.distance=0.
        self.latest=0.
        self.unit='mm'
    def renew(self,d):
        if (time.monotonic()>=self.deadline or self.done.is_set() or
            type(d.get('seq')) is not int or d['seq']!=self.seq+1):
            raise ValueError('按压信号超时或重复，请松开')
        self.seq=d['seq']
        self.deadline=time.monotonic()+LEASE

class Hold(Lease):
    def __init__(self,d,token,origin):
        jog.validate(d)
        if type(d.get('speed')) not in (int,float) or not MIN_SPEED<=d['speed']<=MAX_SPEED:
            raise ValueError('无效速度')
        super().__init__(token)
        self.speed=d['speed']
        self.arm=d['group']
        self.axis=d['axis']
        self.sign=d['step']
        self.rotation=self.axis>2
        if self.rotation:
            # Axis 3-5 are radians, so the slider sets an angular rate instead.
            self.period=PERIOD
            self.step=min(self.speed*ROT_SCALE*self.period/DUTY,.35)
            self.unit='°'
        else:
            self.period=min(PERIOD,STEP_CAP/self.speed)
            self.step=self.speed*self.period/DUTY
        self.origin=origin
        self.started=None
    def expected(self,now):
        # Charge only the elapsed fraction of the active trajectory.
        if self.started is None:
            return self.distance
        fraction=min(1.,max(0.,(now-self.started-FIRST_POINT)/(self.period-FIRST_POINT)))
        return self.distance-self.step*(1.-fraction)
    def check(self,positions,now=None):
        if self.rotation:
            # Arm orientation is not observable without full FK here, so report
            # the commanded angle; the Cartesian guards below are translation-only.
            self.latest=float(np.degrees(self.expected(time.monotonic() if now is None else now)))
            return None
        delta=positions-self.origin
        row=jog.ARMS.index(self.arm)
        travel=delta[row,self.axis]*self.sign
        expected=self.expected(time.monotonic() if now is None else now)
        self.latest=float(travel)
        if not GUARD:
            return delta
        if not np.isfinite(delta).all() or not expected-1.0<=travel<=self.distance+.45 or travel<-.35:
            raise ValueError('实际进度异常')
        if np.linalg.norm(np.delete(delta[row],self.axis))>.65:
            raise ValueError('检测到非目标方向偏移')
        if np.linalg.norm(delta[1-row])>.7:
            raise ValueError('另一侧手臂发生位移')
        return delta

class JointHold(Lease):
    """Single-joint move for the head and waist/leg groups."""
    def __init__(self,d,token,origin):
        super().__init__(token)
        self.group=d.get('group')
        self.joint=d.get('axis')
        valid=(self.group in JOINT_GROUPS and type(self.joint) is int
               and 0<=self.joint<JOINT_GROUPS[self.group]
               and type(d.get('step')) is int and d['step'] in (1,-1))
        if not valid:
            raise ValueError('关节指令无效')
        if (self.group,self.joint) not in JOINT_RATE:
            raise ValueError('该关节暂不支持单轴点动')
        self.sign=d['step']
        self.origin=np.asarray(origin,float)
        self.period=JOINT_PERIOD
        self.step=JOINT_RATE[(self.group,self.joint)]*self.period
        self.unit='°'
    def check(self,q,now=None):
        self.latest=float(np.degrees((q[self.joint]-self.origin[self.joint])*self.sign))

class BaseHold(Lease):
    """Chassis velocity, re-sent while pressed and zeroed on release."""
    def __init__(self,d,token):
        super().__init__(token)
        if d.get('axis') not in (0,1,2) or type(d.get('step')) is not int or d['step'] not in (1,-1):
            raise ValueError('底盘指令无效')
        if type(d.get('speed')) not in (int,float) or not MIN_SPEED<=d['speed']<=MAX_SPEED:
            raise ValueError('无效速度')
        self.group='base'
        self.axis=d['axis']
        self.sign=d['step']
        self.speed=d['speed']
        self.period=BASE_PERIOD
    def send(self,robot):
        v=self.speed/1000
        linear={0:[self.sign*v,0.,0.],1:[0.,self.sign*v,0.]}.get(self.axis,[0.,0.,0.])
        angular=[0.,0.,self.sign*self.speed*ROT_SCALE if self.axis==2 else 0.]
        return robot.set_base_velocity(linear,angular,LEASE*2)
    def stop(self,robot):
        return robot.set_base_velocity([0.,0.,0.],[0.,0.,0.])
