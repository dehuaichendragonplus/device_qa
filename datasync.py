#!/usr/bin/env python3
"""测试数据同步：把测试结论、问题状态、已结束的任务同步到一个 git 私有仓库，多台机器合并看台账。

    python3 datasync.py setup <私有仓库地址>     # 克隆（空仓库会初始化）、写进设置、同步一次
    python3 datasync.py sync                     # 立即同步
    python3 datasync.py status
    python3 datasync.py prune [--days 30] [--apply]   # 清理本机旧截图；不带 --apply 只列出来

仓库结构（每台机器只写自己的文件）：
    <项目>/sessions/<年月>/<开始时间>_<会话 id>/   session.json、results.jsonl、evidence/*.jpg（只有问题截图，压缩过）
    <项目>/jobs/<任务 id>.json                     已结束的测试 / 回归任务快照（别的机器只读，不会被 AI 领走）
    <项目>/ledger/<机器 id>/<年月>.jsonl           问题状态、人工补测的变更记录
    <项目>/README.md、<项目>/summary/<版本>.md     自动生成的版本测试汇总

同步方式：本机产物目录（$DEVICE_QA_OUT）是源头，仓库克隆（$DEVICE_QA_HOME/data-repo）只是它的导出。每次同步 =
对齐远端最新 → 从本机产物重新导出 → 提交推送；推送时被别人抢先就从头再来。所以不需要合并、不会有冲突，
断网时什么都不丢，联网后下一次同步自动补上。克隆目录里手改的内容会被覆盖。

不上传：操作流水（events / flow）、通过用例的截图、Jira 附件包、设置（含 Jira token）。
上传前只保留白名单字段，并去掉本机路径、邮箱、token，设备号只留末 4 位。
"""
import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import compat as C  # noqa: E402
import record as R  # noqa: E402
import settings as SET  # noqa: E402

FORMAT = 1                      # 导出格式版本：改了导出内容就加一，所有会话会重新导出
IMG_EDGE, IMG_QUALITY = 1600, 80
RAW_IMG_CAP = 1_500_000         # 本机没有压缩图片的工具时，只传不超过这么大的原图
PUSH_TRIES = 5
UNASSIGNED = "_unassigned"      # 找不到所属会话的变更记录放这里

RESULT_KEYS = ("t", "id", "title", "verdict", "feature", "expected", "actual", "basis", "steps", "evidence", "note", "uncovered",
               "uncovered_needs", "job_id", "test_version", "matches_intel", "owner_role", "owner_reason", "manual_needs", "fixed", "config_warning")
SESSION_KEYS = ("session_id", "project", "platform", "serial", "model", "test_account", "note", "bridge", "adapter", "app_id", "screen",
                "features", "app_version", "started", "closed_at", "status", "irreversible", "job_id")
JOB_KEYS = ("id", "kind", "project", "version", "title", "items", "platform", "test_account", "note", "status", "created", "created_by",
            "parent_job", "finished", "summary", "updated", "conn")
EVENT_KEYS = ("eid", "kind", "uid", "t", "machine", "by", "set", "regress", "item", "verdict", "note")


class DataError(Exception):
    pass


# ---------------------------------------------------------------- 打码
_HOME_RE = re.compile(r"(?:/Users|/home)/[^/\s\"'<>|]+|[A-Za-z]:\\+Users\\+[^\\\s\"'<>|]+")
_MAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_JWT_RE = re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}(?:\.[\w-]*)?")
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[\w\-.~+/]{12,}=*")
_SECRET_RE = re.compile(r"(?i)((?:[\w-]*token|secret|password|passwd|authorization|api[_-]?key|密码|口令)[\"']?\s*[:=：]\s*[\"']?)([A-Za-z0-9_\-.~+/]{8,}=*)")


def mask_serial(s):
    s = str(s or "")
    return "…" + s[-4:] if len(s) > 4 else s


