#!/usr/bin/env python3
"""离线测试（不需要真机）：假桥 + 假设备，验证会话层的租约 / 端口 / 身份校验 / 写操作门禁 / 还原栈，以及 MCP 协议面。

    python3 tests/test_offline.py -v
"""
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TMP = tempfile.mkdtemp(prefix="device_qa_test_")
os.environ["DEVICE_QA_HOME"] = os.path.join(TMP, "home")
os.environ["DEVICE_QA_PORT_BASE"] = str(37200 + os.getpid() % 500)
FIXTURE_PROFILES = os.path.join(HERE, "fixtures", "profiles")
os.environ["DEVICE_QA_PROFILES"] = FIXTURE_PROFILES   # 项目配置只用夹具 demo.json
os.environ["DEVICE_QA_NO_AUTODISCOVER"] = "1"        # 不去当前 git 仓库里找项目配置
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
            data = {"bridge": "1.7", "adapter": self.adapter, "app_id": "com.example.demo", "features": self.features, "screen": "1220x2712"}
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
        return {"id": req["id"], "ok": True, "data": data}

    def stop(self):
        self.alive = False
        self.srv.close()


_BRIDGES = {}   # 本地端口 → 假桥；同端口再 forward 时复用（真 adb 是覆盖原转发）


class FakeDevice:
    """模拟 adb forward：forward(本地端口) 时在该端口起一个假桥。"""

    def __init__(self, serial, adapter="Demo", locked=False, foreground=True):
        self.serial, self.adapter, self.locked, self.fg = serial, adapter, locked, foreground
        self.package = "com.example.demo"
        self.fb = None
        self.taps = []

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
        self.assertLessEqual(len(tools), 34, "工具数量控制在 30 个左右（qa_record 加入后 33 个）")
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
        self.assertEqual((demo["confirmed"], demo["unconfirmed"]), (1, 2))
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

    def ai(self, name, **a):
        """模拟 AI 经 MCP 调工具（不经过控制台）。"""
        r = self.M.call_tool(name, a)
        return json.loads(r["content"][-1]["text"])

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

    def test_lease_release_only_dead(self):
        S.acquire_lease("devLease", "tok-live", "demo")                               # 本进程持有：仍然有效
        st, r = self.post("/api/lease/release", {"serial": "devLease"})
        self.assertEqual(st, 409)
        S.release_lease("devLease", "tok-live")


if __name__ == "__main__":
    unittest.main()
