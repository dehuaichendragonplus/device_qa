#!/usr/bin/env python3
"""配置仓库里的配置表快照：从项目仓库同步、记录来源、检测过期。

配置仓库（见 profile.py）每个项目目录 `<配置仓库>/<项目>/` 下按项目配置里 `config_tables` 的原相对路径放一份
配置表产物快照，给没有项目仓库的 QA / 策划用 config_table 查期望值。快照不会自己更新：项目改了表而快照没跟上时，
按快照算出的期望和真机对不上，会被误判成「需求 / 配置不一致」（2026-12-09 bubbleword3 快照停在 12-07，1.0.7 报告 8 条假不一致）。

- sync(project, repo)：把项目仓库工作区 config_tables 目录下的 *.json 镜像到快照（多的删、少的补，只动 *.json），
  并在 `<配置仓库>/<项目>/config_tables.source.json` 记来源：项目仓库路径、项目提交、表所在仓库（子模块）提交、
  表目录有没有未提交改动、同步时间、文件数和内容摘要；配置仓库根有 VERSION.json 时一并更新该项目的条目。
- check(project, prof)：本机能找到项目仓库时，逐文件比对快照与项目仓库产物；不一致返回带 warning 的结果。
  项目仓库按以下顺序找：设置 project_repos（{项目: 本机路径}）→ 来源记录里的 project_repo → 配置仓库根 projects.json 的 repo
  （环境变量 DQP_<项目>_REPO 可覆盖）。找不到项目仓库（QA 机器的常态）就只能看来源记录，返回 None 表示无从比对。
"""
import hashlib
import json
import os
import shutil
import subprocess
import time

import compat as C  # noqa: E402
import profile as P  # noqa: E402
import settings as SET  # noqa: E402

SOURCE_FILE = "config_tables.source.json"
_HASH_CACHE = {}   # 路径 → ((size, mtime_ns), sha1)


# ---------------------------------------------------------------- 基础
def _git(path, *args):
    try:
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, **C.TEXT, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None


def _sha1(path):
    st = os.stat(path)
    sig = (st.st_size, st.st_mtime_ns)
    hit = _HASH_CACHE.get(path)
    if hit and hit[0] == sig:
        return hit[1]
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    _HASH_CACHE[path] = (sig, h.hexdigest())
    return _HASH_CACHE[path][1]


def json_files(base):
    """目录下全部 *.json（含子目录，跳过隐藏目录）：{相对路径(/分隔): 绝对路径}。"""
    out = {}
    if not base or not os.path.isdir(base):
        return out
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fn in sorted(files):
            if fn.endswith(".json"):
                p = os.path.join(root, fn)
                out[os.path.relpath(p, base).replace(os.sep, "/")] = p
    return out


def digest(base):
    """{相对路径: sha1}，按文件大小 + 修改时间缓存。"""
    return {rel: _sha1(p) for rel, p in json_files(base).items()}


def _summary_hash(dig):
    h = hashlib.sha1()
    for rel in sorted(dig):
        h.update(f"{rel}\0{dig[rel]}\n".encode())
    return h.hexdigest()


def compare(snap_dir, proj_dir):
    """快照与项目仓库产物逐文件比对：{changed 内容不同, missing 项目里有、快照里没有, extra 快照里有、项目里已没有}。"""
    a, b = digest(snap_dir), digest(proj_dir)
    return {"changed": sorted(k for k in a.keys() & b.keys() if a[k] != b[k]),
            "missing": sorted(b.keys() - a.keys()), "extra": sorted(a.keys() - b.keys())}


def _diff_count(diff):
    return sum(len(v) for v in diff.values())


def table_of(rel):
    """相对路径 → config_table 用的表名（文件名去掉 .json）。"""
    return os.path.basename(rel)[:-5]


def table_in_diff(table, diff):
    """config_table 的表名（可带子目录 / .节）是不是在 compare() 的差异里。"""
    name = table.partition(".")[0]
    return any(rel[:-5] == name or ("/" not in name and table_of(rel) == name) for v in diff.values() for rel in v)