def scrub(v, serials=()):
    """去掉本机路径、邮箱、密钥，设备号打码；字典、列表逐层处理。"""
    if isinstance(v, str):
        for s in serials:
            if s and len(s) >= 6:
                v = v.replace(s, mask_serial(s))
        v = _HOME_RE.sub("~", v)
        v = _JWT_RE.sub("<token>", v)
        v = _BEARER_RE.sub(r"\1 <token>", v)
        v = _SECRET_RE.sub(r"\1<已隐藏>", v)
        return _MAIL_RE.sub("<邮箱>", v)
    if isinstance(v, dict):
        return {k: (mask_serial(x) if k == "serial" and isinstance(x, str) else scrub(x, serials)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [scrub(x, serials) for x in v]
    return v


def redact_url(u):
    return re.sub(r"(?<=://)[^/@\s]+@", "", str(u or ""))


# ---------------------------------------------------------------- git
def _git(*args, cwd=None, timeout=120):
    """返回 (成功, 输出)。不弹凭据输入框：后台同步没人能答。"""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    kw = {"creationflags": 0x08000000} if C.IS_WIN else {}
    try:
        r = subprocess.run(["git", *(["-C", cwd] if cwd else []), *args], capture_output=True, stdin=subprocess.DEVNULL, env=env, timeout=timeout, **C.TEXT, **kw)
    except subprocess.TimeoutExpired:
        return False, f"git {args[0]} 超时（{timeout} 秒）"
    except OSError as e:
        return False, f"git 运行不了：{e}"
    return r.returncode == 0, redact_url((r.stdout + r.stderr).strip())


def _must(what, *args, **kw):
    ok, out = _git(*args, **kw)
    if not ok:
        raise DataError(f"{what}失败：{out.splitlines()[-1] if out else '没有输出'}")
    return out


def _branch(root):
    """当前分支；空仓库（还没有提交）固定用 main，免得各机器的默认分支名不一样。"""
    if not _git("rev-parse", "--verify", "-q", "HEAD", cwd=root)[0]:
        _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=root)
        return "main"
    ok, b = _git("symbolic-ref", "--short", "HEAD", cwd=root)
    return b if ok and b else "main"


def _align(root):
    """对齐远端最新。克隆只是本机产物的导出，直接重置，不做合并。"""
    _must("拉取数据仓库", "fetch", "-q", "origin", cwd=root)
    b = _branch(root)
    if _git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{b}", cwd=root)[0]:
        _must("对齐远端", "reset", "-q", "--hard", f"refs/remotes/origin/{b}", cwd=root)
        _git("clean", "-fdq", cwd=root)
    return b


def _commit(root, msg):
    ident = []
    if not _git("config", "user.email", cwd=root)[1]:
        ident = ["-c", f"user.name={R.tester()}", "-c", f"user.email={R.machine()}@device-qa.invalid"]
    _must("提交", *ident, "commit", "-q", "--no-verify", "-m", msg, cwd=root)


# ---------------------------------------------------------------- 状态、锁
def _p(name):
    return os.path.join(SET.home(), name)


def load_state():
    return R.read_json(_p("datasync.json"), {}) or {}


def _save_state(**kw):
    st = load_state()
    st.update(kw)
    R.write_json(_p("datasync.json"), st)
    return st


@contextlib.contextmanager
def _lock():
    """同一台机器上控制台、各 AI 进程、后台同步互斥。"""
    os.makedirs(SET.home(), exist_ok=True)
    with open(_p("datasync.lock"), "a+") as f:
        C.lock_file(f)
        try:
            yield
        finally:
            C.unlock_file(f)


def _rm(p):
    with contextlib.suppress(OSError):
        os.remove(p)


# ---------------------------------------------------------------- 导出
def _write(path, data):
    """内容有变化才写；返回是否写了。"""
    data = data.encode("utf-8") if isinstance(data, str) else data
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return True


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1, default=str) + "\n"


def _jsonl(rows):
    return "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows)


def shrink(src, dst):
    """截图压成 JPEG（长边 1600）：Pillow → macOS 自带 sips → 原图不大就原样传。返回写出的文件名，传不了返回 None。"""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp.jpg"
    try:
        try:
            from PIL import Image
        except ImportError:
            Image = None
        if Image:
            with Image.open(src) as im:
                im = im.convert("RGB")
                im.thumbnail((IMG_EDGE, IMG_EDGE))
                im.save(tmp, "JPEG", quality=IMG_QUALITY, optimize=True)
        elif shutil.which("sips"):
            r = subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", str(IMG_QUALITY), "-Z", str(IMG_EDGE), src, "--out", tmp],
                               capture_output=True, timeout=60)
            if r.returncode != 0 or not os.path.isfile(tmp):
                raise OSError("sips 转换失败")
        else:
            raise OSError("没有可用的图片压缩工具")
        os.replace(tmp, dst)
        return os.path.basename(dst)
    except Exception:  # noqa: BLE001  图坏了 / 没工具：不影响结论同步
        _rm(tmp)
        try:
            if os.path.getsize(src) <= RAW_IMG_CAP:
                raw = os.path.splitext(dst)[0] + os.path.splitext(src)[1].lower()
                shutil.copyfile(src, raw)
                return os.path.basename(raw)
        except OSError:
            pass
        return None


def _finished(d):
    """结束了的会话（含进程已退出的中断会话）才导出，正在测的不导出。"""
    m = R.read_json(os.path.join(d, "session.json")) or {}
    return m.get("status") != "open" or R._alive(m.get("pid"), m.get("host")) is False


