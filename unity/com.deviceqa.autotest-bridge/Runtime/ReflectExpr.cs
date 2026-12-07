// 档 1 万能命令（桥 1.4）：成员访问链表达式求值，不是任意 C#。
//   GameManager.ModelSystem.GetModel<Inventory>().GetItemCount(1)
//   Some.Ns.Type.StaticField[3].Prop          （下标：IList 按整数，IDictionary 按键，其余找 Item 索引器）
// 类型：从左取最长一段能解析成类型的前缀；先按全名，再在所有已加载程序集（含 HybridCLR 热更程序集）按短名 / 名字后缀找，重名报 ambiguous 并列候选，不猜。
// 参数：只收 JSON 字面量，按形参类型转换；重载按"个数 + 可转换 + 匹配度"挑，挑不出唯一的报 ambiguous。
// 赋值：带 value 时最后一段必须是字段 / 属性 / 下标。
// 返回：自写的限深度转树（不走 Newtonsoft，避免引用环与 Unity 对象序列化爆炸），再由桥 MiniJson 输出。
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Text;

namespace AutoTest
{
    public static class ReflectExpr
    {
        private const BindingFlags All = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static;
        private static readonly Dictionary<string, Type> s_shortCache = new Dictionary<string, Type>();

        private sealed class Seg
        {
            public string Name;
            public List<string> TypeArgs;      // <...>
            public List<object> CallArgs;      // (...)，null 表示不是调用
            public List<object> Indexers = new List<object>();
            public bool Plain => TypeArgs == null && CallArgs == null && Indexers.Count == 0;
        }

        private static AutoTestBridge.BridgeError Bad(string msg) => new AutoTestBridge.BridgeError("bad_args", msg);

        // ---------------------------------------------------------------- 入口

        /// <summary>求值；hasValue 时把 value 赋给最后一段。返回 {type, value}。</summary>
        public static Dictionary<string, object> Run(string expr, bool hasValue, object value, int depth)
            => Result(Eval(expr, null, hasValue, value), depth);

        /// <summary>变量引用：表达式里写 $name（开头或作参数），由调用方在 vars 里给值（1.5：UI 规则的 $view / $type）。</summary>
        private sealed class VarRef { public string Name; }

        /// <summary>求值，返回原始对象（不转树）。hasValue 时赋值并返回赋值后的值。</summary>
        public static object Eval(string expr, Dictionary<string, object> vars, bool hasValue = false, object value = null)
        {
            var segs = Parse(expr);
            Type type = null;
            object cur = null;
            int start = 0;
            if (segs[0].Name.StartsWith("$"))
            {
                var vn = segs[0].Name.Substring(1);
                if (vars == null || !vars.TryGetValue(vn, out cur)) throw Bad("变量 $" + vn + " 没有给值");
                if (segs[0].TypeArgs != null || segs[0].CallArgs != null) throw Bad("变量 $" + vn + " 后面不能直接跟 <> 或 ()");
                type = cur?.GetType();
                start = 1;
                for (var j = 0; j < segs[0].Indexers.Count; j++)
                {
                    if (cur == null) throw new AutoTestBridge.BridgeError("null_ref", "$" + vn + " 是 null，不能取下标");
                    cur = GetIndex(cur, Arg(segs[0].Indexers[j], vars));
                }
                if (segs.Count == 1)
                {
                    if (hasValue) throw Bad("不能给变量本身赋值");
                    return cur;
                }
                if (cur == null) throw new AutoTestBridge.BridgeError("null_ref", "$" + vn + " 是 null，后面的成员取不了");
                type = cur.GetType();
            }
            else
            {
                // 最长类型前缀
                for (var k = segs.Count; k >= 1 && type == null; k--)
                {
                    // 类型前缀里不能有调用 / 下标；泛型实参只允许出现在前缀最后一段（SDK<INetwork>.Instance）
                    var ok = true;
                    for (var i = 0; i < k; i++)
                        if (segs[i].CallArgs != null || segs[i].Indexers.Count > 0 || (segs[i].TypeArgs != null && i != k - 1)) { ok = false; break; }
                    if (!ok) continue;
                    var name = new StringBuilder();
                    for (var i = 0; i < k; i++) { if (i > 0) name.Append('.'); name.Append(segs[i].Name); }
                    if (segs[k - 1].TypeArgs != null) name.Append('<').Append(string.Join(",", segs[k - 1].TypeArgs)).Append('>');
                    type = ResolveType(name.ToString());
                    if (type != null) start = k;
                }
                if (type == null) throw new AutoTestBridge.BridgeError("not_found", "表达式开头解析不出类型：" + segs[0].Name + "（类型可能在还没加载的热更程序集里，或者拼错了）");
                if (start == segs.Count) throw Bad("只有类型 " + type.FullName + "，没有成员");
            }

