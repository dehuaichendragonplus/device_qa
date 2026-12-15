"""台账问题 ↔ Jira：一键提单（按岗位指派）、同步工单状态、回归结论自动评论 / 流转。

  1. 提单：台账里有问题的结论（fail / mismatch / blocked）→ 按问题归属岗位（AI 在 qa_record 时判的 owner_role，QA 可改）
     在项目设置里找 Jira 账户指派，带上复现步骤、期望 / 实际、设备与包版本、证据截图 → 问题状态「已提单」，记下来源测试任务。
  2. 同步：查已提单 / 已重开的工单，状态进了项目设置的 resolved 列表 → 问题「已解决待回归」，记修复版本。
  3. 回归：原测试任务里生成 kind=regress 的回归任务，AI 复测；结论记下后（apply_regressions）：
       通过 → Jira 评论「回归通过」+ 流转关闭 → 问题「回归通过已关闭」；
       失败 / 不一致 → Jira 评论现象与证据 + 流转重新打开 → 问题「回归未通过已重开」；
       受阻 / 观察 / 包版本低于修复版本 → 不动 Jira，只在问题上记一条回归记录。
Jira 只由这里（控制台进程 / qa_job finish）按固定规则操作，执行回归的 AI 不直接碰 Jira。
"""
import base64
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import record as R  # noqa: E402
import settings as SET  # noqa: E402

VERD = {"pass": "通过", "fail": "失败", "mismatch": "与需求 / 配置不一致", "observe": "观察", "blocked": "受阻", "skip": "跳过"}
DEFAULT_RESOLVED = ["已解决", "Resolved", "已修复", "Done"]
DEFAULT_CLOSED = ["已关闭", "关闭", "Closed"]   # Jira 上直接关闭（没经过我们回归）也算闭环


class JiraError(Exception):
    pass


# ---------------------------------------------------------------- 配置
def project_conf(project):
    conf = (SET.get("jira_projects") or {}).get(project) or {}
    return {"key": conf.get("key") or "", "issue_type": conf.get("issue_type") or "Bug", "roles": conf.get("roles") or {},
            "resolved": conf.get("resolved") or DEFAULT_RESOLVED, "closed": conf.get("closed") or DEFAULT_CLOSED, "close": conf.get("close") or "关闭",
            "reopen": conf.get("reopen") or "重新打开", "labels": conf.get("labels") or ["device-qa"]}


def configured(project=None):
    if not (SET.get("jira_url") and SET.get("jira_token")):
        return False
    return bool(project_conf(project)["key"]) if project else True


def _need(project=None):
    if not (SET.get("jira_url") and SET.get("jira_token")):
        raise JiraError("还没配置 Jira：到「设置 → Jira 对接」填 Jira 地址和 Token")
    if project and not project_conf(project)["key"]:
        raise JiraError(f"项目 {project} 还没配 Jira 项目键：到「设置 → Jira 对接」填写")


# ---------------------------------------------------------------- HTTP
def _req(method, path, body=None, raw=None, headers=None, timeout=30):
    _need()
    url = SET.get("jira_url").rstrip("/") + path
    h = {"Accept": "application/json"}
    user, tok = SET.get("jira_user"), SET.get("jira_token")
    h["Authorization"] = ("Basic " + base64.b64encode(f"{user}:{tok}".encode()).decode()) if user else f"Bearer {tok}"
    data = raw
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    rq = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            txt = r.read().decode("utf-8", "replace")
            return json.loads(txt) if txt.strip() else {}
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")[:500]
        try:
            j = json.loads(msg)
            msg = "；".join(j.get("errorMessages") or []) + " " + json.dumps(j.get("errors") or {}, ensure_ascii=False)
        except ValueError:
            pass
        raise JiraError(f"Jira 返回 {e.code}：{msg.strip()}")
    except (urllib.error.URLError, OSError) as e:
        raise JiraError(f"连不上 Jira：{e}")


def myself():
    return _req("GET", "/rest/api/2/myself")


def issue(key):
    return _req("GET", f"/rest/api/2/issue/{key}?fields=status,fixVersions,resolution,resolutiondate,assignee,summary")


DQA_MARK = "【device-qa"


def comments(key):
    """工单的全部评论（旧的在前）。"""
    res = _req("GET", f"/rest/api/2/issue/{key}/comment?maxResults=200")
    out = []
    for c in res.get("comments") or []:
        a = c.get("author") or {}
        out.append({"id": c.get("id"), "author": a.get("name") or a.get("key") or "", "author_name": a.get("displayName") or a.get("name") or "",
                    "created": c.get("created") or "", "body": c.get("body") or ""})
    return out


def fix_notes(key):
    """修复方（程序 / 策划 / 美术或他们的修复 AI）给回归的回复：device-qa 最近一次评论之后、非 device-qa 写的评论。
    第一次回归时 device-qa 还没评论过，取全部非 device-qa 评论；被重开后只取重开之后的新回复。"""
    cs = comments(key)
    last = max((i for i, c in enumerate(cs) if c["body"].lstrip().startswith(DQA_MARK)), default=-1)
    return [{**c, "body": c["body"][:4000]} for c in cs[last + 1:] if not c["body"].lstrip().startswith(DQA_MARK)]


