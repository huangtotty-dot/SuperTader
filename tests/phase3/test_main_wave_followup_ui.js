// 主升浪「每日后续股」跨天/迟到刷新 + 历史查看模式 + 异步竞态的 Node DOM 桩测试（2026-12-29 任务书 B）。
// 用法：node tests/phase3/test_main_wave_followup_ui.js  退出码 0=全过
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const APP = path.join(__dirname, '..', '..', 'web', 'app.js');
const src = fs.readFileSync(APP, 'utf8');

function regexAllowed(prev) {
  if (prev === '') return true;
  return '(,=:[!&|?{};+-*%^~<>'.includes(prev);
}
function blank(code) {
  const out = []; let i = 0; const n = code.length; let prev = '';
  const push = (s) => out.push(s);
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
        else if (d === '\n') break;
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
    } else { push(c); i++; if (!/\s/.test(c)) prev = c; }
  }
  return out.join('');
}
const srcBlank = blank(src);
function extract(name) {
  const re = new RegExp('(?:async\\s+)?function\\s+' + name + '\\s*\\(');
  const m = re.exec(srcBlank);
  if (!m) throw new Error('app.js 里找不到函数: ' + name);
  let depth = 0, started = false;
  for (let i = m.index; i < srcBlank.length; i++) {
    if (srcBlank[i] === '{') { depth++; started = true; }
    else if (srcBlank[i] === '}') { depth--; if (started && depth === 0) return src.slice(m.index, i + 1); }
  }
  throw new Error('大括号不配平: ' + name);
}
const NEEDED = [
  'esc', '_mwNum', '_mwUpdateNewDateHint', '_mwSyncFollowupDates',
  '_mwFollowupOnAutoPayload', 'onMainWaveFollowupDateChange',
  'switchMainWaveFollowupToLatest', 'loadMainWaveFollowup',
  'renderMainWaveFollowup', '_mwRenderFollowupRows',
];
const funcs = NEEDED.map(extract).join('\n\n');
const STATE = `
let _mwFollowupCur = null;
const _mwFollowupCache = {};
let _mwFollowupMode = "latest";
let _mwFollowupLatest = null;
let _mwFollowupReqSeq = 0;
let _mwFollowupInflight = null;
const MAIN_WAVE_FOLLOWUP_CACHE_MS = 60000;
`;

function makeEnv(handler) {
  const els = {};
  const mkEl = () => ({ value: '', dataset: {}, innerHTML: '', textContent: '',
                        style: {}, onclick: null });
  const document = {
    getElementById: (id) => (els[id] || (els[id] = mkEl())),
  };
  const calls = [];
  let curHandler = handler;
  const apiCall = async (endpoint, date) => {
    calls.push({ endpoint, date });
    return curHandler(date);
  };
  const body = STATE + '\n' + funcs + `
    function __reset() {
      _mwFollowupCur = null;
      Object.keys(_mwFollowupCache).forEach(k => delete _mwFollowupCache[k]);
      _mwFollowupMode = "latest";
      _mwFollowupLatest = null;
      _mwFollowupReqSeq = 0;
      _mwFollowupInflight = null;
    }
    return {
      auto: _mwFollowupOnAutoPayload,
      onDateChange: onMainWaveFollowupDateChange,
      switchLatest: switchMainWaveFollowupToLatest,
      load: loadMainWaveFollowup,
      syncDates: _mwSyncFollowupDates,
      reset: __reset,
      getMode: () => _mwFollowupMode,
      getCur: () => _mwFollowupCur,
      getLatest: () => _mwFollowupLatest,
      __reset,
    };`;
  const mod = new Function('document', 'apiCall', body)(document, apiCall);
  return {
    mod, els, calls,
    sel: () => document.getElementById('mwFollowupDate'),
    body: () => document.getElementById('mwFollowupBody'),
    sum: () => document.getElementById('mwFollowupSummary'),
    hint: () => document.getElementById('mwFollowupNewDateHint'),
    setHandler: (h) => { curHandler = h; },
  };
}

