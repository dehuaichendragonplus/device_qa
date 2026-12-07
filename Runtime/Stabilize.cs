// 截图稳定化（桥 1.4）：freeze / unfreeze 暂停一切动画，hide / show 按名字藏节点。
// 通用：只用 Unity API + 按全名反射 DOTween / Spine，工程里没有就跳过；每一项都记原值，unfreeze / show 原样恢复。
// 已知限制：用 Time.unscaledTime / 自写协程驱动的动画停不住，这类区域截图时继续用遮罩。
using System;
using System.Collections.Generic;
using System.Reflection;
using System.Text.RegularExpressions;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace AutoTest
{
    public static class Stabilize
    {
        private static bool s_frozen;
        private static float s_timeScale;
        private static readonly List<KeyValuePair<Animator, float>> s_animators = new List<KeyValuePair<Animator, float>>();
        private static readonly List<ParticleSystem> s_particles = new List<ParticleSystem>();
        private static readonly List<KeyValuePair<Component, float>> s_spines = new List<KeyValuePair<Component, float>>();
        private static readonly List<KeyValuePair<MemberInfo, object>> s_dotween = new List<KeyValuePair<MemberInfo, object>>();
        private static readonly List<KeyValuePair<AnimationState, float>> s_legacy = new List<KeyValuePair<AnimationState, float>>();

        public static Dictionary<string, object> Freeze()
        {
            if (s_frozen) return new Dictionary<string, object> { ["already"] = true };
            s_frozen = true;
            s_timeScale = Time.timeScale;
            Time.timeScale = 0f;

            foreach (var a in UnityEngine.Object.FindObjectsByType<Animator>(FindObjectsInactive.Exclude, FindObjectsSortMode.None))
            {
                s_animators.Add(new KeyValuePair<Animator, float>(a, a.speed));
                a.speed = 0f;
            }
            foreach (var anim in UnityEngine.Object.FindObjectsByType<Animation>(FindObjectsInactive.Exclude, FindObjectsSortMode.None))
                foreach (AnimationState st in anim)
                {
                    s_legacy.Add(new KeyValuePair<AnimationState, float>(st, st.speed));
                    st.speed = 0f;
                }
            foreach (var p in UnityEngine.Object.FindObjectsByType<ParticleSystem>(FindObjectsInactive.Exclude, FindObjectsSortMode.None))
            {
                if (!p.isPlaying) continue;
                p.Pause(false);
                s_particles.Add(p);
            }
            foreach (var typeName in new[] { "Spine.Unity.SkeletonAnimation", "Spine.Unity.SkeletonGraphic" })
            {
                var t = Reflect.FindType(typeName);
                var f = t?.GetField("timeScale", BindingFlags.Public | BindingFlags.Instance);
                if (f == null || f.FieldType != typeof(float)) continue;
                foreach (var o in UnityEngine.Object.FindObjectsByType(t, FindObjectsInactive.Exclude, FindObjectsSortMode.None))
                {
                    var c = (Component)o;
                    s_spines.Add(new KeyValuePair<Component, float>(c, (float)f.GetValue(c)));
                    f.SetValue(c, 0f);
                }
            }
            var dt = Reflect.FindType("DG.Tweening.DOTween");
            if (dt != null)
                foreach (var name in new[] { "timeScale", "unscaledTimeScale" })   // 全局倍率，SetUpdate(true) 的独立时间补间也吃 unscaledTimeScale（新版 DOTween 才有）
                {
                    MemberInfo m = dt.GetField(name, BindingFlags.Public | BindingFlags.Static);
                    if (m == null) m = dt.GetProperty(name, BindingFlags.Public | BindingFlags.Static);
                    if (m == null) continue;
                    s_dotween.Add(new KeyValuePair<MemberInfo, object>(m, GetStatic(m)));
                    SetStatic(m, 0f);
                }

            return new Dictionary<string, object>
            {
                ["time_scale_was"] = (double)s_timeScale,
                ["animators"] = s_animators.Count,
                ["legacy_animations"] = s_legacy.Count,
                ["particles"] = s_particles.Count,
                ["spine"] = s_spines.Count,
                ["dotween"] = dt == null ? "absent" : s_dotween.Count > 0 ? "paused" : "no_timescale_member",
            };
        }

        public static Dictionary<string, object> Unfreeze()
        {
            if (!s_frozen) return new Dictionary<string, object> { ["already"] = true };
            var r = new Dictionary<string, object>
            {
                ["animators"] = s_animators.Count, ["legacy_animations"] = s_legacy.Count, ["particles"] = s_particles.Count, ["spine"] = s_spines.Count,
            };
            foreach (var kv in s_animators) if (kv.Key != null) kv.Key.speed = kv.Value;
            foreach (var kv in s_legacy) if (kv.Key != null) kv.Key.speed = kv.Value;
            foreach (var p in s_particles) if (p != null && p.isPaused) p.Play(false);
            foreach (var kv in s_spines)
                if (kv.Key != null) kv.Key.GetType().GetField("timeScale", BindingFlags.Public | BindingFlags.Instance)?.SetValue(kv.Key, kv.Value);
            foreach (var kv in s_dotween) SetStatic(kv.Key, kv.Value);
            Time.timeScale = s_timeScale;
            s_animators.Clear(); s_legacy.Clear(); s_particles.Clear(); s_spines.Clear(); s_dotween.Clear();
            s_frozen = false;
            r["time_scale"] = (double)Time.timeScale;
            return r;
        }

        public static bool Frozen => s_frozen;

        private static object GetStatic(MemberInfo m) => m is FieldInfo f ? f.GetValue(null) : ((PropertyInfo)m).GetValue(null);

        private static void SetStatic(MemberInfo m, object v)
        {
            try
            {
                if (m is FieldInfo f) f.SetValue(null, Convert.ChangeType(v, f.FieldType));
                else if (m is PropertyInfo p && p.CanWrite) p.SetValue(null, Convert.ChangeType(v, p.PropertyType));
            }
            catch (Exception e) { Debug.LogWarning("[AutoTest] DOTween." + m.Name + " 设置失败：" + e.Message); }
        }

        // ---------------------------------------------------------------- hide / show

        private static readonly List<GameObject> s_hidden = new List<GameObject>();

        /// <summary>把节点名或路径匹配 pattern（正则，不分大小写）的激活节点 SetActive(false)；匹配到的节点不再往下找。超过 max 个报错，防止误藏整棵树。</summary>
        public static Dictionary<string, object> Hide(string pattern, int max, GameObject ddolProbe)
        {
            Regex re;
            try { re = new Regex(pattern, RegexOptions.IgnoreCase); }
            catch (ArgumentException e) { throw new AutoTestBridge.BridgeError("bad_args", "pattern 不是合法正则：" + e.Message); }
            var hits = new List<GameObject>();
            foreach (var root in Roots(ddolProbe)) Walk(root.transform, re, hits);
            if (hits.Count > max)
            {
                var sample = new List<object>();
                for (var i = 0; i < hits.Count && i < 10; i++) sample.Add(AutoTestBridge.PathOf(hits[i].transform));
                throw new AutoTestBridge.BridgeError("bad_args", "pattern 匹配到 " + hits.Count + " 个节点（上限 " + max + "），收紧 pattern 或调大 max；前 10 个：" + string.Join(", ", sample));
            }
            var paths = new List<object>();
            foreach (var go in hits)
            {
                paths.Add(AutoTestBridge.PathOf(go.transform));
                go.SetActive(false);
                if (!s_hidden.Contains(go)) s_hidden.Add(go);
            }
            return new Dictionary<string, object> { ["hidden"] = paths, ["total_hidden"] = s_hidden.Count };
        }

        /// <summary>恢复 hide 藏掉的节点；pattern 为空恢复全部。</summary>
        public static Dictionary<string, object> Show(string pattern)
        {
            Regex re = null;
            if (!string.IsNullOrEmpty(pattern))
            {
                try { re = new Regex(pattern, RegexOptions.IgnoreCase); }
                catch (ArgumentException e) { throw new AutoTestBridge.BridgeError("bad_args", "pattern 不是合法正则：" + e.Message); }
            }
            var shown = new List<object>();
            for (var i = s_hidden.Count - 1; i >= 0; i--)
            {
                var go = s_hidden[i];
                if (go == null) { s_hidden.RemoveAt(i); continue; }
                var path = AutoTestBridge.PathOf(go.transform);
                if (re != null && !re.IsMatch(go.name) && !re.IsMatch(path)) continue;
                go.SetActive(true);
                shown.Add(path);
                s_hidden.RemoveAt(i);
            }
            return new Dictionary<string, object> { ["shown"] = shown, ["total_hidden"] = s_hidden.Count };
        }

        private static void Walk(Transform t, Regex re, List<GameObject> hits)
        {
            if (!t.gameObject.activeInHierarchy) return;
            if (re.IsMatch(t.name) || re.IsMatch(AutoTestBridge.PathOf(t))) { hits.Add(t.gameObject); return; }
            for (var i = 0; i < t.childCount; i++) Walk(t.GetChild(i), re, hits);
        }

        /// <summary>所有已加载场景的根节点 + DontDestroyOnLoad 场景的根节点（借桥自己的物体拿到那个场景）。</summary>
        public static List<GameObject> Roots(GameObject ddolProbe)
        {
            var l = new List<GameObject>();
            for (var i = 0; i < SceneManager.sceneCount; i++)
            {
                var s = SceneManager.GetSceneAt(i);
                if (s.isLoaded) l.AddRange(s.GetRootGameObjects());
            }
            if (ddolProbe != null && ddolProbe.scene.IsValid()) l.AddRange(ddolProbe.scene.GetRootGameObjects());
            return l;
        }
    }
}
