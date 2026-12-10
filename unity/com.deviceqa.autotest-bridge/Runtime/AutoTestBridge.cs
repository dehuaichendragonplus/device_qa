// 游戏内自动化桥。协议 v1 见 device-qa 仓库 docs/04-桥说明与协议参考.md；Mac 侧客户端是同仓库的 bridge.py / MCP 服务。
// 整目录拷到游戏工程 Assets/Scripts/AutoTest/，asmdef 的 defineConstraints 保证 Release 包里不存在；Awake 再查一次 Debug.isDebugBuild 双保险。
// 启动：RuntimeInitializeOnLoadMethod 在第一个场景前自建 DontDestroyOnLoad 物体；监听 127.0.0.1:<AI_AUTOTEST_PORT|27183>。
// 执行：后台线程收行入队，Update 里主线程逐条执行（每帧最多一条；wait_until 挂起到条件满足或超时）。
using System;
using System.Collections;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.SceneManagement;
using UnityEngine.UI;

namespace AutoTest
{
    public sealed class AutoTestBridge : MonoBehaviour
    {
        public const string Version = "1.11";   // 1.1：find 返回节点文字 text / text_path；1.2：drag / long_press / back；
                                               // 1.3：click_xy 同时给游戏的 AutoTestInput.QueueTap 排一次按下（3D / 世界坐标输入，见 WorldTap）
                                               // 1.4：storage（存档读写）/ reflect（成员访问链表达式）/ freeze·unfreeze / hide·show / world_point；screenshot 改为帧末抓屏自己写文件
                                               // 1.5：probe / ui（规则引擎清场）/ time（钉住时间偏移）/ bi（SDK 待发队列旁路）/ bus（事件总线旁听）/ perf / exec（档 2 片段）；
                                               //   ping 加 features；reflect 表达式支持 $变量。具体用在哪个对象上全部由执行器配置下发
                                               // 1.6：set_resolution（编辑器专用，经 AutoTestHooks 调编辑器接口；设备上回 unsupported），ping 带 capabilities
                                               // 1.7：ping 带 app_id（Application.identifier，执行器按包名防串线）；gm_list 列出 SRDebugger 全部 GM 项
                                               // 1.8：storage 去掉内置的 SDK 识别，存档注册表 / 落盘 / 打码改由执行器下发（storage 的 config、probe 的 storage_config），feature storage_config
                                               // 1.9：默认监听 0.0.0.0（兼容回环转发 + 局域网 WiFi 直连）、UDP 27184 自动发现、file_b64 回传截图
                                               // 1.10：项目级桥设置（BridgeConfig：启用 / 监听方式 / 发现 / 端口，编辑器面板写 ProjectSettings/DeviceQaBridge.json），ping 带 config
                                               // 1.11：app（op=restart 自重启：拉起自己再结束进程，等于杀进程冷启动；局域网直连没有 adb 也能用），feature app_restart
        public const int DefaultPort = 27183;
        public const int DefaultDiscoverPort = 27184;
        public const int LogCapacity = 500;

        private static AutoTestBridge s_instance;
        private static BridgeConfig s_config;

        /// <summary>编辑器面板经反射读的运行状态。</summary>
        public static bool IsRunning => s_instance != null && s_instance._running;
        public static int ListenPort => s_instance != null ? s_instance._port : 0;
        public static bool ListenLoopbackOnly => s_config != null && s_config.LoopbackOnly;
        public static bool DiscoveryRunning => s_instance != null && s_instance._udp != null;
        public static BridgeConfig Config => s_config ?? (s_config = BridgeConfig.Load());
        public static AutoTestBridge Instance => s_instance;


#if UNITY_ANDROID && !UNITY_EDITOR
        /// <summary>自重启：在前台用「重启任务」意图拉起自己的入口 Activity，再结束进程——系统随即在新进程里重建它，等于杀进程冷启动。</summary>
        private IEnumerator RestartSoon()
        {
            yield return new WaitForSecondsRealtime(0.4f);   // 用真实时间：画面可能被 freeze（timeScale=0）
            using (var player = new AndroidJavaClass("com.unity3d.player.UnityPlayer"))
            using (var activity = player.GetStatic<AndroidJavaObject>("currentActivity"))
            using (var pm = activity.Call<AndroidJavaObject>("getPackageManager"))
            using (var launch = pm.Call<AndroidJavaObject>("getLaunchIntentForPackage", Application.identifier))
            using (var component = launch.Call<AndroidJavaObject>("getComponent"))
            using (var intentClass = new AndroidJavaClass("android.content.Intent"))
            using (var restart = intentClass.CallStatic<AndroidJavaObject>("makeRestartActivityTask", component))
            {
                activity.Call("startActivity", restart);
            }
            using (var sys = new AndroidJavaClass("java.lang.System"))
                sys.CallStatic("exit", 0);
        }
#endif

        private TcpListener _listener;
        private Thread _acceptThread;
        private UdpClient _udp;
        private Thread _udpThread;
        private volatile bool _running;
        private readonly ConcurrentQueue<Job> _queue = new ConcurrentQueue<Job>();
        private readonly List<Waiter> _waiters = new List<Waiter>();
        private readonly List<Press> _presses = new List<Press>();   // long_press：到点再发 pointerUp（不阻塞主线程）
        private readonly List<StreamWriter> _clients = new List<StreamWriter>();
        private readonly object _clientsLock = new object();
        private readonly List<Dictionary<string, object>> _logs = new List<Dictionary<string, object>>();
        private readonly object _logLock = new object();
        private long _logSeq;
        private int _port = DefaultPort;
        private int _discoverPort = DefaultDiscoverPort;
        private string _outDir;
        private IGameAdapter _adapter;
        private string _adapterError;
        private string _devId = "", _devName = "", _devModel = "", _devOs = "", _appId = "", _appVer = "", _adapterName = "";
        private bool _isEditor;
        private volatile string _screenStr = "";

        private sealed class Job
        {
            public StreamWriter Writer;
            public string Line;
        }

        private sealed class Press
        {
            public GameObject Target;
            public PointerEventData Data;
            public float ReleaseAt;
        }

        private sealed class Waiter
        {
            public StreamWriter Writer;
            public double Id;
            public string Expr;
            public float Deadline;
            public float Started;
            public long EventsSince;
        }

        public sealed class BridgeError : Exception
        {
            public readonly string Code;
            public BridgeError(string code, string message) : base(message) { Code = code; }
        }

        // ---------------------------------------------------------------- 启动

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        private static void Boot()
        {
            if (!(Debug.isDebugBuild || Application.isEditor)) return;
            if (s_instance != null) return;
            s_config = BridgeConfig.Load();
            if (!s_config.Enabled)
            {
                Debug.Log("[AutoTestBridge] 已在项目桥设置中关闭（" + s_config.Source + "），不启动");
                return;
            }
            var go = new GameObject("AutoTestBridge");
            DontDestroyOnLoad(go);
            go.AddComponent<AutoTestBridge>();
        }

        private void Awake()
        {
            if (!(Debug.isDebugBuild || Application.isEditor)) { Destroy(gameObject); return; }
            if (s_instance != null && s_instance != this) { Destroy(gameObject); return; }
            s_instance = this;
            var cfg = Config;
            _port = cfg.Port;
            _discoverPort = cfg.DiscoverPort;
            _outDir = Environment.GetEnvironmentVariable("AI_AUTOTEST_OUT");
            if (string.IsNullOrEmpty(_outDir)) _outDir = Path.Combine(Application.persistentDataPath, "AutoTestShots");
            Application.runInBackground = true;   // 失焦也要走帧，否则宿主下的命令没人处理
            Application.logMessageReceivedThreaded += OnLog;
            _adapter = FindAdapter(out _adapterError);
            _devId = SystemInfo.deviceUniqueIdentifier ?? "";
            _devName = SystemInfo.deviceName ?? "";
            _devModel = SystemInfo.deviceModel ?? "";
            _devOs = Application.platform == RuntimePlatform.Android ? "android"
                : Application.platform == RuntimePlatform.IPhonePlayer ? "ios" : "desktop";
            _appId = Application.identifier ?? "";
            _appVer = Application.version ?? "";
            _adapterName = _adapter != null ? (_adapter.Name ?? "") : "";
            _isEditor = Application.isEditor;
            _screenStr = Screen.width + "x" + Screen.height;
            StartListener();
            Debug.Log("[AutoTestBridge] v" + Version + " listening " + (cfg.LoopbackOnly ? "127.0.0.1" : "") + ":" + _port
                + (_udp != null ? " (discover udp :" + _discoverPort + ")" : " (discover off)") + " config=" + cfg.Source + " adapter=" + (_adapter != null ? _adapter.Name : "(none: " + _adapterError + ")") + " out=" + _outDir);
        }

        private void OnDestroy()
        {
            Application.logMessageReceivedThreaded -= OnLog;
            StopListener();
            if (s_instance == this) s_instance = null;
        }

        private void OnApplicationQuit() => StopListener();

        private static IGameAdapter FindAdapter(out string error)
        {
            error = "";
            try
            {
                foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type[] types;
                    try { types = asm.GetTypes(); }
                    catch (ReflectionTypeLoadException e) { types = e.Types; }
                    if (types == null) continue;
                    foreach (var t in types)
                    {
                        if (t == null || t.IsAbstract || t.IsInterface || !typeof(IGameAdapter).IsAssignableFrom(t)) continue;
                        try { return (IGameAdapter)Activator.CreateInstance(t); }
                        catch (Exception e) { error = t.FullName + " 构造失败: " + e.GetType().Name + ": " + e.Message; }
                    }
                }
                if (error.Length == 0) error = "没有找到 IGameAdapter 实现";
            }
            catch (Exception e) { error = e.GetType().Name + ": " + e.Message; }
            return null;
        }

