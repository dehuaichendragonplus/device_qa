#!/usr/bin/env python3
"""会话层：多项目 / 多设备 / 多个 AI 会话并发测试时的设备占用、端口分配、身份校验、写操作门禁与还原栈。
设计见 docs/09-MCP服务与多项目并发设计.md §4–§7。

    from session import Session
    s = Session("<项目>", serial="abc123", test_account=True).open()   # 占设备 → 分端口 → 转发 → 拉起 → 连桥 → 校验
    s.br.state(); s.qa.settle()
    s.close()                                                              # 逆序还原 → 删转发 → 释放设备

进程间协调全靠 ~/.device-qa/（DEVICE_QA_HOME 可改）下的文件，不需要常驻守护进程：
  leases/<序列号>.json   谁占着这台设备（会话 id、pid、主机、项目、到期时间）
  ports.json             序列号 → 本地端口（27200 起，DEVICE_QA_PORT_BASE 可改），同一设备永远复用同一个端口
  *.lock                 读改写上面两个文件时的 flock 互斥（只锁几毫秒）
租约有效 = 占用进程还活着 且 没过期（默认 4 小时，每次调用自动续）。进程崩了或租约过期，别的会话就能接管。
"""
import atexit
import collections
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge as B  # noqa: E402
import profile as P  # noqa: E402
import settings as SET  # noqa: E402
import record as R  # noqa: E402
import compat as C  # noqa: E402
import wireless as W  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.abspath(os.path.expanduser(os.environ.get("DEVICE_QA_HOME") or "~/.device-qa"))
PORT_BASE = SET.get("port_base")
PORT_MAX = PORT_BASE + 200
LEASE_HOURS = SET.get("lease_hours")
OUT_ROOT = R.out_root()   # 会话产物（截图、flow.jsonl）
RENEW_MARGIN_S = 300          # 剩余时间少于"租期 - 5 分钟"才写文件续租，免得每条命令都写盘
HOST = socket.gethostname()


class QAError(Exception):
    """服务层错误：code 沿用桥错误码，另加 device_busy / wrong_target / no_session / no_device / lease_lost /
    write_denied / bridge_too_old / no_bridge / env_error（docs 09 §6）。"""

    def __init__(self, code, msg, **data):
        super().__init__(f"{code}: {msg}")
        self.code = code
        self.msg = msg
        self.data = data


# ---------------------------------------------------------------- 文件状态
def _ensure_dirs():
    os.makedirs(os.path.join(STATE_DIR, "leases"), exist_ok=True)


@contextlib.contextmanager
def _flock(name):
    _ensure_dirs()
    with open(os.path.join(STATE_DIR, name + ".lock"), "a+") as f:
        C.lock_file(f)
        try:
            yield
        finally:
            C.unlock_file(f)


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def _write_json(path, obj):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _pid_alive(pid):
    return C.pid_alive(pid)


def _safe(serial):
    return re.sub(r"[^A-Za-z0-9._-]", "_", serial)


# ---------------------------------------------------------------- 断网记账（qa_network）：进程崩了也能在下次开会话时把网恢复
def _net_file(serial):
    return os.path.join(STATE_DIR, "leases", _safe(W.device_key(serial)) + ".net.json")


def net_pending(serial):
    """这台设备上次被本工具断了网还没恢复时，返回断网前的状态 {wifi, data}；否则 None。"""
    return _read_json(_net_file(serial), None) if serial else None


def net_offline(dev, serial):
    """断网：记下断网前的状态（已经记过就不覆盖），关 WiFi 和移动数据。返回 {before, now}。"""
    before = net_pending(serial)
    if before is None:
        before = dev.net_state()
        _ensure_dirs()
        _write_json(_net_file(serial), before)
    return {"before": before, "now": dev.net_set(wifi=False, data=False)}


