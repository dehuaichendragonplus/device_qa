"""测试任务：QA 在控制台选好「某项目某版本」的需求 / 测试用例 → 生成一个任务 → AI 领取并逐条执行。

任务是磁盘上的一个 JSON（$DEVICE_QA_OUT/_jobs/<id>.json），和 Agent 解耦：
  - 任何接了 device-qa MCP 的 Agent 都能用 qa_job(op="next") 领取、执行、qa_record 记结论（自动带上 job_id）、qa_job(op="finish") 收尾；
  - 设置里配了「AI 启动命令」（agent_command）时，控制台点「开始测试」会直接拉起这个 Agent 进程去领这个任务；
  - 进度 = 台账里带这个 job_id 的结论，控制台实时显示。

三类任务：kind="test"（执行测试用例）、kind="brief"（让 AI 按需求文档生成这个版本的需求情报，写到 versions/<版本>/<需求>.json）、
kind="regress"（Jira 已解决的问题回归复测，挂在原测试任务下，结论由 jiraflow 回写 Jira）、
kind="refresh"（本版本没改动、沿用老情报的需求：按最新代码刷新入口 / UI 路径 / GM 造数 / 探针这些「怎么操作」的信息，期望和确认不动，
写成本版本的情报，带 carried_from）。
kind="custom"（自定义测试：不依赖需求情报，QA 直接写测试目标与要求，比如性能分析、长时间稳定性、自由探索；
AI 自己拆出检查项逐条 qa_record，结论照样进台账 / 报告 / 提单 / 回归闭环，但不会更新基础说明书）。
kind="confirm"（回写策划答复：策划在 Jira 或飞书 / 微信里对「待策划确认」单的答复，格式不限，AI 读懂后用 qa_job(op=confirm_apply) 回写情报；
不需要设备，note 里放 QA 粘贴的答复原文）。
kind="finalize"（定稿：需求情报的待确认项全部解决后，按确认 / 原作核实 / 定夺结果把期望和测试用例写成最终版，stage 改 final）。
  定稿不用人点：待确认清零（回写答复、以实现为准、情报任务收尾、控制台打开版本页）时 auto_finalize 处理——
  没有要改写的（finalize_needs 为空：没改过值、没有「以需求为准」的定夺、「其他」定夺没有用例引用）直接标 final，不建任务；
  有要改写的：回写答复任务（kind=confirm）里由同一个 AI 接着改用例并定稿（confirm_apply 返回 finalize_todo），不另建任务；
  人在控制台确认清零、或回写任务没改完的，才建定稿任务，配了 AI 启动命令就直接拉起。
生成情报分两段：kind=brief 先写草稿（stage=draft）并汇报待确认项（移植功能先回原作核实）；待确认清零后 kind=finalize 出最终版。
草稿阶段也能建执行测试任务：有依据（配置表 / 原作 / 实现基线 / 已确认）的用例照常判结论，只有期望挂在待确认项上的用例标 pending_on、先记观察，
待确认项解决后判据自动升级，不用等定稿。
kind="dryrun"（干跑校准：上真机把每条用例的入口、造数、探针、观察点走一遍，只验证「这条用例测得出来」，不判对错、不进台账；
走不通的就地修情报的操作信息，修不了的写明原因 / 补上 needs，结果用 qa_job(op=dryrun_apply) 写回用例的 dryrun 标记）。
用例的 needs（需要的测试能力，见 caps.py）在建任务和领任务时与设备能力比对：缺能力的用例进人工清单（items[].manual），AI 不执行、直接记 skip。
测试 / 回归任务里 AI 记某个用例通过时，这个用例随即更新进基础说明书（basemerge.merge_point），不另建任务。
"""
import contextlib
import json
import os
import shlex
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compat as C  # noqa: E402
import profile as P  # noqa: E402
import record as R  # noqa: E402
import caps as CAP  # noqa: E402
import settings as SET  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS = {"queued": "等待 AI 领取", "running": "AI 执行中", "waiting": "待闭环", "done": "已完成", "cancelled": "已取消", "failed": "失败"}
CLOSED_ISSUE = ("verified", "closed", "invalid", "dup")   # 问题闭环：回归通过已关闭 / Jira 上直接关闭 / 不是问题 / 重复
KINDS = {"test": "执行测试", "custom": "自定义测试", "brief": "生成需求情报", "refresh": "按最新代码刷新情报", "regress": "回归测试",
         "confirm": "回写策划答复", "finalize": "定稿情报与用例", "dryrun": "干跑校准"}
TESTLIKE = ("test", "custom")   # 测出问题要回归闭环的任务
DEVICE_KINDS = ("test", "custom", "regress", "dryrun")   # 要上真机的任务
VERSION_LOCKED = ("test", "custom", "dryrun")   # 带版本时，手机上装的包版本必须就是这个版本（回归可能在更新的包上验）
PLATFORMS = {"android": "Android", "ios": "iOS"}
ACTIVE = ("queued", "running")


class JobError(Exception):
    pass


class DuplicateJob(JobError):
    """同样的活已经有一个排队 / 执行中的任务了：不再新建，带上已有的那个。"""
    def __init__(self, job):
        self.job = job
        super().__init__(f"已有进行中的同类任务：{job.get('title')}（{job['id']}）")


def _dup_key(kind, it):
    """生成 / 刷新情报按需求去重；回归按问题去重。执行测试、自定义测试可以有意重复跑，不去重。"""
    if kind in ("brief", "refresh", "finalize"):
        return it.get("feature")
    if kind == "regress":
        return it.get("uid")
    return None


def active_dups(project, version, kind, items):
    """items 里已被同类进行中任务覆盖的项 → (剩下的 items, 覆盖它们的任务列表)。"""
    keys = {_dup_key(kind, it) for it in items or []} - {None}
    if not keys:
        return list(items or []), []
    taken, by = set(), []
    for x in list_jobs(project, None, 1000):
        if x.get("kind") == kind and x.get("status") in ACTIVE and (x.get("version") or None) == (version or None):
            hit = keys & {_dup_key(kind, it) for it in x.get("items") or []}
            if hit:
                taken |= hit
                by.append(x)
    return [it for it in items if _dup_key(kind, it) not in taken], by


def jobs_dir():
    d = os.path.join(R.out_root(), "_jobs")
    os.makedirs(d, exist_ok=True)
    return d


@contextlib.contextmanager
def _lock():
    with open(os.path.join(jobs_dir(), ".lock"), "a+") as f:
        C.lock_file(f)
        try:
            yield
        finally:
            C.unlock_file(f)


def _path(job_id):
    if not job_id or not all(c.isalnum() or c in "-_" for c in job_id):
        raise JobError(f"任务 id 不对：{job_id!r}")
    return os.path.join(jobs_dir(), job_id + ".json")


def _save(job):
    job["updated"] = round(time.time(), 3)
    R.write_json(_path(job["id"]), job)
    if job.get("status") not in ACTIVE:
        R._changed()   # 任务收尾 / 状态变了：同步到测试数据仓库（没配就什么都不做）
    return job


def get(job_id):
    j = R.read_json(_path(job_id))
    if not j:
        raise JobError(f"没有任务 {job_id}")
    return j


def shared_jobs(project=None, version=None):
    """测试数据仓库里别的机器跑完的任务（只读快照，带 shared / tester）。不进 list_jobs：AI 领任务、闭环流转只管本机的。"""
    root, out = R.shared_root(), []
    if not root:
        return out
    for p in [project] if project else R._subdirs(root):
        d = os.path.join(root, p, "jobs")
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if not n.endswith(".json") or os.path.isfile(os.path.join(jobs_dir(), n)):
                continue
            j = R.read_json(os.path.join(d, n))
            if j and j.get("id") and (not version or j.get("version") == version):
                out.append({**j, "items": j.get("items") or [], "events": j.get("events") or [], "shared": True})
    return out


def find(job_id):
    """只看不改时用：本机没有就找数据仓库里的快照。"""
    try:
        return get(job_id)
    except JobError:
        j = next((x for x in shared_jobs() if x["id"] == job_id), None)
        if not j:
            raise
        return j


def list_jobs(project=None, version=None, limit=200):
    out = []
    try:
        names = [n for n in os.listdir(jobs_dir()) if n.endswith(".json")]
    except OSError:
        return []
    for n in names:
        j = R.read_json(os.path.join(jobs_dir(), n))
        if not j or (project and j.get("project") != project) or (version and j.get("version") != version):
            continue
        out.append(j)
    out.sort(key=lambda j: j.get("created") or 0, reverse=True)
    return out[:limit]


