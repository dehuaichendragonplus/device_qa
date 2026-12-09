// 编辑器面板：Tools → device-qa → 桥与 Skill
//   · 桥包：当前版本 / 引用方式 / GitHub 上最新发布版，一键更新（重新解析 git 依赖）
//   · Skill：项目 .claude/skills 里 device-qa 配套 skill 的版本，一键安装 / 更新
//   · 桥设置：启用、监听方式、局域网发现、端口（写 ProjectSettings/DeviceQaBridge.json，开发包与 Play Mode 生效）
//   · 运行状态：Play Mode 下桥是否在监听、本机 WiFi 直连地址
using System;
using System.Collections.Generic;
using System.Linq;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Reflection;
using UnityEditor;
using UnityEditor.PackageManager;
using UnityEngine;

namespace AutoTest.Editor
{
    internal sealed class DeviceQaWindow : EditorWindow
    {
        private PanelUserSettings _user;
        private BridgeSettingsData _saved, _edit;
        private Vector2 _scroll;

        // 远端信息（静态：面板关了再开不用重新拉，编辑器 reload 后清空）
        private static string s_latestPkg, s_pkgErr, s_manifestErr;
        private static SkillManifest s_manifest;
        private static bool s_checking;
        private static DateTime s_checkedAt;

        private string _msg;
        private MessageType _msgType = MessageType.Info;
        private readonly HashSet<string> _installing = new HashSet<string>();

        [MenuItem("Tools/device-qa/桥与 Skill", priority = 0)]
        internal static void Open()
        {
            var w = GetWindow<DeviceQaWindow>("device-qa");
            w.minSize = new Vector2(460, 420);
            w.Show();
        }

        private void OnEnable()
        {
            _user = PanelUserSettings.Load();
            _saved = BridgeSettingsStore.Load();
            _edit = _saved.Clone();
            if (s_checkedAt == default && !s_checking) Check(this);
            EditorApplication.playModeStateChanged += OnPlayMode;
        }

        private void OnDisable() => EditorApplication.playModeStateChanged -= OnPlayMode;
        private void OnPlayMode(PlayModeStateChange _) => Repaint();

        private void OnInspectorUpdate()
        {
            if (EditorApplication.isPlaying) Repaint();   // 运行状态每 0.1s 刷一下
        }

        // ---------------------------------------------------------------- 检查更新

        internal static void Check(DeviceQaWindow w, Action after = null)
        {
            if (s_checking) return;
            s_checking = true;
            var user = w != null ? w._user : PanelUserSettings.Load();
            int left = 2;
            void Fin()
            {
                if (--left > 0) return;
                s_checking = false;
                s_checkedAt = DateTime.Now;
                if (w != null) w.Repaint();
                after?.Invoke();
            }
            RemoteFetch.Get(user.Raw + "/upm/package.json", (err, data) =>
            {
                s_pkgErr = err;
                if (err == null)
                {
                    try { s_latestPkg = JsonUtility.FromJson<PackageJson>(RemoteFetch.Text(data))?.version; }
                    catch (Exception e) { s_pkgErr = "解析失败：" + e.Message; }
                }
                Fin();
            });
            RemoteFetch.Get(user.Raw + "/skills/skills.json", (err, data) =>
            {
                s_manifestErr = err;
                if (err == null)
                {
                    try { s_manifest = JsonUtility.FromJson<SkillManifest>(RemoteFetch.Text(data)); }
                    catch (Exception e) { s_manifestErr = "解析失败：" + e.Message; }
                }
                Fin();
            });
        }