            var curType = type;
            var last = segs.Count - 1;
            for (var i = start; i <= last; i++)
            {
                var s = segs[i];
                var isLast = i == last;
                var where = s.Name + "（第 " + (i + 1) + " 段）";
                if (isLast && hasValue && s.CallArgs == null && s.Indexers.Count == 0)
                {
                    SetMember(curType, cur, s.Name, value, where);
                    return GetMember(curType, cur, s.Name, where);
                }
                cur = s.CallArgs != null ? CallMethod(curType, cur, s, where, vars) : GetMember(curType, cur, s.Name, where);
                for (var j = 0; j < s.Indexers.Count; j++)
                {
                    if (cur == null) throw new AutoTestBridge.BridgeError("null_ref", where + " 是 null，不能取下标");
                    var key = Arg(s.Indexers[j], vars);
                    if (isLast && hasValue && j == s.Indexers.Count - 1)
                    {
                        SetIndex(cur, key, value);
                        return GetIndex(cur, key);
                    }
                    cur = GetIndex(cur, key);
                }
                if (!isLast && cur == null) throw new AutoTestBridge.BridgeError("null_ref", where + " 是 null，后面的成员取不了");
                curType = cur?.GetType();
            }
            if (hasValue) throw Bad("赋值时最后一段必须是字段 / 属性 / 下标，不能是方法调用");
            return cur;
        }

        private static object Arg(object a, Dictionary<string, object> vars)
        {
            if (!(a is VarRef r)) return a;
            if (vars == null || !vars.TryGetValue(r.Name, out var v)) throw Bad("变量 $" + r.Name + " 没有给值");
            return v;
        }

        private static Dictionary<string, object> Result(object v, int depth)
        {
            var tree = ToTree(v, Math.Max(0, depth), new HashSet<object>(RefEq.Instance));
            var json = MiniJson.Serialize(tree);
            object outv = tree;
            if (json.Length > 64 * 1024) outv = json.Substring(0, 64 * 1024) + "…（已截断，原长 " + json.Length + "，调小 depth 或取更深的成员）";
            return new Dictionary<string, object> { ["type"] = v == null ? "null" : FriendlyName(v.GetType()), ["value"] = outv };
        }

        // ---------------------------------------------------------------- 解析

