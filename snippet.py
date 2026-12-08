#!/usr/bin/env python3
"""档 2 代码片段（桥 1.5 `exec`，见 docs/05）：Mac 上用 dotnet 把一段 C# 编成唯一名字的 DLL，经桥推到真机，
由 HybridCLR `Assembly.Load` 后调 `Snippet.Run(object input)`，返回值转成 JSON 树。

片段两种写法：
  1. 方法体："return GameObject.FindObjectsOfType<Camera>().Length;"
     （没有 return 时自动补 return null；input 参数名就是 input）
  2. 完整文件：自己写 `public static class Snippet { public static object Run(object input) { … } }`，可带 using / 辅助类型。

引用：Unity 版本从 ProjectSettings/ProjectVersion.txt 读；平台托管 DLL（Android / iOS 的 il2cpp Managed）、
工程 Library/ScriptAssemblies（去掉 Editor / Tests）、Library/PackageCache 里对应平台的运行时 DLL 全部自动收集。
profile 可选 snippet: {unity_project, platform, usings, exclude}。

限制（照实写进报告）：引用的是编辑器编出的程序集——片段调了只在编辑器里存在的成员，真机会 MissingMethodException；
混淆打开后按原名引用会失效（项目出包开了混淆时片段要用混淆后的名字）；冷门 AOT 泛型可能失败；纯 IL2CPP（无 HybridCLR）返回 unsupported。
只进 Debug / AI 包——它就是远程代码执行。
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile as P  # noqa: E402
import compat as C  # noqa: E402

DOTNET = shutil.which("dotnet") or (os.path.expandvars(r"%ProgramFiles%\dotnet\dotnet.exe") if C.IS_WIN else "/usr/local/share/dotnet/dotnet")
DEFAULT_USINGS = ["System", "System.Linq", "System.Collections", "System.Collections.Generic", "UnityEngine"]
WORK_DIR = os.path.join(os.path.expanduser("~"), ".cache", "device_qa_snippets")


class SnippetError(Exception):
    pass


def _unity_project(prof):
    """Unity 工程目录：profile.snippet.unity_project（相对项目根）；没写就在项目根及其一级子目录里找 ProjectSettings/ProjectVersion.txt。"""
    root = P.project_root(prof)
    rel = (prof.get("snippet") or {}).get("unity_project")
    marker = os.path.join("ProjectSettings", "ProjectVersion.txt")
    if rel:
        cands = [rel if os.path.isabs(rel) else os.path.join(root, rel)]
    else:
        cands = [root] + sorted(os.path.join(root, d) for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
    for p in cands:
        if os.path.isfile(os.path.join(p, marker)):
            return p
    raise SnippetError(f"在 {cands[0] if rel else root} 找不到 Unity 工程（没有 {marker}）；在 profile.snippet.unity_project 里指定（相对项目根）")


def _unity_managed(project, platform):
    ver = None
    with open(os.path.join(project, "ProjectSettings", "ProjectVersion.txt"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("m_EditorVersion:"):
                ver = line.split(":", 1)[1].strip()
    roots = [f"/Applications/Unity/Hub/Editor/{ver}", f"/Applications/Unity {ver}", "/Applications/Unity"]
    sub = {"android": "PlaybackEngines/AndroidPlayer/Variations/il2cpp/Managed",
           "ios": "PlaybackEngines/iOSSupport/Variations/il2cpp/Managed"}[platform]
    for r in roots:
        d = os.path.join(r, sub)
        if os.path.isdir(d):
            return d
    raise SnippetError(f"找不到 Unity {ver} 的 {platform} 托管 DLL（查过 {roots}，子目录 {sub}）")


def collect_refs(prof, platform="android"):
    """返回 {程序集名: 路径}，同名只留第一个（优先级：Unity 平台 DLL > 工程程序集 > 包里的平台 DLL）。"""
    cfg = prof.get("snippet") or {}
    project = _unity_project(prof)
    exclude = re.compile(cfg.get("exclude") or r"(Editor|Tests?|TestRunner|nunit|Harmony|Mono\.Cecil|Game\.AutoTest)", re.I)
    refs = {}

    def add(path):
        name = os.path.splitext(os.path.basename(path))[0]
        if name in refs or exclude.search(name) or exclude.search(path.replace(project, "")):
            return
        refs[name] = path

    for p in sorted(glob.glob(os.path.join(_unity_managed(project, platform), "*.dll"))):
        add(p)
    sa = os.path.join(project, "Library", "ScriptAssemblies")
    if not os.path.isdir(sa):
        raise SnippetError(f"{sa} 不存在：先用 Unity 打开一次工程让它编出程序集")
    for p in sorted(glob.glob(os.path.join(sa, "*.dll"))):
        add(p)
    plat = {"android": "Android", "ios": "iOS"}[platform]
    pc = os.path.join(project, "Library", "PackageCache")
    for p in sorted(glob.glob(os.path.join(pc, "*", "**", "*.dll"), recursive=True)):
        parts = p.split(os.sep)
        if "Editor" in parts:
            continue
        runtime_dirs = [x for x in parts if x in ("Android", "iOS", "StandaloneOSX", "StandaloneWindows", "WebGL")]
        if runtime_dirs and plat not in runtime_dirs:
            continue
        add(p)
    return refs


def wrap(code, usings):
    if re.search(r"\bclass\s+Snippet\b", code):
        return code
    body = code.strip()
    if not re.search(r"\breturn\b", body):
        body += "\nreturn null;"
    head = "".join(f"using {u};\n" for u in usings)
    return f"{head}\npublic static class Snippet\n{{\n    public static object Run(object input)\n    {{\n{body}\n    }}\n}}\n"


def compile_snippet(code, prof, platform="android"):
    """编译，返回 (dll 字节, 程序集名)。编译错误抛 SnippetError（带编译器输出，行号对应包装后的源码）。"""
    usings = DEFAULT_USINGS + list((prof.get("snippet") or {}).get("usings") or [])
    src = wrap(code, usings)
    name = "Snippet_" + time.strftime("%H%M%S") + "_" + uuid.uuid4().hex[:8]   # 每次唯一：同名程序集重复 Load 会冲突
    os.makedirs(WORK_DIR, exist_ok=True)
    d = tempfile.mkdtemp(prefix=name + "_", dir=WORK_DIR)
    refs = collect_refs(prof, platform)
    items = "\n".join(f'    <Reference Include="{n}"><HintPath>{p}</HintPath><Private>false</Private></Reference>' for n, p in refs.items())
    csproj = f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>netstandard2.1</TargetFramework>
    <AssemblyName>{name}</AssemblyName>
    <LangVersion>9.0</LangVersion>
    <Nullable>disable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <GenerateDocumentationFile>false</GenerateDocumentationFile>
    <NoWarn>CS1701;CS1702;CS0618;MSB3277;MSB3243</NoWarn>
    <EnableDefaultCompileItems>false</EnableDefaultCompileItems>
    <AllowUnsafeBlocks>true</AllowUnsafeBlocks>
  </PropertyGroup>
  <ItemGroup><Compile Include="Snippet.cs" /></ItemGroup>
  <ItemGroup>
{items}
  </ItemGroup>
</Project>
"""
    with open(os.path.join(d, "snippet.csproj"), "w", encoding="utf-8") as f:
        f.write(csproj)
    with open(os.path.join(d, "Snippet.cs"), "w", encoding="utf-8") as f:
        f.write(src)
    r = subprocess.run([DOTNET, "build", "-c", "Release", "-nologo", "-v", "q", "-o", os.path.join(d, "out")],
                       cwd=d, capture_output=True, **C.TEXT, timeout=300)
    dll = os.path.join(d, "out", name + ".dll")
    if r.returncode != 0 or not os.path.isfile(dll):
        errs = [ln for ln in (r.stdout + r.stderr).splitlines() if "error" in ln]
        raise SnippetError("编译失败（行号对应包装后的源码 " + os.path.join(d, "Snippet.cs") + "）：\n" + "\n".join(errs[:30] or [r.stdout[-3000:]]))
    with open(dll, "rb") as f:
        data = f.read()
    shutil.rmtree(d, ignore_errors=True)
    return data, name


def run(br, code, input=None, profile_name=None, prof=None, platform="android", depth=3):
    prof = prof or P.load(P.require_project(profile_name))
    data, name = compile_snippet(code, prof, platform)
    res = br.exec_dll(data, entry="Snippet.Run", input=input, depth=depth)
    res["compiled"] = name
    return res


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="只编译不执行（检查片段能否编过）；执行用 qa.py snippet")
    ap.add_argument("code")
    ap.add_argument("--profile", help="项目名；不给就用 DEVICE_QA_PROJECT，或唯一能找到的项目")
    ap.add_argument("--platform", default="android", choices=["android", "ios"])
    a = ap.parse_args()
    src = open(a.code, encoding="utf-8").read() if os.path.isfile(a.code) else a.code
    b, n = compile_snippet(src, P.load(P.require_project(a.profile)), a.platform)
    print(f"编译通过：{n}.dll，{len(b)} 字节")
