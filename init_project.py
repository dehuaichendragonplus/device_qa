#!/usr/bin/env python3
"""给一个项目接入 device-qa：在项目仓库里生成项目配置，并打印注册 MCP 的命令。

    python3 init_project.py /path/to/项目仓库 --name myproj --package com.company.myproj [--adapter MyProj]

做的事：
  1. 从 examples/project-template.json 生成 <项目仓库>/Tools/device_qa/profiles/<name>.json（已存在则不覆盖）；
  2. 建 <项目仓库>/Tools/device_qa/profiles/features/<name>/ 放功能说明书；
  3. 打印 claude mcp add 命令（local 作用域，只对这个项目目录生效）和 skill 链接命令——不替你执行。
之后：照项目实际补 probes / ui / hide / feature_scan，用 `python3 <device-qa>/qa.py --profile <name> doctor` 在真机上逐项核对。
"""
import argparse
import os
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", help="项目仓库根目录")
    ap.add_argument("--name", required=True, help="项目名（profile 名，session_open 的 project 参数），小写字母数字")
    ap.add_argument("--package", required=True, help="Android 包名 / iOS bundle id")
    ap.add_argument("--adapter", help="游戏内桥 ping 返回的 adapter 名，用来核对连对了游戏；不给先用 name")
    a = ap.parse_args()

    repo = os.path.abspath(os.path.expanduser(a.repo))
    if not os.path.isdir(repo):
        sys.exit(f"不是目录：{repo}")
    prof_dir = os.path.join(repo, "Tools", "device_qa", "profiles")
    os.makedirs(os.path.join(prof_dir, "features", a.name), exist_ok=True)
    dst = os.path.join(prof_dir, a.name + ".json")
    if os.path.exists(dst):
        print(f"已存在，不覆盖：{dst}")
    else:
        with open(os.path.join(HERE, "examples", "project-template.json"), encoding="utf-8") as f:
            text = f.read()
        text = text.replace("__NAME__", a.name).replace("__PACKAGE__", a.package).replace("__ADAPTER__", a.adapter or a.name)
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"已生成：{dst}")

    server = os.path.join(HERE, "mcp_server.py")
    skill = os.path.join(HERE, "skills", "feature-brief-draft")
    print("\n在项目目录里注册 MCP（local 作用域；项目有自己的 06 速查等手册时加 -e DEVICE_QA_DOCS=目录）：")
    print(f"  cd {shlex.quote(repo)} && claude mcp add device-qa -s local -- python3 {shlex.quote(server)}")
    print("\n启用功能说明书 skill（可选）：")
    print(f"  mkdir -p {shlex.quote(os.path.join(repo, '.claude', 'skills'))} && ln -sfn {shlex.quote(skill)} {shlex.quote(os.path.join(repo, '.claude', 'skills', 'feature-brief-draft'))}")
    print("\n下一步：补全配置里的 probes / ui / hide / feature_scan，然后真机核对：")
    print(f"  cd {shlex.quote(repo)} && python3 {shlex.quote(os.path.join(HERE, 'qa.py'))} --profile {a.name} doctor")


if __name__ == "__main__":
    main()
