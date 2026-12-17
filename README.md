# device-qa：真机自动化测试 MCP 服务（通用）

让 AI 在**真机**上测游戏：经 USB 连游戏内的 AutoTestBridge，看界面、点按、读数值、改 GM、截图、读 BI / 日志，
多项目、多设备、多个 AI 会话可以同时用。只依赖 Python 3 标准库（Pillow 可选，用于图像比对）。

- **不绑定任何 Agent**：对外就是一个标准 MCP stdio 服务（`mcp_server.py`），Claude Code、Codex、Cursor 等任何支持 MCP 的 Agent 都能直接接入，见下文「接入任意 Agent」。
- **可视化控制台（AI 自动化测试的控制室 / 监控室）**：`console.py` 在浏览器里实时看所有 AI 会话的每一步操作、截图和测试结论；测试台账按项目 / 功能 / 包版本 / 机型分类统计并跟踪问题；需求情报面板给 QA 看功能说明书与覆盖度；全部设置、项目配置、功能说明书、MCP 接入都能在里面可视化修改；也能人工操作真机。
- **Windows 与 macOS 双平台**：文件锁、进程检测、子进程编码都走 `compat.py`，两边同一套代码。

> 使用手册在 [`docs/`](docs/README.md)，MCP 设计与决策见 [`docs/09`](docs/09-MCP服务与多项目并发设计.md)。
> **让 AI 一次装好**：对你的 AI 说「按 device-qa 的 [`docs/00-AI安装指南.md`](docs/00-AI安装指南.md) 把环境一次配好」（程序：接入项目 + 本机能测；QA：测试环境）。

## 它和项目的分工

| 放在哪 | 内容 |
|---|---|
| **本仓库**（所有项目共用） | MCP 服务、会话层（设备租约 / 端口分配 / 门禁 / 还原栈）、桥协议客户端、`qa.py` 用例层、代码片段编译、发版扫描、功能说明书扫描器、配置模板、通用手册、skill。**不含任何项目或公司框架的配置** |
| **项目仓库** `Tools/device_qa/profiles/` | 项目配置 `<项目>.json`（包名、适配器名、数值探针、UI 清场规则、要藏的节点、配置表目录）、功能说明书 `features/<项目>/*.json`；多个项目共用同一套 SDK 时的框架层配置也放这里（或公司内部仓库，经 `DEVICE_QA_PROFILES` 加进来） |
| **项目仓库**（可选） | 项目专属的冒烟 / 验收脚本、06 游戏操作与 GM 速查 |
| **本仓库 `unity/`** | 游戏内桥 AutoTestBridge 的 Unity 包 `com.deviceqa.autotest-bridge`（C#，只在 `UNITY_EDITOR \|\| DEVELOPMENT_BUILD` 下编译，Release 包里不存在——发版前用 `release_scan.py` 再扫一遍）。和 MCP 服务同仓库，协议版本一起演进 |
| **项目仓库**（游戏侧） | 在 `Packages/manifest.json` 引用桥包；写一个 `IGameAdapter`（项目名、Stage、就绪、状态快照、清场） |

## 可视化控制台（控制室 / 监控室）

```bash
python3 <device-qa>/console.py            # Windows：py <device-qa>\console.py
```

自动打开 `http://127.0.0.1:8765`（`--port` 改端口，`--no-browser` 不开浏览器）。控制台和 AI 的 MCP 进程是两个独立进程，靠磁盘上的记录层（`record.py`）互通：
任何 Agent 经 MCP 做的每一次调用都会落盘，控制台随时读，所以 **AI 在跑的时候打开控制台就能实时看到**，关掉控制台也不影响 AI。

