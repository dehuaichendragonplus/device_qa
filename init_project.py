#!/usr/bin/env python3
"""给一个 Unity 项目接入 device-qa：先自动探测，再把能自动做的一次做完，最后逐项检查还差什么。可以反复跑，已有的内容不覆盖。

    python3 init_project.py <项目仓库> --dry-run                     # 只看探测结果和将要做的事，不写任何文件
    python3 init_project.py <项目仓库> --name myproj [选项]           # 接入
    python3 init_project.py <项目仓库> --check [--name myproj]        # 只检查，列出没完成的项（有未完成项时退出码 1）

选项：
    --package 包名         默认从 ProjectSettings.asset 读
    --adapter 名字         适配器名（桥 ping 返回的 adapter），默认取已有适配器的 Name，没有就用项目名
    --unity 子目录         仓库里有多个 Unity 工程时指定用哪个（子模块里的不算）
    --profile-repo 目录    项目配置放进公共配置仓库（本机克隆），项目仓库里只留软链；不给就放在项目仓库里
    --sdk-from 项目        从配置仓库里另一个项目拷它 extends 的框架层配置（同一套 SDK 时用）
    --skill 名字           顺带安装配套 skill（可重复；all = 全部）
    --register claude      顺带注册 MCP（claude 只对本项目目录生效；codex 是用户级）
    --config-only          只生成项目配置，不动 Unity 工程

自动做的事：引用桥包 → 建适配器骨架 → 生成项目配置（或软链到配置仓库并登记）→ 补 .gitignore → 装 skill / 注册 MCP。
不做的事：填适配器和配置里的业务内容、改 CI、git 提交。接着用 unity_verify.py 编译并在编辑器里自检（不需要手机）。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import compat as C  # noqa: E402
import jsonkeep  # noqa: E402
import profile as P  # noqa: E402

BRIDGE_PKG = "com.deviceqa.autotest-bridge"
BRIDGE_URL = "https://github.com/dehuaichendragonplus/device_qa.git#upm"
SAMPLE = os.path.join(HERE, "unity", BRIDGE_PKG, "Samples~", "AdapterTemplate")
CONSTRAINT = "UNITY_EDITOR || DEVELOPMENT_BUILD"
# 脚本里整目录拷贝 Packages/ 或 Assets/Scripts/ 的命令（只拷某个子目录的不算）
COPY_RE = re.compile(r"""^\s*(?!#|rem\b|::).*\b(rsync|cp|xcopy|robocopy|copytree|Copy-Item)\b.*(Packages|Assets[/\\]Scripts)[/\\]?(["'\s*]|$)""", re.M | re.I)
SKIP_DIRS = {"Library", "Temp", "Logs", "obj", "Build", "Builds", "node_modules", ".git"}


def _read(path):
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return f.read()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _raw(path):
    """保留换行符地读，写回时不改动别的行。"""
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, **C.TEXT, timeout=30)
    return r.returncode, r.stdout.strip()


# ---------------------------------------------------------------- 探测

def submodules(repo):
    p = os.path.join(repo, ".gitmodules")
    return [m.strip() for m in re.findall(r"^\s*path\s*=\s*(.+)$", _read(p), re.M)] if os.path.isfile(p) else []


def unity_projects(repo):
    """仓库里的 Unity 工程（相对路径，最多往下 3 层）。返回 (主仓库里的, 子模块里的)。"""
    subs, mine, theirs = submodules(repo), [], []
    for root, dirs, _ in os.walk(repo):
        rel = os.path.relpath(root, repo)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if os.path.isfile(os.path.join(root, "ProjectSettings", "ProjectVersion.txt")):
            posix = rel.replace(os.sep, "/")
            (theirs if any(posix == s or posix.startswith(s + "/") for s in subs) else mine).append(rel)
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")) if depth < 3 else []
    return mine, theirs


