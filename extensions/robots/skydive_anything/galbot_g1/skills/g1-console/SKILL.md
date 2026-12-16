---
name: g1-console
description: Modify, deploy and verify the Sim Robot web console (192.168.1.88:8088) — a single-screen page with three equal-size camera views (click to fullscreen), arm/head/waist/chassis press-and-hold buttons, deployed by scp + systemctl on the simulated robot host. Use when changing this console's backend motion primitives (tool / joint / base), its front-end buttons and layout, its HTTP protocol, when debugging why a button does nothing, or when the robot host is stuck in ABNORMAL_MODE / a camera dropped off USB.
description_zh: 修改、部署和验证仿真操控台（192.168.1.88:8088）。当需要改按钮、改运动原语（末端 / 关节 / 底盘）、改接口协议、调排版，或排查"按钮没反应"、关节数据为空、相机掉线时使用。
version: "1.1.0"
---

# 仿真操控台：操作手册

本目录（Mac 侧）是源码，仿真端在 `galbot@192.168.1.88:~/g1-web/` 上运行同一份代码。
改完必须部署到仿真端并实测，只改本地等于没做。
面向操作者（不是开发者）的使用说明在同级 `../g1-console-user/SKILL.md`，有人问"按钮怎么用/为什么不动"时优先给那份。

## 0. 一分钟上手

```bash
cd <控制台源码目录>
python3 -m unittest test_actions            # 15 项，必须先全绿
node --check app.js                         # 前端语法

# 动手前先确认仿真端是工作模式（见 §9，异常模式改了也没用）
ssh -o BatchMode=yes galbot@192.168.1.88 \
  'grep -o "Cur mode:[A-Z_]*" /userdata/log/hpu_launcher/hpu_launcher.INFO | tail -1'

scp -o BatchMode=yes app.js index.html hold.py jog.py server.py test_actions.py \
    galbot@192.168.1.88:~/g1-web/
ssh -o BatchMode=yes galbot@192.168.1.88 \
    'cd ~/g1-web && python3 -m unittest test_actions 2>&1 | tail -3 && systemctl --user restart g1-web && sleep 3 && systemctl --user is-active g1-web'
curl -s -H 'Host: 192.168.1.88:8088' http://192.168.1.88:8088/state | head -c 200
```

仿真端只用 `python3`（3.8），不要引入新依赖；服务以 `Restart=always` 常驻。
`python3 -m unittest` 在 Mac 与仿真端都要跑；只改前端时至少跑 `node --check`。

### 从压缩包冷启动（新会话接手时）

拿到 `g1-web-console.zip` 后，先解开到一个工作目录（Mac 侧即源码目录），再确认仿真端已有目标目录与服务：

```bash
unzip g1-web-console.zip -d <工作目录>                # 得到 skydive/ 同名目录
cd <工作目录>/skydive
ssh -o BatchMode=yes galbot@192.168.1.88 'ls ~/g1-web/ ; systemctl --user is-active g1-web'

# 仿真端还没有服务时，一次性安装（只需做一次）
scp -o BatchMode=yes g1-web.service galbot@192.168.1.88:~/g1-web/
ssh -o BatchMode=yes galbot@192.168.1.88 \
  'mkdir -p ~/.config/systemd/user && cp ~/g1-web/g1-web.service ~/.config/systemd/user/ \
   && systemctl --user daemon-reload && systemctl --user enable --now g1-web'
```

`~/g1-web/` 是仿真端运行目录，与本地源码同名文件一一对应；`g1-web.service` 依赖 `source /home/galbot/setup_galbo_env.sh` 提供 SDK 的 PYTHONPATH，缺这个脚本服务起不来。
服务是 **user 级**（`systemctl --user`），不是系统级；不要用 `sudo systemctl` 管它。

## 1. 系统拓扑

```
浏览器(192.168.1.99) ──HTTP──> server.py(192.168.1.88:8088) ──SDK──> SDK 机器人对象
                                   │
                                   ├─ capture() 线程：4 路相机 → frames{} → GET /cam/N
                                   ├─ watch_hold / watch_joint / watch_base 线程：按住期间发轨迹/速度
                                   └─ actions.log（RotatingFileHandler，1 MB × 3）
```

