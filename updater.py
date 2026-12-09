"""工具自身的版本管理与更新：版本号在 tool_version.json，更新 = 从 GitHub 快进拉取本仓库（顺带拉取配置仓库）。

- version()：本地版本（tool_version.json）。
- check(fetch=True)：git fetch 后对比远端分支，返回是否有更新、远端版本号、新版本的更新说明、能不能自动更新。
- apply()：快进拉取本工具和全部配置仓库。控制台的后端代码监视线程看到 .py 变了会自动重启加载新代码，页面随后自动刷新。

只用 git 和标准库；不是 git 克隆（如下载的 zip）、有本地改动或和远端分叉时不硬改，报出原因让人处理。
"""
import json
import os
import threading
import time

import profile as P

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION_FILE = "tool_version.json"
_lock = threading.Lock()
_state = {"checked_at": None, "result": None}


def _load(text):
    try:
        d = json.loads(text)
        return d if isinstance(d, dict) else {}
    except (TypeError, ValueError):
        return {}


def info():
    """本地 tool_version.json 的内容。"""
    try:
        with open(os.path.join(TOOL_DIR, VERSION_FILE), encoding="utf-8") as f:
            return _load(f.read())
    except OSError:
        return {}


def version():
    return info().get("version") or "0.0.0"


def ver_key(v):
    out = []
    for part in str(v or "").replace("-", ".").split("."):
        out.append((0, int(part), "") if part.isdigit() else (1, 0, part))
    return out


def _git(*args, timeout=30):
    return P._git(TOOL_DIR, *args, timeout=timeout)


def _upstream():
    """当前分支跟踪的远端分支，如 origin/main；没有跟踪分支时退回 origin/<当前分支>。"""
    up = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if up:
        return up
    br = _git("rev-parse", "--abbrev-ref", "HEAD")
    return f"origin/{br}" if br and br != "HEAD" else None


def check(fetch=True):
    """检查更新。fetch=False 只用上次拉取到的远端信息（不联网）。结果缓存，cached() 可直接取。"""
    cur = info()
    res = {"current": cur.get("version") or "0.0.0", "current_date": cur.get("date"), "tool_dir": TOOL_DIR,
           "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"), "update_available": False, "can_update": False}
    head = _git("rev-parse", "--short", "HEAD")
    if head is None:
        res["reason"] = "本工具不是 git 克隆（例如下载的 zip），没法自动更新：请用 git clone 重新安装"
        return _save(res)
    res["head"] = head
    up = _upstream()
    if not up:
        res["reason"] = "当前不在任何分支上（detached HEAD），没法自动更新"
        return _save(res)
    res["upstream"] = up
    if fetch:
        remote, _, branch = up.partition("/")
        if _git("fetch", "-q", remote, branch, timeout=60) is None:
            res["fetch_error"] = "连不上远端（网络或 GitHub 权限），下面是上次拉取时的结果"
    counts = (_git("rev-list", "--left-right", "--count", f"HEAD...{up}") or "0 0").split()
    ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
    res.update(ahead=ahead, behind=behind)
    remote = _load(_git("show", f"{up}:{VERSION_FILE}"))
    res["latest"] = remote.get("version")   # 远端还没有版本文件时为 None
    res["latest_date"] = remote.get("date")
    res["notes"] = [e for e in remote.get("changelog") or []
                    if isinstance(e, dict) and ver_key(e.get("version")) > ver_key(res["current"])]
    if behind:
        res["commits"] = [ln for ln in (_git("log", "--format=%h %s", "-n", "20", f"HEAD..{up}") or "").splitlines() if ln]
    res["update_available"] = behind > 0
    dirty = [ln for ln in (_git("status", "--porcelain", "--untracked-files=no") or "").splitlines() if ln]
    if dirty:
        res["local_changes"] = len(dirty)
    if behind and ahead:
        res["reason"] = f"本地有 {ahead} 个远端没有的提交（和远端分叉），没法自动快进：请在 {TOOL_DIR} 手动处理"
    elif behind and dirty:
        res["reason"] = f"本工具目录有 {len(dirty)} 处本地改动，自动更新会冲突：请先还原或提交（QA 机器上不要手改工具代码）"
    res["can_update"] = bool(behind) and not res.get("reason")
    repos = []
    for r in P.profile_repos():
        i = P.repo_info(r)
        repos.append({"repo": r, "name": os.path.basename(r), "head": i.get("head"), "behind": i.get("behind") or 0,
                      "last_pull": i.get("last_pull"), "local_changes": i.get("local_changes") or 0})
    res["profile_repos"] = repos
    return _save(res)


def _save(res):
    with _lock:
        _state.update(checked_at=time.time(), result=res)
    return res


def cached(max_age=None):
    """上次检查的结果；没检查过或比 max_age 秒还旧时返回 None。"""
    with _lock:
        r, t = _state["result"], _state["checked_at"]
    if r is None or (max_age is not None and time.time() - (t or 0) > max_age):
        return None
    return r


def apply(include_repos=True):
    """快进拉取本工具（和全部配置仓库）。返回 {ok, from, to, results:[{target, ok, msg}], restart}。"""
    import qa_setup as QS
    before = version()
    old_head = _git("rev-parse", "HEAD")
    results = []
    ok, msg = QS.pull(TOOL_DIR, ignore_untracked=True)
    results.append({"target": "工具", "path": TOOL_DIR, "ok": ok, "msg": msg})
    if include_repos:
        for r in P.profile_repos():
            rok, rmsg = QS.pull(r)
            results.append({"target": "配置仓库 " + os.path.basename(r), "path": r, "ok": rok, "msg": rmsg})
    new_head = _git("rev-parse", "HEAD")
    changed = bool(old_head and new_head and old_head != new_head)
    py_changed = changed and any(n.endswith(".py") and "/" not in n
                                 for n in (_git("diff", "--name-only", old_head, new_head) or "").splitlines())
    after = version()
    check(fetch=False)
    return {"ok": all(x["ok"] for x in results), "from": before, "to": after, "tool_changed": changed,
            "restart": py_changed, "results": results}


def watch(get_hours, stop=None):
    """后台定时检查（控制台用）。get_hours() 返回检查间隔（小时，每轮重新读，设置改了立即生效）；<=0 不检查。"""
    time.sleep(5)   # 启动后稍等，别和首屏请求抢
    last = 0.0
    while not (stop and stop.is_set()):
        hours = get_hours()
        if hours > 0 and time.time() - last >= hours * 3600:
            last = time.time()
            try:
                check(fetch=True)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(60)