| 页面 | 看什么 / 做什么 |
|---|---|
| **监控室** | 进行中的会话、在线 AI 客户端（哪个 Agent、哪个进程）、今日会话数、异常中断（进程死了但会话没关）；设备墙（谁占着哪台设备，占用者已死时可释放） |
| **会话回放** | 单个会话的操作时间线（每个工具调用的参数、返回、耗时、错误）、测试结论、全部截图、桥命令流水；会话进行中每 2 秒增量刷新，最新画面实时更新 |
| **测试台账** | 所有会话的 `qa_record` 结论汇总成一本账（同一会话同一测试点取最后一次）：按项目 / 功能 / 结论 / 处理状态 / 包版本 / 机型 / 时间 / 关键字筛选；每日趋势、结论分布、问题处理进度、按项目 / 功能 / 包版本 / 机型 / 执行者分类对比；点一条看期望 / 实际 / 复现步骤 / 证据截图 / 同一测试点历次结论，并登记问题（待处理 / 已提单 / 已修复 / 已验证 / 非问题 / 重复，带 Jira 号、负责人、备注，保留修改历史）；导出 CSV（Excel 直接打开） |
| **版本测试** | 项目 → 版本 → 需求 → 测试用例。策划建版本清单（版本号、状态、计划上线、要做的需求、Jira、负责策划），每个需求的情报和用例可以是本版本专属的，也可以沿用基础说明书；没有情报的需求一键「让 AI 生成情报」。QA 勾选整个版本、某个需求或其中几条用例，选设备，点「开始测试」交给 AI 执行；任务页实时显示进度、AI 进程输出。每个需求有自己的页面：情报、用例（点开看这个用例的全部测试记录）、这个需求在本版本的测试台账、测试报告 |
| **需求情报** | 按项目看全部功能说明书：测试点的期望值依据（已确认 / 来自配置表 / 探索）、台账覆盖率、待策划确认的字段清单、需求 / 配置 / 表现不一致清单、导航地图；点进单个功能看入口、开关、规则、奖励、造数步骤和每个测试点的最近结论 |
| **手动操作** | 人工测真机：画面（单击＝点按，拖动＝滑动）、状态 / UI 树 / GM / 日志 / 数值 / 事件 / 存档 / 配置表 / 工具箱（覆盖全部 MCP 工具） |
| **设置** | 全局设置（写 `$DEVICE_QA_HOME/settings.json`，显示每项当前值来自环境变量 / 文件 / 默认）、项目配置（表单或 JSON，保存前校验并备份）、功能说明书（逐条确认测试点、新建）、配置仓库（一键 git pull）、数据同步（测试数据 ↔ GitHub 私有仓库）、MCP 接入（生成通用配置、注册到 claude / codex） |

- **同一 WiFi 直连（桥 ≥ 1.9，免 adb）**：手机开着带桥 1.9 的开发包、和电脑在同一 WiFi 时，自动出现在监控室设备池（标「WiFi 直连」，序列号 `lan:<IP>:27183`），不用配对、不用填 IP。只能做游戏内操作（UI、GM、探针、日志、存档、游戏内截图）；装包、拉起 / 杀进程、系统截图、系统按键要用 USB 或下面的无线调试。见 [docs/04](docs/04-桥说明与协议参考.md) §2.2。
- **同一 WiFi 的手机（无线调试）**：监控室或手动操作页的设备卡片点「无线连接」——局域网自动发现开着「无线调试」的手机；Android 11+ 用配对码配对一次后一键连接；任何版本都能把 USB 连着的手机一键「转为无线」再拔线。连过的设备会记住，掉线后查设备时在后台自动重连（无线调试端口变了按局域网发现找新端口）。连上后就是设备列表里的普通设备，AI 经 MCP 同样能用；同一台手机 USB 和 WiFi 同时连着时算一台，占用和端口共用。
- 控制台直接调用 MCP 服务的同一套工具：租约、端口、写操作门禁、还原栈完全一致；同一台设备不会被 AI 和人同时占用。
- 只监听 127.0.0.1，校验 Host / Origin，拒绝跨站请求；读文件只限产物目录和测试数据仓库的克隆；改配置前自动备份到 `$DEVICE_QA_HOME/backups/`。Ctrl+C 退出时自动结束本控制台开的会话并还原。
- **版本测试怎么交给 AI**：任务是磁盘上的 JSON，任何接了 device-qa 的 Agent 都能领取——在「设置 → 全局设置」填「AI 启动命令」（如 `claude -p {prompt} --allowedTools mcp__device-qa`、`codex exec {prompt}`），点「开始测试」就直接拉起它；不填时任务页给出一段提示词，发给任意 Agent 即可。AI 用 `qa_job(op="next")` 领取、逐条执行、`qa_record` 记结论（自动带任务 id）、`qa_job(op="finish")` 收尾；控制台取消任务时 AI 下一次记录会收到停止信号。
- **测试报告**：版本、需求、单个用例、测试任务都能一键生成 Markdown 报告（结论概览、需要关注的问题及复现步骤 / 证据 / 处理状态、用例明细、未覆盖用例、需求情报里待策划确认和三方不一致的事项、确认人栏），可预览、复制、下载。
- **版本清单放哪**：项目配置仓库的 `features/<项目>/versions/<版本>/version.json`；本版本专属的需求情报放同一目录 `<需求>.json`（格式同功能说明书），`feature_brief(project, name, version)` 优先读它。
- **让台账有数据**：AI 每测完一个测试点调用 `qa_record`（`id` 用说明书里测试点的 id、`feature` 用功能名，结论 pass / fail / mismatch / observe / blocked / skip）。不调也能在监控室看到全部操作，只是台账和覆盖率里没有这条。

