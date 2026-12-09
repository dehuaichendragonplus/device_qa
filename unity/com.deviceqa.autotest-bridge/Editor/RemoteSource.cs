// 从 GitHub 取最新版本信息与 skill 文件：
//   桥包：<raw>/upm/package.json           （upm 分支 = 已发布的桥包，包在根目录）
//   skill：<raw>/skills/skills.json 与 <raw>/skills/<名字>/<文件>（skills 分支 = 已发布的 skills/ 目录）
// <raw> 默认 https://raw.githubusercontent.com/dehuaichendragonplus/device_qa，可在面板里改成镜像。
using System;
using System.Collections.Generic;
using System.IO;
using UnityEditor;
using UnityEngine;
using UnityEngine.Networking;

#pragma warning disable 0649   // 字段由 JsonUtility 反序列化赋值
namespace AutoTest.Editor
{
    [Serializable]
    internal sealed class SkillEntry
    {
        public string name;
        public string version;
        public string description;
        public string[] files;
    }

    [Serializable]
    internal sealed class SkillManifest
    {
        public SkillEntry[] skills;
    }

    [Serializable]
    internal sealed class PackageJson
    {
        public string name;
        public string version;
    }

    /// <summary>面板的本机设置（UserSettings/，不进仓库）。</summary>
    [Serializable]
    internal sealed class PanelUserSettings
    {
        internal const string DefaultRaw = "https://raw.githubusercontent.com/dehuaichendragonplus/device_qa";
        internal const string RelPath = "UserSettings/DeviceQaPanel.json";

        public string rawBase = DefaultRaw;
        public string skillDir = "";            // 空 = 自动：项目所在 git 仓库根目录的 .claude/skills
        public bool checkOnStartup = true;
        public long lastAutoCheck;              // Unix 秒

        private static string FullPath => Path.Combine(BridgeSettingsStore.ProjectRoot, RelPath);

        internal static PanelUserSettings Load()
        {
            try
            {
                if (File.Exists(FullPath))
                {
                    var s = JsonUtility.FromJson<PanelUserSettings>(File.ReadAllText(FullPath));
                    if (s != null)
                    {
                        if (string.IsNullOrWhiteSpace(s.rawBase)) s.rawBase = DefaultRaw;
                        return s;
                    }
                }
            }
            catch { }
            return new PanelUserSettings();
        }

        internal void Save()
        {
            Directory.CreateDirectory(Path.GetDirectoryName(FullPath));
            File.WriteAllText(FullPath, JsonUtility.ToJson(this, true));
        }

        internal string Raw => (rawBase ?? DefaultRaw).Trim().TrimEnd('/');
    }

    /// <summary>编辑器里的异步 GET：在 EditorApplication.update 里轮询，回调在主线程。</summary>
    internal static class RemoteFetch
    {
        private sealed class Pending
        {
            public UnityWebRequest Req;
            public Action<string, byte[]> Done;   // (错误, 内容)
        }

        private static readonly List<Pending> s_pending = new List<Pending>();

        internal static void Get(string url, Action<string, byte[]> done)
        {
            var req = UnityWebRequest.Get(url + (url.Contains("?") ? "&" : "?") + "t=" + DateTime.UtcNow.Ticks);   // 绕过 CDN 缓存
            req.timeout = 20;
            req.SendWebRequest();
            if (s_pending.Count == 0) EditorApplication.update += Poll;
            s_pending.Add(new Pending { Req = req, Done = done });
        }

        internal static bool Busy => s_pending.Count > 0;

        private static void Poll()
        {
            for (int i = s_pending.Count - 1; i >= 0; i--)
            {
                var p = s_pending[i];
                if (!p.Req.isDone) continue;
                s_pending.RemoveAt(i);
                string err = null;
                byte[] data = null;
                if (p.Req.result != UnityWebRequest.Result.Success)
                    err = p.Req.error + (p.Req.responseCode > 0 ? "（HTTP " + p.Req.responseCode + "）" : "");
                else
                    data = p.Req.downloadHandler.data;
                p.Req.Dispose();
                try { p.Done(err, data); }
                catch (Exception e) { Debug.LogException(e); }
            }
            if (s_pending.Count == 0) EditorApplication.update -= Poll;
        }

        internal static string Text(byte[] data) => data == null ? "" : System.Text.Encoding.UTF8.GetString(data);
    }

    internal static class Versions
    {
        /// <summary>按点分数字比较（1.10.0 &gt; 1.9.2），非数字段按字符串比。</summary>
        internal static int Compare(string a, string b)
        {
            var pa = (a ?? "").Split('.', '-');
            var pb = (b ?? "").Split('.', '-');
            for (int i = 0; i < Math.Max(pa.Length, pb.Length); i++)
            {
                var x = i < pa.Length ? pa[i] : "0";
                var y = i < pb.Length ? pb[i] : "0";
                int c = int.TryParse(x, out var nx) && int.TryParse(y, out var ny) ? nx.CompareTo(ny) : string.CompareOrdinal(x, y);
                if (c != 0) return c;
            }
            return 0;
        }
    }
}
