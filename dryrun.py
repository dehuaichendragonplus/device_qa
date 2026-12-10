"""干跑校准：情报写完、正式开测之前，上真机把每条用例的入口 / 造数 / 探针 / 观察点走一遍，只确认「测得出来」，不判对错。

结果不进台账，写在用例自己身上（情报文件 test_points[].dryrun）：
    "dryrun": {"ok": true, "at": "2026-12-10", "job": "j…", "conn": "adb", "app": "1.0.8", "issues": ["…"], "fixed": ["…"]}
缺测试能力、按这次的连接方式只能转人工的用例记 {"manual": true, …}（不写 ok）：没走，不等于走不通；换个连接方式（如 USB）可能就能测。
干跑中发现用例需要当前没有的测试能力，把能力名补进用例的 needs（caps.py），以后开测前自动转人工。
用例的操作信息（steps / setup / observe）之后被改过，标记不会自动失效——重新干跑即可覆盖；控制台按「标记是否存在 + ok」显示。
"""
import json
import time

import basemerge as BM
import profile as P


class DryrunError(Exception):
    pass


def apply(project, version, results, job=None, conn=None, app=None):
    """results：[{feature, id, ok, issues?, needs?, fixed?}]。按需求找到这次测试实际用的那份情报文件，逐条写 dryrun 标记、合并 needs。"""
    if not isinstance(results, list) or not results:
        raise DryrunError("没有要回写的干跑结果")
    today = time.strftime("%Y-%m-%d")
    files, done, skipped = {}, [], []
    paths = {}
    for r in results:
        if not isinstance(r, dict) or not r.get("feature") or not r.get("id"):
            skipped.append({"item": r, "reason": "缺 feature / id"})
            continue
        manual = bool(r.get("manual")) and r.get("ok") is not True
        if not manual and not isinstance(r.get("ok"), bool):
            skipped.append({"feature": r["feature"], "id": r["id"], "reason": "ok 要写 true / false"})
            continue
        f = r["feature"]
        if f not in paths:
            try:
                src = P.resolve_feature(project, f, version)
            except ValueError as e:
                skipped.append({"feature": f, "id": r["id"], "reason": str(e)})
                continue
            paths[f] = src["path"] if src else None
        p = paths[f]
        if not p:
            skipped.append({"feature": f, "id": r["id"], "reason": "没有这个需求的情报"})
            continue
        raw = files.get(p)
        if raw is None:
            with open(p, encoding="utf-8") as fh:
                raw = files[p] = json.load(fh)
        tps = raw.get("test_points") or []
        idx = next((i for i, t in enumerate(tps) if isinstance(t, dict) and t.get("id") == r["id"]), None)
        if idx is None:
            skipped.append({"feature": f, "id": r["id"], "reason": "情报文件里找不到这个测试用例"})
            continue
        tp = dict(tps[idx])
        needs = [str(n).strip() for n in (r.get("needs") or []) if str(n).strip()]
        if needs:
            tp["needs"] = list(dict.fromkeys([str(n) for n in tp.get("needs") or []] + needs))
        old = tp.get("dryrun") if isinstance(tp.get("dryrun"), dict) else {}
        if r.get("keep_fixed") and old.get("fixed") and not r.get("fixed"):   # 正式测试里自动打的标记：别把之前修过什么的记录冲掉
            r = dict(r, fixed=old["fixed"])
        mark = {"manual": True, "at": today} if manual else {"ok": r["ok"], "at": today}
        for k, v in (("job", job), ("conn", conn), ("app", app)):
            if v:
                mark[k] = v
        for k in ("issues", "fixed"):
            v = [str(x) for x in (r.get(k) or []) if str(x).strip()] if isinstance(r.get(k), list) else ([str(r[k])] if r.get(k) else [])
            if v:
                mark[k] = v
        tp["dryrun"] = mark
        tps[idx] = tp
        raw["test_points"] = tps
        done.append({"feature": f, "id": r["id"], **({"manual": True} if manual else {"ok": r["ok"]}), **({"needs": tp["needs"]} if needs else {})})
    for p, raw in files.items():
        BM._write(p, raw)
    return {"applied": done, "skipped": skipped, "files": sorted(files),
            "note": "干跑标记已写进情报文件；修过的操作信息和标记一起提交、推送配置仓库" if done else None}


def progress(j):
    """干跑任务的进度：任务里每条用例的 dryrun 标记是不是这个任务写的。形状与 jobs.progress 一致（verdict 用 pass / blocked / skip 表示走通 / 走不通 / 转人工）。"""
    done, counts = {}, {}
    cache = {}
    for it in j.get("items") or []:
        f, i = it.get("feature"), it.get("id")
        if f not in cache:
            try:
                src = P.resolve_feature(j["project"], f, j.get("version"))
                raw = P._read_json(src["path"]) if src else {}
            except ValueError:
                raw = {}
            cache[f] = {t.get("id"): t for t in raw.get("test_points") or [] if isinstance(t, dict)}
        d = (cache[f].get(i) or {}).get("dryrun") or {}
        if d.get("job") != j["id"]:
            continue
        v = "skip" if d.get("manual") else "pass" if d.get("ok") else "blocked"
        done[f"{f}/{i}"] = {"verdict": v, "t": None, "uid": None, "session_id": None, "issues": d.get("issues"), "fixed": d.get("fixed")}
        counts[v] = counts.get(v, 0) + 1
    manual = sum(1 for it in j.get("items") or [] if it.get("manual") and f"{it.get('feature')}/{it.get('id')}" not in done)
    if manual:
        counts["skip"] = manual
    return {"total": len(j.get("items") or []), "done": len(done) + manual, "counts": counts, "items": done, "extra": [], "sessions": []}


def summary(brief):
    """一份情报（load_feature 的结果）的干跑概况：{total, ok, failed, manual, never, …}。manual = 缺能力转人工（没走，不算走不通）。"""
    pts = brief.get("test_points") or []
    ok = sum(1 for t in pts if (t.get("dryrun") or {}).get("ok") is True)
    man = sum(1 for t in pts if (t.get("dryrun") or {}).get("manual") and (t.get("dryrun") or {}).get("ok") is not True)
    bad = [t for t in pts if (t.get("dryrun") or {}).get("ok") is False and not (t.get("dryrun") or {}).get("manual")]
    return {"total": len(pts), "ok": ok, "failed": len(bad), "manual": man, "never": len(pts) - ok - len(bad) - man,
            "with_needs": sum(1 for t in pts if t.get("needs")),
            "failed_points": [{"id": t.get("id"), "title": t.get("title"), "issues": (t.get("dryrun") or {}).get("issues")} for t in bad]}
