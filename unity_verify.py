#!/usr/bin/env python3
"""接入后在本机用 Unity 验证，不需要手机，也不用人点 Unity：

    python3 unity_verify.py <项目仓库>                 # 编译 + Play Mode 自检（默认两步都做）
    python3 unity_verify.py <项目仓库> --compile-only  # 只拉包、编译
    python3 unity_verify.py <项目仓库> --keep-open     # 自检完不关编辑器，接着手工试（qa.py --editor …）

第一步（批处理模式）：拉桥包、生成 .meta、编译；查 error CS、packages-lock.json、Game.AutoTest* 程序集。
第二步：打开编辑器进 Play Mode，等桥监听、游戏就绪，跑一遍 doctor（配置里每个表达式求值），然后关掉自己打开的编辑器。
工程已经在别的编辑器里打开时不重复打开，也不会关它：桥已在监听就直接自检，否则提示人进一次 Play Mode。

游戏会真的启动并连它编辑器里配的服务器（登录、可能扣体力 / 写存档），只在测试服上用。
退出码：0 通过；1 没通过；2 环境问题（找不到 Unity、端口被占、游戏卡在登录 / 隐私协议）。
"""
import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bridge as B  # noqa: E402
import compat as C  # noqa: E402
import init_project as I  # noqa: E402


def env_fail(msg):
    print("✗ " + msg)
    sys.exit(2)


def find_unity(version, given=None):
    """和工程版本完全一致的 Unity（换版本会升级工程文件）。"""
    cands = [given, os.environ.get("UNITY_PATH")]
    if C.IS_WIN:
        cands += [os.path.join(os.environ.get(v, d), "Unity", "Hub", "Editor", version, "Editor", "Unity.exe")
                  for v, d in (("ProgramFiles", r"C:\Program Files"),)]
    else:
        cands.append(f"/Applications/Unity/Hub/Editor/{version}/Unity.app/Contents/MacOS/Unity")
    for c in cands:
        if not c:
            continue
        if c.endswith(".app"):
            c = os.path.join(c, "Contents", "MacOS", "Unity")
        if os.path.isfile(c):
            return c
    return None


def opened_by(unity_dir):
    """工程是不是已被编辑器打开：返回进程号（Windows 上只知道开没开，返回 True）；没打开返回 None。"""
    if C.IS_WIN:
        lock = os.path.join(unity_dir, "Temp", "UnityLockfile")
        try:
            if os.path.isfile(lock):
                os.remove(lock)   # 编辑器开着时删不掉
            return None
        except OSError:
            return True
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, **C.TEXT).stdout
    return match_editor(out, unity_dir)


def match_editor(ps_text, unity_dir):
    want = os.path.realpath(unity_dir).rstrip("/").lower()
    for line in ps_text.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if "Unity.app/Contents/MacOS/Unity" not in cmd or "AssetImportWorker" in cmd:
            continue
        m = re.search(r"-projectpath\s+(.+?)(?=\s+-\w|$)", cmd, re.I)
        if m and os.path.realpath(m[1].strip().strip('"')).rstrip("/").lower() == want:
            return int(pid)
    return None


def listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def scan_log(path):
    """编辑器日志里的编译 / 拉包错误（去重）。"""
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    errs = re.findall(r"^.*(?:error CS\d+|An error occurred while resolving packages|\[Package Manager\].*(?:rror|failed)).*$", text, re.M)
    return list(dict.fromkeys(e.strip()[:300] for e in errs))


