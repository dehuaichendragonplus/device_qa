#!/usr/bin/env python3
"""真机自动化客户端：经 USB 端口转发连游戏内 AutoTestBridge（协议 v1，桥代码是 UPM 包 com.deviceqa.autotest-bridge，项目按 git URL …/device_qa.git#upm 引用）。

协议：一行一个 JSON，{"id":n,"cmd":"...","args":{...}} → {"id":n,"ok":true,"data":{...}} / {"ok":false,"code":..,"error":..}。
桥 1.4 新增 storage / reflect / freeze / hide / world_point；连 1.3 包时这些命令返回 unknown_cmd。
桥 1.5 新增 probe / ui / time / bi / bus / perf / exec，项目相关的参数都从项目配置来，见 profile.py / qa.py；协议见 docs/04。
设备侧端口 27183，只听 127.0.0.1，所以必须先做端口转发：
  Android：adb -s <序列号> forward tcp:<本地端口> tcp:27183
  iOS    ：iproxy <本地端口> 27183（libimobiledevice）或 pymobiledevice3 usbmux forward <本地端口> 27183
单设备手工用时本地端口沿用 27183；多设备 / 多会话并发时由 session.py 按设备分配本地端口（27200 起），见 docs/09。
桥只存在于开发包 / AI 包（asmdef 约束 UNITY_EDITOR || DEVELOPMENT_BUILD），Release 包里连不上是正常的。
"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import compat as C  # noqa: E402

PORT = 27183                      # 设备侧桥端口；也是单设备手工用时的本地端口默认值
PACKAGE = None                   # 不内置任何项目的包名：一律从 profile 传 package（Device(package=prof["package"])）


class BridgeError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code}: {msg}")
        self.code = code


class Device:
    """设备层：安装 / 拉起 / 端口转发 / 拉文件。现在只实现 Android（adb），iOS 见 docs 方案 §iOS。"""

    def __init__(self, serial=None, package=PACKAGE, activity=None):
        self.serial = serial
        self.package = package
        self.activity = activity   # 给了就用 am start -n 包/入口 拉起，否则用 monkey 走 LAUNCHER

    def adb(self, *args, check=True, timeout=120):
        cmd = ["adb"] + (["-s", self.serial] if self.serial else []) + list(args)
        r = subprocess.run(cmd, capture_output=True, **C.TEXT, timeout=timeout)
        if r.returncode != 0 and self._wifi_dropped(r):
            # WiFi 连接的设备掉线（手机息屏、换了网络又回来）：重连一次再试
            subprocess.run(["adb", "connect", self.serial], capture_output=True, **C.TEXT, timeout=15)
            r = subprocess.run(cmd, capture_output=True, **C.TEXT, timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} 失败：{r.stderr.strip() or r.stdout.strip()}")
        return r.stdout

    def _wifi_dropped(self, r):
        import re
        # 只认 adb 自己的连接错误，不认 shell 命令输出（否则一条失败的命令会被执行两次）
        return bool(self.serial and re.match(r"^[\d.]+:\d+$", self.serial)
                    and re.search(r"error: (device .*(not found|offline)|closed|no devices)", (r.stderr or "").lower()))

    def forward(self, port=PORT, device_port=PORT):
        """本地 port → 设备 device_port。不带序列号且接了多台设备时 adb 会报错，并发场景一律给 serial。"""
        self.adb("forward", f"tcp:{port}", f"tcp:{device_port}")

    def forward_remove(self, port):
        self.adb("forward", "--remove", f"tcp:{port}", check=False)

    def launch(self, package=None):
        package = package or self.package
        if self.activity and package == self.package:
            self.adb("shell", "am", "start", "-n", f"{package}/{self.activity}", check=False)
        else:
            self.adb("shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1", check=False)

    def force_stop(self, package=None):
        self.adb("shell", "am", "force-stop", package or self.package)

    def net_state(self):
        """手机的 WiFi / 移动数据开关：{wifi: bool, data: bool}。"""
        def on(key):
            return self.adb("shell", "settings", "get", "global", key, check=False, timeout=15).strip() == "1"
        return {"wifi": on("wifi_on"), "data": on("mobile_data")}

    def net_set(self, wifi=None, data=None):
        """开 / 关 WiFi、移动数据（None 不动）。桥走 USB 转发，不受影响。返回改完后的状态。"""
        if wifi is not None:
            self.adb("shell", "svc", "wifi", "enable" if wifi else "disable", timeout=20)
        if data is not None:
            self.adb("shell", "svc", "data", "enable" if data else "disable", timeout=20)
        time.sleep(1.5)
        return self.net_state()

    def install(self, apk):
        """覆盖安装、允许降版本（带桥包与同项目的日常开发包签名一致时可直接覆盖，存档保留；见 07）。"""
        return self.adb("install", "-r", "-d", apk, timeout=600)

    def foreground(self):
        """当前前台窗口（mCurrentFocus 那一行），拿不到返回空串。"""
        out = self.adb("shell", "dumpsys", "window", check=False)
        for line in out.splitlines():
            if "mCurrentFocus" in line:
                return line.strip()
        return ""

    def app_version(self, package=None):
        """已装包的 versionName / versionCode（读不到返回空字典）。"""
        out = self.adb("shell", "dumpsys", "package", package or self.package, check=False, timeout=30)
        v = {}
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("versionName=") and "name" not in v:
                v["name"] = line.split("=", 1)[1].strip()
            elif line.startswith("versionCode=") and "code" not in v:
                v["code"] = line.split("=", 1)[1].split()[0]
        return v

    def is_foreground(self, package=None):
        return (package or self.package) in self.foreground()

    def keyguard_showing(self):
        """锁屏是否显示（各厂商字段不同，尽力判断）。AI 不代输 PIN，锁着就请人解锁。"""
        out = self.adb("shell", "dumpsys", "window", check=False)
        return any(k in out for k in ("mDreamingLockscreen=true", "mShowingLockscreen=true", "isKeyguardShowing=true", "mKeyguardShowing=true"))

    def key(self, keycode):
        self.adb("shell", "input", "keyevent", str(keycode))

    def text(self, s):
        """adb input text 只能 ASCII；空格要转成 %s。"""
        self.adb("shell", "input", "text", s.replace(" ", "%s"))

    def pull(self, remote, local):
        self.adb("pull", remote, local)
        return local

    def screencap(self, local):
        """系统级截图（含系统栏、系统弹窗），和桥的游戏内截图互补。"""
        cmd = ["adb"] + (["-s", self.serial] if self.serial else []) + ["exec-out", "screencap", "-p"]
        with open(local, "wb") as f:
            subprocess.run(cmd, stdout=f, check=True, timeout=60)
        return local

    def model(self):
        return self.adb("shell", "getprop", "ro.product.model").strip()

    def screen_size(self):
        """物理分辨率（竖屏宽 × 高）。wm size 有 Override 时取 Override（实际渲染用的那个）。"""
        out = self.adb("shell", "wm", "size")
        size = None
        for line in out.splitlines():
            if ":" in line:
                size = line.split(":", 1)[1].strip()  # 后出现的 Override 覆盖 Physical
        w, h = (int(x) for x in size.split("x"))
        return w, h

    def rotation(self):
        """当前显示方向：0 竖屏、1 / 3 横屏、2 倒竖。依次尝试 dumpsys input 的 SurfaceOrientation（旧版）、
        orientation=N / ROTATION_90（新版），再退回 dumpsys window 的 mCurrentRotation。都读不到当竖屏。"""
        import re
        out = self.adb("shell", "dumpsys", "input", check=False)
        m = re.search(r"SurfaceOrientation:\s*(\d)", out) or re.search(r"\borientation=(\d)\b", out)
        if m:
            return int(m.group(1))
        m = re.search(r"ROTATION_(0|90|180|270)", out)
        if not m:
            m = re.search(r"mCurrentRotation=(?:ROTATION_)?(\d+)", self.adb("shell", "dumpsys", "window", "displays", check=False))
        if m:
            v = int(m.group(1))
            return v // 90 if v >= 90 else v
        return 0

    def view_size(self):
        """按当前方向的屏幕宽高（横屏时宽高对调），和游戏里的 Screen 方向一致。"""
        w, h = self.screen_size()
        return (h, w) if self.rotation() in (1, 3) else (w, h)

    def _px(self, nx, ny):
        w, h = self.view_size()
        return int(round(nx * w)), int(round(ny * h))

    def tap(self, nx, ny):
        """系统级点按：归一化坐标（原点左上，桥 world_point 的 normalized）× 当前方向的屏幕尺寸。不经过游戏的输入接缝。
        input tap 收的是当前显示方向下的坐标，所以横屏时宽高要对调。"""
        x, y = self._px(nx, ny)
        self.adb("shell", "input", "tap", str(x), str(y))
        return x, y

    def swipe(self, nx0, ny0, nx1, ny1, ms=300):
        """系统级滑动（归一化坐标，按当前方向换算）。"""
        x0, y0 = self._px(nx0, ny0)
        x1, y1 = self._px(nx1, ny1)
        self.adb("shell", "input", "swipe", str(x0), str(y0), str(x1), str(y1), str(int(ms)))
        return (x0, y0), (x1, y1)

    def perf(self, package=None):
        """系统侧性能：PSS 总量与分项（dumpsys meminfo）、进程 CPU%（top 一次）、电池温度（℃）。取不到的项为 None。"""
        package = package or self.package
        r = {"pss_total_mb": None, "java_heap_mb": None, "native_heap_mb": None, "graphics_mb": None, "cpu_pct": None, "battery_temp_c": None}
        mem = self.adb("shell", "dumpsys", "meminfo", package, check=False)
        for line in mem.splitlines():
            t = line.strip()
            parts = t.split()
            def num(i):
                try:
                    return round(int(parts[i]) / 1024.0, 1)
                except (IndexError, ValueError):
                    return None
            if t.startswith("TOTAL PSS:") or t.startswith("TOTAL:"):
                r["pss_total_mb"] = num(2 if t.startswith("TOTAL PSS:") else 1)
            elif t.startswith("Java Heap:"):
                r["java_heap_mb"] = num(2)
            elif t.startswith("Native Heap:") and r["native_heap_mb"] is None and len(parts) >= 3 and parts[2].isdigit():
                r["native_heap_mb"] = num(2)
            elif t.startswith("Graphics:"):
                r["graphics_mb"] = num(1)
        pid = self.adb("shell", "pidof", package, check=False).strip().split()
        if pid:
            top = self.adb("shell", "top", "-b", "-n", "1", "-p", pid[0], check=False)
            for line in top.splitlines():
                cols = line.split()
                if cols and cols[0] == pid[0]:
                    for i, c in enumerate(cols):
                        if c in ("R", "S", "D") and i + 1 < len(cols):
                            try:
                                r["cpu_pct"] = float(cols[i + 1])
                            except ValueError:
                                pass
                            break
        bat = self.adb("shell", "dumpsys", "battery", check=False)
        for line in bat.splitlines():
            if line.strip().startswith("temperature:"):
                try:
                    r["battery_temp_c"] = int(line.split(":")[1]) / 10.0
                except ValueError:
                    pass
        return r


class IOSDevice:
    """iOS 设备层（docs/03）。手头没有 iOS 真机，以下全部【未实测】。
    依赖：pymobiledevice3（pipx install pymobiledevice3；iOS 17+ 先 sudo pymobiledevice3 remote tunneld）、Xcode 15+ 的 xcrun devicectl；
    点按 / 滑动走 WebDriverAgent（先用 Xcode 把 WDA 装到手机并 iproxy 8100 8100），wda_url 默认 http://127.0.0.1:8100。"""

    def __init__(self, udid=None, bundle_id=None, wda_url="http://127.0.0.1:8100"):
        self.udid = udid
        self.serial = udid          # 和 Device 统一：会话层按 serial 加锁 / 分端口
        self.bundle_id = bundle_id
        self.package = bundle_id
        self.wda_url = wda_url.rstrip("/")
        self._fwd = None
        self._wda_session = None

    def _pmd(self, *args, check=True, timeout=120):
        cmd = ["pymobiledevice3"] + list(args) + (["--udid", self.udid] if self.udid else [])
        r = subprocess.run(cmd, capture_output=True, **C.TEXT, timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} 失败：{r.stderr.strip() or r.stdout.strip()}")
        return r.stdout

    def _devicectl(self, *args, check=True, timeout=300):
        cmd = ["xcrun", "devicectl"] + list(args)
        r = subprocess.run(cmd, capture_output=True, **C.TEXT, timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} 失败：{r.stderr.strip() or r.stdout.strip()}")
        return r.stdout

    def forward(self, port=PORT, device_port=PORT):
        """usbmux 端口转发（后台常驻进程）；桥只听设备本机回环，usbmuxd 正好连到那里。"""
        if self._fwd and self._fwd.poll() is None:
            return
        cmd = ["pymobiledevice3", "usbmux", "forward", str(port), str(device_port)] + (["--udid", self.udid] if self.udid else [])
        self._fwd = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)

    def forward_remove(self, port=None):
        if self._fwd and self._fwd.poll() is None:
            self._fwd.terminate()
        self._fwd = None

    def foreground(self):
        return ""   # 【未实现】iOS 没有稳定的命令行取前台应用入口

    def is_foreground(self, package=None):
        return True  # 取不到就不拦；桥连得上说明游戏在前台（iOS 后台会挂起断连）

    def keyguard_showing(self):
        return False

    def install(self, ipa_or_app):
        dev = ["--device", self.udid] if self.udid else []
        self._devicectl("device", "install", "app", *dev, ipa_or_app)

    def launch(self, bundle_id=None):
        dev = ["--device", self.udid] if self.udid else []
        self._devicectl("device", "process", "launch", *dev, "--terminate-existing", bundle_id or self.bundle_id)

    def force_stop(self, bundle_id=None):
        self.launch(bundle_id)  # devicectl 没有按包名杀进程的稳定入口；--terminate-existing 重启等效于先杀

    def screencap(self, local):
        self._pmd("developer", "dvt", "screenshot", local)
        return local

    def pull(self, remote, local):
        """拉桥截图：remote 是桥返回的 Application.persistentDataPath 下路径，取 Documents 之后的相对部分经 house_arrest 拉。"""
        rel = remote.split("/Documents/", 1)[-1]
        self._pmd("apps", "pull", self.bundle_id, "Documents/" + rel, local)
        return local

    def _wda(self, method, path, body=None):
        import urllib.request
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.wda_url + path, data=data, method=method, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode() or "{}")

    def _session(self):
        if not self._wda_session:
            self._wda_session = self._wda("POST", "/session", {"capabilities": {}})["sessionId"]
        return self._wda_session

    def view_size(self):
        v = self._wda("GET", f"/session/{self._session()}/window/size")["value"]
        return int(v["width"]), int(v["height"])   # WDA 用逻辑点，已按当前方向

    def tap(self, nx, ny):
        w, h = self.view_size()
        x, y = nx * w, ny * h
        self._wda("POST", f"/session/{self._session()}/wda/tap", {"x": x, "y": y})
        return x, y

    def swipe(self, nx0, ny0, nx1, ny1, ms=300):
        w, h = self.view_size()
        self._wda("POST", f"/session/{self._session()}/wda/dragfromtoforduration",
                  {"fromX": nx0 * w, "fromY": ny0 * h, "toX": nx1 * w, "toY": ny1 * h, "duration": ms / 1000.0})

    def perf(self, package=None):
        return {"note": "iOS 系统侧性能未实现（可用 pymobiledevice3 developer dvt sysmon），以桥 perf 为准"}

    def app_version(self, package=None):
        """已装包的 CFBundleShortVersionString / CFBundleVersion（pymobiledevice3 apps query；读不到返回空字典）。【未实测】"""
        bid = package or self.bundle_id
        if not bid:
            return {}
        try:
            data = json.loads(self._pmd("apps", "query", bid, check=False, timeout=60) or "{}")
        except (ValueError, RuntimeError, subprocess.SubprocessError, OSError):
            return {}
        info = data.get(bid) if isinstance(data, dict) and isinstance(data.get(bid), dict) else data if isinstance(data, dict) else {}
        v = {}
        if info.get("CFBundleShortVersionString"):
            v["name"] = str(info["CFBundleShortVersionString"])
        if info.get("CFBundleVersion"):
            v["code"] = str(info["CFBundleVersion"])
        return v


