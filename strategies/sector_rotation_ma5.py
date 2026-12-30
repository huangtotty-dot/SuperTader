# -*- coding: utf-8 -*-
"""板块轮动 × 首次站上5日线 · 弱转强选股策略（2026-12-26 实现）。

口径来自 8.5 年扩展样本（2018-06~2026-12，申万一级）+ 3.3 年概念板块交叉验证：
  doc/research/2026-12-26_板块轮动策略_扩展样本与相对强势选股.md

策略流程（T 日收盘计算，T+1 开盘买；收盘跌破 MA5 → 次日开盘卖）：
  1. 板块打分（概念主板块 / 自定义板块映射均可）：
       s_breakout2 = 0.35*rank(b_ret1) + 0.25*(rank(b_pct5)-rank(b_pct20))
                   + 0.20*(1-rank(b_ret20)) + 0.20*rank(b_reclaim_frac)
     取 Top5（R2；成分数 >=20，剔除风格指数板块）。
  2. 触发（Top5 板块内，R2 放宽：2026-12-27 起 Top3→Top5；
     v1.6 综合情绪温度分区放宽：comp>=40 时 launch→线下>=2日&dd<=-10%、
     板块触发仍要求绝对 b_ret1>=2%（不追普跌日相对强）；
     平稳(40~60) 弱过滤→0.2/0.2，强势(>=60) 取消 60/20 日弱过滤；
     仅“放宽后才达标”的信号要求全市场当日均涨幅 mkt_ret1>0，
     槽位排序严格 R2 信号优先于放宽信号；弱势(<40)/无数据维持 R2 严格）：
       - 今日收盘 > MA5 且 昨日收盘 < 昨日 MA5（首次回站）
       - launch：截至昨日连续在 MA5 下方 >=5 日，且距60日最高收盘回撤 <= -15%
       - 当日涨幅 ret1 >= 5%，所属板块当日涨幅 b_ret1 >= 2%
  3. 精选（「相对强势」的正确买法 = 当日绝对强 + 历史相对弱 + 不当龙头）：
       - ret1 >= 8%
       - 板块内当日涨幅排名非第 1（rank_ret1 > 1）
       - 板块内 60 日涨幅排名后 60%（pct_ret60 >= 0.4，R2 放宽）
       - 板块内 20 日涨幅排名后 60%（pct_ret20 >= 0.4，R2 放宽）
       - 大成交额回避默认关闭（avoid_large_amount=False；需要时仍可开启，
         large_amount_pct=0.2 回避成交额前 20%）
     R2 依据：doc/research/2026-12-27_板块轮动策略_放宽条件研究.md
     （申万 8.5 年：信号日 83→193、5槽空仓率 81.7%→62.0%、单笔均值 +5.57%/9年全正）
  4. 离场：收盘跌破 MA5（等价于 价格 < 前 4 日收盘均值），次日开盘卖；
     盘中版本：价格跌破 前 4 日收盘均值 即触发（阈值 = 前 4 日收盘均值）。

注意：本模块只产出信号/离场判定（离线、只读、无网络、不下单）；不修改任何生产交易链。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import json
import math

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[1]
DAILY_DIR_DEFAULT = BASE / "t_io" / "cache" / "daily_kline"
WATCHLIST_DEFAULT = BASE / "stock_hunter" / "watchlist_concept.json"
COMPOSITE_TEMP_DEFAULT = BASE / "t_io" / "index_regime" / "composite_temp.json"
VERSION = "sector-rotation-ma5-v1.13"
ALLOWED_CODE_PREFIXES = ("00", "30", "60", "68")   # 仅 A 股（剔北交所/ B 股）
MIN_HISTORY_BARS = 250                             # 与扩展样本面板口径一致（剔除次新/历史不足）

# 与 gui._concept_board() / core.concept_tags 同口径（概念主板块）
MERGES = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费"}
NON_BOARD_LABELS = {"北交所", "央企"}
EXCLUDE_BOARDS = ("同花顺中特估100", "同花顺漂亮100")
# 2026-12-27 v1.10：弱勢区(comp<40)防御子策略股票池 = 避风港湾核心33
# 来源 t_io/validation/safe_harbor/safe_harbor_20261205.json（核心33：银行/能源公用/消费制造）
DEFENSE_CORE33 = (
    "601077", "601939", "601088", "601988", "601398", "600900", "600941",
    "600919", "601229", "002966", "600015", "601998", "601818", "600028",
    "600938", "601898", "601328", "600886", "600066", "601288", "601009",
    "601728", "002028", "000895", "601169", "600660", "000333", "601665",
    "600018", "601816", "600016", "002948", "002128",
)


@dataclass(frozen=True)
class StrategyConfig:
    board_min_members: int = 20
    exclude_boards: tuple[str, ...] = EXCLUDE_BOARDS
    top_n_boards: int = 5                # R2：Top3→Top5（2026-12-27 放宽）
    launch_below_days: int = 5
    launch_dd60_pct: float = -15.0
    trigger_ret1_pct: float = 5.0
    trigger_board_ret1_pct: float = 2.0
    strong_ret1_pct: float = 8.0
    require_non_leader: bool = True
    weak_ret60_pct: float = 0.4          # R2：60日弱 0.6→0.4
    weak_ret20_pct: float = 0.4          # R2：20日弱 0.5→0.4
    avoid_large_amount: bool = False     # R2：默认不再回避大成交额（可显式开启）
    large_amount_pct: float = 0.2        # 仅 avoid_large_amount=True 时生效：成交额前20%回避
    # 2026-12-27 综合情绪温度放宽（v1.5；comp 来自 t_io/index_regime/composite_temp.json）：
    #   comp<40 或缺失：维持 R2 严格；
    #   comp>=40（平稳/强势）：launch 放宽到 线下>=2日 & dd60<=-10%；
    #     平稳(40~60) 60/20 日弱过滤放宽到 0.2/0.2；
    #     强势(>=60) v1.12 恢复 R2 弱过滤 0.4/0.4（研究：strong_weak40；保留 launch 放宽）；
    #     板块触发仍保留绝对 b_ret1>=2%（研究：普跌日里相对强信号 relaxed-only 均值为负，不追）；
    #     仅放宽后才达标的信号（relaxed_only）要求全市场当日均涨幅 mkt_ret1>0；
    #     槽位排序：同板块排名内“核心”（仍满足 R2 弱转强 pct60/20>=0.4）优先于
    #     宽口径信号（避免弱信号挤占强信号槽位；也保留浅回踩但历史弱的强势票）；
    #     弱势区 comp<40 暂停新开仓；comp 缺失（2023-10 前）退回 R2 严格。
    sentiment_relax_enabled: bool = True
    sentiment_weak_no_entry: bool = True
    sentiment_stable_min: float = 40.0
    sentiment_strong_min: float = 60.0
    sentiment_relax_launch_below_days: int = 2
    sentiment_relax_launch_dd60_pct: float = -10.0
    sentiment_relax_weak_ret60_pct: float = 0.2
    sentiment_relax_weak_ret20_pct: float = 0.2
    sentiment_strong_weak_ret60_pct: float = 0.4
    sentiment_strong_weak_ret20_pct: float = 0.4
    sentiment_relax_rel_board: bool = False
    sentiment_relax_require_mkt_up: bool = True
    sentiment_relax_mkt_min: float = 0.0
    # 2026-12-27 v1.10：弱勢区(comp<40)防御子策略（用户拍板接入生产）
    #   · 买：避风港核心33中，T 日首次站上 MA5（close>MA5 且 前收<前MA5）→ T+1 开盘买，
    #     v1.11 起按 20 日已实现波动率 vol20 升序（低波优先；同波再按 ret1 降序）取候选；
    #     单独小预算 20% 总资金、最多并发 1 只；
    #   · 卖：仅当 comp≥40（情绪恢复）→ 次日开盘清仓全部防御持仓；防御单不做破5日止损。
    weak_defense_enabled: bool = True
    weak_defense_core_codes: tuple[str, ...] = DEFENSE_CORE33
    weak_defense_max_positions: int = 1
    weak_defense_slot_pct: float = 0.20
    weak_defense_exit_on_comp_recovery: bool = True
    weak_defense_ignore_ma5_exit: bool = True
    # 2026-12-30 v1.13：弱势区(comp<40)进攻侧「保守姿态买入」（owner 拍板，2026-12-31 起执行）
    #   · 只买「仅情绪未过」的平稳区放宽信号（relaxed_only=True）且满足全市场 mkt_ret1>0；
    #     严格 R2 弱势信号（均益 −2.33%/笔）不买；
    #   · 每日最多 1 只（生产排序：板块名次→core 优先→当日涨幅→代码）；
    #   · 单独小预算 5% 总资金、最多 1 只（与主策略 5 槽/防御 20% 预算隔离）；
    #   · 离场：收盘破 MA5 → 次日开盘卖（同主策略）；comp≥40 次日开盘清仓（情绪恢复交还主策略）。
    #   · Backtrader 2023-10~2026-12 检验：默认口径 3 年 +165.90% vs 基线 +159.63%，
    #     Sharpe 1.334 vs 1.299，最大回撤 −23.68% vs −23.17%（1槽×5% 最接近中性）。
    weak_offense_enabled: bool = True
    weak_offense_relaxed_only: bool = True
    weak_offense_max_positions: int = 1
    weak_offense_slot_pct: float = 0.05
    weak_offense_exit_on_comp_recovery: bool = True
    board_trigger_rel: bool = False       # True 时触发条件用 板块涨幅>=全市场均涨幅（而非绝对2%）
    max_slots: int = 5                   # 资金分成 5 个槽
    slot_pct: float = 0.20               # 每槽资金 <= 总资金的 20%
    max_per_board: int = 4               # v1.12：单板块最多占 4/5 槽（禁止单一板块占满 5 槽）
    lot_size: int = 100                  # A 股 1 手=100 股
    fee_buy: float = 0.0000954           # 单边买入费用（core.cost_model.FEE_BUY_STOCK）


DEFAULT_CONFIG = StrategyConfig()


def load_composite_temp(path: str | Path = COMPOSITE_TEMP_DEFAULT) -> dict[str, float]:
    """读取综合情绪温度 comp（0.37*sent_ma+0.33*breadth+0.30*vol）；读不到返回 {}。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, float] = {}
    if not isinstance(raw, dict):
        return out
    for d, rec in raw.items():
        if not isinstance(rec, dict):
            continue
        v = _num(rec.get("comp"))
        if v is not None:
            out[str(d)[:10]] = float(v)
    return out