## 接入任意 Agent

MCP 服务是标准 stdio 进程，命令就是 `python3 <device-qa>/mcp_server.py`（Windows 用 Python 的完整路径）。通用配置（`mcpServers` 格式，多数客户端可直接合并）：

```bash
python3 <device-qa>/qa_setup.py mcp-config   # 生成并打印 ~/.device-qa/mcp.json
```

```json
{"mcpServers": {"device-qa": {"command": "/path/to/python3", "args": ["/path/to/device-qa/mcp_server.py"]}}}
```

- 项目配置的查找：服务在项目仓库目录里启动时自动发现 `Tools/device_qa/profiles/`；Agent 不在项目目录里启动服务时，用配置仓库（`qa_setup.py install`）或在配置里加 `"env": {"DEVICE_QA_PROFILES": "<配置目录>"}`。
- 有命令行的 Agent 可以顺手注册（只是便利，不是依赖）：`qa_setup.py install <配置仓库> --register claude --register codex`。
- 配套的 `skills/feature-brief-draft` 是 Claude Code 的 skill 格式；其他 Agent 把其中 `SKILL.md` 当提示词用即可。装到项目：`python3 <device-qa>/qa_setup.py skills <项目仓库>`（或 Unity 编辑器 Tools → device-qa 面板），两边写同一种版本记录，之后哪边都能更新。

## QA / 策划机器：一键安装（配置仓库）

多个项目的配置、功能说明书和配置表可以放在一个**配置仓库**里（每个项目一个子目录，含 `.device-qa-root` 标记和 `profiles/`；见 [`docs/05`](docs/05-执行器与配置参考.md) §3）。QA 不用克隆项目仓库：

```bash
git clone https://github.com/dehuaichendragonplus/device_qa.git ~/device-qa
python3 ~/device-qa/qa_setup.py install <配置仓库地址>   # 克隆到 ~/.device-qa/profile-repos/，检查 adb / Python，生成通用 MCP 配置（--register claude 等可选）
python3 ~/device-qa/qa_setup.py update                    # 每次测试前：拉取工具和所有配置仓库（只快进）
python3 ~/device-qa/qa_setup.py status                    # 工具版本（联网查有没有新版本）、配置仓库版本、能测哪些项目、MCP 服务命令
python3 ~/device-qa/console.py                            # 可视化控制台（人工测试用）
```

默认目录下的配置仓库自动发现，不用设环境变量；配置仓库里新加项目，QA `update` 一下就能测。`project_list` 会带上各配置仓库的版本和"过期"提示（落后远端或超过 24 小时没拉取）。

### 工具版本与更新