        /// <summary>启动时每天最多查一次，有更新在 Console 提示（面板里可关）。</summary>
        [InitializeOnLoadMethod]
        private static void AutoCheck()
        {
            if (Application.isBatchMode) return;
            EditorApplication.delayCall += () =>
            {
                var u = PanelUserSettings.Load();
                var now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
                if (!u.checkOnStartup || now - u.lastAutoCheck < 24 * 3600) return;
                u.lastAutoCheck = now;
                try { u.Save(); } catch { return; }
                Check(null, () =>
                {
                    var notes = new List<string>();
                    var pi = PackageUpdater.Installed;
                    if (pi != null && !string.IsNullOrEmpty(s_latestPkg) && Versions.Compare(s_latestPkg, pi.version) > 0)
                        notes.Add("桥包 " + pi.version + " → " + s_latestPkg);
                    if (s_manifest?.skills != null)
                    {
                        var dir = SkillInstaller.ResolveDir(u);
                        foreach (var e in s_manifest.skills)
                            if (SkillInstaller.State(dir, e.name, out var st) == SkillState.Installed && Versions.Compare(e.version, st.version) > 0)
                                notes.Add("skill " + e.name + " " + st.version + " → " + e.version);
                    }
                    if (notes.Count > 0)
                        Debug.Log("[device-qa] 有更新：" + string.Join("；", notes) + "。打开 Tools → device-qa → 桥与 Skill 一键更新。");
                });
            };
        }

        // ---------------------------------------------------------------- 绘制

        private void OnGUI()
        {
            _scroll = EditorGUILayout.BeginScrollView(_scroll);
            using (new EditorGUILayout.HorizontalScope())
            {
                GUILayout.Label("device-qa 自动化测试桥", EditorStyles.boldLabel);
                GUILayout.FlexibleSpace();
                using (new EditorGUI.DisabledScope(s_checking))
                    if (GUILayout.Button(s_checking ? "检查中…" : "检查更新", GUILayout.Width(90))) Check(this);
            }
            if (s_checkedAt != default)
                EditorGUILayout.LabelField("上次检查：" + s_checkedAt.ToString("HH:mm:ss"), EditorStyles.miniLabel);
            if (!string.IsNullOrEmpty(_msg)) EditorGUILayout.HelpBox(_msg, _msgType);

            DrawPackage();
            EditorGUILayout.Space(8);
            DrawSkills();
            EditorGUILayout.Space(8);
            DrawSettings();
            EditorGUILayout.Space(8);
            DrawRuntime();
            EditorGUILayout.Space(8);
            DrawSource();
            EditorGUILayout.EndScrollView();
        }

        private void Say(string m, MessageType t = MessageType.Info)
        {
            _msg = m; _msgType = t; Repaint();
        }

        private void DrawPackage()
        {
            GUILayout.Label("桥包（Unity Package）", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                var pi = PackageUpdater.Installed;
                EditorGUILayout.LabelField("已装版本", pi != null ? pi.version : "?");
                EditorGUILayout.LabelField("引用方式", PackageUpdater.Describe(pi), EditorStyles.wordWrappedLabel);
                EditorGUILayout.LabelField("最新发布", s_pkgErr != null ? "获取失败：" + s_pkgErr : s_latestPkg ?? (s_checking ? "检查中…" : "—"));
                bool newer = pi != null && !string.IsNullOrEmpty(s_latestPkg) && Versions.Compare(s_latestPkg, pi.version) > 0;
                using (new EditorGUILayout.HorizontalScope())
                {
                    GUILayout.FlexibleSpace();
                    if (PackageUpdater.CanUpdate(pi))
                    {
                        var target = PackageUpdater.TargetUrl(pi, s_latestPkg);
                        var label = PackageUpdater.Busy ? "更新中…" : newer ? "更新到 " + s_latestPkg : "重新拉取";
                        using (new EditorGUI.DisabledScope(PackageUpdater.Busy))
                            if (GUILayout.Button(new GUIContent(label, target), GUILayout.Width(140)))
                                PackageUpdater.Update(target, err => Say(err == null ? "桥包已更新，脚本重新编译后生效。" : "桥包更新失败：" + err, err == null ? MessageType.Info : MessageType.Error));
                    }
                    else if (pi != null)
                    {
                        using (new EditorGUI.DisabledScope(PackageUpdater.Busy))
                            if (GUILayout.Button("改为 git 引用（#upm）", GUILayout.Width(160)))
                            {
                                if (pi.source == PackageSource.Embedded)
                                {
                                    Say("嵌入包要先手动删掉 Packages/" + PackageUpdater.PackageName + "/ 目录，再在 Package Manager 用 git URL 添加：" + PackageUpdater.RepoGit + "#upm", MessageType.Warning);
                                }
                                else
                                {
                                    PackageUpdater.SwitchToGit(err => Say(err == null ? "已改为 git 引用 #upm。" : "失败：" + err, err == null ? MessageType.Info : MessageType.Error));
                                }
                            }
                    }
                }
                if (newer) EditorGUILayout.HelpBox("有新版本。更新会改 Packages/packages-lock.json，记得提交它，打包机才会用同一版。", MessageType.Info);
            }
        }

