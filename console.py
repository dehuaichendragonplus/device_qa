#!/usr/bin/env python3
"""device-qa 控制台：AI 自动化测试的后台控制室 + 监控室（浏览器打开）。

    python3 console.py                 # 默认 http://127.0.0.1:8765 ，自动打开浏览器
    python3 console.py --port 9000 --no-browser

- 监控室：设备墙、在跑的 AI 客户端、所有会话（AI 开的、控制台开的、历史的）及其实时时间线 / 截图 / 测试结论。
- 测试台账：所有会话的测试结论汇总，按项目 / 功能 / 结论 / 版本 / 机型 / 时间筛选；问题登记处理状态与 Jira 号；导出 CSV。
- 设置：全局设置（settings.json）、项目配置、功能说明书、配置仓库、MCP 接入（生成通用配置 / 注册到 Agent）、设备占用。
- 手动操作：开会话、看画面点按滑动、UI 树、GM、日志、探针、BI、存档、配置表、按参数生成表单调用任意 MCP 工具。

数据来源：AI 的 MCP 进程把每次调用实时写进会话产物目录（record.py），控制台只读这些文件，不经过也不干扰 AI 的会话。
Windows 与 macOS 通用，只用 Python 3 标准库。只监听 127.0.0.1；POST 校验 Origin / Host / Content-Type，防止别的网页跨站调用本机。
"""
import argparse
import re
import json
import mimetypes
import os
import shutil
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_real_stdout = sys.stdout
import mcp_server as M  # noqa: E402  （导入时会把 sys.stdout 指到 stderr，控制台不走 stdio 协议，改回来）
import profile as P  # noqa: E402
import record as R  # noqa: E402
import session as S  # noqa: E402
import settings as SET  # noqa: E402
import wireless as W  # noqa: E402
import jobs as J  # noqa: E402
import report as RP  # noqa: E402
import basemerge as BM  # noqa: E402
import confirm as CF  # noqa: E402
import caps as CAP  # noqa: E402
import dryrun as DR  # noqa: E402
import jiraflow as JF  # noqa: E402
import updater as U  # noqa: E402
import datasync as DS  # noqa: E402

sys.stdout = _real_stdout
WEB = os.path.join(HERE, "web")
VERSION = M.VERSION
BOOT_ID = os.urandom(6).hex()   # 每次启动换一个：页面据此知道后端已换成新代码
_RELOAD = {"pending": False, "go": False}


def _py_mtime():
    """后端代码（本目录下的 .py）最后修改时间。"""
    out = 0.0
    for n in os.listdir(HERE):
        if n.endswith(".py"):
            try:
                out = max(out, os.path.getmtime(os.path.join(HERE, n)))
            except OSError:
                pass
    return out


def _web_mtime():
    return max((os.path.getmtime(os.path.join(WEB, n)) for n in ("console.html", "console.js") if os.path.isfile(os.path.join(WEB, n))), default=0)


def _open_sessions():
    with M.SESSIONS_LOCK:
        return [k for k, v in M.SESSIONS.items() if not getattr(v, "closed", False)]


def _reload_watch(srv):
    """后端代码改了就自动重启进程加载新代码；控制台开着真机会话时先不重启（重启会结束会话并还原），会话都关了再重启。"""
    base = _py_mtime()
    while True:
        time.sleep(1)
        cur = _py_mtime()
        if cur <= base:
            continue
        time.sleep(0.8)   # 编辑器 / git 可能连续写多个文件
        if _open_sessions():
            if not _RELOAD["pending"]:
                print("[reload] 后端代码已改，控制台还开着真机会话，关掉会话后自动重启", flush=True)
            _RELOAD["pending"] = True
            continue
        try:   # 改坏了的代码不重启，免得起不来；修好后再改一次会重新检测
            import py_compile
            for n in os.listdir(HERE):
                if n.endswith(".py"):
                    py_compile.compile(os.path.join(HERE, n), doraise=True)
        except py_compile.PyCompileError as e:
            print(f"[reload] 后端代码有语法错误，不重启：{e.msg}", flush=True)
            base = _py_mtime()
            continue
        print("[reload] 后端代码已改，重启加载新代码……", flush=True)
        _RELOAD["go"] = True
        srv.shutdown()
        return


def boot_info(q=None):
    return {"boot": BOOT_ID, "web": _web_mtime(), "reload_pending": _RELOAD["pending"], "version": U.version()}


# ---------------------------------------------------------------- 工具更新（GitHub 上有新版本时页面顶部提示，一键更新）
_UPDATING = threading.Lock()


def update_status(q=None):
    """上次检查结果（后台定时检查）；?force=1 立即联网检查。"""
    force = (_q1(q or {}, "force") or "") in ("1", "true")
    r = None if force else U.cached()
    if r is None:
        r = U.check(fetch=True)
    return {"update": r, "open_sessions": len(_open_sessions()), "interval_hours": SET.get("update_check_hours")}


def update_apply(b=None):
    """快进拉取工具和配置仓库。后端 .py 变了由 _reload_watch 自动重启（开着真机会话时等会话结束）。"""
    if not _UPDATING.acquire(blocking=False):
        raise ApiError("正在更新，请稍等", 409)
    try:
        r = U.apply(include_repos=(b or {}).get("repos", True) is not False)
    finally:
        _UPDATING.release()
    r["open_sessions"] = len(_open_sessions())
    r["reload_pending"] = bool(r["restart"] and r["open_sessions"])
    return r


class ApiError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------- 调 MCP 工具（手动操作）
def tools_meta():
    return [{"name": n, "title": t["title"], "description": t["desc"], "schema": t["schema"], "read_only": t["annotations"]["readOnlyHint"]}
            for n, t in M.TOOLS.items()]


def call(name, args):
    """调 MCP 工具，转成网页好用的形状：{ok, result} / {ok:false, code, error, hint, next_tools}；截图转 data URL。"""
    r = M.call_tool(name, args or {})
    content = r.get("content") or []
    if r.get("isError"):
        try:
            return json.loads(content[0]["text"])
        except (IndexError, KeyError, ValueError):
            return {"ok": False, "code": "internal", "error": str(r)}
    img = next((c for c in content if c.get("type") == "image"), None)
    texts = [c["text"] for c in content if c.get("type") == "text"]
    body = None
    if texts:
        try:
            body = json.loads(texts[-1])
        except ValueError:
            body = texts[-1]
    if img:
        return {"ok": True, "image": f"data:{img['mimeType']};base64,{img['data']}", "result": body}
    return {"ok": True, "result": body}


# ---------------------------------------------------------------- 监控室
def monitor():
    sessions = R.list_sessions()
    agents = _dedupe_agents(R.list_agents(60))
    today = time.strftime("%Y%m%d")
    for s in sessions:   # 进行中的会话：最近一次操作 / 最近一次记结论的时间（台账页「AI 正在执行」提示用）
        if s.get("state") == "running" and s.get("out_dir"):
            def mt(*names):
                ts = [os.path.getmtime(os.path.join(s["out_dir"], n)) for n in names if os.path.isfile(os.path.join(s["out_dir"], n))]
                return max(ts) if ts else None
            s["last_op"] = mt("flow.jsonl", "events.jsonl")
            s["last_record"] = mt("results.jsonl")
    leases = []
    try:
        for fn in os.listdir(os.path.join(S.STATE_DIR, "leases")):
            if fn.endswith(".json"):
                info = S.lease_info(fn[:-5])
                if info:
                    leases.append(info)
    except OSError:
        pass
    act = [j for j in J.list_jobs(limit=300) if j.get("status") in J.ACTIVE]
    rows = _job_rows() if act else {}
    return {"sessions": sessions, "agents": agents, "leases": leases, "now": time.time(), "out_root": R.out_root(),
            "jobs": [_job_brief(j, rows, sessions) for j in act],
            "stats": {"running": sum(1 for s in sessions if s["state"] == "running"),
                      "interrupted": sum(1 for s in sessions if s["state"] == "interrupted"),
                      "today": sum(1 for s in sessions if time.strftime("%Y%m%d", time.localtime(s.get("started") or 0)) == today),
                      "agents_alive": sum(1 for a in agents if a.get("alive")),
                      "ledger_sig": R.ledger_sig()}}


def _dedupe_agents(agents):
    """同一进程（host + pid）重复登记的客户端只留最新一条（控制台自己每次重连都会登记一次）。"""
    out, seen = [], set()
    for a in agents:
        k = (a.get("host"), a.get("pid"), a.get("name")) if a.get("pid") else ("key", a.get("key"))
        if k in seen:
            continue
        seen.add(k)
        out.append(a)
    return out


