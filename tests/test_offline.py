#!/usr/bin/env python3
"""离线测试（不需要真机）：假桥 + 假设备，验证会话层的租约 / 端口 / 身份校验 / 写操作门禁 / 还原栈，以及 MCP 协议面。

    python3 tests/test_offline.py -v
"""
import contextlib
import io
import json
import re
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TMP = tempfile.mkdtemp(prefix="device_qa_test_")
os.environ["DEVICE_QA_HOME"] = os.path.join(TMP, "home")
os.environ["DEVICE_QA_PORT_BASE"] = str(37200 + os.getpid() % 500)
FIXTURE_PROFILES = os.path.join(HERE, "fixtures", "profiles")
os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES   # 项目配置只用夹具 demo.json
os.environ["DEVICE_QA_NO_AUTODISCOVER"] = "1"        # 不去当前 git 仓库里找项目配置
os.environ["DEVICE_QA_NO_LAN_DISCOVER"] = "1"        # 离线单测不扫真实局域网（LAN 专项测试会显式开启）
os.environ.pop("DEVICE_QA_PROJECT", None)
os.environ.pop("DEVICE_QA_PROFILE_REPOS", None)
sys.path.insert(0, ROOT)

import bridge as B  # noqa: E402
import session as S  # noqa: E402

FEATURES = ["storage", "reflect", "freeze", "hide", "world_point", "probe", "ui", "time", "bi", "bus", "perf", "exec", "gm_list"]


class FakeBridge:
    """在 port 上监听，按协议 v1 回包；记录收到的命令。"""

    def __init__(self, port, adapter="Demo", features=FEATURES):
        self.port, self.adapter, self.features = port, adapter, features
        self.cmds = []
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen(8)
        self.alive = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.alive:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        buf = b""
        with c:
            while True:
                try:
                    d = c.recv(65536)
                except OSError:
                    return
                if not d:
                    return
                buf += d
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    req = json.loads(line)
                    self.cmds.append((req["cmd"], req.get("args") or {}))
                    c.sendall((json.dumps(self._reply(req), ensure_ascii=False) + "\n").encode())

    def _reply(self, req):
        cmd, a = req["cmd"], req.get("args") or {}
        data = {}
        if cmd == "ping":
            data = {"bridge": "1.7", "adapter": self.adapter, "app_id": "com.example.demo", "features": self.features, "screen": "1220x2712", "editor": getattr(self, "editor", False)}
        elif cmd == "gm_list":
            data = {"items": [{"category": "背包", "name": "ItemId", "member": "ItemId", "kind": "property", "type": "Int32", "value": 1},
                              {"category": "背包", "name": "AddItem", "member": "AddItem", "kind": "method", "type": None}], "count": 2}
        elif cmd == "gm":
            data = {"invoked": True, "result": a.get("value")}
        elif cmd == "state":
            data = {"ready": True, "stage": "HallStage", "coins": 100}
        elif cmd == "wait_until":
            data = {"ok": True}
        elif cmd == "storage" and a.get("op") == "dump":
            data = {"data": {"Inventory": {"coins": 100 + len(self.cmds)}}}
        elif cmd == "storage" and a.get("op") in ("set", "patch"):
            data = {"note": "已写入"}
        elif cmd == "bi" and a.get("op") == "start":
            data = {"next": 0}
        elif cmd == "bi" and a.get("op") == "since":
            data = {"events": [{"name": "ItemChange", "n": 1}], "next": 1}
        elif cmd == "logs":
            data = {"logs": [{"seq": 1, "msg": "hello" + "x" * 2000}, {"seq": 2, "msg": "[Segment] current=2013"}], "next": 3}
        elif cmd == "screenshot":
            data = {"path": "/tmp/AutoTestShots/" + a.get("name", "shot") + "_sc.png", "frame": 10, "screen": "1220x2712", "async": True}
        elif cmd == "file_b64":
            import base64
            data = {"path": a.get("path", ""), "size": 4, "b64": base64.b64encode(b"\x89PNG").decode("ascii")}
        elif cmd in ("click_xy", "drag"):
            data = {"clicked": True}
        return {"id": req["id"], "ok": True, "data": data}

    def stop(self):
        self.alive = False
        self.srv.close()


_BRIDGES = {}   # 本地端口 → 假桥；同端口再 forward 时复用（真 adb 是覆盖原转发）


class FakeDevice:
    """模拟 adb forward：forward(本地端口) 时在该端口起一个假桥。"""

    versions = {"devJob": "1.2.0", "devJob2": "1.2.0"}   # 设备上装的包版本：按 serial 指定（测试版本必须等于它才能开测）

    def __init__(self, serial, adapter="Demo", locked=False, foreground=True):
        self.serial, self.adapter, self.locked, self.fg = serial, adapter, locked, foreground
        self.package = "com.example.demo"
        self.fb = None
        self.taps = []

    def app_version(self, package=None):
        v = FakeDevice.versions.get(self.serial, FakeDevice.versions.get("*"))
        return {"name": v, "code": "7"} if v else {}

    def keyguard_showing(self):
        return self.locked

    def forward(self, port, device_port=27183):
        fb = _BRIDGES.get(port)
        if fb is None or fb.adapter != self.adapter:
            if fb:
                fb.stop()
            fb = _BRIDGES[port] = FakeBridge(port, self.adapter)
        self.fb = fb
        self.port = port

    def forward_remove(self, port=None):
        fb = _BRIDGES.pop(port if port is not None else getattr(self, "port", None), None)
        if fb:
            fb.stop()

    def launch(self, package=None):
        pass

    def force_stop(self, package=None):
        pass

    net = {}   # serial → {wifi, data}

    def net_state(self):
        return dict(FakeDevice.net.setdefault(self.serial, {"wifi": True, "data": False}))

    def net_set(self, wifi=None, data=None):
        st = FakeDevice.net.setdefault(self.serial, {"wifi": True, "data": False})
        if wifi is not None:
            st["wifi"] = wifi
        if data is not None:
            st["data"] = data
        return dict(st)

    def is_foreground(self, package=None):
        return self.fg

    def foreground(self):
        return "mCurrentFocus=Window{x u0 com.example.demo/...}" if self.fg else "mCurrentFocus=browser"

    def view_size(self):
        return 1220, 2712

    def tap(self, nx, ny):
        self.taps.append((nx, ny))
        return int(nx * 1220), int(ny * 2712)


def _open(serial, **kw):
    dev = kw.pop("device", None) or FakeDevice(serial)
    return S.Session("demo", serial=serial, device=dev, **kw).open(launch=False)


class TestJsonKeep(unittest.TestCase):
    """写回基础说明书时保留原文件格式：没变的部分原样照抄，git diff 只出改了的行。"""

    def test_only_changed_lines(self):
        import jsonkeep as JK
        src = ('{\n  "name": "x",\n  "tables": [\n    {"table": "a", "key": {"id": 1}},\n    {"table": "b"}\n  ],\n'
               '  "test_points": [\n    {\n      "id": "t1",\n      "title": "一"\n    },\n    {\n      "id": "t2",\n      "title": "二"\n    }\n  ]\n}\n')
        obj = json.loads(src)
        obj["test_points"][1]["deprecated"] = "1.0.4 删除"
        obj["test_points"].append({"id": "t3", "title": "三"})
        obj["tables"].append({"table": "c"})
        out = JK.dumps_like(src, obj)
        self.assertEqual(json.loads(out), obj)
        self.assertIn('    {"table": "a", "key": {"id": 1}},\n    {"table": "b"},\n    {"table": "c"}\n', out)   # 单行风格保留、新项跟随
        self.assertIn('      "title": "二",\n      "deprecated": "1.0.4 删除"\n    },', out)
        self.assertIn('    {\n      "id": "t3",\n      "title": "三"\n    }\n  ]', out)                       # 新用例跟随多行风格
        self.assertEqual(JK.dumps_like(src, json.loads(src)), src)                                                # 没改原样不动
        # 按 id 对位：中间替换一个用例，别的不动
        obj = json.loads(src)
        obj["test_points"][0] = {"id": "t9", "title": "九"}
        out = JK.dumps_like(src, obj)
        self.assertEqual(json.loads(out), obj)
        self.assertIn('    {\n      "id": "t2",\n      "title": "二"\n    }', out)


class TestSession(unittest.TestCase):
    def test_ports_distinct_and_stable(self):
        a, b = _open("devA"), _open("devB")
        try:
            self.assertNotEqual(a.port, b.port)
            self.assertEqual(a.br.state()["stage"], "HallStage")
            self.assertEqual(b.br.state()["stage"], "HallStage")
        finally:
            pa = a.port
            a.close(); b.close()
        a2 = _open("devA")
        try:
            self.assertEqual(a2.port, pa, "同一设备应复用同一本地端口")
        finally:
            a2.close()

    def test_device_busy_and_release(self):
        a = _open("devC")
        try:
            with self.assertRaises(S.QAError) as cm:
                _open("devC")
            self.assertEqual(cm.exception.code, "device_busy")
            self.assertEqual(cm.exception.data["holder"]["token"], a.id)
        finally:
            a.close()
        _open("devC").close()   # 释放后能再占

    def test_expired_lease_taken_over(self):
        a = _open("devD", lease_hours=1 / 3600.0 / 10)   # 0.1 秒
        time.sleep(0.3)
        b = _open("devD")
        try:
            with self.assertRaises(S.QAError) as cm:
                a.br.state()
            self.assertEqual(cm.exception.code, "lease_lost")
        finally:
            b.close()
            a.closed = True

    def test_wrong_adapter(self):
        with self.assertRaises(S.QAError) as cm:
            _open("devE", device=FakeDevice("devE", adapter="OtherGame"))
        self.assertEqual(cm.exception.code, "wrong_target")
        self.assertIsNone(S.lease_info("devE"), "失败时要释放租约")

    def test_locked_device(self):
        with self.assertRaises(S.QAError) as cm:
            _open("devF", device=FakeDevice("devF", locked=True))
        self.assertEqual(cm.exception.code, "env_error")

    def test_storage_config_injected(self):
        """桥 1.8：项目配置的 storage 段随 storage / probe 命令下发（config / storage_config）。"""
        s = _open("devSC")
        try:
            s.br.storage_names()
            s.br.call("probe", probes={"c": {"storage": "Inventory/coins"}})
            fake = _BRIDGES[s.port]
        finally:
            s.close()
        st = [a for c, a in fake.cmds if c == "storage"][-1]
        pr = [a for c, a in fake.cmds if c == "probe"][-1]
        self.assertEqual(st["config"]["registries"][0]["flavor"], "my-sdk")
        self.assertEqual(pr["storage_config"]["redact"], ["Account"])

    def test_write_gate(self):
        s = _open("devG")
        try:
            with self.assertRaises(S.QAError) as cm:
                s.br.storage_set("Inventory/coins", 5)
            self.assertEqual(cm.exception.code, "write_denied")
            with self.assertRaises(S.QAError):
                s.br.reflect("X.y", value=1)
            s.br.reflect("X.y")   # 只读放行
        finally:
            s.close()
        t = _open("devG", test_account=True)
        try:
            t.br.storage_set("Inventory/coins", 5)
            self.assertTrue(t.irreversible)
        finally:
            r = t.close()
        self.assertTrue(r["irreversible"])

    def test_restore_stack(self):
        s = _open("devH", test_account=True)
        fb = s.device.fb
        s.br.freeze(); s.br.hide("^DebugOverlay"); s.qa.time_shift(days=1); s.qa.bi_start()
        s.br.unfreeze()   # 手动撤销的不再重复撤销
        r = s.close()
        self.assertEqual(r["restored"], ["BI 旁路", "服务器时间偏移", "隐藏节点"])
        tail = [(c, a.get("op")) for c, a in fb.cmds[-3:]] if fb else []
        self.assertEqual(tail, [("bi", "stop"), ("time", "reset"), ("show", None)])

    def test_flow_saved(self):
        s = _open("devI")
        s.br.state()
        s.close()
        with open(os.path.join(s.out_dir, "flow.jsonl"), encoding="utf-8") as f:
            self.assertTrue(any(json.loads(l)["cmd"] == "state" for l in f))


class TestMultiProcess(unittest.TestCase):
    """两个进程抢同一台设备：第二个拿到 device_busy；第一个进程被杀后第二个能接管。"""

    CHILD = r'''
import os, sys, time, json
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, os.path.join(sys.argv[1], "tests"))
import session as S
from test_offline import FakeDevice
try:
    s = S.Session("demo", serial=sys.argv[2], device=FakeDevice(sys.argv[2])).open(launch=False)
    print(json.dumps({"ok": True, "port": s.port, "id": s.id}), flush=True)
    time.sleep(float(sys.argv[3]))
    s.close()
except S.QAError as e:
    print(json.dumps({"ok": False, "code": e.code}), flush=True)
'''

    def _spawn(self, serial, hold):
        return subprocess.Popen([sys.executable, "-c", self.CHILD, ROOT, serial, str(hold)], stdout=subprocess.PIPE, text=True, env=os.environ.copy())

    def test_cross_process(self):
        p1 = self._spawn("devX", 30)
        r1 = json.loads(p1.stdout.readline())
        self.assertTrue(r1["ok"])
        p2 = self._spawn("devX", 0)
        r2 = json.loads(p2.stdout.readline()); p2.wait()
        self.assertEqual(r2, {"ok": False, "code": "device_busy"})
        p3 = self._spawn("devY", 0)
        r3 = json.loads(p3.stdout.readline()); p3.wait()
        self.assertTrue(r3["ok"])
        self.assertNotEqual(r3["port"], r1["port"])
        p1.kill(); p1.wait()
        p4 = self._spawn("devX", 0)
        r4 = json.loads(p4.stdout.readline()); p4.wait()
        self.assertTrue(r4["ok"], "占用进程死后应能接管")
        self.assertEqual(r4["port"], r1["port"])


class TestMcp(unittest.TestCase):
    def setUp(self):
        import mcp_server as M
        M._JOB.clear()   # 别的用例在本进程领过任务没收尾：不让它约束这里开的会话

    def test_stdio_handshake(self):
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "mcp_server.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, env=os.environ.copy())
        def rpc(i, method, params=None):
            p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n"); p.stdin.flush()
            return json.loads(p.stdout.readline())
        init = rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "device-qa")
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"); p.stdin.flush()
        tools = {t["name"] for t in rpc(2, "tools/list")["result"]["tools"]}
        for need in ("guide", "device_list", "session_open", "session_close", "bridge_call", "shot_take", "sys_tap", "qa_events", "qa_doctor", "gm_list", "feature_brief"):
            self.assertIn(need, tools)
        r = rpc(3, "tools/call", {"name": "project_list", "arguments": {}})
        projs = json.loads(r["result"]["content"][0]["text"])["projects"]
        self.assertIn("demo", [x["name"] for x in projs])
        self.assertNotIn("demo-sdk", [x["name"] for x in projs])
        r = rpc(4, "tools/call", {"name": "ui_state", "arguments": {"session_id": "s-nope"}})
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(json.loads(r["result"]["content"][0]["text"])["code"], "no_session")
        p.stdin.close(); p.wait(timeout=10)

    def test_tools_in_process(self):
        import mcp_server as M
        orig = S.Session._make_device
        S.Session._make_device = lambda self: FakeDevice(self.serial)
        try:
            def call(name, **a):
                r = M.call_tool(name, a)
                body = json.loads(r["content"][0]["text"]) if r["content"][0]["type"] == "text" else r["content"]
                return r.get("isError", False), body
            err, o = call("session_open", project="demo", serial="devM", launch=False)
            self.assertFalse(err, o)
            sid = o["session_id"]
            self.assertIn("gm_list", o["commands"]); self.assertIn("storage", o["commands"])
            self.assertEqual(o["app_id"], "com.example.demo")
            self.assertIn("next_step", o)
            err, o2 = call("session_open", project="demo", serial="devM", launch=False)
            self.assertTrue(err); self.assertEqual(o2["code"], "device_busy")
            self.assertTrue(o2["hint"]); self.assertEqual(o2["next_tools"], ["device_list"])
            self.assertFalse(call("ui_state", session_id=sid)[0])
            err, o = call("bridge_call", session_id=sid, cmd="storage", args={"op": "set", "path": "a", "value": 1})
            self.assertTrue(err); self.assertEqual(o["code"], "write_denied"); self.assertIn("session_open", o["next_tools"])
            err, o = call("logs_read", session_id=sid, grep="Segment")
            self.assertEqual(o["count"], 1)
            self.assertEqual(call("logs_read", session_id=sid)[1]["next"], 3)
            err, o = call("qa_events", session_id=sid, kind="bi", op="watch", seconds=0.6, grep="ItemChange")
            self.assertFalse(err, o); self.assertGreaterEqual(o["count"], 1)
            err, o = call("qa_events", session_id=sid, kind="bi", op="start")
            err, o = call("qa_events", session_id=sid, kind="bi", op="since")
            self.assertFalse(err, o); self.assertEqual(o["count"], 1)
            err, o = call("qa_storage", session_id=sid, op="snapshot")
            err, o = call("qa_storage", session_id=sid, op="diff", snapshot_id=o["snapshot_id"])
            self.assertFalse(err, o); self.assertTrue(o["numeric"])
            err, o = call("gm_list", session_id=sid, grep="AddItem")
            self.assertEqual((o["source"], o["count"]), ("bridge", 1))
            err, o = call("sys_tap", session_id=sid, x=610, y=1356, space="physical")
            self.assertEqual(o["tapped_px"], [610, 1356])
            err, o = call("sys_input", session_id=sid)
            self.assertTrue(err); self.assertEqual(o["code"], "bad_args")
            err, o = call("ui_click", session_id="s-nope", target="x")
            self.assertEqual(o["code"], "no_session"); self.assertIn("session_open", o["next_tools"])
            err, o = call("session_close", session_id=sid)
            self.assertFalse(err, o); self.assertIn("BI 旁路", o["restored"])
            self.assertTrue(call("ui_state", session_id=sid)[0])
        finally:
            S.Session._make_device = orig

    def test_gm_rules(self):
        """§13.5 新会话验收暴露的坑：GM 方法传了 value、名字写错、改过的 property 没还原、日志太长。"""
        import mcp_server as M
        orig = S.Session._make_device
        S.Session._make_device = lambda self: FakeDevice(self.serial)
        try:
            def call(tool, /, **a):
                r = M.call_tool(tool, a)
                return r.get("isError", False), json.loads(r["content"][0]["text"])
            err, o = call("session_open", project="demo", serial="devGM", launch=False, test_account=True)
            self.assertFalse(err, o); sid = o["session_id"]
            err, o = call("gm", session_id=sid, category="背包", name="AddItem", value=100)
            self.assertTrue(err); self.assertEqual(o["code"], "bad_args")
            self.assertIn("ItemId", o["data"]["properties"]); self.assertIn("没有参数", o["error"])
            err, o = call("gm", session_id=sid, category="背包", name="AddCoins")
            self.assertTrue(err); self.assertEqual(o["code"], "gm_not_found"); self.assertIn("AddItem", o["data"]["available"])
            self.assertIn("gm_list", o["next_tools"])
            err, o = call("gm", session_id=sid, category="背包", name="ItemId", value=7)
            self.assertFalse(err, o)
            err, o = call("gm", session_id=sid, category="背包", name="ItemId", value=9)
            err, o = call("gm", session_id=sid, category="背包", name="AddItem")
            self.assertFalse(err, o)
            err, o = call("logs_read", session_id=sid, since=0)
            self.assertLess(len(o["logs"][0]["msg"]), 500); self.assertIn("共 2005 字", o["logs"][0]["msg"])
            br = _BRIDGES[M.SESSIONS[sid].port]
            err, o = call("session_close", session_id=sid)
            self.assertFalse(err, o)
            self.assertIn("GM 属性 背包/ItemId 改回 1", o["restored"])
            self.assertEqual(br.cmds[-1], ("gm", {"category": "背包", "name": "ItemId", "value": 1}))
        finally:
            S.Session._make_device = orig

    def test_gm_list_fallback(self):
        import mcp_server as M
        orig = S.Session._make_device
        S.Session._make_device = lambda self: FakeDevice(self.serial)
        try:
            o = json.loads(M.call_tool("session_open", {"project": "demo", "serial": "devN", "launch": False})["content"][0]["text"])
            s = M.SESSIONS[o["session_id"]]
            s.features.discard("gm_list")
            r = json.loads(M.call_tool("gm_list", {"session_id": s.id})["content"][0]["text"])
            self.assertEqual(r["source"], "none"); self.assertTrue(r["hint"])
            s.prof["gm_static"] = [{"category": "关卡", "name": "LevelId"}]
            r = json.loads(M.call_tool("gm_list", {"session_id": s.id})["content"][0]["text"])
            self.assertEqual((r["source"], r["count"]), ("profile.gm_static", 1))
            M.call_tool("session_close", {"session_id": s.id})
        finally:
            S.Session._make_device = orig


class TestDiscoverability(unittest.TestCase):
    """§13：只看 tools/list、guide、prompts、错误提示就能用。"""

    def test_every_tool_documented(self):
        import mcp_server as M
        tools = M.tools_list()
        self.assertLessEqual(len(tools), 35, "工具数量控制在 30 个左右（qa_record 加入后 33 个，qa_network 加入后 35 个）")
        for t in tools:
            self.assertRegex(t["name"], r"^(session|device|project|guide|bridge|ui|logs|gm|shot|sys|app|qa|feature|config)(_|$)", t["name"])
            self.assertGreater(len(t["description"]), 20, t["name"])
            self.assertIn("readOnlyHint", t["annotations"], t["name"])
            for k, v in t["inputSchema"]["properties"].items():
                self.assertIn("description", v, f"{t['name']}.{k} 缺说明")

    def test_error_codes_have_hints(self):
        import mcp_server as M
        for code in ("device_busy", "no_device", "no_session", "lease_lost", "wrong_target", "no_bridge", "bridge_too_old", "write_denied",
                     "env_error", "not_found", "occluded", "inactive", "not_interactable", "ambiguous", "timeout", "unknown_cmd",
                     "unsupported", "null_ref", "invoke_failed", "bad_args", "internal"):
            self.assertIn(code, M.HINTS)
        p = M._err_payload(B.BridgeError("occluded", "被 Guide/Mask 挡住"))
        self.assertIn("qa_settle", p["next_tools"])

    def test_guide(self):
        import mcp_server as M
        for topic in (None, "safety", "coords", "gm", "feature_test", "errors", "report", "docs"):
            r = M.call_tool("guide", {"topic": topic} if topic else {})
            self.assertFalse(r.get("isError"), (topic, r))
        r = M.call_tool("guide", {"topic": "nope"})
        self.assertTrue(r["isError"])

    def test_prompts(self):
        import mcp_server as M
        names = {p["name"] for p in M.handle({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})["result"]["prompts"]}
        self.assertEqual(names, {"smoke_run", "bug_repro", "gm_value_check", "feature_test"})
        r = M.handle({"jsonrpc": "2.0", "id": 2, "method": "prompts/get", "params": {"name": "feature_test", "arguments": {"project": "demo", "feature": "x"}}})
        self.assertIn("demo", r["result"]["messages"][0]["content"]["text"])
        r = M.handle({"jsonrpc": "2.0", "id": 3, "method": "prompts/get", "params": {"name": "bug_repro", "arguments": {"project": "demo"}}})
        self.assertIn("error", r)


