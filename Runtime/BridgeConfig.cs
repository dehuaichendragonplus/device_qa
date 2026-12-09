// 桥的项目级设置（1.10 起）：编辑器面板「Tools → device-qa」写到 ProjectSettings/DeviceQaBridge.json，
// 出 Development 包时由编辑器临时放进 Resources 打进包（出包后删掉，Release 包不带）；编辑器 Play Mode 直接读 ProjectSettings。
// 优先级：环境变量（AI_AUTOTEST_*，主要给编辑器 / 桌面）> 项目设置 > 默认值。
using System;
using System.Collections.Generic;
using UnityEngine;

namespace AutoTest
{
    public sealed class BridgeConfig
    {
        public const string ResourceName = "DeviceQaBridgeSettings";
        public const string ProjectSettingsPath = "ProjectSettings/DeviceQaBridge.json";

        /// <summary>开发包里是否启动桥。关掉后桥不监听、不做发现。</summary>
        public bool Enabled = true;
        /// <summary>只监听 127.0.0.1（只能 USB 端口转发，不对局域网开放，也不做发现）。</summary>
        public bool LoopbackOnly;
        /// <summary>UDP 局域网发现（WiFi 直连免填 IP）。</summary>
        public bool Discover = true;
        public int Port = AutoTestBridge.DefaultPort;
        public int DiscoverPort = AutoTestBridge.DefaultDiscoverPort;
        /// <summary>设置从哪来：默认 / 项目设置 / 环境变量覆盖，进日志和 ping。</summary>
        public string Source = "default";

        public static BridgeConfig Load()
        {
            var c = new BridgeConfig();
            try
            {
                var json = ReadProjectJson();
                if (!string.IsNullOrEmpty(json))
                {
                    c.Apply(MiniJson.ParseObject(json));
                    c.Source = "project";
                }
            }
            catch (Exception e)
            {
                Debug.LogWarning("[AutoTestBridge] 读项目桥设置失败，用默认值：" + e.Message);
            }
            c.ApplyEnv();
            return c;
        }

        public void Apply(IDictionary<string, object> d)
        {
            if (d == null) return;
            Enabled = MiniJson.Bool(d, "enabled", Enabled);
            LoopbackOnly = string.Equals(MiniJson.Str(d, "listen", LoopbackOnly ? "loopback" : "any"), "loopback", StringComparison.OrdinalIgnoreCase);
            Discover = MiniJson.Bool(d, "discover", Discover);
            Port = ValidPort((int)MiniJson.Num(d, "port", Port), Port);
            DiscoverPort = ValidPort((int)MiniJson.Num(d, "discover_port", DiscoverPort), DiscoverPort);
        }

        private void ApplyEnv()
        {
            bool env = false;
            var v = Environment.GetEnvironmentVariable("AI_AUTOTEST_PORT");
            if (!string.IsNullOrEmpty(v) && int.TryParse(v, out var p)) { Port = ValidPort(p, Port); env = true; }
            v = Environment.GetEnvironmentVariable("AI_AUTOTEST_DISCOVER_PORT");
            if (!string.IsNullOrEmpty(v) && int.TryParse(v, out var dp)) { DiscoverPort = ValidPort(dp, DiscoverPort); env = true; }
            v = Environment.GetEnvironmentVariable("AI_AUTOTEST_LISTEN");
            if (!string.IsNullOrEmpty(v)) { LoopbackOnly = string.Equals(v, "loopback", StringComparison.OrdinalIgnoreCase); env = true; }
            v = Environment.GetEnvironmentVariable("AI_AUTOTEST_DISCOVER");
            if (!string.IsNullOrEmpty(v)) { Discover = v != "0"; env = true; }
            v = Environment.GetEnvironmentVariable("AI_AUTOTEST_ENABLED");
            if (!string.IsNullOrEmpty(v)) { Enabled = v != "0"; env = true; }
            if (env) Source += "+env";
        }

        private static int ValidPort(int p, int dflt) => p > 0 && p < 65536 ? p : dflt;

        private static string ReadProjectJson()
        {
#if UNITY_EDITOR
            var path = System.IO.Path.Combine(System.IO.Directory.GetParent(Application.dataPath).FullName, ProjectSettingsPath);
            return System.IO.File.Exists(path) ? System.IO.File.ReadAllText(path) : null;
#else
            var ta = Resources.Load<TextAsset>(ResourceName);
            return ta != null ? ta.text : null;
#endif
        }
    }
}