def compile_project(exe, unity_dir, log, timeout):
    print(f"编译中（批处理模式，第一次要导入资源会比较久）…日志 {log}", flush=True)
    try:
        r = subprocess.run([exe, "-batchmode", "-nographics", "-quit", "-projectPath", unity_dir, "-logFile", log],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        env_fail(f"{timeout} 秒没编译完，看日志 {log}；资源多的工程加大 --timeout")
    errs = scan_log(log)
    for e in errs[:20]:
        print("✗ " + e)
    if r.returncode != 0 and not errs:
        print(f"✗ Unity 退出码 {r.returncode}，看日志 {log}")
    dlls = os.path.join(unity_dir, "Library", "ScriptAssemblies")
    names = sorted(f for f in os.listdir(dlls) if f.startswith("Game.AutoTest") and f.endswith(".dll")) if os.path.isdir(dlls) else []
    ok = r.returncode == 0 and not errs and "Game.AutoTest.dll" in names and len(names) >= 2
    print(("✓ 编译通过，" if ok else "✗ 编译没通过，") + f"测试程序集：{', '.join(names) or '没有'}")
    return ok


def first_scene(unity_dir):
    p = os.path.join(unity_dir, "ProjectSettings", "EditorBuildSettings.asset")
    m = re.search(r"- enabled: 1\s*\n\s*path: (.+)", I._read(p)) if os.path.isfile(p) else None
    return m[1].strip() if m else None


class StartScene:
    """编辑器启动时打开的是上次的场景（Library/LastSceneManagerSetup.txt）。临时换成出包的第一个场景，结束后还原。"""

    def __init__(self, unity_dir):
        self.path = os.path.join(unity_dir, "Library", "LastSceneManagerSetup.txt")
        self.scene = first_scene(unity_dir)
        self.old = None

    def __enter__(self):
        if self.scene:
            self.old = I._raw(self.path) if os.path.isfile(self.path) else None
            I._write(self.path, f"sceneSetups:\n- path: {self.scene}\n  isLoaded: 1\n  isActive: 1\n  isSubScene: 0\n")
        return self

    def __exit__(self, *_):
        if self.old is not None:
            I._write(self.path, self.old)


def stop(proc):
    if proc.poll() is not None:
        return
    proc.terminate() if C.IS_WIN else proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(60)
    except subprocess.TimeoutExpired:
        proc.kill()


def doctor(name, port, ready_s):
    import qa
    try:
        q = qa.QA.connect_editor(name, port=port, wait_s=30)
    except Exception as e:  # noqa: BLE001
        print(f"✗ 连编辑器的桥失败：{e}")
        return False
    ping = q.br.call("ping")
    print(f"✓ 桥 {ping.get('bridge')}，适配器 {ping.get('adapter')}，能力 {len(ping.get('features') or [])} 项")
    try:
        q.br.wait_ready(timeout_s=ready_s)
    except TimeoutError:
        env_fail(f"{ready_s} 秒没就绪，停在 {json.dumps(q.br.state(), ensure_ascii=False)[:400]}；"
                 "停在登录 / 隐私协议要人手工过一次，停在主界面就是适配器 IsReady 写得不对")
    print("✓ 游戏就绪：" + json.dumps(q.br.state(), ensure_ascii=False)[:600])
    bad = 0
    for item, ok, note in q.doctor():
        bad += not ok
        print(f"{'✓' if ok else '✗'} {item}：{note}")
    return not bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", help="项目仓库根目录")
    ap.add_argument("--name", help="项目名，默认从项目仓库的配置认")
    ap.add_argument("--unity", help="Unity 工程子目录（有多个时指定）")
    ap.add_argument("--unity-path", help="Unity 可执行文件（默认按工程版本在 Unity Hub 目录里找，也可设 UNITY_PATH）")
    ap.add_argument("--compile-only", action="store_true", help="只编译，不进 Play Mode")
    ap.add_argument("--skip-compile", action="store_true", help="跳过批处理编译，直接进 Play Mode")
    ap.add_argument("--keep-open", action="store_true", help="自检完不关编辑器")
    ap.add_argument("--timeout", type=int, default=1800, help="每次打开 Unity 最多等多少秒（默认 1800）")
    ap.add_argument("--ready", type=int, default=180, help="Play Mode 里等游戏就绪的秒数（默认 180）")
    a = ap.parse_args(argv)

    repo = os.path.abspath(os.path.expanduser(a.repo))
    s = I.scan(repo, a.unity, a.name)
    name, unity_dir = s["name"], os.path.join(repo, s["unity"])
    if not name and not a.compile_only:
        env_fail("认不出项目名，用 --name 指定（要先用 init_project.py 生成配置）")
    os.chdir(repo)   # 按项目仓库找配置
    cfg = os.path.join(unity_dir, "ProjectSettings", "DeviceQaBridge.json")
    port = (json.loads(I._read(cfg)).get("port") if os.path.isfile(cfg) else None) or B.PORT

    if opened_by(unity_dir):
        print("· 这个工程已经在 Unity 里打开，不再另开")
        if a.compile_only:
            env_fail("工程开着没法批处理编译：切到 Unity 窗口等它编译完，看 Console 有没有报错；或关掉编辑器再跑")
        if not listening(port):
            env_fail("桥没在监听：切到 Unity 窗口等编译完、进 Play Mode，再跑一次本命令")
        sys.exit(0 if doctor(name, port, a.ready) else 1)

    exe = find_unity(s["unity_version"], a.unity_path)
    if not exe:
        env_fail(f"没找到 Unity {s['unity_version']}，用 --unity-path 或环境变量 UNITY_PATH 指定")
    logs = tempfile.mkdtemp(prefix="device_qa_unity_")
    if not a.skip_compile and not compile_project(exe, unity_dir, os.path.join(logs, "compile.log"), a.timeout):
        sys.exit(1)
    if a.compile_only:
        return
    if listening(port):
        env_fail(f"端口 {port} 已被占用（别的工程在 Play Mode，或 adb 转发到了手机），先让出来")
    log = os.path.join(logs, "play.log")
    print(f"打开编辑器进 Play Mode…日志 {log}", flush=True)
    with StartScene(unity_dir):
        proc = subprocess.Popen([exe, "-projectPath", unity_dir, "-logFile", log, "-executeMethod", "UnityEditor.EditorApplication.EnterPlaymode"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            deadline = time.time() + a.timeout
            while not listening(port):
                if proc.poll() is not None:
                    env_fail(f"编辑器自己退出了（退出码 {proc.returncode}），看日志 {log}")
                if time.time() > deadline:
                    env_fail(f"{a.timeout} 秒桥还没监听，看日志 {log}")
                time.sleep(3)
            ok = doctor(name, port, a.ready)
        finally:
            if a.keep_open:
                print(f"· 编辑器没关（进程 {proc.pid}），接着可以用 qa.py --profile {name} --editor <命令>")
            else:
                stop(proc)
    print("\n" + ("✓ 编辑器自检通过，真机和出包还要另外验" if ok else "✗ 有失败项，按提示改配置或适配器后重跑"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
