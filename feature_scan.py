#!/usr/bin/env python3
"""功能说明书（feature_brief）生成器的机械扫描部分（docs/09 §14.5，skill feature-brief-draft 调用）。

    python3 <device-qa>/feature_scan.py --project <项目> --name economy_pass --keywords pass,battlepass,通行证 [--out 草稿.json]

按关键词扫：配置表产物（表名 / 字段 / 行数 / 取值）、GM 选项代码（分类、显示名、C# 成员名）、BI 原表与 BI 方案文档、相关源码文件。
输出 {scan: 扫描结果, draft: 说明书骨架}。骨架只自动填"能自动生成"的几项（配置表、GM 造数候选、BI 候选、代码位置）；
期望类字段（开启条件、规则、奖励）一律 value=null、confirmed_by 空——期望只能来自需求文档或配置表，并由人确认，不能从实现代码推。
扫描路径从 profile 的 config_tables 与 feature_scan（gm_glob / bi_table / bi_docs / code_roots）读。只用标准库；读 BI xlsx 需要 openpyxl（没有就跳过）。
"""
import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import profile as P  # noqa: E402

ROOT = None   # 项目根，main() 里按 profile 解析（P.project_root）


def _kw_match(text, kws):
    t = (text or "").lower()
    return any(k in t for k in kws)


def scan_config(prof, kws):
    d = os.path.join(ROOT, prof.get("config_tables") or "")
    out = []
    if not os.path.isdir(d):
        return out
    for p in sorted(glob.glob(os.path.join(d, "**", "*.json"), recursive=True)):
        base_name = os.path.basename(p)[:-5]
        if not _kw_match(base_name, kws) and not _kw_match(os.path.relpath(p, d), kws):
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(data, dict) and not isinstance(data.get("data"), list) and any(isinstance(v, list) for v in data.values()):
            parts = [(f"{base_name}.{k}", v) for k, v in data.items() if isinstance(v, list)]
        else:
            parts = [(base_name, data if isinstance(data, list) else data.get("data") if isinstance(data, dict) else [])]
        for name, rows in parts:
            out.append(_table_entry(name, p, rows))
    return out


def _table_entry(name, p, rows):
    fields = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        for k, v in r.items():
            f = fields.setdefault(k, {"values": [], "type": type(v).__name__})
            key = json.dumps(v, ensure_ascii=False, sort_keys=True)
            if key not in f["values"] and len(f["values"]) < 6:
                f["values"].append(key)
    return {"table": name, "path": os.path.relpath(p, ROOT), "rows": len(rows or []),
            "fields": {k: {"type": v["type"], "sample_values": v["values"]} for k, v in fields.items()}}


_ATTR = re.compile(r'\[(\w+)\(([^)]*)\)\]')
_MEMBER = re.compile(r'public\s+(?:static\s+)?([\w<>\[\],\s]+?)\s+(\w+)\s*(\(|\{|=>)')


def scan_gm(prof, kws):
    cfg = prof.get("feature_scan") or {}
    out = []
    for p in sorted(glob.glob(os.path.join(ROOT, cfg.get("gm_glob") or "__none__"))):
        lines = open(p, encoding="utf-8").read().splitlines()
        attrs = {}
        for i, line in enumerate(lines):
            found = _ATTR.findall(line)
            for name, arg in found:
                attrs[name] = arg.strip().strip('"')
            m = _MEMBER.search(line)
            if m and attrs.get("Category"):
                typ, member, tail = m.group(1).strip(), m.group(2), m.group(3)
                item = {"category": attrs.get("Category"), "display": attrs.get("DisplayName"), "member": member,
                        "kind": "method" if tail == "(" else "property", "type": None if tail == "(" else typ,
                        "file": os.path.relpath(p, ROOT), "line": i + 1}
                if _kw_match(" ".join(str(x) for x in (item["category"], item["display"], member)), kws):
                    out.append(item)
                attrs = {}
            elif not found and line.strip() and not line.strip().startswith("//"):
                attrs = {} if not line.strip().startswith("[") else attrs
    return out


