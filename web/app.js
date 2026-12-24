/* 做T复盘决策看板 - 前端渲染逻辑 */
"use strict";

/* ================= 条件详情面板 iframe 桥 =================
   条件详情面板通过 postMessage 请求本页面调用 get_signal_condition_detail() 并回传。 */
window.addEventListener("message", (e) => {
  if (!e.data || e.data.type !== "condition-detail-request") return;
  const { code, date } = e.data;
  Promise.resolve()
    .then(() => (window.pywebview && window.pywebview.api)
      ? window.pywebview.api.get_signal_condition_detail(code, date)
      : null)
    .then(detail => {
      if (e.source && e.source.postMessage) {
        e.source.postMessage({ type: "condition-detail-response", detail: detail || {} }, "*");
      }
    })
    .catch(() => {
      if (e.source && e.source.postMessage) {
        e.source.postMessage({ type: "condition-detail-response", detail: {} }, "*");
      }
    });
});

/* ================= 打开条件详情面板 ================= */
function openConditionDetail(code, name) {
  const url = `condition_detail_panel.html?code=${encodeURIComponent(code)}&date=${encodeURIComponent(state.date || new Date().toISOString().split('T')[0])}`;

  // 创建 modal 弹窗
  const overlay = document.createElement('div');
  overlay.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.5);display:flex;align-items:center;justify-content:center;z-index:9999;';

  const modal = document.createElement('div');
  modal.style.cssText = 'background:white;border-radius:10px;width:90%;max-width:650px;height:80vh;position:relative;box-shadow:0 10px 40px rgba(0,0,0,0.2);display:flex;flex-direction:column;';

  const header = document.createElement('div');
  header.style.cssText = 'padding:12px 16px;border-bottom:1px solid #e0e4e8;display:flex;justify-content:space-between;align-items:center;flex-shrink:0;';
  header.innerHTML = `<div style="font-weight:700;">${esc(name || code)} - 建仓条件详情</div><button style="background:none;border:none;font-size:24px;cursor:pointer;padding:0;width:32px;height:32px;display:flex;align-items:center;justify-content:center;">×</button>`;
  header.querySelector('button').onclick = () => overlay.remove();

  const iframe = document.createElement('iframe');
  iframe.src = url;
  iframe.style.cssText = 'width:100%;flex:1;border:none;';

  modal.appendChild(header);
  modal.appendChild(iframe);
  overlay.appendChild(modal);
  document.body.appendChild(overlay);
}

/* ================= 工具 ================= */
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}
function fmt(v, d) {
  if (v === null || v === undefined || v === "") return "—";
  const n = Number(v);
  if (isNaN(n)) return esc(v);
  return n.toLocaleString("zh-CN", { maximumFractionDigits: d == null ? 2 : d });
}
function clsOf(v, pos = "up", neg = "down") {
  if (v === null || v === undefined) return "neutral";
  const n = Number(v);
  if (isNaN(n) || n === 0) return "neutral";
  return n > 0 ? pos : neg;
}
// A股配色：盈利红 / 亏损绿（与 .up/.down 一致）
function pnlColor(v) {
  const n = Number(v);
  if (v === null || v === undefined || isNaN(n) || n === 0) return "#8b949e";
  return n > 0 ? "#e8531f" : "#229652";
}
function dayTypeBadge(t) {
  if (!t) return "";
  const map = { bull_day: "bull", bear_day: "bear", chop_day: "chop", reversal_day: "reversal" };
  const cls = map[t] || "chop";
  const label = { bull_day: "bull", bear_day: "bear", chop_day: "chop", reversal_day: "reversal" }[t] || t;
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}
function verdictBadge(v) {
  const map = { signal: "signal", approaching: "approach", weak: "weak", insufficient_data: "nodata", pending: "nodata", archived: "nodata" };
  const label = { signal: "signal", approaching: "approaching", weak: "weak", insufficient_data: "无数据", pending: "等待扫描", archived: "已停用" }[v] || v;
  // 2026-08-27: watch_signal（震荡市观察态：多头结构+浅回撤，只喂样本不出建议）独立样式，不再落入 weak
  if (v === "watch_signal") {
    return `<span class="badge" title="震荡市观察态：个股结构+回撤达标但市场无方向，signal 结构性不可达；不推飞书不出建议" style="background:#2a4a5a;color:#8ad4ff">观察</span>`;
  }
  return `<span class="badge ${map[v] || 'weak'}">${esc(label)}</span>`;
}
/* 2026-11-11 owner：「把 30min判定 列换成站上5日线的天数，用醒目的 logo 提示；
   注意是第一次站上5日线开始算起」。三张表（持仓股/建仓信号扫描/市场风向标）共用。
   口径由后端 `_ma5_streak` 计算：从这一轮第一次站上那天的**连续天数**，跌破即归零。 */
function ma5StreakHtml(n) {
  const d = Number(n);
  if (n === null || n === undefined || isNaN(d) || d <= 0) {
    return '<span class="cell-dim" title="未站上 5 日线（或日线缓存不足）。盘中按实时价判：现价跌破今日 MA5 即归零">—</span>';
  }
  /* 2026-11-11 逐个实验（5498 只 / 54.2 万段，scripts/experiment/ma5_streak_break_20261111.py）：
     平均 3.59 天破线、中位 3、75 分位 5、90 分位 7；已站上 ≥4 天 = 越过历史平均破线窗口，
     用**红色 + ⚠** 提醒回撤风险。 */
  const risk = d >= 4;
  const cls = d >= 7 ? " s-fire" : risk ? " s-hot" : d >= 3 ? " s-warm" : "";
  /* 2026-11-13：盘中当日那根由后端用**实时价**代入（不再等日线缓存落盘）⇒ 提示里说明口径。 */
  const tip = risk
    ? `连续站上 5 日线第 ${d} 天（从第一次站上算起）。历史 5498 只 / 54.2 万段：平均 3.6 天破线、`
      + `中位 3 天、75% 在 5 天内、90% 在 7 天内 ⇒ 已进入破线高发窗口，注意回撤/下杀风险`
      + `（破线本身是节奏提醒，不是必跌信号）。盘中当日那根用实时价代入。`
    : `连续站上 5 日线第 ${d} 天（从第一次站上算起；跌破即归零）。`
      + `历史平均 3.6 天破线、中位 3 天。盘中当日那根用实时价代入。`;
  return `<span class="ma5-streak${cls}" title="${tip}">${risk ? "⚠" : ""}🔥<b>${d}</b><i>天</i></span>`;
}
/* 2026-12-04 owner：本轮站上第 1 天时，显示「上一轮破 5 日线持续了几天」。 */
function ma5CurBreakHtml(n) {
  const d = Number(n);
  if (n === null || n === undefined || isNaN(d) || d <= 0) {
    return '<span class="cell-dim" title="当前站在 5 日线上">—</span>';
  }
  return `<span class="ma5-break" title="当前已连续跌破 5 日线的天数">${d}<i>天</i></span>`;
}
function ma5PrevBreakHtml(n) {
  const d = Number(n);
  if (n === null || n === undefined || isNaN(d) || d <= 0) {
    return '<span class="cell-dim" title="没有上一轮连续破 5 日线的记录（或历史不足）">—</span>';
  }
  return `<span class="ma5-break" title="上一轮连续跌破 5 日线的天数">${d}<i>天</i></span>`;
}
/* 2026-12-04 owner：另加「上一轮站上5日线的总天数」——
   当前这轮之前、最近一次连续站上 5 日线的天数；跌破后重新站上会更新。 */
function ma5PrevHtml(n) {
  const d = Number(n);
  if (n === null || n === undefined || isNaN(d) || d <= 0) {
    return '<span class="cell-dim" title="今天第一天跌破 5 日线时不显示上一轮天数；或历史不足">—</span>';
  }
  return `<span class="ma5-prev" title="上一轮连续站上 5 日线的总天数（当前这轮之前最近一次）">${d}<i>天</i></span>`;
}
function wrCell(w) {
  if (!w) return `<span class="cell-dim">—</span>`;
  const color = (w.wr === null || w.wr === undefined) ? "neutral"
    : (w.wr >= 0.5 ? "up" : "down");
  const wrTxt = w.wr === null || w.wr === undefined ? "—" : Math.round(w.wr * 100) + "%";
  return `<span class="num ${color}">${wrTxt}</span> <span class="cell-dim">${w.wins}W/${w.fails}F/${w.n}</span>`;
}
function statusEl(msg, cls) {
  const el = document.getElementById("status");
  if (!el) return;  // 防御：元素不存在时静默忽略
  el.className = "status " + (cls || "");
  el.textContent = msg;
}
// 轻提示：右上角浮层，约 4s 自动消失、不阻断操作，可堆叠。
// 用于"添加成功"这类无需用户确认的回执（顶部 #status 离操作区太远，等于没反馈）
function toast(msg, cls) {
  let host = document.getElementById("toastHost");
  if (!host) {
    host = document.createElement("div");
    host.id = "toastHost";
    host.className = "toast-host";
    document.body.appendChild(host);
  }
  const el = document.createElement("div");
  el.className = "toast " + (cls || "");
  el.textContent = msg;
  host.appendChild(el);
  setTimeout(() => {
    el.classList.add("leaving");
    setTimeout(() => el.remove(), 320);
  }, 4000);
}
// 结果模态窗：必须点掉才能继续。用于"失败"这类需要用户看清原因的情况。
// bodyHtml 由调用方拼装（需自行 esc 用户数据）
function showResultModal(title, bodyHtml, isErr) {
  const overlay = document.createElement("div");
  overlay.className = "modal-mask";
  overlay.innerHTML = `<div class="modal" style="width:520px;max-height:80vh">
    <div class="modal-title"><span class="${isErr ? "down" : "up"}">${esc(title)}</span>
      <button class="mini-btn" onclick="this.closest('.modal-mask').remove()">×</button></div>
    <div class="modal-body" style="font-size:12px;line-height:1.7">${bodyHtml}</div>
  </div>`;
  document.body.appendChild(overlay);
}
function nowTime() {
  const d = new Date();
  const p = n => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
// fix P0-2: 解析 scan_time（"YYYY-MM-DD HH:MM:SS" 或 ISO），返回距今秒数；无法解析返回 null
function scanAgeSec(scanTime) {
  if (!scanTime) return null;
  const t = Date.parse(String(scanTime).replace(" ", "T"));
  if (isNaN(t)) return null;
  return (Date.now() - t) / 1000;
}

/* ================= 数据加载 ================= */
let state = { date: null, payload: null, trend: [], accountsDetail: {},
              tradeHistory: null, accountList: [] };   // accountList: 历史成交为源的账户列表
let userPinnedDate = false;   // 用户手动选了历史日期时置 true，防止自动切回今天覆盖用户选择

// ===== 投递层保护（2026-10-10）：超时 + 在飞上限 =====
// 为什么要这两条（实测证据，见 t_io/logs/gui_thread_dumps.log 解析）：
//   · pywebview 对**每次** js_api 调用 `Thread(target=_call).start()` —— 无池无上限；
//   · 每个返回值都要经 `window.evaluate_js` → `self.webview.Invoke(...)`（**同步**编组回 UI 线程）
//     → `semaphore.acquire()`（**无超时**，edgechromium.py:160）。
//   · 实测一次卡死现场 68 个线程里 **25 个堵在这条返回路径上**（21 个躺在 semaphore.acquire，
//     4 个躺在 Invoke），另有 12 个在 pandas、4 个在网络。
//   ⇒ 只要某个返回值没送达，那个线程**永不退出**（线程数曾达 114）。这就是"卡死"而非"慢"：
//     挂住的调用连 `finally` 都跑不到，**根本不会出现在 gui_slow_calls.log 里**
//     （所以日志只有 43 条慢调用、进程里却有上百线程）。
// 两条对策：
//   1) **超时**：调用超过 _API_TIMEOUT_MS 就放弃等待。否则 `await` 永不 resolve，
//      配上「非重叠轮询」会让该轮询器**永久停摆**（我上一轮改动引入的风险）。
//   2) **在飞上限**：全局最多 _API_MAX_INFLIGHT 个并发。到达率不必超过服务率就能靠堆积
//      把队列撑爆——限流把队列钉成有界。
const _API_TIMEOUT_MS = 20000;
// 少数**本质长时**的后端方法不能套 20s：`recompute_pb` 要重放整日建仓扫描（自身注释即写
// 「约需 1-2 分钟」）⇒ 套 20s 必然报「重跑失败: 超时」而后端其实已经算完、结果被丢弃。
// 这类方法要么走轮询（如全池突破扫描 get_breakout_scan），要么在此显式放宽上限（仅防后端僵死）。
// 2026-10-21：`load_stock_chart` 单独放宽到 45s。栈证据（gui_freeze.log 15:29）：进程被
// 技术标签批算（get_trend30/背离）吃满时，开图请求会在队列里等到 20s 超时并**丢弃结果**，
// 用户看到「K线加载失败」。放宽后同一场景只是慢，不会白开一次。
// 2026-11-13：异常监控池 / 避风港湾整表重算（254 行的建仓符合度 + 技术标签 + 均线回站），
// 空闲时 ~3.5s、进程被猎手批量取数吃满时会到 15~30s。原来套 20s ⇒ 正好在临界上，
// 用户看到「后端 load_abnormal_pool 超时 20000ms（投递层积压，该次结果已弃）」，
// 而后端其实算完了、只是结果被弃 ⇒ 表永远空着。这两个是**整表**接口（不像报价那样
// 10s 轮询），放宽到 45s/30s：最坏只是慢一拍，不会白算一次。
// 2026-11-16：池子涨到 571 只 / 844 行后，整表冷算实测 30~50s（涨停阶段 22s + 标签里的
// ma5_streak 9s + 建仓符合度 7.6s），45s 正好卡在临界上 ⇒ 重启 GUI 后第一次进「手动盘」
// 必报「load_abnormal_pool 超时 45000ms」。放宽到 120s：重启后首次久一点，但不会白算一次。
const _API_TIMEOUT_OVERRIDE = { recompute_pb: 300000, load_stock_chart: 45000,
  load_abnormal_pool: 120000, load_shelter_pool: 120000,
  // 2026-12-05：池子 3820→5937 后整包 5.9MB，桥接 + 首帧解析在 CPU 被猎手/重算占满时
  // 会卡过 20s ⇒ 报「超时、该次结果已丢弃」，表永远空着。猎手是整表接口，放宽到 60s。
  load_hunter: 60000,
  // 2026-12-08：「添加历史交割单」要先把文件解析一遍探账户列、再解析一遍建账（PDF 更慢），
  // 20s 在 CPU 被占满时可能不够 ⇒ 两个导入入口都放宽到 120s（用户主动点击、可等待）。
  import_trade_history: 120000, import_trade_statement: 120000 };
const _API_MAX_INFLIGHT = 6;
let _apiInflight = 0;
let _apiTimeoutCnt = 0;
let _lastReportAt = 0;      // 上报节流（见 apiCall 末尾注释）
let _lastApiMs = 0;         // 最近一次 apiCall 耗时 ms（P0-7 被动 ping 的拥堵探针依据）

// ---- 2026-11-23（P2-3）：诊断上报升级 tab + 关联 rid（慢日志 JSONL 化）----
// rid 让同一次 apiCall 的「慢调用 + 超时 + jsblock/ping」能在 jsonl 里串成一条链：
// 从「什么慢」归因到「在哪个 tab、哪一次调用链上慢」。
let _diagRidSeq = 0;
function _diagRid() { _diagRidSeq++; return Date.now().toString(36) + "-" + _diagRidSeq; }
function _diagTab() {
  try {
    const el = document.querySelector(".sidebar-item.active");
    return (el && el.dataset && el.dataset.tab) || "";
  } catch (e) { return ""; }
}
// fire-and-forget 上报（不占 apiCall 在飞名额）；返回 promise 时吞掉 rejection
// —— 旧后端（GUI 未重启）参数个数不符会 reject，绝不能让诊断埋点炸出未捕获异常。
function _reportSlow(name, ms, rid) {
  try {
    const api = window.pywebview && window.pywebview.api;
    if (!api || typeof api.report_slow_call !== "function") return;
    const r = api.report_slow_call(name, Math.round(ms), _diagTab(), rid || _diagRid());
    if (r && typeof r.catch === "function") r.catch(() => {});
  } catch (e) { /* 静默 */ }
}
function _reportDiag(kind, value, note, rid) {
  try {
    const api = window.pywebview && window.pywebview.api;
    if (!api || typeof api.report_client_diag !== "function") return;
    const r = api.report_client_diag(kind, Math.round(value), note || "", _diagTab(), rid || _diagRid());
    if (r && typeof r.catch === "function") r.catch(() => {});
  } catch (e) { /* 静默 */ }
}

/* ===== 2026-12-17 架构级滚动优先：用户滚动期间把重绘挪到滚动停止后（180ms 空闲）=====
   实测（CDP trace/bench）：手动盘滚动卡顿主要来自滚动中抢主线程的重活——
   嵌套滚动容器(已移除)、每 10s 重建 liveBody/整格 HTML、60s 全量重绘、ECharts setOption。
   策略：passive scroll 监听只记「正在滚」；重函数在里面 `_deferHeavy(key, fn)` 登记
   最后一次调用（同 key 最新覆盖），停止滚动后统一 flush；滚动过程零 DOM 重活。 */
const _SCROLL_IDLE_MS = 180;
let _scrollBusyUntil = 0;
let _scrollIdleTimer = null;
let _scrollIdleJobs = {};
function _isScrolling() { return performance.now() < _scrollBusyUntil; }
function _deferHeavy(key, fn) {
  if (!_isScrolling()) {
    try { fn(); } catch (e) { /* 与调用方原语义一致：渲染异常不许打断 */ }
    return;
  }
  _scrollIdleJobs[key] = fn;   // 同一块只保留最新一帧，滚完一次性补画
}
function _flushScrollIdleJobs() {
  _scrollIdleTimer = null;
  if (performance.now() < _scrollBusyUntil) {
    _scrollIdleTimer = setTimeout(_flushScrollIdleJobs, 80);
    return;
  }
  const jobs = _scrollIdleJobs;
  _scrollIdleJobs = {};
  Object.keys(jobs).forEach(k => {
    try { jobs[k](); } catch (e) { /* 静默 */ }
  });
}
function _initScrollPerf() {
  const c = document.querySelector(".content");
  if (!c || c._scrollPerfBound) return;
  c._scrollPerfBound = true;
  c.addEventListener("scroll", () => {
    _scrollBusyUntil = performance.now() + _SCROLL_IDLE_MS;
    if (_scrollIdleTimer) clearTimeout(_scrollIdleTimer);
    _scrollIdleTimer = setTimeout(_flushScrollIdleJobs, _SCROLL_IDLE_MS + 20);
  }, { passive: true });
}

async function apiCall(name, ...args) {
  if (!window.pywebview || !window.pywebview.api) {
    throw new Error("未运行在 pywebview 环境（请用 python gui.py 启动）");
  }
  // pywebview 的 `window.pywebview.api` 先建成**空对象**（api.js），稍后由 finish.js 挂上方法。
  // 若调用落在该窗口内 ⇒ 报 "window.pywebview.api[name] is not a function"（桥接就绪竞态）。
  // 此处等到方法真正可调用再发起（最多 4s），避免首帧误报「无法连接后端」。
  if (typeof window.pywebview.api[name] !== "function") {
    const _deadline = Date.now() + 4000;
    while (typeof (window.pywebview.api || {})[name] !== "function" && Date.now() < _deadline) {
      await new Promise(r => setTimeout(r, 100));
    }
    if (typeof window.pywebview.api[name] !== "function") {
      throw new Error(`后端方法 ${name} 不可用（pywebview 桥接未就绪，或后端进程未重启）`);
    }
  }
  // 等空位（最多 30s，避免无界堆积；等不到就照常放行，宁可直接超时也不要静默吞掉）
  const _qDeadline = Date.now() + 30000;
  while (_apiInflight >= _API_MAX_INFLIGHT && Date.now() < _qDeadline) {
    await new Promise(r => setTimeout(r, 40));
  }
  _apiInflight++;
  const _t0 = performance.now();
  const _rid = _diagRid();   // P2-3：本次调用链关联 id（慢/超时上报串成一条链）
  const _cap = _API_TIMEOUT_OVERRIDE[name] || _API_TIMEOUT_MS;
  let _timedOut = false;
  try {
    return await Promise.race([
      window.pywebview.api[name](...args),
      new Promise((_, rej) => setTimeout(() => {
        _timedOut = true;
        rej(new Error(`后端 ${name} 超时 ${_cap}ms（投递层积压，该次结果已丢弃）`));
      }, _cap)),
    ]);
  } finally {
    _apiInflight--;
    const _dt = performance.now() - _t0;
    _lastApiMs = _dt;   // P0-7：记录最近一次调用耗时（含 ping 自身——慢 ping 会维持探测，快 ping 一拍即停）
    // ⚠️ 上报本身是个 js_api 调用（会新起线程 + 占用 UI 线程返回通道）。冻结时"每次调用都慢"
    // ⇒ 每次都再触发一次上报 = **把队列翻倍**。故全局节流：2s 内至多上报一次。
    // ⚠️ 注意写法：**绝不能在 finally 里 `return`** —— JS 中 finally 的 return 会**覆盖**
    // try 的返回值，那样几乎每次 apiCall 都会返回 undefined、整个界面作废。故用 if 包住。
    const _now = Date.now();
    if (_now - _lastReportAt >= 2000) {
      _lastReportAt = _now;
      if (_timedOut) {
        _apiTimeoutCnt++;
        // 超时单独记一笔（这类调用不会走慢调用上报：挂住的调用连 finally 都跑不到，日志里是隐形的）
        _reportDiag("api_timeout", _dt, String(name), _rid);
      } else if (_dt >= 800 && name !== "report_slow_call") {
        _reportSlow(name, _dt, _rid);
      }
    }
  }
}

async function loadAndRender(date, silent) {
  if (!silent) statusEl("加载中...");
  try {
    const payload = await apiCall("load_day", date);
    if (payload.error) {
      statusEl(payload.error, "err");
      return;
    }
    state.date = payload.date;
    state.payload = payload;
    // 2026-11-22（P2-5）：启动三小件随 load_day 一并回来（省 3 次启动扇出）——
    // 重点关注星标 / 猎手标红 / 周线MACD上次轮巡；键缺失（旧后端）时各函数回退原端点。
    loadFocusCodes(payload.focus_codes);
    loadRedMarks(payload.red_marks);
    loadWeeklyMacdLastStatus(payload.weekly_macd_status);
    loadMonthlyMacdLastStatus(payload.monthly_macd_status);
    // 独立配置（账户总资金+已实现亏损），不随 holdings.json 更新丢失
    portfolioCfg = (payload.portfolio_config) || { accounts: {}, realized_loss: {} };
    // 文件版本指纹基线（本次 loadAndRender 自己会重拉下面这些面板 ⇒ 只记基线）
    _applyStateRev(payload.state_revision, true);
    // 账户详细信息（统一源头）
    state.accountsDetail = (payload.accounts_detail) || {};
    renderAll(payload);

    // K1 KPI（manual 做T 已于 2026-09-14 下线）；2026-10-10 KPI 区块整体删除，不再渲染
    // 行情条 + 大盘趋势（静态，一次拉取）
    // 持仓日线体检（超买/顶背离）
    loadOBAnalysis();
    loadMarketBeacon();          // 🧭 市场风向标（独立 section，自带调度）
    apiCall("load_quotes").then(q => updateSidebarSummary((q && q.quotes) || [])).catch(() => {});
    loadAutoPnl();
    refreshAccountLabels();   // 全站账户列表（历史成交为源）：一次拉取，导入后刷新
    // 2026-11-02 owner：点「刷新」/轮询重载时，图表分析（交割单台账）也要跟着更新。
    // 静默轮询走 30s 客户端缓存（便宜）；手动刷新强制重拉。
    loadTradeHistory(!silent);

    // 今日则进入实时模式
    const isToday = date === todayStr();
    // 指数板只在今日展示（避免看历史日期时混入实时行情）；背离条是全局告警，两种情形都刷新
    const _ibw = document.getElementById("indexBoardWrap");
    if (_ibw) _ibw.style.display = isToday ? "" : "none";
    if (isToday) {
      await refreshLive(true);       // 立即拉一次 live + console（内含 refreshIndexBoard）
      startLivePoll();               // 10s 实时（建仓信号/人工确认闸已并入这一拍）
      // 2026-10-28：独立的 5s `startSignalPoll` 已下线 —— `poll_new_position_signals`
      // 现在是 `poll_live_bundle` 里的一个键。代价是信号提示最迟晚 5s 出现，
      // 换来少一个常驻轮询器（每拍一次 0.5~3s 的桥往返）。
      ensureAudio();                 // 尝试解锁音频
    } else {
      stopLivePoll();
      renderLive(null, false);       // 显示"非今日"
      refreshIndexDivergence();      // 全局背离条：非今日视图也反映实时告警
    }
    statusEl(`已加载 ${payload.date}${isToday ? " · 实时模式" : ""} · ${nowTime()}`, "ok");
  } catch (e) {
    statusEl("加载失败: " + e.message, "err");
  }
}

/* ===== 重点关注标记（2026-10-31 owner）=====
   五个表（持仓30min体检/建仓信号扫描/异常监控池/避风港湾/选股猎手）每行一颗星：
   点击变**紫色**=我重点盯的票，再点取消。后端存 t_io/state/focus_stocks.json
   （`toggle_focus`/`load_focus_codes`），跨重启有效。
   ⚠️ 只是人工标记：不参与判定/排序/推送；颜色刻意用紫色 `#8250df`，与
   红（涨/风险）、绿（跌/通过）、橙（盯紧）、黄（预警）都不撞色。 */
let FOCUS_SET = new Set();
let FOCUS_META = {};        // {code: {src, ago, at}} —— ago=距最近一次周线翻红几周（手动标记为 null）
/* 紫色深浅（2026-10-31 owner：「新翻红和已翻红很久用紫色变化区分，翻红越久越深」）：
   · 手动标记 / 无 ago → 基准紫 #8250df
   · 本周刚翻红（ago=0）→ **最浅** #d0b7fb
   · 12 周及以上       → **最深** #4c1d95
   线性插值。只影响颜色，不参与任何判定。 */
function focusColor(code) {
  const m = FOCUS_META[String(code || "").split("_")[0]];
  if (!m || m.ago === null || m.ago === undefined || isNaN(Number(m.ago))) return "#8250df";
  return focusBand(m.ago).c;
}
/* 色带（2026-10-31 owner：连续渐变区分度太小，改成**四档强对比**）：
   0 周=本周 · 1–3 周=4 周内 · 4–7 周=8 周内 · ≥8 周=更久（越久越深）。 */
function focusColorByAgo(ago) { return focusBand(ago).c; }
function focusBand(ago) {
  const a = Number(ago);
  if (!isFinite(a)) return { c: "#8250df", n: "" };
  if (a <= 0) return { c: "#a78bfa", n: "0" };
  if (a <= 3) return { c: "#8b5cf6", n: String(a) };
  if (a <= 7) return { c: "#6d28d9", n: String(a) };
  return { c: "#3b0f78", n: a > 99 ? "99+" : String(a) };
}
function focusTip(code) {
  const m = FOCUS_META[String(code || "").split("_")[0]];
  if (!m) return "";
  const isMonth = String(m.src || "").startsWith("monthly_macd");
  if (m.ago === null || m.ago === undefined) return m.src && m.src !== "manual" ? `来源 ${m.src}` : "手动标记";
  return `${isMonth ? "月线" : "周线"} MACD 翻红 ${m.ago} ${isMonth ? "月" : "周"}前（越久颜色越深 · 来源 ${m.src || "weekly_macd"}）`;
}
/* 2026-12-17 owner：「月线MACD轮询也需要像图片中的个股增加一个logo 但是要和周线MACD区分开」。
   周线=紫色 ★ + 周数；月线=青色 🌙 + 月数（4 档深浅），独立 .focus-moon 视觉。
   同一只票周线/月线同时命中时：主标照旧画周线/手工星，另挂一枚月线 🌙 标（不互相覆盖）。 */
function _focusMonthlyPrimary(code) {
  const m = FOCUS_META[String(code || "").split("_")[0]] || {};
  return String(m.src || "").startsWith("monthly_macd");
}
function _focusMonthlyInfo(code) {
  const m = FOCUS_META[String(code || "").split("_")[0]] || {};
  if (String(m.src || "").startsWith("monthly_macd")) return { src: m.src, ago: m.ago, at: m.at };
  if (m.monthly && typeof m.monthly === "object") return m.monthly;
  return null;
}
function focusMonthlyBand(ago) {
  const a = Number(ago);
  if (ago === null || ago === undefined || !isFinite(a)) return { c: "#0e7490", n: "" };
  if (a <= 0) return { c: "#0891b2", n: "0" };
  if (a <= 2) return { c: "#0e7490", n: String(a) };
  if (a <= 5) return { c: "#155e75", n: String(a) };
  return { c: "#164e63", n: a > 99 ? "99+" : String(a) };
}
function focusMonthlyTip(info) {
  if (!info) return "";
  if (info.ago === null || info.ago === undefined)
    return `月线 MACD 标记（来源 ${info.src || "monthly_macd"}）`;
  return `月线 MACD 翻红 ${info.ago} 月前（越久颜色越深 · 来源 ${info.src || "monthly_macd"}）`;
}
function _focusMoonBadge(c, info) {
  const band = focusMonthlyBand(info && info.ago);
  return `<span class="focus-moon-badge" data-moon-code="${esc(c)}" style="background:${band.c}"`
    + ` title="${esc(focusMonthlyTip(info))}">🌙${band.n ? `<span class="focus-ago">${band.n}</span>` : ""}</span>`;
}
function focusStarHtml(code, cls) {
  const c = String(code || "").split("_")[0];
  if (!c) return "";
  const on = FOCUS_SET.has(c);
  const m = FOCUS_META[c] || {};
  const mInfo = on ? _focusMonthlyInfo(c) : null;
  const isMonthPrimary = on && _focusMonthlyPrimary(c);
  if (!on) {
    const tip = "标记为重点关注";
    return `<button class="focus-star${cls ? " " + cls : ""}" data-focus-code="${esc(c)}"`
      + ` onclick="event.stopPropagation();toggleFocus(this)"`
      + ` ondblclick="event.stopPropagation()" title="${esc(tip)}">☆</button>`;
  }
  if (isMonthPrimary) {
    const band = focusMonthlyBand(mInfo && mInfo.ago);
    const tip = "月线 MACD 标记（点击取消）"
      + (mInfo ? String.fromCharCode(10) + focusMonthlyTip(mInfo) : "");
    return `<button class="focus-star focus-moon on${cls ? " " + cls : ""}" data-focus-code="${esc(c)}"`
      + ` onclick="event.stopPropagation();toggleFocus(this)"`
      + ` ondblclick="event.stopPropagation()" title="${esc(tip)}" style="background:${band.c}">`
      + `🌙${band.n ? `<span class="focus-ago">${band.n}</span>` : ""}</button>`;
  }
  const extra = focusTip(c);
  const tip = "已标记重点关注（点击取消）"
    + (extra ? String.fromCharCode(10) + extra : "");
  const band = (m && m.ago !== null && m.ago !== undefined && !isNaN(Number(m.ago)))
    ? focusBand(m.ago) : null;
  const style = ` style="background:${focusColor(c)}"`;
  const body = `★${band ? `<span class="focus-ago">${band.n}</span>` : ""}`;
  return `<button class="focus-star on${cls ? " " + cls : ""}" data-focus-code="${esc(c)}"`
    + ` onclick="event.stopPropagation();toggleFocus(this)"`
    + ` ondblclick="event.stopPropagation()" title="${esc(tip)}"${style}>${body}</button>`
    + (mInfo ? _focusMoonBadge(c, mInfo) : "");
}
/* 全池轮巡：周线 MACD 柱子翻红 → 自动标紫（2026-10-31 owner）
   按钮在顶栏（#wmScanBtn）。后端 `start_weekly_macd_scan` 后台跑（4 线程、零网络、
   只读本地日线缓存），前端每 1.2s 轮询 `weekly_macd_status` 直到 running=false，
   然后重拉关注表 → 星标自动变紫。只加不删：人工标记不会被清掉。 */
let _wmTimer = null;
/* 上次轮巡摘要（后端落盘 weekly_macd_scan.json）——启动时拉到按钮 title 里，
   重启 GUI 后也能看到"上次什么时候跑的、标了几只"。 */
async function loadWeeklyMacdLastStatus(pre) {
  const btn = document.getElementById("wmScanBtn");
  if (!btn) return;
  try {
    // P2-5：load_day 已带 `weekly_macd_status` 键时直接用，否则回退独立端点
    const st = pre !== undefined ? pre : await apiCall("weekly_macd_status");
    const last = st && st.last;
    if (!last || !last.finished_at) return;
    if (btn.dataset.baseTip === undefined) btn.dataset.baseTip = btn.title || "";
    const n = (last.hits || []).length;
    btn.title = `上次轮巡 ${last.finished_at}：扫 ${Number(last.total || 0)} 只，新标紫 ${n} 只`
      + (last.error ? `（出错：${last.error}）` : "")
      + (btn.dataset.baseTip ? String.fromCharCode(10) + btn.dataset.baseTip : "");
  } catch (e) { /* 旧进程没有该接口：忽略 */ }
}
async function runWeeklyMacdScan() {
  const btn = document.getElementById("wmScanBtn");
  if (!btn || btn.dataset.running === "1") return;
  if (typeof _apiReady === "function" && !_apiReady()) {
    statusEl("后端未就绪，稍后再试", "err");
    return;
  }
  btn.dataset.running = "1";
  const label = btn.textContent;
  const sel = document.getElementById("wmScanMode");
  const mode = (sel && sel.value) || "red";
  const modeCn = { red: "红柱（当前）", flip: "本周刚翻红", recent: "近4周翻红", recent4: "近4周翻红", recent8: "近8周翻红" }[mode] || mode;
  try {
    const r = await apiCall("start_weekly_macd_scan", null, mode);
    if (!r) throw new Error("无返回");
    if (r.running) { statusEl("轮巡已在进行中，继续等结果…"); }
    else if (r.started === false) throw new Error(r.error || "未启动");
    const total = Number(r.total || 0);
    statusEl(`周线MACD轮巡中（${modeCn}）… 0/${total}`);
    const poll = async () => {
      let st = null;
      try { st = await apiCall("weekly_macd_status"); } catch (e) { /* 下一跳重试 */ }
      if (!st) {
        statusEl("轮巡状态读取失败（可稍后重试）", "err");
        delete btn.dataset.running; btn.textContent = label;
        return;
      }
      const done = Number(st.done || 0), tot = Number(st.total || 0);
      btn.textContent = `🟣 轮巡中 ${done}/${tot}`;
      statusEl(`周线MACD轮巡中（${modeCn}）… ${done}/${tot}`);
      if (st.running) { _wmTimer = setTimeout(poll, 1200); return; }
      delete btn.dataset.running; btn.textContent = label;
      await loadFocusCodes();
      syncFocusStars();
      if (st.error) { statusEl("轮巡出错：" + st.error, "err"); return; }
      const added = (st.hits || []), matched = (st.matched || []);
      if (st.finished_at) {
        if (btn.dataset.baseTip === undefined) btn.dataset.baseTip = btn.getAttribute("title") || "";
        const _base = btn.dataset.baseTip ? String.fromCharCode(10) + btn.dataset.baseTip : "";
        btn.title = `上次轮巡 ${st.finished_at}：扫 ${Number(st.total || 0)} 只，`
          + `新标紫 ${added.length} 只` + _base;
      }
      if (!added.length && !matched.length) statusEl(`轮巡完成（${modeCn}）：没有命中的票`, "ok");
      else statusEl(`轮巡完成（${modeCn}）：新标紫 ${added.length} 只`
        + (matched.length > added.length ? `（命中 ${matched.length}，其余已在关注）` : ""), "ok");
    };
    _wmTimer = setTimeout(poll, 800);
  } catch (e) {
    delete btn.dataset.running; btn.textContent = label;
    statusEl("轮巡失败：" + (e && e.message || e), "err");
  }
}

/* 全池轮巡：月线 MACD 柱子翻红 → 自动标紫（2026-12-17 owner：「增加一个月线MACD轮询」）
   与周线轮巡同形状：后端 start_monthly_macd_scan 后台跑（月收盘序列、4 线程、零网络），
   前端每 1.2s 轮询 monthly_macd_status；只加不删（人工/周线标记均不动，只刷新 monthly_macd 自身）。 */
let _mmTimer = null;
async function loadMonthlyMacdLastStatus(pre) {
  const btn = document.getElementById("mmScanBtn");
  if (!btn) return;
  try {
    const st = pre !== undefined ? pre : await apiCall("monthly_macd_status");
    const last = st && st.last;
    if (!last || !last.finished_at) return;
    if (btn.dataset.baseTip === undefined) btn.dataset.baseTip = btn.title || "";
    const n = (last.hits || []).length;
    btn.title = `上次月线轮巡 ${last.finished_at}：扫 ${Number(last.total || 0)} 只，新标紫 ${n} 只`
      + (last.error ? `（出错：${last.error}）` : "")
      + (btn.dataset.baseTip ? String.fromCharCode(10) + btn.dataset.baseTip : "");
  } catch (e) { /* 旧进程没有该接口：忽略 */ }
}
async function runMonthlyMacdScan() {
  const btn = document.getElementById("mmScanBtn");
  if (!btn || btn.dataset.running === "1") return;
  if (typeof _apiReady === "function" && !_apiReady()) {
    statusEl("后端未就绪，稍后再试", "err");
    return;
  }
  btn.dataset.running = "1";
  const label = btn.textContent;
  const sel = document.getElementById("mmScanMode");
  const mode = (sel && sel.value) || "red";
  const modeCn = { red: "红柱（当前）", flip: "本月刚翻红", recent: "近4月翻红", recent4: "近4月翻红", recent8: "近8月翻红" }[mode] || mode;
  try {
    const r = await apiCall("start_monthly_macd_scan", null, mode);
    if (!r) throw new Error("无返回");
    if (r.running) { statusEl("月线轮巡已在进行中，继续等结果…"); }
    else if (r.started === false) throw new Error(r.error || "未启动");
    const total = Number(r.total || 0);
    statusEl(`月线MACD轮巡中（${modeCn}）… 0/${total}`);
    const poll = async () => {
      let st = null;
      try { st = await apiCall("monthly_macd_status"); } catch (e) { /* 下一跳重试 */ }
      if (!st) {
        statusEl("月线轮巡状态读取失败（可稍后重试）", "err");
        delete btn.dataset.running; btn.textContent = label;
        return;
      }
      const done = Number(st.done || 0), tot = Number(st.total || 0);
      btn.textContent = `🟣 月线轮巡中 ${done}/${tot}`;
      statusEl(`月线MACD轮巡中（${modeCn}）… ${done}/${tot}`);
      if (st.running) { _mmTimer = setTimeout(poll, 1200); return; }
      delete btn.dataset.running; btn.textContent = label;
      await loadFocusCodes();
      syncFocusStars();
      if (st.error) { statusEl("月线轮巡出错：" + st.error, "err"); return; }
      const added = (st.hits || []), matched = (st.matched || []);
      if (st.finished_at) {
        if (btn.dataset.baseTip === undefined) btn.dataset.baseTip = btn.getAttribute("title") || "";
        const _base = btn.dataset.baseTip ? String.fromCharCode(10) + btn.dataset.baseTip : "";
        btn.title = `上次月线轮巡 ${st.finished_at}：扫 ${Number(st.total || 0)} 只，`
          + `新标紫 ${added.length} 只` + _base;
      }
      if (!added.length && !matched.length) statusEl(`月线轮巡完成（${modeCn}）：没有命中的票`, "ok");
      else statusEl(`月线轮巡完成（${modeCn}）：新标紫 ${added.length} 只`
        + (matched.length > added.length ? `（命中 ${matched.length}，其余已在关注）` : ""), "ok");
    };
    _mmTimer = setTimeout(poll, 800);
  } catch (e) {
    delete btn.dataset.running; btn.textContent = label;
    statusEl("月线轮巡失败：" + (e && e.message || e), "err");
  }
}

async function loadFocusCodes(pre) {
  try {
    // P2-5：load_day 已带 `focus_codes` 键时直接用，否则回退独立端点
    const r = pre !== undefined ? pre : await apiCall("load_focus_codes");
    FOCUS_SET = new Set((r && r.codes) || []);
    FOCUS_META = (r && r.items) || {};
    syncFocusStars();
  } catch (e) { /* 桥未就绪：用空集，星标先按未标记渲染 */ }
}
function syncFocusStars() {
  document.querySelectorAll("button.focus-star[data-focus-code]").forEach(btn => {
    const code = btn.getAttribute("data-focus-code");
    const on = FOCUS_SET.has(code);
    const mInfo = on ? _focusMonthlyInfo(code) : null;
    const isMonthPrimary = on && _focusMonthlyPrimary(code);
    btn.classList.toggle("on", on);
    btn.classList.toggle("focus-moon", isMonthPrimary);
    if (!on) {
      btn.title = "标记为重点关注";
      btn.style.background = "";
      btn.style.color = "";
      btn.innerHTML = "☆";
    } else if (isMonthPrimary) {
      const band = focusMonthlyBand(mInfo && mInfo.ago);
      const tip = "月线 MACD 标记（点击取消）"
        + (mInfo ? String.fromCharCode(10) + focusMonthlyTip(mInfo) : "");
      btn.title = tip;
      btn.style.background = band.c;
      btn.style.color = "#fff";
      const body = "🌙" + (band.n ? `<span class="focus-ago">${band.n}</span>` : "");
      if (btn.innerHTML !== body) btn.innerHTML = body;
    } else {
      const extra = focusTip(code);
      btn.title = "已标记重点关注（点击取消）"
        + (extra ? String.fromCharCode(10) + extra : "");
      btn.style.background = focusColor(code);
      btn.style.color = "#fff";
      const mm = FOCUS_META[code];
      const hasAgo = mm && mm.ago !== null && mm.ago !== undefined && !isNaN(Number(mm.ago));
      const _body = "★" + (hasAgo ? `<span class="focus-ago">${focusBand(mm.ago).n}</span>` : "");
      if (btn.innerHTML !== _body) btn.innerHTML = _body;
    }
    const tr = btn.closest("tr");
    if (tr) {
      tr.classList.toggle("focus-row", on);
      // 行首色条：月线主标用青色，周线/手工用紫色（CSS var --focus-c）
      if (on) {
        const band = isMonthPrimary ? focusMonthlyBand(mInfo && mInfo.ago) : null;
        tr.style.setProperty("--focus-c", isMonthPrimary ? band.c : focusColor(code));
      } else tr.style.removeProperty("--focus-c");
    }
  });
  // 嵌套月线标（周线/手工主标旁另挂的 🌙）：随扫描结果刷新，不重建整张表
  document.querySelectorAll("[data-moon-code]").forEach(span => {
    const code = span.getAttribute("data-moon-code");
    const on = FOCUS_SET.has(code);
    const info = on ? _focusMonthlyInfo(code) : null;
    if (!info || _focusMonthlyPrimary(code)) {
      span.style.display = "none";
      return;
    }
    const band = focusMonthlyBand(info.ago);
    span.style.display = "";
    span.style.background = band.c;
    span.title = focusMonthlyTip(info);
    const body = "🌙" + (band.n ? `<span class="focus-ago">${band.n}</span>` : "");
    if (span.innerHTML !== body) span.innerHTML = body;
  });
}
async function toggleFocus(btn) {
  const code = btn && btn.getAttribute("data-focus-code");
  if (!code) return;
  const was = FOCUS_SET.has(code);
  // 先乐观更新（点击立刻变紫/变灰），失败再回滚
  if (was) FOCUS_SET.delete(code); else FOCUS_SET.add(code);
  syncFocusStars();
  try {
    const r = await apiCall("toggle_focus", code);
    if (r && Array.isArray(r.codes)) {
      FOCUS_SET = new Set(r.codes);
      await loadFocusCodes();          // 重拉明细：手工标记 ago=null ⇒ 基准紫
      syncFocusStars();
    } else if (r && r.error) {
      throw new Error(r.error);
    }
  } catch (e) {
    if (was) FOCUS_SET.add(code); else FOCUS_SET.delete(code);
    syncFocusStars();
    statusEl("重点关注标记失败：" + (e && e.message || e), true);
  }
}

/* ===== 选股猎手「手动标红加粗」（2026-11-09 owner）=====
   「在选股猎手中可以手动点击按钮后 个股的字体标红加粗」：每行一个「标红」小按钮，
   点一下该股（代码 + 名称）**变红加粗**，再点取消。只影响显示，不参与任何判定 /
   排序 / 推送；与紫色 ★ 重点关注互不干扰。
   状态**落后端**（`t_io/state/hunter_red_marks.json`，见下方 loadRedMarks），
   localStorage 只当首屏缓存 ⇒ 猎手重跑 / 页面重载 / 重启 GUI 后仍在。 */
const REDMARK_LS_KEY = "hunterRedMarkCodes";
let REDMARK_SET = new Set();
try {
  const _rmSaved = JSON.parse(localStorage.getItem(REDMARK_LS_KEY) || "[]");
  if (Array.isArray(_rmSaved)) REDMARK_SET = new Set(_rmSaved.map(x => String(x)));
} catch (e) { /* localStorage 不可用：退化为本次会话内存 */ }
function isRedMarked(code) { return REDMARK_SET.has(String(code || "").split("_")[0]); }
function _saveRedMarks() {
  try { localStorage.setItem(REDMARK_LS_KEY, JSON.stringify(Array.from(REDMARK_SET))); } catch (e) {}
}
function redMarkHtml(code) {
  const c = String(code || "").split("_")[0];
  const on = REDMARK_SET.has(c);
  return `<button class="mini-btn markred-btn${on ? " on" : ""}" data-redmark-code="${esc(c)}"`
    + ` onclick="event.stopPropagation();toggleRedMark(this)"`
    + ` ondblclick="event.stopPropagation()"`
    + ` title="${on ? "已标红加粗（再点此按钮取消）" : "手动标红加粗该股（只影响显示，不参与判定）"}">${on ? "取消" : "标红"}</button>`;
}
function syncRedMarks() {
  document.querySelectorAll("button.markred-btn[data-redmark-code]").forEach(btn => {
    const c = btn.getAttribute("data-redmark-code");
    const on = REDMARK_SET.has(c);
    btn.classList.toggle("on", on);
    btn.textContent = on ? "取消" : "标红";
    btn.title = on ? "已标红加粗（再点此按钮取消）" : "手动标红加粗该股（只影响显示，不参与判定）";
    const tr = btn.closest("tr");
    if (tr) tr.classList.toggle("mark-red", on);
  });
}
/* 后端持久化（2026-11-09）：owner 实报「标记过，下次扫描后标红消失」——
   猎手扫描可能伴随页面重载 / GUI 重启，localStorage 在 WebView2 下不保证跨会话存活。
   改为后端 `load_red_marks / toggle_red_mark` 落 `t_io/state/hunter_red_marks.json`，
   localStorage 只当**首屏缓存**（桥未就绪时先用它把颜色画出来，再以后端为准）。 */
async function loadRedMarks(pre) {
  try {
    // P2-5：load_day 已带 `red_marks` 键时直接用，否则回退独立端点
    const r = pre !== undefined ? pre : await apiCall("load_red_marks");
    if (!r || !Array.isArray(r.codes)) return;
    const server = new Set(r.codes.map(String));
    if (!r.updated_at && REDMARK_SET.size) {
      // 后端还没有标红文件（本次升级后首次）⇒ 把 localStorage 里的旧标记补写过去
      for (const c of Array.from(REDMARK_SET)) {
        if (!server.has(c)) {
          try { const rr = await apiCall("toggle_red_mark", c); if (rr && Array.isArray(rr.codes)) rr.codes.forEach(x => server.add(String(x))); } catch (e) {}
        }
      }
    }
    REDMARK_SET = server;
    _saveRedMarks();
    syncRedMarks();
  } catch (e) { /* 旧后端没有 load_red_marks：沿用 localStorage 缓存 */ }
}
async function toggleRedMark(btn) {
  const c = btn && btn.getAttribute("data-redmark-code");
  if (!c) return;
  const was = REDMARK_SET.has(c);
  // 先乐观更新（点击立刻变红/取消），后端失败再回滚
  if (was) REDMARK_SET.delete(c); else REDMARK_SET.add(c);
  _saveRedMarks();
  syncRedMarks();
  try {
    const r = await apiCall("toggle_red_mark", c);
    if (r && Array.isArray(r.codes)) {
      REDMARK_SET = new Set(r.codes.map(String));
      _saveRedMarks();
      syncRedMarks();
    } else if (r && r.error) {
      throw new Error(r.error);
    }
  } catch (e) {
    if (was) REDMARK_SET.add(c); else REDMARK_SET.delete(c);
    _saveRedMarks();
    syncRedMarks();
    statusEl("标红标记失败：" + (e && e.message || e), true);
  }
}

function todayStr() {
  const d = new Date();
  const p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/* 「此刻最新可用的 30min bar」应属于哪一天（2026-10-30，owner 报「30min判定整列 ⚠旧」）。
   ⚠️ 不能拿日历日当基准：后端 `drop_forming_bar` 会丢掉未收盘根 ⇒ 每天 **10:30 之前**
   最新一根仍是上一交易日的 15:00；周末/节假日同理。按日历日比会在每个交易日早盘
   把整列都标成「旧」（假警报，2026-10-30 之前就是这样）。
   返回 YYYY-MM-DD：工作日 10:30 之后 = 今天；其余 = 最近一个工作日。 */
function m30ExpectedDate(d) {
  const now = d || new Date();
  const p = n => String(n).padStart(2, "0");
  const ymd = x => `${x.getFullYear()}-${p(x.getMonth() + 1)}-${p(x.getDate())}`;
  const cur = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const hm = now.getHours() * 60 + now.getMinutes();
  const wd = now.getDay();
  if (wd >= 1 && wd <= 5 && hm >= 10 * 60 + 30) return ymd(cur);
  do { cur.setDate(cur.getDate() - 1); } while (cur.getDay() === 0 || cur.getDay() === 6);
  return ymd(cur);
}

// 桥接就绪判定（2026-10-10）：pywebview 先建 `api: {}` 空对象再挂方法，
// 仅判 `window.pywebview.api` 真值会在「空对象窗口」内误判为已就绪 ⇒ 改判**具体方法**是否已挂上。
function _apiReady() {
  return !!(window.pywebview && window.pywebview.api
    && typeof window.pywebview.api.available_dates === "function");
}

// fix P1-6: 实时轮询失败计数，连续失败 ≥3 次在状态栏红色告警，恢复后自动消除
let liveFailCnt = 0, pbFailCnt = 0;
// 2026-10-23（GUI 卡顿排查）：这两个 10s 轮询里的重活在 `refreshLive` 里是**不 await** 的，
// 轮询器只管 `load_live` 是否返回 ⇒ 慢的时候（实测峰值 refresh_pb 19.4s）会并发叠加。
// 加单飞闸做背压：上一次没回来，这一拍就跳过。
let _loadQuotesInflight = false, _refreshPbInflight = false;
window._pbSig = null;   // P1-4：pb rows 内容指纹（bundle 瘦帧握手；内容派生 ⇒ 切日/后端重启自动失效）
function updateRefreshAlarm() {
  const interrupted = liveFailCnt >= 3 || pbFailCnt >= 3;
  if (interrupted) {
    statusEl(`⚠ 实时刷新中断（live 连续失败 ${liveFailCnt} 次 / pb ${pbFailCnt} 次）· ${nowTime()}`, "err");
  } else if (window._refreshAlarmWas) {
    statusEl(`实时刷新已恢复 · ${nowTime()}`, "ok");
  }
  window._refreshAlarmWas = interrupted;
}

async function refreshLive(reset) {
  const date = state.date;
  if (!date) return;
  /* 2026-10-28：一拍 6 个桥往返 → **1 个**（`poll_live_bundle`）。
     桥接层每次调用固定 0.5~3s（空端点 `ping` 也是这个量级），6 个调用光排队就 3~7s，
     而切 tab 时它们还在队列里，体感就是"点了没反应"。
     任一项失败只影响那一块（保留上一帧），失败/老后端 ⇒ 回退到底下的原路径。 */
  let b = null;
  // 2026-11-22 P1-4：pb 瘦帧握手 —— 回传上次 rows 的内容指纹，没变 ⇒ pb 键只回
  // {sig, unchanged:true}（几百字节 vs 全表 100-300KB），本拍跳过 PB 全表重建；
  // 价格/涨幅列由 quotes 路径每拍就地刷新，不受影响。
  try { b = await apiCall("poll_live_bundle", date, window._pbSig || null); } catch (e) { b = null; }
  const _ok = k => (b && b[k] && !b[k].__error__) ? b[k] : null;
  if (b && _ok("live")) {
    try {
      liveFailCnt = 0;
      renderLive(_ok("live"), date === todayStr());
      refreshIndexBoard({ indices: _ok("indices"), divergence: _ok("divergence"),
                          turnover: _ok("turnover") });
      const _pb = _ok("pb");
      const _pbFresh = !!(_pb && _pb.rows);      // 瘦帧命中 ⇒ 无 rows，沿用 state.payload 里的旧表
      if (_pb) { pbFailCnt = 0; if (_pb.sig) window._pbSig = _pb.sig; }
      // 先铺 quotes，下面 renderPB 才带得上涨幅；pb 全量回来了会自己渲染 ⇒ 那次 quotes 路径跳过重绘
      if (_ok("quotes")) _applyQuotesPayload(_ok("quotes"), _pbFresh);
      if (_pbFresh) {
        // 与老路径同一契约：把带技术标签的结果合并回 state.payload，否则后续 quotes 路径
        // 用无 tags 的旧 payload 重渲染，会覆盖掉已显示的技术标签（一会有一会无）
        if (state.payload) state.payload.position_builder = _pb;
        renderPB(applyQuotesToPB(_pb));
      }
      // 2026-10-28：建仓信号增量 + 人工确认闸也搭这趟车（原本各挂一个 10s/5s 轮询器）
      if (_ok("signals")) pollSignals(_ok("signals"));
      if (_ok("buyconfirm")) pollBuyConfirm(_ok("buyconfirm"));
      // 2026-11-02：账户/持仓/交割单台账的文件指纹变了 ⇒ 重拉仓位管理器 + 图表分析
      _applyStateRev(_ok("state_rev"));
      updateRefreshAlarm();
      return;
    } catch (e) {
      // 渲染层出错 ⇒ 落到下面的老路径再试一次
    }
  }
  try {
    // 老路径（bundle 不可用时）：信号/确认闸原来各有独立轮询器，现在搭这一拍，
    // 频率从 5s 降到 10s，但少两个常驻轮询器的桥往返。
    pollSignals();
    pollBuyConfirm();
    const live = await apiCall("load_live", date);
    liveFailCnt = 0;   // fix P1-6: 主链路成功即清零
    renderLive(live, date === todayStr());
    // 指数板 + 背离角标（2026-09-28）：随后端 10s live 轮询一起刷新
    refreshIndexBoard();

    // 实时行情（10s 刷新）：更新侧栏汇总 + 存 quotes 供 PB 价格更新
    // 2026-10-23（GUI 卡顿排查）：**单飞闸**。这两条原来在 `refreshLive` 里**不 await** ⇒
    //   轮询器只等 `load_live` 就排下一拍，它们还在飞 ⇒ 慢的时候并发叠加（正是 2026-10-10
    //   注释里那个正反馈，只是这两条漏在链外）。实测 `refresh_pb` 峰值 19.4s。
    //   （`poll_new_position_signals` 2026-10-28 已并入 `poll_live_bundle`。）
    //   上一次没回来就跳过这一次（背压），表格最多晚一拍更新。
    if (!_loadQuotesInflight) _refreshQuotesAndSidebar();
    // 2026-10-10: 「今日盘中 S」已下线，连带的 10s 重拉一并删除（跨日 S 是日频，改日期时拉一次即可）


    // 建仓/加仓扫描表实时刷新（position_builder 盘中每5分钟有新数据）
    // fix P1-6: refresh_pb 成败纳入轮询告警计数
    if (!_refreshPbInflight) {             // 单飞闸（同上）：上一轮还没回来就别再叠一个
      _refreshPbInflight = true;
      apiCall("refresh_pb", date).then(pb => {
        pbFailCnt = 0;
        // 关键：把带技术标签的结果合并回 state.payload，否则后续 load_quotes 路径
        // 用无 tags 的旧 payload 重新 renderPB，会覆盖掉已显示的技术标签（一会有一会无）
        if (pb && pb.rows && state.payload) state.payload.position_builder = pb;
        renderPB(applyQuotesToPB(pb || {}));   // 叠加实时价/涨幅，别让新 payload 把它洗掉
        updateRefreshAlarm();
      }).catch(() => {
        pbFailCnt++;
        updateRefreshAlarm();
      }).then(() => { _refreshPbInflight = false; });
    }
    updateRefreshAlarm();   // fix P1-6: 主链路成功后收敛告警状态
  } catch (e) {
    // fix P1-6: 实时轮询失败计数（仍不打断主界面），≥3 次状态栏红色告警
    liveFailCnt++;
    updateRefreshAlarm();
  }
}

// 2026-10-23（GUI 卡顿排查）：从 `refreshLive` 里抽出来，便于套**单飞闸**（见 `_loadQuotesInflight`）。
// 原来这段是 `refreshLive` 里不 await 的内联调用 ⇒ 慢的时候与下一拍并发叠加。
/* 把一份 quotes 载荷应用出去（**同步**，2026-10-28 拆出来给 poll_live_bundle 复用：
   bundle 已经带回了 quotes，不能再走一次桥；而且要**先**把 `state.quotes` 铺好，
   紧接着的 `renderPB(applyQuotesToPB(pb))` 才拿得到实时涨幅）。 */
function _applyQuotesPayload(q, skipPb) {
  updateSidebarSummary((q && q.quotes) || []);
  state.quotes = (q && q.quotes) || [];
  // 手动盘盈亏分析：台账里仍持仓的浮动跟随这拍实时价（只在该页可见时重绘，15s 节流）
  _thLiveTick();
  if (state.payload && !skipPb) {
    // PB 表价格/涨幅实时更新（2026-10-12 owner：「建仓信号扫描没有显示个股实时涨幅」。
    // 根因=此处原先**只搬了 price、把 change_pct 丢了**，而 scan trace 里本就没有涨跌幅
    // ⇒ 不叠加就永远没有。现已收进 `applyQuotesToPB`，与 refresh_pb 路径共用。）
    const pbRows = state.payload.position_builder;
    if (pbRows && pbRows.rows) {
      renderPB(applyQuotesToPB(pbRows));
    }
  } else if (state.payload) {
    // 2026-12-17：PB 瘦帧命中（skipPb）时不再整表重画；只把「价/涨幅/市值/实时MA5底色」
    // 就地补到已有单元格（每 10s 零重建）。
    _applyQuotesToPBDom();
  }
  // 持仓体检表「现价」列同款：OB 表 45~60s 才整体重拉，现价用 10s quotes 就地叠加
  applyQuotesToOB();
  // 各表技术标签「破5日线」徽章 10s 实时切换（2026-12-11 owner：各表破线变红盘中不及时）
  applyMa5Badges();
  // 风向标「价/涨幅」列：面板就绪后自身轮询降到 60s，挂在 10s live 轮询上才能 ~15s 刷新
  // （内部有 tab 可见性 + 15s TTL + 单飞闸，不在该页/在飞中都是零成本）
  loadBeaconQuotes();
  // 指数「市值前 N」方格（2026-11-24；2026-12-01 三个 50 只档）：名单 60s 轮询 + 涨幅 15s 一拍，内部都有闸
  loadIndexLeaders();
  _loadIdxLeaderQuotes();
  // 猎手展开页的实时价/涨幅：只刷**当前可见**的展开板块（TTL 15s 节流；
  // 猎手页没打开/没展开任何板块时是零成本 —— 别为看不见的东西出网）
  if (hunterOpenSectors.size && _hunterTabActive()) {
    loadHunterQuotes();          // 一次覆盖全部展开板块（不再每板块一次）
  }
}

function _refreshQuotesAndSidebar(pre) {
  if (pre) { _applyQuotesPayload(pre); return; }      // bundle 已带回 ⇒ 同步应用，零桥往返
  _loadQuotesInflight = true;
  apiCall("load_quotes").then(q => _applyQuotesPayload(q))
    .catch(() => {}).then(() => { _loadQuotesInflight = false; });
}


/* ================= 🧭 市场风向标（人气板块 × 龙头/中军） ================= */
// ⚠️ **描述性看盘，无前瞻信息量** —— 依据见后端 `gui.load_market_beacon` 的 docstring：
//    实测「龙头/中军」对后续收益**无区分度**（977 池 × 2009 日、行业口径、同板块同日配对、
//    按日聚类 t、分半窗符号翻转；涨幅头名 vs 杂毛 H=5 仅 −0.021pp t=−0.40，成交额头名反而
//    −0.302pp t=−5.7）。本面板只回答「今天钱在哪个板块、谁在场」，**不是买卖依据**。
//
// 列沿用「建仓信号扫描」那套的子集（判定/通过/日线阶段/价涨幅/技术标签/
// 30min判定/仓位结构/30m MA5），另加「梯队」。**刻意不含「池」「扫描」「依据」三列**：（「依据」2026-10-30 按 owner 要求移除）
// 本面板不是扫描产物 —— 没有池归属、也没有 scan_time（后端返回里就没有这两个字段）。
// date：缓存归属日期。风向标必须跟着**全局选中日**走（与选股猎手同一天），
// 否则猎手跑历史日、风向标却总挑"≤今天的最新一天" ⇒ 两边排名对不上（2026-10-18 owner 报）。
let _beacon = { ts: 0, data: null, inflight: false, date: null };
window._beaconVer = null;   // P1-2 版本握手：上一次全量 payload 的 ver（内容指纹，切日/猎手重跑自动失效）
// 风向标的"日期跟随"（2026-10-18）：
//   · 默认跟随全局选中日 `state.date`（与「选股猎手」主按钮的运行日期同源）；
//   · 猎手「重新生成」看历史日时，用 dateOverride **临时**把风向标钉到同一天；
//   · 全局日期一变，覆盖立即作废，回到 state.date。
let _beaconDateOverride = null;
let _beaconGlobalDate = null;
const _beaconOpen = new Set();   // 已展开的板块**名称** —— 必须跨重渲染保持（未齐时每 3s 重渲染）；
                                 // 2026-10-18 由下标改名称：猎手重跑后排名变化，按下标会让展开的板块串位。
const BEACON_TTL_MS = 60000;      // 后端一次 ~5s（88 只 × 日线缓存 + 标签批算）⇒ 不能跟 10s 轮询同频
// 2026-11-30：3s → **15s**。未齐时后端一拍就要 10~20s（组包+标签），3s 轮询等于
// 永久把 pywebview 串行队列占满 ⇒ 其它面板（避风港湾/异常池）频繁"超时 120s"。
// 15s 仍远快于后端节奏，但不再互相挤兑；数据到齐后照旧 60s。
const BEACON_TTL_PENDING_MS = 15000;  // 未齐（重列/标签还在补）时短轮询，见 _beaconReady
let _beaconQ = { cache: {}, last: 0, inflight: false };
const BEACON_Q_TTL_MS = 15000;

/* 面板是否"已经齐了"：重列算完 **且** 每行都拿到标签、30min 判定与结构层都不在 pending。
   没齐就短轮询 —— 后端是 SWR（首帧只给轻列），实测 t+8s 出判定、t+12s 出标签。
   ⚠️ 别用固定 60s TTL：那会让首帧的空壳**钉住整整一分钟**（本仓"标签一会儿有一会儿无"同源）。
   2026-10-13：纳入 m30_verdict/structure —— 原来只看 tags，标签一到就掉 60s 轮询，
   「30min 判定/仓位结构」列要在预热完成后多等至多 60s 才显示。 */
function _beaconReady(d) {
  if (!d || d.available === false) return true;
  if (d.pending || d.enrich_pending) return false;
  // 2026-12-07 懒加载：只有**展开的卡片**需要重列/标签/结构；全部收起时直接算"齐"。
  const secs = d.sectors || [];
  const rows = secs.filter(s => _beaconOpen.has(s.name))
                   .reduce((a, s) => a.concat(s.rows || []), []);
  if (!rows.length) return true;
  // 展开后也只要求 ≥90% 行就绪（~1000 行时后台预热不可能瞬间追齐）。
  const n = rows.length;
  const ok = r => (r.tags || []).length > 0
    && r.m30_verdict && r.m30_verdict.level && r.m30_verdict.level !== "pending"
    && r.structure && !r.structure.pending;
  return rows.filter(ok).length >= Math.ceil(n * 0.9);
}

/* 自带调度：本面板**不依赖任何轮询去驱动**（原来长在 #liveBody 里，被 10s 重渲染拖着走）。
   齐了就 60s 一次，没齐 3s 一次。 */
let _beaconTimer = null;
function _scheduleBeacon() {
  if (_beaconTimer) clearTimeout(_beaconTimer);
  const ttl = _beaconReady(_beacon.data) ? BEACON_TTL_MS : BEACON_TTL_PENDING_MS;
  _beaconTimer = setTimeout(() => loadMarketBeacon(true), ttl);
}

async function loadMarketBeacon(force, dateOverride) {
  const el = document.getElementById("beaconBody");
  if (!el) return;
  if (chartModalOpen) {                    // 弹窗打开：10s 后再试，别和 K 线抢 UI 线程
    if (_beaconTimer) clearTimeout(_beaconTimer);
    _beaconTimer = setTimeout(() => loadMarketBeacon(true), 10000);
    return;
  }
  const now = Date.now();
  // 全局日期一变 ⇒ 历史视图的日期覆盖作废（见 _beaconDateOverride 注释）
  if ((state.date || null) !== _beaconGlobalDate) {
    _beaconGlobalDate = state.date || null;
    _beaconDateOverride = null;
  }
  if (dateOverride !== undefined) _beaconDateOverride = dateOverride || null;
  const _curDate = _beaconDateOverride || state.date || null;
  const ttl = _beaconReady(_beacon.data) ? BEACON_TTL_MS : BEACON_TTL_PENDING_MS;
  if (!force && _beacon.data && _beacon.date === _curDate && (now - _beacon.ts) < ttl) {
    renderMarketBeacon(_beacon.data);         // TTL 内复用（会走"没变就不重建"的闸）
    _scheduleBeacon();
    return;
  }
  if (_beacon.inflight) {
    // 正在飞的那次可能是**另一个日期**（切日/猎手历史日）⇒ 完成后尽快补一次，
    // 别等 finally 里按 60s TTL 排下一轮。
    if (_beacon.date !== _curDate) {
      if (_beaconTimer) clearTimeout(_beaconTimer);
      _beaconTimer = setTimeout(() => loadMarketBeacon(true), 800);
    }
    return;
  }
  _beacon.inflight = true;
  try {
    // 传全局选中日 ⇒ 与「选股猎手」同一天（后端取 ≤date 的最近一日）
    // 2026-11-22 P1-2：版本握手 —— 回传上次的 ver，后端组包指纹没变 ⇒ 只回
    // {unchanged:true, ver}（几百字节 vs 全量 200-400KB），前端跳过重建渲染、保留本地数据。
    // 2026-12-07 懒加载：把**当前展开的卡片名**传给后端，只给这些行算 tags/重列/预热。
    // 默认全部收起 ⇒ focus=[] ⇒ 后端零重活；展开哪张卡下一拍只补那张卡。
    const d = await apiCall("load_market_beacon", _curDate, null,
                            window._beaconVer || null, Array.from(_beaconOpen));
    if (d && d.unchanged && d.ver && _beacon.data) {
      window._beaconVer = d.ver;
      _beacon.ts = Date.now();            // 数据没变：续一拍 TTL，不重渲染
      _beacon.inflight = false;
    } else {
      _beacon = { ts: Date.now(), data: d || {}, inflight: false, date: _curDate };
      window._beaconVer = (d && d.ver) || null;   // pending 帧不带 ver ⇒ 保留上次
      try { loadIndexLeaders(); } catch (e) { /* 忽略 */ }   // 指数市值前 N 方格
      renderMarketBeacon(d || {});
    }
  } catch (e) {
    _beacon.inflight = false;
    // ⚠️ 这里原来写的是 `if (!_beacon.data)` —— 而 data 在 renderMarketBeacon **之前**就赋了值
    //    ⇒ 一旦渲染抛异常，异常被吞、界面永远停在"加载中…"、**一条线索都不留**。
    //    改成：没数据报错，有数据但渲染又炸则单独标出来（两种都要看得见）。
    const why = (e && e.message) ? e.message : String(e);
    el.innerHTML = `<div class="empty">${_beacon.data ? "风向标渲染失败" : "风向标加载失败"}：${esc(why)}</div>`;
    console.error("[风向标]", e);
  } finally {
    _scheduleBeacon();
  }
}

/* 板块配色（2026-12-06 owner：「市场风向中科创板/创业板用不同颜色显示，字体加粗」）：
   科创板 688/689 → 紫色加粗；创业板 300/301 → 橙色加粗。其余保持默认。 */
function mktBoardCls(code) {
  const c = String(code || "").split("_")[0];
  if (/^(688|689)/.test(c)) return "mkt-star";
  if (/^(300|301)/.test(c)) return "mkt-gem";
  return "";
}
function mktNameHtml(name, code) {
  const cls = mktBoardCls(code);
  const txt = esc(name);
  return cls ? `<span class="${cls}">${txt}</span>` : txt;
}

/* 2026-12-17：市场风向标（板块表 + 指数方格个股）共用的周线/月线 MACD 标识。
   周线红柱=紫色 ★+周数；月线红柱=青色 🌙+月数（四档深浅，与周线区分）；
   showGreen=true 时周线绿柱保留灰色「周绿」小字（板块表原样），指数方格只显红标不乱入。 */
function _macdLogoBadges(wm, mm, showGreen) {
  let out = "";
  if (wm && typeof wm.red === "boolean") {
    if (wm.red) {
      const a = wm.flip_bars_ago;
      const _tip = (a === null || a === undefined)
        ? "周线 MACD：周红（红柱，翻红时间未知）"
        : `周线 MACD：周红（红柱，${a} 周前翻红，越久颜色越深）`;
      const _col = (a === null || a === undefined) ? "#8250df" : focusColorByAgo(a);
      out += `<span class="wm-logo" style="background:${_col}" title="${esc(_tip)}">★`
        + ((a === null || a === undefined) ? "" : `<span class="focus-ago">${a}</span>`)
        + `</span>`;
    } else if (showGreen) {
      out += '<span class="wm-chip" title="周线 MACD：周绿（绿柱，未翻红）">周绿</span>';
    }
  }
  if (mm && typeof mm.red === "boolean" && mm.red) {
    const a = mm.flip_bars_ago;
    const _mb = focusMonthlyBand(a);
    const _tip = (a === null || a === undefined)
      ? "月线 MACD：红柱（翻红时间未知）"
      : `月线 MACD：红柱，${a} 月前翻红（越久颜色越深）`;
    out += `<span class="focus-moon-badge wm-moon-inline" style="background:${_mb.c}" title="${esc(_tip)}">🌙`
      + (_mb.n ? `<span class="focus-ago">${_mb.n}</span>` : "") + `</span>`;
  }
  return out;
}

function beaconRowHtml(s, labels) {
  const _sc = (s.build_score != null) ? s.build_score : null;
  const _ceil = (s.build_ceiling != null) ? s.build_ceiling : 100;
  const _reach = (s.build_reachable != null) ? s.build_reachable : true;
  const scoreTxt = _sc == null ? '<span class="cell-dim">—</span>'
    : (_reach ? `<b>${_sc}</b>` : `<b>${_sc}</b><span class="cell-dim" style="font-size:10px">/${_ceil}🔒</span>`);
  const _met = (s.build_met != null) ? `${s.build_met}/3` : "—";
  const tagsTxt = (s.tags && s.tags.length)
    ? s.tags.filter(t => (t.label || "") !== "破5日线").map(t => tagBadge(t)).join(" ")
    : '<span class="cell-dim" style="font-size:10px" title="技术标签后台批算，约 10~20s 自填">⏳ 标签</span>';
  const _mv = s.m30_verdict || {};
  const _MVCLS = { high: "badge signal", watch: "badge approach", bull: "badge bear" };
  const m30Txt = !_mv.level || _mv.level === "pending"
    ? '<span class="cell-dim" title="30min 判定后台计算中">⏳</span>'
    : `<span class="${_MVCLS[_mv.level] || "cell-dim"}" title="${esc(_mv.reason || "")}">${esc(_mv.label || _mv.level)}</span>`;
  const _rowBg = tierRowStyle(s.tier)
    || ((_sc === 0) ? "background:rgba(248,81,73,.12);"
      : (_sc !== null && _sc > 0) ? "background:rgba(63,185,80,.07);" : "");
  /* 周线/月线 MACD 标记（2026-10-31 / 2026-12-17 owner：「市场风向中的个股打上上面两个logo」）：
     · 周线红柱 = 紫色 ★ + 周数（与持仓股补盯标记同款色带，越久越深）；绿柱仍保留灰色「周绿」小字；
     · 月线红柱 = 青色 🌙 + 月数（四档深浅，与周线紫★一眼区分）；
     数据来自后端 enrich 的 `s.wm` / `s.mm`（{red, flip, flip_bars_ago}，零网络、按缓存指纹记忆）；
     两个都红时并排显示，无数据不画。 */
  const _wm = s.wm || null;
  const _mm = s.mm || null;
  const wmTxt = _macdLogoBadges(_wm, _mm, true);
  return `<tr class="h-expand-row" data-ma5sum="${s.build_ma5_prev4_sum ?? ''}" style="${_rowBg}" ondblclick="openStockChart('${esc(s.code)}','${esc(s.name)}')">
    <td>${mktNameHtml(s.name, s.code)} <span class="mono cell-dim">${esc(s.code)}</span>${wmTxt}</td>
    <td class="num h-mktcap" data-hcode="${esc(s.code)}" title="总市值（亿元，随行情 10s 刷新）">${hunterMktcapHtml(null)}</td>
    <td style="text-align:center">${tierBadge(s.tier, s.tier_static, s.tier_reason)}</td>
    <td>${verdictBadge(s.build_verdict)}</td>
    <td class="num">${scoreTxt}</td>
    <td class="num">${_met}</td>
    ${dayStageCellHtml(s.structure)}
    ${ma20FlagCellHtml(s.build_above_ma20)}
    <td class="num h-price" data-hcode="${esc(s.code)}" title="实时价/涨幅（10s 刷新）；未取到显示 ⏳ 而不是 0.00%">${hunterPriceHtml(null)}</td>
    <td class="h-tags" style="max-width:200px;line-height:1.7">${tagsTxt}<span data-ma5badge="${esc(s.code)}"></span></td>
    ${condCellHtml(s.build_conds, labels, s.build_verdict === "insufficient_data", s.build_veto)}
    <td style="text-align:center">${ma5StreakHtml(s.ma5_streak)}</td>
    <td style="text-align:center">${ma5PrevHtml(s.ma5_streak_prev)}</td>
    <td style="text-align:center">${ma5CurBreakHtml(s.ma5_streak_break)}</td>
    <td style="text-align:center">${ma5PrevBreakHtml(s.ma5_streak_prev_break)}</td>
    ${structCellHtml(s.structure)}
    ${ma5CellHtml(s.structure)}
  </tr>`;
}

let _beaconEl = null, _beaconSig = null;
let _beaconLastOrd = null, _beaconLastOrdDate = null;   // 变化感知：上一轮的板块序（toast/头部「变化」用）

/* ===== 风向标变化感知（2026-11-14 owner：「发生了变化如何能让我感知到」）=====
   只在高信号变化时提醒：前3名易主 / 前10进出 / 龙头易主 / 头部均分明显漂移(≥0.5)。
   60s 轮询下 0.1 级均分漂移天天有，做细粒度告警会刷屏。 */
function beaconOrd(d) {
  if (!d || !Array.isArray(d.sectors)) return [];
  return d.sectors.map(s => ({
    name: (s && s.name) || "",
    avg: (s && s.avg != null) ? s.avg : null,
    limitup: (s && s.limitup != null) ? s.limitup : null,
    leads: ((s && s.rows) || []).filter(r => r && r.tier === "龙头").map(r => r.name),
  }));
}

function beaconChangeSummary(prev, next) {
  if (!prev || !next) return null;
  const p = Array.isArray(prev) ? prev : [];
  const n = Array.isArray(next) ? next : [];
  if (!p.length || !n.length) return null;
  const lines = [];
  // 前3名易主（名字顺序对不上才算；均分漂移不算易主）
  for (let i = 0; i < 3; i++) {
    if (p[i] && n[i] && p[i].name !== n[i].name) lines.push(`第${i + 1}名：${p[i].name} → ${n[i].name}`);
  }
  // 前10进出
  const pTop = new Set(p.slice(0, 10).map(s => s.name));
  const nTop = new Set(n.slice(0, 10).map(s => s.name));
  const entered = [...nTop].filter(x => !pTop.has(x));
  const exited = [...pTop].filter(x => !nTop.has(x));
  if (entered.length) lines.push(`进前10：${entered.join("、")}`);
  if (exited.length) lines.push(`出前10：${exited.join("、")}`);
  // 龙头易主（同板块名对得上、龙头名单变了才报）
  const pByName = new Map(p.map(s => [s.name, s]));
  for (const s of n) {
    const q = pByName.get(s.name);
    if (!q) continue;
    const a = (q.leads || []).join("/");
    const b = (s.leads || []).join("/");
    if (a !== b && (a || b)) lines.push(`「${s.name}」龙头：${a || "无"} → ${b || "无"}`);
  }
  // 头部均分明显漂移（≥0.5，只报前10，且板块名顺序没变才算）
  for (let i = 0; i < Math.min(10, n.length); i++) {
    const q = p[i];
    if (q && q.name === n[i].name && q.avg != null && n[i].avg != null
        && Math.abs(n[i].avg - q.avg) >= 0.5) {
      lines.push(`「${n[i].name}」均分 ${(+q.avg).toFixed(1)} → ${(+n[i].avg).toFixed(1)}`);
    }
  }
  if (!lines.length) return null;
  return lines.slice(0, 3).join("；");
}

function renderMarketBeacon(d) {
  const el = document.getElementById("beaconBody");
  if (!el) return;
  if (_isScrolling()) { _deferHeavy("beacon", () => renderMarketBeacon(d)); return; }
  // ⚠️ **没变就不重建**：3s 轮询下每次都重建 23 张卡 + 332 行表 ⇒ 即使折叠着也看得见跳闪。
  //    容器换过（页面上别处重渲染过）则必须重建 —— 所以签名要和**元素身份**一起判。
  // 2026-10-18：签名必须带**有序板块列表**。原来只有 `JSON.stringify(d).length` —— 猎手重跑后
  // 名次/均分变了但 JSON 长度常常一模一样 ⇒ 这里早返回、风向标停在旧排名（owner 报"排名没有对齐"）。
  const _ord = ((d && d.sectors) || [])
    .map(s => `${s.name}:${s.avg}:${s.limitup}:${(s.rows || []).length}`).join(",");
  const sig = [d && d.date, d && d.pending ? "P" : "", d && d.enrich_pending ? "E" : "",
               ((d && d.sectors) || []).length, JSON.stringify(d || {}).length, _ord].join("|");
  if (el === _beaconEl && sig === _beaconSig) return;
  _beaconEl = el; _beaconSig = sig;
  // ── 变化感知：能走到这里 = sig 变了（真来了新数据）。算板块序差，有实质变化就 toast + 记头部 ──
  const _nextOrd = beaconOrd(d);
  const _dd = (d && d.date) || null;
  if (_beaconLastOrdDate !== _dd) { _beaconLastOrdDate = _dd; _beaconLastOrd = null; }   // 切日不报
  const _change = beaconChangeSummary(_beaconLastOrd, _nextOrd);
  _beaconLastOrd = _nextOrd;
  const _nowTxt = nowTime();
  if (_change && ((d && d.sectors) || []).length) toast("🧭 风向标：" + _change, "beacon-change");
  if (!d || d.available === false) {
    el.innerHTML = `<div class="empty">${esc((d && d.error) || "无数据")}</div>`;
    return;
  }
  if (d.pending) {                     // 骨架/组包在后台（2026-12-06 起组包也走后台 SWR）
    el.innerHTML = '<div class="empty">风向标计算中…（骨架与组包都在后台，约几秒；算完自动填）</div>';
    return;
  }
  const secs = d.sectors || [];
  if (!secs.length) { el.innerHTML = '<div class="empty">当日无「有分层」的人气板块</div>'; return; }
  // 2026-12-07：收起卡的行**不再生成 HTML**（~1000 行 × 17 列，主线程拼串/排版都要几十 ms），
  // 展开时用这份 payload 按需填 tbody。quotes 也只对已展开的表取（见 loadBeaconQuotes）。
  window._beaconPayload = d;
  const total = secs.reduce((a, s) => a + (s.rows || []).length, 0);
  const head = `<thead><tr>
    <th>股票</th><th class="num" title="总市值（亿元，腾讯实时快照，与「价」同一轮 10s 刷新；悬停看流通市值）。取不到显示 ⏳">市值<br><span style="font-size:9px;opacity:.6">亿</span></th>
    <th>梯队</th><th>判定</th><th class="num">得分</th><th class="num">通过</th>
    <th>日线阶段</th><th title="是否站上 20 日线（观察列，不驱动判定）。⚠️ 得分里的 −70 扣分走的是 5 日线口径，与本列无关 ⇒ 本列不显示 −70">20日线<br><span style="font-size:9px;opacity:.6">观察</span></th><th class="num">价<br><span style="font-size:9px;opacity:.6">涨幅</span></th>
    <th>技术标签</th><th>时机条件</th><th title="连续站上 5 日线的天数（从第一次站上那天算起；跌破即归零）">站上5日线<br><span style="font-size:9px;opacity:.6">天数</span></th><th title="上一轮（当前这轮之前最近一次）连续站上 5 日线的总天数">上一轮<br><span style="font-size:9px;opacity:.6">天数</span></th><th title="当前已连续跌破 5 日线的天数">破5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮连续跌破 5 日线的天数">上轮破线<br><span style="font-size:9px;opacity:.6">天数</span></th><th>仓位结构</th><th>30m MA5<br><span style="font-size:9px;opacity:.6">仅展示</span></th>
  </tr></thead>`;
  // 板块名自带信息：龙头名字直接写在标题行 ⇒ **不展开也能一眼看到"谁在场"**
  // 2026-10-18 owner：「市场风向标使用方格显示」—— 每个板块一张**方格卡**（grid），
  // 点格子展开成整行（grid-column:1/-1）显示明细表；展开状态仍由 `_beaconOpen` 跨重绘保持。
  const _dayTxt = d.date && String(d.date).length >= 8
    ? `${String(d.date).slice(0, 4)}-${String(d.date).slice(4, 6)}-${String(d.date).slice(6, 8)}`
    : (d.date || "—");
  // 2026-12-17：指数方格节点跨风向标重渲染保留（否则每 60s/名次变化都把 500+ 行 DOM 拆掉重建）
  const _keepGrid = _keepNode("indexLeadGrid");
  el.innerHTML = `
    <div style="display:flex;align-items:center;gap:8px;margin:2px 0 8px;flex-wrap:wrap">
      <button class="mini-btn" onclick="beaconToggleAll(true)">全部展开</button>
      <button class="mini-btn" onclick="beaconToggleAll(false)">全部收起</button>
      <!-- 2026-12-06：沪深300 卡排在最后（33 张卡的最底下），加个直达按钮免得找不到 -->
      <button class="mini-btn" onclick="beaconJumpIndex()" title="跳到「沪深300 全部成分股」卡并展开">📊 沪深300</button>
      <span class="cell-dim">数据日 <b>${esc(_dayTxt)}</b>（与选股猎手同口径）</span>
      <span class="cell-dim">刷新 <b>${esc(_nowTxt)}</b></span>
      ${_change ? `<span class="cell-dim" style="color:#f0b90b" title="最近一次有实质变化（前3名/前10/龙头/均分）">变化：${esc(_change)}</span>` : ""}
      <span class="cell-dim">共 <b>${secs.length}</b> 个板块 · <b>${total}</b> 只代表股（默认收起，点方格展开）</span>
      <span class="cell-dim" style="font-size:11px">
        <span style="color:#f85149">■</span> 前 10 名
        <span style="color:#2ea043;margin-left:6px">■</span> 其余
        <span class="mkt-star" style="margin-left:8px">■ 科创板</span>
        <span class="mkt-gem" style="margin-left:6px">■ 创业板</span>
      </span>
    </div>
    <div class="cell-dim" style="font-size:10px;margin:0 0 4px">
      指数方格每行：名称 · <b>总市值</b> · <b>5日涨幅</b> · 当日涨幅（双击看 K 线；市值/涨幅随行情 15s 刷新）
    </div>
    <div id="indexLeaderSlot"></div>
    <div class="beacon-grid">` + secs.map((sec, i) => {
    const leads = (sec.rows || []).filter(r => r.tier === "龙头").map(r => r.name);
    const mids = (sec.rows || []).filter(r => r.tier === "中军").length;
    // 2026-12-06 owner：「风向标补充沪深300全部成分股」——指数卡：无排名（📊）、列出全部成分
    const _isIdx = sec.kind === "index";
    // 展开状态按**板块名**记（不是下标）：猎手重跑后排名会变，按下标记会让"展开的板块"跳到别人身上。
    const _open = _beaconOpen.has(sec.name);
    // 2026-10-18 owner：前 10 名红色、其余绿色（列表是后端按板块均分降序 ⇒ i<10 即前10名）
    const _rankCls = i < 10 ? " beacon-top" : " beacon-rest";
    return `<div class="card beacon-tile${_rankCls}${_open ? " open" : ""}" id="beaconCard_${i}" data-name="${esc(sec.name)}">
      <div class="beacon-tile-head" onclick="beaconToggle(${i})" title="点击展开/收起该板块明细">
        <div class="beacon-line1">
          <span class="bk-arrow" id="beaconArrow_${i}">${_open ? "▾" : "▸"}</span>
          <span class="beacon-rank" title="${_isIdx ? "指数成分卡（不参与板块排名）" : "板块排名（与选股猎手同一天、同一均分口径）"}">${_isIdx ? "📊" : (i === 0 ? "🥇" : i === 1 ? "🥈" : i === 2 ? "🥉" : i + 1)}</span>
          <b class="beacon-name">${esc(sec.name)}</b>
          <span class="beacon-score" title="${_isIdx ? "成分股当日平均涨幅（%）" : "板块实时均涨跌（盘中按成分股实时涨跌均值，随行情刷新；盘后回落每日均分）"}">${sec.rt_avg != null ? fmt(sec.rt_avg, 2) : fmt(sec.avg, 2)}</span>
        </div>
        <div class="beacon-meta">
          ${_isIdx
            ? `指数成分 <b>${fmt(sec.members, 0)}</b> · 当日涨停 <b>${fmt(sec.limitup, 0)}</b> · 全部列出`
            : `涨停 <b>${fmt(sec.limitup, 0)}</b> · 成分 ${fmt(sec.members, 0)} · 代表 ${sec.rows.length}${mids ? ` · 中军 ${mids}` : ""}`}
        </div>
        <div class="beacon-leads">
          ${leads.length ? `龙头 <b>${esc(leads.join("/"))}</b>` : '<span title="该板块当日无最强一档（不硬凑）">无龙头</span>'}
        </div>
      </div>
      <div id="beaconSec_${i}" class="beacon-detail" style="display:${_open ? "" : "none"}">
        <div><table class="h-table">${head}<tbody>${
          _open ? sec.rows.map(s => beaconRowHtml(s, d.cond_labels)).join("") : ""
        }</tbody></table></div>
      </div>
    </div>`;
  }).join("") + `</div>`;
  _putBackNode("indexLeaderSlot", _keepGrid, '<div id="indexLeadGrid" class="idx-leader-grid"></div>');
  if (_keepGrid) {
    _idxLeaders.lastEl = _keepGrid;
    _applyIdxLeaderQuotesDom();
  } else {
    _idxLeaders.lastEl = null;
    _idxLeaders.lastHtml = null;
    _renderIndexLeaderGrid();
  }
  loadBeaconQuotes();
}

/* 板块折叠：默认**全部收起** —— 全部板块有 20+ 个、300+ 行，默认展开就是一堵墙。 */
function beaconToggle(i, force) {
  const box = document.getElementById(`beaconSec_${i}`);
  const arw = document.getElementById(`beaconArrow_${i}`);
  const card = document.getElementById(`beaconCard_${i}`);
  if (!box) return;
  const show = (force === undefined) ? (box.style.display === "none") : !!force;
  box.style.display = show ? "" : "none";
  if (arw) arw.textContent = show ? "▾" : "▸";
  // 方格布局：展开的板块跨满整行（grid-column:1/-1），否则 300+ 行的明细表塞不进方格
  if (card) card.classList.toggle("open", show);
  // 展开状态按**板块名**记（排名变化后不会串到别的板块）
  const name = card ? card.getAttribute("data-name") : null;
  if (name) { if (show) _beaconOpen.add(name); else _beaconOpen.delete(name); }
  if (show) _beaconFillRows(name);
  _scheduleBeaconFocusReload();
}

/* 收起卡的行是懒渲染的（见 renderMarketBeacon）：展开时按 payload 补 tbody。 */
function _beaconFillRows(name) {
  const p = window._beaconPayload;
  if (!p || !name) return;
  const sec = (p.sectors || []).find(s => s.name === name);
  if (!sec) return;
  const card = Array.from(document.querySelectorAll("#beaconBody .beacon-tile"))
    .find(x => (x.getAttribute("data-name") || "") === name);
  if (!card) return;
  const tb = card.querySelector(".beacon-detail tbody");
  if (tb && !tb.children.length) {
    tb.innerHTML = (sec.rows || []).map(s => beaconRowHtml(s, p.cond_labels)).join("");
    try { loadBeaconQuotes(true); } catch (e) { /* 静默 */ }
  }
}

/* 2026-12-07：展开/收起改变了后端「重活范围」(focus) ⇒ 防抖后强制拉一拍。
   beaconToggleAll 会连续调 N 次 beaconToggle，必须合并成一次请求。 */
let _beaconFocusTimer = null;
function _scheduleBeaconFocusReload() {
  if (_beaconFocusTimer) clearTimeout(_beaconFocusTimer);
  _beaconFocusTimer = setTimeout(() => {
    _beaconFocusTimer = null;
    try { loadMarketBeacon(true); } catch (e) { /* 静默 */ }
  }, 250);
}

/* 直达沪深300 指数卡：滚动到卡片并展开（卡排在最后，不点很难发现） */
function beaconJumpIndex() {
  const tiles = Array.from(document.querySelectorAll("#beaconBody .beacon-tile"));
  const t = tiles.find(x => (x.getAttribute("data-name") || "") === "沪深300");
  if (!t) { toast("风向标里没有沪深300卡（可能还在计算中）", "beacon-no-idx"); return; }
  const i = String(t.id || "").replace("beaconCard_", "");
  beaconToggle(i, true);
  t.scrollIntoView({ behavior: "smooth", block: "start" });
}

function beaconToggleAll(open) {
  document.querySelectorAll("#beaconBody [id^='beaconSec_']").forEach(b => {
    beaconToggle(b.id.replace("beaconSec_", ""), open);
  });
}

/* 实时价：与猎手同款（单飞 + TTL + **非空才认**，避免冷启动回空把 TTL 刷掉导致整列干等）。 */
async function loadBeaconQuotes(force) {
  if (_beaconQ.inflight) return;
  const now = Date.now();
  if (!force && now - _beaconQ.last < BEACON_Q_TTL_MS) { _applyBeaconQuotes(); return; }
  if (!_tabActive("tab-signals")) return;     // 看不见就不出网（⚠️ 风向标在 tab-signals 里；
                                              // 原来写成 "tab-live"——**根本不存在这个页面 id**，
                                              // 恒 false ⇒ 价/涨幅列永远 ⏳，2026-10-13 修）
  // 2026-12-07：只给**展开的卡片**取实时价；收起卡的行在 DOM 里但 display:none，
  // 原来一次把 ~1000 行全丢给 load_quotes_for（还要算 4 组 ma5），纯属白打。
  const tds = document.querySelectorAll(
    "#beaconBody .beacon-detail:not([style*='display: none']) td.h-price[data-hcode]");
  if (!tds.length) return;
  const codes = Array.from(tds).map(td => td.getAttribute("data-hcode"));
  _beaconQ.inflight = true;
  try {
    const r = await apiCall("load_quotes_for", codes, null, false);
    const qm = (r && r.quotes) || {};
    if (Object.keys(qm).length) { Object.assign(_beaconQ.cache, qm); _beaconQ.last = Date.now(); }
    _applyBeaconQuotes();
  } catch (e) { /* 静默：拿不到就保持 ⏳，不刷成 — */ }
  finally { _beaconQ.inflight = false; }
}

function _applyBeaconQuotes() {
  const _set = (td, html) => { if (td.innerHTML !== html) td.innerHTML = html; };
  document.querySelectorAll("#beaconBody td.h-price[data-hcode]").forEach(td => {
    const q = _beaconQ.cache[td.getAttribute("data-hcode")];
    if (q) _set(td, hunterPriceHtml(q));
  });
  // 市值列（2026-10-22）：与价同源（同一次 load_quotes_for 返回）
  document.querySelectorAll("#beaconBody td.h-mktcap[data-hcode]").forEach(td => {
    const q = _beaconQ.cache[td.getAttribute("data-hcode")];
    if (q) _set(td, hunterMktcapHtml(q));
  });
}

/* ── 风向标「指数市值前 N」方格（2026-11-24 owner：每个指数取市值最大的 N 只，方格显示涨幅）
   2026-12-01 owner：科创50 扩到 50 只、新增上证50 / 创业板50 各 50 只（其余仍前 10）。
   名单来自 `load_index_leaders`（后端 core.index_leaders，**日频**缓存，宽基=对应板块
   市值前 N、中证500=成分表筛选后取前 10、中证1000=前20/中段20/末端20 三段）；涨幅走 `load_quotes_for`（与建仓表/
   猎手同一条 QuoteBus 行情，15s 一拍）。
   为什么名单与行情分开：名单一天一变（重建要 40~80s），行情 15s 一变 —— 混在一个
   端点里会让"名单刷新"变成高频重活。
   每行显示「名称 + 最新总市值 + 涨幅」（2026-12-01 owner：要显示股票最新的市值）。 */
const _IDX_LEADERS_TTL_MS = 60000;          // 名单轮询（守卫 TTL 登记：86400s > 60s）
let _idxLeaders = { data: null, ts: 0, inflight: false };
let _idxLeadersMarkN = 0;
let _idxQ = { cache: {}, last: 0, inflight: false };
const IDX_Q_TTL_MS = 15000;

function _ilPct(q) {
  if (!q || q.change_pct == null) return '<span class="cell-dim">⏳</span>';
  const v = Number(q.change_pct);
  const cls = v > 0.005 ? "up" : v < -0.005 ? "down" : "cell-dim";
  return `<span class="il-pct ${cls}">${v >= 0 ? "+" : ""}${fmt(v, 2)}%</span>`;
}

/* 2026-12-01 owner：「要显示股票最新的市值」。
   优先用 15s 一拍的实时快照（腾讯 f45 = 总市值，亿元，与猎手表同一口径/同一个
   `hunterMktcapHtml` 渲染）；行情还没到的头几秒，先用名单里构建时的市值顶上
   （GM/东财给的是**元** ⇒ /1e8 换成亿元），不留空白。 */
function _ilMcHtml(q, r) {
  if (q && q.mktcap != null) return hunterMktcapHtml(q);
  const raw = (r && r.mktcap != null) ? Number(r.mktcap) : null;
  if (raw && raw > 0) {
    const yi = raw / 1e8;
    const txt = yi >= 10000 ? (yi / 10000).toFixed(2) + "万亿"
                            : Math.round(yi).toLocaleString("en-US") + "亿";
    return `<span class="mono cell-dim" title="名单构建时的总市值（实时行情到达后自动更新）">${txt}</span>`;
  }
  return '<span class="cell-dim">—</span>';
}

/* 2026-12-01 owner：「再加上5日涨幅」。
   口径 = 最新价 / 5 个交易日前收盘 − 1（后端名单带 `c5` 基准，随 15s 行情刷新）；
   首帧实时价未到时，用名单里的 `c0`（最近已完成日收盘）算静态值，不留空。 */
function _ilChg5(q, r) {
  const c5 = (r && r.c5 != null) ? Number(r.c5) : null;
  if (!c5) return '<span class="cell-dim">—</span>';
  const live = q && q.price != null ? Number(q.price) : null;
  const px = live != null ? live : ((r && r.c0 != null) ? Number(r.c0) : null);
  if (!px) return '<span class="cell-dim">—</span>';
  const v = (px / c5 - 1) * 100;
  const cls = v > 0.005 ? "up" : v < -0.005 ? "down" : "cell-dim";
  const basis = live != null ? "最新价" : "最近收盘";
  return `<span class="il-c5 ${cls}"`
    + ` title="5日涨幅 = ${basis} ${px} / 5个交易日前收盘 ${c5.toFixed(2)} − 1">`
    + `${v >= 0 ? "+" : ""}${v.toFixed(2)}%</span>`;
}

function _idxLeaderGridHtml() {
  const d = _idxLeaders.data;
  if (!d || d.pending || !d.items || !Object.keys(d.items).length) {
    return '<div class="empty cell-dim" style="font-size:11px;padding:4px 2px">'
      + '指数市值名单准备中（首次约 1 分钟，算完自动出现）…</div>';
  }
  return Object.keys(d.items).map(name => {
    const rows = d.items[name] || [];
    const n = rows.length;
    // 2026-12-01：50 只的格子双列排（否则一格 50 行把下面的板块卡全推到屏幕外）
    const many = n > 12;
    // 2026-12-05 owner：中证1000 = 市值前20 / 中段20 / 末端20（后端行带 seg）。
    const hasSeg = rows.some(r => r && r.seg);
    const _all = name === "沪深300";      // 2026-12-06：沪深300 = 全部成分
    // 2026-12-06 owner：「上证50 和 科创50 做同样的操作」——这三张指数卡按一级板块
    // 分成小框显示（后端 load_index_leaders 给行补 sector）。
    const _secNames = new Set(["沪深300", "上证50", "科创50"]);
    const rowHtml = r => {
      const code = String(r.code || "").split("_")[0];
      const q = _idxQ.cache[code];
      const tag = r.seg ? `${esc(r.seg)}` : (_all ? "沪深300 成分" : `市值前${n}`);
      const _mk = _macdLogoBadges(r.wm || null, r.mm || null, false);
      return `<div class="il-row" data-ilcode="${esc(code)}" title="${esc(r.name || code)} · ${esc(name)} · ${tag}（双击看K线）"
                   ondblclick="openStockChart('${esc(code)}','${esc(r.name || "")}')">
        <span class="il-nm">${_mk}${mktNameHtml(r.name || code, code)}</span>`
        + `<span class="il-mc">${_ilMcHtml(q, r)}</span>`
        + `<span class="il-c5-slot">${_ilChg5(q, r)}</span><span class="il-pct-slot">${_ilPct(q)}</span></div>`;
    };
    let body;
    // 2026-12-06 owner：「沪深300按照板块分类显示」——行带后端 `sector`（一级板块，
    // 与猎手同一口径 _concept_board），按板块分组成带 `il-seg` 组头的小段；
    // 组按只数降序、同数按名称；组内保持后端「当日涨幅降序」。
    const _bySector = _secNames.has(name) && rows.some(r => r && r.sector);
    if (hasSeg) {
      const groups = [];
      rows.forEach(r => {
        const seg = String((r && r.seg) || "");
        let g = groups[groups.length - 1];
        if (!g || g.seg !== seg) { g = { seg, rows: [] }; groups.push(g); }
        g.rows.push(r);
      });
      body = groups.map(g =>
        `<div class="il-seg">${esc(g.seg)}<span class="il-seg-n">${g.rows.length} 只</span></div>`
        + g.rows.map(rowHtml).join("")
      ).join("");
    } else if (_bySector) {
      const gmap = new Map();
      rows.forEach(r => {
        const k = String((r && r.sector) || "未分类");
        if (!gmap.has(k)) gmap.set(k, []);
        gmap.get(k).push(r);
      });
      // 2026-12-06 owner：「沪深300应该有若干个小框，标注出对应的行业板块，然后里面是
      // 对应的个股」——每个板块一个小框；框内行沿用完整四列（名称/总市值/5日/当日），
      // owner 追加反馈「当日涨幅 5日涨幅 总市值信息消失了」⇒ 数字必须保留。
      body = `<div class="il-sectors">` + [...gmap.entries()]
        .sort((a, b) => (b[1].length - a[1].length) || a[0].localeCompare(b[0]))
        .map(([k, arr]) =>
          `<div class="il-sector-box"><div class="il-sector-head">${esc(k)}`
          + `<span class="il-sector-n">${arr.length}</span></div>`
          + `<div class="il-sector-rows">` + arr.map(rowHtml).join("") + `</div></div>`
        ).join("") + `</div>`;
    } else {
      body = rows.map(rowHtml).join("");
    }
    // 2026-12-06：沪深300 = 全部成分（300 只），限高滚动；其余仍是"市值前 N"
    const big = n > 60 || _bySector;      // 分格显示需要整行宽度，否则小框挤成一列
    const sub = hasSeg ? "市值前20 / 中段20 / 末端20"
      : (_bySector ? `按板块分类 · ${n} 只`
        : (_all ? `全部成分 ${n} 只` : `市值前${n}`));
    return `<div class="il-tile${many ? " many" : ""}${big ? " big" : ""}"><div class="il-head">${esc(name)}`
      + `<span class="il-sub">${sub}</span></div>`
      + `<div class="il-body${many ? " many" : ""}">${body}</div></div>`;
  }).join("");
}

function _renderIndexLeaderGrid() {
  const el = document.getElementById("indexLeadGrid");
  if (!el) return;
  if (_isScrolling()) { _deferHeavy("idxGrid", () => _renderIndexLeaderGrid()); return; }
  const html = _idxLeaderGridHtml();
  // 2026-12-17：只在「名单真的变了 / 容器换了」时重建。原先每 10s 都拼 500+ 行 HTML 再读
  // 一次 `el.innerHTML` 序列化比对（主线程几十 ms，外加 15s 一次整格重建），滚动时肉眼可见卡顿。
  if (html && (_idxLeaders.lastEl !== el || _idxLeaders.lastHtml !== html)) {
    _idxLeaders.lastEl = el;
    _idxLeaders.lastHtml = html;
    el.innerHTML = html;
  }
  _applyIdxLeaderQuotesDom();
}

/* 2026-12-17：指数方格只就地更新「市值 / 5日 / 当日」三格，不重建 500+ 行 DOM。
   `_loadIdxLeaderQuotes` 每 15s 拿到新报价后调用；内容没变不碰 DOM。 */
function _applyIdxLeaderQuotesDom() {
  const grid = document.getElementById("indexLeadGrid");
  const d = _idxLeaders.data;
  if (!grid || !d || !d.items) return;
  if (_isScrolling()) { _deferHeavy("idxQuotes", () => _applyIdxLeaderQuotesDom()); return; }
  let byCode = _idxLeaders.byCode;
  if (!byCode) {
    byCode = {};
    Object.keys(d.items).forEach(name => (d.items[name] || []).forEach(r => {
      const c = String((r && r.code) || "").split("_")[0];
      if (c) byCode[c] = r;
    }));
    _idxLeaders.byCode = byCode;
  }
  const _set = (el, html) => {
    if (el && el.__ilH !== html) { el.innerHTML = html; el.__ilH = html; }
  };
  grid.querySelectorAll(".il-row[data-ilcode]").forEach(row => {
    const code = row.getAttribute("data-ilcode");
    const r = byCode[code];
    if (!r) return;
    const q = _idxQ.cache[code];
    _set(row.querySelector(".il-mc"), _ilMcHtml(q, r));
    _set(row.querySelector(".il-c5-slot"), _ilChg5(q, r));
    _set(row.querySelector(".il-pct-slot"), _ilPct(q));
  });
}

async function loadIndexLeaders(force) {
  if (_idxLeaders.inflight) return;
  const now = Date.now();
  // TTL 内不再重拼整格 HTML（报价更新走 _applyIdxLeaderQuotesDom 就地补）
  if (!force && _idxLeaders.data && now - _idxLeaders.ts < _IDX_LEADERS_TTL_MS) return;
  // ⚠️ 不再按 tab 可见性挡：名单的后台重建由这次调用触发（后端只读缓存/踢线程），
  //    如果只在信号页才问，用户不开那个页时名单就永远不建（2026-11-24 真机踩到：
  //    缓存里缺上证指数一整天）。渲染本身仍然是"元素不存在就返回"，零成本。
  _idxLeaders.inflight = true;
  try {
    const d = await apiCall("load_index_leaders");
    let _dJson = "";
    try { _dJson = JSON.stringify(d || null); } catch (e) { _dJson = ""; }
    const _changed = _dJson !== _idxLeaders.lastJson;
    _idxLeaders.data = d || null;
    _idxLeaders.ts = Date.now();
    if (_changed) {
      _idxLeaders.lastJson = _dJson;
      _idxLeaders.byCode = null;
      _renderIndexLeaderGrid();
    } else {
      _applyIdxLeaderQuotesDom();
    }
    if (d && d.pending) {                     // 名单还在后台建（首次/跨日/换 schema）
      setTimeout(() => loadIndexLeaders(true), 8000);   // 8s 后补一枪，别等满 60s
    } else {
      _loadIdxLeaderQuotes();                 // 名单到手 ⇒ 立刻补涨幅
      // 2026-12-17：wm/mm logo 状态后台单飞补（~2~4s）⇒ 短重试，不等满 60s（上限 8 次防死循环）
      if (d && d.marks_pending) {
        if (_idxLeadersMarkN < 8) {
          _idxLeadersMarkN++;
          setTimeout(() => loadIndexLeaders(true), 1200);
        }
      } else {
        _idxLeadersMarkN = 0;
      }
    }
  } catch (e) { /* 静默：保持"准备中" */ }
  finally { _idxLeaders.inflight = false; }
}

async function _loadIdxLeaderQuotes(force) {
  if (_idxQ.inflight) return;
  // 2026-12-07：指数方格在 tab-signals；人不在本页时不必每次拉 300 只快照。
  if (!_tabActive("tab-signals")) return;
  const now = Date.now();
  if (!force && now - _idxQ.last < IDX_Q_TTL_MS) return;
  const d = _idxLeaders.data;
  if (!d || !d.items) return;
  const codes = [];
  Object.values(d.items).forEach(rows => (rows || []).forEach(r => {
    const c = String(r.code || "").split("_")[0];
    if (c && !codes.includes(c)) codes.push(c);
  }));
  if (!codes.length) return;
  _idxQ.inflight = true;
  try {
    const r = await apiCall("load_quotes_for", codes, null, false);
    const qm = (r && r.quotes) || {};
    if (Object.keys(qm).length) { Object.assign(_idxQ.cache, qm); _idxQ.last = Date.now(); }
    _applyIdxLeaderQuotesDom();
  } catch (e) { /* 保持 ⏳ */ }
  finally { _idxQ.inflight = false; }
}

function _tabActive(id) {
  const p = document.getElementById(id);
  return !!(p && p.classList && p.classList.contains("active"));
}

/* ================= 各区块渲染 ================= */
function renderAll(p, tradePnl) {
  // 2026-10-10: KPI 日快照 / 各股信号数 / K4 胜率 区块已按 owner 需求删除。
  // 2026-10-10: 「shadow 近阈 · 仓控与推送」整块按 owner 需求删除（renderShadow 已移除）。
  // 2026-08-23: 持仓对照/盘中结算/系统看板已从"每日复盘"tab移除
  renderPB(p.position_builder);
  loadAbnormalPool();          // 「建仓信号扫描」下面的异常监控池（2026-10-22）
  loadShelterPool();           // ⚓ 避风港湾（2026-10-29 owner，同款表）
  // P4-3: 自动盘状态 + 全页 KILL_SWITCH 横幅
  loadAutoStatus();
}

/* ---- ECharts 辅助 ---- */
// 2026-11-22（P2-5）：echarts.min.js（~1MB）不再同步阻塞首屏 —— 首次真正画图时才
// 动态注入；并发调用共用同一 Promise（单飞）；加载期间的渲染请求**排队补画**而不是丢帧
// （原 `const echarts = window.echarts` + 各渲染点 `if (!echarts) return` 直接丢帧）。
let echarts = window.echarts || null;
let _echartsLoading = null;
function _ensureEcharts() {
  if (echarts) return Promise.resolve(echarts);
  if (_echartsLoading) return _echartsLoading;
  _echartsLoading = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = "vendor/echarts.min.js";
    s.onload = () => { echarts = window.echarts; resolve(echarts); };
    s.onerror = () => { _echartsLoading = null; reject(new Error("echarts.min.js 加载失败")); };
    document.head.appendChild(s);
  });
  return _echartsLoading;
}
const echInstances = {};
function echRender(id, opt) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队，加载完补画这一帧（不丢帧）
    _ensureEcharts().then(() => echRender(id, opt))
      .catch(e => console.error(`[图表] ${id} echarts 加载失败：`, e));
    return;
  }
  const el = document.getElementById(id);
  if (!el) return;
  let inst = echInstances[id];
  // ⚠️ 2026-10-13：容器被 `innerHTML` 重建后，缓存实例仍绑在**已脱离文档的旧节点**上；
  //   再 setOption 只会画进那个看不见的节点 ⇒ 界面留白。
  //   实测症状：交割单台账「逐股盈亏」图**先显示再消失** —— `renderTradeHistory` 每次都
  //   先 `thBars.innerHTML = ""` 重建容器（598 行），而容器 id 是按下标生成的
  //   (`echThBar_0/1`)，第二次渲染 id 不变 ⇒ 命中陈旧实例。
  //   修法：实例的 DOM 与当前节点不一致 ⇒ 弃掉重建（不 dispose 会同时泄漏旧的 canvas）。
  if (inst && typeof inst.getDom === "function" && inst.getDom() !== el) {
    try { inst.dispose(); } catch (e) { /* 已销毁，忽略 */ }
    inst = null;
    delete echInstances[id];
  }
  if (!inst) {
    // 不可见时也 init（ECharts 容错零宽），切换 tab 时 resize
    inst = echarts.init(el);
    echInstances[id] = inst;
  }
  inst.setOption(opt, { notMerge: true });
}
function echClear(id) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = '<div class="empty">无数据</div>';
  if (echInstances[id]) { echInstances[id].dispose(); delete echInstances[id]; }
}
// 单张图渲染失败不能连累同页其它图。
// 2026-10-10 事故：renderTradeHistory 里一个变量声明晚于使用（TDZ ReferenceError），
// 函数在中间就抛了，后面三张图**静默留白**、界面上没有任何提示，排查花了一轮来回。
// 用 echGuard 把每张图各自包起来：出错在控制台点名是哪张，其余照画。
function echGuard(name, fn) {
  try { fn(); }
  catch (e) { console.error(`[图表] ${name} 渲染失败：`, e); }
}
// tab 切换时 resize 所有 ECharts
function resizeAllEch() {
  Object.values(echInstances).forEach(i => i.resize());
  // 年限宽度图 / 站上20线占比图 / 市场情绪图 是独立实例（不在 echInstances 里）
  if (ma365Inst) { try { ma365Inst.resize(); } catch (e) { } }
  if (ma20Inst) { try { ma20Inst.resize(); } catch (e) { } }
  if (sentInst) { try { sentInst.resize(); } catch (e) { } }
  if (sentBreadthInst) { try { sentBreadthInst.resize(); } catch (e) { } }
  if (sentCompositeInst) { try { sentCompositeInst.resize(); } catch (e) { } }
}
window.addEventListener("resize", () => {
  Object.values(echInstances).forEach(i => i.resize());
});
// 2026-10-18：窗口恢复/切回页面时，零尺寸的图要自己重画（不能只等下一个 10s 轮询）。
let _turnoverResizeTimer = null;
window.addEventListener("resize", () => {
  if (_turnoverResizeTimer) clearTimeout(_turnoverResizeTimer);
  _turnoverResizeTimer = setTimeout(() => {
    _turnoverResizeTimer = null;
    _turnoverSizeRetryN = 0;
    drawTurnoverHist();
  }, 350);
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    _turnoverSizeRetryN = 0;
    setTimeout(drawTurnoverHist, 150);
  }
});
const ECH_BASE = {
  backgroundColor: "transparent",
  textStyle: { color: "#8b949e" },
  grid: { left: 48, right: 20, top: 30, bottom: 34 },
  tooltip: { backgroundColor: "#161b22", borderColor: "#30363d", textStyle: { color: "#c9d1d9", fontSize: 12 } },
  xAxis: {
    axisLine: { lineStyle: { color: "#30363d" } },
    axisLabel: { color: "#8b949e", fontSize: 10 },
    axisTick: { show: false },
  },
  yAxis: {
    axisLine: { show: false },
    axisLabel: { color: "#8b949e", fontSize: 10 },
    splitLine: { lineStyle: { color: "rgba(139,148,158,.15)" } },
  },
};

/* ---- 历史成交盈亏（2026-10-10 需求3）：券商「历史成交」→ 逐股已实现盈亏 · 做T收益 ----
   全站账户列表的唯一来源就是这份台账；改完要连带刷新账户相关的各面板。 */
/* 交割单台账（2026-10-28）：加 30s TTL。原来每次切到「图表分析」都重拉一次 ——
   回来、出去、再回来就是三次桥往返（每次 ~0.5~3s）。台账是日频数据，30s 复用够。
   需要立刻看到新导入的台账时，导入/刷新路径会显式传 force。 */
let _tradeHistCache = { ts: 0, data: null };
async function loadTradeHistory(force) {
  try {
    if (!force && _tradeHistCache.data && Date.now() - _tradeHistCache.ts < 30000) {
      renderTradeHistory(_tradeHistCache.data);
      return;
    }
    const d = await apiCall("load_trade_history");
    _tradeHistCache = { ts: Date.now(), data: d || {} };
    renderTradeHistory(d || {});
  } catch (e) { /* 桥接未就绪时忽略 */ }
}

/* 台账自检（2026-12-08）：券商导出的「可用余额/证券余额/股票余额」列是**逐笔成交后的持仓快照**，
   和重放出来的持仓逐笔相等 ⇒ 这份导出覆盖了账户的完整历史，已实现/浮动可直接采信；
   对不上 ⇒ 导出窗口之前还有持仓（或漏了成交），那些票的已实现只算了配对得上的一部分。 */
function _reconText(d) {
  const r = (d && d.recon) || null;
  if (!r || !r.is_share_balance || !r.checked) return "";
  return r.mismatch
    ? `⚠ 股份余额 ${r.mismatch}/${r.checked} 笔对不上（导出窗口前有持仓或漏成交）`
    : `✓ 股份余额 ${r.checked} 笔全对`;
}

/* 导入/追加成交后的统一收尾：重绘台账 + 刷新账户/侧栏 + 丢缓存 + 状态提示。 */
function _afterTradeImport(d, label) {
  renderTradeHistory(d);
  refreshAccountLabels();   // 账户名以新台账为准，持仓表等要跟着更新
  // 2026-12-02 owner：「加载最新交割单后更新所有的盈亏信息」——
  // 导入接口已把台账的已实现写回 accounts_config ⇒ 立即重拉侧栏/账户汇总/仓位管理器，
  // 不等下一次 10s 指纹轮询（否则用户看到的还是旧已实现/旧收益率）。
  apiCall("load_portfolio_config").then(cfg => {
    if (!cfg) return;
    portfolioCfg = cfg;
    if (state.quotes && state.quotes.length) updateSidebarSummary(state.quotes);
  }).catch(() => {});
  // 台账变了 ⇒ 历史成交/累计曲线的 30s 缓存丢掉，避免切页又回到旧值
  _tradeHistCache = { ts: 0, data: null };
  // 2026-12-02 owner：导入/分析完成要有明确提示，再让用户去点「月度」
  try {
    const _n = (d.range || {}).n_trades || 0;
    const _accs = (d.accounts || []).map(a => a.account).filter(Boolean);
    statusEl(`${label}：${_n} 笔`
      + (_accs.length > 1 ? ` · ${_accs.length} 个账户` : "")
      + ` · 已实现 ${fmt(d.total_realized, 0)} · 浮动 ${fmt(d.total_unrealized, 0)}`
      + (_reconText(d) ? ` · ${_reconText(d)}` : "")
      + ` —— 可点击逐股明细的「📊月度」查看每月盈亏`, "ok");
  } catch (e) { /* 状态栏不存在时忽略 */ }
}

async function importTradeHistory() {
  const meta = document.getElementById("thMeta");
  if (meta) meta.textContent = "解析中…（多份大文件约需数秒）";
  try {
    const d = await apiCall("import_trade_history");
    if (!d || !d.imported) {
      if (d && d.cancelled) { loadTradeHistory(true); return; }   // 强制：取消后要反映真实状态
      if (meta) meta.innerHTML = `<span class="down">导入失败：${esc((d && d.error) || "未知错误")}</span>`;
      return;
    }
    _afterTradeImport(d, "交割单分析完成");
  } catch (e) {
    if (meta) meta.innerHTML = `<span class="down">导入失败：${esc(e.message)}</span>`;
  }
}

/* 「添加历史交割单」（2026-12-08 owner）：交割单与历史成交**互为补充、同属一个账户** ⇒
   默认直接并进已有账户（按来源标记各自维护，重导一份不会冲掉另一份）。
   只有台账里**已有多个账户且文件没有资金账号列**时，才弹框问这次属于哪个账户。 */
async function importTradeStatement() {
  const meta = document.getElementById("thMeta");
  if (meta) meta.textContent = "解析中…（多份大文件约需数秒）";
  try {
    let d = await apiCall("import_trade_statement");
    if (d && d.needs_account) {
      const acc = await _promptAccountName(d.suggest || "", d.choices || []);
      if (!acc) { if (meta) meta.textContent = "已取消"; return; }
      if (meta) meta.textContent = "解析中…（正在并入台账）";
      d = await apiCall("import_trade_statement", d.files, acc);
    }
    if (!d || !d.imported) {
      if (d && d.cancelled) { loadTradeHistory(true); return; }
      if (meta) meta.innerHTML = `<span class="down">导入失败：${esc((d && d.error) || "未知错误")}</span>`;
      return;
    }
    _afterTradeImport(d, "交割单已并入台账");
  } catch (e) {
    if (meta) meta.innerHTML = `<span class="down">导入失败：${esc(e.message)}</span>`;
  }
}

/* 小输入框弹窗（Promise）：返回账户名；取消返回 null。
   choices = 台账里已有的账户名 ⇒ 给一排快捷按钮（多账户时用）。 */
function _promptAccountName(suggest, choices) {
  const opts = (choices || []).filter(Boolean);
  return new Promise(resolve => {
    const ov = document.createElement("div");
    ov.className = "modal-mask";
    ov.innerHTML = `<div class="modal" style="width:460px">
      <div class="modal-title">这份文件没有资金账号</div>
      <div class="modal-body" style="padding:14px">
        <div class="cell-dim" style="font-size:12px;line-height:1.7;margin-bottom:8px">
          台账里有多个账户，请指明这份文件属于哪个；也可以输入新账户名。
          同名账户会合并建账，不同名各自独立。</div>
        ${opts.length ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px">`
          + opts.map(a => `<button class="mini-btn stmt-acc-pick" data-acc="${esc(a)}">${esc(a)}</button>`).join("")
          + `</div>` : ""}
        <input id="stmtAccInput" class="mini-input" style="width:100%"
               value="${esc(suggest || "")}" placeholder="账户名">
      </div>
      <div style="display:flex;gap:8px;justify-content:flex-end;padding:10px 14px">
        <button class="mini-btn" id="stmtAccCancel">取消</button>
        <button class="mini-btn primary" id="stmtAccOk">确定</button>
      </div>
    </div>`;
    document.body.appendChild(ov);
    const inp = ov.querySelector("#stmtAccInput");
    const done = v => { try { ov.remove(); } catch (e) { } resolve(v); };
    ov.querySelector("#stmtAccCancel").onclick = () => done(null);
    ov.querySelector("#stmtAccOk").onclick = () => {
      const v = (inp.value || "").trim();
      if (!v) { inp.focus(); return; }
      done(v);
    };
    ov.querySelectorAll(".stmt-acc-pick").forEach(b => {
      b.onclick = () => done(b.dataset.acc);
    });
    inp.addEventListener("keydown", e => {
      if (e.key === "Enter") ov.querySelector("#stmtAccOk").click();
    });
    setTimeout(() => inp.focus(), 30);
  });
}

// 全站账户列表（历史成交为源）——启动拉一次，导入后刷新
async function refreshAccountLabels() {
  try {
    const d = await apiCall("load_accounts");
    state.accountList = (d && d.accounts) || [];
  } catch (e) { /* 忽略 */ }
}

/* ===== 文件版本指纹 → 按需重拉面板（2026-11-02 owner） =====
   owner：「每次更新的时候要把仓位管理器，以及图表分析中的信息都更新掉」。
   后端 `state_revision` 返回 holdings_manual / accounts_config / 交割单台账 三个文件的
   mtime+size 指纹（3 次 stat，本征微秒级），搭在 `load_day` 和 10s `poll_live_bundle` 里回来，
   **零额外桥往返**。指纹变了才重拉受影响的面板，不刷新整页（保住滚动位置/展开状态）。 */
let _stateRev = null;      // 上一次指纹（JSON 串）
/* baselineOnly=true：调用方（loadAndRender）自己就会重拉这些面板 ⇒ 只记基线，不重复触发。 */
function _applyStateRev(rev, baselineOnly) {
  if (!rev || typeof rev !== "object") return;
  const sig = JSON.stringify(rev);
  const prev = _stateRev;
  _stateRev = sig;
  if (baselineOnly) return;
  if (prev === null) return;              // 首帧只记基线
  if (prev === sig) return;
  let old = {};
  try { old = JSON.parse(prev) || {}; } catch (e) { old = {}; }
  const ch = k => (rev[k] || "") !== (old[k] || "");
  // 账户配置变 → 侧栏总资金/已实现 + 仓位管理器的本金/可用
  if (ch("accounts")) {
    apiCall("load_portfolio_config").then(cfg => {
      if (!cfg) return;
      portfolioCfg = cfg;
      if (state.quotes && state.quotes.length) updateSidebarSummary(state.quotes);
    }).catch(() => {});
  }
  // 持仓文件/交割单台账变 → 图表分析（逐股已实现/月度/累计曲线/券商口径/回本需涨）+ 账户列表
  // ⚠️ 券商口径 pos_qty/pos_cost 与「回本需涨」都按 holdings_manual 重算 ⇒ 持仓更新也必须重拉台账
  if (ch("ledger") || ch("holdings")) {
    _tradeHistCache = { ts: 0, data: null };   // 失效 30s TTL，强制重拉
    loadTradeHistory(true);
    refreshAccountLabels();
  }
  // 持仓文件变 → 持仓股体检表立即重拉（后端 _ob_cache 按 holdings 指纹自动失效；
  // 新增持仓走 _kick_cold_chart_warm 自动补图表缓存），不必等 60s 轮询或重启
  if (ch("holdings")) {
    try { loadOBAnalysis(); } catch (e) { /* 面板未就绪时下一拍轮询兜底 */ }
    apiCall("load_quotes").then(q => {
      if (q && q.quotes) updateSidebarSummary(q.quotes);
    }).catch(() => {});
  }
}

/* 按资金账号切一份台账视图：stocks 直接筛；monthly/t_monthly 筛完按月合并；
   cum 是账户内累计值，跨账户同日相加即为合并账户的累计。 */
function _jgdSlice(d, acc) {
  const keep = r => !acc || (r.account || "") === acc;
  const byMonth = rows => {
    const m = {};
    rows.filter(keep).forEach(r => {
      const o = m[r.month] || (m[r.month] = {
        month: r.month, realized: 0, fees: 0, n_trades: 0, n_pairs: 0, n_days: 0 });
      o.realized += r.realized || 0;
      o.fees += r.fees || 0;
      o.n_trades += r.n_trades || 0;
      o.n_pairs += r.n_pairs || 0;
      o.n_days += r.n_days || 0;
      o.total_pnl = (o.total_pnl || 0) + (r.total_pnl || 0);
    });
    return Object.keys(m).sort().map(k => m[k]);
  };
  // ⚠️ d.cum 的每一行**已经是该账户的累计值**（后端按账户各自累计），这里只能筛选+排序，
  // 绝不能再累加一遍——否则单账户视图会二次累计（380→622 会画成 380→1002）。
  const cum = (d.cum || []).filter(keep)
    .slice().sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  const stocks = (d.stocks || []).filter(keep);
  return {
    stocks,
    monthly: byMonth(d.monthly || []),
    tMonthly: byMonth(d.t_monthly || []),
    cum,
    totalRealized: stocks.reduce((a, s) => a + (s.realized || 0), 0),
    totalUnreal: stocks.reduce((a, s) => a + (s.unrealized || 0), 0),
    totalPnl: stocks.reduce((a, s) => a + (s.total_pnl || 0), 0),
    totalFees: stocks.reduce((a, s) => a + (s.fees || 0), 0),
    totalT: (d.t_stocks || []).filter(keep).reduce((a, s) => a + (s.pnl || 0), 0),
    totalTNet: (d.t_stocks || []).filter(keep).reduce((a, s) => a + (s.pnl || 0), 0)
               - stocks.reduce((a, s) => a + (s.fees || 0), 0),
    tByStock: (d.t_stocks || []).filter(keep),
  };
}

/* ===== 手动盘盈亏：仍持仓的浮动叠加 10s 实时报价（2026-12-08 owner） =====
   问题：台账里的 `unrealized` 是**导入/加载那一刻**用日线缓存算的；导入后价格再动，
   meta 汇总 / 逐股明细 / 累计总盈亏末点都停在原位，看着像"盈亏没更新"。
   做法：用 `state.quotes`（10s 一轮，与持仓表同源）对 open_qty>0 的票重算
   市值/浮动/合计，再重算账户行、总计，并给「累计总盈亏」补一个**今日实时点**
   （同日已存在就原地更新）。全部从 realized/open_qty/cost_basis 重算 ⇒ **幂等**，
   反复渲染不会累加。取不到实时价的票保留台账原值（日线缓存 last_price）。 */
function _thLiveOverlay(d) {
  if (!d || !d.imported || !Array.isArray(d.stocks)) return d;
  const qmap = {};
  (state.quotes || []).forEach(q => {
    if (q && q.code && Number(q.price) > 0) qmap[String(q.code)] = Number(q.price);
  });
  if (!Object.keys(qmap).length) return d;
  const r2 = x => Math.round(x * 100) / 100;
  let hit = 0;
  d.stocks.forEach(s => {
    const qty = Number(s.open_qty) || 0;
    const hq = Number(s.pos_qty) || 0;          // 券商实持股数（持仓截图对账）
    const px = (qty > 0 || hq > 0) ? qmap[String(s.code)] : null;
    if (!(px > 0)) return;
    s.last_price = Math.round(px * 1000) / 1000;
    if (qty > 0) {
      hit++;
      const mv = r2(px * qty);
      s.market_value = mv;
      s.unrealized = r2(mv - (Number(s.cost_basis) || 0));
      // 合计含「其他收支」（股息/补扣），与券商「期间盈亏」同口径（2026-12-08）
      s.total_pnl = r2((Number(s.realized) || 0) + s.unrealized + (Number(s.misc) || 0));
      if (s.mtd_base_pnl != null) s.mtd_reduction = r2(s.total_pnl - Number(s.mtd_base_pnl));
    }
    // 券商口径 = 实持股数 ×(现价 − 券商摊薄成本)，即券商 App 的「参考盈亏」（只算当前持仓段）
    if (hq > 0 && Number(s.pos_cost) > 0) s.broker_pnl = r2(px * hq - hq * Number(s.pos_cost));
  });
  if (!hit) return d;
  // 账户行 / 总计：按（账户, 股票）重新求和（不是累加 ⇒ 幂等）
  const acc = {};
  d.stocks.forEach(s => {
    const k = s.account || "";
    const a = acc[k] || (acc[k] = { u: 0, mv: 0, b: 0, nb: 0 });
    a.u += Number(s.unrealized) || 0;
    a.mv += Number(s.market_value) || 0;
    if (s.broker_pnl != null) { a.b += Number(s.broker_pnl) || 0; a.nb++; }
  });
  (d.accounts || []).forEach(a => {
    const x = acc[a.account || ""];
    if (!x) return;
    a.unrealized = r2(x.u);
    a.market_value = r2(x.mv);
    a.total_pnl = r2((Number(a.realized) || 0) + a.unrealized + (Number(a.misc) || 0));
    const buy = Number(a.buy_amt) || 0;
    if (buy) a.total_pct = Math.round(a.total_pnl / buy * 100 * 1000) / 1000;
    if (x.nb) a.broker_pnl = r2(x.b);
  });
  d.total_unrealized = r2(d.stocks.reduce((z, s) => z + (Number(s.unrealized) || 0), 0));
  d.total_pnl = r2((Number(d.total_realized) || 0) + d.total_unrealized + (Number(d.total_misc) || 0));
  // 「累计总盈亏」最后一点 = 累计已实现 + 当前浮动（与后端补点同口径）；按本地日期补今日点
  const _n = new Date();
  const _p2 = x => String(x).padStart(2, "0");
  const today = `${_n.getFullYear()}-${_p2(_n.getMonth() + 1)}-${_p2(_n.getDate())}`;
  const unrealOf = k => (acc[k] ? acc[k].u : 0);
  const lastCum = {};
  (d.cum || []).forEach(e => {
    const k = e.account || "";
    const l = lastCum[k];
    if (!l || String(e.date) >= String(l.date)) lastCum[k] = e;
  });
  Object.keys(lastCum).forEach(k => {
    const e = lastCum[k];
    const total = r2((Number(e.cum_realized) || 0) + unrealOf(k));
    if (String(e.date) === today) {
      e.cum_total = total;
      if (e.cum_buy) e.pct_total = Math.round(total / e.cum_buy * 100 * 1000) / 1000;
    } else {
      d.cum.push({ account: k, date: today, cum_realized: e.cum_realized,
                   cum_buy: e.cum_buy, pct: e.pct, cum_total: total,
                   pct_total: e.cum_buy ? Math.round(total / e.cum_buy * 100 * 1000) / 1000 : null,
                   live: true });
    }
  });
  const ca = d.cum_all || [];
  if (ca.length) {
    const e = ca[ca.length - 1];
    const tot = d.total_pnl;
    if (String(e.date) === today) {
      e.cum_total = tot;
      if (e.cum_buy) e.pct_total = Math.round(tot / e.cum_buy * 100 * 1000) / 1000;
      const prev = ca.length > 1 ? ca[ca.length - 2] : null;
      e.delta_total = r2(tot - (prev ? Number(prev.cum_total) || 0 : 0));
    } else {
      const prevTot = Number(e.cum_total) || 0;
      ca.push({ date: today, cum_realized: d.total_realized, cum_buy: e.cum_buy,
                pct: e.pct, cum_total: tot,
                pct_total: e.cum_buy ? Math.round(tot / e.cum_buy * 100 * 1000) / 1000 : null,
                delta_total: r2(tot - prevTot), live: true });
    }
  }
  d._th_live = true;
  return d;
}

/* 2026-12-24 owner：「最近两个月由亏转盈」的个股特殊标记。
   基线由后端给：`turn2_base_pnl`（两个月前最近交易日合计）、`mtd_base_pnl`（上月末合计）；
   当前 `total_pnl` 已由 `_thLiveOverlay` 按实时价刷新 ⇒ 这里只做阈值判定和说明文案。 */
function _thTurn2mInfo(s) {
  if (!s) return null;
  const cur = Number(s.total_pnl);
  if (!isFinite(cur) || cur < 0) return null;
  const _sg = (x) => (x >= 0 ? "+" : "") + fmt(x, 2);
  const b2 = Number(s.turn2_base_pnl);
  if (s.turn2_base_pnl != null && isFinite(b2) && b2 < 0) {
    const d = s.turn2_base || "两个月前";
    return { base: d, basePnl: b2, now: cur,
      title: `近两个月由亏转盈：两个月前（${d}）合计 ${_sg(b2)}（亏损） → 当前 ${_sg(cur)}（盈利）` };
  }
  const b1 = Number(s.mtd_base_pnl);
  if (s.mtd_base_pnl != null && isFinite(b1) && b1 < 0) {
    const d = s.mtd_base || "上月末";
    return { base: d, basePnl: b1, now: cur,
      title: `近两个月由亏转盈：上月末（${d}）合计 ${_sg(b1)}（亏损） → 当前 ${_sg(cur)}（盈利）` };
  }
  return null;
}

/* 该页可见时才重绘，15s 节流 + 价格指纹（收盘后/无变动 ⇒ 一次都不重绘，零 CPU）。 */
let _thLiveAt = 0, _thLiveSig = "";
function _thLiveTick() {
  if (!state.tradeHistory || !state.tradeHistory.imported) return;
  const tab = document.getElementById("tab-charts");
  if (!tab || !tab.classList || !tab.classList.contains("active")) return;
  const now = Date.now();
  if (now - _thLiveAt < 15000) return;
  const qmap = {};
  (state.quotes || []).forEach(q => { if (q && q.code) qmap[String(q.code)] = Number(q.price) || 0; });
  const sig = (state.tradeHistory.stocks || [])
    .filter(s => Number(s.open_qty) > 0).map(s => String(qmap[String(s.code)] || 0)).join(",");
  if (sig === _thLiveSig) return;          // 价格没变（收盘后）⇒ 不重绘
  _thLiveAt = now;
  _thLiveSig = sig;
  try { renderTradeHistory(state.tradeHistory); }
  catch (e) { /* 面板保持上一帧 */ }
}

function renderTradeHistory(d) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（echarts.graphic 不能裸用）
    _ensureEcharts().then(() => renderTradeHistory(d))
      .catch(e => console.error("[图表] 交割单台账 echarts 加载失败：", e));
    return;
  }
  d = _thLiveOverlay(d);   // 浮动部分用 10s 实时报价覆盖（幂等；见上方说明）
  const meta = document.getElementById("thMeta");
  const body = document.getElementById("thBody");
  if (!meta && !body) return;
  const sel = document.getElementById("thAccount");
  if (!d || !d.imported) {
    if (meta) meta.textContent = "尚未导入历史成交 —— 点右上「📥 导入历史成交」选择券商导出的 xls/xlsx（可多选，多期/多账户会自动合并去重）";
    ["echThMonth", "echThFee", "echThT", "echThTNet", "echThCum", "echThCumPct"].forEach(echClear);
    ["echThFeeTotal", "echThTTotal", "echThTNetTotal", "echThCumPctTotal"].forEach(id => {
      const el = document.getElementById(id); if (el) el.textContent = "";
    });
    if (sel) { sel.style.display = "none"; sel.innerHTML = ""; }
    const bb = document.getElementById("thBars"); if (bb) bb.innerHTML = "";
    const ab = document.getElementById("thAccounts");
    if (ab) ab.innerHTML = "";
    if (body) body.innerHTML = "";
    return;
  }
  state.tradeHistory = d;
  // 账户下拉：只有多账户时才出现（单账户/PDF 交割单没有 account 字段）
  const accs = (d.accounts || []).map(a => a.account || "").filter(Boolean);
  if (sel) {
    if (accs.length > 1) {
      if (sel.dataset.built !== accs.join("|")) {
        sel.innerHTML = `<option value="">全部账户（${accs.length}）</option>`
          + accs.map(a => `<option value="${esc(a)}">${esc(a)}</option>`).join("");
        sel.dataset.built = accs.join("|");
      }
      sel.style.display = "";
    } else {
      sel.style.display = "none";
    }
  }
  const acc = sel && sel.style.display !== "none" ? sel.value : "";
  const v = _jgdSlice(d, acc);
  const r = d.range || {};
  const f = (x) => (x >= 0 ? "+" : "") + fmt(x, 0);
  if (meta) {
    const nsrc = (d.sources || []).length;
    meta.innerHTML = `来源 <span class="mono">${esc(d.source || "—")}</span>`
      + (nsrc > 1 ? ` <span class="badge" style="background:#2a4a5a;color:#8ad4ff">${nsrc} 份合并</span>` : "")
      + (d.dup_dropped ? ` <span class="cell-dim">（重叠去重 ${d.dup_dropped} 笔）</span>` : "")
      + (acc ? ` · 账户 <b>${esc(acc)}</b>` : "")
      + ` · ${esc(r.start || "")} ~ ${esc(r.end || "")} · ${r.n_trades || 0} 笔 · `
      + `已实现 <span class="${clsOf(v.totalRealized)}"><b>${f(v.totalRealized)}</b></span> · `
      + `浮动 <span class="${clsOf(v.totalUnreal)}">${f(v.totalUnreal)}</span> · `
      + `合计 <b class="${clsOf(v.totalPnl)}">${f(v.totalPnl)}</b>`
      + (d._th_live ? ` <span class="badge" style="background:#1e3a2a;color:#3fb950" title="浮动部分按 10s 实时行情重算（不是导入时快照）">浮动含实时价</span>` : "")
      // 自检：导出自带的「股份余额」列 vs 重放持仓（逐笔）
      + (d.recon && d.recon.is_share_balance && d.recon.checked
          ? (d.recon.mismatch
              ? ` <span class="badge" style="background:#5a3a2a;color:#ffb454" title="${esc((d.recon.samples || []).join("；") || "导出窗口之前有持仓，或漏了成交")}">⚠ 股份余额 ${d.recon.mismatch}/${d.recon.checked} 对不上</span>`
              : ` <span class="badge" style="background:#1e3a2a;color:#3fb950" title="券商导出的「可用余额/股票余额」是逐笔持仓快照，与重放持仓逐笔相等 ⇒ 导出覆盖了账户完整历史，已实现/浮动可直接采信">✓ 股份余额 ${d.recon.checked} 笔全对</span>`)
          : "")
      + (d.recon && (d.recon.orphan || []).length
          ? ` <span class="badge" style="background:#5a3a2a;color:#ffb454" title="这些票在导出窗口之前就有持仓：卖出腿没有对应买入腿，已实现只算了配对得上的一部分">⚠ ${d.recon.orphan.length} 只票有窗口前持仓</span>`
          : "")
      + ` · `
      + `做T收益 <span class="${clsOf(v.totalT)}"><b>${f(v.totalT)}</b></span> · `
      + `<span title="做T净额 = 毛价差（不含费用）− 全部交易费用；不会把做T自身的费用扣两遍">`
      + `做T净额(扣全部费用) <b class="${clsOf(v.totalTNet)}">${f(v.totalTNet)}</b></span>`
      + (v.totalFees ? ` · 交易费用 <b style="color:#d29922">${fmt(v.totalFees, 0)}</b>` : "")
      + (acc ? "" : (d.total_misc ? ` · 其他收支 <span class="${clsOf(d.total_misc)}">${f(d.total_misc)}</span>` : ""))
      + (d.imported_at ? ` · 导入于 ${esc(d.imported_at)}` : "")
      + (d.saved_at ? ` · <span style="color:#3fb950">状态已保存 ${esc(d.saved_at)}</span>` : "")
      + (d.data_through
          ? `<br>已记忆到 <b>${esc(d.data_through)}</b> —— 下次请导入该日**之后**的历史成交`
            + (d.prev_data_through && d.advanced === false
                ? ` <span class="badge" style="background:#5a3a2a;color:#ffb454">本次未含新交易日（上次已到 ${esc(d.prev_data_through)}）</span>`
                : (d.advanced && d.prev_data_through
                    ? ` <span class="badge" style="background:#1e3a2a;color:#3fb950">已新增至 ${esc(d.data_through)}</span>`
                    : ""))
          : "");
  }
  // 0) 各账户汇总（含盈亏百分比）——始终展示全部账户，选中的高亮
  const accBox = document.getElementById("thAccounts");
  if (accBox) {
    const accts = d.accounts || [];
    if (!accts.length) {
      accBox.innerHTML = "";
    } else {
      const pctOf = a => (a.pnl_pct >= 0 ? "+" : "") + fmt(a.pnl_pct, 2) + "%";
      const rows = accts.map(a => {
        const on = acc && a.account === acc;
        return `<tr${on ? ' style="background:rgba(138,212,255,.08)"' : ""}>
          <td>${esc(a.account || "（未标注账户）")}</td>
          <td class="num ${clsOf(a.realized)}">${f(a.realized)}</td>
          <td class="num ${clsOf(a.unrealized || 0)}">${a.unrealized ? f(a.unrealized) : "—"}</td>
          <td class="num ${clsOf(a.broker_pnl)}" title="券商口径：各票「实持股数 ×(现价 − 券商摊薄成本)」之和 = 券商 App 账户页的「持仓盈亏」">${a.broker_pnl == null ? "—" : f(a.broker_pnl)}</td>
          <td class="num ${clsOf(a.total_pnl || 0)}"><b>${f(a.total_pnl || 0)}</b> <span class="cell-dim" style="font-size:10px">(${pctOf({pnl_pct: a.total_pct})})</span></td>
          <td class="num ${clsOf(a.t_pnl || 0)}">${a.t_pnl ? f(a.t_pnl) : "—"}</td>
          <td class="num cell-dim">${fmt(a.fees || 0, 0)}</td>
          <td class="num cell-dim">${fmt(a.buy_amt || 0, 0)}</td>
          <td class="num">${a.n_trades || 0}</td>
          <td class="num">${a.n_stocks || 0}</td>
          <td class="num cell-dim">${a.open_qty ? fmt(a.open_qty, 0) + "（成本 " + fmt(a.open_cost || 0, 0) + "）" : "—"}</td>
        </tr>`;
      }).join("");
      accBox.innerHTML = `<div class="card-title">各账户汇总（口径同券商「期间盈亏」：合计＝已实现＋浮动＋其他收支(股息/补扣)；收益率＝合计 ÷ 累计买入成本）</div>
        <table><thead><tr><th>账户</th><th class="num">已实现</th><th class="num">浮动</th>
        <th class="num" title="券商口径：实持股数 ×(现价 − 券商摊薄成本) 之和 = 券商 App 账户页的「持仓盈亏」">券商口径持仓</th>
        <th class="num">合计（收益率）</th>
        <th class="num">做T收益</th><th class="num">交易费用</th><th class="num">累计买入成本</th>
        <th class="num">笔数</th><th class="num">股票数</th><th class="num">在场股数</th>
        </tr></thead><tbody>${rows}</tbody></table>`;
    }
  }
  const stocks = v.stocks;
  // 1) 逐股盈亏条形图 —— **每个账户一张**（不再把多账户并成一张）
  //    口径同券商：柱子画「合计=已实现+浮动」，tooltip 拆开给。同花顺的「盈亏」也是这个口径。
  const bars = document.getElementById("thBars");
  if (bars) {
    const acctsAll = (d.accounts || []);
    // 单账户时 key 必须用**账户名**（原先写死 ""，而 stocks.account 是"东方" ⇒ 过滤为空，
    // 2026-12-02 owner 报「柱状图消失」）。多账户按各自 account 分组。
    const groups = acctsAll.length > 1
      ? acctsAll.map(a => ({ key: a.account || "", label: a.account || "（未标注账户）", rows: a }))
      : [{ key: (acctsAll[0] && acctsAll[0].account) || "",
           label: (acctsAll[0] && acctsAll[0].account) || "",
           rows: acctsAll[0] || {} }];
    // 已选的账户只影响下方月度/做T等图；逐股图始终**每账户一张**，天然分开
    bars.innerHTML = groups.map((g, gi) => {
      const sub = stocks.filter(x => (x.account || "") === g.key);
      if (!sub.length) return "";
      const head = g.label
        ? `<div class="card-title">${esc(g.label)} · 逐股盈亏（合计＝已实现＋浮动＋其他收支）
             <span class="cell-dim" style="font-weight:normal">已实现 ${f(g.rows.realized || 0)} · 浮动 ${f(g.rows.unrealized || 0)} · 合计 <b>${f(g.rows.total_pnl || 0)}</b> (${(g.rows.total_pct || 0).toFixed(2)}%) · 做T ${f(g.rows.t_pnl || 0)} · 在场 ${fmt(g.rows.open_qty || 0, 0)} 股</span></div>`
        : `<div class="card-title">逐股盈亏（合计＝已实现＋浮动＋其他收支）</div>`;
      const h = Math.max(240, 22 * sub.length + 40);
      return `<div class="card" style="margin-bottom:12px">${head}<div id="echThBar_${gi}" class="echart" style="height:${h}px"></div></div>`;
    }).join("");
    groups.forEach((g, gi) => echGuard(`${g.label || "逐股"} 条形图`, () => {
      const sub = stocks.filter(x => (x.account || "") === g.key);
      if (!sub.length) return;
      const asc = sub.slice().sort((a, b) => a.total_pnl - b.total_pnl);
      echRender(`echThBar_${gi}`, {
        ...ECH_BASE,
        grid: { left: 96, right: 74, top: 10, bottom: 26 },
        tooltip: { ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "shadow" },
          formatter: p => {
            const s = asc[p[0].dataIndex];
            return `<b>${esc(s.name)}</b> <span style="color:#8b949e">${esc(s.code)}</span>`
              + `<br>合计: <b style="color:${pnlColor(s.total_pnl)}">${f(s.total_pnl)}</b>`
              + `<br><span style="color:#8b949e">已实现 ${f(s.realized)}`
              + (s.open_qty ? ` · 浮动 ${f(s.unrealized)}（${fmt(s.open_qty, 0)} 股 @${fmt(s.last_price, 3)}）` : "（已清仓）")
              + `</span>`
              + (s.broker_pnl != null
                  ? `<br><span style="color:#8b949e">券商口径（实持 ${fmt(s.pos_qty, 0)} 股 @${fmt(s.pos_cost, 3)}）：</span> <b style="color:${pnlColor(s.broker_pnl)}">${f(s.broker_pnl)}</b>`
                    + (s.pos_gap ? `<span style="color:#ffb454"> ⚠ ${fmt(s.pos_gap, 0)} 股未入账</span>` : "")
                  : "")
              + (s.misc ? `<br><span style="color:#8b949e">其他收支（股息/补扣）：</span> <b style="color:${pnlColor(s.misc)}">${f(s.misc)}</b>` : "")
              + `<br>买入 ${fmt(s.buy_amt, 0)} / 卖出 ${fmt(s.sell_amt, 0)} · 费 ${fmt(s.fees, 0)}`
              + `<br>成交 ${s.n_trades} 笔 · ${esc(s.first)} ~ ${esc(s.last)}`;
          } },
        xAxis: { ...ECH_BASE.xAxis, type: "value",
          axisLabel: { color: "#8b949e", fontSize: 10, formatter: x => (x >= 0 ? "+" : "") + fmt(x, 0) } },
        yAxis: { ...ECH_BASE.yAxis, type: "category", data: asc.map(s => s.name || s.code),
          axisLabel: { color: "#8b949e", fontSize: 10 } },
        series: [{ type: "bar", data: asc.map(s => ({ value: s.total_pnl,
            itemStyle: { color: pnlColor(s.total_pnl) } })),
          label: { show: true, position: "right", color: "#8b949e", fontSize: 10,
            formatter: p => (p.value >= 0 ? "+" : "") + fmt(p.value, 0) } }],
      });
    }));
  }

  // 2) 累计已实现时间曲线
  const cum = v.cum;
  if (cum.length >= 2) {
    echRender("echThCum", {
      ...ECH_BASE,
      tooltip: { ...ECH_BASE.tooltip, trigger: "axis",
        formatter: p => {
          const r = cum[p[0].dataIndex];
          return `<b>${r.date}</b><br>累计已实现: `
            + `<b style="color:${pnlColor(r.cum_realized)}">${f(r.cum_realized)}</b>`
            + (r.live ? '<br><span style="color:#3fb950">盘中实时：浮动按最新价</span>'
                      : (r.today_est ? '<br><span style="color:#8b949e">今日点：当天无成交记录，仅为占位</span>' : ""));
        } },
      xAxis: { ...ECH_BASE.xAxis, type: "category", data: cum.map(x => x.date.slice(5)) },
      yAxis: { ...ECH_BASE.yAxis, axisLabel: { color: "#8b949e", fontSize: 10,
        formatter: v => (v >= 0 ? "+" : "") + fmt(v, 0) } },
      series: [{ type: "line", smooth: true, symbolSize: 4, data: cum.map(x => x.cum_realized),
        lineStyle: { color: "#8ad4ff", width: 2 }, itemStyle: { color: "#8ad4ff" },
        areaStyle: { color: "rgba(138,212,255,.12)" },
        markLine: { silent: true, symbol: "none",
          lineStyle: { color: "#8b949e", type: "dashed" }, data: [{ yAxis: 0 }] } }],
    });
  } else echClear("echThCum");

  // 2b) 累计收益趋势 —— 全部账户合计（选了单账户就画那个账户）
  //
  // 【两条线分别是什么】（2026-10-14 owner 问「黄线代表什么」—— 它此前**没有图例**，见下）
  //   · 蓝实线 `累计收益率(左·%)` —— 左轴。口径：累计已实现 ÷ **累计买入成本**（与账户汇总同源）。
  //   · 黄虚线 `累计总盈亏(右·元)` —— 右轴。口径：**含浮动**的累计总盈亏（元）= 已实现 + 持仓浮盈浮亏。
  //   两条都不是同一条线的两种刻度：蓝线是"相对投入成本的比例"，黄线是"绝对金额且含未实现部分"。
  //   所以会出现"蓝线接近 0 而黄线大幅为负"—— 那是浮亏（卖出前不体现在已实现里）。
  //
  // ⚠️ **历史 bug（已于 2026-10-14 修）**：`legend.data` 里写的是 `"累计总盈亏(右)"`，
  //    而下面 series 的 `name` 是 `"累计盈亏(右)"` —— **两个字符串不同** ⇒ ECharts 按 name 匹配，
  //    匹配不到就**整条从图例里去掉**（且不报错）⇒ 图上只有一条线有图例，黄线成了"无名线"。
  //    修法：两者统一成 `"累计总盈亏(右·元)"`。**改 series.name 时必须同步改 legend.data**（反之亦然），
  //    否则会再次静默丢图例 —— 这类"名字对不上就消失"的细节，`node --check` 查不出来。
  echGuard("累计收益趋势", () => {
    const curve = (acc ? v.cum : (d.cum_all || [])).filter(x => x.cum_total != null);
    const cpTotal = document.getElementById("thCumPctTotal");
    if (cpTotal) {
      const last = curve[curve.length - 1];
      const scope = acc ? "账户 " + esc(acc) : "全部账户合计（" + accs.length + "）";
      cpTotal.textContent = last
        ? `${scope} · 截至 ${esc(last.date)} · 末值 ${((last.pct_total ?? last.pct) >= 0 ? "+" : "") + fmt(last.pct_total ?? last.pct, 2)}%`
          + `（总盈亏 ${f(last.cum_total)} / 累计买入 ${fmt(last.cum_buy || 0, 0)}）`
        : "";
    }
    if (curve.length >= 2) {
      // 2026-11-17 owner：「累计收益趋势不容易看出来每个月的变化」⇒ 三件套：
      //   ① 每月起点画灰色竖虚线 + 月份标签（markLine 垂直线）；
      //   ② 右轴叠加「当月盈亏」半透明柱（每月首日 = 当天累计 − 上月末累计）；
      //   ③ tooltip 增加「当月变动」一行。
      // ⚠️ legend.data 与 series[].name 必须逐字相同（ECharts 按 name 匹配，对不上就静默丢图例）。
      const tot = x => (x.cum_total ?? x.cum_realized);
      const monthFirst = [];               // [{ i, label }] 每月第一个点的下标与“N月”标签
      const monthDelta = new Array(curve.length).fill(null);   // 当月盈亏（仅每月首日有值）
      curve.forEach((x, i) => {
        const m = String(x.date || "").slice(0, 7);
        const isFirst = i === 0 || String(curve[i - 1].date || "").slice(0, 7) !== m;
        if (!isFirst) return;
        monthFirst.push({ i, label: Number(m.slice(5)) + "月" });
        const base = i === 0 ? 0 : tot(curve[i - 1]);
        monthDelta[i] = Math.round((tot(x) - base) * 100) / 100;
      });
      echRender("echThCumPct", {
        ...ECH_BASE,
        grid: { left: 56, right: 62, top: 34, bottom: 34 },
        // ⚠️ legend.data 与 series[].name 必须**逐字相同**（ECharts 按 name 匹配；
        //    对不上就静默丢掉该图例项，本图 2026-10-14 前就是这样丢了黄线的图例）。改一处必改另一处。
        legend: { data: ["累计收益率(左·%)", "累计总盈亏(右·元)", "当月盈亏(右·元)"],
                  textStyle: { color: "#8b949e", fontSize: 11 }, top: 0 },
        tooltip: { ...ECH_BASE.tooltip, trigger: "axis", formatter: p => {
          const r = curve[p[0].dataIndex];
          const d = monthDelta[p[0].dataIndex];
          return `<b>${r.date}</b><br>累计收益: <b style="color:${pnlColor(r.pct_total ?? r.pct)}">`
            + `${((r.pct_total ?? r.pct) >= 0 ? "+" : "") + fmt(r.pct_total ?? r.pct, 2)}%</b>`
            + `<br>累计总盈亏: <b style="color:${pnlColor(r.cum_total)}">${f(r.cum_total)}</b>`
            + (d == null ? "" : `<br>当月变动: <b style="color:${pnlColor(d)}">${f(d)}</b>`)
            + `<br><span style="color:#8b949e">已实现 ${f(r.cum_realized)} · 累计买入 ${fmt(r.cum_buy || 0, 0)}</span>`
            + (r.live ? '<br><span style="color:#3fb950">盘中实时：浮动按最新价</span>'
                      : (r.today_est ? '<br><span style="color:#8b949e">无成交补点：浮动按该日已完成收盘价估算</span>' : ""));
        } },
        // 2026-11-05 owner：「累计收益趋势没有更新11月月份的坐标」——数据里最后一点是
        // 收盘后补的「今天」（11-05），但 category 轴默认**不强制标注末端**，自动抽稀后
        // 最后一个刻度停在 10-28，看着像没进 11 月 ⇒ showMaxLabel 钉住最后一天（首日同理）。
        xAxis: { ...ECH_BASE.xAxis, type: "category",
                 data: curve.map(x => x.date.slice(5)),
                 axisLabel: { ...(ECH_BASE.xAxis.axisLabel || {}),
                              showMinLabel: true, showMaxLabel: true } },
        yAxis: [
          { ...ECH_BASE.yAxis, name: "%", nameTextStyle: { color: "#8b949e", fontSize: 10 },
            axisLabel: { color: "#8b949e", fontSize: 10, formatter: v => (v >= 0 ? "+" : "") + fmt(v, 2) + "%" } },
          { ...ECH_BASE.yAxis, name: "元", nameTextStyle: { color: "#8b949e", fontSize: 10 },
            splitLine: { show: false },
            axisLabel: { color: "#8b949e", fontSize: 10, formatter: v => (v >= 0 ? "+" : "") + fmt(v, 0) } },
        ],
        series: [
          { name: "累计收益率(左·%)", type: "line", yAxisIndex: 0, smooth: true, symbolSize: 3,
            data: curve.map(x => x.pct_total ?? x.pct), lineStyle: { color: "#8ad4ff", width: 2 }, itemStyle: { color: "#8ad4ff" },
            markLine: { silent: true, symbol: "none", lineStyle: { color: "#8b949e", type: "dashed" },
              data: [{ yAxis: 0 }] } },
          // 黄色虚线 = 右轴(元)的**累计总盈亏（含浮动）**。颜色 #d29922（琥珀）刻意与蓝线拉
          // 开色相：蓝=比例、黄=金额，两个口径别混读（详见上方注释块与「历史 bug」）。
          // 2026-12-09 owner：「收益为正的部分用红色面积图显示，负的维持不变」——
          // 拆成两条**同名** series（ECharts 按 name 合并图例，仍是「累计总盈亏(右·元)」一项）：
          // 正段（>0）红色面积、负段（<0）维持原来的黄色面积。
          { name: "累计总盈亏(右·元)", type: "line", yAxisIndex: 1, smooth: true, symbol: "none",
            data: curve.map(x => { const v = x.cum_total ?? x.cum_realized; return v > 0 ? v : null; }),
            lineStyle: { color: "#f85149", width: 1 }, itemStyle: { color: "#f85149" },
            areaStyle: { origin: 0, color: "rgba(248,81,73,.22)" },
            // ① 每月起点竖虚线 + 「N月」标签（2026-11-17：月度可读性）。首月不画（贴着 Y 轴没意义）。
            markLine: { silent: true, symbol: "none",
              lineStyle: { color: "rgba(139,148,158,.35)", type: "dashed", width: 1 },
              label: { show: true, position: "insideEndTop", color: "#8b949e", fontSize: 9,
                       formatter: p => p.name },
              data: monthFirst.slice(1).map(mf => ({ xAxis: mf.i, name: mf.label })) } },
          { name: "累计总盈亏(右·元)", type: "line", yAxisIndex: 1, smooth: true, symbol: "none",
            data: curve.map(x => { const v = x.cum_total ?? x.cum_realized; return v < 0 ? v : null; }),
            lineStyle: { color: "rgba(210,153,34,.8)", width: 1, type: "dashed" },
            itemStyle: { color: "#d29922" },
            areaStyle: { origin: 0, opacity: 1,
              color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                { offset: 0, color: "rgba(210,153,34,.30)" },
                { offset: 1, color: "rgba(210,153,34,.02)" },
              ]) } },
          // ② 当月盈亏柱：只在每月第一个交易日有值（其余 null 自动跳空），红赚绿亏、半透明别抢主线。
          { name: "当月盈亏(右·元)", type: "bar", yAxisIndex: 1, barMaxWidth: 10,
            data: curve.map((x, i) => monthDelta[i] == null ? null
              : { value: monthDelta[i], itemStyle: { color: pnlColor(monthDelta[i]), opacity: 0.45 } }),
            tooltip: { show: false } },
        ],
      });
    } else echClear("echThCumPct");
  });

  // 3) 月度盈亏 —— **含浮动**（总盈亏＝Σ发生金额＋月末持仓市值变动）
  //    只看已实现会漏掉浮亏：实测 2026-09 已实现 +3,933，含浮动是 −17,709。
  const mon = v.monthly;
  const tmon = v.tMonthly;      // ⚠️ 必须在下面各图之前声明：const 有 TDZ，
                                // 声明前引用会抛 ReferenceError 并把后面几张图整段吃掉
  echGuard("月度盈亏", () => {
    if (mon.length) {
      echRender("echThMonth", {
        ...ECH_BASE,
        grid: { left: 62, right: 20, top: 34, bottom: 40 },
        legend: { data: ["总盈亏(含浮动)", "已实现"], textStyle: { color: "#8b949e", fontSize: 11 }, top: 0 },
        tooltip: { ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "shadow" },
          formatter: p => { const m = mon[p[0].dataIndex];
            return `<b>${m.month}</b><br>总盈亏: <b style="color:${pnlColor(m.total_pnl || 0)}">${f(m.total_pnl || 0)}</b>`
              + `<br>已实现: <span style="color:${pnlColor(m.realized)}">${f(m.realized)}</span>`
              + `<br><span style="color:#8b949e">费用 ${fmt(m.fees || 0, 0)} · 成交 ${m.n_trades} 笔</span>`; } },
        xAxis: { ...ECH_BASE.xAxis, type: "category", data: mon.map(m => m.month),
          axisLabel: { color: "#8b949e", fontSize: 9, rotate: 45 } },
        yAxis: { ...ECH_BASE.yAxis, axisLabel: { color: "#8b949e", fontSize: 10,
          formatter: v => (v >= 0 ? "+" : "") + fmt(v, 0) } },
        series: [
          { name: "总盈亏(含浮动)", type: "bar", barGap: "-20%",
            data: mon.map(m => ({ value: m.total_pnl || 0,
              itemStyle: { color: pnlColor(m.total_pnl || 0) } })),
            markLine: { silent: true, symbol: "none", lineStyle: { color: "#8b949e", type: "dashed" },
              data: [{ yAxis: 0 }] } },
          { name: "已实现", type: "bar",
            data: mon.map(m => ({ value: m.realized,
              itemStyle: { color: pnlColor(m.realized), opacity: 0.45 } })) },
        ],
      });
    } else echClear("echThMonth");
  });

  echGuard("月度做T净收益", () => {
    // 3b) 月度做T**净额** = 毛价差 − 当月全部交易费用（后端已算好 net；旧数据没有则本地兜底）
    const tnetTitle = document.getElementById("echThTNetTotal");
    const tnetRows = tmon.map(m => ({
      month: m.month,
      net: (m.net != null ? m.net : ((m.gross != null ? m.gross : (m.realized || 0)) - (m.fees || 0))),
      t: (m.gross != null ? m.gross : (m.realized || 0)),
      realized: m.realized || 0,
      f: m.fees || 0, n: m.n_pairs || 0,
    }));
    if (tnetTitle) {
      const total = tnetRows.reduce((a, x) => a + x.net, 0);
      tnetTitle.textContent = tnetRows.length
        ? `合计 ${(total >= 0 ? "+" : "") + fmt(total, 0)} 元` + (total < 0 ? "（做T抵不过手续费）" : "")
        : "";
    }
    if (tnetRows.length) {
      echRender("echThTNet", {
        ...ECH_BASE,
        tooltip: { ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "shadow" },
          formatter: p => { const x = tnetRows[p[0].dataIndex];
            return `<b>${x.month}</b><br>做T净额: <b style="color:${pnlColor(x.net)}">${f(x.net)}</b>`
              + `<br><span style="color:#8b949e">毛价差 ${f(x.t)} − 全部费用 ${fmt(x.f, 0)}；`
              + `扣本笔费后 ${f(x.realized)}</span>`
              + `<br>做T日 ${x.n} 个`; } },
        xAxis: { ...ECH_BASE.xAxis, type: "category", data: tnetRows.map(m => m.month),
          axisLabel: { color: "#8b949e", fontSize: 9, rotate: 45 } },
        yAxis: { ...ECH_BASE.yAxis, axisLabel: { color: "#8b949e", fontSize: 10,
          formatter: v => (v >= 0 ? "+" : "") + fmt(v, 0) } },
        series: [{ type: "bar", data: tnetRows.map(m => ({ value: m.net,
          itemStyle: { color: pnlColor(m.net) } })),
          label: { show: true, position: "top", color: "#8b949e", fontSize: 9,
            formatter: p => p.value ? fmt(p.value, 0) : "" },
          markLine: { silent: true, symbol: "none", lineStyle: { color: "#8b949e", type: "dashed" },
            data: [{ yAxis: 0 }] } }],
      });
      const inst = echInstances["echThTNet"];
      if (inst) {
        inst.off("click");
        inst.on("click", p => {
          const m = tnetRows[p.dataIndex];
          if (m) showMonthTStocks(m.month);
        });
      }
    } else echClear("echThTNet");
  });

  echGuard("月度交易费用", () => {
    // 4) 月度交易费用柱状图（印花税+佣金+过户费+结算费，全月全部成交口径）
    const feeTitle = document.getElementById("echThFeeTotal");
    const bd = d.fee_breakdown || {};
    if (feeTitle) {
      feeTitle.textContent = v.totalFees
        ? `累计 ${fmt(v.totalFees, 0)} 元（印花税 ${fmt(bd.stamp || 0, 0)} / 佣金 ${fmt(bd.commission || 0, 0)} / 过户费 ${fmt(bd.transfer || 0, 0)}）`
        : "";
    }
    if (mon.length && v.totalFees) {
      echRender("echThFee", {
        ...ECH_BASE,
        tooltip: { ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "shadow" },
          formatter: p => { const m = mon[p[0].dataIndex];
            const per = m.n_trades ? (m.fees / m.n_trades) : 0;
            return `<b>${m.month}</b><br>交易费用: <b style="color:#d29922">${fmt(m.fees || 0, 0)}</b> 元`
              + `<br>成交 ${m.n_trades} 笔 · 单笔均 ${fmt(per, 2)} 元`; } },
        xAxis: { ...ECH_BASE.xAxis, type: "category", data: mon.map(m => m.month),
          axisLabel: { color: "#8b949e", fontSize: 9, rotate: 45 } },
        yAxis: { ...ECH_BASE.yAxis, axisLabel: { color: "#8b949e", fontSize: 10,
          formatter: v => fmt(v, 0) } },
        series: [{ type: "bar", data: mon.map(m => ({ value: m.fees || 0,
          itemStyle: { color: "#d29922" } })),
          label: { show: true, position: "top", color: "#8b949e", fontSize: 9,
            formatter: p => p.value ? fmt(p.value, 0) : "" } }],
      });
    } else echClear("echThFee");
  });

  echGuard("月度做T收益", () => {
    // 5) 月度做T收益柱状图（同账户同票同日买卖配对，扣费净价差）
    const tTitle = document.getElementById("echThTTotal");
    if (tTitle) {
      const nPair = tmon.reduce((a, m) => a + (m.n_pairs || 0), 0);
      tTitle.textContent = tmon.length
        ? `累计 ${(v.totalT >= 0 ? "+" : "") + fmt(v.totalT, 0)} 元 / ${nPair} 个做T日`
        : "（无同日买卖配对，不计做T）";
    }
    if (tmon.length) {
      echRender("echThT", {
        ...ECH_BASE,
        tooltip: { ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "shadow" },
          formatter: p => { const m = tmon[p[0].dataIndex];
            return `<b>${m.month}</b><br>做T收益: <b style="color:${pnlColor(m.realized)}">${f(m.realized)}</b>`
              + `<br>做T日 ${m.n_pairs} 个`; } },
        xAxis: { ...ECH_BASE.xAxis, type: "category", data: tmon.map(m => m.month),
          axisLabel: { color: "#8b949e", fontSize: 9, rotate: 45 } },
        yAxis: { ...ECH_BASE.yAxis, axisLabel: { color: "#8b949e", fontSize: 10,
          formatter: x => (x >= 0 ? "+" : "") + fmt(x, 0) } },
        series: [{ type: "bar", data: tmon.map(m => ({ value: m.realized,
          itemStyle: { color: pnlColor(m.realized) } })),
          markLine: { silent: true, symbol: "none",
            lineStyle: { color: "#8b949e", type: "dashed" }, data: [{ yAxis: 0 }] } }],
      });
      // 2026-12-02 owner：点某月柱子 → 该月逐股做T盈亏
      const inst = echInstances["echThT"];
      if (inst) {
        inst.off("click");
        inst.on("click", p => {
          const m = tmon[p.dataIndex];
          if (m) showMonthTStocks(m.month);
        });
      }
      if (tTitle) tTitle.title = "点击柱子查看该月逐股做T盈亏";
    } else echClear("echThT");
  });

  // 明细表（按已实现排序，含仍持仓）
  if (!body) return;
  const tMap = {};
  v.tByStock.forEach(t => { tMap[`${t.account || ""}|${t.code}`] = t; });
  // 2026-11-17 owner：「逐股盈亏需要使用柱状图进行显示」——表格「合计」列内嵌数据条
  //（长度 = |合计盈亏| ÷ 全表最大|合计盈亏|，红赚绿绿亏同 pnlColor；上方 echThBar_* 仍是整图柱状）。
  const maxAbsPnl = Math.max(1e-9, ...stocks.map(s => Math.abs(s.total_pnl || 0)));
  const pnlBar = v => {
    const w = Math.min(100, Math.abs(v || 0) / maxAbsPnl * 100);
    return `<div class="h-bar-track" style="margin-top:2px;min-width:90px"><div class="h-bar-fill" `
      + `style="width:${w.toFixed(1)}%;background:${pnlColor(v)}"></div></div>`;
  };
  const _turnStocks = stocks.filter(s => _thTurn2mInfo(s));
  const rows = stocks.map(s => {
    const t = tMap[`${s.account || ""}|${s.code}`];
    const _tpInfo = _thTurn2mInfo(s);
    // 回本需涨（2026-12-16 owner 更正：回本指**历史总亏损**「合计」回零，不是当前持仓段）：
    // 以当前持仓规模（实持股数 × 现价 = 市值）涨多少才能补回历史累计亏损
    //   = 历史总亏损 ÷ 当前持仓市值 × 100% = (−合计) ÷ (现价 × 股数) × 100%。
    // 仅「合计」<0 且当前仍有持仓（可算规模）时显示；盈利/清仓显示 "—"。
    const _totPnl = Number(s.total_pnl);
    const _hq = Number(s.pos_qty) > 0 ? Number(s.pos_qty) : (Number(s.open_qty) || 0);
    const _px = Number(s.last_price) || 0;
    const _lossTot = (!isNaN(_totPnl) && _totPnl < 0) ? -_totPnl : null;
    const _beMv = _hq * _px;
    const _beNeed = (_lossTot != null && _hq > 0 && _px > 0 && _beMv > 0)
      ? _lossTot / _beMv * 100 : null;
    const _bePerShare = _beNeed == null ? 0 : _lossTot / _hq;
    const _beTarget = _beNeed == null ? 0 : _px + _bePerShare;
    const _beTitle = _beNeed == null
      ? "按当前持仓规模回本需上涨 = 历史累计总亏损（合计）÷ 当前持仓市值 × 100%；仅「合计」为负且有当前持仓的股票显示"
      : `回本指历史总亏损「合计」回零：当前历史总亏损 ${fmt(_lossTot, 0)} 元；按当前持仓 ${fmt(_hq, 0)} 股 × 现价 ${fmt(_px, 3)} = 市值 ${fmt(_beMv, 0)} 元，需每股涨 ${fmt(_bePerShare, 3)} 元（目标价 ${fmt(_beTarget, 3)}，约 ${fmt(_beNeed, 2)}%）`;
    return `<tr style="cursor:pointer${_tpInfo ? ';background:rgba(210,153,34,.10);box-shadow:inset 3px 0 0 #d29922' : ''}" title="点击查看该股每月盈亏（柱状图）"
        data-stock-month="1" data-code="${esc(s.code)}" data-acc="${esc(s.account || "")}"${_tpInfo ? ' data-turn2m="1"' : ""}>
      <td><button class="mini-btn" style="font-size:10px;padding:0 5px;margin-right:4px"
            data-stock-month="1" data-code="${esc(s.code)}" data-acc="${esc(s.account || "")}"
            title="查看该股每月盈亏柱状图">📊月度</button>${esc(s.name)} <span class="mono cell-dim">${esc(s.code)}</span>${s.account ? ` <span class="cell-dim" style="font-size:10px">${esc(s.account)}</span>` : ""}${_tpInfo ? ` <span class="badge" data-turn2m="1" style="background:#4a3a0a;color:#ffd666;border:1px solid #d29922;font-weight:700" title="${esc(_tpInfo.title)}">🌟 近两月由亏转盈</span>` : ""}</td>
      <td class="num ${clsOf(s.realized)}">${f(s.realized)}</td>
      <td class="num ${clsOf(s.unrealized || 0)}">${s.unrealized ? f(s.unrealized) : "—"}</td>
      <td class="num ${clsOf(s.total_pnl || 0)}" style="min-width:130px"><b>${f(s.total_pnl || 0)}</b>${pnlBar(s.total_pnl)}</td>
      <td class="num ${clsOf(s.broker_pnl)}" title="券商口径 = 实持股数 ×(现价 − 券商摊薄成本)，等于券商 App 的「参考盈亏」，只算当前持仓段（清仓后再买会重置）。台账「合计」是全历史，两者之差 = 上一段持仓清仓时已落袋的盈亏。">${s.broker_pnl == null ? "—" : f(s.broker_pnl)}${s.pos_gap ? `<br><span class="cell-dim" style="font-size:10px">差额 ${fmt(s.pos_gap, 0)} 股未入账</span>` : ""}</td>
      <td class="num" title="${esc(_beTitle)}">${_beNeed == null ? "—" : `<span style="color:#d29922"><b>+${fmt(_beNeed, 2)}%</b></span>`}</td>
      <td class="num ${clsOf(s.mtd_reduction)}">${s.mtd_reduction == null ? "—" : f(s.mtd_reduction)}</td>
      <td class="num ${t ? clsOf(t.pnl) : ""}">${t ? f(t.pnl) : "—"}</td>
      <td class="num cell-dim">${t ? t.n_pairs : "—"}</td>
      <td class="num">${s.pnl_pct >= 0 ? "+" : ""}${fmt(s.pnl_pct, 2)}%</td>
      <td class="num cell-dim">${fmt(s.buy_amt, 0)}</td>
      <td class="num cell-dim">${fmt(s.sell_amt, 0)}</td>
      <td class="num cell-dim">${fmt(s.fees, 0)}</td>
      <td class="num">${s.n_trades}</td>
      <td class="num">${s.open_qty ? fmt(s.open_qty, 0) : "—"}${s.pos_gap ? ` <span class="badge" style="background:#5a3a2a;color:#ffb454;font-size:10px" title="券商实持 ${fmt(s.pos_qty, 0)} 股；台账 ${fmt(s.open_qty, 0)} 股；差额来自尚未导入的成交（通常是当日买入）">实持${fmt(s.pos_qty, 0)}</span>` : ""}</td>
      <td class="mono cell-dim" style="font-size:11px">${esc(s.first)} ~ ${esc(s.last)}</td>
    </tr>`;
  }).join("");
  body.innerHTML = `<div class="card-title">逐股明细（已实现降序，共 ${stocks.length} 只）`
    + (_turnStocks.length
        ? ` · <span style="color:#ffd666" title="判定：当前合计盈亏 ≥ 0，且两个月前或上月末的合计盈亏 < 0（实时价刷新后仍成立）">🌟 近两个月由亏转盈 ${_turnStocks.length} 只：${_turnStocks.map(x => esc(x.name || x.code)).join("、")}</span>`
        : "")
    + `</div>
    <table><thead><tr><th>股票</th><th class="num">已实现</th><th class="num">浮动</th>
    <th class="num" title="下方条长 = 盈亏幅度（相对全表最大|合计|）">合计</th><th class="num" title="券商口径：实持股数 ×(现价 − 券商摊薄成本) = 券商 App 的「参考盈亏」，只算当前持仓段（清仓后再买会重置）。台账「合计」是全历史，两者之差 = 上一段持仓清仓时已落袋的盈亏。">券商口径<br><span style="font-size:9px;opacity:.6">当前持仓段</span></th><th class="num" title="按当前持仓规模（现持股市值）回本需上涨 = 历史累计总亏损（合计） ÷ (现价 × 股数) × 100%；仅「合计」为负且有当前持仓的股票显示，盈利/清仓显示 —">回本需涨<br><span style="font-size:9px;opacity:.6">按历史总亏损</span></th><th class="num" title="本月减亏额度 = 当前合计盈亏 − 上月末最后一个交易日的合计盈亏（已实现+浮动，同「合计」口径）。正=本月减亏/改善，负=本月增亏/恶化">本月减亏<br><span style="font-size:9px;opacity:.6">较上月末</span></th><th class="num">做T收益</th>
    <th class="num">做T日</th><th class="num">收益率</th>
    <th class="num">买入额</th><th class="num">卖出额</th><th class="num">费用</th>
    <th class="num">笔数</th><th class="num">仍持有</th><th>区间</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
}

/* 月度做T收益 → 该月逐股做T盈亏（2026-12-02 owner：点柱子看具体股票）。
   数据 = 台账 `t_month_stocks`（同账户同票同日买卖配对，pnl 已扣本笔费用；pnl_gross 为毛价差）。 */
let _monthTOverlay = null;
function closeMonthTStocks() {
  if (_monthTOverlay) {
    try { _monthTOverlay.remove(); } catch (e) { }
    _monthTOverlay = null;
  }
}
function showMonthTStocks(month) {
  const f = (x) => (x >= 0 ? "+" : "") + fmt(x, 0);   // 同上：f 不是全局
  const d = state.tradeHistory || {};
  const sel = document.getElementById("thAccount");
  const acc = sel && sel.style.display !== "none" ? (sel.value || "") : "";
  const rows = (d.t_month_stocks || []).filter(x => String(x.month) === String(month)
    && (!acc || String(x.account || "") === String(acc)))
    .slice().sort((a, b) => (b.pnl || 0) - (a.pnl || 0));
  closeMonthTStocks();
  const ov = document.createElement("div");
  ov.style.cssText = "position:fixed;inset:0;z-index:9700;background:rgba(0,0,0,.55);"
    + "display:flex;align-items:center;justify-content:center";
  const tot = rows.reduce((a, x) => a + (x.pnl || 0), 0);
  const gross = rows.reduce((a, x) => a + (x.pnl_gross || 0), 0);
  const bodyHtml = rows.length
    ? `<style>
        #monthTTable { width:100%; color:#e6edf3; }
        #monthTTable th { color:#8b949e; font-weight:600; text-align:left;
                          border-bottom:1px solid #30363d; padding:6px 8px;
                          position:sticky; top:0; z-index:5; background:#161b22; }
        #monthTTable td { color:#e6edf3; border-bottom:1px solid rgba(48,54,61,.6);
                          padding:6px 8px; }
        #monthTTable td.num, #monthTTable th.num { text-align:right;
                                                   font-variant-numeric:tabular-nums; }
        #monthTTable .cell-dim { color:#8b949e; }
        #monthTTable td.up { color:#f85149; }
        #monthTTable td.down { color:#3fb950; }
      </style><table id="monthTTable"><thead><tr><th>股票</th><th class="num">做T收益<br><span style="font-size:9px;opacity:.6">扣本笔费用</span></th>
        <th class="num">毛价差</th><th class="num">做T日</th><th class="num">配对股数</th></tr></thead><tbody>`
      + rows.map(x => `<tr>
          <td>${esc(x.name || x.code)} <span class="mono cell-dim">${esc(x.code)}</span></td>
          <td class="num ${clsOf(x.pnl)}">${f(x.pnl)}</td>
          <td class="num ${clsOf(x.pnl_gross)}">${f(x.pnl_gross)}</td>
          <td class="num">${x.n_pairs}</td>
          <td class="num">${fmt(x.qty, 0)}</td></tr>`).join("")
      + `</tbody></table>`
    : '<div class="empty">该月没有做T配对记录（或旧台账缺按月明细，请重新导入交割单）</div>';
  ov.innerHTML = `<div style="width:min(680px,92vw);max-height:80vh;overflow:auto;background:#0d1117;color:#e6edf3;border:1px solid #30363d;border-radius:10px;padding:14px 16px;box-shadow:0 10px 40px rgba(0,0,0,.5)">
      <div style="display:flex;align-items:baseline;gap:8px;margin-bottom:8px">
        <b>${esc(month)} · 逐股做T盈亏</b>
        <span class="cell-dim" style="font-size:11px">${acc ? `账户 ${esc(acc)} · ` : ""}共 ${rows.length} 只</span>
        <button class="mini-btn" style="margin-left:auto" onclick="closeMonthTStocks()">关闭</button>
      </div>
      ${bodyHtml}
      <div class="cell-dim" style="font-size:11px;margin-top:8px">
        合计做T收益 <b class="${clsOf(tot)}">${f(tot)}</b> · 毛价差 <b class="${clsOf(gross)}">${f(gross)}</b>
        · 毛价差 − 全部费用 = 做T净额（见下方月度做T净收益图）
      </div>
    </div>`;
  document.body.appendChild(ov);
  _monthTOverlay = ov;
  ov.addEventListener("click", e => { if (e.target === ov) closeMonthTStocks(); });
}

/* 逐股明细 → 月度已实现盈亏柱状图（2026-12-02 owner）。
   口径与「月度盈亏」账户图一致：只统计卖出腿（matched × 卖出净价与移动加权成本之差），
   买入腿不产生已实现；无卖出的月份不画柱。 */
let _stockMonthOverlay = null;
function closeStockMonthly() {
  try { echClear("stockMonthChart"); } catch (e) { }
  if (_stockMonthOverlay) {
    try { _stockMonthOverlay.remove(); } catch (e) { }
    _stockMonthOverlay = null;
  }
}
function showStockMonthly(code, account) {
  try {
    _showStockMonthly(code, account);
  } catch (e) {
    console.error("[逐股月度] 渲染失败：", e);
  }
}
function _showStockMonthly(code, account) {
  // ⚠️ `f` 只在 renderTradeHistory 内部定义，不是全局函数；这里必须自带一份，
  // 否则构造弹窗 HTML 时抛 ReferenceError，表现就是"点了没反应"（2026-12-02 实测）。
  const f = (x) => (x >= 0 ? "+" : "") + fmt(x, 0);
  const d = state.tradeHistory || {};
  // 兜底：面板尚未挂上数据（例如刚导入/异步渲染）⇒ 重新拉一次再点
  if (!(d.stocks || []).length) {
    try { statusEl("逐股月度：正在加载台账…", ""); } catch (e) { }
    apiCall("load_trade_history").then(x => {
      state.tradeHistory = x || {};
      _showStockMonthly(code, account);
    }).catch(() => { });
    return;
  }
  const s = (d.stocks || []).find(x => String(x.code) === String(code)
    && String(x.account || "") === String(account || ""));
  if (!s) {
    console.warn("[逐股月度] 台账里找不到该股：", code, account);
    try { statusEl(`逐股月度：台账里找不到 ${code}`, "err"); } catch (e) { }
    return;
  }
  closeStockMonthly();
  const ov = document.createElement("div");
  ov.style.cssText = "position:fixed;inset:0;z-index:9700;background:rgba(0,0,0,.55);"
    + "display:flex;align-items:center;justify-content:center";
  ov.innerHTML = `<div style="width:min(760px,92vw);background:#0d1117;color:#e6edf3;border:1px solid #30363d;border-radius:10px;padding:14px 16px;box-shadow:0 10px 40px rgba(0,0,0,.5)">
      <div style="display:flex;align-items:baseline;gap:8px;margin-bottom:6px">
        <b>${esc(s.name || code)}</b><span class="mono cell-dim">${esc(code)}</span>
        <span class="cell-dim" style="font-size:11px">· 月度盈亏（合计 = 当月已实现 + 月末浮动变动）</span>
        <button class="mini-btn" style="margin-left:auto" onclick="closeStockMonthly()">关闭</button>
      </div>
      <div id="stockMonthChart" class="echart" style="height:320px"></div>
      <div class="cell-dim" style="font-size:11px;margin-top:6px">
        合计已实现 ${f(s.realized)} · 买入 ${fmt(s.buy_amt, 0)} / 卖出 ${fmt(s.sell_amt, 0)} · 成交 ${s.n_trades} 笔
        ${s.open_qty ? ` · 仍持有 ${fmt(s.open_qty, 0)} 股（浮动 ${f(s.unrealized || 0)}）` : " · 已清仓"}
      </div>
    </div>`;
  document.body.appendChild(ov);
  _stockMonthOverlay = ov;
  ov.addEventListener("click", e => { if (e.target === ov) closeStockMonthly(); });
  const draw = (rows, detailed) => {
    const el = document.getElementById("stockMonthChart");
    if (!_stockMonthOverlay || !el) return;          // 弹窗已关
    if (!rows.length) {
      el.innerHTML = '<div class="empty">该股没有成交记录，无月度柱</div>';
      return;
    }
    const val = m => (m.total != null ? m.total : m.realized);
    echRender("stockMonthChart", {
      ...ECH_BASE,
      tooltip: { ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "shadow" },
        formatter: p => {
          const m = rows[p[0].dataIndex];
          const v = val(m);
          return `<b>${esc(m.month)}</b><br>合计: <b style="color:${pnlColor(v)}">${f(v)}</b>`
            + (detailed
              ? `<br><span style="color:#8b949e">已实现 ${f(m.realized)} · 月末浮动 ${f(m.unrealized || 0)}</span>`
              : `<br><span style="color:#8b949e">仅已实现（旧台账口径）</span>`);
        } },
      xAxis: { ...ECH_BASE.xAxis, type: "category", data: rows.map(m => m.month),
        axisLabel: { color: "#8b949e", fontSize: 9, rotate: 45 } },
      yAxis: { ...ECH_BASE.yAxis, axisLabel: { color: "#8b949e", fontSize: 10,
        formatter: v => (v >= 0 ? "+" : "") + fmt(v, 0) } },
      series: [{ type: "bar", data: rows.map(m => ({ value: val(m),
        itemStyle: { color: pnlColor(val(m)) } })),
        label: { show: true, position: "top", color: "#8b949e", fontSize: 9,
          formatter: p => p.value ? fmt(p.value, 0) : "" },
        markLine: { silent: true, symbol: "none",
          lineStyle: { color: "#8b949e", type: "dashed" }, data: [{ yAxis: 0 }] } }],
    });
  };
  const el = document.getElementById("stockMonthChart");
  if (el) el.innerHTML = '<div class="empty">计算月度盈亏…</div>';
  apiCall("load_stock_monthly", code, account).then(res => {
    if (res && res.available && (res.months || []).length) {
      draw(res.months, true);
    } else {
      draw((s.monthly || []).map(m => ({ ...m, total: m.realized })), false);
    }
  }).catch(() => {
    draw((s.monthly || []).map(m => ({ ...m, total: m.realized })), false);
  });
}

// 事件委托：不依赖内联 onclick（WebView2 下曾出现内联处理器不触发）；按钮/整行都带
// data-stock-month。用捕获阶段，避免被表格其它监听吞掉。
document.addEventListener("click", e => {
  const el = e.target && e.target.closest ? e.target.closest("[data-stock-month]") : null;
  if (!el) return;
  e.preventDefault();
  e.stopPropagation();
  console.log("[逐股月度] click", el.dataset.code, el.dataset.acc);
  showStockMonthly(el.dataset.code, el.dataset.acc);
}, true);

/* ---- 近60日成交额柱状图（2026-09-30）----
   放在「盘中状态」卡顶部。⚠️ renderLive 每 10s 重建 innerHTML ⇒ 容器每次都是**新节点**，
   必须 dispose 旧实例再 init，否则每 10s 泄漏一个孤立的 ECharts 实例。 */
let turnoverHistInst = null;
let turnoverHistSig = "";
let turnoverHistNode = null;   // 实例绑定的 DOM 节点；节点被重建（renderLive 每 10s 覆写 innerHTML）即需重画
const TURNOVER_UP = "#f85149";     // 放量（与 .h-bar-fill.up 同色）
const TURNOVER_DOWN = "#3fb950";   // 缩量
const TURNOVER_LIVE = "#d29922";   // 进行中：今日未走完，**不参与**放量/缩量判定（否则盘中看着像大幅缩量）
// 5 日均量线（2026-10-15 加）。**刻意不用**上面三色：那三色是"状态"语义（放量/缩量/进行中），
// 均线是"另一个系列"，拿状态色当系列色是 anti-pattern。选蓝色相与三色分离；
// 该值经 dataviz 校验器在暗底(surface #1a1a19)下通过亮度带 L 0.48–0.67 / 色度 / 对比度三项。
const TURNOVER_MA5 = "#388bfd";
const TURNOVER_MA5_N = 5;          // 均线窗口（交易日）

// 把失败原因**写在卡片里**：此前各条失败路径都是静默 return ⇒ 界面只剩空白，
// 分不清是"没数据""没 echarts"还是"后端没这个接口"。空白本身不携带任何信息。
let _turnoverRetry = null;   // 成交额图 warming 时的重试定时器
let _turnoverSizeRetry = null;      // 容器零尺寸（面板隐藏/窗口最小化）时的重试
let _turnoverSizeRetryN = 0;
/* ⚠️ 2026-10-18 修复：错误信息**绝不能写进图表容器**。
   一旦 `box.innerHTML = ...` 把 ECharts 的 canvas 抹掉，实例还活着、节点也没换
   ⇒ 下次可见时走"同节点 → 原地 setOption"分支，永远画不出东西，错误文案也永远留在那儿
   （owner 截图：盘中状态成交额图停在"容器尺寸为 0 (0×0)"，切回 tab 也不恢复）。
   现在错误写到卡片里的独立 `#turnoverHistMsg`，图表容器保持干净。 */
function _turnoverFail(msg) {
  const msgEl = document.getElementById("turnoverHistMsg");
  if (msgEl) {
    msgEl.innerHTML = `<span class="down">成交额图不可用：</span>${esc(msg)}`;
    return;
  }
  const box = document.getElementById("turnoverHistChart");
  if (box && !turnoverHistInst) {      // 没有实例才允许写进容器（否则会抹掉 canvas）
    box.innerHTML = `<div class="empty" style="font-size:11px">成交额图不可用：${esc(msg)}</div>`;
  }
}
function _turnoverMsgClear() {
  const msgEl = document.getElementById("turnoverHistMsg");
  if (msgEl) msgEl.innerHTML = "";
}
function _turnoverInfo(text) {   // 中性提示（加载中）——同样不许写进图表容器
  const msgEl = document.getElementById("turnoverHistMsg");
  if (msgEl) msgEl.innerHTML = `<span class="cell-dim">${esc(text)}</span>`;
}
function _scheduleTurnoverSizeRetry() {
  if (_turnoverSizeRetry || _turnoverSizeRetryN >= 20) return;   // 最多约 30s，之后靠 10s 轮询
  _turnoverSizeRetryN++;
  _turnoverSizeRetry = setTimeout(() => { _turnoverSizeRetry = null; drawTurnoverHist(); }, 1500);
}

/* 近 N 日成交额窗口（2026-11-27 owner：「要支持显示近三年」）：250≈1年 / 750≈3年 */
// 成交额警戒线（2026-11-27 研究结论，见 doc：单日>2.8万亿 H20 −2.11%/胜率27% t−5.9；
// 用 5 日均额更平滑：E5>2.6万亿 H20 −1.47%/胜率35% t−5.0）⇒ 黄线画在 2.6 万亿。
const TURNOVER_WARN_YI = 26000;
let turnoverHistDays = 750;
try {
  const v = Number(localStorage.getItem("turnoverHistDays"));
  if (v === 250 || v === 750) turnoverHistDays = v;
} catch (e) { /* 忽略 */ }
/* 2026-12-17：近 N 日成交额历史**前端缓存**。原来 renderLive 每 10s 重建 #liveBody 就
   调一次 `load_turnover_history`（后端 1~2.7s 的桥往返），滚动时每 10s 多一次重活。
   历史日频数据变化很慢：盘中 30s 刷新一次、盘后/历史日 5 分钟一次即可；切天数/切日自动失效。 */
let _turnoverHistCache = { key: "", ts: 0, data: null, inflight: false };

function setTurnoverHistDays(d) {
  turnoverHistDays = (d === 250) ? 250 : 750;
  try { localStorage.setItem("turnoverHistDays", String(turnoverHistDays)); } catch (e) { }
  try {
    const titleEl = document.getElementById("liveTitleSpan");
    if (titleEl) {
      const h = _liveTitleHtml();
      titleEl.innerHTML = h;
      window._liveTitleSig = h;
    }
  } catch (e) { /* 忽略 */ }
  drawTurnoverHist();
}

async function drawTurnoverHist() {
  const box = document.getElementById("turnoverHistChart");
  if (!box) return;
  if (_isScrolling()) { _deferHeavy("turnoverHist", () => drawTurnoverHist()); return; }
  // 2026-10-27：双击 → 独立窗口（见 `_installTurnoverDblClick`）。这里只挂提示与光标，
  // 节点每 10s 会被回收复用，所以每次画都刷一遍（幂等）。
  box.style.cursor = "zoom-in";
  box.title = "双击放大为独立窗口";
  try { await _ensureEcharts(); }   // P2-5：按需加载（原：未加载直接报错丢帧）
  catch (e) { _turnoverFail("ECharts 加载失败"); return; }
  // 面板隐藏（别的 tab / 窗口最小化）时容器宽高为 0：**连 API 都不用打**，
  // 等可见时 switchTab / visibilitychange / 短重试会自动重画。
  if (!box.clientWidth || !box.clientHeight) {
    _turnoverFail(`容器尺寸为 0（${box.clientWidth}×${box.clientHeight}）`);
    _scheduleTurnoverSizeRetry();
    return;
  }
  // 2026-10-16 owner：「要紧密，这样可以显示更多」+「增加到一年」⇒ 250 个交易日 ≈ 1 年。
  // ⚠️ 后端**北交所腿只够 188 个交易日**（新浪 30min datalen 硬上限 1500 根），
  //    更早的日子 amount 只有沪深两腿、少算约 120 亿/日（~0.6%）⇒ 由后端逐日标
  //    `bse_missing`，图上必须**看得出来**（图例下方那条提示），不许静默。
  const _thKey = `${turnoverHistDays}|${state.date || todayStr()}`;
  const _thNow = Date.now();
  let d = (_turnoverHistCache.key === _thKey && _turnoverHistCache.data)
    ? _turnoverHistCache.data : null;
  if (!d) {
    try {
      d = await apiCall("load_turnover_history", turnoverHistDays);
    } catch (e) {
      // 最常见：后端进程还是旧代码（没有 load_turnover_history 这个接口）⇒ 必须重启 gui.py
      _turnoverFail(`接口调用失败（${e && e.message ? e.message : e}）· 若刚改过 gui.py 请重启它`);
      return;
    }
    if (d && d.available && (d.days || []).length) {
      _turnoverHistCache = { key: _thKey, ts: Date.now(), data: d, inflight: false };
    }
  } else {
    const _dl = d.days[d.days.length - 1];
    const _ttl = (_dl && _dl.in_progress) ? 30000 : 300000;
    if (_thNow - _turnoverHistCache.ts > _ttl && !_turnoverHistCache.inflight) {
      _turnoverHistCache.inflight = true;
      apiCall("load_turnover_history", turnoverHistDays).then(nd => {
        if (nd && nd.available && (nd.days || []).length) {
          _turnoverHistCache = { key: _thKey, ts: Date.now(), data: nd, inflight: false };
        } else { _turnoverHistCache.inflight = false; }
      }).catch(() => { _turnoverHistCache.inflight = false; });
    }
  }
  if (document.getElementById("turnoverHistChart") !== box) return;   // 期间又被重建（下一次会画）
  if (!d || !d.available || !(d.days || []).length) {
    if (d && d.warming) {
      // 后端还在算（冷启动/超时占位）→ 显示加载中并稍后自填，不当错误。
      // ⚠️ 写到 #turnoverHistMsg，**不能写进图表容器**（会抹掉 ECharts 的 canvas）。
      _turnoverInfo("成交额图加载中…");
      if (!_turnoverRetry) {
        _turnoverRetry = setTimeout(() => { _turnoverRetry = null; drawTurnoverHist(); }, 8000);
      }
      return;
    }
    _turnoverFail((d && d.error) || "后端返回空");
    return;
  }
  if (_turnoverRetry) { clearTimeout(_turnoverRetry); _turnoverRetry = null; }
  const days = d.days;
  const last = days[days.length - 1];
  // ── 5 日均量（2026-10-15）──
  // ⚠️ 只统计**已完成**的交易日：今日那根是"进行中"的半日额，把它算进均线会让均线盘中一路
  //    下坠、今天看着像大幅缩量（正是 TURNOVER_LIVE 那条注释在防的同一个坑）。
  //    因此今日 x 上的均线值 = "前 5 个完整交易日的均量"，正好当横比基准用。
  const ma5 = [];
  {
    const done = [];
    for (let i = 0; i < days.length; i++) {
      if (!days[i].in_progress) done.push(days[i].amount);
      ma5.push(done.length >= TURNOVER_MA5_N
        ? done.slice(-TURNOVER_MA5_N).reduce((a, b) => a + b, 0) / TURNOVER_MA5_N / 1e8
        : null);                                   // 前 4 根凑不满窗口 → null，不画半截均线
    }
  }
  // ── 北交所腿的覆盖披露（2026-10-16）──────────────────────────────
  // 为什么必须显示：北交所源（新浪 bj899050 30min）**硬上限 188 个交易日**，而图要给一年。
  // 缺的那段 amount 只有沪深两腿 ⇒ 少约 120 亿/日（~0.6%）。0.6% 在图上只有 ~1 像素，
  // **静默**过去就会被读成"那阵子缩量" —— 本仓最忌讳的就是这种"看不出是缺数据"。
  // ⚠️ 必须在下面的 `sig` 早返回**之前**设置：否则签名没变时早返回，提示会是空的。
  {
    const noteEl = document.getElementById("turnoverBseNote");
    if (noteEl) {
      const _notes = [];
      const miss = days.filter(x => x.bse_missing).length;
      if (!d.bse_included) {
        _notes.push(`<span style="color:#d29922">⚠ 北交所腿不可得（该段仅沪深两市）</span>`);
      } else if (miss > 0) {
        _notes.push(`<span style="color:#d29922" title="北交所源=新浪 bj899050 30分钟线，datalen 硬上限 1500 根 = 188 个交易日；再往上取会返反爬桩。缺的这段成交额只含沪深两市。">⚠ 最早 ${miss} 日缺北交所（源上限 188 日）· 那几日少算约 120 亿/日（~0.6%）</span>`);
      }
      // 沪深两腿不可信的日子（2026-10-16）：腾讯回退时会把 volume 塞进 amount，量级差 ~1000 倍，
      // 相加会让当天**腰斩**（owner 截图：图上一半高、环比 +99%）。后端已整根略去、不画半截柱，
      // 并把算对过的历史值**冻结**起来 ⇒ 这里如实报个数。
      if (d.hs_leg_unreliable_days > 0) {
        _notes.push(`<span style="color:#d29922" title="沪深两腿里有一腿的量级像“成交量”而非“成交额”（腾讯 ifzq 指数日线没有成交额字段，回退时用 volume 顶替）⇒ 该日整根已略去。历史值一旦算对会被冻结，不再被降级计算覆盖。">⚠ ${d.hs_leg_unreliable_days} 日沪深数据不可信·已略去</span>`);
      }
      noteEl.innerHTML = _notes.length ? "　" + _notes.join("　") : "";
    }
  }

  // 签名含**容器宽度**：面板隐藏时首次渲染拿到 0 宽，切到该 tab 后宽度变化必须触发重画，
  // 否则会永远停在 0 宽的"空图"上。宽度变化 = 需要重画。
  // 签名带 MA5：均线只由**已完成日**决定（盘中恒定），在这里带上是为防"历史某日被修正"时漏重画。
  const sig = `${days.length}|${last.date}|${Math.round(last.amount)}|`
    + `${Math.round(ma5[ma5.length - 1] || 0)}|${box.clientWidth}`;
  // ⚠️ 必须带上节点判等：renderLive 每 10s 覆写 #liveBody.innerHTML，`box` 每次都是**新节点**，
  // 而旧实例仍绑在**已脱离文档**的旧节点上。若只看数据签名就早返回，新节点永远拿不到图
  // ⇒ 成交额图渲染几秒后消失（2026-10-04 修）。节点变了即强制重画。
  const _sameNode = !!(turnoverHistInst && box === turnoverHistNode);
  // 2026-10-18：canvas 还在不在也要判。旧版本把错误文案写进容器 ⇒ canvas 被 innerHTML 抹掉、
  // 实例却活着 ⇒ 同节点 setOption 永远画不出来。这里若发现 canvas 没了，强制重建实例。
  const _canvasOk = !!(box.querySelector && box.querySelector("canvas"));
  if (_sameNode && _canvasOk && sig === turnoverHistSig) {
    if (turnoverHistInst.getWidth() !== box.clientWidth) {
      try { turnoverHistInst.resize(); } catch (e) { }
    }
    return;                                   // 同节点 + 数据与尺寸都没变 → 什么都不做（防闪烁）
  }
  if (!box.clientWidth || !box.clientHeight) {
    // 容器零尺寸时 ECharts 会画出"空图"且**不报错**。此时**不记签名**，
    // 等面板可见（宽度非 0）再画 —— 记了签名就再也不会重试了。
    // 另外排一个短重试：窗口从最小化恢复 / tab 切回来时不必等下一个 10s 轮询。
    _turnoverFail(`容器尺寸为 0（${box.clientWidth}×${box.clientHeight}）`);
    _scheduleTurnoverSizeRetry();
    return;
  }
  // 2026-10-15 闪烁修复（关键）：**同节点时不再 dispose + init**。
  // dispose 会把容器里的 canvas 整个拆掉、init 再建一个新的 ⇒ 每次数据变化都闪一下；
  // 原来只在 renderLive 重建 DOM（10s 一次）时走这条路，现在节点已被 renderLive 回收复用，
  // 数据每 10s 都在变，若仍 dispose+init 就是"每 10s 稳定闪一次"。改为原地 setOption：
  // 实例与 canvas 都活着，只重画内容 ⇒ 不闪。
  if (turnoverHistInst && (!_sameNode || !_canvasOk)) {
    try { turnoverHistInst.dispose(); } catch (e) { }
    turnoverHistInst = null;
    turnoverHistNode = null;
  }
  // 成功路径：清掉错误文案 + 重置零尺寸重试计数
  _turnoverMsgClear();
  _turnoverSizeRetryN = 0;
  if (_turnoverSizeRetry) { clearTimeout(_turnoverSizeRetry); _turnoverSizeRetry = null; }
  if (!turnoverHistInst) {
    // 清掉可能残留的历史错误文案（旧版本会把错误写进容器，echarts.init 是**追加**，
    // 不清的话文字会压在图上）
    box.innerHTML = "";
    turnoverHistInst = echarts.init(box);
    turnoverHistNode = box;
  }
  turnoverHistInst.setOption(_turnoverOption(d, days, ma5), { notMerge: true });
  turnoverHistSig = sig;                       // **画成功之后**才记签名
}

/* 5 日均量（2026-10-15）：**只统计已完成交易日**。
   今日那根是"进行中"的半日额，把它算进均线会让均线盘中一路下坠、今天看着像大幅缩量
   （正是 TURNOVER_LIVE 那条注释在防的同一个坑）。今日 x 上的均线值 = 前 5 个完整交易日的均量。
   2026-10-27 抽成独立函数：卡片小图与独立窗口**共用同一份口径**。 */
function _turnoverMa5(days) {
  const ma5 = [];
  const done = [];
  for (let i = 0; i < days.length; i++) {
    if (!days[i].in_progress) done.push(days[i].amount);
    ma5.push(done.length >= TURNOVER_MA5_N
      ? done.slice(-TURNOVER_MA5_N).reduce((a, b) => a + b, 0) / TURNOVER_MA5_N / 1e8
      : null);                                   // 前 4 根凑不满窗口 → null，不画半截均线
  }
  return ma5;
}

/* 成交额柱状图配置（2026-10-27 抽出）：**只服务「盘中状态」卡片里那张小图**。
   独立浮窗改成只显示数字后不再画图（owner 同日改需求），所以这里没有缩放/紧凑排版参数。 */
function _turnoverOption(d, days, ma5) {
  const data = days.map(x => ({
    value: Math.round(x.amount / 1e8),
    itemStyle: {
      color: x.in_progress ? TURNOVER_LIVE
        : (x.delta_pct == null ? "#8b949e" : (x.delta_pct > 0 ? TURNOVER_UP : TURNOVER_DOWN)),
    },
  }));
  // 配置整体返回给调用方 setOption（`notMerge: true`：整体替换配置）。**关键**——`title` 在非
  // stale 时是 `undefined`，而 setOption 的默认合并语义**不会清掉**已存在的 title ⇒ 快照标题会
  // 粘在图上不走。notMerge 只是重算配置并重绘画布，**不拆实例/canvas**，所以不引起闪烁。
  const opt = {
    // 冷启动快照（2026-10-10）：stale 时在图上点名"这是快照、非实时"，并让出顶部空间。
    // 注意：stale 快照的 `available` 为 true，所以上面「warming → 8s 重试」分支不会触发——
    // 必须靠这条标题让用户知道看到的不是实时值（安全契约：不得静默当实时）。
    title: d.stale
      ? {
        text: `⚠ 快照 ${d.snapshot_ts || "—"}（后台刷新中）`, left: 46, top: 0,
        textStyle: { fontSize: 10, color: "#d29922", fontWeight: "normal" },
      }
      : undefined,
    // right 52：右侧 MA5 轴刻度（万亿）+ 末端标注都需要位置
    grid: { left: 46, right: 52, top: d.stale ? 22 : 8, bottom: 18 },
    tooltip: {
      trigger: "axis",
      formatter: (ps) => {
        const x = days[ps[0].dataIndex];
        const dt = x.delta_pct == null ? "—" : `${x.delta_pct >= 0 ? "+" : ""}${x.delta_pct.toFixed(2)}%`;
        let s = `${x.date}${x.in_progress ? "（进行中）" : ""}<br>`
          + `全市场 ${fmtAmount(x.amount)}<br>环比前一交易日 ${dt}`;
        // 该日北交所腿缺失 ⇒ 逐日点名（否则这天的柱子会看起来"缩量"，其实是少了一腿）
        if (x.bse_missing) s += `<br><span style="color:#d29922">⚠ 该日缺北交所（少算约 120 亿）</span>`;
        const m = ma5[ps[0].dataIndex];
        if (m != null) {
          s += `<br><span style="color:${TURNOVER_MA5}">${TURNOVER_MA5_N}日均量</span> ${m.toFixed(0)}亿`;
          if (x.in_progress) {
            // 半日额除以全日均量必然大幅为负 ⇒ 不做偏离数，只说明均线口径
            s += `<br><span style="opacity:.7">（均线不含今日；今日未走完，暂不可比）</span>`;
          } else {
            const dev = (x.amount / 1e8 / m - 1) * 100;
            s += `<br>偏离均线 ${dev >= 0 ? "+" : ""}${dev.toFixed(1)}%`;
          }
        }
        return s;
      },
    },
    xAxis: {
      type: "category", data: days.map(x => x.date.slice(5)),
      // 日期标签数**随根数自适应**（2026-10-16）：写死 interval:9 是按 60 根调的，
      // 换成 250 根后只显示 6 个标签、还挤在左侧。目标 ≈12 个标签 ⇒ interval = ceil(n/12)-1。
      // （ECharts 语义：interval=n 表示每隔 n 个类目显示一个 ⇒ 显示数 ≈ n_cat/(n+1)。）
      axisLabel: {
        fontSize: 9, color: "#8b949e",
        interval: Math.max(0, Math.ceil(days.length / 12) - 1),
      },
      axisTick: { show: false }, axisLine: { lineStyle: { color: "rgba(139,148,158,.3)" } },
    },
    /* 2026-11-27 owner：「成交量 5 日均线需要加强陡峭程度」⇒ 均量线改走**右轴自适应刻度**：
       柱子（单日成交额）仍占 0~4万亿的全域，而 MA5 的波动只占其中一小段，画在同一轴上几乎是
       一条直线。右轴按 MA5 自身范围收紧（±0.5% 余量），斜率立刻看得出来；两轴各自标明口径，
       tooltip 仍给真实亿元值，不改变任何数据含义。 */
    yAxis: [
      {
        type: "value",
        axisLabel: {
          fontSize: 9, color: "#8b949e",
          formatter: (v) => (v >= 10000 ? (v / 10000).toFixed(1) + "万亿" : v + "亿"),
        },
        splitLine: { lineStyle: { color: "rgba(139,148,158,.15)" } },
      },
      (() => {
        const vals = (ma5 || []).filter(v => v != null && isFinite(v));
        const lo = vals.length ? Math.min(...vals) : 0;
        const hi = vals.length ? Math.max(...vals) : 1;
        const pad = Math.max((hi - lo) * 0.03, hi * 0.003, 1);
        return {
          type: "value", position: "right", min: +(lo - pad).toFixed(0),
          max: +(hi + pad).toFixed(0), name: `${TURNOVER_MA5_N}日均量(右)`,
          nameTextStyle: { color: TURNOVER_MA5, fontSize: 9 },
          axisLabel: { fontSize: 9, color: TURNOVER_MA5,
                       formatter: (v) => (v >= 10000 ? (v / 10000).toFixed(1) + "万亿" : Math.round(v) + "亿") },
          splitLine: { show: false },
        };
      })(),
    ],
    series: [
      {
        // 2026-10-16 owner：「柱之间要紧密，这样可以显示更多」⇒ `barCategoryGap: "0%"`（默认 20%）。
        // 250 根下类目宽 ≈6px，紧密后每根都画得出来、不留空档。
        // `barMaxWidth` 保留：它只在**类目很宽**（根数少/面板超宽）时生效，防柱子胖成色块。
        type: "bar", data, barMaxWidth: 12, barCategoryGap: "0%",
        // 黄色警戒线：2.6 万亿（5 日均额口径；研究见提交说明）
        markLine: {
          silent: true, symbol: "none", z: 5,
          data: [{
            yAxis: TURNOVER_WARN_YI,
            lineStyle: { color: "#f0b90b", type: "dashed", width: 1.3, opacity: .9 },
            label: { formatter: "警戒 2.6万亿（5日均额）", color: "#f0b90b",
                     fontSize: 9, position: "insideEndTop" },
          }],
        },
      },
      {
        // 5 日均量线。**共用同一个 y 轴（亿元）**——不是双轴图（anti-pattern 明令禁止双 y 轴；
        // 两者单位相同，本就不需要第二条轴）。
        name: `${TURNOVER_MA5_N}日均量`,
        type: "line",
        data: ma5,
        smooth: false,
        symbol: "none",
        connectNulls: false,               // 前 4 根凑不满窗口 ⇒ 线段从第 5 根起，不往前接
        yAxisIndex: 1,                     // 右轴（自适应刻度，凸显斜率）
        lineStyle: { width: 2.2, color: TURNOVER_MA5 },
        itemStyle: { color: TURNOVER_MA5 },
        z: 3,                              // 压住柱顶
        silent: true,                      // 悬停由柱的统一 axis tooltip 承担，线不抢命中
        endLabel: {                        // 末端直接标注 ⇒ 身份不靠颜色单独承担
          show: true, formatter: `MA${TURNOVER_MA5_N}`,
          color: TURNOVER_MA5, fontSize: 9, distance: 4,
        },
      },
    ],
  };
  return opt;
}

/* ══ 两市成交额·数字浮窗（2026-10-27 owner 改需求：**只要数字**，不要图）══════════
   双击「盘中状态」里的成交额图（或指数板上的成交额卡片）弹出一个小窗，只显示：
   今日成交额 / 涨跌（较昨日同期或全日）/ 增量 / 预计全日。
   图表本身仍留在「盘中状态」卡里，这里不再重复画（所以这个窗口没有 ECharts）。
   ⚠️ 数字与指数板「两市成交额」卡片**同接口、同格式化**（`load_market_turnover` + `fmtAmount`），
      两处永远一致；错误/加载文案写在 `#turnoverWinMsg`，不静默。 */
let turnoverWinTimer = null;
let _turnoverWinBusy = false;
let TURNOVER_WINDOW_MODE = false;
// 2026-11-22 P1-9：10s → 30s。后端 `load_market_turnover` 本身是 60s TTL 去重，
// 10s 轮询有 5/6 拍是无效往返（拿回同一份缓存）；后端没有下发"下次有效刷新时间"字段，
// 自适应做不了 ⇒ 固定 30s（同一份数据最多多停 20s，成交额是慢变量，可接受）。
const TURNOVER_WIN_PERIOD_MS = 30000;

function openTurnoverWin() {
  const win = document.getElementById("turnoverWin");
  if (!win) return;
  win.style.display = "flex";
  // 只绑拖动：没有图了，所以不带"双击标题栏最大化"，缩放/重置按钮也从标题栏撤掉。
  _bindHeaderDrag(win, document.getElementById("turnoverWinTitle"), null, true);
  _turnoverWinMsg("");
  drawTurnoverWin();
  setTimeout(() => {   // 显示后按实际尺寸重排一次（首开时实例可能按 0 宽 init）
    const _i = echInstances["echTurnoverIntraday"];
    if (_i) { try { _i.resize(); } catch (e) { /* 忽略 */ } }
  }, 30);
  if (turnoverWinTimer) clearInterval(turnoverWinTimer);
  turnoverWinTimer = setInterval(drawTurnoverWin, TURNOVER_WIN_PERIOD_MS);
}

function closeTurnoverWin() {
  if (TURNOVER_WINDOW_MODE) {          // 原生窗口里 × = 关窗口（不是隐藏浮层）
    if (turnoverWinTimer) { clearInterval(turnoverWinTimer); turnoverWinTimer = null; }
    try { window.pywebview.api.close_turnover_window(); } catch (e) { /* 忽略 */ }
    return;
  }
  const win = document.getElementById("turnoverWin");
  if (win) win.style.display = "none";
  if (turnoverWinTimer) { clearInterval(turnoverWinTimer); turnoverWinTimer = null; }
  _turnoverWinMsg("");
}

function _turnoverWinMsg(html) {
  const el = document.getElementById("turnoverWinMsg");
  if (el) el.innerHTML = html;
}

/* 数字面板（唯一的渲染函数）。
   「万亿」是四舍五入后的读数 ⇒ 精确到亿的写法放 tooltip，避免被当成两处数字不一致。 */
function _turnoverWinHead(t) {
  const el = document.getElementById("turnoverWinHead");
  if (!el) return;
  if (!t || !t.available) {
    const why = (t && t.error) ? t.error : (t && t.warming ? "取数中…" : "不可用");
    el.innerHTML = `<div class="tw-row"><b class="tw-amount cell-dim">—</b></div>`
      + `<div class="tw-row tw-sub cell-dim">${esc(why)}</div>`;
    el.title = "";
    return;
  }
  const pct = t.pct;
  const cls = pct > 0.05 ? "up" : pct < -0.05 ? "down" : "cell-dim";
  const pctTxt = (pct == null) ? "—" : `${pct >= 0 ? "+" : ""}${fmt(pct, 2)}%`;
  const basis = t.basis === "同期" ? "vs昨日同期" : "vs昨日全日";
  const sub = [`<span>${basis}</span>`];
  if (t.delta != null) {
    const _dcls = t.delta > 0 ? "up" : t.delta < 0 ? "down" : "cell-dim";
    sub.push(`<span class="${_dcls}">增量 ${t.delta >= 0 ? "+" : "−"}`
      + `${Math.abs(Math.round(t.delta / 1e8)).toLocaleString("en-US")}亿</span>`);
  }
  if (t.projected != null) {
    sub.push(`<span>预计全日 <b>${fmtAmount(t.projected)}</b></span>`);
  }
  // 安全标记：缺一腿 / 快照都会让数字偏小或过期，**任何尺寸都不隐藏**
  if (t.bse_included === false) sub.push(`<span class="tw-warn">缺北交所</span>`);
  if (t.stale) sub.push(`<span class="tw-warn">快照 ${esc(t.snapshot_ts || "—")}</span>`);
  el.innerHTML =
    `<div class="tw-row"><b class="tw-amount">${fmtAmount(t.amount)}</b>`
      + `<span class="tw-pct ${cls}">${pctTxt}</span></div>`
    + `<div class="tw-row tw-sub cell-dim">${sub.join("")}</div>`;
  el.title = `今日 ${t.day}　${Math.round(t.amount / 1e8).toLocaleString("en-US")}亿`
    + `\n昨日${t.basis}　`
    + (t.amount_prev == null ? "—" : `${Math.round(t.amount_prev / 1e8).toLocaleString("en-US")}亿`)
    + `\n与指数板「两市成交额」卡片同源（同接口 / 同口径 / 同格式化）`
    + (t.basis === "同期" ? `\n（盘中口径：两边都只算到 ${t.as_of}）` : "\n（已收盘口径：两边都是全日）");
}

/* 量能全天分布（2026-11-24 owner：双击成交额卡片后要能看「成交量能全天分布」）。
   数据 = `load_market_turnover().intraday`（后端用**1 分钟**指数分钟线按腿合计，含北交所腿）。
     · x 轴 = 1min 时间槽，标签是 **bar 右端**（09:31 = 09:30~09:31），与后端 amount 同口径；
     · 今日 = 实心蓝柱（几乎无间隙，成"量能柱带"，能量出开盘/尾盘的尖峰）；
       上一交易日 = 同槽位灰线（step）叠加对比 —— 1min 下再画双柱会挤成糊；
     · 今日只画已完成的分钟（进行中的那根收完才出现），hover 看两边亿数与增减。
   为什么不做累计线：owner 要看的是「量能怎么分布」（前后半场/尾盘放不放量），累计线把分布抹平。 */
function _renderTurnoverIntraday(t) {
  const el = document.getElementById("echTurnoverIntraday");
  if (!el) return;
  const ia = (t && t.intraday) || null;
  const tBars = (ia && ia.bars) || [];
  const pBars = (ia && ia.prev_bars) || [];
  if (!tBars.length && !pBars.length) {
    if (echInstances["echTurnoverIntraday"]) {
      try { echInstances["echTurnoverIntraday"].dispose(); } catch (e) { /* 已销毁 */ }
      delete echInstances["echTurnoverIntraday"];
    }
    el.innerHTML = '<div class="empty cell-dim" style="font-size:11px;padding:6px 12px">'
      + (t && t.available ? "分时量能不可得（分钟线降级/快照）" : "分时量能取数中…") + "</div>";
    return;
  }
  const xs = tBars.length ? tBars.map(b => b[0]) : pBars.map(b => b[0]);
  const tm = Object.fromEntries(tBars.map(([h, a]) => [h, a]));
  const pm = Object.fromEntries(pBars.map(([h, a]) => [h, a]));
  const sToday = xs.map(h => (tm[h] == null ? null : +(tm[h] / 1e8).toFixed(1)));
  const sPrev = xs.map(h => (pm[h] == null ? null : +(pm[h] / 1e8).toFixed(1)));
  const dTxt = (ia.day || "").slice(5) || "今日";
  const pTxt = (ia.prev_day || "").slice(5) || "上一交易日";
  // 容器里若残留过"无数据/取数中"文案，echarts.init 是**追加**的 ⇒ 先清掉再画
  if (!echInstances["echTurnoverIntraday"]) el.innerHTML = "";
  const fmtYi = v => (v == null ? "—" : Math.round(v / 1e8).toLocaleString("en-US") + " 亿");
  echRender("echTurnoverIntraday", {
    ...ECH_BASE,
    grid: { left: 46, right: 14, top: 26, bottom: 24 },
    legend: {
      top: 0, itemWidth: 10, itemHeight: 8,
      textStyle: { color: "#8b949e", fontSize: 10 },
      data: [`今日 ${dTxt}`, `昨日 ${pTxt}`],
    },
    tooltip: {
      ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "shadow" },
      formatter: (ps) => {
        if (!ps || !ps.length) return "";
        const h = xs[ps[0].dataIndex];
        const a = tm[h], b = pm[h];
        const d = (a != null && b != null && b > 0) ? (a / b - 1) * 100 : null;
        return [`<b>${h}</b> 结束的 1 分钟`,
          `今日 ${fmtYi(a)}`,
          `昨日 ${fmtYi(b)}`,
          d == null ? "" : `<span style="color:${d >= 0 ? "#f85149" : "#3fb950"}">${d >= 0 ? "+" : ""}${d.toFixed(1)}%</span>`,
        ].filter(Boolean).join("<br>");
      },
    },
    xAxis: {
      ...ECH_BASE.xAxis, type: "category", data: xs,
      axisLabel: { ...ECH_BASE.xAxis.axisLabel, interval: (i) => i % 30 === 0 },
    },
    yAxis: {
      ...ECH_BASE.yAxis, type: "value",
      axisLabel: { ...ECH_BASE.yAxis.axisLabel, formatter: v => v + "亿" },
    },
    series: [
      { name: `今日 ${dTxt}`, type: "bar", data: sToday, barCategoryGap: "8%",
        itemStyle: { color: "#58a6ff" }, z: 2 },
      { name: `昨日 ${pTxt}`, type: "line", data: sPrev, step: "end", symbol: "none",
        lineStyle: { color: "rgba(139,148,158,.55)", width: 1 }, z: 3 },
    ],
  });
}

/* 每 10s 刷新一次。只打 `load_market_turnover`（与卡片同一个接口），不再取历史序列。 */
async function drawTurnoverWin() {
  if (_turnoverWinBusy) return;
  const win = document.getElementById("turnoverWin");
  if (!win || win.style.display === "none") return;
  _turnoverWinBusy = true;
  try {
    let t = null;
    try {
      t = await apiCall("load_market_turnover");
    } catch (e) {
      _turnoverWinMsg(`<span class="down">取数失败：</span>`
        + esc(e && e.message ? e.message : e));
      return;
    }
    if (win.style.display === "none") return;   // 期间被关掉了
    _turnoverWinMsg("");
    _turnoverWinHead(t);
    _renderTurnoverIntraday(t);      // 量能全天分布（2026-11-24）
  } finally {
    _turnoverWinBusy = false;
  }
}

/* ══ 盘中实时 · 全市场今日 vs 昨日「累计增量/缩量」图（2026-12-16 owner）══════
   口径：今日累计成交额 − 昨日同一时刻累计成交额（亿元）。
     · 历史分钟点 = `load_market_turnover().intraday`（1 分钟指数分钟线按腿求和，含北交所腿）：
       `bars`（今日逐分钟）/ `prev_bars`（昨日逐分钟）各自累加后相减；
     · 末端实时点 = `load_turnover_live`（腾讯指数快照三腿 10 秒级 + 昨日同期按秒插值）：
       仅盘中（src="插值"）用它把曲线延长到当前时刻；收盘后 `hm` 是墙钟时刻，不能当 x 轴用。
   颜色语义沿用「量差·昨日」：零轴上方红=增量（放量）、下方绿=缩量；黄线=累计量差主线。
   挂在 #liveBody 的「盘中状态」卡下方，随 renderLive 每 10s 重画；节点复用（同 turnoverHistChart）不闪。 */
let _turnoverDeltaBusy = false;
let _turnoverDeltaSig = "";
let _turnoverDeltaSizeRetry = null;
let _turnoverDeltaSizeRetryN = 0;

function _buildTurnoverDeltaData(t, lv) {
  const ia = (t && t.intraday) || {};
  const tBars = Array.isArray(ia.bars) ? ia.bars : [];
  const pBars = Array.isArray(ia.prev_bars) ? ia.prev_bars : [];
  if (!tBars.length && !pBars.length) return null;
  const tm = {}, pm = {};
  tBars.forEach(b => { if (b && b[0] != null) tm[String(b[0])] = Number(b[1]) || 0; });
  pBars.forEach(b => { if (b && b[0] != null) pm[String(b[0])] = Number(b[1]) || 0; });
  const lastT = tBars.length ? String(tBars[tBars.length - 1][0]) : "";
  const liveOk = !!(lv && lv.available && Number(lv.amount) > 0);
  // 仅盘中用实时点：收盘后 load_turnover_live 的 hm 是当前墙钟（如 20:41），不能加到交易时轴上
  const liveInSess = liveOk && (lv.src === "插值" || lv.label === "vs昨日同期");
  const liveHm = (liveInSess && /^\d{2}:\d{2}$/.test(String(lv.hm || ""))) ? String(lv.hm) : "";
  const slotsAll = Array.from(new Set(
    Object.keys(tm).concat(Object.keys(pm), liveHm ? [liveHm] : []))).sort();
  if (!slotsAll.length) return null;
  const _endSlot = (liveHm && liveHm > lastT) ? liveHm : (lastT || slotsAll[slotsAll.length - 1]);
  const slots = slotsAll.filter(h => h <= _endSlot);
  let ct = 0, cp = 0;
  const cumT = {}, cumP = {};
  slots.forEach(h => {
    if (tm[h] != null) ct += tm[h];
    if (pm[h] != null) cp += pm[h];
    cumT[h] = ct; cumP[h] = cp;
  });
  let liveDeltaYi = null;
  if (liveOk && liveHm) {
    cumT[liveHm] = Number(lv.amount) || cumT[liveHm] || 0;
    if (lv.base != null) cumP[liveHm] = Number(lv.base);
    liveDeltaYi = (lv.delta != null) ? Number(lv.delta) / 1e8
      : (cumT[liveHm] - (cumP[liveHm] || 0)) / 1e8;
  }
  const startIdx = slots.findIndex(h => tm[h] != null);
  if (startIdx < 0) return { waiting: true, slots, cumT, cumP };
  const diff = slots.map((h, i) => {
    if (i < startIdx) return null;
    if (liveHm && h === liveHm && liveDeltaYi != null) return +liveDeltaYi.toFixed(2);
    if (tm[h] == null && h > lastT) return null;
    return +(((cumT[h] || 0) - (cumP[h] || 0)) / 1e8).toFixed(2);
  });
  // 分钟数据滞后于实时点（lastT < liveHm 中间有缺槽）⇒ 在最后一个有效点到实时点之间线性补齐，
  // 否则 connectNulls=false 会让实时点与主线断开、看不见。
  if (liveHm && liveDeltaYi != null) {
    const li = slots.indexOf(liveHm);
    if (li >= 0) {
      let pi = -1;
      for (let i = li - 1; i >= 0; i--) {
        if (diff[i] != null) { pi = i; break; }
      }
      if (pi >= 0 && li - pi > 1) {
        const v0 = diff[pi], v1 = diff[li];
        for (let i = pi + 1; i < li; i++) {
          diff[i] = +(v0 + (v1 - v0) * ((i - pi) / (li - pi))).toFixed(2);
        }
      }
    }
  }
  let lastDiff = null;
  for (let i = diff.length - 1; i >= 0; i--) {
    if (diff[i] != null) { lastDiff = diff[i]; break; }
  }
  return {
    slots, diff, cumT, cumP, liveOk, liveHm, lastDiff,
    dTxt: String(ia.day || (t && t.day) || "").slice(5) || "今日",
    pTxt: String(ia.prev_day || (t && t.prev_trading_day) || "").slice(5) || "昨日",
  };
}

async function drawTurnoverDelta() {
  const box = document.getElementById("turnoverDeltaChart");
  const metaEl = document.getElementById("turnoverDeltaMeta");
  if (!box) return;
  if (_isScrolling()) { _deferHeavy("turnoverDelta", () => drawTurnoverDelta()); return; }
  if (!box.clientWidth || !box.clientHeight) {      // 面板隐藏/未布局：400ms 后再试一次（上限 8 次）
    if (!_turnoverDeltaSizeRetry && _turnoverDeltaSizeRetryN < 8) {
      _turnoverDeltaSizeRetryN++;
      _turnoverDeltaSizeRetry = setTimeout(() => {
        _turnoverDeltaSizeRetry = null; drawTurnoverDelta();
      }, 400);
    }
    return;
  }
  _turnoverDeltaSizeRetryN = 0;
  if (_turnoverDeltaBusy) return;
  _turnoverDeltaBusy = true;
  try {
    try { await _ensureEcharts(); } catch (e) { return; }
    const [t, lv] = await Promise.all([
      apiCall("load_market_turnover").catch(() => null),
      apiCall("load_turnover_live").catch(() => null),
    ]);
    if (document.getElementById("turnoverDeltaChart") !== box) return;
    const dd = _buildTurnoverDeltaData(t, lv);
    if (!dd) {
      if (metaEl) metaEl.innerHTML = '<span class="cell-dim">分时成交额不可得'
        + (t && t.error ? "：" + esc(t.error) : "") + "</span>";
      return;
    }
    if (dd.waiting) {
      if (metaEl) metaEl.innerHTML = '<span class="cell-dim">等待开盘成交数据…</span>';
      return;
    }
    const { slots, diff, cumT, cumP } = dd;
    const liveOk = dd.liveOk;
    const dNow = (lv && lv.available && lv.delta != null && lv.src === "插值")
      ? +(Number(lv.delta) / 1e8).toFixed(2) : dd.lastDiff;
    const pctNow = (lv && lv.available && lv.pct != null) ? Number(lv.pct) : null;
    const amtNow = (lv && lv.available) ? lv.amount : (t && t.amount);
    const baseNow = (lv && lv.available) ? lv.base
      : (t && (t.amount_prev_same_hm != null ? t.amount_prev_same_hm : t.amount_prev));
    if (metaEl) {
      const cls = dNow == null ? "cell-dim" : (dNow >= 0 ? "up" : "down");
      const sign = dNow == null ? "" : (dNow >= 0 ? "+" : "−");
      const pctTxt = (pctNow != null && isFinite(pctNow))
        ? `（${pctNow >= 0 ? "+" : ""}${pctNow.toFixed(2)}%）` : "";
      metaEl.innerHTML = `今日累计 <b>${amtNow == null ? "—" : fmtAmount(amtNow)}</b>`
        + `　昨日同期 <b>${baseNow == null ? "—" : fmtAmount(baseNow)}</b>`
        + `　差额 <b class="${cls}">${sign}${dNow == null ? "—" : Math.abs(dNow).toLocaleString("zh-CN", { maximumFractionDigits: 0 })}亿${pctTxt}</b>`
        + (dNow == null ? "" : `　<b class="${cls}">${dNow >= 0 ? "增量（放量）" : "缩量"}</b>`)
        + `　<span class="cell-dim" style="font-size:10px">`
        + (lv && lv.available ? esc(lv.hm || "") + (lv.src === "插值" ? "（插值）" : "") : "")
        + ` · 每 10s 刷新</span>`;
    }
    const pos = diff.map(v => (v == null || v <= 0) ? 0 : v);
    const neg = diff.map(v => (v == null || v >= 0) ? 0 : v);
    const lastSlot = slots[slots.length - 1] || "";
    const sig = `${dd.dTxt}|${dd.pTxt}|${slots.length}|${lastSlot}|${dd.lastDiff}|`
      + `${(lv && lv.available) ? lv.amount + "|" + lv.base + "|" + lv.hm : ""}|${box.clientWidth}`;
    if (sig === _turnoverDeltaSig && echInstances["turnoverDeltaChart"]) return;
    _turnoverDeltaSig = sig;
    echRender("turnoverDeltaChart", {
      ...ECH_BASE,
      grid: { left: 52, right: 18, top: 26, bottom: 22 },
      legend: { top: 0, itemWidth: 10, itemHeight: 8,
                textStyle: { color: "#8b949e", fontSize: 10 },
                data: ["增量（放量）", "缩量"] },
      tooltip: {
        ...ECH_BASE.tooltip, trigger: "axis", axisPointer: { type: "cross" },
        formatter: (ps) => {
          if (!ps || !ps.length) return "";
          const i = ps[0].dataIndex, h = slots[i], d = diff[i];
          if (d == null) return `<b>${esc(h)}</b>`;
          return `<b>${esc(h)}</b>（1 分钟右端）<br>今日累计 <b>${fmtAmount(cumT[h] || 0)}</b>`
            + `<br>昨日同期 <b>${fmtAmount(cumP[h] || 0)}</b>`
            + `<br>差额 <b style="color:${d >= 0 ? TURNOVER_UP : TURNOVER_DOWN}">`
            + `${d >= 0 ? "+" : "−"}${Math.abs(d).toLocaleString("zh-CN", { maximumFractionDigits: 0 })}亿`
            + `（${d >= 0 ? "增量/放量" : "缩量"}）</b>`;
        },
      },
      xAxis: {
        ...ECH_BASE.xAxis, type: "category", data: slots, boundaryGap: false,
        axisLabel: { ...ECH_BASE.xAxis.axisLabel, interval: (i) => i % 30 === 0 },
      },
      yAxis: {
        ...ECH_BASE.yAxis, type: "value",
        axisLabel: { ...ECH_BASE.yAxis.axisLabel,
                     formatter: v => (v > 0 ? "+" : "") + Math.round(v) + "亿" },
      },
      series: [
        { name: "增量（放量）", type: "line", data: pos, symbol: "none",
          connectNulls: false, showSymbol: false, z: 1,
          lineStyle: { width: 0.6, color: "rgba(248,81,73,.85)" },
          areaStyle: { color: "rgba(248,81,73,.35)", origin: 0 } },
        { name: "缩量", type: "line", data: neg, symbol: "none",
          connectNulls: false, showSymbol: false, z: 1,
          lineStyle: { width: 0.6, color: "rgba(63,185,80,.85)" },
          areaStyle: { color: "rgba(63,185,80,.35)", origin: 0 } },
        { name: "累计量差", type: "line", data: diff, symbol: "none",
          connectNulls: false, z: 5,
          lineStyle: { width: 1.8, color: "#ffd166" }, itemStyle: { color: "#ffd166" },
          markLine: { silent: true, symbol: "none", label: { show: false },
            lineStyle: { color: "rgba(139,148,158,.55)", type: "dashed", width: 1 },
            data: [{ yAxis: 0 }] },
          endLabel: {
            show: true, distance: 4, fontSize: 10, fontWeight: 700,
            color: "#0b1117", backgroundColor: "#ffd166", padding: [1, 4], borderRadius: 3,
            formatter: (p) => {
              const v = p.value;
              if (v == null || !isFinite(v)) return "";
              return `较昨 ${v >= 0 ? "+" : "−"}${Math.abs(v).toLocaleString("zh-CN", { maximumFractionDigits: 0 })}亿`;
            },
          } },
      ],
    });
  } catch (e) { /* 静默：下一拍 renderLive 再试 */ }
  finally { _turnoverDeltaBusy = false; }
}

/* ===== 独立原生窗口（2026-10-27 owner：要能拖到**另一个显示器**）=====
   页面内浮层是 DOM，拖不出 WebView 视口；只能像「多窗口看盘」那样由后端开第二个原生窗口
   （`open_turnover_window`），它加载 `index.html?mode=turnover`。
   两个窗口各自独立：主 GUI 在主窗口照常跑，副窗口只显示这几个数字。 */
function turnoverEnterWindowMode() {
  if (TURNOVER_WINDOW_MODE) return;
  TURNOVER_WINDOW_MODE = true;
  document.body.classList.add("twin-winmode");
  const win = document.getElementById("turnoverWin");
  if (!win) return;
  win.style.display = "flex";
  // ⚠️ 必须清掉 inline 尺寸：浮层那套 width/min-width 是 inline 的，优先级高于 CSS。
  win.style.left = "0"; win.style.top = "0"; win.style.right = "auto";
  win.style.width = "100%"; win.style.height = "100%";
  win.style.minWidth = "0"; win.style.minHeight = "0";
  drawTurnoverWin();
  setTimeout(() => {
    const _i = echInstances["echTurnoverIntraday"];
    if (_i) { try { _i.resize(); } catch (e) { /* 忽略 */ } }
  }, 30);
  if (turnoverWinTimer) clearInterval(turnoverWinTimer);
  turnoverWinTimer = setInterval(drawTurnoverWin, TURNOVER_WIN_PERIOD_MS);
}

/* 浮层标题栏的 ⧉：开成**原生窗口**（可拖到另一个显示器）。
   ⚠️ 失败必须**写在界面上**：这条链每一步（桥接没就绪 / create_window 抛错 /
   窗口建了但页面没加载）原本只有 console.warn，用户看到的就是"点了没反应"。 */
async function openTurnoverWindow() {
  _turnoverWinMsg(`<span class="cell-dim">正在打开独立窗口…</span>`);
  let r = null;
  try {
    r = await apiCall("open_turnover_window");
  } catch (e) {
    _turnoverWinMsg(`<span class="down">独立窗口调用失败：</span>`
      + esc(e && e.message ? e.message : e));
    return;
  }
  if (!r || !r.ok) {
    _turnoverWinMsg(`<span class="down">独立窗口打开失败：</span>`
      + esc((r && r.error) || "后端未返回原因"));
    return;
  }
  _turnoverWinMsg(`<span class="cell-dim">独立窗口已创建，等待页面加载…</span>`);
  // 二次自检：`create_window` 返回对象 ≠ 窗口真的看得见。
  // ⚠️ 冷启动 WebView2 建窗+加载实测要 5~8s ⇒ 轮询最多 ~16s，不能用一次性判断。
  for (let i = 0; i < 12; i++) {
    await sleep(1300);
    let s = null;
    try {
      s = await apiCall("turnover_window_status");
    } catch (e) {
      closeTurnoverWin();          // 老后端没这个接口 ⇒ 按成功处理，别误判
      return;
    }
    if (s && s.exists && s.loaded) {
      closeTurnoverWin();          // 收掉浮层，别同一组数字两份
      return;
    }
    if (s && !s.exists) break;     // 窗口已经没了（被关掉 / 建完就销毁）
  }
  _turnoverWinMsg(`<span class="down">独立窗口没有显示出来：</span>`
    + esc("窗口可能开在屏幕外，或被系统拦下"
      + "（排查记录见 t_io/logs/turnover_window.log）"));
}

/* 双击成交额图 → 打开独立窗口。
   ⚠️ 走 **document 级捕获监听**，与日K双击同一套理由：`#turnoverHistChart` 会被
   renderLive 每 10s 重建、容器上的 on* 属性会被 ECharts 覆盖 ⇒ 绑在节点上会失效。 */
(function _installTurnoverDblClick() {
  if (window.__turnoverDblClickInstalled) return;
  window.__turnoverDblClickInstalled = true;
  document.addEventListener("dblclick", (ev) => {
    const el = document.getElementById("turnoverHistChart");
    if (!el) return;
    if (!(el === ev.target || el.contains(ev.target))) return;
    openTurnoverWin();
  }, true);
})();

/* ══ DOM 节点回收（2026-10-15）══════════════════════════════════════════════
   renderLive / renderHunter 每轮都 `el.innerHTML = ...` 重建整块，图表容器每次都是**新节点**，
   而 ECharts 实例绑在节点上 ⇒ 不回收就得 dispose+init，容器里的 canvas 被拆掉再建 = 肉眼可见的闪。
   做法：重建**前**把节点摘下来（脱离文档，但节点与实例都活着），重建后按占位放回。
   ⚠️ 两侧必须配对使用：摘了不放回 = 图凭空消失。 */
function _keepNode(id) {
  const n = document.getElementById(id);
  if (n && n.parentNode) n.parentNode.removeChild(n);
  return n;
}
function _putBackNode(slotId, node, fallbackHtml) {
  const s = document.getElementById(slotId);
  if (!s) return;
  if (node) s.parentNode.replaceChild(node, s);
  else s.outerHTML = fallbackHtml;             // 首次渲染没有旧节点 ⇒ 就地新建同 id 容器
}


/* ---- 板块星轨图（2026-10-17）：近十日 排名(位置) × 平均分(星大小) × 轨迹(排名变化) ----
   口径见后端 `Api.load_sector_constellation` 的 docstring：排名只在当日集合内可比、
   平均分不能跨"入池日"直接比 —— 这两条会随图显示在 #sectorStarsNote 里，别删。 */
// 2026-11-04 owner：「当日有排名上升的板块都用彩色进行显示」⇒ 颜色改编码**状态**而非身份：
//   上升 = 红（与全仓 A 股「涨红」同源 #f85149），其余中性灰作背景。
//   ⚠️ 不给每个上升板块分不同色：上升板块每天 5~15 个，逐块配色会变成彩虹，而且
//   "谁和谁挨着"每天在变（CVD 可辨性无法保证）。身份交给末端直标 + 悬浮提示 + 下方名单。
// 2026-11-08 owner：「上升速度排名靠前的板块不要只用红色，也要用其它颜色，并且标注出来」
// ⇒ 颜色按**当日上升名次**分三档（速度），并在末端直标里带上 ↑名次：
//   1~2 名 = 红；3~5 名 = 橙；≥6 名 = 品红（最快一档）。
//   仍是「状态编码」而非身份编码 —— 同一板块的颜色每天随上升速度变，不是固定身份色。
const SECTOR_STAR_ROSE = "#f85149";        // 上升 1~2 名
const SECTOR_STAR_RISE_MID = "#f0883e";    // 上升 3~5 名
const SECTOR_STAR_RISE_FAST = "#bf3989";   // 上升 ≥6 名（速度最快的一档）
const STAR_RISE_MID_MIN = 3;               // 中档阈值（名次）
const STAR_RISE_FAST_MIN = 6;              // 快档阈值（名次）
const SECTOR_STAR_MUTED = "#b9c2cf";       // 未上升板块：中性灰，作为背景星
function starRiseColor(up) {
  const u = Number(up) || 0;
  return u >= STAR_RISE_FAST_MIN ? SECTOR_STAR_RISE_FAST
    : (u >= STAR_RISE_MID_MIN ? SECTOR_STAR_RISE_MID : SECTOR_STAR_ROSE);
}

/* 「连续提升」筛选（2026-10-17 owner）：只看最近 10 日排名持续提升的板块。
   判定在后端 `load_sector_constellation`（sector.sustained）：
   至少 5 天名次变好 且 首尾净提升 ≥5 名 —— 严格"天天变好"在这套数据里一天都没有，
   实测最长的连续严格提升只有 3 天，所以口径必须放宽到"过半天数在变好 + 最终确实上去了"。 */
let _starSustainedOnly = false;
let _starFocusOnly = false;                 // 「该关注」= 排名 ≥ STAR_FOCUS_RANK_MIN
let _starBoxOnly = false;                   // 「箱体震荡」筛选（后端 box.osc）
let _sectorBoxRetry = null;                 // 箱体数据未就绪时的短重试
let _starLast = null;

/* 「该关注」的阈值与依据（2026-10-17 实验，判词见 doc/research/2026-10-17_板块排名_前向收益_星空图判词.md）：
   H=5 超额：1-3名 −1.07%(t−2.18) · 4-6名 −0.68%(t−2.20) · 7-10名 −0.53%(t−2.13)
             · **11-15名 +0.88%(t+2.92)** · 16名以后 +0.74%(t+2.87)
   非重叠检验 11 名后 +1.26%(t+2.27)；按板块大小分半两个半边都成立。
   ⇒ 排名 1-10 是**规避**区，≥11 才是唯一有正超额的一段。 */
const STAR_FOCUS_RANK_MIN = 11;

function toggleStarSustained() {
  _starSustainedOnly = !_starSustainedOnly;
  if (_starSustainedOnly) { _starFocusOnly = false; _starBoxOnly = false; }
  if (_starLast) renderSectorStars(_starLast);
}

function toggleStarFocus() {
  _starFocusOnly = !_starFocusOnly;
  if (_starFocusOnly) { _starSustainedOnly = false; _starBoxOnly = false; }
  if (_starLast) renderSectorStars(_starLast);
}

/* 2026-11-28 owner：「板块扫描增加一个扫描：处在箱体内震荡」 */
function toggleStarBox() {
  _starBoxOnly = !_starBoxOnly;
  if (_starBoxOnly) { _starSustainedOnly = false; _starFocusOnly = false; }
  if (_starLast) renderSectorStars(_starLast);
}

/* 猎手/重新生成跑完后调用：数据源 `daily_summary.json` 已被重写，星轨图必须跟着重画。
   只在猎手页可见时画 —— 隐藏容器拿到 0 尺寸，画了也是空白；切回该 tab 时 switchTab
   里本来就会再调一次 `loadSectorStars()`。 */
function refreshSectorStarsIfVisible() {
  const act = document.querySelector(".sidebar-item.active");
  const box = document.getElementById("echSectorStars");
  if (!box || !document.body.contains(box)) return;
  if (act && act.dataset.tab !== "hunter") return;
  loadSectorStars();
  // 猎手跑完也会回写当日 bar（MA5/MA20 随之改变）⇒ 下方「站上5/20日线」小题板一起刷新
  loadSectorMaBreadth();
}

/* 2026-10-23 owner：「运行了 4月8日的选股猎手，星轨图 / 站上5-20日线占比 还是显示最近 10 日」。
   根因：猎手有**自己的日期选择器**（`#hunterDate`），「重新生成」只影响猎手表本体；
   下面两块板块图一直跟**全局日期选择器**（state.date）走。
   这里加一个"猎手日期覆盖"：重新生成历史日时把两块图钉到同一天；
   全局日期一变则覆盖立即作废、回到 state.date（同 `_beaconDateOverride` 的取法）。 */
let _hunterPanelDate = null;        // 由 loadHunterHistory(date) 设置
let _hunterPanelDateGlobal = null;  // 设置时的全局日期快照
/** 猎手表格的「技术标签 / 30m MA5」缓存是按**板块**存的、不含日期 ⇒ 换日期必须清空，
    否则看 4月8日 时拿到的还是今天算好的标签（2026-10-23）。 */
function _clearHunterDayCaches() {
  try {
    Object.keys(hunterTagsCache).forEach(k => delete hunterTagsCache[k]);
  } catch (e) { /* 模块初始化前调用：跳过 */ }
}
function _setHunterPanelDate(d) {
  const nd = d || null;
  if (nd !== _hunterPanelDate) _clearHunterDayCaches();
  _hunterPanelDate = nd;
  _hunterPanelDateGlobal = state.date || null;
}
function _panelDate() {
  if ((state.date || null) !== _hunterPanelDateGlobal) {
    _hunterPanelDateGlobal = state.date || null;      // 全局日期变了 ⇒ 覆盖作废
    if (_hunterPanelDate) _clearHunterDayCaches();
    _hunterPanelDate = null;
  }
  return _hunterPanelDate || state.date || null;
}

/* 板块星轨图（2026-10-28）：加 **60s TTL + 单飞**。
   原来每次 `switchTab("hunter")` 都重拉 `load_sector_constellation`，而这个端点在
   slow_calls 日志里稳定 1.2~3.2s ⇒ 切到猎手页"卡一下"有一半是它付的。
   数据是**日频**（按 `_panelDate()` 取），60s 复用完全够；日期变了 key 不同，自动重拉。 */
let _sectorStarsCache = { key: "", ts: 0, data: null };
let _sectorStarsInflight = false;
async function loadSectorStars(force) {
  const box = document.getElementById("echSectorStars");
  if (!box) return;
  try { await _ensureEcharts(); }   // P2-5：按需加载（原：未加载直接清空丢帧）
  catch (e) { echClear("echSectorStars"); return; }
  const _key = String(_panelDate());
  if (!force && !_sectorStarsInflight && _sectorStarsCache.data
      && _sectorStarsCache.key === _key && Date.now() - _sectorStarsCache.ts < 60000) {
    echGuard("板块星轨图", () => renderSectorStars(_sectorStarsCache.data));
    return;
  }
  if (_sectorStarsInflight) return;                 // 已在飞：别叠
  _sectorStarsInflight = true;
  try {
    const d = await apiCall("load_sector_constellation", 10, _panelDate());
    _sectorStarsCache = { key: _key, ts: Date.now(), data: d };
    echGuard("板块星轨图", () => renderSectorStars(d));
    // 箱体状态由后端后台计算（~10s）：未就绪时 6 秒后强制重取，就绪后停
    if (d && d.box_ready === false) {
      if (!_sectorBoxRetry) {
        _sectorBoxRetry = setTimeout(() => { _sectorBoxRetry = null; loadSectorStars(true); }, 6000);
      }
    } else if (_sectorBoxRetry) {
      clearTimeout(_sectorBoxRetry); _sectorBoxRetry = null;
    }
  } catch (e) {
    console.error("[图表] 板块星轨图 取数失败：", e);
    echClear("echSectorStars");
    const n = document.getElementById("sectorStarsNote");
    if (n) n.textContent = `取数失败：${e.message}`;
  } finally {
    _sectorStarsInflight = false;
  }
}

/* 板块总市值排名（2026-12-05 owner：「选股猎手增加一个表格，列出各个板块的市值，
   从高到低排名；板块个股有变化可以动态刷新」）。
   数据 = 后端 `load_board_mktcap`（SWR：300s 服务周期；概念表 mtime 一变立即视为过期、
   后台单飞重算 ⇒ 板块成分增减无需重启 GUI，下一拍自动反映）。
   口径：总市值 = 板块成分股腾讯快照 f[45] 求和（亿元，代码去重）；指数/机构板块不参与。 */
let _bmInflight = false;
let _bmRetry = null;
function _fmtCap(v) {
  const x = Number(v) || 0;
  return x >= 10000 ? (x / 10000).toFixed(2) + " 万亿" : Math.round(x).toLocaleString("zh-CN") + " 亿";
}
async function boardMktcapTick(force) {
  const el = document.getElementById("boardMktcapBody");
  if (!el || _bmInflight) return;
  if (!force && document.hidden) return;
  _bmInflight = true;
  try {
    const d = await apiCall("load_board_mktcap");
    renderBoardMktcap(d);
    if (d && d.pending && !_bmRetry) {          // 首次计算未就绪：5s 后补一拍
      _bmRetry = setTimeout(() => { _bmRetry = null; boardMktcapTick(true); }, 5000);
    }
  } catch (e) { /* 保留旧表，下一拍再试 */ }
  finally { _bmInflight = false; }
}
function renderBoardMktcap(d) {
  const el = document.getElementById("boardMktcapBody");
  if (!el) return;
  const rows = (d && d.rows) || [];
  if (!rows.length) {
    el.innerHTML = (d && d.pending)
      ? '<div class="empty">首次计算中…（读概念表 + 3200 只快照，约几秒）</div>'
      : '<div class="empty">暂无数据</div>';
    return;
  }
  const tot = rows.reduce((s, r) => s + (Number(r.mktcap) || 0), 0) || 1;
  el.innerHTML = `<table>
    <thead><tr><th>#</th><th>板块</th><th class="num">成分</th><th class="num">总市值</th>
      <th class="num" title="该板块市值 / 全部板块市值之和（板块可重叠，仅供参考）">市值占比</th>
      <th class="num" title="流通市值 = 成分股流通市值之和">流通市值</th></tr></thead><tbody>` +
    rows.map((r, i) => `<tr><td>${i + 1}</td><td>${esc(r.board)}</td><td class="num">${r.n}</td>
      <td class="num" title="总市值 ${Math.round(Number(r.mktcap) || 0).toLocaleString("zh-CN")} 亿元">${_fmtCap(r.mktcap)}</td>
      <td class="num cell-dim">${((Number(r.mktcap) || 0) / tot * 100).toFixed(1)}%</td>
      <td class="num cell-dim">${_fmtCap(r.float_mktcap)}</td></tr>`).join("") +
    `</tbody></table><div class="cell-dim" style="font-size:11px;margin-top:4px">` +
    `按总市值降序 · 快照 ${esc((d && d.ts) || "")} · 板块成分随概念表更新自动重算（改动后下一拍生效）</div>`;
}
setInterval(boardMktcapTick, 60000);

function renderSectorStars(d) {
  const noteEl = document.getElementById("sectorStarsNote");
  const tblEl = document.getElementById("sectorStarsTable");
  if (!d || !d.available) {
    echClear("echSectorStars");
    if (noteEl) noteEl.textContent = (d && d.error) || "无板块排名记录";
    if (tblEl) tblEl.innerHTML = "";
    return;
  }
  _starLast = d;
  const ymds = d.dates.map(x => x.ymd);
  const labels = d.dates.map(x => x.label);
  // 两个筛选互斥：连续提升 / 该关注（排名 ≥11）。开启时只画命中的板块，其余整条隐藏。
  const sust = d.sectors.filter(s => s.sustained);
  const focus = d.sectors.filter(s => (s.last_rank || 0) >= STAR_FOCUS_RANK_MIN);
  const boxHit = d.sectors.filter(s => s.box && s.box.osc);
  const shownSecs = _starBoxOnly ? boxHit
    : (_starSustainedOnly ? sust : (_starFocusOnly ? focus : d.sectors));
  const _sbtn = document.getElementById("oscSustainedBtn");
  if (_sbtn) {
    _sbtn.textContent = `📈 连续提升 (${sust.length})`;
    _sbtn.classList.toggle("primary", _starSustainedOnly);
  }
  const _fbtn = document.getElementById("oscFocusBtn");
  if (_fbtn) {
    _fbtn.textContent = `🔍 该关注 (${focus.length})`;
    _fbtn.classList.toggle("primary", _starFocusOnly);
  }
  const _bbtn = document.getElementById("oscBoxBtn");
  if (_bbtn) {
    _bbtn.textContent = d.box_ready === false
      ? "📦 箱体震荡 (计算中…)" : `📦 箱体震荡 (${boxHit.length})`;
    _bbtn.classList.toggle("primary", _starBoxOnly);
  }
  const maxS = Math.max(1e-9, d.max_score || 1);
  // 面积编码：size ∝ √score（面积≈得分），最小 8px 满足标记下限
  const sizeOf = (s, isHl) => (isHl ? 8 + 10 * Math.sqrt(Math.max(0, s) / maxS) : 8);
  const at = (sec, xi) => sec.points.find(q => q.ymd === ymds[xi]) || null;
  // 2026-11-04 owner：「当日有排名上升的板块都用彩色进行显示」。
  //   口径 = 窗口**最后一日 vs 前一日**的名次（严格变好才算；任一天没上榜就不算 ——
  //   用 points 按日期取，而不是拿"倒数第二个点"，避免把落榜后重新上榜当成上升）。
  //   筛选模式（连续提升/该关注）下同样按"命中集合里谁今天在升"着色。
  const _xiLast = ymds.length - 1;
  const _xiPrev = ymds.length - 2;
  const rose = _xiPrev >= 0 ? shownSecs.map(s => {
    const a = at(s, _xiPrev), b = at(s, _xiLast);
    return (a && b && b.rank < a.rank) ? { s, up: a.rank - b.rank } : null;
  }).filter(Boolean) : [];
  const roseSet = new Set(rose.map(r => r.s.name));
  const roseUp = new Map(rose.map(r => [r.s.name, r.up]));

  /* 2026-11-08 owner：「贡献度的显示要在图中的板块右侧显示」。
     选中板块（点线/星/表格名字）⇒ 它的**末端直标**展开成多行：
        电力 ↑9
        电力运营 +128
        智能电网-用户侧 +9
        虚拟电厂 +2
     Top3 按「较前一日得分变化」排序；数据还没到时先只显示板块名。 */
  const _starCd = (_starContribCache.data && _starContribCache.data.board === _starSelBoard)
    ? _starContribCache.data : null;
  const _contribLabel = (name) => {
    if (!_starSelBoard || name !== _starSelBoard) return null;
    const days = (_starCd && _starCd.days) || [];
    if (!days.length) return name;
    const last = days[days.length - 1];
    const prev = days.length >= 2 ? days[days.length - 2] : null;
    const pm = new Map(((prev && prev.subs) || []).map(x => [x["细分"], x]));
    const rows = (last.subs || []).map(x => {
      const p = pm.get(x["细分"]);
      return { sub: x["细分"], s: x["得分和"],
               d: p ? +(x["得分和"] - (p["得分和"] || 0)).toFixed(1) : null };
    }).sort((a, b) => ((b.d == null ? -1e9 : b.d) - (a.d == null ? -1e9 : a.d)) || (b.s - a.s)).slice(0, 3);
    const rk = prev ? (prev.rank - last.rank) : 0;
    const head = name + (rk > 0 ? ` ↑${rk}` : (rk < 0 ? ` ↓${-rk}` : " —"));
    if (!rows.length) return head;
    return head + "\n" + rows.map(r => `${r.sub} ${r.d == null ? "—" : (r.d > 0 ? "+" + r.d : r.d)}`).join("\n");
  };

  const mk = (sec, color, isHl) => ({
    name: sec.name,
    type: "line",
    data: ymds.map((ymd, xi) => {
      const p = at(sec, xi);
      if (!p) return null;                       // 当天未上榜 ⇒ 断开轨迹（不连假线）
      return {
        value: [xi, p.rank],
        symbolSize: sizeOf(p.score, isHl),
        itemStyle: { color, borderColor: "#fff", borderWidth: 1 },
      };
    }),
    connectNulls: false,
    showSymbol: true,
    symbol: "circle",
    // 2026-10-17 owner：日与日之间**用曲线**（原来直线）。0.4 的张力不会过冲太夸张，
    // 又足以让轨迹读成"走势"而不是折线；`smoothMonotone` 会给最小值/最大值那行保形，
    // 但对**排名**这种 1..N 的离散量反而会让"掉出名次又回来"被画平 ⇒ 不用它。
    smooth: 0.4,
    lineStyle: { color, width: isHl ? 2 : 1, opacity: isHl ? 1 : 0.5 },
    itemStyle: { color },
    emphasis: { focus: "series", lineStyle: { width: isHl ? 3 : 2 } },
    // 2026-10-17 owner：「显示不全，需要显示全」⇒ **所有板块**都在末端直标。
    // 25 个板块五天全在榜 ⇒ 末日名次互不相同 ⇒ 右端标签各占一行、不会重叠。
    // 高亮的用正文墨色加粗，其余用灰色小字（保持层级，但仍能认出是谁）。
    endLabel: (() => {
      const _txt = _contribLabel(sec.name);
      const _multi = !!_txt && _txt.includes("\n");
      const _up = roseUp.get(sec.name) || 0;
      // 2026-11-08：上升的板块直标带上 ↑名次（速度），颜色与线色同档
      const _plain = isHl && _up ? `${sec.name} ↑${_up}` : sec.name;
      return { show: true, formatter: _txt || _plain,
               color: _multi ? "#1f2937" : (isHl ? starRiseColor(_up) : "#9ca3af"),
               fontSize: _multi ? 10 : (isHl ? 11 : 10),
               fontWeight: (_multi || isHl) ? 600 : 400,
               distance: 8, align: "left", lineHeight: 14,
               ...(_multi ? { backgroundColor: "rgba(255,255,255,.96)",
                              borderColor: "#d3d9e3", borderWidth: 1, borderRadius: 4,
                              padding: [3, 6] } : {}) };
    })(),
    z: isHl ? 3 : 1,
  });

  const series = shownSecs.map(s => {
    const isRose = roseSet.has(s.name);
    return mk(s, isRose ? starRiseColor(roseUp.get(s.name) || 0) : SECTOR_STAR_MUTED, isRose);
  });

  echRender("echSectorStars", {
    backgroundColor: "transparent",
    textStyle: { color: "#6b7280" },
    // 图例只列**当日上升**的板块（红），其余灰星不进图例；上升可能 10+ 个 ⇒ 可滚动单行
    legend: {
      show: rose.length > 0,
      type: "scroll", width: "84%",
      data: rose.map(r => r.s.name), top: 0, itemWidth: 14, itemHeight: 8,
      textStyle: { color: "#6b7280", fontSize: 11 }, icon: "roundRect",
      inactiveColor: "#c9ced8",
    },
    // 右边距留给**全部**板块的末端直标（最长 5 个汉字 ≈ 60px）+ 一点余量
    // 右侧余量：选中板块的贡献度标签是多行，要比平时宽（2026-11-08）
    grid: { left: 56, right: _starSelBoard ? 260 : 150, top: 34, bottom: 30 },
    tooltip: {
      trigger: "axis",
      backgroundColor: "#ffffff", borderColor: "#d3d9e3", borderWidth: 1,
      textStyle: { color: "#1f2937", fontSize: 12 },
      extraCssText: "box-shadow:0 6px 18px rgba(40,60,90,.14);",
      axisPointer: { type: "line", lineStyle: { color: "#9ca3af", type: "dashed" } },
      formatter: params => {
        const xi = (params && params[0] && params[0].dataIndex) || 0;
        const rows = shownSecs
          .map(s => { const p = at(s, xi); return p ? { s, p } : null; })
          .filter(Boolean).sort((a, b) => a.p.rank - b.p.rank);
        let out = `<b>${esc(labels[xi])}</b>`
          + `<span style="color:#6b7280;font-size:11px">　${rows.length} 个板块上榜</span>`;
        rows.slice(0, 8).forEach(({ s, p }) => {
          const isRose = roseSet.has(s.name);
          const _uc = starRiseColor(roseUp.get(s.name) || 0);
          const dot = `<span style="color:${isRose ? _uc : SECTOR_STAR_MUTED}">●</span>`;
          const up = isRose ? ` <span style="color:${starRiseColor(roseUp.get(s.name) || 0)};font-size:11px">↑${roseUp.get(s.name)}</span>` : "";
          out += `<br>${dot} ${esc(s.name)}　<b>#${p.rank}</b>${up}　`
            + `${p.score.toFixed(2)} 分　涨停 ${p.lu}`;
        });
        if (rows.length > 8) {
          out += `<br><span style="color:#9ca3af;font-size:11px">…及其余 ${rows.length - 8} 个</span>`;
        }
        return out;
      },
    },
    xAxis: {
      type: "category", data: labels, boundaryGap: true,
      axisLine: { lineStyle: { color: "#d3d9e3" } },
      axisTick: { show: false },
      axisLabel: { color: "#6b7280", fontSize: 11 },
    },
    yAxis: {
      // ⚠️ 上下各留 1 个名次的余量（0 … max+1），刻度才是整数 1..N —— 用 0.5 起始会让刻度落在
      //    0.5/1.5/2.5…，整数过滤把它们全滤掉、纵轴一个数字都不显示。
      type: "value", inverse: true, min: 0, max: (d.max_rank || 1) + 1, interval: 1,
      // 轴名不画：面板副标题已写「位置＝当日排名」；`nameLocation:end` 会压在最后一个刻度上。
      axisLine: { show: false }, axisTick: { show: false },
      splitLine: { lineStyle: { color: "#eef1f6" } },
      axisLabel: {
        color: "#9ca3af", fontSize: 10,
        formatter: v => (v >= 1 && v <= (d.max_rank || 1) ? v : ""),
      },
    },
    series,
  });

  if (noteEl) {
    const moved = d.sectors.filter(s => s.days >= 2)
      .sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta)).slice(0, 3)
      .map(s => `${esc(s.name)} ${s.delta > 0 ? "+" : ""}${s.delta}`).join(" · ");
    // 三种模式都要说明红线含义；上升名单只在这里列（图例可滚动，但文字版更好抄）
    const roseTxt = rose.length
      ? rose.map(r => `<span style="color:${starRiseColor(r.up)}">${esc(r.s.name)} <b>↑${r.up}</b></span>`).join(" · ")
      : "无";
    const roseNote = `<b>当日排名上升</b>的 <b>${rose.length}</b> 个按<b>上升速度</b>着色直标：`
      + `<span style="color:${SECTOR_STAR_ROSE}">■ 红 ↑1~${STAR_RISE_MID_MIN - 1}</span> · `
      + `<span style="color:${SECTOR_STAR_RISE_MID}">■ 橙 ↑${STAR_RISE_MID_MIN}~${STAR_RISE_FAST_MIN - 1}</span> · `
      + `<span style="color:${SECTOR_STAR_RISE_FAST}">■ 品红 ↑≥${STAR_RISE_FAST_MIN}</span>，其余灰星。`
      + (rose.length ? `<br><span class="cell-dim">上升：${roseTxt}</span>` : "");
    let line;
    if (_starSustainedOnly) {
      line = `● <b>只看连续提升</b>：${sust.length} 个板块（口径：${d.dates.length} 日里至少 `
        + `${Math.ceil(d.dates.length / 2)} 天名次变好、且净提升 ≥ 5 名）—— `
        + (sust.map(s => `${esc(s.name)} <b>+${s.delta}</b>（改善 ${s.ups} 天）`).join(" · ") || "无")
        + `<br>${roseNote}`
        + `<br><span class="cell-dim">⚠ 实验结论：这条轨迹**没有**前瞻增量（前进 vs 不变 t&lt;1），仅作观察。</span>`;
    } else if (_starBoxOnly) {
      line = `● <b>只看箱体震荡</b>：${boxHit.length} 个板块`
        + (boxHit.length ? "—— " + boxHit.map(s => {
            const b = s.box || {};
            return `${esc(s.name)}（位置 ${b.pos}% · 振幅 ${b.amp}% · 斜率 ${b.slope}%/日）`;
          }).join(" · ") : "（当前没有板块满足）")
        + `<br><span class="cell-dim">口径：板块等权指数 <b>前 30 日</b>箱体振幅 ≤20%、`
        + `日斜率 ≤0.2%、<b>最近 10 日未突破</b>箱体（上下各 1% 缓冲）、现价位于箱体中部 8%~92%。`
        + `「位置」= 现价在箱体内的分位（0=下沿，100=上沿）。仅描述形态，不是买卖信号。</span>`
        + `<br>${roseNote}`;
    } else if (_starFocusOnly) {
      // 依据直接写在这儿 —— 这个按钮的意义就是"照实验结论筛"，必须让人看见凭什么
      line = `● <b>该关注</b>：${focus.length} 个板块（最新排名 ≥ ${STAR_FOCUS_RANK_MIN} 名）—— `
        + (focus.map(s => `${esc(s.name)} <b>#${s.last_rank}</b>${s.delta != null ? `（${d.dates.length}日 ${s.delta > 0 ? "+" : ""}${s.delta}）` : ""}`).join(" · ") || "无")
        + `<br>📊 <b>依据</b>（2026-10-17 实验：60 个交易日 · 板块内等权 · 已去大盘 beta · 持有 5 日）：`
        + `排名 <b>1-3 名 −1.07%</b>(t−2.18) · <b>4-6 名 −0.68%</b>(t−2.20) · <b>7-10 名 −0.53%</b>(t−2.13) `
        + `⇒ 追前面的会跑输；<b>11-15 名 +0.88%</b>(t+2.92)、16 名以后 +0.74%(t+2.87) ⇒ 只有这一段有正超额。`
        + `非重叠检验 +1.26%(t2.27)，按板块大小分半两个半边都成立。`
        + `<br><span class="cell-dim">⚠ 这是<b>相对</b>优势：样本期大盘下行，三档绝对收益全为负（−0.8%~−2.3%）。`
        + `这张图只选板块、不择时；且样本仅 60 天单一 regime，别当铁律。</span>`
        + `<br>${roseNote}`;
    } else {
      line = `● 图上共 <b>${d.sectors.length}</b> 个板块（<b>全部</b>已画出）：${roseNote}`
        + `<br>星越大＝当日平均分越高（面积≈得分）。　近 ${d.dates.length} 日变动最大：${moved || "—"}`;
    }
    noteEl.innerHTML = line + `<br>⚠ ${esc(d.note || "")}`;
  }
  if (tblEl) {
    // 表格视图（无障碍兜底）：行=板块，列=日期，格子=当日名次/分数
    // 2026-10-17 owner：「只显示部分，需要显示全部」⇒ 表格列出**全部**板块（原来截前 12）。
    // 外层给了 max-height + 滚动，所以列全不会把面板撑爆。
    const rows = shownSecs.map(s => `<tr>
      <td><a href="javascript:void(0)" style="color:inherit;text-decoration:underline dotted"
             onclick='selectStarBoard(${JSON.stringify(s.name)})'>${esc(s.name)}</a></td>
      <td class="num" title="${s.box ? esc(`箱体位置 ${s.box.pos}% · 振幅 ${s.box.amp}% · 斜率 ${s.box.slope}%/日 · 距上沿 ${s.box.up_dist}% / 下沿 ${s.box.dn_dist}%`) : "箱体计算中"}">${
        s.box ? `${s.box.osc ? "📦 " : ""}${s.box.pos}%｜${s.box.amp}%` : "—"
      }</td>
      ${ymds.map((ymd, xi) => {
        const p = at(s, xi);
        return `<td class="num">${p ? `#${p.rank} <span class="cell-dim">${p.score.toFixed(1)}</span>` : "—"}</td>`;
      }).join("")}
      <td class="num">${s.delta == null ? "—" : (s.delta > 0 ? "+" : "") + s.delta}</td>
    </tr>`).join("");
    tblEl.innerHTML = `<table><thead><tr><th>板块</th><th class="num">箱体</th>`
      + labels.map(l => `<th class="num">${esc(l)}</th>`).join("")
      + `<th class="num">五日变化</th></tr></thead><tbody>${rows}</tbody></table>`;
  }
  // 2026-11-08 owner：「大板块（如电力）排名上升时，要看各个二级板块的贡献度」
  // ⇒ 点图上的板块（线/星/末端标签）选中它，下方面板列细分明细 + 与前一日相比的 Δ。
  try {
    const _inst = echInstances["echSectorStars"];
    if (_inst) {
      _inst.off("click");
      _inst.on("click", p => {
        const nm = (p && (p.seriesName || (p.series && p.series.name))) || "";
        if (!nm) return;
        // 2026-11-08 owner：「点击具体板块时，贡献度显示在弹出来的框中」
        const _ev = (p && p.event && (p.event.event || p.event)) || null;
        const _x = (_ev && _ev.clientX) || (p && p.event && p.event.zrX) || 120;
        const _y = (_ev && _ev.clientY) || (p && p.event && p.event.zrY) || 120;
        selectStarBoard(nm);
        showStarContribPop(nm, _x, _y);
      });
    }
  } catch (e) { /* 绑定失败不影响图 */ }
  // 2026-11-08：下拉里列出**当前画出的**板块（选中即弹浮层，不依赖点图命中）
  try {
    const _sel = document.getElementById("starBoardSel");
    if (_sel) {
      const _cur = _sel.value;
      const _names = shownSecs.map(s => s.name);
      _sel.innerHTML = `<option value="">🔎 看板块细分贡献…</option>`
        + _names.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
      if (_cur && _names.includes(_cur)) _sel.value = _cur;
    }
  } catch (e) { /* 下拉失败不影响图 */ }
  const _contribEl = document.getElementById("sectorContrib");
  if (_starSelBoard) {
    renderSectorContrib(_starContribCache.data);
  } else if (_contribEl && !_contribEl.innerHTML.trim()) {
    _contribEl.innerHTML = `<div class="cell-dim" style="font-size:11px">`
      + `点击图上的板块（线/星/下方表格里的名字）→ <b>右侧标签会展开成「板块 ↑名次 + Top3 细分贡献」</b>，`
      + `这里同时列出完整明细（谁在带动排名变化）</div>`;
  }
}

/* ---- 2026-11-08：星轨图「板块 → 二级细分贡献度」 ----
   数据 = 后端 `load_sector_contrib(board, 10, date)`，取 daily_summary.json 的 `细分明细`
   （2026-11-08 起猎手每次运行写入；历史 10 个交易日已由
   scripts/backfill_sector_subdetail.py 回填）。
   ⚠️ 一只票可同时属于多个细分 ⇒ 各细分「股票数」之和 ≥ 板块股票数，别当互斥拆分加总。 */
let _starSelBoard = "", _starContribCache = { key: "", ts: 0, data: null }, _starContribInflight = false;

function selectStarBoard(name) {
  if (!name) return;
  _starSelBoard = name;
  loadSectorContrib(name);
}

/* 下拉选择入口：在**下拉框下方**弹浮层（不依赖图上点击命中） */
function selectStarBoardFromSel(name) {
  if (!name) return;
  selectStarBoard(name);
  const sel = document.getElementById("starBoardSel");
  const r = sel ? sel.getBoundingClientRect() : { left: 120, bottom: 120 };
  showStarContribPop(name, r.left, r.bottom + 6);
}

async function loadSectorContrib(name) {
  const el = document.getElementById("sectorContrib");
  if (!el) return;
  if (_starContribInflight) return;
  _starContribInflight = true;
  const _key = `${name}|${String(_panelDate())}`;
  try {
    if (_starContribCache.key === _key && _starContribCache.data
        && Date.now() - _starContribCache.ts < 60000) {
      renderSectorContrib(_starContribCache.data);
      return;
    }
    el.innerHTML = `<div class="cell-dim" style="font-size:11px">${esc(name)} 细分贡献加载中…</div>`;
    const d = await apiCall("load_sector_contrib", name, 10, _panelDate());
    _starContribCache = { key: _key, ts: Date.now(), data: d };
    if (_starSelBoard === name) {
      renderSectorContrib(d);
      if (_starLast) echGuard("板块星轨图", () => renderSectorStars(_starLast));   // 右侧标签展开
      if (_starPopEl && _starSelBoard === name) _fillStarPop(name, d);  // 弹出框填充（node 在 = 打开中）
    }
  } catch (e) {
    el.innerHTML = `<span class="down" style="font-size:11px">取数失败：${esc(e.message || e)}</span>`;
  } finally {
    _starContribInflight = false;
  }
}

/* 2026-11-08 owner：「点击具体板块时，贡献度显示在弹出来的框中」 ⇒ 点击图上的板块
   在鼠标旁弹出浮层（不依赖图下方面板是否可见）。内容 = _contribHtml(d)。
   关闭：× / Esc / 点空白处。 */
let _starPopEl = null, _starPopXY = { x: 0, y: 0 }, _starPopBound = false;

function _ensureStarPop() {
  if (_starPopEl && document.body.contains(_starPopEl)) return _starPopEl;
  const el = document.createElement("div");
  el.id = "starContribPop";
  // ⚠️ 2026-11-08 owner 报「取消后仍有窗口残影」：WebView2 对 position:fixed 的浮层
  //    只设 display:none 时，被盖住的画布区域不一定重绘 ⇒ 屏幕上残留旧画面。
  //    对策 = 关闭时**把节点整个移除**（DOM 删除会强制那块区域重绘），打开时再建。
  el.style.cssText = "position:fixed;z-index:9600;min-width:320px;max-width:470px;"
    + "background:#fff;border:1px solid #d3d9e3;border-radius:8px;"
    + "box-shadow:0 10px 28px rgba(40,60,90,.20);padding:10px 12px;font-size:12px;color:#1f2937;"
    + "transform:translateZ(0);";
  el.addEventListener("mousedown", e => e.stopPropagation());
  document.body.appendChild(el);
  _starPopEl = el;
  if (!_starPopBound) {
    _starPopBound = true;
    document.addEventListener("mousedown", e => {
      if (_starPopEl && !_starPopEl.contains(e.target)) hideStarContribPop();
    }, true);
    document.addEventListener("keydown", e => {
      if (e.key === "Escape") hideStarContribPop();
    });
  }
  return el;
}

/* 关闭 = 移除节点（强制重绘）+ 收起右侧多行标签（否则图上会留下展开的贡献度文字）。 */
function hideStarContribPop() {
  if (_starPopEl) {
    try { _starPopEl.remove(); } catch (e) { /* 忽略 */ }
    _starPopEl = null;
  }
  if (_starSelBoard) {
    _starSelBoard = "";
    if (_starLast) echGuard("板块星轨图", () => renderSectorStars(_starLast));
  }
}

function _placeStarPop(x, y) {
  const el = _ensureStarPop();
  _starPopXY = { x: x || 0, y: y || 0 };
  el.style.left = "0px";
  el.style.top = "0px";
  const w = el.offsetWidth, h = el.offsetHeight;
  const left = Math.max(8, Math.min((x || 0) + 14, window.innerWidth - w - 8));
  const top = Math.max(8, Math.min((y || 0) + 14, window.innerHeight - h - 8));
  el.style.left = left + "px";
  el.style.top = top + "px";
}

function _starPopHead(name) {
  return `<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">`
    + `<b>${esc(name)}</b><span class="cell-dim" style="font-size:11px">二级细分贡献</span>`
    + `<span style="margin-left:auto;cursor:pointer;color:#6b7280;font-size:14px;line-height:1"`
    + ` onclick="hideStarContribPop()" title="关闭">×</span></div>`;
}

function _fillStarPop(name, d) {
  const el = _ensureStarPop();
  el.innerHTML = _starPopHead(name) + _contribHtml(d);
  _placeStarPop(_starPopXY.x, _starPopXY.y);      // 内容尺寸变了，重新夹位置
}

function showStarContribPop(name, x, y) {
  if (!name) return;
  const el = _ensureStarPop();
  el.innerHTML = _starPopHead(name) + `<div class="cell-dim" style="font-size:11px">加载中…</div>`;
  _placeStarPop(x, y);
  const _key = `${name}|${String(_panelDate())}`;
  if (_starContribCache.key === _key && _starContribCache.data) {
    _fillStarPop(name, _starContribCache.data);
  }
}

/* 贡献度正文（面板与浮层共用） */
function _contribHtml(d) {
  if (!d || !d.available) {
    return d && d.board
      ? `<div class="cell-dim" style="font-size:11px">${esc(d.board)}：${esc(d.error || "无拆解数据")}</div>`
      : `<div class="cell-dim" style="font-size:11px">无拆解数据</div>`;
  }
  const days = d.days || [];
  if (!days.length) return `<div class="cell-dim" style="font-size:11px">没有记录</div>`;
  const last = days[days.length - 1];
  const prev = days.length >= 2 ? days[days.length - 2] : null;
  const prevMap = new Map(((prev && prev.subs) || []).map(x => [x["细分"], x]));
  if (!(last.subs || []).length) {
    return `<div class="cell-dim" style="font-size:11px">`
      + `<b>${esc(d.board)}</b> · ${esc(last.date)} 排名 <b>#${last.rank}</b>：`
      + `这一天还没有细分明细（2026-11-08 起才会写入，更早的日期需跑回填脚本）</div>`;
  }
  const rows = (last.subs || []).map(x => {
    const p = prevMap.get(x["细分"]);
    return {
      sub: x["细分"], n: x["股票数"], score: x["得分和"], lu: x["涨停数"],
      top: x["个股"] || [],          // 2026-11-08：该细分下贡献最大的个股（≤10 只，后端已排序）
      dScore: p ? +(x["得分和"] - (p["得分和"] || 0)).toFixed(1) : null,
      dN: p ? (x["股票数"] - (p["股票数"] || 0)) : null,
    };
  }).sort((a, b) => ((b.dScore == null ? -1e9 : b.dScore) - (a.dScore == null ? -1e9 : a.dScore))
                    || (b.score - a.score));
  const rankDelta = prev ? (prev.rank - last.rank) : null;
  const _rankTxt = rankDelta == null ? "" :
    (rankDelta > 0 ? `<span class="up">↑${rankDelta}</span>` :
     rankDelta < 0 ? `<span class="down">↓${-rankDelta}</span>` : `<span class="cell-dim">持平</span>`);
  // 2026-11-08 owner：「二级板块贡献基础上再进一步：显示二级板块下贡献度大的个股，每个细分 ≤10 只」
  // ⇒ 每个细分一行，**点击展开**该细分下得分最高的个股（后端已截断到 10 只并按得分排序）；
  //    默认展开第一行（当日贡献最大的细分），其余收起，避免 12×10 行把浮层撑爆。
  const body = rows.slice(0, 12).map((r, i) => {
    const dTxt = r.dScore == null ? `<span class="cell-dim">—</span>` :
      (r.dScore > 0 ? `<span class="up">+${r.dScore}</span>` :
       r.dScore < 0 ? `<span class="down">${r.dScore}</span>` : `<span class="cell-dim">0</span>`);
    const nTxt = r.dN == null ? "" : (r.dN > 0 ? ` <span class="up">+${r.dN}</span>` : (r.dN < 0 ? ` <span class="down">${r.dN}</span>` : ""));
    const _st = r.top || [];
    const _open = i === 0 && _st.length > 0;
    const _caret = _st.length
      ? `<span class="sub-caret" style="display:inline-block;width:12px;color:#6b7280">${_open ? "▾" : "▸"}</span>`
      : `<span style="display:inline-block;width:12px"></span>`;
    const _row = `<tr class="sub-row"${_st.length ? ' style="cursor:pointer" onclick="toggleSubStocks(this)" title="点击展开该细分下贡献最大的个股（≤10 只）"' : ""}>`
      + `<td>${_caret}${esc(r.sub)}</td><td class="num">${r.n}${nTxt}</td>`
      + `<td class="num">${r.score.toFixed(1)}</td><td class="num">${r.lu}</td>`
      + `<td class="num">${dTxt}</td></tr>`;
    if (!_st.length) return _row;
    const _stocks = _st.slice(0, 10).map(x => {
      const nm = esc(x["名称"] || x["代码"] || "?");
      const cd = esc(x["代码"] || "");
      const sc = Number(x["得分"] || 0);
      return `<span class="prof-chip" style="display:inline-block;margin:1px 5px 1px 0">`
        + `${nm}<span class="cell-dim">(${cd})</span> <b>${Number.isInteger(sc) ? sc : sc.toFixed(1)}</b>`
        + `${Number(x["涨停"] || 0) ? ' <span class="up">涨停</span>' : ""}</span>`;
    }).join("");
    return _row + `<tr class="sub-stock-row" style="display:${_open ? "table-row" : "none"}">`
      + `<td colspan="5" style="padding:4px 0 6px 18px;background:rgba(110,118,129,.06)">`
      + `<div class="cell-dim" style="font-size:10px;margin-bottom:2px">该细分贡献最大的个股（按得分，最多 10 只）：</div>`
      + _stocks + `</td></tr>`;
  }).join("");
  return `<div style="font-size:12px;margin-bottom:4px">`
    + `<b>${esc(d.board)}</b> · ${esc(last.date)} 排名 <b>#${last.rank}</b> ${_rankTxt}`
    + `<span class="cell-dim" style="font-size:11px"> · 平均分 ${last.score.toFixed(2)} · 涨停 ${last.lu} · 股票 ${last.n}`
    + `${prev ? ` · Δ对比 ${esc(prev.date)}` : " · 无前一日可比"}</span></div>`
    + `<div style="max-height:260px;overflow:auto"><table><thead><tr>`
    + `<th>二级细分</th><th class="num">股票数</th><th class="num">得分和</th>`
    + `<th class="num">涨停</th><th class="num">Δ得分</th></tr></thead><tbody>${body}</tbody></table></div>`
    + `<div class="cell-dim" style="font-size:10px;margin-top:4px">`
    + `按「较前一日得分变化」排序；一只票可同属多个细分 ⇒ 各细分之和 ≥ 板块股票数</div>`;
}

/* 2026-11-08：点细分行展开/收起「该细分下的个股」。 */
function toggleSubStocks(tr) {
  try {
    const next = tr && tr.nextElementSibling;
    if (!next || !next.classList.contains("sub-stock-row")) return;
    const open = next.style.display !== "none";
    next.style.display = open ? "none" : "table-row";
    const c = tr.querySelector(".sub-caret");
    if (c) c.textContent = open ? "▸" : "▾";
  } catch (e) { /* 忽略 */ }
}

function renderSectorContrib(d) {
  const el = document.getElementById("sectorContrib");
  if (!el) return;
  if (!d || !d.available) {
    el.innerHTML = d && d.board
      ? `<div class="cell-dim" style="font-size:11px">${esc(d.board)}：${esc(d.error || "无拆解数据")}</div>`
      : "";
    return;
  }
  el.innerHTML = _contribHtml(d);
}

/* ---- 板块「站上5日线 / 20日线」成分股占比（2026-10-20 owner：星空图下方多坐标轴）----
   一个 ECharts 实例里每个板块一个 grid（小多图），**共享 0~100 的 y 尺度** ⇒ 格子之间能直接
   对读"哪个板块在走强/走弱"，这比 25 张各自缩放的小图有意义得多。
   数据 = 后端 `load_sector_ma_breadth`（全池日线缓存后台扫一次 ≈6s，磁盘缓存按数据日复用；
   首次 `warming`，3s 短轮询）。与上方星轨图**同截止日、同窗口、同板块顺序**。 */
const SECMA_5 = "#388bfd";      // 站上5日线（蓝；dataviz 校验 dark：与橙 ΔE 32.1/35.6 全项过）
const SECMA_20 = "#e3b341";     // 站上20日线（琥珀）
const SECMA_CONV = "#a371f7";   // 均线粘合占比（紫；右轴 0-50%）—— 2026-10-23 owner
const SECMA_WM = "#ff7b72";     // 周线 MACD 红柱占比（红；2026-11-01 owner）
const SECMA_BULL = "#2dd4bf";   // 日线多头占比（青；2026-11-04 owner）
let sectorMaInst = null, sectorMaNode = null, sectorMaSig = "";
// 2026-11-29 owner：板块指标拓展到近两年 + 滚轮缩放。窗口由按钮切换，默认 2 年。
let sectorMaDays = 250;   // 2026-11-29：默认近1年（2年太密，按钮可切）
// 2026-11-29 owner：双击某格 → 单独最大化；再双击还原
let sectorMaExpanded = null;
function setSectorMaDays(n) {
  sectorMaDays = (n === 500) ? 500 : (n === 250) ? 250 : (n === 60) ? 60 : (n === 20) ? 20 : 10;
  sectorMaSig = "";
  loadSectorMaBreadth(true);
}
let sectorMaData = null, sectorMaTimer = null, sectorMaInflight = false, sectorMaPending = false;
let sectorMaAppliedDays = null;      // 记住上次渲染用的窗口：切窗口时把 dataZoom 复位
// 板块「资金结构」快照（涨停家数 / 连板高度 / 成交额占比变化）—— 描述性，非信号
const SECTOR_STRUCT_TTL_MS = 300000;
let _sectorStruct = null, _sectorStructTs = 0, _sectorStructInflight = false;
async function loadSectorStructure(force) {
  const now = Date.now();
  if (!force && _sectorStruct && now - _sectorStructTs < SECTOR_STRUCT_TTL_MS) return;
  if (_sectorStructInflight) return;
  _sectorStructInflight = true;
  try {
    const d = await apiCall("load_sector_structure");
    _sectorStruct = d || null;
    _sectorStructTs = Date.now();
    if (sectorMaData) renderSectorMaBreadth(sectorMaData);
    if (d && d.warming) setTimeout(() => loadSectorStructure(true), 8000);
  } catch (e) { /* 静默 */ }
  finally { _sectorStructInflight = false; }
}

// 窗口宽度变化 ⇒ 列数/格子尺寸都变，必须**重算布局**（不是单纯 resize）。
// 抽稀后重画；数据没变时 setOption 很便宜（25 格 × 2 条线）。
let _sectorMaResizeTimer = null;
window.addEventListener("resize", () => {
  if (_sectorMaResizeTimer) clearTimeout(_sectorMaResizeTimer);
  _sectorMaResizeTimer = setTimeout(() => {
    _sectorMaResizeTimer = null;
    if (sectorMaData) renderSectorMaBreadth(sectorMaData);
  }, 300);
});

async function loadSectorMaBreadth(force) {
  const box = document.getElementById("echSectorMa");
  if (!box) return;
  if (sectorMaInflight) { if (force) sectorMaPending = true; return; }   // force：排队一次，别丢点击
  sectorMaInflight = true;
  let nextMs = 0;
  try {
    const d = await apiCall("load_sector_ma_breadth", sectorMaDays, _panelDate());
    sectorMaData = d || null;
    renderSectorMaBreadth(d);
    loadSectorStructure();
    if (d && d.warming) nextMs = 3000;          // 首次计算/数据日变了 → 短轮询
    else if (d && d.stale) nextMs = 60000;
  } catch (e) {
    const meta = document.getElementById("sectorMaMeta");
    if (meta) meta.innerHTML = `<span class="down">取数失败：${esc(e.message || e)}</span>`;
  } finally {
    sectorMaInflight = false;
    if (sectorMaPending) { sectorMaPending = false; loadSectorMaBreadth(true); return; }
    if (sectorMaTimer) clearTimeout(sectorMaTimer);
    sectorMaTimer = nextMs ? setTimeout(() => loadSectorMaBreadth(), nextMs) : null;
  }
}

/* 2026-11-29 owner：「各个指标请做平滑处理」⇒ 显示层用 3 日 SMA（尾部窗口，不引入未来），
   tooltip 仍展示**原始**当日值。 */
function _smaSmooth(vals, w = 3) {
  const out = new Array(vals.length).fill(null);
  for (let i = 0; i < vals.length; i++) {
    const win = [];
    for (let k = Math.max(0, i - w + 1); k <= i; k++) {
      const v = vals[k];
      if (v != null && isFinite(v)) win.push(v);
    }
    out[i] = win.length ? win.reduce((a, b) => a + b, 0) / win.length : null;
  }
  return out;
}

function renderSectorMaBreadth(d) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（不丢帧）
    _ensureEcharts().then(() => renderSectorMaBreadth(d))
      .catch(e => console.error("[图表] 板块均线广度 echarts 加载失败：", e));
    return;
  }
  const el = document.getElementById("echSectorMa");
  const meta = document.getElementById("sectorMaMeta");
  if (!el) return;
  const secs = (d && d.sectors) || [];
  if (!secs.length) {
    if (meta) {
      const pr = (d && d.progress) || {};
      meta.innerHTML = (d && d.warming)
        ? `⏳ 首次计算中…（全池有概念标签的个股，实测 6~8s）`
          + (pr.total ? `　<b>${pr.done || 0}/${pr.total}</b>` : "")
        : `<span class="down">${esc((d && d.error) || "暂无数据")}</span>`;
    }
    if (sectorMaInst) { try { sectorMaInst.dispose(); } catch (e) { } sectorMaInst = null; sectorMaNode = null; }
    sectorMaSig = "";
    el.innerHTML = '<div class="empty">暂无数据</div>';
    return;
  }
  const w = el.clientWidth || 0;
  if (!w) return;        // 隐藏 tab：容器宽 0，等 switchTab 里重画（同星轨图）
  if (meta) {
    const cov = (d && d.coverage) || {};
    meta.innerHTML = `数据日 <b>${esc(d.latest_date || "—")}</b>`
      + ` · 截至 <b>${esc(state.date || d.latest_date || "—")}</b>（与上方星轨同截止日）`
      + ` · ${secs.length} 个板块 · 样本 <b>${cov.scanned || "—"}</b> 只（停牌/超 5 日未更新的不进分母；`
      + `缓存停在 T-1 的按最后状态顺延到今天）`
      + (d.computed_at ? ` · 计算于 ${esc(d.computed_at)}` : "")
      + ` · 窗口 <b>${sectorMaDays} 日</b>${d.step === 2 ? "（每 2 日取 1 点）" : ""}`
      + ` · 按<b>当前5日线占比降序</b>排列 · 绿/红底色=70 上方 / 30 下方`
      + ` · 标题里 <b style="color:#f0b90b">涨停N</b> / <b style="color:#ff9c94">连板N</b> / `
      + `<b>额比±x%</b> = 板块资金结构（涨停家数、最长连板、成交额占比较20日均值变化）——**描述性，非信号**`
      + ` · <span class="cell-dim">曲线=3日平滑（tooltip 原始值）· 默认：<b>5日/20日线</b>+<b>多头色带</b>；`
      + `粘合/周红点图例叠加 · 板块历史不足（粘合需 60 根、周红需 35 周）时该段留空属正常 · `
      + `滚轮缩放 / 拖动平移 · <b>双击某格单独最大化</b></span>`
      + (sectorMaExpanded ? ` · <b style="color:#58a6ff">已放大：${esc(sectorMaExpanded)}</b>` : "")
      + `<br>口径：站上 N 日线 = 当日收盘 &gt; N 日简单均线（含当日），与得分里 −70 悬崖 / 20日线观察列同源；`
      + `每只个股只归一个概念主板块，不重复计数。`
      + `<br><span style="color:${SECMA_BULL}">▬</span> 多头占比 = 当日该板块里 <b>MA60 近 20 交易日上涨 &gt; 3%</b>（日线三态的「多头」）的个股占比`
      + `<br><span style="color:${SECMA_CONV}">▬</span> 均线粘合 = 当日该板块里 <b>五线(5/10/20/30/60)离散度 ≤3% 或 短线(5/10/20)≤2%</b> 的个股占比`
      + `（与「均线粘合」技术标签同源；分母只算有 60 根以上历史的票）。`
      + `<span class="cell-dim">⚠️ 该比例是描述性状态：实测粘合后 T+5 超额 −0.07%(t=−2.75)，无正向 alpha。</span>`;
  }
  // 2026-11-04 owner：「每行显示 2 个 + 坐标系用深色背景 + 高大上一些」
  //   ⇒ 固定 2 列（宽度不再决定列数）、格子更高更宽；整张画布用深色，每个坐标系
  //   再垫一层略亮的深色卡片（grid 背景 + 细边 + 阴影），与上方星轨图的深色语境一致。
  const _expandedName = (sectorMaExpanded && secs.some(x => x.name === sectorMaExpanded))
    ? sectorMaExpanded : null;
  if (sectorMaExpanded && !_expandedName) sectorMaExpanded = null;
  const shownSecs = _expandedName ? secs.filter(x => x.name === _expandedName) : secs;
  const cols = _expandedName ? 1 : 2;
  const cellH = _expandedName ? 430 : 190;
  const padL = 44, padR = 18, padT = 44, padB = 26, topPad = 34;
  const rows = Math.ceil(shownSecs.length / cols);
  const H = topPad + rows * cellH + 6;
  // 签名带**整条轨迹的粗略校验和**：后端重算后中间值可能变而末值不变，只比末值会漏重画
  const _daysChanged = sectorMaAppliedDays !== sectorMaDays;
  sectorMaAppliedDays = sectorMaDays;
  const sig = shownSecs.map(s => `${s.name}:${s.points.length}:`
    + s.points.reduce((a, p) => a + (p.pct5 || 0) + (p.pct20 || 0) + (p.pct_conv || 0) + (p.pct_wm || 0), 0).toFixed(1)).join("|")
    + `|${w}|${cols}|${_expandedName || ""}`;
  if (sectorMaInst && sectorMaNode === el && sig === sectorMaSig) return;
  if (el.style.height !== H + "px") el.style.height = H + "px";
  const cellW = w / cols;
  const grids = [], xAxes = [], yAxes = [], series = [], titles = [], graphics = [], zoomers = [];
  shownSecs.forEach((s, i) => {
    const r = Math.floor(i / cols), c = i % cols;
    const x0 = c * cellW, y0 = topPad + r * cellH;
    // 深色卡片（圆角 rect 垫在坐标系下面，比画布亮一档 + 细边 + 轻投影）
    graphics.push({ type: "rect", silent: true, z: 0,
      shape: { x: x0 + 10, y: y0 + 6, width: cellW - 20, height: cellH - 14, r: 10 },
      style: { fill: "#121d29", stroke: "rgba(139,148,158,.28)", lineWidth: 1,
               shadowColor: "rgba(0,0,0,.45)", shadowBlur: 8, shadowOffsetY: 2 } });
    grids.push({ left: x0 + padL, top: y0 + padT,
                 width: Math.max(40, cellW - padL - padR), height: cellH - padT - padB });
    // 鼠标滚轮缩放 + 拖动平移（每格独立，只在指针所在格生效）
    zoomers.push({ type: "inside", xAxisIndex: i, zoomOnMouseWheel: true,
                   moveOnMouseMove: true, moveOnMouseWheel: false, throttle: 50 });
    xAxes.push({
      type: "category", gridIndex: i, boundaryGap: false,
      data: s.points.map(p => String(p.date).slice(5)),
      axisLine: { lineStyle: { color: "rgba(139,148,158,.35)" } }, axisTick: { show: false },
      // 2026-10-20 owner：「横轴需要有日期」——**每一格都标**（原来只有最后一行标）。
      // 10 个点按 ~3 个间隔抽样，不至于糊成一片；鼠标所指的那天再由 axisPointer 的
      // 胶囊标签精确显示（snap 到最近的 K 线，见 tooltip.axisPointer）。
      axisLabel: { show: true, color: "#8b949e", fontSize: 9, hideOverlap: true,
        interval: Math.max(1, Math.ceil(s.points.length / 3) - 1),
        // 2026-11-29 owner：「横轴没有年的信息」⇒ 显示 YY-MM（如 24-11 / 26-11）
        formatter: (v) => String(v).slice(2, 7) },
      axisPointer: { show: true, snap: true,
        label: { show: true, backgroundColor: "#30363d", borderColor: "#484f58",
                 borderWidth: 1, color: "#e6edf3", fontSize: 9, padding: [2, 5] } },
      splitLine: { show: false },
    });
    // 三条线**共用 0~100 尺度**（跨板块可对读）。粘合率改用「五线≤3% 或 短线≤2%」口径后
    // 实测中位 20.6%、p90 42.9%、最高 66.7%，与另两条同处一个量级，不再需要单独右轴。
    yAxes.push({
      type: "value", gridIndex: i, min: 0, max: 100, interval: 50,
      // 只在最左列标 0/50/100：所有格子共享同一尺度，标一次就够
      axisLabel: { show: c === 0, color: "#8b949e", fontSize: 9, formatter: "{value}" },
      axisLine: { show: false }, axisTick: { show: false },
      splitLine: { lineStyle: { color: "rgba(139,148,158,.16)", type: "dashed" } },
    });

    // 2026-10-21 owner：「占比显示不够美观直观」——数值从一行灰字改成**两块带底色的胶囊**
    //   （按强弱上色：≥55% 绿 / 40~55% 琥珀 / <40% 红），并带上**较前一日的变化箭头**，
    //   一眼能扫出"哪个板块在变强"；格子内再画一条 50% 虚线参考线，强弱分界不用算。
    const _prev = s.points.length >= 2 ? s.points[s.points.length - 2] : null;
    const _pctColor = v => (v == null ? "#8b949e" : v >= 55 ? "#3fb950" : v >= 40 ? "#d29922" : "#f85149");
    const _arrow = (cur, prev) => {
      if (cur == null || prev == null) return "";
      const d = cur - prev;
      if (Math.abs(d) < 0.05) return " —";
      return d > 0 ? " ▲" : " ▼";
    };
    const _chip = (label, cur, prev) => {
      if (cur == null) return `{n|${label} —}`;
      const c = _pctColor(cur);
      return `{${c === "#3fb950" ? "g" : c === "#d29922" ? "a" : "r"}|${label} ${fmt(cur, 0)}%${_arrow(cur, prev)}}`;
    };
    // 2026-11-29：一屏 35 格，先给一个**状态徽章**再读数字
    //   强势 = 5日≥60 且 20日≥60；修复中 = 5日≥60 但 20日<60；
    //   转弱 = 5日<60 但 20日≥60；弱势 = 两者都 <40；其余「中性」
    const _p5 = s.last5, _p20 = s.last20;
    const _zone = (_p5 == null || _p20 == null) ? "n"
      : (_p5 >= 60 && _p20 >= 60) ? "s"
        : (_p5 >= 60) ? "f"
          : (_p20 >= 60) ? "w"
            : (_p5 < 40 && _p20 < 40) ? "r" : "n";
    const _zoneTxt = { s: "强势", f: "修复中", w: "转弱", r: "弱势", n: "中性" }[_zone];
    const _badge = `{${_zone}|${_zoneTxt}} `;
    // 资金结构 chips（描述性）：涨停家数 / 连板高度 / 成交额占比变化
    let _structChips = "";
    try {
      const _st = (_sectorStruct && _sectorStruct.boards) ? _sectorStruct.boards[s.name] : null;
      if (_st) {
        _structChips = `{lu|涨停 ${_st.lu || 0}} `
          + ((_st.h || 0) >= 2 ? `{lh|连板 ${_st.h}} ` : "")
          + `{sh|额比 ${(_st.share_ratio > 0 ? "+" : "") + (_st.share_ratio || 0)}%} `;
      }
    } catch (e) { }
    titles.push({
      text: `${i + 1}. ${s.name}`,
      subtext: _badge + _structChips + _chip("5日", s.last5, _prev && _prev.pct5)
        + " " + _chip("20日", s.last20, _prev && _prev.pct20)
        // 2026-11-04 owner：「再增加一个指标，多头占比」——青色胶囊，与图里那条线同色
        + " " + (s.last_bull == null
          ? "{t|多头 —}"
          : `{t|多头 ${fmt(s.last_bull, 0)}%${_arrow(s.last_bull, _prev && _prev.pct_bull)}}`)
        // 2026-10-23 owner：「板块当天粘合占比也显示具体数值」——紫色胶囊，与图里那条线同色
        + " " + (s.last_conv == null
          ? "{n|粘合 —}"
          : `{v|粘合 ${fmt(s.last_conv, 0)}%${_arrow(s.last_conv, _prev && _prev.pct_conv)}}`)
        // 2026-11-01 owner：「加上周 MACD 变红所占的比例」——红胶囊，与图里那条红线同色
        + " " + (s.last_wm == null
          ? "{n|周红 —}"
          : `{m|周红 ${fmt(s.last_wm, 0)}%${_arrow(s.last_wm, _prev && _prev.pct_wm)}}`)
        + ` {n|${s.n || "—"}只}`,
      left: x0 + padL - 4, top: y0 + 4,
      textStyle: { color: "#e6edf3", fontSize: 13, fontWeight: 600 },
      subtextStyle: {
        fontSize: 10,
        rich: {
          g: { color: "#56d364", backgroundColor: "rgba(63,185,80,.18)", padding: [2, 6], borderRadius: 4 },
          a: { color: "#e3b341", backgroundColor: "rgba(210,153,34,.18)", padding: [2, 6], borderRadius: 4 },
          r: { color: "#ff7b72", backgroundColor: "rgba(248,81,73,.18)", padding: [2, 6], borderRadius: 4 },
          n: { color: "#8b949e", padding: [2, 2] },
          t: { color: "#2dd4bf", backgroundColor: "rgba(45,212,191,.16)", padding: [2, 6], borderRadius: 4 },
          v: { color: "#c297ff", backgroundColor: "rgba(163,113,247,.18)", padding: [2, 6], borderRadius: 4 },
          m: { color: "#ff9c94", backgroundColor: "rgba(255,123,114,.18)", padding: [2, 6], borderRadius: 4 },
          s: { color: "#56d364", backgroundColor: "rgba(63,185,80,.22)", padding: [2, 7], borderRadius: 4, fontWeight: 600 },
          f: { color: "#e3b341", backgroundColor: "rgba(210,153,34,.22)", padding: [2, 7], borderRadius: 4, fontWeight: 600 },
          w: { color: "#ff9c94", backgroundColor: "rgba(255,123,114,.22)", padding: [2, 7], borderRadius: 4, fontWeight: 600 },
          r: { color: "#ff7b72", backgroundColor: "rgba(248,81,73,.22)", padding: [2, 7], borderRadius: 4, fontWeight: 600 },
          // 资金结构（描述性）
          lu: { color: "#f0b90b", backgroundColor: "rgba(240,185,11,.16)", padding: [2, 6], borderRadius: 4 },
          lh: { color: "#ff9c94", backgroundColor: "rgba(255,123,114,.18)", padding: [2, 6], borderRadius: 4 },
          sh: { color: "#8b949e", backgroundColor: "rgba(139,148,158,.14)", padding: [2, 6], borderRadius: 4 },
        },
      },
    });
    /* 2026-10-20 owner：「对应的天的竖线有交点，显示出具体的数值」。
       ① 竖线 = tooltip.axisPointer（line + snap，对齐到最近的 K 线）；
       ② 交点 = 每个数据点画实心小圆（原来 symbol:none 看不到交点），悬停时放大加白描边；
       ③ 具体数值 = axisPointer 的日期胶囊 + tooltip 里两项百分比 + 下方 y 轴读数（0~100 网格）。 */
    const mk = (vals, color, name, opts) => ({
      name, type: "line", xAxisIndex: i, yAxisIndex: i,
      data: _smaSmooth(vals, 3), smooth: 0.28, connectNulls: false,
      showSymbol: !(opts && opts.dash), symbol: "circle",
      symbolSize: (opts && opts.primary) ? 3.0 : 2.2,
      // 主次分明（2026-11-29）：主线 2.4/2.0px 实线，辅助指标 1.2px 虚线 + 0.85 透明度
      lineStyle: { width: (opts && opts.band) ? 0
                     : ((opts && opts.dash) ? 1.2 : ((opts && opts.primary) ? 2.4 : 2.0)),
                   color, ...((opts && opts.dash) ? { type: "dotted", opacity: .85 } : {}) },
      itemStyle: { color, borderColor: "#141b24", borderWidth: 1.2, opacity: (opts && opts.band) ? 0 : 1 },
      ...((opts && opts.band) ? {
        // 多头 = 底部青色色带（不画线）
        areaStyle: { opacity: 1, color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: "rgba(45,212,191,.22)" }, { offset: 1, color: "rgba(45,212,191,.05)" }]) },
      } : {}),
      // 2026-10-21：5 日线加**极淡的面积填充**（两条线叠在一起时更容易分清主次）；
      // 再画一条 **50% 参考虚线**——强弱分界不用心算。只画一次（挂 5 日线上）。
      // 2026-11-04：深色底上改成自上而下的**渐隐渐变**，比纯色块更干净。
      ...((opts && opts.half) ? {
        markArea: { silent: true, itemStyle: { opacity: 1 },
          data: [
            [{ yAxis: 70, itemStyle: { color: "rgba(63,185,80,.06)" } }, { yAxis: 100 }],
            [{ yAxis: 0, itemStyle: { color: "rgba(248,81,73,.06)" } }, { yAxis: 30 }],
          ] },
      } : {}),
      ...(opts && opts.area ? {
        areaStyle: {
          opacity: 1,
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "rgba(56,139,253,.30)" },
            { offset: 1, color: "rgba(56,139,253,0)" },
          ]),
        },
      } : {}),
      // 虚线（粘合 / 周红用）：一眼区分"另一套口径"的系列
      ...(opts && opts.dash ? { lineStyle: { width: 1.6, color, type: "dashed", shadowBlur: 0 } } : {}),
      ...(opts && opts.half ? {
        markLine: {
          silent: true, symbol: "none", animation: false,
          label: { show: false },
          lineStyle: { color: "rgba(139,148,158,.38)", type: "dashed", width: 1 },
          data: [{ yAxis: 50 }],
        },
      } : {}),
      // 不加 focus:"series" —— 那会把另一条线在悬停时变暗，两条线的对比正是这张图的意义
      emphasis: { scale: 2.2,
                  itemStyle: { color, borderColor: "#fff", borderWidth: 1.5 } },
    });
    series.push(mk(s.points.map(p => p.pct5), SECMA_5, "站上5日线", { area: true, half: true, primary: true }));
    series.push(mk(s.points.map(p => p.pct20), SECMA_20, "站上20日线", { primary: true }));
    // 2026-11-04 owner：「再增加一个指标，多头占比」——青色实线（日线三态的多头）
    series.push(mk(s.points.map(p => p.pct_bull), SECMA_BULL, "多头占比", { band: true }));
    // 2026-10-23 owner：「这个部分再加一个，统计均线粘合在坐标轴中占板块的比例」
    //   ⇒ 紫线（右轴 0~50%）：当日该板块里 MA5/10/20/30/60 离散度 ≤3% 的个股占比。
    //   口径与「均线粘合」技术标签同源（core.ma_reclaim.convergence_state）。
    series.push(mk(s.points.map(p => p.pct_conv), SECMA_CONV, "均线粘合", { dash: true }));
    // 2026-11-01 owner：「加上周 MACD 变红所占的比例」——红线（虚线，与粘合区分）
    series.push(mk(s.points.map(p => p.pct_wm), SECMA_WM, "周线MACD红柱", { dash: true }));
  });
  if (!sectorMaInst || sectorMaNode !== el || !el.querySelector("canvas")) {
    if (sectorMaInst) { try { sectorMaInst.dispose(); } catch (e) { } }
    el.innerHTML = "";
    sectorMaInst = echarts.init(el);
    sectorMaNode = el;
  }
  // 双击某格 → 最大化该板块（再双击还原）。用 zr 的坐标反查格子：
  // 每格几何 = topPad + row*cellH，宽 = cellW；与上面布局同一套数，不另算。
  sectorMaInst.off("dblclick");
  sectorMaInst.getZr().off("dblclick");
  sectorMaInst.getZr().on("dblclick", (e) => {
    try {
      const x = e.offsetX, y = e.offsetY;
      if (_expandedName) { sectorMaExpanded = null; renderSectorMaBreadth(sectorMaData); return; }
      const col = Math.floor(x / cellW);
      const row = Math.floor((y - topPad) / cellH);
      if (col < 0 || col >= cols || row < 0) return;
      const idx = row * cols + col;
      const tgt = shownSecs[idx];
      if (tgt) openSectorMaWindow(tgt.name);
    } catch (err) { }
  });
  sectorMaInst.setOption({
    // 2026-11-29 owner：鼠标滚轮缩放/拖动平移（每格独立，见 zoomers）
    dataZoom: zoomers,
    // 切换窗口（10日↔2年）时把缩放复位，否则旧的比例窗口会套在新数据上（"点了近2年还是老的"）
    ...(_daysChanged ? { dataZoom: zoomers.map(z => ({ ...z, start: 0, end: 100 })) } : {}),
    // 2026-11-04 owner：「坐标系用深色背景显示」——整张画布深色（与上方星轨图同一语境），
    // 每个坐标系再垫一层 #141b24 的卡片（见 grids.backgroundColor）。
    backgroundColor: "#0b1117",
    textStyle: { color: "#c9d1d9" },
    animation: false,
    // 图例按**系列名**筛选 ⇒ 点一下可以把全部板块的同一指标一起开关（不是 35 个条目）。
    // 2026-11-29 owner「线缠绕在一起很难看清楚」⇒ **默认只显示 5日/20日/多头**三条主线；
    // 粘合、周红默认关闭（它们量纲 0~50 且噪声大，需要时点图例叠加即可）。
    legend: { data: ["站上5日线", "站上20日线", "多头占比", "均线粘合", "周线MACD红柱"], top: 4, right: 14,
      itemWidth: 16, itemHeight: 9, icon: "roundRect", itemGap: 14,
      selected: { "均线粘合": false, "周线MACD红柱": false },
      textStyle: { color: "#a9b4c0", fontSize: 11 } },
    graphic: graphics,
    title: titles,
    grid: grids,
    xAxis: xAxes,
    yAxis: yAxes,
    tooltip: {
      trigger: "axis",
      // 竖线对齐到最近的 K 线（snap），并在横轴上挂一个日期胶囊 —— 这是"对应那天的竖线"
      axisPointer: { type: "line", snap: true,
        lineStyle: { color: "#8b949e", type: "dashed", width: 1 },
        label: { show: true, backgroundColor: "#30363d", borderColor: "#484f58",
                 borderWidth: 1, color: "#e6edf3", fontSize: 10, padding: [2, 5] } },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 11 },
      formatter: (ps) => {
        if (!ps || !ps.length) return "";
        const si = Math.floor((ps[0].seriesIndex || 0) / 5);   // 每板块 5 条系列（5日/20日/多头/粘合/周红）
        const s = secs[si];
        if (!s) return "";
        const p = s.points[ps[0].dataIndex];
        if (!p) return "";
        return `<div style="font-weight:bold;margin-bottom:3px">${esc(s.name)} · ${esc(p.date)}</div>`
          + `<span style="color:${SECMA_5}">●</span> 站上5日线 <b>${fmt(p.pct5, 1)}%</b>`
          + `<br><span style="color:${SECMA_20}">●</span> 站上20日线 <b>${fmt(p.pct20, 1)}%</b>`
          + `<br><span style="color:${SECMA_BULL}">●</span> 多头占比 <b>${p.pct_bull == null ? "—" : fmt(p.pct_bull, 1) + "%"}</b>`
          + `<span style="opacity:.7">（${p.n_bull || 0} 只有 80 根以上历史）</span>`
          + `<br><span style="color:${SECMA_CONV}">●</span> 均线粘合 <b>${p.pct_conv == null ? "—" : fmt(p.pct_conv, 1) + "%"}</b>`
          + `<span style="opacity:.7">（${p.n60 || 0} 只有 60 日以上历史）</span>`
          + `<br><span style="color:${SECMA_WM}">●</span> 周线MACD红柱 <b>${p.pct_wm == null ? "—" : fmt(p.pct_wm, 1) + "%"}</b>`
          + `<span style="opacity:.7">（${p.n_wm || 0} 只有 35 周以上历史）</span>`
          + `<br><span style="opacity:.7">样本 ${p.n} 只（当日有行情）</span>`;
      },
    },
    series,
  }, { notMerge: true });
  sectorMaSig = sig;
  sectorMaInst.resize();
}


/* ---- 年限宽度：每日站上 365 日均线的股票占比（2026-10-18）----
   数据 = 后端 load_ma365_breadth（后台解析全池日线缓存 ≈10~20s，磁盘缓存按数据日复用）。
   柱=当日占比（红=较前日升、绿=降，A 股惯例）；蓝线=5 日均值；灰虚线=50% 参考。
   本面板**独立调度**（不挂在 renderLive 的 10s 重建里），未就绪 2.5s 短轮询、就绪 5 分钟一次。 */
let ma365Data = null, ma365Inst = null, ma365Node = null, ma365Sig = "";
let ma365Timer = null, ma365Inflight = false;
let ma365Range = "recent";        // "recent"=近120日（本地缓存现算）| "hist"=自2024-09-01（GM 补算档）
let ma365DataRange = null;        // 当前 ma365Data 属于哪一档
const MA365_UP = "#f85149", MA365_DOWN = "#3fb950", MA365_MA = "#388bfd";

function startMa365Breadth() {
  if (ma365Timer) clearTimeout(ma365Timer);
  ma365Timer = setTimeout(loadMa365Breadth, 600);
}

/* 区间切换：近120日（本地缓存现算，可能 10~20s）/ 自2024-09-01（GM 补算档，首次需脚本预计算） */
function setMa365Range(r) {
  ma365Range = r === "hist" ? "hist" : "recent";
  ma365Data = null;
  ma365DataRange = null;
  const a = document.getElementById("ma365RangeRecent");
  const b = document.getElementById("ma365RangeHist");
  if (a) a.classList.toggle("primary", ma365Range === "recent");
  if (b) b.classList.toggle("primary", ma365Range === "hist");
  const meta = document.getElementById("ma365Meta");
  if (meta) meta.textContent = ma365Range === "hist" ? "加载历史区间…" : "加载近120日…";
  // 站上20线占比与年限宽度**同一档区间**（owner 2026-10-20：周期保持一致）⇒ 一起给加载态
  const meta20 = document.getElementById("ma20BreadthMeta");
  if (meta20) meta20.textContent = ma365Range === "hist" ? "加载历史区间…" : "加载近120日…";
  if (ma365Timer) { clearTimeout(ma365Timer); ma365Timer = null; }
  loadMa365Breadth();
}

function _ma365MetaHtml(d, extra) {
  const last = (d && d.last) || {};
  const cov = (d && d.coverage) || {};
  const bits = [];
  if (d && d.historical && d.start) {
    bits.push(`区间 <b>${esc(d.start)} → ${esc(d.latest_date || "")}</b>`);
  } else if (d && d.latest_date) {
    bits.push(`数据日 <b>${esc(d.latest_date)}</b>`);
  }
  if (last && last.pct != null) {
    bits.push(`最新 <b>${fmt(last.pct, 2)}%</b>（${last.above}/${last.total} 只）`);
  }
  if (cov.cohort) {
    bits.push(`样本 <b>${cov.cohort}</b> 只（≥365日历史且有当日行情 / 缓存 ${cov.files || "—"} 只）`);
  } else if (cov.got) {
    bits.push(`样本 <b>${cov.got}</b> 只（GM 补算 ${cov.got}/${cov.requested || "—"}）`);
  }
  if (d && d.computed_at) bits.push(`计算于 ${esc(d.computed_at)}`);
  if (extra) bits.push(extra);
  return bits.join(" · ");
}

async function loadMa365Breadth() {
  if (ma365Inflight) return;
  const el = document.getElementById("ma365Chart");
  if (!el) return;
  ma365Inflight = true;
  let nextMs = 300000;
  try {
    const d = ma365Range === "hist"
      ? await apiCall("load_ma365_breadth", 0, "2024-09-01")
      : await apiCall("load_ma365_breadth", 120);
    if (d && d.available && (d.series || []).length) {
      ma365Data = d;
      ma365DataRange = ma365Range;
      renderMa365(d);
      renderMa20Breadth(d);      // 同一份 payload 的 series20（同区间、同刷新节奏）
      // `ma20_warming`：旧缓存没有 series20 / 历史档还没补算 ⇒ 5s 后再问，
      // 否则历史档的"计算中"要等一小时（正常历史档按 1 小时复用）。
      nextMs = d.ma20_warming ? 5000
        : (d.historical ? 3600000 : (d.stale ? 30000 : 300000));
    } else if (d && d.historical) {
      const meta = document.getElementById("ma365Meta");
      if (meta) meta.innerHTML = `<span class="down">${esc(d.error || "历史档未计算")}</span>`;
      renderMa20Breadth(d || {});
      nextMs = 3600000;
    } else if (d && d.warming) {
      const p = d.progress || {};
      const meta = document.getElementById("ma365Meta");
      if (meta) meta.innerHTML = `⏳ 首次计算中…（全部个股日线缓存约 5500 个，实测 10~20s）`
        + (p.total ? `　<b>${p.done || 0}/${p.total}</b>` : "");
      renderMa20Breadth(d || {});
      nextMs = 2500;
    } else {
      const meta = document.getElementById("ma365Meta");
      if (meta) meta.innerHTML = `<span class="down">年限宽度取数失败：${esc((d && d.error) || "未知")}</span>`;
      renderMa20Breadth(d || {});
      nextMs = 30000;
    }
  } catch (e) {
    nextMs = 30000;
  } finally {
    ma365Inflight = false;
    if (ma365Timer) clearTimeout(ma365Timer);
    ma365Timer = setTimeout(loadMa365Breadth, nextMs);
  }
}

function renderMa365(d) {
  if (_isScrolling()) { _deferHeavy("ma365", () => renderMa365(d)); return; }
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（不丢帧）
    _ensureEcharts().then(() => renderMa365(d))
      .catch(e => console.error("[图表] 年限宽度 echarts 加载失败：", e));
    return;
  }
  const el = document.getElementById("ma365Chart");
  if (!el) return;
  const series = d.series || [];
  const last = d.last || series[series.length - 1] || {};
  const meta = document.getElementById("ma365Meta");
  if (meta) meta.innerHTML = _ma365MetaHtml(d);
  const sig = `${d.historical ? "H:" + (d.start || "") : "R"}|${d.latest_date}|${series.length}`
    + `|${last.date}|${last.pct}|${(d.coverage || {}).cohort || (d.coverage || {}).got || ""}`;
  const _canvasOk = !!(el.querySelector && el.querySelector("canvas"));
  if (ma365Inst && ma365Node === el && _canvasOk && sig === ma365Sig) return;
  if (ma365Inst && (ma365Node !== el || !_canvasOk)) {
    try { ma365Inst.dispose(); } catch (e) { }
    ma365Inst = null; ma365Node = null;
  }
  if (!ma365Inst) {
    el.innerHTML = "";
    ma365Inst = echarts.init(el);
    ma365Node = el;
  }
  ma365Sig = sig;
  ma365Inst.setOption(_breadthChartOption(series, "站上年限", "50%=一半股票站上年限"));
  ma365Inst.resize();
}

/* 宽度图共用骨架（年限宽度 / 站上20线占比 2026-10-20）：
   柱=每日占比（较前日升=红、降=绿，A 股惯例）· 蓝线=5 日均值 · 灰虚线=50% 参考。
   `label` 进 tooltip 与图例（"站上年限" / "站上20日线"），`note` 是 5 日均值那行的尾注。
   ⚠️ 两张图必须同骨架同配色 —— 它们是同一套指标的不同窗口，视觉上要能直接对读。 */
function _breadthChartOption(series, label, note) {
  const dates = series.map(x => String(x.date).slice(5));
  const bars = series.map((x, i) => {
    const prev = i > 0 ? series[i - 1].pct : x.pct;
    return { value: x.pct,
      itemStyle: { color: x.pct >= prev ? MA365_UP : MA365_DOWN, borderRadius: [3, 3, 0, 0] } };
  });
  const ma5 = series.map((x, i) => {
    const w = series.slice(Math.max(0, i - 4), i + 1);
    return +(w.reduce((a, b) => a + (b.pct || 0), 0) / w.length).toFixed(2);
  });
  return {
    backgroundColor: "transparent",
    animation: false,
    grid: { left: 46, right: 16, top: 26, bottom: 24 },
    legend: { top: 0, left: 6, itemGap: 10, itemWidth: 14, itemHeight: 8,
      textStyle: { color: "#8b949e", fontSize: 10 } },
    tooltip: {
      trigger: "axis", axisPointer: { type: "shadow" },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 11 },
      formatter: (ps) => {
        const i = ps && ps[0] ? ps[0].dataIndex : -1;
        const x = series[i];
        if (!x) return "";
        const prev = i > 0 ? series[i - 1] : null;
        const chg = prev && prev.pct != null ? x.pct - prev.pct : null;
        return `<div style="font-weight:bold;margin-bottom:3px">${esc(x.date)}`
          + (x.breadth_live ? (x.provisional === false
            ? ' <span style="color:#d29922">📡 今日实时家数（收盘口径）</span>'
            : ' <span style="color:#d29922">📡 今日盘中（实时，未定型）</span>') : "")
          + `</div>`
          + `${label} <b style="color:${x.pct >= (prev ? prev.pct : x.pct) ? MA365_UP : MA365_DOWN}">${fmt(x.pct, 2)}%</b>`
          + `<br>站上 ${x.above} / ${x.total} 只`
          + (chg != null ? `<br>较前日 ${chg >= 0 ? "+" : ""}${chg.toFixed(2)}pp` : "")
          + `<br><span style="color:#8b949e">5日均值 ${ma5[i]}% · ${note}</span>`;
      },
    },
    xAxis: {
      type: "category", data: dates,
      axisLine: { lineStyle: { color: "#e4e8ef" } },
      axisLabel: { color: "#8b949e", fontSize: 9,
        interval: Math.max(0, Math.ceil(dates.length / 12) - 1) },
    },
    yAxis: {
      type: "value", min: 0, max: 100,
      axisLabel: { color: "#8b949e", fontSize: 9, formatter: "{value}%" },
      splitLine: { lineStyle: { color: "rgba(139,148,158,.2)" } },
    },
    series: [
      { name: `${label}占比`, type: "bar", data: bars,
        barMaxWidth: series.length > 300 ? 7 : 12, barCategoryGap: "25%" },
      { name: "5日均值", type: "line", data: ma5, symbol: "none", connectNulls: true,
        lineStyle: { width: 1.5, color: MA365_MA }, itemStyle: { color: MA365_MA } },
      { name: "50%参考", type: "line", data: [], silent: true,
        markLine: { symbol: "none", silent: true,
          data: [{ yAxis: 50, lineStyle: { color: "#8b949e", type: "dashed", width: 1 },
                   label: { formatter: "50%", fontSize: 9, color: "#8b949e",
                            position: "insideEndTop" } }] } },
    ],
  };
}

/* ---- 站上20线公司占比（2026-10-20 owner：「在年限宽度下方加上 站上20线公司占比，
   周期和年限宽度保持一致」）----
   数据同源：`load_ma365_breadth` 一次调用同时回 `series`(MA365) 与 `series20`(MA20)
   ⇒ 区间档位（近120日/自2024-09-01）与刷新节奏天然与上方那张一致，也不会为多一张图
   再把 5500 个日线缓存扫第二遍。样本口径与年限宽度**同一批**（≥365 根且末行=最新交易日），
   两张图的分母因此可直接对读。 */
let ma20Inst = null, ma20Node = null, ma20Sig = "";

function _ma20MetaHtml(d, series, last) {
  const bits = [];
  if (d && d.historical && d.start) {
    bits.push(`区间 <b>${esc(d.start)} → ${esc((last && last.date) || d.latest_date || "")}</b>`);
  } else if (d && d.latest_date) {
    bits.push(`数据日 <b>${esc(d.latest_date)}</b>`);
  }
  if (last && last.pct != null) {
    bits.push(`最新 <b>${fmt(last.pct, 2)}%</b>（${last.above}/${last.total} 只）`);
  }
  const cov = (d && d.coverage) || {};
  if (cov.cohort) bits.push(`样本 <b>${cov.cohort}</b> 只（与年限宽度同一批）`);
  else if (cov.got) bits.push(`样本 <b>${cov.got}</b> 只`);
  if (d && d.computed_at) bits.push(`计算于 ${esc(d.computed_at)}`);
  bits.push("区间随上方「年限宽度」");
  return bits.join(" · ");
}

function renderMa20Breadth(d) {
  if (_isScrolling()) { _deferHeavy("ma20", () => renderMa20Breadth(d)); return; }
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（不丢帧）
    _ensureEcharts().then(() => renderMa20Breadth(d))
      .catch(e => console.error("[图表] 20日线宽度 echarts 加载失败：", e));
    return;
  }
  const el = document.getElementById("ma20BreadthChart");
  const meta = document.getElementById("ma20BreadthMeta");
  if (!el) return;
  const series = (d && d.series20) || [];
  if (!series.length) {
    const _warming = !!(d && (d.ma20_warming || d.warming));
    if (meta) {
      meta.innerHTML = _warming
        ? "⏳ 计算中：与「年限宽度」同一次后台扫描（全池日线缓存，约 10~20s），算完自动出现"
        : `<span class="down">${esc((d && d.error) || "暂无数据")}</span>`;
    }
    if (ma20Inst) { try { ma20Inst.dispose(); } catch (e) { } ma20Inst = null; ma20Node = null; }
    ma20Sig = "";
    el.innerHTML = _warming ? '<div class="empty">⏳ 计算中…</div>'
      : '<div class="empty">暂无数据</div>';
    return;
  }
  const last = (d && d.last20) || series[series.length - 1] || {};
  if (meta) meta.innerHTML = _ma20MetaHtml(d, series, last);
  const sig = `${d.historical ? "H:" + (d.start || "") : "R"}|${d.latest_date}|${series.length}`
    + `|${last.date}|${last.pct}`;
  const _canvasOk = !!(el.querySelector && el.querySelector("canvas"));
  if (ma20Inst && ma20Node === el && _canvasOk && sig === ma20Sig) return;
  if (ma20Inst && (ma20Node !== el || !_canvasOk)) {
    try { ma20Inst.dispose(); } catch (e) { }
    ma20Inst = null; ma20Node = null;
  }
  if (!ma20Inst) {
    el.innerHTML = "";
    ma20Inst = echarts.init(el);
    ma20Node = el;
  }
  ma20Sig = sig;
  ma20Inst.setOption(_breadthChartOption(series, "站上20日线", "50%=一半股票站上20日线"));
  ma20Inst.resize();
}

/* ---- 市场情绪（2026-11-13 owner：「站上20线公司占比下面加一块 市场情绪」）----
   指标是筛过的（tmp/sentiment_study*.py，328 个交易日 × 全 A 等权）：
     · 涨停家数 / 触板总数 对未来 20 日**负相关**（rank IC −0.16~−0.26，两年同向），
       扣掉当日涨跌后更强（残差 IC −0.14~−0.17）⇒ 不是"今天涨多了明天回落"的换皮；
     · 炸板率单指标**无信息**（IC≈0）；三项简单合成反而把信号洗掉。
   ⇒ 只画原始三件套当温度计：涨停/跌停家数（柱）+ 炸板率（右轴线）。不做合成分。
   数据来自 `load_market_sentiment`（只读 index_regime 的涨跌停缓存，零网络）。 */
let sentInst = null, sentNode = null, sentSig = "";
let sentBreadthInst = null, sentBreadthNode = null, sentBreadthSig = "";
let sentCompositeInst = null, sentCompositeNode = null, sentCompositeSig = "";
let _sentZoomSyncing = false;
/* 两张图（情绪温度 / 涨跌家数）**缩放联动**：拖任意一张的底部滑条或滚轮缩放，
   另一张跟着走 —— 两块共用同一条日期轴，不联动就得手动对两次。
   用 flag 防回环；dispatchAction 只在目标实例存在时发。 */
function _bindSentZoomSync() {
  const list = [sentInst, sentBreadthInst, sentCompositeInst].filter(Boolean);
  if (list.length < 2) return;
  list.forEach(src => {
    if (src.__zoomBound) return;
    src.__zoomBound = true;
    src.on("dataZoom", (e) => {
      if (_sentZoomSyncing) return;
      _sentZoomSyncing = true;
      try {
        const bats = e && e.batch ? e.batch[0] : e;
        const start = (bats && bats.start != null) ? bats.start : (e && e.start);
        const end = (bats && bats.end != null) ? bats.end : (e && e.end);
        if (start != null && end != null) {
          list.forEach(dst => {
            if (dst === src) return;
            try { dst.dispatchAction({ type: "dataZoom", start, end }); } catch (err) { /* 忽略 */ }
          });
        }
      } catch (err) { /* 忽略 */ }
      setTimeout(() => { _sentZoomSyncing = false; }, 60);
    });
  });
}
let sentTimer = null, sentInflight = false, sentData = null;
let sentLiveTimer = null, sentLiveInflight = false, sentLive = null;
let sentRange = 120;
let sentDirty = false;        // 取数途中改了区间 ⇒ 这一拍的结果作废，回来立刻重取

function setSentRange(days) {
  if (sentRange === days) return;
  sentRange = days;
  [["sentRangeRecent", 120], ["sentRange360", 360], ["sentRangeAll", 0]].forEach(([id, v]) => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle("primary", days === v);
  });
  sentData = null;                      // 区间变了必须重取（切片在后端做）
  if (sentInflight) { sentDirty = true; return; }
  loadMarketSentiment();
}

async function loadMarketSentiment() {
  if (sentInflight) { sentDirty = true; return; }
  const el = document.getElementById("sentChart");
  if (!el) {                             // 元素暂时不在 DOM：链条不能死（同 loadSentimentLive）
    if (sentTimer) clearTimeout(sentTimer);
    sentTimer = setTimeout(loadMarketSentiment, 60000);
    return;
  }
  sentInflight = true;
  let nextMs = 300000;                  // 日频指标：5 分钟够用，别跟着 10s 轮询烧桥
  try {
    const d = await apiCall("load_market_sentiment", sentRange || 1200);   // 0=全部（后端上限 1200）
    if (d && d.available && (d.series || []).length) {
      sentData = d;
      renderMarketSentiment(d);
      loadSectorCycle();          // 板块 × 情绪周期表（日频缓存，5 分钟轮询）
      nextMs = 300000;
      // 涨跌家数缓存正在盘后重建（约 25s）⇒ 30s 后重取，别等满 5 分钟才显示新一天
      if (d.breadth && d.breadth.pending) nextMs = 30000;
      if (!sentLiveTimer) loadSentimentLive();   // 盘中实时读数：独立 60s 轮询（懒启动）
    } else {
      const meta = document.getElementById("sentMeta");
      if (meta) meta.innerHTML = `<span class="down">${esc((d && d.error) || "暂无数据")}</span>`;
      if (sentInst) { try { sentInst.dispose(); } catch (e) { } sentInst = null; sentNode = null; }
      sentSig = "";
      el.innerHTML = '<div class="empty">暂无数据</div>';
      nextMs = 60000;
    }
  } catch (e) {
    nextMs = 60000;
  } finally {
    sentInflight = false;
    if (sentTimer) clearTimeout(sentTimer);
    if (sentDirty) { sentDirty = false; nextMs = 50; }   // 途中换了区间：立刻按新区间重取
    sentTimer = setTimeout(loadMarketSentiment, nextMs);
  }
}

/* 盘中实时情绪读数（2026-11-16 owner「盘中情绪盘内无法实时更新」）：日频 series 是 14:30
   尾盘快照，盘中不动；这条独立的 60s 轮询把「今日盘中（未定型）」的涨停/跌停/炸板数顶到
   面板顶部，并由后端按**同一套权重**折算成今日情绪温度（`sent` / `sent_ma`）—— 面板大数字、
   图末尾那一格都跟它走。收盘后/非交易时段后端返回 available:false，这里自动隐藏并退回
   历史定型值。 */
async function loadSentimentLive() {
  if (sentLiveInflight) return;
  const el = document.getElementById("sentLiveMeta");
  if (!el) {
    // 元素暂时不在 DOM 时**也要把链条接上**（2026-11-17）：原来这里直接 return，而
    // `sentLiveTimer` 非空 ⇒ `loadMarketSentiment` 里的懒启动 `if (!sentLiveTimer)` 永不触发
    // ⇒ 📡 实盘行整场消失，只能刷新页面才回来。
    if (sentLiveTimer) clearTimeout(sentLiveTimer);
    sentLiveTimer = setTimeout(loadSentimentLive, 60000);
    return;
  }
  sentLiveInflight = true;
  try {
    const d = await apiCall("load_sentiment_live");
    if (d && d.available) {
      sentLive = d;
      el.style.display = "";
      const bd = (d.sent_ma != null) ? sentBand(d.sent_ma) : null;
      // 2026-11-17：午休（后端 paused=true）不再隐藏整行 —— 上午收盘数在午休期间是定型的，
      // 标签如实写"午休"，别让 owner 以为数字卡住了/接口挂了。
      const _tag = d.paused ? "📡 今日午休（停在上午收盘读数）"
        : (d.intraday ? "📡 今日盘中（实时，未定型）" : "📡 今日收盘（已定型）");
      const _zv = v => (v == null ? "—" : v);
      let html = `<span style="color:#d29922;font-weight:600">${_tag}`
        + ` ${esc(d.date || "")} ${esc(d.fetched_at || "")}</span> `
        + `涨停 <b style="color:${MA365_UP}">${_zv(d.zt)}</b> 家`
        + ` · 跌停 <b style="color:${MA365_DOWN}">${_zv(d.dt)}</b> 家`;
      if (d.ths_missing) html += '<span class="cell-dim">（涨停池暂不可得，宽度读数照常）</span>';
      if (d.touch != null) html += ` · 触板 <b>${d.touch}</b>`;
      if (d.zb_rate != null) html += ` · 炸板率 <b>${d.zb_rate}%</b>`;
      if (bd) {
        html += ` · 温度(5日均) <b style="color:${bd.color}">${d.sent_ma.toFixed(1)}`
          + `（${bd.name}${d.zone_days ? `，已第 ${d.zone_days} 天` : ""}）</b>`
          + `<span class="cell-dim">，当日原始 ${d.sent == null ? "—" : d.sent.toFixed(1)}</span>`;
      }
      el.innerHTML = html;
    } else {
      sentLive = null;
      el.style.display = "none";
      el.innerHTML = "";
    }
  } catch (e) {
    // 2026-11-25：**保留上一帧** —— 一次超时/网络抖动不该让"今日柱"整根消失
    // （真·非交易时段后端会给 available:false，走上面的 else 分支隐藏）。
    if (!sentLive) { el.style.display = "none"; el.innerHTML = ""; }
  } finally {
    sentLiveInflight = false;
    if (sentData) renderMarketSentiment(sentData);   // 大数字/图末尾跟盘中读数一起翻新
    if (sentLiveTimer) clearTimeout(sentLiveTimer);
    sentLiveTimer = setTimeout(loadSentimentLive, 60000);
  }
}

/* 情绪温度三区（0~100，2026-11-13 owner：「弱势区/强势区/平稳区用颜色块区分开」）。
   0~40 弱势 · 40~60 平稳 · 60~100 强势。只用于**读数**，不接任何判定/告警。 */
const SENT_BANDS = [
  { lo: 0, hi: 40, name: "弱势区", color: "#1f6feb", fill: "rgba(31,111,235,.16)" },
  { lo: 40, hi: 60, name: "平稳区", color: "#8b949e", fill: "rgba(139,148,158,.10)" },
  { lo: 60, hi: 100, name: "强势区", color: "#f85149", fill: "rgba(248,81,73,.16)" },
];
function sentBand(v) {
  const d = Number(v);
  if (v === null || v === undefined || isNaN(d)) return { name: "—", color: "#8b949e" };
  return SENT_BANDS.find(b => d < b.hi) || SENT_BANDS[SENT_BANDS.length - 1];
}

/* 把「今日盘中（未定型）」接在日频序列尾部（2026-11-16）。日频 series 是 14:30 尾盘快照
   ⇒ 盘中最后一格永远是昨天。`sentLive` 有今天读数时补一格：`sent`/`sent_ma` 由后端按
   同口径折算（今日分位 + 前 4 日分位做 5 日平滑），这里只负责**显示**；不落盘、不进跨越统计。 */
/* 情绪周期竖线（2026-11-27 owner 最终口径）：
   **极高点 → 极低点**（下行段）与 **极低点 → 极高点**（上行段）之间画一条竖线，
   竖线从起点的温度值画到终点的温度值，**"N天"标在竖线中间**。
   数据 = 后端 `swings`（zigzag 枢轴，回撤 ≥8 点才转折）。 */
function _sentSwingMarks(series, swings, valOf) {
  const idx = {};
  (series || []).forEach((x, i) => { idx[x.date] = i; });
  const out = [];
  (swings || []).forEach(sw => {
    const i = idx[sw.from], j = idx[sw.to];
    if (i == null || j == null) return;
    const y0 = valOf(series[i], sw.y0);
    const y1 = valOf(series[j], sw.y1);
    if (y0 == null || y1 == null) return;
    const up = sw.dir === "up";
    out.push([
      { coord: [i, y0] },
      { coord: [i, y1],
        lineStyle: { color: up ? "rgba(248,81,73,.70)" : "rgba(63,185,80,.65)",
                     type: "dashed", width: 1 } },
    ]);
  });
  return out;
}

/* 情绪周期"天数"标注（2026-11-27 owner：**要标在两条竖线之间**，不要压在竖线上）：
   每段的 x 取两端枢轴的中点、y 取两端温度的中点，只画文字（散点 symbolSize≈0）。 */
function _sentSwingLabels(series, swings, valOf) {
  const idx = {};
  (series || []).forEach((x, i) => { idx[x.date] = i; });
  const out = [];
  (swings || []).forEach(sw => {
    const i = idx[sw.from], j = idx[sw.to];
    if (i == null || j == null) return;
    const y0 = valOf(series[i], sw.y0), y1 = valOf(series[j], sw.y1);
    if (y0 == null || y1 == null) return;
    const up = sw.dir === "up";
    out.push({ value: [(i + j) / 2, (y0 + y1) / 2],
      label: { show: true, formatter: `${sw.days}天`, fontSize: 9, fontWeight: "bold",
               color: up ? "#f85149" : "#3fb950" } });
  });
  return out;
}

function _sentCycleMarks(series, cycles) {
  const idx = {};
  (series || []).forEach((x, i) => { idx[x.date] = i; });
  const out = [];
  (cycles || []).forEach((c, ci) => {
    const i = idx[c.start];
    if (i != null) {
      out.push({ xAxis: i,
        label: { show: true, formatter: `C${ci + 1}`, position: "insideEndTop",
                 color: "#f0b90b", fontSize: 9, fontWeight: "bold" },
        lineStyle: { color: "rgba(240,185,11,.75)", type: "dashed", width: 1 } });
    }
    if (c.end && idx[c.end] != null) {
      out.push({ xAxis: idx[c.end], label: { show: false },
        lineStyle: { color: "rgba(139,148,158,.55)", type: "dotted", width: 1 } });
    }
  });
  return out;
}

function _sentSeriesWithLive(base) {
  const lv = sentLive;
  const last = base[base.length - 1] || {};
  if (!(lv && lv.available && lv.date) || !base.length) return base;
  const _same = String(lv.date) === String(last.date || "");
  if (_same) {
    /* 2026-11-25 owner 报「收盘后今日柱消失」：14:30 之后日频序列**已经有今天**那一行
       （同花顺尾盘快照），旧逻辑用严格 `>` 比较 ⇒ 不再补 tail ⇒ 而日线自算的宽度历史
       又**不含今天** ⇒ 今日那根柱 up/dn 为空直接消失。
       现在同一天就**并入最后一行**：只补 up/dn/flat（宽度实时值），
       并把 `breadth_live` 标出来（temp 图的 📡 语义不受影响）。 */
    const merged = base.slice();
    // 2026-12-02：综合温度新增量能分项后，盘中今天这一行必须能算出三分项：
    //   ① sent_ma 用盘中实时折算值；② breadth_temp 置空 ⇒ 前端按实时 up/dn 重算 3 日均值；
    //   ③ 量能盘中只有部分成交额（直接用会把"今天"永远算成缩量）⇒ **沿用上一完成日**。
    const _prevVol = (last.vol_temp != null) ? last.vol_temp
      : (base.length > 1 ? (base[base.length - 2] || {}).vol_temp : null);
    const _prevVr = (last.vol_rel != null) ? last.vol_rel
      : (base.length > 1 ? (base[base.length - 2] || {}).vol_rel : null);
    merged[merged.length - 1] = {
      ...last,
      sent: (lv.sent == null ? last.sent : lv.sent),
      sent_ma: (lv.sent_ma == null ? last.sent_ma : lv.sent_ma),
      up: (lv.up == null ? last.up : lv.up),
      dn: (lv.dn == null ? last.dn : lv.dn),
      flat: (lv.flat == null ? last.flat : lv.flat),
      breadth_temp: null,
      vol_temp: _prevVol,
      vol_rel: _prevVr,
      comp_temp: null,
      breadth_live: (lv.up != null || lv.dn != null),
      provisional: !!lv.intraday,
    };
    return merged;
  }
  if (String(lv.date) < String(last.date || "")) return base;
  return base.concat([{
    date: String(lv.date), zt: lv.zt, dt: lv.dt,
    net: (lv.zt || 0) - (lv.dt || 0), touch: lv.touch, zb_rate: lv.zb_rate,
    seal_rate: (lv.zb_rate == null) ? null : +(100 - lv.zb_rate).toFixed(2),
    sent: (lv.sent == null ? null : lv.sent),
    sent_ma: (lv.sent_ma == null ? null : lv.sent_ma),
    // 今日实时涨跌家数（2026-11-25 owner）：来自多窗口标题栏同一条 SWR（东财沪深北家数）
    up: (lv.up == null ? null : lv.up),
    dn: (lv.dn == null ? null : lv.dn),
    flat: (lv.flat == null ? null : lv.flat),
    // 2026-12-02：量能沿用最近完成日（盘中部分成交额不能直接当全日量）
    vol_temp: (last.vol_temp == null ? null : last.vol_temp),
    vol_rel: (last.vol_rel == null ? null : last.vol_rel),
    breadth_live: (lv.up != null || lv.dn != null),
    intraday: true,
    provisional: !!lv.intraday,      // false = 收盘后读到的已定型数（只是日频档还没落）
  }]);
}

function _sentMetaHtml(d) {
  const s = d.stats || {}, l = d.last || {}, parts = s.sent_parts || {};
  const _pct = v => (v === null || v === undefined) ? "—" : `${Math.round(v * 100)}%`;
  // 2026-11-13 owner：「指标通过算 5 日平均值进行平滑处理」⇒ 展示/分区一律用 `sent_ma`
  // 2026-11-16：盘中若有今日读数（`sentLive`），大数字改用它 —— 否则面板盘中一直停在昨天。
  // 2026-11-16：日频序列已经有今天（14:30 尾盘快照落盘成功）时，以**定型值**为准，
  // 不再用盘中折算值去顶（两者口径差一个"今日分位是否含自身"）。
  const lv = sentLive;
  const _lvUsable = !!(lv && lv.available && lv.date
    && (!d.end || String(lv.date) > String(d.end)));
  const liveMa = (_lvUsable && lv.sent_ma != null) ? lv.sent_ma : null;
  const liveRaw = (_lvUsable && lv.sent != null) ? lv.sent : null;
  const partsLive = (liveMa != null && lv.parts) ? lv.parts : parts;
  const val = (liveMa != null) ? liveMa
    : ((l.sent_ma !== null && l.sent_ma !== undefined) ? l.sent_ma : l.sent);
  const b = sentBand(val);
  const big = (val === null || val === undefined) ? "—" : val.toFixed(1);
  // 弱势→强势 跨越的历史分布（图上的 ▲N日 就是这个口径）
  const tr = s.trans || {};
  const trText = (tr.n > 0)
    ? ` · <span style="color:${SENT_BANDS[2].color}">弱势→强势</span> 历史 <b>${tr.n}</b> 次，`
      + `中位 <b>${tr.median}</b> 个交易日（均值 ${tr.mean}，最长 ${tr.max}）`
    : "";
  // 2026-11-19 owner：斜率陡 → 持续不长？有依据就显示出来（研究见 doc/solutions/2026-11-19_情绪温度斜率判词.md）
  const sl = s.slope || {};
  const slText = (sl.cur == null) ? "" :
    ` · 5日斜率 <b style="color:${sl.cur >= 0 ? MA365_UP : MA365_DOWN}">${sl.cur >= 0 ? "+" : ""}${sl.cur}</b>/日`
    + (sl.cur_pct != null ? `<span class="cell-dim">（历史 P${Math.round(sl.cur_pct * 100)}）</span>` : "")
    + (sl.threshold != null
      ? `<span class="cell-dim">（陡峭阈值 +${sl.threshold}/日：历史 ${sl.episodes} 段，<b>中位只持续 ${sl.median_len} 天</b>，`
        + `段末后 5 日温度均值 ${sl.fwd5_temp_mean}、${Math.round((sl.fwd5_fall_ratio || 0) * 100)}% 回落 —— `
        + `<b>只是温度自身的寿命，指数同期并不跌，不是买卖点</b>）</span>`
      : "");
  const rangeText = d.start && d.end
    ? ` · 区间 <b>${esc(d.start)} → ${esc(d.end)}</b>（${(d.series || []).length} 个交易日，底部滑条可缩放/拖动）`
    : "";
  return `<div style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin-bottom:4px">
      <span style="font-size:26px;font-weight:700;line-height:1;color:${b.color}">${big}</span>
      <span style="font-size:13px;font-weight:600;color:${b.color}">${b.name}</span>
      <span class="cell-dim" style="font-size:11px">情绪温度 <b>3日均值</b>（&lt;40 弱势 / 40~60 平稳 / ≥60 强势）·
        当日原始值 <b>${(liveRaw != null ? liveRaw : l.sent) ?? "—"}</b> ·
        分项(3日均)：触板分位 <b>${_pct(partsLive.touch)}</b> · 封板质量 <b>${_pct(partsLive.zb === null || partsLive.zb === undefined ? null : 1 - partsLive.zb)}</b> · 跌停分位 <b>${_pct(partsLive.dt)}</b>
        ${liveMa != null ? `<span style="color:#d29922;font-weight:600">· 含今日盘中（${esc(lv.date)}，未定型）</span>` : ""}
      </span>
    </div>
    <div class="cell-dim" style="font-size:11px;margin-bottom:6px">
      数据日 <b>${esc(d.end || "")}</b>${liveMa != null ? `（最后定型日；今日盘中见上方 📡 行与图末尾空心点）` : ""} · 样本 <b>${s.n_days || 0}</b> 个交易日
      <span title="同花顺涨停池只回 2025-07-08 以后；更早的历史用本地日线自算补（与同花顺重叠段相关 0.94），同日以同花顺为准">（同花顺 ${s.src_ths || 0} + 本地自算 ${s.src_local || 0}）</span> ·
      涨停 <b style="color:${MA365_UP}">${l.zt ?? "—"}</b> 家（60日分位 ${_pct(s.zt_p60)}）·
      跌停 <b style="color:${MA365_DOWN}">${l.dt ?? "—"}</b> 家 ·
      炸板率 <b>${l.zb_rate ?? "—"}%</b>（60日分位 ${_pct(s.zb_rate_p60)}）·
      5日均涨停 ${s.zt_ma5 ?? "—"} · 口径：同花顺涨停池，每天 14:30 尾盘快照
      ${trText}${slText}${rangeText}
    </div>`;
}

function renderMarketSentiment(d) {
  if (_isScrolling()) { _deferHeavy("sentiment", () => renderMarketSentiment(d)); return; }
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（不丢帧）
    _ensureEcharts().then(() => renderMarketSentiment(d))
      .catch(e => console.error("[图表] 市场情绪 echarts 加载失败：", e));
    return;
  }
  const el = document.getElementById("sentChart");
  const meta = document.getElementById("sentMeta");
  if (!el) return;
  const base = (d && d.series) || [];
  if (!base.length) return;
  if (meta) meta.innerHTML = _sentMetaHtml(d);
  const series = _sentSeriesWithLive(base);
  const tail = series[series.length - 1] || {};
  const sig = `${d.days}|${series.length}|${series[0] && series[0].date}|${d.end}`
    + `|${(d.last || {}).zt}|${(d.last || {}).sent_ma}`
    + `|${tail.intraday ? `L:${tail.date}:${tail.sent_ma}:${tail.zt}:${tail.dt}` : ""}`;
  // 2026-11-25 修复：两张副图**必须早于**下面 temp 图的"sig 未变就 return"闸 ——
  // 同日并入实时家数时 temp 的 sig 不变，早退会把副图一起跳过 ⇒ 今日柱"永远不出现"。
  // 副图自身有 sig 闸，重复调用零成本。
  _renderSentBreadth(series, d);
  _renderSentComposite(series, d);
  _bindSentZoomSync();
  const _canvasOk = !!(el.querySelector && el.querySelector("canvas"));
  if (sentInst && sentNode === el && _canvasOk && sig === sentSig) return;
  if (sentInst && (sentNode !== el || !_canvasOk)) {
    try { sentInst.dispose(); } catch (e) { }
    sentInst = null; sentNode = null;
  }
  if (!sentInst) {
    el.innerHTML = "";
    sentInst = echarts.init(el);
    sentNode = el;
  }
  sentSig = sig;
  const dates = series.map(x => String(x.date).slice(5));
  const zt = series.map(x => x.zt);
  const dt = series.map(x => x.dt);
  // 曲线/分区/跨越一律用 3 日均值；当日原始值只在 tooltip 里给对照
  const sent = series.map(x => (x.sent_ma === null || x.sent_ma === undefined) ? null : x.sent_ma);
  const ma5 = zt.map((v, i) => {
    const w = zt.slice(Math.max(0, i - 4), i + 1).filter(x => x != null);
    return w.length ? +(w.reduce((a, b) => a + b, 0) / w.length).toFixed(1) : null;
  });
  /* 5 日斜率（2026-11-19 owner：「斜率陡，持续时间不长？有依据就显示出来」）：
     后端 `series[i].slope5` = (sent_ma[t]−sent_ma[t−5])/5（点/日），阈值/寿命统计在
     `d.stats.slope`。这里只做两件事：①把「陡峭上行段的起点」标成橙色菱形；
     ②悬浮给该段的历史寿命统计。研究结论见 doc/solutions/2026-11-19_情绪温度斜率判词.md：
     段长中位 3 天、段末 5 日温度均值 −9.9（74% 回落），但**指数未来 5 日 +0.67%/胜率 59%**
     ⇒ 不是买卖信号，只回答"这波温度还剩几天"。 */
  const slopes = series.map(x => (x.slope5 === undefined ? null : x.slope5));
  const sInfo = (d.stats || {}).slope || {};
  const steepTh = (sInfo.threshold != null) ? Number(sInfo.threshold) : null;
  const steepPts = [];
  if (steepTh != null) {
    for (let i = 0; i < series.length; i++) {
      const sl = slopes[i];
      if (sl == null || sl < steepTh || sent[i] == null) continue;
      if (i > 0 && slopes[i - 1] != null && slopes[i - 1] >= steepTh) continue;   // 只标起点
      // ⚠️ x 用**索引**而不是 "MM-DD" 字符串：全部区间的 x 类目跨 3 年、MM-DD 会重复，
      // 用字符串会被 ECharts 映射到最早那次同一天（点画到 2023 年去）。
      steepPts.push([i, sent[i], sl]);
    }
  }
  const steepTip = steepTh == null ? "" :
    `陡峭上行起点：5日斜率 ≥ +${steepTh}/日（P80）`
    + `<br>历史 ${sInfo.episodes} 段，中位只持续 ${sInfo.median_len} 天（最长 ${sInfo.max_len}）`
    + `<br>段末后 5 日温度均值 ${sInfo.fwd5_temp_mean}，${Math.round((sInfo.fwd5_fall_ratio || 0) * 100)}% 回落`
    + `<br><span style="color:#8b949e">只是温度自身寿命，不是买卖信号</span>`;
  /* 「弱势区 → 强势区」跨越（2026-11-13 owner：「跨越的时间标注出来」）：
     后端按**交易日**算（最后一天弱势 → 首次进入强势，中途回落到弱势就重新计时），
     这里只取落在当前区间里的那几次，打点 + 标 "N日"。区间太长（全部 328 天）时
     只打点不标字，否则标签会互相压住。 */
  const _idxOf = {};
  series.forEach((x, i) => { _idxOf[x.date] = i; });
  const trans = (d.transitions || []).filter(t => _idxOf[t.to] !== undefined
    && series[_idxOf[t.to]].sent_ma !== null && series[_idxOf[t.to]].sent_ma !== undefined);
  const transByDate = {};
  trans.forEach(t => { transByDate[t.to] = t; });
  const transPts = trans.map(t => {
    const i = _idxOf[t.to];
    return { coord: [i, series[i].sent_ma], value: t.days, name: `自 ${t.from}` };
  });
  // 标记数量本身才是拥挤判据（不是区间长度）：≤20 个就标字，再多只打点
  const showTransLabel = trans.length <= 20;
  /* 三区底色（2026-11-13 owner：「弱势区/强势区/平稳区用颜色块区分开」）：
     0~40 弱势（蓝）· 40~60 平稳（灰）· 60~100 强势（红），整块平铺满横向，
     一眼看出今天落在哪个区；线本身也按区上色（visualMap piecewise）。 */
  const _band = (lo, hi, fill, color, name) => ([
    { yAxis: lo, itemStyle: { color: fill },
      label: { show: true, position: "insideTopRight", fontSize: 10, fontWeight: "bold",
               color: color, opacity: 0.85, formatter: name } },
    { yAxis: hi },
  ]);
  sentInst.setOption({
    backgroundColor: "transparent",
    animation: false,
    // 2026-11-19：底部加 dataZoom 滑条（owner 要看 2023 底/2024 全年，804 根挤在一屏读不出来）
    grid: { left: 44, right: 52, top: 30, bottom: 40 },
    dataZoom: [
      { type: "inside", xAxisIndex: 0, filterMode: "none" },
      { type: "slider", xAxisIndex: 0, height: 12, bottom: 6,
        borderColor: "#30363d", backgroundColor: "rgba(255,255,255,.03)",
        fillerColor: "rgba(88,166,255,.16)",
        handleStyle: { color: "#58a6ff", borderColor: "#58a6ff" },
        moveHandleStyle: { color: "#58a6ff" },
        dataBackground: { lineStyle: { color: "#30363d" }, areaStyle: { color: "rgba(139,148,158,.10)" } },
        textStyle: { color: "#8b949e", fontSize: 9 } },
    ],
    legend: { top: 0, left: 6, itemGap: 12, itemWidth: 14, itemHeight: 8,
      textStyle: { color: "#8b949e", fontSize: 10 } },
    tooltip: {
      trigger: "axis", axisPointer: { type: "shadow" },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 11 },
      formatter: (ps) => {
        const i = ps && ps[0] ? ps[0].dataIndex : -1;
        const x = series[i];
        if (!x) return "";
        const bd = sentBand(x.sent_ma);
        const _tr = transByDate[x.date];
        const _raw = (x.sent == null) ? "—" : x.sent.toFixed(1);
        return `<div style="font-weight:bold;margin-bottom:3px">${esc(x.date)}`
          + (x.intraday ? (x.provisional
            ? ` <span style="color:#d29922">📡 盘中（未定型，非收盘口径）</span>`
            : ` <span style="color:#d29922">📡 收盘（已定型）</span>`) : "")
          + `<span style="color:${bd.color};margin-left:6px">情绪温度(5日均) ${x.sent_ma == null ? "—" : x.sent_ma.toFixed(1)}（${bd.name}）</span>
            <span style="color:#8b949e;margin-left:6px">当日 ${_raw}</span></div>`
          + (_tr ? `<div style="color:${SENT_BANDS[2].color}">▲ 弱势→强势：自 ${esc(_tr.from)} 起跨越 <b>${_tr.days}</b> 个交易日</div>` : "")
          + `涨停 <b style="color:${MA365_UP}">${x.zt == null ? "—" : x.zt}</b> 家 · 跌停 `
          + `<b style="color:${MA365_DOWN}">${x.dt == null ? "—" : x.dt}</b> 家`
          + ` · 净涨停 <b>${x.net >= 0 ? "+" : ""}${x.net}</b>`
          + ` · 5日斜率 <b style="color:${(slopes[i] != null && slopes[i] >= (steepTh || 1e9)) ? "#d29922" : "#8b949e"}">`
          + `${slopes[i] == null ? "—" : (slopes[i] >= 0 ? "+" : "") + slopes[i]}/日</b>`
          + (x.touch != null ? ` · 触板 ${x.touch}` : "")
          + `<br>炸板率 <b>${x.zb_rate != null ? x.zb_rate + "%" : "—"}</b>`
          + (x.seal_rate != null ? ` · 封板率 ${x.seal_rate}%` : "")
          + `<br><span style="color:#8b949e">5日均涨停 ${ma5[i]} 家 · 温度=0.5×触板分位+0.3×封板质量+0.2×(1−跌停分位)，不是买卖信号</span>`;
      },
    },
    xAxis: {
      type: "category", data: dates,
      axisLine: { lineStyle: { color: "#e4e8ef" } },
      axisLabel: { color: "#8b949e", fontSize: 9,
        interval: Math.max(0, Math.ceil(dates.length / 12) - 1) },
    },
    yAxis: [
      { type: "value", name: "家数", nameTextStyle: { color: "#8b949e", fontSize: 9 },
        axisLabel: { color: "#8b949e", fontSize: 9 },
        splitLine: { lineStyle: { color: "rgba(139,148,158,.2)" } } },
      { type: "value", name: "情绪温度", min: 0, max: 100, position: "right",
        nameTextStyle: { color: "#8b949e", fontSize: 9 },
        axisLabel: { color: "#8b949e", fontSize: 9 },
        splitLine: { show: false } },
    ],
    series: [
      { name: "涨停家数", type: "bar", data: zt, yAxisIndex: 0,
        barMaxWidth: 10, itemStyle: { color: MA365_UP, borderRadius: [3, 3, 0, 0] } },
      { name: "跌停家数", type: "bar", data: dt, yAxisIndex: 0,
        barMaxWidth: 10, itemStyle: { color: MA365_DOWN, borderRadius: [3, 3, 0, 0] } },
      { name: "情绪温度", type: "line", data: sent, yAxisIndex: 1, symbol: "none",
        connectNulls: false, smooth: false, z: 5,
        // 颜色交给 visualMap（按区上色），这里**不要**写死 lineStyle.color 否则会盖掉分段色
        lineStyle: { width: 2.4 },
        // z:1 ⇒ 色块画在柱/线**下面**（柱子默认 z=2），别把涨停柱糊住
        markArea: { silent: true, z: 1, data: SENT_BANDS.map(b =>
          _band(b.lo, b.hi, b.fill, b.color, b.name)) },
        // 情绪周期竖线：极高↔极低之间，天数标在中点
        markLine: (d.swings && d.swings.length) ? {
          silent: true, symbol: "none", z: 4,
          data: _sentSwingMarks(series, d.swings,
                                (row, fb) => (row.sent_ma == null ? fb : row.sent_ma)),
        } : undefined,
        // 弱势→强势 的跨越点：三角形 + "N日"
        markPoint: transPts.length ? {
          symbol: "triangle", symbolSize: 8, symbolOffset: [0, 7], z: 6,
          itemStyle: { color: SENT_BANDS[2].color },
          label: { show: showTransLabel, position: "top", distance: 8, fontSize: 9,
                   fontWeight: "bold", color: SENT_BANDS[2].color,
                   formatter: (p) => `${p.value}日` },
          data: transPts,
        } : undefined },
      /* 情绪周期天数（两条竖线之间）——纯文字散点 */
      { name: "周期天数", type: "scatter", yAxisIndex: 1, z: 8, silent: true,
        // x 用**索引**（跨年 MM-DD 会重复）
        data: (d.swings || []).length
          ? _sentSwingLabels(series, d.swings,
                             (row, fb) => (row.sent_ma == null ? fb : row.sent_ma))
          : [],
        symbolSize: 0.1,
        tooltip: { show: false } },
      /* 今日盘中（未定型）：空心点 + "盘中"，别让它看着像已收盘的一格 */
      { name: "今日盘中", type: "scatter", yAxisIndex: 1, z: 7,
        // 同上：用**最后一格的索引**而不是日期字符串（全部区间会撞 2023/2024 的同一天）
        data: tail.intraday && tail.sent_ma != null
          ? [[series.length - 1, tail.sent_ma]] : [],
        symbol: "circle", symbolSize: 10,
        itemStyle: { color: "rgba(0,0,0,0)", borderColor: "#d29922", borderWidth: 2 },
        label: { show: true, position: "top", distance: 5, fontSize: 9,
                 fontWeight: "bold", color: "#d29922",
                 formatter: tail.provisional === false ? "收盘" : "盘中" },
        tooltip: { show: false } },
      /* 陡峭上行段起点（2026-11-19）：橙色菱形，悬停给出该段的历史寿命 */
      { name: "陡峭上行", type: "scatter", yAxisIndex: 1, z: 6,
        data: steepPts, symbol: "diamond", symbolSize: 8,
        itemStyle: { color: "#d29922", borderColor: "#8a6116", borderWidth: 1 },
        tooltip: { show: true, formatter: () => steepTip },
        emphasis: { scale: 1.3 } },
    ],
    // 线按区上色：弱势蓝 / 平稳灰 / 强势红（dimension 1 = y 值）
    visualMap: {
      type: "piecewise", show: false, seriesIndex: 2, dimension: 1,   // 2 = 情绪温度（第 3 条）
      pieces: [
        { lt: 40, color: SENT_BANDS[0].color },
        { gte: 40, lt: 60, color: SENT_BANDS[1].color },
        { gte: 60, color: SENT_BANDS[2].color },
      ],
    },
  });
  sentInst.resize();
}

/* 上涨占比与其 3 日均值（涨跌家数图 / 综合温度图共用）：
   占比 = 上涨 /(上涨+下跌) ×100；MA3 窗口内至少 2 个有效值才出数。 */
function _sentBreadthRatio(series) {
  return series.map(x => {
    const u = x.up, n = x.dn;
    if (u == null || n == null || (u + n) <= 0) return null;
    return u / (u + n) * 100;
  });
}

function _sentBreadthRatioMa3(series) {
  const ratio = _sentBreadthRatio(series);
  return ratio.map((v, i) => {
    const w = ratio.slice(Math.max(0, i - 2), i + 1).filter(y => y != null);
    return w.length >= 2 ? +(w.reduce((a, b) => a + b, 0) / w.length).toFixed(1) : null;
  });
}

/* ── 每日涨跌家数（2026-11-25 owner）────────────────────────────────────────
   柱 = 当日上涨/下跌家数（后端 core.breadth_daily 全池自算，来源与涨跌停家数独立）；
   右轴线 = **上涨占比的 3 日均值**（上涨家数 /(上涨+下跌) ×100，窗口 ≥2 个有效值才出数）；
   三区 = 与情绪温度同一套阈值 0~40 / 40~60 / 60~100（markArea 垫在柱子后面）。
   ⚠️ 只做宽度温度计：它回答"今天赚钱面有多大"，不是买卖信号。 */
function _renderSentBreadth(series, d) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画，不直接抛 echarts is not defined
    _ensureEcharts().then(() => _renderSentBreadth(series, d))
      .catch(e => console.error("[图表] 情绪广度 echarts 加载失败：", e));
    return;
  }
  const el = document.getElementById("sentBreadthChart");
  if (!el) return;
  const dates = series.map(x => String(x.date).slice(5));
  const up = series.map(x => (x.up == null ? null : x.up));
  const dn = series.map(x => (x.dn == null ? null : x.dn));
  // 上涨占比（%）→ 3 日均值（平滑；窗口内至少 2 个有效值）
  const ratio = _sentBreadthRatio(series);      // 当日上涨占比（%）
  const ratioMa5 = _sentBreadthRatioMa3(series);
  const lastRow = series[series.length - 1] || {};
  const _tailIdx = lastRow.breadth_live ? series.length - 1 : -1;
  const sig = `B|${series.length}|${series[0] && series[0].date}|${d && d.end}`
    + `|${ratioMa5[ratioMa5.length - 1]}`
    + (_tailIdx >= 0 ? `|L:${lastRow.date}:${lastRow.up}:${lastRow.dn}` : "");
  const _canvasOk = !!(el.querySelector && el.querySelector("canvas"));
  if (sentBreadthInst && sentBreadthNode === el && _canvasOk && sig === sentBreadthSig) return;
  if (sentBreadthInst && (sentBreadthNode !== el || !_canvasOk)) {
    try { sentBreadthInst.dispose(); } catch (e) { /* 已销毁 */ }
    sentBreadthInst = null; sentBreadthNode = null;
  }
  if (!sentBreadthInst) {
    el.innerHTML = "";
    sentBreadthInst = echarts.init(el);
    sentBreadthNode = el;
  }
  sentBreadthSig = sig;
  const _band = (lo, hi, fill, color, name) => ([
    { yAxis: lo, itemStyle: { color: fill },
      label: { show: true, position: "insideTopRight", fontSize: 10, fontWeight: "bold",
               color: color, opacity: 0.85, formatter: name } },
    { yAxis: hi },
  ]);
  sentBreadthInst.setOption({
    backgroundColor: "transparent",
    animation: false,
    grid: { left: 44, right: 52, top: 26, bottom: 34 },
    dataZoom: [
      { type: "inside", xAxisIndex: 0, filterMode: "none" },
      { type: "slider", xAxisIndex: 0, height: 12, bottom: 4,
        borderColor: "#30363d", backgroundColor: "rgba(255,255,255,.03)",
        fillerColor: "rgba(88,166,255,.16)",
        handleStyle: { color: "#58a6ff", borderColor: "#58a6ff" },
        moveHandleStyle: { color: "#58a6ff" },
        dataBackground: { lineStyle: { color: "#30363d" }, areaStyle: { color: "rgba(139,148,158,.10)" } },
        textStyle: { color: "#8b949e", fontSize: 9 } },
    ],
    legend: { top: 0, left: 6, itemGap: 12, itemWidth: 14, itemHeight: 8,
      textStyle: { color: "#8b949e", fontSize: 10 } },
    tooltip: {
      trigger: "axis", axisPointer: { type: "shadow" },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 11 },
      formatter: (ps) => {
        const i = ps && ps[0] ? ps[0].dataIndex : -1;
        const x = series[i];
        if (!x) return "";
        const r0 = ratio[i], m5 = ratioMa5[i];
        const band = (m5 == null) ? "" : (m5 >= 60 ? "强势区" : m5 >= 40 ? "平稳区" : "弱势区");
        const bcol = (m5 == null) ? "#8b949e" : (m5 >= 60 ? SENT_BANDS[2].color : m5 >= 40 ? SENT_BANDS[1].color : SENT_BANDS[0].color);
        return `<div style="font-weight:bold;margin-bottom:3px">${esc(x.date)}`
          + (x.breadth_live ? (x.provisional === false
            ? ' <span style="color:#d29922">📡 今日实时家数（收盘口径）</span>'
            : ' <span style="color:#d29922">📡 今日盘中（实时，未定型）</span>') : "")
          + `</div>`
          + `上涨 <b style="color:${MA365_UP}">${x.up == null ? "—" : x.up}</b> 家 · `
          + `下跌 <b style="color:${MA365_DOWN}">${x.dn == null ? "—" : x.dn}</b> 家 · `
          + `平盘 ${x.flat == null ? "—" : x.flat}`
          + (r0 == null ? "" : `<br>上涨占比 <b>${r0.toFixed(1)}%</b>`)
          + (m5 == null ? "" : ` · 5日均 <b>${m5.toFixed(1)}%</b>`
              + ` <span style="color:${bcol}">${band}</span>`)
          + `<br><span style="color:#8b949e">${x.breadth_live
              ? "今日为实时家数（东财沪深北，随情绪盘中读数 60s 刷新）"
              : "本地日线全池自算（close vs 前收）"}，只做宽度温度计</span>`;
      },
    },
    xAxis: {
      type: "category", data: dates,
      axisLine: { lineStyle: { color: "#e4e8ef" } },
      axisLabel: { color: "#8b949e", fontSize: 9,
        interval: Math.max(0, Math.ceil(dates.length / 12) - 1) },
    },
    yAxis: [
      { type: "value", name: "家数", nameTextStyle: { color: "#8b949e", fontSize: 9 },
        axisLabel: { color: "#8b949e", fontSize: 9 },
        splitLine: { lineStyle: { color: "rgba(139,148,158,.2)" } } },
      { type: "value", name: "上涨占比MA5", min: 0, max: 100, position: "right",
        nameTextStyle: { color: "#8b949e", fontSize: 9 },
        axisLabel: { color: "#8b949e", fontSize: 9, formatter: v => v + "%" },
        splitLine: { show: false } },
    ],
    series: [
      { name: "上涨家数", type: "bar", yAxisIndex: 0, barMaxWidth: 7,
        // 今日盘中那根加橙色描边（数据是**实时**家数，不是收盘口径）
        data: up.map((v, i) => (i === _tailIdx)
          ? { value: v, itemStyle: { color: "rgba(248,81,73,.95)",
                                     borderColor: "#d29922", borderWidth: 1,
                                     borderRadius: [2, 2, 0, 0] } }
          : v),
        itemStyle: { color: "rgba(248,81,73,.65)", borderRadius: [2, 2, 0, 0] } },
      { name: "下跌家数", type: "bar", yAxisIndex: 0, barMaxWidth: 7,
        data: dn.map((v, i) => (i === _tailIdx)
          ? { value: v, itemStyle: { color: "rgba(46,160,67,.95)",
                                     borderColor: "#d29922", borderWidth: 1,
                                     borderRadius: [2, 2, 0, 0] } }
          : v),
        itemStyle: { color: "rgba(46,160,67,.65)", borderRadius: [2, 2, 0, 0] } },
      { name: "上涨占比(3日均)", type: "line", data: ratioMa5, yAxisIndex: 1,
        symbol: "none", connectNulls: false, z: 5,
        lineStyle: { width: 2.2, color: "#58a6ff" },
        // 三区垫在柱子/线**下面**（z:1）：0~40 弱势（蓝）·40~60 平稳（灰）·60~100 强势（红）
        markArea: { silent: true, z: 1, data: SENT_BANDS.map(b =>
          _band(b.lo, b.hi, b.fill, b.color, b.name)) } },
      /* 今日盘中（实时家数，未定型）：右轴空心点 + "盘中"，与上方温度图的 📡 点同款语义 */
      { name: "今日盘中", type: "scatter", yAxisIndex: 1, z: 7,
        data: (_tailIdx >= 0 && ratioMa5[_tailIdx] != null)
          ? [[_tailIdx, ratioMa5[_tailIdx]]] : [],
        symbol: "circle", symbolSize: 9,
        itemStyle: { color: "rgba(0,0,0,0)", borderColor: "#d29922", borderWidth: 2 },
        label: { show: true, position: "top", distance: 5, fontSize: 9,
                 fontWeight: "bold", color: "#d29922",
                 formatter: lastRow.provisional === false ? "收盘" : "盘中" },
        tooltip: { show: false } },
    ],
  });
  sentBreadthInst.resize();
}

/* ── 综合情绪温度（2026-11-25 owner：两张图的温度 1:1 合成）──────────────────
     · 温度①（涨停/跌停）= 上方大数字那条 `sent_ma`（触板/封板/跌停三因子加权后的 5 日均）；
     · 温度②（涨跌家数）= 上涨占比的 3 日均值（涨跌家数图右轴那条蓝线）；
     · 综合 = (温度① + 温度②) / 2（**权重 1:1**，owner 指定）。
   任一成分缺失 ⇒ 当日综合为 None（不拿半条线冒充）。
   三区仍是 0~40 弱势 / 40~60 平稳 / 60~100 强势。 */
function _renderSentComposite(series, d) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画，不直接抛 echarts is not defined
    _ensureEcharts().then(() => _renderSentComposite(series, d))
      .catch(e => console.error("[图表] 综合温度 echarts 加载失败：", e));
    return;
  }
  const el = document.getElementById("sentCompositeChart");
  if (!el) return;
  const dates = series.map(x => String(x.date).slice(5));
  const t1 = series.map(x => (x.sent_ma == null ? null : x.sent_ma));
  const _bdFallback = _sentBreadthRatioMa3(series);
  const t2 = series.map((x, i) => (x.breadth_temp == null ? _bdFallback[i] : x.breadth_temp));
  const t3 = series.map(x => (x.vol_temp == null ? null : x.vol_temp));
  /* 2026-12-02 owner：综合温度加入量能；权重 = PCA 研究结论 0.37/0.32/0.32。
     后端已按同一权重给 `comp_temp`，优先用它（两处口径不会漂）；缺字段时本地兜底算。 */
  const comp = series.map((x, i) => {
    if (x.comp_temp != null) return x.comp_temp;
    if (t1[i] == null || t2[i] == null || t3[i] == null) return null;
    return +((0.37 * t1[i] + 0.33 * t2[i] + 0.30 * t3[i]).toFixed(1));
  });
  const _last = comp.length ? comp[comp.length - 1] : null;
  const sig = `C|${series.length}|${series[0] && series[0].date}|${d && d.end}|${_last}`;
  const _canvasOk = !!(el.querySelector && el.querySelector("canvas"));
  if (sentCompositeInst && sentCompositeNode === el && _canvasOk && sig === sentCompositeSig) return;
  if (sentCompositeInst && (sentCompositeNode !== el || !_canvasOk)) {
    try { sentCompositeInst.dispose(); } catch (e) { /* 已销毁 */ }
    sentCompositeInst = null; sentCompositeNode = null;
  }
  if (!sentCompositeInst) {
    el.innerHTML = "";
    sentCompositeInst = echarts.init(el);
    sentCompositeNode = el;
  }
  sentCompositeSig = sig;
  const _area = (lo, hi, fill, color, name) => ([
    { yAxis: lo, itemStyle: { color: fill },
      label: { show: true, position: "insideTopRight", fontSize: 10, fontWeight: "bold",
               color: color, opacity: 0.85, formatter: name } },
    { yAxis: hi },
  ]);
  sentCompositeInst.setOption({
    backgroundColor: "transparent",
    animation: false,
    grid: { left: 44, right: 52, top: 26, bottom: 34 },
    dataZoom: [
      { type: "inside", xAxisIndex: 0, filterMode: "none" },
      { type: "slider", xAxisIndex: 0, height: 12, bottom: 4,
        borderColor: "#30363d", backgroundColor: "rgba(255,255,255,.03)",
        fillerColor: "rgba(88,166,255,.16)",
        handleStyle: { color: "#58a6ff", borderColor: "#58a6ff" },
        moveHandleStyle: { color: "#58a6ff" },
        dataBackground: { lineStyle: { color: "#30363d" }, areaStyle: { color: "rgba(139,148,158,.10)" } },
        textStyle: { color: "#8b949e", fontSize: 9 } },
    ],
    legend: { top: 0, left: 6, itemGap: 12, itemWidth: 14, itemHeight: 8,
      textStyle: { color: "#8b949e", fontSize: 10 } },
    tooltip: {
      trigger: "axis", axisPointer: { type: "cross" },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 11 },
      formatter: (ps) => {
        const i = ps && ps[0] ? ps[0].dataIndex : -1;
        const x = series[i];
        if (!x) return "";
        const c = comp[i];
        const bd = sentBand(c);
        const _vr = series[i] ? series[i].vol_rel : null;
        return `<div style="font-weight:bold;margin-bottom:3px">${esc(x.date)}</div>`
          + `综合温度 <b style="color:${bd.color}">${c == null ? "—" : c.toFixed(1)}（${c == null ? "—" : bd.name}）</b>`
          + `<br>① 涨停/跌停温度 <b>${t1[i] == null ? "—" : t1[i].toFixed(1)}</b>`
          + ` · ② 涨跌家数温度 <b>${t2[i] == null ? "—" : t2[i].toFixed(1)}</b>`
          + ` · ③ 量能温度 <b>${t3[i] == null ? "—" : t3[i].toFixed(1)}</b>`
          + (_vr == null ? "" : `（较前20日均量 ${_vr >= 0 ? "+" : ""}${_vr.toFixed(1)}%）`)
          + `<br><span style="color:#8b949e">综合 = 0.37×① + 0.33×② + 0.30×③（分项均为 3 日均值；权重按 PCA 共识），只做温度计</span>`;
      },
    },
    xAxis: {
      type: "category", data: dates,
      axisLine: { lineStyle: { color: "#e4e8ef" } },
      axisLabel: { color: "#8b949e", fontSize: 9,
        interval: Math.max(0, Math.ceil(dates.length / 12) - 1) },
    },
    yAxis: { type: "value", name: "综合温度", min: 0, max: 100, position: "right",
      nameTextStyle: { color: "#8b949e", fontSize: 9 },
      axisLabel: { color: "#8b949e", fontSize: 9 },
      splitLine: { lineStyle: { color: "rgba(139,148,158,.2)" } } },
    series: [
      { name: "综合温度(涨跌停+家数+量能)", type: "line", data: comp, symbol: "none",
        connectNulls: false, z: 5, lineStyle: { width: 2.6 },
        markArea: { silent: true, z: 1, data: SENT_BANDS.map(b =>
          _area(b.lo, b.hi, b.fill, b.color, b.name)) },
        markLine: (d && d.swings && d.swings.length) ? {
          silent: true, symbol: "none", z: 4,
          data: (() => {
            const by = {};
            series.forEach((x, i) => { by[x.date] = comp[i]; });
            return _sentSwingMarks(series, d.swings, (row, fb) => (by[row.date] ?? fb));
          })(),
        } : undefined },
      { name: "周期天数", type: "scatter", z: 8, silent: true,
        data: (d && d.swings && d.swings.length)
          ? (() => {
              const by = {};
              series.forEach((x, i) => { by[x.date] = comp[i]; });
              return _sentSwingLabels(series, d.swings, (row, fb) => (by[row.date] ?? fb));
            })()
          : [],
        symbolSize: 0.1, tooltip: { show: false } },
      { name: "① 涨停/跌停温度", type: "line", data: t1, symbol: "none",
        connectNulls: false, z: 3,
        lineStyle: { width: 1, color: "rgba(139,148,158,.65)", type: "dashed" } },
      { name: "② 涨跌家数温度", type: "line", data: t2, symbol: "none",
        connectNulls: false, z: 3,
        lineStyle: { width: 1, color: "rgba(88,166,255,.65)", type: "dashed" } },
      { name: "③ 量能温度", type: "line", data: t3, symbol: "none",
        connectNulls: false, z: 3,
        lineStyle: { width: 1, color: "rgba(240,136,62,.70)", type: "dashed" } },
    ],
    visualMap: {
      type: "piecewise", show: false, seriesIndex: 0, dimension: 1,
      pieces: [
        { lt: 40, color: SENT_BANDS[0].color },
        { gte: 40, lt: 60, color: SENT_BANDS[1].color },
        { gte: 60, color: SENT_BANDS[2].color },
      ],
    },
  });
  sentCompositeInst.resize();
}

/* ── 箱体震荡板块表（2026-11-28 owner：板块扫描增加「处在箱体内震荡」）────────
   后端 `load_sector_box_table`（日频缓存；实算在后台单飞，调用线程只排序）。 */
const SECTOR_BOX_TTL_MS = 300000;
let _sectorBoxTable = { data: null, ts: 0, inflight: false };

function renderSectorBoxTable(d) {
  const el = document.getElementById("sectorBoxBody");
  const meta = document.getElementById("sectorBoxMeta");
  if (!el) return;
  const rows = (d && d.rows) || [];
  if (!rows.length) {
    el.innerHTML = '<div class="empty">箱体扫描计算中…（首次约 10~15 秒，算完自动出现）</div>';
    return;
  }
  if (meta) {
    meta.textContent = `计算 ${(d && d.computed_at) || ""} · 共 ${rows.length} 个板块 · `
      + `其中震荡 ${rows.filter(r => r.osc).length} 个 · 跨日重算（今天 ${(d && d.date) || ""}）`;
  }
  const ST = {
    osc: ['📦 震荡', '#f0b90b'], above: ['突破上沿', '#f85149'], below: ['跌破下沿', '#3fb950'],
    break: ['异动', '#f0883e'], up: ['上行', '#f0883e'], down: ['下行', '#3fb950'],
    edge: ['箱内偏边', '#8b949e'],
  };
  const posTxt = (r) => {
    if (r.pos == null) return "—";
    if (r.pos > 100) return "破上沿";
    if (r.pos < 0) return "破下沿";
    return r.pos + "%";
  };
  const cls = v => (v > 0 ? "up" : v < 0 ? "down" : "cell-dim");
  el.innerHTML = `<table class="h-table"><thead><tr>
      <th>板块</th><th style="text-align:center">状态</th>
      <th class="num" title="现价在箱体内的分位（0=下沿 100=上沿）">位置</th>
      <th class="num" title="前 30 日箱体振幅 (hi-lo)/lo">振幅</th>
      <th class="num" title="前 30 日箱体拟合日斜率（%/日）">斜率</th>
      <th class="num" title="现价距箱体上沿 / 下沿的距离">距上沿/下沿</th>
    </tr></thead><tbody>` + rows.map(r => {
      const st = ST[r.state] || ST.edge;
      return `<tr>
        <td><a href="javascript:void(0)" style="color:inherit;text-decoration:underline dotted"
               onclick='selectStarBoard(${JSON.stringify(r.board)})'>${esc(r.board)}</a></td>
        <td style="text-align:center;color:${st[1]};font-weight:${r.osc ? 700 : 400}">${st[0]}</td>
        <td class="num">${posTxt(r)}</td>
        <td class="num ${r.osc ? "" : "cell-dim"}">${r.amp != null ? r.amp + "%" : "—"}</td>
        <td class="num ${cls(r.slope)}">${r.slope != null ? (r.slope > 0 ? "+" : "") + r.slope + "%/日" : "—"}</td>
        <td class="num cell-dim">${r.up_dist != null ? r.up_dist + "% / " + r.dn_dist + "%" : "—"}</td>
      </tr>`;
    }).join("") + `</tbody></table>
    <div class="cell-dim" style="font-size:10px;margin-top:3px">
      判据：箱体由<b>前 30 日</b>建立（振幅 ≤20%、日斜率 ≤0.2%），最近 10 日未突破（上下 1% 缓冲），
      现价在箱体内 8%~92% ⇒ <b style="color:#f0b90b">📦 震荡</b>。仅描述形态，不是买卖信号。
    </div>`;
}

async function loadSectorBoxTable(force) {
  const el = document.getElementById("sectorBoxBody");
  if (!el || _sectorBoxTable.inflight) return;
  const now = Date.now();
  if (!force && _sectorBoxTable.data && now - _sectorBoxTable.ts < SECTOR_BOX_TTL_MS) {
    renderSectorBoxTable(_sectorBoxTable.data);
    return;
  }
  _sectorBoxTable.inflight = true;
  try {
    const d = await apiCall("load_sector_box_table");
    _sectorBoxTable.data = d || null;
    _sectorBoxTable.ts = Date.now();
    renderSectorBoxTable(d || {});
    if (d && d.warming) setTimeout(() => loadSectorBoxTable(true), 6000);
  } catch (e) { /* 静默，下一轮再试 */ }
  finally { _sectorBoxTable.inflight = false; }
}

/* ── 板块 × 情绪周期（顺/逆）表（2026-11-28 owner）──────────────────────────
   后端 `load_sector_cycle`（日频缓存，后台单飞实算 ~30s）：
   超额相关 = corr(板块超额日收益, 综合温度日变化)。描述性统计，不是买卖信号。 */
const SECTOR_CYCLE_TTL_MS = 300000;
let _sectorCycle = { data: null, ts: 0, inflight: false };

function renderSectorCycle(d) {
  const el = document.getElementById("sectorCycleBody");
  if (!el) return;
  if (_isScrolling()) { _deferHeavy("sectorCycle", () => renderSectorCycle(d)); return; }
  const meta = document.getElementById("sectorCycleMeta");
  const rows = (d && d.rows) || [];
  if (!rows.length) {
    el.innerHTML = '<div class="empty">板块情绪周期表准备中…（首次约 30 秒，算完自动出现）</div>';
    return;
  }
  if (meta) {
    meta.textContent = `计算 ${d.computed_at || ""} · 区间 ${d.start || ""} ~ ${d.end || ""}`
      + ` · ${rows.length} 个板块 · 近 ${d.days || 120} 个交易日`;
  }
  const badge = c => c === "顺"
    ? '<span style="color:#f85149;font-weight:700">顺</span>'
    : c === "逆" ? '<span style="color:#3fb950;font-weight:700">逆</span>'
      : '<span class="cell-dim">中</span>';
  const cls = v => v > 0.0005 ? "up" : v < -0.0005 ? "down" : "cell-dim";
  el.innerHTML = `<table class="h-table" style="width:100%"><thead><tr>
      <th>板块</th><th style="text-align:center">类别</th>
      <th class="num">超额相关</th>
      <th class="num" title="综合温度每 +10 点，该板块的超额收益（%，已剔除全池等权 beta）">温度+10点</th>
      <th class="num">t</th><th class="num">原始相关</th><th class="num">样本</th>
    </tr></thead><tbody>` + rows.map(r => `<tr>
      <td>${esc(r.board)}</td><td style="text-align:center">${badge(r.cls)}</td>
      <td class="num ${cls(r.ex_corr)}">${r.ex_corr >= 0 ? "+" : ""}${Number(r.ex_corr).toFixed(2)}</td>
      <td class="num ${cls(r.beta10)}">${r.beta10 >= 0 ? "+" : ""}${Number(r.beta10).toFixed(2)}%</td>
      <td class="num ${cls(r.t)}">${r.t >= 0 ? "+" : ""}${Number(r.t).toFixed(1)}</td>
      <td class="num cell-dim">${r.corr >= 0 ? "+" : ""}${Number(r.corr).toFixed(2)}</td>
      <td class="num cell-dim">${r.n}</td>
    </tr>`).join("") + "</tbody></table>";
}

async function loadSectorCycle(force) {
  const el = document.getElementById("sectorCycleBody");
  if (!el || _sectorCycle.inflight) return;
  const now = Date.now();
  if (!force && _sectorCycle.data && now - _sectorCycle.ts < SECTOR_CYCLE_TTL_MS) {
    renderSectorCycle(_sectorCycle.data);
    return;
  }
  _sectorCycle.inflight = true;
  try {
    const d = await apiCall("load_sector_cycle", 120);
    _sectorCycle.data = d || null;
    _sectorCycle.ts = Date.now();
    renderSectorCycle(d || {});
    if (d && d.warming) setTimeout(() => loadSectorCycle(true), 8000);
    else setTimeout(() => loadSectorCycle(true), SECTOR_CYCLE_TTL_MS);
  } catch (e) { /* 静默：下一轮再试 */ }
  finally { _sectorCycle.inflight = false; }
}

/* ---- 盘中实时 ---- */
/* 「无趋势状态」不能只是一句空话：`intraday_state.json` 由 core/signal_engine 写，
   2026-09-14 之后引擎没再跑过 ⇒ 文件一直停在旧日期。这里把**源文件的日期**摆出来，
   一眼分清"今天没趋势"还是"数据源已经一个月没更新"。 */
function _trendEmptyHtml(st) {
  const d = (st && st.date) ? String(st.date) : "";
  if (!d) return '<div class="empty">无趋势状态（intraday_state.json 为空）</div>';
  let days = null;
  try {
    const t = new Date(d + "T00:00:00").getTime();
    if (!isNaN(t)) days = Math.floor((Date.now() - t) / 86400000);
  } catch (e) { /* 忽略 */ }
  const stale = days != null && days > 1;
  return `<div class="empty">无趋势状态${stale
    ? `<span class="cell-dim" style="font-size:11px">　（intraday_state.json 最后更新 ${esc(d)}，`
      + `已 ${days} 天未刷新 —— 盘中状态引擎未运行）</span>`
    : ""}</div>`;
}

function _liveTitleHtml() {
  return `盘中状态
        <span class="cell-dim" style="font-weight:normal;font-size:11px">上：近${turnoverHistDays >= 700 ? "3年" : "1年"}全市场成交额 · 下：个股趋势（intraday_state.json · 10s 刷新）
          <span style="margin-left:6px">
            <button class="mini-btn ${turnoverHistDays === 250 ? "primary" : ""}" onclick="setTurnoverHistDays(250)">近1年</button>
            <button class="mini-btn ${turnoverHistDays === 750 ? "primary" : ""}" onclick="setTurnoverHistDays(750)">近3年</button>
          </span>
        </span>`;
}

function renderLive(live, isToday) {
  // P1-10：帧记忆 —— 页面隐藏期间只更新它、跳过 DOM 写入，回可见时按最新帧补画。
  window._lastLiveFrame = { live: live || null, isToday: !!isToday };
  const el = document.getElementById("liveBody");
  const tag = document.getElementById("liveTag");
  if (!isToday) {
    if (document.hidden) return;       // P1-10
    el.innerHTML = '<div class="empty">选择今天（' + state.date + '）查看盘中实时数据</div>';
    tag.style.display = "none";
    return;
  }
  tag.style.display = "";
  tag.textContent = "LIVE";

  const liveState = live.intraday_state || {};
  const trends = liveState.trend_regimes || {};
  const cycle = liveState.cycle_count || {};
  const buyCount = liveState.buy_count || {};
  const sellCount = liveState.sell_count || {};

  // 盘中状态卡
  const trendCards = Object.keys(trends).map(code => {
    const t = trends[code];
    const st = t.state || "—";
    const cls = st === "STRONG_BULL" || st === "BULL" ? "regime-uni_up"
      : st === "STRONG_BEAR" || st === "BEAR" ? "regime-uni_down"
      : "regime-range";
    const bCnt = buyCount[code] || 0, sCnt = sellCount[code] || 0;
    const cdTxt = [];
    return `
      <div class="card" style="margin-bottom:8px;padding:10px 14px">
        <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px">
          <div><b>${esc(code)}</b> <span class="regime-chip-live ${cls}">${esc(st)}</span>
            <span class="cell-dim">conf ${fmt(t.confidence, 2)} · RSI ${fmt(t.last_rsi, 0)}</span></div>
          <div class="cell-dim mono">买×${bCnt} 卖×${sCnt} ${cdTxt.join(" ")}</div>
        </div>
      </div>`;
  }).join("");
  const trendHtml = trendCards || _trendEmptyHtml(liveState);

  // 2026-12-17（架构级滚动性能）：**壳只建一次** —— 原来每 10s 用 innerHTML 重建整块
  // liveBody（detach/reinsert 两张 ECharts 容器 + 整卡 DOM），滚动中每 10s 必顿一下；
  // 现在骨架常驻，每拍只更新「趋势卡文字 / 标题按钮」两个子容器，图表节点与实例原地复用。
  // P1-4③/P1-10：只在页面可见且「盘中实时」tab 激活时写 DOM；滚动期间延后到停止后补画。
  const _liveBodyVisible = !document.hidden && _signalsTabActive();
  if (_liveBodyVisible && _isScrolling()) {
    _deferHeavy("live", () => renderLive(live, isToday));
    return;
  }

  if (_liveBodyVisible) {
    const hasShell = !!el.querySelector("[data-live-shell]");
    if (!hasShell) {
      el.innerHTML = `
    <div class="card" data-live-shell="1">
      <div class="card-title" id="liveTitleSpan">${_liveTitleHtml()}</div>
      <div id="turnoverHistMsg" class="cell-dim" style="font-size:11px"></div>
      <div id="turnoverHistSlot"><div id="turnoverHistChart" style="height:130px"></div></div>
      <div class="cell-dim" style="font-size:10px;margin:-2px 0 8px">
        <span style="color:${TURNOVER_UP}">■</span> 放量（较前一交易日）
        <span style="color:${TURNOVER_DOWN};margin-left:8px">■</span> 缩量
        <span style="color:${TURNOVER_LIVE};margin-left:8px">■</span> 今日进行中（不判放缩）
        <span style="color:${TURNOVER_MA5};margin-left:8px">━</span> ${TURNOVER_MA5_N}日均量（不含今日）
        <span id="turnoverBseNote"></span>
      </div>
      <div id="liveTrendCards">${trendHtml}</div>
    </div>
    <div class="card" data-live-shell="1" style="margin-top:8px">
      <div class="card-title">全市场 今日 vs 昨日 累计增量/缩量
        <span class="cell-dim" style="font-weight:normal;font-size:11px">累计成交额差 = 今日累计 − 昨日同一时刻累计 · 盘中实时（每 10s 刷新）</span>
      </div>
      <div id="turnoverDeltaMeta" class="cell-dim" style="font-size:11px;margin-bottom:4px"></div>
      <div id="turnoverDeltaSlot"><div id="turnoverDeltaChart" style="height:160px"></div></div>
      <div class="cell-dim" style="font-size:10px;margin-top:-2px">
        <span style="color:${TURNOVER_UP}">■</span> 增量/放量（今日累计 &gt; 昨日同期）
        <span style="color:${TURNOVER_DOWN};margin-left:10px">■</span> 缩量
        <span style="color:#ffd166;margin-left:10px">━</span> 累计量差（当前 − 昨日同期）
      </div>
    </div>`;
      window._liveTitleSig = _liveTitleHtml();
      window._liveTrendSig = trendHtml;
    } else {
      const titleHtml = _liveTitleHtml();
      if (window._liveTitleSig !== titleHtml) {
        const titleEl = document.getElementById("liveTitleSpan");
        if (titleEl) titleEl.innerHTML = titleHtml;
        window._liveTitleSig = titleHtml;
      }
      if (window._liveTrendSig !== trendHtml) {
        const tc = document.getElementById("liveTrendCards");
        if (tc) tc.innerHTML = trendHtml;
        window._liveTrendSig = trendHtml;
      }
    }
    // 近1年成交额柱状图 + 今日vs昨日累计量差：容器节点常驻 ⇒ 原地 setOption，不闪不重建
    drawTurnoverHist();
    drawTurnoverDelta();
  }
  // 🧭 市场风向标已**搬出** #liveBody（独立 section，自带调度）—— 原来长在这里，
  //   被 refreshLive 每 10s 整体覆写 ⇒ 点开板块后一直跳闪（2026-10-13 实测）。
}

/* ================= 报警音 + 闪烁横幅 ================= */
let audioCtx = null;
function ensureAudio() {
  try {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) audioCtx = new AC();
    }
    if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
  } catch (e) { /* 无音频环境静默 */ }
  return audioCtx;
}

function beepTone(ctx, freq, when, dur) {
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.type = "square";
  osc.frequency.value = freq;
  gain.gain.setValueAtTime(0.25, when);
  gain.gain.exponentialRampToValueAtTime(0.001, when + dur);
  osc.connect(gain); gain.connect(ctx.destination);
  osc.start(when); osc.stop(when + dur + 0.02);
}

function playAlert(kind) {
  try {
    const sw = document.getElementById("alertSound");
    if (sw && !sw.checked) return;   // 报警音开关关闭
    const ctx = ensureAudio();
    if (!ctx) return;
    const t0 = ctx.currentTime + 0.02;
    if (kind === "PANIC_SELL") {       // 五连最长促音（660Hz）
      for (let i = 0; i < 5; i++) beepTone(ctx, 660, t0 + i * 0.2, 0.14);
    } else if (kind === "SELL_HIGH") { // 高频三连（880Hz）
      for (let i = 0; i < 3; i++) beepTone(ctx, 880, t0 + i * 0.2, 0.12);
    } else if (kind === "PRICE_UP") {  // 画框上破：三连短促高音（清脆，2026-10-28）
      for (let i = 0; i < 3; i++) beepTone(ctx, 1568, t0 + i * 0.11, 0.07);
    } else if (kind === "PRICE_DOWN") { // 画框下破：三连低音（与上破区分）
      for (let i = 0; i < 3; i++) beepTone(ctx, 740, t0 + i * 0.13, 0.09);
    } else if (kind === "JIANCANG") {  // 建仓 四连促音（520Hz）
      for (let i = 0; i < 4; i++) beepTone(ctx, 520, t0 + i * 0.18, 0.14);
    } else {                           // 买入/加仓 低频三连（440Hz）
      for (let i = 0; i < 3; i++) beepTone(ctx, 440, t0 + i * 0.2, 0.12);
    }
  } catch (e) { /* 音频异常不影响横幅 */ }
}

const DEC_CN = { SELL_HIGH: "卖出", BUY_LOW: "买入", ADD_POS: "加仓", PANIC_SELL: "恐慌卖" };
const DEC_ICON = { SELL_HIGH: "🔴", BUY_LOW: "🟢", ADD_POS: "🔵", PANIC_SELL: "⛔" };

function pushAlert(s) {
  alertStreamAdd(s);   // 统一告警流：建仓/加仓/买卖信号也滚进时间线
  const banner = document.getElementById("alertBanner");
  if (!banner) return;
  banner.style.display = "flex";
  const time = (s.scan_time || "").slice(11, 19) || "";
  const item = document.createElement("div");
  item.className = "alert-item";
  // 建仓/加仓信号：s.type ∈ {"建仓","加仓"}，用 score=composite_score；盘中信号用 decision
  let icon, label, scoreTxt, extraTxt, alertKind;
  if (s.type === "建仓" || s.type === "加仓") {
    icon = s.type === "建仓" ? "🔵" : "🟡";
    label = s.type;
    alertKind = "JIACANG";
    scoreTxt = `${fmt(s.composite_score, 0)}分`;
    extraTxt = s.suggested_qty ? ` 建议 ${fmt(s.suggested_qty, 0)}股@${fmt(s.suggested_price, 3)}` : "";
  } else {
    icon = DEC_ICON[s.decision] || "🔔";
    label = DEC_CN[s.decision] || s.decision;
    alertKind = s.decision;
    scoreTxt = `${fmt(s.score, 1)}分`;
    extraTxt = s.message ? ` <span style="font-size:12px">${esc(s.message)}</span>` : "";
  }
  item.innerHTML = `
    <span>${icon} ${label}信号 ${esc(s.name || s.code || "")}(${esc(s.code || "")})
    <span style="font-size:16px">${scoreTxt}</span> ${extraTxt} ${time}</span>
    <button class="close-btn" title="关闭">×</button>`;
  item.querySelector(".close-btn").addEventListener("click", () => {
    item.classList.add("fading");
    setTimeout(() => { item.remove(); if (!banner.children.length) banner.style.display = "none"; }, 800);
  });
  banner.appendChild(item);
  // 10s 自动淡出
  setTimeout(() => {
    if (item.isConnected) {
      item.classList.add("fading");
      setTimeout(() => { item.remove(); if (!banner.children.length) banner.style.display = "none"; }, 800);
    }
  }, 10000);
  // 报警音（方向区分）
  playAlert(alertKind);
}

/* ================= 增量信号轮询 ================= */
/* 2026-10-28：独立的 5s 信号轮询已下线 —— `poll_new_position_signals` 现在是
   `poll_live_bundle` 里的一个键，跟着 10s 的 live 拍一起回来（少一个常驻轮询器）。 */

/* 2026-10-18：休眠/长时间挂起恢复（或 JS 主线程被饿死 >60s）后，所有 setTimeout 会**同时到期**
   ⇒ live/console/signal/beacon/hunter 十几个接口在 1 秒内一起打到 pywebview 桥上，
   而 `evaluate_js` 是串行的 ⇒ 恢复瞬间反而更像"卡死"。
   处置：重新起一遍各轮询（先 stop 再 start 会清掉旧定时器、按原相位重新错开），
   风向标延后 2.5s 再拉，别和恢复瞬间的 UI 重建抢。 */
let _lastWakeRecovery = 0;
function _onWakeFromSleep(gapMs) {
  const now = Date.now();
  if (now - _lastWakeRecovery < 30000) return;      // 防抖：每次休眠只处理一次
  _lastWakeRecovery = now;
  try {
    // 实时轮询只在看"今天"时存在（历史日视图 loadAndRender 会 stopLivePoll）
    if (state.date === todayStr()) {
      stopLivePoll(); startLivePoll();
    }
    stopPoll(); startPoll();
    if (_beaconTimer) { clearTimeout(_beaconTimer); _beaconTimer = null; }
    setTimeout(() => { try { loadMarketBeacon(true); } catch (e) { /* 静默 */ } }, 2500);
    if (stockChartCode) startStockChartLive();
    statusEl(`已从休眠/挂起恢复（间隔 ${Math.round(gapMs / 1000)}s）· 已重新错峰轮询`, "ok");
  } catch (e) { /* 静默 */ }
}
/* `pre`（2026-10-28）：同上，bundle 已带回就不再多打一次桥。 */
async function pollSignals(pre) {
  const _apply = p => {
    if (p && !p.baseline && p.signals && p.signals.length) p.signals.forEach(pushAlert);
  };
  if (pre) { _apply(pre); return; }
  const date = state.date;
  if (!date) return;
  try {
    // 建仓/加仓信号（position_builder intraday signal）
    // （盘中做T信号轮询 poll_new_signals 已随 manual 做T 于 2026-09-14 下线）
    _apply(await apiCall("poll_new_position_signals", date));
  } catch (e) { /* 静默 */ }
}

/* ---- ② 图表 ---- */

/* ---- ③ 持仓对照 ---- */
function renderPositions(pos, nameMap) {
  const el = document.getElementById("positionsBody");
  const cur = (pos && pos.current) || {};
  // fix 2026-08-20: 只显示有效持仓(qty>0)，已清仓的(qty=0)不进对照表
  const codes = Object.keys(cur).filter(c => (cur[c] && (cur[c].qty || 0) > 0));
  if (!codes.length) {
    el.innerHTML = '<div class="empty">无持仓数据</div>';
    return;
  }
  const tMode = (pos && pos.t_mode) || {};
  const k2b = ((pos && pos.k2) || {}).by_code || {};
  const k3b = ((pos && pos.k3) || {}).by_code || {};
  const prevDate = (pos && pos.prev_date) || "—";

  const rows = codes.map(code => {
    const s = cur[code];
    const nm = s.name || (nameMap || {})[code] || code;
    const tm = tMode[code];
    const tmBadge = tm ? `<span class="badge ${tm === "long" ? "t-long" : "t-short"}">${tm === "long" ? "正T" : "反T"}</span>` : "";
    const prev = (pos && pos.snapshot_prev && pos.snapshot_prev[code]) || {};
    const k2v = k2b[code], k3v = k3b[code];
    const drift = k3v ? k3v.drift : null;
    const costDelta = k2v ? k2v.delta : null;
    // 从 accountsDetail 获取账户 broker 信息
    const acctDetail = state.accountsDetail && state.accountsDetail[s.account] ? state.accountsDetail[s.account] : {};
    const brokerTip = acctDetail.broker ? `title="${esc(acctDetail.broker)}"` : "";
    return `
      <tr>
        <td>${esc(nm)} <span class="mono cell-dim">${esc(code)}</span> ${tmBadge}</td>
        <td class="cell-dim" ${brokerTip}>${esc(s.account || "")} ${esc(s.type || "")}</td>
        <td class="num">${fmt(s.qty, 0)}</td>
        <td class="num"><span class="hl">${fmt(s.base, 0)}</span></td>
        <td class="num cell-dim">${fmt(prev.base, 0)}</td>
        <td class="num ${drift === null ? "neutral" : clsOf(drift)}">${drift === null ? "—" : (drift > 0 ? "+" : "") + fmt(drift, 0)}</td>
        <td class="num cell-dim">${esc(k3v && k3v.attribution ? k3v.attribution : "—")}</td>
        <td class="num">${fmt(s.cost, 3)}</td>
        <td class="num cell-dim">${fmt(prev.cost, 3)}</td>
        <td class="num ${costDelta === null ? "neutral" : clsOf(costDelta)}">${costDelta === null ? "—" : (costDelta > 0 ? "+" : "") + fmt(costDelta, 3)}</td>
        <td class="num cell-dim">${fmt(s.pre_close, 3)}</td>
      </tr>`;
  }).join("");

  el.innerHTML = `
    <div class="card">
      <table>
        <thead><tr>
          <th>股票</th><th>账户/类型</th><th class="num">持股</th><th class="num">目标底仓</th>
          <th class="num">前日底仓</th><th class="num">K3漂移</th><th>归因</th>
          <th class="num">成本</th><th class="num">前成本</th><th class="num">K2Δ</th><th class="num">昨收</th>
        </tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <div class="cell-dim" style="font-size:11px;margin-top:8px">
        当前 holdings.json vs 前日快照（${esc(prevDate)}）· T模式来自 t_mode.json（正T=先买后卖 / 反T=先卖后买）
      </div>
    </div>`;
}

/* ---- ④ 信号结算 ---- */
function renderSettle(settle, sigStat, nameMap) {
  const el = document.getElementById("settleBody");
  const byCode = (settle && settle.by_code) || {};
  const sigs = sigStat || {};
  const codes = Object.keys(sigs).length ? Object.keys(sigs)
    : Object.keys(byCode);
  if (!codes.length) {
    el.innerHTML = '<div class="empty">无信号数据</div>';
    return;
  }
  // 按买卖信号数总和排序
  codes.sort((a, b) =>
    ((sigs[b] ? (sigs[b].sell_signals || 0) + (sigs[b].buy_signals || 0) : 0))
    - ((sigs[a] ? (sigs[a].sell_signals || 0) + (sigs[a].buy_signals || 0) : 0)));

  const rows = codes.map(code => {
    const nm = (nameMap || {})[code] || code;
    const s = sigs[code] || {};
    const sc = byCode[code] || {};
    const buyW = sc.BUY_LOW, sellW = sc.SELL_HIGH;
    return `
      <tr>
        <td>${esc(nm)} <span class="mono cell-dim">${esc(code)}</span></td>
        <td>${dayTypeBadge(s.day_type)}</td>
        <td class="num">${s.buy_signals || 0}</td>
        <td class="num cell-dim">${fmt(s.max_buy_score, 1)}</td>
        <td class="num">${s.sell_signals || 0}</td>
        <td class="num cell-dim">${fmt(s.max_sell_score, 1)}</td>
        <td>${wrCell(buyW)}</td>
        <td>${wrCell(sellW)}</td>
        <td class="num ${clsOf(s["day_ret%"])}">${fmt(s["day_ret%"])}%</td>
        <td class="num cell-dim">${fmt(s["振幅%"])}%</td>
      </tr>`;
  }).join("");

  el.innerHTML = `
    <div class="card">
      <table>
        <thead><tr>
          <th>股票</th><th>日型</th>
          <th class="num">买信号</th><th class="num">买max分</th>
          <th class="num">卖信号</th><th class="num">卖max分</th>
          <th>买结算</th><th>卖结算</th>
          <th class="num">日涨跌</th><th class="num">振幅</th>
        </tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <div class="cell-dim" style="font-size:11px;margin-top:8px">结算 = close-only 口径：WIN/FAIL 为该方向信号当日结算胜负 · 买max分/卖max分为全 tick 最高分</div>
    </div>`;
}

/* ---- ⑥ 建仓扫描 ---- */
/* 仓位结构列（2026-10-11）：**建仓表 / 持仓体检 / 猎手板块个股 共用同一真源与同一渲染**
   （后端 `r.structure` / `s.structure`，均由 `_pb_struct_get` 出）。
   ⚠️ 是**结构参考、不是买卖信号**——机械按「阶段2加仓/阶段3减仓」做仓位择时经实测无正贡献；
   「破前低就清仓」−30pp 强有害；唯一有证据的动作是「破位后在**下档支撑**挂限价补仓」
   （改善成本结构、不提高期望）。tooltip = 后端 `format_structure` 全文（单一真源）。 */
function structSummaryHtml(st) {
  st = st || {};
  if (st.pending || (!st.ok && !st.reason)) {
    return `<span class="cell-dim" title="结构层后台计算中（整池首轮约10~30s，之后按30min时段刷新）">⏳</span>`;
  }
  if (!st.ok) {
    return `<span class="cell-dim" title="${esc(st.reason || "结构层不可用")}">—</span>`;
  }
  const broke = !!st.broke_stop;
  const badge = broke
    ? (st.refill_valid ? `<span class="badge signal">⚠️已破位</span>`
                       : `<span class="badge weak">已破位·超期</span>`)
    : `<span class="badge hold">持有</span>`;
  const stop = (st.stop_level == null) ? "—" : st.stop_level;
  const disc = (st.discount_pct == null) ? "" : `｜折价${st.discount_pct}%`;
  const stale = (st.data_asof && st.data_asof.stale)
    ? ` <span style="color:#ffb454" title="${esc(st.data_asof.stale_reason || "")}">⚠️陈旧</span>` : "";
  return `${badge}<div class="cell-dim" style="font-size:11px">止损${esc(String(stop))}｜${esc(st.stage10 || "")}｜30m${esc(st.mid_trend_30 || "")}${esc(disc)}${stale}</div>`;
}
function structCellHtml(st) {
  return `<td style="text-align:center;line-height:1.6" title="${esc((st || {}).text || "仓位结构不可用")}">${structSummaryHtml(st)}</td>`;
}

/* 30min MA5 状态（**纯展示列**，owner 要求看盘感）。
   ⚠️ **实测无前瞻信息量**：977只×361日，状态/跃迁 × 站上/跌破 四个口径，在「同日同 bar-of-day」
   对照下 |diff| ≤ 0.03pp、|t| ≤ 2.4（n=35万~130万）。朴素对照给出的「−0.343pp t=−25.5」是
   **日内时段伪影**，勿采信。⇒ 本列**不参与任何判定/评分/择时**，只是把原始状态摆出来。
   依据 doc/research/2026-10-11_30min站上MA5_作仓位依据实验.md */
const MA5_WARN = "⚠️ 本项实测无前瞻信息量（状态与跃迁、站上与否四个口径，同日同bar-of-day对照下 |diff| ≤ 0.03pp、|t| ≤ 2.4）⇒ 仅供参考，不参与任何判定。依据：doc/research/2026-10-11_30min站上MA5_作仓位依据实验.md";
function ma5CellHtml(st, cls) {
  st = st || {};
  const _c = cls ? ` class="${cls}"` : "";
  if (st.pending || (!st.ok && !st.reason)) {
    return `<td${_c} style="text-align:center"><span class="cell-dim" title="结构层后台计算中">⏳</span></td>`;
  }
  if (!st.ok || st.ma5_30min == null) {
    return `<td${_c} style="text-align:center" title="${esc((st.reason || "无 30min 数据") + "　" + MA5_WARN)}"><span class="cell-dim">—</span></td>`;
  }
  const up = !!st.above_ma5_30;
  const n = st.bars_since_ma5_cross;
  const title = `30min MA5 = ${st.ma5_30min}　现价${up ? "站上" : "跌破"}${n == null ? "" : `，距上次翻转 ${n} 根 30min`}。　${MA5_WARN}`;
  return `<td${_c} style="text-align:center;line-height:1.5" title="${esc(title)}"><b class="${up ? "up" : "down"}">${up ? "站上" : "跌破"}</b><div class="cell-dim" style="font-size:10px">${n == null ? "" : n + "根"}</div></td>`;
}

/* 日线三态（2026-11-04 owner：「日线阶段改成只有空头、多头、震荡；多头=60日均线朝上」）。
   判据只有一条：MA60 的 20 个交易日变化率 s20 = MA60_t / MA60_{t-20} − 1
     · 多头 = s20 > +3%　· 空头 = s20 < −3%　· 震荡 = |s20| ≤ 3%（60日线一个月几乎没动）
   ⚠️ 不能写成「今天 MA60 > 昨天 MA60」：符号版实测震荡占比≈0% ⇒ 三态退化成两态。
   ⚠️ 实测（977只×2017-09~2026-10 / 156万股票·日）：分布 多头31% / 震荡39% / 空头30%，
   未来20日横截面超额 多头 +0.05% ≈ 震荡 +0.03% > **空头 −0.35%(t=−3.5)**，H=5/10/20 排序一致、
   两个半窗「空头最差」都成立。效应量小 ⇒ 只作状态描述，不是买卖信号。
   依据 t_io/validation/daily_stage/exp3_ma60_three_stage.py */
const MA60_FLAT_PCT = 0.03;   // 与后端 core/position_structure.MA60_FLAT_PCT 同值（只用于 tooltip 展示，改一处要同步）
const DAY_STAGE_TIP = "日线三态（描述状态）：多头=MA60 近20个交易日上涨>3%；空头=MA60 近20日下跌>3%；震荡=其余（60日线走平，±3%以内）。"
  + "⚠️ 实测(977只×2017-2026/156万股票·日)：分布 多头31%/震荡39%/空头30%；未来20日超额 多头 +0.05% ≈ 震荡 +0.03% > 空头 −0.35%(t=−3.5)，H=5/10/20 排序一致。仅作状态描述，不是买卖信号。";
/* 日线阶段徽标（2026-11-04 owner：「多头用红色 logo 显示」）。
   多头 = 红色圆点徽标（`.badge.bull`，与 A 股「涨红」同源）；震荡/空头保持普通小字。
   未知码（旧四阶段 4 或数据不足）返回空串，由调用方兜底显示。 */
const STAGE3_LABEL = { 1: "多头", 2: "震荡", 3: "空头" };
function dayStageBadgeHtml(code) {
  const c = Number(code);
  if (!STAGE3_LABEL[c]) return "";
  if (c === 1) return '<span class="badge bull">● 多头</span>';
  return `<span style="font-size:12px">${esc(STAGE3_LABEL[c])}</span>`;
}

function dayStageCellHtml(st) {
  st = st || {};
  if (st.pending || (!st.ok && !st.reason)) {
    return `<td style="text-align:center"><span class="cell-dim" title="结构层后台计算中">⏳</span></td>`;
  }
  if (!st.ok || !st.stage_daily) {
    return `<td style="text-align:center" title="${esc((st.reason || "日线数据不足") + " " + DAY_STAGE_TIP)}"><span class="cell-dim">—</span></td>`;
  }
  // 把这票的 MA60 20 日变化率也写进 tooltip —— 否则「为什么是震荡」只能靠猜
  const _sl = (st.ma60_slope20 == null || isNaN(Number(st.ma60_slope20)))
    ? "" : `MA60 20日变化 ${Number(st.ma60_slope20) > 0 ? "+" : ""}${Number(st.ma60_slope20).toFixed(2)}%`
      + `（阈值 ±${(MA60_FLAT_PCT * 100).toFixed(0)}%）。`;
  const _badge = dayStageBadgeHtml(st.stage_daily_code)
    || `<span style="font-size:12px">${esc(st.stage_daily)}</span>`;
  return `<td style="text-align:center" title="${esc(st.stage_daily + "。" + (_sl ? " " + _sl : "") + " " + DAY_STAGE_TIP)}">${_badge}</td>`;
}

/* 实时涨幅（2026-10-12，owner 要求）：**建仓表** 与 **猎手个股行** 共用同一渲染。
   两处数据源不同（建仓表=load_quotes 每 10s 叠加；猎手=后端本轮行情快照的 change_pct），
   但展示口径必须一致 ⇒ 收成一个 helper，别各写一份。
   ⚠️ 取不到必须显示 "—" 而不是 0.00%：本仓踩过"把无数据画成平盘"的坑
      （盘前假当日根就让 600362 误报破 5 日线），涨跌幅尤其不能猜。 */
function pctHtml(v, tip) {
  if (v === null || v === undefined || v === "" || isNaN(Number(v))) {
    return `<span class="cell-dim" title="${esc(tip ? tip + "；本行暂未取到" : "暂未取到")}">—</span>`;
  }
  const n = Number(v);
  const cls = n > 0.05 ? "up" : n < -0.05 ? "down" : "cell-dim";
  // ⚠️ 用 toFixed(2) 而**不是** `fmt(n,2)`：后者是 `maximumFractionDigits`（最多两位），
  //    会把 +3.50% 打成 +3.5%、0 打成 +0%。涨跌幅一列必须**定宽两位**，否则数字对不齐、
  //    且 0 与 0.00 看起来像两种东西（冒烟测试实测踩到）。
  const txt = `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
  return tip ? `<span class="${cls}" title="${esc(tip)}">${txt}</span>`
             : `<span class="${cls}">${txt}</span>`;
}

/* 「5日线」观察列（2026-10-11，owner 要求）：显示**得分**里那个 −70 扣分的触发标志，
   便于看"被砍到 0 的那批票后来怎么样"——它是决定是否保留该扣分的观察依据。
   ⚠️ 实测（977只×2265日）「站上MA5」的横截面 IC 为**负**（−0.018, t=−6.9，两半窗一致），
   即被扣分的那批（未站上）后续反而略好。扣分按 owner 决定**暂不修改**。 */
/* 【20日线观察】（2026-10-14 owner：由「5日线观察」改口径）。
   ⚠️ **刻意不显示 −70**：得分里那个 −70 悬崖扣分走的是 **5 日线**（owner 决定保留），
   与本列看的 20 日线**不是同一条线** —— 挂在一起就是误导。 */
const MA20_OBS_TIP = "是否站上 20 日线。**观察列，不驱动任何判定**。"
  + "⚠️ 「得分」里那个 −70 悬崖扣分走的是 **5 日线**口径（owner 决定保留），与本列无关，故本列不显示 −70。";
/* `detail`（可选，2026-10-14）：把 MA20 具体数值等明细挂到**所有**分支的 tooltip 尾部。
   持仓体检列要显示 MA20 现值；建仓表/猎手表不传 → 行为与原来完全一致。 */
/* 【均线状态列·通用】（2026-10-19 起先只做 5 日线；2026-10-20 owner：选股猎手该列改用 **20 日线**）。
   口径：`v` 决定颜色/文字（站上=绿、未站上=`belowColor`、无数据=— 不猜），
   `otherV` 只是**另一条**均线的状态，降级进 tooltip、不占列。
   ⚠️ 得分里那个 −70 悬崖走的是 **5 日线**；本列看哪条线由调用方传 `n` 决定，别在 tooltip 里
   把两条线说成同源（那正是误导）。 */
function ma20FlagCellHtml(v, missingTip, detail) {
  const _d = detail ? "　" + detail + "。" : "";
  if (v === true) return `<td style="text-align:center" title="${esc("站上 20 日线。" + _d + MA20_OBS_TIP)}"><span class="cell-dim">站上</span></td>`;
  if (v === false) return `<td style="text-align:center" title="${esc("未站上 20 日线。" + _d + MA20_OBS_TIP)}"><b class="down">破位</b></td>`;
  return `<td style="text-align:center" title="${esc(missingTip || "无该特征（旧数据/未扫描）")}"><span class="cell-dim">—</span></td>`;
}

/* 当日「均线回站」+ **突破时刻**（2026-10-23 owner：「建仓信号扫描 / 30分钟风险体检 / 异常监控池
   里，某只票当日刚刚突破 5/10/20/30/60 日线，请标注出突破的时间」）。
   三张表**共用本渲染器**（同 `ma20FlagCellHtml` / `structCellHtml` 的做法，别各写一份）。
   数据 = 后端 `ma_reclaim`：`{pending}` 后台算中 | `{na}` 非当日视图 | `{ma:{5:{time,ma,dev_pct}}}`。 */
function maReclaimInnerHtml(v, missingTip) {
  if (!v) return `<span class="cell-dim" title="${esc(missingTip || "当日均线回站：未计算")}">—</span>`;
  if (v.pending) return `<span class="cell-dim" title="当日分钟数据后台计算中（约 5~20s，自动补齐）">⏳</span>`;
  if (v.na) return `<span class="cell-dim" title="只有「今天」的视图才有突破时刻（历史日没有当日分钟数据）">—</span>`;
  const ma = v.ma || {};
  const _basis = v.basis ? `均线基准 ${v.basis}` : "";
  const keys = Object.keys(ma).sort((a, b) => Number(a) - Number(b));
  if (!keys.length) {
    return `<span class="cell-dim" title="${esc("今天没有新站上 5/10/20/30/60 日线" + (_basis ? `（${_basis}）` : ""))}">—</span>`;
  }
  return keys.map(k => {
    const x = ma[k] || {};
    // 2026-10-27：kind=="vrev" = 盘内先跌破、之后收回（昨收本来就在 MA 上方，不算"回站"）。
    // 与飞书「站上5/10日线」的 V 反转分支同一口径，尾巴加 V 让两种来源一眼可分。
    const _v = x.kind === "vrev";
    const tip = `${k} 日线：${x.time} 首次站上（MA=${x.ma}，现价高出 ${x.dev_pct}%`
      + (_v ? "；口径=盘内V反转（今日曾跌破后拉回）" : "")
      + (_basis ? `；${_basis}` : "") + "）";
    return `<span class="badge t-long" title="${esc(tip)}">${k}日 ${esc(x.time || "")}${_v ? " V" : ""}</span>`;
  }).join(" ");
}
function maReclaimCellHtml(v, missingTip) {
  return `<td style="text-align:center;white-space:nowrap">${maReclaimInnerHtml(v, missingTip)}</td>`;
}

/* 偏离 365 日线（2026-10-23 owner：「把四张表的『理由/依据』列改成偏离365日线百分比」）
   = (现价 − MA365) / MA365 × 100。A 股口径：正=红、负=绿；日线不足 365 根 → —（不猜）。
   注意 `reason` 不丢：塞进同一格的 tooltip。 */
/* 偏离 365 日线 = **风险灯**（2026-10-28 owner：「研究下偏离多少会有风险，有风险红、没风险绿」）。

   阈值来自本轮实验（`scripts/experiment/dev365_risk_20261028.py` →
   `doc/research/2026-10-28_偏离365日线_风险阈值实验.md`；前复权 766,843 股票·日 / 2,648 只，
   分半窗两段同形）。把「风险」拆成四族指标，不只看收益方向：

     dev365 档   样本     P(5日回撤>10%)   P(>15%)   5日收益   超额     t
     【基线】   766,843        11.07%      3.74%    +0.50%   0.00    —
     ≤ −60          511        39.33%     25.83%    −4.09%  −3.28  −5.29   ← 唯一显著负收益
     −60~−45      1,457        19.77%      9.13%    +1.08%  +1.04  −0.05
     −45~−35      6,529         9.70%      2.85%    +1.78%  +1.71  +2.41   ← 超跌反弹
     −5~+5      123,419         6.59%      2.00%    +0.46%  −0.16  −0.65   ← 最"安全"的平台
     +30~+45     75,309        13.44%      4.28%    +0.60%  −0.01  −3.99
     +45~+60     44,950        17.96%      5.92%    +0.47%  −0.05  −0.92
     +60~+80     35,327        22.55%      8.45%    +0.48%  +0.04  −0.86
     +80~+120    31,909        28.26%     11.08%    +0.29%  +0.02  −1.69
     > +120      21,980        38.18%     18.06%    +0.17%  +0.15  +0.72

   ⇒ **正偏越极端，回撤概率单调翻倍**（6.6% → 18.0%(+45~60) → 22.6%(+60~80) → 38.2%(>120)），
     而收益不再变好（>120 档 5 日 +0.17%；更早那段 −0.17%）⇒ 红线取 **+60**（约 2× 基线）。
   ⇒ **负偏只有 ≤−60 是真风险**（收益 −4.09%、超额 −3.28%、t=−5.29）；−60~−45 只有回撤翻倍、
     没有负收益证据；−45~−35 反而是超跌反弹。所以下方红线从旧的 −20 **收窄到 −45**。
   ⚠️ 颜色 = **风险灯**，与涨跌红绿无关；绿色只是"没超风险门限"，**不是看多**。 */
const DEV365_WARN_UP = 60;      // ≥ +60%（约 12% 的股票·日）⇒ 红
const DEV365_WARN_DOWN = -45;   // ≤ −45%（约 0.3%）⇒ 红
function dev365Warn(n) {
  if (n >= DEV365_WARN_UP) {
    return { dir: "↑", pct: "约 12%", text: "年线上方偏离 ≥+" + DEV365_WARN_UP + "%",
             why: "该档 5 日内回撤 >10% 的概率 22.6%（基线 11.1%，约 2 倍），>120% 档到 38.2% 且收益不再变好" };
  }
  if (n <= DEV365_WARN_DOWN) {
    return { dir: "↓", pct: "约 0.3%", text: "年线下方偏离 ≤" + DEV365_WARN_DOWN + "%",
             why: "≤−60% 档 5 日收益 −4.09%、超额 −3.28%（t=−5.29）；−60~−45 档回撤概率也翻倍（19.8%）" };
  }
  return null;
}
function dev365InnerHtml(v) {
  if (v == null || v === "" || isNaN(Number(v))) return '<span class="cell-dim">—</span>';
  const n = Number(v);
  const w = dev365Warn(n);
  // 颜色 = 风险灯（2026-10-28）：超门限 ⇒ 红，未超 ⇒ 绿。与涨跌红绿无关。
  const cls = w ? "up" : "down";
  const base = `<b class="${cls}">${n >= 0 ? "+" : ""}${n.toFixed(2)}%</b>`;
  if (!w) return base;
  const tip = w.text + `（全市场 ${w.pct} 的股票·日）\n${w.why}\n`
    + "⚠️ 颜色只是「风险灯」，不是看空信号";
  return base + ` <span class="badge approach" title="${esc(tip)}">⚠${w.dir} 高风险</span>`;
}
function dev365Tip(v, extra) {
  let t = "偏离 365 日线 = (现价 − 365 日均线) / 365 日均线"
    + "\n着色 = 风险灯：≥ +" + DEV365_WARN_UP + "% 或 ≤ " + DEV365_WARN_DOWN + "% ⇒ 红，其余 ⇒ 绿"
    + "（绿色 = 未超风险门限，**不是看多**）";
  if (v == null || v === "" || isNaN(Number(v))) {
    t += "\n（该票日线不足 365 根，无法计算）";
  }
  if (extra) t += String.fromCharCode(10) + extra;
  return t;
}
function dev365CellHtml(v, extra, cls) {
  return `<td class="num ${cls || ""}" style="text-align:center" title="${esc(dev365Tip(v, extra))}">`
    + dev365InnerHtml(v) + `</td>`;
}

/* 5 日乖离度（2026-10-28 owner：「各板块加一列 5日乖离度」）
   =（现价 − 5 日均线）/ 5 日均线 × 100，**描述列，不是买卖信号**。

   阈值与措辞全部来自实测（`tmp/bias5_study.py` → `doc/research/2026-10-28_5日乖离度_次日调整概率实验.md`；
   前复权 235 万股票·日 / 5,529 只，分半窗两段同号）：

     bias5 桶      样本      次日振幅   次日跌>1%   次日涨>1%   次日收益
     (0,  3]    799,828      3.61%     31.8%      28.0%     +0.02%
     (3,  8]    246,530      5.43%     39.6%      34.1%     +0.13%
     (8, 15]     50,632      7.89%     43.6%      41.9%     +0.51%
     (15,∞)      11,952     10.80%     43.8%      48.8%     +1.45%

   ⇒ **「偏离越大、次日越容易跌」不成立**：升的是**波动**（振幅 3.6%→10.8%，两侧同时变多），
     而 ≥+15% 时「涨>1%」反超「跌>1%」、次日收益 +1.45%（超额 +1.56%，t≈9；最近一年 +1.55%/t=9.3、
     前五年 +2.00%/t=6.4，两段同号）。「次日下跌概率」的峰值只在一个窄带 +4~+6%（≈53% vs 基线 50%），
     高 3pp，扣成本没有交易价值。
   ⇒ 本列只提示「离 5 日线太远 ⇒ 次日振幅明显变大」，**不提示方向**。 */
const BIAS5_RED = 8;          // 门限（owner 2026-10-28：**超过这个数报红**，未超过显示绿）
/* 四张表（建仓信号扫描 / 持仓30min体检 / 异常监控池 / 选股猎手）共用的表头 tooltip。 */
const BIAS5_TH_TITLE = "5 日乖离度 =（现价 − 5 日均线）/ 5 日均线 × 100。**着色 = 门限灯**："
  + `≥ +${BIAS5_RED}% 标红并加 ⚠，否则显示绿色（负乖离也是绿，但它同样放大波动，见单元格 tooltip）。`
  + "描述列，不参与任何判定/排序。实测（前复权 235 万股票·日，分半窗两段同号）：乖离升高放大的是"
  + "**次日振幅**（3.6% → 7.9% → 10.8%），不是方向 ——「跌>1%」与「涨>1%」同步升，"
  + "≥+15% 时涨的反超跌的（次日收益 +1.45%）；「次日下跌概率」峰值只在 +4~+6%"
  + "（≈53% vs 基线 50%），高 3pp 无交易价值";
const BIAS5_WARN_DOWN = -8;   // 仅用于 tooltip 文案（负乖离同样放大波动）
function bias5Hot(n) { return Number(n) >= BIAS5_RED; }
/* 颜色（owner 2026-10-28 指定，与 A 股「涨红跌绿」无关，是**门限灯**）：
   乖离 < 门限 → 绿；乖离 ≥ 门限 → 红。 */
function bias5Color(n) { return bias5Hot(n) ? "up" : "down"; }
function bias5InnerHtml(v) {
  if (v == null || v === "" || isNaN(Number(v))) return '<span class="cell-dim">—</span>';
  const n = Number(v);
  const base = `<b class="${bias5Color(n)}">${n >= 0 ? "+" : ""}${n.toFixed(2)}%</b>`;
  if (!bias5Hot(n)) return base;
  return base + ` <span class="badge approach" title="${esc(bias5Tip(n))}">⚠↑ 超门限</span>`;
}
function bias5Tip(v, extra) {
  let t = "5 日乖离度 =（现价 − 5 日均线）/ 5 日均线"
    + `\n着色 = 门限灯（与涨跌红绿无关）：≥ +${BIAS5_RED}% 红、否则绿`;
  if (v == null || v === "" || isNaN(Number(v))) {
    t += "　（该票日线不足 5 根，无法计算）";
  } else {
    const n = Number(v);
    t += `　当前 ${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
    if (n >= 15) {
      t += "\n实测：该档次日振幅 10.8%（常态 3.6%），但「涨>1%」48.8% **反超**「跌>1%」43.8%，"
        + "次日收益均值 +1.45%（超额 +1.56%，t≈9，分半窗两段同号）⇒ 强趋势延续，不是见顶";
    } else if (n >= BIAS5_RED) {
      t += "\n实测：该档次日振幅 7.9%（常态 3.6%），「跌>1%」43.6% 与「涨>1%」41.9% 几乎持平，"
        + "次日收益均值 +0.51% ⇒ 波动放大，**不是**方向信号";
    } else if (n > 0) {
      t += "\n实测：「次日下跌概率」峰值只在 +4~+6%（约 53% vs 基线 50%），只高 3pp 且次日收益仍为正，没有交易价值";
    } else if (n <= BIAS5_WARN_DOWN) {
      t += "\n⚠️ 注意：负乖离这一侧**同样**放大波动（次日振幅 6.6~8.3%，「跌>1%」41~43%），"
        + "但按门限规则仍显示绿色 —— 颜色只表示「没超上沿门限」，不代表这里安全";
    } else {
      t += "\n实测：±3% 以内是 **72.7%** 的股票·日（常态），次日无可用的方向性差异";
    }
    t += "\n⚠️ 本列只描述「离 5 日线多远」，**不参与任何判定/排序**（与「偏离365日线」同性质）";
  }
  if (extra) t += String.fromCharCode(10) + extra;
  return t;
}
/* 多窗口用：日线 MA5 由后端 `_daily_ma_bundle` 给，**已含当日现价**（与乖离率口径一致），
   直接反算即可，零额外请求。 */
function bias5FromDma(dma, price) {
  const m = dma ? Number(dma.ma5) : NaN;
  const p = Number(price);
  if (!isFinite(m) || m <= 0 || !isFinite(p) || p <= 0) return null;
  return (p / m - 1) * 100;
}
function bias5CellHtml(v, extra, cls) {
  return `<td class="num ${cls || ""}" style="text-align:center" title="${esc(bias5Tip(v, extra))}">`
    + bias5InnerHtml(v) + `</td>`;
}

/* 近5日涨幅（2026-12-02 owner）：现价 / 5 个交易日前收盘 − 1。
   **描述列**（这 5 天整体涨了还是跌了），不参与任何判定/排序；A股口径红涨绿跌。 */
function chg5CellHtml(v, extra, cls) {
  const tip = "近5日涨幅 = 现价 / 5 个交易日前收盘 − 1（描述列，不参与判定/排序）"
    + (extra ? String.fromCharCode(10) + extra : "")
    + ((v == null || v === "" || isNaN(Number(v))) ? String.fromCharCode(10) + "（该票日线不足 6 根，无法计算）" : "");
  if (v == null || v === "" || isNaN(Number(v))) {
    return `<td class="num cell-dim ${cls || ""}" style="text-align:center" title="${esc(tip)}">—</td>`;
  }
  const n = Number(v);
  return `<td class="num ${cls || ""}" style="text-align:center" title="${esc(tip)}">`
    + `<b class="${n > 0 ? "up" : n < 0 ? "down" : "cell-dim"}">`
    + `${n >= 0 ? "+" : ""}${n.toFixed(2)}%</b></td>`;
}

/* 近 30 日上涨次数占比（2026-10-30 owner：五个表各加一列）。
   = 最近 30 个交易日里**收盘上涨**的天数 / 30 × 100（数据来自后端 `up30`，不足 31 根给 —）。
   ⚠️ **描述列**：衡量"这一个月涨的天数多不多"（持续性/胜率口径），**不是涨幅** ——
   两天大涨 + 28 天阴跌，占比也可能只有 7%。不参与任何判定/排序。 */
function up30Tip(v, prev, extra) {
  let t = "近30日上涨次数占比 = 最近 30 个交易日里收盘上涨的天数 / 30 × 100"
    + "\n描述列（持续性/胜率口径，**不是涨幅**）：两天大涨 + 28 天阴跌也可能只有 7%"
    + "\n红 = 45%~55% 且较5日前上升（研究里未来5日绝对收益/胜率最高的一档）；其余绿；灰=判不了"
    + "\n箭头 = 与 **5 个交易日前**的同口径占比比较：▲ 上升 · ▼ 下降 · → 持平";
  t += "\n\n研究判词（2.10M 股票·日，2023-08~2026-10，次日开盘进场持 5 日）："
    + "\n· IC = −0.026（t −3.3）：占比越高，未来 5 日越差 —— 是**反指**，不是动量"
    + "\n· 红色档：均值 +0.33%、胜率 47.8%、相对大盘超额 −0.07pp（t −0.95）"
    + "\n· ≥55 且上升反而最差：+0.21%、胜率 46.5%、中位 −0.42%；≥70 且上升 −0.50%、胜率 42.8%"
    + "\n· 所以红/绿只表示『落在历史最不差的一档』，**不构成交易信号**（扣成本后无优势）";
  if (v == null || v === "" || isNaN(Number(v))) {
    t += "\n\n（该票日线不足 31 根，无法计算）";
  } else if (prev == null || prev === "" || isNaN(Number(prev))) {
    t += "\n\n（日线不足 36 根，没有 5 个交易日前的同口径值 —— 判不了升降，不着红绿）";
  } else {
    const d = Number(v) - Number(prev);
    t += "\n\n较 5 个交易日前 " + Number(prev).toFixed(1) + "% → " + Number(v).toFixed(1) + "%"
      + "（" + (d > 0 ? "上升 +" : d < 0 ? "下降 " : "持平 ") + d.toFixed(1) + "pp）";
  }
  if (extra) t += String.fromCharCode(10) + extra;
  return t;
}
/* 状态着色（2026-10-30 研究；owner 要求「满足=红 / 不满足=绿」）。
   研究（`doc/research/2026-10-30_近30日上涨占比_升降_未来5日.md`）：
     · up30 与未来 5 日收益 **负相关**（IC −0.026，t −3.25）：越高越差；
     · 「高占比 + 上升」是最差的一族（≥55 升：胜率 46.5%、中位 −0.42%；≥70 升：−0.50%、42.8%）；
     · 绝对收益/胜率最高的一档是 **45%~55% 且上升**（+0.33%、胜率 47.8%），
       但它相对大盘仍 −0.07pp（t −0.95）⇒ 红/绿是"最不差"的标记，**不是交易信号**。
   判不了方向（缺 up30_prev）→ 灰，不硬涂绿（数据不足 ≠ 不满足）。 */
const UP30_RED_LO = 45, UP30_RED_HI = 55;
function up30State(v, prev) {
  if (v == null || v === "" || isNaN(Number(v))) return null;
  if (prev == null || prev === "" || isNaN(Number(prev))) return null;
  const n = Number(v), p = Number(prev);
  return (n >= UP30_RED_LO && n < UP30_RED_HI && n > p) ? "on" : "off";
}
/* 方向箭头。形状=升/降/平，颜色跟随**状态**（红=满足 / 绿=不满足 / 灰=判不了）。 */
function up30ArrowHtml(v, prev, cls) {
  if (v == null || v === "" || prev == null || prev === "") return "";
  const d = Number(v) - Number(prev);
  if (isNaN(d)) return "";
  const c = cls || "cell-dim";
  if (d > 0) return ` <span class="${c}" style="font-size:10px">▲</span>`;
  if (d < 0) return ` <span class="${c}" style="font-size:10px">▼</span>`;
  return ' <span class="cell-dim" style="font-size:10px">→</span>';
}
function up30InnerHtml(v, prev) {
  if (v == null || v === "" || isNaN(Number(v))) return '<span class="cell-dim">—</span>';
  const n = Number(v);
  const st = up30State(v, prev);
  const cls = st === "on" ? "up" : (st === "off" ? "down" : "cell-dim");
  return `<b class="${cls}">${n.toFixed(1)}%</b>` + up30ArrowHtml(v, prev, cls);
}
function up30CellHtml(v, prev, extra, cls) {
  return `<td class="num ${cls || ""}" style="text-align:center" title="${esc(up30Tip(v, prev, extra))}">`
    + up30InnerHtml(v, prev) + `</td>`;
}
const UP30_TH = `<th class="num" title="最近 30 个交易日里**收盘上涨**的天数 / 30 × 100。**描述列**（持续性/胜率口径，不是涨幅）：两天大涨+28天阴跌也可能只有 7%；不参与任何判定/排序。着色（2026-10-30 研究，2.10M 股票·日）：红 = 45%~55% 且较 5 日前上升（未来 5 日绝对收益/胜率最高的一档，但仍无超额）；其余绿；判不了方向灰。箭头 = 与 5 个交易日前的同口径占比比较：▲ 上升 / ▼ 下降 / → 持平">近30日上涨<br><span style="font-size:9px;opacity:.6">次数占比·红=45~55升</span></th>`;
/* 近5日涨幅（2026-12-02 owner）：现价 / 5 个交易日前收盘 − 1。**描述列**，红=涨绿=跌。 */
const CHG5_TH = `<th class="num" title="近5日涨幅 = 现价 / 5 个交易日前收盘 − 1。**描述列**：正=这 5 个交易日整体上涨（红）、负=下跌（绿）；不参与任何判定/排序。日线不足 6 根显示 —">近5日涨幅<br><span style="font-size:9px;opacity:.6">(价/5日前−1)</span></th>`;

/* 时机条件列（2026-10-16 owner：「选股猎手的时机条件列与建仓信号扫描的该列保持一致」）。
   **建仓信号扫描 / 选股猎手 共用本渲染**（同 `structCellHtml`/`dayStageCellHtml`/`pctHtml` 的做法），
   别再各写一份 —— 此前猎手侧**硬编码只列 3 个条件键**，与真源脱钩，代价是：
     · 10-15 给真源 `gui.COND_LABELS` 加了 `t_ma20`/`t_ma5` 两条**硬约束**（正是"解释 NO-GO
       为什么 NO-GO"的两条），猎手侧漏改 ⇒ **同一只票在猎手表里 4 个圆点、在建仓表里 7 个**；
     · tooltip 也不同源（猎手拿 `build_reason` 当 title，与建仓表的逐条「通过/未过」不是一回事）。
   `labels` 一律传**后端下发的 `cond_labels`**（`gui.COND_LABELS` 单一真源），前端不再维护副本。
   `isNoData` ⇒ 整格 `—`：**数据不足 ≠ 全部未通过**（画成 6 个空心圆是在编造结论）。 */
function condCellHtml(conds, labels, isNoData, vetoList) {
  const _c = conds || {};
  const _keys = Object.keys(labels || {});
  if (isNoData) {
    return `<td><span class="cond" title="数据不足：未参与条件判定">—</span></td>`;
  }
  const dots = _keys.map(k =>
    _c[k] === undefined ? `<span class="cell-dim">·</span>`
      : _c[k] ? `<span class="on">●</span>` : `<span class="off">○</span>`).join("");
  const vetoed = _c.t_veto === false;
  const vetoDot = vetoed
    ? `<span title="否决因子触发：${esc((vetoList || []).join("、") || "爆量/偏离MA60")}">🚫</span>`
    : `<span class="cell-dim" title="否决因子（爆量≥3倍20日均量 / 偏离MA60>+20%）：未触发">·</span>`;
  const title = _keys.map(k => `${labels[k]}:${_c[k] ? "通过" : "未过"}`).join(" · ")
    + ` · 否决因子:${vetoed ? "触发" : "未触发"}`;
  return `<td><span class="cond" title="${esc(title)}">${dots}${vetoDot}</span></td>`;
}


/* 板块内 龙头/中军/杂毛（2026-10-11，owner 需求）：**描述性方位标签**，不是信号。
   规则：龙头=板块内当日涨幅第1；中军=其余成交额前3（资金核心）；杂毛=其余；板块<8只不标。
   ⚠️ **实测无前瞻区分度**（977池×2009日，行业口径、同板块同日配对、按日聚类 t、分半窗）：
      涨幅头名 vs 杂毛 H=5 仅 −0.021pp(t=−0.40)；成交额头名 **−0.302pp(t=−5.7)**；
      连板龙头 H=1 −0.112pp(t=−1.71)；**分半窗符号翻转**(h1 +0.282 / h2 −0.217)。
      效应量 ±0.05~0.13pp 远低于往返成本 ⇒ 只看方位，勿当依据。
   依据 doc/research/2026-10-11_板块内龙头中军杂毛_分层实验.md */
/* 「还在更新」的统一标记（2026-10-11，owner：展开板块后各列空着，不知道是不是在更新）。
   ⚠️ 必须与「确实没有数据」区分开：前者显示 ⏳ 且带说明，后者才是 "—"。 */
const UPDATING_HTML = '<span class="cell-dim" style="font-size:11px" title="正在更新…（数据尚未返回，稍后自动填上）">⏳</span>';

const TIER_TIP = "板块内方位标签（描述性，非信号）：龙头=本板块当日涨幅第1；中军=其余成交额前3（资金核心）；杂毛=其余。"
  + "⚠️ 实测该分层**无前瞻区分度**（四种定义×四个持有期≈全无差异，分半窗符号翻转，效应量远低于交易成本）⇒ 仅供盘面方位感，不参与任何判定与排序。";
// 2026-10-20：静态 龙头/中军（后端 tier_static，机器人/军工板块整治的研究定性标签）。
// ◆ 前缀 + tooltip 带定性理由，与动态当日分层徽章区分；静态标签与当日涨跌无关。
const TIER_STATIC_TIP = "研究定性标签（2026-10-20 板块整治，机器人/军工）：按产业链地位核实，与当日涨跌无关。";
function tierBadge(t, isStatic, reason) {
  const st = isStatic ? "◆" : "";
  const tip = isStatic
    ? `【研究定性·${t}】${reason ? reason + "。" : ""}${TIER_STATIC_TIP}`
    : `【${t}】${TIER_TIP}`;
  // 2026-12-11 owner：龙头/中军不用颜色区分，改用符号（▲龙头 / ●中军）；
  // 徽章只做「符号 + 加粗文字」，不搞凸起阴影（阴影会让字糊，醒目交给整行的凸起）。
  if (t === "龙头") return `<span style="font-weight:800;font-size:12px;letter-spacing:1px;color:#f85149" title="${esc(tip)}">${st}▲龙头</span>`;
  if (t === "中军") return `<span style="font-weight:700;font-size:12px;letter-spacing:1px;color:#f85149" title="${esc(tip)}">${st}●中军</span>`;
  if (t === "杂毛") return `<span style="display:inline-block;padding:1px 7px;border-radius:10px;background:rgba(139,148,158,.13);color:#8b949e;font-size:10px" title="${esc(tip)}">杂毛</span>`;
  return '<span class="cell-dim">—</span>';
}
/* 整行凸起（2026-12-11 owner）：龙头/中军**整行**外阴影凸起 + 白描边，一眼挑出。
   表格是 border-collapse:separate（.h-table），tr 的外阴影能正常渲染。 */
function tierRowStyle(t) {
  // 柔和凸起：小 blur + 低透明度，去掉刺眼的白描边（2026-12-11 owner 反馈「头晕」）
  if (t === "龙头") return "box-shadow:0 2px 6px rgba(0,0,0,.35);";
  if (t === "中军") return "box-shadow:0 1px 3px rgba(0,0,0,.2);";
  return "";
}

/* 把实时行情叠加到建仓表行（价 + 涨幅）。**两处都必须调**：
   ① 10s 的 `load_quotes` 路径；② `refresh_pb` 回来的新 payload —— 后者会**整体替换**
   `state.payload.position_builder`，不叠的话刚填上的实时值会被下一次渲染洗掉（本文件既有
   同类教训：技术标签曾因同样的"覆盖再渲染"一会儿有一会儿无，见 refresh_pb 处注释）。
   ⚠️ 不新增涨跌幅到 scan trace：那是扫描时刻的快照，与"实时"语义不同，两者别混。 */
function applyQuotesToPB(pb) {
  const qs = state.quotes || [];
  if (!pb || !pb.rows || !qs.length) return pb;
  const pxMap = {};
  qs.forEach(x => { pxMap[x.code] = { price: x.price, pct: x.change_pct, mktcap: x.mktcap }; });
  pb.rows.forEach(r => {
    const q = pxMap[r.code];
    if (!q) return;
    if (q.price != null) r.price = q.price;
    r.change_pct = q.pct;
    if (q.mktcap != null) r.mktcap = q.mktcap;      // 市值列（2026-10-22）
    // 破5日线实时重算（2026-12-11 owner：盘中变红不及时）：MA5=(sum4+现价)/5，
    // 写回 timing_features.above_ma5 ⇒ renderPB 整行底色随实时价即时切换。
    const _s4 = r.build_ma5_prev4_sum;
    if (_s4 != null && isFinite(Number(_s4)) && Number(_s4) > 0 && q.price != null) {
      const _ma5 = (Number(_s4) + q.price) / 5;
      const _tf = Object.assign({}, r.timing_features || {});
      _tf.above_ma5 = q.price > _ma5;
      r.timing_features = _tf;
    }
  });
  return pb;
}

/* 持仓体检表「现价」列的 10s 级 DOM 叠加（2026-10-13）：OB 表自身 45~60s 才整体重拉一次，
   现价原先冻结到手动「🔄 刷新」。数据本来就在 `state.quotes`（10s live 轮询顺手拉的），
   直接 patching 单元格，零后端成本。单元格由 renderOB 打 data-obcode 标记。 */
/* 2026-12-17：PB 表「价 / 涨幅 / 市值 / 行底色（站上5日线）」的 10s 级就地叠加。
   不重建整表 DOM（renderPB 只在 refresh_pb 新数据真变化时走）。 */
function _applyQuotesToPBDom() {
  const qs = state.quotes || [];
  if (!qs.length) return;
  const pxMap = {}, chgMap = {}, mcMap = {};
  qs.forEach(x => {
    const c = String(x.code || "").split("_")[0];
    if (x.price != null) pxMap[c] = x.price;
    if (x.change_pct != null) chgMap[c] = x.change_pct;
    if (x.mktcap != null) mcMap[c] = x.mktcap;
  });
  const _set = (el, html) => {
    if (el && el.__pbH !== html) { el.innerHTML = html; el.__pbH = html; }
  };
  document.querySelectorAll("#pbBody td[data-pbpx]").forEach(td => {
    const c = td.getAttribute("data-pbpx");
    const px = pxMap[c];
    if (px == null) return;
    _set(td, fmt(px) + `<div style="font-size:10px">${
      pctHtml(chgMap[c], "实时涨幅（随行情每 10s 刷新）")}</div>`);
  });
  document.querySelectorAll("#pbBody td[data-pbmc]").forEach(td => {
    const c = td.getAttribute("data-pbmc");
    const mc = mcMap[c];
    if (mc != null) _set(td, hunterMktcapHtml({ mktcap: mc }));
  });
  document.querySelectorAll("#pbBody tr[id^='pb-row-']").forEach(tr => {
    const c = String(tr.id || "").slice("pb-row-".length);
    const px = pxMap[c];
    if (px == null) return;
    const s4 = parseFloat(tr.getAttribute("data-ma5sum") || "NaN");
    if (!isFinite(s4) || s4 <= 0) return;
    const above = px > (s4 + px) / 5;
    const bg = above ? "rgba(63,185,80,.10)" : "rgba(248,81,73,.12)";
    if (tr.style.backgroundColor !== bg) tr.style.backgroundColor = bg;
  });
}

function applyQuotesToOB() {
  const qs = state.quotes || [];
  if (!qs.length) return;
  const pxMap = {}, chgMap = {}, mcMap = {};
  qs.forEach(x => {
    const c = String(x.code || "").split("_")[0];
    if (x.price != null) pxMap[c] = x.price;
    if (x.change_pct != null) chgMap[c] = x.change_pct;
    if (x.mktcap != null) mcMap[c] = x.mktcap;      // 市值列（2026-10-22）
  });
  document.querySelectorAll("#obBody td[data-obcode]").forEach(td => {
    const c = String(td.getAttribute("data-obcode") || "").split("_")[0];
    const px = pxMap[c];
    if (px != null) {
      // 2026-12-02：与建仓表「价/涨幅」同款，现价下面带实时涨幅
      const _h = fmt(px, 2) + `<div style="font-size:10px">${
        pctHtml(chgMap[c], "实时涨幅（随行情每 10s 刷新）")}</div>`;
      if (td.innerHTML !== _h) td.innerHTML = _h;
    }
  });
  document.querySelectorAll("#obBody td[data-obmkt]").forEach(td => {
    const mc = mcMap[String(td.getAttribute("data-obmkt") || "").split("_")[0]];
    if (mc != null) { const _h = hunterMktcapHtml({ mktcap: mc }); if (td.innerHTML !== _h) td.innerHTML = _h; }
  });
  // 破5日线实时切换（2026-12-11 owner：盘中变红不及时 → 10s 用实时价重算 MA5，随现价即时变红/复原）
  document.querySelectorAll("#obBody tr[data-obrow]").forEach(tr => {
    const c = String(tr.getAttribute("data-obrow") || "").split("_")[0];
    const sum4 = parseFloat(tr.getAttribute("data-ma5sum") || "NaN");
    const px = pxMap[c];
    if (!isFinite(sum4) || sum4 <= 0 || px == null) return;
    const ma5 = (sum4 + px) / 5;
    const broke = px < ma5;
    const _bg = broke ? "rgba(248,81,73,.10)" : "";
    if (tr.style.background !== _bg) tr.style.background = _bg;
    const badge = tr.querySelector("span[data-obma5]");
    if (badge) {
      const _h = broke
        ? `<span class="badge t-short" title="【日线口径】今收 < 日线5日均线（破五日线只卖不买）。实测：现价 ${fmt(px, 3)} < 日线均线 ${fmt(ma5, 3)}">⚠️破5日线</span>`
        : "";
      if (badge.innerHTML !== _h) badge.innerHTML = _h;
    }
  });
}

/* 破5日线徽章实时（2026-12-11 owner：各表技术标签「破5日线」盘中变红不及时）：
   遍历所有 `span[data-ma5badge]`（各表技术标签列里的空容器），用所在行的 `data-ma5sum`
   （近4根收盘之和）+ state.quotes 实时价重算 MA5，破线填红徽章、站上清空。 */
function applyMa5Badges() {
  const qs = state.quotes || [];
  if (!qs.length) return;
  const pxMap = {};
  qs.forEach(x => { const c = String(x.code || "").split("_")[0]; if (x.price != null) pxMap[c] = x.price; });
  document.querySelectorAll("span[data-ma5badge]").forEach(badge => {
    const tr = badge.closest("tr");
    if (!tr) return;
    const c = String(badge.getAttribute("data-ma5badge") || "").split("_")[0];
    const s4 = parseFloat(tr.getAttribute("data-ma5sum") || "NaN");
    const px = pxMap[c];
    if (!isFinite(s4) || s4 <= 0 || px == null) return;
    const ma5 = (s4 + px) / 5;
    const _h = px < ma5
      ? `<span class="badge t-short" title="【日线口径】今收 < 日线5日均线（破五日线只卖不买）。实测：现价 ${fmt(px, 3)} < 日线均线 ${fmt(ma5, 3)}">⚠️破5日线</span>`
      : "";
    if (badge.innerHTML !== _h) badge.innerHTML = _h;
  });
}

/* ================= 异常监控池（2026-10-22 owner）=================
   放在「建仓信号扫描」下面的**手动**自选监控表：上面输代码/名称加入，行内 × 删除。
   **列与样式刻意与建仓表一致**——单元格全部复用共享 helper（verdictBadge / condCellHtml /
   ma20FlagCellHtml / hunterPriceHtml / hunterMktcapHtml）；「时机条件」本来就是四张表一个渲染器
   （见 condCellHtml 注释），这里绝不再抄一份。
   数据由后端 `load_abnormal_pool` 现算（`_hunter_build_conformance` → build_decision，零网络）。 */
let _abnRows = [];
let _abnLoadedAt = 0;
let _abnInflight = false;
let _abnPending = 0;      // 后端还有多少只「建仓符合度」没算完（>0 时 15s 短轮询补齐）

/* 涨停时间/累加的**可见**提示（2026-11-03 owner：「点了补涨停时间没有变化」——
   只看底部状态栏容易漏，改成留在表上方；空串 = 隐藏）。 */
function _abnNotice(html) {
  const el = document.getElementById("abnLimitNotice");
  if (!el) return;
  el.innerHTML = html || "";
  el.style.display = html ? "" : "none";
}

// 2026-11-29：异常监控池涨到 971 只，整表构造超过桥的 120s ⇒ 后端已分页，这里带页码。
const ABN_PAGE_SIZE = 150;
let _abnOffset = 0;
function abnGoto(offset) {
  _abnOffset = Math.max(0, offset | 0);
  loadAbnormalPool(true, _abnOffset);
}
function _renderAbnPager(d) {
  const box = document.getElementById("abnormalPoolBody");
  if (!box) return;
  let el = document.getElementById("abnPager");
  if (!el) {
    el = document.createElement("div");
    el.id = "abnPager";
    el.className = "cell-dim";
    el.style.cssText = "font-size:11px;margin:6px 0 2px;display:flex;gap:8px;align-items:center";
    box.parentNode.insertBefore(el, box.nextSibling);
  }
  const total = d && d.total != null ? d.total : null;
  const off = (d && d.offset) || 0;
  const lim = (d && d.limit) || ABN_PAGE_SIZE;
  if (total == null) { el.textContent = ""; return; }
  const from = total ? off + 1 : 0, to = Math.min(off + lim, total);
  el.innerHTML = `<button class="mini-btn" ${off <= 0 ? "disabled" : ""}
      onclick="abnGoto(${Math.max(0, off - lim)})">‹ 上一页</button>
    <span>第 <b>${from}</b>–<b>${to}</b> / 共 <b>${total}</b> 只</span>
    <button class="mini-btn" ${d.has_more ? "" : "disabled"}
      onclick="abnGoto(${off + lim})">下一页 ›</button>
    <span class="cell-dim">（按最近涨停日 → 加入时间排序；搜索框只过滤当前页）</span>`;
}

async function loadAbnormalPool(force, offset) {
  const box = document.getElementById("abnormalPoolBody");
  if (!box || _abnInflight) return;
  // 2026-10-23（GUI 卡顿排查）：这张表在「手动盘」tab 里，**切到别的 tab 就不该再轮询**——
  //   原来 `renderAll` 每 10s 无条件拉一次整表（建仓符合度 + 技术标签 + 行情），看不见也照跑。
  // ⚠️ 但**首次必须无条件加载**：启动时停在别的 tab（默认总览页）时 `renderAll` 只跑那一次，
  //   之后 `renderAll` 不再周期触发 ⇒ 一上来就把这张表永久卡成空表（owner 实报「股票都消失了」）。
  if (!force && _abnRows.length && !_tabActive("tab-signals")) return;
  // 两级刷新：行情（价/涨幅/市值）15s；整行（判定/得分/条件/标签，全来自日线缓存）60s。
  //   整行那部分每轮都要走 `_hunter_build_conformance` + 标签缓存，是这张表的主要 CPU。
  if (!force && _abnRows.length) {
    const _age = Date.now() - _abnLoadedAt;
    // 「均线突破时刻」是后台预热的（首轮 5~20s）⇒ 有 pending 时按 15s 重拉，别等满 60s；
    // 2026-11-03：池子涨到 100+ 只后后端改为**分批**算建仓符合度（每拍 ≤24 只），
    // 还有没算完的（d.pending>0）同样按 15s 短轮询，逐拍补齐。
    const _mrPending = _abnRows.some(r => (r.ma_reclaim || {}).pending);
    const _rowTTL = (_mrPending || _abnPending > 0) ? 15000 : 60000;
    if (_age < 15000) return;
    if (_age < _rowTTL) { _patchAbnormalQuotes(); return; }
  }
  // 涨停日期选择框：没填过就跟随全局选中日（用户改过就保留）
  const _di = document.getElementById("abnLimitDate");
  if (_di && !_di.value && state.date) _di.value = state.date;
  _abnInflight = true;
  try {
    const _off = (typeof offset === "number") ? offset : _abnOffset;
    const d = await apiCall("load_abnormal_pool", state.date || null, _off, ABN_PAGE_SIZE);
    _abnOffset = (d && d.offset) || _off;
    _abnRows = (d && d.rows) || [];
    _abnPending = (d && d.pending) || 0;
    _abnLoadedAt = Date.now();
    renderAbnormalPool(d || {});
    _renderAbnPager(d || {});
    _patchAbnormalQuotes();
    // 日期框跟随池里**最近一个有涨停数据的日期**（2026-11-03 实报：默认"今天"会让
    // 「补涨停时间」一只都匹配不上，看起来"点了没反应"）。用户显式改过则保留。
    const _di2 = document.getElementById("abnLimitDate");
    const _lds = _abnRows.map(x => x.limit_date).filter(Boolean).sort();
    if (_di2 && _lds.length && !_lds.includes(_di2.value)) _di2.value = _lds[_lds.length - 1];
  } catch (e) {
    const _m = esc((e && (e.message || e)) || "未知");
    box.innerHTML = `<div class="empty down">异常监控池加载失败：${_m}`
      + (/超时/.test(_m) || /积压/.test(_m)
        ? `<br><span class="cell-dim">池子很大（已分页，每页 150 只；本页冷算仍需十几秒），`
          + `下一轮会自动重试；算完的页会缓存，重试通常几秒就出。</span>`
        : "")
      + `</div>`;
  } finally { _abnInflight = false; }
}

/* 2026-11-09 owner：「异常监控池增加一个搜索框 搜索某只股之后只显示该股这一行」。
   纯前端按行过滤（代码/名称，部分匹配）；不改后端、不改 `_abnRows`，15s/60s 重绘后
   仍按输入框里的关键字过滤（renderAbnormalPool 末尾会再调一次）。Esc / 清空 = 恢复全部。 */
/* 日期段折叠（2026-11-15 owner：「日期可以闭合，默认闭合」）。key=涨停日期段（""=无涨停日期）。 */
let _abnCollapsed = {};
function toggleAbnDate(key) {
  _abnCollapsed[key] = !_abnCollapsed[key];
  applyAbnFilter();
}

function applyAbnFilter() {
  const body = document.getElementById("abnormalPoolBody");
  if (!body) return;
  const inp = document.getElementById("abnFilter");
  const q = ((inp && inp.value) || "").trim().toLowerCase();
  // 筛选时藏起连板天梯，只看明细表里匹配的那一行（2026-11-15）
  const ladder = document.getElementById("abnormalLadder");
  if (ladder) ladder.style.display = q ? "none" : "";
  let shown = 0, total = 0;
  body.querySelectorAll("tbody tr[data-abnrow]").forEach(tr => {
    total++;
    const hit = !q
      || String(tr.getAttribute("data-abnrow") || "").toLowerCase().includes(q)
      || String(tr.getAttribute("data-abnname") || "").toLowerCase().includes(q);
    // 日期段折叠：默认闭合；筛选时临时全部展开（只看匹配行），清空筛选恢复各自折叠态。
    const k = tr.getAttribute("data-abndate") || "";
    const collapsed = !q && !!_abnCollapsed[k];
    tr.style.display = (hit && !collapsed) ? "" : "none";
    if (hit) shown++;
  });
  // 日期头：折叠箭头随状态翻转；筛选时一并藏掉（只看匹配行）。
  body.querySelectorAll("tbody tr.abn-date-head").forEach(h => {
    const k = h.getAttribute("data-abndate") || "";
    h.style.display = q ? "none" : "";
    const caret = h.querySelector(".abn-caret");
    if (caret) caret.textContent = _abnCollapsed[k] ? "▸" : "▾";
  });
  // 题材头（2026-11-15）：随所属日期段一起折叠；筛选时藏掉（只看匹配行）。
  body.querySelectorAll("tbody tr.abn-theme-head").forEach(h => {
    const k = h.getAttribute("data-abndate") || "";
    h.style.display = (q || !!_abnCollapsed[k]) ? "none" : "";
  });
  const info = document.getElementById("abnFilterInfo");
  if (info) {
    info.textContent = q
      ? (shown ? `筛选「${q}」：显示 ${shown} / 共 ${total} 条涨停记录` : `筛选「${q}」：没有匹配的股票`)
      : "";
  }
}

/* 连板天梯（2026-11-15 owner：「显示方式参考连板天梯」）——
   今日涨停（连板中/今日首板/反包）按连板高度分列成天梯，一眼看高度结构；
   断板观察条放在下方，按断板天数分三组（D+1 最该盯：次日能否反包）。
   纯前端按 `limitup_phase`（后端 `_pool_rows` 已算好）分组，不改后端。 */
function ladderCellHtml(r) {
  const p = r.limitup_phase || {};
  const reb = p.rebound === true;
  const b = Number(p.board) || 0;
  const t = r.limit_time || "";
  const sealed = r.limit_sealed === true ? '<span class="lad-sealed">封</span>'
    : r.limit_sealed === false ? '<span class="cell-dim">未封</span>' : "";
  const cls = reb ? "rebound" : (b >= 4 ? "lb4" : b === 3 ? "lb3" : b === 2 ? "lb2" : "lb1");
  const tip = `${r.code} ${r.name} · ${p.phase || "—"}${b ? `·${b}板` : ""}`
    + ` · 涨停 ${t || "时间—"}`
    + (r.limit_sealed === true ? "封" : r.limit_sealed === false ? "未封" : "")
    + (r.limit_date ? ` · ${r.limit_date}` : "")
    + (r.reason_manual ? ` · ${r.reason_manual}` : "");
  return `<div class="lad-cell ${cls}" data-abnrow="${esc(r.code)}" data-abnname="${esc(r.name)}"
      ondblclick="openStockChart('${esc(r.code)}','${esc(r.name)}')" title="${esc(tip)}">
    <div class="lad-name">${reb ? "🔁 " : ""}${esc(r.name)}</div>
    <div class="lad-time">${t ? esc(t) : "—"}${sealed}</div>
  </div>`;
}

function renderAbnormalLadder(rows) {
  const el = document.getElementById("abnormalLadder");
  if (!el) return;
  if (!rows || !rows.length) { el.innerHTML = ""; return; }
  // 一票多日（2026-11-15）：同一只票每个涨停日各一行，但天梯只按「当前阶段」展示一次，
  // 先按 code 去重（阶段字段是同一只票各事件行共享的）。
  const seen = new Set();
  rows = rows.filter(r => { if (seen.has(r.code)) return false; seen.add(r.code); return true; });
  const p = r => (r.limitup_phase || {});
  const today = rows.filter(r => {
    const q = p(r);
    return q.gap === 0 && (q.phase === "连板中" || q.phase === "今日首板" || q.phase === "反包");
  });
  const broken = rows.filter(r => p(r).gap >= 1);
  const BUCKETS = [[1, "首板"], [2, "2板"], [3, "3板"], [4, "4板"], [5, "5板+"]];
  const buckets = { 1: [], 2: [], 3: [], 4: [], 5: [] };
  for (const r of today) {
    const b = Number(p(r).board) || 1;
    buckets[b >= 5 ? 5 : b].push(r);
  }
  for (const k in buckets) buckets[k].sort((a, b) =>
    String(a.limit_time || "99:99").localeCompare(String(b.limit_time || "99:99"))
    || String(a.code).localeCompare(String(b.code)));
  const parts = [];
  if (today.length) {
    const cols = BUCKETS.map(([k, label]) => {
      const cells = buckets[k].map(ladderCellHtml).join("");
      const hot = k >= 3 ? " hot" : "";
      const n = buckets[k].length;
      return `<div class="lad-col"><div class="lad-col-head${hot}">${label}`
        + (n ? `<span class="lad-count">${n}</span>` : "")
        + `</div>${cells}</div>`;
    }).join("");
    parts.push(`<div class="limitup-ladder">${cols}</div>`);
  }
  if (broken.length) {
    const groups = [
      ["断板D+1 · 盯反包", broken.filter(r => p(r).gap === 1), "d1"],
      ["断板回踩 2~3日", broken.filter(r => p(r).gap >= 2 && p(r).gap <= 3), ""],
      ["断板走远 ≥4日", broken.filter(r => p(r).gap >= 4), ""],
    ].filter(g => g[1].length);
    const chips = groups.map(([label, list, cls]) => {
      const cells = list.map(r => {
        const b = Number(p(r).board) || 0;
        const g = p(r).gap;
        const tip = `${r.code} ${r.name} · 断板 ${g} 日` + (b ? ` · 原${b}板` : "")
          + (r.reason_manual ? ` · ${r.reason_manual}` : "");
        return `<span class="broken-chip ${cls}" data-abnrow="${esc(r.code)}" data-abnname="${esc(r.name)}"
          ondblclick="openStockChart('${esc(r.code)}','${esc(r.name)}')" title="${esc(tip)}">`
          + `${esc(r.name)}${b ? `<span class="bc-board">${b}板</span>` : ""}</span>`;
      }).join("");
      return `<div class="broken-group"><span class="broken-label">${label}</span>${cells}</div>`;
    }).join("");
    parts.push(`<div class="broken-strip">${chips}</div>`);
  }
  el.innerHTML = parts.join("");
}

function renderAbnormalPool(d) {
  const el = document.getElementById("abnormalPoolBody");
  if (!el) return;
  if (_isScrolling()) { _deferHeavy("abn", () => renderAbnormalPool(d)); return; }
  const rows = d.rows || [];
  // 连板天梯（2026-11-15 owner：按连板高度分列 + 断板观察）——放在明细表上方，先渲染。
  renderAbnormalLadder(rows);
  if (!rows.length) {
    // 2026-11-24：后端冷算（646 只 43s）已挪后台，本拍回 warming —— 别显示成"池子是空的"
    el.innerHTML = d.warming
      ? '<div class="empty">⏳ 首次计算中（整表 646 只，约 1 分钟）…算完自动出现，无需操作</div>'
      : '<div class="empty">还没有加入任何股票。上面输代码/名称 → ＋加入</div>';
    applyAbnFilter();
    return;
  }
  const labels = d.cond_labels || {};
  const rowHtml = (r, dk) => {
    // 2026-11-04：多头用红色徽标（dayStageBadgeHtml 统一渲染，三态未知码兜底「—」）
    const stage = dayStageBadgeHtml(r.build_stage) || '<span class="cell-dim">—</span>';
    // 「通过 X/3」与建仓表同口径（t_regime + t_trend + t_drawdown），不是条件圆点总数
    const metTxt = (r.build_met == null) ? "—" : `${r.build_met}/3`;
    // 技术标签（2026-10-23 owner：异常监控池也要有）——与建仓表**同一个渲染器** `tagBadge`。
    // 后端冷启动返空（后台批算中）⇒ 显示 ⏳，15s 轮询自填。
    const tagsTxt = (r.tags && r.tags.length)
      ? r.tags.filter(t => (t.label || "") !== "破5日线").map(t => tagBadge(t)).join(" ")
      : '<span class="cell-dim" style="font-size:10px" title="技术标签后台批算，约 10~20s 自填">⏳ 标签</span>';
    // 整行底色：与建仓信号扫描**同一条规则**（2026-10-19 owner）：站上 5 日线=绿 / 其它=红，
    // 无 MA5 特征（缓存不足）不着色 —— 别把"无数据"画成"破位"。
    // ⚠️ 优先用「均线突破」那份**新鲜基准**（分钟补齐的昨收 + 实时价）：监控池的票本地日线缓存
    //    可能停在几天前，conformance 的 above_ma5 会拿几天前的收盘判 ⇒ 颜色反过来
    //    （owner 2026-10-23 实报：深圳华强今天刚站上 5 日线，整行却是红的）。
    const _mr5 = (r.ma_reclaim || {}).above5;
    const _above5 = (typeof _mr5 === "boolean") ? _mr5 : (r.timing_features || {}).above_ma5;
    // 反包（断板后再次涨停）高亮优先于站上/跌破 5 日线的整行底色（2026-11-15 owner）。
    const _rebound = !!(r.limitup_phase && r.limitup_phase.phase === "反包");
    const rowBg = _rebound ? "background:rgba(240,185,11,.10);"
      : (_above5 === true) ? "background:rgba(63,185,80,.10);"
      : (_above5 === false) ? "background:rgba(248,81,73,.12);" : "";
    return `<tr data-abnrow="${esc(r.code)}" data-abnname="${esc(r.name)}" data-abndate="${esc(dk)}" data-ma5sum="${r.build_ma5_prev4_sum ?? ''}" ondblclick="openStockChart('${esc(r.code)}','${esc(r.name)}')" style="cursor:pointer;${rowBg}"
        title="双击看K线${r.added_at ? " · 加入于 " + esc(r.added_at) : ""}">
      <td>${focusStarHtml(r.code || "")}${esc(r.name || "")} <span class="mono cell-dim">${esc(r.code || "")}</span>${limitBoardBadge(r.limit_board, r.limit_date)}</td>
      <td style="text-align:center">${phaseBadge(r.limitup_phase)}</td>
      <td>${verdictBadge(r.verdict)}</td>
      <td class="num"><b>${r.composite_score != null ? r.composite_score : "—"}</b></td>
      <td class="num"><b>${metTxt}</b></td>
      <td style="text-align:center">${stage}</td>
      ${ma20FlagCellHtml(r.build_above_ma20, "无该特征（本地日线缓存不足或尚未预热）")}
      <td class="num" data-abncode="${esc(r.code)}" data-kind="px">${hunterPriceHtml(null)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="mc">${hunterMktcapHtml(null)}</td>
      <td style="max-width:220px;line-height:1.7">${tagsTxt}<span data-ma5badge="${esc(r.code)}"></span></td>
      ${maReclaimCellHtml(r.ma_reclaim)}
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5" style="text-align:center" title="连续站上 5 日线的天数（从第一次站上算起；跌破即归零）。盘中当日那根用实时价">${ma5StreakHtml(r.ma5_streak)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5prev" style="text-align:center" title="上一轮连续站上 5 日线的总天数">${ma5PrevHtml(r.ma5_streak_prev)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5break" style="text-align:center" title="当前已连续跌破 5 日线的天数">${ma5CurBreakHtml(r.ma5_streak_break)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5prevbreak" style="text-align:center" title="上一轮连续跌破 5 日线的天数">${ma5PrevBreakHtml(r.ma5_streak_prev_break)}</td>
      ${condCellHtml(r.conditions, labels, r._has_conf === false, null)}
      ${up30CellHtml(r.up30, r.up30_prev, r.build_reason || "")}
      ${bias5CellHtml(r.bias5, r.build_reason || "")}
      ${dev365CellHtml(r.dev365, r.build_reason || "")}
      <td onclick="event.stopPropagation()" ondblclick="event.stopPropagation()">
        ${limitTimeHtml(r)}
        <input class="mini-input" style="width:180px;font-size:11px" maxlength="120"
               value="${esc(r.reason_manual || "")}" placeholder="手动填涨停原因…"
               title="手动记录的涨停原因（只展示、不参与任何判定）${r.reason_at ? " · 更新于 " + esc(r.reason_at) : ""}"
               onkeydown="if(event.key==='Enter'){event.preventDefault();this.blur();}"
               onchange="abnormalSetReason('${esc(r.code)}', this.value)">
      </td>
      <td style="text-align:center"><button class="mini-btn" title="从监控池移除"
        onclick="event.stopPropagation();abnormalRemove('${esc(r.code)}')">×</button></td>
    </tr>`;
  };
  // —— 按涨停日期分段（2026-11-15 owner：「列表按日期显示，像同花顺」）——
  // 池会跨多日累加（「🚀 加入当日涨停」），把明细表按涨停日分段、新→旧；
  // 组内按连板数降序 → 首次涨停时间 → 代码；无涨停日期的票归「无涨停日期」段（最末）。
  const _dn = s => { const d = String(s || "").replace(/[^0-9]/g, ""); return d ? parseInt(d, 10) : 0; };
  const _dfmt = s => { const d = String(s || "").trim(); return /^\d{8}$/.test(d) ? `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}` : d; };
  const _byDate = new Map();
  for (const r of rows) {
    const k = _dfmt(r.limit_date);
    if (!_byDate.has(k)) _byDate.set(k, []);
    _byDate.get(k).push(r);
  }
  const _dateKeys = Array.from(_byDate.keys()).sort((a, b) => {
    const an = _dn(a), bn = _dn(b);
    if (an && bn) return bn - an;
    if (an) return -1;
    if (bn) return 1;
    return 0;
  });
  // 默认闭合：新出现的日期段记为折叠；老日期段保留用户手动展开/闭合的状态（15s/60s 重绘不清空）。
  _dateKeys.forEach(k => { if (_abnCollapsed[k] === undefined) _abnCollapsed[k] = true; });
  const body = _dateKeys.map(k => {
    const list = _byDate.get(k).sort((a, b) =>
      (Number(b.limit_board) || 0) - (Number(a.limit_board) || 0)
      || String(a.limit_time || "99:99").localeCompare(String(b.limit_time || "99:99"))
      || String(a.code || "").localeCompare(String(b.code || "")));
    // —— 日期段内再按涨停题材分组（2026-11-15 owner：「每一日按图片里的题材分类」）——
    // 题材名来自后端 `limit_theme`（韭研复盘 sector_breadth 当日 section）；空 → 「其他」。
    // 题材排序 = 只数降序，「其他」恒垫底（与全天涨停复盘简图一致）。
    const _byTheme = new Map();
    for (const r of list) {
      const t = (r.limit_theme && String(r.limit_theme).trim()) || "其他";
      if (!_byTheme.has(t)) _byTheme.set(t, []);
      _byTheme.get(t).push(r);
    }
    const _themeKeys = Array.from(_byTheme.keys()).sort((a, b) => {
      if (a === "其他") return 1;
      if (b === "其他") return -1;
      return _byTheme.get(b).length - _byTheme.get(a).length || a.localeCompare(b);
    });
    const _themeBody = _themeKeys.map(t => {
      const tl = _byTheme.get(t);
      // colspan=18 与 thead 固定 18 列一致；加一列需同步改这里
      return `<tr class="abn-theme-head" data-abndate="${esc(k)}">`
        + `<td colspan="20"><span class="abn-theme-dot"></span>${esc(t)}<span class="abn-theme-count"> *${tl.length}</span></td></tr>`
        + tl.map(r => rowHtml(r, k)).join("");
    }).join("");
    return `<tr class="abn-date-head" data-abndate="${esc(k)}" onclick="toggleAbnDate('${esc(k)}')">`
      + `<td colspan="20"><span class="abn-caret">▸</span><span class="abn-date-bar"></span>`
      + (k ? `📅 ${esc(k)}　涨停 ${list.length} 只` : `📅 无涨停日期　${list.length} 只`)
      + `</td></tr>` + _themeBody;
  }).join("");
  el.innerHTML = `<table><thead><tr>
      <th>股票</th><th title="涨停阶段（纯组织标签，不构成买卖信号）：连板中 / 反包 / 今日首板 / 断板D+1 / 断板回踩 / 断板走远 / 无近期涨停。反包=断板后再次涨停（唯一事后正收益的断板后事件，弱提醒）">阶段</th><th>判定</th><th class="num">得分</th><th class="num">通过</th>
      <th>日线阶段</th><th title="是否站上 20 日线（观察列）">20日线<br><span style="font-size:9px;opacity:.6">观察</span></th>
      <th class="num">价<br><span style="font-size:9px;opacity:.6">实时涨幅</span></th>
      <th class="num">市值<br><span style="font-size:9px;opacity:.6">亿</span></th>
      <th title="通道/箱体/背离等技术形态，与「建仓信号扫描」同一来源与同一渲染">技术标签</th>
      <th title="**当日**刚站上 5/10/20/30/60 日线的**时刻**（与「建仓信号扫描」同源同渲染）">均线突破<br><span style="font-size:9px;opacity:.6">当日·时刻</span></th>
      <th title="连续站上 5 日线的天数（从第一次站上那天算起；跌破即归零）。🔥 颜色越深=连续越久。盘中当日那根用实时价代入（随 10s 行情刷新）">站上5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮（当前这轮之前最近一次）连续站上 5 日线的总天数">上一轮<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="当前已连续跌破 5 日线的天数">破5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮连续跌破 5 日线的天数">上轮破线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th>时机条件</th>${UP30_TH}<th class="num" title="${BIAS5_TH_TITLE}">5日乖离<br><span style="font-size:9px;opacity:.6">(价−MA5)/MA5</span></th>
      <th title="(现价 − 365 日均线)/365 日均线。**着色 = 风险灯**：≥ +60% 或 ≤ −45% 标红，其余绿（绿色≠看多）。实测：正偏 ≥+60% 时 5 日内回撤>10% 的概率翻倍到 22.6%（基线 11.1%），>120% 到 38.2%；负偏只有 ≤−60% 有负收益证据（5日 −4.09%，t=−5.29）">偏离365日线<br><span style="font-size:9px;opacity:.6">风险灯</span></th>
      <th title="上方 🕘 = **涨停时间**（通达信本地 1 分钟线里**首次触及涨停价**的分钟；封=收盘仍封板）。下方是**手动**记录的涨停原因（一句话，最多 120 字），只展示、不参与任何判定；回车或点别处即保存">涨停原因<br><span style="font-size:9px;opacity:.6">时间 · 手动</span></th>
      <th></th>
    </tr></thead><tbody>${body}</tbody></table>
    <div class="cell-dim" style="font-size:11px;margin-top:6px">共 <b>${new Set(rows.map(r => r.code)).size}</b> 只 · ${rows.length} 条涨停记录${
      (d.pending ? ` · <span style="color:#d29922">判定待算 ${d.pending} 只</span>（15s 内补齐）` : "")
    }${
      rows.some(r => r.limit_date) ? " · 按涨停日期分组（新→旧），组内按涨停题材 → 连板数 → 涨停时间"
        + (rows.filter(r => r.limit_date && !r.limit_time).length
          ? ` · <span style="color:#d29922">${rows.filter(r => r.limit_date && !r.limit_time).length} 只缺涨停时间</span>`
          : " · 涨停时间已齐") : ""
    } · <span title="断板后再次涨停 = 唯一事后正收益的断板后事件（H=5 约 +0.3~1.0%，弱）；金色行高亮。其余阶段仅作组织标签，不构成买卖信号">🔁 反包 = 断板后再次涨停（弱提醒，非买入信号）</span> · 双击行看K线 ·
      判定/得分/时机条件与「建仓信号扫描」同源；本地日线缓存不足的票显示 —</div>`;
  // 重绘后沿用搜索框里的关键字（15s 行情刷新 / 60s 整行刷新都不会把筛选重置）
  applyAbnFilter();
}

/* 价/市值：与猎手同一条链（`load_quotes_for` 一次覆盖全部行），就地补单元格。 */
/* 池表的「价/涨幅/市值」就地补（2026-10-29：异常监控池与避风港湾共用一份实现）。 */
async function _patchPoolQuotes(rows, sel) {
  const codes = Array.from(new Set((rows || []).map(r => r.code).filter(Boolean)));
  if (!codes.length) return;
  try {
    // 带面板日期（历史日 ⇒ 后端按那天算站上5日线，不掺今天实时价）
    const r = await apiCall("load_quotes_for", codes, state.date || null);
    const qm = (r && r.quotes) || {};
    const sm = (r && r.ma5_streak) || {};
    const smp = (r && r.ma5_streak_prev) || {};
    const smb = (r && r.ma5_streak_prev_break) || {};
    const scb = (r && r.ma5_streak_break) || {};
    document.querySelectorAll(`${sel} td[data-abncode]`).forEach(td => {
      const c = td.getAttribute("data-abncode");
      const kind = td.getAttribute("data-kind");
      if (kind === "ma5") {
        // 2026-11-13：站上5日线天数与价同拍（原来只随 15s/60s 整表重绘，盘中偏慢）
        if (Object.prototype.hasOwnProperty.call(sm, c)) td.innerHTML = ma5StreakHtml(sm[c]);
        return;
      }
      if (kind === "ma5prev") {
        if (Object.prototype.hasOwnProperty.call(smp, c)) td.innerHTML = ma5PrevHtml(smp[c]);
        return;
      }
      if (kind === "ma5break") {
        if (Object.prototype.hasOwnProperty.call(scb, c)) td.innerHTML = ma5CurBreakHtml(scb[c]);
        return;
      }
      if (kind === "ma5prevbreak") {
        if (Object.prototype.hasOwnProperty.call(smb, c)) td.innerHTML = ma5PrevBreakHtml(smb[c]);
        return;
      }
      const q = qm[c];
      if (!q) return;
      td.innerHTML = kind === "px" ? hunterPriceHtml(q) : hunterMktcapHtml(q);
    });
    // 破5日线实时（2026-12-11 owner：盘中变红不及时）：MA5=(sum4+现价)/5，切换整行底色。
    // 反包高亮优先，不动；无 ma5_prev4_sum（缓存不足）也不动。
    document.querySelectorAll(`${sel} tr[data-abnrow]`).forEach(tr => {
      const c = String(tr.getAttribute("data-abnrow") || "").split("_")[0];
      const row = (rows || []).find(r => String(r.code) === c);
      const s4 = row && row.build_ma5_prev4_sum;
      const q = qm[c];
      if (s4 == null || !q || q.price == null) return;
      const _rb = !!(row.limitup_phase && row.limitup_phase.phase === "反包");
      if (_rb) return;
      const _ma5 = (Number(s4) + q.price) / 5;
      tr.style.background = q.price < _ma5 ? "rgba(248,81,73,.12)" : "rgba(63,185,80,.10)";
    });
  } catch (e) { /* 取不到就保持 ⏳，不刷成 0 */ }
}
async function _patchAbnormalQuotes() { return _patchPoolQuotes(_abnRows, "#abnormalPoolBody"); }

async function abnormalAdd() {
  const inp = document.getElementById("abnSearch");
  const t = (inp && inp.value || "").trim();
  if (!t) return;
  const btn = document.getElementById("abnAddBtn");
  if (btn) { btn.disabled = true; btn.textContent = "加入中…"; }
  try {
    const r = await apiCall("abnormal_pool_add", t);
    if (r && r.ok) {
      if (inp) inp.value = "";
      await loadAbnormalPool(true);
    } else {
      statusEl("加入失败：" + ((r && r.error) || "未知错误"), "err");
    }
  } catch (e) {
    statusEl("加入失败：" + ((e && (e.message || e)) || "未知"), "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "＋ 加入"; }
  }
}

async function abnormalSetReason(code, text) {
  try {
    const r = await apiCall("abnormal_pool_set_reason", code, text || "");
    if (r && r.ok) {
      const row = _abnRows.find(x => x.code === code);
      if (row) { row.reason_manual = (r.reason || ""); }
    } else if (r && r.error) {
      statusEl("保存涨停原因失败：" + r.error, "err");
    }
  } catch (e) {
    statusEl("保存涨停原因失败：" + ((e && (e.message || e)) || "未知"), "err");
  }
}

async function abnormalRemove(code) {
  try { await apiCall("abnormal_pool_remove", code); } catch (e) { /* 静默 */ }
  await loadAbnormalPool(true);
}

/* 2026-11-03 owner：「增加时间选项，运行某日把当天涨停股加进来；要累加，并注明首板/二板/三板」。
   后端 `abnormal_pool_add_limitup(date)` 读猎手当天的 market_{YYYYMMDD}.csv（零网络），
   只增不删：已有票不动，只补「涨停日 + 连板数」。 */
const _CN_NUM = ["", "首", "二", "三", "四", "五", "六", "七", "八", "九"];
/* 板数 → 中文（首板/二板/三板…；≥10 用数字）。2026-11-03 owner：
   「没有显示到底是首板还是几板」——统一成中文板数，名字旁和涨停原因列都显示。 */
function limitBoardText(board) {
  const n = Number(board) || 0;
  if (n <= 0) return "";
  return n <= 9 ? `${_CN_NUM[n]}板` : `${n}板`;
}
function limitBoardBadge(board, date) {
  const n = Number(board) || 0;
  if (n <= 0) return "";
  const txt = limitBoardText(n);
  // 板数越高颜色越深（都是涨红色系，与"涨停"语义一致；首板淡、3板+ 最重）
  const bg = n <= 1 ? "rgba(248,81,73,.12)" : n === 2 ? "rgba(248,81,73,.22)" : "rgba(248,81,73,.35)";
  const bd = n <= 1 ? "rgba(248,81,73,.45)" : "rgba(248,81,73,.85)";
  const tip = `${date ? date + " 涨停 · " : ""}连板 ${n} 天`;
  return `<span title="${esc(tip)}" style="display:inline-block;font-size:10px;line-height:1.2;`
    + `padding:0 4px;margin-left:4px;border-radius:3px;border:1px solid ${bd};`
    + `background:${bg};color:#f85149;white-space:nowrap;vertical-align:1px">${txt}</span>`;
}

/* 涨停阶段徽标（2026-11-15 owner：「按时期分类」+ 反包高亮）。纯组织标签，
   与「建仓表」无关；反包 = 断板后首次再次涨停（唯一二波正收益，弱提醒）。
   判词：doc/research/2026-11-15_涨停股介入时机与阶段分类.md */
function phaseBadge(p) {
  if (!p || !p.phase) return '<span class="cell-dim">—</span>';
  const ph = p.phase, board = Number(p.board) || 0;
  let label = ph, bg = "", color = "#8b949e", bd = "rgba(139,148,158,.4)", bold = "";
  if (ph === "连板中") { label = `连板中·${board}板`; bg = "rgba(248,81,73,.18)"; color = "#f85149"; bd = "rgba(248,81,73,.5)"; }
  else if (ph === "反包") { label = `🔁 反包${board > 1 ? "·" + board + "板" : ""}`; bg = "rgba(240,185,11,.16)"; color = "#f0b90b"; bd = "rgba(240,185,11,.6)"; bold = "font-weight:700;"; }
  else if (ph === "今日首板") { label = "今日首板"; bg = "rgba(248,81,73,.10)"; color = "#f85149"; bd = "rgba(248,81,73,.4)"; }
  else if (ph === "断板D+1") { label = board >= 3 ? `断板D+1·原${board}板` : "断板D+1"; bg = "rgba(248,81,73,.05)"; color = "#c9a2a0"; bd = "rgba(139,148,158,.4)"; }
  else if (ph === "断板回踩") { label = board ? `断板回踩·原${board}板` : "断板回踩"; bg = "rgba(139,148,158,.08)"; color = "#8b949e"; bd = "rgba(139,148,158,.35)"; }
  else if (ph === "断板走远") { label = board ? `断板走远·原${board}板` : "断板走远"; color = "#6e7681"; bd = "rgba(110,118,129,.3)"; }
  else if (ph === "无近期涨停") { label = "无近期涨停"; color = "#6e7681"; bd = "rgba(110,118,129,.3)"; }
  const tip = ph === "反包"
    ? "断板后首次再次涨停（二波启动）。判词：H=5 +0.3~1.0%，唯一断板后正收益事件，但弱（扣成本≈0），仅关注提醒。"
    : (ph === "断板D+1" ? "昨日涨停今日断板。高度板(≥3)断板是最大风险（三板+断板 H=5 −5.96%）。"
    : (ph === "断板回踩" ? "断板后 2~3 日。回踩低吸本身无正收益（H=1 −0.51%），本阶段只在等反包。"
    : "涨停阶段 = 按今日/昨日是否涨停 + 最近涨停日距今的纯组织分类。"));
  return `<span title="${esc(tip)}" style="display:inline-block;font-size:10px;line-height:1.3;padding:1px 5px;border-radius:3px;border:1px solid ${bd};background:${bg};color:${color};white-space:nowrap;${bold}">${label}</span>`;
}

/* 涨停时间（2026-11-03 owner：「涨停原因中添加涨停时间」）——
   后端用通达信本地 **1 分钟线**算「首次触及涨停价」的分钟，存在池条目里。
   显示在「涨停原因」输入框上方；「封」= 收盘仍在涨停价，「未封」= 盘中触板后开板。 */
function limitTimeHtml(r) {
  const t = r && r.limit_time ? String(r.limit_time) : "";
  const bd = limitBoardText(r && r.limit_board);      // 二板/三板 …（本列也显示一次，别只看名字旁）
  const bdTxt = bd ? ` · <span style="color:#f85149">${bd}</span>` : "";
  if (!t) {
    return `<div class="cell-dim" style="font-size:10px;margin-bottom:2px;white-space:nowrap"`
      + ` title="涨停时间：通达信本地 1 分钟线里**首次触及涨停价**的分钟。`
      + `通达信没覆盖该日时会自动用腾讯分钟线兜底（最近约 14 个交易日，5 分钟粒度）">`
      + `🕘 时间 —${bdTxt}</div>`;
  }
  const sealed = r.limit_sealed === true
    ? `<span style="color:#f85149">封</span>`
    : r.limit_sealed === false ? `<span class="cell-dim">未封</span>` : "";
  const gran = r.limit_time_gran === "5m"
    ? `<span class="cell-dim" style="font-size:9px">（5分）</span>` : "";
  const tip = `首次触及涨停价：${t}`
    + (r.limit_time_gran === "5m" ? "（腾讯 5 分钟 K，向上取到 5 分钟边界）" : "（1 分钟 K）")
    + ` · ${r.limit_date || ""}`
    + (r.limit_sealed === true ? " · 收盘封板" : r.limit_sealed === false ? " · 收盘未封板" : "")
    + (bd ? ` · ${bd}` : "");
  return `<div style="font-size:10px;margin-bottom:2px;white-space:nowrap;color:#8b949e"`
    + ` title="${esc(tip)}">🕘 <b style="color:#c9d1d9">${esc(t)}</b>${gran} ${sealed}${bdTxt}</div>`;
}

async function abnormalFillLimitTimes() {
  const inp = document.getElementById("abnLimitDate");
  const d = (inp && inp.value) || state.date || todayStr();
  const btn = document.getElementById("abnTimeBtn");
  if (btn) { btn.disabled = true; btn.textContent = "计算中…"; }
  try {
    const r = await apiCall("abnormal_pool_fill_limit_times", d);
    if (!r || !r.ok) {
      const msg = (r && r.error) || "未知错误";
      statusEl("补涨停时间失败：" + msg, "err");
      _abnNotice(`❌ 补涨停时间失败：${esc(msg)}`
        + (/未知|not|error|undefined/i.test(msg)
          ? "<br>若是「方法不存在」，请重启 main.py（后端新增了该方法）" : ""));
      return;
    }
    statusEl(`⏱ ${r.date || "全部"}：补上 ${r.filled} 只`
      + (r.from_tx ? `（腾讯分钟线 ${r.from_tx} 只）` : "")
      + `、仍缺 ${r.missing} 只` + (r.note ? ` · ${r.note}` : ""), r.missing ? "err" : "ok");
    // 提示留在表上方（状态栏容易漏看）：为什么没补上 / 通达信数据只到哪天
    if (r.note) {
      _abnNotice(`⚠️ ${esc(r.date || "所选日期")}：补上 ${r.filled} 只、仍缺 ${r.missing} 只。<br>`
        + `${esc(r.note)}`);
    } else if (!r.filled && !r.missing) {
      _abnNotice(r.with_limit
        ? "ℹ️ 所选日期没有需要补算的票（这些票已经有涨停时间了）。"
        : "ℹ️ 池里还没有带涨停日期的票：先选日期点「🚀 加入当日涨停」，再补时间。");
    } else {
      _abnNotice("");
    }
    await loadAbnormalPool(true);
  } catch (e) {
    const msg = (e && (e.message || e)) || "未知";
    statusEl("补涨停时间失败：" + msg, "err");
    _abnNotice(`❌ 补涨停时间失败：${esc(String(msg))}`);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "⏱ 补涨停时间"; }
  }
}

async function abnormalAddLimitup() {
  const inp = document.getElementById("abnLimitDate");
  const d = (inp && inp.value) || state.date || todayStr();
  const btn = document.getElementById("abnLimitBtn");
  if (btn) { btn.disabled = true; btn.textContent = "加入中…"; }
  try {
    const r = await apiCall("abnormal_pool_add_limitup", d);
    if (r && r.ok) {
      statusEl(`✅ ${r.date} 涨停 ${r.total} 只：新增 ${r.added}、更新板数 ${r.updated}、`
        + `不变 ${r.unchanged}；池内共 ${r.pool} 只`
        + (r.time_filled ? ` · 涨停时间补上 ${r.time_filled} 只` : "")
        + (r.time_note ? ` · ${r.time_note}` : "")
        + (r.note ? ` · ${r.note}` : ""), "ok");
      const _msgs = [];
      if (r.note) _msgs.push(esc(r.note));
      if (r.time_note) _msgs.push(esc(r.time_note));
      _abnNotice(_msgs.join("<br>"));
      await loadAbnormalPool(true);
    } else {
      const msg = (r && r.error) || "未知错误";
      statusEl("加入当日涨停失败：" + msg, "err");
      _abnNotice(`❌ 加入当日涨停失败：${esc(msg)}`);
    }
  } catch (e) {
    const msg = (e && (e.message || e)) || "未知";
    statusEl("加入当日涨停失败：" + msg, "err");
    _abnNotice(`❌ 加入当日涨停失败：${esc(String(msg))}`);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🚀 加入当日涨停"; }
  }
}


/* ================= ⚓ 避风港湾（2026-10-29 owner：「新增一个避风港湾的板块，样式和建仓信号扫描一样」）
   与「异常监控池」**同一套行构造**（后端 `_pool_rows`）与同一套单元格渲染，
   区别只有：成员存在另一个 store（`gui.shelter_pool_*`）、没有「涨停原因」列（那是涨停复盘专用的）。
   刷新节奏与异常监控池一致：行情 15s / 整行 60s（有 pending 的「均线突破」时 15s）。 */
let _shelterRows = [], _shelterLoadedAt = 0, _shelterInflight = false;
let _shelterPending = 0;   // 与异常池同款：后端分批算，没算完就 15s 短轮询

async function loadShelterPool(force) {
  const box = document.getElementById("shelterPoolBody");
  if (!box || _shelterInflight) return;
  if (!force && _shelterRows.length && !_tabActive("tab-signals")) return;   // 看不见就不整表刷新
  if (!force && _shelterRows.length) {
    const _age = Date.now() - _shelterLoadedAt;
    const _mrPending = _shelterRows.some(r => (r.ma_reclaim || {}).pending);
    if (_age < 15000) return;
    if (_age < ((_mrPending || _shelterPending > 0) ? 15000 : 60000)) {
      _patchPoolQuotes(_shelterRows, "#shelterPoolBody");
      return;
    }
  }
  _shelterInflight = true;
  try {
    const d = await apiCall("load_shelter_pool", state.date || null, 0, 150);
    _shelterRows = (d && d.rows) || [];
    _shelterPending = (d && d.pending) || 0;
    _shelterLoadedAt = Date.now();
    renderShelterPool(d || {});
    _patchPoolQuotes(_shelterRows, "#shelterPoolBody");
  } catch (e) {
    box.innerHTML = `<div class="empty down">避风港湾加载失败：${esc((e && (e.message || e)) || "未知")}</div>`;
  } finally { _shelterInflight = false; }
}

async function shelterAdd() {
  const inp = document.getElementById("shelterSearch");
  const t = (inp && inp.value || "").trim();
  if (!t) return;
  const btn = document.getElementById("shelterAddBtn");
  if (btn) { btn.disabled = true; btn.textContent = "加入中…"; }
  try {
    const r = await apiCall("shelter_pool_add", t);
    if (r && r.ok) {
      if (inp) inp.value = "";
      await loadShelterPool(true);
    } else {
      statusEl("加入失败：" + ((r && r.error) || "未知错误"), "err");
    }
  } catch (e) {
    statusEl("加入失败：" + ((e && (e.message || e)) || "未知"), "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "＋ 加入"; }
  }
}

async function shelterRemove(code) {
  try { await apiCall("shelter_pool_remove", code); } catch (e) { /* 静默 */ }
  await loadShelterPool(true);
}

/* ---- 个股联动（2026-11-13 owner：「搜一只个股 → 找到相关的联动股票」）----
   后端 `load_linked_stocks` 走离线矩阵档（全池 5487 只 × 250 日），单次查询 ~35ms。
   口径与证据写在后端注释与面板说明里：按**过去 120 日收益相关**排序，概念只做解释。 */
let _linkInflight = false;

async function searchLinkage() {
  const inp = document.getElementById("linkSearch");
  const q = (inp && inp.value || "").trim();
  if (!q) { statusEl("先输代码或名称", "err"); return; }
  if (_linkInflight) return;
  _linkInflight = true;
  const meta = document.getElementById("linkMeta");
  const box = document.getElementById("linkBody");
  const btn = document.getElementById("linkBtn");
  if (btn) { btn.disabled = true; btn.textContent = "计算中…"; }
  if (meta) meta.innerHTML = "⏳ 计算中…（首次约 0.7s 解矩阵档，之后 ~40ms）";
  try {
    const d = await apiCall("load_linked_stocks", q, 120, 25);
    if (!d || !d.available) {
      if (meta) meta.innerHTML = `<span class="down">${esc((d && d.error) || "取数失败")}</span>`;
      if (box) box.innerHTML = "";
      return;
    }
    renderLinkage(d);
  } catch (e) {
    if (meta) meta.innerHTML = `<span class="down">失败：${esc(e && e.message || e)}</span>`;
  } finally {
    _linkInflight = false;
    if (btn) { btn.disabled = false; btn.textContent = "🔍 查找联动"; }
  }
}

/* 概念名徽章：`tagBadge` 收的是对象 {label,color}，概念是纯字符串 ⇒ 单独一个渲染器 */
function _conceptChip(x) {
  return `<span class="badge chop" title="概念板块：${esc(x)}">${esc(x)}</span>`;
}

function _linkCorrBar(c) {
  const col = c >= 0.8 ? "#f85149" : c >= 0.6 ? "#d29922" : "#388bfd";
  const w = Math.max(6, Math.round(Math.max(0, Math.min(1, c)) * 70));
  return `<span style="display:inline-block;width:${w}px;height:6px;border-radius:3px;`
    + `background:${col};vertical-align:middle;margin-right:6px"></span>`
    + `<b style="color:${col}">${c.toFixed(3)}</b>`;
}

function renderLinkage(d) {
  const meta = document.getElementById("linkMeta");
  const el = document.getElementById("linkBody");
  if (!el) return;
  const t = d.target || {};
  if (meta) {
    const bits = [`<b style="font-size:13px">${esc(d.name || "")}</b> <span class="mono cell-dim">${esc(d.code || "")}</span>`];
    // 2026-12-06：一级板块也标出来（12-05 分类后每票最多 9 个槽位）
    // 2026-12-06 owner：「所属的指数，多个都列出来」（本地成分档，缺档时整条不出现）
    if ((t.indexes || []).length) {
      bits.push(`指数：${t.indexes.map(x =>
        `<span class="badge" style="border-color:rgba(88,166,255,.5)" title="指数成分（新浪最新成分，7 天缓存）">${esc(x)}</span>`).join(" ")}`);
    }
    if ((t.boards || []).length) bits.push(`板块：${t.boards.map(_conceptChip).join(" ")}`);
    if ((t.concepts || []).length) bits.push(`概念：${t.concepts.map(_conceptChip).join(" ")}`);
    if (t.sector) bits.push(`行业：${esc(t.sector)}`);
    if (t.last_pct != null) bits.push(`上日 <b class="${t.last_pct >= 0 ? "up" : "down"}">${t.last_pct >= 0 ? "+" : ""}${t.last_pct.toFixed(2)}%</b>`);
    bits.push(`窗口 <b>${esc((d.window || [])[0] || "")} → ${esc((d.window || [])[1] || "")}</b>（${d.days} 个交易日）`);
    bits.push(`全池 <b>${d.universe}</b> 只 · 矩阵更新于 ${esc(d.matrix_date || "")}`);
    meta.innerHTML = bits.join(" · ");
  }
  const rows = d.rows || [];
  if (!rows.length) {
    el.innerHTML = '<div class="empty">没有找到正相关的联动股（或该股数据不足）</div>';
    return;
  }
  const body = rows.map((r, i) => {
    const _sameBits = (r.boards_same || []).map(b =>
        `<span class="badge" style="border-color:rgba(210,153,34,.5)" title="与目标同属一级板块">${esc(b)}</span>`)
      .concat((r.concepts_same || []).map(_conceptChip));
    const tags = _sameBits.join(" ")
      || '<span class="cell-dim" style="font-size:10px">—</span>';
    const sd = (r.same_day == null) ? "—" : `${Math.round(r.same_day * 100)}%`;
    return `<tr data-code="${esc(r.code)}" data-name="${esc(r.name || "")}"
        ondblclick="openStockChart('${esc(r.code)}','${esc(r.name || "")}')" style="cursor:pointer">
      <td><span class="cell-dim" style="margin-right:6px">${i + 1}</span>${esc(r.name || r.code)}
        <span class="mono cell-dim">${esc(r.code)}</span>${r.sector_same ? ' <span class="badge" title="与目标同一个 legacy 行业（sector 首段）">同行业</span>' : ""}</td>
      <td class="num" style="white-space:nowrap">${_linkCorrBar(r.corr)}</td>
      <td class="num" style="white-space:nowrap">${r.corr_resid == null ? "—" : _linkCorrBar(r.corr_resid)}</td>
      <td class="num">${sd}</td>
      <td style="max-width:260px;line-height:1.7">${tags}</td>
      <td class="num ${r.last_pct == null ? "" : (r.last_pct >= 0 ? "up" : "down")}">${r.last_pct == null ? "—" : (r.last_pct >= 0 ? "+" : "") + r.last_pct.toFixed(2) + "%"}</td>
      <td onclick="event.stopPropagation()" ondblclick="event.stopPropagation()">
        <button class="mini-btn" onclick="linkageAdd('${esc(r.code)}','${esc(r.name || "")}')"
                title="加入避风港湾">＋避风</button>
      </td>
    </tr>`;
  }).join("");
  el.innerHTML = `<div class="card"><table><thead><tr>
      <th>联动股</th><th class="num" title="过去 120 个交易日日收益的皮尔逊相关（0~1）">相关性</th>
      <th class="num" title="剥离当日全市场等权收益后的残差相关：衡量「这一对的专属联动」，扣掉大盘 beta 的水分。排序分 = 两者各半（2026-12-06）">专属联动</th>
      <th class="num" title="同向涨跌的天数占比">同涨同跌</th>
      <th title="与目标共享的概念板块标签（只作解释，不参与筛选）">共同概念</th>
      <th class="num">上日涨幅</th><th></th>
    </tr></thead><tbody>${body}</tbody></table></div>`;
}

async function linkageAdd(code, name) {
  try {
    const r = await apiCall("shelter_pool_add", code, name || null);
    if (r && r.ok) {
      statusEl(`已加入避风港湾：${name || code}`, "ok");
      loadShelterPool(true);
    } else {
      statusEl("加入失败：" + ((r && r.error) || "未知"), "err");
    }
  } catch (e) {
    statusEl("加入失败：" + ((e && (e.message || e)) || "未知"), "err");
  }
}

function renderShelterPool(d) {
  const el = document.getElementById("shelterPoolBody");
  if (!el) return;
  if (_isScrolling()) { _deferHeavy("shelter", () => renderShelterPool(d)); return; }
  const rows = d.rows || [];
  if (!rows.length) {
    el.innerHTML = d.warming
      ? '<div class="empty">⏳ 首次计算中…算完自动出现，无需操作</div>'
      : '<div class="empty">避风港湾还是空的。上面输代码/名称 → ＋加入</div>';
    return;
  }
  const labels = d.cond_labels || {};
  const body = rows.map(r => {
    // 2026-11-04：多头用红色徽标（dayStageBadgeHtml 统一渲染，三态未知码兜底「—」）
    const stage = dayStageBadgeHtml(r.build_stage) || '<span class="cell-dim">—</span>';
    // 「通过 X/3」与建仓表同口径（t_regime + t_trend + t_drawdown），不是条件圆点总数
    const metTxt = (r.build_met == null) ? "—" : `${r.build_met}/3`;
    // 技术标签（2026-10-23 owner：异常监控池也要有）——与建仓表**同一个渲染器** `tagBadge`。
    // 后端冷启动返空（后台批算中）⇒ 显示 ⏳，15s 轮询自填。
    const tagsTxt = (r.tags && r.tags.length)
      ? r.tags.filter(t => (t.label || "") !== "破5日线").map(t => tagBadge(t)).join(" ")
      : '<span class="cell-dim" style="font-size:10px" title="技术标签后台批算，约 10~20s 自填">⏳ 标签</span>';
    // 整行底色：与建仓信号扫描**同一条规则**（2026-10-19 owner）：站上 5 日线=绿 / 其它=红，
    // 无 MA5 特征（缓存不足）不着色 —— 别把"无数据"画成"破位"。
    // ⚠️ 优先用「均线突破」那份**新鲜基准**（分钟补齐的昨收 + 实时价）：监控池的票本地日线缓存
    //    可能停在几天前，conformance 的 above_ma5 会拿几天前的收盘判 ⇒ 颜色反过来
    //    （owner 2026-10-23 实报：深圳华强今天刚站上 5 日线，整行却是红的）。
    const _mr5 = (r.ma_reclaim || {}).above5;
    const _above5 = (typeof _mr5 === "boolean") ? _mr5 : (r.timing_features || {}).above_ma5;
    const rowBg = (_above5 === true) ? "background:rgba(63,185,80,.10);"
      : (_above5 === false) ? "background:rgba(248,81,73,.12);" : "";
    return `<tr data-ma5sum="${r.build_ma5_prev4_sum ?? ''}" ondblclick="openStockChart('${esc(r.code)}','${esc(r.name)}')" style="cursor:pointer;${rowBg}"
        title="双击看K线${r.added_at ? " · 加入于 " + esc(r.added_at) : ""}">
      <td>${focusStarHtml(r.code || "")}${esc(r.name || "")} <span class="mono cell-dim">${esc(r.code || "")}</span>${limitBoardBadge(r.limit_board, r.limit_date)}</td>
      <td>${verdictBadge(r.verdict)}</td>
      <td class="num"><b>${r.composite_score != null ? r.composite_score : "—"}</b></td>
      <td class="num"><b>${metTxt}</b></td>
      <td style="text-align:center">${stage}</td>
      ${ma20FlagCellHtml(r.build_above_ma20, "无该特征（本地日线缓存不足或尚未预热）")}
      <td class="num" data-abncode="${esc(r.code)}" data-kind="px">${hunterPriceHtml(null)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="mc">${hunterMktcapHtml(null)}</td>
      <td style="max-width:220px;line-height:1.7">${tagsTxt}<span data-ma5badge="${esc(r.code)}"></span></td>
      ${maReclaimCellHtml(r.ma_reclaim)}
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5" style="text-align:center" title="连续站上 5 日线的天数（从第一次站上算起；跌破即归零）。盘中当日那根用实时价">${ma5StreakHtml(r.ma5_streak)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5prev" style="text-align:center" title="上一轮连续站上 5 日线的总天数">${ma5PrevHtml(r.ma5_streak_prev)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5break" style="text-align:center" title="当前已连续跌破 5 日线的天数">${ma5CurBreakHtml(r.ma5_streak_break)}</td>
      <td class="num" data-abncode="${esc(r.code)}" data-kind="ma5prevbreak" style="text-align:center" title="上一轮连续跌破 5 日线的天数">${ma5PrevBreakHtml(r.ma5_streak_prev_break)}</td>
      ${condCellHtml(r.conditions, labels, r._has_conf === false, null)}
      ${up30CellHtml(r.up30, r.up30_prev, r.build_reason || "")}
      ${bias5CellHtml(r.bias5, r.build_reason || "")}
      ${dev365CellHtml(r.dev365, r.build_reason || "")}
      <td style="text-align:center"><button class="mini-btn" title="从避风港湾移除"
        onclick="event.stopPropagation();shelterRemove('${esc(r.code)}')">×</button></td>
    </tr>`;
  }).join("");
  el.innerHTML = `<table><thead><tr>
      <th>股票</th><th>判定</th><th class="num">得分</th><th class="num">通过</th>
      <th>日线阶段</th><th title="是否站上 20 日线（观察列）">20日线<br><span style="font-size:9px;opacity:.6">观察</span></th>
      <th class="num">价<br><span style="font-size:9px;opacity:.6">实时涨幅</span></th>
      <th class="num">市值<br><span style="font-size:9px;opacity:.6">亿</span></th>
      <th title="通道/箱体/背离等技术形态，与「建仓信号扫描」同一来源与同一渲染">技术标签</th>
      <th title="**当日**刚站上 5/10/20/30/60 日线的**时刻**（与「建仓信号扫描」同源同渲染）">均线突破<br><span style="font-size:9px;opacity:.6">当日·时刻</span></th>
      <th title="连续站上 5 日线的天数（从第一次站上那天算起；跌破即归零）。🔥 颜色越深=连续越久。盘中当日那根用实时价代入（随 10s 行情刷新）">站上5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮（当前这轮之前最近一次）连续站上 5 日线的总天数">上一轮<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="当前已连续跌破 5 日线的天数">破5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮连续跌破 5 日线的天数">上轮破线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th>时机条件</th>${UP30_TH}<th class="num" title="${BIAS5_TH_TITLE}">5日乖离<br><span style="font-size:9px;opacity:.6">(价−MA5)/MA5</span></th>
      <th title="(现价 − 365 日均线)/365 日均线。**着色 = 风险灯**：≥ +60% 或 ≤ −45% 标红，其余绿（绿色≠看多）。实测：正偏 ≥+60% 时 5 日内回撤>10% 的概率翻倍到 22.6%（基线 11.1%），>120% 到 38.2%；负偏只有 ≤−60% 有负收益证据（5日 −4.09%，t=−5.29）">偏离365日线<br><span style="font-size:9px;opacity:.6">风险灯</span></th>
      <th></th>
    </tr></thead><tbody>${body}</tbody></table>
    <div class="cell-dim" style="font-size:11px;margin-top:6px">共 <b>${rows.length}</b> 只${
      (d.pending ? ` · <span style="color:#d29922">判定待算 ${d.pending} 只</span>（15s 内补齐）` : "")
    }${
      rows.some(r => r.limit_date) ? " · 按涨停时间排序（新日期在前）"
        + (rows.filter(r => r.limit_date && !r.limit_time).length
          ? ` · <span style="color:#d29922">${rows.filter(r => r.limit_date && !r.limit_time).length} 只缺涨停时间</span>`
          : " · 涨停时间已齐") : ""
    } · 双击行看K线 ·
      判定/得分/时机条件与「建仓信号扫描」同源；本地日线缓存不足的票显示 —</div>`;
}

/* ================= 区块折叠（2026-10-22 owner）=================
   「建仓信号扫描」「异常监控池」这类长表可以整块收起，只留标题行。
   · 状态存 localStorage（`secCollapsed`），刷新/重启后保持；
   · 按钮上的 ▾ 折叠后转成 ▸（CSS 旋转），点标题行里的按钮即可切换；
   · **只隐藏，不销毁**：内容仍在 DOM 里，展开即见，不会因为折叠丢掉已加载的数据/滚动位置。 */
const SEC_LS_KEY = "secCollapsed";
/* 2026-11-13 owner：「建仓信号扫描 / 异常监控池 / 避风港湾 默认闭合」——
   这三块是"按需看"的大表，默认展开会把整页撑得很长。
   ⚠️ **只折叠显示、不省数据**：切页时的取数/渲染照旧（`loadAbnormalPool` 等不看折叠态），
   展开即见，不会有"折叠时数据没更新"的坑。
   一次性迁移：老用户 localStorage 里没有版本标记 ⇒ 把这三块补进折叠集合；
   之后用户自己的展开/折叠照常持久化（默认值只生效一次，不会覆盖用户选择）。 */
const SEC_DEFAULT_COLLAPSED = ["position-builder", "abnormal-pool", "shelter-pool"];
const SEC_DEFAULTS_VER = "20261113";
function _secCollapsedSet() {
  let st;
  try {
    const v = JSON.parse(localStorage.getItem(SEC_LS_KEY) || "[]");
    st = new Set(Array.isArray(v) ? v : []);
  } catch (e) { st = new Set(); }
  try {
    if (localStorage.getItem(SEC_LS_KEY + ".ver") !== SEC_DEFAULTS_VER) {
      SEC_DEFAULT_COLLAPSED.forEach(id => st.add(id));
      localStorage.setItem(SEC_LS_KEY, JSON.stringify(Array.from(st)));
      localStorage.setItem(SEC_LS_KEY + ".ver", SEC_DEFAULTS_VER);
    }
  } catch (e) { /* 隐私模式/配额满：本次按默认折叠，不持久化 */ }
  return st;
}
function _secApply(id, collapsed) {
  const el = document.getElementById(id);
  if (!el) return;
  el.classList.toggle("collapsed", !!collapsed);
  const btn = el.querySelector(":scope > h2 > .sec-toggle");
  if (btn) btn.textContent = collapsed ? "▸" : "▾";
}
function toggleSection(id) {
  const el = document.getElementById(id);
  if (!el) return;
  const next = !el.classList.contains("collapsed");
  _secApply(id, next);
  const st = _secCollapsedSet();
  if (next) st.add(id); else st.delete(id);
  try { localStorage.setItem(SEC_LS_KEY, JSON.stringify(Array.from(st))); } catch (e) { /* 忽略 */ }
}
function _secRestore() {
  const st = _secCollapsedSet();
  document.querySelectorAll(".section[id] > h2 > .sec-toggle").forEach(b => {
    const id = b.getAttribute("data-sec");
    if (id) _secApply(id, st.has(id));
  });
}
// app.js 在 </body> 前加载 ⇒ 此刻 DOM 已就绪，可直接恢复上次的折叠状态
try { _secRestore(); } catch (e) { /* 忽略 */ }

function renderPB(pb) {
  window._pbLastPayload = pb;  // P3-2 池筛选：切换下拉时用最近一次 payload 重渲染
  // P1-4③/P1-10：页面隐藏 或 PB 所在 tab（盘中实时）不可见 ⇒ 只存 state 跳过全表 DOM 重建
  // （19 列×全池行 ≈ 2,000-6,000 节点），切回/回可见时按 _pbLastPayload 补画一帧。
  if (document.hidden || !_signalsTabActive()) return;
  if (_isScrolling()) { _deferHeavy("pb", () => renderPB(pb)); return; }
  const el = document.getElementById("pbBody");
  if (!pb || !pb.has_data) {
    el.innerHTML = '<div class="empty">当日无建仓扫描记录（position_builder 未运行）</div>';
    return;
  }
  const counts = pb.counts || {};
  const condLabels = pb.cond_labels || {};
  // 突破箱体列（第一优先级）— W33 A1: 键名改为 c2_box_breakout
  const boxKey = "c2_box_breakout";
  // 开盘预热提示：今天 09:30-09:45 期间 5 分钟线不足
  const now = new Date();
  const inWarmup = state.date === todayStr() &&
    (now.getHours() === 9 && now.getMinutes() < 45);
  window._pbWarmup = inWarmup;

  // 前后对比 → 变化文字
  const prev = window._pbLast || {};
  const currSig = (pb.rows || []).filter(r => r.verdict === "signal").map(r => r.code).sort().join(",");
  const currApp = (pb.rows || []).filter(r => r.verdict === "approaching").map(r => r.code).sort().join(",");
  window._pbLast = { sig: currSig, app: currApp, ts: pb.refreshed_at || "" };
  let delta = "";
  if (prev.sig !== undefined && prev.sig !== currSig) {
    const prevS = (prev.sig || "").split(",").filter(Boolean);
    const currS = currSig.split(",").filter(Boolean);
    const added = currS.filter(c => !prevS.includes(c));
    const removed = prevS.filter(c => !currS.includes(c));
    if (added.length) delta += ` 🆕 新增signal: ${added.join(",")}`;
    if (removed.length) delta += ` ⬇ 退出signal: ${removed.join(",")}`;
  }
  if (!delta && prev.app !== undefined && prev.app !== currApp) {
    const prevA = (prev.app || "").split(",").filter(Boolean);
    const currA = currApp.split(",").filter(Boolean);
    const moved = currA.filter(c => !prevA.includes(c)).length + prevA.filter(c => !currA.includes(c)).length;
    if (moved) delta = ` 📊 approaching 变动 ${moved} 只`;
  }
  if (!delta && prev.sig !== undefined) delta = " ✓ 无变化";
  // P3-2 池分管：按下拉筛选（全部/manual/auto），未标注按 manual
  const _poolFilter = window._pbPoolFilter || "all";
  const srcRows = (pb.rows || []).filter(
    r => _poolFilter === "all" || (r.pool || "manual") === _poolFilter);
  const rows = srcRows.map(r => {
    const poolBadge = (r.pool === "auto")
      ? `<span class="badge" style="background:#2a4a5a;color:#8ad4ff" title="自动盘池（goldminer auto 侧管理，manual 不扫描）">自动</span>`
      : `<span class="badge" style="background:#3a3a3a;color:#bbb" title="人工池（superTrader manual 侧管理）">人工</span>`;
    const conds = r.conditions || {};
    // fix P1-3: insufficient_data 行圆点区显示『—』而非 5 个空心圆
    // （2026-10-16：圆点/tooltip 的渲染已收进 `condCellHtml`，与猎手表共用，见该函数注释）
    const isNoData = r.verdict === "insufficient_data";
    const boxMet = conds[boxKey] || false;
    const boxStr = boxMet ? `<span class="badge signal">🚀突破</span>` : `<span class="off">—</span>`;
    // 方案A (2026-08-15): 建仓条件=时机门控（市场有方向/多头结构/回撤到位）→ "X/3"（金叉为加分不计）
    const iceKeys = ["t_regime", "t_trend", "t_drawdown"];
    const metCount = iceKeys.filter(k => conds[k]).length;
    const metCls = metCount >= 3 ? "up" : metCount >= 2 ? "warn" : "cell-dim";
    // fix P1-3: 行内灰色小字显示 r.errors 首条（hover 看全部）
    const errTxt = (r.errors && r.errors.length)
      ? `<div class="cell-dim" style="font-size:10px;line-height:1.4" title="${esc(r.errors.join("；"))}">⚠ ${esc(r.errors[0])}</div>`
      : "";
    // fix P0-2: 展示每行 scan_time，距今 >10 分钟整行置灰并加『陈旧』标记
    const ageSec = scanAgeSec(r.scan_time);
    const isStale = ageSec !== null && ageSec > 600;
    const scanTimeTxt = r.scan_time ? String(r.scan_time).slice(11, 19) : "";
    const staleBadge = isStale ? ` <span class="badge nodata">陈旧</span>` : "";
    const tagsTxt = r.tags && r.tags.length
      ? r.tags.filter(t => (t.label || "") !== "破5日线").map(t => tagBadge(t)).join(" ")
      : '<span class="cell-dim" style="font-size:10px">…</span>';
    // W33 A1: 通道徽章 + 择时状态
    const chTxt = r.channel === "both" ? "🧊🚀" : r.channel === "iceberg" ? "🧊" : r.channel === "breakout" ? "🚀" : "";
    const chBadge = chTxt ? `<span class="badge" style="background:#3a3a5a;color:#ddd">${chTxt}</span>` : "";
    const apTxt = r.approach_status === "immediate" ? "即时可建" : r.approach_status === "intraday_pending" ? "待日内确认" : r.approach_status === "next_day_pending" ? "待次日确认" : "";
    const apBadge = apTxt ? `<span class="badge" style="background:#5a4a2a;color:#ffd98a">${apTxt}</span>` : "";
    // P1(2026-08-25): verdict/score 脱钩展示——range 市 signal 结构性不可达（t_regime 那30分锁死，
    //   score 上限70）。用 score_ceiling/signal_reachable 诚实呈现，避免"70分"看着像"离signal一步"。
    const _ceiling = (r.score_ceiling != null) ? r.score_ceiling : 100;
    const _reachable = (r.signal_reachable != null) ? r.signal_reachable : true;
    // 2026-10-15：得分口径已两度重构（10-11 移出市场项；10-15 移除随 regime 变的「回撤到位」、
    //   加入「站上MA20(权重3)」与「关键支撑企稳」），**得分与大盘 regime 完全无关** ⇒
    //   旧文案「震荡市 市场有方向那30分锁死、上限70」早已不成立，删掉。
    const scoreCellTitle = _reachable
      ? "综合得分(0~100) = −多头结构 −MACD金叉 −站上MA5 + 3×站上MA20 + 支撑企稳 + 日线阶段分"
        + "（⚠️ 这里的「阶段分」是**旧四阶段**内部口径，与表格「日线阶段」列的三态不同："
        + "实测把得分项换成三态会让得分 IC 由 +0.012 变 −0.030，故只换显示列、不动得分）"
        + "（不站上MA5扣70、不站上MA20扣40；GO ⟹ 两条都站上 ⟹ 得分>0）"
      : `综合得分 · 当前市况(震荡)下 signal 结构性不可达（t_regime 不过）；`
        + `得分本身**与大盘无关**、仍可 0~100`;
    // 2026-10-21 owner：得分旁加 ↑/↓ = 相比**上一个有扫描记录的交易日**在升还是在降。
    //   数据源 `r.score_prev`（后端 `_prev_day_score_map`，口径=该日 scan_time 最新那条的得分）。
    //   null ⇒ 昨天没扫过这只票，**不画箭头**（画成"—"会被误读成"持平"）。
    //   配色沿用本仓 A 股口径（`.up`=红 / `.down`=绿，见 style.css）。
    const _sp = (r.score_prev === null || r.score_prev === undefined) ? null : Number(r.score_prev);
    const _sc = Number(r.composite_score || 0);
    let scoreTrend = "";
    if (_sp !== null && !isNaN(_sp) && !isNaN(_sc)) {
      const _dd = _sc - _sp;
      const _fmt = v => (Number.isInteger(v) ? String(v) : v.toFixed(1));
      if (_dd > 0) {
        scoreTrend = `<span class="up" style="font-size:11px;margin-left:2px" title="较上一交易日上升：${_fmt(_sp)} → ${_fmt(_sc)}（+${_fmt(_dd)}）">▲</span>`;
      } else if (_dd < 0) {
        scoreTrend = `<span class="down" style="font-size:11px;margin-left:2px" title="较上一交易日下降：${_fmt(_sp)} → ${_fmt(_sc)}（${_fmt(_dd)}）">▼</span>`;
      } else {
        scoreTrend = `<span class="cell-dim" style="font-size:11px;margin-left:2px" title="与上一交易日持平（${_fmt(_sc)}）">—</span>`;
      }
    }
    const scoreCellHtml = _reachable
      ? `<b>${r.composite_score}</b>${scoreTrend}`
      : `<b>${r.composite_score}</b>${scoreTrend}<span class="cell-dim" style="font-size:10px">/${_ceiling}🔒</span>`;
    // 2026-10-19 owner：建仓信号扫描**整行底色**改为「站上 5 日均线=绿 / 其它=红」，
    //   与得分里 −70 悬崖的口径一致（原来按得分 <20 红/≥20 绿，会和规则脱节）。
    //   无 MA5 特征（旧数据/未扫描）不着色，避免把"无数据"画成"破位"。
    const _tf = r.timing_features || {};
    const _above5 = _tf.above_ma5;
    const _scoreBg = (_above5 === true) ? "background:rgba(63,185,80,.10);"
      : (_above5 === false) ? "background:rgba(248,81,73,.12);" : "";
    // 建仓/加仓时机门控徽章（timing_gate: 多头追强/空头抄底/震荡降频）
    // ⚠️ 2026-10-21 owner：「空头·NO-GO」这个徽章不要了，相关代码删除。
    //   它和右侧「时机条件」列（●/○ 圆点 + 悬停说明）重复，且 `空头·NO-GO` 是常态（震荡/空头
    //   本来就降频），一屏全是同一个徽章只是噪音。判定/条件仍由「判定」「时机条件」两列表达。
    //   `_tm` 还要给下面的「🚫否决」徽章取 reason，故保留引用。
    const _tm = r.timing || {};
    // W35(2026-08-25) 日内右侧确认徽章：GO 后是否已过 15分钟确认（站上EMA8+放量+站上VWAP）。
    //   未确认 → GO 被降级为 approaching(待日内确认)，此徽章说明差在哪。
    const _ic = r.intraday_confirm;
    let icBadge = "";
    if (_ic) {
      if (_ic.insufficient) {
        icBadge = `<span class="badge" title="日内确认: ${esc(_ic.detail || "")}" style="background:#4a4a5a;color:#bbb">确认·数据不足</span>`;
      } else if (_ic.passed) {
        icBadge = `<span class="badge" title="日内确认: ${esc(_ic.detail || "")}" style="background:#1f6f3f;color:#fff">日内✓确认</span>`;
      } else {
        icBadge = `<span class="badge" title="日内确认未过(GO已降级为待确认): ${esc(_ic.detail || "")}" style="background:#7a5a2a;color:#ffd98a">待日内确认</span>`;
      }
    }
    // 2026-08-27: 否决因子徽章（爆量≥3倍20日均量 / 偏离MA60>+20%，仅 trend_up 追强侧触发）。
    //   conditions.t_veto 仅在触发时由后端写入（false）；未触发时键不存在，不显示。
    let vetoBadge = "";
    if (conds.t_veto === false) {
      const _vt = ((r.timing || {}).veto || []).join("、") || (_tm.reason || "");
      vetoBadge = `<span class="badge" title="否决因子触发（建仓被压为 approaching）：${esc(_vt)}" style="background:#7a2a2a;color:#ffd98a">🚫否决</span>`;
    }
    // 卡点直观化(2026-08-25)：一句话"卡在哪、差多少" + hover 完整差距清单。
    //   signal 无卡点；pending/archived/无数据 不显示（那是未扫描态，非条件卡）。
    //   点击卡点标签打开条件详情面板
    let blockLine = "";
    if (r.block_reason && r.verdict !== "signal" && r.verdict !== "pending"
        && r.verdict !== "archived" && r.verdict !== "insufficient_data") {
      const bk = Array.isArray(r.blockers) ? r.blockers : [];
      const full = bk.length
        ? bk.map(b => `• ${b.label}：${b.gap_txt}（需${b.need}）`).join("\n")
        : r.block_reason;
      const code = r.code || '';
      const name = r.name || code;
      blockLine = `<div class="cell-dim" style="font-size:11px;line-height:1.5;color:#ffb454;margin-top:2px;cursor:pointer;" title="${esc(full)}" onclick="event.stopPropagation();openConditionDetail('${esc(code)}','${esc(name)}')">🔸 ${esc(r.block_reason)}${bk.length > 1 ? ` <span style="color:#888">(+${bk.length - 1}项)</span>` : ""}</div>`;
    }
    // 追踪中徽章：在建仓股池监控、尚未触发 signal/archived 的股票明确标出（弱/等待/无数据也显示在监控）
    const monitorBadge = (!r.in_holdings && r.verdict !== "signal" && r.verdict !== "archived")
      ? `<span class="badge monitor" title="在建仓股池中监控，等待触发买点">追踪中</span>`
      : "";
    // 2026-11-11 owner：本列由「30min判定」改为「站上5日线天数」（火焰徽标）。
    // 后端 `r.ma5_streak` 从这一轮第一次站上 5 日线开始连续计数，跌破即归零。
    const mvCell = `<td style="text-align:center">${ma5StreakHtml(r.ma5_streak)}</td>`
      + `<td style="text-align:center">${ma5PrevHtml(r.ma5_streak_prev)}</td>`
      + `<td style="text-align:center">${ma5CurBreakHtml(r.ma5_streak_break)}</td>`
      + `<td style="text-align:center">${ma5PrevBreakHtml(r.ma5_streak_prev_break)}</td>`;
    // 仓位结构（2026-10-11）：读后端 `r.structure`（主线程零计算；未热=⏳，10s 轮询自动补）。
    // 渲染与持仓体检/猎手板块**共用** `structCellHtml`（同一真源、同一外观）。
    const stCell = structCellHtml(r.structure);
    return `
      <tr id="pb-row-${esc(r.code || '')}" data-ma5sum="${r.build_ma5_prev4_sum ?? ''}" ondblclick="openStockChart('${esc(r.code||'')}','${esc(r.name||r.code||'')}')" style="cursor:pointer;${_scoreBg}${isStale ? "opacity:.45;" : ""}" title="双击看K线${isStale ? "（数据陈旧，距今超过10分钟）" : ""}">
        <td>${focusStarHtml(r.code || "")}${esc(r.name || "")} <span class="mono cell-dim">${esc(r.code || "")}</span>
          ${monitorBadge}${chBadge}${apBadge}${icBadge}${vetoBadge}${r.in_holdings ? `<span class="badge hold" title="${r.manual_added ? "手动加入的持仓票：按 2026-11-17 规则放行显示，可在这里看补仓/加仓信号" : "持仓票"}">持仓${r.held_qty ? " " + r.held_qty + "股" : ""}</span>` : ""}${errTxt}${blockLine}</td>
        <td style="text-align:center">${poolBadge}</td>
        <td class="num" data-pbmc="${esc(r.code || '')}">${r.mktcap != null ? hunterMktcapHtml({ mktcap: r.mktcap }) : '<span class="cell-dim">—</span>'}</td>
        <td class="num" title="${esc(scoreCellTitle)}">${scoreCellHtml}</td>
        <td class="num ${metCls}"><b>${isNoData ? "—" : metCount + "/3"}</b></td>
        ${dayStageCellHtml(r.structure)}
        ${ma20FlagCellHtml(_tf.above_ma20)}
        <td class="num" data-pbpx="${esc(r.code || '')}">${fmt(r.price)}<div style="font-size:10px">${pctHtml(r.change_pct, "实时涨幅（随行情每 10s 刷新）")}</div></td>
        <td style="text-align:center">${boxStr}</td>
        <td style="max-width:220px;line-height:1.7">${tagsTxt}<span data-ma5badge="${esc(r.code)}"></span></td>
        ${maReclaimCellHtml(r.ma_reclaim)}
        ${condCellHtml(conds, condLabels, isNoData, (r.timing || {}).veto)}
        ${mvCell}
        ${stCell}
        ${ma5CellHtml(r.structure)}
        ${up30CellHtml(r.up30, r.up30_prev)}
        ${chg5CellHtml(r.chg5)}
        ${bias5CellHtml(r.bias5)}
        ${dev365CellHtml(r.dev365)}
        <td>${!r.in_holdings ? `<button class="mini-btn" style="font-size:10px;padding:0 5px;color:#3fb950" onclick="confirmPosition('${esc(r.code||'')}',document.getElementById('pb-row-${esc(r.code||'')}'))" title="人工确认建仓（回写 signal_history）">✓确认</button><button class="mini-btn" style="font-size:10px;padding:0 5px;color:#f85149" onclick="removeFromWatchlist('${esc(r.code||'')}',document.getElementById('pb-row-${esc(r.code||'')}'))" title="从股池移除">✕</button>` : ""}</td>
      </tr>`;
  }).join("");

  // fix P0-1: counts 已是按 code 去重的股票数，徽章统一『只』口径并加 tooltip
  // fix P1-7: insufficient_data/pending 用独立灰色 nodata 徽章，不再落入 weak
  const badgeClsOf = k => k === "signal" ? "signal" : k === "approaching" ? "approach"
    : (k === "insufficient_data" || k === "pending" || k === "archived") ? "nodata" : "weak";
  const c = k => counts[k] ? `<span class="badge ${badgeClsOf(k)}" title="按股票数统计（按 code 去重）">${k}: ${counts[k]}只</span>` : "";
  // 2026-08-27: watch_signal 独立计数徽章（此前在计数里消失，只落 weak 样式）
  const cWatch = counts["watch_signal"]
    ? `<span class="badge" style="background:#2a4a5a;color:#8ad4ff" title="震荡市观察态：结构+回撤达标但市场无方向，只喂样本不推送">观察: ${counts["watch_signal"]}只</span>` : "";
  // fix P0-2: refreshed_at 语义为数据最后写入时间，直接展示
  const refreshed = pb.refreshed_at ? `<span class="live-dot"></span> ${esc(pb.refreshed_at)}${delta ? ` <span class="aw-delta">${delta}</span>` : ""}` : "";
  el.innerHTML = `
    <div class="card">
      <div style="display:flex;gap:8px;margin-bottom:6px;flex-wrap:wrap;align-items:center">
        ${c("signal")}${c("approaching")}${c("weak")}${cWatch}${c("insufficient_data")}${c("archived")}
        <span class="cell-dim mono" style="font-size:10px;margin-left:auto" title="数据最后写入时间（前端盘中每10s拉取）">${refreshed}</span>
      </div>
      ${pb.note ? `<div class="cell-dim" style="font-size:11px;margin-bottom:6px">⚠ ${esc(pb.note)}</div>` : ""}
      ${inWarmup ? `<div class="warmup-banner">⏳ 开盘预热中：5分钟K线累积中（需≥3根），09:45 后出完整信号</div>` : ""}
  ${pb.progress ? `<div class="cell-dim" style="font-size:10px;margin-bottom:6px">扫描进度: <b>${pb.progress.scanned}/${pb.progress.total_candidates}</b> 只已扫${pb.progress.pending ? ` · <b class="warn">${pb.progress.pending}</b> 只待扫描` : ''} · 已扫描 <b>${pb.progress.online_fetched}</b> 只 · 无数据 <b class="warn" title="insufficient_data：5分钟K线/快照不足，未参与条件判定">${pb.progress.no_data}</b> 只<span class="cell-dim">（K线/快照不足）</span></div>` : ""}
      <table>
        <thead><tr>
          <th>股票</th><th title="P3-2 池分管：人工=manual侧扫描 / 自动=auto侧管理">池</th>
          <th class="num" title="总市值（亿元，腾讯实时快照，与「价」同一轮 10s 刷新；悬停看流通市值）。取不到显示 —">市值<br><span style="font-size:9px;opacity:.6">亿</span></th>
          <th class="num">得分</th><th class="num">通过</th>
          <th title="日线三态（描述状态，紧挨得分/通过便于对照）：多头=MA60 近20个交易日上涨>3%；空头=MA60 近20日下跌>3%；震荡=其余（60日线走平）。⚠️ 实测(977只×2017-2026/156万股票·日)：分布 多头31%/震荡39%/空头30%；未来20日超额 多头 +0.05% ≈ 震荡 +0.03% > 空头 −0.35%(t=−3.5)，H=5/10/20 排序一致。仅作状态描述，不是买卖信号。⚠️ 得分里的阶段项**仍是旧四阶段口径**（三态映射会让得分 IC 变负）">日线阶段</th>
          <th title="是否站上 20 日线（观察列，不驱动判定）。⚠️ 行底色才是 5 日线口径（站上=绿、其它=红，得分 −70 悬崖同源）；本列只看 20 日线。">20日线<br><span style="font-size:9px;opacity:.6">观察</span></th>
          <th class="num" title="实时价 + 实时涨幅（随行情每 10s 刷新）。取不到显示 — 而不是 0.00%：不把「无数据」画成「平盘」">价<br><span style="font-size:9px;opacity:.6">涨幅</span></th>
          <th title="突破箱体=第一优先级">突破</th>
          <th title="通道/箱体/背离等技术形态。背离标签已**自带周期**（如「日线顶背离」），与 30 分钟口径不同源（『站上5日线』是天数口径）—— 悬停标签可见确认日期">技术标签</th>
          <th title="**当日**刚站上 5/10/20/30/60 日线的**时刻**（该日 5min bar 里第一次收盘价站上该均线）。口径：昨收 < 昨MA(p) 且 现价 > 今MA(p)；只看今天，历史日期无当日分钟数据所以是 —">均线突破<br><span style="font-size:9px;opacity:.6">当日·时刻</span></th>
          <th title="时机门控：市场有方向/多头结构/回撤到位（GO→signal，震荡→降频）">时机条件</th>
          <th title="连续站上 5 日线的天数（从第一次站上那天算起；跌破 5 日线即归零）。🔥 颜色越深=连续越久。数据=本地日线缓存 + 盘中当日那根用实时价（随 10s 行情刷新）">站上5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
          <th title="上一轮（当前这轮之前最近一次）连续站上 5 日线的总天数">上一轮<br><span style="font-size:9px;opacity:.6">天数</span></th>
          <th title="当前已连续跌破 5 日线的天数">破5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮连续跌破 5 日线的天数">上轮破线<br><span style="font-size:9px;opacity:.6">天数</span></th>
          <th title="仓位结构（30min/10min，供仓位管理参考）：止损=10min 最近已确认摆动低点；阶段=10min 四阶段(①蓄势/②抬升/③派发/④下跌)；30m=30min MA65 中期方向；折价=现价/止损-1（到-4.3%记满）。破位时给出三档下档支撑挂单价与5日成交率估计。⚠️ 是**结构参考、不是买卖信号**——机械按阶段加减仓经实测无正贡献(纯择时-1.4~+2.7pp不显著)，「破前低就清仓」-30pp强有害；唯一有证据的是破位后在下档支撑挂限价补仓(改善成本结构、不提高期望)。悬停看明细">仓位结构</th>
          <th title="30min MA5 状态（**纯展示**）：现价相对 5×30min 均线 站上/跌破，及距上次翻转几根。⚠️ 实测**无前瞻信息量**（状态/跃迁 × 站上/跌破 四口径，同日同bar-of-day对照 |diff|≤0.03pp、|t|≤2.4）⇒ 仅供参考，不参与任何判定。朴素对照的 −0.343pp(t=−25.5) 是日内时段伪影">30m MA5<br><span style="font-size:9px;opacity:.6">仅展示</span></th>
          ${UP30_TH}
          ${CHG5_TH}
          <th class="num" title="${BIAS5_TH_TITLE}">5日乖离<br><span style="font-size:9px;opacity:.6">(价−MA5)/MA5</span></th>
          <th title="(现价 − 365 日均线)/365 日均线。**着色 = 风险灯**：≥ +60% 或 ≤ −45% 标红，其余绿（绿色≠看多）。日线不足 365 根显示 —">偏离365日线<br><span style="font-size:9px;opacity:.6">风险灯</span></th>
          <th></th>
        </tr></thead>
        <tbody>${rows || '<tr><td colspan="23" class="empty">无扫描结果</td></tr>'}</tbody>
      </table>
      <div class="cell-dim" style="font-size:11px;margin-top:8px">●=通过 ○=未通过 · 时机条件：${Object.values(condLabels).join(" / ")} · 第5位🚫=否决因子(爆量≥3倍或偏离MA60超+20%) · GO(多头追强/空头抄底)→signal，震荡→降频 · 观察=震荡市结构达标(不推送) · 盘中每10s刷新</div>
    </div>`;
  // fix P1-2: 页脚文案与后端实际逻辑一致（≥80 且突破箱体→signal，突破另需≥40）
}

/* ---- P3-2 池分管：切换池筛选下拉时重渲染建仓表 ---- */
function setPoolFilter(v) {
  window._pbPoolFilter = v;
  if (window._pbLastPayload) renderPB(window._pbLastPayload);
}

/* ===== 筛选预设（2026-11-14，TradingView「Screener 保存筛选」落地）=====
   把「建仓信号扫描」当前的筛选状态（池分管 / 扫描日期 / 代码·名称搜索）存成命名预设，
   一键切回。存 localStorage，键 superTrader.screenerPresets，最多 20 条。 */
const SCREENER_LS_KEY = "superTrader.screenerPresets";
const SCREENER_PRESET_CAP = 20;

function buildScreenerPreset(name, state, savedAt) {
  // 归一化一条预设：name 必填（trim 后非空）；pool 只收 all/manual/auto；
  // date/code/nameQ 可选，空值剔除。savedAt 由调用方给（测试可控），缺省取当前毫秒。
  if (name == null) return null;
  name = String(name).trim();
  if (!name) return null;
  const st = (state && typeof state === "object") ? state : {};
  const pool = (st.pool === "manual" || st.pool === "auto") ? st.pool : "all";
  const out = { name, pool, savedAt: (savedAt != null ? savedAt : Date.now()) };
  if (st.date) { const v = String(st.date).slice(0, 10).trim(); if (v) out.date = v; }
  if (st.code) { const v = String(st.code).trim(); if (v) out.code = v; }
  if (st.nameQ) { const v = String(st.nameQ).trim(); if (v) out.nameQ = v; }
  return out;
}

function mergeScreenerPresets(list, preset, cap) {
  // 同名覆盖，其余按 savedAt 新→旧；cap 上限（默认 20，<1 按 20）。
  const n = (cap != null && isFinite(cap) && cap >= 1) ? Math.floor(cap) : 20;
  const arr = Array.isArray(list) ? list.slice() : [];
  if (!preset) return arr.slice(0, n);
  const rest = arr.filter(p => p && p.name !== preset.name);
  rest.unshift(preset);
  rest.sort((a, b) => (b.savedAt || 0) - (a.savedAt || 0));
  return rest.slice(0, n);
}

function _screenerRead() {
  try { return JSON.parse(localStorage.getItem(SCREENER_LS_KEY) || "[]") || []; }
  catch (e) { return []; }
}
function _screenerWrite(list) {
  try { localStorage.setItem(SCREENER_LS_KEY, JSON.stringify(list)); } catch (e) { /* 隐私模式忽略 */ }
}
function _screenerCapture() {
  return {
    pool: window._pbPoolFilter || "all",
    date: (document.getElementById("pbScanDate") || {}).value,
    code: (document.getElementById("pbSearchCode") || {}).value,
    nameQ: (document.getElementById("pbSearchName") || {}).value,
  };
}
function refreshScreenerPresets() {
  const sel = document.getElementById("screenerPresetSel");
  if (!sel) return;
  const keep = sel.value;
  const list = _screenerRead();
  sel.innerHTML = '<option value="">— 筛选预设 —</option>'
    + list.map(p => `<option value="${esc(p && p.name ? p.name : "")}">${esc(p && p.name ? p.name : "")}</option>`).join("");
  if (keep && list.some(p => p && p.name === keep)) sel.value = keep;
}
function saveScreenerPreset() {
  const nameEl = document.getElementById("screenerPresetName");
  const p = buildScreenerPreset(nameEl ? nameEl.value : "", _screenerCapture());
  if (!p) { _paToast("预设名不能为空", "err"); return; }
  _screenerWrite(mergeScreenerPresets(_screenerRead(), p, SCREENER_PRESET_CAP));
  if (nameEl) nameEl.value = "";
  refreshScreenerPresets();
  const sel = document.getElementById("screenerPresetSel");
  if (sel) sel.value = p.name;
  _paToast(`已保存筛选预设「${p.name}」`, "ok");
}
function applyScreenerPreset(name) {
  if (!name) return;
  const p = _screenerRead().find(x => x && x.name === name);
  if (!p) return;
  const poolSel = document.getElementById("pbPoolFilter");
  if (poolSel && poolSel.value !== p.pool) poolSel.value = p.pool;
  if ((window._pbPoolFilter || "all") !== p.pool) setPoolFilter(p.pool);
  if (p.date) { const d = document.getElementById("pbScanDate"); if (d) d.value = p.date; }
  if (p.code != null) { const c = document.getElementById("pbSearchCode"); if (c) c.value = p.code; }
  if (p.nameQ != null) { const q = document.getElementById("pbSearchName"); if (q) q.value = p.nameQ; }
  _paToast(`已应用筛选预设「${p.name}」`, "ok");
}
function deleteScreenerPreset() {
  const sel = document.getElementById("screenerPresetSel");
  const name = sel ? sel.value : "";
  if (!name) { _paToast("先选一个预设再删", "err"); return; }
  _screenerWrite(_screenerRead().filter(x => x && x.name !== name));
  refreshScreenerPresets();
  _paToast(`已删除筛选预设「${name}」`, "ok");
}

/* ---- P4-3 自动盘页：读 t_io/bridge ---- */
/* ===== 自动盘 · 市场风格轮动器（2026-12-20）=====
   后端 load_market_style_rotator：日频指标后台单飞计算 + 盘中实时叠加指数；
   16 个风格方格（4×4），每格显示匹配度/排名/日变化/驱动指标。 */
let _styleRotatorRetryTimer = null, _styleRotatorRetryN = 0;
function onStyleRotatorWeekChange() {
  const sel = document.getElementById("styleRotatorWeek");
  if (sel && sel.value) loadMarketStyleRotator(false, sel.value);
}
async function loadMarketStyleRotator(force, week) {
  if (force) {
    _styleRotatorRetryN = 0;
    if (_styleRotatorRetryTimer) { clearTimeout(_styleRotatorRetryTimer); _styleRotatorRetryTimer = null; }
  }
  let wk = (week !== undefined) ? week : null;
  if (wk === null || wk === undefined) {
    const sel0 = document.getElementById("styleRotatorWeek");
    if (sel0 && sel0.value) wk = sel0.value;
  }
  let d = null;
  try {
    d = await apiCall("load_market_style_rotator", !!force, wk || null);
  } catch (e) {
    const head = document.getElementById("styleRotatorHead");
    if (head) head.innerHTML = `<div class="empty">市场风格轮动器读取失败：${esc(e && e.message || e)}</div>`;
    return;
  }
  if (d && d.warming && _styleRotatorRetryN < 8) {
    _styleRotatorRetryN++;
    if (!_styleRotatorRetryTimer) {
      _styleRotatorRetryTimer = setTimeout(() => {
        _styleRotatorRetryTimer = null;
        loadMarketStyleRotator(false, wk || null);
      }, 1200);
    }
  }
  renderMarketStyleRotator(d);
}

function _strFitClass(fit) {
  const t = String(fit || "");
  if (t.includes("高")) return "fit-high";
  if (t.includes("低")) return "fit-low";
  return "fit-mid";
}

let _styleRotatorRenderSig = "", _styleRotatorWeeksSig = "";
function renderMarketStyleRotator(d) {
  const head = document.getElementById("styleRotatorHead");
  const grid = document.getElementById("styleRotatorGrid");
  if (!head || !grid) return;
  if (!d || !d.available) {
    head.innerHTML = `<div class="empty">${esc((d && (d.message || d.error)) || "市场风格指标计算中...")}</div>`;
    grid.innerHTML = "";
    _styleRotatorRenderSig = "";
    return;
  }
  const t = d.top || {}, m = d.metrics || {};
  const weeks = d.weeks || [];
  // 同一周且分数未变化 ⇒ 不重建 DOM（避免 10s/低频轮询无谓重绘；WebView2 卡死优化）
  const sig = [d.week || "", d.top && d.top.key, d.top && d.top.score,
    (d.styles || []).map(s => `${s.key}:${s.score}:${s.delta}`).join(","),
    d.data_as_of || "", d.week_as_of || ""].join("|");
  if (sig === _styleRotatorRenderSig) return;
  _styleRotatorRenderSig = sig;
  const selW = document.getElementById("styleRotatorWeek");
  if (selW) {
    if (weeks.length) {
      const wSig = weeks.map(w => `${w.week}|${(w.top && w.top.name) || ""}`).join(",");
      if (wSig !== _styleRotatorWeeksSig) {
        _styleRotatorWeeksSig = wSig;
        selW.innerHTML = weeks.slice().reverse().map(w => {
          const tname = (w.top && w.top.name) || "";
          const d1 = String(w.week_start || "").slice(5), d2 = String(w.week_end || "").slice(5);
          return `<option value="${esc(w.week)}">${esc(w.week)} (${esc(d1)}~${esc(d2)}) · ${esc(tname)}</option>`;
        }).join("");
      }
      selW.value = d.week || "";
      selW.style.display = "";
    } else {
      selW.style.display = "none";
    }
  }
  const isLatest = !d.latest_week || d.week === d.latest_week;
  const bestLabel = (isLatest && d.in_progress) ? "本周最匹配" : (isLatest ? "最近一周最匹配" : "该周最匹配");
  const sgn = (v, dgt) => (v == null || isNaN(Number(v)) ? "—" : (Number(v) >= 0 ? "+" : "") + Number(v).toFixed(dgt == null ? 2 : dgt));
  const top3 = (d.top3 || []).map(x => `<span class="str-chip">${esc(x.name)} <b>${fmt(x.score, 1)}</b></span>`).join("");
  const chips = [
    `上证 1日 <b>${sgn(m.index_ret1, 2)}%</b>`,
    `5日 <b>${sgn(m.index_ret5, 2)}%</b>`,
    `20日 <b>${sgn(m.index_ret20, 2)}%</b>`,
    `20日波动 <b>${fmt(m.vol20, 2)}%</b>`,
    `板块广度(>MA20) <b>${fmt(m.sector_pct20, 1)}</b> <span style="opacity:.7">(${fmt(m.sector_n, 0)}板块, 5日Δ${sgn(m.sector_chg20_5d, 1)})</span>`,
    `小盘-大盘5日 <b>${sgn(m.small_vs_large_5, 2)}pp</b>`,
    `成长-上证5日 <b>${sgn(m.growth_vs_sh_5, 2)}pp</b>`,
    `涨停/跌停 <b>${m.zt_count == null ? "—" : m.zt_count}/${m.dt_count == null ? "—" : m.dt_count}</b>`,
    `炸板率 <b>${m.zb_rate == null ? "—" : (Number(m.zb_rate) * 100).toFixed(0) + "%"}</b>`,
    `情绪热度 <b>${sgn(m.spec_heat, 2)}</b>`,
    `大盘状态 <b>${esc(m.regime || "—")}</b>`,
  ].join("");
  const wkRange = (d.week_start && d.week_end) ? `${d.week_start}～${d.week_end}` : "";
  head.innerHTML = `
    <div class="str-topline">
      <span class="str-best">${bestLabel}：${esc(t.name || "—")} <b>${fmt(t.score, 1)}</b> 分${t.lead != null ? ` · 领先 ${fmt(t.lead, 1)}` : ""}${t.osc_fit ? `<span class="str-fit ${_strFitClass(t.osc_fit)}" style="margin-left:4px">OSC ${esc(t.osc_fit)}</span>` : ""}</span>
      <span class="str-top3">${top3}</span>
    </div>
    <div class="str-metrics">${chips}</div>
    <div class="str-legend">周度视图 ${esc(d.week || "—")}${wkRange ? "（" + esc(wkRange) + "）" : ""} · 数据截至 ${esc(d.week_as_of || d.as_of || "—")} · ${d.in_progress ? "本周进行中，周末形成快照" : "已收盘周度快照"} · ${esc(d.note || "")}</div>`;
  const tiles = (d.styles || []).map(s => {
    const score = Number(s.score || 0);
    const scCls = score >= 65 ? "sc-hot" : score >= 55 ? "sc-warm" : "sc-cool";
    const delta = s.delta == null ? "—" : (Number(s.delta) >= 0 ? "+" : "") + Number(s.delta).toFixed(1);
    const trCls = s.trend === "升温" ? "str-trend-up" : (s.trend === "降温" ? "str-trend-down" : "");
    const drv = (s.drivers || []).map(x => esc(x)).join(" · ");
    const tip = `${s.name}｜${s.desc || ""}｜匹配度 ${fmt(s.score, 1)}（排名 ${s.rank}）｜周环比 ${delta} ${s.trend || ""}｜驱动 ${drv}`;
    return `<div class="str-tile${s.is_top ? " is-top" : ""}" title="${esc(tip)}">
      <div class="str-tile-top">
        <span class="str-name">${esc(s.name)}</span>
        <span class="str-fit ${_strFitClass(s.osc_fit)}" title="OSC 研究适配参考（非买卖信号）">OSC ${esc(s.osc_fit || "—")}</span>
      </div>
      <div class="str-score-row">
        <span class="str-score ${scCls}">${fmt(s.score, 1)}</span>
        <span class="str-score-unit">匹配度</span>
        <span class="str-rank">#${s.rank || "—"} · 周<span class="${trCls}">${delta}</span></span>
      </div>
      <div class="str-bar"><i style="width:${Math.max(0, Math.min(100, score))}%"></i></div>
      <div class="str-desc">${esc(s.desc || "")}</div>
      <div class="str-drivers">${drv || "—"}</div>
    </div>`;
  }).join("");
  grid.innerHTML = tiles;
}

async function loadAutoStatus() {
  try {
    const d = await apiCall("load_auto_status");
    renderAutoStatus(d);
  } catch (e) { /* pywebview 未就绪时忽略 */ }
}

function renderAutoStatus(d) {
  const hb = d && d.heartbeat;
  // KILL_SWITCH 全页顶部红色横幅（P4-3）
  const ksb = document.getElementById("killSwitchBanner");
  if (ksb) {
    if (d && d.kill_switch) {
      ksb.innerHTML = '⛔ KILL_SWITCH 已触发 —— 自动盘已停止下单/买入，请人工检查';
      ksb.style.display = "block";
    } else {
      ksb.style.display = "none";
    }
  }
  const el = document.getElementById("autoStatusBody");
  if (!el) return;
  if (!hb) {
    el.innerHTML = '<div class="empty">无自动盘心跳（auto 引擎未运行，或 t_io/bridge/heartbeat.json 不存在）</div>';
    renderAutoPositions(null);
    return;
  }
  const counts = d.events || {};
  const countBadge = k => counts[k] ? `<span class="badge" style="background:#2a4a5a;color:#8ad4ff">${k}: ${counts[k]}</span>` : "";
  const latest = (d.latest || []).map(e => {
    const color = e.event === "reject" ? "#f85149" : e.event === "risk" ? "#ffb454"
      : e.event === "fill" ? "#3fb950" : "#8ad4ff";
    const tm = (e.time || "").slice(11, 19);
    const extra = e.side ? ` ${e.side}${e.qty ? ` ${e.qty}` : ""}${e.price ? `@${e.price}` : ""}` : "";
    return `<div style="font-size:11px;line-height:1.7;border-bottom:1px solid #333;display:flex;gap:6px;align-items:center">
      <span class="badge" style="background:${color};color:#111">${esc(e.event)}</span>
      <span class="mono cell-dim">${esc(tm)}</span><span>${esc(e.code || "")}</span>
      <span class="cell-dim">${esc(e.detail || "")}${extra}</span></div>`;
  }).join("") || '<div class="cell-dim">今日无 order/fill/reject/risk 事件</div>';
  const regime = esc(hb.index_regime || "—");
  const cash = hb.cash != null ? fmt(hb.cash, 0) : "—";
  const posCount = Object.keys(hb.positions || {}).length;
  el.innerHTML = `
    <div class="card">
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px">
        <span class="live-dot"></span> 心跳 <span class="mono">${esc(hb.time || "")}</span> bar=${esc(hb.bar || "")}
        ${countBadge("order")}${countBadge("fill")}${countBadge("reject")}${countBadge("risk")}
        <span class="cell-dim mono" style="margin-left:auto">现金 ${cash} · 持仓 ${posCount} 只 · 大盘 ${regime} ${hb.index_score != null ? esc(hb.index_score) : ""}</span>
      </div>
      <div class="cell-dim" style="font-size:11px;margin-bottom:4px">最新 10 条 order/fill/reject/risk 事件（t_io/bridge/events_*.jsonl）</div>
      ${latest}
    </div>`;
  renderAutoPositions(hb.positions);
}

function renderAutoPositions(positions) {
  // 自动盘持仓台账（P4-3），来源标注「自动」
  const els = ["autoPositionsBody"].map(
    id => document.getElementById(id)).filter(Boolean);
  if (!els.length) return;
  if (!positions || !Object.keys(positions).length) {
    const empty = '<div class="empty">无自动盘持仓数据（auto 引擎未运行或空仓）</div>';
    els.forEach(el => { el.innerHTML = empty; });
    return;
  }
  const srcBadge = '<span class="badge" style="background:#2a4a5a;color:#8ad4ff" title="自动盘（goldminer auto 侧管理）">自动</span>';
  const rows = Object.entries(positions).map(([code, p]) => {
    // 成本来源提示：引擎 heartbeat 的 cost 在加仓后不重新加权，故口径以 fill 派生为准
    const costTip = p.cost_src === "fill派生"
      ? '成交流派生的加权均价（不含手续费，同券商「持仓均价」）· 引擎 heartbeat 加仓后不重算'
      : "引擎 heartbeat 快照（成交流数量对不上，无法派生）";
    return `<tr>
      <td>${(p.name && p.name !== code)
        ? `${esc(p.name)} <span class="mono cell-dim">${esc(code)}</span>`
        : `<span class="mono">${esc(code)}</span>`}</td>
      <td>${srcBadge}</td>
      <td class="num">${fmt(p.qty, 0)}</td>
      <td class="num" title="${esc(costTip)}">${fmt(p.cost, 3)}</td>
      <td class="num">${fmt(p.last_price, 3)}</td>
      <td class="num">${fmt(p.market_value, 0)}</td>
      <td class="num ${clsOf(p.unreal_pnl)}">${p.unreal_pnl == null ? "—" : (p.unreal_pnl >= 0 ? "+" : "") + fmt(p.unreal_pnl, 0)}</td>
    </tr>`;
  }).join("");
  const html = `<table><thead><tr><th>股票</th><th>来源</th><th class="num">持仓</th><th class="num">成本</th>
    <th class="num">最新价</th><th class="num">市值</th><th class="num">浮动盈亏</th></tr></thead><tbody>${rows}</tbody></table>`;
  els.forEach(el => { el.innerHTML = html; });
}

/* ---- 自动盘盈亏账单（2026-10-10 需求5）：每次建仓→清仓为一周期 ----
   2026-11-22 P1-3：流水增量瘦帧 —— 每拍记住 fills 指纹（append-only：条数+最新一条的 md5），
   下拍回传 `fills_sig` + `fills_limit=AUTO_FILLS_SHOW`（界面本来就只显示尾 200 条）。
   指纹命中 ⇒ 响应**不带 fills**（~1MB → KB 级），复用本地缓存渲染；有新成交 ⇒ 回尾 200 条替换。
   summary/stocks/daily 等小字段照常每拍更新。 */
let _autoFillsSig = null, _autoFillsCache = null;
async function loadAutoPnl() {
  try {
    const d = await apiCall("load_auto_pnl", _autoFillsSig, AUTO_FILLS_SHOW);
    if (d && !d.error) {
      if (d.fills_sig) {
        _autoFillsSig = d.fills_sig;
        if (d.fills) _autoFillsCache = d.fills;        // 新流水 ⇒ 替换本地缓存
        else if (_autoFillsCache) d.fills = _autoFillsCache;   // 指纹命中 ⇒ 复用本地缓存渲染
      }
      renderAutoPnl(d);
    }
  } catch (e) { /* 桥接未就绪/后端异常时忽略 */ }
}

function renderAutoPnl(d) {
  state.autoLedger = d || {};
  if (document.hidden) return;   // P1-10：隐藏期只更新 state，DOM 回可见时按 state.autoLedger 补画
  renderAutoLedger(d || {});
  const body = document.getElementById("autoPnlBody");
  if (!body) return;
  if (d.error) { body.innerHTML = `<div class="empty">盈亏账单读取失败: ${esc(d.error)}</div>`; return; }
  const s = d.summary || {};
  updateSidebarAuto(s);
  const sumEl = document.getElementById("autoPnlSummary");
  if (sumEl) {
    const f = (v, cls) => v == null ? "—" : `<span class="${cls || ""}">${(v >= 0 ? "+" : "") + fmt(v, 0)}</span>`;
    sumEl.innerHTML = `总资产 <b>${fmt(s.total_assets || 0, 0)}</b> · `
      + `已实现 ${f(s.realized_pnl, clsOf(s.realized_pnl))} · `
      + `在场浮盈 ${f(s.unreal_pnl, clsOf(s.unreal_pnl))} · `
      + `持仓市值 ${fmt(s.market_value || 0, 0)}（成本 ${fmt(s.cost_basis || 0, 0)}）· `
      + `现金 ${s.cash == null ? "—" : fmt(s.cash, 0)} · `
      + `在场 ${s.positions_count || 0} 只`;
  }
  const stocks = d.stocks || [];
  if (!stocks.length) { body.innerHTML = '<div class="empty">无自动盘成交记录（t_io/bridge/events_*.jsonl 为空）</div>'; return; }
  const rows = stocks.map(st => {
    const cycles = (st.cycles || []).map(c => {
      const open = c.status === "open";
      const cls = clsOf(c.realized_pnl + (open ? (c.unreal_pnl || 0) : 0));
      const pnlShow = open
        ? `浮盈 <span class="${clsOf(c.unreal_pnl)}">${(c.unreal_pnl >= 0 ? "+" : "") + fmt(c.unreal_pnl, 0)}</span>`
        : `<span class="${clsOf(c.realized_pnl)}">${(c.realized_pnl >= 0 ? "+" : "") + fmt(c.realized_pnl, 0)}</span> (${c.pnl_pct >= 0 ? "+" : ""}${c.pnl_pct}%)`;
      return `<div class="pnl-cycle">
        <span class="mono cell-dim">${esc(c.start)} → ${open ? '<span class="warn">在场</span>' : esc(c.end || "")}</span>
        <span class="cell-dim">${c.days}天</span>
        <span>${c.buy_qty}买/${c.sell_qty}卖</span>
        <span class="cell-dim">均买${fmt(open && c.cost_price != null ? c.cost_price : c.avg_buy, 3)}${c.avg_sell ? " / 均卖" + fmt(c.avg_sell, 3) : ""} 费${fmt(c.fees, 0)}</span>
        <span>${pnlShow}</span>
        ${open && c.open_qty ? `<span class="cell-dim">在场${c.open_qty}股</span>` : ""}
        ${c.irregular ? '<span class="badge" style="background:#5a3a2a;color:#ffb454" title="该周期含非策略/孤儿成交（pos_after 与逐笔不连续）">含非策略成交</span>' : ""}
      </div>`;
    }).join("");
    // 2026-10-24 owner：「自动盘根据逐步流水模仿手动盘给出每支股票的盈亏状态」
    //   ⇒ 列与「手动盘 · 逐股明细」对齐（已实现/浮动/合计/收益率/买入额/卖出额/费用/笔数/仍持有/区间），
    //   末尾保留自动盘特有的「周期明细」。数据全部来自 fill 流（不动 heartbeat）。
    const _f = v => v == null ? "—" : ((v >= 0 ? "+" : "") + fmt(v, 0));
    const tot = st.total_pnl != null ? st.total_pnl : (st.realized_pnl + (st.unreal_pnl || 0));
    // 2026-10-24 owner：「自动盘我没有看到每支股票的历史盈利状态」——
    //   根因是 #autoPnlBody 那段在 `overflow-x:hidden` 的主区里，13 列把最右边的「周期明细」**裁掉了**
    //   （不是没算，是看不见）。改成**点行展开**：主行只放汇总，历史（逐个周期）收在下方一行里。
    const _nCyc = (st.cycles || []).length;
    return `<tr class="auto-pnl-row" onclick="toggleAutoCycles(this)" style="cursor:pointer"
        title="点一下看这只票的**历史**（每次建仓→清仓的盈亏）">
      <td><span class="ac-arrow cell-dim">${_nCyc > 1 ? "▸" : "·"}</span>
        ${esc(st.name || st.code)} <span class="mono cell-dim">${esc(st.code)}</span>
        ${_nCyc > 1 ? `<span class="badge" style="font-size:9px">${_nCyc}段</span>` : ""}</td>
      <td class="num ${clsOf(st.realized_pnl)}">${_f(st.realized_pnl)}</td>
      <td class="num ${clsOf(st.unreal_pnl || 0)}">${st.unreal_pnl ? _f(st.unreal_pnl) : "—"}</td>
      <td class="num ${clsOf(tot)}"><b>${_f(tot)}</b></td>
      <td class="num">${st.pnl_pct == null ? "—" : (st.pnl_pct >= 0 ? "+" : "") + fmt(st.pnl_pct, 2) + "%"}</td>
      <td class="num cell-dim">${fmt(st.buy_amt, 0)}</td>
      <td class="num cell-dim">${fmt(st.sell_amt, 0)}</td>
      <td class="num cell-dim">${fmt(st.fees, 0)}</td>
      <td class="num">${st.trades_n || 0}</td>
      <td class="num">${st.open_qty ? fmt(st.open_qty, 0) : "—"}</td>
      <td class="num">${st.last_price == null ? "—" : fmt(st.last_price, 2)}
        ${st.cost_price == null ? "" : `<div class="cell-dim" style="font-size:10px">成本 ${fmt(st.cost_price, 3)}</div>`}</td>
      <td class="mono cell-dim" style="font-size:11px">${esc(st.first || "")} ~ ${esc(st.last || "")}</td>
    </tr>
    <tr class="auto-cyc-row" style="display:none">
      <td colspan="12" style="padding:2px 10px 8px 26px;background:rgba(139,148,158,.05)">
        <div class="cell-dim" style="font-size:10px;margin-bottom:2px">历史（建仓→清仓 / 天数 / 量 / 均价 / 盈亏）</div>
        ${cycles || '<div class="cell-dim">无周期</div>'}
      </td>
    </tr>`;
  }).join("");
  // 外层加水平滚动兜底：窄窗口下别再把右边的列裁掉
  body.innerHTML = `<div><table><thead><tr>
    <th>股票</th><th class="num">已实现</th><th class="num" title="未平仓部分按日线缓存最新收盘估">浮动</th>
    <th class="num">合计</th><th class="num" title="合计 ÷ 买入额">收益率</th>
    <th class="num">买入额</th><th class="num">卖出额</th><th class="num">费用</th>
    <th class="num">笔数</th><th class="num">仍持有</th>
    <th class="num" title="日线缓存最新收盘；小字＝券商口径持仓成本（fill 派生、不含手续费）">现价<br><span style="font-size:9px;opacity:.6">/成本</span></th>
    <th>区间</th>
  </tr></thead><tbody>${rows}</tbody></table></div>
  <div class="cell-dim" style="font-size:10px;margin-top:4px">点任意一行展开该票的**历史**（每次建仓→清仓一段）</div>`;
}

/* 展开/收起某只票的历史周期（数据本来就随 payload 下来，纯前端切换） */
function toggleAutoCycles(tr) {
  const next = tr && tr.nextElementSibling;
  if (!next || !next.classList.contains("auto-cyc-row")) return;
  const open = next.style.display !== "none";
  next.style.display = open ? "none" : "";
  const arw = tr.querySelector(".ac-arrow");
  if (arw) arw.textContent = open ? "▸" : "▾";
}

/* ---- 自动盘成交流水 · 每日盈亏（2026-10-10 需求2）：自动盘无交割单，靠事件总线反推 ---- */
const AUTO_FILLS_SHOW = 200;   // 流水表只显示最近 N 笔
let _autoFillsOpen = false;    // 逐笔流水默认折叠（owner 2026-10-17）；展开状态跨重渲染保留

function renderAutoLedger(d) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（echarts.graphic 不能裸用）
    _ensureEcharts().then(() => renderAutoLedger(d))
      .catch(e => console.error("[图表] 自动盘台账 echarts 加载失败：", e));
    return;
  }
  if (document.hidden) return;   // P1-10：隐藏期跳过 DOM（state.autoLedger 已由 renderAutoPnl 更新）
  const sumEl = document.getElementById("autoLedgerSummary");
  const bodyEl = document.getElementById("autoFillsBody");
  if (!sumEl && !bodyEl) return;
  const fills = (d && d.fills) || [];
  const daily = (d && d.daily) || [];
  // P1-3：fills 可能被后端截到尾 AUTO_FILLS_SHOW 条（fills_total = 全量条数）；汇总口径如实标注
  const fillsTotal = (d && d.fills_total != null) ? d.fills_total : fills.length;
  if (sumEl) {
    if (!fills.length && !daily.length) {
      sumEl.textContent = "无自动盘成交流水（t_io/bridge/events_*.jsonl 为空）";
    } else {
      const realSum = fills.reduce((a, f) => a + (f.side === "SELL" ? (f.net || 0) : 0), 0);
      const buySum = fills.reduce((a, f) => a + (f.side === "BUY" ? (f.net || 0) : 0), 0);
      const _trunc = fillsTotal > fills.length ? `（示最近 ${fills.length} 笔）` : "";
      sumEl.innerHTML = `逐笔 ${fillsTotal} 笔${_trunc} · 买入净流出 <span class="down mono">${fmt(buySum, 0)}</span> · `
        + `卖出净流入 <span class="up mono">+${fmt(realSum, 0)}</span> · 收盘快照 ${daily.length} 日`;
    }
  }
  // 2026-11-22 owner：掘金式绩效指标网格（数据源=equity_daily 官方净值序列，rf=2%）
  const perfEl = document.getElementById("autoPerfGrid");
  // 2026-11-22 owner：指标卡点击看详解——PERF_DOC 字典 + 弹窗
  const PERF_DOC = {
    equity_start: { t: "期初资产", f: "统计窗口第一天开盘前的账户净资产", r: "一切的起点。本窗口从 2026-10-14（OSC 策略上线日）起算，与掘金「建账 50 万」口径不同——所以和掘金的百分比对不上是正常现象，比的是同一段行情的相对表现。", g: v => `本窗口起点 ${fmt(v, 0)} 元。` },
    equity_end: { t: "期末资金", f: "最新收盘后的账户净资产 = 现金 + 持仓市值", r: "这是账户现在「值多少钱」。与掘金仿真后台分毫不差才算口径正确。", g: v => `当前 ${fmt(v, 0)} 元（掘金后台同值，口径已对齐 ✅）。` },
    cum_pnl: { t: "累计盈亏", f: "期末 − 期初 − 资金流调整", r: "策略真实赚/亏的钱，已剔除入金、出金、拒单解冻这类「资金搬家」。这是所有指标里最诚实的一个——曲线可以骗人，它不会。", g: v => v >= 0 ? `策略累计真赚 ${fmt(v, 0)} 元。` : `策略累计真亏 ${fmt(v, 0)} 元——这是仿真盘存在的意义：用假钱买真教训。` },
    fees_total: { t: "累计手续费", f: "全部成交的佣金 + 印花税 + 过户费合计", r: "高频/短周期策略的隐形杀手。如果累计利润 < 累计手续费，等于在给券商打工。做 T 类策略必须让「单笔预期利润」显著大于「双边费用」才有活路。", g: v => `已付出 ${fmt(v, 0)} 元。对照累计盈亏看：费用占毛利的比例越高，策略越「勤快但不赚钱」。` },
    cum_ret: { t: "累计收益率", f: "每日收益连乘 − 1（复利口径）", r: "窗口总账。注意复利与单利的差别：每天 −1% 连亏 20 天不是 −20%，而是 −18.2%（复利亏得慢）；同理复利赚得也慢。", g: (v, p) => v >= 0 ? `窗口复利 +${(v*100).toFixed(1)}%。` : `窗口复利 ${(v*100).toFixed(1)}%——同期沪深300 是 ${(p.cum_bench*100).toFixed(1)}%，差距就是策略的「超额」。` },
    cum_bench: { t: "基准收益率", f: "同期沪深300 指数涨跌幅", r: "回答一个问题：「这段时间闭眼买指数会怎样？」它是衡量策略的及格线——策略跑输指数，说明折腾不如不折腾。", g: v => `同期指数 ${(v*100).toFixed(1)}%。` },
    excess_ret: { t: "超额收益率", f: "累计收益率 − 基准收益率", r: "策略相对指数的净贡献。>0 说明策略比指数强；<0 说明不如买指数躺平。这是「值不值得继续开发这套策略」的第一判据。", g: v => v >= 0 ? `+${(v*100).toFixed(1)}%：跑赢指数。` : `${(v*100).toFixed(1)}%：跑输指数 ${Math.abs(v*100).toFixed(1)} 个点——当前阶段指数躺平比策略强。` },
    ann_ret: { t: "年化收益率", f: "(1+累计收益)^(244/天数) − 1", r: "把窗口表现折算成「保持这个节奏一年会怎样」。窗口只有几十天时年化会被极度放大（连亏 28 天年化 −93% 就是这么来的），只作节奏参考，不作预测。", g: v => `${(v*100).toFixed(1)}%。短窗口年化波动极大，别拿它外推明年。` },
    max_drawdown: { t: "最大回撤", f: "净值从任一历史高点到其后最低点的最大跌幅", r: "「最惨的时候账户缩水多少」。这是心理承受力指标，也是你定的放行标准硬闸：≤5%。当前 −26% 意味着最高点入场的人最多亏掉四分之一。", g: v => `当前 ${(v*100).toFixed(1)}%，放行标准要求 ≥ −5%——超标 5 倍，这是离实盘最远的指标之一。` },
    win_rate: { t: "胜率", f: "日收益为正的交易日占比", r: "胜率低 ≠ 烂策略（赔率可能很高），但「胜率低 + 盈亏比也低」就是双杀。当前 32% 胜率叠加 11:1 的到期亏损/pop 盈利倒挂，属于后者。", g: v => `当前 ${(v*100).toFixed(0)}% 的交易日赚钱。对照盈亏比看才有意义。` },
    volatility: { t: "年化波动率", f: "日收益标准差 × √244", r: "账户每天上下颠簸的程度。波动率本身不是坏事（高收益往往伴随高波动），关键看波动换来了什么——那就是夏普比率。", g: v => `当前 ${(v*100).toFixed(1)}%。沪深300 通常 15~20%，本账户波动约为指数 1.8 倍。` },
    alpha: { t: "Alpha（CAPM 年化）", f: "日收益对沪深300 回归后，剔除 β 部分的年化超额", r: "「剔除大盘影响后，策略自己的真本事」。>0 才有真 alpha；<0 说明连大盘都跑不赢。它和「超额收益率」的区别：超额是简单相减，Alpha 还剔除了 β 杠杆的影响（β>1 时大盘涨跌会被放大，Alpha 把这部分还回去）。", g: v => `当前 ${fmt(v, 2)}（年化 ${(v*100).toFixed(0)}%）：剔除大盘后策略自身仍在亏损，没有真 alpha。` },
    beta: { t: "Beta", f: "账户收益对沪深300 收益的回归斜率", r: "「大盘涨 1%，账户平均涨多少」。β=1 同幅波动；>1 进攻型（涨时更猛跌时更狠）；<1 防御型。做 T/短炒策略理想状态是 β 显著 <1 且 α>0——赚自己的钱，不看大盘脸色。", g: v => `当前 ${fmt(v, 2)} ≈ 1：账户波动与大盘几乎同步，策略没有体现出「独立于大盘」的特性。` },
    sharpe: { t: "夏普比率", f: "(日收益均值 − 无风险) ÷ 日收益标准差，年化", r: "「每承受一份波动，换来多少超额收益」。>1 合格、>2 优秀、<0 意味着波动换来的是亏损。你定的放行标准是 ≥1.5。", g: v => v >= 1 ? `当前 ${fmt(v, 2)}，合格线以上。` : `当前 ${fmt(v, 2)}：每颠簸一份就亏 7.45 份的钱——策略在「高效亏钱」，不是调参能救的级别，要改收益结构。` },
    sortino: { t: "索提诺比率", f: "同夏普，但波动率只计「下行波动」（亏损日的波动）", r: "夏普的公平版：上涨波动不是风险，只有下跌才是。索提诺比夏普低得越多，说明亏损日越「扎实」（不是被少数大涨日平均掉的）。", g: (v, p) => `当前 ${fmt(v, 2)}，比夏普（${fmt(p.sharpe, 2)}）更低——亏损是持续性的，不是靠偶尔大涨遮丑。` },
    calmar: { t: "卡玛比率", f: "年化收益率 ÷ |最大回撤|", r: "「每承受一份最惨亏损，换来多少年收益」。>1 才值得长期持有；<0 说明在回撤里越陷越深。这是趋势/CTA 策略最看重的指标。", g: v => `当前 ${fmt(v, 2)}：年化亏的钱是最大回撤的 ${Math.abs(v).toFixed(1)} 倍——投入产出完全倒挂。` },
    info_ratio: { t: "信息比率", f: "超额收益均值 ÷ 超额收益波动，年化", r: "「跑赢大盘的稳定性」。主动管理的核心指标：>0.5 合格、>1 优秀。它惩罚「偶尔蒙对」——只有稳定跑赢才算数。", g: v => `当前 ${fmt(v, 2)}：跑输大盘这件事倒是很「稳定」。` },
    treynor: { t: "特雷诺比率", f: "(年化收益 − 无风险) ÷ Beta", r: "「每承担一份系统性风险（β），换来多少收益」。和夏普的区别：夏普看总波动，特雷诺只看大盘联动的风险。适合评估组合中的一个子策略。", g: v => `当前 ${fmt(v, 2)}：承担大盘风险换来的是负回报。` },
    risk_free: { t: "无风险利率", f: "固定 2%", r: "参考锚点，≈ 十年期国债/货币基金水平。夏普/特雷诺的计算基准——收益至少要超过它，承担风险才有意义。", g: () => "固定口径，不随市场变。" },
    days: { t: "统计天数", f: "参与计算的有效净值日数", r: "样本量。28 天的指标只能看「方向」，不能看「结论」——统计上至少 60~120 天才有初步意义，放行标准要求的是滚动 8 周（≈40 天）起步。", g: v => `当前 ${v} 天：够看趋势，不够下结论。` },
  };
  window.showPerfDoc = function(key) {
    const p = (window._lastAutoPnl && window._lastAutoPnl.summary && window._lastAutoPnl.summary.perf) || null;
    const doc = PERF_DOC[key];
    if (!doc || !p) return;
    const overlay = document.createElement("div");
    overlay.className = "modal-mask";
    const val = p[key];
    const valTxt = (typeof val === "number")
      ? (Math.abs(val) < 10 && key !== "days" && key !== "fees_total" && !/equity|pnl/.test(key)
          ? (["cum_ret","cum_bench","excess_ret","ann_ret","max_drawdown","win_rate","volatility","risk_free"].includes(key)
              ? (val*100).toFixed(2) + "%" : val.toFixed(2))
          : fmt(val, 0) + (["equity_start","equity_end","cum_pnl","fees_total"].includes(key) ? " 元" : ""))
      : String(val);
    overlay.innerHTML = `<div class="modal" style="width:560px;max-height:82vh">
      <div class="modal-title"><span>${esc(doc.t)} <span class="cell-dim" style="font-size:12px">当前：${esc(valTxt)}</span></span>
        <button class="mini-btn" onclick="this.closest('.modal-mask').remove()">×</button></div>
      <div class="modal-body" style="font-size:13px;line-height:1.8">
        <div style="margin-bottom:10px"><b style="color:#8ad4ff">是什么</b><br>${esc(doc.f)}</div>
        <div style="margin-bottom:10px"><b style="color:#8ad4ff">怎么读</b><br>${esc(doc.r)}</div>
        <div><b style="color:#d29922">当前值解读</b><br>${esc(doc.g(val, p))}</div>
        <div class="cell-dim" style="margin-top:12px;font-size:11px">口径：equity_daily 官方净值序列（资金流调整后），无风险利率 2%，年化按 244 交易日。</div>
      </div>
    </div>`;
    document.body.appendChild(overlay);
    overlay.addEventListener("click", e => { if (e.target === overlay) overlay.remove(); });
  };
  if (perfEl) {
    const p = (d && d.summary && d.summary.perf) || null;
    if (!p) {
      perfEl.innerHTML = "";
    } else {
      const pc = v => (v == null ? "#8b949e" : pnlColor(v));
      const pctTxt = (v, digits = 2) => v == null ? "—" : (v * 100).toFixed(digits) + "%";
      const numTxt = (v, digits = 2) => v == null ? "—" : fmt(v, digits);
      const cell = (key, label, valHtml) =>
        `<div class="card" style="padding:8px 10px;margin:0;cursor:pointer" title="点击查看指标详解" onclick="showPerfDoc('${key}')">
           <div class="cell-dim" style="font-size:11px">${label}</div>
           <div class="mono" style="font-size:15px;margin-top:2px">${valHtml}</div>
         </div>`;
      const colored = (txt, v) => `<span style="color:${pc(v)}">${txt}</span>`;
      window._lastAutoPnl = d;   // 供 showPerfDoc 取当前 perf 数据
      perfEl.innerHTML = [
        cell("equity_start", "期初资产", numTxt(p.equity_start, 0) + " 元"),
        cell("equity_end", "期末资金", numTxt(p.equity_end, 0) + " 元"),
        cell("cum_pnl", "累计盈亏", colored(numTxt(p.cum_pnl, 0) + " 元", p.cum_pnl)),
        cell("fees_total", "累计手续费", numTxt(p.fees_total, 0) + " 元"),
        cell("cum_ret", "累计收益率", colored(pctTxt(p.cum_ret), p.cum_ret)),
        cell("cum_bench", "基准收益率", colored(pctTxt(p.cum_bench), p.cum_bench)),
        cell("excess_ret", "超额收益率", colored(pctTxt(p.excess_ret), p.excess_ret)),
        cell("ann_ret", "年化收益率", colored(pctTxt(p.ann_ret), p.ann_ret)),
        cell("max_drawdown", "最大回撤", colored(pctTxt(p.max_drawdown), p.max_drawdown)),
        cell("win_rate", "胜率", pctTxt(p.win_rate, 1)),
        cell("volatility", "年化波动率", pctTxt(p.volatility)),
        cell("alpha", "Alpha(年化)", colored(numTxt(p.alpha, 2), p.alpha)),
        cell("beta", "Beta", numTxt(p.beta, 2)),
        cell("sharpe", "夏普比率", colored(numTxt(p.sharpe, 2), p.sharpe)),
        cell("sortino", "索提诺比率", colored(numTxt(p.sortino, 2), p.sortino)),
        cell("calmar", "卡玛比率", colored(numTxt(p.calmar, 2), p.calmar)),
        cell("info_ratio", "信息比率", colored(numTxt(p.info_ratio, 2), p.info_ratio)),
        cell("treynor", "特雷诺比率", colored(numTxt(p.treynor, 2), p.treynor)),
        cell("risk_free", "无风险利率", pctTxt(p.risk_free, 1)),
        cell("days", "统计天数", String(p.days) + " 天"),
      ].join("");
    }
  }
  // 每日权益 / 累计已实现 / 现金 / 当日α（右轴）
  // 2026-11-22 口径修正：equity/cash/市值来自 equity_daily 官方口径（收盘后经资金事件处理），
  // α=相对沪深300 当日超额收益（equity_daily.alpha，小数→%）。
  if (!daily.length) {
    echClear("echAutoEquity");
  } else {
    const dates = daily.map(r => r.date.slice(5));
    const suspectIdx = daily.map((r, i) => (r.suspect ? i : -1)).filter(i => i >= 0);
    const flowIdx = daily.map((r, i) => (r.suspect_flow ? i : -1)).filter(i => i >= 0);
    const pct = v => v == null ? null : +(v * 100).toFixed(2);
    /* 2026-12-15 owner：「尽量让纵深显得波动更大些，现在的显示方式看不到明显的变化」。
       原因：权益、累计已实现（0~−15万）、现金 三线共用一根左轴（−20万~+60万）⇒
       权益只占上半张图 1/3 高度，50万→34万的大回撤被压得几乎水平。改为：
         · 轴 0 = **权益专用轴**，紧贴权益 min/max（±5% 留白）⇒ 波动铺满纵深；
         · 累计已实现 / 现金 移到隐藏副轴（轴 2，自带 scale），形状/图例/tooltip 不变；
         · 右轴仍是当日 α%（轴 1）。 */
    const _eqVals = daily.map(r => r.equity).filter(v => v != null && isFinite(v));
    let _eqAxisMin, _eqAxisMax;
    if (_eqVals.length) {
      const _lo = Math.min(..._eqVals), _hi = Math.max(..._eqVals);
      const _pad = Math.max((_hi - _lo) * 0.06, (_hi || 1) * 0.005);
      _eqAxisMin = Math.floor((_lo - _pad) / 1000) * 1000;
      _eqAxisMax = Math.ceil((_hi + _pad) / 1000) * 1000;
    }
    echRender("echAutoEquity", {
      ...ECH_BASE,
      grid: { ...ECH_BASE.grid, right: 52 },   // 右轴 α% 标签占位
      tooltip: { ...ECH_BASE.tooltip, trigger: "axis", formatter: p => {
        const i = p[0].dataIndex, r = daily[i];
        const line = (n, v, c) => v == null ? "" :
          `<br>${n}: <span style="color:${c}">${(v >= 0 ? "+" : "") + fmt(v, 0)}</span>`;
        const pctLine = (n, v) => v == null ? "" :
          `<br>${n}: <span style="color:${pnlColor(v)}">${(v >= 0 ? "+" : "") + (v * 100).toFixed(2)}%</span>`;
        return `${r.date}` + line("权益", r.equity, "#8ad4ff")
          + line("现金", r.cash, "#8b949e") + line("市值", r.market_value, "#8b949e")
          + line("当日盈亏", r.day_pnl, pnlColor(r.day_pnl))
          + pctLine("当日收益率", r.account_ret)
          + pctLine("当日α(对沪深300)", r.alpha)
          + line("累计已实现", r.realized_cum, pnlColor(r.realized_cum))
          + (r.hb_diff ? `<br><span style="color:#d29922">⤴ 资金事件：冻结态快照与官方口径差 ${fmt(r.hb_diff, 0)}（收盘后拒单解冻/资金调整，已按官方口径修正）</span>` : "")
          + (r.suspect ? '<br><span style="color:#ffb454">⚠ 当日权益跳变 &gt;15%：疑似入金/出金/资金重置（非策略盈亏）</span>' : "");
      } },
      legend: { data: ["权益", "累计已实现", "现金", "当日α(右轴%)"], textStyle: { color: "#8b949e", fontSize: 11 }, top: 0 },
      xAxis: { ...ECH_BASE.xAxis, type: "category", data: dates },
      yAxis: [ { ...ECH_BASE.yAxis, min: _eqAxisMin, max: _eqAxisMax,
                 axisLabel: { ...ECH_BASE.yAxis.axisLabel, color: "#8ad4ff" } },
               { ...ECH_BASE.yAxis, splitLine: { show: false },
                 axisLabel: { color: "#d29922", formatter: "{value}%" } },
               { ...ECH_BASE.yAxis, show: false, scale: true } ],
      series: [
        { name: "权益", type: "line", smooth: true, symbolSize: 5, data: daily.map(r => r.equity),
          lineStyle: { color: "#8ad4ff", width: 2 }, itemStyle: { color: "#8ad4ff" },
          areaStyle: { opacity: 1, color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "rgba(138,212,255,.30)" },
            { offset: 1, color: "rgba(138,212,255,.02)" },
          ]) },
          markPoint: suspectIdx.length ? { symbol: "pin", symbolSize: 34,
            itemStyle: { color: "#ffb454" }, label: { formatter: "⚠", color: "#111" },
            data: suspectIdx.map(i => ({ coord: [dates[i], daily[i].equity], name: "资金流动" })) } : undefined,
          markLine: flowIdx.length ? { symbol: "none", label: { formatter: "资金事件", color: "#d29922", fontSize: 10 },
            lineStyle: { color: "#d29922", type: "dotted" },
            data: flowIdx.map(i => ({ xAxis: dates[i] })) } : undefined },
        { name: "累计已实现", type: "line", smooth: true, symbolSize: 5, yAxisIndex: 2,
          data: daily.map(r => r.realized_cum), lineStyle: { color: "#3fb950" }, itemStyle: { color: "#3fb950" } },
        { name: "现金", type: "line", smooth: true, symbolSize: 0, showSymbol: false, yAxisIndex: 2,
          data: daily.map(r => r.cash), lineStyle: { color: "#8b949e", type: "dashed", width: 1 },
          itemStyle: { color: "#8b949e" } },
        { name: "当日α(右轴%)", type: "bar", yAxisIndex: 1, barMaxWidth: 10,
          data: daily.map(r => pct(r.alpha)),
          itemStyle: { color: p => (p.value >= 0 ? "#b5803a" : "#4a6a8a"), opacity: 0.55 } },
      ],
    });
  }
  if (!bodyEl) return;
  if (!fills.length) { bodyEl.innerHTML = '<div class="empty">无成交流水</div>'; return; }
  const shown = fills.slice(0, AUTO_FILLS_SHOW);
  const rows = shown.map(f => {
    const buy = f.side === "BUY";
    return `<tr>
      <td class="mono cell-dim">${esc(f.date)} ${esc(f.time || "")}</td>
      <td>${esc(f.name || f.code)} <span class="mono cell-dim">${esc(f.code)}</span></td>
      <td><span class="badge" style="background:${buy ? "#2a4a5a" : "#3a2a2a"};color:${buy ? "#8ad4ff" : "#ffb454"}">${buy ? "买入" : "卖出"}</span></td>
      <td class="num">${fmt(f.qty, 0)}</td>
      <td class="num">${fmt(f.price, 3)}</td>
      <td class="num">${fmt(f.amount, 0)}</td>
      <td class="num ${clsOf(f.net)}">${(f.net >= 0 ? "+" : "") + fmt(f.net, 0)}</td>
      <td class="num cell-dim">${fmt(f.pos_after, 0)}</td>
    </tr>`;
  }).join("");
  // 2026-10-17 owner：逐笔流水**默认折叠**（表格本体很长，日常看的是上面的每日盈亏与汇总）。
  // 用原生 <details>：不引入新样式/脚本；`_autoFillsOpen` 记住展开状态，
  // 否则每次数据刷新重渲染都会把它重新收起。
  bodyEl.innerHTML = `<details${_autoFillsOpen ? " open" : ""} ontoggle="_autoFillsOpen=this.open">`
    + `<summary class="card-title" style="cursor:pointer;user-select:none">`
    + `逐笔流水（近 ${shown.length}/${fills.length} 笔，倒序）`
    + `<span class="cell-dim" style="font-weight:normal;font-size:11px;margin-left:8px">`
    + `点击展开 / 收起 · 净发生金额＝成交金额∓手续费；余额＝该笔成交后持仓</span></summary>`
    + `<table style="margin-top:6px"><thead><tr><th>时间</th><th>股票</th><th>方向</th><th class="num">数量</th><th class="num">均价</th>`
    + `<th class="num">成交金额</th><th class="num">净发生金额</th><th class="num">余额</th></tr></thead><tbody>${rows}</tbody></table></details>`;
}

/* ---- 自动盘买入人工确认闸（2026-08-30 建仓/加仓/底仓回补人工把关） ---- */
let _shownReqs = {};   // {code: request_id} 已弹出未处理的请求（防重复弹窗）
const BUY_CONFIRM_KIND = { build: "建仓", add: "加仓", topup: "底仓回补" };

function renderBuyConfirmBadge(n) {
  const el = document.getElementById("buyConfirmBadge");
  if (!el) return;
  if (n > 0) { el.textContent = n; el.style.display = "inline-block"; }
  else el.style.display = "none";
}

function closeBuyConfirmModal() {
  const m = document.getElementById("buyConfirmModal");
  if (m) m.style.display = "none";
}

async function respondBuyConfirm(code, requestId, decision) {
  try {
    const r = await apiCall("respond_buy_confirm", code, requestId, decision);
    if (!r || !r.ok) { statusEl("确认回复失败: " + ((r && r.error) || ""), "err"); return; }
    delete _shownReqs[code];
    const item = document.querySelector(`.buy-confirm-item[data-code="${code}"]`);
    if (item) item.remove();
    const modal = document.getElementById("buyConfirmModal");
    const list = document.getElementById("buyConfirmList");
    if (list && !list.querySelectorAll(".buy-confirm-item").length) closeBuyConfirmModal();
    pollBuyConfirm();
  } catch (e) { statusEl("确认回复失败: " + e.message, "err"); }
}

/* `pre`（2026-10-28）：poll_live_bundle 已带回挂起请求时直接用它，省一次桥往返。 */
async function pollBuyConfirm(pre) {
  try {
    const d = pre || await apiCall("load_buy_confirm_pending");
    const pending = (d && d.pending) || [];
    const answered = (d && d.answered) || {};
    const modal = document.getElementById("buyConfirmModal");
    const list = document.getElementById("buyConfirmList");
    let changed = false;
    for (const req of pending) {
      const code = req.code;
      if (answered[code] === req.request_id) { delete _shownReqs[code]; continue; }
      if (_shownReqs[code] === req.request_id) continue;
      _shownReqs[code] = req.request_id;
      changed = true;
      if (!list) break;
      const kind = BUY_CONFIRM_KIND[req.kind] || req.action || "买入";
      const reasons = (req.reasons || []).map(esc).join("<br>")
        || '<span class="cell-dim">无理由</span>';
      const item = document.createElement("div");
      item.className = "buy-confirm-item";
      item.dataset.code = code;
      item.dataset.requestId = req.request_id;
      item.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
          <span class="badge" style="background:#ffb454;color:#111">${esc(kind)}</span>
          <b>${esc(req.name || code)}</b> <span class="mono cell-dim">${esc(code)}</span>
        </div>
        <div class="cell-dim" style="font-size:12px;margin-bottom:6px">
          预计买入 <b>${fmt(req.qty, 0)}</b> 股 @ <b>${req.price != null ? fmt(req.price, 3) : "—"}</b>
          ${req.pos_qty > 0 ? ` · 现持仓 <b>${fmt(req.pos_qty, 0)}</b>` : ""}
        </div>
        <div class="cell-dim" style="font-size:11px;margin-bottom:10px">${reasons}</div>
        <div style="display:flex;gap:8px">
          <button class="mini-btn primary" style="flex:1" data-confirm="confirm">✅ 确认买入</button>
          <button class="mini-btn danger" style="flex:1" data-confirm="reject">❌ 拒绝</button>
        </div>`;
      list.appendChild(item);
    }
    const remaining = pending.filter(
      r => answered[r.code] !== r.request_id && _shownReqs[r.code] === r.request_id).length;
    renderBuyConfirmBadge(remaining);
    if (changed && modal && list && list.querySelectorAll(".buy-confirm-item").length) {
      modal.style.display = "flex";
    }
  } catch (e) { /* pywebview 未就绪时忽略 */ }
}

function initBuyConfirmEvents() {
  const modal = document.getElementById("buyConfirmModal");
  if (!modal) return;
  modal.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-confirm]");
    if (!btn) return;
    const item = btn.closest(".buy-confirm-item");
    if (!item) return;
    await respondBuyConfirm(item.dataset.code, item.dataset.requestId, btn.dataset.confirm);
  });
}

/* ---- 每日选股记录（2026-10-17）：盘前候选 → 10:00 三关漏斗 → 选中 + 逐只原因 ----
   owner：要能回答「每天早上候选了多少、最后选了哪些、原因是什么」，且能选日期回看。
   数据源见 gui.Api.load_osc_day：优先 decision_{date}.json（新落盘），
   否则从 backtrace/fills/策略日志读时还原（缺的字段如实显示「未记录」，绝不显示成 0）。 */
let _oscDayCache = {};        // date -> payload（同一天不重复取）
let _oscDayCur = null;        // 当前渲染的 payload（筛选时复用，不重新请求）

const OSC_REASON_CN = {
  "ok": "三关全过",
  "not_weak(prev_close>=ma20)": "非超跌(昨收≥MA20)",
  "gap_not_held(low<prev_close)": "①破昨收",
  "not_above_prev_close": "②未站上昨收",
  "not_above_vwap": "③未站上VWAP",
  "bar_missing": "10:00棒缺失",
  "prev_close_missing": "昨收缺失",
  "board_filtered": "板块过滤",
};
const OSC_STATUS_CN = { picked: "✓ 选中", spare: "候补", failed: "未过" };

function oscReasonCn(r) { return OSC_REASON_CN[r] || r || "—"; }

async function loadOscDay(force) {
  const _di = document.getElementById("oscDayDate");
  const date = (_di && _di.value) || state.date;      // 面板日期优先，回退全局选中日（同 #pbScanDate）
  const el = document.getElementById("oscDayBody");
  if (!date) { if (el) el.innerHTML = '<div class="empty">未选定日期</div>'; return; }
  if (!force && _oscDayCache[date]) { renderOscDay(_oscDayCache[date]); return; }
  if (el) el.innerHTML = '<div class="empty">读取中…</div>';
  try {
    const d = await apiCall("load_osc_day", date);
    _oscDayCache[date] = d;
    renderOscDay(d);
  } catch (e) {
    if (el) el.innerHTML = `<div class="empty">读取失败: ${esc(e.message)}</div>`;
  }
}

function _oscVal(v) { return (v === null || v === undefined) ? '<span class="cell-dim">未记录</span>' : v; }

function _oscStockRows(rows, buys) {
  if (!rows || !rows.length) return '<tr><td colspan="7" class="cell-dim">无</td></tr>';
  buys = buys || {};
  return rows.map(s => {
    // 10:00 决策 ≠ 成交：可能被拒/资金不足/顺移。买侧结果取自 fills.buys。
    const b = buys[s.code];
    const deal = b
      ? (b.filled_qty ? `成交 ${b.filled_qty}股` : `${esc(b.status || "?")}${b.defer_reason ? "·" + esc(b.defer_reason) : ""}`)
      : "—";
    return `<tr style="cursor:pointer" ondblclick="openStockChart('${esc(s.code)}','${esc(s.name || s.code)}')" title="双击看K线">
    <td>${esc(s.name || s.code)} <span class="mono cell-dim">${esc(s.code)}</span></td>
    <td class="cell-dim">${esc(s.board || "—")}</td>
    <td class="num">${s.gap != null ? pctHtml(s.gap * 100, "10:00 缺口") : "—"}</td>
    <td class="num">${s.rank != null ? s.rank : "—"}</td>
    <td>${esc(OSC_STATUS_CN[s.status] || s.status || "—")}</td>
    <td class="cell-dim">${esc(oscReasonCn(s.reason))}</td>
    <td class="cell-dim">${deal}</td>
  </tr>`; }).join("");
}

function filterOscStocks() {
  const body = document.getElementById("oscStocksBody");
  if (!body || !_oscDayCur) return;
  const kw = ((document.getElementById("oscStockFilter") || {}).value || "").trim().toLowerCase();
  const rc = ((document.getElementById("oscReasonFilter") || {}).value || "");
  let rows = _oscDayCur.stocks || [];
  if (kw) rows = rows.filter(s => (s.code || "").includes(kw)
    || (s.name || "").includes(kw) || (s.board || "").includes(kw));
  if (rc) rows = rows.filter(s => (s.reason || "") === rc);
  body.innerHTML = _oscStockRows(rows, _oscDayCur.buys);
  const cnt = document.getElementById("oscStockCount");
  if (cnt) cnt.textContent = `${rows.length}/${(_oscDayCur.stocks || []).length} 只`;
}

function renderOscDay(d) {
  const el = document.getElementById("oscDayBody");
  if (!el) return;
  _oscDayCur = d || {};
  if (!d || !d.available) {
    const miss = (d && d.missing && d.missing.length) ? `（缺：${esc(d.missing.join("、"))}）` : "";
    el.innerHTML = `<div class="empty">${esc((d && d.date) || "")} 无选股记录${miss}</div>`;
    return;
  }
  const pm = d.premarket || {};
  const fn = d.funnel || {};
  const src = d.source === "recorded"
    ? '<span class="badge" style="background:#1f6f3f;color:#fff" title="当日 10:00 落盘的结构化记录">已记录</span>'
    : '<span class="badge" style="background:#7a5c1f;color:#fff" title="当日未落盘，由审计/成交/策略日志还原；缺失项显示「未记录」">还原</span>';
  const reasonOpts = ["", ...Object.keys(d.reason_counts || {})]
    .map(k => `<option value="${esc(k)}">${k ? esc(oscReasonCn(k)) : "全部原因"}</option>`).join("");
  el.innerHTML = `
    <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px">
      <b>${esc(d.date || "")}</b> ${src}
      <span class="cell-dim">盘前候选 <b>${_oscVal(pm.candidates_n)}</b> 只</span>
      <span class="cell-dim">拿到10:00棒 <b>${_oscVal(fn.pool_n)}</b></span>
      <span class="cell-dim">三关全过 <b>${_oscVal(fn.all)}</b></span>
      <span class="cell-dim">最终选中 <b>${(d.picks || []).length}</b></span>
      ${pm.universe ? `<span class="cell-dim">宇宙: ${esc(pm.universe === "full_market" ? "全市场" : "猎手池")}</span>` : ""}
    </div>
    ${fn.pool_n != null ? `<div class="cell-dim" style="font-size:12px;margin-bottom:8px">
      漏斗（各关<b>独立</b>通过数，不是上一关的幸存者）：
      超跌 ${_oscVal(fn.weak)} · ①全程不破昨收 <b>${_oscVal(fn.g1)}</b>/${fn.pool_n}
      · ②站上昨收 <b>${_oscVal(fn.g2)}</b>/${fn.pool_n}
      · ③站上VWAP <b>${_oscVal(fn.g3)}</b>/${fn.pool_n}
      ${d.bars && d.bars.got != null ? ` · 10:00棒 ${d.bars.got}/${d.bars.want}` : ""}
    </div>` : ""}
    ${pm.board_dist && Object.keys(pm.board_dist).length ? `<div class="cell-dim" style="font-size:12px;margin-bottom:8px">板块分布：
      ${Object.entries(pm.board_dist).map(([b, n]) => `${esc(b)} ${n}只`).join(" / ")}</div>` : ""}
    ${d.partial && d.missing && d.missing.length ? `<div class="cell-dim" style="font-size:11px;margin-bottom:6px">
      ⚠ 该日缺：${esc(d.missing.join("、"))}（显示为「未记录」；这些数据从下一交易日起自动落盘）</div>` : ""}
    <div class="card-title" style="margin-top:6px">最终选中（gap 降序）· 成交列取自 fills</div>
    <table><thead><tr><th>股票</th><th>板块</th><th class="num">gap</th><th class="num">排名</th><th>状态</th><th>原因</th><th>成交</th></tr></thead>
      <tbody>${_oscStockRows(d.picks || [], d.buys)}</tbody></table>
    <div class="card-title" style="margin-top:14px;display:flex;gap:8px;align-items:center">
      全部候选
      <span id="oscStockCount" class="cell-dim" style="font-weight:normal"></span>
      <input type="text" id="oscStockFilter" class="mini-input" placeholder="筛选 代码/名称/板块"
             style="width:160px;margin-left:auto" oninput="filterOscStocks()">
      <select id="oscReasonFilter" class="mini-btn" style="font-size:11px" onchange="filterOscStocks()">${reasonOpts}</select>
    </div>
    <table><thead><tr><th>股票</th><th>板块</th><th class="num">gap</th><th class="num">排名</th><th>状态</th><th>原因</th><th>成交</th></tr></thead>
      <tbody id="oscStocksBody">${_oscStockRows(d.stocks || [], d.buys)}</tbody></table>
    ${(d.stocks || []).length && d.source !== "recorded"
      ? '<div class="cell-dim" style="font-size:11px;margin-top:4px">⚠ 还原模式下逐只明细不完整（只有当日策略日志记下的「最接近」若干只 + 已触发的 picks/spares），完整名单从下一交易日起自动记录。</div>' : ""}`;
  filterOscStocks();
}

async function refreshPBNow() {
  if (pbRefreshRunning) return;
  const _di = document.getElementById("pbScanDate");
  const date = (_di && _di.value) || state.date;      // 与 recomputePB 同口径
  if (!date) return;
  const btn = document.getElementById("pbRefreshBtn");
  pbRefreshRunning = true;
  if (btn) { btn.disabled = true; btn.textContent = "⏳ 刷新中"; }
  try {
    const pb = await apiCall("refresh_pb", date);
    // 叠加已轮询到的最新价/涨幅（同 app.js:397 的周期刷新口径）——
    // 不叠的话 `refresh_pb` 的返回会把「价/涨幅」列洗成空，与"刷新"的意图刚好相反。
    renderPB(applyQuotesToPB(pb || {}));
    statusEl(`已刷新建仓扫描（${date}｜刷新于 ${(pb && pb.refreshed_at) || "?"}）`, "ok");
  } catch (e) {
    statusEl(`刷新建仓扫描失败: ${e.message}`, "err");
  } finally {
    pbRefreshRunning = false;
    if (btn) { btn.disabled = false; btn.textContent = "🔄 刷新"; }
  }
}

// ---- 建仓扫描：按面板所选日期重放（日线口径，支持历史任意一天）----
let pbRecomputeRunning = false;
function _pbSyncScanDate() {   // 面板日期选择器跟随全局选中日
  const el = document.getElementById("pbScanDate");
  if (el && state.date && el.value !== state.date) el.value = state.date;
}
function _oscSyncDayDate() {   // 每日选股记录的面板日期，同款跟随全局选中日
  const el = document.getElementById("oscDayDate");
  if (el && state.date && el.value !== state.date) el.value = state.date;
}
async function recomputePB() {
  if (pbRecomputeRunning) return;
  const _di = document.getElementById("pbScanDate");
  const date = (_di && _di.value) || state.date;      // 面板内日期优先，回退全局选中日
  if (!date) return;
  const btns = document.querySelectorAll(".recompute-pb-btn");
  pbRecomputeRunning = true;
  btns.forEach(b => { b.disabled = true; b.textContent = "⏳ 重跑中..."; });
  statusEl(`重放 ${date} 建仓扫描（日线口径，约需1-2分钟）...`, "ok");
  try {
    // 面板选定日期 != 当前视图 → 先切到该日整日视图（各面板 + 10s 轮询口径一致）
    if (date !== state.date) {
      userPinnedDate = (date !== todayStr());
      const _sel = document.getElementById("dateSelect");
      if (_sel && Array.from(_sel.options).some(o => o.value === date)) _sel.value = date;
      try { await loadAndRender(date, false); } catch (e) { /* 无复盘数据也能扫 */ }
    }
    const r = await apiCall("recompute_pb", date);
    if (r && r.position_builder) {
      renderPB(r.position_builder);
      if (state.payload) {
        state.payload.position_builder = r.position_builder;
      }
      const cnt = r.position_builder.counts || {};
      const cntTxt = Object.keys(cnt).filter(k => cnt[k] > 0)
        .map(k => `${k}:${cnt[k]}`).join(" ");
      statusEl(r.error
        ? `⚠ 重放 ${date} 建仓扫描异常: ${r.error}（已返回现有结果）`
        : `重放完成（${date}｜${cntTxt || "无"}，刷新于 ${r.position_builder.refreshed_at || "?"}）`,
        r.error ? "err" : "ok");
    } else {
      statusEl("重跑失败: 无返回", "err");
    }
  } catch (e) {
    // 不谎报失败：超时只说明**前端**不再等，后端仍在算且会写 trace（同 pollBreakoutScan 的原则）。
    const _to = /超时/.test(e.message || "");
    statusEl(_to
      ? `重跑超时（${date}）：后端可能仍在计算，结果会写入 trace —— 稍后刷新即可看到`
      : "重跑失败: " + e.message, "err");
  }
  pbRecomputeRunning = false;
  btns.forEach(b => { b.disabled = false; b.textContent = "🔄 扫描该日"; });
}

/* ---- ⑧ 阶段看板 ---- */
function renderStageBoard(stages) {
  const el = document.getElementById("stageBoardBody");
  if (!stages || !stages.length) {
    el.innerHTML = '<div class="empty">无阶段看板数据</div>';
    return;
  }
  const zones = ["已验收", "观察中", "优化管线中", "待启动"];
  const grouped = zones.map(z => [z, stages.filter(s => s.zone === z)]);
  el.innerHTML = `<div class="stage-zones">` + grouped.map(([z, items]) => `
    <div class="zone-card zone-${z}">
      <div class="zone-title">${esc(z)} <span class="cell-dim">(${items.length})</span></div>
      ${items.map(it => `
        <div class="zone-item">
          <div class="zone-name">${esc(it.name)} <span class="zone-since">since ${esc(it.since || "")}</span></div>
          ${it.note ? `<div class="zone-note">${esc(it.note)}</div>` : ""}
        </div>`).join("")}
    </div>`).join("") + `</div>`;
}

/* ---- 个股技术分析弹窗 ---- */
let stockChartData = null;
let stockChartPeriod = "daily";
let stockChartInst = null;
let stockChartTimer = null;
let stockChartCode = null;
// 上一次 setOption 的 series 指纹（"名字|类型" 按序拼接）。用于判断能否走普通 merge
// 而不是 replaceMerge —— 后者每次销毁重建全部 series，见 renderStockChart 里的注释。
let _chartSeriesKeys = null;
// 2026-10-20：K 线弹窗打开期间**暂停后台重面板轮询**（auto/ob/beacon/live）。
// 根因：pywebview 的 evaluate_js 串行，load_auto_pnl 这类 3~5s 的大响应会把
// K 线首帧/实时尾堵在队列里；弹窗打开时背后的面板没人看，暂停最划算。
let chartModalOpen = false;
let stockChartName = "";
/* 价格突破提醒（2026-10-28 owner）：K线上画价位线，**每次**穿越都飞书推送 + GUI 响铃。
   链路：右键画线 → `save_price_alert` 落 `t_io/state/price_alerts.json`；
   main.py 的 10s watcher 盯价并推飞书；本页 10s 轮询 events 后 `playAlert("PRICE")`。
   `priceAlerts` 只装**当前这张图**那只票的线。 */
let priceAlerts = [];
let priceAlertsCode = null;
let _paSeenEvents = null;      // 已响过的事件 id；null = 首轮只登记不响（刷新页面别重放）
let _paMenuEl = null;          // 右键小菜单
// 用户手动缩放（滚轮/拖拽 slider）后记住视窗，否则 10s 自动刷新重建图表时会弹回默认窗口。
// 存 dataZoom 的百分比 {start, end}；null = 尚未手动缩放，用默认窗口。
let stockChartZoom = null;
// 后端 payload 的数据身份版本号；轮询时带上它，后端数据没变就只回 {"unchanged":true}，
// 省掉 300KB 过桥 + JSON 解析 + 重画（实测后者是每 10s 周期性卡顿的主因）。
let stockChartVersion = null;
// 最近一次**程序化**设进 dataZoom 的视窗：dataZoom 事件里用它区分「程序设置」与「用户缩放」。
let stockChartAppliedZoom = null;
// 2026-10-20：用户正在拖动/滚轮缩放时，实时尾（10 分 1s）不要重绘 ——
// setOption 会把滑杆弹回，表现为“切到 10 分钟线后缩放不工作”。
let stockChartInteractingUntil = 0;
// 2026-10-20：setOption 之后 ECharts 会补发一次 dataZoom 事件（百分比可能是默认 0/100）。
// 若把它当成"用户缩放"，就会把 stockChartZoom 覆盖成默认值 ⇒ 下一次重绘把用户缩放弹回。
// 每次程序化 setOption 后短暂忽略 dataZoom 事件（用户手势在 500ms 内不会开始）。
let stockChartZoomGuardUntil = 0;
// 2026-10-20 诊断：把缩放/重绘事件写进 t_io/logs/chart_zoom.log（失败静默）
function _chartLog(event, detail) {
  try { window.pywebview.api.report_chart_event(event, String(detail || "")); } catch (e) { /* 静默 */ }
}
/* MA 线配色（2026-12-06 owner：「K线图颜色要无限度逼近同花顺」）。
   取自同花顺截图逐像素取样（古井贡酒 000596 日线，均线图例 MA5~MA233）：
     MA5 白 #ffffff / MA13 黄 #ffd000 / MA21 品红 #ef39b2 / MA34 绿 #16c060 /
     MA55 蓝 #2b8ed6 / MA89 紫 #8f6fda / MA144 淡紫 #a8b4e6 / MA233 橙红 #ff5c3c
   全部实线 1px（同花顺没有虚线均线；靠颜色区分，不靠线型）。 */
const MA_COLORS = ["#ffffff", "#ffd000", "#ef39b2", "#16c060", "#2b8ed6", "#8f6fda", "#a8b4e6"];
/* 日MA5「走平上翘」状态色（2026-11-26 起有；2026-12-14 owner：「上翘色和13日均线颜色
   重复很难区分」——原金色 #f0b90b 与 MA13 黄 #ffd000 / 610 长线 #ffcc66 几乎同色，
   改亮青 #00e5ff：与白色MA5、黄MA13、品红MA21、绿MA34、蓝MA55 均可区分，并保留
   1.9px 加粗作第二重标识。**模块级常量**（多日分时图与多窗口日线标签共用，勿放函数内）。 */
const MA5_TURNUP_COLOR = "#00e5ff";
const MA5_TURNUP_BG = "rgba(0,229,255,.95)";
/* K 线显示的均线周期（2026-11-20 owner：「均线用斐波那契数列 5 13 21 34 55 …」）。
   顺序 = 后端 `_CHART_MA_PERIODS`（gui.py）与 `_to_series()["ma"]` 的数组顺序。
   233 = 「年线」（青色虚线，替代原 365）；610 = 长线（金色点线，需 ≥610 根日线才出数）。
   改这里要同步 gui.py 的常量（并 bump `core.chart_cache` 的 payload schema）。 */
// 2026-12-05 owner：「K线图要显示144日均线」⇒ 在 89 与 233 之间插入 144（第 7 条）。
const MA_PERIODS = [5, 13, 21, 34, 55, 89, 144, 233, 610];
const MA144_COLOR = "#a8b4e6";     // 144 日线：淡紫（同花顺图例取样）
const MA_LONG_COLOR = "#ffcc66";   // 610 长线（同花顺没有这一条，沿用金色区分）
// 2026-11-20：这条线的周期换成 233（斐波那契），常量名保留 MA365_COLOR 以免牵动其他引用。
// 2026-12-06：改成同花顺的橙红 #ff5c3c 实线（之前是青色虚线 2px）。
const MA365_COLOR = "#ff5c3c";

/* 量能基准窗口（2026-10-25 owner：「成交量部分画一条平均成交量，用来测主力行为」）。
   定 60 的依据见 doc/research/2026-10-25_成交量均线窗口实验.md —— 量比(当日/前N日均量)
   的横截面 IC 随 N 单调变负，60 已吃掉大部分；再长剩下的只是"长期高换手股跑输"这个慢变量。
   ⚠️ 单图和九宫格共用这一个值，改窗口在两处同时生效。 */
const VOL_MA_BASE = 60;

/* 默认可见根数。取值贴着后端黄金分割回看期（gui._FIB_LOOKBACK）——daily 120 与回看期
   相等，锚点必然落在默认视窗内；weekly/monthly 因 bar 更少而略小，万一锚点更早由下面的
   放宽分支兜底。核心目的：后端 800 根日线全画出来蜡烛只有 ~3px，形态根本看不清。 */
// 2026-12-05 owner：日线默认 **近 1 年**（250 根）。
//   · 历史：曾经是"全部"（约 800 根，蜡烛 ~3px 看不清）→ 2026-10-20 改 6 个月
//     （120 根）→ 本次 owner 再要一年；
//   · 250 ≥ 黄金分割回看期（`gui._FIB_LOOKBACK["daily"]=120`），锚点仍在默认视窗内；
//   · 想更长/更短仍可点「近3月 / 近6月 / 全部」。
//   · 九宫格多窗口（`_mw_frame`）不跟这条，仍按后端 120 根轻量帧（格子太小）。
// K 线弹窗的分钟档（2026-10-20 加 5 分）——**与后端 gui._MIN_PERIODS 同一份清单**，
// 加档位时两边都要动；漏改的症状是"某个 Tab 永远空白"。
const MIN_PERIODS = ["min5", "min10", "min30", "min60", "min120"];
const DEFAULT_BARS = { daily: 250, weekly: 104, monthly: 60,
                       min5: 160, min10: 160, min30: 160, min60: 160, min120: 160 };
// 快捷区间：按周期给不同标签；bars=null 表示全部。每个周期的默认项都在表内（高亮用）。
// 分钟档后端保留根数（2026-10-30 起 5/10 分加深，见 gui.MIN_BARS_CHART）：
//   5分 3200 根 ≈ 近3月（48 根/日）；10分 1600 根 ≈ 近3月（24 根/日）；
//   30分 320 根 ≈ 8根/日×40日；60分 320 根 ≈ 4根/日×80日。
const RANGE_PRESETS = {
  daily: [{ label: "近3月", bars: 60 }, { label: "近6月", bars: 120 },
          { label: "近1年", bars: 250 }, { label: "全部", bars: null }],
  weekly: [{ label: "近1年", bars: 52 }, { label: "近2年", bars: 104 }, { label: "全部", bars: null }],
  monthly: [{ label: "近1年", bars: 12 }, { label: "近3年", bars: 36 },
            { label: "近5年", bars: 60 }, { label: "全部", bars: null }],
  // 5分：后端保留 3200 根 ≈ 66 个交易日（48 根/日）
  min5: [{ label: "近2日", bars: 96 }, { label: "近4日", bars: 192 },
         { label: "近1周", bars: 240 }, { label: "近3月", bars: 3120 }, { label: "全部", bars: null }],
  // 10分：后端保留 1600 根 ≈ 66 个交易日（24 根/日）
  min10: [{ label: "近3日", bars: 72 }, { label: "近1周", bars: 120 },
          { label: "近2周", bars: 240 }, { label: "近3月", bars: 1560 }, { label: "全部", bars: null }],
  min30: [{ label: "近1周", bars: 40 }, { label: "近2周", bars: 80 },
          { label: "近1月", bars: 160 }, { label: "全部", bars: null }],
  min60: [{ label: "近1周", bars: 20 }, { label: "近2周", bars: 40 },
          { label: "近1月", bars: 80 }, { label: "全部", bars: null }],
  // 120分：后端保留 320 根（2 根/日 ⇒ 约 160 个交易日）
  min120: [{ label: "近1周", bars: 10 }, { label: "近2周", bars: 20 },
           { label: "近1月", bars: 40 }, { label: "近3月", bars: 120 }, { label: "全部", bars: null }],
};
// 各周期各自记住用户选的区间。**未设 = 用默认根数；null = 全部**（两者必须可区分，
// 否则选了「全部」会退回默认窗口）。跨会话保留，避免每次打开重选。
let stockChartRange = {};
try {
  const _savedRange = JSON.parse(localStorage.getItem("stockChartRange") || "null");
  if (_savedRange && typeof _savedRange === "object") {
    stockChartRange = _savedRange;
    // 默认根数见 DEFAULT_BARS 上方注释（2026-12-05 起日线 250 根）。显式选过区间的
    // 用户保持所选；显式选过「全部」的存的是 null，仍然照旧保留（null 与"未设"必须可区分）。
  }
} catch (e) { /* 坏数据忽略，用默认 */ }

// 根数 → dataZoom 起始百分比。bars 为 null(全部) 或 n<=bars 时整体可见(0)。
function barsToZStart(n, bars) {
  if (!bars || n <= bars) return 0;
  return (n - bars) / (n - 1) * 100;
}
// 该周期当前生效的根数：用户选过就用选的，否则用默认。
function activeBars(period) {
  const sel = stockChartRange[period];
  return sel === undefined ? DEFAULT_BARS[period] : sel;
}
function renderRangeButtons(period) {
  const host = document.getElementById("stockRangeGroup");
  if (!host) return;
  const cur = activeBars(period);
  const presets = RANGE_PRESETS[period] || RANGE_PRESETS.daily;
  host.innerHTML = presets.map(p =>
    `<button class="range-btn${(p.bars === cur || (p.bars === null && cur === null)) ? " active" : ""}"`
    + ` data-bars="${p.bars === null ? "all" : p.bars}" onclick="setChartRange('${period}',${p.bars === null ? "null" : p.bars})">${p.label}</button>`
  ).join("")
    // 2026-10-20 owner：「无法使用缩放放大/缩小」——滑杆两端手柄在"全部"视图下贴边不好抓，
    // 这里给一组**明确按钮**（＋放大 / －缩小 / ⟲重置），任何设备都能用。
    + `<button class="range-btn" onclick="zoomStockChart(0.7)" title="放大（显示更少根数）">＋</button>`
    + `<button class="range-btn" onclick="zoomStockChart(1.4)" title="缩小（显示更多根数）">－</button>`
    + `<button class="range-btn" onclick="resetStockChartZoom()" title="恢复默认窗口">⟲</button>`;
}

/* 以当前视窗中心为锚点缩放（factor<1 放大、>1 缩小），并记住供后续重绘沿用。 */
function zoomStockChart(factor) {
  const cur = stockChartZoom || { start: 0, end: 100 };
  const span = Math.max(0.5, Math.min(100, (cur.end - cur.start) * Number(factor || 1)));
  const center = (cur.start + cur.end) / 2;
  let start = center - span / 2, end = center + span / 2;
  if (start < 0) { end -= start; start = 0; }
  if (end > 100) { start -= (end - 100); end = 100; }
  start = Math.max(0, start);
  stockChartZoom = { start: start, end: end };
  _chartLog("zoom_btn", JSON.stringify({factor: factor, zoom: stockChartZoom}));
  renderStockChart();
}
function resetStockChartZoom() {
  stockChartZoom = null;
  _chartLog("zoom_reset", "");
  renderStockChart();
}
function setChartRange(period, bars) {
  stockChartRange[period] = bars;
  stockChartZoom = null;                    // 换了区间，旧的缩放作废
  _chartLog("set_range", JSON.stringify({period: period, bars: bars}));
  try { localStorage.setItem("stockChartRange", JSON.stringify(stockChartRange)); } catch (e) {}
  renderRangeButtons(period);
  renderStockChart();
}

// 是否要分钟线：**只看当前 Tab**。
// 2026-10-21：删掉「本票已加载过分时就在日/周/月 Tab 上继续要」那条（原 `pd.min30 ⇒ true`）。
// 它和"按需只抓当前档"的改造冲突：带着它，后端在月线 Tab 上收到 wantMin=true 却拿不到具体档位
// ⇒ **四档全抓**（min5 3200 根 + min10 1600 + min30/60），实测 12.5s，并发时越过 20s 投递上限
// ⇒ owner 截图「K线加载失败」那次失败的就是 `period=monthly` 的请求（chart_zoom.log 15:28:22）。
// 现在日线/周/月视图不传分钟（后端也会把它们剥掉），切到分钟 Tab 才按档抓一次。
function _wantMinutes() {
  return MIN_PERIODS.includes(stockChartPeriod);
}

async function loadStockChartNow(force) {
  if (!stockChartCode) return;
  try {
    // 2026-10-20：把当前周期一起传下去 ⇒ 分钟档按需只抓当前 Tab 的那一档
    _chartLog("load_req", JSON.stringify({code: stockChartCode, version: stockChartVersion,
      period: stockChartPeriod, wantMin: _wantMinutes(), force: !!force}));
    const d = await apiCall("load_stock_chart", stockChartCode,
                            force ? null : stockChartVersion,
                            _wantMinutes(), stockChartPeriod, !!force);
    _chartLog("load_resp", JSON.stringify({unchanged: !!(d && d.unchanged),
      available: !!(d && d.available), version: (d && d.version) || "",
      dailyN: (d && d.period_data && d.period_data.daily && (d.period_data.daily.dates || []).length) || 0}));
    if (d && d.unchanged) {
      // 数据没变：不重建图表，只刷新「10s实时更新」那行时间戳（renderStockSummary 只是拼串，很轻）
      if (stockChartData) renderStockSummary(stockChartData);
      return;
    }
    if (d && d.available) {
      stockChartData = d;
      stockChartVersion = d.version || null;
      renderStockSummary(d);
      const _tr0 = performance.now();
      if (Date.now() < stockChartInteractingUntil) {
        // 用户正在缩放/拖动：先更新数据，1.6s 后再重绘，别把滑杆弹回
        setTimeout(() => { if (stockChartCode) renderStockChart(false); }, 1600);
      } else {
        // 20s 整图轮询也只换数据：dataZoom 只在打开/切周期/点区间时设置
        renderStockChart(false);
      }
      const _tr = performance.now() - _tr0;
      // 2026-10-20：区分「后端慢」与「前端渲染慢」——>=500ms 单独记一行
      if (_tr >= 500) {
        _reportSlow("chart_render", _tr);
      }
      // 整图可能比实时尾旧（分钟源/缓存/版本握手三层闸）⇒ 立刻用实时尾覆盖当前周期
      startStockChartLive();
    } else if (d && d.error) {
      // 明确失败（代码不存在/退市/无数据）⇒ 把原因显示出来，别让弹窗永远停在「加载中...」
      if (stockChartInst) { try { stockChartInst.dispose(); } catch (e) { } stockChartInst = null; }
      const el = document.getElementById("stockChart");
      if (el) {
        el.innerHTML = `<div class="empty" style="color:#f85149;padding-top:120px">${esc(d.error)}</div>`;
      }
      const ss = document.getElementById("stockSummary");
      if (ss) ss.innerHTML = "";
      stopStockChartLive();
    }
  } catch (e) {
    // 2026-10-20：原来静默吞错 ⇒ 后端异常时弹窗永远停在「加载中...」，被误判为"慢"。
    const el = document.getElementById("stockChart");
    if (el) el.innerHTML = `<div class="empty" style="color:#f85149;padding-top:120px">K线加载失败：${esc((e && (e.message || e)) || "未知错误")}</div>`;
    _reportSlow("chart_error", 0);
  }
}

/* ---- 双击日 K 弹窗：当日 1 分钟分时 + 当天/昨天同分钟量能对比（2026-12-24 owner 改口径）----
   · 上窗：分时价格线 + 均价线（当日累计成交额 / 累计成交股数）+ 昨收虚线 + 当日日线均线（右轴涨跌幅%）
   · 下窗：累计较昨日同分钟成交额（红放量 / 绿缩量）+ 10 分钟均线
   取不到该日 1 分钟数据的日期由后端返回 error，这里如实显示。 */
let dayInst = null;

function closeDayIntraday() {
  const m = document.getElementById("dayModal");
  if (m) m.style.display = "none";
  if (dayInst) { try { dayInst.dispose(); } catch (e) { /* 忽略 */ } dayInst = null; }
}

/* 2026-12-24：**双击日 K 的某根 → 那天**的分时图（1 分钟线；当天 vs 昨天量能对比）。
   ⚠️ 三个坑，逐个绕开：
     ① 用 zrender 的 `dblclick` 不行 —— 它自己判"两次点击 300ms 内"，慢一点就吞掉；
     ② 挂在 `_firstInit` 块里不行 —— 那条路径只在实例刚建时走一次，前面任一步抛错就再也不绑；
     ③ 挂在 `#stockChart` 的 on* 上也不行 —— 容器是 echarts.init 的宿主，重开窗时属性会被覆盖。
   ⇒ 改成 **document 级 addEventListener + contains 判定**，模块加载时装一次，永不失效。
   监听器内部还要**再查一次** `stockChartCode`（关窗后会置空），避免误触发。 */
/* 鼠标在图上的像素坐标 → 日线序列下标 → 交易日。
   双击、悬停跟踪、工具栏按钮三处共用，口径只有这一份。 */
function _chartIdxFromEvent(ev) {
  const dbg = _chartIdxDebug(ev);
  return dbg.idx;
}

function _chartIdxDebug(ev) {
  const out = { idx: -1, v: null, x: null, y: null, n: 0, err: "", hover: _chartHoverDay };
  try {
    const el = document.getElementById("stockChart");
    if (!el || !stockChartInst || !ev) { out.err = "无实例/无事件"; return out; }
    const pd = (stockChartData && stockChartData.period_data || {}).daily || {};
    const dates = pd.dates || [];
    out.n = dates.length;
    if (!dates.length) { out.err = "日线无数据"; return out; }
    const r = el.getBoundingClientRect();
    out.x = Math.round(ev.clientX - r.left);
    out.y = Math.round(ev.clientY - r.top);
    // ⚠️ {xAxisIndex:0} 轴查找器只收**标量像素 x**；传 [x,y] 时 ECharts 内部
    // axis.toLocalCoord 对数组做减法得 NaN ⇒ 以前一直误诊成"pywebview 换算不出来"。
    let v = stockChartInst.convertFromPixel({ xAxisIndex: 0 }, out.x);
    if (Array.isArray(v)) v = v[0];
    out.v = v;
    if (typeof v === "number" && isFinite(v) && v >= -0.5 && v <= dates.length - 0.5) { out.idx = Math.round(v); return out; }
    if (typeof v === "string") {
      // ECharts 类目轴可能回下标字符串或带时间的日期串，统一按前 10 位对齐
      if (v !== "" && isFinite(Number(v))) {
        const n = Number(v);
        if (n >= -0.5 && n <= dates.length - 0.5) { out.idx = Math.round(n); return out; }
      } else {
        const d = v.slice(0, 10);
        out.idx = dates.findIndex(x => String(x).slice(0, 10) === d);
        if (out.idx >= 0) return out;
      }
    }
    out.err = "convertFromPixel 无有效值";
  } catch (e) {
    out.err = "异常: " + ((e && (e.message || e)) || "未知");
  }
  return out;
}

function _chartDayFromEvent(ev) {
  const pd = (stockChartData && stockChartData.period_data || {}).daily || {};
  const dates = pd.dates || [];
  // ① 先按本次事件坐标换算（最准确；避免 _chartHoverDay 陈旧导致双击开错日期）
  try {
    const idx = _chartIdxFromEvent(ev);
    if (idx >= 0 && idx < dates.length) {
      const d = String(dates[idx] || "").slice(0, 10);
      if (/^\d{4}-\d{2}-\d{2}$/.test(d)) return d;
    }
  } catch (e) { /* 回退到轴指针记录 */ }
  // ② 兜底：`updateAxisPointer` 记下的光标所在交易日（ECharts 自己算的，不碰像素）
  if (_chartHoverDay && dates.some(x => String(x).slice(0, 10) === _chartHoverDay)) {
    return _chartHoverDay;
  }
  return null;
}

/* 出问题时**在弹窗里显示**，不再静默吞掉（之前就是吞了才"完全没反应"查不出原因）。 */
function _dayModalError(msg) {
  try {
    const m = _ensureDayModal();
    m.style.display = "flex";
    const t = document.getElementById("dayModalTitle");
    if (t) t.textContent = "分时图 · 出错";
    const i = document.getElementById("dayModalInfo");
    if (i) i.innerHTML = `<span style="color:#f85149">${esc(msg)}</span>`;
  } catch (e) { /* 连弹窗都建不出来就只能忽略 */ }
}

/* 2026-10-26：**双击日 K 的某根 → 那天的分时图**（2026-12-24 改为 1 分钟分时）。
   ⚠️ 三条路都试过失败过，最后定成 document 级捕获监听（页面加载装一次）：
     · zrender 的 dblclick 自判 300ms，慢双击被吞；
     · `_firstInit` 块里绑 —— 只在实例刚建时走一次；
     · 容器 on* 属性 —— 重开窗被 echarts.init 覆盖。
   document 级不受上面任何一条影响。 */
(function _installChartDblClick() {
  if (window.__chartDblClickInstalled) return;
  window.__chartDblClickInstalled = true;
  /* 2026-12-06 owner：「老是会自动弹窗 5 分钟线」——双击监听是 document 级的，
     原来只要双击点落在 `#stockChart` 容器里就弹：**图例、dataZoom 滑块、左右坐标轴留白、
     空白处**全算命中，双击图例/滑块这类常规操作就会"自动"弹窗。
     现在收紧成「**双击必须落在某根日 K 上**」：
       ① 点必须在主图 grid 内（图例/滑块/轴留白 → 否）；
       ② 点的 y 必须落在那根 K 线的 [最低,最高] 像素带内（±6px 容差）；
     不满足就**静默**返回 —— 不再像以前那样弹错误框（错误框本身也是"自动弹窗"）。
     周期的提示同理：非日K 静默忽略，不再弹「只有日K能看日内」。 */
  document.addEventListener("dblclick", (ev) => {
    try {
      const el = document.getElementById("stockChart");
      if (!el || !stockChartCode) return;
      if (!(el === ev.target || el.contains(ev.target))) return;
      if (stockChartPeriod !== "daily") return;
      const r = el.getBoundingClientRect();
      const _dx = ev.clientX - r.left, _dy = ev.clientY - r.top;
      if (!_dblHitsCandle(_dx, _dy)) {
        _chartLog("day_dbl_miss", JSON.stringify({code: stockChartCode, x: Math.round(_dx), y: Math.round(_dy)}));
        return;
      }
      const day = _chartDayFromEvent(ev);
      if (!day) {
        _chartLog("day_dbl_noday", JSON.stringify({code: stockChartCode, x: Math.round(_dx), y: Math.round(_dy), hover: _chartHoverDay}));
        return;
      }
      _chartLog("day_dbl_open", JSON.stringify({code: stockChartCode, day: day}));
      openDayIntraday(stockChartCode, (stockChartData || {}).name, day);
    } catch (e) { /* 静默：双击只是辅助手势，出错不该再弹框打扰 */ }
  }, true);
})();

/* 双击点 (x, y) 是否落在某根日 K 上（见上面安装器的注释）。
   取不到 grid/坐标时不拦（fail-open，保持旧行为），避免 ECharts 版本差异把功能整死。 */
function _dblHitsCandle(x, y) {
  try {
    const inst = stockChartInst;
    if (!inst) return true;
    const pd = (stockChartData && stockChartData.period_data || {}).daily || {};
    const bars = pd.ohlc || [];
    const dates = pd.dates || [];
    if (!bars.length) return false;
    // ① 主图 grid 矩形（图例/滑块/轴留白都在外面）
    const cs = inst.getModel().getComponent("grid", 0).coordinateSystem;
    if (cs && typeof cs.getRect === "function") {
      const g = cs.getRect();
      if (x < g.x - 1 || x > g.x + g.width + 1 || y < g.y - 1 || y > g.y + g.height + 1) return false;
    }
    // ② 该列对应的 K 线纵向像素带
    // 2026-12-24：根因是 {xAxisIndex:0} 只收标量 x，旧代码传 [x,y] ⇒ 内部 NaN，
    // 12-06 收紧判定时对无效 v 直接 return false，把整条双击路径静默掐死了。
    // 现在按标量换算（类目 number/string 都收），并由 updateAxisPointer 记下的悬停日兜底。
    let idx = -1;
    try {
      // 轴查找器只收标量 x（传 [x,y] 会得到 NaN），见 _chartIdxDebug 注释
      let v = inst.convertFromPixel({ xAxisIndex: 0 }, x);
      if (Array.isArray(v)) v = v[0];
      if (typeof v === "number" && isFinite(v)) idx = Math.round(v);
      else if (typeof v === "string") {
        if (v !== "" && isFinite(Number(v))) idx = Math.round(Number(v));
        else {
          const d = v.slice(0, 10);
          idx = dates.findIndex(z => String(z).slice(0, 10) === d);
        }
      }
    } catch (e) { /* 回退到轴指针记录的悬停日 */ }
    if ((idx < 0 || idx >= bars.length) && _chartHoverDay) {
      idx = dates.findIndex(z => String(z).slice(0, 10) === _chartHoverDay);
    }
    if (idx < 0 || idx >= bars.length) return true;   // 换算失败：旧行为口径（fail-open）
    const bar = bars[idx];
    if (!bar || bar[2] == null || bar[3] == null) return false;
    let hi = inst.convertToPixel({ yAxisIndex: 0 }, bar[3]);
    let lo = inst.convertToPixel({ yAxisIndex: 0 }, bar[2]);
    if (Array.isArray(hi)) hi = hi[1];
    if (Array.isArray(lo)) lo = lo[1];
    if (!isFinite(hi) || !isFinite(lo)) return true;   // 换算失败：旧行为口径
    const top = Math.min(hi, lo), bot = Math.max(hi, lo);
    return y >= top - 6 && y <= bot + 6;
  } catch (e) {
    return true;
  }
}

/* 跟踪鼠标所在的交易日 —— 给工具栏「日内」按钮用（不依赖任何双击判定）。 */
let _chartHoverDay = null;
(function _installChartHoverTrack() {
  if (window.__chartHoverTracked) return;
  window.__chartHoverTracked = true;
  document.addEventListener("mousemove", (ev) => {
    const el = document.getElementById("stockChart");
    if (!el || !stockChartCode || !el.contains(ev.target)) return;
    // 直接按像素换算更新，避免再走 _chartDayFromEvent 的 hover 短路造成旧日期锁死
    try {
      const idx = _chartIdxFromEvent(ev);
      const pd = (stockChartData && stockChartData.period_data || {}).daily || {};
      const ds = pd.dates || [];
      if (idx >= 0 && idx < ds.length) {
        const d = String(ds[idx] || "").slice(0, 10);
        if (/^\d{4}-\d{2}-\d{2}$/.test(d)) _chartHoverDay = d;
      }
    } catch (e) { /* 忽略 */ }
  }, true);
})();

/* 弹窗 DOM 兜底：index.html 若还是旧版/* 弹窗 DOM 兜底：index.html 若还是旧版（WebView 缓存 / 没重启），这里直接建一份，
   避免"双击没反应"这种无声失败。 */
function _ensureDayModal() {
  let m = document.getElementById("dayModal");
  if (m) return m;
  m = document.createElement("div");
  m.id = "dayModal"; m.className = "modal-mask"; m.style.display = "none";
  m.innerHTML = `<div class="modal" style="width:1020px;max-width:94vw;height:660px;display:flex;flex-direction:column">
      <div class="modal-title"><span id="dayModalTitle">分时图</span>
        <div style="display:flex;gap:6px"><button class="mini-btn" onclick="closeDayIntraday()">×</button></div></div>
      <div id="dayModalInfo" class="cell-dim" style="font-size:11px;padding:2px 10px;line-height:1.6"></div>
      <div id="dayModalChart" style="flex:1;min-height:0;background:#1c1d21"></div>
    </div>`;
  document.body.appendChild(m);
  return m;
}

async function openDayIntraday(code, name, date) {
  const m = _ensureDayModal();
  if (!m) return;
  m.style.display = "flex";
  const title = document.getElementById("dayModalTitle");
  const info = document.getElementById("dayModalInfo");
  const box = document.getElementById("dayModalChart");
  if (title) title.textContent = `${name || code} · ${date} 分时`;
  if (info) info.textContent = "加载中…";
  if (box) box.innerHTML = "";
  if (dayInst) { try { dayInst.dispose(); } catch (e) { /* 忽略 */ } dayInst = null; }
  let d;
  try { d = await apiCall("load_day_intraday", code, date); }
  catch (e) { d = { error: String(e && e.message || e) }; }
  if (!d || !d.available) {
    if (info) info.innerHTML = `<span style="color:#f85149">${esc((d && d.error) || "取不到该日分时")}</span>`;
    return;
  }
  try { await _ensureEcharts(); }   // P2-5：按需加载
  catch (e) { if (info) info.innerHTML = '<span style="color:#f85149">ECharts 加载失败</span>'; return; }
  try {
    const times = Array.isArray(d.dates) ? d.dates : [];
    const prices = (Array.isArray(d.prices) ? d.prices : []).map(Number);
    const avgs = (Array.isArray(d.avg_prices) ? d.avg_prices : []).map(Number);
    const amts = (Array.isArray(d.amounts) ? d.amounts : []).map(Number);
    if (!times.length || prices.length !== times.length) {
      if (info) info.innerHTML = '<span style="color:#f85149">该日分时数据为空</span>';
      return;
    }
    const prevAmtMap = {};
    (Array.isArray(d.prev_dates) ? d.prev_dates : []).forEach((t, i) => {
      prevAmtMap[t] = Number((d.prev_amounts || [])[i]) || 0;
    });
    const prevClose = Number(d.prev_close) || 0;
    const pcts = prices.map(p => prevClose > 0 ? +((p / prevClose - 1) * 100).toFixed(2) : null);

    /* 2026-12-24 owner：「配合当天和昨天的量能变化」——口径同多日分时：
       累计较昨日(t) = Σ(今日该分钟成交额 − 昨日同分钟成交额)，零轴上红=累计放量、下绿=累计缩量；
       黄线 = 该累计差的 10 分钟均线。 */
    let cum = 0, sameT = 0, sameP = 0, matched = 0;
    const diff = times.map((t, i) => {
      if (prevAmtMap[t] == null) return null;
      const a = Number(amts[i]) || 0;
      const pa = prevAmtMap[t];
      cum += (a - pa) / 1e8;
      sameT += a / 1e8;
      sameP += pa / 1e8;
      matched++;
      return +cum.toFixed(3);
    });
    const hasBase = matched > 0;
    const diffMa = diff.map((v, i) => {
      if (v == null) return null;
      const w = diff.slice(Math.max(0, i - 9), i + 1).filter(x => x != null);
      return w.length >= 3 ? +(w.reduce((x, y) => x + y, 0) / w.length).toFixed(3) : null;
    });

    const open0 = prices[0], last = prices[prices.length - 1];
    const hiPx = Math.max(...prices), loPx = Math.min(...prices);
    const lastPct = pcts[pcts.length - 1];
    const totAmt = amts.reduce((a, x) => a + (isFinite(x) ? x : 0), 0) / 1e8;

    /* 2026-12-24 owner：「分时图中显示日线的均线」——用主图同周期（MA5/13/21/34/55/89/144/233/610）
       的**该日**日线均值画水平参考线，颜色与主图一致。离当日振幅太远（>1.5×振幅）的不画，
       否则一条年线会把分时压成一条直线；但信息栏仍把全部数值列出来。 */
    const maMap = d.ma || {};
    const _maPeriods = (typeof MA_PERIODS !== "undefined" && Array.isArray(MA_PERIODS))
      ? MA_PERIODS : [5, 13, 21, 34, 55, 89, 144, 233, 610];
    const maEntries = [];
    _maPeriods.forEach((n, idx) => {
      const raw = maMap[String(n)];
      const v = Number(raw);
      if (raw == null || !isFinite(v) || v <= 0) return;
      const color = n === 233 ? (typeof MA365_COLOR !== "undefined" ? MA365_COLOR : "#ff5c3c")
        : n === 610 ? (typeof MA_LONG_COLOR !== "undefined" ? MA_LONG_COLOR : "#ffcc66")
        : n === 144 ? (typeof MA144_COLOR !== "undefined" ? MA144_COLOR : "#a8b4e6")
        : (typeof MA_COLORS !== "undefined" && MA_COLORS[idx]) || "#e3b341";
      maEntries.push({ n, v, color });
    });
    const _amp = Math.max(hiPx - loPx, Math.abs(last) * 0.004);
    const _bandLo = loPx - 1.5 * _amp, _bandHi = hiPx + 1.5 * _amp;
    const maShown = maEntries.filter(e => e.v >= _bandLo && e.v <= _bandHi);
    const maHidden = maEntries.filter(e => !(e.v >= _bandLo && e.v <= _bandHi));
    const _posRound = ["insideEndTop", "insideStartTop", "insideEndBottom", "insideStartBottom"];
    const _labOrders = maShown.map(e => ({ key: "ma" + e.n, v: e.v }))
      .concat(prevClose > 0 ? [{ key: "prev", v: prevClose }] : [])
      .sort((a, b) => a.v - b.v);
    const _labPos = {};
    _labOrders.forEach((x, i) => { _labPos[x.key] = _posRound[i % 4]; });
    const _srcName = (s) => s === "tdx" ? "通达信1分"
      : s === "tushare" ? "tushare 1分" : "腾讯1分";
    const _sg = (v, dd = 2) => (v >= 0 ? "+" : "") + fmt(v, dd);
    const _cmpTxt = hasBase
      ? `同期较昨日 <b class="${clsOf(sameT - sameP)}">${_sg(sameT - sameP)} 亿`
        + (sameP > 0 ? `（${_sg((sameT / sameP - 1) * 100, 1)}%）` : "") + `</b>`
        + ` <span class="cell-dim">（今日同期 ${fmt(sameT, 2)} 亿 / 昨日同期 ${fmt(sameP, 2)} 亿，${matched} 分钟可比）</span>`
      : ` <span class="cell-dim">（无昨日同分钟基准，量能窗改画今日分钟成交额）</span>`;
    if (info) {
      info.innerHTML = `开 ${fmt(open0, 3)} · 高 ${fmt(hiPx, 3)} · 低 ${fmt(loPx, 3)}`
        + ` · 收 <b>${fmt(last, 3)}</b>`
        + (lastPct != null ? ` <span class="${clsOf(lastPct)}">${_sg(lastPct)}%</span>` : "")
        + `　昨收 <b>${fmt(prevClose, 3)}</b>`
        + `　成交额 <b>${fmt(totAmt, 2)} 亿</b>`
        + `　${_cmpTxt}`
        + (maEntries.length
            ? `　日线均线（该日）：`
              + maEntries.map(e => `<span style="color:${e.color}">MA${e.n} <b>${fmt(e.v, 3)}</b></span>`).join("　")
              + (maHidden.length ? ` <span style="color:#6e7681">（MA${maHidden.map(e => e.n).join("/MA")} 离当日振幅太远，未画线）</span>` : "")
            : "")
        + `　<span style="color:#6e7681">数据源：${_srcName(d.source)}`
        + (hasBase ? ` / 昨日:${_srcName(d.prev_source)}` : "") + `</span>`;
    }

    const allPx = prices.concat(avgs, prevClose > 0 ? [prevClose] : [], maShown.map(e => e.v))
      .filter(v => isFinite(v) && v > 0);
    let yMin = Math.min(...allPx), yMax = Math.max(...allPx);
    const pad = Math.max((yMax - yMin) * 0.08, (prevClose || yMax) * 0.003, 0.01);
    yMin = +(yMin - pad).toFixed(3);
    yMax = +(yMax + pad).toFixed(3);
    const pctOf = (v) => prevClose > 0 ? +((v / prevClose - 1) * 100).toFixed(2) : 0;
    const pctMin = prevClose > 0 ? pctOf(yMin) : undefined;
    const pctMax = prevClose > 0 ? pctOf(yMax) : undefined;

    const diffAbs = diff.filter(v => v != null).map(v => Math.abs(v));
    const vMax = Math.max(0.1, ...(diffAbs.length ? diffAbs : [0]) );
    const vLim = Math.ceil(vMax * 1.1 * 10) / 10;
    const maxMinAmt = Math.max(0.01, ...amts.map(a => (isFinite(a) ? a : 0) / 1e8));

    const lblTimes = new Set(["09:30", "10:30", "11:30", "13:00", "14:00", "15:00"]);
    if (!times.includes("13:00") && times.includes("13:01")) lblTimes.add("13:01");
    const _tickEvery = (idx) => idx === 0 || idx === times.length - 1 || lblTimes.has(times[idx]);

    let volSeries = [];
    if (hasBase) {
      const pos = diff.map(v => (v == null || v < 0 ? 0 : v));
      const neg = diff.map(v => (v == null || v > 0 ? 0 : v));
      volSeries = [
        { name: "累计放量", type: "line", xAxisIndex: 1, yAxisIndex: 2, data: pos,
          symbol: "none", showSymbol: false, connectNulls: false, z: 3,
          lineStyle: { width: 0.8, color: "rgba(248,81,73,.65)" },
          areaStyle: { color: "rgba(248,81,73,.45)", origin: 0 } },
        { name: "累计缩量", type: "line", xAxisIndex: 1, yAxisIndex: 2, data: neg,
          symbol: "none", showSymbol: false, connectNulls: false, z: 3,
          lineStyle: { width: 0.8, color: "rgba(46,160,67,.65)" },
          areaStyle: { color: "rgba(46,160,67,.45)", origin: 0 },
          markLine: { silent: true, symbol: "none",
            lineStyle: { color: "rgba(230,237,243,.45)", type: "dashed", width: 1 },
            label: { show: false }, data: [{ yAxis: 0 }] } },
        { name: "累计均线", type: "line", xAxisIndex: 1, yAxisIndex: 2, data: diffMa,
          symbol: "none", showSymbol: false, connectNulls: false, z: 4,
          lineStyle: { width: 1.1, color: "#f0b90b" } },
      ];
    } else {
      volSeries = [
        { name: "分钟成交额", type: "bar", xAxisIndex: 1, yAxisIndex: 2,
          data: amts.map(a => +((Number(a) || 0) / 1e8).toFixed(3)),
          barMaxWidth: 5, itemStyle: { color: "#f0b90b" } },
      ];
    }

    const volAxis = hasBase
      ? { type: "value", gridIndex: 1, position: "right", min: -vLim, max: vLim, splitNumber: 2,
          name: "累计较昨日(亿)", nameTextStyle: { color: "#8b949e", fontSize: 9 },
          axisLabel: { color: "#b4b6b8", fontSize: 9,
            formatter: v => (v > 0 ? "+" : "") + Number(v).toFixed(2) },
          splitLine: { lineStyle: { color: "rgba(139,148,158,.12)" } } }
      : { type: "value", gridIndex: 1, position: "right", min: 0,
          max: +(maxMinAmt * 1.15).toFixed(2),
          name: "分钟成交额(亿)", nameTextStyle: { color: "#8b949e", fontSize: 9 },
          axisLabel: { color: "#b4b6b8", fontSize: 9 },
          splitLine: { lineStyle: { color: "rgba(139,148,158,.12)" } } };

    dayInst = echarts.init(box);
    dayInst.setOption({
      backgroundColor: "#1c1d21", animation: false,
      legend: { top: 4, left: 8, data: ["分时", "均价"],
        textStyle: { color: "#b4b6b8", fontSize: 10 } },
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      tooltip: {
        trigger: "axis", axisPointer: { type: "cross" },
        backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
        borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 11 },
        formatter: (ps) => {
          if (!ps || !ps.length) return "";
          const i = ps[0].dataIndex;
          const t = times[i];
          const dv = diff[i];
          const pa = prevAmtMap[t];
          const pc = pcts[i];
          return `<b>${esc(d.date)} ${t}</b>`
            + `<br>价格 <b>${fmt(prices[i], 3)}</b>`
            + (pc != null ? ` · <b style="color:${pc >= 0 ? "#f85149" : "#2ea043"}">`
                + `${pc >= 0 ? "+" : ""}${pc.toFixed(2)}%</b>` : "")
            + `<br>均价 <b style="color:#f0b90b">${fmt(avgs[i], 3)}</b>`
            + `<br>该分钟成交额 <b>${fmt((amts[i] || 0) / 1e8, 3)} 亿</b>`
            + (pa != null ? `<br>昨日同分钟 <b>${fmt(pa / 1e8, 3)} 亿</b>` : " <span style='color:#8b949e'>（昨日该分钟无数据）</span>")
            + (dv == null ? "" : `<br>累计较昨日 <b style="color:${dv >= 0 ? "#f85149" : "#2ea043"}">`
                + `${dv >= 0 ? "+" : ""}${dv.toFixed(2)} 亿（${dv >= 0 ? "累计放量" : "累计缩量"}）</b>`);
        },
      },
      grid: [
        { left: 58, right: 62, top: 30, height: "51%" },
        { left: 58, right: 62, top: "63%", height: "29%" },
      ],
      xAxis: [
        { type: "category", data: times, gridIndex: 0, boundaryGap: false,
          axisLine: { lineStyle: { color: "#3c3d42" } },
          axisLabel: { show: false }, splitLine: { show: false } },
        { type: "category", data: times, gridIndex: 1, boundaryGap: false,
          axisLine: { lineStyle: { color: "#3c3d42" } },
          axisLabel: { color: "#8b8b8b", fontSize: 9, interval: _tickEvery,
            formatter: (v) => v },
          splitLine: { show: false } },
      ],
      yAxis: [
        { type: "value", gridIndex: 0, scale: true, min: yMin, max: yMax,
          name: "价格", nameTextStyle: { color: "#8b949e", fontSize: 9 },
          axisLabel: { color: "#b4b6b8", fontSize: 9,
            formatter: (v) => (Math.abs(v) >= 100 ? v.toFixed(0) : Number(v).toFixed(2)) },
          splitLine: { lineStyle: { color: "#323337" } } },
        { type: "value", gridIndex: 0, position: "right", show: prevClose > 0,
          min: pctMin, max: pctMax,
          axisLabel: { color: "#b4b6b8", fontSize: 9,
            formatter: (v) => (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%" },
          splitLine: { show: false } },
        volAxis,
      ],
      series: [
        { name: "分时", type: "line", data: prices, xAxisIndex: 0, yAxisIndex: 0,
          symbol: "none", showSymbol: false, sampling: "lttb", z: 5,
          lineStyle: { width: 1.5, color: "#f0f6fc" },
          markLine: {
            silent: true, symbol: "none",
            lineStyle: { color: "rgba(230,237,243,.55)", type: "dashed", width: 1 },
            label: { show: true, fontSize: 9 },
            data: [
              ...(prevClose > 0 ? [{
                yAxis: prevClose,
                lineStyle: { color: "rgba(230,237,243,.55)", type: "dashed", width: 1 },
                label: { show: true, formatter: `昨收 ${fmt(prevClose, 3)}`, color: "#8b949e",
                  fontSize: 9, position: _labPos.prev || "insideEndTop" },
              }] : []),
              ...maShown.map(e => ({
                yAxis: e.v,
                lineStyle: { color: e.color, type: "dashed", width: 1, opacity: .85 },
                label: { show: true, formatter: `MA${e.n} ${fmt(e.v, 3)}`, color: e.color,
                  fontSize: 9, position: _labPos["ma" + e.n] || "insideEndTop" },
              })),
            ],
          } },
        { name: "均价", type: "line", data: avgs, xAxisIndex: 0, yAxisIndex: 0,
          symbol: "none", showSymbol: false, sampling: "lttb", z: 4,
          lineStyle: { width: 1.2, color: "#f0b90b" },
          itemStyle: { color: "#f0b90b" } },
        ...volSeries,
      ],
    });
  } catch (e) {
    // ⚠️ async 函数抛错会变成未处理的 rejection（界面永远「加载中…」），必须就地显示
    if (info) info.innerHTML = `<span style="color:#f85149">渲染失败：${esc((e && (e.message || e)) || "未知")}</span>`;
    _reportSlow("day_render_err", 0);
  }
}


/* 2026-10-26 owner：「加一个手动刷新，下载完分钟线不用重开图」。
   force=true 时：版本号置空（不吃 unchanged 握手）+ 后端跳过内存/磁盘 payload 缓存，
   直接重读数据源（通达信本地 .day/.lc5、日线缓存）。
   ⚠️ 只在用户点按钮时用 —— 20s 轮询仍走缓存，否则每分钟重建一次图。 */
async function reloadStockChart(force) {
  if (!stockChartCode) return;
  const btn = document.getElementById("chartReloadBtn");
  if (btn) { btn.disabled = true; btn.textContent = "⏳"; }
  try {
    if (force) stockChartVersion = null;
    await loadStockChartNow(!!force);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔄 重读"; }
  }
}

/* ---- 盘中实时尾（2026-10-17）----
   整图 `load_stock_chart` 在盘中被三层缓存挡住，看不到**正在形成的那根**：
   ① tushare 分钟源盘中只回到上一交易日；② 分钟线内存缓存原按 30 分钟时段；
   ③ 版本握手只认 (末日期:根数)，价格在动但签名不变 ⇒ 回 unchanged、不重画。
   这里每 3s（交易时段）单独要一次当前周期，后端用腾讯分钟 K 线+实时快照重算，
   回整段序列；前端只替换该周期、保留缩放。非交易时段降到 30s。 */
let stockChartLiveTimer = null;
let stockChartLiveInflight = false;
let stockChartLiveSig = {};          // period -> 上次画过的 sig
let stockChartLiveWarm = 0;          // 连续 warming 次数（快重试要有上限，别把桥打满）

function _chartLiveIntervalMs() {
  const d = new Date();
  const wd = d.getDay();
  const hm = d.getHours() * 100 + d.getMinutes();
  const open = wd >= 1 && wd <= 5
    && ((hm >= 915 && hm <= 1135) || (hm >= 1255 && hm <= 1505));
  if (!open) return 30000;
  // 分钟图 3s（正在形成的那根就是实时价）；日/周/月 5s（当日一根动得慢，
  // 而后端日线序列是 800 根全量重算+序列化，约 250ms，别按 3s 打）
  const isDaily = (stockChartPeriod === "daily" || stockChartPeriod === "weekly"
                   || stockChartPeriod === "monthly");
  // 2026-10-20 owner：「盘中打开 K 线重点看 10 分钟线，实时性非常重要」——
  // 10 分单独提到 **1s**（后端 SWR TTL 0.8s + 腾讯 m5 合成 ~0.3s，1s 能拿到新价）；
  // 30/60 分仍 2s（持仓）/3s（非持仓），日线 3.5/5s。
  // 5/10 分：**1s**（2026-10-21 由 0.5s 回调）。
  // 2026-10-20 定 0.5s 时后端一帧 ~173ms；后来 5/10 分改成「3 个月深档（近 3000 根）」，
  // 一帧实测 **532ms** ⇒ 0.5s 轮询让 worker **背靠背跑**：GUI 进程钉在 **~94% 单核**、
  // 空 ping 都要 1.3s（gui_slow_calls.log / cpu_samples 实证）。
  // 1s 仍比 worker 快一倍余量：每跳都能拿到新帧，CPU 占用减半。
  if (!isDaily && (stockChartPeriod === "min10" || stockChartPeriod === "min5")) return 1000;
  // 2026-10-19 owner：**持仓股优先**（30min 体检表里的票就是要盯的）——
  // 分钟 2s / 日线 3.5s，比普通票快一档；后端 SWR + 快照修正末根，2s 内有新价即可见。
  const _c = String(stockChartCode || "").split("_")[0];
  const _holding = !!_c && (state.quotes || [])
    .some(q => String((q && q.code) || "").split("_")[0] === _c);
  if (_holding) return isDaily ? 3500 : 2000;
  return isDaily ? 5000 : 3000;
}

function startStockChartLive() {
  stopStockChartLive();
  if (!stockChartCode) return;
  stockChartLiveTimer = setTimeout(tickStockChartLive, 600);
}

function stopStockChartLive() {
  if (stockChartLiveTimer) { clearTimeout(stockChartLiveTimer); stockChartLiveTimer = null; }
}

async function tickStockChartLive() {
  stockChartLiveTimer = null;
  const modal = document.getElementById("stockModal");
  if (!stockChartCode || !stockChartData || !modal || modal.style.display === "none") return;
  // 窗口最小化/被遮挡时停跳（夜里弹窗忘了关，别每 3s 叫醒后端）
  if (document.visibilityState === "hidden") {
    stockChartLiveTimer = setTimeout(tickStockChartLive, 10000);
    return;
  }
  if (stockChartLiveInflight) {          // 上一跳还没回来：让开，别叠请求
    stockChartLiveTimer = setTimeout(tickStockChartLive, 1000);
    return;
  }
  stockChartLiveInflight = true;
  const code = stockChartCode, period = stockChartPeriod;
  let nextMs = _chartLiveIntervalMs();
  try {
    // 把**本地已持有的 sig** 传上去：后端据此在"没变"时只回 sig/quote（不带 102KB 序列）
    const r = await apiCall("load_chart_realtime", code, period,
                            stockChartLiveSig[period] || "");
    if (code !== stockChartCode || !r) return;         // 期间换票/关窗
    if (r.quote && r.quote.price) {
      stockChartData.current_price = r.quote.price;
      stockChartData.live = { ts: r.ts, quote: r.quote, session: !!r.session };
    }
    if (r.available && r.series && r.sig && period === stockChartPeriod) {
      if (stockChartLiveSig[period] !== r.sig) {
        const cur = (stockChartData.period_data && stockChartData.period_data[period]) || {};
        const _curN = (cur.dates || []).length;
        const _newN = (r.series.dates || []).length;
        if (_curN >= 120 && _newN * 2 < _curN) {
          // 2026-10-20：实时尾返回的序列**明显更短**（如日线 801→40，来自短日线缓存）
          // 绝不整段替换，否则图会被越刷越短，最终只能在 40 根里缩放。
          _chartLog("live_skip_short", JSON.stringify({period: period,
            curN: _curN, newN: _newN, sig: r.sig}));
          nextMs = 600;
        } else {
        // 整段替换（含 MA/MACD/RSI/BOLL/fib）；保留前端可能有的额外字段
        stockChartData.period_data[period] = Object.assign({}, cur, r.series);
        if (Date.now() < stockChartInteractingUntil) {
          // 用户正在缩放/拖动：只更新数据，**不重绘**，否则滑杆会被 setOption 弹回。
          // 不写 sig ⇒ 交互结束后下一跳会自然重绘并补上最新帧。
          _chartLog("live_skip_interacting", JSON.stringify({period: period, sig: r.sig}));
          nextMs = 600;
        } else {
          stockChartLiveSig[period] = r.sig;
          _chartLog("live_render", JSON.stringify({period: period, sig: r.sig,
            zoom: stockChartZoom}));
          renderStockChart(false);        // 实时尾：只换数据，不碰 dataZoom
        }
        }   // end: 长度正常，允许替换
      }
    }
    // 后端是 SWR：warming=后台还在首次取数；stale=回的是上一帧、正在刷新。
    // 这两种情况快速补拉一次（后端算完就进缓存），别按 3s/5s 干等。
    if (r.warming) {
      stockChartLiveWarm++;
      nextMs = stockChartLiveWarm <= 5 ? 400 : 1500;   // 快重试最多 5 次
    } else {
      stockChartLiveWarm = 0;
      if (r.stale) nextMs = Math.min(nextMs, 1200);
    }
    renderStockSummary(stockChartData);
  } catch (e) { /* 静默：下一跳重试 */ }
  finally {
    stockChartLiveInflight = false;
    if (stockChartCode) stockChartLiveTimer = setTimeout(tickStockChartLive, nextMs);
  }
}

async function openStockChart(code, name) {
  const modal = document.getElementById("stockModal");
  if (!modal) return;
  modal.style.display = "flex";
  // 2026-12-05 owner：K 线默认最大化打开（用户上次用 ⛶ 切回普通大小，下次打开仍最大化）
  const _mBox = modal.querySelector(".modal");
  if (_mBox && !_mBox.classList.contains("modal-max")) _mBox.classList.add("modal-max");
  chartModalOpen = true;
  _msrClear();                 // 换票：上一只的测量框作废
  _chartHoverDay = null;       // 2026-12-20：换票清掉上一只的悬停交易日，避免双击开错日期
  stockChartCode = code;
  // 换票：先清掉上一只的价位线，再把本票的读进来（markLine 在首帧渲染时就要有）
  priceAlerts = []; priceAlertsCode = null;
  await loadPriceAlerts(code);
  _chartLog("open", JSON.stringify({code: code, period: stockChartPeriod}));
  stockChartName = name;
  // 换票先清空旧图数据：否则新代码加载失败时，实时尾会拿着上一只票的序列乱补
  stockChartData = null;
  // 换股票：回到默认/所选区间的视窗，不沿用上一只的缩放
  stockChartZoom = null;
  stockChartLiveSig = {};
  stockChartLiveWarm = 0;
  renderRangeButtons(stockChartPeriod);
  // 换票时收起并清空资料面板（下次点开重新拉）
  const _prof = document.getElementById("stockProfile");
  if (_prof) { _prof.style.display = "none"; document.getElementById("stockProfileBody").innerHTML = ""; }
  stockProfileCode = null;
  stockProfileLiveLoaded = false;
  // 多空分布面板同理：换票后旧票的数字必须立刻消失（缓存也按 code 失效）
  const _flowEl = document.getElementById("stockFlow");
  if (_flowEl) { _flowEl.style.display = "none"; document.getElementById("stockFlowBody").innerHTML = ""; }
  _flowCache = { code: null, step: 0, data: null, ts: 0 };
  document.getElementById("stockModalTitle").textContent = `${name} (${code}) 技术分析`;
  // 2026-12-06 owner：「输入某支股票要显示所有所属的板块概念」⇒ 开图即拉本地概念表
  // （一次性、零网络；换票期间返回的旧结果由 _stockBoardsCode 拦掉）
  try { loadStockBoards(code); } catch (e) { /* 忽略 */ }
  // 必须先 dispose 再清 innerHTML：实例复用后它绑在旧 DOM 上，节点被换掉会让 setOption 报错
  if (stockChartInst) { stockChartInst.dispose(); stockChartInst = null; }
  stockChartVersion = null;
  document.getElementById("stockChart").innerHTML = '<div class="empty">加载中...</div>';
  // 10s 实时刷新
  if (stockChartTimer) clearInterval(stockChartTimer);
  // 2026-10-18：10s → 20s。价格与最后一根由「实时尾」(3s/5s) 负责；整图轮询只剩
  // 结构（支撑/箱体/通道/新 bar 计数）的同步，没必要每 10s 打一次慢接口。
  stockChartTimer = setInterval(loadStockChartNow, 20000);
  const _open0 = performance.now();
  await loadStockChartNow();
  const _openMs = performance.now() - _open0;
  // 2026-10-20：端到端「点开→出图」耗时（含桥传输+渲染），>=800ms 落慢日志
  if (_openMs >= 800) {
    _reportSlow("chart_open_total", _openMs);
  }
  startStockChartLive();          // 盘中实时尾（3s）
  // 2026-10-20 owner：「业务简介特别的慢」——**开图就在后台预取公司资料**。
  // 用户通常是先看图、过几秒才点「📋 公司资料」，那时缓存已经写好了 ⇒ 点开即出。
  // 只 kick 后台线程、立即返回；失败无所谓（打开资料面板时还会再兜底抓一次）。
  try { apiCall("warm_stock_profile", code).catch(() => {}); } catch (e) { /* 忽略 */ }
}
/* ---- 手动盘「K线速查」（2026-10-18）----
   输入公司/基金/指数名称或代码 → 后端 search_instrument（本地概念名表优先 + 腾讯 smartbox）
   → 可画 K 线的标的列表。场外基金/港美股无 K 线，后端过滤并在 hint 里注明条数。 */
async function searchKlineInstrument() {
  const inp = document.getElementById("klQuery");
  const out = document.getElementById("klResults");
  const hint = document.getElementById("klHint");
  const btn = document.getElementById("klSearchBtn");
  const q = ((inp && inp.value) || "").trim();
  if (!q) { if (hint) hint.textContent = "请输入名称或代码"; return; }
  if (hint) hint.textContent = "搜索中…";
  if (btn) btn.disabled = true;
  try {
    const r = await apiCall("search_instrument", q);
    renderKlineSearch(r || {});
  } catch (e) {
    if (out) out.innerHTML = `<div class="empty">搜索失败：${esc((e && e.message) || e)}</div>`;
    if (hint) hint.textContent = "";
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderKlineSearch(r) {
  const out = document.getElementById("klResults");
  const hint = document.getElementById("klHint");
  const rows = (r && r.results) || [];
  const note = (r && (r.error || r.note)) || "";
  if (!out) return;
  if (!rows.length) {
    out.innerHTML = `<div class="empty">${esc(note || "未找到可画 K 线的标的")}</div>`;
    if (hint) hint.textContent = "";
    return;
  }
  // 唯一命中 ⇒ 直接开图（用户输入精确名称/代码时少点一次）。
  // ⚠️ **模糊匹配不算**：那是"原词没搜到、按相近名称猜的"（例：打「领益制造」→ 猜「领益智造」），
  //    直接开图会把猜的结果当成用户的意图 ⇒ 必须让用户点一下确认。
  const _isFuzzy = x => String((x && x.note) || "").indexOf("模糊") === 0;
  if (rows.length === 1 && !_isFuzzy(rows[0])) {
    const x = rows[0];
    if (hint) hint.textContent = `已打开 ${x.name}（${x.code}）${note ? " · " + note : ""}`;
    openStockChart(x.code, x.name);
    out.innerHTML = "";
    return;
  }
  out.innerHTML = rows.map(x => {
    const title = x.note ? `${x.note} · ${x.code} · ${x.type}` : `${x.code} · ${x.type}`;
    // 2026-12-06 owner：搜索结果直接带所属板块/概念（本地概念表口径，后端已附）
    const tags = [];
    if (x.boards && x.boards.length) tags.push(x.boards.join("·"));
    if (x.concepts && x.concepts.length) tags.push(x.concepts.join("·"));
    const tagHtml = tags.length
      ? `<span class="cell-dim" style="font-size:10px;margin-left:4px">${esc(tags.join(" | "))}</span>`
      : "";
    return `<button class="mini-btn kl-item" data-code="${esc(x.code)}" data-name="${esc(x.name)}"`
      + ` title="${esc(title)}" onclick="openStockChart(this.dataset.code,this.dataset.name)">`
      + `${esc(x.name)} <span class="mono cell-dim" style="font-size:10px">${esc(x.code)}</span>`
      + ` <span class="kl-type">${esc(x.type)}</span>${tagHtml}</button>`;
  }).join("");
  if (hint) hint.textContent = note;
}

/* ---- 所属板块概念条（2026-12-06 owner）----
   开 K 线即显示该股**全部**所属板块（一级板块 + 二级/三级概念），悬停看口径注释。
   口径 = watchlist 概念表（本地、零网络）；ETF/指数不在池里 ⇒ 整条隐藏。 */
let _stockBoardsCode = null;
// 同码 10 分钟内重开不再过桥（后端 `_STOCK_BOARDS_TTL`=900s > 600s，隔拍命中）
const _STOCK_BOARDS_TTL_MS = 600000;
const _stockBoardsCache = new Map();   // code -> {ts, data}
async function loadStockBoards(code) {
  const bar = document.getElementById("stockBoardsBar");
  if (!bar) return;
  _stockBoardsCode = code;
  bar.style.display = "none";
  bar.innerHTML = "";
  const hit = _stockBoardsCache.get(code);
  if (hit && (Date.now() - hit.ts) < _STOCK_BOARDS_TTL_MS) {
    renderStockBoards(hit.data);
    return;
  }
  let d;
  try { d = await apiCall("stock_boards", code); } catch (e) { return; }
  if (_stockBoardsCode !== code) return;      // 期间换票，旧结果丢弃
  if (d && d.ok) _stockBoardsCache.set(code, { ts: Date.now(), data: d });
  renderStockBoards(d);
}

function renderStockBoards(d) {
  const bar = document.getElementById("stockBoardsBar");
  if (!bar) return;
  const slots = (d && d.slots) || [];
  if (!slots.length) { bar.style.display = "none"; bar.innerHTML = ""; return; }
  const chip = (txt, tip) => `<span class="prof-chip"${tip
    ? ` title="${esc(tip)}" style="cursor:help;border-bottom:1px dotted"` : ""}>${esc(txt)}</span>`;
  const bits = [];
  slots.forEach(s => {
    const descs = s.descs || {};
    const inner = [];
    if (s.board) {
      const bt = descs[s.board] ? ` title="${esc(descs[s.board])}"` : "";
      inner.push(`<b style="color:var(--red);margin-right:2px;${bt ? "cursor:help" : ""}"`
        + `${bt}>${esc(s.board)}</b>`);
    }
    (s.concepts || []).forEach(c => inner.push(chip(c, descs[c] || "")));
    if (inner.length) bits.push(inner.join(" "));
  });
  if (!bits.length) { bar.style.display = "none"; return; }
  bar.innerHTML = `<span class="cell-dim">所属板块</span> ` + bits.join(
    '<span class="cell-dim" style="margin:0 6px">│</span>');
  bar.style.display = "block";
}

function toggleChartHelp() {
  const el = document.getElementById("chartHelp");
  el.style.display = el.style.display === "none" ? "block" : "none";
}

/* ---- 公司资料（K线弹窗「📋 公司资料」）----
   两层：本地表先出（秒开、零网络），再自动拉一次东财所属板块覆盖。
   每个代码的实时层只自动拉一次（stockProfileLiveLoaded），避免反复点开反复打东财风控。 */
let stockProfileCode = null;
let stockProfileLiveLoaded = false;

function toggleStockProfile() {
  const el = document.getElementById("stockProfile");
  if (!el) return;
  const show = el.style.display === "none";
  el.style.display = show ? "block" : "none";
  if (show) loadStockProfile();
}

async function loadStockProfile() {
  const body = document.getElementById("stockProfileBody");
  if (!body || !stockChartCode) return;
  if (stockProfileCode !== stockChartCode) {
    stockProfileCode = stockChartCode;
    stockProfileLiveLoaded = false;
  }
  // 1) 本地层
  try {
    const d = await apiCall("load_stock_profile", stockChartCode, false);
    if (stockProfileCode !== stockChartCode) return;   // 期间切了票
    renderStockProfile(body, d, false);
  } catch (e) {
    body.innerHTML = `<div class="empty">资料读取失败: ${esc(e.message)}</div>`;
    return;
  }
  // 2) 实时层（每票只自动拉一次）
  if (stockProfileLiveLoaded) return;
  stockProfileLiveLoaded = true;
  body.insertAdjacentHTML("beforeend", '<div class="prof-loading">⏳ 正在拉取东财所属板块…</div>');
  try {
    const d2 = await apiCall("load_stock_profile", stockChartCode, true);
    if (stockProfileCode !== stockChartCode) return;
    renderStockProfile(body, d2, true);
  } catch (e) { /* 保留本地层 */ }
}

/* 业务简介 HTML：长文优先，兜底本地一句话。 */
function stockBizHtml(d) {
  const p = d && d.profile;
  if (p && p.brief) {
    let h = `<b>业务简介</b>`
      + (p.brief_title ? ` <span class="prof-note">${esc(p.brief_title)}</span>` : "")
      + `：${esc(p.brief)}`;
    if (p.scope) {
      h += `<details class="prof-details"><summary>经营范围（${p.scope.length} 字）</summary>`
        + `<div>${esc(p.scope)}</div></details>`;
    }
    return h;
  }
  const pend = d && d.profile_pending;
  return `<b>业务简介</b>：`
    + (d && d.business_summary ? esc(d.business_summary)
                               : '<span class="prof-none">本地表无记录</span>')
    // 不再承诺"约 2 秒"——实际取决于网络，说死了就是假承诺
    + (pend ? ' <span class="prof-note">⏳ 正在联网补全…</span>' : "");
}

/* 后台补完后再去取，只替换「业务简介」那一块（不重渲染整个弹窗）。
   2026-10-20 owner：「业务简介特别的慢」。原来只**重试一次、固定等 2.6 秒** ——
   而后端那一跳实测 140~1000ms 就能回来 ⇒ 白等 2 秒多；万一慢一点/失败一次，
   面板就永远停在「⏳」上（那个"约 2 秒后自动补上"其实是假承诺）。
   改成**递增间隔多次重试**（累计约 6.7s），拿到就停、换票就停。 */
const _BIZ_RETRY_MS = [400, 600, 900, 1200, 1600, 2000];
let _bizRetryTimer = null;
let _bizRetryIdx = 0;

function _scheduleBizProfileRetry(code) {
  if (_bizRetryTimer) clearTimeout(_bizRetryTimer);
  _bizRetryIdx = 0;
  const _next = () => {
    if (!code || code !== stockChartCode || _bizRetryIdx >= _BIZ_RETRY_MS.length) return;
    const _wait = _BIZ_RETRY_MS[_bizRetryIdx++];
    _bizRetryTimer = setTimeout(async () => {
      _bizRetryTimer = null;
      if (!code || code !== stockChartCode) return;
      try {
        const d = await apiCall("load_stock_profile", code, false);
        if (code !== stockChartCode) return;
        const el = document.getElementById("profBiz");
        if (el && d && d.profile && d.profile.brief) { el.innerHTML = stockBizHtml(d); return; }
      } catch (e) { /* 继续下一轮 */ }
      _next();
    }, _wait);
  };
  _next();
}

function renderStockProfile(body, d, live) {
  if (!body) return;
  if (!d || d.ok === false) {
    body.innerHTML = `<div class="empty">资料读取失败: ${esc((d && d.error) || "未知")}</div>`;
    return;
  }
  const chips = (arr, descs) => (arr || []).map(x => {
    // 2026-10-19：概念注释（后端 concept_descs）——有解释的 chip 悬停显示，并加点状下划线提示可悬停
    const tip = descs && descs[x];
    return `<span class="prof-chip"${tip ? ` title="${esc(tip)}" style="cursor:help;border-bottom:1px dotted"` : ""}>${esc(x)}</span>`;
  }).join("");
  const none = '<span class="prof-none">无</span>';
  let h = `<div class="prof-head"><b>${esc(d.name || stockChartName || d.code)}</b>`
        + `<span class="prof-code">${esc(d.code)}</span>`;
  if (d.boards_source === "em") h += '<span class="prof-src">东财实时</span>';
  else if (!live) h += '<span class="prof-src prof-src-local">本地表</span>';
  h += "</div>";
  // 业务简介（2026-10-17）：优先用东财 F10「核心题材」补全的长文（后端缓存），
  // 本地那句"主营专用设备制造业"只在没抓到简介时兜底。挂 id 供后台补完后定点替换。
  h += `<div class="prof-sec" id="profBiz">${stockBizHtml(d)}</div>`;
  if (d && d.profile_pending) _scheduleBizProfileRetry(d.code || stockChartCode);
  h += `<div class="prof-sec"><b>所属行业/板块</b>：`
     + ((d.sector_list && d.sector_list.length) ? chips(d.sector_list) : none) + "</div>";
  h += `<div class="prof-sec"><b>概念板块</b>：`
     // 2026-10-20：研究核实的静态 龙头/中军徽章（机器人/军工板块整治起），悬停显示定性理由
     + (d.local_role ? `<span style="display:inline-block;margin-right:6px;padding:1px 8px;border-radius:10px;font-weight:700;font-size:11px;letter-spacing:1px;`
       + (d.local_role === "龙头"
         ? `background:rgba(248,81,73,.22);border:1px solid #f85149;color:#ff9d95`
         : `background:rgba(88,166,255,.20);border:1px solid #58a6ff;color:#9ecbff`)
       + `" title="${esc("【研究定性·" + d.local_role + "】" + (d.local_role_reason ? d.local_role_reason + "。" : "") + "按产业链地位核实，与当日涨跌无关。")}">◆${esc(d.local_role)}</span>` : "")
     + ((d.local_concepts && d.local_concepts.length) ? chips(d.local_concepts, d.concept_descs) : none) + "</div>";
  // 2026-11-08 owner：「在公司资料中补充为什么它跟冰雪经济相关」——
  // 把逐股「为什么算这个概念」的理由（watchlist.concept_reason）直接铺在资料面板，
  // 不再只藏在 chip 的悬停提示里。来源与口径由研究/对账写入（例：龙江交通 601188）。
  const _rs = (d && d.concept_reasons) || {};
  const _rsKeys = Object.keys(_rs).filter(k => String(_rs[k] || "").trim());
  if (_rsKeys.length) {
    h += `<div class="prof-sec"><b>题材关联</b>：`
      + _rsKeys.map(k => `<div style="margin:2px 0;line-height:1.6">· <b>${esc(k)}</b>：${esc(_rs[k])}</div>`).join("")
      + `</div>`;
  }
  if (live) {
    h += `<div class="prof-sec"><b>所属板块</b>`
       + `<span class="prof-note">${esc(d.boards_note || "")}</span>：`;
    if (d.boards_source === "em" && d.boards && d.boards.length) {
      const order = ["概念", "地域", "其他"];
      const groups = {};
      d.boards.forEach(b => { (groups[b.kind] = groups[b.kind] || []).push(b.name); });
      h += order.filter(k => groups[k]).map(k =>
        `<div class="prof-grp"><span class="prof-kind">${esc(k)}</span>${chips(groups[k])}</div>`
      ).join("");
    } else {
      h += `<span class="prof-none">${esc(d.error || "取不到（东财风控或网络）")}</span>`;
    }
    h += "</div>";
  }
  body.innerHTML = h;
}
function toggleMaxStockChart() {
  const modal = document.getElementById("stockModal");
  const box = modal.querySelector(".modal");
  const isMax = box.classList.contains("modal-max");
  if (isMax) {
    box.classList.remove("modal-max");
  } else {
    box.classList.add("modal-max");
  }
  // 最大化后 resize 图表
  // ⚠️ 2026-10-20 owner：「点最大化后图形没有自适应填满」——`.modal-lg` 的尺寸变化是
  //    **CSS transition .25s**，原来这里只等 **60ms** 就 resize ⇒ ECharts 量到的是
  //    过渡中途的半大尺寸，之后没有任何事件再纠正它（`.stock-chart` 不在 `echInstances`
  //    的窗口 resize 监听里）⇒ 图就停在"放大了一点但没填满"。
  //    根治：给图表容器挂 **ResizeObserver**（见 `_attachChartResize`），尺寸**只要变了**
  //    就重算，跟过渡时长/触发原因（最大化、还原、窗口拉伸）全都无关。
  //    这里的 60ms 只作为老 WebView2 不支持 RO 时的兜底。
  setTimeout(() => {
    if (stockChartInst) stockChartInst.resize();
    // resize 改了画布高度 ⇒ 现价胶囊的像素位置也要跟着重算（否则会停在旧高度上）
    if (_nowTagState.price != null) {
      _scheduleNowTag(stockChartInst, _nowTagState.price, _nowTagState.color);
    }
  }, 60);
}
function closeStockChart() {
  // 关窗必须把「画框模式」一起收掉：否则提示条/监听会挂在一个不存在的图上
  if (typeof _paDrawMode !== "undefined" && _paDrawMode) _paExitDraw();
  _msrClear();                 // Shift 测量框同理（覆盖层在 body 上，不关会一直留着）
  if (_replayCursor != null) _replayExit();   // Bar Replay 一起收掉
  document.getElementById("stockModal").style.display = "none";
  if (stockChartInst) { stockChartInst.dispose(); stockChartInst = null; }
  // 关窗时断开尺寸监听（否则它还会对着已 dispose 的实例触发，且随 open/close 累积）
  if (_chartRO) { try { _chartRO.disconnect(); } catch (e) { /* 忽略 */ } _chartRO = null; }
  if (stockChartTimer) { clearInterval(stockChartTimer); stockChartTimer = null; }
  stopStockChartLive();
  chartModalOpen = false;      // 恢复后台面板轮询（下一次 tick 自动续上）
  stockChartCode = null;
  stockProfileCode = null;
  stockProfileLiveLoaded = false;
  try { if (typeof _mwKickTick === "function") _mwKickTick(); } catch (e) { /* 忽略 */ }
}
function switchStockPeriod(p) {
  if (_replayCursor != null) _replayExit();   // 回放游标是「本周期第几根」，换周期就作废
  stockChartPeriod = p;
  _chartHoverDay = null;                    // 周期换了，悬停交易日失效（避免非日K双击用到旧日期）
  stockChartZoom = null;                    // 周期换了，根数尺度不同，旧缩放作废
  // 多空分布是**某根 10 分 K 线**的结论 ⇒ 周期一换就作废（别让旧数字挂在新周期上）
  const _flowEl = document.getElementById("stockFlow");
  if (_flowEl) _flowEl.style.display = "none";
  _chartLog("switch_period", JSON.stringify({period: p}));
  stockChartLiveWarm = 0;
  document.querySelectorAll(".stock-tab").forEach(t =>
    t.classList.toggle("active", t.dataset.period === p));
  renderRangeButtons(p);
  const pd = stockChartData && stockChartData.period_data;
  if (MIN_PERIODS.includes(p) && !(pd && pd[p])) {
    // 分钟线**按需拉**（日线视图首帧不再阻塞等它）：先提示，再取数（后端此时会带上分时）
    const el = document.getElementById("stockChart");
    if (stockChartInst) { stockChartInst.dispose(); stockChartInst = null; }   // 实例绑旧 DOM，先释放
    if (el) el.innerHTML = '<div class="empty">加载分时数据中…</div>';
    loadStockChartNow().then(() => startStockChartLive());
    return;
  }
  renderStockChart();
  // 切周期后立刻要一次实时尾：缓存里的该周期可能是上一交易日的（分钟档尤其）
  startStockChartLive();
}
function renderStockSummary(d) {
  const cur = d.current_price;
  // 今日涨跌幅（日线最后一根 较 前一根）
  const _dl = (d.period_data && d.period_data.daily.ohlc) || [];
  const _n = _dl.length;
  let _chgPct = null;
  // 盘中优先用实时快照的涨跌幅：整图里的末根可能还是**上一交易日**的，
  // 用它算出来的"今日涨跌"会整体错一天（实测这类错读很伤）。
  if (d.live && d.live.quote && typeof d.live.quote.change_pct === "number") {
    _chgPct = d.live.quote.change_pct;
  } else if (_n >= 2) {
    const _prev = _dl[_n - 2][1];
    if (_prev) _chgPct = (_dl[_n - 1][1] - _prev) / _prev * 100;
  }
  const _chgHtml = _chgPct != null
    ? ` <b class="${_chgPct >= 0 ? 'up' : 'down'}">${_chgPct >= 0 ? '+' : ''}${fmt(_chgPct, 2)}%</b>`
    : "";
  const sup = d.levels.supports, res = d.levels.resistances;
  const supTxt = sup.map(s => `<b class="down">${s.price}</b>`).join(" / ") || "—";
  const resTxt = res.map(r => `<b class="up">${r.price}</b>`).join(" / ") || "—";
  const boxes = d.boxes || [];
  const boxTxt = boxes.length
    ? boxes.map(b => `<b class="${b.rel === 0 ? 'warn' : 'cell-dim'}">${b.low}~${b.high}${b.rel === 0 ? '(当前)' : ''}</b>`).join(" · ")
    : "<span class='cell-dim'>无</span>";
  const ch = d.channel || {};
  const chTxt = ch.direction === "up" ? `<b class="up">上行 ↗</b>`
    : ch.direction === "down" ? `<b class="down">下行 ↘</b>` : `<span class="cell-dim">震荡 →</span>`;
  // 2026-10-20 owner：「文字看不懂，更没法用来决策」⇒ 通道那串不再甩术语和裸数字：
  // 先说**40 日涨跌**（人话：这段时间涨了多少），再说现价在通道的**位置百分比对应哪条轨**。
  // 斜率属于诊断量，降级进 tooltip，不占视线。
  const _chPos = ch.pos_pct == null ? "" :
    `现价在通道 <b>${fmt(ch.pos_pct, 0)}%</b> 处（0%=下轨、100%=上轨${
      ch.pos_pct <= 25 ? " → 贴近下轨" : ch.pos_pct >= 75 ? " → 贴近上轨" : " → 中段"}）`;
  const _chSlopeTip = "通道斜率"
    + (ch.norm_slope_pct != null ? (ch.norm_slope_pct >= 0 ? " +" : " ") + fmt(ch.norm_slope_pct, 2) + "%/日" : " —");
  const chDesc = ch.direction === "flat" ? ""
    : `<span class="cell-dim" style="font-size:11px" title="${esc(_chSlopeTip)}">`
      + `近40日 <b class="${ch.ret_40d >= 0 ? "up" : "down"}">${ch.ret_40d >= 0 ? "+" : ""}${fmt(ch.ret_40d, 1)}%</b>`
      + (_chPos ? `；${_chPos}` : "") + `</span>`
      + (ch.reversal ? `<span class="badge signal" style="margin-left:6px">↺ 通道反转${ch.reversal === "up_to_down" ? " 上→下" : " 下→上"}</span>` : "")
  // 2026-10-20：分钟图的 MA5 是「5 根该周期 K 线」，与日线 5 日线不同；给一行口径说明。
  // 同日晚上 owner 去掉 MA5 的特殊金线后，那个「把 MA5 说成金线」的前缀已失效 ⇒ 只说两条虚线。
  const _pcnHint = ({ min5: "5分", min10: "10分", min30: "30分", min60: "60分", min120: "120分" })[stockChartPeriod];
  const _ma5Hint = _pcnHint
    ? `<span class="ss-item cell-dim" style="font-size:10px">MA5(${_pcnHint})=5 根该周期K · 白虚线=日线MA5 · 黄虚线=日线MA13</span>`
    : "";
  // 2026-10-20：把「当前周期实际有多少根数据」写出来，避免"看起来只有一部分"时
  // 无法区分是数据缺失还是缩放窗口。
  const _pdCur = d.period_data && d.period_data[stockChartPeriod];
  const _rangeHint = (_pdCur && (_pdCur.dates || []).length)
    ? `<span class="ss-item cell-dim" style="font-size:10px">本周期 ${_pdCur.dates.length} 根 · ${esc(_pdCur.dates[0])} ~ ${esc(_pdCur.dates[_pdCur.dates.length - 1])}</span>`
    : "";
  document.getElementById("stockSummary").innerHTML = `
    <span class="ss-item">当前价: <b class="mono">${fmt(cur, 3)}</b>${_chgHtml}</span>
    ${_ma5Hint}
    ${_rangeHint}
    <span class="ss-item">通道: ${chTxt} ${chDesc}</span>
    <span class="ss-item">关键压力: ${resTxt}</span>
    <span class="ss-item">关键支撑: ${supTxt}</span>
    <span class="ss-item">箱体: ${boxTxt}</span>
    <span class="ss-item cell-dim mono" style="font-size:10px">${d.live && d.live.ts
      ? `${d.live.session ? "盘中实时" : "实时快照"} ${esc(d.live.ts)}`
      : `10s更新 · ${nowTime()}`} · <span class="live-dot"></span></span>`;
}
/* ---- 现价胶囊（2026-10-20 owner：「价格显示的位置会遮挡 K 线的更新」）----
   原实现：markLine 的 `insideEndTop` 标签 —— 画在**网格内部右端**，正压最新那几根 K 线，
   而盘中 0.5s 刷一次 ⇒ 一直挡着最该看的地方。
   现实现：网格 right 20→58 腾出右侧留白，胶囊画在**留白里**（ECharts graphic），
   竖直位置跟现价走（convertToPixel），水平固定在网格外 ⇒ 不再占用任何数据区。
   ⚠️ 两个坑：
     ① 主 setOption 带 `lazyUpdate:true`，**同一 tick 里** convertToPixel 拿到的还是旧坐标
        ⇒ 必须等一帧（rAF）再定位，否则胶囊会跳一下；
     ② 用户缩放/滚动后 y 轴范围变了，像素位置跟着变 ⇒ dataZoom 回调里要重新定位。
   模块级保存最后的价格/颜色，供 dataZoom 回调复用（处理器只注册一次，闭包拿不到新值）。 */
let _nowTagState = { price: null, color: "#f85149", inst: null, top: null, text: null };

function _updateNowTag(inst, price, color) {
  if (!inst || price == null || price === "" || isNaN(Number(price))) return;
  const _p = Number(price);
  const _txt = String(_p);
  const _col = color || "#f85149";
  let yPx = null;
  try { yPx = inst.convertToPixel({ yAxisIndex: 0 }, _p); } catch (e) { yPx = null; }
  const _h = 18, _w = 52;
  // 主图 grid：top=50、height=50% ⇒ 可见区间 [50, 50+0.5H]
  const _H = inst.getHeight ? inst.getHeight() : 0;
  // 主图 grid：top=50、height=48%（2026-10-20 让出 2% 给 MACD）⇒ 可见带 [50, 50+0.48H]
  const _lo = 50, _lo2 = _H > 0 ? 50 + _H * 0.48 : 1e9;
  // ⚠️ 现价**不在可视 y 区间**时（用户缩放去看历史某段，现价在窗口外）必须**隐藏**，
  //    不能把它 clamp 到边缘 —— 那等于谎报"现价就在这个价位"。
  const _ok = yPx != null && isFinite(yPx) && yPx >= _lo && yPx <= _lo2;
  const _top = _ok ? Math.round(Math.min(_lo2 - _h, Math.max(_lo, yPx - _h / 2))) : _lo;
  // 价格没动 ⇒ 像素位置/文字/颜色全都没变：**跳过这一次 setOption**。
  // 分钟图 0.5s 一帧，若每帧都额外 setOption 一次，等于把整画布重绘成本翻倍；
  // 加上实例身份判断，换票/重建实例后不会被"看起来没变"的旧状态挡住。
  if (_nowTagState.inst === inst && _nowTagState.top === _top
      && _nowTagState.text === _txt && _nowTagState.color === _col
      && _nowTagState.visible === _ok) {
    return;
  }
  _nowTagState = { price: _p, color: _col, inst: inst, top: _top, text: _txt, visible: _ok };
  inst.setOption({ graphic: [{
    id: "nowTag", type: "group", silent: true, visible: _ok,
    right: 3, top: _top,
    children: [
      { type: "rect", shape: { x: 0, y: 0, width: _w, height: _h, r: 3 },
        style: { fill: _col } },
      { type: "text", x: _w / 2, y: _h / 2,
        style: { text: _txt, fill: "#fff",
                 font: "10px 'Segoe UI', 'Microsoft YaHei', sans-serif",
                 align: "center", verticalAlign: "middle" } },
    ],
  }] });
}

/* 图表容器尺寸自适应（2026-10-20 owner：「最大化后图形没有自适应填满」）。

   根因：`.modal-lg` 的宽高变化是 **CSS transition .25s**，而 `toggleMaxStockChart`
   只等 60ms 就 `resize()` ⇒ ECharts 量到的是过渡中途的半大尺寸；之后没有任何事件
   再纠正（`.stock-chart` 不在 `echInstances` 的 window.resize 监听里）⇒ 停在那儿。

   这里改用 **ResizeObserver**：只认容器的实际尺寸，跟"过渡多久、谁触发的"全都无关；
   rAF 节流 —— 过渡期间尺寸每帧都变，逐帧 resize 跟得上动画，也不会把主线程打爆。 */
let _chartRO = null;
function _attachChartResize(el) {
  try {
    if (_chartRO) { try { _chartRO.disconnect(); } catch (e) { /* 忽略 */ } _chartRO = null; }
    if (!el || typeof ResizeObserver !== "function") return;   // 老 WebView2：退回 60ms 兜底
    let _raf = 0;
    _chartRO = new ResizeObserver(() => {
      if (_raf) return;
      _raf = requestAnimationFrame(() => {
        _raf = 0;
        const inst = stockChartInst;
        if (!inst) return;
        // 弹窗隐藏时容器尺寸变 0 ⇒ 别拿 0 去 resize（ECharts 会画成空画布并报尺寸告警）；
        // 重新显示时 RO 还会再触发一次，那时尺寸就正常了。
        if (!el.clientWidth || !el.clientHeight) return;
        try { inst.resize(); } catch (e) { return; }
        // 画布尺寸变了 ⇒ 现价胶囊的像素位置也要重算
        if (_nowTagState.price != null) {
          _scheduleNowTag(inst, _nowTagState.price, _nowTagState.color);
        }
      });
    });
    _chartRO.observe(el);
  } catch (e) { /* 忽略：保留 toggleMax 里的 60ms 兜底 */ }
}

function _scheduleNowTag(inst, price, color) {
  const _run = () => { try { _updateNowTag(inst, price, color); } catch (e) { /* 忽略 */ } };
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(_run);
  else setTimeout(_run, 16);
}

/* 缺口色块（单一真源）：相邻两根**价格区间不重叠** = 跳空；只画**未完全回补**的。
   · 上跳：今低 > 昨高且幅度 ≥ 0.3%；下跳对称。
   · 回补终点：后续某根 low ≤ 昨高（上跳）/ high ≥ 昨低（下跳）⇒ 色块到那根为止。
   · 最多 `maxN` 块，避免历史缺口把图糊满。

   ⚠️ **回看窗口按"自然日"算，不按"根数"**（2026-10-22 owner：同一个缺口在 10 分钟线上
   看得到、5 分钟线上看不到）。原来写死 `lookback=250 根`——5 分钟线 250 根只有 **5 个交易日**，
   10 分钟线 250 根却有 **10 个交易日** ⇒ 同一个缺口在细周期上早就被扫出窗口了。
   现在传 `dates`，从"最后一根往前 `lookbackDays` 个自然日"开始扫；没有 dates 时才退回根数口径。
   2026-10-21：从 renderStockChart 里抽出来 —— 六宫格要用**同一套口径**（owner 报
   「多窗口里缺口信息没有显示」，各写一份必然漂移）。 */
function _ymdMinusDays(ymd, days) {
  const m = String(ymd || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return "";
  const t = Date.UTC(+m[1], +m[2] - 1, +m[3]) - days * 86400000;
  const d = new Date(t);
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}-${String(d.getUTCDate()).padStart(2, "0")}`;
}

/* 2026-10-25：5 分钟档的两条日内参考线 —— VWAP 与 0 轴（昨收）。
   抽成共享函数是因为**单图和九宫格必须同口径**（缺口那次也是这么修的：
   各写一份必然漂移）。返回 {vwap, zero}，两个数组与 dates 等长，无值处为 null。

   · VWAP = 日内累计成交额 / 累计成交量，每天开盘重置。
     `volume` 是「手」、`amount` 是「元」⇒ 每股均价 = amount / (volume × 100)；
     amount 缺失（指数）时用典型价 (H+L+C)/3 × 量 累计回落。
   · 0 轴 = 每个交易日的**昨收**：换日时取"前一交易日最后一根收盘"，
     用 step 线连接，跨日跳空因此可见；窗口第一日没有昨收 ⇒ null。
   ohlc 元素顺序是 [open, close, low, high]（全仓统一口径，别改成 OHLC）。 */
function buildIntradayVwapZero(dates, ohlc, volume, amount) {
  const n = (dates || []).length;
  const vwap = new Array(n).fill(null), zero = new Array(n).fill(null);
  if (!n) return { vwap, zero };
  const dk = (x) => String(x).slice(0, 10);
  const amtA = (Array.isArray(amount) && amount.length === n) ? amount : null;
  let ca = 0, cv = 0, day = null, dLo = null, dHi = null, badBars = 0;
  for (let i = 0; i < n; i++) {
    const d = dk(dates[i]);
    if (d !== day) { day = d; ca = 0; cv = 0; dLo = null; dHi = null; }
    const v = Number((volume || [])[i] || 0);
    const o = (ohlc || [])[i] || null;
    if (!o || !(v > 0)) { vwap[i] = cv > 0 ? Math.round(ca / (cv * 100) * 1000) / 1000 : null; continue; }
    const c = Number(o[1]), lo = Number(o[2]), hi = Number(o[3]);
    dLo = (dLo == null) ? lo : Math.min(dLo, lo);
    dHi = (dHi == null) ? hi : Math.max(dHi, hi);
    const tp = (c + lo + hi) / 3;
    let a = (amtA && amtA[i] != null) ? Number(amtA[i]) : tp * v * 100;
    /* 脏数据闸（2026-10-25 owner 截图：5 分钟图上 VWAP 冒出 400 的尖刺，整张图被压成一条线）。
       成因是多源合并后**单根**的成交额/成交量不是同一口径（深底 vs 实时尾、手 vs 股、复权差异），
       表现为 `amount/(volume×100)` 与该根收盘相差几倍。判定 >20% 即视为不自洽，
       该根改用典型价×量（保持累计口径连续，不用脏值污染整条线）。 */
    if (amtA && amtA[i] != null && c > 0) {
      const imputed = a / (v * 100);
      if (Math.abs(imputed / c - 1) > 0.2) { a = tp * v * 100; badBars++; }
    }
    ca += a; cv += v;
    let val = Math.round(ca / (cv * 100) * 1000) / 1000;
    // 二次兜底：日内 VWAP 不可能跑出当日价格区间太远（多源的复权差异可能整体平移）
    if (dLo != null && (val < dLo * 0.85 || val > dHi * 1.15)) {
      val = vwap[i - 1] != null ? vwap[i - 1] : null;
      badBars++;
    }
    vwap[i] = val;
  }
  if (badBars) console.warn(`[VWAP] 丢弃/修正 ${badBars} 根不自洽的成交额数据（多源合并口径差异）`);
  let ld = null, prevC = null, dayC = null;
  for (let i = 0; i < n; i++) {
    const d = dk(dates[i]);
    const c = Number(((ohlc || [])[i] || [])[1]);
    if (d !== ld) { prevC = dayC; ld = d; }
    // 昨收与当根收盘差 >30% ⇒ 多半是前复权/源切换造成的错位，留空比画错强
    zero[i] = (prevC != null && c > 0 && Math.abs(prevC / c - 1) > 0.3) ? null : prevC;
    if (!isNaN(c)) dayC = c;
  }
  return { vwap, zero };
}

/* 2026-10-26 owner：「我十字光标的位置为什么没有画出来缺口？」
   那天（sh000001 2026-07-17）按**缺口=区间不重叠**的定义确实不是缺口 ——
   今高 3869.22 只比昨低 3867.60 高 1.6 点，两根 K 线重叠了。但**开盘价**从
   昨收 3882.41 跳到 3865.32（−0.44%），肉眼看就是"跳空"。
   ⇒ 补一条独立口径：**跳空开盘** |今开/昨收−1| ≥ 1% 时，在那根 K 线上画一条
     从昨收到今开的**细窄条**（无填充、无标签），和"真缺口"的虚线框区分开：
       真缺口 = 有宽度、有虚线边框、≥1% 时带字
       跳空开盘 = 只有那一根的细条
   阈值 1%（实测近 250 日：指数 8 次、个股 121 次，取最近的 MAX 个）。 */
function buildOpenGapAreas(ohlc, dates, lookbackDays, minPct, maxN) {
  const out = [];
  if (!ohlc || ohlc.length < 2) return out;
  const n = ohlc.length;
  let from = Math.max(1, n - 250);
  if (Array.isArray(dates) && dates.length === n && n) {
    const cut = _ymdMinusDays(dates[n - 1], lookbackDays || 250);
    if (cut) {
      from = 1;
      for (let i = 0; i < n; i++) {
        if (String(dates[i]).slice(0, 10) >= cut) { from = Math.max(1, i); break; }
      }
    }
  }
  const MIN = (minPct == null) ? 0.01 : minPct;
  for (let i = from; i < n; i++) {
    const o = ohlc[i], pv = ohlc[i - 1];
    if (!o || !pv) continue;
    const pc = Number(pv[1]), op = Number(o[0]);
    if (!(pc > 0) || !(op > 0)) continue;
    const g = op / pc - 1;
    if (Math.abs(g) < MIN) continue;
    const up = g > 0;
    out.push([{
      // ⚠️ 2026-10-28 实报：这里原来是 i-0.3 / i+0.3 的**小数下标**，而类别轴的 markArea
      //    只认整数索引 ⇒ ECharts 内部 `Cannot read properties of undefined (reading getRawIndex)`。
      //    改成整数 i，靠 1px 边框画出那根竖直小条（宽度≈一根 K 线）。
      xAxis: i, yAxis: pc,
      itemStyle: {
        color: up ? "rgba(248,81,73,.30)" : "rgba(63,185,80,.30)",
        borderColor: up ? "rgba(248,81,73,.75)" : "rgba(63,185,80,.75)",
        borderWidth: 1,
      },
      label: { show: false }, name: up ? "跳空高开" : "跳空低开",
    }, { xAxis: i, yAxis: op }]);
  }
  const MAX = maxN || 24;
  if (out.length > MAX) out.splice(0, out.length - MAX);
  return out;
}

function buildGapAreas(ohlc, dates, lookbackDays, minPct, maxN) {
  const out = [];
  if (!ohlc || ohlc.length < 2) return out;
  const n = ohlc.length;
  let from = Math.max(1, n - 250);      // 兜底：没有 dates 时退回"最近 250 根"
  if (Array.isArray(dates) && dates.length === n && n) {
    const cut = _ymdMinusDays(dates[n - 1], lookbackDays || 15);
    if (cut) {
      from = 1;
      for (let i = 0; i < n; i++) {
        if (String(dates[i]).slice(0, 10) >= cut) { from = Math.max(1, i); break; }
      }
    }
  }
  const MIN = (minPct == null) ? 0.003 : minPct;
  for (let i = from; i < n; i++) {
    const o = ohlc[i], pv = ohlc[i - 1];
    if (!o || !pv) continue;
    const lo = o[2], hi = o[3], plo = pv[2], phi = pv[3];
    let up = null, loB = 0, hiB = 0;
    if (phi > 0 && lo > phi && (lo - phi) / phi >= MIN) { up = true; loB = phi; hiB = lo; }
    else if (plo > 0 && hi < plo && (plo - hi) / plo >= MIN) { up = false; loB = hi; hiB = plo; }
    if (up === null) continue;
    let end = n - 1;
    for (let j = i + 1; j < n; j++) {
      const b = ohlc[j];
      if (!b) continue;
      if (up ? b[2] <= loB : b[3] >= hiB) { end = j; break; }   // 完全回补 ⇒ 色块到此为止
    }
    out.push([{
      xAxis: i, yAxis: loB,
      itemStyle: {
        color: up ? "rgba(248,81,73,.17)" : "rgba(63,185,80,.17)",
        borderColor: up ? "rgba(248,81,73,.8)" : "rgba(63,185,80,.8)",
        borderWidth: 1, borderType: "dashed",
      },
      name: up ? "↑缺口" : "↓缺口",
      // 小缺口（<1%）不写字，只留色块 —— 否则密集区一串标签互相压
      label: { show: (hiB - loB) / (loB || 1) >= 0.01, fontSize: 9,
               color: up ? "rgba(248,81,73,.9)" : "rgba(63,185,80,.9)" },
    }, { xAxis: end, yAxis: hiB }]);
  }
  const MAX = maxN || 24;
  if (out.length > MAX) out.splice(0, out.length - MAX);
  return out;
}

/* ===== 密集成交区（Volume Profile，2026-11-02 owner 实验） =====
   把每根 K 的成交量按它自己的 [low, high] **均摊**到价格分箱里，累计出"哪个价位带
   成交得最多"。这是筹码/成本分布的**描述性**工具（回答"套牢盘/成本带大概在哪"），
   ⚠️ **不是买卖信号** —— 本仓对技术形态的一贯口径是先验证再用，别直接当入场依据。

   口径（可复述）：
     · 窗口 = 最近 `lookback` 根（默认 250）；权重优先成交额，没有则成交量；
     · 分箱 = `bins` 个（默认 60），价格区间 = 窗口内 最低low ~ 最高high；
     · 每根量按 K 线价格区间与分箱的重叠比例均摊（一字板/零振幅全量给所在箱）；
     · POC = 量最大的箱（Point of Control，最密集价位）；
     · 密集区 = 连续 ≥1.5×平均箱量 的箱段；不足窗口总量 3% 且不含 POC 的丢掉，
       按累计量降序最多 3 段。
   返回 {zones:[{lo,hi,share,poc}], poc, lo, hi, bins, lookback}；数据不足返回 null。 */
/* 形态自动标注（2026-11-14，调研 TradingView「自动形态识别」后落地）。
   纯函数：输入 ECharts candlestick 数据 [open, close, low, high]，输出标记数组
   [{index, name, dir, side}]，dir ∈ bull/bear/neutral，side ∈ top/bottom（标记画柱顶/柱底）。
   只做**经典且判定无歧义**的五类：吞没、锤子、射击之星、十字星、孕线。
   ⚠️ 只标注不判买卖 —— 与 up30 等描述列同口径，不给交易信号。 */
function detectCandlePatterns(ohlc, startIdx = 0) {
  if (!Array.isArray(ohlc) || ohlc.length < 2) return [];
  const out = [];
  const EPS = 1e-9;   // 浮点容差：9.9-9.7=0.1999… 与 2×0.1=0.2 在 IEEE754 下不等价
  const b = (i) => {
    const c = ohlc[i];
    if (!c) return null;
    const o = +c[0], cl = +c[1], lo = +c[2], hi = +c[3];
    if (![o, cl, lo, hi].every(Number.isFinite)) return null;
    const body = Math.abs(cl - o);
    const range = hi - lo;
    if (range <= 0) return null;
    return { o, c: cl, l: lo, h: hi, body, range,
             upper: hi - Math.max(o, cl), lower: Math.min(o, cl) - lo, bull: cl >= o };
  };
  for (let i = Math.max(1, startIdx); i < ohlc.length; i++) {
    const a = b(i - 1), c = b(i);
    if (!a || !c) continue;
    // 十字星：实体极小（<10% 振幅）且上下影都有（排除锤子/射击之星的「一侧无影」）
    if (c.body / c.range < 0.1 && c.upper > c.body && c.lower > c.body) {
      out.push({ index: i, name: "十字星", dir: "neutral", side: "top" });
      continue;
    }
    // 锤子：长下影(≥2×实体)、短上影(≤0.5×实体) ⇒ 潜在见底
    if (c.lower + EPS >= 2 * c.body && c.upper <= 0.5 * c.body + EPS) {
      out.push({ index: i, name: "锤子", dir: "bull", side: "bottom" });
      continue;
    }
    // 射击之星：长上影(≥2×实体)、短下影(≤0.5×实体) ⇒ 潜在见顶
    if (c.upper + EPS >= 2 * c.body && c.lower <= 0.5 * c.body + EPS) {
      out.push({ index: i, name: "射击之星", dir: "bear", side: "top" });
      continue;
    }
    // 吞没：当前实体完全包住前一根实体，且方向相反
    if (!a.bull && c.bull && c.c >= a.o && c.o <= a.c) {
      out.push({ index: i, name: "阳吞没", dir: "bull", side: "bottom" });
      continue;
    }
    if (a.bull && !c.bull && c.o >= a.c && c.c <= a.o) {
      out.push({ index: i, name: "阴吞没", dir: "bear", side: "top" });
      continue;
    }
    // 孕线：当前实体完全在前一根实体之内，且前一根实体明显更大（≥2×）
    if (a.body + EPS >= 2 * c.body && Math.max(c.o, c.c) <= Math.max(a.o, a.c)
        && Math.min(c.o, c.c) >= Math.min(a.o, a.c)) {
      out.push({ index: i, name: "孕线", dir: a.bull ? "bear" : "bull",
                 side: a.bull ? "top" : "bottom" });
    }
  }
  return out;
}

function buildVolumeProfile(ohlc, weights, lookback, bins) {
  const n = Array.isArray(ohlc) ? ohlc.length : 0;
  const wn = Array.isArray(weights) ? weights.length : 0;
  const m = Math.min(n, wn);
  if (m < 20) return null;
  const LB = Math.max(20, Math.min(m, lookback || 250));
  const B = Math.max(12, Math.min(120, bins || 60));
  const start = m - LB;
  let lo = Infinity, hi = -Infinity, total = 0;
  for (let i = start; i < m; i++) {
    const o = ohlc[i];
    if (!o) continue;
    const l = Number(o[2]), h = Number(o[3]), w = Number(weights[i]);
    if (!isFinite(l) || !isFinite(h) || !(h >= l)) continue;
    lo = Math.min(lo, l);
    hi = Math.max(hi, h);
    if (isFinite(w) && w > 0) total += w;
  }
  if (!(hi > lo) || !(total > 0)) return null;
  const bw = (hi - lo) / B;
  const acc = new Array(B).fill(0);
  for (let i = start; i < m; i++) {
    const o = ohlc[i];
    if (!o) continue;
    const w = Number(weights[i]);
    if (!isFinite(w) || w <= 0) continue;
    const l = Number(o[2]), h = Number(o[3]);
    if (!isFinite(l) || !isFinite(h) || h < l) continue;
    let a = Math.floor((l - lo) / bw), b = Math.floor((h - lo) / bw);
    a = Math.max(0, Math.min(B - 1, a));
    b = Math.max(0, Math.min(B - 1, b));
    if (b < a) { const t = a; a = b; b = t; }
    if (a === b || h === l) { acc[a] += w; continue; }   // 一字板：全量给所在箱
    const span = h - l;
    for (let k = a; k <= b; k++) {
      const bLo = lo + k * bw, bHi = bLo + bw;
      const ov = Math.min(h, bHi) - Math.max(l, bLo);
      if (ov > 0) acc[k] += w * (ov / span);
    }
  }
  let pocK = 0;
  for (let k = 1; k < B; k++) if (acc[k] > acc[pocK]) pocK = k;
  const thr = (total / B) * 1.5;          // 平均箱量的 1.5 倍
  const runs = [];
  let cur = null;
  for (let k = 0; k < B; k++) {
    if (acc[k] >= thr) {
      if (!cur) cur = { k0: k, k1: k, vol: acc[k] };
      else { cur.k1 = k; cur.vol += acc[k]; }
    } else if (cur) { runs.push(cur); cur = null; }
  }
  if (cur) runs.push(cur);
  // POC 所在段周围都低于阈值时，单独成一段（POC 必须可见）
  if (!runs.some(r => pocK >= r.k0 && pocK <= r.k1)) runs.push({ k0: pocK, k1: pocK, vol: acc[pocK] });
  const zones = runs
    .filter(r => r.vol >= total * 0.03 || (pocK >= r.k0 && pocK <= r.k1))
    .sort((x, y) => y.vol - x.vol)
    .slice(0, 3)
    .map(r => ({
      lo: +(lo + r.k0 * bw).toFixed(3),
      hi: +(lo + (r.k1 + 1) * bw).toFixed(3),
      share: +(r.vol / Math.max(total, 1e-9) * 100).toFixed(1),
      poc: pocK >= r.k0 && pocK <= r.k1,
    }));
  // 全部箱的分布（2026-11-02：改成右侧横向直方图后，需要每一箱的占比，不再只要 3 段）
  const profile = acc.map((v, k) => ({
    lo: +(lo + k * bw).toFixed(3),
    hi: +(lo + (k + 1) * bw).toFixed(3),
    share: +(v / Math.max(total, 1e-9) * 100).toFixed(2),
    poc: k === pocK,
  }));
  return {
    zones: zones,
    profile: profile,
    poc: +(lo + (pocK + 0.5) * bw).toFixed(3),
    lo: +lo.toFixed(3), hi: +hi.toFixed(3),
    bins: B, lookback: LB,
  };
}

/* 密集成交区的**画法**（2026-11-02 改版，owner：「还是和缺口、画框冲突」）。
   ❌ 旧版：满宽半透明色带 —— 和缺口的红/绿块、自画框的蓝框都是"矩形叠矩形"，5 分钟线
      上三者一叠就是一团糊色，靠色相/线型根本分不开。
   ✅ 新版：**贴在主图右边缘外侧的横向量价直方图**（专业软件同款）——
      · 画在 grid 右侧留白里（`grid.right` 临时加宽），**完全不压 K 线/缺口/画框**；
      · 每根横条 = 一个价格箱的成交量占比，越长越密集；POC 那根最亮；
      · 用 ECharts `custom` series：数据坐标→像素由它换算，缩放/重绘自动跟随；
      · POC 价位另画一条紫色点线（全宽，1px，不构成色块）。
   `marginPx` = 右侧留白宽度（与 grid.right 同值），`maxBarPx` = 最长横条像素。 */
function _vpSeriesOption(profile, marginPx, maxBarPx, xAxisIndex) {
  if (!Array.isArray(profile) || !profile.length) return null;
  const maxShare = profile.reduce((m, b) => Math.max(m, Number(b.share) || 0), 0) || 1;
  return {
    name: "密集区", type: "custom", xAxisIndex: (xAxisIndex == null ? 0 : xAxisIndex),
    yAxisIndex: 0, clip: false, silent: true, z: 6, animation: false,
    /* 每个数据项 = [x=0, lo, hi, share, poc]。x 只用占位（画的位置由 marginPx 决定），
       ⚠️ 必须挂在**不参与 dataZoom 的隐藏 x 轴**上：挂在主 x 轴上时，dataZoom 的
       filter 模式会按 x 值过滤数据，缩放到别处这段直方图就整条消失（实测坑）。 */
    data: profile.map(b => [0, b.lo, b.hi, b.share, b.poc ? 1 : 0]),
    renderItem: (params, api) => {
      const lo = api.value(1), hi = api.value(2), sh = api.value(3), isPoc = api.value(4);
      const yA = api.coord([0, hi])[1];
      const yB = api.coord([0, lo])[1];
      const h = Math.max(1, Math.abs(yB - yA) - 0.6);
      const x0 = api.getWidth() - marginPx;
      const w = Math.max(1, (sh / maxShare) * maxBarPx);
      return {
        type: "rect",
        shape: { x: x0, y: Math.min(yA, yB), width: w, height: h },
        style: { fill: isPoc ? "rgba(190,160,255,.88)" : "rgba(163,113,247,.45)" },
      };
    },
  };
}

/* 密集成交区开关（2026-11-02 owner 实验）——
   按钮切换（不是勾选框）：开了才在 K 线主图 / 多窗口每一格画色带，默认**关闭**。
   ⚠️ 状态**落 localStorage**：独立原生窗口是另一个 JS 上下文，不持久化的话主窗口开了、
      看盘窗还是默认关（owner 2026-11-02 实报「多窗口没显示密集区」就是这条）。
      同时 `mwEnterWindowMode(codes, {vp})` 会把当前状态随开窗一起传过去（origin 不同时的兜底）。 */
// 换 key（v2）：旧 key 里可能残留 "0"（早期默认关时点到过），会导致"默认显示"不生效
const VP_LS_KEY = "mwVolumeProfileOn2";
/* 2026-11-02 owner：「多窗口显示密集成交区默认显示」⇒ **默认开**（没存过就是 true；
   只有显式点按钮关掉过的那台机器才是 false）。localStorage 不可用（file:// 受限）也按 true 走。 */
let _vpOn = (() => {
  try {
    const v = localStorage.getItem(VP_LS_KEY);
    return v === null ? true : v === "1";
  } catch (e) { return true; }
})();
function _mwWindowOpen() {
  const w = document.getElementById("multiWatchWin");
  return !!(w && w.style.display !== "none");
}
/* 2026-11-11：「缺口 / 买卖点」勾选框变化 → 单图 + 多窗口一起重绘（多窗口跟随同一开关） */
function chartToggleChanged() {
  try { if (stockChartInst && stockChartData) renderStockChart(false); } catch (e) { /* 忽略 */ }
  try { _mwKickTick(); } catch (e) { /* 忽略 */ }
}
function _vpSyncButtons() {
  ["vpBtn", "mwVpBtn"].forEach(id => {
    const b = document.getElementById(id);
    if (!b) return;
    b.classList.toggle("primary", _vpOn);
    b.textContent = _vpOn ? "◫ 密集区 开" : "◫ 密集区";
  });
}
/* 后端复用已开着的看盘窗时（`open_multi_window` → reused），窗口不会再走 loaded 事件，
   由它 evaluate_js 调本函数把开关状态同步过去。 */
function _mwApplyOpts(opts) {
  if (!opts || typeof opts.vp !== "boolean") return;
  _vpOn = opts.vp;
  try { localStorage.setItem(VP_LS_KEY, _vpOn ? "1" : "0"); } catch (e) { /* 忽略 */ }
  _vpSyncButtons();
  try { _mwKickTick(); } catch (e) { /* 忽略 */ }
}
function toggleVolumeProfile() {
  // 入口有两个：K 线弹窗工具栏 与 多窗口标题栏（同一状态）。两边都没开时只提示不动作。
  const hasChart = !!stockChartInst && !!stockChartData;
  const mwOpen = _mwWindowOpen();
  if (!hasChart && !mwOpen) { _paToast("先打开一张 K 线图或多窗口看盘", "err"); return; }
  _vpOn = !_vpOn;
  try { localStorage.setItem(VP_LS_KEY, _vpOn ? "1" : "0"); } catch (e) { /* 隐私模式忽略 */ }
  _vpSyncButtons();
  if (hasChart) renderStockChart(false);
  // 多窗口每一格也要立刻跟着开/关（`_mwKickTick` 自带"窗口没开就返回"）
  if (mwOpen) { try { _mwKickTick(); } catch (e) { /* 忽略 */ } }
}

/* ---- 缺口色块：点击隐藏 / 再点恢复（2026-10-28 owner）----
   5 分钟图上的缺口会挡视线。点一下色块 → 隐藏；再点同一处 → 恢复。
   ⚠️ 隐藏**不是彻底消失**：留一条极淡的点线轮廓（否则就再也点不到它了）。
   隐藏态只在本页内存里（不落盘），按 `code|period` 分作用域 —— 换票/换周期互不影响。 */
let _gapRects = [];                       // 当前这一帧的缺口矩形（点击命中用）
const _gapHiddenMap = new Map();          // `${code}|${period}` -> Set(gapKey)

function _gapScope() {
  return `${String(stockChartCode || "").split("_")[0]}|${stockChartPeriod}`;
}
function _gapHiddenSet() {
  const k = _gapScope();
  if (!_gapHiddenMap.has(k)) _gapHiddenMap.set(k, new Set());
  return _gapHiddenMap.get(k);
}

/* 给缺口矩形打上稳定 key（日期+起点索引）、登记到命中表，隐藏态则改成淡点线轮廓。
   `kind`: "g" = 真缺口（区间不重叠）/ "o" = 跳空开盘（昨收→今开）。 */
function _gapTagAndFilter(areas, dates, kind) {
  const out = [];
  const hid = _gapHiddenSet();
  (areas || []).forEach(a => {
    if (!a || a.length < 2) return;
    const i0 = Math.round(Number(a[0].xAxis));
    const i1 = Math.round(Number(a[1].xAxis));
    const y0 = Number(a[0].yAxis), y1 = Number(a[1].yAxis);
    if (!isFinite(i0) || !isFinite(i1) || !isFinite(y0) || !isFinite(y1)) return;
    // 防御：ECharts 类别轴的 markArea 只接受整数索引；任何 builder 传了小数/字符串，
    // 内部 getRawIndex 都会抛 TypeError。这里统一写回整数。
    try { a[0].xAxis = i0; a[1].xAxis = i1; } catch (e) { /* 忽略 */ }
    const d = String((dates || [])[i0] || i0).slice(0, 10);
    const key = `${kind}|${d}|${i0}|${i1}`;
    _gapRects.push({ key: key, i0: i0, i1: Math.max(i0, i1),
                     lo: Math.min(y0, y1), hi: Math.max(y0, y1) });
    // 2026-10-28 owner：点一下要**真的消失**（上一版留了淡点线轮廓，看着像没生效）。
    // rect 已经登记在上面了 ⇒ 再点同一个位置照样能恢复；另外 toolbar 有「👁 缺口(n)」一键恢复。
    if (hid.has(key)) return;          // forEach 里不能 continue
    out.push(a);
  });
  return out;
}

/* 一键恢复本票本周期被点掉的缺口（toolbar 的「👁 缺口(n)」）。
   为什么要这个按钮：缺口点掉后是**真的消失**，光靠"再点同一位置"没人记得住点哪儿。 */
function restoreHiddenGaps() {
  const set = _gapHiddenSet();
  if (!set.size) return;
  set.clear();
  if (stockChartInst) renderStockChart(false);
  _paToast("已恢复显示全部缺口");
}

function _gapSyncButton() {
  const b = document.getElementById("paGapBtn");
  if (!b) return;
  const n = _gapHiddenSet().size;
  b.style.display = n ? "" : "none";
  b.textContent = `👁 缺口(${n})`;
}

/* ---- 右键 = 对「我画的框」和「缺口」的唯一操作入口（2026-10-28 owner）----
   命中画框 → 删除这个画框；命中缺口 → 隐藏 / 恢复这个缺口。
   **左键不再做这些**：拖动/双击/缩放之后松手也会冒一个 click，左键切换容易误触发。
   没命中任何东西时不拦截，浏览器默认右键菜单照旧。 */
function _paCtxMenu(ev, items) {
  const old = document.getElementById("paCtxMenu");
  if (old) old.remove();
  const m = document.createElement("div");
  m.id = "paCtxMenu";
  m.style.cssText = "position:fixed;z-index:2147483001;background:#161b22;"
    + "border:1px solid #30363d;border-radius:6px;padding:4px 0;font-size:12px;"
    + "color:#c9d1d9;box-shadow:0 8px 24px rgba(0,0,0,.6);user-select:none;min-width:170px";
  items.forEach(it => {
    const d = document.createElement("div");
    d.textContent = it.label;
    d.style.cssText = "padding:6px 12px;cursor:pointer;white-space:nowrap";
    d.onmouseenter = () => { d.style.background = "#21262d"; };
    d.onmouseleave = () => { d.style.background = ""; };
    d.onclick = (e2) => { e2.stopPropagation(); m.remove(); try { it.run(); } catch (e3) { /* 忽略 */ } };
    m.appendChild(d);
  });
  document.body.appendChild(m);
  const r = m.getBoundingClientRect();
  m.style.left = Math.min(ev.clientX, window.innerWidth - r.width - 6) + "px";
  m.style.top = Math.min(ev.clientY, window.innerHeight - r.height - 6) + "px";
  setTimeout(() => {
    document.addEventListener("click", function _close(e2) {
      if (!m.contains(e2.target)) { m.remove(); document.removeEventListener("click", _close, true); }
    }, true);
  }, 0);
}

(function _installChartContextMenu() {
  if (window.__paCtxInstalled) return;
  window.__paCtxInstalled = true;
  document.addEventListener("contextmenu", (ev) => {
    try {
      const el = document.getElementById("stockChart");
      if (!el || !stockChartInst || !stockChartCode) return;
      if (!(el === ev.target || el.contains(ev.target))) return;
      if (_paDrawMode) return;                       // 画框模式下不抢右键
      const r = el.getBoundingClientRect();
      const pt = _paPixToData(ev.clientX - r.left, ev.clientY - r.top);
      const xi = pt.x, yv = pt.y;
      if (!isFinite(xi) || !isFinite(yv)) return;    // 换算不出来就不抢
      // 画框优先（框画在缺口之上）
      const box = (_paBoxRects || []).find(g =>
        xi >= g.i0 - 0.5 && xi <= g.i1 + 0.5 && yv >= g.lo && yv <= g.hi);
      const gap = (_gapRects || []).find(g =>
        xi >= g.i0 - 0.6 && xi <= g.i1 + 0.6 && yv >= g.lo && yv <= g.hi);
      if (!box && !gap) return;                      // 没命中 → 保留默认右键菜单
      ev.preventDefault();
      ev.stopPropagation();
      if (box) {
        _paCtxMenu(ev, [{
          label: "✏️ 修改上下沿",
          run: () => openPaBoxDialog(box.id),
        }, {
          label: "🗑 删除这个画框",
          run: async () => {
            try {
              await apiCall("delete_price_alert", stockChartCode, box.id);
              await loadPriceAlerts(stockChartCode);
              _mwSyncBoxesNow();             // 立刻同步到多窗口
              if (stockChartInst) renderStockChart(false);
              _paToast("已删除该画框");
            } catch (e) { _paToast("删除画框失败：" + (e && e.message ? e.message : e), "err"); }
          },
        }]);
        return;
      }
      const hidden = _gapHiddenSet().has(gap.key);
      _paCtxMenu(ev, hidden
        ? [{
          label: "👁 恢复这个缺口",
          run: () => {
            _gapHiddenSet().delete(gap.key);
            if (stockChartInst) renderStockChart(false);
            _paToast("已恢复该缺口");
          },
        }]
        : [{
          label: "🚫 隐藏这个缺口",
          run: () => {
            _gapHiddenSet().add(gap.key);
            if (stockChartInst) renderStockChart(false);
            _paToast("已隐藏该缺口（右键同一处可恢复，或点工具栏「👁 缺口(n)」）");
          },
        }]);
    } catch (e) { /* 右键失败不该影响看盘 */ }
  }, true);
})();

/* 画框/缺口的提示必须显示在**弹窗之上**：
   `#status` 在顶栏，K 线弹窗一开就被遮罩挡在后面 —— 早年所有提示都写在那里，
   用户看到的就是"点了没反应、状态栏也没字"（2026-10-28 实报）。 */
const PA_UI_BUILD = "20261030a";     // 用于确认页面上跑的是新版 app.js
let _paToastTimer = null;
function _paToast(msg, kind) {
  try {
    let d = document.getElementById("paToast");
    if (d) d.remove();
    d = document.createElement("div");
    d.id = "paToast";
    const bg = kind === "err" ? "#8b1d1d" : "#1f6feb";
    d.style.cssText = "position:fixed;left:50%;top:64px;transform:translateX(-50%);"
      + "z-index:2147483000;max-width:72vw;white-space:pre-wrap;line-height:1.5;"
      + `background:${bg};color:#fff;font-size:13px;padding:8px 16px;border-radius:8px;`
      + "box-shadow:0 10px 30px rgba(0,0,0,.55);pointer-events:none";
    d.textContent = String(msg || "");
    document.body.appendChild(d);
    if (_paToastTimer) clearTimeout(_paToastTimer);
    _paToastTimer = setTimeout(() => { d.remove(); _paToastTimer = null; },
                               kind === "err" ? 9000 : 4200);
  } catch (e) { /* 提示失败不影响功能 */ }
}

/* 读本票的画框（K 线打开/存删框后调用）。 */
async function loadPriceAlerts(code) {
  const c = String(code || "").split("_")[0];
  if (!c) { priceAlerts = []; priceAlertsCode = null; return; }
  if (priceAlertsCode !== c) _paHiddenBoxes.clear();   // 换票：隐藏态跟着清
  try {
    const r = await apiCall("load_price_alerts", c);
    priceAlerts = ((r && r.items && r.items[c]) || []).slice();
    priceAlertsCode = c;
  } catch (e) { priceAlerts = []; }
  _paSyncButtons();
}

/* 「🗑 全部框(n)」按钮：没框就隐藏。 */
function _paSyncButtons() {
  const b = document.getElementById("paClearBtn");
  if (!b) return;
  const n = (priceAlerts || []).length;
  b.style.display = n ? "" : "none";
  b.textContent = `🗑 全部框(${n})`;
}

/* 当前图最后一根的收盘价：画框时一起存，后端用它判「穿越」
   （框整个画在现价上方/下方时不会一画上去就误报）。 */
function _paCurrentPrice() {
  try {
    const p = (stockChartData && stockChartData.period_data
      && stockChartData.period_data[stockChartPeriod]) || {};
    if (p.last_close != null) {
      const c0 = Number(p.last_close);
      if (isFinite(c0) && c0 > 0) return c0;
    }
    const o = p.ohlc || [];
    if (o.length) {
      const last = o[o.length - 1];
      const c = Array.isArray(last) ? Number(last[1]) : Number(last && last.close);
      if (isFinite(c) && c > 0) return c;
    }
  } catch (e) { /* 忽略 */ }
  return null;
}

/* 已保存的框 → markArea（画在 K 线主图上）。
   ⚠️ **必须和缺口一眼分得开**（owner 2026-10-28 明确要求）：
     · 缺口   = 红/绿填充 + **虚线细边**（1px dashed）
     · 我的框 = **蓝色实线粗边**（2px solid）+ 几乎透明的底 + 带底色的标签 pill（📌 29.50~30.90）
   触发后边框转红（上破）/ 绿（下破），标签加 ✓；两边都触发 = 灰。
   同时登记 `_paBoxRects` 供"点击框 → 删除"命中用。
   x0/x1 存的是画框时那两根 K 线的**完整时间串**；老数据只有日期也能按前缀兜底。 */
/* 标记坐标消毒（2026-10-28）：markLine/markArea 里只要有一条 `yAxis/xAxis` 不是有限数，
   ECharts 内部的 marker 坐标换算就可能抛 `Cannot read properties of undefined (reading getRawIndex)`。
   进图前统一过滤——宁可不画那条线，也不能让整张图报错。 */
function _finiteLineItem(it) {
  if (!it) return false;
  if (it.yAxis != null && !isFinite(Number(it.yAxis))) return false;
  if (it.xAxis != null && !isFinite(Number(it.xAxis))) return false;
  return true;
}
function _finiteAreaPair(a) {
  if (!Array.isArray(a) || a.length < 2) return false;
  return a.every(p => p
    && (p.xAxis == null || isFinite(Number(p.xAxis)))
    && (p.yAxis == null || isFinite(Number(p.yAxis))));
}

let _paBoxRects = [];
// 对象树里点「👁」隐藏的画框 id（只在本页内存，不落盘；换票时清空）
const _paHiddenBoxes = new Set();

/* 画框外观（2026-10-28 owner：「实线太丑」）——改成**细虚线 + 自上而下渐隐的淡填充 + 圆角标签**：
   · 与缺口仍一眼可分：缺口是**红/绿实心块**，画框是**蓝色细虚线 + 淡渐变**；
   · 不再用 2px 实线（压 K 线、显硬）。触发后只换色相，线型保持纤细。 */
function _paRgba(hex, a) {
  const m = String(hex || "").replace("#", "");
  if (m.length !== 6) return `rgba(88,166,255,${a})`;
  const r = parseInt(m.slice(0, 2), 16), g = parseInt(m.slice(2, 4), 16), b = parseInt(m.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${a})`;
}
function _paBoxStyle(color, small) {
  return {
    color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1,
      colorStops: [{ offset: 0, color: _paRgba(color, small ? 0.08 : 0.11) },
                   { offset: 1, color: _paRgba(color, 0.015) }] },
    borderColor: _paRgba(color, 0.5), borderWidth: 1, borderType: "dashed",
  };
}
function _paBoxLabel(color, text, small) {
  return {
    show: true, position: "insideTopLeft", fontSize: small ? 8 : 10,
    color: _paRgba(color, 0.95), backgroundColor: "rgba(13,17,23,.9)",
    borderColor: _paRgba(color, 0.45), borderWidth: 1,
    borderRadius: small ? 7 : 9, padding: small ? [1, 4] : [2, 7],
    fontWeight: "bold", formatter: text,
  };
}

function _paDateIdx(dates, d, pickLast) {
  if (!d || !dates.length) return null;
  const k = dates.indexOf(d);
  if (k >= 0) return k;
  const pre = String(d).slice(0, 10);
  let first = -1, last = -1;
  for (let i = 0; i < dates.length; i++) {
    if (String(dates[i]).slice(0, 10) === pre) { if (first < 0) first = i; last = i; }
  }
  return pickLast ? (last >= 0 ? last : null) : (first >= 0 ? first : null);
}

function _paBoxAreas() {
  _paBoxRects = [];
  try {
    if (!Array.isArray(priceAlerts) || !priceAlerts.length) return [];
    const cur = String(stockChartCode || "").split("_")[0];
    if (!cur || (priceAlertsCode && priceAlertsCode !== cur)) return [];
    const pd = (stockChartData && stockChartData.period_data
      && stockChartData.period_data[stockChartPeriod]) || {};
    const dates = pd.dates || [];
    const n = dates.length;
    if (!n) return [];
    const out = [];
    priceAlerts.filter(a => a && a.kind === "box").forEach(a => {
      if (_paHiddenBoxes.has(String(a.id))) return;   // 对象树里被「👁 隐藏」——不画
      const up = Number(a.upper), dn = Number(a.lower);
      if (!isFinite(up) || !isFinite(dn) || up <= 0 || dn <= 0) return;   // 坏数据直接跳过
      const iA = _paDateIdx(dates, a.x0, false);
      const iB = _paDateIdx(dates, a.x1, true);
      const i0 = Math.max(0, Math.min(n - 1, (iA != null ? iA : 0)));
      const i1 = Math.max(0, Math.min(n - 1, (iB != null ? iB : n - 1)));
      const xs = Math.min(i0, i1), xe = Math.max(i0, i1);
      const lo = Math.min(up, dn), hi = Math.max(up, dn);
      _paBoxRects.push({ id: a.id, i0: xs, i1: xe, lo: lo, hi: hi });
      // 2026-10-28 owner：穿越可以反复报 ⇒ 标签显示**累计次数**，"✓"会被误读成"报完了"
      const upN = Number(a.up_n || 0), dnN = Number(a.down_n || 0);
      const upDone = upN > 0, dnDone = dnN > 0;
      const col = (upDone && dnDone) ? "#8b949e" : (upDone ? "#f85149" : (dnDone ? "#3fb950" : "#58a6ff"));
      const tag = (upDone ? `上破×${upN} ` : "") + (dnDone ? `下破×${dnN} ` : "");
      out.push([
        // ⚠️ xAxis 必须用**数字索引**（与缺口同一套）。类别轴上传日期字符串时，
        //    ECharts 解析 rawIndex 会抛 `Cannot read properties of undefined (reading getRawIndex)`
        //    —— 2026-10-28 实报，就是这条。
        {
          xAxis: xs, yAxis: hi,
          itemStyle: _paBoxStyle(col, false),
          label: _paBoxLabel(col, `📌 ${tag}${fmt(dn, 2)} ~ ${fmt(up, 2)}`, false),
        },
        { xAxis: xe, yAxis: lo },
      ]);
    });
    return out;
  } catch (e) {
    return [];            // 画框出错绝不能拖垮整张 K 线
  }
}

/* ---- 对象树（2026-11-14 owner：TradingView「对象树」落地）----
   把当前票的用户画对象（画框提醒）拍平成清单，供「🗂 对象」面板逐条管理：
   👁 隐藏 / 🗑 删除 / 点标签改上下沿。纯函数，不含 DOM，node 单测直接跑。
   口径：只收 kind==="box"；坏价跳过；triggered = 上破或下破任一边次数>0；未触发排前。 */
function buildBoxTree(priceAlerts) {
  const boxes = [];
  (Array.isArray(priceAlerts) ? priceAlerts : []).forEach((a, i) => {
    if (!a || a.kind !== "box") return;
    const up = Number(a.upper), dn = Number(a.lower);
    if (!isFinite(up) || !isFinite(dn) || up <= 0 || dn <= 0) return;
    const upN = Math.max(0, Number(a.up_n) || 0);
    const dnN = Math.max(0, Number(a.down_n) || 0);
    boxes.push({
      id: a.id != null ? String(a.id) : `_auto_${i}`,
      upper: +up.toFixed(3), lower: +dn.toFixed(3),
      upN, dnN,
      triggered: upN > 0 || dnN > 0,
      tag: (upN > 0 ? `上破×${upN} ` : "") + (dnN > 0 ? `下破×${dnN} ` : ""),
    });
  });
  boxes.sort((x, y) => (x.triggered === y.triggered ? x.lower - y.lower : (x.triggered ? 1 : -1)));
  return boxes;
}

/* 「🗂 对象」面板：开/关切换。 */
function toggleObjTree() {
  const p = document.getElementById("paObjTree");
  if (p) { p.remove(); return; }
  _renderObjTree();
}
function _renderObjTree() {
  const old = document.getElementById("paObjTree");
  if (old) old.remove();
  const boxes = buildBoxTree(priceAlerts);
  const hiddenN = _paHiddenBoxes.size;
  const p = document.createElement("div");
  p.id = "paObjTree";
  p.style.cssText = "position:fixed;right:10px;top:96px;z-index:2147483000;width:288px;"
    + "background:#161b22;border:1px solid #30363d;border-radius:8px;padding:8px;"
    + "box-shadow:0 8px 24px rgba(0,0,0,.6);color:#c9d1d9;font-size:12px;"
    + "max-height:70vh;overflow:auto;user-select:none";
  const hd = document.createElement("div");
  hd.style.cssText = "display:flex;justify-content:space-between;align-items:center;margin-bottom:6px";
  const ttl = document.createElement("b");
  ttl.textContent = `对象树 · 画框 ${boxes.length}${hiddenN ? `（隐藏 ${hiddenN}）` : ""}`;
  const cls = document.createElement("button");
  cls.textContent = "✕";
  cls.title = "关闭";
  cls.style.cssText = "background:none;border:none;color:#8b949e;cursor:pointer;font-size:13px";
  cls.onclick = () => p.remove();
  hd.appendChild(ttl); hd.appendChild(cls);
  p.appendChild(hd);
  if (!boxes.length) {
    const em = document.createElement("div");
    em.setAttribute("class", "cell-dim");
    em.textContent = "本票没有画框。点工具栏「⌨ 设框」画一个。";
    p.appendChild(em);
  } else {
    boxes.forEach(b => {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;align-items:center;gap:6px;padding:4px 2px;"
        + "border-bottom:1px solid rgba(48,54,61,.6)";
      const hid = _paHiddenBoxes.has(b.id);
      const eye = document.createElement("button");
      eye.textContent = hid ? "🙈" : "👁";
      eye.title = hid ? "显示这个框" : "隐藏这个框（只隐藏不删除，可再点回来）";
      eye.style.cssText = "background:none;border:none;cursor:pointer;font-size:13px;flex:0 0 auto;padding:0";
      eye.onclick = () => _paToggleBoxHide(b.id);
      const lbl = document.createElement("div");
      lbl.style.cssText = `flex:1 1 auto;cursor:pointer;min-width:0;${hid ? "opacity:.45" : ""}`;
      lbl.innerHTML = `<span style="font-family:var(--mono,monospace)">📌 ${b.tag}${fmt(b.lower, 2)} ~ ${fmt(b.upper, 2)}</span>`;
      lbl.title = "点击修改上下沿";
      lbl.onclick = () => { p.remove(); openPaBoxDialog(b.id); };
      const del = document.createElement("button");
      del.textContent = "🗑";
      del.title = "删除这个框";
      del.style.cssText = "background:none;border:none;cursor:pointer;font-size:13px;flex:0 0 auto;padding:0";
      del.onclick = async () => {
        try {
          await apiCall("delete_price_alert", stockChartCode, b.id);
          _paHiddenBoxes.delete(b.id);
          await loadPriceAlerts(stockChartCode);
          if (stockChartInst) renderStockChart(false);
          _renderObjTree();
        } catch (e) { _paToast("删除失败：" + (e && e.message ? e.message : e), "err"); }
      };
      row.appendChild(eye); row.appendChild(lbl); row.appendChild(del);
      p.appendChild(row);
    });
  }
  document.body.appendChild(p);
}
function _paToggleBoxHide(id) {
  const k = String(id);
  if (_paHiddenBoxes.has(k)) _paHiddenBoxes.delete(k);
  else _paHiddenBoxes.add(k);
  if (stockChartInst) renderStockChart(false);
  _renderObjTree();
}

/* ---- 画框模式（2026-10-28 owner）：点工具栏「▭ 画框」→ 在图上按住拖一个矩形 ----
   ⚠️ 拖拽期间 ECharts 的 dataZoom 平移会抢鼠标 ⇒ 用一个**透明覆盖层**盖在图上收事件，
   画完就撤掉；矩形预览也用 DOM div（不走 ECharts graphic，简单且不会污染 setOption）。 */
/* ---- 输入价格设框（2026-10-28 owner：手拖不准，改成直接填两个价格）----
   上沿=向上突破提醒、下沿=向下跌破提醒；x 区间不填 ⇒ 框铺满可见区（**价位**才是重点）。
   拖拽画框保留为备选（工具栏「✏️ 拖框」）。 */
function openPaBoxDialog(boxId) {
  try {
    if (!stockChartCode) { _paToast("先打开一张 K 线再设框", "err"); return; }
    const old = document.getElementById("paBoxDlg");
    if (old) old.remove();
    const cur = _paCurrentPrice();
    const base = (cur && isFinite(cur) && cur > 0) ? cur : 10;
    /* 目标框（2026-10-28 owner：「更改了画框上下区间，多窗口没同步」）：
       原来再设一次只是**又加了一个框**，旧的还在 ⇒ 看着像没更新。
       现在：带 boxId（右键「修改」）或本票**只有一个框**时 = **原地修改**；
       没有框 / 有多个框且没指定 = 新建。 */
    const _boxes = (priceAlerts || []).filter(a => a && a.kind === "box");
    const target = boxId
      ? (_boxes.find(a => a.id === boxId) || null)
      : (_boxes.length === 1 ? _boxes[0] : null);
    const up0 = target ? Number(target.upper) : +(base * 1.02).toFixed(2);
    const dn0 = target ? Number(target.lower) : +(base * 0.98).toFixed(2);
    const inp = "width:104px;background:#0d1117;color:#e6edf3;border:1px solid #30363d;"
      + "border-radius:4px;padding:4px 6px;font-family:var(--mono,monospace);font-size:13px";
    const d = document.createElement("div");
    d.id = "paBoxDlg";
    d.style.cssText = "position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);"
      + "z-index:2147483002;background:#161b22;border:1px solid #58a6ff;border-radius:10px;"
      + "padding:14px 16px;box-shadow:0 16px 48px rgba(0,0,0,.7);font-size:13px;"
      + "color:#c9d1d9;min-width:280px";
    d.innerHTML = `
      <div style="font-weight:700;margin-bottom:10px">${target ? "✏️ 修改画框" : "⌨ 新建画框"}
        <span class="cell-dim" style="font-weight:400;font-size:11px">${esc(stockChartCode)}</span></div>
      <label style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px">
        <span>上沿（上破提醒）</span>
        <input id="paUp" type="number" step="0.01" value="${up0}" style="${inp}">
      </label>
      <label style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">
        <span>下沿（下破提醒）</span>
        <input id="paDn" type="number" step="0.01" value="${dn0}" style="${inp}">
      </label>
      <div class="cell-dim" style="font-size:11px;margin-bottom:12px">
        现价 ${cur != null ? fmt(cur, 2) : "—"} · 上穿/跌破都会提醒，来回穿**每次都报**（飞书 + 响铃）
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px">
        <button class="mini-btn" id="paBoxCancel">取消</button>
        <button class="mini-btn primary" id="paBoxOk">确定</button>
      </div>`;
    document.body.appendChild(d);
    const upEl = d.querySelector("#paUp"), dnEl = d.querySelector("#paDn");
    try { upEl.focus(); upEl.select(); } catch (e) { /* 忽略 */ }
    const close = () => d.remove();
    const submit = async () => {
      const up = Number(upEl.value), dn = Number(dnEl.value);
      if (!isFinite(up) || !isFinite(dn) || up <= 0 || dn <= 0) {
        _paToast("价格要填大于 0 的数字", "err"); return;
      }
      if (up <= dn) { _paToast(`上沿（${fmt(up, 2)}）必须大于下沿（${fmt(dn, 2)}）`, "err"); return; }
      try {
        const r = target
          ? await apiCall("update_price_box", stockChartCode, target.id, up, dn, _paCurrentPrice())
          : await apiCall("save_price_box", stockChartCode, up, dn, null, null, _paCurrentPrice());
        if (!r || !r.ok) {
          _paToast("保存失败：" + ((r && r.error) || "后端没返回 ok") + "（改框需重启过 gui.py）", "err");
          return;
        }
      } catch (e) {
        _paToast("保存失败：" + (e && e.message ? e.message : e)
          + "（若提示后端方法不可用 ⇒ 需要重启 gui.py）", "err");
        return;
      }
      close();
      _paToast(`✅ ${target ? "已修改画框" : "已设画框"} ${fmt(dn, 2)} ~ ${fmt(up, 2)}：`
        + `上破上沿 / 下破下沿 都会提醒`);
      await loadPriceAlerts(stockChartCode);
      _mwSyncBoxesNow();                 // 立刻同步到多窗口
      if (stockChartInst) renderStockChart(false);
    };
    d.querySelector("#paBoxCancel").onclick = close;
    d.querySelector("#paBoxOk").onclick = submit;
    d.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.stopPropagation(); close(); }
      if (e.key === "Enter") { e.preventDefault(); submit(); }
    });
  } catch (e) {
    _paToast("打开设框面板失败：" + (e && e.message ? e.message : e), "err");
  }
}

let _paDrawMode = false;
let _paRectEl = null, _paStart = null, _paHintEl = null, _paChartRect = null;

/* 2026-10-28 修（owner 报"画框没成功"）：上一版在图上盖了一层**透明 fixed 覆盖层**收鼠标，
   一旦那层没被正确移除（尺寸取到 0 / 事件没走到），它会把之后**所有点击**吞掉 ——
   连缺口也点不动。现在改成：
     · 不再有覆盖层；直接在 `#stockChart` 的**捕获阶段**拦 pointerdown（先于 ECharts，
       所以拖拽不会触发 dataZoom 平移），pointermove/up 挂 window；
     · 矩形预览是 body 下的 fixed div，不受弹窗裁剪影响；
     · 顶部有蓝色提示条，模式开没开一眼能看见；Esc / 再点按钮都能退出。 */
function togglePaDraw() {
  try {
    if (!stockChartCode) { _paToast("先打开一张 K 线再画框", "err"); return; }
    if (_paDrawMode) _paExitDraw(); else _paEnterDraw();
  } catch (e) {
    _paToast("画框按钮出错：" + ((e && (e.message || e)) || "未知"), "err");
  }
}

function _paEnterDraw() {
  const host = document.getElementById("stockChart");
  if (!host || !stockChartInst) { _paToast("K 线还没画出来，稍等一下再点", "err"); return; }
  const r = host.getBoundingClientRect();
  if (!r.width || !r.height) { _paToast("图表区域尺寸为 0，切个页签再回来试试", "err"); return; }
  _paDrawMode = true;
  _paChartRect = r;
  const btn = document.getElementById("paDrawBtn");
  if (btn) { btn.classList.add("primary"); btn.textContent = "▭ 画框中…"; }
  const hint = document.createElement("div");
  hint.style.cssText = "position:fixed;z-index:9500;background:#1f6feb;color:#fff;font-size:12px;"
    + "padding:4px 10px;border-radius:0 0 8px 0;pointer-events:none;"
    + "box-shadow:0 2px 8px rgba(0,0,0,.4);white-space:nowrap";
  hint.textContent = "画框模式：在图上按住拖一个矩形（Esc 取消）";
  hint.style.left = r.left + "px";
  hint.style.top = (r.top - 2) + "px";
  document.body.appendChild(hint);
  _paHintEl = hint;
  host.addEventListener("pointerdown", _paOnDown, true);   // 捕获：拦在 ECharts 之前
  window.addEventListener("pointermove", _paOnMove, true);
  window.addEventListener("pointerup", _paOnUp, true);
  _paToast(`画框模式已开 · ui ${PA_UI_BUILD} · 按住拖一个矩形，或点第一角再点对角（Esc 取消）`);
}

function _paExitDraw() {
  _paDrawMode = false;
  _paStart = null;
  if (_paRectEl) { _paRectEl.remove(); _paRectEl = null; }
  if (_paHintEl) { _paHintEl.remove(); _paHintEl = null; }
  const host = document.getElementById("stockChart");
  if (host) host.removeEventListener("pointerdown", _paOnDown, true);
  window.removeEventListener("pointermove", _paOnMove, true);
  window.removeEventListener("pointerup", _paOnUp, true);
  const btn = document.getElementById("paDrawBtn");
  if (btn) { btn.classList.remove("primary"); btn.textContent = "▭ 画框"; }
}

function _paPointInChart(ev) {
  const host = document.getElementById("stockChart");
  if (!host) return null;
  const r = host.getBoundingClientRect();
  if (ev.clientX < r.left || ev.clientX > r.right
      || ev.clientY < r.top || ev.clientY > r.bottom) return null;
  _paChartRect = r;
  return { x: ev.clientX - r.left, y: ev.clientY - r.top };
}

/* 画框支持**两种**操作（2026-10-28 owner 报"拖不出来"之后加的兜底）：
   ① 按住拖一个矩形（起手 → 移动 → 松手即完成）；
   ② 点一下定第一角 → 再点一下定对角。拖拽在某些环境（触控板/合成事件）不一定稳，
      所以两种都认；`_paStart` 有值时的下一次 pointerdown 直接成框。 */
function _paOnDown(ev) {
  if (!_paDrawMode) return;
  const p = _paPointInChart(ev);
  if (!p) return;                       // 点在图上才起框
  ev.preventDefault(); ev.stopPropagation();
  const far = _paStart && (Math.abs(p.x - _paStart.x) >= 8 || Math.abs(p.y - _paStart.y) >= 8);
  if (far) {                            // 第二次点击 = 定对角，直接成框
    const p0 = _paStart;
    _paStart = null;
    _paFinalize(p0, p);
    return;
  }
  _paStart = p;                         // 第一角（拖拽模式下就是起手点）
  if (!_paRectEl) {
    const d = document.createElement("div");
    d.style.cssText = "position:fixed;z-index:9600;border:1px dashed #e3b341;"
      + "background:rgba(227,179,65,.12);pointer-events:none";
    document.body.appendChild(d);
    _paRectEl = d;
  }
  _paOnMove(ev);
}

function _paOnMove(ev) {
  if (!_paStart || !_paChartRect || !_paRectEl) return;
  const r = _paChartRect;
  const x = Math.max(0, Math.min(r.width, ev.clientX - r.left));
  const y = Math.max(0, Math.min(r.height, ev.clientY - r.top));
  _paRectEl.style.left = (r.left + Math.min(_paStart.x, x)) + "px";
  _paRectEl.style.top = (r.top + Math.min(_paStart.y, y)) + "px";
  _paRectEl.style.width = Math.abs(x - _paStart.x) + "px";
  _paRectEl.style.height = Math.abs(y - _paStart.y) + "px";
}

function _paOnUp(ev) {
  if (!_paDrawMode || !_paStart) return;
  const p = _paPointInChart(ev);
  if (!p) return;
  if (Math.abs(p.x - _paStart.x) < 8 || Math.abs(p.y - _paStart.y) < 8) {
    // 只是"点了一下"（没拖动）⇒ 保留第一角，等第二次点击定对角
    _paToast("已选第一角：再点一下对角即可（也可以按住拖动）");
    return;
  }
  const p0 = _paStart;
  _paStart = null;
  _paFinalize(p0, p);
}

/* 像素 → (K线索引, 价格)。**三级兜底**（2026-10-28 实报 xi=NaN/yi=NaN）：
   ① `convertFromPixel({seriesIndex:0})` —— 官方推荐用法，一次回 [xVal, yVal]；
   ② 分轴 `{xAxisIndex:0}` / `{yAxisIndex:0}`（日K双击那条路用的就是这个）；
   ③ 手动：从 grid 的像素矩形 + y 轴的数值区间线性反算（ECharts 内部同款算法）。
   ECharts 在"坐标落在网格外 / 多网格 / 实例刚重建"时会返回 NaN 或 undefined，
   只靠 ① 一旦踩到就永远画不出框。 */
function _paPixToData(cx, cy) {
  const out = { x: NaN, y: NaN, how: "" };
  if (!stockChartInst) return out;
  // ① series
  try {
    const v = stockChartInst.convertFromPixel({ seriesIndex: 0 }, [cx, cy]);
    if (Array.isArray(v) && v.length >= 2) {
      out.x = Number(v[0]); out.y = Number(v[1]); out.how = "series";
    } else if (v != null && !Array.isArray(v)) {
      out.y = Number(v); out.how = "series?";
    }
  } catch (e) { /* 下一级 */ }
  if (isFinite(out.x) && isFinite(out.y)) return out;
  // ② 分轴
  try {
    let xv = stockChartInst.convertFromPixel({ xAxisIndex: 0 }, cx);
    let yv = stockChartInst.convertFromPixel({ yAxisIndex: 0 }, cy);
    if (Array.isArray(xv)) xv = xv[0];
    if (Array.isArray(yv)) yv = yv[1];
    const nx = Number(xv), ny = Number(yv);
    if (isFinite(ny)) { out.y = ny; out.x = nx; out.how = "axis"; }
    if (isFinite(out.x) && isFinite(out.y)) return out;
  } catch (e) { /* 下一级 */ }
  // ③ 手动：grid 像素矩形 × y 轴数值区间
  try {
    const ecModel = stockChartInst.getModel();
    const rect = ecModel.getComponent("grid", 0).coordinateSystem.getRect();
    const yExt = ecModel.getComponent("yAxis", 0).axis.scale.getExtent();   // [min, max]
    const dates = ((stockChartData && stockChartData.period_data
      && stockChartData.period_data[stockChartPeriod]) || {}).dates || [];
    if (rect && rect.height > 0 && yExt && isFinite(yExt[0]) && isFinite(yExt[1])) {
      out.y = yExt[0] + (rect.y + rect.height - cy) / rect.height * (yExt[1] - yExt[0]);
      if (dates.length > 1 && rect.width > 0) {
        // 2026-11-02：默认视窗只显示最近 N 根（barsToZStart），不能按"全量日期"线性映射，
        // 否则兜底路径下算出的索引/日期整体偏移。用当前生效的 dataZoom 窗口换算。
        const z = _msrZoomIdx(dates.length);
        const f = (cx - rect.x) / rect.width;
        out.x = Math.round(z.si + f * (z.ei - z.si));
      }
      out.how = "manual";
    }
  } catch (e) { /* 保持 NaN */ }
  return out;
}

/* 用两个角（容器内像素）成框：换算价格/日期 → 存后端 → 重画。 */
async function _paFinalize(p0, p1) {
  let up = null, dn = null, d0 = null, d1 = null, xi = null, yi = null, how = "";
  try {
    const yTop = Math.min(p0.y, p1.y), yBot = Math.max(p0.y, p1.y);
    const xL = Math.min(p0.x, p1.x), xR = Math.max(p0.x, p1.x);
    const t = _paPixToData(xL, yTop);
    const b = _paPixToData(xL, yBot);
    const l = _paPixToData(xL, yTop);
    const rgt = _paPixToData(xR, yTop);
    how = t.how || b.how || "";
    up = Math.max(Number(t.y), Number(b.y));
    dn = Math.min(Number(t.y), Number(b.y));
    yi = up;
    xi = l.x;
    const pd = (stockChartData && stockChartData.period_data
      && stockChartData.period_data[stockChartPeriod]) || {};
    const dates = pd.dates || [];
    if (dates.length && isFinite(l.x) && isFinite(rgt.x)) {
      const _cl = i => Math.max(0, Math.min(dates.length - 1, Math.round(i)));
      d0 = String(dates[_cl(l.x)]);        // 完整时间串（分钟图要区分 09:35 / 09:40）
      d1 = String(dates[_cl(rgt.x)]);
    }
    // 磁吸：上下沿吸到光标所在那根 K 线的 开/高/低/收 最近价位
    if (_magnetOn && isFinite(xi) && Array.isArray(pd.ohlc) && pd.ohlc.length) {
      const _bi = Math.max(0, Math.min(pd.ohlc.length - 1, Math.round(xi)));
      const _bar = pd.ohlc[_bi];
      if (Array.isArray(_bar)) {
        up = magnetSnap(up, _bar, MAGNET_TOL_PCT);
        dn = magnetSnap(dn, _bar, MAGNET_TOL_PCT);
      }
    }
  } catch (e) { /* 走下面的错误提示 */ }
  _paExitDraw();
  if (!isFinite(up) || !isFinite(dn) || up <= 0 || dn <= 0) {
    let _diag = "";
    try {
      const o = stockChartInst ? stockChartInst.getOption() : {};
      const x0 = (o.xAxis || [{}])[0] || {}, y0 = (o.yAxis || [{}])[0] || {};
      _diag = ` how=${how || "-"} xType=${x0.type || "?"} yType=${y0.type || "?"}`
        + ` size=${(_paChartRect && _paChartRect.width) || 0}x${(_paChartRect && _paChartRect.height) || 0}`;
    } catch (e2) { /* 忽略 */ }
    _paToast(`画框失败：价格换算不出来（xi=${xi} yi=${yi}${_diag}）。请重试；反复失败把这条发我`, "err");
    return;
  }
  let r2 = null;
  try {
    r2 = await apiCall("save_price_box", stockChartCode, +up.toFixed(2), +dn.toFixed(2),
                       d0, d1, _paCurrentPrice());
  } catch (e) {
    _paToast("保存画框失败：" + (e && e.message ? e.message : e)
      + "（若提示后端方法不可用 ⇒ 需要重启 gui.py）", "err");
    return;
  }
  if (!r2 || !r2.ok) {
    _paToast("保存画框失败：" + ((r2 && r2.error) || "后端未返回 ok"), "err");
    return;
  }
  _paToast(`✅ 已存画框 ${fmt(dn, 2)}~${fmt(up, 2)}：上破上沿 / 下破下沿 都会提醒`);
  try {
    await loadPriceAlerts(stockChartCode);
    _mwSyncBoxesNow();                // 立刻同步到多窗口（重画/拖框都走这里）
    if (stockChartInst) renderStockChart(false);
  } catch (e) {
    _paToast("画框已存，但刷新失败：" + ((e && (e.message || e)) || "未知"), "err");
  }
}

function clearPriceBoxes() {
  if (!stockChartCode) return;
  apiCall("delete_price_alert", stockChartCode, null).then(async () => {
    _paHiddenBoxes.clear();
    await loadPriceAlerts(stockChartCode);
    if (stockChartInst) renderStockChart(false);
    _mwSyncBoxesNow();                 // 清空也要同步过去
    _paToast("已清除本票全部画框");
  }).catch(e => _paToast("清除失败：" + (e && e.message ? e.message : e), "err"));
}

/* ===== Shift + 拖动 = 测幅度（2026-11-02 owner） =====
   owner：「按 shift 键再点击鼠标，然后移动可以测量幅度是多少」。
   在 K 线主图上按住 Shift 拖一条线：实时显示「两点价格差 / 幅度% / 跨多少根 / 起止时间」。

   实现要点（与「拖框」共用一套像素换算 `_paPixToData`）：
     · 监听 **document 捕获阶段** 的 pointerdown（早于 ECharts），命中即
       preventDefault + stopPropagation ⇒ 不会触发 ECharts 的平移/dataZoom；
     · 覆盖层是 body 下的 fixed div（与画框预览同款），不受弹窗裁剪；
     · 结果按**数据坐标**（K线索引, 价格）保存，每次整图重绘 / dataZoom 后重新投影 ——
       盘中几秒一次的重绘若只记像素，框会停在错位置；
     · Esc / 换票 / 换周期 / 关窗 清除；测量那一下的 click 会被吞掉（避免弹多空分布）。 */
let _msr = null;                 // {code, period, a:{i,price,px}, b:{i,price,px}, rect, boxEl, labelEl}
let _msrDragging = false;
let _msrClickBlockUntil = 0;

function _msrHostEl() { return document.getElementById("stockChart"); }

function _msrChartRect() {
  const h = _msrHostEl();
  return h ? h.getBoundingClientRect() : null;
}

function _msrGridRect() {
  try {
    const g = stockChartInst.getModel().getComponent("grid", 0).coordinateSystem.getRect();
    if (g && g.width > 0 && g.height > 0) return g;
  } catch (e) { /* 实例未就绪 */ }
  return null;
}

function _msrPix(ev, rect) {
  return { x: Math.max(0, Math.min(rect.width, ev.clientX - rect.left)),
           y: Math.max(0, Math.min(rect.height, ev.clientY - rect.top)) };
}

function _msrClampGrid(p) {
  const g = _msrGridRect();
  if (!g) return p;
  return { x: Math.max(g.x, Math.min(g.x + g.width, p.x)),
           y: Math.max(g.y, Math.min(g.y + g.height, p.y)) };
}

function _msrInGrid(p) {
  const g = _msrGridRect();
  return !g || (p.x >= g.x && p.x <= g.x + g.width && p.y >= g.y && p.y <= g.y + g.height);
}

function _msrDates() {
  const pd = (stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod]) || {};
  return pd.dates || [];
}

function _msrFmtDate(d) {
  const s = String(d || "");
  if (!s) return "";
  return s.length >= 16 ? s.slice(5, 16) : s.slice(5, 10);   // MM-DD HH:MM / MM-DD
}

function _msrEls() {
  if (!_msr || _msr.boxEl) return;
  const box = document.createElement("div");
  box.style.cssText = "position:fixed;z-index:9600;pointer-events:none;display:none;"
    + "border:1px dashed #58a6ff;background:rgba(88,166,255,.10)";
  const label = document.createElement("div");
  label.style.cssText = "position:fixed;z-index:9601;pointer-events:none;display:none;"
    + "background:rgba(13,17,23,.94);border:1px solid #58a6ff;border-radius:6px;"
    + "padding:4px 8px;font-size:12px;line-height:1.35;color:#e6edf3;white-space:nowrap;"
    + "font-family:ui-monospace,Consolas,monospace;box-shadow:0 4px 14px rgba(0,0,0,.55)";
  document.body.appendChild(box);
  document.body.appendChild(label);
  _msr.boxEl = box;
  _msr.labelEl = label;
}

function _msrPaint() {
  if (!_msr || !_msr.boxEl) return;
  const r = _msr.rect || _msrChartRect();
  if (!r) return;
  const ax = _msr.a.px.x, ay = _msr.a.px.y, bx = _msr.b.px.x, by = _msr.b.px.y;
  const x0 = Math.min(ax, bx), y0 = Math.min(ay, by);
  const w = Math.abs(bx - ax), h = Math.abs(by - ay);
  const box = _msr.boxEl;
  box.style.display = "block";
  box.style.left = (r.left + x0) + "px";
  box.style.top = (r.top + y0) + "px";
  box.style.width = w + "px";
  box.style.height = h + "px";

  const aP = Number(_msr.a.price), bP = Number(_msr.b.price);
  const chg = bP - aP;
  const pct = aP ? (chg / aP * 100) : NaN;
  const bars = Math.abs((Number(_msr.b.i) || 0) - (Number(_msr.a.i) || 0));
  const up = !(chg < 0);
  const col = up ? "#f85149" : "#3fb950";        // A股：涨红 / 跌绿
  const dates = _msrDates();
  const di = x => {
    const k = Math.round(Number(x));
    return (k >= 0 && k < dates.length) ? _msrFmtDate(dates[k]) : "";
  };
  const dA = di(_msr.a.i), dB = di(_msr.b.i);
  const prec = Math.max(Math.abs(aP), Math.abs(bP)) < 1 ? 3 : 2;
  // 幅度带符号（+12.34% / -12.34%）；价差取绝对值后补符号，避免 "-4.56" 变成 "4.56"
  const pctTxt = isFinite(pct) ? (pct >= 0 ? "+" : "") + pct.toFixed(2) : "—";
  const chgTxt = isFinite(chg) ? (chg >= 0 ? "+" : "-") + fmt(Math.abs(chg), prec) : "—";
  const line1 = `<b style="color:${col};font-size:14px">${pctTxt}%</b>`
    + `　<span style="color:${col}">${chgTxt}</span>`;
  const line2 = [dA && dB ? `${dA} → ${dB}` : "", bars ? `${Math.round(bars)} 根` : ""]
    .filter(Boolean).join(" · ");
  const label = _msr.labelEl;
  label.innerHTML = line1 + (line2
    ? `<div style="color:#8b949e;font-size:11px;margin-top:1px">${line2}</div>` : "");
  label.style.display = "block";
  // 贴着终点放；超出视口就翻到另一侧/上方
  const endX = r.left + bx, endY = r.top + by;
  const lw = label.offsetWidth || 170, lh = label.offsetHeight || 42;
  let lx = endX + 14, ly = endY - lh - 10;
  if (lx + lw > window.innerWidth - 8) lx = endX - lw - 14;
  if (ly < 8) ly = endY + 14;
  if (ly + lh > window.innerHeight - 8) ly = window.innerHeight - lh - 8;
  label.style.left = Math.max(8, lx) + "px";
  label.style.top = Math.max(8, ly) + "px";
}

/* (K线索引, 价格) → 容器内像素（用于重绘后重新投影；与 `_paPixToData` 对应的反向换算，
   同样带 grid 矩形兜底 —— 本机 convertToPixel 偶尔给不出值）。 */
/* 当前 dataZoom 窗口对应的可见索引区间 [si, ei]。
   ⚠️ 默认视窗只显示最近 N 根（`barsToZStart`），所以像素↔索引不能按"全量日期"线性换算。 */
function _msrZoomIdx(n) {
  const z = stockChartAppliedZoom || { start: 0, end: 100 };
  const clamp = v => Math.max(0, Math.min(n - 1, v));
  const si = clamp((Number(z.start) || 0) / 100 * (n - 1));
  let ei = clamp((z.end == null ? 100 : Number(z.end)) / 100 * (n - 1));
  if (!(ei > si)) ei = n - 1;
  return { si, ei };
}

/* ---- y 轴自适应可见窗口（2026-12-05 owner：「K线图往前面移动，比例没有自适应放大
   调整，这个需要和同花顺上对齐」）----
   ECharts 的 y 轴默认按**全量**（800 根日线）的极值定刻度：缩放/平移到历史某段后，
   那段行情只在刻度里占一小条，蜡烛又扁又小。同花顺的做法是**按可见窗口重定 y 轴**。
   这里在每次视窗变化（用户缩放/平移、切周期、点区间、开图）后，按可见区间重算：
     · 主图：可见 K 线 low/high（+ 已勾选的均线与 BOLL，避免线被裁掉）±4% 余量；
     · 成交额/成交量副图：0 起、窗口最大值 ×1.1；
     · MACD 副图：窗口内 dif/dea/hist 极值（必含 0 轴）×1.08；
     · RSI 固定 0~100，不动。
   触发点会连续（拖动时每帧一次）⇒ rAF 合并，同一帧只 setOption 一次。 */
let _yFitReq = null;      // 最近一次要拟合的视窗百分比 {start, end}
let _yFitRaf = 0;

function _fitYAxisToWindow(start, end) {
  _yFitReq = { start: (typeof start === "number") ? start : 0,
               end: (typeof end === "number") ? end : 100 };
  if (_yFitRaf) return;
  _yFitRaf = requestAnimationFrame(() => { _yFitRaf = 0; _applyYFit(); });
}

function _applyYFit() {
  const req = _yFitReq;
  const inst = stockChartInst;
  if (!req || !inst) return;
  const base = (stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod]) || null;
  if (!base) return;
  const period = (typeof _replaySlice === "function")
    ? (_replaySlice(base, _replayCursor) || base) : base;
  const n = (period.dates || []).length;
  if (n < 2) return;
  const si = Math.max(0, Math.floor(req.start / 100 * (n - 1)));
  const ei = Math.min(n - 1, Math.ceil(req.end / 100 * (n - 1)));
  if (!(ei > si)) return;
  const _on = (id) => { const el = document.getElementById(id); return !!(el && el.checked); };
  let lo = Infinity, hi = -Infinity;
  for (let i = si; i <= ei; i++) {
    const b = period.ohlc && period.ohlc[i];
    if (!b) continue;
    const l = Number(b[2]), h = Number(b[3]);
    if (isFinite(l) && l > 0 && l < lo) lo = l;
    if (isFinite(h) && h > 0 && h > hi) hi = h;
  }
  const scan = (arr) => {
    if (!Array.isArray(arr)) return;
    for (let i = si; i <= ei; i++) {
      const v = Number(arr[i]);
      if (isFinite(v) && v > 0) { if (v < lo) lo = v; if (v > hi) hi = v; }
    }
  };
  if (_on("tgMA") && Array.isArray(period.ma)) period.ma.forEach(scan);
  if (period.boll) { scan(period.boll.up); scan(period.boll.dn); }
  if (!isFinite(lo) || !isFinite(hi) || !(hi > lo)) return;
  const pad = (hi - lo) * 0.04;
  const yMain = { min: +(lo - pad).toFixed(3), max: +(hi + pad).toFixed(3) };
  // 量能副图：有成交额用成交额（与 y 轴 formatter 的「亿」口径一致），否则用成交量
  const volArr = (Array.isArray(period.amount) && period.amount.length)
    ? period.amount : period.volume;
  let vmax = 0;
  if (Array.isArray(volArr)) {
    for (let i = si; i <= ei; i++) { const v = Number(volArr[i]); if (isFinite(v) && v > vmax) vmax = v; }
  }
  // MACD 副图：极值必含 0 轴
  let mlo = 0, mhi = 0;
  if (period.macd) {
    ["dif", "dea", "hist"].forEach(k => {
      const arr = period.macd[k];
      if (!Array.isArray(arr)) return;
      for (let i = si; i <= ei; i++) {
        const v = Number(arr[i]);
        if (isFinite(v)) { if (v < mlo) mlo = v; if (v > mhi) mhi = v; }
      }
    });
  }
  const yOpt = [yMain];
  if (vmax > 0) yOpt[1] = { min: 0, max: vmax * 1.1 };
  if (mhi > mlo) yOpt[2] = { min: +(mlo * 1.08).toFixed(3), max: +(mhi * 1.08).toFixed(3) };
  try { inst.setOption({ yAxis: yOpt }, { lazyUpdate: true }); } catch (e) { return; }
  // y 刻度变了 ⇒ 现价胶囊与 Shift 测量框的像素投影要跟着重算
  if (_nowTagState.price != null) _scheduleNowTag(inst, _nowTagState.price, _nowTagState.color);
  setTimeout(_msrRepaint, 0);
}

function _msrDataToPix(i, price) {
  const out = { x: NaN, y: NaN };
  if (!stockChartInst) return out;
  try {
    const vx = stockChartInst.convertToPixel({ xAxisIndex: 0 }, i);
    if (vx != null) out.x = Number(Array.isArray(vx) ? vx[0] : vx);
    const vy = stockChartInst.convertToPixel({ yAxisIndex: 0 }, price);
    if (vy != null) out.y = Number(Array.isArray(vy) ? vy[1] : vy);
  } catch (e) { /* 下一级 */ }
  if (isFinite(out.x) && isFinite(out.y)) return out;
  try {
    const ecModel = stockChartInst.getModel();
    const rect = ecModel.getComponent("grid", 0).coordinateSystem.getRect();
    const yExt = ecModel.getComponent("yAxis", 0).axis.scale.getExtent();
    const n = _msrDates().length;
    if (rect && rect.width > 0 && rect.height > 0 && n > 1
        && yExt && isFinite(yExt[0]) && isFinite(yExt[1]) && yExt[1] !== yExt[0]) {
      const z = _msrZoomIdx(n);
      out.x = rect.x + (Number(i) - z.si) / (z.ei - z.si) * rect.width;
      out.y = rect.y + (yExt[1] - Number(price)) / (yExt[1] - yExt[0]) * rect.height;
    }
  } catch (e) { /* 保持 NaN */ }
  return out;
}

function _msrRepaint() {
  if (!_msr || _msrDragging) return;
  if (!stockChartInst || _msr.code !== stockChartCode || _msr.period !== stockChartPeriod) {
    _msrClear();
    return;
  }
  const r = _msrChartRect();
  if (!r) { _msrClear(); return; }
  const pa = _msrDataToPix(_msr.a.i, _msr.a.price);
  const pb = _msrDataToPix(_msr.b.i, _msr.b.price);
  if (!isFinite(pa.x) || !isFinite(pa.y) || !isFinite(pb.x) || !isFinite(pb.y)) {
    _msrClear();
    return;
  }
  _msr.rect = r;
  _msr.a.px = pa;
  _msr.b.px = pb;
  _msrPaint();
}

function _msrClear() {
  _msrDragging = false;
  _msrClickBlockUntil = 0;
  if (!_msr) return;
  try { if (_msr.boxEl) _msr.boxEl.remove(); } catch (e) { /* 已移除 */ }
  try { if (_msr.labelEl) _msr.labelEl.remove(); } catch (e) { /* 已移除 */ }
  _msr = null;
}

function _msrOnDown(ev) {
  if (!ev.shiftKey || !chartModalOpen || !stockChartInst || _paDrawMode) return;
  if (ev.button !== undefined && ev.button !== 0) return;   // 只认左键
  const host = _msrHostEl();
  if (!host || !host.contains(ev.target)) return;      // 只认图表区域
  const r = _msrChartRect();
  if (!r || !r.width || !r.height) return;
  const p = _msrPix(ev, r);
  if (!_msrInGrid(p)) return;                          // 起手点必须落在 K 线主图网格里
  const d = _paPixToData(p.x, p.y);
  if (!isFinite(d.y)) return;
  ev.preventDefault();
  ev.stopPropagation();                                // 拦在 ECharts 之前：不平移/不缩放
  _msrClear();
  _msr = { code: stockChartCode, period: stockChartPeriod,
           a: { i: d.x, price: d.y, px: { x: p.x, y: p.y } },
           b: { i: d.x, price: d.y, px: { x: p.x, y: p.y } },
           rect: r, boxEl: null, labelEl: null };
  _msrDragging = true;
  _msrEls();
  _msrPaint();
}

function _msrOnMove(ev) {
  if (!_msrDragging || !_msr) return;
  const r = _msrChartRect();
  if (!r) return;
  const p = _msrClampGrid(_msrPix(ev, r));
  const d = _paPixToData(p.x, p.y);
  if (isFinite(d.y)) _msr.b.price = d.y;
  if (isFinite(d.x)) {
    _msr.b.i = d.x;
  } else {
    const g = _msrGridRect();
    const n = _msrDates().length;
    if (g && n > 1) {
      const z = _msrZoomIdx(n);
      _msr.b.i = Math.round(z.si + (p.x - g.x) / g.width * (z.ei - z.si));
    }
  }
  _msr.b.px = { x: p.x, y: p.y };
  _msr.rect = r;
  ev.preventDefault();
  _msrPaint();
}

function _msrOnUp(ev) {
  if (!_msrDragging) return;
  _msrDragging = false;
  ev.stopPropagation();
  // 几乎没拖动 = 误触（Shift+单击），不画 0.00% 的框
  const tiny = _msr && Math.abs(_msr.b.px.x - _msr.a.px.x) < 3
    && Math.abs(_msr.b.px.y - _msr.a.px.y) < 3;
  if (tiny) _msrClear();
  else if (_msr) _msrRepaint();             // 用数据坐标再校正一次
  // 无论成没成框，这一下 click 都别往下传（否则会弹出「多空分布」）
  _msrClickBlockUntil = Date.now() + 300;
}

document.addEventListener("pointerdown", _msrOnDown, true);
document.addEventListener("pointermove", _msrOnMove, true);
window.addEventListener("pointerup", _msrOnUp, true);
// 拖到窗口外松手 / 触控被打断：pointerup 可能收不到 ⇒ 用 blur / pointercancel 收尾
function _msrAbort() {
  if (!_msrDragging) return;
  _msrDragging = false;
  if (_msr) _msrRepaint();
}
window.addEventListener("blur", _msrAbort);
document.addEventListener("pointercancel", _msrAbort, true);
// 测量结束的那一下 click 不往下传（ECharts 的 zr click 会打开「多空分布」）
document.addEventListener("click", (ev) => {
  if (Date.now() < _msrClickBlockUntil) { ev.preventDefault(); ev.stopPropagation(); }
}, true);
// 按住 Shift 时光标变十字，松开恢复
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Shift" && chartModalOpen) {
    const h = _msrHostEl();
    if (h) h.style.cursor = "crosshair";
  }
});
document.addEventListener("keyup", (ev) => {
  if (ev.key === "Shift") {
    const h = _msrHostEl();
    if (h) h.style.cursor = "";
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && _paDrawMode) _paExitDraw();
  if (e.key === "Escape") _msrClear();      // 测量框也一起收掉
});

/* 兜底：K 线弹窗开着时，任何未捕获的脚本错误都弹提示。
   上一轮"点了没反应、状态栏也没字"就是因为错误被静默吞掉了（2026-10-28）。 */
let _paErrLast = { msg: "", at: 0 };
window.addEventListener("error", (e) => {
  try {
    if (!chartModalOpen) return;
    const msg = String((e && (e.message || e.error)) || "未知");
    const now = Date.now();
    // 上游竞态，不是我们的 bug，也不影响使用：ECharts 重绘瞬间的残留 mousemove 打在
    // 已销毁的 series 上（apache/echarts#21535，5.5 仍在）。下一次 mousemove 自动恢复；
    // 唯一影响是这一帧的十字光标没更新。**只进日志，不弹红条**，否则每次重绘都可能刷一条。
    if (/getRawIndex/.test(msg)) {
      try { _chartLog("echarts_race", msg); } catch (_) { /* 忽略 */ }
      return;
    }
    if (msg === _paErrLast.msg && now - _paErrLast.at < 60000) return;   // 同一错误不刷屏
    _paErrLast = { msg: msg, at: now };
    // 我们自己的 app.js 没压缩 ⇒ 栈里能直接看到是哪个函数；前 3 帧足够定位
    let frames = "";
    try {
      const st = (e && e.error && e.error.stack) ? String(e.error.stack) : "";
      frames = st.split(String.fromCharCode(10)).slice(1, 4)
        .map(x => x.trim().replace(/^at\s+/, ""))
        .filter(Boolean).join(" ← ");
    } catch (_) { /* 忽略 */ }
    _paToast(`脚本错误（ui ${PA_UI_BUILD}）：${msg}` + (frames ? " ｜ " + frames : ""), "err");
  } catch (_) { /* 忽略 */ }
});

/* 事件轮询（10s，挂在 startLivePoll 上）：有新触发就响铃 + 状态栏提示，并刷新当前图的线。 */
async function pollPriceAlerts() {
  let r = null;
  try { r = await apiCall("load_price_alerts"); } catch (e) { return; }
  const evs = (r && r.events) || [];
  const ids = evs.map(e => e && e.id).filter(Boolean);
  if (_paSeenEvents === null) {           // 首轮：只登记，别把历史事件重放一遍
    _paSeenEvents = new Set(ids);
    return;
  }
  const fresh = evs.filter(e => e && e.id && !_paSeenEvents.has(e.id));
  ids.forEach(i => _paSeenEvents.add(i));
  if (!fresh.length) return;
  playAlert(fresh.some(e => e.side === "down") && !fresh.some(e => e.side === "up")
    ? "PRICE_DOWN" : "PRICE_UP");
  fresh.forEach(e => alertStreamAdd(e));   // 统一告警流：画框穿越也滚进时间线
  fresh.forEach(e => _paToast(
    `${e.side === "down" ? "🔻 向下跌破" : "🔔 向上突破"} ${e.name}(${e.code}) `
    + `框沿 ${e.level}，现价 ${e.price}`, ""));
  const cur = String(stockChartCode || "").split("_")[0];
  if (cur && fresh.some(e => String(e.code) === cur)) {
    await loadPriceAlerts(cur);
    if (stockChartInst) renderStockChart(false);
  }
}

/* ---- Bar Replay（2026-11-14 owner：TradingView「Bar Replay」落地）----
   逐根回放：把当前周期数据截到回放游标为止，未来那几根**真的不存在**（不是遮罩），
   逼自己不带后视地读盘。纯函数，node 单测直接跑。
   口径：cursor=null 关；否则返回 period 的浅拷贝，dates/ohlc/volume/amount/turnover/rsi/
   vwap/zero/ma[·]/macd{·}/boll{·} 全部截到 [0, cursor]；至少留 1 根；越界自动夹紧。 */
function _replaySlice(period, cursor) {
  if (cursor == null || !period || !Array.isArray(period.dates) || !period.dates.length) return null;
  const n = period.dates.length;
  const end = Math.max(1, Math.min(n, Math.floor(cursor) + 1));
  const sl = (a) => (Array.isArray(a) ? a.slice(0, end) : a);
  const cp = Object.assign({}, period);
  cp.dates = sl(period.dates);
  cp.ohlc = sl(period.ohlc);
  cp.volume = sl(period.volume);
  cp.amount = sl(period.amount);
  cp.turnover = sl(period.turnover);
  cp.rsi = sl(period.rsi);
  cp.vwap = sl(period.vwap);
  cp.zero = sl(period.zero);
  if (Array.isArray(period.ma)) cp.ma = period.ma.map(sl);
  if (period.macd) cp.macd = { dif: sl(period.macd.dif), dea: sl(period.macd.dea), hist: sl(period.macd.hist) };
  if (period.boll) cp.boll = { mid: sl(period.boll.mid), up: sl(period.boll.up), dn: sl(period.boll.dn) };
  return cp;
}

// 回放游标：null=关；否则 0..n-1（当前周期第几根）
let _replayCursor = null;
let _replayTimer = null;
const _REPLAY_STEP_MS = 500;

function toggleReplay() {
  if (_replayCursor != null) { _replayExit(); return; }
  const pd = (stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod]) || {};
  const n = (pd.dates || []).length;
  if (!n) { _paToast("当前周期没有数据可回放", "err"); return; }
  _replayCursor = n - 1;              // 默认站在最后一根（先看全图，再往回/从头播）
  stockChartZoom = { start: 0, end: 100 };   // 回放期间始终看全量已揭示的窗口
  _replayPaint();
  if (stockChartInst) renderStockChart(false);
}
function _replayExit() {
  _replayCursor = null;
  if (_replayTimer) { clearInterval(_replayTimer); _replayTimer = null; }
  const b = document.getElementById("paReplayBar");
  if (b) b.remove();
  if (stockChartInst) renderStockChart(false);
}
function _replayN() {
  const pd = (stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod]) || {};
  return (pd.dates || []).length;
}
function _replayClamp(i) {
  const n = _replayN();
  if (!n) return 0;
  return Math.max(0, Math.min(n - 1, i));
}
function _replayStep(delta) {
  if (_replayCursor == null) return;
  _replayCursor = _replayClamp(_replayCursor + delta);
  _replayPaint();
  if (stockChartInst) renderStockChart(false);
}
function _replayToStart() { _replayCursor = 0; _replayPaint(); if (stockChartInst) renderStockChart(false); }
function _replayToEnd() { _replayCursor = _replayClamp(_replayN()); _replayPaint(); if (stockChartInst) renderStockChart(false); }
function _replayPlayPause() {
  if (_replayTimer) { clearInterval(_replayTimer); _replayTimer = null; _replayPaint(); return; }
  if (_replayCursor == null) return;
  _replayTimer = setInterval(() => {
    if (_replayCursor >= _replayN() - 1) { clearInterval(_replayTimer); _replayTimer = null; _replayPaint(); return; }
    _replayCursor++;
    _replayPaint();
    if (stockChartInst) renderStockChart(false);
  }, _REPLAY_STEP_MS);
  _replayPaint();
}
function _replayPaint() {
  let b = document.getElementById("paReplayBar");
  if (_replayCursor == null) { if (b) b.remove(); return; }
  const pd = (stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod]) || {};
  const dates = pd.dates || [];
  const n = dates.length;
  const cur = _replayClamp(_replayCursor);
  const playing = !!_replayTimer;
  if (!b) {
    b = document.createElement("div");
    b.id = "paReplayBar";
    b.style.cssText = "position:fixed;left:50%;transform:translateX(-50%);bottom:14px;"
      + "z-index:2147483002;display:flex;align-items:center;gap:4px;background:#161b22;"
      + "border:1px solid #30363d;border-radius:8px;padding:6px 10px;box-shadow:0 8px 24px "
      + "rgba(0,0,0,.6);color:#c9d1d9;font-size:12px;user-select:none";
    document.body.appendChild(b);
  }
  const btn = (t, fn, title) => {
    const x = document.createElement("button");
    x.textContent = t;
    x.title = title || "";
    x.style.cssText = "background:#21262d;border:1px solid #30363d;border-radius:4px;"
      + "color:#c9d1d9;cursor:pointer;font-size:13px;padding:2px 7px;line-height:1.5";
    x.onclick = fn;
    return x;
  };
  b.innerHTML = "";
  b.appendChild(btn("⏮", _replayToStart, "回到第一根"));
  b.appendChild(btn("◀", () => _replayStep(-1), "上一根"));
  b.appendChild(btn(playing ? "⏸" : "▶", _replayPlayPause, playing ? "暂停" : "自动播放（0.5s/根）"));
  b.appendChild(btn("◀▸", () => _replayStep(1), "下一根"));
  b.appendChild(btn("⏹", _replayExit, "退出回放"));
  const st = document.createElement("span");
  st.style.cssText = "margin-left:6px;font-family:var(--mono,monospace);white-space:nowrap";
  st.textContent = `回放 第 ${cur + 1}/${n} 根 · ${dates[cur] || ""}`;
  b.appendChild(st);
}

/* ---- Data Window（2026-11-14 owner：TradingView「数据窗口」落地）----
   十字光标停在哪根，就把那根的 OHLC/涨跌/量额/均线/BOLL/MACD/RSI 固定陈列在一个
   停靠面板里（不靠悬浮 tooltip，也不用一直按住鼠标）。纯函数，node 单测直接跑。
   口径：涨跌% = 相对**前一根**收盘；无前一根(第0根)⇒null；index 越界自动夹紧。 */
function buildDataWindow(period, i) {
  if (!period || !Array.isArray(period.ohlc) || !Array.isArray(period.dates) || !period.dates.length) return null;
  const n = period.dates.length;
  const k = Math.max(0, Math.min(n - 1, Math.floor(Number(i))));
  const bar = period.ohlc[k] || [];
  const num = (x) => (x == null || !isFinite(Number(x))) ? null : Number(x);
  const o = num(bar[0]), c = num(bar[1]), l = num(bar[2]), h = num(bar[3]);
  const pc = k > 0 ? num(period.ohlc[k - 1] && period.ohlc[k - 1][1]) : null;
  const chg = (c != null && pc != null && pc > 0) ? (c - pc) / pc * 100 : null;
  const ma = (j) => (Array.isArray(period.ma) && Array.isArray(period.ma[j])) ? num(period.ma[j][k]) : null;
  const bm = period.boll && Array.isArray(period.boll.mid) ? num(period.boll.mid[k]) : null;
  const bu = period.boll && Array.isArray(period.boll.up) ? num(period.boll.up[k]) : null;
  const bd = period.boll && Array.isArray(period.boll.dn) ? num(period.boll.dn[k]) : null;
  const dif = period.macd && Array.isArray(period.macd.dif) ? num(period.macd.dif[k]) : null;
  const dea = period.macd && Array.isArray(period.macd.dea) ? num(period.macd.dea[k]) : null;
  const hist = period.macd && Array.isArray(period.macd.hist) ? num(period.macd.hist[k]) : null;
  const rsi = Array.isArray(period.rsi) ? num(period.rsi[k]) : null;
  return {
    index: k,
    date: String(period.dates[k] || ""),
    open: o, high: h, low: l, close: c,
    chgPct: chg, up: chg != null ? chg >= 0 : null,
    volume: num(period.volume && period.volume[k]),
    amount: num(period.amount && period.amount[k]),
    ma5: ma(0), ma10: ma(1), ma20: ma(2),
    bollMid: bm, bollUp: bu, bollDn: bd,
    macdDif: dif, macdDea: dea, macdHist: hist,
    rsi: rsi,
  };
}

let _dwOpen = false;
let _dwHoverIdx = null;      // null = 用最后一根；十字光标移动时更新为悬停那根
function toggleDataWindow() {
  _dwOpen = !_dwOpen;
  if (_dwOpen) _renderDataWindow();
  else { const p = document.getElementById("paDataWin"); if (p) p.remove(); }
}
function _renderDataWindow() {
  if (!_dwOpen) return;
  const old = document.getElementById("paDataWin");
  if (old) old.remove();
  const base = (stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod]) || {};
  const period = _replaySlice(base, _replayCursor) || base;
  const n = (period.dates || []).length;
  if (!n) return;
  const idx = (_dwHoverIdx != null && _dwHoverIdx >= 0 && _dwHoverIdx < n) ? _dwHoverIdx : n - 1;
  const dw = buildDataWindow(period, idx);
  if (!dw) return;
  const f = (x, d) => (x == null ? "—" : fmt(x, d));
  const up = dw.up === true ? "up" : (dw.up === false ? "down" : "");
  const rows = [
    ["日期", dw.date, ""],
    ["开盘", f(dw.open, 2), ""],
    ["最高", f(dw.high, 2), (dw.open != null && dw.high > dw.open) ? "up" : ""],
    ["最低", f(dw.low, 2), (dw.open != null && dw.low < dw.open) ? "down" : ""],
    ["收盘", f(dw.close, 2), up],
    ["涨跌", dw.chgPct == null ? "—" : (dw.chgPct >= 0 ? "+" : "") + dw.chgPct.toFixed(2) + "%", up],
    ["量(手)", f(dw.volume, 0), ""],
    ["额(亿)", dw.amount == null ? "—" : fmt(dw.amount / 1e8, 2), ""],
    ["MA5", f(dw.ma5, 2), ""],
    ["MA10", f(dw.ma10, 2), ""],
    ["MA20", f(dw.ma20, 2), ""],
    ["BOLL上", f(dw.bollUp, 2), ""],
    ["BOLL中", f(dw.bollMid, 2), ""],
    ["BOLL下", f(dw.bollDn, 2), ""],
    ["DIF", f(dw.macdDif, 3), ""],
    ["DEA", f(dw.macdDea, 3), ""],
    ["HIST", f(dw.macdHist, 3), (dw.macdHist != null && dw.macdHist >= 0) ? "up" : "down"],
    ["RSI", f(dw.rsi, 1), ""],
  ];
  const p = document.createElement("div");
  p.id = "paDataWin";
  p.style.cssText = "position:fixed;left:10px;top:96px;z-index:2147483000;width:190px;"
    + "background:rgba(22,27,34,.96);border:1px solid #30363d;border-radius:8px;padding:8px;"
    + "box-shadow:0 8px 24px rgba(0,0,0,.6);color:#c9d1d9;font-size:11px;user-select:none";
  const hd = document.createElement("div");
  hd.style.cssText = "display:flex;justify-content:space-between;align-items:center;margin-bottom:4px";
  const tt = document.createElement("b");
  tt.textContent = `数据窗口 · 第 ${dw.index + 1}/${n} 根`;
  const cl = document.createElement("button");
  cl.textContent = "✕";
  cl.title = "关闭";
  cl.style.cssText = "background:none;border:none;color:#8b949e;cursor:pointer;font-size:13px";
  cl.onclick = () => { _dwOpen = false; p.remove(); };
  hd.appendChild(tt); hd.appendChild(cl);
  p.appendChild(hd);
  const g = document.createElement("div");
  g.style.cssText = "display:grid;grid-template-columns:auto 1fr;column-gap:8px;row-gap:2px";
  rows.forEach(([k, v, cls]) => {
    const kk = document.createElement("span");
    kk.textContent = k;
    kk.style.color = "#8b949e";
    const vv = document.createElement("span");
    vv.textContent = v;
    vv.style.cssText = "text-align:right;font-family:var(--mono,monospace);white-space:nowrap";
    if (cls === "up") vv.style.color = "#f85149";
    else if (cls === "down") vv.style.color = "#3fb950";
    g.appendChild(kk); g.appendChild(vv);
  });
  p.appendChild(g);
  document.body.appendChild(p);
}

/* ---- 统一告警流（2026-11-14 owner：TradingView「Alert Webhook 统一事件流」落地）----
   把**散在各处的告警**（画框上破/下破、建仓/加仓/买卖信号、系统提示）归一成一个规范
   事件 `{id,ts,kind,code,name,side,level,price,score,text}`，滚进一个可见的时间线面板，
   并可被 `buildWebhookPayload` 序列化成统一 JSON（任何 webhook / 飞书卡片都能消费同一份）。
   纯函数部分 node 单测直接跑。 */
function normalizeAlertEvent(raw) {
  if (!raw || typeof raw !== "object") return null;
  const s = String;
  // ① 画框价格穿越事件（load_price_alerts.events / pollPriceAlerts）
  if (raw.side === "up" || raw.side === "down") {
    return {
      id: raw.id != null ? s(raw.id) : `${s(raw.ts || "")}|price|${s(raw.code || "")}|${raw.level}|${raw.side}`,
      ts: raw.ts != null ? s(raw.ts) : null,
      kind: "price", code: raw.code != null ? s(raw.code) : null,
      name: raw.name != null ? s(raw.name) : null,
      side: raw.side,
      level: raw.level != null ? Number(raw.level) : null,
      price: raw.price != null ? Number(raw.price) : null,
      score: null,
      text: `${raw.side === "up" ? "🔔 上破" : "🔻 下破"} ${raw.name || raw.code || ""} 框沿 ${raw.level} 现价 ${raw.price}`,
    };
  }
  // ② 信号告警（pushAlert：建仓 / 加仓 / 买卖）
  if (raw.type || raw.decision) {
    const _CN = { SELL_HIGH: "卖出", BUY_LOW: "买入", ADD_POS: "加仓", PANIC_SELL: "恐慌卖" };
    const isPos = raw.type === "建仓" || raw.type === "加仓";
    const label = isPos ? raw.type : (_CN[raw.decision] || raw.decision);
    const score = isPos ? Number(raw.composite_score) : Number(raw.score);
    return {
      id: s(raw.ts || raw.scan_time || "") + "|" + (isPos ? (raw.type === "建仓" ? "jiancang" : "add") : "signal") + "|" + s(raw.code || ""),
      ts: raw.scan_time != null ? s(raw.scan_time) : (raw.ts != null ? s(raw.ts) : null),
      kind: isPos ? (raw.type === "建仓" ? "jiancang" : "add") : "signal",
      code: raw.code != null ? s(raw.code) : null,
      name: raw.name != null ? s(raw.name) : null,
      side: isPos ? "buy" : (raw.decision === "SELL_HIGH" || raw.decision === "PANIC_SELL" ? "sell" : "buy"),
      level: null, price: null,
      score: isFinite(score) ? score : null,
      text: `${label}信号 ${raw.name || raw.code || ""}${isFinite(score) ? " " + score + "分" : ""}`,
    };
  }
  return null;
}

function buildWebhookPayload(evt) {
  if (!evt) return null;
  return {
    event: evt.kind || "alert",
    ts: evt.ts || new Date().toISOString(),
    code: evt.code || null,
    name: evt.name || null,
    side: evt.side || null,
    price: evt.price != null ? evt.price : null,
    level: evt.level != null ? evt.level : null,
    score: evt.score != null ? evt.score : null,
    text: evt.text || "",
  };
}

let _alertStream = [];
let _asOpen = false;
function alertStreamAdd(raw) {
  const evt = normalizeAlertEvent(raw);
  if (!evt || !evt.id) return;
  if (_alertStream.some(x => x.id === evt.id)) return;   // 按 id 去重（轮询重放不刷屏）
  if (!evt.ts) evt.ts = new Date().toISOString();
  _alertStream.unshift(evt);
  if (_alertStream.length > 100) _alertStream.length = 100;
  if (_asOpen) _renderAlertStream();
}
function toggleAlertStream() {
  _asOpen = !_asOpen;
  if (_asOpen) _renderAlertStream();
  else { const p = document.getElementById("paAlertStream"); if (p) p.remove(); }
}
function _renderAlertStream() {
  if (!_asOpen) return;
  const old = document.getElementById("paAlertStream");
  if (old) old.remove();
  const p = document.createElement("div");
  p.id = "paAlertStream";
  p.style.cssText = "position:fixed;left:10px;bottom:14px;z-index:2147483000;width:340px;"
    + "background:rgba(22,27,34,.96);border:1px solid #30363d;border-radius:8px;padding:8px;"
    + "box-shadow:0 8px 24px rgba(0,0,0,.6);color:#c9d1d9;font-size:11px;max-height:46vh;"
    + "overflow:auto;user-select:none";
  const hd = document.createElement("div");
  hd.style.cssText = "display:flex;justify-content:space-between;align-items:center;margin-bottom:6px";
  const tt = document.createElement("b");
  tt.textContent = `📡 告警流（${_alertStream.length}）`;
  const cl = document.createElement("button");
  cl.textContent = "✕";
  cl.title = "关闭";
  cl.style.cssText = "background:none;border:none;color:#8b949e;cursor:pointer;font-size:13px";
  cl.onclick = () => { _asOpen = false; p.remove(); };
  hd.appendChild(tt); hd.appendChild(cl);
  p.appendChild(hd);
  if (!_alertStream.length) {
    const em = document.createElement("div");
    em.setAttribute("class", "cell-dim");
    em.textContent = "还没有告警。画框上破/下破、建仓/加仓/买卖信号会滚进来。";
    p.appendChild(em);
  } else {
    _alertStream.forEach(evt => {
      const row = document.createElement("div");
      row.style.cssText = "padding:3px 0;border-bottom:1px solid rgba(48,54,61,.5);"
        + "font-family:var(--mono,monospace);line-height:1.5";
      const ts = (evt.ts || "").slice(11, 19);
      const col = evt.side === "up" || evt.side === "buy" ? "#f85149"
        : (evt.side === "down" || evt.side === "sell" ? "#3fb950" : "#c9d1d9");
      row.innerHTML = `<span style="color:#6e7681">${ts}</span> <span style="color:${col}">${esc(evt.text || "")}</span>`;
      p.appendChild(row);
    });
  }
  document.body.appendChild(p);
}

/* ---- 对象模板 + 磁吸（2026-11-14 owner：TradingView「对象模板 + 磁吸」落地）----
   模板：按现价 ±N% 一键设框（不用每次手填上下沿）；磁吸：拖框时上下沿自动吸到光标
   所在那根 K 线的 开/高/低/收 最近的价位。纯函数 node 单测直接跑。 */
function applyBoxTemplate(base, tpl) {
  const b = Number(base);
  if (!isFinite(b) || b <= 0 || !tpl || typeof tpl !== "object") return null;
  const pct = (v) => (v == null ? null : Number(v));
  const upP = pct(tpl.upperPct), dnP = pct(tpl.lowerPct);
  if (upP != null || dnP != null) {
    const upper = upP != null ? b * (1 + upP / 100) : null;
    const lower = dnP != null ? b * (1 - dnP / 100) : null;
    return {
      upper: upper != null ? +upper.toFixed(2) : null,
      lower: lower != null ? +lower.toFixed(2) : null,
    };
  }
  if (tpl.upper != null && tpl.lower != null) {
    return { upper: +Number(tpl.upper).toFixed(2), lower: +Number(tpl.lower).toFixed(2) };
  }
  return null;
}

const MAGNET_TOL_PCT = 0.2;   // 磁吸容差：现价的 0.2%
function magnetSnap(price, bar, tolPct) {
  const p = Number(price);
  if (!isFinite(p) || !Array.isArray(bar)) return p;
  const cand = [bar[0], bar[1], bar[2], bar[3]].map(Number).filter(isFinite);
  if (!cand.length) return p;
  const tol = (tolPct != null ? Math.abs(Number(tolPct)) : MAGNET_TOL_PCT) / 100;
  const eps = Math.abs(p) * tol;
  let best = p, bestD = Infinity;
  cand.forEach(c => { const d = Math.abs(c - p); if (d < bestD) { bestD = d; best = c; } });
  return bestD <= eps ? best : p;
}

let _magnetOn = false;
function onMagnetToggle() {
  _magnetOn = !!(document.getElementById("tgMagnet") || {}).checked;
}
async function applyBoxFromTemplate(pct) {
  if (!stockChartCode) { _paToast("先打开一张 K 线再套模板", "err"); return; }
  const base = _paCurrentPrice();
  if (base == null) { _paToast("取不到当前价，无法套模板", "err"); return; }
  const box = applyBoxTemplate(base, { upperPct: pct, lowerPct: pct });
  if (!box || box.upper == null || box.lower == null) return;
  try {
    const r = await apiCall("save_price_box", stockChartCode, box.upper, box.lower, null, null, base);
    if (!r || !r.ok) { _paToast("保存失败：" + ((r && r.error) || "后端未返回 ok"), "err"); return; }
    _paToast(`✅ 已按 ±${pct}% 设框 ${box.lower} ~ ${box.upper}`);
    await loadPriceAlerts(stockChartCode);
    _mwSyncBoxesNow();
    if (stockChartInst) renderStockChart(false);
  } catch (e) { _paToast("保存失败：" + (e && e.message ? e.message : e), "err"); }
}
function onBoxTemplateSel(sel) {
  const v = parseFloat(sel.value);
  sel.value = "";                 // 复位，方便连点同一项
  if (!isFinite(v)) return;
  applyBoxFromTemplate(v);
}

function renderStockChart(applyZoom = true) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（不丢帧）；状态都在模块级，重入安全
    _ensureEcharts().then(() => renderStockChart(applyZoom))
      .catch(e => console.error("[图表] K线 echarts 加载失败：", e));
    return;
  }
  // 2026-10-20：实时尾（1~5s）重绘时**不要**再写 dataZoom —— setOption 里的
  // start/end 会把用户正在拖动的滑杆弹回，表现为「看一会儿就缩放不了」。
  // 只有打开/切周期/点区间/点缩放按钮时才 applyZoom=true。
  const data = stockChartData;
  if (!data) return;
  let period = data.period_data[stockChartPeriod];
  // 30分/60分 取不到分时数据时后端不放该键（指数/em 标的、tushare 不可用且无本地缓存）
  // ⇒ 给明确提示而不是抛异常
  if (!period || !(period.dates || []).length) {
    if (stockChartInst) { stockChartInst.dispose(); stockChartInst = null; }
    document.getElementById("stockChart").innerHTML =
      '<div class="empty" style="color:#8b949e;padding-top:120px">该周期无分时数据（tushare 取不到，且本地无该标的缓存）</div>';
    return;
  }
  // Bar Replay：截到回放游标为止（未来那几根真的消失，不是遮罩）
  const _rp = _replaySlice(period, _replayCursor);
  if (_rp) period = _rp;
  // 2026-10-20：这两个**必须在函数最前面**——后面的「日线MA5参考线」会先用到，
  // 放在 maSeries 附近声明会触发 TDZ（Cannot access '_isIntradayPeriod' before initialization）。
  const _periodCn = ({ daily: "日", weekly: "周", monthly: "月",
    min5: "5分", min10: "10分", min30: "30分", min60: "60分", min120: "120分" })[stockChartPeriod] || stockChartPeriod;
  const _isIntradayPeriod = MIN_PERIODS.includes(stockChartPeriod);
  // 首次建实例 / 显式要求时才写 dataZoom；实时尾与 20s 轮询都不碰（防弹回）
  const _hadInst = !!stockChartInst;
  const _applyZoom = !!applyZoom || !_hadInst;
  const levels = data.levels;
  const cur = data.current_price;
  // 显示开关
  const showLevels = (document.getElementById("tgLevels") || {}).checked !== false;
  const showBoxes = (document.getElementById("tgBoxes") || {}).checked !== false;
  const showChannel = (document.getElementById("tgChannel") || {}).checked !== false;
  const showMA = (document.getElementById("tgMA") || {}).checked !== false;
  const showFib = (document.getElementById("tgFib") || {}).checked !== false;
  // 2026-11-11 owner：「K线图中的买卖点以及缺口的显示需要按钮控制」⇒ 工具栏恢复
  // 「缺口」「买卖点」两个开关。
  // 2026-12-06 owner：「K线图默认不显示买卖点」⇒ 买卖点默认**关**（勾选框要用户手动点开；
  // 元素不存在时也按关处理 —— 原来 `!== false` 会让缺元素=开）。缺口仍默认开。
  const showGaps = (document.getElementById("tgGaps") || {}).checked !== false;
  const showTrades = (document.getElementById("tgTrades") || {}).checked === true;
  // 背离标注（2026-10-19 owner）：后端按周期算好顶/底背离事件，前端直接画在对应 K 线上。
  const showDiv = (document.getElementById("tgDiv") || {}).checked !== false;
  /* 日线均线参考线开关（2026-10-22 owner）：非日线周期上叠的 日线 MA5/10/20/30/60 五条
     水平虚线，统一由工具栏「日线均线」控制。**2026-11-17 owner：默认关闭**（原来默认打开）。
     ⚠️ 别和 `maSeries`（当前周期自己的均线）混：分钟图上的 MA5 是"5 根 10min=50 分钟"，
     这里的"日线MA5"是 5 个交易日。 */
  const _dmaTgl = document.getElementById("tgDailyMA");
  const showDailyMA = !!(_dmaTgl && _dmaTgl.checked);     // 缺元素/未勾选 ⇒ 不画（默认关）
  // 形态自动标注（2026-11-14）：K 线形态叠加（吞没/锤子/射击之星/十字星/孕线）
  const showPattern = (document.getElementById("tgPattern") || {}).checked !== false;

  // markLine: 支撑/压力 — 去重降密度 + 精简标签
  function dedupeLines(items) {
    const seen = {};
    return items.filter(it => {
      const k = Math.round(it.yAxis * 100);
      if (seen[k]) return false;
      seen[k] = true;
      return true;
    }).slice(0, 5);  // 最多 5 条，避免线太密集
  }
  const supportLines = dedupeLines(levels.supports.map(s => ({
    yAxis: s.price, lineStyle: { color: "#3fb950", type: "dashed", width: 1 },
    label: { formatter: `${s.price}`, color: "#3fb950", fontSize: 9, position: "insideEndBottom" },
  })));
  const resistanceLines = dedupeLines(levels.resistances.map(r => ({
    yAxis: r.price, lineStyle: { color: "#f85149", type: "dashed", width: 1 },
    label: { formatter: `${r.price}`, color: "#f85149", fontSize: 9, position: "insideEndTop" },
  })));
  // 现价线（2026-10-17）：原来是不管涨跌都金色的细实线，几乎读不出来。
  // 改成**按当日涨跌着色**的虚线 + 右端价格胶囊，一眼看到"现在在哪、比昨天红还是绿"。
  const _oC = (period.ohlc && period.ohlc.length) ? period.ohlc[period.ohlc.length - 1] : null;
  const _pC = (period.ohlc && period.ohlc.length > 1) ? period.ohlc[period.ohlc.length - 2][1] : null;
  const _nowUp = _oC && _pC != null ? _oC[1] >= _pC : true;
  const _nowCol = _nowUp ? "#f85149" : "#3fb950";
  // 2026-10-20 owner：「价格显示的位置会遮挡 K 线的更新」——原来价格胶囊是 markLine 的
  // `insideEndTop` 标签，画在网格**内部右端**，正好压住最新那几根 K 线；盘中每 0.5s 刷一次
  // 等于一直挡着最该看的那几根。现在**只留虚线**，价格胶囊改画在网格右侧留白里（见
  // `_updateNowTag` + grid.right 20→58），不再占数据区。
  const currentLine = { yAxis: cur,
    lineStyle: { color: _nowCol, width: 1, type: "dashed", opacity: .85 },
    label: { show: false } };

  /* 图上叠加的**日线**均线参考线（2026-11-20 owner：均线统一改斐波那契 5/13/21/34/55）。
     与「本周期均线」(maSeries) 不是一回事：分钟图的 MA5 = 5 根该周期 K，
     这里的「日线MA5」= 5 个交易日。取值 = `period_data.daily.ma[i]` 的最新一格；
     索引与后端 `_CHART_MA_PERIODS` 一致（0=MA5、1=MA13、2=MA21、3=MA34、4=MA55）。
     日线 tab 本身就是这些曲线，不重复叠线；标签用 distance 错开，价位接近也不叠。 */
  const _dailyMa = (((data.period_data || {}).daily || {}).ma) || [];
  const _lastMa = (i) => {
    const a = _dailyMa[i];
    return (a && a.length) ? a[a.length - 1] : null;
  };
  // 2026-12-06：与新的同花顺均线色一致（白/黄/品红/绿/蓝），靠虚线线型区分"日线参考"
  const _DMA_DEFS = [
    { i: 0, p: 5, color: "#ffffff", pos: "insideStartTop", dist: 0 },
    { i: 1, p: 13, color: "#ffd000", pos: "insideStartBottom", dist: 0 },
    { i: 2, p: 21, color: "#ef39b2", pos: "insideStartBottom", dist: 17 },
    { i: 3, p: 34, color: "#16c060", pos: "insideStartTop", dist: 17 },
    { i: 4, p: 55, color: "#2b8ed6", pos: "insideStartBottom", dist: 34 },
  ];
  const _dmaVals = _DMA_DEFS.map(o => _lastMa(o.i));
  const _dma5 = _dmaVals[0], _dma13 = _dmaVals[1];
  const dailyMaLines = (showDailyMA && stockChartPeriod !== "daily")
    ? _DMA_DEFS.map((o, j) => {
        const v = _dmaVals[j];
        return (v == null) ? null : {
          yAxis: v,
          lineStyle: { color: o.color, type: "dashed", width: 1.4, opacity: .95 },
          label: { formatter: `日线MA${o.p} ${fmt(v, 2)}`, color: o.color,
                   fontSize: 9, position: o.pos, distance: o.dist },
        };
      }).filter(Boolean)
    : [];

  // 黄金分割（斐波那契回撤/扩展）：跟随当前 Tab；后端已按周期各算一份
  const fib = (period.fib && period.fib.available) ? period.fib : null;
  const fibActive = !!(fib && showFib);
  // 回撤位=区间内潜在支撑阻力(虚线)；扩展位=突破后目标(点线)；0.618 黄金位加粗标 ★
  // 标签置于左端(insideStartTop)，与支撑压力的右端标签错开，避免重叠
  const fibLines = fibActive ? fib.levels.map(lv => {
    const col = lv.side === "support" ? "#3fb950" : "#f85149";
    const isExt = lv.kind === "extension";
    // 关键位 = 黄金位 + 38.2/50（最常看的三条）；其余只画线、调淡，避免标签堆叠
    const isKey = lv.golden || lv.ratio === 0.382 || lv.ratio === 0.5;
    return {
      yAxis: lv.price,
      lineStyle: { color: col, type: isExt ? "dotted" : "dashed",
        width: lv.golden ? 1.8 : (isKey ? 1.2 : 1),
        opacity: lv.golden ? 1 : (isKey ? .85 : .45) },
      // 标签只写比例：价格可从左侧 Y 轴读到，精确值与距现价 % 见悬停 tooltip。
      // 之前写全「78.6% 4057.239」→ 5~7 条长标签堆在左端，太密看不清。
      label: { formatter: `${lv.golden ? "★" : ""}${lv.label}`,
        color: col, fontSize: 9, fontWeight: isKey ? "bold" : "normal",
        position: "insideStartTop",
        // 底衬：标签会压到K线柱体上，无底衬读不清。图表在 .modal 的白底上，
        // 故用白底 + 同色描边（深色底衬在浅色主题里是突兀的黑块）
        backgroundColor: "rgba(255,255,255,.92)", borderColor: col, borderWidth: 1,
        borderRadius: 3, padding: [1, 3] },
    };
  }) : [];
  // 锚点连线：标出这段比例位取自哪一段摆动，便于人工核查
  const fibAnchor = fibActive
    && fib.swing.low.index < period.dates.length && fib.swing.high.index < period.dates.length
    ? {
      name: "黄金分割锚点", type: "line", xAxisIndex: 0, yAxisIndex: 0,
      data: period.dates.map((_, i) => i === fib.swing.low.index ? fib.swing.low.price
        : i === fib.swing.high.index ? fib.swing.high.price : null),
      connectNulls: true, silent: true, z: 2,
      symbol: "circle", symbolSize: 5,
      lineStyle: { color: "#8b949e", width: 1, type: "dotted", opacity: .55 },
      itemStyle: { color: "#8b949e" },
    } : null;

  // 初始视窗：按「根数」而非百分比 —— 后端有 800 根日线，按百分比会让每根蜡烛只剩 ~3px。
  //   ① 用户手动缩放过 → 原样沿用（10s 刷新重建图表时不能被弹回默认窗口）
  //   ② 用户显式选过区间 → 严格按所选根数（显式选择优先，不为锚点放宽）
  //   ③ 默认 → 按 DEFAULT_BARS 根；万一锚点更早再放宽到能看见它
  //      （锚点连线落在视窗外则比例位来源无从核对）
  const nBars = period.dates.length;
  const rangeSel = stockChartRange[stockChartPeriod];   // undefined=默认 null=全部
  let zStart;
  if (stockChartZoom) {
    zStart = stockChartZoom.start;
  } else if (rangeSel !== undefined) {
    zStart = barsToZStart(nBars, rangeSel);
  } else {
    zStart = barsToZStart(nBars, DEFAULT_BARS[stockChartPeriod] || DEFAULT_BARS.daily);
    if (fibActive && nBars > 1) {
      const aMin = Math.min(fib.swing.low.index, fib.swing.high.index);
      const pad = Math.max(3, nBars * 0.02);
      zStart = Math.min(zStart, Math.max(0, (aMin - pad) / (nBars - 1) * 100));
    }
  }
  const zEnd = stockChartZoom ? stockChartZoom.end : 100;

  /* 2026-11-03 owner：「K线图也要支持 MACD 第一根红需要标记出来」——
     只在**当前可视窗口**里找 hist 由 ≤0 转 >0 的首根（全历史 800+ 根会标满屏）。
     口径与多窗口 `_mwOption` 完全一致（hist[i-1] ≤ 0 < hist[i]）：
       · 每个翻红首根：亮红 #ff3b30 + 白边；
       · 最近一次：柱顶白边红三角 + 竖向虚线 +「翻红」标签。 */
  const _macdHist = ((period.macd || {}).hist) || [];
  const _mN = _macdHist.length;
  const _mI0 = _mN > 1 ? Math.max(0, Math.floor(zStart / 100 * (_mN - 1))) : 0;
  const _mI1 = _mN > 1 ? Math.min(_mN - 1, Math.ceil(zEnd / 100 * (_mN - 1))) : 0;
  const _mFlips = [];
  for (let i = Math.max(1, _mI0); i <= _mI1; i++) {
    const _a = Number(_macdHist[i - 1]), _b = Number(_macdHist[i]);
    if (isFinite(_a) && isFinite(_b) && _a <= 0 && _b > 0) _mFlips.push(i);
  }
  const _mFlipLast = _mFlips.length ? _mFlips[_mFlips.length - 1] : -1;
  const _mFlipSet = new Set(_mFlips);

  // 标题：通道(左) + 黄金分割锚点说明(右)
  const titles = [];
  if (data.channel && data.channel.direction !== "flat") {
    titles.push({
      text: (data.channel.direction === "up" ? "↗ 上行通道" : "↘ 下行通道")
        + (data.channel.reversal ? "  ↺ 通道反转" : ""),
      left: 6, top: 2,
      textStyle: { color: data.channel.direction === "up" ? "#f85149" : "#3fb950",
        fontSize: 11, fontWeight: "bold" },
    });
  }
  if (fibActive) {
    const sw = fib.swing, up = fib.direction === "up";
    titles.push({
      text: `黄金分割 · ${up ? "上涨" : "下跌"}摆动${fib.fallback ? "(区间降级)" : ""} `
        + `${up ? `${sw.low.date} 低 → ${sw.high.date} 高` : `${sw.high.date} 高 → ${sw.low.date} 低`}`
        + ` (+${sw.amplitude_pct}%)`,
      right: 6, top: 2,
      textStyle: { color: "#8b949e", fontSize: 10 },
    });
  }

  // 箱体标注（半透明矩形）：根据质量评分着色 — P2前端适配
  // 绿色:quality_score>=7 | 黄色:5-7 | 红色:<5(信号级) | 灰色:无评分(历史)
  const boxes = data.boxes || [];
  const boxIdx = period.dates;  // 当前周期的日期数组
  // 箱体起止是**日线口径的 YYYY-MM-DD**，而分钟周期的时间轴是 "YYYY-MM-DD HH:MM" ⇒
  // 精确 indexOf 在分钟图上必然落空、箱体静默消失。按**日期前缀**取落在区间内的首/末根。
  const _dayOf = (s) => String(s).slice(0, 10);
  const _boxRange = (dates, start, end) => {
    const s = _dayOf(start), e = _dayOf(end);
    let i0 = -1, i1 = -1;
    for (let i = 0; i < dates.length; i++) {
      const d = _dayOf(dates[i]);
      if (d < s) continue;
      if (d > e) break;
      if (i0 < 0) i0 = i;
      i1 = i;
    }
    return i0 < 0 ? null : [i0, i1];
  };
  /* 箱体色块（2026-10-28 修）：`boxAreas` 在早前某次重构里**构造代码丢了、只剩引用**，
     只要勾上「箱体」`renderStockChart` 就会抛 ReferenceError 把整张图带崩。
     这里用上面现成的 `_boxRange` 补回来；任何异常都退回空数组。 */
  const boxAreas = (() => {
    if (!showBoxes) return [];
    try {
      const out = [];
      (boxes || []).forEach(b => {
        if (!b || b.start == null || b.end == null) return;
        const r = _boxRange(boxIdx, b.start, b.end);
        const lo = Number(b.low), hi = Number(b.high);
        if (!r || !isFinite(lo) || !isFinite(hi) || lo === hi) return;
        out.push([{
          xAxis: r[0], yAxis: Math.max(lo, hi),
          itemStyle: { color: "rgba(210,153,34,.10)", borderColor: "rgba(210,153,34,.6)",
                       borderWidth: 1, borderType: "dashed" },
          label: { show: false }, name: `箱体 ${lo}~${hi}`,
        }, { xAxis: r[1], yAxis: Math.min(lo, hi) }]);
      });
      return out;
    } catch (e) { return []; }
  })();

  /* 缺口（2026-10-17 owner：「用颜色将区域显示出来」）—— 逻辑已抽到 `buildGapAreas`，
     六宫格复用同一套口径（2026-10-21 owner：多窗口里也要看到缺口）。 */
  // 2026-10-26 owner：「在日线级别要把缺口显示出来」——窗口从 15 天放宽到 250 天
  // （默认视窗是近 1 年 ≈250 根，15 天只看得到最近两周的缺口，大半屏都没有）。
  // 缺口：先清空点击命中表，再按「本票本周期隐藏了哪些」打标/过滤（点一下隐藏、再点恢复）
  _gapRects = [];
  const gapAreas = showGaps
    ? _gapTagAndFilter(buildGapAreas(period.ohlc, period.dates, 250), period.dates, "g") : [];
  // 跳空开盘（昨收→今开，≥1%）——与「真缺口（区间不重叠）」分开画，见 buildOpenGapAreas 注释
  const openGapAreas = showGaps
    ? _gapTagAndFilter(buildOpenGapAreas(period.ohlc, period.dates, 250), period.dates, "o") : [];
  _gapSyncButton();                    // 「👁 缺口(n)」有隐藏才显示

  /* 成交额（亿元）+ 量能均线（2026-10-20 owner：量能窗口要「美化、醒目」）。
     单根柱子只能看出"今天放没放量"，**均线才看得出量能趋势**（东财的量能面板就是
     柱子 + 两条均线）。单位统一换成亿 —— 和 y 轴刻度同一口径，不用心算。
     没有成交额（老 payload）时整块为 null，下面的 series 自动回落成交量。 */
  const _hasAmt = Array.isArray(period.amount) && period.amount.length === period.dates.length;
  const _amtYi = _hasAmt
    ? period.amount.map(v => (v == null || isNaN(Number(v))) ? null : Number(v) / 1e8)
    : null;
  const _maOf = (arr, n) => {
    if (!arr) return null;
    const out = new Array(arr.length).fill(null);
    let sum = 0, cnt = 0;
    for (let i = 0; i < arr.length; i++) {
      const v = arr[i];
      if (v != null) { sum += v; cnt++; }
      if (i >= n) { const old = arr[i - n]; if (old != null) { sum -= old; cnt--; } }
      if (i >= n - 1 && cnt === n) out[i] = Math.round(sum / n * 100) / 100;
    }
    return out;
  };

  /* 2026-10-25 owner：「成交量部分画一条平均成交量，用来测主力行为」——窗口定 **60**。
     依据是全市场前复权日线的实测（doc/research/2026-10-25_成交量均线窗口实验.md）：
       · 量比 = 当日量 / 前 N 日均量（**不含当日**），N 从 5→60→250 量比的横截面 IC
         单调变负；N=60 已吃掉大部分（IC5 −0.053 / t −11.7），再拉长剩下的只是
         「长期高换手股本来就跑输」这个慢变量（MA20/MA120 那一半），对看单张图没用。
       · 实测档位（556 只 × 3512 日，减当日全市场均值去 beta）：量比 <1.5 未来 5 日不跑输；
         ≥2.0 超额 −0.31%（t −4.6）；≥3.0 超额 −0.97%（t −9.7）。分年 2023~2026 全为负。
       · 60 日基准**不会被单日异动自身抬高** ⇒ 持续几周的「量堆」能一直站在线上，
         这正是看主力吸筹/出货要的形状；MA5 那种短基准第二周就把异动吸收进基准了。
     ⚠️ 线画在**实际画出来的那条序列**上（有成交额画成交额、没有画成交量·手），
        不是固定成交量 —— 否则和柱子不同口径，看着像两条互相矛盾的量。 */
  const _voltSeries = _hasAmt ? _amtYi
    : (Array.isArray(period.volume)
        ? period.volume.map(v => (v == null || isNaN(Number(v))) ? null : Number(v))
        : []);
  const _voltUnit = _hasAmt ? "成交额" : "成交量";
  /* 密集成交区（2026-11-02 实验）：按钮「◫ 密集区」开着才算。窗口=最近 250 根，
     权重沿用上面这条量能序列（有成交额用成交额，没有用成交量）。 */
  const _vp = _vpOn ? buildVolumeProfile(period.ohlc, _voltSeries, 250, 60) : null;
  // 右侧直方图的位置：grid.right 从 58 → 112，多出来的 54px 只放量价分布，不压 K 线。
  // 数据不足（_vp=null）时不加宽，避免留一块空白。
  const _vpRight = _vp ? 112 : 58;
  const vpSeries = _vp ? _vpSeriesOption(_vp.profile, _vpRight, _vpRight - 62, 4) : null;
  const _voltMa5 = _maOf(_voltSeries, 5);
  const _voltMa10 = _maOf(_voltSeries, 10);
  const _voltMaBase = _maOf(_voltSeries, VOL_MA_BASE);
  /* 量比 = 当日 / **前** N 日均量（**不含当日**）—— 与实验口径一致；直接用线上的值
     （含当日的 N 日均量）会把今天的量自己也算进分母，放量日会被系统性地低估。
     所以取前一格的线值：`_maOf` 在第 i-1 格 = mean(i-N … i-1)。 */
  const _volRatio = (i) => {
    const v = _voltSeries ? _voltSeries[i] : null;
    const b = _voltMaBase && i > 0 ? _voltMaBase[i - 1] : null;
    if (v == null || b == null || !(b > 0)) return null;
    return v / b;
  };

  const maSeries = period.ma.map((maArr, i) => {
    const _isYear = MA_PERIODS[i] === 233;         // 233 = 年线（2026-11-20 起替代 365）
    const _isLong = MA_PERIODS[i] === 610;         // 610 = 长线（金色；同花顺没有这一条）
    const _color = _isYear ? MA365_COLOR
      : (_isLong ? MA_LONG_COLOR
        : (MA_PERIODS[i] === 144 ? MA144_COLOR : MA_COLORS[i]));
    return {
      name: `MA${MA_PERIODS[i]}` + (_isYear ? "（年线）" : ""),
      type: "line", data: maArr, symbol: "none",
      z: 2,
      // 2026-12-06：全部实线 1px（同花顺没有虚线/点线均线，靠颜色区分）
      lineStyle: { width: _isLong ? 1.5 : 1, color: _color },
      // ⚠️ **必须同时给 itemStyle.color**（2026-10-16 owner 报"图例颜色和线不一样"）：
      //    ECharts 的**图例图标**取 `itemStyle.color`，只给 `lineStyle.color` 时图例回落到
      //    默认调色板 ⇒ 图例是 A 色、线是 B 色。凡是想让图例跟着线走的 series 都要两处同色。
      itemStyle: { color: _color }, connectNulls: true,
    };
  });

  /* 2026-10-25 owner：5 分钟档加两条参考线 —— ① 当日 VWAP ② 当日 0 轴（昨收）。
     · VWAP = 日内累计成交额 / 累计成交量（每天开盘重置）；amount 缺失时用典型价×量回落。
       ⚠️ volume 是「手」、amount 是「元」⇒ 每股均价要 /(量×100)。
     · 0 轴 = 每个交易日的**昨收**（用分钟序列自己推：换日时取前一日最后一根收盘），
       step 线连接 ⇒ 跨日跳空看得见；窗口第一个交易日没有昨收 ⇒ null 不画。
     只对 min5 生效（owner 指定），其它周期保持原样。 */
  const _isMin5 = String(stockChartPeriod || "") === "min5";
  let vwapSeries = null, zeroSeries = null;
  if (_isMin5) {
    const _iz = buildIntradayVwapZero(period.dates, period.ohlc, period.volume, period.amount);
    if (_iz.vwap.some(v => v != null)) {
      vwapSeries = { name: "VWAP(日内)", type: "line", data: _iz.vwap, symbol: "none", z: 3,
        xAxisIndex: 0, yAxisIndex: 0, connectNulls: false,
        lineStyle: { width: 2, color: "#f0b429" }, itemStyle: { color: "#f0b429" } };
    }
    if (_iz.zero.some(v => v != null)) {
      zeroSeries = { name: "昨收(0轴)", type: "line", data: _iz.zero, symbol: "none", z: 1,
        xAxisIndex: 0, yAxisIndex: 0, connectNulls: false, step: "end",
        lineStyle: { width: 1, color: "#8b949e", type: "dashed" }, itemStyle: { color: "#8b949e" } };
    }
  }

  // 复用实例：原来每次渲染都 dispose+init 整个 ECharts（每 10s 一次 + 每次勾选图层一次），
  // 1650 根K线 × ~16 条 series 重建一遍 ⇒ 明显卡顿。改为只 setOption，用 replaceMerge:["series"]
  // 处理勾选导致的 series 数量变化，实例/DOM/dataZoom/交互状态全部保留。
  // dispose 只发生在三处：closeStockChart、openStockChart 换票、缺数据守卫。
  const el = document.getElementById("stockChart");
  const _firstInit = !stockChartInst;
  if (_firstInit) {
    _chartSeriesKeys = null;                 // 新实例 ⇒ 上一次的 series 指纹作废
    // 清掉占位文本（'加载中...' / '该周期无分时数据'）：echarts.init 是**追加**一个 div，
    // 不清的话占位文字会一直留在图下面。仅首帧清 —— 复用时清会毁掉画布。
    el.innerHTML = "";
    stockChartInst = echarts.init(el);
    window.stockChartInst = stockChartInst;  // 暴露供调试/检查
    // 容器尺寸一变就 resize（最大化 / 还原 / 窗口拉伸都覆盖；见 _attachChartResize 注释）
    _attachChartResize(el);
  }

  // 背离点：后端按周期给 {index,type(顶/底),price,consec,dif}；只画落在当前序列内的。
  const divEvents = (showDiv && data.divergence && data.divergence[stockChartPeriod]) || [];
  const divByIndex = {};
  divEvents.forEach(e => {
    if (e && e.index >= 0 && e.index < period.dates.length) divByIndex[e.index] = e;
  });
  const divSeries = Object.keys(divByIndex).length ? [{
    name: "背离", type: "scatter", xAxisIndex: 0, yAxisIndex: 0, z: 12,
    data: Object.values(divByIndex).map(e => {
      const top = e.type === "顶";
      return {
        value: [e.index, e.price],
        // 顶背离：红色倒三角压在峰顶上方；底背离：绿色正三角托在谷底下方。
        symbol: "triangle", symbolRotate: top ? 180 : 0, symbolSize: 12,
        symbolOffset: [0, top ? -14 : 14],
        itemStyle: { color: top ? "#f85149" : "#3fb950", borderColor: "#fff", borderWidth: 1 },
        label: {
          show: true, formatter: (top ? "顶背离" : "底背离")
            + (e.source === "hist_fade" ? "·柱" : "") + (e.consec ? "·连" : ""),
          position: top ? "top" : "bottom", distance: 4, fontSize: 9, fontWeight: "bold",
          color: top ? "#f85149" : "#3fb950",
          backgroundColor: "rgba(255,255,255,.92)",
          borderColor: top ? "#f85149" : "#3fb950", borderWidth: 1,
          borderRadius: 3, padding: [1, 3],
        },
      };
    }),
  }] : [];

  /* ---- 成交买卖点 B/S 标记（2026-10-21 owner）----
     后端 payload.trades = [{ts, side:"B"/"S", qty, price, account}]（当前图表 code 的
     券商真实成交行，时间升序）。叠在 K 线主图的 scatter 系列（不用 markPoint ——
     bar 索引映射更稳）。
     归桶口径：分钟 K 线时间是**右端**（14:55 的 5min 根覆盖 14:50~14:55），
     成交按 (bar_t - period分钟, bar_t] 归桶（14:55:27 ⇒ 15:00 那根）；
     日线按日期精确落；周/月落进 (上一根日期, 本根日期] 区间。
     序列范围外的成交不画；time 为空的老行（ts 只带日期）分钟图跳过。 */
  const _trades = (showTrades && Array.isArray(data.trades)) ? data.trades : [];
  const _pMin = ({ min5: 5, min10: 10, min30: 30, min60: 60, min120: 120 })[stockChartPeriod] || 0;
  const tradeByIndex = {};   // "barIndex|B"/"barIndex|S" → {side, qty, amt, count, accounts}
  if (_trades.length) {
    const _dates = period.dates, _n = _dates.length;
    // 预计算每根的 (日期, 右端分钟数)；日/周/月只用日期比，右端分钟恒 0 不参与。
    const _barDate = new Array(_n), _barEnd = new Array(_n);
    for (let i = 0; i < _n; i++) {
      const s = String(_dates[i]);
      _barDate[i] = s.slice(0, 10);
      _barEnd[i] = _pMin
        ? Number(s.slice(11, 13)) * 60 + Number(s.slice(14, 16))
          + (Number(s.slice(17, 19)) || 0) / 60
        : 0;
    }
    let bi = 0;   // 双指针：trades 与 bar 同为升序，单边推进不回退
    for (const t of _trades) {
      const ts = String((t && t.ts) || "");
      const tDate = ts.slice(0, 10);
      if (!tDate) continue;
      if (_pMin) {
        if (ts.length < 19) {
          // ⚠️ 2026-10-21：老台账很多行**只有日期没有成交时间**（实测 74 只有成交的票里
          //    只有 7 只带时间）。原来这些在分钟图上直接跳过 ⇒ owner 打开 5 分钟线
          //    「一条买卖点都没有」。现在落到**当日首根**占位，并标 `approx`
          //    （半透明 + tooltip 注明"时间未知"），既不丢信息也不假装精确。
          while (bi < _n && _barDate[bi] < tDate) bi++;
          if (bi >= _n) break;
          if (_barDate[bi] !== tDate) continue;
          const side0 = t.side === "S" ? "S" : "B";
          const k0 = bi + "|" + side0;
          const q0 = Number(t.qty) || 0, p0 = Number(t.price) || 0;
          const a0 = tradeByIndex[k0] || (tradeByIndex[k0] = {
            side: side0, qty: 0, amt: 0, count: 0, accounts: {}, approx: false });
          a0.qty += q0; a0.amt += p0 * q0; a0.count += 1; a0.approx = true;
          if (t.account) a0.accounts[t.account] = true;
          continue;
        }
        const tMin = Number(ts.slice(11, 13)) * 60 + Number(ts.slice(14, 16))
          + (Number(ts.slice(17, 19)) || 0) / 60;
        while (bi < _n && (_barDate[bi] < tDate
          || (_barDate[bi] === tDate && _barEnd[bi] < tMin))) bi++;
        if (bi >= _n) break;                        // 之后的成交更晚，必然也出界
        // 落在 (bar_t - p, bar_t] 之外（如早于当日首根 / 午休空档）⇒ 不属于任何桶
        if (_barDate[bi] !== tDate || _barEnd[bi] - _pMin >= tMin) continue;
      } else {
        while (bi < _n && _barDate[bi] < tDate) bi++;
        if (bi >= _n) break;
        if (stockChartPeriod === "daily") {
          if (_barDate[bi] !== tDate) continue;     // 日线按日期精确落
        } else if (bi === 0) {
          // 周/月首根起点未知 ⇒ 按周期估下界（周 7 天 / 月 31 天），早于它的不画
          const _lb = new Date(_barDate[0] + "T00:00:00");
          _lb.setDate(_lb.getDate() - (stockChartPeriod === "weekly" ? 7 : 31));
          const _lbS = _lb.getFullYear() + "-" + String(_lb.getMonth() + 1).padStart(2, "0")
            + "-" + String(_lb.getDate()).padStart(2, "0");
          if (tDate < _lbS) continue;
        }
      }
      const side = t.side === "S" ? "S" : "B";
      const k = bi + "|" + side;
      const q = Number(t.qty) || 0, p = Number(t.price) || 0;
      // 同一根 bar 同方向多笔 ⇒ 聚合成一个标记：数量合计、均价按数量加权、笔数进 tooltip
      const agg = tradeByIndex[k]
        || (tradeByIndex[k] = { side, qty: 0, amt: 0, count: 0, accounts: {} });
      agg.qty += q; agg.amt += p * q; agg.count += 1;
      if (t.account) agg.accounts[t.account] = true;
    }
  }
  // 买=红 ▲ 托在该根 low 下方；卖=绿 ▼ 压在该根 high 上方。
  // 配色依据：与全图涨跌语义同源的 #f85149/#3fb950（涨红跌绿 A 股惯例，K线柱体、
  // 背离三角、支撑压力线同一对色，已在该深底画布 #0d1117 上通过 dataviz 校验），
  // 白描边保证压在红/绿蜡烛上仍读得出。
  const tradeSeries = Object.keys(tradeByIndex).length ? [{
    name: "成交", type: "scatter", xAxisIndex: 0, yAxisIndex: 0, z: 13,
    data: Object.keys(tradeByIndex).map(k => {
      const i = Number(k.split("|")[0]);
      const a = tradeByIndex[k];
      const buy = a.side === "B";
      const bar = period.ohlc[i] || [];
      const anchor = buy ? bar[2] : bar[3];          // ohlc=[open,close,low,high]
      if (anchor == null) return null;
      return {
        value: [i, anchor],
        symbol: "triangle", symbolRotate: buy ? 0 : 180, symbolSize: 11,
        symbolOffset: [0, buy ? 13 : -13],
        itemStyle: { color: buy ? "#f85149" : "#3fb950",
                     borderColor: "#fff", borderWidth: 1,
                     opacity: a.approx ? 0.55 : 1 },   // 时间未知（按当日首根占位）⇒ 半透明
      };
    }).filter(Boolean),
  }] : [];

  if (_applyZoom) stockChartAppliedZoom = { start: zStart, end: zEnd };
  stockChartZoomGuardUntil = Date.now() + 500;   // 忽略本次 setOption 补发的 dataZoom 事件
  _chartLog("render", JSON.stringify({
    applyZoom: !!applyZoom, _applyZoom: _applyZoom, hadInst: _hadInst,
    period: stockChartPeriod, zoom: stockChartZoom, zStart: zStart, zEnd: zEnd,
    n: nBars, first: (period.dates || [])[0], last: (period.dates || []).slice(-1)[0],
  }));
  const _opt = {
    // 2026-10-17 owner：K线图用**深色画布**（独立的深色主题，不是把浅色反相）。
    // 2026-12-06 owner：「颜色无限度逼近同花顺」⇒ 画布 #1c1d21（同花顺截图取样）。
    backgroundColor: "#1c1d21",
    // 2026-10-17：首帧播一次入场动画（只有初次 init 时），后续 10s 重绘保持静态，避免闪。
    animation: _firstInit, animationDuration: 340, animationEasing: "cubicOut",
    // 2026-10-16 owner：「打开K线图只默认开启 5日/10日/20日均线」。
    // ⚠️ 两条纪律：
    //   ① `selected` **只列要关掉的项** —— ECharts 对未列出的项默认 true，所以 K线/成交量/
    //      MACD/RSI/支撑压力/通道 不受影响（列全了反而会把它们一起关掉）。
    //   ② `selected` **只在首帧给** —— 图每 10s 会 `setOption` 重绘一次，每次都带
    //      `selected` 会把**用户手动勾的图例选择冲掉**。首帧 = `echarts.init` 那一次，
    //      而"换票/关窗"都会 dispose ⇒ 每次**重新打开**都回到这套默认，正是 owner 要的。
    legend: {
      // 2026-10-17：原 top:0 且无 left/right —— 和左上角的「通道/黄金分割」标题**叠在一起**，
      // 一长串图例挤成一坨（用户截图里的"显示不够好"有一半是这个）。挪到标题下方并限宽。
      top: 20, left: 8, right: 8, itemGap: 9, itemWidth: 14, itemHeight: 8,
      textStyle: { color: "#b4b6b8", fontSize: 10 }, type: "scroll",
      ...(_firstInit ? {
        // 2026-10-22 owner：「均线显示不正常 / 线没画出来」——根因是这里**默认把
        // MA30/MA60/MA180/MA365 设成 hidden**（2026-10-17 为少点杂乱），可图例上仍列着、
        // tooltip 也照报 MA180=23.23，看着就像"画丢了"。
        // 现在**均线默认全显示**（7 条），只把 BOLL 三轨继续默认关；想清爽就在图例上点掉。
        selected: { BOLL中: false, BOLL上: false, BOLL下: false },
      } : {}),
    },
    // 恒常给 title（哪怕空数组）：实例复用后不再 dispose，缺省时旧标题会残留在图上
    title: titles,
    tooltip: { trigger: "axis", axisPointer: { type: "cross" }, backgroundColor: "rgba(22,27,34,.96)",
      borderColor: "#30363d", borderWidth: 1, borderRadius: 8, padding: [8, 10],
      extraCssText: "box-shadow:0 10px 28px rgba(15,23,42,.28);backdrop-filter:blur(2px);",
      textStyle: { color: "#e6edf3", fontSize: 11 },
      formatter: function (ps) {
        const k = ps.find(p => p.seriesName === "K线");
        if (!k) return "";
        const i = k.dataIndex;
        const ohlc = period.ohlc[i];
        if (!ohlc) return "";
        const o = ohlc[0], c = ohlc[1], lo = ohlc[2], hi = ohlc[3];
        const prevC = i > 0 ? period.ohlc[i - 1][1] : null;
        const chgPct = prevC ? (c - prevC) / prevC * 100 : null;
        const up = chgPct != null && chgPct >= 0;
        const col = up ? "#f85149" : "#3fb950";
        const chgTxt = chgPct == null ? "—" : `${up ? "+" : ""}${chgPct.toFixed(2)}%`;
        const vol = period.volume[i];
        const volTxt = vol != null
          ? (vol >= 1e8 ? (vol / 1e8).toFixed(2) + "亿" : (vol / 1e4).toFixed(2) + "万") : "—";
        // 成交额（2026-10-20 owner 要的是**成交额**不是成交量）：有就用它，没有才回落"手"
        const _amtV = (period.amount && period.amount[i] != null) ? Number(period.amount[i]) : null;
        const amtTxt = (_amtV != null && !isNaN(_amtV)) ? (_amtV / 1e8).toFixed(2) + " 亿" : null;
        // 2026-10-20 owner：「10 分图上的文字看不懂，更没法用来决策」⇒ 每个数字都带**标签+单位**，
        // 且把「本周期均线」与「日线虚线」分成两组讲清口径，再给两句能直接读的判定。
        // ⚠️ `_dma5/_dma10/_dma20` 是**最新**日线的值（不是这根 K 线当天的）⇒ 只在
        //    悬停的是最后一个交易日的桶时才显示，否则等于把未来的线画到过去上。
        // 价格**定宽**输出（与本仓「涨跌幅必须两位」同一条纪律）：`fmt` 是最大小数位，
        // 会把 58.10 打成 58.1、几行数字对不齐；ETF/低价标的（<5 元）用三位小数，别把 0.612 压成 0.61。
        const _px = (v) => (v == null || v === "" || isNaN(Number(v))) ? "—"
          : Number(v).toFixed(Math.abs(Number(v)) < 5 ? 3 : 2);
        // 标签跟随后端数组顺序（斐波那契 5/13/21/34/55/89/144 + 年线 233 + 长线 610）
        const _maLab = MA_PERIODS.map(n => `MA${n}`);
        const _maCells = (period.ma || []).map((arr, j) =>
          arr[i] != null ? `${_maLab[j]} <b>${_px(arr[i])}</b>` : null).filter(Boolean);
        const _ma5 = (period.ma && period.ma[0]) ? period.ma[0][i] : null;
        const _ma21 = (period.ma && period.ma[2]) ? period.ma[2][i] : null;
        // 这根 K 线自身的强度：收盘落在当根区间的哪个位置（0%=最低，100%=最高）
        const _posBar = (hi != null && lo != null && hi > lo) ? (c - lo) / (hi - lo) * 100 : null;
        const _posBarTxt = _posBar == null ? ""
          : `收在当根区间 <b>${_posBar.toFixed(0)}%</b>`
            + (_posBar >= 70 ? "（贴住上沿，盘中偏强）"
              : _posBar <= 30 ? "（贴住下沿，盘中偏弱）" : "（中段）");
        const _vsMa = (ma, name) => (ma == null) ? ""
          : `　·　收在 ${name} <b>${c >= ma ? "上方" : "下方"} ${Math.abs((c - ma) / ma * 100).toFixed(2)}%</b>`;
        const _dayTxt = _dayOf(period.dates[i]);
        const _lastDaily = (((data.period_data || {}).daily || {}).dates || []).slice(-1)[0];
        const _dailyRef = (_dma5 != null && _lastDaily && _dayTxt === _dayOf(_lastDaily))
          ? `<div style="color:#8b949e;font-size:10px;margin-top:3px">日线参考（图上白/黄/品红/绿/蓝虚线，取最新收盘）：`
            + `MA5 <b>${_px(_dma5)}</b>`
            + (_dma13 != null ? ` · MA13 <b>${_px(_dma13)}</b>` : "")
            + (_dmaVals[2] != null ? ` · MA21 <b>${_px(_dmaVals[2])}</b>` : "") + `</div>`
          : "";
        /* 2026-10-25 owner：量比 —— 这根柱子相对「近 60 根均量」是多大，才是测主力行为的读数。
           阈值来自全市场实测（doc/research/2026-10-25_成交量均线窗口实验.md）：
             <0.7 缩量 / 0.7~1.3 正常 / 1.3~1.5 温和放量 / 1.5~2 明显放量 /
             ≥2.0 巨量（此档未来 5 日超额 −0.31%，t −4.6）/ ≥3.0 极端（−0.97%，t −9.7）
           ⚠️ 分档边界是**全样本分位**（P25≈0.59 / P50≈0.84 / P90≈1.92 / P95≈2.58），
              不是拍脑袋的整数，改阈值时请回看那份报告。 */
        /* 2026-10-26：**每根都给出跳空读数**（昨收→今开），不受"≥1% 才画"的限制 ——
           owner 拿十字光标停在一根上问「为什么这里没缺口」，答案是那天区间重叠、
           只是跳空开盘。有这个读数就不用去数缺口框了。 */
        const _ogp = (prevC && o) ? (Number(o) / Number(prevC) - 1) * 100 : null;
        const _ogTxt = (_ogp == null || Math.abs(_ogp) < 0.05) ? ""
          : `<div style="color:${_ogp > 0 ? "#f85149" : "#3fb950"}">跳空`
            + `<b>${_ogp > 0 ? "+" : ""}${_ogp.toFixed(2)}%</b>`
            + `<span style="color:#6e7681">（昨收 ${_px(prevC)} → 今开 ${_px(o)}）</span></div>`;
        const _vr = _volRatio(i);
        const _vrTag = _vr == null ? null
          : _vr < 0.7 ? { t: "缩量", c: "#8b949e" }
          : _vr < 1.3 ? { t: "正常", c: "#8b949e" }
          : _vr < 1.5 ? { t: "温和放量", c: "#c3c2b7" }
          : _vr < 2.0 ? { t: "明显放量", c: "#fab219" }
          : _vr < 3.0 ? { t: "巨量", c: "#d03b3b" }
          : { t: "极端放量", c: "#d03b3b" };
        const _vrBase = `前 ${VOL_MA_BASE} ${_isIntradayPeriod ? "根" : _periodCn}均量`;
        const _vrTxt = _vr == null ? ""
          : `<div>量比 <b style="color:${_vrTag.c}">${_vr.toFixed(2)}×</b>`
            + `<span style="color:#6e7681"> ${_vrBase}</span>`
            + `　<span style="color:${_vrTag.c}">${_vrTag.t}</span>`
            + (_vr >= 2.0 ? `<span style="color:#6e7681"> · 此档历史未来 5 日跑输</span>` : "")
            + `</div>`;

        let html = `<div style="font-weight:bold;margin-bottom:3px">${period.dates[i]}`
          + `<span style="font-weight:400;opacity:.65"> · ${_periodCn}K</span></div>`
          + `<div>开 <b>${_px(o)}</b>　高 <b>${_px(hi)}</b>　低 <b>${_px(lo)}</b>　`
          + `收 <b style="color:${col}">${_px(c)}</b>　涨跌 <b style="color:${col}">${chgTxt}</b></div>`
          + (amtTxt ? `<div>成交额 <b>${amtTxt}</b></div>`
                     : `<div>成交 <b>${volTxt}</b> 手</div>`)
          + _ogTxt
          + _vrTxt
          + (_posBarTxt ? `<div style="color:#8b949e">${_posBarTxt}${_vsMa(_ma5, "MA5")}${_vsMa(_ma21, "MA21")}</div>` : "");
        if (_maCells.length) {
          html += `<div style="border-top:1px solid #30363d;margin-top:4px;padding-top:4px;color:#8b949e;font-size:10px">`
            + `均线（本周期口径：MA5 = 5 根${_periodCn}K${_isIntradayPeriod
              ? "，" + ({"min5": 25, "min10": 50, "min30": 150, "min60": 300, "min120": 600})[stockChartPeriod] + " 分钟" : ""}）</div>`
            + `<div>${_maCells.join("　")}</div>`;
        }
        if (_isMin5) {
          const _pick = (nm) => {
            const q = (ps || []).find(p => p.seriesName === nm);
            if (!q) return null;
            const v = Array.isArray(q.value) ? q.value[1] : q.value;
            return (v == null || isNaN(Number(v))) ? null : Number(v);
          };
          const _v = _pick("VWAP(日内)"), _z = _pick("昨收(0轴)");
          if (_v != null || _z != null) {
            html += `<div style="color:#8b949e;font-size:10px;margin-top:3px">`
              + (_v != null ? `VWAP <b style="color:#f0b429">${_px(_v)}</b>` : "")
              + (_v != null && _z != null ? "　" : "")
              + (_z != null ? `昨收(0轴) <b>${_px(_z)}</b>　偏离 <b style="color:${c >= _z ? "#f85149" : "#3fb950"}">${((c - _z) / _z * 100).toFixed(2)}%</b>` : "")
              + `</div>`;
          }
        }
        html += _dailyRef;

        // 背离标注：与图上的三角标记同源（backend divergence[period]）
        const _divE = divByIndex[i];
        if (_divE) {
          const _dc = _divE.type === "顶" ? "#f85149" : "#3fb950";
          html += `<div style="color:${_dc};font-weight:bold;margin-top:2px">`
            + `${_divE.type}背离${_divE.source === "hist_fade" ? "（柱线动量衰减）" : ""}`
            + `${_divE.consec ? "（连续）" : ""} · DIF ${_divE.dif}`
            + (_divE.hist != null ? ` · 柱 ${_divE.hist}` : "") + `</div>`;
        }

        // 成交买卖点（2026-10-21）：与图上 ▲/▼ 三角同源（payload.trades 按桶聚合）。
        // 同根同向多笔已合并 ⇒ 显示合计数量、数量加权均价、笔数与账户。
        const _trB = tradeByIndex[i + "|B"], _trS = tradeByIndex[i + "|S"];
        if (_trB || _trS) {
          const _trRow = (a, buy) => {
            const avg = a.qty ? a.amt / a.qty : 0;
            const accs = Object.keys(a.accounts).join("/");
            return `<div style="color:${buy ? "#f85149" : "#3fb950"};font-weight:bold">`
              + `${buy ? "▲ 买入" : "▼ 卖出"} <b>${a.qty}</b> 股 @ <b>${_px(avg)}</b>`
              + `<span style="font-weight:400;opacity:.7">`
              + ` · ${a.count > 1 ? a.count + " 笔" : "1 笔"}${accs ? " · " + accs : ""}</span>`
              + (a.approx ? `<span style="opacity:.7"> · 时间未知（按当日首根占位）</span>` : "")
              + `</div>`;
          };
          html += `<div style="border-top:1px solid #30363d;margin-top:4px;padding-top:4px">`
            + (_trB ? _trRow(_trB, true) : "") + (_trS ? _trRow(_trS, false) : "") + `</div>`;
        }

        // P2前端优化：显示当前日期所在的箱体质量信息
        // 比到「天」：分钟周期的 curDate 带时间("2026-09-30 15:00")，直接与日线口径的
        // b.end("2026-09-30") 比字符串会因空格排在末尾而判 false ⇒ 末根K线漏判箱体。
        const curDate = _dayOf(period.dates[i]);
        const boxesAtDate = boxes.filter(b => {
          try {
            return curDate >= _dayOf(b.start) && curDate <= _dayOf(b.end);
          } catch (e) {
            return false;
          }
        });

        if (boxesAtDate.length > 0) {
          html += `<div style="border-top:1px solid #30363d;margin-top:4px;padding-top:4px;color:#8b949e;font-size:10px">`;
          boxesAtDate.forEach(b => {
            const qs = b.quality_score !== undefined ? `质量${b.quality_score.toFixed(1)}/10` : "质量未知";
            const wg = b.width_grade || "—";
            const tg = b.touch_grade || "—";
            const disp = b.display ? `${b.display}` : `${wg}箱 触及${tg}`;
            html += `<div>📦 ${disp}</div>`;
          });
          html += `</div>`;
        }

        // 黄金分割：精确价格 / 支撑阻力 / 距现价 % —— 图上标签已精简为只写比例，细节放这里
        if (fibActive) {
          html += `<div style="border-top:1px solid #30363d;margin-top:4px;padding-top:4px;font-size:10px">`
            + `<div style="color:#8b949e">黄金分割 · ${fib.direction === "up" ? "上涨" : "下跌"}摆动</div>`;
          fib.levels.forEach(lv => {
            const c = lv.side === "support" ? "#3fb950" : "#f85149";
            const d = (cur && lv.price) ? (lv.price - cur) / cur * 100 : null;
            html += `<div style="color:${c}">${lv.golden ? "★" : ""}${lv.label}`
              + ` <b>${lv.price}</b>`
              + (d != null ? ` <span style="opacity:.65">${d >= 0 ? "+" : ""}${d.toFixed(2)}%</span>` : "")
              + ` ${lv.side === "support" ? "支撑" : "阻力"}</div>`;
          });
          html += `</div>`;
        }

        return html;
      } },
    // 只联动 4 个真实子图；新增的隐藏轴（指数 4，密集区直方图专用）不参与十字光标
    axisPointer: { link: [{ xAxisIndex: [0, 1, 2, 3] }] },
    // 2026-10-17：整套轴/网格原来用的是 **GitHub 深色 token**（#30363d/#8b949e），
    // 而这个弹窗是**白底** ⇒ 轴线和标签都发灰、图像"平"。改成浅底墨色。
    // right: 20→58（2026-10-20）：给「现价胶囊」腾出**网格外**的位置，四个 grid 必须同值
    // 否则四个窗口的 x 轴刻度会错位（它们共享 dataZoom，左边界同源）。
    // 2026-10-20：量能窗口 9%→10%、MACD 10%→12%（主图让出 2%）—— MACD 要同时放
    // 柱 + 两条线 + 零轴，10% 太挤，柱子几乎贴着线看不出形态。
    grid: [
      // 2026-11-02：开着「密集区」时右侧留白 58→112，多出的 54px 只放量价分布直方图
      // （不压 K 线/缺口/画框；四个 grid 必须同值，否则共享 dataZoom 的 x 轴会错位）
      { left: 60, right: _vpRight, top: 50, height: "48%" },   // 主图: K线+MA+BOLL+支撑压力+箱体
      { left: 60, right: _vpRight, top: "58%", height: "10%" }, // 成交额(独立窗口)
      { left: 60, right: _vpRight, top: "69%", height: "12%" }, // MACD
      { left: 60, right: _vpRight, top: "82%", height: "10%" }, // RSI
    ],
    xAxis: [
      { type: "category", data: period.dates, gridIndex: 0, axisLine: { lineStyle: { color: "#3c3d42" } },
        axisLabel: { show: false } },
      { type: "category", data: period.dates, gridIndex: 1, axisLabel: { show: false }, axisLine: { lineStyle: { color: "#3c3d42" } } },
      { type: "category", data: period.dates, gridIndex: 2, axisLabel: { show: false }, axisLine: { lineStyle: { color: "#3c3d42" } } },
      { type: "category", data: period.dates, gridIndex: 3, axisLabel: { color: "#8b8b8b", fontSize: 9 }, axisLine: { lineStyle: { color: "#3c3d42" } } },
      // 密集区直方图专用的隐藏 x 轴：**故意不列进 dataZoom 的 xAxisIndex**，
      // 否则缩放时 filter 模式会把它当普通序列过滤掉，直方图整条消失。
      { type: "category", data: period.dates, gridIndex: 0, show: false,
        axisLine: { show: false }, axisTick: { show: false }, axisLabel: { show: false },
        splitLine: { show: false } },
    ],
    yAxis: [
      { scale: true, gridIndex: 0, axisLabel: { color: "#b4b6b8", fontSize: 9 },
        splitLine: { lineStyle: { color: "#323337" } } },
      // 成交额窗口的 y 轴：有成交额时显示「亿」刻度（否则保持不显示，避免把手当亿）
      { scale: true, gridIndex: 1,
        axisLabel: (Array.isArray(period.amount) && period.amount.length)
          ? { color: "#b4b6b8", fontSize: 9,
              formatter: v => (Math.abs(v) >= 10 ? v.toFixed(0) : v.toFixed(1)) + "亿" }
          : { show: false },
        splitLine: { show: false } },
      { scale: true, gridIndex: 2, axisLabel: { show: false }, splitLine: { show: false } },
      { min: 0, max: 100, gridIndex: 3, axisLabel: { color: "#8b8b8b", fontSize: 9 }, splitLine: { show: false } },
    ],
    ...(_applyZoom ? { dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2, 3], start: zStart, end: zEnd,
        // 2026-10-20：显式打开滚轮缩放/拖动平移，避免被外层滚动容器吞掉
        zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false,
        preventDefaultMouseMove: true },
      { type: "slider", xAxisIndex: [0, 1, 2, 3], bottom: 0, height: 16, start: zStart, end: zEnd,
        // 2026-10-17 视觉：滑块默认灰扑扑的一坨，给它统一的浅底 + 品牌色手柄
        backgroundColor: "#161b22", borderColor: "#30363d",
        fillerColor: "rgba(248,81,73,.15)", handleStyle: { color: "#30363d", borderColor: "#f0a05a" },
        moveHandleStyle: { color: "#e8531f", opacity: .35 },
        textStyle: { color: "#6e7681", fontSize: 9 }, dataBackground: { lineStyle: { color: "#30363d" }, areaStyle: { color: "#161b22" } } },
    ] } : {}),
    series: [
      { name: "K线", type: "candlestick", data: period.ohlc, xAxisIndex: 0, yAxisIndex: 0,
        barMaxWidth: 18, barCategoryGap: "8%",   // 2026-11-14 owner：更粗；根数很少时别拉成巨型方块，根数多时仍自动变细
        // 2026-12-06 owner：「颜色无限度逼近同花顺」⇒ 阳线红实心 #ff3d3d、
        // 阴线**白空心**（fill 取画布色 #1c1d21，只剩 1px 白边）——同花顺截图逐像素对照过。
        itemStyle: { color: "#ff3d3d", color0: "#1c1d21",
                     borderColor: "#ff3d3d", borderColor0: "#ffffff", borderWidth: 1 },
        // 箱体 + 缺口共用一个 markArea（ECharts 每个 series 只认一个）
        // ⚠️ 即使为空也要给 `{data: []}`，不能给 undefined：series 集合没变时走的是
        // **普通 merge**（见下面 setOption 注释），merge 不会因为 `markArea: undefined`
        // 把旧色块清掉 ⇒ 取消勾选「箱体/缺口」后色块会赖在图上。
        markArea: (() => {
          const _d = [...(showBoxes ? boxAreas : []), ...openGapAreas, ...gapAreas,
                       ..._paBoxAreas()].filter(_finiteAreaPair);
          return { silent: true, data: _d };
        })(),
        markLine: { symbol: "none",
          data: [
            // 密集成交区的 POC（最密集价位）单画一条橙实线
            ...((_vp && _vp.poc) ? [{
              yAxis: _vp.poc,
              // 与色带同色系（紫）；点线而非实线 —— 实线在这个图上已经是均线/支撑压力的形状
              lineStyle: { color: "#c9a7ff", type: "dotted", width: 1, opacity: .9 },
              label: { formatter: `POC ${fmt(_vp.poc, 2)}`, color: "#c9a7ff", fontSize: 9,
                       position: "insideStartTop" },
            }] : []),
            ...(showLevels ? [...resistanceLines, ...supportLines] : []), currentLine,
            ...dailyMaLines,
          ].filter(_finiteLineItem),
          label: { position: "insideEndTop" } },
        // 形态自动标注（2026-11-14）：叠加在蜡烛顶/底（本 series 的 markPoint 未被占用）。
        // ⚠️ 空时也要给 `{data:[]}` 而不是 undefined —— 走普通 merge 时 undefined 清不掉旧标记。
        markPoint: (() => {
          const pats = showPattern ? detectCandlePatterns(period.ohlc) : [];
          if (!pats.length) return { data: [] };
          return {
            silent: true, z: 12,
            data: pats.map(p => {
              const bar = period.ohlc[p.index] || [];
              const bull = p.dir === "bull", bear = p.dir === "bear";
              const col = bull ? "#3fb950" : bear ? "#f85149" : "#8b949e";
              return {
                coord: [p.index, p.side === "bottom" ? bar[2] : bar[3]],
                name: p.name,
                symbol: p.dir === "neutral" ? "circle" : "triangle",
                symbolRotate: bear ? 180 : 0,
                symbolSize: p.dir === "neutral" ? 7 : 10,
                symbolOffset: [0, p.side === "bottom" ? 7 : -7],
                itemStyle: { color: col, borderColor: "#fff", borderWidth: 1 },
                label: { show: true, formatter: p.name,
                         position: p.side === "bottom" ? "bottom" : "top",
                         color: col, fontSize: 9, fontWeight: "bold" },
              };
            }),
          };
        })() },
      // 密集成交区：右侧横向直方图（画在网格外留白里，不压 K 线/缺口/画框）
      ...(vpSeries ? [vpSeries] : []),
      ...divSeries,
      ...tradeSeries,
      ...(fibAnchor ? [fibAnchor] : []),
      // 通道色带：上轨实线/下轨虚线 + 区域填充。红涨绿跌：上行=红，下行=绿
      ...(showChannel && data.channel && data.channel.up_line.length ? [{
        name: "通道上轨", type: "line", xAxisIndex: 0, yAxisIndex: 0, symbol: "none",
        data: period.dates.map((_, i) => {
          const t = i / (period.dates.length - 1 || 1);
          return +(data.channel.up_line[0] + (data.channel.up_line[1] - data.channel.up_line[0]) * t).toFixed(3);
        }),
        lineStyle: { color: data.channel.direction === "up" ? "#f85149" : "#3fb950",
          width: 1.5, type: "solid" },
        markArea: { silent: true, data: [[{
          // 色带必须覆盖整段真实上下轨：上界=上轨线最大端值，下界=下轨线最小端值
          yAxis: Math.max(data.channel.up_line[0], data.channel.up_line[1]),
          xAxis: 0,
          name: data.channel.direction === "up" ? "↗ 上行通道" : "↘ 下行通道",
          itemStyle: { color: data.channel.direction === "up" ? "rgba(248,81,73,.10)" : "rgba(63,185,80,.10)",
            borderColor: data.channel.direction === "up" ? "rgba(248,81,73,.4)" : "rgba(63,185,80,.4)",
            borderWidth: 1, borderType: "solid" },
        }, { yAxis: Math.min(data.channel.dn_line[0], data.channel.dn_line[1]),
            xAxis: period.dates.length - 1 }]] },
      }, {
        name: "通道下轨", type: "line", xAxisIndex: 0, yAxisIndex: 0, symbol: "none",
        data: period.dates.map((_, i) => {
          const t = i / (period.dates.length - 1 || 1);
          return +(data.channel.dn_line[0] + (data.channel.dn_line[1] - data.channel.dn_line[0]) * t).toFixed(3);
        }),
        lineStyle: { color: data.channel.direction === "up" ? "#f85149" : "#3fb950",
          width: 1, type: "dashed" },
      }] : []),
      ...(showMA ? maSeries.map(s => ({ ...s, xAxisIndex: 0, yAxisIndex: 0 })) : []),
      ...(vwapSeries ? [vwapSeries] : []),
      ...(zeroSeries ? [zeroSeries] : []),
      // BOLL 叠加主图
      { name: "BOLL中", type: "line", data: period.boll.mid, xAxisIndex: 0, yAxisIndex: 0, symbol: "none",
        lineStyle: { color: "rgba(139,148,158,.5)", width: 1 },
        itemStyle: { color: "rgba(139,148,158,.5)" } },
      { name: "BOLL上", type: "line", data: period.boll.up, xAxisIndex: 0, yAxisIndex: 0, symbol: "none",
        lineStyle: { color: "rgba(139,148,158,.3)", width: 1 },
        itemStyle: { color: "rgba(139,148,158,.3)" } },
      { name: "BOLL下", type: "line", data: period.boll.dn, xAxisIndex: 0, yAxisIndex: 0, symbol: "none",
        lineStyle: { color: "rgba(139,148,158,.3)", width: 1 },
        itemStyle: { color: "rgba(139,148,158,.3)" } },
      // 黄金分割比例位：用**独立载体 series** 承载 markLine。
      // 挂在 K线 自身的 markLine 上会被K线柱体压住，标签读不清（实测 markLine.zlevel
      // 也无效）；改挂到 K线 之后的独立 series 并把 z 抬高 ⇒ 标签才画在柱体之上。
      ...(fibLines.length ? [{
        name: "黄金分割", type: "line", data: [], xAxisIndex: 0, yAxisIndex: 0,
        silent: true, symbol: "none", z: 10,
        markLine: { symbol: "none", silent: true, z: 10, data: fibLines,
          label: { position: "insideStartTop" } },
      }] : []),
      // 成交额独立窗口（2026-10-20 owner：「显示成交额，我不要成交量」+「更美化、醒目」）
      // 后端下发 amount（元）；老 payload 没有时回落成交量（手），图例名会把口径写清楚，
      // 免得把「手」当「亿元」看（这正是 owner 报「量能显然不对」的由来）。
      (() => {
        const _vals = _voltSeries;
        return { name: _hasAmt ? "成交额(亿)" : "成交量(手)", type: "bar",
          xAxisIndex: 1, yAxisIndex: 1, barWidth: "60%", barMaxWidth: 12,
          // 2026-10-17：原来一律是半透明橙色 ⇒ 看不出放量是买还是卖。改为**按当日涨跌着色**。
          // 2026-12-06 owner：「颜色无限度逼近同花顺」⇒ 量柱颜色**跟蜡烛一致**：
          // 阳线红实心、阴线白空心（同花顺截图里量柱就是这么配的），不再是红/绿。
          itemStyle: { borderRadius: [1, 1, 0, 0] },
          data: _vals.map((v, i) => {
            const o = period.ohlc[i];
            const up = !o ? true : o[1] >= o[0];
            return { value: v, itemStyle: up
              ? { color: "#ff3d3d", borderColor: "#ff3d3d", borderWidth: 1, borderRadius: [1, 1, 0, 0] }
              : { color: "#1c1d21", borderColor: "#ffffff", borderWidth: 1, borderRadius: [1, 1, 0, 0] } };
          }) };
      })(),
      // 量能均线：柱看"这一根"，线看"趋势"。
      // 2026-12-06：同花顺量窗均线是 **MA5 黄 / MA10 白**（图例取样），照抄。
      ...(_voltMa5 ? [
        { name: `${_voltUnit}MA5`, type: "line", xAxisIndex: 1, yAxisIndex: 1, data: _voltMa5,
          symbol: "none", connectNulls: true, z: 3,
          lineStyle: { width: 1.3, color: "#ffd000", opacity: .95 }, itemStyle: { color: "#ffd000" } },
        { name: `${_voltUnit}MA10`, type: "line", xAxisIndex: 1, yAxisIndex: 1, data: _voltMa10,
          symbol: "none", connectNulls: true, z: 2,
          lineStyle: { width: 1.3, color: "#ffffff", opacity: .9 }, itemStyle: { color: "#ffffff" } },
      ] : []),
      // 2026-10-25 owner：**主力基准线**（60 根均量）。刻意画成**青色虚线 + 2px**：
      // 实线是"跟着走的均线"(MA5/MA10)，虚线是"参照水平"，一眼能分开；2px 是因为
      // 1.5px 在深底 + 红绿柱子之间实测会糊掉（用 000001 近 80 根跑过 headless 截图对比）。
      ...(_voltMaBase ? [{
        name: `${_voltUnit}均量${VOL_MA_BASE}`, type: "line", xAxisIndex: 1, yAxisIndex: 1,
        data: _voltMaBase, symbol: "none", connectNulls: true, z: 3,
        lineStyle: { width: 2, color: "#0e9aa7", type: "dashed", opacity: .95 },
        itemStyle: { color: "#0e9aa7" },
      }] : []),
      // MACD 窗口（2026-10-20 owner：更美化、醒目）
      // 2026-12-06：同花顺 MACD —— DIF 白线 / DEA 黄线 #ffd000 / 柱 红(正)·白(负)。
      //   白 ↔ 黄在深底细线上对比靠色相（截图逐像素取样过），不再用蓝/品红。
      { name: "MACD-DIF", type: "line", data: period.macd.dif, xAxisIndex: 2, yAxisIndex: 2,
        symbol: "none", z: 3, lineStyle: { color: "#ffffff", width: 1.4 } },
      { name: "MACD-DEA", type: "line", data: period.macd.dea, xAxisIndex: 2, yAxisIndex: 2,
        symbol: "none", z: 3, lineStyle: { color: "#ffd000", width: 1.4 } },
      { name: "MACD柱", type: "bar", xAxisIndex: 2, yAxisIndex: 2,
        data: _macdHist.map((v, i) => ({
          value: v,
          itemStyle: _mFlipSet.has(i)
            ? { color: "#ff3b30", borderColor: "#ffffff", borderWidth: 1, borderRadius: [1, 1, 0, 0] }
            : { color: Number(v) >= 0 ? "#ff3d3d" : "#ffffff",
                borderRadius: [1, 1, 0, 0] },
        })),
        z: 1,
        // 翻红首根：柱顶白边红三角（见函数开头 `_mFlips` 的说明）
        markPoint: _mFlips.length ? {
          symbol: "triangle", symbolSize: 10, silent: true, z: 12,
          itemStyle: { color: "#ff3b30", borderColor: "#fff", borderWidth: 1 },
          label: { show: false },
          data: _mFlips.map(i => ({ coord: [i, Number(_macdHist[i]) || 0] })),
        } : undefined,
        // 零轴：MACD 的正负分界；最近一次翻红再加一条竖向虚线 +「翻红」标签
        markLine: { silent: true, symbol: "none", data: [
          { yAxis: 0, lineStyle: { color: "rgba(139,148,158,.45)", type: "dashed", width: 1 },
            label: { show: false } },
          ...(_mFlipLast >= 0 ? [{
            xAxis: _mFlipLast,
            label: { formatter: "翻红", color: "#ff6b62", fontSize: 9,
                     position: "insideEndTop" },
            lineStyle: { color: "#ff6b62", type: "dashed", width: 1, opacity: .85 },
          }] : []),
        ] } },
      // RSI 6/12/24（2026-12-11 owner：与多窗口一致，三周期 + 超买超卖色带）
      { name: "RSI6", type: "line", data: period.rsi6 || period.rsi, xAxisIndex: 3, yAxisIndex: 3,
        symbol: "none", lineStyle: { color: "#ffd000", width: 1 },
        markArea: { silent: true, data: [
          [{ yAxis: 0, itemStyle: { color: "rgba(63,185,80,.08)" } }, { yAxis: 20 }],
          [{ yAxis: 75, itemStyle: { color: "rgba(248,81,73,.08)" } }, { yAxis: 100 }],
        ] },
        markLine: { symbol: "none", data: [{ yAxis: 20, lineStyle: { color: "rgba(139,148,158,.4)", type: "dashed" } },
          { yAxis: 75, lineStyle: { color: "rgba(139,148,158,.4)", type: "dashed" } }] } },
      { name: "RSI12", type: "line", data: period.rsi12 || [], xAxisIndex: 3, yAxisIndex: 3,
        symbol: "none", lineStyle: { color: "#0acc5a", width: 1 } },
      { name: "RSI24", type: "line", data: period.rsi24 || [], xAxisIndex: 3, yAxisIndex: 3,
        symbol: "none", lineStyle: { color: "#2b8ed6", width: 1 } },
    ],
  };

  /* series 指纹（名字+类型，顺序敏感）：只在**系列集合真的变了**时才 replaceMerge。
     为什么（2026-10-28 实报）：`replaceMerge:["series"]` 每次都会把全部 series **销毁重建**，
     而这张图每 10s 就被实时尾重绘一次 —— 重建瞬间如果正好有 mousemove，ECharts 会在
     已销毁的 series 上调 getDataParams ⇒ `Cannot read properties of undefined (reading
     'getRawIndex')`（上游 apache/echarts#21535，5.5 仍有）。同一个票、同一组勾选时
     series 集合是不变的，走普通 merge 就不会重建，这条竞态窗口直接消失。 */
  const _skeys = (_opt.series || [])
    .map(s => `${(s && s.name) || ""}|${(s && s.type) || ""}`).join(">");
  const _sameSeries = (_skeys === _chartSeriesKeys);
  _chartSeriesKeys = _skeys;
  stockChartInst.setOption(_opt, _sameSeries
    ? { lazyUpdate: true }
    : { replaceMerge: ["series", "title"], lazyUpdate: true });

  /* 2026-12-05：y 轴按**当前可见窗口**定刻度（开图/切周期/点区间/实时补数后都要重拟合）。
     不传当前窗口就会沿用上一次的刻度，切到历史段时会看到"行情挤成一小条"。 */
  _fitYAxisToWindow(zStart, zEnd);

  // 现价胶囊：**等一帧**再定位 —— 主 setOption 是 lazyUpdate，同一 tick 里 convertToPixel
  // 拿到的还是上一帧的 y 轴刻度，直接定位会看到胶囊先跳一下再归位。
  /* 2026-10-26：记录「光标所在的交易日」—— ECharts 自己的轴指针事件，**不碰像素换算**。
     为什么：当时 `convertFromPixel` 总返回无效值（2026-12-24 查明真因是 {xAxisIndex:0}
     误传 [x,y] 而非标量 x）；轴指针给的 `axesInfo[0].value` 就是类目值（日期串）或下标，
     作为不依赖像素换算的可靠兜底继续保留。 */
  if (stockChartInst && !stockChartInst.__apBound) {
    stockChartInst.__apBound = true;
    try {
      stockChartInst.on("updateAxisPointer", (ev) => {
        try {
          const ax = (ev && ev.axesInfo || [])[0];
          if (!ax || ax.value == null) return;
          let day = "";
          if (typeof ax.value === "string") {
            day = ax.value.slice(0, 10);
          } else if (typeof ax.value === "number") {
            const pd = (stockChartData && stockChartData.period_data || {}).daily || {};
            const ds = pd.dates || [];
            const v = Math.round(ax.value);
            if (v >= 0 && v < ds.length) day = String(ds[v]).slice(0, 10);
          }
          if (day && /^\d{4}-\d{2}-\d{2}$/.test(day)) _chartHoverDay = day;
        } catch (e) { /* 忽略 */ }
      });
    } catch (e) { /* 桩环境忽略 */ }
  }

  // Data Window：十字光标移到哪根，就把哪根的完整数据读出来（只在面板开着时刷新）
  if (stockChartInst && !stockChartInst.__dwBound) {
    stockChartInst.__dwBound = true;
    try {
      stockChartInst.on("updateAxisPointer", (ev) => {
        try {
          if (!_dwOpen) return;
          const ax = (ev && ev.axesInfo || [])[0];
          if (!ax || ax.value == null) return;
          const pd = (stockChartData && stockChartData.period_data || {})[stockChartPeriod] || {};
          const ds = pd.dates || [];
          let idx = null;
          if (typeof ax.value === "string") idx = ds.indexOf(ax.value);
          else if (typeof ax.value === "number") idx = Math.round(ax.value);
          if (idx != null && idx >= 0 && idx < ds.length) _dwHoverIdx = idx;
          _renderDataWindow();
        } catch (e) { /* 忽略 */ }
      });
    } catch (e) { /* 桩环境忽略 */ }
  }

  _scheduleNowTag(stockChartInst, cur, _nowCol);
  if (_dwOpen) _renderDataWindow();

  // Shift 测量框：整图重绘后按**数据坐标**重新投影（盘中几秒一次重绘，只记像素会飘）
  if (_msr) {
    if (_msr.code !== stockChartCode || _msr.period !== stockChartPeriod) _msrClear();
    else setTimeout(_msrRepaint, 0);
  }

  // 记住用户手动缩放。注意：**不要用 getOption()** —— 它会深拷贝整个 option
  // （1650 根K线 × ~16 条 series），而拖动/滚轮缩放会连续触发本事件 ⇒ 实测就是卡顿主因之一。
  // dataZoom 事件本身带 start/end 百分比，直接读。
  // 程序化 setOption 也会触发本事件；用**模块级** stockChartAppliedZoom 记住刚设进去的值来区分，
  // 不能用本函数的闭包变量 —— 处理器只在首次 init 时注册一次，闭包里的值早就是旧的。
  if (_firstInit && stockChartInst && typeof stockChartInst.on === "function") {
    try {
      stockChartInst.on("dataZoom", (ev) => {
        const z = (ev && ev.batch && ev.batch[0]) || ev || {};
        if (typeof z.start !== "number" || typeof z.end !== "number") return;
        const _guard = Date.now() < stockChartZoomGuardUntil;
        _chartLog("dz", JSON.stringify({start: z.start, end: z.end, guard: _guard,
          applied: stockChartAppliedZoom, zoom: stockChartZoom}));
        if (_guard) return;                                 // 程序化 setOption 的回声，忽略
        const a = stockChartAppliedZoom;
        if (a && Math.abs(z.start - a.start) < 0.01 && Math.abs(z.end - a.end) < 0.01) {
          _chartLog("dz_skip_applied", "");
          return;
        }
        stockChartZoom = { start: z.start, end: z.end };
        _chartLog("dz_accept", JSON.stringify(stockChartZoom));
        // 2026-12-05 owner：平移到历史某段后 y 轴要按**可见窗口**重新定刻度（对齐同花顺）
        _fitYAxisToWindow(z.start, z.end);
        stockChartInteractingUntil = Date.now() + 1500;   // 交互期间暂停实时重绘
        // 缩放改了 y 轴范围 ⇒ 现价胶囊的**像素**位置也得跟着重算（价格本身没变）
        if (_nowTagState.price != null) {
          _scheduleNowTag(stockChartInst, _nowTagState.price, _nowTagState.color);
        }
        setTimeout(_msrRepaint, 0);   // Shift 测量框同理：缩放后重投影
      });
    } catch (e) { /* 桩环境 on 不接受回调，忽略 */ }
  }

  // 多空分布（2026-10-20 owner）：十字光标点某根 K 线 → 显示这根里的主动买/主动卖分布。
  // ⚠️ 挂 **zr(画布)** 的 click 而不是 series 的 click：K线/均线/成交量/指标分属不同 grid，
  //    只挂 series 会在副图与空白处漏事件（数据区比蜡烛宽得多）。
  if (_firstInit) {
    try {
      stockChartInst.getZr().on("click", (ev) => {
        const idx = _chartClickIndex(ev);
        if (idx >= 0) showOrderFlowAt(idx);
      });
      /* 双击日 K → 当日分时图（2026-10-26；2026-12-24 改 1 分钟分时）。监听器在**模块级**装一次，
         见文件下面的 `_installChartDblClick()` —— 不再挂在 `_firstInit` 里：
         那条路径只在"实例刚建出来"时走一次，任何一步抛错就再也不会绑上。 */
    } catch (e) { /* 桩环境忽略 */ }
  }
}

/* ---- 10 分周期「多空分布」（2026-10-20 owner）----
   点某根 K 线 → 这根里的主动买(多单) / 主动卖(空单) 分布。
   ⚠️ **只有当天**：腾讯逐笔明细的日期参数实测全被忽略（`&d=`/`&date=`/`&t=` 都回当天），
      历史桶靠后端每天落盘累积（`core/order_flow.py`）。所以点老 K 线时就明说"没有分笔"，
      绝不拿别的口径的数糊上去 —— 与本仓「取不到就显示 —」的一贯做法一致。 */
const FLOW_TTL_MS = 30000;
let _flowCache = { code: null, step: 0, data: null, ts: 0 };

/* 画布点击 → 当前周期的数据下标。-1 = 没点在任何一根上。 */
function _chartClickIndex(ev) {
  if (!stockChartInst || !ev) return -1;
  const pd = stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod];
  const dates = (pd && pd.dates) || [];
  if (!dates.length) return -1;
  try {
    let v = stockChartInst.convertFromPixel({ xAxisIndex: 0 }, ev.offsetX);   // 标量 x，勿传 [x,y]
    if (Array.isArray(v)) v = v[0];
    if (v === null || v === undefined) return -1;
    // 类目轴：不同 ECharts 版本可能回下标（number）或类目值（string），两种都收
    if (typeof v === "string" && isNaN(Number(v))) {
      const i = dates.indexOf(v);
      return i;
    }
    const i = Math.round(Number(v));
    return (i >= 0 && i < dates.length) ? i : -1;
  } catch (e) { return -1; }
}

async function showOrderFlowAt(index) {
  const el = document.getElementById("stockFlow");
  const body = document.getElementById("stockFlowBody");
  if (!el || !body) return;
  el.style.display = "block";
  // 只有 5 分 / 10 分两档有分桶（后端按同名周期聚合分笔）；其余周期给明确提示，别静默无反应
  const _step = ({ min5: 5, min10: 10 })[stockChartPeriod];
  if (!_step) {
    body.innerHTML = `<div class="cell-dim">多空分布只做 <b>5 分 / 10 分</b>周期（按同名周期的桶聚合分笔）；`
      + `当前是 <b>${esc(({ daily: "日", weekly: "周", monthly: "月", min30: "30分", min60: "60分", min120: "120分" })[stockChartPeriod] || stockChartPeriod)}</b>，`
      + `切到「5分」或「10分」再点 K 线。</div>`;
    return;
  }
  const pd = stockChartData && stockChartData.period_data
    && stockChartData.period_data[stockChartPeriod];
  const label = ((pd && pd.dates) || [])[index];
  if (!label) return;
  const code = stockChartCode;
  body.innerHTML = '<div class="cell-dim">正在取分笔…（首次要翻约 68 页 ≈ 1~2s，之后走增量）</div>';
  try {
    const now = Date.now();
    let r = _flowCache.data;
    if (!r || _flowCache.code !== code || _flowCache.step !== _step
        || now - _flowCache.ts > FLOW_TTL_MS) {
      r = await apiCall("load_order_flow", code, false, _step);
      _flowCache = { code, step: _step, data: r, ts: Date.now() };
    }
    renderOrderFlow(r, label);
  } catch (e) {
    body.innerHTML = `<div class="down">多空分布取数失败：${esc((e && e.message) || e)}</div>`;
  }
}

function renderOrderFlow(r, label) {
  const body = document.getElementById("stockFlowBody");
  if (!body) return;
  if (!r || !r.ok) {
    body.innerHTML = `<div class="cell-dim">多空分布：${esc((r && r.note) || "无数据")}</div>`;
    return;
  }
  const day = String(label).slice(0, 10);
  const hm = String(label).slice(11, 16);
  const b = (r.bars || []).find(x => x.time === hm);
  if (day !== r.date || !b) {
    body.innerHTML = `<div class="cell-dim">多空分布：<b>${esc(label)}</b> 这根没有分笔 —— `
      + `腾讯逐笔只提供<b>当天（${esc(r.date)}）</b>明细，历史要多等几天（后端每天落盘累积）。</div>`;
    return;
  }
  const buy = b.buy_vol, sell = b.sell_vol, neu = b.neutral_vol;
  const tot = buy + sell;
  const br = tot ? (buy / tot * 100) : 0;
  // 净额优先用后端算好的；缺失时用买额−卖额兜底（不为 0 冒充"平盘"）
  const netAmt = (typeof b.net_amt === "number") ? b.net_amt
    : ((b.buy_amt || 0) - (b.sell_amt || 0));
  const netWan = netAmt / 1e4;
  const tierTxt = ["超大单", "大单", "中单", "小单"].map(k => {
    const t = (b.tiers || {})[k] || { buy: 0, sell: 0 };
    const net = (t.buy - t.sell) / 1e4;
    const cls = net > 0 ? "up" : net < 0 ? "down" : "cell-dim";
    return `<span class="${cls}">${k} ${net >= 0 ? "+" : ""}${fmt(net, 0)}万</span>`;
  }).join(" · ");
  body.innerHTML =
    `<div style="font-weight:700;margin-bottom:4px">📊 ${esc(r.date)} ${esc(b.time)} 这根 ${r.step || 10} 分钟的多空分布`
    + ` <span class="cell-dim" style="font-weight:400;font-size:11px">（主动买=多单 / 主动卖=空单 · 逐笔 ${b.n} 笔）</span></div>`
    + `<div style="display:flex;height:8px;border-radius:4px;overflow:hidden;background:#30363d;margin:4px 0 6px">`
    + `<div style="width:${br.toFixed(1)}%;background:#e8531f"></div>`
    + `<div style="flex:1;background:#229652"></div></div>`
    + `<div>主动买 <b class="up">${fmt(buy, 0)}</b> 手（${br.toFixed(1)}%）　`
    + `主动卖 <b class="down">${fmt(sell, 0)}</b> 手（${(100 - br).toFixed(1)}%）　`
    + `<span class="cell-dim">中性 ${fmt(neu, 0)} 手</span></div>`
    + `<div style="margin-top:2px">净额 <b class="${netWan > 0 ? "up" : netWan < 0 ? "down" : "cell-dim"}">`
    + `${netWan >= 0 ? "+" : ""}${fmt(netWan, 0)} 万</b>`
    + `<span class="cell-dim">（买额 − 卖额）</span></div>`
    + `<div style="margin-top:2px">分档净额：${tierTxt}</div>`
    + `<div class="cell-dim" style="margin-top:4px;font-size:11px">`
    + `分档口径：单笔成交额 超大单≥100万 / 大单20~100万 / 中单4~20万 / 小单&lt;4万；`
    + `⚠️ 腾讯「分笔」是约 <b>3 秒聚合的一笔</b>（非交易所逐笔），故分档是近似；`
    + `但 24 根桶的合计<b>与 K 线成交量逐根相等</b>。`
    + `中性含 09:25 集合竞价与 14:57~15:00 收盘竞价（方向无意义，不并入买卖）。`
    + `单位：手/万元；数据源=腾讯分笔（<b>只有当天</b>，历史靠每日落盘累积）。</div>`;
}

/* ---- 选股猎手 ---- */
let hunterLoaded = false;
function trendBadge(t) {
  if (t === "up") return `<span class="badge t-long" title="30分钟趋势 BULL">上行↗</span>`;
  if (t === "down") return `<span class="badge t-short" title="30分钟趋势 BEAR">下行↘</span>`;
  return `<span class="badge chop" title="30分钟趋势 RANGE">震荡→</span>`;
}
// 技术标签徽章（desc 悬停解释文案，与 gui._stock_tags_one 标签一一对应）
const TAG_DESC = {
  "上行": "30分钟线趋势=BULL（ADX(14)>22 且上行、EMA20>EMA60 且价在 EMA20 上、Supertrend 未破）：趋势偏多，回踩低吸",
  "下行": "30分钟线趋势=BEAR（ADX(14)>22 且上行、EMA20<EMA60 且价在 EMA20 下、Supertrend 走空）：趋势偏空，反弹减仓、不抄底",
  "震荡": "30分钟线趋势=RANGE（ADX 闸门未开或方向未确认）：无明确方向，按箱体高抛低吸",
  "箱体上沿": "现价处于最近箱体上沿（位置>85%），接近突破点，注意压力",
  "箱体下沿": "现价处于最近箱体下沿（位置<15%），接近支撑/跌破点",
  "箱体内部": "现价在箱体中段运行，方向未定，箱体内高抛低吸",
  "向上突破": "现价向上突破最近箱体上沿（≤8%），第一优先级买入信号(报买入)，回踩上沿不破可加仓",
  "完全突破": "现价明显高于最近箱体上沿（>8%），已完全脱离箱体，突破确认强势（追高需设止损）",
  "跌破下沿": "现价跌破最近箱体下沿，弱势信号，减仓/回避",
  "筑底": "近20日横盘缩量、价格靠近箱体下沿，可能筑底，可关注低吸",
  "筑底中": "近20日横盘、价格靠近箱体下沿，筑底进行中（尚未缩量确认）",
  "筑顶": "近20日横盘、价格靠近箱体上沿，可能筑顶，警惕回落",
  "日线顶背离": "【日线】MACD：价格创新高但 DIF 走弱，上涨动能衰减，警惕回调（背离≠立刻反转）。"
    + "⚠️ 标签带「日线」是要和 30 分钟口径区分开；日线单次背离本身未验证，只作参考",
  "日线底背离": "【日线】MACD：价格创新低但 DIF 走强，下跌动能衰减，可能反弹（背离≠立刻反转）。"
    + "⚠️ 与 30 分钟口径不同源；日线单次背离本身未验证，只作参考",
  "超买": "RSI(14)>70，短期涨幅过大，追高风险高，等回踩",
  "超卖": "RSI(14)<30，短期跌幅过大，可能有反弹，但趋势向下时不抢反弹",
  "破5日线": "【日线口径】今收 < 日线5日均线（破五日线只卖不买）。"
    + "⚠️ 这是**日线**的5日线，不是30分钟图上的 MA5 —— 两者经常一个在上一个在下。",
  "破10日线": "【日线口径】今收 < 日线10日均线，中期走弱。"
    + "⚠️ 这是**日线**的10日线，不是30分钟图上的 MA10。",
};
/* 2026-11-08：电力运营的发电方式徽章（水电/火电/核电/风光/热电联产…），
   数据来自猎手个股行的 `power_type`（后端从 watchlist `power_type` 注入）。 */
const POWER_TYPE_COLORS = {
  "水电": "#1f6feb", "火电": "#bc4c00", "核电": "#8250df", "风光": "#1a7f37",
  "光伏": "#9a6700", "热电联产": "#a40e26", "供热": "#57606a",
  "电网供电": "#0969da", "综合能源": "#57606a", "待定": "#8b949e",
};
function powerTypeBadge(t) {
  if (!t) return "";
  const c = POWER_TYPE_COLORS[t] || "#57606a";
  return `<span class="badge" style="background:${c}22;border:1px solid ${c}88;color:${c};`
    + `font-size:10px;margin-left:4px" title="电力运营·发电方式">${esc(t)}</span>`;
}

function tagBadge(t) {
  const colorMap = {
    up: "t-long", down: "t-short", warn: "approach", neutral: "chop",
  };
  const iconMap = {
    "上行": "↗", "下行": "↘", "震荡": "→", "站上5日线": "⬆️",
    "箱体上沿": "🟠", "箱体下沿": "🔵", "箱体内部": "⚪",
    "向上突破": "🚀", "完全突破": "🔺", "跌破下沿": "⚠️", "筑底": "🧱", "筑顶": "⛰️",
    "日线顶背离": "⛔", "日线底背离": "✅", "超买": "⚠", "超卖": "📉",
    "均线粘合": "≈",       // 2026-10-23：MA5/10/20/30/60 离散度 ≤3%（描述性，非信号）
  };
  const icon = iconMap[t.label] || "";
  // 2026-10-13：破(N)日线 带上**实测数字**（后端 `cur`/`ma`，日线口径）。
  //   owner 三次拿 30 分钟图的 MA5 当"5日线"对账（600362 最近一次：图上 30min MA5=40.94
  //   「站上」，日线 5 日线=41.712「在下方」）。有数字可当场核对，不必反过来怀疑系统。
  const _num = (t.ma != null && t.cur != null && isFinite(t.ma) && isFinite(t.cur))
    ? `　实测：现价 ${t.cur} < 日线均线 ${t.ma}` : "";
  // t.title（2026-10-17）：后端给的可选补充说明 —— 目前用于背离标签带出
  // 「确认于 N 根前（日期）」，否则用户无法判断这条顶背离是今天的还是两周前的。
  const desc = (TAG_DESC[t.label] || t.label) + _num + (t.title ? "　" + t.title : "");
  return `<span class="badge ${colorMap[t.color] || "chop"}" title="${esc(desc)}">${icon}${esc(t.label)}</span>`;
}
// 建仓信号符合度徽章（时机门控：市场有方向/多头结构/回撤到位/金叉加分；盘后计算，实盘盘中显示"—"）
function buildBadge(s) {
  if (s.build_go === undefined) return '<span class="cell-dim" title="实盘盘中不计算，盘后点击今日数据显示">—</span>';
  const regimeCn = {trend_up: "多头", trend_dn: "空头", range: "震荡"}[s.build_regime] || (s.build_regime || "");
  const metTxt = `${regimeCn}·符合${s.build_met}/4`;
  if (s.build_go) {
    return `<span class="badge" title="建仓符合度: ${esc(s.build_reason || "")}" style="background:#1f6f3f;color:#fff">${metTxt}·GO</span>`;
  }
  return `<span class="badge" title="建仓符合度: ${esc(s.build_reason || "")}" style="background:#5a5a6a;color:#ccc">${metTxt}</span>`;
}
// 板块分页翻页
// 2026-10-24：二级分组的「说明 · 个股理由」折叠面板（owner：悬停不好用，要能点开看全部）
function hunterToggleNote(id, btn) {
  const el = document.getElementById(id);
  if (!el) return;
  const show = el.style.display === "none";
  el.style.display = show ? "" : "none";
  if (btn) btn.textContent = (show ? "▾" : "▸") + " 说明 · 个股理由";
}
// 2026-12-05 owner：「二级 ▸ 三级子页 ▸ 个股」逐层展开，三级默认也是打开的。
function hunterToggleL3(id, btn) {
  const rows = document.querySelectorAll('tr[data-l3g="' + id + '"]');
  if (!rows.length) return;
  const show = rows[0].style.display === "none";
  rows.forEach(r => { r.style.display = show ? "" : "none"; });
  if (btn) btn.textContent = show ? "▾" : "▸";
}
function hunterSubTab(btn, sub) {
  const root = btn.closest(".h-expand");
  if (!root) return;
  root.querySelectorAll(".hunter-subpage").forEach(p => {
    p.style.display = (p.dataset.sub === sub) ? "" : "none";
  });
  root.querySelectorAll(".hunter-subtab").forEach(b => {
    b.classList.toggle("active", b === btn);
  });
}
function hunterPage(category, dir) {
  if (!window._hunterPage) window._hunterPage = {};
  window._hunterPage[category] = (window._hunterPage[category] || 0) + dir;
  // 重渲染整个猎手表
  if (state.payload && state.payload.position_builder) {
    const data = window._hunterData;
    if (data) renderHunter(data);
  }
}
// 展开板块：批量拉个股通道标注 + 算板块阶段
// 展开状态/标签缓存模块级保存——分页重渲染后自动恢复展开，避免跳页收起
const hunterOpenSectors = new Set();
/* 2026-12-07 owner：「板块个股数量大时上下翻滚特别慢」。根因：**每个板块的明细行
   （全池 ~6000 行 × 18 列）在渲染时就全塞进了 DOM**，收起只是 CSS `display:none` 隐藏，
   滚动/命中测试/样式重算仍要背着这棵树。现在收起的板块只登记「行构建闭包」，不生成行；
   展开那一刻才调它填 tbody（`toggleSectorExpand`）。每次渲染覆盖登记，数据始终是最新一帧。 */
const HUNTER_ROW_BUILDERS = new Map();
const hunterTagsCache = {};
/* 2026-11-11：选股猎手「站上5日线天数」独立缓存（随标签批一起回来，但**不塞进 tags**，
   否则「标签取齐」判据会被只有天数的条目骗过）。 */
const hunterStreakCache = {};
const hunterStreakPrevCache = {};
const hunterStreakBreakCache = {};
const hunterStreakCurBreakCache = {};

const hunterTagsRetry = {};      // 空结果重试计数（防死循环）
/* 猎手展开行的**实时**行情缓存（2026-10-12）。
   ⚠️ 为什么必须有它：猎手 payload 里的 `change_pct` / `build_price` 是**扫描时**快照
   （实测 300821 显示 10-09 收盘的 +20.01%，当天实时只有 +5.83%）⇒ 直接把 payload 的值
   当"当前涨幅"显示就是**错的**。这里按展开页取实时值就地补，带 TTL 便于 10s 轮询刷新。 */
const hunterQuoteCache = {};   // 平铺：code -> {price, change_pct}（一次请求覆盖所有展开板块）
let hunterQuoteInflight = false;   // **全局单飞**：展开与 10s 轮询会同时触发，必须拦
const HUNTER_QUOTE_TTL_MS = 15000;
/* 诊断钩子：`_diagReport` 定义在 `DOMContentLoaded` 的箭头函数**内部**（顶层调不到），
   故在那里把它赋给这个顶层变量。行情这条链"到底断在后端返空还是 DOM 没命中"，
   光看界面分不出来 —— 这条诊断就是为分辨它而留（2026-10-12）。 */
let _hqDiag = null;
/* 只取**当前渲染出来的行**（分页 → 一页 50 行）。板块可达 200 只，全量取数要等很久，
   而用户此刻只看得到这一页。翻页时 `hunterPage` 会重渲染，本函数会被再次调用去补下一页。 */
function _renderedCodesFor(category) {
  const out = [];
  const el = document.getElementById("hunterBody");
  if (!el) return out;
  el.querySelectorAll("tbody.h-sector-group").forEach(tb => {
    if (tb.getAttribute("data-category") !== category) return;
    tb.querySelectorAll(".h-expand-row").forEach(row => {
      const td = row.querySelector("td");
      if (td) out.push(td.textContent.trim());
    });
  });
  return out;
}

async function loadSectorTags(category) {
  // 2026-10-11 提速（owner：展开后列更新很慢）：
  // ① 只取**当前页**（≤50）而不是整个板块（可达 200）；
  // ② 逐 code 增量取，已缓存的跳过（翻页回来不再重复拉）；
  // ③ 后端走 offline（本地日线缓存，零网络）——见 gui._stock_tags_one。
  const want = _renderedCodesFor(category);
  if (!want.length) return {};
  const have = hunterTagsCache[category] || {};
  const haveS = hunterStreakCache[category] || {};
  const codes = want.filter(c => !(c in have) || !(c in haveS));
  if (!codes.length) return have;
  const _ask = codes;
  try {
    // offline=true（2026-10-11）：猎手是**批量视图**，标签走"本地日线缓存"零网络路径
    //（原来逐只 GM 取日线，而 GM 池 max_workers=1 ⇒ 全串行，实测 150 只 44s → 9s）。
    // 建仓表/持仓体检仍走在线路径，行为不变。
    // 2026-10-23：带上全局选中日 ⇒ 猎手看历史日时标签按**那一天**的日线算（原来永远是今天的）
    const r = await apiCall("load_stock_tags_batch", _ask, true, _panelDate());
    const tagsMap = (r && r.tags) || {};
    // 2026-10-08: 后端**冷启动会先回空 map**（改后台算后），空 map 若被缓存 ⇒ 该板块标签永远空。
    // 故**只缓存非空**；空则稍后重试，等后台算完再填。
    if (Object.keys(tagsMap).length) {
      hunterTagsCache[category] = Object.assign(have, tagsMap);   // 增量并入（翻页不丢已取的）
    }
    // 2026-11-11：站上5日线天数（独立键，不参与「标签取齐」判定）
    const streakMap = (r && r.ma5_streak) || {};
    if (Object.keys(streakMap).length) {
      hunterStreakCache[category] = Object.assign(haveS, streakMap);
    }
    const streakPrevMap = (r && r.ma5_streak_prev) || {};
    if (Object.keys(streakPrevMap).length) {
      hunterStreakPrevCache[category] = Object.assign(hunterStreakPrevCache[category] || {},
        streakPrevMap);
    }
    const streakBreakMap = (r && r.ma5_streak_prev_break) || {};
    if (Object.keys(streakBreakMap).length) {
      hunterStreakBreakCache[category] = Object.assign(hunterStreakBreakCache[category] || {},
        streakBreakMap);
    }
    const streakCurBreakMap = (r && r.ma5_streak_break) || {};
    if (Object.keys(streakCurBreakMap).length) {
      hunterStreakCurBreakCache[category] = Object.assign(
        hunterStreakCurBreakCache[category] || {}, streakCurBreakMap);
    }
    // 2026-10-23（owner：「技术标签更新实在太慢」）：后端改成了**增量交付**（算完一只给一只），
    // 所以这里要「**只要还有缺的码就继续问**」——原来只在"整张 map 为空"时重试 8 次，
    // 拿到第一批就不再问，剩下的永远空着。
    {
      const _hv = hunterTagsCache[category] || {};
      const _hs = hunterStreakCache[category] || {};
      const _miss = want.filter(c => !_hv[c] || !(c in _hs));
      if (!_miss.length) {
        hunterTagsRetry[category] = 0;
      } else if ((hunterTagsRetry[category] || 0) < 40) {
        hunterTagsRetry[category] = (hunterTagsRetry[category] || 0) + 1;
        setTimeout(() => {
          if (hunterOpenSectors.has(category)) loadSectorTags(category);
        }, 3000);
      }
    }
    // 标签到位后，若该板块仍展开则刷新当前可见行（分页跳页后也生效）
    const el = document.getElementById("hunterBody");
    if (el && hunterOpenSectors.has(category)) {
      el.querySelectorAll("tbody.h-sector-group").forEach(tb => {
        if (tb.getAttribute("data-category") === category) applySectorTags(tb, category);
      });
    }
    return tagsMap;
  } catch (e) { return {}; }
}

/* 取**所有展开板块**当前渲染行的并集 code（去重）。一次请求覆盖全部展开板块 ——
   原先是"每个板块各发一次"，展开 5 个板块就是 5 次并发，抢前端在飞位（上限 6）互相排队，
   而这个 GUI 的单次 js_api 基线开销就有 ~1s ⇒ 展开越多越慢。并成一次 = 与展开数无关。 */
function _allRenderedHunterCodes() {
  const out = [];
  const seen = new Set();
  const el = document.getElementById("hunterBody");
  if (!el) return out;
  hunterOpenSectors.forEach(cat => {
    _renderedCodesFor(cat).forEach(c => { if (c && !seen.has(c)) { seen.add(c); out.push(c); } });
  });
  return out;
}

/* 涨幅 >9% 的**特殊标记**（2026-10-20 owner：「选股猎手中涨幅大于 9% 的股票用特殊 logo 标注出来」）。
   数据源**只认真实行情**（`hunterQuoteCache`）：猎手 payload 里的 `change_pct` 是**扫描时**快照，
   可能隔了几天，拿旧值打「大涨」标记就是误导（300821 旧 +20.01% vs 实时 +5.83%）——
   与 `hunterPriceHtml` 同一条铁律：给不出来就什么都不标，不猜。
   阈值 9%：主板涨停 10% / 创业板·科创板 20% ⇒ 9% 统一当「接近涨停」观察线，不按板块区分。 */
const HOT_PCT = 9;
function hotBadgeHtml(pct) {
  if (pct === null || pct === undefined || pct === "") return "";
  const n = Number(pct);
  if (isNaN(n) || n <= HOT_PCT) return "";
  return `<span class="badge hot" title="实时涨幅 +${n.toFixed(2)}% &gt; 9%（接近涨停）">🔥</span>`;
}

/* 猎手展开行「价 / 实时涨幅」格的**内容**（初始渲染与实时补值**共用同一个函数**
   ⇒ 两条路径的口径不可能不一致）。
   ⚠️ `q` 为空 = 行情还没到 ⇒ **绝不回落到扫描时的旧值**：猎手 payload 是"跑扫描那一刻"的快照，
      可能隔了几天。owner 实测 300821 显示 **+20.01%**（10-09 涨停那天的），而当天实时只有 **+5.83%** ——
      把旧值当现值渲染就是严重误导。所以给不出来就明说 ⏳/—。 */
function hunterPriceHtml(q) {
  if (!q || q.price == null) {
    return '<span class="h-px">—</span>'
      + '<div style="font-size:10px" class="h-pct"><span class="cell-dim">⏳</span></div>';
  }
  return `<span class="h-px">${hotBadgeHtml(q.change_pct)}${fmt(q.price)}</span>`
    + `<div style="font-size:10px" class="h-pct">${pctHtml(q.change_pct, "实时涨幅（随行情每 10s 刷新）")}</div>`;
}

/* 猎手展开行「市值」格（2026-10-22 owner 要加一列）。
   单位亿元，来自腾讯快照 f[45]=总市值；`float_mktcap`（流通市值）放 tooltip。
   ⚠️ 与 `hunterPriceHtml` 同一纪律：**取不到就显示 ⏳/—，不回落到任何旧值**。 */
function hunterMktcapHtml(q) {
  if (!q || q.mktcap == null) return '<span class="cell-dim">⏳</span>';
  const v = Number(q.mktcap);
  const txt = v >= 10000 ? (v / 10000).toFixed(2) + "万亿" : Math.round(v).toLocaleString("en-US") + "亿";
  const tip = q.float_mktcap != null
    ? `总市值 ${v.toFixed(0)} 亿 · 流通市值 ${Number(q.float_mktcap).toFixed(0)} 亿`
    : `总市值 ${v.toFixed(0)} 亿`;
  return `<span class="mono" title="${esc(tip)}">${txt}</span>`;
}

/* 猎手页当前是否可见（10s 刷实时行情前判一下，别给看不见的面板出网）。 */
function _hunterTabActive() {
  const p = document.getElementById("tab-hunter");
  return !!(p && p.classList && p.classList.contains("active"));
}

/* P1-10：页面从隐藏回可见 ⇒ 按最新 state 给挂了渲染闸的面板各补画一帧。
   覆盖：PB 大表 / 盘中实时 / 自动盘账单+流水 / 指数板（帧记忆 {d,turn} 直接作 pre 回传，零桥往返）。
   告警响铃、状态栏、轮询节奏在隐藏期间照常运行，不在此处处理。 */
function _repaintAfterHidden() {
  try { if (window._pbLastPayload) renderPB(window._pbLastPayload); } catch (e) { }
  try { const _lf = window._lastLiveFrame; if (_lf) renderLive(_lf.live, _lf.isToday); } catch (e) { }
  try { if (state.autoLedger) renderAutoPnl(state.autoLedger); } catch (e) { }
  try { if (window._lastIndicesFrame) loadIndices(window._lastIndicesFrame); } catch (e) { }
}

/* 「盘中实时」页（tab-signals：指数板 / 盘中状态 / PB 建仓大表都在这页）当前是否可见。
   P1-4③：renderPB/renderLive 在 tab 不可见时只更新 state 不写 DOM，切回时按最新 state 补画。 */
function _signalsTabActive() {
  const p = document.getElementById("tab-signals");
  return !!(p && p.classList && p.classList.contains("active"));
}

/* 取**实时**价/涨幅（2026-10-12 改：一次覆盖全部展开板块）。
   ⚠️ 三条约束都在这里解决，别退回"每板块一次"：
     ① **一次请求**覆盖所有展开板块（`_allRenderedHunterCodes` 并集去重）⇒ 与展开数无关；
     ② **全局单飞**：展开与 10s 轮询会同时触发，不拦就会并发，而这个 GUI 每次 js_api 基线
        ~1s、前端在飞上限 6 ⇒ 一并发就互相排队，越点越慢；
     ③ **全局 TTL**：10s 轮询下 15s 内不重复取，避免自己和上一轮打架。 */
let hunterQuoteLast = 0;
let hunterQuoteRetry = 0;
/* 2026-11-13 owner：「站上5日线的数字没有实时更新」。猎手那列原来只在 `load_stock_tags_batch`
   里取一次就被 `hunterStreakCache` 钉死 ⇒ 盘中不再变。现在与价同拍取（同一次
   `load_quotes_for`，后端用当日实时价算今日那根），每次成功取回**整份替换**。 */
let hunterStreakLive = {};
let hunterStreakPrevLive = {};
let hunterStreakBreakLive = {};
let hunterStreakCurBreakLive = {};
async function loadHunterQuotes(force) {
  if (hunterQuoteInflight) return;                 // ② 全局单飞
  const now = Date.now();
  if (!force && now - hunterQuoteLast < HUNTER_QUOTE_TTL_MS) { _applyHunterQuotes(); return; }
  const codes = _allRenderedHunterCodes();
  if (!codes.length) return;
  const t0 = Date.now();
  hunterQuoteInflight = true;
  try {
    // 带上面板日期：看历史日时后端按**那天**算（不掺今天的实时价）
    const r = await apiCall("load_quotes_for", codes, _panelDate());
    // 契约：`{quotes: {code: {price, change_pct}}, count}`（与 load_quotes 同款包法）。
    // ⚠️ 后端**必须**包 `quotes` 键 —— 曾经返回裸字典 ⇒ 这里永远读到 {} ⇒ 整列永远 ⏳。
    const qm = (r && r.quotes) || {};
    const got = Object.keys(qm).length;
    // ⚠️ 只认**非空**结果：冷启动/网络抖动会回空 map，若拿空当成功会把 TTL 刷新掉、
    //    之后 15s 内不再重试 ⇒ 整块面板干等。
    if (got) {
      Object.assign(hunterQuoteCache, qm);         // 平铺：code -> {price, change_pct}
      // 站上5日线天数与价同拍：每次成功取回**整份替换**（含 null = 未站上/缓存不足）
      const sm = (r && r.ma5_streak) || {};
      if (Object.keys(sm).length) hunterStreakLive = sm;
      const sp = (r && r.ma5_streak_prev) || {};
      if (Object.keys(sp).length) hunterStreakPrevLive = sp;
      const sb = (r && r.ma5_streak_prev_break) || {};
      if (Object.keys(sb).length) hunterStreakBreakLive = sb;
      const scb = (r && r.ma5_streak_break) || {};
      if (Object.keys(scb).length) hunterStreakCurBreakLive = scb;
      hunterQuoteLast = Date.now();
      hunterQuoteRetry = 0;
    } else if (hunterQuoteRetry < 3) {
      hunterQuoteRetry++;
      if (_hqDiag) _hqDiag("hunter_hq_js", Date.now() - t0,
                           `req=${codes.length} got=0 将重试${hunterQuoteRetry}`);
      setTimeout(() => { if (hunterOpenSectors.size) loadHunterQuotes(true); }, 3000);
      return;                                       // 本轮不 apply（拿不到就别刷成 —）
    }
    const patched = _applyHunterQuotes();
    if (_hqDiag) _hqDiag("hunter_hq_js", Date.now() - t0,
                         `req=${codes.length} got=${got} patched=${patched}`);
  } catch (e) {
    // 静默会让人无从判断（本仓踩过"告警从未发出"的坑）⇒ 只记诊断，不打断面板
    if (_hqDiag) _hqDiag("hunter_hq_js", Date.now() - t0,
                         `EXC ${String(e && e.message || e).slice(0, 50)}`);
  }
  finally { hunterQuoteInflight = false; }
}

/* 就地补价/涨幅到**所有**展开行。**用 data-hcode 定位**，不按 `td.textContent`
   （列序一改就填错位，本文件在标签列上吃过这个亏，见 applySectorTags 注释）。 */
function _applyHunterQuotes() {
  const el = document.getElementById("hunterBody");
  if (!el) return 0;
  let n = 0;
  // 2026-11-24 owner 报 UI 卡顿：这里原来把 `hunterBody` 里**全部已渲染行**（≈2300 行 ×
  // 3 列 = 6871 格）每 15s 全量重写 innerHTML —— 而该次请求只带 60 个码，其余行刷了也是
  // 同一份旧值。JS 主线程被堵 1~1.6s（jsblock 实测 3.7s@猎手跑完那一拍）。
  // 现在：只写「缓存里有值」的码 + 内容没变不碰 DOM（两次遍历都是 data-hcode 定位，语义不变）。
  const _set = (td, html) => {
    if (td.innerHTML === html) return 0;
    td.innerHTML = html;
    return 1;
  };
  el.querySelectorAll(".h-expand-row td.h-price[data-hcode]").forEach(td => {
    const c = td.getAttribute("data-hcode");
    if (!(c in hunterQuoteCache)) return;
    // 与初始渲染共用 `hunterPriceHtml`；取不到就回落成 ⏳/—（**不回落到扫描时的旧值**）
    n += _set(td, hunterPriceHtml(hunterQuoteCache[c]));
  });
  // 市值列与价同源（同一次 load_quotes_for 的返回），一起补
  el.querySelectorAll(".h-expand-row td.h-mktcap[data-hcode]").forEach(td => {
    const c = td.getAttribute("data-hcode");
    if (!(c in hunterQuoteCache)) return;
    n += _set(td, hunterMktcapHtml(hunterQuoteCache[c]));
  });
  // 2026-11-13：站上5日线天数（与价同源同拍）。**只补本次返回里有的码** ——
  // 拿不到就保留标签批那份，别刷成「—」冒充"已破线"。
  el.querySelectorAll(".h-expand-row td.h-ma5streak[data-hcode]").forEach(td => {
    const c = td.getAttribute("data-hcode");
    if (Object.prototype.hasOwnProperty.call(hunterStreakLive, c)) {
      n += _set(td, ma5StreakHtml(hunterStreakLive[c]));
    }
  });
  el.querySelectorAll(".h-expand-row td.h-ma5prev[data-hcode]").forEach(td => {
    const c = td.getAttribute("data-hcode");
    if (Object.prototype.hasOwnProperty.call(hunterStreakPrevLive, c)) {
      n += _set(td, ma5PrevHtml(hunterStreakPrevLive[c]));
    }
  });
  el.querySelectorAll(".h-expand-row td.h-ma5break[data-hcode]").forEach(td => {
    const c = td.getAttribute("data-hcode");
    if (Object.prototype.hasOwnProperty.call(hunterStreakCurBreakLive, c)) {
      n += _set(td, ma5CurBreakHtml(hunterStreakCurBreakLive[c]));
    }
  });
  el.querySelectorAll(".h-expand-row td.h-ma5prevbreak[data-hcode]").forEach(td => {
    const c = td.getAttribute("data-hcode");
    if (Object.prototype.hasOwnProperty.call(hunterStreakBreakLive, c)) {
      n += _set(td, ma5PrevBreakHtml(hunterStreakBreakLive[c]));
    }
  });
  // 破5日线实时（2026-12-11 owner：盘中变红不及时）：MA5=(sum4+现价)/5，切换整行底色。
  // 无 ma5_prev4_sum（缓存不足）不动；mark-red（红名单）行的红底优先，也不动。
  el.querySelectorAll(".h-expand-row[data-ma5sum]").forEach(row => {
    const c = String(row.getAttribute("data-hcode") || "").split("_")[0];
    const s4 = parseFloat(row.getAttribute("data-ma5sum") || "NaN");
    const q = hunterQuoteCache[c];
    if (!isFinite(s4) || s4 <= 0 || !q || q.price == null) return;
    if (row.classList.contains("mark-red")) return;
    const _ma5 = (s4 + q.price) / 5;
    row.style.background = q.price < _ma5 ? "rgba(248,81,73,.12)" : "rgba(63,185,80,.10)";
  });
  return n;   // 返回命中/变更格数 ⇒ 诊断能分辨"没拿到值"与"没命中 DOM"
}

function applySectorTags(tbody, category) {
  // 2026-10-18：方格布局后，阶段徽章在 `.hunter-tile-head`（tbody 外面），明细在
  // `.hunter-detail`；旧表格结构（.h-expand-wrap）保留兜底，别让别的调用点静默失效。
  const card = (tbody.closest && tbody.closest(".hunter-tile")) || null;
  const wrap = (card && card.querySelector(".hunter-detail"))
    || tbody.querySelector(".h-expand-wrap");
  const stageEl = (card && card.querySelector(".h-stage-badge"))
    || tbody.querySelector(".h-stage-badge");
  const tagsMap = hunterTagsCache[category] || {};
  const streakMap = hunterStreakCache[category] || {};
  if (!wrap) return;
  // 状态条：仅当**本次渲染出来的行全部拿到标签**才撤（增量取数下"有任意一条"不等于取完）
  const _rows = Array.from(wrap.querySelectorAll(".h-expand-row"));
  const _allTagged = _rows.length > 0 && _rows.every(r => {
    const td = r.querySelector("td");
    return td && tagsMap[td.textContent.trim()];
  });
  if (_allTagged) {
    wrap.querySelectorAll(".h-updating-strip").forEach(x => x.remove());
    wrap.querySelectorAll(".h-updating-foot").forEach(x => x.remove());
  }
  // 更新展开行标签列
  wrap.querySelectorAll(".h-expand-row").forEach(row => {
    const code = row.querySelector("td").textContent.trim();
    const info = tagsMap[code];
    if (info && info.tags) {
      // 2026-10-08: 按 class 定位标签列（此前按 tds[2] 固定下标，列序改成建仓表同款后填错位）
      const _tagsTd = row.querySelector("td.h-tags");
      if (_tagsTd) {
        // 幂等：按 label 去重（后端历史缓存可能已累积重复的 PE/PB）；
        const _seen = new Set();
        const _uniq = (info.tags || []).filter(t => {
          const k = String((t && t.label) || "");
          if (_seen.has(k)) return false;
          _seen.add(k); return true;
        });
        _tagsTd.innerHTML = _uniq.map(t => tagBadge(t)).join(" ");
      }
      // 2026-10-23：偏离365日线随标签批一起回来（同一份 payload），就地回填
      const _d365Td = row.querySelector("td.h-dev365");
      if (_d365Td) _d365Td.innerHTML = dev365InnerHtml(info.dev365);
      // 2026-10-28：5 日乖离度同源同批（同一个 dict），同样就地回填
      const _b5Td = row.querySelector("td.h-bias5");
      if (_b5Td) {
        _b5Td.innerHTML = bias5InnerHtml(info.bias5);
        _b5Td.title = bias5Tip(info.bias5);
      }
      // 2026-10-30：近30日上涨次数占比同源同批，就地回填
      const _u30Td = row.querySelector("td.h-up30");
      if (_u30Td) {
        _u30Td.innerHTML = up30InnerHtml(info.up30, info.up30_prev);
        _u30Td.title = up30Tip(info.up30, info.up30_prev);
      }
    }
    // 2026-11-11：站上5日线天数独立回填（🔥 徽标；不等标签取齐）
    // 2026-11-13：标签批可能比 10s 行情批**旧** ⇒ 有实时值就让它赢，别用旧值盖新值。
    const _msTd = row.querySelector("td.h-ma5streak");
    if (_msTd) {
      if (code in hunterStreakLive) _msTd.innerHTML = ma5StreakHtml(hunterStreakLive[code]);
      else if (streakMap[code] !== undefined) _msTd.innerHTML = ma5StreakHtml(streakMap[code]);
    }
    const _mpTd = row.querySelector("td.h-ma5prev");
    if (_mpTd) {
      const _pm = hunterStreakPrevCache[category] || {};
      if (code in hunterStreakPrevLive) _mpTd.innerHTML = ma5PrevHtml(hunterStreakPrevLive[code]);
      else if (_pm[code] !== undefined) _mpTd.innerHTML = ma5PrevHtml(_pm[code]);
    }
    const _mbTd = row.querySelector("td.h-ma5break");
    if (_mbTd) {
      const _cm = hunterStreakCurBreakCache[category] || {};
      if (code in hunterStreakCurBreakLive) _mbTd.innerHTML = ma5CurBreakHtml(hunterStreakCurBreakLive[code]);
      else if (_cm[code] !== undefined) _mbTd.innerHTML = ma5CurBreakHtml(_cm[code]);
    }
    const _mpbTd = row.querySelector("td.h-ma5prevbreak");
    if (_mpbTd) {
      const _bm = hunterStreakBreakCache[category] || {};
      if (code in hunterStreakBreakLive) _mpbTd.innerHTML = ma5PrevBreakHtml(hunterStreakBreakLive[code]);
      else if (_bm[code] !== undefined) _mpbTd.innerHTML = ma5PrevBreakHtml(_bm[code]);
    }
  });
  // 板块阶段判定（用 trend）
  // 2026-10-24：若后端已下发概念广度阶段（data-breadth=1），**不要**用个股趋势覆盖它——
  // 两者口径不同：breadth=板块涨停家数生命周期；trend=板块内个股趋势占比。后者只是兜底。
  if (stageEl && stageEl.dataset && stageEl.dataset.breadth === "1") return;
  const vals = Object.values(tagsMap).map(x => x && x.trend).filter(Boolean);
  const up = vals.filter(v => v === "up").length;
  const down = vals.filter(v => v === "down").length;
  if (vals.length >= 5) {
    const ratio = up / (up + down || 1);
    const stage = ratio >= 0.6 ? '<span class="badge signal">🔥 强势上攻</span>'
      : ratio >= 0.4 ? '<span class="badge approach">➡️ 分化震荡</span>'
      : '<span class="badge t-short">📉 弱势下行</span>';
    if (stageEl) stageEl.innerHTML = stage;
  } else if (stageEl) {
    stageEl.innerHTML = `<span class="cell-dim">样本少</span>`;
  }
}

async function toggleSectorExpand(head, category) {
  // 2026-10-18：方格布局 —— head 是 `.hunter-tile-head`（不再是 `<tr>`），
  // 明细是同一张卡里的 `.hunter-detail`；展开时卡片跨整行（CSS `.hunter-tile.open`）。
  const card = head.closest ? head.closest(".hunter-tile") : null;
  const wrap = card ? card.querySelector(".hunter-detail") : head.nextElementSibling;
  if (!wrap) return;
  const opening = !wrap.classList.contains("open");
  wrap.classList.toggle("open", opening);
  if (card) card.classList.toggle("open", opening);
  const arw = card && card.querySelector(".bk-arrow");
  if (arw) arw.textContent = opening ? "▾" : "▸";
  if (opening) hunterOpenSectors.add(category); else hunterOpenSectors.delete(category);
  if (!opening) return;
  const tbody = wrap.querySelector("tbody.h-sector-group");
  // 懒填行（2026-12-07）：收起状态下没生成明细行，展开这一刻才构建并插入。
  // 先填再 await 标签 —— applySectorTags / _renderedCodesFor 都按 DOM 里的行取码。
  if (tbody && !tbody.querySelector(".h-expand-row")) {
    const _build = HUNTER_ROW_BUILDERS.get(category);
    if (_build) {
      try { tbody.innerHTML = _build(); } catch (e) { /* 单板块失败不阻断标签/行情 */ }
    }
  }
  // 实时价/涨幅：**先发**，与标签**并行**跑（2026-10-12）。⚠️ 上一版误把它放在 `await` 之后 ⇒
  // 白等标签 4~7 秒才发请求，等于没优化。必须在这行 await **之前**。
  loadHunterQuotes();
  await loadSectorTags(category);
  if (tbody) applySectorTags(tbody, category);
}
let hunterHistoryDates = [];

/* 历史日期控件（2026-10-17 改造）：原来是个原生 `<select>`，在 WebView2 里**鼠标点不开**
   （owner 反馈；后端 `available_hunter_dates` 实测返回 95 个日期，不是没数据）。
   改用与「建仓信号扫描」同款、已验证可用的 `<input type="date">`。
   本函数只负责给个合理默认值（最新可用日期），不再填充下拉项。 */
async function initHunterDates() {
  const el = document.getElementById("hunterDate");
  if (!el || el.value) return;                 // 已有值（用户手选过）就别覆盖
  try {
    const dates = await apiCall("available_hunter_dates");
    hunterHistoryDates = dates || [];
    el.value = (hunterHistoryDates[0] && hunterHistoryDates[0].date) || state.date || todayStr();
  } catch (e) {
    // 桥接失败也要可用：退回当前选中日，别留一个空控件
    el.value = state.date || todayStr();
  }
}

// ---- 主要指数实时状态板（2026-09-28；点击看K线，与个股一致）----
// 成交额格式化：≥1万亿用「万亿」，否则用「亿」
function fmtAmount(v) {
  if (v == null || isNaN(v)) return "—";
  if (v >= 1e12) return (v / 1e12).toFixed(2) + "万亿";
  return Math.round(v / 1e8).toLocaleString("en-US") + "亿";
}
// 两市成交额卡片（2026-09-30）：市场级汇总，非指数 ⇒ **不挂 openStockChart**。
// 后端已按「盘中比昨日同期 / 收盘比全日」算好，此处只渲染并如实标出 basis。
function turnoverCard(t) {
  if (!t || !t.available) {
    // 2026-10-21：区分「还在首次取数(warming)」与「真失败」——两者都渲染成"不可用"会让人以为
    //   数据断了，而 warming 其实下一秒就回来（后端单飞刷新 + 8s 失败短缓存）。
    const why = (t && t.error) ? t.error : (t && t.warming ? "取数中…" : "不可用");
    return `<div class="idx-card idx-card-err" style="min-width:150px;text-align:center"
        title="${esc("两市成交额：" + why)}">
      <div style="font-size:13px;color:var(--text-dim)">两市成交额</div>
      <div class="mono" style="font-size:13px;color:var(--text-dim)">—</div>
      <div style="font-size:10px;color:var(--text-dim)">${esc(why)}</div>
    </div>`;
  }
  const pct = t.pct;
  const cls = pct > 0.05 ? "up" : pct < -0.05 ? "down" : "cell-dim";
  const pctTxt = (pct == null) ? "—" : `${pct >= 0 ? "+" : ""}${fmt(pct, 2)}%`;
  const basis = t.basis === "同期" ? "vs昨日同期" : "vs昨日全日";
  // 分腿拆解（后端 by_leg）：无北交所时如实标出，避免把"少算 120 亿"当正常
  const LEG = { sh000001: "沪", sz399106: "深", bj899050: "北" };
  const byLeg = t.by_leg || {};
  const legTxt = Object.keys(LEG).filter(k => byLeg[k] != null)
    .map(k => `${LEG[k]} ${Math.round(byLeg[k] / 1e8).toLocaleString("en-US")}`).join(" + ");
  const tip = `今日 ${t.day} · 昨日 ${t.prev_day}\n`
    + (legTxt ? `分腿(亿)：${legTxt}\n` : "")
    + `今日${t.basis} ${Math.round(t.amount / 1e8).toLocaleString("en-US")}亿\n`
    + `昨日${t.basis} ${Math.round(t.amount_prev / 1e8).toLocaleString("en-US")}亿\n`
    + (t.delta != null ? `增量 ${t.delta >= 0 ? "+" : "−"}${Math.abs(Math.round(t.delta / 1e8)).toLocaleString("en-US")}亿\n` : "")
    + (t.basis === "同期"
        ? `（盘中口径：两边都只算到 ${t.as_of}）`
        : "（已收盘口径：两边都是全日）")
    + (t.projected != null
        ? `\n预测全日 ${fmtAmount(t.projected)}`
          + `\n方法：近 ${t.proj_days || 0} 个交易日「同一时刻」的累计占全日比例`
          + `（当前已走 ${((t.proj_frac || 0) * 100).toFixed(1)}%）外推`
        : "")
    + (t.bse_included ? "\n口径：沪(上证指数)+深(深证综指)+北(北证50，全北交所)" : "");
  // 北交所不可得 ⇒ 降级为沪深口径，明示（否则数值会比同花顺低 ~120 亿）
  const warn = t.bse_included === false
    ? `<div style="font-size:10px;color:var(--warn,#d29922)">沪深口径·北交所不可得</div>` : "";
  // 冷启动快照：加了"（快照）"标记 + tooltip 给出快照时刻（安全契约：不得静默当实时）
  const stale = t.stale
    ? `<div style="font-size:10px;color:var(--warn,#d29922)"
         title="${esc("冷启动快照，非实时；后台刷新中")}">快照 ${esc(t.snapshot_ts || "—")}</div>` : "";
  // 2026-10-23 owner：「要显示增量多少资金」+「预测今天的成交额」。
  // 增量 = 今日 − 昨日（与上面百分比**同分母**：盘中比同期、收盘比全日）。
  const deltaTxt = (t.delta == null) ? ""
    : `<div class="mono ${t.delta > 0 ? "up" : t.delta < 0 ? "down" : "cell-dim"}"
         style="font-size:11px">增量 ${t.delta >= 0 ? "+" : "−"}${Math.abs(Math.round(t.delta / 1e8)).toLocaleString("en-US")}亿</div>`;
  // 预测全日：只在盘中给（收盘后 amount 本身就是全日，没有"预测"这回事）
  const projTxt = (t.projected == null) ? ""
    : `<div class="mono" style="font-size:10px;color:var(--text-dim)"
         title="${esc(`按近 ${t.proj_days || 0} 个交易日同一时刻(${t.as_of})的累计占比 `
                     + `${((t.proj_frac || 0) * 100).toFixed(1)}% 外推`)}">预计全日 <b>${fmtAmount(t.projected)}</b></div>`;
  // 2026-10-27：双击这张卡 = 打开两市成交额独立窗口（可缩放/放大）。
  return `<div class="idx-card${t.stale ? " idx-card-stale" : ""}" style="min-width:150px;text-align:center;cursor:zoom-in"
      ondblclick="openTurnoverWin()" title="${esc(tip + "\n\n双击放大为独立窗口")}">
    <div style="font-size:13px;color:var(--text-dim)">两市成交额${t.bse_included === false ? "（缺北）" : ""}${t.stale ? "（快照）" : ""}</div>
    <div class="mono" style="font-size:16px;font-weight:700">${fmtAmount(t.amount)}</div>
    <div class="mono ${cls}" style="font-size:11px">${pctTxt}
      <span style="color:var(--text-faint);font-size:10px">${basis}</span></div>
    ${deltaTxt}
    ${projTxt}
    ${warn}
    ${stale}
  </div>`;
}
/* 指数全成分弹窗的服务周期常量：必须**先于** loadIndices 声明（模板里引用 _IM_NAMES，
   放到后面会 TDZ）。前端 10s 轮询；后端 TTL=15s ⇒ TTL > 周期，隔拍命中。 */
const INDEX_MEMBERS_POLL_MS = 10000;
const _IM_NAMES = new Set(["中证A500", "中证1000", "中证2000", "中证500", "沪深300", "上证50",
                           "科创50", "创业板指", "创业板50", "深证成指", "北证50"]);
const _imState = { name: "", timer: null, rows: [], sort: "chg", busy: false };

// 指数列表来自后端 core.board_index.GUI_INDEX_BOARD（单一真源），实时源掘金（不可用降级腾讯）。
// `pre`（2026-10-28）：`{d, turn}` 由 poll_live_bundle 一次带回；缺省时按原路各自取。
async function loadIndices(pre) {
  const body = document.getElementById("indicesBody");
  const meta = document.getElementById("indexBoardMeta");
  if (!body) return;
  try {
    // 成交额与指数并行取（成交额后端 60s 去重，不随 10s 轮询打 GM）
    let d, turn;
    if (pre && pre.d) {
      d = pre.d;
      turn = (pre.turn === undefined ? null : pre.turn);
    } else {
      [d, turn] = await Promise.all([
        apiCall("load_indices"),
        apiCall("load_market_turnover").catch(() => null),
      ]);
    }
    const idx = (d && d.indices) || [];
    // P1-10：帧记忆（{d, turn} 直接可作 pre 回传 ⇒ 回可见补画零桥往返）；
    // 页面隐藏时只存帧、跳过整板 DOM 重建（数据照拉，告警/轮询逻辑不受影响）。
    window._lastIndicesFrame = { d, turn };
    if (document.hidden) return;
    if (!idx.length) {
      body.innerHTML = '<div class="empty">指数行情不可用</div>';
      return;
    }
    const reg = d.regime
      ? `大盘 ${esc(d.regime)}${d.days_in_regime ? " 第" + d.days_in_regime + "天" : ""}` : "";
    // 冷启动快照（2026-10-10）：后端从磁盘 last-good 快照秒返时必带 stale=true。
    // **必须显式标注**，绝不能把过期价静默渲染成实时值（交易台安全契约）。约 10s 内被下一轮轮询替换。
    const staleTxt = d.stale
      ? `⚠ 快照 ${esc(d.snapshot_ts || "—")}（后台刷新中）`
      : (d.ts ? "更新于 " + d.ts : "");
    if (meta) {
      meta.textContent = [staleTxt, reg].filter(Boolean).join(" · ");
      meta.classList.toggle("meta-stale", !!d.stale);
    }

    // 有效背离角标：同一指数多周期时优先显示「有边际」的那条
    const divBySym = {};
    (state.indexDivergences || []).forEach(a => {
      const cur = divBySym[a.symbol];
      if (!cur || (a.significant && !cur.significant)) divBySym[a.symbol] = a;
    });

    body.innerHTML = `
      <div style="display:flex;gap:10px;flex-wrap:wrap">
        ${idx.map(i => {
          if (i.error) {
            // 取不到也占位（后端有意不下发 price）→ 置灰 + 显式原因，避免"少了一个"看不懂
            return `<div class="idx-card idx-card-err" style="min-width:132px;text-align:center"
                title="${esc(i.name + "：" + i.error)}">
              <div style="font-size:13px;color:var(--text-dim)">${esc(i.name)}</div>
              <div class="mono" style="font-size:13px;color:var(--text-dim)">—</div>
              <div style="font-size:10px;color:var(--text-dim)">${esc(i.error)}</div>
            </div>`;
          }
          const pct = i.change_pct;
          // 数据不是今天的（通达信本地没更新）⇒ 涨跌幅不上红绿，避免把上周五的涨跌
          // 混进今天的一排实时数字里（下面另有「数据日」小字标注）。
          const cls = i.stale ? "cell-dim" : (pct > 0.05 ? "up" : pct < -0.05 ? "down" : "cell-dim");
          const pctTxt = (pct == null) ? "—" : `${pct >= 0 ? '+' : ''}${fmt(pct, 2)}%`;
          const div = divBySym[i.symbol];
          const badge = div
            ? `<div class="div-badge ${div.type === "顶" ? "div-badge-top" : "div-badge-bottom"}"
                 title="${esc(div.freq + div.type + "背离｜" + div.evidence + "｜" + div.disclaimer)}">${div.type}背离 ${esc(div.freq)}</div>`
            : "";
          const srcTxt = i.source === "tencent" ? "腾讯"
            : (i.source === "em" ? "东财" : (i.source === "tdx" ? "通达信"
              : (i.source === "csindex" ? "中证指数" : "")));
          // 2026-10-26：平均股价改由**通达信本地**读取。通达信的 .day 只在客户端下载后才更新，
          // 所以可能滞后一天 —— 这种情况必须把「数据日」写出来，不能把昨天的收盘当实时价。
          // 2026-12-06：中证2000 走中证官网，官网只给「最近交易日」⇒ 同样按数据日标注。
          const _srcName = i.source === "tdx" ? "通达信本地"
            : (i.source === "csindex" ? "中证指数官网" : "数据源");
          const _asofTxt = i.stale && i.asof
            ? `<div style="font-size:9px;color:#d29922" title="${_srcName}数据停在 ${esc(i.asof)}，${i.source === "tdx" ? "打开通达信下载后会自动更新" : "下个交易日开盘后自动更新"}">数据日 ${esc(i.asof)}</div>`
            : "";
          // 中证2000：腾讯/新浪/东财/掘金都没有它的日线（2026-12-06 实测 kline 全空），
          // 点开只会是一张坏图 ⇒ 这张卡不挂 K 线入口，只在 tooltip 里说清。
          const _noKline = i.source === "csindex";
          const _tip = _noKline
            ? `${i.asof ? `数据日 ${i.asof}｜` : ""}中证指数官网发布，暂无日线数据源（不提供K线）`
            : `点击查看K线${i.asof ? `｜数据日 ${i.asof}` : ""}${i.stale ? `（${_srcName}未更新到今日，下方数值为该日收盘）` : ""}`;
          return `<div class="idx-card" style="cursor:${_noKline ? "default" : "pointer"};min-width:132px;text-align:center;position:relative"
              ${_noKline ? "" : `onclick="openStockChart('${i.symbol}','${esc(i.name)}')"`} title="${esc(_tip)}">
            <div style="font-size:13px;color:var(--text-dim)">${esc(i.name)}${srcTxt ? `<span class="idx-src">${srcTxt}</span>` : ""}</div>
            <div class="mono" style="font-size:16px;font-weight:700">${fmt(i.price, 2)}</div>
            <div class="mono ${cls}" style="font-size:11px">${pctTxt}</div>
            ${_asofTxt}
            ${badge}
            ${_IM_NAMES.has(i.name) ? `<button class="mini-btn" style="margin-top:4px;font-size:10px;padding:1px 7px"
                title="查看 ${esc(i.name)} 全部成分股（涨幅 / 总市值）"
                onclick="event.stopPropagation();openIndexMembers('${esc(i.name)}')">成分股</button>` : ""}
          </div>`;
        }).join("")}
        ${turnoverCard(turn)}
      </div>`;
  } catch (e) {
    body.innerHTML = `<div class="empty">指数加载失败: ${esc(e.message)}</div>`;
  }
}

/* ══ 指数全成分弹窗（2026-12-06 owner：「增加一个按钮，点击后查看所有成分股的涨幅和市值」）══
   入口 = 指数板上每张卡的「成分股」按钮（中证A500/中证1000/中证500/沪深300/上证50/
   科创50/创业板指/创业板50/深证成指/北证50 —— 与后端 `_IDX_MEMBER_NAMES` 同表）。
   数据 = `load_index_members`（SWR：旧值立返 + 后台单飞；行情走 QuoteBus 共享档）。
   弹窗打开期间 10s 轮询；与后端 TTL=15s 配（TTL > 周期 ⇒ 隔拍命中，无相位病）。 */
function openIndexMembers(name) {
  name = String(name || "");
  if (!name) return;
  _imState.name = name;
  _imState.rows = [];
  _imState.sort = "chg";
  let m = document.getElementById("idxMembersModal");
  if (!m) {
    m = document.createElement("div");
    m.id = "idxMembersModal";
    m.className = "modal-mask";
    m.style.display = "none";
    m.innerHTML = `
      <style>
        #idxMembersModal .im-tb { width: 100%; border-collapse: collapse; font-size: 11px; }
        #idxMembersModal .im-tb th { position: sticky; top: 0; background: #161b22; color: #8b949e;
          font-weight: 600; padding: 4px 8px; text-align: right; cursor: pointer; user-select: none;
          border-bottom: 1px solid #30363d; white-space: nowrap; }
        #idxMembersModal .im-tb th:nth-child(1), #idxMembersModal .im-tb th:nth-child(2) { text-align: left; }
        #idxMembersModal .im-tb td { padding: 2px 8px; text-align: right; white-space: nowrap;
          border-bottom: 1px solid rgba(48,54,61,.4); }
        #idxMembersModal .im-tb td:nth-child(1), #idxMembersModal .im-tb td:nth-child(2) { text-align: left; }
        #idxMembersModal .im-tb tr:hover td { background: rgba(88,166,255,.08); cursor: pointer; }
      </style>
      <div class="modal" style="width:760px;max-width:94vw;height:78vh;display:flex;flex-direction:column">
        <div class="modal-title"><span id="idxMembersTitle">成分股</span>
          <div style="display:flex;gap:6px"><button class="mini-btn" onclick="closeIndexMembers()">×</button></div></div>
        <div id="idxMembersMeta" class="cell-dim" style="font-size:11px;padding:2px 12px 4px"></div>
        <div style="flex:1;min-height:0;overflow:auto;padding:0 8px 8px">
          <table class="im-tb">
            <thead><tr>
              <th data-im-sort="code">代码</th><th data-im-sort="name">名称</th>
              <th data-im-sort="price">最新价</th><th data-im-sort="chg">涨幅</th>
              <th data-im-sort="mktcap">总市值(亿)</th>
            </tr></thead>
            <tbody id="idxMembersBody"></tbody>
          </table>
        </div>
      </div>`;
    document.body.appendChild(m);
    m.addEventListener("click", (ev) => { if (ev.target === m) closeIndexMembers(); });
    m.querySelectorAll("th[data-im-sort]").forEach(th => {
      th.addEventListener("click", () => {
        const k = th.getAttribute("data-im-sort");
        const cur = String(_imState.sort || "chg");
        const curKey = cur.split(":")[0], curDir = cur.split(":")[1] || "desc";
        // 同列再点反序；换列默认：代码/名称升序，涨幅/市值/价格降序
        if (curKey === k) _imState.sort = k + (curDir === "desc" ? ":asc" : ":desc");
        else _imState.sort = k + ((k === "code" || k === "name") ? ":asc" : ":desc");
        _imRenderMembers();
      });
    });
  }
  m.style.display = "flex";
  const t = document.getElementById("idxMembersTitle");
  if (t) t.textContent = `${name} · 全部成分股`;
  const meta = document.getElementById("idxMembersMeta");
  if (meta) meta.textContent = "加载中…";
  clearInterval(_imState.timer);
  _imState.timer = setInterval(() => { if (_imState.name) _imRefreshMembers(); },
                              INDEX_MEMBERS_POLL_MS);
  _imRefreshMembers();
}

function closeIndexMembers() {
  _imState.name = "";
  _imState.rows = [];
  clearInterval(_imState.timer);
  _imState.timer = null;
  const m = document.getElementById("idxMembersModal");
  if (m) m.style.display = "none";
}

async function _imRefreshMembers() {
  const name = _imState.name;
  if (!name || _imState.busy) return;
  _imState.busy = true;
  try {
    const d = await apiCall("load_index_members", name);
    if (_imState.name !== name) return;            // 期间换了指数 ⇒ 丢弃旧响应
    const meta = document.getElementById("idxMembersMeta");
    if (!d || !d.available) {
      if (meta) meta.textContent = (d && d.error) ? d.error : "不可用";
      return;
    }
    _imState.rows = d.rows || [];
    if (meta) {
      const chg = _imState.rows.map(r => r.change_pct).filter(v => v != null);
      const avg = chg.length ? chg.reduce((a, b) => a + b, 0) / chg.length : null;
      meta.textContent = `${d.count} 只 · 上涨 ${chg.filter(v => v > 0).length} / 下跌 ${chg.filter(v => v < 0).length}`
        + (avg != null ? ` · 平均涨幅 ${avg >= 0 ? "+" : ""}${avg.toFixed(2)}%` : "")
        + ` · ${d.ts ? "行情 " + d.ts : ""}${d.stale ? "（旧值刷新中）" : ""}`
        + ` · 总市值 = 腾讯快照口径（亿元）· 点击行看 K 线`;
    }
    _imRenderMembers();
  } catch (e) {
    const meta = document.getElementById("idxMembersMeta");
    if (meta) meta.textContent = "加载失败：" + ((e && (e.message || e)) || "未知");
  } finally {
    _imState.busy = false;
  }
}

function _imRenderMembers() {
  const tbody = document.getElementById("idxMembersBody");
  if (!tbody) return;
  const [k, dir] = (_imState.sort || "chg").split(":");
  const _v = (r) => (k === "chg" ? r.change_pct : k === "mktcap" ? r.mktcap
    : k === "price" ? r.price : k === "name" ? r.name : r.code);
  const rows = _imState.rows.slice().sort((a, b) => {
    const va = _v(a), vb = _v(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;                       // 缺值永远沉底
    if (vb == null) return -1;
    const cmp = (typeof va === "string") ? String(va).localeCompare(String(vb), "zh")
      : (Number(va) - Number(vb));
    return dir === "asc" ? cmp : -cmp;
  });
  tbody.innerHTML = rows.map(r => {
    const pct = r.change_pct;
    const cls = pct == null ? "cell-dim" : pct > 0.05 ? "up" : pct < -0.05 ? "down" : "cell-dim";
    const pctTxt = pct == null ? "—" : `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`;
    return `<tr onclick="openStockChart('${esc(r.code)}','${esc(r.name || "")}')"
        title="点击查看 ${esc(r.name || "")} K线">
      <td class="mono">${esc(r.code)}</td><td>${esc(r.name || r.code)}</td>
      <td class="mono">${fmt(r.price, 2)}</td>
      <td class="mono ${cls}">${pctTxt}</td>
      <td class="mono">${r.mktcap == null ? "—" : fmt(r.mktcap, 0)}</td>
    </tr>`;
  }).join("");
}


// ---- 指数背离常驻提醒（2026-09-28）----
// ⚠️ 观察提示，非交易信号：每条固定带证据分级 + 免责说明（口径见 analysis/index_divergence.py）。
// 常驻不自动消失（区别于 pushAlert 的 10s 淡出）；只有**新事件**才闪烁+响铃。
let _divSeenKeys = null;   // 首次装载不闪（避免整页刷新把所有事件都闪一遍）
// `pre`（2026-10-28）：poll_live_bundle 已经把结果带回来时直接用它，省一次桥往返。
async function refreshIndexDivergence(pre) {
  const banner = document.getElementById("divergenceBanner");
  if (!banner) return;
  let res = pre || null;
  if (!res) {
    try {
      res = await apiCall("load_index_divergence");
    } catch (e) {
      return;
    }
  }
  const alerts = (res && res.alerts) || [];
  const watching = (res && res.watching) || [];
  state.indexDivergences = alerts;      // 角标只用提醒集（= 新事件）
  if (!alerts.length && !watching.length) {
    banner.style.display = "none";
    banner.innerHTML = "";
    banner._paSig = "";
    return;
  }
  const hasNew = _divSeenKeys !== null && alerts.some(a => !_divSeenKeys.has(a.key));
  const item = (a, muted) => `<span class="div-item ${a.type === "顶" ? "div-top" : "div-bottom"}${muted ? " div-muted" : ""}"
      title="${esc(a.time + "｜已过 " + a.bars_ago + " 根 bar｜证据 " + a.tier + " " + a.evidence + "｜" + a.disclaimer)}">
      ${muted ? "观察中 " : ""}${esc(a.index)}·${esc(a.freq)}·${esc(a.type)} <em>${esc(a.tier)}</em>
    </span>`;
  const _html = `
    <div class="div-strip ${hasNew ? "div-flash" : ""}">
      <span class="div-strip-title">📉 指数背离 <span class="cell-dim">观察项 · 非交易信号</span></span>
      ${alerts.map(a => item(a, false)).join("")}
      ${watching.map(a => item(a, true)).join("")}
      <span class="cell-dim" style="font-size:10px">背离需 3 根 bar 确认（30min 线即峰值后 1.5 小时）；「观察中」为宽窗口内的旧事件，不推送</span>
    </div>`;
  // 内容没变就别重写 DOM（原来每 10s 一次 innerHTML，会触发重排 + ResizeObserver）
  if (banner._paSig !== _html) {
    banner.style.display = "block";
    banner.innerHTML = _html;
    banner._paSig = _html;
  }
  _divSeenKeys = new Set(alerts.map(a => a.key));
  if (hasNew) { try { playAlert("SELL_HIGH"); } catch (e) {} }
}

// 指数板刷新入口：先取背离（供角标），再渲染板
async function refreshIndexBoard(pre) {
  try { await refreshIndexDivergence(pre && pre.divergence); } catch (e) {}
  try { await loadIndices(pre ? { d: pre.indices, turn: pre.turnover } : undefined); } catch (e) {}
}

// 重新生成选中日期结果（拉行情+评分）
async function regenerateHunter() {
  const sel = document.getElementById("hunterDate");
  const date = sel.value;
  if (!date) { statusEl("请先选择日期", "err"); return; }
  const btn = document.getElementById("hunterRegenBtn");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ 重新生成中..."; }
  // 走后台线程 + 进度条（复用 loadHunterHistory），避免同步阻塞桥线程；
  // 拉取已加硬限时兜底（后端 420s 预算），卡死也能带结果/报错返回
  await loadHunterHistory(date);
  // 2026-10-10: 突破/站上5日线扫描不再随「重新生成」自动触发（owner 需求6），由其卡片按钮各自发起。
  if (btn) { btn.disabled = false; btn.textContent = "🔄 重新生成"; }
}

async function loadHunterHistory(date) {
  // 支持扫描任意日期：后台运行 + 进度条（热快照日期也走全量，带建仓符合度）
  const el = document.getElementById("hunterBody");
  const btn = document.getElementById("hunterRunBtn");
  el.innerHTML = '<div class="empty">加载历史数据...</div>';
  try {
    await apiCall("run_hunter", date);
    let p = await apiCall("hunter_progress");
    renderHunterProgress(el, p);
    let guard = 0;
    while ((p.running || !p.ready) && guard < 600) {
      await sleep(1000);
      p = await apiCall("hunter_progress");
      renderHunterProgress(el, p);
      guard++;
    }
    let h = await apiCall("load_hunter", date);
    // 后端已改为「起后台跑 + 返回 running」；若仍 running 就接着等（不显示"无数据"）
    let hg = 0;
    while (h && h.running && hg < 600) {
      await sleep(1000);
      const p2 = await apiCall("hunter_progress");
      renderHunterProgress(el, p2);
      if (!p2.running) h = await apiCall("load_hunter", date);
      hg++;
    }
    if (h.available) {
      // ⚠️ 必须**在 renderHunter 之前**钉住日期：renderHunter 里"恢复已展开板块"那段会调用
      //    `loadSectorTags()`（取技术标签），它按 `_panelDate()` 决定算哪天的。放在渲染之后的话
      //    标签仍按旧日期算，随后 setter 又把缓存清掉 ⇒ 界面上永远停在"今天"的标签
      //    （owner 2026-10-23 实报：跑 4月8日，技术标签还是今天的）。
      _setHunterPanelDate(date);
      renderHunter(h, true);
      hunterLoaded = true;
      statusEl(`已加载 ${date} 选股猎手数据`, "ok");
      // 2026-10-13：猎手跑完会重写 daily_summary.json ⇒ 立即强刷风向标，
      // 让其板块排名与猎手对齐（后端骨架缓存键已含该文件 mtime，会即刻重算）。
      // 2026-10-18：**把 date 一起传过去** —— 历史日「重新生成」时风向标必须跟到同一天，
      // 否则它按全局日期挑"≤ 今天的最新一天"，两边名次对不上。
      loadMarketBeacon(true, date);
      // 2026-10-23：两块板块图也跟着这次跑的日期（已在上面 renderHunter 之前钉好）
      refreshSectorStarsIfVisible();   // 同上：重新生成也重写了 daily_summary.json
      loadSectorMaBreadth();
    } else {
      el.innerHTML = `<div class="empty">${esc(h.error || '无数据')}</div>`;
    }
  } catch (e) {
    el.innerHTML = `<div class="empty">加载失败: ${esc(e.message)}</div>`;
  }
}
async function showSectorHistory(sector) {
  const overlay = document.createElement("div");
  overlay.className = "modal-mask";
  overlay.innerHTML = `<div class="modal" style="width:520px;max-height:80vh">
    <div class="modal-title"><span>${esc(sector)} · 板块历史</span>
      <button class="mini-btn" onclick="this.closest('.modal-mask').remove()">×</button></div>
    <div class="modal-body" style="font-size:12px">加载中...</div>
  </div>`;
  document.body.appendChild(overlay);
  const body = overlay.querySelector(".modal-body");
  try {
    const sh = await apiCall("sector_history", sector);
    const pts = sh.points || [];
    body.innerHTML = pts.length
      ? `<table class="h-table"><thead><tr><th>日期</th><th class="num">热度</th><th class="num">均分</th><th class="num">涨停</th><th class="num">股票数</th></tr></thead>
         <tbody>${pts.map(p => `<tr>
           <td class="mono">${esc(p.date)}</td>
           <td class="num ${p.heat >= 60 ? 'up' : p.heat >= 40 ? 'warn' : 'cell-dim'}">${fmt(p.heat, 1)}</td>
           <td class="num">${fmt(p.avg, 2)}</td>
           <td class="num">${p.limit_up || 0}</td>
           <td class="num">${p.count || 0}</td>
         </tr>`).join("")}</tbody></table>`
      : '<div class="empty">该板块无历史数据</div>';
  } catch (e) {
    body.innerHTML = `<div class="empty">加载失败: ${esc(e.message)}</div>`;
  }
}
// 扫描结论 → 人话（勿显示英文枚举给用户）
const PB_VERDICT_TXT = {
  signal: "报买(signal)",
  approaching: "接近买点",
  watch_signal: "观察信号",
  weak: "监控中（未达买点）",
  insufficient_data: "分钟数据不足（未开盘或数据未就绪）",
};
function localToday() {
  const d = new Date(), p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
async function addNewWatchlist() {
  const codeEl = document.getElementById("pbSearchCode");
  const nameEl = document.getElementById("pbSearchName");
  const btn = document.getElementById("pbAddBtn");
  const code = codeEl.value.trim();
  const name = nameEl.value.trim();
  if (!code) { statusEl("请输入股票代码", "err"); codeEl.focus(); return; }
  if (!/^\d{6}$/.test(code)) {
    statusEl("代码格式应为6位数字", "err");
    showResultModal("添加失败",
      `<div>代码 <b class="mono">${esc(code)}</b> 格式不对：应为 6 位数字。</div>`, true);
    codeEl.focus();
    return;
  }
  // 立即反馈：按钮置灰 + 文案变化，同时防重复点击
  const prevTxt = btn.textContent;
  btn.disabled = true;
  btn.textContent = "添加中...";
  try {
    // 名称空则自动取（带进度提示 + 2.5s 超时兜底，避免网络卡住时界面毫无反应）
    let finalName = name;
    if (!finalName) {
      statusEl(`正在获取 ${code} 名称...`, "ok");
      try {
        const r = await Promise.race([
          apiCall("search_stock", code),
          new Promise((_, rej) => setTimeout(() => rej(new Error("timeout")), 2500))
        ]);
        const hit = (r.results || []).find(x => x.code === code);
        if (hit) finalName = hit.name;
      } catch (e) { /* 名称获取失败/超时则用代码兜底 */ }
    }

    // 一次调用完成「写股池 + 立即单股扫描」，并回传成败明细
    let r;
    try {
      r = await apiCall("add_and_scan", code, finalName || code);
    } catch (e) {
      r = { ok: false, error: e.message };
    }

    if (!r || !r.ok) {
      const why = (r && r.error) || "未知原因";
      statusEl(`加入失败: ${why}`, "err");
      showResultModal("添加失败",
        `<div>股票 <b class="mono">${esc(code)}</b> ${esc(finalName || "")} 未能加入建仓股池。</div>
         <div class="down" style="margin-top:8px">原因：${esc(why)}</div>`, true);
      return;   // 失败不清空输入框，便于改正后重试
    }

    // 成功 → 清空输入框并聚焦回代码框（此前 addToWatchlist 无返回值，这段判断从不成立）
    codeEl.value = "";
    nameEl.value = "";
    codeEl.focus();
    const nm = (r.name && r.name !== code) ? ` ${r.name}` : "";
    statusEl(`${code}${nm} 已加入建仓股池并扫描`, "ok");
    if (state.date) apiCall("refresh_pb", state.date).then(pb => renderPB(pb || {})).catch(() => {});

    const sc = r.scan || {};
    if (r.scan_error) {
      // 加进股池了但没扫成功 → 该股不会出现在下表，必须讲清楚
      showResultModal("已加入股池，但扫描失败",
        `<div><b class="mono">${esc(code)}</b>${esc(nm)} 已写入建仓股池。</div>
         <div class="warn" style="margin-top:8px">但立即扫描失败：${esc(r.scan_error)}</div>
         <div class="cell-dim" style="margin-top:8px">该股需点「🔄 盘后重跑」后才会出现在下表。</div>`, true);
    } else if (r.visible_in_manual === false) {
      // 2026-11-17：后端如实回传"这行不会被显示"⇒ 必须弹窗讲清楚，别再只 toast 成功
      showResultModal("已加入股池，但建仓表不显示",
        `<div><b class="mono">${esc(code)}</b>${esc(nm)} 已写入建仓股池并完成扫描。</div>
         <div class="warn" style="margin-top:8px">${esc(r.hidden_reason || "按当前规则该行不会出现在建仓信号扫描里")}</div>`, true);
    } else {
      let msg = `✓ ${code}${nm} 已加入并扫描 · ${PB_VERDICT_TXT[sc.verdict] || sc.verdict || "—"}`
        + `（${sc.composite_score != null ? sc.composite_score : "—"}分）`;
      const why = sc.block_reason || sc.reason;
      if (why) msg += `\n${sc.block_reason ? "卡点" : "说明"}：${why}`;
      if (r.held_qty) msg += `\n已持仓 ${r.held_qty} 股 ⇒ 行上标「持仓」徽章（按 11-17 规则放行显示）`;
      if (r.scan_date && state.date && state.date !== localToday()) {
        msg += `\n已按今日(${r.scan_date})扫描；当前在看 ${state.date}，切回今日可见该行`;
      }
      toast(msg, "ok");
    }
  } finally {
    btn.disabled = false;
    btn.textContent = prevTxt;
  }
}
// 列表行内「+股池」按钮：只加不扫（避免在列表里误触发大量网络请求），返回是否成功
async function addToWatchlist(code, name, btn) {
  try {
    const r = await apiCall("add_to_watchlist", code, name);
    if (r && r.ok) {
      if (btn) { btn.textContent = "✓已加"; btn.style.color = "#3fb950"; btn.style.borderColor = "#3fb950"; }
      statusEl(`${code} ${name} 已加入建仓股池`, "ok");
      toast(`✓ ${code} ${name} 已加入建仓股池\n需扫描后才会出现在下表（或在该股行点「🔄」）`, "ok");
      // 自动刷新建仓扫描表
      if (state.date) apiCall("refresh_pb", state.date).then(pb => renderPB(pb || {})).catch(() => {});
      return true;
    }
    const why = (r && r.error) || "未知原因";
    statusEl(`加入失败: ${why}`, "err");
    showResultModal("加入股池失败",
      `<div>股票 <b class="mono">${esc(code)}</b> ${esc(name)} 未能加入建仓股池。</div>
       <div class="down" style="margin-top:8px">原因：${esc(why)}</div>`, true);
    return false;
  } catch (e) {
    statusEl(`加入失败: ${e.message}`, "err");
    showResultModal("加入股池失败",
      `<div>股票 <b class="mono">${esc(code)}</b> 未能加入建仓股池。</div>
       <div class="down" style="margin-top:8px">原因：${esc(e.message)}</div>`, true);
    return false;
  }
}
async function confirmPosition(code, rowEl) {
  try {
    const inp = prompt(`确认建仓 ${code}：输入确认价（回车用建议价）`);
    const price = (inp !== null && inp.trim() !== "") ? parseFloat(inp) : null;
    const r = await apiCall("confirm_position", code, price, null);
    if (r && r.ok) {
      statusEl(`${code} 已确认建仓 @${r.entry.confirm_price}×${r.entry.confirm_qty}（signal_history 已回写）`, "ok");
      if (rowEl) rowEl.style.opacity = "0.5";
      if (state.date) apiCall("refresh_pb", state.date).then(pb => renderPB(pb || {})).catch(() => {});
    } else {
      statusEl(`确认失败: ${r ? r.error : '未知'}`, "err");
    }
  } catch (e) {
    statusEl(`确认失败: ${e.message}`, "err");
  }
}

async function removeFromWatchlist(code, rowEl) {
  try {
    const r = await apiCall("remove_from_watchlist", code);
    if (r && r.ok) {
      if (rowEl) rowEl.remove();
      statusEl(`${esc(code)} 已从建仓股池移除`, "ok");
      if (state.date) apiCall("refresh_pb", state.date).then(pb => renderPB(pb || {})).catch(() => {});
    } else {
      statusEl(`移除失败: ${r ? r.error : '未知'}`, "err");
    }
  } catch (e) {
    statusEl(`移除失败: ${e.message}`, "err");
  }
}
let hunterRunning = false;
// 选股猎手运行进度条（轮询 hunter_progress）
function renderHunterProgress(el, p) {
  const total = p.total || 0;
  const pct = total ? Math.min(100, Math.round(p.done / total * 100)) : 0;
  const phase = p.phase || "准备中";
  const pctTxt = total ? `${p.done}/${total} 只 (${pct}%)` : "进行中...";
  // total=0（如缓存命中/阶段间）显示不确定进度条 + 阶段名，避免卡"准备中"
  const barInner = total
    ? `<div style="height:100%;width:${pct}%;background:#3a8f6a;border-radius:4px;transition:width .5s"></div>`
    : `<div style="height:100%;width:40%;background:#3a8f6a;border-radius:4px;animation:hunterInd 1.2s infinite linear"></div>`;
  el.innerHTML = `
    <div style="padding:14px;max-width:520px;margin:0 auto">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <span>⏳ 选股猎手运行中：<b>${esc(phase)}</b></span>
        <span class="mono cell-dim" style="font-size:11px">${pctTxt}</span>
      </div>
      <div style="height:8px;background:var(--bg2,#2a2a3a);border-radius:4px;overflow:hidden">
        ${barInner}
      </div>
      <div class="cell-dim" style="font-size:10px;margin-top:6px">${esc(p.msg || "")}${p.running ? "（首次运行需拉取全量日线约2分钟，之后同日期秒级）" : ""}</div>
    </div>`;
}
// 不确定进度条动画（total=0 阶段）
const _hunterStyle = document.createElement("style");
_hunterStyle.textContent = "@keyframes hunterInd{0%{transform:translateX(-100%)}100%{transform:translateX(300%)}}";
document.head.appendChild(_hunterStyle);
async function loadHunter(force) {
  if (!force && hunterLoaded) return;
  if (hunterRunning) return;
  const el = document.getElementById("hunterBody");
  const btn = document.getElementById("hunterRunBtn");
  hunterRunning = true;
  if (btn) { btn.disabled = true; btn.textContent = "⏳ 运行中..."; }
  const date = state.date || todayStr();
  try {
    await apiCall("run_hunter", date);   // 后台启动，立即返回
    // 轮询进度直至完成
    let p = await apiCall("hunter_progress");
    renderHunterProgress(el, p);
    let guard = 0;
    while ((p.running || !p.ready) && guard < 600) {  // 最多等 10 分钟
      await sleep(1000);
      p = await apiCall("hunter_progress");
      renderHunterProgress(el, p);
      guard++;
    }
    let h = await apiCall("load_hunter", date);
    let hg = 0;
    while (h && h.running && hg < 600) {   // 后端「起后台跑+返回 running」→ 这里接着等
      await sleep(1000);
      const p2 = await apiCall("hunter_progress");
      renderHunterProgress(el, p2);
      if (!p2.running) h = await apiCall("load_hunter", date);
      hg++;
    }
    if (h && h.available === false && h.running) {
      el.innerHTML = '<div class="empty">扫描超时，请稍后重试</div>';
    } else {
      renderHunter(h);
      hunterLoaded = true;
      // 猎手跑完会重写 daily_summary.json ⇒ 风向标骨架缓存按 mtime 已失效。
      // 这里主动拉一次并**钉到同一天**，别让用户等最多 60s 的前端 TTL（否则看起来"排名没对齐"）。
      try { loadMarketBeacon(true, date); } catch (e) { /* 静默 */ }
      // 2026-10-20：星轨图的数据源**也是** daily_summary.json，不重拉就停在跑之前的旧轨迹
      // （2026-10-20 owner 报「跑完猎手星轨图没更新」——它原来只在切 tab / 改日期时刷新）。
      // 隐藏时画会拿到 0 尺寸 ⇒ 只在猎手页画；其它页切回来时 switchTab 会再拉一次。
      refreshSectorStarsIfVisible();
    }
    // 2026-10-10: 突破箱体 / 站上5日线 扫描不再自动触发，一律由各自卡片按钮发起（owner 需求6）
  } catch (e) {
    el.innerHTML = `<div class="empty">加载失败: ${esc(e.message)}</div>`;
  }
  hunterRunning = false;
  if (btn) { btn.disabled = false; btn.textContent = "🔄 刷新数据"; }
}

// ---- 突破箱体股票（单独拎出）----
let breakoutLoaded = false;
let breakoutLoadedDate = null;
function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
async function loadBreakoutStocks(force, date) {
  const body = document.getElementById("hunterBreakoutBody");
  if (!body) return;
  const _di = document.getElementById("hunterBreakoutDate");
  const _date = date || (_di && _di.value) || todayStr();
  if (!force && breakoutLoaded && breakoutLoadedDate === _date) return;
  const btn = document.getElementById("hunterBreakoutBtn");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ 扫描中..."; }
  body.innerHTML = '<div class="empty">⏳ 准备扫描...</div>';
  try {
    const st = await apiCall("start_breakout_scan", !!force, _date);
    if (st.status === "done") {
      renderBreakout(st);
      if (!st.fetch_failed) { breakoutLoaded = true; breakoutLoadedDate = _date; }  // 取数失败→不记已加载，允许自动重试
      if (btn) { btn.disabled = false; btn.textContent = "🔄 扫描该日"; }
      return;
    }
    if (st.status === "error") {
      body.innerHTML = `<div class="empty">扫描失败: ${esc(st.error || '未知')}</div>`;
      if (btn) { btn.disabled = false; btn.textContent = "🔄 扫描该日"; }
      return;
    }
    await pollBreakoutScan(body, btn, _date);   // running → 轮询进度
  } catch (e) {
    const cur = document.getElementById("hunterBreakoutBody");
    if (cur) cur.innerHTML = `<div class="empty">突破箱体扫描失败: ${esc(e.message)}</div>`;
    if (btn) { btn.disabled = false; btn.textContent = "🔄 扫描该日"; }
  }
}
async function pollBreakoutScan(body, btn, date) {
  const t0 = Date.now();
  // 全池 5000+ 只由后端 GM 批量拉取（900 只/批）。原先 5 分钟兜底会在扫完前放弃，
  // 而按钮是 force 重扫 ⇒ 用户一点就把已扫完的结果作废、永远看不到结果。
  // 实测全池约 1~2 分钟，故给足 20 分钟上限（仅防后端僵死），超时也**不谎报失败**。
  const MAX = 1200000;
  while (Date.now() - t0 < MAX) {
    await sleep(800);
    if (!document.body.contains(body)) return;   // 标签已切换
    let st;
    try { st = await apiCall("get_breakout_scan", date); } catch (e) { break; }
    if (st.status === "done") {
      renderBreakout(st);
      if (!st.fetch_failed) breakoutLoaded = true;   // 取数失败→不记已加载，允许自动重试
      if (btn) { btn.disabled = false; btn.textContent = "🔄 扫描该日"; }
      return;
    }
    if (st.status === "error") {
      body.innerHTML = `<div class="empty">扫描失败: ${esc(st.error || '未知')}</div>`;
      if (btn) { btn.disabled = false; btn.textContent = "🔄 扫描该日"; }
      return;
    }
    if (st.status === "running") {
      const pct = st.total ? Math.max(2, Math.round(st.done / st.total * 100)) : 0;
      const found = st.found || 0;
      const preview = (st.stocks || []).slice(0, 5).map(x => esc(x.name)).join('、');
      body.innerHTML = `
        <div class="bk-scan">
          <div class="bk-scan-row"><span>⏳ 突破箱体扫描中</span>
            <span class="cell-dim mono">${st.done}/${st.total} 只 · ${pct}%</span></div>
          <div class="h-bar-track" style="height:6px;margin-top:4px">
            <div class="h-bar-fill up" style="width:${pct}%"></div></div>
          <div class="bk-scan-row" style="margin-top:6px">
            <span class="cell-dim">已发现 <b class="up">${found}</b> 只</span>
            ${preview ? `<span class="cell-dim" style="margin-left:8px">${preview}${found > 5 ? '…' : ''}</span>` : ''}
          </div>
        </div>`;
    }
  }
  // 走到这里只可能是后端僵死（正常全池 1~2 分钟）。**不谎报"超时失败"**——
  // 说清仍在后台跑、并提示点按钮会重新扫描（不是"重试失败"）。
  const mins = Math.round((Date.now() - t0) / 60000);
  body.innerHTML = `<div class="empty">⏳ 扫描仍在后台运行（已 ${mins} 分钟）<br>
    <span class="cell-dim" style="font-size:11px">后端线程未结束；点「🔄 扫描该日」会作废本轮并重开</span></div>`;
  if (btn) { btn.disabled = false; btn.textContent = "🔄 扫描该日"; }
}
function renderBreakout(b) {
  const body = document.getElementById("hunterBreakoutBody");
  if (!body) return;
  const stocks = (b && b.stocks) || [];
  const restNd = (b && b.rest_no_data) || 0;   // 非北交所无日线（取数失败/未就绪）
  const bjNd = (b && b.bj_no_data) || 0;       // 北交所无日线（环境限制）
  const stale = (b && b.stale) || 0;           // 有历史但无当日 bar
  const meta = document.getElementById("hunterBreakoutMeta");
  const _parts = [];
  if (b && b.date) _parts.push('· ' + esc(b.date));
  _parts.push(`· 共 ${stocks.length} 只`);
  if (restNd) _parts.push(`· <span class="warn">⚠ ${restNd} 只取数失败</span>`);
  if (bjNd) _parts.push(`· ${bjNd} 只北交所无日线`);
  if (meta) meta.innerHTML = _parts.join(" ");
  // 整池不可用（取数失败/非交易日/行情未就绪）⇒ **绝不显示"暂无突破"**（那是假 0）
  if (b && b.fetch_failed) {
    const why = restNd > 0
      ? `非北交所 ${restNd} 只无日线 —— 掘金终端可能未连接/行情未就绪`
      : `全池 ${stale} 只无当日行情 —— 可能非交易日或当日行情未就绪`;
    body.innerHTML = `<div class="empty" style="color:var(--warn,#d29922)">
      ⚠ 本次扫描**取数失败，结果不可信**：${esc(why)}<br>
      <span class="cell-dim" style="font-size:11px">已跳过判定且未缓存；点「🔄 扫描该日」重试（节假日/盘前无当日行情属正常）。</span></div>`;
    return;
  }
  if (!stocks.length) {
    body.innerHTML = '<div class="empty">池内暂无「当日有效突破」的股票'
      + (bjNd ? `<div class="cell-dim" style="font-size:10px;margin-top:4px">${bjNd} 只北交所股在当前环境取不到日线，已跳过</div>` : "")
      + (restNd ? `<div class="cell-dim" style="font-size:10px;margin-top:2px;color:var(--warn,#d29922)">另有 ${restNd} 只非北交所取数失败，可能漏报</div>` : "")
      + "</div>";
    return;
  }
  _bkLastStocks = stocks;   // 批量「全部入选建仓扫描」用
  // 按行业分组（2026-09-29 owner：平铺不直观）。组按只数降序，组内按超出幅度降序。
  // 每组一个 <tbody> ⇒ 折叠只需切换该 tbody 的 class（表格允许多个 tbody）。
  const groups = {};
  stocks.forEach(s => {
    const k = s.industry || "未分类";
    (groups[k] = groups[k] || []).push(s);
  });
  const gkeys = Object.keys(groups).sort(
    (a, b) => groups[b].length - groups[a].length || a.localeCompare(b, "zh"));

  const bodyHtml = gkeys.map(k => {
    const arr = groups[k].slice().sort(
      (x, y) => (y.pct_above || 0) - (x.pct_above || 0));
    return `<tbody class="bk-group">
    <tr class="bk-group-head" onclick="toggleBkGroup(this)" title="点击收起/展开">
      <td colspan="9"><span class="bk-arrow">▼</span> <b>${esc(k)}</b>
        <span class="cell-dim">· ${arr.length} 只</span></td>
    </tr>
    ${arr.map(s => `<tr class="bk-member h-expand-row" ondblclick="openStockChart('${esc(s.code)}','${esc(s.name)}')">
      <td class="mono cell-dim" title="双击看技术分析">${esc(s.code)}</td>
      <td title="双击看技术分析">${esc(s.name)} <button class="mini-btn" style="font-size:10px;padding:0 5px"
        onclick="event.stopPropagation();addToWatchlist('${esc(s.code)}','${esc(s.name)}',this)" title="加入建仓股池 → 出现在「建仓信号扫描」表">＋建仓扫描</button></td>
      <td class="num">${s.box_top != null ? fmt(s.box_top, 2) : '—'}</td>
      <td class="num" style="${s.cons_bars != null && s.cons_bars >= 30 ? 'color:#f0b90b;font-weight:600' : ''}"
          title="近 60 个交易日里在箱体内 ${s.cons_bars != null ? s.cons_bars + ' 天' : '—'}（≥20 才报，≥30 高亮）；连续在箱内 ${s.cons_run != null ? s.cons_run : '—'} 天；箱体跨度 ${s.box_days != null ? s.box_days : '—'} 自然日（≥60 才报）；宽度 ${s.box_width != null ? s.box_width : '—'}%；边界触及 ${s.box_touches != null ? s.box_touches : '—'} 次；箱体质量 ${s.box_quality != null ? s.box_quality : '—'}/10。长时间震荡后的突破才算数（owner 2026-11-28）">${
            s.cons_bars != null ? `${s.cons_bars}日` : '—'}</td>
      <td class="num cell-dim">${s.prev_close != null ? fmt(s.prev_close, 2) : '—'}</td>
      <td class="num">${s.price != null ? fmt(s.price, 2) : '—'}</td>
      <td class="num up" title="超出箱体上沿的幅度${s.day_chg != null ? `；当日涨幅 ${s.day_chg}%` : ""}${s.vol_ratio != null ? `；量比 ${s.vol_ratio}（缩量=当日量/20日均量<1）` : ""}${s.quality != null ? `；质量分 ${s.quality}` : ""}">+${s.pct_above != null ? fmt(s.pct_above, 2) : '—'}%</td>
      <td>${(s.tags || []).map(t => tagBadge(t)).join(" ")}${s.vol_ratio != null ? (s.vol_ratio < 1
        ? `<span class="tag" style="margin-left:4px;background:rgba(63,185,80,.15);color:#3fb950" title="缩量突破：T+5 超额 +0.05%，是分档里唯一不亏的一组">缩量 ${s.vol_ratio}x</span>`
        : (s.vol_ratio >= 2.5 ? `<span class="tag" style="margin-left:4px;background:rgba(248,81,73,.15);color:#f85149" title="放量突破：T+5 超额 −0.47%，研究里是反指">放量 ${s.vol_ratio}x</span>`
          : `<span class="tag cell-dim" style="margin-left:4px" title="量比 ${s.vol_ratio}">量比 ${s.vol_ratio}</span>`)) : ""}</td>
      <td class="bk-concepts-cell">${conceptsCell(s)}</td>
    </tr>`).join("")}
  </tbody>`;
  }).join("");

  body.innerHTML = `<table class="h-table"><thead><tr>
    <th>代码</th><th>名称</th><th class="num">箱体上沿</th><th class="num">震荡</th><th class="num">昨收</th>
    <th class="num">现价</th><th class="num">超出</th><th>标签</th><th>概念</th>
  </tr></thead>${bodyHtml}</table>
  <div class="cell-dim" style="font-size:10px;margin-top:3px">共 ${gkeys.length} 个行业 · 组按只数降序 · 组内按质量分排序（缩量>放量、小幅>大幅、<b>横盘≥30日优先</b>）· <b>箱体跨度 &lt;60 天或近60日磨盘 &lt;20 天的突破已剔除</b> · 双击看技术分析</div>
  <div class="cell-dim" style="font-size:10px;margin-top:2px">概念为离线口径（概念板块 + 东财板块概念段），仅覆盖约一半股票；无概念的显示「—」，双击看技术分析可点「📋 公司资料」拉东财全量板块</div>
  ${bjNd ? `<div class="cell-dim" style="font-size:10px;margin-top:2px">另有 ${bjNd} 只北交所股无日线、未参与判定（当前环境取不到）</div>` : ""}
  ${restNd ? `<div class="cell-dim" style="font-size:10px;margin-top:2px;color:var(--warn,#d29922)">⚠ 另有 ${restNd} 只非北交所取数失败、未参与判定，结果可能漏报</div>` : ""}`;
}
let _bkLastStocks = [];
async function addAllBreakoutToPool(btn) {
  const list = _bkLastStocks || [];
  if (!list.length) { toast("当前没有突破结果可加入", "warn"); return; }
  if (btn) { btn.disabled = true; btn.textContent = `⏳ 加入中 0/${list.length}`; }
  let ok = 0, fail = 0;
  for (let i = 0; i < list.length; i++) {
    try {
      const r = await apiCall("add_to_watchlist", list[i].code, list[i].name || "");
      if (r && r.ok) ok++; else fail++;
    } catch (e) { fail++; }
    if (btn) btn.textContent = `⏳ 加入中 ${i + 1}/${list.length}`;
  }
  if (btn) { btn.disabled = false; btn.textContent = "➕ 全部入选建仓扫描"; }
  toast(`已加入建仓股池 ${ok} 只${fail ? `，失败 ${fail} 只` : ""}；建仓信号扫描已刷新`, ok ? "ok" : "warn");
  try { if (state.date) { const pb = await apiCall("refresh_pb", state.date); renderPB(pb || {}); } } catch (e) { }
}

function toggleBkGroup(headEl) {
  const tb = headEl.closest("tbody");
  if (!tb) return;
  const collapsed = tb.classList.toggle("bk-collapsed");
  const arrow = headEl.querySelector(".bk-arrow");
  if (arrow) arrow.textContent = collapsed ? "▸" : "▼";
}
// 概念列（2026-09-30）。离线口径（概念板块 + 东财板块概念段）只盖约一半股票 ⇒
// 没数据时显示「—」而不是空白，避免看起来像渲染失败；全量概念在 title 里，
// 想要东财全量可用双击弹窗的「📋 公司资料」。
function conceptsCell(s) {
  const cs = (s && s.concepts) || [];
  if (!cs.length) {
    return '<span class="cell-dim" title="离线无该股概念数据（该口径约覆盖一半股票）">—</span>';
  }
  // 2026-10-19：逐概念 chip——有注释的概念（后端 concept_descs，医药板块二级概念起）
  // 悬停显示「概念：解释」并加点状下划线；无注释的保持原样，整格 title 仍是全量串兜底。
  const descs = (s && s.concept_descs) || {};
  const rsn = (s && s.concept_reasons) || {};
  const full = cs.join(" · ");
  const inner = cs.map(c => {
    // 2026-10-24：概念解释 + 该股为什么算这个概念的简要理由（数据要素板块起）
    const tip = [descs[c] ? `${c}：${descs[c]}` : c, rsn[c] ? `本股：${rsn[c]}` : ""]
      .filter(Boolean).join(String.fromCharCode(10));
    return (descs[c] || rsn[c])
      ? `<span title="${esc(tip)}" style="cursor:help;border-bottom:1px dotted">${esc(c)}</span>`
      : `<span>${esc(c)}</span>`;
  }).join('<span class="cell-dim"> · </span>');
  return `<span class="bk-concepts" title="${esc(full)}">${inner}</span>`;
}
/* 概念 D1~D11 打分规则（2026-10-17 显示到面板上）。
   真源 = `stock_hunter/modules/reporter.py` 的「0-说明」表 + `stock_hunter/config.json`
   的 `scoring.dimensions`（D3/D10 未启用，故不出现在这里）。改口径时**两处一起改**。 */
const DIM_RULES = [
  ["D1", "强势形态且新高", "8", "最高价创近150日新高"],
  ["D2", "强势形态", "6", "近5日涨幅>20% 且 最高价是近20日最高"],
  ["D4", "首板资金池", "3", "当日首板涨停（前日非涨停）"],
  ["D5", "潜在突破10日", "2", "最高价>近10日最高"],
  ["D6", "潜在突破5日", "1", "最高价>近5日最高 且 当日非涨停（满足D5则不计）"],
  ["D7", "持续性", "5", "二板及以上（连板天数≥2）"],
  ["D8", "情绪分数", "6", "当日一字板涨停"],
  ["D9", "活跃程度", "3", "近10日有涨停板"],
  ["D11", "刚站上5日线", "2", "昨收<昨MA5 且 今收>今MA5（状态跃迁，不是「是否站上」）"],
  ["D12", "趋势性", "8", "当日收盘站上 20 日均线（中期趋势向上；池内约 19% 命中，owner 2026-10-17 新增，权重最高档）"],
  ["大额", "大成交额", "3", "当日成交额≥50亿"],
];
const DIM_NAME = {};
DIM_RULES.forEach(r => { DIM_NAME[r[0]] = r[1]; });

/* 突破箱体卡片（2026-10-22 从 renderHunter 里抽出来）：**猎手数据没跑出来时也要显示**。
   owner 反馈"没发现突破箱体"——原来它只在这张表有数据时才渲染，而刚打开页面/当日还没跑
   「运行今日数据」时整块都不出现，看上去就像功能没了。它是**独立按钮触发**的扫描，不该被
   主表的空状态连坐。 */
/* 2026-12-17 owner：「选股猎手中的箱体震荡个股 换成扫描月线MACD翻红」。
   后端 `load_monthly_macd_red(date)`：全池读本地日线缓存 → 自然月收盘（含当月未走完）→
   EMA12/26/9；月线 hist = DIF − DEA > 0 即红柱命中；翻红月数 0 = 本月刚翻红。按日缓存。 */
const MONTHLY_MACD_RED_TTL_MS = 300000;
let _mmrCache = { day: null, ts: 0, inflight: false, data: null };
let _mmrOnlyFlip = true;   // 2026-12-17 owner：「扫描出来的太多了 真正有价值的是刚刚月线变红」⇒ 默认只看本月刚翻红；点按钮可看全部红柱
const MMR_COLLAPSE_LS_KEY = "monthlyMacdRedCardCollapsed";
let _mmrCardCollapsed = true;
try {
  const _v = localStorage.getItem(MMR_COLLAPSE_LS_KEY);
  if (_v !== null) _mmrCardCollapsed = _v === "1";
} catch (e) { /* 隐私模式：按默认闭合 */ }
function _mmrApplyCollapsed() {
  const wrap = document.getElementById("hunterMmRedWrap");
  const btn = document.getElementById("hunterMmRedToggle");
  if (wrap) wrap.style.display = _mmrCardCollapsed ? "none" : "";
  if (btn) btn.textContent = _mmrCardCollapsed ? "▸" : "▾";
}
function toggleMonthlyMmRedCard() {
  _mmrCardCollapsed = !_mmrCardCollapsed;
  try { localStorage.setItem(MMR_COLLAPSE_LS_KEY, _mmrCardCollapsed ? "1" : "0"); } catch (e) { /* 忽略 */ }
  _mmrApplyCollapsed();
}
function toggleMonthlyMmOnlyFlip() {
  _mmrOnlyFlip = !_mmrOnlyFlip;
  const b = document.getElementById("hunterMmRedFlipBtn");
  if (b) b.classList.toggle("primary", _mmrOnlyFlip);
  if (_mmrCache.data) renderMonthlyMacdRedStocks(_mmrCache.data);
}
function _mmrMoonHtml(flipBarsAgo) {
  const band = focusMonthlyBand(flipBarsAgo);
  const has = !(flipBarsAgo === null || flipBarsAgo === undefined);
  const tip = has ? `月线 MACD 红柱，${flipBarsAgo} 月前翻红` : "月线 MACD 红柱（翻红时间未知）";
  return `<span class="focus-moon-badge" style="background:${band.c};margin-left:0;margin-right:3px"`
    + ` title="${esc(tip)}">🌙${has && band.n ? `<span class="focus-ago">${band.n}</span>` : ""}</span>`;
}
function hunterMonthlyMacdCard(dateStr) {
  return `
    <div class="card" style="margin-bottom:10px;padding:10px 14px">
      <div class="card-title"><button class="mini-btn" id="hunterMmRedToggle" style="margin-right:6px"
          onclick="toggleMonthlyMmRedCard()" title="展开/收起月线MACD翻红个股（默认闭合）">▸</button>🌙 月线MACD翻红（月线 MACD 柱 = DIF − DEA &gt; 0｜EMA12/26/9｜自然月收盘含当月未走完｜按翻红月数升序）
        <input type="date" id="hunterMmRedDate" value="${esc(dateStr || todayStr())}"
          style="margin-left:8px;background:transparent;color:inherit;border:1px solid var(--border-soft);border-radius:4px;padding:1px 4px;font-size:12px"
          title="选任意交易日查看当日月线 MACD 红柱个股（按日缓存）">
        <button class="mini-btn" id="hunterMmRedBtn" style="margin-left:8px"
          onclick="loadMonthlyMacdRedStocks(true, document.getElementById('hunterMmRedDate').value)">🔄 扫描该日</button>
        <button class="mini-btn primary" id="hunterMmRedFlipBtn" style="margin-left:4px"
          onclick="toggleMonthlyMmOnlyFlip()" title="默认只看本月刚翻红（flip_bars_ago = 0）；点击取消筛选，显示全部月线红柱">🅰 只看本月刚翻红</button>
        <span class="cell-dim" id="hunterMmRedMeta" style="font-size:11px"></span>
      </div>
      <div id="hunterMmRedWrap">
      <div class="cell-dim" style="font-size:11px;line-height:1.8;margin:2px 0 6px">
        <b style="color:#0e7490">月线红柱</b> = 月线 MACD(12,26,9) 柱 = DIF − DEA &gt; 0；月线用<b>自然月收盘</b>（当月未走完用最新收盘作为当月临时收盘）。
        <b>翻红月数</b> = 最近一次由绿转红距今几个月（<b style="color:#0891b2">0 = 本月刚翻红</b>，越深越久）；EMA 预热不足 35 个月自动跳过；双击看技术分析，形态筛选，不是买卖信号。
      </div>
      <div id="hunterMmRedBody"><div class="empty">月线MACD翻红个股扫描中…（默认只展示本月刚翻红；后台全池扫描，约 10~30 秒；之后按日缓存秒回）</div></div>
      </div>
    </div>`;
}

function renderMonthlyMacdRedStocks(d) {
  const body = document.getElementById("hunterMmRedBody");
  const meta = document.getElementById("hunterMmRedMeta");
  if (!body) return;
  const _all = (d && d.stocks) || [];
  const _flipN = _all.filter(x => x.flip_bars_ago === 0).length;
  const rows = _mmrOnlyFlip ? _all.filter(x => x.flip_bars_ago === 0) : _all;
  const fb = document.getElementById("hunterMmRedFlipBtn");
  if (fb) {
    fb.textContent = `🅰 只看本月刚翻红 (${_flipN})`;
    fb.classList.toggle("primary", _mmrOnlyFlip);
  }
  if (meta) {
    meta.textContent = `计算 ${(d && d.computed_at) || "—"} · 扫描 ${(d && d.scanned) || "—"} 只 · `
      + `命中 ${_all.length} 只（本月刚翻红 ${_flipN}）`
      + (_mmrOnlyFlip ? ` · 当前只看本月翻红 ${rows.length} 只` : "")
      + ` · ${(d && d.date) || ""}`;
  }
  if (!rows.length) {
    body.innerHTML = _all.length
      ? '<div class="empty">当日没有本月刚翻红的个股（点「🅰 只看本月刚翻红」取消筛选，可看全部 ' + _all.length + ' 只月线红柱）</div>'
      : '<div class="empty">当日没有月线 MACD 红柱的个股</div>';
    return;
  }
  body.innerHTML = `<table class="h-table"><thead><tr>
      <th>代码</th><th>名称</th><th>板块</th>
      <th class="num">现价</th><th class="num">涨跌</th>
      <th class="num" title="月线 MACD 柱 = DIF − DEA（当月未走完用最新收盘）">月柱</th>
      <th class="num" title="月线 DIF = EMA12 − EMA26">月DIF</th>
      <th class="num" title="月线 DEA = EMA9(DIF)">月DEA</th>
      <th class="num" title="最近一次由绿转红距今几个月；0 = 本月刚翻红">翻红距今</th>
      <th>操作</th>
    </tr></thead><tbody>` + rows.map(x => `<tr class="h-expand-row" ondblclick="openStockChart('${esc(x.code)}','${esc(x.name)}')">
      <td class="mono cell-dim">${esc(x.code)}</td>
      <td>${_mmrMoonHtml(x.flip_bars_ago)}${esc(x.name)}</td>
      <td class="cell-dim">${esc(x.board || "—")}</td>
      <td class="num">${fmt(x.price, 2)}</td>
      <td class="num ${x.chg >= 0 ? "up" : "down"}">${x.chg >= 0 ? "+" : ""}${fmt(x.chg, 2)}%</td>
      <td class="num up"><b>${fmt(x.hist, 3)}</b></td>
      <td class="num cell-dim">${fmt(x.dif, 3)}</td>
      <td class="num cell-dim">${fmt(x.dea, 3)}</td>
      <td class="num">${x.flip_bars_ago === null || x.flip_bars_ago === undefined ? "—" : (x.flip_bars_ago === 0 ? '<b style="color:#0891b2">本月</b>' : x.flip_bars_ago + " 月前")}</td>
      <td><button class="mini-btn" style="font-size:10px;padding:0 5px"
        onclick="event.stopPropagation();addToWatchlist('${esc(x.code)}','${esc(x.name)}',this)" title="加入建仓股池监控买点">+股池</button></td>
    </tr>`).join("") + `</tbody></table>
    <div class="cell-dim" style="font-size:10px;margin-top:3px">
      月线 MACD(12,26,9)：<b>DIF = EMA12 − EMA26</b>，<b>DEA = EMA9(DIF)</b>，<b>柱 = DIF − DEA</b>；柱 &gt; 0 为红柱（命中）。
      按<b>翻红月数升序</b>、同月按柱降序；需 ≥35 个月月线历史。🌙 颜色越深=翻红越久。
      <br><span style="opacity:.85">研究结论（2016–2026，10,959 次月线刚翻红）：周线同时红柱的共振组后续 20/60 日
      反而显著更弱（H20 −2.04pp t=−3.63；H60 −4.69pp t=−4.59），<b>不做周线共振高亮</b>；
      详见 doc/research/2026-12-17_月线MACD刚翻红_周线共振_判词.md。</span>
    </div>`;
}

async function loadMonthlyMacdRedStocks(force, date) {
  const body = document.getElementById("hunterMmRedBody");
  const meta = document.getElementById("hunterMmRedMeta");
  const btn = document.getElementById("hunterMmRedBtn");
  if (!body || _mmrCache.inflight) return;
  const day = date || (document.getElementById("hunterMmRedDate") || {}).value || todayStr();
  const now = Date.now();
  if (!force && _mmrCache.day === day && now - _mmrCache.ts < MONTHLY_MACD_RED_TTL_MS) return;
  _mmrCache.inflight = true;
  const t0 = Date.now();
  if (btn) { btn.disabled = true; btn.textContent = "⏳ 扫描中…"; }
  body.innerHTML = '<div class="empty">月线MACD翻红个股扫描中…（后台全池扫描，约 10~30 秒；完成后自动出现）</div>';
  try {
    const d = await Promise.race([
      apiCall("load_monthly_macd_red", day),
      new Promise((_, rej) => setTimeout(() => rej(new Error("timeout")), 20000)),
    ]);
    if (d && d.warming) {
      const pg = d.progress || {};
      if (meta) {
        meta.textContent = pg.total
          ? `扫描中… ${pg.done || 0} / ${pg.total} 只（已用 ${Math.round((Date.now() - t0) / 1000)}s）`
          : "扫描中…（后台计算，完成后自动刷新）";
      }
      setTimeout(() => loadMonthlyMacdRedStocks(true, day), 4000);
      return;
    }
    _mmrCache = { day, ts: Date.now(), inflight: false, data: d || null };
    renderMonthlyMacdRedStocks(d || {});
  } catch (e) {
    if (meta) meta.textContent = `扫描失败（${e && e.message ? e.message : e}），4 秒后自动重试`;
    setTimeout(() => loadMonthlyMacdRedStocks(true, day), 4000);
  } finally {
    _mmrCache.inflight = false;
    if (btn) { btn.disabled = false; btn.textContent = "🔄 扫描该日"; }
  }
}

function hunterBreakoutCard(dateStr) {
  return `
    <div class="card" style="margin-bottom:10px;padding:10px 14px">
      <div class="card-title">🚀 突破箱体·有效突破（昨收 ≤ 箱体上沿 &lt; 今价，幅度 0.3~3%｜剔除当日涨幅&gt;7%｜长箱体优先｜**近 1 年半已预跑，选日期直接显示**）
        <button class="mini-btn" style="margin-left:8px"
          onclick="addAllBreakoutToPool(this)"
          title="把下方当前结果里的全部股票加入建仓股池，随后自动刷新「建仓信号扫描」">➕ 全部入选建仓扫描</button>
        <input type="date" id="hunterBreakoutDate" value="${esc(dateStr || todayStr())}"
          style="margin-left:8px;background:transparent;color:inherit;border:1px solid var(--border-soft);border-radius:4px;padding:1px 4px;font-size:12px"
          title="近 1 年半已预跑缓存：选日期直接显示；范围外会现场扫描（约 1~2 分钟）"
          onchange="loadBreakoutStocks(false, this.value)">
        <button class="mini-btn" id="hunterBreakoutBtn" style="margin-left:8px"
          onclick="loadBreakoutStocks(true, document.getElementById('hunterBreakoutDate').value)">🔄 扫描该日</button>
        <span class="cell-dim" id="hunterBreakoutMeta" style="font-size:11px"></span>
      </div>
      <div id="hunterBreakoutBody"><div class="empty">近 1 年半结果已预跑：上方选日期即直接显示；范围外日期会现场扫描（全池 5000+ 只，约 1~2 分钟）。</div></div>
    </div>`;
}

/* 板块生命周期阶段（2026-10-24）：与后端 modules/sector_phase.py 的 PHASES 一一对应。
   只做颜色映射；真正的判定在 Python（单一真源），前端不重复逻辑。 */
const PHASE_CLS = {"首现": "p-first", "发酵": "p-ferment", "高潮": "p-peak",
                   "退潮": "p-ebb", "扩散": "p-spread", "观察": "p-watch", "—": "p-none"};

// 一级板块科普指南：内容完全由后端 category_guides 下发，所有文案统一转义。
// 未配置指南的板块返回空串，不改变原有明细、图例或折叠/展开事件。
function hunterCategoryGuideHtml(guide) {
  if (!guide || !guide.title) return "";
  const sections = Array.isArray(guide.sections) ? guide.sections : [];
  const body = sections.map(section => {
    if (!section) return "";
    const items = Array.isArray(section.items) ? section.items : [];
    return `<div class="h-category-guide-section">
      ${section.heading ? `<h4>${esc(section.heading)}</h4>` : ""}
      ${section.text ? `<p>${esc(section.text)}</p>` : ""}
      ${items.length ? `<ul>${items.map(item => `<li>${esc(item)}</li>`).join("")}</ul>` : ""}
    </div>`;
  }).join("");
  return `<section class="h-category-guide" aria-label="${esc(guide.title)}">
    <h3 class="h-category-guide-title">☁️ ${esc(guide.title)}</h3>
    <div class="h-category-guide-grid">${body}</div>
  </section>`;
}

function renderHunter(h) {
  // 「建仓符合度是否已算」：`build_n` 由后端在**算完之后**回填（算了多少只）。
  // =0 说明这一步还没跑到/没跑完 ⇒ 各行显示 ⏳（更新中）而不是 —（无数据）。
  const _buildReady = (h.build_n || 0) > 0;
  const el = document.getElementById("hunterBody");
  if (!h || !h.available) {
    // ⚠️ 突破箱体卡片**不受这里连坐**（它是独立按钮触发的扫描，不依赖本表的当日评分）
    el.innerHTML = `<div class="empty">选股猎手数据不可用${h && h.error ? ': ' + esc(h.error) : ''}`
      + `（点上方「▶ 运行今日数据」生成；下方的突破箱体扫描可以独立跑）</div>`
      + hunterBreakoutCard(todayStr());
    return;
  }

  const sumRows = h.summary_rows || [];
    const ss = h.sector_stocks || {};
    // 时机条件列的标签真源（后端 `gui.COND_LABELS` 经 payload 下发）——猎手侧**不再自己列条件键**，
    // 见 `condCellHtml` 注释（硬编码 3 键曾被 10-15 的真源扩到 6 条时漏改）。
    const condLabels = h.cond_labels || {};
    // 存储板块成分股供展开标注/翻页
    window._hunterSectors = ss || {};
    window._hunterData = h;
    const trends = h.concept_trends || {};
    // 2026-10-19：二级概念注释 {概念: 解释}（后端全表合并下发）——细分分组头悬停显示。
    // 分组键经过 normGk 归并（半导体设备-测试设备→半导体设备），查注释时先精确、
    // 再按「-」首段回退匹配，保证带子级后缀的概念也能命中。
    const conceptDescs = h.concept_descs || {};
    // 2026-10-24：逐股「为什么算这个概念」{概念: [[名称, 理由], ...]}（后端全表合并下发，
    // 数据要素板块起）——挂在二级分组头 tooltip 里，解释下面列本组各股的入选理由。
    const conceptReasons = h.concept_reasons || {};
    // 2026-10-24：逐股判词 {代码: [判词, 理由]}——直接把「标签与主营的相关度」标在个股名字后面，
    // 不用展开面板就能一眼看出这只票是核心还是蹭概念。
    const tagVerdicts = h.tag_verdicts || {};
    // 2026-10-24：板块生命周期阶段（后端 modules/sector_phase.py 计算，概念复盘广度驱动）
    const sectorPhase = h.sector_phase || {};
    // 概念键匹配：精确 → 「-」前段 → 「_」末段（数据要素_数据存储 ↔ 分组名 数据存储）
    const _keyIn = (obj, gk) => {
      if (obj[gk]) return gk;
      const keys = Object.keys(obj);
      let hit = keys.find(k => k.split("-")[0] === gk);
      if (!hit) hit = keys.find(k => k.split("_").pop() === gk);
      return hit || "";
    };
    // 2026-11-29：半导体固定采用「二级产业环节-三级具体产品」taxonomy。
    const SEMI_SECOND_LEVEL = new Set([
      "半导体设备", "半导体材料", "芯片设计", "功率半导体", "晶圆制造与IDM",
      "封装测试", "存储模组与系统", "半导体分销与供应链", "EDA/IP与设计服务",
      "IC载板", "洁净室与厂务工程", "设备核心零部件", "半导体股权与产业投资"
    ]);
    // industry_group 是这两个指数板块的专用行业分组，不能覆盖普通概念板块自己的概念。
    const INDUSTRY_GROUP_CATEGORIES = new Set(["同花顺中特估100", "同花顺漂亮100"]);
    const semiSecond = c => {
      const second = String(c || "").split("-")[0];
      return SEMI_SECOND_LEVEL.has(second) ? second : "";
    };
    // 2026-12-03：华为产业链沿用半导体「二级环节-三级产品」taxonomy。
    const HW_SECOND_LEVEL = new Set([
      "昇腾（AI芯片）", "鲲鹏（通用算力）", "欧拉（服务器OS）", "CANN/昇思（AI框架）",
      "盘古（大模型）", "MLOps（工程化）", "灵衢（高速互联）", "配套（液冷/PCB/电源）"
    ]);
    const HW_PREFIX = { "昇腾": "昇腾（AI芯片）", "鲲鹏": "鲲鹏（通用算力）",
      "欧拉": "欧拉（服务器OS）", "框架": "CANN/昇思（AI框架）",
      "盘古": "盘古（大模型）", "MLOps": "MLOps（工程化）",
      "灵衢": "灵衢（高速互联）", "配套": "配套（液冷/PCB/电源）" };
    const hwSecond = c => {
      const s = String(c || "").trim();
      if (HW_SECOND_LEVEL.has(s)) return s;
      return HW_PREFIX[s.split("-")[0]] || "";
    };
    // 2026-12-04：PCB / 光通信 / 液冷 / 机器人 也采用「二级环节-三级产品」taxonomy。
    const HIER_L2 = {
      "PCB": new Set(["高多层与服务器板", "HDI与任意层互连", "IC载板", "通用板与FPC",
                      "覆铜板与材料", "PCB设备与化学品", "PCB设计与SMT"]),
      "光通信": new Set(["光模块与CPO", "光芯片与光器件", "光纤光缆", "光连接与配套", "设备与工程"]),
      "液冷": new Set(["冷板式液冷", "浸没式液冷", "CDU与温控", "液冷服务器与整机",
                      "冷却介质与材料"]),
      "机器人": new Set(["核心零部件-传动", "电机电控与感知", "本体与整机",
                       "智能装备与机床", "结构件与材料"]),
      "煤炭": new Set(["煤炭"]),
      "电力": new Set(["发电运营", "风电设备", "电网设备", "电力电子与电源", "发电设备与工程"]),
      "环保与公用": new Set(["环保与水务", "燃气与供热"]),
      "交运物流": new Set(["交运物流"]),
      "电池": new Set(["电池制造", "正极材料", "负极材料", "电解液与添加剂", "隔膜与涂覆",
                     "辅材与结构件", "锂资源", "锂电设备"]),
      "大农业": new Set(["种业", "种植与加工", "养殖", "饲料与动保", "农资与农药", "农机与农服"]),
      "光伏": new Set(["硅料与硅片", "电池与组件", "辅材与结构", "设备", "电站与应用"]),
      "金融": new Set(["券商与期货", "银行", "保险", "金融科技", "多元金融"]),
      "军工": new Set(["航空装备", "材料与零部件", "军工电子与元器件", "军工信息化与感知",
                     "地面装备与无人系统", "舰船与海洋防务", "航天与导弹"]),
      "商业航天": new Set(["卫星通信与运营", "卫星制造与载荷", "航天材料与配套",
                       "火箭与发射", "地面与数据应用"]),
      "消费电子": new Set(["消费电子终端", "消费电子制造", "光学与显示", "LED与照明",
                       "被动元件与精密件"]),
      "有色金属": new Set(["贵金属", "工业金属", "稀有金属", "金属新材料", "其他材料与配套"]),
      "汽车": new Set(["整车与摩托", "底盘与传动", "发动机与热管理", "车身与内外饰",
                     "汽车电子与安全", "车轮轮胎与压铸", "制造装备"]),
      "低空经济": new Set(["整机与飞行器", "动力与电驱", "材料与结构", "空管与通信导航",
                       "基础设施与保障", "低空装备", "应用与运营", "规划设计与配套"]),
      "地产": new Set(["住宅开发", "商业地产与物业", "基建施工", "专业工程",
                     "工程设计与园林", "建材与装饰"]),
      "云计算": new Set(["云基础设施", "IaaS与边缘计算", "PaaS平台", "企业SaaS",
                      "行业SaaS", "云通信与运营商"]),
      "石油": new Set(["油气开采", "油服工程", "油气装备", "炼化与贸易"]),
      "算力租赁": new Set(["算力运营", "算力设备与工程", "广电与边缘算力", "跨界转型算力"]),
      "可控核聚变": new Set(["磁体与超导", "第一壁与材料", "真空低温与电源",
                       "阀门密封与电缆", "工程与业主"]),
      // 多值分组板块：标签即二级，只成组、不再下钻三级。
      "物理AI": new Set(["具身本体", "智能控制", "传感器",
                      "机器视觉", "数据采集", "智能终端",
                      "通信模组", "仿真训练", "动作捕捉"]),
      "网络安全": new Set(["边界与云安全", "安全运营与服务", "数据安全", "内容与AI安全",
                       "终端与移动安全", "密码与身份认证", "网络可视化与流量安全"]),
      "量子科技": new Set(["量子通信与量子网络", "抗量子密码", "量子材料与光器件",
                       "量子精密测量", "量子计算"]),
      "脑机接口": new Set(["侵入式与神经外科", "非侵入式与脑电采集", "脑机芯片与核心器件",
                       "神经康复与调控", "算法平台与内容应用", "临床科研与产业配套"]),
      "化工": new Set(["能源化工", "精细化工", "高分子材料", "涂料与电子化学品"]),
      "医药": new Set(["创新药与生物制药", "中药", "CXO与生命科学上游",
                     "医疗器械与诊断", "医药商业与服务"]),
      "大消费": new Set(["白酒", "饮料与乳制品", "食品加工与调味品", "休闲食品与烘焙",
                          "预制菜与保健食品", "免税", "跨境电商", "百货与连锁", "批发与供应链",
                          "文化用品与农批", "服装", "化妆品", "白电", "小家电", "厨电", "家电零部件",
                          "教育传媒", "旅游酒店", "宠物经济", "冰雪经济"]),
      "轻工制造": new Set(["造纸包装", "家居家具"]),
      "数据要素": new Set(["数据基础设施", "行业数据", "数据运营与确权", "网络可视化监管"]),
      "AI应用": new Set(["AI内容", "AI企业服务", "AI视觉"]),
      "通用机械": new Set(["重型与搬运装备", "泵阀与流体", "压缩与通风", "电梯与楼宇", "基础件与工具"]),
      "专业服务": new Set(["检测与认证", "计量与技术服务", "人力与商务"]),
    };
    const hierBoardOfCat = cat => {
      if (HIER_L2[cat]) return cat;
      for (const b of Object.keys(HIER_L2)) if (HIER_L2[b].has(cat)) return b;
      return "";
    };
    const hierSecond = (board, c) => {
      const set = HIER_L2[board];
      if (!set) return "";
      if (set.has(c)) return c;
      let best = "";
      for (const l2 of set) if (c.startsWith(l2 + "-") && l2.length > best.length) best = l2;
      return best;
    };
    const gkDesc = gk => {
      const k = _keyIn(conceptDescs, gk);
      return k ? conceptDescs[k] : "";
    };
    // category 由 sumRows 的逐板块回调显式传入；此处处于回调外，不能读取其局部变量。
    const gkReasons = (gk, category) => {
      const _hierB = hierBoardOfCat(category);
      if ((category === "半导体" && SEMI_SECOND_LEVEL.has(gk))
          || ((category === "华为产业链" || HW_SECOND_LEVEL.has(category))
              && HW_SECOND_LEVEL.has(gk))
          || (_hierB && HIER_L2[_hierB].has(gk))) {
        // 二级组不能只取第一个三级概念的理由：聚合同组全部三级，并按行内容去重。
        const rows = [], seen = new Set();
        for (const [concept, items] of Object.entries(conceptReasons)) {
          const _sec = category === "半导体" ? semiSecond(concept)
            : (category === "华为产业链" || HW_SECOND_LEVEL.has(category)) ? hwSecond(concept)
            : hierSecond(_hierB, concept);
          if (_sec !== gk) continue;
          for (const x of (items || [])) {
            if (!x || !x[0] || !x[1]) continue;
            const key = `${x[0]}|${x[1]}|${x[2] || ""}`;
            if (seen.has(key)) continue;
            seen.add(key);
            rows.push(x);
          }
        }
        return rows;
      }
      const k = _keyIn(conceptReasons, gk);
      return k ? (conceptReasons[k] || []).filter(x => x && x[0] && x[1]) : [];
    };
    function trendSpark(pts, key, color) {
      if (!pts || pts.length < 2) return '<span class="cell-dim">—</span>';
      const vals = pts.map(p => p[key]).filter(v => v != null);
      if (vals.length < 2) return '<span class="cell-dim">—</span>';
      const W = 60, H = 20, minV = Math.min(...vals), maxV = Math.max(...vals), span = (maxV - minV) || 1;
      const xs = vals.map((_, i) => i / (vals.length - 1) * W);
      const ys = vals.map(v => H - 2 - (v - minV) / span * (H - 4));
      const line = xs.map((x, i) => x + ',' + ys[i]).join(' ');
      return '<svg width="' + W + '" height="' + H + '" style="vertical-align:middle"><polyline points="' + line + '" fill="none" stroke="' + color + '" stroke-width="1.5"/></svg>';
    }

  // Sheet1: 可展开行
  const sumBody = sumRows.map((r, i) => {
    const category = r["板块"] || "";
    // 行业分组只服务两个指数板块；普通概念板块必须展示自己的 category/concept 标签。
    const useIndustryGroups = INDUSTRY_GROUP_CATEGORIES.has(category);
    const heatInfo = {}; // unused
    const trendRaw = r["趋势"] || "";
    const trendIcon = (trendRaw.match(/[🔥📈➡️📉🧊]/) || [""])[0];
    const trendNum = (trendRaw.match(/[+-]?\d+/) || [""])[0];
    const heatChange = trendNum !== "" ? parseInt(trendNum) : null;
    const heatCls = heatChange != null ? (heatChange > 5 ? "up" : heatChange < -5 ? "down" : "warn") : "cell-dim";

    const stocks = ss[category] || [];
    const d5Hits = stocks.filter(s => s.d5 > 0).length;
    const d6Hits = stocks.filter(s => s.d6 > 0).length;
    // 细分按第一层级归并计数（半导体设备-测试设备 → 半导体设备），与下方展开分组一致。
    // 仅两个指数板块按 industry_group 计数，其他板块不再被行业分类覆盖。
    const _fl = new Set();
    for (const s of stocks) {
      if (useIndustryGroups && s.industry_group) { _fl.add(s.industry_group); continue; }
      for (const c of ((s.concepts && s.concepts.length) ? s.concepts : ["未分类"])) {
        if (c === "成分股" && !useIndustryGroups) continue;
        // 个股 concepts 同时携带其他板块标签；半导体/华为页只认本板块 taxonomy，禁止外来行业组串入。
        if (category === "半导体" && !semiSecond(c)) continue;
        const _hwCat = category === "华为产业链" || HW_SECOND_LEVEL.has(category);
        if (_hwCat && !hwSecond(c)) continue;
        const _hierB = hierBoardOfCat(category);
        if (_hierB && !hierSecond(_hierB, c)) continue;
        _fl.add(category === "半导体" ? semiSecond(c)
          : _hwCat ? (HW_SECOND_LEVEL.has(category) ? category : hwSecond(c))
          : _hierB ? (HIER_L2[_hierB].has(category) ? category : hierSecond(_hierB, c))
          : c.split("-")[0]);
      }
    }
    const firstLevelCount = _fl.size;

    // 展开的个股明细（全部成分股，分页50），按细分（概念板块）分组显示下一级分类
    const PAGE = 50;
    const pageIdx = window._hunterPage && window._hunterPage[category] || 0;
    const allStocks = stocks;
    const hunterRow = (s, gk) => {
      // 本行是否属于"还没算到"（而不是"算了但该股无数据"）
      if (!_buildReady && s.build_verdict === undefined) s._buildMissing = true;
      // 2026-10-08 owner：猎手个股行改用**建仓表同款列**（判定/得分/通过X/3/价/技术标签/时机条件/理由）
      // `s._buildMissing`：本行**建仓符合度还没算到**（≠ 算了但无数据）⇒ 显示 ⏳ 而不是 —
      const _pend = !!s._buildMissing;
      const _v = s.build_verdict;
      const verdictTxt = _v ? verdictBadge(_v) : (_pend ? UPDATING_HTML : '<span class="cell-dim">—</span>');
      const _sc = (s.build_score != null) ? s.build_score : null;
      const _metTxt = (s.build_met != null) ? `${s.build_met}/3` : (_pend ? UPDATING_HTML : "—");
      const tagsTxt = s.tags && s.tags.length
        ? s.tags.filter(t => (t.label || "") !== "破5日线").map(t => tagBadge(t)).join(" ")
        : `<span class="cell-dim" style="font-size:11px" title="技术标签按板块后台批量计算（约 30~60 秒），完成后自动填上">⏳ 标签</span>`;
      // 2026-10-20 owner：选股猎手个股行也按 5 日线着色。
      // 2026-10-26 owner：「在选股猎手中如果破5日线，应该和其它的例如建仓信号扫描一样显示红色」
      //   —— 原来这里是**黄色**（站上=绿、其它=黄），与建仓信号扫描/异常监控池的
      //   「站上=绿、破位=红」不一致；同一张屏上两张表对同一只票给出两种颜色，读起来像两套口径。
      //   现在统一成红 `rgba(248,81,73,.12)`（与 pb 表的 `_scoreBg`、监控池的 `rowBg` 同值）。
      // 未知（建仓符合度还没算到）才回退梯队/得分色，避免把「没数据」画成「破位」。
      const _ab5 = s.build_above_ma5;
      const _ma5Bg = (_ab5 === true) ? "background:rgba(63,185,80,.10);"
        : (_ab5 === false) ? "background:rgba(248,81,73,.12);" : "";
      // 龙头/中军的「整行凸起」与破5日线颜色背景**叠加**（原来 || 二选一，凸起会被颜色盖掉）
      const _tierStyle = tierRowStyle(s.tier);
      const _scoreBg = (_sc === 0) ? "background:rgba(248,81,73,.12);"
        : (_sc !== null && _sc > 0) ? "background:rgba(63,185,80,.07);" : "";
      const _rowBg = _ma5Bg + _tierStyle + ((_ma5Bg || _tierStyle) ? "" : _scoreBg);
      const _px = (s.build_price != null) ? fmt(s.build_price, 2) : "—";
      // 日线阶段：由后端 `_hunter_build_conformance` **白给**（它本就要算日线特征）⇒ 立即出、零额外取数。
      // 猎手池 5000+ 只，逐只出网取 30min/10min 要 ~1.5s/只（400 只 >5min），故本表**不挂**那两列。
      const _stageTxt = dayStageBadgeHtml(s.build_stage) || '<span class="cell-dim">—</span>';
      const _stageSlope = (s.build_stage_slope20 == null || isNaN(Number(s.build_stage_slope20)))
        ? "" : ` MA60 20日变化 ${Number(s.build_stage_slope20) > 0 ? "+" : ""}${Number(s.build_stage_slope20).toFixed(2)}%。`;
      /* 2026-12-05 owner：「现在有了三级分类，红色框里的标签去掉；换成如果一只股票有多个
         概念，把**其它概念**用红字标出来」——
         · 行内不再重复当前三级名（分组头已经写了）；
         · 一票多概念的票才出现，红色小字，多概念一眼可辨；
         · 每条按「一级·二级·三级」紧凑展示（重复层级自动省略，如 L2=L3 或 一级=L2），
           悬停仍是完整概念名 + 释义；无多概念的票不显示任何东西。 */
      const _hwCat = category === "华为产业链" || HW_SECOND_LEVEL.has(category);
      const _hierB = hierBoardOfCat(category);
      const _conceptsLocal = [...new Set((s.concepts || []).filter(c => c && c !== gk))];
      // 本行当前归属的那条三级（用于从"其它概念"里剔除自己）
      const _curL3 = category === "半导体"
        ? (_conceptsLocal.find(c => semiSecond(c) === gk) || "")
        : _hwCat
          ? (_conceptsLocal.find(c => c.includes("-")
              && hwSecond(c) === (HW_SECOND_LEVEL.has(category) ? category : gk)) || "")
          : _hierB
            ? (_conceptsLocal.find(c => c.includes("-") && hierSecond(_hierB, c) === gk) || "")
            : "";
      /* 2026-12-05 owner：「量子科技里出现福晶科技，但它还有光通信-激光器芯片没显示——
         这个问题应该很普遍」⇒ 用后端下发的**跨板块全量** `concepts_all`（老结果没有时
         退回本板块 `concepts`），剔除当前组/当前三级、去掉被子概念覆盖的父级名，红字列出。 */
      const _allConcepts = [...new Set([...(s.concepts_all || []), ..._conceptsLocal])];
      const _rawOthers = _allConcepts.filter(c => c && c !== gk && c !== _curL3);
      const _otherConcepts = _rawOthers.filter(c => !_rawOthers.some(d => d !== c && d.startsWith(c + "-")));
      /* 概念 → 一级板块（2026-12-05 owner：「显示标签的时候没有显示一级概念」）。
         层级反查复用现有三张表：华为/半导体特判 + `HIER_L2` 的 L2→板块；
         都没命中的（如指数板块的「成分股」）就不加板块前缀，保持原样。 */
      const _boardOfConcept = (c) => {
        if (hwSecond(c)) return "华为产业链";
        if (semiSecond(c)) return "半导体";
        const l2 = c.includes("-") ? c.slice(0, c.indexOf("-")) : c;
        return hierBoardOfCat(l2) || "";
      };
      // 「一级·二级·三级」紧凑串：重复层级自动省略（板块=L2、或 L2=L3 时只出现一次）。
      const _layersTxt = (c) => {
        const i = c.indexOf("-");
        const l2 = i > 0 ? c.slice(0, i) : "";
        const l3 = i > 0 ? c.slice(i + 1) : c;
        const b = _boardOfConcept(c);
        const seq = [];
        // 当前页正是这个板块时不重复一级名（页头/分组已经写了）
        if (b && b !== l2 && b !== category) seq.push(b);
        if (l2 && l2 !== l3) seq.push(l2);
        seq.push(l3 || l2);
        return seq.join("·");
      };
      const _shownOthers = _otherConcepts.slice(0, 6);
      const _otherHtml = _otherConcepts.length ? `<div class="h-other-concepts" title="${esc("其它概念：" + _otherConcepts.map(c => `${_layersTxt(c)}（${c}）`).join("、"))}">其它概念：${_shownOthers.map(c => {
        const desc = gkDesc(c);
        return `<span title="${esc(_layersTxt(c) + " ｜ " + c + (desc ? "：" + desc : ""))}">${esc(_layersTxt(c))}</span>`;
      }).join("、")}${_otherConcepts.length > _shownOthers.length ? ` +${_otherConcepts.length - _shownOthers.length}` : ""}</div>` : "";
      return `<tr class="h-expand-row${isRedMarked(s.code) ? " mark-red" : ""}" data-hcode="${esc(s.code)}" data-ma5sum="${s.build_ma5_prev4_sum ?? ''}" data-l3g="${esc(s._l3g || "")}" style="${_rowBg}" ondblclick="openStockChart('${esc(s.code)}','${esc(s.name)}')">
        <td class="mono cell-dim" title="双击看技术分析">${esc(s.code)}</td>
        <td title="双击看技术分析">${focusStarHtml(s.code)}<span class="stock-name">${esc(s.name)}</span>${(() => {
          const tv = tagVerdicts[s.code];
          if (!tv) return "";
          const tip = `标签相关度：${tv[0]}${tv[1] ? "｜" + tv[1] : ""}`;
          return `<span class="h-verdict v-${esc(tv[0])}" title="${esc(tip)}">${esc(tv[0])}</span>`;
        })()}${s.core_asset ? `<span class="h-core-asset" title="核心资产：同时入选「同花顺漂亮100」（中特估100 ∩ 漂亮100 交集标的，后端按 watchlist 的 category/sector 实时判定）">💎核心资产</span>` : ""} <button class="mini-btn" style="font-size:10px;padding:0 5px"
          onclick="event.stopPropagation();addToWatchlist('${esc(s.code)}','${esc(s.name)}',this)"
          title="加入建仓股池监控买点">+股池</button>${redMarkHtml(s.code)}${powerTypeBadge(s.power_type)}${_otherHtml}</td>
        <!-- 2026-10-22 owner：市值挪到名称右边（放在「价」旁边太靠右，注意不到） -->
        <td class="num h-mktcap" data-hcode="${esc(s.code)}" title="总市值（亿元，腾讯实时快照；悬停看流通市值）。随行情 10s 刷新">${hunterMktcapHtml(null)}</td>
        <td style="text-align:center;white-space:nowrap">${tierBadge(s.tier, s.tier_static, s.tier_reason)}</td>
        <td>${verdictTxt}</td>
        ${(() => {
          // D1~D11 打分明细（2026-10-17）。后端只下发**非零**维度 ⇒ 大多数票是空的。
          const dims = s.dims || {};
          const ks = Object.keys(dims);
          if (!ks.length) return '<td class="num cell-dim" title="当日没有命中任何 D 维度">0</td>';
          const full = ks.map(k => `${k} ${dims[k]}`).join(" · ");
          const brief = ks.slice(0, 3).map(k => `${k} ${dims[k]}`).join(" · ");
          return `<td class="num" title="${esc(full + "　（合计 " + (s.score || 0) + " 分）")}">`
            + `<b>${s.score || 0}</b>`
            + `<div class="cell-dim" style="font-size:9px;line-height:1.35">${esc(brief)}${ks.length > 3 ? " …" : ""}</div>`
            + `</td>`;
        })()}
        <td class="num">${_metTxt}</td>
        <td style="text-align:center" title="${esc("日线阶段。" + _stageSlope + " " + DAY_STAGE_TIP)}">${_stageTxt}</td>
                        <td class="num h-price" data-hcode="${esc(s.code)}" title="**实时**价/涨幅（展开时取、10s 刷新）。⚠️ 刻意不显示扫描时的旧值：扫描可能隔了几天，旧涨幅会严重误导（实测 300821 旧值 +20.01% vs 实时 +5.83%）">${hunterPriceHtml(null)}</td>
        <!-- 2026-12-01 owner：「选股猎手 点开个股增加一列 昨日涨幅」 -->
        <td class="num h-prev" title="昨日涨幅：目标日**前一交易日**的日涨跌幅（收盘 / 前一日收盘 − 1）。来自本地日线缓存（非实时），无数据显示 —">${pctHtml(s.build_prev_pct)}</td>
        <td class="h-tags">${tagsTxt}<span data-ma5badge="${esc(s.code)}"></span></td>
        <td class="num h-ma5streak" data-hcode="${esc(s.code)}" style="text-align:center" title="连续站上 5 日线的天数（从第一次站上算起）。盘中当日那根用实时价（随 10s 行情刷新）">${ma5StreakHtml((s.code in hunterStreakLive) ? hunterStreakLive[s.code] : (hunterStreakCache[category] || {})[s.code])}</td>
        <td class="num h-ma5prev" data-hcode="${esc(s.code)}" style="text-align:center" title="上一轮连续站上 5 日线的总天数">${ma5PrevHtml((s.code in hunterStreakPrevLive) ? hunterStreakPrevLive[s.code] : ((hunterStreakPrevCache[category] || {})[s.code] ?? s.ma5_streak_prev))}</td>
        <td class="num h-ma5break" data-hcode="${esc(s.code)}" style="text-align:center" title="当前已连续跌破 5 日线的天数">${ma5CurBreakHtml((s.code in hunterStreakCurBreakLive) ? hunterStreakCurBreakLive[s.code] : ((hunterStreakCurBreakCache[category] || {})[s.code] ?? s.ma5_streak_break))}</td>
        <td class="num h-ma5prevbreak" data-hcode="${esc(s.code)}" style="text-align:center" title="上一轮连续跌破 5 日线的天数">${ma5PrevBreakHtml((s.code in hunterStreakBreakLive) ? hunterStreakBreakLive[s.code] : ((hunterStreakBreakCache[category] || {})[s.code] ?? s.ma5_streak_prev_break))}</td>
                <td class="num h-up30" style="text-align:center"
            title="${esc(up30Tip((hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].up30, (hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].up30_prev, s.build_reason || ""))}">${up30InnerHtml((hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].up30, (hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].up30_prev)}</td>
        <td class="num h-bias5" style="text-align:center"
            title="${esc(bias5Tip((hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].bias5, s.build_reason || ""))}">${bias5InnerHtml((hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].bias5)}</td>
        <td class="num h-dev365" style="text-align:center"
            title="${esc(dev365Tip((hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].dev365, s.build_reason || ""))}">${dev365InnerHtml((hunterTagsCache[category] || {})[s.code] && (hunterTagsCache[category] || {})[s.code].dev365)}</td>
      </tr>`;
    };
    // 板块 → 细分（按第一层级归并：半导体设备-测试设备 汇入 半导体设备；多概念股多组重复）→ 个股。
    // 2026-09-01 修复：subGroups 基于**全部股票**(allStocks) 构造，分页按**子分组**（每页整组，子分组头唯一不跨页重复）
    // ——此前基于 paged(当前页50只) 构造，半导体165只分4页 → "半导体设备"子分组头每页重复。
    // 概念归一化（2026-09-01）：大小写统一（端侧AI芯片/端侧ai芯片→端侧AI芯片）；
    // 语义归并（存储接口芯片/存储主控芯片→存储芯片；其他算力芯片→算力芯片）
    const normGk = c => {
      const gk = c.split("-")[0];
      const lower = gk.toLowerCase();
      if (lower === "端侧ai芯片") return "端侧AI芯片";
      if (lower === "存储接口芯片" || lower === "存储主控芯片") return "存储芯片";
      if (lower === "其他算力芯片") return "算力芯片";
      return gk;
    };
    const subGroups = {};
    const subSeen = {};  // gk -> Set(code)：同一子分组内 code 唯一（数据源同 code 多行/多概念 → 不重复）
    for (const s of allStocks) {
      // 仅同花顺中特估100/漂亮100按 industry_group 分组，一股一组、不跨组重复；
      // 普通概念板块即使带该字段，也始终回退到本板块的概念细分，避免串入行业组。
      const useIndustry = useIndustryGroups && s.industry_group;
      const cons = useIndustry ? [s.industry_group]
        : ((s.concepts && s.concepts.length) ? s.concepts : ["未分类"]);
      for (const c of cons) {
        if (c === "成分股" && !useIndustryGroups) continue;
        const _hwCat = category === "华为产业链" || HW_SECOND_LEVEL.has(category);
        if (category === "半导体" && !semiSecond(c)) continue;
        if (_hwCat && !hwSecond(c)) continue;
        const _hierB = hierBoardOfCat(category);
        if (_hierB && !hierSecond(_hierB, c)) continue;
        const gk = category === "半导体" ? semiSecond(c)
          : _hwCat ? (HW_SECOND_LEVEL.has(category) ? category : hwSecond(c))
          : _hierB ? (HIER_L2[_hierB].has(category) ? category : hierSecond(_hierB, c))
          : useIndustry ? c : normGk(c);
        (subSeen[gk] = subSeen[gk] || new Set());
        if (subSeen[gk].has(s.code)) continue;
        subSeen[gk].add(s.code);
        (subGroups[gk] = subGroups[gk] || []).push(s);
      }
    }
    // 2026-11-04 owner：「选股猎手板块中的个股显示优先显示多头股票」。
    //   每个二级分组内：日线三态=多头（build_stage===1）排前面；其余保持后端原序
    //   （GO → 通过数 → 建仓得分，Backend 已排好；Array.sort 稳定 ⇒ 组内相对顺序不变）。
    for (const _gk of Object.keys(subGroups)) {
      subGroups[_gk].sort((a, b) => (b.build_stage === 1 ? 1 : 0) - (a.build_stage === 1 ? 1 : 0));
    }
    const groupKeys = Object.keys(subGroups)
      .sort((a, b) => (subGroups[b].length - subGroups[a].length) || a.localeCompare(b));
    const gStart = pageIdx * PAGE;
    const gPaged = groupKeys.slice(gStart, gStart + PAGE);
    // 2026-12-05 owner：「二级概念里面打开显示三级概念子页，打开三级概念后然后是三级概念的个股，
    //   默认都是打开的状态」——二级组头之下逐三级分组（默认展开），三级下面是它的个股。
    //   所有带三级 taxonomy 的板块通用（半导体 / 华为产业链 / HIER_L2 各板块）。
    const _hwCatN = category === "华为产业链" || HW_SECOND_LEVEL.has(category);
    const _hierBN = HIER_L2[category] ? category : hierBoardOfCat(category);
    const _secondOfN = c => {
      if (category === "半导体") {
        const s2 = semiSecond(c);
        return (s2 && c !== s2 && c.includes("-")) ? s2 : "";
      }
      if (_hwCatN) {
        const s2 = hwSecond(c);
        return (s2 && c !== s2 && c.includes("-")) ? s2 : "";
      }
      if (_hierBN) {
        const s2 = hierSecond(_hierBN, c);
        return (s2 && c !== s2) ? s2 : "";
      }
      return "";
    };
    const _hasL3N = category === "半导体" || _hwCatN || !!_hierBN;
    // 三级概念名的显示文本：剥掉**真实**的二级前缀。
    // 2026-12-06 owner（华为产业链截图「度 7只」「装 7只」）：原实现按 `gk.length + 1` 切片，
    // 而 gk 是规范化后的二级名（"昇腾（AI芯片）" 8 字），概念串却是 "昇腾-CANN/调度/…"（前
    // 缀只有 2 字）⇒ 多切 6 字，只剩尾巴「度」「装」。这里按概念串自己的前缀切：
    // 半导体/华为取首段（"昇腾"），HIER 板块取命中的最长 L2（"核心零部件-传动" 自身含 '-'）。
    const _l2TextOf = c => {
      const s = String(c || "");
      let pre = s.split("-")[0];
      if (_hierBN) {
        let best = "";
        for (const l2 of (HIER_L2[_hierBN] || [])) {
          if (s.startsWith(l2 + "-") && l2.length > best.length) best = l2;
        }
        if (best) pre = best;
      }
      return pre;
    };
    const _l3Text = c => {
      const s = String(c || "");
      const pre = _l2TextOf(s);
      return (pre && s.startsWith(pre + "-")) ? s.slice(pre.length + 1) : s;
    };
    const _buildStockRows = () => gPaged.map(gk => {
      const gs = subGroups[gk];
      // 2026-10-12 owner：「二级板块没有显示得分情况」。根因=原来的 **`gAvg` 取的是 `s.score`**，
      // 那是**概念 D1–D11 总得分**（全池均值仅 ~0.8）⇒ 组头显示"均分1"，
      // 与它正下方那一列「得分」（建仓综合得分 0~100）**根本不是同一个数**，看着就像没得分。
      // 改为取**行内同一个 `build_score`**，并显式区分「还没算到(⏳)」与「算了但无值(—)」。
      const _scored = gs.filter(s => typeof s.build_score === "number");
      const gScore = _scored.length
        ? Math.round(_scored.reduce((a, s) => a + s.build_score, 0) / _scored.length) : null;
      const gUp = gs.filter(s => s.limit_up).length;
      const gScoreTxt = gScore !== null
        ? `均分 <b title="本二级板块内「得分」列（建仓综合得分）的平均值">${gScore}</b>`
          + (_scored.length < gs.length
             ? `<span class="cell-dim" style="font-size:10px">（${_scored.length}/${gs.length}只已算）</span>` : "")
        : (gs.some(s => !_buildReady && s.build_verdict === undefined)
           // ⚠️ 不能读 `s._buildMissing`：那是 `hunterRow()` **渲染时才置位**的，
           //    而组头在 `gs.map(hunterRow)` **之前**算 ⇒ 首帧会读到 stale/undefined。
           //    这里用与 hunterRow 完全相同的谓词直接判。
           ? '均分 <span class="cell-dim" title="建仓符合度后台计算中，算完自动填上">⏳更新中</span>'
           : '均分 <span class="cell-dim" title="该二级板块内没有可用的建仓得分">—</span>');
      // 2026-10-24 owner：「在我画红色框的地方补充这个板块的解释」——概念注释从仅悬停
      // 改为**直接显示在分组头右侧**（有注释才显示；过长省略，悬停看全文）。
      const _gDesc = gkDesc(gk);
      // 2026-10-24：本组各股「为什么算这个概念」。悬停版被 owner 否掉（截断、看不清），
      // 改成**可折叠面板**：分组头一个按钮，点开列出全组成员 + 每只的入选理由。
      const _whyAll = gkReasons(gk, category);
      const _nameOf = s => s.name || s["名称"] || s.code;
      const _reasonMap = new Map(_whyAll.map(x => [x[0], x]));
      const _members = gs.map(s => {
        const a = _reasonMap.get(_nameOf(s)) || [];
        return [_nameOf(s), a[1] || "", a[2] || ""];
      });
      const _withWhy = _members.filter(m => m[1]).length;
      const _noteId = ("hnote-" + category + "-" + gk).replace(/[^\w一-龥-]/g, "_");
      const _gTip = [_gDesc ? `${gk}：${_gDesc}` : ""].filter(Boolean).join("");
      const head = `<tr class="h-subgroup-head"><td colspan="18">
        <span class="h-subgroup-name"${_gTip ? ` title="${esc(_gTip)}" style="cursor:help"` : ""}>📂 ${esc(gk)}</span>
        <span class="cell-dim" style="font-size:10px">${gs.length}只 · ${gScoreTxt}${gUp ? ` · 涨停${gUp}` : ""}</span>
        ${_gDesc ? `<span class="h-subgroup-desc" title="${esc(_gTip)}">${esc(_gDesc)}</span>` : ""}
        ${(_whyAll.length || _gDesc) ? `<button class="mini-btn h-note-btn" onclick="hunterToggleNote('${_noteId}', this)">▸ 说明 · 个股理由</button>` : ""}
      </td></tr>
      ${(_whyAll.length || _gDesc) ? `<tr class="h-subgroup-note" id="${_noteId}" style="display:none"><td colspan="18">
        <div class="h-note-desc">${esc(_gDesc || "（该细分概念暂无解释）")}</div>
        <div class="h-note-hint cell-dim">本组 ${gs.length} 只，其中 ${_withWhy} 只有入选理由；再点一次按钮收起</div>
        <ul class="h-note-list">${_members.slice(0, 80).map(([n, r, v]) =>
          `<li><b>${esc(n)}</b>${v ? `<span class="h-verdict v-${esc(v)}">${esc(v)}</span>` : ""} — ${r ? esc(r) : '<span class="cell-dim">—</span>'}</li>`
        ).join("")}</ul>
      </td></tr>` : ""}`;
      // 三级分桶：组内一只票通常只挂一个三级（多个时取首个，与 chip 展示一致）
      let _l3Buckets = null, _l3Loose = [];
      if (_hasL3N) {
        _l3Buckets = new Map();
        for (const s of gs) {
          const _c3 = [...new Set((s.concepts || []).filter(c => _secondOfN(c) === gk))];
          if (!_c3.length) { s._l3g = ""; _l3Loose.push(s); continue; }
          const k = _c3[0];
          if (!_l3Buckets.has(k)) _l3Buckets.set(k, []);
          _l3Buckets.get(k).push(s);
        }
      }
      if (_l3Buckets && _l3Buckets.size) {
        const _l3Block = ([l3, arr]) => {
          const _id = ("hl3-" + category + "-" + l3).replace(/[^\w一-龥-]/g, "_").slice(0, 60);
          const _d3 = gkDesc(l3);
          const _sc3 = arr.filter(s => typeof s.build_score === "number");
          const _av3 = _sc3.length
            ? Math.round(_sc3.reduce((a, s) => a + s.build_score, 0) / _sc3.length) : null;
          const _lu3 = arr.filter(s => s.limit_up).length;
          return `<tr class="h-subgroup-head h-l3-sub"><td colspan="18">
        <span class="h-l3-sub-toggle" onclick="hunterToggleL3('${_id}', this)" title="点击展开/收起该三级概念的个股">▾</span>
        <span class="h-subgroup-name">📄 ${esc(_l3Text(l3) || l3)}</span>
        <span class="cell-dim" style="font-size:10px">${arr.length}只${_av3 != null ? ` · 均分 <b>${_av3}</b>` : ""}${_lu3 ? ` · 涨停${_lu3}` : ""}</span>
        ${_d3 ? `<span class="h-subgroup-desc" title="${esc(l3 + "：" + _d3)}">${esc(_d3)}</span>` : ""}
      </td></tr>` + arr.map(s => { s._l3g = _id; return hunterRow(s, gk); }).join("");
        };
        const _sortedL3 = [..._l3Buckets.entries()]
          .sort((a, b) => (b[1].length - a[1].length) || a[0].localeCompare(b[0]));
        return head + _sortedL3.map(_l3Block).join("")
          + (_l3Loose.length
              ? `<tr class="h-subgroup-head h-l3-sub"><td colspan="18">
        <span class="h-subgroup-name">📄 未分到三级</span>
        <span class="cell-dim" style="font-size:10px">${_l3Loose.length}只</span></td></tr>`
                + _l3Loose.map(s => hunterRow(s, gk)).join("")
              : "");
      }
      gs.forEach(s => { s._l3g = ""; });
      return head + gs.map(s => hunterRow(s, gk)).join("");
    }).join("");
    // 收起板块：不生成行（只登记构建闭包），展开时再填 —— 见 HUNTER_ROW_BUILDERS 注释。
    // （此处 `_open` 还没声明；直接查集合，与下方 `const _open = hunterOpenSectors.has(category)` 同义。）
    const stockRows = hunterOpenSectors.has(category) ? _buildStockRows() : "";
    HUNTER_ROW_BUILDERS.set(category, _buildStockRows);
    const gTotal = groupKeys.length;
    const pageInfo = gTotal > PAGE
      ? `<div class="h-pager"><button class="mini-btn" onclick="hunterPage('${esc(category)}',-1)" ${gStart===0?'disabled':''}>←</button>
         ${gStart + 1}-${Math.min(gStart + PAGE, gTotal)}/${gTotal} 子分组（${allStocks.length}只）
         <button class="mini-btn" onclick="hunterPage('${esc(category)}',1)" ${gStart + PAGE >= gTotal ? 'disabled' : ''}>→</button></div>` : "";

    // 2026-12-04 owner：有三级概念就加一个「三级概念」子页（所有板块通用）。
    const _hwCatX = category === "华为产业链" || HW_SECOND_LEVEL.has(category);
    const _hierBX = HIER_L2[category] ? category : hierBoardOfCat(category);
    const _secondOf = c => {
      if (category === "半导体") {
        const s2 = semiSecond(c);
        return (s2 && c !== s2 && c.includes("-")) ? s2 : "";
      }
      if (_hwCatX) {
        const s2 = hwSecond(c);
        return (s2 && c !== s2 && c.includes("-")) ? s2 : "";
      }
      if (_hierBX) {
        const s2 = hierSecond(_hierBX, c);
        return (s2 && c !== s2) ? s2 : "";
      }
      return "";
    };
    const _l3Map = {};
    for (const s of allStocks) {
      const seen = new Set();
      for (const c of (s.concepts || [])) {
        const l2 = _secondOf(c);
        if (!l2) continue;
        const k = l2 + "|" + c;
        if (seen.has(k)) continue;
        seen.add(k);
        const e = _l3Map[k] || (_l3Map[k] = { l2, l3: c, codes: new Set(),
          score: 0, n: 0, build: 0, bn: 0 });
        e.codes.add(s.code);
        e.score += Number(s.score || 0); e.n++;
        if (typeof s.build_score === "number") { e.build += s.build_score; e.bn++; }
      }
    }
    const _l3Rows = Object.values(_l3Map).map(e => ({
      l2: e.l2, l3: e.l3, count: e.codes.size,
      avg: e.n ? e.score / e.n : 0, bavg: e.bn ? e.build / e.bn : null,
    })).sort((a, b) => (b.avg - a.avg) || a.l3.localeCompare(b.l3));
    const _l3ByL2 = {};
    for (const x of _l3Rows) (_l3ByL2[x.l2] = _l3ByL2[x.l2] || []).push(x);
    const _isHier = category === "半导体" || _hwCatX || !!_hierBX;
    const _l3Html = _l3Rows.length ? `<div class="h-l3-grid">${Object.keys(_l3ByL2).map(l2 => `
      <div class="h-l3-group">
        <div class="h-l3-head">${esc(l2)} <span class="cell-dim">${_l3ByL2[l2].length} 个三级</span></div>
        ${_l3ByL2[l2].map(x => `<div class="h-l3-card" title="${esc(x.l3)}">
          <b>${esc(_l3Text(x.l3) || x.l3)}</b>
          <span class="cell-dim">${x.count}只 · D均分 ${fmt(x.avg, 1)}`
            + (x.bavg != null ? ` · 建仓均分 ${fmt(x.bavg, 1)}` : "") + `</span>
        </div>`).join("")}
      </div>`).join("")}</div>` : "";

    const rank = i + 1;
    const medal = rank === 1 ? "🥇" : rank === 2 ? "🥈" : rank === 3 ? "🥉" : "";
    const scoreVal = r["平均分"] || 0;
    const scorePct = Math.min(100, Math.max(0, scoreVal));
    const scoreCls = scoreVal >= 70 ? "h-hot" : scoreVal >= 40 ? "h-warm" : "h-cool";
    const barW = Math.max(2, scorePct);

    const heatVal = r["热度"] != null ? r["热度"] : 0;
    const heatBarW = Math.max(2, Math.min(100, heatVal));

    // 板块内 D 维度「突出项」（2026-10-18 owner：每个板块打出分后要显示哪些 D 项突出）。
    // 数据 = 每只票的 `dims`（概念 D1~D12 的**非零项**）；板块均分就是这些分的平均。
    // 排序：先按**贡献总分**（对均分影响最大），再按命中只数（广度），取前 3。
    const _dimHits = {}, _dimPts = {};
    let _hasAnyDims = false;
    for (const _s of stocks) {
      const _dm = _s.dims || {};
      const _ks = Object.keys(_dm);
      if (_ks.length) _hasAnyDims = true;
      for (const _k of _ks) {
        const _v = Number(_dm[_k]) || 0;
        _dimHits[_k] = (_dimHits[_k] || 0) + 1;
        _dimPts[_k] = (_dimPts[_k] || 0) + _v;
      }
    }
    const _dimTot = Math.max(1, stocks.length);
    const dimTop = Object.keys(_dimHits)
      .sort((a, b) => (_dimPts[b] - _dimPts[a]) || (_dimHits[b] - _dimHits[a])
        || a.localeCompare(b))
      .slice(0, 3)
      .map(k => ({ k, n: _dimHits[k], pts: _dimPts[k], name: DIM_NAME[k] || k }));
    const dimChips = dimTop.map(x =>
      `<span class="h-dim-chip" title="${esc(x.name)} · ${x.n} 只命中（${Math.round(x.n / _dimTot * 100)}%）`
      + ` · 合计 ${x.pts} 分">${esc(x.k)} <b>×${x.n}</b><i>${x.pts}分</i></span>`).join("");

    // 2026-10-18 owner：「选股猎手的显示方式和市场风向标风格保持一致」——
    // 板块汇总从"全宽横条"改成**方格卡**（同 .beacon-grid 视觉），点格子跨整行展开个股明细。
    // 前 10 名红色、其余绿色（summary_rows 由后端按平均分降序 ⇒ i<10 即前10）。
    const _open = hunterOpenSectors.has(category);
    const _rankCls = i < 10 ? " beacon-top" : " beacon-rest";
    return `<div class="card hunter-tile${_rankCls}${_open ? " open" : ""}" id="hunterCard_${i}" data-category="${esc(category)}">
      <div class="hunter-tile-head" onclick="toggleSectorExpand(this,'${esc(category)}')" title="点击展开/收起个股明细">
        <div class="hunter-line1">
          <span class="bk-arrow" id="hunterArrow_${i}">${_open ? "▾" : "▸"}</span>
          <span class="hunter-rank">${medal || rank}</span>
          <b class="hunter-name">${esc(category)}</b>
          <a href="#" class="hunter-link" onclick="event.stopPropagation();showSectorHistory('${esc(category)}');return false;"
             title="查看板块历史情况">🔗</a>
          <span class="hunter-score ${scoreCls}">${fmt(scoreVal, 1)}<span class="hunter-score-unit">分</span></span>
        </div>
        <div class="h-bar-track"><div class="h-bar-fill ${scoreCls}" style="width:${barW}%"></div></div>
        <div class="hunter-meta">
          ${firstLevelCount}个细分 · ${r["股票数"]||(ss[category]||[]).length||0}只
          ${d5Hits > 0 ? ` · <b class="up">D5×${d5Hits}</b>` : ""}
          ${d6Hits > 0 ? ` · <b class="warn">D6×${d6Hits}</b>` : ""}
          · 涨停 <b>${r["涨停数"]||0}</b>
          ${(() => {
            // 2026-12-01 owner：「每个板块的汇总显示平均的涨幅」。
            // 后端按**涨幅有效**的成分股等权平均下发（缺数据的票不参与，避免被 0 拖低）；
            // 历史视图没有实时价 ⇒ 显示 —，不伪造 0.00%。
            const _avg = r["平均涨幅"];
            if (_avg == null || isNaN(Number(_avg))) {
              return ' · <span class="cell-dim" title="板块内涨幅有效成分股的等权平均（扫描时快照；历史视图无实时价）">均涨 —</span>';
            }
            const v = Number(_avg);
            const cls = v > 0.005 ? "up" : v < -0.005 ? "down" : "cell-dim";
            return ` · <span class="${cls}" title="板块内 ${Number(r["涨幅样本"] || 0)} 只涨幅有效成分股的等权平均（扫描时快照）">均涨 <b>${v >= 0 ? "+" : ""}${v.toFixed(2)}%</b></span>`;
          })()}
        </div>
        ${(() => {
          const ts = r["top_subs"] || [];
          if (!ts.length) return "";
          return `<div class="hunter-subs" title="当日该板块排名前三的二级概念（按细分平均分）">`
            + `<span class="cell-dim" style="font-size:10px">二级前三</span>`
            + ts.map((x, i) => `<span class="hunter-sub-chip" title="${esc(x.name)} · ${x.n} 只 · 涨停 ${x.lu}">`
                + `<i>${i + 1}</i>${esc(x.name)} <b>${fmt(x.avg, 1)}</b></span>`).join("")
            + `</div>`;
        })()}
        <div class="hunter-dims" title="本板块最突出的 D 维度（按贡献总分降序；悬停看命中只数与占比）">
          ${dimChips || (_hasAnyDims
            ? '<span class="cell-dim" style="font-size:10px">无 D 命中</span>'
            : '<span class="cell-dim" style="font-size:10px">D 明细未生成（重新运行猎手）</span>')}
        </div>
        <div class="hunter-meta2">
          ${(() => {
            const p = sectorPhase[category];
            if (!p) return '<span class="h-stage-badge cell-dim" title="尚未录入该板块的概念复盘广度（每日复盘上传后自动生成）">阶段…</span>';
            const cls = PHASE_CLS[p.phase] || "p-none";
            const tip = `${p.phase} · 今日${p.count}只 · 3日${p.delta3 >= 0 ? "+" : ""}${p.delta3} · 5日峰值${p.peak5} · 最高${p.max_board}板\n${p.reason || ""}`;
            return `<span class="h-stage-badge ${cls}" data-breadth="1" title="${esc(tip)}">${esc(p.phase)}</span>`;
          })()}
          <span class="h-trend-badge ${heatChange != null ? (heatChange > 0 ? 'h-trend-up' : heatChange < 0 ? 'h-trend-down' : 'h-trend-flat') : 'h-trend-flat'}">
            ${trendIcon || '—'} ${heatChange != null ? (heatChange>=0?'+':'')+fmt(heatChange,0) : ''}
          </span>
          <span class="mono cell-dim" style="font-size:10px" title="近几日热度">${trendSpark(trends[category]||[], 'heat', '#d29922')}</span>
          <span class="h-heat-val ${heatCls}">热度 ${heatVal > 0 ? fmt(heatVal, 0) : "—"}</span>
        </div>
        <div class="hunter-leads" title="${esc((() => {
          // 2026-11-17 owner：「在眉页部分写清楚原因」——研究定性(龙头/中军)的理由随名字悬停可见
          const _st = stocks.filter(x => x.tier_static && (x.tier === "龙头" || x.tier === "中军"));
          return _st.length ? _st.map(x => `${x.name}（${x.tier}）：${x.tier_reason || ""}`).join("\n")
                            : (r["前三强"] || "");
        })())}">${
          (() => { const _lds = stocks.filter(x => x.tier === "龙头");
                   return _lds.length
                     ? `<div style="margin-bottom:2px">${tierBadge("龙头")} <b>${_lds.map(x => esc(x.name)).join(" / ")}</b></div>`
                     : ""; })()
        }${(() => {
          // 眉页第二行：静态研究定性的 龙头/中军 名单（名字悬停看依据）
          const _st = stocks.filter(x => x.tier_static && (x.tier === "龙头" || x.tier === "中军"));
          if (!_st.length) return "";
          const _grp = ["龙头", "中军"].map(t => {
            const g = _st.filter(x => x.tier === t);
            if (!g.length) return "";
            return `${t} ${g.map(x => `<span title="${esc(x.tier_reason || "")}" style="cursor:help">${esc(x.name)}</span>`).join("、")}`;
          }).filter(Boolean).join("；");
          return `<div class="cell-dim" style="font-size:10px;line-height:1.5;margin-bottom:2px">◆ 研究定性：${_grp}</div>`;
        })()}${stocks.slice(0, 3).map(s =>
          `<span class="cell-dim">${esc(s.name)}</span><button class="mini-btn" style="font-size:9px;padding:0 4px;margin:0 2px 0 1px"
            onclick="event.stopPropagation();addToWatchlist('${esc(s.code)}','${esc(s.name)}',this)"
            title="加入建仓股池监控买点">+股池</button>`).join(" ") || esc(r["前三强"] || "—")}</div>
      </div>
      <div class="hunter-detail${_open ? " open" : ""}">
        <div class="h-expand">
          <div class="hunter-subpage" data-sub="stocks">
          ${hunterCategoryGuideHtml((h.category_guides || {})[category])}
          <div class="h-legend" title="个股名字后面的小标 = 该股所挂标签与它主营的相关度（2026-10-24 起逐板块人工核）">
            <span class="h-legend-title">标签相关度</span>
            <span class="h-legend-item"><span class="h-verdict v-核心">核心</span>概念就是它的主营业务</span>
            <span class="h-legend-item"><span class="h-verdict v-相关">相关</span>主营里的一块或明确配套</span>
            <span class="h-legend-item"><span class="h-verdict v-边缘">边缘</span>只有支线/参股/同名不同物</span>
            <span class="h-legend-item"><span class="h-verdict v-未核">未核</span>还没逐一核过（自动比对仅供参考）</span>
            <span class="h-legend-item"><span class="h-verdict v-错标">错标</span>与主营不符（已摘牌）</span>
          </div>
          ${(hunterTagsCache[category] || _buildReady) ? "" :
            `<div class="h-updating-strip cell-dim" style="font-size:11px;padding:4px 8px;background:rgba(210,153,34,.10);border-left:3px solid #d29922">
               ⏳ 正在更新：${(!_buildReady) ? "建仓符合度（判定/通过/日线阶段）" : ""}${(!_buildReady && !hunterTagsCache[category]) ? " 与 " : ""}${hunterTagsCache[category] ? "" : "技术标签"} —— 后台算完自动填上，无需操作
             </div>`}
          ${_isHier ? `<details class="hunter-l3-section" open>
            <summary class="hunter-l3-title">🧩 三级概念子页 <span class="cell-dim">${_l3Rows.length} 个三级</span>
              <span class="cell-dim" style="font-size:10px;font-weight:400">（点击展开/收起）</span></summary>
            <div class="cell-dim" style="font-size:11px;margin:2px 0 6px">按三级概念聚合（股票数、概念 D 均分、建仓均分）；同一票可属多个三级。</div>
            ${_l3Html || '<div class="cell-dim" style="font-size:11px">未识别到三级概念（当前猎手快照可能是旧层级，请重跑一次猎手）</div>'}
          </details>` : ""}
          <table><thead><tr>
            <th>代码</th><th>名称</th>
            <th class="num" title="总市值（亿元，腾讯实时快照；悬停看流通市值）。与「价」同一轮 10s 刷新；取不到显示 ⏳。⚠️ 历史 market_{date}.csv 里没有换手率可反推，只能走实时快照">市值<br><span style="font-size:9px;opacity:.6">亿</span></th>
            <th title="板块内梯队（**描述性方位标签，非信号**）：龙头=本板块当日涨幅第1；中军=其余成交额前3（资金核心）；杂毛=其余；板块<8只不标。⚠️ 实测该分层无前瞻区分度（四种定义×四个持有期≈全无差异、分半窗符号翻转、效应量远低于交易成本）⇒ 只看方位，不参与任何判定与排序。依据 doc/research/2026-10-11_板块内龙头中军杂毛_分层实验.md">梯队</th>
            <th title="与建仓信号扫描同口径（go→signal / approaching / watch_signal / weak）">判定</th>
                        <th class="num" title="概念 D1~D12 打分合计（选股猎手的原始评分，满分 47；D3/D10 未在 config 启用）。⚠️ 与左边「得分」不是一回事：那个是建仓综合得分 0~100。下方小字＝命中的维度与分数。&#10;D1 强势形态且新高 8 · D2 强势形态 6 · D4 首板资金池 3 · D5 潜在突破10日 2 · D6 潜在突破5日 1 · D7 持续性(二板+) 5 · D8 情绪分数(一字板) 6 · D9 活跃程度(近10日有涨停) 3 · D11 刚站上5日线 2 · D12 趋势性(站上20日线) 8 · 大额(成交额≥50亿) 3">D分<br><span style="font-size:9px;opacity:.6">D1~D12</span></th>
            <th class="num" title="时机门控通过数（市场有方向/多头结构/回撤到位）">通过</th>
            <th title="日线三态（描述状态，紧挨得分/通过便于对照）：多头=MA60 近20个交易日上涨>3%；空头=MA60 近20日下跌>3%；震荡=其余（60日线走平）。⚠️ 实测(977只×2017-2026/156万股票·日)：分布 多头31%/震荡39%/空头30%；未来20日超额 多头 +0.05% ≈ 震荡 +0.03% > 空头 −0.35%(t=−3.5)，H=5/10/20 排序一致。仅作状态描述，不是买卖信号。⚠️ 得分里的阶段项**仍是旧四阶段口径**（三态映射会让得分 IC 变负）">日线阶段</th>
                                    <th class="num" title="**实时**价 + 实时涨幅（展开时取、10s 刷新；取不到显示 ⏳/—）。⚠️ 刻意不显示扫描时的旧价旧涨幅——扫描可能隔了几天，旧涨幅会严重误导">价<br><span style="font-size:9px;opacity:.6">实时涨幅</span></th>
            <th class="num" title="昨日涨幅：目标日前一交易日的日涨跌幅（收盘 / 前一日收盘 − 1）。来自本地日线缓存（非实时）；无数据显示 —">昨日涨幅</th>
            <th>技术标签</th>
            <th title="连续站上 5 日线的天数（从第一次站上那天算起；跌破即归零）。🔥 颜色越深=连续越久。盘中当日那根用实时价代入（随 10s 行情刷新）">站上5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮（当前这轮之前最近一次）连续站上 5 日线的总天数">上一轮<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="当前已连续跌破 5 日线的天数">破5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮连续跌破 5 日线的天数">上轮破线<br><span style="font-size:9px;opacity:.6">天数</span></th>
                                    ${UP30_TH}
            <th class="num" title="${BIAS5_TH_TITLE}">5日乖离<br><span style="font-size:9px;opacity:.6">(价−MA5)/MA5</span></th>
            <th title="(现价 − 365 日均线) / 365 日均线。**着色 = 风险灯**：≥ +60% 或 ≤ −45% 标红，其余绿（绿色≠看多）。原来这列是「理由」，已挪到本格 tooltip">偏离365日线<br><span style="font-size:9px;opacity:.6">风险灯</span></th>
          </tr></thead>
          <tbody class="h-sector-group" data-category="${esc(category)}">${stockRows}</tbody></table>
          ${pageInfo}
          <div class="cell-dim" style="font-size:10px;margin-top:3px">悬停技术标签看解释 · 点击方格收起
            ${hunterTagsCache[category] ? "" : ` · <b class="h-updating-foot warn">⏳ 技术标签更新中（本板块 ${(ss[category]||[]).length} 只，约 30~60 秒）</b>`}</div>
          </div>
        </div>
      </div>
    </div>`;
  }).join("");

  const breakoutCard = hunterBreakoutCard(h.date || todayStr());
  const mmRedCard = hunterMonthlyMacdCard(h.date || todayStr());

  // ── 猎手总览（2026-10-15，owner：「选股猎手完成后在头部有一个总览」）──────────────
  // 口径：**只给结论**（三个数 + 最强三块 + 两个计数），**刻意不重复下表**——下表已经把
  // 全部概念逐行列出来了，总览再堆一遍就等于没有总览（沿用 owner「要结论不要信号堆料」）。
  // GO 计数：`build_go === true`（`buildBadge` 同源判据）。**未算出时显示 ⏳ 而不是 0**——
  // `_buildReady` 为假时 `build_go` 全是 undefined，此时报 0 是撒谎。
  const _goCount = Object.keys(ss).reduce((n, k) =>
    n + ((ss[k] || []).filter(s => s && s.build_go === true).length), 0);
  const _trendNum = (v) => {                       // 与下表 trendNum 同一正则口径
    const m = String(v == null ? "" : v).match(/[+-]?\d+/);
    return m ? parseInt(m[0], 10) : null;
  };
  const _top3 = sumRows.slice()
    .sort((a, b) => (Number(b["平均分"]) || 0) - (Number(a["平均分"]) || 0)).slice(0, 3);
  const _heatUp = sumRows.filter(r => { const n = _trendNum(r["趋势"]); return n != null && n > 0; }).length;
  const _heatDn = sumRows.filter(r => { const n = _trendNum(r["趋势"]); return n != null && n < 0; }).length;
  const overviewCard = `
    <div class="card" style="margin-bottom:10px;padding:10px 14px">
      <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;align-items:baseline">
        <div style="font-size:13px">
          <span class="cell-dim">打分池</span> <b>${h.pool_size}</b> 只
          <span class="cell-dim" style="margin-left:12px">概念</span> <b>${sumRows.length}</b> 个
          <span class="cell-dim" style="margin-left:12px">GO</span>
          <b style="color:${(_buildReady && _goCount) ? "var(--green)" : "var(--text-faint)"}"
             title="建仓符合度判定为 GO 的个股数（全概念合计）">${_buildReady ? _goCount : "⏳"}</b> 只
        </div>
        <div class="cell-dim mono" style="font-size:11px">
          <span class="live-dot"></span> ${esc(h.refreshed_at || '')}
        </div>
      </div>
      <div style="margin-top:8px;font-size:12px;display:flex;gap:18px;flex-wrap:wrap;align-items:baseline">
        <span class="cell-dim">最强</span>
        ${_top3.map((r, i) => `<span title="按均分排序">
            <span class="cell-dim">${i + 1}</span>
            <b>${esc(r["板块"] || "")}</b>
            <span class="cell-dim">${Number(r["平均分"]) || 0}分 · 涨停${Number(r["涨停数"]) || 0}</span>
          </span>`).join("") || '<span class="cell-dim">—</span>'}
      </div>
      <div class="cell-dim" style="margin-top:6px;font-size:11px">
        热度 <span class="up">↑${_heatUp}</span> 个概念
        <span class="down" style="margin-left:6px">↓${_heatDn}</span>
        <span style="margin-left:14px"
          title="${_buildReady
            ? `已算出 ${h.build_n || 0} 只；其余 ${Math.max(0, (h.build_total || 0) - (h.build_n || 0))} 只无本地日线缓存 ⇒ 判定/得分列显示 “—”`
            : "建仓符合度后台计算中…"}">建仓符合度 ${h.build_n || 0}/${h.build_total || 0}${_buildReady ? "" : " ⏳"}</span>
      </div>
    </div>`;

  el.innerHTML = `
    ${overviewCard}
    ${(_buildReady && (h.build_n || 0) >= (h.build_total || 0)) ? "" : `
      <div class="cell-dim" style="font-size:11px;margin-bottom:8px;padding:5px 9px;background:rgba(210,153,34,.12);border-left:3px solid #d29922">
        ${_buildReady
          ? `ℹ️ 建仓符合度 <b>${h.build_n}/${h.build_total}</b> 只（其余无本地日线缓存 ⇒ 判定/得分/通过 显示 “—”）`
          : `⏳ <b>建仓符合度本次未算出</b>（判定/得分/通过/日线阶段 显示 ⏳）—— 点右上「🔄 刷新数据」重跑`}
      </div>`}

    ${breakoutCard}

    ${mmRedCard}

    <div class="card" style="margin-bottom:10px;padding:10px 14px">
      <div class="card-title">📐 D1~D12 打分规则
        <span class="cell-dim" style="font-weight:normal;font-size:11px">概念原始评分（满分 47 · D3/D10 未启用）· 与「得分」列的建仓综合得分 0~100 是两套口径</span>
      </div>
      <div class="d-rules-grid">${DIM_RULES.map(r => `<span class="d-rule" title="${esc(r[3])}"><b>${r[0]}</b>${r[1]}<i>${r[2]}</i></span>`).join("")}</div>
      <div class="cell-dim" style="margin-top:4px;font-size:11px">
        每个方格里的 <b>D..×N</b> = 本板块最突出的 3 个维度（按贡献总分降序；悬停看命中只数与合计分）；
        个股明细「D分」列下方小字 = 该股命中的维度与分数。
      </div>
    </div>

    <div class="cell-dim" style="font-size:11px;margin:2px 0 8px">
      <span style="color:#f85149">■</span> 前 10 名
      <span style="color:#2ea043;margin-left:6px">■</span> 其余
      <span style="margin-left:10px">共 <b>${sumRows.length}</b> 个概念 · 点击方格展开个股明细</span>
    </div>
    <div class="hunter-grid">${sumBody}</div>

    <div class="cell-dim" style="font-size:10px;margin-top:6px">数据源: stock_hunter (概念板块打分) · 点击方格展开个股明细(D5/D6异常) · 热度趋势vs前日</div>`;


  // 月线MACD翻红个股（替代原「箱体震荡个股」）：卡片刚渲染出来自动取（后台日频缓存；不点也能看到）
  _mmrApplyCollapsed();
  setTimeout(() => { try { loadMonthlyMacdRedStocks(false, h.date || todayStr()); } catch (e) { } }, 60);

  // 分页/重渲染后恢复此前展开的板块（避免跳页收起），并重填已缓存的技术标签
  if (hunterOpenSectors.size) {
    el.querySelectorAll("tbody.h-sector-group").forEach(tb => {
      const cat = tb.getAttribute("data-category");
      if (hunterOpenSectors.has(cat)) {
        const card = tb.closest && tb.closest(".hunter-tile");
        const wrap = card && card.querySelector(".hunter-detail");
        if (wrap) wrap.classList.add("open");
        if (card) {
          card.classList.add("open");
          const arw = card.querySelector(".bk-arrow");
          if (arw) arw.textContent = "▾";
        }
        applySectorTags(tb, cat);
        loadSectorTags(cat);      // 翻页后补当前页缺的 code（已缓存的跳过）
      }
    });
  }
  // 2026-10-09: **预热前几个（最大的）板块的技术标签**——否则展开那一刻才拉，冷启动先回空、
  // 要等后台算完（约 4~20s）。预热后用户展开即命中缓存。
  // 2026-10-11: 仓位结构同批预热**只取前 2 个板块**——它每只要多打一次 5min（~0.5s/只，
  // 比标签贵得多），且本机 I/O 是瓶颈；不预热也能用（展开即取）。
  try {
    const _big = Object.keys(ss).sort((a, b) => ((ss[b] || []).length - (ss[a] || []).length));
    _big.slice(0, 6).forEach(cat => { if (!hunterTagsCache[cat]) loadSectorTags(cat); });
  } catch (e) { /* 静默 */ }
}

/* ---- 持仓日线体检 ---- */
// 持仓体检加载器：后端只用已预热的图表缓存算（见 gui.load_ob_analysis），未就绪的持仓
// 会返回 pending>0 ⇒ 稍后自动重拉补全，避免冷启动时把主线程同步冻住 14s。
let _obRetryTimer = null;
async function loadOBAnalysis() {
  if (_obRetryTimer) { clearTimeout(_obRetryTimer); _obRetryTimer = null; }
  if (chartModalOpen) {                    // 弹窗打开：暂停体检重算
    _obRetryTimer = setTimeout(loadOBAnalysis, 10000);
    return null;
  }
  // 2026-12-07：体检面板只在 tab-signals。人不在这一页时 3~5s 的短轮询纯属白打
  // （client_diag 今日 244 次慢调用，p50 2s/p95 8.3s）⇒ 切页期间降到 30s 兜底，
  // 回到本页由 switchTab 立即补一拍。
  if (!_signalsTabActive()) {
    _obRetryTimer = setTimeout(loadOBAnalysis, 30000);
    return null;
  }
  try {
    const ob = await apiCall("load_ob_analysis");
    renderOB(ob || {});
    // 2026-10-13：**总是**排下一次（原来全就绪后永久停轮 ⇒ 现价/判定/标签冻结到手动刷新）。
    // 30min 判定/仓位结构未热（后台预热）→ 3s；体检后台算未回 → 5s；仅图表未热 → 12s；
    // 全就绪 → 60s 低频自刷（后端 45s TTL + 缓存路径就地覆盖 structure/price，成本极低）。
    let delay = 60000;
    // 2026-10-23：`ma_reclaim_pending`（当日均线突破时刻）同 30min 判定/结构层一样是后台预热，
    // 未热就 3s 重拉，别让它钉到 60s 才自填。
    if (ob && (ob.pending || ob.m30_pending || ob.struct_pending || ob.ma_reclaim_pending
        || ob.scan_pending)) {
      if ((ob.m30_pending || ob.struct_pending || ob.ma_reclaim_pending || ob.scan_pending)
          && !ob.pending) delay = 3000;
      else if (ob.pending) delay = 5000;
      else delay = 12000;
    }
    _obRetryTimer = setTimeout(loadOBAnalysis, delay);
    return ob;                              // 2026-10-13：供「🔄 刷新」判断成败（原来吞错无法回报）
  } catch (e) { /* 静默：体检非关键路径 */ return null; }
}

// 持仓体检 · 「🔄 刷新」（2026-10-13 owner）：**只重拉最新状态并就地重绘**，不做任何重算。
let obRefreshRunning = false;
async function refreshOBNow() {
  if (obRefreshRunning) return;
  const btn = document.getElementById("obRefreshBtn");
  obRefreshRunning = true;
  if (btn) { btn.disabled = true; btn.textContent = "⏳ 刷新中"; }
  try {
    const ob = await loadOBAnalysis();
    if (ob) {
      statusEl(`已刷新持仓体检${ob.pending ? "（后台仍在算，稍后自动补齐）" : ""}`, "ok");
    } else {
      statusEl("刷新持仓体检失败（后端未返回，详见日志）", "err");
    }
  } finally {
    obRefreshRunning = false;
    if (btn) { btn.disabled = false; btn.textContent = "🔄 刷新"; }
  }
}

let _obLast = null;      // 最近一次体检结果（多窗口看盘的选股列表用它）
function renderOB(ob) {
  if (ob && ob.stocks && ob.stocks.length) _obLast = ob;   // 多窗口看盘的选股列表用它
  if (_isScrolling()) { _deferHeavy("ob", () => renderOB(ob)); return; }
  const el = document.getElementById("obBody");
  if (!ob || !ob.stocks || !ob.stocks.length) {
    el.innerHTML = `<div class="empty">${ob && ob.pending
      ? "持仓体检生成中…（图表预热未完成，稍后自动填充）" : "无持仓体检数据"}</div>`;
    return;
  }
  const _VCLS = { high: "badge signal", watch: "badge approach", bull: "badge bear" };
  // 占总资金% 列（2026-12-09 owner）：总资金 = 现有总资金（持仓市值 + 可用现金）
  const _totCap = Number(ob.total_capital) || 0;
  const _totMv = (ob.stocks || []).reduce((a, s) => a + (s.qty && s.price ? s.qty * s.price : 0), 0);
  // 2026-12-02：列与「建仓信号扫描」对齐 —— 扫描侧字段由后端 `scan` 行提供（`_pool_rows` 同源），
  // 现价/涨幅用 10s 行情，其余列与扫描表共用同一渲染器。
  const _qmap = {};
  (state.quotes || []).forEach(q => {
    const c = String(q.code || "").split("_")[0];
    if (c) _qmap[c] = q;
  });
  const _pb = (state.payload && state.payload.position_builder) || {};
  const _condLabels = _pb.cond_labels || {};
  const rows = ob.stocks.map(s => {
    if (s.error) return `<tr><td colspan="21" class="cell-dim">${esc(s.code)}: ${esc(s.error)}</td></tr>`;
    const ob_ = s.overbought || {};
    const vd = s.verdict || {};           // 2026-10-09：30min 综合判定 {level,label,reason}
    const dv = s.divergence || {};        // 30min {type,bars_ago}（进 tooltip）
    const tf = s.top_features || {};      // 30min 顶部特征 T1–T4（进 tooltip）
    const trendTxt = s.trend === "down" ? `<b class="down">下行↘</b>`
      : s.trend === "up" ? `<b class="up">上行↗</b>` : `<span class="cell-dim">震荡→</span>`;
    const trendSrc = s.trend_src === "daily" ? ` <span class="cell-dim" style="font-size:10px">(日线)</span>` : "";
    const vCls = _VCLS[vd.level];
    const vCell = vCls ? `<span class="${vCls}">${esc(vd.label || "")}</span>`
                       : `<span class="cell-dim">${esc(vd.label || "—")}</span>`;
    const tfTip = (tf.ok && tf.fired && tf.fired.length) ? `顶部特征：${tf.fired.join("、")}` : "无顶部特征";
    const dvTip = dv.type ? `${dv.type}${dv.bars_ago != null ? `·${dv.bars_ago}根前` : ""}` : "无背离";
    /* 判定所依据的最后一根 30min bar（2026-10-28，owner 报「赛微电子低位却提示减仓/避高」）。
       ⚠️ 那条是**昨天的**信号：15:30 之后 slot 翻页、体检表改用磁盘分钟线重算，
       而磁盘 30min 缓存整体落后一天。安全契约要求**过期数据必须自己说出来**，
       所以这里把 asof 显式写进 tooltip，非当日时还加一句 ⚠。 */
    const _asof = String(s.bar_time || "");
    /* ⚠️ 基准是「此刻应有的最新根」而不是日历日（2026-10-30，见 `m30ExpectedDate`）：
       10:30 之前/周末/节假日，最新可用根本来就是上一交易日的，不该标「旧」。 */
    const _expAsOf = m30ExpectedDate();
    const _asofStale = !!_asof && _asof.slice(0, 10) < _expAsOf;
    const _asofTxt = _asof ? `判定依据：${_asof.slice(0, 16)} 那根 30min`
      + (_asofStale ? `　⚠️ 比应有的最新根（${_expAsOf}）旧（数据陈旧，结论可能已不成立）` : "")
      : "判定依据：—";
    const _obBg = ((s.tags || []).some(t => (t.label || "") === "破5日线"))
      ? "background:rgba(248,81,73,.10);" : "";
    const _base = String(s.code || "").split("_")[0];
    const _q = _qmap[_base] || {};
    const _px = (_q.price != null ? _q.price : s.price);
    const _chg = (_q.change_pct != null ? _q.change_pct : s.change_pct);
    const sc = s.scan || {};                       // 建仓表同款行（后端 _pool_rows）
    const conds = sc.conditions || {};
    const isNoData = !s.scan || sc.verdict === "insufficient_data";
    const metCount = ["t_regime", "t_trend", "t_drawdown"].filter(k => conds[k]).length;
    const metCls = metCount >= 3 ? "up" : metCount >= 2 ? "warn" : "cell-dim";
    const boxMet = !!conds["c2_box_breakout"];
    const poolBadge = (sc.pool === "auto")
      ? `<span class="badge" style="background:#2a4a5a;color:#8ad4ff" title="自动盘池（goldminer auto 侧管理）">自动</span>`
      : `<span class="badge" style="background:#3a3a3a;color:#bbb" title="人工池（superTrader manual 侧管理）">人工</span>`;
    const _score = (sc.composite_score != null && !isNaN(Number(sc.composite_score)))
      ? Number(sc.composite_score) : null;
    return `<tr ondblclick="openStockChart('${esc(s.code)}','${esc(s.name)}')" data-obrow="${esc(s.code)}" data-ma5sum="${s.ma5_prev4_sum ?? ''}" style="cursor:pointer;${_obBg}" title="双击看K线">
      <td>${focusStarHtml(s.code)}${esc(s.name)} <span class="mono cell-dim">${esc(s.code)}</span> ${vCell}</td>
      <td style="text-align:center">${poolBadge}</td>
      <td class="num" data-obmkt="${esc(s.code)}" title="总市值（亿元，随行情 10s 刷新）"><span class="cell-dim">—</span></td>
      ${dayStageCellHtml(s.structure)}
      ${ma20FlagCellHtml(s.above_ma20,
        "日线不足 20 根或未预热 —— 显示 — 而不当作「未站上」",
        s.ma20_daily ? `MA20=${s.ma20_daily}，现价=${_px}` : "")}
      <td class="num" data-obcode="${esc(s.code)}">${fmt(_px, 2)}<div style="font-size:10px">${pctHtml(_chg, "实时涨幅（随行情每 10s 刷新）")}</div></td>
      <td class="num" title="持仓市值（数量×现价）/ 总资金（现有总资金=持仓市值+可用现金）。占比 > 20% 彩色加粗（仓位集中提示）">${(() => {
        if (!s.qty || !s.price) return "—";
        const mv = s.qty * s.price;
        const p = _totCap ? mv / _totCap * 100 : null;
        const pctTxt = p == null ? "—" : (p > 20 ? `<b style="color:#d4af37;font-weight:800">${p.toFixed(1)}%</b>` : `${p.toFixed(1)}%`);
        return `${pctTxt}<div style="font-size:10px" class="cell-dim">${fmt(mv, 0)}</div>`;
      })()}</td>
      <td style="text-align:center">${boxMet ? '<span class="badge signal">🚀突破</span>' : '<span class="off">—</span>'}</td>
      <td style="max-width:200px;line-height:1.7">${(s.tags || []).filter(t => (t.label || "") !== "破5日线").map(t => tagBadge(t)).join(" ")}<span data-obma5="${esc(s.code)}"></span></td>
      ${maReclaimCellHtml(s.ma_reclaim)}
      ${condCellHtml(conds, _condLabels, isNoData, (sc.timing || {}).veto)}
      <td style="text-align:center">${ma5StreakHtml(s.ma5_streak)}</td>
      <td style="text-align:center">${ma5PrevHtml(s.ma5_streak_prev)}</td>
      <td style="text-align:center">${ma5CurBreakHtml(s.ma5_streak_break)}</td>
    <td style="text-align:center">${ma5PrevBreakHtml(s.ma5_streak_prev_break)}</td>
      ${structCellHtml(s.structure)}
      ${ma5CellHtml(s.structure)}
      ${up30CellHtml(s.up30, s.up30_prev, vd.reason || "")}
      ${chg5CellHtml(s.chg5, vd.reason || "")}
      ${bias5CellHtml(s.bias5, vd.reason || "")}
      ${dev365CellHtml(s.dev365, vd.reason || "")}
    </tr>`;
  }).join("");
  el.innerHTML = `
    <div class="card">
      <div style="font-size:11px;line-height:1.9;margin-bottom:6px" class="cell-dim">
        <b>站上5日线</b>（只看这一列）：🔥 徽标里的数字 = <b>连续站上 5 日线的天数</b>，
        <b>从这一轮第一次站上那天开始算</b>（收盘 &gt; 当日 MA5）；跌破 5 日线即归零、显示「—」。
        颜色：绿 1~2 天 · 橙 3 天 · <b style="color:var(--red)">红 ≥4 天（⚠ 历史平均 3.6 天破线，进入高发窗口）</b> ·
        深红 ≥7 天（90 分位）。数据=本地日线缓存 + <b>盘中当日那根用实时价</b>（与「现价」列同源，
        随 10s 行情刷新；收盘后以日线缓存为准）。
      </div>
      <table><thead><tr>
        <th>股票</th>
        <th title="P3-2 池分管：人工=manual侧 / 自动=auto侧">池</th>
        <th class="num" title="总市值（亿元，腾讯实时快照；悬停看流通市值）。与「价」同一轮 10s 刷新；取不到显示 —">市值<br><span style="font-size:9px;opacity:.6">亿</span></th>
        <th title="日线三态（描述状态，紧挨得分/通过便于对照）：多头=MA60 近20个交易日上涨>3%；空头=MA60 近20日下跌>3%；震荡=其余（60日线走平）。仅作状态描述，不是买卖信号">日线阶段</th>
        <th title="是否站上 20 日线（观察列，不驱动判定）。口径与「建仓信号扫描」/「选股猎手」同款：收盘价 > 20 日简单均线">20日线<br><span style="font-size:9px;opacity:.6">观察</span></th>
        <th class="num" title="实时价 + 实时涨幅（随行情每 10s 刷新）。取不到显示 — 而不是 0.00%">价<br><span style="font-size:9px;opacity:.6">涨幅</span></th>
        <th class="num" title="持仓市值（数量×现价）/ 总资金（现有总资金=持仓市值+可用现金）">占总资金<br><span style="font-size:9px;opacity:.6">%</span></th>
        <th title="突破箱体=第一优先级（与建仓信号扫描同源）">突破</th>
        <th title="与建仓扫描同口径（通道/箱体/筑底顶/背离/超买/破均线）">技术标签</th>
        <th title="**当日**刚站上 5/10/20/30/60 日线的**时刻**（与「建仓信号扫描」「异常监控池」同源同渲染）">均线突破<br><span style="font-size:9px;opacity:.6">当日·时刻</span></th>
        <th title="时机门控（与建仓信号扫描同源）：市场有方向/多头结构/回撤到位">时机条件</th>
        <th title="连续站上 5 日线的天数（从第一次站上那天算起；跌破 5 日线即归零）。🔥 颜色越深=连续越久">站上5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
        <th title="上一轮（当前这轮之前最近一次）连续站上 5 日线的总天数">上一轮<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="当前已连续跌破 5 日线的天数">破5日线<br><span style="font-size:9px;opacity:.6">天数</span></th>
      <th title="上一轮连续跌破 5 日线的天数">上轮破线<br><span style="font-size:9px;opacity:.6">天数</span></th>
        <th title="仓位结构（30min/10min，与建仓信号扫描**同一真源**，供仓位管理参考）">仓位结构</th>
        <th title="30min MA5 状态（**纯展示**）：站上/跌破 5×30min 均线，及距上次翻转几根。⚠️ 实测**无前瞻信息量** ⇒ 仅供参考，不参与任何判定">30m MA5<br><span style="font-size:9px;opacity:.6">仅展示</span></th>
        ${UP30_TH}
        ${CHG5_TH}
        <th class="num" title="${BIAS5_TH_TITLE}">5日乖离<br><span style="font-size:9px;opacity:.6">(价−MA5)/MA5</span></th>
        <th title="(现价 − 365 日均线)/365 日均线。**着色 = 风险灯**：≥ +60% 或 ≤ −45% 标红，其余绿（绿色≠看多）">偏离365日线<br><span style="font-size:9px;opacity:.6">风险灯</span></th>
      </tr></thead><tbody>${rows}</tbody></table>
      <div style="margin-top:6px;font-size:12px;line-height:1.8">
        总持仓市值 <b>${fmt(_totMv, 0)}</b> / 总资金 <b>${fmt(_totCap, 0)}</b>　=　<b style="color:var(--accent, #d4af37)">${_totCap ? (_totMv / _totCap * 100).toFixed(1) + "%" : "—"}</b>
        <span class="cell-dim" style="font-size:11px">（总资金 = 现有总资金 = 持仓市值 + 可用现金）</span>
      </div>
      <div class="cell-dim" style="font-size:10px;margin-top:4px">口径(2026-10-09)：判定=30min顶部/底背离特征综合（依据 t_io/validation/m30_top 981只×540日离线验证）· 趋势=30min三层状态机 · <b>20日线</b>=收盘价 vs 20 日简单均线（2026-10-14 新增，与建仓表/猎手表同口径；**观察列，不驱动判定**）· 双击行看K线</div>
    </div>`;
}

/* ================= 每日大盘复盘（LLM，2026-08-23 新增） ================= */
let _reviewPoll = null;
const LLM_PROVIDER_BASE = {
  deepseek: "https://api.deepseek.com",
  qwen: "https://dashscope.aliyuncs.com/compatible-mode/v1",
  openai: "https://api.openai.com/v1",
  moonshot: "https://api.moonshot.cn/v1",
  custom: "",
};

function renderMarkdown(md) {
  /* 2026-08-23: 可视化——标题层级/加粗/表格(表头+斑马纹+数字右对齐) + 一句话结论卡片 + 涨跌红绿 + 触发项琥珀 */
  if (!md) return '<div class="empty">无内容</div>';
  const inline = (t) => esc(t)
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/\*(.+?)\*/g, "<i>$1</i>")
    .replace(/`(.+?)`/g, '<code class="rv-code">$1</code>');
  const cellTd = (c, isHeader) => {
    const txt = inline(c);
    const s = String(c).trim();
    let numCls = "", style = "";
    const num = !isNaN(parseFloat(s.replace(/[%+−\-\s]/g, ""))) && s !== "";
    if (num) numCls = "num";
    if (!isHeader && /%/.test(s)) {                       // 涨跌幅：A股红涨绿跌
      const n = parseFloat(s.replace(/[%,+\s]/g, ""));
      if (!isNaN(n)) style = n > 0 ? "color:#f85149;font-weight:600" : n < 0 ? "color:#3fb950" : "";
    } else if (!isHeader && /(破MA20|破MA60|量比|铁顶|铁底|分水岭|生命线|支撑|压力)/.test(s)) {
      style = "color:#9a6200;font-weight:500";             // 关键位/触发项：深琥珀(2026-10-09 原 #d29922 淡黄难读)
    }
    return `<td${numCls ? ` class="${numCls}"` : ""}${style ? ` style="${style}"` : ""}>${txt}</td>`;
  };
  const lines = String(md).split("\n");
  const html = [];
  let tableRows = [];
  const flushTable = () => {
    if (!tableRows.length) return;
    const rows = tableRows.map((cells, i) =>
      `<tr${i === 0 ? ' class="rv-th"' : (i % 2 === 0 ? ' class="rv-alt"' : "")}>${cells.map(c => cellTd(c, i === 0)).join("")}</tr>`).join("");
    html.push(`<table class="rv-table"><tbody>${rows}</tbody></table>`);
    tableRows = [];
  };
  let conclusionPending = false;
  lines.forEach(line => {
    const t = line.trim();
    if (t.startsWith("|")) {
      const cells = t.replace(/^\||\|$/g, "").split("|").map(c => c.trim());
      if (!cells.every(c => /^[-: ]+$/.test(c))) tableRows.push(cells);
      return;
    }
    flushTable();
    if (t === "---" || /^={3,}$/.test(t)) html.push('<hr class="rv-hr">');
    else if (t.startsWith("## 0") || t.includes("一句话结论")) {
      html.push(`<h3 class="rv-h3">${inline(t.replace(/^#+\s*/, ""))}</h3>`);
      conclusionPending = true;
    }
    else if (conclusionPending && t) {                     // 一句话结论正文 → 醒目卡片
      html.push(`<div class="rv-conclusion">${inline(t)}</div>`);
      conclusionPending = false;
    }
    else if (t.startsWith("#### ")) html.push(`<h5 class="rv-h5">${inline(t.slice(5))}</h5>`);
    else if (t.startsWith("### ")) html.push(`<h4 class="rv-h4">${inline(t.slice(4))}</h4>`);
    else if (t.startsWith("## ")) html.push(`<h3 class="rv-h3">${inline(t.slice(3))}</h3>`);
    else if (t.startsWith("# ")) html.push(`<h2 class="rv-h2">${inline(t.slice(2))}</h2>`);
    else if (t.startsWith("- ")) html.push(`<div class="rv-li">• ${inline(t.slice(2))}</div>`);
    else if (/^\d+[\.、]/.test(t)) html.push(`<div class="rv-li">${inline(t)}</div>`);
    else if (t) html.push(`<div class="rv-p">${inline(t)}</div>`);
    else html.push('<div style="height:6px"></div>');
  });
  flushTable();
  return `<div class="rv">${html.join("\n")}</div>`;
}

/* LLM 深度复盘 → 分卡片渲染（2026-08-29）：按 ## 章节拆分为独立卡片，
   一句话结论/操作含义用醒目样式突出。
   （2026-08-31）**加粗** 即 LLM 标记的重点，直接渲染为红色高亮。 */
function renderReviewAsCards(md) {
  if (!md) return '<div class="empty">无复盘内容</div>';
  const lines = String(md).split("\n");
  const sections = [];
  let cur = { title: "", lines: [] };
  const push = () => {
    if (cur.title || cur.lines.length) sections.push({ ...cur });
    cur = { title: "", lines: [] };
  };
  lines.forEach(line => {
    const t = line.trim();
    if (/^##\s+/.test(t)) {
      push();
      cur.title = t.replace(/^##\s+/, "");
    } else {
      cur.lines.push(line);
    }
  });
  push();

  const inline = (t) => esc(t)
    .replace(/\*\*(.+?)\*\*/g, '<span class="rv-red">$1</span>')  // 加粗=重点，标红
    .replace(/\*(.+?)\*/g, "<i>$1</i>")
    .replace(/`(.+?)`/g, '<code class="rv-code">$1</code>')
    // 重点标红：结论性/风险性/操作性短语（2026-08-29 用户要求）
    .replace(/(一句话结论|操作含义|次日推演|关键位|共振结论|注意|警惕|风险|机会|突破|跌破|放量|缩量|上涨|下跌|买入|卖出|持有|减仓|加仓|支撑|压力)/g,
             '<span class="rv-red">$1</span>');

  const renderBody = (lines) => {
    const html = [];
    let tableRows = [];
    const flushTable = () => {
      if (!tableRows.length) return;
      const rows = tableRows.map((cells, i) => {
        const tds = cells.map((c, j) => {
          const txt = inline(c);
          const s = String(c).trim();
          let style = "";
          if (i > 0 && /%/.test(s)) {
            const n = parseFloat(s.replace(/[%,+\s]/g, ""));
            if (!isNaN(n)) style = n > 0 ? "color:#f85149;font-weight:600" : n < 0 ? "color:#3fb950" : "";
          }
          return `<td${i === 0 ? ' style="font-weight:700"' : ""}${style ? ` style="${style}"` : ""}>${txt}</td>`;
        }).join("");
        return `<tr${i === 0 ? ' class="rv-th"' : (i % 2 === 0 ? ' class="rv-alt"' : "")}>${tds}</tr>`;
      }).join("");
      html.push(`<table class="rv-table"><tbody>${rows}</tbody></table>`);
      tableRows = [];
    };
    lines.forEach(line => {
      const t = line.trim();
      if (t.startsWith("|")) {
        const cells = t.replace(/^\||\|$/g, "").split("|").map(c => c.trim());
        if (!cells.every(c => /^[-: ]+$/.test(c))) tableRows.push(cells);
        return;
      }
      flushTable();
      if (t === "---" || /^={3,}$/.test(t)) html.push('<hr class="rv-hr">');
      else if (t.startsWith("### ")) html.push(`<h4 class="rv-h4">${inline(t.slice(4))}</h4>`);
      else if (t.startsWith("#### ")) html.push(`<h5 class="rv-h5">${inline(t.slice(5))}</h5>`);
      else if (t.startsWith("- ")) html.push(`<div class="rv-li">• ${inline(t.slice(2))}</div>`);
      else if (/^\d+[\.、]/.test(t)) html.push(`<div class="rv-li">${inline(t)}</div>`);
      else if (t) html.push(`<div class="rv-p">${inline(t)}</div>`);
      else html.push('<div style="height:6px"></div>');
    });
    flushTable();
    return html.join("\n");
  };

  const isKey = (title) => /一句话结论|操作含义|次日推演|关键位|共振结论/.test(title);
  const cards = sections.map(sec => {
    const body = renderBody(sec.lines);
    if (!body.trim()) return "";
    const key = isKey(sec.title);
    return `<div class="card rv-sec-card ${key ? "rv-sec-key" : ""}">
      <div class="rv-sec-title">${esc(sec.title)}</div>
      <div class="rv-sec-body">${body}</div>
    </div>`;
  }).filter(Boolean);
  return cards.length ? `<div class="rv-cards-grid">${cards.join("")}</div>` : '<div class="empty">无复盘内容</div>';
}

/* ===== 复盘可视化：解析横评表→条形图、关键位表→卡片（2026-08-23） ===== */
function parseCrossTable(md) {
  const lines = String(md).split("\n");
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i].trim();
    if (l.startsWith("|") && l.includes("指数") && l.includes("当日")) {
      const rows = [];
      let j = i + 1;
      while (j < lines.length && lines[j].trim().startsWith("|")) {
        const cells = lines[j].trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());
        if (!cells.every(c => /^[-: ]+$/.test(c))) rows.push(cells);
        j++;
      }
      if (rows.length >= 2) return rows;
    }
  }
  return [];
}

function renderReviewCharts(md, meta) {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画（不丢帧）
    _ensureEcharts().then(() => renderReviewCharts(md, meta))
      .catch(e => console.error("[图表] 复盘图 echarts 加载失败：", e));
    return;
  }
  const wrap = document.getElementById("reviewChartWrap");
  if (!wrap) return;
  const rows = parseCrossTable(md);
  const crossRows = (meta && meta.cross && meta.cross.rows) || rows;
  const extra = (meta && meta.extra) || {};
  renderVibeCards(crossRows, extra);
  if (rows.length < 2) { wrap.style.display = "none"; return; }
  const header = rows[0];
  const iOf = n => header.indexOf(n);
  const iChg = iOf("当日%"), i5 = iOf("近5日%"), iPos = iOf("20日位置");
  const data = rows.slice(1).filter(r => r[0]);
  const names = data.map(r => r[0]);
  const num = (v, dflt) => { const n = parseFloat(String(v || "").replace(/[%+\s]/g, "")); return isNaN(n) ? dflt : n; };
  const chg1 = data.map(r => num(r[iChg], 0));
  const chg5 = data.map(r => num(r[i5], 0));
  const pos = data.map(r => num(r[iPos], 50));

  wrap.style.display = "";
  let chart = echInstances["reviewChart"];
  if (!chart) chart = echarts.init(document.getElementById("reviewChart"));
  echInstances["reviewChart"] = chart;
  const barColor = v => v >= 0 ? "#f85149" : "#3fb950";   // A股红涨绿跌
  chart.setOption({
    backgroundColor: "transparent",
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, backgroundColor: "#161b22", borderColor: "#30363d", textStyle: { color: "#c9d1d9", fontSize: 12 } },
    legend: { top: 0, textStyle: { color: "#8b949e" }, data: ["当日%", "近5日%"] },
    grid: { left: 82, right: 44, top: 30, bottom: 26 },
    xAxis: { type: "value", axisLabel: { color: "#8b949e", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(139,148,158,.15)" } } },
    yAxis: { type: "category", data: names, axisLabel: { color: "#8b949e", fontSize: 11 }, axisLine: { lineStyle: { color: "#30363d" } } },
    series: [
      { name: "当日%", type: "bar", barWidth: 9, data: chg1.map(v => ({ value: v, itemStyle: { color: barColor(v) } })), label: { show: true, position: "right", color: "#c9d1d9", fontSize: 10 } },
      { name: "近5日%", type: "bar", barWidth: 9, data: chg5.map(v => ({ value: v, itemStyle: { color: "rgba(255,140,90,.75)" } })), label: { show: true, position: "right", color: "#8b949e", fontSize: 10 } },
    ],
  }, true);
  chart.resize();
  renderKeyLevels(md);
}

function renderKeyLevels(md) {
  const el = document.getElementById("reviewKeyLevels");
  if (!el) return;
  const lines = String(md).split("\n");
  let inTable = false, rows = [];
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i].trim();
    if (l.startsWith("|") && l.includes("类型") && l.includes("位置")) { inTable = true; continue; }
    if (inTable && l.startsWith("|")) {
      const cells = l.replace(/^\||\|$/g, "").split("|").map(c => c.trim());
      if (!cells.every(c => /^[-: ]+$/.test(c)) && cells[0]) rows.push(cells);
    } else if (inTable && rows.length) { break; }
  }
  if (!rows.length) { el.innerHTML = ""; return; }
  const cards = rows.map(r => `<div style="flex:1;min-width:130px;padding:8px 10px;background:var(--bg-soft);border:1px solid var(--border);border-radius:6px">
    <div style="font-size:11px;color:#9a6200;font-weight:600">${esc(r[0])}</div>
    <div style="font-size:15px;font-weight:700;color:#e6edf3;margin:3px 0;font-family:var(--mono)">${esc(r[1])}</div>
    <div style="font-size:10px;color:var(--text-dim)">${esc(r[2] || "")}</div>
  </div>`).join("");
  el.innerHTML = `<div style="font-size:12px;font-weight:700;color:var(--accent);margin-bottom:6px">关键位一览</div>
    <div style="display:flex;flex-wrap:wrap;gap:8px">${cards}</div>`;
}

/* 复盘总结卡（2026-08-23）：一句话结论 + 操作含义要点，置顶醒目 */
function renderSummary(md) {
  const el = document.getElementById("reviewSummary");
  if (!el) return;
  const lines = String(md).split("\n");
  let conclusion = "", inOp = false, opPoints = [];
  for (let i = 0; i < lines.length; i++) {
    const t = lines[i].trim();
    if (/^##\s*0/.test(t) || t.includes("一句话结论")) {
      for (let j = i + 1; j < lines.length; j++) {
        const s = lines[j].trim();
        if (!s) continue;
        conclusion = s.replace(/\*\*/g, "");
        break;
      }
    }
    if (/^##\s*7/.test(t) || t.includes("操作含义")) inOp = true;
    else if (/^##\s*/.test(t)) inOp = false;
    if (inOp && t.startsWith("- ")) opPoints.push(t.slice(2).replace(/\*\*/g, ""));
  }
  let html = "";
  if (conclusion) html += `<div class="rv-summary-concl">📌 ${esc(conclusion)}</div>`;
  if (opPoints.length) html += `<div class="rv-summary-ops">${opPoints.slice(0, 4).map(p => `<div class="rv-summary-op">• ${esc(p)}</div>`).join("")}</div>`;
  el.innerHTML = html ? `<div class="rv-summary">${html}</div>` : "";
}

/* 玻璃卡可视化：指数横评 / 市场情绪 / 板块强弱（参考 Vibe-Research，2026-08-23） */
function renderVibeCards(crossRows, extra) {
  const el = document.getElementById("reviewVibe");
  if (!el) return;
  const parts = [];
  // 1) 指数横评卡（6 指数，Vibe 指数卡风格）
  if (crossRows && crossRows.length >= 2) {
    // 兼容两种格式：md解析(数组 [[h..],[r..]]) 或 meta.cross.rows(对象行 [{f:v}])
    const isArr = Array.isArray(crossRows[0]);
    const header = isArr ? crossRows[0] : Object.keys(crossRows[0]);
    const rows = isArr ? crossRows.slice(1) : crossRows;
    const iOf = n => header.indexOf(n);
    const iChg = iOf("当日%"), i5 = iOf("近5日%"), iPos = iOf("20日位置");
    const cell = (r, idx) => (Array.isArray(r) ? (idx >= 0 ? r[idx] : r[0]) : (idx >= 0 ? r[header[idx]] : r[header[0]]));
    const numV = (v, d) => { const n = parseFloat(String(v || "").replace(/[%+\s]/g, "")); return isNaN(n) ? d : n; };
    const cards = rows.filter(r => cell(r, 0)).map(r => {
      const name = cell(r, 0), price = cell(r, 1);
      const chg = numV(cell(r, iChg), 0), chg5 = numV(cell(r, i5), 0), pos = numV(cell(r, iPos), 50);
      const c = chg > 0 ? "var(--red)" : chg < 0 ? "var(--green)" : "var(--text-dim)";
      const c5 = chg5 > 0 ? "var(--red)" : chg5 < 0 ? "var(--green)" : "var(--text-dim)";
      return `<div class="rv-idx"><div class="rv-idx-name">${esc(name)}</div>
        <div class="rv-idx-price">${esc(price || "—")}</div>
        <div class="rv-idx-chg" style="color:${c}">${chg > 0 ? "+" : ""}${chg.toFixed(2)}%</div>
        <div class="rv-idx-dim">5日 <span style="color:${c5}">${chg5 > 0 ? "+" : ""}${chg5.toFixed(2)}%</span> · 20日位${pos.toFixed(0)}%</div></div>`;
    }).join("");
    parts.push(`<div class="rv-vibe-title">指数横评</div><div class="rv-idx-grid">${cards}</div>`);
  }
  // 2) 市场情绪卡
  const emo = extra.情绪 || {};
  if (Object.keys(emo).length) {
    const fmtPct = v => v == null ? "—" : (Math.round(v * 1000) / 10) + "%";
    const cells = [
      ["涨停", emo.涨停数, "var(--red)"],
      ["跌停", emo.跌停数, "var(--green)"],
      ["炸板率", emo.炸板率 != null ? fmtPct(emo.炸板率) : "—", "var(--yellow)"],
      ["情绪分S", emo.情绪分S, "var(--accent)"],
      ["题材TOP3", (emo.题材TOP3 || []).join(" / "), "var(--yellow)"],
      ["系统性风险", emo.系统性风险 ? "有" : "无", emo.系统性风险 ? "var(--red)" : "var(--green)"],
    ];
    const cards = cells.map(([k, v, color]) =>
      `<div class="rv-kpi"><div class="rv-kpi-k">${esc(k)}</div><div class="rv-kpi-v" style="${color ? "color:" + color : ""}">${esc(String(v != null ? v : "—"))}</div></div>`).join("");
    parts.push(`<div class="rv-vibe-title">市场情绪</div><div class="rv-kpi-grid">${cards}</div>`);
  }
  // 3) 板块强弱
  const sec = extra.板块 || {};
  if (sec.强势TOP5 && sec.强势TOP5.length) {
    const chip = ([n, v], hot) => `<span class="rv-chip ${hot ? "hot" : "cold"}">${esc(n)} ${v}</span>`;
    parts.push(`<div class="rv-vibe-title">板块强弱</div>
      <div><span class="rv-chip-label" style="color:var(--red)">强势</span> ${sec.强势TOP5.map(x => chip(x, true)).join(" ")}
      <span class="rv-chip-label" style="color:var(--green)">弱势</span> ${(sec.弱势BOTTOM5 || []).map(x => chip(x, false)).join(" ")}</div>`);
  }
  el.innerHTML = parts.join("");
}

async function renderDailyReview() {
  try {
    const cfg = await apiCall("get_llm_config");
    if (cfg && cfg.base_url) document.getElementById("llmBaseUrl").value = cfg.base_url || "";
    if (cfg && cfg.model) document.getElementById("llmModel").value = cfg.model || "";
    if (cfg && cfg.api_key) document.getElementById("llmApiKey").value = cfg.api_key || "";
    if (cfg && cfg.reasoning_effort) document.getElementById("llmEffort").value = cfg.reasoning_effort || "";
  } catch (e) { /* 静默 */ }
  const d = document.getElementById("reviewDate");
  if (d && !d.value) d.value = new Date().toISOString().slice(0, 10);
  refreshDailyReview();
  loadReviewHistory();
}

async function loadReviewHistory() {
  /* 历史复盘存档列表（2026-08-23） */
  try {
    const r = await apiCall("get_daily_review_list");
    const sel = document.getElementById("reviewHistory");
    if (!sel || !r || !r.dates) return;
    const current = sel.value;
    sel.innerHTML = '<option value="">历史复盘…</option>'
      + r.dates.slice().reverse().map(d => `<option value="${d}">${d}</option>`).join("");
    if (current) sel.value = current;
  } catch (e) { /* 静默 */ }
}

function loadReviewFromHistory() {
  const v = document.getElementById("reviewHistory").value;
  if (!v) return;
  document.getElementById("reviewDate").value = v;
  refreshDailyReview();
}

function toggleLlmConfig() {
  const el = document.getElementById("llmConfigCard");
  if (el) el.style.display = el.style.display === "none" ? "" : "none";
}

function copyReviewText() {
  const el = document.getElementById("reviewResult");
  if (!el || !el.innerText.trim()) { statusEl("无复盘文本可复制", "err"); return; }
  navigator.clipboard.writeText(el.innerText).then(() => statusEl("复盘文本已复制", "ok"))
    .catch(() => statusEl("复制失败，请手动选择文本", "err"));
}

/* 数据健康条（2026-08-29）：显示各数据源状态，点击展开缺失原因 */
function renderDataHealth(health) {
  const el = document.getElementById("dataHealthBar");
  if (!el) return;
  if (!health || !Object.keys(health).length) { el.innerHTML = ""; return; }
  const items = Object.entries(health).map(([k, v]) => {
    const ok = v && v.ok;
    const reason = (v && v.reason) || "";
    const icon = ok ? "✅" : "⚠️";
    const title = reason ? ` title="${esc(reason)}"` : "";
    return `<span class="dh-item ${ok ? "ok" : "warn"}"${title}>${icon} ${esc(k)}</span>`;
  }).join("");
  el.innerHTML = `<span style="color:var(--text-dim)">数据状态：</span>${items}`;
}

/* 两融余额面板（2026-08-29）：当日值 + 日变动 + 30日变动 + 近30日走势 */
function renderMarginBalance(margin) {
  const el = document.getElementById("marginBalanceBody");
  if (!el) return;
  clearPanelInstances("mb-");
  if (!margin || margin.missing) {
    el.innerHTML = `<div class="empty">两融数据缺失${margin && margin.reason ? "：" + esc(margin.reason) : ""}</div>`;
    return;
  }
  const latest = margin.latest || 0;
  const c1 = margin.change_1d || 0;
  const c30 = margin.change_30d || 0;
  const fmt = v => (v / 1e12).toFixed(2) + "万亿";
  const fmtSign = v => (v >= 0 ? "+" : "") + (v / 1e12).toFixed(3) + "万亿";
  const color1 = c1 >= 0 ? "var(--red)" : "var(--green)";
  const color30 = c30 >= 0 ? "var(--red)" : "var(--green)";
  el.innerHTML = `
    <div class="mb-kpis">
      <div class="mb-kpi"><div class="mb-k">最新余额</div><div class="mb-v">${fmt(latest)}</div></div>
      <div class="mb-kpi"><div class="mb-k">日变动</div><div class="mb-v" style="color:${color1}">${fmtSign(c1)}</div></div>
      <div class="mb-kpi"><div class="mb-k">30日变动</div><div class="mb-v" style="color:${color30}">${fmtSign(c30)}</div></div>
    </div>
    <div id="mb-chart" class="echart" style="height:180px;margin-top:8px"></div>`;
  const series = (margin.series || []).map(r => [r.date.slice(5), r.balance / 1e12]);
  if (series.length < 2) return;
  const first = series[0][1], last = series[series.length - 1][1];
  const up = last >= first;
  echRender("mb-chart", {
    backgroundColor: "transparent",
    tooltip: { trigger: "axis", backgroundColor: "#161b22", borderColor: "#30363d", textStyle: { color: "#c9d1d9", fontSize: 11 },
      formatter: p => `${p[0].axisValue}<br/>余额: ${p[0].data[1].toFixed(3)} 万亿` },
    grid: { left: 40, right: 16, top: 10, bottom: 24 },
    xAxis: { type: "category", data: series.map(r => r[0]), axisLabel: { color: "#8b949e", fontSize: 9 } },
    yAxis: { type: "value", scale: true, axisLabel: { color: "#8b949e", fontSize: 9, formatter: v => v.toFixed(2) + "万亿" }, splitLine: { lineStyle: { color: "rgba(139,148,158,.12)" } } },
    series: [{ type: "line", data: series.map(r => r[1]), smooth: true, symbol: "none",
      lineStyle: { width: 1.8, color: up ? "#f85149" : "#3fb950" },
      areaStyle: { color: up ? "rgba(248,81,73,.15)" : "rgba(63,185,80,.15)" } }],
  });
}

function providerChanged() {
  const p = document.getElementById("llmProvider").value;
  if (p in LLM_PROVIDER_BASE) document.getElementById("llmBaseUrl").value = LLM_PROVIDER_BASE[p];
}

async function saveModelConfig() {
  const base_url = document.getElementById("llmBaseUrl").value.trim();
  const model = document.getElementById("llmModel").value.trim();
  const api_key = document.getElementById("llmApiKey").value.trim();
  const effort = document.getElementById("llmEffort").value;
  if (!base_url || !model || !api_key) { statusEl("模型配置需填全 base_url / model / api_key", "err"); return; }
  const r = await apiCall("save_llm_config", base_url, model, api_key, effort);
  statusEl(r && r.ok ? "模型配置已保存" : "保存失败", r && r.ok ? "ok" : "err");
}

function showReviewError(msg) {
  /* 2026-08-23: 错误完整显示在结果区（可选中复制），status 只留短提示 */
  const st = document.getElementById("reviewStatus");
  if (st) st.textContent = "复盘失败（详见下方错误，可复制）";
  const el = document.getElementById("reviewResult");
  if (el) el.innerHTML = `<div style="color:#f85149;white-space:pre-wrap;word-break:break-all">❌ ${esc(msg || "未知错误")}</div>`;
}

async function runDailyReview() {
  const date = document.getElementById("reviewDate").value || new Date().toISOString().slice(0, 10);
  const status = document.getElementById("reviewStatus");
  status.textContent = "开始复盘…";
  try {
    const r = await apiCall("run_daily_review", date,
      document.getElementById("llmBaseUrl").value.trim(),
      document.getElementById("llmModel").value.trim(),
      document.getElementById("llmApiKey").value.trim(),
      document.getElementById("llmEffort").value);
    if (r && r.status === "error") { showReviewError(r.message || "未知错误"); return; }
    window._reviewStart = Date.now();   // 等待计时起点
    status.textContent = "复盘中（收集数据 + 调用模型）…";
    pollReviewProgress();
  } catch (e) {
    showReviewError("启动失败: " + e.message);
  }
}

async function pollReviewProgress() {
  if (_reviewPoll) return;
  const status = document.getElementById("reviewStatus");
  const el = document.getElementById("reviewResult");
  _reviewPoll = setInterval(async () => {
    try {
      const p = await apiCall("daily_review_progress");
      if (p.error) { showReviewError(p.error); clearInterval(_reviewPoll); _reviewPoll = null; return; }
      // 流式显示：数据收集阶段提示 + 模型输出过程（原始文本）
      if (p.output && el) {
        el.innerHTML = `<div style="white-space:pre-wrap;font-family:var(--mono);font-size:11px;color:var(--text);user-select:text">${esc(p.output)}</div>`;
        if (p.running) {
          const wait = Math.round((Date.now() - (window._reviewStart || Date.now())) / 1000);
          if (p.output.includes("🧠 模型思考中")) {
            status.textContent = `模型思考中…（推理模型，已 ${wait}s）`;
          } else {
            // 模型是否已开始输出：检测"正在调用模型"之后是否有内容
            const callIdx = p.output.lastIndexOf("正在调用模型");
            const modelStarted = callIdx >= 0 && p.output.length > callIdx + 60;
            if (!modelStarted) status.textContent = `模型请求已发送，等待响应…（已 ${wait}s）`;
            else status.textContent = "模型生成中…";
          }
        }
      }
      if (!p.running) {
        clearInterval(_reviewPoll); _reviewPoll = null;
        status.textContent = "复盘完成";
        await refreshDailyReview();
      }
    } catch (e) { /* 静默 */ }
  }, 800);
}

/* 面板 ECharts 实例清理（每次重渲染前释放旧的，避免复用已脱离 DOM 的实例） */
function clearPanelInstances(prefix) {
  Object.keys(echInstances).forEach(k => {
    if (k.startsWith(prefix)) {
      try { echInstances[k].dispose(); } catch (e) {}
      delete echInstances[k];
    }
  });
}

/* 涨停/跌停面板（2026-08-29）——当日比例 + 近一月走势 */
function renderZtDtPanel(emo, hist) {
  const el = document.getElementById("ztDtBody");
  if (!el) return;
  clearPanelInstances("ztd-");
  const zt = emo.涨停数, dt = emo.跌停数, zbl = emo.炸板率;
  const hasToday = zt != null || dt != null;
  const series = (hist && hist.series) || [];
  let todayHtml = "";
  if (hasToday) {
    const total = (zt || 0) + (dt || 0) || 1;
    const ztPct = Math.round((zt || 0) / total * 100);
    const zblTxt = zbl != null ? (Math.round(zbl * 1000) / 10) + "%" : "—";
    todayHtml = `<div class="ztd-today">
      <div class="ztd-stat"><span class="ztd-dot up"></span>涨停 <b>${zt != null ? zt : "—"}</b></div>
      <div class="ztd-stat"><span class="ztd-dot down"></span>跌停 <b>${dt != null ? dt : "—"}</b></div>
      <div class="ztd-stat"><span class="ztd-dot warn"></span>炸板率 <b>${zblTxt}</b></div>
      <div class="ztd-barwrap">
        <div class="ztd-bar"><div class="ztd-bar-up" style="width:${ztPct}%"></div><div class="ztd-bar-down" style="width:${100 - ztPct}%"></div></div>
        <div class="ztd-bar-label"><span>涨停 ${ztPct}%</span><span>跌停 ${100 - ztPct}%</span></div>
      </div>
    </div>`;
  }
  if (series.length < 2) {
    el.innerHTML = todayHtml + '<div class="empty">暂无近一月涨跌停历史数据</div>';
    return;
  }
  el.innerHTML = todayHtml + `<div class="ztd-sub">近一月涨停 / 跌停走势</div><div id="ztd-chart" class="echart" style="height:220px"></div>`;
  const x = series.map(r => String(r.date).slice(5));
  const zts = series.map(r => r.zt || 0);
  const dts = series.map(r => -(r.dt || 0));
  echRender("ztd-chart", {
    backgroundColor: "transparent",
    tooltip: { trigger: "axis", backgroundColor: "#161b22", borderColor: "#30363d", textStyle: { color: "#c9d1d9", fontSize: 11 } },
    legend: { top: 0, textStyle: { color: "#8b949e" }, data: ["涨停", "跌停"] },
    grid: { left: 40, right: 16, top: 26, bottom: 24 },
    xAxis: { type: "category", data: x, axisLabel: { color: "#8b949e", fontSize: 10 } },
    yAxis: { type: "value", axisLabel: { color: "#8b949e", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(139,148,158,.12)" } } },
    series: [
      { name: "涨停", type: "bar", barWidth: 7, data: zts, itemStyle: { color: "#f85149" } },
      { name: "跌停", type: "bar", barWidth: 7, data: dts, itemStyle: { color: "#3fb950" } },
    ],
  });
}

/* ===== 主线广度（2026-10-24）：概念复盘 → 每日复盘页 ===== */
function _breadthShade(v, vmax) {
  if (!v) return { bg: "", fg: "var(--text-faint)" };
  const t = Math.min(1, v / Math.max(1, vmax));
  const a = 0.10 + 0.72 * t;
  return { bg: `rgba(42,120,214,${a.toFixed(3)})`, fg: a > 0.55 ? "#ffffff" : "var(--text)" };
}

function _phaseChip(ph) {
  const cls = PHASE_CLS[ph] || "p-none";
  return `<span class="h-stage-badge ${cls}" style="font-size:11px;white-space:nowrap">${esc(ph || "—")}</span>`;
}

/* 2026-11-09 owner：点广度表的数字 → 弹层列出当天该主题/分支/板块的涨停个股。
   复用星轨图的浮层节点（_ensureStarPop/_placeStarPop）；关闭走 hideStarContribPop。 */
async function showBreadthMembers(kind, label, date, ev) {
  const el = _ensureStarPop();
  const x = (ev && ev.clientX) || 160;
  const y = (ev && ev.clientY) || 160;
  const head = `<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">`
    + `<b>${esc(label)}</b><span class="cell-dim" style="font-size:11px">${esc(date)} 涨停</span>`
    + `<span style="margin-left:auto;cursor:pointer;color:#6b7280;font-size:14px;line-height:1"`
    + ` onclick="hideStarContribPop()" title="关闭">×</span></div>`;
  el.innerHTML = head + `<div class="cell-dim" style="font-size:11px">加载中…</div>`;
  _placeStarPop(x, y);
  try {
    const r = await apiCall("get_theme_members", kind, label, date);
    if (!r || !r.available) {
      el.innerHTML = head + `<div class="cell-dim" style="font-size:11px">${esc((r && r.error) || "无数据")}</div>`;
      _placeStarPop(x, y);
      return;
    }
    const rows = (r.members || []).map(m => {
      const b = Number(m.board) || 0;
      const secs = (m.sections || []).length > 1
        ? ` <span class="cell-dim" style="font-size:10px">(${esc(m.sections.join("/"))})</span>` : "";
      return `<div style="margin:2px 0">· <b>${esc(m.name)}</b> `
        + `<span class="cell-dim">${esc(m.code)}</span>`
        + (b > 1 ? ` <span class="up" style="font-size:11px">${b}板</span>` : "") + secs + `</div>`;
    }).join("");
    el.innerHTML = head + `<div style="max-height:320px;overflow:auto;font-size:12px">`
      + (rows || `<div class="cell-dim">当天该${kind === "theme" ? "主题" : (kind === "branch" ? "分支" : "板块")}没有录入成员</div>`)
      + `</div>`
      + `<div class="cell-dim" style="font-size:10px;margin-top:4px">共 ${Number(r.count) || 0} 只 · 板块：${esc((r.sections || []).join(" / "))}</div>`;
    _placeStarPop(x, y);
  } catch (e) {
    el.innerHTML = head + `<span class="down" style="font-size:11px">取数失败：${esc(e.message || e)}</span>`;
    _placeStarPop(x, y);
  }
}

function renderBreadthTable(rows, dates, opts) {
  const _kind = (opts && opts.kind) || "section";
  const vmax = Math.max(1, ...rows.flatMap(r => (r.series || []).map(v => Number(v) || 0)));
  const head = `<tr><th style="text-align:left">${esc((opts && opts.name) || "板块")}</th>`
    + dates.map(d => `<th class="num" style="font-size:10px;font-weight:400">${esc(d.slice(5))}</th>`).join("")
    + `<th>今日</th><th>阶段</th><th class="num">3日</th><th class="num">5日峰</th></tr>`;
  const body = rows.map(r => {
    const vals = r.series || [];
    const cells = dates.map((d, i) => {
      const raw = vals[i];
      const has = raw !== null && raw !== undefined && raw !== "";
      const v = has ? Number(raw) : null;
      const s = has ? _breadthShade(v, vmax) : { bg: "", fg: "" };
      // 2026-11-09 owner：点数字 → 弹层显示当天该主题/分支/板块的涨停个股
      // ⚠️ 属性只能写一次 style：之前 `_click` 里带一个 style、模板里再带一个，
      //    浏览器只认第一个 ⇒ 底色/字号全丢（且看着像"点了没反应"）。
      const _ok = has && v;
      const _on = _ok ? ` onclick="showBreadthMembers('${_kind}','${esc(r.name)}','${esc(d)}',event)"`
        + ` title="点击查看当天涨停个股"` : "";
      return `<td class="num"${_on} style="text-align:center;font-size:11px;min-width:26px;`
        + `cursor:${_ok ? "pointer" : "default"};`
        + `${s.bg ? `background:${s.bg};` : ""}color:${s.fg}">${has ? (v || "") : ""}</td>`;
    }).join("");
    const d3 = Number(r.delta3) || 0;
    let _li = -1;
    for (let i = vals.length - 1; i >= 0; i--) {
      if (vals[i] !== null && vals[i] !== undefined && vals[i] !== "") { _li = i; break; }
    }
    const _todayOn = (_li >= 0 && Number(vals[_li]))
      ? ` onclick="showBreadthMembers('${_kind}','${esc(r.name)}','${esc(dates[_li])}',event)"`
        + ` title="点击查看涨停个股" style="cursor:pointer"`
      : "";
    return `<tr><td style="font-weight:600;white-space:nowrap">${esc(r.name)}</td>${cells}`
      + `<td class="num"${_todayOn}><b>${Number(r.count) || 0}</b></td><td>${_phaseChip(r.phase)}</td>`
      + `<td class="num cell-dim">${d3 >= 0 ? "+" : ""}${d3}</td>`
      + `<td class="num cell-dim">${Number(r.peak5) || 0}</td></tr>`;
  }).join("");
  return `<div title="横向滚动查看更早的交易日"><table class="rv-table rb-table" style="width:max-content;min-width:100%">`
    + `<thead>${head}</thead><tbody>${body}</tbody></table></div>`;
}

async function loadReviewBreadth(date) {
  const body = document.getElementById("reviewBreadthBody");
  const meta = document.getElementById("reviewBreadthMeta");
  if (!body) return;
  try {
    const r = await apiCall("get_sector_breadth", 500, date || null);
    if (!r || r.error || !((r.dates || []).length)) {
      body.innerHTML = `<div class="empty">暂无复盘广度数据。上传当日概念涨停图后运行 `
        + `<code>python scripts/daily_recap_ingest.py --file tmp/recap_YYYYMMDD.json</code> 入库。</div>`;
      if (meta) meta.textContent = (r && r.error) ? r.error : "";
      return;
    }
    const dates = (r.dates || []);
    const shrink = x => ({ ...x, series: (x.series || []).slice(-dates.length) });
    const themes = (r.themes || []).map(shrink).map(t => ({ ...t, name: t.theme }));
    const ai = (r.ai_chain || []).map(shrink).map(t => ({
      ...t, name: t.label || (t.sections || []).join("+")
    }));
    const others = (r.others || []).map(shrink).map(t => ({
      ...t, name: t.label || "-"
    }));
    const _dataSet = new Set(r.data_dates || []);
    const _miss = dates.filter(d => !_dataSet.has(d)).length;
    if (meta) meta.textContent = `截至 ${r.asof} · 数据更新 ${r.updated_at || "—"} · 共 ${dates.length} 个交易日（横向滚动看更早）`
      + (_miss ? ` · 其中 ${_miss} 天未录入（空白）` : "");
    body.innerHTML = `
      <div class="cell-dim" style="font-size:10px;margin-bottom:4px">← 横向滚动查看更早的交易日 →</div>
      <div class="cell-dim" style="font-size:11px;margin-bottom:4px">主题聚合（跨分类）</div>
      ${renderBreadthTable(themes, dates, { name: "主题", kind: "theme" })}
      <div class="cell-dim" style="font-size:11px;margin:10px 0 4px">AI链内部分支</div>
      ${renderBreadthTable(ai, dates, { name: "分支", kind: "branch" })}
      ${others.length ? `<div class="cell-dim" style="font-size:11px;margin:10px 0 4px">其他板块（按窗口总量前12）</div>
        ${renderBreadthTable(others, dates, { name: "板块", kind: "section" })}` : ""}
      <div class="cell-dim" style="font-size:10px;margin-top:6px">
        数字=当日该板块涨停家数；<b>空白=该交易日未录入复盘图（不是0）</b>；
        阶段＝首现/发酵/高潮/退潮/扩散（口径见 <code>modules/sector_phase.py</code>）。
        数据源：概念公社全天涨停复盘简图。
      </div>`;
    // 默认滚到最右（最新交易日），向左滚动看历史；首列冻结
    body.querySelectorAll('div[title="横向滚动查看更早的交易日"]').forEach(w => {
      w.scrollLeft = w.scrollWidth;
    });
  } catch (e) {
    body.innerHTML = `<div class="empty">主线广度加载失败：${esc(String(e && e.message || e))}</div>`;
  }
}

async function refreshDailyReview() {
  const date = document.getElementById("reviewDate").value || new Date().toISOString().slice(0, 10);
  const el = document.getElementById("reviewResult");
  if (!el) return;
  try {
    const r = await apiCall("get_daily_review", date);
    const hist = await apiCall("get_zt_dt_history", 30).catch(() => null);
    const margin = await apiCall("get_margin_balance", 30).catch(() => null);
    const emo = (r && r.exists && r.data && r.data.extra && r.data.extra.情绪) || {};
    const health = (r && r.exists && r.data && r.data.data_health) || {};
    renderDataHealth(health);                      // 数据健康条
    renderZtDtPanel(emo, hist);                    // 涨停/跌停面板
    renderMarginBalance(margin);                   // 两融余额面板（独立刷新，不依赖 LLM）
    loadReviewBreadth(date);                       // 主线广度（概念复盘，独立刷新）
    if (r && r.exists) {
      renderSummary(r.text);                     // 复盘总结卡（置顶）
      renderReviewCharts(r.text, r.data || {});   // 可视化（玻璃卡 + 条形图 + 关键位）
      el.innerHTML = renderReviewAsCards(r.text);  // LLM 深度复盘 → 分卡片渲染
    } else {
      const wrap = document.getElementById("reviewChartWrap");
      if (wrap) wrap.style.display = "none";
      el.innerHTML = '<div class="empty">该日期暂无复盘结果，点「开始大盘复盘」生成</div>';
    }
  } catch (e) { el.innerHTML = '<div class="empty">加载失败</div>'; }
  loadReviewHistory();
}

/* ================= 资金面（ETF 资金流向，2026-12-17 参考 lishenqi.vip/#/fund） =================
   数据：backend `load_etf_fund_panel`（core/etf_flow.py）——东财 push2 ETF 快照 + 本机逐日归档。
   后端 SWR：TTL 180s（> 本页 60s 轮询）；js_api 线程零网络。本页只在可见时轮询/重试。 */
const ETFFLOW_POLL_MS = 60000;
let efData = null;
let efScope = "stock";       // stock=股票型ETF（宽基/策略/行业主题）| all=全部ETF
let efPeriod = 22;           // 历史图显示最近 N 个归档交易日
let efMetric = "net";        // 历史图指标：net 主力净流入 | amount 总成交额 | scale 总规模
let efSort = "net";          // net | out | net5 | net10 | pct | amount | scale
let efTimer = null;
let efBusy = false;
let efRetryTimer = null;
let efRetryN = 0;

function _efActive() {
  const tab = document.getElementById("tab-fund");
  return !!(tab && tab.classList.contains("active"));
}
function _efScopeKey() { return efScope === "all" ? "all" : "stock"; }
function _efSummary() {
  if (!efData) return {};
  return (efScope === "all" ? efData.summary_all : efData.summary_stock) || {};
}
function _efCats() {
  if (!efData) return [];
  return (efScope === "all" ? efData.categories_all : efData.categories_stock) || [];
}
function _efSigned(v, d) {
  if (v == null || isNaN(Number(v))) return "—";
  const n = Number(v);
  return (n > 0 ? "+" : "") + fmt(n, d == null ? 2 : d);
}
function _efEsc(v) { return esc(String(v == null ? "" : v)); }
function _efScheduleRetry(ms) {
  if (efRetryTimer || efRetryN >= 12) return;
  efRetryTimer = setTimeout(() => {
    efRetryTimer = null;
    efRetryN++;
    if (_efActive()) loadEtfFund(false);
  }, ms || 2500);
}
function _efEnsureTimer() {
  if (!efTimer) efTimer = setInterval(etfFundTick, ETFFLOW_POLL_MS);
}
function etfFundTick() {
  if (!_efActive() || document.visibilityState === "hidden") return;
  loadEtfFund(false);
}

async function loadEtfFund(force) {
  if (efBusy) return;
  efBusy = true;
  try {
    const d = await apiCall("load_etf_fund_panel", !!force);
    if (d && d.available) {
      efData = d;
      efRetryN = 0;
      renderEtfFund();
      if (d.refreshing) _efScheduleRetry(2500);
    } else {
      if (!efData) renderEtfFundEmpty(d || {});
      else renderEtfFund();
      if (d && d.warming) _efScheduleRetry(2000);
      else if (d && d.error) {
        const el = document.getElementById("efCards");
        if (el && !efData) el.innerHTML = `<div class="empty">加载失败：${_efEsc(d.error)}</div>`;
      }
    }
  } catch (e) {
    if (!efData) renderEtfFundEmpty({ error: String((e && e.message) || e) });
  } finally {
    efBusy = false;
  }
}

function renderEtfFundEmpty(d) {
  const meta = document.getElementById("efMeta");
  if (meta) meta.textContent = (d && d.warming) ? "首次加载全市场 ETF 数据中（约 10~12 秒）…" : "";
  const cards = document.getElementById("efCards");
  if (cards) cards.innerHTML = `<div class="empty">${d && d.error ? "加载失败：" + _efEsc(d.error) : "加载中…"}</div>`;
  const rb = document.getElementById("efRankBody");
  if (rb) rb.innerHTML = '<tr><td colspan="11" class="empty">加载中…</td></tr>';
}
function setEfScope(sc) {
  if (sc !== "stock" && sc !== "all") return;
  efScope = sc;
  renderEtfFund();
}
function setEfPeriod(p) {
  efPeriod = Number(p) || 22;
  renderEtfFund();
}
function setEfMetric(m) {
  if (!["net", "amount", "scale"].includes(m)) return;
  efMetric = m;
  renderEtfFund();
}
function setEfSort(k) {
  efSort = k || "net";
  renderEfRank();
  _efSortUI();
}
function _efSortUI() {
  document.querySelectorAll("#efSortTabs button[data-efs]").forEach(b => {
    b.classList.toggle("primary", b.dataset.efs === efSort);
  });
  const bs = document.getElementById("efScopeStock"), ba = document.getElementById("efScopeAll");
  if (bs) bs.classList.toggle("primary", efScope === "stock");
  if (ba) ba.classList.toggle("primary", efScope === "all");
  document.querySelectorAll("#etf-fund button[data-efp]").forEach(b => {
    b.classList.toggle("primary", Number(b.dataset.efp) === Number(efPeriod));
  });
  document.querySelectorAll("#etf-fund button[data-efm]").forEach(b => {
    b.classList.toggle("primary", b.dataset.efm === efMetric);
  });
}

function renderEtfFund() {
  _efSortUI();
  if (!efData || !efData.available) { renderEtfFundEmpty(efData || {}); return; }
  const s = _efSummary();
  const meta = document.getElementById("efMeta");
  if (meta) {
    const bits = [`数据日 <b>${_efEsc(efData.asof || "—")}</b>`,
      `更新 ${_efEsc(efData.updated_at || "—")}`,
      `全市场 ${fmt(efData.n_funds || 0, 0)} 只（股票型 ${fmt(efData.n_stock || 0, 0)}）`,
      `每日历史已归档 ${fmt(efData.history_days || (efData.history || []).length, 0)} 日`];
    if (efData.refreshing) bits.push('<span class="warn">后台刷新中…</span>');
    else if (efData.stale) bits.push('<span class="warn">缓存（待刷新）</span>');
    if (efData.refresh_error) bits.push(`<span class="warn" title="${_efEsc(efData.refresh_error)}">刷新失败，保留上一版</span>`);
    meta.innerHTML = bits.join(" · ");
  }
  // ── 主要指标卡 ──
  const cardsEl = document.getElementById("efCards");
  if (cardsEl) {
    const card = (k, v, u, cls, sub) =>
      `<div class="ef-card"><div class="ef-k">${k}</div>`
      + `<div class="ef-v ${cls || ""}">${v}${u ? `<span class="ef-u">${u}</span>` : ""}</div>`
      + `<div class="ef-sub">${sub || ""}</div></div>`;
    const net = Number(s.net) || 0, net5 = Number(s.net5) || 0, net10 = Number(s.net10) || 0;
    cardsEl.innerHTML = [
      card("主力净流入（今日）", _efSigned(net, 2), "亿", clsOf(net), `超大单+大单 · 净流入 ${fmt(s.pos || 0, 0)} / 净流出 ${fmt(s.neg || 0, 0)} 只`),
      card("5日主力净流入", _efSigned(net5, 2), "亿", clsOf(net5), `近 5 个交易日累计`),
      card("10日主力净流入", _efSigned(net10, 2), "亿", clsOf(net10), `近 10 个交易日累计`),
      card("净流入只数", `${fmt(s.pos || 0, 0)} / ${fmt(s.n || 0, 0)}`, "只", "neutral", `上涨 ${fmt(s.up || 0, 0)} · 下跌 ${fmt(s.down || 0, 0)}`),
      card("总成交额", fmt(s.amount || 0, 2), "亿", "neutral", "当日 ETF 成交额合计"),
      card("总规模", fmt(s.scale || 0, 2), "亿", "neutral", "份额×价 合计（f20）"),
    ].join("");
  }
  drawEfChart();
  drawEfCat();
  renderEfRank();
}

function drawEfChart() {
  const box = document.getElementById("efChart");
  if (!box || !efData) return;
  const key = _efScopeKey();
  const hist = (efData.history || []).map(h => ({
    date: String(h.date || ""), ...(h[key] || {}),
  }));
  const arr = hist.slice(-efPeriod);
  const title = document.getElementById("efChartTitle");
  const sub = document.getElementById("efChartSub");
  const meta = {
    net: { title: "每日主力净流入", unit: "亿元", color: v => v == null ? "#9ca3af" : v >= 0 ? "#e8531f" : "#229652" },
    amount: { title: "每日总成交额", unit: "亿元", color: () => "#388bfd" },
    scale: { title: "每日总规模", unit: "亿元", color: () => "#d29922" },
  }[efMetric] || { title: "每日主力净流入", unit: "亿元", color: () => "#e8531f" };
  if (title) title.textContent = meta.title;
  if (sub) sub.textContent = `${efScope === "all" ? "全部ETF" : "股票型ETF"} · ${meta.unit} · 按数据日`;
  const note = document.getElementById("efChartNote");
  const totalDays = (efData.history_days || hist.length || 0);
  if (note) {
    note.innerHTML = totalDays < 2
      ? `本机逐日归档：已记录 ${totalDays} 个交易日 —— 公开接口无全市场 ETF 每日历史序列，从打开本页起逐日累积（当前为当日数据，盘中/收盘后会覆盖当日）。`
      : `本机逐日归档：已记录 ${totalDays} 个交易日（显示最近 ${arr.length} 日）；当日行在盘中/收盘后按最新快照覆盖。`;
  }
  if (!arr.length) {
    echClear("efChart");
    return;
  }
  const labels = arr.map(x => String(x.date || "").slice(5));
  const rawVals = arr.map(x => x[efMetric]);
  const vals = rawVals.map(v => (v == null || isNaN(Number(v))) ? null : Number(v));
  const isNet = efMetric === "net";
  const colors = vals.map(v => meta.color(v));
  const isLine = efMetric !== "net";
  const opt = {
    animation: false,
    grid: { left: 58, right: 18, top: 18, bottom: 26 },
    tooltip: {
      trigger: "axis", confine: true,
      backgroundColor: "rgba(255,255,255,.98)", borderColor: "#d3d9e3", borderWidth: 1,
      textStyle: { color: "#1f2937", fontSize: 12 },
      formatter: ps => {
        if (!ps || !ps.length) return "";
        const i = ps[0].dataIndex, x = arr[i] || {};
        const cls = v => Number(v) >= 0 ? "#e8531f" : "#229652";
        return `<b>${_efEsc(x.date)}</b><br>`
          + `主力净流入 <b style="color:${cls(x.net)}">${_efSigned(x.net, 2)} 亿</b>`
          + (x.net5 != null ? `<br>5日合计 ${_efSigned(x.net5, 2)} 亿` : "")
          + (x.net10 != null ? `<br>10日合计 ${_efSigned(x.net10, 2)} 亿` : "")
          + (x.amount != null ? `<br>成交额 ${fmt(x.amount, 2)} 亿` : "")
          + (x.scale != null ? `<br>总规模 ${fmt(x.scale, 2)} 亿` : "");
      },
    },
    xAxis: {
      type: "category", data: labels,
      axisTick: { show: false }, axisLine: { lineStyle: { color: "#d3d9e3" } },
      axisLabel: { color: "#6b7280", fontSize: 10, hideOverlap: true },
    },
    yAxis: {
      type: "value",
      axisLabel: { color: "#6b7280", fontSize: 10, formatter: v => `${v}亿` },
      splitLine: { lineStyle: { color: "#eef1f5" } },
    },
    series: [isLine ? {
      name: meta.title, type: "line", smooth: false, symbol: "circle", symbolSize: 4,
      data: vals.map((v, i) => ({ value: v, itemStyle: { color: colors[i] } })),
      lineStyle: { color: meta.color(0), width: 1.8 },
      areaStyle: { color: meta.color(0), opacity: 0.10 },
      connectNulls: false,
    } : {
      name: meta.title, type: "bar", barMaxWidth: 20,
      data: vals.map((v, i) => ({ value: v, itemStyle: { color: colors[i] } })),
      label: {
        show: arr.length <= 22, position: "top", fontSize: 9, color: "#6b7280",
        formatter: p => (p.value == null ? "" : _efSigned(p.value, 1)),
      },
      markLine: {
        silent: true, symbol: "none", label: { show: false },
        lineStyle: { color: "#94a3b8", type: "solid", width: 1 },
        data: [{ yAxis: 0 }],
      },
    }],
  };
  echRender("efChart", opt);
}

function drawEfCat() {
  const cats = _efCats();
  const box = document.getElementById("efCatChart");
  const body = document.getElementById("efCatBody");
  if (!box) return;
  if (!cats.length) {
    echClear("efCatChart");
    if (body) body.innerHTML = "";
    return;
  }
  const ordered = cats.slice().sort((a, b) => (Number(b.net) || 0) - (Number(a.net) || 0));
  const opt = {
    animation: false,
    grid: { left: 74, right: 70, top: 10, bottom: 22 },
    tooltip: {
      trigger: "axis", axisPointer: { type: "shadow" }, confine: true,
      backgroundColor: "rgba(255,255,255,.98)", borderColor: "#d3d9e3", borderWidth: 1,
      textStyle: { color: "#1f2937", fontSize: 12 },
      formatter: ps => {
        if (!ps || !ps.length) return "";
        const i = ps[0].dataIndex, c = ordered[i] || {};
        const cls = v => Number(v) >= 0 ? "#e8531f" : "#229652";
        return `<b>${_efEsc(c.name)}</b>（${fmt(c.n || 0, 0)} 只）<br>`
          + `今日 <b style="color:${cls(c.net)}">${_efSigned(c.net, 2)} 亿</b><br>`
          + `5日 ${_efSigned(c.net5, 2)} 亿 · 10日 ${_efSigned(c.net10, 2)} 亿<br>`
          + `成交额 ${fmt(c.amount, 2)} 亿 · 规模 ${fmt(c.scale, 2)} 亿`;
      },
    },
    xAxis: {
      type: "value",
      axisLabel: { color: "#6b7280", fontSize: 10, formatter: v => `${v}亿` },
      splitLine: { lineStyle: { color: "#eef1f5" } },
    },
    yAxis: {
      type: "category", inverse: true, data: ordered.map(c => c.name),
      axisTick: { show: false }, axisLine: { lineStyle: { color: "#d3d9e3" } },
      axisLabel: { color: "#1f2937", fontSize: 11 },
    },
    series: [{
      type: "bar", barMaxWidth: 18,
      data: ordered.map(c => ({
        value: Number(c.net) || 0,
        itemStyle: { color: (Number(c.net) || 0) >= 0 ? "#e8531f" : "#229652" },
      })),
      label: {
        show: true, position: "right", fontSize: 10, color: "#6b7280",
        formatter: p => _efSigned(p.value, 1) + "亿",
      },
    }],
  };
  echRender("efCatChart", opt);
  if (body) {
    body.innerHTML = `<table><thead><tr><th>分类</th><th class="num">只数</th><th class="num">今日净流入(亿)</th>`
      + `<th class="num">5日(亿)</th><th class="num">10日(亿)</th><th class="num">成交额(亿)</th><th class="num">规模(亿)</th></tr></thead><tbody>`
      + ordered.map(c => `<tr><td>${_efEsc(c.name)}</td><td class="num">${fmt(c.n, 0)}</td>`
        + `<td class="num ${clsOf(c.net)}">${_efSigned(c.net, 2)}</td>`
        + `<td class="num ${clsOf(c.net5)}">${_efSigned(c.net5, 2)}</td>`
        + `<td class="num ${clsOf(c.net10)}">${_efSigned(c.net10, 2)}</td>`
        + `<td class="num cell-dim">${fmt(c.amount, 2)}</td>`
        + `<td class="num cell-dim">${fmt(c.scale, 2)}</td></tr>`).join("")
      + `</tbody></table>`;
  }
}

function renderEfRank() {
  const body = document.getElementById("efRankBody");
  if (!body) return;
  if (!efData || !efData.available) {
    body.innerHTML = '<tr><td colspan="11" class="empty">暂无数据</td></tr>';
    return;
  }
  const q = String((document.getElementById("efSearch") || {}).value || "").trim().toLowerCase();
  let rows = (efData.rows || []).slice();
  if (efScope === "stock") rows = rows.filter(r => ["宽基", "策略", "行业主题"].includes(r.cat));
  if (q) rows = rows.filter(r => String(r.code || "").toLowerCase().includes(q)
    || String(r.name || "").toLowerCase().includes(q));
  const key = efSort, num = k => Number(k) || 0;
  if (key === "out") rows.sort((a, b) => num(a.net) - num(b.net));
  else if (key === "net") rows.sort((a, b) => num(b.net) - num(a.net));
  else if (key === "net5") rows.sort((a, b) => num(b.net5) - num(a.net5));
  else if (key === "net10") rows.sort((a, b) => num(b.net10) - num(a.net10));
  else if (key === "pct") rows.sort((a, b) => num(b.pct) - num(a.pct));
  else if (key === "amount") rows.sort((a, b) => num(b.amount) - num(a.amount));
  else if (key === "scale") rows.sort((a, b) => num(b.scale) - num(a.scale));
  const shown = rows.slice(0, 150);
  const sub = document.getElementById("efRankSub");
  if (sub) {
    const labels = { net: "按今日主力净流入降序", out: "按今日主力净流出从多到少", net5: "按5日净额降序",
      net10: "按10日净额降序", pct: "按当日涨跌幅降序", amount: "按成交额降序", scale: "按规模降序" };
    sub.textContent = `${labels[key] || ""} · ${efScope === "all" ? "全部ETF" : "股票型ETF"} · 命中 ${rows.length} 只（显示前 ${shown.length}）`;
  }
  if (!shown.length) {
    body.innerHTML = '<tr><td colspan="11" class="empty">无匹配的 ETF</td></tr>';
    return;
  }
  const pctCell = v => {
    const n = Number(v);
    if (v == null || isNaN(n)) return "—";
    return `<span class="${clsOf(n)}">${n > 0 ? "+" : ""}${fmt(n, 2)}%</span>`;
  };
  const netCell = v => `<span class="${clsOf(v)}">${_efSigned(v, 2)}</span>`;
  body.innerHTML = shown.map((r, i) => {
    const code = _efEsc(r.code), name = _efEsc(r.name);
    return `<tr>
      <td class="cell-dim">${i + 1}</td>
      <td><a class="ef-rank-name" href="javascript:void(0)"
             onclick="openStockChart('${code}','${name.replace(/'/g, "&#39;")}')"
             title="点击打开 K 线图">${name}</a>
          <span class="mono cell-dim" style="font-size:10px">${code}</span></td>
      <td><span class="ef-cat-tag">${_efEsc(r.cat || "—")}</span></td>
      <td class="num">${fmt(r.price, 3)}</td>
      <td class="num">${pctCell(r.pct)}</td>
      <td class="num"><b>${netCell(r.net)}</b></td>
      <td class="num ${clsOf(r.net_pct)}">${r.net_pct == null ? "—" : (Number(r.net_pct) > 0 ? "+" : "") + fmt(r.net_pct, 2) + "%"}</td>
      <td class="num">${netCell(r.net5)}</td>
      <td class="num">${netCell(r.net10)}</td>
      <td class="num cell-dim">${fmt(r.amount, 2)}</td>
      <td class="num cell-dim">${fmt(r.scale, 2)}</td>
    </tr>`;
  }).join("");
}

/* ================= Tab 切换 ================= */
function switchTab(tab) {
  document.querySelectorAll(".tab-page").forEach(p => p.classList.remove("active"));
  document.querySelectorAll(".sidebar-item").forEach(s => s.classList.remove("active"));
  const page = document.getElementById("tab-" + tab);
  const sideItem = document.querySelector(`.sidebar-item[data-tab="${tab}"]`);
  if (page) page.classList.add("active");
  if (sideItem) sideItem.classList.add("active");
  // 延迟 resize 让 tab 的 display:block 先生效。
  // ⚠️ 两张"按需绘制"的图也必须在**这个延迟里**重画，不能同步调用 —— 本函数前脚才加上
  //    `.active`，同一 tick 里量 clientWidth 仍是 0（`display:none` 时宽高都是 0），
  //    同步调用必然拿 0 尺寸、画不出来（2026-10-15 实测：盘中状态成交额图停在"容器尺寸为 0"）。
  setTimeout(() => {
    resizeAllEch();
    if (tab === "hunter") {
      loadSectorStars(); loadSectorMaBreadth();
      // 2026-10-23 owner：「打开选股猎手里面的箱体突破怎么没有了」——
      // `#hunterBody` 的初始内容是 index.html 里那句静态提示，**只有跑过 `load_hunter` 才会被
      // renderHunter 覆盖**；而"切到猎手页不自动跑扫描"（owner 需求6）⇒ 首次进页根本没渲染过，
      // 连带「🚀 突破箱体」这张独立卡片也不见了。这里在缺卡片时补渲染一次空态（含该卡片）。
      if (!document.getElementById("hunterBreakoutBody")) renderHunter(window._hunterData || null);
    }
    if (tab === "fund") {
      ["efChart", "efCatChart"].forEach(id => {
        try { const inst = echInstances[id]; if (inst) inst.resize(); } catch (e) { }
      });
    }
    if (tab === "signals") {
      _turnoverSizeRetryN = 0; drawTurnoverHist();
      // P1-4③：tab 不可见期间 renderPB/renderLive 只存了 state ⇒ 切回按最新 state 补画一帧
      try { if (window._pbLastPayload) renderPB(window._pbLastPayload); } catch (e) { }
      try { const _lf = window._lastLiveFrame; if (_lf) renderLive(_lf.live, _lf.isToday); } catch (e) { }
      // 切回本页时补一次异常监控池（内部有 TTL 节流：60s 内刚拉过就只刷行情，
      // 有「均线突破」pending 时 15s 重拉）。它不在 10s live 轮询里，别指望自动回来。
      loadAbnormalPool();
      loadShelterPool();
      if (ma365Inst) { try { ma365Inst.resize(); } catch (e) { } }
      if (ma20Inst) { try { ma20Inst.resize(); } catch (e) { } }
      if (sentInst) { try { sentInst.resize(); } catch (e) { } }
  if (sentBreadthInst) { try { sentBreadthInst.resize(); } catch (e) { } }
  if (sentCompositeInst) { try { sentCompositeInst.resize(); } catch (e) { } }
      // 市场情绪（日频、只读本地缓存）：首次进页拉一次；已有数据就地重画
      if (!sentData) loadMarketSentiment();
      else renderMarketSentiment(sentData);
      // 首次进 tab 才拉（默认在总览页，别让 5500 个日线缓存的解析和首屏抢 CPU）；
      // 已有数据则就地重画（节点若被重建过，renderMa365 / renderMa20Breadth 会自行重建实例）。
      if (!ma365Data || ma365DataRange !== ma365Range) loadMa365Breadth();
      else { renderMa365(ma365Data); renderMa20Breadth(ma365Data); }
    }
  }, 80);
  // 2026-10-10: 切到选股猎手不再自动跑扫描（owner 需求6）——一律点「▶ 运行今日数据」触发。
  // 切到每日复盘：懒加载模型配置 + 已有复盘
  if (tab === "archive") renderDailyReview();
  // 图表分析：交割单台账懒加载（未导入过则只显示「点导入」提示，不弹窗）
  if (tab === "charts") loadTradeHistory();
  // 资金面（2026-12-17）：首次进页/切回立即拉；后端 SWR 缓存直返，后台按 TTL 刷新
  if (tab === "fund") { _efEnsureTimer(); loadEtfFund(false); }
  // P4-3 切到自动盘：加载 t_io/bridge 状态 + 每日选股记录
  if (tab === "auto") {
    loadAutoStatus();
    loadMarketStyleRotator(false);                              // 市场风格轮动器（日频指标 + 盘中实时叠加）
    loadOscDay(true);                                           // 每日选股记录（日期跟随全局选中日，强制刷新）
    if (state.autoLedger) renderAutoLedger(state.autoLedger);   // 已有数据先渲染，避免空白
    // 2026-10-24：逐股盈亏账单已挪进本页 ⇒ 切进来立刻拉一次（后端 120s 缓存，便宜），
    // 不然要等下面 10s 的 auto 轮询才出表
    loadAutoPnl();
  }
}

/* ===== 侧栏盈亏汇总折叠（2026-11-14 owner）=====
   手动盘 + 自动盘的盈利汇总**默认收起**（只留「盈亏汇总」标题），点标题展开/收起，
   状态存 localStorage（键 superTrader.sumCollapsed）。 */
const SUM_LS_KEY = "superTrader.sumCollapsed";

function sumDefaultCollapsed(stored) {
  // 没存过 ⇒ 默认收起（true）；存过 "0" ⇒ 用户已展开（false）
  return stored !== "0";
}
function _sumApply(collapsed) {
  const rows = document.getElementById("sumRows");
  const arrow = document.getElementById("sumToggleArrow");
  if (rows) rows.style.display = collapsed ? "none" : "";
  if (arrow) arrow.textContent = collapsed ? "▸" : "▾";
}
function initSidebarSummary() {
  let stored = null;
  try { stored = localStorage.getItem(SUM_LS_KEY); } catch (e) { /* 隐私模式 */ }
  _sumApply(sumDefaultCollapsed(stored));
}
function toggleSidebarSummary() {
  const rows = document.getElementById("sumRows");
  if (!rows) return;
  const collapsed = rows.style.display === "none";
  _sumApply(!collapsed);   // 当前收起 ⇒ 展开；当前展开 ⇒ 收起
  try { localStorage.setItem(SUM_LS_KEY, collapsed ? "0" : "1"); } catch (e) { /* 忽略 */ }
}

/* ================= 侧栏汇总 ================= */
let portfolioCfg = { accounts: {}, realized_loss: {} };  // 独立配置文件

function updateSidebarSummary(quotes) {
  if (!quotes || !quotes.length) return;
  let tv = 0, tc = 0, trl = 0, totalCap = 0, dayPnl = 0, dayN = 0;
  const accounts = portfolioCfg.accounts || {};
  const rl = portfolioCfg.realized_loss || {};
  // 2026-11-02：已实现优先用 `realized_pnl`（**有符号**、覆盖已清仓的全部代码，来自交割单台账）；
  // 旧 `realized_loss` 只对"当前持仓"逐票累加，清仓票的亏损根本进不来（这就是"总实亏 0"的根因）。
  const rpnl = portfolioCfg.realized_pnl || {};
  const _rpKeys = Object.keys(rpnl);
  let realizedSigned = null;
  if (_rpKeys.length) realizedSigned = _rpKeys.reduce((a2, k) => a2 + (Number(rpnl[k]) || 0), 0);
  quotes.forEach(x => {
    const qty = x.qty || 0;
    if (x.price && x.cost) {
      tv += x.price * qty;
      tc += x.cost * qty;
    }
    // 2026-11-02 owner：「GUI 没有显示当日盈亏」——
    // 口径 = Σ 持仓数量 ×（现价 − 昨收）；只算 qty>0 且两个价都有的条目，
    // 缺昨收的（离线回退/新股）不计入，避免把"没数据"算成 0。
    if (qty > 0 && Number(x.price) > 0 && Number(x.pre_close) > 0) {
      dayPnl += qty * (Number(x.price) - Number(x.pre_close));
      dayN++;
    }
    trl += rl[x.code] || 0;
  });
  Object.values(accounts).forEach(a => {
    if (a && a.paper) return;   // 2026-10-10: 手动盘=非 paper 账户（自动盘另列）
    // 2026-11-02：总资金 = **历史投入本金**。优先 principal / deposits 之和（本金不随盈亏漂移），
    // 都没有才退回旧的 total_capital（那是某次券商截图的"总资产"，会把盈亏算进去）。
    if (a && a.principal != null) totalCap += Number(a.principal) || 0;
    else if (a && Array.isArray(a.deposits) && a.deposits.length)
      totalCap += a.deposits.reduce((s2, d) => s2 + (Number(d && d.amount) || 0), 0);
    else totalCap += (a.total_capital || 0);
  });
  const pnl = tv - tc;
  // 2026-11-02 owner：「总资金是我初始时的资金（已亏损），还要显示现有总资金」——
  // 总资金 = 本金（上）；现有总资金 = 持仓市值 + 各账户可用（非 paper）之和（本行）。
  let cash = 0;
  Object.values(accounts).forEach(a => {
    if (!a || a.paper) return;
    cash += Number(a.available || 0) || 0;
  });
  const assets = tv + cash;
  document.getElementById("sumValue").textContent = tv ? fmt(tv, 0) : "—";
  document.getElementById("sumCapital").textContent = totalCap ? fmt(totalCap, 0) : "未设置";
  const _asEl = document.getElementById("sumAssets");
  if (_asEl) {
    _asEl.textContent = assets ? fmt(assets, 0) : "—";
    _asEl.title = `现有总资金 = 持仓市值 ${fmt(tv, 0)} + 可用资金 ${fmt(cash, 0)}`
      + (totalCap ? `
累计盈亏（相对本金） ${(assets - totalCap) >= 0 ? "+" : ""}${fmt(assets - totalCap, 0)}` : "");
  }
  const _dp = document.getElementById("sumDayPnl");
  if (_dp) {
    if (dayN > 0) {
      _dp.innerHTML = `<span class="${clsOf(dayPnl)}">${dayPnl >= 0 ? "+" : ""}${fmt(dayPnl, 0)}</span>`;
      _dp.title = `当日盈亏 = Σ 持仓数量 ×（现价 − 昨收），${dayN} 只参与（不含当日已实现/新股缺昨收）`;
    } else { _dp.textContent = "—"; _dp.title = "无昨收数据（离线回退，或今日无持仓行情）"; }
  }
  const _posBase = assets || totalCap;
  document.getElementById("sumPos").textContent = _posBase ? Math.round(tv / _posBase * 100) + "%" : "—";
  document.getElementById("sumUnreal").innerHTML = `<span class="${clsOf(pnl)}">${pnl >= 0 ? "+" : ""}${fmt(pnl, 0)}</span>`;
  const _rlEl = document.getElementById("sumRealLoss");
  if (_rlEl) {
    if (realizedSigned != null) {
      _rlEl.innerHTML = `<span class="${clsOf(realizedSigned)}">${realizedSigned >= 0 ? "+" : ""}${fmt(realizedSigned, 0)}</span>`;
      _rlEl.title = "累计已实现盈亏（有符号，含已清仓个股；来源=t_io/state/trade_history_ledger.json）";
    } else {
      _rlEl.innerHTML = trl ? `<span class="${trl > 0 ? 'down' : 'neutral'}">${fmt(trl, 0)}</span>` : `<span class="neutral">0</span>`;
    }
  }
}

// 侧栏「自动盘」三行（数据来自 load_auto_pnl 的 summary）
function updateSidebarAuto(summary) {
  const s = summary || {};
  const set = (id, val, cls) => {
    const el = document.getElementById(id);
    if (!el) return;
    if (val == null) { el.textContent = "—"; return; }
    el.innerHTML = cls ? `<span class="${cls}">${(val >= 0 ? "+" : "") + fmt(val, 0)}</span>` : fmt(val, 0);
  };
  set("sumAutoTotal", s.total_assets);
  set("sumAutoMv", s.market_value);
  set("sumAutoDayPnl", (s.day_pnl != null ? s.day_pnl : null), s.day_pnl != null ? clsOf(s.day_pnl) : "");
  set("sumAutoUnreal", s.unreal_pnl, clsOf(s.unreal_pnl));
  set("sumAutoReal", s.realized_pnl, clsOf(s.realized_pnl));
}

/* ================= 初始化 ================= */
let dateSelect, refreshBtn, autoPoll;
let pollTimer = null;      // 60s 盘后轮询
// 盘中轮询定时器：统一由 _startStaggered/_stopStaggered 管理（错开相位，见 startLivePoll）
const _liveTimers = {};    // name -> { kick: timeoutId, interval: intervalId }
// ⚠️ 2026-10-10 **改为「完成后才排下一次」**，这是本次卡顿修复的核心。
// 原来用 `setInterval(fn, periodMs)`，而 fn 是 async（refreshLive…）——
// setInterval **不 await**，所以只要单次耗时 > 间隔就会**并发叠加**。实测投递层单次往返
// 16-20s 时：load_console(2s 间隔) 叠 8 个、signals(5s) 叠 4 个、live/auto/buyConfirm(10s) 各叠 2 个
// ⇒ 常驻 18+ 个调用同时在飞，全挤进 pywebview 的 UI 线程队列 ⇒ 每次更慢 ⇒ 叠得更多。
// 这是**正反馈**，也是日志里"每次调用都慢、且延迟稳定停在 20s 平台"的成因。
// 改成完成后 setTimeout 排下一次：每个轮询器至多 1 个在飞，队列有界，反馈环断开。
// 代价：慢时轮询频率自然降下来（这正是我们想要的背压），不再是固定的"到点就打"。
function _startStaggered(name, fn, periodMs, offsetMs, hiddenKeep) {
  _stopStaggered(name);
  const slot = { kick: null, interval: null, stopped: false, flying: false,
                 tickFn: null, hiddenKeep: !!hiddenKeep };
  const tick = async () => {
    if (slot.stopped || slot.flying) return;   // flying 闸：回可见补拍与自排期绝不叠加
    slot.flying = true;
    try {
      // 上限保护：单次若卡死（后端挂住不返回），也必须能重新排期——否则该轮询永久停摆。
      // 取 30s：远大于正常往返，只在真挂住时兜底。
      await Promise.race([Promise.resolve(fn()), new Promise(r => setTimeout(r, 30000))]);
    } catch (e) { /* 静默：轮询失败不该打断循环 */ }
    slot.flying = false;
    if (slot.stopped) return;
    // 2026-11-23（P2-6）：页面隐藏期非告警轮询降频 ×3（10s→30s，挂机省电省桥容量）；
    // pricealert（响铃/告警音授权）传 hiddenKeep=true 保持原频；回可见由 visibilitychange 立即补拍。
    const _next = (!slot.hiddenKeep && document.hidden) ? periodMs * 3 : periodMs;
    slot.interval = setTimeout(tick, _next);   // ← 上一次跑完才排下一次
  };
  slot.tickFn = tick;
  // 先延迟 offset 再起跑：只挪相位，不改「首帧等一个周期」的原有语义
  slot.kick = setTimeout(() => {
    slot.kick = null;
    if (slot.stopped) return;
    slot.interval = setTimeout(tick, 0);
  }, offsetMs);
  _liveTimers[name] = slot;
}
function _stopStaggered(name) {
  const s = _liveTimers[name];
  if (!s) return;
  s.stopped = true;                       // 让已在飞的 tick 返回后不再自我续期
  if (s.kick) clearTimeout(s.kick);
  if (s.interval) clearTimeout(s.interval);   // 现在存的是 timeoutId（原为 intervalId）
  delete _liveTimers[name];
}

function stopPoll() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }   // 存的是 timeoutId
}
async function maybeAutoSwitchToToday() {
  // 启动时今天尚无盘后数据被挪到末尾、看板停在历史日时，一旦今天数据出现自动切回
  if (userPinnedDate) return;                 // 用户手动固定了历史日，不强切
  if (state.date === todayStr()) return;      // 已是今天
  try {
    const dates = await apiCall("available_dates");
    if (dates && dates[0] === todayStr() && state.date !== todayStr()) {
      statusEl("今日盘内数据已就绪，自动切到今天", "ok");
      userPinnedDate = false;
      await loadAndRender(todayStr(), true);  // 自动切回今天 → isToday=true → live 启动
    }
  } catch (e) { /* 静默 */ }
}
function startPoll() {
  stopPoll();
  // 同样是「完成后才排下一次」（2026-10-10，见 _startStaggered 的说明）：
  // loadAndRender 会扇出十几个接口，若 60s 到点就打、不等上次跑完，慢时会层层叠加。
  const tick = async () => {
    if (state.date) {
      try {
        // 上限保护同 _startStaggered：卡死也要能重新排期
        await Promise.race([(async () => {
          await loadAndRender(state.date, true);
          await maybeAutoSwitchToToday();
        })(), new Promise(r => setTimeout(r, 60000))]);
      } catch (e) { /* 静默 */ }
    }
    if (pollTimer !== null) pollTimer = setTimeout(tick, 60000);
  };
  pollTimer = setTimeout(tick, 60000);
}
function stopLivePoll() {
  ["live", "console", "auto", "buyConfirm", "styleRotation"].forEach(_stopStaggered);
  document.getElementById("liveTag").style.display = "none";
}
function startLivePoll() {
  stopLivePoll();
  document.getElementById("liveTag").style.display = "";
  document.getElementById("liveTag").textContent = "LIVE 10s";
  // 这几个定时器原来在同一条语句流里 setInterval，**相位完全相同** ⇒ 每 10s 所有请求在同一
  // 瞬间一起打后端（突发尖峰，pywebview 线程上是串行的）。错开相位把尖峰摊平，周期不变。
  // ⚠️ 回调**必须 return promise**，否则 _startStaggered 的「完成后才排下一次」拿不到完成信号，
  // 背压失效（2026-10-10 改非重叠轮询时踩到的坑）。
  _startStaggered("live", () => {
    if (chartModalOpen) return;        // K 线弹窗打开：暂停背后的大盘/持仓刷新
    if (state.date) return refreshLive(false);
  }, 10000, 0);
  // 价格突破提醒的事件轮询（响铃用）。**不受 chartModalOpen 影响** —— 正看 K 线时更要响。
  // P2-6：hiddenKeep=true —— 隐藏期**不降频**（响铃/告警音授权条款，见 _startStaggered 注释）。
  _startStaggered("pricealert", () => pollPriceAlerts(), 10000, 5200, true);
  // P4-3: 自动盘 10s 轮询（自动盘 tab 激活时拉取 bridge）
  _startStaggered("auto", () => {
    if (chartModalOpen) return;        // K 线弹窗打开：暂停 auto_pnl/auto_status（3~5s 重活）
    const act = document.querySelector(".sidebar-item.active");
    const t = act && act.dataset.tab;
    if (t !== "auto") return;
    // 2026-10-10: auto tab 也要流水/每日盈亏
    return Promise.all([loadAutoStatus(), loadAutoPnl()]);
  }, 10000, 2200);
  // 2026-12-20 卡死优化：市场风格轮动器是周度口径，不再跟 10s auto 拍重绘；
  // 仅在自动盘 tab 激活时每 10 分钟低频刷新（切 tab / 手动刷新仍立即拉）。
  _startStaggered("styleRotation", () => {
    if (chartModalOpen) return;
    const act = document.querySelector(".sidebar-item.active");
    if (!act || act.dataset.tab !== "auto") return;
    return loadMarketStyleRotator(false);
  }, 600000, 7500);
  // 人工确认闸（2026-10-28）：**不再单独轮询** —— 已并入 `poll_live_bundle`，
  // 跟着 10s 的 live 拍一起回来（频率不变、少一次常驻桥往返）。这里只先拉一次首屏。
  pollBuyConfirm();
}

/* ══════════ 多日指数分时（2026-11-25 owner）══════════════════════════════
   · 上证指数 / 科创50 / 创业板指 三张 pane：上=分时（每分钟收盘连线），下=量能柱；
   · 量能柱颜色 = 该分钟成交额 vs **昨日同一分钟**：红=增、绿=缩、灰=无基准；
   · 若干天连排（3/5/10 可选），天与天之间画竖虚线 + 日期标签；
   · 强实时：今日 tail 由后端 3s 缓存、前端 INTRADAY_POLL_MS=5s 轮询；
     历史只在指纹变化时下发一次（hist_sig 握手），5s 轮询实际只过今日 ~240 个点。
   数据契约见 core/intraday_multi.py（hhm=分钟右端, px1000=价×1000, amt_wan=万元）。 */
const IM_INDICES = [["sh000001", "上证指数"], ["sh000688", "科创50"],
                    ["sz399006", "创业板指"], ["sh000852", "中证1000"],
                    // 2026-12-02 owner：「界面中还是没有发现全A指数和平均股价」⇒ 默认就展示
                    ["sh880003", "A股平均股价"], ["sh880008", "全A指数"]];
// 2026-11-29 owner：「指数名字换一种醒目的颜色」⇒ 每个指数一个高对比色，标题加粗放大
const IM_COLORS = { sh000001: "#f0b90b", sh000688: "#bc8cff",
                    sz399006: "#ff7b72", sh000852: "#2dd4bf",
                    sh880003: "#79c0ff", sh880008: "#ffa657" };
const INTRADAY_POLL_MS = 3000;   // 2026-12-02：「支持实时显示」⇒ 5s → 3s（配合后端 live_px 秒级末点）
let intradayDays = 1;   // 2026-12-02 owner：「默认显示当日分时」（原来默认 5 天）
// 2026-11-25 owner：「价格纵轴必须是具体点数，用涨幅是本质错误」⇒ 纵轴=点数；
// 按日归一**只作用于量能副图**（每天按自身最大累计差铺满，单日形态最清楚）。
let _imNorm = true;
let _imWinMode = false;
let _imTimer = null, _imBusy = false;
let _imLoopOn = false, _imHistPending = false;   // 历史未就绪时 0.8s 快速轮询，就绪后 5s
let _imHist = {};        // code -> [{date, pts}]（不含今天）
let _imHistSig = {};     // code -> 历史指纹
let _imData = {};        // 最新 items
const _imCharts = {};
// 当前窗口展示哪些标的：默认三大指数；K 线窗点「📈 多日分时」= 该股一张
let _imCodes = IM_INDICES.map(([c]) => c);
let _imLabels = Object.fromEntries(IM_INDICES.map(([c, n]) => [c, n]));
// 2026-12-02 owner：「换成 tab，点击不同 tab 查看不同指数，全屏显示一只」——
// 只渲染当前选中的这一张 pane；其余标的的数据照常拉取（切 tab 秒开）。
let _imActive = _imCodes[0] || "";
/* 2026-11-29 owner：「多日分时提供品种叠加，可选择股票和指数对比」。
   叠加线画在**第 1 格**（上证/个股那一格），纵轴用"当日涨跌幅%"独立的右轴，
   这样不同价位/不同品种也能直接对读形态与强弱。 */
const IM_OVERLAY_COLORS = ["#58a6ff", "#f0b90b", "#ff7b72", "#3fb950", "#bc8cff"];
const IM_INDEX_ALIAS = {
  "上证指数": "sh000001", "上证": "sh000001", "科创50": "sh000688",
  "创业板指": "sz399006", "创业板": "sz399006", "中证1000": "sh000852",
  "沪深300": "sh000300", "中证500": "sh000905", "中证A500": "sh000510",
  "深证成指": "sz399001", "中证全指": "sh000985",
  // 2026-12-02 owner：「多日分时支持显示A股平均股价 以及全A指数」
  // 880003/880008 是通达信板块指数码；6 位裸码默认会被当北交所，故这里先按别名拦下。
  "平均股价": "sh880003", "A股平均股价": "sh880003", "880003": "sh880003",
  "全A": "sh880008", "全A指数": "sh880008", "同花顺全A": "sh880008", "880008": "sh880008",
};
let _imOverlays = [];
try {
  const _ov = JSON.parse(localStorage.getItem("imOverlays") || "[]");
  if (Array.isArray(_ov)) {
    _imOverlays = _ov.filter(x => x && x.code).slice(0, 5)
      .map((x, i) => ({ code: String(x.code), name: String(x.name || x.code),
                        color: x.color || IM_OVERLAY_COLORS[i % 5] }));
  }
} catch (e) { }

function _imSaveOverlays() {
  try { localStorage.setItem("imOverlays", JSON.stringify(_imOverlays)); } catch (e) { }
}
function _imOverlayCodes() { return _imOverlays.map(x => x.code); }
function _imAllCodes() { return [...new Set([..._imCodes, ..._imOverlayCodes()])]; }

function _imRenderOverlayChips() {
  const el = document.getElementById("imOverlayChips");
  if (!el) return;
  el.innerHTML = _imOverlays.map(o => {
    const has = !!((_imHist[o.code] || []).length || (_imData[o.code] || {}).today);
    return `<span class="tag" style="background:${o.color}22;color:${o.color};cursor:pointer"
      title="${has ? "点击移除" : "暂无分钟数据（指数稳定可叠加；个股仅有今日/TDX 缓存）"}"
      onclick="imRemoveOverlay('${esc(o.code)}')">${esc(o.name)}${has ? "" : " ⚠"} ×</span>`;
  }).join(" ");
}

function imRemoveOverlay(code) {
  _imOverlays = _imOverlays.filter(x => x.code !== code);
  delete _imHist[code]; delete _imData[code];
  _imSaveOverlays(); _imRenderOverlayChips(); drawIntradayMulti();
}

async function imAddOverlay() {
  const inp = document.getElementById("imOverlayInput");
  const text = String((inp && inp.value) || "").trim();
  if (!text) return;
  let code = "", name = text;
  if (IM_INDEX_ALIAS[text]) {
    code = IM_INDEX_ALIAS[text]; name = text;
  } else if (/^(sh|sz|bj)\d{6}$/i.test(text)) {
    code = text.toLowerCase();
  } else if (/^\d{6}$/.test(text)) {
    code = (text[0] === "6" || text[0] === "5") ? "sh" + text
      : (text.startsWith("4") || text.startsWith("8") || text.startsWith("92")) ? "bj" + text
        : "sz" + text;
  } else {
    try {
      const r = await apiCall("search_stock", text);
      const hit = (r && r.results && r.results[0]) || null;
      if (!hit) { toast(`没找到「${text}」`, "warn"); return; }
      const c6 = String(hit.code).slice(-6);
      code = (c6[0] === "6" || c6[0] === "5") ? "sh" + c6
        : (c6.startsWith("4") || c6.startsWith("8") || c6.startsWith("92")) ? "bj" + c6
          : "sz" + c6;
      name = hit.name || text;
    } catch (e) { toast("搜索失败：" + (e && e.message ? e.message : e), "warn"); return; }
  }
  if (inp) inp.value = "";
  _imPushOverlay(code, name);
}

/* 叠加一条（供输入框与「＋平均股价 / ＋全A」预设按钮共用）。 */
function _imPushOverlay(code, name) {
  if (!code) return;
  if (_imOverlays.some(x => x.code === code)) { toast("已在叠加里", "warn"); return; }
  if (_imOverlays.length >= 5) { toast("最多叠加 5 条", "warn"); return; }
  _imOverlays.push({ code, name: name || code, color: IM_OVERLAY_COLORS[_imOverlays.length % 5] });
  _imSaveOverlays();
  _imRenderOverlayChips();
  drawIntradayMulti();
}

/* 2026-12-02 owner：「打开多日分时没有发现（平均股价/全A）」⇒ 一键叠加预设标的。 */
function imAddOverlayPreset(code, name) {
  _imPushOverlay(code, name);
}

/* 动态生成 pane（代码变了就重建容器；旧的 ECharts 实例一并 dispose） */
function _imEnsurePanes() {
  const wrap = document.getElementById("imPanes");
  if (!wrap || !_imCodes.length) return;
  if (!_imActive || !_imCodes.includes(_imActive)) _imActive = _imCodes[0];
  // 只建当前 tab 的一张 pane（占满高度）；切 tab 时重建。
  if (wrap.dataset.sig === _imActive) return;
  Object.values(_imCharts).forEach(c => { try { c.dispose(); } catch (e) { } });
  Object.keys(_imCharts).forEach(k => { delete _imCharts[k]; });
  wrap.dataset.sig = _imActive;
  const c = _imActive;
  wrap.innerHTML = `<div class="im-pane">
      <div class="im-head" id="imHead_${c}"></div>
      <div id="imChart_${c}" class="im-chart"></div>
    </div>`;
}

function _imStopLoop() {
  _imLoopOn = false;
  if (_imTimer) { clearTimeout(_imTimer); _imTimer = null; }
}

async function _imLoop() {
  if (!_imLoopOn) return;
  try { await drawIntradayMulti(); } catch (e) {
    const el = document.getElementById("intradayAsOf");
    if (el) el.textContent = `循环异常: ${e && e.message ? e.message : e}`;
  }
  if (!_imLoopOn) return;
  const ms = _imHistPending ? 800 : INTRADAY_POLL_MS;
  _imTimer = setTimeout(_imLoop, ms);
}

function _imStartLoop() {
  _imStopLoop();
  _imLoopOn = true;
  _imLoop();
}

function _imSetDaysBtn() {
  [3, 5, 10, 20, 30, 50, 100].forEach(d => {
    const el = document.getElementById("imDays" + d);
    if (el) el.classList.toggle("primary", d === intradayDays);
  });
}

/* K 线窗 → 该股多日分时（2026-11-25 owner）：复用同一窗口，只放这一只 */
function openIntradayForChart() {
  try { _openIntradayForChartImpl(); }
  catch (e) { alert("多日分时打开失败：" + (e && e.message ? e.message : e)); }
}

function _openIntradayForChartImpl() {
  const code = String(stockChartCode || "").split("_")[0];
  if (!code) { alert("先打开一只股票的 K 线"); return; }
  const mkt = (code[0] === "6" || code[0] === "5") ? "sh"
    : (code.startsWith("4") || code.startsWith("8") || code.startsWith("92")) ? "bj" : "sz";
  const full = mkt + code;
  _imCodes = [full];
  _imActive = full;
  _imLabels = { [full]: stockChartName || code };
  _imHist = {}; _imHistSig = {}; _imData = {};
  const t = document.getElementById("intradayWinTitle");
  if (t && t.firstElementChild) {
    t.firstElementChild.textContent = `📈 多日分时 · ${stockChartName || code}（${code}）`;
  }
  // 个股模式不支持"独立原生窗口"（副窗没法带代码），隐藏 ⧉
  const det = document.getElementById("intradayDetachBtn");
  if (det) det.style.display = "none";
  openIntradayWin();
}

/* 回到三大指数模式（标题/按钮恢复；若当前是个股，点开浮层时用这个复位） */
function _imResetToIndices() {
  _imCodes = IM_INDICES.map(([c]) => c);
  _imActive = _imCodes[0] || "";
  _imLabels = Object.fromEntries(IM_INDICES.map(([c, n]) => [c, n]));
  _imHist = {}; _imHistSig = {}; _imData = {};
  _imRenderTabs();
  const t = document.getElementById("intradayWinTitle");
  if (t && t.firstElementChild) t.firstElementChild.textContent =
    "📈 多日分时 · 上证 / 科创50 / 创业板指 / 中证1000 / 平均股价 / 全A";
  const det = document.getElementById("intradayDetachBtn");
  if (det) det.style.display = "";
}

function toggleIntradayNorm() {
  _imNorm = !_imNorm;
  const b = document.getElementById("imNormBtn");
  if (b) b.classList.toggle("primary", _imNorm);
  _imRerender();
}

function _imRerender() {
  _imEnsurePanes();
  if (_imActive) _renderImPane(_imActive, _imLabels[_imActive] || _imActive);
}

/* tab 条：每个标的 (含 K 线窗进来的个股) 一个按钮；点击切换全屏查看。 */
function _imRenderTabs() {
  const el = document.getElementById("imTabs");
  if (!el) return;
  const _sig = _imCodes.join(",") + "|" + _imActive + "|"
    + _imCodes.map(c => _imLabels[c] || c).join(",");
  if (el.dataset.sig === _sig) return;      // 5s 轮询每拍都调；内容没变别重建 DOM（防闪烁）
  el.dataset.sig = _sig;
  el.innerHTML = _imCodes.map(c => {
    const nm = _imLabels[c] || c;
    return `<button class="mini-btn${c === _imActive ? " primary" : ""}"`
      + ` onclick="imSetTab('${esc(c)}')" title="查看 ${esc(nm)}">${esc(nm)}</button>`;
  }).join("");
}

function imSetTab(code) {
  if (!_imCodes.includes(code) || code === _imActive) return;
  _imActive = code;
  _imEnsurePanes();
  _imRenderTabs();
  const nm = _imLabels[code] || code;
  _ensureEcharts().catch(() => { }).then(() => {
    _renderImPane(code, nm);
    setTimeout(() => {
      const inst = _imCharts[code];
      if (inst) { try { inst.resize(); } catch (e) { } }
    }, 60);
  });
}

function setIntradayDays(d) {
  if (intradayDays === d) return;
  intradayDays = d;
  _imHist = {}; _imHistSig = {};        // 天数变了历史窗口也变，强制重取
  _imHistPending = true;                // 立刻进入 0.8s 快速轮询，别等 5s
  _imSetDaysBtn();
  _imStartLoop();                       // 重排定时器并立即拉一次
}

async function openIntradayWin() {
  const win = document.getElementById("intradayWin");
  if (!win) return;
  win.style.display = "flex";
  _imEnsurePanes();
  _imRenderTabs();
  _bindHeaderDrag(win, document.getElementById("intradayWinTitle"), null, true);
  _imSetDaysBtn();
  // ⚠️ 独立窗口（?mode=intraday）不跑 init()，图库是按需注入的 ⇒ 这里必须显式等它。
  // 2026-11-25 真机：打开后**整片空白**，头行有数字、图没有 —— echarts 未加载 + 异常被吞。
  _ensureEcharts().catch(() => { }).then(() => drawIntradayMulti());
  _imStartLoop();
}

function closeIntradayWin() {
  if (_imWinMode) {                    // 原生窗口里 × = 关窗口
    _imStopLoop();
    try { window.pywebview.api.close_intraday_window(); } catch (e) { /* 忽略 */ }
    return;
  }
  const win = document.getElementById("intradayWin");
  if (win) win.style.display = "none";
  _imStopLoop();
}

/* 原生窗口（index.html?mode=intraday）：铺满 + 起轮询；主界面照常可用 */
/* 2026-11-29 owner：双击板块指标某格 → **独立窗口**最大化查看。
   后端 `open_sector_ma_window(name, days)` 打开 `?mode=sector_ma&name=&days=`；
   失败（webview 不可用等）退回页面内就地放大。 */
async function openSectorMaWindow(name) {
  try {
    const r = await apiCall("open_sector_ma_window", name || "", sectorMaDays);
    if (r && r.ok) return;
    if (r && r.error) console.warn("[板块指标] 原生窗口不可用，退回就地放大：", r.error);
  } catch (e) {
    console.warn("[板块指标] 原生窗口调用失败，退回就地放大：", e && e.message);
  }
  sectorMaExpanded = name;
  renderSectorMaBreadth(sectorMaData);
}

let _smwInst = null, _smwName = "", _smwDays = 500, _smwData = null, _smwTimer = null;

function sectorMaEnterWindowMode() {
  const q = new URLSearchParams(location.search || "");
  _smwName = q.get("name") || "";
  _smwDays = Number(q.get("days")) || 500;
  // ⚠ 不能加 `im-winmode`：style.css 里 `body.im-winmode > *:not(#intradayWin){display:none}`
  //   会把本页注入的容器一起隐藏 ⇒ 独立窗口一片空白（2026-11-29 实测）。这里只设基础样式。
  document.body.style.margin = "0";
  document.body.style.background = "#0b1117";
  document.body.style.overflow = "hidden";
  document.body.innerHTML = `<div style="height:100vh;display:flex;flex-direction:column;background:#0b1117;color:#c9d1d9;padding:6px 8px;box-sizing:border-box">
      <div id="smwTitle" style="font-size:15px;font-weight:600"></div>
      <div id="smwMeta" style="font-size:11px;color:#8b949e;margin:2px 0 4px"></div>
      <div id="smwChart" style="flex:1;min-height:320px"></div>
      <div style="font-size:10px;color:#8b949e">滚轮缩放 · 按住拖动平移 · 图例可单独开关各指标</div>
    </div>`;
  _ensureEcharts().then(() => loadSmw(true)).catch(() => {
    const m = document.getElementById("smwMeta");
    if (m) m.textContent = "echarts 加载失败";
  });
  window.addEventListener("resize", () => { if (_smwData) renderSmw(); });
}

async function loadSmw() {
  const meta = document.getElementById("smwMeta");
  try {
    const d = await apiCall("load_sector_ma_breadth", _smwDays);
    if (d && d.warming) {
      if (meta) meta.textContent = "⏳ 首次计算中…（全池扫描，约 30 秒；算完自动出来）";
      if (!_smwTimer) _smwTimer = setTimeout(() => { _smwTimer = null; loadSmw(); }, 4000);
      return;
    }
    _smwData = d || null;
    renderSmw();
  } catch (e) {
    if (meta) meta.textContent = `取数失败：${e && e.message ? e.message : e}`;
  }
}

function renderSmw() {
  if (!echarts) {   // P2-5：图库未就绪 ⇒ 排队补画
    _ensureEcharts().then(() => renderSmw())
      .catch(e => console.error("[图表] 板块指标(单窗) echarts 加载失败：", e));
    return;
  }
  const el = document.getElementById("smwChart");
  if (!el || !_smwData) return;
  const secs = _smwData.sectors || [];
  const s = secs.find(x => x.name === _smwName) || secs[0];
  if (!s) { el.innerHTML = '<div class="empty">无数据</div>'; return; }
  const t = document.getElementById("smwTitle");
  const meta = document.getElementById("smwMeta");
  if (t) t.textContent = s.name;
  if (meta) {
    meta.textContent = `窗口 ${s.points.length} 点 · 数据日 ${_smwData.latest_date || "—"}`
      + ` · 最新：5日 ${fmt(s.last5, 0)}% · 20日 ${fmt(s.last20, 0)}% · 多头 ${fmt(s.last_bull, 0)}%`
      + ` · 粘合 ${fmt(s.last_conv, 0)}% · 周红 ${fmt(s.last_wm, 0)}% · 样本 ${s.n || "—"} 只`;
  }
  const mk = (vals, color, name, opts) => ({
    name, type: "line", data: _smaSmooth(vals, 3), smooth: 0.25, connectNulls: false,
    symbol: "none",
    lineStyle: { width: (opts && opts.band) ? 0 : ((opts && opts.dash) ? 1.6 : 2.2), color,
                 type: (opts && opts.dash) ? "dashed" : "solid" },
    itemStyle: { color, opacity: (opts && opts.band) ? 0 : 1 },
    ...((opts && opts.band) ? {
      areaStyle: { opacity: 1, color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
        { offset: 0, color: "rgba(45,212,191,.22)" }, { offset: 1, color: "rgba(45,212,191,.05)" }]) },
    } : {}),
    ...((opts && opts.area) ? {
      areaStyle: { opacity: 1, color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
        { offset: 0, color: "rgba(56,139,253,.26)" }, { offset: 1, color: "rgba(56,139,253,0)" }]) },
    } : {}),
    ...((opts && opts.half) ? {
      markLine: { silent: true, symbol: "none", label: { show: false },
        lineStyle: { color: "rgba(139,148,158,.35)", type: "dashed", width: 1 },
        data: [{ yAxis: 50 }] },
    } : {}),
  });
  const pts = s.points;
  const dates = pts.map(p => String(p.date).slice(5));
  if (!_smwInst || !el.querySelector("canvas")) {
    if (_smwInst) { try { _smwInst.dispose(); } catch (e) { } }
    el.innerHTML = "";
    _smwInst = echarts.init(el);
  }
  _smwInst.setOption({
    backgroundColor: "#0b1117",
    animation: false,
    legend: { data: ["站上5日线", "站上20日线", "多头占比", "均线粘合", "周线MACD红柱"],
      selected: { "均线粘合": false, "周线MACD红柱": false },
      top: 4, right: 16, itemWidth: 16, itemHeight: 9, textStyle: { color: "#a9b4c0", fontSize: 11 } },
    grid: { left: 52, right: 26, top: 40, bottom: 56 },
    tooltip: { trigger: "axis",
      axisPointer: { type: "line", snap: true, label: { show: true, backgroundColor: "#30363d",
        borderColor: "#484f58", borderWidth: 1, color: "#e6edf3", fontSize: 10, padding: [2, 5] } },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 12 },
      formatter: (ps) => {
        const i = ps && ps[0] ? ps[0].dataIndex : 0;
        const p = pts[i];
        if (!p) return "";
        return `<div style="font-weight:bold;margin-bottom:3px">${esc(s.name)} · ${esc(p.date)}</div>`
          + `<span style="color:${SECMA_5}">●</span> 站上5日线 <b>${fmt(p.pct5, 1)}%</b>`
          + `<br><span style="color:${SECMA_20}">●</span> 站上20日线 <b>${fmt(p.pct20, 1)}%</b>`
          + `<br><span style="color:${SECMA_BULL}">●</span> 多头占比 <b>${p.pct_bull == null ? "—" : fmt(p.pct_bull, 1) + "%"}</b>`
          + `<br><span style="color:${SECMA_CONV}">●</span> 均线粘合 <b>${p.pct_conv == null ? "—" : fmt(p.pct_conv, 1) + "%"}</b>`
          + `<br><span style="color:${SECMA_WM}">●</span> 周线MACD红柱 <b>${p.pct_wm == null ? "—" : fmt(p.pct_wm, 1) + "%"}</b>`
          + `<br><span style="opacity:.7">样本 ${p.n || "—"} 只</span>`;
      } },
    xAxis: { type: "category", boundaryGap: false, data: dates,
      axisLabel: { color: "#8b949e", fontSize: 10, hideOverlap: true,
        interval: Math.max(1, Math.ceil(dates.length / 12) - 1),
        formatter: (v) => String(v).slice(2) } },
    yAxis: { type: "value", min: 0, max: 100, name: "%",
      axisLabel: { color: "#8b949e", fontSize: 10 },
      splitLine: { lineStyle: { color: "rgba(139,148,158,.15)" } } },
    dataZoom: [
      { type: "inside", zoomOnMouseWheel: true, moveOnMouseMove: true, throttle: 50 },
      { type: "slider", height: 18, bottom: 8, borderColor: "rgba(139,148,158,.3)",
        backgroundColor: "rgba(22,27,34,.6)", fillerColor: "rgba(56,139,253,.25)",
        handleStyle: { color: "#388bfd" }, textStyle: { color: "#8b949e", fontSize: 9 } },
    ],
    series: [
      mk(pts.map(p => p.pct5), SECMA_5, "站上5日线", { area: true, half: true, primary: true }),
      mk(pts.map(p => p.pct20), SECMA_20, "站上20日线", { primary: true }),
      mk(pts.map(p => p.pct_bull), SECMA_BULL, "多头占比", { band: true }),
      mk(pts.map(p => p.pct_conv), SECMA_CONV, "均线粘合", { dash: true }),
      mk(pts.map(p => p.pct_wm), SECMA_WM, "周线MACD红柱", { dash: true }),
    ],
  }, true);
  _smwInst.resize();
}

function intradayEnterWindowMode() {
  if (_imWinMode) return;
  _imWinMode = true;
  document.body.classList.add("im-winmode");
  const win = document.getElementById("intradayWin");
  if (!win) return;
  win.style.display = "flex";
  win.style.left = "0"; win.style.top = "0"; win.style.right = "auto";
  win.style.width = "100%"; win.style.height = "100%";
  win.style.minWidth = "0"; win.style.minHeight = "0";
  _imSetDaysBtn();
  _ensureEcharts().catch(() => { }).then(() => drawIntradayMulti());
  _imStartLoop();
}

/* 开成独立原生窗口（可拖到另一个显示器）；不可用 ⇒ 退回页面内浮层 */
async function openIntradayWindow() {
  _imResetToIndices();     // 顶部按钮 = 三大指数（个股请从 K 线窗进入）
  try {
    const r = await apiCall("open_intraday_window");
    if (r && r.ok) return;
    if (r && r.error) console.warn("[多日分时] 原生窗口不可用，退回浮层：", r.error);
  } catch (e) {
    console.warn("[多日分时] 原生窗口调用失败，退回浮层：", e && e.message);
  }
  openIntradayWin();
}

async function drawIntradayMulti() {
  if (_imBusy) return;
  const win = document.getElementById("intradayWin");
  if (!win || win.style.display === "none") return;
  _imBusy = true;
  try {
    _imEnsurePanes();
    const _asEl0 = document.getElementById("intradayAsOf");
    if (_asEl0) _asEl0.textContent = "取数中…";
    const sigMap = {}, depthMap = {};
    _imAllCodes().forEach(c => {
      if (_imHistSig[c]) sigMap[c] = _imHistSig[c];
      depthMap[c] = ((_imHist[c] || []).length);
    });
    // 15s 超时兜底：桥/后端异常时不能把 _imBusy 永久卡死（否则整个窗口再也不刷新）
    const r = await Promise.race([
      apiCall("load_intraday_multi", intradayDays, sigMap, _imAllCodes(),
              Object.assign({}, _imLabels, Object.fromEntries(_imOverlays.map(o => [o.code, o.name]))),
              depthMap),
      // 2026-11-29：第 4 个指数（中证1000）首拍要读 4 份日线缓存 + 补历史，15s 会被误杀 ⇒ 25s
      new Promise((_, rej) => setTimeout(() => rej(new Error("load_intraday_multi 超时 25s")), 25000)),
    ]);
    if (!r || !r.items) return;
    _imAllCodes().forEach(c => {
      const it = r.items[c] || {};
      if (it.hist) { _imHist[c] = it.hist; _imHistSig[c] = it.hist_sig || ""; }
    });
    _imData = r.items;
    const first = r.items[_imCodes[0]] || {};
    try {
      const _d = document.getElementById("intradayAsOf");
      if (_d) _d.textContent = `d=${intradayDays} hist=${_imCodes.map(c => ((r.items[c] || {}).hist || []).length).join("/")} warm=${r.warming ? 1 : 0}`;
    } catch (_) { }
    const asEl = document.getElementById("intradayAsOf");
    if (asEl) {
      const avail = first.avail_days || 0;
      const short = intradayDays > avail
        ? `（可用 ${avail}/${intradayDays} 天：历史来自 tushare / GM / 新浪 / 本地沉淀库，取最全者）`
        : "";
      asEl.textContent = `更新 ${first.as_of || "—"} · d=${intradayDays}`
        + ` hist=${_imCodes.map(c => ((r.items[c] || {}).hist || []).length).join("/")}`
        + ` warm=${r.warming ? 1 : 0}` + short;
    }
    _imRenderTabs();
    if (_imActive) _renderImPane(_imActive, _imLabels[_imActive] || _imActive);
    _imRenderOverlayChips();
    // 历史未就绪（warming 或 pane 还没有历史）⇒ 0.8s 快速轮询
    try {
      _diagReport("im_draw", 0, `d=${intradayDays} hist=${_imCodes.map(c => ((_imData[c] || {}).hist || _imHist[c] || []).length).join(",")} warm=${!!r.warming}`);
    } catch (_) { }
    _imHistPending = !!r.warming || _imCodes.some(c => {
      const h = ((_imData[c] || {}).hist) || _imHist[c] || [];
      return !h.length;
    });
    _bindImZoomSync();
  } catch (e) {
    const el = document.getElementById("intradayAsOf");
    if (el) el.textContent = `取数失败: ${e && e.message ? e.message : e}`;
  } finally {
    _imBusy = false;
  }
}

/* 组装一张 pane 的数据：把「历史 days 天 + 今日 live」连成一条 x 轴 */
function _imBuildSeries(code) {
  // 不含今天。后端已剔除残日（<30 条原始分钟；5min 源 48 点/天也算有效）；**长区间会按 2/3 分钟合桶**（~81 点/天），
  // 这里绝不能再按 100 点过滤，否则 100 天视图所有历史日都会被滤掉（2026-11-27 实报）。
  const hist = (_imHist[code] || []).filter(d => (d.pts || []).length >= 20).slice();
  const it = _imData[code] || {};
  const _livePx = Number(it.live_px) || 0;   // 2026-12-02：秒级实时末点价
  const all = hist.map(d => ({ date: d.date, pts: d.pts, live: false }));
  if (it.today && it.today.length && it.today_date) {
    all.push({ date: it.today_date, pts: it.today, live: true });
  }
  if (!all.length) return null;
  const start = Math.max(0, all.length - Math.max(1, intradayDays));
  const shown = all.slice(start);
  const prevIdx = {};                                   // date -> 前一日（含被裁掉的基准日）
  for (let i = 0; i < all.length; i++) prevIdx[all[i].date] = i > 0 ? all[i - 1] : null;
  /* 2026-11-25 owner：「纵向比例放大，价格变化更陡峭；量能要看清一天的变化」。
     ① 价格改成**当日涨跌幅%**（以"前一交易日收盘"为 0）——多天并排时绝对点位差异会把
        每天的波动压平，归一化后每天的起伏幅度才可比、也才够"陡"；
     ② 量能改成**相对昨日同分钟的 %**，并做 5 点平滑（原先是绝对亿元，跨日尺度差太大、
        1min 噪声又把一天的形状糊成一团）；黄线 = 该 % 的 20 点均线（趋势）。 */
  const xs = [], px = [], pct = [], pn = [], amt = [], diffP = [], vn = [], ma5 = [],
    pma = [], hm = [], dates = [], bases = [];
  const dayStart = [];
  let idx = 0;
  shown.forEach(d => {
    dayStart.push(idx);
    const prev = prevIdx[d.date];
    const prevMap = {};
    let prevClose = null;
    if (prev && prev.pts && prev.pts.length) {
      prev.pts.forEach(p => { prevMap[p[0]] = p[2]; });
      prevClose = prev.pts[prev.pts.length - 1][1] / 1000;   // 前一日收盘（最后一分钟）
    }
    /* 2026-11-25 二轮优化（owner：「与前一天量能的对比变化还是看不清」）：
       改成**累计差额**曲线 —— diffCum(t) = Σ(今日分钟额 − 昨日同分钟额)，
       零轴上方红面积 = 到此刻为止**比昨天多成交**的累计量，下方绿面积 = 少成交；
       一天的"越走越放量/越走越缩量"直接由面积形状读出来（参考图那种驼峰就是它），
       比"逐分钟差值的百分比"稳得多（后者被单分钟噪声主导）。黄线 = 该累计额的 10 点均线。 */
    // 2026-12-02：「多日分时支持实时显示」——今日最后一个点的**价格**换成秒级快照价，
    // 分钟线源还没出新点时，线尾也会动（量额保持不变，不影响量能对比）。
    let _pts = d.pts || [];
    if (d.live && _livePx > 0 && _pts.length) {
      _pts = _pts.slice();
      const _lp = _pts[_pts.length - 1].slice();
      _lp[1] = Math.round(_livePx * 1000);
      _pts[_pts.length - 1] = _lp;
    }
    // 当日价格区间（按日归一：每天铺满纵轴 −1..1）
    const _pxs = _pts.map(p => p[1] / 1000);
    // 价格平滑线（2026-11-25 owner：「黄色线=做完平滑的线，能看到趋势」）：10 点均线，每日重置
    const _pmaDay = [];
    const _dmin = _pxs.length ? Math.min(..._pxs) : 0;
    const _dmax = _pxs.length ? Math.max(..._pxs) : 0;
    let cum = 0, hasPrev = false;
    const dayCum = [];
    _pts.forEach(p => {
      const hh = p[0], price = p[1] / 1000, a = p[2];   // a=万元
      const base = prevClose || price;
      const pc = base > 0 ? (price / base - 1) * 100 : 0;
      const pv = prevMap[hh];
      if (pv != null) { hasPrev = true; cum += (a - pv) / 1e4; }   // 亿元
      xs.push(idx); px.push(price); pct.push(+pc.toFixed(3)); amt.push(a / 1e4);
      bases.push(prevClose && prevClose > 0 ? prevClose : null);
      pn.push(_dmax > _dmin ? +(((price - _dmin) / (_dmax - _dmin)) * 2 - 1).toFixed(4) : 0);
      _pmaDay.push(+pc.toFixed(3));   // 平滑线也按涨跌幅%算（与主图同轴）
      dayCum.push(hasPrev ? +cum.toFixed(2) : null);
      hm.push(hh); dates.push(d.date);
      idx++;
    });
    // 2026-11-25 owner：「趋势线效果不明显」⇒ 窗口 10 → **30 分钟**，且先画白线后画黄线（黄在上）
    const _pma = _pmaDay.map((v, i) => {
      const w = _pmaDay.slice(Math.max(0, i - 29), i + 1);
      return +(w.reduce((x, y) => x + y, 0) / w.length).toFixed(3);
    });
    pma.push(..._pma);
    diffP.push(...dayCum);
    const _cmax = Math.max(1e-6, ...dayCum.map(v => (v == null ? 0 : Math.abs(v))));
    vn.push(...dayCum.map(v => (v == null ? null : +(v / _cmax).toFixed(4))));
    const yellow = [];
    for (let i = 0; i < dayCum.length; i++) {
      const w = dayCum.slice(Math.max(0, i - 9), i + 1).filter(x => x != null);
      yellow.push(w.length >= 3 ? +(w.reduce((x, y) => x + y, 0) / w.length).toFixed(2) : null);
    }
    ma5.push(...yellow);
  });
  // 总额对比（最后一个展示日 vs 其前一日）
  const lastD = shown[shown.length - 1];
  const prevD = prevIdx[lastD.date];
  const sum = d => (d && d.pts ? d.pts.reduce((s, p) => s + (p[2] || 0), 0) / 1e4 : 0);
  return {
    xs, px, pct, pn, pma, amt, diffP, vn, ma5, hm, dates, dayStart, bases,
    dates0: shown.map(d => d.date),
    lastDate: lastD.date, lastAmt: sum(lastD), prevDate: prevD ? prevD.date : "",
    prevAmt: sum(prevD), live: !!lastD.live,
    nPts: shown.reduce((s, d) => s + d.pts.length, 0),
  };
}

function _imHeadHtml(name, S, code) {
  const _c = IM_COLORS[code] || "#e6edf3";
  const _nm = `<b style="color:${_c};font-size:14px;letter-spacing:.5px;`
    + `text-shadow:0 0 8px ${_c}55">${esc(name)}</b>`;
  if (!S) return `${_nm} <span class="cell-dim">（无数据）</span>`;
  const dPct = (S.prevAmt > 0) ? (S.lastAmt / S.prevAmt - 1) * 100 : null;
  const cls = dPct == null ? "cell-dim" : (dPct > 0 ? "up" : dPct < 0 ? "down" : "cell-dim");
  const tag = S.live ? "今日" : "最近一日";
  return `${_nm}`
    + ` <span>${tag} ${esc(S.lastDate.slice(5))} 总额 <b>${S.lastAmt.toFixed(0)}</b> 亿</span>`
    + (S.prevAmt > 0
      ? ` <span class="cell-dim">${esc(S.prevDate.slice(5))} ${S.prevAmt.toFixed(0)} 亿</span>`
        + ` <span class="${cls}">${dPct >= 0 ? "+" : ""}${dPct.toFixed(1)}%</span>` : "")
    + ` <span class="cell-dim">${S.nPts} 点 · 量能对昨日同分钟（红增/绿缩）</span>`;
}

function _renderImPane(code, name) {
  const el = document.getElementById("imChart_" + code);
  const head = document.getElementById("imHead_" + code);
  if (!el) return;
  if (!echarts) {                      // 图库还没就绪：排队补画（别静默留白）
    _ensureEcharts().then(() => _renderImPane(code, name)).catch(() => {
      if (head) head.innerHTML = `<b>${esc(name)}</b> <span class="down">图表库加载失败</span>`;
    });
    return;
  }
  const S = _imBuildSeries(code);
  if (!S || !S.xs.length) {
    if (head) head.innerHTML = _imHeadHtml(name, null, code)
      + ' <span class="cell-dim">历史准备中…（首次约 3~10s）</span>';
    return;
  }
  if (head) head.innerHTML = _imHeadHtml(name, S, code);
  let inst = _imCharts[code];
  if (inst && inst.getDom && inst.getDom() !== el) { try { inst.dispose(); } catch (e) { } inst = null; }
  if (!inst) { el.innerHTML = ""; inst = echarts.init(el); _imCharts[code] = inst; }
  const isDayStart = {};
  S.dayStart.forEach(i => { isDayStart[i] = S.dates[i]; });
  const volBase = _imNorm ? S.vn : S.diffP;
  const _vPrec = _imNorm ? 4 : 2;
  /* 日线 MA5/13/21（2026-11-25 owner：多日分时里按天画横线、不同颜色）。
     数据来自后端 `dmas: {date: [ma5, ma13, ma21]}`（本地日线缓存算，零网络）。 */
  const _dm = ((_imData[code] || {}).dmas) || {};
  /* 叠加品种：按"当日涨跌幅%"（与主图 pct 同口径）画在第 1 格的独立右轴。
     对齐方式用 (date, hhmm) 键匹配，缺分钟即 null（不插值）。 */
  const _ovSeries = [], _ovVals = [];
  /* yAxis 顺序固定为 [0 点位, 1 涨跌幅%, 2 量能, 3 叠加%] —— 叠加线绑第 4 条轴。
     （2026-12-07：原代码写的是 `grids.length`，而 `grids` 在本函数里**未定义** ⇒ 一加
       叠加就 ReferenceError、整张分时图不画；改成常量，与上面的轴顺序绑定。） */
  const _IM_OVERLAY_AXIS = 3;
  // 2026-12-02 tab 化后只有当前一张 pane ⇒ 叠加线画在当前 tab 上
  if (_imOverlays.length) {
    const _keys = S.dates.map((d, i) => d + ":" + S.hm[i]);
    _imOverlays.forEach(o => {
      const OS = _imBuildSeries(o.code);
      if (!OS || !OS.pct || !OS.pct.length) return;
      // 只有"今日"分钟的品种（个股分钟历史本地不可得）没有前收基准 ⇒ pct 全 0；
      // 这种情况退回**按当日首个分钟**归一成 %，仍能看形态与相对强弱。
      const _flat = !OS.pct.some(v => Math.abs(v) > 1e-6);
      let _vals = OS.pct;
      if (_flat) {
        const _first = (OS.px || []).find(v => v != null && v > 0) || 0;
        _vals = (OS.px || []).map(v => (_first > 0 && v != null) ? +(((v / _first) - 1) * 100).toFixed(3) : null);
      }
      const mp = new Map();
      OS.dates.forEach((d, i) => mp.set(d + ":" + OS.hm[i], _vals[i]));
      const data = _keys.map(k => (mp.has(k) ? mp.get(k) : null));
      const has = data.some(v => v != null);
      if (!has) return;
      data.forEach(v => { if (v != null) _ovVals.push(v); });
      _ovSeries.push({ name: o.name + " %", type: "line", xAxisIndex: 0,
        yAxisIndex: _IM_OVERLAY_AXIS, data, symbol: "none", smooth: 0.2,
        connectNulls: false, z: 6,
        lineStyle: { width: 1.4, color: o.color, opacity: .95, type: "dashed" },
        itemStyle: { color: o.color } });
    });
  }
  const _ovAxis = (_ovSeries.length && _ovVals.length)
    ? (() => {
      const lo = Math.min(..._ovVals), hi = Math.max(..._ovVals);
      const pad = Math.max((hi - lo) * 0.08, 0.3);
      return { gridIndex: 0, position: "right", type: "value", offset: 56,
               min: +(lo - pad).toFixed(2), max: +(hi + pad).toFixed(2),
               name: "叠加%", nameTextStyle: { fontSize: 9, color: "#8b949e" },
               axisLabel: { fontSize: 9, color: "#8b949e", formatter: (v) => v.toFixed(1) },
               splitLine: { show: false }, z: 6 };
    })() : null;
  /* 2026-12-07：这里原来直接 push 到 `yAxes` / `series` —— 那两个名字在本函数里**未定义**
     （隔壁 `renderStockChart` 才有）⇒ 一加叠加品种就 ReferenceError、整张分时图不画。
     改成局部数组，下方 setOption 时展开。 */
  const _imExtraAxes = [], _imExtraSeries = [];
  if (_ovAxis) _imExtraAxes.push(_ovAxis);
  if (_ovSeries.length) _imExtraSeries.push(..._ovSeries);
  // 日MA5 的**线色**跟状态走（2026-11-26）：走平=灰、走平上翘=青、其它=白。
  // 颜色常量见模块级 MA5_TURNUP_COLOR（2026-12-14 金色与MA13撞色改青）。
  const _mf5 = ((_imData[code] || {}).ma5flag) || {};
  const _cMa5 = _mf5.state === "flat_turn_up" ? MA5_TURNUP_COLOR
    : _mf5.state === "flat" ? "#8b949e" : "#ffffff";
  // 2026-12-14 owner：「加粗的状态很难看到K线的变化」——上翘不再加粗整条线（原 1.9px
  // 亮色压住 K 线），线宽与普通均线一致（1.1），改为在**末端点一个 ▲ 标记**提示状态。
  const _wMa5 = 1.1;
  /* 2026-11-26 owner 更正：「5/13/21 日均线要显示成**连续变化**的曲线」——
     不再按天断开，而是一条贯穿整个多日 x 轴的连续折线（每个交易日内取该日的日线 MA 值，
     跨日处直接连起来）；缺某天的值就沿用上一交易日的值（carry-forward），保证不断线。 */
  const _dmDates = S.dates;
  const _dmCarry = i0 => {
    const out = [];
    let last = null;
    for (let i = 0; i < _dmDates.length; i++) {
      const v = _dm[_dmDates[i]];
      if (v && v[i0] != null) last = v[i0];
      out.push(last);
    }
    return out;
  };
  const _dmArr = i0 => _dmCarry(i0);
  const _dm5 = _dmArr(0), _dm13 = _dmArr(1), _dm21 = _dmArr(2), _dm34 = _dmArr(3),
    _dm55 = _dmArr(4);
  const posData = volBase.map(v => (v == null || v <= 0 ? 0 : +v.toFixed(_vPrec)));
  const negData = volBase.map(v => (v == null || v >= 0 ? 0 : +v.toFixed(_vPrec)));
  /* 2026-12-07 owner：「多日分时还是以具体的价格/点数作为纵坐标，最好把涨幅百分比结合起来」。
     主图纵轴回到**绝对点位**（左轴），右侧再挂一条**涨跌幅%**轴与之联动：
       · 每一天的"昨收"各不相同 ⇒ 单一 % 轴无法对每一天都精确；
       · 取**最近一个展示日的昨收**作锚（通常就是"今天"的昨收）⇒ 右轴对当天精确；
         更早的日子看 tooltip 里各自的「涨跌幅%」（逐日按自家昨收算，后端已给）。
     0% 实线画在锚点价上（当天 = 昨收线）。 */
  const _axisBase = (() => {
    for (let i = S.bases.length - 1; i >= 0; i--) {
      const b = Number(S.bases[i]);
      if (b > 0) return b;
    }
    return 0;
  })();
  const _pxAll = S.px.concat(_dm5, _dm13, _dm21, _dm34, _dm55)
    .filter(v => v != null && isFinite(v));
  const _pxMin = _pxAll.length ? Math.min(..._pxAll) : 0;
  const _pxMax = _pxAll.length ? Math.max(..._pxAll) : 1;
  const _pxPad = Math.max((_pxMax - _pxMin) * 0.06, 0.01);
  const _pxFmt = v => (Math.abs(Number(v)) >= 1000
    ? Number(v).toFixed(0) : Number(v).toFixed(2));
  const _pctFmt = v => (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%";
  const _px2pct = v => (_axisBase > 0 ? ((Number(v) / _axisBase) - 1) * 100 : 0);
  // 平滑线（黄）在 _imBuildSeries 里是"涨跌幅%"口径 ⇒ 换回价格（同一天内 base 恒定，
  // 仿射变换和平滑可交换，结果与"直接对价格做 30 点均线"等价）。
  const _pmaPx = S.pma.map((v, i) => (v == null || !(S.bases[i] > 0)
    ? null : +(S.bases[i] * (1 + v / 100)).toFixed(3)));
  // 量能纵轴（绝对亿元，用于关归一模式）
  const _vMax = Math.max(10, ...S.diffP.map(v => (v == null ? 0 : Math.abs(v))));
  const _vLim = +(_vMax * 1.05).toFixed(0);
  const sepLines = S.dayStart.slice(1).map(i => ({ xAxis: i }));
  inst.setOption({
    backgroundColor: "transparent",
    animation: false,
    // 2026-12-02：默认 6 张 pane 后每格变矮 ⇒ 主图 56%→52%、量能 21%→27%，
    // 保证"与昨日对比的成交额"仍有可读高度。
    grid: [
      // 有叠加品种时右轴要放两条（涨跌幅% + 叠加%），主图右侧多留 56px
      { left: 52, right: _ovSeries.length ? 118 : 62, top: 6, height: "52%" },
      { left: 52, right: 62, top: "61%", height: "28%" },
    ],
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    tooltip: {
      trigger: "axis", axisPointer: { type: "cross" },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 8, textStyle: { color: "#e6edf3", fontSize: 11 },
      formatter: (ps) => {
        if (!ps || !ps.length) return "";
        const i = ps[0].dataIndex;
        const hh = String(S.hm[i]).padStart(4, "0");
        const t = `${hh.slice(0, 2)}:${hh.slice(2)}`;
        const dv = S.diffP[i];
        // 2026-12-07：主图纵轴回到点位；这里把"该点位的涨跌幅 + 当日昨收"一并给出，
        // 免得读者拿右轴（按最近一日昨收折算）去套更早的日子。
        const _b0 = Number(S.bases[i]) > 0 ? Number(S.bases[i]) : 0;
        return `<b>${esc(S.dates[i])} ${t}</b>`
          + `<br>点位 <b>${S.px[i].toFixed(2)}</b>`
          + ` · 涨跌幅 <b style="color:${S.pct[i] >= 0 ? "#f85149" : "#2ea043"}">`
          + `${S.pct[i] >= 0 ? "+" : ""}${S.pct[i].toFixed(2)}%</b>`
          + (_b0 > 0 ? `<span style="color:#8b949e;font-size:10px">（昨收 ${_b0.toFixed(2)}）</span>` : "")
          + `<br>该分钟成交额 <b>${S.amt[i].toFixed(2)} 亿</b>`
          + (() => {
              const v = _dm[S.dates[i]];
              if (!v) return "";
              const f = x => (x == null ? "—" : Number(x).toFixed(2));
              const stTxt = _mf5.state === "flat_turn_up"
                ? `<b style="color:${MA5_TURNUP_COLOR}">（5日线走平上翘：斜率 +${_mf5.slope1}%/日，振幅 ${_mf5.flat_range}%）</b>`
                : _mf5.state === "flat"
                  ? `<span style="color:#8b949e">（5日线走平：振幅 ${_mf5.flat_range}%）</span>` : "";
              return `<br><span style="color:${_cMa5}">日MA5 ${f(v[0])}</span>${stTxt}　`
                + `<span style="color:#ffd000">日MA13 ${f(v[1])}</span>　`
                + `<span style="color:#ef39b2">日MA21 ${f(v[2])}</span>　`
                + `<span style="color:#16c060">日MA34 ${f(v[3])}</span>　`
                + `<span style="color:#2b8ed6">日MA55 ${f(v[4])}</span>`;
            })()
          + (dv == null ? ' <span style="color:#8b949e">（无昨日同分钟基准）</span>'
            : `<br>累计较昨日 <b style="color:${dv >= 0 ? "#f85149" : "#2ea043"}">`
              + `${dv >= 0 ? "+" : ""}${dv.toFixed(0)} 亿（${dv >= 0 ? "累计放量" : "累计缩量"}）</b>`)
          + (_imNorm ? '<br><span style="color:#8b949e">量能按日归一：纵向为当日最大累计差的相对位置</span>' : "");
      },
    },
    xAxis: [
      { type: "category", data: S.xs, gridIndex: 0, boundaryGap: false,
        axisLine: { lineStyle: { color: "#30363d" } }, axisLabel: { show: false },
        splitLine: { show: false } },
      { type: "category", data: S.xs, gridIndex: 1, boundaryGap: true,
        axisLine: { lineStyle: { color: "#30363d" } },
        axisLabel: {
          color: "#8b949e", fontSize: 9, interval: (i) => {
            if (isDayStart[i]) return true;
            if (intradayDays > 7) return false;      // 天数多时只标日界，避免糊成一片
            const hh = S.hm[i];
            return hh != null && (hh % 100 === 30 || hh % 100 === 0);
          },
          formatter: (v, i) => {
            if (isDayStart[i]) return isDayStart[i].slice(5);
            const hh = String(S.hm[i]).padStart(4, "0");
            return `${hh.slice(0, 2)}:${hh.slice(2)}`;
          },
        }, splitLine: { show: false } },
    ],
    yAxis: [
      // 0) 主图左轴：**绝对点位**（2026-12-07 owner 要求回到价格/点数）
      { type: "value", gridIndex: 0, position: "left",
        min: +(_pxMin - _pxPad).toFixed(2), max: +(_pxMax + _pxPad).toFixed(2),
        name: "点位", nameTextStyle: { color: "#8b949e", fontSize: 9 },
        axisLabel: { color: "#8b949e", fontSize: 9, formatter: _pxFmt },
        splitLine: { lineStyle: { color: "rgba(139,148,158,.15)" } } },
      // 1) 主图右轴：涨跌幅%（锚 = 最近一日昨收；与左轴同一线性映射，当天精确）
      { type: "value", gridIndex: 0, position: "right",
        show: _axisBase > 0,
        min: _axisBase > 0 ? +_px2pct(_pxMin - _pxPad).toFixed(2) : 0,
        max: _axisBase > 0 ? +_px2pct(_pxMax + _pxPad).toFixed(2) : 1,
        name: "涨跌幅%（按最近一日昨收）", nameTextStyle: { color: "#8b949e", fontSize: 9 },
        axisLabel: { color: "#8b949e", fontSize: 9, formatter: _pctFmt },
        splitLine: { show: false } },
      // 2) 量能轴（原 index=1；插了 % 轴后顺延）
      _imNorm
        ? { type: "value", gridIndex: 1, position: "right", min: -1.05, max: 1.05, splitNumber: 2,
            name: "量能(日归一)", nameTextStyle: { color: "#8b949e", fontSize: 9 },
            axisLabel: { color: "#8b949e", fontSize: 9,
                         formatter: v => (v > 0.9 ? "放量" : v < -0.9 ? "缩量" : "") },
            splitLine: { lineStyle: { color: "rgba(139,148,158,.10)" } } }
        : { type: "value", gridIndex: 1, position: "right", min: -_vLim, max: _vLim, splitNumber: 2,
            name: "累计对比(亿)", nameTextStyle: { color: "#8b949e", fontSize: 9 },
            axisLabel: { color: "#8b949e", fontSize: 9,
                         formatter: v => (v > 0 ? "+" : "") + v.toFixed(0) },
            splitLine: { lineStyle: { color: "rgba(139,148,158,.10)" } } },
      ..._imExtraAxes,
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1], filterMode: "none" },
    ],
    series: [
      // 2026-12-02 owner：「纵轴显示涨幅百分比」+「0 轴线请画出来」
      // 白线加粗压在日MA之上（趋势线仍最上）；data 改成当日涨跌幅%。
      { name: "分时", type: "line", data: S.px, xAxisIndex: 0, yAxisIndex: 0,
        sampling: "lttb", z: 5,
        symbol: "none", showSymbol: false,
        lineStyle: { width: 1.6, color: "#f0f6fc", shadowBlur: 2,
                     shadowColor: "rgba(240,246,252,.25)" },
        markLine: {
          silent: true, symbol: "none",
          lineStyle: { color: "rgba(139,148,158,.45)", type: "dashed", width: 1 },
          label: { show: false },
          data: sepLines.concat(_axisBase > 0 ? [{
            yAxis: +_axisBase.toFixed(2),
            lineStyle: { color: "rgba(230,237,243,.55)", type: "solid", width: 1 },
            label: { show: true, formatter: "0%", position: "insideEndTop",
                     color: "#8b949e", fontSize: 9 },
          }] : []),
        } },
      /* 日线均线 5/13/21（按天横线，不同颜色）——与多窗口日MA同色系 */
      { name: "日MA5", type: "line", sampling: "lttb", data: _dm5, xAxisIndex: 0, yAxisIndex: 0,
        symbol: "none", connectNulls: false, z: 4,
        lineStyle: { width: _wMa5, color: _cMa5 },
        // 走平上翘：只在**末端**点一个 ▲（不覆盖整条线/K线）
        ...((() => {
          if (_mf5.state !== "flat_turn_up") return {};
          let _li = -1;
          for (let i = _dm5.length - 1; i >= 0; i--) { if (_dm5[i] != null) { _li = i; break; } }
          if (_li < 0) return {};
          return { markPoint: { silent: true, symbol: "triangle", symbolSize: 9,
            itemStyle: { color: MA5_TURNUP_COLOR }, label: { show: false },
            data: [{ coord: [S.xs[_li], _dm5[_li]], name: "走平上翘" }] } };
        })()) },
      { name: "日MA13", type: "line", sampling: "lttb", data: _dm13, xAxisIndex: 0, yAxisIndex: 0,
        symbol: "none", connectNulls: false, z: 3,
        lineStyle: { width: 1.1, color: "#ffd000" } },
      { name: "日MA21", type: "line", sampling: "lttb", data: _dm21, xAxisIndex: 0, yAxisIndex: 0,
        symbol: "none", connectNulls: false, z: 3,
        lineStyle: { width: 1.1, color: "#ef39b2" } },
      /* 2026-11-26 owner：再加一条 34 日线（与多窗口日MA34 同色——同花顺绿） */
      { name: "日MA34", type: "line", sampling: "lttb", data: _dm34, xAxisIndex: 0, yAxisIndex: 0,
        symbol: "none", connectNulls: false, z: 3,
        lineStyle: { width: 1.1, color: "#16c060" } },
      /* 2026-11-27 owner：再追加 55 日线（蓝，与多窗口日MA55 同色） */
      { name: "日MA55", type: "line", sampling: "lttb", data: _dm55, xAxisIndex: 0, yAxisIndex: 0,
        symbol: "none", connectNulls: false, z: 3,
        lineStyle: { width: 1.1, color: "#2b8ed6" } },
      /* 价格平滑线（黄）：30 点均线，用于看"趋势"而不是被 1 分钟噪声带节奏。
         2026-12-02 owner：「黄色的线显得太粗」——2px + 4px 外发光 → 1.2px 实线。 */
      { name: "平滑(30分)", type: "line", data: _pmaPx, xAxisIndex: 0, yAxisIndex: 0,
        symbol: "none", showSymbol: false, sampling: "lttb", z: 6,
        lineStyle: { width: 1.2, color: "#f0b90b" } },
      /* 量能对比（2026-11-25 owner：照参考图的"驼峰"效果）：
         零轴上方红面积 = 该分钟比昨日同分钟**放量**的部分；下方绿面积 = 缩量部分；
         黄线 = 当日 5 分钟均量（逐日重置）。三条都用 same category 轴，日分隔线同款。 */
      { name: "放量", type: "line", data: posData, xAxisIndex: 1, yAxisIndex: 2,
        sampling: "lttb",
        symbol: "none", smooth: true, connectNulls: false, z: 3,
        lineStyle: { width: 0.8, color: "rgba(248,81,73,.65)" },
        areaStyle: { color: "rgba(248,81,73,.50)", origin: 0 },
        markLine: sepLines.length ? {
          silent: true, symbol: "none",
          lineStyle: { color: "rgba(139,148,158,.35)", type: "dashed", width: 1 },
          label: { show: false }, data: sepLines } : undefined },
      { name: "缩量", type: "line", data: negData, xAxisIndex: 1, yAxisIndex: 2,
        sampling: "lttb",
        symbol: "none", smooth: true, connectNulls: false, z: 3,
        lineStyle: { width: 0.8, color: "rgba(46,160,67,.65)" },
        areaStyle: { color: "rgba(46,160,67,.50)", origin: 0 } },
      { name: "累计均线", type: "line", xAxisIndex: 1, yAxisIndex: 2,
        symbol: "none", connectNulls: false, z: 4,
        lineStyle: { width: 1, color: "#f0b90b" },
        data: volBase.map((v, i) => {
          if (i > 0 && S.dates[i] !== S.dates[i - 1]) return null;   // 日界线断开
          const from = Math.max(0, i - 9);
          const w = volBase.slice(from, i + 1)
            .filter((x, j) => x != null && S.dates[from + j] === S.dates[i]);
          return w.length >= 3 ? +(w.reduce((x, y) => x + y, 0) / w.length).toFixed(_vPrec) : null;
        }) },
      ..._imExtraSeries,
    ],
  });
  inst.resize();
}

function _bindImZoomSync() {
  const list = _imCodes.map(c => _imCharts[c]).filter(Boolean);
  if (list.length < 2) return;
  let syncing = false;
  list.forEach(src => {
    if (src.__imZoomBound) return;
    src.__imZoomBound = true;
    src.on("dataZoom", (e) => {
      if (syncing) return;
      syncing = true;
      try {
        const b = e && e.batch ? e.batch[0] : e;
        const st = (b && b.start != null) ? b.start : (e && e.start);
        const en = (b && b.end != null) ? b.end : (e && e.end);
        if (st != null && en != null) {
          list.forEach(dst => {
            if (dst === src) return;
            try { dst.dispatchAction({ type: "dataZoom", start: st, end: en }); } catch (err) { }
          });
        }
      } catch (err) { }
      setTimeout(() => { syncing = false; }, 60);
    });
  });
}

window.addEventListener("resize", () => {
  Object.values(_imCharts).forEach(c => { try { c.resize(); } catch (e) { } });
});

async function init() {
  // 首先获取 DOM 元素（此时 DOM 已完全加载）
  // 2026-10-20：启动标记（0ms）写进慢调用日志 ⇒ 能确认 WebView2 是否加载了新版 app.js
  _reportSlow("app_boot_20261224e", 0);   // 启动标记换日戳=P2-3/5/6 上线证据
  _initScrollPerf();                       // 2026-12-17：滚动期间延迟重绘（见 _deferHeavy）
  // 2026-11-23（P2-5）：echarts（~1MB）空闲预热。已是按需加载（首屏不阻塞），但首次开图
  // 要现场下载+解析 1MB（冷开图可感到顿挫）⇒ 启动后浏览器空闲期先拉下来编一遍，
  // 用户第一次开 K 线即热。requestIdleCallback 缺席时退化 setTimeout；失败静默不碍启动。
  const _ric = window.requestIdleCallback || ((fn) => setTimeout(fn, 1500));
  _ric(() => { try { _ensureEcharts(); } catch (e) { /* 静默 */ } }, { timeout: 4000 });
  // 2026-11-22（P2-5）：重点关注/猎手标红/周线MACD上次轮巡 已**并入 load_day 响应**
  // （原这里 3 个独立 apiCall 与首帧扇出挤 6 个在飞名额）⇒ 由 loadAndRender 统一应用。
  // 后端键缺失时三函数各自回退原端点（见 loadFocusCodes/loadRedMarks/loadWeeklyMacdLastStatus 的 pre 参数）。
  _vpSyncButtons();   // 密集成交区按钮按 localStorage 里的持久状态显示（默认关）
  dateSelect = document.getElementById("dateSelect");
  refreshBtn = document.getElementById("refreshBtn");
  autoPoll = document.getElementById("autoPoll");

  if (!dateSelect || !refreshBtn || !autoPoll) {
    statusEl("⚠️ HTML 结构不完整（缺少关键元素），请检查 index.html", "err");
    return;
  }

  // 侧栏 tab 切换
  document.querySelectorAll(".sidebar-item[data-tab]").forEach(si => {
    si.addEventListener("click", () => {
      switchTab(si.dataset.tab);
      // 图表 tab：切过去时初始化未渲染的 ECharts（首次 lazy init）
      if (si.dataset.tab === "charts") setTimeout(resizeAllEch, 120);
      // 选股猎手 tab：首屏补拉板块市值排名（后端 SWR，已有旧值会立返）
      if (si.dataset.tab === "hunter") boardMktcapTick(true);
    });
  });
  dateSelect.addEventListener("change", () => {
    if (dateSelect.value) {
      // 用户手动选日期（非初始默认赋值）→ 记录，避免自动切回今天覆盖用户选择
      if (dateSelect.value !== todayStr()) userPinnedDate = true;
      const _pd = document.getElementById("pbScanDate");   // 建仓面板日期跟随全局选中日
      if (_pd) _pd.value = dateSelect.value;
      const _od = document.getElementById("oscDayDate");   // 每日选股记录面板同款跟随
      if (_od) _od.value = dateSelect.value;
      // 板块星轨图是「截至所选日期」的，切日期时若正在猎手页则重画（隐藏时画会拿到 0 尺寸）
      const _act = document.querySelector(".sidebar-item.active");
      if (_act && _act.dataset.tab === "hunter") { loadSectorStars(); loadSectorMaBreadth(); }
      loadAndRender(dateSelect.value, false);
    }
  });
  refreshBtn.addEventListener("click", () => {
    if (dateSelect.value) loadAndRender(dateSelect.value, false);
  });
  // 自动盘买入人工确认闸：确认/拒绝按钮事件委托 + 初始拉取（全局轮询在 startLivePoll）
  initBuyConfirmEvents();
  // 选股猎手运行按钮 + 历史日期下拉
  const hunterBtn = document.getElementById("hunterRunBtn");
  if (hunterBtn) hunterBtn.addEventListener("click", () => loadHunter(true));
  const hunterRegen = document.getElementById("hunterRegenBtn");
  if (hunterRegen) hunterRegen.addEventListener("click", regenerateHunter);
  initHunterDates();
  // 2026-09-01: 选股猎手 tab 主要指数已删除，移除 loadIndices 初始化与 60s 轮询（loadIndices 函数保留供兼容）
  autoPoll.addEventListener("change", () => {
    if (autoPoll.checked) {
      startPoll();
      if (state.date === todayStr()) { startLivePoll(); }   // 信号已并入 live 那一拍
    } else {
      stopPoll();
      stopLivePoll();
    }
  });
  // 首次用户交互解锁音频（autoplay 政策兜底）
  document.addEventListener("pointerdown", () => ensureAudio(), { once: true });

  let dates;
  statusEl("初始化中...");
  /* 首次 `available_dates` 决定整页能不能起来：原来**只试一次**（10s 超时），后端冷启动
     （import 链 + 预热线程抢 GIL）稍慢一点，页面就直接"无法连接后端"并 return —— 白开一次。
     2026-10-22：改成**重试 4 次**（每次 8s），只有连续失败才判定真的连不上。 */
  let _bootErr = null;
  for (let _att = 0; _att < 4; _att++) {
    try {
      const timeoutPromise = new Promise((_, reject) =>
        setTimeout(() => reject(new Error("available_dates 请求超时（后端未响应）")), 8000)
      );
      dates = await Promise.race([apiCall("available_dates"), timeoutPromise]);
      if (dates && dates.length) { _bootErr = null; break; }
      _bootErr = new Error("后端返回空日期列表（daily_review_*.json 尚未生成？）");
    } catch (e) {
      _bootErr = e;
    }
    if (_att < 3) {
      statusEl(`初始化中…（后端冷启动，第 ${_att + 2} 次重试）`);
      await sleep(1500);
    }
  }
  if ((!dates || !dates.length) && _bootErr) {
    statusEl("无法连接后端：" + _bootErr.message + "（请确保用 python gui.py 启动）", "err");
    return;
  }
  if (!dates || !dates.length) {
    statusEl("未找到 daily_review_*.json，请先运行 daily_review.py", "err");
    return;
  }
  dates.forEach(d => {
    const opt = document.createElement("option");
    opt.value = d; opt.textContent = d;
    dateSelect.appendChild(opt);
  });
  dateSelect.value = dates[0];
  document.getElementById("dateTag").textContent = dates[0];

  await loadAndRender(dates[0], false);
  _pbSyncScanDate();   // 建仓面板日期选择器默认=当前选中日
  _oscSyncDayDate();   // 每日选股记录面板日期默认=当前选中日
  startPoll();
  // 📈 年限宽度懒启动：默认页面是「总览」，面板在「手动盘」里 ⇒ 切到该 tab 再拉
  //（首次要全量解析 5500 个日线缓存 ≈10~20s，别让它和首屏抢 CPU）。
  // 启动时今天可能尚无数据导致停在历史日 → 立即检查一次，今天就绪则自动切回
  maybeAutoSwitchToToday();
}

document.addEventListener("DOMContentLoaded", () => {
  // 顶部横幅（告警/指数背离）是 fixed 浮层，会压住首屏内容（2026-10-09 owner：提示栏挡视野）。
  // 依其实测高度设 `--top-banner-h`（含与 topbar 的 6px 间隙），由 `.content` 顶部留白消费。
  const _tb = document.getElementById("topBanners");
  if (_tb) {
    /* 2026-10-28 owner：「整个界面在跳」。横幅是 fixed，内容区 top = 38px + 横幅实测高；
       原来每次 ResizeObserver 回调都无脑写 CSS 变量，横幅一旦重建（innerHTML 先清后写、
       或内容在两态之间来回），`--top-banner-h` 就在 0 与 N 之间抖 ⇒ **整页上下跳**。
       现在：① 值没变就不写；② 量到 0 先延迟 600ms 复核（避开重建瞬间），确认为空才收起来。 */
    let _lastH = null, _zeroTimer = null;
    const _apply = (h) => {
      if (h === _lastH) return;
      _lastH = h;
      document.documentElement.style.setProperty("--top-banner-h", h > 0 ? (h + 6) + "px" : "0px");
    };
    const _reserve = () => {
      const h = _tb.offsetHeight;
      if (h > 0) {
        if (_zeroTimer) { clearTimeout(_zeroTimer); _zeroTimer = null; }
        _apply(h);
        return;
      }
      if (_zeroTimer) return;                 // 已经排了复核，别叠加
      _zeroTimer = setTimeout(() => { _zeroTimer = null; _apply(_tb.offsetHeight); }, 600);
    };
    if (window.ResizeObserver) new ResizeObserver(_reserve).observe(_tb);
    _reserve();
  }
  // ===== 投递层诊断（2026-10-10）=====
  // 结论已拿到（见 t_io/logs/gui_thread_dumps.log 与 tmp/parse_thread_dump.py）：
  // 一次卡死现场 68 线程里 **25 个堵在 pywebview 的返回路径**（21 个在
  // `edgechromium.py:160 semaphore.acquire()`、4 个在 `:152 self.webview.Invoke`），
  // 另有 12 个在 pandas、4 个在网络。pinpoint 已足够，故**大幅降载**，避免埋点自己
  // 给被测的队列添堵（每个 js_api 调用都会新起一个线程 + 占用一次 UI 线程返回通道）：
  //  · jsblock：保留（纯 JS 侧，零桥接调用，不添载）。
  //  · ping   ：2s → **10s**，且改走 `apiCall` ⇒ **受在飞上限约束**，不再绕过限流。
  //    （2026-11-22 P0-7 起再降为**被动触发**：桥健康时跳过不发，见下方 setInterval 处注释。）
  //  · dump_threads：**取消自动触发**（一次写 100KB+ 栈、且它本身是个 js_api 调用）。
  //    需要时手工调 `dump_threads()`（或临时把下面的开关打开）。
  const _AUTO_DUMP = false;   // 需要再抓栈现场时改 true
  // ⚠️ 必须节流：jsblock 在卡顿时可能**每 250ms 就触发一次**，而每次上报都是一次 js_api 调用
  // （新起线程 + 占用 UI 线程返回通道）⇒ 埋点自己会变成主要负载来源。2s 内至多一次。
  let _lastDiagAt = 0;
  _hqDiag = _diagReport;   // 给顶层（猎手实时行情那条链）用，见 hunterQuoteCache 处注释
  function _diagReport(kind, value, note) {
    const now = Date.now();
    if (now - _lastDiagAt < 2000) return;
    _lastDiagAt = now;
    // P2-3：走 _reportDiag（带 tab+rid、吞 rejection）；不占 apiCall 在飞名额（诊断不该挤业务）
    _reportDiag(kind, value, note || "");
  }
  let _lastTick = performance.now();
  setInterval(() => {
    const now = performance.now();
    const gap = now - _lastTick;
    _lastTick = now;
    // ⚠️ **窗口不可见时 Chromium 会把定时器节流到 ~1s/次、后台久了更狠** ⇒ gap 恒 ~1000ms，
    //    每条都记成 jsblock 751ms（2026-10-22 实测：日志里连续几十条，看着像主线程一直堵）。
    //    节流不是卡顿，别污染诊断日志，也别拿它当"界面卡死"的证据。
    const _vis = (document.visibilityState || "visible") === "visible";
    if (gap > 1000 && _vis) _diagReport("jsblock", gap - 250, "JS main thread blocked");
    // >60s 的间隔只可能是休眠/挂起（普通渲染不会卡这么久）⇒ 恢复后重新错峰，避免惊群
    if (gap > 60000 && _vis) _onWakeFromSleep(gap);
  }, 250);

  /* 页面从后台切回前台（2026-10-22）：隐藏期间定时器被节流、轮询几乎停摆，回来时按"休眠恢复"
     重排一次 —— 否则会看到一屏旧数据，且所有轮询在同一瞬间齐发（惊群）。
     2026-11-22 P1-10：隐藏期间各渲染函数只更新 state 没写 DOM ⇒ 回可见按最新 state 补画一帧
     （轮询与告警逻辑一律不动；各渲染函数内部仍有 tab 闸，画不画由它们自己判）。 */
  let _hiddenAt = 0;
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      const _g = _hiddenAt ? Date.now() - _hiddenAt : 0;
      _hiddenAt = 0;
      if (_g > 60000) _onWakeFromSleep(_g);
      // P2-6 配套：隐藏期降过频的轮询立即补一拍（否则短隐藏后数据最长停 30s）。
      // pricealert（hiddenKeep）不补——它本就没降频；flying 闸防与在飞 tick 叠加。
      Object.keys(_liveTimers).forEach((n) => {
        const s = _liveTimers[n];
        if (!s || s.stopped || s.hiddenKeep || !s.tickFn) return;
        if (s.interval) clearTimeout(s.interval);
        s.interval = setTimeout(s.tickFn, 0);
      });
      _repaintAfterHidden();
    } else {
      _hiddenAt = Date.now();
    }
  });
  let _dumpedAt = 0;
  // P0-7（2026-11-22）：诊断 ping **被动化**。原先 10s 常驻 —— 全局在飞名额仅 6 个，
  // 它常年白占其一（~1/5 桥容量），桥拥堵时连它自己也被排队（ping avg 5.7s 的假象）。
  // 错位论证同后端 `_INDICES_TTL`（gui.py）：业务轮询本身每 10s 就在过桥，桥健康时
  // ping 是纯冗余 ⇒ 仅当**最近一次 apiCall 耗时 > 3000ms**（桥已拥堵，需要空端点
  // 探针定位）或 URL 带 `?diag=1`（排查模式，恢复常驻）时才真发，否则跳过不占名额。
  // 250ms 的 jsblock 看门狗保留不动。
  const _diagMode = (() => {
    try { return new URLSearchParams(location.search || "").get("diag") === "1"; }
    catch (e) { return false; }
  })();
  setInterval(async () => {
    if (!_diagMode && _lastApiMs <= 3000) return;   // 桥健康：跳过，不占在飞名额
    const t0 = performance.now();
    try {
      await apiCall("ping");     // 走 apiCall ⇒ 受 _API_MAX_INFLIGHT / 超时约束
    } catch (e) { return; }
    const dt = performance.now() - t0;
    if (dt > 300) _diagReport("ping", dt, "empty-endpoint round trip");
    if (_AUTO_DUMP && dt > 3000 && Date.now() - _dumpedAt > 60000) {
      _dumpedAt = Date.now();
      try { window.pywebview.api.dump_threads(`ping=${Math.round(dt)}ms`); } catch (e) { }
    }
  }, 10000);

  // pywebview 桥接脚本可能在 DOMContentLoaded 之后才注入，等待 pywebviewready / 轮询兜底
  statusEl("尝试连接后端...");
  /* 2026-10-27：独立「两市成交额」窗口（后端 `open_turnover_window` 用 `?mode=turnover` 打开）
     走的是一条**极简启动路径** —— 不跑 init()。
     原因：init() 会拉 available_dates、loadAndRender、起全套轮询；副窗口只需要画成交额，
     白跑一遍会把 apiCall 通道和 CPU 都占掉（主窗口还要正常用）。用 URL 判定而不是
     "加载完再切模式"，才能连这次初始化都省掉。 */
  let _bootMode = "";
  try { _bootMode = new URLSearchParams(location.search || "").get("mode") || ""; }
  catch (e) { _bootMode = ""; }
  const _bootEntry = () => ((_bootMode === "turnover") ? turnoverEnterWindowMode()
    : (_bootMode === "intraday") ? intradayEnterWindowMode()
    : (_bootMode === "sector_ma") ? sectorMaEnterWindowMode()
    : (_bootMode === "multi") ? mwWindowIdleBoot() : init());
  if (_apiReady()) {
    _bootEntry();
    return;
  }
  let booted = false;
  const doBoot = () => {
    if (booted) return;
    if (_apiReady()) { booted = true; _bootEntry(); }
  };
  window.addEventListener("pywebviewready", doBoot);
  const t = setInterval(() => { doBoot(); if (booted) clearInterval(t); }, 250);
  const timeout = setTimeout(() => {
    if (!booted) {
      clearInterval(t);
      statusEl("⚠️ 后端连接失败（可能 gui.py 未启动或已崩溃，请检查进程）", "err");
    }
  }, 8000);
  setTimeout(() => {
    if (!booted) {
      clearInterval(t);
      clearTimeout(timeout);
      doBoot();
    }
  }, 8000);
  refreshScreenerPresets();   // 启动时回填「筛选预设」下拉
  initSidebarSummary();       // 侧栏盈亏汇总默认收起
});

/* ══════════════════════════════════════════════════════════════════════
   多窗口看盘（2026-10-21 owner）
   「持仓 30 分钟风险体检」上的按钮 → 3×2 六宫格，每格自选一只票的 **5 分 K**，
   开着就每 2 秒刷新一次（收盘后后端不再出网，自然降频）。

   数据走 `load_multi_chart(codes, "min5", 90)`：一次请求拿 6 只票的实时尾，
   每只**只回 90 根**（单图是 3200 根深档）⇒ 6 格一轮约 60KB，而不是 6×100KB。
   后端复用单图那套 SWR（缓存新鲜秒回、过期后台刷、本次先回旧帧）⇒ 任何一格卡住
   都不会拖住别的格，也不会把主线程冻住。
   ══════════════════════════════════════════════════════════════════════ */
const MW_N = 9;                 // 3×3（2026-10-21 owner：六宫格→九宫格）
/* 2026-10-26 owner：「需要有按钮我可以选择 3×3 / 3×2」。
   ⚠️ MW_N 仍是**存票上限**（9 个位置都保存），布局只决定这一屏画几只：
      切到 3×2 时后 3 只的选择不丢，切回 3×3 原样回来；也**不去请求**看不见的那 3 只
      （每轮少 1/3 的取数与渲染，见 mwTick）。 */
const MW_LS_LAYOUT = "multiWatchLayout";
let mwLayout = "3x3";
// 2026-11-03 owner：多窗口支持 2×2（4 格）—— 2 列 × 2 行，每格更大
const mwN = () => (mwLayout === "3x2" ? 6 : mwLayout === "2x2" ? 4 : 9);
const MW_LS_KEY = "multiWatchCodes";
const MW_LS_PERIOD = "multiWatchPeriod";   // 2026-11-04：5/10/30/60 分钟
const MW_PERIOD_LABEL = { min5: "5分", min10: "10分", min15: "15分", min30: "30分",
  min60: "60分", min120: "120分", day: "日", week: "周" };
let mwPeriod = "min5";
let _mwRemotePeriod = null;
const MW_PERIOD_MS = 2000;      // 2026-12-21 owner「能不能再快些」：4s→2s；K线帧仍按后端4.6s缓存，现价走快速价格通道
// 2026-10-25：48 → 96。48 根 5 分钟 = 正好一个交易日 ⇒ 窗口里没有"前一日收盘"，
// 新加的「0 轴（昨收）」会整条为空（VWAP 不受影响）。96 根 = 2 个交易日，
// 今天那条 0 轴才拿得到基准；代价是每格多 ~48 根，9 格也就多几十 KB。
const MW_TAIL = 96;
/* 各大指数（2026-10-21 owner：多窗口要能看指数）。带市场前缀，后端 `_tx_symbol`
   原样吃；⚠️ 不能用「裸 6 位」表示 —— `000001` 是平安银行，不是上证指数。 */
const MW_INDEXES = [
  { code: "sh000001", name: "上证指数" },
  { code: "sz399001", name: "深证成指" },
  { code: "sz399006", name: "创业板指" },
  { code: "sh000688", name: "科创50" },
  { code: "sh000300", name: "沪深300" },
  { code: "sh000905", name: "中证500" },
  { code: "sh000852", name: "中证1000" },
  { code: "sh000016", name: "上证50" },
  { code: "bj899050", name: "北证50" },
];

/* 选中的值 → 规范码：`sh000001` 原样保留（指数），裸 6 位当个股。 */
function _mwNormCode(raw) {
  const s = String(raw || "").trim().toLowerCase();
  const m = s.match(/^(sh|sz|bj)(\d{6})$/);
  if (m) return m[1] + m[2];
  const d = s.match(/(\d{6})/);
  return d ? d[1] : "";
}             // 每格只画最后 48 根 = 5 分 K 的一个交易日（owner：别显示太多 K 线）
let mwCodes = [], mwInsts = [], mwTimer = null, mwBusy = false;
/* 2026-12-14 owner：「一直没有更新」——GUI 主线程卡死时（gui_freeze.log 实测一次停 48s），
   `apiCall` 的 Promise 永远不 resolve ⇒ mwBusy 永久 true ⇒ 之后每拍都被单飞闸挡掉，
   多窗口就此停摆（连卡死恢复后也不恢复）。这里记开始时刻，超 15s 视为卡死、强制放行。 */
let mwBusyAt = 0;
const MW_BUSY_TIMEOUT_MS = 15000;
/* 2026-11-05：每格的**渲染签名** —— 数据/缩放/画框都没变就跳过 setOption。
   4s 一跳、6 格全量重画，盘前/盘后数据根本不变，没必要反复走 ECharts（notMerge 重建）；
   跳过渲染后 JS 主线程空出来，pywebview 的返回通道也不堵（这是"多窗口卡死"的主因之一）。 */
let mwSig = [];
/* 2026-12-20：双击多窗口日 K 某根 → 当日分时图。保存每格最近一帧数据（含日期/OHLC）与悬停日。 */
let mwSeriesData = [];
let mwHoverDay = [];
/* 2026-11-05：每只票**后端帧签名**（sig）—— 传给后端，没变就不回序列（省 ~30KB/格/跳）。 */
let mwFrameSig = {};
// 2026-11-04：多窗口记忆（后端共享状态）——独立原生窗口与主窗口 origin 可能不同，
// localStorage 不通，而主窗口开窗时还会用内存 codes 当 seed 覆盖看盘窗自己的列表。
let _mwRemoteCodes = null, _mwRemoteLayout = null;
/* 2026-11-13：多窗口下拉的**选股池成员**（避风港湾）。由 `load_pool_members` 一次取回，
   开窗时刷新一次即可（池子变动不频繁；用户在池里加票后重开窗口就生效）。 */
let _mwPools = { shelter: [], abnormal: [] };
/* 2026-10-26 owner：「可以通过鼠标滚轮放大或者缩小」——每格独立的 dataZoom 状态。
   ⚠️ 必须**存在外面**：`mwTick` 每 2 秒用 `notMerge:true` 重画一次，
      不把 start/end 重新喂进去，用户滚出来的缩放每一跳都会被冲掉。
   换票 / 重开窗口时清空（见 `mwPick` 与 `_mwBuildCells`）。 */
let mwZoom = [];

/* 2026-12-17 owner：「取消多窗口看盘中的均线闪烁 太闪眼了」——
   上方最近均线突破闪烁整套状态/定时器/叠层已删除；这里只保留 MACD 正柱闪烁的格元信息。 */
let _mwFlashCells = {};   // 格下标 → {inst, stateKey, macdPos, macdIdx, macdVal}
let _mwWarmTimer = null;  // 2026-12-16：首帧/新格 warming ⇒ 快速补拍（600ms）定时器
let _mwWarmCount = 0;     // 连续 warming 补拍次数上限（防坏码永久 600ms 重试）

/* 记住某一格用户滚出来的缩放窗口，供下一次 `mwTick` 重画时还原。
   只在用户交互时更新；程序化 setOption 若也触发，带回的是同一个 start/end，存回去无害。 */
function _mwBindZoom(i, inst) {
  try {
    inst.on("dataZoom", (ev) => {
      const z = (ev && ev.batch && ev.batch[0]) || ev || {};
      if (typeof z.start === "number" && typeof z.end === "number") {
        mwZoom[i] = { start: z.start, end: z.end };
      }
      // 缩放改变了 MACD 柱像素位置 ⇒ 重放闪烁高亮框
      try {
        const _run = () => {
          const c = _mwFlashCells[i];
          if (c && c.inst === inst) _mwMacdPulsePlace(i, c);
        };
        if (typeof requestAnimationFrame === "function") requestAnimationFrame(_run);
        else setTimeout(_run, 0);
      } catch (e2) { /* 忽略 */ }
    });
  } catch (e) { /* 桩环境忽略 */ }
}

/* 选股候选：**优先体检持仓**（带名称），体检还没回来时退回 `state.quotes`
   （那是 10s 轮询顺手拉的持仓+股池行情，通常比体检先到）。
   2026-10-21 owner 报「点了多窗口看盘无法选择股票」—— 根因就是只认 `_obLast`，
   而体检首帧常常是 pending（`ob.stocks` 为空）⇒ 下拉里只剩一个占位项。 */
function _mwHoldings() {
  const out = [];
  const seen = new Set();
  const push = (code, name) => {
    const c = String(code || "").split("_")[0].trim();
    const m = c.match(/^(\d{6})$/);
    if (!m || seen.has(m[1])) return;
    seen.add(m[1]);
    out.push({ code: m[1], name: String(name || "") });
  };
  const st = (_obLast && _obLast.stocks) || [];
  st.forEach(s => push(s && s.code, (s && s.name) || ""));
  (state.quotes || []).forEach(q => push(q && q.code, (q && (q.name || q.名称)) || ""));
  return out;
}

/* 后端共享状态（2026-11-04）：多窗口**记忆上次打开的股票/布局**的唯一真源。
   老后端没有这两个方法 ⇒ catch 后沿用 localStorage/seed，行为与以前一致。 */
/* 2026-11-13：取一次「避风港湾」成员，给多窗口下拉用。
   轻接口（后端只读状态档，实测 3ms）；老后端没有这个方法 ⇒ 静默跳过，只少一组选项。 */
async function _mwLoadPools() {
  try {
    const d = await apiCall("load_pool_members");
    if (d && Array.isArray(d.shelter)) {
      _mwPools = { shelter: d.shelter, abnormal: d.abnormal || [] };
    }
  } catch (e) { /* 老后端 / 桥未就绪：不下拉这一组，其它功能不受影响 */ }
}

async function _mwSyncFromServer() {
  try {
    const d = await apiCall("load_multi_watch");
    if (d && Array.isArray(d.codes) && d.codes.some(Boolean)) {
      _mwRemoteCodes = d.codes.slice(0, MW_N);
    }
    if (d && d.layout) _mwRemoteLayout = d.layout;
    if (d && d.period) _mwRemotePeriod = d.period;
  } catch (e) { /* 老后端 / 桥未就绪：保持本地 */ }
}

function _mwLoadCodes() {
  let saved = [];
  // 优先级：后端共享状态 > 开窗 seed > 本窗口 localStorage
  if (_mwRemoteCodes && _mwRemoteCodes.some(Boolean)) {
    saved = _mwRemoteCodes.slice();
  } else if (window._mwSeedCodes && window._mwSeedCodes.length) {
    // 独立窗口：主窗口带过来的代码表（本窗口 localStorage 可能是空的，origin 不同）
    saved = window._mwSeedCodes.slice();
  } else {
    try { saved = JSON.parse(localStorage.getItem(MW_LS_KEY) || "[]"); } catch (e) { saved = []; }
  }
  window._mwSeedCodes = null;
  if (!Array.isArray(saved)) saved = [];
  // 老版本存的是 6 格 ⇒ **别因为长度变了就把用户选的全丢掉**：截到 9 后，
  // 空位依次用体检持仓里还没选过的票补齐。
  saved = saved.slice(0, MW_N).map(x => (typeof x === "string" ? x : ""));
  const used = new Set(saved.filter(Boolean));
  for (const h of _mwHoldings()) {
    if (saved.length >= MW_N) break;
    if (used.has(h.code)) continue;
    saved.push(h.code); used.add(h.code);
  }
  while (saved.length < MW_N) saved.push("");
  return saved.slice(0, MW_N);
}

function _mwSaveCodes() {
  try { localStorage.setItem(MW_LS_KEY, JSON.stringify(mwCodes)); } catch (e) { /* 忽略 */ }
  _mwRemoteCodes = mwCodes.slice();                 // 本窗口内的"记忆"立刻生效
  try { apiCall("save_multi_watch", mwCodes, null).catch(() => {}); } catch (e) { /* 忽略 */ }
}

function _mwLoadPeriod() {
  if (_mwRemotePeriod && MW_PERIOD_LABEL[_mwRemotePeriod]) { mwPeriod = _mwRemotePeriod; return; }
  try {
    const v = localStorage.getItem(MW_LS_PERIOD);
    if (v && MW_PERIOD_LABEL[v]) mwPeriod = v;
  } catch (e) { /* 独立窗口 localStorage 不通，用默认 5 分 */ }
}

function _mwPeriodUI() {
  const el = document.getElementById("mwSubTitle");
  const _sec = MW_PERIOD_MS / 1000;
  const _secTxt = Number.isInteger(_sec) ? String(_sec) : _sec.toFixed(1);
  if (el) el.textContent = `${MW_PERIOD_LABEL[mwPeriod] || "5分"} K · 每 ${_secTxt} 秒刷新`
    + (mwPeriod === "day" ? " · 双击日K看当日分时" : "");
  ["min5", "min10", "min15", "min30", "min60", "min120", "day", "week"].forEach(p => {
    const b = document.getElementById("mwPer" + p);
    if (b) b.classList.toggle("primary", mwPeriod === p);
  });
}

/* 2026-11-04 owner：「窗口看盘可以选择 5 分钟 / 30 分钟 / 60 分钟」。
   切周期：清掉每格缩放（根数尺度变了）、重拉数据；选择写本地 + 后端记忆。 */
function mwSetPeriod(p) {
  if (!MW_PERIOD_LABEL[p] || p === mwPeriod) return;
  mwPeriod = p;
  _mwRemotePeriod = p;
  try { localStorage.setItem(MW_LS_PERIOD, p); } catch (e) { /* 忽略 */ }
  try { apiCall("save_multi_watch", null, null, p).catch(() => {}); } catch (e) { /* 老后端 */ }
  mwZoom = [];
  mwSeriesData = []; mwHoverDay = [];   // 2026-12-20：换周期清掉旧日K数据/悬停日
  mwFrameSig = {};       // 2026-11-05：帧 sig 是按周期的 ⇒ 换周期必须重取整帧
  _mwCancelPendingRenders();
  _mwPeriodUI();
  _mwKickTick();
}

function _mwLoadLayout() {
  if (_mwRemoteLayout === "3x3" || _mwRemoteLayout === "3x2" || _mwRemoteLayout === "2x2") {
    mwLayout = _mwRemoteLayout;
    return;
  }
  try {
    const v = localStorage.getItem(MW_LS_LAYOUT);
    if (v === "3x2" || v === "3x3" || v === "2x2") mwLayout = v;
  } catch (e) { /* 独立窗口 localStorage 不通，用默认 3×3 */ }
}

/* 布局落到 DOM：格子的行数 + 两个按钮的选中态（不重建格子，重建由调用方负责）。 */
function _mwApplyLayoutUI() {
  const grid = document.getElementById("multiWatchGrid");
  if (grid) {
    grid.classList.toggle("mw-r2", mwLayout === "3x2" || mwLayout === "2x2");
    grid.classList.toggle("mw-c2", mwLayout === "2x2");   // 2 列（3x3/3x2 都是 3 列）
  }
  const a = document.getElementById("mwLay3x3"), b = document.getElementById("mwLay3x2");
  const c = document.getElementById("mwLay2x2");
  if (a) a.classList.toggle("primary", mwLayout === "3x3");
  if (b) b.classList.toggle("primary", mwLayout === "3x2");
  if (c) c.classList.toggle("primary", mwLayout === "2x2");
}

/* 2026-12-16 owner：「多窗口看盘在切换 2*2 3*3 3*2 窗口时更新很慢」：
   ① 原来每次切布局都 `_mwBuildCells()` —— 把 9 个 ECharts dispose 再重建 + 清空所有图，
      已画好的格子也要重新等 4s 轮询才出图；
   ② 且紧接着的 `mwTick()` 若撞上在飞的一拍会被 `mwBusy` 直接挡掉，得再等下一拍（最多 4s+）。
   现在：DOM 始终建满 9 格，切布局只改 CSS 布局类 + 显示/隐藏多余格（旧图实例与数据全保留，
   立刻可见），并 `_mwKickTick()` 立即补一拍（busy 时 400ms 后自动重试）。 */
function _mwApplyLayoutVisible() {
  const host = document.getElementById("multiWatchGrid");
  if (!host) return;
  const cells = host.querySelectorAll(".mw-cell");
  const n = mwN();
  for (let i = 0; i < cells.length; i++) cells[i].style.display = (i < n) ? "" : "none";
}

/* 标题栏按钮：切换 3×3 / 3×2 / 2×2。只切可见性+布局类（不重建格子/不销毁图），立刻拉一拍。 */
function mwSetLayout(lay) {
  const v = (lay === "3x2" || lay === "2x2") ? lay : "3x3";
  if (v === mwLayout) return;
  mwLayout = v;
  _mwRemoteLayout = v;
  try { localStorage.setItem(MW_LS_LAYOUT, v); } catch (e) { /* 忽略 */ }
  try { apiCall("save_multi_watch", null, v).catch(() => {}); } catch (e) { /* 老后端 */ }
  _mwApplyLayoutUI();
  _mwApplyLayoutVisible();
  _mwApplyGridHeights();   // 3×3 ↔ 更大格子：主图/副窗配比立即切换（不重建 series）
  // 布局类变了 ⇒ 可见格尺寸变了，立刻 + 下一帧各 resize 一次；显示出来的旧格也补一次
  requestAnimationFrame(() => _mwResizeCharts());
  setTimeout(_mwResizeCharts, 80);
  _mwKickTick();
}

async function openMultiWatch() {
  const win = document.getElementById("multiWatchWin");
  if (!win) return;
  win.style.display = "flex";
  await _mwSyncFromServer();                        // 先取后端记忆，再决定票/布局
  await _mwLoadPools();                             // 避风港湾成员（下拉里的「🛡 避风港湾」组）
  mwCodes = _mwLoadCodes();
  _mwLoadLayout();
  _mwLoadPeriod();
  _mwBuildCells();
  _mwPeriodUI();
  _mwBindDrag(win);
  _mwBindInteractWatch();
  _mwRefreshBoxes(true);
  mwTick();
  if (mwTimer) clearInterval(mwTimer);
  mwTimer = setInterval(mwTick, MW_PERIOD_MS);
  // 两市成交额小卡：10 秒一跳；关窗/关浮层时停
  mwTurnTick();
  if (mwTurnTimer) clearInterval(mwTurnTimer);
  mwTurnTimer = setInterval(mwTurnTick, 10000);
  // 证券/银行/保险 涨幅：同样 10 秒（2026-11-21 owner）
  // 2026-11-22 P1-9：与成交额小卡**错峰 5s** —— 两个 10s setInterval 同相位齐发，
  // 每 10s 双桥并发互相排队；kick 句柄存下来，关窗时一并清（否则关了窗 5s 后又复活）。
  if (mwSectorKick) clearTimeout(mwSectorKick);
  mwSectorKick = setTimeout(() => {
    mwSectorKick = null;
    mwSectorTick();
    if (mwSectorTimer) clearInterval(mwSectorTimer);
    mwSectorTimer = setInterval(mwSectorTick, 10000);
  }, 5000);
}

/* ===== 多窗口看盘 · 标题栏「两市成交额」行内读数（2026-11-17 owner：
   先做成浮卡「会遮挡」，再按 owner 画的框挪进标题栏中段）=====
   口径沿用原桌面浮窗（浮窗已于 2026-11-17 删除）：
     · 分子 = 腾讯指数实时快照三腿（10 秒级，**含正在走的那根 5min bar**）；
     · 分母 = 上一交易日**同一时刻**累计 —— 后端下发 `prev_cum`（逐 5min 累计曲线），
       由 `core/turnover_base.interp_prev_base` 按当前秒插值后随 `load_turnover_live` 返回。
   ⚠️ 不能拿 `load_market_turnover` 的 `amount` 当分子：那是 5 分钟粒度，最多落后一根 bar，
      与实时分子混用正是 2026-11-17 那次"-61 亿 vs -661 亿"的成因。 */
let mwTurnTimer = null, mwTurnInflight = false, mwTurnBusyAt = 0;
/* 证券/银行/保险 涨幅（2026-11-21 owner：「成交额旁边显示，最好 10 秒刷新」）——
   后端 `load_sector_pcts`（腾讯指数快照三腿，8s 内存缓存）⇒ 10 秒轮询每拍都是新值。 */
let mwSectorTimer = null, mwSectorInflight = false, mwSectorBusyAt = 0;
let mwSectorKick = null;   // P1-9：错峰 5s 的首拍 timeout（关窗时要一并清掉）

async function mwSectorTick() {
  // 同 mwTick 的防卡死：apiCall 卡住超 15s 强制放行，避免永远显示 "—"
  if (mwSectorInflight) {
    if (Date.now() - mwSectorBusyAt < MW_BUSY_TIMEOUT_MS) return;
    mwSectorInflight = false;
  }
  const el = document.getElementById("mwSectorCard");
  if (!el) return;
  mwSectorInflight = true;
  mwSectorBusyAt = Date.now();
  try {
    const d = await apiCall("load_mw_head_stats");
    if (!d || !d.available || (!(d.items || []).length && d.up == null && d.down == null)) {
      el.innerHTML = '<span class="cell-dim">🏦 证券/银行/保险 —</span>';
      return;
    }
    const parts = (d.items || []).map(it => {
      const v = Number(it.pct);
      const up = v >= 0;
      return `<span>${esc(it.name)} <b style="color:${up ? "#f85149" : "#3fb950"}">`
        + `${up ? "+" : ""}${v.toFixed(2)}%</b></span>`;
    });
    // 涨跌家数（2026-11-21 owner）：沪深北合计，红涨绿跌。
    // 2026-12-16：数据源全挂时也保留 ⬆— ⬇—（dim 灰），避免看起来像"功能消失"。
    parts.push(`<span title="沪深京全A 上涨家数"><span style="color:#8b949e">⬆</span> <b style="color:${d.up == null ? "#8b949e" : "#f85149"}">${d.up == null ? "—" : d.up}</b></span>`);
    parts.push(`<span title="沪深京全A 下跌家数"><span style="color:#8b949e">⬇</span> <b style="color:${d.down == null ? "#8b949e" : "#3fb950"}">${d.down == null ? "—" : d.down}</b></span>`);
    // 东财（沪深北全A）是主口径；被限流时后端退到同花顺全A → 韭研口径，如实标注
    if (d.src && d.src !== "eastmoney") {
      const _srcLabel = d.src === "ths" ? "同花顺全A口径" : (d.src === "xgb" ? "韭研口径" : String(d.src));
      const _srcTitle = d.src === "ths"
        ? "东财接口暂不可用，用同花顺全A(沪深京) 的涨跌家数兜底（总/涨/跌家数，口径与东财三腿一致）"
        : "东财接口暂不可用，暂用韭研口径（不含北交所，较东财全A略小）";
      parts.push(`<span class="mw-sep" style="font-size:10px" title="${_srcTitle}">${_srcLabel}</span>`);
    }
    el.innerHTML = "🏦 " + parts.join('<span class="mw-sep">｜</span>')
      + `<span class="mw-sep" style="font-size:10px">${esc(d.ts || "")}</span>`;
  } catch (e) {
    el.innerHTML = '<span class="cell-dim">🏦 证券/银行/保险 —</span>';
  } finally {
    mwSectorInflight = false;
  }
}
/* 2026-12-16：不再从 localStorage 读收起状态（旧键 mw_turn_on="0" 会跨窗口/跨重开永久生效，
   表现为「与昨日成交量插值读数又消失」——2026-12-16 实报）。现在每个新窗口默认展开，
   收起只在本页内存生效；按钮 primary 态同步显示开关状态。 */
let mwTurnOn = true;

function _mwTurnSyncBtn() {
  const b = document.getElementById("mwTurnBtn");
  if (b) b.classList.toggle("primary", mwTurnOn);
}

function _mwFmtYi(v) {
  if (v === null || v === undefined || isNaN(v)) return "—";
  return `${Math.round(v / 1e8).toLocaleString()}亿`;
}
function _mwFmtWan(v) {
  if (v === null || v === undefined || isNaN(v)) return "—";
  return v >= 1e12 ? `${(v / 1e12).toFixed(2)}万亿` : `${Math.round(v / 1e8).toLocaleString()}亿`;
}

function mwToggleTurn() {
  mwTurnOn = !mwTurnOn;
  _mwTurnSyncBtn();
  mwTurnTick();
}

async function mwTurnTick() {
  const el = document.getElementById("mwTurnCard");
  if (!el) return;
  _mwTurnSyncBtn();
  if (!mwTurnOn) { el.style.display = "none"; return; }
  el.style.display = "";
  // 防卡死：上一次调用超 15s 未回（GUI 主线程冻结时常见）⇒ 强制放行本拍
  if (mwTurnInflight) {
    if (Date.now() - mwTurnBusyAt < MW_BUSY_TIMEOUT_MS) return;
    mwTurnInflight = false;
  }
  mwTurnInflight = true;
  mwTurnBusyAt = Date.now();
  try {
    const d = await apiCall("load_turnover_live");
    const amt = document.getElementById("mwTurnAmt");
    const pctEl = document.getElementById("mwTurnPct");
    const dl = document.getElementById("mwTurnDelta");
    const pj = document.getElementById("mwTurnProj");
    const ft = document.getElementById("mwTurnFoot");
    if (!d || !d.available) {
      if (amt) amt.textContent = "—";
      if (pctEl) { pctEl.textContent = (d && d.error) || "取数中…"; pctEl.style.color = "#8b949e"; }
      if (dl) dl.textContent = "";
      if (pj) pj.textContent = "";
      if (ft) ft.textContent = "";
      return;
    }
    if (amt) amt.textContent = _mwFmtYi(d.amount);
    if (pctEl) {
      if (d.pct == null) { pctEl.textContent = "—"; pctEl.style.color = "#8b949e"; }
      else {
        const up = d.pct >= 0;
        pctEl.style.color = up ? MA365_UP : MA365_DOWN;
        pctEl.textContent = `${up ? "+" : ""}${d.pct.toFixed(2)}%`;
      }
    }
    if (dl) {
      dl.textContent = (d.delta == null) ? ""
        : `${d.label || ""}　增量 ${d.delta >= 0 ? "+" : ""}${Math.round(d.delta / 1e8).toLocaleString()}亿`;
    }
    if (pj) pj.textContent = d.projected ? `预计全天 ${_mwFmtWan(d.projected)}` : "";
    if (ft) {
      ft.textContent = `实时 ${esc(d.fetched_at || "")} · 基准 ${esc(d.prev_day || "—")} ${esc(d.hm || "")}`
        + (d.src === "插值" ? "（插值）" : "")
        + (d.bse_included ? " · 含北交所" : "");
    }
  } catch (e) {
    const pctEl = document.getElementById("mwTurnPct");
    if (pctEl) { pctEl.textContent = "读取失败"; pctEl.style.color = "#8b949e"; }
  } finally {
    mwTurnInflight = false;
  }
}

/* ===== 独立原生窗口模式（2026-10-22 owner：多窗口看盘要能**独立于 GUI** 拖动）=====
   页面内浮层是 DOM，**拖不出 WebView 视口**，只能被夹在主窗口里。要挪到别的显示器、
   或主窗口缩到一角而看盘窗保持大，只能是第二个**原生窗口**：后端 `open_multi_window()`
   用 pywebview 开一个加载同一份 index.html 的窗口，加载完成后调本函数把界面切成看盘模式。
   图表/选股/刷新全部复用现有代码，没有第二份实现。 */
let MW_WINDOW_MODE = false;

/* 2026-12-17（GUI 卡顿）：独立多窗口看盘窗走 `?mode=multi` —— 不跑主界面 init/轮询，
   只等后端 loaded 事件调 `mwEnterWindowMode(codes, opts)` 进入看盘模式（main 窗口仍
   正常跑自己的 10s live bundle；看盘窗只跑 4s load_multi_chart + 10s 小卡）。
   若后端 loaded 事件没在 2.5s 内到达，退化为空票列表进入看盘模式（不让窗口白屏）。 */
function mwWindowIdleBoot() {
  try { document.body.classList.add("mw-winmode"); } catch (e) { /* 忽略 */ }
  setTimeout(() => {
    if (!MW_WINDOW_MODE) {
      try { mwEnterWindowMode([], {}); } catch (e) { /* 忽略 */ }
    }
  }, 2500);
}

async function mwEnterWindowMode(codes, opts) {
  if (MW_WINDOW_MODE) return;
  MW_WINDOW_MODE = true;
  // 主窗口把「密集成交区」开关随开窗一起带过来（独立窗口可能是另一个 origin，localStorage 不通）。
  // 后端 `open_multi_window(codes, opts)` 原样透传；没带就沿用 localStorage 里的值。
  if (opts && typeof opts.vp === "boolean") _vpOn = opts.vp;
  _vpSyncButtons();
  // 独立窗口可能是**另一个 origin**（file:// vs http://127.0.0.1）⇒ localStorage 读不到主窗口
  // 里选的票，九格会全是「— 选择标的 —」。所以由后端把主窗口当前的代码表一起带过来。
  if (Array.isArray(codes) && codes.length) {
    window._mwSeedCodes = codes.slice(0, MW_N).map(x => String(x || ""));
  }
  // ① 停掉主界面的所有轮询：两个窗口各跑一套 = 后端调用翻倍、CPU 翻倍
  try {
    Object.keys(_liveTimers || {}).forEach(k => _stopStaggered(k));
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (stockChartTimer) { clearInterval(stockChartTimer); stockChartTimer = null; }
    if (_reviewPoll) { clearInterval(_reviewPoll); _reviewPoll = null; }
  } catch (e) { /* 忽略 */ }
  // ② 下拉框的可选项来自 `_obLast`（体检）与 `state.quotes`（持仓报价）——本窗口把轮询停了，
  //    这两个都是空的 ⇒ 选股下拉里只有「— 选择标的 —」，等于选不了票。这里**单独拉一次报价**
  //    把持仓填进去（轻接口，一次调用），保证下拉可用。
  try {
    if (!(state.quotes && state.quotes.length)) {
      const d = await apiCall("load_quotes");
      if (d && Array.isArray(d.quotes) && d.quotes.length) state.quotes = d.quotes;
    }
  } catch (e) { /* 取不到就退回只显示已带过来的票 */ }

  // ③ 只留看盘窗，铺满整个原生窗口
  document.body.classList.add("mw-winmode");
  const t = document.getElementById("mwTitle");
  if (t) {
    const mn = document.getElementById("mwMinBtn"), mx = document.getElementById("mwMaxBtn");
    if (mn) mn.style.display = "none";      // 原生窗口自带最小化/最大化
    if (mx) mx.style.display = "none";
    t.style.cursor = "default";             // 由操作系统拖窗口，不再拖 DOM
  }
  openMultiWatch();
  setTimeout(_mwResizeCharts, 250);
}

/* 主界面按钮：优先开**独立原生窗口**；后端不支持/失败则退回页面内浮层（行为不变）。 */
async function openMultiWatchWindow() {
  try {
    // 把当前九格里的代码带过去（独立窗口 localStorage 可能不通，见 mwEnterWindowMode）
    const _codes = (Array.isArray(mwCodes) && mwCodes.some(Boolean)) ? mwCodes.filter(Boolean)
      : _mwLoadCodes().filter(Boolean);
    // 带上「密集成交区」开关状态：原生窗口是另一个 JS 上下文，不带过去就得再点一次。
    // ⚠️ 老后端（未重启）的 `open_multi_window(codes)` 只认一个参数，多传会 TypeError ⇒
    //    退回单参数再试一次，保证原生窗口本身不因此打不开。
    let r = null;
    try {
      r = await apiCall("open_multi_window", _codes, { vp: !!_vpOn });
    } catch (e1) {
      r = await apiCall("open_multi_window", _codes).catch(() => null);
    }
    if (r && r.ok) return;
    if (r && r.error) console.warn("[多窗口] 原生窗口不可用，退回浮层：", r.error);
  } catch (e) {
    console.warn("[多窗口] 原生窗口调用失败，退回浮层：", e && e.message);
  }
  openMultiWatch();
}

function closeMultiWatch() {
  if (MW_WINDOW_MODE) {                 // 独立窗口里 × = 关窗口（不是隐藏浮层）
    if (mwTimer) { clearInterval(mwTimer); mwTimer = null; }
    if (mwTurnTimer) { clearInterval(mwTurnTimer); mwTurnTimer = null; }
    if (mwSectorTimer) { clearInterval(mwSectorTimer); mwSectorTimer = null; }
    if (mwSectorKick) { clearTimeout(mwSectorKick); mwSectorKick = null; }   // P1-9 错峰首拍
    _mwCancelPendingRenders();
    _mwFlashStopTimer();           // 2026-12-16：关窗停闪烁定时器
    if (_mwWarmTimer) { clearTimeout(_mwWarmTimer); _mwWarmTimer = null; }
    try { window.pywebview.api.close_multi_window(); } catch (e) { /* 忽略 */ }
    return;
  }
  const win = document.getElementById("multiWatchWin");
  if (win) win.style.display = "none";
  if (mwTimer) { clearInterval(mwTimer); mwTimer = null; }
  if (mwTurnTimer) { clearInterval(mwTurnTimer); mwTurnTimer = null; }
  if (mwSectorTimer) { clearInterval(mwSectorTimer); mwSectorTimer = null; }
  if (mwSectorKick) { clearTimeout(mwSectorKick); mwSectorKick = null; }   // P1-9 错峰首拍
  _mwCancelPendingRenders();
  _mwFlashStopTimer();             // 2026-12-16：关窗停闪烁定时器
  if (_mwWarmTimer) { clearTimeout(_mwWarmTimer); _mwWarmTimer = null; }
  if (mwRO) { try { mwRO.disconnect(); } catch (e) { /* 忽略 */ } mwRO = null; }
  mwInsts.forEach(i => { try { i.dispose(); } catch (e) { /* 忽略 */ } });
  mwInsts = [];
}

/* 浮窗拖动（2026-10-21）：按标题栏拖。用 px 定位（拖过之后再也不用 right/bottom），
   否则 right/top 混着改会跳。双击标题栏 = 最大化/还原（见 mwToggleMax）。
   2026-10-27：抽成通用 `_bindHeaderDrag`，两市成交额窗复用同一套拖动。
   `freeMove=true`（成交额窗）：**允许大半拖出视口**，只留一角抓手能拖回来；
   默认（多窗口看盘）仍夹在视口内，保持原行为不变。 */
function _bindHeaderDrag(win, bar, onDblClick, freeMove) {
  if (!win || !bar || bar._dragBound) return;
  bar._dragBound = true;
  bar.addEventListener("mousedown", (ev) => {
    if (ev.target && ev.target.tagName === "BUTTON") return;   // 别抢刷新/关闭按钮
    if (win.classList.contains("mw-max")) return;              // 最大化时别拖（会拖出屏幕）
    const r = win.getBoundingClientRect();
    const dx = ev.clientX - r.left, dy = ev.clientY - r.top;
    win.style.right = "auto"; win.style.left = r.left + "px"; win.style.top = r.top + "px";
    const move = (e) => {
      const w = win.offsetWidth, h = win.offsetHeight;
      // 默认：夹在窗口内，别拖丢了。
      // freeMove：左右各允许拖出 (w-80) / (视口-80)，**始终留 80px 宽 × 24px 高的抓手**；
      //           上下仍不让标题栏越过顶边（越过去就再也抓不回来了）。
      const minX = freeMove ? 80 - w : 0;
      const maxX = freeMove ? window.innerWidth - 80 : window.innerWidth - w;
      const maxY = freeMove ? window.innerHeight - 24 : window.innerHeight - 40;
      const x = Math.max(minX, Math.min(maxX, e.clientX - dx));
      const y = Math.max(0, Math.min(maxY, e.clientY - dy));
      win.style.left = x + "px"; win.style.top = y + "px";
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    ev.preventDefault();
  });
  // 双击标题栏 = 最大化 / 还原（常见窗口习惯）
  bar.addEventListener("dblclick", (ev) => {
    if (ev.target && ev.target.tagName === "BUTTON") return;
    if (onDblClick) onDblClick();
  });
}

function _mwBindDrag(win) {
  _bindHeaderDrag(win, document.getElementById("mwTitle"), mwToggleMax);
}

/* ---- 最大化 / 最小化（2026-10-21 owner）----
   最大化：铺满整个窗口（留 8px 边），并**记住原来的位置尺寸**，再点还原回去。
   最小化：只留标题栏（小图 display:none），再点展开。
   两者都不影响「浮窗不遮 GUI」这条：最大化时它仍是独立窗口（没有遮罩），
   只是尺寸大；下面的界面依旧可点。 */
let mwGeomSaved = null;      // 最大化前的位置/尺寸
let mwMinimized = false;     // 是否最小化中
let mwMinH = "";             // 最小化前的高度

function _mwResizeCharts() {
  mwInsts.forEach(i => {
    try {
      if (!i) return;
      const el = i.getDom && i.getDom();
      if (el && el.clientWidth && el.clientHeight) i.resize();
    } catch (e) { /* 忽略 */ }
  });
  try { _mwMacdPulsePlaceAll(); } catch (e) { /* 忽略 */ }
}

function mwToggleMax() {
  const win = document.getElementById("multiWatchWin");
  if (!win) return;
  if (mwMinimized) mwToggleMin();            // 最小化状态先展开，否则最大化看不出效果
  if (win.classList.contains("mw-max")) {
    win.classList.remove("mw-max");
    if (mwGeomSaved) {
      win.style.left = mwGeomSaved.left;
      win.style.top = mwGeomSaved.top;
      win.style.width = mwGeomSaved.w;
      win.style.height = mwGeomSaved.h;
      win.style.right = "auto";
    }
  } else {
    const r = win.getBoundingClientRect();
    mwGeomSaved = { left: r.left + "px", top: r.top + "px",
                    w: r.width + "px", h: r.height + "px" };
    win.classList.add("mw-max");
    win.style.right = "auto";
    win.style.left = "8px";
    win.style.top = "8px";
    win.style.width = Math.max(320, window.innerWidth - 16) + "px";
    win.style.height = Math.max(240, window.innerHeight - 16) + "px";
  }
  setTimeout(_mwResizeCharts, 60);           // 让浏览器先把尺寸落定
}

function mwToggleMin() {
  const win = document.getElementById("multiWatchWin");
  const grid = document.getElementById("multiWatchGrid");
  if (!win || !grid) return;
  mwMinimized = !mwMinimized;
  if (mwMinimized) {
    mwMinH = win.style.height || "";
    grid.style.display = "none";
    win.style.height = "auto";
    win.style.minHeight = "0";
  } else {
    grid.style.display = "";
    win.style.height = mwMinH || "88vh";     // 与 .mw-win 的默认高度同步（2026-10-26 放大）
    win.style.minHeight = "560px";
  }
  setTimeout(_mwResizeCharts, 60);
}

/* 浮窗右下角可缩放（CSS resize:both）⇒ 里面的 6 个小图要跟着重排 */
let mwRO = null;
function _mwBindResize() {
  const grid = document.getElementById("multiWatchGrid");
  if (!grid || typeof ResizeObserver !== "function") return;
  if (mwRO) { try { mwRO.disconnect(); } catch (e) { /* 忽略 */ } }
  let _raf = 0;
  mwRO = new ResizeObserver(() => {
    if (_raf) return;
    _raf = requestAnimationFrame(() => {
      _raf = 0;
      _mwResizeCharts();   // 带零尺寸守卫：最小化时格子 display:none，别拿 0 去 resize
    });
  });
  mwRO.observe(grid);
}

function mwRefreshAll() { mwTick(); }

/* 2026-12-08 owner：「多窗口看盘中，点击左上角的股票名字就拉出完整的 K 线图」。
   每格头部加一个**可点击的名称**（左上方），点它走单图那套 `openStockChart`（3200 根深档 +
   全部工具栏）；下拉/手输框仍是「切换标的」的两个入口，互不干扰。
   名称来源：后端 `load_multi_chart` 每拍带回的 `name`（写进 _mwNameCache）优先，
   否则查指数表/体检持仓/避风港湾，再否则退回代码。 */
const _mwNameCache = {};                       // code -> name（手输代码由后端首拍带回）
function _mwNameOf(code) {
  const c = _mwNormCode(code);
  if (!c) return String(code || "");
  if (_mwNameCache[c]) return _mwNameCache[c];
  const ix = MW_INDEXES.find(x => x.code === c);
  if (ix) return ix.name;
  const h = _mwHoldings().find(x => x.code === c);
  if (h) return h.name || c;
  const sh = ((_mwPools && _mwPools.shelter) || []).find(x => x.code === c);
  if (sh) return sh.name || c;
  return c;
}
function mwOpenChart(i) {
  const c = _mwNormCode(mwCodes[i] || "");
  if (!c) return;
  openStockChart(c, _mwNameOf(c));
}

/* 2026-12-20 owner：「双击K线图的日线可以点出来当日的分时图」——多窗口日线同样支持。
   与单图同一套：document 级捕获监听（ECharts 重绘/重建不会丢），只认日线（mwPeriod==="day"），
   从事件坐标换算交易日（失败回退 updateAxisPointer 记录的 mwHoverDay）。 */
function _mwDayFromEvent(i, ev) {
  try {
    const el = document.getElementById("mwChart" + i);
    const inst = mwInsts[i];
    const s = mwSeriesData[i] || {};
    const ds = s.dates || [];
    if (!el || !inst || !ds.length) return null;
    const r = el.getBoundingClientRect();
    const x = ev.clientX - r.left, y = ev.clientY - r.top;
    let v = inst.convertFromPixel({ xAxisIndex: 0 }, x);   // 标量 x，勿传 [x,y]
    if (Array.isArray(v)) v = v[0];
    if (typeof v === "number" && v >= -0.5 && v <= ds.length - 0.5) {
      const day = String(ds[Math.max(0, Math.min(ds.length - 1, Math.round(v)))] || "").slice(0, 10);
      if (/^\d{4}-\d{2}-\d{2}$/.test(day)) return day;
    }
    if (typeof v === "string") {
      const d = v.slice(0, 10);
      if (ds.some(z => String(z).slice(0, 10) === d)) return d;
    }
    const hd = mwHoverDay[i];
    if (hd && ds.some(z => String(z).slice(0, 10) === hd)) return hd;
  } catch (e) { /* 忽略 */ }
  return null;
}
(function _installMwChartDblClick() {
  if (window.__mwChartDblClickInstalled) return;
  window.__mwChartDblClickInstalled = true;
  document.addEventListener("dblclick", (ev) => {
    try {
      if (mwPeriod !== "day") return;
      const t = ev.target;
      const cell = t && t.closest ? t.closest(".mw-cell") : null;
      if (!cell) return;
      const chartEl = cell.querySelector(".mw-chart");
      if (!chartEl || !(chartEl === t || chartEl.contains(t))) return;
      const m = String(chartEl.id || "").match(/^mwChart(\d+)$/);
      if (!m) return;
      const i = Number(m[1]);
      const code = _mwNormCode(mwCodes[i] || "");
      if (!code) return;
      const day = _mwDayFromEvent(i, ev);
      if (!day) return;
      openDayIntraday(code, _mwNameOf(code), day);
    } catch (e) { /* 静默：双击辅助手势 */ }
  }, true);
})();

function _mwBuildCells() {
  const host = document.getElementById("multiWatchGrid");
  if (!host) return;
  _ensureEcharts().catch(() => { });   // P2-5：开窗即触发按需加载（init 仍由下方/mwTick 懒建）
  mwInsts.forEach(i => { try { i.dispose(); } catch (e) { /* 忽略 */ } });
  mwInsts = [];
  mwZoom = [];                 // 重开窗口 / 重建格子 ⇒ 缩放归位（换票同理，见 mwPick）
  mwSig = [];                  // 渲染签名一并清空 ⇒ 重建后必定重画一次
  mwSeriesData = []; mwHoverDay = [];
  _mwCancelPendingRenders();   // 2026-12-17：作废旧格待画的帧（gen 递增）
  _mwFlashStopTimer();         // 2026-12-16：格子重建 ⇒ 停闪烁定时器、清旧的格元信息
  if (_mwWarmTimer) { clearTimeout(_mwWarmTimer); _mwWarmTimer = null; }
  const hs = _mwHoldings();
  // 2026-11-13 owner：「多窗口可以选择避风港湾中的股票」——池成员由 `load_pool_members`
  // 随开窗拉一次（3ms，只读状态档；**不能**用 load_shelter_pool，那要整表算 2~3s）。
  // 与持仓/指数去重：同一只票别在两个 optgroup 里各出现一次（下拉会显示错乱）
  const shelter = ((_mwPools && _mwPools.shelter) || [])
    .filter(h => !hs.some(x => x.code === h.code) && !MW_INDEXES.some(x => x.code === h.code));
  // 候选写进共享 datalist：输入框有提示、也能直接敲别的代码
  const dl = document.getElementById("mwNames");
  if (dl) {
    dl.innerHTML = hs.concat(shelter)
      .map(h => `<option value="${esc(h.code)}">${esc(h.name || h.code)}</option>`).join("");
  }
  _mwApplyLayoutUI();                    // 行数（3 行 / 2 行）+ 按钮选中态
  // 2026-12-16：DOM 始终建满 9 格（切布局只显示/隐藏，不再重建）。
  const _cellCodes = Array.from({ length: MW_N }, (_, i) => mwCodes[i] || "");
  host.innerHTML = _cellCodes.map((c, i) => {
    // 下拉**只显示名称**（owner：不要显示代码），三组：📈 指数 / 体检持仓 / 🛡 避风港湾
    const _opt = (code, text) => `<option value="${esc(code)}"${code === c ? " selected" : ""}>`
      + `${esc(text)}</option>`;
    const idxOpts = MW_INDEXES.map(x => _opt(x.code, "📈 " + x.name)).join("");
    const holdOpts = hs.map(h => _opt(h.code, h.name || h.code)).join("");
    const shelterOpts = shelter.map(h => _opt(h.code, h.name || h.code)).join("");
    // 存过但当前几组里都没有的码，补一个占位项（否则下拉显示空白、图却还在画）
    const _known = hs.some(h => h.code === c) || MW_INDEXES.some(x => x.code === c)
      || shelter.some(h => h.code === c);
    // 手输过、候选组里没有的码：补一个临时项（打 data-mw-extra，换票时清掉）；
    // 先显示代码，后端首拍带回 name 后由 `_mwSetOptionName` 换成名称。
    const extra = (c && !_known)
      ? `<option value="${esc(c)}" selected data-mw-extra="1">${esc(c)}</option>` : "";
    const opts = `<option value="">— 选择标的 —</option>`
      + `<optgroup label="📈 指数">${idxOpts}</optgroup>`
      + `<optgroup label="体检持仓">${holdOpts}</optgroup>`
      + (shelterOpts ? `<optgroup label="🛡 避风港湾">${shelterOpts}</optgroup>` : "")
      + extra;
    return `<div class="mw-cell">
      <div class="mw-head">
        <span class="mw-name" id="mwName${i}" title="点击打开完整 K 线图"
              onclick="mwOpenChart(${i})">${esc(_mwNameOf(c))}</span>
        <select class="mw-sel" title="切换标的（大盘指数 / 持仓股 / 避风港湾）"
                onchange="mwPick(${i}, this.value)">${opts}</select>
        <!-- 2026-12-01 owner：「多窗口看盘要支持输入任何一只股票代码进行查看 K 线」。
             下拉仍按名称选（体检持仓 / 避风港湾 / 指数），手输框补上任意代码：
             6 位裸码、sh000001 这类带前缀指数、600000.SH 后缀式都能认（走 _mwNormCode）。 -->
        <input class="mw-inp" id="mwInp${i}" type="text" list="mwNames" value="${esc(c)}"
               placeholder="代码" title="输入任意股票代码后回车：6 位裸码（600000）/ 指数带前缀（sh000001、sz399001）/ 后缀式（600000.SH）"
               onkeydown="if(event.isComposing)return;if(event.key==='Enter'){event.preventDefault();mwPick(${i}, this.value);}">
        <span class="mw-px" id="mwPx${i}"></span>
      </div>
      <div class="mw-chart" id="mwChart${i}"></div>
    </div>`;
  }).join("");
  _mwApplyLayoutVisible();
  for (let i = 0; i < mwN(); i++) {
    const el = document.getElementById("mwChart" + i);
    if (el && window.echarts) {
      try {
        mwInsts[i] = echarts.init(el);
        mwInsts[i].setOption({ backgroundColor: "#1c1d21", animation: false });
        _mwBindZoom(i, mwInsts[i]);
      } catch (e) { mwInsts[i] = null; }
    }
  }
  _mwBindResize();   // 浮窗右下角一缩放，6 个小图跟着重排
  _mwBindCrosshair();   // 跨格同步十字光标
}

function mwPick(i, raw) {
  // 规范码：`sh000001` 这类**指数**要原样保留（剥成 000001 就变成平安银行了）
  const code = _mwNormCode(raw);
  // 2026-12-01：手输框填了东西却解析不出 6 位码 ⇒ 提示后**原样保留当前格**，别把正在看的图清掉
  if (raw && String(raw).trim() && !code) {
    try { _paToast("代码格式不对：请输入 6 位股票代码（指数请带 sh/sz/bj 前缀）", "err"); }
    catch (e) { /* 忽略 */ }
    return;
  }
  mwCodes[i] = code;
  mwZoom[i] = null;            // 换票 ⇒ 缩放归位（上一只票的窗口对这只没意义）
  mwSig[i] = "";               // 换票必须重画
  mwSeriesData[i] = null; mwHoverDay[i] = null;
  delete _mwPendingRender[i]; // 作废换票前排队中的旧图
  delete mwFrameSig[code];     // 换回同一只票时也要重取整帧
  _mwSaveCodes();
  // 下拉回填成规范码；手输的任意票不在下拉候选里 ⇒ 补一个临时项
  // （否则 select 会显示回「— 选择标的 —」，看着像没选中）
  const sel = document.querySelectorAll(".mw-sel")[i];
  if (sel) {
    Array.from(sel.querySelectorAll('option[data-mw-extra="1"]')).forEach(o => o.remove());
    if (code && !Array.from(sel.options).some(o => o.value === code)) {
      const o = document.createElement("option");
      o.value = code;
      o.textContent = (MW_INDEXES.find(x => x.code === code) || {}).name || code;
      o.dataset.mwExtra = "1";
      sel.appendChild(o);
    }
    sel.value = code;
  }
  // 手输框回填规范码（`sh000001` 原样、裸 6 位原样）；清空格子时一并清空
  const inp = document.getElementById("mwInp" + i);
  if (inp && inp.value !== code) inp.value = code;
  // 左上角名称跟着换（点它可开完整 K 线）
  const nm = document.getElementById("mwName" + i);
  if (nm) nm.textContent = _mwNameOf(code) || "";
  // 换票先清掉旧图，别让上一只票的线留在格子里
  const inst = mwInsts[i];
  if (inst) {
    try { inst.clear(); inst.setOption({ backgroundColor: "#1c1d21", animation: false }); }
    catch (e) { /* 忽略 */ }
  }
  const px = document.getElementById("mwPx" + i);
  if (px) px.innerHTML = "";
  if (code) mwTick();
}

/* 2026-12-01 owner：「输入代码后要在多窗口看盘中显示名称」。
   手输的任意票在 `mwPick` 里只能先占一个「代码」临时项（本地没有名称），
   而后端 `load_multi_chart` 每拍都带 `name`（本地名表，零网络）⇒ 一回来就把
   下拉文案从代码换成名称。已被名称占着的项（体检持仓/避风港湾）不动。 */
function _mwSetOptionName(i, code, name) {
  const sel = document.querySelectorAll(".mw-sel")[i];
  if (!sel || !name) return;
  const o = Array.from(sel.options).find(x => x.value === code);
  if (o && o.textContent === code) o.textContent = name;
  // 同步左上角可点击名称（手输代码首拍回来时，把「代码」换成「名称」）
  _mwNameCache[_mwNormCode(code)] = name;
  const nm = document.getElementById("mwName" + i);
  if (nm && nm.textContent !== name) nm.textContent = name;
}

/* ===== 多图同步十字光标（2026-11-14，TradingView「多图同步十字光标」）=====
   九宫格里一格动、其它格跟着动（认「同一根」）；跨周期时间轴对不上就跳过，不乱跳。 */
function mwCrosshairTarget(ev) {
  // 从 ECharts updateAxisPointer 事件里取出 x 轴当前值：category 轴是时间字符串，
  // 数值轴是坐标。跨格同步就把它原样 dispatch 给其它格。
  const infos = (ev && ev.axesInfo) || [];
  for (const a of infos) {
    if (a && a.axisDim === "x" && a.value != null && a.value !== "") return a.value;
  }
  return null;
}

let _mwXhairBusy = false;   // dispatchAction 会同步触发目标格的 updateAxisPointer，用它挡住回环

function _mwBindCrosshair() {
  // 幂等：靠每格 inst.__mwXhairBound 标防重复绑定；懒建格（第二处 init）也会被重新扫到。
  if (!window.echarts) return;
  for (let i = 0; i < mwN(); i++) {
    const inst = mwInsts[i];
    if (!inst || inst.__mwXhairBound) continue;
    inst.__mwXhairBound = true;
    try {
      inst.on("updateAxisPointer", (ev) => {
        try {
          const ax = (ev && ev.axesInfo || [])[0];
          if (!ax || ax.value == null) return;
          const s = mwSeriesData[i] || {};
          const ds = s.dates || [];
          let day = "";
          if (typeof ax.value === "string") day = ax.value.slice(0, 10);
          else if (typeof ax.value === "number") {
            const v = Math.round(ax.value);
            if (v >= 0 && v < ds.length) day = String(ds[v]).slice(0, 10);
          }
          if (day && /^\d{4}-\d{2}-\d{2}$/.test(day)) mwHoverDay[i] = day;
        } catch (e) { /* 忽略 */ }
      });
    } catch (e) { /* 忽略 */ }
    inst.on("updateAxisPointer", (ev) => {
      if (_mwXhairBusy) return;
      const g = document.getElementById("tgMwXhair");
      if (g && !g.checked) return;
      const v = mwCrosshairTarget(ev);
      if (v == null) return;
      _mwXhairBusy = true;
      try {
        for (let j = 0; j < mwN(); j++) {
          if (j === i) continue;
          const o = mwInsts[j];
          if (!o) continue;
          o.dispatchAction({ type: "updateAxisPointer",
                             axesInfo: [{ axisDim: "x", axisIndex: 0, value: v }] });
        }
      } finally {
        // 目标格的 updateAxisPointer 是同步派发、被 _mwXhairBusy 挡掉；
        // 下一拍再解锁，鼠标连移也不会抖回环。
        setTimeout(() => { _mwXhairBusy = false; }, 0);
      }
    });
  }
}

/* 六宫格里的迷你 K 线：K 线 + **日线 MA5/10/20**（虚线，与单图同款）+ 缺口色块 + 成交额。
   刻意不画 MACD/RSI/箱体 —— 每格只有 ~1/6 屏宽，塞满就成了噪声；要看细节点开大图。
   2026-10-21 owner：① 缺口没显示 ② 5日/10日/20日均线没显示 ⇒ 都补上，
   且缺口与单图**共用** `buildGapAreas`，口径不会漂。 */
/* ===== 画框提醒 × 多窗口看盘（2026-10-28 owner）=====
   主图画的框在多窗口的每一格里也要能看到。
   ⚠️ 视觉与单图同一套：**蓝色实线框**（缺口是红/绿虚线细边，一眼分得开）；
      已上破转红、已下破转绿、两边都触发转灰。
   ⚠️ 格子窗口只有最近 96 根 5 分钟：画框时的日期若不在窗口内就**铺满整格** ——
      框的**价位**才是重点，位置找不准也不能让它消失。 */
let _mwBoxes = {};        // code -> items
let _mwBoxesAt = 0;       // 上次拉取时间（20s 一刷，别跟着 3s 的图一起打后端）

async function _mwRefreshBoxes(force) {
  const now = Date.now();
  if (!force && now - _mwBoxesAt < 10000) return;
  _mwBoxesAt = now;
  try {
    const r = await apiCall("load_price_alerts");
    _mwBoxes = (r && r.items) || {};
  } catch (e) { /* 保留旧值：拿不到就继续画上一次的，别让框闪没 */ }
}

/* 画框增删后**立刻**同步到多窗口（2026-10-28 owner：重画之后多窗口要跟着变）。
   ⚠️ `_mwRefreshBoxes(true)` 是异步的：必须 await 完再 mwTick，否则下一拍用的还是旧框。
   ⚠️ 只对**页面内的浮层**有效；独立原生窗口是另一个 JS 上下文，只能靠它自己 10s 一轮跟上。 */
async function _mwSyncBoxesNow() {
  try {
    await _mwRefreshBoxes(true);
    _mwKickTick();
  } catch (e) { /* 多窗口没开/拿不到就忽略 */ }
}

function _mwKickTick() {
  try {
    const win = document.getElementById("multiWatchWin");
    if (!win || win.style.display === "none") return;
    if (typeof mwTick !== "function") return;
    if (mwBusy) { setTimeout(_mwKickTick, 400); return; }   // 正在跑就等它跑完再补一拍
    mwTick();
  } catch (e) { /* 忽略 */ }
}

function _mwDateIdx(dates, d, pickLast) {
  if (!d || !dates || !dates.length) return null;
  const k = dates.indexOf(d);
  if (k >= 0) return k;
  const pre = String(d).slice(0, 10);
  let first = -1, last = -1;
  for (let i = 0; i < dates.length; i++) {
    if (String(dates[i]).slice(0, 10) === pre) { if (first < 0) first = i; last = i; }
  }
  return pickLast ? (last >= 0 ? last : null) : (first >= 0 ? first : null);
}

function _mwBoxMarkAreas(code, dates) {
  try {
    const items = (_mwBoxes || {})[String(code || "").split("_")[0]] || [];
    const n = (dates || []).length;
    if (!items.length || !n) return [];
    return items.filter(a => {
      if (!a || a.kind !== "box") return false;
      const up = Number(a.upper), dn = Number(a.lower);
      return isFinite(up) && isFinite(dn) && up > 0 && dn > 0;     // 坏数据跳过
    }).map(a => {
      const upN = Number(a.up_n || 0), dnN = Number(a.down_n || 0);
      const upDone = upN > 0, dnDone = dnN > 0;
      const col = (upDone && dnDone) ? "#8b949e" : (upDone ? "#f85149" : (dnDone ? "#3fb950" : "#58a6ff"));
      const up = Number(a.upper), dn = Number(a.lower);
      const lo = Math.min(up, dn), hi = Math.max(up, dn);
      let iA = _mwDateIdx(dates, a.x0, false);
      let iB = _mwDateIdx(dates, a.x1, true);
      if (iA == null || iB == null) { iA = 0; iB = n - 1; }   // 不在窗口内 ⇒ 铺满整格
      const xs = Math.max(0, Math.min(n - 1, Math.min(iA, iB)));
      const xe = Math.max(0, Math.min(n - 1, Math.max(iA, iB)));
      const tag = (upDone ? `上破×${upN} ` : "") + (dnDone ? `下破×${dnN} ` : "");
      return [
        { xAxis: xs, yAxis: hi,
          itemStyle: _paBoxStyle(col, true),
          label: _paBoxLabel(col, `📌${tag}${fmt(dn, 2)}~${fmt(up, 2)}`, true) },
        { xAxis: xe, yAxis: lo },
      ];
    });
  } catch (e) { return []; }
}

/* 2026-12-17：MACD 最新柱为正的持续闪烁 —— 用叠在 ECharts 画布上方的 **CSS 高亮框**
   （`opacity` 关键帧 350ms 亮/暗交替，合成器执行、零 JS 重绘）替代每 350ms full setOption。
   位置由 `convertToPixel` 按 MACD 子图坐标算出；缩放/改尺寸/数据更新时重放。 */
function _mwMacdPulseNode(i, inst, c) {
  if (c && c.pulseEl && c.pulseEl.isConnected) return c.pulseEl;
  const dom = inst && inst.getDom ? inst.getDom() : null;
  if (!dom) return null;
  let el = dom.querySelector(":scope > .mw-macd-pulse");
  if (!el) {
    el = document.createElement("div");
    el.className = "mw-macd-pulse";
    dom.appendChild(el);
  }
  if (c) c.pulseEl = el;
  return el;
}

function _mwMacdPulsePlace(i, c) {
  if (!c || !c.inst) return;
  const inst = c.inst;
  const el = _mwMacdPulseNode(i, inst, c);
  if (!el) return;
  const ok = !!c.macdPos && c.macdIdx >= 0 && isFinite(Number(c.macdVal));
  if (!ok) { if (el.style.display !== "none") el.style.display = "none"; return; }
  try {
    const idx = c.macdIdx;
    const x = inst.convertToPixel({ xAxisIndex: 2 }, idx);
    const y0 = inst.convertToPixel({ yAxisIndex: 2 }, 0);
    const y1 = inst.convertToPixel({ yAxisIndex: 2 }, Number(c.macdVal));
    if (![x, y0, y1].every(v => typeof v === "number" && isFinite(v))) {
      el.style.display = "none";
      return;
    }
    let gap = 4;
    try {
      const xp = inst.convertToPixel({ xAxisIndex: 2 }, idx - 1);
      if (typeof xp === "number" && isFinite(xp)) gap = Math.abs(x - xp);
    } catch (e) { /* 单根数据时用兜底宽度 */ }
    const bw = Math.max(4, Math.min(8, gap * 0.7));
    const top = Math.min(y0, y1);
    const h = Math.max(2, Math.abs(y1 - y0));
    el.style.left = (x - bw / 2) + "px";
    el.style.top = top + "px";
    el.style.width = bw + "px";
    el.style.height = h + "px";
    el.style.display = "block";
  } catch (e) {
    el.style.display = "none";
  }
}

function _mwMacdPulsePlaceAll() {
  Object.keys(_mwFlashCells).forEach(k => {
    const c = _mwFlashCells[k];
    if (c) _mwMacdPulsePlace(k, c);
  });
}

function _mwFlashStopTimer() {
  Object.keys(_mwFlashCells).forEach(k => {
    const c = _mwFlashCells[k];
    if (c && c.pulseEl) { try { c.pulseEl.remove(); } catch (e) { /* 忽略 */ } }
  });
  _mwFlashCells = {};
}

/* 2026-12-23 owner：「多窗口看盘在 9 宫格的界面下 k 线的显示太小了」。
   3×3 每格只有 1/3 行高，原四窗 32/19/10/18% 把主图压到 ~80px。九宫格改用紧凑配比：
   主图 50% / 成交额 17% / MACD 9% / RSI 10.5%，仍保留全部指标窗与底部时间轴。
   3×2 / 2×2 格子更大，维持原配比不动。 */
function _mwGridHeights() {
  if (typeof mwLayout !== "undefined" && mwLayout === "3x3") {
    return [[1.5, "50%"], ["53%", "17%"], ["71.5%", "9%"], ["82%", "10.5%"]];
  }
  return [[3, "32%"], ["37%", "19%"], ["58%", "10%"], ["70%", "18%"]];
}

function _mwApplyGridHeights() {
  const gh = _mwGridHeights();
  mwInsts.forEach(inst => {
    if (!inst) return;
    try {
      const o = (inst.getOption && inst.getOption()) || {};
      const grids = Array.isArray(o.grid) ? o.grid : [];
      if (!grids.length) return;
      const next = grids.map((g, j) => (j < gh.length)
        ? Object.assign({}, g, { top: gh[j][0], height: gh[j][1] }) : g);
      inst.setOption({ grid: next });
    } catch (e) { /* 忽略：下次重绘会带新配比 */ }
  });
}

function _mwOption(s, dma, levels, trades, zoom, code, mf) {
  // 2026-11-11：跟随工具栏「缺口 / 买卖点」开关（同上下文 multip窗口共用）
  // 2026-12-06：买卖点默认关（与单图同一口径：元素不存在也按关处理）
  const _mwShowGaps = (document.getElementById("tgGaps") || {}).checked !== false;
  const _mwShowTrades = (document.getElementById("tgTrades") || {}).checked === true;
  const gaps = _mwShowGaps ? buildGapAreas(s.ohlc, s.dates, 15, 0.003, 8) : [];   // 最近 15 自然日的缺口，一格最多 8 块
  // 2026-10-28 owner：主图画框提醒也要进多窗口（蓝实线框，与缺口的红绿虚线区分）
  const _mwBoxes2 = _mwBoxMarkAreas(code, s.dates);
  /* 2026-11-04 owner：「多窗口里 5 日均线要相比其它线更显眼」→ 随后又改口
     「其它的日线也像5日均线一样显示，清晰明了」⇒ 三条日线**统一同款**：
     实线 2.2px + 同色微光 + 加粗胶囊标签（各自线色作底色，浅色底用深字保证对比度）。
     区分只靠颜色与标签文字；标签位置错开：MA5 在线上方、MA10/MA20 在线下方。
     ⚠️ 绘制顺序见下方 `_lines`：MA5 最后画（压过 MA10/20、支撑压力、POC）。 */
  const _dmaLine = (y, color, txt, lab) => (y == null || !isFinite(y)) ? null : {
    yAxis: y,
    // 2026-12-14 owner：「加粗的状态很难看到K线的变化」——日线均线横线原先 2.2px+6px 光晕，
    // 在 9 宫格里几乎盖住 K 线实体；收细到 1.5px、光晕降到 2，颜色/标签仍可辨识。
    // 2026-12-17：均线突破闪烁已按 owner 要求取消（太闪眼），常亮 1.5px。
    lineStyle: { color, type: "solid", width: 1.5, opacity: 1,
                 shadowColor: color, shadowBlur: 2 },
    label: {
      show: !(lab && lab.showLabel === false),
      formatter: `${txt} ${Number(y).toFixed(2)}`,
      color: (lab && lab.fg) || "#ffffff",
      fontSize: 10, fontWeight: 700,
      backgroundColor: (lab && lab.bg) || color,
      padding: [1, 3], borderRadius: 3,
      opacity: 1,
      // MA5 标签在线**上方**，MA10/20/30/60 在线**下方**；distance 让贴近的几条错开
      position: (lab && lab.pos) || "insideStartBottom",
      distance: (lab && lab.dist) || 0,
    },
  };
  /* 2026-11-05 owner：「多窗口里如果上方有 30 日线/60 日线，也要显示，前提是离得很近，
     不要影响现在的显示比例」。判定 = 该线落在**当前可见 K 线的价格区间**内（±0.5% 容差）：
     区间外的价位 ECharts 本来就会裁掉、也不会撑大 y 轴（已实测），加上这个条件是为了
     "远的不画、近的才画"的口径与语义明确。颜色沿用单图的 日MA30 橙 / 日MA60 紫。
     标签位置**按价格从高到低交替上下**（相邻两条永远不在一侧），比固定位置更抗贴线重叠。 */
  const _ohlc0 = s.ohlc || [];
  let _lo = null, _hi = null;
  for (const b of _ohlc0) {
    if (!b) continue;
    if (_lo == null || b[2] < _lo) _lo = b[2];
    if (_hi == null || b[3] > _hi) _hi = b[3];
  }
  const _near = y => (y != null && isFinite(y) && _lo != null
    && y >= _lo * 0.995 && y <= _hi * 1.005);
  // 2026-11-20 owner：多窗口的**日线**均线也改斐波那契（5/13/21/34/55），
  // key 与后端 `_daily_ma_bundle` 同口径；34/55 远了不画（沿用"近的才画"）。
  /* 2026-11-26 owner：「五洲新春 5 日线其实走平了，但线没有颜色变化」⇒
     日MA5 这条线的颜色/标签跟着状态走：走平=灰、走平上翘=金色、其它=蓝。 */
  const _mfSt = ((mf || {}).state) || "";
  // 2026-12-14 owner：走平上翘与日MA13（黄 #ffd000）撞色 ⇒ 改亮青（同多日分时图口径）。
  const _ma5Color = _mfSt === "flat_turn_up" ? MA5_TURNUP_COLOR
    : _mfSt === "flat" ? "#8b949e" : "#ffffff";
  const _ma5Bg = _mfSt === "flat_turn_up" ? MA5_TURNUP_BG
    : _mfSt === "flat" ? "rgba(139,148,158,.95)" : "rgba(60,61,66,.95)";
  const _ma5Txt = _mfSt === "flat_turn_up" ? "日MA5·走平上翘"
    : _mfSt === "flat" ? "日MA5·走平" : "日MA5";
  const _dmaDefs = [
    // 2026-11-30 owner：「日线标注靠中间/右侧 挡住了最新价格柱」⇒ 全部标签挪到**左端**，
    // 并按上下两条队列错开距离（右侧留给最新 K 线）。
    { key: "ma5", color: _ma5Color, txt: _ma5Txt, bg: _ma5Bg, pos: "insideStartTop", dist: 0 },
    { key: "ma34", color: "#16c060", txt: "日MA34", bg: "rgba(22,192,96,.95)", pos: "insideStartTop", dist: 18 },
    { key: "ma89", color: "#8f6fda", txt: "日MA89", bg: "rgba(143,111,218,.95)", pos: "insideStartTop", dist: 36 },
    { key: "ma144", color: "#a8b4e6", txt: "日MA144", bg: "rgba(168,180,230,.95)", pos: "insideStartTop", dist: 54 },
    { key: "ma13", color: "#ffd000", txt: "日MA13", bg: "rgba(255,208,0,.95)", pos: "insideStartBottom", dist: 0 },
    { key: "ma21", color: "#ef39b2", txt: "日MA21", bg: "rgba(239,57,178,.95)", pos: "insideStartBottom", dist: 18 },
    { key: "ma55", color: "#2b8ed6", txt: "日MA55", bg: "rgba(43,142,214,.95)", pos: "insideStartBottom", dist: 36 },
    // 2026-12-22 owner：「多窗口看盘，要能显示610日均线」——与单图 610 同为金色长线 #ffcc66。
    { key: "ma610", color: "#ffcc66", txt: "日MA610", bg: "rgba(255,204,102,.95)", pos: "insideStartBottom", dist: 54 },
  ];
  // 2026-11-25 owner：30/60/日/周 不画这些"日线 5/13/21 等均线"（只保留 5/10/15 分格子）
  const _showDma = !["min30", "min60", "min120", "day", "week"].includes(mwPeriod);
  const _present = !_showDma ? [] : _dmaDefs
    .map(d => ({ ...d, y: dma ? dma[d.key] : null }))
    .filter(d => d.y != null && isFinite(d.y))
    // 5/13/21 与长周期 55/89/144/610 **总是画**（用户明确要看长均线在上方时的位置）；
    // 只有 MA34 保留"贴近才画"，避免中周期线在远处乱入。
    .filter(d => ["ma5", "ma13", "ma21", "ma55", "ma89", "ma144", "ma610"].includes(d.key)
                 || _near(d.y));
  // MA5/10/20 标签在**左**列、MA30/60 在**右**列 ⇒ 价格贴近时两组标签也不会挤在一起。
  let _ma5Line = null;
  const _dmaData = [];
  _present.forEach(d => {
    const ln = _dmaLine(d.y, d.color, d.txt, {
      bg: d.bg, fg: "#ffffff", pos: d.pos, dist: d.dist,
    });
    if (!ln) return;
    if (d.key === "ma5") _ma5Line = ln;
    else _dmaData.push(ln);
  });
  // 支撑/压力位（2026-10-21 owner：多窗口也要画）。颜色与单图一致：支撑绿、压力红。
  // 标签放**右侧**（日线MA 的标签在左），两拨不打架；每方向最多 2 条（格子里地方小）。
  const _lvlLine = (y, up) => (y == null || !isFinite(y)) ? null : {
    yAxis: y,
    lineStyle: { color: up ? "#f85149" : "#3fb950", type: "dashed", width: 1, opacity: .8 },
    label: { formatter: `${up ? "压" : "支"} ${Number(y).toFixed(2)}`,
             color: up ? "#f85149" : "#3fb950", fontSize: 8,
             position: up ? "insideEndTop" : "insideEndBottom" },
  };
  const _lvlData = [].concat(
    ((levels && levels.resistances) || []).map(y => _lvlLine(y, true)),
    ((levels && levels.supports) || []).map(y => _lvlLine(y, false)),
  ).filter(Boolean);
  // 其余参考线（MA10/20、支撑压力、POC）；日MA5 单独抽出、最后画 ⇒ 永远压在最上层
  const _lines = _dmaData.concat(_lvlData);
  const dates = s.dates || [], ohlc = s.ohlc || [];
  const _isDaily = (mwPeriod === "day" || mwPeriod === "week");   // 日线/周线：无日内口径
  const amtYi = (s.amount && s.amount.length === dates.length)
    ? s.amount.map(v => (v == null || isNaN(Number(v))) ? null : +(Number(v) / 1e8).toFixed(2))
    : null;
  const vals = amtYi || s.volume || [];
  /* 日分隔竖线（2026-11-25 owner：「多窗口 K 线用竖线把每天隔开」）。
     5 分 K 一格约 2.5 天 ⇒ 在每个"日期变化"的根下标画一条细虚线，四窗（K/量能/MACD/RSI）都加。 */
  const _daySep = [];
  for (let _i = 1; !_isDaily && _i < dates.length; _i++) {
    if (String(dates[_i]).slice(0, 10) !== String(dates[_i - 1]).slice(0, 10)) {
      _daySep.push({ xAxis: _i, label: { show: false },
        lineStyle: { color: "rgba(139,148,158,.45)", type: "dashed", width: 1 } });
    }
  }
  /* 量差·昨日（2026-11-25 owner：与「多日分时」**同款算法**）：
     按日累计 diffCum(t) = Σ(本根量 − 昨日同一时刻那根量)，单位跟随 vals（个股=亿、指数=手）。
     零轴上方红面积 = 累计放量、下方绿面积 = 累计缩量；黄线 = 该累计额的 10 点均线（逐日重置）。
     比"逐根量比"稳得多 —— 多窗口一格只有 ~120 根，逐根比值会被单根噪声主导。
     ⚠️ 2026-12-07：多日分时用的是**成交额**（亿），这里指数只有腾讯 m5 的**成交量**（手）
        —— 量纲不同，但方向应一致。当天两边方向相反时，先查多日分时的历史金额基线与
        今日 tail 是否同源（见 core.intraday_multi._calibrate_daily_amounts 的注释）。 */
  const _volCmpOn = (() => {
    if (_isDaily) return false;                 // 日/周线没有"昨日同一时刻"口径
    if (window._mwVolCmpFallback) return false;   // 上一轮该指标渲染失败 ⇒ 本轮先不画，保证图能出来
    const el = document.getElementById("tgMwVolCmp");
    return el ? !!el.checked : true;
  })();
  const _volCum = (() => {
    // 后端 `voldiff`（2026-11-25）：用完整 340 根里的**前一日**做基准 ⇒ 第一天也有对比
    if (Array.isArray(s.voldiff) && s.voldiff.length === dates.length
        && s.voldiff.every(v => v == null || Number.isFinite(+v))) {
      return s.voldiff.map(v => (v == null ? null : +Number(v).toFixed(3)));
    }
    if (!dates.length) return [];
    const hh = dates.map(d => String(d).slice(11, 16));
    const dd = dates.map(d => String(d).slice(0, 10));
    const byDay = {};
    dates.forEach((d, i) => {
      const day = dd[i];
      if (!byDay[day]) byDay[day] = {};
      byDay[day][hh[i]] = vals[i];
    });
    const days = Object.keys(byDay).sort();
    const prevOf = {};
    days.forEach((d, i) => { prevOf[d] = i > 0 ? days[i - 1] : null; });
    const out = [];
    let cum = 0, hasPrev = false, curDay = "";
    dates.forEach((d, i) => {
      const day = dd[i];
      if (day !== curDay) { cum = 0; hasPrev = false; curDay = day; }
      const prevDay = prevOf[day];
      const pv = prevDay ? byDay[prevDay][hh[i]] : null;
      const v = vals[i];
      if (pv != null && v != null) { hasPrev = true; cum += (Number(v) - Number(pv)); }
      out.push(hasPrev ? +cum.toFixed(3) : null);
    });
    return out;
  })();
  const _volCumMa = (() => {
    const dd = dates.map(d => String(d).slice(0, 10));
    return _volCum.map((v, i) => {
      const from = Math.max(0, i - 9);
      const w = _volCum.slice(from, i + 1)
        .filter((x, j) => x != null && dd[from + j] === dd[i]);
      return w.length >= 3 ? +(w.reduce((a, b) => a + b, 0) / w.length).toFixed(3) : null;
    });
  })();
  const _volCumMax = Math.max(1e-9, ..._volCum.map(v => (v == null ? 0 : Math.abs(v))));
  let _volCumLim = +(_volCumMax * 1.05).toFixed(3);
  if (!isFinite(_volCumLim) || _volCumLim <= 0) _volCumLim = 1;   // 防 NaN/Inf 让 ECharts 抛错
  const _volCumPos = _volCum.map(v => (v == null || v <= 0 ? 0 : +v.toFixed(3)));
  const _volCumNeg = _volCum.map(v => (v == null || v >= 0 ? 0 : +v.toFixed(3)));
  /* 密集成交区（2026-11-02 owner）：多窗口每一格也要显示，与单图**同一口径/同一配色**
     （紫色点线带 + POC 点线），窗口 = 格子里的全部根数（多窗口只取最近 96 根 5 分钟）。
     ⚠️ 格子只有 ~100 根：分箱从 60 降到 48；非 POC 色带**不写字**（标签会挤成一团），
        只给 POC 一段标「POC x%」。 */
  const _vp = _vpOn ? buildVolumeProfile(ohlc, vals, MW_TAIL, 48) : null;
  // 与单图一致：右侧留白里画横向直方图（格子只有 ~500px，留白 46px 够看形状）
  const _mwVpRight = _vp ? 52 : 6;
  const _vpSeries = _vp ? _vpSeriesOption(_vp.profile, _mwVpRight, 42, 4) : null;  // 隐藏轴（2026-11-20 起 RSI 占了 3）
  const _vpLine = (_vp && _vp.poc) ? {
    yAxis: _vp.poc,
    lineStyle: { color: "#c9a7ff", type: "dotted", width: 1, opacity: .9 },
    label: { formatter: "POC", color: "#c9a7ff", fontSize: 8, position: "insideStartTop" },
  } : null;
  /* 成交额（亿）/ 成交量（手）的紧凑格式化 —— 成交额窗的**最大刻度**与左上角「最新值」共用。
     ⚠️ 单位取决于后端给的是成交额（亿）还是量（手），不能一律写"亿"。 */
  const _volFmt = (v) => {
    const n = Number(v);
    if (!isFinite(n) || n <= 0) return "";
    if (amtYi) return (n >= 100 ? n.toFixed(0) : n >= 10 ? n.toFixed(1) : n.toFixed(2)) + "亿";
    return n >= 10000 ? (n / 10000).toFixed(1) + "万" : String(Math.round(n));
  };
  /* 2026-10-25：量能基准线（VOL_MA_BASE 根均量），与单图同窗口、同色（青色虚线）。
     ⚠️ 九宫格是 5 分钟口径 ⇒ "60 根" = 5 小时，只当"当日量能中枢"看，别按日线的 60 日读。 */
  const _volMaBaseM = (() => {
    const n = VOL_MA_BASE, out = new Array(vals.length).fill(null);
    if (vals.length < n) return out;
    let sum = 0, cnt = 0;
    for (let i = 0; i < vals.length; i++) {
      const v = vals[i];
      if (v != null) { sum += v; cnt++; }
      if (i >= n) { const old = vals[i - n]; if (old != null) { sum -= old; cnt--; } }
      if (i >= n - 1 && cnt === n) out[i] = Math.round(sum / n * 100) / 100;
    }
    return out;
  })();
  const volSer = vals.map((v, i) => {
    const o = ohlc[i];
    const up = !o ? true : o[1] >= o[0];
    // 2026-12-06：同花顺配色 —— 阳线红实心 / 阴线白空心（与蜡烛一致）。
    return { value: v, itemStyle: up
      ? { color: "#ff3d3d", borderColor: "#ff3d3d", borderWidth: 1 }
      : { color: "#1c1d21", borderColor: "#ffffff", borderWidth: 1 } };
  });
  const _mz = _isDaily ? { vwap: [], zero: [] }
    : buildIntradayVwapZero(dates, ohlc, s.volume, s.amount);
  const line = (arr, color, w) => ({
    type: "line", data: arr || [], symbol: "none", connectNulls: true,
    lineStyle: { width: w, color }, itemStyle: { color },
  });
  /* 买卖点（2026-10-21 owner：K 线的买卖点要显示在 5 分钟线上）。
     与单图**同一归桶口径**：K 线时间是右端，成交落进 (bar_t - 5min, bar_t]；
     买=红 ▲ 托在该根 low 下方、卖=绿 ▼ 压在该根 high 上方（与单图同色同形）。 */
  const _tm = {};
  if (!_isDaily && _mwShowTrades && Array.isArray(trades) && trades.length && dates.length) {
    const _bd = dates.map(x => String(x).slice(0, 10));
    const _be = dates.map(x => Number(String(x).slice(11, 13)) * 60 + Number(String(x).slice(14, 16)));
    let bi = 0;                                   // 双指针：trades 与 bar 同为升序
    for (const t of trades) {
      const ts = String((t && t.ts) || "");
      if (ts.length < 19) continue;               // 老行没有成交时间 ⇒ 分钟图落不了桶
      const td = ts.slice(0, 10);
      const tm = Number(ts.slice(11, 13)) * 60 + Number(ts.slice(14, 16))
        + (Number(ts.slice(17, 19)) || 0) / 60;
      while (bi < dates.length && (_bd[bi] < td || (_bd[bi] === td && _be[bi] < tm))) bi++;
      if (bi >= dates.length) break;
      const _pMin = ({ min5: 5, min10: 10, min15: 15, min30: 30, min60: 60, min120: 120 })[mwPeriod] || 5;
      if (_bd[bi] !== td || _be[bi] - _pMin >= tm) continue;   // 落在桶外（早于首根/午休空档）
      const side = t.side === "S" ? "S" : "B";
      const e = _tm[bi] || (_tm[bi] = { B: 0, S: 0 });
      e[side] += Number(t.qty) || 0;
    }
  }
  const _tradePts = [];
  Object.keys(_tm).forEach(k => {
    const i = Number(k), bar = ohlc[i];
    if (!bar) return;
    if (_tm[k].B > 0) {
      _tradePts.push({ value: [i, bar[2]], symbol: "triangle", symbolRotate: 0,
        symbolSize: 8, symbolOffset: [0, 8],
        itemStyle: { color: "#f85149", borderColor: "#fff", borderWidth: 1 } });
    }
    if (_tm[k].S > 0) {
      _tradePts.push({ value: [i, bar[3]], symbol: "triangle", symbolRotate: 180,
        symbolSize: 8, symbolOffset: [0, -8],
        itemStyle: { color: "#3fb950", borderColor: "#fff", borderWidth: 1 } });
    }
  });

  // MACD（2026-10-21 owner：多窗口也要 MACD）。配色与单图一致（2026-12-06 同花顺）：
  // DIF 白 / DEA 黄 #ffd000，柱正红负白。
  const _macd = s.macd || {};
  /* 2026-11-03 owner：「第一根 MACD 的红线（翻红）要清晰，这个信号十分重要」——
     找出**每一个由绿转红的首根**（hist 从 ≤0 变 >0），给它们：
       · 柱子**亮红 #ff3b30 + 白边**（普通红柱是 rgba(...,.9)）；
       · 柱顶一个白边红三角；**最近一次翻红**再加一条竖向虚线 + 「翻红」小标签。
     小格子里 45px 高的 MACD 窗也能一眼看到。 */
  const _hist = Array.isArray(_macd.hist) ? _macd.hist : [];
  // 2026-12-16：最新一根 MACD 柱为正 ⇒ 持续闪烁（见 `_mwMacdPulsePlace`）
  const _histLast = _hist.length ? Number(_hist[_hist.length - 1]) : NaN;
  const _macdPos = isFinite(_histLast) && _histLast > 0;
  const _flips = [];
  for (let i = 1; i < _hist.length; i++) {
    const _a = Number(_hist[i - 1]), _b = Number(_hist[i]);
    if (isFinite(_a) && isFinite(_b) && _a <= 0 && _b > 0) _flips.push(i);
  }
  const _flipLast = _flips.length ? _flips[_flips.length - 1] : -1;
  const _flipSet = new Set(_flips);
  const _histSer = _hist.map((v, i) => {
    // 2026-12-17：最新一根为正 ⇒ 底层柱先画成暗红，叠在上面的 `.mw-macd-pulse`
    // 高亮框靠 CSS opacity 亮/暗交替（暗相应真暗，不能被底层亮红盖回来）。
    if (_macdPos && i === _hist.length - 1) {
      return { value: v, itemStyle: { color: "#5a1714" } };
    }
    return {
      value: v,
      itemStyle: _flipSet.has(i)
        ? { color: "#ff3b30", borderColor: "#ffffff", borderWidth: 1 }
        : { color: Number(v) >= 0 ? "#ff3d3d" : "#ffffff" },
    };
  });
  // markLine 数据（K线主图）：日线/支撑压力/密集区 POC/日分隔线
  const _mkData = _lines.concat(_vpLine ? [_vpLine] : [], _ma5Line ? [_ma5Line] : [], _daySep);
  const _opt = {
    animation: false, backgroundColor: "#1c1d21",
    // 成交额窗左上角的「最新一根」读数（2026-11-02）：
    // 九宫格里刻度字小、柱子矮，不悬停也要能读出当下量能有多大。
    // 文字描边（textBorder）保证压在柱子上也看得清；z 提到 series 之上。
    graphic: (() => {
      let li = -1;
      for (let i = vals.length - 1; i >= 0; i--) {
        if (vals[i] != null && isFinite(Number(vals[i]))) { li = i; break; }
      }
      const txt = li >= 0 ? _volFmt(vals[li]) : "";
      if (!txt) return undefined;
      return [{ type: "text", silent: true, z: 20, left: 44, top: "45.4%",
        style: { text: `${amtYi ? "额" : "量"} ${txt}`, fill: "#c9d1d9",
                 font: "9px ui-monospace", textBorderColor: "#0d1117", textBorderWidth: 2 } }];
    })(),
    // 十字光标 + 悬停明细（2026-10-21 owner：多窗口要十字光标）。
    // `axisPointer.link` 让**同一格的三窗**共享一条竖线（K线/成交额/MACD 对齐），
    // 但**不跨格**联动 —— 九宫格里跨格跟着动会看花眼。
    // 只联动 4 个真实子图（隐藏轴 4 是密集区直方图专用，不参与十字光标）
    axisPointer: { link: [{ xAxisIndex: [0, 1, 2, 3] }],
                   label: { fontSize: 9, backgroundColor: "#30363d", color: "#e6edf3" } },
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross", label: { fontSize: 9, backgroundColor: "#30363d", color: "#e6edf3" } },
      backgroundColor: "rgba(22,27,34,.96)", borderColor: "#30363d", borderWidth: 1,
      borderRadius: 6, padding: [4, 6], confine: true,
      textStyle: { color: "#e6edf3", fontSize: 11 },   // 10→11（2026-10-26 放大九宫格同步）
      formatter: (ps) => {
        const i = ps && ps[0] ? ps[0].dataIndex : -1;
        const o = i >= 0 ? ohlc[i] : null;
        if (!o) return "";
        const prev = i > 0 ? ohlc[i - 1][1] : null;
        const chg = prev ? (o[1] - prev) / prev * 100 : null;
        const _c = chg == null ? "#c9d1d9" : (chg >= 0 ? "#f85149" : "#3fb950");
        const amt = (amtYi && amtYi[i] != null) ? `${amtYi[i].toFixed(2)} 亿` : null;
        const m = s.macd || {};
        const dif = m.dif ? m.dif[i] : null, dea = m.dea ? m.dea[i] : null;
        // 2026-11-20 owner：「红框（悬停明细）里要显示具体的 RSI 值」——6/12/24 三条一起给
        const _rsi = s.rsi || {};
        const _rv = (k) => (_rsi[k] && _rsi[k][i] != null) ? Number(_rsi[k][i]).toFixed(2) : null;
        const r6 = _rv("rsi6"), r12 = _rv("rsi12"), r24 = _rv("rsi24");
        return `<div style="font-weight:700;margin-bottom:2px">${esc(dates[i])}</div>`
          + `开 ${o[0]}　高 ${o[3]}<br>低 ${o[2]}　收 <b>${o[1]}</b>`
          + (chg != null ? ` <span style="color:${_c}">${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%</span>` : "")
          + (amt ? `<br>成交额 <b>${amt}</b>` : "")
          + ((_volCmpOn && _volCum[i] != null)
            ? (() => {
                // 后端 voldiff 与 amount 同单位（个股=元、指数=手）；amtYi 分支要折成亿。
                // 2026-12-07：负数原来**不带负号**（只显示绝对值）⇒ "累计缩量 346.3万" 看起来
                // 像放量数字；补 "−" 并显式标单位（指数=手、个股=亿）。
                const d0 = amtYi ? (_volCum[i] / 1e8) : _volCum[i];
                return `<br>累计较昨日 <b style="color:${d0 >= 0 ? "#f85149" : "#3fb950"}">`
                  + `${d0 >= 0 ? "+" : "−"}${_volFmt(Math.abs(d0))}${amtYi ? "" : "手"}`
                  + `（${d0 >= 0 ? "累计放量" : "累计缩量"}）</b>`;
              })()
            : "")
          + ((_mz.vwap[i] != null || _mz.zero[i] != null) ? `<br>`
              + (_mz.vwap[i] != null ? `VWAP <b style="color:#f0b429">${_mz.vwap[i]}</b>` : "")
              + (_mz.vwap[i] != null && _mz.zero[i] != null ? "　" : "")
              + (_mz.zero[i] != null ? `0轴 ${_mz.zero[i]}` : "") : "")
          + (dif != null ? `<br><span style="color:#ffffff">DIF ${dif}</span>　`
              + `<span style="color:#ffd000">DEA ${dea}</span>` : "")
          + ((r6 != null || r12 != null || r24 != null)
              ? `<br><span style="color:#ffd000">RSI6 ${r6 ?? "—"}</span>　`
                + `<span style="color:#0acc5a">RSI12 ${r12 ?? "—"}</span>　`
                + `<span style="color:#2b8ed6">RSI24 ${r24 ?? "—"}</span>`
              : "");
      },
    },
    /* 2026-10-26 owner：「可以通过鼠标滚轮放大或者缩小」。
       格子里的 5 分 K 只有 96 根，一根 5 分钟；滚轮 = **时间轴缩放**（与单图同一套手势：
       滚轮缩放、按住拖动平移）。`xAxisIndex: [0,1,2]` 让 K线/量能/MACD 三个窗一起缩，
       否则三窗会错位（十字光标已经把三窗 link 起来了，缩放必须同源）。
       ⚠️ 没有 slider：格子太小，滑块会吃掉 16px 还挡 MACD；要还原就往外滚到底。 */
    dataZoom: [{
      type: "inside", xAxisIndex: [0, 1, 2],
      start: (zoom && typeof zoom.start === "number") ? zoom.start : 0,
      end: (zoom && typeof zoom.end === "number") ? zoom.end : 100,
      zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false,
      preventDefaultMouseMove: true,
    }],
    // 四窗：主图 / 成交额 / MACD / RSI（3×3 紧凑 50/17/9/10.5%，其余布局 32/19/10/18%）。
    // 2026-11-02 owner：「多窗口显示中，成交量的显示太小很难看清楚」；
    // 2026-11-20 owner：「多窗口也要 RSI 6/12/24」；
    // 2026-11-30 owner：「成交额与昨日对比不够清晰」；
    // 2026-12-23 owner：「9 宫格里 K 线太小」⇒ `_mwGridHeights()` 对 3×3 单独放大主图。
    // 开着「密集区」时右侧留白 6→52，多出的 46px 放量价分布直方图（四窗必须同值对齐）
    grid: ((typeof _mwGridHeights === "function") ? _mwGridHeights()
      : [[3, "32%"], ["37%", "19%"], ["58%", "10%"], ["70%", "18%"]])
      .map(([t, h]) => ({ left: 40, right: _mwVpRight, top: t, height: h })),
    xAxis: [
      { type: "category", data: dates, axisLine: { lineStyle: { color: "#3c3d42" } },
        axisLabel: { show: false } },
      { type: "category", data: dates, gridIndex: 1, axisLine: { lineStyle: { color: "#3c3d42" } },
        axisLabel: { show: false } },
      { type: "category", data: dates, gridIndex: 2, axisLine: { lineStyle: { color: "#3c3d42" } },
        axisLabel: { show: false } },
      { type: "category", data: dates, gridIndex: 3, axisLine: { lineStyle: { color: "#3c3d42" } },
        // 时间轴标签只挂在**最底窗(RSI)**；不写死 interval：滚轮缩放后根数会变，
        // 固定"每 dates.length/4 根一个"放大后只剩一两个标签，交给 ECharts 自动避让。
        axisLabel: { color: "#8b8b8b",
          fontSize: (typeof mwLayout !== "undefined" && mwLayout === "3x3") ? 8 : 10,
          margin: (typeof mwLayout !== "undefined" && mwLayout === "3x3") ? 2 : 8 } },   // 3×3 底部留白更紧，字号/边距同步收紧
      // 密集区直方图专用的隐藏 x 轴（不参与 dataZoom，理由同单图）
      { type: "category", data: dates, gridIndex: 0, show: false,
        axisLine: { show: false }, axisTick: { show: false }, axisLabel: { show: false },
        splitLine: { show: false } },
    ],
    yAxis: [
      { scale: true, splitNumber: 3, axisLabel: { color: "#b4b6b8", fontSize: 10 },
        splitLine: { lineStyle: { color: "#323337" } } },
      // 成交额窗（2026-11-02 owner：要能看清成交量）——
      //   ① `scale:false` 从 0 起算（量能大小关系不被"缩放"骗）；
      //   ② 只留 1 个刻度、显示**最大刻度值**（带亿/万单位），不再整条轴空白；
      //   ③ 最小刻度（0）由 formatter 隐藏，免得 9px 小字挤在一起。
      { scale: false, gridIndex: 1, splitNumber: 1,
        axisLabel: { show: true, fontSize: 9, color: "#b4b6b8", margin: 2, formatter: _volFmt },
        splitLine: { show: false }, axisLine: { show: false }, axisTick: { show: false } },
      { scale: true, splitNumber: 2, gridIndex: 2, axisLabel: { show: false },
        splitLine: { show: false } },
      // RSI 窗（2026-11-20）：0~100 固定刻度，只标 50 一条（30/70 用虚线画在 series 里）
      { min: 0, max: 100, gridIndex: 3, splitNumber: 2,
        axisLabel: { show: true, fontSize: 8, color: "#8b949e", margin: 2,
                     interval: 1, formatter: (v) => (v === 0 || v === 100) ? "" : String(Math.round(v)) },
        splitLine: { show: false }, axisLine: { show: false }, axisTick: { show: false } },
      // 量差专用隐藏轴（2026-11-25，index=4）：与成交额窗重叠，对称 ±max
      { gridIndex: 1, show: false, min: -_volCumLim, max: _volCumLim },
    ],
    series: [
      { id: "mw_k", name: "K线", type: "candlestick", data: ohlc, barMaxWidth: 12, barCategoryGap: "10%",
        // 缺口色块 + 日线均线（与单图同一套口径/颜色）
        markArea: (gaps.length || _mwBoxes2.length)
          ? { silent: true, data: gaps.concat(_mwBoxes2) } : undefined,
        // 绘制顺序 = 数组顺序 ⇒ 日MA5 放最后（压过 MA10/20、支撑压力、POC）
        markLine: _mkData.length
          ? { silent: true, symbol: "none", data: _mkData }
          : undefined,
        // 2026-12-06：同花顺配色（阳线红实心 / 阴线白空心），与单图一致
        itemStyle: { color: "#ff3d3d", color0: "#1c1d21",
                     borderColor: "#ff3d3d", borderColor0: "#ffffff", borderWidth: 1 } },
      // 密集成交区：右侧横向直方图（画在网格外留白里，不压 K 线/缺口/画框）
      ...(_vpSeries ? [_vpSeries] : []),
      // 本周期均线（2026-11-20 owner：多窗口也改斐波那契 5/13/21/34/55）。
      // 2026-11-29 owner：「5 分钟/10 分钟线不需要显示分钟级均线，太乱」⇒ 这两个周期**不画**。
      // 30/60 分、日线、周线保持原样（日/周本来就是"真均线"，5/10 分钟的是噪声）。
      // 2026-12-16：15 分钟同样按短周期口径（显示日线 MA 横线，不画分钟级均线）。
      ...(((mwPeriod === "min5" || mwPeriod === "min10" || mwPeriod === "min15"))
        ? []
        : ((Array.isArray(s.mas) && s.mas.length)
          ? s.mas.map((arr, i) => {
              const _mps = (Array.isArray(s.ma_periods) && s.ma_periods.length === s.mas.length)
                ? s.ma_periods : [5, 13, 21, 34, 55];
              const _per = Number(_mps[i]);
              // 610 长线与单图同色（金色）；其余沿用原斐波那契配色
              const _col = _per === 610 ? "#ffcc66" : (MA_COLORS[i] || "#e3b341");
              const o = line(arr, _col, 1.1);
              o.id = "mw_ma" + i;
              o.name = `MA${isFinite(_per) ? _per : ""}`;
              return o;
            })
          : [Object.assign(line(s.ma5, "#e3b341", 1.2), { id: "mw_ma0" })])),
      // 2026-10-25 owner：「多窗口也要支持」——VWAP 与 0 轴，口径与单图同一函数
      ...(_mz.vwap.some(v => v != null) ? [line(_mz.vwap, "#f0b429", 1.6)] : []),
      ...(_mz.zero.some(v => v != null) ? [{ name: "昨收(0轴)", type: "line", data: _mz.zero,
        symbol: "none", connectNulls: false, step: "end",
        lineStyle: { width: 1, color: "#8b949e", type: "dashed" }, itemStyle: { color: "#8b949e" } }] : []),
      // 买卖点（只在该格窗口里有成交时才建这个系列）
      ...(_tradePts.length ? [{ name: "成交", type: "scatter", data: _tradePts, z: 13,
                               symbol: "triangle", symbolSize: 8 }] : []),
      { name: "量能", type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: volSer,
        barMaxWidth: 12,     // 10→12（2026-11-02：九宫格里柱子太细看不清）
        markLine: _daySep.length ? { silent: true, symbol: "none", data: _daySep } : undefined },
      { name: `均量${VOL_MA_BASE}`, type: "line", xAxisIndex: 1, yAxisIndex: 1, data: _volMaBaseM,
        symbol: "none", connectNulls: true, z: 3,
        // 格子里只有 ~120 根、又小，2px 会盖住柱子 ⇒ 这里收成 1.4px，同一色系不换色
        lineStyle: { width: 1.4, color: "#0e9aa7", type: "dashed", opacity: .95 },
        itemStyle: { color: "#0e9aa7" } },
      /* 量差·昨日（与多日分时同款）：红面积=累计放量、绿面积=累计缩量；
         2026-11-30：加**亮色累计主线 + 末端标注（较昨日 ±X 万/亿）+ 零轴**，一眼读出结果。 */
      ...(_volCmpOn ? [
        { name: "累计放量", type: "line", xAxisIndex: 1, yAxisIndex: 4, data: _volCumPos,
          symbol: "none", smooth: true, connectNulls: false, z: 0,
          lineStyle: { width: 0.6, color: "rgba(248,81,73,.75)" },
          areaStyle: { color: "rgba(248,81,73,.45)", origin: 0 } },
        { name: "累计缩量", type: "line", xAxisIndex: 1, yAxisIndex: 4, data: _volCumNeg,
          symbol: "none", smooth: true, connectNulls: false, z: 0,
          lineStyle: { width: 0.6, color: "rgba(63,185,80,.75)" },
          areaStyle: { color: "rgba(63,185,80,.45)", origin: 0 } },
        { name: "量差均线", type: "line", xAxisIndex: 1, yAxisIndex: 4, data: _volCumMa,
          symbol: "none", connectNulls: false, z: 5,
          lineStyle: { width: 1.0, color: "rgba(240,185,11,.65)", type: "dashed" } },
        // 累计主线：亮黄实线，末端直接写结论（省得自己读面积/看 tooltip）
        { name: "累计量差", type: "line", xAxisIndex: 1, yAxisIndex: 4, data: _volCum,
          symbol: "none", connectNulls: false, z: 7,
          lineStyle: { width: 1.8, color: "#ffd166" },
          itemStyle: { color: "#ffd166" },
          markLine: { silent: true, symbol: "none", label: { show: false },
            lineStyle: { color: "rgba(200,200,200,.35)", type: "dashed", width: 1 },
            data: [{ yAxis: 0 }] },
          endLabel: {
            show: true, distance: 2, fontSize: 9, fontWeight: 700,
            color: "#0b1117", backgroundColor: "#ffd166", padding: [1, 3], borderRadius: 3,
            formatter: (p) => {
              const v = p.value;
              if (v == null || !isFinite(v)) return "";
              const d0 = amtYi ? v / 1e8 : v;
              return `较昨 ${d0 >= 0 ? "+" : "-"}${_volFmt(Math.abs(d0))}`;
            },
          } },
      ] : []),
      // MACD：柱 + DIF/DEA 两条线 + 零轴；翻红首根加白边亮红柱 + 三角 + 竖向虚线（见上）
      { id: "mw_macd_hist", name: "MACD柱", type: "bar", xAxisIndex: 2, yAxisIndex: 2,
        data: _histSer, barMaxWidth: 8, z: 1,
        markPoint: _flips.length ? {
          symbol: "triangle", symbolSize: 9, silent: true, z: 12,
          itemStyle: { color: "#ff3b30", borderColor: "#fff", borderWidth: 1 },
          label: { show: false },
          data: _flips.map(i => ({ coord: [i, Number(_hist[i]) || 0] })),
        } : undefined,
        markLine: { silent: true, symbol: "none", data: [
          { yAxis: 0, label: { show: false },
            lineStyle: { color: "rgba(139,148,158,.45)", type: "dashed", width: 1 } },
          ...(_flipLast >= 0 ? [{
            xAxis: _flipLast,
            label: { formatter: "翻红", color: "#ff6b62", fontSize: 8,
                     position: "insideEndTop" },
            lineStyle: { color: "#ff6b62", type: "dashed", width: 1, opacity: .85 },
          }] : []),
          ..._daySep,
        ] } },
      { name: "DIF", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: _macd.dif || [],
        symbol: "none", connectNulls: true, z: 3,
        lineStyle: { width: 1.1, color: "#ffffff" } },
      { name: "DEA", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: _macd.dea || [],
        symbol: "none", connectNulls: true, z: 3,
        lineStyle: { width: 1.1, color: "#ffd000" } },
      // RSI 6/12/24（2026-11-20 owner：多窗口也提供 RSI，分 6/12/24 三档）。
      // 与单图同一实现（Wilder）；30/70 虚线只挂在第一条上，三条共用一套刻度（0~100）。
      ...((s.rsi && (s.rsi.rsi6 || s.rsi.rsi12 || s.rsi.rsi24)) ? [
        { name: "RSI6", type: "line", xAxisIndex: 3, yAxisIndex: 3, data: s.rsi.rsi6 || [],
          symbol: "none", connectNulls: true, z: 3,
          lineStyle: { width: 1.1, color: "#ffd000" },
          // 2026-12-11 owner：RSI<20 超卖（绿带）/ RSI>75 超买（红带），一眼看出超买超卖
          markArea: { silent: true, data: [
            [{ yAxis: 0, itemStyle: { color: "rgba(63,185,80,.10)" } }, { yAxis: 20 }],
            [{ yAxis: 75, itemStyle: { color: "rgba(248,81,73,.10)" } }, { yAxis: 100 }],
          ] },
          markLine: { silent: true, symbol: "none", data: [
            { yAxis: 20, label: { show: false },
              lineStyle: { color: "rgba(139,148,158,.4)", type: "dashed", width: 1 } },
            { yAxis: 75, label: { show: false },
              lineStyle: { color: "rgba(139,148,158,.4)", type: "dashed", width: 1 } },
            ..._daySep,
          ] } },
        { name: "RSI12", type: "line", xAxisIndex: 3, yAxisIndex: 3, data: s.rsi.rsi12 || [],
          symbol: "none", connectNulls: true, z: 3,
          lineStyle: { width: 1.1, color: "#0acc5a" } },
        { name: "RSI24", type: "line", xAxisIndex: 3, yAxisIndex: 3, data: s.rsi.rsi24 || [],
          symbol: "none", connectNulls: true, z: 3,
          lineStyle: { width: 1.1, color: "#2b8ed6" } },
      ] : []),
    ],
  };
  // 2026-12-16：把 MACD 柱闪烁信息挂在非枚举属性上（ECharts 序列化看不到），
  // 供 CSS 高亮框 `_mwMacdPulsePlace` 定位；均线闪烁已取消（2026-12-17）。
  try {
    Object.defineProperty(_opt, "__mwFlash", {
      value: { macd: { pos: _macdPos, idx: _hist.length - 1, val: _histLast, data: _histSer } },
      enumerable: false });
  } catch (e) { /* 忽略 */ }
  return _opt;
}

// 浏览器窗口尺寸变了：最大化状态要跟着重新铺满
window.addEventListener("resize", () => {
  const win = document.getElementById("multiWatchWin");
  if (!win || win.style.display === "none" || !win.classList.contains("mw-max")) return;
  win.style.width = Math.max(320, window.innerWidth - 16) + "px";
  win.style.height = Math.max(240, window.innerHeight - 16) + "px";
  _mwResizeCharts();
});

/* 2026-11-05：渲染签名 —— 「这只票这一格该画的东西」有任何变化才重画。
   包含：代码/周期/根数/末根时间与收盘/实时价/日线MA/支撑压力/成交点数/缩放/密集区开关/画框。 */
function _mwSigOf(it, i) {
  const s = it.series || {}, d = s.dates || [], o = s.ohlc || [];
  const q = it.quote || {}, z = mwZoom[i] || {};
  const bx = (_mwBoxes || {})[String(it.code || "").split("_")[0]] || [];
  return [it.code, mwPeriod, d.length, d[d.length - 1] || "",
          o.length ? o[o.length - 1][1] : "", q.price, q.change_pct,
          it.dma ? JSON.stringify(it.dma) : "",
          it.levels ? JSON.stringify(it.levels) : "",
          (it.trades || []).length, z.start, z.end, _vpOn ? 1 : 0,
          bx.length, bx.length ? JSON.stringify(bx) : ""].join("|");
}

/* 2026-11-05：贴关键均线的「站稳概率」标记 —— 只有 5 分钟周期后端才给。
   颜色：≥38% 红（历史上更可能站上）、30~38% 黄、<30% 灰。
   ⚠️ 只表示「能否站上均线」，不是买入信号：实验里各档的 30 分钟收益几乎无差。 */
/* ===== 2026-12-17 多窗口渲染调度（架构级）=====
   实测（CDP）：单张 ECharts full setOption 26~37ms；一帧里 3~6 张连续同步重画 =
   96~180ms 长任务，拖慢拖动/缩放/十字光标；`await _mwRefreshBoxes()` 又把每 10s 的桥往返
   叠进主帧。改为：mwTick 只做「取数 + 轻量价格 DOM」，图渲染进队列：每格一个任务、
   requestIdleCallback 空闲时一次只画一格（最新一帧覆盖旧任务），用户 pointerdown/wheel
   交互期间暂停，交互结束再补画。 */
let _mwRenderGen = 0;
const _mwPendingRender = {};
let _mwDrainScheduled = false;
let _mwInteractUntil = 0;
let _mwPointerDown = false;

function _mwNoteInteraction() { _mwInteractUntil = performance.now() + 260; }
function _mwNotePointerDown() { _mwPointerDown = true; _mwNoteInteraction(); }
function _mwNotePointerUp() { _mwPointerDown = false; _mwInteractUntil = performance.now() + 200; }
function _mwNotePointerMove() { if (_mwPointerDown) _mwNoteInteraction(); }
function _mwBindInteractWatch() {
  const el = document.getElementById("multiWatchWin");
  if (el && !el._mwInteractBound) {
    el._mwInteractBound = true;
    const opt = { passive: true, capture: true };
    el.addEventListener("pointerdown", _mwNotePointerDown, opt);
    el.addEventListener("wheel", _mwNoteInteraction, opt);
    el.addEventListener("touchstart", _mwNotePointerDown, opt);
    el.addEventListener("touchend", _mwNotePointerUp, opt);
    el.addEventListener("pointermove", _mwNotePointerMove, { passive: true });
  }
  if (!window._mwInteractGlobalBound) {
    window._mwInteractGlobalBound = true;
    window.addEventListener("pointerup", _mwNotePointerUp, { passive: true });
    window.addEventListener("pointercancel", _mwNotePointerUp, { passive: true });
  }
}
function _mwCancelPendingRenders() {
  _mwRenderGen++;
  Object.keys(_mwPendingRender).forEach(k => { delete _mwPendingRender[k]; });
  _mwDrainScheduled = false;
  _mwInteractUntil = 0;
}
function _mwScheduleRenderDrain() {
  if (_mwDrainScheduled) return;
  _mwDrainScheduled = true;
  const _run = () => { _mwDrainScheduled = false; _mwDrainStep(); };
  if (typeof requestIdleCallback === "function") requestIdleCallback(_run, { timeout: 160 });
  else setTimeout(_run, 16);
}
function _mwDrainStep() {
  if (document.visibilityState === "hidden") { setTimeout(_mwScheduleRenderDrain, 500); return; }
  if (performance.now() < _mwInteractUntil) {   // 用户正在拖/缩放/滚轮：先稳住交互
    setTimeout(_mwScheduleRenderDrain, 120);
    return;
  }
  let pick = null;
  const keys = Object.keys(_mwPendingRender);
  for (const k of keys) {
    const job = _mwPendingRender[k];
    if (!job) continue;
    if (job.gen !== _mwRenderGen) { delete _mwPendingRender[k]; continue; }
    delete _mwPendingRender[k];
    pick = { i: Number(k), job };
    break;
  }
  if (!pick) return;
  if (document.visibilityState === "hidden") { _mwPendingRender[pick.i] = pick.job; return; }
  try { _mwRenderCell(pick.i, pick.job); } catch (e) { /* 静默 */ }
  if (Object.keys(_mwPendingRender).length) _mwScheduleRenderDrain();
}

function _mwRenderCell(i, job) {
  if (!job || job.gen !== _mwRenderGen) return;
  const it = job.it, s = job.s || {};
  // 排队期间用户可能改票 / 切周期 ⇒ 旧帧直接丢弃
  const curCode = _mwNormCode(mwCodes[i] || "");
  if (!curCode || curCode !== _mwNormCode(job.code || "") || job.period !== mwPeriod) return;
  let inst = mwInsts[i];
  if (!inst) {
    const el = document.getElementById("mwChart" + i);
    if (!el || !window.echarts) {   // 图库还没就绪：触发按需加载 + 清签名让下一拍重入队（不丢数据）
      _ensureEcharts().catch(() => {});
      mwSig[i] = "";
      return;
    }
    inst = mwInsts[i] = echarts.init(el);
    _mwBindZoom(i, inst);
    _mwBindCrosshair();   // 懒建出的格也要补上跨格同步
  }
  try {
    // 把该格当前的缩放窗口喂回去 —— `notMerge:true` 会把上一步的 dataZoom 一起清掉
    const _opt = _mwOption(s, it.dma, it.levels, it.trades, mwZoom[i], it.code, it.ma5flag);
    inst.setOption(_opt, { notMerge: true });
    mwSeriesData[i] = s;          // 2026-12-20：双击日K查看当日分时用
    const _fm = _opt.__mwFlash;
    const _mfwm = (_fm && _fm.macd) || {};
    _mwFlashCells[i] = { inst, stateKey: String(it.code || "") + "|" + mwPeriod,
                         macdPos: !!_mfwm.pos,
                         macdIdx: (_mfwm.idx != null ? _mfwm.idx : -1),
                         macdVal: _mfwm.val, macdData: _mfwm.data || [] };
    try { _mwMacdPulsePlace(i, _mwFlashCells[i]); } catch (e) { /* 忽略 */ }
  } catch (e) {
    // 2026-11-25：不再静默 —— 先把错误摆出来，再**关掉量差指标重画一次**保证有图
    try {
      console.error("[多窗口] 渲染失败:", e);
      try { _diagReport("mw_render_error", 0,
        String(e && e.message ? e.message : e).slice(0, 160)); } catch (_) { }
      _paToast("多窗口渲染失败：" + (e && e.message ? e.message : e), "err");
      window._mwVolCmpFallback = true;
      const _opt2 = _mwOption(s, it.dma, it.levels, it.trades, mwZoom[i], it.code,
                              it.ma5flag);
      inst.setOption(_opt2, { notMerge: true });
      const _fm2 = _opt2.__mwFlash;
      const _mfwm2 = (_fm2 && _fm2.macd) || {};
      _mwFlashCells[i] = { inst, stateKey: String(it.code || "") + "|" + mwPeriod,
                           macdPos: !!_mfwm2.pos,
                           macdIdx: (_mfwm2.idx != null ? _mfwm2.idx : -1),
                           macdVal: _mfwm2.val, macdData: _mfwm2.data || [] };
      try { _mwMacdPulsePlace(i, _mwFlashCells[i]); } catch (e) { /* 忽略 */ }
    } catch (e2) {
      try { _paToast("多窗口渲染失败（回退后仍失败）：" + (e2 && e2.message ? e2.message : e2), "err"); } catch (_) { }
      mwSig[i] = "";
    }
  }
}

async function mwTick() {
  // 单飞：上一轮没回来就别叠。但**超时不再死等**——GUI 主线程卡死时 apiCall 永不
  // resolve（2026-12-14 实测），旧逻辑会让 mwBusy 永久 true、多窗口从此不再更新。
  if (mwBusy) {
    if (Date.now() - mwBusyAt < MW_BUSY_TIMEOUT_MS) return;
    mwBusy = false;                          // 卡死超时：强制放行本拍
  }
  // 窗口最小化/切后台时跳过：6 只票每轮 ~6s 的计算量，没必要喂给看不见的窗口
  if (document.visibilityState === "hidden") return;
  // 2026-12-17：在任一看盘窗里打开个股 K 线弹窗（全屏盖住多窗口）时暂停背景轮询/重绘；
  // 关闭弹窗时 closeStockChart 会 _mwKickTick() 立即补一拍。
  if (chartModalOpen) return;
  // 2026-11-05：浮层已关掉就别空跑（独立原生窗口模式没有这个浮层，跳过该判断）
  const _win = document.getElementById("multiWatchWin");
  if (!MW_WINDOW_MODE && _win && _win.style.display === "none") return;
  // 只请求**当前布局可见**的那几只：3×2 时后 3 只不下发（省 1/3 的取数与渲染）。
  // 2026-12-23：同一代码可能同时出现在两个格子（owner 截图 002261 重复）——
  // 请求按唯一代码去重，回包按 `_idxByCode` 分发到所有匹配格；否则旧
  // `mwCodes.indexOf(it.code)` 永远只更新第一格，第二格永久空白/不更新。
  const _visible = mwCodes.slice(0, mwN());
  const _idxByCode = {};
  _visible.forEach((c, k) => { if (c) (_idxByCode[c] = _idxByCode[c] || []).push(k); });
  const codes = Object.keys(_idxByCode);
  if (!codes.length) return;
  try { await _ensureEcharts(); } catch (e) { return; }   // P2-5：图库未就绪本轮跳过，下一拍再来
  mwBusy = true;
  mwBusyAt = Date.now();
  let _mwNeedWarm = false;
  try {
    // 2026-12-17：画框刷新改为后台不阻塞主帧（每 10s 节流；新框下一拍进入 markArea）
    _mwRefreshBoxes();
    const _known = {};
    // 只有该代码的**全部**可见格都渲染过，才发送 known_sig 走瘦帧；
    // 否则新加的重复格会收到 unchanged=true，永远拿不到 series。
    codes.forEach(c => {
      const _idxs = _idxByCode[c] || [];
      if (mwFrameSig[c] && _idxs.length
          && _idxs.every(i => mwSeriesData[i] && mwSig[i])) _known[c] = mwFrameSig[c];
    });
    const r = await apiCall("load_multi_chart", codes, mwPeriod, MW_TAIL, _known);
    const items = (r && r.items) || [];
    items.forEach(it => {
      const _idxs = _idxByCode[it.code] || [];
      if (!_idxs.length) return;
      // 2026-12-16：切布局/新格首帧还在后台算（warming）⇒ 600ms 后快补一拍，别等 4s 轮询
      if (it.warming || it.ok === false) _mwNeedWarm = true;
      if (it.sig) mwFrameSig[it.code] = it.sig;   // 记下版本（下一跳据此换瘦帧）
      _idxs.forEach(i => {
      if (it.name) _mwSetOptionName(i, it.code, it.name);   // 手输代码 → 显示名称
      const px = document.getElementById("mwPx" + i);
      const q = it.quote || {};
      if (px && q.price != null) {
        const p = q.change_pct;
        const cls = (p == null || p === 0) ? "cell-dim" : (p > 0 ? "up" : "down");
        let html = `<span class="${cls}">${fmt(q.price)}`
          + (p == null ? "" : ` ${p >= 0 ? "+" : ""}${Number(p).toFixed(2)}%`) + `</span>`;
        // 2026-10-28 owner：价格旁边显示 5 日乖离度（门限灯：≥+8% 红、否则绿）
        const _b5 = bias5FromDma(it.dma, q.price);
        if (_b5 != null) {
          html += ` <span class="${bias5Color(_b5)}" style="font-size:10px;opacity:.9"`
            + ` title="${esc(bias5Tip(_b5))}">乖离${_b5 >= 0 ? "+" : ""}${_b5.toFixed(1)}%</span>`;
        }
        // 日线 MA5「走平上翘」（2026-11-26 owner）：走平上翘=亮青▲（2026-12-14 原金色与
        // 日MA13 黄撞色，改青），仅走平=灰字
        const _mf = it.ma5flag || {};
        if (_mf.state === "flat_turn_up") {
          html += ` <span style="color:#00e5ff;font-size:10px;font-weight:700"`
            + ` title="5日线走平上翘：MA5 ${_mf.ma5}，今日斜率 +${_mf.slope1}%/日；前4日 MA5 振幅 ${_mf.flat_range}%（≤2%）">5日线走平上翘▲</span>`;
        } else if (_mf.state === "flat") {
          html += ` <span class="cell-dim" style="font-size:10px"`
            + ` title="5日线走平：前4日 MA5 振幅 ${_mf.flat_range}%（≤2%），今日斜率 ${_mf.slope1}%/日">5日线走平</span>`;
        }
        if (px._mwHtml !== html) { px._mwHtml = html; px.innerHTML = html; }
      }
      if (it.unchanged) return;                 // 后端帧没变（瘦帧）：价格已更新，图不动
      if (!it.ok) return;
      const s = it.series || {};
      if (!s.dates || !s.dates.length) return;
      // 2026-12-17：均线闪烁已取消（owner：太闪眼）；仅保留 MACD 最新柱正负状态进签名
      const _mhArr = (s.macd && Array.isArray(s.macd.hist)) ? s.macd.hist : [];
      const _mLast = _mhArr.length ? Number(_mhArr[_mhArr.length - 1]) : NaN;
      const _macdPosSig = (isFinite(_mLast) && _mLast > 0) ? "1" : "0";
      // 数据/缩放/画框/MACD 正负都没变 ⇒ 不重建（盘前盘后这是绝大多数情况）
      const _sig = _mwSigOf(it, i) + "|mp:" + _macdPosSig;
      if (_sig === mwSig[i]) return;
      mwSig[i] = _sig;
      // 入队：同格只保留最新一帧；真正 setOption 在空闲/交互结束后一次一格执行
      _mwPendingRender[i] = { gen: _mwRenderGen, code: it.code, period: mwPeriod,
                              sig: _sig, it, s };
      _mwScheduleRenderDrain();
      });
    });
  } catch (e) { /* 静默：下一跳重试 */ }
  finally {
    mwBusy = false;
    if (!_mwNeedWarm) _mwWarmCount = 0;
    if (_mwNeedWarm && !_mwWarmTimer && _mwWarmCount < 20
        && document.visibilityState !== "hidden") {
      _mwWarmTimer = setTimeout(() => {
        _mwWarmTimer = null;
        _mwWarmCount++;
        _mwKickTick();
      }, 600);
    }
  }
}