class LanDevice:
    """同一 WiFi 下局域网直连设备（不经过 adb / usbmux，直接连 Unity AutoTestBridge）：
    支持游戏内操作、UI 点击/滑动、GM、探针、日志、存档与截图回传；不支持未开游戏时拉起/装包和系统级按键。"""

    def __init__(self, serial, package=PACKAGE, info=None):
        self.serial = serial
        info = info or {}
        if info.get("host") and info.get("port"):
            self.host, self.port = info["host"], int(info["port"])
        else:
            rest = str(serial)[4:] if str(serial).startswith("lan:") else str(serial)
            h, _, p = rest.rpartition(":")
            self.host, self.port = h.strip("[]"), int(p or PORT)
        self.package = package or info.get("app_id")
        self.platform = info.get("platform") or "android"
        self.model_name = info.get("model") or info.get("name") or self.host
        self.app_ver = info.get("app_version") or ""
        self.screen = info.get("screen") or ""
        self.br = None

    def forward(self, port=PORT, device_port=PORT):
        pass   # 直连手机 IP:端口，不需要本地端口转发

    def forward_remove(self, port=None):
        pass

    def keyguard_showing(self):
        return False

    def is_foreground(self, package=None):
        return True

    def foreground(self):
        return self.package or ""

    def model(self):
        return self.model_name

    def app_version(self, package=None):
        return {"name": self.app_ver} if self.app_ver else {}

    def screen_size(self):
        s = self.screen
        if self.br and self.br.sock and not s:
            try:
                s = (self.br.call("ping") or {}).get("screen") or ""
                self.screen = s
            except Exception:  # noqa: BLE001
                pass
        if "x" in str(s):
            try:
                w, h = str(s).split("x", 1)
                return int(w), int(h)
            except ValueError:
                pass
        return 1080, 1920

    def view_size(self):
        return self.screen_size()

    def screencap(self, local):
        raise RuntimeError("局域网直连模式没有 adb，不支持系统截图（mode=system）；请用游戏内截图（mode=bridge）")

    def launch(self, package=None):
        pass

    def force_stop(self, package=None):
        raise RuntimeError("局域网直连模式没有 adb，不能杀进程重启；桥包升到 1.11 后可以（桥自重启），否则请在手机上手动重启游戏，或先连接无线 adb")

    def install(self, pkg):
        raise RuntimeError("局域网直连模式没有 adb，不能安装安装包；请用 USB 或无线 adb")

    def pull(self, remote, local):
        import base64
        if not self.br or not self.br.sock:
            raise RuntimeError("桥未连接，无法拉取截图")
        try:
            d = self.br.call("file_b64", path=remote)
        except BridgeError as e:
            raise RuntimeError(str(e)) from e
        with open(local, "wb") as f:
            f.write(base64.b64decode(d["b64"]))
        return local

    def tap(self, nx, ny):
        if not self.br or not self.br.sock:
            raise RuntimeError("桥未连接")
        self.br.call("click_xy", x=float(nx), y=1.0 - float(ny), normalized=True)
        w, h = self.view_size()
        return int(round(nx * w)), int(round(ny * h))

    def swipe(self, nx0, ny0, nx1, ny1, ms=300):
        if not self.br or not self.br.sock:
            raise RuntimeError("桥未连接")
        steps = max(4, min(20, int(ms // 40)))
        self.br.call("drag", from_xy=[float(nx0), 1.0 - float(ny0)], to_xy=[float(nx1), 1.0 - float(ny1)], normalized=True, steps=steps)
        w, h = self.view_size()
        return (int(round(nx0 * w)), int(round(ny0 * h))), (int(round(nx1 * w)), int(round(ny1 * h)))


class Bridge:
    def __init__(self, host="127.0.0.1", port=PORT, timeout=30):
        self.addr = (host, port)
        self.timeout = timeout
        self.sock = None
        self.buf = b""
        self.seq = 0
        # 会话层钩子（session.py）：before_call(cmd, args) 可抛异常拦下写操作；after_call(cmd, args, data, err) 记流水 / 还原栈
        self.before_call = None
        self.after_call = None
        # 项目配置的 storage 段（桥 1.8 起存档注册表 / 落盘 / 打码由执行器下发）：storage 命令带 config、probe 带 storage_config。
        # 会话层 / QA / attach_legacy 按 profile 设置；旧桥（≤1.7）忽略这个参数，仍按内置规则找存档。
        self.storage_config = None
        self._lock = threading.RLock()   # 同一连接上请求 / 回包不能交错；多线程（MCP 服务）共用一个 Bridge 时串行

    # ---------- 连接 ----------
    def connect(self, wait_s=120):
        """设备上的游戏刚拉起时桥还没监听（adb forward 会先接受再断开），轮询 ping 直到有回包。"""
        deadline = time.time() + wait_s
        last = None
        while time.time() < deadline:
            try:
                self.close()
                self.sock = socket.create_connection(self.addr, timeout=5)
                self.sock.settimeout(self.timeout)
                return self.call("ping")
            except (OSError, ConnectionError, BridgeError, ValueError) as e:
                last = e
                time.sleep(2)
        raise TimeoutError(f"{wait_s} 秒内连不上桥：{last}")

    def wait_ready(self, timeout_s=180):
        """冷启动时游戏会经历 Launcher → 热更 → 登录，桥可能断开重来；断了就重连，直到 state.ready。"""
        deadline = time.time() + timeout_s
        last = None
        while time.time() < deadline:
            try:
                if self.sock is None:
                    self.connect(wait_s=max(5, int(deadline - time.time())))
                return self.wait_until("state.ready == true", timeout_s=max(5, int(deadline - time.time())))
            except (ConnectionError, OSError, BridgeError) as e:
                last = e
                self.close()
                time.sleep(2)
        raise TimeoutError(f"{timeout_s} 秒内游戏未就绪：{last}")

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock, self.buf = None, b""

    # ---------- 收发 ----------
    def call(self, cmd, timeout=None, **args):
        if isinstance(self.storage_config, dict):
            if cmd == "storage":
                args.setdefault("config", self.storage_config)
            elif cmd == "probe":
                args.setdefault("storage_config", self.storage_config)
        with self._lock:
            return self._call_hooked(cmd, timeout, args)

    def _call_hooked(self, cmd, timeout, args):
        if self.before_call:
            self.before_call(cmd, args)
        if not self.after_call:
            return self._call(cmd, timeout, args)
        try:
            data = self._call(cmd, timeout, args)
        except Exception as e:
            self.after_call(cmd, args, None, e)
            raise
        self.after_call(cmd, args, data, None)
        return data

    def _call(self, cmd, timeout, args):
        if self.sock is None:
            raise ConnectionError("还没连上桥")
        self.seq += 1
        req = {"id": self.seq, "cmd": cmd, "args": args}
        self.sock.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        if timeout:
            self.sock.settimeout(timeout)
        try:
            while True:
                line = self._readline()
                resp = json.loads(line)
                if resp.get("id") != self.seq:
                    continue  # 丢弃迟到的旧回包
                if not resp.get("ok"):
                    raise BridgeError(resp.get("code"), resp.get("error") or resp.get("msg") or resp.get("message"))
                return resp.get("data")
        finally:
            if timeout:
                self.sock.settimeout(self.timeout)

    def _readline(self):
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("桥断开了连接（游戏退出或桥未启动）")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode("utf-8")

    # ---------- 便捷封装 ----------
    def state(self):
        return self.call("state")

    def wait_until(self, expr, timeout_s=30):
        return self.call("wait_until", timeout=timeout_s + 10, expr=expr, timeout_s=timeout_s)

    def gm(self, category, name, value=None):
        args = {"category": category, "name": name}
        if value is not None:
            args["value"] = value
        return self.call("gm", **args)

    def logs(self, since=0):
        return self.call("logs", since=since)

    def screenshot(self, name):
        return self.call("screenshot", name=name)

    def version(self):
        """桥版本号元组，如 (1, 4)。"""
        v = str(self.call("ping").get("bridge", "0"))
        return tuple(int(x) for x in v.split(".") if x.isdigit())

    # ---------- 1.4：存档 / 反射 / 稳定化 / 坐标 ----------
    def storage_names(self):
        return self.call("storage", op="names")

    def storage_dump(self, name=None, redact=True):
        args = {"op": "dump", "redact": redact}
        if name:
            args["name"] = name
        return self.call("storage", **args)["data"]

    def storage_get(self, path):
        """返回 (found, value)。路径：存档名/字段/…，不分大小写，数组用下标。"""
        d = self.call("storage", op="get", path=path)
        return d["found"], d["value"]

    def storage_keys(self, path=""):
        return self.call("storage", op="keys", path=path)["keys"]

    def storage_set(self, path, value, save=True):
        """只在测试账号上用：写完约 30 秒内会被 SDK 上传服务器。"""
        return self.call("storage", op="set", path=path, value=value, save=save)["note"]

    def storage_patch(self, patch, save=True):
        return self.call("storage", op="patch", patch=patch, save=save)["note"]

    def reflect(self, expr, depth=3, **kw):
        """档 1 万能命令。带 value= 时为赋值。返回 {type, value}。"""
        args = {"expr": expr, "depth": depth}
        if "value" in kw:
            args["value"] = kw["value"]
        return self.call("reflect", **args)

    def freeze(self):
        return self.call("freeze")

    def unfreeze(self):
        return self.call("unfreeze")

    def hide(self, pattern, max_hits=20):
        return self.call("hide", pattern=pattern, max=max_hits)

    def show(self, pattern=""):
        return self.call("show", pattern=pattern)

    def world_point(self, path=None, world=None, camera=None):
        args = {}
        if path:
            args["path"] = path
        if world is not None:
            args["world"] = list(world)
        if camera:
            args["camera"] = camera
        return self.call("world_point", **args)


    # ---------- 1.5：探针 / UI 规则 / 时间 / BI / 事件总线 / 性能 / 档 2 ----------
    def probe(self, probes):
        """一帧内批量求值：{名字: {"storage": 路径} | {"reflect": 表达式, "depth": n}} → {values, errors, frame}。"""
        return self.call("probe", probes=probes)

    def ui(self, rules, op="popups", name=None):
        args = {"rules": rules, "op": op}
        if name:
            args["name"] = name
        return self.call("ui", **args)

    def time(self, config, op="status", seconds=None):
        args = {"config": config, "op": op}
        if seconds is not None:
            args["seconds"] = seconds
        return self.call("time", **args)

    def bi(self, op="since", config=None, since=0):
        args = {"op": op, "since": since}
        if config is not None:
            args["config"] = config
        return self.call("bi", **args)

    def bus(self, op="since", config=None, since=0):
        args = {"op": op, "since": since}
        if config is not None:
            args["config"] = config
        return self.call("bus", **args)

    def perf(self, op="sample"):
        return self.call("perf", op=op)

    def exec_dll(self, dll_bytes, entry="Snippet.Run", input=None, depth=3, timeout=60):
        import base64
        args = {"dll": base64.b64encode(dll_bytes).decode("ascii"), "entry": entry, "depth": depth}
        if input is not None:
            args["input"] = input
        return self.call("exec", timeout=timeout, **args)

    def features(self):
        return set(self.call("ping").get("features") or [])


def pull_shot(device, bridge_shot, out_dir, settle_s=0.5, timeout_s=8.0, local_name=None):
    """桥截图在帧末异步落盘（1.4 先写 .tmp 再改名，文件出现即完整）：轮询拉取直到成功或超时。"""
    time.sleep(settle_s)
    os.makedirs(out_dir, exist_ok=True)
    local = os.path.join(out_dir, local_name or os.path.basename(bridge_shot["path"]))
    deadline = time.time() + timeout_s
    while True:
        try:
            return device.pull(bridge_shot["path"], local)
        except (RuntimeError, BridgeError):
            if time.time() >= deadline:
                raise
            time.sleep(0.5)


def storage_diff(before, after, prefix=""):
    """两次 storage dump 的结构差分：返回 [(路径, 旧值, 新值)]；新增 / 删除的键用 None 表示缺失一侧。"""
    out = []
    if isinstance(before, dict) and isinstance(after, dict):
        for k in sorted(set(before) | set(after), key=str):
            p = f"{prefix}/{k}" if prefix else str(k)
            if k not in before:
                out.append((p, None, after[k]))
            elif k not in after:
                out.append((p, before[k], None))
            else:
                out.extend(storage_diff(before[k], after[k], p))
    elif isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for i, (a, b) in enumerate(zip(before, after)):
            out.extend(storage_diff(a, b, f"{prefix}/{i}"))
    elif before != after:
        out.append((prefix, before, after))
    return out


def numeric_deltas(diff):
    """从 storage_diff 里挑出数值变化：[(路径, 差值)]。"""
    r = []
    for p, a, b in diff:
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
            r.append((p, b - a))
    return r


def image_diff(a_path, b_path, ignore_top=0.0, diff_out=None, masks=()):
    """视觉回归的最小比对：返回差异像素占比（0~1）。ignore_top：忽略顶部比例（系统截图的状态栏时钟 / 电量）。
    masks：动态区域遮罩，[(x0, y0, x1, y1), ...] 归一化坐标（相对原图），两张图该区域都涂黑后再比。
    diff_out：写一张差异图（差异处标红），方便人工看。没装 Pillow 时退化为字节比较。"""
    try:
        from PIL import Image, ImageChops
    except ImportError:
        with open(a_path, "rb") as fa, open(b_path, "rb") as fb:
            return 0.0 if fa.read() == fb.read() else 1.0
    a = Image.open(a_path).convert("RGB")
    b = Image.open(b_path).convert("RGB")
    if a.size != b.size:
        return 1.0
    if masks:
        from PIL import ImageDraw
        w, h = a.size
        for img in (a, b):
            draw = ImageDraw.Draw(img)
            for x0, y0, x1, y1 in masks:
                draw.rectangle((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)), fill=(0, 0, 0))
    if ignore_top > 0:
        cut = int(a.size[1] * ignore_top)
        a = a.crop((0, cut, a.size[0], a.size[1]))
        b = b.crop((0, cut, b.size[0], b.size[1]))
    if diff_out:
        mask = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0)
        red = Image.new("RGB", b.size, (255, 0, 0))
        Image.composite(red, b, mask).save(diff_out)
    diff = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0)
    hist = diff.histogram()
    return hist[255] / float(a.size[0] * a.size[1])


def has_cmd(name):
    return shutil.which(name) is not None
