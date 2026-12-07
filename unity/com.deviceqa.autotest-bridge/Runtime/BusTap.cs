// 事件总线旁听（桥 1.5）：按配置找到"静态泛型订阅方法"，对每个实现事件基接口的具体引用类型逐个订阅，收到的事件记进缓冲。项目零改动。
// 总线类型、订阅方法、事件基接口都由配置（项目配置的 bus 段）指定。
// 为什么逐类型订阅：常见的事件总线 Dispatch<T> 只按精确类型 typeof(T) 查表，订阅基接口什么都收不到。
// 配置：type（总线类型名）、subscribe / unsubscribe（静态泛型方法名，参数是只有一个按值参数的委托，如 Action<T>）、
//       event_base（事件基接口 / 基类）、include / exclude（可选，事件类型全名的正则）、depth（事件内容展开深度，默认 2）。
// 限制：值类型事件跳过（IL2CPP 下按反射造值类型泛型实例不可靠）；委托参数带 in / ref 的总线不支持。
using System;
using System.Collections.Generic;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Threading;
using UnityEngine;

namespace AutoTest
{
    public static class BusTap
    {
        private const int Capacity = 2000;
        private static readonly object s_lock = new object();
        private static readonly List<Dictionary<string, object>> s_events = new List<Dictionary<string, object>>();
        private static readonly List<KeyValuePair<MethodInfo, Delegate>> s_subs = new List<KeyValuePair<MethodInfo, Delegate>>();
        private static long s_seq;
        private static int s_depth = 2;
        private static int s_mainThread = -1;
        private static bool s_active;
        internal static Func<int> FrameCount = () => Time.frameCount;                     // 离线夹具里替换
        internal static Func<double> Now = () => Time.realtimeSinceStartup;

        public static Dictionary<string, object> Start(Dictionary<string, object> cfg)
        {
            if (cfg == null) throw new AutoTestBridge.BridgeError("bad_args", "bus 需要 config（type / subscribe / event_base）");
            Stop();
            var busType = ReflectExpr.ResolveType(MiniJson.Str(cfg, "type", "")) ?? throw new AutoTestBridge.BridgeError("not_found", "找不到总线类型 " + MiniJson.Str(cfg, "type", ""));
            var baseType = ReflectExpr.ResolveType(MiniJson.Str(cfg, "event_base", "")) ?? throw new AutoTestBridge.BridgeError("not_found", "找不到事件基类型 " + MiniJson.Str(cfg, "event_base", ""));
            var sub = FindGeneric(busType, MiniJson.Str(cfg, "subscribe", "Subscribe")) ?? throw new AutoTestBridge.BridgeError("not_found", ReflectExpr.FriendlyName(busType) + " 上没有\"参数是单参委托\"的静态泛型订阅方法");
            var unsub = FindGeneric(busType, MiniJson.Str(cfg, "unsubscribe", "Unsubscribe"));
            var inc = MiniJson.Str(cfg, "include", "");
            var exc = MiniJson.Str(cfg, "exclude", "");
            s_depth = (int)MiniJson.Num(cfg, "depth", 2);
            s_mainThread = Thread.CurrentThread.ManagedThreadId;
            var onDef = typeof(BusTap).GetMethod(nameof(On), BindingFlags.NonPublic | BindingFlags.Static);

            int ok = 0, skippedValue = 0;
            var failed = new List<object>();
            foreach (var t in EventTypes(baseType))
            {
                var name = t.FullName ?? t.Name;
                if (inc.Length > 0 && !Regex.IsMatch(name, inc)) continue;
                if (exc.Length > 0 && Regex.IsMatch(name, exc)) continue;
                if (t.IsValueType) { skippedValue++; continue; }
                try
                {
                    var subT = sub.MakeGenericMethod(t);
                    var delType = subT.GetParameters()[0].ParameterType;
                    var del = Delegate.CreateDelegate(delType, onDef.MakeGenericMethod(t));
                    subT.Invoke(null, new object[] { del });
                    s_subs.Add(new KeyValuePair<MethodInfo, Delegate>(unsub?.MakeGenericMethod(t), del));
                    ok++;
                }
                catch (Exception e)
                {
                    while (e is TargetInvocationException && e.InnerException != null) e = e.InnerException;
                    if (failed.Count < 20) failed.Add(name + "：" + e.GetType().Name + " " + e.Message);
                }
            }
            s_active = true;
            return new Dictionary<string, object> { ["active"] = true, ["subscribed"] = ok, ["skipped_value_types"] = skippedValue, ["failed"] = failed, ["next"] = s_seq };
        }