def _settings_map(text, key):
    """ProjectSettings.asset 里「键: 下一级映射」的一段。"""
    m = re.search(rf"^  {key}:[ ]*\r?\n((?:    \S.*\r?\n?)*)", text, re.M)
    return dict(re.findall(r"^    ([^:\r\n]+): *(.*?)\s*$", m[1], re.M)) if m else {}


def launcher_activity(unity):
    """自定义 AndroidManifest 里带 LAUNCHER 的 Activity；没有自定义清单返回 None。"""
    p = os.path.join(unity, "Assets", "Plugins", "Android", "AndroidManifest.xml")
    if not os.path.isfile(p):
        return None
    ns = "{http://schemas.android.com/apk/res/android}"
    try:
        for act in ET.parse(p).getroot().iter("activity"):
            if any(c.get(ns + "name") == "android.intent.category.LAUNCHER" for c in act.iter("category")):
                return act.get(ns + "name")
    except ET.ParseError:
        pass
    return None


def find_adapters(unity):
    """Assets 下实现了 IGameAdapter 的 .cs。"""
    out = []
    for root, dirs, files in os.walk(os.path.join(unity, "Assets")):
        dirs[:] = [d for d in dirs if not d.startswith(".") and not d.endswith("~")]
        for fn in files:
            if fn.endswith(".cs") and "Adapter" in fn:
                p = os.path.join(root, fn)
                if re.search(r"class\s+\w+\s*:[^{]*\bIGameAdapter\b", _read(p)):
                    out.append(p)
    return sorted(out)


def adapter_name(path):
    m = re.search(r'\bstring\s+Name\s*(?:=>|\{\s*get\s*(?:=>|\{\s*return))\s*"([^"]+)"', _read(path))
    return m[1] if m else None


def copy_scripts(repo):
    """会把 Packages / 脚本目录 / 程序集整批搬给别的工程的脚本：桥会被一起带过去，要人确认。返回 [(相对路径, 是否已处理桥)]。"""
    code, out = _git(repo, "ls-files", "*.sh", "*.bat", "*.ps1", "*.py", "*.cs")
    hits = []
    for rel in out.splitlines() if code == 0 else []:
        p = os.path.join(repo, rel)
        if rel.startswith("Tools/device_qa/") or "/ThirdParty/" in rel or "/Packages/" in rel or not os.path.isfile(p):
            continue
        is_cs = rel.endswith(".cs")
        if is_cs and "/Editor/" not in rel:
            continue
        text = _read(p)
        hit = "CompilationPipeline.GetAssemblies" in text if is_cs else \
            COPY_RE.search(text)
        if hit:
            hits.append((rel, "deviceqa" in text or "Game.AutoTest" in text or "AutoTest." in text))
    return hits