def _session_sig(d):
    out = []
    for n in ("results.jsonl", "session.json"):
        try:
            st = os.stat(os.path.join(d, n))
            out.append(f"{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            out.append("-")
    return f"{FORMAT}|" + "|".join(out)


def _events_sig():
    try:
        st = os.stat(R.events_path())
        return f"{FORMAT}|{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return f"{FORMAT}|-"


def exportable():
    """有测试结论的本机会话。没有结论的会话（探索、手动操作）没有可共享的内容，不上传。"""
    out = []
    for d in R.session_dirs():
        p = os.path.join(d, "results.jsonl")
        if os.path.isfile(p) and os.path.getsize(p) and _finished(d):
            out.append(d)
    return sorted(out)


def _project_of(d):
    return os.path.basename(os.path.dirname(d))


def session_dest(root, d):
    name = os.path.basename(d)
    return os.path.join(root, _project_of(d), "sessions", name[:6] if name[:6].isdigit() else "000000", name)


def _keep_image(r, iss, rts):
    """只上传要给别人看的截图：有问题的结论、提过单的、人工补测没通过的。"""
    uid_issue, rt = iss or {}, rts or {}
    return r.get("verdict") in R.PROBLEM_VERDICTS or bool(uid_issue.get("jira")) or rt.get("verdict") == "fail"


def _in_out(p):
    """只收产物目录里的图：AI 记证据时写的别处路径不跟着传出去。"""
    root = os.path.realpath(R.out_root())
    rp = os.path.realpath(p)
    return os.path.isfile(rp) and rp.startswith(root + os.sep)


def export_session(root, d, iss, rts):
    dest = session_dest(root, d)
    meta = R.session_info(d)
    sid = meta["session_id"]
    recs = [r for r in R.read_jsonl(os.path.join(d, "results.jsonl"))[0] if isinstance(r, dict)]
    serials = [meta.get("serial")] if meta.get("serial") else []
    changed = False
    out = {k: meta.get(k) for k in SESSION_KEYS if meta.get(k) not in (None, "")}
    ag = meta.get("agent") or {}
    out.update(project=_project_of(d), schema=FORMAT, tester=R.tester(), machine=R.machine(), agent={k: ag.get(k) for k in ("name", "version") if ag.get(k)})
    if meta["state"] == "interrupted":
        out.update(status="closed", interrupted=True)
    old = R.read_json(os.path.join(dest, "session.json")) or {}
    if old.get("tester"):   # 署名以第一次同步时为准：后来改了「测试人」不改历史
        out["tester"], out["machine"] = old["tester"], old.get("machine") or out["machine"]
    changed |= _write(os.path.join(dest, "session.json"), _json(scrub(out, serials)))
    # 同一用例记多次以最后一次为准；要不要传截图按最后一次的结论判
    last = {}
    for r in recs:
        last[r.get("id") or r.get("title")] = r
    names = {}   # 截图原路径 → 仓库里的文件名（None = 不上传）

    def src(e):
        p = e if os.path.isabs(e) else os.path.join(d, e)
        return p if _in_out(p) else os.path.join(d, os.path.basename(e))   # 产物目录搬过家，记的绝对路径已经失效：按文件名在会话目录里找

    # 先传完图再写结论：同一张图可能被好几条结论引用，不能让先写的那条以为它没上传
    for r in recs:
        k = r.get("id") or r.get("title")
        keep = _keep_image(last[k], iss.get(f"{sid}/{k}"), rts.get(f"{sid}/{k}"))
        for e in (str(x) for x in r.get("evidence") or []):
            p = src(e)
            if not R.IMG_RE.search(e) or names.get(p):
                continue
            stem = re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(e))[0])
            names[p] = next((n for n in (stem + x for x in (".jpg", ".png", ".jpeg", ".webp"))
                             if os.path.isfile(os.path.join(dest, "evidence", n))), None)   # 传过的不重传（本机的可能已清理）
            if keep and not names[p] and _in_out(p):
                names[p] = shrink(p, os.path.join(dest, "evidence", stem + ".jpg"))
                changed |= bool(names[p])
    rows = []
    for r in recs:
        row = {x: r[x] for x in RESULT_KEYS if r.get(x) not in (None, "")}
        row["evidence"] = [e if not R.IMG_RE.search(e) else "evidence/" + names[src(e)] if names.get(src(e))
                           else f"{os.path.basename(e)}（截图只在测试机上，没有上传）" for e in (str(x) for x in r.get("evidence") or [])]
        rows.append(scrub(row, serials))
    changed |= _write(os.path.join(dest, "results.jsonl"), _jsonl(rows))
    return changed


def _all_serials():
    out = set()
    for d in R.session_dirs():
        s = (R.read_json(os.path.join(d, "session.json")) or {}).get("serial")
        if s:
            out.add(s)
    return sorted(out, key=len, reverse=True)


