# 09 · 设计：device-qa MCP 服务与多项目并发测试

> **实现状态（以代码为准）**：§4–§7、§13、§14 的服务端已实现，代码在本仓库根目录：`session.py`（租约、端口、身份校验、门禁、还原栈）、`mcp_server.py`（34 个工具、错误码提示表、`guide`、4 个 prompts、`gm_list`、`feature_list` / `feature_brief` / `config_table`）、`tests/test_offline.py`（假桥 + 假设备的离线测试）。生成器 `feature_scan.py` + skill `skills/feature-brief-draft/`。桥侧在 1.7 加了 `ping.app_id` 和 `gm_list` 命令，服务端对旧桥做了兼容。用法见仓库根目录 [`README.md`](../README.md)。
> **未做**：多设备并发的真机验收（§10 M4）；iOS 整条链路未实测。
>
> 实现与设计的出入：
> - 【我方决策】MCP 协议用标准库自己实现（stdio JSON-RPC），没有引入官方 `mcp` SDK（§8），保持执行器只依赖标准库 + 可选 Pillow。
> - 工具合并为 31 个（§13.1 "30 个左右"）：`sys_key` + `sys_text` → `sys_input`；`app_launch / app_stop / app_foreground / app_install / session_reconnect` → `app_control(op)`；BI / 事件旁听 → `qa_events(kind, op=start|since|stop|watch)`（阻塞式 watch 期间 AI 没法同时操作游戏，所以能 start → 操作 → since）；时间偏移 → `qa_time(op)`；存档差分 → `qa_storage(op=snapshot|diff)`。
> - 设备占用（§5.1）：没有用"持有到会话结束的锁文件"，只用租约文件 `leases/<序列号>.json`，里面记占用进程的 pid 和主机。租约有效 = 占用进程还活着且没过期，所以进程崩溃后别人照样能接管。flock 只在读改写租约和 `ports.json` 时短暂互斥。
> - 自动挑设备（§5.1）：只做了"空闲设备里装了该项目包的优先"，没做"上次给该项目用过的优先"。
> - 防串线校验（§5.3）：桥带 `app_id` 时比对包名；旧桥退回 `ping.adapter` + 前台包名。
> - `gm_list`：桥没有这条命令时退回项目配置里的 `gm_static` 静态清单；两者都没有时返回 `source=none` 和提示。
> - 能力变化通知只在 `app_control` 重连后 features 变了时发 `notifications/tools/list_changed`；工具列表本身是固定的，这个包能用哪些桥命令看 `session_open` 返回的 `commands`。
> - 会话流水：资源是 `device-qa://session/{id}/flow`；`flow.jsonl` 边跑边追加。会话产物默认在 `~/.device-qa/out/<项目>/<时间>_<会话>/`（`DEVICE_QA_OUT` 或控制台设置可改）：`session.json`（会话元信息、开 / 关状态、包版本、机型、执行的 Agent）、`events.jsonl`（每个工具调用）、`flow.jsonl`（桥命令）、`results.jsonl`（`qa_record` 测试结论）、截图。每个 MCP 进程另记 `_agents/<时间>_<主机>_<pid>/`。可视化控制台（监控室 / 台账 / 需求情报）只读这些文件，和 AI 进程解耦。
> - 版本与测试任务：版本清单在 `<配置目录>/features/<项目>/versions/<版本>/version.json`，同目录 `<需求>.json` 是本版本的需求情报（没有就沿用基础说明书）；`feature_list(project, version)` 列版本的需求，`feature_brief(project, name, version)` 读本版本情报。QA 在控制台选好内容生成任务（`$DEVICE_QA_OUT/_jobs/<id>.json`），AI 用 `qa_job(op="next")` 领取（返回用例全文和 instructions）、`qa_record` 自动带 job_id 和 test_version、`qa_job(op="finish")` 收尾；任务被取消时 `qa_record` 返回 `stop`。控制台可按设置 `agent_command` 直接拉起 Agent 进程（环境变量 `DEVICE_QA_JOB` 指明任务）。
> - 测试结论：`qa_record(session_id, title, verdict, id?, feature?, expected?, actual?, basis?, steps?, evidence?, note?)`，verdict 取 pass / fail / mismatch / observe / blocked / skip；不传 evidence 时自动挂最近一张截图。`id` 用说明书测试点 id、`feature` 用功能名，台账才能算覆盖率、串起同一测试点的历次结论。
> - `qa.py` 命令行和项目自己的脚本（经 `QA.connect` / `session.attach_legacy`）也走同一套租约与端口，但不做写操作门禁、退出不自动还原（保持原有用法）。
> - 配置分三层：桥协议 / 框架层（多个项目共用的 SDK，工具仓库不自带，模板见 `examples/framework-template.json`）/ 项目层（模板见 `examples/project-template.json`，新项目用 `init_project.py` 生成）。项目配置放在项目仓库的 `Tools/device_qa/profiles/<项目>.json`（或 `.device-qa/profiles/`）。MCP 在项目目录里启动时会自动发现，也可以用 `DEVICE_QA_PROFILES` 指定。项目根 = 配置里的 `root`；没写就取配置所在 git 仓库的根。
> - 注册：在项目目录执行 `claude mcp add device-qa -s local -- python3 <device-qa>/mcp_server.py`，不需要在项目里提交 `.mcp.json`。skill 源文件放 `skills/`（版本登记在 `skills/skills.json`，发版时发布到 `skills` 分支），项目里用 Unity 编辑器面板 Tools → device-qa 安装 / 更新到 `.claude/skills/`，或链接本地仓库。
> - 功能说明书放在 `<配置目录>/features/<项目>/<功能>.json`（§14.2），样例见 `examples/feature-sample.json`。

