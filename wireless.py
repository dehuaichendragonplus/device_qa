#!/usr/bin/env python3
"""同一 WiFi 下的 Android 设备：adb 无线调试（配对 / 连接 / 发现 / USB 转无线 / 断线重连）。

连上之后无线设备就是 `adb devices` 里的一台普通设备（序列号是 `IP:端口` 或 `adb-<序列号>-xxxx._adb-tls-connect._tcp`），
会话层的租约、端口转发、桥连接全部照常工作；控制台、MCP、命令行看到的都是它。

两种方式：
  - Android 11+「无线调试」：手机 设置 → 开发者选项 → 无线调试 → 使用配对码配对设备，
    `pair(IP:配对端口, 6 位配对码)` 一次，之后 `connect(IP:连接端口)`（端口在「无线调试」页面上，也能被 discover() 发现）。
  - 任何版本：先用 USB 连一次，`enable_tcpip(序列号)` 把它切成 5555 端口的无线 adb 并自动连上，之后拔线即可（手机重启后要重新做）。

同一台手机同时插着 USB 又连着 WiFi 时，两个序列号对应同一台物理设备：device_key() 把它们归成同一个键，
会话层用这个键记租约，同一台手机不会被两个会话同时占用。

命令行：
    python3 wireless.py                       # 发现局域网里开了无线调试的设备 + 已记住的设备
    python3 wireless.py pair 192.168.1.23:41234 123456
    python3 wireless.py connect 192.168.1.23:37123
    python3 wireless.py tcpip <USB 序列号>
    python3 wireless.py disconnect 192.168.1.23:37123
    python3 wireless.py reconnect             # 重连所有记住的设备
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compat as C  # noqa: E402
import settings as SET  # noqa: E402

TLS_CONNECT = "_adb-tls-connect._tcp"
TLS_PAIRING = "_adb-tls-pairing._tcp"
DISCOVER_PORT = 27184
_IPV4 = r"(?:\d{1,3}\.){3}\d{1,3}"
_ADDR = re.compile(rf"^(?P<host>{_IPV4}|\[[0-9a-fA-F:.]+\]|[A-Za-z0-9][A-Za-z0-9.-]*)(?::(?P<port>\d{{1,5}}))?$")
_MDNS_SERIAL = re.compile(r"^adb-(?P<sn>.+)-[A-Za-z0-9]+\._adb-tls-connect\._tcp\.?$")
_lock = threading.Lock()
_keys = {}           # 进程内缓存：序列号 → 物理设备键
_reconnect = {"t": 0.0, "running": False}
_lan_cache = {"t": 0.0, "items": [], "by_serial": {}}


class WirelessError(Exception):
    pass


# ---------------------------------------------------------------- 基础
def _run(args, timeout=20):
    """跑 adb，返回 (退出码, stdout+stderr)。测试里会替换它。"""
    try:
        r = subprocess.run(["adb"] + list(args), capture_output=True, **C.TEXT, timeout=timeout)
    except FileNotFoundError:
        raise WirelessError("找不到 adb：请安装 Android platform-tools 并加进 PATH")
    except subprocess.TimeoutExpired:
        return 124, f"adb {' '.join(args)} 超时（{timeout} 秒）"
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def norm_addr(addr, default_port=None):
    """校验并规范 IP:端口。不合法抛 WirelessError（也挡住以 - 开头、会被 adb 当参数的输入）。"""
    a = str(addr or "").strip()
    m = _ADDR.match(a)
    if not m:
        raise WirelessError(f"地址不对：{addr!r}，应为 IP:端口，例如 192.168.1.23:37123")
    port = m.group("port") or (str(default_port) if default_port else None)
    if not port:
        raise WirelessError(f"缺端口：{addr!r}。无线调试的端口在手机「开发者选项 → 无线调试」页面上")
    if not 1 <= int(port) <= 65535:
        raise WirelessError(f"端口不对：{port}")
    return f"{m.group('host')}:{port}"


def is_wireless(serial):
    s = str(serial or "")
    return bool(re.match(rf"^({_IPV4}|\[[0-9a-fA-F:.]+\]):\d+$", s)) or "._adb-tls-connect._tcp" in s or "._adb._tcp" in s


def is_lan(serial):
    return str(serial or "").startswith("lan:")


def parse_lan(serial):
    """解析 lan:<host>:<port> → (host, port)。"""
    s = str(serial or "")
    if not s.startswith("lan:"):
        raise WirelessError(f"不是局域网直连序列号：{serial!r}")
    rest = s[4:]
    host, _, port_s = rest.rpartition(":")
    host = host.strip("[]")
    if not host or not port_s.isdigit():
        raise WirelessError(f"局域网直连地址不对：{serial!r}")
    return host, int(port_s)


def lan_info(serial):
    with _lock:
        return dict(_lan_cache["by_serial"].get(serial) or {})


def _lan_targets():
    targets = ["255.255.255.255", "127.0.0.1"]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        parts = ip.split(".")
        if len(parts) == 4 and not ip.startswith("127."):
            bcast = ".".join(parts[:3] + ["255"])
            if bcast not in targets:
                targets.insert(0, bcast)
    except OSError:
        pass
    return targets


def discover_lan(timeout=0.45, port=None, force=False):
    """同一 WiFi 下自动搜索运行中的 Unity AutoTestBridge（UDP 探测，免填 IP 和端口）。"""
    if port is None and not force and os.environ.get("DEVICE_QA_NO_LAN_DISCOVER") == "1":
        return []
    now = time.time()
    if port is None and not force:
        with _lock:
            if now - _lan_cache["t"] < 2.5:
                return [dict(x) for x in _lan_cache["items"]]
    dport = int(port or os.environ.get("DEVICE_QA_DISCOVER_PORT") or DISCOVER_PORT)
    targets = ["127.0.0.1"] if port is not None else _lan_targets()
    probe = b'{"type":"deviceqa_discover"}'
    found = {}
    by_id = {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", 0))
            for tgt in targets:
                try:
                    sock.sendto(probe, (tgt, dport))
                except OSError:
                    pass
            deadline = time.time() + max(0.1, float(timeout))
            sent2 = False
            while True:
                rem = deadline - time.time()
                if rem <= 0:
                    break
                if not sent2 and rem < float(timeout) * 0.6:
                    sent2 = True
                    for tgt in targets:
                        try:
                            sock.sendto(probe, (tgt, dport))
                        except OSError:
                            pass
                sock.settimeout(min(0.15, rem))
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    d = json.loads(data.decode("utf-8", errors="ignore"))
                except ValueError:
                    continue
                if not isinstance(d, dict) or d.get("type") != "deviceqa_bridge":
                    continue
                host = addr[0]
                bport = int(d.get("port") or 27183)
                serial = f"lan:{host}:{bport}"
                dev_id = str(d.get("device_id") or "")
                app_id = str(d.get("app_id") or "")
                dedup = (dev_id, app_id, bport) if dev_id else None
                item = {
                    "serial": serial,
                    "host": host,
                    "port": bport,
                    "device_id": dev_id,
                    "name": str(d.get("name") or ""),
                    "model": str(d.get("model") or d.get("name") or host),
                    "platform": str(d.get("os") or "android"),
                    "app_id": app_id,
                    "app_version": str(d.get("app_version") or ""),
                    "adapter": str(d.get("adapter") or ""),
                    "editor": bool(d.get("editor")),
                    "screen": str(d.get("screen") or ""),
                    "bridge": str(d.get("bridge") or ""),
                    "conn": "lan",
                }
                if dedup and dedup in by_id:
                    old_serial = by_id[dedup]
                    if old_serial.startswith("lan:127.0.0.1:") and host != "127.0.0.1":
                        found.pop(old_serial, None)
                    else:
                        continue
                if dedup:
                    by_id[dedup] = serial
                found[serial] = item
    except OSError:
        return []
    items = list(found.values())
    if port is None:
        with _lock:
            _lan_cache["t"] = time.time()
            _lan_cache["items"] = items
            _lan_cache["by_serial"] = {x["serial"]: x for x in items}
    return [dict(x) for x in items]


def _registry_path():
    return os.path.join(SET.home(), "wireless.json")


def saved():
    """记住的无线设备：{键: {addr, model, serial_no, last_connected, ...}}。"""
    try:
        with open(_registry_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_registry(d):
    os.makedirs(SET.home(), exist_ok=True)
    p = _registry_path()
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _getprop(serial, *props):
    for prop in props:
        code, out = _run(["-s", serial, "shell", "getprop", prop], timeout=8)
        out = out.strip()
        if code == 0 and out and "error" not in out.lower() and "not found" not in out.lower():
            return out
    return ""


def device_key(serial):
    """物理设备键：USB 序列号原样；无线序列号换成手机的硬件序列号（同一台手机 USB + WiFi 归为同一个键）；局域网直连按 device_id 记。"""
    if is_lan(serial):
        did = lan_info(serial).get("device_id")
        return f"lan:{did}" if did else serial
    if not is_wireless(serial):
        return serial
    m = _MDNS_SERIAL.match(serial)
    if m:
        return m.group("sn")
    with _lock:
        if serial in _keys:
            return _keys[serial]
    sn = ""
    try:
        sn = _getprop(serial, "ro.serialno", "ro.boot.serialno")
    except WirelessError:
        pass
    if not sn:   # 设备暂时不在线：用记录里的
        for k, v in saved().items():
            if v.get("addr") == serial:
                sn = k
                break
    if sn:
        with _lock:
            _keys[serial] = sn
    return sn or serial


def _remember(addr, serial_no="", model=""):
    reg = saved()
    key = serial_no or addr
    for k in [k for k, v in reg.items() if v.get("addr") == addr and k != key]:
        reg.pop(k)    # 同一地址换了手机（DHCP 重新分配）：旧记录作废
    cur = reg.get(key, {})
    cur.update(addr=addr, serial_no=serial_no or cur.get("serial_no", ""), model=model or cur.get("model", ""),
               last_connected=time.strftime("%Y-%m-%d %H:%M:%S"), auto=cur.get("auto", True))
    reg[key] = cur
    _save_registry(reg)
    with _lock:
        _keys[addr] = key


# ---------------------------------------------------------------- 操作
def mdns_available():
    code, out = _run(["mdns", "check"], timeout=8)
    return code == 0 and "unavailable" not in out.lower() and "error" not in out.lower()


def discover():
    """局域网里开了「无线调试」的设备（adb 自带的 mDNS 发现）。[{name, kind: connect|pairing, addr, serial_no}]"""
    code, out = _run(["mdns", "services"], timeout=10)
    if code != 0:
        return []
    res = []
    for line in out.splitlines():
        cols = line.split()
        if len(cols) < 3 or not cols[1].startswith("_adb"):
            continue
        name, typ, addr = cols[0], cols[1].rstrip("."), cols[-1]
        kind = "pairing" if typ == TLS_PAIRING else "connect" if typ in (TLS_CONNECT, "_adb._tcp") else None
        if not kind:
            continue
        m = re.match(r"^adb-(.+)-[A-Za-z0-9]+$", name)
        res.append({"name": name, "kind": kind, "addr": addr, "serial_no": m.group(1) if m else ""})
    return res


def pair(addr, code):
    """Android 11+ 无线调试配对。addr 是「使用配对码配对设备」弹窗里的 IP:端口（不是连接端口），code 是 6 位配对码。"""
    addr = norm_addr(addr)
    code = str(code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        raise WirelessError("配对码是手机上显示的 6 位数字")
    rc, out = _run(["pair", addr, code], timeout=30)
    if rc != 0 or "success" not in out.lower():
        raise WirelessError(f"配对失败：{out or rc}。确认手机和电脑在同一 WiFi、配对弹窗还开着、配对码没过期")
    m = re.search(r"guid=adb-(.+?)-[A-Za-z0-9]+\]", out)
    return {"paired": True, "addr": addr, "serial_no": m.group(1) if m else "", "output": out}


def _connected_serials():
    rc, out = _run(["devices"], timeout=10)
    return {cols[0]: cols[1] for cols in (l.split() for l in out.splitlines()[1:]) if len(cols) >= 2}


def connect(addr, remember=True):
    """adb connect IP:端口；成功后记住这台设备（下次可一键重连 / 自动重连）。"""
    addr = norm_addr(addr, default_port=5555)
    rc, out = _run(["connect", addr], timeout=15)
    low = out.lower()
    if rc != 0 or not ("connected to" in low) or "failed" in low or "unable" in low:
        raise WirelessError(f"连接失败：{out or rc}。确认手机和电脑在同一 WiFi、手机上无线调试开着、端口是「无线调试」页面上的 IP 地址和端口")
    state = _connected_serials().get(addr, "")
    info = {"connected": True, "serial": addr, "state": state, "output": out}
    if state == "unauthorized":
        info["hint"] = "手机上弹出了「允许调试吗」，请点允许"
    elif state == "device":
        sn = _getprop(addr, "ro.serialno", "ro.boot.serialno")
        model = _getprop(addr, "ro.product.model")
        info.update(serial_no=sn, model=model)
        if remember:
            _remember(addr, sn, model)
    return info


def disconnect(addr):
    addr = norm_addr(addr)
    rc, out = _run(["disconnect", addr], timeout=10)
    return {"disconnected": rc == 0, "output": out}


def wlan_ip(serial):
    """USB 连着的手机在 WiFi 上的 IP。"""
    for args in (["shell", "ip", "-f", "inet", "addr", "show", "wlan0"], ["shell", "ip", "route"], ["shell", "ifconfig", "wlan0"]):
        rc, out = _run(["-s", serial] + args, timeout=10)
        for m in re.finditer(rf"(?:inet (?:addr:)?|src )({_IPV4})", out):
            if not m.group(1).startswith("127."):
                return m.group(1)
    return ""


def enable_tcpip(serial, port=5555):
    """USB 转无线：adb tcpip 端口 → 连 IP:端口。之后可以拔掉 USB；手机重启后要用 USB 再做一次。"""
    if is_wireless(serial):
        raise WirelessError("这台已经是无线连接了")
    port = int(port)
    if not 1024 <= port <= 65535:
        raise WirelessError("端口要在 1024–65535 之间")
    ip = wlan_ip(serial)
    if not ip:
        raise WirelessError("没取到手机的 WiFi IP：确认手机连着 WiFi（和电脑同一个网络）")
    rc, out = _run(["-s", serial, "tcpip", str(port)], timeout=20)
    if rc != 0:
        raise WirelessError(f"adb tcpip 失败：{out}")
    last = None
    for _ in range(5):
        time.sleep(1.5)
        try:
            return dict(connect(f"{ip}:{port}"), ip=ip, usb_serial=serial)
        except WirelessError as e:
            last = e
    raise WirelessError(f"已切到无线模式，但连接 {ip}:{port} 失败：{last}")


def forget(key):
    reg = saved()
    if key not in reg:
        return {"forgotten": False}
    reg.pop(key)
    _save_registry(reg)
    return {"forgotten": True}


def reconnect_saved(only_auto=False):
    """重连记住的设备里当前不在 adb 列表的：先按 mDNS 找新端口（无线调试每次开关端口会变），找不到再连上次的地址。"""
    reg = saved()
    if not reg:
        return []
    online = _connected_serials()
    online_keys = {device_key(s) for s, st in online.items() if st == "device"}
    services = {}
    for s in discover():
        if s["kind"] == "connect" and s["serial_no"]:
            services[s["serial_no"]] = s["addr"]
    out, threads = [], []

    def one(key, v):
        addrs = [a for a in (services.get(v.get("serial_no") or key), v.get("addr")) if a]
        r = {"key": key, "model": v.get("model"), "ok": False}
        for a in dict.fromkeys(addrs):
            try:
                r.update(connect(a), ok=True)
                break
            except WirelessError as e:
                r["error"] = str(e)
        out.append(r)

    for key, v in reg.items():
        if only_auto and not v.get("auto", True):
            continue
        if key in online_keys or online.get(v.get("addr")) == "device":
            continue
        t = threading.Thread(target=one, args=(key, v), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(25)
    return out


def reconnect_in_background(min_interval=60):
    """给设备列表用：最多每分钟在后台重连一次记住的设备，不阻塞调用方。设置 wifi_reconnect 关掉则不做。"""
    if not SET.get("wifi_reconnect") or not saved():
        return
    with _lock:
        if _reconnect["running"] or time.time() - _reconnect["t"] < min_interval:
            return
        _reconnect.update(running=True, t=time.time())

    def run():
        try:
            reconnect_saved(only_auto=True)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _reconnect["running"] = False
    threading.Thread(target=run, daemon=True).start()


def overview():
    """控制台用：mDNS 是否可用、发现的设备、记住的设备（带是否在线）。"""
    online = _connected_serials()
    reg = saved()
    found = discover()
    for k, v in reg.items():
        v["key"] = k
        v["online"] = online.get(v.get("addr")) == "device" or any(device_key(s) == k for s, st in online.items() if st == "device" and is_wireless(s))
    known = {v.get("serial_no") for v in reg.values()}
    for s in found:
        s["known"] = bool(s["serial_no"]) and s["serial_no"] in known
        s["online"] = online.get(s["addr"]) == "device" or any(st == "device" and s["serial_no"] and s["serial_no"] in x for x, st in online.items())
    return {"mdns": mdns_available(), "services": found, "saved": list(reg.values()),
            "wireless_online": [{"serial": s, "state": st} for s, st in online.items() if is_wireless(s)]}


def main(argv):
    try:
        if not argv:
            print(json.dumps(overview(), ensure_ascii=False, indent=2))
        elif argv[0] == "pair" and len(argv) == 3:
            print(json.dumps(pair(argv[1], argv[2]), ensure_ascii=False, indent=2))
        elif argv[0] == "connect" and len(argv) == 2:
            print(json.dumps(connect(argv[1]), ensure_ascii=False, indent=2))
        elif argv[0] == "disconnect" and len(argv) == 2:
            print(json.dumps(disconnect(argv[1]), ensure_ascii=False, indent=2))
        elif argv[0] == "tcpip" and len(argv) in (2, 3):
            print(json.dumps(enable_tcpip(argv[1], *(argv[2:] or [5555])), ensure_ascii=False, indent=2))
        elif argv[0] == "reconnect":
            print(json.dumps(reconnect_saved(), ensure_ascii=False, indent=2))
        elif argv[0] == "forget" and len(argv) == 2:
            print(json.dumps(forget(argv[1]), ensure_ascii=False, indent=2))
        else:
            print(__doc__)
            return 2
    except WirelessError as e:
        print(f"失败：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