# ---------------------------------------------------------------- 创建
def _resolve_items(project, version, items, kind):
    """items：[{feature, id?}]；不带 id = 这个需求的全部测试用例。展开成具体测试点并附标题，校验需求 / 测试点存在。"""
    if kind in ("custom", "confirm"):   # 自定义测试：items 只是关联的需求；回写策划答复：整个版本，没有用例
        return []
    if not items:
        raise JobError("没有选测试内容")
    out = []
    if kind == "regress":   # 回归：items 来自 jiraflow.regress_items，原样带上 Jira 单号、原问题、修复版本
        for it in items:
            if not it.get("uid") or not it.get("jira") or not it.get("id"):
                raise JobError("回归项要有台账编号 uid、Jira 单号和用例 id")
            out.append({k: it.get(k) for k in ("feature", "id", "title", "uid", "jira", "fix_versions", "resolved_at", "fix_notes", "original", "merged")})
        return out
    for it in items:
        feat = P.check_name("需求名", (it or {}).get("feature") or "")
        if kind in ("brief", "refresh"):
            out.append({"feature": feat, "title": it.get("title") or feat})
            continue
        if kind == "finalize":
            try:
                b = P.load_feature(project, feat, version)
            except FileNotFoundError:
                raise JobError(f"需求 {feat} 还没有需求情报，先生成")
            if (b.get("source") or {}).get("kind") != "version":
                raise JobError(f"需求 {feat} 没有本版本的需求情报（沿用的老情报不用定稿）")
            if b.get("stage") != "draft":
                raise JobError(f"需求 {feat} 的情报已经定稿")
            n = P.open_items(b)
            if n:
                raise JobError(f"需求 {feat} 还有 {n} 项待确认（期望字段 {len(b.get('unconfirmed') or [])}、不一致 "
                               f"{b['inconsistency_counts']['blocking']}），先在「待确认」清零（逐条确认或「以实现为准」）再定稿")
            out.append({"feature": feat, "title": it.get("title") or b.get("title") or feat, "rewrite": finalize_needs(b)})
            continue
        try:
            b = P.load_feature(project, feat, version)
        except FileNotFoundError:
            raise JobError(f"需求 {feat} 还没有需求情报（说明书），先生成需求情报再测")
        tps = {tp.get("id"): tp for tp in b.get("test_points") or [] if tp.get("id")}
        ids = it.get("ids") or ([it["id"]] if it.get("id") else list(tps))
        if not ids:
            raise JobError(f"需求 {feat} 的需求情报里没有测试用例（test_points）")
        for i in ids:
            if i not in tps:
                raise JobError(f"需求 {feat} 没有测试用例 {i}")
            out.append({"feature": feat, "id": i, "title": tps[i].get("title") or i, "basis": tps[i].get("basis"),
                        "brief": (b.get("source") or {}).get("kind") or "base",
                        **({"needs": [str(n) for n in tps[i]["needs"]]} if isinstance(tps[i].get("needs"), list) and tps[i]["needs"] else {})})
    seen, uniq = set(), []
    for x in out:
        k = (x["feature"], x.get("id"))
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return uniq


def drafts(project, version, items):
    """items 里情报还在草稿阶段（stage=draft）的需求 → [(需求, 待确认数)]。"""
    out = []
    for f in dict.fromkeys(x["feature"] for x in items if x.get("feature")):
        try:
            b = P.load_feature(project, f, version)
        except (FileNotFoundError, ValueError):
            continue
        if b.get("stage") == "draft":
            out.append((f, P.open_items(b)))
    return out


