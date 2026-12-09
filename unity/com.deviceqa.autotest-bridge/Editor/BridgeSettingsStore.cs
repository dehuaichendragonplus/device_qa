// 桥的项目级设置：读写 ProjectSettings/DeviceQaBridge.json（提交进项目仓库，团队共用），
// 出 Development 包时临时放进 Assets/DeviceQaGenerated/Resources/ 打进包，出包结束删掉；Release 包不放。
// 运行时读法见 Runtime/BridgeConfig.cs（编辑器 Play Mode 直接读 ProjectSettings）。
using System;
using System.IO;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

namespace AutoTest.Editor
{
    [Serializable]
    internal sealed class BridgeSettingsData
    {
        public bool enabled = true;
        public string listen = "any";      // any：所有网卡（USB 转发 + WiFi 直连）；loopback：只听 127.0.0.1
        public bool discover = true;       // UDP 局域网发现
        public int port = 27183;
        public int discover_port = 27184;

        public BridgeSettingsData Clone() => (BridgeSettingsData)MemberwiseClone();

        public bool SameAs(BridgeSettingsData o) => o != null && enabled == o.enabled && listen == o.listen
            && discover == o.discover && port == o.port && discover_port == o.discover_port;
    }

    internal static class BridgeSettingsStore
    {
        internal const string RelPath = "ProjectSettings/DeviceQaBridge.json";
        internal const string GeneratedDir = "Assets/DeviceQaGenerated";
        internal const string ResourceAsset = GeneratedDir + "/Resources/DeviceQaBridgeSettings.json";

        internal static string FullPath => Path.Combine(ProjectRoot, RelPath);
        internal static string ProjectRoot => Directory.GetParent(Application.dataPath).FullName;
        internal static bool Exists => File.Exists(FullPath);

        internal static BridgeSettingsData Load()
        {
            try
            {
                if (Exists)
                {
                    var d = JsonUtility.FromJson<BridgeSettingsData>(File.ReadAllText(FullPath));
                    if (d != null) return d;
                }
            }
            catch (Exception e)
            {
                Debug.LogWarning("[device-qa] 读 " + RelPath + " 失败，用默认值：" + e.Message);
            }
            return new BridgeSettingsData();
        }

        internal static void Save(BridgeSettingsData d)
        {
            File.WriteAllText(FullPath, JsonUtility.ToJson(d, true));
        }

        internal static void Delete()
        {
            if (Exists) File.Delete(FullPath);
        }

        // ---------------------------------------------------------------- 出包注入

        internal static void Inject()
        {
            if (!Exists) return;   // 没有项目设置时运行时用默认值，不往工程里放东西
            Directory.CreateDirectory(Path.Combine(ProjectRoot, GeneratedDir, "Resources"));
            File.WriteAllText(Path.Combine(ProjectRoot, ResourceAsset), File.ReadAllText(FullPath));
            AssetDatabase.ImportAsset(ResourceAsset, ImportAssetOptions.ForceSynchronousImport);
        }

        internal static void Cleanup()
        {
            if (!AssetDatabase.IsValidFolder(GeneratedDir)) return;
            AssetDatabase.DeleteAsset(GeneratedDir);
        }
    }

    internal sealed class BridgeSettingsBuildHook : IPreprocessBuildWithReport, IPostprocessBuildWithReport
    {
        public int callbackOrder => -100;

        public void OnPreprocessBuild(BuildReport report)
        {
            BridgeSettingsStore.Cleanup();
            if ((report.summary.options & BuildOptions.Development) == 0) return;
            BridgeSettingsStore.Inject();
            if (BridgeSettingsStore.Exists)
                Debug.Log("[device-qa] 开发包带上项目桥设置 " + BridgeSettingsStore.RelPath);
        }

        public void OnPostprocessBuild(BuildReport report) => BridgeSettingsStore.Cleanup();

        // 出包失败时 Postprocess 不会被调用：编辑器下次加载脚本时把残留的生成目录清掉
        [InitializeOnLoadMethod]
        private static void CleanupLeftover()
        {
            EditorApplication.delayCall += () =>
            {
                if (!BuildPipeline.isBuildingPlayer) BridgeSettingsStore.Cleanup();
            };
        }
    }
}