        // ---------------------------------------------------------------- 监听

        private void StartListener()
        {
            var cfg = Config;
            var ip = cfg.LoopbackOnly ? IPAddress.Loopback : IPAddress.Any;
            try
            {
                _listener = new TcpListener(ip, _port);
                _listener.Start();
            }
            catch (Exception e)
            {
                Debug.LogError("[AutoTestBridge] listen failed on " + _port + ": " + e.Message);
                return;
            }
            _running = true;
            _acceptThread = new Thread(AcceptLoop) { IsBackground = true, Name = "AutoTestBridge.Accept" };
            _acceptThread.Start();
            if (!cfg.LoopbackOnly && cfg.Discover)
                StartDiscovery();
        }

        private void StartDiscovery()
        {
            try
            {
                _udp = new UdpClient(AddressFamily.InterNetwork);
                _udp.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.ReuseAddress, true);
                _udp.EnableBroadcast = true;
                _udp.Client.ReceiveTimeout = 2500;
                _udp.Client.Bind(new IPEndPoint(IPAddress.Any, _discoverPort));
                _udpThread = new Thread(DiscoverLoop) { IsBackground = true, Name = "AutoTestBridge.Discover" };
                _udpThread.Start();
            }
            catch (Exception e)
            {
                Debug.LogWarning("[AutoTestBridge] UDP 发现未启用（端口 " + _discoverPort + "）：" + e.Message);
                try { _udp?.Close(); } catch { }
                _udp = null;
            }
        }

        private byte[] DiscoverPayload()
        {
            var json = MiniJson.Serialize(new Dictionary<string, object>
            {
                ["type"] = "deviceqa_bridge",
                ["bridge"] = Version,
                ["device_id"] = _devId,
                ["name"] = _devName,
                ["model"] = _devModel,
                ["os"] = _devOs,
                ["app_id"] = _appId,
                ["app_version"] = _appVer,
                ["adapter"] = _adapterName,
                ["editor"] = _isEditor,
                ["port"] = _port,
                ["screen"] = _screenStr,
            });
            return Encoding.UTF8.GetBytes(json);
        }

        private void DiscoverLoop()
        {
            var bcast = new IPEndPoint(IPAddress.Broadcast, _discoverPort);
            var lastBeacon = DateTime.MinValue;
            while (_running && _udp != null)
            {
                if ((DateTime.UtcNow - lastBeacon).TotalSeconds >= 3.0)
                {
                    lastBeacon = DateTime.UtcNow;
                    try
                    {
                        var pkt = DiscoverPayload();
                        _udp?.Send(pkt, pkt.Length, bcast);
                    }
                    catch { }
                }
                try
                {
                    IPEndPoint remote = new IPEndPoint(IPAddress.Any, 0);
                    var data = _udp?.Receive(ref remote);
                    if (data != null && data.Length > 0 && remote != null)
                    {
                        var msg = Encoding.UTF8.GetString(data);
                        if (msg.IndexOf("deviceqa_discover", StringComparison.Ordinal) >= 0)
                        {
                            var pkt = DiscoverPayload();
                            _udp?.Send(pkt, pkt.Length, remote);
                        }
                    }
                }
                catch (SocketException se)
                {
                    if (!_running) break;
                    if (se.SocketErrorCode != SocketError.TimedOut) Thread.Sleep(400);
                }
                catch
                {
                    if (!_running) break;
                    Thread.Sleep(400);
                }
            }
        }

        private void StopListener()
        {
            _running = false;
            try { _listener?.Stop(); } catch { }
            _listener = null;
            try { _udp?.Close(); } catch { }
            _udp = null;
        }

        private void AcceptLoop()
        {
            while (_running)
            {
                TcpClient client;
                try { client = _listener.AcceptTcpClient(); }
                catch { break; }
                var t = new Thread(() => ClientLoop(client)) { IsBackground = true };
                t.Start();
            }
        }

        private void ClientLoop(TcpClient client)
        {
            StreamWriter writer = null;
            try
            {
                using (client)
                using (var stream = client.GetStream())
                using (var reader = new StreamReader(stream, new UTF8Encoding(false)))
                using (writer = new StreamWriter(stream, new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\n" })
                {
                    lock (_clientsLock) _clients.Add(writer);
                    string line;
                    while (_running && (line = reader.ReadLine()) != null)
                    {
                        if (line.Trim().Length == 0) continue;
                        _queue.Enqueue(new Job { Writer = writer, Line = line });
                    }
                }
            }
            catch { /* 客户端断开 */ }
            finally
            {
                if (writer != null) lock (_clientsLock) _clients.Remove(writer);
            }
        }

        private static void Send(StreamWriter w, string line)
        {
            try { w.WriteLine(line); }
            catch { /* 对端已关 */ }
        }

        // ---------------------------------------------------------------- 主线程

        private void LateUpdate()
        {
            TimePin.Tick();
            BiQueueTap.Tick();
        }

        public static readonly string[] Features = { "storage", "reflect", "freeze", "hide", "world_point", "probe", "ui", "time", "bi", "bus", "perf", "exec", "gm_list", "storage_config", "file_b64", "lan_discover", "bridge_config", "app_restart" };

        private void Update()
        {
            if ((Time.frameCount & 63) == 0) _screenStr = Screen.width + "x" + Screen.height;
            Perf.Tick();
            // long_press 到点松开
            for (var i = _presses.Count - 1; i >= 0; i--)
            {
                var pr = _presses[i];
                if (Time.realtimeSinceStartup < pr.ReleaseAt) continue;
                _presses.RemoveAt(i);
                if (pr.Target == null) continue;   // 按着的时候被销毁了
                ExecuteEvents.Execute(pr.Target, pr.Data, ExecuteEvents.pointerUpHandler);
                if (pr.Target != null) ExecuteEvents.Execute(pr.Target, pr.Data, ExecuteEvents.pointerExitHandler);
            }
            // 先看挂起的 wait_until
            for (var i = _waiters.Count - 1; i >= 0; i--)
            {
                var w = _waiters[i];
                bool ok;
                try { ok = Eval(w.Expr, w.EventsSince); }
                catch (BridgeError e)
                {
                    _waiters.RemoveAt(i);
                    Send(w.Writer, Err(w.Id, e.Code, e.Message));
                    continue;
                }
                if (ok)
                {
                    _waiters.RemoveAt(i);
                    Send(w.Writer, Ok(w.Id, new Dictionary<string, object> { ["satisfied"] = true, ["waited_s"] = Round(Time.realtimeSinceStartup - w.Started) }));
                }
                else if (Time.realtimeSinceStartup >= w.Deadline)
                {
                    _waiters.RemoveAt(i);
                    Send(w.Writer, Err(w.Id, "timeout", (w.Deadline - w.Started).ToString("0.#", CultureInfo.InvariantCulture) + " 秒内未满足：" + w.Expr));
                }
            }
            // 每帧最多一条新命令
            if (!_queue.TryDequeue(out var job)) return;
            double id = 0;
            string cmd = null;
            Dictionary<string, object> args = null;
            try
            {
                var req = MiniJson.ParseObject(job.Line);
                id = MiniJson.Num(req, "id");
                cmd = MiniJson.Str(req, "cmd", "");
                args = req.TryGetValue("args", out var a) && a is Dictionary<string, object> d ? d : new Dictionary<string, object>();
                if (req.TryGetValue("arg", out var legacy) && legacy != null && !args.ContainsKey("name")) args["name"] = Convert.ToString(legacy); // F0 占位兼容
            }
            catch (Exception e)
            {
                Send(job.Writer, Err(id, "bad_args", "请求不是合法 JSON：" + e.Message));
                return;
            }
            if (cmd != "ping" && cmd != "state") Debug.Log("[AutoTestBridge] cmd " + cmd + " frame=" + Time.frameCount);
            try
            {
                if (cmd == "wait_until")
                {
                    var expr = MiniJson.Str(args, "expr", "");
                    if (expr.Length == 0) throw new BridgeError("bad_args", "expr 缺失");
                    var timeout = (float)MiniJson.Num(args, "timeout_s", 10);
                    var since = BiTap.LastSeq;
                    Eval(expr, since); // 语法先校验一次，错了立刻报 bad_args
                    _waiters.Add(new Waiter { Writer = job.Writer, Id = id, Expr = expr, Started = Time.realtimeSinceStartup, Deadline = Time.realtimeSinceStartup + timeout, EventsSince = since });
                    return;
                }
                var data = Execute(cmd, args);
                Send(job.Writer, Ok(id, data));
            }
            catch (BridgeError e)
            {
                Send(job.Writer, Err(id, e.Code, e.Message));
            }
            catch (Exception e)
            {
                Send(job.Writer, Err(id, "internal", e.GetType().Name + ": " + e.Message));
            }
        }

        private Dictionary<string, object> Execute(string cmd, Dictionary<string, object> args)
        {
            switch (cmd)
            {
                case "ping":
                    return new Dictionary<string, object>
                    {
                        ["playing"] = true, ["scene"] = SceneManager.GetActiveScene().name, ["frame"] = Time.frameCount,
                        ["time"] = Round(Time.realtimeSinceStartup), ["batchmode"] = Application.isBatchMode, ["bridge"] = Version,
                        ["adapter"] = _adapter != null ? _adapter.Name : null, ["app_id"] = Application.identifier, ["screen"] = Screen.width + "x" + Screen.height,
                        ["run_in_background"] = Application.runInBackground, ["editor"] = Application.isEditor,
                        ["capabilities"] = Capabilities(),
                        ["features"] = new List<object>(Features), ["scripting_backend"] = ScriptingBackend(),
                        ["config"] = new Dictionary<string, object> { ["source"] = Config.Source, ["listen"] = Config.LoopbackOnly ? "loopback" : "any", ["discover"] = _udp != null, ["port"] = _port, ["discover_port"] = _discoverPort },
                    };
                case "state":
                {
                    var d = new Dictionary<string, object> { ["stage"] = null, ["adapter"] = null };
                    if (_adapter != null)
                    {
                        d["adapter"] = _adapter.Name;
                        d["stage"] = _adapter.Stage;
                        d["ready"] = _adapter.IsReady;
                        var snap = _adapter.Snapshot();
                        if (snap != null) foreach (var kv in snap) d[kv.Key] = kv.Value;
                    }
                    else d["adapter_error"] = _adapterError;
                    return d;
                }
                case "scene":
                {
                    var scene = SceneManager.GetActiveScene();
                    var roots = scene.GetRootGameObjects();
                    var names = new List<object>();
                    for (var i = 0; i < roots.Length && i < 20; i++) names.Add(roots[i].name);
                    return new Dictionary<string, object> { ["scene"] = scene.name, ["root_count"] = roots.Length, ["roots"] = names };
                }
                case "find":
                {
                    var target = Require(args, "target");
                    var t = Resolve(target);
                    if (t == null) return new Dictionary<string, object> { ["found"] = false };
                    return Describe(t);
                }
                case "tree":
                {
                    // 列出 target（缺省：adapter.UiRoot 或全部场景根）下 depth 层以内的物体路径，给用例作者和 ai-cases 看有什么可点
                    var depth = (int)MiniJson.Num(args, "depth", 3);
                    var onlyActive = MiniJson.Bool(args, "active_only", true);
                    var targetPath = MiniJson.Str(args, "target", "");
                    var roots = new List<Transform>();
                    if (targetPath.Length > 0)
                    {
                        var t = Resolve(targetPath) ?? throw new BridgeError("not_found", "找不到 " + targetPath);
                        roots.Add(t);
                    }
                    else if (_adapter != null && _adapter.UiRoot != null) roots.Add(_adapter.UiRoot);
                    else
                        for (var s = 0; s < SceneManager.sceneCount; s++)
                            foreach (var go in SceneManager.GetSceneAt(s).GetRootGameObjects()) roots.Add(go.transform);
                    var nodes = new List<object>();
                    foreach (var r in roots) Walk(r, 0, depth, onlyActive, nodes);
                    return new Dictionary<string, object> { ["nodes"] = nodes, ["count"] = nodes.Count, ["truncated"] = nodes.Count >= TreeLimit };
                }
                case "click":
                {
                    var target = Require(args, "target");
                    var t = Resolve(target) ?? throw new BridgeError("not_found", "找不到 " + target);
                    if (!t.gameObject.activeInHierarchy) throw new BridgeError("inactive", PathOf(t) + " 未激活");
                    var sel = t.GetComponent<Selectable>();
                    if (sel != null && !sel.IsInteractable()) throw new BridgeError("not_interactable", PathOf(t) + " 不可交互");
                    var handler = ExecuteEvents.GetEventHandler<IPointerClickHandler>(t.gameObject);
                    if (handler == null) throw new BridgeError("not_interactable", PathOf(t) + " 没有点击处理器");
                    var screenPos = ScreenPointOf(t);
                    var top = RaycastTop(screenPos);
                    if (top != null && !top.transform.IsChildOf(t) && !t.IsChildOf(top.transform))
                        throw new BridgeError("occluded", "被 " + PathOf(top.transform) + " 挡住");
                    var clickedPath = PathOf(t);   // 点之前取：关闭按钮可能当场 DestroyImmediate 整个弹窗（实测出现过）
                    DoClick(handler, screenPos);
                    return new Dictionary<string, object> { ["clicked"] = true, ["path"] = clickedPath };
                }
                case "click_xy":
                {
                    if (!args.ContainsKey("x") || !args.ContainsKey("y")) throw new BridgeError("bad_args", "x / y 缺失");
                    var x = (float)MiniJson.Num(args, "x");
                    var y = (float)MiniJson.Num(args, "y");
                    if (MiniJson.Bool(args, "normalized")) { x *= Screen.width; y *= Screen.height; }
                    var pos = new Vector2(x, y);
                    var top = RaycastTop(pos);
                    var hitPath = top != null ? PathOf(top.transform) : null;   // 点之前取，理由同 click
                    if (top != null)
                    {
                        var handler = ExecuteEvents.GetEventHandler<IPointerClickHandler>(top);
                        if (handler != null) DoClick(handler, pos);
                    }
                    // 1.3：真实点击同时被 UI（EventSystem）和游戏自己的输入轮询看到；后者由游戏的 AutoTestInput 接缝接收，
                    // 游戏按自己的规则判断（压在 UI 上就忽略），所以这里不管 UI 有没有命中都排一次。
                    var world = WorldTap(pos);
                    return new Dictionary<string, object> { ["clicked"] = true, ["hit"] = hitPath, ["world"] = world };
                }
                case "drag":
                {
                    // from / to：节点路径或 from_xy / to_xy（[x, y]，normalized=true 时 0..1）；steps：中间移动几步（默认 8）
                    var from = PointArg(args, "from");
                    var to = PointArg(args, "to");
                    var steps = Math.Max(1, (int)MiniJson.Num(args, "steps", 8));
                    var es = EventSystem.current ?? throw new BridgeError("unsupported", "场景里没有 EventSystem");
                    var top = RaycastTop(from) ?? throw new BridgeError("not_found", "起点没有可交互的 UI");
                    var fromPath = PathOf(top.transform);
                    var data = new PointerEventData(es) { position = from, pressPosition = from, button = PointerEventData.InputButton.Left };
                    var press = ExecuteEvents.GetEventHandler<IPointerDownHandler>(top);
                    var dragTarget = ExecuteEvents.GetEventHandler<IDragHandler>(top);
                    if (press != null) { data.pointerPress = press; ExecuteEvents.Execute(press, data, ExecuteEvents.pointerDownHandler); }
                    if (dragTarget != null)
                    {
                        data.pointerDrag = dragTarget;
                        ExecuteEvents.Execute(dragTarget, data, ExecuteEvents.initializePotentialDrag);
                        data.dragging = true;
                        ExecuteEvents.Execute(dragTarget, data, ExecuteEvents.beginDragHandler);
                        var prev = from;
                        for (var i = 1; i <= steps; i++)
                        {
                            var cur = Vector2.Lerp(from, to, (float)i / steps);
                            data.position = cur;
                            data.delta = cur - prev;
                            prev = cur;
                            if (dragTarget == null) break;
                            ExecuteEvents.Execute(dragTarget, data, ExecuteEvents.dragHandler);
                        }
                        if (dragTarget != null) ExecuteEvents.Execute(dragTarget, data, ExecuteEvents.endDragHandler);
                        data.dragging = false;
                    }
                    var drop = RaycastTop(to);
                    var dropPath = drop != null ? PathOf(drop.transform) : null;
                    if (drop != null) ExecuteEvents.ExecuteHierarchy(drop, data, ExecuteEvents.dropHandler);
                    if (press != null) ExecuteEvents.Execute(press, data, ExecuteEvents.pointerUpHandler);
                    return new Dictionary<string, object> { ["dragged"] = dragTarget != null, ["from"] = fromPath, ["drop"] = dropPath, ["steps"] = steps };
                }
                case "long_press":
                {
                    // target 或 x / y（normalized 可选）；duration_s 默认 1。先发 pointerDown，到点由 Update 发 pointerUp，立即返回
                    var duration = (float)MiniJson.Num(args, "duration_s", 1.0);
                    Vector2 pos;
                    if (args.ContainsKey("target"))
                    {
                        var tt = Resolve(Require(args, "target")) ?? throw new BridgeError("not_found", "找不到 " + MiniJson.Str(args, "target"));
                        pos = ScreenPointOf(tt);
                    }
                    else pos = PointArg(args, "");
                    var top = RaycastTop(pos) ?? throw new BridgeError("not_found", "这个位置没有可交互的 UI");
                    var handler = ExecuteEvents.GetEventHandler<IPointerDownHandler>(top) ?? throw new BridgeError("not_interactable", PathOf(top.transform) + " 没有按下处理器");
                    var es = EventSystem.current;
                    var data = new PointerEventData(es) { position = pos, pressPosition = pos, button = PointerEventData.InputButton.Left, pointerPress = handler };
                    var path = PathOf(handler.transform);
                    ExecuteEvents.Execute(handler, data, ExecuteEvents.pointerEnterHandler);
                    ExecuteEvents.Execute(handler, data, ExecuteEvents.pointerDownHandler);
                    _presses.Add(new Press { Target = handler, Data = data, ReleaseAt = Time.realtimeSinceStartup + duration });
                    return new Dictionary<string, object> { ["pressed"] = true, ["path"] = path, ["release_after_s"] = Round(duration) };
                }
                case "back":
                {
                    // 返回键：交给 adapter 的 Back()（可选方法，接口不强制；按名反射）。编辑器里模拟不了系统返回键；设备上客户端改用 adb 返回键
                    if (_adapter == null) throw new BridgeError("unsupported", "没有 adapter，桥模拟不了返回键");
                    var m = _adapter.GetType().GetMethod("Back", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                    if (m == null) throw new BridgeError("unsupported", "adapter 没实现 Back()；设备上用 adb 返回键");
                    var note = m.Invoke(_adapter, null);
                    return new Dictionary<string, object> { ["handled"] = true, ["note"] = note == null ? "" : Convert.ToString(note) };
                }
                case "text":
                {
                    var target = Require(args, "target");
                    var value = MiniJson.Str(args, "value", "");
                    var t = Resolve(target) ?? throw new BridgeError("not_found", "找不到 " + target);
                    var input = t.GetComponent<InputField>();
                    if (input != null) { input.text = value; input.onEndEdit?.Invoke(value); }
                    else if (!SetTmpText(t, value)) throw new BridgeError("not_interactable", PathOf(t) + " 不是输入框");
                    return new Dictionary<string, object> { ["set"] = true, ["path"] = PathOf(t) };
                }
                case "gm":
                {
                    var category = MiniJson.Str(args, "category", "");
                    var name = Require(args, "name");
                    args.TryGetValue("value", out var value);
                    if (_adapter != null)
                    {
                        var r = _adapter.Gm(category, name, value, out var handled);
                        if (handled) return new Dictionary<string, object> { ["invoked"] = true, ["result"] = r };
                    }
                    return new Dictionary<string, object> { ["invoked"] = true, ["result"] = SrDebuggerGm(category, name, value) };
                }
                case "gm_list":
                {
                    var items = SrDebuggerGmList(MiniJson.Str(args, "category", ""));
                    return new Dictionary<string, object> { ["items"] = items, ["count"] = items.Count };
                }
                case "screenshot":
                {
                    if (Application.isBatchMode) throw new BridgeError("unsupported", "batchmode 不渲染，没有截图");
                    var name = MiniJson.Str(args, "name", "shot");
                    Directory.CreateDirectory(_outDir);
                    var path = Path.Combine(_outDir, name + "_sc.png");
                    try { if (File.Exists(path)) File.Delete(path); } catch { }
                    StartCoroutine(CaptureAtEndOfFrame(path));
                    return new Dictionary<string, object> { ["path"] = path, ["frame"] = Time.frameCount, ["screen"] = Screen.width + "x" + Screen.height, ["async"] = true };
                }
                case "file_b64":
                {
                    var rawPath = MiniJson.Str(args, "path", "");
                    if (rawPath.Length == 0)
                    {
                        var name = MiniJson.Str(args, "name", "");
                        if (name.Length == 0) throw new BridgeError("bad_args", "path 或 name 缺失");
                        rawPath = Path.Combine(_outDir, name + "_sc.png");
                    }
                    var root = Path.GetFullPath(_outDir);
                    if (!root.EndsWith(Path.DirectorySeparatorChar.ToString())) root += Path.DirectorySeparatorChar;
                    var full = Path.GetFullPath(rawPath);
                    if (!full.StartsWith(root, StringComparison.Ordinal))
                        throw new BridgeError("bad_args", "只能读 AutoTestShots 目录下的文件");
                    if (!File.Exists(full))
                        throw new BridgeError("not_found", "文件不存在或还没写完：" + full);
                    var bytes = File.ReadAllBytes(full);
                    return new Dictionary<string, object> { ["path"] = full, ["size"] = bytes.Length, ["b64"] = Convert.ToBase64String(bytes) };
                }
                case "storage":
                {
                    var reg = StorageAccess.Locate(args.TryGetValue("config", out var scv) ? scv as Dictionary<string, object> : null, out var why) ?? throw new BridgeError("unsupported", "找不到存档注册表：" + why);
                    var op = MiniJson.Str(args, "op", "names");
                    var redact = MiniJson.Bool(args, "redact", true);
                    var save = MiniJson.Bool(args, "save", true);
                    switch (op)
                    {
                        case "names":
                            return new Dictionary<string, object> { ["flavor"] = reg.Flavor, ["names"] = StorageAccess.Names(reg) };
                        case "dump":
                            return new Dictionary<string, object> { ["flavor"] = reg.Flavor, ["data"] = StorageAccess.DumpTree(reg, MiniJson.Str(args, "name"), redact) };
                        case "get":
                        {
                            var v = StorageAccess.Get(reg, Require(args, "path"), redact, out var found);
                            return new Dictionary<string, object> { ["found"] = found, ["value"] = v };
                        }
                        case "keys":
                            return new Dictionary<string, object> { ["keys"] = StorageAccess.Keys(reg, MiniJson.Str(args, "path", ""), redact) };
                        case "set":
                            if (!args.ContainsKey("value")) throw new BridgeError("bad_args", "value 缺失");
                            return new Dictionary<string, object> { ["note"] = StorageAccess.Set(reg, Require(args, "path"), args["value"], save) };
                        case "patch":
                        {
                            var patch = args.TryGetValue("patch", out var pv) ? pv as Dictionary<string, object> : null;
                            if (patch == null || patch.Count == 0) throw new BridgeError("bad_args", "patch 缺失或不是对象（{存档名:{…}}）");
                            return new Dictionary<string, object> { ["note"] = StorageAccess.Patch(reg, patch, save) };
                        }
                        default:
                            throw new BridgeError("bad_args", "storage op 只认 names / dump / get / keys / set / patch");
                    }
                }
                case "reflect":
                {
                    var hasValue = args.ContainsKey("value");
                    return ReflectExpr.Run(Require(args, "expr"), hasValue, hasValue ? args["value"] : null, (int)MiniJson.Num(args, "depth", 3));
                }
                case "freeze":
                    return Stabilize.Freeze();
                case "unfreeze":
                    return Stabilize.Unfreeze();
                case "hide":
                    return Stabilize.Hide(Require(args, "pattern"), (int)MiniJson.Num(args, "max", 20), gameObject);
                case "show":
                    return Stabilize.Show(MiniJson.Str(args, "pattern", ""));
                case "world_point":
                    return WorldPoint(args);
                case "set_resolution":
                {
                    // 1.6：编辑器双宽高比走查（ui_sweep）。钩子由编辑器入口 AiAutoTest 赋值；设备包里为 null
                    var hook = AutoTestHooks.SetResolution;
                    if (hook == null)
                        throw new BridgeError("unsupported", "set_resolution 只在编辑器里可用（AutoTestHooks.SetResolution 为空：设备包，或编辑器入口 AiAutoTest 是旧版）");
                    var w = (int)MiniJson.Num(args, "w", 0);
                    var h = (int)MiniJson.Num(args, "h", 0);
                    if (w <= 0 || h <= 0)
                        throw new BridgeError("bad_args", "set_resolution 要 w、h（正整数像素）");
                    var err = hook(w, h);
                    if (!string.IsNullOrEmpty(err))
                        throw new BridgeError("failed", err);
                    return new Dictionary<string, object> { ["w"] = w, ["h"] = h };
                }
                case "probe":
                {
                    var probes = args.TryGetValue("probes", out var pv) ? pv as Dictionary<string, object> : null;
                    if (probes == null || probes.Count == 0) throw new BridgeError("bad_args", "probes 缺失：{名字: {storage: 路径} | {reflect: 表达式}}");
                    var values = new Dictionary<string, object>();
                    var errors = new Dictionary<string, object>();
                    StorageAccess.Registry reg = null;
                    string regWhy = null;
                    foreach (var kv in probes)
                    {
                        try
                        {
                            var spec = kv.Value as Dictionary<string, object> ?? throw new BridgeError("bad_args", "探针要写成 {storage: …} 或 {reflect: …}");
                            if (spec.ContainsKey("storage"))
                            {
                                if (reg == null && regWhy == null) { reg = StorageAccess.Locate(args.TryGetValue("storage_config", out var pcv) ? pcv as Dictionary<string, object> : null, out regWhy); if (reg != null) regWhy = null; }
                                if (reg == null) throw new BridgeError("unsupported", "找不到存档注册表：" + regWhy);
                                var v = StorageAccess.Get(reg, MiniJson.Str(spec, "storage"), true, out var found);
                                if (!found) throw new BridgeError("not_found", "存档路径不存在：" + MiniJson.Str(spec, "storage"));
                                values[kv.Key] = v;
                            }
                            else if (spec.ContainsKey("reflect"))
                                values[kv.Key] = ReflectExpr.ToTree(ReflectExpr.Eval(MiniJson.Str(spec, "reflect"), null), (int)MiniJson.Num(spec, "depth", 2), new HashSet<object>(UiRules.RefEq.Instance));
                            else throw new BridgeError("bad_args", "探针要写成 {storage: …} 或 {reflect: …}");
                        }
                        catch (BridgeError e) { errors[kv.Key] = e.Code + ": " + e.Message; }
                        catch (Exception e) { errors[kv.Key] = e.GetType().Name + ": " + e.Message; }
                    }
                    return new Dictionary<string, object> { ["values"] = values, ["errors"] = errors, ["frame"] = Time.frameCount };
                }
                case "ui":
                {
                    var rules = args.TryGetValue("rules", out var rv) ? rv as Dictionary<string, object> : null;
                    if (rules == null) throw new BridgeError("bad_args", "rules 缺失（UI 框架规则，由执行器按项目配置的 ui 段下发）");
                    var op = MiniJson.Str(args, "op", "popups");
                    if (op == "popups") return UiRules.Popups(rules);
                    if (op == "close") return UiRules.Close(rules, MiniJson.Str(args, "name", ""));
                    throw new BridgeError("bad_args", "ui op 只认 popups / close");
                }
                case "time":
                {
                    var cfg = args.TryGetValue("config", out var cv) ? cv as Dictionary<string, object> : null;
                    var op = MiniJson.Str(args, "op", "status");
                    if (op == "shift")
                    {
                        if (!args.ContainsKey("seconds")) throw new BridgeError("bad_args", "seconds 缺失（相对真实时间的总偏移，秒）");
                        return TimePin.Shift(cfg, MiniJson.Num(args, "seconds"));
                    }
                    if (op == "reset") return TimePin.Reset(cfg);
                    if (op == "status") return TimePin.Status(cfg);
                    throw new BridgeError("bad_args", "time op 只认 shift / reset / status");
                }
                case "bi":
                {
                    var op = MiniJson.Str(args, "op", "since");
                    if (op == "start") return BiQueueTap.Start(args.TryGetValue("config", out var cv) ? cv as Dictionary<string, object> : null);
                    if (op == "stop") return BiQueueTap.Stop();
                    if (op == "since") return BiQueueTap.Since((long)MiniJson.Num(args, "since", 0));
                    throw new BridgeError("bad_args", "bi op 只认 start / since / stop");
                }
                case "bus":
                {
                    var op = MiniJson.Str(args, "op", "since");
                    if (op == "start") return BusTap.Start(args.TryGetValue("config", out var cv) ? cv as Dictionary<string, object> : null);
                    if (op == "stop") return BusTap.Stop();
                    if (op == "since") return BusTap.Since((long)MiniJson.Num(args, "since", 0));
                    throw new BridgeError("bad_args", "bus op 只认 start / since / stop");
                }
                case "perf":
                {
                    var op = MiniJson.Str(args, "op", "sample");
                    if (op == "reset") return Perf.Reset();
                    if (op == "sample") return Perf.Sample();
                    throw new BridgeError("bad_args", "perf op 只认 sample / reset");
                }
                case "exec":
                    return Exec(args);
                case "shot_stats":
                {
                    var name = MiniJson.Str(args, "name", "shot");
                    return Stats(Path.Combine(_outDir, name + "_sc.png"));
                }
                case "events":
                {
                    var since = (long)MiniJson.Num(args, "since", 0);
                    var evs = BiTap.Since(since, out var next);
                    return new Dictionary<string, object> { ["events"] = evs, ["next"] = next };
                }
                case "logs":
                {
                    var since = (long)MiniJson.Num(args, "since", 0);
                    var r = new List<object>();
                    long next = since;
                    lock (_logLock)
                    {
                        foreach (var l in _logs)
                            if ((long)l["seq"] > since) { r.Add(l); next = (long)l["seq"]; }
                    }
                    return new Dictionary<string, object> { ["logs"] = r, ["next"] = next };
                }
                case "prepare":
                {
                    if (_adapter == null) throw new BridgeError("unsupported", "没有 adapter");
                    var note = _adapter.Prepare(args) ?? "";
                    return new Dictionary<string, object> { ["note"] = note };
                }
                case "app":
                {
                    var aop = MiniJson.Str(args, "op") ?? "restart";
                    if (aop != "restart") throw new BridgeError("bad_args", "app 只支持 op=restart");
#if UNITY_ANDROID && !UNITY_EDITOR
                    Debug.Log("[AutoTestBridge] app restart：拉起自己后结束进程");
                    StartCoroutine(RestartSoon());   // 先把这条响应发出去，再重启
                    return new Dictionary<string, object> { ["restarting"] = true, ["after_s"] = 0.4 };
#else
                    throw new BridgeError("unsupported", "app restart 只在 Android 设备上可用（iOS 应用不能自己重启；编辑器里请手动重进 Play Mode）");
#endif
                }
                case "quit":
                {
#if UNITY_EDITOR
                    Debug.Log("[AutoTestBridge] quit → EditorApplication.Exit(0)");
                    // 响应先写出去再退（Update 里拿不到 writer，这里用 Instance 的队列约定：由调用方直接发）
                    UnityEditor.EditorApplication.delayCall += () => UnityEditor.EditorApplication.Exit(0);
                    return new Dictionary<string, object> { ["quitting"] = true };
#else
                    throw new BridgeError("unsupported", "quit 只在编辑器里可用");
#endif
                }
                default:
                    throw new BridgeError("unknown_cmd", "unknown cmd: " + cmd);
            }
        }

        // ---------------------------------------------------------------- UI 查找与点击

        private static string Require(Dictionary<string, object> args, string key)
        {
            var v = MiniJson.Str(args, key);
            if (string.IsNullOrEmpty(v)) throw new BridgeError("bad_args", key + " 缺失");
            return v;
        }

        /// <summary>Transform 路径：先在 adapter.UiRoot 下找，再在所有已加载场景的根物体下找；最后一段支持 ** 前缀通配。</summary>
        public Transform Resolve(string path)
        {
            path = path.Replace('\\', '/').Trim('/');
            var wildcard = path.EndsWith("**");
            var prefix = "";
            if (wildcard)
            {
                var cut = path.LastIndexOf('/');
                prefix = cut >= 0 ? path.Substring(cut + 1, path.Length - cut - 3) : path.Substring(0, path.Length - 2);
                path = cut >= 0 ? path.Substring(0, cut) : "";
            }
            var bases = new List<Transform>();
            if (_adapter != null && _adapter.UiRoot != null) bases.Add(_adapter.UiRoot);
            bases.Add(null);
            foreach (var b in bases)
            {
                var t = FindPath(b, path);
                if (t == null) continue;
                if (!wildcard) return t;
                var hit = FindByPrefix(t, prefix);
                if (hit != null) return hit;
            }
            return null;
        }

        private static Transform FindPath(Transform root, string path)
        {
            if (path.Length == 0) return root;
            if (root != null) return root.Find(path);
            var first = path.Split('/')[0];
            var rest = path.Length > first.Length ? path.Substring(first.Length + 1) : "";
            for (var s = 0; s < SceneManager.sceneCount; s++)
            {
                var scene = SceneManager.GetSceneAt(s);
                if (!scene.isLoaded) continue;
                foreach (var go in scene.GetRootGameObjects())
                {
                    if (go.name != first) continue;
                    var t = rest.Length == 0 ? go.transform : go.transform.Find(rest);
                    if (t != null) return t;
                }
            }
            var ddol = s_instance != null ? s_instance.gameObject.scene : default;
            if (ddol.IsValid())
            {
                foreach (var go in ddol.GetRootGameObjects())
                {
                    if (go.name != first) continue;
                    var t = rest.Length == 0 ? go.transform : go.transform.Find(rest);
                    if (t != null) return t;
                }
            }
            return null;
        }

        private static Transform FindByPrefix(Transform root, string prefix)
        {
            if (root == null)
            {
                for (var s = 0; s < SceneManager.sceneCount; s++)
                    foreach (var go in SceneManager.GetSceneAt(s).GetRootGameObjects())
                    {
                        var hit = FindByPrefix(go.transform, prefix);
                        if (hit != null) return hit;
                    }
                return null;
            }
            Transform inactive = null;
            var queue = new Queue<Transform>();
            queue.Enqueue(root);
            while (queue.Count > 0)
            {
                var t = queue.Dequeue();
                if (t != root && t.name.StartsWith(prefix, StringComparison.Ordinal))
                {
                    if (t.gameObject.activeInHierarchy) return t;
                    if (inactive == null) inactive = t;
                }
                for (var i = 0; i < t.childCount; i++) queue.Enqueue(t.GetChild(i));
            }
            return inactive;
        }

        private const int TreeLimit = 500;

        private static void Walk(Transform t, int level, int maxDepth, bool onlyActive, List<object> outNodes)
        {
            if (outNodes.Count >= TreeLimit) return;
            if (onlyActive && !t.gameObject.activeInHierarchy) return;
            var sel = t.GetComponent<Selectable>();
            var clickable = sel != null || ExecuteEvents.GetEventHandler<IPointerClickHandler>(t.gameObject) == t.gameObject;
            outNodes.Add(new Dictionary<string, object>
            {
                ["path"] = PathOf(t), ["active"] = t.gameObject.activeInHierarchy, ["children"] = t.childCount,
                ["type"] = sel != null ? sel.GetType().Name : (clickable ? "Clickable" : (t is RectTransform ? "RectTransform" : "Transform")),
            });
            if (level >= maxDepth) return;
            for (var i = 0; i < t.childCount; i++) Walk(t.GetChild(i), level + 1, maxDepth, onlyActive, outNodes);
        }

        public static string PathOf(Transform t)
        {
            var sb = new StringBuilder(t.name);
            var p = t.parent;
            while (p != null) { sb.Insert(0, p.name + "/"); p = p.parent; }
            return sb.ToString();
        }

        private static Dictionary<string, object> Describe(Transform t)
        {
            var rt = t as RectTransform;
            var d = new Dictionary<string, object>
            {
                ["found"] = true, ["path"] = PathOf(t), ["active"] = t.gameObject.activeInHierarchy,
                ["interactable"] = t.GetComponent<Selectable>() == null ? ExecuteEvents.GetEventHandler<IPointerClickHandler>(t.gameObject) != null : t.GetComponent<Selectable>().IsInteractable(),
                ["type"] = t.GetComponent<Selectable>() != null ? t.GetComponent<Selectable>().GetType().Name : (rt != null ? "RectTransform" : "Transform"),
            };
            if (rt != null)
            {
                var corners = new Vector3[4];
                rt.GetWorldCorners(corners);
                var cam = CameraFor(t);
                var a = RectTransformUtility.WorldToScreenPoint(cam, corners[0]);
                var b = RectTransformUtility.WorldToScreenPoint(cam, corners[2]);
                d["rect"] = new Dictionary<string, object> { ["x"] = Round(a.x), ["y"] = Round(a.y), ["w"] = Round(b.x - a.x), ["h"] = Round(b.y - a.y) };
            }
            var textOwner = TextOwner(t, 0);
            if (textOwner != null)
            {
                d["text"] = ReadText(textOwner);
                if (textOwner.transform != t) d["text_path"] = PathOf(textOwner.transform);
            }
            return d;
        }

        /// <summary>节点自己或 3 层内子孙里第一个"Graphic 且有 string 型 text 属性"的组件（Text、TextMeshProUGUI；
        /// 项目自己的本地化组件一般把字写进同节点的 TMP，也就覆盖了）。纯反射，不硬引用 TMP。</summary>
        private static Graphic TextOwner(Transform t, int depth)
        {
            foreach (var g in t.GetComponents<Graphic>())
                if (g != null && TextProperty(g) != null) return g;
            if (depth >= 3) return null;
            for (var i = 0; i < t.childCount; i++)
            {
                var found = TextOwner(t.GetChild(i), depth + 1);
                if (found != null) return found;
            }
            return null;
        }

        private static PropertyInfo TextProperty(Component c)
        {
            var p = c.GetType().GetProperty("text", BindingFlags.Public | BindingFlags.Instance);
            return p != null && p.PropertyType == typeof(string) && p.CanRead ? p : null;
        }

        private static string ReadText(Component c)
        {
            try { return TextProperty(c)?.GetValue(c) as string ?? ""; }
            catch (Exception) { return ""; }
        }

        private static Camera CameraFor(Transform t)
        {
            var canvas = t.GetComponentInParent<Canvas>();
            if (canvas == null) return Camera.main;
            canvas = canvas.rootCanvas;
            return canvas.renderMode == RenderMode.ScreenSpaceOverlay ? null : canvas.worldCamera;
        }

        private static Vector2 ScreenPointOf(Transform t)
        {
            var rt = t as RectTransform;
            if (rt == null) return Camera.main != null ? (Vector2)Camera.main.WorldToScreenPoint(t.position) : Vector2.zero;
            var corners = new Vector3[4];
            rt.GetWorldCorners(corners);
            var center = (corners[0] + corners[2]) * 0.5f;
            return RectTransformUtility.WorldToScreenPoint(CameraFor(t), center);
        }

        /// <summary>所有射线器里屏幕点最顶层命中的物体（funplay 式"假阳性"的反面：谁在最上面谁算数）。</summary>
        private static GameObject RaycastTop(Vector2 screenPos)
        {
            var es = EventSystem.current;
            if (es == null) return null;
            var data = new PointerEventData(es) { position = screenPos };
            var results = new List<RaycastResult>();
            es.RaycastAll(data, results);
            return results.Count > 0 ? results[0].gameObject : null;
        }

        /// <summary>drag / long_press 的点参数：key 是节点路径，或 key_xy 是 [x, y]；key 为空时读 x / y。normalized=true 时 0..1。</summary>
        private Vector2 PointArg(Dictionary<string, object> args, string key)
        {
            if (key.Length > 0 && args.TryGetValue(key, out var p) && p is string path && path.Length > 0)
                return ScreenPointOf(Resolve(path) ?? throw new BridgeError("not_found", "找不到 " + path));
            float x, y;
            if (key.Length > 0 && args.TryGetValue(key + "_xy", out var xy) && xy is List<object> l && l.Count == 2)
            {
                x = Convert.ToSingle(l[0], CultureInfo.InvariantCulture);
                y = Convert.ToSingle(l[1], CultureInfo.InvariantCulture);
            }
            else if (key.Length == 0 && args.ContainsKey("x") && args.ContainsKey("y"))
            {
                x = (float)MiniJson.Num(args, "x");
                y = (float)MiniJson.Num(args, "y");
            }
            else throw new BridgeError("bad_args", key.Length > 0 ? key + " 或 " + key + "_xy 缺失" : "target 或 x / y 缺失");
            if (MiniJson.Bool(args, "normalized")) { x *= Screen.width; y *= Screen.height; }
            return new Vector2(x, y);
        }

        private static void DoClick(GameObject handler, Vector2 screenPos)
        {
            var es = EventSystem.current;
            var data = new PointerEventData(es) { position = screenPos, button = PointerEventData.InputButton.Left, clickCount = 1 };
            ExecuteEvents.Execute(handler, data, ExecuteEvents.pointerEnterHandler);
            ExecuteEvents.Execute(handler, data, ExecuteEvents.pointerDownHandler);
            ExecuteEvents.Execute(handler, data, ExecuteEvents.pointerUpHandler);
            ExecuteEvents.Execute(handler, data, ExecuteEvents.pointerClickHandler);
            if (handler == null) return;   // 点击处理里把自己销毁了（关闭按钮），再发 pointerExit 会 MissingReferenceException
            ExecuteEvents.Execute(handler, data, ExecuteEvents.pointerExitHandler);
        }

        private static bool SetTmpText(Transform t, string value)
        {
            foreach (var c in t.GetComponents<Component>())
            {
                if (c == null) continue;
                var type = c.GetType();
                if (type.FullName != "TMPro.TMP_InputField") continue;
                type.GetProperty("text")?.SetValue(c, value);
                return true;
            }
            return false;
        }

        // ---------------------------------------------------------------- GM（SRDebugger 反射，不硬引用）

        private object SrDebuggerGm(string category, string name, object value)
        {
            var mgrType = FindType("SRF.Service.SRServiceManager");
            var svcType = FindType("SRDebugger.Services.IOptionsService");
            if (mgrType == null || svcType == null) throw new BridgeError("unsupported", "工程里没有 SRDebugger");
            var get = mgrType.GetMethod("GetService", BindingFlags.Public | BindingFlags.Static, null, Type.EmptyTypes, null)?.MakeGenericMethod(svcType);
            var svc = get?.Invoke(null, null) ?? throw new BridgeError("internal", "SRServiceManager.GetService<IOptionsService> 返回 null");
            var options = svcType.GetProperty("Options")?.GetValue(svc) as System.Collections.IEnumerable ?? throw new BridgeError("internal", "IOptionsService.Options 不可读");
            var sameCategory = new List<string>();
            foreach (var opt in options)
            {
                var ot = opt.GetType();
                var optCategory = Convert.ToString(ot.GetProperty("Category")?.GetValue(opt));
                var optName = Convert.ToString(ot.GetProperty("Name")?.GetValue(opt));
                if (category.Length > 0 && optCategory != category) continue;
                sameCategory.Add(optName);
                if (optName != name) continue;
                // SRDebugger 1.x：OptionDefinition.Method 是 SRF.Helpers.MethodReference（Invoke(object[])），
                // Property 是 SRF.Helpers.PropertyReference（PropertyType / GetValue() / SetValue(object)）——实测如此，不是裸的 MethodInfo
                var method = ot.GetProperty("Method")?.GetValue(opt);
                var property = ot.GetProperty("Property")?.GetValue(opt);
                if (method != null)
                {
                    if (method is MethodInfo mi)
                    {
                        var target = ot.GetProperty("Target")?.GetValue(opt);
                        var ps = mi.GetParameters();
                        return mi.Invoke(target, ps.Length == 0 ? null : new[] { ConvertTo(value, ps[0].ParameterType) });
                    }
                    var invoke = method.GetType().GetMethod("Invoke", new[] { typeof(object[]) }) ?? throw new BridgeError("internal", "MethodReference 没有 Invoke(object[])");
                    var callArgs = value == null ? new object[0] : new[] { value };
                    return invoke.Invoke(method, new object[] { callArgs });
                }
                if (property != null)
                {
                    if (property is PropertyInfo pi)
                    {
                        var target = ot.GetProperty("Target")?.GetValue(opt);
                        if (value != null && pi.CanWrite) pi.SetValue(target, ConvertTo(value, pi.PropertyType));
                        return pi.CanRead ? pi.GetValue(target) : null;
                    }
                    var pt = property.GetType();
                    var propType = pt.GetProperty("PropertyType")?.GetValue(property) as Type;
                    var setter = pt.GetMethod("SetValue", new[] { typeof(object) });
                    var getter = pt.GetMethod("GetValue", Type.EmptyTypes);
                    if (value != null && setter != null) setter.Invoke(property, new[] { propType != null ? ConvertTo(value, propType) : value });
                    return getter?.Invoke(property, null);
                }
                throw new BridgeError("internal", "GM 条目既没有 Method 也没有 Property");
            }
            throw new BridgeError("not_found", "没有 GM " + category + "/" + name + "；" + (category.Length > 0 ? category : "全部") + " 下可用：" + string.Join(", ", sameCategory));
        }

        /// <summary>1.7：列出 SRDebugger 的 GM 项。name 是 gm 命令要传的名字（OptionDefinition.Name），member 是背后的 C# 成员名；
        /// kind = method / property，type = 属性类型或方法参数类型，value = 属性当前值（只放基础类型，其余给类型名）。</summary>
        private List<object> SrDebuggerGmList(string category)
        {
            var mgrType = FindType("SRF.Service.SRServiceManager");
            var svcType = FindType("SRDebugger.Services.IOptionsService");
            if (mgrType == null || svcType == null) throw new BridgeError("unsupported", "工程里没有 SRDebugger");
            var get = mgrType.GetMethod("GetService", BindingFlags.Public | BindingFlags.Static, null, Type.EmptyTypes, null)?.MakeGenericMethod(svcType);
            var svc = get?.Invoke(null, null) ?? throw new BridgeError("internal", "SRServiceManager.GetService<IOptionsService> 返回 null");
            var options = svcType.GetProperty("Options")?.GetValue(svc) as IEnumerable ?? throw new BridgeError("internal", "IOptionsService.Options 不可读");
            var list = new List<object>();
            foreach (var opt in options)
            {
                if (opt == null) continue;
                var ot = opt.GetType();
                var optCategory = Convert.ToString(ot.GetProperty("Category")?.GetValue(opt));
                if (category.Length > 0 && optCategory != category) continue;
                var item = new Dictionary<string, object>
                {
                    ["category"] = optCategory, ["name"] = Convert.ToString(ot.GetProperty("Name")?.GetValue(opt)),
                };
                var method = ot.GetProperty("Method")?.GetValue(opt);
                var property = ot.GetProperty("Property")?.GetValue(opt);
                try
                {
                    if (method != null)
                    {
                        item["kind"] = "method";
                        var mi = method as MethodInfo ?? InnerMember(method) as MethodInfo;
                        if (mi != null)
                        {
                            item["member"] = mi.Name;
                            var ps = mi.GetParameters();
                            item["type"] = ps.Length == 0 ? null : ps[0].ParameterType.Name;
                        }
                    }
                    else if (property != null)
                    {
                        item["kind"] = "property";
                        object val = null;
                        if (property is PropertyInfo pi)
                        {
                            item["member"] = pi.Name;
                            item["type"] = pi.PropertyType.Name;
                            item["writable"] = pi.CanWrite;
                            if (pi.CanRead) val = pi.GetValue(ot.GetProperty("Target")?.GetValue(opt));
                        }
                        else
                        {
                            var pt = property.GetType();
                            var inner = InnerMember(property) as PropertyInfo;
                            item["member"] = inner?.Name;
                            item["type"] = (pt.GetProperty("PropertyType")?.GetValue(property) as Type)?.Name ?? inner?.PropertyType.Name;
                            item["writable"] = inner == null || inner.CanWrite;
                            val = pt.GetMethod("GetValue", Type.EmptyTypes)?.Invoke(property, null);
                        }
                        item["value"] = val == null || val is string || val is bool || val.GetType().IsPrimitive ? val
                            : val is Enum ? val.ToString() : (object)("<" + val.GetType().Name + ">");
                    }
                }
                catch (Exception e)
                {
                    item["error"] = (e.InnerException ?? e).GetType().Name + ": " + (e.InnerException ?? e).Message;
                }
                list.Add(item);
            }
            return list;
        }

        /// <summary>SRF 的 MethodReference / PropertyReference 把 MethodInfo / PropertyInfo 包在私有字段里，按类型找出来（取成员名用）。</summary>
        private static MemberInfo InnerMember(object reference)
        {
            for (var t = reference.GetType(); t != null && t != typeof(object); t = t.BaseType)
            {
                foreach (var f in t.GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic))
                {
                    if (typeof(MethodInfo).IsAssignableFrom(f.FieldType) || typeof(PropertyInfo).IsAssignableFrom(f.FieldType))
                    {
                        if (f.GetValue(reference) is MemberInfo m) return m;
                    }
                }
            }
            return null;
        }

        // ---------------------------------------------------------------- 世界坐标输入接缝（1.3）
        // 3D 棋盘这类自己轮询 Input 的游戏，UGUI 事件到不了；约定游戏侧（只在 Debug / 开发包生效）提供
        //   public static class AutoTestInput { public static void QueueTap(float x, float y); }   // Unity 屏幕像素，原点左下
        // 读输入的地方先取这次排的按下，后面的拾取 / 判定照旧。类名按短名找（命名空间随项目）；热更程序集加载晚，没找到 5 秒后再找。
        private static System.Reflection.MethodInfo s_queueTap;
        private static float s_queueTapRetryAt;

        private static bool WorldTap(Vector2 pos)
        {
            if (s_queueTap == null && Time.realtimeSinceStartup >= s_queueTapRetryAt)
            {
                s_queueTapRetryAt = Time.realtimeSinceStartup + 5f;
                foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                {
                    Type[] types;
                    try { types = asm.GetTypes(); } catch (System.Reflection.ReflectionTypeLoadException e) { types = e.Types; } catch { continue; }
                    foreach (var t in types)
                    {
                        if (t == null || t.Name != "AutoTestInput") continue;
                        var m = t.GetMethod("QueueTap", BindingFlags.Public | BindingFlags.Static, null, new[] { typeof(float), typeof(float) }, null);
                        if (m != null) { s_queueTap = m; break; }
                    }
                    if (s_queueTap != null) break;
                }
            }
            if (s_queueTap == null) return false;
            try { s_queueTap.Invoke(null, new object[] { pos.x, pos.y }); return true; }
            catch (Exception e) { Debug.LogWarning("[AutoTest] AutoTestInput.QueueTap 失败：" + e.Message); return false; }
        }

        private static Type FindType(string fullName)
        {
            foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
            {
                var t = asm.GetType(fullName, false);
                if (t != null) return t;
            }
            return null;
        }

        private static object ConvertTo(object value, Type type)
        {
            if (value == null) return type.IsValueType ? Activator.CreateInstance(type) : null;
            if (type.IsInstanceOfType(value)) return value;
            if (type.IsEnum) return Enum.Parse(type, Convert.ToString(value), true);
            return Convert.ChangeType(value, type, CultureInfo.InvariantCulture);
        }

        // ---------------------------------------------------------------- wait_until 表达式

        private bool Eval(string expr, long eventsSince)
        {
            expr = expr.Trim();
            if (expr.StartsWith("exists "))
            {
                var t = Resolve(expr.Substring(7).Trim());
                return t != null && t.gameObject.activeInHierarchy;
            }
            if (expr.StartsWith("event "))
            {
                var rest = expr.Substring(6).Trim();
                var idx = rest.IndexOf(" with ", StringComparison.Ordinal);
                var name = idx >= 0 ? rest.Substring(0, idx).Trim() : rest;
                var want = new Dictionary<string, string>();
                if (idx >= 0)
                    foreach (var kv in rest.Substring(idx + 6).Split(','))
                    {
                        var eq = kv.IndexOf('=');
                        if (eq <= 0) throw new BridgeError("bad_args", "表达式不合法：" + expr);
                        want[kv.Substring(0, eq).Trim()] = kv.Substring(eq + 1).Trim();
                    }
                foreach (var ev in BiTap.Since(eventsSince, out _))
                {
                    if (Convert.ToString(ev["name"]) != name) continue;
                    var ps = ev["params"] as Dictionary<string, object>;
                    var all = true;
                    foreach (var kv in want)
                        if (ps == null || !ps.TryGetValue(kv.Key, out var v) || Convert.ToString(v, CultureInfo.InvariantCulture) != kv.Value) { all = false; break; }
                    if (all) return true;
                }
                return false;
            }
            if (expr.StartsWith("state."))
            {
                var parts = expr.Split(new[] { ' ' }, 3, StringSplitOptions.RemoveEmptyEntries);
                if (parts.Length != 3) throw new BridgeError("bad_args", "表达式不合法：" + expr);
                var field = parts[0].Substring(6);
                var op = parts[1];
                var raw = parts[2].Trim().Trim('\'', '"');
                object cur = null;
                if (_adapter != null)
                {
                    if (field == "stage") cur = _adapter.Stage;
                    else if (field == "ready") cur = _adapter.IsReady;
                    else { var snap = _adapter.Snapshot(); if (snap != null) snap.TryGetValue(field, out cur); }
                }
                var curNum = ToNumber(cur, out var curIsNum);
                var rawNum = ToNumber(raw, out var rawIsNum);
                int cmp;
                if (curIsNum && rawIsNum) cmp = curNum.CompareTo(rawNum);
                else cmp = string.CompareOrdinal(Convert.ToString(cur, CultureInfo.InvariantCulture) ?? "", raw);
                switch (op)
                {
                    case "==": return cmp == 0;
                    case "!=": return cmp != 0;
                    case ">": return cmp > 0;
                    case "<": return cmp < 0;
                    case ">=": return cmp >= 0;
                    case "<=": return cmp <= 0;
                    default: throw new BridgeError("bad_args", "表达式不合法：" + expr);
                }
            }
            throw new BridgeError("bad_args", "表达式不合法：" + expr);
        }

        private static double ToNumber(object v, out bool ok)
        {
            ok = false;
            if (v == null) return 0;
            if (v is bool b) { ok = true; return b ? 1 : 0; }
            if (v is int || v is long || v is float || v is double || v is decimal) { ok = true; return Convert.ToDouble(v, CultureInfo.InvariantCulture); }
            var s = Convert.ToString(v, CultureInfo.InvariantCulture);
            if (string.Equals(s, "true", StringComparison.OrdinalIgnoreCase)) { ok = true; return 1; }
            if (string.Equals(s, "false", StringComparison.OrdinalIgnoreCase)) { ok = true; return 0; }
            if (double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out var d)) { ok = true; return d; }
            return 0;
        }

        // ---------------------------------------------------------------- 日志与截图

        private static readonly System.Diagnostics.Stopwatch s_clock = System.Diagnostics.Stopwatch.StartNew();

        private void OnLog(string condition, string stackTrace, LogType type)
        {
            // 可能来自任何线程：这里不能碰 Time.*，用 Stopwatch
            if (condition != null && condition.StartsWith("[AutoTestBridge]")) return;
            lock (_logLock)
            {
                _logSeq++;
                _logs.Add(new Dictionary<string, object> { ["seq"] = _logSeq, ["level"] = type.ToString(), ["msg"] = condition ?? "", ["t"] = Round(s_clock.Elapsed.TotalSeconds) });
                if (_logs.Count > LogCapacity) _logs.RemoveAt(0);
            }
        }

        /// <summary>档 2：Assembly.Load 执行器编好的片段 DLL，调静态入口（无参，或一个 object 参数收 args.input）。纯 IL2CPP 后端不支持动态加载，返回 unsupported。</summary>
        private static Dictionary<string, object> Exec(Dictionary<string, object> args)
        {
            var b64 = Require(args, "dll");
            byte[] bytes;
            try { bytes = Convert.FromBase64String(b64); }
            catch (FormatException) { throw new BridgeError("bad_args", "dll 不是合法 Base64"); }
            Assembly asm;
            try { asm = Assembly.Load(bytes); }
            catch (Exception e) { throw new BridgeError("unsupported", "本包不能动态加载程序集（" + ScriptingBackend() + "）：" + e.GetType().Name + ": " + e.Message); }
            var entry = MiniJson.Str(args, "entry", "Snippet.Run");
            var dot = entry.LastIndexOf('.');
            if (dot <= 0) throw new BridgeError("bad_args", "entry 写成 类型全名.方法名");
            var type = asm.GetType(entry.Substring(0, dot)) ?? throw new BridgeError("not_found", "片段里没有类型 " + entry.Substring(0, dot));
            var m = type.GetMethod(entry.Substring(dot + 1), BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static) ?? throw new BridgeError("not_found", "片段里没有静态方法 " + entry);
            var ps = m.GetParameters();
            object result;
            try { result = m.Invoke(null, ps.Length == 0 ? null : new[] { args.TryGetValue("input", out var input) ? input : null }); }
            catch (TargetInvocationException e)
            {
                var inner = e.InnerException ?? e;
                var st = inner.StackTrace ?? "";
                throw new BridgeError("invoke_failed", inner.GetType().Name + ": " + inner.Message + (st.Length > 0 ? "\n" + (st.Length > 1500 ? st.Substring(0, 1500) : st) : ""));
            }
            var depth = (int)MiniJson.Num(args, "depth", 3);
            return new Dictionary<string, object>
            {
                ["assembly"] = asm.GetName().Name, ["type"] = result == null ? "null" : ReflectExpr.FriendlyName(result.GetType()),
                ["value"] = ReflectExpr.ToTree(result, depth, new HashSet<object>(UiRules.RefEq.Instance)),
            };
        }

        /// <summary>编辑器 / Mono / IL2CPP（带 HybridCLR 时注明，可动态加载）。</summary>
        private static string ScriptingBackend()
        {
            if (Application.isEditor) return "editor-mono";
#if ENABLE_IL2CPP
            return Reflect.FindType("HybridCLR.RuntimeApi") != null ? "il2cpp+hybridclr" : "il2cpp";   // 不能用 Mono.Runtime 判断：IL2CPP 的 mscorlib 里也有这个类型
#else
            return "mono";
#endif
        }

        /// <summary>帧末抓整屏自己写 PNG（先写 .tmp 再改名，执行器看到文件就是完整的）。不用 CaptureScreenshot：它在移动端把参数当相对 persistentDataPath 的文件名。</summary>
        private IEnumerator CaptureAtEndOfFrame(string path)
        {
            yield return new WaitForEndOfFrame();
            Texture2D tex = null;
            try
            {
                tex = ScreenCapture.CaptureScreenshotAsTexture();
                var bytes = tex.EncodeToPNG();
                var tmp = path + ".tmp";
                File.WriteAllBytes(tmp, bytes);
                if (File.Exists(path)) File.Delete(path);
                File.Move(tmp, path);
            }
            catch (Exception e) { Debug.LogWarning("[AutoTest] 截图写盘失败 " + path + "：" + e.Message); }
            finally { if (tex != null) Destroy(tex); }
        }

        /// <summary>world_point：节点（UI 或场景物体）或世界坐标 → 屏幕坐标。返回 Unity 像素（原点左下）和归一化坐标（原点左上，执行器乘物理分辨率后注入触摸）。</summary>
        private Dictionary<string, object> WorldPoint(Dictionary<string, object> args)
        {
            Vector2 sp;
            bool inFront = true;
            string path = null;
            var target = MiniJson.Str(args, "path", MiniJson.Str(args, "target", ""));
            if (target.Length > 0)
            {
                var t = Resolve(target) ?? throw new BridgeError("not_found", "找不到 " + target);
                path = PathOf(t);
                if (t is RectTransform) sp = ScreenPointOf(t);
                else
                {
                    var cam = CameraArg(args) ?? MainCamera();
                    var r = t.GetComponent<Renderer>();
                    var v = cam.WorldToScreenPoint(r != null ? r.bounds.center : t.position);
                    sp = v;
                    inFront = v.z > 0;
                }
            }
            else if (args.TryGetValue("world", out var w) && w is List<object> l && l.Count == 3)
            {
                var cam = CameraArg(args) ?? MainCamera();
                var v = cam.WorldToScreenPoint(new Vector3(Convert.ToSingle(l[0], CultureInfo.InvariantCulture), Convert.ToSingle(l[1], CultureInfo.InvariantCulture), Convert.ToSingle(l[2], CultureInfo.InvariantCulture)));
                sp = v;
                inFront = v.z > 0;
            }
            else throw new BridgeError("bad_args", "给 path（节点路径）或 world=[x,y,z]");
            var onScreen = inFront && sp.x >= 0 && sp.y >= 0 && sp.x <= Screen.width && sp.y <= Screen.height;
            var top = onScreen ? RaycastTop(sp) : null;
            var d = new Dictionary<string, object>
            {
                ["screen"] = new List<object> { Round(sp.x), Round(sp.y) },
                ["normalized"] = new List<object> { Math.Round(sp.x / Math.Max(1, Screen.width), 5), Math.Round(1 - sp.y / Math.Max(1, Screen.height), 5) },
                ["screen_size"] = new List<object> { Screen.width, Screen.height },
                ["on_screen"] = onScreen,
                ["ui_top"] = top != null ? PathOf(top.transform) : null,
            };
            if (path != null) d["path"] = path;
            return d;
        }

        private static Camera MainCamera()
        {
            var cam = Camera.main;
            if (cam == null) throw new BridgeError("unsupported", "没有 Camera.main，给 camera 参数");
            return cam;
        }

        private Camera CameraArg(Dictionary<string, object> args)
        {
            var c = MiniJson.Str(args, "camera", "");
            if (c.Length == 0) return null;
            var t = Resolve(c) ?? throw new BridgeError("not_found", "找不到相机 " + c);
            var cam = t.GetComponent<Camera>();
            if (cam == null) throw new BridgeError("bad_args", c + " 上没有 Camera");   // 不能用 ??：Unity 的"假 null"不等于 C# null
            return cam;
        }

        private static Dictionary<string, object> Stats(string path)
        {
            if (!File.Exists(path)) return new Dictionary<string, object> { ["status"] = "pending" };
            var bytes = File.ReadAllBytes(path);
            var tex = new Texture2D(2, 2);
            if (!tex.LoadImage(bytes)) return new Dictionary<string, object> { ["status"] = "decode_failed" };
            var px = tex.GetPixels32();
            long sum = 0, nonBlack = 0;
            foreach (var c in px)
            {
                var v = (c.r + c.g + c.b) / 3;
                sum += v;
                if (v > 16) nonBlack++;
            }
            var n = Math.Max(px.Length, 1);
            int w = tex.width, h = tex.height;
            Destroy(tex);
            return new Dictionary<string, object>
            {
                ["status"] = "ok", ["width"] = w, ["height"] = h, ["mean"] = Round((double)sum / n), ["non_black_ratio"] = Round((double)nonBlack / n), ["bytes"] = bytes.Length,
            };
        }

        // ---------------------------------------------------------------- JSON 响应

        /// <summary>1.6：只列运行时才知道有没有的可选能力（客户端按它决定用不用），基础命令不列。</summary>
        private static List<object> Capabilities()
        {
            var caps = new List<object>();
            if (AutoTestHooks.SetResolution != null) caps.Add("set_resolution");
            return caps;
        }

        private static double Round(double v) => Math.Round(v, 3);

        private static string Ok(double id, Dictionary<string, object> data)
        {
            return MiniJson.Serialize(new Dictionary<string, object> { ["id"] = id, ["ok"] = true, ["data"] = data });
        }

        private static string Err(double id, string code, string message)
        {
            return MiniJson.Serialize(new Dictionary<string, object> { ["id"] = id, ["ok"] = false, ["code"] = code, ["error"] = message });
        }
    }
}