## 1. 目标与不做的事

**目标**

1. 把现有执行器（`bridge.py` / `qa.py` / `snippet.py`）包成一个 **MCP 服务**。Claude 等 AI 直接调工具，不用再写 Python 片段、`python3 -c` 拼命令。
2. **多个 AI 会话同时测试**：不同项目、不同设备并行，互不串线。
3. **多项目共用一套服务**：新项目只加配置文件，不改服务代码。

**不做**

- 不改桥协议（桥 1.6 原样可用）。不改游戏里用的 SDK。
- 不做"一台手机同时测多个游戏"：桥只在游戏前台时响应，物理上做不到，同一台设备只能排队。
- 第一版不做远程设备农场（设备只接在跑服务的这台 Mac 上）。

## 2. 改造前：为什么不能并发

| # | 问题 | 位置 | 后果 |
|---|---|---|---|
| P1 | 本地端口写死：`PORT = 27183`，转发是 `tcp:27183 → tcp:27183` | `bridge.py` `Device.forward` / `IOSDevice.forward` / `Bridge.__init__` | 两个会话连两台手机，后转发的把前一个顶掉，命令发到别的手机上，**而且不报错** |
| P2 | 包名、截图目录写死成第一个接入项目的包名 | `bridge.py` `PACKAGE` / `SHOT_DIR_ANDROID`、`Device.launch/force_stop` 默认参数 | 测别的项目时拉起 / 杀进程 / 拉截图都指向原来那个项目 |
| P3 | 没有设备占用机制 | — | 两个会话同时操作一台手机（一个装包，一个点界面），结果不可信 |
| P4 | 不带 `--serial` 时 adb 用"唯一设备" | `Device.adb` | 接了多台手机就直接报错，或者落到错误的设备上 |
| P5 | 每次调用都要 AI 现写 Python、连桥、等就绪 | 用法层面 | 慢，容易漏 `finally` 还原（unfreeze / time reset / bi stop） |

桥本身支持多个客户端同时连接，每帧执行一条命令（[04](04-桥说明与协议参考.md)），所以**同一台设备上多连接不是问题**，问题都在电脑这一侧。

## 3. 总体架构

```
 Claude 会话 A（项目 A）     Claude 会话 B（项目 B）     Claude 会话 C（项目 A）
        │ MCP(stdio)                 │                         │
        ▼                            ▼                         ▼
 ┌──────────── device-qa MCP 服务（每个 Claude 会话起一个进程）────────────┐
 │  工具层：session_* / bridge_call / ui_* / shot_* / qa_* / device_*       │
 │  会话表：session_id → {project, profile, device, local_port, Bridge}     │
 └──────┬──────────────────────────────────────────────────────────────┬───┘
        │ 共享状态（文件）：~/.device-qa/（DEVICE_QA_HOME 可改）          │
        │   leases/<serial>.json  谁占着哪台设备（会话、pid、主机、到期）  │
        │   ports.json            序列号 → 本地端口                       │
        │   *.lock                读改写上面两类文件时的 flock 互斥        │
        ▼                                                              ▼
   adb -s 序列号A forward tcp:27200→27183                adb -s 序列号B forward tcp:27201→27183
        ▼                                                              ▼
   手机 A：项目 A 的桥 127.0.0.1:27183                     手机 B：项目 B 的桥 127.0.0.1:27183
```

要点：

- **每个 Claude 会话各起一个 MCP 进程**（stdio，Claude Code 的标准用法）。多个进程之间的协调全部通过 `~/.device-qa/` 下的文件，不需要常驻守护进程。
- 手机这一侧端口不变（27183）。**电脑这一侧按设备分配端口**，从 27200 起（`DEVICE_QA_PORT_BASE` 可改）。端口与序列号绑定，同一台设备重复打开会复用原端口。
- 一个 MCP 进程内可以开多个会话（比如一个 AI 同时控两台手机对比），每个会话有独立的 `session_id`。

## 4. 核心概念

### 4.1 项目（project）

一个项目对应一份项目配置 `<项目>.json`。在原有第 3 层配置上**新增设备层字段**：

```jsonc
{
  "extends": ["my-sdk"],                       // 框架层配置（可选）
  "package": "com.example.mygame",
  "android": {
    "activity": "com.unity3d.player.UnityPlayerActivity",   // 拉起入口
    "shot_dir": "/sdcard/Android/data/{package}/files/AutoTestShots"
  },
  "ios": { "bundle_id": "com.example.mygame", "shot_dir": "Documents/AutoTestShots" },
  "bridge": { "device_port": 27183, "adapter": "MyGame", "min_features": ["storage", "screenshot"] },
  "hide": ["^DebugOverlay"], "probes": { … }, "ui": { … }, "config_tables": "…"
}
```

- **每个项目把自己的配置放在自己的仓库里**：`Tools/device_qa/profiles/` 或 `.device-qa/profiles/`。服务在项目目录里启动时自动发现；另可用环境变量 `DEVICE_QA_PROFILES` 追加目录（多个用 `:` 分隔）。完整模板见 `examples/project-template.json`。
- 前提：该项目的包里已接入桥（桥代码通用，移植见 [04](04-桥说明与协议参考.md) §1、§7）。

### 4.2 设备（device）

用 `adb devices -l` 和 `xcrun devicectl list devices` 发现设备。状态有四种：

| 状态 | 含义 |
|---|---|
| `free` | 可用 |
| `leased` | 被某个会话占用（显示 `owner`：会话 id、项目、MCP 进程 pid、主机、占用开始时间、到期时间） |
| `offline` / `unauthorized` | adb 状态异常，需要人处理 |
| `locked` | 屏幕锁着（keyguard 显示），需要人解锁，AI 不代输 PIN |