def sentiment_zone(comp: float | None, cfg: StrategyConfig = DEFAULT_CONFIG) -> str:
    """综合情绪温度分区：weak(<40) / stable(40~60) / strong(>=60) / missing。"""
    v = _num(comp)
    if v is None:
        return "missing"
    if v >= float(cfg.sentiment_strong_min):
        return "strong"
    if v >= float(cfg.sentiment_stable_min):
        return "stable"
    return "weak"


def config_for_sentiment(comp: float | None, cfg: StrategyConfig = DEFAULT_CONFIG) -> StrategyConfig:
    """按综合情绪温度返回有效配置：comp<40 或缺失保持 R2 严格；comp>=40 放宽。"""
    if not cfg.sentiment_relax_enabled:
        return cfg
    z = sentiment_zone(comp, cfg)
    if z == "stable":
        w60 = cfg.sentiment_relax_weak_ret60_pct
        w20 = cfg.sentiment_relax_weak_ret20_pct
    elif z == "strong":
        w60 = cfg.sentiment_strong_weak_ret60_pct
        w20 = cfg.sentiment_strong_weak_ret20_pct
    else:
        return cfg
    return replace(cfg,
                   launch_below_days=cfg.sentiment_relax_launch_below_days,
                   launch_dd60_pct=cfg.sentiment_relax_launch_dd60_pct,
                   weak_ret60_pct=w60,
                   weak_ret20_pct=w20,
                   board_trigger_rel=bool(cfg.sentiment_relax_rel_board))


# ══════════════════════════════════════════════════════════════════════
# 基础计算
# ══════════════════════════════════════════════════════════════════════
def _rolling_mean(arr: np.ndarray, window: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=float)
    if len(arr) < window:
        return out
    cs = np.cumsum(np.insert(np.asarray(arr, dtype=float), 0, 0.0))
    out[window - 1:] = (cs[window:] - cs[:-window]) / float(window)
    return out


def _num(x: Any, default=None):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return default
    return v if math.isfinite(v) else default


def stock_features(closes, volume=None, amount=None) -> dict[str, Any] | None:
    """由收盘价序列（末根=当日）计算个股特征（百分比口径）。不足 20 根返回 None。

    返回字段：close, ma5, ma10, ma20, ma60, prev_close, prev_ma5, reclaim,
    below_streak_prev, dd60, ret1, ret5, ret20, ret60, vol20, amount, has_ret60。
    """
    c = np.asarray([float(x) for x in closes if _num(x) is not None], dtype=float)
    n = len(c)
    if n < 20 or c[-1] <= 0:
        return None
    ma5 = _rolling_mean(c, 5)
    ma10 = _rolling_mean(c, 10)
    ma20 = _rolling_mean(c, 20)
    ma60 = _rolling_mean(c, 60) if n >= 60 else np.full(n, np.nan)
    close_t = float(c[-1])
    prev_close = float(c[-2])
    prev_ma5 = float(ma5[-2]) if n >= 6 and np.isfinite(ma5[-2]) else np.nan
    ma5_t = float(ma5[-1]) if np.isfinite(ma5[-1]) else np.nan
    reclaim = bool(np.isfinite(ma5_t) and np.isfinite(prev_ma5)
                   and close_t > ma5_t and prev_close < prev_ma5)
    # 截至昨日的连续在 MA5 下方天数（严格 close < MA5）
    streak = 0
    i = n - 2
    while i >= 0 and np.isfinite(ma5[i]) and c[i] < ma5[i]:
        streak += 1
        i -= 1
    hi60 = float(np.max(c[-min(60, n):]))
    dd60 = (close_t / hi60 - 1.0) * 100.0 if hi60 > 0 else np.nan

    def _ret(k: int):
        return (close_t / float(c[-1 - k]) - 1.0) * 100.0 if n > k and c[-1 - k] > 0 else np.nan

    # 2026-12-27 v1.11：20 日已实现波动率（年化%，最后 20 个日收益；核心33低波选股用）
    # 至少 15 个有效日收益才计算；历史不足返回 None（排序时置后）
    vol20 = None
    if n >= 16:
        _seg = c[-min(21, n):]
        _rr = _seg[1:] / _seg[:-1] - 1.0
        _rr = _rr[np.isfinite(_rr)]
        if len(_rr) >= 15:
            _sd = float(np.std(_rr, ddof=1))
            if _sd > 0:
                vol20 = _sd * math.sqrt(252.0) * 100.0

    amt = _num(amount)
    if amt is None or amt <= 0:
        v = _num(volume)
        amt = close_t * v if v is not None and v > 0 else np.nan
    return {
        "close": close_t,
        "ma5": ma5_t,
        "ma10": float(ma10[-1]) if np.isfinite(ma10[-1]) else np.nan,
        "ma20": float(ma20[-1]) if np.isfinite(ma20[-1]) else np.nan,
        "ma60": float(ma60[-1]) if np.isfinite(ma60[-1]) else np.nan,
        "prev_close": prev_close,
        "prev_ma5": prev_ma5,
        "reclaim": reclaim,
        "above_ma5": bool(np.isfinite(ma5_t) and close_t > ma5_t),
        "above_ma20": bool(np.isfinite(ma20[-1]) and close_t > float(ma20[-1])),
        "below_streak_prev": int(streak),
        "dd60": float(dd60),
        "ret1": _ret(1), "ret5": _ret(5), "ret20": _ret(20), "ret60": _ret(60),
        "vol20": vol20,
        "amount": amt,
        "has_ret60": n >= 61,
    }


