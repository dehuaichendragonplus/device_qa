// 存档读写（storage 命令、probe 的 storage 探针）：不引用任何游戏 / SDK 程序集，纯反射。
// 存档在哪、怎么落盘、哪份要打码全部由执行器随命令下发（项目配置的 storage 段，config 参数），桥里不写任何 SDK 的类型名：
//   registries：按顺序尝试的存档注册表。owner = 反射表达式（ReflectExpr 语法，可用泛型类型开头）；
//               注册表 = owner 上"string → 派生自 base_type 的类型"的字典字段（按值类型定位，不按字段名，混淆改名也能找到）；
//               也可直接给 map = 返回 IDictionary 的表达式。flavor 是给人看的名字。
//               save = 写入后依次求值的落盘表达式，可用 $owner（注册表所在对象）、$entry（第一个被写的存档对象）。
//   redact：dump / get 时要打码的存档名（键名匹配设备号 / 邮箱 / token 等的字符串值打码）。
//   save_note：落盘后附在返回说明里的提示（例如"多久后会上传服务器"）。
// 读：用 Newtonsoft 序列化字典（存档类通常就靠 [JsonProperty]/[JsonIgnore] 落盘），不调 SDK 自己的导出方法（可能有副作用）。
// 写：JsonConvert.PopulateObject 原地填充，再按 save 落盘；SDK 可能很快把改动上传服务器——只用于测试账号。
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Text.RegularExpressions;

namespace AutoTest
{
    public static class StorageAccess
    {
        private const BindingFlags Inst = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance;

        // 配置 redact 里列出的存档中，键名像设备 / 账号标识的字符串值打码（键名不分大小写匹配）；玩家 id 保留，QA 要用它对账
        private static readonly Regex s_sensitive = new Regex("(deviceid|email|token|facebook|apple|google|firebase|adid|idfa|idfv|gaid|advertising|phone|password|secret)", RegexOptions.IgnoreCase);

        public sealed class Registry
        {
            public object Owner;              // 注册表所在对象
            public IDictionary Map;           // 存档名 → 存档对象
            public string Flavor;             // 配置里的 flavor（给人看）
            public List<string> Save = new List<string>();     // 落盘表达式
            public List<string> RedactNames = new List<string>();
            public string SaveNote = "";
        }

        /// <summary>按配置找存档注册表；找不到返回 null，why 里写原因。cfg = 项目配置的 storage 段。</summary>
        public static Registry Locate(Dictionary<string, object> cfg, out string why)
        {
            why = "";
            if (cfg == null) { why = "没有 storage 配置（项目配置的 storage 段，执行器随命令以 config 参数下发）"; return null; }
            var regs = cfg.TryGetValue("registries", out var rv) ? rv as List<object> : null;
            if (regs == null || regs.Count == 0) { why = "storage 配置里没有 registries"; return null; }
            var whys = new List<string>();
            foreach (var o in regs)
            {
                var rc = o as Dictionary<string, object>;
                if (rc == null) continue;
                var flavor = MiniJson.Str(rc, "flavor", "storage");
                object owner = null;
                IDictionary map = null;
                try
                {
                    var mapExpr = MiniJson.Str(rc, "map", "");
                    var ownerExpr = MiniJson.Str(rc, "owner", "");
                    if (ownerExpr.Length > 0) owner = ReflectExpr.Eval(ownerExpr, null);
                    if (mapExpr.Length > 0)
                    {
                        map = ReflectExpr.Eval(mapExpr, new Dictionary<string, object> { ["owner"] = owner }) as IDictionary;
                        if (map == null) { whys.Add(flavor + "：map 表达式没有返回字典"); continue; }
                    }
                    else
                    {
                        if (owner == null) { whys.Add(flavor + "：owner 为 null（SDK 未初始化？）"); continue; }
                        map = FindMap(owner, MiniJson.Str(rc, "base_type", ""));
                        if (map == null) { whys.Add(flavor + "：owner 上没找到 string → " + MiniJson.Str(rc, "base_type", "?") + " 的字典字段"); continue; }
                    }
                }
                catch (Exception e) { whys.Add(flavor + "：" + Inner(e).Message); continue; }
                var r = new Registry { Owner = owner, Map = map, Flavor = flavor, SaveNote = MiniJson.Str(cfg, "save_note", "") };
                if (rc.TryGetValue("save", out var sv) && sv is List<object> sl) foreach (var x in sl) if (x is string xs && xs.Length > 0) r.Save.Add(xs);
                if (cfg.TryGetValue("redact", out var dv) && dv is List<object> dl) foreach (var x in dl) if (x is string xs) r.RedactNames.Add(xs);
                return r;
            }
            why = string.Join("；", whys);
            return null;
        }

        private static IDictionary FindMap(object owner, string baseType)
        {
            if (owner == null) return null;
            for (var t = owner.GetType(); t != null && t != typeof(object); t = t.BaseType)
            {
                foreach (var f in t.GetFields(Inst | BindingFlags.DeclaredOnly))
                {
                    if (!typeof(IDictionary).IsAssignableFrom(f.FieldType) || !f.FieldType.IsGenericType) continue;
                    var ga = f.FieldType.GetGenericArguments();
                    if (ga.Length != 2 || ga[0] != typeof(string)) continue;
                    if (baseType.Length > 0 && !DerivesFrom(ga[1], baseType)) continue;
                    if (f.GetValue(owner) is IDictionary d) return d;
                }
            }
            return null;
        }