def create_issue(fields):
    """建单，返回单号。"""
    res = _req("POST", "/rest/api/2/issue", {"fields": fields})
    if not res.get("key"):
        raise JiraError(f"Jira 没返回单号：{res}")
    return res["key"]


def link(key, other, kind="Relates"):
    """两张单建关联（失败不影响主流程，由调用方决定要不要吞掉）。"""
    return _req("POST", "/rest/api/2/issueLink", {"type": {"name": kind}, "inwardIssue": {"key": key}, "outwardIssue": {"key": other}})


def comment(key, text):
    return _req("POST", f"/rest/api/2/issue/{key}/comment", {"body": text})


def transition(key, name):
    """按流转名或目标状态名流转；name 可用「/」写多个备选。"""
    ts = _req("GET", f"/rest/api/2/issue/{key}/transitions").get("transitions") or []
    want = [x.strip() for x in str(name).split("/") if x.strip()]
    for w in want:
        for t in ts:
            if w in (t.get("name"), (t.get("to") or {}).get("name")):
                _req("POST", f"/rest/api/2/issue/{key}/transitions", {"transition": {"id": t["id"]}})
                return t.get("name")
    raise JiraError(f"{key} 当前没有「{name}」这个流转，可用的：{'、'.join(t.get('name', '') for t in ts) or '无'}")


def attach(key, paths):
    done = []
    for p in paths:
        try:
            with open(p, "rb") as f:
                content = f.read()
        except OSError:
            continue
        bnd = uuid.uuid4().hex
        ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
        body = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{os.path.basename(p)}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n").encode() + content + f"\r\n--{bnd}--\r\n".encode()
        _req("POST", f"/rest/api/2/issue/{key}/attachments", raw=body,
             headers={"Content-Type": f"multipart/form-data; boundary={bnd}", "X-Atlassian-Token": "no-check"})
        done.append(os.path.basename(p))
    return done


# ---------------------------------------------------------------- 提单
def _row(uid):
    for r in R.ledger():
        if r.get("uid") == uid:
            return r
    raise JiraError(f"台账里没有 {uid}")


def _refresh():
    """提单 / 同步前先拿同事最新的问题状态（配了测试数据仓库时）：减少两个人重复提同一个问题。失败只提示，不拦。"""
    import datasync
    return datasync.refresh()


def _shared_hint(rows):
    """同事机器上测的结论：操作流水没有同步，从本机提单的数据包里会缺。"""
    who = sorted({r.get("tester") or "同事" for r in rows if r.get("shared")})
    return [f"有结论是 {'、'.join(who)} 在别的机器上测的，本机没有操作流水，修复数据包里会缺会话时间线；要完整数据请让测试人在自己的控制台提单"] if who else []


def _images(row, n=5):
    out = []
    for e in row.get("evidence") or []:
        e = str(e)
        p = e if os.path.isabs(e) else os.path.join(row.get("dir") or "", e)
        if re.search(r"\.(png|jpe?g|webp)$", p, re.I) and os.path.isfile(p):
            out.append(p)
    return out[:n]


def _probe_readings(row, names, paths):
    """从会话桥命令流水里找这条用例读过的探针值（最后一次读数）。"""
    out = {}
    fp = os.path.join(row.get("dir") or "", "flow.jsonl")
    if not (names or paths) or not os.path.isfile(fp):
        return out
    recs, _ = R.read_jsonl(fp)
    for d in recs:
        if d.get("cmd") not in ("probe", "reflect") or not d.get("ok"):
            continue
        a, res = str(d.get("args") or ""), str(d.get("result") or "")
        hit = [n for n in names if f'"{n}"' in a] + [x for x in paths if x in a]
        if not hit:
            continue
        try:
            vals = json.loads(res).get("values")
        except (ValueError, AttributeError):
            vals = None
        if isinstance(vals, dict):
            for n in names:
                if n in vals:
                    out[n] = vals[n]
        elif d["cmd"] == "reflect":
            out[hit[0]] = res[:200]
    return out