- 工具版本号只在 [`tool_version.json`](tool_version.json) 里（MCP `serverInfo`、控制台侧栏都读它）。**改了工具要发给 QA 时**：把 `version` 加一位，在 `changelog` 最前面写这一版的说明（控制台更新提示里给 QA 看的就是这几条），再提交推送到 `main`，然后打标签 `tool-v<版本号>` 并推送（如 `git tag -a tool-v0.3.1 -m "工具 0.3.1" && git push origin tool-v0.3.1`）。QA 更新拉的是 `main`，标签用来对版本、查记录，不触发 CI。完整的发版流程（三样东西的版本号、标签、GitHub Release）见 [`docs/12`](docs/12-发版流程.md)。
- 控制台每隔「设置 → 检查工具更新间隔」（默认 6 小时，`DEVICE_QA_UPDATE_CHECK_HOURS`，0 = 不自动查）从 GitHub 检查一次，点侧栏版本号可立即检查。落后远端时页面顶部出现更新提示（当前 → 新版本、更新说明），侧栏版本号旁标「新版本」。
- 点「立即更新」：快进拉取本工具和全部配置仓库 → 控制台自动重启加载新代码 → 页面自动刷新。控制台开着真机会话时等会话结束再重启；已在跑的 AI 会话（MCP 进程）在 Agent 重启后用上新版本。
- 不硬改：工具不是 git 克隆、有本地改动（未纳入 git 的文件不算）或和远端分叉时，提示里写明原因，不给更新按钮。命令行等价于 `qa_setup.py update`。

## 接入一个新项目

> 完整的准备清单（开工前评估、要收集的信息、出包、验收、常见坑）见 [`docs/10`](docs/10-新项目接入准备指南.md)；下面是最短路径。

**游戏侧**（桥包引用和适配器骨架由下面的 `init_project.py` 自动加，这里是手工做法）：在 Package Manager 用 git URL 加桥包（跟 `#upm` 分支；之后在编辑器菜单 Tools → device-qa → 桥与 Skill 里一键更新桥包和配套 skill、改桥设置），再按 [桥包 README](unity/com.deviceqa.autotest-bridge/README.md) 写一个 `IGameAdapter`（Package Manager 里可导入骨架样例），出一个 Development Build 的包：

```json
"com.deviceqa.autotest-bridge": "https://github.com/dehuaichendragonplus/device_qa.git#upm"
```

**电脑侧（macOS / Windows）**：要有 `adb`（Android，放进 PATH）和 Python 3。Windows 下命令里的 `python3` 换成 `py` 或 Python 的完整路径。

```bash
git clone https://github.com/dehuaichendragonplus/device_qa.git ~/device-qa   # 位置随意，下文记作 <device-qa>
python3 <device-qa>/init_project.py /path/to/项目仓库 --name myproj --adapter MyProj --dry-run           # 先看会做什么
python3 <device-qa>/init_project.py /path/to/项目仓库 --name myproj --adapter MyProj --register claude    # 接入
python3 <device-qa>/init_project.py /path/to/项目仓库 --check                                           # 查漏
python3 <device-qa>/unity_verify.py /path/to/项目仓库                                                  # 编译 + 编辑器自检，不需要手机
```

`init_project.py` 引用桥包、生成适配器骨架和 `Tools/device_qa/profiles/myproj.json`（从 [`examples/project-template.json`](examples/project-template.json)），包名和启动 Activity 自动读取；已有的内容不覆盖。多个项目的配置集中放在配置仓库时加 `--profile-repo <本机目录>`。其他 Agent 用上面的通用 MCP 配置。

- **零配置找项目**：MCP 服务由 Agent 在项目目录里拉起时，会自动读当前 git 仓库的 `Tools/device_qa/profiles/`（或 `.device-qa/profiles/`）。
- **项目根**：配置里的路径（`config_tables`、`snippet.unity_project`、`feature_scan.*`）相对项目根。项目根 = 配置里的 `root`（相对配置文件目录）；没写就是配置文件所在的 git 仓库根。
- 然后按项目实际补 `probes` / `ui` / `hide` / `feature_scan`，真机上跑 `python3 <device-qa>/qa.py --profile myproj doctor` 逐项核对表达式。
- 时间偏移 / 埋点队列 / 事件总线 / 远程配置这几段跟项目用的 SDK 有关：多个项目共用一套 SDK 时写成框架层配置（[`examples/framework-template.json`](examples/framework-template.json)），项目配置 `extends` 它；否则直接写在项目配置里。

## 设置（都可选）