        private static bool DerivesFrom(Type t, string name)
        {
            for (; t != null; t = t.BaseType) if (t.Name == name || t.FullName == name) return true;
            return false;
        }

        // ---------------------------------------------------------------- 读

        /// <summary>整份（或某一个存档）序列化成 JSON 字符串。</summary>
        public static string DumpJson(Registry r, string only = null)
        {
            object target = r.Map;
            if (!string.IsNullOrEmpty(only)) target = r.Map[MapKey(r, only)];
            return SerializeNewtonsoft(target);
        }

        /// <summary>存档名不分大小写对齐成注册表里的真实键；没有就报 not_found 并列出全部存档名。</summary>
        public static string MapKey(Registry r, string name)
        {
            if (r.Map.Contains(name)) return name;
            foreach (var k in r.Map.Keys)
                if (string.Equals(Convert.ToString(k), name, StringComparison.OrdinalIgnoreCase)) return Convert.ToString(k);
            throw new AutoTestBridge.BridgeError("not_found", "没有存档 " + name + "，有：" + string.Join(", ", Names(r)));
        }

        public static List<object> Names(Registry r)
        {
            var l = new List<object>();
            foreach (var k in r.Map.Keys) l.Add(Convert.ToString(k));
            return l;
        }

        /// <summary>解析成 MiniJson 树（Dictionary / List / 基础类型），可选打码。</summary>
        public static object DumpTree(Registry r, string only, bool redact)
        {
            var tree = MiniJson.Parse(DumpJson(r, only));
            if (redact) Redact(tree, only, r.RedactNames);
            return tree;
        }

        /// <summary>按路径取值：'/' 或 '.' 分隔，第一段是存档名（如 StorageModel/fullData/modelHome/Level）。</summary>
        public static object Get(Registry r, string path, bool redact, out bool found)
        {
            var segs = Split(path);
            if (segs.Count == 0) { found = true; return DumpTree(r, null, redact); }
            var node = DumpTree(r, segs[0], redact);
            found = true;
            for (var i = 1; i < segs.Count; i++)
            {
                if (node is Dictionary<string, object> d)
                {
                    if (!TryGetCI(d, segs[i], out node)) { found = false; return null; }
                }
                else if (node is List<object> l && int.TryParse(segs[i], out var idx) && idx >= 0 && idx < l.Count) node = l[idx];
                else { found = false; return null; }
            }
            return node;
        }

        /// <summary>列出路径下一层的键（找字段用）。值是对象 / 数组时只给类型和大小，基础类型给值。</summary>
        public static Dictionary<string, object> Keys(Registry r, string path, bool redact)
        {
            var v = Get(r, path, redact, out var found);
            if (!found) throw new AutoTestBridge.BridgeError("not_found", "路径不存在：" + path);
            var outd = new Dictionary<string, object>();
            if (v is Dictionary<string, object> d)
                foreach (var kv in d) outd[kv.Key] = Brief(kv.Value);
            else if (v is List<object> l)
                for (var i = 0; i < l.Count && i < 200; i++) outd[i.ToString(CultureInfo.InvariantCulture)] = Brief(l[i]);
            else outd["(value)"] = v;
            return outd;
        }

        private static object Brief(object v)
        {
            if (v is Dictionary<string, object> d) return "{" + d.Count + "}";
            if (v is List<object> l) return "[" + l.Count + "]";
            return v;
        }

        // ---------------------------------------------------------------- 写

        /// <summary>把 patch（{"存档名":{...}}，与导出同形）原地填进存档对象，然后让 SDK 落盘。返回说明。</summary>
        public static string Patch(Registry r, Dictionary<string, object> patch, bool save)
        {
            var jc = Reflect.FindType("Newtonsoft.Json.JsonConvert") ?? throw new AutoTestBridge.BridgeError("unsupported", "没有 Newtonsoft.Json");
            var populate = FindPopulate(jc);
            var touched = new List<string>();
            foreach (var kv in patch)
            {
                var key = MapKey(r, kv.Key);
                if (!(kv.Value is Dictionary<string, object>)) throw new AutoTestBridge.BridgeError("bad_args", "patch 里 " + key + " 的值必须是对象");
                var json = MiniJson.Serialize(kv.Value);
                try { populate.Invoke(null, new[] { json, r.Map[key] }); }
                catch (Exception e) { throw new AutoTestBridge.BridgeError("internal", "PopulateObject(" + key + ") 失败：" + Inner(e).Message); }
                touched.Add(key);
            }
            var note = "已写入 " + string.Join(", ", touched);
            if (save) note += "；" + Save(r, touched);
            return note;
        }

