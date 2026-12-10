# device-qa AutoTest Bridge（Unity 包）

游戏内的自动化桥。装进开发包后在手机上监听 `:27183`（同时通过 UDP `27184` 响应同 WiFi 自动发现），Mac 上的 device-qa（同仓库根目录的 MCP 服务 / Python 客户端）可经 USB 端口转发或同一 WiFi 直连上来。协议见 [`docs/04`](https://github.com/dehuaichendragonplus/device_qa/blob/main/docs/04-桥说明与协议参考.md)。

## 安装

> Release 包不带桥：桥和适配器的 asmdef 只在 `UNITY_EDITOR || DEVELOPMENT_BUILD` 下编译；包里的 `Editor/ReleaseGuard.cs` 在非 Development 出包时复查编出来的 DLL，出现 `Game.AutoTest*` 就让出包失败（适配器 asmdef 请命名为 `Game.AutoTest.<项目>`）。

**推荐：跟随 `upm` 分支，在 Package Manager 里一键升级。** Window → Package Manager → 左上角 `+` → *Add package from git URL…*，填：

```
https://github.com/dehuaichendragonplus/device_qa.git#upm
```

等价于在 `Packages/manifest.json` 的 `dependencies` 里加：

```json
"com.deviceqa.autotest-bridge": "https://github.com/dehuaichendragonplus/device_qa.git#upm"
```

- `upm` 分支只包含本包（包在根目录），只在发版（推 `bridge-vX.Y.Z` 标签）时由 GitHub Actions 更新，不会跟着 main 上的未发布改动漂。
- 升级：Package Manager → 选中本包 → 右下角 **Update**，即拉取 `upm` 最新发布版；实际用的提交记在 `Packages/packages-lock.json`，提交它就能让打包机和同事用同一版。
- 需要钉死版本（如封版期间）时把 `#upm` 换成 `#upm-vX.Y.Z`；之后再改回 `#upm` 或换新标签即可升级。
- 包不用拷进工程：不要再放 `Assets/Scripts/AutoTest/` 或 `Packages/` 下的本地副本（有的话删掉，否则类型重复）。只有打包机访问不了 GitHub 时才退回本地包。

- 程序集 `Game.AutoTest` 带 `defineConstraints: UNITY_EDITOR || DEVELOPMENT_BUILD`，**Release 包里整个程序集不存在**；`Awake` 再查一次 `Debug.isDebugBuild`。发版前用 `release_scan.py` 扫包确认。
- 只依赖 UnityEngine + UnityEngine.UI，不引用任何游戏 / SDK 程序集。SRDebugger、DOTween、Spine、Newtonsoft.Json、Google.Protobuf、HybridCLR 都按名字反射，项目里有才用，没有就对应功能返回 `unsupported`。
- 启动：`RuntimeInitializeOnLoadMethod(BeforeSceneLoad)` 自建 `DontDestroyOnLoad` 物体，不用改游戏代码。端口可用环境变量 `AI_AUTOTEST_PORT` 改，截图目录 `AI_AUTOTEST_OUT`（默认 `persistentDataPath/AutoTestShots`）。
- `exec` 命令会加载执行器推来的 DLL，等于远程代码执行，**只能进开发包**。

## 编辑器面板：一键更新与桥设置

菜单 **Tools → device-qa → 桥与 Skill**：

- **桥包**：显示已装版本、引用方式（跟 `#upm` / 钉 `#upm-vX.Y.Z` / 旧写法）和 GitHub 上最新发布版，点「更新到 X」重新解析 git 依赖（钉版本的换成新标签，旧 `?path=` 写法迁到 `#upm`）。更新后提交 `Packages/packages-lock.json`。
- **Claude Code Skill**：device-qa 配套的 skill（如 `feature-brief-draft`）从 `skills` 分支按版本安装 / 更新到 `<仓库根>/.claude/skills/`（目录可改）；装的版本记在 skill 目录的 `.deviceqa-skill.json`。用 `ln -s` 链到本地 device-qa 的 skill 不动它。skill 里的命令仍要用本机的 device-qa 仓库。
- **桥设置**（1.10 起）：启用桥、监听方式（所有网卡 = USB 转发 + WiFi 直连 / 仅 127.0.0.1）、局域网发现、TCP 端口、发现端口。保存到 `ProjectSettings/DeviceQaBridge.json`（提交进仓库，团队共用），编辑器 Play Mode 直接生效；出 **Development** 包时临时放进 `Assets/DeviceQaGenerated/Resources/` 打进包，出包后删掉，Release 包不带。优先级：环境变量 `AI_AUTOTEST_*` > 项目设置 > 默认值。
- **运行状态**：Play Mode 下桥是否在监听、本机可用的 WiFi 直连序列号（`lan:<IP>:<端口>`，可复制）。
- **更新源**：默认 `https://raw.githubusercontent.com/dehuaichendragonplus/device_qa`，访问不了 GitHub 时换成镜像；可开「启动时检查」，每天最多一次，有更新在 Console 提示。面板的本机设置在 `UserSettings/DeviceQaPanel.json`（不进仓库）。

## 每个项目要做的：写一个 IGameAdapter

在项目自己的 asmdef 里（如 `Assets/Scripts/AutoTest.MyGame/Game.AutoTest.MyGame.asmdef`，references **只引用 `Game.AutoTest`**，同样带 `UNITY_EDITOR || DEVELOPMENT_BUILD` 约束）实现 `AutoTest.IGameAdapter`，桥启动时用反射找到第一个实现并实例化；找不到也能跑，只是 `state` 里没有 stage / 快照。

起步可以直接用骨架：Package Manager → 本包 → Samples →「IGameAdapter 骨架」→ Import（源文件在 `Samples~/AdapterTemplate/`），改名后按注释填反射路径。完整接入步骤见仓库 [docs/10 新项目接入准备指南](https://github.com/dehuaichendragonplus/device_qa/blob/main/docs/10-新项目接入准备指南.md)。

**游戏类型一律经 `AutoTest.Reflect` 按全名取**（`Reflect.FindType("MyGame.GameManager")`、`GetStatic` / `Get` / `Call` / `CallGeneric` / `EnumValue`），不要在 adapter 的 asmdef 里引用游戏程序集：用 HybridCLR 的项目里游戏逻辑程序集是热更的，AOT 侧硬引用会让出包时的 UnityLinker 失败（编辑器里却能编译能跑）。

| 成员 | 作用 |
|---|---|
| `Name` | 项目名，进 `ping` / `state` 的 `adapter`；要和项目配置的 `bridge.adapter` 一致，执行器靠它防连错游戏 |
| `Stage` | 当前 Stage / 场景名，`wait_until "state.stage == X"` 靠它 |
| `IsReady` | 进到可操作的主界面了 |
| `Snapshot()` | 货币、关卡、弹窗栈、UI 栈……键名项目自定，进 `state`；标准键 `popups`（当前弹窗名列表）、`ui_stack` |
| `UiRoot` | UI 根 Transform，`find` / `click` 的相对路径先从它下面找 |
| `Prepare(dict)` | 用例前置，标准键 `clear_data` / `skip_tutorial` / `to_home` / `settle` |
| `Gm(...)` | 返回 `handled=false` 时走桥默认的 SRDebugger 反射路径 |

## 配置驱动的能力

time / bi / bus / storage / ui / probe 这些命令"用在哪个对象上"全部由执行器从项目配置随命令下发，桥里不写任何项目或 SDK 的类型名。配置写法见仓库根目录 `examples/framework-template.json`、`examples/project-template.json`。

- **storage**（1.8 起配置驱动）：`registries` 列出按顺序尝试的存档注册表（`owner` 反射表达式 + 值类型基类名 `base_type`，或直接 `map` 表达式），`save` 是写入后的落盘表达式（可用 `$owner`、`$entry`），`redact` 是要打码的存档名。没配 storage 时存档命令返回 `unsupported`。
- **非 SDK 的 BI**：项目的 BI 发送入口加一行（包在 `#if UNITY_EDITOR || DEVELOPMENT_BUILD`）`AutoTest.BiTap.Record(eventName, paramsDictionary);`。

## 版本

`AutoTestBridge.Version` 与 `ping.bridge` 一致；执行器按 `ping.features` 判能力，不按版本号。各版本加了什么见 `Runtime/AutoTestBridge.cs` 文件头。

包版本（`package.json`，标签 `bridge-vX.Y.Z`）的补丁号只改文档、样例等非运行时内容，不改 `Version`。

发版：改 `package.json` 的 `version` 并提交 → 推 `bridge-vX.Y.Z` 标签（必须与 `version` 一致）→ GitHub Actions（`.github/workflows/publish-upm.yml`）自动把包拆到 `upm` 分支并打 `upm-vX.Y.Z` 标签，同时把 `skills/` 发布到 `skills` 分支，项目在 Package Manager 或编辑器面板里即可更新。只更新 skill：改 `skills/skills.json` 里对应 skill 的 `version` 并提交，推 `skills-vX` 标签（任意不重复的名字）。Actions 不可用时在仓库根目录手动跑 `unity/publish_upm.sh`（`--dry-run` 先看，`--skills-only` 只发 skill）。标签、GitHub Release 与发布后核对见仓库 [`docs/12-发版流程.md`](../../docs/12-发版流程.md)。

| 包版本 | 桥 `Version` | 变化 |
|---|---|---|
| 1.11.0 | 1.11 | 新命令 `app`（`op=restart`）：桥自己重启游戏进程（拉起入口 Activity 后结束进程），局域网直连没有 adb 也能测「杀进程重进 / 冷启动」；仅 Android，feature `app_restart` |
| 1.10.1 | 1.10 | 编辑器面板：链接到本地 device-qa 的 skill 可一键「改用 GitHub 版」（只删链接本身，换成下载副本）；已是最新的 skill 不再显示易误解的「→ 最新」 |
| 1.10.0 | 1.10 | 编辑器面板（Tools → device-qa）：桥包 / skill 一键更新、桥设置；项目级桥设置 `ProjectSettings/DeviceQaBridge.json`（启用 / 监听 / 发现 / 端口），`ping` 带 `config`，feature `bridge_config` |
| 1.9.0 | 1.9 | 默认监听 `0.0.0.0:27183`（仍兼容本机回环转发），新增 UDP `27184` 同 WiFi 自动发现（`lan_discover`）与截图回传（`file_b64`） |
| 1.8.2 | 1.8 | 新增出包门禁 `Editor/ReleaseGuard.cs`：非 Development 包里出现 `Game.AutoTest*` 程序集时让出包失败；运行时代码不变 |
| 1.8.1 | 1.8 | 新增 Samples~ 适配器骨架；运行时代码与 1.8.0 相同 |
| 1.8.0 | 1.8 | 存档注册表 / 脱敏改为配置驱动（`storage_config`） |