def scan(repo, unity=None, name=None):
    """只读探测。多个 Unity 工程又没指定时抛 SystemExit。"""
    mine, theirs = unity_projects(repo)
    if unity:
        unity = os.path.normpath(unity)
        if not os.path.isfile(os.path.join(repo, unity, "ProjectSettings", "ProjectVersion.txt")):
            raise SystemExit(f"{unity} 不是 Unity 工程（没有 ProjectSettings/ProjectVersion.txt）")
    elif len(mine) == 1:
        unity = mine[0]
    elif not mine:
        raise SystemExit(f"{repo} 里没找到 Unity 工程" + (f"（子模块里有 {theirs}，要用就加 --unity）" if theirs else ""))
    else:
        raise SystemExit(f"有多个 Unity 工程 {mine}，用 --unity 指定一个")
    u = os.path.join(repo, unity)
    ps = _read(os.path.join(u, "ProjectSettings", "ProjectSettings.asset")) if os.path.isfile(os.path.join(u, "ProjectSettings", "ProjectSettings.asset")) else ""
    mf = os.path.join(u, "Packages", "manifest.json")
    deps = json.loads(_read(mf)).get("dependencies", {}) if os.path.isfile(mf) else {}
    ids = _settings_map(ps, "applicationIdentifier")
    m = re.search(r"m_EditorVersion:\s*(\S+)", _read(os.path.join(u, "ProjectSettings", "ProjectVersion.txt")))
    obfuz = os.path.join(u, "ProjectSettings", "Obfuz.asset")
    adapters = find_adapters(u)
    if not name:   # 已接入过的项目：配置目录里唯一的项目层配置
        d = os.path.join(repo, "Tools", "device_qa", "profiles")
        names = []
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.endswith(".json"):
                try:
                    if json.loads(_read(os.path.join(d, fn))).get("package"):
                        names.append(fn[:-5])
                except (ValueError, AttributeError):
                    pass
        name = names[0] if len(names) == 1 else None
    return {
        "repo": repo, "unity": unity, "other_unity": theirs, "name": name,
        "unity_version": m[1] if m else None,
        "android_id": ids.get("Android"), "ios_id": ids.get("iPhone"),
        "activity": launcher_activity(u),
        "bridge": deps.get(BRIDGE_PKG), "bridge_embedded": os.path.isdir(os.path.join(u, "Packages", BRIDGE_PKG)),
        "adapters": adapters, "adapter": adapter_name(adapters[0]) if adapters else None,
        "hybridclr": os.path.isfile(os.path.join(u, "ProjectSettings", "HybridCLRSettings.asset")) or any("hybridclr" in k.lower() for k in deps),
        "obfuz": os.path.isfile(obfuz) and bool(re.search(r"buildPipelineSettings:\s*\n\s*enable: 1", _read(obfuz))),
        "dev_define": sorted(k for k, v in _settings_map(ps, "scriptingDefineSymbols").items() if "DEVELOPMENT_BUILD" in v.split(";")),
        "copy_scripts": copy_scripts(repo),
    }


def print_scan(s):
    yn = lambda b: "是" if b else "否"   # noqa: E731
    print(f"Unity 工程：{s['unity']}（{s['unity_version']}）" + (f"；子模块里还有 {', '.join(s['other_unity'])}，不接入" if s["other_unity"] else ""))
    print(f"包名：Android {s['android_id'] or '没读到'} / iOS {s['ios_id'] or '没读到'}；启动 Activity：{s['activity'] or '没有自定义清单，用 Unity 默认'}")
    print(f"桥包：{s['bridge'] or ('工程内嵌' if s['bridge_embedded'] else '未引用')}；适配器：{', '.join(os.path.relpath(p, s['repo']) for p in s['adapters']) or '没有'}")
    print(f"HybridCLR：{yn(s['hybridclr'])}；混淆（Obfuz）已启用：{yn(s['obfuz'])}")


# ---------------------------------------------------------------- 接入

class Steps:
    """记录做了什么；dry 时只说不做。"""

    def __init__(self, dry):
        self.dry = dry

    def do(self, msg, fn=None):
        print(("将要 " if self.dry else "✓ ") + msg)
        if fn and not self.dry:
            fn()

    @staticmethod
    def skip(msg):
        print("· " + msg)

    @staticmethod
    def warn(msg):
        print("⚠ " + msg)


