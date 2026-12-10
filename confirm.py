"""确认闭环：版本的待确认清单 → 发给策划 / 程序（按人单独提 Jira 待确认单 / 复制文本）→ 拉答复 → 回写情报。

待确认的三类东西（前两类与控制台「待确认」同一口径，profile.open_items）：
  - 期望类字段：没有任何依据（basis=unconfirmed / plain），或标了 review（测试残留、钱 / 奖励口径等）还没人确认；
  - 阻塞类不一致（conflict 交策划、impl_issue 交程序），还没定夺；
  - 观察用例（type=point）：用例判据是 explore、本版本台账里最近一次结论是「观察」，而且期望没有挂到上面两类待确认项上
    （挂上了的随那一项确认自动升级，不重复列）。策划答「确认」= AI 观察到的表现就是想要的效果，「改为」= 给出正确期望；
    回写到用例的 expect.value + confirmed_by，下一轮就能判通过 / 失败。
以实现为准（basis=impl）的字段不进清单。
默认结论（optional=true）：conflict 写了 default 的不一致，不等答复就按仓库里现成的一方（代码 / 配置）走，不计入待确认数、不挡定稿；
清单里照样列出并带编号，策划不同意时照常回复「Qn 需求 / 其他 …」否决。
减少重复确认的三件事（本文件后半）：inherit 沿用上一版没变的确认；money_sheet 把钱和奖励类字段汇成一张对照表一次签；
观察用例带上截图证据（evidence），控制台按「验收卡」展示，策划看图点是 / 不是。每项带 owner（planner / dev / qa），按「角色 + 人」分组提单。
每一项有一个本版本内稳定的编号 Q1、Q2…（存在本机 <state>/confirm/<项目>/<版本>.json，重发、重新导出编号不变），
策划按编号逐行回复：
  Q1 确认              字段写得对
  Q1 改为 <正确写法>    字段写得不对，以这句为准
  Q5 需求 / 配置 / 代码  不一致以哪一方为准（后面可以接说明）
  Q5 其他 <说明>        都不对 / 另有安排
  Q1 以实现为准          字段按当前实现确认；不一致以代码为准（策划 / 程序说不清需求时的默认结案方式）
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
import record as R

MARK = "【device-qa 待策划确认】"
MARKS = (MARK, "【device-qa 待程序确认】", "【device-qa 待确认】")
ROLE_CN = {"planner": "策划", "dev": "程序", "qa": "QA"}
CONFIRM_ISSUE_TYPE = "任务"   # 待确认单统一用「任务」类型
CHOICES = {"requirement": "以需求为准", "config": "以配置为准", "code": "以代码（实现）为准", "other": "其他"}
IMPL_NOTE = "以实现为准"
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


def person_of(owner, role="策划"):
    """版本清单 owner 写法如「策划 邓豪；程序 陈德怀」，取某个角色的人名。"""
    m = re.search(re.escape(role) + r"\s*[:：]?\s*([^；;，,\s/]+)", str(owner or ""))
    return m.group(1) if m and m.group(1) != role else None


def planner_of(owner):
    return person_of(owner, "策划")


def group_of(req, owner):
    """确认单分组键：策划的沿用老写法（人名，没填为 ""），程序 / QA 的写「程序:人名」「QA:」。"""
    if owner == "dev":
        return "程序:" + (req.get("dev") or "")
    if owner == "qa":
        return "QA:"
    return req.get("planner") or ""


def group_role(group):
    return "dev" if group.startswith("程序:") else "qa" if group.startswith("QA:") else "planner"


def group_person(group):
    return group.split(":", 1)[1] if ":" in group else group


# ---------------------------------------------------------------- 清单
def _latest_results(project, version):
    """本版本台账里每个（需求, 用例 id）最近一次结论（测试任务带的版本或包版本号等于 version，与控制台覆盖率同口径）。"""
    out = {}
    for r in R.ledger():   # 新的在前
        if r.get("project") != project or version not in (r.get("test_version"), r.get("app_version")):
            continue
        out.setdefault((r.get("feature") or "", r.get("id")), r)
    return out


_IMG_RE = re.compile(r"\.(png|jpe?g|webp)$", re.I)


def _images(res):
    """一条台账结论里的截图证据（绝对路径；记的是相对路径时按会话产物目录补全）。"""
    out, d = [], None
    for e in (str(x) for x in (res or {}).get("evidence") or []):
        if not _IMG_RE.search(e):
            continue
        if not os.path.isabs(e):
            d = d or (R.find_session_dir(res.get("session_id")) if res.get("session_id") else None)
            e = os.path.join(d, e) if d else e
        out.append(e)
    return out


def _expect_text(tp):
    ex = tp.get("expect")
    if isinstance(ex, dict):
        parts = [ex.get("value"), ex.get("relation")]
        return "；".join(_short(x, 200) for x in parts if x not in (None, "")) or None
    return _short(ex, 200) if ex not in (None, "") else None


def _observed_points(b, name, latest, pending_conflicts):
    """要策划给期望的观察用例：判据 explore、最近结论 observe、期望没挂到待确认字段 / 没定夺的不一致上。"""
    out = []
    pend_fields = set(b.get("unconfirmed") or [])
    for tp in b.get("test_points") or []:
        if tp.get("basis") != "explore" or not tp.get("id"):
            continue
        ex = tp.get("expect") if isinstance(tp.get("expect"), dict) else {}
        if ex.get("from_field") in pend_fields or (isinstance(ex.get("from_resolution"), str) and ex["from_resolution"] in pending_conflicts):
            continue
        r = latest.get((name, tp["id"])) or latest.get(("", tp["id"]))
        if not r or r.get("verdict") != "observe":
            continue
        out.append((tp, r))
    return out


def items(project, version):
    """版本全部需求的待确认项（带稳定编号）。"""
    m = P.load_version(project, version)
    st = _load_state(project, version)
    latest = _latest_results(project, version)
    reqs, total, optional = [], 0, 0
    for r in m["requirements"]:
        name = r["name"]
        try:
            b = P.load_feature(project, name, version)
        except (FileNotFoundError, ValueError):
            continue
        out = []
        rq = {"planner": planner_of(r.get("owner")), "dev": person_of(r.get("owner"), "程序")}
        for k in b.get("unconfirmed") or []:
            v = b["fields"].get(k) or {}
            rv = P.review_of(v)
            owner = rv["owner"] if rv else "planner"
            out.append({"code": _code(st, f"{name}|F|{k}"), "type": "field", "key": k, "value": v.get("value"),
                        "source": v.get("source"), "basis": v.get("basis"), "ref": v.get("ref"), "impl_note": v.get("impl_note"),
                        "review": rv, "owner": owner, "group": group_of(rq, owner),
                        "can_accept_impl": v.get("source") in ("impl", "code") and v.get("value") not in (None, "")})
        for it in b.get("inconsistencies") or []:
            if it["kind"] not in P.BLOCKING_KINDS or it["resolved"]:
                continue
            raw = it["value"]
            owner = it.get("owner") or P.INCONSISTENCY_KINDS[it["kind"]]["owner"] or "planner"
            code_side = _side(raw.get("code")) if isinstance(raw, dict) else ""
            out.append({"code": _code(st, f"{name}|C|{_inc_ident(raw)}"), "type": "conflict", "kind": it["kind"], "ident": _inc_ident(raw),
                        "owner": owner, "group": group_of(rq, owner), "can_accept_impl": bool(code_side),
                        "item": raw.get("item") if isinstance(raw, dict) else raw,
                        "requirement": _side(raw.get("requirement")) if isinstance(raw, dict) else "",
                        "config": _side(raw.get("config")) if isinstance(raw, dict) else "",
                        "code_side": code_side,
                        "note": raw.get("note") if isinstance(raw, dict) else None})
        for it in b.get("inconsistencies") or []:   # 默认结论：不计数、不阻塞，只列出来给人否决的机会
            if it["kind"] != "defaulted" or it["resolved"]:
                continue
            raw = it["value"]
            dflt = raw.get("default")
            owner = it.get("owner") or "planner"
            out.append({"code": _code(st, f"{name}|C|{_inc_ident(raw)}"), "type": "conflict", "kind": "defaulted", "optional": True,
                        "default": it["default"], "default_why": dflt.get("why") if isinstance(dflt, dict) else None,
                        "ident": _inc_ident(raw), "owner": owner, "group": group_of(rq, owner), "can_accept_impl": False,
                        "item": raw.get("item"), "requirement": _side(raw.get("requirement")), "config": _side(raw.get("config")),
                        "code_side": _side(raw.get("code")), "note": raw.get("note")})
        pending_conflicts = {str(x["value"].get("item") if isinstance(x["value"], dict) else x["value"])
                             for x in b.get("inconsistencies") or [] if x["kind"] in P.BLOCKING_KINDS and not x["resolved"]}
        for tp, res in _observed_points(b, name, latest, pending_conflicts):
            observed = (res.get("actual") or "").strip()
            out.append({"code": _code(st, f"{name}|T|{tp['id']}"), "type": "point", "id": tp["id"], "title": tp.get("title") or res.get("title"),
                        "observed": observed, "expect": _expect_text(tp), "note": tp.get("note"), "uncovered": res.get("uncovered"),
                        "result_uid": res.get("uid"), "session_id": res.get("session_id"), "tested_at": res.get("t"),
                        "evidence": _images(res), "steps": res.get("steps") or None, "app_version": res.get("app_version"),
                        "owner": "planner", "group": group_of(rq, "planner"), "can_accept_impl": bool(observed)})
        resolved = [{"item": (x["value"].get("item") if isinstance(x["value"], dict) else x["value"]), **x["value"]["resolution"]}
                    for x in b.get("inconsistencies") or [] if x["resolved"]]
        confirmed = [{"key": k, "by": b["fields"][k].get("confirmed_by"), "at": b["fields"][k].get("confirmed_at")}
                     for k in b.get("confirmed") or [] if b["fields"][k].get("confirmed_at")]
        confirmed += [{"key": t["id"], "type": "point", "title": t.get("title"), "by": t.get("confirmed_by"), "at": t.get("confirmed_at")}
                      for t in b.get("test_points") or [] if t.get("confirmed_by") and t.get("confirmed_at")]
        total += sum(1 for x in out if not x.get("optional"))
        optional += sum(1 for x in out if x.get("optional"))
        keys = jira_keys(r.get("jira"))
        reqs.append({"name": name, "title": r.get("title") or b.get("title"), "jira": keys[0] if keys else None,
                     "planner": rq["planner"], "dev": rq["dev"], "path": b["path"], "source": b.get("source"),
                     "items": out, "resolved": resolved, "confirmed": confirmed})
    _save_state(project, version, st)
    sent = {k: v[-1] for k, v in st["sent"].items() if v}
    for r in reqs:   # 这个需求的确认单：按每项的分组（策划 / 程序）各自那张
        for x in r["items"]:
            tk = st["tickets"].get(x["group"])
            x["ticket"] = tk["key"] if tk else None
        tk = st["tickets"].get(r["planner"] or "")
        r["ticket"] = tk["key"] if tk else None
        r["tickets"] = list(dict.fromkeys(x["ticket"] for x in r["items"] if x["ticket"])) or ([r["ticket"]] if r["ticket"] else [])
    tickets = {tk["key"]: {**tk, "planner": group_person(who) if group_role(who) == "planner" else None,
                           "role": group_role(who), "person": group_person(who) or None} for who, tk in st["tickets"].items()}
    return {"project": project, "version": version, "total": total, "optional": optional, "requirements": reqs, "sent": sent, "tickets": tickets,
            "choices": CHOICES}


# ---------------------------------------------------------------- 发给策划
_HOWTO = ["请按编号逐行回复（可以写在一条评论里，一行一条）：",
          "Q编号 确认　　　　　　—— 期望字段写得对；测试用例：实测观察到的表现就是想要的效果",
          "Q编号 改为 <正确写法>　—— 期望字段写得不对 / 测试用例应该是什么效果，以你写的为准",
          "Q编号 需求 / 配置 / 代码 —— 不一致时以哪一方为准，后面可以接说明",
          "Q编号 其他 <说明>　　　—— 都不对或另有安排",
          "Q编号 以实现为准　　　—— 说不清原需求、现在游戏里的效果就是想要的（字段按当前实现确认，不一致以代码为准）",
          "例：Q1 确认　／　Q2 改为 每天 3 次　／　Q5 配置 表是对的　／　Q6 以实现为准"]


def _lines(req, jira=False):
    b, li = ("*", "*") if jira else ("**", "-")
    L = [(f"h4. {req['title']}（{req['name']}）" if jira else f"### {req['title']}（`{req['name']}`）"), ""]
    for x in req["items"]:
        if x["type"] == "point":
            L.append(f"{li} {b}{x['code']} 测试用例「{_short(x['title'] or x['id'], 80)}」{b}：实测观察到 {_short(x['observed']).rstrip('。.；; ') if x['observed'] else '（没写观察结果）'}"
                     + (f"（当前情报的写法：{_short(x['expect'], 160)}）" if x.get("expect") else "")
                     + "；这是想要的效果吗？")
            if x.get("uncovered"):
                L.append(f"{'**' if jira else '  -'} 另有没测到的部分（QA 补测，不用答）：{_short(x['uncovered'], 200)}")
        elif x["type"] == "field":
            cur = "当前实现：" if x.get("source") in ("impl", "code") else ""
            L.append(f"{li} {b}{x['code']} 期望字段「{FIELD_CN.get(x['key'], x['key'])}」{b}：{cur}{_short(x['value']) if x['value'] not in (None, '') else '（需求没写，请给出）'}"
                     + (f"（出处：{_short(x['ref'], 160)}）" if x.get("ref") else "")
                     + (f"；代码里：{_short(x['impl_note'], 160)}" if x.get("impl_note") else "")
                     + (f"；请看一眼的原因：{_short(x['review']['reason'], 160)}" if x.get("review") and x["review"].get("reason") else ""))
        elif x.get("optional"):
            continue
        else:
            lab = "实现存疑" if x.get("kind") == "impl_issue" else "不一致"
            L.append(f"{li} {b}{x['code']} {lab}：{_short(x['item'], 120)}{b}")
            for lab, k in (("需求", "requirement"), ("配置", "config"), ("代码", "code_side")):
                if x.get(k):
                    L.append(f"{'**' if jira else '  -'} {lab}：{x[k]}")
    opt = [x for x in req["items"] if x.get("optional")]
    if opt:
        L += ["", f"{li} 以下按默认结论处理，{b}不用回复{b}；不同意才回复「Q编号 需求 / 其他 <说明>」："]
        for x in opt:
            side = {"code": "代码", "config": "配置"}.get(x["default"], x["default"])
            L.append(f"{'**' if jira else '  -'} {x['code']} {_short(x['item'], 120)}：按{side}走（{_short(x.get('code_side') if x['default'] == 'code' else x.get('config'), 160)}）"
                     + (f"；文档说法：{_short(x['requirement'], 160)}" if x.get("requirement") else "")
                     + (f"；理由：{_short(x['default_why'], 120)}" if x.get("default_why") else ""))
    return L + [""]


def text(project, version, jira_key=None, fmt="markdown", names=None, group=None):
    """确认单。jira_key 给了只含挂在这个工单上的需求、names 给了只含这些需求、group 给了只含这一组（策划人名 / 「程序:人名」）的项；
    fmt=jira 用 Jira wiki 写法。"""
    d = items(project, version)
    reqs = []
    for r in d["requirements"]:
        its = [x for x in r["items"] if group is None or x["group"] == group]
        if its and (not jira_key or r["jira"] == jira_key) and (not names or r["name"] in names):
            reqs.append({**r, "items": its})
    jira = fmt == "jira"
    n = sum(1 for r in reqs for x in r["items"] if not x.get("optional"))
    n_opt = sum(1 for r in reqs for x in r["items"] if x.get("optional"))
    role = group_role(group) if group is not None else None
    mark = {"dev": MARKS[1], "planner": MARK}.get(role, MARKS[2])
    who = ROLE_CN.get(role, "策划 / 程序")
    head = [f"{mark}{version} 共 {n} 项需要{who}确认（只列必须有人看一眼的；说不清原需求的直接回「以实现为准」）"
            + (f"；另有 {n_opt} 项已按默认结论处理，仅知会" if n_opt else ""), ""] + (_HOWTO if n else []) + [""]
    body = []
    for r in reqs:
        body += _lines(r, jira)
    return {"text": "\n".join(head + body).rstrip() + "\n", "count": n, "optional": n_opt, "requirements": [r["name"] for r in reqs]}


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
        for x in r["items"]:
            g = groups.setdefault(x["group"], {})
            g.setdefault(r["name"], {**r, "items": []})["items"].append(x)
    groups = {g: list(v.values()) for g, v in groups.items()}
    st = _load_state(project, version)
    if keys:
        groups = {who: v for who, v in groups.items()
                  if who in keys or group_person(who) in keys or (st["tickets"].get(who) or {}).get("key") in keys}
    if not groups:
        raise ConfirmError("没有待确认项需要发送")
    out = []
    for who, reqs in groups.items():
        names = [r["name"] for r in reqs]
        t = text(project, version, fmt="jira", names=names, group=who)
        codes = [x["code"] for r in reqs for x in r["items"]]
        role, person = group_role(who), group_person(who)
        user = _find_user(JF, person) if person else None
        tk = st["tickets"].get(who)
        if tk:   # 已有确认单：追加当前待确认的
            res = JF.comment(tk["key"], (f"[~{user}] " if user else "") + "还有以下项待确认（编号不变）：\n\n" + t["text"])
            key, created, link_err = tk["key"], False, None
            tk["requirements"] = sorted(set(tk.get("requirements") or []) | set(names))
            entry = {"comment_id": res.get("id")}
        else:
            titles = "、".join(r["title"] or r["name"] for r in reqs)
            fields = {"project": {"key": pkey}, "summary": (f"【待{ROLE_CN.get(role, '策划')}确认】{project} {version} {titles}：共 {t['count']} 项" if t["count"]
                                  else f"【知会{ROLE_CN.get(role, '策划')}】{project} {version} {titles}：{t['optional']} 项按默认结论处理")[:250],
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
        out.append({"jira": key, "created": created, "planner": person or None if role == "planner" else None, "role": role,
                    "person": person or None, "assignee": user, "count": t["count"],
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
_SIDE = re.compile(r"^以?\s*(需求|配置|代码|实现|其他|其它)\s*(?:为准)?\s*[:：，,。.]?\s*(.*)$")
_SIDES = {"需求": "requirement", "配置": "config", "代码": "code", "实现": "code", "其他": "other", "其它": "other"}
_IMPL = re.compile(r"^(?:以|按)?\s*(?:当前|现在的?)?\s*(?:实现|代码|(?:游戏里的?)?效果)\s*(?:为准)?\s*[:：，,。.]?\s*(.*)$")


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
        if kind in ("field", "point"):
            if _IMPL.match(rest):
                extra = _IMPL.match(rest).group(1).strip(" ，,。")
                out.append({"code": code, "action": "confirm", "note": IMPL_NOTE + (f"：{extra}" if extra else "")})
            elif _YES.match(rest):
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
            if any(m in c["body"] for m in MARKS) or c["body"].lstrip().startswith(JF.DQA_MARK):   # device-qa 自己发的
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
                            "item": (x.get("key") or x.get("item") or x.get("title") or x.get("id")) if x else None, "open": bool(x)})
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
        if x["type"] == "point":
            if act == "choose":
                skipped.append({"code": code, "reason": "测试用例只能确认或改为"}); continue
            tps = raw.get("test_points") or []
            idx = next((i for i, t in enumerate(tps) if isinstance(t, dict) and t.get("id") == x["id"]), None)
            if idx is None:
                skipped.append({"code": code, "reason": "情报文件里找不到这个测试用例"}); continue
            tp = dict(tps[idx])
            ex = dict(tp["expect"]) if isinstance(tp.get("expect"), dict) else ({"value": tp["expect"]} if tp.get("expect") not in (None, "") else {})
            if act == "change":
                nv = a.get("value")
                if nv in (None, ""):
                    skipped.append({"code": code, "reason": "改为后面没有写新值"}); continue
                if ex.get("value") not in (None, "") and ex.get("value") != nv:
                    ex["previous_value"] = ex.get("value")
                ex["value"] = nv
            else:   # 确认 / 以实现为准：实测观察到的表现就是期望
                if not x.get("observed"):
                    skipped.append({"code": code, "reason": "这条观察没写实际表现，无从确认，请改为正确期望"}); continue
                if ex.get("value") not in (None, "") and ex.get("value") != x["observed"]:
                    ex["previous_value"] = ex.get("value")
                ex["value"] = x["observed"]
                ex["from_observation"] = {"result": x.get("result_uid"), "at": time.strftime("%Y-%m-%d", time.localtime(x.get("tested_at") or time.time()))}
            ex["ref"] = f"{who} {today} 确认"
            tp.update(expect=ex, confirmed_by=who, confirmed_at=today)
            if note:
                tp["confirm_note"] = note
            if a.get("quote"):
                tp["confirm_quote"] = str(a["quote"])[:500]
            tps[idx] = tp
            raw["test_points"] = tps
        elif x["type"] == "field":
            if act == "choose":
                skipped.append({"code": code, "reason": "字段只能确认或改为"}); continue
            v = raw.get(x["key"])
            v = dict(v) if isinstance(v, dict) and "value" in v else {"value": v}
            if act == "confirm" and str(note or "").startswith(IMPL_NOTE) and not x.get("can_accept_impl"):
                skipped.append({"code": code, "reason": "这个字段不是取自实现（或实现没写值），「以实现为准」无从确认，请确认或改为"}); continue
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


def accept_impl(project, version, codes=None, by=None):
    """以实现为准结案：说不清原需求时，字段按当前实现确认、不一致以代码为准定夺。
    codes 给了只处理这些编号（单条「以实现为准」，标了 review 的字段 / 实现存疑也可以）；
    不给时批量处理所有「文档 vs 实现」类不一致（kind=conflict 且写了代码一方）——标了 review 的字段和实现存疑（impl_issue）
    是必须有人逐条看的，批量时跳过。"""
    d = items(project, version)
    answers, skipped = [], []
    for r in d["requirements"]:
        for x in r["items"]:
            if codes is not None and x["code"] not in codes:
                continue
            if codes is None and (x["type"] != "conflict" or x.get("kind") != "conflict"):
                continue
            if not x.get("can_accept_impl"):
                skipped.append({"code": x["code"], "reason": "没有实现一方的说法（字段不是取自实现 / 不一致没写代码一方 / 观察没写实际表现），只能逐条确认或改为"})
                continue
            if x["type"] in ("field", "point"):
                answers.append({"code": x["code"], "action": "confirm", "note": IMPL_NOTE})
            else:
                answers.append({"code": x["code"], "action": "choose", "choice": "code", "note": IMPL_NOTE})
    if not answers:
        return {"applied": [], "skipped": skipped, "files": []}
    res = apply(project, version, answers, by=by)
    res["skipped"] = skipped + res["skipped"]
    return res


# ---------------------------------------------------------------- 沿用上一版的确认
_CONFIRM_KEYS = ("confirmed_by", "confirmed_at", "confirm_note", "confirm_quote", "confirmed_from")
_POINT_VOLATILE = _CONFIRM_KEYS + ("basis", "dryrun", "needs", "note", "verified_in", "verified_by", "deprecated")


def _prev_source(project, name, version):
    """比 version 早、最近一次写过这个需求的情报（没有就用基础说明书）→ (来源标签, 路径, 原文)；都没有返回 None。"""
    for vv in P._version_names(project):
        if not P._vless(vv, version):
            continue
        for d in P.version_dirs(project, vv):
            p = os.path.join(d, name + ".json")
            if os.path.isfile(p):
                return vv, p, P._read_json(p)
    p = P._base_feature_path(project, name)
    return ("基础说明书", p, P._read_json(p)) if p else None


def _cfg_sha(raw):
    return (raw.get("basis") or {}).get("content_sha1") if isinstance(raw.get("basis"), dict) else None


def _strip_point(tp):
    return {k: v for k, v in tp.items() if k not in _POINT_VOLATILE}


def inherit(project, version, names=None, dry=False):
    """沿用确认：本版本情报里的期望字段 / 测试用例 / 不一致，内容和上一版（或基础说明书）一字不差、上一版有人确认或定夺过的，
    把那次确认带过来（标 confirmed_from / resolution.from），不再让同一个人对同一句话确认第二次。
    保守规则：值必须完全相同；取自配置表的字段还要求两版情报标注的配置表内容摘要相同（表改过就重新确认）；
    本版本已经有人确认 / 定夺的不动。dry=True 只返回会沿用哪些，不写文件。"""
    m = P.load_version(project, version)
    out, files = [], {}
    for r in m["requirements"]:
        name = r["name"]
        if names and name not in names:
            continue
        path = None
        for d in P.version_dirs(project, version):
            p = os.path.join(d, name + ".json")
            if os.path.isfile(p):
                path = p
        prev = _prev_source(project, name, version) if path else None
        if not path or not prev:
            continue
        frm, _, old = prev
        raw = P._read_json(path)
        if not raw or not old:
            continue
        same_cfg = _cfg_sha(raw) is not None and _cfg_sha(raw) == _cfg_sha(old)
        changed = False
        for k, v in list(raw.items()):
            if k in P._FEATURE_META or k in P._FEATURE_SPECIAL or P.field_kind(k, v) != "expect":
                continue
            o = old.get(k)
            if not (isinstance(v, dict) and "value" in v and isinstance(o, dict)) or v.get("confirmed_by") or not o.get("confirmed_by"):
                continue
            if v.get("value") in (None, "") or v.get("value") != o.get("value"):
                continue
            if v.get("source") == "config" and not same_cfg:   # 表改过（或没标注，比不了）：取自配置表的确认不沿用
                continue
            nv = {**v, "confirmed_by": o["confirmed_by"], "confirmed_from": o.get("confirmed_from") or frm}
            if o.get("confirmed_at"):
                nv["confirmed_at"] = o["confirmed_at"]
            raw[k] = nv
            changed = True
            out.append({"feature": name, "type": "field", "key": k, "by": o["confirmed_by"], "from": nv["confirmed_from"]})
        old_tp = {t.get("id"): t for t in old.get("test_points") or [] if isinstance(t, dict) and t.get("id")}
        tps = raw.get("test_points") or []
        for i, t in enumerate(tps):
            o = old_tp.get(t.get("id")) if isinstance(t, dict) else None
            if not o or t.get("confirmed_by") or not o.get("confirmed_by") or _strip_point(t) != _strip_point(o):
                continue
            ex = t.get("expect") if isinstance(t.get("expect"), dict) else {}
            if ex.get("from_config") and not same_cfg:
                continue
            nt = {**t, "confirmed_by": o["confirmed_by"], "confirmed_from": o.get("confirmed_from") or frm}
            if o.get("confirmed_at"):
                nt["confirmed_at"] = o["confirmed_at"]
            tps[i] = nt
            changed = True
            out.append({"feature": name, "type": "point", "key": t["id"], "by": o["confirmed_by"], "from": nt["confirmed_from"]})
        lst = raw.get("inconsistencies")
        lst = lst.get("value") if isinstance(lst, dict) else lst
        olst = old.get("inconsistencies")
        olst = olst.get("value") if isinstance(olst, dict) else olst
        old_inc = {_inc_ident(x): x for x in olst or [] if isinstance(x, dict) and P.inconsistency_resolved(x)}
        for i, it in enumerate(lst or []):
            if not isinstance(it, dict) or P.inconsistency_resolved(it):
                continue
            o = old_inc.get(_inc_ident(it))
            if not o or any(it.get(k) != o.get(k) for k in ("requirement", "config", "code")):
                continue
            it["resolution"] = {**o["resolution"], "from": o["resolution"].get("from") or frm}
            lst[i] = it
            changed = True
            out.append({"feature": name, "type": "conflict", "key": _inc_ident(it), "by": o["resolution"].get("by"), "from": it["resolution"]["from"]})
        if changed:
            files[path] = raw
    if not dry:
        for p, raw in files.items():
            BM._write(p, raw)
    return {"inherited": out, "files": sorted(files), "dry": bool(dry)}


# ---------------------------------------------------------------- 钱和奖励对照表：一张表一次签
MONEY_KINDS = ("money",)


def money_sheet(project, version):
    """本版本所有「钱和奖励口径」类待确认字段（review.kind=money）汇成一张表：当前写法、出处、上一版写法、有没有变、真机截图。
    策划扫一眼，没问题的一次签字（sign_money）；只有标了「变了 / 新增」的行值得细看。"""
    d = items(project, version)
    latest = _latest_results(project, version)
    rows = []
    for r in d["requirements"]:
        mine = [x for x in r["items"] if x["type"] == "field" and (x.get("review") or {}).get("kind") in MONEY_KINDS]
        if not mine:
            continue
        prev = _prev_source(project, r["name"], version)
        frm, old = (prev[0], prev[2]) if prev else (None, {})
        try:
            b = P.load_feature(project, r["name"], version)
        except (FileNotFoundError, ValueError):
            b = {}
        cur_raw = P._read_json(r["path"]) if r.get("path") else {}
        same_cfg = _cfg_sha(cur_raw) is not None and _cfg_sha(cur_raw) == _cfg_sha(old)
        for x in mine:
            o = old.get(x["key"]) if isinstance(old.get(x["key"]), dict) else None
            pv = o.get("value") if o else None
            if o is None or pv in (None, ""):
                state = "new"
            elif pv != x["value"]:
                state = "changed"
            elif x.get("source") == "config" and not same_cfg:
                state = "table_changed"   # 写法没变，但配置表本身改过（或比不了）
            else:
                state = "same"
            shots, pts = [], []
            for tp in b.get("test_points") or []:
                ex = tp.get("expect") if isinstance(tp.get("expect"), dict) else {}
                if ex.get("from_field") != x["key"]:
                    continue
                res = latest.get((r["name"], tp.get("id")))
                pts.append({"id": tp.get("id"), "title": tp.get("title"), "verdict": (res or {}).get("verdict"), "actual": _short((res or {}).get("actual"), 200) if res else None})
                shots += _images(res)
            rows.append({"code": x["code"], "feature": r["name"], "title": r["title"], "key": x["key"], "label": FIELD_CN.get(x["key"], x["key"]),
                         "value": x["value"], "source": x.get("source"), "ref": x.get("ref"), "reason": (x.get("review") or {}).get("reason"),
                         "group": x["group"], "state": state, "previous": pv, "previous_from": frm if o else None,
                         "previous_by": o.get("confirmed_by") if o else None, "points": pts, "evidence": shots[:6]})
    order = {"changed": 0, "new": 1, "table_changed": 2, "same": 3}
    rows.sort(key=lambda x: order[x["state"]])
    return {"project": project, "version": version, "rows": rows,
            "counts": {k: sum(1 for x in rows if x["state"] == k) for k in order},
            "state_cn": {"changed": "写法变了", "new": "本版新增", "table_changed": "写法没变、配置表改过", "same": "和上一版一样"}}


def money_text(project, version, fmt="markdown"):
    """对照表的文字版（贴飞书 / Jira）。"""
    s = money_sheet(project, version)
    if not s["rows"]:
        return {"text": "", "count": 0}
    L = [f"【device-qa 钱和奖励对照表】{version} 共 {len(s['rows'])} 项，请一次过目：没问题回复「钱表全部确认」；个别不对回复「Q编号 改为 …」。", ""]
    for x in s["rows"]:
        L.append(f"- **{x['code']} {x['title'] or x['feature']} · {x['label']}**［{s['state_cn'][x['state']]}］：{_short(x['value'], 400)}"
                 + (f"（上一版 {x['previous_from']}：{_short(x['previous'], 200)}）" if x["state"] == "changed" else "")
                 + (f"（出处：{_short(x['ref'], 120)}）" if x.get("ref") else ""))
    return {"text": "\n".join(L) + "\n", "count": len(s["rows"])}


def sign_money(project, version, by, codes=None):
    """一次签字：对照表里的行全部（或 codes 指定的）按当前写法确认。by 必须是签字的人。"""
    if not (by or "").strip():
        raise ConfirmError("缺确认人")
    rows = money_sheet(project, version)["rows"]
    want = [x["code"] for x in rows if codes is None or x["code"] in codes]
    if not want:
        return {"applied": [], "skipped": [], "files": []}
    return apply(project, version, [{"code": c, "action": "confirm", "note": "钱和奖励对照表一次确认"} for c in want], by=by.strip())
