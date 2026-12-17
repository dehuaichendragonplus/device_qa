#!/usr/bin/env python3
"""读项目配置（profile，三层：桥协议 / 框架层（多个项目共用的 SDK）/ 项目层），处理 extends。

合并规则：extends 里的配置按顺序先合并，自己的最后合并；字典逐键深合并，其余（列表、标量）整体覆盖。
`doc` / `layer` / `name` / `extends` / `root` 这类元信息不往下传。

配置目录查找顺序（先找到先用，见 profile_dirs）：
  1. 环境变量 DEVICE_QA_PROFILES（多个用 os.pathsep 分隔）；
  2. 当前工作目录所在 git 仓库里的约定位置 PROJECT_PROFILE_DIRS（MCP 服务由 Claude Code 在项目目录里拉起，零配置即可找到）；
  3. 配置仓库（多项目共用一个仓库，见 profile_repos）里每个含 .device-qa-root 的 <项目>/profiles：
     环境变量 DEVICE_QA_PROFILE_REPOS（os.pathsep 分隔）+ 默认目录 $DEVICE_QA_HOME/profile-repos/ 下的每个仓库
     （qa_setup.py install 克隆到这里）；
  4. 本仓库 profiles/（只放框架层这类跨项目共用的配置）。
项目根（配置表、Unity 工程、功能说明书扫描路径都相对它）：配置里的 `root`（相对配置文件所在目录），
没写就沿配置目录的逻辑路径（不解析软链）往上找第一个含 .device-qa-root 或 .git 的目录。见 project_root。
extends 先在本配置文件同目录找，找不到再按查找顺序找（多项目各带同名框架层时互不串用）。
"""
import functools
import json
import os
import re
import subprocess
import time
import compat as C  # noqa: E402
import settings as SET  # noqa: E402

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(TOOL_DIR, "profiles")
PROJECT_PROFILE_DIRS = (os.path.join(".device-qa", "profiles"), os.path.join("Tools", "device_qa", "profiles"))
_META = ("doc", "layer", "name", "extends", "root")


