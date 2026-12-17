#!/usr/bin/env python3
"""device-qa MCP 服务（stdio）：把执行器包成 MCP 工具，支持多项目 / 多设备 / 多个 AI 会话并发测试。
设计见 docs/09-MCP服务与多项目并发设计.md，§13 可发现性、§14 测新功能。

注册到 Claude Code：
    claude mcp add device-qa -- python3 /绝对路径/device-qa/mcp_server.py
    环境变量（可选）：DEVICE_QA_PROFILES 额外配置目录（多个用 : 分隔，功能说明书在其下 features/<项目>/）、
    DEVICE_QA_HOME 状态目录、DEVICE_QA_PORT_BASE 起始端口、DEVICE_QA_DOCS 手册目录

【我方决策】只用标准库实现 MCP 的 stdio JSON-RPC（initialize / tools / resources / prompts / ping），不引入官方 mcp SDK：
执行器一直只依赖标准库（+ 可选 Pillow），测试机上装依赖是额外负担；用到的协议面很小。
每个 Claude 会话起一个本进程；进程之间靠 session.py 的文件租约协调，同一进程内可同时开多个会话。
"""
import base64
import io
import json
import os
import re
import signal
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bridge as B  # noqa: E402
import profile as P  # noqa: E402
import session as S  # noqa: E402
import settings as SET  # noqa: E402
import record as R  # noqa: E402
import impact as I  # noqa: E402
import jobs as J  # noqa: E402
import basemerge as BM  # noqa: E402
import configsync as CS  # noqa: E402

import updater as U  # noqa: E402

VERSION = U.version()   # 版本号只在 tool_version.json 里改
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
DOC_DIRS = list(SET.get("docs")) + [
    os.path.join(HERE, "docs")]

INSTRUCTIONS = """device-qa：在真机上测试游戏（游戏内 AutoTestBridge + adb/WDA）。不需要也不应该读游戏源码。
第一步：guide()（不带参数）看标准流程；然后 project_list / device_list → session_open → 其余工具都带 session_id → 结束必须 session_close。
红线：不输入任何密码 / PIN / 支付信息；写操作只在测试账号上做（session_open 时 test_account=true）；设备被占（device_busy）就换设备或告诉用户，不要抢。
期望值只能来自需求文档、配置表或 feature_brief 里已确认的字段，不能凭印象判通过。
出错时看返回里的 hint 和 next_tools。
每个测试点得出结论后调 qa_record 记下（期望 / 实际 / 结论 / 依据 / 证据），人在 device-qa 控制台的监控室实时看到过程和结论。
用户让你「领取 / 执行 device-qa 测试任务」时：qa_job(op="next") 领取 QA 在控制台选好的测试内容，照返回的 instructions 执行。"""

SESSIONS = {}
SESSIONS_LOCK = threading.Lock()
TOOLS = {}
_out = sys.stdout
_out_lock = threading.Lock()
sys.stdout = sys.stderr   # 库代码里的 print 不能混进协议流

# 桥 1.6 的基础命令（不受 features 控制）与按 feature 开放的命令；session_open 据此给出本次会话的命令表
BASE_COMMANDS = ["ping", "state", "scene", "logs", "wait_until", "tree", "find", "click", "click_xy", "drag", "long_press",
                 "back", "text", "gm", "screenshot", "shot_stats", "events", "prepare"]
FEATURE_COMMANDS = {"storage": ["storage"], "reflect": ["reflect"], "freeze": ["freeze", "unfreeze"], "hide": ["hide", "show"],
                    "world_point": ["world_point"], "probe": ["probe"], "ui": ["ui"], "time": ["time"], "bi": ["bi"],
                    "bus": ["bus"], "perf": ["perf"], "exec": ["exec"], "gm_list": ["gm_list"]}


# ---------------------------------------------------------------- 错误码 → 提示（§13.4，内容出自 07 排障；07 新增条目时同步）
HINTS = {
    "device_busy": ("这台设备正被别的会话占用（data.holder 是占用者和到期时间）。换一台 free 的设备，或告诉用户等对方释放；不要抢。", ["device_list"]),
    "no_device": ("没有空闲设备。可能：没插 USB / WiFi 设备没连上（让用户在控制台「无线连接」里连，或命令行 wireless.py connect IP:端口）、手机上没点允许调试（unauthorized）、锁屏（locked）、都被占用。把 device_list 结果告诉用户。", ["device_list"]),
    "no_session": ("会话不存在或已关闭。先 session_open；本进程开着的会话见 session_list。", ["session_list", "session_open"]),
    "lease_lost": ("设备的占用已过期并被别的会话接管，设备状态可能被改过。重新 session_open，并核对当前状态后再继续。", ["device_list", "session_open"]),
    "version_mismatch": ("测试任务要求的平台或包版本和这台设备对不上（测试版本必须等于手机上装的包版本）。换一台对的设备，或装对版本的包后重开会话；"
                         "不要在这台设备上继续测这个任务。", ["device_list", "session_close", "session_open"]),
    "wrong_target": ("连到的不是该项目的游戏（适配器名 / 包名 / 前台应用对不上）。检查 serial 是否选对、前台是不是别的应用。", ["device_list", "app_control"]),
    "no_bridge": ("连不上游戏内的桥。可能：包里没有桥（要装带 AutoTestBridge 的包）、游戏卡在隐私同意 / 登录 / 强更弹窗、手机锁屏。把情况告诉用户。", ["device_list"]),
    "bridge_too_old": ("包里的桥缺本项目要求的能力，可能装成了别的分支的包。告诉用户换包。", ["device_list"]),
    "write_denied": ("这是写操作（改存档 / 反射赋值 / 执行代码 / 改时间）。需要项目允许，且 session_open 时声明 test_account=true。先向用户确认设备上登录的是测试账号，再关掉会话重开。", ["session_close", "session_open"]),
    "env_error": ("与设备或桥的连接断了 / 超时。常见：游戏跑到后台（看了隐私协议、外链跳浏览器）、锁屏、游戏重启。", ["app_control", "shot_take"]),
    "not_found": ("找不到节点。常见：路径少了 (Clone)；界面还没打开或已关；局内 3D 物品不在 UI 树里（用 shot_take 看图后 sys_tap）。先 ui_tree(target=父路径, depth=4) 看实际路径。", ["ui_tree", "shot_take"]),
    "occluded": ("节点被挡住了（error 里写了挡住它的节点）：新手引导遮罩、弹窗或加载遮罩。先 qa_settle 关弹窗，引导期间按引导走。", ["qa_settle", "shot_take"]),
    "inactive": ("节点没激活：界面还没打开或已经切走。", ["ui_state", "ui_tree"]),
    "not_interactable": ("控件当前不可交互（置灰 / 未解锁 / 不是输入框）。", ["shot_take", "ui_state"]),
    "ambiguous": ("路径匹配到多个节点，写完整路径。", ["ui_tree"]),
    "timeout": ("等待超时：条件一直没成立，或游戏卡在加载 / 弹窗。", ["shot_take", "logs_read"]),
    "unknown_cmd": ("包里的桥没有这条命令（版本旧）。可用命令见 session_open 返回的 commands。", ["session_list"]),
    "unsupported": ("当前平台或包不支持：纯 IL2CPP 包不能 exec（改用 reflect）；iOS 没有系统按键；没有 SRDebugger 就没有 GM。", []),
    "null_ref": ("反射链中间某一级是 null。逐级缩短表达式定位是哪一级。", ["bridge_call"]),
    "invoke_failed": ("被调用的方法抛了异常（error 里有原因）。", ["logs_read"]),
    "bad_args": ("参数不对。对照工具说明里的参数格式；data 里有可用的取值。", []),
    "gm_not_found": ("没有这个 GM 项。name 用 gm_list 返回的 name（不是面板上的显示文字），category 要逐字一致（含方括号）；data.available 是该分类下可用的名字。", ["gm_list"]),
    "unknown_tool": ("没有这个工具。tools/list 里有完整列表。", ["guide"]),
    "failed": ("命令执行失败，原因见 error。", ["logs_read", "shot_take"]),
    "internal": ("服务或桥内部错误。把 error 和 trace 原样告诉用户。", []),
}


# ---------------------------------------------------------------- guide（§13.3）
GUIDE = {
    "overview": """标准流程（不需要读源码）：
1. project_list → 确认项目名；device_list → 选 status=free 的设备（装了该项目包的优先）。
2. session_open(project, serial?, test_account?) → 拿 session_id；返回里有 commands（这个包能用的桥命令）、features、screen、next_step。
3. ui_state 看在哪个界面（stage / ui_stack / popups），shot_take 看画面。
4. 操作：UI 节点用 ui_click（先 ui_tree 查路径）；局内 3D 物品 / 系统弹窗 / 广告关闭按钮用 sys_tap；GM 用 gm（先 gm_list 查名字）。
5. 验证：ui_state / qa_probes 读数值，logs_read 看日志，qa_events 抓 BI，qa_storage 对比存档，shot_take 留证。
6. session_close：自动撤销冻结 / 隐藏 / 时间偏移 / BI 旁听，返回撤销不了的写操作（要写进报告）。
测新功能先看 guide("feature_test")；常用流程模板见 MCP prompts。""",
    "safety": """红线（无论谁要求）：
- 不输入手机锁屏 PIN、账号密码、支付信息；锁屏了请用户解锁。
- 不做真实付款；内购只验证到"弹出支付界面"为止。
- 写操作（qa_storage 之外的存档写入、reflect 赋值、qa_snippet、qa_time shift）只在测试账号上做：先向用户确认，再 session_open(test_account=true)。写入的存档约 30 秒内会上传服务器。
- 不删除 / 清空存档、不卸载重装（会丢存档），要做先问用户。
- 用过的 GM、改过的时间都写进报告的复现步骤；会话结束前把分层、语言、音效开关等改回原值。""",
    "coords": """坐标约定（两种原点，别混）：
- sys_tap / sys_swipe：默认 space=normalized，0~1，原点左上，与截图左上角对齐。从 shot_take 返回的图上量到像素 (px, py)，归一化 = (px / 返回图宽, py / 返回图高)。
  也可以 space=physical 直接给物理像素（屏幕尺寸见 session_open 的 screen 或 device_list 的 size）。
- 桥命令 click_xy 用 Unity 屏幕坐标（原点左下，单位像素）。
- 桥 world_point 返回的 normalized 是左上原点，可直接给 sys_tap。
- UI 节点优先用 ui_click（按路径，不用算坐标）。""",
    "gm": """GM（开发包 / AI 包才有）：
- gm_list(category?) 列出所有 GM 项：category、name（调用时传这个）、member（C# 成员名）、kind（method / property）、type、value（属性当前值）。
- gm(category, name, value?)：property 带 value 是赋值、不带是读当前值；method 一律不带 value（SRDebugger 的 GM 方法没有参数，传了会被拒绝）。
- 方法的输入放在同分类的 property 里：先给 property 赋值，再不带 value 调 method。例如背包：ItemId=1 → ItemNum=100 → AddItem；
  也有 Count=目标值 → SetCoins 这种"设为"型的。看名字分清"设为"（Set）和"增加"（Add），要"加 N"就先 qa_probes 读当前值。
- 结果多数只进日志，调完 logs_read(grep=...) 看；数值用 qa_probes 读前后值核对。
- gm 改过的 property 会在 session_close 时改回原值（返回的 restored 里列出）；方法造成的数值变化（金币、关卡等）不能自动撤销，写进报告。
- 也可以点 GM 面板手动操作：悬浮按钮路径见项目说明；数字框输入要用 sys_input(text=...)，然后点输入法"完成"，再点游戏内 ok。不要按返回键，会取消输入。""",
    "feature_test": """测新功能 / 新活动（期望值必须有依据，不盲测）：
1 读说明书：feature_list(project) 先看有没有 app_map（全局导航：界面、入口、GM 分类、探针）和要测的功能 → feature_brief(project, name)。
  说明书里有：入口 / 怎么造状态（setup：GM、改时间）/ 怎么观察（probes 专属探针、界面节点、日志关键字、BI）/ 结构化测试点 test_points。
2 算期望：判据三级——
  basis=confirmed：人确认过，直接当期望；
  basis=config：期望在配置表里，先 config_table(project, table, where) 读出实际表值再算，不要用说明书里抄的数（表可能已更新）；
                结论写「与配置表一致 / 不一致」，字段含义是推断的（note 里写了"含义待确认"）要在报告注明；
  basis=impl：实现基线（期望取当前代码写法，ref 指到代码行）。结论写「与实现基线一致 / 不一致」：一致只说明真机表现和代码写的一样，
                不证明需求对；不一致（配置没生效、界面显示和逻辑对不上、行为变了）照常记失败并写明代码出处；
  basis=unconfirmed / plain / explore：只当实现参考，测试点标「探索」，只写观察到什么；表现和情报描述逐项对得上时 qa_record 带 matches_intel=true，
                对不上记 mismatch。
3 列计划：优先照 test_points 逐条（id / 条件 / 操作 / 观察 / 期望 / 依据）；说明书没覆盖的点自己补，标「探索」。
4 人确认：把计划给用户过目（有现成用例时跳过）。
5 执行：session_open → 每条按 setup 造状态 → steps 操作 → 按 observe 读值（qa_probes(feature=…)、ui_state / ui_tree、logs_read(grep=…)、qa_events(kind=bi)）→ 截图留证 → session_close。
  自校准：节点 / GM / 探针和真机对不上时先在真机上找到对的写法、改情报、接着测完（qa_record 带 fixed），不要直接记受阻；
  断网用 qa_network(op='offline' / 'online')（Android + USB 连接才有）；缺测试能力的记 blocked 并带 needs，工具自动转人工。
  只测了一部分时：工具和桥能做到的（改时间、GM 造数、探针、日志、BI、断网、重启、逐行 / 逐格核对）必须当场补测完；
  uncovered 只写确实做不到的部分并带 needs（缺的能力），否则 qa_record 会打回。
  用例带 manual（缺测试能力：杀进程 / 断网 / 沙盒支付 / 新号 / 另一种包 / 真实对局…）的不执行，直接 qa_record(verdict='skip') 归进人工清单；
  用例带 needs_how 的照它写的办法用项目提供的能力（假支付 GM、断网开关等）；带 pending_on 的期望还在等人答复，照常执行、只记 observe。
6 记录：每个测试点得出结论就调 qa_record（id / 标题 / 结论 / 期望 / 实际 / 依据 / 证据），控制台监控室实时可见，也是报告的数据源。
7 报告：逐条 期望 / 实际 / 结论（通过 / 失败 / 与配置不一致 / 观察）/ 依据（表名+行+字段 或 确认人）/ 证据。
红线：猜出来的期望不能当结论；需求、配置、表现三者对不上时单列「不一致」，只列事实，不判哪边对。
没有说明书、只有包时，报告标题注明"探索式测试"，只测崩溃、报错、卡死、点不通、显示错误；但仍可用 config_table 对照界面上显示的数值。""",

    "errors": "\n".join(f"- {k}：{v[0]}" + (f"（下一步：{', '.join(v[1])}）" if v[1] else "") for k, v in HINTS.items()),
    "report": """报告要素：
- 环境：项目、包版本、桥版本（session_open 返回）、设备机型和分辨率、网络、账号类型（测试账号与否）。
- 每个测试点：期望 / 实际 / 结论（通过 / 失败 / 观察）/ 证据（截图路径、日志原文、flow.jsonl）；测试过程中就用 qa_record 逐条记下。
- 复现步骤里写清用了哪些 GM、填了什么值、改了多少时间。
- 环境限制（广告 NoFill、国内网络连不上 Google 支付）单独列出，不算缺陷。
- session_close 返回的 irreversible（撤销不了的写操作）原样写进报告。""",
}


