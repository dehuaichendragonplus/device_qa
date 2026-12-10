"""操作记录：每个 MCP 客户端（任何 AI Agent）和控制台的每次工具调用、截图、测试结论都实时落盘，控制台的监控室据此展示。

目录（$DEVICE_QA_OUT，默认 $DEVICE_QA_HOME/out）：
  _agents/<开始时间>_<主机>_<pid>/agent.json     客户端进程：名字（MCP initialize 的 clientInfo）、pid、工作目录、最后活动时间
  _agents/<…>/events.jsonl                        该进程的全部工具调用（含不属于会话的，如 project_list、开会话失败）
  <项目>/<开始时间>_<会话id>/session.json         会话：项目、设备、客户端、状态（open / closed）、关会话时的撤销结果
  <项目>/<…>/events.jsonl                         会话内的工具调用：参数、结果、错误、耗时、截图路径
  <项目>/<…>/flow.jsonl                           桥命令级流水（每条桥命令一行，实时追加）
  <项目>/<…>/results.jsonl                        测试结论（qa_record 写入）
  <项目>/<…>/*.png                                截图
只用标准库；写失败不影响测试本身。
"""
import json
import os
import socket
import sys
import threading
import time

import settings as SET

HOST = socket.gethostname()
PID = os.getpid()
STARTED = time.time()
AGENT = {"name": "unknown", "version": ""}
RESULT_LIMIT = 100_000          # 单条事件里结果的最大字符数，超了截断（截图不在这里，只存路径）
_lock = threading.Lock()
_agent_dir = None


def out_root():
    return os.path.abspath(os.path.expanduser(SET.get("out_dir") or os.path.join(SET.home(), "out")))


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, default=str)


def append(path, obj):
    try:
        line = _dump(obj) + "\n"
        with _lock:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
    except OSError:
        pass


def write_json(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{PID}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1, default=str)
        os.replace(tmp, path)
    except OSError:
        pass


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read_jsonl(path, since=0, limit=None):
    """从第 since 行（0 起）读起；返回 (行列表, 下一次的 since)。坏行跳过。"""
    out, n = [], 0
    try:
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if n <= since:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
                if limit and len(out) >= limit:
                    break
    except OSError:
        return [], since
    return out, max(n, since)


def clip(v, limit=RESULT_LIMIT):
    s = _dump(v)
    if len(s) <= limit:
        return v
    return {"_truncated": True, "chars": len(s), "preview": s[:limit]}


# ---------------------------------------------------------------- 客户端进程
def set_agent(name, version="", kind="mcp"):
    AGENT.update(name=name or "unknown", version=version or "", kind=kind)
    touch_agent()


def agent_dir():
    global _agent_dir
    if _agent_dir is None:
        _agent_dir = os.path.join(out_root(), "_agents", time.strftime("%Y%m%d_%H%M%S", time.localtime(STARTED)) + f"_{HOST}_{PID}")
    return _agent_dir


def touch_agent():
    write_json(os.path.join(agent_dir(), "agent.json"), {
        "pid": PID, "host": HOST, "name": AGENT.get("name"), "version": AGENT.get("version"), "kind": AGENT.get("kind", "mcp"),
        "cwd": os.getcwd(), "started": STARTED, "last_seen": time.time(), "platform": sys.platform,
        "python": sys.executable})


def agent_event(ev):
    append(os.path.join(agent_dir(), "events.jsonl"), ev)
    touch_agent()


# ---------------------------------------------------------------- 会话
def session_meta(s, **extra):
    ping = getattr(s, "ping", None) or {}
    meta = read_json(os.path.join(s.out_dir, "session.json"), {}) or {}
    meta.update({
        "session_id": s.id, "project": s.project, "serial": s.serial, "platform": getattr(s, "platform", None),
        "test_account": s.test_account, "note": s.note, "agent": dict(AGENT), "pid": PID, "host": HOST,
        "bridge": ping.get("bridge"), "adapter": ping.get("adapter"), "app_id": ping.get("app_id"), "screen": ping.get("screen"),
        "features": sorted(getattr(s, "features", []) or []), "app_version": getattr(s, "app_version", None) or {}, "model": getattr(s, "device_model", "") or "", "out_dir": s.out_dir, "agent_dir": agent_dir(),
        "pending_undo": [d for _, (_, _, d) in getattr(s, "undo", {}).items()], "irreversible": list(getattr(s, "irreversible", [])),
    })
    meta.update(extra)
    write_json(os.path.join(s.out_dir, "session.json"), meta)
    return meta


def session_started(s):
    session_meta(s, status="open", started=s.opened or time.time())