def create(project, version=None, items=None, kind="test", title=None, serial=None, test_account=False, note="", by="控制台", parent_job=None,
           allow_draft=False, platform=None):
    if kind not in KINDS:
        raise JobError(f"任务类型只能是 {list(KINDS)}")
    platform = (platform or "").strip().lower() or None
    if platform and platform not in PLATFORMS:
        raise JobError(f"平台只能是 {list(PLATFORMS)}")
    P.load(project)   # 项目要存在
    if version:
        P.load_version(project, version)
    if kind == "custom" and not (note or "").strip():
        raise JobError("自定义测试要写测试目标与要求")
    if kind == "confirm":
        if not version:
            raise JobError("回写策划答复要指定版本")
        same = [x for x in list_jobs(project, version, 50) if x.get("kind") == "confirm" and x.get("status") in ACTIVE]
        if same:
            raise DuplicateJob(same[0])
    its = _resolve_items(project, version, items, kind)
    # 草稿不挡开测（allow_draft 只为兼容老调用，不再起作用）：有依据的用例照常判，期望挂在待确认项上的用例由 detail 标 pending_on、先记观察
    if kind in ("test", "dryrun"):   # 缺测试能力的用例直接标进人工清单（设备还没定时按 adb 算，领任务拿到会话后再比一次）
        mark_manual(its, P.load(project), CAP.conn_of(serial))
    cfg_basis = None
    if kind in ("test", "dryrun") and version:   # 情报 / 用例按哪版配置表写的，必须和测试会读到的配置表一致，否则测出来的「不一致」站不住
        cfg_basis = config_gate(project, version, [x["feature"] for x in its if x.get("feature")])
    its, dups = active_dups(project, version, kind, its)   # 已有进行中任务在做的项不重复建
    if dups and not its:
        raise DuplicateJob(dups[0])
    feats = list(dict.fromkeys(x["feature"] or "（无功能）" for x in its))
    if kind == "regress":
        feats = [x["jira"] for x in its]
    jid = time.strftime("j%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    auto = (f"{version} " if version else "") + ("、".join(feats[:3]) + (f" 等 {len(feats)} 个需求" if len(feats) > 3 else ""))
    if kind == "confirm":
        auto = f"{version}" + ("（含粘贴的答复）" if (note or "").strip() else "（Jira 上的答复）")
    if kind == "custom":
        g = " ".join((note or "").split())
        auto = (f"{version} " if version else "") + (g[:24] + ("…" if len(g) > 24 else ""))
    if platform and kind in DEVICE_KINDS:
        auto += f"（{PLATFORMS[platform]}）"
    job = {"id": jid, "kind": kind, "project": project, "version": version, "title": title or f"{KINDS[kind]}：{auto}",
           "items": its, "serial": serial or None, "test_account": bool(test_account), "note": note or "",
           "status": "queued", "created": round(time.time(), 3), "created_by": by, "events": [{"t": time.time(), "what": "创建", "by": by}]}
    if parent_job:
        job["parent_job"] = parent_job
    if cfg_basis:
        job["config_basis"] = cfg_basis
    if platform and kind in DEVICE_KINDS:
        job["platform"] = platform
    if dups:
        job["skipped_dups"] = [{"job": x["id"], "title": x.get("title")} for x in dups]
    if kind == "custom":
        job["related"] = [P.check_name("需求名", (x or {}).get("feature") or "") for x in items or [] if (x or {}).get("feature")]
    with _lock():   # 锁里查重：连点两下 / 两个页面同时点也只建一个
        left, dups = active_dups(project, version, kind, its)
        if len(left) < len(its):
            raise DuplicateJob(dups[0])
        _save(job)
    return job


def mark_manual(items, prof, conn=None, features=None):
    """按能力给任务的用例标人工清单：needs 里有当前不具备的 → it["manual"] = [{need, cap, label, fix}]；都具备的去掉标记。返回人工清单条数。"""
    avail = CAP.available(prof, conn, features)
    n = 0
    for it in items or []:
        un = CAP.unmet(it.get("needs"), avail)
        if un:
            it["manual"] = un
            n += 1
        else:
            it.pop("manual", None)
    return n


def set_conn(job_id, conn, features=None):
    """领任务 / 开会话后知道了连接方式：按实际能力重算人工清单（局域网直连没有 adb，杀进程类用例转人工）。"""
    with _lock():
        j = get(job_id)
        if j.get("kind") not in ("test", "regress", "dryrun") or not conn:
            return j
        feats = sorted(f for f in (features or ()) if f in ("app_restart",))
        if j.get("conn") == conn and (j.get("bridge_caps") or []) == feats:
            return j
        j["conn"], j["bridge_caps"] = conn, feats
        mark_manual(j["items"], P.load(j["project"]), conn, feats)
        return _save(j)


def _pending_on(tp, b):
    """用例的期望挂在哪个还没解决的待确认项上（字段名 / 不一致 item）；没有返回 None。"""
    ex = tp.get("expect") if isinstance(tp.get("expect"), dict) else {}
    ff, fr = ex.get("from_field"), ex.get("from_resolution")
    if isinstance(ff, str) and ff in (b.get("unconfirmed") or []):
        return {"type": "field", "key": ff}
    if isinstance(fr, str) and any(str((x["value"].get("item") if isinstance(x["value"], dict) else x["value"])) == fr
                                   and x["kind"] in P.BLOCKING_KINDS and not x["resolved"] for x in b.get("inconsistencies") or []):
        return {"type": "conflict", "item": fr}
    return None


def app_version_matches(test_version, app_version):
    """测试版本与手机上装的包版本是否一致：相同，或包版本以测试版本开头、后面不是数字（1.0.7 ↔ 1.0.7 / 1.0.7.123 / 1.0.7(45)，不认 1.0.70）。"""
    tv, av = str(test_version or "").strip().lstrip("vV"), str(app_version or "").strip().lstrip("vV")
    if not tv or not av:
        return False
    return av == tv or (av.startswith(tv) and not av[len(tv)].isdigit())


def device_gate(job, platform, app_version):
    """会话的设备能不能跑这个任务：平台对不上、或包版本和测试版本对不上 → 返回原因；没问题返回 None。
    app_version 是会话读到的 {name, code}（读不到为空）。"""
    if not job or job.get("kind") not in DEVICE_KINDS:
        return None
    want = job.get("platform")
    if want and (platform or "").lower() != want:
        return f"这个测试任务指定在 {PLATFORMS.get(want, want)} 上测，当前设备是 {PLATFORMS.get((platform or '').lower(), platform or '未知平台')}：换一台 {PLATFORMS.get(want, want)} 设备"
    v = job.get("version")
    if v and job.get("kind") in VERSION_LOCKED:
        av = (app_version or {}).get("name")
        if not av:
            return f"读不到设备上装的包版本，没法确认是不是测试版本 {v}：确认包已安装、设备连接正常后重开会话"
        if not app_version_matches(v, av):
            return (f"测试版本是 {v}，设备上装的包是 {av}" + (f"（{(app_version or {}).get('code')}）" if (app_version or {}).get("code") else "")
                    + f"：版本不一致不能开测。装 {v} 的包后重开会话，或换一台装了 {v} 的设备")
    return None


def config_gate(project, version, features):
    """建执行测试任务前核对配置表依据（configsync.basis_check）：本版本情报没标注、或标注的配置表与当前不一致 → 拒绝。
    返回当前配置表指纹（记进任务）。"""
    import configsync as CS
    r = CS.basis_check(project, version, features)
    fp = r["fingerprint"] or {}
    if r["blocking"]:
        now = CS.short_basis(fp)
        lines = []
        for x in r["blocking"]:
            if x["state"] == "missing":
                lines.append(f"{x['feature']}：情报没有标注按哪版配置表写的，从 git 历史也推断不出（情报文件没提交过或有未提交改动）")
            else:
                lines.append(f"{x['feature']}：情报按 {CS.short_basis(x.get('basis'))} 写，当前配置表是 {now}")
        raise JobError("情报 / 用例和配置表对不上，不能开测——" + "；".join(lines)
                       + "。建「按最新代码刷新情报」任务（或重新生成 / 定稿），收尾时自动按当前配置表的 git 提交标注；"
                       "快照过期的先运行 qa_setup.py sync-config 同步。")
    return {k: fp.get(k) for k in CS.BASIS_KEYS + ("read_from",) if fp.get(k) is not None}


# ---------------------------------------------------------------- AI 侧
def claim(job_id=None, agent=None):
    """领取：给了 job_id 领那一个（queued 或已被本人领过的 running 都行）；否则领最早的 queued。"""
    with _lock():
        if job_id:
            j = get(job_id)
            if j["status"] not in ACTIVE:
                raise JobError(f"任务 {job_id} 状态是「{STATUS.get(j['status'], j['status'])}」，不能再领")
        else:
            q = [j for j in list_jobs() if j.get("status") == "queued"]
            if not q:
                return None
            j = sorted(q, key=lambda x: x.get("created") or 0)[0]
        j["status"] = "running"
        j["claimed"] = {"agent": (agent or {}).get("name"), "pid": os.getpid(), "host": R.HOST, "t": round(time.time(), 3)}
        j["events"].append({"t": time.time(), "what": "AI 领取", "by": (agent or {}).get("name")})
        return _save(j)


def finish(job_id, summary="", status="done"):
    if status not in ("done", "failed"):
        raise JobError("结束状态只能是 done / failed")
    with _lock():
        j = get(job_id)
        if j["status"] == "cancelled":
            return j
        loose = loose_ends(j) if status == "done" and j.get("kind") in TESTLIKE else []
        j["status"] = "waiting" if loose else status   # 还有问题没回归闭环：执行完了，但任务不算完成
        j["summary"] = summary or ""
        j["finished"] = round(time.time(), 3)
        j["events"].append({"t": time.time(), "what": "AI 收尾：" + STATUS[status] + (f"；还有 {len(loose)} 项没闭环，转「待闭环」" if loose else "")})
        j = _save(j)
    if j.get("kind") in ("brief", "refresh", "confirm") and j.get("version"):   # 情报写完 / 答复回写完，待确认清零的直接定稿
        auto_finalize(j["project"], j["version"], "情报任务收尾")
    return j


def finalize_needs(b):
    """定稿要 AI 改写什么（load_feature 的结果）→ 原因列表；空 = 草稿就是最终版，直接标定稿，不用建任务。
    要改写的只有：策划改过值的字段（previous_value）；定夺「以需求为准」的阻塞类不一致（照配置 / 代码写的用例要改成按需求期望）；
    定夺「其他」、且有用例用 from_resolution 引用的（期望要按定夺说明落成具体判据）。
    确认了原值的字段、「以代码 / 配置为准」的定夺（用例本来就读配置表 / 实现，或经 from_resolution 自动升级）、
    没有用例引用的「其他」定夺（比如答复「不存在这个问题」），都不用改写。"""
    raw = P._read_json(b["path"]) if b.get("path") else {}
    out = [f"字段 {k} 策划改过值" for k, v in raw.items() if isinstance(v, dict) and "previous_value" in v]
    refs = {str(tp["expect"].get("from_resolution")) for tp in raw.get("test_points") or []
            if isinstance(tp, dict) and isinstance(tp.get("expect"), dict) and tp["expect"].get("from_resolution")}
    for x in raw.get("inconsistencies") or []:
        if not isinstance(x, dict) or x.get("kind", "conflict") not in P.BLOCKING_KINDS or not isinstance(x.get("resolution"), dict):
            continue
        item, choice = str(x.get("item")), x["resolution"].get("choice")
        if choice == "requirement":
            out.append(f"不一致「{item}」定夺以需求为准，照配置 / 代码写的用例要改")
        elif choice not in ("code", "config") and item in refs:
            out.append(f"不一致「{item}」定夺为其他说法，引用它的用例要按定夺改写期望")
    return out


def stamp_final(b, by):
    """草稿原样就是最终版：只写 stage=final、定稿日期和定稿人，不动其他内容。"""
    import basemerge as BM
    raw = P._read_json(b["path"])
    raw.update(stage="final", finalized=time.strftime("%Y-%m-%d"), finalized_by=by)
    BM._write(b["path"], raw)


def _cleared_drafts(project, version):
    """待确认已清零、还停在草稿、没有 AI 正在定稿的本版本情报 → [(需求名, load_feature 结果, 该需求以往的定稿任务)]。"""
    m = P.load_version(project, version)
    past = [x for x in list_jobs(project, version, 1000) if x.get("kind") == "finalize"]
    out = []
    for r in m.get("requirements") or []:
        name = (r or {}).get("name")
        if not name:
            continue
        try:
            b = P.load_feature(project, name, version)
        except Exception:  # noqa: BLE001
            continue
        if (b.get("source") or {}).get("kind") != "version" or b.get("stage") != "draft" or P.open_items(b):
            continue
        mine = [x for x in past if name in {it.get("feature") for it in x.get("items") or []}]
        if any(x.get("status") in ACTIVE for x in mine):   # AI 正在定稿，不插手
            continue
        out.append((name, b, mine))
    return out


def finalize_todo(project, version):
    """回写任务里接着定稿用：待确认已清零、要 AI 改写用例的草稿 → [{feature, title, rewrite, write_to}]。
    回写答复的 AI 手上已有答复原文和情报，在同一个任务里把用例改完、写 stage=final，不再另建定稿任务；
    不用改写的（finalize_needs 为空）不列，回写任务收尾时自动标定稿。不抛异常。"""
    try:
        return [{"feature": name, "title": b.get("title") or name, "rewrite": need, "write_to": b.get("path")}
                for name, b, _ in _cleared_drafts(project, version) for need in [finalize_needs(b)] if need]
    except Exception:  # noqa: BLE001
        return []


def auto_finalize(project, version, by="自动"):
    """待确认项已清零、还停在草稿的本版本情报，自动建「定稿情报与用例」任务（配了 AI 启动命令就拉起）。
    回写任务里 AI 已按 finalize_todo 就地定稿的，这里看到的已是 final，不会再建；只有人在控制台确认清零、或回写任务没改完的才建。
    已有进行中的定稿任务不重复建；情报最后一次改动之后已经跑过（失败 / 取消）的不再自动重试，留给人在控制台点「重新定稿」。
    不抛异常（挂在回写 / 收尾 / 页面加载的路径上），返回建好的任务或 None。"""
    try:
        if not (project and version):
            return None
        feats = []
        for name, b, mine in _cleared_drafts(project, version):
            if not finalize_needs(b):   # 没有要改写的：直接定稿，不建任务（以前建过 / 取消过定稿任务也一样）
                stamp_final(b, f"{by}（待确认清零、无需改写用例，自动定稿）")
                continue
            mt = os.path.getmtime(b["path"]) if b.get("path") and os.path.exists(b["path"]) else 0
            if any((x.get("created") or 0) >= mt for x in mine):   # 情报改过之后跑过（失败 / 取消）的不自动重试
                continue
            feats.append(name)
        if not feats:
            return None
        j = create(project, version, [{"feature": f} for f in feats], "finalize", by=by)
        if SET.get("agent_command"):
            with contextlib.suppress(JobError):
                j = launch(j["id"])
        return j
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- 回归闭环：问题全部关闭、回归任务全部结束，测试任务才算完成
def loose_ends(j, rows=None, jobs=None):
    """测试任务还没闭环的项：本任务发现的问题（每个用例取最新结论）状态不是 回归通过已关闭 / 不是问题 / 重复，
    还没人工补测的「待补测」结论（只测了一部分）、还没人工接手的「跳过」结论（AI 没测），以及挂在本任务下还没结束的回归任务。
    返回 [{kind: issue|uncovered|skip|regress_job, ...}]。"""
    if j.get("kind") not in TESTLIKE:
        return []
    out, seen = [], set()
    for r in rows if rows is not None else R.ledger():   # 新的在前
        it = r.get("issue") or {}
        if (it.get("job_id") or r.get("job_id")) != j["id"]:
            continue
        k = (r.get("feature"), r.get("id"))
        if k in seen:
            continue
        seen.add(k)
        problem = r.get("verdict") in R.PROBLEM_VERDICTS or bool(it.get("jira"))
        st = it.get("status") or ("open" if problem else None)
        if problem and st not in CLOSED_ISSUE:
            out.append({"kind": "issue", "uid": r["uid"], "feature": r.get("feature"), "id": r.get("id"), "title": r.get("title"),
                        "verdict": r.get("verdict"), "status": st, "status_name": R.ISSUE_STATUS.get(st, st), "jira": it.get("jira")})
        if r.get("verdict") == "skip" and not r.get("retest"):
            out.append({"kind": "skip", "uid": r["uid"], "feature": r.get("feature"), "id": r.get("id"), "title": r.get("title"),
                        "verdict": "skip", "status": "skip", "status_name": "AI 没测，待人工测", "manual_needs": r.get("manual_needs") or []})
        elif r.get("uncovered") and not r.get("retest"):
            out.append({"kind": "uncovered", "uid": r["uid"], "feature": r.get("feature"), "id": r.get("id"), "title": r.get("title"),
                        "verdict": r.get("verdict"), "status": "uncovered", "status_name": "待人工补测", "uncovered": r.get("uncovered")})
    for x in jobs if jobs is not None else list_jobs(j["project"], None, 1000):
        if x.get("parent_job") == j["id"] and x.get("kind") == "regress" and x.get("status") in ACTIVE:
            out.append({"kind": "regress_job", "id": x["id"], "title": x.get("title"), "status": x["status"], "status_name": STATUS.get(x["status"])})
    return out


def settle(project=None):
    """「待闭环」的测试任务：没闭环项了就转「已完成」。返回转完成的任务 id。"""
    waiting = [x for x in list_jobs(project, None, 1000) if x.get("status") == "waiting"]
    if not waiting:
        return []
    rows, jobs, done = R.ledger(), list_jobs(None, None, 1000), []
    for x in waiting:
        if loose_ends(x, rows, jobs):
            continue
        with _lock():
            j = get(x["id"])
            if j["status"] != "waiting":
                continue
            j["status"] = "done"
            j["events"].append({"t": time.time(), "what": "问题全部回归闭环、待补测与跳过的都由人工处理完，任务完成"})
            _save(j)
        done.append(j["id"])
    return done


def recheck_done(project=None, by="闭环规则复核"):
    """闭环规则上线前就收尾的测试任务：还有没闭环的项就改回「待闭环」。返回改回的任务 id。"""
    rows, jobs, out = R.ledger(), list_jobs(None, None, 1000), []
    for x in list_jobs(project, None, 1000):
        if x.get("kind") not in TESTLIKE or x.get("status") != "done":
            continue
        loose = loose_ends(x, rows, jobs)
        if not loose:
            continue
        with _lock():
            j = get(x["id"])
            if j["status"] != "done":
                continue
            j["status"] = "waiting"
            j["events"].append({"t": time.time(), "what": f"{by}：还有 {len(loose)} 项没闭环，改回「待闭环」", "by": by})
            _save(j)
        out.append({"id": x["id"], "title": x.get("title"), "loose": len(loose)})
    return out


def version_open(project, version):
    """版本里还没闭环的测试：执行中 / 排队的测试或回归任务、待闭环的测试任务（带未闭环项）。"""
    out = []
    for x in list_jobs(project, version, 1000):
        if x.get("kind") in ("test", "custom", "regress") and x.get("status") in ACTIVE:
            out.append({"job": x["id"], "title": x.get("title"), "status": STATUS.get(x["status"]), "loose": []})
        elif x.get("status") == "waiting":
            out.append({"job": x["id"], "title": x.get("title"), "status": STATUS["waiting"], "loose": loose_ends(x)})
    for x in shared_jobs(project, version):   # 同事的任务：状态以现在的台账为准（快照可能还没更新）
        loose = loose_ends(x) if x.get("status") == "waiting" else []
        if loose:
            out.append({"job": x["id"], "title": f"{x.get('title')}（{x.get('tester') or '同事'}）", "status": STATUS["waiting"], "loose": loose})
    return out


def cancel(job_id, by="控制台"):
    with _lock():
        j = get(job_id)
        if j["status"] not in ACTIVE:
            return j
        j["status"] = "cancelled"
        j["finished"] = round(time.time(), 3)
        j["events"].append({"t": time.time(), "what": "取消", "by": by})
        pid = (j.get("runner") or {}).get("pid")
        _save(j)
    if pid and (j.get("runner") or {}).get("host") == R.HOST and C.pid_alive(pid):
        _kill(pid)
    return j


def _kill(pid):
    try:
        if C.IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15)
        else:
            import signal
            os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception:  # noqa: BLE001
        pass