- 端口 8088；`HOST` 常量固定 `192.168.1.88:8088`，请求头 `Host` 不匹配直接 403。
- POST 还要求 `Origin: http://192.168.1.88:8088`、`Content-Type: application/json`、body < 2048 字节。
- `Server.verify_request` 只接受来源 IP `192.168.1.99`（Mac 的网线地址）。换机器要改 `CLIENT`。
- 服务单元 `~/.config/systemd/user/g1-web.service`，`WorkingDirectory=%h/g1-web`，启动脚本会 `source /home/galbot/setup_galbo_env.sh`。

## 2. 代码地图

| 文件 | 职责 |
|---|---|
| `server.py` | HTTP 服务、状态聚合、雅可比逆解 `solve()`、按压生命周期 `action()`、三个 watch 线程、夹爪 |
| `hold.py` | 按压租约 `Lease` 与三类运动：`Hold`(末端)、`JointHold`(关节)、`BaseHold`(底盘)；参数常量都在文件头 |
| `jog.py` | 末端指令校验 `validate()`、双臂末端坐标采样 `sample()`；`inspect_path/watch` 是历史遗留，未被调用 |
| `app.js` | 页面全部逻辑：画面拉流、按钮生成、按压 pointer 事件、轮询 `/state`、渲染 |
| `index.html` | 结构与全部样式（无构建步骤，直接静态服务） |
| `test_actions.py` | 用 Mock 对象跑 `action()`/`watch_*`，不加载真 SDK |
| `check.py` | 一次性试算脚本，不参与服务 |
| `incident-*`、`gripper-release` | 历史归档与回滚副本，**不要改、不要部署** |

关键符号：
- `server.solve(a, axis, step)`：几何雅可比（base_link），但**目标方向取自末端姿态**（`axes_of()` 的四元数列向量）。轴 0–2 是沿工具 X/Y/Z 平移，轴 3–5 是绕工具 X/Y/Z 旋转；旋转时线速度行乘 0.2 做软约束、目标线速度为 0，残差也只检查角速度行。**不要退回"只解 3 行角速度"的写法**——那样末端会在旋转时每秒漂移约 55 mm；也不要退回 base 系轴，那会让"前"跟着机身而不是夹爪。
- `server.plan(d)`：`jog.validate` → 采样末端 → 逆解 → URDF 限位夹紧 → 返回 `(origin, q, target)`。
- `hold.segment(...)`：一条 11 点、`period` 秒的轨迹，速度前馈 `(target-q)/period`，**不要置零**，否则每段都停顿。
- `finish(h, reason, force)`：置 `h.done`、`active=None`、`busy=clock()+.45`，底盘先 `h.stop(r)` 归零，再 `stop_trajectory_execution()`。

## 3. HTTP 协议

### GET
| 路径 | 说明 |
|---|---|
| `/` `/app.js` | 页面与脚本 |
| `/cam/0..3` | 0=头部左目 1=左腕 2=右腕 3=头部右目；超过 0.55 s 或时间戳不新鲜返回 503 |
| `/state` | 关节 `q/velocity/effort`、`poses`(末端 7 维)、`widths`、`gripping`、`battery`、`odom`、`limits`、`armed`(恒 true)、`last_result`、`mode_record`，附 `stamp`、`motion_disabled`、`fault_text`、`moving` |
| `/sdk` | SDK 方法目录（只读文档） |

### POST `/action`
通用字段：`op`。`begin` 额外需要 `group/kind/axis/step/speed`，`pulse/release` 需要 `id`。
`token` 前端随便填（当前是 `local`），服务端**不再校验**；`stamp` 仅在 `GUARD=True` 时校验。

| op | 作用 | 说明 |
|---|---|---|
| `begin` | 建立一次按压 | 返回 `{id, stamp, msg}`；`moving=True`。**新的 begin 会直接抢占旧按压**（finish 旧 hold），不受冷却阻塞——这是"按钮没反应"的根治点 |
| `pulse` | 续租 + 取进度 | 返回 `{stamp, mm, unit}`；`seq` 必须严格 +1，间隔 < 0.2 s |
| `release` | 结束按压 | 返回 `{msg}`；底盘会先发零速 |
| `stop` | 立即停止 | 等同 `release(force)`，松开/失焦/Esc 都走这里 |
| `lock` | 停止并清状态 | 与 `stop` 类似，不强制停止轨迹 |
| `gripper` | 夹爪 | `{side:'left'|'right', width:0..0.1}`（米，即 0–100 mm）；`moving` 时拒绝 |
| `preview` | 只试算 | 前端未使用 |
| `arm` | 旧解锁握手 | 前端已不再调用，保留兼容 |