优先级：环境变量 > `$DEVICE_QA_HOME/settings.json`（控制台「设置 → 全局设置」可视化编辑）> 默认值。AI 的 MCP 进程、命令行、控制台读同一份设置。

| 变量 | 作用 | 默认 |
|---|---|---|
| `DEVICE_QA_PROFILES` | 额外的配置目录，多个用 `:` 分隔，排在自动发现的目录前面 | 无 |
| `DEVICE_QA_PROFILE_REPOS` | 额外的配置仓库（多项目共用，扫描其中含 `.device-qa-root` 的 `<项目>/profiles`），多个用 `:` 分隔 | 无；另外总会扫描 `$DEVICE_QA_HOME/profile-repos/*` |
| `DEVICE_QA_NO_AUTODISCOVER` | 设成 `1` 不去当前 git 仓库里找配置 | 自动发现 |
| `DEVICE_QA_PROJECT` | 命令行工具不带 `--profile` 时用的项目（只找到一个项目时自动用它） | 无 |
| `DEVICE_QA_DOCS` | 额外的手册目录（`guide(topic='doc:…')` 能读到），放项目专属的速查 | 本仓库 `docs/` |
| `DEVICE_QA_HOME` | 租约、端口表、`settings.json`、台账问题状态等（只能用环境变量指定） | `~/.device-qa` |
| `DEVICE_QA_OUT` | 会话产物（截图、操作记录、测试结论），监控室和台账从这里读 | `$DEVICE_QA_HOME/out` |
| `DEVICE_QA_LEASE_HOURS` | 设备默认占用时长（小时） | `4` |
| `DEVICE_QA_PORT_BASE` | 按设备分配本地端口的起点 | `27200` |
| `DEVICE_QA_CONSOLE_PORT` | 可视化控制台的端口 | `8765` |
| `DEVICE_QA_DATA_REPO` | 测试数据仓库（私有 git 仓库），见 [`docs/13`](docs/13-测试数据同步.md)；用 `datasync.py setup` 或控制台接入，只设变量不会克隆 | 无（只存本机） |
| `DEVICE_QA_DATA_TESTER` | 同步时署的测试人名字 | 登录用户名 |
| `DEVICE_QA_DATA_AUTO_SYNC` | 有新结论 / 问题变化时自动同步（`0` 关闭） | 开 |
| `DEVICE_QA_DATA_SYNC_MINUTES` | 控制台定时同步间隔（分钟），`0` 关闭 | `5` |
| `DEVICE_QA_AGENT_COMMAND` | 控制台「开始测试」拉起的 Agent 命令，`{prompt}` 换成任务提示词 | 无（只建任务） |
| `DEVICE_QA_AGENT_CWD` | 拉起的 Agent 的工作目录 | 项目根目录 |
| `DEVICE_QA_WIFI_RECONNECT` | 查设备时在后台自动重连记住的 WiFi 设备（`0` 关闭） | 开 |
| `DEVICE_QA_NO_LAN_DISCOVER` | `1` 时查设备不做 WiFi 直连发现（UDP 27184） | 关 |
| `DEVICE_QA_DISCOVER_PORT` | WiFi 直连发现用的 UDP 端口，须与桥的 `AI_AUTOTEST_DISCOVER_PORT` 一致 | `27184` |

## MCP 用法

流程：`guide()` → `project_list` / `device_list` → `session_open(project, serial?)` → 其余工具带 `session_id` → `session_close`。