        public static Dictionary<string, object> Stop()
        {
            var n = 0;
            foreach (var kv in s_subs)
            {
                if (kv.Key == null) continue;
                try { kv.Key.Invoke(null, new object[] { kv.Value }); n++; }
                catch (Exception) { }
            }
            s_subs.Clear();
            s_active = false;
            return new Dictionary<string, object> { ["active"] = false, ["unsubscribed"] = n, ["captured"] = s_seq };
        }

        public static Dictionary<string, object> Since(long since)
        {
            var r = new List<object>();
            var next = since;
            lock (s_lock)
            {
                foreach (var e in s_events)
                {
                    var seq = (long)e["seq"];
                    if (seq > since) { r.Add(e); next = seq; }
                }
            }
            return new Dictionary<string, object> { ["events"] = r, ["next"] = next, ["active"] = s_active };
        }

        // 每个事件类型 MakeGenericMethod 出一份；引用类型共享同一份 __Canon 代码
        private static void On<T>(T e)
        {
            var d = new Dictionary<string, object> { ["type"] = e == null ? typeof(T).Name : ReflectExpr.FriendlyName(e.GetType()) };
            var main = Thread.CurrentThread.ManagedThreadId == s_mainThread;
            try { d["data"] = ReflectExpr.ToTree(e, s_depth, new HashSet<object>(UiRules.RefEq.Instance)); }
            catch (Exception ex) { d["data_error"] = ex.GetType().Name + ": " + ex.Message; }
            if (main)
            {
                d["frame"] = FrameCount();
                d["t"] = Math.Round(Now(), 3);
            }
            else d["thread"] = Thread.CurrentThread.ManagedThreadId;
            lock (s_lock)
            {
                d["seq"] = ++s_seq;
                s_events.Add(d);
                if (s_events.Count > Capacity) s_events.RemoveAt(0);
            }
        }

        // 让 IL2CPP 生成 On<__Canon> 的共享实例（反射 MakeGenericMethod 出来的引用类型实例都落到它上面）
        [UnityEngine.Scripting.Preserve]
        private static void KeepAot() => On<object>(null);

        private static MethodInfo FindGeneric(Type bus, string name)
        {
            foreach (var m in bus.GetMethods(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static))
            {
                if (m.Name != name || !m.IsGenericMethodDefinition || m.GetGenericArguments().Length != 1) continue;
                var ps = m.GetParameters();
                if (ps.Length != 1) continue;
                var pt = ps[0].ParameterType;
                if (pt.BaseType != typeof(MulticastDelegate)) continue;
                var inv = pt.GetMethod("Invoke");
                var ips = inv?.GetParameters();
                if (ips == null || ips.Length != 1 || ips[0].ParameterType.IsByRef) continue;
                return m;
            }
            return null;
        }

        private static IEnumerable<Type> EventTypes(Type baseType)
        {
            foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
            {
                if (asm.GetName().Name.StartsWith("Game.AutoTest", StringComparison.Ordinal)) continue;
                Type[] types;
                try { types = asm.GetTypes(); }
                catch (ReflectionTypeLoadException e) { types = e.Types; }
                catch (Exception) { continue; }
                foreach (var t in types)
                {
                    if (t == null || t.IsAbstract || t.IsInterface || t.ContainsGenericParameters) continue;
                    if (!baseType.IsAssignableFrom(t)) continue;
                    yield return t;
                }
            }
        }
    }
}
