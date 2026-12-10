#!/usr/bin/env python3
"""变更情报（change note）：开发 AI 做完一张工单 / 一个改动时，在同一个会话里顺手写下的一小份「这次改了什么、依据是谁说的、怎么触发、怎么看」，
随代码一起提交到项目仓库 <项目仓库>/Tools/device_qa/changes/<编号>.json（或 .device-qa/changes/）。

为什么要它：现在的版本情报是另一个 AI 事后从代码反推意图，推不出来的就成了待确认项；而写代码的那个会话里，意图、策划的原话、
临时取舍本来都在，用完就丢了。变更情报把它们在源头留下来，生成版本情报时先汇总它们，再用 git 记录查漏。

格式（字段都可省，id 和 changes 必填）：
{
  "id": "FOODF1-123",                       // 工单号；没有工单的用简短英文名
  "version": "1.0.8",                       // 计划随哪个版本发；不知道就不写
  "feature": "endless_gift",                // 属于哪个需求 / 功能（版本清单 requirements 的 name；不确定写最接近的）
  "title": "无尽礼包循环段改为 12 格",
  "date": "2026-12-10", "author": "开发者名 / AI 名",
  "commits": ["0fd94d4"],                   // 这次改动的提交（短哈希即可）；提交前写不出来的留空，查漏按工单号对
  "intent": [                               // 每条规则点的依据：谁说的、原话是什么
    {"rule": "循环段从第 32 格到第 43 格，共 12 格", "from": "planner", "who": "邓豪", "quote": "循环段改成最后 12 格", "ref": "FOODF1-123 描述"},
    {"rule": "领完全部格后入口不消失，等本期结束", "from": "ai", "ref": "EconomyEndlessGift.cs:201", "why": "工单没写，沿用原作做法"}
  ],                                        // from：planner 策划 / dev 程序 / qa / ticket 工单原文 / port 原作 / ai 自己定的
  "changes": [                              // 实际改了什么
    {"what": "循环起点改读 tbendlessgift.loop", "code": ["Assets/Scripts/Economy/EconomyEndlessGift.cs:107-140"], "config": ["tbendlessgift.loop"]}
  ],
  "how_to_test": {                          // 怎么触发、怎么看（写情报的 AI 直接抄进 entry / setup / observe / probes）
    "entry": "大厅右上无尽礼包入口 → EndlessGiftWindow",
    "setup": [{"gm": ["Economy", "EndlessSetIndex", 31], "why": "跳到循环段前一格"}],
    "observe": ["探针 endless_index", "日志 [EndlessGift] loop to"],
    "probes": {"endless_index": {"reflect": "Economy.EndlessGift.Instance.Index"}},
    "gm_added": ["Economy.EndlessSetIndex"]
  },
  "needs": ["iap"],                         // 验证它需要的测试能力（caps.py），没有就不写
  "review": [{"what": "付费格价格沿用 tbshop 1201~1206", "kind": "money", "reason": "价格没改但计费点映射动了"}],
  "not_done": ["断网时的提示文案还没做"],   // 没做完 / 留了坑的
  "impact": ["大厅入口红点刷新时机一并改了"]  // 顺带影响到的别的功能
}

intent 里 from=planner / dev / qa 且带 who + quote 的，是人在源头已经表过态的规则：写版本情报时这类规则对应的字段可以直接写
confirmed_by=who、confirm_quote=quote、ref="变更情报 <id>"，不用再进待确认问一遍。quote 必须是那个人的原话（工单描述 / 评论 / 对话里的原句），
AI 自己概括的不算，写 from="ai"。

命令行（在项目仓库根目录执行）：
    python3 <device-qa>/changenote.py new FOODF1-123 --feature endless_gift --title "…"    # 生成一份空模板
    python3 <device-qa>/changenote.py list                                                  # 列出已有的变更情报和格式问题
    python3 <device-qa>/changenote.py check --since release/1.0.7                           # 查漏：这个发版点之后哪些提交没有变更情报
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

DIRS = (os.path.join("Tools", "device_qa", "changes"), os.path.join(".device-qa", "changes"))
FROM = {"planner": "策划", "dev": "程序", "qa": "QA", "ticket": "工单原文", "port": "原作", "ai": "AI 自定"}
HUMAN_FROM = ("planner", "dev", "qa")
_KEY_RE = re.compile(r"[A-Z][A-Z0-9]+-\d+")
_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
# 只动了这些路径的提交不需要变更情报（文档、工具自身、情报文件）
IGNORE_PREFIX = ("docs/", "Docs/", ".claude/", ".device-qa/", "Tools/device_qa/", ".github/", ".serena/")
IGNORE_SUFFIX = (".md", ".meta")


def _git(repo, *args):
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def notes_dir(repo, create=False):
    """项目仓库里放变更情报的目录：已有的那个；都没有时返回默认位置（create=True 才建）。"""
    for d in DIRS:
        p = os.path.join(repo, d)
        if os.path.isdir(p):
            return p
    p = os.path.join(repo, DIRS[0])
    if create:
        os.makedirs(p, exist_ok=True)
    return p


def repo_of(project):
    """项目的本机代码仓库：设置 project_repos / 配置表快照来源记录 / projects.json → 项目配置所在仓库。找不到返回 None。"""
    try:
        import configsync as CS
        import profile as P
        prof = P.load(project)
        snap = CS.find_snapshot_root(project)
        for _, p in CS.project_repo_candidates(project, snap):
            if os.path.isdir(p):
                return p
        root = P.project_root(prof)
        return root if root and os.path.isdir(os.path.join(root, ".git")) else None
    except Exception:  # noqa: BLE001
        return None


def validate(note):
    """格式问题清单（空 = 没问题）。只查会让下游用错的问题，不挑字段全不全。"""
    bad = []
    if not isinstance(note, dict):
        return ["应是 JSON 对象"]
    if not note.get("id") or not _ID_RE.fullmatch(str(note["id"])):
        bad.append("缺 id（工单号或简短英文名）")
    ch = note.get("changes")
    if not isinstance(ch, list) or not ch or not all(isinstance(c, dict) and c.get("what") for c in ch):
        bad.append("changes 至少一条，每条要有 what")
    for i, it in enumerate(note.get("intent") or []):
        if not isinstance(it, dict) or not it.get("rule"):
            bad.append(f"intent[{i}] 缺 rule")
            continue
        f = it.get("from")
        if f not in FROM:
            bad.append(f"intent[{i}].from 只能是 {list(FROM)}")
        elif f in HUMAN_FROM and not (it.get("who") and it.get("quote")):
            bad.append(f"intent[{i}] 写了 from={f} 却没有 who / quote：人说的话要留名字和原话，否则改成 from=ai")
    for i, r in enumerate(note.get("review") or []):
        if not isinstance(r, dict) or not r.get("what"):
            bad.append(f"review[{i}] 缺 what")
    for k in ("needs", "not_done", "impact", "commits"):
        if note.get(k) is not None and not isinstance(note[k], list):
            bad.append(f"{k} 应是列表")
    return bad


def load_all(repo):
    """仓库里全部变更情报：[{…原文, _file, _problems}]，按日期新 → 旧。"""
    out = []
    for d in DIRS:
        base = os.path.join(repo, d)
        if not os.path.isdir(base):
            continue
        for fn in sorted(os.listdir(base)):
            if not fn.endswith(".json"):
                continue
            p = os.path.join(base, fn)
            try:
                with open(p, encoding="utf-8") as f:
                    note = json.load(f)
                probs = validate(note)
            except (OSError, ValueError) as e:
                note, probs = {"id": fn[:-5]}, [f"读不了：{e}"]
            if not isinstance(note, dict):
                note = {"id": fn[:-5]}
            out.append({**note, "_file": os.path.relpath(p, repo), "_problems": probs})
    out.sort(key=lambda n: str(n.get("date") or ""), reverse=True)
    return out


def for_version(repo, version=None, features=None):
    """生成某个版本的情报时该读哪些：version 相同或没写 version 的；features 给了再按需求过滤（没写 feature 的保留）。"""
    out = []
    for n in load_all(repo):
        if version and n.get("version") and str(n["version"]) != str(version):
            continue
        if features and n.get("feature") and n["feature"] not in features:
            continue
        out.append(n)
    return out


def human_intents(note):
    """这份变更情报里人已经表过态的规则点（可以直接当确认用）。"""
    return [it for it in note.get("intent") or [] if isinstance(it, dict) and it.get("from") in HUMAN_FROM and it.get("who") and it.get("quote")]


def _relevant(files):
    return [f for f in files if not f.startswith(IGNORE_PREFIX) and not f.endswith(IGNORE_SUFFIX)]


def check(repo, since, until="HEAD"):
    """查漏：since..until 之间的提交，哪些已经有变更情报（按提交哈希或工单号对上），哪些没有。
    返回 {since, commits, covered, gaps: [{key, commits: [{hash, subject, files}]}], notes, problems}。合并提交、只改文档 / 工具目录的提交不算。"""
    log = _git(repo, "log", "--no-merges", "--name-only", "--pretty=format:%x01%h%x02%s", f"{since}..{until}")
    if log is None:
        raise ValueError(f"git log {since}..{until} 失败：确认在项目仓库里执行、发版点写对了（tag / 分支 / 提交）")
    commits = []
    for blk in log.split("\x01")[1:]:
        head, _, rest = blk.partition("\n")
        h, _, subj = head.partition("\x02")
        files = _relevant([x.strip() for x in rest.splitlines() if x.strip()])
        if files:
            commits.append({"hash": h, "subject": subj, "files": files, "keys": _KEY_RE.findall(subj)})
    notes = load_all(repo)
    by_hash = {}
    by_key = {}
    for n in notes:
        for c in n.get("commits") or []:
            by_hash[str(c)[:7]] = n["id"]
        for k in _KEY_RE.findall(str(n.get("id") or "")) + _KEY_RE.findall(str(n.get("jira") or "")):
            by_key[k] = n["id"]
    covered, gaps = [], {}
    for c in commits:
        note = by_hash.get(c["hash"][:7]) or next((by_key[k] for k in c["keys"] if k in by_key), None)
        if note:
            covered.append({"hash": c["hash"], "note": note})
        else:
            g = gaps.setdefault(c["keys"][0] if c["keys"] else "（无工单号）", [])
            g.append({"hash": c["hash"], "subject": c["subject"], "files": c["files"][:8], "more_files": max(0, len(c["files"]) - 8)})
    return {"since": since, "commits": len(commits), "covered": len(covered),
            "gaps": [{"key": k, "commits": v} for k, v in gaps.items()],
            "notes": [{"id": n.get("id"), "feature": n.get("feature"), "version": n.get("version"), "file": n["_file"]} for n in notes],
            "problems": [{"file": n["_file"], "problems": n["_problems"]} for n in notes if n["_problems"]]}


def scaffold(repo, nid, feature=None, title=None, version=None, author=None):
    if not _ID_RE.fullmatch(nid or ""):
        raise ValueError("编号只能是字母数字 . _ -")
    p = os.path.join(notes_dir(repo, create=True), nid + ".json")
    if os.path.exists(p):
        raise ValueError(f"已经有 {p}：直接改它")
    note = {"id": nid, **({"version": version} if version else {}), "feature": feature or "", "title": title or "",
            "date": time.strftime("%Y-%m-%d"), "author": author or "", "commits": [],
            "intent": [{"rule": "", "from": "ai", "ref": ""}],
            "changes": [{"what": "", "code": [], "config": []}],
            "how_to_test": {"entry": "", "setup": [], "observe": [], "probes": {}, "gm_added": []},
            "needs": [], "review": [], "not_done": [], "impact": []}
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps(note, ensure_ascii=False, indent=2) + "\n")
    return p


def main():
    ap = argparse.ArgumentParser(description="变更情报：新建模板 / 列出 / 查漏")
    ap.add_argument("--repo", default=".", help="项目仓库根目录（默认当前目录）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", help="生成一份空模板")
    n.add_argument("id")
    n.add_argument("--feature")
    n.add_argument("--title")
    n.add_argument("--version")
    n.add_argument("--author")
    sub.add_parser("list", help="列出已有的变更情报和格式问题")
    c = sub.add_parser("check", help="查漏：发版点之后哪些提交没有变更情报")
    c.add_argument("--since", required=True, help="上一个发版点（tag / 分支 / 提交）")
    c.add_argument("--until", default="HEAD")
    a = ap.parse_args()
    repo = os.path.abspath(a.repo)
    try:
        if a.cmd == "new":
            print(scaffold(repo, a.id, a.feature, a.title, a.version, a.author))
        elif a.cmd == "list":
            notes = load_all(repo)
            print(json.dumps([{"id": x.get("id"), "feature": x.get("feature"), "version": x.get("version"), "title": x.get("title"),
                               "file": x["_file"], "problems": x["_problems"]} for x in notes], ensure_ascii=False, indent=2))
            sys.exit(1 if any(x["_problems"] for x in notes) else 0)
        else:
            r = check(repo, a.since, a.until)
            print(json.dumps(r, ensure_ascii=False, indent=2))
            sys.exit(1 if r["gaps"] or r["problems"] else 0)
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