`begin` 三种运动：
- `kind='tool'`：`group` 必须是 `left_arm|right_arm`；`axis` 0=X 1=Y 2=Z（`step=±1` 表示 ±1 mm），`axis` 3=横滚 4=俯仰 5=偏航（`step=±1` 表示 ±1 个旋转步长，单位为弧度，由 `ROT_SCALE` 换算）。
- `kind='joint'`：`group='head'`（2 关节）、`'leg'`（5 关节）或 `left_arm/right_arm`（7 关节，目前只开放 `axis=6` 即 J7 单轴点动），`axis` 是组内下标。单轴点动可以逐关节验证，也用来给冗余臂补回第 7 轴。
- `kind='base'`：`group='base'`，`axis` 0=前后 1=左右平移 2=转向。

## 4. 运动原语参数（`hold.py` 文件头，可用环境变量覆盖）

| 常量 | 值 | 含义 |
|---|---|---|
| `PERIOD` | 1.0 (`G1_PERIOD`) | 末端每段轨迹时长；实测 1.0 s 才能覆盖 0.5–100 mm/s 全档位 |
| `STEP_CAP` | 40 (`G1_STEP_CAP`) | 单段最长 40 mm，短段会让控制器一直处于加速段、实际速度远低于目标 |
| `DUTY` | 1.0 (`G1_DUTY`) | 上一段的实际完成比例补偿，1.0 表示不补偿 |
| `LEASE` | 0.2 s | 按压续租窗口，超时自动停 |
| `MIN/MAX_SPEED` | 0.5 / 100 mm/s | 速度滑块对数映射到该区间 |
| `ROT_SCALE` | 0.01 | 1 mm/s ↔ 0.01 rad/s，旋转时 `step = speed*ROT_SCALE*PERIOD` |
| `JOINT_PERIOD` | 0.5 s | 关节段时长 |
| `JOINT_RATE` | head .18/.15，leg yaw .11、lift .04，臂 J7 .15 | rad/s；**控制器实际约按 2 倍跟踪**，故取目标速率的一半 |
| `BASE_PERIOD` | 0.1 s | 底盘速度重发周期 |

关节到组内实际轴的对应（来自 URDF `galbot_one_golf_cali_user.urdf`）：
- 头部：`head_joint1`=转向，`head_joint2`=俯仰。
- 腰部：`leg_joint4`=转向，`leg_joint1`=前后俯仰，`leg_joint5`=侧倾，`leg_joint2`/`leg_joint3`=升降链。
- 限位由 `server.limits` 从 URDF 读取，每次下发前留 0.01 rad 余量；越界返回「已到限位」。

底盘调用 `r.set_base_velocity([vx,vy,vz],[wx,wy,wz],LEASE*2)`：`v = speed/1000` m/s，转向 `w = speed*ROT_SCALE` rad/s。松开时 `BaseHold.stop()` 必须发全零，否则会持续运动。

## 5. 按压时序（前端 ↔ 后端）

```
pointerdown → POST begin            → {id, stamp}
             POST pulse seq=1       → {stamp, mm, unit}   每 50 ms 一次
             ...                    → 续租 deadline = now + 0.2
pointerup / 移出 / 失焦 / Esc / 隐藏 → POST release → 服务端 finish()
```

- 前端 50 ms 一拍，服务端 `LEASE=0.2`，所以丢两三拍才会停。
- `pulse` 的 `stamp` **必须用服务端上一次返回的值**，不能用浏览器 `Date.now()`（两台机器时钟差几秒就会一路「信号过期」）。
- `seq` 严格递增，重放会报「按压信号超时或重复，请松开」。

## 6. 前端结构与扩展约定

布局（`index.html`）：`header` + 三列 `main`。
- 左列 `#leftPanel`：左臂卡片 + 头部 + 腰部。
- 中间 `.stage`：2×2 网格，三路 `figure`（`.views{display:contents}` 让 figure 直接参与网格）+ 第四个格子 `.readout`（状态/指标）。三画面必须等大，`img{object-fit:contain}`。
- 右列 `#rightPanel`：右臂卡片 + 底盘 + 操作记录（`#log`/`#records`）。
- `#panel{display:contents}` 是事件委托容器，`app.js` 的三个监听器挂在它上面，**不要删这个 id**。