def add_bridge(s, st):
    path = os.path.join(s["repo"], s["unity"], "Packages", "manifest.json")
    if s["bridge_embedded"]:
        return st.skip("桥包已内嵌在 Packages/ 下，不改 manifest")
    cur = s["bridge"]
    if cur and not ("?path=" in cur or "#bridge-" in cur):
        return st.skip(f"桥包已引用：{cur}")
    text = _raw(path)
    if cur:
        new = text.replace(json.dumps(cur), json.dumps(BRIDGE_URL), 1)
    else:
        m = re.search(r'"dependencies"\s*:\s*\{(\s*)(\}?)', text)
        if not m:
            return st.warn(f"{path} 里没有 dependencies，手工加桥包引用")
        line = f'"{BRIDGE_PKG}": "{BRIDGE_URL}"'
        if m[2]:   # 空的 dependencies
            new = text[:m.start(1)] + f"\n    {line}\n  " + text[m.start(2):]
        else:
            new = text[:m.end(1)] + line + "," + m[1] + text[m.end(1):]
    if json.loads(new)["dependencies"].get(BRIDGE_PKG) != BRIDGE_URL:
        return st.warn(f"没能安全改写 {path}，手工加：\"{BRIDGE_PKG}\": \"{BRIDGE_URL}\"")
    st.do("引用桥包（Packages/manifest.json）" if not cur else f"桥包引用从旧写法 {cur} 改为 #upm", lambda: _write(path, new))


def add_adapter(s, adapter, st):
    if s["adapters"]:
        return st.skip("已有适配器，不生成骨架")
    d = os.path.join(s["repo"], s["unity"], "Assets", "Scripts", f"AutoTest.{adapter}")
    if os.path.exists(d):
        return st.warn(f"{os.path.relpath(d, s['repo'])} 已存在但里面没找到 IGameAdapter，没有生成骨架")

    def make():
        cs = _read(os.path.join(SAMPLE, "MyGameAdapter.cs")).replace("MyGameAdapter", adapter + "Adapter")
        cs = cs.replace('Name => "MyGame"', f'Name => "{adapter}"')
        _write(os.path.join(d, adapter + "Adapter.cs"), cs)
        asm = _read(os.path.join(SAMPLE, "Game.AutoTest.MyGame.asmdef")).replace("Game.AutoTest.MyGame", "Game.AutoTest." + adapter)
        _write(os.path.join(d, f"Game.AutoTest.{adapter}.asmdef"), asm)
    st.do(f"生成适配器骨架 {os.path.relpath(d, s['repo'])}/（里面的 MyGame.* 反射路径要照项目改）", make)


def render_profile(s, name, package, adapter, extends):
    with open(os.path.join(HERE, "examples", "project-template.json"), encoding="utf-8") as f:
        text = f.read()
    text = text.replace("__NAME__", name).replace("__PACKAGE__", package).replace("__ADAPTER__", adapter)
    obj = json.loads(text)
    if s["activity"]:
        obj["android"]["activity"] = s["activity"]
    if s["ios_id"]:
        obj["ios"]["bundle_id"] = s["ios_id"]
    if s["unity"] != ".":
        obj["snippet"]["unity_project"] = s["unity"].replace(os.sep, "/")
    if extends:
        obj["extends"] = extends
    return jsonkeep.dumps_like(text, obj)


def framework_layers(profile_repo, src):
    """另一个项目 extends 的框架层配置文件：[(名字, 路径)]。"""
    d = os.path.join(profile_repo, src, "profiles")
    p = os.path.join(d, src + ".json")
    if not os.path.isfile(p):
        raise SystemExit(f"--sdk-from：配置仓库里没有 {p}")
    out = []
    for ext in json.loads(_read(p)).get("extends") or []:
        f = os.path.join(d, ext + ".json")
        if os.path.isfile(f):
            out.append((ext, f))
    return out


def _link(src, dst):
    try:
        os.symlink(src, dst, target_is_directory=True)
    except OSError:
        if not C.IS_WIN:
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", dst, src], check=True, capture_output=True)   # Windows 没有软链权限时用目录联接