# ---------------------------------------------------------------- 快照与项目仓库定位
def snapshot_root_of(prof):
    """配置是从配置仓库加载的（项目根含 .device-qa-root）→ 返回快照所在的项目目录；否则（项目仓库里直接用）返回 None。"""
    root = P.project_root(prof)
    return root if root and os.path.isfile(os.path.join(root, P.ROOT_MARKER)) else None


def find_snapshot_root(project, profile_repo=None):
    """在配置仓库里找 `<仓库>/<项目>/`（含 .device-qa-root）：给了 profile_repo 只找它，否则按 profile.profile_repos() 顺序。"""
    repos = [os.path.abspath(os.path.expanduser(profile_repo))] if profile_repo else P.profile_repos()
    for repo in repos:
        d = os.path.join(repo, project)
        if os.path.isfile(os.path.join(d, P.ROOT_MARKER)):
            return d
    return None


def read_source(snap_root):
    p = os.path.join(snap_root, SOURCE_FILE)
    try:
        with open(p, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _projects_json_repo(snap_root, project):
    env = os.environ.get(f"DQP_{project.upper()}_REPO")
    if env:
        return env
    try:
        with open(os.path.join(os.path.dirname(snap_root), "projects.json"), encoding="utf-8") as f:
            for p in json.load(f).get("projects") or []:
                if p.get("name") == project:
                    return p.get("repo")
    except (OSError, ValueError, AttributeError):
        pass
    return None


def project_repo_candidates(project, snap_root):
    """[(来源说明, 路径)]：设置 project_repos → 来源记录 → 配置仓库 projects.json（DQP_<项目>_REPO 覆盖）。"""
    out = []
    configured = (SET.get("project_repos") or {}).get(project)
    if configured:
        out.append(("设置 project_repos", configured))
    src = read_source(snap_root) if snap_root else None
    if src and src.get("project_repo"):
        out.append((SOURCE_FILE, src["project_repo"]))
    pj = _projects_json_repo(snap_root, project) if snap_root else None
    if pj:
        out.append(("projects.json", pj))
    return [(why, os.path.abspath(os.path.expanduser(p))) for why, p in out]


def find_project_repo(project, snap_root, rel):
    """本机第一个存在且含 config_tables 目录的项目仓库；不能是快照目录自己。返回 (路径, 来源说明) 或 (None, None)。"""
    for why, p in project_repo_candidates(project, snap_root):
        if os.path.isdir(os.path.join(p, rel)) and os.path.realpath(p) != os.path.realpath(snap_root):
            return p, why
    return None, None


def _tables_git(proj_dir, repo):
    """表目录所在 git 仓库（多半是子模块 Res）的提交、相对项目仓库的路径、表目录未提交改动数。"""
    top = _git(proj_dir, "rev-parse", "--show-toplevel")
    head = _git(proj_dir, "rev-parse", "HEAD")
    dirty = _git(proj_dir, "status", "--porcelain", "--", ".")
    info = {"tables_commit": head, "tables_dirty": len(dirty.splitlines()) if dirty else 0}
    if top:
        rel = os.path.relpath(os.path.realpath(top), os.path.realpath(repo))
        info["tables_repo"] = "." if rel == "." else rel.replace(os.sep, "/")
    if head:
        info["tables_commit_time"] = _git(proj_dir, "log", "-1", "--format=%ci", head)
    last = _git(proj_dir, "log", "-1", "--format=%H %ci", "--", ".")   # 配置表截止提交：表目录最后一次改动的提交
    if last:
        info["config_commit"], info["config_commit_time"] = last.split(" ", 1)
    if info.get("tables_repo") not in (None, "."):   # 表在子模块里：对照主仓 HEAD 记录的子模块指针
        ls = _git(repo, "ls-tree", "HEAD", "--", info["tables_repo"])
        pinned = ls.split()[2] if ls and len(ls.split()) >= 3 else None
        if pinned and head and pinned != head:
            info["tables_pinned_commit"] = pinned
    return info


# ---------------------------------------------------------------- 同步
def sync(project, repo=None, profile_repo=None, dry_run=False):
    """把项目仓库的配置表产物镜像进配置仓库快照，写来源记录。返回摘要（含 diff：同步前的差异）。"""
    snap_root = find_snapshot_root(project, profile_repo)
    if not snap_root:
        raise RuntimeError(f"配置仓库里没有项目 {project}（找过 {profile_repo or ', '.join(P.profile_repos()) or '无配置仓库'}；"
                           f"需要 <配置仓库>/{project}/{P.ROOT_MARKER}）")
    prof = P.load(os.path.join(snap_root, "profiles", project + ".json"))
    rel = prof.get("config_tables")
    if not rel:
        raise RuntimeError(f"项目 {project} 的配置没写 config_tables")
    if repo:
        repo, why = os.path.abspath(os.path.expanduser(repo)), "命令行"
        if not os.path.isdir(os.path.join(repo, rel)):
            raise RuntimeError(f"{repo} 下没有配置表目录 {rel}")
    else:
        repo, why = find_project_repo(project, snap_root, rel)
        if not repo:
            tried = "；".join(f"{w}: {p}" for w, p in project_repo_candidates(project, snap_root)) or "无"
            raise RuntimeError(f"找不到项目 {project} 的本机仓库（试过 {tried}）。命令行给出项目仓库路径，或在设置里配 project_repos")
    src_dir = os.path.join(repo, rel)
    dest = os.path.abspath(os.path.join(snap_root, rel))
    inner = os.path.relpath(dest, snap_root)
    if inner.startswith("..") or inner.split(os.sep)[0] == "profiles" or inner == ".":
        raise RuntimeError(f"config_tables={rel!r} 会写到项目目录外或 profiles 里，拒绝")
    diff = compare(dest, src_dir)
    src_files = json_files(src_dir)
    if not src_files:
        raise RuntimeError(f"{src_dir} 下没有任何 *.json，拒绝把快照清空")
    if not dry_run:
        for r in diff["extra"]:
            os.remove(os.path.join(dest, *r.split("/")))
        for r in diff["changed"] + diff["missing"]:
            out = os.path.join(dest, *r.split("/"))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copy2(src_files[r], out)
        for root, dirs, files in os.walk(dest, topdown=False):   # 删掉删表后留下的空目录
            if root != dest and not os.listdir(root):
                os.rmdir(root)
    dig = digest(src_dir)
    record = {"project": project, "project_repo": repo, "project_repo_from": why,
              "project_commit": _git(repo, "rev-parse", "HEAD"), "project_branch": _git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
              "config_tables": rel, **_tables_git(src_dir, repo),
              "files": len(dig), "content_sha1": _summary_hash(dig), "synced_at": time.strftime("%Y-%m-%d %H:%M:%S %z")}
    if not dry_run:
        with open(os.path.join(snap_root, SOURCE_FILE), "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
            f.write("\n")
        _update_version_json(os.path.dirname(snap_root), project, record)
    return {**record, "snapshot_dir": dest, "diff": diff, "changed_files": _diff_count(diff), "dry_run": dry_run}


def _update_version_json(repo_root, project, rec):
    """配置仓库根的 VERSION.json（配置仓库自带的 sync_tables.py 也写它）里同步更新该项目的来源，免得两处说法不一。"""
    vp = os.path.join(repo_root, "VERSION.json")
    if not os.path.isfile(vp):
        return
    try:
        with open(vp, encoding="utf-8") as f:
            v = json.load(f)
    except ValueError:
        return
    if not isinstance(v, dict):
        return
    v[project] = {"ref": "worktree" + (f"@{rec['project_branch']}" if rec.get("project_branch") else ""),
                  "commit": rec.get("project_commit"), "config_tables": rec["config_tables"],
                  "tables_source": f"{rec.get('tables_repo', '.')}@{(rec.get('tables_commit') or '')[:10]}"
                                   + (f"（{rec['tables_dirty']} 个未提交改动）" if rec.get("tables_dirty") else ""),
                  "config_commit": rec.get("config_commit"), "tables": rec["files"], "synced_at": rec["synced_at"]}
    with open(vp, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(v.items())), f, ensure_ascii=False, indent=2)
        f.write("\n")


def snapshot_paths(project, profile_repo=None):
    """提交快照时要带的路径（相对配置仓库根）：快照目录、来源记录、VERSION.json（存在时）。"""
    snap_root = find_snapshot_root(project, profile_repo)
    prof = P.load(os.path.join(snap_root, "profiles", project + ".json"))
    root = os.path.dirname(snap_root)
    paths = [os.path.join(project, prof["config_tables"]), os.path.join(project, SOURCE_FILE)]
    if os.path.isfile(os.path.join(root, "VERSION.json")):
        paths.append("VERSION.json")
    return root, paths


# ---------------------------------------------------------------- 过期检测
SYNC_CMD = "python3 {tool}/qa_setup.py sync-config {project}"


def sync_hint(project):
    return SYNC_CMD.format(tool=P.TOOL_DIR, project=project)


def check(project, prof=None):
    """快照是否过期。不是从配置仓库加载（项目仓库里直接读）→ None；
    是快照但本机找不到项目仓库 → {snapshot, source, comparable: False}；
    能比对 → {snapshot_dir, project_dir, comparable: True, stale, diff, tables, warning?}。"""
    prof = prof or P.load(project)
    snap_root = snapshot_root_of(prof)
    rel = prof.get("config_tables")
    if not snap_root or not rel:
        return None
    src = read_source(snap_root)
    out = {"snapshot_dir": os.path.join(snap_root, rel), "source": src}
    repo, why = find_project_repo(project, snap_root, rel)
    if not repo:
        out["comparable"] = False
        out["note"] = ("本机找不到项目仓库，无法核对快照是否过期" + (f"；快照同步于 {src.get('synced_at')}（表提交 {str(src.get('tables_commit'))[:10]}）" if src else "；快照没有来源记录"))
        return out
    proj_dir = os.path.join(repo, rel)
    diff = compare(out["snapshot_dir"], proj_dir)
    tables = sorted({table_of(r) for v in diff.values() for r in v})
    out.update(comparable=True, project_dir=proj_dir, project_repo=repo, project_repo_from=why, stale=bool(tables), diff=diff, tables=tables)
    if src and src.get("tables_commit"):
        now = _git(proj_dir, "rev-parse", "HEAD")
        if now and now != src["tables_commit"]:
            out["source_behind"] = {"synced": src["tables_commit"][:10], "now": now[:10]}
    if tables:
        shown = "、".join(tables[:8]) + (f" 等 {len(tables)} 张" if len(tables) > 8 else "")
        out["warning"] = (f"配置表快照已过期：与本机项目仓库 {repo} 的产物有 {len(tables)} 张表不同（{shown}）"
                          + (f"，快照同步于 {src.get('synced_at')}" if src else "，快照没有来源记录")
                          + f"。按快照算的期望可能是旧值，不要据此判「需求 / 配置不一致」；先运行 {sync_hint(project)} 同步快照。")
    return out


# ---------------------------------------------------------------- 提交与自动同步
def diff_state(diff):
    return "一致" if not _diff_count(diff) else f"内容不同 {len(diff['changed'])}、新增 {len(diff['missing'])}、删除 {len(diff['extra'])}"


def commit_snapshot(project, rec, profile_repo=None):
    """在配置仓库只提交该项目的快照文件（快照目录、来源记录、VERSION.json），别的改动不带。
    返回 (状态, 说明)：committed / unchanged / failed。不推送。"""
    root, paths = snapshot_paths(project, profile_repo)
    if _git(root, "rev-parse", "--git-dir") is None:
        return "failed", f"{root} 不是 git 仓库"
    _git(root, "add", "-A", "--", *paths)
    if _git(root, "diff", "--cached", "--quiet", "--", *paths) is not None:   # --quiet 无差异时返回 0
        return "unchanged", "快照文件没有变化"
    msg = (f"chore({project}): 配置表快照同步到 {rec.get('tables_repo', '.')} {str(rec.get('tables_commit'))[:8]}，配置表截止提交 {str(rec.get('config_commit'))[:8]}"
           f"（{diff_state(rec['diff'])}）\n\n来源：{rec['project_repo']} @ {str(rec.get('project_commit'))[:10]}，由 device-qa configsync 生成")
    try:
        r = subprocess.run(["git", "-C", root, "commit", "-q", "-m", msg, "--", *paths], capture_output=True, **C.TEXT, timeout=60)
    except Exception as e:  # noqa: BLE001
        return "failed", str(e)
    if r.returncode:
        return "failed", (r.stderr or r.stdout).strip()
    return "committed", f"已在 {root} 提交（只含快照文件，未推送）：{_git(root, 'log', '-1', '--format=%h')}"


AUTO_SYNC_KINDS = ("brief", "refresh", "finalize")   # 出情报 / 刷新情报 / 定稿用例的任务


def auto_sync(project, commit=True):
    """出版本情报和测试用例时顺手同步配置表快照：配置仓库里有这个项目、本机找得到项目仓库、快照过期 → 同步并只提交快照文件。
    从不抛异常；返回 {status: synced|fresh|skipped|failed, note, ...}，给任务返回和提示词用。"""
    try:
        snap_root = find_snapshot_root(project)
        if not snap_root:
            return {"status": "skipped", "note": "配置仓库里没有这个项目，配置表直接读项目仓库，不用同步"}
        prof = P.load(os.path.join(snap_root, "profiles", project + ".json"))
        rel = prof.get("config_tables")
        if not rel:
            return {"status": "skipped", "note": "项目配置没写 config_tables"}
        repo, _ = find_project_repo(project, snap_root, rel)
        if not repo:
            return {"status": "skipped", "note": "本机找不到项目仓库，没法同步配置表快照（设置 project_repos 可指定）"}
        src = read_source(snap_root) or {}
        if not _diff_count(compare(os.path.join(snap_root, rel), os.path.join(repo, rel))) and src.get("config_commit"):
            return {"status": "fresh", "note": "配置表快照与本机项目仓库一致", "synced_at": src.get("synced_at"),
                    "tables_commit": (src.get("tables_commit") or "")[:10] or None}
        rec = sync(project, repo)
        if not rec["changed_files"]:   # 内容一致，只是来源记录缺配置表截止提交：补记录
            out = {"status": "fresh", "note": "配置表快照与本机项目仓库一致（已补来源记录）", "config_commit": (rec.get("config_commit") or "")[:10]}
            if commit:
                out["commit"], out["commit_note"] = commit_snapshot(project, rec)
            return out
        out = {"status": "synced", "config_commit": (rec.get("config_commit") or "")[:10], "tables": sorted({table_of(r) for v in rec["diff"].values() for r in v}),
               "tables_commit": (rec.get("tables_commit") or "")[:10], "project_repo": repo,
               "note": f"配置表快照已从 {repo} 同步（{diff_state(rec['diff'])}）"}
        if rec.get("tables_dirty"):
            out["warning"] = f"表目录有 {rec['tables_dirty']} 个未提交改动，快照带上了工作区内容"
        if rec.get("tables_pinned_commit"):
            out["warning"] = (out.get("warning", "") + "；" if out.get("warning") else "") + \
                f"{rec['tables_repo']} 工作区与主仓记录的子模块指针 {rec['tables_pinned_commit'][:10]} 不一致"
        if commit:
            out["commit"], out["commit_note"] = commit_snapshot(project, rec)
        return out
    except Exception as e:  # noqa: BLE001
        return {"status": "failed", "note": f"同步配置表快照失败：{e}"}


# ---------------------------------------------------------------- 情报 / 用例的配置表依据（basis）
# 生成 / 刷新 / 定稿情报的任务收尾时，把「写情报时的配置表」标注进每份版本需求情报和 version.json：
# basis = {config_commit, project_commit, tables_commit, tables_repo, tables_dirty, content_sha1, files, stamped_at, job, kind}。
# 建执行测试任务时比对：情报标注的配置表截止提交（git hash）必须等于测试会读到的那份配置表的截止提交
# （快照读来源记录里同步时的提交；快照过期且本机有项目仓库时为项目仓库），对不上就不让开测——不用人确认。
# 表目录当时 / 现在有未提交改动（hash 说明不了内容）或缺提交时才退回比内容摘要。
# 老情报没标注的，从 git 历史推断：情报文件最后一次提交时配置表在哪个提交（infer_basis），推断不出才算没标注。
BASIS_KEYS = ("config_commit", "config_commit_time", "project_commit", "tables_commit", "tables_repo", "tables_dirty", "content_sha1", "files")


def tables_fingerprint(project, prof=None):
    """测试会读到的那份配置表的指纹（与 config_table 默认 source=auto 读的同一份）：
    {read_from: snapshot|project_repo, dir, content_sha1, files, project_commit, tables_commit, tables_repo, synced_at?}。"""
    prof = prof or P.load(project)
    base, rel = P.config_base(prof), prof.get("config_tables")
    if not base:
        return None
    chk = check(project, prof)
    if chk is None:                                   # 项目仓库里直接读
        out, repo = {"read_from": "project_repo"}, P.project_root(prof)
    elif chk.get("comparable"):                        # 快照，本机有项目仓库可对照
        repo = chk["project_repo"]
        out = {"read_from": "project_repo" if chk["stale"] else "snapshot"}
        if chk["stale"]:
            base = chk["project_dir"]
    else:                                             # 快照，本机没有项目仓库（QA 机器）：提交取来源记录
        repo, out = None, {"read_from": "snapshot"}
        out.update({k: v for k, v in (chk.get("source") or {}).items()
                    if k in ("config_commit", "config_commit_time", "project_commit", "tables_commit", "tables_repo", "tables_dirty", "synced_at")})
    if repo:
        out["project_commit"] = _git(repo, "rev-parse", "HEAD")
        t = _tables_git(os.path.join(repo, rel), repo)
        out.update({k: t[k] for k in ("config_commit", "config_commit_time", "tables_commit", "tables_repo", "tables_dirty") if t.get(k) is not None})
    dig = digest(base)
    out.update(dir=base, content_sha1=_summary_hash(dig), files=len(dig))
    src = (chk or {}).get("source") or {}
    if out["read_from"] == "snapshot" and src.get("content_sha1") and src["content_sha1"] != out["content_sha1"]:
        out["snapshot_edited"] = True     # 快照同步后被手改过：提交号说明不了内容，比对时退回比内容摘要
    return {k: v for k, v in out.items() if v is not None}


def _write_json_keep(path, obj):
    import basemerge as BM   # 保留原文件格式写回（jsonkeep），原子替换
    BM._write(path, obj)


def version_feature_path(project, version, feature):
    vd = P.version_home(project, version)
    p = os.path.join(vd, feature + ".json") if vd else None
    return p if p and os.path.isfile(p) else None


def stamp_basis(project, version, features, job=None, kind=None, by=None):
    """把当前配置表指纹标注进这些需求的本版本情报（只标本版本目录里存在的文件）和 version.json。返回 {basis, stamped, skipped}。"""
    fp = tables_fingerprint(project)
    if not fp:
        raise RuntimeError(f"项目 {project} 的配置没写 config_tables，无从标注")
    basis = {k: fp[k] for k in BASIS_KEYS if fp.get(k) is not None}
    basis.update(stamped_at=time.strftime("%Y-%m-%d %H:%M:%S %z"), **{k: v for k, v in (("job", job), ("kind", kind), ("by", by)) if v})
    stamped, skipped = [], []
    for f in features or []:
        p = version_feature_path(project, version, f)
        if not p:
            skipped.append(f)
            continue
        with open(p, encoding="utf-8") as fh:
            obj = json.load(fh)
        obj["basis"] = basis
        _write_json_keep(p, obj)
        stamped.append(f)
    vd = P.version_home(project, version)
    vp = os.path.join(vd, "version.json") if vd else None
    if vp and os.path.isfile(vp) and stamped:
        with open(vp, encoding="utf-8") as fh:
            obj = json.load(fh)
        obj["basis"] = basis
        _write_json_keep(vp, obj)
    return {"basis": basis, "stamped": stamped, "skipped": skipped}


def basis_state(basis, fp):
    """ok 一致 / mismatch 不一致 / missing 没标注。
    以配置表截止提交（config_commit，git hash）为准：两边都有就比它。表目录有未提交改动、快照被手改、或某边缺提交时，
    提交号说明不了内容，退回比内容摘要（content_sha1）。"""
    if not isinstance(basis, dict) or not (basis.get("config_commit") or basis.get("content_sha1")):
        return "missing"
    if not fp:
        return "mismatch"
    bc, fc = basis.get("config_commit"), fp.get("config_commit")
    if bc and fc and bc != fc:
        return "mismatch"
    dirty = basis.get("tables_dirty") or fp.get("tables_dirty") or fp.get("snapshot_edited")
    if not (bc and fc) or dirty:
        if not basis.get("content_sha1") or basis["content_sha1"] != fp.get("content_sha1"):
            return "mismatch"
    return "ok"


def _intel_commit(path):
    """情报文件最后一次提交：(仓库根, 提交)。文件不在 git 里、或有未提交改动（内容不是那次提交的）→ (None, None)。"""
    d = os.path.dirname(path)
    top = _git(d, "rev-parse", "--show-toplevel")
    if not top:
        return None, None
    if _git(d, "status", "--porcelain", "--", os.path.basename(path)):
        return None, None
    c = _git(d, "log", "-1", "--format=%H", "--", os.path.basename(path))
    return (top, c) if c else (None, None)


def _epoch(ts):
    try:
        import datetime
        return datetime.datetime.strptime(str(ts).strip(), "%Y-%m-%d %H:%M:%S %z").timestamp()
    except (TypeError, ValueError):
        return None


def _committed_after(path, stamped_at):
    """情报文件最后一次提交晚于标注时间（标注之后情报又被改写并提交过，标注已过时）。"""
    top, c = _intel_commit(path)
    st = _epoch(stamped_at)
    if not c or st is None:
        return False
    ct = _git(top, "log", "-1", "--format=%ct", c)
    return bool(ct) and int(ct) > st


def infer_basis(project, path, prof=None):
    """老情报没标注时，从 git 历史推断它是按哪版配置表写的：取情报文件最后一次提交 C，
    - 配置仓库（快照）：C 时刻的来源记录 config_tables.source.json 就是当时 config_table 读到的那份快照；
    - 项目仓库直接读表：C 时刻表目录（在子模块里就按 C 记录的子模块指针）最后一次改动的提交。
    推断不出返回 None。"""
    try:
        prof = prof or P.load(project)
        rel = prof.get("config_tables")
        if not rel or not path:
            return None
        top, c = _intel_commit(path)
        if not c:
            return None
        base = {"inferred": "git", "intel_commit": c,
                "stamped_at": _git(top, "log", "-1", "--format=%ci", c)}
        snap_root = snapshot_root_of(prof)
        if snap_root:
            src_rel = os.path.relpath(os.path.realpath(os.path.join(snap_root, SOURCE_FILE)), os.path.realpath(top))
            if src_rel.startswith(".."):
                return None
            raw = _git(top, "show", f"{c}:{src_rel.replace(os.sep, '/')}")
            src = json.loads(raw) if raw else None
            if not isinstance(src, dict) or not (src.get("config_commit") or src.get("content_sha1")):
                return None
            base.update({k: src[k] for k in BASIS_KEYS if src.get(k) is not None})
            return base
        root = P.project_root(prof)
        if not root or os.path.realpath(_git(root, "rev-parse", "--show-toplevel") or "") != os.path.realpath(top):
            return None                       # 情报和配置表不在同一个仓库：对不上时间线，不推断
        tdir = os.path.join(root, rel)
        t = _tables_git(tdir, root) if os.path.isdir(tdir) else {}
        trepo = t.get("tables_repo") or "."
        if trepo == ".":
            last = _git(top, "log", "-1", "--format=%H %ci", c, "--", rel)
        else:                                 # 表在子模块里：C 时刻主仓记录的子模块指针
            ls = _git(top, "ls-tree", c, "--", trepo)
            pinned = ls.split()[2] if ls and len(ls.split()) >= 3 else None
            sub = os.path.join(root, trepo)
            inner = os.path.relpath(os.path.join(root, rel), sub)
            last = _git(sub, "log", "-1", "--format=%H %ci", pinned, "--", inner) if pinned else None
            if pinned:
                base["tables_commit"] = pinned
        if not last:
            return None
        base["config_commit"], base["config_commit_time"] = last.split(" ", 1)
        base["tables_repo"] = trepo
        return base
    except Exception:  # noqa: BLE001
        return None


def basis_check(project, version, features, fp=None):
    """这些需求的本版本情报标注的配置表与当前配置表是否一致。沿用基础说明书 / 老版本情报的需求不在本版本目录里，记 inherited、不卡。
    返回 {fingerprint, items: [{feature, state, basis?}], blocking: [不一致 / 没标注的需求]}。"""
    fp = fp or tables_fingerprint(project)
    items = []
    for f in dict.fromkeys(features or []):
        p = version_feature_path(project, version, f) if version else None
        if not p:
            items.append({"feature": f, "state": "inherited"})
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                b = json.load(fh).get("basis")
        except (OSError, ValueError):
            b = None
        if not isinstance(b, dict) or not (b.get("config_commit") or b.get("content_sha1")):
            b = infer_basis(project, p) or b       # 老情报没标注：从 git 历史推断，不用人确认
        elif _committed_after(p, b.get("stamped_at")):   # 标注后情报又提交过（如不走控制台任务直接刷新）：以最后一次提交时的配置表为准
            nb = infer_basis(project, p)
            if nb and nb.get("config_commit") and nb.get("config_commit") != b.get("config_commit"):
                b = nb
        e = {"feature": f, "state": basis_state(b, fp)}
        if isinstance(b, dict):
            e["basis"] = b
        items.append(e)
    return {"fingerprint": fp, "items": items, "blocking": [x for x in items if x["state"] in ("mismatch", "missing")]}


def short_basis(b):
    if not isinstance(b, dict):
        return "未标注"
    s = f"配置表截止提交 {b.get('tables_repo') or '.'}@{str(b.get('config_commit') or '?')[:8]}"
    if b.get("tables_dirty") or b.get("snapshot_edited") or not b.get("config_commit"):
        s += f"（内容摘要 {str(b.get('content_sha1') or '?')[:8]}）"
    if b.get("inferred"):
        s += f"（按情报提交 {str(b.get('intel_commit'))[:8]} 从 git 历史推断）"
    return s


def backfill(project, version, features=None):
    """把能从 git 历史推断出的配置表依据写进还没标注的本版本情报（qa_setup.py stamp-intel）。返回 {written, failed}。"""
    feats = features or [r["name"] for r in P.load_version(project, version)["requirements"]]
    written, failed = [], []
    for f in feats:
        p = version_feature_path(project, version, f)
        if not p:
            continue
        with open(p, encoding="utf-8") as fh:
            obj = json.load(fh)
        b = obj.get("basis")
        if isinstance(b, dict) and (b.get("config_commit") or b.get("content_sha1")):
            continue
        b = infer_basis(project, p)
        if not b:
            failed.append(f)
            continue
        obj["basis"] = b
        _write_json_keep(p, obj)
        written.append(f)
    return {"written": written, "failed": failed}