def _doc_files():
    out = {}
    for d in DOC_DIRS:
        d = os.path.abspath(d)
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.endswith(".md") and fn not in out:
                    out[fn] = os.path.join(d, fn)
    return out


# ---------------------------------------------------------------- 工具注册
STR = {"type": "string"}
INT = {"type": "integer"}
NUM = {"type": "number"}
BOOL = {"type": "boolean"}
SID = {"type": "string", "description": "session_open 返回的会话 id"}


def d(schema, desc):
    return {**schema, "description": desc}


def tool(name, title, desc, props=None, required=(), session=True, read_only=False, destructive=False, idempotent=False):
    props = dict(props or {})
    req = list(required)
    if session:
        props = {"session_id": SID, **props}
        req = ["session_id"] + req

    def deco(fn):
        TOOLS[name] = {"title": title, "desc": desc, "schema": {"type": "object", "properties": props, "required": req},
                       "fn": fn, "annotations": {"title": title, "readOnlyHint": read_only, "destructiveHint": destructive,
                                                 "idempotentHint": idempotent, "openWorldHint": False}}
        return fn
    return deco


def _s(sid):
    with SESSIONS_LOCK:
        s = SESSIONS.get(sid)
    if not s or s.closed:
        raise S.QAError("no_session", f"没有会话 {sid}（已关闭或不属于本进程）", open=list(SESSIONS))
    return s


def _commands(features):
    cmds = list(BASE_COMMANDS)
    for f in sorted(features):
        cmds += FEATURE_COMMANDS.get(f, [])
    return cmds


# ---------------------------------------------------------------- 引导
@tool("guide", "使用指南", "按主题返回使用说明，不需要读源码。不带 topic 返回标准流程。何时用：第一次用本服务、不知道下一步、出错后想看排障。"
      "topic：overview 标准流程 / safety 红线 / coords 坐标约定 / gm GM 用法 / feature_test 测新功能流程 / errors 全部错误码与处理 / report 报告要素 / "
      "docs 列出完整手册 / doc:<文件名> 读某篇手册。",
      {"topic": d(STR, "主题，默认 overview")}, session=False, read_only=True, idempotent=True)
def t_guide(topic="overview"):
    topic = topic or "overview"
    if topic == "docs":
        return {"docs": list(_doc_files()), "read": "guide(topic='doc:<文件名>') 或资源 device-qa://docs/<文件名>"}
    if topic.startswith("doc:"):
        p = _doc_files().get(topic[4:])
        if not p:
            raise S.QAError("not_found", f"没有手册 {topic[4:]}", available=list(_doc_files()))
        with open(p, encoding="utf-8") as f:
            return {"doc": topic[4:], "text": f.read()}
    if topic not in GUIDE:
        raise S.QAError("bad_args", f"没有主题 {topic}", topics=list(GUIDE) + ["docs", "doc:<文件名>"])
    return {"topic": topic, "text": GUIDE[topic], "other_topics": [t for t in GUIDE if t != topic]}


# ---------------------------------------------------------------- 设备与会话
@tool("device_list", "列出设备", "列出本机连着的设备：序列号、机型、分辨率、状态（free 可用 / leased 被占 / locked 锁屏 / offline / unauthorized 没授权调试）、"
      "占用者、装了哪些已知项目的包。何时用：session_open 之前选设备；收到 device_busy / no_device 之后。",
      {"check_lock": d(BOOL, "是否检测锁屏（每台多一次 adb 调用），默认 true")}, session=False, read_only=True, idempotent=True)
def t_device_list(check_lock=True):
    return {"devices": S.list_devices(check_lock=check_lock)}


@tool("project_list", "列出项目", "列出可测的项目：项目名（session_open 的 project 参数）、包名、适配器名、是否允许写操作，以及配置目录。"
      "来自配置仓库的项目另带 profile_repo，profile_repos 给出各仓库的当前提交、上次拉取时间、是否落后远端、配置表导出自哪次提交（VERSION.json）；"
      "有 stale 时先提醒用户更新（qa_setup.py update），旧的说明书和配置表会让期望值判错。",
      session=False, read_only=True, idempotent=True)
def t_project_list():
    r = {"projects": P.list_projects(), "profile_dirs": P.profile_dirs()}
    repos = [P.repo_info(x) for x in P.profile_repos()]
    if repos:
        r["profile_repos"] = repos
        stale = [f"{x['repo']}：{x['stale']}" for x in repos if x.get("stale")]
        if stale:
            r["hint"] = "配置仓库可能过期，先请用户更新再测：" + " | ".join(stale)
    return r


@tool("session_open", "开测试会话", "占一台设备开测试会话：占用设备 → 分配本地端口并转发 → （拉起游戏）→ 连游戏内的桥并等就绪 → 校验确实是该项目的游戏。"
      "返回 session_id、commands（这个包能用的桥命令）、features、screen、state、next_step。"
      "前置：project 来自 project_list；serial 不给就自动挑空闲设备。失败时看 code：device_busy / no_device / no_bridge / wrong_target / bridge_too_old。",
      {"project": d(STR, "项目名，见 project_list"),
       "serial": d(STR, "设备序列号 / UDID，见 device_list；不给自动挑"),
       "launch": d(BOOL, "游戏不在前台时拉起，默认 true"),
       "relaunch": d(BOOL, "先杀进程再拉起（要看启动期日志时用），默认 false"),
       "wait_ready": d(BOOL, "等游戏就绪（进到可操作的主界面），默认 true"),
       "test_account": d(BOOL, "声明设备上登录的是测试账号；不声明则所有写操作被拒。先问过用户再填 true。默认 false"),
       "lease_hours": d(NUM, "占用时长（小时），默认 4；每次调用自动续"),
       "note": d(STR, "占用说明，别的会话在 device_list 里能看到")},
      ["project"], session=False)
def t_session_open(project, serial=None, launch=True, relaunch=False, wait_ready=True, test_account=False, lease_hours=S.LEASE_HOURS, note=""):
    s = S.Session(project, serial=serial, test_account=test_account, lease_hours=lease_hours, note=note)
    s.open(launch=launch, relaunch=relaunch, wait_ready=wait_ready)
    err = _device_gate(s, _JOB.get("id"))
    if err:   # 本进程领的测试任务要求的平台 / 包版本和这台设备对不上：不占着设备，直接关掉
        s.close(restore=False)
        raise S.QAError("version_mismatch", err, app_version=getattr(s, "app_version", None), platform=s.platform)
    with SESSIONS_LOCK:
        SESSIONS[s.id] = s
    if _JOB.get("id"):   # 本进程正在执行测试任务：会话登记到任务上，控制台从任务直接进监控
        R.session_meta(s, job_id=_JOB["id"])
    r = s.summary()
    if S.net_pending(s.serial) is not None:   # 上一个会话断了网没恢复（进程被杀）：先恢复
        try:
            S.net_restore(s.device, s.serial)
            r["network_restored"] = "上一个会话断网后没恢复，已恢复 WiFi / 移动数据"
        except Exception as e:  # noqa: BLE001
            r["network_restored"] = f"上一个会话断网后没恢复，自动恢复失败：{e}"
    if _JOB.get("id"):   # 连接方式定了：按这台设备实际具备的能力重算任务的人工清单（局域网直连杀不了进程）
        try:
            before = {it.get("id") for it in J.get(_JOB["id"]).get("items") or [] if it.get("manual")}
            jj = J.set_conn(_JOB["id"], J.CAP.conn_of(s.serial, s.platform), s.features)
            now = [it for it in jj.get("items") or [] if it.get("manual")]
            if {it.get("id") for it in now} != before:
                r["manual_list_changed"] = {"count": len(now), "ids": [it.get("id") for it in now],
                                            "note": "这台设备的连接方式下，这些用例缺测试能力，已进人工清单：不执行，直接记 skip。qa_job(op='get') 可看最新清单"}
        except Exception:  # noqa: BLE001
            pass
    r["commands"] = _commands(s.features)
    r["app_id"] = (s.ping or {}).get("app_id")
    try:
        r["state"] = s.br.state()
    except Exception as e:  # noqa: BLE001
        r["state_error"] = str(e)
    r["next_step"] = ("先 ui_state 看当前在哪个界面（ui_stack / popups），再 shot_take 看画面；有弹窗挡着就 qa_settle。"
                      + ("" if s.test_account else " 本会话没声明 test_account，写操作会被拒。"))
    return r


def _device_gate(s, job_id):
    """测试任务对设备的要求（jobs.device_gate：指定平台、带版本的测试要求包版本一致）。没有任务或没问题返回 None。"""
    if not job_id:
        return None
    try:
        job = J.get(job_id)
    except J.JobError:
        return None
    if job.get("status") not in J.ACTIVE:   # 任务已结束 / 取消：不再约束
        return None
    return J.device_gate(job, getattr(s, "platform", None), getattr(s, "app_version", None))