def scan_bi(prof, kws):
    cfg = prof.get("feature_scan") or {}
    out = {"table": [], "docs": []}
    xlsx = os.path.join(ROOT, cfg.get("bi_table") or "__none__")
    if os.path.isfile(xlsx):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
            for ws in wb.worksheets:
                for r_i, row in enumerate(ws.iter_rows(values_only=True), 1):
                    cells = [str(c) for c in row if c not in (None, "")]
                    if cells and _kw_match(" ".join(cells), kws):
                        out["table"].append({"sheet": ws.title, "row": r_i, "cells": cells[:12]})
                        if len(out["table"]) >= 80:
                            break
        except ImportError:
            out["table_note"] = "没有 openpyxl，跳过 BI 原表"
    for doc in cfg.get("bi_docs") or []:
        p = os.path.join(ROOT, doc)
        if not os.path.isfile(p):
            continue
        lines = open(p, encoding="utf-8").read().splitlines()
        for i, line in enumerate(lines):
            if line.startswith("#") and _kw_match(line, kws):
                block = [line]
                for nxt in lines[i + 1:i + 20]:
                    if nxt.startswith("#"):
                        break
                    block.append(nxt)
                out["docs"].append({"doc": doc, "line": i + 1, "text": "\n".join(block)})
    return out


def scan_code(prof, kws, limit=60):
    cfg = prof.get("feature_scan") or {}
    out = []
    for root in cfg.get("code_roots") or []:
        base = os.path.join(ROOT, root)
        for dirpath, _, files in os.walk(base):
            for fn in files:
                if fn.endswith(".cs") and _kw_match(fn, kws):
                    out.append(os.path.relpath(os.path.join(dirpath, fn), ROOT))
                    if len(out) >= limit:
                        return out
    return sorted(out)


def draft(project, name, title, scan):
    empty = lambda: {"value": None, "source": "", "confirmed_by": ""}  # noqa: E731
    return {
        "name": name, "title": title or name, "project": project, "status": "draft",
        "doc": "由 feature_scan.py 生成的骨架，skill feature-brief-draft 补全；期望类字段只能填需求文档 / 配置表依据，由人确认后填 confirmed_by",
        "docs": {"value": [], "source": "requirement", "confirmed_by": ""},
        "entry": {"value": None, "source": "code", "confirmed_by": ""},
        "open_condition": empty(), "rules": empty(), "rewards": empty(),
        "config_tables": [{"table": t["table"], "key_fields": {k: "" for k in t["fields"]}} for t in scan["config_tables"]],
        "setup": {"value": [{"gm": [g["category"], g["member"]], "display": g["display"], "kind": g["kind"], "type": g["type"]} for g in scan["gm"]],
                  "source": "code", "confirmed_by": "", "ref": "GM 选项代码，候选清单，按用途删减并写 why"},
        "bi": {"value": [{"sheet": r["sheet"], "row": r["row"], "cells": r["cells"]} for r in scan["bi"]["table"]],
               "source": "requirement", "confirmed_by": "", "ref": "BI 原表命中行，候选清单"},
        "known_limits": [], "cases": None,
        "_code_refs": scan["code"],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", help="项目名；不给就用 DEVICE_QA_PROJECT，或唯一能找到的项目")
    ap.add_argument("--name", required=True, help="功能 id（文件名），如 economy_pass")
    ap.add_argument("--title")
    ap.add_argument("--keywords", required=True, help="逗号分隔，不分大小写，如 pass,battlepass,通行证")
    ap.add_argument("--out", help="把骨架写到这个文件；不给只打印")
    a = ap.parse_args()
    global ROOT
    a.project = P.require_project(a.project)
    prof = P.load(a.project)
    ROOT = P.project_root(prof)
    kws = [k.strip().lower() for k in a.keywords.split(",") if k.strip()]
    scan = {"keywords": kws, "config_tables": scan_config(prof, kws), "gm": scan_gm(prof, kws), "bi": scan_bi(prof, kws), "code": scan_code(prof, kws)}
    result = {"scan": scan, "draft": draft(a.project, a.name, a.title, scan)}
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(result["draft"], f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
