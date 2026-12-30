// 板块轮动「历史复盘（按日期）」+ 候选「是否被选中」标注 Node DOM 桩测试（2026-12-29）。
// 用法：node tests/phase3/test_sector_rotation_history_ui.js  退出码 0=全过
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
  'esc', '_srotNum', '_srotMoney', '_srotBoardsTableHtml', '_srotSelectBadge', '_srotSlotCell', '_srotRefHtml',
  '_srotSyncHistoryDates', '_srotHistoryOnAutoPayload', 'onSectorRotationHistoryLoadClick',
  'loadSectorRotationHistory', 'renderSectorRotationHistory',
];
const funcs = NEEDED.map(extract).join('\n\n');
const STATE = `
let _srotHistoryCur = null;
const _srotHistoryCache = {};
let _srotHistoryMode = "latest";
let _srotHistoryLatest = null;
let _srotHistoryReqSeq = 0;
let _srotHistoryAutoKey = "";
const SECTOR_ROTATION_HISTORY_CACHE_MS = 60000;
`;

function makeEnv(handler) {
  const els = {};
  const mkEl = () => ({ value: '', dataset: {}, innerHTML: '', textContent: '',
                        style: {}, onclick: null });
  const document = { getElementById: (id) => (els[id] || (els[id] = mkEl())) };
  const calls = [];
  let curHandler = handler;
  const apiCall = async (endpoint, date) => {
    calls.push({ endpoint, date });
    return curHandler(date);
  };
  const body = STATE + '\n' + funcs + `
    function __reset() {
      _srotHistoryCur = null;
      Object.keys(_srotHistoryCache).forEach(k => delete _srotHistoryCache[k]);
      _srotHistoryMode = "latest";
      _srotHistoryLatest = null;
      _srotHistoryReqSeq = 0;
      _srotHistoryAutoKey = "";
    }
    return {
      auto: _srotHistoryOnAutoPayload,
      onClick: onSectorRotationHistoryLoadClick,
      load: loadSectorRotationHistory,
      refHtml: _srotRefHtml,
      boardsHtml: _srotBoardsTableHtml,
      reset: __reset,
      getCur: () => _srotHistoryCur,
      getMode: () => _srotHistoryMode,
    };`;
  const mod = new Function('document', 'apiCall', body)(document, apiCall);
  return {
    mod, els, calls,
    sel: () => document.getElementById('srotHistoryDate'),
    body: () => document.getElementById('srotHistoryBody'),
    setHandler: (h) => { curHandler = h; },
  };
}

const tick = () => new Promise(r => setTimeout(r, 0));

function dayPayload(date, extra) {
  return Object.assign({
    schema: 'sector-rotation-history.v1', available: true, date: date,
    dates: ['2026-12-27', '2026-12-28'],
    scan: {
      as_of: date, generated_at: date + ' 15:15:10', weak_paused: true,
      top_boards: [{ board: '光通信', rank: 1, s_breakout2: 0.8757, n: 73,
                     b_ret1: 2.52, b_pct5: 61.64, b_pct20: 9.59, b_ret20: -11.55,
                     b_reclaim_frac: 52.05 }],
      signals: [], offensive_signals: [], launch_signals: [
        { code: '600019', name: '进攻参考', board: '军工', board_rank: 1,
          ret1: 6.0, selected: false, blocked_by_sentiment: false,
          select_status: 'not_qualified', fail_reasons: ['精选: 个股当日涨幅 6.00% < 8%'],
          slot_selected: false, slot_no: null, slot_plan_scope: 'actual',
          slot_reason: '未进入槽位分配（未入选待买队列）' },
      ],
      sentiment_blocked_signals: [
        { code: '301165', name: '锐捷网络', board: '光通信', board_rank: 1,
          ret1: 12.34, selected: false, blocked_by_sentiment: true,
          select_status: 'blocked_by_sentiment',
          sentiment_reason: '综合情绪条件未过：comp=26.5 < 40（弱势区暂停新开仓）',
          strict_fail_reasons: ['精选: 板块内60日涨幅分位 0.37 < 0.4（平稳区放宽到 0.2）'],
          slot_selected: true, slot_no: 1, slot_plan_scope: 'hypothetical_comp_ok',
          slot_reason: '占槽 #1（按候选优先级顺序分配：板块名次→核心口径优先→当日涨幅→代码）' },
      ],
      diagnostics: { n_features: 4975, n_reclaim: 124, n_launch: 94, n_trigger: 8,
                     n_strong: 0, n_final: 1, weak_paused: true },
      sentiment: { comp: 26.5, zone: 'weak' },
    },
    pending: {
      generated_on: date, consumed_on: null,
      buy: [{ code: '601665', name: '齐鲁银行', board: '金融', strategy: 'defense_weak',
              board_rank: 1, board_score: null, ret1: 1.14, close: 7.08,
              selected: true, slot_selected: true, slot_no: 1, slot_plan_scope: 'actual',
              slot_reason: '占槽 #1（按候选优先级顺序分配）' }],
      sell: [],
      slot_plan: { available: true, total_capital: 500000, available_cash: 500000,
                   held_after_sell: [], slots_max: 5, slot_pct: 20,
                   price_basis: 'T日收盘价×1.02 代理次日限价', orders: [], audit: {} },
    },
  }, extra || {});
}

