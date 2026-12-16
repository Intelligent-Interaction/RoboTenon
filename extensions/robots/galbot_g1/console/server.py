import ast, json, math, secrets, threading, time, signal
import logging
import jog, hold
from logging.handlers import RotatingFileHandler
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import xml.etree.ElementTree as ET
import numpy as np
from galbot_sdk.g1 import GalbotRobot, SensorType, ControlStatus, Trajectory, TrajectoryPoint, JointCommand

HOST='192.168.1.88:8088'
CLIENT='192.168.1.99'
clock=time.monotonic
sdk=Path.home()/'Documents/GalbotSDK/galbot_sdk/linux-aarch64-gcc940/lib/python/galbot_sdk/g1/__init__.pyi'
catalog=[(c.name,f.name,ast.get_docstring(f) or '') for c in ast.parse(sdk.read_text()).body
         if isinstance(c,ast.ClassDef) and c.name in ('GalbotRobot','GalbotMotion','GalbotNavigation','GalbotPerception')
         for f in c.body if isinstance(f,ast.FunctionDef) and not f.name.startswith('_')]
urdf=ET.parse('/data/galbot/config/galbot_description/galbot_one_golf_description/galbot_one_golf_cali_user.urdf')
limits={j.get('name'):[float(j.find('limit').get(x)) for x in ('lower','upper')]
        for j in urdf.findall('joint') if j.get('type')=='revolute'}
cams=[SensorType.HEAD_LEFT_CAMERA,SensorType.LEFT_ARM_CAMERA,SensorType.RIGHT_ARM_CAMERA,SensorType.HEAD_RIGHT_CAMERA]
arms=['left_arm','right_arm']
groups=arms+['head','leg']
frames={}
viewed=clock()
lock=threading.Lock()
owner=''
busy=0
active=None
last_result=""
moving=False
last_poll=0
fault=Path('motion.fault')
r=GalbotRobot()
audit=logging.getLogger('actions')
audit.setLevel(logging.INFO)
handler=RotatingFileHandler('actions.log',maxBytes=1000000,backupCount=2,encoding='utf8')
handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
audit.addHandler(handler)

def recorded(d):
    fields={k:d.get(k) for k in ('op','group','kind','axis','step','speed','side','width')}
    try:
        result=action(d)
        fields['result']=result['msg']
        return result
    except Exception as exc:
        fields['error']=str(exc)
        raise
    finally:
        audit.info(json.dumps(fields,ensure_ascii=False))

def require(ok,msg):
    if not ok: raise ValueError(msg)

# Test mode. False disables every feedback guard that would abort a hold.
# Kept regardless of GUARD: release/lease stop, joint-limit clamp, stop button.
GUARD=False
hold.GUARD=GUARD

def fresh(ts):
    return abs(time.time_ns()-ts)<600000000

done=threading.Event()
def capture():
    while not done.is_set():
        if clock()-viewed>5:
            time.sleep(.25)
            continue
        start=clock()
        for i,c in enumerate(cams):
            try:
                d=r.get_rgb_data(c)
                if d and d.get('data') and fresh(d['header']['timestamp_ns']):
                    frames[i]=(clock(),bytes(d['data']),d['header']['timestamp_ns'])
            except Exception:
                pass
        time.sleep(max(.015,.095-(clock()-start)))

def tf(link):
    p,t=r.get_transform('base_link',link)
    require(len(p)==7 and fresh(t) and np.isfinite(p).all(),'坐标数据不新鲜')
    return p

def grip(a):
    g=r.get_gripper_state(a.replace('arm','gripper'))
    require(g and fresh(g.timestamp_ns),'夹爪状态不可用')
    return g

GRIP_MAX=.1
def gripper(d):
    side=d.get('side')
    require(side in ('left','right'),'夹爪名称无效')
    w=d.get('width')
    require(type(w) in (int,float) and 0<=w<=GRIP_MAX,'夹爪宽度须在 0–100 mm')
    effort=float(d.get('effort') or 30.)
    status=r.set_gripper_command(side+'_gripper',float(w),float(d.get('velocity') or .05),effort,False)
    require(status==ControlStatus.SUCCESS,'夹爪指令未确认 '+str(status))
    return ('左' if side=='left' else '右')+'夹爪 → %.0f mm'%(w*1000)