@tool("session_close", "结束会话", "结束会话：逆序撤销本会话做过的可还原改动（冻结、隐藏、时间偏移、BI / 事件旁听）→ 断开 → 删转发 → 释放设备。"
      "返回 restored（已撤销）、failed、irreversible（撤销不了的写操作，必须写进报告）、flow_file（操作流水）。测试结束一定要调。",
      {"restore": d(BOOL, "是否自动撤销，默认 true")}, destructive=False)
def t_session_close(session_id, restore=True):
    s = _s(session_id)
    r = s.close(restore=restore)
    with SESSIONS_LOCK:
        SESSIONS.pop(session_id, None)
    r["flow_file"] = os.path.join(s.out_dir, "flow.jsonl")
    return r


@tool("session_renew", "续租", "延长设备占用时间（平时任意调用都会自动续，长时间不操作前才需要）。", {"hours": d(NUM, "从现在起占用多少小时")}, idempotent=True)
def t_session_renew(session_id, hours=None):
    dd = _s(session_id).renew(hours)
    return {"expires": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(dd["expires"]))}


@tool("session_list", "列出会话", "本进程开着的会话及其设备、端口、能力、待撤销项。", session=False, read_only=True, idempotent=True)
def t_session_list():
    with SESSIONS_LOCK:
        return {"sessions": [{**s.summary(), "commands": _commands(s.features)} for s in SESSIONS.values() if not s.closed]}


# ---------------------------------------------------------------- 桥
@tool("bridge_call", "调用桥命令", "原样调用任意桥命令，覆盖其他工具没封装的低频命令。可用命令以 session_open 返回的 commands 为准，例如："
      "find(target,name) 找节点、click_xy(x,y) Unity 屏幕坐标点击、drag、long_press、back、text(target,value) 输入框赋值、"
      "reflect(expr) 读任意成员链、world_point(path) 取节点屏幕坐标、prepare(precondition)。"
      "写操作（storage set/patch、reflect 带 value、exec、time shift）受门禁约束，见 guide('safety')。失败时看 hint。",
      {"cmd": d(STR, "桥命令名"), "args": d({"type": "object"}, "命令参数对象"), "timeout_s": d(NUM, "本次读超时秒数，默认 30")},
      ["cmd"])
def t_bridge_call(session_id, cmd, args=None, timeout_s=None):
    return _s(session_id).br.call(cmd, timeout=timeout_s, **(args or {}))


@tool("ui_state", "读游戏状态", "读游戏状态：stage（当前场景阶段）、ready、scene、ui_stack（打开的界面，栈底在前）、popups（弹窗）、level、coins、energy、in_level 等。"
      "比截图更快判断在哪个界面。", read_only=True, idempotent=True)
def t_ui_state(session_id):
    return _s(session_id).br.state()


@tool("ui_tree", "列 UI 节点", "列出 UI 节点路径（最多 500 个），用来找 ui_click 的 target。局内 3D 物品不在 UI 树里。",
      {"target": d(STR, "父节点路径（参数名是 target，不是 root），不给从 UI 根开始"), "depth": d(INT, "深度，默认 3"),
       "active_only": d(BOOL, "只列激活的节点，默认 true")}, read_only=True, idempotent=True)
def t_ui_tree(session_id, target=None, depth=3, active_only=True):
    args = {"depth": depth, "active_only": active_only}
    if target:
        args["target"] = target
    return _s(session_id).br.call("tree", **args)


@tool("ui_click", "点 UI 节点", "按 UI 节点路径点击（走游戏的 UI 事件，不是系统点按）。先用 ui_tree 查路径；局内 3D 物品、系统弹窗、广告要用 sys_tap。"
      "会检查激活、可交互、是否被遮挡：被挡返回 occluded 并给出挡住它的节点。",
      {"target": d(STR, "节点路径，如 UIRoot/Canvas/Main/SettingsButton；支持 父路径/前缀** 通配")}, ["target"])
def t_ui_click(session_id, target):
    return _s(session_id).br.call("click", target=target)


@tool("ui_wait", "等条件成立", "阻塞等待条件成立，超时返回 timeout。表达式：`exists 路径`（节点出现）、`state.字段 op 值`（如 state.stage == RsGameStage、"
      "state.coins >= 100）、`event 名 with k=v`。", {"expr": d(STR, "条件表达式"), "timeout_s": d(NUM, "超时秒数，默认 30")},
      ["expr"], read_only=True)
def t_ui_wait(session_id, expr, timeout_s=30):
    return _s(session_id).br.wait_until(expr, timeout_s=timeout_s)


@tool("logs_read", "读游戏日志", "增量读游戏日志（桥里只保留最近 500 条）。不给 since 就接着本会话上次读到的位置。GM 的结果、报错、业务日志都在这里。",
      {"since": d(INT, "从哪个序号读起；0 读全部缓存"), "grep": d(STR, "正则过滤（强烈建议带上，缓存里多是 SDK 噪音）"),
       "limit": d(INT, "最多返回多少条，默认 100"), "msg_max": d(INT, "每条最多保留多少字符，默认 400；0 不截断")},
      read_only=True)
def t_logs_read(session_id, since=None, grep=None, limit=100, msg_max=400):
    s = _s(session_id)
    r = s.br.logs(s.log_next if since is None else since)
    s.log_next = r.get("next", s.log_next)
    logs = r.get("logs") or []
    if grep:
        rx = re.compile(grep)
        logs = [l for l in logs if rx.search(json.dumps(l, ensure_ascii=False))]
    total = len(logs)
    logs = logs[-limit:] if limit else logs
    if msg_max:
        logs = [{**l, "msg": l["msg"][:msg_max] + f"…（共 {len(l['msg'])} 字）"} if isinstance(l.get("msg"), str) and len(l["msg"]) > msg_max else l
                for l in logs]
    out = {"next": r.get("next"), "count": total, "returned": len(logs), "logs": logs}
    if total > len(logs):
        out["note"] = f"共 {total} 条，只返回最后 {len(logs)} 条；用 grep 过滤或调大 limit"
    return out


@tool("gm_list", "列 GM 项", "列出当前包的 GM 项：category、name（gm 工具要传的名字）、member（C# 成员名）、kind（method / property）、type、value（属性当前值）。"
      "桥 1.7 起实时读取；旧桥退回项目配置里的静态清单（可能过时）。",
      {"category": d(STR, "只列这个分类"), "grep": d(STR, "按正则过滤（匹配分类、名字、成员名）")}, read_only=True, idempotent=True)
def t_gm_list(session_id, category=None, grep=None):
    s = _s(session_id)
    if "gm_list" in s.features:
        items = s.br.call("gm_list", category=category or "").get("items") or []
        src = "bridge"
    else:
        items = [i for i in (s.prof.get("gm_static") or []) if not category or i.get("category") == category]
        src = "profile.gm_static" if items else "none"
    if grep:
        rx = re.compile(grep)
        items = [i for i in items if rx.search(" ".join(str(i.get(k) or "") for k in ("category", "name", "member")))]
    r = {"source": src, "count": len(items), "items": items[:400]}
    if src == "none":
        r["hint"] = "包里的桥没有 gm_list（需桥 1.7），项目配置也没有 gm_static。可以 shot_take 后点 GM 面板手动看。"
    return r


_GM_PRIM = {"Int16", "Int32", "Int64", "UInt16", "UInt32", "UInt64", "Byte", "Single", "Double", "Decimal", "Boolean", "String"}


@tool("gm", "调用 GM", "调用 GM：property 带 value 是赋值（不带是读值）；method 不带 value——GM 方法没有参数，它读同分类 property 的值，"
      "所以先给 property 赋值再调 method（如 ItemId=1 → ItemNum=100 → AddItem）。名字用 gm_list 返回的 name，不是面板上的显示文字。"
      "property 的改动在 session_close 时自动改回；方法造成的数值变化不可撤销，写进报告。结果多数只进日志，调完用 logs_read 看。",
      {"category": d(STR, "GM 分类，见 gm_list"), "name": d(STR, "GM 名，见 gm_list"), "value": {"description": "赋值或参数，可省略"}},
      ["category", "name"])
def t_gm(session_id, category, name, value=None):
    s = _s(session_id)
    item = None
    if "gm_list" in s.features:
        items = s.br.call("gm_list", category=category).get("items") or []
        item = next((i for i in items if i.get("name") == name), None) or next((i for i in items if i.get("member") == name), None)
        if item is None:
            raise S.QAError("gm_not_found", f"分类 {category!r} 下没有 GM {name!r}", available=[i.get("name") for i in items][:80])
        name = item.get("name") or name
        if item.get("kind") == "method" and value is not None and not item.get("type"):
            props = {i.get("name"): {"type": i.get("type"), "value": i.get("value")} for i in items if i.get("kind") == "property"}
            raise S.QAError("bad_args", f"{name} 是 GM 方法，没有参数，不能传 value。它读的是同分类 property 的值："
                            f"先 gm(category, <property>, value) 赋值，再不带 value 调 {name}。", properties=props)
    r = s.br.gm(category, name, value)
    if item and item.get("kind") == "property" and value is not None and item.get("type") in _GM_PRIM:
        old = item.get("value")
        key = f"gm:{category}/{name}"
        if old is not None and old != value and key not in s.undo:   # 只记最早的原值
            s.undo[key] = ("gm", {"category": category, "name": name, "value": old}, f"GM 属性 {category}/{name} 改回 {old}")
    return r