def session_closed(s, result):
    session_meta(s, status="closed", closed_at=time.time(),
                 close={k: result.get(k) for k in ("restored", "failed", "irreversible", "pending_undo")})


def close_interrupted(sid, by=""):
    """控制台「标为已结束」：执行会话的 AI 进程已退出（异常中断），把会话收尾为已结束。
    没撤销的改动（pending_undo）原样记进 close，设备状态要人核对；只处理确实中断的会话，进行中的不动。"""
    d = find_session_dir(sid)
    if not d:
        raise ValueError(f"没有这个会话：{sid}")
    meta = read_json(os.path.join(d, "session.json")) or {}
    if meta.get("status") != "open":
        raise ValueError("会话已经结束了")
    if _alive(meta.get("pid"), meta.get("host")) is not False:
        raise ValueError("执行会话的进程还在（或在别的机器上），不能标为已结束")
    meta.update(status="closed", closed_at=time.time(),
                close={"interrupted": True, "by": by, "restored": [], "failed": [],
                       "irreversible": list(meta.get("irreversible") or []), "pending_undo": list(meta.get("pending_undo") or [])})
    write_json(os.path.join(d, "session.json"), meta)
    return {"session_id": sid, "pending_undo": meta["close"]["pending_undo"]}


def session_event(s, ev):
    append(os.path.join(s.out_dir, "events.jsonl"), ev)


def flow(s, rec):
    append(os.path.join(s.out_dir, "flow.jsonl"), rec)


def result(s, rec):
    append(os.path.join(s.out_dir, "results.jsonl"), rec)


# ---------------------------------------------------------------- 给控制台读
def _alive(pid, host):
    if host != HOST:
        return None   # 别的机器上的进程：不知道
    import compat as C
    return C.pid_alive(pid)


def list_agents(limit=200):
    base = os.path.join(out_root(), "_agents")
    out = []
    try:
        names = sorted(os.listdir(base), reverse=True)[:limit]
    except OSError:
        return []
    for n in names:
        m = read_json(os.path.join(base, n, "agent.json"))
        if not m:
            continue
        m["key"] = n
        m["alive"] = _alive(m.get("pid"), m.get("host"))
        out.append(m)
    return out


def _count_lines(path):
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


VERDICTS = ("pass", "fail", "mismatch", "observe", "blocked", "skip")


def results_summary(rows):
    c = {v: 0 for v in VERDICTS}
    for r in rows:
        c[r.get("verdict")] = c.get(r.get("verdict"), 0) + 1
    c["total"] = len(rows)
    return c


def session_dirs():
    root = out_root()
    try:
        projects = [p for p in os.listdir(root) if not p.startswith(("_", "."))]
    except OSError:
        return []
    out = []
    for p in projects:
        pd = os.path.join(root, p)
        if not os.path.isdir(pd):
            continue
        for d in os.listdir(pd):
            full = os.path.join(pd, d)
            if os.path.isdir(full) and "_s-" in d:
                out.append(full)
    return out


def session_info(d, light=True):
    meta = read_json(os.path.join(d, "session.json"))
    name = os.path.basename(d)
    if not meta:   # 旧版本留下的会话目录：只有 flow.jsonl 和截图
        meta = {"session_id": name[name.index("_s-") + 1:], "project": os.path.basename(os.path.dirname(d)), "status": "closed",
                "legacy": True, "out_dir": d}
        try:
            meta["started"] = time.mktime(time.strptime(name[:15], "%Y%m%d_%H%M%S"))
        except ValueError:
            meta["started"] = os.path.getmtime(d)
    meta["dir"] = d
    if meta.get("status") == "open":
        alive = _alive(meta.get("pid"), meta.get("host"))
        meta["state"] = "running" if alive in (True, None) else "interrupted"
    else:
        meta["state"] = "closed"
    rows, _ = read_jsonl(os.path.join(d, "results.jsonl"))
    meta["results"] = results_summary(rows)
    meta["steps"] = _count_lines(os.path.join(d, "events.jsonl"))
    try:
        meta["last_activity"] = max(os.path.getmtime(os.path.join(d, f)) for f in os.listdir(d))
    except (OSError, ValueError):
        meta["last_activity"] = meta.get("started")
    if not light:
        meta["files"] = sorted(os.listdir(d))
    return meta


def list_sessions(limit=300):
    infos = [session_info(d) for d in session_dirs()]
    infos.sort(key=lambda m: m.get("started") or 0, reverse=True)
    return infos[:limit]


def find_session_dir(sid):
    for d in session_dirs():
        if d.endswith("_" + sid):
            return d
    return None


