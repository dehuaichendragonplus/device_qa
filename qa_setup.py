#!/usr/bin/env python3
"""QA / 策划机器的一键安装与更新：配置仓库（项目配置 + 功能说明书 + 配置表）+ 注册 MCP。

    python3 qa_setup.py install <配置仓库地址> [--name 目录名] [--no-register] [--force-register]
        克隆配置仓库到 $DEVICE_QA_HOME/profile-repos/<目录名>（已存在就拉取），检查 adb / Python，
        并把 device-qa 注册成 Claude Code 的 MCP 服务（user 作用域，在哪个目录开 Claude Code 都能用）。
    python3 qa_setup.py update [--no-tool]
        拉取本工具和所有配置仓库（只快进，有本地改动或分叉时报出来不硬改）。
    python3 qa_setup.py status
        看配置仓库版本、上次拉取时间、能测哪些项目、MCP 是否已注册。

配置仓库的约定：每个项目一个一级子目录，里面有 .device-qa-root 标记和 profiles/（见 profile.py）。
默认目录下的仓库会被自动发现，不需要再设 DEVICE_QA_PROFILES。
"""
import argparse
import os
import shutil
import subprocess
import sys

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOL_DIR)
import profile as P  # noqa: E402

MCP_NAME = "device-qa"


def run(cmd, timeout=600, cwd=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return r.returncode, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return 127, f"找不到命令 {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"超时：{' '.join(cmd)}"


def repo_name(url):
    base = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return base[:-4] if base.endswith(".git") else base


def pull(repo):
    """快进拉取；返回 (ok, 说明)。"""
    old = P._git(repo, "rev-parse", "--short", "HEAD")
    if P._git(repo, "status", "--porcelain"):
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


def mcp_registered():
    if not shutil.which("claude"):
        return None
    code, out = run(["claude", "mcp", "get", MCP_NAME], timeout=30)
    return out if code == 0 else False


def register(force):
    cmd_add = ["claude", "mcp", "add", MCP_NAME, "-s", "user", "--", sys.executable, os.path.join(TOOL_DIR, "mcp_server.py")]
    manual = " ".join(cmd_add)
    if not shutil.which("claude"):
        return f"· 没找到 claude 命令，请装好 Claude Code 后手动执行：\n    {manual}"
    cur = mcp_registered()
    if cur and not force:
        return f"✓ MCP {MCP_NAME} 已注册（要改成指向本工具，加 --force-register）"
    if cur and force:
        for scope in ("user", "local", "project"):
            run(["claude", "mcp", "remove", MCP_NAME, "-s", scope], timeout=30)
    code, out = run(cmd_add, timeout=60)
    return f"✓ 已注册 MCP {MCP_NAME}（user 作用域）" if code == 0 else f"✗ 注册失败：{out}\n  可手动执行：{manual}"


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
    if not a.no_register:
        print(register(a.force_register))
    print_projects()


def cmd_update(a):
    bad = False
    if not a.no_tool:
        ok, msg = pull(TOOL_DIR)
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
    print(f"工具：{TOOL_DIR}（{P._git(TOOL_DIR, 'log', '-1', '--format=%h %ci') or '非 git'}）")
    for r in P.profile_repos():
        i = P.repo_info(r)
        print(f"配置仓库 {r}：{i.get('head', '?')}（{i.get('head_time', '?')}），上次拉取 {i.get('last_pull', '无记录')}"
              + (f"，落后远端 {i['behind']}" if i.get("behind") else "") + (f"，本地改动 {i['local_changes']} 处" if i.get("local_changes") else ""))
        for proj, v in sorted((i.get("version") or {}).items()):
            if isinstance(v, dict):
                print(f"  {proj}：配置表导出自 {v.get('ref')} {str(v.get('commit'))[:10]}（{v.get('commit_time')}）")
        if i.get("stale"):
            print("  ⚠ " + i["stale"])
    if not P.profile_repos():
        print("配置仓库：无")
    reg = mcp_registered()
    print("MCP：" + ("已注册" if reg else "未注册" if reg is False else "没找到 claude 命令"))
    print_projects()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", help="克隆配置仓库并注册 MCP")
    i.add_argument("url")
    i.add_argument("--name", help="本地目录名，默认取仓库名")
    i.add_argument("--no-register", action="store_true", help="不注册 MCP")
    i.add_argument("--force-register", action="store_true", help="已注册也重新注册成指向本工具")
    u = sub.add_parser("update", help="拉取工具和所有配置仓库")
    u.add_argument("--no-tool", action="store_true", help="只更新配置仓库")
    sub.add_parser("status", help="看版本与能测的项目")
    a = ap.parse_args(argv)
    {"install": cmd_install, "update": cmd_update, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    main()