- 34 个工具（含记录测试结论的 `qa_record`、领取控制台测试任务的 `qa_job`）都带完整说明和只读标注；`guide(topic)` 按主题给流程 / 红线 / 坐标 / GM / 测新功能 / 错误码；4 个流程模板（MCP prompts：冒烟、复现 bug、核对 GM 改数值、按说明书测功能）；错误返回带 `hint` 和 `next_tools`。
- **一台设备同一时间只归一个会话**：文件租约默认 4 小时，任何调用自动续；被占返回 `device_busy`。占用进程死了或租约过期，别人可以接管。
- **本地端口按设备分配**（27200 起，同一设备永远同一个端口），转发一律带序列号；连上后核对 `ping.adapter` 和前台包名，对不上返回 `wrong_target`。
- **写操作门禁**：`storage set/patch`、`reflect` 赋值、`exec` / `qa_snippet`、`qa_time shift` 需要项目配置 `allow_write: true` 且 `session_open(test_account=true)`。
- **还原栈**：冻结、隐藏、时间偏移、GM 属性、BI / 事件旁听在 `session_close` 时逆序撤销；撤销不了的写操作列在返回里。
- **功能说明书**：`feature_list` / `feature_brief` 读 `<配置目录>/features/<项目>/<功能>.json`，只有 `confirmed_by` 非空的字段能当期望值。生成草稿用 skill [`skills/feature-brief-draft`](skills/feature-brief-draft/SKILL.md)。

## 命令行

```bash
python3 <device-qa>/session.py                                # 看设备与占用情况
python3 <device-qa>/wireless.py                               # 同一 WiFi：发现开着无线调试的手机、记住的设备
python3 <device-qa>/wireless.py pair 192.168.1.23:41234 123456 # Android 11+ 配对码配对（地址是配对弹窗里的）
python3 <device-qa>/wireless.py connect 192.168.1.23:37123    # 连接（地址是「无线调试」页面上的）
python3 <device-qa>/wireless.py tcpip <USB 序列号>            # USB 转无线（任何版本），之后可拔线
python3 <device-qa>/wireless.py reconnect | disconnect <地址> | forget <序列号>
python3 <device-qa>/profile.py                                # 看能找到哪些配置目录和项目
python3 <device-qa>/qa.py --profile <项目> doctor             # 配置里每个表达式在真机上求值一遍
python3 <device-qa>/qa.py --profile <项目> --editor doctor    # 同上，连本机 Unity 编辑器 Play Mode，不需要手机
python3 <device-qa>/qa.py --profile <项目> settle | probes | perf | time-shift 86400 | time-reset | bi-watch 30 | bus-watch 30
python3 <device-qa>/qa.py --profile <项目> snippet 'return Time.frameCount;'   # 档 2 代码片段（需 dotnet + HybridCLR 包）
python3 <device-qa>/release_scan.py 包.apk                    # 发版检查：包里不得有 AutoTestBridge（命中退出码 1）
python3 <device-qa>/release_scan.py --device                  # 真机上有没有 27183 监听
python3 <device-qa>/feature_scan.py --project <项目> --name <功能> --keywords a,b,c   # 功能说明书骨架
```

命令行和 MCP 走同一套租约与端口（命令行不做门禁、退出不自动还原），可以同时用在不同设备上。
项目自己的冒烟脚本 `import bridge / qa / session` 即可（把本仓库加进 `sys.path`），开会话用 `QA.connect("<项目>")` 或 `session.attach_legacy(dev, br, "<项目>")`。

## 开发

```bash
python3 tests/test_offline.py -v      # 离线测试：假桥 + 假设备，不需要真机
unity/tests/run.sh                    # 桥包离线编译 + 存档模块逻辑测试（dotnet 8 + 本机 Unity 的 DLL）
```

## 文件

