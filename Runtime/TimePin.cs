// 时间偏移（桥 1.5）：把配置（项目配置的 time 段）指定的"时间偏移字段"每帧钉在"基准 + 偏移"。
// 为什么要每帧钉：SDK 的服务器时间偏移通常在每次回包 / 心跳时被重算，一次性写入几秒后就被冲掉。
// 做法：字段值 ≠ 上次写入值 → 说明游戏重算过 → 把新值当基准，再写回 基准 + 偏移。重算到下一次 LateUpdate 之间有不到一帧的窗口读到真实时间。
// 配置：owner（表达式，求出持有字段的对象；静态字段时求出类型以外的任意值都不行，静态字段写 owner 为空、field 写 "类型全名.字段"）、field（字段名）、
//       unit_ms（字段单位换算成毫秒的倍数，默认 1）、now（可选表达式，status 时一并返回"游戏眼里的现在"）。
using System;
using System.Collections.Generic;
using System.Reflection;

namespace AutoTest
{
    public static class TimePin
    {
        private static object s_owner;
        private static FieldInfo s_field;
        private static double s_unitMs = 1;
        private static long s_shiftMs;
        private static double s_baseline;
        private static double s_lastWritten;
        private static bool s_active;
        private static string s_now;
        private static int s_resyncs;

        public static Dictionary<string, object> Shift(Dictionary<string, object> cfg, double seconds)
        {
            Bind(cfg);
            var cur = Read();
            if (!s_active) { s_baseline = cur; s_resyncs = 0; }
            else if (cur != s_lastWritten) { s_baseline = cur; s_resyncs++; }
            s_shiftMs = (long)Math.Round(seconds * 1000);
            s_active = true;
            Apply();
            return Status(cfg);
        }

        public static Dictionary<string, object> Reset(Dictionary<string, object> cfg)
        {
            if (s_active)
            {
                var cur = Read();
                if (cur != s_lastWritten) s_baseline = cur;
                Write(s_baseline);
            }
            s_active = false;
            s_shiftMs = 0;
            return Status(cfg);
        }

        public static Dictionary<string, object> Status(Dictionary<string, object> cfg)
        {
            var d = new Dictionary<string, object>
            {
                ["active"] = s_active, ["shift_seconds"] = s_shiftMs / 1000.0, ["resyncs"] = s_resyncs,
            };
            if (s_field != null) d["field_value"] = Read();
            var now = cfg != null ? MiniJson.Str(cfg, "now", s_now ?? "") : s_now ?? "";
            if (now.Length > 0)
            {
                try { d["now"] = ReflectExpr.ToTree(ReflectExpr.Eval(now, null), 1, new HashSet<object>()); }
                catch (Exception e) { d["now_error"] = e.Message; }
            }
            return d;
        }

        /// <summary>桥每帧 LateUpdate 调。</summary>
        public static void Tick()
        {
            if (!s_active || s_field == null) return;
            try
            {
                var cur = Read();
                if (cur == s_lastWritten) return;
                s_baseline = cur;
                s_resyncs++;
                Apply();
            }
            catch (Exception e)
            {
                s_active = false;
                UnityEngine.Debug.LogWarning("[AutoTest] 时间偏移钉住失败，已停止：" + e.Message);
            }
        }

        private static void Bind(Dictionary<string, object> cfg)
        {
            if (cfg == null) throw new AutoTestBridge.BridgeError("bad_args", "time 需要 config（owner / field）");
            var fieldName = MiniJson.Str(cfg, "field", "");
            if (fieldName.Length == 0) throw new AutoTestBridge.BridgeError("bad_args", "time config 缺 field");
            s_unitMs = MiniJson.Num(cfg, "unit_ms", 1);
            s_now = MiniJson.Str(cfg, "now", null);
            var ownerExpr = MiniJson.Str(cfg, "owner", "");
            object owner = null;
            Type t;
            if (ownerExpr.Length > 0)
            {
                owner = ReflectExpr.Eval(ownerExpr, null) ?? throw new AutoTestBridge.BridgeError("null_ref", "owner 求值为 null（SDK 未初始化？）：" + ownerExpr);
                t = owner.GetType();
            }
            else
            {
                var dot = fieldName.LastIndexOf('.');
                if (dot <= 0) throw new AutoTestBridge.BridgeError("bad_args", "静态字段写成 \"类型全名.字段\"");
                t = ReflectExpr.ResolveType(fieldName.Substring(0, dot)) ?? throw new AutoTestBridge.BridgeError("not_found", "找不到类型 " + fieldName.Substring(0, dot));
                fieldName = fieldName.Substring(dot + 1);
            }
            FieldInfo f = null;
            for (var x = t; x != null && f == null; x = x.BaseType)
                f = x.GetField(fieldName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static | BindingFlags.DeclaredOnly);
            if (f == null) throw new AutoTestBridge.BridgeError("not_found", ReflectExpr.FriendlyName(t) + " 上没有字段 " + fieldName);
            var ft = f.FieldType;
            if (ft != typeof(long) && ft != typeof(int) && ft != typeof(double) && ft != typeof(float))
                throw new AutoTestBridge.BridgeError("bad_args", "时间偏移字段必须是数值，实际 " + ReflectExpr.FriendlyName(ft));
            if (s_active && (!ReferenceEquals(owner, s_owner) || f != s_field))
            {
                // 换了绑定对象（SDK 重建等）：旧的停掉，新对象从当前值起算
                s_active = false;
            }
            s_owner = f.IsStatic ? null : owner;
            s_field = f;
        }

        private static double Read() => Convert.ToDouble(s_field.GetValue(s_owner)) * s_unitMs;

        private static void Write(double ms)
        {
            var raw = ms / s_unitMs;
            s_field.SetValue(s_owner, Convert.ChangeType(Math.Round(raw), s_field.FieldType));
            s_lastWritten = Read();
        }

        private static void Apply() => Write(s_baseline + s_shiftMs);
    }
}
