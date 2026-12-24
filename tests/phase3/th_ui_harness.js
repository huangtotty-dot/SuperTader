// 历史成交页渲染冒烟：用 DOM 桩在 node 里真跑 renderTradeHistory，检查**每张图都渲染了**。
//
// 为什么要这个：2026-10-10 出过一次「三张图空白」——renderTradeHistory 里一个 const
// 声明晚于使用（TDZ ReferenceError），函数跑到中间就抛了，后面的图**静默留白**，
// 界面上没有任何提示。node --check 查不出这种错（语法合法），只有真跑一遍才发现。
//
// 用法：node tests/phase3/th_ui_harness.js <ledger.json>
// 退出码：0 = 全部图渲染；1 = 有图没渲染 / 抛异常。失败时打印每张图的状态。

const fs = require('fs');
const path = require('path');

const APP = process.env.TH_APP || path.join(__dirname, '..', '..', 'web', 'app.js');
const ledPath = process.argv[2];
if (!ledPath) { console.error('用法: node th_ui_harness.js <ledger.json>'); process.exit(2); }
const led = JSON.parse(fs.readFileSync(ledPath, 'utf8'));
// renderTradeHistory 在 !imported 时会走「尚未导入」分支直接返回 ⇒ 会表现成「五张图都没画」，
// 看起来像 UI bug。这里显式挡一道，让 fixture 的问题一眼可辨。
if (!led.imported) {
  console.error('台账缺 imported=true —— 这不是 UI bug，是 fixture 没按 GUI 落盘的样子构造。');
  process.exit(2);
}

// ---- 把源码里的注释/字符串/正则换成等长空格（保留行号与下标），便于安全地配平大括号 ----
// 正则字面量里可能含引号（如 /[&<>"']/g），不识别就会把引号当字符串起点、整段弄乱。
// 用标准启发式判断 `/` 是正则还是除号：看前一个有意义字符。
function regexAllowed(prev) {
  if (prev === '') return true;
  return '(,=:[!&|?{};+-*%^~<>'.includes(prev);
}
function blank(code) {
  const out = [];
  let i = 0;
  const n = code.length;
  let prev = '';                       // 上一个有意义字符（跳过空白）
  const push = (str) => { out.push(str); };
  while (i < n) {
    const c = code[i];
    if (c === '/' && code[i + 1] === '/') {
      let j = code.indexOf('\n', i); if (j < 0) j = n;
      push(' '.repeat(j - i)); i = j;
    } else if (c === '/' && code[i + 1] === '*') {
      let j = code.indexOf('*/', i + 2); j = j < 0 ? n : j + 2;
      push(code.slice(i, j).replace(/[^\n]/g, ' ')); i = j;
    } else if (c === '/' && regexAllowed(prev)) {
      let j = i + 1, inClass = false;
      while (j < n) {
        const d = code[j];
        if (d === '\\') { j += 2; continue; }
        if (d === '[') inClass = true;
        else if (d === ']') inClass = false;
        else if (d === '/' && !inClass) { j++; break; }
        else if (d === '\n') break;                 // 未闭合，当除号处理
        j++;
      }
      push(code.slice(i, j).replace(/[^\n]/g, ' ')); i = j;
    } else if (c === "'" || c === '"' || c === '`') {
      let j = i + 1;
      while (j < n) {
        if (code[j] === '\\') { j += 2; continue; }
        if (code[j] === c) { j++; break; }
        j++;
      }
      push(' '.repeat(j - i)); i = j;
    } else {
      push(c); i++;
      if (!/\s/.test(c)) prev = c;
    }
  }
  return out.join('');
}

const src = fs.readFileSync(APP, 'utf8');
const srcBlank = blank(src);

// 按 `function name(` 定位，在**去注释源码**上配平大括号，再用**同一区间**切原源码
function extract(name) {
  const re = new RegExp('\\bfunction\\s+' + name + '\\s*\\(');
  const m = re.exec(srcBlank);
  if (!m) throw new Error('app.js 里找不到函数: ' + name);
  let depth = 0, started = false;
  for (let i = m.index; i < srcBlank.length; i++) {
    if (srcBlank[i] === '{') { depth++; started = true; }
    else if (srcBlank[i] === '}') { depth--; if (started && depth === 0) return src.slice(m.index, i + 1); }
  }
  throw new Error('大括号不配平: ' + name);
}

const NEEDED = ['esc', 'fmt', 'clsOf', 'pnlColor', 'echGuard', '_jgdSlice',
                '_thLiveOverlay', '_thTurn2mInfo', 'renderTradeHistory'];
const body = NEEDED.map(extract).join('\n\n');

