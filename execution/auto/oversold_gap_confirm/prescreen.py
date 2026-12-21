# -*- coding: utf-8 -*-
"""超跌跳空确认 · 预筛（两层漏斗）——包内模块 `prescreen`（2026-10-10 施工，原名 weak_strong_poll）。

**关键优化（owner 2026-10-10 强调「轮询速度是硬约束」）**：绝不逐股轮询。两层漏斗把
10:00 要看的股票从全池 ~5000 砍到几十只：

  盘前 09:25~09:55（每天一次，全池一次批量拉日线）
    「前一日大涨(≥9.5%)家数」top-N 板块（exp15 定稿的涨停数替身，**不用**
    daily_summary.json 的排名）→ 只留板块内**超跌候选**（昨收 < MA20）
    → 得 {code: prev_close/ma20/board/name}。
  10:00（一次性，单次批量调用）
    超跌候选一次批量拉 `1800s`（GM `history` list form，~1 次调用覆盖全部候选）
    → 10:00 棒 {code: low/close/amount/volume} → 交同包的 `decision.evaluate`。

**宇宙 = 全市场（2026-10-14 owner 决策，原「猎手板块范围内」扩展）**：
候选宇宙从「猎手表（watchlist_concept.json）里有概念主板块的 ~1550 只」扩到
**全 A 股**（`t_io/rotation/industry_map.csv` 申万口径 ~5000 只，剔 ST/退市/北交所/B股）。
板块强度排名保留、但按全市场口径现算；板块标签 = 猎手表概念主板块**优先**
（猎手池口径不变式），无概念分类的票回退申万一级行业（见 `universe_board_map`）。

⚠️ **标定失效警告**：exp24 的 86% 触发率、exp9 的 Sharpe 顶点（osc_top_n=4）、
exp15 的板块排名口径，**全部基于猎手池宇宙标定**。宇宙扩展到全市场后，
候选池成分/板块热度分布/信号密度都会变，**原标定结论需在全市场宇宙下重新验证**
（尤其 osc_top_n 与 osc_board_top_n 的最优点可能漂移）。

**纯逻辑 + 注入数据源**：不 import gm.api（分钟取数由 gm_main 注入 `fetch_fn`），
日线走 facade（与 hunter_ma5_alert 同款），故可离线单测。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
try:
    from core.diag_metrics import swallow as _swallow
except ImportError:  # 路径未就绪的极端环境：计数降级为空操作，绝不崩主链（P1-6）
    def _swallow(*_a, **_k):
        return None

# 仓库根：本文件在 execution/auto/oversold_gap_confirm/ ⇒ 上溯 3 层
_ROOT = os.environ.get("SUPERTRADER_ROOT") or os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_WL_FP = os.path.join(_ROOT, "stock_hunter", "watchlist_concept.json")
# 全市场申万一级行业映射（代码/名称/行业名称，~5.6k 行；scripts/p2_aux/fetch_industry.py 产出）
_INDUSTRY_MAP_FP = os.environ.get("OSC_INDUSTRY_MAP_FP") or os.path.join(
    _ROOT, "t_io", "rotation", "industry_map.csv")

MERGES = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费",
          # 2026-10-24 分类改名/合并的兼容别名
          "锂电池": "电池", "算力金属": "有色金属"}
_BATCH = 800          # daily_many 分片（P1-11，2026-10-26：200→800。契约依据：
                      # facade.daily_many 内部上限 _BATCH_MAX=900 只/批——GM history 总行数
                      # ~200k 闸按 days=250 标定；本处 days=40 ⇒ 800×40=32k 行远未到顶。
                      # 全市场 ~5000 只的盘前预筛从 ~25 次批量调用降到 ~7 次）
_DAYS = 40            # 日线根数（MA20 预热 + 裕度）

# ── 昨收新鲜度校验（2026-12-15，owner 当日拍板）────────────────────────────────────────
# 背景：12-02 起掘金批量日线里有部分票的最后一根停在 1~5 个交易日之前（12-11 占 23%、
# 12-14 占 58%）。原实现直接把「最后一根」当昨收 ⇒ 陈旧票的 gap 虚高、在 gap 降序里排在
# 最前，且 10:00 的「缺口守住 / 站上昨收」自动成立 ⇒ 实质绕过 W1「昨收<MA20」。
# 规则：每只票最后一根**完整**日线的日期必须等于「上一交易日」，否则剔除——既不计入
# 板块大涨家数，也不进超跌候选。
# 「上一交易日」= max(交易日历里今日之前的最后一天, 全池最新一根完整日线的日期)：
#   · 全池最新一根：只要有一只票新鲜，就以它为准（12-14 型的「部分陈旧」）；
#   · 交易日历：掘金整池都滞后时以日历为准 ⇒ 全部剔除 ⇒ fail-closed（当日不下单）。
# 日历取本地指数日线缓存（收盘研究链每日刷新）；读不到则只按「全池最新一根」判定。
# 日历最后一天之后的日期照常采信——日历自身陈旧时不能反过来把新鲜票误杀。
_CAL_FP = os.environ.get("OSC_CALENDAR_FP") or os.path.join(
    _ROOT, "t_io", "cache", "daily_kline", "index_sh000001.json")


def default_provider():
    """默认数据源 = `core/market_data/facade.py`（gm 主源、腾讯降级）。

    ⚠️ 2026-10-12 实测：GM 终端里 sys.path 只有 `execution/auto` 与 `_gm/`，
    `import core` 会 ModuleNotFoundError ⇒ 盘前预筛**天天 fail-closed、当日永不下单**。
    修法见宿主 `gm_main.py` 顶部：**把仓根 append 到 sys.path 末尾**（append 而非 insert，
    以保住 `_gm/` 对 `analysis`/`config` 的优先级）。此处仍保留注入参数 `provider=`，
    供干跑/单测替换数据源。
    """
    from core.market_data import facade           # noqa: PLC0415（宿主负责路径）
    return facade.get_provider()


def sym2board_map() -> dict:
    """6位代码 -> 主板块（第一个概念分类，含 merge；与 exp12 同口径，单一真源）。"""
    try:
        with open(_WL_FP, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        _swallow("exec.oversold_gap_confirm.prescreen.sym2board_map")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return {}
    m = {}
    for code, info in (data.items() if isinstance(data, dict) else []):
        if not isinstance(info, dict) or not str(code).isdigit():
            continue
        cats = []
        for i in range(1, 10):
            c = str(info.get(f"category{i}", "") or "").strip()
            if c:
                cats.append(MERGES.get(c, c))
        if not cats:
            c = str(info.get("category", "") or "").strip()
            cats = [MERGES.get(cc.strip(), cc.strip()) for cc in c.split("|") if cc.strip()]
        # 2026-10-25：与 gui._concept_board 同口径——「北交所/央企」是机构标签不是题材
        cats = [c for c in cats if c not in ("北交所", "央企")]
        m[str(code)] = cats[0] if cats else ""
    return m


_LU_THRESHOLD = 0.095   # 前一日涨幅 ≥9.5% 计涨停（对齐 exp12 lu_known 替身口径）


def full_market_meta() -> dict:
    """全 A 股元信息 → {code: {'name','sw'}}（申万一级行业，industry_map.csv 单一真源）。

    剔除规则（OSC 买侧边界，2026-10-14 定）：
      · **ST / 退市**：名称含 "ST" 或 "退" —— 涨跌幅 5% 且风险属性不符超跌跳空策略；
      · **北交所**：代码 4/8/920 开头 —— OSC 本来就不买北交所（30% 涨跌幅、流动性另算）；
      · **B 股**：200/900 开头 —— 外币计价，本账户通道买不了（industry_map 里混入 ~78 只）。
    文件缺失/读坏 ⇒ {}（调用方退化为猎手池旧行为，**不是** fail-closed 停一天）。
    """
    import csv
    out = {}
    try:
        with open(_INDUSTRY_MAP_FP, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                code = str(row.get("代码") or "").strip().zfill(6)
                name = str(row.get("名称") or "").strip()
                sw = str(row.get("行业名称") or "").strip()
                if not (code.isdigit() and len(code) == 6):
                    continue
                if code[:1] in "48" or code[:3] in ("920", "200", "900"):
                    continue                                  # 北交所 / B 股
                up = name.upper()
                if "ST" in up or "退" in name:
                    continue                                  # ST / 退市整理
                out[code] = {"name": name, "sw": sw}
    except Exception:
        _swallow("exec.oversold_gap_confirm.prescreen.full_market_meta")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return {}
    return out


def universe_board_map(full_market: bool = True) -> dict:
    """**全市场口径** code -> 板块标签（2026-10-14 宇宙扩展）。

    两层来源，**概念主板块优先**：
      1. 全 A 股（剔 ST/退市/北交所/B股）→ 申万一级行业（`full_market_meta`）；
      2. 猎手表概念主板块（`sym2board_map`，exp12 同口径）**覆盖**其上
         —— 猎手池内的票的板块标签与扩展前**逐码一致**（行为不变式）。

    ⚠️ **㉚ 修复（2026-11-13，11-11 *ST返利 600228 实买红线）**：猎手表覆盖
    **只改板块标签、不扩大合法宇宙**——猎手表里被 `full_market_meta` 剔除的票
    （ST/退市/北交所/B股）或 industry_map 中不存在的代码，一律 **fail-closed 不带入**。
    原实现把猎手表全量覆盖进宇宙（含 ST），测试还曾把「ST 重新进入」写成预期——
    该"口径不变式的代价"在 11-11 变成真实买入红线，已废止。
    industry_map 缺失/读坏（meta 为空）⇒ 退化为猎手池旧行为（文档化口径，非 fail-closed）。

    注意：这制造了两个标签命名空间（概念板块名 vs 申万行业名），同一只票只取其一；
    涨停家数按各自标签计数，top-N 排名在两个命名空间混排 —— 这是「猎手池口径不变 +
    全市场扩展」的保守折中，exp15 的板块排名口径结论需在全市场下重验证（见模块 docstring）。

    `full_market=False`（2026-10-14 新增，由参数 `osc_universe_full_market` 驱动）
    ⇒ **只返回猎手池那份映射**（扩展前的宇宙）。meta 可用时同样 fail-closed 剔除
    ST/退市等非法票；meta 缺失时退化为旧行为。两种口径守住同一 OSC 可交易宇宙边界。
    """
    _jy = sym2board_map()
    meta = full_market_meta()
    if full_market:
        m = {c: v["sw"] for c, v in meta.items() if v.get("sw")}
        for code, board in _jy.items():
            if not board:
                continue
            if meta and code not in meta:
                continue            # ㉚：覆盖只改标签，不扩大合法宇宙（fail-closed）
            m[code] = board         # 概念主板块优先（合法票的猎手池口径不变式）
    else:
        m = {}
        for c, b in _jy.items():
            if not b:
                continue
            if meta and c not in meta:
                continue            # ㉚：回退口径同样守 ST/退市边界
            m[c] = b
    # 猎手表可能重新带入北交所/B股；两种口径都守住同一 OSC 可交易宇宙边界。
    return {c: b for c, b in m.items()
            if not (c[:1] in "48" or c[:3] in ("920", "200", "900"))}


def _codes_with_board(board_map: dict) -> list:
    """有板块标签的 6 位码列表（供全池批量取日线）。"""
    return [c for c in board_map if board_map.get(c)]


def _calendar_trading_days():
    """交易日历：升序去重的 'YYYY-MM-DD' 列表。文件缺失/读坏 ⇒ []（调用方降级，不抛）。"""
    try:
        with open(_CAL_FP, "r", encoding="utf-8") as f:
            payload = json.load(f) or {}
        return sorted({str(r.get("date"))[:10] for r in (payload.get("rows") or [])
                       if isinstance(r, dict) and r.get("date")})
    except Exception:
        _swallow("exec.oversold_gap_confirm.prescreen._calendar_trading_days")
        return []


def resolve_expected_prev(date, last_dates, calendar=None):
    """定出「昨收必须是哪一天」。返回 (expected_prev, calendar_prev, freshest)，均可能为 None。

    `last_dates` 是各票最后一根完整日线的日期。日历覆盖范围内却不是交易日的日期
    （坏数据）不参与「全池最新一根」的判定。
    """
    today = str(date)[:10]
    cal = sorted(str(d)[:10] for d in (calendar or []) if d)
    cal_set, cal_last = set(cal), (cal[-1] if cal else None)
    credible = []
    for d in last_dates:
        if not d:
            continue
        d = str(d)[:10]
        if not d < today:
            continue                                   # 当日 forming bar / 未来日期不参与
        if cal_set and not (d > cal_last or d in cal_set):
            continue                                   # 日历说这天不交易 ⇒ 不采信
        credible.append(d)
    freshest = max(credible) if credible else None
    calendar_prev = next((d for d in reversed(cal) if d < today), None)
    expected = max((x for x in (calendar_prev, freshest) if x), default=None)
    return expected, calendar_prev, freshest


def premarket_candidates(top_n: int, date: str = None, provider=None,
                         full_market: bool = True, stats: dict = None,
                         progress=None) -> dict:
    """盘前超跌候选 → {code: {'prev_close','ma20','board','name'}}。

    `stats`（可选）= 调用方传入的 dict，本函数把昨收新鲜度的计数写进去供留痕：
    expected_prev_date / calendar_prev_date / freshest_bar_date / with_daily /
    fresh / stale_dropped / no_daily / calendar_source。不传则不留痕，行为不变。

    **板块口径（exp15 全池复验定稿，2026-10-10）**：取「前一日大涨(≥9.5%)家数」top-N 板块
    （对齐 exp12 `lu_known` 替身），**不用** `daily_summary.json` 的排名——exp15 里平均分与
    涨停数两种真实排名在 top-4 组合都塌成负 Sharpe，只有从日线 bar 现算的涨停家数替身通过。

    **宇宙（2026-10-14 owner 决策扩展为全市场）**：候选池 = 全 A 股（剔 ST/退市/北交所/B股），
    板块强度排名按**全市场口径**现算（`universe_board_map`：概念主板块优先、申万行业回退）。
    扩展前只有「猎手表里有概念主板块」的 ~1550 只参与；扩展后 ~5000 只参与。
    ⚠️ exp24 的 86% 触发率、exp9 的 Sharpe 顶点均基于**猎手池**标定，
    宇宙扩展后原标定结论需重验证（osc_top_n / osc_board_top_n 最优点可能漂移）。

    实现：全池一次批量拉日线(40 根)，同批算 ①板块涨停家数排名 ②超跌(昨收<MA20) 预筛，
    只留 top-N 板块内超跌票。取不到日线/板块无分类的票自动缺省跳过。
    2026-12-15 起，①之前先做昨收新鲜度校验（见 `_CAL_FP` 处说明）：最后一根完整日线
    不等于上一交易日的票一律剔除。
    """
    from collections import Counter

    def _progress(msg):
        if progress is None:
            return
        try:
            progress(str(msg))
        except Exception:
            _swallow("exec.oversold_gap_confirm.prescreen.progress")

    if provider is None:
        try:
            provider = default_provider()
        except Exception as _e:
            print(f"[OSC] ⛔ 数据源不可用（core.market_data.facade）⇒ 当日不下单: "
                  f"{type(_e).__name__}: {_e}")
            return {}
    meta = full_market_meta()
    board_map = universe_board_map(full_market=full_market)
    if not meta:
        print("[OSC] ⚠️ industry_map.csv 缺失/读坏 ⇒ 宇宙退化为猎手池（旧行为），"
              "全市场扩展未生效")
    codes = _codes_with_board(board_map)
    if not codes:
        return {}
    _t_prog = _dt.datetime.now()
    _n_batch = (len(codes) + _BATCH - 1) // _BATCH
    _progress("[OSC][进度] 预筛: 宇宙 %d 只，分 %d 批拉取日线（每批≤%d只 × %d根）..."
              % (len(codes), _n_batch, _BATCH, _DAYS))
    frames = {}
    for i in range(0, len(codes), _BATCH):
        batch = codes[i:i + _BATCH]
        try:
            frames.update(provider.daily_many(batch, days=_DAYS) or {})
        except Exception:
            _swallow("exec.oversold_gap_confirm.prescreen.premarket_candidates")  # 原静默吞点：计数化（P1-6 三批），行为等价
        _done_n = min(i + _BATCH, len(codes))
        _progress("[OSC][进度] 预筛: 日线 %d/%d（%d%%，已返回 %d 只，耗时 %.1fs）"
                  % (_done_n, len(codes), round(_done_n * 100.0 / max(1, len(codes))),
                     len(frames), (_dt.datetime.now() - _t_prog).total_seconds()))

    _today = str(date)[:10] if date else _dt.datetime.now().strftime("%Y-%m-%d")

    # ⓪ 昨收新鲜度（2026-12-15）：先取出每只票的 past 序列与其最后一根完整日线的日期
    raw = {}                       # code -> (past, 最后一根完整日线日期)
    for c in codes:
        fr = frames.get(c)
        if fr is None or getattr(fr, "empty", True):
            continue
        try:
            dates = fr["date"].astype(str)
            closes = fr["close"].astype(float)
            # 昨收口径：取 date < 今日（盘中 forming bar 不参与）的最后一根完整日线收盘
            _done = dates < _today
            past = closes[_done]
        except Exception:
            _swallow("exec.oversold_gap_confirm.prescreen.premarket_candidates")  # 原静默吞点：计数化（P1-6 三批），行为等价
            continue
        if len(past) < 2:
            continue
        raw[c] = (past, str(dates[_done].iloc[-1]))
    _progress("[OSC][进度] 预筛: 日线解析完成 %d 只有效，校验昨收新鲜度..." % len(raw))
    _cal = _calendar_trading_days()
    _expected, _cal_prev, _freshest = resolve_expected_prev(
        _today, [d for _, d in raw.values()], _cal)
    pasts = {}
    _stale_n = 0
    for c, (_past, _last_d) in raw.items():
        if _last_d != _expected:
            _stale_n += 1
            continue
        pasts[c] = _past
    if stats is not None and isinstance(stats, dict):
        stats.update({"expected_prev_date": _expected,
                      "calendar_prev_date": _cal_prev,
                      "freshest_bar_date": _freshest,
                      "with_daily": len(raw),
                      "fresh": len(raw) - _stale_n,
                      "stale_dropped": _stale_n,
                      "no_daily": len(codes) - len(raw),
                      "calendar_source": "index_sh000001" if _cal else "unavailable"})
    if not pasts:
        if raw and _cal_prev and _freshest and _freshest < _cal_prev:
            raise RuntimeError(
                f"OSC 盘前预筛选取数失败：掘金日线整池陈旧（全池最新一根 {_freshest}，"
                f"上一交易日 {_cal_prev}）⇒ fail-closed")
        raise RuntimeError(
            f"OSC 盘前预筛选取数失败：请求宇宙 {len(codes)} 只，但未获得任何有效日线/pasts")

    # ① 前一日大涨家数 → 板块排名（复用各票 past 收盘序列；只数昨收新鲜的票）
    lu = Counter()
    for c, past in pasts.items():
        if float(past.iloc[-1]) / float(past.iloc[-2]) - 1 >= _LU_THRESHOLD:
            lu[board_map[c]] += 1
    # top-N 排名（2026-10-16 tie-break 稳定化，owner 已拍板）：
    # `Counter.most_common` 并列时按**插入序**破 tie，而插入序受 industry_map.csv 行序、
    # 猎手表覆盖序、取数抖动（哪只票缺日线）影响 ⇒ 大涨家数稀疏日（并列家数仅个位数）
    # 干跑/实跑会破出不同的第 4/5 名板块，板块大小方差把名次噪声放大成候选量 ~2x 摆动
    # （doc/research/2026-10-16_全市场宇宙标定重验证_干跑357vs实跑176.md）。
    # 改为确定性二次排序键「家数降序 + 板块名升序」：同一输入任何环境下名次唯一确定、
    # 可复现；名次仍会随家数变化而变，但变得有依据（板块名为 Counter 键、天然唯一）。
    ranked = sorted(lu.items(), key=lambda kv: (-kv[1], kv[0]))
    hot = {b for b, n in ranked[:int(top_n)] if n > 0}
    _progress("[OSC][进度] 预筛: 大涨家数排名 → 热门板块 %s"
              % (" / ".join("%s(%d)" % (b, n) for b, n in ranked[:int(top_n)])
                 or "无"))
    if not hot:
        return {}

    # ② 只留 top-N 板块内「昨收 < MA20」的超跌票（超跌跳空确认 osc_W1（原 weak_W1） 预筛）
    out = {}
    for c in codes:
        if board_map.get(c) not in hot:
            continue
        past = pasts.get(c)
        if past is None or len(past) < 20:
            continue
        prev_close = float(past.iloc[-1])
        ma20 = float(past.tail(20).mean())
        if not (prev_close > 0 and prev_close < ma20):
            continue
        out[c] = {"prev_close": prev_close, "ma20": ma20,
                  "board": board_map[c], "name": (meta.get(c) or {}).get("name", "")}
    return out


def ten_am_bars(codes, now, fetch_fn) -> dict:
    """10:00 棒 → {code: {'low','close','amount','volume'}}。

    `fetch_fn(codes, now)` 由 gm_main 注入（GM `history` list form，frequency="1800s"，
    起止=今日，取 10:00 那一根）。本函数只做**防御式抽取**：缺关键价的票不入选。
    """
    out = {}
    try:
        raw = fetch_fn(list(codes), now)
    except Exception:
        _swallow("exec.oversold_gap_confirm.prescreen.ten_am_bars")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return {}
    for c in list(codes):
        try:
            b = raw.get(c)
            if not b:
                continue
            low = float(b.get("low") or 0)
            close = float(b.get("close") or 0)
            amount = float(b.get("amount") or 0)
            volume = float(b.get("volume") or 0)
            if not (low > 0 and close > 0):
                continue
            out[c] = {"low": low, "close": close, "amount": amount, "volume": volume}
        except Exception:
            _swallow("exec.oversold_gap_confirm.prescreen.ten_am_bars")  # 原静默吞点：计数化（P1-6 三批），行为等价
            continue
    return out


def split_into_prev_close_ma20(candidates: dict) -> tuple[dict, dict]:
    """把 premarket_candidates 的输出拆成 evaluate 要的 {code:prev_close}/{code:ma20}。"""
    pc, ma = {}, {}
    for c, v in (candidates or {}).items():
        pc[c] = v.get("prev_close")
        ma[c] = v.get("ma20")
    return pc, ma