class TestFeatureBrief(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(TMP, "extra_profiles")
        os.makedirs(os.path.join(self.dir, "features", "demo"), exist_ok=True)
        with open(os.path.join(self.dir, "features", "demo", "sample.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "sample", "title": "演示活动", "entry": {"ui": "UIRoot/Canvas/Demo"},
                       "open_condition": {"value": "第 10 关解锁", "source": "requirement", "confirmed_by": "策划甲", "ref": "策划案 §2"},
                       "reward": {"value": "100 金币", "source": "code", "confirmed_by": "", "impl_note": "代码里写死 100"}}, f, ensure_ascii=False)
        os.environ["DEVICE_QA_PROFILES"] = os.pathsep.join([self.dir, FIXTURE_PROFILES])

    def tearDown(self):
        os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_feature_tools(self):
        import mcp_server as M
        lst = json.loads(M.call_tool("feature_list", {"project": "demo"})["content"][0]["text"])["features"]
        demo = [f for f in lst if f["name"] == "sample"][0]
        self.assertEqual((demo["confirmed"], demo["unconfirmed"]), (1, 1))   # entry 是操作类字段，不计入待确认
        b = json.loads(M.call_tool("feature_brief", {"project": "demo", "name": "sample"})["content"][0]["text"])
        self.assertEqual(b["fields"]["open_condition"]["basis"], "confirmed")
        self.assertEqual(b["fields"]["reward"]["basis"], "unconfirmed")
        self.assertEqual(b["fields"]["entry"]["basis"], "plain")
        r = M.call_tool("feature_brief", {"project": "demo", "name": "nope"})
        self.assertEqual(json.loads(r["content"][0]["text"])["code"], "not_found")
        r = M.call_tool("feature_brief", {"project": "demo", "name": "../x"})
        self.assertTrue(r["isError"])
        uris = [x["uri"] for x in M.resources_list()]
        self.assertIn("device-qa://features/demo/sample", uris)
        self.assertIn("演示活动", M.resources_read("device-qa://features/demo/sample")["text"])

    def test_config_basis_and_test_points(self):
        import mcp_server as M
        with open(os.path.join(self.dir, "features", "demo", "cfg.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "cfg", "unlock": {"value": "UnlockLevel=15", "source": "config", "confirmed_by": "", "ref": "tbx.UnlockLevel"},
                       "noref": {"value": "x", "source": "config", "confirmed_by": ""},
                       "probes": {"pts": {"reflect": "A.B.C"}},
                       "test_points": [{"id": "a", "expect": {"from_config": {"table": "tbx", "field": "UnlockLevel"}}},
                                       {"id": "b", "expect": {"value": 1}},
                                       {"id": "c", "expect": {"value": 1}, "confirmed_by": "QA乙"}]}, f, ensure_ascii=False)
        b = json.loads(M.call_tool("feature_brief", {"project": "demo", "name": "cfg"})["content"][0]["text"])
        self.assertEqual(b["fields"]["unlock"]["basis"], "config")
        self.assertEqual(b["fields"]["noref"]["basis"], "unconfirmed")
        self.assertEqual([t["basis"] for t in b["test_points"]], ["config", "explore", "confirmed"])
        self.assertEqual(b["probes"], {"pts": {"reflect": "A.B.C"}})
        self.assertNotIn("probes", b["fields"])

    def test_config_table(self):
        import mcp_server as M
        os.makedirs(os.path.join(self.dir, "tables"), exist_ok=True)
        with open(os.path.join(self.dir, "cfgdemo.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "cfgdemo", "root": ".", "config_tables": "tables"}, f)
        with open(os.path.join(self.dir, "tables", "tbx.json"), "w", encoding="utf-8") as f:
            json.dump([{"Id": 1, "UnlockLevel": 15, "Name": "a"}, {"Id": 2, "UnlockLevel": 20, "Name": "b"}], f)
        call = lambda a: json.loads(M.call_tool("config_table", a)["content"][0]["text"])
        self.assertEqual(call({"project": "cfgdemo"})["tables"], [{"table": "tbx", "rows": 2}])
        r = call({"project": "cfgdemo", "table": "tbx", "where": {"Id": "2"}, "fields": ["UnlockLevel"]})
        self.assertEqual((r["matched"], r["rows"]), (1, [{"UnlockLevel": 20}]))
        self.assertTrue(M.call_tool("config_table", {"project": "cfgdemo", "table": "../x"})["isError"])
        os.makedirs(os.path.join(self.dir, "features", "cfgdemo"), exist_ok=True)
        with open(os.path.join(self.dir, "features", "cfgdemo", "w.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "w", "config_tables": [{"table": "tbx", "key_fields": {"UnlockLevel": "", "Nope": ""}}],
                       "test_points": [{"id": "t", "expect": {"from_config": {"table": "tby", "field": "A"}}}]}, f)
        b = json.loads(M.call_tool("feature_brief", {"project": "cfgdemo", "name": "w"})["content"][0]["text"])
        self.assertEqual(len(b["config_warnings"]), 2, b["config_warnings"])
        # 子目录里的表按文件名查；对象型文件用 表.节
        os.makedirs(os.path.join(self.dir, "tables", "UserGroup"), exist_ok=True)
        with open(os.path.join(self.dir, "tables", "UserGroup", "grp.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": [{"groupId": 1}, {"groupId": 2}], "presetconfig": []}, f)
        self.assertIn({"table": "grp", "dir": "UserGroup", "sections": {"rules": 2, "presetconfig": 0}}, call({"project": "cfgdemo"})["tables"])
        self.assertEqual(call({"project": "cfgdemo", "table": "grp.rules", "where": {"groupId": "2"}})["matched"], 1)
        self.assertTrue(M.call_tool("config_table", {"project": "cfgdemo", "table": "grp.nope"})["isError"])
        with open(os.path.join(self.dir, "features", "cfgdemo", "w2.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "w2", "config_tables": [{"table": "grp.rules", "key_fields": {"groupId": ""}}]}, f)
        b = json.loads(M.call_tool("feature_brief", {"project": "cfgdemo", "name": "w2"})["content"][0]["text"])
        self.assertEqual(b["config_warnings"], [])

    def test_config_table_same_name(self):
        """不同子目录里重名的表：带子目录能查，只写表名报错并列出可用写法；列表里两张都在。"""
        import configsync as CS
        import feature_scan as FS
        import profile as P
        base = os.path.join(self.dir, "dup")
        for sub, rows in (("Game", [{"k": 1}]), ("Room", [{"k": 2}, {"k": 3}]), ("Room/Deep", {"rules": [{"k": 4}]})):
            os.makedirs(os.path.join(base, sub), exist_ok=True)
            with open(os.path.join(base, sub, "global.json"), "w", encoding="utf-8") as f:
                json.dump(rows, f)
        with open(os.path.join(base, "Game", "only.json"), "w", encoding="utf-8") as f:
            json.dump([{"k": 9}], f)
        self.assertEqual(P.config_rows(base, "Game/global"), [{"k": 1}])
        self.assertEqual(len(P.config_rows(base, "Room/global")), 2)
        self.assertEqual(P.config_rows(base, "Room/Deep/global.rules"), [{"k": 4}])
        self.assertEqual(P.config_rows(base, "only"), P.config_rows(base, "Game/only"))   # 不重名的两种写法都行
        with self.assertRaisesRegex(ValueError, "Game/global、Room/Deep/global、Room/global"):
            P.config_rows(base, "global")
        with self.assertRaises(FileNotFoundError):
            P.config_rows(base, "Nope/global")
        for bad in ("../dup/Game/global", "/Game/global", "Game/../Room/global", "Game//global"):
            with self.assertRaises(ValueError):
                P.config_rows(base, bad)
        self.assertEqual([t["table"] for t in P.config_tables(base)], ["Game/global", "Room/Deep/global", "Room/global", "only"])
        diff = {"changed": ["Game/global.json"], "missing": [], "extra": []}
        self.assertTrue(CS.table_in_diff("Game/global", diff) and CS.table_in_diff("global.rules", diff))
        self.assertFalse(CS.table_in_diff("Room/global", diff))
        root, FS.ROOT = FS.ROOT, self.dir
        try:
            self.assertEqual([t["table"] for t in FS.scan_config({"config_tables": "dup"}, ["game"])], ["Game/global", "only"])
        finally:
            FS.ROOT = root

    def test_field_kind_and_inconsistency_kinds(self):
        import profile as P
        with open(os.path.join(self.dir, "features", "demo", "kinds.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "kinds", "title": "分类",
                       "rules": {"value": "每天 2 次", "source": "requirement", "ref": "DEMO-1"},
                       "setup": {"value": [{"gm": ["a", "b"]}], "source": "code"}, "bi": {"value": [], "source": "code"},
                       "known_limits": ["x"], "probes_note": "y", "in_level_ui": {"value": "Root/A", "source": "code"},
                       "tap_path": {"value": "Root/B", "source": "device"},
                       "inconsistencies": [{"item": "a", "kind": "conflict"}, {"item": "b", "kind": "stale_doc"},
                                           {"item": "c", "kind": "config_unused"}, {"item": "d", "kind": "note"},
                                           {"item": "g", "kind": "impl_issue"}, {"item": "h", "kind": "doc_outdated"},
                                           {"item": "e"}, {"item": "f", "kind": "瞎写"}, "一句话"]}, f, ensure_ascii=False)
        b = P.load_feature("demo", "kinds")
        self.assertEqual(b["unconfirmed"], ["rules"])
        self.assertEqual(sorted(b["reference"]), ["bi", "in_level_ui", "known_limits", "probes_note", "setup", "tap_path"])
        self.assertNotIn("inconsistencies", b["unconfirmed"] + b["reference"])
        self.assertEqual(b["fields"]["setup"]["kind"], "reference")
        # 没写 kind、写错的、字符串都按 conflict
        self.assertEqual(b["inconsistency_counts"], {"conflict": 4, "impl_issue": 1, "defaulted": 0, "doc_outdated": 1, "stale_doc": 1, "config_unused": 1,
                                                     "note": 1, "resolved": 0, "blocking": 5})
        self.assertEqual(b["inconsistencies"][-1], {"kind": "conflict", "owner": "planner", "value": "一句话", "resolved": False})
        self.assertEqual(next(x for x in b["inconsistencies"] if x["kind"] == "impl_issue")["owner"], "dev")
        self.assertEqual(P.open_items(b), 1 + 5)                                           # 待确认字段 + 阻塞类不一致（doc_outdated 不算）
        import console as C
        d = C.intel_project("demo")
        self.assertEqual([x["field"] for x in d["pending"] if x["feature"] == "kinds"], ["rules"])
        self.assertEqual(len([x for x in d["inconsistencies"] if x["feature"] == "kinds"]), 9)
        self.assertEqual({x["kind"] for x in d["inconsistencies"] if x["feature"] == "kinds"}, set(P.INCONSISTENCY_KINDS) - {"defaulted"})
        import brief_report
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            brief_report.main(["--project", "demo"])
        md = buf.getvalue()
        self.assertIn("| `kinds` | 分类 |", md)
        self.assertIn("| 5（另 4 条已分流） |", md)
        self.assertIn("[实现存疑] g", md)
        self.assertIn("## 4. 已分流的不一致", md)
        self.assertIn("[说明书过期] `kinds` b", md)

    def test_confirm_loop(self):
        """待策划确认：稳定编号 → 确认单文本 → 提 Jira 待确认单（按策划）→ 解析答复 → 回写（字段确认 / 改为，不一致定夺）→ 不再计数。"""
        import profile as P
        import confirm as CF
        import jiraflow as JF
        vd = os.path.join(self.dir, "features", "demo", "versions", "9.9.0")
        os.makedirs(vd, exist_ok=True)
        with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "9.9.0", "status": "testing", "requirements": [
                {"name": "cf_a", "title": "甲", "jira": "DEMO-1 / DEMO-2", "owner": "策划 张三；程序 李四"},
                {"name": "cf_b", "title": "乙"}]}, f, ensure_ascii=False)
        with open(os.path.join(vd, "cf_a.json"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"name": "cf_a", "title": "甲",
                                "rules": {"value": "每天 2 次", "source": "requirement", "ref": "DEMO-1"},
                                "open_condition": {"value": "第 10 关", "source": "code"},
                                "setup": {"value": [], "source": "code"},
                                "inconsistencies": [{"item": "次数", "requirement": "2 次", "config": "3 次", "code": "读表", "kind": "conflict"},
                                                    {"item": "老说明书", "kind": "stale_doc"}, "一句话冲突"]},
                               ensure_ascii=False, indent=2) + "\n")
        with open(os.path.join(vd, "cf_b.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "cf_b", "rewards": {"value": "100 金币", "source": "requirement"}}, f, ensure_ascii=False)
        d = CF.items("demo", "9.9.0")
        a = next(r for r in d["requirements"] if r["name"] == "cf_a")
        self.assertEqual((a["jira"], a["planner"]), ("DEMO-1", "张三"))
        self.assertEqual([(x["code"], x["type"]) for x in a["items"]],
                         [("Q1", "field"), ("Q2", "field"), ("Q3", "conflict"), ("Q4", "conflict")])
        self.assertEqual(d["total"], 5)
        self.assertEqual([x["code"] for x in CF.items("demo", "9.9.0")["requirements"][0]["items"]], ["Q1", "Q2", "Q3", "Q4"])   # 编号稳定
        t = CF.text("demo", "9.9.0", "DEMO-1", "jira")
        self.assertEqual((t["count"], t["requirements"]), (4, ["cf_a"]))
        self.assertIn("* *Q3 不一致：次数*", t["text"])
        self.assertIn("** 配置：3 次", t["text"])
        self.assertIn("期望字段「规则」", CF.text("demo", "9.9.0")["text"])
        # 提 Jira 待确认单：按策划每人一张新单（类型固定「任务」），不在需求工单里评论；再发追加评论不重复建单
        posted, created, links = [], [], []
        names = ("comment", "comments", "_req", "_need", "project_conf", "create_issue", "link")
        orig = {n: getattr(JF, n) for n in names}
        JF._need = lambda *a: None
        JF.project_conf = lambda p: {"key": "", "issue_type": "Bug", "labels": ["device-qa"]}   # 没配项目键：从需求单号 DEMO-1 推出 DEMO
        def mk(fields):
            created.append(fields); return f"DEMO-{100 + len(created)}"
        JF.create_issue = mk
        JF.link = lambda k, o: links.append((k, o))
        JF.comment = lambda k, body: (posted.append((k, body)), {"id": "c1"})[1]
        JF._req = lambda *a, **k: [{"name": "zhangsan", "displayName": "张三", "active": True}] if "%E5%BC%A0%E4%B8%89" in a[1] else []
        try:
            r = CF.send("demo", "9.9.0")
            self.assertEqual(sorted((x["jira"], x["planner"], x["assignee"], x["count"], x["created"]) for x in r["sent"]),
                             [("DEMO-101", "张三", "zhangsan", 4, True), ("DEMO-102", None, None, 1, True)])
            self.assertEqual(posted, [])                                                    # 没在需求工单里评论
            self.assertEqual((created[0]["issuetype"]["name"], created[0]["assignee"]["name"]), ("任务", "zhangsan"))
            self.assertIn("device-qa-confirm", created[0]["labels"])
            self.assertEqual(created[0]["project"]["key"], "DEMO")
            self.assertTrue(created[0]["description"].startswith(CF.MARK))
            self.assertEqual(links, [("DEMO-101", "DEMO-1")])
            d = CF.items("demo", "9.9.0")
            self.assertEqual({r["name"]: r["ticket"] for r in d["requirements"]}, {"cf_a": "DEMO-101", "cf_b": "DEMO-102"})
            r = CF.send("demo", "9.9.0", ["张三"])
            self.assertEqual([(x["jira"], x["created"]) for x in r["sent"]], [("DEMO-101", False)])
            self.assertEqual((len(created), posted[0][0]), (2, "DEMO-101"))                # 追加评论，不重复建单
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
            JF.comments = lambda k: [{"id": "c1", "author": "dqa", "author_name": "dqa", "created": now, "body": posted[0][1]},
                                     {"id": "c2", "author": "zs", "author_name": "张三", "created": now,
                                      "body": "Q1 确认\nQ2：改为 第 12 关\n【Q3】以配置为准，表是对的\nQ4 嗯嗯\nQ9 确认"}] if k == "DEMO-101" else []
            p = CF.pull("demo", "9.9.0")
        finally:
            for n, f in orig.items():
                setattr(JF, n, f)
        ans = {x["code"]: x for x in p["answers"]}
        self.assertEqual(set(ans), {"Q1", "Q2", "Q3", "Q4"})                               # Q9 不在清单里，自己的评论不解析
        self.assertEqual((ans["Q1"]["action"], ans["Q1"]["by"]), ("confirm", "张三"))
        self.assertEqual((ans["Q2"]["action"], ans["Q2"]["value"]), ("change", "第 12 关"))
        self.assertEqual((ans["Q3"]["choice"], ans["Q3"]["note"]), ("config", "表是对的"))
        self.assertEqual(ans["Q4"]["action"], "unclear")
        # 回写
        r = CF.apply("demo", "9.9.0", [ans["Q1"], ans["Q2"], ans["Q3"], ans["Q4"]])
        self.assertEqual([x["code"] for x in r["applied"]], ["Q1", "Q2", "Q3"])
        self.assertEqual([x["code"] for x in r["skipped"]], ["Q4"])
        b = P.load_feature("demo", "cf_a", "9.9.0")
        self.assertEqual((b["fields"]["rules"]["basis"], b["fields"]["rules"]["confirmed_by"]), ("confirmed", "张三"))
        oc = b["fields"]["open_condition"]
        self.assertEqual((oc["value"], oc["previous_value"], oc["source"], oc["basis"]), ("第 12 关", "第 10 关", "requirement", "confirmed"))
        self.assertEqual(b["unconfirmed"], [])
        self.assertEqual(b["inconsistency_counts"]["conflict"], 1)                         # 只剩那句字符串冲突
        self.assertEqual(b["inconsistency_counts"]["resolved"], 1)
        with open(os.path.join(vd, "cf_a.json"), encoding="utf-8") as f:
            raw = f.read()
        self.assertIn('"choice": "config"', raw)
        self.assertIn('  "setup": {\n    "value": [],\n    "source": "code"\n  },', raw)          # 没改的部分保留原格式
        # 手动回写：字符串形式的不一致被包成对象；缺确认人报错；已处理的跳过
        with self.assertRaises(CF.ConfirmError):
            CF.apply("demo", "9.9.0", [{"code": "Q4", "action": "choose", "choice": "other"}])
        r = CF.apply("demo", "9.9.0", [{"code": "Q4", "action": "choose", "choice": "other", "note": "下版本再说"},
                                       {"code": "Q1", "action": "confirm"}], by="QA乙")
        self.assertEqual(([x["code"] for x in r["applied"]], [x["code"] for x in r["skipped"]]), (["Q4"], ["Q1"]))
        d = CF.items("demo", "9.9.0")
        self.assertEqual(d["total"], 1)                                                    # 只剩 cf_b 的奖励
        a = next(r for r in d["requirements"] if r["name"] == "cf_a")
        self.assertEqual(len(a["resolved"]), 2)
        self.assertEqual({x["key"] for x in a["confirmed"]}, {"rules", "open_condition"})

    def test_version_set_status(self):
        """版本页直接改测试状态：只改 status，别的字段（含未知字段）原样保留；非法状态拒绝。"""
        import console as C
        vd = os.path.join(self.dir, "features", "demo", "versions", "5.5.0")
        os.makedirs(vd, exist_ok=True)
        with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "5.5.0", "status": "testing", "title": "标题", "extra": {"k": 1},
                       "requirements": [{"name": "x_a", "custom": "保留"}]}, f, ensure_ascii=False)
        C.version_set_status("demo", "5.5.0", "developing")
        with open(os.path.join(vd, "version.json"), encoding="utf-8") as f:
            v = json.load(f)
        self.assertEqual(v["status"], "developing")
        self.assertEqual(v["extra"], {"k": 1})
        self.assertEqual(v["requirements"][0]["custom"], "保留")
        with self.assertRaises(C.ApiError):
            C.version_set_status("demo", "5.5.0", "nope")
        C.version_set_status("demo", "5.5.0", "tested")   # 没有测试任务：没有没闭环的，可以标测试完成
        with open(os.path.join(vd, "version.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["status"], "tested")

    def test_impl_basis_review_and_accept_impl(self):
        """以实现为准：impl 字段 / 用例不进待确认；标了 review 的进，按 owner 分给策划 / 程序；「以实现为准」结案。"""
        import profile as P
        import confirm as CF
        import jobs as J
        vd = os.path.join(self.dir, "features", "demo", "versions", "7.7.0")
        os.makedirs(vd, exist_ok=True)
        with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "7.7.0", "requirements": [{"name": "im_a", "title": "甲", "owner": "策划 张三；程序 李四"}]}, f, ensure_ascii=False)
        with open(os.path.join(vd, "im_a.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "im_a", "title": "甲", "stage": "draft",
                       "rules": {"value": "每天 3 次", "source": "impl", "ref": "A.cs:10"},
                       "cooldown": {"value": "冷却 1 秒", "source": "impl", "ref": "A.cs:20",
                                    "review": {"reason": "像测试值", "owner": "dev", "kind": "residue"}},
                       "price": {"value": "6 元", "source": "config", "ref": "tbshop.Price", "review": "计费口径"},
                       "goal": {"value": "通关 50 关", "source": "requirement", "ref": "DEMO-9"},
                       "legacy": {"value": None, "source": "impl", "ref": "A.cs:30"},
                       "test_points": [{"id": "t1", "expect": {"value": "3 次", "from_impl": {"ref": "A.cs:10"}}},
                                       {"id": "t2", "expect": {"from_field": "rules"}},
                                       {"id": "t3", "expect": {"from_impl": "A.cs:40", "from_field": "goal"}},
                                       {"id": "t4", "expect": {}}],
                       "inconsistencies": [{"item": "次数", "requirement": "2 次", "code": {"value": "3 次", "ref": "A.cs:10"}, "kind": "conflict"},
                                           {"item": "兜底", "code": "写死 5", "kind": "impl_issue"},
                                           {"item": "旧文档", "kind": "doc_outdated"},
                                           {"item": "没代码方", "requirement": "x", "kind": "conflict"}]}, f, ensure_ascii=False)
        b = P.load_feature("demo", "im_a", "7.7.0")
        self.assertEqual(b["fields"]["rules"]["basis"], "impl")
        self.assertEqual(b["fields"]["legacy"]["basis"], "unconfirmed")                    # impl 没写值不算
        self.assertEqual(sorted(b["impl"]), ["cooldown", "rules"])
        self.assertEqual(sorted(b["review"]), ["cooldown", "price"])
        self.assertEqual(sorted(b["unconfirmed"]), ["cooldown", "goal", "legacy", "price"])   # rules 以实现为准，不进
        self.assertEqual({t["id"]: t["basis"] for t in b["test_points"]}, {"t1": "impl", "t2": "impl", "t3": "impl", "t4": "explore"})
        self.assertEqual(b["test_point_basis"]["impl"], 3)
        self.assertEqual(P.open_items(b), 4 + 3)
        self.assertIn("basis=impl", b["rule"])
        # 待确认清单：按 owner 分组
        d = CF.items("demo", "7.7.0")
        its = {x.get("key") or x.get("item"): x for x in d["requirements"][0]["items"]}
        self.assertEqual(set(its), {"cooldown", "goal", "legacy", "price", "次数", "兜底", "没代码方"})
        self.assertEqual((its["cooldown"]["owner"], its["cooldown"]["group"]), ("dev", "程序:李四"))
        self.assertEqual((its["price"]["owner"], its["price"]["group"]), ("planner", "张三"))
        self.assertEqual((its["兜底"]["owner"], its["兜底"]["kind"]), ("dev", "impl_issue"))
        self.assertEqual({k: x["can_accept_impl"] for k, x in its.items()},
                         {"cooldown": True, "goal": False, "legacy": False, "price": False, "次数": True, "兜底": True, "没代码方": False})
        t = CF.text("demo", "7.7.0", group="程序:李四")
        self.assertEqual(t["count"], 2)
        self.assertTrue(t["text"].startswith(CF.MARKS[1]))
        self.assertIn("请看一眼的原因：像测试值", t["text"])
        self.assertIn("实现存疑：兜底", t["text"])
        # 答复「以实现为准」
        kinds = {x["code"]: x["type"] for x in its.values()}
        p = CF.parse(f"{its['cooldown']['code']} 以实现为准\n{its['次数']['code']} 以实现为准\n{its['goal']['code']} 按现在的效果", kinds)
        self.assertEqual([(a["action"], a.get("choice"), a.get("note")) for a in p],
                         [("confirm", None, "以实现为准"), ("choose", "code", None), ("confirm", None, "以实现为准")])
        r = CF.apply("demo", "7.7.0", [{**p[2], "by": "张三"}])                              # goal 取自需求，不能「以实现为准」
        self.assertEqual((r["applied"], r["skipped"][0]["code"]), ([], its["goal"]["code"]))
        # 批量：只处理有代码一方的 conflict；review 字段、impl_issue 不动
        r = CF.accept_impl("demo", "7.7.0", by="QA甲")
        self.assertEqual([x["code"] for x in r["applied"]], [its["次数"]["code"]])
        self.assertEqual([x["code"] for x in r["skipped"]], [its["没代码方"]["code"]])
        # 单条：review 字段和 impl_issue 可以
        r = CF.accept_impl("demo", "7.7.0", [its["cooldown"]["code"], its["兜底"]["code"]], by="李四")
        self.assertEqual(len(r["applied"]), 2)
        b = P.load_feature("demo", "im_a", "7.7.0")
        self.assertEqual((b["fields"]["cooldown"]["basis"], b["fields"]["cooldown"]["confirm_note"]), ("confirmed", "以实现为准"))
        self.assertNotIn("cooldown", b["unconfirmed"])
        self.assertEqual(b["inconsistency_counts"]["blocking"], 1)
        self.assertEqual(P.open_items(b), 3 + 1)                                           # goal、legacy、price + 没代码方
        with self.assertRaises(J.JobError) as e:
            J.create("demo", "7.7.0", [{"feature": "im_a"}], kind="finalize")
        self.assertIn("不一致 1", str(e.exception))

    def test_observed_points_confirm_and_uncovered(self):
        """观察用例进待确认（type=point）：没挂到待确认项、最近结论 observe 的才列；确认 / 改为回写用例期望；待补测进报告。"""
        import profile as P
        import confirm as CF
        import record as R
        import report as RP
        vd = os.path.join(self.dir, "features", "demo", "versions", "6.6.0")
        os.makedirs(vd, exist_ok=True)
        with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "6.6.0", "requirements": [{"name": "ob_a", "title": "甲", "owner": "策划 张三"}]}, f, ensure_ascii=False)
        with open(os.path.join(vd, "ob_a.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "ob_a", "title": "甲", "rules": {"value": "每天 2 次", "source": "requirement"},
                       "test_points": [{"id": "p1", "title": "冷却", "expect": {"relation": "冷却后再弹"}, "note": "含义待策划确认"},
                                       {"id": "p2", "title": "挂字段", "expect": {"from_field": "rules"}},
                                       {"id": "p3", "title": "最近通过", "expect": {}},
                                       {"id": "p4", "title": "没测", "expect": {}},
                                       {"id": "p5", "title": "已实现基线", "expect": {"value": "x", "from_impl": "A.cs:1"}},
                                       {"id": "p6", "title": "改为", "expect": {}}]}, f, ensure_ascii=False)
        sd = os.path.join(R.out_root(), "demo", "20261209-000000_s-obs66")
        os.makedirs(sd, exist_ok=True)
        with open(os.path.join(sd, "session.json"), "w", encoding="utf-8") as f:
            json.dump({"session_id": "s-obs66", "project": "demo"}, f)
        recs = [{"t": 1, "id": "p1", "feature": "ob_a", "title": "冷却", "verdict": "observe", "actual": "冷却 300 秒", "test_version": "6.6.0",
                 "uncovered": "300 秒边界没测：需要回大厅链路"},
                {"t": 2, "id": "p2", "feature": "ob_a", "verdict": "observe", "actual": "2 次", "test_version": "6.6.0"},
                {"t": 3, "id": "p3", "feature": "ob_a", "verdict": "observe", "actual": "a", "test_version": "6.6.0"},
                {"t": 4, "id": "p3", "feature": "ob_a", "verdict": "pass", "actual": "a", "test_version": "6.6.0"},
                {"t": 5, "id": "p5", "feature": "ob_a", "verdict": "observe", "actual": "x", "test_version": "6.6.0"},
                {"t": 6, "id": "p6", "feature": "ob_a", "verdict": "observe", "actual": "弹 1 次", "test_version": "6.6.0"}]
        with open(os.path.join(sd, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
        sd2 = os.path.join(R.out_root(), "demo", "20261209-000001_s-obs50")   # 别的版本的结论不算
        os.makedirs(sd2, exist_ok=True)
        with open(os.path.join(sd2, "session.json"), "w", encoding="utf-8") as f:
            json.dump({"session_id": "s-obs50", "project": "demo"}, f)
        with open(os.path.join(sd2, "results.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"t": 9, "id": "p3", "feature": "ob_a", "verdict": "observe", "actual": "别的版本", "test_version": "5.0.0"}, ensure_ascii=False) + "\n")
        d = CF.items("demo", "6.6.0")
        its = d["requirements"][0]["items"]
        pts = {x["id"]: x for x in its if x["type"] == "point"}
        self.assertEqual(set(pts), {"p1", "p6"})                                           # p2 随字段确认；p3 最近通过；p4 没测；p5 有实现基线
        self.assertEqual((pts["p1"]["observed"], pts["p1"]["uncovered"], pts["p1"]["group"]), ("冷却 300 秒", "300 秒边界没测：需要回大厅链路", "张三"))
        t = CF.text("demo", "6.6.0")["text"]
        self.assertIn("测试用例「冷却」", t)
        self.assertIn("实测观察到 冷却 300 秒", t)
        self.assertIn("QA 补测，不用答", t)
        q1, q6 = pts["p1"]["code"], pts["p6"]["code"]
        kinds = {x["code"]: x["type"] for x in its}
        ans = {a["code"]: a for a in CF.parse(f"{q1} 对，就是这样\n{q6} 改为 弹 2 次", kinds)}
        self.assertEqual((ans[q1]["action"], ans[q6]["action"], ans[q6]["value"]), ("confirm", "change", "弹 2 次"))
        r = CF.apply("demo", "6.6.0", list(ans.values()), by="张三")
        self.assertEqual(sorted(x["code"] for x in r["applied"]), sorted([q1, q6]))
        b = P.load_feature("demo", "ob_a", "6.6.0")
        tp = {t["id"]: t for t in b["test_points"]}
        self.assertEqual((tp["p1"]["basis"], tp["p1"]["expect"]["value"], tp["p1"]["expect"]["relation"]), ("confirmed", "冷却 300 秒", "冷却后再弹"))
        self.assertEqual((tp["p6"]["basis"], tp["p6"]["expect"]["value"], tp["p6"]["confirmed_by"]), ("confirmed", "弹 2 次", "张三"))
        d = CF.items("demo", "6.6.0")
        self.assertEqual([x["type"] for x in d["requirements"][0]["items"]], ["field"])      # 只剩字段 rules
        self.assertEqual({c["key"] for c in d["requirements"][0]["confirmed"] if c.get("type") == "point"}, {"p1", "p6"})
        md = RP.markdown("demo", "6.6.0")["markdown"]
        self.assertRegex(md, r"## [一二三四五六七八九十]+、待补测")
        self.assertIn("300 秒边界没测", md)

    def test_brief_report(self):
        import brief_report
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            brief_report.main(["--project", "demo"])
        md = buf.getvalue()
        self.assertIn("功能说明书总览与待确认清单（demo）", md)
        self.assertIn("`sample`", md)
        self.assertIn("确认人", md)

class TestProfileDiscovery(unittest.TestCase):
    """通用化：项目根按配置文件位置解析、在项目 git 仓库里零配置找到配置、默认项目。"""

    def setUp(self):
        import profile as P
        self.P = P
        self.repo = tempfile.mkdtemp(prefix="dq_proj_", dir=TMP)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        d = os.path.join(self.repo, "Tools", "device_qa", "profiles")
        os.makedirs(d)
        os.makedirs(os.path.join(self.repo, "Game", "ProjectSettings"))
        with open(os.path.join(self.repo, "Game", "ProjectSettings", "ProjectVersion.txt"), "w") as f:
            f.write("m_EditorVersion: 2022.3.0f1\n")
        with open(os.path.join(d, "proj-sdk.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "proj-sdk", "time": {"now": "X.Now"}}, f)
        with open(os.path.join(d, "proj.json"), "w", encoding="utf-8") as f:
            json.dump({"extends": ["proj-sdk"], "package": "com.example.proj", "config_tables": "cfg"}, f)
        with open(os.path.join(d, "rooted.json"), "w", encoding="utf-8") as f:
            json.dump({"package": "com.example.rooted", "root": "../../.."}, f)
        self.env = {k: os.environ.get(k) for k in ("DEVICE_QA_PROFILES", "DEVICE_QA_NO_AUTODISCOVER", "DEVICE_QA_PROJECT")}
        os.environ.pop("DEVICE_QA_PROFILES", None)
        os.environ.pop("DEVICE_QA_NO_AUTODISCOVER", None)
        self.cwd = os.getcwd()
        os.chdir(os.path.join(self.repo, "Game"))

    def tearDown(self):
        os.chdir(self.cwd)
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_autodiscover_and_root(self):
        P = self.P
        real = os.path.realpath
        self.assertIn(real(os.path.join(self.repo, "Tools", "device_qa", "profiles")), [real(d) for d in P.profile_dirs()])
        prof = P.load("proj")
        self.assertEqual(prof["_chain"], ["proj-sdk", "proj"])            # 框架层配置同在项目仓库
        self.assertEqual(real(P.project_root(prof)), real(self.repo))     # 没写 root → 配置所在 git 仓库根
        self.assertEqual(real(P.project_root(P.load("rooted"))), real(self.repo))   # root 相对配置文件目录
        import snippet
        self.assertEqual(real(snippet._unity_project(prof)), real(os.path.join(self.repo, "Game")))   # 一级子目录里自动找 Unity 工程

    def test_default_project(self):
        P = self.P
        self.assertIsNone(P.default_project())            # 两个项目 → 不猜
        os.environ["DEVICE_QA_PROJECT"] = "proj"
        self.assertEqual(P.require_project(None), "proj")
        os.environ.pop("DEVICE_QA_PROJECT")
        with self.assertRaises(SystemExit):
            P.require_project(None)
        self.assertEqual(P.require_project("rooted"), "rooted")


class TestSharedProfileRepo(unittest.TestCase):
    """多个项目的配置放在同一个公共配置仓库：项目仓库里 profiles 是软链；QA 直接用公共仓库（DEVICE_QA_PROFILES）。"""

    def setUp(self):
        import profile as P
        self.P = P
        self.env = {k: os.environ.get(k) for k in ("DEVICE_QA_PROFILES", "DEVICE_QA_NO_AUTODISCOVER", "DEVICE_QA_PROJECT")}
        self.cwd = os.getcwd()
        self.shared = tempfile.mkdtemp(prefix="dq_shared_", dir=TMP)
        subprocess.run(["git", "init", "-q", self.shared], check=True)
        for proj, now in (("alpha", "A.Now"), ("beta", "B.Now")):
            pd = os.path.join(self.shared, proj, "profiles")
            os.makedirs(os.path.join(pd, "features", proj))
            open(os.path.join(self.shared, proj, P.ROOT_MARKER), "w").close()
            with open(os.path.join(pd, "fw-sdk.json"), "w", encoding="utf-8") as f:     # 两个项目同名、内容不同
                json.dump({"time": {"now": now}}, f)
            with open(os.path.join(pd, proj + ".json"), "w", encoding="utf-8") as f:
                json.dump({"extends": ["fw-sdk"], "package": "com.example." + proj, "config_tables": "cfg"}, f)
        self.repo = tempfile.mkdtemp(prefix="dq_proj_", dir=TMP)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        os.makedirs(os.path.join(self.repo, "Tools", "device_qa"))
        os.symlink(os.path.join(self.shared, "beta", "profiles"), os.path.join(self.repo, "Tools", "device_qa", "profiles"))

    def tearDown(self):
        os.chdir(self.cwd)
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_qa_uses_shared_repo(self):
        P = self.P
        os.environ["DEVICE_QA_PROFILES"] = os.pathsep.join(os.path.join(self.shared, p, "profiles") for p in ("alpha", "beta"))
        os.environ["DEVICE_QA_NO_AUTODISCOVER"] = "1"
        self.assertEqual(sorted(p["name"] for p in P.list_projects()), ["alpha", "beta"])
        real = os.path.realpath
        for proj, now in (("alpha", "A.Now"), ("beta", "B.Now")):
            prof = P.load(proj)
            self.assertEqual(prof["time"]["now"], now)                                   # extends 先找同目录，不串用
            self.assertEqual(real(P.project_root(prof)), real(os.path.join(self.shared, proj)))   # 标记文件所在目录

    def test_dev_symlink_keeps_project_root(self):
        P = self.P
        os.environ.pop("DEVICE_QA_PROFILES", None)
        os.environ.pop("DEVICE_QA_NO_AUTODISCOVER", None)
        os.chdir(self.repo)
        prof = P.load("beta")
        self.assertEqual(prof["time"]["now"], "B.Now")
        self.assertEqual(os.path.realpath(P.project_root(prof)), os.path.realpath(self.repo))   # 软链不把项目根带去公共仓库


class TestProfileRepoInstall(unittest.TestCase):
    """配置仓库：qa_setup install 克隆到默认目录即被自动发现；update 只快进；project_list 带版本与过期提示。"""

    def git(self, repo, *a):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)

    def write_project(self, repo, proj, now):
        pd = os.path.join(repo, proj, "profiles")
        os.makedirs(os.path.join(pd, "features", proj), exist_ok=True)
        open(os.path.join(repo, proj, ".device-qa-root"), "w").close()
        with open(os.path.join(pd, "fw-sdk.json"), "w", encoding="utf-8") as f:
            json.dump({"time": {"now": now}}, f)
        with open(os.path.join(pd, proj + ".json"), "w", encoding="utf-8") as f:
            json.dump({"extends": ["fw-sdk"], "package": "com.example." + proj}, f)

    def setUp(self):
        import profile as P
        import qa_setup
        self.P, self.Q = P, qa_setup
        self.env = {k: os.environ.get(k) for k in ("DEVICE_QA_HOME", "DEVICE_QA_PROFILES", "DEVICE_QA_PROFILE_REPOS")}
        os.environ["DEVICE_QA_HOME"] = tempfile.mkdtemp(prefix="dq_home_", dir=TMP)
        os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES
        os.environ.pop("DEVICE_QA_PROFILE_REPOS", None)
        self.origin = tempfile.mkdtemp(prefix="dq_origin_", dir=TMP)
        self.git(self.origin, "init", "-q", "-b", "main")
        self.write_project(self.origin, "alpha", "A.Now")
        with open(os.path.join(self.origin, "VERSION.json"), "w", encoding="utf-8") as f:
            json.dump({"alpha": {"ref": "origin/main", "commit": "abc", "tables": 3}}, f)
        self.git(self.origin, "add", "-A")
        self.git(self.origin, "commit", "-q", "-m", "init")

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_install_discover_update(self):
        P, Q = self.P, self.Q
        with contextlib.redirect_stdout(io.StringIO()):
            Q.main(["install", self.origin, "--name", "team"])
        repo = os.path.join(P.default_repo_home(), "team")
        with open(Q.mcp_config_path(), encoding="utf-8") as f:              # 默认生成通用 MCP 配置，不依赖任何 Agent
            entry = json.load(f)["mcpServers"]["device-qa"]
        self.assertEqual(entry["args"], [os.path.join(ROOT, "mcp_server.py")])
        self.assertEqual(P.profile_repos(), [repo])
        names = {p["name"]: p for p in P.list_projects()}
        self.assertIn("alpha", names)
        self.assertEqual(names["alpha"]["profile_repo"], repo)
        self.assertEqual(P.load("alpha")["time"]["now"], "A.Now")
        info = P.repo_info(repo)
        self.assertEqual(info["version"]["alpha"]["tables"], 3)
        self.assertNotIn("stale", info)                              # 刚克隆不算过期
        # 源头加一个项目 → fetch 后显示落后 → update 快进后能测新项目
        self.write_project(self.origin, "beta", "B.Now")
        self.git(self.origin, "add", "-A")
        self.git(self.origin, "commit", "-q", "-m", "beta")
        self.git(repo, "fetch", "-q")
        self.assertEqual(P.repo_info(repo)["behind"], 1)
        self.assertIn("qa_setup.py update", P.repo_info(repo)["stale"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            Q.main(["update", "--no-tool"])
        self.assertEqual(cm.exception.code, 0, buf.getvalue())
        self.assertEqual(P.load("beta")["time"]["now"], "B.Now")
        # QA 机器上手改了配置 → update 不硬改，报出来
        with open(os.path.join(repo, "alpha", "profiles", "alpha.json"), "a") as f:
            f.write("\n")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
            Q.main(["update", "--no-tool"])
        self.assertEqual(cm.exception.code, 1)

    def test_env_repos_and_project_list(self):
        P = self.P
        os.environ["DEVICE_QA_PROFILE_REPOS"] = self.origin
        self.assertIn(os.path.join(self.origin, "alpha", "profiles"), P.profile_dirs())
        import mcp_server
        r = mcp_server.t_project_list()
        self.assertIn("alpha", [p["name"] for p in r["projects"]])
        self.assertEqual(r["profile_repos"][0]["repo"], os.path.abspath(self.origin))
        self.assertNotIn("hint", r)                                  # 刚提交过、没有上游 → 不算过期


class TestConfigSnapshot(unittest.TestCase):
    """配置仓库里的配置表快照：sync-config 从项目仓库同步并记来源；快照过期时 config_table 改读项目仓库并警告，qa_record 记 config 结论时警告。"""

    def git(self, repo, *a):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        return subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env, text=True).stdout.strip()

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def setUp(self):
        import profile as P
        import configsync as CS
        import qa_setup
        self.P, self.CS, self.Q = P, CS, qa_setup
        self.env = {k: os.environ.get(k) for k in ("DEVICE_QA_PROFILES", "DEVICE_QA_PROFILE_REPOS", "DEVICE_QA_PROJECT_REPOS", "DQP_SNAP_REPO")}
        rel = "Res/Configs/data"
        # 项目仓库：表在子模块式的独立 git 仓库 Res 里
        self.proj = tempfile.mkdtemp(prefix="dq_snapproj_", dir=TMP)
        self.git(self.proj, "init", "-q", "-b", "main")
        res = os.path.join(self.proj, "Res")
        os.makedirs(res)
        self.git(res, "init", "-q", "-b", "main")
        self.write(os.path.join(self.proj, rel, "tbitem.json"), [{"Id": 1, "Price": 10}])
        self.write(os.path.join(self.proj, rel, "Sub", "tbshop.json"), [{"Id": 7, "Cost": 99}])
        self.git(res, "add", "-A")
        self.git(res, "commit", "-q", "-m", "tables v1")
        # 配置仓库：snap/ 带标记、profiles、一份快照；projects.json 指向项目仓库
        self.repo = tempfile.mkdtemp(prefix="dq_snaprepo_", dir=TMP)
        self.git(self.repo, "init", "-q", "-b", "main")
        open(os.path.join(self.repo, ".keep"), "w").close()
        os.makedirs(os.path.join(self.repo, "snap", "profiles", "features", "snap"))
        open(os.path.join(self.repo, "snap", P.ROOT_MARKER), "w").close()
        self.write(os.path.join(self.repo, "snap", "profiles", "snap.json"), {"package": "com.example.snap", "config_tables": rel})
        self.write(os.path.join(self.repo, "snap", rel, "tbitem.json"), [{"Id": 1, "Price": 5}])      # 旧值
        self.write(os.path.join(self.repo, "snap", rel, "tbold.json"), [{"Id": 1}])                   # 项目里已删
        self.write(os.path.join(self.repo, "projects.json"), {"projects": [{"name": "snap", "repo": self.proj}]})
        self.write(os.path.join(self.repo, "VERSION.json"), {"snap": {"ref": "origin/main"}})
        self.write(os.path.join(self.repo, "snap", "profiles", "features", "snap", "f.json"), {"name": "f"})
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", "init")
        os.environ["DEVICE_QA_PROFILES"] = os.pathsep.join([os.path.join(self.repo, "snap", "profiles"), FIXTURE_PROFILES])
        os.environ["DEVICE_QA_PROFILE_REPOS"] = self.repo
        for k in ("DEVICE_QA_PROJECT_REPOS", "DQP_SNAP_REPO"):
            os.environ.pop(k, None)
        self.rel = rel

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def call(self, name, args):
        import mcp_server as M
        r = M.call_tool(name, args)
        self.assertFalse(r.get("isError"), r)
        return json.loads(r["content"][0]["text"])

    def test_stale_snapshot_detected_and_project_preferred(self):
        CS = self.CS
        c = CS.check("snap")
        self.assertTrue(c["comparable"] and c["stale"])
        self.assertEqual(c["diff"], {"changed": ["tbitem.json"], "missing": ["Sub/tbshop.json"], "extra": ["tbold.json"]})
        self.assertIn("sync-config snap", c["warning"])
        r = self.call("config_table", {"project": "snap", "table": "tbitem"})
        self.assertEqual((r["read_from"], r["rows"][0]["Price"], r["table_stale"]), ("project", 10, True))   # 默认改读项目仓库
        self.assertIn("快照已过期", r["snapshot_warning"])
        r = self.call("config_table", {"project": "snap", "table": "tbitem", "source": "snapshot"})
        self.assertEqual((r["read_from"], r["rows"][0]["Price"]), ("snapshot", 5))                         # 显式读快照仍带警告
        self.assertIn("snapshot_warning", r)
        # 找不到项目仓库（QA 机器）→ 读快照，只说明无法核对
        with open(os.path.join(self.repo, "projects.json"), "w", encoding="utf-8") as f:
            json.dump({"projects": []}, f)
        r = self.call("config_table", {"project": "snap", "table": "tbitem"})
        self.assertEqual((r["read_from"], r["rows"][0]["Price"]), ("snapshot", 5))
        self.assertIn("找不到项目仓库", r["snapshot_note"])
        os.environ["DEVICE_QA_PROJECT_REPOS"] = json.dumps({"snap": self.proj})                          # 设置里配了本机路径
        self.assertTrue(CS.check("snap")["stale"])

    def test_sync_config_command(self):
        CS, Q = self.CS, self.Q
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            Q.main(["sync-config", "snap", "--check"])
        self.assertEqual(cm.exception.code, 1, buf.getvalue())                       # --check 有差异 → 1，不写
        self.assertTrue(CS.check("snap")["stale"])
        # 配置仓库里别人改的说明书不能被一起提交
        self.write(os.path.join(self.repo, "snap", "profiles", "features", "snap", "f.json"), {"name": "f2"})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            Q.main(["sync-config", "snap", "--commit"])
        self.assertEqual(cm.exception.code, 0, buf.getvalue())
        self.assertFalse(CS.check("snap")["stale"])
        snap = os.path.join(self.repo, "snap", self.rel)
        self.assertFalse(os.path.exists(os.path.join(snap, "tbold.json")))          # 项目里删掉的表快照里也删
        self.assertTrue(os.path.isfile(os.path.join(snap, "Sub", "tbshop.json")))
        src = CS.read_source(os.path.join(self.repo, "snap"))
        self.assertEqual(src["project_repo"], os.path.abspath(self.proj))
        self.assertEqual(src["tables_commit"], self.git(os.path.join(self.proj, "Res"), "rev-parse", "HEAD"))
        self.assertEqual((src["tables_repo"], src["files"], src["tables_dirty"]), ("Res", 2, 0))
        with open(os.path.join(self.repo, "VERSION.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["snap"]["tables"], 2)
        changed = self.git(self.repo, "show", "--name-only", "--format=", "HEAD").splitlines()
        self.assertIn("snap/config_tables.source.json", changed)
        self.assertNotIn("snap/profiles/features/snap/f.json", changed)
        self.assertIn("snap/profiles/features/snap/f.json", self.git(self.repo, "status", "--porcelain"))   # 别人的改动原样留着
        r = self.call("config_table", {"project": "snap", "table": "tbitem"})
        self.assertEqual((r["read_from"], r["rows"][0]["Price"]), ("snapshot", 10))
        self.assertNotIn("snapshot_warning", r)
        self.assertEqual(r["snapshot_source"]["tables_commit"], src["tables_commit"])
        # 项目又改了表 → 来源提交落后 + 过期
        self.write(os.path.join(self.proj, self.rel, "tbitem.json"), [{"Id": 1, "Price": 12}])
        self.git(os.path.join(self.proj, "Res"), "commit", "-qam", "v2")
        c = CS.check("snap")
        self.assertTrue(c["stale"])
        self.assertIn("source_behind", c)
        # 拒绝用空目录清空快照
        empty = tempfile.mkdtemp(prefix="dq_empty_", dir=TMP)
        os.makedirs(os.path.join(empty, self.rel))
        with self.assertRaises(RuntimeError):
            CS.sync("snap", empty)

    def test_intel_job_syncs_stamps_and_gates_tests(self):
        """出情报任务领取 / 收尾时自动同步快照；收尾把配置表截止提交标注进情报；开测要求标注与当前配置表一致。"""
        import jobs as JB
        CS = self.CS
        vd = os.path.join(self.repo, "snap", "profiles", "features", "snap", "versions", "1.0.0")
        self.write(os.path.join(vd, "version.json"), {"version": "1.0.0", "requirements": [{"name": "f"}]})
        self.git(self.repo, "add", "-A"); self.git(self.repo, "commit", "-q", "-m", "ver")
        j = JB.create("snap", "1.0.0", [{"feature": "f"}], kind="brief")
        g = self.call("qa_job", {"op": "next", "job_id": j["id"]})
        self.assertEqual((g["config_sync"]["status"], g["config_sync"]["commit"]), ("synced", "committed"), g["config_sync"])
        self.assertIn("配置表快照已从", g["instructions"][0])
        self.assertFalse(CS.check("snap")["stale"])
        self.assertIn("配置表快照同步", self.git(self.repo, "log", "-1", "--format=%s"))
        res = os.path.join(self.proj, "Res")
        cfg_commit = self.git(res, "log", "-1", "--format=%H", "--", "Configs/data")
        self.assertEqual(CS.read_source(os.path.join(self.repo, "snap"))["config_commit"], cfg_commit)   # 快照记配置表截止提交
        self.write(os.path.join(vd, "f.json"), {"name": "f", "title": "F", "test_points": [{"id": "t1", "title": "点"}]})   # AI 写的情报
        with self.assertRaises(JB.JobError) as cm:                                   # 没标注 → 不能开测
            JB.create("snap", "1.0.0", [{"feature": "f"}], kind="test")
        self.assertIn("没有标注", str(cm.exception))
        fin = self.call("qa_job", {"op": "finish", "job_id": j["id"], "summary": "ok"})
        self.assertEqual(fin["config_basis"]["stamped"], ["f"], fin)
        with open(os.path.join(vd, "f.json"), encoding="utf-8") as f:
            b = json.load(f)["basis"]
        self.assertEqual((b["config_commit"], b["job"], b["kind"]), (cfg_commit, j["id"], "brief"))
        with open(os.path.join(vd, "version.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["basis"]["config_commit"], cfg_commit)
        import profile as P
        self.assertNotIn("basis", P.load_feature("snap", "f", "1.0.0")["fields"])     # 标注不是要确认的字段
        t = JB.create("snap", "1.0.0", [{"feature": "f"}], kind="test")
        self.assertEqual(t["config_basis"]["config_commit"], cfg_commit)
        JB.cancel(t["id"]) if hasattr(JB, "cancel") else None
        # 项目又改了表 → 配置表截止提交变了 → 情报按旧表写的，不能开测
        self.write(os.path.join(self.proj, self.rel, "tbitem.json"), [{"Id": 1, "Price": 99}])
        self.git(res, "commit", "-qam", "v3")
        with self.assertRaises(JB.JobError) as cm:
            JB.create("snap", "1.0.0", [{"feature": "f"}], kind="test")
        self.assertIn("对不上", str(cm.exception))
        # 只改了 Res 里别的文件（不碰配置表）→ 截止提交不变，不卡
        CS.stamp_basis("snap", "1.0.0", ["f"], kind="manual")
        with open(os.path.join(res, "art.txt"), "w") as f:
            f.write("x")
        self.git(res, "add", "-A"); self.git(res, "commit", "-qm", "art")
        self.assertEqual(CS.basis_check("snap", "1.0.0", ["f"])["blocking"], [])

    def test_basis_compares_git_hash_and_infers_from_history(self):
        """开测门禁只比配置表 git 提交；老情报没标注时从 git 历史推断（情报提交时快照来源记录里的提交），不用人确认。"""
        import jobs as JB
        CS = self.CS
        CS.commit_snapshot("snap", CS.sync("snap"))
        res = os.path.join(self.proj, "Res")
        c1 = self.git(res, "log", "-1", "--format=%H", "--", "Configs/data")
        vd = os.path.join(self.repo, "snap", "profiles", "features", "snap", "versions", "1.0.0")
        self.write(os.path.join(vd, "version.json"), {"version": "1.0.0", "requirements": [{"name": "f"}]})
        self.write(os.path.join(vd, "f.json"), {"name": "f", "title": "F", "test_points": [{"id": "t1", "title": "点"}]})   # 老情报：没 basis
        # 没提交过的情报推断不出 → 仍是 missing
        self.assertEqual(CS.basis_check("snap", "1.0.0", ["f"])["items"][0]["state"], "missing")
        self.git(self.repo, "add", "-A"); self.git(self.repo, "commit", "-q", "-m", "intel")
        it = CS.basis_check("snap", "1.0.0", ["f"])["items"][0]
        self.assertEqual((it["state"], it["basis"]["config_commit"], it["basis"]["inferred"]), ("ok", c1, "git"), it)
        t = JB.create("snap", "1.0.0", [{"feature": "f"}], kind="test")                 # 推断一致 → 直接能开测
        self.assertEqual(t["config_basis"]["config_commit"], c1)
        JB.cancel(t["id"])
        # 表改了并同步快照 → 情报推断出的还是旧提交 → 对不上
        self.write(os.path.join(self.proj, self.rel, "tbitem.json"), [{"Id": 1, "Price": 77}])
        self.git(res, "commit", "-qam", "v2")
        rec = CS.sync("snap"); CS.commit_snapshot("snap", rec)
        self.assertEqual(CS.basis_check("snap", "1.0.0", ["f"])["items"][0]["state"], "mismatch")
        # stamp-intel 只写推断结果（此处推断为旧提交，照实写；不是把当前表盖上去）
        with contextlib.redirect_stdout(io.StringIO()):
            self.Q.main(["stamp-intel", "snap", "1.0.0"])
        with open(os.path.join(vd, "f.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["basis"]["config_commit"], c1)
        # 只比 git hash：提交相同、内容摘要不同（如旧记录算法不同）也算一致；表目录有未提交改动时才比内容
        fp = CS.tables_fingerprint("snap")
        self.assertEqual(CS.basis_state({"config_commit": fp["config_commit"], "content_sha1": "x"}, fp), "ok")
        self.assertEqual(CS.basis_state({"config_commit": fp["config_commit"], "content_sha1": "x", "tables_dirty": 2}, fp), "mismatch")
        self.assertEqual(CS.basis_state({"config_commit": fp["config_commit"], "content_sha1": fp["content_sha1"], "tables_dirty": 2}, fp), "ok")
        self.assertEqual(CS.basis_state({"content_sha1": "x"}, fp), "mismatch")          # 缺提交：退回比内容
        # 标注过旧表，之后不走控制台任务、直接按新表改写情报并提交 → 以最后一次提交时的快照为准，不卡
        with open(os.path.join(vd, "f.json"), encoding="utf-8") as fh:
            obj = json.load(fh)
        obj["basis"]["stamped_at"] = "2000-01-01 00:00:00 +0000"
        obj["title"] = "F2"
        self.write(os.path.join(vd, "f.json"), obj)
        self.git(self.repo, "add", "-A"); self.git(self.repo, "commit", "-q", "-m", "refresh")
        it = CS.basis_check("snap", "1.0.0", ["f"])["items"][0]
        self.assertEqual((it["state"], it["basis"]["config_commit"]), ("ok", fp["config_commit"]), it)

    def test_brief_report_auto_syncs(self):
        import brief_report as BR
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            BR.main(["--project", "snap"])
        self.assertIn("[配置表快照]", err.getvalue())
        self.assertFalse(self.CS.check("snap")["stale"])
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            BR.main(["--project", "snap"])
        self.assertEqual(err.getvalue(), "")                                          # 已一致：不出声

    def test_uncovered_only_for_untestable(self):
        """待补测只留给工具和桥做不到的部分：没带 needs、或 needs 全具备 → 打回；缺能力的收下并给出中文说法。"""
        import mcp_server as M
        import caps as CAP
        avail = CAP.available({"capabilities": {"iap": {"how": "GM [支付, FakePaySuccess]"}}}, "adb")
        with self.assertRaises(M.S.QAError) as cm:
            M._uncovered_gate([], avail)
        self.assertEqual(cm.exception.code, "uncovered_needs_required")
        with self.assertRaises(M.S.QAError) as cm:
            M._uncovered_gate(["time_travel", "iap"], avail)                    # 改时间、假支付都具备：要当场补测
        self.assertEqual(cm.exception.code, "uncovered_testable")
        self.assertIn("FakePaySuccess", cm.exception.msg)
        labels, hint = M._uncovered_gate(["manual:动效流畅度要人眼看"], avail)
        self.assertEqual((labels, hint), (["只能人工（动效流畅度要人眼看）"], None))
        labels, hint = M._uncovered_gate(["second_device", "time_travel"], avail)  # 部分具备：收下，提示把具备的补测掉
        self.assertEqual(labels, ["第二台设备 / 第二个账号"])
        self.assertIn("time_travel", hint)

    def test_uncovered_counts_as_loose_until_retested(self):
        """待补测 / 跳过不算闭环：人工处理前挂没闭环；通过或确认不用测闭环；未通过结论按失败算、进问题处理。"""
        import record as R
        import jobs as JM
        d = os.path.join(R.out_root(), "demo", "20261210_s-unc0001")
        os.makedirs(d, exist_ok=True)
        R.write_json(os.path.join(d, "session.json"), {"session_id": "s-unc0001", "project": "demo"})
        for i in ("u_a", "u_b"):
            R.append(os.path.join(d, "results.jsonl"), {"id": i, "feature": "shop", "title": i, "verdict": "pass", "job_id": "j-unc",
                                                         "uncovered": "要第二台设备", "uncovered_needs": ["第二台设备 / 第二个账号"], "t": time.time()})
        job = {"id": "j-unc", "kind": "test", "project": "demo"}
        loose = lambda: sorted((x["kind"], x["id"]) for x in JM.loose_ends(job, jobs=[]))
        self.assertEqual(loose(), [("uncovered", "u_a"), ("uncovered", "u_b")])
        with self.assertRaises(ValueError):
            R.retest_set("s-unc0001/u_b", "fail", "")                          # 未通过必须写看到了什么
        R.retest_set("s-unc0001/u_a", "pass", "", by="QA")
        R.retest_set("s-unc0001/u_b", "fail", "第二台设备上不同步", by="QA")
        rows = {r["id"]: r for r in R.ledger() if r.get("job_id") == "j-unc"}
        self.assertEqual((rows["u_a"]["verdict"], rows["u_b"]["verdict"], rows["u_b"]["ai_verdict"]), ("pass", "fail", "pass"))
        self.assertEqual(rows["u_b"]["issue"]["status"], "open")
        self.assertEqual(loose(), [("issue", "u_b")])                         # 补测未通过的变成没闭环的问题
        # 跳过 = AI 没测：也挂没闭环；人工测通过按通过算，确认不用测要写原因、原结论不变
        for i in ("s_a", "s_b"):
            R.append(os.path.join(d, "results.jsonl"), {"id": i, "feature": "shop", "title": i, "verdict": "skip", "job_id": "j-unc",
                                                         "manual_needs": ["杀进程重进 / 冷启动"], "t": time.time()})
        self.assertEqual(loose(), [("issue", "u_b"), ("skip", "s_a"), ("skip", "s_b")])
        with self.assertRaises(ValueError):
            R.retest_set("s-unc0001/s_b", "waive", "")
        R.retest_set("s-unc0001/s_a", "pass", "", by="QA")
        R.retest_set("s-unc0001/s_b", "waive", "本版本不涉及冷启动", by="QA")
        rows = {r["id"]: r for r in R.ledger() if r.get("job_id") == "j-unc"}
        self.assertEqual((rows["s_a"]["verdict"], rows["s_a"]["ai_verdict"], rows["s_b"]["verdict"]), ("pass", "skip", "skip"))
        self.assertEqual(loose(), [("issue", "u_b")])

    def test_qa_record_warns_on_config_basis(self):
        import mcp_server as M
        self.assertIn("快照已过期", M._config_basis_warning("snap", "config:tbitem.1.Price"))
        self.assertIsNone(M._config_basis_warning("snap", "confirmed:张三"))
        self.assertIsNone(M._config_basis_warning("demo", "config:x"))          # 不是从配置仓库加载的项目不检测
        self.CS.sync("snap")
        self.assertIsNone(M._config_basis_warning("snap", "config:tbitem.1.Price"))


class TestJiraMerge(unittest.TestCase):
    """多个问题合并提一张 Jira 单：只有归属相同、同一项目、都没提过单的才能合并。"""

    def test_merge_rules_and_file(self):
        import jiraflow as JF
        from unittest import mock
        rows = {"s/a": {"uid": "s/a", "project": "demo", "feature": "f1", "id": "a", "title": "A 坏了", "verdict": "fail", "owner_role": "dev", "job_id": "j1"},
                "s/b": {"uid": "s/b", "project": "demo", "feature": "f2", "id": "b", "title": "B 坏了", "verdict": "blocked", "owner_role": "dev"},
                "s/c": {"uid": "s/c", "project": "demo", "feature": "f1", "id": "c", "title": "C 不一致", "verdict": "mismatch", "owner_role": "planner"},
                "s/d": {"uid": "s/d", "project": "demo", "id": "d", "title": "D", "verdict": "fail", "owner_role": "dev", "issue": {"jira": "X-1"}},
                "t/e": {"uid": "t/e", "project": "other", "id": "e", "title": "E", "verdict": "fail", "owner_role": "dev"}}
        conf = {"key": "FAKE", "issue_type": "缺陷", "labels": ["dqa"], "roles": {"dev": "zhang.dev"}}
        def fake_draft(uid, role=None):
            return {"description": f"*实际*：{rows[uid]['title']}\n_由 device-qa AI 真机测试提单_", "attachment_paths": [f"/x/{uid[-1]}.png"],
                    "bundle": {"name": f"dqa_{uid[-1]}.zip", "path": f"/x/{uid[-1]}.zip", "size": 1024, "files": []}}
        created, attached, set_calls = [], [], []
        with mock.patch.object(JF, "_row", lambda u: rows[u]), mock.patch.object(JF, "draft", fake_draft), \
             mock.patch.object(JF, "project_conf", lambda p: conf), mock.patch.object(JF, "configured", lambda p=None: True), \
             mock.patch.object(JF, "_need", lambda p=None: None), \
             mock.patch.object(JF, "_req", lambda m, path, body=None, **k: (created.append(body["fields"]), {"key": "FAKE-9"})[1]), \
             mock.patch.object(JF, "attach", lambda key, paths: (attached.extend(paths), [os.path.basename(x) for x in paths])[1]), \
             mock.patch.object(JF.R, "issue_set", lambda uid, **kw: (set_calls.append((uid, kw)), {"jira": kw.get("jira")})[1]), \
             mock.patch.object(JF.SET, "get", lambda k, *a: "http://jira"):
            for bad, msg in ((["s/a"], "至少"), (["s/a", "s/c"], "归属"), (["s/a", "s/d"], "已经提过单"), (["s/a", "t/e"], "同一个项目")):
                with self.assertRaises(JF.JiraError) as cm:
                    JF.draft_merged(bad)
                self.assertIn(msg, str(cm.exception), bad)
            d = JF.draft_merged(["s/a", "s/b", "s/a"])                         # 重复的去掉
            self.assertEqual((d["uids"], d["role"], d["assignee"]), (["s/a", "s/b"], "dev", "zhang.dev"))
            self.assertIn("2 个问题", d["summary"]); self.assertIn("A 坏了", d["summary"]); self.assertIn("f1 / f2", d["summary"])
            self.assertIn("问题 1：A 坏了", d["description"]); self.assertIn("问题 2：B 坏了", d["description"])
            self.assertEqual(d["description"].count("_由 device-qa"), 1)       # 各节的落款去掉，只留一个
            r = JF.file_merged(["s/a", "s/b"], summary="合并标题")
            self.assertEqual((r["key"], r["count"]), ("FAKE-9", 2))
            self.assertEqual((created[0]["summary"], created[0]["assignee"]), ("合并标题", {"name": "zhang.dev"}))
            self.assertEqual(sorted(os.path.basename(x) for x in attached), ["a.png", "a.zip", "b.png", "b.zip"])
            self.assertEqual([(u, kw["jira"], kw["status"], kw["role"]) for u, kw in set_calls], [("s/a", "FAKE-9", "filed", "dev"), ("s/b", "FAKE-9", "filed", "dev")])


class TestJiraMergeRegress(unittest.TestCase):
    """合并单回归：同单问题逐个回归，全部通过才关单；任一未通过就重开，已重开过不重复流转；同步一张单只查一次。"""

    def test_merged_regress_and_sync(self):
        import jiraflow as JF
        from unittest import mock
        iss = {u: {"jira": "FAKE-7", "status": "fixed", "merged": 3} for u in ("s/a", "s/b", "s/c")}
        iss["s/x"] = {"jira": "FAKE-8", "status": "fixed"}
        def issue_set(uid, status=None, by="", regress=None, **kw):
            it = iss.setdefault(uid, {})
            if status: it["status"] = status
            if regress: it["regress"] = it.get("regress", []) + [regress]
            it.update({k: v for k, v in kw.items() if v is not None})
            return it
        job = {"id": "jr", "kind": "regress", "project": "demo",
               "items": [{"feature": "f", "id": k, "uid": f"s/{k}", "jira": "FAKE-8" if k == "x" else "FAKE-7"} for k in "abcx"]}
        ledger = []
        def rec(k, v, t):
            ledger.append({"uid": f"r/{k}{t}", "job_id": "jr", "feature": "f", "id": k, "verdict": v, "t": t, "title": k.upper(), "project": "demo"})
        comments, flows = [], []
        jobs_stub = type("J", (), {"list_jobs": staticmethod(lambda limit=1000: [job])})
        with mock.patch.object(JF.R, "issues", lambda: iss), mock.patch.object(JF.R, "issue_set", issue_set), \
             mock.patch.object(JF.R, "ledger", lambda: ledger), mock.patch.object(JF, "project_conf", lambda p: {"close": "关闭", "reopen": "重新打开", "closed": [], "resolved": ["已解决"]}), \
             mock.patch.object(JF, "comment", lambda k, t: comments.append((k, t))), mock.patch.object(JF, "transition", lambda k, n: (flows.append((k, n)), n)[1]), \
             mock.patch.object(JF, "attach", lambda k, p: []), mock.patch.object(JF, "bundle", lambda r, tag="": ("/x.zip", [])), mock.patch.object(JF, "_images", lambda r, n=5: []):
            self.assertEqual(JF.siblings("FAKE-7"), ["s/a", "s/b", "s/c"])
            rec("x", "pass", 1); rec("a", "pass", 1)
            JF.apply_regressions(jobs_stub)
            self.assertEqual(flows, [("FAKE-8", "关闭")])                         # 普通单照旧：通过即关
            self.assertEqual(iss["s/a"]["status"], "verified")                  # 合并单：a 过了但 b、c 没过，不关
            self.assertIn("还有 2 个问题没回归通过", [t for k, t in comments if k == "FAKE-7"][0])
            rec("b", "fail", 2); rec("c", "fail", 2)
            JF.apply_regressions(jobs_stub)
            self.assertEqual(flows[1:], [("FAKE-7", "重新打开")])                 # b 未过 → 重开；c 也未过，但单已重开，不重复流转
            self.assertEqual((iss["s/b"]["status"], iss["s/c"]["status"]), ("reopened", "reopened"))
            self.assertIn("不再流转", iss["s/c"]["regress"][-1]["action"])
            JF.apply_regressions(jobs_stub)                                     # 幂等
            self.assertEqual(len(flows), 2)
            # 开发再次解决 → 同步：一张单只查一次，重开的两个都回到待回归
            got = []
            with mock.patch.object(JF, "configured", lambda p=None: True), mock.patch.object(JF, "fix_notes", lambda k: []), \
                 mock.patch.object(JF, "issue", lambda k: (got.append(k), {"fields": {"status": {"name": "已解决"}}})[1]):
                out = JF.sync()
            self.assertEqual((got, out["resolved"], out["checked"]), (["FAKE-7"], ["FAKE-7"], 1))
            self.assertEqual((iss["s/b"]["status"], iss["s/c"]["status"], iss["s/a"]["status"]), ("fixed", "fixed", "verified"))
            rec("b", "pass", 3); rec("c", "pass", 3)
            JF.apply_regressions(jobs_stub)
            self.assertEqual(flows[2:], [("FAKE-7", "关闭")])                      # 最后一个通过才关单，只流转一次
            self.assertIn("已全部回归通过", comments[-1][1])
            # 建回归任务时带上同单的其他问题
            iss["s/b"]["status"] = "fixed"
            ledger += [{"uid": u, "project": "demo", "feature": "f", "id": u[-1], "title": u[-1].upper(), "issue": iss[u]} for u in ("s/a", "s/b", "s/c")]
            with mock.patch.object(JF, "configured", lambda p=None: False):
                items = JF.regress_items("demo", uids=["s/b"])
            self.assertEqual([m["uid"] for m in items[0]["merged"]], ["s/a", "s/c"])


class TestPlatformVersionGate(unittest.TestCase):
    """测试版本必须等于手机上装的包版本；任务可限定平台；进度与报告可分平台看。"""

    def test_app_version_matches(self):
        import jobs as JB
        for tv, av, ok in (("1.0.7", "1.0.7", True), ("1.0.7", "1.0.7.123", True), ("1.0.7", "1.0.7(45)", True), ("1.0.7", "v1.0.7", True),
                           ("1.0.7", "1.0.70", False), ("1.0.7", "1.0.6", False), ("1.0.7", "", False), ("1.0.7", None, False)):
            self.assertEqual(JB.app_version_matches(tv, av), ok, (tv, av))

    def test_device_gate(self):
        import jobs as JB
        job = {"kind": "test", "version": "1.0.7", "platform": "ios"}
        self.assertIn("iOS", JB.device_gate(job, "android", {"name": "1.0.7"}))
        self.assertIn("1.0.6", JB.device_gate(job, "ios", {"name": "1.0.6", "code": "9"}))
        self.assertIn("读不到", JB.device_gate(job, "ios", {}))
        self.assertIsNone(JB.device_gate(job, "ios", {"name": "1.0.7"}))
        self.assertIsNone(JB.device_gate({**job, "kind": "regress"}, "ios", {"name": "1.0.8"}))   # 回归可能在更新的包上验
        self.assertIn("iOS", JB.device_gate({**job, "kind": "regress"}, "android", {"name": "1.0.7"}))
        self.assertIsNone(JB.device_gate({"kind": "brief", "version": "1.0.7"}, "android", {}))

    def test_job_platform(self):
        import jobs as JB
        with self.assertRaises(JB.JobError):
            JB.create("demo", None, [], kind="custom", note="x", platform="win")
        j = JB.create("demo", None, [], kind="custom", note="看一眼性能", platform="iOS")
        self.assertEqual(j["platform"], "ios"); self.assertIn("（iOS）", j["title"])
        JB.cancel(j["id"])

    def test_coverage_and_report_by_platform(self):
        import console as CON
        import report as RP
        rows = [{"project": "demo", "id": "a", "feature": "f", "verdict": "fail", "t": 3, "platform": "ios", "test_version": "1.0.7", "uid": "s2/a"},
                {"project": "demo", "id": "a", "feature": "f", "verdict": "pass", "t": 2, "platform": "android", "test_version": "1.0.7", "uid": "s1/a"},
                {"project": "demo", "id": "b", "feature": "f", "verdict": "pass", "t": 1, "platform": "android", "test_version": "1.0.7", "uid": "s1/b"}]
        self.assertEqual(set(CON._coverage("demo", "1.0.7", None, rows)), {"a", "b"})
        self.assertEqual(set(CON._coverage("demo", "1.0.7", "ios", rows)), {"a"})
        self.assertEqual(CON._coverage("demo", "1.0.7", "android", rows)["a"][0]["verdict"], "pass")
        d = RP.collect("demo", rows=rows, platform="android")
        self.assertEqual(sorted((r["id"], r["verdict"]) for r in d["latest"]), [("a", "pass"), ("b", "pass")])
        md = RP.markdown("demo", rows=rows)["markdown"]
        self.assertIn("分平台", md); self.assertIn("| Android | 2 |", md); self.assertIn("| iOS | 1 |", md)
        self.assertIn("Android", RP.markdown("demo", rows=rows, platform="android")["scope"])


class TestCompat(unittest.TestCase):
    def test_pid_alive_and_lock(self):
        import compat as C
        self.assertTrue(C.pid_alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait()
        self.assertFalse(C.pid_alive(p.pid))
        self.assertFalse(C.pid_alive("x"))
        with S._flock("compat_test"):
            pass


class TestConsole(unittest.TestCase):
    """可视化控制台：HTTP 接口复用 MCP 工具；只接受本机、拒绝跨站。"""

    @classmethod
    def setUpClass(cls):
        import console
        from http.server import ThreadingHTTPServer
        cls.C = console
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), console.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.orig = S.Session._make_device
        S.Session._make_device = lambda self: FakeDevice(self.serial)

    @classmethod
    def tearDownClass(cls):
        S.Session._make_device = cls.orig
        cls.srv.shutdown(); cls.srv.server_close()

    def req(self, method, path, body=None, headers=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Content-Type": "application/json"} if body is not None else {}
        h.update(headers or {})
        c.request(method, path, None if body is None else json.dumps(body), h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def call(self, name, **a):
        st, data = self.req("POST", "/api/call/" + name, a)
        self.assertEqual(st, 200)
        return json.loads(data)

    def test_page_and_meta(self):
        st, html = self.req("GET", "/")
        self.assertEqual(st, 200); self.assertIn("device-qa 控制台".encode(), html)
        st, meta = self.req("GET", "/api/meta")
        names = {t["name"] for t in json.loads(meta)["tools"]}
        self.assertTrue({"session_open", "shot_take", "sys_tap", "gm_list", "config_table"} <= names)

    def test_session_flow(self):
        self.assertIn("demo", [p["name"] for p in self.call("project_list")["result"]["projects"]])
        o = self.call("session_open", project="demo", serial="devConsole", launch=False)
        self.assertTrue(o["ok"], o)
        sid = o["result"]["session_id"]
        self.assertEqual(self.call("ui_state", session_id=sid)["result"]["stage"], "HallStage")
        self.assertEqual(self.call("gm_list", session_id=sid, grep="AddItem")["result"]["count"], 1)
        e = self.call("bridge_call", session_id=sid, cmd="storage", args={"op": "set", "path": "a", "value": 1})
        self.assertFalse(e["ok"]); self.assertEqual(e["code"], "write_denied"); self.assertTrue(e["hint"])
        self.assertTrue(self.call("sys_tap", session_id=sid, x=0.5, y=0.5)["ok"])
        self.assertIn(sid, [s["session_id"] for s in self.call("session_list")["result"]["sessions"]])
        self.assertTrue(self.call("session_close", session_id=sid)["ok"])

    def test_security(self):
        st, _ = self.req("POST", "/api/call/device_list", {}, {"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _ = self.req("GET", "/", headers={"Host": "evil.example"})
        self.assertEqual(st, 403)
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/api/call/device_list", "{}", {"Content-Type": "text/plain"})
        self.assertEqual(c.getresponse().status, 415)
        st, _ = self.req("GET", "/api/file?path=" + os.path.abspath(__file__))
        self.assertEqual(st, 404)   # 会话产物目录之外的文件不给读


class TestControlRoom(unittest.TestCase):
    """控制台 = AI 测试的控制室 + 监控室：AI 的每一步实时落盘，监控 / 回放 / 台账 / 需求情报 / 设置都能读到。"""

    @classmethod
    def setUpClass(cls):
        import console
        import mcp_server as M
        from http.server import ThreadingHTTPServer
        cls.M = M
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), console.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.orig = S.Session._make_device
        S.Session._make_device = lambda self: FakeDevice(self.serial)

    @classmethod
    def tearDownClass(cls):
        S.Session._make_device = cls.orig
        cls.srv.shutdown(); cls.srv.server_close()

    def req(self, method, path, body=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"} if body is not None else {})
        r = c.getresponse(); data = r.read(); c.close()
        return r.status, data

    def get(self, path):
        st, data = self.req("GET", path)
        return st, json.loads(data)

    def post(self, path, body):
        st, data = self.req("POST", path, body)
        return st, json.loads(data)

    def ai(self, _tool, **a):
        """模拟 AI 经 MCP 调工具（不经过控制台）。"""
        r = self.M.call_tool(_tool, a)
        return json.loads(r["content"][-1]["text"])

    def ai_err(self, _tool, **a):
        """调工具应当失败：返回错误文本。"""
        r = self.M.call_tool(_tool, a)
        self.assertTrue(r.get("isError"), r)
        return r["content"][-1]["text"]

    def test_ai_session_monitored_and_ledger(self):
        self.M.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "some-agent", "version": "9"}}})
        o = self.ai("session_open", project="demo", serial="devRoom", launch=False, test_account=True)
        sid = o["session_id"]
        self.ai("ui_state", session_id=sid)
        self.ai("qa_record", session_id=sid, title="x", verdict="maybe")              # 失败的调用也要记下来
        r = self.ai("qa_record", session_id=sid, id="tp1", title="入口可见", verdict="fail", feature="sample",
                    expected="第 10 关出现入口", actual="没出现", basis="confirmed:策划甲", steps=["GM 设到第 10 关"])
        self.assertEqual(r["summary"], {"fail": 1})
        self.ai("qa_record", session_id=sid, id="tp2", title="奖励", verdict="pass")
        # 进行中：监控室能看到，且执行者是 MCP 客户端的名字
        st, m = self.get("/api/monitor")
        me = next(x for x in m["sessions"] if x["session_id"] == sid)
        self.assertEqual((me["state"], me["agent"]["name"], me["results"]["fail"]), ("running", "some-agent", 1))
        self.assertIn("some-agent", [a["name"] for a in m["agents"]])
        st, d = self.get(f"/api/session?id={sid}")
        tools = [e["tool"] for e in d["events"]]
        self.assertEqual(tools[:2], ["session_open", "ui_state"])
        bad = next(e for e in d["events"] if e["tool"] == "qa_record")
        self.assertFalse(bad["ok"]); self.assertTrue(bad["error"]["hint"])
        self.assertTrue(d["flow"])                                                    # 桥命令流水边做边写
        st, d2 = self.get(f"/api/session?id={sid}&since={d['events_next']}")
        self.assertEqual(d2["events"], [])                                            # 增量读
        self.ai("session_close", session_id=sid)
        st, d = self.get(f"/api/session?id={sid}")
        self.assertEqual(d["meta"]["state"], "closed")
        self.assertEqual(d["events"][-1]["tool"], "session_close")
        self.assertIn("restored", d["meta"]["close"])
        # 台账
        st, lg = self.get("/api/ledger?project=demo")
        row = next(x for x in lg["rows"] if x["uid"] == f"{sid}/tp1")
        self.assertEqual((row["verdict"], row["issue"]["status"], row["agent"]), ("fail", "open", "some-agent"))
        self.assertGreaterEqual(lg["stats"]["overall"]["counts"]["fail"], 1)
        self.assertIn("demo", [x["key"] for x in lg["stats"]["dims"]["project"]["items"]])
        from urllib.parse import quote
        st, lg2 = self.get("/api/ledger?verdict=fail,mismatch&text=" + quote("入口"))
        self.assertTrue(all(x["verdict"] in ("fail", "mismatch") for x in lg2["rows"]))
        st, r = self.post("/api/ledger/issue", {"uid": f"{sid}/tp1", "status": "filed", "jira": "DEMO-1"})
        self.assertEqual((st, r["status"], r["jira"]), (200, "filed", "DEMO-1"))
        st, r = self.post("/api/ledger/issue", {"uid": f"{sid}/tp1", "status": "nope"})
        self.assertEqual(st, 400)
        st, csv_bytes = self.req("GET", "/api/ledger.csv?project=demo")
        text = csv_bytes.decode("utf-8")
        self.assertTrue(text.startswith("\ufeff")); self.assertIn("入口可见", text); self.assertIn("DEMO-1", text)
        # 需求情报：说明书测试点和台账覆盖对上
        st, it = self.get("/api/intel?project=demo")
        self.assertEqual(st, 200); self.assertIn("totals", it)

    def test_settings_roundtrip(self):
        st, r = self.post("/api/settings", {"values": {"port_base": 80}})
        self.assertEqual(st, 400)
        st, r = self.post("/api/settings", {"values": {"lease_hours": 6, "default_project": "demo"}})
        self.assertEqual(st, 200)
        items = {x["key"]: x for x in r["items"]}
        self.assertEqual((items["lease_hours"]["value"], items["lease_hours"]["source"]), (6.0, "file"))
        self.assertEqual(items["profiles"]["source"], "env")                          # 环境变量优先
        import settings as SET
        self.assertEqual(SET.get("default_project"), "demo")
        self.post("/api/settings", {"values": {"lease_hours": None, "default_project": None}})
        self.assertEqual(SET.get("lease_hours"), 4.0)

    def test_profile_and_feature_edit(self):
        import shutil as sh
        d = os.path.join(TMP, "edit_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            st, r = self.get("/api/profiles")
            path = next(f["path"] for f in r["files"] if f["name"] == "demo")
            st, p = self.get("/api/profile?path=" + path)
            obj = json.loads(p["text"])
            st, r = self.post("/api/profile", {"path": path, "text": json.dumps({**obj, "extends": ["nope-missing"]})})
            self.assertEqual(st, 400)                                                 # extends 解析不了：拒绝保存，原文件不动
            self.assertEqual(json.loads(open(path, encoding="utf-8").read()), obj)
            st, r = self.post("/api/profile", {"path": path, "text": json.dumps({**obj, "allow_write": False})})
            self.assertEqual(st, 200); self.assertTrue(os.path.exists(r["backup"]))
            st, r = self.post("/api/profile", {"path": "/etc/hosts", "text": "{}"})
            self.assertEqual(st, 403)                                                 # 只能改配置目录里的文件
            st, r = self.post("/api/feature", {"project": "demo", "name": "new_one", "text": json.dumps({"title": "新功能"}), "create": True})
            self.assertEqual(st, 200)
            st, f = self.get("/api/feature?project=demo&name=new_one")
            self.assertEqual(json.loads(f["text"])["title"], "新功能")
            st, r = self.post("/api/feature", {"project": "demo", "name": "../evil", "text": "{}", "create": True})
            self.assertEqual(st, 400)
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_version_job_flow(self):
        """策划建版本清单 → QA 选需求 / 用例建任务 → AI 用 qa_job 领取、qa_record 记结论 → 进度、单需求台账、测试报告。"""
        import shutil as sh
        d = os.path.join(TMP, "ver_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            brief = {"title": "商店", "doc": "商店需求", "test_points": [{"id": "shop_open", "title": "商店能打开", "confirmed_by": "策划甲"},
                                                                      {"id": "shop_price", "title": "价格对", "expect": {"from_config": {"table": "shop", "field": "price"}}}]}
            st, _ = self.post("/api/feature", {"project": "demo", "name": "shop", "text": json.dumps(brief), "create": True})
            self.assertEqual(st, 200)
            st, r = self.post("/api/version", {"project": "demo", "version": "1.2.0", "create": True,
                                               "data": {"title": "12 月版本", "status": "testing", "requirements": [{"name": "shop", "jira": "DEMO-1"}, {"name": "xmas"}]}})
            self.assertEqual(st, 200, r)
            st, r = self.post("/api/version", {"project": "demo", "version": "../x", "create": True, "data": {}})
            self.assertEqual(st, 400)
            st, v = self.get("/api/version?project=demo&version=1.2.0")
            reqs = {q["name"]: q for q in v["requirements"]}
            self.assertEqual((reqs["shop"]["brief"], reqs["xmas"]["brief"]), ("base", "missing"))
            self.assertEqual(v["totals"]["test_points"], 2)
            # 这个版本专属的需求情报：覆盖基础说明书
            vb = dict(brief, test_points=brief["test_points"] + [{"id": "shop_xmas_tab", "title": "圣诞页签"}])
            with open(os.path.join(d, "features", "demo", "versions", "1.2.0", "shop.json"), "w", encoding="utf-8") as f:
                json.dump(vb, f, ensure_ascii=False)
            st, v = self.get("/api/version?project=demo&version=1.2.0")
            self.assertEqual(({q["name"]: q for q in v["requirements"]}["shop"]["brief"], v["totals"]["test_points"]), ("version", 3))
            self.assertEqual(len(self.ai("feature_brief", project="demo", name="shop", version="1.2.0")["test_points"]), 3)
            self.assertEqual(len(self.ai("feature_brief", project="demo", name="shop")["test_points"]), 2)
            # 跨版本影响扫描（只给写情报的 AI 用）：本版本 shop 情报用到 shop 表 + 声明改了「圣诞页签」，命中别的需求里引用它们的老用例
            home = {"title": "大厅", "entry": {"value": "大厅 Root/Top/ShopBtn", "source": "code"},
                    "test_points": [{"id": "home_shop_price", "title": "大厅商店气泡价格", "expect": {"from_config": {"table": "shop", "field": "price"}}},
                                    {"id": "home_xmas", "title": "圣诞页签入口"}, {"id": "home_other", "title": "签到"}]}
            st, _ = self.post("/api/feature", {"project": "demo", "name": "home", "text": json.dumps(home), "create": True})
            self.assertEqual(st, 200)
            with open(os.path.join(d, "features", "demo", "versions", "1.2.0", "shop.json"), "w", encoding="utf-8") as f:
                json.dump(dict(vb, touches={"keywords": ["圣诞页签"]}), f, ensure_ascii=False)
            imp = self.ai("feature_list", project="demo", version="1.2.0", impact=True)["impact"]["shop"]
            self.assertEqual({(h["feature"], h["id"]) for h in imp["hits"]}, {("home", "home_shop_price"), ("home", "home_xmas")})
            self.assertNotIn("touches", self.ai("feature_brief", project="demo", name="shop", version="1.2.0")["fields"])
            # QA 选内容建任务
            st, r = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "items": [{"feature": "xmas"}]})
            self.assertEqual(st, 400)                                                   # 没有情报的需求不能测
            body = {"project": "demo", "version": "1.2.0", "items": [{"feature": "shop", "ids": ["shop_open", "shop_price"]}], "test_account": True, "start": True}
            st, r = self.post("/api/jobs", body)
            self.assertEqual(st, 400); self.assertIn("配置表", r["error"])           # 情报没标注按哪版配置表写 → 不能开测
            st, v = self.get("/api/version?project=demo&version=1.2.0")
            self.assertEqual({q["name"]: q["config_basis"]["state"] for q in v["requirements"]}, {"shop": "missing", "xmas": "inherited"})
            self.assertEqual(v["totals"]["config_blocking"], ["shop"])
            self.assertEqual(self.post("/api/version/stamp", {"project": "demo", "version": "1.2.0"})[0], 404)   # 不再有人工标注入口
            import configsync as CS
            self.assertEqual(CS.stamp_basis("demo", "1.2.0", ["shop"], kind="refresh")["stamped"], ["shop"])     # 出情报任务收尾时自动标注
            st, v = self.get("/api/version?project=demo&version=1.2.0")
            self.assertEqual((v["requirements"][0]["config_basis"]["state"], v["totals"]["config_blocking"]), ("ok", []))
            self.assertEqual(v["config"]["content_sha1"], v["requirements"][0]["config_basis"]["basis"]["content_sha1"])
            st, r = self.post("/api/jobs", body)
            self.assertEqual(st, 200, r)
            import jobs as JB
            self.assertEqual(JB.get(r["job"]["id"])["config_basis"]["content_sha1"], v["config"]["content_sha1"])   # 任务记下开测时的配置表
            jid = r["job"]["id"]
            self.assertEqual((r["job"]["status"], r["job"]["items"], r["launched"]), ("queued", 2, False))   # 没配 AI 启动命令：只建任务
            self.assertIn(jid, r["prompt"])
            # AI 领取 → 执行 → 记结论（job_id 自动带上）
            self.M.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "job-agent", "version": "1"}}})
            j = self.ai("qa_job", op="next")
            self.assertEqual((j["id"], j["status"]), (jid, "running"))
            self.assertEqual({tp["id"] for tp in j["groups"][0]["test_points"]}, {"shop_open", "shop_price"})
            self.assertTrue(j["instructions"])
            self.assertEqual(j["groups"][0]["brief"]["doc"], "商店需求")                  # 执行的 AI 拿到该需求完整情报
            self.assertEqual(j["groups"][0]["brief"]["test_point_ids"], ["shop_open", "shop_price", "shop_xmas_tab"])
            self.assertEqual((j["version_info"]["title"], j["rule"]), ("12 月版本", __import__("profile").FEATURE_RULE))
            sid = self.ai("session_open", project="demo", serial="devJob", launch=False, test_account=True)["session_id"]
            r1 = self.ai("qa_record", session_id=sid, title="商店能打开", verdict="pass", id="shop_open", feature="shop")
            self.assertEqual((r1["job_id"], r1["job_progress"]), (jid, "1/2"))
            self.ai("qa_record", session_id=sid, title="价格对", verdict="fail", id="shop_price", feature="shop", expected="99", actual="199",
                    basis="config:shop.price", steps=["打开商店"])
            self.ai("session_close", session_id=sid)
            fin = self.ai("qa_job", op="finish", summary="1 过 1 失败")
            # 有问题没回归闭环：执行完了但不算完成，转「待回归闭环」；版本也不能标「测试完成」
            self.assertEqual((fin["status"], fin["progress"]["done"]), ("waiting", 2))
            self.assertEqual([(x["kind"], x["id"], x["status"]) for x in fin["loose_ends"]], [("issue", "shop_price", "open")])
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual((jd["job"]["status"], jd["loose_ends"][0]["id"]), ("waiting", "shop_price"))
            st, e = self.post("/api/version", {"project": "demo", "version": "1.2.0", "data": {"status": "tested", "requirements": [{"name": "shop"}, {"name": "xmas"}]}})
            self.assertEqual(st, 409, e); self.assertIn("shop_price", e["error"])
            uid = next(x["uid"] for x in jd["issues"] if x["id"] == "shop_price")
            self.post("/api/ledger/issue", {"uid": uid, "status": "filed", "jira": "DEMO-9"})
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual((jd["job"]["status"], jd["loose_ends"][0]["status"]), ("waiting", "filed"))   # 提单了也不算闭环
            import jobs as JM
            self.post("/api/ledger/issue", {"uid": uid, "status": "verified"})                        # 回归通过关闭 → 自动转完成
            self.post("/api/ledger/issue", {"uid": uid, "status": "reopened"})                        # 规则上线前就「已完成」的任务：复核改回
            self.get("/api/job?id=" + jid)
            j0 = JM.get(jid)
            if j0["status"] == "waiting":                                                             # 结算前先手动置成已完成，模拟老任务
                j0["status"] = "done"; JM._save(j0)
            self.assertEqual([x["id"] for x in JM.recheck_done("demo")], [jid])
            self.assertEqual(JM.get(jid)["status"], "waiting")
            self.post("/api/ledger/issue", {"uid": uid, "status": "verified"})
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual((jd["job"]["status"], jd["job"]["claimed"]["agent"], jd["job"]["summary"], jd["loose_ends"]), ("done", "job-agent", "1 过 1 失败", []))
            self.assertTrue(any("回归闭环" in e["what"] for e in jd["job"]["events"]))
            # 任务 ↔ 会话直接关联：领任务后开的会话登记了 job_id；任务页能直接进监控，会话页能回到任务
            self.assertEqual([x["session_id"] for x in jd["sessions"]], [sid])
            self.assertEqual(jd["sessions"][0]["job_id"], jid)
            st, sd = self.get("/api/session?id=" + sid)
            self.assertEqual([x["id"] for x in sd["meta"]["jobs"]], [jid])
            st, jl = self.get("/api/jobs?project=demo")
            self.assertEqual({x["id"]: x.get("sessions") for x in jl["jobs"]}[jid], [sid])
            # 生成情报不重复建：同一需求已有排队 / 执行中的任务 → 返回已有那个；部分重叠只建剩下的
            st, b1 = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "kind": "brief", "items": [{"feature": "xmas"}]})
            st, b2 = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "kind": "brief", "items": [{"feature": "xmas"}]})
            self.assertEqual((st, b2.get("existing"), b2["job"]["id"]), (200, True, b1["job"]["id"]))
            st, b3 = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "kind": "brief", "items": [{"feature": "xmas"}, {"feature": "newf"}]})
            self.assertEqual((b3.get("existing"), b3["job"]["features"]), (None, ["newf"]))
            st, jl = self.get("/api/jobs?project=demo")
            self.assertEqual(sum(1 for x in jl["jobs"] if x["kind"] == "brief" and x["status"] == "queued"), 2)
            for x in (b1, b3):
                self.post("/api/job/cancel", {"id": x["job"]["id"]})
            # 自定义测试：不选用例、自由写目标；AI 自己拆检查项记结论，有问题照样待回归闭环，但不碰基础说明书
            st, r = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "kind": "custom", "items": []})
            self.assertEqual(st, 400)                                                   # 没写目标不行
            st, r = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "kind": "custom", "items": [{"feature": "shop"}],
                                            "note": "性能分析：商店界面平均 FPS ≥ 55", "test_account": True})
            self.assertEqual(st, 200, r)
            cid = r["job"]["id"]
            self.assertIn("性能分析", r["job"]["title"])
            cj = self.ai("qa_job", op="next")
            self.assertEqual((cj["id"], cj["related"]), (cid, ["shop"]))
            self.assertTrue(any("性能分析" in x for x in cj["instructions"]))
            sid2 = self.ai("session_open", project="demo", serial="devJob", launch=False, test_account=True)["session_id"]
            rp = self.ai("qa_record", session_id=sid2, title="商店界面 FPS", verdict="pass", id="perf_shop_fps", feature="custom", actual="平均 58")
            self.assertEqual((rp["job_id"], rp["job_progress"]), (cid, "1/1"))
            self.assertNotIn("base_intel", rp)
            self.ai("qa_record", session_id=sid2, title="商店内存", verdict="fail", id="perf_shop_pss", feature="custom", actual="PSS 1.2G",
                    owner_role="dev", owner_reason="内存超标")
            self.ai("session_close", session_id=sid2)
            fin = self.ai("qa_job", op="finish", summary="FPS 过，内存超")
            self.assertEqual((fin["status"], fin["progress"]["done"], fin["progress"]["total"]), ("waiting", 2, 2))
            st, jd = self.get("/api/job?id=" + cid)
            self.assertEqual({x["id"] for x in jd["issues"]}, {"perf_shop_fps", "perf_shop_pss"})
            self.assertEqual([x["id"] for x in jd["loose_ends"]], ["perf_shop_pss"])
            self.post("/api/ledger/issue", {"uid": next(x["uid"] for x in jd["issues"] if x["id"] == "perf_shop_pss"), "status": "invalid"})
            self.assertEqual(self.get("/api/job?id=" + cid)[1]["job"]["status"], "done")
            # 单个需求在这个版本的台账 / 数据
            st, lg = self.get("/api/ledger?project=demo&feature=shop&test_version=1.2.0")
            self.assertEqual({x["id"] for x in lg["rows"]}, {"shop_open", "shop_price"})
            self.assertTrue(all(x["job_id"] == jid for x in lg["rows"]))
            st, lg = self.get("/api/ledger?project=demo&tp=shop_price&job=" + jid)
            self.assertEqual(lg["count"], 1)
            st, v = self.get("/api/version?project=demo&version=1.2.0")
            self.assertEqual((v["totals"]["tested"], v["totals"]["last"]), (2, {"pass": 1, "fail": 1}))
            # 测试报告：需求 / 用例 / 任务 / 版本
            st, rep = self.get("/api/report?project=demo&version=1.2.0&feature=shop")
            md = rep["markdown"]
            self.assertIn("价格对", md); self.assertIn("shop_xmas_tab", md)           # 未覆盖的用例列出来
            self.assertEqual((rep["covered"], rep["expected"], rep["problems"]), (2, 3, 1))
            st, rep = self.get("/api/report?project=demo&version=1.2.0&feature=shop&tp=shop_open")
            self.assertEqual((rep["covered"], rep["problems"]), (1, 0))
            st, rep = self.get(f"/api/report?project=demo&job={jid}")
            self.assertIn("1 过 1 失败", rep["markdown"])
            st, rep = self.get("/api/report?project=demo&version=1.2.0")
            self.assertIn("xmas", rep["markdown"])                                       # 没有情报的需求列在待确认里
            st, raw = self.req("GET", "/api/report.md?project=demo&version=1.2.0")
            self.assertEqual(st, 200); self.assertTrue(raw.decode("utf-8").startswith("# 测试报告"))
            # 取消：AI 下一次 qa_record 收到停止信号
            st, r = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "items": [{"feature": "shop", "ids": ["shop_xmas_tab"]}]})
            jid2 = r["job"]["id"]
            self.ai("qa_job", op="next", job_id=jid2)
            sid = self.ai("session_open", project="demo", serial="devJob2", launch=False)["session_id"]
            st, r = self.post("/api/job/cancel", {"id": jid2})
            self.assertEqual(r["job"]["status"], "cancelled")
            r2 = self.ai("qa_record", session_id=sid, title="圣诞页签", verdict="observe", id="shop_xmas_tab", feature="shop")
            self.assertEqual(r2["job_status"], "cancelled"); self.assertIn("stop", r2)
            self.ai("session_close", session_id=sid)
            self.M._JOB.clear()
            # 配了 AI 启动命令：点「开始测试」直接拉起 Agent 进程，{prompt} 作为一个参数传进去
            st, r = self.post("/api/jobs", {"project": "demo", "version": "1.2.0", "items": [{"feature": "shop"}]})
            jid3 = r["job"]["id"]
            os.environ["DEVICE_QA_AGENT_COMMAND"] = f'"{sys.executable}" -c "import sys,os;print(\'AGENT\', os.environ[\'DEVICE_QA_JOB\'], sys.argv[1][:40])" {{prompt}}'
            try:
                st, r = self.post("/api/job/launch", {"id": jid3})
                self.assertEqual(st, 200, r)
                pid = r["job"]["runner"]["pid"]
                for _ in range(50):
                    st, jd = self.get("/api/job?id=" + jid3)
                    if f"AGENT {jid3}" in jd["log"]:
                        break
                    time.sleep(0.1)
                self.assertIn(f"AGENT {jid3} 用 device-qa MCP", jd["log"])
                self.assertTrue(pid)
            finally:
                os.environ.pop("DEVICE_QA_AGENT_COMMAND", None)
            self.post("/api/job/cancel", {"id": jid3})
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_version_inherit_refresh_merge(self):
        """没改动的需求沿用最近版本的情报；「按最新代码刷新」任务拿到沿用的底稿；合入基础说明书（整版兜底合入 + 随测试通过逐用例更新）：变了的字段清确认、没变的保留、改写的用例替换 / 取代。"""
        import shutil as sh
        d = os.path.join(TMP, "merge_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            fd = os.path.join(d, "features", "demo")
            os.makedirs(fd, exist_ok=True)
            def w(p, o):
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(o, f, ensure_ascii=False)
            def r(p):
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            w(os.path.join(fd, "shop.json"), {"title": "商店", "doc": "基础", "rule": {"value": "7 天", "source": "requirement", "confirmed_by": "策划甲"},
                                              "reward": {"value": 100, "source": "requirement", "confirmed_by": "策划乙"},
                                              "test_points": [{"id": "shop_open", "title": "能打开", "confirmed_by": "策划甲"}, {"id": "shop_old", "title": "老规则"}]})
            w(os.path.join(fd, "home.json"), {"title": "大厅", "test_points": [{"id": "home_xmas", "title": "圣诞入口"}, {"id": "home_keep", "title": "签到"}]})
            for v, st in (("1.0.0", "released"), ("1.1.0", "testing")):
                self.assertEqual(self.post("/api/version", {"project": "demo", "version": v, "create": True, "data": {"status": st, "requirements": [{"name": "shop"}]}})[0], 200)
            w(os.path.join(fd, "versions", "1.0.0", "shop.json"), {
                "title": "商店", "doc": "1.0.0 改成 5 天", "touches": {"keywords": ["圣诞"]},
                "rule": {"value": "5 天", "source": "requirement"}, "reward": {"value": 100, "source": "requirement"},
                "test_points": [{"id": "shop_open", "title": "能打开"}, {"id": "shop_new", "title": "新规则", "note": "由 shop/shop_old 改写：天数变了"},
                                {"id": "shop_home", "title": "圣诞入口（新）", "note": "由 home/home_xmas 改写"}]})
            # 1.1.0 没写 shop 情报：沿用 1.0.0 的
            st, v = self.get("/api/version?project=demo&version=1.1.0")
            q = v["requirements"][0]
            self.assertEqual((q["brief"], q["brief_from"]), ("inherit", "1.0.0"))
            b = self.ai("feature_brief", project="demo", name="shop", version="1.1.0")
            self.assertEqual((b["source"]["kind"], b["fields"]["rule"]["value"]), ("inherit", "5 天"))
            # 按最新代码刷新：底稿是沿用的那份，写到本版本
            st, jr = self.post("/api/jobs", {"project": "demo", "version": "1.1.0", "kind": "refresh", "items": [{"feature": "shop"}]})
            self.assertEqual(st, 200, jr)
            g = self.ai("qa_job", op="get", job_id=jr["job"]["id"])["groups"][0]
            self.assertTrue(g["source_path"].endswith(os.path.join("versions", "1.0.0", "shop.json")))
            self.assertEqual(g["carried_from"], "1.0.0")
            self.assertTrue(g["write_to"].endswith(os.path.join("versions", "1.1.0", "shop.json")))
            self.post("/api/job/cancel", {"id": jr["job"]["id"]})
            # 生成情报任务：告诉 AI 基础情报写到哪、已有哪些；AI 补出来的基础情报（generated_by_job）在任务详情里列出
            st, jb = self.post("/api/jobs", {"project": "demo", "version": "1.1.0", "kind": "brief", "items": [{"feature": "shop"}, {"feature": "brandnew"}]})
            bj = self.ai("qa_job", op="get", job_id=jb["job"]["id"])
            self.assertEqual(bj["base_dir"], fd)
            self.assertIn("home", [f["name"] for f in bj["base_features"]])
            self.assertEqual({g["feature"]: (g["base"] or {}).get("kind") for g in bj["groups"]}, {"shop": "inherit", "brandnew": None})
            self.assertTrue(any("先补基础情报" in x for x in bj["instructions"]))
            w(os.path.join(fd, "bag.json"), {"title": "背包", "generated_by_job": jb["job"]["id"], "generated_for": "1.1.0", "test_points": [{"id": "bag_open"}]})
            st, jd = self.get("/api/job?id=" + jb["job"]["id"])
            self.assertEqual([(b["name"], b["test_points"]) for b in jd["job"]["generated_bases"]], [("bag", 1)])
            self.assertNotIn("generated_by_job", self.ai("feature_brief", project="demo", name="bag")["fields"])
            self.post("/api/job/cancel", {"id": jb["job"]["id"]})
            # 合入预览
            st, pv = self.get("/api/version/merge?project=demo&version=1.0.0")
            self.assertEqual(st, 200, pv)
            diffs = {(x["what"], x["key"]): x for x in pv["items"][0]["diffs"]}
            self.assertEqual(diffs[("field", "rule")]["confirm"], "原确认作废，需重新确认")
            self.assertNotIn(("field", "reward"), diffs)
            self.assertEqual(diffs[("test_point", "shop_new")]["old_id"], "shop_old")
            self.assertEqual(pv["others"][0]["diffs"][0]["key"], "home_xmas")
            self.assertFalse(os.path.exists(os.path.join(fd, "shop.json.tmp")))
            self.assertEqual(r(os.path.join(fd, "shop.json"))["rule"]["value"], "7 天")      # 预览不写盘
            # 确认合入
            st, res = self.post("/api/version/merge", {"project": "demo", "version": "1.0.0"})
            self.assertEqual((st, res["merged"], res["superseded_in"]), (200, ["shop"], ["home"]))
            base = r(os.path.join(fd, "shop.json"))
            self.assertEqual((base["rule"]["value"], base["rule"].get("confirmed_by")), ("5 天", None))
            self.assertEqual(base["reward"]["confirmed_by"], "策划乙")
            self.assertEqual([t["id"] for t in base["test_points"]], ["shop_open", "shop_new", "shop_home"])
            self.assertEqual(base["test_points"][0]["confirmed_by"], "策划甲")
            self.assertEqual((base["updated_in"], base["doc"], len(base["history"])), ("1.0.0", "基础", 1))
            self.assertNotIn("touches", base)
            self.assertEqual([t["id"] for t in self.ai("feature_brief", project="demo", name="home")["test_points"]], ["home_keep"])
            self.assertEqual(r(os.path.join(fd, "home.json"))["test_points"][0]["superseded_by"], "shop/shop_home")
            # 合入后 1.1.0 沿用基础说明书（已合入到 1.0.0）；编辑版本清单不丢合入记录
            st, v = self.get("/api/version?project=demo&version=1.1.0")
            self.assertEqual((v["requirements"][0]["brief"], v["requirements"][0]["brief_from"]), ("base", "1.0.0"))
            self.post("/api/version", {"project": "demo", "version": "1.0.0", "data": {"status": "released", "requirements": [{"name": "shop"}]}})
            st, v = self.get("/api/version?project=demo&version=1.0.0")
            self.assertTrue(v["version"]["merged_at"])
            # 同一版本可再次合入（幂等：没有新差异）
            st, pv = self.get("/api/version/merge?project=demo&version=1.0.0")
            self.assertEqual(pv["items"][0]["diffs"], [])
            # 随测试更新：AI 记某个用例通过 → 这个用例立即更新进基础说明书；需求的用例全部通过 → 规则字段也更新。不建任务、不用确认
            w(os.path.join(fd, "versions", "1.1.0", "shop.json"), {"title": "商店", "rule": {"value": "3 天", "source": "requirement"},
                                                                   "test_points": [{"id": "shop_open", "title": "能打开（改）"},
                                                                                   {"id": "shop_3d", "title": "3 天规则", "note": "由 shop/shop_new 改写"}]})
            st, bp = self.get("/api/version/base?project=demo&version=1.1.0")
            it = bp["items"][0]
            self.assertEqual(([p["state"] for p in it["test_points"]], it["complete"], bp["totals"]["updated"]), (["pending", "pending"], False, 0))
            self.assertEqual([x["key"] for x in it["field_diffs"]], ["rule"])
            import configsync as CS
            CS.stamp_basis("demo", "1.1.0", ["shop"], kind="refresh")
            st, jt = self.post("/api/jobs", {"project": "demo", "version": "1.1.0", "items": [{"feature": "shop"}], "test_account": True})
            self.assertEqual(st, 200, jt)
            self.ai("qa_job", op="next", job_id=jt["job"]["id"])
            o = self.ai("session_open", project="demo", serial="devBase", launch=False, test_account=True)
            self.assertEqual(o["code"], "version_mismatch"); self.assertIn("1.1.0", o["error"])   # 装的是 1.2.0 的包，测 1.1.0 → 不能开测
            FakeDevice.versions["devBase"] = "1.1.0(45)"
            sid = self.ai("session_open", project="demo", serial="devBase", launch=False, test_account=True)["session_id"]
            o = self.ai("qa_record", session_id=sid, title="能打开", verdict="pass", id="shop_open", feature="shop")
            self.assertIn("已更新进基础说明书", o["base_intel"])
            base = r(os.path.join(fd, "shop.json"))
            tps = {t["id"]: t for t in base["test_points"]}
            self.assertEqual((tps["shop_open"]["title"], tps["shop_open"]["verified_in"], tps["shop_open"]["verified_by"]["job"]), ("能打开（改）", "1.1.0", jt["job"]["id"]))
            self.assertEqual(base["rule"]["value"], "5 天")                                 # 用例没全部通过，规则字段先不动
            o = self.ai("qa_record", session_id=sid, title="3 天规则", verdict="fail", id="shop_3d", feature="shop", expected="3 天", actual="5 天", owner_role="dev")
            self.assertNotIn("base_intel", o)                                               # 没通过不更新
            self.assertNotIn("shop_3d", [t["id"] for t in r(os.path.join(fd, "shop.json"))["test_points"]])
            o = self.ai("qa_record", session_id=sid, title="3 天规则", verdict="pass", id="shop_3d", feature="shop")
            self.assertIn("规则字段也已更新", o["base_intel"])
            base = r(os.path.join(fd, "shop.json"))
            self.assertEqual((base["rule"]["value"], base["updated_in"]), ("3 天", "1.1.0"))
            self.assertIn("shop_3d", [t["id"] for t in base["test_points"]])
            self.assertNotIn("shop_new", [t["id"] for t in base["test_points"]])             # 改写的老用例被替换
            self.assertEqual((base["history"][-1]["by"], base["history"][-1]["test_points"], base["history"][-1]["fields"]),
                             ("测试通过自动更新", ["shop_3d", "shop_open"], ["rule"]))
            st, bp = self.get("/api/version/base?project=demo&version=1.1.0")
            it = bp["items"][0]
            self.assertEqual((it["complete"], it["fields_merged"], bp["totals"]["updated"]), (True, True, 2))
            # 通过后本版本情报又改了：标「待重测」
            w(os.path.join(fd, "versions", "1.1.0", "shop.json"), {"title": "商店", "rule": {"value": "3 天", "source": "requirement"},
                                                                   "test_points": [{"id": "shop_open", "title": "能打开（再改）"},
                                                                                   {"id": "shop_3d", "title": "3 天规则", "note": "由 shop/shop_new 改写"}]})
            st, bp = self.get("/api/version/base?project=demo&version=1.1.0")
            self.assertEqual([p["state"] for p in bp["items"][0]["test_points"]], ["stale", "updated"])
            # 只有探索用例的需求：观察结果与情报一致（matches_intel）也算核对，全部核对完规则字段合入；不写确认人
            self.post("/api/version", {"project": "demo", "version": "1.1.0", "data": {"status": "testing", "requirements": [{"name": "shop"}, {"name": "garden"}]}})
            w(os.path.join(fd, "garden.json"), {"title": "花园", "rule": {"value": "每天浇水 1 次", "source": "code"},
                                                "test_points": [{"id": "gd_water", "title": "浇水"}]})
            w(os.path.join(fd, "versions", "1.1.0", "garden.json"), {"title": "花园", "rule": {"value": "每天浇水 3 次", "source": "code"},
                                                                     "test_points": [{"id": "gd_water", "title": "浇水 3 次"}, {"id": "gd_grow", "title": "长大"}]})
            CS.stamp_basis("demo", "1.1.0", ["garden"], kind="refresh")
            st, jg = self.post("/api/jobs", {"project": "demo", "version": "1.1.0", "items": [{"feature": "garden"}], "test_account": True})
            self.assertEqual(st, 200, jg)
            gid = jg["job"]["id"]
            o = self.ai("qa_record", session_id=sid, title="浇水", verdict="pass", id="gd_water", feature="garden", job_id=gid, matches_intel=True)
            self.assertEqual(o.get("code"), "bad_args", o)                                     # matches_intel 只用于 observe
            o = self.ai("qa_record", session_id=sid, title="浇水", verdict="observe", id="gd_water", feature="garden", job_id=gid)
            self.assertNotIn("base_intel", o)                                               # 只是观察、没说对得上：不更新
            o = self.ai("qa_record", session_id=sid, title="浇水", verdict="observe", id="gd_water", feature="garden", job_id=gid, matches_intel=True)
            self.assertIn("观察核对", o["base_intel"])
            self.assertEqual(r(os.path.join(fd, "garden.json"))["rule"]["value"], "每天浇水 1 次")
            o = self.ai("qa_record", session_id=sid, title="长大", verdict="observe", id="gd_grow", feature="garden", job_id=gid, matches_intel=True)
            self.assertIn("规则字段也已更新", o["base_intel"])
            g = r(os.path.join(fd, "garden.json"))
            self.assertEqual((g["rule"]["value"], g["rule"].get("confirmed_by"), g["updated_in"]), ("每天浇水 3 次", None, "1.1.0"))
            self.assertEqual({t["id"]: t["verified_by"]["verdict"] for t in g["test_points"]}, {"gd_water": "observe", "gd_grow": "observe"})
            self.assertEqual(g["history"][-1]["by"], "观察与情报一致自动更新")
            self.assertEqual(self.ai("feature_brief", project="demo", name="garden")["fields"]["rule"]["basis"], "unconfirmed")   # 判据级别不变
            st, bp = self.get("/api/version/base?project=demo&version=1.1.0")
            gi = next(i for i in bp["items"] if i["name"] == "garden")
            self.assertEqual((gi["complete"], [p["verified_by"]["verdict"] for p in gi["test_points"]]), (True, ["observe", "observe"]))
            self.post("/api/job/cancel", {"id": gid})
            self.ai("session_close", session_id=sid)
            self.ai("qa_job", op="finish", job_id=jt["job"]["id"], summary="ok")
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_confirm_job_ai_writeback(self):
        """让 AI 回写策划答复：建 confirm 任务（带粘贴的答复）→ AI 领取拿到清单 + 答复 → qa_job(op=confirm_apply) 回写（必须有答复人）→ 收尾。"""
        import shutil as sh
        d = os.path.join(TMP, "confirm_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            vd = os.path.join(d, "features", "demo", "versions", "7.7.0")
            os.makedirs(vd, exist_ok=True)
            with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
                json.dump({"version": "7.7.0", "status": "testing", "requirements": [{"name": "cfj", "title": "丙", "owner": "策划 王五"}]}, f, ensure_ascii=False)
            with open(os.path.join(vd, "cfj.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "cfj", "title": "丙", "rules": {"value": "每天 2 次", "source": "requirement"},
                           "inconsistencies": [{"item": "窗口时长", "requirement": "30 分钟", "code": "60 分钟", "kind": "conflict"}]}, f, ensure_ascii=False)
            st, r = self.post("/api/jobs", {"project": "demo", "kind": "confirm"})
            self.assertEqual(st, 400, r)                                                    # 要指定版本
            note = "王五：规则没问题；窗口时长以代码为准，60 分钟是新需求"
            st, r = self.post("/api/jobs", {"project": "demo", "version": "7.7.0", "kind": "confirm", "note": note})
            self.assertEqual(st, 200, r)
            jid = r["job"]["id"]
            self.assertIn("confirm_apply", r["prompt"])
            st, again = self.post("/api/jobs", {"project": "demo", "version": "7.7.0", "kind": "confirm", "note": "x"})
            self.assertTrue(again.get("existing"))                                          # 同版本只留一个进行中的回写任务
            g = self.ai("qa_job", op="next", job_id=jid)
            self.assertEqual(g["pasted_replies"], note)
            self.assertEqual([x["code"] for x in g["confirm"]["requirements"][0]["items"]], ["Q1", "Q2"])
            self.assertTrue(any("红线" in x for x in g["instructions"]))
            o = self.ai("qa_job", op="confirm_apply", answers=[{"code": "Q1", "action": "confirm"}])
            self.assertEqual(o.get("code"), "bad_args")                                     # 没有答复人不回写
            o = self.ai("qa_job", op="confirm_apply", answers=[
                {"code": "Q1", "action": "confirm", "by": "王五", "quote": "规则没问题"},
                {"code": "Q2", "action": "choose", "choice": "code", "by": "王五", "note": "60 分钟是新需求", "quote": "窗口时长以代码为准，60 分钟是新需求"}])
            self.assertEqual([x["code"] for x in o["applied"]], ["Q1", "Q2"])
            with open(os.path.join(vd, "cfj.json"), encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual((raw["rules"]["confirmed_by"], raw["rules"]["confirm_quote"]), ("王五", "规则没问题"))
            self.assertEqual(raw["inconsistencies"][0]["resolution"]["choice"], "code")
            self.assertEqual(self.ai("qa_job", op="confirm_list", job_id=jid)["total"], 0)
            self.assertEqual(self.ai("qa_job", op="confirm_list", project="demo", version="7.7.0")["total"], 0)
            self.assertEqual(self.ai("qa_job", op="finish", job_id=jid, summary="回写 Q1、Q2")["status"], "done")
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_draft_port_finalize_gate(self):
        """收集阶段出草稿：原作核实算已解决、用例跟随字段 / 定夺升级；草稿也能开测（挂在待确认项上的用例标 pending_on）；待确认清零才能定稿。"""
        import shutil as sh
        import profile as P
        d = os.path.join(TMP, "finalize_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            vd = os.path.join(d, "features", "demo", "versions", "8.8.0")
            os.makedirs(vd, exist_ok=True)
            with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
                json.dump({"version": "8.8.0", "status": "testing", "requirements": [{"name": "fz", "title": "移植礼包", "owner": "策划 王五"}]}, f, ensure_ascii=False)
            brief = {"name": "fz", "title": "移植礼包", "stage": "draft",
                     "rules": {"value": "每天 2 次", "source": "requirement"},
                     "cooldown": {"value": 30, "source": "port", "ref": "foodflow1 Assets/Gift.cs:42"},
                     "inconsistencies": [{"item": "窗口时长", "requirement": "30 分钟", "code": "60 分钟", "kind": "conflict"}],
                     "test_points": [{"id": "fz_rules", "title": "次数", "expect": {"from_field": "rules"}},
                                     {"id": "fz_cd", "title": "冷却", "expect": {"from_port": {"ref": "foodflow1 Assets/Gift.cs:42"}}},
                                     {"id": "fz_win", "title": "窗口", "expect": {"from_resolution": "窗口时长"}}]}
            with open(os.path.join(vd, "fz.json"), "w", encoding="utf-8") as f:
                json.dump(brief, f, ensure_ascii=False)
            b = P.load_feature("demo", "fz", "8.8.0")
            self.assertEqual((b["stage"], b["port"], b["unconfirmed"], P.open_items(b)), ("draft", ["cooldown"], ["rules"], 2))   # 原作核实不算待确认
            self.assertEqual([t["basis"] for t in b["test_points"]], ["explore", "port", "explore"])
            st, r = self.post("/api/jobs", {"project": "demo", "version": "8.8.0", "kind": "test", "items": [{"feature": "fz"}]})
            self.assertEqual(st, 400); self.assertIn("配置表", r["error"])                  # 只剩配置表门禁，草稿本身不挡
            st, r = self.post("/api/jobs", {"project": "demo", "version": "8.8.0", "kind": "finalize", "items": [{"feature": "fz"}]})
            self.assertEqual(st, 400); self.assertIn("待确认", r["error"])                  # 没清零不能定稿
            import configsync as CS
            CS.stamp_basis("demo", "8.8.0", ["fz"], kind="refresh")
            st, r = self.post("/api/jobs", {"project": "demo", "version": "8.8.0", "kind": "test", "items": [{"feature": "fz"}]})
            self.assertEqual(st, 200, r)                                                    # 草稿也能开测
            g = self.ai("qa_job", op="get", job_id=r["job"]["id"])
            po = {t["id"]: t.get("pending_on") for t in g["groups"][0]["test_points"]}     # 挂在待确认项上的用例标出来，其余照常判
            self.assertEqual(po, {"fz_rules": {"type": "field", "key": "rules"}, "fz_cd": None, "fz_win": {"type": "conflict", "item": "窗口时长"}})
            self.assertTrue(any("pending_on" in x for x in g["instructions"]))
            self.post("/api/job/cancel", {"id": r["job"]["id"]})
            import confirm as CF
            CF.apply("demo", "8.8.0", [{"code": "Q1", "action": "confirm", "by": "王五"},
                                       {"code": "Q2", "action": "choose", "choice": "code", "by": "王五"}])
            b = P.load_feature("demo", "fz", "8.8.0")
            self.assertEqual(P.open_items(b), 0)
            self.assertEqual([t["basis"] for t in b["test_points"]], ["confirmed", "port", "confirmed"])   # 用例跟着确认 / 定夺升级
            import jobs as J
            self.assertEqual(J.finalize_needs(b), [])                                      # 只确认了原值、定夺以代码为准且有用例引用：不用改写
            st, v = self.get("/api/version?project=demo&version=8.8.0")              # 待确认清零：打开版本页就自动定稿，不用人点
            self.assertEqual(st, 200, v)
            b = P.load_feature("demo", "fz", "8.8.0")
            self.assertEqual(b["stage"], "final"); self.assertIn("自动定稿", P._read_json(b["path"])["finalized_by"])
            self.assertEqual([x for x in J.list_jobs("demo", "8.8.0") if x["kind"] == "finalize"], [])   # 直接标定稿，不建 AI 任务
            raw = P._read_json(b["path"])                                                  # 策划改过值：要 AI 改写用例，才建定稿任务
            raw.update(stage="draft"); raw["rules"]["previous_value"] = "每天 1 次"
            with open(b["path"], "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False)
            st, v = self.get("/api/version?project=demo&version=8.8.0")
            fin = [x for x in J.list_jobs("demo", "8.8.0") if x["kind"] == "finalize"]
            self.assertEqual(fin[0]["items"][0]["rewrite"], ["字段 rules 策划改过值"])
            self.assertEqual([(x["status"], x["items"][0]["feature"]) for x in fin], [("queued", "fz")])
            self.assertIsNone(J.auto_finalize("demo", "8.8.0"))                            # 已有进行中的不重复建
            st, r = self.post("/api/jobs", {"project": "demo", "version": "8.8.0", "kind": "finalize", "items": [{"feature": "fz"}]})
            self.assertEqual((st, r.get("existing"), r["job"]["id"]), (200, True, fin[0]["id"]))
            g = self.ai("qa_job", op="next", job_id=fin[0]["id"])
            self.assertTrue(g["groups"][0]["write_to"].endswith(os.path.join("8.8.0", "fz.json")))
            self.assertTrue(any("stage='final'" in x for x in g["instructions"]))
            self.ai("qa_job", op="finish", job_id=fin[0]["id"], summary="x", status="failed")
            self.assertIsNone(J.auto_finalize("demo", "8.8.0"))                            # 失败后情报没改过：不自动重试，留给人「重新定稿」
            st, r = self.post("/api/jobs", {"project": "demo", "version": "8.8.0", "kind": "finalize", "items": [{"feature": "fz"}]})
            self.assertEqual(st, 200, r); self.assertFalse(r.get("existing"))
            self.post("/api/job/cancel", {"id": r["job"]["id"]})
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_confirm_job_finalizes_in_place(self):
        """回写任务里策划改了值、待确认清零：confirm_apply 返回 finalize_todo，由同一个 AI 接着定稿，不另建定稿任务；没改完的收尾时才兜底建任务。"""
        import shutil as sh
        import profile as P
        import jobs as J
        d = os.path.join(TMP, "confirm_finalize_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            vd = os.path.join(d, "features", "demo", "versions", "7.8.0")
            os.makedirs(vd, exist_ok=True)
            with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
                json.dump({"version": "7.8.0", "status": "testing",
                           "requirements": [{"name": "cfa", "title": "甲", "owner": "策划 王五"}, {"name": "cfb", "title": "乙", "owner": "策划 王五"}]}, f, ensure_ascii=False)
            for n in ("cfa", "cfb"):
                with open(os.path.join(vd, n + ".json"), "w", encoding="utf-8") as f:
                    json.dump({"name": n, "title": n, "stage": "draft", "rules": {"value": "每天 2 次", "source": "requirement"},
                               "test_points": [{"id": n + "_r", "title": "次数", "expect": {"from_field": "rules"}}]}, f, ensure_ascii=False)
            st, r = self.post("/api/jobs", {"project": "demo", "version": "7.8.0", "kind": "confirm", "note": "王五：甲改成每天 3 次；乙改成每天 5 次"})
            jid = r["job"]["id"]
            g = self.ai("qa_job", op="next", job_id=jid)
            self.assertEqual(g["finalize_todo"], [])
            self.assertTrue(any("finalize_todo" in x for x in g["instructions"]))
            o = self.ai("qa_job", op="confirm_apply", answers=[
                {"code": "Q1", "action": "change", "value": "每天 3 次", "by": "王五"},
                {"code": "Q2", "action": "change", "value": "每天 5 次", "by": "王五"}])
            self.assertEqual(len(o["applied"]), 2)
            todo = {x["feature"]: x for x in o["finalize_todo"]}
            self.assertEqual(sorted(todo), ["cfa", "cfb"])
            self.assertEqual(todo["cfa"]["rewrite"], ["字段 rules 策划改过值"])
            self.assertTrue(todo["cfa"]["write_to"].endswith(os.path.join("7.8.0", "cfa.json")))
            self.assertEqual([x for x in J.list_jobs("demo", "7.8.0") if x["kind"] == "finalize"], [])   # 回写当时不建定稿任务
            raw = P._read_json(todo["cfa"]["write_to"])                                        # AI 就地定稿了甲，乙没改完
            raw.update(stage="final", finalized="2026-12-10")
            with open(todo["cfa"]["write_to"], "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False)
            self.assertEqual([x["feature"] for x in J.finalize_todo("demo", "7.8.0")], ["cfb"])
            self.assertEqual(self.ai("qa_job", op="finish", job_id=jid, summary="x")["status"], "done")
            fin = [x for x in J.list_jobs("demo", "7.8.0") if x["kind"] == "finalize"]
            self.assertEqual([[it["feature"] for it in x["items"]] for x in fin], [["cfb"]])   # 只给没改完的兜底建任务
            self.assertEqual(P.load_feature("demo", "cfa", "7.8.0")["stage"], "final")
            for x in fin:
                self.post("/api/job/cancel", {"id": x["id"]})
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_finalize_needs(self):
        """自动定稿判据：以代码 / 配置为准的定夺、没用例引用的「其他」定夺不用改写；改过值、以需求为准、被引用的「其他」定夺要 AI 改写。"""
        import jobs as J
        p = os.path.join(TMP, "finalize_needs.json")
        def needs(raw):
            with open(p, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False)
            return J.finalize_needs({"path": p})
        c = lambda item, choice: {"kind": "conflict", "item": item, "resolution": {"choice": choice, "by": "x"}}
        tp = lambda item: {"id": "t", "expect": {"from_resolution": item}}
        self.assertEqual(needs({"inconsistencies": [c("A", "config"), c("B", "code"), c("C", "other")],
                                "test_points": [{"id": "t", "expect": {"from_config": {"table": "x"}}}]}), [])
        self.assertEqual(len(needs({"inconsistencies": [c("A", "requirement")]})), 1)
        self.assertEqual(len(needs({"inconsistencies": [c("C", "other")], "test_points": [tp("C")]})), 1)
        self.assertEqual(needs({"rules": {"value": 1, "previous_value": 2}}), ["字段 rules 策划改过值"])

    def test_less_confirm_dryrun_manual(self):
        """确认减负 + 干跑校准：不一致默认结论不阻塞可否决；确认沿用上一版；钱和奖励对照表一次签；缺能力的用例进人工清单；干跑结果写回用例。"""
        import shutil as sh
        import profile as P
        import confirm as CF
        import jobs as J
        d = os.path.join(TMP, "lessconfirm_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            def write(ver, name, obj):
                vd = os.path.join(d, "features", "demo", "versions", ver)
                os.makedirs(vd, exist_ok=True)
                with open(os.path.join(vd, name + ".json"), "w", encoding="utf-8") as f:
                    json.dump(obj, f, ensure_ascii=False, indent=2)
                return os.path.join(vd, name + ".json")
            money = {"reason": "价格口径", "owner": "planner", "kind": "money"}
            for ver in ("9.1.0", "9.2.0"):
                write(ver, "version", {"version": ver, "status": "testing", "requirements": [{"name": "gift", "title": "礼包", "owner": "策划 王五"}]})
            write("9.1.0", "gift", {"name": "gift", "title": "礼包",
                                    "price": {"value": "6.99 美元", "source": "impl", "ref": "Gift.cs:10", "review": money, "confirmed_by": "王五", "confirmed_at": "2026-12-01"},
                                    "inconsistencies": [{"item": "冷却", "requirement": "30 秒", "code": "60 秒", "kind": "conflict",
                                                         "resolution": {"choice": "code", "by": "王五", "at": "2026-12-01"}}],
                                    "test_points": [{"id": "g_old", "title": "老用例", "expect": {"value": "入口可见"}, "confirmed_by": "王五"}]})
            p92 = write("9.2.0", "gift", {
                "name": "gift", "title": "礼包", "stage": "draft",
                "price": {"value": "6.99 美元", "source": "impl", "ref": "Gift.cs:12", "review": money},
                "rewards": {"value": "金币 1000", "source": "impl", "ref": "Gift.cs:30", "review": {**money, "reason": "奖励口径"}},
                "inconsistencies": [{"item": "冷却", "requirement": "30 秒", "code": "60 秒", "kind": "conflict"},
                                    {"item": "窗口时长", "requirement": "30 分钟", "code": "60 分钟", "kind": "conflict",
                                     "default": {"choice": "code", "why": "工单已关闭，文档没回填"}},
                                    {"item": "上限", "requirement": "3 次", "code": "5 次", "kind": "conflict", "default": "code", "hold": True}],
                "test_points": [{"id": "g_old", "title": "老用例", "expect": {"value": "入口可见"}},
                                {"id": "g_win", "title": "窗口", "expect": {"from_resolution": "窗口时长"}},
                                {"id": "g_cap", "title": "上限", "expect": {"from_resolution": "上限"}},
                                {"id": "g_price", "title": "价格显示", "expect": {"from_field": "price"}},
                                {"id": "g_pay", "title": "支付到账", "expect": {"from_impl": {"ref": "Gift.cs:40"}}, "needs": ["iap"]},
                                {"id": "g_kill", "title": "杀进程后进度保留", "expect": {"from_impl": {"ref": "Gift.cs:50"}}, "needs": ["kill_process"]}]})
            b = P.load_feature("demo", "gift", "9.2.0")
            c = b["inconsistency_counts"]
            self.assertEqual((c["defaulted"], c["conflict"], c["blocking"]), (1, 2, 2))            # 默认结论不阻塞；标了 hold 的照常阻塞
            basis = {t["id"]: t["basis"] for t in b["test_points"]}
            self.assertEqual((basis["g_win"], basis["g_cap"]), ("impl", "explore"))                # 默认结论取代码一方 → 实现基线
            it = CF.items("demo", "9.2.0")
            self.assertEqual((it["total"], it["optional"]), (4, 1))                                # price、rewards、冷却、上限；窗口时长只知会
            txt = CF.text("demo", "9.2.0")
            self.assertIn("不用回复", txt["text"]); self.assertEqual((txt["count"], txt["optional"]), (4, 1))
            # 沿用上一版：price 写法没变、冷却三方说法没变、老用例没变 → 带过来；rewards 是新的不动
            self.assertEqual(len(self.get("/api/confirm/inherit?project=demo&version=9.2.0")[1]["inherited"]), 3)   # 预览不写文件
            self.assertEqual(CF.items("demo", "9.2.0")["total"], 4)
            st, r = self.post("/api/confirm/inherit", {"project": "demo", "version": "9.2.0"})
            self.assertEqual(sorted((x["type"], x["key"], x["from"]) for x in r["inherited"]),
                             [("conflict", "冷却", "9.1.0"), ("field", "price", "9.1.0"), ("point", "g_old", "9.1.0")])
            with open(p92, encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual((raw["price"]["confirmed_by"], raw["price"]["confirmed_from"], raw["price"]["ref"]), ("王五", "9.1.0", "Gift.cs:12"))
            self.assertEqual(raw["inconsistencies"][0]["resolution"]["from"], "9.1.0")
            self.assertEqual(CF.items("demo", "9.2.0")["total"], 2)
            # 钱和奖励对照表：只剩 rewards（本版新增），一次签字
            st, ms = self.get("/api/confirm/money?project=demo&version=9.2.0")
            self.assertEqual([(x["key"], x["state"]) for x in ms["rows"]], [("rewards", "new")])
            self.assertEqual(self.post("/api/confirm/money/sign", {"project": "demo", "version": "9.2.0"})[0], 400)   # 没写确认人不签
            st, r = self.post("/api/confirm/money/sign", {"project": "demo", "version": "9.2.0", "by": "王五"})
            self.assertEqual(len(r["applied"]), 1)
            self.assertEqual(CF.items("demo", "9.2.0")["total"], 1)
            # 默认结论可以否决：照常定夺
            code = next(x["code"] for q in CF.items("demo", "9.2.0")["requirements"] for x in q["items"] if x.get("optional"))
            r = CF.apply("demo", "9.2.0", [{"code": code, "action": "choose", "choice": "requirement", "by": "王五"}])
            self.assertEqual(len(r["applied"]), 1)
            self.assertEqual(CF.items("demo", "9.2.0")["optional"], 0)
            self.assertEqual({t["id"]: t["basis"] for t in P.load_feature("demo", "gift", "9.2.0")["test_points"]}["g_win"], "confirmed")
            # 人工清单：缺沙盒支付的用例建任务时就标出来；局域网直连再加上杀进程的
            import configsync as CS
            CS.stamp_basis("demo", "9.2.0", [r["name"] for r in P.load_version("demo", "9.2.0")["requirements"]], kind="refresh")
            st, r = self.post("/api/jobs", {"project": "demo", "version": "9.2.0", "kind": "test", "items": [{"feature": "gift"}]})
            self.assertEqual(st, 200, r)
            jid = r["job"]["id"]
            self.assertEqual([x["id"] for x in J.get(jid)["items"] if x.get("manual")], ["g_pay"])
            g = self.ai("qa_job", op="get", job_id=jid)
            self.assertEqual([x["id"] for x in g["manual_list"]], ["g_pay"])
            self.assertTrue(next(t for t in g["groups"][0]["test_points"] if t["id"] == "g_pay")["manual"])
            self.assertEqual(sorted(x["id"] for x in J.set_conn(jid, "lan")["items"] if x.get("manual")), ["g_kill", "g_pay"])
            self.post("/api/job/cancel", {"id": jid})
            st, v = self.get("/api/version?project=demo&version=9.2.0")
            q = v["requirements"][0]
            self.assertEqual((q["manual"], v["totals"]["manual"], q["dryrun"]["never"]), (1, 1, 6))
            # 项目声明了假支付 GM：不再转人工，用法给到测试 AI
            pp = os.path.join(d, "demo.json")
            with open(pp, encoding="utf-8") as f:
                prof = json.load(f)
            prof["capabilities"] = {"iap": {"how": "GM [支付, FakePay]"}}
            with open(pp, "w", encoding="utf-8") as f:
                json.dump(prof, f, ensure_ascii=False)
            st, r = self.post("/api/jobs", {"project": "demo", "version": "9.2.0", "kind": "dryrun", "items": [{"feature": "gift"}]})
            self.assertEqual(st, 200, r)
            jid = r["job"]["id"]
            self.assertIn("dryrun_apply", r["prompt"])
            g = self.ai("qa_job", op="next", job_id=jid)
            self.assertEqual(g["manual_list"], [])
            self.assertEqual(next(t for t in g["groups"][0]["test_points"] if t["id"] == "g_pay")["needs_how"], {"iap": "GM [支付, FakePay]"})
            self.assertTrue(any("不判对错" in x for x in g["instructions"]))
            o = self.ai("qa_job", op="dryrun_apply", results=[
                {"feature": "gift", "id": "g_win", "ok": True, "fixed": ["入口节点路径改成 Hall/TopRight/Gift"]},
                {"feature": "gift", "id": "g_kill", "ok": False, "issues": ["探针 gift_progress 读不出"], "needs": ["second_device"]},
                {"feature": "gift", "id": "nope", "ok": True}])
            self.assertEqual((len(o["applied"]), len(o["skipped"]), o["progress"]), (2, 1, "2/6"))
            with open(p92, encoding="utf-8") as f:
                raw = json.load(f)
            tp = {t["id"]: t for t in raw["test_points"]}
            self.assertEqual((tp["g_win"]["dryrun"]["ok"], tp["g_win"]["dryrun"]["job"]), (True, jid))
            self.assertEqual(tp["g_kill"]["needs"], ["kill_process", "second_device"])
            self.assertEqual(self.ai("qa_job", op="finish", job_id=jid, summary="x")["status"], "done")
            st, v = self.get("/api/version?project=demo&version=9.2.0")
            dr = v["requirements"][0]["dryrun"]
            self.assertEqual((dr["ok"], dr["failed"], dr["never"]), (1, 1, 4))
            st, cp = self.get("/api/caps?project=demo")
            self.assertTrue(next(c for c in cp["by_conn"][1]["caps"] if c["name"] == "iap")["ok"])
            lan = next(x for x in cp["by_conn"] if x["conn"] == "lan")["caps"]
            self.assertFalse(next(c for c in lan if c["name"] == "kill_process")["ok"])
            off = {x["conn"]: next(c for c in x["caps"] if c["name"] == "offline")["ok"] for x in cp["by_conn"]}
            self.assertEqual(off, {"adb": True, "wadb": False, "lan": False, "ios": False})          # 断网是工具自带能力，但只有 USB 连接具备
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_manual_point_recorded_as_skip(self):
        """人工清单里的用例：AI 记 skip / blocked 都归成「转人工」，不算环境阻塞、不要归属岗位。"""
        import shutil as sh
        d = os.path.join(TMP, "manual_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            vd = os.path.join(d, "features", "demo", "versions", "9.3.0")
            os.makedirs(vd, exist_ok=True)
            with open(os.path.join(vd, "version.json"), "w", encoding="utf-8") as f:
                json.dump({"version": "9.3.0", "status": "testing", "requirements": [{"name": "mp", "title": "支付"}]}, f, ensure_ascii=False)
            with open(os.path.join(vd, "mp.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "mp", "title": "支付", "test_points": [
                    {"id": "mp_pay", "title": "到账", "expect": {"from_impl": {"ref": "Pay.cs:1"}}, "needs": ["iap:沙盒账号"]},
                    {"id": "mp_off", "title": "断网提示", "expect": {"from_impl": {"ref": "Pay.cs:2"}}, "needs": ["offline"]},
                    {"id": "mp_entry", "title": "入口", "expect": {"from_impl": {"ref": "Pay.cs:3"}}},
                    {"id": "mp_play", "title": "打一局后返利", "expect": {"from_impl": {"ref": "Pay.cs:4"}}}]}, f, ensure_ascii=False)
            import configsync as CS
            CS.stamp_basis("demo", "9.3.0", [r["name"] for r in __import__("profile").load_version("demo", "9.3.0")["requirements"]], kind="refresh")
            st, r = self.post("/api/jobs", {"project": "demo", "version": "9.3.0", "kind": "test", "items": [{"feature": "mp"}]})
            self.assertEqual(st, 200, r)
            jid = r["job"]["id"]
            self.ai("qa_job", op="next", job_id=jid)
            FakeDevice.versions["devManual"] = "9.3.0"
            o = self.ai("session_open", project="demo", serial="devManual", launch=False, test_account=True)
            r = self.ai("qa_record", session_id=o["session_id"], id="mp_pay", feature="mp", title="到账", verdict="blocked", note="转人工")
            self.assertIn("人工清单", r["manual"])
            row = next(x for x in __import__("record").ledger() if x.get("job_id") == jid)
            self.assertEqual((row["verdict"], row["manual_needs"]), ("skip", ["内购支付（沙盒）（沙盒账号）"]))
            self.assertIn("内购支付", row["note"])
            # 断网是工具自带能力（USB 连接）：断网类用例不转人工；qa_network 断网 / 恢复，关会话兜底恢复
            import jobs as J
            import profile as P
            its = {it["id"]: it for it in J.get(jid)["items"]}
            self.assertNotIn("manual", its["mp_off"])
            sid = o["session_id"]
            self.assertFalse(self.ai("qa_network", session_id=sid, op="status")["offline"])
            self.assertTrue(self.ai("qa_network", session_id=sid, op="offline")["offline"])
            self.assertEqual(FakeDevice.net["devManual"], {"wifi": False, "data": False})
            self.assertEqual(self.ai("qa_network", session_id=sid, op="online")["state"], {"wifi": True, "data": False})   # 恢复到断网前：移动数据本来就关着
            self.ai("qa_network", session_id=sid, op="offline")
            # 正式测试自校准：测出结论 → 标走得通并记下修过什么；缺能力的受阻 → 写进 needs、归人工清单
            r = self.ai("qa_record", session_id=sid, id="mp_entry", feature="mp", title="入口", verdict="pass", fixed=["入口节点改为 Shop/PayBtn"])
            self.assertIn("intel_fixed", r)
            r = self.ai("qa_record", session_id=sid, id="mp_play", feature="mp", title="打一局后返利", verdict="blocked", needs=["real_play:打完一局"])
            self.assertIn("人工清单", r["manual"])
            r = self.ai("qa_record", session_id=sid, id="mp_off", feature="mp", title="断网提示", verdict="blocked", note="节点找不到")
            self.assertIn("自校准", r["hint"])
            tps = {t["id"]: t for t in P.load_feature("demo", "mp", "9.3.0")["test_points"]}
            self.assertEqual((tps["mp_entry"]["dryrun"]["ok"], tps["mp_entry"]["dryrun"]["fixed"]), (True, ["入口节点改为 Shop/PayBtn"]))
            self.assertEqual((tps["mp_play"]["needs"], tps["mp_play"]["dryrun"].get("manual"), "ok" in tps["mp_play"]["dryrun"]), (["real_play:打完一局"], True, False))   # 缺能力转人工 ≠ 走不通
            import dryrun as DR
            sm = DR.summary(P.load_feature("demo", "mp", "9.3.0"))
            self.assertEqual((sm["ok"], sm["failed"], sm["manual"]), (1, 1, 2))   # mp_pay（开测前就转人工）、mp_play（测时发现缺能力）
            self.assertEqual(tps["mp_off"]["dryrun"]["issues"], ["节点找不到"])
            rows = {x["id"]: x for x in __import__("record").ledger() if x.get("job_id") == jid}
            self.assertEqual((rows["mp_play"]["verdict"], rows["mp_play"]["manual_needs"]), ("skip", ["真实对局 / 人工时序（打完一局）"]))
            res = self.ai("session_close", session_id=sid)
            self.assertIn("恢复网络（WiFi / 移动数据）", res["restored"])
            self.assertEqual(FakeDevice.net["devManual"], {"wifi": True, "data": False})
            self.ai("qa_job", op="finish", job_id=jid, summary="x")
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES

    def test_change_notes(self):
        """变更情报：格式校验（人说的话要留名字和原话）、按版本取、用 git 记录查漏。"""
        import subprocess as sp
        import shutil as sh
        import changenote as CN
        repo = os.path.join(TMP, "cn_repo")
        sh.rmtree(repo, ignore_errors=True); os.makedirs(os.path.join(repo, "Assets"))

        def git(*a):
            sp.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)

        def commit(path, msg):
            with open(os.path.join(repo, path), "a", encoding="utf-8") as f:
                f.write("x\n")
            git("add", "-A"); git("commit", "-m", msg)
        git("init", "-q")
        commit("Assets/a.cs", "init"); git("tag", "release/1.0.0")
        commit("Assets/a.cs", "feat: FOO-1 循环段改 12 格")
        commit("Assets/b.cs", "feat: FOO-2 新增推送礼包")
        commit("Assets/c.cs", "fix: 修一个空引用")
        os.makedirs(os.path.join(repo, "docs")); commit("docs/x.md", "docs: FOO-9 只改文档")
        p = CN.scaffold(repo, "FOO-1", feature="endless", title="循环段", version="1.0.1")
        self.assertTrue(p.endswith(os.path.join("Tools", "device_qa", "changes", "FOO-1.json")))
        self.assertTrue(CN.load_all(repo)[0]["_problems"])                                  # 空模板：changes 没写
        note = {"id": "FOO-1", "version": "1.0.1", "feature": "endless", "changes": [{"what": "循环起点读表"}],
                "intent": [{"rule": "循环 12 格", "from": "planner", "who": "王五", "quote": "循环段改成最后 12 格"},
                           {"rule": "领完不消失", "from": "ai", "ref": "a.cs:1"}]}
        with open(p, "w", encoding="utf-8") as f:
            json.dump(note, f, ensure_ascii=False)
        self.assertEqual(CN.validate(note), [])
        self.assertTrue(CN.validate({**note, "intent": [{"rule": "x", "from": "planner"}]}))   # 说是策划说的却没有原话
        self.assertEqual(len(CN.human_intents(note)), 1)
        self.assertEqual([n["id"] for n in CN.for_version(repo, "1.0.1")], ["FOO-1"])
        self.assertEqual(CN.for_version(repo, "2.0.0"), [])
        r = CN.check(repo, "release/1.0.0")
        self.assertEqual((r["commits"], r["covered"]), (3, 1))                              # 只改文档的提交不算
        self.assertEqual(sorted(g["key"] for g in r["gaps"]), ["FOO-2", "（无工单号）"])
        with self.assertRaises(ValueError):
            CN.check(repo, "no-such-tag")
        # 提交前检查：改了业务代码却没有变更情报 → 拦
        ck = lambda msg, staged: CN.commit_check(repo, msg, staged)[0]
        self.assertTrue(ck("docs: 改文档", ["docs/a.md", "Assets/a.prefab", "Assets/a.cs.meta"]))          # 没改业务代码
        self.assertFalse(ck("feat: 加个功能", ["Assets/d.cs"]))
        self.assertIn("[no-note]", CN.commit_check(repo, "feat: 加个功能", ["Assets/d.cs"])[1])
        self.assertTrue(ck("feat: 加个功能", ["Assets/d.cs", "Tools/device_qa/changes/X-1.json"]))          # 这次提交带了变更情报
        self.assertTrue(ck("fix(FOO-1): 返工", ["Assets/d.cs"]))                                           # 工单已有变更情报
        self.assertFalse(ck("fix(FOO-7): 新工单", ["Assets/d.cs"]))
        self.assertTrue(ck("refactor: 挪文件 [no-note]", ["Assets/d.cs"]))
        self.assertTrue(ck("Merge branch 'dev'", ["Assets/d.cs"]))
        # 真钩子走一遍：安装 → 没有变更情报的代码提交被拦 → 带上就能提交 → warn 模式只提醒
        import qa_setup as QS
        hook = os.path.join(repo, ".git", "hooks", "commit-msg")
        with open(hook, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(hook, 0o755)
        msgs = QS.install_hook(repo)
        self.assertTrue(os.path.isfile(os.path.join(repo, "Tools", "device_qa", "changenote.py")))
        self.assertTrue(os.path.isfile(hook + ".local"))                                                    # 原有钩子保留并串起来
        self.assertTrue(any("钩子已安装" in x for x in msgs))
        self.assertTrue(any("钩子已更新" in x for x in QS.install_hook(repo)))                                # 重复安装幂等
        git("add", "-A"); git("commit", "-m", "chore: 装检查脚本和变更情报 FOO-1")

        def try_commit(path, msg, extra=None):
            with open(os.path.join(repo, path), "a", encoding="utf-8") as f:
                f.write("y\n")
            sp.run(["git", "-C", repo, "add", "-A"], check=True, capture_output=True)
            return sp.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", msg], capture_output=True, text=True)
        r = try_commit("Assets/e.cs", "feat: FOO-8 没写变更情报")
        self.assertNotEqual(r.returncode, 0); self.assertIn("提交被拦下", r.stderr)
        with open(os.path.join(repo, "Tools", "device_qa", "changes", "FOO-8.json"), "w", encoding="utf-8") as f:
            json.dump({"id": "FOO-8", "changes": [{"what": "x"}]}, f)
        self.assertEqual(try_commit("Assets/e.cs", "feat: FOO-8 带上变更情报").returncode, 0)
        git("config", "deviceqa.changenote", "warn")
        r = try_commit("Assets/f.cs", "feat: FOO-9 只提醒")
        self.assertEqual(r.returncode, 0); self.assertIn("提醒", r.stderr)
        QS.install_hook(repo, uninstall=True)
        self.assertFalse(os.path.isfile(hook + ".local")); self.assertTrue(os.path.isfile(hook))            # 卸载后还原原有钩子

    def test_jira_file_sync_regress(self):
        """AI 判问题归属 → 一键提单指派给该岗位 → Jira 已解决同步成待回归 → 回归任务挂在原任务下 → 未通过评论 + 重开、通过评论 + 关闭。"""
        import shutil as sh
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import jiraflow as JF
        J = {"issues": {}, "comments": [], "transitions": [], "attachments": 0, "created": [], "att_names": [], "clog": []}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
                self.end_headers(); self.wfile.write(b)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer tok123":
                    return self._send(401, {"errorMessages": ["未授权"]})
                if self.path == "/rest/api/2/myself":
                    return self._send(200, {"name": "qa-bot", "displayName": "QA 机器人"})
                mc = re.match(r"/rest/api/2/issue/([A-Z]+-\d+)/comment", self.path)
                if mc:
                    return self._send(200, {"comments": [{"id": str(i), "author": {"name": a, "displayName": a}, "created": f"2026-12-08T10:{i:02d}:00", "body": b}
                                                         for i, (k, a, b) in enumerate(J["clog"]) if k == mc.group(1)]})
                m = re.match(r"/rest/api/2/issue/([A-Z]+-\d+)(/transitions)?", self.path)
                if m and m.group(2):
                    return self._send(200, {"transitions": [{"id": "11", "name": "关闭", "to": {"name": "Closed"}}, {"id": "12", "name": "重新打开", "to": {"name": "Reopened"}}]})
                if m:
                    it = J["issues"][m.group(1)]
                    return self._send(200, {"key": m.group(1), "fields": {"status": {"name": it["status"]}, "fixVersions": [{"name": v} for v in it.get("fix", [])]}})
                self._send(404, {})

            def do_POST(self):
                body = self._body()
                if self.path == "/rest/api/2/issue":
                    f = json.loads(body)["fields"]
                    key = f"FAKE-{len(J['issues']) + 1}"
                    J["issues"][key] = {"status": "待处理", "fields": f}
                    J["created"].append(f)
                    return self._send(201, {"key": key})
                m = re.match(r"/rest/api/2/issue/([A-Z]+-\d+)/(comment|transitions|attachments)", self.path)
                if m and m.group(2) == "comment":
                    J["comments"].append((m.group(1), json.loads(body)["body"]))
                    J["clog"].append((m.group(1), "qa-bot", json.loads(body)["body"]))
                    return self._send(201, {})
                if m and m.group(2) == "transitions":
                    tid = json.loads(body)["transition"]["id"]
                    J["transitions"].append((m.group(1), tid))
                    J["issues"][m.group(1)]["status"] = {"11": "Closed", "12": "Reopened"}[tid]
                    return self._send(204, {})
                if m:
                    J["attachments"] += 1
                    J["att_names"] += re.findall(rb'filename="([^"]+)"', body if isinstance(body, bytes) else body.encode())
                    return self._send(200, [{}])
                self._send(404, {})

        js = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=js.serve_forever, daemon=True).start()
        d = os.path.join(TMP, "jira_profiles")
        sh.rmtree(d, ignore_errors=True); sh.copytree(FIXTURE_PROFILES, d)
        os.environ["DEVICE_QA_PROFILES"] = d
        try:
            # 设置：连接 + 项目 demo 的项目键和岗位账户；Token 不回显
            st, r = self.post("/api/jira", {"jira_url": f"http://127.0.0.1:{js.server_address[1]}", "jira_token": "tok123",
                                            "projects": {"demo": {"key": "fake", "roles": {"dev": "zhang.dev", "planner": "li.pm"}, "resolved": "已解决, Resolved"}}})
            self.assertEqual((st, r["configured"], r["projects"]["demo"]["key"]), (200, True, "FAKE"))
            st, sv = self.get("/api/settings")
            self.assertEqual({x["key"]: x["value"] for x in sv["items"]}["jira_token"], "********")
            self.post("/api/jira", {"jira_token": "********"})                                # 回传掩码 = 不改
            self.assertEqual(self.get("/api/jira/test")[1]["me"]["name"], "qa-bot")
            # 测试任务里测出问题，AI 判归属
            brief = {"title": "商店", "test_points": [{"id": "shop_price", "title": "价格对", "expect": {"from_config": {"table": "shop", "field": "price"}}}]}
            self.post("/api/feature", {"project": "demo", "name": "shop", "text": json.dumps(brief), "create": True})
            st, r = self.post("/api/jobs", {"project": "demo", "items": [{"feature": "shop"}], "test_account": True})
            jid = r["job"]["id"]
            self.ai("qa_job", op="next", job_id=jid)
            sid = self.ai("session_open", project="demo", serial="devJira", launch=False, test_account=True)["session_id"]
            rec = self.ai("qa_record", session_id=sid, title="价格对", verdict="fail", id="shop_price", feature="shop", expected="99", actual="199",
                          steps=["打开商店", "看第一个礼包"])
            self.assertIn("owner_role", rec["hint"])                                          # 没判归属时提醒
            self.ai("qa_record", session_id=sid, title="价格对", verdict="fail", id="shop_price", feature="shop", expected="99", actual="199",
                    steps=["打开商店", "看第一个礼包"], owner_role="dev", owner_reason="配置表是 99，界面显示 199，实现错")
            self.ai("session_close", session_id=sid)
            self.ai("qa_job", op="finish", job_id=jid, summary="1 失败")
            uid = f"{sid}/shop_price"
            # 一键提单：按岗位指派
            st, dr = self.get("/api/jira/draft?uid=" + uid)
            self.assertEqual((dr["role"], dr["assignee"], dr["jira_project"]), ("dev", "zhang.dev", "FAKE"))
            self.assertIn("配置表是 99", dr["description"])
            st, dr2 = self.get(f"/api/jira/draft?uid={uid}&role=art")
            self.assertEqual(dr2["assignee"], "")                                              # 美术没配账户：提示，不指派
            self.assertTrue(dr2["missing"])
            self.assertEqual(dr["bundle"]["files"][0]["name"], "context.json")                 # 修复数据包：修复的人拿不到 QA 本机数据
            self.assertIn("README.md", [x["name"] for x in dr["bundle"]["files"]])
            self.assertIn(dr["bundle"]["name"], dr["description"])
            import zipfile
            with zipfile.ZipFile(dr["bundle"]["path"]) as z:
                self.assertNotIn(os.path.expanduser("~"), z.read("context.json").decode())
            st, f = self.post("/api/jira/file", {"uid": uid})
            self.assertEqual((st, f["key"]), (200, "FAKE-1"))
            self.assertTrue(any(n.endswith(b".zip") and n.startswith(b"dqa_report_") for n in J["att_names"]))
            self.assertEqual((J["created"][0]["assignee"], J["created"][0]["project"]["key"]), ({"name": "zhang.dev"}, "FAKE"))
            st, again = self.post("/api/jira/file", {"uid": uid})
            self.assertEqual(st, 400)                                                         # 不重复提单
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual([(x["uid"], x["role"], x["issue"]["status"], x["issue"]["jira"]) for x in jd["issues"]], [(uid, "dev", "filed", "FAKE-1")])
            # 没解决：同步后仍是已提单；回归也建不了
            self.assertEqual(self.post("/api/jira/sync", {})[1]["sync"]["resolved"], [])
            self.assertEqual(self.post("/api/regress", {"project": "demo", "job_id": jid})[0], 400)
            # 开发解决 → 待回归 → 回归任务（挂在原任务下）
            J["issues"]["FAKE-1"].update(status="已解决", fix=["1.0.0"])
            J["clog"].append(("FAKE-1", "zhang.dev", "修复说明：价格读错了表。验证：进商店看第 1 档价格；影响范围：礼包价格也走这个表"))
            self.assertEqual(self.post("/api/jira/sync", {})[1]["sync"]["resolved"], ["FAKE-1"])
            st, lg = self.get("/api/ledger?project=demo")
            self.assertEqual([c["author"] for c in {x["uid"]: x for x in lg["rows"]}[uid]["issue"]["fix_notes"]], ["zhang.dev"])   # 同步取回修复方回复
            st, rg = self.post("/api/regress", {"project": "demo", "job_id": jid})
            self.assertEqual(st, 200, rg)
            rid = rg["job"]["id"]
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual([c["id"] for c in jd["children"]], [rid])
            self.assertEqual([[g["id"] for g in x["regress_jobs"]] for x in jd["issues"] if x["uid"] == uid], [[rid]])   # 问题行列出回归任务历史
            g = self.ai("qa_job", op="next", job_id=rid)
            self.assertEqual((g["kind"], g["parent_job"], g["groups"][0]["items"][0]["jira"]), ("regress", jid, "FAKE-1"))
            self.assertEqual(g["groups"][0]["items"][0]["original"]["actual"], "199")
            self.assertEqual([t["id"] for t in g["groups"][0]["test_points"]], ["shop_price"])
            self.assertIn("影响范围", g["groups"][0]["items"][0]["fix_notes"][0]["body"])      # 回归 AI 拿到修复说明
            self.assertTrue(any("fix_notes" in x for x in g["instructions"]))
            # 回归未通过 → 评论 + 重新打开
            sid2 = self.ai("session_open", project="demo", serial="devJira", launch=False, test_account=True)["session_id"]
            self.ai("qa_record", session_id=sid2, title="价格对", verdict="fail", id="shop_price", feature="shop", expected="99", actual="还是 199", owner_role="dev",
                    note="第 1 档价格：仍是 199，未修好；礼包价格：正常 99")
            self.ai("session_close", session_id=sid2)
            fin = self.ai("qa_job", op="finish", job_id=rid, summary="FAKE-1 未通过")
            self.assertEqual(fin["jira"]["reopened"], ["FAKE-1"])
            self.assertEqual((J["transitions"][-1], J["issues"]["FAKE-1"]["status"]), (("FAKE-1", "12"), "Reopened"))
            self.assertIn("回归未通过", J["comments"][-1][1])
            self.assertIn("[~zhang.dev]", J["comments"][-1][1])                                 # @ 写修复说明的人
            self.assertIn("对修复说明的回复：\n第 1 档价格：仍是 199", J["comments"][-1][1])
            self.assertTrue(any(n.startswith(b"dqa_regress_") for n in J["att_names"]))           # 回归未通过也附本次回归的数据包
            self.assertEqual(self.post("/api/jira/sync", {})[1]["regress"]["reopened"], [])     # 幂等：不重复评论
            self.assertEqual(len(J["comments"]), 1)
            st, lg = self.get("/api/ledger?project=demo")
            it = {x["uid"]: x for x in lg["rows"]}[uid]["issue"]
            self.assertEqual((it["status"], len(it["regress"])), ("reopened", 1))
            # 再次解决 → 再回归 → 通过：评论 + 关闭
            J["issues"]["FAKE-1"]["status"] = "Resolved"
            J["clog"].append(("FAKE-1", "li.dev", "第二次修复：第 1 档改读新表，验证同上"))
            self.post("/api/jira/sync", {})
            st, lg = self.get("/api/ledger?project=demo")
            self.assertEqual([c["author"] for c in {x["uid"]: x for x in lg["rows"]}[uid]["issue"]["fix_notes"]], ["li.dev"])   # 只取重开之后的回复
            st, rg2 = self.post("/api/regress", {"project": "demo", "job_id": jid})
            rid2 = rg2["job"]["id"]
            self.ai("qa_job", op="next", job_id=rid2)
            sid3 = self.ai("session_open", project="demo", serial="devJira", launch=False, test_account=True)["session_id"]
            self.ai("qa_record", session_id=sid3, title="价格对", verdict="pass", id="shop_price", feature="shop", actual="99")
            self.ai("session_close", session_id=sid3)
            self.assertEqual(self.ai("qa_job", op="finish", job_id=rid2)["jira"]["closed"], ["FAKE-1"])
            self.assertEqual(J["issues"]["FAKE-1"]["status"], "Closed")
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual((jd["issues"][0]["issue"]["status"], len(jd["issues"][0]["issue"]["regress"])), ("verified", 2))
            # 父任务的测试报告带上回归结论：概览分首轮 / 回归后，问题清单按回归后的结论，另列回归记录
            st, rep = self.get(f"/api/report?project=demo&job={jid}")
            self.assertEqual((rep["problems"], rep["counts"].get("pass")), (0, 1))
            self.assertIn("| 首轮 |", rep["markdown"]); self.assertRegex(rep["markdown"], r"## [一二三四五六七八九十]+、回归记录")
            self.assertIn("| ❌ 失败 | ✅ 通过 | FAKE-1 | 回归通过已关闭 |", rep["markdown"])
            # Jira 上直接关闭（没经过我们回归）：同步成「Jira 已关闭」，算闭环
            self.post("/api/ledger/issue", {"uid": uid, "status": "filed"})
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual([x["id"] for x in jd["loose_ends"]], ["shop_price"])
            s1 = self.post("/api/jira/sync", {})[1]
            self.assertEqual(s1["sync"]["closed"], ["FAKE-1"])
            st, jd = self.get("/api/job?id=" + jid)
            self.assertEqual((jd["issues"][0]["issue"]["status"], jd["loose_ends"]), ("closed", []))
            # 包版本门槛
            self.assertFalse(JF.version_ok("1.0.3", ["1.0.4"]))
            self.assertTrue(JF.version_ok("FoodFlow 1.0.4", ["1.0.4"]))
            self.assertTrue(JF.version_ok(None, ["1.0.4"]))
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES
            self.post("/api/jira", {"jira_url": "", "jira_token": "", "projects": {}})
            js.shutdown(); js.server_close()

    def test_lease_release_only_dead(self):
        S.acquire_lease("devLease", "tok-live", "demo")                               # 本进程持有：仍然有效
        st, r = self.post("/api/lease/release", {"serial": "devLease"})
        self.assertEqual(st, 409)
        S.release_lease("devLease", "tok-live")


class FakeAdb:
    """替换 wireless._run：模拟一台 USB 连着、序列号 R5CT123 的手机，WiFi IP 192.168.1.23，开着无线调试。"""

    def __init__(self):
        self.online = {"R5CT123": "device"}
        self.calls = []

    def __call__(self, args, timeout=20):
        self.calls.append(list(args))
        a = list(args)
        serial = None
        if a[:1] == ["-s"]:
            serial, a = a[1], a[2:]
        if a == ["mdns", "check"]:
            return 0, "mdns daemon version [Openscreen discovery 0.0.0]"
        if a == ["mdns", "services"]:
            return 0, ("List of discovered mdns services\n"
                       "adb-R5CT123-AbCdEf\t_adb-tls-connect._tcp\t192.168.1.23:37123\n"
                       "adb-R5CT123-AbCdEf\t_adb-tls-pairing._tcp\t192.168.1.23:41234\n")
        if a[:1] == ["pair"]:
            return (0, f"Successfully paired to {a[1]} [guid=adb-R5CT123-AbCdEf]") if a[2] == "123456" else (1, "error: protocol fault")
        if a[:1] == ["connect"]:
            if a[1].startswith("192.168.1.23:"):
                self.online[a[1]] = "device"
                return 0, f"connected to {a[1]}"
            return 1, f"failed to connect to {a[1]}"
        if a[:1] == ["disconnect"]:
            self.online.pop(a[1], None)
            return 0, f"disconnected {a[1]}"
        if a == ["devices"]:
            return 0, "List of devices attached\n" + "".join(f"{k}\t{v}\n" for k, v in self.online.items())
        if a[:2] == ["shell", "getprop"]:
            return 0, {"ro.serialno": "R5CT123", "ro.product.model": "SM-S9110"}.get(a[2], "")
        if a[:2] == ["shell", "ip"]:
            return 0, "3: wlan0: <UP>\n    inet 192.168.1.23/24 brd 192.168.1.255 scope global wlan0"
        if a[:1] == ["tcpip"]:
            return 0, f"restarting in TCP mode port: {a[1]}"
        return 1, "error: unknown"


class TestWireless(unittest.TestCase):
    """同一 WiFi 下的设备：配对 / 连接 / 发现 / USB 转无线；同一台手机 USB + WiFi 共用一份租约和端口。"""

    @classmethod
    def setUpClass(cls):
        import wireless as W
        import console
        from http.server import ThreadingHTTPServer
        cls.W = W
        cls.orig_run, cls.orig_sleep = W._run, W.time.sleep
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), console.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.W._run, cls.W.time.sleep = cls.orig_run, cls.orig_sleep
        cls.srv.shutdown(); cls.srv.server_close()

    def setUp(self):
        self.adb = FakeAdb()
        self.W._run = self.adb
        self.W.time.sleep = lambda s: None
        self.W._keys.clear()
        try:
            os.remove(self.W._registry_path())
        except OSError:
            pass

    def post(self, path, body):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse(); d = json.loads(r.read()); c.close()
        return r.status, d

    def test_addr_and_detect(self):
        W = self.W
        self.assertEqual(W.norm_addr("192.168.1.23", default_port=5555), "192.168.1.23:5555")
        for bad in ("-s evil", "192.168.1.23", "a b:1", "1.2.3.4:99999", ""):
            with self.assertRaises(W.WirelessError):
                W.norm_addr(bad)
        self.assertTrue(W.is_wireless("192.168.1.23:5555"))
        self.assertTrue(W.is_wireless("adb-R5CT123-AbCdEf._adb-tls-connect._tcp"))
        self.assertFalse(W.is_wireless("R5CT123"))
        self.assertEqual(W.device_key("adb-R5CT123-AbCdEf._adb-tls-connect._tcp"), "R5CT123")

    def test_discover_pair_connect(self):
        W = self.W
        found = W.discover()
        self.assertEqual({(x["kind"], x["addr"], x["serial_no"]) for x in found},
                         {("connect", "192.168.1.23:37123", "R5CT123"), ("pairing", "192.168.1.23:41234", "R5CT123")})
        with self.assertRaises(W.WirelessError):
            W.pair("192.168.1.23:41234", "12345")                  # 不是 6 位
        with self.assertRaises(W.WirelessError):
            W.pair("192.168.1.23:41234", "000000")                 # 配对码错
        self.assertEqual(W.pair("192.168.1.23:41234", "123456")["serial_no"], "R5CT123")
        r = W.connect("192.168.1.23:37123")
        self.assertEqual((r["state"], r["serial_no"], r["model"]), ("device", "R5CT123", "SM-S9110"))
        self.assertEqual(W.saved()["R5CT123"]["addr"], "192.168.1.23:37123")   # 记住了
        with self.assertRaises(W.WirelessError):
            W.connect("10.0.0.9:5555")

    def test_same_phone_shares_lease_and_port(self):
        W = self.W
        W.connect("192.168.1.23:37123")
        wifi = "192.168.1.23:37123"
        self.assertEqual(W.device_key(wifi), "R5CT123")
        self.assertEqual(S.allocate_port(wifi), S.allocate_port("R5CT123"))
        S.acquire_lease("R5CT123", "tok-usb", "demo")
        try:
            self.assertTrue(S.lease_info(wifi)["active"])           # USB 占着，WiFi 那一路也显示占用
            with self.assertRaises(S.QAError) as cm:
                S.acquire_lease(wifi, "tok-wifi", "demo")
            self.assertEqual(cm.exception.code, "device_busy")
            st, r = self.post("/api/wifi/disconnect", {"addr": wifi})
            self.assertEqual(st, 409)                                 # 有会话在用：不让随手断开
            st, r = self.post("/api/wifi/disconnect", {"addr": wifi, "force": True})
            self.assertEqual(st, 200)
        finally:
            S.release_lease("R5CT123", "tok-usb")

    def test_tcpip_and_reconnect(self):
        W = self.W
        r = W.enable_tcpip("R5CT123")
        self.assertEqual((r["serial"], r["ip"]), ("192.168.1.23:5555", "192.168.1.23"))
        self.assertIn(["-s", "R5CT123", "tcpip", "5555"], self.adb.calls)
        with self.assertRaises(W.WirelessError):
            W.enable_tcpip("192.168.1.23:5555")                     # 已经是无线的
        self.adb.online.pop("192.168.1.23:5555")                    # 掉线（手机重启后端口变了，mDNS 能找到新端口）
        self.adb.online.pop("R5CT123")
        res = W.reconnect_saved()
        self.assertTrue(res and res[0]["ok"])
        self.assertEqual(res[0]["serial"], "192.168.1.23:37123")    # 优先用局域网发现到的新端口

    def test_console_api(self):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("GET", "/api/wifi"); r = json.loads(c.getresponse().read()); c.close()
        self.assertTrue(r["ok"] and r["mdns"])
        self.assertIn("usb", r)
        st, r = self.post("/api/wifi/connect", {"addr": "-s x"})
        self.assertEqual(st, 400)
        st, r = self.post("/api/wifi/pair", {"addr": "192.168.1.23:41234", "code": "123456"})
        self.assertEqual((st, r["serial_no"]), (200, "R5CT123"))
        st, r = self.post("/api/wifi/connect", {"addr": "192.168.1.23:37123"})
        self.assertEqual((st, r["model"]), (200, "SM-S9110"))
        st, r = self.post("/api/wifi/reconnect", {})
        self.assertEqual((st, r["results"]), (200, []))             # 记住的设备都在线
        st, r = self.post("/api/wifi/forget", {"key": "R5CT123"})
        self.assertTrue(r["forgotten"])

    def test_lan_discover_and_session(self):
        """Unity AutoTestBridge UDP 自动发现 + WiFi 局域网直连（免填 IP/端口、截图回传、坐标点击）。"""
        W = self.W
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            tcp_port = s.getsockname()[1]
        fb = FakeBridge(tcp_port, adapter="Demo")
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 0))
        udp_port = udp.getsockname()[1]
        alive = [True]

        def responder():
            udp.settimeout(0.2)
            while alive[0]:
                try:
                    data, addr = udp.recvfrom(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if b"deviceqa_discover" in data:
                    pkt = json.dumps({
                        "type": "deviceqa_bridge",
                        "bridge": "1.9",
                        "device_id": "uid-iphone-lan-1",
                        "name": "QA iPhone",
                        "model": "iPhone15,2",
                        "os": "ios",
                        "app_id": "com.example.demo",
                        "app_version": "1.2.3",
                        "adapter": "Demo",
                        "editor": False,
                        "port": tcp_port,
                        "screen": "1179x2556",
                    }).encode("utf-8")
                    udp.sendto(pkt, addr)

        threading.Thread(target=responder, daemon=True).start()
        orig_adb, orig_ios = S.adb_devices, S.ios_devices
        orig_env_disc = os.environ.get("DEVICE_QA_NO_LAN_DISCOVER")
        orig_env_port = os.environ.get("DEVICE_QA_DISCOVER_PORT")
        try:
            items = W.discover_lan(timeout=0.35, port=udp_port, force=True)
            self.assertEqual(len(items), 1)
            d = items[0]
            self.assertEqual(d["serial"], f"lan:127.0.0.1:{tcp_port}")
            self.assertEqual((d["platform"], d["model"], d["app_id"]), ("ios", "iPhone15,2", "com.example.demo"))

            os.environ["DEVICE_QA_NO_LAN_DISCOVER"] = "0"
            os.environ["DEVICE_QA_DISCOVER_PORT"] = str(udp_port)
            # 模拟 list_devices 在无 adb/ios 时经 UDP 发现直连设备
            S.adb_devices = lambda: []
            S.ios_devices = lambda: []
            W._lan_cache["t"] = 0.0
            # 使用 127.0.0.1 探测（_lan_targets 已含 127.0.0.1）
            devs = S.list_devices(check_lock=False)
            lan_devs = [x for x in devs if x.get("conn") == "lan"]
            self.assertEqual(len(lan_devs), 1)
            self.assertEqual(lan_devs[0]["installed"], ["demo"])
            self.assertEqual(lan_devs[0]["status"], "free")
            self.assertEqual(W.device_key(lan_devs[0]["serial"]), "lan:uid-iphone-lan-1")

            sess = S.Session("demo", serial=lan_devs[0]["serial"]).open(wait_ready=False)
            try:
                self.assertEqual(sess.platform, "ios")
                self.assertIsInstance(sess.device, B.LanDevice)
                # 截图通过 file_b64 回传（不需要 adb pull）
                shot = sess.br.screenshot("lan_test")
                local = B.pull_shot(sess.device, shot, sess.out_dir, settle_s=0.0)
                self.assertTrue(os.path.isfile(local))
                with open(local, "rb") as f:
                    self.assertEqual(f.read(), b"\x89PNG")
                # 顶部点击 ny=0.2 → Unity 底部原点 y=0.8
                sess.device.tap(0.3, 0.2)
                click_args = [a for c, a in fb.cmds if c == "click_xy"][-1]
                self.assertAlmostEqual(click_args["x"], 0.3)
                self.assertAlmostEqual(click_args["y"], 0.8)
            finally:
                sess.close()
        finally:
            alive[0] = False
            udp.close()
            fb.stop()
            S.adb_devices, S.ios_devices = orig_adb, orig_ios
            if orig_env_disc is None:
                os.environ.pop("DEVICE_QA_NO_LAN_DISCOVER", None)
            else:
                os.environ["DEVICE_QA_NO_LAN_DISCOVER"] = orig_env_disc
            if orig_env_port is None:
                os.environ.pop("DEVICE_QA_DISCOVER_PORT", None)
            else:
                os.environ["DEVICE_QA_DISCOVER_PORT"] = orig_env_port


class TestSkillExamples(unittest.TestCase):
    """skill 里的 schema 样例必须能被现行代码加载，清单里登记的文件都要存在（防止 skill 文档和代码格式漂移）。"""

    def test_manifest_files_exist(self):
        with open(os.path.join(ROOT, "skills", "skills.json"), encoding="utf-8") as f:
            m = json.load(f)
        for e in m["skills"]:
            for rel in e["files"]:
                self.assertTrue(os.path.isfile(os.path.join(ROOT, "skills", e["name"], rel)), f"{e['name']}/{rel}")

    def test_examples_load_and_rewrite_merges(self):
        import basemerge
        import profile as P
        k = os.path.join(ROOT, "skills", "feature-brief-draft")
        d = tempfile.mkdtemp(dir=TMP)
        vd = os.path.join(d, "features", "demo", "versions", "1.1.0")
        os.makedirs(vd)
        import shutil
        shutil.copy(os.path.join(k, "example-base.json"), os.path.join(d, "features", "demo", "daily_chest.json"))
        shutil.copy(os.path.join(k, "example-version.json"), os.path.join(vd, "daily_chest.json"))
        shutil.copy(os.path.join(k, "example-version-manifest.json"), os.path.join(vd, "version.json"))
        os.environ["DEVICE_QA_PROFILES"] = os.pathsep.join([d, FIXTURE_PROFILES])
        try:
            self.assertEqual(P.load_feature("demo", "daily_chest")["source"]["kind"], "base")
            v = P.load_feature("demo", "daily_chest", "1.1.0")
            self.assertEqual(v["source"]["kind"], "version")
            self.assertEqual(v["test_point_basis"]["config"], 1)
            self.assertEqual(P.load_version("demo", "1.1.0")["requirements"][0]["brief"], "version")
            with open(os.path.join(vd, "daily_chest.json"), encoding="utf-8") as f:
                ver = json.load(f)
            with open(os.path.join(d, "features", "demo", "daily_chest.json"), encoding="utf-8") as f:
                base = json.load(f)
            out, diffs, _ = basemerge._merge_one(base, ver, "1.1.0", "daily_chest")
            ids = [t["id"] for t in out["test_points"]]
            self.assertNotIn("chest_claim_once", ids)   # schema.md §4.1：「由 需求/用例 改写」会替换老用例
            self.assertIn("chest110_claim_times", ids)
        finally:
            os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES


class TestInitProject(unittest.TestCase):
    """接入脚本：在假 Unity 仓库上跑，验证探测、幂等、配置仓库模式和检查。"""

    MANIFEST = '{\n  "dependencies": {\n    "com.unity.ugui": "1.0.0"\n  },\n  "scopedRegistries": []\n}\n'

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=TMP)
        self.repo = os.path.join(self.tmp, "game")
        self._unity("App", "com.example.app")
        self._unity("Res/Art", "com.example.art")   # 子模块里的美术工程，不能选中
        self._w(".gitmodules", '[submodule "Res"]\n\tpath = Res\n\turl = x\n')
        self._w("App/Assets/Plugins/Android/AndroidManifest.xml",
                '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application>'
                '<activity android:name="com.example.Main"><intent-filter><category android:name="android.intent.category.LAUNCHER"/>'
                '</intent-filter></activity></application></manifest>')
        self._w("export.sh", 'rsync -a "$P/Assets/Scripts/" out/\n')
        self._w("other.sh", '# cp -r Packages/ x\ncp -r Assets/Scripts/Config/ x\n')
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "add", "export.sh", "other.sh"], check=True)

    def _w(self, rel, text):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)

    def _unity(self, rel, pkg):
        self._w(f"{rel}/ProjectSettings/ProjectVersion.txt", "m_EditorVersion: 2022.3.62f2\n")
        self._w(f"{rel}/ProjectSettings/ProjectSettings.asset",
                f"PlayerSettings:\n  applicationIdentifier:\n    Android: {pkg}\n    iPhone: {pkg}.ios\n  buildNumber:\n    Standalone: 0\n"
                "  scriptingDefineSymbols:\n    Android: A;B\n")
        self._w(f"{rel}/Packages/manifest.json", self.MANIFEST)

    def _run(self, *args):
        import init_project as I
        buf = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(buf), unittest.mock.patch.object(I, "mcp_state", return_value=None):
            try:
                I.main([self.repo, *args])
            except SystemExit as e:
                code = e.code
        return code, buf.getvalue()

    def _read(self, rel):
        with open(os.path.join(self.repo, rel), encoding="utf-8") as f:
            return f.read()

    def test_dry_run_writes_nothing(self):
        _, out = self._run("--name", "app", "--adapter", "App", "--dry-run")
        self.assertIn("将要 引用桥包", out)
        self.assertEqual(self._read("App/Packages/manifest.json"), self.MANIFEST)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "Tools")))

    def test_in_repo_and_idempotent(self):
        import init_project as I
        self._run("--name", "app", "--adapter", "App")
        mf = self._read("App/Packages/manifest.json")
        self.assertEqual(json.loads(mf)["dependencies"], {I.BRIDGE_PKG: I.BRIDGE_URL, "com.unity.ugui": "1.0.0"})
        self.assertEqual([x for x in mf.splitlines() if I.BRIDGE_PKG not in x], self.MANIFEST.splitlines())   # 别的行不动
        self.assertEqual(self._read("Res/Art/Packages/manifest.json"), self.MANIFEST)
        prof = json.loads(self._read("Tools/device_qa/profiles/app.json"))
        self.assertEqual((prof["package"], prof["ios"]["bundle_id"], prof["android"]["activity"], prof["snippet"]["unity_project"]),
                         ("com.example.app", "com.example.app.ios", "com.example.Main", "App"))
        asm = json.loads(self._read("App/Assets/Scripts/AutoTest.App/Game.AutoTest.App.asmdef"))
        self.assertEqual((asm["name"], asm["references"]), ("Game.AutoTest.App", ["Game.AutoTest"]))
        self.assertIn('Name => "App"', self._read("App/Assets/Scripts/AutoTest.App/AppAdapter.cs"))

        before = {p: self._read(p) for p in ("App/Packages/manifest.json", ".gitignore", "Tools/device_qa/profiles/app.json")}
        _, out = self._run()   # 再跑一次：项目名、适配器名自己认出来，什么都不改
        self.assertEqual(before, {p: self._read(p) for p in before})
        self.assertNotIn("✓ 引用桥包", out)

    def test_check_reports_gaps(self):
        self._run("--name", "app", "--adapter", "App")
        code, out = self._run("--check")
        self.assertEqual(code, 1)
        for want in ("✗ 适配器已填写", "✗ 桥包锁定", "✗ 配置探针", "✗ 配置表目录", "⚠ 搬运脚本：export.sh"):
            self.assertIn(want, out)
        self.assertNotIn("other.sh", out)
        self.assertIn("✓ 适配器名", out)

    def test_profile_repo(self):
        pr = os.path.join(self.tmp, "cfg")
        os.makedirs(os.path.join(pr, "old", "profiles"))
        subprocess.run(["git", "init", "-q", pr], check=True)
        reg = '{\n  "projects": [\n    {"name": "old", "repo": "/x", "ref": "origin/main"}\n  ]\n}\n'
        for rel, text in (("projects.json", reg), ("old/profiles/old.json", '{"name": "old", "package": "a.b", "extends": ["sdk"]}'),
                          ("old/profiles/sdk.json", '{"name": "sdk"}')):
            with open(os.path.join(pr, rel), "w", encoding="utf-8") as f:
                f.write(text)
        self._run("--name", "app", "--adapter", "App", "--profile-repo", pr, "--sdk-from", "old")
        link = os.path.join(self.repo, "Tools", "device_qa", "profiles")
        self.assertEqual(os.path.realpath(link), os.path.realpath(os.path.join(pr, "app", "profiles")))
        self.assertTrue(os.path.isfile(os.path.join(pr, "app", ".device-qa-root")))
        self.assertTrue(os.path.isfile(os.path.join(pr, "app", "profiles", "sdk.json")))
        self.assertEqual(json.loads(self._read("Tools/device_qa/profiles/app.json"))["extends"], ["sdk"])
        with open(os.path.join(pr, "projects.json"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('    {"name": "old", "repo": "/x", "ref": "origin/main"},\n', text)
        self.assertEqual([p["name"] for p in json.loads(text)["projects"]], ["old", "app"])
        self.assertIn("/Tools/device_qa/profiles", self._read(".gitignore"))
        before = self._read(".gitignore")
        self._run("--profile-repo", pr)
        self.assertEqual(before, self._read(".gitignore"))

    def test_match_editor(self):
        import unity_verify as V
        u = os.path.join(self.repo, "App")
        exe = "/Applications/Unity/Hub/Editor/1/Unity.app/Contents/MacOS/Unity"
        self.assertEqual(V.match_editor(f" 12 {exe} -projectpath {u} -useHub\n", u), 12)
        self.assertIsNone(V.match_editor(f" 12 {exe} -projectpath {u}2 -useHub\n 13 {exe} -batchMode -name AssetImportWorker0 -projectPath {u}\n", u))

    def test_connect_editor(self):
        import qa
        with socket.socket() as k:
            k.bind(("127.0.0.1", 0))
            port = k.getsockname()[1]
        fb = FakeBridge(port)
        try:
            with self.assertRaisesRegex(RuntimeError, "不在编辑器里"):
                qa.QA.connect_editor("demo", port=port)
            fb.editor = True
            self.assertEqual(qa.QA.connect_editor("demo", port=port).prof["name"], "demo")
            fb.adapter = "Other"
            with self.assertRaisesRegex(RuntimeError, "不是 Demo"):
                qa.QA.connect_editor("demo", port=port)
        finally:
            fb.alive = False
            fb.srv.close()


class TestToolUpdate(unittest.TestCase):
    """工具版本管理：tool_version.json 是唯一版本号；落后远端时报有更新并给新版本说明；一键更新只快进，有本地改动不硬改。"""

    def git(self, repo, *a):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)

    def write(self, repo, ver, notes, code):
        with open(os.path.join(repo, "tool_version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": ver, "date": "2026-12-09", "changelog": [{"version": ver, "notes": notes}]}, f)
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as f:
            f.write(code)
        self.git(repo, "add", "-A"); self.git(repo, "commit", "-q", "-m", "v" + ver); self.git(repo, "push", "-q")

    def setUp(self):
        import mcp_server  # noqa: F401  先按真实目录导入，版本号才是本仓库的
        import updater as U
        self.U, self.orig = U, U.TOOL_DIR
        base = tempfile.mkdtemp(prefix="upd_", dir=TMP)
        self.origin, self.dev, self.tool = (os.path.join(base, n) for n in ("origin.git", "dev", "tool"))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "clone", "-q", self.origin, self.dev], check=True, capture_output=True)
        self.git(self.dev, "checkout", "-q", "-b", "main")
        self.write(self.dev, "0.1.0", ["初版"], "x = 1\n")
        self.git(self.dev, "push", "-q", "-u", "origin", "main")
        subprocess.run(["git", "clone", "-q", self.origin, self.tool], check=True, capture_output=True)
        U.TOOL_DIR = self.tool

    def tearDown(self):
        self.U.TOOL_DIR = self.orig

    def test_version_is_single_source(self):
        import mcp_server as M
        with open(os.path.join(ROOT, "tool_version.json"), encoding="utf-8") as f:
            v = json.load(f)
        self.assertEqual(M.VERSION, v["version"])
        self.assertEqual(v["changelog"][0]["version"], v["version"], "改版本号时在 changelog 最前面写这一版的说明")
        self.assertRegex(M.VERSION, r"^\d+\.\d+\.\d+")

    def test_check_and_apply(self):
        U = self.U
        r = U.check()
        self.assertFalse(r["update_available"]); self.assertEqual(r["current"], "0.1.0")
        self.write(self.dev, "0.2.0", ["新功能"], "x = 2\n")
        r = U.check()
        self.assertTrue(r["update_available"]); self.assertTrue(r["can_update"])
        self.assertEqual((r["latest"], r["behind"]), ("0.2.0", 1))
        self.assertEqual([e["version"] for e in r["notes"]], ["0.2.0"])
        self.assertIs(U.cached(), r)
        out = U.apply()
        self.assertTrue(out["ok"]); self.assertEqual((out["from"], out["to"]), ("0.1.0", "0.2.0"))
        self.assertTrue(out["restart"])   # 后端 .py 变了
        self.assertFalse(U.check(fetch=False)["update_available"])

    def test_local_changes_block(self):
        U = self.U
        self.write(self.dev, "0.2.0", ["新功能"], "x = 2\n")
        with open(os.path.join(self.tool, "a.py"), "w", encoding="utf-8") as f:
            f.write("x = 99\n")
        open(os.path.join(self.tool, "untracked.txt"), "w").close()   # 没纳入 git 的文件不算改动
        r = U.check()
        self.assertTrue(r["update_available"]); self.assertFalse(r["can_update"])
        self.assertIn("本地改动", r["reason"])
        self.assertFalse(U.apply(include_repos=False)["ok"])
        self.assertEqual(U.version(), "0.1.0")



