// BI 旁路（桥 1.5）：每帧轮询配置指定的"待发队列"，按对象引用找出新入队的元素并解码。项目零改动。
// 队列、锁、发送计时器都由配置（项目配置的 bi 段）指定；SDK 定时批量上传时，用 hold_* 在队列为空时压住计时器，免得新事件入队当帧就被发走、轮询看不到。
// 挂上时队列里已有的（含启动时从 local_bi 回灌的旧事件）记作基线，不当新事件报。
// 元素有 PayloadType（string）+ Payload（ByteString / byte[]）时，按类型名在所有程序集里找带静态 Parser 的 protobuf 消息类解码，再用 Google.Protobuf.JsonFormatter 转 JSON。
// 漏抓与对策：SDK 队列空着时发送计时器一直涨，过了门槛后新事件入队的当帧 Update 就被发走，LateUpdate 永远看不到（空闲 > 16 秒后的下一条必漏，真机实测）。
// 配置可选 hold_owner / hold_field / hold_max：旁路开着且队列为空时把计时器压在 hold_max，事件入队当帧不会被发走；队列非空时不压，SDK 照常上传（最多晚约 0.5 秒）。
using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using UnityEngine;

namespace AutoTest
{
    public static class BiQueueTap
    {
        private const int Capacity = 2000;
        private static string s_queueExpr, s_lockExpr;
        private static object s_queue, s_lock;
        private static bool s_active;
        private static HashSet<object> s_seen = new HashSet<object>(UiRules.RefEq.Instance);
        private static readonly List<Dictionary<string, object>> s_events = new List<Dictionary<string, object>>();
        private static long s_seq;
        private static int s_rebindAt;
        private static string s_lastError;
        private static string s_holdOwnerExpr, s_holdFieldName;
        private static double s_holdMax;
        private static object s_holdOwner;
        private static FieldInfo s_holdField;
        private static readonly Dictionary<string, Type> s_msgTypes = new Dictionary<string, Type>();
        internal static Func<int> FrameCount = () => Time.frameCount;                     // 离线夹具里替换（Unity 外调 Time 会崩）
        internal static Func<double> Now = () => Time.realtimeSinceStartup;

        public static Dictionary<string, object> Start(Dictionary<string, object> cfg)
        {
            s_queueExpr = MiniJson.Str(cfg, "queue", "");
            if (s_queueExpr.Length == 0) throw new AutoTestBridge.BridgeError("bad_args", "bi config 缺 queue 表达式");
            s_lockExpr = MiniJson.Str(cfg, "lock", "");
            s_holdOwnerExpr = MiniJson.Str(cfg, "hold_owner", "");
            s_holdFieldName = MiniJson.Str(cfg, "hold_field", "");
            s_holdMax = MiniJson.Num(cfg, "hold_max", 0);
            s_holdOwner = null; s_holdField = null;
            Bind(true);
            var baseline = Snapshot();
            s_seen = new HashSet<object>(baseline, UiRules.RefEq.Instance);
            s_active = true;
            s_lastError = null;
            return new Dictionary<string, object> { ["active"] = true, ["baseline"] = baseline.Count, ["queue_type"] = ReflectExpr.FriendlyName(s_queue.GetType()), ["next"] = s_seq,
                ["hold"] = s_holdField != null ? (object)(s_holdField.DeclaringType.Name + "." + s_holdField.Name + " ≤ " + s_holdMax) : null };
        }

        public static Dictionary<string, object> Stop()
        {
            s_active = false;
            return new Dictionary<string, object> { ["active"] = false, ["captured"] = s_seq };
        }

        public static Dictionary<string, object> Since(long since)
        {
            var r = new List<object>();
            var next = since;
            foreach (var e in s_events)
            {
                var seq = (long)e["seq"];
                if (seq > since) { r.Add(e); next = seq; }
            }
            var d = new Dictionary<string, object> { ["events"] = r, ["next"] = next, ["active"] = s_active };
            if (s_lastError != null) d["error"] = s_lastError;
            return d;
        }