def context(row):
    """一条结论在本版本情报里的上下文：用例定义（前置 / 步骤 / 期望 / 来源）、功能的实现线索、探针与实测读数。
    给提单和控制台展开详情用；情报读不到时返回空字段，不报错。"""
    out = {"tp": None, "feature_title": "", "impl_notes": [], "inconsistencies": [], "probes": {}, "readings": {}, "intel_path": ""}
    try:
        import profile as P
        f = P.load_feature(row.get("project"), row.get("feature"), version=row.get("test_version") or None)
    except Exception:  # noqa: BLE001  情报缺失不影响提单
        return out
    out["feature_title"] = f.get("title") or ""
    out["intel_path"] = f.get("path") or ""
    tp = next((t for t in f.get("test_points") or [] if isinstance(t, dict) and t.get("id") == row.get("id")), None)
    out["tp"] = tp
    names = list(((tp or {}).get("observe") or {}).get("probe") or [])
    # 只带和这条用例相关的实现线索：字段的需求出处是用例出处的前缀，或字段名就是用例读的探针 / 出现在用例 id 里
    tref, tid = str((tp or {}).get("ref") or ""), str(row.get("id") or "")
    notes, keys, incs = {}, set(), []
    for k, v in (f.get("fields") or {}).items():
        if not isinstance(v, dict):
            continue
        if k == "inconsistencies":   # 只带要人处理的：需策划定夺 / 配置冗余；说明书过期、备注不进提单
            incs = [x for x in P.inconsistency_list(f.get("fields")) if P.inconsistency_kind(x) in ("conflict", "config_unused")]
        elif v.get("impl_note"):
            notes[k] = v["impl_note"]
            fref = str(v.get("ref") or "")
            if (fref and tref.startswith(fref) and len(fref) < len(tref)) or k in names or k in tid:
                keys.add(k)
    pick = keys or (set(notes) if len(notes) <= 2 else set())
    out["impl_notes"] = [f"{k}：{notes[k]}" for k in notes if k in pick]
    toks = {k.replace("_", "").lower() for k in pick} | {n.replace("_", "").lower() for n in names}
    out["inconsistencies"] = [x for x in incs if x and toks and (any(t in _fmt(x).replace("_", "").replace(" ", "").lower() for t in toks))]
    out["inconsistencies"] = [_inc(x) for x in out["inconsistencies"]]
    allp = f.get("probes") or {}
    out["probes"] = {n: allp[n] for n in names if n in allp}
    paths = [x.get("reflect") for x in out["probes"].values() if isinstance(x, dict) and x.get("reflect")]
    out["readings"] = _probe_readings(row, names, paths)
    return out


def _inc(x):
    if not isinstance(x, dict):
        return _fmt(x)
    lab = {"requirement": "需求", "config": "配置", "code": "代码"}
    return (x.get("item") or "") + "——" + "；".join(f"{lab[k]}：{x[k]}" for k in lab if x.get(k) and x[k] != "—")


BUNDLE_CAP = 8 * 1024 * 1024   # 单个文件超过就只留尾部


def _scrub(v, row):
    """去掉 QA 本机路径（修复的人拿不到），会话目录里的文件换成数据包里的相对路径。"""
    d = row.get("dir") or ""
    if isinstance(v, str):
        if d and v.startswith(d):
            return "session/" + os.path.basename(v) if not re.search(r"\.(png|jpe?g|webp)$", v, re.I) else "evidence/" + os.path.basename(v)
        return re.sub(r"/Users/[^/\s\"]+/", "~/", v)
    if isinstance(v, dict):
        return {k: _scrub(x, row) for k, x in v.items() if k not in ("dir", "out_dir", "agent_dir", "host", "pid")}
    if isinstance(v, list):
        return [_scrub(x, row) for x in v]
    return v


def _tail(p):
    with open(p, "rb") as f:
        f.seek(0, 2)
        n = f.tell()
        f.seek(max(0, n - BUNDLE_CAP))
        data = f.read()
    if n > BUNDLE_CAP:
        data = data[data.find(b"\n") + 1:]
    return data, n > BUNDLE_CAP


def bundle(row, role=None, tag="report"):
    """修复数据包（zip）：修复的人 / 修复用的 AI 在自己电脑上只能从 Jira 拿到数据，所以把定位问题要用的全部打进去：
    结论与历次记录、本版本功能情报原文、用例定义、实现线索、探针与读数、会话元数据、整场操作时间线与桥命令流水、证据截图。
    返回 (zip 路径, 文件清单 [{name, size, note}])。"""
    cx = context(row)
    sid, d = row.get("session_id") or "s", row.get("dir") or ""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", f"dqa_{tag}_{row.get('feature')}_{row.get('id')}_{sid}.zip")
    out_dir = os.path.join(R.out_root(), "_jira")
    os.makedirs(out_dir, exist_ok=True)
    zp = os.path.join(out_dir, name)
    files = []

    def put(z, arc, data, note):
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False, indent=1)
        if isinstance(data, str):
            data = data.encode("utf-8")
        z.writestr(arc, data)
        files.append({"name": arc, "size": len(data), "note": note})

    hist = []
    rp = os.path.join(d, "results.jsonl")
    if os.path.isfile(rp):
        recs, _ = R.read_jsonl(rp)
        hist = [x for x in recs if x.get("id") == row.get("id") and x.get("feature") == row.get("feature")]
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        ctx = {"issue": {k: row.get(k) for k in ("project", "test_version", "feature", "id", "title", "verdict", "expected", "actual", "basis",
                                                    "steps", "note", "owner_role", "owner_reason", "uid", "session_id", "job_id", "t")},
               "owner_role": role or role_of(row),
               "device": {k: row.get(k) for k in ("platform", "model", "serial", "app_version", "app_code", "bridge", "agent", "test_account")},
               "test_point": cx["tp"], "feature_title": cx["feature_title"], "impl_notes": cx["impl_notes"],
               "inconsistencies": cx["inconsistencies"], "probes": cx["probes"], "probe_readings": cx["readings"],
               "record_history_in_session": hist, "evidence": row.get("evidence") or []}
        put(z, "context.json", _scrub(ctx, row), "这条问题的全部结构化信息：结论、期望 / 实际、用例定义、实现线索、探针与读数、设备与包版本")
        if cx["intel_path"] and os.path.isfile(cx["intel_path"]):
            with open(cx["intel_path"], encoding="utf-8") as f:
                put(z, f"intel/{os.path.basename(cx['intel_path'])}", f.read(), "本版本功能情报原文（规则、配置、入口、探针、全部用例、已知不一致）")
        sj = os.path.join(d, "session.json")
        if os.path.isfile(sj):
            with open(sj, encoding="utf-8") as f:
                put(z, "session/session.json", _scrub(json.load(f), row), "测试会话元数据：设备、分辨率、包名、桥能力")
        for fn, note in (("events.jsonl", "整场测试的操作时间线（AI 调用的每个工具、参数、结果）"),
                         ("flow.jsonl", "桥命令级流水（每条 probe / reflect / click / gm 的参数与返回）")):
            fp = os.path.join(d, fn)
            if os.path.isfile(fp):
                data, cut = _tail(fp)
                put(z, f"session/{fn}", re.sub(rb"/Users/[^/\s\"]+/", b"~/", data), note + ("（过大，只保留后 8MB）" if cut else ""))
        for p in _images(row, 20):
            with open(p, "rb") as f:
                put(z, f"evidence/{os.path.basename(p)}", f.read(), "证据截图")
        readme = [f"# device-qa 修复数据包：{row.get('title') or row.get('id')}", "",
                  f"- 项目 / 版本：{row.get('project')} {row.get('test_version') or ''}　功能 / 用例：{row.get('feature')} / {row.get('id')}",
                  f"- 结论：{VERD.get(row.get('verdict'), row.get('verdict'))}　台账编号：{row.get('uid')}　记录时间（unix）：{row.get('t')}",
                  "- 在 session/events.jsonl 和 session/flow.jsonl 里按时间 t 找这条记录前后的操作，即复现过程。", "", "## 文件"]
        readme += [f"- `{x['name']}`（{x['size']} 字节）：{x['note']}" for x in files]
        put(z, "README.md", "\n".join(readme) + "\n", "说明")
    return zp, files