class TestConsoleTidy(unittest.TestCase):
    """控制台整合：已测口径、客户端去重、异常中断会话收尾。"""

    def test_is_tested(self):
        import console as C
        self.assertFalse(C.is_tested(None))
        self.assertTrue(C.is_tested({"verdict": "pass"}))
        self.assertFalse(C.is_tested({"verdict": "skip"}))              # AI 没测不算已测
        self.assertTrue(C.is_tested({"verdict": "skip", "human": True}))  # 人工接手过算已测

    def test_dedupe_agents(self):
        import console as C
        a = [{"key": "3", "host": "h", "pid": 1, "name": "控制台"}, {"key": "2", "host": "h", "pid": 1, "name": "控制台"},
             {"key": "1", "host": "h", "pid": 2, "name": "控制台"}, {"key": "0"}]
        self.assertEqual([x["key"] for x in C._dedupe_agents(a)], ["3", "1", "0"])

    def test_close_interrupted(self):
        import record as R
        d = os.path.join(R.out_root(), "demo", "20261210-000000_s-intr001")
        os.makedirs(d, exist_ok=True)
        R.write_json(os.path.join(d, "session.json"), {"session_id": "s-intr001", "project": "demo", "status": "open",
                                                       "pid": os.getpid(), "host": R.HOST, "pending_undo": ["时间偏移"]})
        with self.assertRaises(ValueError):   # 进程还活着：不能标结束
            R.close_interrupted("s-intr001")
        dead = subprocess.Popen([sys.executable, "-c", "pass"]); dead.wait()
        m = R.read_json(os.path.join(d, "session.json")); m["pid"] = dead.pid
        R.write_json(os.path.join(d, "session.json"), m)
        out = R.close_interrupted("s-intr001", "单测")
        self.assertEqual(out["pending_undo"], ["时间偏移"])
        m = R.read_json(os.path.join(d, "session.json"))
        self.assertEqual(m["status"], "closed")
        self.assertTrue(m["close"]["interrupted"])
        with self.assertRaises(ValueError):   # 已结束的不能再标
            R.close_interrupted("s-intr001")


