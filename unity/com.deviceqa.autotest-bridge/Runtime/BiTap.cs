// BI 事件旁路：项目在 BI 发送入口加一行 `AutoTest.BiTap.Record(eventName, params)`（包在 #if UNITY_EDITOR || DEVELOPMENT_BUILD 里），
// 桥的 events 命令和 wait_until "event X with k=v" 从这里读。环形缓冲 500 条，线程安全。
using System;
using System.Collections;
using System.Collections.Generic;
using UnityEngine;

namespace AutoTest
{
    public static class BiTap
    {
        public const int Capacity = 500;
        private static readonly object s_lock = new object();
        private static readonly List<Dictionary<string, object>> s_buf = new List<Dictionary<string, object>>();
        private static long s_seq;
        private static readonly System.Diagnostics.Stopwatch s_clock = System.Diagnostics.Stopwatch.StartNew();   // BI 可能在非主线程发，不碰 Time.*

        public static void Record(string name, IDictionary parameters = null)
        {
            var p = new Dictionary<string, object>();
            if (parameters != null)
            {
                foreach (DictionaryEntry kv in parameters)
                    p[Convert.ToString(kv.Key)] = kv.Value is string || kv.Value is bool || kv.Value == null ? kv.Value : Convert.ToString(kv.Value);
            }
            lock (s_lock)
            {
                s_seq++;
                s_buf.Add(new Dictionary<string, object>
                {
                    ["seq"] = s_seq, ["name"] = name ?? "", ["params"] = p, ["t"] = Math.Round(s_clock.Elapsed.TotalSeconds, 3),
                });
                if (s_buf.Count > Capacity) s_buf.RemoveAt(0);
            }
        }

        public static void Record(string name, string key, object value)
        {
            Record(name, new Dictionary<string, object> { [key] = value });
        }

        public static List<Dictionary<string, object>> Since(long seq, out long next)
        {
            lock (s_lock)
            {
                var r = new List<Dictionary<string, object>>();
                foreach (var e in s_buf)
                    if ((long)e["seq"] > seq) r.Add(e);
                next = r.Count > 0 ? (long)r[r.Count - 1]["seq"] : seq;
                return r;
            }
        }

        public static long LastSeq
        {
            get { lock (s_lock) return s_seq; }
        }

        public static void Clear()
        {
            lock (s_lock) s_buf.Clear();
        }
    }
}
