"""操作记录：每个 MCP 客户端（任何 AI Agent）和控制台的每次工具调用、截图、测试结论都实时落盘，控制台的监控室据此展示。

目录（$DEVICE_QA_OUT，默认 $DEVICE_QA_HOME/out）：
  _agents/<开始时间>_<主机>_<pid>/agent.json     客户端进程：名字（MCP initialize 的 clientInfo）、pid、工作目录、最后活动时间
  _agents/<…>/events.jsonl                        该进程的全部工具调用（含不属于会话的，如 project_list、开会话失败）
  <项目>/<开始时间>_<会话id>/session.json         会话：项目、设备、客户端、状态（open / closed）、关会话时的撤销结果
  <项目>/<…>/events.jsonl                         会话内的工具调用：参数、结果、错误、耗时、截图路径
  <项目>/<…>/flow.jsonl                           桥命令级流水（每条桥命令一行，实时追加）
  <项目>/<…>/results.jsonl                        测试结论（qa_record 写入）
  <项目>/<…>/*.png                                截图
  _ledger/events/<机器 id>.jsonl                  问题状态 / 人工补测的变更记录（只追加；台账状态由它们按时间合并得出）
配了测试数据仓库（settings 的 data_repo，见 datasync.py）时，台账还会合并仓库克隆里同事的会话、问题状态。
只用标准库；写失败不影响测试本身。
"""
import copy
import getpass
import hashlib
import json
import os
import re
import socket
import sys
import threading
import time
import uuid

import settings as SET

HOST = socket.gethostname()
PID = os.getpid()
STARTED = time.time()
AGENT = {"name": "unknown", "version": ""}
RESULT_LIMIT = 100_000          # 单条事件里结果的最大字符数，超了截断（截图不在这里，只存路径）
_lock = threading.Lock()
_lock_issue = threading.Lock()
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


# ---------------------------------------------------------------- 本机身份与共享数据（测试数据仓库的本机克隆）
DATA_MARKER = ".device-qa-data"


def machine():
    """本机的固定 id（主机名 + 随机后缀，主机名改了也不变）：各机器只写自己的文件，同步到同一个仓库不会冲突。"""
    p = os.path.join(SET.home(), "machine.json")
    for _ in range(3):
        m = (read_json(p) or {}).get("id")
        if m:
            return m
        name = re.sub(r"[^A-Za-z0-9-]+", "-", HOST.split(".")[0]).strip("-")[:24] or "pc"
        try:
            os.makedirs(SET.home(), exist_ok=True)
            with open(p, "x", encoding="utf-8") as f:   # 多个进程同时首次启动：只有一个建得成，其余读它的
                json.dump({"id": f"{name}-{uuid.uuid4().hex[:4]}"}, f)
        except FileExistsError:
            time.sleep(0.05)
        except OSError:
            break
    return re.sub(r"[^A-Za-z0-9-]+", "-", HOST) or "pc"


def tester():
    name = SET.get("data_tester")
    if name:
        return name
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return machine()


def data_dir():
    """测试数据仓库的本机克隆目录（固定一个，由 datasync.py 管理，不要手改）。"""
    return os.path.join(SET.home(), "data-repo")


def shared_root():
    """配了数据仓库并且已经克隆好时返回克隆目录，否则 None（台账只有本机数据）。"""
    d = data_dir()
    return d if SET.get("data_repo") and os.path.isfile(os.path.join(d, DATA_MARKER)) else None


def _subdirs(d):
    try:
        return sorted(n for n in os.listdir(d) if not n.startswith(".") and os.path.isdir(os.path.join(d, n)))
    except OSError:
        return []


def shared_session_dirs():
    """仓库克隆里的会话：<项目>/sessions/<年月>/<开始时间>_<会话 id>/。"""
    root = shared_root()
    if not root:
        return []
    return [os.path.join(root, p, "sessions", m, d) for p in _subdirs(root) for m in _subdirs(os.path.join(root, p, "sessions"))
            for d in _subdirs(os.path.join(root, p, "sessions", m)) if "_s-" in d]


def sid_of(d):
    name = os.path.basename(d)
    return name[name.index("_s-") + 1:]


def is_shared(d):
    return os.path.abspath(d).startswith(os.path.abspath(data_dir()) + os.sep)


def _changed():
    """本机有新的结论 / 问题状态 / 任务收尾：配了数据仓库就在后台同步（失败不影响测试）。"""
    if not shared_root():
        return
    try:
        import datasync
        datasync.kick()
    except Exception:  # noqa: BLE001
        pass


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
    _changed()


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
    _changed()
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
    if is_shared(d):
        meta["shared"] = True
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


def all_session_dirs():
    """本机的会话 + 数据仓库里本机没有的会话（同一会话本机有就用本机的：本机的才有操作流水和全部截图）。"""
    local = session_dirs()
    have = {sid_of(d) for d in local}
    return local + [d for d in shared_session_dirs() if sid_of(d) not in have]