| 文件 | 作用 |
|---|---|
| `console.py` + `web/console.html` + `web/console.js` | 可视化控制台：本机 HTTP 服务 + 单页界面（监控室 / 会话回放 / 测试台账 / 需求情报 / 手动操作 / 设置），直接复用 `mcp_server.py` 的工具 |
| `jobs.py` | 测试任务：按版本 / 需求 / 用例建任务、AI 领取与收尾、进度（台账里带任务 id 的结论）、按设置拉起 Agent 进程 |
| `report.py` | 测试报告：按项目 / 版本 / 需求 / 用例 / 任务从台账和需求情报生成 Markdown |
| `record.py` | 记录层：每个 MCP 进程（AI 客户端）与会话的操作、桥流水、测试结论落盘；读取侧给控制台汇总会话、台账、问题状态 |
| `datasync.py` | 测试数据同步：导出（白名单 + 打码）、推送到私有仓库、合并同事的数据、版本汇总、清理本机旧截图（[docs/13](docs/13-测试数据同步.md)） |
| `wireless.py` | 同一 WiFi 的 Android 设备：adb 无线调试配对 / 连接 / mDNS 发现 / USB 转无线 / 记住并自动重连；`device_key` 把同一台手机的 USB 与 WiFi 序列号归一（租约、端口按它记） |
| `settings.py` | 全局设置：环境变量 > `settings.json` > 默认值，带校验 |
| `compat.py` | Windows / macOS 兼容层：文件锁、进程存活检测、子进程 UTF-8 解码、命令路径解析 |
| `mcp_server.py` | MCP 服务（stdio，只用标准库）：34 个工具、错误码提示表、4 个 prompts；资源 `device-qa://docs/*`、`device-qa://features/*` |
| `session.py` | 会话层：设备租约（`~/.device-qa/leases/`）、按设备分配本地端口（`ports.json`）、清理串线转发、身份校验、写操作门禁、还原栈、操作流水；`attach_legacy` 给旧脚本占设备 |
| `bridge.py` | `Device`（adb 设备层）、`IOSDevice`（pymobiledevice3 / devicectl / WebDriverAgent，**未实测**）、`Bridge`（桥协议 v1 客户端）、`image_diff`、`storage_diff` / `numeric_deltas` |
| `qa.py` | 用例层入口：`QA.connect(project)` → doctor / settle / popups / probes / time_* / bi_* / bus_* / perf / force_config_group（未实测）/ snippet；也是命令行 |
| `profile.py` | 配置查找（环境变量 → 项目仓库自动发现 → 本仓库）、`extends` 合并、项目根解析、功能说明书读取 |
| `snippet.py` | 档 2：片段包装 → dotnet 编成唯一名 DLL → 桥 `exec` |
| `release_scan.py` | 发版扫描：APK / IPA 里找桥；`--device` 查真机 27183 监听 |
| `feature_scan.py` | 功能说明书生成器的机械扫描（配置表 / GM 代码 / BI 表 / 源码） |
| `brief_report.py` | 功能说明书总览与待确认清单（Markdown，交策划 / QA 确认；[docs/11](docs/11-测试情报生成指南.md)） |
| `confirm.py` | 版本的待确认闭环：编号清单（标明交策划 / 程序）→ 复制 / 按负责人单独提 Jira 待确认单 → AI 读答复 → 回写情报，说不清原需求的「以实现为准」结案（控制台版本页「待确认 →」；[docs/11](docs/11-测试情报生成指南.md) §4.8） |
| `init_project.py` | 新项目接入：探测工程、引用桥包、适配器骨架、项目配置 / 配置仓库登记、注册 MCP；`--check` 查漏 |
| `unity_verify.py` | 接入后的本机验证：批处理编译 + 编辑器 Play Mode 自检 |
| `qa_setup.py` | QA / 策划机器：克隆配置仓库、检查环境、生成通用 MCP 配置（install / mcp-config，`--register` 可选注册到 claude / codex）；拉取工具与配置仓库（update）；看版本（status） |
| `profiles/` | 查找链最后一站，本仓库留空（不放项目 / 公司配置） |
| `examples/` | 项目配置模板、框架层配置模板、功能说明书样例（均为虚构） |
| `skills/feature-brief-draft/` | 生成测试情报的 skill：`schema.md` 字段格式、`version-intel-workflow.md` 版本情报收集流程、`example-*.json` 虚构样例；`subagent-brief.md` 是批量生成时子代理共用规则模板 |
| `skills/skills.json` | skill 版本清单（名字、版本、文件列表）；发版时发布到 `skills` 分支，Unity 编辑器面板按它安装 / 更新 skill。加文件或改 skill 要同步改这里，发布脚本会校验 |
| `docs/` | 通用手册（环境配置、桥协议、执行器、排障、红线、MCP 设计、新项目接入、测试情报生成） |
| `tests/` | 离线测试与夹具（虚构项目 demo） |
| `unity/com.deviceqa.autotest-bridge/` | 游戏内桥的 Unity 包（Runtime/ 下是桥源码，asmdef `Game.AutoTest`） |
| `unity/tests/` | 桥包的离线测试（不进 Unity 包） |
