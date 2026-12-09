"""策划确认闭环：版本的待确认清单 → 发给策划（单独提一张 Jira 待确认单 / 复制文本）→ 拉策划答复 → 回写情报。

待确认的两类东西（与控制台「待策划确认」同一口径）：
  - 期望类字段没有确认人（profile.field_kind == expect 且 basis 不是 confirmed / config）；
  - 分类为 conflict、还没定夺的不一致。
每一项有一个本版本内稳定的编号 Q1、Q2…（存在本机 <state>/confirm/<项目>/<版本>.json，重发、重新导出编号不变），
策划按编号逐行回复：
  Q1 确认              字段写得对
  Q1 改为 <正确写法>    字段写得不对，以这句为准
  Q5 需求 / 配置 / 代码  不一致以哪一方为准（后面可以接说明）
  Q5 其他 <说明>        都不对 / 另有安排
回写（apply）：字段写 confirmed_by / confirmed_at（改为时同时改 value，source=requirement，ref 记确认人和日期）；
不一致写 resolution {choice, by, at, note}，原文保留，已定夺的不再计数。写回时保留原文件格式（只改动变化的行）。
"""
import json
import os
import re
import time
import urllib.parse

import profile as P
import basemerge as BM

MARK = "【device-qa 待策划确认】"
CONFIRM_ISSUE_TYPE = "任务"   # 待确认单统一用「任务」类型
CHOICES = {"requirement": "以需求为准", "config": "以配置为准", "code": "以代码为准", "other": "其他"}
FIELD_CN = {"rules": "规则", "open_condition": "开启条件", "rewards": "奖励", "purchase": "购买", "progress_rule": "进度规则",
            "close_condition": "结束条件", "price": "价格", "limits": "限购"}
_KEY_RE = re.compile(r"[A-Z][A-Z0-9]+-\d+")


class ConfirmError(Exception):
    pass


# ---------------------------------------------------------------- 编号状态（本机）
def _state_path(project, version):
    P.check_name("项目名", project or "")
    P.check_name("版本号", version or "")
    return os.path.join(P.state_dir(), "confirm", project, version + ".json")


def _load_state(project, version):
    p = _state_path(project, version)
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            st = json.load(f)
    else:
        st = {}
    st.setdefault("codes", {})
    st.setdefault("next", 1)
    st.setdefault("sent", {})      # Jira key → [{comment_id, t, codes}]：发过确认内容的单（拉答复就看这些单）
    st.setdefault("tickets", {})   # 策划（没填策划为 ""）→ {key, t, requirements}：为本版本单独提的待确认单
    return st


def _save_state(project, version, st):
    p = _state_path(project, version)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _inc_ident(raw):
    if isinstance(raw, dict):
        return str(raw.get("item") or raw.get("title") or json.dumps(raw, ensure_ascii=False, sort_keys=True))[:200]
    return str(raw)[:200]


def _code(st, ident):
    if ident not in st["codes"]:
        st["codes"][ident] = f"Q{st['next']}"
        st["next"] += 1
    return st["codes"][ident]


def _short(v, n=300):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def _side(v):
    """不一致里某一方的写法：字符串，或 {value, ref}。"""
    if isinstance(v, dict):
        val, ref = v.get("value"), v.get("ref")
        return _short(val) + (f"（{_short(ref, 120)}）" if ref else "")
    return _short(v) if v not in (None, "", "—") else ""


def jira_keys(text):
    return _KEY_RE.findall(str(text or ""))


def planner_of(owner):
    """版本清单 owner 写法如「策划 邓豪；程序 陈德怀」，取策划名。"""
    m = re.search(r"策划\s*[:：]?\s*([^；;，,\s/]+)", str(owner or ""))
    return m.group(1) if m and m.group(1) != "策划" else None