def _fmt(v):
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def role_of(row):
    return ((row.get("issue") or {}).get("role") or row.get("owner_role") or "dev")


def draft(uid, role=None):
    """一键提单的预览：标题、描述、指派给谁、附哪些截图。"""
    row = _row(uid)
    conf = project_conf(row.get("project"))
    role = role or role_of(row)
    if role not in R.ROLES:
        raise JiraError(f"岗位只能是 {list(R.ROLES)}")
    who = (conf["roles"] or {}).get(role) or ""
    ver = " ".join(x for x in (row.get("app_version"), f"({row['app_code']})" if row.get("app_code") else "") if x)
    summary = f"[{row.get('feature') or row.get('project')}] {row.get('title') or row.get('id')}"
    if row.get("verdict") == "mismatch":
        summary += "（需求 / 配置 / 表现不一致）"
    cx = context(row)
    tp = cx["tp"] or {}
    expect = row.get("expected") or (tp.get("expect") or {}).get("relation") or _fmt(tp.get("expect") or "") or "—"
    steps = row.get("steps") or [*(_fmt(x) for x in tp.get("setup") or []), *(_fmt(x) for x in tp.get("steps") or [])]
    lines = [f"*测试结论*：{VERD.get(row.get('verdict'), row.get('verdict'))}",
             f"*问题归属*：{R.ROLES[role]}" + (f"（AI 判定依据：{row['owner_reason']}）" if row.get("owner_reason") else ""),
             f"*功能 / 用例*：{cx['feature_title'] or row.get('feature') or '—'}（{row.get('feature')}）/ {row.get('title') or ''}（{row.get('id')}）",
             f"*期望*：{expect}" + (f"（依据：{row['basis']}）" if row.get("basis") else ""),
             f"*实际*：{row.get('actual') or '—'}"]
    if tp.get("ref"):
        lines.append(f"*需求来源*：{tp['ref']}")
    if steps:
        lines.append("*复现步骤*：")
        lines += [f"# {s}" for s in steps]
    if cx["readings"] or cx["probes"]:
        lines.append("*相关探针*" + ("（实测读数取自桥命令流水）" if cx["readings"] else "") + "：")
        lines += [f"* {n}" + (f" = {_fmt(cx['readings'][n])}" if n in cx["readings"] else "") + (f"　_{_fmt(p.get('reflect') or p)}_" if isinstance(p, dict) else "")
                  for n, p in (cx["probes"] or {k: None for k in cx["readings"]}).items()]
    if row.get("note") or tp.get("note"):
        lines.append(f"*备注*：{row.get('note') or tp.get('note')}")
    lines += [f"*设备*：{row.get('model') or ''} {row.get('serial') or ''} {row.get('platform') or ''}".rstrip(),
              f"*包版本*：{ver or '—'}" + (f"　*测试版本*：{row['test_version']}" if row.get("test_version") else ""),
              f"*测试会话*：{row.get('session_id')}" + (f"　*测试任务*：{row['job_id']}" if row.get("job_id") else "") + f"　*台账编号*：{uid}"]
    if cx["impl_notes"] or cx["inconsistencies"]:
        lines.append("*实现线索（来自本版本功能情报，供定位）*：")
        lines += [f"* {x}" for x in cx["impl_notes"]] + [f"* 已知不一致：{x}" for x in cx["inconsistencies"] if x]
    other = [str(e) for e in row.get("evidence") or [] if not re.search(r"\.(png|jpe?g|webp)$", str(e), re.I)]
    if other:
        lines.append("*日志 / 证据*：")
        lines.append("{noformat}\n" + "\n".join(other)[:3000] + "\n{noformat}")
    zp, files = bundle(row, role)
    meta = {"project": row.get("project"), "version": row.get("test_version"), "feature": row.get("feature"), "test_point": row.get("id"),
            "uid": uid, "verdict": row.get("verdict"), "role": role, "app_version": row.get("app_version"), "app_code": row.get("app_code"),
            "platform": row.get("platform"), "model": row.get("model"), "recorded_at": row.get("t"),
            "bundle": os.path.basename(zp), "bundle_files": [x["name"] for x in files],
            "probes": cx["probes"] or None, "readings": cx["readings"] or None}
    lines.append(f"*修复数据包*：附件 {os.path.basename(zp)}（{sum(x['size'] for x in files) // 1024} KB 未压缩）——含结构化问题上下文、本版本功能情报原文、"
                 "会话操作时间线与桥命令流水、证据截图；修复时下载这个附件即可拿到全部测试数据，见包内 README.md")
    lines.append("*机读元数据（给修复用的 AI）*：")
    lines.append("{code:json}\n" + json.dumps({k: v for k, v in meta.items() if v not in (None, "")}, ensure_ascii=False, indent=1) + "\n{code}")
    lines.append("_由 device-qa AI 真机测试提单_")
    return {"uid": uid, "project": row.get("project"), "jira_project": conf["key"], "issue_type": conf["issue_type"], "role": role,
            "assignee": who, "summary": summary[:250], "description": "\n".join(lines), "attachments": [os.path.basename(p) for p in _images(row)], "attachment_paths": _images(row), "bundle": {"name": os.path.basename(zp), "path": zp, "size": os.path.getsize(zp), "files": files},
            "configured": configured(row.get("project")), "warnings": _shared_hint([row]),
            "missing": [] if who else [f"项目 {row.get('project')} 的「{R.ROLES[role]}」还没配 Jira 账户（设置 → Jira 对接），会不指派"]}