        private static List<Seg> Parse(string expr)
        {
            if (string.IsNullOrWhiteSpace(expr)) throw Bad("expr 为空");
            var segs = new List<Seg>();
            var p = 0;
            var n = expr.Length;
            while (true)
            {
                SkipWs(expr, ref p);
                var st = p;
                if (p < n && expr[p] == '$') p++;
                while (p < n && (char.IsLetterOrDigit(expr[p]) || expr[p] == '_' || expr[p] == '+' || expr[p] == '`')) p++;
                if (p == st || (p == st + 1 && expr[st] == '$')) throw Bad("第 " + (st + 1) + " 个字符处应为成员名：" + expr);
                var seg = new Seg { Name = expr.Substring(st, p - st) };
                SkipWs(expr, ref p);
                if (p < n && expr[p] == '<')
                {
                    var close = Match(expr, p, '<', '>');
                    seg.TypeArgs = SplitTop(expr.Substring(p + 1, close - p - 1));
                    p = close + 1;
                    SkipWs(expr, ref p);
                }
                if (p < n && expr[p] == '(')
                {
                    var close = Match(expr, p, '(', ')');
                    var inner = expr.Substring(p + 1, close - p - 1);
                    seg.CallArgs = inner.Trim().Length == 0 ? new List<object>() : ParseJsonList(inner, expr);
                    p = close + 1;
                    SkipWs(expr, ref p);
                }
                while (p < n && expr[p] == '[')
                {
                    var close = Match(expr, p, '[', ']');
                    var l = ParseJsonList(expr.Substring(p + 1, close - p - 1), expr);
                    if (l.Count != 1) throw Bad("下标只支持一个值：" + expr);
                    seg.Indexers.Add(l[0]);
                    p = close + 1;
                    SkipWs(expr, ref p);
                }
                segs.Add(seg);
                if (p >= n) break;
                if (expr[p] != '.') throw Bad("第 " + (p + 1) + " 个字符 '" + expr[p] + "' 不认识：" + expr);
                p++;
            }
            return segs;
        }

        private static List<object> ParseJsonList(string inner, string expr)
        {
            var l = new List<object>();
            foreach (var raw in SplitArgs(inner))
            {
                var tok = raw.Trim();
                if (tok.Length == 0) throw Bad("参数里有空项：" + inner);
                if (tok[0] == '$')
                {
                    var name = tok.Substring(1);
                    foreach (var c in name) if (!(char.IsLetterOrDigit(c) || c == '_')) throw Bad("变量名不合法：" + tok);
                    l.Add(new VarRef { Name = name });
                    continue;
                }
                try { l.Add(MiniJson.Parse(tok)); }
                catch (Exception e) { throw Bad("参数只收 JSON 字面量（数字 / \"字符串\" / true / false / null / 对象）或 $变量：" + tok + "（" + e.Message + "）"); }
            }
            return l;
        }

        /// <summary>按顶层逗号切参数，跳过字符串与嵌套的 [] {} ()。</summary>
        private static List<string> SplitArgs(string s)
        {
            var l = new List<string>();
            if (s.Trim().Length == 0) return l;
            var depth = 0;
            var inStr = false;
            var st = 0;
            for (var i = 0; i < s.Length; i++)
            {
                var c = s[i];
                if (inStr)
                {
                    if (c == '\\') i++;
                    else if (c == '"') inStr = false;
                    continue;
                }
                if (c == '"') inStr = true;
                else if (c == '[' || c == '{' || c == '(') depth++;
                else if (c == ']' || c == '}' || c == ')') depth--;
                else if (c == ',' && depth == 0) { l.Add(s.Substring(st, i - st)); st = i + 1; }
            }
            l.Add(s.Substring(st));
            return l;
        }

        private static void SkipWs(string s, ref int p) { while (p < s.Length && char.IsWhiteSpace(s[p])) p++; }

        /// <summary>找与 s[open] 配对的右括号，跳过字符串字面量。</summary>
        private static int Match(string s, int open, char l, char r)
        {
            var depth = 0;
            var inStr = false;
            for (var i = open; i < s.Length; i++)
            {
                var c = s[i];
                if (inStr)
                {
                    if (c == '\\') i++;
                    else if (c == '"') inStr = false;
                    continue;
                }
                if (c == '"') inStr = true;
                else if (c == l) depth++;
                else if (c == r && --depth == 0) return i;
            }
            throw Bad("括号 " + l + " 没有配对：" + s);
        }

        private static List<string> SplitTop(string s)
        {
            var l = new List<string>();
            var depth = 0;
            var st = 0;
            for (var i = 0; i < s.Length; i++)
            {
                if (s[i] == '<') depth++;
                else if (s[i] == '>') depth--;
                else if (s[i] == ',' && depth == 0) { l.Add(s.Substring(st, i - st).Trim()); st = i + 1; }
            }
            l.Add(s.Substring(st).Trim());
            return l;
        }