### 4.3 会话（session）

`session_open` 成功后返回 `session_id`。之后所有工具都带它。会话里保存：

```
project, profile（已合并 extends）, device（Device / IOSDevice 实例）,
local_port, Bridge 连接, 能力表（ping.features）, 已做的可还原改动栈（见 §7）
```

## 5. 并发与隔离

### 5.1 设备占用（租约）

- 占用记录是 `~/.device-qa/leases/<serial>.json`（借鉴 unity-emu-lab，见 §12），记录会话 id、项目、占用进程 pid、主机、到期时间。默认 4 小时，任意工具调用都会自动续期，也可以用 `session_renew` 显式续期。
- **租约有效 = 占用进程还活着 且 没过期**。进程崩溃（pid 不在了）或者租约到期未续（"MCP 进程还活着、会话却被遗忘"），下一个 `session_open` 都可以接管，返回里会注明接管了谁、原因是什么。别的主机写的租约（共享目录时）无法判断进程，按有效处理。
- 读改写租约文件时用 `fcntl.flock` 互斥，只锁几毫秒，防止两个进程同时抢到同一台设备。
- 抢不到时，`session_open` 立刻返回 `device_busy` 和占用者信息，**不排队等待**。由 AI 决定是换一台设备，还是告诉用户。
- `session_open(serial=None)` 会按项目自动挑一台 `free` 设备，已装该项目包的优先。

### 5.2 端口分配

- `~/.device-qa/ports.json` 记录 `serial → local_port`。读写时也加 flock。
- 分配新端口前，先用 `socket.bind(("127.0.0.1", p))` 试一下，确认没被其他程序占用。
- 转发命令一律带序列号：`adb -s <serial> forward tcp:<local_port> tcp:<device_port>`。关会话时执行 `adb -s <serial> forward --remove tcp:<local_port>`。
- 打开会话时检查 `adb forward --list`，**删掉指向该设备桥端口、本地端口却不是分配值的旧转发**（比如手工跑过 `adb forward tcp:27183 tcp:27183`），防止有人连错。

### 5.3 防串线校验

光靠端口还不够保险，连上桥后再核对一次身份：

1. 桥 `ping.adapter` 必须等于项目配置 `bridge.adapter` 声明的适配器名。
2. Android 上再确认前台确实是这个包（`dumpsys window` 的焦点窗口）。
3. 桥返回 `app_id` 时，直接比对包名。

任一不符就返回 `wrong_target`，不执行后续命令。

> 桥 1.6 的 `ping` **不返回包名**，只有 `adapter`（[04](04-桥说明与协议参考.md) §4）。1.7 起加了 `app_id`（`Application.identifier`），见 §11 #2。

### 5.4 同一会话内的调用顺序

每个会话一把锁，同一会话的工具调用串行执行，避免请求和回包交错。不同会话之间互不阻塞。

## 6. 工具清单

命名统一用 `<域>_<动作>`。全部返回 JSON；出错时返回 `{ok:false, code, error}`，`code` 沿用桥的错误码，另加服务层的 `device_busy / wrong_target / no_session / no_device / lease_lost / write_denied / bridge_too_old / no_bridge / env_error`。

下表是设计稿，实际合并后的工具（现 34 个，含 qa_record、qa_job）见文首"实现与设计的出入"，以 `tools/list` 为准。

### 6.1 设备与会话

| 工具 | 参数 | 说明 |
|---|---|---|
| `device_list` | — | 所有设备：序列号、机型、系统、分辨率、状态、占用者、装了哪些已知项目的包 |
| `project_list` | — | 已加载的项目配置及每个项目的包名 |
| `session_open` | `project`, `serial?`, `launch?=true`, `wait_ready?=true`, `relaunch?=false`, `test_account?=false` | 抢设备 → 分配端口 → 转发 → （拉起）→ 连桥 → 等就绪 → 身份校验 → 记录 `ping.features`。返回 `session_id` 和环境摘要（机型、分辨率、桥版本、features、`state`） |
| `session_close` | `session_id`, `restore?=true` | 按 §7 逆序还原 → 关连接 → 删转发 → 释放设备 |
| `session_renew` | `session_id`, `hours?` | 续租（§5.1）；平时任意工具调用都会自动续 |
| `session_list` | — | 本进程开着的会话 |

### 6.2 桥透传与常用封装

| 工具 | 说明 |
|---|---|
| `bridge_call(session_id, cmd, args)` | 原样透传任意桥命令。新命令不用改服务就能用 |
| `ui_state` / `ui_tree(target, depth)` / `ui_find` / `ui_click(target)` / `ui_wait(expr, timeout)` | 高频命令的封装，参数有校验（比如 `tree` 必须给 `target`，见 07 Q6） |
| `logs_read(session_id, since?)` | 增量读日志。服务记住上次读到的 `next`，不给 `since` 就读新增部分 |
| `gm(session_id, category, name, value?)` | GM 调用。结果从日志里取 |

### 6.3 截图与系统操作

| 工具 | 说明 |
|---|---|
| `shot_take(session_id, mode="bridge"\|"system", stable?=true, scale?=0.5)` | 返回 **MCP image 内容**，AI 直接能看。`stable` 时自动执行 hide + freeze → 截图 → unfreeze + show。原图存到会话产物目录（默认 `~/.device-qa/out/<项目>/<时间>_<会话>/`）并返回路径 |
| `sys_tap(x, y, space="normalized"\|"physical")` / `sys_swipe` / `sys_key` / `sys_text` | 走 adb / WDA 的系统级操作。坐标空间必须写明（两种原点约定见 `guide('coords')`） |
| `app_install(apk)` / `app_launch` / `app_stop` / `app_foreground` | `app_foreground` 把游戏拉回前台，处理 07 Q3 那种情况 |