@functools.lru_cache(maxsize=64)
def _git_top(path):
    d = path if os.path.isdir(path) else os.path.dirname(path)
    try:
        r = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, **C.TEXT, timeout=10)
        return os.path.abspath(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    except Exception:  # noqa: BLE001
        return None


def profile_dirs(cwd=None):
    """配置目录列表（先找到先用）：DEVICE_QA_PROFILES → 当前 git 仓库的约定位置 → 本仓库 profiles/。"""
    dirs = list(SET.get("profiles"))
    dirs = [os.path.abspath(os.path.expanduser(d)) for d in dirs]
    if not SET.get("no_autodiscover"):
        top = _git_top(os.path.abspath(cwd or os.getcwd()))
        if top and top != _git_top(TOOL_DIR):
            dirs += [os.path.join(top, rel) for rel in PROJECT_PROFILE_DIRS if os.path.isdir(os.path.join(top, rel))]
    for repo in profile_repos():
        dirs += repo_profile_dirs(repo)
    out, seen = [], set()
    for d in dirs + [PROFILE_DIR]:
        real = os.path.realpath(d)   # 项目里的 profiles 软链和配置仓库里的同一目录只算一次
        if real not in seen:
            seen.add(real)
            out.append(d)
    return out


ROOT_MARKER = ".device-qa-root"


def _logical_root(base):
    """沿配置目录的逻辑路径（不解析软链）往上找，第一个含 ROOT_MARKER 或 .git 的目录。

    不用 `git rev-parse`：它会先解析软链。项目仓库里的 profiles 若是指向公共配置仓库的软链，
    git 会把项目根认成配置仓库；按逻辑路径找则仍是项目仓库根。配置仓库里每个项目目录放一个
    ROOT_MARKER 空文件，直接从配置仓库加载时项目根就是该目录（配置表等按原相对路径放在它下面）。"""
    d = os.path.abspath(base)
    while True:
        if os.path.exists(os.path.join(d, ROOT_MARKER)) or os.path.exists(os.path.join(d, ".git")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def state_dir():
    """进程间协调与本机状态目录（与 session.STATE_DIR 同一规则）。"""
    return os.path.abspath(os.path.expanduser(os.environ.get("DEVICE_QA_HOME") or "~/.device-qa"))


def default_repo_home():
    """qa_setup.py install 克隆配置仓库的默认位置；这里的每个子目录都当配置仓库扫描。"""
    return os.path.join(state_dir(), "profile-repos")


def profile_repos():
    """配置仓库列表：DEVICE_QA_PROFILE_REPOS（os.pathsep 分隔）在前，默认目录下的子目录在后（按名字排序）。"""
    repos = [os.path.abspath(os.path.expanduser(d)) for d in SET.get("profile_repos")]
    home = default_repo_home()
    if os.path.isdir(home):
        repos += [os.path.join(home, d) for d in sorted(os.listdir(home))
                  if not d.startswith(".") and os.path.isdir(os.path.join(home, d))]
    out, seen = [], set()
    for r in repos:
        real = os.path.realpath(r)   # 默认目录里常是指向同一仓库的软链，按真实路径去重
        if real not in seen:
            seen.add(real)
            out.append(r)
    return out


def repo_profile_dirs(repo):
    """一个配置仓库里的项目配置目录：每个含 ROOT_MARKER 且有 profiles/ 的一级子目录。"""
    if not os.path.isdir(repo):
        return []
    return [os.path.join(repo, d, "profiles") for d in sorted(os.listdir(repo))
            if os.path.isfile(os.path.join(repo, d, ROOT_MARKER)) and os.path.isdir(os.path.join(repo, d, "profiles"))]


def _git(repo, *args, timeout=30):
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, **C.TEXT, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None


STALE_HOURS = 24


def repo_info(repo):
    """配置仓库的版本信息（不联网）：当前提交、上次拉取时间、按上次拉取看是否落后远端、VERSION.json。"""
    info = {"repo": repo}
    head = _git(repo, "log", "-1", "--format=%h %ci")
    if head is None:
        info["git"] = False
        return info
    info["head"], info["head_time"] = head.split(" ", 1)
    # 一次 status 拿分支、落后数（按上次拉取时的远端）、本地改动
    st = (_git(repo, "status", "--porcelain", "-b") or "").splitlines()
    if st and st[0].startswith("## "):
        hdr = st[0][3:]
        info["branch"] = hdr.split("...")[0].split(" ")[0]
        m = re.search(r"behind (\d+)", hdr)
        if "..." in hdr:
            info["behind"] = int(m.group(1)) if m else 0
        st = st[1:]
    if st:
        info["local_changes"] = len(st)
    gd = os.path.join(repo, ".git")
    if os.path.isfile(gd):                      # 工作树 / 子模块：.git 是指向真实目录的文件
        with open(gd, encoding="utf-8") as f:
            line = f.read().strip()
        gd = os.path.join(repo, line[len("gitdir:"):].strip()) if line.startswith("gitdir:") else None
    # 上次和远端同步：拉取写 FETCH_HEAD；刚克隆还没拉过时用 HEAD 的 reflog（克隆时写入）
    stamps = [os.path.getmtime(f) for f in (os.path.join(gd, "FETCH_HEAD"), os.path.join(gd, "logs", "HEAD"))
              if gd and os.path.isfile(f)]
    if stamps:
        t = max(stamps)
        info["last_pull"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
        info["hours_since_pull"] = round((time.time() - t) / 3600, 1)
    vp = os.path.join(repo, "VERSION.json")
    if os.path.isfile(vp):
        try:
            with open(vp, encoding="utf-8") as f:
                info["version"] = json.load(f)
        except ValueError:
            pass
    stale = []
    if info.get("behind"):
        stale.append(f"落后远端 {info['behind']} 个提交")
    if info.get("hours_since_pull") is None or info["hours_since_pull"] > STALE_HOURS:
        stale.append("超过 %d 小时没拉取" % STALE_HOURS if info.get("hours_since_pull") is not None else "没有拉取记录")
    if stale:
        info["stale"] = "；".join(stale) + f"。先运行 python3 {os.path.join(TOOL_DIR, 'qa_setup.py')} update"
    return info


def _repo_of(profile_dir):
    for repo in profile_repos():
        if os.path.abspath(profile_dir) in [os.path.abspath(d) for d in repo_profile_dirs(repo)]:
            return repo
    return None


def project_root(prof):
    """项目根目录：配置里的 root（相对配置文件目录，可写绝对路径）→ 沿配置目录逻辑路径往上第一个含
    .device-qa-root 或 .git 的目录 → 配置文件所在 git 仓库根 → 配置文件目录。"""
    base = prof.get("_dir") or os.getcwd()
    root = prof.get("_root")
    if root:
        return os.path.abspath(os.path.join(base, os.path.expanduser(root)))
    return _logical_root(base) or _git_top(base) or base


def default_project():
    """命令行没给 --profile 时用：环境变量 DEVICE_QA_PROJECT；否则可用项目恰好只有一个就用它；都不满足返回 None。"""
    env = SET.get("default_project")
    if env:
        return env
    projs = [p for p in list_projects() if not p.get("error")]
    return projs[0]["name"] if len(projs) == 1 else None


def require_project(name=None):
    name = name or default_project()
    if not name:
        names = ", ".join(p["name"] for p in list_projects() if not p.get("error")) or "（无）"
        raise SystemExit(f"没指定项目：用 --profile <项目> 或环境变量 DEVICE_QA_PROJECT。当前能找到的项目：{names}")
    return name


def _path(name_or_path):
    if os.path.isfile(name_or_path):
        return name_or_path
    fn = name_or_path if name_or_path.endswith(".json") else name_or_path + ".json"
    tried = []
    for d in profile_dirs():
        p = os.path.join(d, fn)
        if os.path.isfile(p):
            return p
        tried.append(p)
    raise FileNotFoundError(f"找不到配置 {name_or_path}（查过 {', '.join(tried)}）")


def list_projects():
    """可以开会话的项目：带 package 的配置（第 2 层框架配置没有包名，不算项目）。返回 [{name, package, path}]。"""
    out, seen = [], set()
    for d in profile_dirs():
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            name = fn[:-5] if fn.endswith(".json") else None
            if not name or name in seen:
                continue
            seen.add(name)
            try:
                prof = load(os.path.join(d, fn))
            except Exception as e:  # noqa: BLE001
                out.append({"name": name, "path": os.path.join(d, fn), "error": str(e)})
                continue
            if prof.get("package"):
                e = {"name": prof["name"], "package": prof["package"], "path": os.path.join(d, fn),
                     "adapter": (prof.get("bridge") or {}).get("adapter"), "allow_write": bool(prof.get("allow_write"))}
                repo = _repo_of(d)
                if repo:
                    e["profile_repo"] = repo
                out.append(e)
    return out


def _merge(base, over):
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(name_or_path, _seen=None):
    """返回合并后的配置字典；额外带 `_chain`（实际合并的配置名，基础在前）。"""
    _seen = _seen or []
    path = _path(name_or_path)
    if path in _seen:
        raise ValueError("配置 extends 成环：" + " → ".join(_seen + [path]))
    with open(path, encoding="utf-8") as f:
        own = json.load(f)
    merged, chain = {}, []
    here = os.path.dirname(os.path.abspath(path))
    for parent in own.get("extends") or []:
        # 先找同目录：多个项目各带一份同名框架层（如 dragonplus-sdk）时，不能串用别的项目目录里的那份
        sib = os.path.join(here, parent if parent.endswith(".json") else parent + ".json")
        p = load(sib if os.path.isfile(sib) else parent, _seen + [path])
        chain += [c for c in p.pop("_chain") if c not in chain]
        p.pop("_dir", None)
        p.pop("_root", None)
        merged = _merge(merged, p)
    merged = _merge(merged, {k: v for k, v in own.items() if k not in _META})
    merged["name"] = own.get("name") or os.path.splitext(os.path.basename(path))[0]
    merged["_chain"] = chain + [merged["name"]]
    merged["_dir"] = os.path.dirname(os.path.abspath(path))   # 项目根按"最外层"配置文件的位置解析
    merged["_root"] = own.get("root")
    return merged


# ---------------------------------------------------------------- 功能说明书 feature_brief（docs 09 §14）
# 路径：<配置目录>/features/<项目>/<功能>.json，配置目录查找规则同 profile。
# 字段值两种写法：直接写值（basis=plain，按未确认对待）；或 {"value": …, "source": requirement|config|impl|code|device|port,
# "confirmed_by": "确认人", "ref": "依据（表名+行 / 需求章节）", "impl_note": "代码里的实现（只作参考）",
# "review": {"reason": "为什么要人看", "owner": "planner|dev|qa", "kind": "residue|money|self_conflict|port_diff|pending_req"}}。
# basis：confirmed_by 非空 → confirmed（人确认过，可当期望值判通过 / 失败）；
#        source=config 且 ref 写明表 / 字段 → config（期望值就是配置表里的值，可判"与配置表一致 / 不一致"；
#        字段含义若是按字段名推断的，报告里要注明"含义待策划确认"）；
#        source=port 且 ref 指向原作的代码 / 配置 / 实机证据 → port（移植功能回原作核实过，期望就是原作的表现，可判「与原作一致 / 不一致」）；
#        source=impl 且 ref 指到代码行 → impl（实现基线：以当前实现为准，可判「与实现基线一致 / 不一致」，
#        是回归口径，不证明需求本身对；需求多轮迭代、文档常是中间稿时的默认依据）；
#        其余 → unconfirmed / plain（只能当实现参考，测试点标「探索」）。
# review：字段带 review 且没人确认 → 不管 basis 是什么都计入待确认（测试残留、钱 / 奖励 / 概率口径、实现自相矛盾、
#        与原作不同等必须有人看一眼的）；owner 决定交给谁（默认策划）。
# 两个特殊字段：
#   test_points：结构化测试点列表，每条 {id, title, kind, setup, steps, observe, expect, ref, confirmed_by, note}，
#                逐条算 basis（confirmed_by 非空 → confirmed；expect.from_config 有表名和字段 → config；
#                expect.from_port 有 ref → port；expect.from_impl 有 ref → impl；expect.from_resolution 写的不一致 item 已被策划定夺 → confirmed；expect.from_field 指向的期望字段已是 confirmed / port / config / impl → 跟它一级；否则 explore）。
#   stage：版本需求情报的阶段，draft（收集中，还有待确认项）/ final（待确认项清零后定稿）；不写按 final（老情报）。
#   probes：功能专属的数值探针 {名字: {"reflect": 表达式}}，qa_probes(feature=...) 时和项目探针合并读取（只读观察，不是期望）。
_FEATURE_META = ("name", "title", "project", "doc", "status", "updated", "schema", "version",
                 "updated_in", "carried_from", "refreshed", "history", "removes", "generated_by_job", "generated_for", "stage", "finalized", "finalized_by",
                 "basis", "dryrun", "change_notes", "inherited")   # 来历 / 合并记录，不是要确认的字段
_FEATURE_SPECIAL = ("test_points", "probes", "touches")
FEATURE_RULE = ("期望值判据：basis=confirmed（人确认）可判通过 / 失败；basis=config（期望取自配置表，ref 指明表 / 行 / 字段）"
                "可判「与配置表一致 / 不一致」，须先用 config_table 读出实际表值再比，字段含义是推断的要在报告注明「含义待策划确认」；"
                "basis=port（移植功能回原作核实过，ref 指向原作的代码 / 配置 / 实机证据）可判「与原作一致 / 不一致」，结论里写明原作依据；"
                "basis=impl（实现基线，ref 指到代码行）可判「与实现基线一致 / 不一致」：一致只说明行为没变、和代码写的一样，不证明需求对；"
                "不一致说明真机表现和代码写法对不上（配置没生效、界面显示和逻辑不符等）或行为变了，结论写明代码出处；"
                "basis=unconfirmed / plain / explore 只能当实现参考，对应测试点标「探索」，只写观察到什么，不判对错。")


# 字段分两类：期望类（开启条件 / 规则 / 数值 / 奖励 / 购买…，要策划确认才能判通过 / 失败）和操作类（怎么进、怎么造数、去哪看，
# 跑一遍就知道对不对，不交策划确认，不计入「待确认」）。没列出来的字段一律按期望类，宁可多报不漏报。
REFERENCE_FIELDS = frozenset(("docs", "entry", "setup", "config_tables", "observe_logs", "known_limits", "bi", "cases",
                              "states", "screens", "hall_entries", "gm_categories", "release_switches"))
_REFERENCE_SUFFIX = ("_note", "_ui", "_doc")


def field_kind(key, value=None):
    """expect（期望类）/ reference（操作类）/ inconsistency（不一致清单本身）。"""
    if key == "inconsistencies":
        return "inconsistency"
    if key in REFERENCE_FIELDS or key.endswith(_REFERENCE_SUFFIX):
        return "reference"
    if isinstance(value, dict) and value.get("source") == "device":   # 真机跑出来的只能是“怎么操作”
        return "reference"
    return "expect"


# 不一致分类（kind）：blocking 的（conflict 交策划、impl_issue 交程序）计入待确认、阻塞定稿；其余各有去处，不打扰人。
# 条目可写 owner（planner / dev / qa）改交给谁，不写按分类默认。
INCONSISTENCY_KINDS = {
    "conflict": {"label": "需策划定夺", "owner": "planner", "blocking": True,
                 "hint": "文档 / 工单比实现新（可能没做完）、工单问题没答复、与原作不同又没说明要改，测试结果只能判「不一致」"},
    "impl_issue": {"label": "实现存疑", "owner": "dev", "blocking": True,
                   "hint": "实现自相矛盾、疑似测试残留 / 临时写法、配置填了代码又写死兜底，交程序确认是否有意"},
    "defaulted": {"label": "默认结论", "owner": "planner",
                  "hint": "文档 / 工单和实现说法不同，但对应工单已关闭 / 已验收：按仓库里现成的一方（代码或配置）走，只通知不阻塞；不同意在「待确认」里否决"},
    "doc_outdated": {"label": "文档过时", "owner": None, "hint": "文档 / 工单早于实现的改动，以实现为准，仅备注两边说法"},
    "stale_doc": {"label": "说明书过期", "owner": "qa", "hint": "device-qa 自己的基础说明书 / app_map / 老用例口径过期，用例测通后随基础说明书合入更新"},
    "config_unused": {"label": "配置冗余", "owner": "dev", "hint": "配置表有、代码不读或数据形态异常，交程序确认是否清理"},
    "note": {"label": "备注", "owner": None, "hint": "三方其实一致，或只是配置表没有对应字段，仅作背景说明"},
}


DEFAULT_CHOICES = ("code", "config")   # 默认结论只能取仓库里现成的一方


def inconsistency_default(item):
    """conflict 条目写了 default（"code" / "config"，或 {choice, why}）→ 默认结论取哪一方；没写、写了别的、或标了 hold 的返回 None。
    默认结论 = 不等人答复就按这一方走（用例判据跟着升到 impl / config），只通知；策划不同意可以在待确认里否决（照常定夺）。"""
    if not isinstance(item, dict) or item.get("hold"):
        return None
    d = item.get("default")
    c = d.get("choice") if isinstance(d, dict) else d
    return c if c in DEFAULT_CHOICES else None


def inconsistency_kind(item):
    """没写 kind 或写错的按 conflict 处理（保守：宁可交策划看一眼）。conflict 带默认结论的归到 defaulted（不阻塞）。"""
    k = item.get("kind") if isinstance(item, dict) else None
    if k == "defaulted":   # 只能由 conflict + default 推出来，不能直接写
        k = "conflict"
    k = k if k in INCONSISTENCY_KINDS else "conflict"
    if k == "conflict" and inconsistency_default(item):
        return "defaulted"
    return k


def inconsistency_list(fields_or_raw):
    """从 load_feature 的 fields 或原始 JSON 取出不一致清单，统一成列表。"""
    v = (fields_or_raw or {}).get("inconsistencies")
    if isinstance(v, dict) and "value" in v:
        v = v["value"]
    if not v:
        return []
    return [x for x in (v if isinstance(v, list) else [v]) if x]


def inconsistency_resolved(item):
    """策划已定夺（confirm.py 回写的 resolution.choice）的不一致不再计数，原文保留备查。"""
    return isinstance(item, dict) and isinstance(item.get("resolution"), dict) and bool(item["resolution"].get("choice"))


BLOCKING_KINDS = tuple(k for k, v in INCONSISTENCY_KINDS.items() if v.get("blocking"))
OWNERS = {"planner": "策划", "dev": "程序", "qa": "QA"}


def inconsistency_owner(item):
    """这条不一致交给谁：条目自己写的 owner 优先，否则按分类默认。"""
    o = item.get("owner") if isinstance(item, dict) else None
    return o if o in OWNERS else INCONSISTENCY_KINDS[inconsistency_kind(item)]["owner"]


def review_of(v):
    """字段的 review 标记 → {reason, owner, kind}；没标返回 None。写成字符串按策划处理。"""
    r = v.get("review") if isinstance(v, dict) else None
    if not r:
        return None
    if isinstance(r, str):
        return {"reason": r, "owner": "planner", "kind": None}
    if isinstance(r, dict):
        return {"reason": r.get("reason") or "", "owner": r.get("owner") if r.get("owner") in OWNERS else "planner", "kind": r.get("kind")}
    return {"reason": str(r), "owner": "planner", "kind": None}


def inconsistency_counts(items):
    """各分类未定夺的条数，另加 resolved（已定夺）、blocking（阻塞定稿的合计）。items 是原文列表。"""
    out = {k: 0 for k in INCONSISTENCY_KINDS}
    out["resolved"] = 0
    for it in items:
        if inconsistency_resolved(it):
            out["resolved"] += 1
        else:
            out[inconsistency_kind(it)] += 1
    out["blocking"] = sum(out[k] for k in BLOCKING_KINDS)
    return out


def open_items(brief):
    """情报里还没解决的待确认项：待确认的期望字段（没有依据的 + 标了 review 没人确认的）+ 没定夺的阻塞类不一致（load_feature 的结果）。"""
    c = brief.get("inconsistency_counts") or {}
    return len(brief.get("unconfirmed") or []) + c.get("blocking", sum(c.get(k, 0) for k in BLOCKING_KINDS))


def feature_dirs(project):
    return [os.path.join(d, "features", project) for d in profile_dirs()]


def list_features(project):
    out, seen = [], set()
    for d in feature_dirs(project):
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".json") or fn[:-5] in seen:
                continue
            seen.add(fn[:-5])
            try:
                f = load_feature(project, fn[:-5])
                out.append({"name": f["name"], "title": f.get("title"), "status": f.get("status"),
                            "confirmed": len(f["confirmed"]), "config": len(f["config"]), "unconfirmed": len(f["unconfirmed"]),
                            "impl": len(f["impl"]), "conflicts": f["inconsistency_counts"]["blocking"], "test_points": f["test_point_basis"], "path": f["path"]})
            except Exception as e:  # noqa: BLE001
                out.append({"name": fn[:-5], "error": str(e), "path": os.path.join(d, fn)})
    return out


def _field_basis(v):
    if v.get("confirmed_by"):
        return "confirmed"
    if v.get("source") == "config" and v.get("ref") and v.get("value") is not None:
        return "config"
    if v.get("source") == "port" and v.get("ref") and v.get("value") is not None:   # 移植功能：回原作核实过
        return "port"
    if v.get("source") == "impl" and v.get("ref") and v.get("value") is not None:   # 实现基线：以当前实现为准
        return "impl"
    return "unconfirmed"


def _point_basis(tp, fields=None, resolved=None, defaulted=None):
    if tp.get("confirmed_by"):
        return "confirmed"
    ex = tp.get("expect") if isinstance(tp.get("expect"), dict) else {}
    fc = ex.get("from_config")
    if isinstance(fc, dict) and fc.get("table") and fc.get("field"):
        return "config"
    fp = ex.get("from_port")
    if isinstance(fp, dict) and fp.get("ref") or isinstance(fp, str) and fp.strip():
        return "port"
    fi = ex.get("from_impl")   # 期望取当前实现（实现基线），ref 指到代码行
    impl = isinstance(fi, dict) and fi.get("ref") or isinstance(fi, str) and fi.strip()
    fr = ex.get("from_resolution")   # 期望来自策划对某条不一致的定夺（resolution 里记了定夺人）
    if isinstance(fr, str) and fr in (resolved or ()):
        return "confirmed"
    if isinstance(fr, str) and fr in (defaulted or {}):   # 不一致按默认结论走：判据取那一方（实现基线 / 配置表），不算人确认
        return "impl" if defaulted[fr] == "code" else "config"
    ff = ex.get("from_field")   # 期望来自本说明书的某个期望字段：字段确认 / 核实了，用例跟着升级
    fb = ((fields or {}).get(ff) or {}).get("basis") if isinstance(ff, str) else None
    if fb in ("confirmed", "port", "config", "impl"):
        return fb
    return "impl" if impl else "explore"


# ---------------------------------------------------------------- 配置表产物
# config_tables 目录下的 *.json，允许分子目录：按文件名查，不同子目录里重名的写 `子目录/表`（如 Game/global），只写表名会报错并列出可用写法。
# 表名写法：`表` 或 `表.节`——文件是对象（如 {"rules": [...], "presetconfig": [...]}）时用 `.节` 取其中一个列表；
# 文件是对象且有 data 列表时 `表` 即取 data；其余对象当单行。
_TABLE_RE = re.compile(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)?")


def config_base(prof):
    rel = prof.get("config_tables")
    return os.path.join(project_root(prof), rel) if rel else None


def _config_index(base):
    """{表名: 路径}, 重名的文件名集合。表名 = 文件名；不同子目录里重名的，表名带上子目录（如 Game/global）。"""
    by_name = {}
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fn in sorted(files):
            if fn.endswith(".json"):
                by_name.setdefault(fn[:-5], []).append(os.path.join(root, fn))
    idx = {}
    for k, paths in by_name.items():
        for p in paths:
            idx[k if len(paths) == 1 else table_path(base, p)] = p
    return idx, {k for k, paths in by_name.items() if len(paths) > 1}


def table_path(base, path):
    """表文件的「子目录/表名」写法。"""
    return os.path.relpath(path, base).replace(os.sep, "/")[:-5]


def config_rows(base, table):
    """读一张表，返回行列表；表不存在抛 FileNotFoundError。table：表名，或 子目录/表名（重名时必须这样写）；对象型文件后面加 .节。"""
    if not _TABLE_RE.fullmatch(table or ""):
        raise ValueError(f"表名只能是字母数字下划线（重名的写 子目录/表，对象型文件可写 表.节）：{table!r}")
    name, _, sect = table.partition(".")
    idx, dup = _config_index(base)
    path = idx.get(name)
    if not path and name in dup:
        same = sorted(k for k in idx if k.rpartition("/")[2] == name)   # 放在根目录的那张，表名就是不带目录的，上面已经取到
        raise ValueError(f"配置目录下有多个 {name}.json，带上子目录指明是哪张：{'、'.join(same)}")
    if not path and "/" in name:   # 不重名的表也允许带子目录
        path = next((p for p in idx.values() if table_path(base, p) == name), None)
    if not path:
        raise FileNotFoundError(f"没有配置表 {name}（目录 {base}）；不带 table 调用可列出全部表名")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if sect:
        if not isinstance(data, dict) or sect not in data:
            raise FileNotFoundError(f"配置表 {name} 没有节 {sect}" + (f"（有 {sorted(data)}）" if isinstance(data, dict) else "（不是对象型文件）"))
        data = data[sect]
    elif isinstance(data, dict):
        data = data.get("data") if isinstance(data.get("data"), list) else [data]
    return data if isinstance(data, list) else [data]


def config_tables(base):
    """列出全部表：[{table, rows, dir, sections?}]。"""
    out = []
    idx, _ = _config_index(base)
    for k, path in sorted(idx.items()):
        e = {"table": k}
        sub = os.path.relpath(os.path.dirname(path), base)
        if sub != ".":
            e["dir"] = sub
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                e["rows"] = len(data)
            elif isinstance(data, dict) and not isinstance(data.get("data"), list) and any(isinstance(v, list) for v in data.values()):
                e["sections"] = {sk: len(sv) for sk, sv in data.items() if isinstance(sv, list)}
            else:
                e["rows"] = len(data["data"]) if isinstance(data, dict) and isinstance(data.get("data"), list) else 1
        except ValueError:
            e["rows"] = None
        out.append(e)
    return out


def _config_refs_check(project, raw):
    """核对说明书引用的配置表 / 字段 / where 键在当前表产物里是否存在（防写错字段、表结构改了没跟上）。读不到配置目录时返回空。"""
    try:
        base = config_base(load(project))
    except Exception:  # noqa: BLE001
        return []
    if not base or not os.path.isdir(base):
        return []
    cache, out = {}, []

    def fields_of(t):
        if t not in cache:
            cache[t] = None
            try:
                names = set()
                for r in config_rows(base, t):
                    if isinstance(r, dict):
                        names.update(r)
                cache[t] = names
            except (ValueError, FileNotFoundError):
                pass
        return cache[t]

    def need(where, t, flds):
        names = fields_of(t)
        if names is None:
            out.append(f"{where}：配置表 {t} 不存在")
            return
        miss = [x for x in flds if x not in names]
        if miss:
            out.append(f"{where}：表 {t} 没有字段 {miss}")

    ct = raw.get("config_tables")
    for e in (ct.get("value") if isinstance(ct, dict) else ct) or []:
        if isinstance(e, dict) and e.get("table"):
            need("config_tables", e["table"], list((e.get("key_fields") or {}).keys()))
    for tp in raw.get("test_points") or []:
        fc = (tp.get("expect") or {}).get("from_config") if isinstance(tp, dict) and isinstance(tp.get("expect"), dict) else None
        if isinstance(fc, dict) and fc.get("table"):
            flds = [fc["field"]] if isinstance(fc.get("field"), str) else list(fc.get("field") or [])
            need(f"test_points[{tp.get('id')}]", fc["table"], flds + list((fc.get("where") or {}).keys()))
    return out


_NAME_RE = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"


def check_name(kind, v):
    if not re.fullmatch(_NAME_RE, v or "") or ".." in v:
        raise ValueError(f"{kind}只能是字母数字和 _ . -（不能以 . 开头）：{v!r}")
    return v


# ---------------------------------------------------------------- 版本：features/<项目>/versions/<版本>/
# version.json：{"version", "title", "status": planning|developing|testing|tested|released, "release_date", "doc",
#                "requirements": [{"name", "title", "jira", "owner", "note"}]}
# 同目录下 <需求>.json 是这个版本的需求情报（格式同功能说明书）；没有时沿用 features/<项目>/<需求>.json，都没有 = 待生成。
VERSION_STATUS = {"planning": "策划中", "developing": "开发中", "testing": "测试中", "tested": "测试完成", "released": "已上线"}


def version_dirs(project, version=None):
    out = [os.path.join(d, "versions") for d in feature_dirs(project)]
    return [os.path.join(d, check_name("版本号", version)) for d in out] if version else out


def version_home(project, version=None):
    """新版本 / 本版本需求情报写到哪：已有的版本目录；否则项目说明书所在的那个 features/<项目>/versions/。"""
    if version:
        for d in version_dirs(project, version):
            if os.path.isdir(d):
                return d
    fdirs = feature_dirs(project)
    base = next((x for x in fdirs if os.path.isdir(x)), None) or (fdirs[0] if fdirs else None)
    if not base:
        return None
    return os.path.join(base, "versions", check_name("版本号", version)) if version else os.path.join(base, "versions")


def _version_key(v):
    return [int(x) if x.isdigit() else x for x in re.split(r"[._-]", v)]


def list_versions(project):
    seen, out = set(), []
    for d in version_dirs(project):
        if not os.path.isdir(d):
            continue
        for v in os.listdir(d):
            if v in seen or not os.path.isfile(os.path.join(d, v, "version.json")):
                continue
            seen.add(v)
            try:
                m = load_version(project, v)
                out.append({k: m.get(k) for k in ("version", "title", "status", "release_date", "path")} | {"requirements": len(m["requirements"])})
            except Exception as e:  # noqa: BLE001
                out.append({"version": v, "error": str(e)})
    try:
        out.sort(key=lambda x: _version_key(x["version"]), reverse=True)
    except TypeError:
        out.sort(key=lambda x: x["version"], reverse=True)
    return out


def load_version(project, version):
    for d in version_dirs(project, version):
        p = os.path.join(d, "version.json")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError(f"{p} 应是对象")
            reqs = []
            for r in raw.get("requirements") or []:
                r = {"name": r} if isinstance(r, str) else dict(r)
                if not r.get("name"):
                    continue
                check_name("需求名", r["name"])
                src = resolve_feature(project, r["name"], raw.get("version") or version)
                r["brief"] = src["kind"] if src else "missing"
                if src and src.get("from"):
                    r["brief_from"] = src["from"]
                if src and src["kind"] == "version" and src.get("carried_from"):
                    r["carried_from"] = src["carried_from"]
                reqs.append(r)
            return {**raw, "version": raw.get("version") or version, "project": project, "path": p, "dir": d, "requirements": reqs}
    raise FileNotFoundError(f"项目 {project} 没有版本 {version}（查过 {', '.join(version_dirs(project, version))}）")


def _base_feature_path(project, name):
    for d in feature_dirs(project):
        p = os.path.join(d, name + ".json")
        if os.path.isfile(p):
            return p
    return None


def _read_json(p):
    try:
        with open(p, encoding="utf-8") as f:
            x = json.load(f)
        return x if isinstance(x, dict) else {}
    except (OSError, ValueError):
        return {}


def _vless(a, b):
    try:
        return _version_key(a) < _version_key(b)
    except TypeError:
        return str(a) < str(b)


def _version_names(project):
    names = set()
    for d in version_dirs(project):
        if os.path.isdir(d):
            names |= {v for v in os.listdir(d) if os.path.isfile(os.path.join(d, v, "version.json"))}
    try:
        return sorted(names, key=_version_key, reverse=True)
    except TypeError:
        return sorted(names, reverse=True)


def resolve_feature(project, name, version=None):
    """某个版本测某个需求时用哪份情报：
      1. 本版本目录里的需求情报（kind=version；按最新代码刷新过的沿用情报带 carried_from）；
      2. 否则沿用：比本版本早的版本里最近一次写过它的情报（kind=inherit，from=那个版本），
         但基础说明书已经合入了同一版本或更新的改动（updated_in ≥ 那个版本且 ≤ 本版本）时用基础说明书；
      3. 都没有：基础说明书（kind=base，from=它合入到的版本 updated_in）；再没有返回 None。"""
    check_name("功能名", name)
    if version:
        for d in version_dirs(project, version):
            p = os.path.join(d, name + ".json")
            if os.path.isfile(p):
                return {"kind": "version", "path": p, "version": version, "carried_from": _read_json(p).get("carried_from")}
    base = _base_feature_path(project, name)
    base_in = _read_json(base).get("updated_in") if base else None
    if version:
        for vv in _version_names(project):   # 新 → 旧（只看目录，不加载版本清单，免得和 load_version 互相递归）
            if not _vless(vv, version):
                continue
            for d in version_dirs(project, vv):
                p = os.path.join(d, name + ".json")
                if os.path.isfile(p):
                    if base and base_in and not _vless(base_in, vv) and not _vless(version, base_in):
                        return {"kind": "base", "path": base, "from": base_in}
                    return {"kind": "inherit", "path": p, "from": vv}
    if base:
        return {"kind": "base", "path": base, "from": base_in}
    return None


def load_feature(project, name, version=None):
    """读功能说明书。给了 version 时按 resolve_feature 的顺序：本版本情报 → 最近一个早版本的情报 → 基础说明书。
    标了 deprecated 的测试用例（被后续版本取代 / 删掉的玩法）不返回。"""
    check_name("功能名", name)
    src = resolve_feature(project, name, version)
    cands = [src["path"]] if src else []
    for p in cands:
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
            fields, by_basis, reference, review = {}, {"confirmed": [], "config": [], "port": [], "impl": [], "unconfirmed": []}, [], []
            for k, v in raw.items():
                if k in _FEATURE_META or k in _FEATURE_SPECIAL:
                    continue
                kind = field_kind(k, v)
                if isinstance(v, dict) and "value" in v and ("source" in v or "confirmed_by" in v):
                    basis = _field_basis(v)
                    fields[k] = {**v, "basis": basis, "kind": kind}
                else:
                    basis = "plain"
                    fields[k] = {"value": v, "basis": basis, "kind": kind}
                if kind == "reference":
                    reference.append(k)
                elif kind == "expect" and not k.endswith("_doc"):
                    by_basis["unconfirmed" if basis == "plain" else basis].append(k)
                    if basis != "confirmed" and review_of(v):   # 标了 review：依据再足也要人看一眼
                        review.append(k)
                        if basis != "unconfirmed" and basis != "plain":
                            by_basis["unconfirmed"].append(k)
            incs = inconsistency_list(fields)
            incs = [{"kind": inconsistency_kind(x), "owner": inconsistency_owner(x), "value": x, "resolved": inconsistency_resolved(x),
                     **({"default": inconsistency_default(x)} if inconsistency_kind(x) == "defaulted" else {})} for x in incs]   # value 是原文（对象或字符串）
            resolved = {str(x.get("item")) for x in inconsistency_list(fields) if isinstance(x, dict) and inconsistency_resolved(x)}
            defaulted = {str(x["value"].get("item")): x["default"] for x in incs if x.get("default") and not x["resolved"]}
            points = []
            for tp in raw.get("test_points") or []:
                if isinstance(tp, dict) and not tp.get("deprecated"):
                    points.append({**tp, "basis": _point_basis(tp, fields, resolved, defaulted)})
            count = {b: sum(1 for t in points if t["basis"] == b) for b in ("confirmed", "config", "port", "impl", "explore")}
            warnings = _config_refs_check(project, raw)
            return {"name": raw.get("name") or name, "title": raw.get("title"), "project": raw.get("project") or project,
                    "status": raw.get("status"), "doc": raw.get("doc"), "path": p, "fields": fields,
                    # unconfirmed = 待确认的期望字段（没有依据的 + 标了 review 没人确认的）；impl / review 另列
                    "confirmed": by_basis["confirmed"], "config": by_basis["config"], "port": by_basis["port"], "impl": by_basis["impl"],
                    "unconfirmed": by_basis["unconfirmed"], "review": review,
                    "stage": raw.get("stage") if raw.get("stage") in ("draft", "final") else None,
                    "reference": reference, "inconsistencies": incs, "inconsistency_counts": inconsistency_counts([x["value"] for x in incs]),
                    "test_points": points, "test_point_basis": count, "probes": raw.get("probes") or {},
                    "touches": raw.get("touches") or {},
                    "config_warnings": warnings, "rule": FEATURE_RULE,
                    "version": version if src["kind"] == "version" else None,
                    "source": {k: src.get(k) for k in ("kind", "from", "carried_from") if src.get(k)},
                    "updated_in": raw.get("updated_in")}
    looked = version_dirs(project, version) + feature_dirs(project) if version else feature_dirs(project)
    raise FileNotFoundError(f"项目 {project} 没有功能说明书 {name}（查过 {', '.join(looked)}）")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        prof = load(sys.argv[1])
        prof["_project_root"] = project_root(prof)
        print(json.dumps(prof, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"profile_dirs": profile_dirs(), "projects": list_projects()}, ensure_ascii=False, indent=2))