# ---------------------------------------------------------------- 清单
def items(project, version):
    """版本全部需求的待确认项（带稳定编号）。"""
    m = P.load_version(project, version)
    st = _load_state(project, version)
    reqs, total = [], 0
    for r in m["requirements"]:
        name = r["name"]
        try:
            b = P.load_feature(project, name, version)
        except (FileNotFoundError, ValueError):
            continue
        out = []
        for k in b.get("unconfirmed") or []:
            v = b["fields"].get(k) or {}
            out.append({"code": _code(st, f"{name}|F|{k}"), "type": "field", "key": k, "value": v.get("value"),
                        "source": v.get("source"), "ref": v.get("ref"), "impl_note": v.get("impl_note")})
        for it in b.get("inconsistencies") or []:
            if it["kind"] != "conflict" or it["resolved"]:
                continue
            raw = it["value"]
            out.append({"code": _code(st, f"{name}|C|{_inc_ident(raw)}"), "type": "conflict", "ident": _inc_ident(raw),
                        "item": raw.get("item") if isinstance(raw, dict) else raw,
                        "requirement": _side(raw.get("requirement")) if isinstance(raw, dict) else "",
                        "config": _side(raw.get("config")) if isinstance(raw, dict) else "",
                        "code_side": _side(raw.get("code")) if isinstance(raw, dict) else "",
                        "note": raw.get("note") if isinstance(raw, dict) else None})
        resolved = [{"item": (x["value"].get("item") if isinstance(x["value"], dict) else x["value"]), **x["value"]["resolution"]}
                    for x in b.get("inconsistencies") or [] if x["resolved"]]
        confirmed = [{"key": k, "by": b["fields"][k].get("confirmed_by"), "at": b["fields"][k].get("confirmed_at")}
                     for k in b.get("confirmed") or [] if b["fields"][k].get("confirmed_at")]
        total += len(out)
        keys = jira_keys(r.get("jira"))
        reqs.append({"name": name, "title": r.get("title") or b.get("title"), "jira": keys[0] if keys else None,
                     "planner": planner_of(r.get("owner")), "path": b["path"], "source": b.get("source"),
                     "items": out, "resolved": resolved, "confirmed": confirmed})
    _save_state(project, version, st)
    sent = {k: v[-1] for k, v in st["sent"].items() if v}
    for r in reqs:   # 这个需求的确认单：按策划提的那张
        tk = st["tickets"].get(r["planner"] or "")
        r["ticket"] = tk["key"] if tk else None
    tickets = {tk["key"]: {**tk, "planner": who} for who, tk in st["tickets"].items()}
    return {"project": project, "version": version, "total": total, "requirements": reqs, "sent": sent, "tickets": tickets, "choices": CHOICES}


# ---------------------------------------------------------------- 发给策划
_HOWTO = ["请按编号逐行回复（可以写在一条评论里，一行一条）：",
          "Q编号 确认　　　　　　—— 期望字段写得对",
          "Q编号 改为 <正确写法>　—— 期望字段写得不对，以你写的为准",
          "Q编号 需求 / 配置 / 代码 —— 不一致时以哪一方为准，后面可以接说明",
          "Q编号 其他 <说明>　　　—— 都不对或另有安排",
          "例：Q1 确认　／　Q2 改为 每天 3 次　／　Q5 配置 表是对的"]


def _lines(req, jira=False):
    b, li = ("*", "*") if jira else ("**", "-")
    L = [(f"h4. {req['title']}（{req['name']}）" if jira else f"### {req['title']}（`{req['name']}`）"), ""]
    for x in req["items"]:
        if x["type"] == "field":
            L.append(f"{li} {b}{x['code']} 期望字段「{FIELD_CN.get(x['key'], x['key'])}」{b}：{_short(x['value']) if x['value'] not in (None, '') else '（需求没写，请给出）'}"
                     + (f"（出处：{_short(x['ref'], 160)}）" if x.get("ref") else "")
                     + (f"；代码里：{_short(x['impl_note'], 160)}" if x.get("impl_note") else ""))
        else:
            L.append(f"{li} {b}{x['code']} 不一致：{_short(x['item'], 120)}{b}")
            for lab, k in (("需求", "requirement"), ("配置", "config"), ("代码", "code_side")):
                if x.get(k):
                    L.append(f"{'**' if jira else '  -'} {lab}：{x[k]}")
    return L + [""]