def file_issue(uid, role=None, summary=None, description=None, by="控制台"):
    warn = _refresh()
    row = _row(uid)
    if (row.get("issue") or {}).get("jira"):
        raise JiraError(f"这个问题已经提过单：{row['issue']['jira']}")
    _need(row.get("project"))
    d = draft(uid, role)
    conf = project_conf(row.get("project"))
    fields = {"project": {"key": conf["key"]}, "issuetype": {"name": conf["issue_type"]}, "summary": summary or d["summary"],
              "description": description or d["description"], "labels": conf["labels"]}
    if d["assignee"]:
        fields["assignee"] = {"name": d["assignee"]}
    res = _req("POST", "/rest/api/2/issue", {"fields": fields})
    key = res.get("key")
    if not key:
        raise JiraError(f"Jira 没返回单号：{res}")
    att, att_err = [], None
    try:
        att = attach(key, _images(row) + [d["bundle"]["path"]])
    except JiraError as e:
        att_err = f"工单已建，但附件上传失败：{e}"
    it = R.issue_set(uid, status="filed", jira=key, owner=d["assignee"] or None, by=by, role=d["role"], job_id=row.get("job_id"),
                     assignee=d["assignee"] or None, jira_status="")
    return {"key": key, "url": SET.get("jira_url").rstrip("/") + "/browse/" + key, "attachments": att, "attach_error": att_err, "issue": it, "sync_warning": warn}


# ---------------------------------------------------------------- 多个问题合并提一张单
MERGE_MAX = 20


def _merge_rows(uids):
    """合并提单的校验：至少 2 条、同一项目、都没提过单、问题归属（岗位）相同。返回 (台账行列表, 岗位)。"""
    uids = list(dict.fromkeys(u for u in uids or [] if u))
    if len(uids) < 2:
        raise JiraError("合并提单至少选 2 个问题")
    if len(uids) > MERGE_MAX:
        raise JiraError(f"一次最多合并 {MERGE_MAX} 个问题")
    rows = [_row(u) for u in uids]
    projects = {r.get("project") for r in rows}
    if len(projects) > 1:
        raise JiraError(f"只能合并同一个项目的问题：选中的来自 {sorted(projects)}")
    filed = [f"{r.get('title') or r.get('id')}（{r['issue']['jira']}）" for r in rows if (r.get("issue") or {}).get("jira")]
    if filed:
        raise JiraError("这些问题已经提过单，不能再合并提：" + "、".join(filed))
    roles = {}
    for r in rows:
        roles.setdefault(role_of(r), []).append(r.get("title") or r.get("id"))
    if len(roles) > 1:
        raise JiraError("只有问题归属相同的才能合并提一张单，选中的归属不同：" + "；".join(f"{R.ROLES.get(k, k)} {len(v)} 条" for k, v in roles.items())
                        + "。先按归属分开选，或在问题详情里改归属")
    return rows, next(iter(roles))


