#!/bin/bash
# 桥的离线测试：编译 unity/com.deviceqa.autotest-bridge/Runtime 并跑存档模块的逻辑测试（net8，不需要编辑器 / 真机）。
# 需要：dotnet 8 SDK、本机任意一个装了 Android 或 iOS 支持的 Unity，以及一个 UnityEngine.UI.dll（任意 Unity 工程 Library/ScriptAssemblies/ 下）。
#   UNITY_MANAGED=<…/Variations/il2cpp/Managed>  UNITY_UI_DLL=<…/UnityEngine.UI.dll>  unity/tests/run.sh
set -e
cd "$(dirname "$0")/storage_access"
M="${UNITY_MANAGED:-$(ls -d /Applications/Unity/Hub/Editor/*/PlaybackEngines/AndroidPlayer/Variations/il2cpp/Managed 2>/dev/null | tail -1)}"
UI="${UNITY_UI_DLL:-$(ls /Volumes/*/*/*/Library/ScriptAssemblies/UnityEngine.UI.dll ~/*/*/Library/ScriptAssemblies/UnityEngine.UI.dll 2>/dev/null | head -1)}"
[ -d "$M" ] || { echo "找不到 Unity il2cpp Managed 目录，设 UNITY_MANAGED"; exit 2; }
[ -f "$UI" ] || { echo "找不到 UnityEngine.UI.dll，设 UNITY_UI_DLL"; exit 2; }
dotnet run -v q -p:UnityManaged="$M" -p:UnityUiDll="$UI"
