// UI 框架规则引擎（桥 1.5）：弹窗列表与清场全部由执行器下发的规则（JSON）决定，桥里不写任何项目类型名。
// 规则写在项目配置的 ui 段，样例见 device-qa 仓库 tests/fixtures/profiles/demo.json。
// 规则：
//   views        [表达式…]          候选界面集合（IEnumerable），按顺序合并、按引用去重，栈底在前
//   popup_base   "类型名"            只算派生自它的（可省）
//   visible      {expr, equals}     "正在显示"的判据，expr 里用 $view
//   name         "表达式"            界面名（可省，缺省类型短名）
//   group        "表达式"            分组名，可用 $view / $type（可省）
//   not_popup    {groups, types}    这些不算弹窗
//   keep         [{types, groups, derives, except_types, reason}…]   不关及原因，所有给出的条件都满足才算命中
//   close        [{types, groups, derives, if, call, click_child, exclusive, requires, after_hidden}…]   关法链：按顺序执行命中的步骤，界面不再显示就停
//                                   （after_hidden=true 的步骤例外，仍执行）；同一 exclusive 组只执行第一条成功的；requires 给出的组没成功过就跳过；
//                                   if 可以是表达式（真值），也可以是 {expr, equals | not_equals}；步骤抛异常记下来继续下一步
using System;
using System.Collections;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.UI;

namespace AutoTest
{
    public static class UiRules
    {
        private sealed class ViewInfo
        {
            public object View;
            public string Name, Type, Group, Keep;
        }

        public static Dictionary<string, object> Popups(Dictionary<string, object> rules)
        {
            var list = new List<object>();
            foreach (var v in OpenPopups(rules))
                list.Add(new Dictionary<string, object> { ["name"] = v.Name, ["type"] = v.Type, ["group"] = v.Group, ["keep"] = v.Keep });
            return new Dictionary<string, object> { ["popups"] = list };
        }

        /// <summary>关一个弹窗：name 给了就关最上面那个同名的（不管 keep，调用方自己负责），否则关最上面一个不在 keep 里的。</summary>
        public static Dictionary<string, object> Close(Dictionary<string, object> rules, string name)
        {
            var popups = OpenPopups(rules);
            ViewInfo target = null;
            for (var i = popups.Count - 1; i >= 0 && target == null; i--)
            {
                var p = popups[i];
                if (!string.IsNullOrEmpty(name)) { if (p.Name == name || p.Type == name) target = p; }
                else if (p.Keep == null) target = p;
            }
            if (target == null)
                return new Dictionary<string, object> { ["closed"] = false, ["name"] = null, ["note"] = string.IsNullOrEmpty(name) ? "没有可关的弹窗" : "没有打开着的 " + name };

            var steps = new List<object>();
            var done = new HashSet<string>();
            var vars = Vars(target.View);
            foreach (var o in List(rules, "close"))
            {
                if (!(o is Dictionary<string, object> step)) continue;
                if (!IsVisible(rules, target.View) && !MiniJson.Bool(step, "after_hidden")) continue;
                if (!Match(step, target)) continue;
                var ex = MiniJson.Str(step, "exclusive", "");
                if (ex.Length > 0 && done.Contains(ex)) continue;
                var req = MiniJson.Str(step, "requires", "");
                if (req.Length > 0 && !done.Contains(req)) continue;
                if (step.TryGetValue("if", out var condObj) && condObj != null)
                {
                    bool truthy;
                    try { truthy = Cond(condObj, vars); }
                    catch (Exception e) { steps.Add(Step(step, "if 求值异常：" + Msg(e))); continue; }
                    if (!truthy) continue;
                }
                try
                {
                    var child = MiniJson.Str(step, "click_child", "");
                    if (child.Length > 0)
                    {
                        if (!ClickChild(target.View, child)) { steps.Add(Step(step, "没找到子按钮 " + child)); continue; }
                    }
                    else
                    {
                        var call = MiniJson.Str(step, "call", "");
                        if (call.Length == 0) continue;
                        ReflectExpr.Eval(call, vars);
                    }
                    steps.Add(Step(step, "ok"));
                    if (ex.Length > 0) done.Add(ex);
                }
                catch (Exception e) { steps.Add(Step(step, "异常：" + Msg(e))); }
            }
            var closed = !IsVisible(rules, target.View);
            return new Dictionary<string, object> { ["closed"] = closed, ["name"] = target.Name, ["type"] = target.Type, ["steps"] = steps };
        }

        // ---------------------------------------------------------------- 内部

        private static List<ViewInfo> OpenPopups(Dictionary<string, object> rules)
        {
            var seen = new HashSet<object>(RefEq.Instance);
            var cands = new List<object>();
            foreach (var e in List(rules, "views"))
            {
                if (!(e is string expr)) continue;
                object coll;
                try { coll = ReflectExpr.Eval(expr, null); }
                catch (AutoTestBridge.BridgeError) { continue; }   // 框架未初始化等：当作空
                if (!(coll is IEnumerable en) || coll is string) continue;
                foreach (var v in en) if (v != null && seen.Add(v)) cands.Add(v);
            }
            Type baseType = null;
            var bt = MiniJson.Str(rules, "popup_base", "");
            if (bt.Length > 0)
            {
                baseType = ReflectExpr.ResolveType(bt);
                if (baseType == null) return new List<ViewInfo>();   // 类型还没加载：没有弹窗
            }
            var notPopup = rules.TryGetValue("not_popup", out var np) ? np as Dictionary<string, object> : null;
            var r = new List<ViewInfo>();
            foreach (var v in cands)
            {
                if (baseType != null && !baseType.IsInstanceOfType(v)) continue;
                if (!IsVisible(rules, v)) continue;
                var info = new ViewInfo { View = v, Type = v.GetType().Name, Name = NameOf(rules, v), Group = GroupOf(rules, v) };
                if (notPopup != null && (In(notPopup, "types", info.Type) || In(notPopup, "groups", info.Group))) continue;
                info.Keep = KeepReason(rules, info);
                r.Add(info);
            }
            return r;
        }