        // ---------------------------------------------------------------- 类型

        /// <summary>按全名 → 短名 / 名字后缀找类型；支持 Foo&lt;Bar&gt; 泛型类型名。找不到返回 null，重名抛 ambiguous。</summary>
        public static Type ResolveType(string name)
        {
            name = name.Trim();
            var lt = name.IndexOf('<');
            if (lt > 0 && name.EndsWith(">"))
            {
                var args = SplitTop(name.Substring(lt + 1, name.Length - lt - 2));
                var open = ResolveType(name.Substring(0, lt) + "`" + args.Count);
                if (open == null) return null;
                var ta = new Type[args.Count];
                for (var i = 0; i < args.Count; i++) ta[i] = ResolveType(args[i]) ?? throw new AutoTestBridge.BridgeError("not_found", "泛型实参找不到类型：" + args[i]);
                return open.MakeGenericType(ta);
            }
            switch (name)
            {
                case "int": return typeof(int);
                case "long": return typeof(long);
                case "float": return typeof(float);
                case "double": return typeof(double);
                case "bool": return typeof(bool);
                case "string": return typeof(string);
                case "object": return typeof(object);
            }
            var t = Reflect.FindType(name);
            if (t != null) return t;
            lock (s_shortCache) if (s_shortCache.TryGetValue(name, out var c)) return c;
            var hits = new List<Type>();
            var suffix = "." + name;
            var nested = "+" + name;
            foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type[] types;
                try { types = asm.GetTypes(); }
                catch (ReflectionTypeLoadException e) { types = e.Types; }
                catch (Exception) { continue; }
                foreach (var x in types)
                {
                    if (x == null || x.Name.IndexOf('<') >= 0) continue;
                    var fn = x.FullName;
                    if (fn == null) continue;
                    if (fn == name || fn.EndsWith(suffix, StringComparison.Ordinal) || fn.EndsWith(nested, StringComparison.Ordinal)) hits.Add(x);
                }
            }
            if (hits.Count == 0) return null;   // 不缓存：热更程序集可能稍后才加载
            if (hits.Count > 1)
            {
                var names = new List<string>();
                foreach (var h in hits) names.Add(h.FullName + " @" + h.Assembly.GetName().Name);
                throw new AutoTestBridge.BridgeError("ambiguous", "类型名 " + name + " 有 " + hits.Count + " 个候选，写全名：" + string.Join("；", names));
            }
            lock (s_shortCache) s_shortCache[name] = hits[0];
            return hits[0];
        }

        // ---------------------------------------------------------------- 成员

        private static object GetMember(Type t, object target, string name, string where)
        {
            for (var x = t; x != null; x = x.BaseType)
            {
                var p = x.GetProperty(name, All | BindingFlags.DeclaredOnly);
                if (p != null && p.GetIndexParameters().Length == 0 && p.CanRead)
                {
                    var g = p.GetGetMethod(true);
                    if (!g.IsStatic && target == null) throw new AutoTestBridge.BridgeError("null_ref", where + " 是实例属性，但前面给的是类型 / null");
                    return Invoke(() => p.GetValue(g.IsStatic ? null : target), where);
                }
                var f = x.GetField(name, All | BindingFlags.DeclaredOnly);
                if (f != null)
                {
                    if (!f.IsStatic && target == null) throw new AutoTestBridge.BridgeError("null_ref", where + " 是实例字段，但前面给的是类型 / null");
                    return f.GetValue(f.IsStatic ? null : target);
                }
            }
            // 显式实现的接口属性（IFoo.Bar）
            if (target != null)
                foreach (var it in t.GetInterfaces())
                {
                    var p = it.GetProperty(name);
                    if (p != null && p.CanRead && p.GetIndexParameters().Length == 0) return Invoke(() => p.GetValue(target), where);
                }
            throw new AutoTestBridge.BridgeError("not_found", FriendlyName(t) + " 上没有字段 / 属性 " + where + "；可用：" + MemberHint(t, false));
        }

