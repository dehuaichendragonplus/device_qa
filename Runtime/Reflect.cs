// 反射工具。给各项目的 IGameAdapter 用：adapter 程序集只许引用 Game.AutoTest，对游戏类型一律按名字反射。
// 原因：用 HybridCLR 的项目里，游戏逻辑程序集通常是热更程序集，出包时被 HybridCLR 从 AOT 集合里摘走，
// AOT 侧任何对它们的硬引用都会让 UnityLinker 失败（报 "Failed to resolve assembly: <热更程序集>"，编辑器里却能编译能跑）。
// 编辑器里源码直接跑，设备上热更 dll 由游戏启动流程 Assembly.Load，两种情况下 AppDomain 里都找得到这些类型，按名字取即可。
// 约定：找不到类型 / 成员一律返回 null，不抛；被调成员自己抛的异常（如 GameManager 未初始化）原样抛给调用方，adapter 用 try 包住。
using System;
using System.Collections.Generic;
using System.Reflection;

namespace AutoTest
{
    public static class Reflect
    {
        public const BindingFlags Any = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static | BindingFlags.FlattenHierarchy;
        private static readonly Dictionary<string, Type> s_types = new Dictionary<string, Type>();

        /// <summary>按全名找类型（"MyGame.GameManager"）。assembly 给了先在同名程序集里找，再扫全部已加载程序集。
        /// 热更 dll 加载前返回 null 且不缓存，之后再查就有了。</summary>
        public static Type FindType(string fullName, string assembly = null)
        {
            if (string.IsNullOrEmpty(fullName)) return null;
            lock (s_types) if (s_types.TryGetValue(fullName, out var cached)) return cached;
            Type found = null;
            var asms = AppDomain.CurrentDomain.GetAssemblies();
            if (!string.IsNullOrEmpty(assembly))
                foreach (var a in asms)
                    if (a.GetName().Name == assembly && (found = SafeGetType(a, fullName)) != null) break;
            if (found == null)
                foreach (var a in asms)
                    if ((found = SafeGetType(a, fullName)) != null) break;
            if (found != null) lock (s_types) s_types[fullName] = found;
            return found;
        }

        /// <summary>静态属性 / 字段（含私有）。</summary>
        public static object GetStatic(Type t, string name) => GetMember(t, null, name);

        /// <summary>实例属性 / 字段（含私有，沿基类链；显式实现的接口属性也认）。target 为 null 返回 null。</summary>
        public static object Get(object target, string name) => target == null ? null : GetMember(target.GetType(), target, name);

        /// <summary>调方法。静态：target 传 null、t 必填；实例：t 可传 null。按名字 + 参数个数 + 实参类型匹配，可选参数不自动补，按完整形参传。</summary>
        public static object Call(Type t, object target, string name, params object[] args)
            => Invoke(FindMethod(t ?? target?.GetType(), name, null, args), target, args);

        /// <summary>调泛型方法，typeArgs 是泛型实参（如 GetModel&lt;ModelHome&gt;() → typeArgs = [ModelHome]）。</summary>
        public static object CallGeneric(Type t, object target, string name, Type[] typeArgs, params object[] args)
        {
            var m = FindMethod(t ?? target?.GetType(), name, typeArgs?.Length ?? 0, args);
            if (m == null) return null;
            try { m = m.MakeGenericMethod(typeArgs); }
            catch (Exception) { return null; }
            return Invoke(m, target, args);
        }

        /// <summary>枚举成员转 int（"MyGame.ItemType" 的 "Coin"）；找不到返回 fallback。</summary>
        public static int EnumValue(Type enumType, string member, int fallback = -1)
        {
            try { return enumType != null && enumType.IsEnum ? Convert.ToInt32(Enum.Parse(enumType, member)) : fallback; }
            catch (Exception) { return fallback; }
        }

        /// <summary>object → int，null / 不可转返回 fallback（Convert.ToInt32(null) 会给 0，这里不要那个语义）。</summary>
        public static int AsInt(object v, int fallback = -1)
        {
            if (v == null) return fallback;
            try { return Convert.ToInt32(v); }
            catch (Exception) { return fallback; }
        }

        public static bool AsBool(object v) => v is bool b && b;

        // ---------------------------------------------------------------- 内部

        private static Type SafeGetType(Assembly a, string fullName)
        {
            try { return a.GetType(fullName, false); }
            catch (Exception) { return null; }
        }

        private static object GetMember(Type t, object target, string name)
        {
            if (t == null || string.IsNullOrEmpty(name)) return null;
            for (var cur = t; cur != null; cur = cur.BaseType)
            {
                var p = cur.GetProperty(name, Any);
                if (p != null && p.GetIndexParameters().Length == 0 && p.CanRead) return Unwrap(() => p.GetValue(target));
                var f = cur.GetField(name, Any);
                if (f != null) return f.GetValue(target);
            }
            if (target != null)
                foreach (var i in t.GetInterfaces())
                {
                    var p = i.GetProperty(name);
                    if (p != null && p.CanRead) return Unwrap(() => p.GetValue(target));
                }
            return null;
        }

        private static MethodInfo FindMethod(Type t, string name, int? genericArgs, object[] args)
        {
            if (t == null || string.IsNullOrEmpty(name)) return null;
            args = args ?? Array.Empty<object>();
            MethodInfo loose = null;
            for (var cur = t; cur != null; cur = cur.BaseType)
                foreach (var m in cur.GetMethods(Any))
                {
                    if (m.Name != name) continue;
                    var ps = m.GetParameters();
                    if (ps.Length != args.Length) continue;
                    if (genericArgs == null ? m.IsGenericMethodDefinition : (!m.IsGenericMethodDefinition || m.GetGenericArguments().Length != genericArgs.Value)) continue;
                    if (ArgsMatch(ps, args)) return m;
                    loose = loose ?? m;
                }
            return loose;   // 没有类型完全匹配的（如形参是泛型参数）就退回第一个同名同个数的
        }

        private static bool ArgsMatch(ParameterInfo[] ps, object[] args)
        {
            for (var i = 0; i < ps.Length; i++)
            {
                var pt = ps[i].ParameterType;
                if (pt.IsGenericParameter) continue;
                if (args[i] == null) { if (pt.IsValueType && Nullable.GetUnderlyingType(pt) == null) return false; continue; }
                if (!pt.IsInstanceOfType(args[i])) return false;
            }
            return true;
        }

        private static object Invoke(MethodInfo m, object target, object[] args)
        {
            if (m == null) return null;
            return Unwrap(() => m.Invoke(target, args));
        }

        private static object Unwrap(Func<object> f)
        {
            try { return f(); }
            catch (TargetInvocationException e) { throw e.InnerException ?? e; }
        }
    }
}