def session_detail(sid, since_events=0, since_flow=0):
    d = R.find_session_dir(sid)
    if not d:
        raise ApiError(f"找不到会话 {sid}（产物目录 {R.out_root()}）", 404)
    meta = R.session_info(d, light=False)
    events, ne = R.read_jsonl(os.path.join(d, "events.jsonl"), since_events)
    flow, nf = R.read_jsonl(os.path.join(d, "flow.jsonl"), since_flow)
    results = [R.with_evidence(d, r) for r in R.read_jsonl(os.path.join(d, "results.jsonl"))[0]]
    rec_jobs = {r.get("job_id") for r in results if r.get("job_id")}   # 这个会话里记过结论的任务
    meta["jobs"] = [{k: j.get(k) for k in ("id", "title", "status", "version")} for j in _all_jobs(meta.get("project"), None, 100)
                    if j.get("kind") in J.TESTLIKE and (j["id"] in rec_jobs or J.session_linked(j, meta))]
    images = sorted((f for f in meta.get("files", []) if f.lower().endswith((".png", ".jpg", ".jpeg"))),
                    key=lambda f: os.path.getmtime(os.path.join(d, f)))
    if meta.get("shared"):   # 同事的会话：只同步了结论和问题截图
        ed = os.path.join(d, "evidence")
        images = [os.path.join("evidence", f) for f in sorted(os.listdir(ed))] if os.path.isdir(ed) else []
    return {"meta": meta, "events": events, "events_next": ne, "flow": flow, "flow_next": nf, "results": results,
            "images": [os.path.join(d, f) for f in images]}


def agent_detail(key, since=0):
    base = os.path.join(R.out_root(), "_agents", os.path.basename(key))
    meta = R.read_json(os.path.join(base, "agent.json"))
    if not meta:
        raise ApiError("找不到这个客户端进程", 404)
    events, n = R.read_jsonl(os.path.join(base, "events.jsonl"), since)
    return {"meta": meta, "events": events, "next": n}


# ---------------------------------------------------------------- 测试台账
def ledger_query(q):
    rows = R.ledger()
    f = {k: (q.get(k) or [""])[0].strip() for k in ("project", "feature", "verdict", "issue", "version", "model", "text", "since", "until", "session",
                                                   "test_version", "tp", "job", "tester")}
    if f["tester"]:
        rows = [r for r in rows if f["tester"] in (r.get("tester"), r.get("machine"))]
    if f["test_version"]:   # 版本测试：测试任务带的版本号，或包版本号相同
        rows = [r for r in rows if f["test_version"] in (r.get("test_version"), r.get("app_version"))]
    if f["tp"]:
        rows = [r for r in rows if r.get("id") == f["tp"]]
    if f["job"]:
        rows = [r for r in rows if r.get("job_id") == f["job"]]
    if f["project"]:
        rows = [r for r in rows if r.get("project") == f["project"]]
    if f["feature"]:
        rows = [r for r in rows if (r.get("feature") or "") == f["feature"]]
    if f["verdict"]:
        want = set(f["verdict"].split(","))
        rows = [r for r in rows if r.get("verdict") in want]
    if f["issue"]:
        want = set(f["issue"].split(","))
        rows = [r for r in rows if (r.get("issue") or {}).get("status", "none") in want]
    if f["version"]:
        rows = [r for r in rows if f["version"] in f"{r.get('app_version') or ''} {r.get('app_code') or ''}"]
    if f["model"]:
        rows = [r for r in rows if f["model"].lower() in f"{r.get('model') or ''} {r.get('serial') or ''}".lower()]
    if f["session"]:
        rows = [r for r in rows if r.get("session_id") == f["session"]]
    for key, cmp in (("since", lambda t, x: t >= x), ("until", lambda t, x: t < x + 86400)):
        if f[key]:
            try:
                x = time.mktime(time.strptime(f[key], "%Y-%m-%d"))
                rows = [r for r in rows if cmp(r.get("t") or 0, x)]
            except ValueError:
                pass
    if f["text"]:
        words = f["text"].lower().split()
        rows = [r for r in rows if all(w in json.dumps(r, ensure_ascii=False).lower() for w in words)]
    return rows


def ledger_payload(q):
    all_rows = R.ledger()
    rows = ledger_query(q)
    facets = {"project": sorted({r.get("project") for r in all_rows if r.get("project")}),
              "feature": sorted({r.get("feature") for r in all_rows if r.get("feature")}),
              "version": sorted({r.get("app_version") for r in all_rows if r.get("app_version")}, reverse=True),
              "tester": sorted({r.get("tester") for r in all_rows if r.get("tester")})}
    summary = {}
    for r in rows:
        summary[r.get("verdict")] = summary.get(r.get("verdict"), 0) + 1
    open_issues = sum(1 for r in rows if (r.get("issue") or {}).get("status") == "open")
    history = {}
    for r in all_rows:   # 同一测试点的历次结论（台账里点开看回归）
        history.setdefault(f"{r.get('project')}|{r.get('id')}", []).append(
            {"t": r.get("t"), "verdict": r.get("verdict"), "app_version": r.get("app_version"), "session_id": r.get("session_id"), "uid": r.get("uid")})
    for r in rows:
        r["history"] = history.get(f"{r.get('project')}|{r.get('id')}", [])[:20]
    return {"rows": rows[:2000], "count": len(rows), "summary": summary, "open_issues": open_issues, "facets": facets,
            "issue_status": R.ISSUE_STATUS, "total": len(all_rows), "stats": ledger_stats(rows)}


STAT_DIMS = {"project": "项目", "feature": "功能", "app_version": "包版本", "model": "机型", "agent": "执行者", "tester": "测试人"}
JUDGED = ("pass", "fail", "mismatch")   # 通过率 = 通过 / (通过 + 失败 + 不一致)；观察、受阻、跳过不计入


def _bucket(rows):
    c = {}
    for r in rows:
        c[r.get("verdict")] = c.get(r.get("verdict"), 0) + 1
    judged = sum(c.get(v, 0) for v in JUDGED)
    return {"total": len(rows), "counts": c, "judged": judged,
            "pass_rate": round(c.get("pass", 0) / judged, 4) if judged else None,
            "problems": sum(c.get(v, 0) for v in R.PROBLEM_VERDICTS),
            "open_issues": sum(1 for r in rows if (r.get("issue") or {}).get("status") == "open")}


def ledger_stats(rows):
    """台账看板：总览、按维度分组、按天趋势、问题处理进度。都基于当前筛选结果。"""
    out = {"overall": _bucket(rows), "dims": {}, "days": [], "issues": {}}
    for dim, title in STAT_DIMS.items():
        groups = {}
        for r in rows:
            groups.setdefault(r.get(dim) or "（未填）", []).append(r)
        items = [{"key": k, **_bucket(v)} for k, v in groups.items()]
        items.sort(key=lambda x: (-x["problems"], -x["total"], str(x["key"])))
        out["dims"][dim] = {"title": title, "items": items[:30], "more": max(0, len(items) - 30)}
    days = {}
    for r in rows:
        days.setdefault(time.strftime("%Y-%m-%d", time.localtime(r.get("t") or 0)), []).append(r)
    out["days"] = [{"day": d, **_bucket(days[d])} for d in sorted(days)[-30:]]
    for r in rows:
        st = (r.get("issue") or {}).get("status")
        if st:
            out["issues"][st] = out["issues"].get(st, 0) + 1
    return out


# ---------------------------------------------------------------- 需求情报（功能说明书可视化 + 台账覆盖）
def _coverage(project, version=None, platform=None, rows=None):
    """台账里该项目每个测试点 id 的历次结论（新的在前）。给了 version 只算这个版本的（测试任务带的版本，或包版本号相同）；
    给了 platform（android / ios）只算在该平台设备上测的。"""
    cov = {}
    for r in rows if rows is not None else R.ledger():
        if (r.get("project") == project and (not version or version in (r.get("test_version"), r.get("app_version")))
                and (not platform or (r.get("platform") or "").lower() == platform)):
            cov.setdefault(r.get("id"), []).append({"t": r.get("t"), "verdict": r.get("verdict"), "feature": r.get("feature"),
                                                     "app_version": r.get("app_version"), "platform": r.get("platform"),
                                                     "uid": r.get("uid"), "session_id": r.get("session_id"),
                                                     "human": bool(r.get("retest"))})
    return cov


def is_tested(last):
    """统一的「已测」口径（版本页 / 功能库 / 需求卡共用）：有结论，且不是 AI 没测的「跳过」（人工接手过的跳过算已测）。"""
    return bool(last) and (last.get("verdict") != "skip" or bool(last.get("human")))


def _tp_cov(tp_id, feature, cov):
    hist = [h for h in cov.get(tp_id, []) if not h.get("feature") or h.get("feature") == feature]
    return {"last": hist[0] if hist else None, "runs": len(hist), "history": hist[:10]}