def export_jobs(root, serials):
    """已结束的测试 / 回归任务。排队、执行中的不上传：AI 默认领最早的排队任务，同步过去会被别人的 AI 领走。"""
    import jobs as J
    n, projects = 0, set()
    for j in J.list_jobs(limit=10 ** 6):
        if j.get("kind") not in ("test", "custom", "regress") or j.get("status") in J.ACTIVE or not j.get("project"):
            continue
        dest = os.path.join(root, j["project"], "jobs", j["id"] + ".json")
        old = R.read_json(dest) or {}
        if old.get("updated") and old["updated"] == j.get("updated") and old.get("schema") == FORMAT:
            continue
        cl = j.get("claimed") or {}
        out = {k: j.get(k) for k in JOB_KEYS if j.get(k) not in (None, "")}
        out.update(schema=FORMAT, tester=old.get("tester") or R.tester(), machine=R.machine(),
                   claimed={k: cl.get(k) for k in ("agent", "t") if cl.get(k)},
                   events=[{k: e.get(k) for k in ("t", "what", "by") if e.get(k)} for e in j.get("events") or []])
        if _write(dest, _json(_no_paths(scrub(out, serials)))):
            n += 1
            projects.add(j["project"])
    return n, projects


def _no_paths(v):
    """任务里引用的截图是测试机上的路径，别的机器打不开：只留文件名。"""
    if isinstance(v, str):
        return os.path.basename(v.replace("\\", "/")) if v.startswith(("~/", "~\\")) and R.IMG_RE.search(v) else v
    if isinstance(v, dict):
        return {k: _no_paths(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_no_paths(x) for x in v]
    return v


def export_events(root, serials):
    """本机的变更记录按项目、月份写进自己的文件。和仓库里已有的取并集：本机目录清空过也不会把历史冲掉。"""
    proj = {R.sid_of(d): _project_of(d) for d in R.session_dirs()}
    proj.update({R.sid_of(d): os.path.relpath(d, root).split(os.sep)[0] for d in R.shared_session_dirs()})
    groups = {}
    for e in R.read_jsonl(R.events_path())[0]:
        if not isinstance(e, dict) or not e.get("uid") or not e.get("eid"):
            continue
        p = proj.get(str(e["uid"]).split("/", 1)[0]) or UNASSIGNED
        groups.setdefault((p, time.strftime("%Y%m", time.localtime(e.get("t") or 0))), []).append(
            _no_paths(scrub({k: e[k] for k in EVENT_KEYS if e.get(k) not in (None, "")}, serials)))
    n, projects = 0, set()
    for (p, month), evs in groups.items():
        dest = os.path.join(root, p, "ledger", R.machine(), month + ".jsonl")
        merged = {e.get("eid"): e for e in R.read_jsonl(dest)[0]}
        before = len(merged)
        for e in evs:
            merged.setdefault(e["eid"], e)
        if len(merged) != before:
            _write(dest, _jsonl(sorted(merged.values(), key=lambda e: (e.get("t") or 0, e.get("eid") or ""))))
            n += len(merged) - before
            projects.add(p)
    return n, projects


README = """# device-qa 测试数据

由 device-qa 自动写入（工具仓库里的 `datasync.py`），**不要手改**：每次同步都会用测试机上的数据重新导出。

- `<项目>/README.md`：各版本测试汇总的入口
- `<项目>/summary/<版本>.md`：版本测试汇总
- `<项目>/sessions/`：测试会话的结论与问题截图
- `<项目>/jobs/`：已结束的测试任务
- `<项目>/ledger/`：问题状态、人工补测的变更记录

接入：`python3 <device-qa>/datasync.py setup <本仓库地址>`，或在控制台「设置 → 数据同步」里填。
这里有未上线内容和截图，仓库必须保持私有。
"""


def _init_files(root):
    changed = False
    for name, text in ((R.DATA_MARKER, "device-qa 测试数据仓库标记，不要删除\n"), ("README.md", README), (".gitattributes", "* -text\n*.jpg binary\n*.png binary\n")):
        if not os.path.exists(os.path.join(root, name)):
            changed |= _write(os.path.join(root, name), text)
    return changed


def export(root):
    """把本机有变化的数据写进克隆目录。返回 {sessions, jobs, events, projects, sigs}。"""
    st = load_state()
    pushed, ev_sig = st.get("pushed") or {}, _events_sig()
    _init_files(root)
    iss, rts = R.issues(), R.retests()
    # 问题状态变了，某条结论可能刚提了单、要补传截图：所有会话都过一遍（内容没变不会产生提交）
    full = st.get("events_sig") != ev_sig
    sigs, n, projects = {}, 0, set()
    for d in exportable():
        name, sig = os.path.basename(d), _session_sig(d)
        sigs[name] = sig
        if not full and pushed.get(name) == sig and os.path.isfile(os.path.join(session_dest(root, d), "results.jsonl")):
            continue
        if export_session(root, d, iss, rts):
            n += 1
            projects.add(_project_of(d))
    serials = _all_serials()
    ne, p2 = export_events(root, serials)
    nj, p3 = export_jobs(root, serials)
    projects |= p2 | p3
    for p in projects - {UNASSIGNED}:
        write_summary(root, p)
    return {"sessions": n, "events": ne, "jobs": nj, "projects": sorted(projects), "sigs": sigs, "events_sig": ev_sig}


# ---------------------------------------------------------------- 版本测试汇总（只用仓库里的数据；只在这个项目有新数据时重写，免得各机器来回改）
VNAME = {"pass": "通过", "fail": "失败", "mismatch": "不一致", "blocked": "受阻", "observe": "观察", "skip": "跳过"}
VORDER = ("pass", "fail", "mismatch", "blocked", "observe", "skip")
NO_VERSION = "未标版本"


def _cell(v, n=200):
    v = str(v if v is not None else "").replace("|", "\\|").replace("\n", " ").strip()
    return v if len(v) <= n else v[:n] + "…"


def _t(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else ""


def _rate(c):
    judged = sum(c.get(v, 0) for v in ("pass", "fail", "mismatch"))
    return f"{c.get('pass', 0) / judged:.1%}" if judged else "—"


def _count(rows):
    c = {}
    for r in rows:
        c[r.get("verdict")] = c.get(r.get("verdict"), 0) + 1
    return c


def _table(title, groups):
    L = [f"| {title} | 用例 | " + " | ".join(VNAME[v] for v in VORDER) + " | 通过率 |", "|---|---|" + "---|" * (len(VORDER) + 1)]
    for k in sorted(groups, key=str):
        c = _count(groups[k])
        L.append(f"| {_cell(k) or '—'} | {len(groups[k])} | " + " | ".join(str(c.get(v, 0)) for v in VORDER) + f" | {_rate(c)} |")
    return L + [""]


def _group(rows, key):
    out = {}
    for r in rows:
        out.setdefault(key(r), []).append(r)
    return out


def summary_markdown(project, version, rows, link_base=None):
    """rows：这个项目这个版本的台账行。同一平台同一用例取最新一次结论。"""
    latest = {}
    for r in sorted(rows, key=lambda r: (r.get("t") or 0, r.get("uid") or "")):
        latest[((r.get("platform") or "").lower(), r.get("feature") or "", r.get("id"))] = r
    cur = sorted(latest.values(), key=lambda r: (r.get("feature") or "", str(r.get("id")), r.get("platform") or ""))
    c = _count(cur)
    closed = ("verified", "closed", "invalid", "dup")
    # 问题登记在首次发现的那条结论上：回归通过后最新结论是通过，原问题也已关闭
    probs = [r for r in sorted(rows, key=lambda r: (r.get("feature") or "", str(r.get("id")), r.get("t") or 0))
             if (r.get("issue") or {}).get("status") and r["issue"]["status"] not in closed
             and (r["issue"].get("jira") or latest[((r.get("platform") or "").lower(), r.get("feature") or "", r.get("id"))] is r)]
    human = [r for r in cur if R.needs_human(r) and not r.get("retest")]
    L = [f"# {project} {version} 测试汇总", "", f"数据截至 {_t(max((r.get('t') or 0 for r in rows), default=0))}，由 device-qa 自动生成。", "",
         f"- 已测用例 {len(cur)} 条，通过率 {_rate(c)}（通过 ÷（通过 + 失败 + 不一致））",
         f"- 没关闭的问题 {len(probs)} 个，待人工补测 {len(human)} 条", "", "## 结论", ""]
    L += _table("平台", _group(cur, lambda r: {"android": "Android", "ios": "iOS"}.get((r.get("platform") or "").lower(), r.get("platform") or "")))
    L += ["## 按需求", ""] + _table("需求", _group(cur, lambda r: r.get("feature") or ""))
    L += ["## 没关闭的问题", ""]
    if probs:
        L += ["| 需求 | 用例 | 结论 | 期望 | 实际 | 状态 | Jira | 测试人 | 截图 |", "|---|---|---|---|---|---|---|---|---|"]
        for r in probs:
            it, shots = r["issue"], []
            for e in r.get("evidence") or []:
                if link_base and os.path.isabs(str(e)) and R.is_shared(str(e)):
                    shots.append(f"[图{len(shots) + 1}]({os.path.relpath(str(e), link_base).replace(os.sep, '/').replace(' ', '%20')})")
            L.append(f"| {_cell(r.get('feature'))} | {_cell(r.get('title') or r.get('id'))} | {VNAME.get(r.get('verdict'), r.get('verdict'))} | {_cell(r.get('expected'))} | "
                     f"{_cell(r.get('actual'))} | {R.ISSUE_STATUS.get(it['status'], it['status'])} | {_cell(it.get('jira')) or '—'} | {_cell(r.get('tester'))} | {' '.join(shots) or '—'} |")
    else:
        L.append("没有。")
    L += ["", "## 待人工补测", ""]
    if human:
        L += ["| 需求 | 用例 | 没测到的部分 |", "|---|---|---|"]
        L += [f"| {_cell(r.get('feature'))} | {_cell(r.get('title') or r.get('id'))} | {_cell(r.get('uncovered') or '、'.join(r.get('manual_needs') or []) or r.get('note') or 'AI 没测')} |" for r in human]
    else:
        L.append("没有。")
    L += ["", "## 测试投入", "", "| 测试人 | 机型 | 会话 | 结论 | 最近一次 |", "|---|---|---|---|---|"]
    for (who, model), rs in sorted(_group(rows, lambda r: (r.get("tester") or "", r.get("model") or r.get("serial") or "")).items()):
        L.append(f"| {_cell(who) or '—'} | {_cell(model) or '—'} | {len({r.get('session_id') for r in rs})} | {len(rs)} | {_t(max(r.get('t') or 0 for r in rs))} |")
    return "\n".join(L) + "\n", {"cases": len(cur), "counts": c, "rate": _rate(c), "open": len(probs), "human": len(human),
                                  "last": max((r.get("t") or 0 for r in rows), default=0)}


def _version_of(r):
    return str(r.get("test_version") or r.get("app_version") or NO_VERSION)


def _vkey(v):
    return [(1, int(x), "") if x.isdigit() else (0, 0, x) for x in re.split(r"[.\-]", v)]


def write_summary(root, project):
    dirs = [d for d in R.shared_session_dirs() if os.path.relpath(d, root).split(os.sep)[0] == project]
    by_v = _group(R.ledger(dirs=dirs), _version_of)
    base = os.path.join(root, project, "summary")
    L = [f"# {project} 测试汇总", "", "| 版本 | 用例 | 通过率 | 没关闭的问题 | 待人工补测 | 最近测试 |", "|---|---|---|---|---|---|"]
    for v in sorted(by_v, key=_vkey, reverse=True):
        md, s = summary_markdown(project, v, by_v[v], base)
        fn = re.sub(r"[^\w.-]+", "_", v) + ".md"
        _write(os.path.join(base, fn), scrub(md))
        L.append(f"| [{_cell(v)}](summary/{fn}) | {s['cases']} | {s['rate']} | {s['open']} | {s['human']} | {_t(s['last'])} |")
    if by_v:
        _write(os.path.join(root, project, "README.md"), "\n".join(L) + "\n")


# ---------------------------------------------------------------- 同步
def _message(x):
    what = [f"{x[k]} {n}" for k, n in (("sessions", "个会话"), ("events", "条问题变更"), ("jobs", "个任务")) if x[k]]
    return f"data({'、'.join(x['projects']) or '仓库'}): {R.tester()} 同步{'、'.join(what) or '仓库说明'}"


def sync():
    """同步一次（对齐 → 导出 → 推送）。返回 {sessions, events, jobs, pushed, rev}；失败抛 DataError，本机数据不受影响。"""
    root = R.shared_root() or (R.data_dir() if SET.get("data_repo") and os.path.isdir(os.path.join(R.data_dir(), ".git")) else None)
    if not root:
        raise DataError("还没接入测试数据仓库：先在控制台「设置 → 数据同步」填私有仓库地址")
    with _lock():
        _rm(_p("datasync.pending"))   # 先删标记再导出：之后的新变更会另起一次同步
        try:
            for i in range(PUSH_TRIES):
                branch = _align(root)
                x = export(root)
                _must("暂存", "add", "-A", cwd=root)
                done = {"sessions": x["sessions"], "events": x["events"], "jobs": x["jobs"], "pushed": False}
                if _git("diff", "--cached", "--quiet", cwd=root)[0]:
                    break
                _commit(root, _message(x))
                ok, out = _git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=root, timeout=300)
                if ok:
                    _git("update-ref", f"refs/remotes/origin/{branch}", "HEAD", cwd=root)
                    done["pushed"] = True
                    break
                if not re.search(r"rejected|fetch first|non-fast-forward|cannot lock ref|failed to update ref|stale info", out):
                    raise DataError(f"推送失败：{out.splitlines()[-1] if out else '没有输出'}")
                time.sleep(0.3 * (i + 1))   # 别人刚推过：重新对齐再导出
            else:
                raise DataError("推送一直被抢先，稍后会自动重试")
            rev = _git("rev-parse", "--short", "HEAD", cwd=root)[1]
            now = time.time()
            _save_state(last_try=now, last_ok=now, last_error=None, rev=rev, pushed=x["sigs"], events_sig=x["events_sig"])
            return {**done, "rev": rev}
        except Exception as e:  # noqa: BLE001  后台同步没人看得到异常：记下来给控制台显示
            msg = str(e) if isinstance(e, DataError) else f"导出测试数据失败：{type(e).__name__}: {e}"
            _save_state(last_try=time.time(), last_error=msg)
            raise DataError(msg) from e


def refresh():
    """提单、同步 Jira 前先拿到同事最新的状态。没接入返回 None；失败返回提示文字，不拦操作。"""
    if not R.shared_root():
        return None
    try:
        sync()
        return None
    except DataError as e:
        return f"没能先同步测试数据仓库（{e}），看不到同事刚做的改动"


def kick():
    """后台同步：起一个独立进程，AI 会话关掉也能跑完。几秒内的多次变更合成一次。"""
    if not SET.get("data_auto_sync") or not R.shared_root():
        return False
    p = _p("datasync.pending")
    try:
        if time.time() - os.path.getmtime(p) < 120:
            return False   # 已经有一个在排队，它开始导出前会带上这次的变更
        os.remove(p)
    except OSError:
        pass
    try:
        os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except OSError:
        return False
    kw = {"creationflags": 0x00000200 | 0x08000000} if C.IS_WIN else {"start_new_session": True}
    try:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "sync", "--delay", "3", "--quiet"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=HERE, **kw)
        return True
    except OSError:
        _rm(p)
        return False


