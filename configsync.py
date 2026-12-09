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
                  "tables": rec["files"], "synced_at": rec["synced_at"]}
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
    out.update(comparable=True, project_dir=proj_dir, project_repo_from=why, stale=bool(tables), diff=diff, tables=tables)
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