def intel_project(project):
    if not project:
        raise ApiError("缺项目名")
    cov = _coverage(project)
    feats, pending, incons = [], [], []
    for f in P.list_features(project):
        if f.get("error"):
            feats.append({"name": f["name"], "error": f["error"], "path": f.get("path")})
            continue
        try:
            b = P.load_feature(project, f["name"])
        except Exception as e:  # noqa: BLE001
            feats.append({"name": f["name"], "error": str(e)})
            continue
        tps = b.get("test_points") or []
        tested = {"total": len(tps), "tested": 0, "skipped": 0, "last": {}}
        for tp in tps:
            c = _tp_cov(tp.get("id"), b["name"], cov)
            if c["last"]:
                if is_tested(c["last"]):
                    tested["tested"] += 1
                else:
                    tested["skipped"] += 1
                v = c["last"]["verdict"]
                tested["last"][v] = tested["last"].get(v, 0) + 1
        fields = b.get("fields") or {}
        for it in b.get("inconsistencies") or []:
            incons.append({"feature": b["name"], "title": b.get("title"), "item": it["value"], "kind": it["kind"], "resolved": it["resolved"]})
        for k in b.get("unconfirmed") or []:   # 只有期望类字段算待确认；操作类字段跑一遍就知道对不对
            v = fields.get(k) or {}
            pending.append({"feature": b["name"], "title": b.get("title"), "field": k, "source": v.get("source"), "ref": v.get("ref"),
                            "review": P.review_of(v)})
        feats.append({"name": b["name"], "title": b.get("title"), "status": b.get("status"), "updated_in": b.get("updated_in"), "doc": (b.get("doc") or "")[:240],
                      "is_map": b["name"] == "app_map", "fields_total": len([k for k in fields if not k.endswith("_doc")]),
                      "confirmed": len(b.get("confirmed") or []), "config": len(b.get("config") or []), "impl": len(b.get("impl") or []),
                      "unconfirmed": len(b.get("unconfirmed") or []), "reference": len(b.get("reference") or []),
                      "inconsistency_counts": b.get("inconsistency_counts") or {}, "tp_basis": b.get("test_point_basis") or {},
                      "coverage": tested, "probes": len(b.get("probes") or {}), "config_warnings": b.get("config_warnings") or [],
                      "path": b.get("path")})
    tot = {"features": len([f for f in feats if not f.get("is_map")]), "test_points": 0, "tested": 0, "skipped": 0, "basis": {}, "last": {},
           "fields_confirmed": 0, "fields_config": 0, "fields_unconfirmed": 0}
    for f in feats:
        if f.get("error"):
            continue
        tot["test_points"] += f["coverage"]["total"]
        tot["tested"] += f["coverage"]["tested"]
        tot["skipped"] += f["coverage"].get("skipped", 0)
        tot["fields_confirmed"] += f["confirmed"]
        tot["fields_config"] += f["config"]
        tot["fields_unconfirmed"] += f["unconfirmed"]
        for k, v in f["tp_basis"].items():
            tot["basis"][k] = tot["basis"].get(k, 0) + v
        for k, v in f["coverage"]["last"].items():
            tot["last"][k] = tot["last"].get(k, 0) + v
    return {"project": project, "features": feats, "totals": tot, "pending": pending, "inconsistencies": incons,
            "inconsistency_kinds": P.INCONSISTENCY_KINDS, "dirs": P.feature_dirs(project)}


def intel_feature(project, name, version=None):
    try:
        b = P.load_feature(project, name, version or None)
    except Exception as e:  # noqa: BLE001
        raise ApiError(f"读说明书失败：{e}", 404)
    cov = _coverage(project, version) if version else _coverage(project)
    for tp in b.get("test_points") or []:
        tp["coverage"] = _tp_cov(tp.get("id"), b["name"], cov)
    return {"brief": b}


# ---------------------------------------------------------------- 设置：项目配置 / 功能说明书
def _profile_files():
    """可编辑的配置文件：各配置目录顶层的 *.json（项目配置 + 框架层配置）。"""
    out = []
    for d in P.profile_dirs():
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".json"):
                p = os.path.join(d, fn)
                item = {"file": fn, "name": fn[:-5], "path": p, "dir": d}
                try:
                    with open(p, encoding="utf-8") as f:
                        raw = json.load(f)
                    item.update(package=raw.get("package"), layer=raw.get("layer"), extends=raw.get("extends"), doc=(raw.get("doc") or "")[:200])
                except (OSError, ValueError) as e:
                    item["error"] = str(e)
                repo = P._repo_of(d)
                if repo:
                    item["repo"] = repo
                # 层级：有 package 的是项目层，没有的是框架层（被同目录的项目配置 extends）
                item["kind"] = "project" if item.get("package") else "framework"
                item["owner"] = os.path.basename(os.path.dirname(d)) if os.path.basename(d) == "profiles" else os.path.basename(d)
                out.append(item)
    for it in out:
        if it["kind"] == "framework":
            it["used_by"] = sorted(x["name"] for x in out if x["dir"] == it["dir"] and x["kind"] == "project"
                                   and it["name"] in (x.get("extends") if isinstance(x.get("extends"), list) else [x.get("extends")]))
    return out


def _backup(path):
    if os.path.exists(path):
        bd = os.path.join(SET.home(), "backups")
        os.makedirs(bd, exist_ok=True)
        dst = os.path.join(bd, time.strftime("%Y%m%d_%H%M%S_") + os.path.basename(path))
        shutil.copy2(path, dst)
        return dst
    return None


def _parse_obj(text):
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise ApiError(f"不是合法 JSON：{e}")
    if not isinstance(obj, dict):
        raise ApiError("顶层必须是 JSON 对象 {…}")
    return obj


def _write_text(path, text):
    tmp = path + ".console.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text if text.endswith("\n") else text + "\n")
    return tmp


def profile_get(path):
    allowed = {x["path"]: x for x in _profile_files()}
    if path not in allowed:
        raise ApiError("不是已知的配置文件", 404)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    merged, err = None, None
    try:
        merged = P.load(path)
    except Exception as e:  # noqa: BLE001
        err = str(e)
    return {"file": allowed[path], "text": text, "merged": merged, "merge_error": err}


def profile_save(path, text):
    allowed = {x["path"] for x in _profile_files()}
    if path not in allowed:
        raise ApiError("只能保存已知的配置文件", 403)
    obj = _parse_obj(text)
    if obj.get("name") and obj["name"] != os.path.basename(path)[:-5]:
        raise ApiError(f"name 字段（{obj['name']}）要和文件名（{os.path.basename(path)[:-5]}）一致")
    tmp = _write_text(path, text)
    try:
        P.load(tmp)   # extends 能不能解析、合并后是否合法
    except Exception as e:  # noqa: BLE001
        os.remove(tmp)
        raise ApiError(f"保存前校验失败，未保存：{e}")
    bak = _backup(path)
    os.replace(tmp, path)
    return {"saved": path, "backup": bak}


def _feature_path(project, name):
    for f in P.list_features(project):
        if f.get("name") == name:
            return f["path"]
    return None


def feature_get(project, name):
    path = _feature_path(project, name)
    if not path:
        raise ApiError("没有这份说明书", 404)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    brief, err = None, None
    try:
        brief = P.load_feature(project, name)
    except Exception as e:  # noqa: BLE001
        err = str(e)
    return {"path": path, "text": text, "brief": brief, "error": err}


def feature_save(project, name, text, create=False):
    import re
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name or ""):
        raise ApiError("功能名只能用字母、数字、下划线、点、横线")
    obj = _parse_obj(text)
    path = _feature_path(project, name)
    if not path:
        if not create:
            raise ApiError("没有这份说明书", 404)
        dirs = P.feature_dirs(project)
        base = next((x for x in dirs if os.path.isdir(x)), None) or (dirs[0] if dirs else None)
        if not base:
            raise ApiError("找不到这个项目的说明书目录")
        os.makedirs(base, exist_ok=True)
        path = os.path.join(base, name + ".json")
    obj.setdefault("name", name)
    bak = _backup(path)
    tmp = _write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) if create else text)
    os.replace(tmp, path)
    try:
        b = P.load_feature(project, name)
        return {"saved": path, "backup": bak, "config_warnings": b.get("config_warnings"),
                "confirmed": len(b.get("confirmed") or []), "unconfirmed": len(b.get("unconfirmed") or [])}
    except Exception as e:  # noqa: BLE001
        return {"saved": path, "backup": bak, "warning": f"已保存，但读取校验报错：{e}"}