def detail(job_id, with_points=True):
    """给 AI：任务 + 每个测试用例的完整内容（步骤、期望、依据），按需求分组。"""
    j = find(job_id)
    groups = {}
    for it in j["items"]:
        groups.setdefault(it["feature"], []).append(it)
    feats = []
    avail = CAP.available(P.load(j["project"]), j.get("conn") or CAP.conn_of(j.get("serial")), j.get("bridge_caps")) if j["kind"] in ("test", "dryrun") else {}
    pg = progress(j)
    if j["kind"] == "regress":   # 修复方的回复以最新同步的为准（建任务之后 Jira 上可能又补了说明）
        iss = R.issues()
        for it in j["items"]:
            ns = (iss.get(it.get("uid")) or {}).get("fix_notes")
            if ns:
                it["fix_notes"] = [{k: c.get(k) for k in ("author", "author_name", "created", "body")} for c in ns]
    for feat, its in groups.items():
        g = {"feature": feat, "items": its}
        if with_points and j["kind"] in ("test", "regress", "dryrun") and feat:
            try:
                b = P.load_feature(j["project"], feat, j.get("version"))
                want = {x.get("id") for x in its}
                g["title"] = b.get("title")
                src = b.get("source") or {}
                g["brief_from"] = {"version": "本版本需求情报", "inherit": f"沿用 {src.get('from')} 的需求情报", "base": "基础说明书"}.get(src.get("kind"), "基础说明书")
                man = {x.get("id"): x["manual"] for x in its if x.get("manual")}
                pts = []
                for tp in b.get("test_points") or []:
                    if tp.get("id") not in want:
                        continue
                    tp = dict(tp)
                    if tp["id"] in man:   # 缺测试能力：不执行，直接记 skip（qa_record 自动带上 manual_needs）
                        tp["manual"] = man[tp["id"]]
                    elif tp.get("needs"):
                        hw = CAP.how(tp["needs"], avail)
                        if hw:
                            tp["needs_how"] = hw
                    dn = (pg.get("items") or {}).get(f"{feat}/{tp['id']}") if j["kind"] in ("test", "regress") else None
                    if dn:   # 续跑：本任务里已出结论的用例，标出来让 AI 跳过
                        tp["done"] = dn.get("verdict")
                    po = _pending_on(tp, b) if tp.get("basis") == "explore" else None
                    if po:
                        tp["pending_on"] = po
                    pts.append(tp)
                g["test_points"] = pts
                # 完整情报：规则、入口、造数（GM）、探针、日志、BI、已知限制、不一致……执行前通读，期望以它为准
                g["brief"] = {k: v for k, v in b.items() if k not in ("test_points", "touches", "rule")}
                g["brief"]["test_point_ids"] = [tp.get("id") for tp in b.get("test_points") or []]
            except Exception as e:  # noqa: BLE001
                g["error"] = str(e)
        if j["kind"] in ("brief", "refresh", "finalize"):
            vd = P.version_home(j["project"], j["version"]) if j.get("version") else None
            g["write_to"] = os.path.join(vd, feat + ".json") if vd else None
        if j["kind"] == "brief":
            src = P.resolve_feature(j["project"], feat, j.get("version"))
            g["base"] = {"kind": src["kind"], "from": src.get("from"), "path": src["path"]} if src else None
        if j["kind"] == "refresh":
            src = P.resolve_feature(j["project"], feat, j.get("version"))
            if src:   # 刷新的底稿：沿用的那份情报（最近版本的或基础说明书）
                g["source_path"] = src["path"]
                g["carried_from"] = src.get("from") if src["kind"] == "inherit" else (src.get("carried_from") or "base")
        feats.append(g)
    out = {**j, "groups": feats, "progress": pg, "instructions": [x for x in instructions(j) if x]}
    if j["kind"] in ("test", "regress") and pg.get("done"):   # 上一个 AI 进程断了，接着跑
        out["instructions"].insert(0, f"这是续跑：本任务已有 {pg['done']}/{pg['total']} 个用例出了结论（用例上带 done=结论），不要重测，"
                                      f"只测剩下的 {pg['total'] - pg['done']} 个；上次断在哪看最后几条结论的用例，先确认游戏 / 桥是否正常再继续。")
    if j["kind"] == "confirm" and with_points:   # 待确认清单 + Jira 上的答复原文 + QA 粘贴的答复
        import confirm as CF
        try:
            out["confirm"] = CF.items(j["project"], j["version"])
            out["jira_replies"] = CF.replies(j["project"], j["version"])
        except Exception as e:  # noqa: BLE001
            out["confirm_error"] = str(e)
        out["pasted_replies"] = j.get("note") or ""
        out["finalize_todo"] = finalize_todo(j["project"], j["version"])   # 以前已清零、还没定稿的，本任务一并定稿
    if j["kind"] == "brief":   # 补基础情报用：写到哪、已经有哪些
        out["base_dir"] = base_dir(j["project"])
        out["base_features"] = [{k: f.get(k) for k in ("name", "title")} for f in P.list_features(j["project"]) if not f.get("error")]
        out["generated_bases"] = generated_bases(j)
        try:   # 开发时随代码提交的变更情报：先汇总它们，再用 git 记录查漏
            import changenote as CN
            repo = CN.repo_of(j["project"])
            if repo:
                notes = CN.for_version(repo, j.get("version"))
                out["change_notes"] = {"repo": repo, "dir": CN.notes_dir(repo), "count": len(notes),
                                       "notes": [{k: v for k, v in n.items() if k != "_problems"} | ({"_problems": n["_problems"]} if n["_problems"] else {})
                                                 for n in notes],
                                       "check": f"python3 {os.path.join(HERE, 'changenote.py')} --repo {shlex.quote(repo)} check --since <上一个发版点>"}
        except Exception as e:  # noqa: BLE001
            out["change_notes"] = {"error": str(e)}
    if with_points and j["kind"] in TESTLIKE and j.get("version"):
        try:   # 版本背景：本版本的标题、需求文档、需求清单
            m = P.load_version(j["project"], j["version"])
            out["version_info"] = {k: m.get(k) for k in ("version", "title", "status", "release_date", "doc")} | {
                "requirements": [{k: r.get(k) for k in ("name", "title", "owner", "note", "doc")} for r in m["requirements"]]}
        except Exception:  # noqa: BLE001
            pass
    if with_points and j["kind"] in ("test", "custom", "regress"):
        out["rule"] = P.FEATURE_RULE
    if j["kind"] in ("test", "dryrun"):
        out["capabilities"] = {k: v for k, v in avail.items() if v["ok"] and v["how"] != "工具自带"}
        out["manual_list"] = [{"feature": it["feature"], "id": it.get("id"), "title": it.get("title"), "needs": [x["label"] for x in it["manual"]]}
                              for it in j["items"] if it.get("manual")]
    return out


