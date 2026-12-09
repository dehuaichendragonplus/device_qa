#!/usr/bin/env python3
"""QA / 策划机器的一键安装与更新：配置仓库（项目配置 + 功能说明书 + 配置表）+ 通用 MCP 配置。

    python3 qa_setup.py install <配置仓库地址> [--name 目录名] [--register claude|codex …] [--force-register]
        克隆配置仓库到 $DEVICE_QA_HOME/profile-repos/<目录名>（已存在就拉取），检查 adb / Python，
        生成通用 MCP 配置 $DEVICE_QA_HOME/mcp.json（标准 stdio 服务，任何支持 MCP 的 Agent 都能接）；
        --register 只是便利：顺手用 claude / codex 自己的命令行注册，不依赖任何一个 Agent。
    python3 qa_setup.py mcp-config
        只生成并打印通用 MCP 配置。
    python3 qa_setup.py update [--no-tool]
        拉取本工具和所有配置仓库（只快进，有本地改动或分叉时报出来不硬改）。
    python3 qa_setup.py status [--offline]
        看工具版本（联网检查有没有新版本）、配置仓库版本、上次拉取时间、能测哪些项目、MCP 服务命令与各 Agent 的注册情况。
    python3 qa_setup.py skills <项目仓库或 .claude/skills 目录> [--name 名字 …]
        把本工具 skills/ 下登记在 skills.json 的 skill 复制安装到项目的 .claude/skills/（已是最新的跳过，
        链接到本工具的不动），写 .deviceqa-skill.json——与 Unity 编辑器面板 Tools → device-qa 的格式一致，之后两边都能更新。
    python3 qa_setup.py sync-config <项目 …|--all> [--repo 项目仓库] [--profile-repo 配置仓库] [--check] [--commit]
        程序机器用：把项目仓库工作区 config_tables 目录的 *.json 镜像到配置仓库 <项目>/ 下同一相对路径，
        写来源记录 <项目>/config_tables.source.json（项目仓库路径、项目提交、表所在子模块提交、同步时间）。
        --check 只比对、不写；--commit 同步后在配置仓库只提交快照文件（不带别的改动）。项目仓库路径不给时
        依次取设置 project_repos、来源记录、配置仓库 projects.json。见 configsync.py。

配置仓库的约定：每个项目一个一级子目录，里面有 .device-qa-root 标记和 profiles/（见 profile.py）。
默认目录下的仓库会被自动发现，不需要再设 DEVICE_QA_PROFILES。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOL_DIR)
import profile as P  # noqa: E402
import compat as C  # noqa: E402
import updater as U  # noqa: E402
import configsync as CS  # noqa: E402

MCP_NAME = "device-qa"


def run(cmd, timeout=600, cwd=None):
    try:
        r = subprocess.run([C.exe(cmd[0])] + list(cmd[1:]), capture_output=True, **C.TEXT, timeout=timeout, cwd=cwd)
        return r.returncode, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return 127, f"找不到命令 {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"超时：{' '.join(cmd)}"


def repo_name(url):
    base = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return base[:-4] if base.endswith(".git") else base


def pull(repo, ignore_untracked=False):
    """快进拉取；返回 (ok, 说明)。ignore_untracked：没纳入 git 的文件不算本地改动（工具目录里常有缓存等）。"""
    old = P._git(repo, "rev-parse", "--short", "HEAD")
    if P._git(repo, "status", "--porcelain", *(["--untracked-files=no"] if ignore_untracked else [])):
        return False, "有本地改动，没拉取（配置仓库请在源头改；QA 机器上不要手改）"
    code, out = run(["git", "-C", repo, "pull", "--ff-only", "-q"])
    if code != 0:
        return False, "拉取失败：" + out.splitlines()[-1] if out else "拉取失败"
    new = P._git(repo, "rev-parse", "--short", "HEAD")
    if old == new:
        return True, f"已是最新（{new}）"
    n = P._git(repo, "rev-list", "--count", f"{old}..{new}")
    return True, f"{old} → {new}（{n} 个新提交）"


def check_env():
    lines = []
    ok = sys.version_info >= (3, 10)
    lines.append(("✓" if ok else "✗") + f" Python {sys.version.split()[0]}" + ("" if ok else "（需要 3.10+）"))
    code, out = run(["adb", "version"], timeout=20)
    lines.append(("✓ " + out.splitlines()[0]) if code == 0 else "✗ 没有 adb：brew install --cask android-platform-tools（安卓真机必需）")
    try:
        import PIL  # noqa: F401
        lines.append("✓ Pillow")
    except ImportError:
        lines.append("· 没有 Pillow（可选，图像比对用）：python3 -m pip install Pillow")
    return lines


def mcp_entry():
    """标准 MCP stdio 服务描述（与具体 Agent 无关）：任何支持 MCP 的客户端都用这一条。"""
    return {"command": sys.executable, "args": [os.path.join(TOOL_DIR, "mcp_server.py")]}


def mcp_config_path():
    return os.path.join(P.state_dir(), "mcp.json")


def write_mcp_config():
    """写 ~/.device-qa/mcp.json（通用的 mcpServers 格式），各 Agent 照抄或直接引用这个文件。"""
    path = mcp_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cfg = {"mcpServers": {MCP_NAME: mcp_entry()}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return path, cfg


def _argv_str(argv):
    if C.IS_WIN:
        return subprocess.list2cmdline(argv)
    import shlex
    return " ".join(shlex.quote(x) for x in argv)


def mcp_howto():
    path, cfg = write_mcp_config()
    e = mcp_entry()
    cmd = _argv_str([e["command"], *e["args"]])
    return "\n".join([
        f"✓ 通用 MCP 配置已写到 {path}：",
        json.dumps(cfg, ensure_ascii=False, indent=2),
        "  把它加进你用的 Agent 的 MCP 配置（mcpServers 格式的客户端可直接合并这段），或在客户端里添加 stdio 服务：",
        f"    {cmd}",
        "  命令行注册（可选）：qa_setup.py install … --register claude / --register codex",
    ])


# 可选：通过各 Agent 自己的命令行注册。只是便利，不是依赖——不在表里的 Agent 用 mcp.json 手动接入即可。
AGENTS = {
    "claude": {"get": ["claude", "mcp", "get", MCP_NAME],
               "add": lambda argv: ["claude", "mcp", "add", MCP_NAME, "-s", "user", "--", *argv],
               "remove": [["claude", "mcp", "remove", MCP_NAME, "-s", sc] for sc in ("user", "local", "project")]},
    "codex": {"get": ["codex", "mcp", "get", MCP_NAME],
              "add": lambda argv: ["codex", "mcp", "add", MCP_NAME, "--", *argv],
              "remove": [["codex", "mcp", "remove", MCP_NAME]]},
}


def mcp_registered(agent):
    a = AGENTS[agent]
    if not shutil.which(a["get"][0]):
        return None
    code, out = run(a["get"], timeout=30)
    return out if code == 0 else False


def register(agent, force):
    a = AGENTS[agent]
    e = mcp_entry()
    cmd_add = a["add"]([e["command"], *e["args"]])
    manual = _argv_str(cmd_add)
    if not shutil.which(cmd_add[0]):
        return f"· 没找到 {cmd_add[0]} 命令，跳过 {agent}；装好后可手动执行：\n    {manual}"
    cur = mcp_registered(agent)
    if cur and not force:
        return f"✓ {agent}：MCP {MCP_NAME} 已注册（要改成指向本工具，加 --force-register）"
    if cur and force:
        for rm in a["remove"]:
            run(rm, timeout=30)
    code, out = run(cmd_add, timeout=60)
    return f"✓ {agent}：已注册 MCP {MCP_NAME}" if code == 0 else f"✗ {agent} 注册失败：{out}\n  可手动执行：{manual}"


def print_projects():
    projs = [p for p in P.list_projects() if not p.get("error")]
    print("能测的项目：" + (", ".join(f"{p['name']}（{p['package']}）" for p in projs) or "（无）"))
    for p in P.list_projects():
        if p.get("error"):
            print(f"✗ 配置有错 {p['path']}：{p['error']}")


def cmd_install(a):
    home = P.default_repo_home()
    os.makedirs(home, exist_ok=True)
    dest = os.path.join(home, a.name or repo_name(a.url))
    if os.path.isdir(os.path.join(dest, ".git")):
        ok, msg = pull(dest)
        print(("✓ " if ok else "✗ ") + f"配置仓库已在 {dest}：{msg}")
    elif os.path.exists(dest):
        raise SystemExit(f"{dest} 已存在但不是 git 仓库，先移走它")
    else:
        code, out = run(["git", "clone", "-q", a.url, dest])
        if code != 0:
            raise SystemExit(f"克隆失败（私有仓库要先有访问权限、git 能登录 GitHub）：{out}")
        print(f"✓ 配置仓库克隆到 {dest}")
    dirs = P.repo_profile_dirs(dest)
    if not dirs:
        print(f"✗ {dest} 里没有项目（每个项目目录要有 {P.ROOT_MARKER} 和 profiles/），检查仓库地址")
    for line in check_env():
        print(line)
    print(mcp_howto())
    for agent in (a.register or []):
        print(register(agent, a.force_register))
    print_projects()


def cmd_update(a):
    bad = False
    if not a.no_tool:
        before = U.version()
        ok, msg = pull(TOOL_DIR, ignore_untracked=True)
        after = U.version()
        if after != before:
            msg += f"，版本 {before} → {after}"
        bad |= not ok
        print(("✓ " if ok else "✗ ") + f"工具 {TOOL_DIR}：{msg}")
    repos = P.profile_repos()
    if not repos:
        print(f"· 没有配置仓库：先运行 python3 {os.path.join(TOOL_DIR, 'qa_setup.py')} install <配置仓库地址>")
    for r in repos:
        ok, msg = pull(r)
        bad |= not ok
        print(("✓ " if ok else "✗ ") + f"配置仓库 {r}：{msg}")
    print_projects()
    sys.exit(1 if bad else 0)


def cmd_status(a):
    print(f"工具：{TOOL_DIR}  版本 {U.version()}（{P._git(TOOL_DIR, 'log', '-1', '--format=%h %ci') or '非 git'}）")
    if not a.offline:
        u = U.check(fetch=True)
        if u.get("update_available"):
            print(f"  ⚠ 有更新：{u['current']} → {u['latest']}（落后 {u['behind']} 个提交）"
                  + (f"。{u['reason']}" if u.get("reason") else f"，运行 python3 {os.path.join(TOOL_DIR, 'qa_setup.py')} update"))
            for e in u.get("notes") or []:
                print(f"    {e.get('version')}（{e.get('date', '')}）：" + "；".join(e.get("notes") or []))
        elif u.get("fetch_error") or u.get("reason"):
            print("  · " + (u.get("fetch_error") or u.get("reason")))
        else:
            print("  ✓ 已是最新")
    for r in P.profile_repos():
        i = P.repo_info(r)
        print(f"配置仓库 {r}：{i.get('head', '?')}（{i.get('head_time', '?')}），上次拉取 {i.get('last_pull', '无记录')}"
              + (f"，落后远端 {i['behind']}" if i.get("behind") else "") + (f"，本地改动 {i['local_changes']} 处" if i.get("local_changes") else ""))
        for proj, v in sorted((i.get("version") or {}).items()):
            if isinstance(v, dict):
                print(f"  {proj}：配置表导出自 {v.get('ref')} {str(v.get('commit'))[:10]}（{v.get('commit_time')}）")
        if i.get("stale"):
            print("  ⚠ " + i["stale"])
        for d in P.repo_profile_dirs(r):
            proj = os.path.basename(os.path.dirname(d))
            try:
                c = CS.check(proj, P.load(os.path.join(d, proj + ".json")))
            except Exception:  # noqa: BLE001
                continue
            if c and c.get("stale"):
                print(f"  ⚠ {proj}：配置表快照与本机项目仓库有 {len(c['tables'])} 张表不同，运行 {CS.sync_hint(proj)}")
    if not P.profile_repos():
        print("配置仓库：无")
    e = mcp_entry()
    print(f"MCP 服务（stdio，任何 Agent 通用）：{_argv_str([e['command'], *e['args']])}")
    print(f"通用配置：{mcp_config_path()}" + ("" if os.path.exists(mcp_config_path()) else "（未生成，运行 qa_setup.py mcp-config）"))
    for agent in AGENTS:
        reg = mcp_registered(agent)
        if reg is not None:
            print(f"  {agent}：" + ("已注册" if reg else "未注册"))
    print_projects()


SKILL_STAMP = ".deviceqa-skill.json"


def _ver_key(v):
    out = []
    for part in str(v or "").replace("-", ".").split("."):
        out.append((0, int(part), "") if part.isdigit() else (1, 0, part))
    return out


def install_skills(target, names=None, force=False):
    """按 skills/skills.json 把 skill 复制到 target（.claude/skills 目录）。返回 [(名字, 结果说明)]。"""
    src_root = os.path.join(TOOL_DIR, "skills")
    with open(os.path.join(src_root, "skills.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    results = []
    for e in manifest.get("skills", []):
        name, ver, files = e["name"], e["version"], list(e.get("files") or [])
        if names and name not in names:
            continue
        dst = os.path.join(target, name)
        if os.path.islink(dst) or (C.IS_WIN and os.path.isdir(dst) and os.path.realpath(dst) != os.path.abspath(dst)):
            results.append((name, f"链接到 {os.path.realpath(dst)}，随 git pull 更新，不覆盖"))
            continue
        old = None
        sp = os.path.join(dst, SKILL_STAMP)
        if os.path.isfile(sp):
            try:
                with open(sp, encoding="utf-8") as f:
                    old = json.load(f)
            except (OSError, ValueError):
                old = None
        if old and not force and _ver_key(old.get("version")) >= _ver_key(ver):
            results.append((name, f"已是 {old.get('version')}，跳过"))
            continue
        os.makedirs(dst, exist_ok=True)
        for rel in files:
            to = os.path.join(dst, *rel.split("/"))
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(os.path.join(src_root, name, *rel.split("/")), to)
        for rel in (old or {}).get("files") or []:
            if rel not in files and ".." not in rel:
                stale = os.path.join(dst, *rel.split("/"))
                if os.path.isfile(stale):
                    os.remove(stale)
        import datetime
        with open(sp, "w", encoding="utf-8") as f:
            json.dump({"name": name, "version": ver, "source": TOOL_DIR,
                       "installed_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "files": files},
                      f, ensure_ascii=False, indent=4)
        results.append((name, (f"{old.get('version')} → {ver}" if old else f"安装 {ver}") + f"：{dst}"))
    return results


def cmd_skills(a):
    target = os.path.abspath(os.path.expanduser(a.target))
    if os.path.basename(target) != "skills":   # 给的是仓库根目录
        target = os.path.join(target, ".claude", "skills")
    os.makedirs(target, exist_ok=True)
    for name, msg in install_skills(target, a.name, a.force):
        print(f"✓ {name}：{msg}")


def cmd_sync_config(a):
    projects = list(a.project or [])
    if a.all:
        repos = [os.path.abspath(os.path.expanduser(a.profile_repo))] if a.profile_repo else P.profile_repos()
        for r in repos:
            projects += [os.path.basename(os.path.dirname(d)) for d in P.repo_profile_dirs(r)]
        projects = list(dict.fromkeys(projects))
    if not projects:
        raise SystemExit("给出项目名（可多个）或 --all")
    if a.repo and len(projects) != 1:
        raise SystemExit("--repo 只能和一个项目一起用")
    bad, committed = False, []
    for proj in projects:
        try:
            r = CS.sync(proj, a.repo, a.profile_repo, dry_run=a.check)
        except Exception as e:  # noqa: BLE001
            bad = True
            print(f"✗ {proj}：{e}")
            continue
        d = r["diff"]
        state = "一致" if not r["changed_files"] else f"内容不同 {len(d['changed'])}、新增 {len(d['missing'])}、删除 {len(d['extra'])}"
        verb = "比对" if a.check else ("已同步" if r["changed_files"] else "无需同步")
        dirty = f"，⚠ 表目录有 {r['tables_dirty']} 个未提交改动（快照带上了工作区内容）" if r.get("tables_dirty") else ""
        if r.get("tables_pinned_commit"):
            dirty += (f"，⚠ {r['tables_repo']} 工作区在 {str(r.get('tables_commit'))[:10]}，主仓记录的子模块指针是 "
                      f"{r['tables_pinned_commit'][:10]}（快照取的是工作区）")
        print(f"✓ {proj}：{verb}（{state}）← {r['project_repo']} {str(r.get('project_commit'))[:10]}，"
              f"表 {r.get('tables_repo', '.')}@{str(r.get('tables_commit'))[:10]}，{r['files']} 个文件{dirty}")
        for k, label in (("changed", "改"), ("missing", "增"), ("extra", "删")):
            for f in d[k][:20]:
                print(f"    {label} {f}")
            if len(d[k]) > 20:
                print(f"    …另有 {len(d[k]) - 20} 个")
        if a.check and r["changed_files"]:
            bad = True
        if a.commit and not a.check:
            root, paths = CS.snapshot_paths(proj, a.profile_repo)
            P._git(root, "add", "-A", "--", *paths)
            if P._git(root, "diff", "--cached", "--quiet", "--", *paths) is None:   # 有暂存的改动（--quiet 有差异时返回 1）
                msg = (f"chore({proj}): 配置表快照同步到 {r.get('tables_repo', '.')} {str(r.get('tables_commit'))[:8]}"
                       f"（{state}）\n\n来源：{r['project_repo']} @ {str(r.get('project_commit'))[:10]}，由 qa_setup.py sync-config 生成")
                out = subprocess.run(["git", "-C", root, "commit", "-q", "-m", msg, "--", *paths], capture_output=True, **C.TEXT)
                if out.returncode:
                    bad = True
                    print(f"  ✗ 提交失败：{out.stderr.strip()}")
                else:
                    committed.append(root)
                    print(f"  ✓ 已在 {root} 提交（只含快照文件），记得推送")
            else:
                print("  · 快照文件没有变化，不用提交")
    if not a.check and not a.commit:
        print("同步完记得在配置仓库提交推送快照（或加 --commit 只提交快照文件）")
    sys.exit(1 if bad else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", help="克隆配置仓库并注册 MCP")
    i.add_argument("url")
    i.add_argument("--name", help="本地目录名，默认取仓库名")
    i.add_argument("--register", action="append", choices=sorted(AGENTS), metavar="AGENT",
                   help=f"另外用该 Agent 的命令行注册 MCP（可重复；支持 {', '.join(sorted(AGENTS))}）。默认只生成通用配置 mcp.json")
    i.add_argument("--no-register", action="store_true", help="（兼容旧参数，现在默认就不注册到任何 Agent）")
    i.add_argument("--force-register", action="store_true", help="已注册也重新注册成指向本工具")
    u = sub.add_parser("update", help="拉取工具和所有配置仓库")
    u.add_argument("--no-tool", action="store_true", help="只更新配置仓库")
    st = sub.add_parser("status", help="看版本与能测的项目")
    st.add_argument("--offline", action="store_true", help="不联网检查工具更新")
    sub.add_parser("mcp-config", help="生成并打印通用 MCP 配置（接入任意 Agent 用）")
    k = sub.add_parser("skills", help="把配套 skill 安装 / 更新到项目的 .claude/skills/")
    k.add_argument("target", help="项目仓库根目录，或直接给 .claude/skills 目录")
    k.add_argument("--name", action="append", help="只装这个 skill（可重复），默认全部")
    k.add_argument("--force", action="store_true", help="已是最新也重装")
    sc = sub.add_parser("sync-config", help="把项目仓库的配置表产物同步进配置仓库快照，并记录来源提交")
    sc.add_argument("project", nargs="*", help="项目名（配置仓库里的目录名），可多个")
    sc.add_argument("--repo", help="项目仓库路径（只同步一个项目时用；不给按设置 project_repos → 来源记录 → projects.json 找）")
    sc.add_argument("--profile-repo", help="配置仓库路径（默认按自动发现顺序找第一个含该项目的）")
    sc.add_argument("--all", action="store_true", help="配置仓库里的全部项目")
    sc.add_argument("--check", action="store_true", help="只比对、不写（有差异时退出码 1）")
    sc.add_argument("--commit", action="store_true", help="同步后在配置仓库只提交快照文件")
    a = ap.parse_args(argv)
    {"install": cmd_install, "update": cmd_update, "status": cmd_status, "skills": cmd_skills, "sync-config": cmd_sync_config,
     "mcp-config": lambda _: print(mcp_howto())}[a.cmd](a)


if __name__ == "__main__":
    main()