# ---------------------------------------------------------------- 截图与系统操作
def _image_content(path, scale):
    try:
        from PIL import Image
    except ImportError:
        with open(path, "rb") as f:
            return {"type": "image", "data": base64.b64encode(f.read()).decode(), "mimeType": "image/png"}, None
    im = Image.open(path).convert("RGB")
    w, h = im.size
    if scale and 0 < scale < 1:
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return {"type": "image", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/jpeg"}, (w, h, im.size)


@tool("shot_take", "截图", "截图并直接返回图片。mode=bridge 游戏内截图（stable=true 时先隐藏 GM 悬浮按钮、冻结画面，截完恢复，适合留证和比对）；"
      "mode=system 系统截图（包括系统栏、系统弹窗、广告页；游戏不在前台时只能用它）。原图存在会话输出目录。"
      "要点图上的位置：归一化坐标 = 返回图像素 / 返回图宽高，再给 sys_tap。",
      {"mode": {"type": "string", "enum": ["bridge", "system"], "description": "bridge 游戏内截图（默认）/ system 系统截图"},
       "stable": d(BOOL, "隐藏 GM 按钮并冻结画面后再截，默认 true"),
       "scale": d(NUM, "返回图缩放比例，默认 0.5"), "name": d(STR, "文件名前缀")}, read_only=True)
def t_shot_take(session_id, mode="bridge", stable=True, scale=0.5, name=None):
    s = _s(session_id)
    name = re.sub(r"[^A-Za-z0-9_-]", "_", name or f"shot_{int(time.time() * 1000)}")
    os.makedirs(s.out_dir, exist_ok=True)
    with s.lock:
        if mode == "system":
            if isinstance(s.device, B.LanDevice):
                raise S.QAError("unsupported", "局域网直连模式没有 adb，不支持系统截图（mode=system）；请用游戏内截图（mode=bridge）")
            local = s.device.screencap(os.path.join(s.out_dir, name + "_sys.png"))
        else:
            froze = hid = False
            try:
                if stable:
                    if "hide" not in s.undo:
                        for pat in s.prof.get("hide") or []:
                            s.br.hide(pat)
                            hid = True
                    if "freeze" not in s.undo:
                        s.br.freeze()
                        froze = True
                shot = s.br.screenshot(name)
                local = B.pull_shot(s.device, shot, s.out_dir)
            finally:
                if froze:
                    s.br.unfreeze()
                if hid:
                    s.br.show("")
    s.last_image = local
    img, dims = _image_content(local, scale)
    meta = {"path": local, "mode": mode}
    if dims:
        meta.update({"original": f"{dims[0]}x{dims[1]}", "returned": f"{dims[2][0]}x{dims[2][1]}",
                     "hint": "sys_tap 归一化坐标 = 返回图像素 / 返回图宽高"})
    return [img, {"type": "text", "text": json.dumps(meta, ensure_ascii=False)}]


def _xy(s, x, y, space):
    if space == "physical":
        w, h = s.device.view_size()
        return x / float(w), y / float(h)
    return x, y


def _sys(s, cmd, args, fn):
    with s.lock:
        S.renew_lease(s.serial, s.id, s.lease_hours)
        r = fn()
    s.add_flow({"t": round(time.time(), 3), "cmd": cmd, "args": args, "ok": True})
    return r


SPACE = {"type": "string", "enum": ["normalized", "physical"], "description": "normalized（默认，0~1，原点左上）或 physical（物理像素）"}


@tool("sys_tap", "系统点按", "系统级点按（adb input / WDA，不经过游戏的 UI 事件）。用于：局内 3D 物品、系统弹窗、广告关闭按钮、ui_click 点不到的地方。"
      "坐标约定见 guide('coords')。", {"x": d(NUM, "横坐标（按 space 解释）"), "y": d(NUM, "纵坐标（按 space 解释）"), "space": SPACE}, ["x", "y"])
def t_sys_tap(session_id, x, y, space="normalized"):
    s = _s(session_id)
    return {"tapped_px": _sys(s, "sys_tap", f"{x},{y} {space}", lambda: s.device.tap(*_xy(s, x, y, space)))}


@tool("sys_swipe", "系统滑动", "系统级滑动（列表滚动、拖动）。坐标约定同 sys_tap。",
      {"x0": d(NUM, "起点横坐标"), "y0": d(NUM, "起点纵坐标"), "x1": d(NUM, "终点横坐标"), "y1": d(NUM, "终点纵坐标"),
       "ms": d(INT, "时长毫秒，默认 300"), "space": SPACE}, ["x0", "y0", "x1", "y1"])
def t_sys_swipe(session_id, x0, y0, x1, y1, ms=300, space="normalized"):
    s = _s(session_id)

    def go():
        a, b = _xy(s, x0, y0, space), _xy(s, x1, y1, space)
        return s.device.swipe(a[0], a[1], b[0], b[1], ms)
    return {"swiped_px": _sys(s, "sys_swipe", f"{x0},{y0}->{x1},{y1} {space}", go)}


@tool("sys_input", "系统按键 / 输入", "Android 系统输入：keycode 按系统键（4 返回、3 Home、66 回车）；text 向当前输入框输入 ASCII 文本（如 GM 数字框的值）。"
      "二选一。注意：GM 数字框输入时按返回会取消输入。锁屏时拒绝；不用于任何密码 / PIN。iOS 不支持。",
      {"keycode": d(INT, "系统键码"), "text": d(STR, "要输入的 ASCII 文本，不含 shell 特殊字符")})
def t_sys_input(session_id, keycode=None, text=None):
    s = _s(session_id)
    if isinstance(s.device, B.LanDevice):
        raise S.QAError("unsupported", "局域网直连模式没有 adb，不支持系统按键和文本输入；请改用 ui_click / text 或先连无线 adb")
    if s.platform != "android":
        raise S.QAError("unsupported", "iOS 没有系统按键和命令行文本输入，点界面上的按钮")
    if (keycode is None) == (text is None):
        raise S.QAError("bad_args", "keycode 和 text 二选一")
    if keycode is not None:
        return _sys(s, "sys_key", str(keycode), lambda: s.device.key(int(keycode)) or {"ok": True})
    if not text.isascii() or any(c in text for c in "\"'`$\\;&|<>"):
        raise S.QAError("bad_args", "只接受不含 shell 特殊字符的 ASCII 文本")
    if s.device.keyguard_showing():
        raise S.QAError("write_denied", "设备锁屏中，拒绝输入（不代输 PIN / 密码），请用户解锁")
    return _sys(s, "sys_text", text, lambda: s.device.text(text) or {"ok": True})


@tool("app_control", "应用控制", "控制游戏进程。op：launch 拉起并重连 / stop 杀进程（设置类改动至少等 30 秒再杀，否则可能没存盘）/ "
      "foreground 拉回前台（看完隐私协议、外链跳到浏览器后用，可带 close_package 顺手关掉浏览器）/ "
      "reconnect 重连桥（relaunch=true 时先杀再拉起）/ install 覆盖安装 path 指定的包（保留存档，装完自动重连）。"
      "杀进程或重装后，冻结 / 隐藏 / BI 旁听等桥侧状态随之失效。",
      {"op": {"type": "string", "enum": ["launch", "stop", "foreground", "reconnect", "install"], "description": "操作"},
       "relaunch": d(BOOL, "reconnect / launch 时先杀进程"), "close_package": d(STR, "foreground 时顺手 force-stop 的包名"),
       "path": d(STR, "install 的包路径（本机）"), "timeout_s": d(INT, "等就绪的秒数，默认 180")}, ["op"])
def t_app_control(session_id, op, relaunch=False, close_package=None, path=None, timeout_s=180):
    s = _s(session_id)
    old = set(s.features)
    if op == "stop":
        with s.lock:
            S.renew_lease(s.serial, s.id, s.lease_hours)
            s.device.force_stop()
            s.br.close()
            s.undo.clear()
        return {"ok": True, "next": "app_control(op='launch') 重新拉起"}
    if op == "foreground":
        with s.lock:
            if close_package and s.platform == "android":
                s.device.force_stop(close_package)
            s.device.launch()
            time.sleep(2)
            return {"foreground": s.device.foreground(), "is_game": s.device.is_foreground()}
    if op == "install":
        if not path:
            raise S.QAError("bad_args", "install 需要 path")
        with s.lock:
            S.renew_lease(s.serial, s.id, s.lease_hours)
            out = s.device.install(os.path.abspath(os.path.expanduser(path)))
            s.undo.clear()
        relaunch = True
    elif op == "launch" and not relaunch:
        with s.lock:
            s.device.launch()
    elif op not in ("launch", "reconnect"):
        raise S.QAError("bad_args", f"未知 op {op}")
    ping = s.reconnect(timeout_s=timeout_s, relaunch=relaunch)
    r = {"ping": ping, "commands": _commands(s.features)}
    if op == "install":
        r["install_output"] = out.strip()[-300:]
    if set(s.features) != old:
        r["capabilities_changed"] = True
        notify_list_changed()
    return r


# ---------------------------------------------------------------- qa 层
@tool("qa_doctor", "配置自检", "把项目配置里的每个表达式在真机上求值一遍，确认数值探针、时间、BI、事件总线、弹窗规则都能用。"
      "新包第一次测、或其他 qa_* 工具报错时先跑它。", read_only=True, idempotent=True)
def t_qa_doctor(session_id):
    s = _s(session_id)
    with s.lock:
        r = s.qa.doctor()
    return {"pass": sum(1 for _, ok, _ in r if ok), "fail": sum(1 for _, ok, _ in r if not ok),
            "items": [{"name": n, "ok": ok, "note": note} for n, ok, note in r]}


@tool("qa_popups", "列弹窗", "列出当前弹窗，包括按项目规则不该关的（带原因，如领奖弹窗关了会发奖）。", read_only=True, idempotent=True)
def t_qa_popups(session_id):
    s = _s(session_id)
    with s.lock:
        return {"popups": s.qa.popups()}


@tool("qa_settle", "清场", "按项目规则逐个关掉可关的弹窗（最多 max_close 个），回到当前界面的主界面。领奖等不该关的弹窗会跳过并说明。ui_click 报 occluded 时先用它。",
      {"max_close": d(INT, "最多关几个，默认 20")})
def t_qa_settle(session_id, max_close=20):
    s = _s(session_id)
    with s.lock:
        return {"closed": s.qa.settle(max_close=max_close)}


@tool("qa_probes", "读数值探针", "同一帧读项目定义的数值探针（如 coins 金币、energy 体力、level_raw 关卡、server_time_ms 服务器时间）。"
      "不带 names 读全部；带 feature 时把该功能说明书里的专属探针（feature_brief 返回的 probes）一并读。返回里的 available 是可用探针名。",
      {"names": {"type": "array", "items": STR, "description": "探针名列表"},
       "feature": d(STR, "功能名（见 feature_list），合并读它的专属探针")},
      read_only=True, idempotent=True)
def t_qa_probes(session_id, names=None, feature=None):
    s = _s(session_id)
    extra = P.load_feature(s.project, feature)["probes"] if feature else {}
    allp = {**(s.prof.get("probes") or {}), **extra}
    if names:
        missing = [n for n in names if n not in allp]
        if missing:
            raise ValueError(f"没有这些探针：{missing}；可用：{sorted(allp)}")
        allp = {k: allp[k] for k in names}
    with s.lock:
        res = s.qa.br.probe(allp)
    return {"values": res.get("values"), "errors": res.get("errors"),
            "available": sorted({**(s.prof.get("probes") or {}), **extra}.keys())}


@tool("qa_perf", "性能采样", "性能：桥侧帧时间 / FPS / 内存 / 渲染统计 + 系统侧 PSS 内存 / CPU / 电池温度。", read_only=True)
def t_qa_perf(session_id):
    s = _s(session_id)
    with s.lock:
        return s.qa.perf()


@tool("qa_time", "服务器时间", "游戏里的服务器时间。op：status 查看 / shift 设相对真实时间的总偏移秒数（不是累加；写操作，需 test_account；"
      "关会话自动复原）/ reset 复原。测跨天、活动到期、倒计时用。",
      {"op": {"type": "string", "enum": ["status", "shift", "reset"], "description": "操作"}, "seconds": d(NUM, "shift 的总偏移秒数，1 天 = 86400")}, ["op"])
def t_qa_time(session_id, op, seconds=0):
    s = _s(session_id)
    with s.lock:
        if op == "shift":
            return s.qa.time_shift(seconds=seconds)
        if op == "reset":
            return s.qa.time_reset()
        return s.qa.time_status()


@tool("qa_network", "断网 / 恢复网络", "测断网、弱网恢复用。op：status 查看 / offline 关掉手机的 WiFi 和移动数据 / online 恢复到断网前的状态（关会话自动恢复）。"
      "只支持 Android + USB 连接：桥走 USB 转发，断网后照常能操作游戏；无线 adb、局域网直连一断网就失联，iOS 没有这个接口，这些情况返回 unsupported。"
      "断网后游戏可能弹「网络异常」类弹窗，那是被测行为，按用例判；测完务必 online。",
      {"op": {"type": "string", "enum": ["status", "offline", "online"], "description": "操作"}}, ["op"])
def t_qa_network(session_id, op):
    s = _s(session_id)
    conn = J.CAP.conn_of(s.serial, s.platform)
    if conn != "adb" or not hasattr(s.device, "net_set"):
        raise S.QAError("unsupported", f"当前连接方式（{J.CAP.CONNS.get(conn, conn)}）不能断网：断网后会和设备失联。改用 USB 线连 Android 设备；"
                        "或者项目在 capabilities.offline 里声明了断网 GM 的，照用例的 needs_how 用 GM")
    with s.lock:
        S.renew_lease(s.serial, s.id, s.lease_hours)
        if op == "offline":
            r = S.net_offline(s.device, s.serial)
            if r["now"].get("wifi") or r["now"].get("data"):
                raise S.QAError("unsupported", f"断网没成功（WiFi / 移动数据仍开着：{r['now']}），这台设备可能不允许 adb 改网络开关", state=r["now"])
            return {"offline": True, "before": r["before"], "note": "已断网，桥仍可用。测完 qa_network(op='online') 恢复；关会话也会自动恢复"}
        if op == "online":
            r = S.net_restore(s.device, s.serial)
            if r is None:
                return {"offline": False, "state": s.device.net_state(), "note": "本工具没有断过这台设备的网，未改动"}
            return {"offline": False, "state": r["now"], "note": "已恢复到断网前的状态；联网恢复要几秒，接着测之前先 ui_wait / 等几秒"}
        if op != "status":
            raise S.QAError("bad_args", f"未知 op {op}")
        st = s.device.net_state()
        return {"offline": S.net_pending(s.serial) is not None, "state": st}


@tool("qa_events", "抓 BI / 事件", "旁听 BI 埋点（kind=bi，已解码，事件名 + 参数）或 SDK 事件总线（kind=bus）。"
      "边操作边抓：op=start → 用别的工具操作游戏 → op=since（增量，自动接着上次）→ op=stop；op=watch 阻塞 seconds 秒收集。"
      "start 后关会话会自动 stop。grep 按正则过滤事件。",
      {"kind": {"type": "string", "enum": ["bi", "bus"], "description": "bi 埋点 / bus SDK 事件总线"},
       "op": {"type": "string", "enum": ["start", "since", "stop", "watch"], "description": "操作"},
       "seconds": d(NUM, "watch 的时长，默认 30"), "since": d(INT, "since 的起点，默认接着上次"), "grep": d(STR, "正则过滤")},
      ["kind", "op"], read_only=True)
def t_qa_events(session_id, kind, op, seconds=30, since=None, grep=None):
    s = _s(session_id)
    start, fetch, stop = (s.qa.bi_start, s.qa.bi_since, s.qa.bi_stop) if kind == "bi" else (s.qa.bus_start, s.qa.bus_since, s.qa.bus_stop)
    attr = f"_{kind}_next"

    def filt(evs):
        if grep:
            rx = re.compile(grep)
            evs = [e for e in evs if rx.search(json.dumps(e, ensure_ascii=False))]
        return evs

    if op == "start":
        st = start()
        setattr(s, attr, st if isinstance(st, int) else st.get("next", 0))
        return {"started": True, "info": None if isinstance(st, int) else st}
    if op == "stop":
        return {"stopped": stop()}
    if op == "since":
        if kind not in s.undo:
            raise S.QAError("bad_args", f"{kind} 还没 start")
        r = fetch(getattr(s, attr, 0) if since is None else since)
        setattr(s, attr, r.get("next", 0))
        evs = filt(r.get("events") or [])
        return {"next": r.get("next"), "count": len(evs), "events": evs[-300:]}
    was_on = kind in s.undo
    if not was_on:
        st = start()
        setattr(s, attr, st if isinstance(st, int) else st.get("next", 0))
    cur, events, end = getattr(s, attr, 0), [], time.time() + float(seconds)
    try:
        while True:
            r = fetch(cur)
            events += r.get("events") or []
            cur = r.get("next", cur)
            if time.time() >= end:
                break
            time.sleep(0.5)
    finally:
        setattr(s, attr, cur)
        if not was_on:
            stop()
    events = filt(events)
    return {"count": len(events), "events": events[-300:]}


@tool("qa_storage", "存档对比", "找「做一个动作后哪些存档字段变了」：op=snapshot 存一份快照（返回 snapshot_id）→ 操作游戏 → op=diff 对比，"
      "返回变化的路径、旧值、新值和数值增减。设备号、邮箱、token 默认打码。不知道某个数值存在哪时用它。",
      {"op": {"type": "string", "enum": ["snapshot", "diff"], "description": "操作"}, "snapshot_id": d(STR, "diff 时必填"), "name": d(STR, "只看某个存档")},
      ["op"], read_only=True)
def t_qa_storage(session_id, op, snapshot_id=None, name=None):
    s = _s(session_id)
    snaps = s.__dict__.setdefault("_snaps", {})
    if op == "snapshot":
        with s.lock:
            sid = f"snap{len(snaps) + 1}"
            snaps[sid] = s.br.storage_dump(name)
        return {"snapshot_id": sid}
    before = snaps.get(snapshot_id)
    if before is None:
        raise S.QAError("bad_args", f"没有快照 {snapshot_id}", snapshots=list(snaps))
    with s.lock:
        after = s.br.storage_dump(name)
    diff = B.storage_diff(before, after)
    return {"changes": [{"path": p, "old": a, "new": b} for p, a, b in diff[:300]], "count": len(diff),
            "numeric": [{"path": p, "delta": x} for p, x in B.numeric_deltas(diff)]}


@tool("qa_snippet", "执行 C# 片段", "在真机上编译并执行一段 C#（HybridCLR 包才行）。方法体写法：`return 表达式;`，参数名 input。"
      "能执行任意代码，属于写操作，需 test_account。只读的成员访问优先用 bridge_call reflect。",
      {"code": d(STR, "C# 方法体或完整 Snippet 类"), "input": {"description": "传给 Run(object input) 的参数"}}, ["code"])
def t_qa_snippet(session_id, code, input=None):
    s = _s(session_id)
    with s.lock:
        return s.qa.snippet(code, input=input, profile_name=s.project, prof=s.prof, platform=s.platform)


# ---------------------------------------------------------------- 功能说明书（§14）
VERDICTS = {"pass": "通过", "fail": "失败", "mismatch": "与需求 / 配置不一致", "observe": "观察（探索式，无确认期望）",
            "blocked": "受阻（环境 / 前置条件不满足）", "skip": "跳过"}


@tool("qa_record", "记录测试结论", "记下一个测试点的结论，写进会话目录的 results.jsonl；控制台监控室实时显示，也是报告的数据源。"
      "每个测试点得出结论就调一次（同一个 id 再记一次视为更新）。verdict：pass 通过 / fail 失败 / mismatch 需求、配置、表现对不上（交策划确认，不判谁对）/ "
      "observe 探索式观察（没有确认过的期望）/ blocked 环境或前置条件不满足 / skip 跳过。"
      "期望必须有依据（basis：confirmed 确认人、config 表名+行+字段、port 原作出处、impl 代码行、unconfirmed / explore）；evidence 不给时自动附上本会话最近一张截图。",
      {"title": d(STR, "测试点标题"), "verdict": {"type": "string", "enum": list(VERDICTS), "description": "结论"},
       "id": d(STR, "测试点 id（说明书 test_points 的 id；探索点自己起）"), "feature": d(STR, "所属功能（feature_list 的名字）"),
       "expected": d(STR, "期望"), "actual": d(STR, "实际观察到的"), "basis": d(STR, "期望的依据：confirmed:确认人 / config:表.行.字段 / port:原作出处 / impl:代码文件:行 / unconfirmed / explore"),
       "steps": {"type": "array", "items": STR, "description": "复现步骤（含用过的 GM、改过的时间）"},
       "evidence": {"type": "array", "items": STR, "description": "证据：截图路径、日志原文片段"}, "note": d(STR, "备注"),
       "uncovered": d(STR, "这个测试点里自动化工具和桥确实做不到、只能交人补测的部分及原因（控制台标成「待补测」，归人工）；必须同时带 needs 写缺的能力。"
                      "工具和桥能做到的（改时间、GM 造数、探针、日志、BI、断网、重启、逐行 / 逐格核对…）不许写进来，当场测完再记。全部测到了就不填"),
       "needs": {"type": "array", "items": STR, "description": "blocked 时：这条用例缺的测试能力；带 uncovered 时：没测到的部分缺的测试能力（" + J.CAP.guide() + "；可带参数，"
                 "如 manual:动效流畅度要人眼看）。blocked 的工具把它写进用例并归进人工清单，下次开测前自动转人工；"
                 "uncovered 的只要列的能力当前都具备就会被打回，要求当场补测"},
       "fixed": {"type": "array", "items": STR, "description": "测这条用例时修了情报的哪些操作信息（入口节点、GM、探针、观察点），一条一句；没修就不填"},
       "job_id": d(STR, "测试任务 id（qa_job 领的任务；不填时自动用本进程领取的任务）"),
       "owner_role": {"type": "string", "enum": list(R.ROLES), "description": "fail / mismatch / blocked 时必填：问题归哪个岗位（提单时按它指派）。" + R.ROLE_GUIDE},
       "owner_reason": d(STR, "owner_role 的判定依据（一句话）"),
       "matches_intel": {"type": "boolean", "description": "只用于 observe：实际表现和本版本情报对这条用例的描述（steps / observe / note / 规则字段）逐项对得上、没发现异常时填 true。"
                         "填 true 的用例会像通过的用例一样更新进基础说明书（标明是观察核对，不算确认），让基础说明书跟上本版本；对不上就不要填，改记 mismatch。"}},
      ["title", "verdict"], idempotent=True)
def t_qa_record(session_id, title, verdict, id=None, feature=None, expected=None, actual=None, basis=None, steps=None, evidence=None, note=None, job_id=None,
                owner_role=None, owner_reason=None, matches_intel=None, uncovered=None, needs=None, fixed=None):
    s = _s(session_id)
    needs = [str(n).strip() for n in (needs or []) if str(n).strip()]
    fixed = [str(n).strip() for n in (fixed or []) if str(n).strip()]
    if verdict not in VERDICTS:
        raise S.QAError("bad_args", f"verdict 只能是 {list(VERDICTS)}")
    if matches_intel and verdict != "observe":
        raise S.QAError("bad_args", "matches_intel 只用于 observe：通过就记 pass，对不上记 mismatch")
    if owner_role and owner_role not in R.ROLES:
        raise S.QAError("bad_args", f"owner_role 只能是 {list(R.ROLES)}")
    uncovered = (uncovered or "").strip() or None
    unc_manual, unc_hint = None, None
    if uncovered and verdict not in ("blocked", "skip"):
        # 待补测只留给人：工具和桥能做到的部分必须当场补测完，不许写成「待补测」
        avail = J.CAP.available(getattr(s, "prof", None) or P.load(s.project), J.CAP.conn_of(getattr(s, "serial", None), getattr(s, "platform", None)),
                                getattr(s, "features", None))
        unc_manual, unc_hint = _uncovered_gate(needs, avail)
    job_id = job_id or _JOB.get("id")
    job = None
    if job_id:
        try:
            job = J.get(job_id)
        except J.JobError as e:
            raise S.QAError("bad_args", str(e))
    gate = _device_gate(s, job_id) if job else None
    if gate:   # 平台 / 包版本对不上，结论站不住：不记
        raise S.QAError("version_mismatch", gate + "。这台设备上测出的结论不记入任务")
    if not evidence and getattr(s, "last_image", None):
        evidence = [s.last_image]
    cfg_warn = _config_basis_warning(getattr(s, "project", None), basis)
    rec = {"t": round(time.time(), 3), "id": id or f"tp{len(getattr(s, '_results', [])) + 1}", "title": title, "verdict": verdict,
           "feature": feature, "expected": expected, "actual": actual, "basis": basis, "steps": steps or [], "evidence": evidence or [], "note": note,
           "uncovered": uncovered, "uncovered_needs": unc_manual, "job_id": job_id, "test_version": (job or {}).get("version"),
           "matches_intel": True if matches_intel and verdict == "observe" else None,
           "owner_role": owner_role if verdict in R.PROBLEM_VERDICTS else None, "owner_reason": owner_reason if verdict in R.PROBLEM_VERDICTS else None}
    job_item = next((it for it in (job or {}).get("items") or [] if it.get("id") == rec["id"] and (not feature or it.get("feature") == feature)), None)
    if fixed:
        rec["fixed"] = fixed
    calib = None
    if job and job_item and job.get("kind") in ("test", "regress") and job.get("version") and feature:
        # 正式测试顺带校准：测出结论 = 这条用例走得通；缺能力 = 写进 needs 转人工；修过操作信息记下来。标记写回情报，下次不用再踩
        un = J.CAP.unmet(needs, J.CAP.available(P.load(job["project"]), job.get("conn"), job.get("bridge_caps"))) if needs and verdict in ("blocked", "skip") else []
        if un:
            job_item = dict(job_item, manual=un)
        ran = verdict in ("pass", "fail", "mismatch", "observe")
        if not un and verdict in ("blocked", "skip") and job_item.get("manual"):   # 开测前就判了转人工的用例：没走，不是走不通
            un = job_item["manual"]
        if ran or un or fixed or verdict == "blocked":
            import dryrun as DR
            try:
                calib = DR.apply(job["project"], job["version"],
                                 [{"feature": feature, "id": rec["id"], "ok": ran, "manual": bool(un) and not ran,   # 缺能力转人工 ≠ 走不通
                                   "needs": [x["need"] for x in un if x.get("need")], "fixed": fixed, "keep_fixed": True,
                                   "issues": [] if ran or un else [f"{note or actual or '受阻'}"[:300]]}],
                                 job=job_id, conn=job.get("conn"), app=(getattr(s, "app_version", None) or {}).get("name"))
            except Exception as e:  # noqa: BLE001  回写标记失败不影响记结论
                calib = {"error": str(e)}
    if job_item and job_item.get("manual") and verdict in ("skip", "blocked"):   # 缺测试能力的用例：归进人工清单，不算环境阻塞
        rec["manual_needs"] = [x["label"] for x in job_item["manual"]]
        rec["verdict"] = verdict = "skip"
        rec.pop("owner_role", None)
        rec.pop("owner_reason", None)
        if not rec.get("note") or rec["note"].strip() == "转人工":
            rec["note"] = J.CAP.manual_text(job_item["manual"])
    rec = {k: v for k, v in rec.items() if v not in (None, "")}
    if cfg_warn:
        rec["config_warning"] = cfg_warn
    s.__dict__.setdefault("_results", []).append(rec)
    R.result(s, rec)
    latest = {}
    for r in s._results:
        latest[r["id"]] = r["verdict"]
    counts = {v: list(latest.values()).count(v) for v in VERDICTS if v in latest.values()}
    out = {"recorded": rec["id"], "verdict": VERDICTS[verdict], "summary": counts, "total": len(latest)}
    if rec.get("manual_needs"):
        out["manual"] = "已归进人工清单（" + "、".join(rec["manual_needs"]) + "），交 QA 手测"
    elif job_item and job_item.get("manual"):
        out["hint"] = ("这条用例在人工清单里（缺 " + "、".join(x["label"] for x in job_item["manual"]) + "），本不用执行；"
                       "既然测出了结论就照常记，下次可以把用例的 needs 去掉。")
    elif verdict == "blocked" and job and job.get("kind") in ("test", "regress") and not fixed:
        out["hint"] = ("受阻前先自校准：操作信息对不上（节点 / GM / 探针）就在真机上找到对的写法、改情报、接着测完再用同一个 id 重记（带 fixed）；"
                       "是缺测试能力就带 needs=['能力名'] 重记，工具会转进人工清单；确实修不了的，note 里要写清试了什么、卡在哪一步。")
    elif verdict in R.PROBLEM_VERDICTS and not owner_role:
        out["hint"] = "有问题的结论请带 owner_role（dev / planner / art / qa）和 owner_reason，提单时按它指派给对应岗位。"
    elif verdict == "observe" and job and (tpb := next((it.get("basis") for it in job.get("items") or []
                                                         if it.get("id") == rec["id"] and (not feature or it.get("feature") == feature)), None)) not in (None, "explore"):
        out["hint"] = (f"这个用例的期望有依据（basis={tpb}），应该判 pass / fail / mismatch，不要只记 observe；"
                       "依据里个别含义待策划确认的，照依据判并在 note 写明。只测了一部分的，工具和桥能做到的部分当场补测完，确实做不到的才写进 uncovered（带 needs）。")
    elif unc_hint:
        out["hint"] = unc_hint
    elif not rec.get("uncovered") and verdict not in ("blocked", "skip") and UNTESTED_RE.search(f"{actual or ''} {note or ''}"):
        out["hint"] = ("实际 / 备注里像是有没测到的部分：工具和桥能做到的（改时间、GM 造数、探针、日志、BI、断网、重启、逐个核对…）现在就补测，测完用同一个 id 重记；"
                       "确实做不到的写进 uncovered 并带 needs 写缺的能力，工具核对能力后归人工「待补测」。")
    if fixed and calib and not calib.get("error"):
        out["intel_fixed"] = "已记下修过的操作信息；情报文件的改动和测试结束后一起提交配置仓库"
    if job:
        pg = J.progress(job)
        out.update(job_id=job_id, job_status=job["status"], job_progress=f"{pg['done']}/{pg['total']}")
        if job["status"] == "cancelled":
            out["stop"] = "这个测试任务已在控制台被取消：立刻停止测试，session_close，不要再继续。"
        checked = verdict == "pass" or (verdict == "observe" and matches_intel)
        if checked and job.get("kind") in ("test", "regress") and job.get("version") and feature and id:
            # 用例通过，或探索用例观察结果与情报一致 → 本版本情报里的这个用例随即更新进基础说明书；需求的用例全部核对完时字段一并更新
            try:
                bm = BM.merge_point(job["project"], job["version"], feature, id,
                                    {"job": job_id, "session": getattr(s, "id", None), "t": rec["t"], "verdict": verdict})
                if bm:
                    out["base_intel"] = (f"已更新进基础说明书：{feature}/{id}" + ("（观察核对）" if verdict == "observe" else "")
                                         + ("；这个需求的用例已全部核对完，规则字段也已更新" if bm["complete"] else ""))
            except Exception as e:  # noqa: BLE001
                out["base_intel"] = f"更新基础说明书失败（不影响结论）：{e}"
    if cfg_warn:
        out["config_warning"] = cfg_warn + ("结论是 mismatch / fail 的，先同步快照再用 config_table 重读表值复核，确认后用同一个 id 重记。"
                                            if verdict in ("mismatch", "fail") else "")
    return out


def _uncovered_gate(needs, avail):
    """带 uncovered 的结论：没测到的部分缺什么能力。→ (缺的能力中文说法, 提示)。
    没写 needs、或 needs 全是当前已具备的能力 → 打回（QAError），要求当场补测；部分具备 → 收下，提示把具备的那部分补测掉。"""
    if not needs:
        raise S.QAError("uncovered_needs_required",
                        "写了 uncovered（没测到的部分）却没带 needs。待补测只留给自动化工具和桥做不到的部分：能做到的（改时间 qa_time、GM 造数、探针 qa_probes、"
                        "日志 logs_read、BI qa_events、断网 qa_network、重启 app_control、逐行 / 逐格核对…）现在就补测完，再用同一个 id 重记且不带 uncovered；"
                        "确实做不到的，带 needs=['能力名'] 重记（" + J.CAP.guide() + "；只能人眼判断的写 manual:原因）。")
    un = J.CAP.unmet(needs, avail)
    if not un:
        raise S.QAError("uncovered_testable",
                        "uncovered 里缺的能力当前都具备，不能留给人补测：" + "；".join(f"{n} → {h}" for n, h in J.CAP.how(needs, avail).items())
                        + "。照这些办法现在就把没测到的部分测完，再用同一个 id 重记（不带 uncovered）。")
    have = [n for n in needs if not any(x["need"] == n for x in un)]
    hint = (f"needs 里 {'、'.join(have)} 当前具备：这部分现在就补测，测完用同一个 id 重记，uncovered 只留真做不到的。") if have else None
    return [x["label"] for x in un], hint


_JOB = {}   # 本进程领取的测试任务
UNTESTED_RE = re.compile(r"未做|未测|没测|没有测|未验证?|未覆盖|待补测|未实测|无法测")


def _confirm_op(op, job_id, project, version, answers, codes=None):
    """回写策划答复（confirm.py）：项目 / 版本默认取所领的任务。"""
    import confirm as CF
    if job_id and not (project and version):
        j = J.get(job_id)
        project, version = project or j.get("project"), version or j.get("version")
    if not (project and version):
        raise S.QAError("bad_args", "缺 project / version（或先 qa_job(op='next') 领取回写任务）")
    try:
        if op == "confirm_list":
            return CF.items(project, version)
        if op == "confirm_replies":
            return CF.replies(project, version)
        if op == "confirm_accept_impl":
            if not codes:
                raise S.QAError("bad_args", "confirm_accept_impl 要给 codes：只处理答复人明确说了「以实现为准」的编号；批量结案由人在控制台点")
            by = next((a.get("by") for a in answers or [] if isinstance(a, dict) and a.get("by")), None)
            if not by:
                raise S.QAError("bad_args", "confirm_accept_impl 要在 answers 里带一条 {by: 答复人}")
            out = CF.accept_impl(project, version, codes, by=by)
            if not job_id:   # 回写任务里由本任务的 AI 接着定稿（finalize_todo），收尾再兜底
                J.auto_finalize(project, version, "确认回写")
            else:
                out["finalize_todo"] = J.finalize_todo(project, version)
            return out
        for a in answers or []:
            if isinstance(a, dict) and a.get("action") in ("confirm", "change", "choose") and not a.get("by"):
                raise S.QAError("bad_args", f"{a.get('code')} 缺 by（答复人）：只回写有人明确答复的项")
        out = CF.apply(project, version, answers or [])
        if not job_id:
            J.auto_finalize(project, version, "确认回写")
        else:   # 待确认清零、要改写用例的需求：本任务接着定稿，不另建定稿任务
            out["finalize_todo"] = J.finalize_todo(project, version)
        return out
    except (CF.ConfirmError, FileNotFoundError) as e:
        raise S.QAError("bad_args", str(e))


@tool("qa_job", "测试任务", "控制台里 QA 选好的测试内容（某项目某版本的需求 / 测试用例）。"
      "op=next 领取任务（给 job_id 领那一个，否则领最早排队的；返回每个测试用例的完整内容和 instructions，照着执行）；"
      "op=get 看任务与进度；op=finish 收尾（summary 写结论概要；status=failed 表示没法完成）；op=list 列排队中 / 执行中的任务。"
      "领取后 qa_record 自动带上 job_id，控制台实时显示进度。"
      "「回写策划答复」任务（kind=confirm）用：op=confirm_list 列待策划确认项（编号 Q1…）；op=confirm_replies 读 Jira 上策划的回复原文；"
      "op=confirm_apply 按策划答复回写情报，answers 每条 {code, action: confirm 字段写得对、观察用例的表现就是想要的 / change 字段或观察用例改为 value / choose 不一致定夺 "
      "choice=requirement|config|code|other, note, by 答复人, quote 策划原话}。答复「以实现为准」的：字段 action=confirm、note='以实现为准'，"
      "不一致 choice=code、note='以实现为准'（也可以 op=confirm_accept_impl 带 codes 和 answers=[{by}] 一次处理）。只回写明确表态的，拿不准的留给人。回写后返回的 finalize_todo 是待确认已清零、要改写用例的需求：在本任务里接着改用例并定稿（stage=final），不另建定稿任务。",
      {"op": {"type": "string", "enum": ["next", "get", "finish", "list", "confirm_list", "confirm_replies", "confirm_apply", "confirm_accept_impl", "dryrun_apply"],
              "description": "操作"},
       "job_id": d(STR, "任务 id"), "summary": d(STR, "finish 时：结论概要"),
       "status": {"type": "string", "enum": ["done", "failed"], "description": "finish 时：done 完成（默认）/ failed 没法完成"},
       "project": d(STR, "confirm_* 时：项目（默认取所领任务的）"), "version": d(STR, "confirm_* 时：版本（默认取所领任务的）"),
       "answers": {"type": "array", "items": {"type": "object"}, "description": "confirm_apply 时：要回写的策划答复"},
       "codes": {"type": "array", "items": {"type": "string"}, "description": "confirm_accept_impl 时：答复「以实现为准」的编号（Q1…）"},
       "results": {"type": "array", "items": {"type": "object"},
                   "description": "dryrun_apply 时（干跑校准任务）：[{feature, id, ok: 这条用例从入口到观察是否全部走得通, issues: [卡在哪], needs: [需要的测试能力], fixed: [修了情报的什么]}]"}},
      ["op"], session=False)
def t_qa_job(op, job_id=None, summary=None, status="done", project=None, version=None, answers=None, codes=None, results=None):
    try:
        if op == "dryrun_apply":
            import dryrun as DR
            jid = job_id or _JOB.get("id")
            j = J.get(jid) if jid else None
            if not j or j.get("kind") != "dryrun":
                raise S.QAError("bad_args", "dryrun_apply 只用于干跑校准任务：先 qa_job(op='next') 领取")
            with SESSIONS_LOCK:
                ss = [s for s in SESSIONS.values() if not s.closed and s.project == j["project"]]
            app = next((((getattr(s, "app_version", None) or {}).get("name")) for s in ss), None)
            try:
                out = DR.apply(j["project"], j.get("version"), results, job=jid, conn=j.get("conn"), app=app)
            except DR.DryrunError as e:
                raise S.QAError("bad_args", str(e))
            out["progress"] = (lambda pg: f"{pg['done']}/{pg['total']}")(J.progress(j))
            return out
        if op.startswith("confirm_"):
            return _confirm_op(op, job_id or _JOB.get("id"), project, version, answers, codes)
        if op == "list":
            return {"jobs": [{k: j.get(k) for k in ("id", "kind", "project", "version", "title", "status", "created")} | {"items": len(j["items"])}
                             for j in J.list_jobs() if j.get("status") in J.ACTIVE]}
        if op == "next":
            j = J.claim(job_id or os.environ.get("DEVICE_QA_JOB") or None, R.AGENT)
            if not j:
                return {"job": None, "note": "没有排队中的测试任务。让 QA 在控制台「版本测试」里选好内容后点「开始测试」。"}
            _JOB["id"] = j["id"]
            with SESSIONS_LOCK:   # 先开了会话再领任务：已开着的会话也登记到这个任务上
                open_s = [s for s in SESSIONS.values() if not s.closed]
            bad = [(s, _device_gate(s, j["id"])) for s in open_s if s.project == j["project"]]
            bad = [(s, e) for s, e in bad if e]
            if bad:
                raise S.QAError("version_mismatch", "已开着的会话不能跑这个任务：" + "；".join(f"{s.id}（{s.serial}）{e}" for s, e in bad)
                                + "。先 session_close 这些会话，换对的设备 / 装对的包再 session_open（任务已领取，重新 qa_job(op='get') 即可继续）")
            for s in open_s:
                R.session_meta(s, job_id=j["id"])
            conn = next((J.CAP.conn_of(s.serial, s.platform) for s in open_s if s.project == j["project"]), None) or J.CAP.conn_of(j.get("serial"), j.get("platform"))
            if conn:   # 知道了连接方式：按实际能力重算人工清单
                J.set_conn(j["id"], conn, next((s.features for s in open_s if s.project == j["project"]), None))
            out = J.detail(j["id"])
            if j.get("kind") in CS.AUTO_SYNC_KINDS:   # 出情报 / 用例前先把配置表快照同步到项目仓库最新，免得按旧表写期望
                out["config_sync"] = cs = CS.auto_sync(j["project"])
                if cs["status"] == "synced":
                    out.setdefault("instructions", []).insert(0, cs["note"] + "；" + cs.get("commit_note", "")
                                                              + "。写期望用 config_table 读表；写完情报后连同快照一起推送配置仓库。")
            return out
        job_id = job_id or _JOB.get("id")
        if not job_id:
            raise S.QAError("bad_args", "缺 job_id（本进程还没领取任务）")
        if op == "get":
            return J.detail(job_id)
        if op == "finish":
            j = J.finish(job_id, summary or "", status or "done")
            if _JOB.get("id") == job_id:
                _JOB.clear()
            out = {"job_id": job_id, "status": j["status"], "progress": J.progress(j)}
            if j.get("kind") in CS.AUTO_SYNC_KINDS:   # 写情报期间表可能又改了：收尾再同步一次，情报和快照对得上
                out["config_sync"] = CS.auto_sync(j["project"])
                if j["status"] == "done" and j.get("version"):   # 情报 / 用例标注按哪版配置表写的（截止提交 + 内容摘要），开测时比对
                    try:
                        st = CS.stamp_basis(j["project"], j["version"], [x.get("feature") for x in j["items"] if x.get("feature")],
                                            job=job_id, kind=j["kind"], by=(R.AGENT or {}).get("name"))
                        out["config_basis"] = {"basis": CS.short_basis(st["basis"]), "stamped": st["stamped"], "skipped": st["skipped"],
                                               "note": "已把配置表截止提交标注进这些需求的情报和 version.json；推送配置仓库时一起推"}
                    except Exception as e:  # noqa: BLE001
                        out["config_basis"] = {"error": f"标注配置表依据失败：{e}（可运行 qa_setup.py stamp-intel 补标）"}
                    try:   # 和上一版一字不差、上一版确认过的字段 / 用例 / 不一致：把确认带过来，不让人重复确认
                        import confirm as CF
                        ih = CF.inherit(j["project"], j["version"], [x.get("feature") for x in j["items"] if x.get("feature")])
                        if ih["inherited"]:
                            out["inherited"] = {"count": len(ih["inherited"]), "items": ih["inherited"][:30],
                                                "note": "这些项内容和上一版完全相同，已沿用上一版的确认 / 定夺，不再计入待确认"}
                    except Exception as e:  # noqa: BLE001
                        out["inherited"] = {"error": f"沿用上一版确认失败（不影响情报）：{e}"}
            if j.get("kind") == "regress":   # 回归结论回写 Jira（控制台也会定时做，这里只是让它更快）
                import jiraflow as JF
                try:
                    out["jira"] = JF.apply_regressions() if JF.configured() else "还没配置 Jira，回归结论没有回写"
                except Exception as e:  # noqa: BLE001
                    out["jira"] = f"回写 Jira 失败：{e}（控制台会重试）"
                out["settled"] = J.settle(j["project"])   # 父测试任务问题全部闭环了就转「已完成」
            if j["status"] == "waiting":
                out["note"] = "执行完了，但还有问题没回归闭环、或待补测 / 跳过的用例没人工处理，任务转「待闭环」：问题全部关闭、待补测与跳过的都人工处理完后自动转「已完成」，不用再调 finish"
                out["loose_ends"] = J.loose_ends(j)
            return out
    except (J.JobError, FileNotFoundError, ValueError) as e:
        raise S.QAError("bad_args", str(e))
    raise S.QAError("bad_args", f"op 只能是 next / get / finish / list：{op!r}")


@tool("feature_list", "列功能说明书", "列出项目已有的功能说明书（feature_brief）：名字、标题、已确认 / 待确认字段数。测新功能前先查。"
      "带 version：列这个版本的需求（版本清单 + 每个需求的情报来源：version=本版本专属 / base=沿用基础说明书 / missing=待生成）；"
      "不带 version 时另返回 versions（项目已有的版本清单）。"
      "impact=true（要带 version）：跨版本影响扫描——本版本各需求情报改动的配置表 / UI 路径 / touches 声明的成员和关键词，"
      "碰到了基础说明书和其他版本的哪些测试用例、哪些规则字段；写版本需求情报时必须跑一遍，受影响的用例改写进本版本的 test_points。",
      {"project": d(STR, "项目名"), "version": d(STR, "版本号，如 1.5.0（可选）"),
       "impact": d(BOOL, "带 version 时做跨版本影响扫描"), "names": {"type": "array", "items": STR, "description": "impact 时只扫这几个需求"}},
      ["project"], session=False, read_only=True, idempotent=True)
def t_feature_list(project, version=None, impact=False, names=None):
    if version and impact:
        return {"project": project, "version": version, "impact": I.scan(project, version, names),
                "how": "hits 是「引用了同一样东西」的候选，不代表一定受影响，逐条判断：会被本版本改动影响的老用例，按本版本规则改写"
                       "（新 id、新期望、steps 补本版本前置）后直接加进该需求情报的 test_points，note 写「由 <原需求>/<原用例 id> 改写」；"
                       "老情报里规则字段的说法和本版本冲突的写进 inconsistencies（kind=stale_doc，见 schema §4.3）。不要改基础说明书和其他版本的情报。"}
    if version:
        return {"project": project, "version": P.load_version(project, version)}
    return {"project": project, "features": P.list_features(project), "versions": P.list_versions(project), "dirs": P.feature_dirs(project)}


@tool("feature_brief", "读功能说明书", "读一份功能说明书：入口、开启条件、配置表、造数步骤（GM / 改时间）、要核对的 BI、已知限制。"
      "每个字段带 basis：confirmed（有确认人，可当期望值判通过 / 失败）/ config（取自配置表）/ port（回原作核实过）/ impl（实现基线，判「与实现一致 / 不一致」）"
      "/ unconfirmed（只能当实现参考，测试点标「探索」）/ plain（未标来源，按 unconfirmed 对待）。"
      "测试流程见 guide('feature_test')。",
      {"project": d(STR, "项目名"), "name": d(STR, "功能名，见 feature_list"),
       "version": d(STR, "版本号（可选）：先读该版本的需求情报，没有再用基础说明书")}, ["project", "name"], session=False, read_only=True, idempotent=True)
def t_feature_brief(project, name, version=None):
    return P.load_feature(project, name, version)


@tool("config_table", "读配置表", "只读查项目的配置表产物（项目配置 config_tables 目录下的 JSON，也就是 QA 手上的配置表）。"
      "不带 table：列出全部表名和行数；带 table：返回字段名和按 where 过滤后的行（where 是 {字段: 值}，按字符串相等比较；"
      "fields 只取部分字段）。feature_brief 里 basis=config 的期望值要用它读出实际表值再比，不要凭说明书里抄的数。"
      "配置从配置仓库加载时读的是表快照：本机找得到项目仓库且快照与项目仓库产物不一致时，返回 snapshot_warning，"
      "默认（source=auto）改读项目仓库产物（read_from=project）；此时不要把快照里的旧值当期望判「需求 / 配置不一致」。",
      {"project": d(STR, "项目名"), "table": d(STR, "表名，不带 .json，如 tbbattlepassbase；对象型文件写 表.节，如 battlepass.rules；不同子目录里重名的写 子目录/表，如 Game/global（列表里给出的就是可用写法）"),
       "where": d({"type": "object"}, "过滤条件 {字段: 值}"), "fields": {"type": "array", "items": STR, "description": "只返回这些字段"},
       "limit": d(INT, "最多返回行数，默认 50，最大 500"),
       "source": {"type": "string", "enum": ["auto", "snapshot", "project"],
                  "description": "读哪份：auto（默认）快照过期且本机有项目仓库时读项目仓库，否则读快照；snapshot 只读快照；project 只读本机项目仓库"}},
      ["project"], session=False, read_only=True, idempotent=True)
def t_config_table(project, table=None, where=None, fields=None, limit=50, source="auto"):
    prof = P.load(project)
    base = P.config_base(prof)
    if not base:
        raise ValueError(f"项目 {project} 的配置没写 config_tables（配置表产物目录）")
    base, meta = _config_source(project, prof, base, table, source or "auto")
    if not table:
        return {"project": project, "dir": base, "tables": P.config_tables(base),
                "note": "表按文件名查（可在子目录里，重名的要带子目录，如 Game/global）；带 sections 的是对象型文件，用 表.节 读其中一个列表", **meta}
    rows = P.config_rows(base, table)
    names = []
    for r in rows:
        if isinstance(r, dict):
            for k in r:
                if k not in names:
                    names.append(k)
    sel = [r for r in rows if isinstance(r, dict) and all(str(r.get(k)) == str(v) for k, v in (where or {}).items())]
    limit = max(1, min(int(limit or 50), 500))
    if fields:
        sel = [{k: r.get(k) for k in fields} for r in sel]
    return {"table": table, "fields": names, "total": len(rows), "matched": len(sel), "rows": sel[:limit],
            "truncated": len(sel) > limit, **meta}


def _config_source(project, prof, base, table, source):
    """配置表快照过期检测（configsync.check）：决定读快照还是本机项目仓库，返回 (目录, 附加到结果里的说明)。"""
    if source not in ("auto", "snapshot", "project"):
        raise ValueError("source 只能是 auto / snapshot / project")
    try:
        chk = CS.check(project, prof)
    except Exception as e:  # noqa: BLE001
        chk = {"comparable": False, "note": f"核对快照是否过期失败：{e}"}
    if chk is None:                      # 项目仓库里直接读，没有快照
        if source == "snapshot":
            raise ValueError(f"项目 {project} 的配置不是从配置仓库加载的，没有快照可读")
        return base, {}
    if not chk.get("comparable"):
        if source == "project":
            raise ValueError(f"本机找不到项目 {project} 的仓库：" + chk.get("note", ""))
        return base, {"read_from": "snapshot", "snapshot_note": chk.get("note")}
    meta = {"snapshot_source": {k: (chk.get("source") or {}).get(k) for k in ("synced_at", "tables_commit", "project_commit")} if chk.get("source") else None}
    stale_here = chk["stale"] and (not table or CS.table_in_diff(table, chk["diff"]))
    use_project = source == "project" or (source == "auto" and stale_here)
    if chk["stale"]:
        meta["snapshot_warning"] = chk["warning"]
        meta["stale_tables"] = chk["tables"]
        if table:
            meta["table_stale"] = CS.table_in_diff(table, chk["diff"])
    if chk.get("source_behind"):
        meta["source_behind"] = chk["source_behind"]
    meta["read_from"] = "project" if use_project else "snapshot"
    if use_project:
        meta["read_dir"] = chk["project_dir"]
        meta["read_note"] = "本次读的是本机项目仓库的产物（不是快照），可直接拿来算期望"
        return chk["project_dir"], {k: v for k, v in meta.items() if v is not None}
    return base, {k: v for k, v in meta.items() if v is not None}


def _config_basis_warning(project, basis):
    """qa_record 记 basis=config 的结论时：快照过期就给警告，避免把快照过期判成「需求 / 配置不一致」。"""
    if not project or not str(basis or "").strip().lower().startswith("config"):
        return None
    try:
        chk = CS.check(project)
    except Exception:  # noqa: BLE001
        return None
    return chk.get("warning") if chk and chk.get("stale") else None


# ---------------------------------------------------------------- prompts（§13.3）
PROMPTS = {
    "smoke_run": ("跑一轮冒烟", [("project", "项目名", True), ("serial", "设备序列号，可省略", False)],
                  "在 {project} 上跑一轮冒烟测试{serial_text}。步骤：guide() → session_open → qa_doctor → ui_state + shot_take 确认在大厅 → qa_settle 清场 → "
                  "qa_probes 记录金币 / 体力 / 关卡 → 进一关再退出（ui_click / sys_tap）→ logs_read(grep='Exception|Error') 查异常 → session_close。"
                  "报告按 guide('report') 写，异常日志原文贴出。"),
    "bug_repro": ("复现 bug 并留证", [("project", "项目名", True), ("bug", "bug 描述或工单号", True)],
                  "在 {project} 上复现这个问题：{bug}。先 guide() 和 guide('safety')。session_open 后：qa_events(kind=bi, op=start) 开旁听 → 按描述一步步操作，"
                  "每个关键步骤 shot_take 留证 → 出现问题时立刻 logs_read 和 qa_events(op=since) 收集证据 → session_close。"
                  "报告写：能否复现、复现率、最短复现步骤（含用过的 GM）、截图路径、相关日志原文。复现不了也写清尝试过的路径。"),
    "gm_value_check": ("核对 GM 改数值", [("project", "项目名", True), ("what", "要改的数值，如「金币 +100」", True)],
                       "在 {project} 上用 GM 做「{what}」并核对结果。session_open → qa_probes 记录前值 → qa_storage(op=snapshot) → gm_list 找对应 GM（方法不带参数，先给同分类 property 赋值再调方法；分清「设为」和「增加」）→ gm 调用 → "
                       "logs_read(grep=...) 看 GM 结果 → qa_probes 记录后值 → qa_storage(op=diff) 看存档哪些字段变了 → shot_take 留证 → session_close。"
                       "结论写前值、后值、差值是否等于预期，以及存档里变化的路径。"),
    "feature_test": ("按功能说明书测一个功能", [("project", "项目名", True), ("feature", "功能名，见 feature_list", True)],
                     "按功能说明书测试 {project} 的 {feature}。严格按 guide('feature_test') 的六步：feature_brief 读需求 → 按 basis 分级算期望（confirmed 直接用；config 先 config_table 读实际表值）→ "
                     "列测试计划（条件 / 操作 / 期望 / 依据，没依据标「探索」）→ 先把计划给我确认 → 执行 → 逐条出报告。"
                     "猜出来的期望不能当结论；需求和配置对不上时单列，不判哪边对。"),
}


def prompts_list():
    return [{"name": n, "title": t, "description": t,
             "arguments": [{"name": a, "description": dd, "required": r} for a, dd, r in args]} for n, (t, args, _) in PROMPTS.items()]


def prompts_get(name, arguments):
    if name not in PROMPTS:
        raise S.QAError("not_found", f"没有模板 {name}")
    title, args, tpl = PROMPTS[name]
    a = dict(arguments or {})
    for an, _, req in args:
        if req and not a.get(an):
            raise S.QAError("bad_args", f"模板 {name} 缺参数 {an}")
        a.setdefault(an, "")
    a["serial_text"] = f"（设备 {a['serial']}）" if a.get("serial") else ""
    return {"description": title, "messages": [{"role": "user", "content": {"type": "text", "text": tpl.format(**a)}}]}


# ---------------------------------------------------------------- 资源
def resources_list():
    res = [{"uri": "device-qa://docs/" + fn, "name": fn, "mimeType": "text/markdown", "description": "AI 真机自动化测试手册"} for fn in _doc_files()]
    for p in P.list_projects():
        for f in P.list_features(p["name"]):
            res.append({"uri": f"device-qa://features/{p['name']}/{f['name']}", "name": f"{p['name']} / {f.get('title') or f['name']}",
                        "mimeType": "application/json", "description": "功能说明书 feature_brief"})
    with SESSIONS_LOCK:
        for s in SESSIONS.values():
            res.append({"uri": f"device-qa://session/{s.id}/flow", "name": f"{s.id} 操作流水", "mimeType": "application/json",
                        "description": f"{s.project} @ {s.serial} 的调用记录，写报告复现步骤用"})
    return res


def resources_read(uri):
    m = re.match(r"device-qa://docs/(.+)$", uri)
    if m:
        p = _doc_files().get(m.group(1))
        if p:
            with open(p, encoding="utf-8") as f:
                return {"uri": uri, "mimeType": "text/markdown", "text": f.read()}
    m = re.match(r"device-qa://features/([^/]+)/(.+)$", uri)
    if m:
        return {"uri": uri, "mimeType": "application/json",
                "text": json.dumps(P.load_feature(m.group(1), m.group(2)), ensure_ascii=False, indent=1)}
    m = re.match(r"device-qa://session/([^/]+)/flow$", uri)
    if m:
        s = SESSIONS.get(m.group(1))
        if s:
            return {"uri": uri, "mimeType": "application/json", "text": json.dumps(s.flow, ensure_ascii=False, default=str)}
    raise S.QAError("not_found", f"没有资源 {uri}")


# ---------------------------------------------------------------- 协议
def _send(msg):
    line = json.dumps(msg, ensure_ascii=False, default=str)
    with _out_lock:
        _out.write(line + "\n")
        _out.flush()


def notify_list_changed():
    """能力变了（装了新包 / 重连后 features 不同）时通知客户端重新拉工具列表（§13.2）。"""
    _send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})


