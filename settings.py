"""全局设置：环境变量 > $DEVICE_QA_HOME/settings.json（控制台里可视化编辑）> 默认值。

AI 的 MCP 进程、命令行和控制台读同一份 settings.json，所以在控制台改的设置对之后新开的 AI 会话同样生效。
DEVICE_QA_HOME 本身只能用环境变量指定（settings.json 就放在它下面）。
"""
import json
import os
import threading

_lock = threading.Lock()
_cache = {"mtime": None, "data": {}}

# key: (环境变量, 类型, 默认值, 标题, 说明, 何时生效)
SPEC = {
    "profiles": ("DEVICE_QA_PROFILES", "paths", [], "额外的配置目录",
                 "项目配置所在目录（profiles/），排在自动发现的目录前面。功能说明书在其下 features/<项目>/。", "立即"),
    "profile_repos": ("DEVICE_QA_PROFILE_REPOS", "paths", [], "额外的配置仓库",
                      "多项目共用的配置仓库根目录（扫描其中带 .device-qa-root 的 <项目>/profiles）。$DEVICE_QA_HOME/profile-repos/ 下的仓库总会被扫描。", "立即"),
    "no_autodiscover": ("DEVICE_QA_NO_AUTODISCOVER", "bool", False, "不自动发现项目仓库里的配置",
                        "默认会读当前 git 仓库的 Tools/device_qa/profiles/；打开后只用上面配置的目录。", "立即"),
    "project_repos": ("DEVICE_QA_PROJECT_REPOS", "json", {}, "项目仓库本机路径",
                      "{项目: 本机项目仓库根目录}。配置从配置仓库加载时，config_table 用它核对配置表快照是否过期（过期时改读项目仓库产物并给出警告），"
                      "qa_setup.py sync-config 也从这里同步快照。不配则依次用快照来源记录、配置仓库 projects.json 里的路径。", "立即"),
    "default_project": ("DEVICE_QA_PROJECT", "str", "", "默认项目", "命令行工具不带 --profile 时用的项目。", "立即"),
    "docs": ("DEVICE_QA_DOCS", "paths", [], "额外的手册目录", "项目专属的速查手册，guide(topic='doc:…') 能读到。", "新开的 MCP 进程"),
    "out_dir": ("DEVICE_QA_OUT", "path", "", "会话产物目录",
                "截图、操作流水、测试结论存放处，监控室从这里读。留空 = $DEVICE_QA_HOME/out。", "新开的 MCP 进程与控制台"),
    "port_base": ("DEVICE_QA_PORT_BASE", "int", 27200, "本地端口起点", "按设备分配的本地转发端口从这里开始（同一设备永远同一端口）。", "新开的 MCP 进程"),
    "lease_hours": ("DEVICE_QA_LEASE_HOURS", "float", 4.0, "设备默认占用时长（小时）", "会话期间每次调用自动续租。", "新开的会话"),
    "wifi_reconnect": ("DEVICE_QA_WIFI_RECONNECT", "bool", True, "自动重连记住的 WiFi 设备",
                       "查设备列表时（最多每分钟一次、在后台）重连以前连过、现在掉线的无线调试设备；无线调试端口变了会按局域网发现找新端口。", "立即"),
    "agent_command": ("DEVICE_QA_AGENT_COMMAND", "str", "", "AI 启动命令",
                      "控制台点「开始测试」时拉起的 Agent 命令（非交互模式），{prompt} 会换成任务提示词。例：claude -p {prompt} --allowedTools mcp__device-qa"
                      "  或  codex exec {prompt}。留空 = 只建任务，把提示词发给任意 Agent 去领取。", "立即"),
    "agent_cwd": ("DEVICE_QA_AGENT_CWD", "path", "", "AI 工作目录",
                  "拉起的 Agent 在哪个目录里跑（它能读到那里的代码和 CLAUDE.md / AGENTS.md）。留空 = 项目根目录，找不到就用用户目录。", "立即"),
    "update_check_hours": ("DEVICE_QA_UPDATE_CHECK_HOURS", "float", 6.0, "检查工具更新间隔（小时）",
                           "控制台每隔这么久从 GitHub 检查一次 device-qa 有没有新版本，有就在页面顶部提示，可一键更新。0 = 不自动检查（仍可手动检查）。", "立即"),
    # 测试数据仓库（控制台「设置 → 数据同步」里编辑）：测试结论、问题状态、任务快照同步到 GitHub 私有仓库，多台机器合并看台账
    "data_repo": ("DEVICE_QA_DATA_REPO", "str", "", "测试数据仓库",
                  "私有 git 仓库地址。填了就把测试结论、问题状态、已结束的任务和问题截图（压缩、打码后）同步上去，并把同事的数据合并进台账。留空 = 只存本机。", "立即"),
    "data_tester": ("DEVICE_QA_DATA_TESTER", "str", "", "测试人", "同步到数据仓库时署的名字，台账可按它筛选。留空 = 本机登录用户名。", "立即"),
    "data_auto_sync": ("DEVICE_QA_DATA_AUTO_SYNC", "bool", True, "自动同步测试数据",
                       "会话结束、任务收尾、问题状态变化后自动同步。关掉后只能手动点「立即同步」。", "立即"),
    "data_sync_minutes": ("DEVICE_QA_DATA_SYNC_MINUTES", "float", 5.0, "定时同步间隔（分钟）",
                          "控制台开着时每隔这么久同步一次，拿到同事的新数据。0 = 不定时同步。", "立即"),
    "console_port": ("DEVICE_QA_CONSOLE_PORT", "int", 8765, "控制台端口", "可视化控制台监听的本机端口。", "重启控制台"),
    # Jira 对接（控制台「设置 → Jira 对接」里编辑）：一键提单、同步状态、回归后自动评论 / 流转
    "jira_url": ("DEVICE_QA_JIRA_URL", "str", "", "Jira 地址", "如 https://jira.example.com（Jira Server / Data Center）。", "立即"),
    "jira_user": ("DEVICE_QA_JIRA_USER", "str", "", "Jira 用户名",
                  "填了就用「用户名 + 密码 / API Token」基本认证；留空则把下面的 Token 当个人访问令牌（PAT，Bearer）。", "立即"),
    "jira_token": ("DEVICE_QA_JIRA_TOKEN", "secret", "", "Jira Token", "个人访问令牌或密码，只存在本机 settings.json，控制台不回显。", "立即"),
    "jira_projects": ("DEVICE_QA_JIRA_PROJECTS", "json", {}, "各项目的 Jira 对接",
                      "{项目: {key 项目键, issue_type 问题类型, roles {dev 程序, planner 策划, art 美术, qa QA: Jira 账户名}, "
                      "resolved 视为已解决的状态, close 关闭用的流转, reopen 重新打开用的流转, labels}}", "立即"),
}
SECRET = "********"   # describe() 里代替密钥；保存时收到它表示「不改」


