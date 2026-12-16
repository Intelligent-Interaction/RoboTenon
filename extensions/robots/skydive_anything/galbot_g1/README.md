# Galbot G1 extension for RoboTenon [readme中操作流程适用于其他本体]

把 Galbot G1 接进 [RoboTenon](https://github.com/Intelligent-Interaction/RoboTenon) 的站点扩展。
提供两样东西：**Body**（执行动作）和 **EnvironmentAdapter**（提供观测）。不修改 RoboTenon 主仓库任何代码。

这份代码来自一个已经跑通的单屏操控台（按压式 web 控制台）。运动学、限位、分段下发、停止链路都是实测过的，
这里只是把它的**运动内核**换成框架的接口形状，算法本身没有重写。

**不装 RoboTenon 也能用**：`galbot_g1` 包不 import 框架，自带 `status` / `smoke` / `serve`
三个命令，只要 `numpy` 就能直接驱动机器人，见第 2 节。

## 目录

```
extensions/robots/skydive_anything/galbot_g1/
├── pyproject.toml
├── README.md                     ← 本文件
├── galbot_g1/
│   ├── __init__.py               不 import robotenon，可当普通库用
│   ├── actions.py                Action payload 的校验与归一化（唯一入口）
│   ├── kin.py                    纯数学：雅可比、阻尼逆解、限位夹紧、分段采样
│   ├── robotio.py                SDK 封装 + 假机器人 + 相机帧缓存
│   ├── driver.py                 运动原语：execute / stop / health / close
│   ├── body.py                   @register_body("galbot-g1" / "galbot-g1-fake")
│   ├── env.py                    @register_environment("galbot-g1-env")
│   ├── cli.py                    独立入口：status / smoke / serve
│   ├── __main__.py               python -m galbot_g1
│   └── smoke.py                  不依赖框架的干跑脚本
├── configs/
│   ├── bodies.json               Body 配置（可直接被框架读取）
│   ├── envs.json                 Environment 配置
│   └── graph.template.json       最小执行-观测环路模板，需替换策略节点
├── skills/
│   ├── g1-console/SKILL.md        维护者文档：架构、部署、参数、故障处理
│   └── g1-console-user/SKILL.md   操作者文档：页面怎么用、按钮含义
├── console/                      网页控制台（上游仓库在这个子目录；本地版对应仓库根目录）
│   ├── server.py                 HTTP 服务、逆解、按压生命周期、相机线程
│   ├── hold.py / jog.py          运动原语与末端指令校验
│   ├── app.js / index.html       页面逻辑与样式，无构建步骤
│   ├── test_actions.py           动作通道单测，Mock 掉 SDK
│   ├── g1-web.service            user 级 systemd 单元
│   └── docs/
│       ├── mock_server.py        本地预览（合成数据）
│       └── assets/               README 截图
└── tests/
    ├── test_galbot_g1.py         16 项，无需硬件、无需框架
    └── test_cli.py               6 项，CLI 与 HTTP 接口
```

## 1. 先跑最小验证（不需要框架，不需要硬件）

```bash
cd extensions/robots/skydive_anything/galbot_g1
python -m unittest discover -s tests -v     # 22 项
python -m galbot_g1.smoke --fake            # 5 项检查
```

预期输出：

```
tool X move               0.0040    0.0040 m  PASS
tool Z rotation           5.7126    5.7300 deg  PASS
rotation tip drift        0.0004    0.0000 m  PASS
head yaw                  0.0500    0.0500 rad  PASS
right gripper width       0.0200    0.0200 m  PASS
5/5 checks passed
```

`--fake` 用的是一个 7 自由度串联链的假机器人（`robotio.FakeRobotIO`），
它有真实的正运动学和非平行关节轴，所以雅可比是满秩的，旋转轴走的是和真机完全相同的求解路径。
**它不是物理仿真**，只用来验证「动作 → 雅可比 → 分段 → 观测」这条链没断。

## 2. 不装 RoboTenon 怎么用

两条路，按你要不要网页选：

| 路线 | 入口 | 适合 |
|---|---|---|
| 网页控制台 | 部署控制台源码（上游仓库在 `console/`，本地即仓库根目录那套文件），浏览器开 `http://192.168.1.88:8088/` | 手动摆位、演示、现场排查 |
| CLI / JSON 服务 | `python -m galbot_g1 status / smoke / serve` | 脚本、别的框架、自动化 |

两者共用同一套运动学（`hold.py` 与 `galbot_g1/kin.py` 同源），
但**同一台机器人同时只能跑一个**——SDK 只允许一条连接。

![操控台整页](console/docs/assets/console-laptop.png)

### 2.1 路线一：网页控制台（部署 + 打开）

网页前端不在 Python 包里，是控制台目录（上游仓库为 `console/`）下的静态文件加一个 3.8 的 HTTP 服务：

| 文件 | 作用 |
|---|---|
| `console/server.py` | 8088 端口服务：状态聚合、雅可比逆解、按压生命周期、三路相机、夹爪 |
| `console/hold.py` / `console/jog.py` | 运动原语（末端 / 关节 / 底盘）与末端指令校验 |
| `console/app.js` / `console/index.html` | 页面全部逻辑与样式，无构建步骤 |
| `console/g1-web.service` | user 级 systemd 单元，`Restart=always` |
| `console/docs/mock_server.py` | 本地预览服务（合成数据，不会动） |
| `console/README.md` | 完整操作说明、按钮速查、故障对照 |

部署到机器人（源码在本仓库，运行目录是机器人上的 `~/g1-web/`）：

```bash
# 1. 拷代码
scp -o BatchMode=yes console/server.py console/hold.py console/jog.py \
    console/app.js console/index.html console/test_actions.py \
    galbot@192.168.1.88:~/g1-web/

# 2. 机器人侧先自测，再重启服务
ssh -o BatchMode=yes galbot@192.168.1.88 \
    'cd ~/g1-web && python3 -m unittest test_actions 2>&1 | tail -3 \
     && systemctl --user restart g1-web && sleep 3 && systemctl --user is-active g1-web'

# 3. 确认服务在跑
curl -s -H 'Host: 192.168.1.88:8088' http://192.168.1.88:8088/state | head -c 200
```

机器上还没有服务时，先装一次：

```bash
scp -o BatchMode=yes console/g1-web.service galbot@192.168.1.88:~/g1-web/
ssh -o BatchMode=yes galbot@192.168.1.88 \
  'mkdir -p ~/.config/systemd/user && cp ~/g1-web/g1-web.service ~/.config/systemd/user/ \
   && systemctl --user daemon-reload && systemctl --user enable --now g1-web'
```

**打开网页：`http://192.168.1.88:8088/`**（顶栏出现「● 已连接」、三路画面有图即可操作）

- 服务端只放行来源 `192.168.1.99`，同时核对 `Host` 与 `Origin`；换电脑要改 `console/server.py` 顶部的 `CLIENT` 常量。
- 机器人自带 `python3`（3.8）加 `numpy` 就能跑，SDK 由 `setup_galbo_env.sh` 提供，不要引入新依赖。
- **必须平铺到 `~/g1-web/`**：`console/server.py` 用相对路径读 `Path('index.html')` / `Path('app.js')`，
  服务单元也以 `~/g1-web` 为工作目录；把 `console/` 整个目录拷成 `~/g1-web/console/` 会起不来。
- 按住即动、松开即停：没有解锁流程，`Esc`、移出按钮、失焦都会立刻停，「■ 停止」优先于一切按压。
- 服务是 user 级（`systemctl --user`），不要用 `sudo systemctl` 管它。
- 想先离线看界面：`python3 console/docs/mock_server.py --port 8123` 然后开 `http://127.0.0.1:8123/`。

![左侧控制列](console/docs/assets/console-controls.png)

![三路画面与读数](console/docs/assets/console-views.png)

### 2.2 路线二：CLI / JSON 服务

只装了 `numpy` 就能用，适合脚本、自动化，或把 G1 挂到别的框架上。

```bash
cd extensions/robots/skydive_anything/galbot_g1
python -m pip install -e .        # 得到 galbot-g1 命令；不装也能用 python -m galbot_g1
```

三个子命令：

| 命令 | 作用 |
|---|---|
| `galbot-g1 status` | 打印一次完整观测（四组关节角、末端位姿、夹爪、相机、模式），JSON |
| `galbot-g1 smoke` | 依次执行五个原语并核对结果，退出码 0 表示全过 |
| `galbot-g1 serve` | 起 HTTP 服务，把 execute / stop / snapshot 暴露成 JSON 接口 |

公共参数：`--fake`（假机器人，不需要硬件）、`--endpoint`（机器人地址，仅记录用途）、
`--urdf`（覆盖 URDF 路径）、`--period`（单段时长，默认 1.0 s）、`--no-cameras`。

```bash
galbot-g1 status --fake                        # 先在本地看数据结构
galbot-g1 smoke --endpoint 192.168.1.88        # 在机器人上做真机核对
galbot-g1 serve --host 0.0.0.0 --port 8090     # 默认只绑 127.0.0.1:8090
```

### 2.3 serve 的接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | `{"ready", "degraded", "message"}` |
| GET | `/state` | `{"mode", "health", "snapshot"}`，与 Environment 的观测同构 |
| POST | `/action` | 请求体就是一个 action payload，字段见第 3 节 |
| POST | `/stop` | 立即中止当前动作，底盘速度归零 |

```bash
curl -s localhost:8090/state | head -c 200
curl -s -X POST localhost:8090/action -H 'Content-Type: application/json' \
  -d '{"primitive":"tool","group":"left_arm","axis":0,"delta":0.002,"speed":0.01,"segments":2}'
curl -s -X POST localhost:8090/stop
```

- 同一时刻只跑一个动作：忙的时候新来的 `POST /action` 立刻返回 **409**，不排队、不抢断。
- 参数不合法 → **400**，原因在 `error` 字段；SDK 侧失败 → **502**；未知路径 → **404**。
- 请求体上限 64 KB。接口没有鉴权，所以默认只绑回环地址；要对局域网开放请自己加防火墙规则。
- 同步实现，一次动作占一个线程，不要当高并发网关用。

## 3. Action 规范

所有量都是国际单位：米、弧度、秒。`Action.payload` 里必须有 `primitive`。

| primitive | 字段 | 说明 |
|---|---|---|
| `tool` | `group`=left_arm/right_arm，`axis` 0-5，`delta`，`speed`，`segments` | axis 0-2 沿**工具自身** X/Y/Z 平移（米），3-5 绕工具自身轴旋转（弧度） |
| `joint` | `group`=head/leg/left_arm/right_arm，`index`，`delta`，`speed`，`segments` | 单关节增量（弧度）；只放开已标定的关节，见 `actions.JOINT_RATE` |
| `base` | `axis` 0-2，`speed`，`sign`，`duration_s` | 0 前后、1 左右平移（米/秒），2 转向（按 `ROT_SCALE` 折算成弧度/秒） |
| `gripper` | `side`=left/right，`width` | 宽度，米，0–0.1 |
| `stop` | — | 等价于中断 |

```json
{"primitive": "tool", "group": "left_arm", "axis": 0, "delta": 0.002, "speed": 0.010, "segments": 2}
```

- `segments` 表示连续下发几段，一段是一次有界的轨迹，**中断只会落在段与段之间**，不会切在半段里。
- 每段的时长按 `min(period_s, |delta|/speed, 40mm/speed)` 自动缩短，保证命令行速度就是实际速度，
  同时单段不超过 40 mm（更长的段会让控制器一直处于加速段，实际速度远低于设定值）。
- 如果 `delta` 在 `segments × period_s` 内以 `speed` 走不完，会直接报
  `delta 超出可执行行程`，而不是偷偷加速。这时请在策略侧把动作拆成更多 chunk。
- 平移用「工具自身坐标」，不是机身坐标：夹爪朝下时「前」是夹爪自己的前方。

## 4. 装进 RoboTenon

```bash
# 在 RoboTenon 仓库根目录，用它的 Python 3.10 环境
python -m pip install -e .
python -m pip install -e extensions/robots/skydive_anything/galbot_g1
```

把两个配置里的字段合并进你的运行配置（文件名是框架文档里的 `body_configs.json` / `envs_configs.json`）：

```json
{"config_version": 1,
 "plugin_bodies": ["galbot_g1.body"],
 "bodies": [{"id": "body_g1", "name": "galbot-g1", "kind": "robot",
             "params": {"endpoint": "192.168.1.88", "period_s": 1.0}}]}
```

```json
{"config_version": 1,
 "plugin_environments": ["galbot_g1.env"],
 "environments": [{"id": "galbot_g1", "name": "galbot-g1-env", "version": "0.1.0",
                   "params": {"io_kind": "sdk", "cameras": true}}]}
```

- `plugin_bodies` / `plugin_environments` 是可导入的模块路径，安装后注册就生效。
- `params` 只能是 JSON 可序列化的值；`driver` 这类对象由我们的 Body 自己按 params 构造，
  **不需要** 通过 `runtime=` 注入。
- 一个进程只允许一个启用的 Body，多开会在启动时直接失败。
- `name` 换成 `galbot-g1-fake` 就能在没有硬件的情况下跑通整条图。
- `configs/graph.template.json` 只是形状参考，`plan` / `judge` 要换成你自己的策略与判定模块；
  图字段的权威定义见 RoboTenon `docs/workflow.md`。

`Tenon run` 的具体参数以 `Tenon run --help` 为准，本扩展不改变 CLI。

## 5. 真机运行的两种架构

RoboTenon 要求 Python 3.10+，而 Galbot 镜像里是 3.8，所以要先选路线。

**路线 A：进程内（简单）**
在机器人上装一个 3.10 环境，把 RoboTenon 和本扩展一起装进去。
`bodies.json` 用 `galbot-g1`，`io_kind="sdk"`，Body 直接持有 SDK 连接。
需要机器人端有可用的 3.10 解释器（Ubuntu 20.04 aarch64 上要自行编译或用 conda）。

**路线 B：Body 分离（不动机器人的 Python）**
RoboTenon 跑在 Mac / 工作站，机器人上只跑一个 3.8 的 Body 服务，通过 UDS 通信。
框架文档明确支持 Env/Body/Monitor 作为进程外客户端（`ipc` / `uds`），源码里有现成的
`robotenon.services.ipc.JsonRpcServer` / `JsonRpcClient`，但没有 CLI 入口，需要自己写一个约 30 行的 host：

```python
# 机器人侧，python3.8
import asyncio
from robotenon.services.ipc import JsonRpcServer
from galbot_g1.driver import shared_driver
from galbot_g1.body import GalbotG1Body

async def main():
    body = GalbotG1Body(endpoint="", period_s=1.0)
    await body.start()
    server = JsonRpcServer(body, path="/tmp/galbot_g1_body.sock")   # 参数名以实际源码为准
    await server.serve_forever()

asyncio.run(main())
```

客户端侧在 `bodies.json` 里把 `name` 指到 `ipc` / `uds` 并提供 socket 路径即可。
本扩展的 `galbot_g1` 包本身兼容 3.8（`requires-python = ">=3.8"`），所以两条路线共用同一份代码。

## 6. 观测

`EnvironmentAdapter.observe()` 返回 `EnvironmentFeedback`：

- `observation.state`：`joints_rad`（四组关节角）、`tool_pose`（末端 `[x,y,z,qx,qy,qz,qw]`，米）、
  `gripper_width_mm`、`mode`（launcher 当前模式，仅诊断用）、`elapsed_s`。
- `observation.channels`：四路相机的**引用**（`galbot://camera/N` + `fresh` / `bytes` / `timestamp_ns`），
  顺序是 0 头部左目、1 左腕、2 右腕、3 头部右目。

原始像素留在 `driver.frames` 的缓存里（后台线程持续刷新），**不塞进 feedback**：
框架的消息上限是 8 MB，图像要走它的观测缓存/录像机制。
需要像素的 Tool 直接读 `driver.frames.get(index)["data"]`，并且必须先看 `fresh`，
过期帧不要当有效观测用。

## 7. 时长与超时（最容易踩的一条）

| 参数 | 位置 | 取值建议 |
|---|---|---|
| `period_s` | Body params | 1.0 s。低于 1 s 时 0.5–5 mm/s 这些低速档会明显跑不满 |
| `ActionChunk.max_duration_ms` | 生成 chunk 的地方 | **至少 2500**。默认 1000 装不下 0.5 mm/s 的一段（1 mm 要走 2 s），会直接 `deadline_exceeded` |
| `driver_timeout_s` | Body 内部，已设为 `max(8, 2*period_s)` | 低于 8 s 时，SDK 本身慢一点就会被判超时 |
| `control_rate_hz` | 固定 20 | 与控制台的 20 Hz 按压节奏一致 |

## 8. 已知限制

1. **假机器人不等于真机**：它验证接口与运动学，不验证动力学、碰撞、负载、相机画质。
2. **腰部「升降」会带一点前后位移**：走的是单关节（`leg` 的升降链），真机实测躯干会轻微前后变化。
   要竖直升降需要多关节联动，尚未实现。
3. **旋转是绕工具轴**，7 轴冗余臂做 6 维末端任务时，靠最小范数解自动分配关节，
   某个关节在某个方向几乎不动是正常现象；需要单独点动就用 `joint` primitive。
4. **一次只有一条连接**：Body 与 Environment 通过 `shared_driver()` 共用同一个 SDK 句柄。
   同一台机器人上不要再起第二个进程连 SDK，也不要和旧的控制台服务同时跑。
5. **没有额外的安全联锁**：这是沿用原控制台的行为（用户明确要求）。
   仍然保留的是：lease 超时停止、限位夹紧、`stop()` 先失效当前动作再发停止指令。
   RoboTenon 的 P3/P4 停止通路能用，因为 `stop()` 是完整实现的。
6. **不要 kill 机器人上的 launcher 子进程**（`robot_state_publish` / 相机采集 / `swallows`）。
   实测会让整机锁进 `ABNORMAL_MODE`，只能断电池恢复。详见原控制台的 skill 文档。

## 9. 验收清单

1. `python -m unittest discover -s tests` 22 项全过。
2. `python -m galbot_g1.smoke --fake` 5/5。
3. 真机：`python -m galbot_g1.smoke --endpoint 192.168.1.88`，确认
   - 工具平移与请求值偏差 < 2.5 mm；
   - 绕工具 Z 旋转约 5.7°、末端漂移 < 12 mm；
   - 头部单关节 0.05 rad；
   - 夹爪宽度与设定一致。
4. 框架侧：`summary.json` 里 `num_errors = 0`，trace 里有 Body 的 ack，
   `observation.state.joints_rad` 四组都有值，四路相机 `fresh=true`。
5. 中断：动作执行中调用 `interrupt`，应在当前段结束后停止，底盘速度归零。

## 10. 故障对照

| 现象 | 原因 / 处理 |
|---|---|
| `接近奇异位形，请换方向` | 逆解残差超过 8%，当前姿态在该方向上接近奇异；换轴或先调整姿态 |
| `已到限位` | 单关节已顶到 URDF 限位（留 0.01 rad 余量），反向操作 |
| `轨迹未确认` | SDK `ControlStatus` 非 SUCCESS；看机器人 `~/g1-web/actions.log` 与整机模式 |
| `找不到 URDF` | `urdf_path` 只存在于机器人镜像；本地只能用 `--fake` |
| `mode=ABNORMAL_MODE` | 整机没进工作模式，关节数据为空；断电重启，见上文限制 6 |
| 相机 `fresh=false` | USB 掉线或带宽不足；先 `lsusb` 看有两台 `8086:0b5b` 没有 |
| 动作被 `deadline_exceeded` | `max_duration_ms` 太小，按第 7 节调大 |
| `关节数据不可用` | 整机 bringup 未完成，不是本扩展的问题 |

## 11. 与旧控制台的关系

原来的单屏控制台（`server.py` + `hold.py` + `jog.py` + `app.js`）保持独立可用，直接驱动真机，
常用于手动摆位和排查。两者共用同一套运动学，但**不要同时运行**（SDK 单连接）。

| 旧代码 | 本扩展 |
|---|---|
| `server.solve()` / `plan()` | `kin.solve()` / `kin.clamp()` |
| `hold.segment()` 的 11 点轨迹 | `kin.build_points()` + `robotio.build_path()` |
| `hold.Hold` / `JointHold` / `BaseHold` | `driver._run_tool` / `_run_joint` / `_run_base` |
| `finish()` 停止链 | `driver.stop()` |
| 按压 lease（0.2 s 续租） | 由框架的 chunk + `interrupt()` 取代 |
| `/state` 聚合 | `driver.snapshot()` → `EnvironmentFeedback` |
| 四路相机线程 | `robotio.FrameCache` |

## 12. 随包文档（skills）

两份给 AI 助手/人看的作业文档，和本扩展一起提交：

| 文件 | 面向 | 内容 |
|---|---|---|
| `skills/g1-console/SKILL.md` | 维护者 | 架构与拓扑、部署与回归脚本、运动参数、平台故障（`ABNORMAL_MODE`、相机掉线）处理 |
| `skills/g1-console/scripts/probe.sh` | 维护者 | 单次按压探针：按住 N 个 pulse 再松开，打印前后读数差 |
| `skills/g1-console-user/SKILL.md` | 操作者 | 页面怎么用、每个按钮的含义、速度与按压模型、读数怎么看、按了不动先查什么 |

文档里的 `<控制台源码目录>` / `<工作目录>` 指控制台源码所在目录，本仓库里就是 `console/`，
随 `g1-web-console.zip` 交付的版本里是解包后的根目录。机器人端 `~/g1-web/` 是运行目录，可以直接照用。

同一份内容在两处布局不同，改文件时注意同步：

| | 本仓库 | 压缩包 |
|---|---|---|
| 控制台源码 | `extensions/robots/skydive_anything/galbot_g1/console/` | `skydive/` 根目录 + `skydive/extensions/robots/skydive_anything/galbot_g1/console/` |
| skills | `extensions/robots/skydive_anything/galbot_g1/skills/` | `skydive/.trae/skills/` + `skydive/extensions/robots/skydive_anything/galbot_g1/skills/` |

压缩包里两份内容完全相同（`diff -r` 无差异）：根目录与 `.trae/` 那份直接用于部署和 AI 助手读取，
扩展目录那份随扩展一起发布。改代码后按上表两边对齐。

## 13. 许可

RoboTenon 主仓库当前**没有声明开源许可**（GitHub API 返回 `license: null`，即默认保留所有权利）。
本扩展以「独立包」方式引用它，不包含它的任何代码；不要把它仓库里的代码复制进来。
