"""测试报告：按范围（项目 / 版本 / 需求 / 测试用例 / 测试任务）从台账和需求情报生成 Markdown 报告。

数据只来自台账（AI 用 qa_record 记的结论）和需求情报（说明书 / 版本清单），不加工结论：
同一测试用例取范围内最新一次结论；没测的用例列为「未覆盖」；需求情报里待确认、不一致的条目原样列出交策划。
"""
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jobs as J  # noqa: E402
import profile as P  # noqa: E402
import record as R  # noqa: E402

VNAME = {"pass": "✅ 通过", "fail": "❌ 失败", "mismatch": "⚠️ 不一致", "observe": "🔍 观察", "blocked": "⛔ 受阻", "skip": "➖ 跳过"}
ORDER = ("fail", "mismatch", "blocked", "observe", "skip", "pass")
JUDGED = ("pass", "fail", "mismatch")


def _retest_cell(rt, none="**未补测**"):
    if not rt:
        return none
    if rt.get("verdict") == "waive":
        return "确认不用测" + (f"：{_cell(rt.get('note'), 200)}" if rt.get("note") else "")
    return R.RETEST_VERDICTS.get(rt.get("verdict"), rt.get("verdict")) + (f"：{_cell(rt.get('note'), 200)}" if rt.get("note") else "")


def _cell(v, n=160):
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = "；".join(str(x) for x in v)
    elif isinstance(v, dict):
        v = "；".join(f"{k}={x}" for k, x in v.items())
    v = str(v).replace("|", "\\|").replace("\n", " ").strip()
    return v if len(v) <= n else v[:n] + "…"