### 6.4 qa 层

`qa_doctor`、`qa_popups`、`qa_settle`、`qa_probes`、`qa_perf`、`qa_time_shift/reset/status`、`qa_bi_watch(seconds)`、`qa_bus_watch(seconds)`、`qa_snippet(code)`、`qa_storage_diff(action)`（先 dump，执行一个动作，再 dump，返回差异）。都直接复用 `qa.py` 里的 `QA` 方法。

### 6.5 资源（MCP resources）

- `device-qa://docs/<文件名>`：本仓库 `docs/` 下的手册，加上 `DEVICE_QA_DOCS` 指定目录里的项目专属手册（如项目自己的 06 游戏操作与 GM 速查），AI 开工前可以读。
- `device-qa://session/{id}/flow`：本会话的操作流水（时间、命令、参数、结果摘要），用于写报告时的复现步骤。

## 7. 安全与还原

红线（[08](08-安全红线与测试数据.md)）落实在服务里，不只靠 AI 自觉：

| 机制 | 做法 |
|---|---|
| 写操作门禁 | `storage set/patch`、`reflect value=`、`exec`/`qa_snippet`、时间偏移默认**拒绝**。只有项目配置里的 `allow_write: true` **且** `session_open` 时传了 `test_account=true`，才放行 |
| 还原栈 | 会话记录做过的可还原改动（freeze、hide、time shift、GM 属性、bi start、bus start）。`session_close` 时逆序撤销；撤销不了的写操作在返回的 `irreversible` 里列出来，提醒写进报告 |
| 发版保护 | `session_open` 发现目标包没有桥时，返回 `no_bridge` 和 07 Q1 的排查提示。服务本身不碰 Release 包 |
| 不代输 | 没有任何输入密码、PIN、支付信息的工具。`sys_input` 的文本只接受 ASCII、拒绝 shell 元字符，设备锁屏时一律拒绝输入 |
| 日志打码 | 返回 `storage dump` 时沿用桥的打码；会话流水里不记录 token |

## 8. 代码改动清单

| 改动 | 文件 | 说明 |
|---|---|---|
| 端口与包名参数化 | `bridge.py` | `Device(serial, package, shot_dir)`；`forward(local_port, device_port)`；去掉模块级 `PACKAGE` 默认值的隐式使用 |
| 会话与租约 | 新增 `session.py` | 设备发现、租约、端口表、身份校验、写操作门禁、还原栈 |
| MCP 服务 | 新增 `mcp_server.py` | 设计时打算用官方 `mcp` Python SDK（FastMCP）；实现改为标准库自写 stdio JSON-RPC，见文首 |
| 配置扩展 | `profile.py`、项目配置 | 设备层字段；多目录加载；项目仓库自动发现；项目根解析 |
| 现有脚本兼容 | `qa.py`、项目自己的脚本 | 命令行用法不变，内部改走 `session.py`，可以和 MCP 并存 |
| 桥（可选） | `AutoTestBridge` | `ping` 带上 `app_id`、新增 `gm_list`（1.6 都没有，1.7 已加） |

注册到 Claude Code（在项目目录里执行，配置自动发现）：

```bash
cd /path/to/项目仓库 && claude mcp add device-qa -s local -- python3 <device-qa>/mcp_server.py
```

需要额外的配置目录或项目专属手册时，加环境变量 `DEVICE_QA_PROFILES` / `DEVICE_QA_DOCS`（`claude mcp add` 的 `-e` 参数）。

## 9. 放在哪里

| 方案 | 优点 | 缺点 |
|---|---|---|
| A. 留在第一个接入项目的仓库里 | 改动最少，立刻能用 | 别的项目要引用那个项目的仓库 |
| B. 独立仓库 `device-qa`，各项目只放自己的配置 | 真正多项目共用，版本独立 | 多维护一个仓库 |

**当时的建议**：先按 A 实现，在首个项目上用两台手机验收；再迁到 B。迁移时搬执行器代码和通用文档（02~05、07~09），06 游戏操作与 GM 速查是项目专属的，留在项目仓库。

**现状**：已按 B 拆成独立仓库（即本仓库）。

## 10. 实施顺序与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| M1 | `bridge.py` 参数化 + `session.py`（租约、端口、身份校验） | 两台安卓手机，两个终端同时跑 `qa.py --serial A doctor` / `--serial B doctor`，都通过，且 `adb forward --list` 里是两个不同的本地端口 |
| M2 | `mcp_server.py`：会话、透传、截图、系统操作 | Claude Code 里注册后，一个会话完成"开会话 → 看大厅截图 → 打开 GM 面板 → 关会话"；另按 §13.5 用不给源码的新 AI 会话完成一句话任务 |
| M3 | qa 层工具 + 写操作门禁 + 还原栈 | 不传 `test_account` 时 `storage set` 被拒；`time_shift` 后 `session_close` 自动 reset |
| M4 | 并发验收 | 两个 Claude 会话同时各开一台手机跑冒烟；第三个会话抢已占用的设备时拿到 `device_busy`；kill 掉一个 MCP 进程后，它占的设备能被重新占用 |
| M5 | 第二个项目接入 | 新项目只加配置就能 `session_open` 跑通 `doctor` |

iOS：M1~M4 只保证代码路径一致，真机验收依赖 iOS 上带桥的包，同 [03](03-iOS环境配置.md) §8。

## 11. 决策（原"待定问题"）

全部为【我方决策】。