        private static string KeepReason(Dictionary<string, object> rules, ViewInfo v)
        {
            foreach (var o in List(rules, "keep"))
                if (o is Dictionary<string, object> k && Match(k, v)) return MiniJson.Str(k, "reason", "规则要求不关");
            return null;
        }

        /// <summary>types / groups / derives / except_types 都给了的都要满足；一个都没给视为命中全部。</summary>
        private static bool Match(Dictionary<string, object> rule, ViewInfo v)
        {
            if (rule.ContainsKey("types") && !In(rule, "types", v.Type) && !In(rule, "types", v.Name)) return false;
            if (rule.ContainsKey("groups") && !In(rule, "groups", v.Group)) return false;
            var d = MiniJson.Str(rule, "derives", "");
            if (d.Length > 0 && !Derives(v.View.GetType(), d)) return false;
            if (In(rule, "except_types", v.Type)) return false;
            return true;
        }

        private static bool Derives(Type t, string name)
        {
            for (; t != null; t = t.BaseType) if (t.Name == name || t.FullName == name) return true;
            return false;
        }

        private static bool IsVisible(Dictionary<string, object> rules, object view)
        {
            if (!(rules.TryGetValue("visible", out var vo) && vo is Dictionary<string, object> vis)) return true;
            try
            {
                var val = ReflectExpr.Eval(MiniJson.Str(vis, "expr", ""), Vars(view));
                if (vis.ContainsKey("equals")) return string.Equals(Convert.ToString(val), MiniJson.Str(vis, "equals"), StringComparison.Ordinal);
                return Truthy(val);
            }
            catch (Exception) { return false; }
        }

        private static string NameOf(Dictionary<string, object> rules, object view)
        {
            var e = MiniJson.Str(rules, "name", "");
            if (e.Length > 0)
            {
                try { if (ReflectExpr.Eval(e, Vars(view)) is string s && s.Length > 0) return s; }
                catch (Exception) { }
            }
            return view.GetType().Name;
        }

        private static string GroupOf(Dictionary<string, object> rules, object view)
        {
            var e = MiniJson.Str(rules, "group", "");
            if (e.Length == 0) return "";
            try { return Convert.ToString(ReflectExpr.Eval(e, Vars(view))) ?? ""; }
            catch (Exception) { return ""; }
        }

        private static Dictionary<string, object> Vars(object view) => new Dictionary<string, object> { ["view"] = view, ["type"] = view?.GetType() };

        /// <summary>点界面里指定名字的 Button（onClick.Invoke，与玩家点击同一回调）。界面对象是 Component，或有 GameObject / gameObject 成员。</summary>
        private static bool ClickChild(object view, string childName)
        {
            var go = view as GameObject ?? (view as Component)?.gameObject ?? (Reflect.Get(view, "GameObject") ?? Reflect.Get(view, "gameObject")) as GameObject;
            if (go == null) return false;
            foreach (var b in go.GetComponentsInChildren<Button>(true))
            {
                if (b == null || b.name != childName) continue;
                b.onClick.Invoke();
                return true;
            }
            return false;
        }

        private static bool Cond(object cond, Dictionary<string, object> vars)
        {
            if (cond is string expr) return Truthy(ReflectExpr.Eval(expr, vars));
            if (!(cond is Dictionary<string, object> d)) return Truthy(cond);
            var val = Convert.ToString(ReflectExpr.Eval(MiniJson.Str(d, "expr", ""), vars));
            if (d.ContainsKey("equals")) return string.Equals(val, MiniJson.Str(d, "equals"), StringComparison.Ordinal);
            if (d.ContainsKey("not_equals")) return !string.Equals(val, MiniJson.Str(d, "not_equals"), StringComparison.Ordinal);
            return Truthy(val);
        }

        private static bool Truthy(object v)
        {
            if (v == null) return false;
            if (v is bool b) return b;
            if (v is string s) return s.Length > 0 && !string.Equals(s, "false", StringComparison.OrdinalIgnoreCase);
            try { return Convert.ToDouble(v) != 0; } catch (Exception) { return true; }
        }

        private static List<object> List(Dictionary<string, object> d, string key)
            => d != null && d.TryGetValue(key, out var v) && v is List<object> l ? l : new List<object>();

        private static bool In(Dictionary<string, object> d, string key, string value)
        {
            if (value == null) return false;
            foreach (var x in List(d, key)) if (x is string s && s == value) return true;
            return false;
        }

        private static Dictionary<string, object> Step(Dictionary<string, object> step, string result)
        {
            var desc = MiniJson.Str(step, "click_child", "");
            desc = desc.Length > 0 ? "click_child " + desc : MiniJson.Str(step, "call", "");
            return new Dictionary<string, object> { ["step"] = desc, ["result"] = result };
        }

        private static string Msg(Exception e)
        {
            while (e is System.Reflection.TargetInvocationException && e.InnerException != null) e = e.InnerException;
            return e is AutoTestBridge.BridgeError be ? be.Code + ": " + be.Message : e.GetType().Name + ": " + e.Message;
        }

        internal sealed class RefEq : IEqualityComparer<object>
        {
            public static readonly RefEq Instance = new RefEq();
            public new bool Equals(object a, object b) => ReferenceEquals(a, b);
            public int GetHashCode(object o) => System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(o);
        }
    }
}