        private static void SetMember(Type t, object target, string name, object json, string where)
        {
            for (var x = t; x != null; x = x.BaseType)
            {
                var p = x.GetProperty(name, All | BindingFlags.DeclaredOnly);
                if (p != null && p.GetIndexParameters().Length == 0)
                {
                    var s = p.GetSetMethod(true) ?? throw new AutoTestBridge.BridgeError("not_interactable", where + " 是只读属性");
                    if (!s.IsStatic && target == null) throw new AutoTestBridge.BridgeError("null_ref", where + " 是实例属性，但前面给的是类型 / null");
                    var v = ConvertJson(json, p.PropertyType, where);
                    Invoke(() => { p.SetValue(s.IsStatic ? null : target, v); return null; }, where);
                    return;
                }
                var f = x.GetField(name, All | BindingFlags.DeclaredOnly);
                if (f != null)
                {
                    if (!f.IsStatic && target == null) throw new AutoTestBridge.BridgeError("null_ref", where + " 是实例字段，但前面给的是类型 / null");
                    if (f.IsLiteral) throw new AutoTestBridge.BridgeError("not_interactable", where + " 是常量");
                    f.SetValue(f.IsStatic ? null : target, ConvertJson(json, f.FieldType, where));
                    return;
                }
            }
            throw new AutoTestBridge.BridgeError("not_found", FriendlyName(t) + " 上没有字段 / 属性 " + where);
        }

        private static object CallMethod(Type t, object target, Seg s, string where, Dictionary<string, object> vars)
        {
            Type[] typeArgs = null;
            if (s.TypeArgs != null)
            {
                typeArgs = new Type[s.TypeArgs.Count];
                for (var i = 0; i < typeArgs.Length; i++) typeArgs[i] = ResolveType(s.TypeArgs[i]) ?? throw new AutoTestBridge.BridgeError("not_found", "泛型实参找不到类型：" + s.TypeArgs[i]);
            }
            var args = new List<object>();
            foreach (var a in s.CallArgs) args.Add(Arg(a, vars));
            MethodInfo best = null;
            object[] bestArgs = null;
            var bestScore = -1;
            var bestDepth = int.MaxValue;
            var tie = false;
            var seen = new HashSet<MethodInfo>();
            var candidates = new List<MethodInfo>();
            for (var x = t; x != null; x = x.BaseType)
                foreach (var m in x.GetMethods(All | BindingFlags.DeclaredOnly))
                    if (m.Name == s.Name && seen.Add(m.GetBaseDefinition())) candidates.Add(m);   // override 与基类声明算同一个
            if (target != null && candidates.Count == 0)   // 只有显式接口实现时才去接口上找，免得和实现方法算成两个重载
                foreach (var it in t.GetInterfaces())
                    foreach (var m in it.GetMethods())
                        if (m.Name == s.Name) candidates.Add(m);
            foreach (var m0 in candidates)
            {
                var m = m0;
                if (!m.IsStatic && target == null) continue;
                var ga = m.IsGenericMethodDefinition ? m.GetGenericArguments().Length : 0;
                if (ga != (typeArgs?.Length ?? 0)) continue;
                if (ga > 0)
                {
                    try { m = m.MakeGenericMethod(typeArgs); }
                    catch (Exception) { continue; }
                }
                var ps = m.GetParameters();
                if (args.Count > ps.Length) continue;
                var conv = new object[ps.Length];
                var score = 0;
                var ok = true;
                for (var i = 0; i < ps.Length && ok; i++)
                {
                    if (i >= args.Count)
                    {
                        if (!ps[i].IsOptional) { ok = false; break; }
                        conv[i] = ps[i].DefaultValue == DBNull.Value ? Type.Missing : ps[i].DefaultValue;
                        continue;
                    }
                    if (!TryConvert(args[i], ps[i].ParameterType, out conv[i], out var exact)) ok = false;
                    else score += exact ? 2 : 1;
                }
                if (!ok) continue;
                // 同分时声明在更派生类上的优先（子类用 new 隐藏基类同名方法的情况）；同一层仍同分才算歧义
                var depth = 0;
                for (var x = t; x != null && x != m.DeclaringType; x = x.BaseType) depth++;
                if (score > bestScore || (score == bestScore && depth < bestDepth)) { best = m; bestArgs = conv; bestScore = score; bestDepth = depth; tie = false; }
                else if (score == bestScore && depth == bestDepth) tie = true;
            }
            if (best == null)
                throw new AutoTestBridge.BridgeError("not_found", FriendlyName(t) + " 上没有能用这些参数调用的方法 " + where + "；同名重载：" + Signatures(candidates) + (candidates.Count == 0 ? "（无）；可用方法：" + MemberHint(t, true) : ""));
            if (tie) throw new AutoTestBridge.BridgeError("ambiguous", where + " 有多个重载同样匹配，换更明确的参数（如 \"字符串\" / 整数）：" + Signatures(candidates));
            var target2 = best.IsStatic ? null : target;
            return Invoke(() => best.Invoke(target2, bestArgs), where);
        }