def base_dir(project):
    """基础情报（功能说明书）写到哪个目录：项目已有说明书的那个 features/<项目>/。"""
    ds = P.feature_dirs(project)
    return next((d for d in ds if os.path.isdir(d)), ds[0] if ds else None)


def generated_bases(j):
    """这个生成情报任务顺带补出来的基础情报（generated_by_job = 任务 id）。"""
    out = []
    for f in P.list_features(j["project"]):
        raw = P._read_json(f["path"]) if f.get("path") else {}
        if raw.get("generated_by_job") == j["id"]:
            out.append({"name": f["name"], "title": f.get("title"), "path": f["path"], "test_points": sum((f.get("test_points") or {}).values())})
    return out


def _regress_instructions(j):
    dev = f"serial={j['serial']}" if j.get("serial") else "不指定设备（自动挑空闲的）"
    return [f"这是「回归测试」任务：项目 {j['project']}，{len(j['items'])} 个 Jira 已解决的问题要复测（原任务 {j.get('parent_job') or '—'}）。",
            f"先 guide(topic='feature_test') 看流程与红线；session_open(project='{j['project']}', {dev}, test_account={bool(j.get('test_account'))})。",
            "每个 groups[].items 是一个问题：jira 单号、original（原来的期望 / 实际 / 复现步骤 / 证据 / 包版本）、fix_versions（修复版本）、fix_notes（修复方的回复）；"
            "有需求情报的，groups[].test_points 是原用例，brief 是完整情报。",
            "items[].fix_notes 是修复方（程序 / 策划 / 美术或他们的修复 AI）在 Jira 上的回复：改了什么、怎么验证、影响范围。先读它，"
            "按里面给的验证方法和测试点复测，并把它提到的影响范围顺带测一遍；修复说明和原期望冲突时以需求情报为准，冲突本身写进结论。",
            "先确认设备上的包含这次修复：包版本应 ≥ fix_versions；装的是旧包就记 blocked（actual 写「包版本 X 低于修复版本 Y」），不要判 fail。",
            "复测：先按原用例 / original.steps 复现原问题，再按 Jira 描述核对；期望以需求情报和原期望为准。",
            "有 fix_notes 的问题，qa_record 的 note 写给修复方的回复：逐条回应修复说明里的验证点 / 影响范围（验证点 → 实测结果），"
            "控制台会把它连同结论评论到 Jira 并 @ 写修复说明的人。",
            "每个问题记一次 qa_record：id、feature 用 items 里的原值（job_id 自动带上）；修好了 verdict=pass，仍有问题 fail / mismatch（actual 写现在的现象、带截图证据、steps 写复现步骤），"
            "环境不满足 blocked。结论记下后控制台自动回写 Jira：通过 → 评论并关闭；未通过 → 评论并重新打开。你不要自己操作 Jira。",
            "合并单：items[].merged 不为空表示这张 Jira 单是多个问题合并提的（merged 列出同单的其他问题）。每个问题仍各记一次 qa_record，"
            "fix_notes 是整张单的修复说明，只回应和本问题相关的部分；控制台在同单问题全部回归通过后才关闭工单，任一未通过就重开。",
            "全部做完：session_close，再 qa_job(op='finish', summary=每个单号的回归结论)。"]


def _custom_instructions(j):
    dev = f"serial={j['serial']}" if j.get("serial") else "不指定设备（自动挑空闲的）"
    rel = "、".join(j.get("related") or [])
    return [f"这是「自定义测试」任务：项目 {j['project']}" + (f" 版本 {j['version']}" if j.get("version") else "") + "。没有预先写好的用例，"
            "按下面 QA 写的测试目标与要求自己拆检查项执行。",
            "测试目标与要求：\n" + (j.get("note") or ""),
            *([f"关联需求：{rel}。先 feature_brief(project, 需求, version) 读它们的需求情报（入口、GM 造数、探针），用来造场景、判期望。"] if rel else []),
            f"先 guide(topic='feature_test') 看流程与红线；session_open(project='{j['project']}', {dev}, test_account={bool(j.get('test_account'))})。",
            "可用工具：qa_perf（FPS / 帧时间 / 内存 PSS / CPU / 温度 / 渲染统计，性能类按场景多次采样取平均 / 峰值 / 1% Low）、logs_read（报错 / 卡顿日志）、"
            "shot_take（截图证据）、gm / ui_* / sys_*（造场景、操作）、qa_probes（读游戏内状态）、qa_time（时间偏移）。",
            "把目标拆成若干检查项，每项一次 qa_record：id 用简短英文 snake_case（如 perf_lobby_fps），feature 填关联需求名（没有就填 custom），"
            "title 写检查什么，expected 写判定标准，actual 写实测数据（性能类写采样时长、次数、平均 / 峰值 / 1% Low 等），evidence 带截图或数据。",
            "判定：目标里写了明确阈值的按阈值判 pass / fail（basis 写「任务目标：<阈值原文>」）；没有阈值的只记 observe，写清数据，不判对错；环境不满足记 blocked。",
            "有问题的结论带 owner_role / owner_reason（归属岗位），控制台据此一键提单、回归闭环。这类结论不会写进基础说明书。",
            "全部做完：session_close，再 qa_job(op='finish', summary=按检查项概括的结论和关键数据)。"]


# 不一致分类口径（与 schema.md §4.3、profile.INCONSISTENCY_KINDS 一致），几个任务的提示词共用
INC_KINDS_GUIDE = ("每条带 kind：doc_outdated（文档 / 工单早于实现的改动，以实现为准，仅备注两边说法）/ conflict（文档 / 工单比实现新、可能没做完，"
                   "工单问题没答复，或与原作不同又没说明要改，交策划）/ impl_issue（实现自相矛盾、疑似测试残留 / 临时写法、配置填了代码又写死兜底，交程序）"
                   "/ stale_doc（device-qa 老说明书、app_map、老用例口径过期）/ config_unused（配置表有、代码不读或数据异常，交程序）"
                   "/ note（三方其实一致、只是配置表没字段，仅备注）；先后分不清的写 note 并附两边出处，不要默认写 conflict。"
                   "conflict 的默认结论：文档 / 工单和实现说法不同，但对应工单已经关闭 / 已验收、或文档之后实现又改过，实际多半以仓库里现成的一方为准——"
                   "这类写 default: {choice: 'code' | 'config', why: 一句话理由}，不计入待确认、不挡定稿，只知会策划（策划可否决）；"
                   "只有文档比实现新**且**对应工单还没关（可能没做完）、或涉及钱 / 奖励口径的，才不写 default（要策划定夺）；impl_issue 不能写 default")
# 期望依据口径（实现基线），生成情报的任务共用
IMPL_GUIDE = ("期望依据：需求文档 / 工单常是中间稿，以当前实现为准是默认——配置表有的写 source='config'，只有代码里有的写 source='impl'、"
              "value 写代码的实际写法、ref 指到代码文件:行（用例 expect.from_impl 写同样的 ref），不进待确认。"
              "只有必须有人看一眼的才标 review={reason, owner: planner|dev|qa, kind: residue|money|self_conflict|port_diff|pending_req}："
              "疑似测试残留 / 临时写法、价格 / 计费点 / 概率 / 限购 / 奖励发放口径、实现自相矛盾、与原作不同又没说明要改、文档或工单比实现新可能没做完。"
              "review 只列事实，不替人下结论。"
              "用例的 needs：这条用例要用到的测试能力（" + CAP.guide() + "），写能力名、可带参数（如 build_variant:EndBoostMode=0）；"
              "不需要特殊能力的不写。开测前工具按设备和项目声明的能力比对，缺能力的用例直接转人工。"
              "一条用例里只有一部分要特殊能力的，拆成两条：能自动测的一条、要特殊能力的一条。")


def _confirm_instructions(j):
    v = j.get("version")
    return [f"这是「回写策划答复」任务：项目 {j['project']} 版本 {v}。不需要设备，不要 session_open。",
            "confirm 是这个版本的待确认清单：每项有编号 Q1、Q2…；type=field 是期望字段（value 是当前写法，source=impl 时就是当前实现，review 写了为什么要人看），"
            "type=conflict 是不一致（kind=conflict 交策划、kind=impl_issue 交程序）；type=point 是观察用例（observed 是 AI 实测看到的表现，expect 是情报原来的写法），"
            "请策划说这是不是想要的效果；owner 是该谁答复。",
            "答复来源：jira_replies.replies（Jira 待确认单下策划 / 程序的评论原文，by 是答复人）和 pasted_replies（QA 粘贴的飞书 / 微信答复原文，"
            "答复人从原文里看，比如「邓豪：…」；看不出是谁写的，by 填 QA 在原文里注明的人，都没有就不要回写）。",
            "逐条理解答复（不限格式：可能写编号，也可能直接说「无尽礼包的规则没问题」「循环段以表为准」「推送窗口改成 60 分钟」），对到清单里的编号：",
            "  - 期望字段写得对 → action=confirm；说了正确写法 → action=change，value 写成可以直接当期望的完整一句（照策划原意，不要自己补数值）；",
            "  - 观察用例：策划认可观察到的表现（「对」「就是这样」「以实现为准」）→ action=confirm；说了应该是什么效果 → action=change，value 写成完整期望；",
            "  - 不一致 → action=choose，choice=requirement（以需求为准）/ config（以配置为准）/ code（以代码为准）/ other（其他安排，note 写清）；",
            "  - 答复「以实现为准 / 按现在游戏里的效果」：字段 action=confirm、note='以实现为准'；不一致 choice=code、note='以实现为准'；",
            "  - 每条带 by（答复人）和 quote（策划原话，原样摘出相关那句），note 写补充说明。",
            "红线：只回写策划明确表态的。含糊（「应该是吧」「再看看」「问下程序」）、附条件、只说了一半、或你对不上是哪一项的，一律不回写，写进 finish 的 summary 交给 QA。"
            "不要根据代码或常识替策划下结论。",
            f"回写：qa_job(op='confirm_apply', answers=[…])，可以一次传多条；返回 skipped 的看原因，能修正的修正后重试。"
            f"想核对最新状态用 qa_job(op='confirm_list') / op='confirm_replies'。",
            "答复里提到要改配置 / 代码 / 需求文档的（比如「以需求为准，表要改」），不要自己去改，写进 summary 交给对应岗位。",
            "回写完接着在本任务里定稿，不另建定稿任务：confirm_apply 返回的 finalize_todo（任务里的 finalize_todo 是之前就清零的）列出待确认已清零、"
            "要改写用例的需求（rewrite 是原因，write_to 是情报文件）。逐个按 skill 目录 "
            f"{os.path.join(HERE, 'skills', 'feature-brief-draft')} 的 version-intel-workflow.md §5 改：策划改过值的字段 / 定夺了的不一致，"
            "对应用例按最终期望重写 expect / steps / observe，作废的老用例 id 写进 removes；不改 confirmed_by、resolution、value；"
            "写 stage='final'、finalized='YYYY-MM-DD'（今天），按 schema.md §8 自检。改值后又冒出新的待确认项的保持 draft、写进 summary。"
            "不用改写用例的需求不用管，收尾时自动定稿。",
            "全部做完：qa_job(op='finish', job_id, summary=回写了哪些（编号 + 一句话）、没回写的及原因、需要谁跟进什么、"
            "定稿了哪些需求（每个改了哪些用例、判据分布）)。"]


