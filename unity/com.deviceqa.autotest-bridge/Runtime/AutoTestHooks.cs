// 运行时钩子（桥 1.6）：桥是运行时代码，有些能力只有编辑器接口能做（设 Game 视图分辨率）。
// 这里只放静态委托字段，不引用任何编辑器类型；编辑器入口 AiAutoTest.cs 在 [InitializeOnLoad] 里用反射给它赋值。
// 设备包里没有编辑器程序集，字段一直是 null，对应命令回 unsupported，这是预期。
using System;

namespace AutoTest
{
    public static class AutoTestHooks
    {
        /// <summary>把 Play Mode 的渲染分辨率设成 w×h；返回空串表示成功，否则是错误说明。null = 不支持（设备 / 旧编辑器入口）。</summary>
        public static Func<int, int, string> SetResolution;
    }
}