def list_sessions(limit=300, shared=False):
    """shared=True 时带上数据仓库里同事的会话（监控室只看本机）。"""
    infos = [session_info(d) for d in (all_session_dirs() if shared else session_dirs())]
    infos.sort(key=lambda m: m.get("started") or 0, reverse=True)
    return infos[:limit]


def find_session_dir(sid):
    for d in all_session_dirs():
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


def _ledger_dir():
    return os.path.join(out_root(), "_ledger")


def events_path():
    """本机的变更记录：只追加，每台机器一个文件。"""
    return os.path.join(_ledger_dir(), "events", machine() + ".jsonl")


def _event_files():
    d = os.path.join(_ledger_dir(), "events")
    try:
        out = [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith(".jsonl")]
    except OSError:
        out = []
    root = shared_root()   # 本机的排前面：同一条记录两边都有时用本机没打码的那份
    for p in _subdirs(root) if root else []:
        for m in _subdirs(os.path.join(root, p, "ledger")):
            md = os.path.join(root, p, "ledger", m)
            out += [os.path.join(md, n) for n in sorted(os.listdir(md)) if n.endswith(".jsonl")]
    return out


def _stat_sig(paths):
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((p, st.st_size, st.st_mtime_ns))
        except OSError:
            continue
    return tuple(out)


def _migrate_legacy():
    """旧版把全部状态存在一个 issues.json / retests.json 里：转成变更记录，原文件改名留底。
    还在跑的旧版进程再写出一个新的也会被并进来（记录 id 由内容算出，重复转不会重复计）。"""
    for fn, kind in (("issues.json", "issue_seed"), ("retests.json", "retest")):
        p = os.path.join(_ledger_dir(), fn)
        if not os.path.isfile(p):
            continue
        data = read_json(p)
        if not isinstance(data, dict):
            continue   # 读不懂的不动，留着人看
        for uid, it in data.items():
            if not isinstance(it, dict):
                continue
            eid = "m" + hashlib.sha1((kind + uid + json.dumps(it, sort_keys=True, ensure_ascii=False)).encode("utf-8")).hexdigest()[:15]
            ev = {"eid": eid, "kind": kind, "uid": uid, "t": it.get("updated") or it.get("t") or os.path.getmtime(p), "machine": machine()}
            append(events_path(), {**ev, "item": it} if kind == "issue_seed" else {**ev, **{k: it.get(k) for k in ("verdict", "note", "by")}})
        bak = p[:-5] + ".v1.json"
        try:
            os.replace(p, bak if not os.path.exists(bak) else p[:-5] + f".v1-{int(time.time() * 1000)}.json")
        except OSError:
            pass


# Jira 同步只按工单状态推进「已提单 / 已重开 / 待回归」的问题；别的机器拿着旧状态同步时，不能把人已经定了的结果改回去
_SYNC_BY, _SETTLED = "Jira 同步", ("verified", "invalid", "dup")
_fold_cache = {"sig": None, "data": None}


def _fold(events):
    iss, rts = {}, {}
    for e in events:
        uid, kind = e.get("uid"), e.get("kind")
        if not uid:
            continue
        if kind == "retest":
            rts[uid] = {k: e.get(k) for k in ("verdict", "note", "by", "t")}
            continue
        if kind not in ("issue", "issue_seed"):
            continue
        it = iss.setdefault(uid, {})
        if kind == "issue_seed":
            src = e.get("item") or {}
            it.update({k: v for k, v in src.items() if k not in ("history", "regress")})
            hist, regs = list(src.get("history") or []), list(src.get("regress") or [])
        else:
            vals = dict(e.get("set") or {})
            if e.get("by") == _SYNC_BY and it.get("status") in _SETTLED:
                vals.pop("status", None)
            it.update(vals)
            it["updated"] = e.get("t")
            if e.get("by"):
                it["updated_by"] = e["by"]
            regs = [e["regress"]] if e.get("regress") else []
            if "fix_notes" in vals:   # 修复说明全文在 it["fix_notes"]，历史里只记条数
                vals["fix_notes"] = f"{len(vals['fix_notes'])} 条修复说明"
            hist = [{"t": e.get("t"), "by": e.get("by"), **vals, **({"regress": regs[0].get("verdict")} if regs else {})}] if vals or regs else []
        if regs:
            have = {f"{x.get('result_uid')}@{x.get('t')}" for x in it.get("regress") or []}
            it["regress"] = (it.get("regress") or []) + [x for x in regs if f"{x.get('result_uid')}@{x.get('t')}" not in have]
        if hist:
            it["history"] = ((it.get("history") or []) + hist)[-50:]
    return iss, rts


def _state():
    """全部变更记录按时间合并成当前状态（问题, 人工补测）；文件没变就用缓存。"""
    _migrate_legacy()
    files = _event_files()
    sig = _stat_sig(files)
    if _fold_cache["sig"] != sig or _fold_cache["data"] is None:
        seen, evs = set(), []
        for p in files:
            for e in read_jsonl(p)[0]:
                if isinstance(e, dict) and e.get("eid") not in seen:
                    seen.add(e.get("eid"))
                    evs.append(e)
        evs.sort(key=lambda e: e.get("t") or 0)
        _fold_cache.update(sig=sig, data=_fold(evs))
    return _fold_cache["data"]