def _finalize_instructions(j):
    return [f"这是「定稿情报与用例」任务：项目 {j['project']} 版本 {j.get('version')}。这些需求的待确认项已经全部解决（字段有 confirmed_by / 原作核实 source=port / 实现基线 source=impl，"
            "不一致有 resolution），按最终结论把情报和测试用例写成最终版。不需要设备。",
            f"先读 skill 目录 {os.path.join(HERE, 'skills', 'feature-brief-draft')} 的 schema.md 和 version-intel-workflow.md §5「定稿」。",
            "items[].rewrite 列了每个需求为什么要改写（改过值的字段 / 以需求为准的定夺 / 被用例引用的「其他」定夺），先处理这些；为空的是人手动要求重新定稿，按下面全部检查一遍。",
            "逐个需求（groups[].write_to）：读当前情报（feature_brief(project, 需求, version)），"
            "1) 策划改过值的字段（有 previous_value）和定夺了的不一致（resolution.choice / note），对应的用例按最终期望重写 expect、steps、observe；"
            "定夺结论是「以配置 / 代码为准」的，期望取那一方并写明出处；需要改配置 / 代码才对得上的，用例照最终期望写，等修好后测；"
            "2) 只因待确认才写成 explore 的用例，期望能落到确认过的字段 / 定夺 / 原作核实 / 实现基线的，补 expect.from_field / from_resolution / from_port / from_impl 或 from_config；"
            "3) 删掉被定夺作废的用例（老用例 id 写进 removes）；补草稿阶段因期望未定没写的用例；",
            "4) 不改 confirmed_by、resolution、value 本身（这些是人的结论）；不改基础说明书和其他版本的情报；",
            "5) 写 stage='final'、finalized='YYYY-MM-DD'（今天），自检（schema.md §8）。",
            "如果发现还有没解决的待确认项（新冒出来的不一致、改值后连带要确认的字段），不要定稿：保持 stage='draft'，写进 inconsistencies / 待确认，finish 时 status='failed' 并在 summary 里逐条列出。",
            "全部写完 qa_job(op='finish', summary=…)：每个需求改了哪些用例（新增 / 重写 / 删除）、用例判据分布（confirmed / config / port / impl / explore）、还剩哪些 explore 及原因。"]


def _dryrun_instructions(j):
    dev = f"serial={j['serial']}" if j.get("serial") else "不指定设备（自动挑空闲的）"
    return [f"这是「干跑校准」任务（可选：正式测试本身会自校准，想在正式测试前单独先过一遍时才用）：项目 {j['project']} 版本 {j.get('version')}，"
            f"共 {len(j['items'])} 个测试用例。目的只有一个：确认每条用例**测得出来**，"
            "不判对错、不调 qa_record（干跑结果不进台账）。",
            f"先 guide(topic='feature_test') 看流程与红线；session_open(project='{j['project']}', {dev}, test_account={bool(j.get('test_account'))})。"
            f"手机上装的包版本必须是 {j.get('version')}。",
            "每个 groups[].brief 是该需求的完整情报，groups[].test_points 是要干跑的用例。逐条走一遍，只核对「怎么操作、怎么观察」：",
            "  1) 入口：brief.entry 和用例 steps 里的界面 / 节点，用 ui_state / ui_tree 核对节点真的存在、能点到；",
            "  2) 造数：setup 和 steps 里的 GM，先 gm_list 核对分类和成员名存在，再实际执行，确认状态真的造出来了（用探针或界面读回）；",
            "  3) 观察：observe 里的探针用 qa_probes(feature=…) 读一遍（读不出就是表达式错了），界面节点用 ui_tree 核对，日志关键字用 logs_read(grep=…) 试一次能否命中；",
            "  4) 期望能不能算：from_config 的表 / 行 / 字段用 config_table 读得到；占位（<UnlockLevel-1> 这类）代得出具体值。",
            "走不通的就地修情报（文件路径是 groups[].brief.path，保留原格式，只改这些操作信息）：entry / in_level_ui 等入口和 UI 节点路径、setup 造数步骤、"
            "probes 探针表达式、test_points 的 steps / observe / setup。真机跑通的字段标 source='device'。"
            "**不许改**：期望类字段的 value / source / ref / confirmed_by，test_points 的 expect / confirmed_by / id。发现表现和期望对不上不是干跑要管的事，"
            "只在 issues 里记一句，留给正式测试判。",
            "修不了的分两种：a) 这条用例需要当前没有的测试能力（杀进程、断网、沙盒支付、新号、另一种包、真实对局…）→ needs 写上对应能力名（"
            + CAP.guide() + "；可带参数，如 build_variant:EndBoostMode=0），以后开测前自动转人工；"
            "b) 情报本身有问题（入口找不到、GM 不存在、状态造不出来、探针读不出又修不了）→ ok=false，issues 写清卡在哪一步、看到了什么。",
            "带 manual 的用例（已知缺能力）不用干跑，原样跳过。能力怎么用看返回的 capabilities 和用例的 needs_how。",
            "每干跑完几条就回写一次：qa_job(op='dryrun_apply', results=[{feature, id, ok: true|false, issues: [...], needs: [...], fixed: ['改了什么']}])。"
            "ok=true 表示这条用例从入口到观察全部走得通；needs 填了且当前不具备的，ok 写 false。",
            "全部做完：session_close，再 qa_job(op='finish', summary=…)：走通几条、修了哪些操作信息、转人工几条（按能力分组）、还有哪些走不通及原因。"]