        private void DrawSkills()
        {
            GUILayout.Label("Claude Code Skill", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                var dir = SkillInstaller.ResolveDir(_user);
                using (new EditorGUILayout.HorizontalScope())
                {
                    EditorGUILayout.LabelField("安装目录", GUILayout.Width(60));
                    EditorGUILayout.SelectableLabel(dir, EditorStyles.textField, GUILayout.Height(EditorGUIUtility.singleLineHeight));
                    if (GUILayout.Button("更改…", GUILayout.Width(56)))
                    {
                        var picked = EditorUtility.OpenFolderPanel("选择 skill 安装目录（一般是 <仓库>/.claude/skills）", dir, "");
                        if (!string.IsNullOrEmpty(picked)) { _user.skillDir = picked; _user.Save(); }
                    }
                    using (new EditorGUI.DisabledScope(string.IsNullOrEmpty(_user.skillDir)))
                        if (GUILayout.Button("自动", GUILayout.Width(44))) { _user.skillDir = ""; _user.Save(); }
                }
                if (s_manifestErr != null) { EditorGUILayout.HelpBox("取 skill 清单失败：" + s_manifestErr, MessageType.Warning); return; }
                if (s_manifest?.skills == null || s_manifest.skills.Length == 0)
                {
                    EditorGUILayout.LabelField(s_checking ? "检查中…" : "没有可用的 skill 清单（点「检查更新」）");
                    return;
                }
                var pending = new List<SkillEntry>();
                foreach (var e in s_manifest.skills)
                {
                    var st = SkillInstaller.State(dir, e.name, out var stamp);
                    string cur; bool canInstall = true, newer = false;
                    switch (st)
                    {
                        case SkillState.NotInstalled: cur = "未安装"; newer = true; break;
                        case SkillState.Linked: cur = "链接到本地 device-qa（随 git pull 更新，不走 GitHub 版本）"; canInstall = false; break;
                        case SkillState.Unknown: cur = "已存在（版本未知，可能是手动拷的）"; newer = true; break;
                        default: cur = stamp.version; newer = Versions.Compare(e.version, stamp.version) > 0; break;
                    }
                    if (newer && canInstall) pending.Add(e);
                    using (new EditorGUILayout.HorizontalScope())
                    {
                        EditorGUILayout.LabelField(new GUIContent(e.name, e.description), EditorStyles.boldLabel, GUILayout.Width(170));
                        var shown = st == SkillState.Linked ? cur + "  ·  GitHub 最新 " + e.version : newer ? cur + "  →  最新 " + e.version : cur + "（已是最新）";
                        EditorGUILayout.LabelField(shown, EditorStyles.wordWrappedLabel);
                        var busy = _installing.Contains(e.name);
                        if (st == SkillState.Linked)
                        {
                            using (new EditorGUI.DisabledScope(busy))
                                if (GUILayout.Button(new GUIContent(busy ? "安装中…" : "改用 GitHub 版", "删掉这个链接（不动链接指向的 device-qa 仓库），换成从 GitHub 下载的副本，之后在这里点更新"), GUILayout.Width(100))
                                    && EditorUtility.DisplayDialog("改用 GitHub 版", "删掉链接 " + e.name + "（只删链接本身，本地 device-qa 仓库不受影响），换成从 GitHub 下载的 " + e.version + "？", "改用", "取消"))
                                    InstallSkill(e, true);
                        }
                        else
                            using (new EditorGUI.DisabledScope(!canInstall || busy))
                            {
                                var label = busy ? "安装中…" : st == SkillState.NotInstalled ? "安装" : newer ? "更新" : "重装";
                                if (GUILayout.Button(label, GUILayout.Width(64))) InstallSkill(e);
                            }
                    }
                }
                using (new EditorGUILayout.HorizontalScope())
                {
                    GUILayout.FlexibleSpace();
                    using (new EditorGUI.DisabledScope(pending.Count == 0 || _installing.Count > 0))
                        if (GUILayout.Button(pending.Count > 0 ? "全部安装 / 更新（" + pending.Count + "）" : "都是最新", GUILayout.Width(160)))
                            foreach (var e in pending) InstallSkill(e);
                }
                EditorGUILayout.LabelField("skill 里的命令要用本机的 device-qa 仓库（<device-qa> 路径），装 skill 不代替 clone device-qa。", EditorStyles.miniLabel);
            }
        }

