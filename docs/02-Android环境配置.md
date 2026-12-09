# 02 · Android 真机环境配置（Mac）

> 在 macOS + 小米手机上跑通过。其他机型同理，差别主要在开发者选项的位置和名称。

## 1. Mac 端工具

| 工具 | 用途 | 安装 | 自检 |
|---|---|---|---|
| adb（platform-tools） | 装包、端口转发、截图、点按、logcat | Android Studio 自带（`~/Library/Android/sdk/platform-tools`），或 `brew install --cask android-platform-tools` | `adb version` |
| Python 3.10+ | 执行器 | `brew install python` | `python3 --version` |
| Pillow | 图像比对、截图缩放 | `python3 -m pip install Pillow` | `python3 -c "import PIL"` |
| openpyxl（可选） | 读需求 xlsx | `python3 -m pip install openpyxl` | — |
| .NET SDK 8（可选） | 档 2 代码片段编译（`snippet.py`） | `brew install --cask dotnet-sdk` | `dotnet --version` |

把 adb 加进 PATH（`~/.zshrc`）：

```bash
export PATH="$HOME/Library/Android/sdk/platform-tools:$PATH"
```

> macOS 没有 GNU `timeout` 命令，脚本里不要用；Python 里用 `subprocess.run(..., timeout=)`。

## 2. 手机端设置

1. **开发者选项**：设置 → 关于手机 → 连点"版本号"7 次（小米为"MIUI / HyperOS 版本"）。
2. 开发者选项里打开：
   - USB 调试
   - **USB 调试（安全设置）**（小米必须开，否则 `adb input tap` 报 `INJECT_EVENTS permission`）
   - USB 安装（允许 adb 装包）
   - 可选：停用"锁屏后自动关闭 USB 调试"、"不锁定屏幕（充电时）"
3. 第一次连 Mac 时手机弹"允许 USB 调试"，勾"始终允许"。
4. 屏幕：自动锁屏调到最长；**手机有 PIN 时 AI 不能代输**，开测前请人解锁。
5. 关掉省电模式 / 后台限制，避免游戏切后台被杀。

自检：

```bash
adb devices -l          # 状态必须是 device（unauthorized = 没点允许；offline = 重插线）
adb shell input tap 10 10 && echo 注入点按正常
```

## 3. 拿带桥的包

只有**带 AutoTestBridge 的开发包**（下文简称"带桥的包"）能连桥。向项目要一个，出包方式见项目自己的文档。要点：

- 桥只进开发包（`DEVELOPMENT_BUILD`），Release 包里没有，连不上是正常的。
- 分发渠道通常要登录鉴权，**AI 下载不了时请人下载，再告诉 AI 本机路径**。
- 出包流水线（如 Jenkins）常被多人共用，装包前核对这个包来自哪个分支 / 哪次构建，别装成别人的实验包。
- 项目日常的开发包如果没带桥，只能做纯黑盒（截图 + adb 点按 + logcat）。

## 4. 装包与启动

```bash
adb install -r -d <安装包>.apk                  # -r 覆盖，-d 允许降版本；与已装的包同签名时存档保留
adb shell am start -n <包名>/<Activity>            # 拉起
adb shell am force-stop <包名>                     # 杀进程
```

- `<包名>`、`<Activity>` 分别是项目配置里的 `package`、`android.activity`；不知道 Activity 时 `adb shell monkey -p <包名> -c android.intent.category.LAUNCHER 1` 也能拉起。
- 签名不同时 `install -r` 会失败，只能先卸载（存档会丢），卸载前先确认。
- 首次安装常会走隐私 / 广告同意流程，需要人看一眼或按界面点同意。

## 5. 连桥

推荐直接用会话层，它会占设备、按设备分配本地端口（27200 起）、带序列号转发、连桥并核对身份：

```bash
python3 <device-qa>/qa.py --profile <项目> doctor     # 配置里每个表达式在真机上求值一遍
```

用 MCP 时就是 `session_open(project, serial?)` → `qa_doctor`。

单设备手工调试也可以自己转发（多设备时别这样，本地端口会串）：

```bash
adb forward tcp:27183 tcp:27183
python3 -c "
import sys; sys.path.insert(0,'<device-qa>'); import bridge as B
br=B.Bridge(); print(br.connect()); br.wait_ready(); print(br.state())"
```

**同一 WiFi 直连（桥 ≥ 1.9，免 adb）**：手机开着带桥 1.9 的开发包、和 Mac 在同一 WiFi，控制台监控室的设备池里会自动出现标「WiFi 直连」的设备；命令行列出：

```bash
python3 -c "import sys; sys.path.insert(0,'<device-qa>'); import wireless as W; print(W.discover_lan())"
python3 <device-qa>/qa.py --profile <项目> --serial lan:<手机IP>:27183 doctor
```

直连只能做游戏内的事（UI、GM、探针、日志、存档、游戏内截图），不能装包、拉起 / 杀进程、系统截图和系统按键；需要这些时用 USB，或在控制台「无线连接」里连无线 adb。区别和排障见 [04](04-桥说明与协议参考.md) §2.2。

`ping` 返回 `bridge` 版本和 `features` 列表、`state.ready: true` 即可；能力按 `features` 判（见 [04](04-桥说明与协议参考.md)）。项目如果有自己的冒烟脚本，这时可以跑一遍。

## 6. 常用 adb 速查

| 目的 | 命令 |
|---|---|
| 截图 | `adb exec-out screencap -p > a.png` |
| 录屏（最长 180 秒） | `adb shell screenrecord /sdcard/r.mp4`，Ctrl+C 停，再 `adb pull /sdcard/r.mp4` |
| 点按 / 滑动 | `adb shell input tap X Y`；`adb shell input swipe X1 Y1 X2 Y2 300` |
| 返回 / Home | `adb shell input keyevent 4` / `3` |
| 输入文字（仅 ASCII） | `adb shell input text 2001` |
| 物理分辨率 | `adb shell wm size` |
| 当前前台 | `adb shell dumpsys window \| grep mCurrentFocus` |
| 游戏日志 | `adb logcat -s Unity:V` ；清空 `adb logcat -c` |
| 断网 / 恢复 | `adb shell svc wifi disable` / `enable`；`svc data disable` / `enable` |
| 性能 | `adb shell dumpsys meminfo <包名>`；`dumpsys battery` |
| 桥截图拉回 | `adb pull /sdcard/Android/data/<包名>/files/AutoTestShots/<名>_sc.png`（目录见项目配置 `android.shot_dir`） |
| 桥是否在听 | `python3 <device-qa>/release_scan.py --device` |

## 7. 已知环境限制

- **国内网络下 Google Play 不可用**：内购点下去提示"无法连接到 Google 服务器"，日志里大量"找不到商品（Product）"之类的报错。内购要在能连 Google 的网络 + 登录了 Google 账号的手机上测。
- 广告填充受地区 / 网络影响，NoFill 不是缺陷。
- 推送到达、真实扣款、服务器压测不在本方案范围。
