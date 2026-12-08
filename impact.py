"""跨版本影响扫描：某个版本的需求情报改了哪些东西，会碰到基础说明书和其他版本的哪些测试用例。

只给写版本需求情报的 AI 用（feature_list(project, version, impact=true)），控制台不展示。AI 逐条判断命中项：
会被本版本改动影响的老用例，按本版本的规则改写后直接写进本版本需求情报的 test_points（QA 看到的就是本版本的完整用例）；
老情报里和本版本说法冲突的规则写进 inconsistencies。基础说明书和其他版本的情报不改。

只按「引用了同一样东西」找，不判断影响大小：
  - 配置表：本需求情报引用的表（config_tables / 用例 expect.from_config / touches.tables）出现在对方用例里；
  - UI 路径：双方用例里的 Root/... 路径一个是另一个的前缀（至少 3 段，免得 Root/TopGroup 这种太宽的命中）；
  - 代码成员：本需求情报 touches.members 声明的「类型.成员」（本需求改动的成员）出现在对方用例用到的探针反射链里；
  - 关键词：本需求情报 touches.keywords 里写的词（规则名、配置项名、实验名等）出现在对方用例里。
配置表、UI 路径从需求情报里自动取；成员、关键词靠写情报的人 / AI 在 touches 里声明（探针只是读数，不代表改动）。
对方情报里非用例的字段（规则、入口）命中了也列出来（id 为空、field 为字段名），提示这份情报的规则描述可能要跟着改。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile as P  # noqa: E402

UI_RE = re.compile(r"Root(?:/[A-Za-z0-9_\-]+)+")
GENERIC = {"Current", "Instance", "Controller", "Board", "Config", "Default", "Count", "Name", "name", "GetType", "transform",
           "gameObject", "Value", "value", "Length", "Main", "main"}
_META = set(P._FEATURE_META) | {"version", "regression", "touches", "test_points", "probes", "probes_doc", "inconsistencies",
                                "known_limits", "docs", "updated"}


def _read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _dump(x):
    return json.dumps(x, ensure_ascii=False)


def _pairs(chain):
    toks = [re.sub(r"\(.*\)$", "", t) for t in re.split(r"\.(?![^(]*\))", chain or "")]
    toks = [t for t in toks if t]
    return {f"{a}.{b}" for a, b in zip(toks, toks[1:]) if b not in GENERIC}


def _ui(text):
    return {m.group(0) for m in UI_RE.finditer(text or "")}


def _ui_hit(a, b):
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return short.count("/") >= 2 and (long_ == short or long_.startswith(short + "/"))


def refs(raw):
    """一份需求情报「动到的东西」。"""
    t = raw.get("touches") or {}
    tables = {x.get("table") for x in raw.get("config_tables") or [] if isinstance(x, dict) and x.get("table")}
    for tp in raw.get("test_points") or []:
        fc = ((tp or {}).get("expect") or {}).get("from_config") or {}
        if fc.get("table"):
            tables.add(fc["table"])
    tables |= set(t.get("tables") or [])
    # 代码成员只认 touches.members 里声明的「本需求改动的成员」：探针是用来读的，按探针自动比会把所有读关号 / 状态机的用例都扫进来
    members = set(t.get("members") or [])
    ui = set()
    for tp in raw.get("test_points") or []:
        ui |= _ui(_dump(tp))
    ui |= _ui(_dump({k: v for k, v in raw.items() if k in ("entry", "in_level_ui")}))
    ui |= set(t.get("ui") or [])
    kws = {k for k in (t.get("keywords") or []) if isinstance(k, str) and len(k) >= 2}
    return {"tables": tables, "members": members, "ui": {u for u in ui if u.count("/") >= 2}, "keywords": kws}


def _match(src, text, probe_chains=()):
    via = []
    for tb in sorted(src["tables"]):
        if re.search(rf"(?<![\w]){re.escape(tb)}(?![\w])", text):
            via.append(f"配置表 {tb}")
    tu = _ui(text)
    for u in sorted(src["ui"]):
        hit = next((x for x in tu if _ui_hit(u, x)), None)
        if hit:
            via.append(f"UI {hit}")
    if src["members"]:
        mine = set()
        for c in probe_chains:
            mine |= _pairs(c)
        for m in sorted(src["members"] & mine):
            via.append(f"成员 {m}")
    for k in sorted(src["keywords"]):
        if k in text:
            via.append(f"关键词「{k}」")
    return via


def _targets(project, version, exclude):
    """(feature, version|None, path)：基础说明书 + 其他版本的版本专属情报；exclude 里的需求名的基础说明书跳过（被本版本覆盖）。"""
    seen = set()
    for f in P.list_features(project):
        if f.get("name") and f["name"] not in exclude and f.get("path") and f["name"] not in seen:
            seen.add(f["name"])
            yield f["name"], None, f["path"]
    for v in P.list_versions(project):
        vv = v.get("version")
        if not vv or vv == version:
            continue
        try:
            m = P.load_version(project, vv)
        except Exception:  # noqa: BLE001
            continue
        for r in m["requirements"]:
            if r.get("brief") == "version":
                yield r["name"], vv, os.path.join(m["dir"], r["name"] + ".json")


def scan(project, version, names=None):
    """本版本（或其中几个需求）的影响扫描：{需求名: {"refs": …, "hits": [{feature, version, id, title, field, via}]}}。"""
    m = P.load_version(project, version)
    reqs = [r["name"] for r in m["requirements"] if not names or r["name"] in names]
    out = {}
    targets = []
    for feat, ver, path in _targets(project, version, set(x["name"] for x in m["requirements"])):
        try:
            targets.append((feat, ver, _read(path)))
        except (OSError, ValueError):
            continue
    for name in reqs:
        try:
            b = P.load_feature(project, name, version)
            raw = _read(b["path"])
        except Exception:  # noqa: BLE001
            continue
        src = refs(raw)
        hits = []
        for feat, ver, t in targets:
            probes = {k: (p or {}).get("reflect") for k, p in (t.get("probes") or {}).items() if isinstance(p, dict)}
            for tp in t.get("test_points") or []:
                if not isinstance(tp, dict) or not tp.get("id"):
                    continue
                txt = _dump(tp)
                chains = [c for k, c in probes.items() if k in txt]
                via = _match(src, txt, chains)
                if via:
                    hits.append({"feature": feat, "version": ver, "id": tp["id"], "title": tp.get("title"), "via": via})
            for k, v in t.items():
                if k in _META or k.endswith("_doc"):
                    continue
                via = _match({**src, "members": set()}, _dump(v))
                if via:
                    hits.append({"feature": feat, "version": ver, "id": None, "field": k, "title": f"{t.get('title') or feat} · 字段 {k}", "via": via})
        out[name] = {"refs": {k: sorted(v) for k, v in src.items()}, "hits": hits}
    return out