# ---------------------------------------------------------------- 设置：MCP 接入 / 配置仓库 / 设备占用
def mcp_info():
    import qa_setup as Q
    e = Q.mcp_entry()
    regs = {}
    for a in Q.AGENTS:
        try:
            r = Q.mcp_registered(a)
            regs[a] = "missing" if r is None else ("registered" if r else "not_registered")
        except Exception as ex:  # noqa: BLE001
            regs[a] = f"error: {ex}"
    return {"entry": e, "command": Q._argv_str([e["command"], *e["args"]]), "config": {"mcpServers": {Q.MCP_NAME: e}},
            "config_path": Q.mcp_config_path(), "config_exists": os.path.exists(Q.mcp_config_path()), "agents": regs}


def repos_info():
    return {"repos": [P.repo_info(r) for r in P.profile_repos()], "home": P.default_repo_home()}


def lease_release(serial):
    info = S.lease_info(serial)
    if not info:
        return {"released": False, "note": "没有占用记录"}
    if info.get("active"):
        raise ApiError("占用仍然有效（进程还在、未到期）：请让占用的一方 session_close，或等它到期。控制台不强抢设备。", 409)
    S.release_lease(serial, info.get("token"))
    return {"released": True, "was": {k: info.get(k) for k in ("project", "pid", "host", "token")}, "why": info.get("why_inactive")}


# ---------------------------------------------------------------- 版本：需求情报 + 测试用例 + 测试任务
def _need(v, what):
    if not v:
        raise ApiError(f"缺{what}")
    return v


def versions_list(project):
    _need(project, "项目名")
    return {"project": project, "versions": P.list_versions(project), "status": P.VERSION_STATUS,
            "features": [{"name": f["name"], "title": f.get("title")} for f in P.list_features(project) if not f.get("error")],
            "dirs": [P.version_home(project)] + [x for x in P.version_dirs(project) if x != P.version_home(project)]}


def version_detail(project, version, platform=None):
    _need(project, "项目名"); _need(version, "版本号")
    platform = (platform or "").lower() or None
    if platform and platform not in J.PLATFORMS:
        raise ApiError(f"平台只能是 {list(J.PLATFORMS)}")
    try:
        m = P.load_version(project, version)
    except FileNotFoundError as e:
        raise ApiError(str(e), 404)
    except ValueError as e:
        raise ApiError(str(e))
    ledger_rows = R.ledger()
    cov = _coverage(project, version, platform, ledger_rows)   # 选了平台：进度、最近结论只算该平台
    pcov = {p: _coverage(project, version, p, ledger_rows) for p in J.PLATFORMS}   # 分平台进度（版本页并排显示）
    pstat = {p: {"tested": 0, "skipped": 0, "last": {}} for p in J.PLATFORMS}
    import configsync as CS
    try:
        fp = CS.tables_fingerprint(project)
        cb = {x["feature"]: x for x in CS.basis_check(project, version, [r["name"] for r in m["requirements"]], fp)["items"]}
    except Exception as e:  # noqa: BLE001
        fp, cb = {"error": str(e)}, {}
    reqs, tot = [], {"requirements": len(m["requirements"]), "test_points": 0, "tested": 0, "skipped": 0, "last": {}, "basis": {}, "pending": 0,
                     "inconsistencies": 0, "inconsistency_kinds": {}, "missing": 0, "observed": 0,
                     "manual": 0, "pending_points": 0, "dryrun": {"ok": 0, "failed": 0}}
    avail = CAP.available(P.load(project))   # 设备还没定：按 adb 连接算能力
    for r in m["requirements"]:
        item = dict(r)
        c = cb.get(r["name"]) or {}
        item["config_basis"] = {"state": c.get("state", "inherited"), "basis": c.get("basis")}
        if r["brief"] == "missing":
            tot["missing"] += 1
            item.update(test_points=[], pending=[], inconsistencies=[], inconsistency_items=[], reference=[])
            reqs.append(item)
            continue
        try:
            b = P.load_feature(project, r["name"], version)
        except Exception as e:  # noqa: BLE001
            item.update(error=str(e), test_points=[], pending=[], inconsistencies=[], inconsistency_items=[], reference=[])
            reqs.append(item)
            continue
        tps = []
        for tp in b.get("test_points") or []:
            c = _tp_cov(tp.get("id"), b["name"], cov)
            by_p = {}
            for p in J.PLATFORMS:
                pl = _tp_cov(tp.get("id"), b["name"], pcov[p])["last"]
                by_p[p] = pl
                if pl:
                    pstat[p]["tested" if is_tested(pl) else "skipped"] += 1
                    pstat[p]["last"][pl["verdict"]] = pstat[p]["last"].get(pl["verdict"], 0) + 1
            un = CAP.unmet(tp.get("needs"), avail)
            po = J._pending_on(tp, b) if tp.get("basis") == "explore" else None
            if un:
                tot["manual"] += 1
            if po:
                tot["pending_points"] += 1
            dr = tp.get("dryrun") if isinstance(tp.get("dryrun"), dict) else None
            if dr:
                k = "ok" if dr.get("ok") else "manual" if dr.get("manual") else "failed"
                tot["dryrun"][k] = tot["dryrun"].get(k, 0) + 1
            tps.append({"id": tp.get("id"), "title": tp.get("title"), "basis": tp.get("basis"), "kind": tp.get("kind"),
                        "steps": tp.get("steps"), "expect": tp.get("expect"), "note": tp.get("note"),
                        "needs": tp.get("needs") or None, "manual": [x["label"] for x in un] or None, "pending_on": po, "dryrun": dr,
                        "last": c["last"], "runs": c["runs"], "last_by_platform": by_p})
            tot["test_points"] += 1
            tot["basis"][tp.get("basis")] = tot["basis"].get(tp.get("basis"), 0) + 1
            if c["last"]:
                tot["tested" if is_tested(c["last"]) else "skipped"] += 1
                v = c["last"]["verdict"]
                tot["last"][v] = tot["last"].get(v, 0) + 1
        pend = list(b.get("unconfirmed") or [])   # 只算期望类字段
        inc = [{"kind": x["kind"], "item": x["value"], "resolved": x["resolved"]} for x in b.get("inconsistencies") or []]
        conflicts = [x["item"] for x in inc if x["kind"] in P.BLOCKING_KINDS and not x["resolved"]]
        # 观察待定期望的用例（与 confirm.items 的 type=point 同口径）：判据 explore、最近结论 observe、期望没挂到待确认项上
        pend_inc = {str(x.get("item") if isinstance(x, dict) else x) for x in conflicts}
        observed = []
        for tp, t in zip(b.get("test_points") or [], tps):
            ex = tp.get("expect") if isinstance(tp.get("expect"), dict) else {}
            if (tp.get("basis") == "explore" and (t["last"] or {}).get("verdict") == "observe" and ex.get("from_field") not in pend
                    and not (isinstance(ex.get("from_resolution"), str) and ex["from_resolution"] in pend_inc)):
                observed.append(tp.get("title") or tp.get("id"))
        tot["observed"] += len(observed)
        ikc = b.get("inconsistency_counts") or {}
        tot["pending"] += len(pend)
        tot["inconsistencies"] += len(conflicts)
        for k, n in ikc.items():
            tot["inconsistency_kinds"][k] = tot["inconsistency_kinds"].get(k, 0) + n
        ref = list(b.get("reference") or [])
        # 操作类字段（入口 / 造数 / 观察）以实测为准：这个需求有用例真的跑出了结论（不是受阻 / 跳过），就算实测过
        ran = any(t["last"] and t["last"].get("verdict") not in ("blocked", "skip") for t in tps)
        item.update(title=r.get("title") or b.get("title"), brief_title=b.get("title"), doc=(b.get("doc") or "")[:300], status=b.get("status"),
                    test_points=tps, pending=pend, inconsistencies=conflicts, inconsistency_items=inc,
                    inconsistency_counts=ikc, reference=ref, reference_verified=ran, brief_path=b.get("path"),
                    confirmed=len(b.get("confirmed") or []), config=len(b.get("config") or []), unconfirmed=len(b.get("unconfirmed") or []),
                    port=len(b.get("port") or []), impl=len(b.get("impl") or []), is_version=(b.get("source") or {}).get("kind") == "version",
                    stage=b.get("stage"), open_items=P.open_items(b), observed_points=observed,
                    dryrun=DR.summary(b), manual=sum(1 for t in tps if t.get("manual")), pending_points=sum(1 for t in tps if t.get("pending_on")),
                    defaulted=ikc.get("defaulted", 0), change_notes=P._read_json(b["path"]).get("change_notes") if b.get("path") else None)
        reqs.append(item)
    if any(q.get("is_version") and q.get("stage") == "draft" and not q.get("open_items") for q in reqs):
        J.auto_finalize(project, version, "控制台")   # 待确认已清零的草稿自动定稿，不用人点
    rows, sess = _job_rows(), R.list_sessions(shared=True)
    jobs = [_job_brief(j, rows, sess) for j in _all_jobs(project, version, 50)]
    tot["platforms"] = pstat
    tot["config_blocking"] = [q["name"] for q in reqs if (q.get("config_basis") or {}).get("state") in ("mismatch", "missing")]
    return {"version": {k: v for k, v in m.items() if k != "requirements"}, "requirements": reqs, "totals": tot, "jobs": jobs,
            "status": P.VERSION_STATUS, "inconsistency_kinds": P.INCONSISTENCY_KINDS,
            "config": {k: v for k, v in (fp or {}).items() if k != "dir"} if fp else None,
            "platform": platform, "platforms": J.PLATFORMS}