mode_record={'label':'未知','time':''}
def read_mode():
    # Only display launcher observations. Never use the log to authorize motion.
    global mode_record
    path=Path('/userdata/log/hpu_launcher/hpu_launcher.INFO')
    inode=None
    offset=0
    while not done.is_set():
        try:
            with path.open('rb') as f:
                stat=path.stat()
                if inode!=stat.st_ino or stat.st_size<offset:
                    inode=stat.st_ino
                    offset=0
                    mode_record={'label':'未知','time':''}
                f.seek(offset)
                for line in f:
                    if not line.endswith(b'\n'): break
                    offset+=len(line)
                    if b'Cur mode:' in line:
                        label=line.split(b'Cur mode:')[-1].strip().decode('ascii','replace')
                        mode_record={'label':label,'time':line[1:18].decode('ascii','replace')}
        except OSError:
            mode_record={'label':'未知','time':''}
            offset=0
        done.wait(3)

def state():
    js={g:r.get_joint_states([g],[]) for g in groups}
    q={g:[j.position for j in v] for g,v in js.items()}
    velocity={g:[j.velocity for j in v] for g,v in js.items()}
    effort={g:[j.effort for j in v] for g,v in js.items()}
    poses={}; widths={}; gripping={}
    for a in arms:
        try: poses[a]=tf(a+'_end_effector_mount_link')
        except Exception: pass
        try:
            g=grip(a)
            widths[a]=round(g.width*1000,1)
            gripping[a]=bool(g.is_moving)
        except Exception: pass
    return dict(q=q,velocity=velocity,effort=effort,poses=poses,widths=widths,gripping=gripping,battery=r.get_bms_information(),odom=r.get_odom(),
                device=device,armed=True,last_result=last_result,limits=limits,mode_record=mode_record)