# ---------------------------------------------------------------- 测试台账
# 台账 = 所有会话 results.jsonl 的汇总（同一会话里同一测试点 id 记多次，以最后一次为准）；
# 问题处理状态（是否提单、Jira 号、负责人、备注）由人在控制台里登记，存在 _ledger/issues.json，按条目 uid 关联。
ISSUE_STATUS = {"open": "待处理", "filed": "已提单", "fixed": "已解决待回归", "reopened": "回归未通过已重开", "verified": "回归通过已关闭", "closed": "Jira 已关闭（未经回归）",
                "invalid": "不是问题", "dup": "重复"}
# 问题归属岗位：AI 记结论时判定（qa_record owner_role），QA 可在台账改；一键提单按项目设置里的岗位 → Jira 账户指派
ROLES = {"dev": "程序", "planner": "策划", "art": "美术", "qa": "QA"}
ROLE_GUIDE = ("owner_role 判定：dev 程序 = 功能逻辑错、崩溃 / 卡死、表现和配置表或已确认需求不符（配置对、实现错）、埋点缺失；"
              "planner 策划 = 配置表的值和需求文档对不上、需求没定义或互相矛盾、数值明显不合理（mismatch 多半归策划确认）；"
              "art 美术 = 资源缺失 / 错图、显示错位、动效特效异常、文字超框；"
              "qa QA = 用例或情报本身写错、期望过时、测试环境 / 账号 / 设备问题（不提单给开发，修情报）。拿不准时选最可能的并在 owner_reason 写依据。")
_ISSUE_KEYS = ("status", "jira", "owner", "note", "role", "job_id", "jira_status", "fix_versions", "resolved_at", "assignee", "fix_notes", "merged")
PROBLEM_VERDICTS = ("fail", "mismatch", "blocked")


def _issues_path():
    return os.path.join(out_root(), "_ledger", "issues.json")


def issues():
    return read_json(_issues_path(), {}) or {}


def issue_set(uid, status=None, jira=None, owner=None, note=None, by="", **extra):
    """登记 / 更新一个问题。extra 可带 role、job_id、jira_status、fix_versions、resolved_at、assignee、fix_notes（修复方在 Jira 上的回复评论）；regress=一条回归记录（追加）。"""
    if status is not None and status not in ISSUE_STATUS:
        raise ValueError(f"状态只能是 {list(ISSUE_STATUS)}")
    if extra.get("role") and extra["role"] not in ROLES:
        raise ValueError(f"岗位只能是 {list(ROLES)}")
    regress = extra.pop("regress", None)
    vals = {"status": status, "jira": jira, "owner": owner, "note": note, **{k: v for k, v in extra.items() if k in _ISSUE_KEYS}}
    with _lock:
        cur = issues()
        it = dict(cur.get(uid) or {})
        changed = {}
        for k, v in vals.items():
            if v is None:
                continue
            v = v if isinstance(v, (list, dict, int, float)) else str(v).strip()
            if it.get(k) != v:
                changed[k] = v
            it[k] = v
        if regress:
            it["regress"] = (it.get("regress") or []) + [regress]
        it["updated"] = time.time()
        if by:
            it["updated_by"] = by
        if changed or regress:
            hist = it.setdefault("history", [])
            if "fix_notes" in changed:   # 修复说明全文在 it["fix_notes"]，历史里只记条数
                changed["fix_notes"] = f"{len(changed['fix_notes'])} 条修复说明"
            hist.append({"t": it["updated"], "by": by, **changed, **({"regress": regress.get("verdict")} if regress else {})})
            it["history"] = hist[-50:]
        cur[uid] = it
        write_json(_issues_path(), cur)
    return it


def _retests_path():
    return os.path.join(out_root(), "_ledger", "retests.json")


def retests():
    return read_json(_retests_path(), {}) or {}


RETEST_VERDICTS = {"pass": "人工测通过", "fail": "人工测未通过", "waive": "确认不用测"}


def needs_human(r):
    """这条结论还要人接手：只测了一部分（待补测），或 AI 没测（跳过，多为缺测试能力转人工）。"""
    return bool(r.get("uncovered")) or r.get("verdict") == "skip"


def retest_set(uid, verdict, note="", by=""):
    """QA 人工接手一条「待补测」（没测到的部分）或「跳过」（AI 没测）的结论。
    通过 → 闭环（跳过的结论改按通过算）；未通过 → 结论按「失败」算，走问题处理（提 Jira / 回归）；确认不用测（要写原因）→ 原结论不变，闭环。"""
    if verdict not in RETEST_VERDICTS:
        raise ValueError(f"人工结论只能是 {list(RETEST_VERDICTS)}")
    if verdict == "fail" and not str(note or "").strip():
        raise ValueError("人工测未通过要写清看到了什么")
    if verdict == "waive" and not str(note or "").strip():
        raise ValueError("确认不用测要写原因")
    with _lock:
        cur = retests()
        cur[uid] = {"verdict": verdict, "note": str(note or "").strip(), "by": by, "t": time.time()}
        write_json(_retests_path(), cur)
    return cur[uid]