// ---- DOM / ECharts 桩 ----
function mkEl(id) {
  return { id, innerHTML: '', textContent: '', value: '', style: {}, dataset: {},
           classList: { add() {}, remove() {} }, querySelectorAll: () => [], querySelector: () => null };
}
const els = {};
const errors = [];
const rendered = [];
const cleared = [];

const sandbox = {
  document: {
    getElementById: (id) => (els[id] || (els[id] = mkEl(id))),
    querySelectorAll: () => [],
    querySelector: () => null,
  },
  console: { error: (...a) => errors.push(a.map(String).join(' ')), log: () => {}, warn: () => {} },
  echRender: (id) => rendered.push(id),
  echClear: (id) => cleared.push(id),
  // 累计收益趋势图用了 `new echarts.graphic.LinearGradient(...)`，做T图会查 `echInstances`
  // 挂点击事件 —— 桩里缺这两个全局会整张图抛 ReferenceError（2026-12-08 前的既存失败）。
  echarts: { graphic: { LinearGradient: function () { return {}; } } },
  echInstances: {},
  ECH_BASE: { grid: {}, xAxis: {}, yAxis: {}, tooltip: {} },
  state: {},
};

const factory = new Function(...Object.keys(sandbox),
  body + '\nreturn { renderTradeHistory, _thLiveOverlay };');
const mod = factory(...Object.values(sandbox));

const EXPECT = ['echThMonth', 'echThTNet', 'echThFee', 'echThT', 'echThCumPct'];
const accts = (led.accounts || []).map((a) => a.account);

let bad = 0;
function run(mode, label) {
  rendered.length = 0; cleared.length = 0; errors.length = 0;
  // 模拟顶部的账户下拉（多账户时显示，选中值为 mode）
  const sel = sandbox.document.getElementById('thAccount');
  sel.style = { display: accts.length > 1 ? '' : 'none' };
  sel.value = mode || '';
  sel.dataset = { built: accts.join('|') };
  try {
    mod.renderTradeHistory(led);
  } catch (e) {
    console.log(`  ✗ ${label}: 抛异常 ${e.message}`);
    bad++; return;
  }
  const missing = EXPECT.filter((x) => !rendered.includes(x));
  const guarded = errors.length;
  if (missing.length) { console.log(`  ✗ ${label}: 未渲染 ${missing.join(', ')}`); bad++; }
  else console.log(`  ✓ ${label}: 五张图全部渲染${guarded ? `（${guarded} 张被 echGuard 兜住，见下）` : ''}`);
  errors.forEach((e) => console.log(`      [echGuard] ${e}`));
}

console.log(`历史成交页渲染冒烟（ledger: ${path.basename(ledPath)}, 账户 ${accts.length} 个）`);
run(null, '全部账户');
accts.forEach((a) => run(a, `账户 ${a}`));

// ---- 故障注入：让月度数组崩掉，验证 echGuard 不让它连累其它图 ----
const broken = JSON.parse(JSON.stringify(led));
broken.t_monthly = [{ month: null, realized: null, fees: null }];
const real = led.t_monthly; led.t_monthly = broken.t_monthly;
rendered.length = 0; errors.length = 0;
try {
  mod.renderTradeHistory(led);
  const stillOk = EXPECT.filter((x) => x !== 'echThT' && x !== 'echThTNet')
                        .every((x) => rendered.includes(x));
  console.log(stillOk
    ? '  ✓ 故障注入：做T 数据崩了，其余图仍照画（echGuard 生效）'
    : '  ✗ 故障注入：一张图崩掉连累了其它图');
  if (!stillOk) bad++;
} catch (e) {
  console.log(`  ✗ 故障注入：异常逃逸出 echGuard: ${e.message}`);
  bad++;
}
led.t_monthly = real;

