#!/usr/bin/env python3
"""把一个项目的全部功能说明书（<配置目录>/features/<项目>/*.json）汇总成一份给 QA / 策划看的 Markdown（docs/11 §4.7、§4.8）。

    cd <项目仓库>   # 在项目目录里运行，自动发现项目配置
    python3 <device-qa>/brief_report.py --project <项目> > <待确认清单>.md

内容：覆盖总表（测试点按判据分级、探针数、待确认字段数）→ 三方不一致清单（需求 / 配置 / 代码）→ 每个功能待确认的期望字段与
"探索"级测试点。说明书改了就重跑；人确认后在说明书对应字段 / 测试点填 confirmed_by（只能由策划 / QA 填）。

出情报收尾都会跑这个脚本，所以顺手同步配置仓库里的配置表快照（configsync.auto_sync：项目在配置仓库里、本机有项目仓库、
快照过期才同步，只提交快照文件、不推送），结果打到 stderr；--no-sync-config 关掉。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile as P  # noqa: E402
import configsync as CS  # noqa: E402


def _s(v, n=160):
    t = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    t = t.replace("|", "／").replace("\n", " ")
    return t if len(t) <= n else t[: n - 1] + "…"


def _routed(b):
    n = sum(v for k, v in b["inconsistency_counts"].items() if k in P.INCONSISTENCY_KINDS and k not in P.BLOCKING_KINDS)
    return f"（另 {n} 条已分流）" if n else ""


def main(argv=None):
    ap = argparse.ArgumentParser(description="功能说明书总览与待确认清单")
    ap.add_argument("--project", help="项目名（见 project_list）；不给则用自动发现的默认项目")
    ap.add_argument("--no-sync-config", action="store_true", help="不顺手同步配置仓库里的配置表快照")
    a = ap.parse_args(argv)
    PROJECT = a.project or P.default_project()
    if not PROJECT:
        sys.exit("找不到项目：用 --project 指定，或在项目仓库目录里运行")
    if not a.no_sync_config:
        cs = CS.auto_sync(PROJECT)
        if cs["status"] in ("synced", "failed"):
            sys.stderr.write(f"[配置表快照] {cs['note']}" + (f"；{cs['commit_note']}" if cs.get("commit_note") else "")
                             + (f"；⚠ {cs['warning']}" if cs.get("warning") else "") + "\n")
    feats = [f for f in P.list_features(PROJECT) if "error" not in f]
    briefs = {f["name"]: P.load_feature(PROJECT, f["name"]) for f in feats}
    raws = {}
    for n, b in briefs.items():
        with open(b["path"], encoding="utf-8") as fh:
            raws[n] = json.load(fh)
    out = [f"# 功能说明书总览与待确认清单（{PROJECT}）", "",
           f"> 由 device-qa `brief_report.py --project {PROJECT}` 从说明书目录自动生成，**不要手改**，说明书改了重跑。",
           "> 说明书是开发侧 AI 读源码 + 配置表起草的测试情报：告诉真机测试 AI 怎么进功能、怎么造状态（GM）、怎么看内部数值（探针）、该测哪些点。",
           "> 判据：**已确认**（策划 / QA 在说明书填了 confirmed_by）可判通过 / 失败；**配置**（期望取自配置表，测试时现读表）可判「与配置一致 / 不一致」；"
           "**实现基线**（以当前实现为准，ref 指到代码行）可判「与实现一致 / 不一致」，是回归口径；**探索**只记录观察。",
           "> 确认方法：在说明书 JSON 对应字段或测试点里填 `confirmed_by`（姓名），有改动直接改 `value` / `expect`。", ""]
    out += ["## 1. 覆盖总表", "",
            "| 功能 | 标题 | 测试点：已确认 / 配置 / 实现 / 探索 | 探针 | 待确认字段 | 待定夺不一致 |", "|---|---|---|---|---|---|"]
    tot = [0, 0, 0, 0, 0, 0]
    for n, b in briefs.items():
        c = b["test_point_basis"]
        inc = b["inconsistency_counts"]["blocking"]
        row = [c["confirmed"], c["config"], c.get("impl", 0), c["explore"], len(b["probes"]), inc]
        tot = [a + x for a, x in zip(tot, row)]
        out.append(f"| `{n}` | {_s(b.get('title') or '', 40)} | {c['confirmed']} / {c['config']} / {c.get('impl', 0)} / {c['explore']} | {len(b['probes'])} | "
                   f"{len(b['unconfirmed'])} | {inc}{_routed(b)} |")
    out.append(f"| **合计 {len(briefs)} 份** | | {tot[0]} / {tot[1]} / {tot[2]} / {tot[3]} | {tot[4]} | | {tot[5]} |")
    out += ["", "## 2. 待定夺的不一致（只列事实，不判哪边对；说不清原需求的可直接「以实现为准」）", "",
            "> 只列「需策划定夺」「实现存疑（交程序）」两类；文档过时、说明书过期、配置冗余、备注已分流，见第 4 节。", ""]
    i = 0
    for n, b in briefs.items():
        for x in b["inconsistencies"]:
            if x["kind"] not in P.BLOCKING_KINDS or x["resolved"]:
                continue
            e = x["value"]
            i += 1
            if isinstance(e, dict):
                item = e.get("item") or e.get("项") or e.get("title") or ""
                parts = [f"{k}：{_s(v, 300)}" for k, v in e.items() if k not in ("item", "项", "title")]
                out.append(f"{i}. **[{n}] [{P.INCONSISTENCY_KINDS[x['kind']]['label']}] {_s(item, 80)}** — " + "；".join(parts))
            else:
                out.append(f"{i}. **[{n}]** {_s(e, 400)}")
    out += ["", "## 3. 各功能待确认项", ""]
    for n, b in briefs.items():
        out += [f"### `{n}` {b.get('title') or ''}", ""]
        pend = [(k, b["fields"][k]) for k in b["unconfirmed"]]   # 只列待确认的期望类字段（没依据的 + 标了 review 的）
        if pend:
            out += ["| 字段 | 判据 | 当前写法 | 依据 / 代码实现 | 确认人 |", "|---|---|---|---|---|"]
            for k, v in pend:
                rv = P.review_of(v)
                basis = {"config": "配置", "impl": "实现", "port": "原作"}.get(v["basis"], "待确认") + (f"（请看：{_s(rv['reason'], 60)}）" if rv else "")
                ref = v.get("ref") or v.get("impl_note") or ""
                out.append(f"| {k} | {basis} | {_s(v.get('value'), 140)} | {_s(ref, 140)} | ☐ |")
            out.append("")
        exp = [t for t in b["test_points"] if t["basis"] == "explore"]
        if exp:
            out.append("探索级测试点（补上期望并确认后可升为判据）：")
            for t in exp:
                note = t.get("note") or ""
                out.append(f"- ☐ `{t.get('id')}` {_s(t.get('title') or '', 80)}" + (f" — {_s(note, 160)}" if note else ""))
            out.append("")
    routed = [(n, x) for n, b in briefs.items() for x in b["inconsistencies"] if x["kind"] not in P.BLOCKING_KINDS and not x["resolved"]]
    if routed:
        out += ["## 4. 已分流的不一致（不阻塞定稿）", ""]
        for n, x in routed:
            e = x["value"]
            item = (e.get("item") or e.get("title") or "") if isinstance(e, dict) else _s(e, 200)
            out.append(f"- [{P.INCONSISTENCY_KINDS[x['kind']]['label']}] `{n}` {_s(item, 120)}")
        out.append("")
    out += ["---", "确认人：　　　　确认时间：　　　　备注：", ""]
    sys.stdout.write("\n".join(out))


if __name__ == "__main__":
    main()