def instructions(j):
    if j["kind"] == "dryrun":
        return _dryrun_instructions(j)
    if j["kind"] == "finalize":
        return _finalize_instructions(j)
    if j["kind"] == "confirm":
        return _confirm_instructions(j)
    if j["kind"] == "custom":
        return _custom_instructions(j)
    if j["kind"] == "regress":
        return _regress_instructions(j)
    if j["kind"] == "refresh":
        return [f"这是「按最新代码刷新情报」任务：项目 {j['project']} 版本 {j.get('version')}。这些需求本版本没有改动，沿用老情报；"
                "只按最新代码 / 预制体刷新「怎么操作」的信息，不改「应该怎样」。",
                "逐个需求：读 source_path（沿用的老情报）整份复制，写到 write_to，加字段 carried_from（取返回里的 carried_from）和 refreshed（今天日期）。",
                "可以改（按最新代码 / 预制体 / GM 面板核对，改了的在 doc 末尾写一句「<版本> 按最新代码刷新：改了什么」）："
                "entry / in_level_ui 等入口和 UI 节点路径、setup 造数步骤（GM 成员名）、probes 探针反射链、test_points 里 steps / observe 的 UI 路径、GM、探针名。",
                "不许改：开启条件、规则、数值、奖励等期望字段的 value / source / ref / confirmed_by，test_points 的 expect / confirmed_by / id。"
                "发现代码行为和期望对不上，不改期望，写进 inconsistencies（只列事实：需求 / 配置 / 代码各自是什么；" + INC_KINDS_GUIDE + "）。",
                "UI 路径、GM 成员有设备时可以 session_open 后用 ui_tree / gm_list 真机核对，没有设备就按代码和预制体改，并在 doc 注明「未真机核对」。",
                "全部写完调 qa_job(op='finish', summary=…) 说明每个需求改了哪些操作信息、发现了哪些不一致。"]
    if j["kind"] == "brief":
        return [f"这是「生成需求情报」任务：项目 {j['project']} 版本 {j.get('version')}，逐个需求写需求情报（格式同功能说明书）。",
                f"先读 skill 目录 {os.path.join(HERE, 'skills', 'feature-brief-draft')} 里的 schema.md（全部字段格式，不要翻代码倒推）和 version-intel-workflow.md"
                "（先查 Jira 工单、策划案、上个发版点以来的代码和配置表改动，列出「需求 → 改动」对照表，再写情报）。",
                f"按 skill {os.path.join(HERE, 'skills', 'feature-brief-draft', 'SKILL.md')} 的流程：读需求文档（版本清单 doc / 需求的 doc 字段、guide 里的手册）、"
                "读代码与配置表，写到每个需求的 write_to 路径。没有依据的字段不要写 confirmed_by。",
                IMPL_GUIDE,
                "变更情报（返回里的 change_notes）：开发时随代码提交的「这次改了什么、依据是谁说的、怎么触发、怎么看」。有的话先读它们，再读代码："
                "a) how_to_test 的入口 / GM / 探针 / 观察点直接用（照样要在代码里核一遍成员名）；b) intent 里 from=planner / dev / qa 且带 who + quote 的规则点，"
                "是人在开发时已经表过态的——对应的期望字段写 confirmed_by=who、confirm_quote=quote、ref='变更情报 <id>'，不再进待确认（这是 confirmed_by 唯一允许 AI 代填的情况，"
                "quote 必须原样照抄变更情报里的原话）；from=ai / ticket / port 的照常按配置表 → 原作 → 实现取依据；c) review / not_done / needs 照搬进情报对应位置；"
                "d) 情报顶层写 change_notes: [用到的变更情报 id]。然后跑 change_notes.check 里的命令查漏（把 <上一个发版点> 换成实际的 tag / 提交）："
                "gaps 是没有变更情报的提交，这部分照老办法读 diff 反推，并在 summary 里列出哪些工单 / 提交缺变更情报。",
                "已有情报的需求（groups[].base 不为空）：以 feature_brief(project, 需求, version) 返回的情报为底，只改本版本变化的部分；本版本删掉的玩法对应的老用例 id 写进 removes。",
                f"先补基础情报（必做）：本需求改动或依赖的老功能（玩法、界面、系统、活动），在 base_features 里没有的，先按同一个 skill 给它生成基础情报，"
                f"写到 base_dir/<功能名>.json。基础情报描述上一次发版时的样子：期望依据同上（配置表 / 实现基线）；读代码优先用上一个发版 tag 的版本（git tag / git log），"
                f"拿不到就用当前代码，并在 doc 注明「按当前代码生成，可能已含 {j.get('version')} 的改动，待核对」。status=draft、confirmed_by 留空，"
                f"加 generated_by_job='{j['id']}'、generated_for='{j.get('version')}'。本需求本身是全新功能的不用补（它的用例测试通过后自动成为基础情报）。"
                "补完再做下面的跨版本影响扫描，这样才扫得到这些老功能的用例。",
                f"跨版本影响（必做）：每个需求情报写 touches（改动的配置表 / UI 路径 / 成员 / 关键词），再调 feature_list(project='{j['project']}', version='{j.get('version')}', impact=true)；"
                "真会受本版本改动影响的老用例，按本版本规则改写后直接加进本版本该需求的 test_points（note 写由哪条老用例改写、为什么），"
                "和本版本冲突的老规则写进 inconsistencies（老说明书口径过期的 kind=stale_doc）。inconsistencies " + INC_KINDS_GUIDE + "。不改基础说明书和其他版本的情报。",
                "移植功能（需求说明是「照搬 / 移植自 <原作>」，或 intel_sources.port_sources 里有原作）：期望类待确认项先回原作核实——"
                "读原作的代码 / 配置表 / 情报（原作也接了 device-qa 的直接 feature_brief(原作项目, 功能)），核实到的写 source='port'、ref='<原作> <文件:行 / 表.字段 / 情报字段>'，"
                "用例 expect.from_port 写同样的 ref；原作也查不到、或本项目需求明确改了原作的，才留给策划。原作和本项目配置 / 代码说法不同、本项目又没说明要改的写进 inconsistencies（kind=conflict，写明原作依据）。",
                "这一步只出草稿：每份需求情报写 stage='draft'。期望待定的用例照样写，expect 写 from_field（指向它依赖的期望字段名）或 from_resolution（指向它依赖的不一致 item），"
                "策划确认 / 定夺后用例判据自动升级；定稿任务再按最终期望补全。不要自己写 confirmed_by，不要写 stage='final'。"
                "草稿阶段就能开测：有依据的用例照常判结论，只有挂在待确认项上的用例先记观察，所以能落到配置表 / 原作 / 实现基线的期望不要偷懒写成 from_field。"
                "以实现为准的字段（source=impl）不算待确认，待确认只剩没依据的字段、标了 review 的字段和 conflict / impl_issue 不一致。",
                "全部写完调 qa_job(op='finish', summary=…)，summary 按 version-intel-workflow.md §4 写，**待确认项单独成节、逐条列**："
                "每条写需求、字段或不一致项、各方说法与出处、该谁确认（策划 / 程序 / 原作已核实）。QA 会在控制台「待策划确认」发给策划，清零后建「定稿情报与用例」任务出最终版。"]
    dev = f"serial={j['serial']}" if j.get("serial") else "不指定设备（自动挑空闲的）"
    return [f"这是「执行测试」任务：项目 {j['project']}" + (f" 版本 {j['version']}" if j.get("version") else "") + f"，共 {len(j['items'])} 个测试用例。",
            f"先 guide(topic='feature_test') 看测试流程与红线；session_open(project='{j['project']}', {dev}, test_account={bool(j.get('test_account'))})。",
            ("设备要求：" + (f"只用 {PLATFORMS[j['platform']]} 设备；" if j.get("platform") else "")
             + (f"手机上装的包版本必须是 {j['version']}（session_open 会核对，对不上返回 version_mismatch，结论也记不进任务）——换设备或装对的包，不要硬测。"
                if j.get("version") and j.get("kind") in VERSION_LOCKED else "")) if (j.get("platform") or (j.get("version") and j.get("kind") in VERSION_LOCKED)) else "",
            "本次测试的全部情报都在返回里：version_info 是版本背景；每个 groups[].brief 是该需求的完整情报（规则字段带 basis、入口、造数 setup、"
            "探针 probes、observe_logs、BI、known_limits、inconsistencies），groups[].test_points 是要执行的用例。先通读每个需求的 brief 再动手，"
            "期望只按 brief 和用例判（rule 是判定红线），不用再去翻别的版本或基础说明书。",
            "按 groups 逐个需求、逐个测试用例执行：用例的 setup / steps / observe / expect / basis 都在 test_points 里。",
            "每个用例得出结论立刻 qa_record（id=用例 id，feature=需求名；job_id 会自动带上），用例 basis 是 confirmed / config / port / impl 的必须判 pass / fail / mismatch（不要因为个别含义待确认就记 observe，照依据判、note 写明）；只有 basis=explore（没有依据）的期望才记 observe——观察到的表现和情报对这条用例的描述逐项对得上时带 matches_intel=true（基础说明书据此跟上本版本），对不上记 mismatch；"
            "observe 的 actual 只写看到的事实，策划会据此确认期望（控制台「待确认」里自动列出）；"
            "**工具和桥能做到的都由你测完，不留给人**：用例里的分支 / 边界 / 时间点 / 每一行每一格，只要能用改时间（qa_time）、GM 造数、探针、日志、BI（qa_events）、断网（qa_network）、"
            "重启（app_control）、逐个核对做到，就当场测完再记，不许写成「待补测」，也不许只测一行 / 一格就收工；"
            "确实做不到的部分（缺测试能力、只能人眼判断）才写进 uncovered（写清是什么、为什么做不到），并且必须带 needs=['能力名']（只能人眼的写 manual:原因）——"
            "qa_record 会按本次会话具备的能力核对，needs 没写或列的能力其实都具备会被打回，要求补测；核对通过的进控制台「待补测」交 QA；"
            "fail / mismatch / blocked 要带 owner_role（dev 程序 / planner 策划 / art 美术 / qa QA）和 owner_reason，提单时按它指派给对应岗位。",
            "人工清单：test_points 里带 manual 的用例缺测试能力（杀进程 / 断网 / 沙盒支付 / 新号 / 另一种包 / 真实对局…，manual_list 是汇总），**不要尝试执行**，"
            "直接 qa_record(verdict='skip', id, feature, title, note='转人工')，控制台自动归进人工清单交 QA 手测。"
            "用例的 needs_how 写了这条用例要用的能力在本项目怎么做（比如假支付 GM），照着做；返回的 capabilities 是本项目额外具备的能力。"
            "断网类用例：能力里有 offline 时用 qa_network(op='offline') 断网、测完 op='online' 恢复（关会话也会自动恢复）。",
            "自校准（不要一卡住就记 blocked）：用例的操作信息是读代码写的，可能和真机对不上。入口节点找不到、GM 成员名不对、探针读不出、观察点不存在时——"
            "先自己修：ui_tree / gm_list / qa_probes 在真机上找到对的写法，改情报文件（路径是 groups[].brief.path，保留原格式，只改 entry / in_level_ui 等入口和 UI 节点路径、"
            "setup 造数步骤、probes 探针表达式、test_points 的 steps / observe / setup，真机核对过的标 source='device'；**不许改**期望类字段的 value / source / ref / confirmed_by "
            "和 test_points 的 expect / confirmed_by / id），然后照修好的继续把这条用例测完、照常判结论，qa_record 时带 fixed=['改了什么']。"
            "修好的情报下一次直接可用，不用人再处理。",
            "确实测不了的才记 blocked，并且必须说明是哪一种：a) 缺测试能力（真实对局、沙盒支付、新号、另一种包…）→ qa_record(verdict='blocked', needs=['能力名'])，"
            "工具会把 needs 写进用例并归进人工清单，下次开测前自动转人工；b) 试过修但修不了 → note 写清试了什么、看到了什么、卡在哪一步；"
            "c) 环境问题（设备、包、账号状态）→ 先自己恢复（qa_settle 清场、app_control 重启、换造数办法）再试一次，还不行才记。",
            "待定用例：带 pending_on 的用例期望还挂在待确认项上（策划 / 程序没答复），照常执行、只记 observe 写清看到的事实；待确认项解决后判据自动升级，不用重写用例。"
            "其余用例不受草稿影响，照依据判结论。",
            "qa_record 返回 job_status=cancelled 时立刻停止。",
            "全部做完：session_close，再 qa_job(op='finish', job_id, summary=简要结论：通过 / 失败 / 不一致 / 受阻各几条、关键问题)。"]


