// 性能采样（桥 1.5）：帧时间环形缓冲 + 内存 / GC + 渲染计数（ProfilerRecorder，开发包可用）。通用，无配置。
using System;
using System.Collections.Generic;
using Unity.Profiling;
using UnityEngine;
using UnityEngine.Profiling;

namespace AutoTest
{
    public static class Perf
    {
        private const int Capacity = 3600;   // 60 帧 × 60 秒
        private static readonly float[] s_frames = new float[Capacity];
        private static int s_count, s_head;
        private static float s_since;
        private static int[] s_gcBase = new int[3];
        private static readonly Dictionary<string, ProfilerRecorder> s_recorders = new Dictionary<string, ProfilerRecorder>();
        private static bool s_recordersStarted;

        /// <summary>桥每帧 Update 调。</summary>
        public static void Tick()
        {
            s_frames[s_head] = Time.unscaledDeltaTime;
            s_head = (s_head + 1) % Capacity;
            if (s_count < Capacity) s_count++;
        }

        public static Dictionary<string, object> Reset()
        {
            s_count = 0;
            s_head = 0;
            s_since = Time.realtimeSinceStartup;
            for (var i = 0; i < 3; i++) s_gcBase[i] = GC.CollectionCount(i);
            StartRecorders();
            return new Dictionary<string, object> { ["reset"] = true };
        }

        public static Dictionary<string, object> Sample()
        {
            StartRecorders();
            var n = s_count;
            var d = new Dictionary<string, object> { ["frames"] = n, ["window_seconds"] = Round(Time.realtimeSinceStartup - s_since) };
            if (n > 0)
            {
                var arr = new float[n];
                for (var i = 0; i < n; i++) arr[i] = s_frames[(s_head - n + i + Capacity) % Capacity];
                double sum = 0;
                float max = 0;
                int over50 = 0, over100 = 0;
                foreach (var f in arr)
                {
                    sum += f;
                    if (f > max) max = f;
                    if (f > 0.05f) over50++;
                    if (f > 0.1f) over100++;
                }
                Array.Sort(arr);
                var worst = Math.Max(1, n / 100);
                double worstSum = 0;
                for (var i = n - worst; i < n; i++) worstSum += arr[i];
                d["fps_avg"] = Round(n / Math.Max(sum, 1e-6));
                d["fps_1pct_low"] = Round(worst / Math.Max(worstSum, 1e-6));
                d["frame_ms_p50"] = Round(arr[n / 2] * 1000);
                d["frame_ms_p95"] = Round(arr[Math.Min(n - 1, (int)(n * 0.95))] * 1000);
                d["frame_ms_max"] = Round(max * 1000);
                d["hitches_over_50ms"] = over50;
                d["hitches_over_100ms"] = over100;
            }
            d["target_fps"] = Application.targetFrameRate;
            d["time_scale"] = Round(Time.timeScale);
            d["mem_total_allocated_mb"] = Mb(Profiler.GetTotalAllocatedMemoryLong());
            d["mem_total_reserved_mb"] = Mb(Profiler.GetTotalReservedMemoryLong());
            d["mem_mono_used_mb"] = Mb(Profiler.GetMonoUsedSizeLong());
            d["mem_mono_heap_mb"] = Mb(Profiler.GetMonoHeapSizeLong());
            d["mem_gfx_driver_mb"] = Mb(Profiler.GetAllocatedMemoryForGraphicsDriver());
            d["gc_managed_mb"] = Mb(GC.GetTotalMemory(false));
            d["gc_collections"] = new List<object> { GC.CollectionCount(0) - s_gcBase[0], GC.CollectionCount(1) - s_gcBase[1], GC.CollectionCount(2) - s_gcBase[2] };
            var render = new Dictionary<string, object>();
            foreach (var kv in s_recorders)
                render[kv.Key] = kv.Value.Valid ? (object)kv.Value.LastValue : "unavailable";
            d["render"] = render;
            return d;
        }

        private static void StartRecorders()
        {
            if (s_recordersStarted) return;
            s_recordersStarted = true;
            foreach (var name in new[] { "Draw Calls Count", "Batches Count", "SetPass Calls Count", "Triangles Count", "Vertices Count" })
            {
                try { s_recorders[name] = ProfilerRecorder.StartNew(ProfilerCategory.Render, name); }
                catch (Exception) { }
            }
        }

        private static double Mb(long bytes) => Math.Round(bytes / 1048576.0, 2);
        private static double Round(double v) => Math.Round(v, 2);
    }
}
