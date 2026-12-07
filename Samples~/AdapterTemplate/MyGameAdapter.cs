// IGameAdapter 骨架：复制到项目的 Assets/Scripts/AutoTest.<项目>/，把 MyGame 改成项目名，按注释填反射路径。
// 规则：
//   1. 本程序集只引用 Game.AutoTest，游戏类型一律经 AutoTest.Reflect 按全名取（HybridCLR 热更程序集不能硬引用，否则出包时 UnityLinker 失败）。
//   2. 所有取值都包 try/catch，游戏没初始化 / 热更没加载时返回默认值，绝不抛到桥里。
//   3. 只读：别调会顺手写存档 / 发 BI / 补体力的 getter（例如带 checkUpdate、会懒初始化写盘的属性），找纯读的接口。
//   4. 项目开了代码混淆时，按名字反射在设备上会失效：带桥的包关混淆，或把这里用到的类型 / 成员加进混淆白名单。
using System;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.Scripting;

// 没有代码引用本程序集，桥靠反射找适配器：AlwaysLinkAssembly 让 UnityLinker 处理它，Preserve 保住类型和构造函数（防高裁剪等级把它裁掉）。
[assembly: AlwaysLinkAssembly]

namespace AutoTest
{
    [Preserve]
    public sealed class MyGameAdapter : IGameAdapter
    {
        [Preserve]
        public MyGameAdapter()
        {
        }

        public string Name => "MyGame";   // 要和项目配置的 bridge.adapter 一致

        // 当前 Stage / 场景名。例：GameManager.Instance.CurrentStage 的类型短名；没有 Stage 概念就用场景名。
        public string Stage
        {
            get
            {
                try
                {
                    var gm = Reflect.GetStatic(Reflect.FindType("MyGame.GameManager"), "Instance");
                    var stage = Reflect.Get(gm, "CurrentStage");
                    return stage != null ? stage.GetType().Name : UnityEngine.SceneManagement.SceneManager.GetActiveScene().name;
                }
                catch { return null; }
            }
        }

        // 进到可操作的主界面了（loading 结束、主界面显示）。wait_ready 靠它。
        public bool IsReady
        {
            get
            {
                try
                {
                    var stage = Stage;
                    return stage == "HallStage" || stage == "GameStage";   // 按项目改：再加"主界面已显示、没有加载遮罩"之类的判断
                }
                catch { return false; }
            }
        }

        // 状态快照：键名项目自定，进 state，wait_until "state.<键> op 值" 按键取。标准键：popups（当前弹窗名，栈底在前）、ui_stack。
        public Dictionary<string, object> Snapshot()
        {
            var d = new Dictionary<string, object>();
            try
            {
                var inv = Reflect.GetStatic(Reflect.FindType("MyGame.Inventory"), "Instance");
                d["coins"] = Reflect.AsInt(Reflect.Call(null, inv, "GetCount", 1));
            }
            catch (Exception e) { d["coins_error"] = e.Message; }
            try
            {
                var ui = Reflect.GetStatic(Reflect.FindType("MyGame.UIManager"), "Instance");
                var popups = new List<object>();
                if (Reflect.Get(ui, "OpenPopups") is System.Collections.IEnumerable list)
                    foreach (var v in list) if (v != null) popups.Add(v.GetType().Name);
                d["popups"] = popups;
            }
            catch (Exception e) { d["popups_error"] = e.Message; }
            return d;
        }

        // UI 根（Canvas 的 Transform）；find / click 的相对路径从它下面找。null = 从场景根找。
        public Transform UiRoot
        {
            get
            {
                var go = GameObject.Find("UIRoot");
                return go != null ? go.transform : null;
            }
        }

        // 用例前置。标准键 clear_data / skip_tutorial / to_home / settle（同时给时按这个顺序做）；不认识的键忽略。
        // 返回说明文字；settle 要写成 "settle: 关了 A、B；剩 C（原因）"，执行器靠 "settle:" 判断支不支持。
        // 也可以不在这里写清场，改用项目配置的 ui 规则（qa_settle），两者选一。
        public string Prepare(Dictionary<string, object> precondition)
        {
            var notes = new List<string>();
            if (precondition == null) return "";
            if (precondition.ContainsKey("skip_tutorial"))
            {
                try
                {
                    var guide = Reflect.GetStatic(Reflect.FindType("MyGame.GuideManager"), "Instance");
                    Reflect.Call(null, guide, "FinishAll");
                    notes.Add("skip_tutorial: 已完成全部引导");
                }
                catch (Exception e) { notes.Add("skip_tutorial 失败：" + e.Message); }
            }
            return string.Join("；", notes);
        }

        // GM：handled=false 表示交给桥默认的 SRDebugger 反射路径（GM 名是 SROptions 的 C# 成员名）。项目没用 SRDebugger 才需要在这里实现。
        public object Gm(string category, string name, object value, out bool handled)
        {
            handled = false;
            return null;
        }
    }
}
