/* device-qa 控制台界面逻辑（公共函数、路由在 console.html 里） */

/* ======================================================== 监控室 */
const MON = {project: "", state: "", text: "", empty: false, deadAgents: false, _projSig: "", _sessSig: "", _agentSig: ""};
async function showMonitor(){
  const el = $("#v-monitor");
  if(!el.dataset.built){
    el.dataset.built = 1;
    el.innerHTML = `
      <div class="page-head">
        <h1>监控室</h1>
        <span class="sp"></span>
        <button onclick="wifiPanel()" title="连接同一 WiFi 下的手机">无线连接</button>
        <button onclick="loadDeviceWall(true)">刷新设备</button>
      </div>
      <div class="kpis" id="monKpis"></div>
      <div class="card" id="monJobs" style="margin-bottom:14px;display:none"></div>
      <div class="grid" style="grid-template-columns:1fr 310px;align-items:start">
        <div class="card">
          <h2>测试会话<span class="sp"></span>
            <select id="monProject" onchange="MON.project=this.value;MON._sessSig='';renderSessions()"><option value="">全部项目</option></select>
            <select id="monState" onchange="MON.state=this.value;MON._sessSig='';renderSessions()"><option value="">全部状态</option><option value="running">进行中</option><option value="interrupted">异常中断</option><option value="closed">已结束</option></select>
            <input type="text" id="monText" placeholder="搜索会话 / 设备 / 执行者" oninput="MON.text=this.value;MON._sessSig='';renderSessions()" style="width:190px">
          </h2>
          <div id="sessTable" style="overflow:auto"></div>
        </div>
        <div class="grid">
          <div class="card"><h2>设备池<span class="sp"></span><button class="link" onclick="loadDeviceWall(true)">刷新</button></h2><div id="devWall" class="list"><div class="empty">正在查设备…</div></div></div>
          <div class="card"><h2>AI 客户端</h2><div id="agentList" class="list"></div></div>
        </div>
      </div>`;
  }
  MON._sessSig = ""; MON._agentSig = "";
  await loadMonitor(); loadDeviceWall();
  TIMERS.mon = setInterval(() => { if(document.visibilityState === "visible") loadMonitor(); }, 3000);
  TIMERS.dev = setInterval(() => { if(document.visibilityState === "visible") loadDeviceWall(); }, 20000);
}
let MONDATA = null;
async function loadMonitor(){
  const r = await GET("/api/monitor"); if(!r.ok) return; MONDATA = r;
  const st = r.stats;
  $("#liveBadge").className = "live-box " + (st.running ? "ok" : "");
  $("#liveBadge").innerHTML = st.running ? `<span class="dot live" style="background:var(--ok)"></span>${st.running} 个会话进行中` : `<span class="dot" style="background:var(--muted)"></span>当前空闲`;
  const kp = $("#monKpis"); if(!kp) return;
  kp.innerHTML = [
    ["进行中的会话", st.running, st.running ? "AI 正在测试" : "当前空闲"],
    ["在线 AI 客户端", st.agents_alive, "接入 MCP 的进程"],
    ["今日会话", st.today, "含已结束"],
    ["异常中断", st.interrupted, st.interrupted ? `核对设备后在会话行里「标为已结束」` : "无异常"],
  ].map(([l, v, s], i) => `<div class="kpi"><div class="l">${l}</div><div class="v" style="${i === 3 && v ? "color:var(--bad)" : ""}">${v}</div><div class="s">${s}</div></div>`).join("");
  const mj = $("#monJobs");
  if(mj){ mj.style.display = r.jobs?.length ? "" : "none"; if(r.jobs?.length) mj.innerHTML = `<h2>进行中的测试任务<span class="sp"></span><a class="hint" href="#jobs">全部任务 →</a></h2>` + jobStrip(r.jobs); }
  const projs = [...new Set(r.sessions.map(s => s.project))].sort();
  const sel = $("#monProject"), sig = projs.join("\u0001");
  if(sel && sig !== MON._projSig && document.activeElement !== sel){
    MON._projSig = sig;
    const keep = MON.project || sel.value;
    sel.innerHTML = `<option value="">全部项目</option>` + projs.map(p => `<option ${p === keep ? "selected" : ""}>${esc(p)}</option>`).join("");
    sel.value = keep;
  }
  if($("#monState")) $("#monState").value = MON.state || "";
  if($("#monText") && document.activeElement?.id !== "monText") $("#monText").value = MON.text || "";
  renderSessions(); renderAgents();
}
const STATE = {running:["进行中","ok"], interrupted:["异常中断","bad"], closed:["已结束","gray"]};
function renderSessions(){
  if(!MONDATA || !$("#sessTable")) return;
  let rows = MONDATA.sessions;
  if(MON.project) rows = rows.filter(s => s.project === MON.project);
  if(MON.state) rows = rows.filter(s => s.state === MON.state);
  rows = [...rows].sort((a, b) => ((b.started || 0) - (a.started || 0)) * (MON.asc ? -1 : 1));   // 按开始时间：默认最新在前，点表头切换
  if(MON.text){ const w = MON.text.toLowerCase(); rows = rows.filter(s => JSON.stringify([s.session_id, s.serial, s.model, s.agent?.name, s.note]).toLowerCase().includes(w)); }
  const isEmpty = s => s.state === "closed" && !(s.results || {}).total;
  const nEmpty = MON.state || MON.text ? 0 : rows.filter(isEmpty).length;
  if(nEmpty && !MON.empty) rows = rows.filter(s => !isEmpty(s));
  const sig = JSON.stringify([MON.empty, MON.asc, nEmpty, rows.map(s => [s.session_id, s.state, s.steps, s.last_activity, s.results])]);
  if(sig === MON._sessSig && !rows.some(s => s.state === "running")) return;
  MON._sessSig = sig;
  const more = nEmpty ? `<div class="hint" style="margin-top:6px">${MON.empty ? "" : `已收起 ${nEmpty} 个没记结论的已结束会话，`}<a href="javascript:void 0" onclick="MON.empty=!MON.empty;MON._sessSig='';renderSessions()">${MON.empty ? "收起没记结论的会话" : "显示"}</a></div>` : "";
  if(!rows.length && more){ $("#sessTable").innerHTML = `<div class="empty">没有记过结论的会话</div>` + more; return; }
  if(!rows.length){ $("#sessTable").innerHTML = `<div class="empty">还没有会话记录。AI 通过 MCP 调 session_open 开始测试后，这里会实时出现。<br>产物目录：${esc(MONDATA.out_root)}</div>`; return; }
  const short = t => { if(!t) return ""; const d = new Date(t * 1000), p2 = n => String(n).padStart(2, "0");
    return `${d.getFullYear() === new Date().getFullYear() ? "" : d.getFullYear() + "/"}${d.getMonth() + 1}/${d.getDate()} ${p2(d.getHours())}:${p2(d.getMinutes())}`; };
  $("#sessTable").innerHTML = `<table class="stbl"><tr><th>状态</th><th>项目 / 执行者</th><th>设备</th><th style="cursor:pointer;user-select:none" title="按开始时间排序，点击切换" onclick="MON.asc=!MON.asc;MON._sessSig='';renderSessions()">开始 / 时长 ${MON.asc ? "↑" : "↓"}</th><th class="num">步数</th><th style="min-width:170px">测试结论</th></tr>${rows.map(s => {
    const [lab, k] = STATE[s.state] || [s.state, "gray"];
    const end = s.state === "closed" ? (s.closed_at || s.last_activity) : Date.now() / 1000;
    const res = s.results || {}; const counts = {}; VORDER.forEach(v => { if(res[v]) counts[v] = res[v]; });
    const irr = (s.close?.irreversible || s.irreversible || []).length, probs = (res.fail || 0) + (res.mismatch || 0);
    const who = s.agent?.name || (s.legacy ? "旧版记录" : "-");
    return `<tr class="click" onclick="location.hash='#session/${encodeURIComponent(s.session_id)}'">
      <td><span class="pill ${k}">${s.state === "running" ? '<span class="dot live" style="background:var(--ok)"></span>' : ""}${lab}</span>${s.state === "interrupted" ? `<div class="t2" title="最后一次操作 ${esc(fmtT(s.last_activity))}">${s.last_activity ? "停了 " + fmtDur(Date.now() / 1000 - s.last_activity) : ""}　<a href="javascript:void 0" onclick="event.stopPropagation();monCloseInterrupted(${jsq(s.session_id)}, ${(s.pending_undo || []).length})">标为已结束</a></div>` : ""}</td>
      <td><div class="t1">${esc(s.project)}</div><div class="t2">${esc(who)}${s.test_account ? ' · <span title="会话在测试账号上，允许写操作">测试账号</span>' : ""}</div></td>
      <td><div class="t1">${esc(s.model || s.serial || "")}</div>${s.model ? `<div class="subid">${esc(s.serial)}</div>` : ""}</td>
      <td title="${esc(fmtT(s.started))}"><div class="t1">${short(s.started)}</div><div class="t2">${s.started ? fmtDur(end - s.started) : ""}</div></td>
      <td class="num">${s.steps}</td>
      <td>${res.total ? `<div title="${VORDER.filter(v => res[v]).map(v => VERD[v][0] + " " + res[v]).join("，")}">${stackBar(counts, res.total)}</div>` : ""}
        <div class="t2">${res.total ? `${res.total} 个点${probs ? ` · <b style="color:var(--v-fail)">${probs} 问题</b>` : ""}` : "未记录"}${irr ? ` · <b style="color:var(--bad)" title="撤销不了的写操作，要写进报告">写操作 ${irr}</b>` : ""}</div></td></tr>`;
  }).join("")}</table>` + more;
}
// 异常中断的会话（AI 进程已退出、没走 session_close）：核对过设备状态后标为已结束，不再挂在「异常中断」里
async function monCloseInterrupted(sid, undo){
  if(!(await uiConfirm(`把会话 ${sid} 标为已结束？${undo ? `\n它还有 ${undo} 项改动没撤销（会记进会话收尾信息）：请先核对设备上的存档 / 时间 / GM 状态。` : "\n执行它的 AI 进程已退出，会话没正常收尾：请先核对设备状态。"}`, {title: "标为已结束", okText: "标为已结束"}))) return;
  const r = await POST("/api/session/close_interrupted", {id: sid}); if(!r.ok) return;
  toast("已标为结束" + (r.pending_undo?.length ? `，${r.pending_undo.length} 项没撤销的改动已记录` : ""), "ok", 4000);
  MON._sessSig = ""; loadMonitor();
}
function renderAgents(){
  const el = $("#agentList"); if(!el || !MONDATA) return;
  const all = MONDATA.agents, alive = all.filter(a => a.alive), dead = all.filter(a => !a.alive).slice(0, 12);
  const sig = JSON.stringify([MON.deadAgents, alive.map(a => [a.key, a.last_seen]), dead.length]);
  if(sig === MON._agentSig) return;
  MON._agentSig = sig;
  const item = a => `<div class="item" onclick="showAgent(${jsq(a.key)})" title="${esc(a.cwd)}">
    <div class="row" style="margin:0"><span class="dot ${a.alive ? "live" : ""}" style="background:${a.alive ? "var(--ok)" : "var(--v-skip)"}"></span><span class="t">${esc(a.name)}</span><span class="sp" style="flex:1"></span><span class="hint">pid ${esc(a.pid)} · ${ago(a.last_seen)}</span></div>
    <div class="subid" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(base(a.cwd || ""))}</div></div>`;
  el.innerHTML = !all.length ? `<div class="empty">还没有客户端接入过。<br>到「设置 → MCP 接入」拿配置。</div>`
    : (alive.map(item).join("") || `<div class="hint">没有在线的客户端</div>`)
      + (dead.length ? `<div class="hint" style="margin-top:6px"><a href="javascript:void 0" onclick="MON.deadAgents=!MON.deadAgents;MON._agentSig='';renderAgents()">${MON.deadAgents ? "收起" : "显示"}已退出的 ${dead.length} 个</a></div>${MON.deadAgents ? dead.map(item).join("") : ""}` : "");
}
async function showAgent(key){
  DR.next = {fn: "showAgent", args: [key]};
  const r = await GET("/api/agent?key=" + encodeURIComponent(key)); if(!r.ok) return;
  const m = r.meta;
  openDrawer(`客户端：${m.name}`, `<div class="kv"><div>进程</div><div>pid ${esc(m.pid)} @ ${esc(m.host)}</div><div>启动</div><div>${fmtT(m.started)}</div><div>最后活动</div><div>${fmtT(m.last_seen)}</div><div>工作目录</div><div class="mono">${esc(m.cwd)}</div></div>
    <h3 style="font-size:13px;margin:14px 0 6px">全部工具调用（${r.events.length}）</h3><div class="tl">${r.events.slice().reverse().map(evRow).join("") || '<div class="empty">没有调用</div>'}</div>`);
}
let DEVS = [];
async function loadDeviceWall(){
  const r = await tool("device_list", {check_lock: false}, {quiet: true}); if(!r.ok) return;
  DEVS = r.result.devices || [];
  const leases = (MONDATA?.leases) || [];
  const ST = {free:["空闲","ok"], leased:["占用中","warn"], locked:["锁屏","bad"], offline:["离线","bad"], unauthorized:["未授权调试","bad"], disconnected:["未连接","gray"], connected:["已连接（iOS 未实测）","gray"]};
  const el = $("#devWall"); if(!el) return;
  el.innerHTML = DEVS.length ? DEVS.map(d => {
    const [lab, k] = ST[d.status] || [d.status, "gray"];
    const run = MONDATA?.sessions.find(s => s.serial === d.serial && s.state === "running");
    const ls = leases.find(l => l.serial === d.serial && !l.active);
    return `<div class="item" ${run ? `onclick="location.hash='#session/${encodeURIComponent(run.session_id)}'"` : ""}>
      <div class="row" style="margin:0"><span class="t">${esc(d.model || d.serial)}</span><span class="sp" style="flex:1"></span><span class="pill ${k}">${esc(lab)}</span></div>
      <div class="hint">${connPill(d)}${esc(d.serial)} · ${esc(d.platform)}${d.size ? " · " + esc(d.size) : ""}${d.installed?.length ? " · 装了 " + esc(d.installed.join("/")) : d.app_id ? " · " + esc(d.app_id) : ""}</div>
      ${run ? `<div class="hint">正在测 <b>${esc(run.project)}</b>（${esc(run.agent?.name || "")}）→ 点击查看</div>` : d.owner ? `<div class="hint">占用：${esc(d.owner.project)} · pid ${esc(d.owner.pid)}</div>` : ""}
      ${sameAs(d)}${ls ? `<div class="row"><span class="hint">残留占用（${esc(ls.why_inactive)}）</span><button onclick="event.stopPropagation();releaseLease(${jsq(d.serial)})">释放</button></div>` : ""}</div>`;
  }).join("") : `<div class="empty">没有发现设备：检查 USB、手机上是否点了"允许 USB 调试"、adb 是否在 PATH 里。</div>`;
}
function connPill(d){ return d.conn === "lan" ? '<span class="pill ok" title="同一 WiFi 下 Unity 游戏内自动发现，免填 IP/端口直连">WiFi 直连</span> ' : d.conn === "wifi" ? '<span class="pill" title="同一 WiFi 下的无线 adb 连接">WiFi adb</span> ' : d.conn === "usb" ? '<span class="pill gray">USB</span> ' : ""; }
function sameAs(d){ return d.same_as?.length ? `<div class="hint">与 ${esc(d.same_as.join("、"))} 是同一台手机（占用共用）</div>` : ""; }

/* ---------- 同一 WiFi 的设备：配对 / 连接 / USB 转无线 / 重连 */
let WIFI = null, WFTAB = "pair";
function wifiPanelBody(){
  const r = WIFI; if(!r) return;
  const sv = r.saved || [], svc = r.services || [], usb = r.usb || [];
  const conn = svc.filter(x => x.kind === "connect"), pairing = svc.filter(x => x.kind === "pairing");
  const pairAddr = $("#wfPairAddr")?.value || (pairing[0]?.addr || ""), conAddr = $("#wfConAddr")?.value || "";
  const tabs = [["pair", "配对码配对"], ["direct", "直连 IP"], ["usb", `USB 转无线${usb.length ? ` (${usb.length})` : ""}`]];
  $("#drawerBody").innerHTML = `
    <div class="row" style="margin:0 0 10px"><span class="hint">手机运行着 Unity 开发包时，同一 WiFi 下会自动出现在监控室「设备池」（标「WiFi 直连」），无需配对或填 IP。</span>${helpBtn("纯 WiFi 直连可操控游戏内 UI、GM、探针、日志和游戏内截图；需要装包、拉起游戏或系统弹窗点击时，才需用下面的人工无线 adb 连接。")}</div>
    <div class="row" style="margin:0 0 6px"><b style="font-size:13px">记住的设备</b><span class="sp" style="flex:1"></span>${sv.length ? `<button onclick="wifiReconnect()">重连全部未连接</button>` : ""}</div>
    ${sv.length ? `<div class="list" style="margin-bottom:14px">${sv.map(v => `<div class="item" style="cursor:default"><div class="row" style="margin:0"><span class="t">${esc(v.model || v.key)}</span><span style="flex:1"></span><span class="pill ${v.online ? "ok" : "gray"}">${v.online ? "已连接" : "未连接"}</span></div>
      <div class="subid">${esc(v.addr)}${v.serial_no ? " · " + esc(v.serial_no) : ""} · 上次 ${esc(v.last_connected || "")}</div>
      <div class="row" style="margin:4px 0 0">${v.online ? `<button onclick="wifiDisconnect(${jsq(v.addr)})">断开</button>` : `<button class="primary" onclick="wifiConnect(${jsq(v.addr)})">重连</button>`}<button onclick="wifiForget(${jsq(v.key)})">忘记</button></div></div>`).join("")}</div>`
      : `<div class="hint" style="margin-bottom:14px">还没有连过无线设备。</div>`}

    <div class="row" style="margin:0 0 6px"><b style="font-size:13px">局域网发现</b><span class="hint">${r.mdns ? "（手机开「无线调试」自动出现）" : "（本机 mDNS 不可用，请用下方方式手动连接）"}</span><span class="sp" style="flex:1"></span><button onclick="wifiPanel(true)">重新查找</button></div>
    ${conn.length || pairing.length ? `<div class="list" style="margin-bottom:14px">${conn.map(x => `<div class="item" style="cursor:default"><div class="row" style="margin:0"><span class="t mono">${esc(x.serial_no || x.name)}</span><span style="flex:1"></span>${x.online ? '<span class="pill ok">已连接</span>' : `<button class="primary" onclick="wifiConnect(${jsq(x.addr)})">${x.known ? "连接" : "连接（需先配对）"}</button>`}</div><div class="subid">${esc(x.addr)}</div></div>`).join("")}
      ${pairing.map(x => `<div class="item" style="cursor:default"><div class="row" style="margin:0"><span class="t mono">${esc(x.serial_no || x.name)}</span><span class="pill warn">等待配对</span><span style="flex:1"></span><button onclick="WFTAB='pair';wifiPanelBody();$('#wfPairAddr').value=${jsq(x.addr)};$('#wfCode').focus()">填入配对</button></div><div class="subid">${esc(x.addr)}</div></div>`).join("")}</div>`
      : `<div class="hint" style="margin-bottom:14px">暂未发现，可在下方按场景添加设备：</div>`}

    <div class="subtabs" style="margin-top:8px">${tabs.map(([k, n]) => `<button class="${WFTAB === k ? "on" : ""}" onclick="WFTAB='${k}';wifiPanelBody()">${n}</button>`).join("")}</div>
    ${WFTAB === "pair" ? `<div class="subcard">
        <div class="hint" style="margin-bottom:8px">Android 11+ 首次连接：手机进「无线调试 → 使用配对码配对设备」（保持弹窗不关），填入以下两项：</div>
        <div class="row"><input type="text" id="wfPairAddr" class="grow mono" placeholder="配对地址 IP:端口，如 192.168.1.23:41234" value="${esc(pairAddr)}"><input type="text" id="wfCode" class="mono" style="width:110px" placeholder="6 位配对码" maxlength="6" inputmode="numeric"></div>
        <div class="row"><input type="text" id="wfConAddr2" class="grow mono" placeholder="连接地址（可空，自动从局域网发现匹配）"><button class="primary" onclick="wifiPair()">配对并连接</button></div>
      </div>` : WFTAB === "direct" ? `<div class="subcard">
        <div class="hint" style="margin-bottom:8px">已配对过的设备，或已开启 adb tcpip 5555 的设备：</div>
        <div class="row"><input type="text" id="wfConAddr" class="grow mono" placeholder="IP:端口，如 192.168.1.23:37123；只写 IP 默认 5555" value="${esc(conAddr)}"><button class="primary" onclick="wifiConnect($('#wfConAddr').value)">连接</button></div>
      </div>` : `<div class="subcard">
        <div class="hint" style="margin-bottom:8px">任何 Android 版本：先用 USB 连着点「转为无线」，连上后可拔线（重启手机后需重做一次）。</div>
        ${usb.length ? `<div class="list">${usb.map(d => `<div class="item" style="cursor:default"><div class="row" style="margin:0"><span class="t">${esc(d.model || d.serial)}</span><span class="subid">${esc(d.serial)}</span><span class="sp" style="flex:1"></span><button class="primary" onclick="wifiTcpip(${jsq(d.serial)}, this)">转为无线</button></div></div>`).join("")}</div>` : `<div class="hint">当前没有 USB 连着的设备。</div>`}
      </div>`}`;
}
async function wifiPanel(keep){
  DR.next = null;
  if(!keep) openDrawer("无线连接（同一 WiFi 下的手机）", `<div class="empty">正在查找局域网里的设备…</div>`);
  const r = await GET("/api/wifi"); if(!r.ok) return;
  WIFI = r;
  if(!keep && (r.usb || []).length && !(r.services || []).length && !(r.saved || []).length) WFTAB = "usb";
  wifiPanelBody();
}
async function wifiDone(msg){ toast(msg, "ok", 4000); await wifiPanel(true); if($("#devWall")) loadDeviceWall(); if($("#mDevs")) mDevices(); }
async function wifiConnect(addr){
  addr = (addr || "").trim(); if(!addr) return toast("填 IP:端口", "bad");
  toast("正在连接 " + esc(addr) + "…", "", 3000);
  const r = await POST("/api/wifi/connect", {addr}); if(!r.ok) return;
  await wifiDone(r.hint ? `已连上 ${esc(r.serial)}，${esc(r.hint)}` : `已连上 ${esc(r.model || r.serial)}`);
}
async function wifiPair(){
  const addr = $("#wfPairAddr").value.trim(), code = $("#wfCode").value.trim(), con = $("#wfConAddr2").value.trim();
  if(!addr || !/^\d{6}$/.test(code)) return toast("填配对地址和 6 位配对码", "bad");
  toast("正在配对…", "", 3000);
  const p = await POST("/api/wifi/pair", {addr, code}); if(!p.ok) return;
  let target = con;
  if(!target){   // 没填连接地址：配对后在局域网发现里找同一台手机的连接端口
    for(let i = 0; i < 4 && !target; i++){
      await new Promise(r => setTimeout(r, 1500));
      const r = await GET("/api/wifi"); if(!r.ok) break;
      const ip = addr.split(":")[0];
      const hit = (r.services || []).find(x => x.kind === "connect" && ((p.serial_no && x.serial_no === p.serial_no) || x.addr.split(":")[0] === ip));
      if(hit) target = hit.addr;
    }
  }
  if(!target){ toast("已配对。没找到连接端口：把手机「无线调试」页面上的 IP 地址和端口填进「直接连接」", "ok", 9000); return wifiPanel(true); }
  await wifiConnect(target);
}
async function wifiDisconnect(addr){
  let r = await fetch("/api/wifi/disconnect", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({addr})}).then(x => x.json());
  if(!r.ok && r.status === 409){ if(!(await uiConfirm(r.error, {title: "设备正在被占用", okText: "仍要断开", danger: true}))) return; r = await POST("/api/wifi/disconnect", {addr, force: true}); }
  else if(!r.ok) return toast(esc(r.error), "bad", 9000);
  if(r.ok) wifiDone("已断开 " + esc(addr));
}
async function wifiForget(key){ if(!(await uiConfirm("忘记这台设备？之后不再自动重连（不影响当前连接）。", {title: "忘记无线设备", okText: "忘记"}))) return; const r = await POST("/api/wifi/forget", {key}); if(r.ok) wifiDone("已忘记"); }
async function wifiReconnect(){
  toast("正在重连…", "", 3000);
  const r = await POST("/api/wifi/reconnect", {}); if(!r.ok) return;
  const ok = r.results.filter(x => x.ok).length, bad = r.results.filter(x => !x.ok);
  await wifiDone(r.results.length ? `重连成功 ${ok} 台` + (bad.length ? `，失败 ${bad.length} 台：${esc(bad.map(x => (x.model || x.key) + "：" + x.error).join("；"))}` : "") : "记住的设备都已连接");
}
async function wifiTcpip(serial, btn){
  btn.disabled = true; btn.textContent = "切换中…";
  const r = await POST("/api/wifi/tcpip", {serial}); btn.disabled = false; btn.textContent = "转为无线";
  if(r.ok) wifiDone(`已转为无线：${esc(r.serial)}，现在可以拔掉 USB`);
}

async function releaseLease(serial){
  if(!(await uiConfirm(`释放设备 ${serial} 的残留占用？\n只有占用进程已退出或已过期才能释放。`, {title: "释放设备占用", okText: "释放"}))) return;
  const r = await POST("/api/lease/release", {serial}); if(r.ok){ toast("已释放", "ok"); loadMonitor(); loadDeviceWall(); }
}

/* ======================================================== 会话回放 / 实时监看 */
const SV = {id: null, ev: [], flow: [], next: 0, fnext: 0, tab: "timeline", meta: null, results: [], images: [], headOpen: false};
async function showSession(id){
  Object.assign(SV, {id, ev: [], flow: [], next: 0, fnext: 0, meta: null, results: [], images: [], headOpen: false});
  $("#v-session").innerHTML = `<div class="empty">加载会话 ${esc(id)}…</div>`;
  await pollSession(true);
  TIMERS.sess = setInterval(() => { if(SV.meta?.state === "running" && document.visibilityState === "visible") pollSession(false); }, 2000);
}
async function pollSession(first){
  const r = await GET(`/api/session?id=${encodeURIComponent(SV.id)}&since=${SV.next}&flow_since=${SV.fnext}`);
  if(!r.ok){ $("#v-session").innerHTML = `<div class="empty">${esc(r.error || "找不到会话")}<br><a href="#monitor">返回监控室</a></div>`; return; }
  const grew = r.events.length || first || r.results.length !== SV.results.length;
  SV.ev.push(...r.events); SV.flow.push(...r.flow); SV.next = r.events_next; SV.fnext = r.flow_next;
  SV.meta = r.meta; SV.results = r.results; SV.images = r.images;
  if(first && r.meta.shared) SV.tab = "results";   // 同事的会话没有时间线
  if(first) renderSessionShell();
  renderSessionHead();
  if(grew) renderSessionTab();
}
function renderSessionShell(){
  $("#v-session").innerHTML = `
    <div class="row" style="margin:0 0 10px"><a href="#monitor">← 监控室</a><span class="sp" style="flex:1"></span>
      <span class="hint" id="svFiles"></span></div>
    <div class="card" id="svHead" style="margin-bottom:12px"></div>
    <div class="grid" style="grid-template-columns:minmax(0,1fr) 360px;align-items:start">
      <div class="card" style="min-width:0"><div class="subtabs" id="svTabs"></div><div id="svBody" style="overflow-x:auto"></div></div>
      <div class="grid">
        <div class="card"><h2>最新画面<span class="sp"></span><span class="hint" id="svShotT"></span></h2><div id="svShot"></div></div>
        <div class="card"><h2>测试结论</h2><div id="svRes"></div></div>
      </div>
    </div>`;
}
function renderSessionHead(){
  const m = SV.meta; const [lab, k] = STATE[m.state] || [m.state, "gray"];
  const end = m.state === "closed" ? (m.closed_at || m.last_activity) : Date.now() / 1000;
  const av = m.app_version || {};
  const close = m.close;
  const back = (m.jobs || []).map(j => `<a href="#job/${encodeURIComponent(j.id)}">测试任务：${esc(j.title)}</a>`).join(" · ");
  const hasWarn = m.state === "interrupted" || (close?.failed || []).length || (close?.irreversible || []).length;
  $("#svHead").innerHTML = `${m.shared ? `<div class="hint" style="margin:0 0 8px">${esc(m.tester || "同事")} 在 ${esc(m.machine || "别的机器")} 上测的，从数据仓库同步过来：只有结论和问题截图，没有操作时间线。</div>` : ""}${back ? `<div class="row" style="margin:0 0 6px">${back}</div>` : ""}
    <div class="row" style="margin:0;gap:10px">
      <span class="pill ${k}">${m.state === "running" ? '<span class="dot live" style="background:var(--ok)"></span>' : ""}${lab}</span>
      <b style="font-size:15.5px">${esc(m.project)} · ${esc(m.model || m.serial || "")}</b>
      ${m.test_account ? '<span class="pill warn">测试账号（可写）</span>' : '<span class="pill gray">只读会话</span>'}
      <span class="hint">执行者 ${esc(m.agent?.name || "-")}</span>
      ${av.name ? `<span class="hint">包 ${esc(av.name)}${av.code ? " (" + esc(av.code) + ")" : ""}</span>` : ""}
      <span class="hint">${m.started ? (m.state === "closed" ? "耗时 " : "已进行 ") + fmtDur(end - m.started) : ""}</span>
      <span class="sp" style="flex:1"></span>
      <button class="link" onclick="SV.headOpen=!SV.headOpen;renderSessionHead()">${SV.headOpen ? "收起环境详情 ▴" : "环境与撤销详情 ▾"}</button>
    </div>
    ${m.state === "interrupted" ? `<div class="toast bad" style="margin-top:10px;box-shadow:none">客户端进程已退出，但会话没有正常结束：冻结、隐藏、时间偏移等改动可能没有撤销，请人工核对设备状态。</div>` : ""}
    ${(close?.failed || []).length ? `<div class="toast bad" style="margin-top:8px;box-shadow:none">撤销失败：${esc(close.failed.join("；"))}</div>` : ""}
    ${(close?.irreversible || []).length ? `<div class="toast bad" style="margin-top:8px;box-shadow:none">撤销不了的写操作：${esc(close.irreversible.join("；"))}</div>` : ""}
    ${SV.headOpen ? `<div class="subcard" style="margin-top:10px"><div class="kv" style="grid-template-columns:max-content 1fr max-content 1fr max-content 1fr">
      <div>会话 ID</div><div class="mono">${esc(m.session_id)}</div>
      <div>桥 / 适配器</div><div>${esc(m.bridge || "-")} · ${esc(m.adapter || "")}</div>
      <div>设备</div><div>${esc(m.serial || "")} · ${esc(m.platform || "")} · ${esc(m.screen || "")}</div>
      <div>开始时间</div><div>${fmtT(m.started)}</div>
      <div>${m.state === "closed" ? "结束时间" : "最后活动"}</div><div>${fmtT(m.state === "closed" ? m.closed_at : m.last_activity)}</div>
      <div>执行者版本</div><div>${esc(m.agent?.name || "-")} ${esc(m.agent?.version || "")}</div>
      ${close ? `<div>已自动撤销</div><div style="grid-column:2/-1">${esc((close.restored || []).join("、") || "无")}</div>`
        : (m.pending_undo || []).length ? `<div>关会话将撤销</div><div style="grid-column:2/-1">${esc(m.pending_undo.join("、"))}</div>` : ""}
    </div></div>` : ""}`;
  $("#svFiles").textContent = "产物目录：" + (m.dir || "");
  const last = SV.images[SV.images.length - 1];
  $("#svShot").innerHTML = last ? `<div style="display:flex;justify-content:center;background:#0c0d10;border-radius:6px"><img src="${fileUrl(last)}" style="max-width:100%;max-height:min(52vh,520px);object-fit:contain;cursor:zoom-in;display:block" onclick="lightbox(this.src, ${jsq(base(last))})"></div>` : `<div class="empty">还没有截图</div>`;
  $("#svShotT").textContent = last ? base(last) : "";
  const latest = latestResults(SV.results); const counts = {}; latest.forEach(x => counts[x.verdict] = (counts[x.verdict] || 0) + 1);
  $("#svRes").innerHTML = latest.length ? `${stackBar(counts, latest.length, 12)}<div class="legend" style="margin:6px 0 8px">${VORDER.filter(v => counts[v]).map(v => `<span><b style="background:${vcol(v)}"></b>${VERD[v][0]} ${counts[v]}</span>`).join("")}${(n => n ? `<span class="pill warn" style="font-size:11px" title="这些用例只测了一部分，没测到的要补测">待补测 ${n}</span>` : "")(latest.filter(x => x.uncovered).length)}</div>
    ${latest.slice(0, 8).map(x => `<div class="row" style="cursor:pointer" onclick="SV.tab='results';renderSessionTab()">${vpill(x.verdict)}<span style="flex:1">${esc(x.title)}${x.uncovered ? ' <span class="pill warn" style="font-size:10.5px">待补测</span>' : ""}</span></div>`).join("")}
    <div class="row"><a href="#ledger" onclick="LG.f={session:${jsq(m.session_id)}}">在测试台账中查看 →</a></div>`
    : `<div class="hint">AI 还没有用 qa_record 记录结论。</div>`;
}
// 桥命令流水单元格：自动换行不出界；超过 300 字符先显示开头，点「展开全部」看完整内容
function flowCell(v, tag){
  const t = String(v ?? "");
  return t.length <= 300 ? esc(t) : `<details data-fi="${esc(tag)}"><summary style="cursor:pointer;list-style:none">${esc(t.slice(0, 300))}… <a>展开全部（${t.length} 字符）</a></summary>${esc(t)}</details>`;
}
// 用例只测了一部分：qa_record 的 uncovered 写了没测到的内容
const manualPill = list => (list || []).length ? ` <span class="pill gray" style="font-size:11px;white-space:normal;border-radius:8px;max-width:100%" title="这条用例需要当前没有的测试能力，开测前就转人工，AI 不执行；补上能力（项目配置 capabilities）后可以自动测">转人工：${esc(list.join("、"))}</span>` : "";
const uncoveredHtml = r => r.uncovered ? `<div class="wrapcell" style="margin-top:4px"><span class="pill warn" style="font-size:11px" title="这条结论只代表测到的部分；没测到的部分自动化工具和桥做不到，要人工补测">待补测</span> <span class="hint">${esc(r.uncovered)}${(r.uncovered_needs || []).length ? `（缺：${esc(r.uncovered_needs.join("、"))}）` : ""}</span></div>` : "";
function latestResults(rows){ const m = new Map(); rows.forEach(r => m.set(r.id || r.title, r)); return [...m.values()].reverse(); }
function renderSessionTab(){
  const tabs = [["timeline", `操作时间线（${SV.ev.length}）`], ["results", `测试结论（${latestResults(SV.results).length}）`], ["shots", `截图（${SV.images.length}）`], ["flow", `桥命令流水（${SV.flow.length}）`]];
  $("#svTabs").innerHTML = tabs.map(([k, n]) => `<button class="${k === SV.tab ? "on" : ""}" onclick="SV.tab='${k}';renderSessionTab()">${n}</button>`).join("");
  const b = $("#svBody");
  if(SV.tab === "timeline"){
    const open = new Set($$(".ev.open", b).map(e => e.dataset.i));
    b.innerHTML = SV.ev.length ? `<div class="hint" style="margin-bottom:6px">新的在上；点一行看完整参数和返回。${SV.meta.state === "running" ? "正在实时刷新。" : ""}</div><div class="tl">${SV.ev.map((e, i) => [e, i]).reverse().map(([e, i]) => evRow(e, i, open.has(String(i)))).join("")}</div>`
      : `<div class="empty">${SV.meta.legacy ? "这是旧版本留下的会话，没有工具级记录；看「桥命令流水」。" : "还没有操作"}</div>`;
  } else if(SV.tab === "results"){
    const rs = latestResults(SV.results);
    b.innerHTML = rs.length ? `<table style="table-layout:fixed"><colgroup><col style="width:84px"><col style="width:22%"><col><col><col style="width:13%"><col style="width:76px"></colgroup><tr><th>结论</th><th>测试点</th><th>期望</th><th>实际</th><th>依据</th><th>证据</th></tr>${rs.map(x => `<tr>
      <td>${vpill(x.verdict)}</td><td style="overflow-wrap:anywhere"><b>${esc(x.title)}</b><div class="subid">${esc(x.id)}${x.feature ? " · " + esc(x.feature) : ""}</div>${x.note ? `<div class="hint">${esc(x.note)}</div>` : ""}</td>
      <td style="overflow-wrap:anywhere">${esc(x.expected || "")}</td><td style="overflow-wrap:anywhere">${esc(x.actual || "")}${uncoveredHtml(x)}</td><td class="hint wrapcell">${esc(x.basis || "")}</td><td>${evidenceHtml(x.evidence)}</td></tr>`).join("")}</table>`
      : `<div class="empty">还没有测试结论。AI 每测完一个点调用 qa_record，就会出现在这里和测试台账里。</div>`;
  } else if(SV.tab === "shots"){
    b.innerHTML = SV.images.length ? `<div class="shots">${SV.images.slice().reverse().map(p => `<figure onclick="lightbox(${jsq(fileUrl(p))}, ${jsq(base(p))})"><img loading="lazy" src="${fileUrl(p)}"><figcaption>${esc(base(p))}</figcaption></figure>`).join("")}</div>` : `<div class="empty">没有截图</div>`;
  } else {
    const openFi = new Set($$("details[data-fi][open]", b).map(d => d.dataset.fi));
    const list = SV.flow.map((f, i) => [f, i]).reverse();
    b.innerHTML = SV.flow.length ? `<table style="table-layout:fixed"><colgroup><col style="width:76px"><col style="width:120px"><col style="width:32%"><col></colgroup><tr><th>时间</th><th>桥命令</th><th>参数</th><th>结果</th></tr>${list.map(([f, i]) => `<tr><td class="mono">${fmtHM(f.t)}</td><td>${f.ok ? "" : '<span class="pill bad">失败</span> '}${esc(f.cmd)}</td><td class="mono hint wrapcell">${flowCell(typeof f.args === "string" ? f.args : JSON.stringify(f.args), "a" + i)}</td><td class="mono hint wrapcell">${flowCell(f.ok ? (typeof f.result === "string" ? f.result : JSON.stringify(f.result)) : f.error, "r" + i)}</td></tr>`).join("")}</table>` : `<div class="empty">没有桥命令</div>`;
    openFi.forEach(k => { const d = b.querySelector(`details[data-fi="${CSS.escape(k)}"]`); if(d) d.open = true; });
  }
}
function evidenceHtml(list){
  return (list || []).map(p => /\.(png|jpe?g)$/i.test(p) ? `<img src="${fileUrl(p)}" style="height:56px;border-radius:4px;border:1px solid var(--line);cursor:zoom-in;margin:2px" onclick="event.stopPropagation();lightbox(this.src, ${jsq(base(p))})">` : `<div class="hint mono">${esc(p)}</div>`).join("");
}
function briefArgs(a){
  if(!a || typeof a !== "object") return "";
  return Object.entries(a).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join("  ").slice(0, 300);
}
function evRow(e, i, open){
  const err = e.error && typeof e.error === "object" ? e.error : null;
  return `<div class="ev ${open ? "open" : ""}" data-i="${i ?? ""}" onclick="if(!event.target.closest('.det'))this.classList.toggle('open')">
    <div class="tm">${fmtHM(e.t)}</div>
    <div><div class="ti">${esc(e.title || e.tool)} <span class="hint mono">${esc(e.tool)}</span></div><div class="ar">${esc(briefArgs(e.args))}</div>
      ${!e.ok && err ? `<div style="color:var(--bad);font-size:12px">${esc(err.code)}：${esc(err.error)}</div>` : ""}
      ${e.image ? `<img class="th" loading="lazy" src="${fileUrl(e.image)}" onclick="event.stopPropagation();lightbox(this.src, ${jsq(base(e.image))})">` : ""}</div>
    <div class="rt">${e.ok ? '<span class="pill ok">成功</span>' : '<span class="pill bad">失败</span>'}<span class="hint">${e.dur_ms != null ? (e.dur_ms >= 1000 ? (e.dur_ms / 1000).toFixed(1) + " 秒" : e.dur_ms + " ms") : ""}</span></div>
    <div class="det"><div class="out" style="max-height:420px"><pre>${esc(J({参数: e.args, ...(e.ok ? {返回: e.result} : {错误: e.error})}))}</pre></div></div></div>`;
}

/* ======================================================== 测试台账 */
const LG = {f: {}, dim: "project", data: null, rtab: "dist"};
const PROBLEM = ["fail", "mismatch", "blocked"];
function showLedger(){
  const el = $("#v-ledger");
  el.innerHTML = `
    <div class="page-head">
      <h1>测试台账</h1>
      <span class="hint" id="lgScope"></span>
      <span class="sp"></span>
      <span id="lgData"></span>
      <a id="lgCsv" class="pill" href="#" download>导出 CSV</a>
    </div>
    <div class="card" style="margin-bottom:14px;padding:12px 16px">
      <div class="row" style="margin:0">
        <select id="lgProject"><option value="">全部项目</option></select>
        <select id="lgFeature"><option value="">全部功能</option></select>
        <select id="lgVerdict"><option value="">全部结论</option><option value="fail,mismatch,blocked">有问题（失败 / 不一致 / 受阻）</option><option value="fail,mismatch,blocked,skip">没闭环（有问题 + AI 没测）</option>${VORDER.map(v => `<option value="${v}">${VERD[v][0]}</option>`).join("")}</select>
        <select id="lgIssue"><option value="">全部处理状态</option>${Object.entries(ISSUE).map(([k, [t]]) => `<option value="${k}">${t}</option>`).join("")}</select>
        <select id="lgVersion"><option value="">全部包版本</option></select>
        <select id="lgTester" title="测试人"><option value="">全部测试人</option></select>
        <input type="text" id="lgModel" placeholder="机型" style="width:100px">
        <input type="date" id="lgSince" title="开始日期"><input type="date" id="lgUntil" title="结束日期">
        <input type="text" id="lgText" class="grow" placeholder="搜索标题、期望、实际、备注、Jira（回车搜索）">
        <button onclick="LG.f={};ledgerFill();loadLedger()">重置</button>
      </div>
    </div>
    <div id="lgLive"></div>
    <div class="kpis" id="lgKpis"></div>
    <div class="grid" style="grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);margin-bottom:14px">
      <div class="card"><h2>每日测试趋势<span class="sp"></span>${legendHtml()}</h2><div class="chart" id="lgTrend"></div></div>
      <div class="card">
        <div class="subtabs" style="margin-bottom:10px">
          <button class="${LG.rtab === "dist" ? "on" : ""}" onclick="LG.rtab='dist';renderLedgerRight()">结论分布</button>
          <button class="${LG.rtab === "issues" ? "on" : ""}" onclick="LG.rtab='issues';renderLedgerRight()">问题进度</button>
          <button class="${LG.rtab === "groups" ? "on" : ""}" onclick="LG.rtab='groups';renderLedgerRight()">分类对比</button>
        </div>
        <div id="lgRightBody"></div>
      </div>
    </div>
    <div class="card"><h2>台账明细<span class="hint" id="lgCount"></span></h2><div id="lgTable" style="overflow:auto"></div></div>`;
  $$("#v-ledger select, #v-ledger input[type=date]").forEach(x => x.addEventListener("change", ledgerApply));
  $("#lgText").addEventListener("keydown", e => { if(e.key === "Enter") ledgerApply(); });
  $("#lgModel").addEventListener("keydown", e => { if(e.key === "Enter") ledgerApply(); });
  loadLedger(); ledgerSync();
}
async function ledgerSync(){
  const r = await GET("/api/data", {quiet: true}), el = $("#lgData"); if(!el) return;
  el.innerHTML = r.ok && r.configured ? `<a href="#settings/data" title="${esc(r.last_error || (r.last_ok ? "上次同步 " + fmtT(r.last_ok) : ""))}">${dataPill(r)}</a>${r.ready ? ` <button class="link" id="lgSync" onclick="dataSync()">立即同步</button>` : ""}` : "";
}
sideSyncInit(); setInterval(() => { if(document.visibilityState === "visible") sideSyncInit(); }, 60000);
// 台账页顶部：AI 正在执行的任务 / 会话、最近操作和最近记结论的时间（结论记下之前台账不会有新行，免得以为没刷新）
const hm = t => t ? new Date(t * 1000).toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit", second: "2-digit"}) : "—";
function renderLedgerLive(){
  const el = $("#lgLive"); if(!el) return;
  const f = LG.f, m = MONDATA;
  const ss = (m?.sessions || []).filter(s => s.state === "running" && (!f.project || s.project === f.project) && (!f.session || s.session_id === f.session));
  const js = (m?.jobs || []).filter(j => j.status === "running" && (!f.project || j.project === f.project) && (!f.job || j.id === f.job));
  if(!ss.length && !js.length){ el.innerHTML = ""; return; }
  const sess = ss.map(s => `<a href="#session/${encodeURIComponent(s.session_id)}">${esc(s.session_id)}</a>（${esc(s.project)}${s.serial ? " · " + esc(s.serial) : ""}）最近操作 ${s.last_op ? `${hm(s.last_op)}（${ago(s.last_op)}）` : "—"}，最近记结论 ${s.last_record ? `${hm(s.last_record)}（${ago(s.last_record)}）` : "还没记"}`);
  const jobs = js.map(j => `<a href="#job/${encodeURIComponent(j.id)}">${esc(j.title)}</a> 进度 ${j.progress?.done || 0} / ${j.progress?.total || 0}`);
  el.innerHTML = `<div class="card" style="margin-bottom:12px;padding:8px 12px;border-left:3px solid var(--ok)" title="AI 每测完一批用例用 qa_record 记结论，记下后台账约 4 秒内自动刷新；两次记录之间不会有新行，执行过程看会话回放">
    ${[...jobs.map(x => `任务 ${x}`), ...sess.map(x => `会话 ${x}`)].map((x, i) => `<div class="row" style="margin:${i ? 4 : 0}px 0 0"><span class="dot live" style="background:var(--ok)"></span>${i ? "" : "<b>AI 正在执行</b>"}<span>${x}</span></div>`).join("")}</div>`;
}
function ledgerFill(){
  const f = LG.f;
  $("#lgProject").value = f.project || ""; $("#lgFeature").value = f.feature || ""; $("#lgVerdict").value = f.verdict || "";
  $("#lgIssue").value = f.issue || ""; $("#lgVersion").value = f.version || ""; $("#lgTester").value = f.tester || ""; $("#lgModel").value = f.model || "";
  $("#lgSince").value = f.since || ""; $("#lgUntil").value = f.until || ""; $("#lgText").value = f.text || "";
}
function ledgerApply(){
  const keep = Object.fromEntries(["session", "job", "test_version"].filter(k => LG.f[k]).map(k => [k, LG.f[k]]));
  LG.f = {...keep, project: $("#lgProject").value, feature: $("#lgFeature").value, verdict: $("#lgVerdict").value, issue: $("#lgIssue").value,
          version: $("#lgVersion").value, tester: $("#lgTester").value, model: $("#lgModel").value.trim(), since: $("#lgSince").value, until: $("#lgUntil").value, text: $("#lgText").value.trim()};
  loadLedger();
}
const lgQuery = () => new URLSearchParams(Object.entries(LG.f).filter(([, v]) => v)).toString();
function lgRemoveFilter(k){
  delete LG.f[k]; ledgerFill(); loadLedger();
}
async function loadLedger(){
  const q = lgQuery();
  const r = await GET("/api/ledger?" + q); if(!r.ok) return; LG.data = r; LG.sig = MONDATA?.stats?.ledger_sig;
  const fill = (id, items, all) => { const el = $(id), keep = el.value; el.innerHTML = `<option value="">${all}</option>` + items.map(x => `<option>${esc(x)}</option>`).join(""); el.value = keep; };
  fill("#lgProject", r.facets.project, "全部项目"); fill("#lgFeature", r.facets.feature, "全部功能"); fill("#lgVersion", r.facets.version, "全部包版本"); fill("#lgTester", r.facets.tester, "全部测试人");
  ledgerFill();
  $("#lgCsv").href = "/api/ledger.csv?" + q;
  const chips = Object.entries(LG.f).filter(([, v]) => v);
  const fNames = {project:"项目",feature:"功能",verdict:"结论",issue:"处理状态",version:"包版本",model:"机型",since:"从",until:"到",text:"搜索",session:"会话",job:"测试任务",test_version:"测试版本",tester:"测试人"};
  $("#lgScope").innerHTML = (chips.length ? chips.map(([k, v]) => `<span class="chip-x">${esc(fNames[k] || k)}：${esc(k === "verdict" ? v.split(",").map(x => VERD[x]?.[0] || x).join("/") : k === "issue" ? (ISSUE[v]?.[0] || v) : v)}<button type="button" title="移除此筛选" onclick="lgRemoveFilter(${jsq(k)})">×</button></span>`).join(" ") + " · " : "") + `共 ${r.total} 条，筛出 ${r.count} 条`;
  renderLedgerStats(); renderLedgerTable(); renderLedgerLive();
}
function renderLedgerStats(){
  const st = LG.data.stats, o = st.overall, c = o.counts;
  const probs = PROBLEM.reduce((s, v) => s + (c[v] || 0), 0);
  $("#lgKpis").innerHTML = [
    ["测试点记录", o.total, "同会话同测试点取最后一次"],
    ["通过率", pct(o.pass_rate), `通过 ${c.pass || 0} / 有判定 ${o.judged}`, o.pass_rate != null && o.pass_rate < 0.9 ? "var(--v-fail)" : ""],
    ["有问题", probs, `失败 ${c.fail || 0} · 不一致 ${c.mismatch || 0} · 受阻 ${c.blocked || 0}`, probs ? "var(--v-fail)" : ""],
    ["待处理问题", o.open_issues, "还没提单 / 定性", o.open_issues ? "var(--warn)" : ""],
  ].map(([l, v, s, col]) => `<div class="kpi"><div class="l">${l}</div><div class="v" style="${col ? "color:" + col : ""}">${v}</div><div class="s">${s}</div></div>`).join("");
  renderLedgerRight();
  drawTrend(st.days);
}
function renderLedgerRight(){
  if(!LG.data) return;
  const st = LG.data.stats, o = st.overall, c = o.counts, body = $("#lgRightBody"); if(!body) return;
  $$("#v-ledger .subtabs button").forEach((b, i) => b.classList.toggle("on", ["dist","issues","groups"][i] === LG.rtab));
  if(LG.rtab === "dist"){
    body.innerHTML = o.total ? `${stackBar(c, o.total, 14)}<div class="list" style="margin-top:12px">${VORDER.filter(v => c[v]).map(v => `
      <div class="row" style="margin:0;cursor:pointer" onclick="LG.f.verdict='${v}';ledgerFill();ledgerApply()"><span style="width:86px">${vpill(v)}</span>
        <span style="flex:1"><span style="display:block;height:8px;border-radius:999px;background:${vcol(v)};width:${c[v] / o.total * 100}%"></span></span>
        <b style="width:44px;text-align:right">${c[v]}</b><span class="hint" style="width:50px;text-align:right">${(c[v] / o.total * 100).toFixed(1)}%</span></div>`).join("")}</div>` : `<div class="empty">没有数据</div>`;
  } else if(LG.rtab === "issues"){
    const iss = st.issues, itot = Object.values(iss).reduce((a, b) => a + b, 0);
    body.innerHTML = itot ? `<div class="list">${Object.keys(ISSUE).filter(k => iss[k]).map(k => `<div class="row" style="margin:0;cursor:pointer" onclick="LG.f.issue='${k}';ledgerFill();ledgerApply()">
        <span style="width:110px">${ipill(k)}</span><span style="flex:1"><span style="display:block;height:8px;border-radius:999px;background:var(--muted);opacity:.55;width:${iss[k] / itot * 100}%"></span></span><b style="width:40px;text-align:right">${iss[k]}</b></div>`).join("")}</div>`
      : `<div class="empty">没有需要处理的问题</div>`;
  } else {
    const DIMS = {project:"项目", feature:"功能", app_version:"包版本", model:"机型", agent:"执行者", tester:"测试人"};
    const g = st.dims[LG.dim], items = g?.items || [], max = Math.max(1, ...items.map(x => x.total));
    const fkey = {project:"project", feature:"feature", app_version:"version", model:"model", tester:"tester"}[LG.dim];
    body.innerHTML = `<div class="row" style="margin:0 0 8px"><span class="seg">${Object.entries(DIMS).map(([k, t]) => `<button class="${k === LG.dim ? "on" : ""}" onclick="LG.dim='${k}';renderLedgerRight()">${t}</button>`).join("")}</span><span class="hint">点击行筛选</span></div>
      <div class="hbars" style="max-height:190px;overflow:auto">${items.length ? items.map((x, i) => `<div class="hb" data-i="${i}" ${fkey && x.key !== "（未填）" ? `onclick="LG.f.${fkey}=${jsq(x.key)};ledgerFill();ledgerApply()"` : ""}>
        <span class="n" title="${esc(x.key)}">${esc(x.key)}</span>
        <span class="bar" style="width:${x.total / max * 100}%">${VORDER.filter(v => x.counts[v]).map(v => `<span style="flex:${x.counts[v]};background:${vcol(v)}"></span>`).join("")}</span>
        <span class="m">${x.total} · ${pct(x.pass_rate)}${x.problems ? ` · <b style="color:var(--v-fail)">${x.problems}</b>` : ""}</span></div>`).join("") : `<div class="empty">没有数据</div>`}</div>`;
    $$("#lgRightBody .hb").forEach(el => { const x = items[+el.dataset.i];
      el.addEventListener("mousemove", e => tipShow(e, verdictTip(x.key, x.counts, `<div class="hint" style="margin-top:4px">通过率 ${pct(x.pass_rate)} · 待处理 ${x.open_issues}</div>`)));
      el.addEventListener("mouseleave", tipHide); });
  }
}
function drawTrend(days){
  const el = $("#lgTrend");
  if(!days.length){ el.innerHTML = `<div class="empty">没有数据</div>`; return; }
  const W = Math.max(320, el.clientWidth || 600), H = 200, L = 34, B = 24, T = 8, plotW = W - L - 6, plotH = H - B - T;
  const max = Math.max(...days.map(d => d.total));
  const step = Math.max(1, Math.ceil(max / 4)), top = step * Math.ceil(max / step) || 1;
  const bw = Math.min(36, plotW / days.length * 0.62), gap = plotW / days.length;
  let svg = `<svg viewBox="0 0 ${W} ${H}" height="${H}"><g class="grid">`;
  for(let y = 0; y <= top; y += step){ const yy = T + plotH - y / top * plotH; svg += `<line x1="${L}" x2="${W - 6}" y1="${yy}" y2="${yy}"/><text x="${L - 6}" y="${yy + 4}" text-anchor="end">${y}</text>`; }
  svg += `</g>`;
  days.forEach((d, i) => {
    const cx = L + gap * i + gap / 2; let y = T + plotH;
    VORDER.filter(v => d.counts[v]).forEach((v, j, arr) => {
      const h = d.counts[v] / top * plotH; const hh = Math.max(1, h - (j < arr.length - 1 ? 2 : 0));
      y -= h; svg += `<rect x="${cx - bw / 2}" y="${y + (h - hh)}" width="${bw}" height="${hh}" rx="2" fill="${vcol(v)}"/>`;
    });
    if(days.length <= 16 || i % Math.ceil(days.length / 10) === 0) svg += `<text x="${cx}" y="${H - 6}" text-anchor="middle">${d.day.slice(5)}</text>`;
    svg += `<rect class="hit" data-i="${i}" x="${L + gap * i}" y="${T}" width="${gap}" height="${plotH}" fill="transparent"/>`;
  });
  el.innerHTML = svg + `</svg>`;
  $$("#lgTrend .hit").forEach(r => { const d = days[+r.dataset.i];
    r.addEventListener("mousemove", e => tipShow(e, verdictTip(d.day, d.counts, `<div class="hint" style="margin-top:4px">共 ${d.total} 个 · 通过率 ${pct(d.pass_rate)}</div>`)));
    r.addEventListener("mouseleave", tipHide);
    r.addEventListener("click", () => { LG.f.since = d.day; LG.f.until = d.day; ledgerFill(); ledgerApply(); }); r.style.cursor = "pointer"; });
}
function renderLedgerTable(){
  const rows = LG.data.rows;
  $("#lgCount").textContent = `（${LG.data.count} 条${LG.data.count > rows.length ? "，显示前 " + rows.length + " 条" : ""}）`;
  $("#lgTable").innerHTML = rows.length ? `<table><tr><th>时间</th><th>项目 / 功能</th><th>测试点</th><th>结论</th><th>期望 → 实际</th><th>包版本</th><th>机型</th><th>处理</th><th>历次</th></tr>${rows.map((r, i) => `
    <tr class="click" onclick="ledgerDetail(${i})"><td class="hint" style="white-space:nowrap">${fmtT(r.t)}</td>
      <td>${esc(r.project)}<div class="hint">${esc(r.feature || "")}</div></td>
      <td><b>${esc(r.title)}</b><div class="subid">${esc(r.id)}</div></td><td>${vpill(r.verdict)}</td>
      <td style="max-width:300px">${r.expected ? `<div class="hint">期望 ${esc(String(r.expected).slice(0, 80))}</div>` : ""}${r.actual ? `<div style="${PROBLEM.includes(r.verdict) ? "font-weight:500" : ""}">实际 ${esc(String(r.actual).slice(0, 80))}</div>` : ""}${r.uncovered ? `<span class="pill warn" style="font-size:11px" title="${esc(r.uncovered)}">待补测</span>` : ""}</td>
      <td>${esc(r.app_version || "")}<div class="subid">${esc(r.app_code || "")}</div></td><td>${esc(r.model || r.serial || "")}${r.shared ? `<div class="hint">${esc(r.tester || r.machine || "")}</div>` : ""}</td>
      <td>${r.issue ? ipill(r.issue.status) : ""}${rolePill(r)}${r.issue?.jira ? `<div class="hint">${jiraA(r.issue.jira)}${r.issue.jira_status ? " · " + esc(r.issue.jira_status) : ""}</div>` : ""}</td>
      <td>${historyDots(r.history)}</td></tr>`).join("")}</table>`
    : `<div class="empty">${LG.data.total ? "没有符合条件的记录" : "台账还是空的：AI 在测试中每个测试点调用 qa_record 记下结论后，会自动汇总到这里。"}</div>`;
}
// 问题归属岗位：QA 改过的为准，否则用 AI 判定的
function rolePill(r){
  const role = r.issue?.role || r.owner_role; if(!role || !r.issue) return "";
  return ` <span class="pill gray" title="${esc(r.issue?.role ? "QA 指定" : "AI 判定：" + (r.owner_reason || ""))}">${esc(ROLE[role] || role)}</span>`;
}
function historyDots(h){
  if(!h || h.length < 2) return "";
  return `<span style="display:inline-flex;gap:2px" title="同一测试点最近 ${h.length} 次（新的在左）">${h.slice(0, 10).map(x => `<span class="dot" style="background:${vcol(x.verdict)}"></span>`).join("")}</span>`;
}
function ledgerDetail(i, rows, drawerOpts){
  if(!drawerOpts?.push) DR.next = {fn: "ledgerDetail", args: [i], vt: !!rows};
  const r = (rows || LG.data.rows)[i], it = r.issue || {};
  const field = (k, v) => v ? `<div>${k}</div><div>${esc(v)}</div>` : "";
  openDrawer(`台账 · ${r.title}`, `
    <div class="row" style="margin:0 0 10px">${vpill(r.verdict)}${r.issue ? ipill(it.status) : ""}<span class="subid">${esc(r.uid)}</span></div>
    <div class="kv">${field("项目", r.project)}${field("功能", r.feature)}${field("测试点", r.id)}${field("时间", fmtT(r.t))}
      ${field("期望", r.expected)}${field("实际", r.actual)}${field("待补测", r.uncovered)}${field("依据", r.basis)}${field("备注", r.note)}
      ${field("包版本", [r.app_version, r.app_code].filter(Boolean).join(" / "))}${field("机型", [r.model, r.serial, r.platform].filter(Boolean).join(" · "))}
      ${field("执行者", r.agent)}${field("测试人", [r.tester, r.machine].filter(Boolean).join(" · "))}${field("测试版本", r.test_version)}${r.job_id ? `<div>测试任务</div><div><a href="#job/${encodeURIComponent(r.job_id)}">${esc(r.job_id)}</a></div>` : ""}${r.revisions > 1 ? field("本会话记录次数", r.revisions + " 次（取最后一次）") : ""}
      <div>会话</div><div><a href="#session/${encodeURIComponent(r.session_id)}">${esc(r.session_id)} → 回放</a></div></div>
    ${(r.steps || []).length ? `<h3 style="font-size:13px;margin:14px 0 4px">复现步骤</h3><ol style="margin:0;padding-left:20px">${r.steps.map(s => `<li>${esc(s)}</li>`).join("")}</ol>` : ""}
    ${(r.evidence || []).length ? `<h3 style="font-size:13px;margin:14px 0 4px">证据</h3>${evidenceHtml(r.evidence)}` : ""}
    ${(r.history || []).length > 1 ? `<h3 style="font-size:13px;margin:14px 0 4px">同一测试点的历次结论</h3><table><tr><th>时间</th><th>结论</th><th>包版本</th><th>会话</th></tr>${r.history.map(h => `<tr><td>${fmtT(h.t)}</td><td>${vpill(h.verdict)}</td><td>${esc(h.app_version || "")}</td><td><a href="#session/${encodeURIComponent(h.session_id)}">${esc(h.session_id)}</a></td></tr>`).join("")}</table>` : ""}
    <h3 style="font-size:13px;margin:16px 0 6px">问题处理</h3>
    ${r.issue && !it.jira ? `<div class="row" style="margin:0 0 8px"><button class="primary" onclick="ledgerGoJira(${jsq(r.uid)})">一键提 Jira</button><span class="hint">按问题归属岗位指派，自动带复现步骤、期望 / 实际、设备和截图</span></div>` : ""}
    ${it.jira ? `<div class="hint" style="margin:0 0 8px">Jira <b>${jiraA(it.jira)}</b>${it.jira_status ? " · " + esc(it.jira_status) : ""}${(it.fix_versions || []).length ? " · 修复版本 " + esc(it.fix_versions.join("、")) : ""}${it.assignee ? " · 指派 " + esc(it.assignee) : ""}</div>` : ""}
    ${(it.regress || []).length ? `<table style="margin-bottom:8px"><tr><th>回归</th><th>结论</th><th>包版本</th><th>对 Jira 的操作</th></tr>${it.regress.slice().reverse().map(g => `<tr><td>${fmtT(g.t)}<div class="hint"><a href="#job/${encodeURIComponent(g.job_id)}">${esc(g.job_id)}</a></div></td><td>${vpill(g.verdict)}</td><td>${esc(g.app_version || "")}</td><td class="hint">${esc(g.action || "")}</td></tr>`).join("")}</table>` : ""}
    <div class="field" style="grid-template-columns:90px 1fr"><div>问题归属</div><select id="isRole"><option value="">${r.owner_role ? `AI 判定：${esc(ROLE[r.owner_role] || r.owner_role)}` : "（未判定）"}</option>${Object.entries(ROLE).map(([k, t]) => `<option value="${k}" ${it.role === k ? "selected" : ""}>${t}</option>`).join("")}</select>
      ${r.owner_reason ? `<div></div><div class="hint">AI 判定依据：${esc(r.owner_reason)}</div>` : ""}
      <div>处理状态</div><select id="isSt"><option value="">（不是问题条目）</option>${Object.entries(ISSUE).map(([k, [t]]) => `<option value="${k}" ${it.status === k ? "selected" : ""}>${t}</option>`).join("")}</select>
      <div>Jira</div><input type="text" id="isJira" value="${esc(it.jira || "")}" placeholder="如 FOODF1-123">
      <div>负责人</div><input type="text" id="isOwner" value="${esc(it.owner || "")}">
      <div>备注</div><textarea id="isNote" rows="3">${esc(it.note || "")}</textarea></div>
    <div class="row"><button class="primary" onclick="saveIssue(${jsq(r.uid)})">保存</button>${it.updated ? `<span class="hint">上次更新 ${fmtT(it.updated)}</span>` : ""}</div>
    ${(it.history || []).length ? `<details style="margin-top:8px"><summary class="hint">处理记录（${it.history.length}）</summary>${it.history.slice().reverse().map(h => `<div class="hint">${fmtT(h.t)} ${esc(Object.entries(h).filter(([k]) => k !== "t").map(([k, v]) => k + "=" + (k === "status" ? (ISSUE[v]?.[0] || v) : v)).join("，"))}</div>`).join("")}</details>` : ""}`, false, drawerOpts);
}
function ledgerGoJira(uid){
  const draft = {role: $("#isRole")?.value || "", st: $("#isSt")?.value || "", jira: $("#isJira")?.value || "", owner: $("#isOwner")?.value || "", note: $("#isNote")?.value || ""};
  jiraDraft(uid, draft.role || undefined, {push: true, onBack: () => {
    if($("#isRole")) $("#isRole").value = draft.role;
    if($("#isSt")) $("#isSt").value = draft.st;
    if($("#isJira")) $("#isJira").value = draft.jira;
    if($("#isOwner")) $("#isOwner").value = draft.owner;
    if($("#isNote")) $("#isNote").value = draft.note;
  }});
}
async function saveIssue(uid){
  const r = await POST("/api/ledger/issue", {uid, status: $("#isSt").value || undefined, jira: $("#isJira").value, owner: $("#isOwner").value, note: $("#isNote").value, role: $("#isRole").value || undefined});
  if(r.ok){ toast("已保存", "ok", 2500); closeDrawer(); if(location.hash.startsWith("#ledger")) loadLedger(); else route(); }
}

// 一键提 Jira：先预览（可改岗位、标题、描述），支持栈式返回原详情抽屉
async function jiraDraft(uid, role, stackOpts){
  const fromStack = !!stackOpts?.push || DR.stack.length > 0;
  if(!fromStack) DR.next = null;
  const d = await GET(`/api/jira/draft?uid=${encodeURIComponent(uid)}${role ? "&role=" + encodeURIComponent(role) : ""}`); if(!d.ok) return;
  openDrawer("提 Jira", `${(d.warnings || []).map(w => `<div class="card" style="border-left:3px solid var(--warn);margin-bottom:10px">${esc(w)}</div>`).join("")}${d.configured ? "" : `<div class="card" style="border-left:3px solid var(--warn);margin-bottom:10px">项目 ${esc(d.project)} 还没配好 Jira 对接，<a href="#settings/jira" onclick="closeDrawer()">去设置</a>。</div>`}
    <div class="field" style="grid-template-columns:90px 1fr"><div>问题归属</div><select id="jdRole" onchange="jiraDraft(${jsq(uid)}, this.value)">${Object.entries(ROLE).map(([k, t]) => `<option value="${k}" ${d.role === k ? "selected" : ""}>${t}</option>`).join("")}</select>
      <div>指派给</div><div>${d.assignee ? `<b>${esc(d.assignee)}</b>` : `<span style="color:var(--warn)">${esc(d.missing.join("；"))}</span>`}</div>
      <div>Jira 项目</div><div>${esc(d.jira_project || "—")} · ${esc(d.issue_type)}</div>
      <div>标题</div><input type="text" id="jdSum" value="${esc(d.summary)}">
      <div>描述</div><textarea id="jdDesc" rows="16" class="mono" style="font-size:12px">${esc(d.description)}</textarea>
      <div>附件</div><div>${(d.attachment_paths || []).length ? `${evidenceHtml(d.attachment_paths).replace(/height:56px/g, "height:140px")}<div class="hint">${esc(d.attachments.join("、"))}（点图放大，提单时一起上传）</div>` : '<span class="hint">没有截图证据</span>'}</div>
      ${d.bundle ? `<div>修复数据包</div><div><b class="mono">${esc(d.bundle.name)}</b> <span class="hint">${(d.bundle.size / 1024).toFixed(0)} KB · 一起上传到 Jira，修复的人 / 修复用的 AI 在自己电脑上下载即可拿到全部测试数据</span>
        <table style="margin-top:4px">${d.bundle.files.map(f => `<tr><td class="mono" style="white-space:nowrap">${esc(f.name)}</td><td class="hint" style="white-space:nowrap">${(f.size / 1024).toFixed(1)} KB</td><td class="hint">${esc(f.note)}</td></tr>`).join("")}</table></div>` : ""}</div>
    <div class="row" style="margin-top:10px"><button class="primary" ${d.configured ? "" : "disabled"} onclick="jiraFile(${jsq(uid)})">提交到 Jira</button><button onclick="${fromStack ? "backDrawer()" : "closeDrawer()"}">${fromStack ? "返回问题详情" : "取消"}</button></div>`, true, stackOpts?.push ? stackOpts : {fromStack});
}
async function jiraFile(uid){
  const r = await POST("/api/jira/file", {uid, role: $("#jdRole").value, summary: $("#jdSum").value, description: $("#jdDesc").value}); if(!r.ok) return;
  toast(`已提单 <a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.key)}</a>${r.attachments.length ? `，上传 ${r.attachments.length} 个附件（含修复数据包）` : ""}${r.attach_error ? `<br>${esc(r.attach_error)}` : ""}${r.sync_warning ? `<br>${esc(r.sync_warning)}` : ""}`, r.attach_error ? "bad" : "ok", 9000);
  closeDrawer(); if(location.hash.startsWith("#ledger")) loadLedger(); else route();
}
// 合并提 Jira：预览（标题 / 描述可改；归属由所选问题决定，不能改）→ 提交后每个问题都登记成已提单、指向同一单号
async function jiraMergeDraft(){
  DR.next = null;
  const uids = [...JC.sel.keys()];
  const d = await POST("/api/jira/merge/draft", {uids}); if(!d.ok) return;
  openDrawer(`合并提 Jira（${d.items.length} 个问题）`, `${(d.warnings || []).map(w => `<div class="card" style="border-left:3px solid var(--warn);margin-bottom:10px">${esc(w)}</div>`).join("")}${d.configured ? "" : `<div class="card" style="border-left:3px solid var(--warn);margin-bottom:10px">项目 ${esc(d.project)} 还没配好 Jira 对接，<a href="#settings/jira" onclick="closeDrawer()">去设置</a>。</div>`}
    <div class="field" style="grid-template-columns:90px 1fr"><div>问题归属</div><div><b>${esc(ROLE[d.role] || d.role)}</b> <span class="hint">只有归属相同的问题才能合并；要改归属请在各问题详情里改</span></div>
      <div>指派给</div><div>${d.assignee ? `<b>${esc(d.assignee)}</b>` : `<span style="color:var(--warn)">${esc(d.missing.join("；"))}</span>`}</div>
      <div>Jira 项目</div><div>${esc(d.jira_project || "—")} · ${esc(d.issue_type)}</div>
      <div>包含问题</div><div>${d.items.map((x, i) => `<div>${i + 1}. ${vpill(x.verdict)} ${esc(x.title)} <span class="hint mono">${esc(x.feature)} / ${esc(x.id)}</span></div>`).join("")}</div>
      <div>标题</div><input type="text" id="jmSum" value="${esc(d.summary)}">
      <div>描述</div><textarea id="jmDesc" rows="16" class="mono" style="font-size:12px">${esc(d.description)}</textarea>
      <div>附件</div><div>${(d.attachment_paths || []).length ? `${evidenceHtml(d.attachment_paths).replace(/height:56px/g, "height:110px")}` : '<span class="hint">没有截图证据</span>'}
        <div class="hint">修复数据包 ${d.bundles.length} 个：${esc(d.bundles.map(b => `${b.name}（${(b.size / 1024).toFixed(0)} KB）`).join("、"))}，提单时一起上传</div></div></div>
    <div class="row" style="margin-top:10px"><button class="primary" ${d.configured ? "" : "disabled"} onclick="jiraMergeFile(${jsq(JSON.stringify(d.uids))})">提交到 Jira</button><button onclick="closeDrawer()">取消</button></div>`, true);
}
async function jiraMergeFile(uidsJson){
  const r = await POST("/api/jira/merge/file", {uids: JSON.parse(uidsJson), summary: $("#jmSum").value, description: $("#jmDesc").value}); if(!r.ok) return;
  toast(`已合并提单 <a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.key)}</a>（${r.count} 个问题）${r.attachments.length ? `，上传 ${r.attachments.length} 个附件` : ""}${r.attach_error ? `<br>${esc(r.attach_error)}` : ""}${r.sync_warning ? `<br>${esc(r.sync_warning)}` : ""}`, r.attach_error ? "bad" : "ok", 9000);
  JC.sel.clear(); closeDrawer(); route();
}
async function jiraSync(project){
  const r = await POST("/api/jira/sync", {project}); if(!r.ok) return;
  const s = r.sync, g = r.regress;
  toast(s.skipped ? esc(s.skipped) : `查了 ${s.checked} 个单，${s.resolved.length} 个已解决待回归${(s.closed || []).length ? `；Jira 上已关闭 ${s.closed.length}` : ""}${g.closed.length ? `；回归通过关闭 ${g.closed.length}` : ""}${g.reopened.length ? `；重新打开 ${g.reopened.length}` : ""}${[...s.errors, ...g.errors].length ? `<br>出错：${esc([...s.errors, ...g.errors].join("；"))}` : ""}`,
    [...s.errors, ...g.errors].length ? "bad" : "ok", 8000);
  route();
}
async function regressStart(project, jobId){
  if(!(await uiConfirm("为已解决的问题建回归任务，让 AI 在真机上复测？\n结论记下后自动回写 Jira：通过 → 评论并关闭；未通过 → 评论并重新打开。", {title: "创建回归任务", okText: "开始回归"}))) return;
  const r = await POST("/api/regress", {project, job_id: jobId, start: true}); if(!r.ok) return;
  if(r.existing) toast("这些问题已经有回归任务在排队 / 执行，已打开那个任务", "", 6000);
  else if(r.launch_error) toast(esc(r.launch_error), "bad", 9000);
  location.hash = "#job/" + encodeURIComponent(r.job.id);
}
// 任务详情：测试用例（分类筛选；点一行展开详情，问题行可直接提 Jira / 处理；回归与 Jira 同步按钮在表头）
const JC = {job: "", f: "all", cap: "", open: new Set(), det: {}, r: null, sel: new Map(), cx: new Set()};   // cap：待补测按缺的能力细分；cx：展开了实现线索的 uid   // sel：勾选要合并提 Jira 的问题 uid → 归属岗位
function jcRows(r){
  const j = r.job, p = j.progress, by = {};
  (r.issues || []).forEach(x => by[`${x.feature}/${x.id}`] = x);
  if(j.kind === "custom")   // 自定义测试：检查项是 AI 按目标自己拆的，记过的结论就是全部
    return Object.entries(p.items || {}).sort((a, b) => (a[1].t || 0) - (b[1].t || 0)).map(([k, d]) => { const x = by[k], [feature, ...rest] = k.split("/");
      return {key: k, feature, id: rest.join("/"), title: x?.title || rest.join("/"), verdict: x?.verdict || d.verdict || "", t: x?.t || d.t, x}; });
  return j.items.map(it => { const k = `${it.feature}/${it.id}`, x = by[k], d = p.items[k];
    return {key: k, feature: it.feature, id: it.id, title: it.title || x?.title || it.id, verdict: x?.verdict || d?.verdict || "", t: x?.t || d?.t, x,
      manual: (it.manual || []).map(m => m.label), dry: d && (d.issues || d.fixed) ? d : null}; });
}
// 用例表筛选分两组：「结论」看这次测出了什么；「问题处理」看问题处理到哪一步（没闭环 = 未提单 + 已提单 + 待回归 + 重开 + 待补测）
// 待补测（只测了一部分、还没人工补测）从各结论里单列出来，不算通过；QA 补测完才回到原结论 / 闭环
const jcUncOpen = c => !!(c.x?.uncovered && !c.x?.retest);
// 跳过 = AI 没测（多为缺测试能力转人工）：QA 手测通过 / 未通过 / 确认不用测之前，也算没闭环
const jcSkipOpen = c => c.verdict === "skip" && !!c.x && !c.x.retest;
const jcHumanOpen = c => jcUncOpen(c) || jcSkipOpen(c);
// 人工接手结论（待补测的补测、跳过的手测）
const RTV = {pass: ["人工测通过", "ok"], fail: ["人工测未通过", "bad"], waive: ["确认不用测", "gray"]};
const JC_CLOSED = ["verified", "closed", "invalid", "dup"];
const JCF = [["all", "全部", () => true, "verdict"], ["problem", "有问题", c => ["fail","mismatch","blocked"].includes(c.verdict), "verdict"],
  ...VORDER.slice().reverse().map(v => [v, VERD[v][0], c => c.verdict === v && !jcUncOpen(c), "verdict"]), ["todo", "待测", c => !c.verdict, "verdict"],
  ["manual", "转人工", c => (c.manual || []).length || (c.x?.manual_needs || []).length, "verdict"],
  ["uncovered", "待补测", jcUncOpen, "verdict"],
  ["unclosed", "没闭环", c => JC.loose?.has(c.key) || jcHumanOpen(c), "issue"], ["unfiled", "未提单", c => JC.loose?.has(c.key) && !c.x?.issue?.jira, "issue"],
  ["filed", "已提单待修", c => JC.loose?.has(c.key) && !!c.x?.issue?.jira && !["fixed", "reopened"].includes(c.x?.issue?.status), "issue"],
  ["fixed", "已解决待回归", c => c.x?.issue?.status === "fixed", "issue"], ["reopened", "回归未通过", c => c.x?.issue?.status === "reopened", "issue"],
  ["closed", "已闭环", c => c.x?.problem && JC_CLOSED.includes(c.x?.issue?.status), "issue"], ["retested", "人工已处理", c => !!c.x?.retest, "issue"]];
function jobCasesCard(r){
  const j = r.job, p = j.progress, rows = jcRows(r), test = ["test", "custom"].includes(j.kind), kids = r.children || [];
  // 没闭环的问题（后端 loose_ends）：作为筛选里的一类；待回归闭环的任务默认就看这一类
  JC.loose = new Set((r.loose_ends || []).filter(x => x.kind === "issue").map(x => `${x.feature}/${x.id}`));
  if(JC.job !== j.id) Object.assign(JC, {job: j.id, f: j.status === "waiting" && (JC.loose.size || rows.some(jcHumanOpen)) ? "unclosed" : "all", rtEdit: new Set(), cap: "", open: new Set(), det: {}, sel: new Map(), cx: new Set()});
  JC.r = r;
  const fileable = test ? rows.filter(jcFileable) : [];
  for(const u of [...JC.sel.keys()]) if(!fileable.some(c => c.x.uid === u)) JC.sel.delete(u);   // 已提单 / 不在了的去掉
  const fixed = rows.filter(c => c.x?.issue?.status === "fixed").length;
  const tabs = JCF.map(([k, t, fn, g]) => [k, t, rows.filter(fn).length, g]).filter(([k, , n]) => k === "all" || n);
  if(!tabs.some(([k]) => k === JC.f)) JC.f = "all";
  const caps = JC.f === "uncovered" ? jcUncCaps(rows) : [];
  if(!caps.some(c => c.label === JC.cap)) JC.cap = "";
  const fn = JCF.find(([k]) => k === JC.f)[2], shown = rows.filter(fn).filter(c => !JC.cap || (c.x?.uncovered_caps || []).some(u => u.label === JC.cap));
  return `<div class="card" id="jobCases" style="margin-bottom:12px"><h2>${j.kind === "custom" ? `检查项 ${p.done}<span class="hint">　AI 按测试目标自己拆的，记一条多一条</span>` : `测试用例 ${p.done} / ${p.total}`}<span class="sp"></span>
      ${test ? `${r.jira ? `<button onclick="jiraSync(${jsq(j.project)})" title="查 Jira 状态，已解决的变成待回归；回写已有的回归结论">同步 Jira</button>` : `<a class="hint" href="#settings/jira">配置 Jira 对接 →</a>`}
      <button class="${fixed ? "primary" : ""}" ${fixed ? "" : "disabled"} onclick="regressStart(${jsq(j.project)}, ${jsq(j.id)})">回归已解决的问题（${fixed}）</button>` : ""}</h2>
    ${(() => { const cs = {}, unc = rows.filter(jcUncOpen); rows.forEach(c => { if(c.verdict && !jcUncOpen(c)) cs[c.verdict] = (cs[c.verdict] || 0) + 1; });
      return stackBar(cs, p.total, 10, unc.length ? [{n: unc.length, bg: UNC_BG, title: `待补测 ${unc.length}：只测了一部分，还没人工补测，不算通过`}] : []); })()}
    <div class="row" style="margin:10px 0 6px;flex-wrap:wrap;row-gap:6px">${[["verdict", "结论"], ["issue", "问题处理"]].map(([g, gl]) => { const ts = tabs.filter(t => t[3] === g);
        return ts.length ? `<span class="hint">${gl}</span><span class="seg">${ts.map(([k, t, n]) => `<button class="${JC.f === k ? "on" : ""}" onclick="JC.f='${k}';jcRender()">${esc(t)} ${n}</button>`).join("")}</span>` : ""; }).join("")}
      ${kids.length ? `<span class="hint">回归任务：${kids.map(k => `<a href="#job/${encodeURIComponent(k.id)}">${esc(k.title)}</a>（${["queued","running"].includes(k.status) ? `<b style="color:var(--warn)">${esc(JSTAT[k.status][0])}，没闭环</b>` : esc((JSTAT[k.status] || [k.status])[0])}）`).join("　")}</span>` : ""}</div>
    ${caps.length ? `<div class="row" style="margin:0 0 8px;flex-wrap:wrap;row-gap:6px"><span class="hint">按缺的能力</span><span class="seg">${[{label: "", n: rows.filter(jcUncOpen).length}, ...caps].map(c => `<button class="${JC.cap === c.label ? "on" : ""}" title="${esc(c.fix ? "补上这个能力就能自动测：" + c.fix : "")}" onclick="JC.cap=${jsq(c.label)};jcRender()">${esc(c.label || "全部")} ${c.n}</button>`).join("")}</span>
      <span class="hint">只测了一部分，不算通过、任务也不算闭环；展开一条按说明手测后记「补测通过 / 未通过」</span></div>` : ""}
    ${fileable.length ? jcMergeBar(shown) : ""}
    ${shown.length ? `<table><tr>${fileable.length ? `<th style="width:28px"></th>` : ""}<th>用例</th><th>结论</th>${test ? "<th>归属</th><th>问题处理</th>" : ""}<th>时间</th><th></th></tr>${shown.map(c => jcRow(c, test, j, fileable.length > 0)).join("")}</table>` : `<div class="hint">没有这一类的用例</div>`}</div>`;
}
// 待补测按缺的能力分类（后端按能力表归好大类）：[{label, fix, n}]，多的在前
function jcUncCaps(rows){
  const m = new Map();
  rows.forEach(c => (jcUncOpen(c) ? c.x.uncovered_caps || [] : []).forEach(u => { const o = m.get(u.label) || {...u, n: 0}; o.n++; m.set(u.label, o); }));
  return [...m.values()].sort((a, b) => b.n - a.n);
}
// 合并提 Jira：勾选多个还没提单的问题合成一张单；只有问题归属相同的才能合并（先勾的定归属，归属不同的勾选框置灰）
function jcFileable(c){ return !!(c.x?.problem && !c.x?.issue?.jira); }
function jcSelRole(){ return JC.sel.size ? [...JC.sel.values()][0] : null; }
function jcSel(uid, role, on){ if(on) JC.sel.set(uid, role); else JC.sel.delete(uid); jcRender(); }
function jcSelShown(on){
  const shown = jcRows(JC.r).filter(JCF.find(([k]) => k === JC.f)[2]).filter(jcFileable);
  if(!on){ shown.forEach(c => JC.sel.delete(c.x.uid)); return jcRender(); }
  const role = jcSelRole() || shown[0]?.x.role;
  shown.filter(c => c.x.role === role).forEach(c => JC.sel.set(c.x.uid, c.x.role));
  const skip = shown.filter(c => c.x.role !== role).length;
  if(skip) toast(`只勾了归属为「${ROLE[role] || role}」的 ${shown.length - skip} 条；另 ${skip} 条归属不同，不能合并到同一张单`, "", 6000);
  jcRender();
}
function jcMergeBar(shown){
  const n = JC.sel.size, role = jcSelRole(), cand = shown.filter(jcFileable), same = cand.filter(c => !role || c.x.role === role);
  const allOn = same.length && same.every(c => JC.sel.has(c.x.uid));
  return `<div class="row" style="margin:0 0 6px;gap:10px"><label class="row" style="margin:0;gap:6px"><input type="checkbox" ${allOn ? "checked" : ""} onchange="jcSelShown(this.checked)">勾选本页未提单的问题</label>
    <span class="hint">${n ? `已选 <b>${n}</b> 个 · 归属 ${esc(ROLE[role] || role)}` : "勾选多个归属相同、还没提单的问题，合并提一张 Jira 单"}</span>
    ${n ? `<button class="primary" ${n >= 2 ? "" : "disabled"} title="${n >= 2 ? "" : "至少选 2 个"}" onclick="jiraMergeDraft()">合并提 Jira（${n}）</button><button onclick="JC.sel.clear();jcRender()">清空</button>` : ""}</div>`;
}
function jcRow(c, test, j, selCol){
  const x = c.x, it = x?.issue || {}, last = (it.regress || []).slice(-1)[0], open = x && JC.open.has(x.uid), cols = (test ? 6 : 4) + (selCol ? 1 : 0);
  const role = jcSelRole(), canSel = test && jcFileable(c), clash = canSel && role && x.role !== role && !JC.sel.has(x.uid);
  const selTd = selCol ? `<td onclick="event.stopPropagation()">${canSel ? `<input type="checkbox" ${JC.sel.has(x.uid) ? "checked" : ""} ${clash ? `disabled title="归属是${esc(ROLE[x.role] || x.role)}，和已选的（${esc(ROLE[role] || role)}）不同，不能合并到同一张单"` : ""} onchange="jcSel(${jsq(x.uid)}, ${jsq(x.role || "dev")}, this.checked)">` : ""}</td>` : "";
  return `<tr class="${x ? "click" : ""}" ${x ? `onclick="jcToggle(${jsq(x.uid)})"` : ""}>${selTd}<td>${x ? `<span class="hint">${open ? "▾" : "▸"}</span> ` : ""}<b>${esc(c.title)}</b><div class="hint mono">${esc(c.feature)} / ${esc(c.id)}</div>${manualPill(c.manual?.length ? c.manual : c.x?.manual_needs)}${jcUncOpen(c) ? jcUncPill(c.x) : ""}${c.dry ? `<div class="hint wrapcell">${(c.dry.issues || []).map(i => "卡在：" + esc(i)).concat((c.dry.fixed || []).map(i => "已修：" + esc(i))).join("；")}</div>` : ""}</td>
    <td style="white-space:nowrap">${jcUncOpen(c) && c.verdict === "pass" ? `${partialPill("测到的部分通过；没测到的部分要人工补测，补测前不算通过：" + x.uncovered)}<div class="hint" style="margin-top:3px">待人工补测</div>`
      : `${c.verdict ? vpill(c.verdict) : (j.status === "running" ? '<span class="hint">待测</span>' : '<span class="hint">—</span>')}${jcSkipOpen(c) ? `<div class="hint" style="margin-top:3px" title="AI 没测这条，要 QA 手测或确认不用测，之前不算闭环">待人工测</div>` : jcUncOpen(c) ? `<div style="margin-top:5px"><span class="pill warn" style="font-size:11px" title="这条结论只代表测到的部分，没测到的部分要人工补测，补测前不算通过：${esc(x.uncovered)}">待补测</span></div>`
      : x?.retest ? `<div style="margin-top:5px"><span class="pill ${(RTV[x.retest.verdict] || [, "gray"])[1]}" style="font-size:11px" title="${esc((x.retest.by || "") + " " + fmtT(x.retest.t) + (x.retest.note ? "：" + x.retest.note : ""))}">${esc((RTV[x.retest.verdict] || [x.retest.verdict])[0])}</span></div>` : ""}`}</td>
    ${test ? `<td>${x?.problem && x.role ? `<span class="pill gray" title="${esc(it.role ? "QA 指定" : "AI 判定：" + (x.owner_reason || ""))}">${esc(ROLE[x.role] || x.role)}</span>` : '<span class="hint">—</span>'}</td>
      <td>${x?.problem ? `${ipill(it.status || "open")}${it.jira ? ` <b>${jiraA(it.jira)}</b><span class="hint"> ${esc(it.jira_status || "")}${it.assignee ? " · " + esc(it.assignee) : ""}</span>${jcMergedPill(x)}` : ""}${jcRegLine(x)}` : '<span class="hint">—</span>'}</td>` : ""}
    <td class="hint" style="white-space:nowrap">${c.t ? fmtT(c.t) : ""}</td>
    <td style="white-space:nowrap" onclick="event.stopPropagation()">${test && x?.problem && !it.jira ? `<a href="javascript:void 0" onclick="jiraDraft(${jsq(x.uid)})">提 Jira</a>　` : ""}${x ? `<a href="javascript:void 0" onclick="jcOpen(${jsq(x.uid)})" title="侧栏查看用例详情、Jira 提单历史与回归记录">详情</a>` : ""}</td></tr>
    ${open ? `<tr><td colspan="${cols}" style="background:var(--line2)">${jcDetail(x.uid, test)}</td></tr>` : ""}`;
}
// 用例行的待补测标注：缺的能力大类 + 没测到的部分（截短，全文悬停 / 展开详情看）
function jcUncPill(x){
  const caps = (x.uncovered_caps || []).map(u => u.label), s = String(x.uncovered || "");
  return `<div class="wrapcell" style="margin-top:4px"><span class="pill warn" style="font-size:11px" title="这条结论只代表测到的部分；没测到的部分自动化工具和桥做不到，要人工补测">待补测${caps.length ? "：" + esc(caps.join("、")) : ""}</span>
    <span class="hint" title="${esc(s)}">${esc(s.length > 60 ? s.slice(0, 60) + "…" : s)}</span></div>`;
}
// 合并单：同一张 Jira 单下的其他问题（全部回归通过才关单，任一未通过就重开）
function jcMergedPill(x){
  const key = x?.issue?.jira; if(!key) return "";
  const sib = (JC.r?.issues || []).filter(y => y.issue?.jira === key && !["invalid", "dup"].includes(y.issue?.status));
  if(sib.length < 2 && !(x.issue.merged > 1)) return "";
  const n = Math.max(sib.length, x.issue.merged || 0), ok = sib.filter(y => y.issue?.status === "verified").length;
  return ` <span class="pill gray" title="这张单合并了 ${n} 个问题：${esc(sib.map(y => y.title || y.id).join("、"))}。同单问题全部回归通过才关闭工单，任一未通过就重开">合并单 ${ok}/${n} 通过</span>`;
}
// 一个问题的回归任务历史：每个回归任务（含还没出结论的）+ 该任务对这条问题的回归结论与对 Jira 的操作
function jcRegs(x){
  const recs = x?.issue?.regress || [];
  return (x?.regress_jobs || []).map((g, i) => ({...g, n: i + 1, rec: recs.filter(r => r.job_id === g.id).slice(-1)[0]}));
}
function jcRegLine(x){
  const gs = jcRegs(x); if(!gs.length) return "";
  return `<div class="hint" style="margin-top:2px" onclick="event.stopPropagation()">回归 ${gs.length} 次：${gs.map(g => `<a href="#job/${encodeURIComponent(g.id)}" title="${esc(g.title || "")}">#${g.n}</a> ${g.rec ? esc(VERD[g.rec.verdict]?.[0] || g.rec.verdict) : esc((JSTAT[g.status] || [g.status])[0])}`).join("　")}</div>`;
}
function jcRegTable(x){
  const gs = jcRegs(x); if(!gs.length) return "";
  return `<div class="hint" style="margin-top:6px">回归任务历史（${gs.length}）</div><table style="margin-top:2px"><tr><th>#</th><th>回归任务</th><th>任务状态</th><th>创建</th><th>回归结论</th><th>包版本</th><th>对 Jira 的操作</th></tr>${gs.slice().reverse().map(g => `<tr>
    <td>${g.n}</td><td><a href="#job/${encodeURIComponent(g.id)}">${esc(g.title || g.id)}</a><div class="hint mono">${esc(g.id)}</div></td><td>${(([t, k]) => `<span class="pill ${k}">${esc(t)}</span>`)(JSTAT[g.status] || [g.status, "gray"])}</td>
    <td class="hint" style="white-space:nowrap">${fmtT(g.created)}</td><td>${g.rec ? vpill(g.rec.verdict) : '<span class="hint">还没结论</span>'}</td><td>${esc(g.rec?.app_version || "")}</td><td class="hint">${esc(g.rec?.action || "")}</td></tr>`).join("")}</table>`;
}
// 侧栏：一个问题的全部信息——用例详情 + Jira 提单 / 状态变化时间线 + 回归任务历史
const ISSUE_KEYS = {status: "处理状态", jira: "Jira 单号", owner: "负责人", assignee: "指派给", role: "问题归属", jira_status: "Jira 状态",
  fix_versions: "修复版本", resolved_at: "Jira 解决时间", note: "备注", job_id: "来源测试任务", regress: "回归结论"};
function jcHistVal(k, v){
  if(k === "status") return ISSUE[v]?.[0] || v;
  if(k === "role") return ROLE[v] || v;
  if(k === "regress") return VERD[v]?.[0] || v;
  if(k === "resolved_at") return typeof v === "number" ? fmtT(v) : v;
  return Array.isArray(v) ? v.join("、") : String(v);
}
async function fixNotesHtml(ns){
  if(!(ns || []).length) return '<div class="hint">还没有修复方的回复。修复的人在 Jira 上评论修复说明（改了什么、怎么验证、影响范围）后，「同步 Jira」会取回来，回归时 AI 按它复测并逐条回复。</div>';
  return ns.map(c => `<div style="border-left:3px solid var(--accent);padding:2px 8px;margin:6px 0"><div class="hint">${esc(c.author_name || c.author || "")} · ${esc(String(c.created || "").replace("T", " ").slice(0, 16))}</div><div style="white-space:pre-wrap;font-size:12px">${esc(c.body)}</div></div>`).join("");
}
async function jcOpen(uid){
  DR.next = {fn: "jcOpen", args: [uid]};
  if(!JC.det[uid]){ const d = await GET(`/api/ledger/item?uid=${encodeURIComponent(uid)}`); if(!d.ok) return; JC.det[uid] = d; }
  const d = JC.det[uid], r = d.row, x = (JC.r?.issues || []).find(i => i.uid === uid) || {}, it = x.issue || r.issue || {}, test = ["test", "custom"].includes(JC.r?.job?.kind);
  const url = JC.r?.jira_url, jl = k => url ? `<a href="${esc(url)}/browse/${encodeURIComponent(k)}" target="_blank" rel="noopener">${esc(k)}</a>` : esc(k);
  const hist = (it.history || []).slice().reverse();
  const regs = it.regress || [], gs = jcRegs(x);
  openDrawer(`问题详情 · ${r.title || r.id}`, `
    <div class="row" style="margin:0 0 10px">${vpill(r.verdict)}${it.status ? ipill(it.status) : ""}${it.jira ? `<b>${jl(it.jira)}</b><span class="hint">${esc(it.jira_status || "")}${it.assignee ? " · " + esc(it.assignee) : ""}${(it.fix_versions || []).length ? " · 修复版本 " + esc(it.fix_versions.join("、")) : ""}</span>` : '<span class="hint">未提单</span>'}<span class="subid">${esc(uid)}</span></div>
    <h3 style="font-size:13px;margin:6px 0 4px">用例详情</h3>${jcDetail(uid, test, true)}
    <h3 style="font-size:13px;margin:16px 0 4px">Jira 与处理记录（${hist.length}）</h3>
    ${hist.length ? `<table><tr><th>时间</th><th>操作人</th><th>变化</th></tr>${hist.map(h => `<tr><td class="hint" style="white-space:nowrap">${fmtT(h.t)}</td><td>${esc(h.by || "")}</td>
      <td>${Object.entries(h).filter(([k, v]) => !["t", "by"].includes(k) && v !== "" && v != null && !(Array.isArray(v) && !v.length)).map(([k, v]) => `<span class="hint">${esc(ISSUE_KEYS[k] || k)}</span> ${k === "jira" ? `<b>${jl(v)}</b>` : k === "job_id" ? `<a href="#job/${encodeURIComponent(v)}" onclick="closeDrawer()">${esc(v)}</a>` : esc(jcHistVal(k, v))}`).join("　") || '<span class="hint">—</span>'}</td></tr>`).join("")}</table>`
      : '<div class="hint">还没有处理记录（提 Jira、改状态 / 归属、同步 Jira、回归回写均会记录）。</div>'}
    <div class="row" style="margin:16px 0 4px"><b style="font-size:13px">修复方回复（${(it.fix_notes || []).length}）</b>${helpBtn("修复的人在 Jira 上评论修复说明后，「同步 Jira」会取回来；回归时 AI 会按说明复测并在结论评论里逐条回复、@ 回复人。")}</div>
    ${(it.fix_notes || []).length ? fixNotesHtml(it.fix_notes) : '<div class="hint">暂无修复方回复。</div>'}
    <div class="row" style="margin:16px 0 4px"><b style="font-size:13px">回归记录（${regs.length} 条结论 / ${gs.length} 个回归任务）</b>${helpBtn("Jira 进入「已解决」后点「同步 Jira」，再点「回归已解决的问题」即可发起回归任务。")}</div>
    ${gs.length ? jcRegTable(x).replace(/^<div class="hint"[^>]*>[^<]*<\/div>/, "") : '<div class="hint">暂无回归任务。</div>'}
    ${regs.filter(g => !gs.some(j => j.id === g.job_id)).length ? `<div class="hint" style="margin-top:6px">不属于上面任务的回归结论</div>${regs.filter(g => !gs.some(j => j.id === g.job_id)).map(g => `<div style="font-size:12px">${fmtT(g.t)} ${vpill(g.verdict)} ${esc(g.app_version || "")} ${esc(g.action || "")}</div>`).join("")}` : ""}`, true);
}
function jcRender(){ const el = $("#jobCases"); if(el && JC.r) el.outerHTML = jobCasesCard(JC.r); }
async function jcToggle(uid){
  if(JC.open.has(uid)){ JC.open.delete(uid); return jcRender(); }
  JC.open.add(uid); jcRender();
  if(!JC.det[uid]){ const d = await GET(`/api/ledger/item?uid=${encodeURIComponent(uid)}`); if(d.ok){ JC.det[uid] = d; jcRender(); } }
}
function jcDetail(uid, test, inDrawer){
  const d = JC.det[uid]; if(!d) return '<div class="hint">加载中…</div>';
  const r = d.row, cx = d.context || {}, tp = cx.tp || {}, it = r.issue || {};
  const fmt = v => typeof v === "string" ? v : JSON.stringify(v);
  const expect = r.expected || tp.expect?.relation || (tp.expect ? fmt(tp.expect) : "");
  const steps = (r.steps || []).length ? r.steps : [...(tp.setup || []), ...(tp.steps || [])].map(fmt);
  const probes = Object.keys(cx.probes || {}).length ? cx.probes : Object.fromEntries(Object.keys(cx.readings || {}).map(k => [k, null]));
  const vk = ["pass"].includes(r.verdict) ? "ok" : PROBLEM.includes(r.verdict) ? "bad" : r.verdict === "observe" ? "warn" : "";
  const meta = (k, v, raw) => v ? `<div><div class="cd-lab">${k}</div>${raw ? v : esc(v)}</div>` : "";
  const unc = r.uncovered ? (JC.r?.issues || []).find(i => i.uid === uid)?.uncovered_caps || [] : [];
  const clues = [...(cx.impl_notes || []).map(x => [fmt(x), false]), ...(cx.inconsistencies || []).map(x => [fmt(x), true])];
  return `<div class="cd">
    ${r.uncovered ? `<div class="cd-unc"><span class="pill warn" style="font-size:11px">待补测${unc.length ? "：" + esc(unc.map(u => u.label).join("、")) : ""}</span> ${esc(r.uncovered)}
      <div class="hint">结论只代表测到的部分；没测到的部分自动化工具和桥做不到，要人工补测，补测前不算通过、任务不算闭环${unc.filter(u => u.fix && u.fix !== "人工").length ? "。补能力的办法：" + esc(unc.filter(u => u.fix && u.fix !== "人工").map(u => `${u.label} → ${u.fix}`).join("；")) : ""}</div>
      ${jcRetestHtml(uid, r, "unc")}</div>` : ""}
    ${r.verdict === "skip" || r.ai_verdict === "skip" ? `<div class="cd-unc" style="background:var(--line2)"><span class="pill gray" style="font-size:11px">AI 没测${(r.manual_needs || []).length ? "：缺 " + esc(r.manual_needs.join("、")) : ""}</span> ${esc(r.note || r.actual || "")}
      <div class="hint">跳过的用例 AI 一步都没测；QA 手测后记结论，或写明原因确认不用测，之前任务不算闭环</div>${jcRetestHtml(uid, r, "skip")}</div>` : ""}
    ${expect || r.actual ? `<div class="cd-cmp">
      <div><div class="cd-lab">期望</div><div class="cd-box exp">${expect ? esc(expect) : '<span class="hint">—</span>'}</div></div>
      <div><div class="cd-lab">实际 ${r.uncovered && !r.retest && r.verdict === "pass" ? partialPill() : r.verdict ? vpill(r.verdict) : ""}</div><div class="cd-box ${vk}">${r.actual ? esc(r.actual) : '<span class="hint">—</span>'}</div></div></div>` : ""}
    ${(r.note || tp.note) && !(r.verdict === "skip" || r.ai_verdict === "skip") ? `<div><div class="cd-lab">备注</div><div class="cd-note">${esc(r.note || tp.note)}</div></div>` : ""}
    <div class="cd-meta">${meta("依据", r.basis)}${meta("需求来源", tp.ref)}
      ${meta("包版本 / 设备", [[r.app_version, r.app_code && `(${r.app_code})`].filter(Boolean).join(" "), r.model, r.platform].filter(Boolean).join(" · "))}
      ${r.session_id ? meta("会话", `<a href="#session/${encodeURIComponent(r.session_id)}">${esc(r.session_id)} → 回放</a>`, true) : ""}
      ${r.owner_reason ? meta("归属依据", `AI 判定「${ROLE[r.owner_role] || r.owner_role || ""}」：${r.owner_reason}`) : ""}</div>
    ${steps.length || Object.keys(probes).length ? `<div class="cd-cols">
      ${steps.length ? `<div><div class="cd-lab">复现步骤</div><ol>${steps.map(s => `<li>${esc(s)}</li>`).join("")}</ol></div>` : ""}
      ${Object.keys(probes).length ? `<div><div class="cd-lab">相关探针</div>${Object.entries(probes).map(([n, p]) => `<div style="font-size:12.5px;line-height:1.7"><span class="mono">${esc(n)}</span>${n in (cx.readings || {}) ? ` = <b class="mono">${esc(fmt(cx.readings[n]))}</b>` : ""} <span class="hint">${esc(p?.reflect || (p ? fmt(p) : ""))}</span></div>`).join("")}</div>` : ""}</div>` : ""}
    ${d.images.length || (r.evidence || []).length ? `<div><div class="cd-lab">证据</div>${evidenceHtml(r.evidence.map(e => /^\//.test(e) || !/\.(png|jpe?g|webp)$/i.test(e) ? e : (r.dir + "/" + e)))}</div>` : ""}
    ${clues.length ? `<details class="cd-clues" ${JC.cx.has(uid) ? "open" : ""} ontoggle="JC.cx[this.open ? 'add' : 'delete'](${jsq(uid)})"><summary>实现线索（本版本功能情报 · ${clues.length} 条${clues.some(c => c[1]) ? `，其中已知不一致 ${clues.filter(c => c[1]).length}` : ""}）<span style="font-weight:400">　整个功能的线索，不专属这条用例</span></summary>${clues.map(([t, inc]) => cdClue(t, inc)).join("")}</details>` : ""}
    ${inDrawer ? "" : jcRegTable(JC.r && (JC.r.issues || []).find(i => i.uid === uid))}
    ${test && (r.issue || it.jira) ? `<div class="row" style="margin:0">${r.issue && !it.jira ? `<button class="primary" onclick="jiraDraft(${jsq(uid)}, undefined, ${inDrawer ? "{push:true}" : "undefined"})">提 Jira</button>` : ""}${r.issue ? `<button onclick="jcEditIssue(${jsq(uid)}, ${!!inDrawer})">问题处理（归属 / 状态 / 备注）</button>` : ""}${it.jira ? `<span class="hint">Jira <b>${jiraA(it.jira)}</b> ${esc(it.jira_status || "")}</span>` : ""}</div>` : ""}
  </div>`;
}
// 人工接手：待补测（只测了一部分）QA 照「没测到的部分」补测；跳过（AI 没测）QA 手测。
// 通过 → 闭环（跳过的按通过算）；未通过（要写看到了什么）→ 按失败算，走提 Jira / 回归；确认不用测（要写原因）→ 原结论不变，闭环
function jcRetestHtml(uid, r, mode){
  const rt = r.retest, w = mode === "unc" ? "补测" : "手测";
  if(rt && !JC.rtEdit?.has(uid)) return `<div class="row" style="margin:8px 0 0;gap:8px"><span class="pill ${(RTV[rt.verdict] || [, "gray"])[1]}">${esc((RTV[rt.verdict] || [rt.verdict])[0])}</span>
    <span class="hint">${esc(rt.by || "")} · ${fmtT(rt.t)}${r.ai_verdict ? `（AI 原结论「${esc(VERD[r.ai_verdict]?.[0] || r.ai_verdict)}」，现按${esc(VERD[r.verdict]?.[0] || r.verdict)}算）` : ""}</span>${rt.note ? `<span style="white-space:pre-wrap">${esc(rt.note)}</span>` : ""}
    <a href="javascript:void 0" onclick="event.stopPropagation();jcRtEdit(${jsq(uid)}, true, this)">改人工结论</a></div>`;
  return `<div class="cd-rt" style="margin-top:8px" onclick="event.stopPropagation()"><textarea rows="2" style="width:100%;box-sizing:border-box" placeholder="${w}看到了什么（未通过必填）；确认不用测的写原因" oninput="(JC.rtNote||(JC.rtNote={}))[${esc(JSON.stringify(uid))}]=this.value">${esc(JC.rtNote?.[uid] || rt?.note || "")}</textarea>
    <div class="row" style="margin:6px 0 0"><button class="primary" onclick="jcRetest(${jsq(uid)}, 'pass', this)">${w}通过</button><button onclick="jcRetest(${jsq(uid)}, 'fail', this)">${w}未通过</button><button onclick="jcRetest(${jsq(uid)}, 'waive', this)">确认不用测</button>
    ${rt ? `<button onclick="jcRtEdit(${jsq(uid)}, false, this)">取消</button>` : ""}<span class="hint">未通过的按「失败」进问题处理，可提 Jira</span></div></div>`;
}
async function jcRetest(uid, verdict, btn){
  const note = btn.closest(".cd-rt").querySelector("textarea").value.trim();
  if(verdict === "fail" && !note) return toast("未通过要写清看到了什么", "bad");
  if(verdict === "waive" && !note) return toast("确认不用测要写原因", "bad");
  const r = await POST("/api/ledger/retest", {uid, verdict, note, project: JC.r?.job?.project}); if(!r.ok) return;
  JC.rtEdit?.delete(uid); if(JC.rtNote) delete JC.rtNote[uid]; delete JC.det[uid];
  toast((verdict === "fail" ? "已记人工测未通过，这条按失败进问题处理" : `已记「${RTV[verdict][0]}」，这条闭环了`) + ((r.settled || []).length ? "；任务没闭环项了，转「已完成」" : ""), verdict === "fail" ? "" : "ok", 6000);
  if(btn.closest("#drawer")){ await route(); jcOpen(uid); } else route();
}
function jcRtEdit(uid, on, el){ JC.rtEdit[on ? "add" : "delete"](uid); jcRender(); if(el.closest("#drawer")) jcOpen(uid); }
// 一条实现线索：「标题——需求：…；配置：…；代码：…」拆成标题 + 分来源逐行；Python dict 形式的 {'value': X, 'ref': Y} 收成「X（Y）」
const CLUE_SRC = "需求|配置|代码|文档|实现|工单|原作|设计";
function cdClue(t, inc){
  t = String(t).replace(/\{\s*['"]value['"]\s*:\s*(['"])([\s\S]*?)\1\s*,\s*['"]ref['"]\s*:\s*(['"])([\s\S]*?)\3\s*\}/g, (m, q, v, q2, ref) => `${v}（${ref}）`);
  const i = t.indexOf("——"), title = i > 0 ? t.slice(0, i) : "", body = i > 0 ? t.slice(i + 2) : t;
  const segs = body.split(new RegExp(`[；;]\\s*(?=(?:${CLUE_SRC})[：:])`)).map(x => x.match(new RegExp(`^(${CLUE_SRC})[：:]\\s*([\\s\\S]*)$`)) || [null, "", x]);
  const structured = segs.some(m => m[1]);
  return `<div class="cd-clue">${title || inc ? `<div class="t">${inc ? '<span class="pill warn" style="font-size:10.5px">已知不一致</span>' : ""}${esc(title)}</div>` : ""}
    ${structured ? segs.map(([, k, v]) => k ? `<div class="seg"><b>${esc(k)}</b><span>${esc(v)}</span></div>` : `<div>${esc(v)}</div>`).join("") : `<div>${esc(body)}</div>`}</div>`;
}
function jcEditIssue(uid, inDrawer){
  const row = JC.det[uid]?.row; if(!row) return;
  ledgerDetail(0, [row], inDrawer ? {push: true} : undefined);
}
function regressOfCard(r){
  const rs = r.regress_of || []; if(!rs.length) return "";
  return `<div class="card" style="margin-bottom:12px"><h2>回归的 Jira 问题${r.jira ? `<span class="sp"></span><button onclick="jiraSync(${jsq(r.job.project)})">回写 Jira</button>` : ""}</h2>
    <table><tr><th>Jira</th><th>Jira 状态</th><th>处理状态</th><th>修复方回复</th><th>最近回归</th></tr>${rs.map(x => { const it = x.issue || {}, last = (it.regress || []).filter(g => g.job_id === r.job.id).slice(-1)[0], ns = x.fix_notes || it.fix_notes || [];
      return `<tr><td><b>${jiraA(x.jira)}</b><div class="subid">${esc(x.uid)}</div></td><td>${esc(it.jira_status || "")}</td><td>${ipill(it.status)}</td>
        <td style="max-width:420px">${ns.length ? `<details data-det="rfix-${esc(x.uid)}"><summary class="hint" style="cursor:pointer">${ns.length} 条 · ${esc(ns[ns.length - 1].author_name || ns[ns.length - 1].author || "")}</summary>${fixNotesHtml(ns)}</details>` : '<span class="hint">无</span>'}</td>
        <td>${last ? `${vpill(last.verdict)} <span class="hint">${esc(last.action || "")}</span>` : '<span class="hint">还没结论</span>'}</td></tr>`; }).join("")}</table></div>`;
}

/* ======================================================== 功能库（基础说明书） */
const BASIS = {confirmed:["已确认","#1757ac","有确认人，可以判通过 / 失败"], config:["来自配置表","#338ced","期望取自配置表，先读出实际表值再比，判「一致 / 不一致」"], port:["原作核实","#5b8def","移植功能回原作核实过，判「与原作一致 / 不一致」"], impl:["实现基线","#6aa5ef","以当前实现为准（代码出处），判「与实现一致 / 不一致」，是回归口径、不证明需求对"], explore:["探索","#84b9f3","没有确认过的期望，只记录观察到什么，不判对错"]};
// 不一致分类：阻塞类（conflict 交策划、impl_issue 交程序）计入红色「不一致」、阻塞定稿；其余各有去处（与 profile.py INCONSISTENCY_KINDS 一致）
const INC_KIND = {conflict:["需策划定夺","bad","文档 / 工单比实现新（可能没做完）、工单问题没答复、与原作不同又没说明要改"],
  impl_issue:["实现存疑","bad","实现自相矛盾、疑似测试残留 / 临时写法、配置填了代码又写死兜底，交程序确认"],
  defaulted:["默认结论","gray","文档 / 工单和实现说法不同，但工单已关闭 / 已验收：按仓库里现成的一方（代码或配置）走，只知会；不同意在「待确认」里否决"],
  doc_outdated:["文档过时","gray","文档 / 工单早于实现的改动，以实现为准，仅备注两边说法"], stale_doc:["说明书过期","gray","device-qa 自己的老说明书 / app_map 口径过期，用例测通后随基础说明书合入更新"],
  config_unused:["配置冗余","gray","配置表有、代码不读或数据形态异常，交程序确认是否清理"], note:["备注","gray","三方其实一致，或只是配置表没有对应字段，仅作背景"]};
const incKindOf = x => INC_KIND[x.kind] ? x.kind : "conflict";
const INC_BLOCK = new Set(["conflict", "impl_issue"]), incBlocking = x => INC_BLOCK.has(incKindOf(x));
const OWNER_CN = {planner:"策划", dev:"程序", qa:"QA"};
function incOtherPill(counts, small){
  const ks = Object.keys(INC_KIND).filter(k => !INC_BLOCK.has(k) && (counts || {})[k]); if(!ks.length) return "";
  const n = ks.reduce((a, k) => a + counts[k], 0);
  return `<span class="pill gray"${small ? ' style="font-size:11px"' : ""} title="不阻塞定稿，已分流：${ks.map(k => `${INC_KIND[k][0]} ${counts[k]}（${INC_KIND[k][2]}）`).join("\n")}">已分流 ${n}</span>`;
}
const FBASIS = {confirmed:["已确认","ok"], config:["配置表","pill"], port:["原作核实","pill"], impl:["实现基线","pill"], unconfirmed:["待确认","warn"], plain:["未标来源","warn"]};
const FIELD_NAMES = {docs:"需求来源", entry:"入口", switch_source:"开关来源", open_condition:"开启条件", rules:"规则", rewards:"奖励", group_rule:"分组规则",
  config_tables:"配置表", server_config_fields:"服务端配置字段", setup:"造数步骤（GM / 改时间）", probes:"数值探针", observe_logs:"日志关键字", bi:"BI 埋点",
  known_limits:"已知限制", inconsistencies:"需求 / 配置 / 表现不一致", states:"状态", screens:"界面", hall_entries:"大厅入口", gm_categories:"GM 分类",
  common_setup:"通用造数", feature_index:"功能索引", config_table_index:"配置表索引"};
const IN = {project: "", tab: "features", q: "", only: "", ikind: "", data: null};
async function showIntel(project, feature){
  const el = $("#v-intel");
  const pr = await GET("/api/profiles"); if(!pr.ok) return;
  const projs = (pr.projects || []).filter(p => !p.error).map(p => p.name);
  IN.project = project || IN.project || localStorage.getItem("dqa.project") || projs[0] || "";
  if(!IN.project){ el.innerHTML = `<div class="empty">没有可用的项目配置。到「系统设置 → 全局设置」添加配置目录或配置仓库。</div>`; return; }
  localStorage.setItem("dqa.project", IN.project);
  if(feature) return showIntelFeature(IN.project, feature);
  el.innerHTML = `<div class="page-head"><h1>功能库</h1>
      <select id="inProj" onchange="location.hash='#intel/'+encodeURIComponent(this.value)">${projs.map(p => `<option ${p === IN.project ? "selected" : ""}>${esc(p)}</option>`).join("")}</select>
      <span class="hint">基础功能说明书与测试覆盖</span><span class="sp"></span>
      <a href="#settings/features" onclick="FE.project=${jsq(IN.project)}">编辑说明书 →</a></div>
    <div id="inBody"><div class="empty">加载中…</div></div>`;
  const r = await GET("/api/intel?project=" + encodeURIComponent(IN.project)); if(!r.ok) return; IN.data = r;
  renderIntel();
}
function basisBar(b, h=10){
  const tot = Object.values(b || {}).reduce((a, x) => a + x, 0); if(!tot) return `<div class="sbar" style="height:${h}px"></div>`;
  return `<div class="sbar" style="height:${h}px">${Object.keys(BASIS).filter(k => b[k]).map(k => `<span style="width:${b[k] / tot * 100}%;background:${BASIS[k][1]}"></span>`).join("")}</div>`;
}
function renderIntel(){
  const d = IN.data, t = d.totals;
  const incBy = {}; d.inconsistencies.filter(x => incBlocking(x) && !x.resolved).forEach(x => incBy[x.feature] = (incBy[x.feature] || 0) + 1);
  const penBy = {}; d.pending.forEach(x => penBy[x.feature] = (penBy[x.feature] || 0) + 1);
  const nConf = Object.values(incBy).reduce((a, x) => a + x, 0), nOther = d.inconsistencies.length - nConf;
  const covRate = t.test_points ? t.tested / t.test_points : null;
  $("#inBody").innerHTML = `
    <div class="kpis">
      <div class="kpi"><div class="l">功能说明书</div><div class="v">${t.features}</div><div class="s">含全局导航 app_map</div></div>
      <div class="kpi"><div class="l">测试点</div><div class="v">${t.test_points}</div><div class="s">已确认 ${t.basis.confirmed || 0} · 配置表 ${t.basis.config || 0} · 实现 ${t.basis.impl || 0} · 探索 ${t.basis.explore || 0}</div>${basisBar(t.basis, 6)}</div>
      <div class="kpi"><div class="l">测试覆盖</div><div class="v">${pct(covRate)}</div><div class="s">已测 ${t.tested} / ${t.test_points}</div>${t.test_points ? `<div class="sbar" style="height:6px">${VORDER.filter(v => t.last[v]).map(v => `<span style="width:${t.last[v] / t.test_points * 100}%;background:${vcol(v)}"></span>`).join("")}</div>` : ""}</div>
      <div class="kpi"><div class="l">待确认</div><div class="v" style="${d.pending.length || nConf ? "color:var(--warn)" : ""}">${d.pending.length + nConf}</div><div class="s">期望字段 ${d.pending.length} · 不一致 ${nConf}${nOther ? ` · 另 ${nOther} 条已分流` : ""}</div></div>
    </div>
    <div class="card"><div class="subtabs" id="inTabs"></div>
      <div class="row" id="inTools"></div><div id="inList"></div></div>`;
  renderIntelTab(incBy, penBy);
}
function renderIntelTab(incBy, penBy){
  const d = IN.data;
  if(!incBy){ incBy = {}; d.inconsistencies.filter(x => incBlocking(x) && !x.resolved).forEach(x => incBy[x.feature] = (incBy[x.feature] || 0) + 1); penBy = {}; d.pending.forEach(x => penBy[x.feature] = (penBy[x.feature] || 0) + 1); }
  const tabs = [["features", `功能一览（${d.features.filter(f => !f.is_map).length}）`], ["pending", `待确认清单（${d.pending.length}）`], ["incons", `不一致清单（${d.inconsistencies.filter(incBlocking).length}${d.inconsistencies.some(x => !incBlocking(x)) ? ` + 已分流 ${d.inconsistencies.filter(x => !incBlocking(x)).length}` : ""}）`], ["map", "导航地图"]];
  $("#inTabs").innerHTML = tabs.map(([k, n]) => `<button class="${k === IN.tab ? "on" : ""}" onclick="IN.tab='${k}';renderIntelTab()">${n}</button>`).join("");
  $("#inTools").innerHTML = IN.tab === "map" ? "" : `<input type="text" id="inQ" class="grow" placeholder="搜索功能名、标题、字段、内容…" value="${esc(IN.q)}" oninput="IN.q=this.value;renderIntelTab()">` +
    (IN.tab === "features" ? `<select onchange="IN.only=this.value;renderIntelTab()"><option value="">全部功能</option><option value="untested" ${IN.only === "untested" ? "selected" : ""}>还有没测的</option><option value="problem" ${IN.only === "problem" ? "selected" : ""}>测出了问题</option><option value="incons" ${IN.only === "incons" ? "selected" : ""}>有不一致</option></select>` : "") +
    (IN.tab === "incons" ? `<select onchange="IN.ikind=this.value;renderIntelTab()"><option value="">全部分类</option>${Object.keys(INC_KIND).map(k => `<option value="${k}" ${IN.ikind === k ? "selected" : ""}>${INC_KIND[k][0]}</option>`).join("")}</select>` : "");
  const q = IN.q.toLowerCase(), match = o => !q || JSON.stringify(o).toLowerCase().includes(q);
  const L = $("#inList");
  if(IN.tab === "features"){
    let fs = d.features.filter(f => !f.is_map && match(f));
    if(IN.only === "untested") fs = fs.filter(f => f.coverage && f.coverage.tested < f.coverage.total);
    if(IN.only === "problem") fs = fs.filter(f => f.coverage && PROBLEM.some(v => f.coverage.last[v]));
    if(IN.only === "incons") fs = fs.filter(f => incBy[f.name]);
    L.innerHTML = fs.length ? `<div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(300px,1fr))">${fs.map(f => {
      const bTip = `已确认 ${f.tp_basis.confirmed || 0} · 配置表 ${f.tp_basis.config || 0} · 实现 ${f.tp_basis.impl || 0} · 探索 ${f.tp_basis.explore || 0}`;
      return f.error ? `<div class="card"><b>${esc(f.name)}</b><div style="color:var(--bad)">${esc(f.error)}</div></div>` : `
      <div class="card" style="cursor:pointer" onclick="location.hash='#intel/${encodeURIComponent(IN.project)}/${encodeURIComponent(f.name)}'">
        <div class="row" style="margin:0 0 4px"><b style="flex:1">${esc(f.title || f.name)}</b>${f.status === "confirmed" ? `<span class="pill ok">已确认</span>` : ""}</div>
        <div class="subid" style="margin-bottom:6px">${esc(f.name)}${f.updated_in ? ` · 已合入到 ${esc(f.updated_in)}` : ""}</div>
        <div class="hint" style="height:2.9em;overflow:hidden;margin-bottom:8px" title="${esc(dedupeDoc(f.doc))}">${esc(dedupeDoc(f.doc))}</div>
        <div class="row" style="margin:2px 0" title="${bTip}"><span class="hint">覆盖 ${f.coverage.tested} / ${f.coverage.total}</span><span style="flex:1"><div class="sbar">${VORDER.filter(v => f.coverage.last[v]).map(v => `<span style="width:${f.coverage.last[v] / Math.max(1, f.coverage.total) * 100}%;background:${vcol(v)}"></span>`).join("")}</div></span></div>
        <div class="hint" style="font-size:11.5px;margin-top:2px">${bTip}</div>
        <div class="row" style="margin:6px 0 0">${penBy[f.name] ? `<span class="pill warn">待确认 ${penBy[f.name]}</span>` : ""}${incBy[f.name] ? `<span class="pill bad">不一致 ${incBy[f.name]}</span>` : ""}${incOtherPill(f.inconsistency_counts)}${PROBLEM.some(v => f.coverage.last[v]) ? `<span class="pill bad">测出问题 ${PROBLEM.reduce((s, v) => s + (f.coverage.last[v] || 0), 0)}</span>` : ""}${f.config_warnings.length ? `<span class="pill warn" title="${esc(f.config_warnings.join("\n"))}">配置表告警 ${f.config_warnings.length}</span>` : ""}</div>
      </div>`; }).join("")}</div>` : `<div class="empty">没有符合条件的功能</div>`;
  } else if(IN.tab === "pending"){
    const rows = d.pending.filter(match);
    L.innerHTML = rows.length ? `<div class="row" style="margin:2px 0 8px"><span class="hint">这些期望字段（开启条件、规则、数值、奖励…）还没有策划或 QA 确认（AI 仅作参考）</span>${helpBtn("内容来自需求文档或代码推断，不能直接据此判通过 / 失败。确认后到「系统设置 → 功能说明书」给字段填 confirmed_by。入口、造数、观察日志、BI 等操作类字段不在这里：它们跑一遍用例就知道对不对，不需要策划确认。")}</div>
      <table><tr><th>功能</th><th>字段</th><th>来源</th><th>出处</th></tr>${rows.map(x => `<tr class="click" onclick="location.hash='#intel/${encodeURIComponent(IN.project)}/${encodeURIComponent(x.feature)}'"><td>${esc(x.title || x.feature)}<div class="subid">${esc(x.feature)}</div></td><td>${esc(FIELD_NAMES[x.field] || x.field)}<div class="subid">${esc(x.field)}</div></td><td>${esc(x.source || "")}</td><td>${linkify(x.ref)}</td></tr>`).join("")}</table>` : `<div class="empty">没有待确认的字段</div>`;
  } else if(IN.tab === "incons"){
    const order = Object.keys(INC_KIND);
    const rows = d.inconsistencies.filter(x => match(x) && (!IN.ikind || incKindOf(x) === IN.ikind)).sort((a, b) => order.indexOf(incKindOf(a)) - order.indexOf(incKindOf(b)));
    L.innerHTML = rows.length ? `<div class="row" style="margin:2px 0 8px"><span class="hint">需求、配置表、游戏表现三方对不上的地方。只有「需策划定夺」交策划，不自行定对错；其余分类已分流给工具 / 程序，或只是背景说明</span></div>
      <table><tr><th style="width:200px">功能</th><th style="width:96px">分类</th><th>不一致</th></tr>${rows.map(x => { const k = incKindOf(x); return `<tr class="click" onclick="location.hash='#intel/${encodeURIComponent(IN.project)}/${encodeURIComponent(x.feature)}'"><td>${esc(x.title || x.feature)}<div class="subid">${esc(x.feature)}</div></td><td><span class="pill ${INC_KIND[k][1]}" title="${esc(INC_KIND[k][2])}">${INC_KIND[k][0]}</span>${x.item && typeof x.item === "object" && INC_KIND[x.item.kind] ? "" : `<div class="subid">未标分类</div>`}</td><td>${renderVal(x.item)}</td></tr>`; }).join("")}</table>` : `<div class="empty">没有不一致</div>`;
  } else {
    const m = d.features.find(f => f.is_map);
    L.innerHTML = m ? `<div class="empty">加载导航地图…</div>` : `<div class="empty">这个项目还没有 app_map（全局导航：界面、入口、GM 分类、探针）</div>`;
    if(m) GET(`/api/intel/feature?project=${encodeURIComponent(IN.project)}&name=app_map`).then(r => { if(r.ok) L.innerHTML = fieldsHtml(r.brief); });
  }
}
const linkify = s => { s = String(s ?? ""); return esc(s).replace(/(https?:\/\/[^\s"'<>，。；]+)/g, '<a href="$1" target="_blank" rel="noopener">$1</a>'); };
// 说明书摘要去重：多次升级时会把同一句「12-10 按 … 升级」追加好几遍，只留第一次出现的句子
function dedupeDoc(doc){
  const seen = new Set();
  return String(doc || "").split(/(?<=[。；！？])\s*/).filter(x => { const k = x.trim(); if(!k) return false; if(seen.has(k)) return false; seen.add(k); return true; }).join("");
}
function renderVal(v, depth=0){
  if(v == null || v === "") return '<span class="hint">—</span>';
  if(typeof v !== "object") return `<span style="white-space:pre-wrap">${linkify(v)}</span>`;
  if(Array.isArray(v)){
    if(v.every(x => typeof x !== "object") && v.join("").length < 80 && v.length <= 6) return v.map(x => `<span class="pill gray mono" style="margin:1px">${esc(x)}</span>`).join(" ");
    return `<ul style="margin:2px 0;padding-left:18px">${v.map(x => `<li style="margin:2px 0">${renderVal(x, depth + 1)}</li>`).join("")}</ul>`;
  }
  if(depth > 3) return `<pre>${esc(J(v))}</pre>`;
  return `<div class="kv" style="margin:2px 0">${Object.entries(v).map(([k, x]) => `<div>${esc(FIELD_NAMES[k] || ({gm:"GM", why:"目的", time:"改时间", note:"备注", table:"表", where:"条件", field:"字段", relation:"关系", from_config:"取自配置", ui:"界面节点", probe:"探针", log:"日志", value:"值"})[k] || k)}</div><div>${renderVal(x, depth + 1)}</div>`).join("")}</div>`;
}
function fieldsHtml(b){
  const fields = b.fields || {};
  const keys = Object.keys(fields).filter(k => !k.endsWith("_doc"));
  return keys.map(k => { const f = fields[k] || {}, [bn, bk] = FBASIS[f.basis] || [f.basis || "", "gray"]; const doc = fields[k + "_doc"];
    return `<div style="padding:10px 0;border-bottom:1px solid var(--line2)">
      <div class="row" style="margin:0 0 4px"><b>${esc(FIELD_NAMES[k] || k)}</b><span class="hint mono">${esc(k)}</span><span class="pill ${bk}">${esc(bn)}</span>${f.confirmed_by ? `<span class="hint">确认人：${esc(f.confirmed_by)}</span>` : ""}${f.source ? `<span class="hint">来源：${esc(f.source)}</span>` : ""}${f.ref ? `<span class="hint">出处：${linkify(f.ref)}</span>` : ""}</div>
      ${doc?.value ? `<div class="hint" style="margin-bottom:4px">${linkify(doc.value)}</div>` : ""}
      <div>${renderVal(f.value)}</div></div>`; }).join("") || `<div class="empty">没有字段</div>`;
}
async function showIntelFeature(project, name){
  const el = $("#v-intel"); el.innerHTML = `<div class="empty">加载 ${esc(name)}…</div>`;
  const r = await GET(`/api/intel/feature?project=${encodeURIComponent(project)}&name=${encodeURIComponent(name)}`); if(!r.ok) return;
  const b = r.brief, tps = b.test_points || [];
  const tested = tps.filter(t => isTested(t.coverage?.last)).length;
  el.innerHTML = `
    <div class="row" style="margin:0 0 10px"><a href="#intel/${encodeURIComponent(project)}">← ${esc(project)} 功能库</a><span class="sp" style="flex:1"></span>
      <a href="#ledger" onclick="LG.f={project:${jsq(project)},feature:${jsq(b.name)}}">这个功能的测试台账</a><a href="#settings/features" onclick="FE.project=${jsq(project)};FE.name=${jsq(b.name)}">编辑说明书</a></div>
    <div class="card" style="margin-bottom:12px"><div class="row" style="margin:0"><b style="font-size:16px">${esc(b.title || b.name)}</b><span class="pill ${b.status === "confirmed" ? "ok" : "gray"}">${esc(b.status || "草稿")}</span><span class="hint mono">${esc(b.name)}</span></div>
      <div style="margin-top:6px;white-space:pre-wrap">${linkify(b.doc || "")}</div>
      <div class="row" style="margin-top:10px"><span class="pill ok">已确认字段 ${(b.confirmed || []).length}</span><span class="pill">配置表字段 ${(b.config || []).length}</span><span class="pill warn">待确认字段 ${(b.unconfirmed || []).length}</span>
        <span class="pill gray">测试点 ${tps.length}，已测 ${tested}</span>${(b.config_warnings || []).length ? `<span class="pill bad" title="${esc(b.config_warnings.join("\n"))}">配置表引用问题 ${b.config_warnings.length}</span>` : ""}</div>
      ${(b.config_warnings || []).length ? `<div class="hint" style="color:var(--bad);margin-top:6px">${b.config_warnings.map(esc).join("<br>")}</div>` : ""}</div>
    <div class="card" style="margin-bottom:12px"><h2>测试点<span class="sp"></span><span class="legend">${Object.entries(BASIS).map(([k, [n, c]]) => `<span><b style="background:${c}"></b>${n}</span>`).join("")}</span></h2>
      ${tps.length ? `<div class="tpl">${tps.map((t, i) => { const c = t.coverage || {}; const [bn, bc] = BASIS[t.basis] || [t.basis, "#999"];
        const sec = (label, v, cls = "") => v == null || v === "" || (Array.isArray(v) && !v.length) ? "" : `<div class="tp-l">${label}</div><div class="tp-v ${cls}">${renderVal(v)}</div>`;
        return `<div class="tp"><div class="tp-h"><span class="tp-n">${i + 1}</span><div class="tp-t"><b>${esc(t.title)}</b>
            <div class="tp-sub"><span class="vp"><i style="background:${bc}"></i>${esc(bn)}</span>${t.confirmed_by ? `<span class="hint">确认人 ${esc(t.confirmed_by)}</span>` : ""}<span class="subid">${esc(t.id)}${t.kind ? " · " + esc(t.kind) : ""}</span></div>
            ${t.note ? `<div class="hint" style="margin-top:3px">${linkify(t.note)}</div>` : ""}</div>
          <div class="tp-r">${c.last ? `${vpill(c.last.verdict)}<div class="hint">${fmtT(c.last.t)}${c.last.app_version ? " · " + esc(c.last.app_version) : ""}</div>${historyDots(c.history)} <a class="hint" href="#session/${encodeURIComponent(c.last.session_id)}">回放</a>` : '<span class="pill gray">未测</span>'}</div></div>
          ${(b2 => b2 ? `<div class="tp-b">${b2}</div>` : "")(sec("造数", t.setup) + sec("操作", t.steps) + sec("观察", t.observe) + sec("期望", t.expect, "tp-exp"))}</div>`; }).join("")}</div>` : `<div class="empty">没有测试点</div>`}</div>
    <div class="card"><h2>功能情报</h2>${fieldsHtml(b)}</div>`;
}

/* ======================================================== 手动操作（人工测试 / 帮 AI 处理现场） */
const MS = {sid: null, serial: null, sessions: {}, tab: "state", auto: null, shotBusy: false, tree: [], gms: [], snaps: {}, collapsed: false, _builtSid: "__init__"};
function mToggleLeft(force){
  MS.collapsed = typeof force === "boolean" ? force : !MS.collapsed;
  $("#mGrid")?.classList.toggle("collapsed", MS.collapsed);
  $("#mTopBar")?.classList.toggle("on", MS.collapsed);
}
function mUpdateTopBar(){
  const bar = $("#mTopBar"); if(!bar) return;
  const list = Object.values(MS.sessions);
  const cur = MS.sessions[MS.sid];
  bar.innerHTML = `<button onclick="mToggleLeft(false)">▸ 展开设备与开会话</button>
    ${list.length ? `<span class="hint">当前会话：</span><select onchange="MS.sid=this.value;mRenderSess();mRenderTab()">${list.map(s => `<option value="${esc(s.session_id)}" ${s.session_id === MS.sid ? "selected" : ""}>${esc(s.project)} · ${esc(s.serial)}${s.test_account ? "（测试账号）" : ""}</option>`).join("")}</select>
      <a href="#session/${encodeURIComponent(MS.sid)}">实时监看</a>
      <button class="danger" onclick="mClose(${jsq(MS.sid)})">结束会话</button>`
      : `<span class="hint">当前没有会话，请展开左侧开启</span>`}
    <span class="sp" style="flex:1"></span>
    ${cur ? `<span class="pill ok">会话 ${esc(cur.session_id)}</span>` : ""}`;
}
async function showManual(){
  const el = $("#v-manual");
  if(!el.dataset.built){
    el.dataset.built = 1;
    el.innerHTML = `<div class="manual-bar" id="mTopBar"></div>
      <div class="manual ${MS.collapsed ? "collapsed" : ""}" id="mGrid">
      <div class="mcol mcol-left">
        <div class="card"><h2>项目<span class="sp"></span><button class="link" onclick="mToggleLeft(true)" title="收起左侧栏，给画面和调试区留更大空间">收起 ◂</button></h2><select id="mProject" style="width:100%" onchange="localStorage.setItem('dqa.project', this.value)"></select></div>
        <div class="card"><h2>设备<span class="sp"></span><button onclick="wifiPanel()" title="连接同一 WiFi 下的手机">无线连接</button><button onclick="mDevices()">刷新</button></h2><div id="mDevs" class="list"></div></div>
        <div class="card"><h2>开测试会话${helpBtn("控制台开的会话同样实时出现在监控室，执行者是「device-qa 控制台」。")}</h2>
          <div class="row"><label><input type="checkbox" id="mLaunch" checked>不在前台就拉起</label><label><input type="checkbox" id="mRelaunch">先杀进程再拉起</label></div>
          <div class="row"><label><input type="checkbox" id="mTest">设备上登录的是<b>测试账号</b>（允许写操作）</label></div>
          <div class="row"><input type="text" id="mNote" class="grow" placeholder="占用说明"></div>
          <div class="row"><button class="primary" id="mOpen" onclick="mOpenSession()">开会话</button><span class="hint" id="mOpenHint">设备：自动挑</span></div></div>
        <div class="card"><h2>本控制台的会话</h2><div id="mSess" class="list"></div></div>
      </div>
      <div class="mcol"><div class="card" style="flex:1;display:flex;flex-direction:column;min-height:520px">
        <h2>画面<span class="sp"></span><span id="mCoord" class="hint mono"></span></h2>
        <div class="row"><button onclick="mShot()">截图</button><label><input type="checkbox" id="mAuto" onchange="mToggleAuto()">自动刷新</label>
          <select id="mAutoMs"><option value="1000">1 秒</option><option value="2000" selected>2 秒</option><option value="4000">4 秒</option></select>
          <select id="mMode"><option value="bridge">游戏内截图</option><option value="system">系统截图</option></select>
          <label title="隐藏 GM 悬浮按钮并冻结画面后再截"><input type="checkbox" id="mStable">稳定截图</label><label><input type="checkbox" id="mAfter" checked>操作后自动截图</label></div>
        <div class="row"><button onclick="mKey(4)">返回</button><button onclick="mKey(3)">Home</button><input type="text" id="mTxt" class="grow" placeholder="向输入框输入 ASCII 文本"><button onclick="mText()">输入</button></div>
        <div id="stage"><div class="empty">开会话后点「截图」<br>在画面上<b>单击</b>＝系统点按，<b>按住拖动</b>＝滑动</div></div>
        <div class="hint" id="mShotMeta" style="margin-top:4px"></div></div></div>
      <div class="mcol"><div class="card" style="flex:1;display:flex;flex-direction:column;min-height:520px"><div class="subtabs" id="mTabs"></div><div id="mPanel" style="flex:1;overflow:auto"></div></div></div>
    </div>`;
  }
  const r = await tool("project_list", {}, {quiet: true});
  if(r.ok){ const keep = localStorage.getItem("dqa.project"); $("#mProject").innerHTML = (r.result.projects || []).filter(p => !p.error).map(p => `<option ${p.name === keep ? "selected" : ""} value="${esc(p.name)}">${esc(p.name)}（${esc(p.package)}）</option>`).join(""); }
  await Promise.all([mDevices(), mSync()]);
  mRenderTab();
  TIMERS.manual = setInterval(() => { if(document.visibilityState === "visible") mSync(); }, 6000);
}
async function mDevices(){
  const r = await tool("device_list", {check_lock: true}, {quiet: true}); if(!r.ok) return;
  $("#mDevs").innerHTML = (r.result.devices || []).map(d => `<div class="item ${d.serial === MS.serial ? "sel" : ""}" onclick="MS.serial = MS.serial === ${jsq(d.serial)} ? null : ${jsq(d.serial)};$('#mOpenHint').textContent='设备：'+(MS.serial||'自动挑');mDevices()">
    <div class="t">${esc(d.model || d.serial)} <span class="pill ${d.status === "free" ? "ok" : "warn"}">${esc(d.status)}</span></div><div class="hint">${connPill(d)}${esc(d.serial)}${d.owner ? " · 占用：" + esc(d.owner.project) : ""}</div>${sameAs(d)}</div>`).join("") || `<div class="hint">没有设备</div>`;
}
async function mSync(){
  const r = await tool("session_list", {}, {quiet: true}); if(!r.ok) return;
  const oldSig = Object.keys(MS.sessions).sort().join(",");
  MS.sessions = {}; (r.result.sessions || []).forEach(s => MS.sessions[s.session_id] = s);
  if(!MS.sessions[MS.sid]) MS.sid = Object.keys(MS.sessions)[0] || null;
  const newSig = Object.keys(MS.sessions).sort().join(",");
  mRenderSess();
  if(oldSig !== newSig) mRenderTab();
}
function mRenderSess(){
  $("#mSess").innerHTML = Object.values(MS.sessions).map(s => `<div class="item ${s.session_id === MS.sid ? "sel" : ""}" onclick="MS.sid=${jsq(s.session_id)};mRenderSess();mRenderTab()">
    <div class="t">${esc(s.project)} · ${esc(s.serial)}</div><div class="hint">${esc(s.session_id)}${s.test_account ? " · 测试账号" : ""} · <a href="#session/${encodeURIComponent(s.session_id)}" onclick="event.stopPropagation()">监看</a></div>
    <div class="row"><button class="danger" onclick="event.stopPropagation();mClose(${jsq(s.session_id)})">结束会话</button></div></div>`).join("") || `<span class="hint">没有</span>`;
  mUpdateTopBar();
}
async function mOpenSession(){
  const project = $("#mProject").value; if(!project) return toast("先选项目", "bad");
  if($("#mTest").checked && !(await uiConfirm("确认设备上登录的是测试账号？\n写操作（改存档 / 改时间 / 执行代码）会真实写入并上传服务器。", {title: "开启可写测试会话", okText: "确认开启"}))) return;
  const a = {project, launch: $("#mLaunch").checked, relaunch: $("#mRelaunch").checked, test_account: $("#mTest").checked, note: $("#mNote").value || "控制台手动操作"};
  if(MS.serial) a.serial = MS.serial;
  const b = $("#mOpen"); b.disabled = true; b.textContent = "连接中…（拉起游戏可能要几分钟）";
  const r = await tool("session_open", a); b.disabled = false; b.textContent = "开会话";
  if(!r.ok) return; MS.sid = r.result.session_id; toast(`已开会话 ${esc(MS.sid)}`, "ok"); await mSync(); mDevices(); mRenderTab(); mShot();
}
async function mClose(id){
  if(!(await uiConfirm("结束会话？会自动撤销冻结 / 隐藏 / 时间偏移 / BI 旁听，并释放设备。", {title: "结束会话", okText: "结束会话", danger: true}))) return;
  const r = await tool("session_close", {session_id: id}); if(!r.ok) return;
  mStopAuto(); const x = r.result;
  toast(`会话已结束。已撤销：${esc((x.restored || []).join("、") || "无")}` + ((x.irreversible || []).length ? `<br><b>撤销不了的写操作：</b>${esc(x.irreversible.join("；"))}` : ""), (x.irreversible || []).length ? "bad" : "ok", 12000);
  await mSync(); mDevices(); mRenderTab();
}
const mNeed = () => { if(!MS.sid){ toast("先开一个测试会话", "bad"); return false; } return true; };
async function mShot(){
  if(!MS.sid || MS.shotBusy) return; MS.shotBusy = true;
  try{
    const r = await tool("shot_take", {session_id: MS.sid, mode: $("#mMode").value, stable: $("#mStable").checked, scale: 0.5}, {quiet: !!MS.auto});
    if(!r.ok){ if(MS.auto){ mStopAuto(); toast("截图失败，已停止自动刷新：" + esc(r.error), "bad"); } return; }
    let img = $("#stage img");
    if(!img){ $("#stage").innerHTML = ""; img = document.createElement("img"); img.draggable = false; $("#stage").appendChild(img); mBind(img); }
    img.src = r.image; const m = r.result || {};
    $("#mShotMeta").innerHTML = `原图 ${esc(m.original || "?")} · ${esc(m.mode)} · ${new Date().toLocaleTimeString()} · <a href="${fileUrl(m.path || "")}" target="_blank">打开原图</a>`;
  } finally { MS.shotBusy = false; }
}
function mPos(img, e){ const b = img.getBoundingClientRect(), s = $("#stage").getBoundingClientRect(); return {x: Math.min(1, Math.max(0, (e.clientX - b.left) / b.width)), y: Math.min(1, Math.max(0, (e.clientY - b.top) / b.height)), px: e.clientX - s.left, py: e.clientY - s.top}; }
function mBind(img){
  let down = null;
  img.addEventListener("mousemove", e => { const p = mPos(img, e); $("#mCoord").textContent = `x ${p.x.toFixed(3)}  y ${p.y.toFixed(3)}`; });
  img.addEventListener("mouseleave", () => $("#mCoord").textContent = "");
  img.addEventListener("mousedown", e => { down = {...mPos(img, e), t: Date.now()}; e.preventDefault(); });
  img.addEventListener("mouseup", async e => {
    if(!down || !mNeed()) return; const up = mPos(img, e), d0 = down; down = null;
    const moved = Math.hypot(up.x - d0.x, up.y - d0.y) > 0.02; mMark(d0.px, d0.py); if(moved) mMark(up.px, up.py);
    const r = moved ? await tool("sys_swipe", {session_id: MS.sid, x0: +d0.x.toFixed(4), y0: +d0.y.toFixed(4), x1: +up.x.toFixed(4), y1: +up.y.toFixed(4), ms: Math.max(150, Math.min(2000, Date.now() - d0.t))})
                    : await tool("sys_tap", {session_id: MS.sid, x: +d0.x.toFixed(4), y: +d0.y.toFixed(4)});
    if(r.ok) mAfter();
  });
}
function mMark(x, y){ const m = document.createElement("div"); m.className = "mark"; m.style.left = x + "px"; m.style.top = y + "px"; $("#stage").appendChild(m); setTimeout(() => m.remove(), 1000); }
function mAfter(){ if($("#mAfter").checked && !MS.auto) setTimeout(mShot, 700); }
async function mKey(k){ if(!mNeed()) return; const r = await tool("sys_input", {session_id: MS.sid, keycode: k}); if(r.ok) mAfter(); }
async function mText(){ if(!mNeed()) return; const t = $("#mTxt").value; if(!t) return; const r = await tool("sys_input", {session_id: MS.sid, text: t}); if(r.ok){ $("#mTxt").value = ""; mAfter(); } }
function mToggleAuto(){ if($("#mAuto").checked){ if(!mNeed()){ $("#mAuto").checked = false; return; } const tick = async () => { await mShot(); if(MS.auto) MS.auto = setTimeout(tick, +$("#mAutoMs").value); }; MS.auto = setTimeout(tick, 0); TIMERS.mauto = MS.auto; } else mStopAuto(); }
function mStopAuto(){ clearTimeout(MS.auto); MS.auto = null; if($("#mAuto")) $("#mAuto").checked = false; }
const MTABS = [["state","状态"],["tree","UI 树"],["gm","GM"],["logs","日志"],["probes","数值 / 性能 / 时间"],["events","BI / 事件"],["storage","存档对比"],["config","配置表"],["tools","工具箱"]];
function mRenderTab(){
  $("#mTabs").innerHTML = MTABS.map(([k, n]) => `<button class="${k === MS.tab ? "on" : ""}" onclick="MS.tab='${k}';mRenderTab()">${n}</button>`).join("");
  const P = $("#mPanel"); if(!P) return;
  const need = `<div class="hint">这个面板需要会话：先在左侧开一个测试会话。</div>`;
  const sid = MS.sid;
  const H = {
    state: () => sid ? `<div class="row"><button class="primary" onclick="mOut('ui_state')">刷新状态</button><button onclick="mOut('qa_popups')">列弹窗</button><button onclick="mOut('qa_settle',{},true)">清场</button><button onclick="mOut('qa_doctor')">配置自检</button></div><div id="mo-state" class="out"></div>` : need,
    tree: () => sid ? `<div class="row"><input type="text" id="tT" class="grow" placeholder="父节点路径（空 = UI 根）"><input type="number" id="tD" value="3" min="1" max="12" style="width:56px"><label><input type="checkbox" id="tA" checked>只看激活</label><button class="primary" onclick="mTree()">列节点</button></div><div class="row"><input type="text" id="tF" class="grow" placeholder="按路径筛选" oninput="mTreeRender()"></div><div id="mo-tree"></div>` : need,
    gm: () => sid ? `<div class="row"><input type="text" id="gG" class="grow" placeholder="按分类 / 名字筛选（正则）"><button class="primary" onclick="mGm()">列 GM</button>${helpBtn("方法没有参数：先给同分类的属性赋值，再调方法。属性改动关会话时自动改回；方法造成的数值变化不可撤销。")}</div><div id="mo-gm"></div>` : need,
    logs: () => sid ? `<div class="row"><input type="text" id="lG" class="grow" placeholder="正则过滤"><button class="primary" onclick="mLogs(true)">从头读</button><button onclick="mLogs(false)">读新增</button><label><input type="checkbox" id="lA" onchange="clearInterval(TIMERS.mlog);if(this.checked)TIMERS.mlog=setInterval(()=>mLogs(false),2000)">追新</label></div><div id="mo-logs"></div>` : need,
    probes: () => sid ? `<div class="row"><button class="primary" onclick="mProbes()">读数值探针</button><input type="text" id="pF" class="grow" placeholder="合并读某功能的专属探针（功能名）"><button onclick="mOut('qa_perf')">性能采样</button></div>
      <div class="row"><button onclick="mOut('qa_time',{op:'status'})">服务器时间</button><input type="number" id="tS" placeholder="总偏移秒数（1 天 = 86400）" style="width:190px"><button onclick="mTime()">设偏移</button><button onclick="mOut('qa_time',{op:'reset'})">复原</button></div><div id="mo-probes"></div>` : need,
    events: () => sid ? `<div class="row"><select id="eK"><option value="bi">BI 埋点</option><option value="bus">SDK 事件总线</option></select><input type="text" id="eG" class="grow" placeholder="正则过滤"></div>
      <div class="row"><button class="primary" onclick="mEv('start')">开始旁听</button><button onclick="mEv('since')">取新增</button><button onclick="mEv('stop')">停止</button><input type="number" id="eS" value="10" style="width:56px">秒<button onclick="mEv('watch')">收集 N 秒</button></div><div id="mo-events"></div>` : need,
    storage: () => sid ? `<div class="row"><input type="text" id="sN" class="grow" placeholder="只看某个存档（可空）"><button class="primary" onclick="mSnap()">存快照</button><select id="sS">${(MS.snaps[sid] || []).map(x => `<option>${x}</option>`).join("") || "<option value=''>（无快照）</option>"}</select><button onclick="mDiff()">与快照对比</button></div><div id="mo-storage"></div>` : need,
    config: () => `<div class="row"><button class="primary" onclick="mTables()">列配置表</button><select id="cT" class="grow"></select></div><div class="row"><input type="text" id="cW" class="grow" placeholder='where，如 {"id":"1001"}'><input type="text" id="cF" placeholder="字段，逗号分隔"><input type="number" id="cL" value="50" style="width:60px"><button onclick="mRows()">查</button></div><div id="mo-config" style="overflow:auto"></div>`,
    tools: () => `<div class="row"><select id="tSel" class="grow" onchange="mToolForm()">${META.tools.map(t => `<option value="${t.name}">${esc(t.title)}（${t.name}）${t.read_only ? "" : " ·写"}</option>`).join("")}</select></div><div id="tDesc" class="hint"></div><div id="tArgs"></div><div class="row"><button class="primary" onclick="mRunTool()">执行</button></div><div id="mo-tools" class="out"></div>`,
  };
  const sidChanged = MS._builtSid !== sid;
  if(!P.dataset.built){
    P.dataset.built = 1;
    P.innerHTML = MTABS.map(([k]) => `<div class="mtab-pane" id="mp-${k}"></div>`).join("");
  }
  if(sidChanged){
    MS._builtSid = sid;
    MTABS.forEach(([k]) => {
      if(["config","tools"].includes(k) && $("#mp-" + k).dataset.init) return;
      $("#mp-" + k).innerHTML = H[k]();
      $("#mp-" + k).dataset.init = 1;
      if(k === "tools") mToolForm();
    });
  } else if(!$("#mp-" + MS.tab).dataset.init){
    $("#mp-" + MS.tab).innerHTML = H[MS.tab]();
    $("#mp-" + MS.tab).dataset.init = 1;
    if(MS.tab === "tools") mToolForm();
  }
  MTABS.forEach(([k]) => $("#mp-" + k)?.classList.toggle("on", k === MS.tab));
}
const moBox = () => $("#mo-" + MS.tab);
const mo = v => { const el = moBox(); if(el) el.innerHTML = `<pre>${esc(typeof v === "string" ? v : J(v))}</pre>`; };
async function mOut(name, a={}, after){ const r = await tool(name, {session_id: MS.sid, ...a}); if(r.ok){ mo(r.result); if(after) mAfter(); } }
async function mTree(target){
  if(target !== undefined) $("#tT").value = target;
  const a = {session_id: MS.sid, depth: +$("#tD").value || 3, active_only: $("#tA").checked}; if($("#tT").value) a.target = $("#tT").value;
  const r = await tool("ui_tree", a); if(!r.ok) return; MS.tree = r.result.nodes || []; mTreeRender();
  if(r.result.truncated) toast("节点太多被截断了：填父节点路径缩小范围");
}
function mTreeRender(){
  const f = ($("#tF").value || "").toLowerCase(); const rows = MS.tree.filter(n => !f || String(n.path).toLowerCase().includes(f));
  $("#mo-tree").innerHTML = `<div class="hint">${rows.length} / ${MS.tree.length} 个节点；「点」＝走游戏 UI 事件点击，「展开」＝以它为父节点再列</div>` + rows.map(n => { const p = String(n.path ?? n);
    return `<div class="node ${n.active === false ? "inactive" : ""}"><span class="p">${esc(p)}</span><button onclick="mClick(${jsq(p)})">点</button><button onclick="mTree(${jsq(p)})">展开</button></div>`; }).join("");
}
async function mClick(p){ const r = await tool("ui_click", {session_id: MS.sid, target: p}); if(r.ok){ toast("已点击 " + esc(p), "ok", 2500); mAfter(); } }
async function mGm(){
  const a = {session_id: MS.sid}; if($("#gG").value) a.grep = $("#gG").value;
  const r = await tool("gm_list", a); if(!r.ok) return; MS.gms = r.result.items || [];
  const cats = [...new Set(MS.gms.map(i => i.category))];
  $("#mo-gm").innerHTML = `<div class="hint">来源 ${esc(r.result.source)} · ${MS.gms.length} 项</div>` + cats.map(c => `<details open><summary><b>${esc(c)}</b></summary><table>${MS.gms.map((it, i) => [it, i]).filter(([it]) => it.category === c).map(([it, i]) => it.kind === "property"
    ? `<tr><td>${esc(it.name)}</td><td class="mono hint">${esc(it.type)}</td><td><input type="text" id="gv${i}" value="${esc(it.value ?? "")}" style="width:110px"> <button onclick="mGmSet(${i})">赋值</button></td></tr>`
    : `<tr><td>${esc(it.name)}</td><td class="hint">方法</td><td><button class="primary" onclick="mGmCall(${i})">调用</button></td></tr>`).join("")}</table></details>`).join("");
}
function mGmVal(it, raw){ const t = it.type || ""; if(/Int|Byte|Single|Double|Decimal/.test(t)) return Number(raw); if(t === "Boolean") return /^(true|1|是)$/i.test(raw); return raw; }
async function mGmSet(i){ const it = MS.gms[i]; const r = await tool("gm", {session_id: MS.sid, category: it.category, name: it.name, value: mGmVal(it, $("#gv" + i).value)}); if(r.ok) toast(`${esc(it.name)} 已赋值`, "ok", 2500); }
async function mGmCall(i){ const it = MS.gms[i]; if(!(await uiConfirm(`调用 GM 方法 ${it.category}/${it.name}？\n方法造成的数值变化不能自动撤销。`, {title: "调用 GM 方法", okText: "确认调用", danger: true}))) return; const r = await tool("gm", {session_id: MS.sid, category: it.category, name: it.name}); if(r.ok){ toast("已调用，结果多数在日志里", "ok"); mAfter(); } }
async function mLogs(fromStart){
  const a = {session_id: MS.sid, limit: 300}; if(fromStart) a.since = 0; if($("#lG")?.value) a.grep = $("#lG").value;
  const r = await tool("logs_read", a, {quiet: true}); if(!r.ok) return; const box = $("#mo-logs"); if(!box) return; if(fromStart) box.innerHTML = "";
  for(const l of r.result.logs || []){ const lv = String(l.type || l.level || "").toLowerCase(); const d = document.createElement("div"); d.className = "log " + (/err|exception|assert/.test(lv) ? "err" : /warn/.test(lv) ? "warn" : ""); d.textContent = `#${l.seq ?? ""} ${l.type || l.level || ""} ${l.msg ?? JSON.stringify(l)}`; box.appendChild(d); }
  $("#mPanel").scrollTop = $("#mPanel").scrollHeight;
}
async function mProbes(){ const a = {session_id: MS.sid}; if($("#pF").value) a.feature = $("#pF").value; const r = await tool("qa_probes", a); if(r.ok) $("#mo-probes").innerHTML = `<table>${Object.entries(r.result.values || {}).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="mono">${esc(typeof v === "object" ? JSON.stringify(v) : v)}</td></tr>`).join("")}</table>`; }
async function mTime(){ const v = $("#tS").value; if(v === "") return toast("填总偏移秒数", "bad"); if(!(await uiConfirm(`把游戏服务器时间设为 真实时间 + ${v} 秒？关会话会自动复原。`, {title: "设置时间偏移", okText: "确认偏移"}))) return; mOut("qa_time", {op: "shift", seconds: +v}); }
async function mEv(op){
  const a = {session_id: MS.sid, kind: $("#eK").value, op}; if($("#eG").value) a.grep = $("#eG").value; if(op === "watch") a.seconds = +$("#eS").value || 10;
  const r = await tool("qa_events", a); if(!r.ok) return; if(!r.result.events) return toast(esc(op) + " 完成", "ok", 2500);
  $("#mo-events").innerHTML = `<div class="hint">${r.result.count} 条</div><table>${r.result.events.map(e => `<tr><td>${esc(e.name ?? e.event ?? "")}</td><td class="mono">${esc(JSON.stringify(e))}</td></tr>`).join("")}</table>`;
}
async function mSnap(){ const a = {session_id: MS.sid, op: "snapshot"}; if($("#sN").value) a.name = $("#sN").value; const r = await tool("qa_storage", a); if(!r.ok) return; (MS.snaps[MS.sid] = MS.snaps[MS.sid] || []).unshift(r.result.snapshot_id);
  const s = $("#sS"); if(s) s.innerHTML = (MS.snaps[MS.sid] || []).map(x => `<option>${esc(x)}</option>`).join("");
  toast("已存快照 " + esc(r.result.snapshot_id), "ok", 2500); }
async function mDiff(){
  const id = $("#sS").value; if(!id) return toast("先存快照", "bad"); const a = {session_id: MS.sid, op: "diff", snapshot_id: id}; if($("#sN").value) a.name = $("#sN").value;
  const r = await tool("qa_storage", a); if(!r.ok) return; const x = r.result;
  $("#mo-storage").innerHTML = `<div class="hint">${x.count} 处变化</div>${x.numeric.length ? `<b>数值增减</b><table>${x.numeric.map(n => `<tr><td class="mono">${esc(n.path)}</td><td>${n.delta > 0 ? "+" : ""}${esc(n.delta)}</td></tr>`).join("")}</table>` : ""}<b>全部变化</b><table><tr><th>路径</th><th>旧</th><th>新</th></tr>${x.changes.map(c => `<tr><td class="mono">${esc(c.path)}</td><td class="mono">${esc(JSON.stringify(c.old))}</td><td class="mono">${esc(JSON.stringify(c.new))}</td></tr>`).join("")}</table>`;
}
async function mTables(){ const r = await tool("config_table", {project: $("#mProject").value}); if(!r.ok) return; $("#cT").innerHTML = (r.result.tables || []).map(t => `<option value="${esc(t.table ?? t)}">${esc(t.table ?? t)}${t.rows != null ? "（" + t.rows + " 行）" : ""}</option>`).join(""); }
async function mRows(){
  const a = {project: $("#mProject").value, table: $("#cT").value, limit: +$("#cL").value || 50}; if(!a.table) return toast("先列配置表并选一张", "bad");
  if($("#cW").value){ try{ a.where = JSON.parse($("#cW").value); }catch(e){ return toast("where 不是合法 JSON", "bad"); } }
  if($("#cF").value) a.fields = $("#cF").value.split(/[,，]/).map(s => s.trim()).filter(Boolean);
  const r = await tool("config_table", a); if(!r.ok) return; const rows = r.result.rows || [];
  if(!rows.length || typeof rows[0] !== "object") return mo(r.result);
  const cols = [...new Set(rows.flatMap(Object.keys))];
  $("#mo-config").innerHTML = `<table><tr>${cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr>${rows.map(rw => `<tr>${cols.map(c => `<td class="mono">${esc(typeof rw[c] === "object" ? JSON.stringify(rw[c]) : rw[c])}</td>`).join("")}</tr>`).join("")}</table>`;
}
function mToolForm(){
  const t = META.tools.find(x => x.name === $("#tSel").value); if(!t) return; $("#tDesc").textContent = t.description;
  const props = t.schema.properties || {}, req = t.schema.required || [];
  $("#tArgs").innerHTML = Object.entries(props).filter(([k]) => k !== "session_id").map(([k, p]) => {
    let inp;
    if(p.enum) inp = `<select data-k="${k}" data-t="string">${req.includes(k) ? "" : "<option value=''>（默认）</option>"}${p.enum.map(v => `<option>${esc(v)}</option>`).join("")}</select>`;
    else if(p.type === "boolean") inp = `<select data-k="${k}" data-t="boolean"><option value="">（默认）</option><option>true</option><option>false</option></select>`;
    else if(p.type === "object" || p.type === "array" || !p.type) inp = `<input type="text" class="grow" data-k="${k}" data-t="json" placeholder="JSON">`;
    else inp = `<input class="grow" type="${p.type === "string" ? "text" : "number"}" data-k="${k}" data-t="${p.type}">`;
    return `<div class="row"><span class="mono" style="min-width:110px">${esc(k)}${req.includes(k) ? " *" : ""}</span>${inp}<span class="hint" style="flex-basis:100%">${esc(p.description || "")}</span></div>`;
  }).join("") || `<div class="hint">没有参数</div>`;
}
async function mRunTool(){
  const t = META.tools.find(x => x.name === $("#tSel").value), a = {};
  if((t.schema.required || []).includes("session_id")){ if(!mNeed()) return; a.session_id = MS.sid; }
  for(const el of $$("#tArgs [data-k]")){ const v = el.value; if(v === "") continue; const ty = el.dataset.t;
    try{ a[el.dataset.k] = ty === "json" ? JSON.parse(v) : ty === "boolean" ? v === "true" : (ty === "number" || ty === "integer") ? Number(v) : v; }catch(e){ return toast(`${esc(el.dataset.k)} 不是合法 JSON`, "bad"); } }
  if(!t.read_only && !(await uiConfirm(`执行「${t.title}」？参数：\n${J(a)}`, {title: "执行写操作工具", okText: "确认执行", danger: true}))) return;
  const r = await tool(t.name, a);
  if(r.image){ moBox().innerHTML = `<img src="${r.image}" style="max-width:100%">`; return; }
  mo(r.ok ? r.result : r);
}

/* ======================================================== 设置 */
const SETTABS = [["global","全局设置"],["jira","Jira 对接"],["profiles","项目配置"],["features","功能说明书"],["repos","配置仓库"],["data","数据同步"],["mcp","MCP 接入"]];
function showSettings(sub){
  $("#v-settings").innerHTML = `<div class="setgrid"><div class="card sidenav">${SETTABS.map(([k, n]) => `<a href="#settings/${k}" class="${k === sub ? "on" : ""}">${n}</a>`).join("")}
      <div class="hint" style="padding:10px">这里的设置对之后新开的 AI 会话同样生效：AI 的 MCP 进程和控制台读的是同一份配置文件。</div></div><div id="setBody"></div></div>`;
  ({global: setGlobal, jira: setJira, profiles: setProfiles, features: setFeatures, repos: setRepos, data: setData, mcp: setMcp})[sub] ? ({global: setGlobal, jira: setJira, profiles: setProfiles, features: setFeatures, repos: setRepos, data: setData, mcp: setMcp})[sub]() : setGlobal();
}
async function setGlobal(){
  const r = await GET("/api/settings"); if(!r.ok) return;
  const SRC = {env:["环境变量","warn"], file:["已保存","ok"], default:["默认值","gray"]};
  $("#setBody").innerHTML = `<div class="card"><h2>全局设置<span class="sp"></span><span class="hint mono">${esc(r.path)}</span></h2>
    ${r.items.filter(it => !/^(jira|data)_/.test(it.key)).map(it => { const v = it.value, dis = it.source === "env" ? "disabled" : "";
      let inp;
      if(it.type === "paths") inp = `<textarea rows="3" data-k="${it.key}" ${dis} placeholder="每行一个目录">${esc((v || []).join("\n"))}</textarea>`;
      else if(it.type === "bool") inp = `<label><input type="checkbox" data-k="${it.key}" ${v ? "checked" : ""} ${dis}>开启</label>`;
      else inp = `<input type="${it.type === "int" || it.type === "float" ? "number" : "text"}" step="${it.type === "float" ? "0.5" : "1"}" data-k="${it.key}" value="${esc(v ?? "")}" ${dis} placeholder="${esc(it.default === "" ? "留空 = 默认" : it.default)}">`;
      return `<div class="field"><div><div class="fl">${esc(it.title)}</div><div class="fd mono">${esc(it.key)} · ${esc(it.env)}</div></div>
        <div>${inp}<div class="fd" style="margin-top:4px">${esc(it.desc)}</div><div class="row" style="margin:4px 0 0"><span class="pill ${SRC[it.source][1]}">${SRC[it.source][0]}</span><span class="hint">生效：${esc(it.applies)}</span>${it.source === "env" ? `<span class="hint">被环境变量 ${esc(it.env)} 覆盖，这里改不了</span>` : ""}${it.source === "file" ? `<button class="link" onclick="resetSetting('${it.key}')">恢复默认</button>` : ""}</div></div></div>`; }).join("")}
    <div class="row" style="margin-top:12px"><button class="primary" onclick="saveGlobal()">保存</button><span class="hint">保存在 ${esc(r.home)} 下，AI 的 MCP 进程和命令行也读这份。</span></div></div>`;
}
async function saveGlobal(){
  const vals = {};
  $$("#setBody [data-k]").forEach(el => { if(el.disabled) return; const k = el.dataset.k; vals[k] = el.type === "checkbox" ? el.checked : el.tagName === "TEXTAREA" ? el.value.split("\n").map(s => s.trim()).filter(Boolean) : el.value; });
  const r = await POST("/api/settings", {values: vals}); if(r.ok){ toast("已保存", "ok", 2500); setGlobal(); }
}
async function resetSetting(k){ const r = await POST("/api/settings", {values: {[k]: null}}); if(r.ok){ toast("已恢复默认", "ok", 2500); setGlobal(); } }

// Jira 对接：连接 + 每个项目的项目键、岗位 → Jira 账户、已解决状态、关闭 / 重新打开的流转
async function setJira(){
  const [r, st] = await Promise.all([GET("/api/jira"), GET("/api/settings")]); if(!r.ok || !st.ok) return;
  const g = k => st.items.find(x => x.key === k) || {};
  const projs = [...new Set([...r.all_projects, ...Object.keys(r.projects)])].sort();
  const pc = p => { const c = r.projects[p] || {roles: {}}; return `<div class="card" style="margin-top:10px" data-p="${esc(p)}"><h2>${esc(p)}${c.key ? `<span class="pill ok">${esc(c.key)}</span>` : '<span class="pill gray">未配置</span>'}</h2>
    <div class="field" style="grid-template-columns:150px 1fr 150px 1fr;gap:6px 10px">
      <div>Jira 项目键</div><input type="text" data-f="key" value="${esc(c.key || "")}" placeholder="如 FOODF1">
      <div>问题类型</div><input type="text" data-f="issue_type" value="${esc(c.issue_type || "Bug")}" placeholder="Bug / 缺陷">
      ${Object.entries(r.roles).map(([k, t]) => `<div>${t} 的 Jira 账户</div><input type="text" data-role="${k}" value="${esc((c.roles || {})[k] || "")}" placeholder="Jira 用户名">`).join("")}
      <div>视为已解决的状态</div><input type="text" data-f="resolved" value="${esc((c.resolved || []).join(", "))}" placeholder="已解决, Resolved">
      <div>视为已关闭的状态</div><input type="text" data-f="closed" value="${esc((c.closed || []).join(", "))}" placeholder="已关闭, Closed（直接关闭的单算闭环，不再回归）">
      <div>标签</div><input type="text" data-f="labels" value="${esc((c.labels || ["device-qa"]).join(", "))}">
      <div>回归通过 → 流转</div><input type="text" data-f="close" value="${esc(c.close || "关闭")}" placeholder="流转名或目标状态名，可用 / 写备选">
      <div>回归未通过 → 流转</div><input type="text" data-f="reopen" value="${esc(c.reopen || "重新打开")}" placeholder="流转名或目标状态名，可用 / 写备选">
    </div></div>`; };
  $("#setBody").innerHTML = `<div class="card"><h2>Jira 连接<span class="sp"></span>${r.configured ? '<span class="pill ok">已配置</span>' : '<span class="pill gray">未配置</span>'}</h2>
      <div class="hint" style="margin-bottom:8px">一键提单、同步工单状态、回归后自动评论并关闭 / 重新打开，都由控制台按固定规则操作 Jira；执行测试的 AI 只负责测试和判断问题归属（程序 / 策划 / 美术 / QA）。</div>
      <div class="field" style="grid-template-columns:150px 1fr;gap:6px 10px">
        <div>Jira 地址</div><input type="text" id="jUrl" value="${esc(g("jira_url").value || "")}" placeholder="https://jira.example.com" ${g("jira_url").source === "env" ? "disabled" : ""}>
        <div>用户名</div><input type="text" id="jUser" value="${esc(g("jira_user").value || "")}" placeholder="留空 = Token 当个人访问令牌（Bearer）" ${g("jira_user").source === "env" ? "disabled" : ""}>
        <div>Token / 密码</div><input type="password" id="jTok" value="${esc(g("jira_token").value || "")}" placeholder="个人访问令牌" ${g("jira_token").source === "env" ? "disabled" : ""}>
      </div>
      <div class="row" style="margin-top:8px"><button onclick="jiraTest()">测试连接</button><span class="hint" id="jTest"></span></div></div>
    ${projs.map(pc).join("")}
    <div class="row" style="margin-top:12px"><button class="primary" onclick="saveJira()">保存</button><span class="hint">保存在本机 settings.json，Token 不会回显。</span></div>`;
}
async function saveJira(){
  const projects = {};
  $$("#setBody [data-p]").forEach(c => { const o = {roles: {}}; c.querySelectorAll("[data-f]").forEach(x => o[x.dataset.f] = x.value); c.querySelectorAll("[data-role]").forEach(x => o.roles[x.dataset.role] = x.value);
    if(o.key || Object.values(o.roles).some(Boolean)) projects[c.dataset.p] = o; });
  const b = {projects}; [["jUrl","jira_url"],["jUser","jira_user"],["jTok","jira_token"]].forEach(([id, k]) => { if(!$("#" + id).disabled) b[k] = $("#" + id).value; });
  const r = await POST("/api/jira", b); if(r.ok){ toast("已保存", "ok", 2500); setJira(); }
}
async function jiraTest(){ $("#jTest").textContent = "连接中…"; const r = await GET("/api/jira/test", {quiet: true}); $("#jTest").innerHTML = r.ok ? `<span style="color:var(--ok)">✓ 已连上，当前账户 ${esc(r.me.displayName || r.me.name || "")}</span>` : `<span style="color:var(--bad)">${esc(r.error || "连接失败")}</span>`; }

const PE = {path: null, mode: "form", obj: null, sc: 0};
async function setProfiles(){
  PE.sc = $("#peList")?.scrollTop ?? PE.sc;
  const r = await GET("/api/profiles"); if(!r.ok) return;
  // 按层级归类：项目层（有 package，每个项目一份）在上，框架层（被项目 extends 的公共层）在下；同名框架层按所在项目目录区分
  const kinds = [["project", "项目层", "每个项目一份，写包名、入口、探针等项目专属配置"], ["framework", "框架层", "多个项目共用的 SDK / 引擎层，被项目层 extends 继承"]];
  const roots = [...new Set(r.files.map(f => f.repo || f.dir))];
  const item = f => `<div class="item ${f.path === PE.path ? "sel" : ""}" onclick="openProfile(${jsq(f.path)})" title="${esc(f.path)}">
      <div class="t">${esc(f.name)}${f.kind === "framework" ? ` <span class="pill gray">${esc(f.owner)} 目录</span>` : ""}${f.layer ? ` <span class="hint">第 ${esc(f.layer)} 层</span>` : ""}</div>
      <div class="hint">${f.kind === "project" ? esc(f.package || "") + (f.extends ? " · 继承 " + esc([].concat(f.extends).join("、")) : "")
                                              : (f.used_by?.length ? "被 " + esc(f.used_by.join("、")) + " 继承" : "同目录没有项目继承它")}</div>
      ${f.error ? `<div style="color:var(--bad)">${esc(f.error)}</div>` : ""}</div>`;
  const byName = (a, b) => a.name.localeCompare(b.name) || (a.owner || "").localeCompare(b.owner || "");
  $("#setBody").innerHTML = `<div class="grid" style="grid-template-columns:250px minmax(0,1fr);align-items:start">
    <div class="card pane-list"><h2>配置文件</h2>
      ${roots.length ? `<div class="hint mono" style="margin:-4px 0 6px;word-break:break-all">${roots.map(esc).join("<br>")}</div>` : ""}
      <div class="pane-scroll" id="peList">${kinds.map(([k, label, tip]) => { const fs = r.files.filter(f => (f.kind || (f.package ? "project" : "framework")) === k).sort(byName);
        return fs.length ? `<div style="margin:10px 0 4px;font-weight:600">${label} <span class="hint">${fs.length} 个</span></div><div class="hint" style="margin-bottom:6px">${tip}</div><div class="list">${fs.map(item).join("")}</div>` : ""; }).join("")}</div></div>
    <div class="card" id="peBody"><div class="empty">选左边一个配置文件</div></div></div>`;
  if($("#peList")) $("#peList").scrollTop = PE.sc || 0;
  if(PE.path) openProfile(PE.path);
}
async function openProfile(path){
  PE.path = path; PE.sc = $("#peList")?.scrollTop ?? PE.sc;
  $$("#setBody .item").forEach(el => el.classList.toggle("sel", el.getAttribute("onclick").includes(JSON.stringify(path))));
  const r = await GET("/api/profile?path=" + encodeURIComponent(path)); if(!r.ok) return;
  try{ PE.obj = JSON.parse(r.text); }catch(e){ PE.obj = null; PE.mode = "json"; }
  PE.text = r.text; PE.merged = r.merged; PE.mergeErr = r.merge_error; renderProfile();
  if($("#v-settings")) $("#v-settings").scrollTop = 0;
}
function renderProfile(){
  const b = $("#peBody"); const o = PE.obj;
  b.innerHTML = `<h2>${esc(base(PE.path))}<span class="seg"><button class="${PE.mode === "form" ? "on" : ""}" onclick="peSync();PE.mode='form';renderProfile()" ${o ? "" : "disabled"}>表单</button><button class="${PE.mode === "json" ? "on" : ""}" onclick="peSync();PE.mode='json';renderProfile()">JSON</button></span><span class="sp"></span><span class="hint mono" style="word-break:break-all">${esc(PE.path)}</span></h2>
    ${PE.mergeErr ? `<div class="toast bad" style="box-shadow:none;margin-bottom:8px">合并 extends 失败：${esc(PE.mergeErr)}</div>` : ""}
    <div id="peEdit"></div>
    <div class="row" style="margin-top:12px"><button class="primary" onclick="saveProfile()">校验并保存</button><span class="hint">保存前会检查 JSON 与 extends 合并；原文件自动备份到 ~/.device-qa/backups/。配置在配置仓库里时，改完记得在仓库提交。</span></div>
    <details style="margin-top:10px"><summary class="hint">合并 extends 之后的完整配置（只读）</summary><div class="out" style="max-height:400px"><pre>${esc(J(PE.merged))}</pre></div></details>`;
  const e = $("#peEdit");
  if(PE.mode === "json" || !o){ e.innerHTML = `<textarea id="peText" rows="28" spellcheck="false">${esc(PE.text)}</textarea>`; return; }
  e.innerHTML = Object.keys(o).filter(k => !k.endsWith("_doc")).map(k => { const v = o[k], doc = o[k + "_doc"] || (v && typeof v === "object" && !Array.isArray(v) ? v.doc : "");
    let inp;
    if(typeof v === "boolean") inp = `<label><input type="checkbox" data-pk="${esc(k)}" data-pt="bool" ${v ? "checked" : ""}>开启</label>`;
    else if(typeof v === "number") inp = `<input type="number" data-pk="${esc(k)}" data-pt="num" value="${v}">`;
    else if(typeof v === "string") inp = v.length > 80 ? `<textarea rows="3" data-pk="${esc(k)}" data-pt="str" style="font-family:inherit">${esc(v)}</textarea>` : `<input type="text" data-pk="${esc(k)}" data-pt="str" value="${esc(v)}">`;
    else if(Array.isArray(v) && v.every(x => typeof x === "string")) inp = `<textarea rows="${Math.min(8, v.length + 1)}" data-pk="${esc(k)}" data-pt="lines" placeholder="每行一项">${esc(v.join("\n"))}</textarea>`;
    else inp = `<textarea rows="${Math.min(14, J(v).split("\n").length + 1)}" data-pk="${esc(k)}" data-pt="json" spellcheck="false">${esc(J(v))}</textarea>`;
    return `<div class="field"><div><div class="fl">${esc(k)}</div></div><div>${inp}${doc ? `<div class="fd" style="margin-top:4px">${esc(doc)}</div>` : ""}</div></div>`; }).join("");
}
function peSync(){
  if(PE.mode === "json"){ const t = $("#peText"); if(t){ PE.text = t.value; try{ PE.obj = JSON.parse(t.value); }catch(e){ toast("JSON 有语法错误，先修好再切到表单", "bad"); throw e; } } return; }
  if(!PE.obj) return;
  for(const el of $$("#peEdit [data-pk]")){ const k = el.dataset.pk, t = el.dataset.pt;
    if(t === "bool") PE.obj[k] = el.checked; else if(t === "num") PE.obj[k] = Number(el.value); else if(t === "str") PE.obj[k] = el.value;
    else if(t === "lines") PE.obj[k] = el.value.split("\n").map(s => s.trim()).filter(Boolean);
    else { try{ PE.obj[k] = JSON.parse(el.value); }catch(e){ toast(`${esc(k)} 不是合法 JSON`, "bad"); throw e; } } }
  PE.text = JSON.stringify(PE.obj, null, 2) + "\n";
}
async function saveProfile(){
  try{ peSync(); }catch(e){ return; }
  const r = await POST("/api/profile", {path: PE.path, text: PE.text}); if(r.ok){ toast("已保存" + (r.backup ? "，原文件已备份" : ""), "ok"); openProfile(PE.path); }
}

const FE = {project: "", name: "", sc: 0, q: ""};
async function setFeatures(){
  FE.sc = $("#feList")?.scrollTop ?? FE.sc;
  const pr = await GET("/api/profiles"); if(!pr.ok) return;
  const projs = (pr.projects || []).filter(p => !p.error).map(p => p.name);
  FE.project = FE.project || localStorage.getItem("dqa.project") || projs[0] || "";
  const r = await GET("/api/features?project=" + encodeURIComponent(FE.project)); if(!r.ok) return;
  $("#setBody").innerHTML = `<div class="grid" style="grid-template-columns:250px minmax(0,1fr);align-items:start">
    <div class="card pane-list"><h2>功能说明书<span class="sp"></span><button onclick="newFeature()">新建</button></h2>
      <select style="width:100%;margin-bottom:8px" onchange="FE.project=this.value;FE.name='';FE.sc=0;setFeatures()">${projs.map(p => `<option ${p === FE.project ? "selected" : ""}>${esc(p)}</option>`).join("")}</select>
      <input type="text" id="feSearch" placeholder="筛选" value="${esc(FE.q)}" style="width:100%;margin-bottom:8px" oninput="FE.q=this.value;$$('#feList .item').forEach(el=>el.style.display=el.textContent.toLowerCase().includes(this.value.toLowerCase())?'':'none')">
      <div class="list pane-scroll" id="feList">${(r.features || []).map(f => `<div class="item ${f.name === FE.name ? "sel" : ""}" style="${FE.q && !((f.title || "") + " " + f.name).toLowerCase().includes(FE.q.toLowerCase()) ? "display:none" : ""}" onclick="FE.name=${jsq(f.name)};openFeature()"><div class="t">${esc(f.title || f.name)}</div><div class="hint mono">${esc(f.name)}</div>
        ${f.error ? `<div style="color:var(--bad)">${esc(f.error)}</div>` : `<div class="hint">已确认 ${f.confirmed} · 配置表 ${f.config} · 待确认 ${f.unconfirmed}</div>`}</div>`).join("") || `<div class="hint">还没有说明书</div>`}</div></div>
    <div class="card" id="feBody"><div class="empty">选左边一份说明书。<br>说明书是 AI 测新功能的依据：入口、造数方法、测试点和期望值；只有填了 confirmed_by 的期望能判通过 / 失败。</div></div></div>`;
  if($("#feList")) $("#feList").scrollTop = FE.sc || 0;
  if(FE.name) openFeature();
}
async function openFeature(){
  FE.sc = $("#feList")?.scrollTop ?? FE.sc;
  $$("#feList .item").forEach(el => el.classList.toggle("sel", el.getAttribute("onclick").includes(JSON.stringify(FE.name))));
  const r = await GET(`/api/feature?project=${encodeURIComponent(FE.project)}&name=${encodeURIComponent(FE.name)}`); if(!r.ok) return;
  let obj = null; try{ obj = JSON.parse(r.text); }catch(e){}
  const tps = obj?.test_points || [];
  $("#feBody").innerHTML = `<h2>${esc(FE.name)}<span class="sp"></span><a href="#intel/${encodeURIComponent(FE.project)}/${encodeURIComponent(FE.name)}">在功能库里查看</a></h2>
    <div class="hint mono" style="margin-bottom:8px;word-break:break-all">${esc(r.path)}</div>
    ${r.error ? `<div class="toast bad" style="box-shadow:none">${esc(r.error)}</div>` : ""}
    ${tps.length ? `<h3 style="font-size:13px;margin:6px 0">测试点确认（填确认人 = 这条期望可以判通过 / 失败）</h3><div style="overflow-x:auto"><table><tr><th>测试点</th><th>期望</th><th style="width:120px">确认人</th></tr>${tps.map((t, i) => `<tr><td><b>${esc(t.title)}</b><div class="subid">${esc(t.id)}</div></td><td>${renderVal(t.expect)}</td><td><input type="text" data-tp="${i}" value="${esc(t.confirmed_by || "")}" placeholder="策划 / QA" style="width:100%" oninput="syncTpConfirm(${i}, this.value)"></td></tr>`).join("")}</table></div>` : ""}
    <h3 style="font-size:13px;margin:14px 0 6px">完整 JSON</h3><textarea id="feText" rows="22" style="max-height:60vh" spellcheck="false">${esc(r.text)}</textarea>
    <div class="row"><button class="primary" onclick="saveFeature()">校验并保存</button><span class="hint">上方确认人修改会实时同步到 JSON（若下方 JSON 合法）；原文件自动备份，保存后会检查配置表引用。</span></div>`;
  FE.obj = obj;
  if($("#v-settings")) $("#v-settings").scrollTop = 0;
}
function syncTpConfirm(idx, val){
  try{
    const cur = JSON.parse($("#feText").value);
    const t = cur?.test_points?.[idx]; if(!t) return;
    if(val.trim()) t.confirmed_by = val.trim(); else delete t.confirmed_by;
    FE.obj = cur;
    $("#feText").value = JSON.stringify(cur, null, 2) + "\n";
  }catch{}
}
async function confirmTps(){
  let obj = FE.obj;
  try{ obj = JSON.parse($("#feText").value); }catch(e){ return toast("JSON 有语法错误，请先在下方修好", "bad"); }
  $$("#feBody [data-tp]").forEach(el => { const t = obj.test_points?.[+el.dataset.tp]; if(!t) return; if(el.value.trim()) t.confirmed_by = el.value.trim(); else delete t.confirmed_by; });
  FE.obj = obj;
  $("#feText").value = JSON.stringify(obj, null, 2) + "\n";
  await saveFeature();
}
async function saveFeature(){
  let text = $("#feText").value;
  try{
    const obj = JSON.parse(text);
    $$("#feBody [data-tp]").forEach(el => { const t = obj.test_points?.[+el.dataset.tp]; if(!t) return; if(el.value.trim()) t.confirmed_by = el.value.trim(); else delete t.confirmed_by; });
    text = JSON.stringify(obj, null, 2) + "\n";
    $("#feText").value = text;
  }catch{}
  const r = await POST("/api/feature", {project: FE.project, name: FE.name, text});
  if(r.ok){ toast(`已保存。已确认 ${r.confirmed ?? "-"} · 待确认 ${r.unconfirmed ?? "-"}` + ((r.config_warnings || []).length ? `<br>配置表引用问题：${esc(r.config_warnings.join("；"))}` : "") + (r.warning ? "<br>" + esc(r.warning) : ""), (r.config_warnings || []).length || r.warning ? "bad" : "ok", 8000); setFeatures(); }
}
async function newFeature(){
  const name = await uiPrompt("新功能说明书的英文标识（字母、数字、下划线，如 daily_chest）", {title: "新建功能说明书", placeholder: "daily_chest", okText: "创建"}); if(!name || !name.trim()) return;
  const clean = name.trim();
  const tpl = {name: clean, title: "", status: "draft", doc: "", entry: {value: "", source: "", confirmed_by: ""}, open_condition: {value: "", source: "", confirmed_by: ""}, setup: {value: []}, test_points: []};
  const r = await POST("/api/feature", {project: FE.project, name: clean, text: JSON.stringify(tpl), create: true}); if(r.ok){ FE.name = clean; toast("已创建", "ok"); setFeatures(); }
}
async function setRepos(){
  const r = await GET("/api/repos"); if(!r.ok) return;
  $("#setBody").innerHTML = `<div class="card"><h2>配置仓库<span class="sp"></span><button class="primary" onclick="pullRepos()">全部拉取更新</button></h2>
    <div class="hint" style="margin-bottom:8px">多项目共用的配置（项目配置 + 功能说明书 + 配置表）。默认目录 ${esc(r.home)} 下的仓库自动发现；其他位置在「全局设置 → 额外的配置仓库」里加。</div>
    ${r.repos.length ? r.repos.map(x => `<div class="field"><div><div class="fl" style="word-break:break-all">${esc(base(x.repo))}</div><div class="fd mono" style="word-break:break-all">${esc(x.repo)}</div></div>
      <div><div class="kv"><div>当前提交</div><div>${esc(x.head || "-")} ${esc(x.head_time || "")}</div><div>上次拉取</div><div>${esc(x.last_pull || "无记录")}</div>
      ${x.behind ? `<div>落后远端</div><div style="color:var(--warn)">${esc(x.behind)} 个提交</div>` : ""}${x.local_changes ? `<div>本地改动</div><div>${esc(x.local_changes)} 处</div>` : ""}
      ${x.version ? `<div>配置表导出自</div><div>${Object.entries(x.version).filter(([, v]) => v && typeof v === "object").map(([p, v]) => `${esc(p)}：${esc(v.ref || "")} ${esc(String(v.commit || "").slice(0, 10))}`).join("<br>")}</div>` : ""}</div>
      ${x.stale ? `<div class="pill warn" style="margin-top:6px">⚠ ${esc(x.stale)}</div>` : ""}<div class="row"><button onclick="pullRepos(${jsq(x.repo)})">拉取更新</button></div></div></div>`).join("") : `<div class="empty">没有配置仓库</div>`}</div>`;
}
async function pullRepos(repo){ const r = await POST("/api/repos/pull", repo ? {repo} : {}); if(r.ok){ toast(r.results.map(x => (x.ok ? "✓ " : "✗ ") + esc(base(x.repo)) + "：" + esc(x.message)).join("<br>"), r.results.every(x => x.ok) ? "ok" : "bad", 9000); setRepos(); } }
// 数据同步：测试结论 / 问题状态 / 任务快照 ↔ GitHub 私有仓库
const MB = n => (n / 1e6).toFixed(n < 1e7 ? 1 : 0) + " MB";
async function setData(){
  const [r, st] = await Promise.all([GET("/api/data"), GET("/api/settings")]); if(!r.ok || !st.ok) return;
  const it = k => st.items.find(x => x.key === k) || {}, dis = k => it(k).source === "env" ? "disabled" : "";
  const row = (k, inp) => `<div class="field"><div><div class="fl">${esc(it(k).title)}</div></div><div>${inp}<div class="fd" style="margin-top:4px">${esc(it(k).desc)}</div></div></div>`;
  const byP = {}; (r.summaries || []).forEach(x => (byP[x.project] = byP[x.project] || []).push(x.version));
  $("#setBody").innerHTML = `<div class="card" style="margin-bottom:12px"><h2>数据同步<span class="sp"></span>${r.ready ? `<button class="primary" id="dsBtn" onclick="dataSync()">立即同步</button>` : ""}</h2>
    <div class="row" style="margin:0 0 8px">${dataPill(r)}${r.last_ok ? `<span class="hint">上次成功 ${fmtT(r.last_ok)}（${ago(r.last_ok)}）${r.rev ? " · 提交 " + esc(r.rev) : ""}</span>` : ""}${r.pending ? `<span class="hint">${r.pending} 项还没同步</span>` : ""}</div>
    ${r.last_error ? `<div class="toast bad" style="box-shadow:none;margin-bottom:8px">${esc(r.last_error)}<br>本机数据不受影响，下次同步会自动补上。</div>` : ""}
    ${row("data_repo", `<div class="row" style="margin:0"><input type="text" id="dsUrl" class="grow" value="${esc(r.url || "")}" ${dis("data_repo")} placeholder="https://github.com/<组织>/<仓库>.git"><button onclick="dataSetup(this)" ${dis("data_repo")}>${r.ready ? "更换仓库" : "接入"}</button></div>`)}
    ${row("data_tester", `<input type="text" data-k="data_tester" value="${esc(it("data_tester").value || "")}" ${dis("data_tester")} placeholder="${esc(r.tester)}">`)}
    ${row("data_auto_sync", `<label><input type="checkbox" data-k="data_auto_sync" ${r.auto ? "checked" : ""} ${dis("data_auto_sync")}>开启</label>`)}
    ${row("data_sync_minutes", `<input type="number" step="1" min="0" data-k="data_sync_minutes" value="${esc(r.minutes)}" ${dis("data_sync_minutes")}>`)}
    <div class="row" style="margin-top:12px"><button class="primary" onclick="dataSave()">保存</button><span class="hint">不上传操作流水、通过用例的截图和 Jira token；本机路径、邮箱、密钥会去掉，设备号只留末 4 位。</span></div></div>
    ${r.ready ? `<div class="card" style="margin-bottom:12px"><h2>仓库里的数据<span class="hint">　${r.sessions} 个会话</span></h2>${r.machines.length ? `<table><tr><th>测试人</th><th>机器</th><th>会话</th><th>最近一次测试</th></tr>${r.machines.map(m => `<tr><td>${esc(m.testers.join("、"))}</td><td class="mono">${esc(m.machine)}${m.machine === r.machine ? ' <span class="pill gray">本机</span>' : ""}</td><td>${m.sessions}</td><td class="hint">${fmtT(m.last)}</td></tr>`).join("")}</table>` : `<div class="empty">还没有会话</div>`}</div>
    <div class="card" style="margin-bottom:12px"><h2>版本测试汇总<span class="hint">　有新数据时自动更新，在 GitHub 上也能直接看</span></h2>${Object.keys(byP).length ? Object.entries(byP).map(([p, vs]) => `<div class="row"><b style="min-width:120px">${esc(p)}</b>${vs.map(v => `<button class="link" onclick="dataSummary(${jsq(p)}, ${jsq(v)})">${esc(v)}</button>`).join("")}</div>`).join("") : `<div class="empty">还没有汇总</div>`}</div>
    <div class="card"><h2>清理本机旧截图</h2><div class="hint" style="margin-bottom:8px">只删已经同步、结束很久的会话里的截图。结论、操作流水保留；除「通过」以外的结论引用的截图也保留。</div>
      <div class="row" style="margin:0">结束超过 <input type="number" id="dsDays" min="1" value="30" style="width:80px"> 天<button onclick="dataPrune()">看看能清理多少</button></div></div>` : ""}`;
}
function dataPill(r){
  return !r.configured ? '<span class="pill gray">未接入，只存本机</span>' : r.last_error ? '<span class="pill bad">同步失败</span>' : !r.ready ? '<span class="pill warn">本机还没接入</span>'
    : r.pending ? '<span class="pill warn">有待同步</span>' : '<span class="pill ok">已同步</span>';
}
async function dataSave(){
  const vals = {}; $$("#setBody [data-k]").forEach(el => { if(!el.disabled) vals[el.dataset.k] = el.type === "checkbox" ? el.checked : el.value.trim(); });
  const r = await POST("/api/settings", {values: vals}); if(r.ok){ toast("已保存", "ok", 2500); setData(); }
}
async function dataSetup(btn){
  const url = $("#dsUrl").value.trim(); if(!url) return toast("先填仓库地址", "bad");
  if(!(await uiConfirm(`把本机的测试结论、问题状态和问题截图同步到这个仓库？\n${url}\n有仓库权限的人都能看到。`, {title: "接入测试数据仓库", okText: "接入并同步"}))) return;
  btn.disabled = true; btn.textContent = "接入中…";
  const r = await POST("/api/data/setup", {url});
  if(r.ok) toast(`已接入，同步了 ${r.sessions} 个会话${r.warning ? "<br>" + esc(r.warning) : ""}`, r.warning ? "bad" : "ok", 8000);
  setData();
}
async function sideSyncInit(){
  const b = $("#sideSync"); if(!b) return;
  const r = await GET("/api/data", {quiet: true});
  b.hidden = !(r.ok && r.configured && r.ready);
  if(!b.hidden) b.title = r.last_error || (r.last_ok ? "上次同步 " + fmtT(r.last_ok) + "，点击立即同步" : "立即同步测试数据");
}
async function dataSync(){
  const bs = [$("#dsBtn"), $("#lgSync"), $("#sideSync")].filter(Boolean); bs.forEach(x => x.disabled = true);
  const r = await POST("/api/data/sync", {}); bs.forEach(x => x.disabled = false); sideSyncInit();
  if(r.ok) toast(r.pushed ? `已同步：${r.sessions} 个会话、${r.events} 条问题变更、${r.jobs} 个任务` : "已是最新", "ok", 4000);
  if(location.hash.startsWith("#ledger")){ ledgerSync(); if(r.ok) loadLedger(); } else setData();
}
async function dataSummary(project, version){
  const r = await GET(`/api/data/summary?project=${encodeURIComponent(project)}&version=${encodeURIComponent(version)}`); if(!r.ok) return;
  openDrawer(`版本测试汇总 · ${project} ${version}`, mdHtml(r.markdown.replace(/\[(图\d+)\]\([^)]*\)/g, "$1")), true);
}
async function dataPrune(){
  const days = +$("#dsDays").value || 30, r = await POST("/api/data/prune", {days}); if(!r.ok) return;
  if(!r.files) return toast(`没有可清理的：结束超过 ${days} 天并且已同步的会话里没有多余截图`, "", 5000);
  if(!(await uiConfirm(`可以清理 ${r.sessions.length} 个会话的 ${r.files} 张截图，共 ${MB(r.bytes)}。\n${r.sessions.slice(0, 8).map(x => `· ${x.project} ${x.session_id}：${x.files} 张，${MB(x.bytes)}`).join("\n")}${r.sessions.length > 8 ? `\n…… 另 ${r.sessions.length - 8} 个` : ""}\n\n这些图没有上传到仓库，删除后无法恢复，会话回放里也看不到了。`, {title: "清理本机旧截图", okText: "删除截图", danger: true}))) return;
  const d = await POST("/api/data/prune", {days, apply: true});
  if(d.ok) toast(`已删除 ${d.files} 张，释放 ${MB(d.bytes)}${d.failed ? `；${d.failed} 张删不掉` : ""}`, d.failed ? "bad" : "ok", 6000);
  setData();
}
async function setMcp(){
  const r = await GET("/api/mcp"); if(!r.ok) return;
  const AG = {registered:["已注册","ok"], not_registered:["未注册","gray"], missing:["没装这个 Agent","gray"]};
  $("#setBody").innerHTML = `<div class="card"><h2>MCP 接入（任何支持 MCP 的 Agent 都能用）</h2>
    <div class="hint">device-qa 是标准的 MCP stdio 服务，不绑定任何 Agent。把下面的配置加进你用的 Agent（Claude Code、Codex、Cursor……）即可；AI 的每一步操作都会出现在监控室。</div>
    <div class="field"><div class="fl">启动命令</div><div><div class="out mono">${esc(r.command)}</div><div class="row"><button onclick="navigator.clipboard.writeText(${jsq(r.command)});toast('已复制','ok',1500)">复制</button></div></div></div>
    <div class="field"><div class="fl">通用配置（mcpServers 格式）</div><div><div class="out"><pre>${esc(J(r.config))}</pre></div>
      <div class="row"><button onclick="navigator.clipboard.writeText(${jsq(J(r.config))});toast('已复制','ok',1500)">复制</button><button onclick="writeMcp()">写入 ${esc(r.config_path)}</button>${r.config_exists ? '<span class="pill ok">已生成</span>' : ""}</div>
      <div class="fd">Agent 不在项目仓库目录里启动服务时，在配置里加 "env": {"DEVICE_QA_PROFILES": "&lt;配置目录&gt;"}，或用配置仓库。</div></div></div>
    <div class="field"><div class="fl">命令行注册（可选）</div><div>${Object.entries(r.agents).map(([a, st]) => `<div class="row"><b style="width:70px">${esc(a)}</b><span class="pill ${(AG[st] || ["", "bad"])[1]}">${esc((AG[st] || [st])[0])}</span>${st !== "missing" ? `<button onclick="regMcp('${a}', ${st === "registered"})">${st === "registered" ? "重新注册到本工具" : "注册"}</button>` : ""}</div>`).join("")}
      <div class="fd">只是便利：用该 Agent 自己的命令行把 device-qa 注册成用户级 MCP 服务。</div></div></div></div>`;
}
async function writeMcp(){ const r = await POST("/api/mcp/write"); if(r.ok){ toast("已写入 " + esc(r.path), "ok"); setMcp(); } }
async function regMcp(a, force){ if(!(await uiConfirm(`用 ${a} 的命令行把 device-qa 注册为 MCP 服务？`, {title: "注册 MCP", okText: "注册"}))) return; const r = await POST("/api/mcp/register", {agent: a, force}); if(r.ok){ toast(esc(r.message), r.message.startsWith("✓") ? "ok" : "bad", 8000); setMcp(); } }

/* ======================================================== 手册 */
async function showGuide(){
  const el = $("#v-guide");
  el.innerHTML = `<div class="grid" style="grid-template-columns:220px 1fr;align-items:start"><div class="card sidenav pane-list" style="overflow-y:auto" id="gdNav"></div><div class="card"><div id="gdBody" class="out" style="background:none;padding:0"></div></div></div>`;
  const d = await tool("guide", {topic: "docs"}, {quiet: true});
  const TN = {overview:"标准流程", safety:"安全红线", coords:"坐标约定", gm:"GM 用法", feature_test:"测新功能", errors:"错误码与处理", report:"报告要素"};
  $("#gdNav").innerHTML = META.guide_topics.map(t => `<a href="javascript:void 0" onclick="gd(${jsq(t)}, this)">${esc(TN[t] || t)}</a>`).join("") + `<div class="hint" style="padding:8px 10px 2px">完整手册</div>` + ((d.ok && d.result.docs) || []).map(f => `<a href="javascript:void 0" onclick="gd(${jsq("doc:" + f)}, this)">${esc(f.replace(/\.md$/, ""))}</a>`).join("");
  gd("overview", $("#gdNav a"));
}
async function gd(t, a){ $$("#gdNav a").forEach(x => x.classList.toggle("on", x === a)); const r = await tool("guide", {topic: t}); if(r.ok){ $("#gdBody").innerHTML = `<pre style="white-space:pre-wrap;font-family:inherit;font-size:13px;line-height:1.7">${esc(r.result.text || J(r.result))}</pre>`; if($("#v-guide")) $("#v-guide").scrollTop = 0; } }

/* ======================================================== 启动 */
(async function init(){
  const r = await GET("/api/meta"); if(!r.ok) return; META = r;
  $("#ver").textContent = `v${META.version} · ${/^win/.test(META.platform) ? "Windows" : META.platform === "darwin" ? "macOS" : META.platform}`;
  route();
  setInterval(async () => { if(location.hash.startsWith("#monitor") || !location.hash || document.visibilityState !== "visible") return;
    const m = await fetch("/api/monitor").then(x => x.json()).catch(() => null); if(!m?.ok) return; MONDATA = m; const n = m.stats.running;
    $("#liveBadge").className = "live-box " + (n ? "ok" : "");
    $("#liveBadge").innerHTML = n ? `<span class="dot live" style="background:var(--ok)"></span>${n} 个会话进行中` : `<span class="dot" style="background:var(--muted)"></span>当前空闲`;
    // 台账页：AI 记了新结论（或别处登记了问题）就自动刷新；正在抽屉里编辑或聚焦台账区域时不打断
    if(location.hash.startsWith("#ledger")) renderLedgerLive();
    if(location.hash.startsWith("#ledger") && LG.data && m.stats.ledger_sig !== LG.sig && !$("#drawer")?.classList.contains("on") && !document.activeElement?.closest?.("#v-ledger")){
      const y = window.scrollY; await loadLedger(); LG.sig = m.stats.ledger_sig; window.scrollTo(0, y); }
  }, 4000);
})();

/* ======================================================== 版本测试：项目 → 版本 → 需求情报 + 测试用例 → 选择 → AI 执行 */
const VSTAT = {planning:["策划中","gray"], developing:["开发中","pill"], testing:["测试中","warn"], tested:["测试完成","ok"], released:["已上线","ok"]};
const BRIEF_SRC = {version:["本版本情报","ok"], inherit:["沿用老情报","gray"], base:["沿用基础说明书","gray"], missing:["待生成情报","warn"]};
const JKIND = {test: "执行测试", custom: "自定义测试", brief: "生成需求情报", refresh: "按最新代码刷新情报", regress: "回归测试", confirm: "回写策划答复", finalize: "定稿情报与用例", dryrun: "干跑校准"};
const RUNK = ["test", "custom", "regress"];   // 真机执行类任务：有会话、台账、报告
const DEVK = [...RUNK, "dryrun"];   // 要上真机的任务（干跑校准有会话和用例表，但不进台账、没有报告）
// 需求情报来源：本版本写的 / 沿用某个老版本的 / 沿用基础说明书（合入到哪个版本）/ 沿用并按最新代码刷新过
function briefPill(q){
  if(q.brief === "version" && q.carried_from) return `<span class="pill ok" title="本版本没改动，沿用 ${esc(q.carried_from === "base" ? "基础说明书" : q.carried_from)} 的期望，已按最新代码刷新入口 / UI 路径 / GM / 探针">沿用 ${esc(q.carried_from === "base" ? "基础说明书" : q.carried_from)} · 已刷新</span>`;
  if(q.brief === "inherit") return `<span class="pill gray" title="本版本没写这个需求的情报，自动沿用最近一个写过它的版本">沿用 ${esc(q.brief_from)} 情报</span>`;
  if(q.brief === "base") return `<span class="pill gray" title="本版本和之前的版本都没写这个需求的情报，用基础说明书">沿用基础说明书${q.brief_from ? `（${esc(q.brief_from)}）` : ""}</span>`;
  const [sl, sk] = BRIEF_SRC[q.brief] || [q.brief, "gray"];
  return `<span class="pill ${sk}">${esc(sl)}</span>`;
}
const JORPH = ["AI 已断开","bad"];   // 状态还是执行中 / 待领取，但执行它的 AI 进程已退出
const JSTAT = {queued:["等待 AI 领取","warn"], running:["AI 执行中","ok"], waiting:["待闭环","warn"], done:["已完成","gray"], cancelled:["已取消","gray"], failed:["失败","bad"]};
const VT = {project: "", version: "", list: null, data: null, sel: new Set(), open: new Set(), rows: [], feature: "", _builtVer: "", _devSig: "", platform: (() => { try { return localStorage.getItem("dq.vtPlatform") || ""; } catch(e){ return ""; } })()};
const PLAT = {android: "Android", ios: "iOS"};
// 分平台查看：同一版本在 Android / iOS 分别测；选了平台后进度、最近结论、报告只算该平台，新建的测试任务也限定在该平台的设备上
function vtSetPlatform(p){ VT.platform = p; try { localStorage.setItem("dq.vtPlatform", p); } catch(e){} VT._devSig = ""; loadVersion(); }
function vtPlatformSwitch(){
  return `<span class="seg" title="分平台查看：进度、最近结论、测试报告只算该平台；新建的测试任务限定在该平台的设备上">${[["", "全部平台"], ["android", "Android"], ["ios", "iOS"]].map(([k, n]) => `<button class="${VT.platform === k ? "on" : ""}" onclick="vtSetPlatform(${jsq(k)})">${n}</button>`).join("")}</span>`;
}
const vtKey = (f, id) => f + "\u0001" + id;

// 版本列表「全部」：按项目分组列出所有项目的版本（选择持久化在 localStorage；在下拉里选具体项目才退出）
function vtVerItem(p, v){
  return `<a class="item ${p === VT.project && v.version === VT.version ? "sel" : ""}" style="display:block;color:inherit;text-decoration:none" href="#versions/${encodeURIComponent(p)}/${encodeURIComponent(v.version)}">
        <div class="row" style="margin:0"><span class="t">${esc(v.version)}</span><span style="flex:1"></span>${v.status ? `<span class="menu-wrap"><span class="pill ${(VSTAT[v.status] || [, "gray"])[1]}" style="cursor:pointer" title="点击修改版本测试状态" onclick="event.preventDefault();event.stopPropagation();vtStatusMenu(this, ${jsq(p)}, ${jsq(v.version)}, ${jsq(v.status)})">${esc((VSTAT[v.status] || [v.status])[0])} ▾</span></span>` : ""}</div>
        <div class="hint">${esc(v.title || "")}${v.error ? `<span style="color:var(--bad)">${esc(v.error)}</span>` : ` · ${v.requirements} 个需求`}${v.release_date ? " · " + esc(v.release_date) : ""}</div></a>`;
}
function vtPickProject(val){
  try { localStorage.setItem("dqa.vtAll", val === "*" ? "1" : ""); } catch(e){}
  location.hash = "#versions/" + (val === "*" ? "*" : encodeURIComponent(val));
}
// 「全部」模式下版本列表按项目分组，点项目标题收起 / 展开，记在 localStorage，默认展开
const VT_GFOLD = (() => { try { return JSON.parse(localStorage.getItem("dq.vtGrpFold") || "{}"); } catch(e){ return {}; } })();
function vtToggleGrp(h, p){
  VT_GFOLD[p] = !VT_GFOLD[p]; if(!VT_GFOLD[p]) delete VT_GFOLD[p];
  try { localStorage.setItem("dq.vtGrpFold", JSON.stringify(VT_GFOLD)); } catch(e){}
  h.parentElement.classList.toggle("fold", !!VT_GFOLD[p]); h.querySelector(".jl-caret").textContent = VT_GFOLD[p] ? "▸" : "▾";
}
async function showVersions(project, version, feature){
  if($("#vtVerList")) VT._verSc = $("#vtVerList").scrollTop;
  const el = $("#v-versions");
  const pr = await tool("project_list", {}, {quiet: true});
  const projects = pr.ok ? (pr.result.projects || []).filter(p => !p.error).map(p => p.name) : [];
  if(project === "*"){ VT.all = true; try { localStorage.setItem("dqa.vtAll", "1"); } catch(e){} project = ""; }
  // 地址里明确点名了项目（项目页 / 任务页的「版本测试」链接、下拉选项目）就切到这个项目；只带版本的链接沿用之前的「全部」模式
  else if(project && !version){ VT.all = false; try { localStorage.setItem("dqa.vtAll", ""); } catch(e){} }
  else { try { VT.all = localStorage.getItem("dqa.vtAll") === "1"; } catch(e){ VT.all = false; } }
  VT.project = project || VT.project || localStorage.getItem("dqa.project") || projects[0] || "";
  if(!VT.all && VT.project !== project && !version){ history.replaceState(null, "", `#versions/${encodeURIComponent(VT.project)}`); }
  localStorage.setItem("dqa.project", VT.project);
  if(version !== VT.version){ VT.sel = new Set(); VT.open = new Set(); VT.form = null; VT._builtVer = ""; VT._devSig = ""; }
  VT.version = version || ""; VT.feature = feature || "";
  let listHtml;
  if(VT.all){
    const rs = await Promise.all(projects.map(p => GET(`/api/versions?project=${encodeURIComponent(p)}`).then(r => [p, r]).catch(() => [p, {ok: false}])));
    VT.list = rs.find(([p, r]) => p === VT.project && r.ok)?.[1] || {versions: [], features: []};
    const total = rs.reduce((a, [, r]) => a + (r.ok ? r.versions.length : 0), 0);
    listHtml = rs.map(([p, r]) => `<div class="vt-grp${VT_GFOLD[p] ? " fold" : ""}">
        <div class="vt-grp-h" onclick="if(!event.target.closest('a'))vtToggleGrp(this, ${jsq(p)})" title="收起 / 展开这个项目的版本"><span class="jl-caret">${VT_GFOLD[p] ? "▸" : "▾"}</span><b>${esc(p)}</b><span class="hint" title="${r.ok ? r.versions.length + " 个版本" : "加载失败"}">${r.ok ? r.versions.length : "加载失败"}</span><span class="sp" style="flex:1"></span><a class="hint" href="#versions/${encodeURIComponent(p)}" onclick="event.preventDefault();vtPickProject(${jsq(p)})" title="只看这个项目">只看</a></div>
        ${r.ok ? (r.versions.map(v => vtVerItem(p, v)).join("") || `<div class="hint">还没有版本</div>`) : ""}</div>`).join("") || `<div class="hint">还没有项目</div>`;
    listHtml = `<div class="hint" style="margin:-4px 0 2px">${projects.length} 个项目 · ${total} 个版本</div>` + listHtml;
  } else {
    const r = await GET(`/api/versions?project=${encodeURIComponent(VT.project)}`); if(!r.ok) return;
    VT.list = r;
    listHtml = r.versions.map(v => vtVerItem(VT.project, v)).join("") || `<div class="hint">还没有版本</div>`;
  }
  el.innerHTML = `<div class="page-head"><h1>版本测试</h1>
      <select onchange="vtPickProject(this.value)"><option value="*" ${VT.all ? "selected" : ""}>全部</option>${projects.map(p => `<option value="${esc(p)}" ${!VT.all && p === VT.project ? "selected" : ""}>${esc(p)}</option>`).join("")}</select>
      <span class="sp"></span><button onclick="versionEdit(true)" ${VT.all ? `title="在 ${esc(VT.project)} 下新建"` : ""}>新建版本${VT.all ? `（${esc(VT.project)}）` : ""}</button><a href="#jobs/${encodeURIComponent(VT.project)}">全部任务 →</a></div>
    <div class="grid" style="grid-template-columns:240px 1fr;align-items:start">
    <div class="card pane-list" style="max-height:calc(100vh - 96px)"><h2>版本列表</h2>
      <div class="list pane-scroll" id="vtVerList">${listHtml}</div></div>
    <div id="vtBody">${VT.version ? `<div class="empty">加载 ${esc(VT.version)}…</div>` : `<div class="card"><div class="empty">在左侧选择一个版本，或点击右上角「新建版本」。</div></div>`}</div></div>`;
  if($("#vtVerList") && VT._verSc) $("#vtVerList").scrollTop = VT._verSc;
  if(VT.version) feature ? showVtFeature() : loadVersion();
}

async function loadVersion(){
  const r = await GET(`/api/version?project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}${VT.platform ? "&platform=" + VT.platform : ""}`); if(!r.ok){ $("#vtBody").innerHTML = ""; return; }
  VT.data = r; renderVersion();
  if(r.jobs.some(j => ["queued","running"].includes(j.status))){ clearTimeout(TIMERS.vt); TIMERS.vt = setTimeout(() => { if(location.hash.startsWith("#versions/") && !VT.feature) loadVersion(); }, 5000); }
}
function vtAllKeys(){ const out = []; VT.data.requirements.forEach(q => q.test_points.forEach(t => out.push(vtKey(q.name, t.id)))); return out; }
function vtRunBadge(d){
  const t = d.totals, jobs = d.jobs || [];
  const running = jobs.some(j => j.status === "running" && !j.orphaned), queued = jobs.some(j => j.status === "queued" && !j.orphaned), orph = jobs.filter(j => j.orphaned).length;
  const probs = (t.last.fail || 0) + (t.last.mismatch || 0) + (t.last.blocked || 0);
  const parts = [];
  if(t.test_points > 0 && t.tested + (t.skipped || 0) >= t.test_points){
    if(probs || t.pending || t.inconsistencies || t.skipped) parts.push(`<span class="pill warn" title="全量用例已测过一轮，但仍有 ${probs} 个问题、${t.skipped || 0} 个待人工测、${t.pending} 个待确认字段、${t.inconsistencies} 处不一致">已全量跑完 · 待处理</span>`);
    else parts.push(`<span class="pill ok">全部用例通过</span>`);
  }
  if(running) parts.push(`<span class="pill ok"><span class="dot live" style="background:var(--ok)"></span>AI 执行中</span>`);
  else if(queued) parts.push(`<span class="pill gray">有待领取任务</span>`);
  if(orph) parts.push(`<span class="pill bad" title="任务还挂着执行中，但执行它的 AI 进程已退出：到任务页「拉起 AI 继续」或取消">AI 已断开 ${orph}</span>`);
  return parts.join(" ");
}
// 版本测试状态：点状态标签直接改（标「测试完成」时后端会检查测试是否全部闭环）
function vtStatusMenu(anchor, project, version, cur){
  project = project || VT.project; version = version || VT.version; cur = cur ?? VT.data?.version?.status;
  menuOpen(anchor, Object.entries(VSTAT).map(([k, [label]]) => ({label: (k === cur ? "✓ " : "　") + label, onclick: () => k !== cur && vtSetStatus(k, project, version)})));
}
async function vtSetStatus(status, project, version){
  const r = await POST("/api/version/status", {project: project || VT.project, version: version || VT.version, status}); if(!r.ok) return;
  toast(`版本状态已改为「${esc(VSTAT[status][0])}」`, "ok", 2500);
  showVersions(VT.all ? "*" : VT.project, VT.version);
}
function vtMoreMenu(anchor){
  const d = VT.data; if(!d) return;
  const missing = d.requirements.filter(q => q.brief === "missing" && !vtBusy(q.name));
  const refresh = d.requirements.filter(q => ["inherit","base"].includes(q.brief) && !vtBusy(q.name)).map(q => q.name);
  const items = [];
  if(missing.length) items.push({label: `批量生成缺失情报（${missing.length}）`, onclick: () => vtBatchBriefJob(missing)});
  if(refresh.length) items.push({label: `刷新沿用情报（${refresh.length}）`, title: "本版本没改动、沿用老情报的需求：按最新代码刷新入口 / UI 路径 / GM / 探针", onclick: () => vtRefreshJob(refresh)});
  items.push({label: "待确认（发给策划 / 程序、回写）", onclick: () => vtConfirm()});
  if(d.requirements.some(q => q.brief === "version")) items.push({label: "基础情报更新进度", onclick: () => vtMerge()});
  if(items.length) items.push("-");
  items.push({label: "编辑版本清单", onclick: () => versionEdit()});
  menuOpen(anchor, items);
}
function renderVersion(){
  const d = VT.data, v = d.version, t = d.totals, body = $("#vtBody"); if(!body) return;
  const cov = t.test_points ? t.tested / t.test_points : null;
  const judged = ["pass","fail","mismatch"].reduce((a, k) => a + (t.last[k] || 0), 0);
  const all = vtAllKeys(), nsel = all.filter(k => VT.sel.has(k)).length;
  if(VT._builtVer !== v.version || !$("#vtBar")){
    VT._builtVer = v.version; VT._devSig = "";
    body.innerHTML = `
      <div class="card" id="vtHeadBox" style="margin-bottom:12px"></div>
      <div class="kpis" id="vtKpisBox"></div>
      <div class="card sticky-bar" id="vtBar" style="margin-bottom:12px">
        <div class="row" style="margin:0;flex-wrap:wrap">
          <label><input type="checkbox" id="vtSelAll" onchange="vtSelAll(this.checked)"> <b>整个版本</b></label>
          <span class="hint" id="vtSelInfo"></span>
          <span style="flex:1"></span>
          <select id="vtDev" title="执行设备"><option value="">设备：自动挑空闲的</option></select>
          <label title="设备上登录的是测试账号，允许写操作（改存档、GM 赋值、改时间）"><input type="checkbox" id="vtTest" checked>测试账号</label>
          <input type="text" id="vtNote" placeholder="给 AI 的补充说明（可选）" style="width:190px">
          <button id="vtBtnQueue" onclick="vtStart(false)">只建任务</button>
          <button id="vtBtnStart" class="primary" onclick="vtStart(true)">开始测试</button>
        </div>
      </div>
      <div id="vtMissingBar"></div>
      <div class="grid" id="vtReqsBox" style="gap:10px"></div>
      <div class="card" id="vtJobsBox" style="margin-top:12px"></div>`;
    if(VT.form){ $("#vtTest").checked = VT.form.test; $("#vtNote").value = VT.form.note; }
  }
  $("#vtHeadBox").innerHTML = `<div class="head-bar"><div class="head-main"><b style="font-size:17px">${esc(v.version)}</b><span>${esc(v.title || "")}</span>
    <span class="menu-wrap"><span class="pill ${(VSTAT[v.status] || [, "gray"])[1]}" style="cursor:pointer" title="版本测试状态：点击修改" onclick="vtStatusMenu(this)">${esc((VSTAT[v.status] || [v.status || "—"])[0])} ▾</span></span>${vtRunBadge(d)}${v.release_date ? `<span class="hint">计划上线 ${esc(v.release_date)}</span>` : ""}</div>
    <div class="head-acts">${vtPlatformSwitch()}<span class="vsep"></span>
    <button onclick="vtCustom()" title="不按需求用例走：自己写测试目标，AI 自己拆检查项执行">自定义任务</button>
    <button class="primary" onclick="showReport({project:VT.project,version:VT.version,platform:VT.platform})">${VT.platform ? PLAT[VT.platform] + " " : ""}版本测试报告</button>
    <a href="#ledger" onclick="LG.f={project:${jsq(VT.project)},test_version:${jsq(VT.version)}}">台账</a>
    <span class="menu-wrap"><button onclick="vtMoreMenu(this)" title="版本管理与批量操作">⋯</button></span></div></div>
    ${v.doc ? `<div style="margin-top:6px;white-space:pre-wrap">${linkify(v.doc)}</div>` : ""}
    ${vtConfigLine(d)}`;
  $("#vtKpisBox").innerHTML = `
    <div class="kpi"><div class="l">${t.requirements} 个需求 · 测试用例${t.missing ? `<span style="color:var(--warn)">（${t.missing} 个待生成情报）</span>` : ""}</div><div class="v">${t.test_points}</div><div class="s">已确认 ${t.basis.confirmed || 0} · 配置表 ${t.basis.config || 0} · 实现 ${t.basis.impl || 0} · 探索 ${t.basis.explore || 0}</div></div>
    <div class="kpi"><div class="l">本版本已测${VT.platform ? `（${PLAT[VT.platform]}）` : ""}</div><div class="v">${pct(cov)}</div><div class="s">${t.tested} / ${t.test_points}${t.skipped ? ` · <span title="AI 没测（跳过）的用例：人工测或确认不用测后才算已测">待人工测 ${t.skipped}</span>` : ""}${t.platforms ? " · " + Object.keys(PLAT).map(p => `<span title="${PLAT[p]} 上已测的用例（每个用例取该平台最新结论）：${esc(Object.entries(t.platforms[p].last).map(([k, n]) => k + " " + n).join("、") || "无")}">${PLAT[p]} ${t.platforms[p].tested}</span>`).join(" · ") : ""}</div>${stackBar(t.last, t.test_points, 6)}</div>
    <div class="kpi"><div class="l">通过率</div><div class="v">${judged ? pct((t.last.pass || 0) / judged) : "—"}</div><div class="s">失败 ${t.last.fail || 0} · 不一致 ${t.last.mismatch || 0} · 受阻 ${t.last.blocked || 0}</div></div>
    <div class="kpi" style="cursor:pointer" onclick="vtConfirm()" title="查看待确认清单、发给策划 / 程序、回写确认"><div class="l">待确认 →</div><div class="v" style="${t.pending || t.inconsistencies || t.observed ? "color:var(--warn)" : ""}">${t.pending + t.inconsistencies + (t.observed || 0)}</div><div class="s">期望字段 ${t.pending} · 不一致 ${t.inconsistencies}${t.observed ? ` · 观察用例 ${t.observed}` : ""}${(() => { const n = Object.entries(t.inconsistency_kinds || {}).filter(([k]) => INC_KIND[k] && !INC_BLOCK.has(k)).reduce((a, [, v]) => a + v, 0); return n ? ` · 另 ${n} 条已分流` : ""; })()}</div></div>`;
  $("#vtSelAll").checked = !!(nsel && nsel === all.length);
  $("#vtSelInfo").innerHTML = `已选 <b>${nsel}</b> / ${all.length} 个用例${nsel ? `（${d.requirements.filter(q => q.test_points.some(x => VT.sel.has(vtKey(q.name, x.id)))).length} 个需求）` : ""}`;
  $("#vtBtnQueue").disabled = !nsel;
  $("#vtBtnStart").disabled = !nsel;
  $("#vtMissingBar").innerHTML = vtAdvanceBar(d);
  $("#vtReqsBox").innerHTML = d.requirements.map(vtReqCard).join("") || `<div class="card"><div class="empty">版本清单里还没有需求：点右上角「⋯ → 编辑版本清单」添加。</div></div>`;
  const vj = d.jobs || [], jc = st => vj.filter(j => j.status === st).length, hot = vj.filter(j => ["queued", "running", "waiting"].includes(j.status) || j.orphaned);
  $("#vtJobsBox").innerHTML = `<h2>本版本的测试任务<span class="hint">　${vj.length} 个${jc("running") ? ` · <span style="color:var(--ok)">执行中 ${jc("running")}</span>` : ""}${jc("queued") ? ` · 等待领取 ${jc("queued")}` : ""}${jc("waiting") ? ` · <span style="color:var(--warn)">待闭环 ${jc("waiting")}</span>` : ""} · 已完成 ${jc("done")}${jc("cancelled") ? ` · 已取消 ${jc("cancelled")}` : ""}</span><span class="sp"></span>
    ${vj.length ? `<a class="hint" href="#jobs/${encodeURIComponent(VT.project)}" onclick="JL.version=${jsq(VT.version)}">全部任务 →</a>` : ""}</h2>
    ${hot.length ? jobStrip(hot) : `<div class="hint">${vj.length ? "没有进行中 / 待闭环的任务。" : "还没有任务。"}</div>`}`;
  vtDevices();
}
// 配置表截止提交：测试会读到的配置表 vs 各需求情报标注的配置表；对不上的需求不能开测
function shortCommit(c){ return c ? String(c).slice(0, 8) : "?"; }
function vtConfigLine(d){
  const c = d.config; if(!c) return "";
  if(c.error) return `<div class="hint" style="margin-top:6px;color:var(--bad)">读配置表失败：${esc(c.error)}</div>`;
  const bad = d.totals.config_blocking || [];
  return `<div class="row" style="margin-top:6px;gap:8px"><span class="hint" title="测试会读到的配置表（${c.read_from === "snapshot" ? "配置仓库快照" : "项目仓库产物"}）：配置表目录最后一次改动的提交${c.config_commit_time ? "，" + esc(c.config_commit_time) : ""}；内容摘要 ${esc(c.content_sha1 || "")}">配置表截止提交 <code>${esc(c.tables_repo || ".")}@${esc(shortCommit(c.config_commit))}</code>${c.synced_at ? ` · 快照同步于 ${esc(c.synced_at)}` : ""}</span>
    ${bad.length ? `<span class="pill bad" style="font-size:11px" title="这些需求的情报 / 用例标注的配置表与当前不一致或没标注，不能开测：\n${esc(bad.join("\n"))}">配置表对不上 ${bad.length} 个需求，不能开测</span>` : `<span class="pill ok" style="font-size:11px">情报与配置表一致</span>`}
    </div>`;
}
function vtBasisPill(q){
  const cb = q.config_basis || {}, b = cb.basis || {};
  if(cb.state === "ok") return `<span class="pill ok" style="font-size:11px" title="情报和用例按 ${esc(b.tables_repo || ".")}@${esc(b.config_commit || "")} 的配置表写（${b.inferred ? "按情报提交 " + esc(shortCommit(b.intel_commit)) + " 从 git 历史推断" : esc(b.stamped_at || "") + " 标注" + (b.job ? "，任务 " + esc(b.job) : "")}），与当前配置表的 git 提交一致">表 @${esc(shortCommit(b.config_commit))}</span>`;
  if(cb.state === "mismatch") return `<span class="pill bad" style="font-size:11px" title="情报和用例按 @${esc(b.config_commit || "?")} 的配置表写，当前配置表是 @${esc((VT.data.config || {}).config_commit || "?")}：不能开测，先「按最新代码刷新情报」或重新生成 / 定稿">表 @${esc(shortCommit(b.config_commit))} ≠ 当前</span>`;
  if(cb.state === "missing") return `<span class="pill warn" style="font-size:11px" title="情报没有标注按哪版配置表写的，从 git 历史也推断不出（情报文件没提交过或有未提交改动），不能开测：建「按最新代码刷新情报」任务，收尾时自动标注">配置表未标注</span>`;
  return "";
}
function vtReqMore(anchor, name, title, brief){
  const items = [];
  if(["inherit","base"].includes(brief)) items.push({label: "本版本有改动（重生成本版本情报）", onclick: () => vtBriefJob(name, title, true)});
  items.push({label: "查看需求详情与台账", href: `#versions/${encodeURIComponent(VT.project)}/${encodeURIComponent(VT.version)}/${encodeURIComponent(name)}`});
  items.push({label: "生成需求测试报告", onclick: () => showReport({project: VT.project, version: VT.version, feature: name, platform: VT.platform})});
  menuOpen(anchor, items);
}
function vtReqCard(q){
  const tps = q.test_points || [], keys = tps.map(t => vtKey(q.name, t.id)), ns = keys.filter(k => VT.sel.has(k)).length;
  const last = {}; let tested = 0, skipped = 0; tps.forEach(t => { if(t.last){ isTested(t.last) ? tested++ : skipped++; last[t.last.verdict] = (last[t.last.verdict] || 0) + 1; } });
  const basis = {}; tps.forEach(t => basis[t.basis] = (basis[t.basis] || 0) + 1);
  const open = VT.open.has(q.name), bj = vtBusy(q.name);
  const bTip = `用例依据：已确认 ${basis.confirmed || 0} · 配置表 ${basis.config || 0} · 实现 ${basis.impl || 0} · 探索 ${basis.explore || 0}`;
  return `<div class="card">
    <div class="row" style="margin:0;align-items:flex-start">
      <input type="checkbox" style="margin-top:4px" ${tps.length ? "" : "disabled"} ${ns && ns === keys.length ? "checked" : ""} onchange="vtSelReq(${jsq(q.name)}, this.checked)" title="选这个需求的全部用例">
      <div style="flex:1;min-width:0">
        <div class="row" style="margin:0"><a href="#versions/${encodeURIComponent(VT.project)}/${encodeURIComponent(VT.version)}/${encodeURIComponent(q.name)}"><b>${esc(q.title || q.name)}</b></a><span class="subid">${esc(q.name)}</span>
          ${q.brief === "version" && !q.carried_from ? "" : briefPill(q)}${q.jira ? `<span class="pill gray">${jiraA(q.jira)}</span>` : ""}${ownerText(q.owner)}</div>
        ${q.error ? `<div style="color:var(--bad)">${esc(q.error)}</div>` : ""}${q.note ? `<div class="hint">${esc(q.note)}</div>` : ""}
        ${q.brief === "missing" ? `<div class="hint" style="margin-top:4px">还没有需求情报和测试用例。</div>` : `
        ${vtPipe(q, tested, skipped, tps.length, last, bj)}
        <div class="row" style="margin:6px 0 2px;gap:10px" title="${bTip}">
          <span class="hint" style="white-space:nowrap">已测 ${tested} / ${tps.length}${skipped ? ` · <span title="AI 没测（多为缺测试能力），人工测或确认不用测后才闭环">待人工测 ${skipped}</span>` : ""}${last.fail ? ` · <b style="color:var(--v-fail)">失败 ${last.fail}</b>` : ""}${last.mismatch ? ` · 不一致 ${last.mismatch}` : ""}</span>
          <span style="flex:1;min-width:100px;max-width:260px">${stackBar(last, tps.length, 8)}</span>
          <span class="hint" style="font-size:11.5px">已确认 ${basis.confirmed || 0} · 配置 ${basis.config || 0}${basis.port ? ` · 原作 ${basis.port}` : ""}${basis.impl ? ` · 实现 ${basis.impl}` : ""} · 探索 ${basis.explore || 0}</span>
          ${(q.observed_points || []).length ? `<span class="pill warn" style="font-size:11px;cursor:pointer" onclick="vtConfirm()" title="这些用例没有确认过的期望，测出来只能记「观察」；请策划说观察到的是不是想要的效果：\n${esc(q.observed_points.join("\n"))}">观察待定期望 ${q.observed_points.length}</span>` : ""}
          ${incOtherPill(q.inconsistency_counts, true)}
          ${q.pending_points ? `<span class="pill gray" style="font-size:11px" title="这些用例的期望挂在还没答复的待确认项上：照常执行，先记观察；待确认项解决后判据自动升级。其余用例不受影响">待定用例 ${q.pending_points}</span>` : ""}
          ${q.manual ? `<span class="pill gray" style="font-size:11px" title="这些用例需要当前没有的测试能力（杀进程 / 断网 / 沙盒支付 / 新号 / 另一种包 / 真实对局…），开测前直接转人工。展开用例可以看每条缺什么">转人工 ${q.manual}</span>` : ""}
          ${vtDryPill(q)}
          ${(q.change_notes || []).length ? `<span class="pill gray" style="font-size:11px" title="这份情报用到了开发时随代码提交的变更情报：${esc(q.change_notes.join("、"))}">变更情报 ${q.change_notes.length}</span>` : ""}
          ${(q.config_basis || {}).state === "ok" ? "" : vtBasisPill(q)}
        </div>`}
      </div>
      <div class="row" style="margin:0;flex-shrink:0">
        ${bj ? `<a class="pill warn" href="#job/${encodeURIComponent(bj.id)}" title="${esc(bj.title)}">${bj.kind === "refresh" ? "刷新中" : bj.kind === "finalize" ? "定稿中" : "情报生成中"}（${esc((JSTAT[bj.status] || [bj.status])[0])}）→</a>`
          : q.brief === "missing" ? `<button class="primary" onclick="vtBriefJob(${jsq(q.name)}, ${jsq(q.title || q.name)}, false)">让 AI 生成情报</button>`
          : ["inherit","base"].includes(q.brief) ? `<button onclick="vtRefreshJob([${jsq(q.name)}])" title="按最新代码刷新入口 / UI 路径 / GM / 探针，期望不动">刷新代码</button>`
          : q.stage === "draft" && q.open_items ? `<button class="primary" onclick="vtConfirm(${jsq(q.name)})" title="待确认项清零后自动定稿；打开后自动定位到这个需求的待确认项">去确认 ${q.open_items} 项</button>`
          : q.stage === "draft" ? `<button onclick="vtFinalizeJob([${jsq(q.name)}])" title="待确认项清零后会自动定稿；自动定稿的任务失败 / 被取消、情报之后又没改过时不再自动重试，在这里手动重来">重新定稿</button>`
          : tps.length && tested + skipped >= tps.length && ((last.fail || 0) + (last.mismatch || 0) + (last.blocked || 0) + skipped) ? `<button class="primary" onclick="LG.f={project:${jsq(VT.project)},test_version:${jsq(VT.version)},feature:${jsq(q.name)},verdict:'fail,mismatch,blocked,skip'};location.hash='#ledger'" title="还有问题（失败 / 不一致 / 受阻）或 AI 没测的用例：到台账提单 / 人工测 / 确认不用测">去闭环</button>` : ""}
        ${tps.length ? `<button onclick="VT.open.has(${jsq(q.name)}) ? VT.open.delete(${jsq(q.name)}) : VT.open.add(${jsq(q.name)});renderVersion()">${open ? "收起用例 ▴" : `选择用例 ▾`}${ns ? `（${ns}）` : ""}</button>` : ""}
        <span class="menu-wrap"><button onclick="vtReqMore(this, ${jsq(q.name)}, ${jsq(q.title || q.name)}, ${jsq(q.brief)})" title="更多操作">⋯</button></span>
      </div>
    </div>
    ${open ? `<div class="tblscroll" style="margin-top:8px"><table><tr><th style="width:28px"></th><th>用例</th><th>依据</th>${VT.platform ? `<th>最近结论（本版本 · ${PLAT[VT.platform]}）</th>` : Object.values(PLAT).map(n => `<th>${n}（本版本）</th>`).join("")}</tr>${tps.map(t => { const k = vtKey(q.name, t.id), [bn, bc] = BASIS[t.basis] || [t.basis, "#999"];
      const cell = l => l ? `${vpill(l.verdict)} <span class="hint">${fmtT(l.t)}</span>` : '<span class="hint">未测</span>';
      return `<tr><td><input type="checkbox" ${VT.sel.has(k) ? "checked" : ""} onchange="vtSel(${jsq(q.name)}, ${jsq(t.id)}, this.checked)"></td>
        <td><b>${esc(t.title || t.id)}</b><div class="subid">${esc(t.id)}</div>${manualPill(t.manual)}${t.pending_on ? ` <span class="pill gray" style="font-size:11px" title="期望挂在待确认项「${esc(t.pending_on.key || t.pending_on.item)}」上，先记观察，答复后自动升级">待定</span>` : ""}${t.dryrun ? (t.dryrun.manual && !t.dryrun.ok ? ` <span class="pill gray" style="font-size:11px" title="${esc(`${t.dryrun.at || ""} 缺测试能力，按当时的连接方式转人工，没走（不算走不通）；换 USB 连接或补上能力后可以再测`)}">校准 转人工</span>`
          : ` <span class="pill ${t.dryrun.ok ? "ok" : "warn"}" style="font-size:11px" title="${esc(`${t.dryrun.at || ""} 校准${t.dryrun.ok ? "走通" : "走不通"}${(t.dryrun.issues || []).length ? "：" + t.dryrun.issues.join("；") : ""}`)}">${t.dryrun.ok ? "校准 ✓" : "校准 ✗"}</span>`) : ""}</td><td><span class="vp"><i style="background:${bc}"></i>${esc(bn)}</span></td>
        ${VT.platform ? `<td>${t.last ? `${vpill(t.last.verdict)} <span class="hint">${fmtT(t.last.t)} · 共 ${t.runs} 次</span>` : '<span class="hint">未测</span>'}</td>` : Object.keys(PLAT).map(p => `<td>${cell((t.last_by_platform || {})[p])}</td>`).join("")}</tr>`; }).join("")}</table></div>` : ""}</div>`;
}
// 版本级推进条：把各需求流水线当前卡在哪一步汇总起来，AI 能做的（生成情报 / 定稿）一键全部推进，要人做的（确认 / 闭环）给入口
function vtSteps(d){
  const out = {brief: [], finalize: [], confirm: [], close: []};
  d.requirements.forEach(q => {
    if(vtBusy(q.name)) return;
    if(q.brief === "missing") return out.brief.push(q);
    if(q.is_version && q.stage === "draft") return (q.open_items ? out.confirm : out.finalize).push(q);
    const tps = q.test_points || [];
    if(!tps.length) return;
    let ran = 0, left = 0;
    tps.forEach(t => { if(t.last){ ran++; if(["fail", "mismatch", "blocked"].includes(t.last.verdict) || !isTested(t.last)) left++; } });
    if(ran >= tps.length && left) out.close.push(q);
  });
  return out;
}
function vtAdvanceBar(d){
  const st = vtSteps(d), ai = st.brief.length + st.finalize.length;
  const parts = [];
  if(st.brief.length) parts.push(`<span title="${esc(st.brief.map(q => q.title || q.name).join("、"))}">生成情报 <b>${st.brief.length}</b></span>`);
  if(st.finalize.length) parts.push(`<span title="${esc(st.finalize.map(q => q.title || q.name).join("、"))}">定稿 <b>${st.finalize.length}</b></span>`);
  if(st.confirm.length) parts.push(`<a href="javascript:void 0" onclick="vtConfirm()" title="${esc(st.confirm.map(q => `${q.title || q.name}：${q.open_items} 项`).join("\n"))}">去确认 <b>${st.confirm.reduce((a, q) => a + q.open_items, 0)}</b> 项（${st.confirm.length} 个需求）</a>`);
  if(st.close.length) parts.push(`<a href="javascript:void 0" onclick="LG.f={project:${jsq(VT.project)},test_version:${jsq(VT.version)},verdict:'fail,mismatch,blocked,skip'};location.hash='#ledger'" title="${esc(st.close.map(q => q.title || q.name).join("、"))}">去闭环 <b>${st.close.length}</b> 个需求</a>`);
  if(!parts.length) return "";
  return `<div class="subcard row" style="margin-bottom:10px;border-left:3px solid var(--warn);gap:14px"><b>下一步</b>${parts.join('<span class="hint">·</span>')}<span class="sp" style="flex:1"></span>
    ${ai ? `<button class="primary" onclick="vtAdvance()" title="让 AI 把能自动做的步骤都做了：没情报的生成情报，待确认已清零的定稿">AI 一键推进（${ai}）</button>` : ""}</div>`;
}
async function vtAdvance(){
  const st = vtSteps(VT.data);
  if(st.brief.length) await vtBatchBriefJob(st.brief);
  if(st.finalize.length) await vtFinalizeJob(st.finalize.map(q => q.name));
}
// 需求流水线：情报 ▸ 确认 ▸ 定稿 ▸ 测试 ▸ 闭环，当前步骤高亮（主按钮就是当前步骤的动作）
// done 已完成 / cur 当前要做 / run AI 在做 / bad 当前步骤有阻塞问题 / todo 还没到 / skip 不需要（沿用老情报）
function vtPipe(q, tested, skipped, total, last, bj){
  const probs = (last.fail || 0) + (last.mismatch || 0) + (last.blocked || 0);
  const carried = ["inherit", "base"].includes(q.brief), missing = q.brief === "missing";
  const incN = (q.inconsistencies || []).length, pendN = (q.pending || []).length;
  const busy = k => bj && (k === "brief" ? ["brief", "refresh"].includes(bj.kind) : bj.kind === k);
  const S = [];
  S.push(["情报", missing ? (busy("brief") ? "run" : "cur") : busy("brief") ? "run" : "done",
    missing ? "还没有需求情报和测试用例" : carried ? "沿用老情报（本版本没改动）" : "本版本情报已生成"]);
  const conf = missing ? "todo" : carried ? "skip" : q.stage === "draft" && q.open_items ? (incN ? "bad" : "cur") : "done";
  S.push([conf === "cur" || conf === "bad" ? `确认 ${q.open_items}` : "确认", conf,
    conf === "skip" ? "沿用老情报，不用再确认" : q.open_items ? `待确认：期望字段 ${pendN} · 不一致 ${incN}（点开去确认）` : "待确认项已清零",
    q.open_items ? `vtConfirm(${jsq(q.name)})` : ""]);
  const fin = missing ? "todo" : carried ? "skip" : busy("finalize") ? "run" : q.stage === "draft" ? (q.open_items ? "todo" : "cur") : "done";
  S.push(["定稿", fin, fin === "skip" ? "沿用老情报，不用定稿" : fin === "done" ? "情报和用例已定稿" : fin === "run" ? "AI 定稿中" : q.open_items ? "待确认项清零后自动定稿" : "待定稿：自动定稿失败 / 被取消时手动「重新定稿」"]);
  const ran = tested + skipped;
  const test = !total ? "todo" : ran >= total ? "done" : ran ? "cur" : "todo";
  S.push([ran && ran < total ? `测试 ${ran}/${total}` : "测试", test, total ? `已出结论 ${ran} / ${total}（草稿阶段也能开测，挂在待确认项上的用例先记观察）` : "还没有用例"]);
  const left = probs + skipped;
  const close = test !== "done" ? "todo" : left ? "cur" : "done";
  S.push([close === "cur" ? `闭环 · 剩 ${left}` : "闭环", close, close === "done" ? "全部用例有结论、没有问题、没有待人工测" : close === "cur" ? `还有 问题 ${probs}（失败 / 不一致 / 受阻）· 待人工测 ${skipped}：到台账处理` : "测完后处理问题和待人工测",
    close === "cur" ? `LG.f={project:${jsq(VT.project)},test_version:${jsq(VT.version)},feature:${jsq(q.name)},verdict:'fail,mismatch,blocked,skip'};location.hash='#ledger'` : ""]);
  return `<div class="pipe">${S.map(([l, st, tip, on], i) => `${i ? '<i class="pipe-sep">›</i>' : ""}<span class="pipe-s ${st}" title="${esc(tip)}"${on ? ` onclick="${on}" style="cursor:pointer"` : ""}>${st === "run" ? '<span class="dot live"></span>' : st === "done" ? "✓ " : ""}${esc(l)}</span>`).join("")}</div>`;
}
// 需求卡上的策划 / 程序：情报里写的就是「策划 邓豪；程序 陈德怀」，不再加前缀；空名字的角色不显示
function ownerText(o){
  if(!o) return "";
  const parts = String(o).split(/[；;,，]/).map(x => x.trim()).filter(x => x && !/^(策划|程序|QA)$/.test(x));
  if(!parts.length) return "";
  return `<span class="hint">${esc(parts.map(x => /^(策划|程序|QA)\s/.test(x) ? x : "策划 " + x).join("；"))}</span>`;
}
// 校准概况：正式测试边测边校准（测出结论 = 走得通；修过的操作信息记 fixed；缺能力转人工），老的干跑校准任务也写同一个标记
function vtDryPill(q){
  const d = q.dryrun; if(!d || !d.total) return "";
  if(!d.ok && !d.failed && !d.manual) return `<span class="pill gray" style="font-size:11px" title="还没测过：正式测试会边测边校准入口、造数、探针、观察点，走不通的就地修情报">未校准</span>`;
  return `<span class="pill ${d.failed ? "warn" : "ok"}" style="font-size:11px" title="校准（正式测试边测边写；老的干跑任务也算）：走通 ${d.ok} 条，走不通 ${d.failed} 条，缺能力转人工 ${d.manual || 0} 条（没走，不算走不通），没跑过 ${d.never} 条${d.failed ? "\n走不通的：\n" + esc(d.failed_points.map(x => `${x.title || x.id}：${(x.issues || []).join("；")}`).join("\n")) : ""}">校准 ${d.ok}/${d.total}${d.failed ? ` · 走不通 ${d.failed}` : ""}</span>`;
}
// 这个需求有没有排队 / 执行中的生成情报、刷新任务（有就不再给按钮，避免重复建）
function vtBusy(name){ return (VT.data?.jobs || []).find(j => ["brief", "refresh", "finalize"].includes(j.kind) && ["queued", "running"].includes(j.status) && (j.features || []).includes(name)); }
function vtSel(f, id, on){ on ? VT.sel.add(vtKey(f, id)) : VT.sel.delete(vtKey(f, id)); renderVersion(); }
function vtSelReq(f, on){ const q = VT.data.requirements.find(x => x.name === f); (q.test_points || []).forEach(t => on ? VT.sel.add(vtKey(f, t.id)) : VT.sel.delete(vtKey(f, t.id))); renderVersion(); }
function vtSelAll(on){ vtAllKeys().forEach(k => on ? VT.sel.add(k) : VT.sel.delete(k)); renderVersion(); }
async function vtDevices(){
  const r = await tool("device_list", {check_lock: false}, {quiet: true}); if(!r.ok || !$("#vtDev")) return;
  const devs = (r.result.devices || []).filter(d => (d.platform === "android" || d.status !== "disconnected") && (!VT.platform || (d.platform || "android") === VT.platform));
  const sig = JSON.stringify(devs.map(d => [d.serial, d.status, d.conn]));
  if(sig === VT._devSig || document.activeElement?.id === "vtDev") return;
  VT._devSig = sig;
  const keep = $("#vtDev").value || VT.form?.dev || "";
  $("#vtDev").innerHTML = `<option value="">设备：自动挑空闲的${VT.platform ? " " + PLAT[VT.platform] : ""}</option>` + devs.map(d => `<option value="${esc(d.serial)}" data-platform="${esc(d.platform || "android")}" ${d.serial === keep ? "selected" : ""}>${esc(d.model || d.serial)}${d.conn === "wifi" ? "（WiFi）" : ""} · ${PLAT[d.platform] || esc(d.platform || "")} · ${esc(d.status)}</option>`).join("");
  $("#vtDev").value = keep;
}
function vtItems(){
  const by = {};
  [...VT.sel].forEach(k => { const [f, id] = k.split("\u0001"); (by[f] = by[f] || []).push(id); });
  return Object.entries(by).map(([feature, ids]) => {
    const q = VT.data.requirements.find(x => x.name === feature);
    return ids.length === (q?.test_points || []).length ? {feature} : {feature, ids};
  });
}
async function vtStart(start, allow_draft){
  const items = vtItems(); if(!items.length) return toast("先勾选要测的内容", "bad");
  // 草稿也能直接测：有依据的用例照常判，挂在待确认项上的用例由后端标「待定」、先记观察
  const devOpt = $("#vtDev").selectedOptions?.[0], platform = VT.platform || devOpt?.dataset?.platform || null;
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, items, kind: "test", serial: $("#vtDev").value || null, platform,
    test_account: $("#vtTest").checked, note: $("#vtNote").value, start, allow_draft: !!allow_draft}); if(!r.ok) return;
  if(start && r.launched) toast("已拉起 AI 开始测试", "ok", 4000);
  else if(start && r.launch_error) toast(esc(r.launch_error), "bad", 9000);
  else if(start) toast("已建任务。没有配置「AI 启动命令」：把任务页里的提示词发给任意 Agent", "", 9000);
  VT.sel = new Set();
  location.hash = "#job/" + encodeURIComponent(r.job.id);
}
// 自定义测试任务：自由写目标，不依赖需求用例，不更新基础说明书
function vtCustom(){
  const reqs = (VT.data?.requirements || []).filter(q => q.brief !== "missing");
  openDrawer("自定义测试任务", `<div class="hint" style="margin-bottom:10px">不按需求用例走：写清测试目标与要求，AI 自己拆检查项逐条执行、记结论。结论进台账 / 任务报告，有问题照样提 Jira、回归闭环；<b>不会更新基础说明书</b>。</div>
    <div class="kv" style="grid-template-columns:90px 1fr;row-gap:10px">
      <div>标题</div><div><input type="text" id="vcTitle" placeholder="可选，默认取目标开头" style="width:100%"></div>
      <div>测试目标与要求</div><div><textarea id="vcGoal" rows="9" style="width:100%" placeholder="例：${esc(VT.version)} 性能分析\n1. 主界面、关卡内、活动界面各停留 3 分钟，采样 FPS / 1% Low / 内存 PSS / CPU / 温度\n2. 连续打 10 关，看内存是否持续上涨（泄漏）\n3. 阈值：关卡内平均 FPS ≥ 55，1% Low ≥ 40，PSS 峰值 ≤ 900MB\n4. 对比上个版本的数据（台账里有的话）"></textarea></div>
      <div>关联需求</div><div>${reqs.length ? `<div class="row" style="margin:0;flex-wrap:wrap;row-gap:4px">${reqs.map(q => `<label style="white-space:nowrap"><input type="checkbox" class="vcRel" value="${esc(q.name)}">${esc(q.title || q.name)}</label>`).join("")}</div><div class="hint">可选：AI 会先读这些需求的情报（入口、GM 造数、探针）来造场景</div>` : '<span class="hint">本版本还没有带情报的需求</span>'}</div>
      <div>设备</div><div><select id="vcDev">${$("#vtDev")?.innerHTML || '<option value="">设备：自动挑空闲的</option>'}</select></div>
      <div>账号</div><div><label title="设备上登录的是测试账号，允许写操作（改存档、GM 赋值、改时间）"><input type="checkbox" id="vcTest" checked>测试账号</label></div></div>
    <div class="row" style="margin-top:14px"><span class="sp" style="flex:1"></span><button onclick="vcStart(false)">只建任务</button><button class="primary" onclick="vcStart(true)">开始测试</button></div>`);
  if($("#vtDev")) $("#vcDev").value = $("#vtDev").value;
  setTimeout(() => $("#vcGoal")?.focus(), 50);
}
async function vcStart(start){
  const goal = $("#vcGoal").value.trim(); if(!goal) return toast("先写测试目标与要求", "bad");
  const items = [...document.querySelectorAll(".vcRel:checked")].map(x => ({feature: x.value}));
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, kind: "custom", items, note: goal, title: $("#vcTitle").value.trim() || null,
    serial: $("#vcDev").value || null, test_account: $("#vcTest").checked, start}); if(!r.ok) return;
  if(start && r.launched) toast("已拉起 AI 开始测试", "ok", 4000);
  else if(start && r.launch_error) toast(esc(r.launch_error), "bad", 9000);
  else if(start) toast("已建任务。没有配置「AI 启动命令」：把任务页里的提示词发给任意 Agent", "", 9000);
  closeDrawer();
  location.hash = "#job/" + encodeURIComponent(r.job.id);
}
async function vtFinalizeJob(names){
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, kind: "finalize", items: names.map(feature => ({feature})), start: true}); if(!r.ok) return;
  const href = `#job/${encodeURIComponent(r.job.id)}`;
  if(r.existing) toast(`已有定稿任务在执行，<a href="${href}">查看任务 →</a>`, "", 6000);
  else if(r.launch_error) toast(`${esc(r.launch_error)}<br><a href="${href}">查看任务 →</a>`, "bad", 9000);
  else toast(`已让 AI 定稿 ${names.length} 个需求的情报与用例，<a href="${href}">查看任务 →</a>`, "ok", 6000);
  loadVersion();
}
async function vtBriefJob(name, title, hasBase){
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, kind: "brief", items: [{feature: name, title}], start: true}); if(!r.ok) return;
  const href = `#job/${encodeURIComponent(r.job.id)}`;
  if(r.existing) toast(`「${esc(title)}」已有生成任务在执行，<a href="${href}">查看任务 →</a>`, "", 6000);
  else if(r.launch_error) toast(`${esc(r.launch_error)}<br><a href="${href}">查看任务 →</a>`, "bad", 9000);
  else toast(`已创建「${esc(title)}」情报生成任务，<a href="${href}">查看任务 →</a>`, "ok", 5000);
  if(VT.feature === name) showVtFeature(); else loadVersion();
}
async function vtBatchBriefJob(list){
  const missing = list || (VT.data?.requirements || []).filter(q => q.brief === "missing" && !vtBusy(q.name));
  if(!missing.length) return toast("没有待生成情报的需求", "");
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, kind: "brief", items: missing.map(q => ({feature: q.name, title: q.title || q.name})), start: true}); if(!r.ok) return;
  const href = `#job/${encodeURIComponent(r.job.id)}`;
  if(r.existing) toast(`相关需求已有生成任务在执行，<a href="${href}">查看任务 →</a>`, "", 6000);
  else if(r.launch_error) toast(`${esc(r.launch_error)}<br><a href="${href}">查看任务 →</a>`, "bad", 9000);
  else toast(`已为 ${missing.length} 个需求批量建立生成情报任务，<a href="${href}">查看任务 →</a>`, "ok", 6000);
  loadVersion();
}

// 沿用的需求：按最新代码刷新「怎么操作」（入口 / UI 路径 / GM / 探针），期望和确认不动
async function vtRefreshJob(names){
  if(!names.length) return;
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, kind: "refresh", items: names.map(feature => ({feature})), start: true}); if(!r.ok) return;
  const href = `#job/${encodeURIComponent(r.job.id)}`;
  if(r.existing) toast(`这些需求已有刷新任务在执行，<a href="${href}">查看任务 →</a>`, "", 6000);
  else if(r.launch_error) toast(`${esc(r.launch_error)}<br><a href="${href}">查看任务 →</a>`, "bad", 9000);
  else toast(`已创建 ${names.length} 个沿用需求的刷新任务，<a href="${href}">查看任务 →</a>`, "ok", 5000);
  loadVersion();
}
// 基础情报随测试更新：AI 记某个用例通过（或探索用例观察与情报一致）→ 这个用例立即更新进基础说明书；需求的用例全部核对完 → 规则字段也更新。这里只读预览
const BP_ST = {updated: ["已更新", "ok"], pending: ["待核对", "gray"], stale: ["核对后情报又改了，待重测", "warn"]};
async function vtMerge(){
  DR.next = {fn: "vtMerge", args: []};
  const r = await GET(`/api/version/base?project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}`); if(!r.ok) return;
  const t = r.totals, todo = r.items.filter(i => !i.skip), skip = r.items.filter(i => i.skip);
  const pct = t.test_points ? Math.round(t.updated * 100 / t.test_points) : 0;
  const card = i => {
    const fields = i.fields_merged ? `<span class="pill ok">规则字段已更新</span>`
      : i.field_diffs.length ? `<span class="pill gray">${i.field_diffs.length} 个规则字段待用例全部核对完后更新</span>` : "";
    const rows = i.test_points.map(p => { let [sl, sk] = BP_ST[p.state] || [p.state, "gray"]; if(p.state === "updated" && p.verified_by?.verdict === "observe") sl = "已更新（观察核对）";
      return `<tr><td><b class="mono">${esc(p.id)}</b>${p.title ? `<div class="hint">${esc(p.title)}</div>` : ""}${p.rewrite ? `<div class="hint">${esc(p.rewrite)}</div>` : ""}</td>
        <td><span class="pill ${sk}">${esc(sl)}</span></td><td class="hint">${p.verified_by?.job ? `<a href="#job/${encodeURIComponent(p.verified_by.job)}">${esc(p.verified_by.job)}</a>` : ""}${p.verified_by?.t ? " · " + fmtT(p.verified_by.t) : ""}</td></tr>`; }).join("");
    const fd = !i.fields_merged && i.field_diffs.length ? `<details style="margin-top:6px"><summary class="hint" style="cursor:pointer">待更新的规则字段</summary><table><tr><th>字段</th><th>变化</th><th>确认</th></tr>${i.field_diffs.map(d =>
      `<tr><td class="mono">${esc(d.key)}</td><td>${d.old !== undefined ? `<div class="hint wrapcell">原：${esc(d.old)}</div>` : ""}<div class="hint wrapcell">新：${esc(d.new ?? "")}</div></td><td class="hint">${esc(d.confirm || "")}</td></tr>`).join("")}</table></details>` : "";
    return `<div class="card" style="margin-bottom:10px"><h2>${esc(i.title || i.name)}<span class="subid">　${esc(i.name)}</span>
        <span class="pill ${i.complete ? "ok" : "warn"}">${i.done} / ${i.test_points.length} 用例已更新</span>${fields}${i.new_base ? '<span class="pill gray">新功能</span>' : ""}${i.carried ? '<span class="pill gray">刷新过的沿用情报</span>' : ""}
        <span style="flex:1"></span>${i.done ? `<a href="#intel/${encodeURIComponent(VT.project)}/${encodeURIComponent(i.name)}" onclick="closeDrawer()">预览基础说明书 →</a>` : ""}</h2>
      <details ${i.complete ? "" : "open"}><summary class="hint" style="cursor:pointer">用例</summary><table><tr><th>用例</th><th>状态</th><th>核对于</th></tr>${rows}</table></details>${fd}</div>`;
  };
  openDrawer(`基础情报更新进度：${VT.project} ${VT.version}`, `
    <div class="row" style="margin:0 0 10px"><span class="pill ${t.complete === t.features && t.features ? "ok" : "warn"}">需求 ${t.complete} / ${t.features} 全部核对完</span><span class="pill gray">用例 ${t.updated} / ${t.test_points} 已更新（${pct}%）</span>${r.merged_at ? `<span class="hint">最近整体更新：${esc(r.merged_at)}</span>` : ""}
      ${helpBtn("基础情报跟着测试自动更新，不另建任务：AI 把用例记为通过，或探索用例的观察结果与情报一致（观察核对）时，随即更新进基础说明书；需求的用例全部核对完后规则/配置/入口等字段一并更新，每次更新记入 history 可 git 回退。观察核对只让基础说明书跟上本版本，不算策划确认，判据级别不变。")}</div>
    ${todo.map(card).join("")}
    ${skip.length ? `<div class="hint">不更新：${skip.map(i => `${esc(i.title || i.name)}（${esc(i.skip)}）`).join("；")}</div>` : ""}
    <div class="row" style="margin-top:12px"><button onclick="closeDrawer()">关闭</button></div>`, true);
}

/* ---------- 待确认：查看 → 发给策划 / 程序（复制 / Jira 待确认单）→ 拉答复 → 回写情报（confirm.py）；说不清原需求的「以实现为准」结案 */
const CF = {data: null, answers: null, paste: ""};
const cfBy = () => ($("#cfBy")?.value || localStorage.getItem("dqa.confirmer") || "").trim();
async function vtConfirm(focus){
  DR.next = {fn: "vtConfirm", args: focus ? [focus] : []};
  const r = await GET(`/api/confirm?project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}`); if(!r.ok) return;
  CF.data = r;
  const reqs = r.requirements.filter(q => q.items.length || q.resolved.length || q.confirmed.length);
  const need = q => q.items.filter(x => !x.optional), opt = q => q.items.filter(x => x.optional);
  const moneyN = r.requirements.flatMap(q => q.items).filter(x => x.type === "field" && x.review && x.review.kind === "money").length;
  const allItems = r.requirements.flatMap(q => q.items), pend = r.requirements.filter(q => q.items.length), newT = allItems.filter(x => !x.ticket);
  const bulkN = allItems.filter(x => x.type !== "field" && x.kind === "conflict" && x.can_accept_impl).length;
  const ownerPill = x => `<span class="pill ${x.owner === "dev" ? "gray" : "warn"}" style="font-size:11px">交${esc(OWNER_CN[x.owner] || "策划")}</span>`;
  const implBtn = x => x.can_accept_impl ? `<button onclick="cfAcceptImpl([${jsq(x.code)}])" title="说不清原需求、现在游戏里的效果就是想要的：字段按当前实现确认 / 不一致以代码为准">以实现为准</button>` : "";
  const fieldRow = (q, x) => `<tr><td class="mono" style="width:44px"><b>${esc(x.code)}</b></td>
      <td><div><b>期望字段「${esc(FIELD_NAMES[x.key] || x.key)}」</b><span class="subid">　${esc(x.key)}</span> ${ownerPill(x)}</div>
        ${x.review && x.review.reason ? `<div class="hint wrapcell" style="color:var(--warn)">请看一眼：${esc(x.review.reason)}</div>` : ""}
        <div class="wrapcell">${x.value == null || x.value === "" ? '<span class="hint">（需求没写，请给出）</span>' : (x.source === "impl" || x.source === "code" ? '<span class="hint">当前实现：</span>' : "") + renderVal(x.value)}</div>
        ${x.ref ? `<div class="hint">出处：${linkify(x.ref)}</div>` : ""}${x.impl_note ? `<div class="hint wrapcell">代码里：${esc(typeof x.impl_note === "string" ? x.impl_note : JSON.stringify(x.impl_note))}</div>` : ""}</td>
      <td style="width:300px"><div class="row" style="margin:0;gap:6px;flex-wrap:wrap"><button class="primary" onclick="cfApply([{code:${jsq(x.code)},action:'confirm'}])">确认</button>${implBtn(x)}
        <input type="text" id="cfv_${x.code}" placeholder="写错了？填正确写法" style="flex:1;min-width:0"><button onclick="cfChange(${jsq(x.code)})">改为</button></div></td></tr>`;
  const pointRow = (q, x) => `<tr><td class="mono" style="width:44px"><b>${esc(x.code)}</b></td>
      <td><div><b>测试用例「${esc(x.title || x.id)}」</b><span class="subid">　${esc(x.id)}</span> ${ownerPill(x)} <span class="pill gray" style="font-size:11px" title="判据是探索、本版本最近一次结论是「观察」：请策划说这是不是想要的效果，确认后下一轮就能判通过 / 失败">观察待定期望</span></div>
        <div class="wrapcell"><span class="hint">实测观察到：</span>${x.observed ? esc(x.observed) : '<span class="hint">（没写观察结果）</span>'}</div>
        ${x.expect ? `<div class="hint wrapcell">情报原写法：${esc(x.expect)}</div>` : ""}${x.note ? `<div class="hint wrapcell">备注：${esc(x.note)}</div>` : ""}
        ${(x.evidence || []).length ? `<div style="margin-top:4px">${evidenceHtml(x.evidence).replace(/height:56px/g, "height:150px")}</div>` : ""}
        ${uncoveredHtml(x)}${x.session_id ? `<div class="hint"><a href="#session/${encodeURIComponent(x.session_id)}" onclick="closeDrawer()">看这次测试的回放 →</a></div>` : ""}</td>
      <td style="width:300px"><div class="row" style="margin:0;gap:6px;flex-wrap:wrap"><button class="primary" ${x.observed ? "" : "disabled"} onclick="cfApply([{code:${jsq(x.code)},action:'confirm'}])" title="观察到的表现就是想要的效果：写成这条用例的期望">确认</button>
        <input type="text" id="cfv_${x.code}" placeholder="不对？写应该是什么效果" style="flex:1;min-width:0"><button onclick="cfChange(${jsq(x.code)})">改为</button></div></td></tr>`;
  const sides = x => [["需求", x.requirement], ["配置", x.config], ["代码", x.code_side]].filter(([, v]) => v).map(([l, v]) => `<div class="hint wrapcell"><b>${l}</b>：${esc(v)}</div>`).join("");
  const incRow = (q, x) => `<tr><td class="mono" style="width:44px"><b>${esc(x.code)}</b></td>
      <td><div><b>${x.kind === "impl_issue" ? "实现存疑" : "不一致"}：${esc(typeof x.item === "string" ? x.item : JSON.stringify(x.item))}</b> ${ownerPill(x)}</div>${sides(x)}${x.note ? `<div class="hint wrapcell">${esc(x.note)}</div>` : ""}</td>
      <td style="width:300px"><div class="row" style="margin:0;gap:6px;flex-wrap:wrap">${implBtn(x)}<select id="cfc_${x.code}">${Object.entries(r.choices).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select>
        <input type="text" id="cfn_${x.code}" placeholder="说明（可选）" style="flex:1;min-width:0"><button class="primary" onclick="cfChoose(${jsq(x.code)})">定夺</button></div></td></tr>`;
  const optRow = (q, x) => `<tr><td class="mono" style="width:44px"><b>${esc(x.code)}</b></td>
      <td><div><b>${esc(typeof x.item === "string" ? x.item : JSON.stringify(x.item))}</b> <span class="pill gray" style="font-size:11px">默认按${x.default === "code" ? "代码" : "配置"}走</span></div>${sides(x)}${x.default_why ? `<div class="hint wrapcell">理由：${esc(x.default_why)}</div>` : ""}</td>
      <td style="width:300px"><div class="row" style="margin:0;gap:6px;flex-wrap:wrap"><select id="cfc_${x.code}">${Object.entries(r.choices).filter(([k]) => k !== x.default).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select>
        <input type="text" id="cfn_${x.code}" placeholder="不同意？写说明" style="flex:1;min-width:0"><button onclick="cfChoose(${jsq(x.code)})" title="否决默认结论，改为所选的一方">否决</button></div></td></tr>`;
  const optBlock = q => opt(q).length ? `<details style="margin-top:6px"><summary class="hint" style="cursor:pointer">已按默认结论处理 ${opt(q).length} 项（不用确认、不挡定稿；不同意可以否决）</summary><table>${opt(q).map(x => optRow(q, x)).join("")}</table></details>` : "";
  const done = q => q.resolved.length || q.confirmed.length ? `<details style="margin-top:6px"><summary class="hint" style="cursor:pointer">已确认 / 已定夺 ${q.resolved.length + q.confirmed.length} 项</summary>
      ${q.confirmed.map(c => `<div class="hint">✓ ${c.type === "point" ? `测试用例「${esc(c.title || c.key)}」` : `字段「${esc(FIELD_NAMES[c.key] || c.key)}」`}　${esc(c.by || "")} ${esc(c.at || "")}</div>`).join("")}
      ${q.resolved.map(c => `<div class="hint">✓ ${esc(typeof c.item === "string" ? c.item : JSON.stringify(c.item))}：${esc(r.choices[c.choice] || c.choice)}${c.note ? "（" + esc(c.note) + "）" : ""}　${esc(c.by || "")} ${esc(c.at || "")}</div>`).join("")}</details>` : "";
  const card = q => `<div class="card" id="cfcard_${esc(q.name)}" style="margin-bottom:10px"><h2>${esc(q.title || q.name)}<span class="subid">　${esc(q.name)}</span>
      ${need(q).length ? `<span class="pill warn">待确认 ${need(q).length}</span>` : `<span class="pill ok">已全部确认</span>`}
      ${(q.tickets || []).length ? q.tickets.map(k => `<span class="pill gray" title="本版本单独提的待确认单">${esc(OWNER_CN[(r.tickets[k] || {}).role] || "")}确认单 ${jiraA(k)} · ${fmtT((r.tickets[k] || {}).t)}</span>`).join("") : q.items.length ? `<span class="pill gray">未提确认单</span>` : ""}${q.jira ? `<span class="hint">需求单 ${jiraA(q.jira)}</span>` : ""}${q.planner ? `<span class="hint">策划 ${esc(q.planner)}</span>` : ""}${q.dev ? `<span class="hint">程序 ${esc(q.dev)}</span>` : ""}</h2>
      ${need(q).length ? `<table>${need(q).map(x => x.type === "field" ? fieldRow(q, x) : x.type === "point" ? pointRow(q, x) : incRow(q, x)).join("")}</table>` : ""}${optBlock(q)}${done(q)}</div>`;
  openDrawer(`待确认：${VT.project} ${VT.version}`, `
    <div class="row" style="margin:0 0 8px;flex-wrap:wrap;gap:8px">
      <span class="pill ${r.total ? "warn" : "ok"}">待确认 ${r.total} 项</span>${r.optional ? `<span class="pill gray" title="写了默认结论的不一致：不等答复就按仓库里现成的一方走，只知会；各需求卡片底部可以否决">默认结论 ${r.optional} 项</span>` : ""}
      <label class="hint">确认人 <input type="text" id="cfBy" value="${esc(localStorage.getItem("dqa.confirmer") || "")}" placeholder="策划 / 程序姓名" style="width:110px" onchange="localStorage.setItem('dqa.confirmer', this.value.trim())"></label>
      <span style="flex:1"></span>
      ${bulkN ? `<button onclick="cfAcceptImpl(null)" title="把 ${bulkN} 条「文档 / 工单 vs 实现」的不一致一次以代码（实现）为准定夺；标了「请看一眼」的字段和实现存疑不在内，要逐条处理">不一致全部以实现为准（${bulkN}）</button>` : ""}
      ${moneyN ? `<button onclick="cfMoney()" title="把 ${moneyN} 个钱和奖励口径字段汇成一张对照表：标出相对上一版变没变、附真机截图，策划扫一眼一次签字">钱和奖励对照表（${moneyN}）</button>` : ""}
      ${r.total ? `<button onclick="cfInherit()" title="内容和上一版一字不差、上一版已经有人确认 / 定夺过的项，把那次确认带过来，不让同一个人对同一句话确认第二次（取自配置表的字段，表改过就不沿用）">沿用上一版确认</button>` : ""}
      <button onclick="cfCopy()" ${r.total || r.optional ? "" : "disabled"}>复制确认单</button>
      ${pend.length ? `<button onclick="cfSend()" title="按负责人（策划 / 程序）每人一张新的 Jira 待确认单（指派给本人、关联需求工单），不在需求工单里评论；已提过的在确认单上追加当前待确认项">${newT.length ? "提 Jira 待确认单" : "更新 Jira 待确认单"}</button>` : ""}
      ${r.total && Object.keys(r.sent).length ? `<button class="primary" onclick="cfAiJob()" title="AI 自己去 ${esc(Object.keys(r.sent).join("、"))} 拉策划的回复（格式不限，下面粘贴的也一起读），只回写策划明确表态的，拿不准的留给你">让 AI 读 Jira 回复并回写</button>` : ""}
      ${helpBtn("① 策划在旁边：直接在下面逐条点「确认 / 改为 / 定夺」，顶部填确认人。② 提 Jira 待确认单：按策划每人一张新单（指派给策划、关联需求工单），不在需求工单里评论；再点一次在确认单上追加当前还待确认的。③ 复制给策划：贴到飞书 / 微信。发到 Jira 的，策划在 Jira 回复后直接点「让 AI 读 Jira 回复并回写」，不用粘贴；飞书 / 微信里的回复贴进「粘贴答复」再点「让 AI 回写」。AI 读懂回复（格式不限），只回写策划明确表态的，拿不准的写进任务总结交给你；按编号写的回复也可以自己点「按编号解析」核对后回写。回写进情报文件（字段填 confirmed_by，不一致记 resolution，都留策划原话），已确认的期望可以判通过 / 失败，已定夺的不一致不再计数。")}
    </div>

    <details style="margin:0 0 10px" ${CF.paste ? "open" : ""}><summary class="hint" style="cursor:pointer">粘贴答复（飞书 / 微信里策划的回复，格式不限；带上说话人，如「邓豪：…」）</summary>
      <textarea id="cfPaste" rows="5" style="width:100%;margin-top:6px" oninput="CF.paste=this.value" placeholder="邓豪：Q1 确认；无尽礼包循环段以表为准；推送窗口改成 60 分钟&#10;（按编号写的可以点「按编号解析」直接回写；自由格式的点顶部「让 AI 回写」）">${esc(CF.paste || "")}</textarea>
      <div class="row" style="margin:6px 0 0"><button onclick="cfParsePaste()">按编号解析</button><button class="primary" onclick="cfAiJob()" title="AI 读懂粘贴的答复（发过 Jira 的也会一起拉 Jira 回复）后回写">让 AI 回写</button></div></details>
    <div id="cfAnswers"></div>
    ${reqs.map(card).join("") || `<div class="empty">这个版本没有待确认的项</div>`}
    <div class="row" style="margin-top:12px"><button onclick="closeDrawer()">关闭</button></div>`, true);
  if(CF.answers) cfRenderAnswers();
  if(focus){
    // 定位到该需求的卡片（优先落在第一条待确认项上），并短暂高亮
    const el = [...document.querySelectorAll("[id^=cfcard_]")].find(e => e.id === "cfcard_" + focus);
    if(el){
      const first = el.querySelector("table tr") || el;
      el.scrollIntoView({block: "start"});
      first.scrollIntoView({block: "nearest"});
      el.style.transition = "box-shadow .3s"; el.style.boxShadow = "0 0 0 2px var(--warn)";
      setTimeout(() => { el.style.boxShadow = ""; }, 2500);
    }
  }
}
async function cfApply(answers){
  const by = cfBy();
  if(answers.some(a => !a.by) && !by){ toast("先在顶部填确认人（策划姓名）", "bad"); $("#cfBy")?.focus(); return; }
  const r = await POST("/api/confirm/apply", {project: VT.project, version: VT.version, answers, by}); if(!r.ok) return;
  const n = r.applied.length, sk = r.skipped;
  toast(`已回写 ${n} 项` + (sk.length ? `<br>未回写 ${sk.length} 项：${sk.map(x => esc(x.code + " " + x.reason)).join("；")}` : ""), sk.length ? "bad" : "ok", sk.length ? 9000 : 4000);
  if(CF.answers) CF.answers = CF.answers.filter(a => !r.applied.some(x => x.code === a.code));
  await vtConfirm(); loadVersion();
}
async function cfAiJob(){
  const paste = ($("#cfPaste")?.value || "").trim(), sent = Object.keys(CF.data.sent);
  if(!paste && !sent.length){ toast("没有可回写的答复：先「提 Jira 待确认单」等策划回复，或把飞书 / 微信里的回复贴进「粘贴答复」", "bad", 7000); $("#cfPaste")?.closest("details")?.setAttribute("open", ""); return; }
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, kind: "confirm", note: paste, start: true}); if(!r.ok) return;
  const href = `#job/${encodeURIComponent(r.job.id)}`;
  if(r.existing) toast(`这个版本已有回写任务在执行，<a href="${href}">查看任务 →</a>`, "", 6000);
  else if(r.launch_error) toast(`${esc(r.launch_error)}<br><a href="${href}">查看任务 →</a>`, "bad", 9000);
  else toast(`已让 AI 回写策划答复（${sent.length ? "Jira " + esc(sent.join("、")) : ""}${sent.length && paste ? " + " : ""}${paste ? "粘贴的答复" : ""}），<a href="${href}">查看任务 →</a>；完成后刷新这里看结果`, "ok", 8000);
  CF.paste = "";
}
async function cfAcceptImpl(codes){
  const by = cfBy();
  if(!by){ toast("先在顶部填确认人（拍板「以实现为准」的人）", "bad"); $("#cfBy")?.focus(); return; }
  if(!codes && !confirm("把所有「文档 / 工单 vs 实现」的不一致以代码（实现）为准定夺？\n标了「请看一眼」的字段和实现存疑不在内。")) return;
  const r = await POST("/api/confirm/accept_impl", {project: VT.project, version: VT.version, codes, by}); if(!r.ok) return;
  const sk = r.skipped || [];
  toast(`以实现为准：已回写 ${r.applied.length} 项` + (sk.length ? `<br>未回写 ${sk.length} 项：${sk.map(x => esc(x.code + " " + x.reason)).join("；")}` : ""), sk.length ? "bad" : "ok", sk.length ? 9000 : 4000);
  await vtConfirm(); loadVersion();
}
function cfChange(code){ const v = $("#cfv_" + code).value.trim(); if(!v){ toast("先填正确写法", "bad"); return; } cfApply([{code, action: "change", value: v}]); }
function cfChoose(code){ cfApply([{code, action: "choose", choice: $("#cfc_" + code).value, note: $("#cfn_" + code).value.trim()}]); }
async function cfInherit(){
  const q = `project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}`;
  const pv = await GET("/api/confirm/inherit?" + q); if(!pv.ok) return;
  if(!pv.inherited.length) return toast("没有可以沿用的：待确认项的内容都和上一版不同，或上一版没人确认过", "", 5000);
  if(!confirm(`这 ${pv.inherited.length} 项内容和上一版完全相同，上一版已经确认 / 定夺过：\n${pv.inherited.slice(0, 15).map(x => `· ${x.feature} / ${x.key}（${x.by || "?"}，${x.from}）`).join("\n")}${pv.inherited.length > 15 ? "\n…" : ""}\n\n沿用这些确认？`)) return;
  const r = await POST("/api/confirm/inherit", {project: VT.project, version: VT.version}); if(!r.ok) return;
  toast(`已沿用 ${r.inherited.length} 项上一版的确认`, "ok", 4000);
  await vtConfirm(); loadVersion();
}
// 钱和奖励对照表：所有 money 类待确认字段一张表，标出相对上一版变没变、附真机截图，一次签字
async function cfMoney(){
  DR.next = {fn: "cfMoney", args: []};
  const q = `project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}`;
  const r = await GET("/api/confirm/money?" + q); if(!r.ok) return;
  const cls = {changed: "bad", new: "warn", table_changed: "warn", same: "ok"};
  CF.money = r.rows;
  openDrawer(`钱和奖励对照表：${VT.project} ${VT.version}`, `
    <div class="hint" style="margin-bottom:8px">价格、计费点、概率、限购、奖励发放——这些以实现为准也要人过目。这里把它们放在一张表里：<b>写法变了 / 本版新增 / 配置表改过</b>的排在前面值得细看，和上一版一样的扫一眼即可。没问题就一次签字；个别不对的取消勾选，回到待确认里逐条改。</div>
    <div class="row" style="margin:0 0 8px;gap:8px;flex-wrap:wrap">${Object.entries(r.counts).filter(([, n]) => n).map(([k, n]) => `<span class="pill ${cls[k]}">${esc(r.state_cn[k])} ${n}</span>`).join("")}
      <span style="flex:1"></span><label class="hint">确认人 <input type="text" id="cfBy" value="${esc(localStorage.getItem("dqa.confirmer") || "")}" placeholder="策划姓名" style="width:110px" onchange="localStorage.setItem('dqa.confirmer', this.value.trim())"></label>
      <button onclick="cfMoneyCopy()">复制对照表</button><button class="primary" onclick="cfMoneySign()" ${r.rows.length ? "" : "disabled"}>勾选的一次确认</button></div>
    ${r.rows.length ? `<table><tr><th style="width:28px"></th><th style="width:44px">编号</th><th style="width:19%">需求 / 字段</th><th>当前写法</th><th style="width:22%">上一版</th><th style="width:170px">真机</th></tr>${r.rows.map(x => `<tr>
      <td><input type="checkbox" class="cfMoneyChk" value="${esc(x.code)}" checked></td><td class="mono"><b>${esc(x.code)}</b></td>
      <td><b>${esc(x.title || x.feature)}</b><div class="hint">${esc(x.label)}</div><span class="pill ${cls[x.state]}" style="font-size:11px">${esc(r.state_cn[x.state])}</span>${x.reason ? `<div class="hint wrapcell">${esc(x.reason)}</div>` : ""}</td>
      <td class="wrapcell">${renderVal(x.value)}${x.ref ? `<div class="hint">出处：${linkify(x.ref)}</div>` : ""}</td>
      <td class="wrapcell hint">${x.previous == null ? "—" : (x.state === "changed" ? renderVal(x.previous) : "同左") + `<div>${esc(x.previous_from || "")}${x.previous_by ? " · " + esc(x.previous_by) + " 确认过" : ""}</div>`}</td>
      <td>${(x.evidence || []).length ? evidenceHtml(x.evidence).replace(/height:56px/g, "height:110px") : ""}${(x.points || []).map(t => `<div class="hint">${t.verdict ? vpill(t.verdict) : '<span class="hint">未测</span>'} ${esc(t.title || t.id)}</div>`).join("") || '<span class="hint">没有挂在这个字段上的用例</span>'}</td></tr>`).join("")}</table>`
      : `<div class="empty">没有待确认的钱和奖励口径字段</div>`}
    <div class="row" style="margin-top:12px"><button onclick="vtConfirm()">← 回待确认</button><button onclick="closeDrawer()">关闭</button></div>`, true);
}
async function cfMoneySign(){
  const by = cfBy(); if(!by){ toast("先填确认人（策划姓名）", "bad"); $("#cfBy")?.focus(); return; }
  const codes = [...document.querySelectorAll(".cfMoneyChk")].filter(c => c.checked).map(c => c.value); if(!codes.length) return toast("没有勾选", "bad");
  const r = await POST("/api/confirm/money/sign", {project: VT.project, version: VT.version, by, codes}); if(!r.ok) return;
  toast(`已确认 ${r.applied.length} 项` + (r.skipped.length ? `，${r.skipped.length} 项没回写` : ""), r.skipped.length ? "bad" : "ok", 5000);
  await cfMoney(); loadVersion();
}
async function cfMoneyCopy(){
  const r = await GET(`/api/confirm/money/text?project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}`); if(!r.ok) return;
  await navigator.clipboard.writeText(r.text); toast(`已复制 ${r.count} 项对照表`, "ok", 4000);
}
async function cfCopy(){
  const r = await GET(`/api/confirm/text?project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}`); if(!r.ok) return;
  await navigator.clipboard.writeText(r.text); toast(`已复制 ${r.count} 项确认单，贴给策划；策划按编号回复后贴回「粘贴答复」`, "ok", 6000);
}
async function cfSend(){
  const by = {};
  CF.data.requirements.forEach(q => q.items.forEach(x => {
    const role = OWNER_CN[x.owner] || "策划", who = x.owner === "dev" ? (q.dev || "") : x.owner === "qa" ? "" : (q.planner || "");
    const k = `${role} ${who || "（未填）"}`, g = by[k] = by[k] || {n: 0, ticket: x.ticket, reqs: new Set()};
    g.n++; g.reqs.add(q.title || q.name); }));
  const lines = Object.entries(by).map(([who, g]) => g.ticket ? `${who}：在确认单 ${g.ticket} 上追加 ${g.n} 项` : `${who}：新建确认单（${[...g.reqs].join("、")}，${g.n} 项）`);
  if(!confirm(`在 Jira 提待确认单（不在需求工单里评论）：\n${lines.join("\n")}\n\n确定？`)) return;
  const r = await POST("/api/confirm/send", {project: VT.project, version: VT.version}); if(!r.ok) return;
  toast(r.sent.map(x => `${x.created ? "已提" : "已更新"} ${esc(x.jira)}（${x.count} 项${x.assignee ? "，指派 " + esc(x.assignee) : x.person ? "，没找到 " + esc(x.person) + " 的 Jira 账户，未指派" : ""}）${x.link_errors ? "；关联需求单失败：" + esc(x.link_errors.join("；")) : ""}`).join("<br>"), "ok", 8000);
  vtConfirm();
}
async function cfPull(){
  const r = await GET(`/api/confirm/pull?project=${encodeURIComponent(VT.project)}&version=${encodeURIComponent(VT.version)}`); if(!r.ok) return;
  if(r.errors.length) toast(esc(r.errors.join("；")), "bad", 8000);
  CF.answers = r.answers;
  if(!r.answers.length) toast("还没有策划按编号回复", "", 4000);
  cfRenderAnswers();
}
function cfParsePaste(){
  const txt = $("#cfPaste").value, kinds = {}, where = {};
  CF.data.requirements.forEach(q => q.items.forEach(x => { kinds[x.code] = x.type; where[x.code] = [q, x]; }));
  const out = [];
  txt.split(/\n/).forEach(line => {
    const m = line.match(/^\s*[-*•·]?\s*[\[【(（]?\s*[Qq]\s*(\d+)\s*[\]】)）]?\s*[:：、，,.。\-—]*\s*(.*)$/); if(!m) return;
    const code = "Q" + m[1], rest = m[2].trim(), k = kinds[code]; if(!k || !rest) return;
    let a;
    if(k === "field" || k === "point"){
      const y = rest.match(/^(确认|对|没问题|无误|正确|是|同意|ok|okay|yes|√|✓|✔)(?:[\s，,。.!！]|$)/i), c = rest.match(/^(?:改为|改成|应为|应该是|修改为|更正为|以此为准)\s*[:：]?\s*(.+)$/);
      a = y ? {action: "confirm"} : c ? {action: "change", value: c[1].trim()} : {action: "unclear", note: rest};
    } else {
      const s = rest.match(/^以?\s*(需求|配置|代码|其他|其它)\s*(?:为准)?\s*[:：，,。.]?\s*(.*)$/);
      a = s ? {action: "choose", choice: {需求: "requirement", 配置: "config", 代码: "code", 其他: "other", 其它: "other"}[s[1]], note: s[2].trim() || null} : {action: "unclear", note: rest};
    }
    const [q, x] = where[code];
    out.push({code, ...a, feature: q.name, title: q.title, item: x.key || x.item || x.title || x.id, open: true, by: ""});
  });
  if(!out.length){ toast("没认出按编号写的答复（格式：Q1 确认 / Q2 改为 … / Q5 配置）", "bad"); return; }
  CF.answers = out; cfRenderAnswers();
}
function cfRenderAnswers(){
  const box = $("#cfAnswers"); if(!box) return;
  const A = CF.answers || []; if(!A.length){ box.innerHTML = ""; return; }
  const ACT = {confirm: "确认", change: "改为", choose: "定夺", unclear: "没看懂"};
  box.innerHTML = `<div class="card" style="margin-bottom:10px;border-color:var(--accent)"><h2>策划答复 ${A.length} 条<span class="hint">　勾选后回写；「没看懂」的请在下面手动处理</span></h2>
    <table><tr><th></th><th>编号</th><th>需求 / 项</th><th>答复</th><th>答复人</th></tr>${A.map((a, i) => {
      const ok = a.open && a.action !== "unclear";
      const what = a.action === "change" ? `改为：${esc(a.value)}` : a.action === "choose" ? `${esc(CF.data.choices[a.choice] || a.choice)}${a.note ? "（" + esc(a.note) + "）" : ""}` : a.action === "unclear" ? `<span style="color:var(--warn)">${esc(a.note || "")}</span>` : `确认${a.note ? "（" + esc(a.note) + "）" : ""}`;
      return `<tr><td><input type="checkbox" data-cfa="${i}" ${ok ? "checked" : "disabled"}></td><td class="mono"><b>${esc(a.code)}</b></td>
        <td>${esc(a.title || a.feature || "")}<div class="subid">${esc(typeof a.item === "string" ? (FIELD_NAMES[a.item] || a.item) : JSON.stringify(a.item || ""))}</div>${a.open ? "" : '<div class="hint">已处理过</div>'}</td>
        <td><span class="pill ${ok ? "" : "gray"}">${ACT[a.action]}</span> ${what}</td><td class="hint">${esc(a.by || "（用顶部确认人）")}${a.at ? "<br>" + esc(a.at) : ""}${a.jira ? "<br>" + jiraA(a.jira) : ""}</td></tr>`; }).join("")}</table>
    <div class="row" style="margin:8px 0 0"><button class="primary" onclick="cfApplyChecked()">回写勾选的答复</button><button onclick="CF.answers=null;cfRenderAnswers()">清空</button></div></div>`;
}
function cfApplyChecked(){
  const pick = $$("#cfAnswers [data-cfa]").filter(el => el.checked).map(el => CF.answers[+el.dataset.cfa]);
  if(!pick.length){ toast("没有勾选", "bad"); return; }
  cfApply(pick.map(a => ({code: a.code, action: a.action, value: a.value, choice: a.choice, note: a.note, by: a.by || ""})));
}

/* ---------- 版本清单编辑（策划） */
function versionEdit(create){
  DR.next = null;
  const v = create ? {version: "", title: "", status: "planning", release_date: "", doc: ""} : VT.data.version;
  const reqs = create ? [] : VT.data.requirements.map(q => ({name: q.name, title: q.title || "", jira: q.jira || "", owner: q.owner || "", note: q.note || "", ...(q.doc ? {doc: q.doc} : {})}));   // doc 编辑窗不显示，但保存时要带上，否则会被清掉
  VT.edit = {create, reqs};
  openDrawer(create ? "新建版本" : `编辑版本清单 · ${v.version}`, `
    <div class="field" style="grid-template-columns:90px 1fr"><div>版本号</div><input type="text" id="veVer" class="mono" value="${esc(v.version)}" ${create ? "" : "disabled"} placeholder="如 1.5.0">
      <div>标题</div><input type="text" id="veTitle" value="${esc(v.title || "")}" placeholder="如 12 月版本：存钱罐改版 + 新活动">
      <div>状态</div><select id="veStatus">${Object.entries(VSTAT).map(([k, [n]]) => `<option value="${k}" ${v.status === k ? "selected" : ""}>${n}</option>`).join("")}</select>
      <div>计划上线</div><input type="date" id="veDate" value="${esc(v.release_date || "")}">
      <div>版本文档</div><textarea id="veDoc" rows="3" placeholder="需求文档链接 / 版本说明">${esc(v.doc || "")}</textarea></div>
    <h3 style="font-size:13px;margin:14px 0 6px">需求</h3>
    <div id="veReqs"></div>
    <div class="row"><select id="veAdd" class="grow"><option value="">从已有功能里添加…</option>${(VT.list.features || []).map(f => `<option value="${esc(f.name)}">${esc(f.title || f.name)}（${esc(f.name)}）</option>`).join("")}</select><button onclick="veAddReq($('#veAdd').value)">添加</button></div>
    <div class="row"><input type="text" id="veNew" class="grow mono" placeholder="新需求的英文名，如 xmas_event"><button onclick="veAddReq($('#veNew').value.trim(), true)">添加新需求</button></div>
    <div class="row" style="margin-top:14px"><button class="primary" onclick="versionSave()">保存</button><span class="hint">保存前自动备份；新需求保存后可以点「让 AI 生成情报」。</span></div>`);
  veRender();
}
function veRender(){
  $("#veReqs").innerHTML = VT.edit.reqs.length ? `<table><tr><th>需求</th><th>标题</th><th>Jira</th><th>策划</th><th>备注</th><th></th></tr>${VT.edit.reqs.map((q, i) => `<tr><td class="mono">${esc(q.name)}</td>
    ${["title","jira","owner","note"].map(k => `<td><input type="text" style="width:100%" value="${esc(q[k] || "")}" oninput="VT.edit.reqs[${i}].${k}=this.value"></td>`).join("")}
    <td><button onclick="VT.edit.reqs.splice(${i},1);veRender()">移除</button></td></tr>`).join("")}</table>` : `<div class="hint">还没有需求。</div>`;
}
function veAddReq(name, isNew){
  if(!name) return; if(!/^[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(name)) return toast("需求名只能用字母、数字、_ . -", "bad");
  if(VT.edit.reqs.some(q => q.name === name)) return toast("已经在清单里了", "bad");
  const f = (VT.list.features || []).find(x => x.name === name);
  VT.edit.reqs.push({name, title: f?.title || "", jira: "", owner: "", note: ""}); veRender();
}
async function versionSave(){
  const version = $("#veVer").value.trim(); if(!version) return toast("填版本号", "bad");
  const data = {title: $("#veTitle").value, status: $("#veStatus").value, release_date: $("#veDate").value, doc: $("#veDoc").value, requirements: VT.edit.reqs};
  const r = await POST("/api/version", {project: VT.project, version, data, create: VT.edit.create}); if(!r.ok) return;
  toast("已保存", "ok", 2500); closeDrawer();
  if(VT.edit.create) location.hash = `#versions/${encodeURIComponent(VT.project)}/${encodeURIComponent(version)}`; else showVersions(VT.project, VT.version);
}

/* ---------- 单个需求：情报 + 用例 + 这个需求的测试台账 / 数据 + 测试报告 */
async function showVtFeature(){
  const {project, version, feature} = VT;
  const [b, lg] = await Promise.all([
    GET(`/api/intel/feature?project=${encodeURIComponent(project)}&name=${encodeURIComponent(feature)}&version=${encodeURIComponent(version)}`, {quiet: true}),
    GET(`/api/ledger?project=${encodeURIComponent(project)}&feature=${encodeURIComponent(feature)}&test_version=${encodeURIComponent(version)}`)]);
  const body = $("#vtBody"); if(!body) return;
  const back = `<div class="row" style="margin:0 0 10px"><a href="#versions/${encodeURIComponent(project)}/${encodeURIComponent(version)}">← ${esc(version)} 全部需求</a><span style="flex:1"></span>
    <a href="#ledger" onclick="LG.f={project:${jsq(project)},feature:${jsq(feature)}}">在测试台账里看（全部版本）</a></div>`;
  if(!b.ok){   // 还没有情报是正常状态（刚加进版本清单的需求），不弹报错；别的错误原样显示
    const missing = /没有功能说明书|not found|No such file/i.test(b.error || "");
    const q = (VT.data?.requirements || []).find(x => x.name === feature) || {};
    // 已经有生成 / 刷新这个需求情报的任务：直接给那个任务，不再让人重复点生成
    const jl = missing ? await GET(`/api/jobs?project=${encodeURIComponent(project)}&version=${encodeURIComponent(version)}`, {quiet: true}) : {};
    const bjs = (jl.jobs || []).filter(j => ["brief", "refresh"].includes(j.kind) && (j.features || []).includes(feature) && j.status !== "cancelled");
    const live = bjs.find(j => ["queued", "running"].includes(j.status)), last = bjs[0];
    if(!$("#vtBody") || VT.feature !== feature) return;
    const act = live ? `<div style="margin-top:6px">情报正在由任务「${esc(live.title)}」生成（${esc((JSTAT[live.status] || [live.status])[0])}）</div>
        <div style="margin-top:10px"><button class="primary" onclick="location.hash='#job/${encodeURIComponent(live.id)}'">查看生成任务 →</button></div>`
      : `${last ? `<div class="hint" style="margin-top:6px">上次的生成任务「<a href="#job/${encodeURIComponent(last.id)}">${esc(last.title)}</a>」${esc((JSTAT[last.status] || [last.status])[0])}，但没写出情报</div>` : ""}
        <div style="margin-top:10px"><button class="primary" onclick="vtBriefJob(${jsq(feature)}, ${jsq(q.title || feature)}, false)">${last ? "重新让 AI 生成情报" : "让 AI 生成情报"}</button></div>`;
    body.innerHTML = back + `<div class="card"><div class="empty">${missing ? "这个需求还没有需求情报和测试用例。" + act : `读需求情报失败：${esc(b.error || "")}`}</div></div>`;
    return; }
  const br = b.brief, tps = br.test_points || [], rows = lg.ok ? lg.rows : [];
  VT.rows = rows; VT.brief = br;
  const st = lg.ok ? lg.stats.overall : {counts: {}, total: 0};
  const last = {}; tps.forEach(t => { const l = t.coverage?.last; if(l) last[l.verdict] = (last[l.verdict] || 0) + 1; });
  const tested = tps.filter(t => isTested(t.coverage?.last)).length, judged = ["pass","fail","mismatch"].reduce((a, k) => a + (last[k] || 0), 0);
  body.innerHTML = back + `
    <div class="card" style="margin-bottom:12px"><div class="row" style="margin:0"><b style="font-size:16px">${esc(br.title || br.name)}</b><span class="hint mono">${esc(br.name)}</span>
      <span class="pill ${br.version ? "ok" : "gray"}">${br.version ? "本版本情报" : "沿用基础说明书"}</span><span style="flex:1"></span>
      <button data-keep-pop onclick="vtFeatureTest(this)">测这个需求</button><button class="primary" onclick="showReport({project:${jsq(project)},version:${jsq(version)},feature:${jsq(feature)}})">这个需求的测试报告</button></div>
      <div style="margin-top:6px;white-space:pre-wrap">${linkify(br.doc || "")}</div></div>
    <div class="kpis">
      <div class="kpi"><div class="l">测试用例</div><div class="v">${tps.length}</div><div class="s">本版本已测 ${tested}</div>${stackBar(last, tps.length, 6)}</div>
      <div class="kpi"><div class="l">通过率</div><div class="v">${judged ? pct((last.pass || 0) / judged) : "—"}</div><div class="s">按每个用例最新结论</div></div>
      <div class="kpi"><div class="l">问题</div><div class="v" style="${(last.fail || last.mismatch) ? "color:var(--v-fail)" : ""}">${(last.fail || 0) + (last.mismatch || 0) + (last.blocked || 0)}</div><div class="s">失败 ${last.fail || 0} · 不一致 ${last.mismatch || 0} · 受阻 ${last.blocked || 0}</div></div>
      <div class="kpi"><div class="l">测试记录</div><div class="v">${st.total}</div><div class="s">本版本这个需求的全部结论（含重测）</div></div>
      <div class="kpi"><div class="l">待确认</div><div class="v" style="${(br.unconfirmed || []).length ? "color:var(--warn)" : ""}">${(br.unconfirmed || []).length}</div><div class="s">没依据或要人看一眼的期望字段（以实现为准的不算）</div></div>
    </div>
    <div class="card" style="margin-bottom:12px"><h2>测试用例<span class="hint">（点一行看这个用例的全部测试数据和报告）</span><span class="sp"></span>${legendHtml()}</h2>
      ${tps.length ? `<table><tr><th>用例</th><th>依据</th><th>期望</th><th>最近结论（本版本）</th><th>历次</th></tr>${tps.map((t, i) => { const c = t.coverage || {}, [bn, bc] = BASIS[t.basis] || [t.basis, "#999"];
        return `<tr style="cursor:pointer" onclick="vtCase(${i})"><td style="min-width:200px"><b>${esc(t.title || t.id)}</b><div class="hint mono">${esc(t.id)}</div></td>
          <td><span class="vp"><i style="background:${bc}"></i>${esc(bn)}</span></td><td style="min-width:160px">${renderVal(t.expect)}</td>
          <td>${c.last ? `${vpill(c.last.verdict)}<div class="hint">${fmtT(c.last.t)}</div>` : '<span class="hint">未测</span>'}</td><td>${c.runs || 0} 次 ${historyDots(c.history)}</td></tr>`; }).join("")}</table>` : `<div class="empty">需求情报里没有测试用例</div>`}</div>
    <div class="card" style="margin-bottom:12px"><h2>这个需求的测试台账（${esc(version)}）<span class="sp"></span>${rows.length ? `<a href="/api/ledger.csv?project=${encodeURIComponent(project)}&feature=${encodeURIComponent(feature)}&test_version=${encodeURIComponent(version)}">导出 CSV</a>` : ""}</h2>
      ${vtLedgerTable(rows)}</div>
    <div class="card"><h2>需求情报</h2>${fieldsHtml(br)}</div>`;
}
function vtLedgerTable(rows, idx){
  if(!rows.length) return `<div class="empty">本版本还没有这个需求的测试记录。</div>`;
  return `<table><tr><th>时间</th><th>用例</th><th>结论</th><th>实际</th><th>问题处理</th><th>机型 / 包版本</th><th>执行者</th><th>会话</th></tr>${rows.map((r, i) => (idx && !idx.includes(i)) ? "" :
    `<tr style="cursor:pointer" onclick="ledgerDetail(${i}, VT.rows)"><td>${fmtT(r.t)}</td><td><b>${esc(r.title || r.id)}</b><div class="hint mono">${esc(r.id)}</div></td><td>${vpill(r.verdict)}</td>
      <td style="max-width:320px">${esc((r.actual || "").slice(0, 160))}${r.uncovered ? ` <span class="pill warn" style="font-size:11px" title="${esc(r.uncovered)}">待补测</span>` : ""}</td><td>${r.issue ? ipill(r.issue.status) + (r.issue.jira ? `<div class="hint">${jiraA(r.issue.jira)}</div>` : "") : ""}</td>
      <td>${esc(r.model || r.serial || "")}<div class="hint">${esc(r.app_version || "")}</div></td><td>${esc(r.agent || "")}</td>
      <td><a href="#session/${encodeURIComponent(r.session_id)}" onclick="event.stopPropagation()">${esc(r.session_id)}</a>${r.job_id ? `<div><a class="hint" href="#job/${encodeURIComponent(r.job_id)}" onclick="event.stopPropagation()">任务</a></div>` : ""}</td></tr>`).join("")}</table>`;
}
function vtCase(i){
  DR.next = {fn: "vtCase", args: [i]};
  const t = VT.brief.test_points[i], idx = VT.rows.map((r, j) => r.id === t.id ? j : -1).filter(j => j >= 0);
  const c = {}; idx.forEach(j => c[VT.rows[j].verdict] = (c[VT.rows[j].verdict] || 0) + 1);
  const [bn, bc] = BASIS[t.basis] || [t.basis, "#999"];
  openDrawer(`用例 · ${t.title || t.id}`, `
    <div class="row" style="margin:0 0 8px"><span class="vp"><i style="background:${bc}"></i>${esc(bn)}</span><span class="hint mono">${esc(t.id)}</span>${t.confirmed_by ? `<span class="hint">确认人 ${esc(t.confirmed_by)}</span>` : ""}<span style="flex:1"></span>
      <button data-keep-pop onclick="vtCaseTest(this, ${jsq(t.id)})">只测这个用例</button><button class="primary" onclick="showReport({project:VT.project,version:VT.version,feature:VT.feature,tp:${jsq(t.id)}})">用例报告</button></div>
    <div class="kv">${t.setup ? `<div>造数</div><div>${renderVal(t.setup)}</div>` : ""}${t.steps ? `<div>操作</div><div>${renderVal(t.steps)}</div>` : ""}
      ${t.observe ? `<div>观察</div><div>${renderVal(t.observe)}</div>` : ""}${t.expect ? `<div>期望</div><div>${renderVal(t.expect)}</div>` : ""}${t.note ? `<div>备注</div><div>${linkify(t.note)}</div>` : ""}</div>
    <h3 style="font-size:13px;margin:14px 0 6px">本版本的测试记录（${idx.length}）</h3>
    ${idx.length ? stackBar(c, idx.length, 8) + vtLedgerTable(VT.rows, idx) : `<div class="hint">还没测过。</div>`}`);
}
function vtCaseTest(anchor, id){
  const keys = [vtKey(VT.feature, id)];
  vtQuickPop(anchor, keys, "只测 1 个用例", true);
}
function vtFeatureTest(anchor){
  const keys = (VT.brief.test_points || []).map(t => vtKey(VT.feature, t.id));
  if(!keys.length) return toast("没有可测的用例", "bad");
  vtQuickPop(anchor, keys, `测这个需求（${keys.length} 个用例）`, false);
}
async function vtQuickPop(anchor, keys, title, fromDrawer){
  const pop = popOpen(anchor, `
    <div class="row" style="margin:4px 0"><select id="vpDev" class="grow"><option value="">设备：自动挑空闲的</option></select></div>
    <div class="row" style="margin:6px 0"><label><input type="checkbox" id="vpTest" checked>测试账号（允许写操作）</label></div>
    <div class="row" style="margin:6px 0"><input type="text" id="vpNote" class="grow" placeholder="给 AI 的补充说明（可选）"></div>
    <div class="row" style="margin:10px 0 0"><span class="sp" style="flex:1"></span>
      <button onclick="vtQuickGo(false, ${fromDrawer})">只建任务</button>
      <button class="primary" onclick="vtQuickGo(true, ${fromDrawer})">开始测试</button></div>`, title);
  pop.dataset.keys = JSON.stringify(keys);
  const r = await tool("device_list", {check_lock: false}, {quiet: true});
  if(r.ok && $("#vpDev")){
    const devs = (r.result.devices || []).filter(d => d.platform === "android" || d.status !== "disconnected");
    $("#vpDev").innerHTML = `<option value="">设备：自动挑空闲的</option>` + devs.map(d => `<option value="${esc(d.serial)}">${esc(d.model || d.serial)}${d.conn === "wifi" ? "（WiFi）" : ""} · ${esc(d.status)}</option>`).join("");
  }
}
async function vtQuickGo(start, fromDrawer){
  const keys = JSON.parse(_popEl?.dataset?.keys || "[]");
  const by = {}; keys.forEach(k => { const [f, id] = k.split("\u0001"); (by[f] = by[f] || []).push(id); });
  const items = Object.entries(by).map(([feature, ids]) => ({feature, ids}));
  const serial = $("#vpDev")?.value || null, test_account = $("#vpTest")?.checked ?? true, note = $("#vpNote")?.value || "";
  popClose(); if(fromDrawer) closeDrawer();
  const r = await POST("/api/jobs", {project: VT.project, version: VT.version, items, kind: "test", serial, test_account, note, start}); if(!r.ok) return;
  if(r.launch_error) toast(esc(r.launch_error), "bad", 9000);
  else toast(start ? "已拉起 AI 开始测试" : "已建立测试任务", "ok", 4000);
  VT.sel = new Set(); location.hash = "#job/" + encodeURIComponent(r.job.id);
}

/* ---------- 测试任务 */
// 任务表（测试任务页、版本页共用）：opts.version=false 不显示版本列，opts.limit 只列最近几个
function jobsTable(jobs, opts={}){
  if(!jobs?.length) return `<div class="hint">还没有任务。</div>`;
  const ver = opts.version !== false, list = opts.limit ? jobs.slice(0, opts.limit) : jobs;
  return `<div class="tblscroll"><table><tr><th>任务</th>${ver ? "<th>版本</th>" : ""}<th>状态</th><th>进度</th><th>执行者</th><th>创建 / 完成</th><th>数据面板</th></tr>${jlNest(list).map(([j, child]) => jobRow(j, ver, child)).join("")}</table></div>`;
}
// 监控室顶部：进行中的任务一行一个（完整列表在「测试任务」页）
function jobStrip(jobs){
  return jobs.map(j => { const [sl, sk] = JSTAT[j.status] || [j.status, "gray"], p = j.progress || {}, ss = j.sessions || [], href = `#job/${encodeURIComponent(j.id)}`;
    return `<div class="row" style="margin:4px 0;flex-wrap:nowrap"><span class="pill ${sk}">${j.status === "running" ? '<span class="dot live" style="background:var(--ok)"></span>' : ""}${esc(sl)}</span>
      <a href="${href}" style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"><b>${esc(j.title)}</b></a>${irrPill(j.irreversible)}
      ${DEVK.includes(j.kind) ? `<span style="width:140px;flex-shrink:0">${stackBar(p.counts || {}, p.total, 6)}</span><span class="hint" style="white-space:nowrap">${p.done || 0} / ${p.total || 0}</span>` : ""}
      <span class="hint" style="white-space:nowrap">${esc(j.claimed?.agent || "等待领取")}</span>${jobAging(j)}<span style="flex:1"></span>
      <span class="hint" style="white-space:nowrap">${RUNK.includes(j.kind) ? `${ss.length ? `<a href="${ss.length === 1 ? "#session/" + encodeURIComponent(ss[0]) : href}">监控</a>　` : ""}<a href="#ledger" onclick="LG.f={project:${jsq(j.project)},job:${jsq(j.id)}}">台账</a>　` : ""}<a href="${href}">详情</a></span></div>`; }).join("");
}
// 任务详情：本次测试的监控数据（执行这个任务的会话：操作时间线、截图、桥命令流水、结论），测试结束后也保留
function jobMonCard(ss, j){
  const body = ss.length ? `<table><tr><th>会话</th><th>状态</th><th>设备</th><th>包版本</th><th>开始 → 结束</th><th>操作步数</th><th>结论</th><th></th></tr>${ss.map(s => {
      const [lab, k] = STATE[s.state] || [s.state, "gray"], av = s.app_version || {}, n = s.results?.total ?? s.results?.count ?? "";
      return `<tr style="cursor:pointer" onclick="location.hash='#session/${encodeURIComponent(s.session_id)}'"><td class="mono">${esc(s.session_id)}</td>
        <td><span class="pill ${k}">${s.state === "running" ? '<span class="dot live" style="background:var(--ok)"></span>' : ""}${esc(lab)}</span></td>
        <td>${esc(s.model || "")}<div class="hint mono">${esc(s.serial || "")}</div></td><td>${esc(av.name ? `${av.name}${av.code ? ` (${av.code})` : ""}` : "—")}</td>
        <td>${fmtT(s.started)} → ${s.state === "running" ? "进行中" : fmtT(s.closed_at || s.last_activity)}</td><td>${esc(s.steps ?? "")}</td><td>${esc(n)}</td>
        <td style="white-space:nowrap"><a href="#session/${encodeURIComponent(s.session_id)}">查看监控 →</a></td></tr>`; }).join("")}</table>`
    : `<div class="hint">${["queued"].includes(j.status) ? "AI 还没领取任务，开始测试后这里会出现执行它的会话。" : "还没有会话：AI 开测试会话（session_open）后会出现在这里。"}</div>`;
  return `<div class="card" id="jobMon" style="margin-bottom:12px"><h2>本次测试的监控数据<span class="hint" title="操作时间线、截图、桥命令流水、测试结论">　测试结束后保留，可随时回看</span></h2>${body}</div>`;
}
async function showJob(id, fromTimer){
  const el = $("#v-job");
  if(fromTimer && ((getSelection()?.toString() || "").length > 0 || document.activeElement?.closest?.("#v-job input, #v-job textarea, #v-job select"))){
    clearTimeout(TIMERS.job); TIMERS.job = setTimeout(() => { if(location.hash === "#job/" + encodeURIComponent(id)) showJob(id, true); }, 3000);
    return;
  }
  const r = await GET(`/api/job?id=${encodeURIComponent(id)}`); if(!r.ok){ el.innerHTML = `<div class="empty">没有这个任务</div>`; return; }
  const j = r.job, p = j.progress, [sl, sk] = r.orphaned ? JORPH : JSTAT[j.status] || [j.status, "gray"], active = ["queued","running"].includes(j.status);
  const back = `<a href="#jobs/${encodeURIComponent(j.project)}">← ${esc(j.project)} 的测试任务</a>` + (j.parent_job ? `　<a href="#job/${encodeURIComponent(j.parent_job)}">原测试任务</a>` : "") + (j.version ? `　<a href="#versions/${encodeURIComponent(j.project)}/${encodeURIComponent(j.version)}">${esc(j.project)} ${esc(j.version)} 版本页</a>` : "");
  const scroll = $("#jobLog")?.scrollTop, atEnd = $("#jobLog") ? $("#jobLog").scrollTop + $("#jobLog").clientHeight >= $("#jobLog").scrollHeight - 20 : true;
  const openDet = fromTimer ? new Set($$("details[data-det][open]", el).map(d => d.dataset.det)) : null;
  const promptOpen = fromTimer && openDet ? openDet.has("prompt") : (j.status === "queued" && !j.runner);
  el.innerHTML = `<div class="row" style="margin:0 0 10px">${back}</div>
    <div class="card" style="margin-bottom:12px"><div class="row" style="margin:0"><b style="font-size:16px">${esc(j.title)}</b><span class="pill ${sk}">${esc(sl)}</span><span class="subid">${esc(j.id)}</span><span style="flex:1"></span>
      ${active ? `${j.status === "queued" || r.orphaned || (j.runner && !r.runner_alive) ? `<button class="primary" onclick="jobLaunch(${jsq(j.id)})" ${r.runner_alive ? "disabled" : ""}>${j.runner ? "重新拉起 AI" : r.orphaned ? "拉起 AI 继续" : "拉起 AI 开始"}</button>` : ""}<button onclick="jobCancel(${jsq(j.id)})">取消任务</button>` : ""}
      ${RUNK.includes(j.kind) ? `<button onclick="LG.f={project:${jsq(j.project)},job:${jsq(j.id)}};location.hash='#ledger'">任务台账</button><button onclick="showReport({project:${jsq(j.project)},job:${jsq(j.id)}})">任务测试报告</button>` : ""}</div>
      <div class="kv" style="margin-top:8px"><div>项目 / 版本</div><div>${esc(j.project)} ${esc(j.version || "")}</div><div>类型</div><div>${esc(r.kinds[j.kind] || j.kind)}</div>
        <div>设备</div><div>${esc(j.serial || "自动挑空闲的")}${DEVK.includes(j.kind) ? (j.test_account ? " · 测试账号" : " · 非测试账号（不做写操作）") : ""}</div>
        <div>创建</div><div>${fmtT(j.created)} · ${esc(j.created_by || "")}</div>
        <div>执行者</div><div>${j.claimed ? `${esc(j.claimed.agent || "")}（${j.claimed.pid ? `pid ${esc(j.claimed.pid)}，` : ""}${fmtT(j.claimed.t)} 领取）` : "还没人领取"}${j.runner ? ` · 拉起的进程 pid ${esc(j.runner.pid)} ${r.runner_alive ? '<span class="pill ok">运行中</span>' : r.runner_alive === false ? '<span class="pill gray">已退出</span>' : ""}` : ""}</div>
        ${j.note ? `<div>${j.kind === "custom" ? "测试目标与要求" : j.kind === "confirm" ? "粘贴的策划答复" : "补充说明"}</div><div style="white-space:pre-wrap">${esc(j.note)}</div>` : ""}${(j.related || []).length ? `<div>关联需求</div><div>${j.related.map(esc).join("、")}</div>` : ""}${j.summary ? `<div>AI 总结</div><div style="white-space:pre-wrap">${esc(j.summary)}</div>` : ""}</div>
      ${r.note ? `<div class="hint" style="margin-top:8px;color:var(--warn)">${esc(r.note)}</div>` : ""}
      ${(() => { const irr = [...new Set((r.sessions || []).flatMap(s => s.close?.irreversible || s.irreversible || []))];
        return irr.length ? `<div class="subcard" style="margin-top:10px;border-left:3px solid var(--bad)"><b style="color:var(--bad)">⚠ 撤销不了的写操作 ${irr.length} 条</b><span class="hint">　测试号状态已被改：要写进报告，后续测试注意</span>
          <ul style="margin:6px 0 0 18px;padding:0">${irr.map(x => `<li class="mono" style="font-size:12px">${esc(x)}</li>`).join("")}</ul></div>` : ""; })()}</div>
    ${j.kind === "regress" ? regressOfCard(r) : ""}
    ${DEVK.includes(j.kind) ? jobMonCard(r.sessions || [], j) : ""}
    ${DEVK.includes(j.kind) ? jobCasesCard(r)
    : `<div class="card" style="margin-bottom:12px"><h2>${j.kind === "refresh" ? "要按最新代码刷新的需求" : j.kind === "finalize" ? "要定稿的需求" : "要生成情报的需求"}</h2>${j.groups.map(g => `<div class="row"><b>${esc(g.feature)}</b>${g.base ? `<span class="pill gray">${g.base.kind === "version" ? "本版本已有情报" : g.base.kind === "inherit" ? `以 ${esc(g.base.from)} 情报为底` : "以基础情报为底"}</span>` : (j.kind === "brief" ? '<span class="pill">新功能</span>' : "")}${g.carried_from ? `<span class="pill gray">沿用 ${esc(g.carried_from === "base" ? "基础情报" : g.carried_from)}</span>` : ""}<span class="subid">${esc(g.write_to || "")}</span></div>`).join("")}</div>
      ${j.kind === "brief" ? `<div class="card" style="margin-bottom:12px"><h2>补充的基础情报<span class="hint">　本需求改动 / 依赖的老功能还没有基础情报时，AI 先补上（草稿，待策划确认）</span></h2>${(j.generated_bases || []).length
        ? `<table><tr><th>功能</th><th>用例</th><th></th></tr>${j.generated_bases.map(b => `<tr><td><b>${esc(b.title || b.name)}</b><div class="subid">${esc(b.name)}</div></td><td>${esc(b.test_points)}</td><td><a href="#intel/${encodeURIComponent(j.project)}/${encodeURIComponent(b.name)}">在功能库查看 →</a></td></tr>`).join("")}</table>`
        : `<div class="hint">${active ? "AI 执行中，补出的基础情报会出现在这里。" : "这次没有需要补的基础情报。"}</div>`}</div>` : ""}`}
    ${j.shared ? "" : `<details class="card" style="margin-bottom:12px" data-det="prompt" ${promptOpen ? "open" : ""}><summary style="cursor:pointer"><b>交给任意 Agent 的提示词</b><span class="hint">　没配「AI 启动命令」时，把它发给任何接了 device-qa MCP 的 Agent 领取执行</span></summary>
      <div class="row" style="margin:8px 0 0"><button onclick="navigator.clipboard.writeText($('#jobPrompt').textContent).then(() => toast('已复制', 'ok'))">复制</button>${r.agent_command ? "" : `<a href="#settings/global">去配置 AI 启动命令</a>`}</div>
      <pre id="jobPrompt" style="white-space:pre-wrap;background:var(--line2);padding:8px;border-radius:6px">${esc(r.prompt)}</pre></details>`}
    ${j.runner ? `<div class="card"><h2>AI 进程输出<span class="subid">${esc(j.runner.cmd)}</span></h2><pre id="jobLog" style="max-height:420px;overflow:auto;white-space:pre-wrap;background:var(--line2);padding:8px;border-radius:6px;font-size:12px">${esc(r.log || "（还没有输出）")}</pre></div>` : ""}`;
  if(openDet){ openDet.forEach(k => { if(k !== "prompt"){ const d = el.querySelector(`details[data-det="${CSS.escape(k)}"]`); if(d) d.open = true; } }); }
  const lg = $("#jobLog"); if(lg) lg.scrollTop = atEnd ? lg.scrollHeight : scroll;
  if(active || r.runner_alive){ clearTimeout(TIMERS.job); TIMERS.job = setTimeout(() => { if(location.hash === "#job/" + encodeURIComponent(id)) showJob(id, true); }, 3000); }
}
async function jobLaunch(id){ const r = await POST("/api/job/launch", {id}); if(r.ok){ toast("已拉起 AI", "ok"); showJob(id); } }
async function jobCancel(id){ if(!(await uiConfirm("取消这个任务？拉起的 AI 进程会被结束；已记录的结论保留。", {title: "取消测试任务", okText: "确认取消", danger: true}))) return; const r = await POST("/api/job/cancel", {id}); if(r.ok){ toast("已取消", "ok"); showJob(id); } }

/* ---------- 测试报告（Markdown：预览 / 复制 / 下载） */
function mdHtml(md){
  const inl = s => esc(s).replace(/&lt;br&gt;/g, "<br>").replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");
  const out = []; let tbl = null, list = false;
  const flush = () => { if(tbl){ out.push(`<table>${tbl.map((r, i) => `<tr>${r.map(c => i ? `<td>${inl(c)}</td>` : `<th>${inl(c)}</th>`).join("")}</tr>`).join("")}</table>`); tbl = null; } if(list){ out.push("</ul>"); list = false; } };
  for(const line of md.split("\n")){
    if(/^\|/.test(line)){ if(list){ out.push("</ul>"); list = false; } if(/^\|[-|\s]+\|$/.test(line)) continue; (tbl = tbl || []).push(line.replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, "|"))); continue; }
    if(/^- /.test(line)){ if(tbl) flush(); if(!list){ out.push("<ul>"); list = true; } out.push(`<li>${inl(line.slice(2))}</li>`); continue; }
    flush();
    const h = line.match(/^(#{1,3}) (.*)/);
    if(h) out.push(`<h${h[1].length + 1} style="margin:14px 0 6px">${inl(h[2])}</h${h[1].length + 1}>`);
    else if(/^> /.test(line)) out.push(`<div class="hint" style="border-left:3px solid var(--line);padding-left:8px">${inl(line.slice(2))}</div>`);
    else if(line === "---") out.push("<hr>");
    else if(line.trim()) out.push(`<p style="margin:4px 0">${inl(line)}</p>`);
  }
  flush(); return out.join("");
}
async function showReport(scope){
  DR.next = {fn: "showReport", args: [scope]};
  const q = Object.entries(scope).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&");
  openDrawer("测试报告", `<div class="empty">生成中…</div>`, true);
  const r = await GET("/api/report?" + q); if(!r.ok) return closeDrawer();
  VT.report = r.markdown;
  $("#drawerTitle").textContent = "测试报告 · " + r.scope;
  $("#drawerBody").innerHTML = reportHtml(r, q);
}
/* 测试报告排版：Markdown 仍是下载 / 复制的原文；控制台里按章节重排——顶部概览卡 + 章节导航，表格里的结论变成彩色标签、会话可点，
   长表（用例明细 / 未覆盖 / 会话）默认折叠 */
const RP_VNAME = {"✅ 通过": "pass", "❌ 失败": "fail", "⚠️ 不一致": "mismatch", "🔍 观察": "observe", "⛔ 受阻": "blocked", "➖ 跳过": "skip"};
function rpCell(c){
  const t = c.trim();
  if(RP_VNAME[t]) return vpill(RP_VNAME[t]);
  if(t === "部分通过") return `<span class="vp" title="只测了一部分，测到的部分通过"><i style="background:var(--v-pass);opacity:.5">½</i>部分通过</span>`;
  if(t === "**未补测**" || t === "**未测**") return `<span class="pill warn" style="font-size:11px">${t.replace(/\*/g, "")}</span>`;
  const sid = t.match(/^`(s-[\w-]+)`$/);
  if(sid) return `<a class="mono" style="font-size:12px" href="#session/${encodeURIComponent(sid[1])}" onclick="closeDrawer()">${esc(sid[1])}</a>`;
  return null;
}
function rpMd(md){
  // 复用 mdHtml，再把表格单元格里的结论 / 会话换成标签和链接
  const box = document.createElement("div"); box.innerHTML = mdHtml(md);
  box.querySelectorAll("td").forEach(td => {
    const raw = td.innerHTML.replace(/<b>(.+?)<\/b>/g, "**$1**").replace(/<code>(.+?)<\/code>/g, "`$1`");
    const h = rpCell(raw.replace(/&amp;/g, "&"));
    if(h) td.innerHTML = h;
  });
  box.querySelectorAll("table").forEach(t => { const w = document.createElement("div"); w.className = "rp-tbl"; t.replaceWith(w); w.appendChild(t); });
  box.querySelectorAll("div.hint").forEach(d => { if(/^\s*⚠/.test(d.textContent)) d.classList.add("rp-warn"); d.classList.add("rp-note"); d.removeAttribute("style"); });
  box.querySelectorAll("h3,h4").forEach(h => h.removeAttribute("style"));
  return box.innerHTML;
}
function reportHtml(r, q){
  const lines = r.markdown.split("\n"), secs = [], meta = [];
  let cur = null;
  for(const line of lines){
    if(/^# /.test(line)) continue;
    const h = line.match(/^## (.*)/);
    if(h){ cur = {title: h[1], lines: []}; secs.push(cur); continue; }
    if(!cur){ if(/^- /.test(line)) meta.push(line.slice(2)); continue; }
    cur.lines.push(line);
  }
  // 结尾签字表在最后一节的「---」之后：单独拿出来
  let sign = "";
  const last = secs[secs.length - 1];
  if(last){ const i = last.lines.indexOf("---"); if(i >= 0){ sign = last.lines.slice(i + 1).join("\n"); last.lines = last.lines.slice(0, i); } }
  const c = r.counts || {}, judged = (c.pass || 0) + (c.fail || 0) + (c.mismatch || 0);
  const exp = r.expected || r.covered, tested = r.covered - (r.skipped_open || 0);
  const kpi = (l, v, s, color, onclick) => `<div class="kpi"${onclick ? ` style="cursor:pointer" onclick="${onclick}"` : ""}><div class="l">${l}</div><div class="v"${color ? ` style="color:${color}"` : ""}>${v}</div><div class="s">${s}</div></div>`;
  const sid = (t, i) => "rpsec" + i;
  const jump = i => `document.getElementById('rpsec${i}')?.scrollIntoView({behavior:'smooth',block:'start'})`;
  const findSec = re => secs.findIndex(x => re.test(x.title));
  const iProb = findSec(/需要关注的问题/), iPart = findSec(/待补测/), iMan = findSec(/人工清单/), iUnc = findSec(/未覆盖/);
  const head = `<div class="rp-head">
      <div class="row" style="margin:0;gap:8px"><a class="pill" href="/api/report.md?${q}">下载 Markdown</a><button onclick="navigator.clipboard.writeText(VT.report).then(() => toast('已复制 Markdown', 'ok'))">复制 Markdown</button>
        <span class="sp" style="flex:1"></span><span class="hint">${esc(meta.find(x => x.startsWith("生成时间")) || "")}</span></div>
      <div class="kpis rp-kpis">
        ${kpi("已测", `${tested} / ${exp}`, `${exp ? pct(tested / exp) : "—"}${r.skipped_open ? ` · 待人工测 ${r.skipped_open}` : ""}${r.uncovered ? ` · 未覆盖 ${r.uncovered}` : ""}`, "", iUnc >= 0 ? jump(iUnc) : "")}
        ${kpi("通过率", judged ? pct((c.pass || 0) / judged) : "—", `通过 ${c.pass || 0} / 有判定 ${judged}`, "")}
        ${kpi("问题", r.problems, `失败 ${c.fail || 0} · 不一致 ${c.mismatch || 0} · 受阻 ${c.blocked || 0}`, r.problems ? "var(--bad)" : "var(--ok)", iProb >= 0 ? jump(iProb) : "")}
        ${kpi("要人工处理", (r.partial_open || 0) + (r.skipped_open || 0), `待补测 ${r.partial_open || 0} · 待人工测 ${r.skipped_open || 0}`, (r.partial_open || r.skipped_open) ? "var(--warn)" : "", iPart >= 0 ? jump(iPart) : iMan >= 0 ? jump(iMan) : "")}
      </div>
      ${r.covered ? `<div style="margin:4px 0 2px">${stackBar(c, exp || r.covered, 8)}</div><div class="hint" style="font-size:11.5px">${VORDER.filter(v => c[v]).map(v => `${VERD[v][0]} ${c[v]}`).join(" · ")}</div>` : ""}
      <div class="rp-meta">${meta.filter(x => !x.startsWith("生成时间")).map(x => { const m = x.match(/^([^：]+)：(.*)$/); return m ? `<div>${esc(m[1])}</div><div>${rpMd(m[2]).replace(/^<p[^>]*>|<\/p>$/g, "")}</div>` : `<div></div><div>${esc(x)}</div>`; }).join("")}</div>
      <div class="rp-toc">${secs.map((x, i) => `<a href="javascript:void 0" onclick="${jump(i)}">${esc(x.title)}</a>`).join("")}</div>
    </div>`;
  const fold = /用例明细|未覆盖|测试会话/;
  const body = secs.map((x, i) => {
    let md = x.lines.join("\n");
    if(/结论概览/.test(x.title) && !r.regressed){   // 单轮的概览表已经变成上面的卡片，只留说明
      md = x.lines.filter(l => !/^\|/.test(l)).join("\n");
    }
    const rows = x.lines.filter(l => /^\|/.test(l)).length - 2;
    const inner = rpMd(md);
    if(!inner.replace(/<[^>]+>/g, "").trim()) return "";
    return fold.test(x.title)
      ? `<details class="card rp-sec" id="${sid(x, i)}"><summary><h2>${esc(x.title)}${rows > 0 ? `<span class="hint">　${rows} 条，点开查看</span>` : ""}</h2></summary>${inner}</details>`
      : `<div class="card rp-sec" id="${sid(x, i)}"><h2>${esc(x.title)}</h2>${inner}</div>`;
  }).join("");
  return `<div class="md rp">${head}${body}${sign ? `<div class="card rp-sec"><h2>确认</h2>${rpMd(sign)}</div>` : ""}</div>`;
}

/* ======================================================== 测试任务：按项目 → 版本归类的历史任务 + 各数据面板入口 */
const JL = {project: "", status: "", kind: "", version: "", text: "", data: null, showCancelled: false};
async function showJobs(project){
  if(project !== undefined && project !== null) JL.project = project;
  const el = $("#v-jobs");
  el.innerHTML = `<div class="page-head"><h1>测试任务</h1><span class="hint" id="jlCount"></span><span class="sp"></span><a href="#versions">版本测试 →</a></div>
    <div class="card" style="margin-bottom:14px;padding:12px 16px"><div class="row" style="margin:0">
      <select id="jlProject"><option value="">全部项目</option></select>
      <select id="jlStatus"><option value="">全部状态</option>${Object.entries(JSTAT).map(([k, [t]]) => `<option value="${k}">${t}</option>`).join("")}</select>
      <select id="jlKind"><option value="">全部类型</option><option value="test">执行测试</option><option value="brief">生成需求情报</option><option value="refresh">按最新代码刷新情报</option><option value="regress">回归测试</option></select>
      <select id="jlVersion"><option value="">全部版本</option></select>
      <input type="text" id="jlText" class="grow" placeholder="搜索任务标题、任务号、需求名、执行者…">
    </div></div>
    <div class="kpis" id="jlKpis"></div><div id="jlBody"><div class="empty">加载中…</div></div>`;
  ["jlProject", "jlStatus", "jlKind", "jlVersion"].forEach(id => $("#" + id).addEventListener("change", e => {
    JL[id.slice(2).toLowerCase()] = e.target.value;
    if(id === "jlProject") history.replaceState(null, "", "#jobs" + (JL.project ? "/" + encodeURIComponent(JL.project) : ""));
    renderJobs(); }));
  $("#jlText").addEventListener("input", e => { JL.text = e.target.value.trim(); renderJobs(); });
  await loadJobs();
  TIMERS.jobs = setInterval(() => { if(document.visibilityState === "visible" && (JL.data?.jobs || []).some(j => ["queued","running"].includes(j.status))) loadJobs(); }, 5000);
}
async function loadJobs(){
  const r = await GET("/api/jobs?limit=1000"); if(!r.ok) return; JL.data = r; renderJobs();
}
function renderJobs(){
  const all = JL.data?.jobs || [];
  const fill = (id, items, label, cur) => { const el = $(id); if(!el) return; el.innerHTML = `<option value="">${label}</option>` + items.map(x => `<option>${esc(x)}</option>`).join(""); el.value = cur; };
  fill("#jlProject", [...new Set(all.map(j => j.project))].sort(), "全部项目", JL.project);
  fill("#jlVersion", [...new Set(all.filter(j => !JL.project || j.project === JL.project).map(j => j.version).filter(Boolean))].sort().reverse(), "全部版本", JL.version);
  $("#jlStatus").value = JL.status; $("#jlKind").value = JL.kind; if(document.activeElement?.id !== "jlText") $("#jlText").value = JL.text;
  const q = JL.text.toLowerCase();
  const js = all.filter(j => (!JL.project || j.project === JL.project) && (!JL.status || j.status === JL.status) && (!JL.kind || j.kind === JL.kind)
    && (!JL.version || j.version === JL.version)
    && (!q || [j.title, j.id, j.version, j.claimed?.agent, j.created_by, j.summary].join(" ").toLowerCase().includes(q)));
  $("#jlCount").textContent = `共 ${all.length} 个任务，筛出 ${js.length} 个`;
  const n = st => js.filter(j => j.status === st && !j.orphaned).length, orph = js.filter(j => j.orphaned).length;
  const tests = js.filter(j => RUNK.includes(j.kind)), done = tests.reduce((a, j) => a + (j.progress?.done || 0), 0), tot = tests.reduce((a, j) => a + (j.progress?.total || 0), 0);
  $("#jlKpis").innerHTML = [["任务", js.length, `执行测试 ${tests.length} · 情报 / 定稿等 ${js.length - tests.length}${n("cancelled") ? ` · 已取消 ${n("cancelled")}` : ""}`],
    ["进行中", n("running") + n("queued") + orph, `AI 执行中 ${n("running")} · 等待领取 ${n("queued")}${orph ? ` · <span style="color:var(--bad)">AI 已断开 ${orph}</span>` : ""}`],
    ["待闭环", n("waiting"), "测完了，问题 / 待人工测还没处理完"],
    ["已完成", n("done"), n("failed") ? `<span style="color:var(--bad)">另有失败 ${n("failed")}</span>` : "问题全部闭环"],
    ["用例覆盖", `${done} / ${tot}`, "已出结论的用例 / 任务里的用例"]]
    .map(([l, v, sub]) => `<div class="kpi"><div class="l">${l}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`).join("");
  if(!js.length){ $("#jlBody").innerHTML = `<div class="card"><div class="empty">${all.length ? "没有符合条件的任务" : "还没有测试任务。到「版本测试」里选好需求 / 用例后点「开始测试」。"}</div></div>`; return; }
  const groups = {}; js.forEach(j => (groups[j.project] = groups[j.project] || []).push(j));
  $("#jlBody").innerHTML = Object.keys(groups).sort().map(p => { const g = groups[p];
    const act = g.filter(j => ["queued","running"].includes(j.status)).length;
    const open = jlProjOpen(p);
    return `<div class="card" style="margin-bottom:12px${open ? "" : ";padding-bottom:12px"}"><h2 class="grp-h jl-ph" style="${open ? "" : "margin-bottom:0"}" onclick="if(!event.target.closest('a'))jlToggleProj(${jsq(p)})" title="${open ? "收起" : "展开"}这个项目的任务"><span class="jl-caret">${open ? "▾" : "▸"}</span><b class="grp-p">${esc(p)}</b><span class="hint">　${g.length} 个任务${act ? ` · <span style="color:var(--ok)">进行中 ${act}</span>` : ""}</span><span class="sp"></span>
        <span class="hint"><a href="#versions/${encodeURIComponent(p)}">版本测试</a>　<a href="#ledger" onclick="LG.f={project:${jsq(p)}}">项目台账</a>　<a href="#intel/${encodeURIComponent(p)}">功能库</a></span></h2>
      ${open ? jlVersionGroups(p, g) : ""}</div>`; }).join("");
}
// 项目卡片里再按版本分组：新版本在前，没挂版本的放最后
const vcmp = (a, b) => { const x = String(a).split(/[.\-]/), y = String(b).split(/[.\-]/);
  for(let i = 0; i < Math.max(x.length, y.length); i++){ const d = (parseInt(x[i]) || 0) - (parseInt(y[i]) || 0); if(d) return d; } return String(a).localeCompare(String(b)); };
// 回归任务挂到它的主任务下面（主任务在同一组里才挂；被筛掉了就单独列）
function jlNest(list){
  const ids = new Set(list.map(j => j.id)), kids = {};
  list.forEach(j => { if(j.parent_job && ids.has(j.parent_job)) (kids[j.parent_job] = kids[j.parent_job] || []).push(j); });
  const out = [];
  list.filter(j => !(j.parent_job && ids.has(j.parent_job))).forEach(j => { out.push([j, false]); (kids[j.id] || []).sort((a, b) => (a.created || 0) - (b.created || 0)).forEach(k => out.push([k, true])); });
  return out;
}
// 已取消的任务默认收起；同类型同需求反复重建的（前面的被取消 / 失败），在最新那条上标「重试 ×N」
function jlFold(list){
  if(JL.status === "cancelled" || JL.showCancelled) return {list, hidden: 0};
  const sig = j => j.kind + "\u0001" + (j.features || []).join(",");
  const keep = list.filter(j => j.status !== "cancelled");
  keep.forEach(j => { delete j._retries; });
  const tagged = new Set();   // 每组同类同需求只在最新一条上标：它之前被取消的次数
  [...keep].sort((a, b) => (b.created || 0) - (a.created || 0)).forEach(j => {
    if(tagged.has(sig(j))) return; tagged.add(sig(j));
    const n = list.filter(x => x.status === "cancelled" && sig(x) === sig(j) && (x.created || 0) < (j.created || 0)).length;
    if(n) j._retries = n;
  });
  return {list: keep, hidden: list.length - keep.length};
}
// 版本分组可收起 / 展开：手动点过的记在 localStorage；没点过的，有进行中 / 待闭环任务的版本和最新版本默认展开，其余收起
const JL_VOPEN = (() => { try { return JSON.parse(localStorage.getItem("dq.jlVerOpen") || "{}"); } catch(e){ return {}; } })();
function jlVerOpen(key, dflt){ return key in JL_VOPEN ? JL_VOPEN[key] : !!dflt; }
function jlToggleVer(key, cur){ JL_VOPEN[key] = !cur; try { localStorage.setItem("dq.jlVerOpen", JSON.stringify(JL_VOPEN)); } catch(e){} renderJobs(); }
// 项目分组也可收起：点项目标题栏切换，记在 localStorage，默认展开
const JL_POPEN = (() => { try { return JSON.parse(localStorage.getItem("dq.jlProjOpen") || "{}"); } catch(e){ return {}; } })();
function jlProjOpen(p){ return p in JL_POPEN ? JL_POPEN[p] : true; }
function jlToggleProj(p){ JL_POPEN[p] = !jlProjOpen(p); try { localStorage.setItem("dq.jlProjOpen", JSON.stringify(JL_POPEN)); } catch(e){} renderJobs(); }
function jlVersionGroups(p, g){
  const vs = {}; g.forEach(j => (vs[j.version || ""] = vs[j.version || ""] || []).push(j));
  const newest = Object.keys(vs).filter(Boolean).sort((a, b) => vcmp(b, a))[0];
  return Object.keys(vs).sort((a, b) => !a ? 1 : !b ? -1 : vcmp(b, a)).map(v => { const {list, hidden} = jlFold(vs[v]);
    const act = list.filter(j => ["queued","running"].includes(j.status)).length, wait = list.filter(j => j.status === "waiting").length;
    const key = p + "\u0001" + v, open = jlVerOpen(key, act || wait || v === newest);
    return `<div class="row jl-vh" style="margin:14px 0 4px;gap:10px" onclick="if(!event.target.closest('a'))jlToggleVer(${jsq(key)}, ${open})" title="${open ? "收起" : "展开"}这个版本的任务"><span class="jl-caret">${open ? "▾" : "▸"}</span><b class="grp-v">${v ? esc(v) : "未关联版本"}</b><span class="hint">${list.length} 个任务${act ? ` · <span style="color:var(--ok)">进行中 ${act}</span>` : ""}${wait ? ` · <span style="color:var(--warn)">待闭环 ${wait}</span>` : ""}</span>
        ${v ? `<a class="hint" href="#versions/${encodeURIComponent(p)}/${encodeURIComponent(v)}">版本页 →</a>` : ""}</div>
      ${!open ? "" : list.length ? `<div class="tblscroll"><table><tr><th>任务</th><th>状态</th><th>进度</th><th>执行者</th><th>创建 / 完成</th><th>数据面板</th></tr>${jlNest(list).map(([j, child]) => jobRow(j, false, child)).join("")}</table></div>` : ""}
      ${!open ? "" : hidden ? `<div class="hint" style="margin-top:4px">已收起 ${hidden} 个已取消的任务，<a href="javascript:void 0" onclick="JL.showCancelled=true;renderJobs()">显示</a></div>` : JL.showCancelled && vs[v].some(j => j.status === "cancelled") ? `<div class="hint" style="margin-top:4px"><a href="javascript:void 0" onclick="JL.showCancelled=false;renderJobs()">收起已取消的任务</a></div>` : ""}`; }).join("");
}
// 老化提醒：等待领取超过 2 小时没人接的任务（多半忘了拉起 AI / 把提示词发给 Agent）
const JOB_STALE_H = 2;
function jobAging(j){
  if(j.status !== "queued" || j.orphaned || !j.created) return "";
  const h = (Date.now() / 1000 - j.created) / 3600;
  return h >= JOB_STALE_H ? `<span class="pill warn" style="font-size:11px" title="建了 ${fmtDur(Date.now() / 1000 - j.created)} 还没有 AI 领取：到任务详情「拉起 AI 开始」，或把提示词发给接了 device-qa 的 Agent；不需要了就取消">已等 ${h >= 24 ? Math.floor(h / 24) + " 天" : Math.floor(h) + " 小时"}</span>` : "";
}
// 撤销不了的写操作（测试号状态被改了）：任务行 / 监控条 / 任务详情统一醒目提示
function irrPill(list){
  return (list || []).length ? `<span class="pill bad" style="font-size:11px" title="撤销不了的写操作（测试号状态已被改，要披露 / 后续测试注意）：\n${esc(list.join("\n"))}">⚠ 写操作 ${list.length}</span>` : "";
}
// 按版本分组时版本号已经在组标题上：任务标题里的「：1.0.7 」去掉
function jobTitle(j, ver){
  const t = j.title || "";
  if(ver || !j.version) return t;
  return t.replace("：" + j.version + " ", "：").replace(new RegExp("\\s*" + j.version.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "$"), "") || t;
}
function jobRow(j, ver=true, child=false){
  const [sl, sk] = j.orphaned ? JORPH : JSTAT[j.status] || [j.status, "gray"], p = j.progress || {}, ss = j.sessions || [], test = RUNK.includes(j.kind);
  const href = `#job/${encodeURIComponent(j.id)}`;
  const links = [
    `<a href="${href}">详情</a>`,
    test && (ss.length ? `<a href="${ss.length === 1 ? "#session/" + encodeURIComponent(ss[0]) : href}">监控${ss.length > 1 ? `（${ss.length}）` : ""}</a>` : `<span class="hint" title="AI 还没开测试会话">监控</span>`),
    test && `<a href="#ledger" onclick="LG.f={project:${jsq(j.project)},job:${jsq(j.id)}}">台账</a>`,
    test && `<a href="javascript:void 0" onclick="showReport({project:${jsq(j.project)},job:${jsq(j.id)}})">报告</a>`,
    ver && j.version && `<a href="#versions/${encodeURIComponent(j.project)}/${encodeURIComponent(j.version)}">版本页</a>`].filter(Boolean).join("");
  return `<tr${child ? ' style="background:var(--panel-hover)"' : ""}><td${child ? ' style="padding-left:34px;position:relative"' : ""}>${child ? '<span class="hint" style="position:absolute;left:14px;top:9px">↳</span>' : ""}<a href="${href}" title="${esc(j.title)}"><b>${esc(jobTitle(j, ver))}</b></a> ${j.shared ? `<span class="pill gray" style="font-size:11px" title="从测试数据仓库同步过来，只能查看">${esc(j.tester || "同事")}</span> ` : ""}${irrPill(j.irreversible)}${j._retries ? ` <span class="pill gray" style="font-size:11px" title="同类型同需求之前建过 ${j._retries} 次又被取消（已收起）">重试 ×${j._retries + 1}</span>` : ""}<div class="subid">${esc(j.id)}${j.kind === "test" ? "" : " · " + (JKIND[j.kind] || j.kind)}${j.parent_job && !child ? ` · 回归自 <a href="#job/${encodeURIComponent(j.parent_job)}">${esc(j.parent_job)}</a>` : ""}</div>
      ${j.summary ? `<div class="hint" style="max-width:420px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(j.summary)}">AI 总结：${esc(j.summary)}</div>` : ""}</td>
    ${ver ? `<td>${esc(j.version || "—")}</td>` : ""}
    <td><span class="pill ${sk}"${j.orphaned ? ` title="${esc(j.note || "")}"` : ""}>${j.status === "running" && !j.orphaned ? '<span class="dot live" style="background:var(--ok)"></span>' : ""}${esc(sl)}</span>${jobAging(j) ? "<div>" + jobAging(j) + "</div>" : ""}</td>
    <td style="min-width:140px">${test ? `${p.done || 0} / ${p.total || 0}${stackBar(p.counts || {}, p.total, 6)}` : j.kind === "dryrun" ? `${j.items} 个用例` : `${(j.features || []).length || j.items} 个需求`}</td>
    <td>${esc(j.claimed?.agent || "—")}</td>
    <td class="hint" style="white-space:nowrap">${fmtT(j.created)}${j.finished ? `<div>完成 ${fmtT(j.finished)}</div>` : ""}</td>
    <td><div class="jlinks">${links}</div></td></tr>`;
}

/* ---------- 代码更新提示：后端改了自动重启（数据接口立刻就是新逻辑）；页面代码改了提示刷新 */
const BOOT = {};
setInterval(async () => {
  if(document.visibilityState !== "visible") return;
  let r; try { r = await (await fetch("/api/boot", {cache: "no-store"})).json(); } catch { return; }   // 重启中连不上，下次再看
  if(!r || !r.ok) return;
  if(BOOT.boot && r.boot !== BOOT.boot) toast("后台已更新为新代码", "ok", 4000);
  if(BOOT.web && r.web !== BOOT.web) toast(`页面代码已更新，<a href="javascript:location.reload()">点此刷新</a>`, "", 60000);
  if(r.reload_pending && !BOOT.pending) toast("后端代码已改，控制台还开着真机会话：结束会话后自动重启加载新代码", "", 8000);
  Object.assign(BOOT, {boot: r.boot, web: r.web, pending: r.reload_pending});
}, 3000);

/* ---------- 工具更新：后台定时检查 GitHub 上的新版本；有更新时顶部提示，点「立即更新」拉取工具和配置仓库，后端重启后页面自动刷新 */
const UPD = {data: null, busy: false, waitBoot: null};
function updDismissKey(u){ return "dq.upd.dismiss." + (u.latest || "") + "." + (u.behind || 0); }
async function checkUpdate(force){
  if(force) toast("正在检查工具更新…", "", 2500);
  const r = await GET("/api/update" + (force ? "?force=1" : ""), {quiet: !force}); if(!r?.ok) return;
  UPD.data = r; const u = r.update;
  if(force){ if(u.fetch_error) toast(esc(u.fetch_error), "bad", 6000);
    else if(!u.update_available) toast(`已是最新版本 v${esc(u.current)}`, "ok", 3500);
    else localStorage.removeItem(updDismissKey(u)); }
  renderUpdate();
}
function renderUpdate(){
  const bar = $("#updBar"), dot = $("#verUpd"); if(!bar || !UPD.data) return;
  const u = UPD.data.update, has = u.update_available;
  dot.innerHTML = has ? `<span class="upd-dot" title="有新版本，点击查看" onclick="localStorage.removeItem(updDismissKey(UPD.data.update));renderUpdate()">新版本</span>` : "";
  if(!has || localStorage.getItem(updDismissKey(u))){ bar.hidden = true; return; }
  const to = u.latest && u.latest !== u.current ? `v${esc(u.current)} → <b>v${esc(u.latest)}</b>` : `v${esc(u.current)}（远端有 ${u.behind} 个新提交）`;
  const notes = (u.notes || []).flatMap(e => (e.notes || []).map(n => `<li><span class="mono">v${esc(e.version)}</span> ${esc(n)}</li>`));
  const commits = !notes.length ? (u.commits || []).slice(0, 8).map(c => `<li class="mono">${esc(c)}</li>`) : [];
  const repos = (u.profile_repos || []).filter(x => x.behind).map(x => `${esc(x.name)}（落后 ${x.behind}）`);
  const sess = UPD.data.open_sessions;
  bar.innerHTML = `<div class="upd-main"><b>device-qa 有新版本</b>：${to}${u.latest_date ? `<span class="hint">（${esc(u.latest_date)}）</span>` : ""}
      ${u.reason ? `<div style="color:var(--bad);margin-top:4px">${esc(u.reason)}</div>` : `<div class="hint" style="margin-top:2px">更新会拉取工具代码${(u.profile_repos || []).length ? "和配置仓库" : ""}${repos.length ? "（" + repos.join("、") + "）" : ""}，控制台自动重启并刷新页面。${sess ? `<span style="color:var(--warn)">控制台开着 ${sess} 个真机会话，更新后要等会话结束才重启。</span>` : ""}已在跑的 AI 会话（MCP 进程）在 Agent 重启后用上新版本。</div>`}
      ${notes.length || commits.length ? `<ul class="upd-notes">${notes.join("") || commits.join("")}</ul>` : ""}</div>
    <div class="upd-acts">${u.can_update ? `<button class="primary" id="updGo" onclick="applyUpdate()">立即更新</button>` : ""}<button onclick="localStorage.setItem(updDismissKey(UPD.data.update), 1);renderUpdate()">稍后</button></div>`;
  bar.hidden = false;
}
async function applyUpdate(){
  if(UPD.busy) return; UPD.busy = true;
  const b = $("#updGo"); if(b){ b.disabled = true; b.textContent = "正在更新…"; }
  const r = await POST("/api/update/apply", {}); UPD.busy = false;
  if(!r?.ok){ if(b){ b.disabled = false; b.textContent = "立即更新"; } return; }
  const lines = r.results.map(x => `${x.ok ? "✓" : "✗"} ${esc(x.target)}：${esc(x.msg)}`).join("<br>");
  toast(`${r.ok ? "更新完成" : "部分没更新成功"}${r.from !== r.to ? `：v${esc(r.from)} → v${esc(r.to)}` : ""}<br>${lines}`, r.ok ? "ok" : "bad", 12000);
  if(!r.tool_changed){ checkUpdate(false); return; }
  if(r.reload_pending){ toast("控制台开着真机会话：结束会话后自动重启加载新版本，然后刷新页面", "", 10000); UPD.waitBoot = BOOT.boot || "?"; return; }
  if(r.restart){ UPD.waitBoot = BOOT.boot || "?"; $("#updBar").innerHTML = `<div class="upd-main"><b>正在重启控制台加载新版本…</b> 完成后页面自动刷新</div>`; return; }
  setTimeout(() => location.reload(), 800);   // 只改了页面 / 文档，不用重启后端
}
// 更新后等后端换成新进程再刷新页面（BOOT 由上面的代码更新轮询维护）
setInterval(() => { if(UPD.waitBoot && BOOT.boot && BOOT.boot !== UPD.waitBoot && UPD.waitBoot !== "?") location.reload();
  if(UPD.waitBoot === "?" && BOOT.boot) UPD.waitBoot = BOOT.boot; }, 1000);
setTimeout(() => checkUpdate(false), 1500);
setInterval(() => { if(document.visibilityState === "visible") checkUpdate(false); }, 10 * 60 * 1000);