        /// <summary>桥每帧 LateUpdate 调。</summary>
        public static void Tick()
        {
            if (!s_active) return;
            try
            {
                if (FrameCount() >= s_rebindAt) Bind(false);   // SDK 可能重建队列对象，隔一会儿重新求值一次
                var items = Snapshot();
                var now = new HashSet<object>(items, UiRules.RefEq.Instance);
                foreach (var it in items)
                {
                    if (s_seen.Contains(it)) continue;
                    s_seq++;
                    var e = Decode(it);
                    e["seq"] = s_seq;
                    e["frame"] = FrameCount();
                    e["t"] = Math.Round(Now(), 3);
                    s_events.Add(e);
                    if (s_events.Count > Capacity) s_events.RemoveAt(0);
                }
                s_seen = now;
                if (items.Count == 0) Hold();
            }
            catch (Exception e)
            {
                s_lastError = e.GetType().Name + ": " + e.Message;
            }
        }

        /// <summary>队列为空时把发送计时器压到 hold_max 以下（只压大不压小，不碰别的字段）。</summary>
        private static void Hold()
        {
            if (s_holdField == null) return;
            var v = Convert.ToDouble(s_holdField.GetValue(s_holdOwner));
            if (v > s_holdMax) s_holdField.SetValue(s_holdOwner, Convert.ChangeType(s_holdMax, s_holdField.FieldType));
        }

        private static void BindHold(bool strict)
        {
            if (s_holdOwnerExpr.Length == 0 || s_holdFieldName.Length == 0) return;
            object o;
            try { o = ReflectExpr.Eval(s_holdOwnerExpr, null); }
            catch (AutoTestBridge.BridgeError) when (!strict) { return; }
            if (o == null) { if (strict) throw new AutoTestBridge.BridgeError("not_found", "hold_owner 求值为 null"); return; }
            if (ReferenceEquals(o, s_holdOwner) && s_holdField != null) return;
            FieldInfo f = null;
            for (var t = o.GetType(); t != null && f == null; t = t.BaseType)
                f = t.GetField(s_holdFieldName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly);
            if (f == null || !(f.FieldType == typeof(float) || f.FieldType == typeof(double) || f.FieldType == typeof(int) || f.FieldType == typeof(long)))
            {
                if (strict) throw new AutoTestBridge.BridgeError("not_found", o.GetType().Name + " 上没有数值实例字段 " + s_holdFieldName);
                return;
            }
            s_holdOwner = o; s_holdField = f;
        }

        private static void Bind(bool strict)
        {
            s_rebindAt = FrameCount() + 60;
            object q;
            try { q = ReflectExpr.Eval(s_queueExpr, null); }
            catch (AutoTestBridge.BridgeError) when (!strict) { return; }
            if (!(q is IEnumerable))
            {
                if (strict) throw new AutoTestBridge.BridgeError("not_found", "queue 表达式求出的不是集合：" + (q == null ? "null" : q.GetType().Name));
                return;
            }
            if (!ReferenceEquals(q, s_queue) && s_queue != null && !strict)
                s_seen = new HashSet<object>(UiRules.RefEq.Instance);   // 新队列对象：里面的都算新事件
            s_queue = q;
            BindHold(strict);
            s_lock = null;
            if (s_lockExpr.Length > 0)
            {
                try { s_lock = ReflectExpr.Eval(s_lockExpr, null); }
                catch (AutoTestBridge.BridgeError) when (!strict) { }
            }
        }

        private static List<object> Snapshot()
        {
            var l = new List<object>();
            if (!(s_queue is IEnumerable en)) return l;
            if (s_lock != null)
                lock (s_lock) { foreach (var x in en) if (x != null) l.Add(x); }
            else
                foreach (var x in en) if (x != null) l.Add(x);
            return l;
        }

        private static Dictionary<string, object> Decode(object item)
        {
            var d = new Dictionary<string, object>();
            var payloadType = Reflect.Get(item, "PayloadType") as string;
            var payload = Reflect.Get(item, "Payload");
            if (!string.IsNullOrEmpty(payloadType) && payload != null)
            {
                d["payload_type"] = payloadType;
                try
                {
                    var bytes = payload as byte[] ?? Reflect.Call(null, payload, "ToByteArray") as byte[];
                    var msg = ParseProto(payloadType, bytes);
                    if (msg != null)
                    {
                        var json = ProtoJson(msg);
                        var tree = json != null ? MiniJson.Parse(json) : ReflectExpr.ToTree(msg, 4, new HashSet<object>(UiRules.RefEq.Instance));
                        d["data"] = tree;
                        var evt = FindEventType(tree, 0) ?? OneofCase(msg);   // 先认 *EventType 字段，没有再取 oneof 当前选中的分支（自定义 BI 消息常见写法）
                        d["name"] = evt != null ? payloadType + ":" + evt : payloadType;
                        return d;
                    }
                    d["name"] = payloadType;
                    d["bytes"] = bytes?.Length ?? 0;
                    d["note"] = "没找到消息类 " + payloadType + "，未解码";
                }
                catch (Exception e)
                {
                    d["name"] = payloadType;
                    d["decode_error"] = e.GetType().Name + ": " + e.Message;
                }
                return d;
            }
            d["name"] = item.GetType().Name;
            d["data"] = ReflectExpr.ToTree(item, 3, new HashSet<object>(UiRules.RefEq.Instance));
            return d;
        }