        private static object GetIndex(object cur, object key)
        {
            if (cur is IList list && key is double d)
            {
                var i = (int)d;
                if (i < 0 || i >= list.Count) throw new AutoTestBridge.BridgeError("not_found", "下标 " + i + " 越界（长度 " + list.Count + "）");
                return list[i];
            }
            if (cur is IDictionary dict)
            {
                var k = DictKey(dict, key);
                if (!dict.Contains(k)) throw new AutoTestBridge.BridgeError("not_found", "字典里没有键 " + key);
                return dict[k];
            }
            var p = IndexerOf(cur.GetType());
            return Invoke(() => p.GetValue(cur, new[] { ConvertJson(key, p.GetIndexParameters()[0].ParameterType, "下标") }), "下标");
        }

        private static void SetIndex(object cur, object key, object json)
        {
            if (cur is IList list && key is double d)
            {
                list[(int)d] = ConvertJson(json, ElementType(cur.GetType()) ?? typeof(object), "下标赋值");
                return;
            }
            if (cur is IDictionary dict)
            {
                var vt = cur.GetType().IsGenericType ? cur.GetType().GetGenericArguments()[1] : typeof(object);
                dict[DictKey(dict, key)] = ConvertJson(json, vt, "下标赋值");
                return;
            }
            var p = IndexerOf(cur.GetType());
            Invoke(() => { p.SetValue(cur, ConvertJson(json, p.PropertyType, "下标赋值"), new[] { ConvertJson(key, p.GetIndexParameters()[0].ParameterType, "下标") }); return null; }, "下标赋值");
        }

        private static object DictKey(IDictionary dict, object key)
        {
            var t = dict.GetType();
            var kt = t.IsGenericType ? t.GetGenericArguments()[0] : typeof(object);
            return kt == typeof(object) ? key : ConvertJson(key, kt, "字典键");
        }

        private static PropertyInfo IndexerOf(Type t)
        {
            foreach (var p in t.GetProperties(BindingFlags.Public | BindingFlags.Instance))
                if (p.GetIndexParameters().Length == 1) return p;
            throw new AutoTestBridge.BridgeError("not_found", FriendlyName(t) + " 不能取下标");
        }

        private static Type ElementType(Type t)
        {
            if (t.IsArray) return t.GetElementType();
            return t.IsGenericType ? t.GetGenericArguments()[0] : null;
        }

        private static object Invoke(Func<object> f, string where)
        {
            try { return f(); }
            catch (TargetInvocationException e)
            {
                var inner = e.InnerException ?? e;
                throw new AutoTestBridge.BridgeError("invoke_failed", where + " 抛异常：" + inner.GetType().Name + ": " + inner.Message);
            }
        }