def watch():
    """控制台后台线程：定时同步。"""
    while True:
        m = float(SET.get("data_sync_minutes") or 0)
        time.sleep(max(60.0, m * 60) if m > 0 else 60)
        if m > 0 and SET.get("data_auto_sync") and R.shared_root():
            try:
                sync()
            except Exception as e:  # noqa: BLE001
                print(f"[data] 同步失败：{e}", flush=True)


# ---------------------------------------------------------------- 接入
def is_public(url):
    """GitHub 仓库是否公开：不带凭据去查，查得到就是公开的。其他 git 服务 / 网络不通返回 None（不知道）。"""
    m = re.search(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    if not m:
        return None
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{m[1]}/{m[2]}", headers={"User-Agent": "device-qa", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=10):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except (OSError, ValueError):
        return None


def setup(url):
    """接入数据仓库：克隆到本机，空仓库由第一次同步初始化。公开仓库、已有别的内容的仓库拒绝。"""
    url = (url or "").strip()
    if not url or url.startswith("-"):
        raise DataError("请填测试数据仓库的 git 地址")
    if re.search(r"://[^/@\s]*:[^/@\s]+@", url):
        raise DataError("地址里不要带密码或 token：用 gh auth login 或 git 凭据管理器登录")
    pub = is_public(url)
    if pub:
        raise DataError("这是公开仓库，测试数据里有未上线内容，只能用私有仓库")
    with _lock():
        root = R.data_dir()
        cur = _git("remote", "get-url", "origin", cwd=root)[1] if os.path.isdir(os.path.join(root, ".git")) else None
        if cur != redact_url(url):
            os.makedirs(SET.home(), exist_ok=True)
            tmp = tempfile.mkdtemp(prefix="data-repo.", dir=SET.home())
            try:
                _must("克隆数据仓库", "clone", "-q", "--", url, tmp, timeout=600)
                empty = not _git("rev-parse", "--verify", "-q", "HEAD", cwd=tmp)[0]
                if not empty and not os.path.isfile(os.path.join(tmp, R.DATA_MARKER)):
                    others = [n for n in os.listdir(tmp) if n != ".git" and n.lower() not in ("readme.md", "license", ".gitignore")]
                    if others:
                        raise DataError(f"这个仓库里已经有别的内容（{'、'.join(sorted(others)[:5])}），请新建一个空的私有仓库")
                if os.path.exists(root):   # 换仓库：旧克隆留底，不删
                    os.replace(root, root + time.strftime(".bak-%Y%m%d%H%M%S"))
                os.replace(tmp, root)
                _save_state(pushed={}, events_sig=None, rev=None, last_ok=None, last_error=None)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        SET.save({"data_repo": url})
    out = sync()
    if pub is None:
        out["warning"] = "没能确认这个仓库是不是私有的，请自己核对一下"
    return out


def status():
    root, st = R.shared_root(), load_state()
    out = {"configured": bool(SET.get("data_repo")), "ready": bool(root), "url": redact_url(SET.get("data_repo")), "dir": R.data_dir(), "tester": R.tester(),
           "machine": R.machine(), "auto": bool(SET.get("data_auto_sync")), "minutes": SET.get("data_sync_minutes"),
           "last_ok": st.get("last_ok"), "last_error": st.get("last_error"), "rev": st.get("rev"), "pending": 0, "machines": [], "sessions": 0}
    if not root:
        return out
    pushed = st.get("pushed") or {}
    out["pending"] = sum(1 for d in exportable() if pushed.get(os.path.basename(d)) != _session_sig(d)) + (1 if st.get("events_sig") != _events_sig() else 0)
    by = {}
    for d in R.shared_session_dirs():
        m = R.read_json(os.path.join(d, "session.json")) or {}
        x = by.setdefault(m.get("machine") or "?", {"machine": m.get("machine") or "?", "testers": set(), "sessions": 0, "last": 0})
        x["testers"].add(m.get("tester") or "")
        x["sessions"] += 1
        x["last"] = max(x["last"], m.get("closed_at") or m.get("started") or 0)
    out["machines"] = sorted(({**x, "testers": sorted(x["testers"])} for x in by.values()), key=lambda x: -x["last"])
    out["sessions"] = sum(x["sessions"] for x in by.values())
    out["summaries"] = [{"project": p, "version": fn[:-3], "path": os.path.join(root, p, "summary", fn)}
                        for p in R._subdirs(root) for fn in sorted(os.listdir(os.path.join(root, p, "summary")) if os.path.isdir(os.path.join(root, p, "summary")) else [], reverse=True)
                        if fn.endswith(".md")]
    return out


# ---------------------------------------------------------------- 清理本机旧截图
def prune(days=30, apply=False):
    """删本机旧会话里的截图，结论和操作流水不动。只动：已同步到仓库的、结束超过 days 天的会话；
    留着：除「通过」以外的结论引用的截图（提单、策划确认还要看）。没同步过的会话、没有结论的会话不碰。"""
    days = float(days)
    if days < 1:
        raise DataError("至少保留 1 天")
    root = R.shared_root()
    if not root:
        raise DataError("先接入测试数据仓库：没有备份时不清理")
    out = {"days": days, "applied": bool(apply), "sessions": [], "files": 0, "bytes": 0, "failed": 0}
    with _lock():
        pushed = load_state().get("pushed") or {}
        for d in exportable():
            meta = R.session_info(d)
            end = meta.get("closed_at") or meta.get("last_activity") or 0
            if pushed.get(os.path.basename(d)) != _session_sig(d) or not os.path.isfile(os.path.join(session_dest(root, d), "results.jsonl")) \
                    or time.time() - end < days * 86400:
                continue
            keep = {os.path.basename(str(e)) for r in R.read_jsonl(os.path.join(d, "results.jsonl"))[0] if r.get("verdict") != "pass" for e in r.get("evidence") or []}
            n = size = 0
            for fn in sorted(os.listdir(d)):
                p = os.path.join(d, fn)
                if not R.IMG_RE.search(fn) or fn in keep or os.path.islink(p) or not os.path.isfile(p):
                    continue
                sz = os.path.getsize(p)
                if apply:
                    try:
                        os.remove(p)
                    except OSError:
                        out["failed"] += 1
                        continue
                n, size = n + 1, size + sz
            if n:
                out["sessions"].append({"session_id": meta["session_id"], "project": _project_of(d), "ended": end, "files": n, "bytes": size})
                out["files"] += n
                out["bytes"] += size
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="测试数据同步到 git 私有仓库")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("setup", help="接入数据仓库"); a.add_argument("url")
    a = sub.add_parser("sync", help="立即同步"); a.add_argument("--delay", type=float, default=0); a.add_argument("--quiet", action="store_true")
    sub.add_parser("status", help="同步状态")
    a = sub.add_parser("prune", help="清理本机旧截图（默认只列出）"); a.add_argument("--days", type=float, default=30); a.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd in ("setup", "sync"):
            if a.cmd == "sync" and a.delay:
                time.sleep(a.delay)
            r = setup(a.url) if a.cmd == "setup" else sync()
            if not getattr(a, "quiet", False):
                print(f"✓ 同步完成（{r['rev']}）：{r['sessions']} 个会话、{r['events']} 条问题变更、{r['jobs']} 个任务" + ("" if r["pushed"] else "，没有新数据要推送"))
                if r.get("warning"):
                    print("⚠ " + r["warning"])
        elif a.cmd == "status":
            print(json.dumps(status(), ensure_ascii=False, indent=1))
        else:
            r = prune(a.days, a.apply)
            for s in r["sessions"]:
                print(f"  {s['project']} {s['session_id']}  {s['files']} 张  {s['bytes'] / 1e6:.1f} MB")
            print(f"{'已删除' if a.apply else '可清理'} {r['files']} 张截图，{r['bytes'] / 1e6:.1f} MB" + ("" if a.apply else "（加 --apply 才会删）"))
    except (DataError, ValueError) as e:
        if not getattr(a, "quiet", False):
            print(f"✗ {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