def add_profile(s, a, name, package, adapter, st):
    repo = s["repo"]
    link = os.path.join(repo, "Tools", "device_qa", "profiles")
    target = link
    if a.profile_repo:
        pr = os.path.abspath(os.path.expanduser(a.profile_repo))
        if not os.path.isdir(os.path.join(pr, ".git")):
            raise SystemExit(f"--profile-repo 要给配置仓库的本机克隆目录：{pr}")
        target = os.path.join(pr, name, "profiles")
        marker = os.path.join(pr, name, P.ROOT_MARKER)
        if not os.path.exists(marker):
            st.do(f"配置仓库建 {name}/{P.ROOT_MARKER}", lambda: _write(marker, ""))
        register_project(pr, name, repo, st)
    elif a.sdk_from:
        raise SystemExit("--sdk-from 要和 --profile-repo 一起用")

    layers = framework_layers(pr, a.sdk_from) if a.sdk_from else []
    for ext, src in layers:
        dst = os.path.join(target, ext + ".json")
        if os.path.exists(dst):
            st.skip(f"框架层配置已存在：{dst}")
        else:
            st.do(f"拷框架层配置 {ext}.json（来自 {a.sdk_from}，SDK 版本可能不同，用自检核对）",
                  lambda src=src, dst=dst: (os.makedirs(target, exist_ok=True), shutil.copyfile(src, dst)))
    dst = os.path.join(target, name + ".json")
    if os.path.exists(dst):
        st.skip(f"项目配置已存在，不覆盖：{dst}")
    else:
        st.do(f"生成项目配置 {dst}", lambda: _write(dst, render_profile(s, name, package, adapter, [e for e, _ in layers])))
    feats = os.path.join(target, "features", name)
    if not os.path.isdir(feats) and not st.dry:
        os.makedirs(feats)

    if a.profile_repo:
        if os.path.realpath(link) == os.path.realpath(target) and os.path.lexists(link):
            st.skip("软链已指向配置仓库")
        elif os.path.lexists(link):
            st.warn(f"{link} 已存在且不指向 {target}，没有改；确认内容后手工换成软链")
        else:
            st.do(f"软链 Tools/device_qa/profiles → {target}", lambda: (os.makedirs(os.path.dirname(link), exist_ok=True), _link(target, link)))
    ignore = [os.path.join(s["unity"], "UserSettings", "DeviceQaPanel.json")]   # 桥面板的本机设置
    if a.profile_repo:
        ignore.append("Tools/device_qa/profiles")
    add_ignores(repo, ignore, st)


def register_project(pr, name, repo, st):
    """配置仓库有 projects.json 时登记一行（sync_tables.py / 找项目仓库路径用）。"""
    p = os.path.join(pr, "projects.json")
    if not os.path.isfile(p):
        return
    text = _raw(p)
    obj = json.loads(text)
    if any(x.get("name") == name for x in obj.get("projects", [])):
        return st.skip("projects.json 已登记")
    code, ref = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if code != 0:
        code, b = _git(repo, "branch", "--show-current")
        ref = "origin/" + (b or "main")
    obj.setdefault("projects", []).append({"name": name, "repo": repo, "ref": ref})
    st.do(f"projects.json 登记 {name}（{ref}，核对是不是日常开发分支）", lambda: _write(p, jsonkeep.dumps_like(text, obj)))


def add_ignores(repo, rels, st):
    miss = []
    for rel in rels:
        rel = os.path.normpath(rel).replace(os.sep, "/")
        if _git(repo, "check-ignore", "-q", "--no-index", rel)[0] == 1:
            miss.append("/" + rel)
    if not miss:
        return
    p = os.path.join(repo, ".gitignore")

    def write():
        text = _raw(p) if os.path.isfile(p) else ""
        nl = "\r\n" if "\r\n" in text else "\n"
        if text and not text.endswith("\n"):
            text += nl
        _write(p, text + "# device-qa：本机文件，不进仓库" + nl + nl.join(miss) + nl)
    st.do(f".gitignore 加 {', '.join(miss)}", write)