def net_restore(dev, serial):
    """恢复到断网前的状态。没断过返回 None。"""
    before = net_pending(serial)
    if before is None:
        return None
    now = dev.net_set(wifi=True if before.get("wifi") else None, data=True if before.get("data") else None)
    try:
        os.remove(_net_file(serial))
    except OSError:
        pass
    return {"before": before, "now": now}


# ---------------------------------------------------------------- 租约（设备占用）
def _lease_file(serial):
    """按物理设备记租约：同一台手机 USB 和 WiFi 两个序列号共用一份（见 wireless.device_key）。"""
    return os.path.join(STATE_DIR, "leases", _safe(W.device_key(serial)) + ".json")


def lease_info(serial):
    """返回租约字典（加 active / why_inactive），没有租约返回 None。"""
    d = _read_json(_lease_file(serial), None)
    if not d:
        return None
    now = time.time()
    if d.get("host") != HOST:
        d["active"], d["why_inactive"] = True, None   # 别的主机写的（共享目录），无法判断进程，按有效处理
    elif not _pid_alive(d.get("pid")):
        d["active"], d["why_inactive"] = False, "占用进程已退出"
    elif d.get("expires", 0) < now:
        d["active"], d["why_inactive"] = False, "租约已过期"
    else:
        d["active"], d["why_inactive"] = True, None
    return d


def acquire_lease(serial, token, project, hours=LEASE_HOURS, note=""):
    with _flock("leases"):
        cur = lease_info(serial)
        if cur and cur["active"] and cur.get("token") != token:
            raise QAError("device_busy", f"设备 {serial} 正被会话 {cur.get('token')}（项目 {cur.get('project')}，pid {cur.get('pid')}）占用，"
                                         f"到期 {time.strftime('%H:%M:%S', time.localtime(cur.get('expires', 0)))}",
                          holder={k: cur.get(k) for k in ("token", "project", "pid", "host", "since", "expires", "note")})
        now = time.time()
        d = {"serial": serial, "token": token, "project": project, "pid": os.getpid(), "host": HOST,
             "since": now, "expires": now + hours * 3600, "hours": hours, "note": note}
        if cur and not cur["active"]:
            d["took_over"] = {"token": cur.get("token"), "why": cur.get("why_inactive")}
        _write_json(_lease_file(serial), d)
        return d


def renew_lease(serial, token, hours=None, force=False):
    with _flock("leases"):
        cur = _read_json(_lease_file(serial), None)
        if not cur or cur.get("token") != token:
            raise QAError("lease_lost", f"设备 {serial} 的占用已不属于本会话（租约过期后被 {cur and cur.get('token')} 接管）。"
                                        "请重新 session_open，并核对设备状态是否被别人改过")
        hours = hours or cur.get("hours") or LEASE_HOURS
        now = time.time()
        if force or cur["expires"] - now < hours * 3600 - RENEW_MARGIN_S:
            cur["expires"] = now + hours * 3600
            cur["hours"] = hours
            _write_json(_lease_file(serial), cur)
        return cur


def release_lease(serial, token):
    with _flock("leases"):
        cur = _read_json(_lease_file(serial), None)
        if cur and cur.get("token") == token:
            os.remove(_lease_file(serial))


