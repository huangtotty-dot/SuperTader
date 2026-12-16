# -*- coding: utf-8 -*-
"""OSC 高点捕捉研究引擎 V0：因果量价因子 × 选股猎手板块轮动。

纯函数/纯研究：不读取交易网关，不产生订单，不修改真实账本。
信号在 5 分钟棒收盘形成；调用方只能在下一棒 open 记反事实成交。
预注册：doc/research/2026-12-16_OSC高点捕捉引擎_V0预注册.md
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from analysis.indicators import wilder_rsi

VERSION = "osc-highpoint-v0.1"
DEFAULT_CONFIG = {
    "version": VERSION,
    "arm_profit": 0.015,
    "climax_rsi": 70.0,
    "climax_rsi_drop": 3.0,
    "climax_upper_shadow": 0.35,
    "trend_min_giveback": 0.008,
    "trend_atr_multiplier": 0.75,
    "target_stall_upper_shadow": 0.40,
    "warmup_bars": 30,
}


def prepare_bars(rows) -> pd.DataFrame:
    """只使用滚动/递推算子；第 i 行不会因追加第 i 行之后的数据而改变。"""
    df = pd.DataFrame(rows).copy()
    required = {"time", "open", "high", "low", "close", "volume"}
    missing = required - set(df.columns)
    if missing and not df.empty:
        raise ValueError("bars missing fields: %s" % sorted(missing))
    for col in required:
        if col not in df.columns:
            df[col] = pd.Series(dtype=float if col != "time" else str)
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["time"] = df["time"].astype(str)
    df = df.sort_values("time").reset_index(drop=True)
    df["date"] = df["time"].str[:10]
    close, high, low, volume = df["close"], df["high"], df["low"], df["volume"]

    df["ema8"] = close.ewm(span=8, adjust=False).mean()
    df["ema21"] = close.ewm(span=21, adjust=False).mean()
    dif = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    df["macd_hist"] = (dif - dea) * 2.0
    df["macd_delta"] = df["macd_hist"].diff()
    df["rsi14"] = wilder_rsi(close, 14)
    df["rsi_delta"] = df["rsi14"].diff()
    df["mom3"] = close.pct_change(3)

    prev_close = close.shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev_close).abs(),
                    (low - prev_close).abs()], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14, min_periods=14).mean()
    df["atr_pct"] = df["atr14"] / close.replace(0, np.nan)
    vol_base = volume.shift(1).rolling(4, min_periods=4).mean()
    df["vol_ratio"] = volume / vol_base.replace(0, np.nan)

    typical = (high + low + close) / 3.0
    pv = typical * volume
    cum_pv = pv.groupby(df["date"]).cumsum()
    cum_v = volume.groupby(df["date"]).cumsum()
    df["vwap"] = (cum_pv / cum_v.replace(0, np.nan)).fillna(close)
    spread = (high - low).replace(0, np.nan)
    df["upper_shadow"] = ((high - df[["open", "close"]].max(axis=1)) / spread).fillna(0.0)
    df["history_n"] = np.arange(1, len(df) + 1)
    return df


def evaluate_bar(row, prev_row, state, sector, entry_price, target_pct,
                 config=None):
    """返回单棒因果信号。state 只含此前已锁存状态，本棒 high 在收盘后可用。"""
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(config or {})
    entry = float(entry_price)
    peak = max(float(state.get("peak_price") or entry), float(row["high"]))
    armed = bool(state.get("armed")) or peak / entry - 1.0 >= cfg["arm_profit"]
    close = float(row["close"])
    current_return = close / entry - 1.0
    giveback = max(0.0, (peak - close) / peak) if peak > 0 else 0.0
    warmup = (int(row["history_n"]) >= cfg["warmup_bars"]
              and np.isfinite(row["atr14"]) and np.isfinite(row["rsi14"]))
    rules = []
    if armed and warmup and prev_row is not None:
        rsi_fall = float(row["rsi_delta"]) <= -cfg["climax_rsi_drop"]
        macd_fall = float(row["macd_delta"]) < 0
        upper = float(row["upper_shadow"])
        below_vwap = close < float(row["vwap"])
        negative_mom = float(row["mom3"]) < 0 if np.isfinite(row["mom3"]) else False

        # R1：超买后的价格拒绝与动量衰减，不要求板块同时转弱。
        if (float(row["rsi14"]) >= cfg["climax_rsi"] and rsi_fall and macd_fall
                and (upper >= cfg["climax_upper_shadow"] or close < float(row["open"]))):
            rules.append("EXIT_CLIMAX_REVERSAL")

        # R2：至少达到波动率适配的回吐，并同时失守 VWAP 与 MACD。
        threshold = max(cfg["trend_min_giveback"],
                        cfg["trend_atr_multiplier"] * float(row["atr_pct"]))
        if (giveback >= threshold and below_vwap and negative_mom
                and float(row["macd_hist"]) < 0):
            rules.append("EXIT_TREND_BREAK")

        # R3：只用前一完整 EOD 已知板块状态，且必须有个股弱确认。
        sector = sector or {}
        rank = sector.get("rank_prev1")
        rank_delta = sector.get("rank_delta")
        dropout = bool(sector.get("dropout_top5"))
        sector_weak = dropout or (rank is not None and rank_delta is not None
                                  and float(rank) > 10 and float(rank_delta) < 0)
        ema_weak = float(row["ema8"]) < float(row["ema21"])
        if sector_weak and below_vwap and negative_mom and (ema_weak or macd_fall):
            rules.append("EXIT_SECTOR_BREAK")

        # R4：保留原温度目标作为参照，但要求滞涨/拒绝，不再一触目标就封顶。
        if (current_return >= float(target_pct) and float(row["mom3"]) <= 0
                and float(row["rsi_delta"]) < 0
                and (below_vwap or upper >= cfg["target_stall_upper_shadow"])):
            rules.append("EXIT_TARGET_STALL")

    signal = rules[0] if rules else "HOLD"
    return {
        "signal": signal, "rules": list(rules), "armed": armed,
        "warmup": bool(warmup), "peak_price": peak,
        "current_return": current_return, "peak_return": peak / entry - 1.0,
        "giveback": giveback, "close": close, "vwap": float(row["vwap"]),
        "mom3": float(row["mom3"]) if np.isfinite(row["mom3"]) else None,
        "rsi14": float(row["rsi14"]) if np.isfinite(row["rsi14"]) else None,
        "rsi_delta": float(row["rsi_delta"]) if np.isfinite(row["rsi_delta"]) else None,
        "macd_hist": float(row["macd_hist"]),
        "macd_delta": float(row["macd_delta"]) if np.isfinite(row["macd_delta"]) else None,
        "ema8": float(row["ema8"]), "ema21": float(row["ema21"]),
        "atr_pct": float(row["atr_pct"]) if np.isfinite(row["atr_pct"]) else None,
        "vol_ratio": float(row["vol_ratio"]) if np.isfinite(row["vol_ratio"]) else None,
        "upper_shadow": float(row["upper_shadow"]),
        "sector_rank_prev1": (sector or {}).get("rank_prev1"),
        "sector_rank_delta": (sector or {}).get("rank_delta"),
        "sector_dropout_top5": bool((sector or {}).get("dropout_top5")),
        "sector_limit_up": (sector or {}).get("limit_up"),
        "sector_limit_up_delta": (sector or {}).get("limit_up_delta"),
        "sector_heat": (sector or {}).get("heat"),
        "sector_heat_delta": (sector or {}).get("heat_delta"),
        "sector_amount_ratio": (sector or {}).get("amount_ratio"),
        "sector_up_share_pct": (sector or {}).get("up_share_pct"),
    }


def next_bar_sell_feasible(signal_bar, next_bar) -> bool:
    """一字下跌棒不保证卖单成交；其余仅表示研究成交价假设，不证明排队。"""
    if float(next_bar["high"]) == float(next_bar["low"]):
        return float(next_bar["open"]) >= float(signal_bar["close"])
    return True