def mcp_state(repo, agent="claude"):
    """在项目目录里看 MCP 是否已注册：None 没有这个命令 / False 未注册 / True。"""
    exe = shutil.which(agent)
    if not exe:
        return None
    try:
        return subprocess.run([exe, "mcp", "get", "device-qa"], cwd=repo, capture_output=True, **C.TEXT, timeout=60).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def register_mcp(repo, agent, st):
    state = mcp_state(repo, agent)
    argv = [agent, "mcp", "add", "device-qa"] + (["-s", "local"] if agent == "claude" else []) + ["--", sys.executable, os.path.join(HERE, "mcp_server.py")]
    if state is None:
        return st.warn(f"没有 {agent} 命令，没注册 MCP")
    if state:
        return st.skip(f"{agent} 已注册 device-qa")

    def add():
        r = subprocess.run([shutil.which(agent), *argv[1:]], cwd=repo, capture_output=True, **C.TEXT, timeout=60)
        if r.returncode != 0:
            st.warn(f"注册失败：{(r.stderr or r.stdout).strip()}")
    st.do(f"给 {agent} 注册 MCP device-qa（重开会话后生效）", add)


# ---------------------------------------------------------------- 检查

def check(s, name=None):
    """逐项核对接入是否完整。返回 [(状态, 项, 说明)]，状态：ok / fail 没做或做错 / warn 要人确认。只读。"""
    repo, u = s["repo"], os.path.join(s["repo"], s["unity"])
    out = []

    def add(ok, item, good, bad="", state="fail"):
        out.append(("ok" if ok else state, item, good if ok else bad))

    # 桥包
    add(bool(s["bridge"] or s["bridge_embedded"]), "桥包引用", s["bridge"] or "工程内嵌", "Packages/manifest.json 没引用桥包")
    if s["bridge"]:
        lp = os.path.join(u, "Packages", "packages-lock.json")
        lock = (json.loads(_read(lp)).get("dependencies", {}) if os.path.isfile(lp) else {}).get(BRIDGE_PKG) or {}
        same = lock.get("version") == s["bridge"]
        add(same, "桥包锁定", f"hash {str(lock.get('hash'))[:10]}", "packages-lock.json 还没有这个版本的桥包：跑 unity_verify.py 或打开一次 Unity")

    # 适配器
    ad = s["adapters"][0] if s["adapters"] else None
    add(bool(ad), "适配器", os.path.relpath(ad, repo) if ad else "", "Assets 下没有实现 IGameAdapter 的 *Adapter*.cs")
    if len(s["adapters"]) > 1:
        out.append(("warn", "适配器", "找到多个 IGameAdapter 实现：" + "、".join(os.path.relpath(p, repo) for p in s["adapters"])))
    if ad:
        text = _read(ad)
        add("AlwaysLinkAssembly" in text and "Preserve" in text, "适配器防裁剪", "AlwaysLinkAssembly + Preserve", "缺 [assembly: AlwaysLinkAssembly] 或 [Preserve]，真机上可能被裁掉")
        add(not re.search(r'"MyGame\.', text), "适配器已填写", "没有骨架占位", "还留着骨架里的 MyGame.* 反射路径，照项目代码改")
        asms = [f for f in os.listdir(os.path.dirname(ad)) if f.endswith(".asmdef")]
        if not asms:
            add(False, "适配器 asmdef", "", "适配器目录里没有 asmdef，会被编进游戏程序集和 Release 包")
        else:
            d = json.loads(_read(os.path.join(os.path.dirname(ad), asms[0])))
            bad = []
            if not str(d.get("name", "")).startswith("Game.AutoTest."):
                bad.append("名字要以 Game.AutoTest. 开头（出包门禁按它识别）")
            if CONSTRAINT not in (d.get("defineConstraints") or []):
                bad.append(f"defineConstraints 缺 {CONSTRAINT}")
            refs = [r for r in d.get("references") or [] if r != "Game.AutoTest" and not r.startswith("GUID:")]
            if refs and s["hybridclr"]:
                bad.append(f"引用了 {refs}，热更项目出包会失败，改用 AutoTest.Reflect")
            add(not bad, "适配器 asmdef", d.get("name"), "；".join(bad))

    # 项目配置
    prof_dir = os.path.join(repo, "Tools", "device_qa", "profiles")
    path = os.path.join(prof_dir, f"{name}.json") if name else None
    if not path or not os.path.isfile(path):   # 项目仓库里没有，看本机配置仓库里有没有同名或同包名的
        hit = [p for p in P.list_projects() if not p.get("error") and (p["name"] == name or (not name and p.get("package") == s["android_id"]))]
        path = hit[0]["path"] if len(hit) == 1 else None
        if path:
            out.append(("warn", "项目配置位置", "用的是配置仓库里的，项目仓库没有软链，配置表会读快照：给 --profile-repo 重跑可补上"))
    if not path:
        add(False, "项目配置", "", f"{prof_dir} 和本机配置仓库里都没有；第一次接入用 --name 指定项目名")
    else:
        try:
            prof = P.load(path)
            add(True, "项目配置", path)
        except Exception as e:  # noqa: BLE001
            prof = None
            add(False, "项目配置", "", f"加载失败：{e}")
        if prof:
            _check_profile(s, prof, add, out)
        if os.path.islink(prof_dir):
            add(_git(repo, "check-ignore", "-q", "Tools/device_qa/profiles")[0] == 0, "软链已忽略", "Tools/device_qa/profiles", ".gitignore 缺 /Tools/device_qa/profiles")

    # 出包与旁路
    add(not s["dev_define"], "Release 宏", "Player Settings 没写死 DEVELOPMENT_BUILD", f"{s['dev_define']} 的宏里写死了 DEVELOPMENT_BUILD，Release 包会带上桥")
    add(not s["obfuz"], "混淆", "没启用 Obfuz", "启用了 Obfuz：带桥的包要关混淆，或给反射用到的类型加白名单", "warn")
    for rel, handled in s["copy_scripts"]:
        add(handled, "搬运脚本", f"{rel} 已处理测试桥", f"{rel} 会批量拷贝包 / 脚本 / 程序集，确认是否要排除桥包和 AutoTest.* 目录", "warn")

    # 本机
    m = mcp_state(repo)
    if m is not None:
        add(m, "MCP 注册", "claude 已注册", "在项目目录里没注册：init_project.py 加 --register claude", "warn")
    sk = os.path.join(repo, ".claude", "skills", "feature-brief-draft")
    add(os.path.isdir(sk), "需求情报 skill", "feature-brief-draft 已安装", "没装：init_project.py 加 --skill feature-brief-draft", "warn")
    return out


