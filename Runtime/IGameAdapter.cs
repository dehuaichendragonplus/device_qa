// 每个接入项目实现一个 IGameAdapter（约 150 行），放在自己的 asmdef 里（如 Game.AutoTest.MyGame），**只引用 Game.AutoTest**，
// 游戏类型一律经 AutoTest.Reflect 按名字反射（HybridCLR 项目的游戏程序集是热更的，AOT 侧硬引用会让出包时的 UnityLinker 失败）。
// 桥启动时用反射在所有已加载程序集里找第一个非抽象实现并实例化；找不到也能跑，只是 state 里没有 stage / 快照，gm 走默认的 SRDebugger 反射路径。
using System.Collections.Generic;
using UnityEngine;

namespace AutoTest
{
    public interface IGameAdapter
    {
        /// <summary>项目名，进 ping / state 的 adapter 字段。</summary>
        string Name { get; }

        /// <summary>当前 Stage 类型名（如 HallStage / PlayingStage），没有就 null。就绪判断与 wait_until "state.stage == X" 都靠它。</summary>
        string Stage { get; }

        /// <summary>等价于冒烟的就绪标记：进到可操作的主场景了。</summary>
        bool IsReady { get; }

        /// <summary>状态快照：货币、关卡、弹窗栈、UI 栈……键名由项目定，进 state 的 data；wait_until "state.<key> op value" 按这里的键取值。
        /// 标准键（协议文档的"清场约定"）：popups = 当前打开着的弹窗 / 浮层名列表（栈底在前，主界面不算，没有就空列表）；ui_stack = 全部面板。</summary>
        Dictionary<string, object> Snapshot();

        /// <summary>UI 根（Canvas 的 Transform），find / click 的相对路径从它下面找；null 则从场景根找。</summary>
        Transform UiRoot { get; }

        /// <summary>用例前置：清存档 / 跳新手引导 / 回大厅…… precondition 的键由项目定。返回说明文字（空串 = 没做什么）。
        /// 标准键（协议文档的"清场约定"）：clear_data / skip_tutorial / to_home / settle，同时给时按这个顺序做。
        /// settle = 用游戏自己的 UI 管理器关掉当前所有弹窗、回到当前 Stage 主界面（不切场景、不改存档，有上限，关不掉的跳过），
        /// 说明里写 "settle: 关了 A、B；剩 C（原因）"；执行器靠说明里有没有 "settle:" 判断支不支持。不认识的键忽略，不抛异常。</summary>
        string Prepare(Dictionary<string, object> precondition);

        /// <summary>GM：返回 null 表示"我不处理，走桥默认的 SRDebugger 反射路径"；处理了就返回结果（可为空串）。</summary>
        object Gm(string category, string name, object value, out bool handled);
    }
}
