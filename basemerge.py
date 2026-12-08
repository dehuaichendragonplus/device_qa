"""版本上线后把本版本的需求情报合入基础说明书，让基础说明书一直是「最新的、确认过的底稿」。

规则（确定性合并，不靠 AI 判断；plan 出逐字段差异，apply 写盘）：
  不需要 QA 手动确认：版本状态到「测试完成 / 已上线」时、以及这个版本的 AI 任务收尾时，jobs.auto_merge 建一个
  「审核并合入基础情报」任务交给 AI Agent：Agent 看差异 + checks() 标出的风险点，判定通过就 apply，不通过写明原因留给人处理。
  差异记进基础说明书的 history，git 仓库里可回退。
  - 规则 / 配置 / 入口等字段：本版本有的用本版本的值；值没变（忽略 confirmed_by）时，本版本没确认而基础说明书确认过的，保留原确认。
    值变了的用本版本的（本版本里有确认就带过来，没有就是待确认——旧确认不会被带到新规则上）。基础说明书有、本版本没写的字段保留。
  - 测试用例：同 id 的用本版本的（值没变时同样保留原确认）；本版本新增的追加；
    note 写着「由 <需求>/<用例 id> 改写」的：原用例在本需求里的直接被替换，在别的需求里的标 deprecated（superseded_by 指向新用例）；
    本版本情报 removes 里列的用例 id 标 deprecated（删掉的玩法），不物理删除。
  - probes 逐个覆盖；inconsistencies 用本版本的；touches / carried_from / refreshed / version 不进基础说明书。
  - 基础说明书记 updated_in=版本号、updated=日期，history 追加一条合并记录；version.json 记 merged_at / merged_features。
  - 没有基础说明书的需求（本版本新功能）：本版本情报去掉版本专属字段后成为新的基础说明书。
"""
import copy
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile as P  # noqa: E402

_DROP = ("touches", "carried_from", "refreshed", "version", "removes")
_KEEP_BASE = ("history", "updated_in", "status", "doc")   # 基础说明书自己的来历 / 说明不被版本覆盖（基础没有时才用版本的）
REWRITE_RE = re.compile(r"由\s*([A-Za-z0-9_]+)\s*/\s*([A-Za-z0-9_\-.]+)\s*改写")