class TestDataSync(unittest.TestCase):
    """测试数据仓库：两台机器（两个 DEVICE_QA_HOME）同步到同一个 git 仓库。"""
    ENV = ("DEVICE_QA_HOME", "DEVICE_QA_OUT", "DEVICE_QA_DATA_REPO", "DEVICE_QA_DATA_TESTER")
    SECRET = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkw.abc"

    def setUp(self):
        import datasync as DS
        import record as R
        self.DS, self.R = DS, R
        self.keep = {k: os.environ.get(k) for k in self.ENV}
        for k in self.ENV[1:]:
            os.environ.pop(k, None)
        self.base = tempfile.mkdtemp(prefix="dq_data_", dir=TMP)
        self.remote = os.path.join(self.base, "data.git")
        subprocess.run(["git", "init", "-q", "--bare", self.remote], check=True)
        self.kick, DS.kick = DS.kick, lambda: False   # 测试里手动同步，不起后台进程
        self.n = 0

    def tearDown(self):
        self.DS.kick = self.kick
        for k, v in self.keep.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def use(self, who):
        os.environ["DEVICE_QA_HOME"] = os.path.join(self.base, who)
        os.environ["DEVICE_QA_DATA_TESTER"] = who

    def session(self, recs, project="demo", age=0, png=(), **meta):
        self.n += 1
        sid = f"s-{self.n:08x}"
        t = time.time() - age
        d = os.path.join(self.R.out_root(), project, time.strftime("%Y%m%d_%H%M%S", time.localtime(t)) + "_" + sid)
        os.makedirs(d)
        for fn in png:
            with open(os.path.join(d, fn), "wb") as f:
                f.write(b"\x89PNG not really" + fn.encode())
        self.R.write_json(os.path.join(d, "session.json"), {
            "session_id": sid, "project": project, "serial": "RFCX30ABCDE", "platform": "android", "model": "SM-S9", "status": "closed",
            "started": t, "closed_at": t, "pid": 1, "host": "h", "out_dir": d, "agent": {"name": "Claude"}, "app_version": {"name": "1.0.2"}, **meta})
        for i, r in enumerate(recs):
            self.R.append(os.path.join(d, "results.jsonl"), {"t": t + i, "feature": "shop", "title": r["id"], "test_version": "1.0.2", "evidence": [], **r})
        return sid, d

    def repo_text(self):
        root, out = self.R.data_dir(), []
        for b, ds, fs in os.walk(root):
            if ".git" in ds:
                ds.remove(".git")
            for f in fs:
                with open(os.path.join(b, f), "rb") as h:
                    out.append(h.read().decode("utf-8", "replace"))
        return "\n".join(out)

    def test_two_machines_merge(self):
        R, DS = self.R, self.DS
        self.use("amy")
        sa, da = self.session([{"id": "p1", "verdict": "pass", "evidence": ["ok.png"]},
                               {"id": "p2", "verdict": "fail", "expected": "10", "actual": f"设备 RFCX30ABCDE token={self.SECRET} 联系 a.b@corp.com",
                                "evidence": ["bad.png", "日志 /Users/amy/x.log"], "note": "password: hunter2hunter2"}], png=("ok.png", "bad.png"))
        rows = [json.loads(x) for x in open(os.path.join(da, "results.jsonl"), encoding="utf-8")]
        rows[1]["evidence"][0] = os.path.join(da, "bad.png")   # AI 实际记的是绝对路径
        with open(os.path.join(da, "results.jsonl"), "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        self.assertTrue(DS.setup(self.remote)["pushed"])
        self.assertFalse(DS.sync()["pushed"])                                   # 没有新数据就不产生提交
        txt = self.repo_text()
        for bad in ("RFCX30ABCDE", self.SECRET, "a.b@corp.com", "/Users/", "hunter2", self.base):
            self.assertNotIn(bad, txt)
        ev = os.listdir(os.path.join(DS.session_dest(R.data_dir(), da), "evidence"))
        self.assertEqual([os.path.splitext(x)[0] for x in ev], ["bad"])          # 只传问题截图
        self.use("bob")
        sb, _ = self.session([{"id": "p3", "verdict": "pass"}])
        DS.setup(self.remote)
        got = {r["uid"]: r for r in R.ledger()}
        self.assertEqual(set(got), {f"{sa}/p1", f"{sa}/p2", f"{sb}/p3"})
        bad = got[f"{sa}/p2"]
        self.assertEqual((bad["tester"], bad["shared"], bad["serial"], got[f"{sb}/p3"]["tester"]), ("amy", True, "…BCDE", "bob"))
        self.assertTrue(os.path.isfile(bad["evidence"][0]))
        # bob 处理 amy 的问题，amy 同步后看到；自己的会话不重复
        R.issue_set(f"{sa}/p2", status="filed", jira="DEMO-9", by="控制台")
        DS.sync()
        self.use("amy")
        DS.sync()
        rows = R.ledger()
        self.assertEqual(sorted(r["uid"] for r in rows), sorted(got))
        it = next(r for r in rows if r["uid"] == f"{sa}/p2")["issue"]
        self.assertEqual((it["jira"], it["status"], it["updated_by"]), ("DEMO-9", "filed", "控制台·bob"))
        md = open(os.path.join(R.data_dir(), "demo", "summary", "1.0.2.md"), encoding="utf-8").read()
        self.assertIn("DEMO-9", md)
        self.assertIn("已测用例 3 条", md)
        self.assertRegex(md, r"\[图1\]\(\.\./sessions/")
        self.assertIn("1.0.2", open(os.path.join(R.data_dir(), "demo", "README.md"), encoding="utf-8").read())

    def test_concurrent_push(self):
        """多台机器同时推：被抢先的自动重来，谁的都不丢。"""
        who = ["m1", "m2", "m3", "m4"]
        self.use("m1")
        self.DS.setup(self.remote)
        for w in who:
            self.use(w)
            self.DS.setup(self.remote)
        want = set()
        for rnd in range(2):
            ps = []
            for w in who:
                self.use(w)
                want.add(self.session([{"id": "x", "verdict": "fail"}])[0])
                ps.append(subprocess.Popen([sys.executable, os.path.join(ROOT, "datasync.py"), "sync"], env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
            for p in ps:
                out = p.communicate(timeout=120)[0]
                self.assertEqual(p.returncode, 0, out)
        self.use("m1")
        self.DS.sync()
        sids = [r["session_id"] for r in self.R.ledger()]
        self.assertEqual((set(sids), len(sids)), (want, len(want)))

    def test_offline_then_recover(self):
        self.use("amy")
        self.DS.setup(self.remote)
        os.rename(self.remote, self.remote + ".off")
        sid, _ = self.session([{"id": "p", "verdict": "fail"}])
        self.R.issue_set(sid + "/p", status="invalid", by="控制台")
        with self.assertRaises(self.DS.DataError):
            self.DS.sync()
        st = self.DS.status()
        self.assertTrue(st["last_error"] and st["pending"])
        self.assertEqual([r["issue"]["status"] for r in self.R.ledger()], ["invalid"])   # 断网照常用
        os.rename(self.remote + ".off", self.remote)
        self.assertTrue(self.DS.sync()["pushed"])
        st = self.DS.status()
        self.assertEqual((st["last_error"], st["pending"]), (None, 0))

    def test_history_survives_wiped_machine(self):
        """本机产物目录清空后再同步，不能把仓库里自己的历史冲掉。"""
        R = self.R
        self.use("amy")
        sid, _ = self.session([{"id": "p", "verdict": "fail"}])
        R.issue_set(sid + "/p", status="filed", jira="D-1")
        self.DS.setup(self.remote)
        import shutil
        shutil.rmtree(R.out_root())
        s2, _ = self.session([{"id": "q", "verdict": "fail"}])
        R.issue_set(s2 + "/q", status="dup")
        self.DS.sync()
        self.assertEqual({r["uid"]: r["issue"]["status"] for r in R.ledger()}, {sid + "/p": "filed", s2 + "/q": "dup"})

    def test_legacy_issues_migrated(self):
        R = self.R
        self.use("old")
        sid, _ = self.session([{"id": "p", "verdict": "fail"}, {"id": "k", "verdict": "skip"}])
        ld = os.path.join(R.out_root(), "_ledger")
        old = {"status": "filed", "jira": "D-1", "updated": 100.0, "updated_by": "控制台", "history": [{"t": 100.0, "by": "控制台", "status": "filed"}]}
        R.write_json(os.path.join(ld, "issues.json"), {sid + "/p": old})
        R.write_json(os.path.join(ld, "retests.json"), {sid + "/k": {"verdict": "pass", "note": "", "by": "控制台", "t": 101.0}})
        self.assertEqual(R.issues(), {sid + "/p": old})
        self.assertEqual(R.retests()[sid + "/k"]["verdict"], "pass")
        self.assertFalse(os.path.exists(os.path.join(ld, "issues.json")))
        self.assertTrue(os.path.isfile(os.path.join(ld, "issues.v1.json")))
        R.write_json(os.path.join(ld, "issues.json"), {sid + "/p": {"owner": "x", "updated": 200.0}})   # 还在跑的旧版进程又写了一份
        self.assertEqual((R.issues()[sid + "/p"]["owner"], R.issues()[sid + "/p"]["jira"]), ("x", "D-1"))

    def test_stale_jira_sync_cannot_undo_verified(self):
        R = self.R
        self.use("amy")
        R.issue_set("s-1/p", status="filed", jira="D-1")
        R.issue_set("s-1/p", status="verified", by="回归", regress={"result_uid": "s-2/p", "t": 1, "verdict": "pass"})
        R._event("issue", "s-1/p", by="Jira 同步", set={"status": "closed", "jira_status": "已关闭"})   # 别的机器拿着旧状态同步出来的
        it = R.issues()["s-1/p"]
        self.assertEqual((it["status"], it["jira_status"], len(it["regress"])), ("verified", "已关闭", 1))

    def test_jobs_shared_readonly(self):
        import jobs as J
        self.use("amy")
        for jid, st in (("j1-done", "waiting"), ("j2-queue", "queued")):
            J._save({"id": jid, "kind": "test", "project": "demo", "version": "1.0.2", "title": jid, "status": st, "created": 1, "events": [], "serial": "RFCX30ABCDE",
                     "items": [{"feature": "shop", "id": "p1"}], "runner": {"pid": 1, "log": "/Users/amy/l"}})
        sid, _ = self.session([{"id": "p1", "verdict": "fail", "job_id": "j1-done"}])
        self.DS.setup(self.remote)
        self.use("bob")
        self.DS.setup(self.remote)
        self.assertEqual([(j["id"], j["tester"]) for j in J.shared_jobs("demo")], [("j1-done", "amy")])   # 排队的不共享
        self.assertIsNone(J.claim())                                                                     # 也领不到别人的
        with self.assertRaises(J.JobError):
            J.get("j1-done")
        self.assertEqual(J.find("j1-done")["status"], "waiting")
        self.assertEqual([x["job"] for x in J.version_open("demo", "1.0.2")], ["j1-done"])
        self.R.issue_set(sid + "/p1", status="invalid")
        self.assertEqual(J.version_open("demo", "1.0.2"), [])
        import console as CON
        d = CON.job_detail("j1-done")
        self.assertTrue(d["job"]["shared"] and "只能查看" in d["note"] and d["sessions"])
        self.assertEqual([j["id"] for j in CON.jobs_list({"project": "demo"})["jobs"]], ["j1-done"])
        self.assertIn("测试报告", CON.report_get({"project": ["demo"], "job": ["j1-done"]})["markdown"])
        s = CON.session_detail(sid)
        self.assertTrue(s["meta"]["shared"] and s["results"])

    def test_export_is_stable(self):
        """同一张图先被通过的结论引用、再被失败的引用：一次导出就到位，问题状态变化触发的重新导出不改旧会话。"""
        self.use("amy")
        sid, d = self.session([{"id": "a", "verdict": "pass", "evidence": ["x.png"]}, {"id": "b", "verdict": "fail", "evidence": ["x.png"]}], png=("x.png",))
        self.DS.setup(self.remote)
        p = os.path.join(self.DS.session_dest(self.R.data_dir(), d), "results.jsonl")
        before = open(p, encoding="utf-8").read()
        self.assertEqual(before.count('"evidence/x.'), 2)
        self.R.issue_set(sid + "/b", status="invalid")
        self.assertEqual((self.DS.sync()["sessions"], open(p, encoding="utf-8").read()), (0, before))

    def test_no_double_filing(self):
        """同事已经提过单、本机还没同步到：提单前先同步，拦下来。"""
        import jiraflow as JF
        self.use("amy")
        sid, _ = self.session([{"id": "p", "verdict": "fail"}])
        self.DS.setup(self.remote)
        self.use("bob")
        self.DS.setup(self.remote)
        self.R.issue_set(sid + "/p", status="filed", jira="D-7")
        self.DS.sync()
        self.use("amy")
        self.assertFalse(self.R.ledger()[0]["issue"].get("jira"))
        with self.assertRaisesRegex(JF.JiraError, "已经提过单：D-7"):
            JF.file_issue(sid + "/p")

    def test_prune(self):
        self.use("amy")
        _, old = self.session([{"id": "a", "verdict": "pass", "evidence": ["a.png"]}, {"id": "b", "verdict": "observe", "evidence": ["b.png"]}], age=40 * 86400, png=("a.png", "b.png", "c.png"))
        _, new = self.session([{"id": "a", "verdict": "pass"}], png=("n.png",))
        with self.assertRaises(self.DS.DataError):   # 没接入仓库不清理
            self.DS.prune(30, True)
        self.DS.setup(self.remote)
        _, late = self.session([{"id": "a", "verdict": "pass"}], age=40 * 86400, png=("z.png",))   # 还没同步
        self.assertEqual(self.DS.prune(30)["files"], 2)
        self.assertTrue(os.path.isfile(os.path.join(old, "a.png")))   # 只看不删
        self.assertEqual(self.DS.prune(30, True)["files"], 2)
        left = [sorted(f for f in os.listdir(d) if f.endswith(".png")) for d in (old, new, late)]
        self.assertEqual(left, [["b.png"], ["n.png"], ["z.png"]])
        self.assertTrue(os.path.isfile(os.path.join(old, "results.jsonl")))

    def test_setup_guards(self):
        self.use("amy")
        other = os.path.join(self.base, "other.git")
        work = os.path.join(self.base, "w")
        subprocess.run(["git", "init", "-q", "--bare", other], check=True)
        subprocess.run(["git", "clone", "-q", other, work], check=True, stderr=subprocess.DEVNULL)
        with open(os.path.join(work, "game.cs"), "w") as f:
            f.write("x")
        subprocess.run("git add -A && git -c user.name=a -c user.email=a@b.c commit -qm x && git push -q origin HEAD", shell=True, cwd=work, check=True, stderr=subprocess.DEVNULL)
        for url in (other, "", "--upload-pack=x", "https://u:tok@github.com/a/b.git"):
            with self.assertRaises(self.DS.DataError):
                self.DS.setup(url)
        keep, self.DS.is_public = self.DS.is_public, lambda u: True
        try:
            with self.assertRaisesRegex(self.DS.DataError, "公开"):
                self.DS.setup(self.remote)
        finally:
            self.DS.is_public = keep
        self.assertIsNone(self.R.shared_root())

    def test_result_keys_cover_qa_record(self):
        """qa_record 新增字段时提醒同步更新导出白名单，免得同事那边悄悄少一列。"""
        src = open(os.path.join(ROOT, "mcp_server.py"), encoding="utf-8").read()
        body = src[src.index('    rec = {"t": round(time.time(), 3)'):src.index("    R.result(s, rec)")]
        head = body[:body.index("job_item = next")]
        keys = set(re.findall(r'"(\w+)": ', head)) | set(re.findall(r'rec\["(\w+)"\] =', body))
        self.assertGreater(len(keys), 15)
        self.assertEqual(keys - set(self.DS.RESULT_KEYS), set())

    def test_console_file_scope(self):
        import console as CON
        self.use("amy")
        self.DS.setup(self.remote)
        root = self.R.data_dir()
        self.assertTrue(CON._safe_file(os.path.join(root, "README.md")))
        self.assertIsNone(CON._safe_file(os.path.join(root, ".git", "config")))
        self.assertIsNone(CON._safe_file(os.path.join(self.base, "amy", "settings.json")))


if __name__ == "__main__":
    unittest.main()