def text(project, version, jira_key=None, fmt="markdown", names=None):
    """给策划的确认单。jira_key 给了只含挂在这个工单上的需求、names 给了只含这些需求；fmt=jira 用 Jira wiki 写法。"""
    d = items(project, version)
    reqs = [r for r in d["requirements"] if r["items"] and (not jira_key or r["jira"] == jira_key) and (not names or r["name"] in names)]
    jira = fmt == "jira"
    n = sum(len(r["items"]) for r in reqs)
    head = [f"{MARK}{version} 共 {n} 项需要策划确认（期望值没确认的用例只能记「观察」，不一致不定夺测试结论只能判「不一致」）", ""] + _HOWTO + [""]
    body = []
    for r in reqs:
        body += _lines(r, jira)
    return {"text": "\n".join(head + body).rstrip() + "\n", "count": n, "requirements": [r["name"] for r in reqs]}


def send(project, version, keys=None):
    """提「待策划确认」单：按策划分组，每位策划本版本一张新单（指派给他、关联各需求的工单），不在需求工单里评论。
    这位策划已经有确认单的，在那张单上追加一条评论（列出当前还待确认的），不重复建单。没填策划的需求合成一张不指派的单。
    keys 给了只发这些确认单（单号）或这些策划。"""
    import jiraflow as JF
    JF._need()
    conf = JF.project_conf(project)
    d = items(project, version)
    pkey = conf["key"] or _key_from_requirements(d["requirements"])
    if not pkey:
        raise ConfirmError(f"不知道待确认单建在哪个 Jira 项目：项目 {project} 没配 Jira 项目键，版本清单里的需求也都没填工单号。"
                           "到「设置 → Jira 对接」填项目键，或在版本清单里给需求填上工单号")
    groups = {}
    for r in d["requirements"]:
        if r["items"]:
            groups.setdefault(r["planner"] or "", []).append(r)
    st = _load_state(project, version)
    if keys:
        groups = {who: v for who, v in groups.items() if who in keys or (st["tickets"].get(who) or {}).get("key") in keys}
    if not groups:
        raise ConfirmError("没有待确认项需要发送")
    out = []
    for who, reqs in groups.items():
        names = [r["name"] for r in reqs]
        t = text(project, version, fmt="jira", names=names)
        codes = [x["code"] for r in reqs for x in r["items"]]
        user = _find_user(JF, who) if who else None
        tk = st["tickets"].get(who)
        if tk:   # 已有确认单：追加当前待确认的
            res = JF.comment(tk["key"], (f"[~{user}] " if user else "") + "还有以下项待确认（编号不变）：\n\n" + t["text"])
            key, created, link_err = tk["key"], False, None
            tk["requirements"] = sorted(set(tk.get("requirements") or []) | set(names))
            entry = {"comment_id": res.get("id")}
        else:
            titles = "、".join(r["title"] or r["name"] for r in reqs)
            fields = {"project": {"key": pkey}, "summary": f"【待策划确认】{project} {version} {titles}：共 {t['count']} 项"[:250],
                      "description": t["text"] + "\n\n请直接在本单评论里回复（格式不限，写清是哪一项；按编号回复最快）。回复后由 device-qa 的 AI 读取并回写测试情报。"
                      + ("\n\n相关需求工单：" + "、".join(dict.fromkeys(r["jira"] for r in reqs if r["jira"])) if any(r["jira"] for r in reqs) else ""),
                      "labels": list(dict.fromkeys((conf.get("labels") or []) + ["device-qa-confirm"]))}
            if user:
                fields["assignee"] = {"name": user}
            try:
                key = JF.create_issue({**fields, "issuetype": {"name": CONFIRM_ISSUE_TYPE}})
            except JF.JiraError as e:
                raise ConfirmError(f"建待确认单（问题类型「{CONFIRM_ISSUE_TYPE}」）失败：{e}")
            link_err = []
            for rk in dict.fromkeys(r["jira"] for r in reqs if r["jira"]):
                try:
                    JF.link(key, rk)
                except Exception as e:  # noqa: BLE001  关联失败不影响确认单本身
                    link_err.append(f"{rk}：{e}")
            created = True
            st["tickets"][who] = {"key": key, "t": time.time(), "requirements": names, "assignee": user}
            entry = {"issue": True}
        st["sent"].setdefault(key, []).append({**entry, "t": time.time(), "codes": codes, "requirements": names})
        out.append({"jira": key, "created": created, "planner": who or None, "assignee": user, "count": t["count"],
                    "requirements": names, "link_errors": link_err or None})
    _save_state(project, version, st)
    return {"sent": out}


