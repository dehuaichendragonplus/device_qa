#!/usr/bin/env python3
"""发版检查：包里 / 真机上有没有自动化测试桥（docs/08 红线：Release 包不得含 Game.AutoTest* 与 27183 监听）。

    python3 <device-qa>/release_scan.py 包.apk|包.ipa|包.aab [--all] [--expect-hit]
    python3 <device-qa>/release_scan.py --device [--serial X]

包扫描：在 IL2CPP 的 global-metadata.dat（AOT 程序集的类型名都在里面；Game.AutoTest 与适配器都是 AOT，不在 HybridCLR 热更列表）
和 libil2cpp / UnityFramework 里找 "Game.AutoTest" / "AutoTestBridge"；顺带扫包内的 .dll / .bytes（热更 DLL 未压缩时能看到）。
--all 扫包内全部文件（慢；被 LZ4 压缩的 AssetBundle 里的字符串看不到，这是已知盲区）。
--device：读真机 /proc/net/tcp*（退回 netstat），看 127.0.0.1:27183（0x6A1F）有没有 LISTEN。
退出码：0 干净；1 命中；2 出错。--expect-hit（扫 AI / Debug 包验证扫描有效）时反过来：命中 0、没命中 1。
"""
import argparse
import os
import re
import subprocess
import sys
import zipfile
import compat as C  # noqa: E402

MARKERS = [b"Game.AutoTest", b"AutoTestBridge"]
PORT = 27183
KEY_FILES = re.compile(r"(global-metadata\.dat$|libil2cpp\.so$|/UnityFramework$|GameAssembly|\.dll$|\.dll\.bytes$|\.bytes$)")
CHUNK = 8 * 1024 * 1024


def scan_stream(f):
    hits, tail = set(), b""
    keep = max(len(m) for m in MARKERS) - 1
    while True:
        buf = f.read(CHUNK)
        if not buf:
            return hits
        data = tail + buf
        for m in MARKERS:
            if m in data:
                hits.add(m.decode())
        tail = data[-keep:]


def scan_package(path, scan_all=False):
    """返回 ({文件: [命中标记]}, 扫过的关键文件数, 是否找到 global-metadata)。"""
    found, scanned, saw_meta = {}, 0, False
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        inner = [n for n in names if n.endswith((".apk",)) and n.count("/") <= 1]   # .apks / 套娃包
        for n in names:
            if n.endswith("/"):
                continue
            if not scan_all and not KEY_FILES.search(n):
                continue
            if n.endswith("global-metadata.dat"):
                saw_meta = True
            scanned += 1
            with z.open(n) as f:
                h = scan_stream(f)
            if h:
                found[n] = sorted(h)
        for n in inner:
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=".apk") as tmp:
                tmp.write(z.read(n))
                tmp.flush()
                f2, s2, m2 = scan_package(tmp.name, scan_all)
            found.update({f"{n}!{k}": v for k, v in f2.items()})
            scanned += s2
            saw_meta = saw_meta or m2
    return found, scanned, saw_meta


def scan_device(serial=None):
    """返回 (是否在监听, 证据行)。"""
    adb = ["adb"] + (["-s", serial] if serial else [])
    hexport = f":{PORT:04X}"
    lines = []
    for p in ("/proc/net/tcp", "/proc/net/tcp6"):
        r = subprocess.run(adb + ["shell", "cat", p], capture_output=True, **C.TEXT, timeout=30)
        for ln in r.stdout.splitlines()[1:]:
            cols = ln.split()
            if len(cols) > 3 and cols[1].upper().endswith(hexport) and cols[3] == "0A":
                lines.append(f"{p}: {ln.strip()}")
    if not lines:
        r = subprocess.run(adb + ["shell", "netstat", "-ltn"], capture_output=True, **C.TEXT, timeout=30)
        lines = [ln.strip() for ln in r.stdout.splitlines() if f":{PORT}" in ln and "LISTEN" in ln]
    return bool(lines), lines


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", nargs="?")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--device", action="store_true")
    ap.add_argument("--serial")
    ap.add_argument("--expect-hit", action="store_true")
    a = ap.parse_args()
    if not a.package and not a.device:
        ap.error("给包路径或 --device")
    hit = False
    try:
        if a.package:
            found, scanned, saw_meta = scan_package(a.package, a.all)
            print(f"包：{os.path.basename(a.package)}，扫了 {scanned} 个文件" + ("" if saw_meta else "（⚠ 没找到 global-metadata.dat：不是 IL2CPP 包或包结构变了，结论不可靠）"))
            for n, ms in sorted(found.items()):
                print(f"  命中 {n}：{', '.join(ms)}")
            hit = hit or bool(found)
            if not saw_meta and not found:
                print("无法确认包里没有桥。")
                sys.exit(2)
        if a.device:
            listening, ev = scan_device(a.serial)
            print(f"真机 127.0.0.1:{PORT}：" + ("在监听" if listening else "没有监听"))
            for ln in ev:
                print("  " + ln)
            hit = hit or listening
    except (OSError, zipfile.BadZipFile, subprocess.SubprocessError) as e:
        print("出错：", e)
        sys.exit(2)
    if a.expect_hit:
        print("结论：" + ("命中（预期命中，扫描有效）" if hit else "没命中，但预期应命中——扫描可能失效"))
        sys.exit(0 if hit else 1)
    print("结论：" + ("❌ 含自动化测试桥，不能发版" if hit else "✅ 未发现自动化测试桥"))
    sys.exit(1 if hit else 0)


if __name__ == "__main__":
    main()