def ledger_sig():
    """台账的变化指纹（各会话 results.jsonl 与问题登记文件的大小 + 修改时间）：控制台轮询它，变了才重新拉台账。"""
    n, t = 0, 0.0
    for p in [os.path.join(d, "results.jsonl") for d in session_dirs()] + [_issues_path(), _retests_path()]:
        try:
            st = os.stat(p)
        except OSError:
            continue
        n += st.st_size
        t = max(t, st.st_mtime)
    return f"{n}:{t:.3f}"


def ledger(limit=None):
    """全部测试结论（新的在前）。每行带会话的项目、设备、机型、包版本、客户端，以及问题处理状态。"""
    iss, rts = issues(), retests()
    rows = []
    for d in session_dirs():
        recs, _ = read_jsonl(os.path.join(d, "results.jsonl"))
        if not recs:
            continue
        meta = read_json(os.path.join(d, "session.json"), {}) or {}
        sid = meta.get("session_id") or os.path.basename(d).split("_", 2)[-1]
        latest, revs = {}, {}
        for r in recs:
            k = r.get("id") or r.get("title")
            latest[k] = r
            revs[k] = revs.get(k, 0) + 1
        av = meta.get("app_version") or {}
        for k, r in latest.items():
            uid = f"{sid}/{k}"
            row = {**r, "uid": uid, "id": k, "session_id": sid, "project": meta.get("project") or os.path.basename(os.path.dirname(d)),
                   "serial": meta.get("serial"), "model": meta.get("model"), "platform": meta.get("platform"),
                   "app_version": av.get("name"), "app_code": av.get("code"), "bridge": meta.get("bridge"),
                   "agent": (meta.get("agent") or {}).get("name"), "test_account": meta.get("test_account"),
                   "revisions": revs[k], "dir": d}
            rt = rts.get(uid) if needs_human(r) else None
            if rt:   # 人工接手过：未通过的结论按失败算，跳过的人工测通过按通过算（原 AI 结论留在 ai_verdict）
                row["retest"] = rt
                if rt["verdict"] == "fail" and r.get("verdict") not in PROBLEM_VERDICTS:
                    row["ai_verdict"], row["verdict"] = r.get("verdict"), "fail"
                elif rt["verdict"] == "pass" and r.get("verdict") == "skip":
                    row["ai_verdict"], row["verdict"] = "skip", "pass"
            it = iss.get(uid)
            if it:
                row["issue"] = it
            elif row.get("verdict") in PROBLEM_VERDICTS:
                row["issue"] = {"status": "open"}
            rows.append(row)
    rows.sort(key=lambda x: x.get("t") or 0, reverse=True)
    return rows[:limit] if limit else rows


LEDGER_COLUMNS = [("t", "时间"), ("project", "项目"), ("feature", "功能"), ("id", "测试点"), ("title", "标题"), ("verdict", "结论"),
                  ("expected", "期望"), ("actual", "实际"), ("basis", "依据"), ("steps", "复现步骤"), ("evidence", "证据"),
                  ("note", "备注"), ("uncovered", "待补测"), ("issue_status", "问题状态"), ("jira", "Jira"), ("owner", "负责人"), ("issue_note", "处理备注"),
                  ("app_version", "包版本"), ("app_code", "版本号"), ("model", "机型"), ("serial", "设备"), ("platform", "平台"),
                  ("agent", "执行者"), ("session_id", "会话"), ("uid", "台账编号")]


def ledger_csv(rows):
    """导出 CSV（UTF-8 带 BOM，Excel / WPS 直接打开不乱码）。"""
    import csv
    import io
    verd = {"pass": "通过", "fail": "失败", "mismatch": "不一致", "observe": "观察", "blocked": "受阻", "skip": "跳过"}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([t for _, t in LEDGER_COLUMNS])
    for r in rows:
        it = r.get("issue") or {}
        vals = {**r, "t": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.get("t") or 0)),
                "verdict": verd.get(r.get("verdict"), r.get("verdict")),
                "steps": "\n".join(map(str, r.get("steps") or [])), "evidence": "\n".join(map(str, r.get("evidence") or [])),
                "issue_status": ISSUE_STATUS.get(it.get("status"), "") if it else "", "jira": it.get("jira", ""),
                "owner": it.get("owner", ""), "issue_note": it.get("note", "")}
        w.writerow(["" if vals.get(k) is None else vals.get(k) for k, _ in LEDGER_COLUMNS])
    return "\ufeff" + buf.getvalue()