def _err_payload(e):
    if isinstance(e, S.QAError):
        p = {"ok": False, "code": e.code, "error": e.msg, **({"data": e.data} if e.data else {})}
    elif isinstance(e, B.BridgeError):
        p = {"ok": False, "code": e.code, "error": str(e)}
    elif isinstance(e, ValueError) and not isinstance(e, json.JSONDecodeError):
        p = {"ok": False, "code": "bad_args", "error": str(e)}
    elif isinstance(e, FileNotFoundError):
        p = {"ok": False, "code": "not_found", "error": str(e)}
    elif isinstance(e, (ConnectionError, OSError, TimeoutError)):
        p = {"ok": False, "code": "env_error", "error": f"{type(e).__name__}: {e}"}
    else:
        p = {"ok": False, "code": "internal", "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}
    hint, nxt = HINTS.get(p["code"], HINTS["failed"])
    p.setdefault("hint", hint)
    p.setdefault("next_tools", nxt)
    return p


def _err_result(payload):
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}], "isError": True}


def _event(name, arguments, res, t0):
    """把一次工具调用记下来：客户端进程的 events.jsonl 一份，所属会话的 events.jsonl 一份。"""
    args = dict(arguments or {})
    sid = args.pop("session_id", None)
    content = res.get("content") or []
    ev = {"t": round(t0, 3), "dur_ms": int((time.time() - t0) * 1000), "tool": name,
          "title": (TOOLS.get(name) or {}).get("title", name), "args": R.clip(args, 20_000), "ok": not res.get("isError")}
    body = None
    texts = [c.get("text") for c in content if c.get("type") == "text"]
    if texts:
        try:
            body = json.loads(texts[-1])
        except (TypeError, ValueError):
            body = texts[-1]
    if res.get("isError"):
        ev["error"] = body
    else:
        if any(c.get("type") == "image" for c in content) and isinstance(body, dict):
            ev["image"] = body.get("path")
        ev["result"] = R.clip(body)
    if name == "session_open" and ev["ok"] and isinstance(body, dict):
        sid = body.get("session_id")
    ev["session_id"] = sid
    R.agent_event(ev)
    with SESSIONS_LOCK:
        s = SESSIONS.get(sid) if sid else None
    s = s or _CLOSED.get(sid)
    if s is not None and getattr(s, "opened", None):
        R.session_event(s, ev)