def version_set_status(project, version, status):
    """版本页直接改测试状态：只改 version.json 的 status，其余原样保留；标「测试完成」同样要求测试全部闭环。"""
    _need(project, "项目名"); _need(version, "版本号")
    if status not in P.VERSION_STATUS:
        raise ApiError(f"状态只能是 {list(P.VERSION_STATUS)}")
    try:
        cur = P.load_version(project, version)
    except FileNotFoundError:
        raise ApiError("没有这个版本", 404)
    if status == "tested":
        _check_tested(project, version)
    obj = P._read_json(cur["path"])
    obj["status"] = status
    obj["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    bak = _backup(cur["path"])
    tmp = _write_text(cur["path"], json.dumps(obj, ensure_ascii=False, indent=2))
    os.replace(tmp, cur["path"])
    return {"saved": cur["path"], "backup": bak, "status": status}


def _check_tested(project, version):
    J.settle(project)
    op = J.version_open(project, version)
    if op:
        lines = []
        for o in op[:8]:
            lines.append(f"{o['title']}（{o['status']}" + (f"，{len(o['loose'])} 项没闭环：" + "、".join(
                (x.get("jira") or x.get("id") or x.get("title") or "") + "·" + x["status_name"] for x in o["loose"][:5]) if o["loose"] else "") + "）")
        raise ApiError("还有测试没闭环，不能标「测试完成」：" + "；".join(lines) + "。问题要回归通过关闭，或在台账标「不是问题 / 重复」", 409)


def version_save(project, version, data, create=False):
    _need(project, "项目名")
    try:
        P.check_name("版本号", version or "")
    except ValueError as e:
        raise ApiError(str(e))
    if not isinstance(data, dict):
        raise ApiError("版本内容应是对象")
    if data.get("status") and data["status"] not in P.VERSION_STATUS:
        raise ApiError(f"状态只能是 {list(P.VERSION_STATUS)}")
    if data.get("status") == "tested":   # 还有测试没跑完 / 问题没回归闭环，版本不能标「测试完成」
        _check_tested(project, version)
    reqs = []
    for r in data.get("requirements") or []:
        r = {"name": r} if isinstance(r, str) else {k: v for k, v in dict(r).items() if k in ("name", "title", "jira", "owner", "note", "doc")}
        try:
            P.check_name("需求名", r.get("name") or "")
        except ValueError as e:
            raise ApiError(str(e))
        if r["name"] in [x["name"] for x in reqs]:
            raise ApiError(f"需求 {r['name']} 重复了")
        reqs.append(r)
    keep = {}
    try:
        cur = P.load_version(project, version)
        if create:
            raise ApiError(f"版本 {version} 已存在", 409)
        path = cur["path"]
        keep = {k: cur[k] for k in ("merged_at", "merged_features") if cur.get(k)}   # 合入基础说明书的记录不随编辑丢
    except FileNotFoundError:
        if not create:
            raise ApiError("没有这个版本", 404)
        try:
            P.load(project)
        except Exception as e:  # noqa: BLE001
            raise ApiError(f"项目 {project} 不存在：{e}", 404)
        home = P.version_home(project, version)
        if not home:
            raise ApiError("找不到这个项目的说明书目录")
        path = os.path.join(home, "version.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
    obj = {"version": version, "title": data.get("title") or "", "status": data.get("status") or "planning",
           "release_date": data.get("release_date") or "", "doc": data.get("doc") or "", "requirements": reqs,
           "updated": time.strftime("%Y-%m-%d %H:%M:%S")} | keep
    bak = _backup(path)
    tmp = _write_text(path, json.dumps(obj, ensure_ascii=False, indent=2))
    os.replace(tmp, path)
    out = {"saved": path, "backup": bak}
    return out


def _all_jobs(project=None, version=None, limit=200):
    """本机任务 + 数据仓库里同事跑完的任务（新的在前）。"""
    out = J.list_jobs(project, version, limit) + J.shared_jobs(project, version)
    return sorted(out, key=lambda j: j.get("created") or 0, reverse=True)[:limit]


def _job_rows():
    rows = {}
    for r in R.ledger():
        if r.get("job_id"):
            rows.setdefault(r["job_id"], []).append(r)
    return rows


def _job_sessions(j, sessions=None, rows=None):
    sessions = R.list_sessions(shared=True) if sessions is None else sessions
    rows = _job_rows().get(j["id"], []) if rows is None else rows
    keep = ("session_id", "state", "serial", "model", "platform", "app_version", "started", "closed_at", "last_activity", "steps", "results", "job_id")
    return [{k: m.get(k) for k in keep} for m in J.sessions_of(j, sessions, rows)]


def _job_brief(j, rows=None, sessions=None):
    pg = J.progress(j, (rows or {}).get(j["id"], []) if rows is not None else None)
    linked = J.sessions_of(j, sessions, (rows or {}).get(j["id"], [])) if sessions is not None else None
    irr = []   # 执行这个任务的会话里撤销不了的写操作（测试号状态被改了，要披露）
    for m in linked or []:
        for x in (m.get("close") or {}).get("irreversible") or m.get("irreversible") or []:
            if x not in irr:
                irr.append(x)
    return {**{k: j.get(k) for k in ("id", "kind", "project", "version", "title", "status", "created", "created_by", "serial",
                                     "claimed", "finished", "summary", "runner", "parent_job", "shared", "tester")},
            "items": len(j["items"]), "features": sorted({x.get("feature") for x in j["items"] if x.get("feature")}), "progress": {k: pg[k] for k in ("total", "done", "counts")}, **J.state(j),
            **({"sessions": [m["session_id"] for m in linked], "irreversible": irr[:50]} if linked is not None else {})}


def jobs_list(q):
    J.settle(q.get("project") or None)
    rows, sess = _job_rows(), R.list_sessions(shared=True)
    limit = min(int(q.get("limit") or 100), 1000)
    return {"jobs": [_job_brief(j, rows, sess) for j in _all_jobs(q.get("project") or None, q.get("version") or None, limit)],
            "status": J.STATUS, "kinds": J.KINDS, "agent_command": SET.get("agent_command")}


def job_detail(job_id):
    J.settle()
    try:
        d = J.detail(_need(job_id, "任务 id"), with_points=False)
    except J.JobError as e:
        raise ApiError(str(e), 404)
    return {"job": d, **J.state(d), "prompt": J.prompt(d), "log": J.log_tail(d), "status": J.STATUS, "kinds": J.KINDS,
            "agent_command": SET.get("agent_command"), "sessions": _job_sessions(d),
            "issues": job_issues(d) if d["kind"] in J.TESTLIKE else [], "jira": JF.configured(d["project"]), "jira_url": (SET.get("jira_url") or "").rstrip("/"),
            "regress_of": [{"uid": it.get("uid"), "jira": it.get("jira"), "fix_notes": it.get("fix_notes") or [], "issue": R.issues().get(it.get("uid")) or {}} for it in d["items"]] if d["kind"] == "regress" else [],
            "children": [_job_brief(x) for x in _all_jobs(d["project"], None, 1000) if x.get("parent_job") == d["id"]],
            "loose_ends": J.loose_ends(d) if d["kind"] in J.TESTLIKE and d["status"] in ("waiting", "done") else []}


def report_get(q):
    try:
        return RP.markdown(_q1(q, "project"), _q1(q, "version") or None, _q1(q, "feature") or None, _q1(q, "tp") or None, _q1(q, "job") or None,
                           platform=_q1(q, "platform") or None)
    except (J.JobError, ValueError) as e:
        raise ApiError(str(e))


def _jw(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except (J.JobError, ValueError, FileNotFoundError) as e:
        raise ApiError(str(e))


# ---------------------------------------------------------------- Jira：一键提单、同步、回归
def _jf(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except (JF.JiraError, J.JobError, ValueError) as e:
        raise ApiError(str(e))


def _cf(fn, project, version, *a):
    """策划确认闭环（confirm.py）。"""
    _need(project, "项目名"); _need(version, "版本号")
    try:
        return fn(project, version, *a)
    except FileNotFoundError as e:
        raise ApiError(str(e), 404)
    except (CF.ConfirmError, JF.JiraError, ValueError) as e:
        raise ApiError(str(e))


def _cf_fin(fn, project, version, *a):
    """回写答复 / 以实现为准之后：待确认清零的需求自动建定稿任务。"""
    out = _cf(fn, project, version, *a)
    J.auto_finalize(project, version, "确认回写")
    return out


def change_notes(project, version=None, since=None):
    """项目仓库里的变更情报（开发时随代码提交的）；给了 since（上一个发版点）顺带查漏。本机没有项目仓库时返回 repo=None。"""
    import changenote as CN
    _need(project, "项目名")
    repo = CN.repo_of(project)
    if not repo:
        return {"repo": None, "notes": [], "note": "本机找不到这个项目的代码仓库（设置 → project_repos 可以配）；变更情报随代码提交，在有代码仓库的机器上才看得到"}
    notes = CN.for_version(repo, version)
    out = {"repo": repo, "dir": CN.notes_dir(repo),
           "notes": [{"id": n.get("id"), "feature": n.get("feature"), "version": n.get("version"), "title": n.get("title"), "date": n.get("date"),
                      "author": n.get("author"), "file": n["_file"], "problems": n["_problems"], "intent": len(n.get("intent") or []),
                      "human_intent": len(CN.human_intents(n)), "review": len(n.get("review") or []), "not_done": n.get("not_done") or [],
                      "needs": n.get("needs") or []} for n in notes]}
    if since:
        try:
            out["check"] = CN.check(repo, since)
        except ValueError as e:
            raise ApiError(str(e))
    return out


def capabilities(project):
    """这个项目具备 / 不具备哪些测试能力（caps.py），以及缺的怎么补。"""
    prof = P.load(_need(project, "项目名"))
    out = []
    for conn in ("adb", "wadb", "lan", "ios"):
        av = CAP.available(prof, conn)
        out.append({"conn": conn, "caps": [{"name": k, "label": CAP.CAPS.get(k, CAP.CAPS["manual"])["label"], "ok": v["ok"], "how": v["how"],
                                              "fix": CAP.CAPS.get(k, CAP.CAPS["manual"])["fix"]} for k, v in av.items()]})
    return {"project": project, "by_conn": out}


def jira_status():
    conf = SET.get("jira_projects") or {}
    return {"configured": JF.configured(), "url": SET.get("jira_url"), "projects": {p: JF.project_conf(p) for p in conf},
            "roles": R.ROLES, "all_projects": [x.get("name") for x in P.list_projects() if x.get("name")]}


def jira_save(b):
    vals = {}
    for k in ("jira_url", "jira_user", "jira_token"):
        if k in b:
            vals[k] = b[k]
    if "projects" in b:
        if not isinstance(b["projects"], dict):
            raise ApiError("projects 应是对象")
        clean = {}
        for p, c in b["projects"].items():
            c = c or {}
            roles = {r: str((c.get("roles") or {}).get(r) or "").strip() for r in R.ROLES}
            lst = lambda v: [x.strip() for x in (v if isinstance(v, list) else str(v or "").replace("，", ",").split(",")) if x.strip()]
            clean[p] = {"key": str(c.get("key") or "").strip().upper(), "issue_type": str(c.get("issue_type") or "").strip() or "Bug",
                        "roles": {r: v for r, v in roles.items() if v}, "resolved": lst(c.get("resolved")) or JF.DEFAULT_RESOLVED,
                        "closed": lst(c.get("closed")) or JF.DEFAULT_CLOSED,
                        "close": str(c.get("close") or "").strip() or "关闭", "reopen": str(c.get("reopen") or "").strip() or "重新打开",
                        "labels": lst(c.get("labels")) or ["device-qa"]}
        vals["jira_projects"] = clean
    try:
        SET.save(vals)
    except ValueError as e:
        raise ApiError(str(e))
    return jira_status()


def jira_sync(b=None):
    """同步工单状态 + 回写回归结论。"""
    out = {"sync": _jf(JF.sync, (b or {}).get("project") or None), "regress": _jf(JF.apply_regressions)}
    out["settled"] = J.settle((b or {}).get("project") or None)
    return out


def job_issues(j):
    """一个测试任务的全部结论（同一用例只取最新一条），带问题归属、Jira 与回归记录；回归任务里的结论不重复列。"""
    out, seen = [], set()
    # 每个问题被哪些回归任务回归过（含还没出结论的），按创建时间排
    rj = {}
    for x in _all_jobs(j["project"], None, 1000):
        if x.get("kind") != "regress":
            continue
        for it in x.get("items") or []:
            if it.get("uid"):
                rj.setdefault(it["uid"], []).append({"id": x["id"], "title": x.get("title"), "status": x.get("status"), "created": x.get("created"),
                                                     "finished": x.get("finished"), "serial": x.get("serial")})
    for v in rj.values():
        v.sort(key=lambda k: k.get("created") or 0)
    for r in R.ledger():   # 新的在前
        it = r.get("issue") or {}
        if (it.get("job_id") or r.get("job_id")) != j["id"]:
            continue
        k = (r.get("feature"), r.get("id"))
        if k in seen:
            continue
        seen.add(k)
        out.append({"uid": r["uid"], "feature": r.get("feature"), "id": r.get("id"), "title": r.get("title"), "verdict": r.get("verdict"),
                    "role": it.get("role") or r.get("owner_role"), "owner_reason": r.get("owner_reason"), "issue": it,
                    "problem": r.get("verdict") in R.PROBLEM_VERDICTS or bool(it.get("jira")), "t": r.get("t"),
                    "regress_jobs": rj.get(r["uid"], []), "manual_needs": r.get("manual_needs") or [],
                    "uncovered": r.get("uncovered"), "uncovered_needs": r.get("uncovered_needs") or [], "retest": r.get("retest"), "ai_verdict": r.get("ai_verdict"),
                    "uncovered_caps": _uncovered_caps(r) if r.get("uncovered") else []})
    return out


def _uncovered_caps(r):
    """待补测缺的能力归类：标签可能带参数后缀（如「只能人工（看动画）」），按能力表的标签前缀归到能力大类，带补能力的办法。"""
    out = []
    for lab in r.get("uncovered_needs") or [""]:
        c = max((c for c in J.CAP.CAPS.values() if lab and lab.startswith(c["label"])), key=lambda c: len(c["label"]), default=None)
        x = {"label": c["label"], "fix": c["fix"]} if c else {"label": "未注明缺的能力" if not lab else lab, "fix": ""}
        if x not in out:
            out.append(x)
    return out


def ledger_item(uid):
    """台账一条结论的详情 + 本版本情报里的用例定义、实现线索、探针读数（展开详情用）。"""
    row = _jf(JF._row, uid)
    cx = JF.context(row)
    imgs = [e for e in (str(x) for x in row.get("evidence") or []) if re.search(r"\.(png|jpe?g|webp)$", e, re.I)]
    return {"row": {k: v for k, v in row.items() if k != "revisions"}, "images": [e if os.path.isabs(e) else os.path.join(row.get("dir") or "", e) for e in imgs],
            "context": cx}


def regress_create(b):
    project = _need(b.get("project"), "项目名")
    items = _jf(JF.regress_items, project, b.get("job_id") or None, b.get("uids") or None)
    if not items:
        raise ApiError("没有可回归的问题：Jira 状态要先同步成「已解决待回归」")
    parent = _jw(J.find, b["job_id"]) if b.get("job_id") else {}
    items, dups = J.active_dups(project, parent.get("version"), "regress", items)   # 标题只列真正要回归的
    if dups and not items:
        return {"job": _job_brief(dups[0]), "existing": True, "launched": False, "launch_error": None}
    title = b.get("title") or f"回归测试：{'、'.join(x['jira'] for x in items[:4])}" + (f" 等 {len(items)} 个问题" if len(items) > 4 else "")
    try:
        j = J.create(project, parent.get("version"), items, "regress", title, b.get("serial") or None, bool(b.get("test_account", True)),
                     b.get("note") or "", "控制台", b.get("job_id") or None)
    except J.DuplicateJob as e:   # 这些问题已经有回归任务在排队 / 执行
        return {"job": _job_brief(e.job), "existing": True, "launched": False, "launch_error": None}
    except (J.JobError, ValueError, FileNotFoundError) as e:
        raise ApiError(str(e))
    launched, err = False, None
    if b.get("start") and SET.get("agent_command"):
        try:
            j = J.launch(j["id"])
            launched = True
        except J.JobError as e:
            err = str(e)
    return {"job": _job_brief(j), "launched": launched, "launch_error": err}


def _jira_loop():
    """后台：每 10 分钟同步一次 Jira 状态并回写回归结论（没配置 Jira 时什么都不做）。"""
    while True:
        time.sleep(600)
        try:
            if JF.configured():
                JF.sync()
                JF.apply_regressions()
            J.settle()   # 问题全部闭环的「待闭环」测试任务转「已完成」
        except Exception as e:  # noqa: BLE001
            print(f"[jira] 同步失败：{e}", flush=True)


def merge_preview(project, version):
    _need(project, "项目名"); _need(version, "版本号")
    return _jw(BM.preview, project, version)


def base_progress(project, version):
    _need(project, "项目名"); _need(version, "版本号")
    return _jw(BM.progress, project, version)


def merge_apply(b):
    """兜底：不看测试结论，整版合入（控制台不再提供按钮，日常由测试通过自动更新）。"""
    project, version = _need(b.get("project"), "项目名"), _need(b.get("version"), "版本号")
    return _jw(BM.apply, project, version, b.get("names") or None)


def job_create(b):
    try:
        j = J.create(_need(b.get("project"), "项目名"), b.get("version") or None, b.get("items") or [], b.get("kind") or "test",
                     b.get("title"), b.get("serial") or None, bool(b.get("test_account")), b.get("note") or "", "控制台",
                     allow_draft=bool(b.get("allow_draft")), platform=b.get("platform") or None)
    except J.DuplicateJob as e:   # 同样的活已有任务在排队 / 执行：不重复建，把已有的那个给前端跳过去
        return {"job": _job_brief(e.job), "existing": True, "launched": False, "launch_error": None, "prompt": J.prompt(e.job)}
    except (J.JobError, ValueError, FileNotFoundError) as e:
        raise ApiError(str(e))
    launched, err = False, None
    if b.get("start") and SET.get("agent_command"):
        try:
            j = J.launch(j["id"])
            launched = True
        except J.JobError as e:
            err = str(e)
    return {"job": _job_brief(j), "launched": launched, "launch_error": err, "prompt": J.prompt(j)}


# ---------------------------------------------------------------- 同一 WiFi 的设备
def _w(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except W.WirelessError as e:
        raise ApiError(str(e))


def close_interrupted(sid, by):
    try:
        return R.close_interrupted(sid, by)
    except ValueError as e:
        raise ApiError(str(e))


def wifi_disconnect(addr, force=False):
    """断开前看占用：有会话正在用这台设备时拒绝（除非 force），免得把 AI 正在跑的测试掐断。"""
    info = S.lease_info(addr)
    if info and info.get("active") and not force:
        raise ApiError(f"设备 {addr} 正被会话 {info.get('token')}（项目 {info.get('project')}）使用，断开会让测试中断。确实要断开请再确认。", 409)
    return _w(W.disconnect, addr)


def wifi_usb_devices():
    """可以一键转无线的 USB 设备。"""
    return [{"serial": d["serial"], "model": d.get("model")} for d in S.adb_devices() if d.get("state") == "device" and not W.is_wireless(d["serial"])]


# ---------------------------------------------------------------- HTTP
def _safe_file(path):
    """只允许读会话产物目录和测试数据仓库克隆下的文件（截图、jsonl）。"""
    for root in (R.out_root(), R.shared_root()):
        try:
            p, root = os.path.realpath(path), os.path.realpath(root) if root else None
            if root and os.path.commonpath([p, root]) == root and ".git" not in p[len(root):].split(os.sep) and os.path.isfile(p):
                return p
        except (ValueError, OSError):
            continue
    return None


# ---------------------------------------------------------------- 测试数据仓库
def _ds(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except (DS.DataError, ValueError) as e:
        raise ApiError(str(e))


def data_summary(project, version):
    """数据仓库里自动生成的版本测试汇总（Markdown）。"""
    hit = next((x for x in DS.status().get("summaries") or [] if x["project"] == project and x["version"] == version), None)
    if not hit:
        raise ApiError("还没有这个版本的汇总", 404)
    with open(hit["path"], encoding="utf-8") as f:
        return {"project": project, "version": version, "markdown": f.read()}


def data_prune(b):
    try:
        days = float(b.get("days") or 30)
    except (TypeError, ValueError):
        raise ApiError("天数应是数字")
    return _ds(DS.prune, days, bool(b.get("apply")))


def _q1(q, k, default=""):
    return (q.get(k) or [default])[0]


GET_ROUTES = {
    "/api/update": update_status,
    "/api/meta": lambda q: {"version": VERSION, "platform": sys.platform, "out_root": R.out_root(), "tools": tools_meta(),
                            "guide_topics": list(M.GUIDE), "verdicts": M.VERDICTS, "issue_status": R.ISSUE_STATUS},
    "/api/monitor": lambda q: monitor(),
    "/api/versions": lambda q: versions_list(_q1(q, "project")),
    "/api/version": lambda q: version_detail(_q1(q, "project"), _q1(q, "version"), _q1(q, "platform") or None),
    "/api/version/merge": lambda q: merge_preview(_q1(q, "project"), _q1(q, "version")),
    "/api/version/base": lambda q: base_progress(_q1(q, "project"), _q1(q, "version")),
    "/api/confirm": lambda q: _cf(CF.items, _q1(q, "project"), _q1(q, "version")),
    "/api/confirm/text": lambda q: _cf(CF.text, _q1(q, "project"), _q1(q, "version"), _q1(q, "jira") or None, _q1(q, "fmt") or "markdown"),
    "/api/confirm/pull": lambda q: _cf(CF.pull, _q1(q, "project"), _q1(q, "version")),
    "/api/confirm/money": lambda q: _cf(CF.money_sheet, _q1(q, "project"), _q1(q, "version")),
    "/api/confirm/money/text": lambda q: _cf(CF.money_text, _q1(q, "project"), _q1(q, "version")),
    "/api/confirm/inherit": lambda q: _cf(CF.inherit, _q1(q, "project"), _q1(q, "version"), None, True),
    "/api/changes": lambda q: change_notes(_q1(q, "project"), _q1(q, "version") or None, _q1(q, "since") or None),
    "/api/caps": lambda q: capabilities(_q1(q, "project")),
    "/api/boot": boot_info,
    "/api/jira": lambda q: jira_status(),
    "/api/ledger/item": lambda q: ledger_item(_need(_q1(q, "uid"), "台账编号")),
    "/api/jira/draft": lambda q: _jf(JF.draft, _need(_q1(q, "uid"), "台账编号"), _q1(q, "role") or None),
    "/api/jira/test": lambda q: {"me": _jf(JF.myself)},
    "/api/jobs": lambda q: jobs_list({"project": _q1(q, "project"), "version": _q1(q, "version"), "limit": _q1(q, "limit")}),
    "/api/job": lambda q: job_detail(_q1(q, "id")),
    "/api/report": report_get,
    "/api/wifi": lambda q: dict(_w(W.overview), usb=wifi_usb_devices()),
    "/api/session": lambda q: session_detail(_q1(q, "id"), int(_q1(q, "since", "0") or 0), int(_q1(q, "flow_since", "0") or 0)),
    "/api/agent": lambda q: agent_detail(_q1(q, "key"), int(_q1(q, "since", "0") or 0)),
    "/api/ledger": lambda q: ledger_payload(q),
    "/api/settings": lambda q: SET.describe(),
    "/api/profiles": lambda q: {"files": _profile_files(), "dirs": P.profile_dirs(), "projects": P.list_projects()},
    "/api/profile": lambda q: profile_get(_q1(q, "path")),
    "/api/features": lambda q: {"features": P.list_features(_q1(q, "project")), "dirs": P.feature_dirs(_q1(q, "project"))},
    "/api/feature": lambda q: feature_get(_q1(q, "project"), _q1(q, "name")),
    "/api/mcp": lambda q: mcp_info(),
    "/api/intel": lambda q: intel_project(_q1(q, "project")),
    "/api/intel/feature": lambda q: intel_feature(_q1(q, "project"), _q1(q, "name"), _q1(q, "version")),
    "/api/repos": lambda q: repos_info(),
    "/api/data": lambda q: _ds(DS.status),
    "/api/data/summary": lambda q: data_summary(_need(_q1(q, "project"), "项目名"), _need(_q1(q, "version"), "版本号")),
}


def _post_register(b):
    import qa_setup as Q
    if b.get("agent") not in Q.AGENTS:
        raise ApiError(f"只支持 {list(Q.AGENTS)}")
    return {"message": Q.register(b["agent"], bool(b.get("force")))}


def _post_write_mcp(b):
    import qa_setup as Q
    p, cfg = Q.write_mcp_config()
    return {"path": p, "config": cfg}


def _post_pull(b):
    import qa_setup as Q
    repos = P.profile_repos()
    if b.get("repo"):
        if b["repo"] not in repos:
            raise ApiError("不是已知的配置仓库")
        repos = [b["repo"]]
    out = []
    for r in repos:
        ok, msg = Q.pull(r)
        out.append({"repo": r, "ok": ok, "message": msg})
    return {"results": out}


def _post_settings(b):
    try:
        return SET.save(b.get("values") or {})
    except ValueError as e:
        raise ApiError(str(e))


def _post_retest(b):
    try:
        rt = R.retest_set(_need(b.get("uid"), "台账编号"), b.get("verdict"), b.get("note") or "", by="控制台")
    except ValueError as e:
        raise ApiError(str(e))
    return {"retest": rt, "settled": J.settle(b.get("project") or None)}


def _post_issue(b):
    if not b.get("uid"):
        raise ApiError("缺 uid")
    try:
        return R.issue_set(b["uid"], status=b.get("status"), jira=b.get("jira"), owner=b.get("owner"), note=b.get("note"), by="控制台",
                           role=b.get("role") or None)
    except ValueError as e:
        raise ApiError(str(e))


POST_ROUTES = {
    "/api/settings": _post_settings,
    "/api/profile": lambda b: profile_save(b.get("path"), b.get("text") or ""),
    "/api/feature": lambda b: feature_save(b.get("project"), b.get("name"), b.get("text") or "{}", bool(b.get("create"))),
    "/api/mcp/register": _post_register,
    "/api/mcp/write": _post_write_mcp,
    "/api/repos/pull": _post_pull,
    "/api/lease/release": lambda b: lease_release(b.get("serial") or ""),
    "/api/version/status": lambda b: version_set_status(b.get("project"), b.get("version"), b.get("status")),
    "/api/version": lambda b: version_save(b.get("project"), b.get("version"), b.get("data") or {}, bool(b.get("create"))),
    "/api/jobs": job_create,
    "/api/version/merge": merge_apply,
    "/api/jira": jira_save,
    "/api/jira/file": lambda b: _jf(JF.file_issue, _need(b.get("uid"), "台账编号"), b.get("role") or None, b.get("summary") or None, b.get("description") or None),
    "/api/jira/merge/draft": lambda b: _jf(JF.draft_merged, b.get("uids") or []),
    "/api/jira/merge/file": lambda b: _jf(JF.file_merged, b.get("uids") or [], b.get("summary") or None, b.get("description") or None),
    "/api/jira/sync": jira_sync,
    "/api/confirm/send": lambda b: _cf(CF.send, b.get("project"), b.get("version"), b.get("keys") or None),
    "/api/confirm/apply": lambda b: _cf_fin(CF.apply, b.get("project"), b.get("version"), b.get("answers"), b.get("by")),
    "/api/confirm/accept_impl": lambda b: _cf_fin(CF.accept_impl, b.get("project"), b.get("version"), b.get("codes"), b.get("by")),
    "/api/confirm/money/sign": lambda b: _cf(CF.sign_money, b.get("project"), b.get("version"), b.get("by"), b.get("codes") or None),
    "/api/confirm/inherit": lambda b: _cf(CF.inherit, b.get("project"), b.get("version"), b.get("names") or None, False),
    "/api/regress": regress_create,
    "/api/job/launch": lambda b: {"job": _job_brief(_jw(J.launch, _need(b.get("id"), "任务 id")))},
    "/api/session/close_interrupted": lambda b: close_interrupted(_need(b.get("id"), "会话 id"), b.get("by") or "控制台"),
    "/api/job/cancel": lambda b: {"job": _job_brief(_jw(J.cancel, _need(b.get("id"), "任务 id")))},
    "/api/wifi/pair": lambda b: _w(W.pair, b.get("addr"), b.get("code")),
    "/api/wifi/connect": lambda b: _w(W.connect, b.get("addr")),
    "/api/wifi/disconnect": lambda b: wifi_disconnect(b.get("addr"), bool(b.get("force"))),
    "/api/wifi/tcpip": lambda b: _w(W.enable_tcpip, b.get("serial") or "", b.get("port") or 5555),
    "/api/wifi/reconnect": lambda b: {"results": _w(W.reconnect_saved)},
    "/api/wifi/forget": lambda b: W.forget(b.get("key") or ""),
    "/api/ledger/issue": _post_issue,
    "/api/ledger/retest": _post_retest,
    "/api/update/apply": update_apply,
    "/api/data/setup": lambda b: _ds(DS.setup, b.get("url")),
    "/api/data/sync": lambda b: _ds(DS.sync),
    "/api/data/prune": data_prune,
}


class Handler(BaseHTTPRequestHandler):
    server_version = "device-qa-console/" + VERSION

    def log_message(self, fmt, *a):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0] if not (self.headers.get("Host") or "").startswith("[") else "[::1]"
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "只接受本机访问"})
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(WEB, "console.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/console.js":
            with open(os.path.join(WEB, "console.js"), "rb") as f:
                return self._send(200, f.read(), "text/javascript; charset=utf-8")
        if u.path == "/api/file":
            p = _safe_file(_q1(q, "path"))
            if not p:
                return self._send(404, {"ok": False, "error": "文件不存在或不在会话产物目录下"})
            with open(p, "rb") as f:
                data = f.read()
            ctype = "text/plain; charset=utf-8" if p.endswith((".jsonl", ".json", ".txt", ".log")) else (mimetypes.guess_type(p)[0] or "application/octet-stream")
            return self._send(200, data, ctype, {"Cache-Control": "max-age=3600"})
        if u.path == "/api/ledger.csv":
            data = R.ledger_csv(ledger_query(q)).encode("utf-8")
            fn = time.strftime("测试台账_%Y%m%d_%H%M.csv")
            return self._send(200, data, "text/csv; charset=utf-8",
                              {"Content-Disposition": f"attachment; filename=ledger.csv; filename*=UTF-8''{quote(fn)}"})
        if u.path == "/api/report.md":
            try:
                rep = report_get(q)
            except ApiError as e:
                return self._send(e.status, {"ok": False, "error": str(e)})
            fn = "测试报告_" + rep["scope"].replace(" / ", "_").replace(" ", "") + time.strftime("_%Y%m%d_%H%M.md")
            return self._send(200, rep["markdown"].encode("utf-8"), "text/markdown; charset=utf-8",
                              {"Content-Disposition": f"attachment; filename=report.md; filename*=UTF-8''{quote(fn)}"})
        fn = GET_ROUTES.get(u.path)
        if not fn:
            return self._send(404, {"ok": False, "error": "not found"})
        try:
            return self._send(200, {"ok": True, **fn(q)})
        except ApiError as e:
            return self._send(e.status, {"ok": False, "error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"ok": False, "error": "只接受本机访问"})
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost", "::1"):
            return self._send(403, {"ok": False, "error": "拒绝跨站请求"})
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(415, {"ok": False, "error": "需要 application/json"})
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            return self._send(400, {"ok": False, "code": "bad_args", "error": "请求体不是 JSON"})
        if u.path.startswith("/api/call/"):
            return self._send(200, call(u.path[len("/api/call/"):], body))
        fn = POST_ROUTES.get(u.path)
        if not fn:
            return self._send(404, {"ok": False, "error": "not found"})
        try:
            return self._send(200, {"ok": True, **fn(body)})
        except ApiError as e:
            return self._send(e.status, {"ok": False, "error": str(e), "status": e.status})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})


def main(argv=None):
    ap = argparse.ArgumentParser(description="device-qa 控制台（AI 自动化测试的控制室 + 监控室）")
    ap.add_argument("--port", type=int, default=SET.get("console_port"))
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--no-reload", action="store_true", help="后端代码改了不自动重启（默认自动重启加载新代码）")
    a = ap.parse_args(argv)
    R.set_agent("device-qa 控制台", VERSION, "console")
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=_jira_loop, daemon=True).start()
    try:   # 闭环规则变了（如待补测也算没闭环）：已收尾但还有没闭环项的测试任务改回「待闭环」
        J.recheck_done(by="闭环规则复核（待补测、跳过的要人工处理完）")
    except Exception as e:  # noqa: BLE001
        print(f"[jobs] 闭环复核失败：{e}", flush=True)
    threading.Thread(target=U.watch, args=(lambda: float(SET.get("update_check_hours") or 0),), daemon=True).start()
    threading.Thread(target=DS.watch, daemon=True).start()
    if not a.no_reload:
        threading.Thread(target=_reload_watch, args=(srv,), daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"device-qa 控制台 {VERSION}：{url}  （Ctrl+C 退出，退出时自动结束本控制台开的会话并还原）", flush=True)
    if not a.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if not _RELOAD["go"]:
            print("正在结束会话并还原……", flush=True)
        srv.server_close()
        M.close_all()
    if _RELOAD["go"]:   # 换成新代码：原样带参数重新执行自己（不再开浏览器，页面会提示已更新）
        args = [x for x in sys.argv[1:] if x != "--no-browser"] + ["--no-browser"]
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + args)


if __name__ == "__main__":
    main()
