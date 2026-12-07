# device-qa AutoTest Bridge（Unity 包）

游戏内的自动化桥。装进开发包后在手机上监听 `127.0.0.1:27183`，Mac 上的 device-qa（同仓库根目录的 MCP 服务 / Python 客户端）经 USB 端口转发连上来。协议见 [`docs/04`](../../docs/04-桥说明与协议参考.md)。

## 安装

> Release 包不带桥：桥和适配器的 asmdef 只在 `UNITY_EDITOR || DEVELOPMENT_BUILD` 下编译；包里的 `Editor/ReleaseGuard.cs` 在非 Development 出包时复查编出来的 DLL，出现 `Game.AutoTest*` 就让出包失败（适配器 asmdef 请命名为 `Game.AutoTest.<项目>`）。

在项目的 `Packages/manifest.json` 里加（`#` 后面固定到一个版本标签或提交，别跟着 main 漂）：

```json
"com.deviceqa.autotest-bridge": "https://github.com/dehuaichendragonplus/device_qa.git?path=unity/com.deviceqa.autotest-bridge#<标签或提交>"
```

- 程序集 `Game.AutoTest` 带 `defineConstraints: UNITY_EDITOR || DEVELOPMENT_BUILD`，**Release 包里整个程序集不存在**；`Awake` 再查一次 `Debug.isDebugBuild`。发版前用 `release_scan.py` 扫包确认。
- 只依赖 UnityEngine + UnityEngine.UI，不引用任何游戏 / SDK 程序集。SRDebugger、DOTween、Spine、Newtonsoft.Json、Google.Protobuf、HybridCLR 都按名字反射，项目里有才用，没有就对应功能返回 `unsupported`。
- 启动：`RuntimeInitializeOnLoadMethod(BeforeSceneLoad)` 自建 `DontDestroyOnLoad` 物体，不用改游戏代码。端口可用环境变量 `AI_AUTOTEST_PORT` 改，截图目录 `AI_AUTOTEST_OUT`（默认 `persistentDataPath/AutoTestShots`）。
- `exec` 命令会加载执行器推来的 DLL，等于远程代码执行，**只能进开发包**。

## 每个项目要做的：写一个 IGameAdapter

在项目自己的 asmdef 里（如 `Assets/Scripts/AutoTest.MyGame/Game.AutoTest.MyGame.asmdef`，references **只引用 `Game.AutoTest`**，同样带 `UNITY_EDITOR || DEVELOPMENT_BUILD` 约束）实现 `AutoTest.IGameAdapter`，桥启动时用反射找到第一个实现并实例化；找不到也能跑，只是 `state` 里没有 stage / 快照。

起步可以直接用骨架：Package Manager → 本包 → Samples →「IGameAdapter 骨架」→ Import（源文件在 `Samples~/AdapterTemplate/`），改名后按注释填反射路径。完整接入步骤见仓库 [docs/10 新项目接入准备指南](../../docs/10-新项目接入准备指南.md)。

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

包版本（`package.json`，标签 `bridge-vX.Y.Z`）的补丁号只改文档、样例等非运行时内容，不改 `Version`：

| 包版本 | 桥 `Version` | 变化 |
|---|---|---|
| 1.8.2 | 1.8 | 新增出包门禁 `Editor/ReleaseGuard.cs`：非 Development 包里出现 `Game.AutoTest*` 程序集时让出包失败；运行时代码不变 |
| 1.8.1 | 1.8 | 新增 Samples~ 适配器骨架；运行时代码与 1.8.0 相同 |
| 1.8.0 | 1.8 | 存档注册表 / 脱敏改为配置驱动（`storage_config`） |
