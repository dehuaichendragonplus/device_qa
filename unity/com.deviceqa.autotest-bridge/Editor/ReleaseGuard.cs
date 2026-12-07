// 发版门禁：非 Development 的包里不得出现桥（Game.AutoTest）和项目适配器（Game.AutoTest.*）程序集。
// 正常情况下它们带 defineConstraints "UNITY_EDITOR || DEVELOPMENT_BUILD"，Release 包根本不会编译；
// 这里兜住"有人在 Player 设置里手动加了 DEVELOPMENT_BUILD 宏""改了 asmdef 约束""项目适配器忘了带约束"这类失误：
// 玩家脚本编译完、打进包之前检查编出来的 DLL 名单，命中就抛 BuildFailedException 让出包失败。
// 出包后仍建议再跑一次 device-qa 的 release_scan.py 扫产物（docs/08）。
using System;
using System.Collections.Generic;
using System.IO;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

namespace AutoTest.Editor
{
    internal sealed class ReleaseGuard : IPreprocessBuildWithReport, IPostBuildPlayerScriptDLLs
    {
        /// <summary>桥与项目适配器程序集的名字前缀（适配器 asmdef 按约定命名为 Game.AutoTest.&lt;项目&gt;）。</summary>
        internal const string AssemblyPrefix = "Game.AutoTest";

        public int callbackOrder => 0;

        private static bool IsDevelopment(BuildReport report) => (report.summary.options & BuildOptions.Development) != 0;

        public void OnPreprocessBuild(BuildReport report)
        {
            Debug.Log(IsDevelopment(report)
                ? "[AutoTestBridge] Development Build：自动化测试桥会编进包"
                : "[AutoTestBridge] 非 Development 包：自动化测试桥不应编进包，玩家脚本编译后由 ReleaseGuard 复查");
        }

        public void OnPostBuildPlayerScriptDLLs(BuildReport report)
        {
            if (IsDevelopment(report)) return;
            var hits = FindBridgeAssemblies(ScriptFiles(report));
            if (hits.Count == 0)
            {
                Debug.Log("[AutoTestBridge] ReleaseGuard 通过：包里没有 " + AssemblyPrefix + "* 程序集");
                return;
            }
            throw new BuildFailedException("[AutoTestBridge] 非 Development 包里编进了自动化测试桥：" + string.Join("、", hits)
                + "。检查 Player 设置的 Scripting Define Symbols 有没有手动加 DEVELOPMENT_BUILD，以及这些 asmdef 是否带 \"UNITY_EDITOR || DEVELOPMENT_BUILD\" 约束。");
        }

        /// <summary>文件名以 Game.AutoTest 开头的 .dll（Game.AutoTest.dll 本身或 Game.AutoTest.&lt;项目&gt;.dll）。</summary>
        internal static List<string> FindBridgeAssemblies(IEnumerable<string> paths)
        {
            var hits = new List<string>();
            foreach (var p in paths)
            {
                if (string.IsNullOrEmpty(p)) continue;
                var name = Path.GetFileName(p);
                if (!name.EndsWith(".dll", StringComparison.OrdinalIgnoreCase)) continue;
                var stem = name.Substring(0, name.Length - 4);
                if ((stem == AssemblyPrefix || stem.StartsWith(AssemblyPrefix + ".", StringComparison.Ordinal)) && !hits.Contains(name))
                    hits.Add(name);
            }
            return hits;
        }

        private static IEnumerable<string> ScriptFiles(BuildReport report)
        {
#if UNITY_2022_1_OR_NEWER
            foreach (var f in report.GetFiles()) yield return f.path;
#else
            foreach (var f in report.files) yield return f.path;
#endif
        }
    }
}