def progress(j, rows=None):
    """台账里带这个 job_id 的结论 → 每个用例最新结论。干跑任务不进台账：进度取用例上的 dryrun 标记。"""
    if j.get("kind") == "dryrun":
        import dryrun as DR
        return DR.progress(j)
    rows = rows if rows is not None else [r for r in R.ledger() if r.get("job_id") == j["id"]]
    latest = {}
    for r in sorted(rows, key=lambda r: r.get("t") or 0):
        latest[(r.get("feature"), r.get("id"))] = r
    done = {}
    if j.get("kind") == "custom":   # 检查项是 AI 自己拆的：记过结论的就是全部
        for (f, i), r in latest.items():
            done[f"{f}/{i}"] = {"verdict": r.get("verdict"), "uid": r.get("uid"), "t": r.get("t"), "session_id": r.get("session_id")}
    for it in j["items"]:
        r = latest.get((it["feature"], it.get("id")))
        if r:
            done[f"{it['feature']}/{it.get('id')}"] = {"verdict": r.get("verdict"), "uid": r.get("uid"), "t": r.get("t"), "session_id": r.get("session_id")}
    counts = {}
    for v in done.values():
        counts[v["verdict"]] = counts.get(v["verdict"], 0) + 1
    extra = [] if j.get("kind") == "custom" else \
        [r.get("uid") for k, r in latest.items() if not any((it["feature"], it.get("id")) == k for it in j["items"])]
    return {"total": len(done) if j.get("kind") == "custom" else len(j["items"]), "done": len(done), "counts": counts, "items": done, "extra": extra,
            "sessions": sorted({r.get("session_id") for r in rows if r.get("session_id")})}


def session_linked(j, meta, ledger_sids=()):
    """会话是否属于这个测试任务：开会话 / 领任务时登记了 job_id；或这个会话里记过带该任务的结论；
    或（老会话没登记时）由领取任务的同一个 AI 进程在领取前后打开、任务结束前开始。"""
    if meta.get("job_id"):
        return meta["job_id"] == j["id"]
    if meta.get("session_id") in ledger_sids:
        return True
    c = j.get("claimed") or {}
    if not c.get("pid") or meta.get("pid") != c["pid"] or meta.get("host") != c.get("host") or meta.get("project") != j.get("project"):
        return False
    st, ct = meta.get("started") or 0, c.get("t") or 0
    # 领取前 10 分钟内开的、领取时还开着的会话，或领取后、任务结束前开的会话
    return st >= ct - 600 and (not meta.get("closed_at") or meta["closed_at"] >= ct) and (not j.get("finished") or st <= j["finished"])


def sessions_of(j, sessions, rows=None):
    """任务关联的会话（新的在前），sessions 为 record.list_sessions() 的结果。"""
    sids = {r.get("session_id") for r in (rows or []) if r.get("session_id")}
    return [m for m in sessions if session_linked(j, m, sids)]


def state(j):
    """给控制台：任务状态 + 拉起的 AI 进程是否还活着。"""
    run = j.get("runner") or {}
    alive = C.pid_alive(run["pid"]) if run.get("pid") and run.get("host") == R.HOST else None
    cl = j.get("claimed") or {}
    claimer_dead = j["status"] == "running" and cl.get("host") == R.HOST and cl.get("pid") and not C.pid_alive(cl.get("pid"))
    # 断开：任务还挂着「AI 执行中」，但本机上执行它的 AI 进程（拉起的 / 领取的）都已退出——没人在跑了
    orphaned = bool(j["status"] in ACTIVE and ((run.get("pid") and alive is False) or (not (run.get("pid") and alive) and claimer_dead)))
    note = None
    if j.get("shared"):
        note = f"这是 {j.get('tester') or '同事'} 在 {j.get('machine') or '别的机器'} 上跑的任务，从测试数据仓库同步过来，只能查看"
    elif j["status"] in ACTIVE and run.get("pid") and alive is False:
        note = "拉起的 AI 进程已经退出，但任务没收尾：看运行日志，可以「重新拉起 AI」继续（已记的结论保留），或取消"
    elif j["status"] == "running" and not (run.get("pid") and alive) and claimer_dead:
        note = "领取这个任务的 AI 进程已经退出（会话断了），任务没收尾：可以「拉起 AI 继续」或把提示词发给任意 Agent 接着跑（已记的结论保留，只测没出结论的用例），或取消"
    elif j["status"] == "waiting":
        note = "AI 已执行完，但还有问题没回归闭环（没提单 / 没修 / 回归没通过 / 回归任务没结束），见下方用例表「没闭环」筛选：全部关闭、标「不是问题 / 重复」后自动转「已完成」"
    elif j["status"] == "queued" and not run:
        note = "等待 AI 领取：在任意接了 device-qa 的 Agent 里发送下面的提示词，或在 设置 → 全局设置 配置「AI 启动命令」后点「开始测试」"
    return {"runner_alive": alive, "orphaned": orphaned, "note": note}


# ---------------------------------------------------------------- 拉起 Agent
def prompt(j):
    what = KINDS.get(j["kind"], "执行测试")
    if j["kind"] == "dryrun":
        return (f"用 device-qa MCP {what}：调用 qa_job(op=\"next\", job_id=\"{j['id']}\") 领取任务（项目 {j['project']}，版本 {j.get('version')}，"
                f"{len(j['items'])} 条用例），严格按返回的 instructions 逐条干跑：只核对入口、造数、探针、观察点走不走得通，不判对错、不调 qa_record；"
                "走不通的修情报的操作信息，结果用 qa_job(op=\"dryrun_apply\") 回写，最后 qa_job(op=\"finish\") 收尾。不要问我问题。")
    if j["kind"] in ("brief", "refresh", "finalize"):
        return (f"用 device-qa MCP {what}：调用 qa_job(op=\"next\", job_id=\"{j['id']}\") 领取任务（项目 {j['project']}，版本 {j.get('version')}，"
                f"{len(j['items'])} 个需求），严格按返回的 instructions 写情报，最后 qa_job(op=\"finish\") 收尾。不要问我问题；"
                "拿不准的写进待确认，不要自己下结论。")
    if j["kind"] == "confirm":
        return (f"用 device-qa MCP {what}：调用 qa_job(op=\"next\", job_id=\"{j['id']}\") 领取任务（项目 {j['project']}，版本 {j.get('version')}），"
                "读懂策划对待确认单的答复，用 qa_job(op=\"confirm_apply\") 回写情报，最后 qa_job(op=\"finish\") 收尾。"
                "不要问我问题；只回写策划明确表态的，拿不准的写进 finish 的 summary。")
    return (f"用 device-qa MCP {what}：调用 qa_job(op=\"next\", job_id=\"{j['id']}\") 领取任务（项目 {j['project']}"
            + (f"，版本 {j['version']}" if j.get("version") else "")
            + ("，按测试目标自己拆检查项" if j["kind"] == "custom" else "，读策划答复回写情报" if j["kind"] == "confirm" else f"，{len(j['items'])} 项")
            + "），严格按返回的 instructions 逐条执行，"
            "每个测试用例用 qa_record 记录结论，最后 qa_job(op=\"finish\") 收尾。不要问我问题；遇到需要人处理的（锁屏、没有设备、没有依据）"
            "记 blocked 并写清原因后继续下一条。")


def launch(job_id):
    """按设置里的 agent_command 拉起一个 Agent 进程去领这个任务。命令里的 {prompt} 换成提示词（作为一个参数），{job} 换成任务 id。"""
    cmd = (SET.get("agent_command") or "").strip()
    if not cmd:
        raise JobError("没有配置「AI 启动命令」：到 设置 → 全局设置 填，例如 claude -p {prompt} --allowedTools mcp__device-qa；"
                       "或者把提示词发给任意接了 device-qa 的 Agent")
    j = get(job_id)
    if j["status"] not in ACTIVE:
        raise JobError(f"任务状态是「{STATUS.get(j['status'])}」，不能开始")
    run = j.get("runner") or {}
    if run.get("pid") and run.get("host") == R.HOST and C.pid_alive(run["pid"]):
        raise JobError(f"已经有 AI 进程（pid {run['pid']}）在执行这个任务")
    p = prompt(j)
    try:
        parts = shlex.split(cmd, posix=not C.IS_WIN)
    except ValueError as e:
        raise JobError(f"AI 启动命令解析不了：{e}")
    if not any("{prompt}" in x for x in parts):
        parts.append("{prompt}")
    argv = [x.replace("{prompt}", p).replace("{job}", j["id"]) for x in parts]
    exe = C.exe(argv[0]) or argv[0]
    cwd = SET.get("agent_cwd") or ""
    if not cwd:
        try:
            cwd = P.project_root(P.load(j["project"])) or ""
        except Exception:  # noqa: BLE001
            cwd = ""
    cwd = cwd if cwd and os.path.isdir(cwd) else os.path.expanduser("~")
    log = os.path.join(jobs_dir(), j["id"] + ".log")
    env = dict(os.environ, DEVICE_QA_JOB=j["id"])
    kw = {"creationflags": 0x00000200 | 0x08000000} if C.IS_WIN else {"start_new_session": True}   # 新进程组 / 不弹窗
    with open(log, "ab") as lf:
        lf.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 启动：{cmd}\n工作目录：{cwd}\n\n".encode("utf-8"))
        lf.flush()
        try:
            proc = subprocess.Popen([exe] + argv[1:], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, **kw)
        except OSError as e:
            raise JobError(f"启动失败：{e}（命令 {argv[0]} 在 PATH 里吗？）")
    with _lock():
        j = get(job_id)
        j["runner"] = {"pid": proc.pid, "host": R.HOST, "cmd": cmd, "cwd": cwd, "log": log, "started": round(time.time(), 3)}
        j["events"].append({"t": time.time(), "what": f"拉起 AI 进程 pid {proc.pid}"})
        _save(j)
    return j


def log_tail(j, n=20000):
    p = (j.get("runner") or {}).get("log")
    if not p or not os.path.isfile(p):
        return ""
    with open(p, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - n))
        return f.read().decode("utf-8", "replace")