def draft_merged(uids):
    """合并提单预览：一张单写多个问题，每个问题一节（复用单条提单的描述），附件是各问题的截图与修复数据包。"""
    rows, role = _merge_rows(uids)
    conf = project_conf(rows[0].get("project"))
    who = (conf["roles"] or {}).get(role) or ""
    ds = [draft(r["uid"], role) for r in rows]
    feats = list(dict.fromkeys(r.get("feature") or "" for r in rows if r.get("feature")))
    titles = [r.get("title") or r.get("id") for r in rows]
    summary = f"[{' / '.join(feats) or rows[0].get('project')}] {len(rows)} 个问题：" + "；".join(titles)
    if len(summary) > 250:
        summary = summary[:247] + "…"
    lines = [f"*合并提单*：本单包含 {len(rows)} 个问题，问题归属均为「{R.ROLES[role]}」。每个问题一节，修复后请在评论里逐条说明；回归时逐条验证。", ""]
    lines += [f"# {t}（{r.get('feature')} / {r.get('id')}，{VERD.get(r.get('verdict'), r.get('verdict'))}）" for t, r in zip(titles, rows)]
    for i, (r, d) in enumerate(zip(rows, ds), 1):
        body = d["description"].rsplit("\n_由 device-qa", 1)[0]
        lines += ["", "----", f"h3. 问题 {i}：{titles[i - 1]}", body]
    lines += ["", "_由 device-qa AI 真机测试合并提单_"]
    desc = "\n".join(lines)
    if len(desc) > 30000:   # Jira 描述上限 32767 字符：超了截断，完整内容在各问题的修复数据包里
        desc = desc[:29800] + "\n\n……（描述过长已截断，完整内容见各问题的修复数据包附件）\n_由 device-qa AI 真机测试合并提单_"
    imgs = [p for d in ds for p in d["attachment_paths"]][:20]
    bundles = [d["bundle"] for d in ds]
    return {"uids": [r["uid"] for r in rows], "project": rows[0].get("project"), "jira_project": conf["key"], "issue_type": conf["issue_type"],
            "role": role, "assignee": who, "summary": summary, "description": desc,
            "attachments": [os.path.basename(p) for p in imgs] + [b["name"] for b in bundles], "attachment_paths": imgs,
            "bundles": bundles, "items": [{"uid": r["uid"], "title": t, "feature": r.get("feature"), "id": r.get("id"), "verdict": r.get("verdict")}
                                          for r, t in zip(rows, titles)],
            "configured": configured(rows[0].get("project")), "warnings": _shared_hint(rows),
            "missing": [] if who else [f"项目 {rows[0].get('project')} 的「{R.ROLES[role]}」还没配 Jira 账户（设置 → Jira 对接），会不指派"]}


def file_merged(uids, summary=None, description=None, by="控制台"):
    """多个问题合并提一张单：建单后每个问题都登记成「已提单」并指向同一个单号（同步、回归照常按单号走）。"""
    warn = _refresh()
    rows, _ = _merge_rows(uids)
    _need(rows[0].get("project"))
    d = draft_merged(uids)
    conf = project_conf(d["project"])
    fields = {"project": {"key": conf["key"]}, "issuetype": {"name": conf["issue_type"]}, "summary": summary or d["summary"],
              "description": description or d["description"], "labels": conf["labels"]}
    if d["assignee"]:
        fields["assignee"] = {"name": d["assignee"]}
    res = _req("POST", "/rest/api/2/issue", {"fields": fields})
    key = res.get("key")
    if not key:
        raise JiraError(f"Jira 没返回单号：{res}")
    att, att_err = [], None
    try:
        att = attach(key, d["attachment_paths"] + [b["path"] for b in d["bundles"]])
    except JiraError as e:
        att_err = f"工单已建，但附件上传失败：{e}"
    issues = [R.issue_set(r["uid"], status="filed", jira=key, owner=d["assignee"] or None, by=by, role=d["role"], job_id=r.get("job_id"),
                          assignee=d["assignee"] or None, jira_status="", merged=len(rows)) for r in rows]
    return {"key": key, "url": SET.get("jira_url").rstrip("/") + "/browse/" + key, "attachments": att, "attach_error": att_err,
            "count": len(rows), "issues": issues, "sync_warning": warn}


def siblings(key, issues=None):
    """同一张 Jira 单下的全部问题 uid（合并提单时一张单对应多个问题；不是问题 / 重复的不算）。"""
    issues = R.issues() if issues is None else issues
    return [u for u, it in issues.items() if it.get("jira") == key and it.get("status") not in ("invalid", "dup")]