| # | 问题 | 决定 | 理由 |
|---|---|---|---|
| 1 | 放在哪里（§9） | **先留在首个接入项目的仓库；第二个项目接入（M5）前再拆成独立仓库**（已拆，即本仓库） | 起初只有一个项目在用、真机验收也只能在它上面做；代码已不写死项目（配置可放别处、桥与服务通用），拆分时只是搬文件 |
| 2 | 桥 `ping` 加 `app_id` | **加**（`Application.identifier`），和 #5 一起改桥 | 改动十来行；"适配器名 + 前台包名"在多个项目共用同一适配器名时会认错，`app_id` 兜底。服务端"有 `app_id` 就比对包名" |
| 3 | 写操作门禁粒度 | **按项目 `allow_write` + 会话声明 `test_account=true`，不做命令级白名单** | 要防的是"在非测试账号上改数据"，取决于账号而不是命令；细到命令会频繁误拦、诱发绕过。写操作全部进操作流水并在关会话时列出；以后真有不该放行的命令再加黑名单 |
| 4 | 设备被占时 | **立即返回 `device_busy`，不排队** | 阻塞排队在 AI 会话里看起来像卡死；返回里已带占用者和到期时间，AI 可换设备或告诉用户。将来设备 / 任务多到要调度时，另做"取号"工具，不塞进 `session_open` |
| 5 | 桥加"列出 GM 项"命令 | **加**（桥命令 `gm_list`：分类、C# 成员名、显示名、参数类型、当前值），服务工具 `gm_list` 优先用它，桥没有时退回项目配置里的静态清单 | GM 面板改版频繁，手工清单必然过时；桥本来就能反射 `SROptions`；这是 AI 不看源码时最常卡的一步 |
| 6 | `feature_brief` 谁维护、放哪 | **策划负责期望类字段（开启条件、规则、奖励），QA 负责测试要点、GM 造数、BI 核对与验收回填；进各项目仓库、跟版本走**，路径按 §14.2：`<配置目录>/features/<项目>/<功能>.json` | 期望值就是需求，只有策划说了算（§14.5）；说明书要和同版本的配置表、代码对得上，放网盘 / 在线文档很快就和包对不上 |
| 7 | 生成器形态、是否写进项目约定 | **生成器做成 skill `feature-brief-draft`**（机械扫描部分用脚本 `feature_scan.py`，由 skill 调用）；**"开发完功能产出说明书草稿"建议写进项目约定（如 CLAUDE.md）作为必做项，但不卡功能完成**：完成标准是"草稿已生成，无依据字段标了待策划确认" | 生成要读源码、配置表、需求再按项目习惯填模板，属于 AI 开发流程的一步；把"说明书完整"当完成标准会让开发被策划卡住 |

## 12. 业界类似方案调研（2026-12）

调研方式：全网搜索加阅读项目页面，**没有实际安装或运行任何一个**。结论：没有一个现成项目同时满足"真机 + 多项目多设备并发 + 读写存档 / GM / BI"，所以仍按本文自研；下表列出可以借鉴的点。

