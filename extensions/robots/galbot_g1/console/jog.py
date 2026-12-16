"""Restricted Cartesian jog. No SDK initialization or background commands here."""
import time
import numpy as np

ARMS=('left_arm','right_arm')

def validate(d):
    if not (d.get('group') in ARMS and d.get('kind')=='tool'
            and type(d.get('axis')) is int and 0<=d['axis']<6
            and type(d.get('step')) is int and abs(d['step'])==1):
        raise ValueError('仅开放左右臂末端单轴微动')

def sample(robot):
    points=[]
    for a in ARMS:
        p,ts=robot.get_transform('base_link',a+'_end_effector_mount_link')
        if len(p)!=7 or not np.isfinite(p).all() or abs(time.time_ns()-ts)>150000000:
            raise ValueError('双臂坐标过期或无效')
        points.append(p[:3])
    return np.array(points)*1000

def inspect_path(delta,arm,axis,step):
    row=ARMS.index(arm)
    travel=delta[row,axis]*step
    if not np.isfinite(delta).all() or not -.45<=travel<=1.55:
        raise ValueError('移动方向或行程异常')
    if np.linalg.norm(np.delete(delta[row],axis))>.65:
        raise ValueError('检测到非目标方向偏移')
    if np.linalg.norm(delta[1-row])>.7:
        raise ValueError('另一侧手臂发生位移')
    return travel

def watch(robot,d,origin,alive,trace):
    start=time.monotonic()
    settled=0
    while True:
        time.sleep(.02)
        if not alive():
            raise ValueError('收到停止请求、连接中断或相机失联')
        delta=sample(robot)-origin
        elapsed=time.monotonic()-start
        trace.append([round(elapsed,4),delta.round(4).tolist()])
        travel=inspect_path(delta,d['group'],d['axis'],d['step'])
        states=robot.get_joint_states([d['group']],[])
        if len(states)!=7 or not all(abs(v.velocity)<.06 for v in states):
            raise ValueError('关节反馈或速度异常')
        if elapsed>1.6:
            raise ValueError('未确认到位')
        settled=settled+1 if .55<=travel<=1.45 and all(abs(v.velocity)<.006 for v in states) else 0
        if elapsed>=.65 and settled>=6:
            return delta[ARMS.index(d['group'])]
