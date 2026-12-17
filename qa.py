#!/usr/bin/env python3
"""用例层入口（桥 1.5，见 docs/05）：把 profile 里的项目参数和桥命令拼起来，用例只写"做什么"。

    from qa import QA
    qa = QA.connect("<项目>")              # 端口转发 + 连桥 + 等就绪
    qa.doctor()                            # 配置里每个表达式在真机上求值一遍（SDK / 工程改结构时在这里先暴露）
    qa.settle()                            # 关掉所有可关的弹窗
    v = qa.probes()                        # 同一帧的金币 / 体力 / 关号…
    qa.time_shift(days=1)                  # 服务器时间 +1 天（每帧钉住），用完 qa.time_reset()
    s = qa.bi_start(); …; qa.bi_since(s)   # BI 埋点旁路
    qa.force_config_group(guid, 2)         # 强制 AB 组（未实测）
    qa.snippet("return GameManager…;")     # 档 2 代码片段（snippet.py）

命令行：python3 <device-qa>/qa.py [--profile <项目>] [--serial X | --editor] <doctor|popups|settle|probes|perf|time-status|
        time-shift 秒|time-reset|bi-watch 秒|bus-watch 秒|config-group guid 组号|snippet 代码或文件>
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge as B  # noqa: E402
import profile as P  # noqa: E402


class QA:
    def __init__(self, br, prof, device=None):
        self.br = br
        self.prof = prof
        if getattr(br, "storage_config", None) is None and isinstance(prof.get("storage"), dict):
            br.storage_config = prof["storage"]
        self.device = device
        self.session = None   # 经 QA.connect / Session 打开时指向会话

    @classmethod
    def connect(cls, profile_name=None, serial=None, wait_ready=True, device=None, test_account=True):
        """经会话层（session.py）连：占设备 → 按设备分配本地端口 → 转发 → 连桥 → 身份校验；进程退出时释放设备。
        命令行 / 脚本是人或 AI 在测试机上主动跑的，默认 test_account=True、退出时不自动还原（time-shift 这类命令本来就要留着）；
        写操作门禁和自动还原主要给 MCP 服务用（docs/09 §7）。"""
        import atexit
        import session as S
        s = S.Session(P.require_project(profile_name), serial=serial, device=device, test_account=test_account,
                      note=os.path.basename(sys.argv[0])).open(launch=False, wait_ready=wait_ready)
        atexit.register(s.close, False)
        return s.qa

    @classmethod
    def connect_editor(cls, profile_name=None, port=None, wait_s=10, ready_s=0):
        """直连本机 Unity 编辑器 Play Mode 里的桥（不需要手机，不占设备）。核对对面确实是编辑器、适配器对得上。
        只有桥能力：没有装包 / 系统截图 / 杀进程这类设备操作。ready_s > 0 时等到游戏就绪。"""
        prof = P.load(P.require_project(profile_name))
        bcfg = prof.get("bridge") or {}
        br = B.Bridge(port=port or bcfg.get("device_port") or B.PORT)
        ping = br.connect(wait_s=wait_s)
        if not ping.get("editor"):
            br.close()
            raise RuntimeError(f"{br.addr[0]}:{br.addr[1]} 上的桥不在编辑器里（多半是 adb 转发到了手机），先 adb forward --remove tcp:{br.addr[1]}")
        want = bcfg.get("adapter")
        if want and ping.get("adapter") != want:
            br.close()
            raise RuntimeError(f"连到的编辑器跑的是 {ping.get('adapter')}，不是 {want}：关掉别的工程的 Play Mode，或看括号里的原因改适配器")
        if ready_s:
            br.wait_ready(timeout_s=ready_s)
        return cls(br, prof)

    def _cfg(self, key):
        c = self.prof.get(key)
        if not isinstance(c, dict):
            raise KeyError(f"配置 {self.prof['name']} 里没有 {key}（合并链：{' → '.join(self.prof['_chain'])}）")
        return {k: v for k, v in c.items() if k != "doc"}

    # ---------- 自检 ----------
    def doctor(self):
        """把配置里所有表达式在真机上求值一遍，返回 [(项, 通过, 说明)]。不改任何状态（bus 会订阅后立即退订）。"""
        r = []

        def check(name, fn):
            try:
                r.append((name, True, fn()))
            except Exception as e:  # noqa: BLE001
                r.append((name, False, str(e)))

        if "probes" in self.prof:
            res = self.br.probe(self.prof["probes"])
            for k in self.prof["probes"]:
                if k in res.get("errors", {}):
                    r.append(("probe." + k, False, res["errors"][k]))
                else:
                    r.append(("probe." + k, True, json.dumps(res["values"].get(k), ensure_ascii=False)[:120]))
        if "time" in self.prof:
            t = self._cfg("time")
            check("time.field", lambda: json.dumps(self.br.reflect(f"{t['owner']}.{t['field']}", depth=0)["value"]))
            if t.get("now"):
                check("time.now", lambda: json.dumps(self.br.reflect(t["now"], depth=0)["value"]))
        if "bi" in self.prof:
            b = self._cfg("bi")
            check("bi.queue", lambda: self.br.reflect(b["queue"], depth=0)["type"])
            if b.get("lock"):
                check("bi.lock", lambda: self.br.reflect(b["lock"], depth=0)["type"])
        if "bus" in self.prof:
            def bus_check():
                st = self.br.bus("start", config=self._cfg("bus"))
                self.br.bus("stop")
                if not st["subscribed"]:
                    raise RuntimeError("一个事件类型都没订上：" + json.dumps(st["failed"], ensure_ascii=False))
                return f"订阅 {st['subscribed']} 类，失败 {len(st['failed'])}，跳过值类型 {st['skipped_value_types']}"
            check("bus", bus_check)
        if "ui" in self.prof:
            check("ui.popups", lambda: ", ".join(f"{p['name']}{'(keep)' if p['keep'] else ''}" for p in self.popups()) or "（当前没有弹窗）")
        if "config_hub" in self.prof:
            check("config_hub.status", lambda: f"{len(self.br.reflect(self._cfg('config_hub')['status'], depth=1)['value'] or {})} 项")
        return r

    # ---------- UI ----------
    def popups(self):
        return self.br.ui(self._cfg("ui"), "popups")["popups"]

    def close_popup(self, name=None):
        return self.br.ui(self._cfg("ui"), "close", name=name)

    def settle(self, max_close=20, wait_s=0.6):
        """一次关一个、等动画一会儿，直到没有可关的；返回关闭记录。关不掉的（closed=false）记下来但不死循环。"""
        log, stuck = [], set()
        for _ in range(max_close):
            r = self.close_popup()
            if not r.get("name"):
                break
            log.append(r)
            if not r.get("closed"):
                if r["name"] in stuck:
                    break
                stuck.add(r["name"])
            time.sleep(wait_s)
        return log

    # ---------- 数值 ----------
    def probes(self, names=None):
        ps = self.prof.get("probes") or {}
        if names:
            ps = {k: ps[k] for k in names}
        res = self.br.probe(ps)
        if res.get("errors"):
            raise B.BridgeError("probe_failed", json.dumps(res["errors"], ensure_ascii=False))
        return res["values"]

    def config_table(self, name):
        """读工程里的配置表产物（profile.config_tables 目录下的 JSON，可在子目录），返回行列表。name 不带扩展名，如 tbitem；对象型文件写 表.节。"""
        return P.config_rows(P.config_base(self.prof), name[:-5] if name.endswith(".json") else name)

    # ---------- 时间 ----------
    def time_shift(self, seconds=0, days=0, hours=0):
        """相对真实服务器时间的总偏移（不是累加）。偏移字段每帧钉住；记得 time_reset()。"""
        return self.br.time(self._cfg("time"), "shift", seconds=seconds + days * 86400 + hours * 3600)

    def time_reset(self):
        return self.br.time(self._cfg("time"), "reset")

    def time_status(self):
        return self.br.time(self._cfg("time"), "status")

    # ---------- BI / 事件总线 ----------
    def bi_start(self):
        return self.br.bi("start", config=self._cfg("bi"))["next"]

    def bi_since(self, since=0):
        return self.br.bi("since", since=since)

    def bi_stop(self):
        return self.br.bi("stop")

    def bi_wait(self, name_prefix, since=0, timeout_s=10):
        """等一条事件名以 name_prefix 开头（如 "ItemChange" 子串）的新 BI。"""
        deadline = time.time() + timeout_s
        while True:
            for e in self.bi_since(since)["events"]:
                if e.get("name", "").startswith(name_prefix) or name_prefix in e.get("name", ""):
                    return e
            if time.time() >= deadline:
                return None
            time.sleep(0.3)

    def bus_start(self):
        return self.br.bus("start", config=self._cfg("bus"))

    def bus_since(self, since=0):
        return self.br.bus("since", since=since)

    def bus_stop(self):
        return self.br.bus("stop")

    # ---------- 性能 ----------
    def perf_reset(self):
        return self.br.perf("reset")

    def perf(self):
        r = {"bridge": self.br.perf("sample")}
        if self.device is not None and hasattr(self.device, "perf"):
            try:
                r["system"] = self.device.perf(self.prof["package"])
            except Exception as e:  # noqa: BLE001
                r["system"] = {"error": str(e)}
        return r

    # ---------- 配置 / AB 组 ----------
    def force_config_group(self, guid, group, fetch_wait_s=15):
        """【未实测】强制某个远程配置模块的 AB 组（按框架层配置 config_hub 段）：写固化分组 → 本地没有该组缓存就拉 → LoadConfig 让本进程生效。只在测试账号用。"""
        c = self._cfg("config_hub")
        fill = lambda s: s.replace("{guid}", str(guid)).replace("{group}", str(int(group)))  # noqa: E731
        self.br.storage_set(fill(c["group_path"]), int(group))
        has = lambda: bool(self.br.reflect(fill(c["has_cache"]), depth=0)["value"])  # noqa: E731
        fetched = False
        if not has():
            self.br.reflect(c["fetch"], depth=0)
            fetched = True
            deadline = time.time() + fetch_wait_s
            while not has() and time.time() < deadline:
                time.sleep(0.5)
        if not has():
            return {"ok": False, "fetched": fetched, "note": f"组 {group} 在本地没有缓存，拉取后仍没有（服务器上可能没有这个组）"}
        self.br.reflect(fill(c["load"]), depth=0)
        return {"ok": True, "fetched": fetched}

    # ---------- 档 2 ----------
    def snippet(self, code, input=None, **kw):
        import snippet as S
        kw.setdefault("prof", self.prof)
        return S.run(self.br, code, input=input, **kw)


def _print(x):
    print(json.dumps(x, ensure_ascii=False, indent=2, default=str))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", help="项目名；不给就用 DEVICE_QA_PROJECT，或唯一能找到的项目")
    ap.add_argument("--serial")
    ap.add_argument("--editor", action="store_true", help="连本机 Unity 编辑器 Play Mode 里的桥，不需要手机")
    ap.add_argument("cmd")
    ap.add_argument("rest", nargs="*")
    a = ap.parse_args()
    try:
        qa = QA.connect_editor(a.profile, ready_s=180) if a.editor else QA.connect(P.require_project(a.profile), a.serial)
    except Exception as e:  # noqa: BLE001
        print("环境问题：", e)
        sys.exit(2)
    c, rest = a.cmd, a.rest
    if c == "doctor":
        bad = 0
        for name, ok, note in qa.doctor():
            bad += not ok
            print(f"{'通过' if ok else '失败'}  {name}  {note}")
        sys.exit(1 if bad else 0)
    elif c == "popups":
        _print(qa.popups())
    elif c == "settle":
        _print(qa.settle())
    elif c == "probes":
        _print(qa.probes(rest or None))
    elif c == "perf":
        _print(qa.perf())
    elif c == "time-status":
        _print(qa.time_status())
    elif c == "time-shift":
        _print(qa.time_shift(float(rest[0])))
    elif c == "time-reset":
        _print(qa.time_reset())
    elif c in ("bi-watch", "bus-watch"):
        start, since, stop = (qa.bi_start, qa.bi_since, qa.bi_stop) if c == "bi-watch" else (qa.bus_start, qa.bus_since, qa.bus_stop)
        s = start()
        cur = s if isinstance(s, int) else s.get("next", 0)
        if not isinstance(s, int):
            print(json.dumps(s, ensure_ascii=False))
        end = time.time() + float(rest[0] if rest else 30)
        while time.time() < end:
            r = since(cur)
            for e in r["events"]:
                print(json.dumps(e, ensure_ascii=False))
            cur = r["next"]
            time.sleep(0.5)
        stop()
    elif c == "config-group":
        _print(qa.force_config_group(rest[0], int(rest[1])))
    elif c == "snippet":
        src = open(rest[0], encoding="utf-8").read() if os.path.isfile(rest[0]) else rest[0]
        _print(qa.snippet(src))
    else:
        ap.error("未知命令 " + c)


if __name__ == "__main__":
    main()