def _rank_desc_pct(series: pd.Series) -> pd.Series:
    """降序排名占比：值越大 → pct 越小（1/n=最强/最大额；1=最弱/最小额）。"""
    return series.rank(ascending=False, pct=True, method="average")


def _rank_desc_min(series: pd.Series) -> pd.Series:
    """降序名次（1=最大；并列同名次，method=min）。"""
    return series.rank(ascending=False, pct=False, method="min")


# ══════════════════════════════════════════════════════════════════════
# 板块层
# ══════════════════════════════════════════════════════════════════════
def build_board_features(features: dict[str, dict], board_map: dict[str, str]) -> pd.DataFrame:
    """由个股特征汇总板块日频特征（T 日截面）。"""
    rows = []
    by_board: dict[str, list[dict]] = {}
    for code, b in board_map.items():
        if b and code in features:
            by_board.setdefault(b, []).append(features[code])
    for b, fs in by_board.items():
        n = len(fs)
        if n == 0:
            continue
        ret1s = [f["ret1"] for f in fs if _num(f.get("ret1")) is not None]
        ret20s = [f["ret20"] for f in fs if _num(f.get("ret20")) is not None]
        rows.append({
            "board": b,
            "n": n,
            "b_ret1": float(np.mean(ret1s)) if ret1s else np.nan,
            "b_ret20": float(np.mean(ret20s)) if ret20s else np.nan,
            "b_pct5": sum(1 for f in fs if f.get("above_ma5")) / n * 100.0,
            "b_pct20": sum(1 for f in fs if f.get("above_ma20")) / n * 100.0,
            "b_reclaim_frac": sum(1 for f in fs if f.get("reclaim")) / n * 100.0,
        })
    return pd.DataFrame(rows)


def score_boards(board_df: pd.DataFrame, cfg: StrategyConfig = DEFAULT_CONFIG) -> pd.DataFrame:
    """计算板块 s_breakout2 并对合格板块排序（返回按 s_breakout2 降序）。"""
    if board_df is None or board_df.empty:
        return pd.DataFrame(columns=["board", "n", "s_breakout2", "board_rank"])
    df = board_df.copy()
    df = df[(df["n"] >= cfg.board_min_members) & (~df["board"].isin(cfg.exclude_boards))].copy()
    if df.empty:
        return df.assign(s_breakout2=pd.Series(dtype=float), board_rank=pd.Series(dtype=float))
    r_ret1 = df["b_ret1"].rank(pct=True)
    r_pct5 = df["b_pct5"].rank(pct=True)
    r_pct20 = df["b_pct20"].rank(pct=True)
    r_ret20 = df["b_ret20"].rank(pct=True)
    r_rec = df["b_reclaim_frac"].rank(pct=True)
    df["s_breakout2"] = (0.35 * r_ret1 + 0.25 * (r_pct5 - r_pct20)
                         + 0.20 * (1.0 - r_ret20) + 0.20 * r_rec)
    df = df.sort_values(["s_breakout2", "board"], ascending=[False, True]).reset_index(drop=True)
    df["board_rank"] = np.arange(1, len(df) + 1)
    return df