按钮全部由 `app.js` 的 `draw()` 生成，靠 `data-*` 区分动作，`pointerdown` 里统一分支：

| 属性 | 值格式 | 来源 |
|---|---|---|
| `data-cmd` | `轴,步长`，如 `3,-1` | `rotRow()`，双臂旋转 |
| `data-joint` | `组,轴,步长`，如 `leg,3,1` | `jointRow()`，头部/腰部 |
| `data-base` | `轴,步长`，如 `0,1` | `baseRow()`，底盘 |
| `data-arm` | `left_arm/right_arm` | 平移 pad 按钮 |
| `data-grip` | `left/right` + `data-w=0|100` | 夹爪闭合/张开 |

改按钮只需要动 `draw()` 与 `rotRow/jointRow/baseRow`；`mode()` 会自动按 `[data-cmd],[data-joint],[data-base]` 统一下发 disabled 状态。

已知约束：
- 点画面会进全屏（`figure.onclick` → `requestFullscreen`，`:fullscreen` 时 `object-fit:contain`、再点或 Esc 退出），`cursor:zoom-in` 是刻意保留的。**不要再改回不可放大**。
- 按钮文案必须是能独立读懂的中文动词（「左转/抬头/前倾/上升/前进…」），不能只用 +/− 符号；两侧按钮当前共 50 个（每臂 8 平移 + 6 夹爪/旋转 + 2 个 J7 + 头部 4 + 腰部 8 + 底盘 6），改完要复核无文字截断（`scrollWidth <= clientWidth`）。

## 7. 验证

### 单元测试（本地 + 仿真端都要跑）
```bash
python3 -m unittest test_actions -v
```
`test_actions.py` 用 `ast` 从 `server.py` 里抽 `require/cancel/finish/action/plan/watch_*` 执行，注入 Mock 对象，因此**新增顶层函数要同步加进那个 `fn` 名单**，否则测试里 `NameError`。

### 按压探针（按住 N 拍后松开，比手点更快定位）
```bash
scripts/probe.sh head  joint 0  1 head  6   # 头部转向
scripts/probe.sh leg   joint 3  1 leg   6   # 腰部转向
scripts/probe.sh base  base  0  1 odom  10  # 底盘前进
scripts/probe.sh left_arm tool 3 1 left_arm
```
脚本会打印 `before / hold / after` 关节向量，`after` 与 `before` 的差值就是实际行程。

### 浏览器复核清单
1. `#panel` 内按钮数 = 50，`disabled` = 0。
2. 三个 `figure` 尺寸完全相同，中间列宽度明显大于两侧。
3. 无横向滚动（`scrollWidth <= clientWidth`）。
4. 点画面进全屏、再点或 Esc 退出，退出后三格恢复等大。
5. 控制台无 JS 报错。

## 8. 故障对照

| 现象 | 原因 / 处理 |
|---|---|
| 点按钮无反应、大片按钮发灰 | 旧 hold 残留让 `moving` 常真。服务端 `begin` 已改为抢占式；前端 `mode()` 也**不要**再把 `state.moving` 计入 `busy`，否则别的标签页一按住，本页全部按钮变灰 |
| `信号过期` | `pulse` 的 `stamp` 用了浏览器时间，改用 `begin`/`pulse` 返回值 |
| `按压已结束` | `id` 已失效（另一个页面 stop / 超时），重新按下即可 |
| `轨迹未确认` | SDK `ControlStatus` 非 SUCCESS，查 `actions.log` 与运行模式 |
| `接近奇异位形，请换方向` | 逆解残差 > 8%，换轴或换姿态 |
| 旋转按钮动了但方向看不懂 | 轴 3–5 绕的是夹爪自身 XYZ；如果操作者按机身方向理解，先让他看夹爪朝向再判断 |
| 横滚/俯仰时 J7 几乎不动 | 绕工具 X/Y 本来就不需要绕工具 Z 的 J7，由 J5/J6 承担；J7 在「偏航」和 J7 按钮上主导 |
| 旋转时整条臂甩动、末端大幅平移 | `solve()` 旋转分支的位置软约束被删了（线速度行权重 0.2、目标为 0） |
| 某个关节在某个方向上几乎不动 | 7 轴冗余臂只做 6 维末端任务，最小范数解自动分配；属正常，需要单轴点动就加 `kind='joint'` 入口 |
| 腰部升降时躯干前后漂 | 走单关节 `leg_joint2`，多关节联动才能竖直升降，属已知限制 |
| 底盘松手还在走 | `finish()` 里 `hasattr(h,'stop')` 分支被删了，或 `release` 没走 `finish` |
| 关节动作比设定快一倍 | 控制器同时跟位置和速度，`JOINT_RATE` 要按目标值减半 |