_CLOSED = {}   # 刚关掉的会话：session_close 这一步也要记进它自己的时间线


def call_tool(name, arguments):
    t0 = time.time()
    sid = (arguments or {}).get("session_id")
    if name == "session_close" and sid:
        with SESSIONS_LOCK:
            if sid in SESSIONS:
                _CLOSED[sid] = SESSIONS[sid]
    res = _call_tool(name, arguments)
    try:
        _event(name, arguments, res, t0)
    except Exception:  # noqa: BLE001
        pass
    _CLOSED.pop(sid, None)
    return res


def _call_tool(name, arguments):
    t = TOOLS.get(name)
    if not t:
        return _err_result(_err_payload(S.QAError("unknown_tool", f"没有工具 {name}")))
    try:
        r = t["fn"](**(arguments or {}))
        if isinstance(r, list) and r and isinstance(r[0], dict) and r[0].get("type") in ("image", "text"):
            return {"content": r}
        return {"content": [{"type": "text", "text": json.dumps(r, ensure_ascii=False, default=str)}]}
    except TypeError as e:
        if "argument" in str(e):
            return _err_result(_err_payload(S.QAError("bad_args", str(e))))
        return _err_result(_err_payload(e))
    except Exception as e:  # noqa: BLE001
        return _err_result(_err_payload(e))