// ---- 实时覆盖（2026-12-08）：导入后台账的浮动跟随 10s 报价，且反复渲染不累加 ----
try {
  const live = {
    imported: true,
    stocks: [{ account: '东方', code: '600000', name: '测试甲', open_qty: 300, cost_basis: 2700,
               realized: 100, unrealized: 0, market_value: 0, total_pnl: 100,
               buy_amt: 2700, sell_amt: 0, fees: 0, n_trades: 5, pnl_pct: 3.7,
               first: '2026-01-05', last: '2026-03-02', mtd_base_pnl: 50 }],
    accounts: [{ account: '东方', realized: 100, unrealized: 0, market_value: 0, total_pnl: 100,
                 buy_amt: 2700, n_trades: 5, n_stocks: 1, open_qty: 300, open_cost: 2700 }],
    cum: [{ account: '东方', date: '2026-03-02', cum_realized: 100, cum_buy: 2700, cum_total: 100 }],
    cum_all: [{ date: '2026-03-02', cum_realized: 100, cum_buy: 2700, cum_total: 100,
                pct_total: 3.7, delta_total: 100 }],
    total_realized: 100, total_unrealized: 0, total_pnl: 100,
  };
  sandbox.state.quotes = [{ code: '600000', price: 10.0 }];
  const a = mod._thLiveOverlay(JSON.parse(JSON.stringify(live)));
  const b = mod._thLiveOverlay(a);        // 再叠一次必须幂等
  const s = a.stocks[0];
  const livePts = a.cum_all.filter(x => x.live).length;
  const ok = Math.abs(s.unrealized - 300) < 0.01          // 10×300 − 2700
    && Math.abs(a.total_pnl - 400) < 0.01                 // 已实现 100 + 浮动 300
    && Math.abs(a.accounts[0].total_pnl - 400) < 0.01
    && Math.abs(s.mtd_reduction - 350) < 0.01             // 400 − 上月末 50
    && livePts === 1                                      // 只补一个今日实时点
    && Math.abs(b.total_pnl - 400) < 0.01                 // 幂等：不累加
    && b.cum_all.filter(x => x.live).length === 1
    && b.stocks[0].code === '600000' && b.stocks[0].open_qty === 300;
  console.log(ok ? '  ✓ 实时覆盖：浮动/合计/本月减亏按实时价重算，重复叠加幂等'
                 : '  ✗ 实时覆盖：数值或幂等性不符（见上）');
  if (!ok) bad++;
  // 报价里没有该票 ⇒ 保持台账原值，绝不把浮动清零
  sandbox.state.quotes = [{ code: '999999', price: 1.0 }];
  const c = mod._thLiveOverlay(JSON.parse(JSON.stringify(live)));
  const keepOk = c.stocks[0].unrealized === 0 && c.total_pnl === 100 && !c._th_live;
  console.log(keepOk ? '  ✓ 无实时价：保留台账原值（不清零）' : '  ✗ 无实时价：台账原值被改坏');
  if (!keepOk) bad++;
} catch (e) {
  console.log(`  ✗ 实时覆盖：抛异常 ${e.message}`);
  bad++;
}

// ---- 券商口径（2026-12-08）：实持股数 ×(实时价 − 券商摊薄成本) ----
// 台账只知道 300 股（当日买入 300 股还没导入），券商实持 600 股 ⇒ 两个口径并排给，互不污染。
try {
  const liveB = {
    imported: true,
    stocks: [{ account: '东方', code: '600000', name: '测试甲', open_qty: 300, cost_basis: 2700,
               realized: 100, unrealized: 0, market_value: 0, total_pnl: 100,
               pos_qty: 600, pos_cost: 5, pos_gap: 300, broker_pnl: 0 }],
    accounts: [{ account: '东方', realized: 100, unrealized: 0, total_pnl: 100, buy_amt: 2700 }],
    cum: [], cum_all: [], total_realized: 100, total_unrealized: 0, total_pnl: 100,
  };
  sandbox.state.quotes = [{ code: '600000', price: 10.0 }];
  const b = mod._thLiveOverlay(JSON.parse(JSON.stringify(liveB)));
  const sb = b.stocks[0];
  const okB = Math.abs(sb.broker_pnl - 3000) < 0.01            // 600×10 − 600×5
    && Math.abs(sb.unrealized - 300) < 0.01                    // 台账口径不受券商口径影响
    && Math.abs(b.accounts[0].broker_pnl - 3000) < 0.01
    && Math.abs(b.accounts[0].unrealized - 300) < 0.01;
  console.log(okB ? '  ✓ 券商口径：按实持股数重算，台账口径保持不变'
                  : '  ✗ 券商口径：数值不符或污染了台账口径');
  if (!okB) bad++;
} catch (e) {
  console.log(`  ✗ 券商口径：抛异常 ${e.message}`);
  bad++;
}