def _key_from_requirements(reqs):
    """没配 Jira 项目键时，从版本清单里需求的工单号推（BUB3-89 → BUB3），取出现最多的。"""
    keys = [k.rsplit("-", 1)[0] for r in reqs if r.get("jira") for k in [r["jira"]]]
    return max(set(keys), key=keys.count) if keys else ""


def _find_user(JF, name):
    try:
        res = JF._req("GET", "/rest/api/2/user/search?username=" + urllib.parse.quote(name))
    except Exception:  # noqa: BLE001  找不到人不影响发送
        return None
    names = [u.get("name") for u in res or [] if u.get("active", True) and name in (u.get("displayName") or "")]
    return names[0] if len(names) == 1 else None


# ---------------------------------------------------------------- 解析答复
_LINE = re.compile(r"^\s*[-*•·]?\s*[\[【(（]?\s*[Qq]\s*(\d+)\s*[\]】)）]?\s*[:：、，,.。\-—]*\s*(.*)$")
_YES = re.compile(r"^(确认|对|没问题|无误|正确|是|同意|ok|okay|yes|√|✓|✔)(?:[\s，,。.!！]|$)", re.I)
_CHANGE = re.compile(r"^(?:改为|改成|应为|应该是|修改为|更正为|以此为准)\s*[:：]?\s*(.+)$")
_SIDE = re.compile(r"^以?\s*(需求|配置|代码|其他|其它)\s*(?:为准)?\s*[:：，,。.]?\s*(.*)$")
_SIDES = {"需求": "requirement", "配置": "config", "代码": "code", "其他": "other", "其它": "other"}


def parse(body, kinds):
    """一条评论 → [{code, action, value / choice, note}]。kinds：code → field / conflict（决定怎么理解后面的话）。"""
    out = []
    for line in str(body or "").splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        code, rest = f"Q{m.group(1)}", m.group(2).strip()
        kind = kinds.get(code)
        if not kind or not rest:
            continue
        if kind == "field":
            if _YES.match(rest):
                out.append({"code": code, "action": "confirm", "note": _YES.sub("", rest, 1).strip(" ，,。") or None})
            elif _CHANGE.match(rest):
                out.append({"code": code, "action": "change", "value": _CHANGE.match(rest).group(1).strip()})
            else:
                out.append({"code": code, "action": "unclear", "note": rest})
        else:
            s = _SIDE.match(rest)
            if s:
                out.append({"code": code, "action": "choose", "choice": _SIDES[s.group(1)], "note": s.group(2).strip() or None})
            else:
                out.append({"code": code, "action": "unclear", "note": rest})
    return out


def replies(project, version):
    """已发送的工单上、发送之后、不是 device-qa 写的评论原文（给 AI 读自由格式的答复）。"""
    import jiraflow as JF
    st = _load_state(project, version)
    out, errors = [], []
    for key, sends in st["sent"].items():
        if not sends:
            continue
        since = min(s["t"] for s in sends)
        try:
            cs = JF.comments(key)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{key}：{e}")
            continue
        for c in cs:
            if MARK in c["body"] or c["body"].lstrip().startswith(JF.DQA_MARK):   # device-qa 自己发的
                continue
            if _jira_time(c["created"]) < since - 60:
                continue
            out.append({"jira": key, "comment_id": c["id"], "by": c["author_name"] or c["author"], "at": c["created"],
                        "body": c["body"][:6000], "requirements": sorted({r for s in sends for r in s.get("requirements") or []})})
    return {"replies": out, "errors": errors}