def _read(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _strip_confirm(v):
    if isinstance(v, dict):
        return {k: _strip_confirm(x) for k, x in v.items() if k not in ("confirmed_by", "basis")}
    if isinstance(v, list):
        return [_strip_confirm(x) for x in v]
    return v


def _same(a, b):
    return _strip_confirm(a) == _strip_confirm(b)


def _keep_confirm(old, new):
    """值没变、新的没确认、旧的确认过 → 带上旧确认。"""
    if isinstance(old, dict) and isinstance(new, dict) and old.get("confirmed_by") and not new.get("confirmed_by") and _same(old, new):
        return {**new, "confirmed_by": old["confirmed_by"]}, True
    return new, False


def _short(v, n=160):
    s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    return s if len(s) <= n else s[:n] + "…"


def _merge_one(base, ver, version, req):
    """返回 (合并后的基础说明书, 差异清单, 别的需求里要标废弃的用例 {(feature, id): 新用例 id})。"""
    out = copy.deepcopy(base) if base else {}
    diffs, foreign = [], {}
    # ---- 字段
    for k, v in ver.items():
        if k in _DROP or k == "test_points" or k == "probes":
            continue
        if k in _KEEP_BASE and base and k in base:
            continue
        if k in ("name", "title", "project", "schema"):
            out[k] = v
            continue
        if k == "updated":
            continue
        old = out.get(k)
        if k not in out:
            out[k] = v
            diffs.append({"what": "field", "key": k, "change": "added", "new": _short(v)})
        elif _same(old, v):
            nv, kept = _keep_confirm(old, v)
            out[k] = nv
        else:
            out[k] = v
            had = isinstance(old, dict) and old.get("confirmed_by")
            now = isinstance(v, dict) and v.get("confirmed_by")
            diffs.append({"what": "field", "key": k, "change": "changed", "old": _short(old), "new": _short(v),
                          "confirm": "本版本已确认" if now else ("原确认作废，需重新确认" if had else "待确认")})
    # ---- 探针
    if ver.get("probes"):
        pr = dict(out.get("probes") or {})
        for k, v in ver["probes"].items():
            if pr.get(k) != v:
                diffs.append({"what": "probe", "key": k, "change": "changed" if k in pr else "added"})
            pr[k] = v
        out["probes"] = pr
    # ---- 测试用例
    tps = [dict(t) for t in (out.get("test_points") or []) if isinstance(t, dict)]
    idx = {t.get("id"): i for i, t in enumerate(tps) if t.get("id")}
    for tp in ver.get("test_points") or []:
        if not isinstance(tp, dict) or not tp.get("id"):
            continue
        tid = tp["id"]
        m = REWRITE_RE.search(str(tp.get("note") or ""))
        if tid in idx:
            old = tps[idx[tid]]
            if _same(old, tp):
                tps[idx[tid]], _ = _keep_confirm(old, tp)
            else:
                tps[idx[tid]] = tp
                diffs.append({"what": "test_point", "key": tid, "change": "changed", "title": tp.get("title"),
                              "confirm": "本版本已确认" if tp.get("confirmed_by") else ("原确认作废，需重新确认" if old.get("confirmed_by") else "")})
            continue
        if m and m.group(1) == req and m.group(2) in idx:
            i = idx.pop(m.group(2))
            tps[i] = tp
            idx[tid] = i
            diffs.append({"what": "test_point", "key": tid, "change": "replaced", "old_id": m.group(2), "title": tp.get("title")})
            continue
        if m and m.group(1) != req:
            foreign[(m.group(1), m.group(2))] = f"{req}/{tid}"
        idx[tid] = len(tps)
        tps.append(tp)
        diffs.append({"what": "test_point", "key": tid, "change": "added", "title": tp.get("title")})
    for rid in ver.get("removes") or []:
        if rid in idx and not tps[idx[rid]].get("deprecated"):
            tps[idx[rid]] = {**tps[idx[rid]], "deprecated": f"{version} 删除"}
            diffs.append({"what": "test_point", "key": rid, "change": "deprecated", "title": tps[idx[rid]].get("title")})
    out["test_points"] = tps
    for k in _DROP:
        out.pop(k, None)
    out.setdefault("status", "draft")
    return out, diffs, foreign


def plan(project, version, names=None):
    """逐个需求算出合并结果和差异（不写盘）。"""
    m = P.load_version(project, version)
    items, foreign_all = [], {}
    for r in m["requirements"]:
        name = r["name"]
        if names and name not in names:
            continue
        vp = os.path.join(m["dir"], name + ".json")
        if not os.path.isfile(vp):
            items.append({"name": name, "title": r.get("title"), "skip": "本版本没有这个需求的情报（沿用的不用合）"})
            continue
        ver = _read(vp)
        bp = P._base_feature_path(project, name)
        base = _read(bp) if bp else None
        if base and base.get("updated_in") and P._vless(version, base["updated_in"]):   # 同一版本可以重复合入（情报改了再合）
            items.append({"name": name, "title": r.get("title"), "skip": f"基础说明书已合入到 {base['updated_in']}，不再用旧版本覆盖"})
            continue
        merged, diffs, foreign = _merge_one(base, ver, version, name)
        foreign_all.update(foreign)
        if not bp:   # 新功能：整份成为基础说明书，不逐字段列「新增」
            diffs = []
        items.append({"name": name, "title": r.get("title") or ver.get("title"), "base_path": bp,
                      "new_base": not bp, "diffs": diffs, "merged": merged, "carried": bool(ver.get("carried_from")),
                      "counts": {"fields": sum(1 for k in merged if k not in P._FEATURE_META and k not in ("test_points", "probes")),
                                 "test_points": sum(1 for t in merged.get("test_points") or [] if not t.get("deprecated"))}})
    # 别的需求里被改写取代的老用例
    others = {}
    for (feat, tid), by in foreign_all.items():
        bp = P._base_feature_path(project, feat)
        if not bp:
            continue
        raw = others.get(feat, {}).get("raw") or _read(bp)
        hit = False
        for t in raw.get("test_points") or []:
            if isinstance(t, dict) and t.get("id") == tid and not t.get("deprecated"):
                t["deprecated"] = f"{version} 由 {by} 取代"
                t["superseded_by"] = by
                hit = True
        if hit:
            o = others.setdefault(feat, {"name": feat, "base_path": bp, "raw": raw, "diffs": []})
            o["diffs"].append({"what": "test_point", "key": tid, "change": "superseded", "by": by})
    return {"project": project, "version": version, "status": m.get("status"), "merged_at": m.get("merged_at"),
            "items": items, "others": list(others.values())}


def _write(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, p)


def apply(project, version, names=None, by="控制台"):
    pl = plan(project, version, names)
    today = time.strftime("%Y-%m-%d")
    home = next((d for d in P.feature_dirs(project) if os.path.isdir(d)), None) or P.feature_dirs(project)[0]
    done = []
    for it in pl["items"]:
        if it.get("skip"):
            continue
        obj = it["merged"]
        changed = sorted({d["key"] for d in it["diffs"] if d["what"] == "field"})
        obj["updated_in"] = version
        obj["updated"] = today
        obj["history"] = list(obj.get("history") or []) + [{"version": version, "date": today, "by": by, "fields": changed,
                                                            "test_points": sum(1 for d in it["diffs"] if d["what"] == "test_point")}]
        _write(it["base_path"] or os.path.join(home, it["name"] + ".json"), obj)
        done.append(it["name"])
    for o in pl["others"]:
        _write(o["base_path"], o["raw"])
    m = P.load_version(project, version)
    raw = _read(m["path"])
    raw["merged_at"] = today
    raw["merged_features"] = sorted(set(raw.get("merged_features") or []) | set(done))
    _write(m["path"], raw)
    return {"merged": done, "superseded_in": [o["name"] for o in pl["others"]], "merged_at": today}


AUTO_STATUS = ("tested", "released")   # 测试完成 / 已上线的版本自动合入


def pending(pl):
    """plan 结果里还有没有要写的东西（新功能、有差异的需求、要标取代的老用例）。"""
    return any(not it.get("skip") and (it.get("new_base") or it.get("diffs")) for it in pl["items"]) or bool(pl["others"])


def fingerprint(pl):
    """这次要合的内容的指纹：AI 审过（尤其是否决过）的同一份改动不重复审。"""
    import hashlib
    body = [(it["name"], it.get("new_base"), it.get("diffs")) for it in pl["items"] if not it.get("skip")] + \
           [(o["name"], o["diffs"]) for o in pl["others"]]
    return hashlib.sha1(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]


def checks(pl):
    """给 AI 审核的风险提示（只列事实，判断交给 AI）。"""
    out = []
    for it in pl["items"]:
        if it.get("skip"):
            continue
        ds = it.get("diffs") or []
        lost = [d["key"] for d in ds if d.get("confirm") == "原确认作废，需重新确认"]
        if lost:
            out.append({"feature": it["name"], "kind": "confirmed_changed", "keys": lost,
                        "note": "基础说明书里策划确认过的字段 / 用例被本版本改了值、本版本没有确认"})
        dep = [d["key"] for d in ds if d["change"] in ("deprecated", "replaced")]
        if dep and len(dep) >= max(3, it["counts"]["test_points"] // 3):
            out.append({"feature": it["name"], "kind": "mass_deprecate", "keys": dep, "note": f"一次废弃 / 替换了 {len(dep)} 个老用例"})
        if it.get("carried"):
            out.append({"feature": it["name"], "kind": "carried", "note": "这是沿用老情报后按代码刷新的，只应改操作信息，期望字段有变化要警惕"})
        if it.get("new_base") and not it["counts"]["test_points"]:
            out.append({"feature": it["name"], "kind": "empty_new", "note": "新功能情报没有测试用例"})
    for o in pl["others"]:
        out.append({"feature": o["name"], "kind": "superseded_other", "keys": [d["key"] for d in o["diffs"]],
                    "note": "别的功能的用例会被标「被取代」，确认改写关系是对的"})
    return out


def set_review(project, version, **review):
    """version.json 记 AI 审核状态：merge_review = {status: reviewing|approved|rejected|overridden|failed, job, fp, reason, by, t}。"""
    m = P.load_version(project, version)
    raw = _read(m["path"])
    raw["merge_review"] = {**review, "t": time.strftime("%Y-%m-%d %H:%M:%S")}
    _write(m["path"], raw)
    return raw["merge_review"]


def preview(project, version, names=None):
    """给控制台看的差异（不含合并后的整份 JSON）。"""
    pl = plan(project, version, names)
    m = P.load_version(project, version)
    return {**pl, "pending": pending(pl), "auto_status": list(AUTO_STATUS), "checks": checks(pl), "fingerprint": fingerprint(pl),
            "merge_review": m.get("merge_review"),
            "items": [{k: v for k, v in it.items() if k != "merged"} for it in pl["items"]],
            "others": [{k: v for k, v in o.items() if k != "raw"} for o in pl["others"]]}