def _check_profile(s, prof, add, out):
    text = json.dumps({k: prof.get(k) for k in ("probes", "ui")}, ensure_ascii=False)
    add("MyGame." not in text and bool(prof.get("probes")), "配置探针", f"{len(prof.get('probes') or {})} 个", "probes 还是模板示例，照项目改")
    add(bool((prof.get("ui") or {}).get("views")), "配置清场规则", "已写 ui 段", "没写 ui 段，qa_settle（清场）用不了", "warn")
    if s["android_id"]:
        add(prof.get("package") == s["android_id"], "包名", s["android_id"], f"配置是 {prof.get('package')}，工程是 {s['android_id']}")
    if s["adapter"]:
        want = (prof.get("bridge") or {}).get("adapter")
        add(want == s["adapter"], "适配器名", want, f"配置 bridge.adapter 是 {want}，适配器 Name 是 {s['adapter']}，会连不上")
    base = P.config_base(prof)
    if not base or not os.path.isdir(base):
        return add(False, "配置表目录", "", f"config_tables 指向的目录不存在：{base}")
    idx, dup = P._config_index(base)
    add(bool(idx), "配置表目录", f"{len(idx)} 张表", f"{base} 下没有 JSON")
    if dup:
        out.append(("warn", "配置表重名", f"{'、'.join(sorted(dup))} 在不同子目录里重名，查表要写 子目录/表名，如 {next(k for k in sorted(idx) if '/' in k)}"))