// ---- 回本需涨（2026-12-16 owner 更正：按**历史总亏损「合计」**，当前持仓规模补回）----
try {
  const mkLed = (realized, qty) => ({
    imported: true,
    stocks: [{ account: '东方', code: '600000', name: '测试甲', open_qty: qty, cost_basis: qty * 10,
               realized: realized, unrealized: 0, market_value: 0, total_pnl: realized,
               pos_qty: qty, pos_cost: 9, pos_gap: 0, broker_pnl: null, misc: 0,
               buy_amt: qty * 10, sell_amt: 0, fees: 0, n_trades: 1, pnl_pct: 0,
               first: '2026-01-05', last: '2026-01-05' }],
    accounts: [{ account: '东方', realized: realized, unrealized: 0, total_pnl: realized, buy_amt: qty * 10 }],
    cum: [], cum_all: [], total_realized: realized, total_unrealized: 0, total_pnl: realized,
  });
  sandbox.state.quotes = [{ code: '600000', price: 10.0 }];
  // 历史总亏损 500 元；当前 100 股 × 10 元 = 市值 1000 ⇒ 需涨 50%（目标价 15 元）
  mod.renderTradeHistory(mkLed(-500, 100));
  const htmlLoss = els.thBody.innerHTML;
  const okLoss = htmlLoss.includes('回本需涨')
    && htmlLoss.includes('+50%')
    && htmlLoss.includes('目标价 15')
    && htmlLoss.includes('历史总亏损 500');
  // 历史合计盈利 ⇒ 不显示
  mod.renderTradeHistory(mkLed(300, 100));
  const htmlProfit = els.thBody.innerHTML;
  const okProfit = htmlProfit.includes('回本需涨') && !htmlProfit.includes('目标价');
  // 历史亏损但当前已清仓（qty=0）⇒ 无法按当前持仓规模算，显示 —
  mod.renderTradeHistory(mkLed(-500, 0));
  const htmlFlat = els.thBody.innerHTML;
  const okFlat = htmlFlat.includes('回本需涨') && !htmlFlat.includes('目标价');
  console.log(okLoss && okProfit && okFlat
    ? '  ✓ 回本需涨：按历史总亏损/当前持仓市值显示 +50%（目标价 15），合计盈利或已清仓显示 —'
    : '  ✗ 回本需涨：列渲染或口径不符');
  if (!(okLoss && okProfit && okFlat)) bad++;
} catch (e) {
  console.log(`  ✗ 回本需涨：抛异常 ${e.message}`);
  bad++;
}

// ---- 最近两个月由亏转盈（2026-12-24 owner）：基线为两个月前/上月末，当前合计 >= 0 ----
try {
  const mkStock = (code, name, cur, b2, b1) => ({
    account: '东方', code, name, open_qty: 100, cost_basis: 1000,
    realized: cur, unrealized: 0, market_value: 1000, total_pnl: cur,
    buy_amt: 1000, sell_amt: 0, fees: 0, n_trades: 1, pnl_pct: 0,
    first: '2026-01-05', last: '2026-12-01',
    turn2_base: '2026-10-23', turn2_base_pnl: b2,
    mtd_base: '2026-11-30', mtd_base_pnl: b1,
  });
  const ledTurn = {
    imported: true,
    stocks: [
      mkStock('600001', '两月前亏损', 300, -500, -200),   // 两个月前负 → 现在正：标
      mkStock('600002', '上月末转盈', 50, 100, -80),      // 两个月前已正，上月末负 → 现在正：标
      mkStock('600003', '仍然亏损', -10, -500, -20),      // 现在仍负：不标
      mkStock('600004', '一直盈利', 200, 100, 50),        // 基线都正：不标
    ],
    accounts: [{ account: '东方', realized: 0, unrealized: 0, total_pnl: 0, buy_amt: 4000 }],
    cum: [], cum_all: [], total_realized: 0, total_unrealized: 0, total_pnl: 0,
  };
  sandbox.state.quotes = [];
  mod.renderTradeHistory(JSON.parse(JSON.stringify(ledTurn)));
  const htmlTurn = els.thBody.innerHTML;
  const marks = (htmlTurn.match(/data-turn2m="1"/g) || []).length;
  const okTurn = marks > 0
    && htmlTurn.includes('两月前亏损') && htmlTurn.includes('上月末转盈')
    && htmlTurn.includes('近两个月由亏转盈 2 只')
    && (htmlTurn.match(/🌟 近两月由亏转盈<\/span>/g) || []).length === 2
    && !htmlTurn.includes('当前 +200')      // 一直盈利的不带标记说明
    && !htmlTurn.includes('当前 -10')       // 仍然亏损的不带标记说明
    && htmlTurn.includes('两个月前（2026-10-23）合计 -500（亏损） → 当前 +300（盈利）')
    && htmlTurn.includes('上月末（2026-11-30）合计 -80（亏损） → 当前 +50（盈利）');
  console.log(okTurn ? '  ✓ 近两月由亏转盈：两个月前/上月末为亏且当前盈利 → 徽标+行高亮+汇总 2 只'
                     : '  ✗ 近两月由亏转盈：标记数量/文案不符');
  if (!okTurn) bad++;
} catch (e) {
  console.log(`  ✗ 近两月由亏转盈：抛异常 ${e.message}`);
  bad++;
}

console.log(bad ? `\n结果: ${bad} 项失败` : '\n结果: ALL PASS');
process.exit(bad ? 1 : 0);