# ---------------------------------------------------------------- 同步状态
def sync(project=None):
    """查已提单 / 已重开 / 待回归的问题对应的工单：进了「已解决」的改成「已解决待回归」；
    在 Jira 上直接关闭了（没经过我们回归）的改成「Jira 已关闭」，算闭环。"""
    out = {"checked": 0, "resolved": [], "errors": []}
    if not configured():
        return {**out, "skipped": "还没配置 Jira"}
    warn = _refresh()   # 别拿旧状态去推进同事已经处理过的问题
    if warn:
        out["errors"].append(warn)
    rows = {r["uid"]: r for r in R.ledger()}
    got, notes_cache, seen = {}, {}, set()   # 合并单：一张单只查一次，单下每个问题各自更新状态

    def notes_of(key):
        if key not in notes_cache:
            notes_cache[key] = fix_notes(key)
        return notes_cache[key]

    for uid, it in R.issues().items():
        if not it.get("jira") or it.get("status") not in ("filed", "reopened", "fixed"):
            continue
        row = rows.get(uid) or {}
        if project and row.get("project") != project:
            continue
        try:
            if it["jira"] not in got:
                got[it["jira"]] = issue(it["jira"]).get("fields") or {}
            f = got[it["jira"]]
        except JiraError as e:
            if it["jira"] not in seen:
                out["errors"].append(f"{it['jira']}：{e}")
            seen.add(it["jira"])
            continue
        if it["jira"] not in seen:
            out["checked"] += 1
        seen.add(it["jira"])
        st = (f.get("status") or {}).get("name") or ""
        fv = [v.get("name") for v in f.get("fixVersions") or [] if v.get("name")]
        extra = {"jira_status": st, "fix_versions": fv, "resolved_at": f.get("resolutiondate") or ""}
        conf = project_conf(row.get("project"))
        if st in conf["closed"]:   # Jira 上直接关闭：算闭环，不再回归
            R.issue_set(uid, status="closed", by="Jira 同步", **extra)
            if it["jira"] not in out.setdefault("closed", []):
                out["closed"].append(it["jira"])
            continue
        if it.get("status") == "fixed":   # 已解决待回归：只刷新修复方的回复，回归前可能又补了说明
            try:
                ns = notes_of(it["jira"])
                if ns != (it.get("fix_notes") or []):
                    R.issue_set(uid, by="Jira 同步", fix_notes=ns)
            except JiraError as e:
                out["errors"].append(f"{it['jira']} 取评论失败：{e}")
            if st != it.get("jira_status"):
                R.issue_set(uid, by="Jira 同步", jira_status=st)
            continue
        if st in conf["resolved"]:
            try:   # 修复方的回复（修复说明、怎么验证、影响范围）给回归测试用
                extra["fix_notes"] = notes_of(it["jira"])
            except JiraError as e:
                out["errors"].append(f"{it['jira']} 取评论失败：{e}")
            R.issue_set(uid, status="fixed", by="Jira 同步", **extra)
            if it["jira"] not in out["resolved"]:
                out["resolved"].append(it["jira"])
        elif st != it.get("jira_status"):
            R.issue_set(uid, by="Jira 同步", **extra)
    return out


# ---------------------------------------------------------------- 回归
def _vkey(s):
    m = re.search(r"\d+(?:\.\d+)+", str(s or ""))
    return [int(x) for x in m.group(0).split(".")] if m else None


def version_ok(app_version, fix_versions):
    """包版本 ≥ 修复版本中最小的那个；任一边解析不出版本号时不拦。"""
    a = _vkey(app_version)
    fs = [k for k in (_vkey(v) for v in fix_versions or []) if k]
    return True if not a or not fs else a >= min(fs)


def regress_items(project, job_id=None, uids=None):
    """要回归的问题：已解决待回归（给了 uids 时只取这些），给了 job_id 时只取来自这个任务的。"""
    out, ledger, issues, notes_cache = [], R.ledger(), R.issues(), {}
    by_uid = {x["uid"]: x for x in ledger}
    for r in ledger:
        it = r.get("issue") or {}
        if r.get("project") != project or not it.get("jira"):
            continue
        if uids:
            if r["uid"] not in uids:
                continue
        elif it.get("status") != "fixed":
            continue
        if job_id and (it.get("job_id") or r.get("job_id")) != job_id:
            continue
        notes = it.get("fix_notes") or []
        if configured(project):
            try:   # 建回归任务时再取一次，拿到最新的回复（合并单只取一次）
                if it["jira"] not in notes_cache:
                    notes_cache[it["jira"]] = fix_notes(it["jira"])
                notes = notes_cache[it["jira"]]
                if notes != (it.get("fix_notes") or []):
                    R.issue_set(r["uid"], by="Jira 同步", fix_notes=notes)
            except JiraError:
                pass
        sib = [u for u in siblings(it["jira"], issues) if u != r["uid"]]
        merged = [{"uid": u, "title": (by_uid.get(u) or {}).get("title"), "feature": (by_uid.get(u) or {}).get("feature"), "id": (by_uid.get(u) or {}).get("id"),
                   "status": (issues.get(u) or {}).get("status")} for u in sib]
        out.append({"feature": r.get("feature") or "", "id": r.get("id"), "title": r.get("title"), "uid": r["uid"], "jira": it["jira"], "merged": merged or None,
                    "fix_versions": it.get("fix_versions") or [], "resolved_at": it.get("resolved_at") or "",
                    "fix_notes": [{k: c.get(k) for k in ("author", "author_name", "created", "body")} for c in notes],
                    "original": {k: r.get(k) for k in ("verdict", "expected", "actual", "steps", "evidence", "app_version", "basis")}})
    return out