def axes_of(p):
    # Rotation matrix columns: the tool axes expressed in base_link.
    x,y,z,w=p[3:]
    return np.array([[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
                     [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
                     [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]])

def solve(a,axis,step):
    # Geometric Jacobian in base_link. Each calibrated revolute axis is local +Z.
    pose=tf(a+'_end_effector_mount_link')
    tip=np.array(pose[:3])
    R=axes_of(pose)
    cols=[]
    for i in range(1,8):
        name=a+'_joint'+str(i)
        j=urdf.find("joint[@name='%s']"%name)
        require(j.find('axis').get('xyz')=='0 0 1','关节模型不符')
        p=tf(j.find('child').get('link'))
        x,y,z,w=p[3:]
        v=np.array([2*(x*z+w*y),2*(y*z-w*x),1-2*(x*x+y*y)])
        cols.append(np.r_[np.cross(v,tip-p[:3]),v])
    J=np.array(cols).T
    # Both translation and rotation are requested in the tool frame, so a
    # press follows the gripper's own axes instead of the chassis axes.
    if axis<3:
        target=np.zeros(6);target[:3]=R[:,axis]*step
        damp=.0001*np.eye(6)
    else:
        # Rotation only, with the tip position softly held. A pure angular task
        # left translation unconstrained and the tool drifted ~55 mm per second,
        # which reads as the arm swinging instead of the wrist turning.
        J=J*np.array([.2,.2,.2,1.,1.,1.])[:,None]
        target=np.zeros(6);target[3:]=R[:,axis-3]*step
        damp=.0001*np.eye(6)
    dq=J.T@np.linalg.solve(J@J.T+damp,target)
    error=J@dq-target
    if axis>2: error=error[3:]
    require(np.linalg.norm(error)<abs(step)*.08,'接近奇异位形，请换方向')
    return dq

def live():
    return clock()-last_poll<.85 and all(
        i in frames and clock()-frames[i][0]<.45 and fresh(frames[i][2]) for i in range(3))

def plan(d):
    jog.validate(d)
    a=d['group']
    if GUARD: require(live(),'相机或网页状态未就绪')
    origin=jog.sample(r)
    q=np.array(r.get_joint_positions([a],[]))
    require(len(q)==7 and np.isfinite(q).all(),'关节数据不可用')
    dq=solve(a,d['axis'],d['step']*(1 if d['axis']>2 else 1/1000))
    if GUARD: require(max(abs(dq))<=.009,'关节变化过大')
    target=q+dq
    for j,v in enumerate(target):
        lo,hi=limits[a+'_joint'+str(j+1)]
        target[j]=min(max(v,lo+.01),hi-.01)
    if GUARD:
        states=r.get_joint_states([a],[])
        require(len(states)==7 and all(abs(s.velocity)<.006 and abs(s.position-v)<.0005
            for s,v in zip(states,q)),'关节尚未静止')
        require(np.max(abs(jog.sample(r)-origin))<.25,'双臂位置不稳定')
    return origin,q,target

def cancel():
    global owner
    owner=''

def finish(h,reason='',force=False):
    # Called with lock held. Invalidate the hold before attempting a stop.
    global active,moving,busy,last_result
    if h:
        h.done.set()
    active=None
    moving=False
    busy=clock()+.45
    if force or (h and h.issued):
        try:
            if h and hasattr(h,'stop'): h.stop(r)
            if r.stop_trajectory_execution()!=ControlStatus.SUCCESS:
                reason+=' 停止未确认，请检查实体急停'
        except Exception:
            reason+=' 停止未确认，请检查实体急停'
    if reason:
        cancel()
        if GUARD: fault.write_text(time.strftime('%F %T ')+reason)
    last_result=reason or ('已请求停止轨迹' if force or (h and h.issued) else '按压已结束')
    audit.info(json.dumps(dict(end=last_result,travel_mm=h.latest if h else None),ensure_ascii=False))
    return last_result

def watch_hold(h):
    global last_result
    next_due=0.
    trace=[]
    try:
        while not h.done.wait(.015):
            with lock:
                if active is not h:return
                if done.is_set() or h.token!=owner or clock()>=h.deadline or (GUARD and not live()):
                    cancel()
                    finish(h)
                    last_result='按压信号或画面中断，已停止请求并锁定' if not fault.exists() else last_result
                    return
                if GUARD and fault.exists():
                    finish(h,'监测暂停')
                    return
                if not h.seq:continue
                sampled_at=clock()
                poses=jog.sample(r)
                trace.append((time.time(),(poses-h.origin).round(4).tolist()))
                if len(trace)>=25:
                    audit.info(json.dumps(dict(hold_trace_mm=trace)))
                    trace=[]
                h.check(poses,sampled_at)
                js=r.get_joint_states([h.arm],[])
                require(len(js)==7,'关节反馈不可用')
                if GUARD: require(all(abs(v.velocity)<.06 for v in js),'关节速度或反馈异常')
                if sampled_at<next_due:continue
                # No catch-up past the requested speed, and no queued segments.
                if GUARD:
                    require(abs(h.latest-h.distance)<.45,'跟踪误差过大')
                    require(all(abs(v.velocity)<.006 for v in js),'上一段尚未停稳')
                q=np.array([v.position for v in js])
                step=h.step
                dq=solve(h.arm,h.axis,h.sign*(h.step if h.rotation else h.step/1000))
                if GUARD: require(max(abs(dq))<=.012*(h.period-.01),'关节限速，请降低速度')
                target=q+dq
                for j,v in enumerate(target):
                    lo,hi=limits[h.arm+'_joint'+str(j+1)]
                    target[j]=min(max(v,lo+.01),hi-.01)
                path=hold.segment(Trajectory,TrajectoryPoint,JointCommand,h.arm,q,target,h.period)
                if clock()>=h.deadline or h.done.is_set() or (GUARD and not live()):
                    cancel()
                    finish(h)
                    return
                h.issued=True
                h.distance+=step
                audit.info(json.dumps(dict(group=h.arm,q=q.tolist(),target=target.tolist())))
                h.started=clock()
                result=r.execute_joint_trajectory(path,False)
                require(result==ControlStatus.SUCCESS,'轨迹未确认 '+str(result))
                next_due=clock()+h.period
    except Exception as exc:
        with lock:
            if active is h:finish(h,str(exc))
    finally:
        if trace:audit.info(json.dumps(dict(hold_trace_mm=trace)))

def watch_joint(h):
    # One joint at a time, clamped to its URDF limits.
    global last_result
    next_due=0.
    try:
        while not h.done.wait(.015):
            with lock:
                if active is not h:return
                if done.is_set() or h.token!=owner or clock()>=h.deadline:
                    cancel()
                    finish(h)
                    return
                if not h.seq:continue
                sampled_at=clock()
                q=np.array(r.get_joint_positions([h.group],[]))
                require(len(q)==hold.JOINT_GROUPS[h.group] and np.isfinite(q).all(),'关节数据不可用')
                h.check(q,sampled_at)
                if sampled_at<next_due:continue
                target=q.copy()
                lo,hi=limits[h.group+'_joint'+str(h.joint+1)]
                target[h.joint]=min(max(q[h.joint]+h.sign*h.step,lo+.01),hi-.01)
                require(abs(target[h.joint]-q[h.joint])>1e-4,'已到限位')
                path=hold.segment(Trajectory,TrajectoryPoint,JointCommand,h.group,q,target,h.period)
                if clock()>=h.deadline or h.done.is_set():
                    cancel()
                    finish(h)
                    return
                h.issued=True
                result=r.execute_joint_trajectory(path,False)
                require(result==ControlStatus.SUCCESS,'轨迹未确认 '+str(result))
                next_due=clock()+h.period
    except Exception as exc:
        with lock:
            if active is h:finish(h,str(exc))

def watch_base(h):
    # Re-send the velocity while pressed; finish() zeroes it on release.
    global last_result
    next_due=0.
    try:
        while not h.done.wait(.03):
            with lock:
                if active is not h:return
                if done.is_set() or h.token!=owner or clock()>=h.deadline:
                    cancel()
                    finish(h)
                    return
                if not h.seq or clock()<next_due:continue
                h.issued=True
                status=h.send(r)
                require(status==ControlStatus.SUCCESS,'底盘指令未确认 '+str(status))
                next_due=clock()+h.period
    except Exception as exc:
        with lock:
            if active is h:finish(h,str(exc))

def action(d):
    global owner,active,moving,last_result
    op=d['op']
    with lock:
        if op in ('lock','stop'):
            cancel()
            if active or op=='stop':return dict(msg=finish(active,force=op=='stop'))
            return dict(msg='已锁定')
        if op=='gripper':
            require(not moving,'正在运动，请稍后再操作夹爪')
            return dict(msg=gripper(d))
        if op in ('release','pulse'):
            require(active and active.id==d.get('id'),'按压已结束')
            if op=='release':return dict(msg=finish(active))
            require(abs(time.time()-d['stamp'])<hold.LEASE,'信号过期')
            active.renew(d)
            return dict(stamp=time.time(),mm=active.latest,unit=active.unit)
        # A new press takes over. Otherwise one stuck hold (another tab, a lost
        # pointerup, a page left open) keeps `moving` true and every button on
        # every page looks dead.
        if op=='begin':
            if active: finish(active)
            moving=False
        require(op=='begin' or (not moving and clock()>=busy),'正在停止，请稍后再按')
        if op=='preview':
            plan(d)
            return dict(msg='试算完成，未发送指令')
        if GUARD: require(not fault.exists(),'监测异常，已暂停实机')
        if op=='arm':
            require(d.get('protocol')=='hold-v1','请刷新网页')
            if GUARD: require(live(),'请等待画面')
            require(not owner,'已有页面解锁')
            jog.sample(r)
            owner=secrets.token_hex(24)
            last_result=''
            return dict(token=owner,msg='已解锁，按住方向键移动，松开停止')
        require(op=='begin','指令无效')
        group=d.get('group')
        if group=='base':
            active=hold.BaseHold(d,owner)
            moving=True
            last_result=''
            threading.Thread(target=watch_base,args=(active,),daemon=True).start()
            return dict(id=active.id,stamp=time.time(),msg='等待按压信号')
        if d.get('kind')=='joint':
            require(group in hold.JOINT_GROUPS,'关节组无效')
            q=np.array(r.get_joint_positions([group],[]))
            require(len(q)==hold.JOINT_GROUPS[group] and np.isfinite(q).all(),'关节数据不可用')
            active=hold.JointHold(d,owner,q)
            moving=True
            last_result=''
            threading.Thread(target=watch_joint,args=(active,),daemon=True).start()
            return dict(id=active.id,stamp=time.time(),msg='等待按压信号')
        origin,q,target=plan(d)
        if GUARD: require(live() and abs(time.time()-d['stamp'])<.85,'指令过期')
        active=hold.Hold(d,owner,origin)
        moving=True
        last_result=''
        threading.Thread(target=watch_hold,args=(active,),daemon=True).start()
        return dict(id=active.id,stamp=time.time(),msg='等待按压信号')

def diagnosis():
    # Read-only: joint name order, per-joint Jacobian column norms and the dq
    # each control axis asks for. Used to check that all seven joints are
    # reachable from the page.
    out={}
    for a in arms:
        try: out[a+'_names']=r.get_joint_names(False,[a])
        except Exception as e: out[a+'_names']='ERR '+str(e)
        try: out[a+'_active']=r.get_joint_names(True,[a])
        except Exception as e: out[a+'_active']='ERR '+str(e)
        try:
            out[a+'_q']=[round(v,4) for v in r.get_joint_positions([a],[])]
            tip=np.array(tf(a+'_end_effector_mount_link')[:3])
            cols=[]
            for i in range(1,8):
                j=urdf.find("joint[@name='%s_joint%d']"%(a,i))
                p=tf(j.find('child').get('link'))
                x,y,z,w=p[3:]
                v=np.array([2*(x*z+w*y),2*(y*z-w*x),1-2*(x*x+y*y)])
                cols.append(np.r_[np.cross(v,tip-p[:3]),v])
            J=np.array(cols).T
            out[a+'_norm']=np.linalg.norm(J,axis=0).round(4).tolist()
            dq={}
            for axis in range(6):
                try: dq[axis]=np.round(solve(a,axis,.001 if axis<3 else .1),4).tolist()
                except Exception as e: dq[axis]='ERR '+str(e)
            out[a+'_dq']=dq
        except Exception as e:
            out[a+'_q']='ERR '+str(e)
    return out

class Web(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,data,mime='application/json',code=200):
        if not isinstance(data,bytes): data=json.dumps(data,allow_nan=False).encode()
        self.send_response(code)
        for k,v in [('Content-Type',mime),('Content-Length',str(len(data))),('Cache-Control','no-store'),('X-Frame-Options','DENY'),('Cross-Origin-Resource-Policy','same-origin'),('Content-Security-Policy',"default-src 'self'; img-src 'self' blob:; style-src 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'")]:
            self.send_header(k,v)
        self.end_headers();self.wfile.write(data)
    def do_GET(self):
        global viewed,last_poll
        if self.headers.get('Host')!=HOST:return self.send_error(403)
        viewed=clock()
        path=self.path.split('?')[0]
        try:
            if path=='/':return self.reply(Path('index.html').read_bytes(),'text/html; charset=utf-8')
            if path=='/app.js':return self.reply(Path('app.js').read_bytes(),'text/javascript; charset=utf-8')
            if path=='/sdk':return self.reply(catalog)
            if path=='/diag':
                with lock: data=diagnosis()
                return self.reply(data)
            if path in ['/cam/'+str(i) for i in range(4)]:
                t,b,ts=frames.get(int(path[-1]),(0,b'',0))
                if clock()-t>.55 or not fresh(ts):return self.reply({},code=503)
                return self.reply(b,'image/jpeg')
            if path=='/state':
                with lock: data=state()
                last_poll=clock()
                return self.reply(dict(data,stamp=time.time(),motion_disabled=fault.exists(),fault_text=fault.read_text()[:160] if fault.exists() else "",moving=moving))
            self.send_error(404)
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as e:self.reply(dict(error=str(e)),code=503)
    def do_POST(self):
        if self.path!='/action' or self.headers.get('Host')!=HOST or self.headers.get('Origin')!='http://'+HOST or self.headers.get('Content-Type')!='application/json':
            return self.send_error(403)
        try:
            size=int(self.headers['Content-Length']);require(0<size<2048,'请求过长')
            d=json.loads(self.rfile.read(size))
            result=action(d) if d.get('op')=='pulse' else recorded(d)
            self.reply(result)
        except Exception as e:self.reply(dict(error=str(e)),code=400)

class Server(ThreadingHTTPServer):
    request_queue_size=32
    def verify_request(self,s,addr):
        s.settimeout(3)
        return addr[0]==CLIENT

if __name__=='__main__':
    require(r.init(set(cams)),'SDK 初始化失败')
    try:
        time.sleep(2)
        device=r.get_device_information()
        threading.Thread(target=read_mode,daemon=True).start()
        worker=threading.Thread(target=capture,daemon=True)
        worker.start()
        signal.signal(signal.SIGTERM,lambda *_:exit())
        Server(('192.168.1.88',8088),Web).serve_forever()
    finally:
        done.set()
        if moving:
            with lock: finish(active)
        if 'worker' in globals(): worker.join(timeout=1)
        r.request_shutdown();r.wait_for_shutdown();r.destroy()
