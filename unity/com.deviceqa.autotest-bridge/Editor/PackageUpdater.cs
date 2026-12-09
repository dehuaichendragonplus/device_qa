// 桥包本身的版本与在线更新：读本包的 PackageInfo，按引用方式给出更新动作（Client.Add 重新解析 git 依赖）。
using System;
using UnityEditor;
using UnityEditor.PackageManager;
using UnityEditor.PackageManager.Requests;
using UnityEngine;
using PackageInfo = UnityEditor.PackageManager.PackageInfo;

namespace AutoTest.Editor
{
    internal static class PackageUpdater
    {
        internal const string PackageName = "com.deviceqa.autotest-bridge";
        internal const string RepoGit = "https://github.com/dehuaichendragonplus/device_qa.git";

        private static AddRequest s_add;
        private static Action<string> s_done;

        internal static PackageInfo Installed => PackageInfo.FindForAssembly(typeof(PackageUpdater).Assembly);

        internal static bool Busy => s_add != null;

        /// <summary>当前 git 引用（packageId 里 @ 后面的部分），不是 git 依赖时为空。</summary>
        internal static string GitUrl(PackageInfo pi)
        {
            if (pi == null || pi.source != PackageSource.Git) return "";
            var id = pi.packageId ?? "";
            int at = id.IndexOf('@');
            return at >= 0 ? id.Substring(at + 1) : "";
        }

        internal static string GitRef(string url)
        {
            int h = url.IndexOf('#');
            return h >= 0 ? url.Substring(h + 1) : "";
        }

        private static string BaseUrl(string url)
        {
            int cut = url.Length;
            int q = url.IndexOf('?'); if (q >= 0) cut = Math.Min(cut, q);
            int h = url.IndexOf('#'); if (h >= 0) cut = Math.Min(cut, h);
            return url.Substring(0, cut);
        }

        /// <summary>按当前引用方式算出"更新到 latest"要 Add 的 git URL。
        /// #upm → 原样重新解析（拉 upm 分支最新）；#upm-vX → 换成 #upm-v&lt;latest&gt;（保持钉版本）；
        /// 旧写法 ?path=unity/...#bridge-vX → 迁到 #upm。</summary>
        internal static string TargetUrl(PackageInfo pi, string latest)
        {
            var url = GitUrl(pi);
            if (string.IsNullOrEmpty(url)) return RepoGit + "#upm";
            var r = GitRef(url);
            if (url.Contains("?path=")) return BaseUrl(url) + "#upm";
            if (r.StartsWith("upm-v", StringComparison.Ordinal) && !string.IsNullOrEmpty(latest)) return BaseUrl(url) + "#upm-v" + latest;
            return url;
        }

        internal static string Describe(PackageInfo pi)
        {
            if (pi == null) return "未知（找不到本包信息）";
            switch (pi.source)
            {
                case PackageSource.Git:
                    var r = GitRef(GitUrl(pi));
                    var how = r == "upm" ? "跟随 upm 分支" : r.StartsWith("upm-v", StringComparison.Ordinal) ? "钉在 " + r
                        : GitUrl(pi).Contains("?path=") ? "旧写法（?path=…#" + r + "），建议迁到 #upm" : "git #" + r;
                    var hash = pi.git != null && !string.IsNullOrEmpty(pi.git.hash) ? "，提交 " + pi.git.hash.Substring(0, Math.Min(8, pi.git.hash.Length)) : "";
                    return "git 依赖：" + how + hash;
                case PackageSource.Embedded: return "嵌入包（Packages/ 下的副本），不能在线更新";
                case PackageSource.Local: return "本地路径引用（file:），不能在线更新";
                default: return pi.source.ToString();
            }
        }

        internal static bool CanUpdate(PackageInfo pi) => pi != null && pi.source == PackageSource.Git;

        internal static void Update(string url, Action<string> done)
        {
            if (Busy) return;
            s_done = done;
            s_add = Client.Add(url);
            EditorApplication.update += Poll;
        }

        /// <summary>嵌入 / 本地包改为 git 引用：Add 一个 git URL 会替换 manifest 里的引用（嵌入副本需手动删）。</summary>
        internal static void SwitchToGit(Action<string> done) => Update(RepoGit + "#upm", done);

        private static void Poll()
        {
            if (s_add == null || !s_add.IsCompleted) return;
            EditorApplication.update -= Poll;
            var req = s_add;
            s_add = null;
            string err = req.Status == StatusCode.Success ? null : (req.Error != null ? req.Error.message : "未知错误");
            if (err == null) Debug.Log("[device-qa] 桥包已更新到 " + req.Result.version + "（" + req.Result.packageId + "）");
            else Debug.LogError("[device-qa] 桥包更新失败：" + err);
            var d = s_done; s_done = null;
            d?.Invoke(err);
        }
    }
}
