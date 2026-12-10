"""本版本的需求情报随测试进度更新进基础说明书，让基础说明书一直是「最新的、测过的底稿」。

不建额外任务、不要 QA 确认，跟着测试走（merge_point，由 qa_record 记 pass，或记 observe 且 matches_intel=true 时调用）：
  - AI 在版本测试 / 回归任务里把某个用例记为通过 → 这个用例立即更新进基础说明书（标 verified_in=版本、verified_by=结论）；
  - 探索用例没有确认过的期望，只能记 observe；观察到的表现和情报描述对得上（matches_intel）时同样更新，verified_by.verdict=observe，
    只表示「基础说明书跟上了本版本」，不写 confirmed_by、判据级别不变（否则探索用例永远凑不齐「全部通过」，基础说明书一直过期）；
  - 一个需求本版本情报里的用例全部核对完 → 规则 / 配置 / 入口等字段、探针、removes 也一并更新，这个需求记进 version.json 的 merged_features；
  - 控制台 progress() 预览每个需求已更新 / 待测通过的用例和字段。
合并规则（确定性，不靠 AI 判断）：
  - 规则 / 配置 / 入口等字段：本版本有的用本版本的值；值没变（忽略 confirmed_by）时，本版本没确认而基础说明书确认过的，保留原确认。
    值变了的用本版本的（本版本里有确认就带过来，没有就是待确认——旧确认不会被带到新规则上）。基础说明书有、本版本没写的字段保留。
  - 测试用例：同 id 的用本版本的（值没变时同样保留原确认）；本版本新增的追加；
    note 写着「由 <需求>/<用例 id> 改写」的：原用例在本需求里的直接被替换，在别的需求里的标 deprecated（superseded_by 指向新用例）；
    本版本情报 removes 里列的用例 id 标 deprecated（删掉的玩法），不物理删除。
  - probes 逐个覆盖；inconsistencies 用本版本的；touches / carried_from / refreshed / version / stage / finalized / basis 不进基础说明书。
  - 基础说明书记 updated_in=版本号、updated=日期，history 按版本累计一条记录；git 仓库里可回退。
  - 没有基础说明书的需求（本版本新功能）：第一个用例通过时新建基础说明书。
plan / apply 是整版一次性合入（不看测试结论），只留给接口兜底用。
"""
import copy
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile as P  # noqa: E402
import jsonkeep as JK  # noqa: E402

_DROP = ("touches", "carried_from", "refreshed", "version", "removes", "stage", "finalized", "finalized_by", "basis")
_KEEP_BASE = ("history", "updated_in", "status", "doc")   # 基础说明书自己的来历 / 说明不被版本覆盖（基础没有时才用版本的）
REWRITE_RE = re.compile(r"由\s*([A-Za-z0-9_]+)\s*/\s*([A-Za-z0-9_\-.]+)\s*改写")