def home():
    return os.path.abspath(os.path.expanduser(os.environ.get("DEVICE_QA_HOME") or "~/.device-qa"))


def path():
    return os.path.join(home(), "settings.json")


def _file():
    p = path()
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return {}
    with _lock:
        if _cache["mtime"] != (p, mt):
            try:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                data = {}
            _cache.update(mtime=(p, mt), data=data if isinstance(data, dict) else {})
        return _cache["data"]


def _parse_env(kind, raw):
    if kind == "paths":
        return [x for x in raw.split(os.pathsep) if x]
    if kind == "bool":
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if kind == "int":
        return int(raw)
    if kind == "float":
        return float(raw)
    if kind == "json":
        return json.loads(raw)
    return raw


def _coerce(kind, v):
    if kind == "paths":
        if isinstance(v, str):
            v = [x for x in v.replace(os.pathsep, "\n").splitlines()]
        return [os.path.expanduser(str(x).strip()) for x in (v or []) if str(x).strip()]
    if kind == "bool":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
    if kind == "int":
        return int(v)
    if kind == "float":
        return float(v)
    if kind == "path":
        return os.path.expanduser(str(v or "").strip())
    if kind == "json":
        v = json.loads(v) if isinstance(v, str) else v
        if not isinstance(v, dict):
            raise ValueError("应是对象")
        return v
    return str(v or "").strip()


def source(key):
    env = SPEC[key][0]
    if os.environ.get(env, "") != "":
        return "env"
    return "file" if key in _file() else "default"


def get(key):
    env, kind, default = SPEC[key][:3]
    raw = os.environ.get(env, "")
    if raw != "":
        try:
            return _parse_env(kind, raw)
        except ValueError:
            return default
    f = _file()
    if key in f:
        try:
            return _coerce(kind, f[key])
        except (TypeError, ValueError):
            return default
    return default


def describe():
    """给控制台：每项的当前值、来源、文件里的值、默认值、说明。"""
    f = _file()
    out = []
    for k, (env, kind, default, title, desc, when) in SPEC.items():
        val, fv = get(k), f.get(k)
        if kind == "secret":   # 不回显密钥
            val, fv = (SECRET if val else ""), (SECRET if fv else None)
        out.append({"key": k, "env": env, "type": kind, "title": title, "desc": desc, "applies": when,
                    "value": val, "source": source(k), "file_value": fv, "default": default,
                    "env_value": (SECRET if kind == "secret" and os.environ.get(env) else os.environ.get(env)) or None})
    return {"path": path(), "home": home(), "items": out}


def save(values):
    """values：{key: 值}；值为 None 表示删除（回到默认）。只接受 SPEC 里的键，类型不对抛 ValueError。"""
    cur = dict(_file())
    for k, v in (values or {}).items():
        if k not in SPEC:
            raise ValueError(f"未知设置项 {k}")
        if SPEC[k][1] == "secret" and v == SECRET:
            continue   # 界面回传的掩码：不改
        if v is None or v == "" and SPEC[k][1] not in ("str", "path", "secret"):
            cur.pop(k, None)
            continue
        try:
            cur[k] = _coerce(SPEC[k][1], v)
        except (TypeError, ValueError):
            raise ValueError(f"{SPEC[k][3]}（{k}）的值不对：{v!r}")
        if k == "port_base" and not 1024 <= cur[k] <= 65000:
            raise ValueError("本地端口起点要在 1024–65000 之间")
        if k == "console_port" and not 1024 <= cur[k] <= 65535:
            raise ValueError("控制台端口要在 1024–65535 之间")
        if k == "lease_hours" and not 0 < cur[k] <= 72:
            raise ValueError("占用时长要在 0–72 小时之间")
    os.makedirs(home(), exist_ok=True)
    p = path()
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    with _lock:
        _cache["mtime"] = None
    return describe()