        private static object ParseProto(string typeName, byte[] bytes)
        {
            if (bytes == null) return null;
            if (!s_msgTypes.TryGetValue(typeName, out var t))
            {
                foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type[] types;
                    try { types = asm.GetTypes(); } catch (ReflectionTypeLoadException e) { types = e.Types; } catch (Exception) { continue; }
                    foreach (var x in types)
                        if (x != null && x.Name == typeName && x.GetProperty("Parser", BindingFlags.Public | BindingFlags.Static) != null) { t = x; break; }
                    if (t != null) break;
                }
                s_msgTypes[typeName] = t;   // 没找到也缓存（协议程序集是 AOT，启动即加载）
            }
            if (t == null) return null;
            var parser = t.GetProperty("Parser", BindingFlags.Public | BindingFlags.Static).GetValue(null);
            var m = parser.GetType().GetMethod("ParseFrom", new[] { typeof(byte[]) });
            return m?.Invoke(parser, new object[] { bytes });
        }

        private static MethodInfo s_format;
        private static object s_formatter;

        private static string ProtoJson(object msg)
        {
            if (s_format == null)
            {
                var jf = Reflect.FindType("Google.Protobuf.JsonFormatter");
                s_formatter = jf?.GetProperty("Default", BindingFlags.Public | BindingFlags.Static)?.GetValue(null);
                if (s_formatter == null) return null;
                foreach (var m in jf.GetMethods(BindingFlags.Public | BindingFlags.Instance))
                    if (m.Name == "Format" && m.ReturnType == typeof(string) && m.GetParameters().Length == 1) { s_format = m; break; }
                if (s_format == null) return null;
            }
            return s_format.Invoke(s_formatter, new[] { msg }) as string;
        }

        /// <summary>在解码出的 JSON 里深度优先找第一个键名以 EventType / eventType 结尾的字符串值，当事件名。</summary>
        /// <summary>protobuf 生成类里每个 oneof 都有一个 public 的 XxxCase 枚举属性（生成代码自己的 Equals / WriteTo 也用它，IL2CPP 不会裁掉）；
        /// 返回第一个不是 None 的分支名，多个 oneof 用 "/" 连起来。没有 oneof 返回 null。</summary>
        internal static string OneofCase(object msg)
        {
            if (msg == null) return null;
            List<string> hit = null;
            foreach (var p in msg.GetType().GetProperties(BindingFlags.Public | BindingFlags.Instance))
            {
                if (!p.Name.EndsWith("Case", StringComparison.Ordinal) || !p.PropertyType.IsEnum || p.GetIndexParameters().Length != 0) continue;
                object v;
                try { v = p.GetValue(msg); } catch (Exception) { continue; }
                if (v == null || Convert.ToInt64(v) == 0) continue;   // 0 = None（protoc 固定）
                (hit ??= new List<string>()).Add(v.ToString());
            }
            return hit == null ? null : string.Join("/", hit);
        }

        private static string FindEventType(object node, int depth)
        {
            if (depth > 6) return null;
            if (node is Dictionary<string, object> d)
            {
                foreach (var kv in d)
                    if (kv.Value is string s && kv.Key.EndsWith("ventType", StringComparison.Ordinal)) return s;
                foreach (var kv in d)
                {
                    var r = FindEventType(kv.Value, depth + 1);
                    if (r != null) return r;
                }
            }
            else if (node is List<object> l)
                foreach (var x in l)
                {
                    var r = FindEventType(x, depth + 1);
                    if (r != null) return r;
                }
            return null;
        }
    }
}