def apply_regressions(jobs_mod=None):
    """把回归任务里记下的结论回写 Jira（幂等：每条结论只处理一次）。"""
    import jobs as J
    jobs_mod = jobs_mod or J
    out = {"closed": [], "reopened": [], "noted": [], "errors": []}
    regress_jobs = [j for j in jobs_mod.list_jobs(limit=1000) if j.get("kind") == "regress"]
    if not regress_jobs:
        return out
    rows = R.ledger()
    for j in regress_jobs:
        by_item = {(it.get("feature") or "", it.get("id")): it for it in j.get("items") or []}
        for r in rows:
            if r.get("job_id") != j["id"]:
                continue
            item = by_item.get((r.get("feature") or "", r.get("id")))
            if not item:
                continue
            uid = item["uid"]
            done = {x.get("result_uid") + "@" + str(x.get("t")) for x in (R.issues().get(uid) or {}).get("regress") or []}
            if f"{r['uid']}@{r.get('t')}" in done:
                continue
            v = r.get("verdict")
            conf = project_conf(j["project"])
            rec = {"job_id": j["id"], "result_uid": r["uid"], "t": r.get("t"), "verdict": v, "app_version": r.get("app_version"),
                   "session_id": r.get("session_id")}
            ver = " ".join(x for x in (r.get("app_version"), f"({r['app_code']})" if r.get("app_code") else "") if x) or "—"
            where = f"设备 {r.get('model') or ''} {r.get('serial') or ''}，包版本 {ver}，测试会话 {r.get('session_id')}，回归任务 {j['id']}"
            # 合并单：一张单下有多个问题，逐个回归。全部回归通过才关闭；任一未通过就重开（已因别的问题重开过就不再流转）
            sib = siblings(item["jira"])
            others = [u for u in sib if u != uid]
            tag = f"（合并单，共 {len(sib)} 个问题）" if others else ""
            # 回复修复方：@ 写修复说明的人，带上回归 AI 按修复说明逐条验证的结果（qa_record 的 note）
            notes = (R.issues().get(uid) or {}).get("fix_notes") or item.get("fix_notes") or []
            authors = list(dict.fromkeys(c.get("author") for c in notes if c.get("author")))
            at = (" ".join(f"[~{a}]" for a in authors) + " ") if authors else ""
            reply = f"\n对修复说明的回复：\n{r['note']}" if notes and r.get("note") else ""
            try:
                if v in ("pass", "fail", "mismatch") and not version_ok(r.get("app_version"), item.get("fix_versions")):
                    rec["action"] = f"包版本 {r.get('app_version')} 低于修复版本 {'、'.join(item.get('fix_versions'))}，未动 Jira"
                    R.issue_set(uid, by="回归", regress=rec)
                    out["noted"].append(item["jira"])
                elif v == "pass":
                    iss = R.issues()
                    pending = [u for u in others if (iss.get(u) or {}).get("status") != "verified"]
                    left = f"\n本单还有 {len(pending)} 个问题没回归通过，暂不关闭" if pending else (f"\n本单 {len(sib)} 个问题已全部回归通过" if others else "")
                    comment(item["jira"], f"【device-qa 回归通过】{tag}{at}{r.get('title') or r.get('id')}\n实际：{r.get('actual') or '与期望一致'}{reply}{left}\n{where}")
                    if pending:
                        rec["action"] = f"评论（合并单还有 {len(pending)} 个问题没回归通过，暂不关闭）"
                        R.issue_set(uid, status="verified", by="回归", regress=rec)
                        out["noted"].append(item["jira"])
                    else:
                        tn = transition(item["jira"], conf["close"])
                        rec["action"] = f"评论 + 流转「{tn}」" + ("（合并单全部回归通过）" if others else "")
                        R.issue_set(uid, status="verified", by="回归", regress=rec)
                        out["closed"].append(item["jira"])
                elif v in ("fail", "mismatch"):
                    steps = "\n".join(f"# {s}" for s in r.get("steps") or [])
                    comment(item["jira"], f"【device-qa 回归未通过】{tag}{at}{r.get('title') or r.get('id')}\n期望：{r.get('expected') or '—'}\n"
                                          f"实际：{r.get('actual') or '—'}{reply}\n{('复现步骤：' + chr(10) + steps + chr(10)) if steps else ''}{where}\n本次回归的完整测试数据见附件 dqa_regress_*.zip")
                    att = attach(item["jira"], _images(r) + [bundle(r, tag="regress")[0]])
                    iss = R.issues()
                    if any((iss.get(u) or {}).get("status") == "reopened" for u in others):   # 合并单已因别的问题重开：不再重复流转
                        flow = "（合并单已因其他问题重开，不再流转）"
                    else:
                        flow = f" + 流转「{transition(item['jira'], conf['reopen'])}」"
                    rec["action"] = f"评论{'（附 ' + str(len(att)) + ' 个附件，含回归数据包）' if att else ''}{flow}"
                    R.issue_set(uid, status="reopened", by="回归", regress=rec)
                    out["reopened"].append(item["jira"])
                else:
                    rec["action"] = f"结论为「{VERD.get(v, v)}」，未动 Jira"
                    R.issue_set(uid, by="回归", regress=rec)
                    out["noted"].append(item["jira"])
            except JiraError as e:
                out["errors"].append(f"{item['jira']}：{e}")
    return out