## 9. 平台侧故障（不是页面问题，别去改代码）

页面报「关节数据不可用」、`/state` 的 `q` 四组全为空时，先判断是**整机 bringup 没起来**，不是前端或 `server.py` 的 bug。

```bash
# 1. 看模式与已拉起的服务
ssh -o BatchMode=yes galbot@192.168.1.88 \
  'grep -o "Cur mode:[A-Z_]*" /userdata/log/hpu_launcher/hpu_launcher.INFO | tail -1;
   grep -o "process_list:.*" /userdata/log/hpu_launcher/hpu_launcher.INFO | tail -1'
# 2. 看关节数据源是否在收帧
ssh -o BatchMode=yes galbot@192.168.1.88 'cd /userdata/log/embosa && tail -12 *_robot_state_publish_*statistics.log'
```

- 正常：`Cur mode:WORKING_MODE`，`process_list` 有 **18 项**（含 `front_head_camera_capture`、`left_arm_camera_capture`、`right_arm_camera_capture`、`galbot_fusion_main`、`swallows`、`Perception_Algorithm_Service`、`service_motion_plan`、`service_navigation_plan`）。
- 异常：`Cur mode:ABNORMAL_MODE`，只剩 8 项基础服务（`data_backflow_service disk_manager galbot_vtn_service localization_server robot_state_publish service_lidar_capture tcp_server` + 一个），关节统计 `Recv Count 0`。

**触发原因（真实踩过，务必避免）**：`kill` 任何 launcher 的子进程（`robot_state_publish` / `swallows` / 相机采集）→ launcher 判定服务异常 → 通过 embosa 向下位机 xcu 发 `mode_type:7` → 整机进 `ABNORMAL_MODE` 并杀光动态进程。

**恢复只有一条路：断电池重启**（软 `reboot` 无效，异常状态持久化在下位机）。

1. `sudo shutdown -h now`（远程无法执行，`sudo -n` 要密码）。
2. 关电池总开关或拔电池插头，等 30 秒。
3. 上电开机，等约 2 分钟（头部相机固定等待 88 s 让设备稳定）。
4. 复核 `WORKING_MODE` + 18 项 `process_list` + `/state` 关节有值。

安全操作边界：
- 要重启就重启整个 `launcher.service` 或页面服务 `systemctl --user restart g1-web`，**不要点杀子进程**。
- `launcher.service` 以 `galbot` 用户运行，`kill` 主进程（`hpu_launcher`）会触发 systemd `Restart=always` 自动重拉；若卡在 `deactivating (stop-sigterm)`，是 `galbot_vtn` 不响应 SIGTERM，`kill -9` 它即可完成停止。

### 相机单独掉线（`/cam/N` 返回 502/503，其它路正常）

先分清是**页面**、**进程**还是**USB**：

```bash
# 设备是否在总线上（D405 应为两台 8086:0b5b）
ssh -o BatchMode=yes galbot@192.168.1.88 'lsusb | grep -i 8086'
# 采集进程是否存在、日志是否在刷初始化失败
ssh -o BatchMode=yes galbot@192.168.1.88 \
  'ps -eo pid,etime,cmd | grep right_arm_camera_capture | grep -v grep;
   ls -t /userdata/log/right_arm_camera_capture/Info_*.log | head -1 | xargs tail -20'
```

| 现象 | 结论 |
|---|---|
| `lsusb` 只有一台 8086:0b5b | 相机已从 USB 总线消失 → 物理问题，重新插紧/换 USB3 口/换线 |
| 两台都在，日志刷 `xioctl(VIDIOC_S_FMT) failed, errno=5` 或 `S_EXT_CTRLS ... Invalid argument` | 带宽或接触不良，优先换 USB3 口，避开与另一台共用 HUB |
| 两台都在且无报错，只是 `/cam/N` 503 | 帧不新鲜，等几秒或重启 `g1-web` |