async function main() {
  // 1) 候选「是否被选中」标注：仅综合情绪不过 / 未达标 / 已选中 三种状态
  {
    const env = makeEnv(() => dayPayload('2026-12-28'));
    const ref = env.mod.refHtml(dayPayload('2026-12-28').scan);
    assert.ok(ref.tableHtml.includes('未选中·仅综合情绪不过'), '应标注仅综合情绪不过');
    assert.ok(ref.tableHtml.includes('综合情绪条件未过：comp=26.5'), '应展示情绪拦下原因');
    assert.ok(ref.tableHtml.includes('精选: 个股当日涨幅 6.00% &lt; 8%'), '未达标应展示 fail_reasons');
    assert.strictEqual(ref.nBlocked, 1);
    assert.strictEqual(ref.nSelected, 0);
    assert.strictEqual(ref.nLaunch, 1);
    assert.ok(ref.meta.includes('未选中·仅综合情绪条件未过'));
    assert.ok(ref.meta.includes('绿色行'), 'meta 应有绿色行图例');
    assert.ok(ref.meta.includes('占槽 #n'), 'meta 应说明占槽标签');
    // 仅情绪不过的候选：绿色行标注（不单独列块），且带"若情绪通过·占槽 #1"特殊标签
    assert.ok(ref.tableHtml.includes('background:rgba(63,185,80,0.13)'), '情绪不过行应为绿色行');
    assert.ok(ref.tableHtml.includes('若情绪通过·占槽 #1'), '应标注假设情绪通过时的占槽标签');
    assert.ok(ref.tableHtml.includes('未占槽') && ref.tableHtml.includes('未进入槽位分配'),
              '未入槽候选应带原因');
    assert.ok(ref.tableHtml.includes('严格 R2 口径未过项'), '应展示严格口径未过项便于理解');
    assert.ok(ref.tableHtml.includes('板块内60日涨幅分位 0.37'), '应包含具体 strict fail 原因');
    // 已选中（待买）候选并入同一张表：extraSelected 传入 pending.buy
    const refBuy = env.mod.refHtml(dayPayload('2026-12-28').scan, dayPayload('2026-12-28').pending.buy);
    assert.ok(refBuy.tableHtml.includes('已选中'), '待买候选应并入同一候选表并显示已选中');
    assert.ok(refBuy.tableHtml.includes('防御小预算·占槽 #1'), '待买候选应显示槽位标签');
    assert.ok(refBuy.tableHtml.includes('策略 defense_weak'), '已选中行应注明策略');
    assert.ok(refBuy.meta.includes('绿色行'), 'meta 应有绿行图例');
    // 2026-12-30：候选行双击打开 K 线（与其它表一致）
    assert.ok(refBuy.tableHtml.includes(`ondblclick="openStockChart('601665'`), '已选中候选行应支持双击看K线');
    assert.ok(ref.tableHtml.includes(`ondblclick="openStockChart('301165'`), '参考候选行应支持双击看K线');
    assert.ok(ref.tableHtml.includes(`ondblclick="openStockChart('600019'`), 'launch 候选行应支持双击看K线');
    // 旧版 scan（无情绪闸门字段）给出明确提示
    const refLegacy = env.mod.refHtml({
      sentiment: { comp: 26.5, zone: 'weak' }, weak_paused: true,
      sentiment_blocked_present: false, offensive_present: true, launch_present: true,
      offensive_signals: [], sentiment_blocked_signals: [],
      launch_signals: [{ code: '688618', name: '三旺通信', fail_reasons: ['精选: x'] }],
    }, []);
    assert.ok(refLegacy.meta.includes('旧版字段'), '旧版 scan 应提示重启后才有情绪/槽位标注');
    // 同一板块多行：板块单元格 rowspan 合并，只显示一次；占槽 #n 不在说明文字里重复
    const dupScan = {
      sentiment: { comp: 25 }, weak_paused: true,
      offensive_signals: [], launch_signals: [],
      sentiment_blocked_signals: [
        { code: '301165', name: '锐捷网络', board: '光通信', selected: false,
          blocked_by_sentiment: true, slot_selected: true, slot_no: 1,
          slot_plan_scope: 'hypothetical_comp_ok',
          slot_reason: '占槽 #1（按候选优先级顺序分配：板块名次→核心口径优先→当日涨幅→代码；每槽预算 100000，限价 76.633，1300 股）' },
        { code: '688618', name: '三旺通信', board: '光通信', selected: false,
          blocked_by_sentiment: true, slot_selected: true, slot_no: 2,
          slot_plan_scope: 'hypothetical_comp_ok',
          slot_reason: '每槽预算 100000，限价 21.410，4600 股' },
      ],
    };
    const refDup = env.mod.refHtml(dupScan, []);
    assert.strictEqual((refDup.tableHtml.match(/>光通信</g) || []).length, 1,
                       '同一板块相邻行应合并 rowspan，只出现一次板块名');
    assert.ok(refDup.tableHtml.includes('rowspan="2"'), '应为两行设置 rowspan=2');
    assert.ok(!refDup.tableHtml.includes('占槽 #1（'), '占槽 #n 不应在说明中重复');
    assert.ok(refDup.tableHtml.includes('每槽预算 100000'), '说明应保留预算/限价/股数');
    // 已选中："待买表" 正式 signals 也带 selected 标记时显示 已选中
    const ref2 = env.mod.refHtml({
      sentiment: { comp: 55 }, weak_paused: false,
      offensive_signals: [{ code: '600001', name: 'X', board: 'A', selected: true,
                            blocked_by_sentiment: false, select_status: 'selected' }],
      launch_signals: [], sentiment_blocked_signals: [],
    });
    assert.ok(ref2.tableHtml.includes('已选中'));
    assert.strictEqual(ref2.nSelected, 1);
  }

  // 2) 自动载荷同步日期 + 自动加载最新一天；重复轮询不重复请求
  {
    let env;
    env = makeEnv((date) => dayPayload(date));
    env.mod.auto({ history_dates: ['2026-12-27', '2026-12-28'] });
    await tick();
    assert.strictEqual(env.sel().value, '2026-12-28');
    assert.strictEqual(env.calls.length, 1);
    assert.strictEqual(env.calls[0].endpoint, 'load_sector_rotation_history');
    assert.strictEqual(env.calls[0].date, '2026-12-28');
    assert.ok(env.els['srotHistoryBody'].innerHTML.includes('当日 Top5 板块'));
    assert.ok(env.els['srotHistoryBody'].innerHTML.includes('候选与是否被选中（待买 / 待卖队列）'));
    assert.ok(env.els['srotHistoryBody'].innerHTML.includes('齐鲁银行'));
    assert.ok(env.els['srotHistoryBody'].innerHTML.includes('未选中·仅综合情绪不过'));
    assert.ok(env.els['srotHistoryBody'].innerHTML.includes('防御小预算·占槽 #1'),
              '待买应并入同一候选表并显示槽位标签');
    assert.ok(env.els['srotHistoryBody'].innerHTML.includes('槽位预测：总资金'), '应展示槽位预测摘要');
    // 同样载荷再轮询：不重新请求
    env.mod.auto({ history_dates: ['2026-12-27', '2026-12-28'] });
    await tick();
    assert.strictEqual(env.calls.length, 1);

    // 3) 用户切到历史日期：保持历史选择不跳回最新；轮询不重复请求
    env.sel().value = '2026-12-27';
    await env.mod.onClick();
    assert.strictEqual(env.calls.length, 2);
    assert.strictEqual(env.calls[1].date, '2026-12-27');
    assert.strictEqual(env.sel().value, '2026-12-27');
    env.mod.auto({ history_dates: ['2026-12-27', '2026-12-28'] });
    await tick();
    assert.strictEqual(env.calls.length, 2, '历史查看模式轮询不得重复请求');
    assert.strictEqual(env.sel().value, '2026-12-27', '历史查看模式不得跳回最新');

    // 4) 新交易日出现：历史模式保持所选日期；切回最新后才加载新日期
    env.mod.auto({ history_dates: ['2026-12-27', '2026-12-28', '2026-12-29'] });
    await tick();
    assert.strictEqual(env.sel().value, '2026-12-27');
    assert.strictEqual(env.calls.length, 2, '历史模式不因新日期自动切走');
    env.sel().value = '2026-12-29';
    await env.mod.onClick();
    assert.strictEqual(env.calls.length, 3);
    assert.strictEqual(env.calls[2].date, '2026-12-29');
    assert.strictEqual(env.mod.getMode(), 'latest');
  }

  // 5) 前端 60s 缓存：同日期再点读取走缓存不请求
  {
    const env = makeEnv((date) => dayPayload(date));
    await env.mod.load(true, '2026-12-28');
    assert.strictEqual(env.calls.length, 1);
    await env.mod.load(false, '2026-12-28');
    assert.strictEqual(env.calls.length, 1);
    await env.mod.load(true, '2026-12-28');
    assert.strictEqual(env.calls.length, 2);
  }

  // 6) 2026-12-30 任务书 C：防御候选全集（新旧字段/真实空数组/完整 6 条 + 槽满区分）
  {
    const env = makeEnv(() => dayPayload('2026-12-28'));
    const scanLegacy = dayPayload('2026-12-28').scan;
    delete scanLegacy.weak_defense_candidate_list;
    delete scanLegacy.weak_defense_candidate_list_present;
    const refLegacy = env.mod.refHtml(scanLegacy);
    assert.ok(refLegacy.tableHtml.includes('旧版缺字段'), 'legacy 缺字段应显示旧版缺字段/未知');
    const scanEmpty = Object.assign({}, dayPayload('2026-12-28').scan, {
      weak_defense_candidate_list: [], weak_defense_candidate_list_present: true,
    });
    const refEmpty = env.mod.refHtml(scanEmpty);
    assert.ok(refEmpty.tableHtml.includes('真实为空'), '存在空数组时显示真实 0');
    const cands = ['600941', '601398', '601939', '601088', '601988', '600900'].map((c, i) => ({
      code: c, name: '防御' + (i + 1), board: '金融', close: 10.0, ret1: 5 - i * 0.1,
      vol20: 10 + i, rank: i + 1, selected: i === 0,
      not_selected_reason: i === 0 ? null : '未进 Top1（防御候选排序第 ' + (i + 1) + '；低波优先）',
      slot_status: i === 0 ? 'slots_full' : 'not_in_top_max_positions',
      executable: false, slot_reason: i === 0 ? '槽位已满（1/1 个槽已被现有持仓占用）' : '',
    }));
    const scanFull = Object.assign({}, dayPayload('2026-12-28').scan, {
      weak_defense_candidate_list: cands, weak_defense_candidate_list_present: true,
      slot_plan: { available: true, orders: [], audit: { '600941': { selected: false, status: 'slots_full' } } },
    });
    const refFull = env.mod.refHtml(scanFull);
    assert.ok(refFull.tableHtml.includes('防御候选全集 <b>6</b> 条'), '完整 6 条防御候选应展示');
    for (const c of ['600941', '601398', '601939', '601088', '601988', '600900']) {
      assert.ok(refFull.tableHtml.includes(c), '防御候选全集应含 ' + c);
    }
    assert.ok(refFull.tableHtml.includes('Top1 正式信号') && refFull.tableHtml.includes('槽满'),
              'Top1 但槽满应与未进 Top1 区分展示');
    assert.ok(refFull.tableHtml.includes('未进 Top1'), '未进 Top1 原因应展示');

    // 7) 2026-12-30 任务书 B2：信号已选中但槽满 → 不得写成可执行买单
    const scanSel = Object.assign({}, dayPayload('2026-12-28').scan, {
      signals: [{ code: '600941', name: '中国移动', board: '金融', selected: true,
                  slot_selected: false, slot_plan_scope: 'actual',
                  slot_reason: '槽位已满（1/1 个槽已被现有持仓占用）',
                  strategy: 'defense_weak', board_rank: 1, ret1: 1.0, close: 10.0,
                  slot_plan_audit: {} }],
      offensive_signals: [], launch_signals: [], sentiment_blocked_signals: [],
      slot_plan: { available: true, orders: [], audit: {} },
      weak_defense_candidate_list: [], weak_defense_candidate_list_present: true,
    });
    const refSel = env.mod.refHtml(scanSel, scanSel.signals);
    assert.ok(refSel.tableHtml.includes('信号已选中·预计不执行'), '槽满时不能显示进入待买队列');
    assert.ok(refSel.tableHtml.includes('未占槽/预计不执行'), '应说明槽位未占/预计不执行');
    assert.ok(refSel.meta.includes('预计可执行 <b>0</b>'), 'meta 应显示预计可执行 0');
    assert.ok(!refSel.tableHtml.includes('进入待买队列'), '不得误写为进入待买队列');
  }

  console.log('OK sector rotation history UI tests passed');
}

main().catch((e) => { console.error(e); process.exit(1); });