def _read(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _strip_confirm(v):
    if isinstance(v, dict):
        return {k: _strip_confirm(x) for k, x in v.items() if k not in ("confirmed_by", "basis", "verified_in", "verified_by", "dryrun")}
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


def _merge_fields(out, ver, base, diffs):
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
            out[k], _ = _keep_confirm(old, v)
        else:
            out[k] = v
            had = isinstance(old, dict) and old.get("confirmed_by")
            now = isinstance(v, dict) and v.get("confirmed_by")
            diffs.append({"what": "field", "key": k, "change": "changed", "old": _short(old), "new": _short(v),
                          "confirm": "本版本已确认" if now else ("原确认作废，需重新确认" if had else "待确认")})
    if ver.get("probes"):
        pr = dict(out.get("probes") or {})
        for k, v in ver["probes"].items():
            if pr.get(k) != v:
                diffs.append({"what": "probe", "key": k, "change": "changed" if k in pr else "added"})
            pr[k] = v
        out["probes"] = pr


def _merge_tp(out, tp, req, diffs, foreign):
    """一个用例并进 out（基础说明书）。"""
    tps = out.setdefault("test_points", [])
    idx = {t.get("id"): i for i, t in enumerate(tps) if isinstance(t, dict) and t.get("id")}
    tid = tp["id"]
    m = REWRITE_RE.search(str(tp.get("note") or ""))
    if tid in idx:
        old = tps[idx[tid]]
        if _same(old, tp):
            nv, _ = _keep_confirm(old, tp)
            tps[idx[tid]] = {**nv, **{k: tp.get(k) or old.get(k) for k in ("verified_in", "verified_by") if tp.get(k) or old.get(k)}}
        else:
            tps[idx[tid]] = tp
            diffs.append({"what": "test_point", "key": tid, "change": "changed", "title": tp.get("title"),
                          "confirm": "本版本已确认" if tp.get("confirmed_by") else ("原确认作废，需重新确认" if old.get("confirmed_by") else "")})
        return
    if m and m.group(1) == req and m.group(2) in idx:
        tps[idx[m.group(2)]] = tp
        diffs.append({"what": "test_point", "key": tid, "change": "replaced", "old_id": m.group(2), "title": tp.get("title")})
        return
    if m and m.group(1) != req:
        foreign[(m.group(1), m.group(2))] = f"{req}/{tid}"
    tps.append(tp)
    diffs.append({"what": "test_point", "key": tid, "change": "added", "title": tp.get("title")})


def _apply_removes(out, ver, version, diffs):
    for rid in ver.get("removes") or []:
        for i, t in enumerate(out.get("test_points") or []):
            if t.get("id") == rid and not t.get("deprecated"):
                out["test_points"][i] = {**t, "deprecated": f"{version} 删除"}
                diffs.append({"what": "test_point", "key": rid, "change": "deprecated", "title": t.get("title")})


def _merge_one(base, ver, version, req):
    """返回 (合并后的基础说明书, 差异清单, 别的需求里要标废弃的用例 {(feature, id): 新用例 id})。"""
    out = copy.deepcopy(base) if base else {}
    diffs, foreign = [], {}
    _merge_fields(out, ver, base, diffs)
    out["test_points"] = [dict(t) for t in (out.get("test_points") or []) if isinstance(t, dict)]
    for tp in ver.get("test_points") or []:
        if isinstance(tp, dict) and tp.get("id"):
            _merge_tp(out, tp, req, diffs, foreign)
    _apply_removes(out, ver, version, diffs)
    for k in _DROP:
        out.pop(k, None)
    out.setdefault("status", "draft")
    return out, diffs, foreign


def _supersede(project, version, foreign):
    """别的需求里被改写取代的老用例：返回 [{name, base_path, raw, diffs}]（不写盘）。"""
    others = {}
    for (feat, tid), by in foreign.items():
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
    return list(others.values())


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
    return {"project": project, "version": version, "status": m.get("status"), "merged_at": m.get("merged_at"),
            "items": items, "others": _supersede(project, version, foreign_all)}


def _write(p, obj):
    """写回时保留原文件格式（jsonkeep：没变的部分原样照抄），git diff 只出真正改了的行；保留不了就用标准缩进。"""
    os.makedirs(os.path.dirname(p), exist_ok=True)
    text = None
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                text = JK.dumps_like(f.read(), obj)
        except Exception:  # noqa: BLE001
            text = None
    if text is None:
        text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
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


def _vtps(ver):
    """本版本情报里要测通过的用例（不含已废弃的）。"""
    return [t for t in ver.get("test_points") or [] if isinstance(t, dict) and t.get("id") and not t.get("deprecated")]


def _history(obj, version, by, points=(), fields=()):
    """history 按版本累计：同一版本的自动更新并成一条。"""
    today = time.strftime("%Y-%m-%d")
    h = list(obj.get("history") or [])
    last = h[-1] if h and isinstance(h[-1], dict) else None
    if last and last.get("version") == version and last.get("by") == by:
        last["date"] = today
        last["test_points"] = sorted(set(last.get("test_points") if isinstance(last.get("test_points"), list) else []) | set(points))
        last["fields"] = sorted(set(last.get("fields") or []) | set(fields))
    else:
        h.append({"version": version, "date": today, "by": by, "test_points": sorted(set(points)), "fields": sorted(set(fields))})
    obj["history"] = h
    obj["updated_in"] = version
    obj["updated"] = today


AUTO_BY = "测试通过自动更新"
OBSERVE_BY = "观察与情报一致自动更新"   # 探索用例：没有确认过的期望，只说明表现和情报描述对得上，不算确认


def merge_point(project, version, feature, tid, ref=None):
    """AI 记某个用例通过（或探索用例观察结果与情报一致，ref.verdict=observe）时调用：把本版本情报里的这个用例更新进基础说明书；
    这个需求的用例全部核对完了，字段等一并更新。观察核对只让基础说明书跟上本版本的描述，不写 confirmed_by，判据级别不变。
    没有本版本情报 / 用例不在本版本情报里 / 基础说明书已更新到更新的版本 → 返回 None。"""
    if not (project and version and feature and tid):
        return None
    try:
        m = P.load_version(project, version)
    except (FileNotFoundError, ValueError):
        return None
    vp = os.path.join(m["dir"], feature + ".json")
    if not os.path.isfile(vp):
        return None
    ver = _read(vp)
    tp = next((t for t in _vtps(ver) if t["id"] == tid), None)
    if not tp:
        return None
    bp = P._base_feature_path(project, feature)
    base = _read(bp) if bp else None
    if base and base.get("updated_in") and P._vless(version, base["updated_in"]):
        return None
    out = copy.deepcopy(base) if base else {"name": feature, **{k: ver[k] for k in ("title", "project", "schema", "doc") if k in ver}, "status": "draft"}
    diffs, foreign = [], {}
    _merge_tp(out, {**tp, "verified_in": version, "verified_by": ref or {}}, feature, diffs, foreign)
    done = {t.get("id") for t in out.get("test_points") or [] if t.get("verified_in") == version}
    complete = all(t["id"] in done for t in _vtps(ver))
    fields = []
    if complete:   # 全部用例核对完（通过 / 观察一致）：规则字段、探针、删掉的用例一并更新
        fd = []
        _merge_fields(out, ver, base, fd)
        _apply_removes(out, ver, version, fd)
        fields = [d["key"] for d in fd if d["what"] == "field"]
        diffs += fd
    for k in _DROP:
        out.pop(k, None)
    _history(out, version, OBSERVE_BY if (ref or {}).get("verdict") == "observe" else AUTO_BY, [tid], fields)
    home = next((d for d in P.feature_dirs(project) if os.path.isdir(d)), None) or P.feature_dirs(project)[0]
    _write(bp or os.path.join(home, feature + ".json"), out)
    others = _supersede(project, version, foreign)
    for o in others:
        _write(o["base_path"], o["raw"])
    if complete:
        raw = _read(m["path"])
        raw["merged_at"] = time.strftime("%Y-%m-%d")
        raw["merged_features"] = sorted(set(raw.get("merged_features") or []) | {feature})
        _write(m["path"], raw)
    return {"feature": feature, "test_point": tid, "complete": complete, "new_base": not bp,
            "diffs": diffs, "superseded_in": [o["name"] for o in others]}


def progress(project, version):
    """控制台预览：每个需求本版本情报的用例有哪些已随测试通过更新进基础说明书、哪些还待测通过；字段是否已更新。"""
    m = P.load_version(project, version)
    items, tot = [], {"test_points": 0, "updated": 0, "features": 0, "complete": 0}
    merged = set(m.get("merged_features") or [])
    for r in m["requirements"]:
        name = r["name"]
        vp = os.path.join(m["dir"], name + ".json")
        if not os.path.isfile(vp):
            items.append({"name": name, "title": r.get("title"), "skip": "本版本没有这个需求的情报（沿用的不用更新）"})
            continue
        ver = _read(vp)
        bp = P._base_feature_path(project, name)
        base = _read(bp) if bp else None
        if base and base.get("updated_in") and P._vless(version, base["updated_in"]):
            items.append({"name": name, "title": r.get("title"), "skip": f"基础说明书已更新到 {base['updated_in']}"})
            continue
        btp = {t.get("id"): t for t in (base or {}).get("test_points") or [] if isinstance(t, dict)}
        pts = []
        for t in _vtps(ver):
            b = btp.get(t["id"])
            st = "pending"
            if b and b.get("verified_in") == version:
                st = "updated" if _same(b, t) else "stale"   # stale：通过后本版本情报又改了，要重新测通过
            pts.append({"id": t["id"], "title": t.get("title"), "state": st, "verified_by": (b or {}).get("verified_by") if st != "pending" else None,
                        "rewrite": (REWRITE_RE.search(str(t.get("note") or "")) or [None])[0]})
        fd = []
        _merge_fields(copy.deepcopy(base) if base else {}, ver, base, fd)
        done = sum(1 for p in pts if p["state"] == "updated")
        complete = bool(pts) and done == len(pts)
        items.append({"name": name, "title": r.get("title") or ver.get("title"), "new_base": not base, "carried": bool(ver.get("carried_from")),
                      "test_points": pts, "done": done, "complete": complete, "fields_merged": name in merged and complete,
                      "field_diffs": [] if (name in merged and complete) else [d for d in fd if d["what"] == "field"]})
        tot["features"] += 1
        tot["complete"] += complete
        tot["test_points"] += len(pts)
        tot["updated"] += done
    return {"project": project, "version": version, "status": m.get("status"), "merged_at": m.get("merged_at"), "items": items, "totals": tot}


def preview(project, version, names=None):
    """整版合入的差异（不含合并后的整份 JSON）。"""
    pl = plan(project, version, names)
    return {**pl, "items": [{k: v for k, v in it.items() if k != "merged"} for it in pl["items"]],
            "others": [{k: v for k, v in o.items() if k != "raw"} for o in pl["others"]]}
