# 03 · iOS 真机环境配置（Mac）

> ⚠ **iOS 整条链路尚未实测**。本文是按设计和执行器里 `IOSDevice` 的实现写的操作步骤，第一次实跑后请把结果和踩到的坑补回本文与 [07](07-常见问题与排障.md)。

## 1. 结论先说

- 桥是纯 Unity C#（`TcpListener`，1.9 起绑 `0.0.0.0`，之前绑 127.0.0.1），**iOS 上同一套命令可用**；只有设备层（装包、转发、截图、点按）换工具。桥 ≥ 1.9 时同一 WiFi 也可免转发直连（见 [04](04-桥说明与协议参考.md) §2.2，iOS 上未实测；iOS 14+ 访问局域网要在 Info.plist 加 `NSLocalNetworkUsageDescription`，首次会弹「本地网络」权限，要点允许）。
- 档 2 `exec` 在 iOS 上同样可用（HybridCLR 解释执行，不是 JIT）。
- 最大的前置条件是**项目能出一个带桥的 iOS 开发包**。

## 2. 出带桥的 iOS 包（前置，需项目程序）

向项目要一个带 AutoTestBridge 的 iOS 开发包，出包方式见项目自己的文档。出包侧要满足：

| 项 | 要求 |
|---|---|
| 出包流水线 | 能从带桥的代码出 iOS 开发包（项目日常的 iOS 开发包未必带桥） |
| 签名 | 用项目的开发团队签名；**测试机 UDID 要加进开发描述文件**，加完重新生成描述文件，并让出包流程用上新的描述文件 |
| 开发模式 | 桥要求 `DEVELOPMENT_BUILD`，构建时勾 Development Build |
| bundle id | 与项目配置 `ios.bundle_id` 一致 |

## 3. Mac 端工具

| 工具 | 用途 | 安装 |
|---|---|---|
| Xcode 15+ | `xcrun devicectl` 装包 / 拉起 / 杀进程；编译 WebDriverAgent | App Store |
| pymobiledevice3 | 端口转发、截图、syslog、iOS 17+ 隧道 | `pipx install pymobiledevice3` |
| libimobiledevice（可选） | `iproxy` 端口转发 | `brew install libimobiledevice` |
| WebDriverAgent | 系统级点按 / 滑动、系统弹窗（ATT、通知权限） | `git clone https://github.com/appium/WebDriverAgent`，用自己的团队签名后装到手机 |
| Python 3 + Pillow | 执行器 | 同 Android |

## 4. 手机端设置

1. 用数据线连 Mac，手机上点"信任此电脑"。
2. 设置 → 隐私与安全性 → **开发者模式**打开（iOS 16+，需重启）。
3. 自动锁定设为"永不"；有锁屏密码时 AI 不能代输。
4. iOS 17+：开发者服务要走隧道，Mac 上常驻：

```bash
sudo pymobiledevice3 remote tunneld
```

## 5. 装包、启动、转发

```bash
xcrun devicectl list devices                                     # 拿到设备标识
xcrun devicectl device install app --device <UDID> <安装包>.ipa
xcrun devicectl device process launch --device <UDID> <bundle id>
pymobiledevice3 usbmux forward 27183 27183                       # 或 iproxy 27183 27183（单设备手工调试）
```

然后与 Android 一样连 `127.0.0.1:27183`（多设备时本地端口由会话层分配，见 [09](09-MCP服务与多项目并发设计.md)）。执行器用法：

```python
import sys; sys.path.insert(0, "<device-qa>")
import bridge as B
dev = B.IOSDevice(udid="<UDID>", bundle_id="<bundle id>", wda_url="http://127.0.0.1:8100")
dev.forward()
br = B.Bridge(); br.connect(); br.wait_ready()
```

`IOSDevice` 提供 `forward / install / launch / force_stop / screencap / pull / tap / swipe / view_size`。注意：
- `forward` 起一个常驻的 `pymobiledevice3 usbmux forward` 子进程。
- `force_stop` 实际是 `launch --terminate-existing`（devicectl 没有稳定的按包名杀进程入口），即"杀掉并重新拉起"。
- `pull` 把桥返回的路径截到 `Documents/` 之后，经 `pymobiledevice3 apps pull` 拉。
- `tap` / `swipe` 走 WDA，坐标是逻辑点（已按当前方向）。
- `perf` 不取系统侧数据，只用桥侧 `perf`。

## 6. WebDriverAgent（系统点按）

1. Xcode 打开 `WebDriverAgent.xcodeproj`，`WebDriverAgentRunner` 目标改成自己的开发团队和唯一 bundle id。
2. 运行测试：`xcodebuild -project WebDriverAgent.xcodeproj -scheme WebDriverAgentRunner -destination 'id=<UDID>' test`。
3. 转发 WDA 端口：`iproxy 8100 8100`。
4. `curl http://127.0.0.1:8100/status` 有返回即可。

只做 UI 点击（桥 `click`）时可以不装 WDA；点 3D 物品、关系统弹窗才需要它。

## 7. 与 Android 的差异（写用例时要注意）

| 点 | Android | iOS |
|---|---|---|
| 切后台 | 进程继续，Unity 不跑帧 | **进程会被挂起，桥连接会断**；回前台后要 `wait_ready()` 重连 |
| 截图 | `adb exec-out screencap` | `pymobiledevice3 developer dvt screenshot` |
| 日志 | logcat | `pymobiledevice3 syslog live`；桥 `logs` 两边一样 |
| 返回键 | `keyevent 4` | 没有，只能点界面上的返回 / 关闭 |
| 断网 | `svc wifi disable` | 没有命令行入口，需人操作控制中心或用网络调节描述文件 |
| 桥截图目录 | `/sdcard/Android/data/<包>/files/AutoTestShots` | 应用沙盒 `Documents/AutoTestShots`，用 `IOSDevice.pull` 拉 |
| 内购 | Google Play | 沙盒账号（需人登录） |

## 8. 首次实跑验收清单

跑通后在本节逐项打勾并写日期：

- [ ] 带桥的 iOS 开发包出包、装机成功
- [ ] 端口转发后 `ping` 返回 `bridge` 与 `features`
- [ ] `state.ready` 正常；`tree` / `click` 正常
- [ ] 切后台再回来，`wait_ready()` 能重连
- [ ] 系统截图、桥截图都能拉回
- [ ] WDA 点按能点中 `world_point` 算出的坐标
- [ ] `qa.py --profile <项目> doctor` 在 iOS 上的通过情况；项目自己的冒烟脚本（如有）在 iOS 上的通过情况