def _t(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else ""


def collect(project, version=None, feature=None, tp=None, job_id=None, rows=None, platform=None):
    """范围内的数据：结论行（每个用例最新一条）、应测用例、需求情报里的待确认 / 不一致。"""
    if not project:
        raise ValueError("缺项目名")
    job = J.find(job_id) if job_id else None
    platform = (platform or "").lower() or None
    if job:
        version = version or job.get("version")
        platform = platform or job.get("platform")
    # 任务报告带上挂在它下面的回归任务的结论：回归通过 / 未通过后，报告里这条用例就是回归后的最新结论
    regress_ids = {x["id"] for x in J.list_jobs(project, None, 1000) + J.shared_jobs(project) if x.get("parent_job") == job_id and x.get("kind") == "regress"} if job_id else set()
    job_ids = {job_id} | regress_ids
    allr = rows if rows is not None else R.ledger()
    sel = [r for r in allr if r.get("project") == project
           and (not job_id or r.get("job_id") in job_ids)
           and (not version or job_id or version in (r.get("test_version"), r.get("app_version")))
           and (not feature or r.get("feature") == feature)
           and (not tp or r.get("id") == tp)
           and (not platform or (r.get("platform") or "").lower() == platform)]
    sel.sort(key=lambda r: r.get("t") or 0)
    latest, runs, first = {}, {}, {}
    for r in sel:
        k = (r.get("feature") or "", r.get("id"))
        latest[k] = r
        runs.setdefault(k, []).append(r)
        if r.get("job_id") not in regress_ids:
            first[k] = r   # 首轮（主任务里）的最新结论
    for k, r in list(latest.items()):   # 回归结论沿用原问题的处理状态 / Jira（问题登记在首轮那条结论上）
        if r.get("job_id") in regress_ids and (first.get(k) or {}).get("issue"):
            latest[k] = {**r, "issue": first[k]["issue"]}
    regressed = [{"first": first.get(k), "now": r} for k, r in latest.items() if r.get("job_id") in regress_ids]
    # 应测范围：任务的用例 / 版本清单的需求 / 单个需求的全部用例
    expected, feats, notes = [], [], {"pending": [], "inconsistencies": [], "routed": [], "missing_brief": []}
    vmeta = None
    if job:
        expected = [(it["feature"], it.get("id"), it.get("title")) for it in job["items"] if it.get("id")]
        feats = list(dict.fromkeys(it["feature"] for it in job["items"]))
    else:
        if version:
            try:
                vmeta = P.load_version(project, version)
                feats = [x["name"] for x in vmeta["requirements"]]
            except FileNotFoundError:
                feats = []
        if feature:
            feats = [feature]
        for f in feats:
            try:
                b = P.load_feature(project, f, version)
            except Exception:  # noqa: BLE001
                notes["missing_brief"].append(f)
                continue
            for x in b.get("test_points") or []:
                if x.get("id") and (not tp or x["id"] == tp):
                    expected.append((f, x["id"], x.get("title")))
    for f in feats:
        try:
            b = P.load_feature(project, f, version)
        except Exception:  # noqa: BLE001
            continue
        for it in b.get("inconsistencies") or []:
            if it["resolved"]:
                continue
            if it["kind"] in P.BLOCKING_KINDS:
                notes["inconsistencies"].append((f, it["value"]))
            else:
                notes["routed"].append((f, it["kind"], it["value"]))
        for k in b.get("unconfirmed") or []:   # 只列期望类字段；入口 / 造数 / 观察等操作类字段以实测为准
            v = (b.get("fields") or {}).get(k) or {}
            notes["pending"].append((f, k, v.get("ref") or v.get("source") or ""))
    uncovered = [e for e in expected if (e[0], e[1]) not in latest]
    return {"project": project, "version": version, "feature": feature, "tp": tp, "job": job, "vmeta": vmeta, "platform": platform,
            "latest": list(latest.values()), "runs": runs, "first": list(first.values()), "regressed": regressed, "regress_jobs": sorted(regress_ids), "expected": expected, "uncovered": uncovered, "notes": notes, "all": sel}


def counts(rows):
    c = {}
    for r in rows:
        c[r.get("verdict")] = c.get(r.get("verdict"), 0) + 1
    judged = sum(c.get(v, 0) for v in JUDGED)
    return c, (c.get("pass", 0) / judged if judged else None)


def markdown(project, version=None, feature=None, tp=None, job_id=None, rows=None, platform=None):
    d = collect(project, version, feature, tp, job_id, rows, platform)
    latest, job = d["latest"], d["job"]
    c, rate = counts(latest)
    scope = " / ".join(x for x in (project, f"版本 {d['version']}" if d["version"] else "", f"需求 {feature}" if feature else "",
                                   f"用例 {tp}" if tp else "", f"任务 {job_id}" if job_id else "",
                                   J.PLATFORMS.get(d["platform"], "") if d["platform"] else "") if x)
    sessions = sorted({r.get("session_id") for r in d["all"] if r.get("session_id")})
    agents = sorted({r.get("agent") for r in d["all"] if r.get("agent")})
    models = sorted({r.get("model") or r.get("serial") for r in d["all"] if r.get("model") or r.get("serial")})
    apps = sorted({f"{r.get('app_version')}({r.get('app_code')})" if r.get("app_code") else r.get("app_version") for r in d["all"] if r.get("app_version")})
    L = [f"# 测试报告：{scope}", "",
         f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}（device-qa 控制台，数据来自测试台账与需求情报）"]
    if d["vmeta"]:
        vm = d["vmeta"]
        L.append(f"- 版本：{vm.get('version')} {vm.get('title') or ''}（{P.VERSION_STATUS.get(vm.get('status'), vm.get('status') or '')}"
                 + (f"，计划上线 {vm['release_date']}" if vm.get("release_date") else "") + "）")
    if job:
        L.append(f"- 测试任务：{job['title']}（{J.STATUS.get(job['status'])}，创建 {_t(job.get('created'))}，执行者 {(job.get('claimed') or {}).get('agent') or '—'}）")
    L += [f"- 包版本：{'、'.join(apps) or '—'}；机型：{'、'.join(models) or '—'}；执行者：{'、'.join(agents) or '—'}；会话 {len(sessions)} 个",
          f"- 应测用例 {len(d['expected']) or len(latest)} 条，已有结论 {len(latest)} 条，未覆盖 {len(d['uncovered'])} 条", "",
          "## 一、结论概览", "",
          ("| 轮次 | " if d["regressed"] else "| ") + " | ".join(VNAME[v] for v in ORDER) + " | 通过率 |", "|" + "---|" * (len(ORDER) + 1 + bool(d["regressed"])),
          *([(lambda c0, r0: "| 首轮 | " + " | ".join(str(c0.get(v, 0)) for v in ORDER) + f" | {'%.1f%%' % (r0 * 100) if r0 is not None else '—'} |")(*counts(d["first"])),
             "| 回归后 | " + " | ".join(str(c.get(v, 0)) for v in ORDER) + f" | {'%.1f%%' % (rate * 100) if rate is not None else '—'} |"] if d["regressed"] else
            ["| " + " | ".join(str(c.get(v, 0)) for v in ORDER) + f" | {'%.1f%%' % (rate * 100) if rate is not None else '—'} |"]), "",
          "> 通过率 = 通过 /（通过 + 失败 + 不一致）；观察、受阻、跳过不计入。不一致 = 需求、配置、表现对不上，交策划确认，不判谁对。", ""]
    open_unc = [r for r in latest if r.get("uncovered") and not r.get("retest")]
    if open_unc:
        L += [f"> ⚠ 上表的结论里有 {len(open_unc)} 条「待补测」（只测了一部分，还没人工补测），其中按通过算的 "
              f"{sum(r.get('verdict') == 'pass' for r in open_unc)} 条只是「部分通过」（测到的部分通过），不代表完整通过，见「待补测」一节。", ""]
    plats = sorted({(r.get("platform") or "").lower() for r in d["all"] if r.get("platform")})
    if not d["platform"] and len(plats) > 1:   # 同一版本在 Android / iOS 分别测：分平台列一遍（各平台每个用例取该平台最新结论）
        L += ["**分平台：**", "", "| 平台 | 已有结论 | " + " | ".join(VNAME[v] for v in ORDER) + " | 通过率 |", "|---|---|" + "---|" * (len(ORDER) + 1)]
        for pf in plats:
            pl = {}
            for r in d["all"]:
                if (r.get("platform") or "").lower() == pf:
                    pl[(r.get("feature") or "", r.get("id"))] = r
            pc, pr = counts(list(pl.values()))
            L.append(f"| {J.PLATFORMS.get(pf, pf)} | {len(pl)} | " + " | ".join(str(pc.get(v, 0)) for v in ORDER)
                     + f" | {'%.1f%%' % (pr * 100) if pr is not None else '—'} |")
        L += ["", "> 上面的总表和明细按每个用例最新一条结论（不分平台）；要单看一个平台，在控制台切到该平台再生成报告。", ""]
    if job and job.get("summary"):
        L += ["**AI 执行总结：**", "", job["summary"], ""]
    if d["regressed"]:
        L += [f"> 含 {len(d['regress_jobs'])} 个回归任务的结论：下面的问题清单与用例明细按回归后的最新结论；每条的原结论见「回归记录」。", ""]
    probs = sorted([r for r in latest if r.get("verdict") in ("fail", "mismatch", "blocked")], key=lambda r: ORDER.index(r.get("verdict")))
    L += ["## 二、需要关注的问题", ""]
    if probs:
        for i, r in enumerate(probs, 1):
            it = r.get("issue") or {}
            L += [f"### {i}. {VNAME[r['verdict']]} {r.get('title') or r.get('id')}", "",
                  f"- 需求 / 用例：{r.get('feature') or '—'} / `{r.get('id')}`；平台 {J.PLATFORMS.get((r.get('platform') or '').lower(), r.get('platform') or '—')}"
                  f"（{r.get('model') or r.get('serial') or '—'}，包 {r.get('app_version') or '—'}）；时间 {_t(r.get('t'))}；会话 `{r.get('session_id')}`",
                  f"- 期望：{_cell(r.get('expected'), 600) or '—'}（依据：{r.get('basis') or '—'}）",
                  f"- 实际：{_cell(r.get('actual'), 600) or '—'}"]
            if r.get("steps"):
                L.append("- 复现步骤：" + "；".join(f"{n}. {s}" for n, s in enumerate(r["steps"], 1)))
            if r.get("evidence"):
                L.append("- 证据：" + "；".join(str(x) for x in r["evidence"]))
            if r.get("note"):
                L.append(f"- 备注：{_cell(r['note'], 600)}")
            L.append(f"- 处理状态：{R.ISSUE_STATUS.get(it.get('status'), '未登记')}"
                     + (f"；Jira {it['jira']}" if it.get("jira") else "") + (f"；负责人 {it['owner']}" if it.get("owner") else ""))
            L.append("")
    else:
        L += ["无失败、不一致或受阻的用例。", ""]
    partial = [r for r in latest if r.get("uncovered")]
    if partial:
        L += ["## 待补测（用例只测了一部分）", "", "| 需求 | 用例 | 结论 | 没测到的部分 | 人工补测 | 会话 |", "|---|---|---|---|---|---|"]
        for r in sorted(partial, key=lambda r: (r.get("feature") or "", r.get("id") or "")):
            vn = "部分通过" if r.get("verdict") == "pass" and not r.get("retest") else VNAME.get(r.get("verdict"), r.get("verdict"))
            L.append(f"| {_cell(r.get('feature'))} | {_cell(r.get('title'))}<br>`{r.get('id')}` | {vn} | "
                     f"{_cell(r.get('uncovered'), 400)} | {_retest_cell(r.get('retest'))} | `{r.get('session_id')}` |")
        L += ["", "> 结论只代表测到的那部分；没测到的部分要另外安排补测。", ""]
    manual = [r for r in latest if r.get("manual_needs")]
    if manual:   # 缺测试能力、开测前就转人工的用例：不是缺陷也不是环境故障，交 QA 手测
        by = {}
        for r in manual:
            for n in r["manual_needs"]:
                by[n] = by.get(n, 0) + 1
        L += ["## 人工清单（缺测试能力，交 QA 手测）", "", "| 需求 | 用例 | 需要的能力 | 人工测 |", "|---|---|---|---|"]
        for r in sorted(manual, key=lambda r: (r.get("feature") or "", r.get("id") or "")):
            L.append(f"| {_cell(r.get('feature'))} | {_cell(r.get('title'))}<br>`{r.get('id')}` | {_cell('、'.join(r['manual_needs']), 200)} | {_retest_cell(r.get('retest'), '**未测**')} |")
        L += ["", "> 按能力合计：" + "；".join(f"{k} {v} 条" for k, v in sorted(by.items(), key=lambda x: -x[1]))
              + "。补上对应能力（项目配置 capabilities，见 docs/11 §9）后这些用例就能自动测。", ""]
    if d["regressed"]:
        L += ["## 回归记录", "", "| 需求 | 用例 | 原结论 | 回归结论 | Jira | 处理状态 | 回归任务 | 包版本 | 回归时间 |", "|---|---|---|---|---|---|---|---|---|"]
        for x in sorted(d["regressed"], key=lambda x: x["now"].get("t") or 0):
            f0, n0 = x["first"] or {}, x["now"]
            it = f0.get("issue") or {}
            L.append(f"| {_cell(n0.get('feature'))} | {_cell(n0.get('title'))}<br>`{n0.get('id')}` | {VNAME.get(f0.get('verdict'), f0.get('verdict') or '—')} | "
                     f"{VNAME.get(n0.get('verdict'), n0.get('verdict'))} | {it.get('jira') or '—'} | {R.ISSUE_STATUS.get(it.get('status'), '—')} | "
                     f"`{n0.get('job_id')}` | {n0.get('app_version') or '—'} | {_t(n0.get('t'))} |")
        L.append("")
    L += ["## 三、用例明细", "", "| 需求 | 用例 | 结论 | 期望 | 实际 | 依据 | 执行次数 | 时间 |", "|---|---|---|---|---|---|---|---|"]
    for r in sorted(latest, key=lambda r: (r.get("feature") or "", ORDER.index(r.get("verdict")) if r.get("verdict") in ORDER else 9)):
        k = (r.get("feature") or "", r.get("id"))
        L.append(f"| {_cell(r.get('feature'))} | {_cell(r.get('title'))}<br>`{r.get('id')}` | {VNAME.get(r.get('verdict'), r.get('verdict'))} | "
                 f"{_cell(r.get('expected'))} | {_cell(r.get('actual'))} | {_cell(r.get('basis'), 60)} | {len(d['runs'].get(k, []))} | {_t(r.get('t'))} |")
    if not latest:
        L.append("| — | 范围内还没有测试结论 | | | | | | |")
    L.append("")
    if d["uncovered"]:
        L += ["## 四、未覆盖的用例", "", "| 需求 | 用例 | 标题 |", "|---|---|---|"]
        L += [f"| {_cell(f)} | `{i}` | {_cell(t)} |" for f, i, t in d["uncovered"]]
        L.append("")
    n = d["notes"]
    if n["pending"] or n["inconsistencies"] or n["missing_brief"]:
        L += ["## 五、需求情报里待策划确认的事项", ""]
        if n["missing_brief"]:
            L.append("- 还没有需求情报的需求：" + "、".join(n["missing_brief"]))
        if n["inconsistencies"]:
            L += ["", "**需求 / 配置 / 表现不一致（需策划定夺）：**", ""] + [f"- [{f}] {_cell(it, 400)}" for f, it in n["inconsistencies"]]
        if n.get("routed"):
            kinds = P.INCONSISTENCY_KINDS
            cnt = {}
            for _, k, _ in n["routed"]:
                cnt[k] = cnt.get(k, 0) + 1
            L += ["", "**已分流、不需策划处理的不一致：** " + "；".join(f"{kinds[k]['label']} {c} 条" for k, c in cnt.items()) + "（明细见控制台需求情报「不一致清单」）"]
        if n["pending"]:
            L += ["", f"**期望值未确认的字段（{len(n['pending'])} 个，相关用例只能判「观察」）：**", ""]
            L += [f"- [{f}] {k}" + (f"（{_cell(ref, 120)}）" if ref else "") for f, k, ref in n["pending"][:80]]
            if len(n["pending"]) > 80:
                L.append(f"- …… 另 {len(n['pending']) - 80} 个，见控制台需求情报")
        L.append("")
    if sessions:
        L += ["## 六、测试会话", ""] + [f"- `{s}`（控制台 → 监控室 → 会话回放）" for s in sessions[:50]] + [""]
    L += ["---", "", "| 确认人 | 角色 | 确认时间 | 备注 |", "|---|---|---|---|", "| | QA | | |", "| | 策划 | | |", "| | 程序 | | |", ""]
    _NUM = "一二三四五六七八九十"
    k = 0
    for i, line in enumerate(L):   # 章节按实际出现的顺序重新编号（待补测 / 人工清单 / 回归记录是按需出现的）
        if line.startswith("## "):
            k += 1
            L[i] = "## " + (_NUM[k - 1] if k <= len(_NUM) else str(k)) + "、" + re.sub(r"^[一二三四五六七八九十]+、", "", line[3:])
    return {"markdown": "\n".join(L), "counts": c, "pass_rate": rate, "covered": len(latest), "expected": len(d["expected"]),
            "uncovered": len(d["uncovered"]), "problems": len(probs), "scope": scope,
            "skipped_open": sum(1 for r in latest if r.get("verdict") == "skip" and not r.get("retest")),   # AI 没测、还没人工接手
            "partial_open": len(open_unc), "regressed": bool(d["regressed"]), "manual": len(manual), "sessions": len(sessions)}