# ---------------------------------------------------------------- 端口
def _bindable(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def adb_forwards():
    """[(serial, 'tcp:本地', 'tcp:远端')]。没有 adb 返回空。"""
    try:
        r = subprocess.run(["adb", "forward", "--list"], capture_output=True, **C.TEXT, timeout=20)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in r.stdout.splitlines():
        cols = line.split()
        if len(cols) == 3:
            out.append(tuple(cols))
    return out


def allocate_port(serial):
    """同一台设备永远同一端口；新设备从 PORT_BASE 起找一个没登记、没被别的程序占用的端口。
    按物理设备记（wireless.device_key）：无线调试每次开关端口会变、序列号跟着变，按序列号记会越占越多。"""
    serial = W.device_key(serial)
    with _flock("ports"):
        path = os.path.join(STATE_DIR, "ports.json")
        table = _read_json(path, {})
        if serial in table:
            return table[serial]
        used = set(table.values())
        for _, local, _ in adb_forwards():
            if local.startswith("tcp:"):
                used.add(int(local[4:]))
        for p in range(PORT_BASE, PORT_MAX):
            if p not in used and _bindable(p):
                table[serial] = p
                _write_json(path, table)
                return p
    raise QAError("env_error", f"{PORT_BASE}–{PORT_MAX} 之间没有空闲端口")


def setup_forward(dev, port, device_port=B.PORT):
    """转发前清掉会串线的旧转发：本设备上指向桥端口、但本地端口不是分配值的（例如手工跑过 adb forward tcp:27183 tcp:27183）；
    以及别的设备占着本端口的（端口表之外的残留）。"""
    if hasattr(dev, "adb"):
        for s, local, remote in adb_forwards():
            mine = local == f"tcp:{port}"
            if s == dev.serial and remote == f"tcp:{device_port}" and not mine:
                subprocess.run(["adb", "-s", s, "forward", "--remove", local], capture_output=True, timeout=20)
            elif mine and s != dev.serial:
                subprocess.run(["adb", "-s", s, "forward", "--remove", local], capture_output=True, timeout=20)
    dev.forward(port, device_port)


# ---------------------------------------------------------------- 设备发现
def adb_devices():
    """[{serial, state, model, product, transport}]。"""
    try:
        r = subprocess.run(["adb", "devices", "-l"], capture_output=True, **C.TEXT, timeout=20)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in r.stdout.splitlines()[1:]:
        cols = line.split()
        if len(cols) < 2:
            continue
        d = {"serial": cols[0], "state": cols[1], "platform": "android"}
        for c in cols[2:]:
            if ":" in c:
                k, v = c.split(":", 1)
                d[k] = v
        out.append(d)
    return out


def ios_devices():
    """【未实测】xcrun devicectl 列出的已配对 iPhone。拿不到返回空。"""
    import shutil
    import tempfile
    if not shutil.which("xcrun"):
        return []
    with tempfile.NamedTemporaryFile(suffix=".json") as tf:
        try:
            subprocess.run(["xcrun", "devicectl", "list", "devices", "--json-output", tf.name],
                           capture_output=True, **C.TEXT, timeout=30)
            data = json.load(open(tf.name, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return []
    out = []
    for d in (data.get("result") or {}).get("devices") or []:
        hw = d.get("hardwareProperties") or {}
        if hw.get("platform") != "iOS" or not hw.get("udid"):
            continue
        out.append({"serial": hw["udid"], "platform": "ios", "model": (d.get("deviceProperties") or {}).get("name"),
                    "state": (d.get("connectionProperties") or {}).get("tunnelState") or "unknown"})
    return out


def list_devices(check_lock=True, projects=None):
    """所有设备 + 占用情况 + 装了哪些已知项目的包。状态：free / leased / offline / unauthorized / locked。"""
    projects = projects if projects is not None else [p for p in P.list_projects() if p.get("package")]
    W.reconnect_in_background()
    out = []
    for d in adb_devices() + ios_devices():
        lease = lease_info(d["serial"])
        st = d["state"]
        if d["platform"] == "android":
            d["conn"] = "wifi" if W.is_wireless(d["serial"]) else "usb"
        if d["platform"] == "android" and st == "device":
            dev = B.Device(d["serial"])
            if check_lock and dev.keyguard_showing():
                st = "locked"
            else:
                st = "free"
            pk = dev.adb("shell", "pm", "list", "packages", check=False)
            d["installed"] = [p["name"] for p in projects if f"package:{p['package']}" in pk.split()]
            try:
                d["size"] = "x".join(map(str, dev.screen_size()))
            except Exception:  # noqa: BLE001
                pass
        if lease and lease["active"]:
            st = "leased"
            d["owner"] = {k: lease.get(k) for k in ("token", "project", "pid", "host", "since", "expires")}
        d["status"] = st
        out.append(d)
    for ld in W.discover_lan():
        lease = lease_info(ld["serial"])
        st = "free"
        owner = None
        if lease and lease["active"]:
            st = "leased"
            owner = {k: lease.get(k) for k in ("token", "project", "pid", "host", "since", "expires")}
        out.append({
            "serial": ld["serial"],
            "platform": ld["platform"],
            "model": ld["model"],
            "name": ld["name"],
            "conn": "lan",
            "state": "device",
            "status": st,
            "size": ld["screen"],
            "app_id": ld["app_id"],
            "app_version": ld["app_version"],
            "editor": ld["editor"],
            "host": ld["host"],
            "port": ld["port"],
            "installed": [p["name"] for p in projects if ld.get("app_id") and p.get("package") == ld["app_id"]],
            **({"owner": owner} if owner else {}),
        })
    _mark_same_phone(out)
    return out


def _mark_same_phone(devs):
    """同一台手机同时有 USB 和 WiFi 两个连接时互相标注（d["same_as"]），占用状态也同步（租约本来就是一份）。"""
    by_key = {}
    for d in devs:
        if d.get("platform") == "android" and d.get("state") == "device":
            by_key.setdefault(W.device_key(d["serial"]), []).append(d)
    for group in by_key.values():
        if len(group) > 1:
            for d in group:
                d["same_as"] = [x["serial"] for x in group if x is not d]


def resolve_serial(serial=None, project=None):
    """没给序列号时自动挑：状态 free 的设备里，装了该项目包的优先。没有可用设备抛 no_device。"""
    if serial:
        return serial
    devs = list_devices()
    free = [d for d in devs if d["status"] == "free"]
    if not free:
        raise QAError("no_device", "没有空闲设备", devices=[{k: d.get(k) for k in ("serial", "status", "owner", "model")} for d in devs])
    if project:
        with_pkg = [d for d in free if project in (d.get("installed") or [])]
        if with_pkg:
            return with_pkg[0]["serial"]
    return free[0]["serial"]


# ---------------------------------------------------------------- 写操作门禁 / 还原栈
def is_write(cmd, args):
    if cmd == "storage" and args.get("op") in ("set", "patch"):
        return True
    if cmd == "reflect" and "value" in args:
        return True
    if cmd == "exec":
        return True
    if cmd == "time" and args.get("op") == "shift":
        return True
    return False


# cmd → (还原键, 还原命令, 参数生成, 说明)；撤销命令本身会把对应键从栈里拿掉
_UNDO = {
    ("freeze", None): ("freeze", "unfreeze", lambda a: {}, "冻结画面"),
    ("hide", None): ("hide", "show", lambda a: {"pattern": ""}, "隐藏节点"),
    ("time", "shift"): ("time", "time", lambda a: {"config": a.get("config"), "op": "reset"}, "服务器时间偏移"),
    ("bi", "start"): ("bi", "bi", lambda a: {"op": "stop"}, "BI 旁路"),
    ("bus", "start"): ("bus", "bus", lambda a: {"op": "stop"}, "事件总线旁听"),
}
_CLEARS = {("unfreeze", None): "freeze", ("show", None): "hide", ("time", "reset"): "time", ("bi", "stop"): "bi", ("bus", "stop"): "bus"}


def _brief(v, n=300):
    try:
        s = json.dumps(v, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        s = str(v)
    return s if len(s) <= n else s[:n] + f"…（共 {len(s)} 字符）"


# ---------------------------------------------------------------- 会话
class Session:
    def __init__(self, project, serial=None, device=None, test_account=False, lease_hours=LEASE_HOURS, note="", out_root=None):
        self.id = "s-" + uuid.uuid4().hex[:8]
        self.project = project
        self.prof = P.load(project)
        if not self.prof.get("package"):
            raise QAError("bad_args", f"配置 {project} 没有 package，不是项目配置（第 2 层框架配置不能直接开会话）")
        self.serial = serial or (device.serial if device is not None else None)
        self.device = device
        self.test_account = bool(test_account)
        self.lease_hours = lease_hours
        self.note = note
        self.port = None
        self.br = None
        self.qa = None
        self.ping = None
        self.features = set()
        self.lock = threading.RLock()
        self.undo = collections.OrderedDict()
        self.irreversible = []
        self.flow = []
        self.opened = None
        self.log_next = 0
        self.closed = False
        self.app_version = {}
        self.device_model = ""
        self.out_dir = os.path.join(out_root or OUT_ROOT, self.project, time.strftime("%Y%m%d_%H%M%S") + "_" + self.id)

    # ---- 属性
    @property
    def bridge_cfg(self):
        return self.prof.get("bridge") or {}

    @property
    def device_port(self):
        return int(self.bridge_cfg.get("device_port") or B.PORT)

    @property
    def platform(self):
        if isinstance(self.device, B.LanDevice):
            return self.device.platform
        return "ios" if isinstance(self.device, B.IOSDevice) else "android"

    def _make_device(self):
        if self.device is not None:
            return self.device
        if W.is_lan(self.serial):
            return B.LanDevice(self.serial, package=self.prof["package"], info=W.lan_info(self.serial))
        ios = {d["serial"] for d in ios_devices()} if not any(d["serial"] == self.serial for d in adb_devices()) else set()
        if self.serial in ios:
            ic = self.prof.get("ios") or {}
            return B.IOSDevice(udid=self.serial, bundle_id=ic.get("bundle_id") or self.prof["package"])
        ac = self.prof.get("android") or {}
        return B.Device(self.serial, package=self.prof["package"], activity=ac.get("activity"))

    # ---- 打开 / 关闭
    def open(self, launch=True, relaunch=False, wait_ready=True, ready_timeout=240):
        self.serial = resolve_serial(self.serial, self.project)
        acquire_lease(self.serial, self.id, self.project, self.lease_hours, self.note)
        try:
            self.device = self._make_device()
            if getattr(self.device, "serial", None) is None:
                self.device.serial = self.serial
            if self.device.keyguard_showing():
                raise QAError("env_error", f"设备 {self.serial} 锁屏中，请人解锁（AI 不代输 PIN）")
            if isinstance(self.device, B.LanDevice):
                self.port = self.device.port
                host = self.device.host
            else:
                self.port = allocate_port(self.serial)
                setup_forward(self.device, self.port, self.device_port)
                host = "127.0.0.1"
            if relaunch:
                self.device.force_stop()
                time.sleep(3)
            if launch and (relaunch or not self.device.is_foreground()):
                self.device.launch()
                if relaunch:
                    time.sleep(5)   # 等旧进程退干净，免得连到正在退出的桥
            self.br = B.Bridge(host=host, port=self.port)
            if isinstance(self.device, B.LanDevice):
                self.device.br = self.br
            self.br.storage_config = self.prof.get("storage") if isinstance(self.prof.get("storage"), dict) else None
            self.br.before_call = self._before_call
            self.br.after_call = self._after_call
            try:
                if wait_ready:
                    self.br.wait_ready(timeout_s=ready_timeout)
                else:
                    self.br.connect(wait_s=min(ready_timeout, 120))
            except TimeoutError as e:
                raise QAError("no_bridge", f"{e}。排查：包里有没有桥（logcat 搜 AutoTestBridge）、游戏是否在前台、是否卡在登录/隐私弹窗（07 Q1/Q11）")
            self.ping = self.br.call("ping")
            self._verify_identity()
            self.features = set(self.ping.get("features") or [])
            missing = set(self.bridge_cfg.get("min_features") or []) - self.features
            if missing:
                raise QAError("bridge_too_old", f"桥 {self.ping.get('bridge')} 缺能力 {sorted(missing)}；装的可能是别的分支的包（07 Q17）",
                              ping=self.ping)
            import qa as Q
            self.qa = Q.QA(self.br, self.prof, self.device)
            self.qa.session = self
            self.opened = time.time()
            try:   # 包版本记进会话信息，测试台账按版本查问题
                self.app_version = self.device.app_version() if hasattr(self.device, "app_version") else {}
            except Exception:  # noqa: BLE001
                self.app_version = {}
            try:
                self.device_model = self.device.model() if hasattr(self.device, "model") else ""
            except Exception:  # noqa: BLE001
                self.device_model = ""
            os.makedirs(self.out_dir, exist_ok=True)
            R.session_started(self)
            return self
        except BaseException:
            self._teardown()
            raise

    def _verify_identity(self):
        want = self.bridge_cfg.get("adapter")
        got = (self.ping or {}).get("adapter")
        app_id = (self.ping or {}).get("app_id")
        if app_id and app_id != self.prof["package"]:
            raise QAError("wrong_target", f"桥报告的包名是 {app_id}，不是 {self.prof['package']}", ping=self.ping)
        if want and got != want:
            raise QAError("wrong_target", f"桥的适配器是 {got!r}，项目 {self.project} 要求 {want!r}：端口可能串到了别的设备或别的游戏", ping=self.ping)
        if self.platform == "android" and not self.device.is_foreground():
            raise QAError("wrong_target", f"前台不是 {self.prof['package']}：{self.device.foreground()}", ping=self.ping)

    def _teardown(self):
        if self.br:
            self.br.close()
        if self.device is not None and self.port:
            try:
                self.device.forward_remove(self.port)
            except Exception:  # noqa: BLE001
                pass
        if self.serial:
            release_lease(self.serial, self.id)

    def close(self, restore=True):
        """逆序撤销可还原改动 → 断开 → 删转发 → 释放设备。返回 {restored, failed, irreversible}。"""
        with self.lock:
            if self.closed:
                return {"restored": [], "failed": [], "irreversible": self.irreversible}
            restored, failed = [], []
            if restore and self.br and self.br.sock:
                for key, (cmd, args, desc) in reversed(list(self.undo.items())):
                    try:
                        self.br.call(cmd, **args)
                        restored.append(desc)
                    except Exception as e:  # noqa: BLE001
                        failed.append(f"{desc}：{e}")
            if self.serial and self.device is not None and net_pending(self.serial) is not None:   # 断过网：不管桥还在不在都恢复
                try:
                    net_restore(self.device, self.serial)
                    restored.append("恢复网络（WiFi / 移动数据）")
                except Exception as e:  # noqa: BLE001
                    failed.append(f"恢复网络：{e}（手动打开手机的 WiFi / 移动数据）")
            self._save_flow()
            self._teardown()
            self.closed = True
            res = {"restored": restored, "failed": failed, "irreversible": self.irreversible,
                   "pending_undo": [d for _, (_, _, d) in self.undo.items()] if not restore else []}
            if self.opened:
                R.session_closed(self, res)
            return res

    def reconnect(self, timeout_s=180, relaunch=False):
        """装包 / 拉起 / 杀进程之后重连桥并重新校验身份。冻结、隐藏、BI 旁路这些桥侧状态随进程重启已失效，还原栈里对应项一并清掉。"""
        with self.lock:
            if relaunch and isinstance(self.device, B.LanDevice) and "app_restart" in self.features:
                try:   # 局域网直连没有 adb：让桥自己重启进程（桥 1.11）
                    self.br.call("app", op="restart")
                except B.BridgeError:
                    raise
                except Exception:  # noqa: BLE001  进程已经在退出，连接断了也算发出去了
                    pass
                time.sleep(6)
                self.undo.clear()
            elif relaunch:
                self.device.force_stop()
                time.sleep(3)
                self.device.launch()
                time.sleep(5)
                self.undo.clear()
            self.br.close()
            if not isinstance(self.device, B.LanDevice):
                setup_forward(self.device, self.port, self.device_port)
            try:
                self.br.wait_ready(timeout_s=timeout_s)
            except TimeoutError as e:
                raise QAError("no_bridge", str(e))
            self.ping = self.br.call("ping")
            self._verify_identity()
            self.features = set(self.ping.get("features") or [])
            return self.ping

    def renew(self, hours=None):
        with self.lock:
            return renew_lease(self.serial, self.id, hours, force=True)

    # ---- 钩子
    def _before_call(self, cmd, args):
        if self.closed:
            raise QAError("no_session", f"会话 {self.id} 已关闭")
        renew_lease(self.serial, self.id, self.lease_hours)
        if is_write(cmd, args) and not (self.prof.get("allow_write") and self.test_account):
            why = "项目配置没有 allow_write" if not self.prof.get("allow_write") else "开会话时没有声明 test_account=true"
            raise QAError("write_denied", f"{cmd} {args.get('op') or ''} 是写操作，{why}。只在测试账号上做（08 §1）")

    def _after_call(self, cmd, args, data, err):
        rec = {"t": round(time.time(), 3), "cmd": cmd, "args": _brief({k: v for k, v in args.items() if k not in ("dll", "config", "rules")}, 1000),
               "ok": err is None}
        rec["result" if err is None else "error"] = _brief(data if err is None else str(err), 4000)  # 控制台桥命令流水要能看全结果
        self.add_flow(rec)
        if err is not None:
            return
        sub = args.get("op") if cmd in ("time", "bi", "bus") else None
        if (cmd, sub) in _UNDO:
            key, ucmd, mk, desc = _UNDO[(cmd, sub)]
            self.undo[key] = (ucmd, mk(args), desc)
        elif (cmd, sub) in _CLEARS:
            self.undo.pop(_CLEARS[(cmd, sub)], None)
        if is_write(cmd, args) and cmd != "time":
            self.irreversible.append(f"{cmd} {_brief({k: v for k, v in args.items() if k != 'dll'}, 160)}")

    def add_flow(self, rec):
        """桥命令级流水：内存里留一份，同时实时追加到 flow.jsonl（监控室能边测边看）。"""
        self.flow.append(rec)
        if self.opened:
            R.flow(self, rec)

    def _save_flow(self):
        if self.opened:
            return   # 开会话后已经边做边追加到 flow.jsonl
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            with open(os.path.join(self.out_dir, "flow.jsonl"), "w", encoding="utf-8") as f:
                for r in self.flow:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def summary(self):
        return {"session_id": self.id, "project": self.project, "serial": self.serial, "platform": self.platform,
                "local_port": self.port, "bridge": (self.ping or {}).get("bridge"), "adapter": (self.ping or {}).get("adapter"),
                "screen": (self.ping or {}).get("screen"), "features": sorted(self.features), "test_account": self.test_account,
                "allow_write": bool(self.prof.get("allow_write")), "out_dir": self.out_dir,
                "pending_undo": [d for _, (_, _, d) in self.undo.items()], "irreversible": self.irreversible}


def attach_legacy(dev, br, project, hours=LEASE_HOURS):
    """给旧脚本（smoke_*.py）用：只占设备 + 分端口 + 转发，把 br 指到分配的端口；进程退出时释放。不做门禁和还原栈。"""
    token = getattr(dev, "_lease_token", None)
    if token:   # 同一进程里重连（如 --persist-check 杀进程重启）复用原租约
        renew_lease(dev.serial, token, hours, force=True)
    else:
        serial = resolve_serial(dev.serial, project)
        dev.serial = serial
        token = "legacy-" + uuid.uuid4().hex[:8]
        acquire_lease(serial, token, project, hours, note=os.path.basename(sys.argv[0]))
        dev._lease_token = token
        atexit.register(release_lease, serial, token)
    prof = P.load(project)
    if isinstance(prof.get("storage"), dict):
        br.storage_config = prof["storage"]
    port = allocate_port(dev.serial)
    setup_forward(dev, port, B.PORT)
    br.addr = ("127.0.0.1", port)
    return port


if __name__ == "__main__":
    print(json.dumps(list_devices(), ensure_ascii=False, indent=2, default=str))