        // ---------------------------------------------------------------- 类型转换（JSON 值 → 形参类型）

        public static object ConvertJson(object json, Type t, string where)
        {
            if (TryConvert(json, t, out var v, out _)) return v;
            throw Bad(where + "：值 " + MiniJson.Serialize(json) + " 转不成 " + FriendlyName(t));
        }

        private static bool TryConvert(object json, Type t, out object v, out bool exact)
        {
            v = null;
            exact = false;
            if (t.IsByRef) t = t.GetElementType();
            var nullable = Nullable.GetUnderlyingType(t);
            if (json == null)
            {
                exact = true;
                return !t.IsValueType || nullable != null;
            }
            if (nullable != null) t = nullable;
            try
            {
                if (t == typeof(object)) { v = json; exact = true; return true; }
                if (t.IsEnum)
                {
                    if (json is string es) { v = Enum.Parse(t, es, true); exact = true; return true; }
                    if (json is double ed) { v = Enum.ToObject(t, (long)ed); return true; }
                    return false;
                }
                if (t == typeof(string))
                {
                    if (json is string s0) { v = s0; exact = true; return true; }
                    return false;
                }
                if (t == typeof(bool))
                {
                    if (json is bool b) { v = b; exact = true; return true; }
                    return false;
                }
                if (t.IsPrimitive || t == typeof(decimal))
                {
                    if (!(json is double d)) return false;
                    var isInt = t != typeof(float) && t != typeof(double) && t != typeof(decimal);
                    if (isInt && Math.Abs(d - Math.Round(d)) > 1e-9) return false;
                    v = Convert.ChangeType(d, t, CultureInfo.InvariantCulture);
                    exact = isInt == (Math.Abs(d - Math.Round(d)) <= 1e-9);
                    return true;
                }
                if (t == typeof(Type) && json is string tn)
                {
                    v = ResolveType(tn);
                    return v != null;
                }
                if (t.IsInstanceOfType(json)) { v = json; return true; }
                // 复杂类型：有 Newtonsoft 就让它反序列化
                if (json is Dictionary<string, object> || json is List<object>)
                {
                    var jc = Reflect.FindType("Newtonsoft.Json.JsonConvert");
                    if (jc == null) return false;
                    var m = jc.GetMethod("DeserializeObject", BindingFlags.Public | BindingFlags.Static, null, new[] { typeof(string), typeof(Type) }, null);
                    if (m == null) return false;
                    v = m.Invoke(null, new object[] { MiniJson.Serialize(json), t });
                    return v != null;
                }
            }
            catch (Exception) { return false; }
            return false;
        }

        // ---------------------------------------------------------------- 结果转树

        private sealed class RefEq : IEqualityComparer<object>
        {
            public static readonly RefEq Instance = new RefEq();
            public new bool Equals(object a, object b) => ReferenceEquals(a, b);
            public int GetHashCode(object o) => System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(o);
        }

