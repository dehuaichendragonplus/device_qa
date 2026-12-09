// device-qa 配套的 Claude Code skill：从 skills 分支下载到项目的 .claude/skills/<名字>/，
// 并写 .deviceqa-skill.json 记安装的版本和文件清单（下次更新时删掉已不在清单里的旧文件）。
// 用 ln -s 链到本地 device-qa 仓库的 skill 默认不动它；面板「改用 GitHub 版」会只删链接本身，换成下载副本。
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using UnityEngine;

namespace AutoTest.Editor
{
    [Serializable]
    internal sealed class SkillStamp
    {
        public string name;
        public string version;
        public string source;
        public string installed_at;
        public string[] files;
    }

    internal enum SkillState { NotInstalled, Installed, Linked, Unknown }

    internal static class SkillInstaller
    {
        internal const string StampFile = ".deviceqa-skill.json";

        /// <summary>skill 安装目录：设置里填了就用它（可相对项目根）；否则往上找 git 仓库根，用它的 .claude/skills；找不到用项目根。</summary>
        internal static string ResolveDir(PanelUserSettings s)
        {
            var root = BridgeSettingsStore.ProjectRoot;
            if (!string.IsNullOrWhiteSpace(s.skillDir))
                return Path.GetFullPath(Path.IsPathRooted(s.skillDir) ? s.skillDir : Path.Combine(root, s.skillDir));
            return Path.Combine(FindRepoRoot(root) ?? root, ".claude", "skills");
        }

        internal static string FindRepoRoot(string start)
        {
            var d = new DirectoryInfo(start);
            while (d != null)
            {
                if (Directory.Exists(Path.Combine(d.FullName, ".git")) || File.Exists(Path.Combine(d.FullName, ".git"))) return d.FullName;
                d = d.Parent;
            }
            return null;
        }

        internal static SkillState State(string dir, string name, out SkillStamp stamp)
        {
            stamp = null;
            var p = Path.Combine(dir, name);
            if (!Directory.Exists(p)) return SkillState.NotInstalled;
            if ((File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0) return SkillState.Linked;
            var sp = Path.Combine(p, StampFile);
            if (!File.Exists(sp)) return SkillState.Unknown;
            try { stamp = JsonUtility.FromJson<SkillStamp>(File.ReadAllText(sp)); }
            catch { return SkillState.Unknown; }
            return stamp != null ? SkillState.Installed : SkillState.Unknown;
        }

        /// <summary>下载一个 skill 的全部文件，都成功后才写盘。</summary>
        internal static void Install(PanelUserSettings s, SkillEntry e, Action<string> done) => Install(s, e, false, done);

        /// <param name="replaceLink">目标是链接（ln -s 到本地 device-qa）时：true = 下载成功后只删链接本身（不碰链接指向的仓库）再写入下载版；false = 不动。</param>
        internal static void Install(PanelUserSettings s, SkillEntry e, bool replaceLink, Action<string> done)
        {
            if (e == null || string.IsNullOrEmpty(e.name) || e.files == null || e.files.Length == 0)
            {
                done("清单里这个 skill 没有文件");
                return;
            }
            foreach (var f in e.files)
                if (!SafeRel(f)) { done("清单里有非法文件路径：" + f); return; }
            var target = Path.Combine(ResolveDir(s), e.name);
            var isLink = Directory.Exists(target) && (File.GetAttributes(target) & FileAttributes.ReparsePoint) != 0;
            if (isLink && !replaceLink)
            {
                done("目标是链接到本地 device-qa 的目录，随 git pull 更新，不覆盖：" + target);
                return;
            }
            var got = new Dictionary<string, byte[]>();
            string firstErr = null;
            int left = e.files.Length;
            foreach (var f in e.files)
            {
                var file = f;
                RemoteFetch.Get(s.Raw + "/skills/" + e.name + "/" + file, (err, data) =>
                {
                    if (err != null && firstErr == null) firstErr = file + "：" + err;
                    else if (err == null) got[file] = data;
                    if (--left > 0) return;
                    if (firstErr != null) { done("下载失败，未改动本地文件。" + firstErr); return; }
                    try
                    {
                        if (isLink) RemoveLink(target);
                        Write(target, e, got, s.Raw);
                        done(null);
                    }
                    catch (Exception ex) { done("写入失败：" + ex.Message); }
                });
            }
        }

        private static void Write(string target, SkillEntry e, Dictionary<string, byte[]> files, string source)
        {
            State(Path.GetDirectoryName(target), e.name, out var old);
            Directory.CreateDirectory(target);
            foreach (var kv in files)
            {
                var path = Path.Combine(target, kv.Key);
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllBytes(path, kv.Value);
            }
            if (old != null && old.files != null)
            {
                var keep = new HashSet<string>(e.files);
                foreach (var f in old.files)
                    if (SafeRel(f) && !keep.Contains(f))
                    {
                        var p = Path.Combine(target, f);
                        if (File.Exists(p)) File.Delete(p);
                    }
            }
            var stamp = new SkillStamp
            {
                name = e.name, version = e.version, source = source,
                installed_at = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"), files = e.files,
            };
            File.WriteAllText(Path.Combine(target, StampFile), JsonUtility.ToJson(stamp, true));
            Debug.Log("[device-qa] skill " + e.name + " " + e.version + " 已安装到 " + target);
        }

        /// <summary>只删链接本身：macOS / Linux 用 unlink，Windows 的目录联接 / 符号链接用非递归 Directory.Delete；都不会进入链接指向的目录。</summary>
        private static void RemoveLink(string link)
        {
            if (Application.platform == RuntimePlatform.WindowsEditor) Directory.Delete(link, false);   // 联接 / 目录符号链接：RemoveDirectory 只删链接
            else if (Unlink(link) != 0) throw new IOException("删不掉链接（unlink 失败）：" + link);
            if (Directory.Exists(link) || File.Exists(link)) throw new IOException("删不掉链接：" + link);
        }

        [DllImport("libc", EntryPoint = "unlink", SetLastError = true)] private static extern int Unlink(string path);

        /// <summary>只允许 skill 目录内的相对路径。</summary>
        private static bool SafeRel(string f) =>
            !string.IsNullOrEmpty(f) && !Path.IsPathRooted(f) && !f.Contains("..") && !f.Contains("\\") && f != StampFile;
    }
}