def pull(project, version):
    """拉已发送工单上、发送之后的非 device-qa 评论，按编号解析成待回写的答复（不写盘，控制台过目后 apply）。"""
    d = items(project, version)
    pending = {x["code"]: (r, x) for r in d["requirements"] for x in r["items"]}
    kinds = {x["code"]: x["type"] for r in d["requirements"] for x in r["items"]}
    answers = []
    rp = replies(project, version)
    for c in rp["replies"]:
        key = c["jira"]
        for a in parse(c["body"], kinds):
            r, x = pending.get(a["code"], (None, None))
            answers.append({**a, "jira": key, "by": c["by"], "at": c["at"][:10], "comment_id": c["comment_id"],
                            "feature": r["name"] if r else None, "title": r["title"] if r else None,
                            "item": (x.get("key") or x.get("item")) if x else None, "open": bool(x)})
    # 同一项多次答复取最后一条
    last = {}
    for a in answers:
        last[a["code"]] = a
    return {"answers": list(last.values()), "errors": rp["errors"]}


def _jira_time(s):
    """Jira 时间 2026-12-09T14:40:42.000+0800 → 时间戳；认不出返回 0（不过滤）。"""
    from datetime import datetime
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(str(s), fmt).timestamp()
        except ValueError:
            pass
    return 0


# ---------------------------------------------------------------- 回写
def apply(project, version, answers, by=None):
    """answers：[{code, action: confirm|change|choose, value?, choice?, note?, by?, quote?}]。按编号找到情报文件逐项回写。
    quote：策划答复原话（AI 理解自由格式答复时必带，回写进情报留底）。"""
    if not isinstance(answers, list) or not answers:
        raise ConfirmError("没有要回写的答复")
    d = items(project, version)
    where = {x["code"]: (r, x) for r in d["requirements"] for x in r["items"]}
    today = time.strftime("%Y-%m-%d")
    files, done, skipped = {}, [], []
    for a in answers:
        code, act = a.get("code"), a.get("action")
        who = (a.get("by") or by or "").strip()
        if code not in where:
            skipped.append({"code": code, "reason": "不在待确认清单里（可能已经回写过）"})
            continue
        if act not in ("confirm", "change", "choose"):
            skipped.append({"code": code, "reason": "答复没看懂，请在控制台手动选"})
            continue
        if not who:
            raise ConfirmError(f"{code} 缺确认人")
        r, x = where[code]
        raw = files.get(r["path"])
        if raw is None:
            with open(r["path"], encoding="utf-8") as f:
                raw = files[r["path"]] = json.load(f)
        note = (a.get("note") or "").strip() or None
        if x["type"] == "field":
            if act == "choose":
                skipped.append({"code": code, "reason": "字段只能确认或改为"}); continue
            v = raw.get(x["key"])
            v = dict(v) if isinstance(v, dict) and "value" in v else {"value": v}
            if act == "change":
                nv = a.get("value")
                if nv in (None, ""):
                    skipped.append({"code": code, "reason": "改为后面没有写新值"}); continue
                if v.get("value") not in (None, "") and v.get("value") != nv:
                    v["previous_value"] = v.get("value")
                v.update(value=nv, source="requirement", ref=f"策划 {who} {today} 确认")
            else:
                v.setdefault("source", "requirement")
            v.update(confirmed_by=who, confirmed_at=today)
            if note:
                v["confirm_note"] = note
            if a.get("quote"):
                v["confirm_quote"] = str(a["quote"])[:500]
            raw[x["key"]] = v
        else:
            choice = a.get("choice")
            if act != "choose" or choice not in CHOICES:
                skipped.append({"code": code, "reason": "不一致要选以哪一方为准"}); continue
            lst = raw.get("inconsistencies")
            lst = lst.get("value") if isinstance(lst, dict) else lst
            idx = next((i for i, it in enumerate(lst or []) if it and _inc_ident(it) == x["ident"]), None)
            if idx is None:
                skipped.append({"code": code, "reason": "情报文件里找不到这条不一致"}); continue
            it = lst[idx] if isinstance(lst[idx], dict) else {"item": lst[idx]}
            it["resolution"] = {"choice": choice, "by": who, "at": today, **({"note": note} if note else {}),
                                **({"quote": str(a["quote"])[:500]} if a.get("quote") else {})}
            lst[idx] = it
        done.append({"code": code, "feature": r["name"], "type": x["type"], "action": act})
    for p, raw in files.items():
        BM._write(p, raw)
    return {"applied": done, "skipped": skipped, "files": sorted(files)}