        /// <summary>按路径写一个值：path = 存档名/字段/…，value 为 JSON 值（数字 / 字符串 / bool / 对象）。</summary>
        public static string Set(Registry r, string path, object value, bool save)
        {
            var segs = Split(path);
            if (segs.Count < 2) throw new AutoTestBridge.BridgeError("bad_args", "path 至少两段：存档名/字段");
            // 字段名大小写以存档里实际的为准（导出一次对齐），避免 "level" 写成新键
            var tree = DumpTree(r, segs[0], false);
            object node = tree;
            var real = new List<string> { MapKey(r, segs[0]) };
            for (var i = 1; i < segs.Count; i++)
            {
                string key = segs[i];
                if (node is Dictionary<string, object> d)
                {
                    foreach (var k in d.Keys) if (string.Equals(k, key, StringComparison.OrdinalIgnoreCase)) { key = k; break; }
                    d.TryGetValue(key, out node);
                }
                else node = null;
                real.Add(key);
            }
            object leaf = value;
            for (var i = real.Count - 1; i >= 1; i--) leaf = new Dictionary<string, object> { [real[i]] = leaf };
            return Patch(r, new Dictionary<string, object> { [real[0]] = leaf }, save);
        }

        /// <summary>按配置的 save 表达式依次落盘（$owner、$entry 可用）。没配 save 就只改内存。</summary>
        private static string Save(Registry r, List<string> touched)
        {
            if (r.Save.Count == 0) return "配置里没有 save，只改了内存（游戏自己存盘时才会落盘）";
            var vars = new Dictionary<string, object> { ["owner"] = r.Owner, ["entry"] = touched.Count > 0 ? r.Map[touched[0]] : null };
            var done = new List<string>();
            foreach (var expr in r.Save)
            {
                try { ReflectExpr.Eval(expr, vars); done.Add(expr); }
                catch (Exception e) { return "落盘表达式 " + expr + " 失败：" + Inner(e).Message + (done.Count > 0 ? "（之前已执行：" + string.Join("、", done) + "）" : ""); }
            }
            return "已落盘（" + string.Join("、", done) + "）" + (r.SaveNote.Length > 0 ? "；" + r.SaveNote : "");
        }

        // ---------------------------------------------------------------- 工具

        private static string SerializeNewtonsoft(object o)
        {
            var jc = Reflect.FindType("Newtonsoft.Json.JsonConvert") ?? throw new AutoTestBridge.BridgeError("unsupported", "没有 Newtonsoft.Json");
            MethodInfo m = null;
            foreach (var mi in jc.GetMethods(BindingFlags.Public | BindingFlags.Static))
                if (mi.Name == "SerializeObject" && mi.GetParameters().Length == 1) { m = mi; break; }
            if (m == null) throw new AutoTestBridge.BridgeError("unsupported", "JsonConvert.SerializeObject(object) 不存在");
            try { return (string)m.Invoke(null, new[] { o }); }
            catch (Exception e) { throw new AutoTestBridge.BridgeError("internal", "序列化存档失败：" + Inner(e).Message); }
        }

        private static MethodInfo FindPopulate(Type jc)
        {
            foreach (var mi in jc.GetMethods(BindingFlags.Public | BindingFlags.Static))
            {
                if (mi.Name != "PopulateObject") continue;
                var ps = mi.GetParameters();
                if (ps.Length == 2 && ps[0].ParameterType == typeof(string) && ps[1].ParameterType == typeof(object)) return mi;
            }
            throw new AutoTestBridge.BridgeError("unsupported", "JsonConvert.PopulateObject(string, object) 不存在");
        }

        private static void Redact(object node, string storageName, List<string> names)
        {
            if (names == null || names.Count == 0) return;
            bool Hit(string n) { foreach (var x in names) if (string.Equals(x, n, StringComparison.OrdinalIgnoreCase)) return true; return false; }
            if (node is Dictionary<string, object> root && storageName == null)
            {
                foreach (var kv in root) if (Hit(kv.Key)) MaskTree(kv.Value);
            }
            else if (storageName != null && Hit(storageName)) MaskTree(node);
        }

        private static void MaskTree(object node)
        {
            if (node is Dictionary<string, object> d)
            {
                var keys = new List<string>(d.Keys);
                foreach (var k in keys)
                {
                    if (d[k] is string s && s_sensitive.IsMatch(k)) d[k] = s.Length <= 4 ? "***" : "***" + s.Substring(s.Length - 4);
                    else MaskTree(d[k]);
                }
            }
            else if (node is List<object> l) foreach (var x in l) MaskTree(x);
        }

        private static bool TryGetCI(Dictionary<string, object> d, string key, out object v)
        {
            if (d.TryGetValue(key, out v)) return true;
            foreach (var kv in d) if (string.Equals(kv.Key, key, StringComparison.OrdinalIgnoreCase)) { v = kv.Value; return true; }
            v = null;
            return false;
        }

        private static List<string> Split(string path)
        {
            var l = new List<string>();
            if (string.IsNullOrEmpty(path)) return l;
            foreach (var s in path.Split('/', '.')) if (s.Length > 0) l.Add(s);
            return l;
        }

        private static Exception Inner(Exception e)
        {
            while (e is TargetInvocationException && e.InnerException != null) e = e.InnerException;
            return e;
        }
    }
}