# ══════════════════════════════════════════════════════════════════════
# 信号生成（纯函数）
# ══════════════════════════════════════════════════════════════════════
def generate_signals(
    features: dict[str, dict],
    board_map: dict[str, str],
    *,
    names: dict[str, str] | None = None,
    cfg: StrategyConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """给定 T 日收盘后的个股特征 + 板块映射，产出 TopN（默认 Top5）板块与最终买入信号。

    features: {code: stock_features(...)}；board_map: {code: 板块名}。
    返回 {top_boards: [...], signals: [...], diagnostics: {...}}。
    """
    names = names or {}
    board_df = build_board_features(features, board_map)
    scored = score_boards(board_df, cfg)
    top_boards = scored[scored["board_rank"] <= cfg.top_n_boards] if not scored.empty else scored
    top_names = list(top_boards["board"]) if not top_boards.empty else []
    top_rank = {r["board"]: (int(r["board_rank"]), float(r["s_breakout2"]))
                for _, r in top_boards.iterrows()}
    board_stats = {r["board"]: r for _, r in board_df.iterrows()} if not board_df.empty else {}

    # 板块内横截面排名（所有成分股，T 日有 bar）
    rank_ret1: dict[str, float] = {}
    pct_ret20: dict[str, float] = {}
    pct_ret60: dict[str, float] = {}
    pct_amt: dict[str, float] = {}
    by_board: dict[str, list[str]] = {}
    for code, b in board_map.items():
        if b and code in features:
            by_board.setdefault(b, []).append(code)
    for b, codes in by_board.items():
        r1 = pd.Series({c: features[c].get("ret1") for c in codes}, dtype=float)
        rank_ret1.update({c: float(v) for c, v in _rank_desc_min(r1).items()})
        for field, dst in (("ret20", pct_ret20), ("ret60", pct_ret60), ("amount", pct_amt)):
            s = pd.Series({c: features[c].get(field) for c in codes}, dtype=float)
            dst.update({c: float(v) for c, v in _rank_desc_pct(s).items()})

    ret1_vals = [_num(f.get("ret1")) for f in features.values()]
    ret1_vals = [v for v in ret1_vals if v is not None]
    mkt_ret1 = float(np.mean(ret1_vals)) if ret1_vals else None
    diag = {"n_features": len(features), "n_boards_eligible": int(len(scored)),
            "n_top_boards": len(top_names), "n_reclaim": 0, "n_launch": 0,
            "n_trigger": 0, "n_strong": 0, "n_final": 0,
            "mkt_ret1": round(mkt_ret1, 2) if mkt_ret1 is not None else None,
            "board_trigger_rel": bool(cfg.board_trigger_rel)}
    signals: list[dict[str, Any]] = []
    launch_signals: list[dict[str, Any]] = []   # 2026-12-29：launch 阶段候选（仅启动前提，未过 trigger/strong）
    for code, f in features.items():
        b = board_map.get(code, "")
        if not b or b not in top_rank:
            continue
        if not f.get("reclaim"):
            continue
        diag["n_reclaim"] += 1
        bs = board_stats.get(b)
        if bs is None:
            continue
        below = int(f.get("below_streak_prev") or 0)
        dd60 = f.get("dd60")
        launch = (below >= cfg.launch_below_days and dd60 is not None
                  and math.isfinite(float(dd60)) and float(dd60) <= cfg.launch_dd60_pct)
        if not launch:
            continue
        diag["n_launch"] += 1
        ret1 = _num(f.get("ret1"))
        b_ret1 = _num(bs.get("b_ret1"))
        rk = rank_ret1.get(code)
        p60 = pct_ret60.get(code)
        p20 = pct_ret20.get(code)
        pa = pct_amt.get(code)
        br, score = top_rank[b]
        vol20 = _num(f.get("vol20"))
        base_sig = {
            "code": code,
            "name": names.get(code, ""),
            "board": b,
            "board_rank": br,
            "board_score": round(score, 4),
            "close": round(float(f["close"]), 3),
            "ret1": round(float(ret1), 2) if ret1 is not None else None,
            "vol20": round(float(vol20), 2) if vol20 is not None else None,
            "ret5": round(float(f["ret5"]), 2) if _num(f.get("ret5")) is not None else None,
            "ret20": round(float(f["ret20"]), 2) if _num(f.get("ret20")) is not None else None,
            "ret60": round(float(f["ret60"]), 2) if _num(f.get("ret60")) is not None else None,
            "below_streak_prev": below,
            "dd60": round(float(dd60), 2),
            "board_ret1": round(float(b_ret1), 2) if b_ret1 is not None else None,
            "rank_ret1_in_board": int(rk) if rk is not None and np.isfinite(rk) else None,
            "pct_ret60_in_board": round(float(p60), 3) if p60 is not None and np.isfinite(p60) else None,
            "pct_ret20_in_board": round(float(p20), 3) if p20 is not None and np.isfinite(p20) else None,
            "pct_amt_in_board": round(float(pa), 3) if pa is not None and np.isfinite(pa) else None,
        }
        # launch 阶段候选：通过板块 TopN + reclaim + launch，但未必过 trigger/strong；
        # 同时记录逐项未通过原因（fail_reasons）供 UI 标注
        fail_reasons: list[str] = []
        # trigger：个股涨幅 + 板块强度
        trig_ok = True
        if ret1 is None:
            fail_reasons.append("触发: 个股当日涨幅缺失")
            trig_ok = False
        elif ret1 < cfg.trigger_ret1_pct:
            fail_reasons.append(
                f"触发: 个股当日涨幅 {ret1:.2f}% < {cfg.trigger_ret1_pct:g}%")
            trig_ok = False
        if b_ret1 is None:
            fail_reasons.append("触发: 板块当日涨幅缺失")
            trig_ok = False
        elif cfg.board_trigger_rel:
            if mkt_ret1 is None:
                fail_reasons.append("触发: 全市场均涨幅缺失")
                trig_ok = False
            elif b_ret1 < mkt_ret1:
                fail_reasons.append(
                    f"触发: 板块当日涨幅 {b_ret1:.2f}% < 全市场均涨幅 {mkt_ret1:.2f}%")
                trig_ok = False
        elif b_ret1 < cfg.trigger_board_ret1_pct:
            fail_reasons.append(
                f"触发: 板块当日涨幅 {b_ret1:.2f}% < {cfg.trigger_board_ret1_pct:g}%")
            trig_ok = False
        if trig_ok:
            diag["n_trigger"] += 1
        # 精选 strong：个股涨幅、非龙头、60/20日弱转强、成交额回避
        strong_ok = True
        if ret1 is None:
            strong_ok = False
        elif ret1 < cfg.strong_ret1_pct:
            fail_reasons.append(
                f"精选: 个股当日涨幅 {ret1:.2f}% < {cfg.strong_ret1_pct:g}%")
            strong_ok = False
        if cfg.require_non_leader:
            if rk is None or not np.isfinite(rk):
                fail_reasons.append("精选: 板块内涨幅排名缺失")
                strong_ok = False
            elif rk <= 1:
                fail_reasons.append(
                    f"精选: 板块内涨幅排名第{int(rk)}（龙头剔除）")
                strong_ok = False
        if p60 is None or not np.isfinite(p60):
            fail_reasons.append("精选: 板块内60日涨幅分位缺失")
            strong_ok = False
        elif p60 < cfg.weak_ret60_pct:
            fail_reasons.append(
                f"精选: 板块内60日涨幅分位 {p60:.2f} < {cfg.weak_ret60_pct:g}")
            strong_ok = False
        if p20 is None or not np.isfinite(p20):
            fail_reasons.append("精选: 板块内20日涨幅分位缺失")
            strong_ok = False
        elif p20 < cfg.weak_ret20_pct:
            fail_reasons.append(
                f"精选: 板块内20日涨幅分位 {p20:.2f} < {cfg.weak_ret20_pct:g}")
            strong_ok = False
        if (cfg.avoid_large_amount and pa is not None and np.isfinite(pa)
                and pa <= cfg.large_amount_pct):
            fail_reasons.append(
                f"精选: 板块内成交额分位 {pa:.2f} ≤ {cfg.large_amount_pct:g}（大成交额回避）")
            strong_ok = False
        if trig_ok and strong_ok:
            diag["n_strong"] += 1
            signals.append(base_sig)
        launch_signals.append({**base_sig, "stage": "launch", "fail_reasons": fail_reasons})
    diag["n_final"] = len(signals)
    signals.sort(key=lambda s: (s["board_rank"], -s["ret1"], s["code"]))
    launch_signals.sort(key=lambda s: (s["board_rank"], -(s.get("ret1") or 0.0), s["code"]))
    board_rows = []
    for _, r in top_boards.iterrows():
        board_rows.append({
            "board": r["board"], "rank": int(r["board_rank"]),
            "s_breakout2": round(float(r["s_breakout2"]), 4), "n": int(r["n"]),
            "b_ret1": round(float(r["b_ret1"]), 2), "b_ret20": round(float(r["b_ret20"]), 2),
            "b_pct5": round(float(r["b_pct5"]), 2), "b_pct20": round(float(r["b_pct20"]), 2),
            "b_reclaim_frac": round(float(r["b_reclaim_frac"]), 2),
        })
    return {"top_boards": board_rows, "signals": signals,
            "launch_signals": launch_signals, "diagnostics": diag}


# ══════════════════════════════════════════════════════════════════════
# 资金槽位（5 个槽 × 每槽 <= 总资金 20%）
# ══════════════════════════════════════════════════════════════════════
def plan_slot_orders(
    candidates: list[dict],
    *,
    total_capital: float,
    available_cash: float,
    held_codes,
    prices: dict[str, float],
    max_slots: int = 5,
    slot_pct: float = 0.20,
    lot_size: int = 100,
    fee_buy: float = 0.0000954,
    used_slots: dict[str, int] | None = None,
    min_fill_ratio: float = 0.5,
    max_per_board: int = 0,
    board_map: dict[str, str] | None = None,
    audit: dict | None = None,
) -> list[dict]:
    """按「5 槽 × 每槽 ≤ 总资金 20%」把候选信号转成可下单的数量。

    规则：
      · 最多 max_slots 个并发持仓槽；已有持仓（held_codes）占用槽位，不重复买；
      · 每个新槽预算 = min(总资金 × slot_pct, 剩余可用现金)（含买入费用后
        qty×price×(1+fee_buy) ≤ 预算）；
      · 股数按 lot_size 向下取整；买不起 1 手跳过；候选按传入顺序优先。
    返回：[{code, slot, qty, price, amount, fee, total_cost, budget_cap, pct_of_total}]

    2026-12-29：可选 `audit` 字典按代码写入每只候选的占槽结论（不改返回/不参与下单），
    供 UI 标注“多只满足时到底哪几只占 5 槽、其余为什么没占上”：
      {code: {selected, slot, status, reason}}
    """
    def _audit(code, selected, slot, status, reason):
        if audit is not None and code:
            audit[code] = {"selected": bool(selected), "slot": slot,
                           "status": status, "reason": reason}

    held = {str(c).split("_")[0] for c in (held_codes or [])}
    used = {}
    if used_slots:
        for c, sl in used_slots.items():
            c = str(c).split("_")[0]
            if c in held and 1 <= int(sl) <= int(max_slots):
                used[c] = int(sl)
    occupied_slots = set(used.values())
    # 账本里没记录的已有持仓：占用剩余槽位（按编号升序补）
    need = max(0, len(held) - len(used))
    for sl in range(1, int(max_slots) + 1):
        if need <= 0:
            break
        if sl not in occupied_slots:
            occupied_slots.add(sl)
            need -= 1
    free_slots = [i for i in range(1, int(max_slots) + 1) if i not in occupied_slots]
    cap = max(0.0, float(total_capital) * float(slot_pct))
    cash_left = max(0.0, float(available_cash))
    picked = set(held)
    out: list[dict] = []
    if cap <= 0 or not free_slots:
        for cand in candidates or []:
            code = str(cand.get("code", "")).split("_")[0]
            if not code:
                continue
            if code in held:
                _audit(code, False, None, "already_held",
                       f"已持有该股（占用 {len(occupied_slots)}/{int(max_slots)} 槽），不重复买入")
            elif cap <= 0:
                _audit(code, False, None, "no_capital", "总资金/单槽预算≤0，无法分配槽位")
            else:
                _audit(code, False, None, "slots_full",
                       f"槽位已满（{len(occupied_slots)}/{int(max_slots)} 个槽已被现有持仓占用）")
        return out
    board_cap = int(max_per_board or 0)
    bmap = dict(board_map or {})
    board_counts: dict[str, int] = {}
    if board_cap > 0:
        for c in held:
            b = str(bmap.get(c) or "")
            if b:
                board_counts[b] = board_counts.get(b, 0) + 1
    for cand in candidates or []:
        code = str(cand.get("code", "")).split("_")[0]
        if not code:
            continue
        if code in picked:
            if code in held:
                _audit(code, False, None, "already_held", "已持有该股，不重复买入")
            else:
                _audit(code, False, None, "duplicate", "重复候选，已按更靠前的条目分配")
            continue
        if not free_slots:
            _audit(code, False, None, "slots_full",
                   f"槽位已满（{int(max_slots)}/{int(max_slots)} 个槽已被现有持仓/更靠前候选占满）")
            continue
        cand_board = str(cand.get("board") or bmap.get(code) or "")
        if board_cap > 0 and cand_board and board_counts.get(cand_board, 0) >= board_cap:
            _audit(code, False, None, "board_cap",
                   f"单板块上限：{cand_board} 已占 {board_counts.get(cand_board, 0)}/{board_cap} 槽")
            continue
        px = _num((prices or {}).get(code))
        if px is None:
            px = _num(cand.get("price"))
        if px is None or px <= 0:
            _audit(code, False, None, "no_price", "价格缺失，无法计算股数")
            continue
        budget = min(cap, cash_left)
        # 剩余现金不足半槽时不强开“碎仓”（否则会白占一个槽位）
        if budget <= 0 or budget < cap * float(min_fill_ratio):
            _audit(code, False, None, "cash_low",
                   f"可用现金不足半槽（剩余现金 {cash_left:.0f} < 半槽 {cap * float(min_fill_ratio):.0f}），不碎仓占位")
            continue
        qty = int(budget // (px * (1.0 + float(fee_buy)) * float(lot_size))) * int(lot_size)
        if qty <= 0:
            _audit(code, False, None, "cannot_afford",
                   f"现金/槽预算 {budget:.0f} 买不起 1 手（单价 {px:.3f}）")
            continue
        amount = qty * px
        fee = amount * float(fee_buy)
        total_cost = amount + fee
        if total_cost > cap + 1e-6 or total_cost > cash_left + 1e-6:
            _audit(code, False, None, "cost_exceeds",
                   f"含费成本 {total_cost:.0f} 超出槽预算/剩余现金")
            continue
        slot = free_slots.pop(0)
        cash_left -= total_cost
        picked.add(code)
        if board_cap > 0 and cand_board:
            board_counts[cand_board] = board_counts.get(cand_board, 0) + 1
        out.append({
            "code": code,
            "slot": slot,
            "qty": qty,
            "price": round(px, 4),
            "amount": round(amount, 2),
            "fee": round(fee, 2),
            "total_cost": round(total_cost, 2),
            "budget_cap": round(cap, 2),
            "pct_of_total": round(total_cost / float(total_capital) * 100.0, 2) if total_capital > 0 else None,
        })
        _audit(code, True, slot, "slot_selected",
               f"每槽预算 {cap:.0f}，限价 {px:.3f}，{qty} 股")
    return out


# ══════════════════════════════════════════════════════════════════════
# 离场
# ══════════════════════════════════════════════════════════════════════
def exit_on_close(closes) -> bool:
    """收盘是否跌破 MA5（含当日）：close[-1] < mean(close[-5:])。不足 5 根返回 False。"""
    c = [float(x) for x in closes if _num(x) is not None]
    if len(c) < 5:
        return False
    return c[-1] < sum(c[-5:]) / 5.0


def intraday_exit_level(prev_closes) -> float | None:
    """盘中破 MA5 的执行阈值 = 前 4 个交易日收盘均值。

    恒等式：close_t < MA5_t  <=>  close_t < mean(close_{t-4..t-1})。
    因此只要盘中价格低于该阈值即可触发「破5日线」卖出。
    """
    c = [float(x) for x in prev_closes if _num(x) is not None]
    if len(c) < 4:
        return None
    return sum(c[-4:]) / 4.0


def should_exit_intraday(price: float, prev_closes) -> bool:
    lvl = intraday_exit_level(prev_closes)
    return bool(lvl is not None and _num(price) is not None and float(price) < lvl)


# ══════════════════════════════════════════════════════════════════════
# 本地数据读取（只读 daily_kline JSON + watchlist_concept.json）
# ══════════════════════════════════════════════════════════════════════
def primary_board_of(info: dict) -> str:
    """概念主板块（与 gui._concept_board() / core.concept_tags 同口径）。"""
    cats = []
    for i in range(1, 10):
        v = str(info.get(f"category{i}", "") or "").strip()
        if v:
            cats.append(MERGES.get(v, v))
    if not cats:
        v0 = str(info.get("category", "") or "")
        cats = [MERGES.get(x.strip(), x.strip()) for x in v0.split("|") if x.strip()]
    cats = [c for c in cats if c and c not in NON_BOARD_LABELS]
    return cats[0] if cats else ""


def load_watchlist(path: str | Path = WATCHLIST_DEFAULT):
    """返回 (board_map, names)。读不到返回 ({}, {})。"""
    try:
        wl = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}, {}
    board_map, names = {}, {}
    if not isinstance(wl, dict):
        return board_map, names
    for code, info in wl.items():
        code = str(code).zfill(6)
        if not (len(code) == 6 and code.isdigit() and isinstance(info, dict)):
            continue
        b = primary_board_of(info)
        if b:
            board_map[code] = b
        nm = str(info.get("name", "") or "").strip()
        if nm:
            names[code] = nm
    return board_map, names


def _amount_of_row(row: dict, code: str, close: float) -> float | None:
    amt = _num(row.get("amount"))
    if amt is not None and amt > 0:
        return amt
    v = _num(row.get("volume"))
    if v is None or v <= 0:
        return None
    scale = 1.0 if str(code).startswith(("688", "689")) else 100.0  # 生产缓存：主板/创业板=手，科创板=股
    return close * v * scale


def load_features_asof(
    as_of: str | None = None,
    *,
    daily_dir: str | Path = DAILY_DIR_DEFAULT,
    watchlist_path: str | Path = WATCHLIST_DEFAULT,
    min_history_bars: int = MIN_HISTORY_BARS,
    diagnostics: dict | None = None,
):
    """从本地日线缓存读取截至 as_of 的个股特征。

    只纳入 watchlist 有主板块、且日线缓存最后一行日期 == as_of 的股票（停牌/陈旧缓存不参与）。
    as_of=None 时取 watchlist 成分股日线缓存里的最新日期。
    2026-12-30 F5：明确排除 `forming` 当日行（未完工盘中根不得当收盘特征），并把
    “存在当日 forming 的股票”写入 diagnostics（not_ready=True）供驱动拒绝发布。
    返回 (features, board_map, names, as_of)；diagnostics 可选字典（不改变返回元组）。
    """
    board_map, names = load_watchlist(watchlist_path)
    d = Path(daily_dir)
    if diagnostics is not None:
        diagnostics.clear()
        diagnostics.update({"forming_codes": [], "forming_dates": [], "not_ready": False})
    if not board_map or not d.is_dir():
        return {}, board_map, names, as_of
    wanted = set(board_map)
    raw: dict[str, tuple[list[str], list[float], list[float | None]]] = {}
    last_dates: list[str] = []
    forming_map: dict[str, set[str]] = {}
    for fp in sorted(d.glob("*.json")):
        code = fp.stem
        if code not in wanted or not (len(code) == 6 and code.isdigit()):
            continue
        if not code.startswith(ALLOWED_CODE_PREFIXES):
            continue  # 剔除北交所/B股
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
            rows = (payload.get("rows") or [])
            forming = {str(x)[:10] for x in (payload.get("forming") or []) if str(x).strip()}
        except Exception:
            continue
        forming_map[code] = forming
        dates, closes, amounts = [], [], []
        for r in rows:
            dt = str(r.get("date", ""))[:10]
            if not dt or (as_of and dt > str(as_of)[:10]):
                continue
            if dt in forming:
                # F5：forming 当日行不是收盘终值，排除出特征计算
                continue
            c = _num(r.get("close"))
            if c is None:
                continue
            dates.append(dt)
            closes.append(c)
            amounts.append(_amount_of_row(r, code, c))
        if len(dates) < int(min_history_bars):
            continue  # 历史不足（次新/长期停牌）
        if not as_of:
            last_dates.append(dates[-1])
        raw[code] = (dates, closes, amounts)
    if not as_of:
        if not last_dates:
            return {}, board_map, names, None
        as_of = max(last_dates)
    else:
        as_of = str(as_of)[:10]
    features: dict[str, dict] = {}
    for code, (dates, closes, amounts) in raw.items():
        if dates[-1] != as_of:
            continue  # 停牌/缓存未更新（含当日 forming 被排除后最后有效日 < as_of）
        f = stock_features(closes, amount=amounts[-1])
        if f is not None:
            f["date"] = as_of
            features[code] = f
    forming_today = sorted(c for c, fd in forming_map.items() if as_of in fd)
    forming_dates = sorted({d0 for fd in forming_map.values() for d0 in fd if d0 == as_of})
    if diagnostics is not None:
        diagnostics.update({"forming_codes": forming_today,
                            "forming_dates": forming_dates,
                            "not_ready": bool(forming_today)})
    return features, board_map, names, as_of


def generate_weak_defense_signals(
    features: dict[str, dict],
    board_map: dict[str, str],
    *,
    names: dict[str, str] | None = None,
    cfg: StrategyConfig = DEFAULT_CONFIG,
) -> list[dict[str, Any]]:
    """弱勢区(comp<40)防御子策略候选：仅避风港核心33，T 日首次站上 MA5。

    规则：`reclaim`（close>MA5 且 前收<前MA5）→ T+1 开盘买；
    v1.11 排序 = **20日波动率 vol20 升序（低波优先）**，同波再按当日涨幅 ret1 降序；
    不做 launch/板块/历史弱/龙头等主策略过滤；返回候选列表（run_scan 截取 max_positions）。
    """
    names = names or {}
    core = set(str(c).zfill(6) for c in (cfg.weak_defense_core_codes or ()))
    out: list[dict[str, Any]] = []
    for code in sorted(core):
        f = features.get(code)
        if not f or not f.get("reclaim"):
            continue
        ret1 = _num(f.get("ret1"))
        if ret1 is None:
            continue
        dd60 = _num(f.get("dd60"))
        vol20 = _num(f.get("vol20"))
        out.append({
            "code": code,
            "name": names.get(code, ""),
            "board": board_map.get(code, ""),
            "board_rank": 1,
            "board_score": None,
            "close": round(float(f.get("close", 0.0) or 0.0), 3),
            "ret1": round(float(ret1), 2),
            "vol20": round(float(vol20), 2) if vol20 is not None else None,
            "ret5": round(float(f["ret5"]), 2) if _num(f.get("ret5")) is not None else None,
            "ret20": round(float(f["ret20"]), 2) if _num(f.get("ret20")) is not None else None,
            "ret60": round(float(f["ret60"]), 2) if _num(f.get("ret60")) is not None else None,
            "below_streak_prev": int(f.get("below_streak_prev") or 0),
            "dd60": round(float(dd60), 2) if dd60 is not None else None,
            "board_ret1": None,
            "rank_ret1_in_board": None,
            "pct_ret60_in_board": None,
            "pct_ret20_in_board": None,
            "pct_amt_in_board": None,
            "strategy": "defense_weak",
            "defense": True,
            "relaxed_only": False,
            "core": False,
        })
    out.sort(key=lambda x: (
        float(x["vol20"]) if _num(x.get("vol20")) is not None else 1e9,
        -float(x.get("ret1", 0.0) or 0.0),
        str(x.get("code", "")),
    ))
    return out


def run_scan(
    as_of: str | None = None,
    *,
    daily_dir: str | Path = DAILY_DIR_DEFAULT,
    watchlist_path: str | Path = WATCHLIST_DEFAULT,
    cfg: StrategyConfig = DEFAULT_CONFIG,
    min_history_bars: int = MIN_HISTORY_BARS,
    composite_temp_path: str | Path = COMPOSITE_TEMP_DEFAULT,
) -> dict[str, Any]:
    """执行一次收盘后扫描，返回可落盘的信号结果。"""
    input_diag: dict = {}
    features, board_map, names, used_asof = load_features_asof(
        as_of, daily_dir=daily_dir, watchlist_path=watchlist_path,
        min_history_bars=min_history_bars, diagnostics=input_diag)
    if input_diag.get("not_ready"):
        # F5：当日 forming 未清除 → 明确 not_ready，不用残缺截面冒充收盘终值
        return {
            "version": VERSION, "as_of": used_asof,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "status": "not_ready", "input_ready": False,
            "input_status": "not_ready_forming",
            "forming_codes": list(input_diag.get("forming_codes") or []),
            "error": "forming_not_cleared",
            "entry": "t+1 开盘价买入（次日开盘一字/涨停买不进则放弃）",
            "exit_rule": "收盘跌破 MA5 → 次日开盘卖；盘中可按 前4日收盘均值 阈值触发",
            "top_boards": [], "signals": [], "offensive_signals": [], "launch_signals": [],
            "sentiment_blocked_signals": [], "weak_defense_candidate_list": [],
            "weak_offense_signals": [],
            "diagnostics": {"not_ready": True, "reason": "forming_not_cleared",
                            "forming_codes": list(input_diag.get("forming_codes") or [])},
            "sentiment": {"comp": None, "zone": "missing", "weak_paused": False,
                          "weak_defense_enabled": bool(cfg.weak_defense_enabled),
                          "weak_defense_active": False, "weak_offense_enabled": bool(cfg.weak_offense_enabled),
                          "weak_offense_active": False},
            "config": cfg.__dict__,
        }
    comp_map = load_composite_temp(composite_temp_path)
    comp = comp_map.get(str(used_asof or "")[:10])
    eff_cfg = config_for_sentiment(comp, cfg)
    weak_paused = bool(cfg.sentiment_weak_no_entry and comp is not None
                       and float(comp) < float(cfg.sentiment_stable_min))
    res = generate_signals(features, board_map, names=names, cfg=eff_cfg)
    relaxed_only_n = 0
    mkt = res.get("diagnostics", {}).get("mkt_ret1")
    mkt_up_guard = bool(cfg.sentiment_relax_require_mkt_up)
    mkt_ok = bool(mkt is not None and float(mkt) > float(cfg.sentiment_relax_mkt_min))
    # 2026-12-29：除综合情绪条件外全部满足、本应入选但被情绪条件拦下的候选（只做标注，不进下单）
    sentiment_blocked: list[dict[str, Any]] = []
    weak_offense_cands: list[dict[str, Any]] = []
    weak_offense_taken: list[dict[str, Any]] = []
    if eff_cfg != cfg:
        strict_res = generate_signals(features, board_map, names=names, cfg=cfg)
        strict_codes = {str(s.get("code")) for s in (strict_res.get("signals") or [])}
        kept = []
        for sig in res.get("signals") or []:
            sig["relaxed_only"] = str(sig.get("code")) not in strict_codes
            if sig["relaxed_only"] and mkt_up_guard and not mkt_ok:
                sentiment_blocked.append({
                    **sig, "stage": "sentiment_blocked",
                    "sentiment_reason": (
                        f"综合情绪条件未过：放宽信号要求全市场当日均涨幅 mkt_ret1>{cfg.sentiment_relax_mkt_min:g}，"
                        f"当前 mkt_ret1={mkt}；除该综合情绪条件外已满足选股条件，本应入选"),
                })
                continue
            kept.append(sig)
        for sig in kept:
            p60 = _num(sig.get("pct_ret60_in_board"))
            p20 = _num(sig.get("pct_ret20_in_board"))
            sig["core"] = bool(p60 is not None and p20 is not None
                               and p60 >= float(cfg.weak_ret60_pct)
                               and p20 >= float(cfg.weak_ret20_pct))
        kept.sort(key=lambda x: (x.get("board_rank", 99), 0 if x.get("core") else 1,
                                 -float(x.get("ret1", 0.0) or 0.0), str(x.get("code", ""))))
        res["signals"] = kept
        relaxed_only_n = sum(1 for x in kept if x.get("relaxed_only"))
        core_n = sum(1 for x in kept if x.get("core"))
        res.setdefault("diagnostics", {})["n_final"] = len(kept)
        res["diagnostics"]["n_relaxed_only"] = relaxed_only_n
        res["diagnostics"]["n_core"] = core_n
        res["diagnostics"]["mkt_up_guard"] = mkt_up_guard
    else:
        strict_codes = {str(s.get("code")) for s in (res.get("signals") or [])}
        for sig in res.get("signals") or []:
            sig["relaxed_only"] = False
            sig["core"] = True
        res.setdefault("diagnostics", {})["n_relaxed_only"] = 0
        res["diagnostics"]["n_core"] = len(res.get("signals") or [])
        res["diagnostics"]["mkt_up_guard"] = False
    # 2026-12-29：保存主策略（进攻）参考信号——弱势区 comp<40 实际执行防御子策略，
    # 但这里仍保留按主策略口径生成的候选，供 UI 展示参考（不进入下单 signals）。
    offensive_signals = list(res.get("signals") or [])
    n_def_cands = 0
    weak_defense_active = False
    weak_defense_candidate_list = []
    if weak_paused:
        res.setdefault("diagnostics", {})["weak_paused"] = True
        res["diagnostics"]["n_core"] = 0
        if bool(cfg.weak_defense_enabled):
            cands = generate_weak_defense_signals(features, board_map, names=names, cfg=cfg)
            n_def_cands = len(cands)
            try:
                max_pos = max(1, int(cfg.weak_defense_max_positions))
            except Exception:
                max_pos = 1
            # 2026-12-30（任务书 C）：保存排序/截取前的完整防御候选全集，供 UI 复盘；
            # 不等于下单队列，正式 signals 仍只截取前 max_pos（默认 1）只。
            for _i, _c in enumerate(cands):
                _sel = _i < max_pos
                _item = dict(_c)
                _item["rank"] = _i + 1
                _item["selected"] = bool(_sel)
                _item["not_selected_reason"] = (None if _sel else
                    "未进 Top%d（防御候选排序第 %d；低波优先）" % (max_pos, _i + 1))
                weak_defense_candidate_list.append(_item)
            res["signals"] = cands[:max_pos]
            weak_defense_active = True
            res["diagnostics"]["n_final"] = len(res["signals"])
            res["diagnostics"]["n_defense_candidates"] = n_def_cands
            res["diagnostics"]["defense_signals"] = len(res["signals"])
        else:
            res["signals"] = []
            res["diagnostics"]["n_final"] = 0
            res["diagnostics"]["n_defense_candidates"] = 0
            res["diagnostics"]["defense_signals"] = 0
        # 2026-12-29：弱势区除综合情绪条件（comp<40 暂停新开仓）外已满足的股票——
        # 按 comp>=sentiment_stable_min 时实际生效的“平稳区最小放宽口径”再做一次假设性判定；
        # 命中者 = 本应入选但被综合情绪条件单独拦下，仅作标注（不进入 signals/pending）。
        try:
            stable_cfg = config_for_sentiment(float(cfg.sentiment_stable_min), cfg)
            res_if_ok = generate_signals(features, board_map, names=names, cfg=stable_cfg)
        except Exception:
            res_if_ok = {"signals": []}
        comp_txt = ("%g" % float(comp)) if comp is not None else "缺失"
        strict_launch_fail = {
            str(s.get("code")): list(s.get("fail_reasons") or [])
            for s in (res.get("launch_signals") or [])
        }
        for sig in res_if_ok.get("signals") or []:
            code = str(sig.get("code"))
            relaxed_only = code not in strict_codes
            if relaxed_only and mkt_up_guard and not mkt_ok:
                reason = (f"综合情绪条件未过：comp={comp_txt} < {cfg.sentiment_stable_min:g}"
                          f"（弱势区暂停新开仓），且放宽信号要求全市场均涨幅 mkt_ret1={mkt} 未>"
                          f"{cfg.sentiment_relax_mkt_min:g}")
            else:
                reason = (f"综合情绪条件未过：comp={comp_txt} < {cfg.sentiment_stable_min:g}"
                          f"（弱势区暂停新开仓）；除综合情绪条件外已满足全部选股条件，"
                          f"若 comp≥{cfg.sentiment_stable_min:g} 本应入选")
            # 2026-12-29：列出该股在严格 R2 口径下未过的具体项（帮助理解为何“除情绪外都满足”）
            strict_fail = list(strict_launch_fail.get(code) or [])
            if not strict_fail:
                below = int(sig.get("below_streak_prev") or 0)
                dd = _num(sig.get("dd60"))
                if below < cfg.launch_below_days:
                    strict_fail.append(
                        f"launch: 截至昨日连续在MA5下方 {below} 日 < {cfg.launch_below_days} 日"
                        f"（平稳区放宽到 {stable_cfg.launch_below_days} 日）")
                if dd is not None and dd > cfg.launch_dd60_pct:
                    strict_fail.append(
                        f"launch: 距60日高点回撤 {dd:.2f}% > {cfg.launch_dd60_pct:g}%"
                        f"（平稳区放宽到 {stable_cfg.launch_dd60_pct:g}%）")
                if not strict_fail:
                    strict_fail.append("严格 R2 口径未过（由平稳区放宽项通过）")
            sentiment_blocked.append({
                **sig, "stage": "sentiment_blocked",
                "relaxed_only": bool(relaxed_only),
                "sentiment_reason": reason,
                "strict_fail_reasons": strict_fail,
            })
            # 2026-12-30 v1.13：弱势区进攻保守仓位候选——仅 relaxed_only 且 mkt_ok 的平稳区放宽信号
            if (bool(cfg.weak_offense_enabled)
                    and (not bool(cfg.weak_offense_relaxed_only) or relaxed_only)
                    and (not mkt_up_guard or mkt_ok)):
                p60 = _num(sig.get("pct_ret60_in_board"))
                p20 = _num(sig.get("pct_ret20_in_board"))
                core_ok = bool(p60 is not None and p20 is not None
                               and p60 >= float(cfg.weak_ret60_pct)
                               and p20 >= float(cfg.weak_ret20_pct))
                weak_offense_cands.append({
                    **sig, "stage": "weak_offense", "strategy": "weak_offense",
                    "defense": False, "weak_offense": True,
                    "relaxed_only": True, "core": core_ok,
                })
        weak_offense_cands.sort(key=lambda x: (
            int(x.get("board_rank") or 99), 0 if x.get("core") else 1,
            -float(x.get("ret1") or 0.0), str(x.get("code") or "")))
    else:
        res.setdefault("diagnostics", {})["weak_paused"] = False
        res["diagnostics"]["n_defense_candidates"] = 0
        res["diagnostics"]["defense_signals"] = 0
    # 2026-12-30 v1.13：弱势区进攻保守仓位（defense_weak + weak_offense 一并进入 signals/pending.buy）
    if weak_paused and bool(cfg.weak_offense_enabled) and weak_offense_cands:
        try:
            max_w = max(1, int(cfg.weak_offense_max_positions))
        except Exception:
            max_w = 1
        existing_codes = {str(s.get("code")) for s in (res.get("signals") or [])}
        for s in weak_offense_cands:
            c = str(s.get("code"))
            if c in existing_codes:
                continue
            weak_offense_taken.append(s)
            existing_codes.add(c)
            if len(weak_offense_taken) >= max_w:
                break
        res["signals"] = list(res.get("signals") or []) + weak_offense_taken
        res["diagnostics"]["n_final"] = len(res["signals"])
    res["diagnostics"]["weak_defense_active"] = bool(weak_defense_active)
    res["diagnostics"]["weak_defense_enabled"] = bool(cfg.weak_defense_enabled)
    res["diagnostics"]["weak_offense_enabled"] = bool(cfg.weak_offense_enabled)
    res["diagnostics"]["weak_offense_active"] = bool(weak_offense_taken)
    res["diagnostics"]["weak_offense_candidates"] = int(len(weak_offense_cands))
    res["diagnostics"]["weak_offense_signals"] = int(len(weak_offense_taken))
    res["diagnostics"]["n_offensive"] = int(len(offensive_signals))
    res["offensive_signals"] = offensive_signals
    res["weak_offense_signals"] = weak_offense_taken
    res["weak_defense_candidate_list"] = weak_defense_candidate_list
    # 2026-12-29：统一标注每只候选的“是否被选中”：
    #   selected=True  → 正式进入 signals / pending.buy（会被下单）；
    #   blocked_by_sentiment=True → 除综合情绪条件外已满足、本应入选但被拦下（不下单）；
    #   not_qualified → 其余条件未过（见 fail_reasons）。
    if weak_paused:
        # 弱势区：防御 + 选中的弱区进攻保守仓位（weak_offense）才是正式 selected
        main_selected_codes = {str(s.get("code")) for s in weak_offense_taken}
    else:
        main_selected_codes = {str(s.get("code")) for s in (res.get("signals") or [])}
    blocked_reason: dict[str, str] = {}
    for sig in sentiment_blocked:
        c = str(sig.get("code"))
        if c and c not in main_selected_codes:
            blocked_reason.setdefault(c, str(sig.get("sentiment_reason") or "综合情绪条件未过"))
    # 弱势区严格 R2 命中的进攻信号同样只被情绪闸门拦下（它们在平稳放宽口径下也会通过）
    if weak_paused:
        for sig in offensive_signals:
            c = str(sig.get("code"))
            if c and c not in main_selected_codes:
                blocked_reason.setdefault(
                    c,
                    f"综合情绪条件未过：comp={('%g' % float(comp)) if comp is not None else '缺失'}"
                    f" < {cfg.sentiment_stable_min:g}（弱势区暂停新开仓）；除综合情绪条件外已满足全部选股条件")
    # 最终 signals（非弱势=主策略正式信号；弱势=防御子策略正式信号）均为“已选中”
    for sig in res.get("signals") or []:
        sig["selected"] = True
        sig["blocked_by_sentiment"] = False
        sig["select_status"] = "selected"
        sig["sentiment_reason"] = None
    for lst in (offensive_signals, res.get("launch_signals") or [], sentiment_blocked):
        for sig in lst:
            c = str(sig.get("code"))
            sel = c in main_selected_codes
            blocked = bool((not sel) and (c in blocked_reason))
            sig["selected"] = sel
            sig["blocked_by_sentiment"] = blocked
            sig["select_status"] = ("selected" if sel else
                                    ("blocked_by_sentiment" if blocked else "not_qualified"))
            sig["sentiment_reason"] = blocked_reason.get(c) if blocked else None
    res["sentiment_blocked_signals"] = sentiment_blocked
    res["diagnostics"]["n_sentiment_blocked"] = int(len(sentiment_blocked))
    res["diagnostics"]["n_selected"] = int(len(res.get("signals") or []))
    return {
        "version": VERSION,
        "as_of": used_asof,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "input_ready": True, "input_status": "ready",
        "forming_codes": list(input_diag.get("forming_codes") or []),
        "entry": ("t+1 开盘价买入（次日开盘一字/涨停买不进则放弃）；"
                  "弱势区 comp<40：防御核心33 + 仅情绪未过(relaxed_only) 进攻保守仓 1只×5%"),
        "exit_rule": ("收盘跌破 MA5 → 次日开盘卖；盘中可按 前4日收盘均值 阈值触发；"
                      "weak_offense 另在 comp≥40 次日开盘清仓"),
        "sentiment": {
            "comp": comp, "zone": sentiment_zone(comp, cfg),
            "relax_applied": eff_cfg != cfg,
            "launch_below_days": eff_cfg.launch_below_days,
            "launch_dd60_pct": eff_cfg.launch_dd60_pct,
            "weak_ret60_pct": eff_cfg.weak_ret60_pct,
            "weak_ret20_pct": eff_cfg.weak_ret20_pct,
            "board_trigger_rel": bool(eff_cfg.board_trigger_rel),
            "require_mkt_up": bool(cfg.sentiment_relax_require_mkt_up),
            "mkt_min": float(cfg.sentiment_relax_mkt_min),
            "relaxed_only_count": relaxed_only_n,
            "mkt_ret1": mkt,
            "weak_paused": bool(weak_paused),
            "weak_defense_enabled": bool(cfg.weak_defense_enabled),
            "weak_defense_active": bool(weak_defense_active),
            "weak_defense_candidates": int(n_def_cands),
            "weak_defense_max_positions": int(cfg.weak_defense_max_positions),
            "weak_defense_slot_pct": float(cfg.weak_defense_slot_pct),
            "weak_defense_ignore_ma5_exit": bool(cfg.weak_defense_ignore_ma5_exit),
            "weak_offense_enabled": bool(cfg.weak_offense_enabled),
            "weak_offense_active": bool(weak_offense_taken),
            "weak_offense_candidates": int(len(weak_offense_cands)),
            "weak_offense_signals": int(len(weak_offense_taken)),
            "weak_offense_relaxed_only": bool(cfg.weak_offense_relaxed_only),
            "weak_offense_max_positions": int(cfg.weak_offense_max_positions),
            "weak_offense_slot_pct": float(cfg.weak_offense_slot_pct),
            "weak_offense_exit_on_comp_recovery": bool(cfg.weak_offense_exit_on_comp_recovery),
        },
        "config": eff_cfg.__dict__,
        **res,
    }


__all__ = [
    "StrategyConfig", "DEFAULT_CONFIG", "VERSION",
    "stock_features", "build_board_features", "score_boards", "generate_signals",
    "generate_weak_defense_signals",
    "exit_on_close", "intraday_exit_level", "should_exit_intraday", "plan_slot_orders",
    "primary_board_of", "load_watchlist", "load_features_asof", "run_scan",
    "load_composite_temp", "sentiment_zone", "config_for_sentiment",
    "COMPOSITE_TEMP_DEFAULT", "ALLOWED_CODE_PREFIXES", "MIN_HISTORY_BARS",
    "DEFENSE_CORE33",
]