def tools_list():
    return [{"name": n, "title": t["title"], "description": t["desc"], "inputSchema": t["schema"], "annotations": t["annotations"]}
            for n, t in TOOLS.items()]


def handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if method is None:
        return None   # 客户端发来的响应，不处理
    try:
        if method == "initialize":
            ci = params.get("clientInfo") or {}
            R.set_agent(ci.get("title") or ci.get("name") or "MCP 客户端", ci.get("version", ""), "mcp")
            want = params.get("protocolVersion")
            result = {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                      "capabilities": {"tools": {"listChanged": True}, "resources": {"listChanged": False}, "prompts": {"listChanged": False}},
                      "serverInfo": {"name": "device-qa", "title": "真机自动化测试", "version": VERSION}, "instructions": INSTRUCTIONS}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools_list()}
        elif method == "tools/call":
            result = call_tool(params.get("name"), params.get("arguments"))
        elif method == "resources/list":
            result = {"resources": resources_list()}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": [{"uriTemplate": "device-qa://features/{project}/{name}", "name": "功能说明书", "mimeType": "application/json"}]}
        elif method == "resources/read":
            result = {"contents": [resources_read(params.get("uri", ""))]}
        elif method == "prompts/list":
            result = {"prompts": prompts_list()}
        elif method == "prompts/get":
            result = prompts_get(params.get("name"), params.get("arguments"))
        elif method.startswith("notifications/"):
            return None
        else:
            if mid is None:
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"未知方法 {method}"}}
    except Exception as e:  # noqa: BLE001
        if mid is None:
            return None
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602 if isinstance(e, S.QAError) else -32603, "message": str(e)}}
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def close_all():
    with SESSIONS_LOCK:
        items = list(SESSIONS.values())
        SESSIONS.clear()
    for s in items:
        try:
            s.close(restore=True)
        except Exception:  # noqa: BLE001
            pass


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    pool = ThreadPoolExecutor(max_workers=8)

    def run(msg):
        resp = handle(msg)
        if resp is not None:
            _send(resp)

    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON 解析失败"}})
                continue
            for m in (msg if isinstance(msg, list) else [msg]):
                if m.get("method") in ("initialize", "tools/list", "ping", "prompts/list"):
                    run(m)            # 握手类同步处理，保证顺序
                else:
                    pool.submit(run, m)
    finally:
        pool.shutdown(wait=True)
        close_all()


if __name__ == "__main__":
    main()