插好后**不需要重启任何东西**：launcher 会自动重拉采集进程，`/cam/N` 几秒内恢复 200。**绝对不要**为了恢复相机去 `kill` 采集进程——那会触发上面的 `ABNORMAL_MODE`。

## 10. 硬约束（用户明确要求，不要"好心"改回去）

1. **不做安全软拦截**：`server.GUARD=False`、`hold.GUARD=False`。不要恢复故障文件、联锁、二次确认。
2. **不要解锁/锁定流程**：没有 token 握手，`state.armed` 恒 true，按钮连接上即可用。
3. **界面统一仿真口径**：页面名称固定 `Sim Robot`，界面文案不要出现指向真实设备的字样或提示。
   注意这条**只管页面与界面文案**；README、skill 等文档里可以也应该写明「这套工具直接驱动 Galbot G1 真机」，
   否则新人会误以为它只是模拟器（见根目录 README「能控制真机吗」一节）。
4. **单屏、画面尽量大、三画面等大**，按钮分列左右两侧且按功能分组（左：左臂/头部/腰部；右：右臂/底盘/记录）。
5. **中文交互**，回答直接给结论，不写过程性铺垫；不要用 emoji。
6. 每次改动都要：本地测试 → 部署 → 仿真端测试 → 实测/浏览器复核 → 用一句话汇报结果和限制。

## 11. 新增一个控制按钮的标准流程

1. 后端能不能动：先确认对应关节名/接口（`limits`、SDK pyi 在 `~/Documents/GalbotSDK/.../g1/__init__.pyi`）。
2. `hold.py` 加/改原语类，沿用 `Lease` 的续租语义；`server.py` 的 `action()` 里按 `kind` 或 `group` 分支，配一个 `watch_*` 线程。
3. `jog.validate` / 新校验函数只放行预期字段，非法值直接 `ValueError`（会以 400 返回给页面）。
4. `app.js` 生成按钮并给 `data-*`；样式在 `index.html`，文案用完整中文动词。
5. `test_actions.py` 补一条用例（Mock 返回值要覆盖新 group 的关节数量），本地跑通。
6. 部署、`scripts/probe.sh` 实测、浏览器复核按钮可用且文字不截断。

## 12. 与 RoboTenon 扩展的关系

`extensions/robots/skydive_anything/galbot_g1/` 是把同一套运动内核包成 RoboTenon 站点扩展的产物
（Body driver + EnvironmentAdapter），**不动主控制台代码**，两者共用运动学但不要同时运行（SDK 单连接）。
改运动算法时两边都要同步：`kin.py` 对应本目录的 `server.solve()`，`driver.py` 对应 `hold.Hold/JointHold/BaseHold`。
那套扩展的验收命令：

```bash
cd extensions/robots/skydive_anything/galbot_g1
python3 -m unittest discover -s tests     # 22 项，无需硬件
python3 -m galbot_g1.smoke --fake         # 5 项检查
```

扩展**不依赖 RoboTenon**，只装 `numpy` 就能独立启动：

```bash
python3 -m galbot_g1 status --fake                  # 打印一次观测
python3 -m galbot_g1 smoke --endpoint 192.168.1.88  # 真机核对（会动，先清场）
python3 -m galbot_g1 serve --port 8090              # HTTP：GET /state /health，POST /action /stop
```

`serve` 默认只绑 `127.0.0.1`，忙时并发动作返回 409，非法参数 400、SDK 失败 502；
它和主控制台**共用同一个 SDK 连接约束**，同一台机器人只能留一个在跑。

## 13. 禁止事项

- 不要修改或部署 `incident-*`、`gripper-release` 等历史目录。
- 不要为了省事跳过 `stop`/`release` 链路；`finish()` 必须先失效 `active` 再发停止指令。
- 不要把任何密钥、token、真实设备序列号写进仓库或页面。
- 不要在机器人上 `kill` launcher 的子进程或改 `mode_service_config_default.toml`，会让整机锁进 `ABNORMAL_MODE`，只能断电池恢复（见 §9）。
- 不要在没有实测的情况下宣称"已验证"；探针和浏览器复核对不上时以实测为准。