| 项目 | 定位 | 运行位置 | 多会话并发 | 游戏数据 / GM | 许可与成熟度 | 对我们 |
|---|---|---|---|---|---|---|
| [Gameplay MCP](https://nowsprinting.github.io/gameplay-mcp/)（nowsprinting） | MCP 服务直接嵌进游戏包，让 AI 通过 UI 玩游戏 | 游戏包内，HTTP `localhost:8010/mcp`；页面没写真机怎么连 | 未提 | 节点检查、截图、游戏自己注册的工具（`[McpServerTool]`）；没有存档 / GM / BI | MIT，0.3.2 | 印证了"游戏侧可以扩展工具"的方向；我们走配置文件，不要求改游戏代码 |
| [unity-emu-lab](https://github.com/cyKim0115/unity-emu-lab) | MCP + 命令行，在 Android 模拟器上自测 Unity 包 | **只支持模拟器**，README 明说不算真机认证 | **有**：`~/.emu-lab/leases/<AVD>.json` 租约，默认 4 小时，被占返回 `BUSY` | 只看 logcat 和日志标记；能改设备时钟 | MIT，0.2.0 | **借鉴租约与续期**，已写进 §5.1 |
| [AltTester AI 扩展](https://alttester.com/docs/desktop/2.3.1/pages/ai-extension.html) | AltTester Desktop 自带的本地 MCP，连接接入了它 SDK 的游戏 | 经 Desktop 中转；本页没写真机怎么接 | 未说明 | 能实时读组件和脚本的值；工具清单未公开 | **需 Pro 付费许可**，闭源，Desktop 2.2.7 起 | 换用要替换我们的桥，存档 / GM / BI 还得自己补，不建议 |
| [podium-mcp](https://github.com/hoainho/podium-mcp) | 通用手机 MCP，带一条实验性的 Unity 通道（走 AltTester） | iOS / Android 真机 | 未说明 | 作者自述 Unity 通道还没在真实包上验证 | 开源，早期 | 只能参考设备层 |
| [appium-mcp](https://github.com/appium/mcp-appium) / [mobile-mcp](https://dev.co/ai/mcp/mobile-mcp) | 通用手机自动化 | 真机 | appium-mcp 有 `select_device`；没查到能否同时开多个会话 | 不认识 Unity 界面，只能按坐标 / 截图 | 开源 | 可以作为 iOS 系统点按的备选（替代自己维护 WDA 调用） |
| Unity 官方 MCP、CoplayDev / IvanMurzak unity-mcp、funplay 等 | 操作编辑器 | 编辑器 | CoplayDev 有一个 PR 给编辑器操作加了文件租约 | — | — | 不负责真机测试；官方 MCP 已宣布由 Unity CLI 取代 |
| Airtest / Poco（网易） | 成熟的真机 UI 自动化，游戏要接 SDK | 真机 | 没查到配套 MCP；有博客指出多设备并发时，全局变量 `G.DEVICE` 会让操作落到错误的设备上 | 只有 UI 层级 | 开源 | 印证 §2 P1/P4 的串线风险是通病，§5.3 的身份校验有必要 |

GAutomator、UWA、GameDriver：没查到和 MCP 相关的资料。

调研来源：上表链接，以及 [Unity CLI 取代编辑器内 MCP](https://docs.unity.com/en-us/unity-cli/replace-mcp-server-unity-cli.md)、[Poco 多线程设备串台](https://www.cnblogs.com/ShineLeem/p/20002256)。

## 13. 工具可发现性设计：AI 不看源码也能用

MCP 协议本身带发现机制：客户端连上后调用 `tools/list`，拿到每个工具的名字、说明和参数格式。服务要保证**只看这些内容和返回结果就会用**，不需要读源码或本仓库文档。

### 13.1 静态层：工具说明要能独立读懂

每个工具的 `description` 写清四件事：做什么、什么时候用、前置条件、失败了怎么办。`inputSchema` 的每个参数都带 `description`。

```json
{
  "name": "ui_click",
  "description": "按 UI 节点路径点击（走游戏输入，不是系统点按）。先用 ui_tree 查路径；局内 3D 物品不在 UI 树里，要用 sys_tap。被遮挡会返回 occluded，并给出挡住它的节点。",
  "inputSchema": {
    "type": "object",
    "required": ["session_id", "target"],
    "properties": {
      "session_id": {"type": "string", "description": "session_open 返回的 id"},
      "target": {"type": "string", "description": "节点路径，如 UIRoot/Canvas/MainPanel/StartButton；支持 父路径/前缀** 通配"}
    }
  },
  "annotations": {"readOnlyHint": false, "destructiveHint": false}
}
```

- **命名统一 `域_动作`**：`session_*`、`ui_*`、`shot_*`、`sys_*`、`app_*`、`qa_*`，看名字就知道属于哪一类。
- **能枚举的参数都用 `enum`**，比如 `mode: bridge|system`、`space: normalized|physical`，AI 只能在给定值里选，不会猜错。
- **标注是否只读**：每个工具都带 `annotations`（`readOnlyHint` / `destructiveHint`）。写操作的说明里写明需要 `test_account=true`（§7）。
- **工具数量控制在 30 个左右**。太多会挤占 AI 的上下文，低频命令交给 `bridge_call` 透传。

### 13.2 动态层：能力以运行时为准

不同项目、不同包里的桥能力不一样，不能写死在工具列表里。

| 做法 | 说明 |
|---|---|
| `session_open` 的返回值就是本次会话的能力表 | 桥版本、`features`、可用命令、是否允许写、屏幕尺寸，再附一句"下一步建议"（如"先 ui_state 看在哪个界面"） |
| `bridge_call` 的 `cmd` 不写死枚举 | 说明里写"可用命令以 session_open 返回的 commands 为准" |
| 项目相关的内容做成可查询的工具 | `project_list`：项目及说明；`gm_list`：当前包 GM 面板的分类与项（C# 成员名、显示名、参数类型）；`qa_probes` 不带参数：列出可用探针 |
| 能力变化时通知客户端 | 装了新包后重连，或能力表变了，发送 `notifications/tools/list_changed`，客户端会重新拉取工具列表 |

`gm_list` 优先用桥命令 `gm_list` 列出 GM 项，桥没有这条命令时退回项目配置里的静态清单（§11 #5）。

### 13.3 引导层：让 AI 知道先做什么

| 载体 | 内容 |
|---|---|
| `initialize` 返回的 `instructions` | 5 行以内的总纲：这个服务是什么；第一步调 `guide` 或 `device_list`；不能做的事（不代输 PIN、不在非测试账号写数据）。很多客户端会把它直接放进 AI 的系统提示 |
| `guide` 工具（只读）+ 资源 `device-qa://docs/<文件名>` | 标准流程 `device_list → session_open → ui_state → … → session_close`、安全红线、两种坐标原点约定、GM 用法、测新功能、错误码。主题内容从本目录 01~08 提炼；`guide(topic)` 按主题返回片段，免得一次塞满上下文；手册全文用 `guide(topic='doc:<文件名>')` 读，项目专属速查经 `DEVICE_QA_DOCS` 加入 |
| MCP prompts | 常用流程模板，比如"跑一轮冒烟"、"复现 bug 并留证"、"核对一次 GM 改数值"，客户端里可以直接选用 |

### 13.4 错误返回要告诉 AI 下一步怎么办

每个错误都带固定的 `code`、原因、`hint` 和 `next_tools`，用 MCP 的 `isError: true` 返回：

```json
{"ok": false, "code": "device_busy",
 "error": "设备 abc 正被会话 s-1a2b（项目 mygame）占用，到期 15:40",
 "hint": "换一台空闲设备，或等对方释放",
 "next_tools": ["device_list"]}
```

`hint` 的内容从 [07](07-常见问题与排障.md) 拆出来，按错误码维护一张表（`code → hint, next_tools`），放在服务代码里，07 新增条目时同步更新。

### 13.5 验收

验收方法：用一个全新的 AI 会话，只连接 MCP，不给任何仓库访问权限，给它一句任务，比如"在某项目上把金币加 100 并截图证明"。它应该只靠 `tools/list`、`guide` 和错误提示完成任务。卡在哪一步，就补哪个工具的说明。本项并入 §10 的 M2 验收。

## 14. 测新功能 / 新活动：需求输入与测试流程

工具只解决"能操作、能看见"，**测得对不对取决于输入的信息**。没有需求，AI 只能做探索式测试：能点通、不崩、没报错。它判断不了"奖励该是 50 还是 100"、"第 3 天该不该弹窗"。

### 14.1 输入分三档

| 档位 | AI 拿到什么 | 能测出什么 | 测不出什么 |
|---|---|---|---|
| A. 只有包 | 包和一句"测新活动" | 崩溃、报错日志、卡死、点不通、明显显示错误（穿帮、文字溢出、缺多语言） | 数值、规则、触发条件对不对 |
| B. 需求文档 + 配置表 | 策划案和对应配置表 | 加上数值和规则的对错：从配置表算出期望值，和真机读到的比 | 需求没写的边界；需求本身写错 |
| C. 再加用例或验收标准 | 前两项和 QA 的用例 | 逐条执行并给出通过或失败，可以复现、可以对账 | — |

**【我方决策】至少给到 B 档**。配置表是性价比最高的输入，执行器本来就按"期望值从配置表算，不硬编码"（[05](05-执行器与配置参考.md) §5）设计。只有 A 档时，报告标题注明"探索式测试"。

### 14.2 功能说明书 `feature_brief`

每个要测的功能在项目配置旁放一份结构化说明，路径是 `<配置目录>/features/<项目>/<功能>.json`（例如项目仓库的 `Tools/device_qa/profiles/features/mygame/daily_chest.json`），目录查找规则和项目配置一样。AI 开测前读它，不需要源码，换一个 AI 也能接手。完整样例见 `examples/feature-sample.json`。

```jsonc
{
  "name": "daily_chest",                        // 功能 id
  "title": "每日宝箱",
  "project": "mygame",
  "entry": {"value": {"ui": "UIRoot/Canvas/Main/DailyChestButton"}, "source": "code", "confirmed_by": ""},
  "open_condition": {"value": "通过第 10 关后开启", "source": "requirement", "confirmed_by": "策划某某", "ref": "需求文档 §2.1"},
  "rewards": {"value": null, "source": "code", "confirmed_by": "", "impl_note": "代码里按 RewardId 发奖，请策划确认"},
  "config_tables": [                            // 期望值从这里算
    {"table": "tbdailychest", "key_fields": {"UnlockLevel": "开启关卡", "RewardId": "奖励 id"}}
  ],
  "setup": {"value": [                          // 怎么造出测试状态（GM 用 C# 成员名）
    {"gm": ["Progress", "SetLevel"], "why": "把关卡调到 10 关以上开窗"},
    {"time_shift_days": 1, "why": "验证跨天刷新"}
  ], "source": "device", "confirmed_by": ""},
  "bi": {"value": [{"event": "daily_chest_claim", "when": "领取时"}], "source": "requirement", "confirmed_by": ""},
  "known_limits": ["奖励若含广告翻倍，真机上广告可能不出，记为环境限制"]
}
```

- 字段都可以缺省。缺了哪项，测试计划里就把对应的测试点标成"无依据"。
- 字段值可以直接写值（按未确认对待），也可以写成 `{value, source, confirmed_by, ref, impl_note}`；只有 `confirmed_by` 非空的字段能当期望值（§14.5）。
- 工具 `feature_list(project)`、`feature_brief(project, name)`（只读）。同一份内容也以资源 `device-qa://features/{project}/{name}` 暴露。
- 由谁写：功能提测时由 QA 或策划填写。缺内容时 AI 可以先根据需求文档起草，**人确认后**再入库。

### 14.3 测试流程（写进 `guide` 和 prompts）

```
1 读需求    feature_brief + 需求文档 + 配置表
2 算期望    按配置表算出每个测试点的期望值（不凭印象）
3 列计划    测试点清单：条件 / 操作 / 期望 / 依据（表名+行或需求章节）；无依据的点标"探索"
4 人确认    计划交人过目（有现成用例时跳过）
5 执行      session_open → setup → 操作 → 读值 / 截图 / 抓 BI → session_close
6 报告      每个测试点调 qa_record 记一条（进测试台账）；再逐条汇报：期望 / 实际 / 结论 / 证据（截图、日志、flow.jsonl 行号）
```

红线：

- **不能把猜出来的期望当结论**。没有依据的点只能写"观察到 X"，不判通过或失败。
- 需求和配置表对不上时，作为"需求 / 配置不一致"单独列出，交策划确认，不擅自判哪边对。
- 用到的 GM 和改时间写进复现步骤（GM 名称见 `gm_list` 或项目自己的「06 游戏操作与 GM 速查」）；会话结束后由还原栈撤销（§7）。

### 14.4 与其他章节的关系

- §6 工具清单新增 `feature_list`、`feature_brief`；§13.3 的 prompts 新增"按 feature_brief 测一个功能"。
- 验收（并入 §10 M5）：选一个现有活动写一份 feature_brief 作样例，让不给源码的新 AI 会话按 §14.3 跑完并出报告，人工核对报告里的期望值是否都能追溯到配置表或需求。

### 14.5 说明书自动生成

`feature_brief` 大部分内容可以自动生成，但有一条前提：**期望值只能来自需求文档或配置表，不能从实现代码里推出来**。从代码推期望就成了"代码测代码"：比如代码写成"奖励 × 2"，说明书也跟着写 × 2，真机上一测果然 × 2 就判通过，而需求本来是 × 1，这个 bug 永远测不出来。

**字段按来源分级**。每个字段带 `source`（`requirement` / `config` / `code` / `device`）和 `confirmed_by`（确认人，未确认为空）：

| 字段 | 能否自动生成 | 来源 |
|---|---|---|
| 入口、界面节点名 | ✅ | prefab / 界面代码；真机 `ui_tree` 核对 |
| 涉及的配置表与字段 | ✅ | 代码里读了哪些表、哪些字段 |
| 用 GM 造测试状态的步骤 | ✅ | GM 面板代码（`SROptions`）里和该功能相关的项 |
| BI 事件 | ✅ | 代码里的埋点调用，对照项目的 BI 原表（路径配在项目配置 `feature_scan.bi_table`） |
| 已知限制 | ⚠ 部分 | 代码依赖的外部服务（广告、内购、网络） |
| **开启条件、规则、奖励（期望）** | ❌ 只能由人确认 | 需求文档 / 配置表；代码里的写法只作为"实现是这样的"参考，记在 `impl_note`，不当期望 |
| 测试用例 | ⚠ 起草 | 根据需求起草，人确认后才算数 |

**两个时机**

1. **开发时顺手生成（推荐）**：AI 写完功能代码后，产出 `feature_brief` 草稿，这是功能完成的必做项，写进项目约定（CLAUDE.md 或 skill）。此时需求和代码都在手上，信息最全。没有需求依据的字段留空，标"待策划确认"。
2. **给已有功能补生成**：生成器（skill `feature-brief-draft` + 脚本 `feature_scan.py`，属于开发侧工具，不进 MCP 服务，因为它要读源码）。输入功能名或关键词，扫描代码、配置表、GM、BI 原表，自动填好 ✅ 那几项；期望类字段从配置表和需求文档里摘，找不到就留空，在 `impl_note` 里写"代码里的实现是……，请确认是否符合需求"。

两种方式的产出都是**草稿**，人确认后才入库。测试时（§14.3），AI 只把 `confirmed_by` 不为空的期望当判据，其余测试点只做探索式检查。

**顺带的静态核对**：生成器对比需求、配置表、代码三方，比如需求写 7 天、配置是 7、代码里写死了 5。这类不一致输出为"需求 / 配置 / 实现不一致"清单交策划确认，不用上真机就能发现一类问题。只报事实，不判哪边对。

验收：挑一个现有活动跑生成器，人工检查三件事：✅ 项是否准确；期望类字段是否全部留空或来自需求、配置；不一致清单有没有误报。

### 14.6 只有配置表时怎么不盲测：开发侧出"测试情报"，判据分三级（2026-12-07）

常见处境：QA 手上只有配置表，没有源码，也没有完整需求。只靠 14.1 的 B 档会卡在两处：一是不知道"怎么到达、怎么造状态、怎么看到内部数值"，只能盲点；二是说明书里摘自配置表的字段没人确认，按旧规则全算"探索"，配置表这份唯一的依据用不上。办法：

1. **开发侧（有源码的 AI）把"怎么测"全部写进说明书**，这些是操作与观察手段，不是期望值，可以从代码来：入口与界面节点、造状态的 GM 序列、功能专属探针 `probes`（反射表达式，只读）、日志关键字、BI 事件、已知限制。再加一份全局的 `app_map`（界面清单、大厅入口、GM 分类用途、常用探针），新会话先读它。
2. **期望值判据分三级**（`profile.load_feature` 计算 `basis`）：

| basis | 条件 | 能下的结论 |
|---|---|---|
| `confirmed` | `confirmed_by` 非空 | 通过 / 失败 |
| `config` | 字段：`source=config` 且有 `ref`；测试点：`expect.from_config` 写了表和字段 | 「与配置表一致 / 不一致」。执行时必须用 `config_table` 读当前表值再比，不用说明书里抄的数；字段含义是推断的要注明「含义待策划确认」 |
| `unconfirmed` / `plain` / `explore` | 其余 | 只写观察，测试点标「探索」 |

   【我方决策】配置表本身就是策划交付物，"表现与配置表一致"可以直接判；但"字段是什么意思"（例如 `DifficultToNum` 是否按难度加点）仍可能猜错，所以 config 级结论措辞是"与配置一致"，不是"符合需求"。代码里的写法依旧不能当期望（14.5）。
3. **结构化测试点 `test_points`**，AI 照着逐条执行（下面是设计时的格式；现行完整格式以 `skills/feature-brief-draft/schema.md` 为准，两处不一致时改这里）：

```jsonc
"test_points": [{
  "id": "pass_unlock_below",                 // 唯一 id
  "title": "关卡低于解锁关时大厅不显示通行证入口",
  "kind": "config_check",                    // config_check 数值或开关与配置比 / flow 链路走通 / ui 显示 / bi 埋点 / explore
  "setup": [{"gm": ["[常用]关卡", "BeanLevelId", "<UnlockLevel-1>"]}],   // 造状态，GM 写 gm_list 的 category + name
  "steps": ["回大厅", "qa_settle"],
  "observe": {"ui": "节点路径或名字", "probe": "pass_points", "log": "PassStatus", "bi": "ACT_PASS"},   // 任选
  "expect": {"from_config": {"table": "tbbattlepassbase", "where": {"Id": "<本期 BaseId>"}, "field": "UnlockLevel"},
             "relation": "关卡 < UnlockLevel 时入口不可见"},     // 或 {"value": …}（此时需 confirmed_by 才算判据）
  "ref": "tbbattlepassbase.UnlockLevel",
  "note": "字段含义按字段名推断，待策划确认",
  "confirmed_by": ""
}]
```

   `<...>` 是执行时现算的占位（先读探针 / 配置表）。工具：`config_table(project, table, where, fields)` 只读查表；`qa_probes(session_id, feature=…)` 合并读功能专属探针；`feature_list` 返回各级测试点数量。