def issues():
    return copy.deepcopy(_state()[0])


def _who(by):
    """多人共用数据仓库时，控制台上的操作要看得出是谁做的。"""
    return f"控制台·{tester()}" if by == "控制台" and shared_root() else by


def _event(kind, uid, **kw):
    append(events_path(), {"eid": uuid.uuid4().hex[:16], "kind": kind, "uid": uid, "t": time.time(), "machine": machine(), **kw})
    _changed()


def issue_set(uid, status=None, jira=None, owner=None, note=None, by="", **extra):
    """登记 / 更新一个问题。extra 可带 role、job_id、jira_status、fix_versions、resolved_at、assignee、fix_notes（修复方在 Jira 上的回复评论）；regress=一条回归记录（追加）。"""
    if status is not None and status not in ISSUE_STATUS:
        raise ValueError(f"状态只能是 {list(ISSUE_STATUS)}")
    if extra.get("role") and extra["role"] not in ROLES:
        raise ValueError(f"岗位只能是 {list(ROLES)}")
    regress = extra.pop("regress", None)
    vals = {"status": status, "jira": jira, "owner": owner, "note": note, **{k: v for k, v in extra.items() if k in _ISSUE_KEYS}}
    with _lock_issue:
        it = issues().get(uid) or {}
        changed = {}
        for k, v in vals.items():
            if v is None:
                continue
            v = v if isinstance(v, (list, dict, int, float)) else str(v).strip()
            if it.get(k) != v:
                changed[k] = v
        if changed or regress:
            _event("issue", uid, by=_who(by), set=changed, **({"regress": regress} if regress else {}))
            it = issues().get(uid) or {}
    return it


def retests():
    return copy.deepcopy(_state()[1])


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
    _event("retest", uid, verdict=verdict, note=str(note or "").strip(), by=_who(by))
    return retests()[uid]


def ledger_sig():
    """台账的变化指纹（各会话 results.jsonl 与问题变更记录的大小 + 修改时间，含数据仓库里的）：控制台轮询它，变了才重新拉台账。"""
    n, t = 0, 0
    for _, size, mt in _stat_sig([os.path.join(d, "results.jsonl") for d in all_session_dirs()] + _event_files()):
        n += size
        t = max(t, mt)
    return f"{n}:{t / 1e9:.3f}"


_rows_cache = {}


def _shared_jsonl(path):
    """数据仓库里的文件同步时才变：按大小和修改时间缓存，台账不用每次重读同事的全部历史。"""
    sig = _stat_sig([path])
    hit = _rows_cache.get(path)
    if not hit or hit[0] != sig:
        hit = _rows_cache[path] = (sig, read_jsonl(path)[0])
    return hit[1]


IMG_RE = re.compile(r"\.(png|jpe?g|webp)$", re.I)


def with_evidence(d, rec, shared_dirs=None):
    """证据换成本机能打开的路径：数据仓库里的会话记的是相对路径；本机截图清理掉了的，用仓库里压缩过的那份。"""
    out, hit = [], False
    for e in rec.get("evidence") or []:
        s = str(e)
        p = s if os.path.isabs(s) else os.path.join(d, s)
        if IMG_RE.search(s) and not os.path.isfile(p) and not is_shared(d):
            sd = (shared_dirs if shared_dirs is not None else {sid_of(x): x for x in shared_session_dirs()}).get(sid_of(d))
            p = os.path.join(sd, "evidence", os.path.splitext(os.path.basename(s))[0] + ".jpg") if sd else p
        if p != s and IMG_RE.search(s) and os.path.isfile(p):
            e, hit = p, True
        out.append(e)
    return {**rec, "evidence": out} if hit else rec


def ledger(limit=None, dirs=None):
    """全部测试结论（新的在前），含数据仓库里同事测的。每行带会话的项目、设备、机型、包版本、客户端、测试人，以及问题处理状态。
    dirs：只汇总这些会话目录（生成仓库里的版本汇总用）。"""
    iss, rts = issues(), retests()
    rows, me, host = [], tester(), machine()
    shared_dirs = {sid_of(x): x for x in shared_session_dirs()}
    for d in all_session_dirs() if dirs is None else dirs:
        sh = is_shared(d)
        recs = _shared_jsonl(os.path.join(d, "results.jsonl")) if sh else read_jsonl(os.path.join(d, "results.jsonl"))[0]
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
            row = {**with_evidence(d, r, shared_dirs), "uid": uid, "id": k, "shared": sh,
                   "tester": (meta.get("tester") or "") if sh else me, "machine": (meta.get("machine") or "") if sh else host, "session_id": sid, "project": meta.get("project") or os.path.basename(os.path.dirname(d)),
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
                  ("agent", "执行者"), ("tester", "测试人"), ("machine", "测试机器"), ("session_id", "会话"), ("uid", "台账编号")]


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