def print_check(items):
    mark = {"ok": "✓", "fail": "✗", "warn": "⚠"}
    for state, item, note in items:
        print(f"{mark[state]} {item}：{note}")
    n = {k: sum(1 for x in items if x[0] == k) for k in mark}
    print(f"\n通过 {n['ok']}，未完成 {n['fail']}，要人确认 {n['warn']}")
    return n["fail"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", help="项目仓库根目录")
    ap.add_argument("--name", help="项目名（配置文件名、session_open 的 project 参数），小写字母数字；已接入过的可省略")
    ap.add_argument("--package", help="Android 包名，默认从工程读")
    ap.add_argument("--adapter", help="适配器名，默认取已有适配器的 Name，没有就用项目名")
    ap.add_argument("--unity", help="Unity 工程子目录（有多个时指定）")
    ap.add_argument("--profile-repo", help="公共配置仓库的本机克隆目录；给了就把配置放那里，项目仓库里软链过去")
    ap.add_argument("--sdk-from", metavar="项目", help="从配置仓库的另一个项目拷框架层配置")
    ap.add_argument("--skill", action="append", metavar="名字", help="安装配套 skill（可重复；all = 全部）")
    ap.add_argument("--register", action="append", choices=["claude", "codex"], help="注册 MCP（可重复）")
    ap.add_argument("--config-only", action="store_true", help="只生成项目配置，不改 Unity 工程")
    ap.add_argument("--dry-run", action="store_true", help="只显示探测结果和将要做的事")
    ap.add_argument("--check", action="store_true", help="只检查接入是否完整")
    a = ap.parse_args(argv)

    repo = os.path.abspath(os.path.expanduser(a.repo))
    if not os.path.isdir(repo) or _git(repo, "rev-parse", "--show-toplevel")[0] != 0:
        raise SystemExit(f"不是 git 仓库：{repo}")
    s = scan(repo, a.unity, a.name)
    print_scan(s)
    print()
    name = s["name"]
    if a.check:
        sys.exit(1 if print_check(check(s, name)) else 0)
    if not name:
        raise SystemExit("第一次接入要给 --name（小写字母数字）")
    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise SystemExit(f"项目名只能是小写字母、数字、下划线：{name}")
    package = a.package or s["android_id"] or s["ios_id"]
    if not package:
        raise SystemExit("工程里没读到包名，用 --package 指定")
    adapter = a.adapter or s["adapter"] or name
    if not re.fullmatch(r"[A-Za-z_]\w*", adapter):
        raise SystemExit(f"适配器名要能当 C# 类名：{adapter}")

    st = Steps(a.dry_run)
    if not a.config_only:
        add_bridge(s, st)
        add_adapter(s, adapter, st)
    add_profile(s, a, name, package, adapter, st)
    if a.skill:
        target = os.path.join(repo, ".claude", "skills")

        def skills():
            import qa_setup
            os.makedirs(target, exist_ok=True)
            for n, msg in qa_setup.install_skills(target, None if "all" in a.skill else a.skill):
                print(f"    {n}：{msg}")
        st.do(f"安装 skill：{', '.join(a.skill)}", skills)
    for agent in a.register or []:
        register_mcp(repo, agent, st)
    if a.dry_run:
        return
    print("\n—— 检查 ——")
    print_check(check(scan(repo, s["unity"], name), name))
    py = "py" if C.IS_WIN else "python3"
    print(f"\n下一步：照 docs/00-AI安装指南.md 第 2 步填适配器和配置，再跑\n"
          f"  {py} {os.path.join(HERE, 'init_project.py')} {repo} --check\n"
          f"  {py} {os.path.join(HERE, 'unity_verify.py')} {repo}      # 编译 + 编辑器里自检，不需要手机")


if __name__ == "__main__":
    main()