        private void InstallSkill(SkillEntry e, bool replaceLink = false)
        {
            _installing.Add(e.name);
            SkillInstaller.Install(_user, e, replaceLink, err =>
            {
                _installing.Remove(e.name);
                Say(err == null ? "skill " + e.name + " " + e.version + " 已安装。" : "skill " + e.name + "：" + err, err == null ? MessageType.Info : MessageType.Error);
            });
        }

        private void DrawSettings()
        {
            GUILayout.Label("桥设置（本项目，开发包 / Play Mode 生效）", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                _edit.enabled = EditorGUILayout.Toggle(new GUIContent("启用桥", "关掉后开发包里也不启动桥（Release 包本来就不带）"), _edit.enabled);
                using (new EditorGUI.DisabledScope(!_edit.enabled))
                {
                    int li = _edit.listen == "loopback" ? 1 : 0;
                    li = EditorGUILayout.Popup(new GUIContent("监听", "所有网卡：USB 端口转发和同一 WiFi 直连都能连；仅回环：只能 USB 端口转发"), li,
                        new[] { "所有网卡（USB 转发 + WiFi 直连）", "仅 127.0.0.1（只能 USB 转发）" });
                    _edit.listen = li == 1 ? "loopback" : "any";
                    var discLabel = new GUIContent("局域网发现", "UDP 广播，device-qa 在同一 WiFi 下免填 IP 自动找到设备；仅回环时不做发现");
                    if (li == 1)
                        using (new EditorGUI.DisabledScope(true)) EditorGUILayout.Toggle(discLabel, false);
                    else
                        _edit.discover = EditorGUILayout.Toggle(discLabel, _edit.discover);
                    _edit.port = Mathf.Clamp(EditorGUILayout.IntField(new GUIContent("TCP 端口", "默认 27183；改了要同步改项目配置的 bridge.port"), _edit.port), 1, 65535);
                    _edit.discover_port = Mathf.Clamp(EditorGUILayout.IntField(new GUIContent("发现端口 (UDP)", "默认 27184；改了要同步设 DEVICE_QA_DISCOVER_PORT"), _edit.discover_port), 1, 65535);
                }
                if (_edit.enabled && _edit.listen == "any")
                    EditorGUILayout.HelpBox("所有网卡模式下桥对同一 WiFi 无鉴权开放（含 exec 远程执行）。开发包别带进公共 / 访客网络。", MessageType.Warning);
                bool dirty = !_edit.SameAs(_saved);
                using (new EditorGUILayout.HorizontalScope())
                {
                    EditorGUILayout.LabelField(BridgeSettingsStore.Exists ? BridgeSettingsStore.RelPath : "未保存（用默认值）", EditorStyles.miniLabel);
                    GUILayout.FlexibleSpace();
                    using (new EditorGUI.DisabledScope(!dirty))
                    {
                        if (GUILayout.Button("撤销", GUILayout.Width(50))) _edit = _saved.Clone();
                        if (GUILayout.Button("保存", GUILayout.Width(50)))
                        {
                            BridgeSettingsStore.Save(_edit);
                            _saved = _edit.Clone();
                            Say("已保存到 " + BridgeSettingsStore.RelPath + "（提交进仓库，团队共用）。下次进 Play Mode / 出开发包生效。");
                        }
                    }
                    using (new EditorGUI.DisabledScope(!BridgeSettingsStore.Exists))
                        if (GUILayout.Button("恢复默认", GUILayout.Width(70)) &&
                            EditorUtility.DisplayDialog("恢复默认", "删除 " + BridgeSettingsStore.RelPath + "，桥用默认设置？", "删除", "取消"))
                        {
                            BridgeSettingsStore.Delete();
                            _saved = new BridgeSettingsData();
                            _edit = _saved.Clone();
                        }
                }
                EditorGUILayout.LabelField("环境变量 AI_AUTOTEST_* 优先于这里的设置。", EditorStyles.miniLabel);
            }
        }