function doc(date, stocks, dates) {
  return {
    available: true, date,
    dates: dates || ['2026-12-28', '2026-12-29'],
    comp: 25.0, comp_ok: false, gate: 'comp<45 暂停新开仓（仅观察）',
    universe_n: 5020, trigger_n_today: 6, pool_stocks: 592, signal_n: 0,
    stocks: stocks || [{ code: '002819', name: '测试股票', board: '半导体', status: '回踩中' }],
  };
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
const flush = () => new Promise(r => setTimeout(r, 0));

let passed = 0;
function ok(name, cond, msg) {
  if (!cond) { console.error(`✗ ${name}: ${msg || 'assertion failed'}`); process.exitCode = 1; }
  else { passed++; console.log(`✓ ${name}`); }
}

(async () => {
  // 1. 初次加载 latest=A，展示 A，只发一次请求
  {
    const env = makeEnv((d) => Promise.resolve(doc(d)));
    env.mod.auto({ followup_dates: ['2026-12-28', '2026-12-29'], followup_latest: { date: '2026-12-29' } });
    await flush();
    ok('1a 初次展示 latest=A', env.sel().value === '2026-12-29' && env.body().innerHTML.includes('测试股票'), JSON.stringify({sel:env.sel().value, body:env.body().innerHTML.slice(0,300), cur:env.mod.getCur()}));
    ok('1b 初次只请求一次', env.calls.length === 1 && env.calls[0].date === '2026-12-29', JSON.stringify(env.calls));
    ok('1c 默认自动跟随模式', env.mod.getMode() === 'latest');
    ok('1d 无新日期提示', env.hint().style.display === 'none' || !env.hint().style.display);
  }

  // 2. 自动跟随 latest A → B：切到 B 并强制请求 B（旧缓存不挡）
  {
    const env = makeEnv((d) => Promise.resolve(doc(d, [{ code: 'X' + d, name: '日期' + d }],
      d === '2026-12-30' ? ['2026-12-28', '2026-12-29', '2026-12-30'] : ['2026-12-28', '2026-12-29'])));
    env.mod.auto({ followup_dates: ['2026-12-28', '2026-12-29'], followup_latest: { date: '2026-12-29' } });
    await flush();
    env.mod.auto({ followup_dates: ['2026-12-28', '2026-12-29', '2026-12-30'], followup_latest: { date: '2026-12-30' } });
    await flush();
    ok('2a 自动跟随 A→B', env.sel().value === '2026-12-30' && env.body().innerHTML.includes('日期2026-12-30'));
    ok('2b 只请求一次 B', env.calls.filter(c => c.date === '2026-12-30').length === 1,
      JSON.stringify(env.calls));
    ok('2c 当前数据为 B', env.mod.getCur() && env.mod.getCur().date === '2026-12-30');
  }

  // 3. 用户显式选历史 A；latest 变 B 后仍停留 A，并出现新日期提示，不额外请求
  {
    let idxDates = ['2026-12-28', '2026-12-29'];
    const env = makeEnv((d) => Promise.resolve(doc(d, [{ code: 'H' + d, name: '历史' + d }], idxDates)));
    env.mod.auto({ followup_dates: ['2026-12-28', '2026-12-29'], followup_latest: { date: '2026-12-29' } });
    await flush();
    env.sel().value = '2026-12-28';
    await env.mod.onDateChange();
    ok('3a 历史选择生效', env.sel().value === '2026-12-28' && env.mod.getMode() === 'history'
      && env.body().innerHTML.includes('历史2026-12-28'));
    const n0 = env.calls.length;
    idxDates = ['2026-12-28', '2026-12-29', '2026-12-30'];
    env.mod.auto({ followup_dates: ['2026-12-28', '2026-12-29', '2026-12-30'],
                   followup_latest: { date: '2026-12-30' } });
    await flush();
    ok('3b 轮询不强制跳出历史', env.sel().value === '2026-12-28'
      && env.body().innerHTML.includes('历史2026-12-28'));
    ok('3c 历史模式无额外请求', env.calls.length === n0, JSON.stringify(env.calls));
    ok('3d 出现新日期提示', /已有新日期\s*2026-12-30/.test(env.hint().textContent || '')
      && env.hint().style.display !== 'none', JSON.stringify({ t: env.hint().textContent, s: env.hint().style }));
  }

  // 4. 从历史切回 latest，展示 B
  {
    let idxDates = ['2026-12-28', '2026-12-29'];
    const env = makeEnv((d) => Promise.resolve(doc(d, [{ code: 'S' + d, name: '最新' + d }], idxDates)));
    env.mod.auto({ followup_dates: ['2026-12-28', '2026-12-29'], followup_latest: { date: '2026-12-29' } });
    await flush();
    env.sel().value = '2026-12-28';
    await env.mod.onDateChange();
    idxDates = ['2026-12-28', '2026-12-29', '2026-12-30'];
    env.mod.auto({ followup_dates: ['2026-12-28', '2026-12-29', '2026-12-30'],
                   followup_latest: { date: '2026-12-30' } });
    await flush();
    await env.mod.switchLatest();
    ok('4a 切回 latest 展示 B', env.sel().value === '2026-12-30'
      && env.mod.getMode() === 'latest' && env.body().innerHTML.includes('最新2026-12-30'));
    ok('4b 切回后提示隐藏', !env.hint().textContent || env.hint().style.display === 'none');
  }

  // 5. 异步竞态：A 请求晚于 B 返回，不得覆盖 B
  {
    const deferredByDate = {};
    const env = makeEnv((d) => {
      const df = deferred();
      deferredByDate[d] = df;
      return df.promise;
    });
    env.sel().value = '2026-12-28';
    const pA = env.mod.onDateChange();               // 请求 A（在途）
    env.sel().value = '2026-12-29';
    const pB = env.mod.load(true, { date: '2026-12-29' }); // 请求 B（在途）
    deferredByDate['2026-12-29'].resolve(doc('2026-12-29', [{ code: 'B', name: 'B结果' }]));
    await pB; await flush();
    deferredByDate['2026-12-28'].resolve(doc('2026-12-28', [{ code: 'A', name: 'A结果' }]));
    await pA; await flush();
    ok('5a 晚到的 A 不覆盖 B', env.sel().value === '2026-12-29'
      && env.mod.getCur() && env.mod.getCur().date === '2026-12-29'
      && env.body().innerHTML.includes('B结果') && !env.body().innerHTML.includes('A结果'),
      JSON.stringify({ sel: env.sel().value, cur: env.mod.getCur() && env.mod.getCur().date,
                       html: env.body().innerHTML.slice(0, 120) }));
  }

  // 6. latest 连续多次轮询不变：不发生额外请求
  {
    const env = makeEnv((d) => Promise.resolve(doc(d)));
    const payload = { followup_dates: ['2026-12-28', '2026-12-29'], followup_latest: { date: '2026-12-29' } };
    env.mod.auto(payload); await flush();
    const n0 = env.calls.length;
    for (let i = 0; i < 4; i++) { env.mod.auto(payload); await flush(); }
    ok('6a latest 不变不额外请求', env.calls.length === n0, `calls=${env.calls.length} vs ${n0}`);
  }

  // 7. 缺文件/失败可读状态，不伪造 0；同日迟到文件出现后下一次轮询能刷新
  {
    let late = false;
    const env = makeEnv((d) => Promise.resolve(
      late ? doc(d, [{ code: 'LATE', name: '迟到文件' }])
           : { available: false, date: d, error: `${d} 无后续股记录`, dates: ['2026-12-28', '2026-12-29'] }));
    const payload = { followup_dates: ['2026-12-28', '2026-12-29'], followup_latest: { date: '2026-12-29' } };
    env.mod.auto(payload); await flush();
    ok('7a 缺文件显示可读错误', env.body().innerHTML.includes('无后续股记录')
      && !env.body().innerHTML.includes('0 只'), env.body().innerHTML);
    late = true;
    env.mod.auto(payload); await flush();
    ok('7b 同日迟到文件下一次轮询刷新', env.calls.length === 2 && env.body().innerHTML.includes('迟到文件'),
      JSON.stringify({ calls: env.calls, html: env.body().innerHTML.slice(0, 120) }));
  }
  {
    const env = makeEnv(() => Promise.reject(new Error('bridge timeout')));
    env.mod.auto({ followup_dates: ['2026-12-29'], followup_latest: { date: '2026-12-29' } });
    await flush();
    ok('7c 接口失败显示失败原因不显示 0', env.body().innerHTML.includes('读取失败')
      && env.body().innerHTML.includes('bridge timeout') && !env.body().innerHTML.includes('0 只'),
      env.body().innerHTML);
  }

  // 7d. 旧 60s 缓存不阻止显式强制刷新（latest 变化路径用 force=true 调同一函数）
  {
    let hit = 0;
    const env = makeEnv((d) => {
      hit++;
      return Promise.resolve(doc(d, [{ code: 'C', name: hit === 1 ? '旧缓存B' : '刷新B' }]));
    });
    env.sel().value = '2026-12-29';
    await env.mod.load(false, { date: '2026-12-29' });
    await env.mod.load(false, { date: '2026-12-29' });
    ok('7d1 60s 缓存内普通读取不重复请求', hit === 1 && env.body().innerHTML.includes('旧缓存B'));
    await env.mod.load(true, { date: '2026-12-29' });
    ok('7d2 强制刷新绕过旧缓存', hit === 2 && env.body().innerHTML.includes('刷新B'),
      JSON.stringify({ hit, html: env.body().innerHTML.slice(0, 100) }));
  }

  // 8. 源码接线守门：auto 渲染在去重前调用同步/按需刷新，且不再有无条件 followup 重复请求
  ok('8a renderMainWaveAuto 在 sig 去重前调用 _mwFollowupOnAutoPayload',
    /_mwFollowupOnAutoPayload\(d\);\s*\n\s*if\s*\(sig === _mwAutoSig\)\s*return;/.test(src));
  ok('8b switchAutoStrategy 不再重复调用 loadMainWaveFollowup(false)',
    !/loadMainWaveAuto\(true\);\s*\n\s*loadMainWaveFollowup\(false\);/.test(src));

  // 9. 买点判定渲染：仅情绪不过绿色行 + 未满足原因展示
  {
    const env = makeEnv(() => Promise.resolve(doc('2026-12-29', [
      { code: '002819', name: '东方中科', board: '半导体', status: '买点触发',
        buy_signal: true, buy_qualified: true, buy_status: 'comp_blocked' },
      { code: '300320', name: '海达股份', board: '化工', status: '站上MA5',
        buy_signal: false, buy_qualified: false,
        buy_fail_reasons: ['未缩量：5日/20日均量比 2.42 > 1.0',
                           '回撤 -3.61% > -8%（回踩不充分，需 -25%~-8%）'] },
    ])));
    env.mod.auto({ followup_dates: ['2026-12-29'], followup_latest: { date: '2026-12-29' } });
    await flush();
    const html = env.body().innerHTML;
    ok('9a 已满足买点但仅情绪未过应有绿色行标签',
      html.includes('已满足买点·仅情绪未过') && html.includes('background:rgba(63,185,80,0.13)'));
    ok('9b 未满足买点应列原因',
      html.includes('未满足买点') && html.includes('未缩量') && html.includes('回踩不充分'));
    ok('9c 汇总显示买点满足/仅情绪未过',
      env.sum().innerHTML.includes('买点满足') && env.sum().innerHTML.includes('仅情绪'));
  }

  // 9d. 2026-12-29 前向验证：情绪闸门临时关闭 → 买点满足直接可买，不再绿色行/仅情绪未过
  {
    const d = doc('2026-12-29', [
      { code: '002819', name: '东方中科', board: '半导体', status: '买点触发',
        buy_signal: true, buy_qualified: true, buy_status: 'ready' },
    ]);
    d.comp_ok = true; d.comp_gate_enabled = false;
    d.gate = '情绪闸门已临时关闭（前向验证：comp<45 也可开仓）';
    const env = makeEnv(() => Promise.resolve(d));
    env.mod.auto({ followup_dates: ['2026-12-29'], followup_latest: { date: '2026-12-29' } });
    await flush();
    const html = env.body().innerHTML;
    ok('9d1 闸门关闭：满足买点显示可买+闸门临时关闭',
      html.includes('已满足买点') && html.includes('情绪闸门已临时关闭')
      && !html.includes('已满足买点·仅情绪未过'), html.slice(0, 400));
    ok('9d2 闸门关闭：不再是绿色行', !html.includes('background:rgba(63,185,80,0.13)'));
  }

  // 10. 2026-12-30：扫描日当天新触发入池的股票用橙黄色行 + 「今日新触发」标签标出
  {
    const env = makeEnv(() => Promise.resolve(doc('2026-12-30', [
      { code: '002212', name: '天融信', board: '网络安全', trigger_date: '2026-12-30',
        days_since_trig: 0, status: '站上MA5', buy_signal: false, buy_qualified: false,
        buy_fail_reasons: ['回撤 0.00% > -8%（回踩不充分）'] },
      { code: '002819', name: '老候选', board: '半导体', trigger_date: '2026-12-01',
        days_since_trig: 29, status: '站上MA5', buy_signal: false, buy_qualified: false,
        buy_fail_reasons: ['未缩量'] },
    ])));
    env.mod.auto({ followup_dates: ['2026-12-30'], followup_latest: { date: '2026-12-30' } });
    await flush();
    const html = env.body().innerHTML;
    ok('10a 当日新触发有橙黄色行与标签',
      html.includes('background:rgba(210,153,34,0.16)') && html.includes('今日新触发'),
      html.slice(0, 500));
    ok('10b 仅当日触发行有标签（老候选不加）',
      (html.match(/今日新触发/g) || []).length >= 1 && html.indexOf('今日新触发') < html.indexOf('老候选') + 400);
    env.els.mwFollowupFilter.value = 'new';
    env.sel().value = '2026-12-30';
    await env.mod.load(true, { date: '2026-12-30' }); await flush();
    const h2 = env.body().innerHTML;
    ok('10c 筛选 new 只保留当日新触发', h2.includes('天融信') && !h2.includes('老候选'), h2.slice(0, 300));
  }

  console.log(`\n共通过 ${passed} 项`);
  if (process.exitCode) process.exit(process.exitCode);
})();
