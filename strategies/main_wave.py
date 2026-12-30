# -*- coding: utf-8 -*-
"""主升浪趋势策略 · 候选池 / 每日后续股 / 信号扫描（纯离线只读核心）。

口径（承接 V0.8 放量突破→缩量回踩→站上MA5/10 研究，加 V0.10 环境闸门）：
  1. 触发入池（T0 收盘）：历史>=120 日且 20 日均额>=2000 万；
     3 日涨幅>=20%，3 日均量>=前20日均量*2，3 日内单日涨幅>=9.5%，收盘>MA60；
     同一股票 20 交易日冷却；
  2. 备选池有效期 90 交易日（T0 ~ T0+90）；触发当日直接入池（2026-12-29 owner），超期自动失效删除；
  3. 买点（T 日收盘，T+1 开盘买）：
     收盘>MA5 且 >MA10 且 >MA60，MA5 较昨日抬升，vma5/vma20<=1.0；
     质量过滤：触发前 5 日 MA 粘合 pre_spread_min5<=6%，回撤 peak -8%~-25%；
  4. 环境闸门：COMP_GATE_ENABLED=True 时 comp>=45 才允许新开仓；2026-12-29 owner
     前向验证期间临时关闭（COMP_GATE_ENABLED=False：comp<45 也正常开仓），恢复时改回 True；
  5. 离场（T 日收盘确认，T+1 开盘卖）：收盘跌破 MA10；闸门开启时还包括 comp<45 清仓。
  6. 每日后续股：当前有效备选池全部股票（即使未触发买点/comp<45），供 UI 选日期复盘；
     历史日期的后续表现（fwd5/10/20）只用于复盘展示，不进入信号。

本模块只读本地日线缓存 / watchlist / comp；不写状态、不下单、不联网。
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

BASE = Path(__file__).resolve().parents[1]
DAILY_DIR_DEFAULT = BASE / "t_io" / "cache" / "daily_kline"
WATCHLIST_DEFAULT = BASE / "stock_hunter" / "watchlist_concept.json"
COMPOSITE_TEMP_DEFAULT = BASE / "t_io" / "index_regime" / "composite_temp.json"
VERSION = "main-wave-ma5-v0.2"

ALLOWED_PREFIXES = ("00", "30", "60", "68")
MIN_HISTORY = 120
MIN_AMOUNT20 = 20_000_000.0
POOL_LEN = 90
TRIG_LOOKBACK = 20
POOL_START_LAG = 0   # 2026-12-29 owner：新触发当日直接加入候选池（原 T+3 才入表）；到期>90交易日自动失效删除
COST = 0.0000954 + 0.0005954 + 2 * 0.001

TRIG_RET3_MIN = 0.20
TRIG_VR3_MIN = 2.0
TRIG_MAXRET_MIN = 0.095
PRE_SPREAD_MAX_PCT = 6.0
DD_MIN_PCT = -25.0
DD_MAX_PCT = -8.0
COMP_ENTRY_MIN = 45.0
# 2026-12-29 owner：情绪打分卡点（comp>=45 才开仓 / comp<45 次日清仓）先临时去掉做前向验证；
# 恢复时改回 True（唯一开关；UI/流程/卖腿/飞书均按此开关自适应）。
COMP_GATE_ENABLED = False
# 2026-12-29 owner 拍板？量能细化过滤（Backtrader 2023-10~2026-12 组合复验：act_ratio>=3 & vol_min_v520<=0.6 最佳）
VOL_ACT_MIN_RATIO = 3.0     # 触发后持续放量：T0..min(T,T0+9) 平均成交额 / T0 前20日均额
VOL_MIN_V520_MAX = 0.6      # 触发以来 5日/20日均量比最低值 <= 0.6（出现过明显缩量）
MAX_SLOTS = 5
SLOT_PCT = 0.20

MERGES = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费"}
NON_BOARD_LABELS = {"北交所", "央企"}


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def primary_board_of(info: dict) -> str:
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
    try:
        wl = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}, {}
    names, boards = {}, {}
    if not isinstance(wl, dict):
        return boards, names
    for code, info in wl.items():
        c = str(code).zfill(6)
        if not (len(c) == 6 and c.isdigit() and isinstance(info, dict)):
            continue
        nm = str(info.get("name", "") or "").strip()
        if nm:
            names[c] = nm
        b = primary_board_of(info)
        if b:
            boards[c] = b
    return boards, names


def load_comp(path: str | Path = COMPOSITE_TEMP_DEFAULT) -> dict[str, float]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for d, rec in raw.items():
        if isinstance(rec, dict):
            v = _num(rec.get("comp"))
            if v is not None:
                out[str(d)[:10]] = float(v)
    return out


def _rolling_mean(arr: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=np.float64)
    if len(arr) < w:
        return out
    cs = np.concatenate([[0.0], np.cumsum(np.nan_to_num(arr, nan=0.0))])
    cnt = np.concatenate([[0], np.cumsum(np.isfinite(arr).astype(np.int64))])
    s = cs[w:] - cs[:-w]
    c = cnt[w:] - cnt[:-w]
    out[w - 1:] = np.where(c == w, s / w, np.nan)
    return out


def _shift(arr: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=np.float64)
    if n > 0 and len(arr) > n:
        out[n:] = arr[:-n]
    elif n == 0:
        out[:] = arr
    return out


def _amount_of_row(row: dict, code: str, close: float):
    amt = _num(row.get("amount"))
    if amt is not None and amt > 0:
        return amt
    v = _num(row.get("volume"))
    if v is None or v <= 0:
        return None
    # 2026-12-30：日线缓存成交量统一为「手」（含科创板 688/689），换算成交额一律 ×100。
    return close * v * 100.0


def load_stock_rows(code: str, as_of: str, daily_dir: str | Path = DAILY_DIR_DEFAULT,
                    diagnostics: dict | None = None):
    """读取单只股票截至 as_of 的日线序列（只读 JSON）。"""
    fp = Path(daily_dir) / f"{str(code).zfill(6)}.json"
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return None
    rows = raw.get("rows") or []
    forming = {str(x)[:10] for x in (raw.get("forming") or []) if x}
    if diagnostics is not None and str(as_of)[:10] in forming:
        diagnostics.setdefault("forming_codes", []).append(str(code).zfill(6))
    dates, opens, highs, lows, closes, vols, amounts = [], [], [], [], [], [], []
    for r in rows:
        dt = str(r.get("date", ""))[:10]
        if not dt or dt > str(as_of)[:10]:
            continue
        if dt in forming:
            # 盘中形成根（forming）不得当收盘用；等缓存盘后更新清除 forming 再扫描
            continue
        c = _num(r.get("close"))
        if c is None or c <= 0:
            continue
        o = _num(r.get("open"))
        h = _num(r.get("high"))
        l = _num(r.get("low"))
        v = _num(r.get("volume")) or 0.0
        # 2026-12-30：缓存 volume 统一为「手」（含科创板 688/689；2026-10-22 迁移后即如此），
        # 统一 ×100 换算成股数；旧注释「科创板=股」与缓存真实口径不符，曾使 688 量额少算 100 倍。
        v_shares = v * 100.0
        a = _amount_of_row(r, code, c) or 0.0
        dates.append(dt); opens.append(o if o is not None else c)
        highs.append(h if h is not None else c); lows.append(l if l is not None else c)
        closes.append(c); vols.append(v_shares); amounts.append(a)
    if len(dates) < MIN_HISTORY:
        return None
    if dates[-1] != str(as_of)[:10]:
        return None
    return {
        "dates": dates, "open": np.array(opens, dtype=np.float64),
        "high": np.array(highs, dtype=np.float64), "low": np.array(lows, dtype=np.float64),
        "close": np.array(closes, dtype=np.float64), "volume": np.array(vols, dtype=np.float64),
        "amount": np.array(amounts, dtype=np.float64),
    }


def _stock_arrays(closes, volumes, amounts):
    """计算单只股票的全序列均线/量能/触发条件。"""
    n = len(closes)
    ma5 = _rolling_mean(closes, 5); ma10 = _rolling_mean(closes, 10)
    ma20 = _rolling_mean(closes, 20); ma60 = _rolling_mean(closes, 60)
    vma5 = _rolling_mean(volumes, 5); vma20 = _rolling_mean(volumes, 20); vma3 = _rolling_mean(volumes, 3)
    a20 = _rolling_mean(amounts, 20)
    return ma5, ma10, ma20, ma60, vma5, vma20, vma3, a20


def _triggers_for_stock(closes, volumes, amounts, dates):
    n = len(closes)
    if n < MIN_HISTORY:
        return [], None
    ma5, ma10, ma20, ma60, vma5, vma20, vma3, a20 = _stock_arrays(closes, volumes, amounts)
    ret1 = np.full(n, np.nan)
    ret1[1:] = closes[1:] / closes[:-1] - 1.0
    ret3 = np.full(n, np.nan)
    ret3[3:] = closes[3:] / closes[:-3] - 1.0
    vma20_prev3 = _shift(vma20, 3)
    with np.errstate(invalid="ignore", divide="ignore"):
        vr3 = np.where(vma20_prev3 > 0, vma3 / vma20_prev3, np.nan)
    ret1_s1 = _shift(ret1, 1); ret1_s2 = _shift(ret1, 2)
    maxret3 = np.fmax(np.fmax(ret1, ret1_s1), ret1_s2)
    elig = ((np.arange(n) + 1) >= MIN_HISTORY) & (a20 >= MIN_AMOUNT20)
    trig_mask = (elig & np.isfinite(ret3) & (ret3 >= TRIG_RET3_MIN)
                 & np.isfinite(vr3) & (vr3 >= TRIG_VR3_MIN)
                 & np.isfinite(maxret3) & (maxret3 >= TRIG_MAXRET_MIN)
                 & np.isfinite(ma60) & (closes > ma60))
    ts = np.nonzero(trig_mask)[0]
    kept = []
    last = -10**9
    for t in ts:
        if t - last >= TRIG_LOOKBACK:
            kept.append(int(t)); last = int(t)
    return kept, {
        "ma5": ma5, "ma10": ma10, "ma20": ma20, "ma60": ma60,
        "vma5": vma5, "vma20": vma20, "vma3": vma3, "a20": a20,
        "ret1": ret1, "ret3": ret3, "vr3": vr3, "maxret3": maxret3,
    }


def _spread_at(closes, ma5, ma10, ma20, ma60, idx):
    vals = [ma5[idx], ma10[idx], ma20[idx], ma60[idx]]
    if not all(np.isfinite(v) for v in vals) or closes[idx] <= 0:
        return None
    return (max(vals) - min(vals)) / closes[idx] * 100.0


def build_followup(as_of: str, target_dates: list[str] | None = None,
                   daily_dir: str | Path = DAILY_DIR_DEFAULT,
                   watchlist_path: str | Path = WATCHLIST_DEFAULT,
                   diagnostics: dict | None = None) -> dict[str, Any]:
    """构建截至 as_of 的每日后续股（可一次生成多个 target_dates 的历史快照）。

    返回 {"date": as_of, "universe_n":..., "stocks_by_date": {date: [record,...]}}。
    """
    as_of = str(as_of)[:10]
    targets = sorted(set(str(d)[:10] for d in (target_dates or [as_of])))
    max_date = max(targets)
    if max_date > as_of:
        raise ValueError("target_dates 不能晚于 as_of")
    boards, names = load_watchlist(watchlist_path)
    d = Path(daily_dir)
    stocks_by_date: dict[str, list] = {t: [] for t in targets}
    universe = 0
    trig_by_date: dict[str, int] = {t: 0 for t in targets}
    for fp in sorted(d.glob("*.json")):
        code = fp.stem
        if not (len(code) == 6 and code.isdigit() and code.startswith(ALLOWED_PREFIXES)):
            continue
        data = load_stock_rows(code, as_of, daily_dir, diagnostics=diagnostics)
        if data is None:
            continue
        dates = data["dates"]; closes = data["close"]; vols = data["volume"]; amounts = data["amount"]
        if closes[-1] <= 0:
            continue
        idx_map = {dt: i for i, dt in enumerate(dates)}
        n = len(closes)
        kept, arr = _triggers_for_stock(closes, vols, amounts, dates)
        if arr is None:
            continue
        universe += 1
        for td in targets:
            if td in idx_map:
                T = idx_map[td]
                if T in kept:
                    trig_by_date[td] += 1
                # 活跃池：T0 <= T-lag 且 T-T0 <= POOL_LEN；多触发取最近一次
                active = [t0 for t0 in kept if POOL_START_LAG <= T - t0 <= POOL_LEN]
                if not active:
                    continue
                T0 = active[-1]
                ma5, ma10, ma20, ma60 = arr["ma5"], arr["ma10"], arr["ma20"], arr["ma60"]
                vma5, vma20 = arr["vma5"], arr["vma20"]
                c = float(closes[T])
                if not (np.isfinite(ma5[T]) and np.isfinite(ma10[T]) and np.isfinite(ma20[T]) and np.isfinite(ma60[T])):
                    continue
                peak = float(np.max(closes[T0:T0 + 3])) if T0 + 3 <= n else float(np.max(closes[T0:min(T0 + 3, n)]))
                dd = (c / peak - 1.0) * 100.0 if peak > 0 else None
                # 触发前 5 日 MA 粘合最小值
                sp = []
                for ii in range(max(0, T0 - 5), T0):
                    s = _spread_at(closes, ma5, ma10, ma20, ma60, ii)
                    if s is not None:
                        sp.append(s)
                pre_spread_min5 = min(sp) if sp else None
                v520 = float(vma5[T] / vma20[T]) if (np.isfinite(vma5[T]) and vma20[T] > 0) else None
                ma5_prev = float(ma5[T - 1]) if T >= 1 and np.isfinite(ma5[T - 1]) else None
                ma5_rising = bool(ma5_prev is not None and ma5[T] >= ma5_prev)
                root = bool(c > ma5[T] and c > ma10[T] and c > ma60[T]
                            and ma5_rising
                            and v520 is not None and v520 <= 1.0)
                qual = bool(pre_spread_min5 is not None and pre_spread_min5 <= PRE_SPREAD_MAX_PCT
                            and dd is not None and DD_MIN_PCT <= dd <= DD_MAX_PCT)
                # 2026-12-29 v0.2 量能细化过滤：
                #   act_ratio = mean(amount[T0..min(T,T0+9)]) / mean(amount[T0-20..T0-1])
                #   vol_min_v520 = min(vma5/vma20 over T0..T)  → 需 <= VOL_MIN_V520_MAX（缩量）
                act_ratio = None
                try:
                    if T0 >= 20 and T0 < n:
                        base_amt = float(np.mean(amounts[T0 - 20:T0]))
                        act_end = min(T, T0 + 9)
                        act_amt = float(np.mean(amounts[T0:act_end + 1]))
                        if base_amt > 0 and np.isfinite(act_amt):
                            act_ratio = act_amt / base_amt
                except Exception:
                    act_ratio = None
                vol_min_v520 = None
                try:
                    with np.errstate(invalid="ignore", divide="ignore"):
                        seg = np.zeros(T - T0 + 1, dtype=float)
                        ok_seg = (vma20[T0:T + 1] > 0) & np.isfinite(vma5[T0:T + 1]) & np.isfinite(vma20[T0:T + 1])
                        seg[ok_seg] = vma5[T0:T + 1][ok_seg] / vma20[T0:T + 1][ok_seg]
                        if ok_seg.any():
                            vol_min_v520 = float(np.min(seg[ok_seg]))
                except Exception:
                    vol_min_v520 = None
                vol_ok = bool(act_ratio is not None and act_ratio >= VOL_ACT_MIN_RATIO
                              and vol_min_v520 is not None and vol_min_v520 <= VOL_MIN_V520_MAX)
                buy_signal = bool(root and qual and vol_ok)
                ret1 = arr["ret1"][T]
                v1_20 = float(vols[T] / vma20[T]) if (np.isfinite(vma20[T]) and vma20[T] > 0) else None
                # 后续表现（仅供历史复盘展示）
                fwd = {}
                for h in (5, 10, 20):
                    fwd[f"fwd{h}_pct"] = (float(closes[T + h] / closes[T] - 1.0) * 100.0
                                          if T + h < n else None)
                if c < ma10[T]:
                    status = "破MA10"
                elif buy_signal:
                    status = "买点触发"
                elif root:
                    status = "站上MA5/10(待质量)"
                elif c > ma5[T]:
                    status = "站上MA5"
                else:
                    status = "回踩中"
                rec = {
                    "code": code, "name": names.get(code, ""), "board": boards.get(code, ""),
                    "trigger_date": dates[T0], "days_since_trig": int(T - T0),
                    "close": round(c, 3),
                    "ret1_pct": round(float(ret1) * 100.0, 2) if np.isfinite(ret1) else None,
                    "dd_from_peak_pct": round(dd, 2) if dd is not None else None,
                    "pre_spread_min5_pct": round(pre_spread_min5, 2) if pre_spread_min5 is not None else None,
                    "trig_ret3_pct": round(float(arr["ret3"][T0]) * 100.0, 2) if np.isfinite(arr["ret3"][T0]) else None,
                    "trig_vr3": round(float(arr["vr3"][T0]), 2) if np.isfinite(arr["vr3"][T0]) else None,
                    "trig_maxret_pct": round(float(arr["maxret3"][T0]) * 100.0, 2) if np.isfinite(arr["maxret3"][T0]) else None,
                    "buy_v520": round(v520, 3) if v520 is not None else None,
                    "buy_v1_20": round(v1_20, 3) if v1_20 is not None else None,
                    "act_ratio": round(act_ratio, 3) if act_ratio is not None else None,
                    "vol_min_v520": round(vol_min_v520, 3) if vol_min_v520 is not None else None,
                    "vol_ok": bool(vol_ok),
                    "ma5_rising": bool(ma5_rising),
                    "ma5": round(float(ma5[T]), 3), "ma10": round(float(ma10[T]), 3),
                    "ma20": round(float(ma20[T]), 3), "ma60": round(float(ma60[T]), 3),
                    "root_signal": root, "quality_ok": qual, "buy_signal": buy_signal,
                    "status": status,
                    **{k: (round(v, 2) if v is not None else None) for k, v in fwd.items()},
                }
                stocks_by_date[td].append(rec)
    # 排序：按触发时间从新到旧（days_since_trig 越小越新；同一天按代码），
    # 不再按买点/粘合度把历史日期打散。
    for td in targets:
        stocks_by_date[td].sort(key=lambda r: (int(r["days_since_trig"]), r["code"]))
    forming_codes = sorted(set((diagnostics or {}).get("forming_codes") or []))
    if diagnostics is not None:
        diagnostics["forming_codes"] = forming_codes
        diagnostics["not_ready"] = bool(forming_codes)
    return {"as_of": as_of, "universe_n": universe, "stocks_by_date": stocks_by_date,
            "triggers_by_date": trig_by_date,
            "input_ready": not bool(forming_codes),
            "forming_codes": forming_codes}


def diagnose_buy_point(rec: dict, comp_ok=None) -> dict:
    """2026-12-29：买点判定 + 未满足原因（供 UI 标注；不改变原记录信号含义）。

    买点（T 日收盘判、T+1 开盘买）= 根信号(root_signal) 且 质量过滤(quality_ok)；
    另需综合情绪闸门 comp>=45（comp_ok）才可开仓。返回补充字段：
      buy_qualified / buy_fail_reasons / buy_status / buy_note
    buy_status: ready(可买) / comp_blocked(仅情绪未过) / ready_unknown_comp / not_ready
    """
    r = dict(rec) if isinstance(rec, dict) else {}
    root_ok = bool(r.get("root_signal"))
    qual_ok = bool(r.get("quality_ok"))
    reasons: list[str] = []
    if not root_ok:
        c = _num(r.get("close")); ma5 = _num(r.get("ma5"))
        ma10 = _num(r.get("ma10")); ma60 = _num(r.get("ma60"))
        v520 = _num(r.get("buy_v520"))
        if None in (c, ma5, ma10, ma60):
            reasons.append("均线/收盘数据缺失，无法判定")
        else:
            if c <= ma5:
                reasons.append(f"收盘 {c:.2f} ≤ MA5 {ma5:.2f}（未站上5日线）")
            if c <= ma10:
                reasons.append(f"收盘 {c:.2f} ≤ MA10 {ma10:.2f}（未站上10日线）")
            if c <= ma60:
                reasons.append(f"收盘 {c:.2f} ≤ MA60 {ma60:.2f}（未在60日线上方）")
            if v520 is not None and v520 > 1.0:
                reasons.append(f"未缩量：5日/20日均量比 {v520:.2f} > 1.0")
            if not reasons:
                reasons.append("MA5 未较昨日抬升")
    if not qual_ok:
        sp = _num(r.get("pre_spread_min5_pct"))
        dd = _num(r.get("dd_from_peak_pct"))
        if sp is None or dd is None:
            reasons.append("质量数据缺失（MA粘合/回撤）")
        else:
            if sp > PRE_SPREAD_MAX_PCT:
                reasons.append(f"前期MA粘合 {sp:.2f}% > {PRE_SPREAD_MAX_PCT:g}%")
            if dd > DD_MAX_PCT:
                reasons.append(f"回撤 {dd:.2f}% > {DD_MAX_PCT:g}%（回踩不充分，需 {DD_MIN_PCT:g}%~{DD_MAX_PCT:g}%）")
            if dd < DD_MIN_PCT:
                reasons.append(f"回撤 {dd:.2f}% < {DD_MIN_PCT:g}%（回撤过深）")
    # 2026-12-29 v0.2 量能过滤（旧归档缺字段时不追溯判错）
    has_vol = ("act_ratio" in r) or ("vol_min_v520" in r) or ("vol_ok" in r)
    vol_ok_now = True
    if has_vol:
        act = _num(r.get("act_ratio"))
        vmin = _num(r.get("vol_min_v520"))
        if act is None or act < VOL_ACT_MIN_RATIO:
            vol_ok_now = False
            if act is None:
                reasons.append("持续放量数据缺失（act_ratio）")
            else:
                reasons.append(f"持续放量不足：act_ratio {act:.2f} < {VOL_ACT_MIN_RATIO:g}")
        if vmin is None or vmin > VOL_MIN_V520_MAX:
            vol_ok_now = False
            if vmin is None:
                reasons.append("缩量数据缺失（vol_min_v520）")
            else:
                reasons.append(f"缩量不充分：触发以来最低5/20日均量比 {vmin:.2f} > {VOL_MIN_V520_MAX:g}")
    if "buy_signal" in r:
        buy_qualified = bool(r.get("buy_signal"))
    else:
        buy_qualified = bool(root_ok and qual_ok and vol_ok_now)
    cok = None if r.get("comp") is None and comp_ok is None else comp_ok
    if buy_qualified:
        reasons = []
        if cok is True:
            status = "ready"
            if COMP_GATE_ENABLED:
                note = "已满足买点（comp≥%g，可买）" % COMP_ENTRY_MIN
            else:
                note = "已满足买点（情绪闸门已临时关闭，可买）"
        elif cok is False:
            status = "comp_blocked"
            note = ("已满足买点·仅综合情绪 comp<%g 未过（其余条件全部满足，comp≥%g 才可买）"
                    % (COMP_ENTRY_MIN, COMP_ENTRY_MIN))
        else:
            status, note = "ready_unknown_comp", "已满足买点（comp 状态未知）"
    else:
        status = "not_ready"
        note = ("未满足买点：" + "；".join(reasons)) if reasons else "未满足买点"
    # 2026-12-29 owner：按最新质量计算「距离买点」——满足条件数越多、质量缺口越小越靠前
    checks = []  # [(passed, normalized_gap)]
    c = _num(r.get("close")); ma5 = _num(r.get("ma5"))
    ma10 = _num(r.get("ma10")); ma60 = _num(r.get("ma60"))
    def _check_gt(a, b, denom):
        if a is None or b is None:
            return None
        ok = a > b
        gap = 0.0 if ok else min(1.0, abs(b - a) / max(abs(denom or b or 1.0), 1e-9))
        return (ok, gap)
    for got in (_check_gt(c, ma5, ma5), _check_gt(c, ma10, ma10), _check_gt(c, ma60, ma60)):
        if got is not None:
            checks.append(got)
    rising = r.get("ma5_rising")
    if rising is None:
        if root_ok:
            rising = True
        elif all(x[0] for x in checks[:3]) and _num(r.get("buy_v520")) is not None and float(r.get("buy_v520")) <= 1.0:
            rising = False
    if rising is not None:
        checks.append((bool(rising), 0.0 if rising else 1.0))
    v520 = _num(r.get("buy_v520"))
    if v520 is not None:
        checks.append((v520 <= 1.0, 0.0 if v520 <= 1.0 else min(1.0, (v520 - 1.0))))
    sp = _num(r.get("pre_spread_min5_pct"))
    if sp is not None:
        checks.append((sp <= PRE_SPREAD_MAX_PCT, 0.0 if sp <= PRE_SPREAD_MAX_PCT else min(1.0, (sp - PRE_SPREAD_MAX_PCT) / PRE_SPREAD_MAX_PCT)))
    dd = _num(r.get("dd_from_peak_pct"))
    if dd is not None:
        in_band = DD_MIN_PCT <= dd <= DD_MAX_PCT
        if in_band:
            dd_gap = 0.0
        elif dd > DD_MAX_PCT:
            dd_gap = min(1.0, (dd - DD_MAX_PCT) / 8.0)
        else:
            dd_gap = min(1.0, (DD_MIN_PCT - dd) / 25.0)
        checks.append((in_band, dd_gap))
    act = _num(r.get("act_ratio"))
    if act is not None:
        checks.append((act >= VOL_ACT_MIN_RATIO, 0.0 if act >= VOL_ACT_MIN_RATIO else min(1.0, (VOL_ACT_MIN_RATIO - act) / VOL_ACT_MIN_RATIO)))
    vmin = _num(r.get("vol_min_v520"))
    if vmin is not None:
        checks.append((vmin <= VOL_MIN_V520_MAX, 0.0 if vmin <= VOL_MIN_V520_MAX else min(1.0, (vmin - VOL_MIN_V520_MAX) / VOL_MIN_V520_MAX)))
    buy_met = sum(1 for ok, _ in checks if ok)
    buy_total = len(checks)
    buy_gap = round(sum(g for _, g in checks) / buy_total, 4) if buy_total else 9.0
    r["buy_met"] = int(buy_met)
    r["buy_total"] = int(buy_total)
    r["buy_gap"] = float(buy_gap)
    r["buy_proximity"] = round(buy_met / buy_total, 4) if buy_total else 0.0
    r["buy_qualified"] = bool(buy_qualified)
    r["buy_fail_reasons"] = [] if buy_qualified else reasons
    r["buy_status"] = status
    r["buy_note"] = note
    return r


def comp_gate_ok(comp: float | None) -> bool:
    """情绪闸门是否放行：开关关闭时恒放行（前向验证），开启时需 comp>=COMP_ENTRY_MIN。"""
    if not COMP_GATE_ENABLED:
        return True
    return comp is not None and comp >= COMP_ENTRY_MIN


def make_followup_payload(date: str, stocks: list, comp: float | None = None,
                          universe_n: int = 0, trigger_n_today: int = 0) -> dict:
    comp_ok = comp_gate_ok(comp)
    cok = bool(comp_ok) if (comp is not None or not COMP_GATE_ENABLED) else None
    stocks_out = [diagnose_buy_point(s, cok) for s in (stocks or [])]
    n_sig = sum(1 for s in stocks_out if s.get("buy_qualified"))
    n_ready = sum(1 for s in stocks_out if s.get("buy_status") == "ready")
    n_blocked = sum(1 for s in stocks_out if s.get("buy_status") == "comp_blocked")
    if not COMP_GATE_ENABLED:
        gate_txt = "情绪闸门已临时关闭（前向验证：comp<45 也可开仓）"
    else:
        gate_txt = ("comp>=45 允许新开仓" if comp_ok else
                    ("comp<45 暂停新开仓（仅观察）" if comp is not None else "comp 缺失，暂停新开仓"))
    return {
        "schema": "main-wave-followup.v1",
        "version": VERSION,
        "date": str(date)[:10],
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "comp": comp,
        "comp_ok": bool(comp_ok),
        "comp_gate_enabled": bool(COMP_GATE_ENABLED),
        "gate": gate_txt,
        "universe_n": int(universe_n),
        "trigger_n_today": int(trigger_n_today),
        "pool_stocks": len(stocks_out),
        "signal_n": n_sig,
        "buy_ready_n": n_ready,
        "comp_blocked_n": n_blocked,
        "stocks": stocks_out,
    }


def run_scan(as_of: str, daily_dir: str | Path = DAILY_DIR_DEFAULT,
             watchlist_path: str | Path = WATCHLIST_DEFAULT,
             comp_path: str | Path = COMPOSITE_TEMP_DEFAULT) -> dict:
    """收盘后扫描单日：返回 followup payload + signals（供 GM 实盘/模拟盘使用）。"""
    as_of = str(as_of)[:10]
    input_diag: dict = {}
    fix = build_followup(as_of, [as_of], daily_dir=daily_dir, watchlist_path=watchlist_path,
                         diagnostics=input_diag)
    if input_diag.get("not_ready") or fix.get("input_ready") is False:
        # F5：当日存在 forming 未清除 → 明确 not_ready，拒绝用残缺截面冒充终值
        fc = sorted(set(input_diag.get("forming_codes") or fix.get("forming_codes") or []))
        return {
            "version": VERSION, "as_of": as_of,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "status": "not_ready", "input_ready": False,
            "input_status": "not_ready_forming", "forming_codes": fc,
            "error": "forming_not_cleared",
            "universe_n": int(fix.get("universe_n") or 0),
            "comp": None, "comp_ok": False,
            "comp_gate_enabled": bool(COMP_GATE_ENABLED),
            "gate": "当日 forming 未清除，暂停信号",
            "diagnostics": {"not_ready": True, "reason": "forming_not_cleared",
                            "forming_codes": fc, "universe_n": int(fix.get("universe_n") or 0)},
            "signals": [],
            "followup": make_followup_payload(as_of, [], comp=None, universe_n=0, trigger_n_today=0),
        }
    if int(fix.get("universe_n") or 0) < 3000:
        # 日线缓存未更新到 as_of / 覆盖严重不足：不得当成“无信号”，由调用方按 stale 重试
        return {
            "version": VERSION, "as_of": "", "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "error": "cache_stale_or_universe_too_small",
            "input_ready": False, "input_status": "cache_stale",
            "universe_n": int(fix.get("universe_n") or 0),
            "comp": None, "comp_ok": False,
            "comp_gate_enabled": bool(COMP_GATE_ENABLED),
            "gate": "日线缓存未更新/覆盖不足，暂停信号",
            "entry": ("t+1 开盘价买入（T日收盘信号；comp>=45 才允许）" if COMP_GATE_ENABLED
                      else "t+1 开盘价买入（T日收盘信号；情绪闸门已临时关闭，comp<45 也开仓）"),
            "exit_rule": ("收盘跌破 MA10 → 次日开盘卖；comp<45 → 次日开盘清仓" if COMP_GATE_ENABLED
                          else "收盘跌破 MA10 → 次日开盘卖（情绪闸门已临时关闭，不再按 comp<45 清仓）"),
            "diagnostics": {"universe_n": int(fix.get("universe_n") or 0), "trigger_n_today": 0,
                            "pool_n": 0, "root_n": 0, "quality_n": 0, "signal_n": 0},
            "signals": [],
            "followup": make_followup_payload(as_of, [], comp=None, universe_n=0, trigger_n_today=0),
        }
    comp_map = load_comp(comp_path)
    comp = comp_map.get(as_of)
    stocks = fix["stocks_by_date"].get(as_of, [])
    payload = make_followup_payload(as_of, stocks, comp=comp,
                                    universe_n=fix["universe_n"],
                                    trigger_n_today=fix["triggers_by_date"].get(as_of, 0))
    comp_ok = payload["comp_ok"]
    signals = []
    if comp_ok:
        for s in stocks:
            if s.get("buy_signal"):
                signals.append({
                    **s,
                    "reason": "放量突破回踩后站上MA5/10+MA粘合+缩量",
                    "buy_rule": "T+1 开盘限价(现价*1.02)买入",
                })
    out = {
        "version": VERSION, "as_of": as_of,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "input_ready": True, "input_status": "ready",
        "forming_codes": list(input_diag.get("forming_codes") or []),
        "comp": comp, "comp_ok": bool(comp_ok),
        "comp_gate_enabled": bool(COMP_GATE_ENABLED),
        "gate": payload["gate"],
        "entry": ("t+1 开盘价买入（T日收盘信号；comp>=45 才允许）" if COMP_GATE_ENABLED
                  else "t+1 开盘价买入（T日收盘信号；情绪闸门已临时关闭，comp<45 也开仓）"),
        "exit_rule": ("收盘跌破 MA10 → 次日开盘卖；comp<45 → 次日开盘清仓" if COMP_GATE_ENABLED
                      else "收盘跌破 MA10 → 次日开盘卖（情绪闸门已临时关闭，不再按 comp<45 清仓）"),
        "diagnostics": {
            "universe_n": fix["universe_n"], "trigger_n_today": fix["triggers_by_date"].get(as_of, 0),
            "pool_n": payload["pool_stocks"], "root_n": sum(1 for s in stocks if s.get("root_signal")),
            "quality_n": sum(1 for s in stocks if s.get("quality_ok")),
            "signal_n": len(signals),
        },
        "signals": signals,
        "followup": payload,
    }
    return out


def should_exit_ma10(closes: list[float]) -> bool:
    """收盘跌破 MA10：最新收盘 < 最近 10 个收盘均值。"""
    if not closes or len(closes) < 10:
        return False
    return float(closes[-1]) < float(sum(closes[-10:]) / 10.0)


def latest_complete_date(daily_dir: str | Path = DAILY_DIR_DEFAULT, min_coverage: int = 3000,
                         sample_n: int = 120) -> str | None:
    """用抽样文件判断日线缓存里最近一个“广泛可用”的交易日（避免把盘中形成根当收盘）。"""
    d = Path(daily_dir)
    counts: dict[str, int] = {}
    files = sorted(d.glob("*.json"))
    if not files:
        return None
    step = max(1, len(files) // sample_n)
    for fp in files[::step]:
        code = fp.stem
        if not (len(code) == 6 and code.isdigit() and code.startswith(ALLOWED_PREFIXES)):
            continue
        try:
            rows = (json.loads(fp.read_text(encoding="utf-8")).get("rows") or [])
        except Exception:
            continue
        if not rows:
            continue
        dt = str(rows[-1].get("date", ""))[:10]
        if dt:
            counts[dt] = counts.get(dt, 0) + 1
    if not counts:
        return None
    cand = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    # 若最新日期覆盖率不到半数抽样，退回上一个日期
    total = sum(counts.values())
    for dt, n in sorted(counts.items(), reverse=True):
        if n >= max(20, total * 0.5):
            return dt
    return cand[0][0]


__all__ = [
    "VERSION", "MAX_SLOTS", "SLOT_PCT", "COMP_ENTRY_MIN", "POOL_LEN", "TRIG_LOOKBACK",
    "load_watchlist", "load_comp", "load_stock_rows", "build_followup",
    "diagnose_buy_point",
    "make_followup_payload", "run_scan", "should_exit_ma10", "latest_complete_date",
]