        private void DrawRuntime()
        {
            GUILayout.Label("运行状态", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                var t = Type.GetType("AutoTest.AutoTestBridge, Game.AutoTest");
                var ver = t?.GetField("Version", BindingFlags.Public | BindingFlags.Static)?.GetValue(null) as string;
                EditorGUILayout.LabelField("桥协议版本", ver ?? "?（Game.AutoTest 程序集未加载）");
                if (!EditorApplication.isPlaying)
                {
                    EditorGUILayout.LabelField("进 Play Mode 后桥会在编辑器里启动，这里显示监听状态。", EditorStyles.miniLabel);
                    return;
                }
                bool running = Get<bool>(t, "IsRunning");
                int port = Get<int>(t, "ListenPort");
                bool loop = Get<bool>(t, "ListenLoopbackOnly");
                bool disc = Get<bool>(t, "DiscoveryRunning");
                EditorGUILayout.LabelField("监听", running ? (loop ? "127.0.0.1:" : "0.0.0.0:") + port : "未启动");
                EditorGUILayout.LabelField("局域网发现", disc ? "开" : "关");
                if (running && !loop)
                    foreach (var ip in LocalIPv4())
                        using (new EditorGUILayout.HorizontalScope())
                        {
                            var serial = "lan:" + ip + ":" + port;
                            EditorGUILayout.SelectableLabel(serial, GUILayout.Height(EditorGUIUtility.singleLineHeight));
                            if (GUILayout.Button("复制", GUILayout.Width(44))) EditorGUIUtility.systemCopyBuffer = serial;
                        }
            }
        }

        private void DrawSource()
        {
            GUILayout.Label("更新源", EditorStyles.boldLabel);
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                EditorGUI.BeginChangeCheck();
                _user.rawBase = EditorGUILayout.TextField(new GUIContent("raw 地址", "读 <地址>/upm/package.json 与 <地址>/skills/skills.json；访问不了 GitHub 时换成镜像"), _user.rawBase);
                _user.checkOnStartup = EditorGUILayout.Toggle(new GUIContent("启动时检查", "每天最多一次，有更新在 Console 提示"), _user.checkOnStartup);
                if (EditorGUI.EndChangeCheck()) _user.Save();
                using (new EditorGUILayout.HorizontalScope())
                {
                    GUILayout.FlexibleSpace();
                    if (GUILayout.Button("恢复默认地址", GUILayout.Width(100))) { _user.rawBase = PanelUserSettings.DefaultRaw; _user.Save(); GUI.FocusControl(null); }
                }
            }
        }

        private static T Get<T>(Type t, string prop)
        {
            try
            {
                var v = t?.GetProperty(prop, BindingFlags.Public | BindingFlags.Static)?.GetValue(null);
                return v is T x ? x : default;
            }
            catch { return default; }
        }

        private static IEnumerable<string> LocalIPv4()
        {
            var list = new List<string>();
            try
            {
                foreach (var ni in NetworkInterface.GetAllNetworkInterfaces())
                {
                    if (ni.OperationalStatus != OperationalStatus.Up || ni.NetworkInterfaceType == NetworkInterfaceType.Loopback) continue;
                    foreach (var ua in ni.GetIPProperties().UnicastAddresses)
                        if (ua.Address.AddressFamily == AddressFamily.InterNetwork) list.Add(ua.Address.ToString());
                }
            }
            catch { }
            return list.Distinct();
        }
    }
}