        public static object ToTree(object v, int depth, HashSet<object> seen)
        {
            if (v == null) return null;
            var t = v.GetType();
            if (v is string || v is bool) return v;
            if (t.IsEnum) return v.ToString();
            if (t.IsPrimitive || v is decimal) return Convert.ToDouble(v, CultureInfo.InvariantCulture);
            if (v is Type ty) return "type:" + ty.FullName;
            if (v is UnityEngine.Object uo) return uo == null ? "(destroyed " + FriendlyName(t) + ")" : uo.name + " (" + FriendlyName(t) + ")";
            if (v is UnityEngine.Vector2 v2) return new List<object> { (double)v2.x, (double)v2.y };
            if (v is UnityEngine.Vector3 v3) return new List<object> { (double)v3.x, (double)v3.y, (double)v3.z };
            if (v is DateTime dt) return dt.ToString("o", CultureInfo.InvariantCulture);
            if (v is TimeSpan ts) return ts.ToString();
            if (depth <= 0) return "<" + FriendlyName(t) + ">";
            if (!t.IsValueType && !seen.Add(v)) return "<循环引用 " + FriendlyName(t) + ">";
            try
            {
                if (v is IDictionary dict)
                {
                    var d = new Dictionary<string, object>();
                    var n = 0;
                    foreach (DictionaryEntry e in dict)
                    {
                        if (++n > 200) { d["…"] = "共 " + dict.Count + " 项，只列 200"; break; }
                        d[Convert.ToString(e.Key, CultureInfo.InvariantCulture)] = ToTree(e.Value, depth - 1, seen);
                    }
                    return d;
                }
                if (v is IEnumerable en)
                {
                    var l = new List<object>();
                    foreach (var x in en)
                    {
                        if (l.Count >= 200) { l.Add("…只列 200 项"); break; }
                        l.Add(ToTree(x, depth - 1, seen));
                    }
                    return l;
                }
                var o = new Dictionary<string, object>();
                for (var x = t; x != null && x != typeof(object); x = x.BaseType)
                {
                    foreach (var f in x.GetFields(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly))
                    {
                        if (f.Name.IndexOf('<') >= 0 || o.ContainsKey(f.Name)) continue;   // 自动属性的后备字段由属性那边给
                        o[f.Name] = ToTree(f.GetValue(v), depth - 1, seen);
                    }
                    foreach (var p in x.GetProperties(BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly))
                    {
                        if (p.GetIndexParameters().Length > 0 || !p.CanRead || o.ContainsKey(p.Name)) continue;
                        try { o[p.Name] = ToTree(p.GetValue(v), depth - 1, seen); }
                        catch (Exception e) { o[p.Name] = "<取值异常 " + (e.InnerException ?? e).GetType().Name + ">"; }
                    }
                }
                return o;
            }
            finally { if (!t.IsValueType) seen.Remove(v); }
        }

        // ---------------------------------------------------------------- 提示

        public static string FriendlyName(Type t)
        {
            if (t == null) return "null";
            if (!t.IsGenericType) return t.FullName ?? t.Name;
            var n = t.Name;
            var tick = n.IndexOf('`');
            if (tick > 0) n = n.Substring(0, tick);
            var a = new List<string>();
            foreach (var g in t.GetGenericArguments()) a.Add(FriendlyName(g));
            return (t.Namespace != null ? t.Namespace + "." : "") + n + "<" + string.Join(",", a) + ">";
        }

        private static string Signatures(List<MethodInfo> ms)
        {
            var l = new List<string>();
            foreach (var m in ms)
            {
                var ps = new List<string>();
                foreach (var p in m.GetParameters()) ps.Add(FriendlyName(p.ParameterType) + " " + p.Name + (p.IsOptional ? "=" : ""));
                var g = m.IsGenericMethodDefinition ? "<" + m.GetGenericArguments().Length + ">" : "";
                l.Add(m.Name + g + "(" + string.Join(", ", ps) + ")");
                if (l.Count >= 8) break;
            }
            return l.Count == 0 ? "（无）" : string.Join("；", l);
        }

        private static string MemberHint(Type t, bool methods)
        {
            var names = new SortedSet<string>();
            for (var x = t; x != null && x != typeof(object) && names.Count < 60; x = x.BaseType)
            {
                if (methods)
                {
                    foreach (var m in x.GetMethods(All | BindingFlags.DeclaredOnly))
                        if (!m.IsSpecialName && m.Name.IndexOf('<') < 0) names.Add(m.Name);
                }
                else
                {
                    foreach (var p in x.GetProperties(All | BindingFlags.DeclaredOnly)) names.Add(p.Name);
                    foreach (var f in x.GetFields(All | BindingFlags.DeclaredOnly)) if (f.Name.IndexOf('<') < 0) names.Add(f.Name);
                }
            }
            var l = new List<string>(names);
            if (l.Count > 60) l = l.GetRange(0, 60);
            return string.Join(", ", l);
        }
    }
}
