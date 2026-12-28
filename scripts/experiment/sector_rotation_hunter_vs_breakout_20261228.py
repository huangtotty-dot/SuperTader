# -*- coding: utf-8 -*-
"""对比：图一（选股猎手概念平均分 Top5） vs s_breakout2 Top5，同一套板块轮动策略规则。
样本：2026-04-01..2026-12-28，生产 daily_kline（2023-09 起 800 根）+ 当前主板块映射 + composite_temp。
只读生产数据，输出写到 t_io/validation/sector_rotation_hunter_vs_sbreakout_20261228/。
"""
from __future__ import annotations
import glob
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE))
from strategies import sector_rotation_ma5 as S  # noqa: E402
CFG = S.DEFAULT_CONFIG

OUT = BASE / "t_io" / "validation" / "sector_rotation_hunter_vs_sbreakout_20261228"
OUT.mkdir(parents=True, exist_ok=True)
START = "2026-04-01"
END = "2026-12-28"
INITIAL = 500_000.0
FEE_BUY = 0.0000954
FEE_SELL = 0.0005954
SLIP = 0.001
MAX_SLOTS = 5
SLOT_PCT = 0.20
MAX_PER_BOARD = 4


def log(*a):
    print(*a, flush=True)


def load_hunter_top(dates_set):
    raw = json.loads((BASE / "stock_hunter" / "history" / "daily_summary.json").read_text(encoding="utf-8"))
    out = {}
    for k, rows in raw.items():
        if len(k) != 8:
            continue
        d = f"{k[:4]}-{k[4:6]}-{k[6:]}"
        if d not in dates_set:
            continue
        vals = []
        for r in rows or []:
            b = str(r.get("板块") or "").strip()
            try:
                avg = float(r.get("平均分"))
            except (TypeError, ValueError):
                continue
            if b and math.isfinite(avg):
                vals.append((b, avg))
        # 同板块去重保留最高
        best = {}
        for b, avg in vals:
            if b not in best or avg > best[b]:
                best[b] = avg
        ranked = sorted(best.items(), key=lambda x: (-x[1], x[0]))
        if ranked:
            out[d] = ranked
    return out


def build_panel():
    bmap, names = S.load_watchlist()
    codes_all = sorted(set(bmap))
    codes = [c for c in codes_all if c.startswith(S.ALLOWED_CODE_PREFIXES)]
    cal_rows = json.loads((BASE / "t_io" / "cache" / "daily_kline" / "000001.json").read_text(encoding="utf-8"))["rows"]
    calendar = [str(r["date"])[:10] for r in cal_rows if r.get("date")]
    calendar = sorted(set(calendar))
    di = {d: i for i, d in enumerate(calendar)}
    T = len(calendar)
    N = len(codes)
    ci = {c: i for i, c in enumerate(codes)}
    close = np.full((N, T), np.nan, dtype=np.float32)
    open_ = np.full((N, T), np.nan, dtype=np.float32)
    amount = np.full((N, T), np.nan, dtype=np.float32)
    has_bar = np.zeros((N, T), dtype=bool)
    kline_dir = BASE / "t_io" / "cache" / "daily_kline"
    n_read = 0
    for code in codes:
        fp = kline_dir / f"{code}.json"
        if not fp.exists():
            continue
        try:
            rows = json.loads(fp.read_text(encoding="utf-8")).get("rows") or []
        except Exception:
            continue
        i = ci[code]
        scale = 1.0 if code.startswith(("688", "689")) else 100.0
        for r in rows:
            d = str(r.get("date") or "")[:10]
            j = di.get(d)
            if j is None:
                continue
            o = S._num(r.get("open"))
            c = S._num(r.get("close"))
            if c is None or c <= 0:
                continue
            a = S._num(r.get("amount"))
            if a is None or a <= 0:
                v = S._num(r.get("volume"))
                a = c * v * scale if v is not None and v > 0 else np.nan
            open_[i, j] = o if o is not None and o > 0 else np.nan
            close[i, j] = c
            amount[i, j] = a
            has_bar[i, j] = True
        n_read += 1
    log("panel built stocks", n_read, "calendar", T, calendar[0], calendar[-1])
    board_series = pd.Series(bmap).reindex(codes)
    return {
        "codes": codes, "calendar": calendar, "di": di, "ci": ci,
        "close": close, "open": open_, "amount": amount, "has_bar": has_bar,
        "board_map": bmap, "names": names, "board_series": board_series,
    }


def compute_roll(panel):
    calendar = panel["calendar"]
    codes = panel["codes"]
    close = pd.DataFrame(panel["close"].T, index=calendar, columns=codes)
    open_ = pd.DataFrame(panel["open"].T, index=calendar, columns=codes)
    amount = pd.DataFrame(panel["amount"].T, index=calendar, columns=codes)
    has_bar = pd.DataFrame(panel["has_bar"].T, index=calendar, columns=codes)
    c = close.ffill()
    ma5 = c.rolling(5, min_periods=5).mean()
    ma20 = c.rolling(20, min_periods=20).mean()
    ret1 = (c / c.shift(1) - 1.0) * 100.0
    ret5 = (c / c.shift(5) - 1.0) * 100.0
    ret20 = (c / c.shift(20) - 1.0) * 100.0
    ret60 = (c / c.shift(60) - 1.0) * 100.0
    hi60 = c.rolling(60, min_periods=1).max()
    dd60 = (c / hi60 - 1.0) * 100.0
    vol20 = c.pct_change().rolling(20, min_periods=15).std(ddof=1) * math.sqrt(252.0) * 100.0
    reclaim = (c > ma5) & (c.shift(1) < ma5.shift(1))
    above_ma5 = c > ma5
    above_ma20 = c > ma20
    below = (c < ma5) & has_bar
    streak = np.zeros((len(calendar), len(codes)), dtype=np.int16)
    bv = below.to_numpy(dtype=bool)
    st = np.zeros(len(codes), dtype=np.int16)
    for t in range(len(calendar)):
        st = np.where(bv[t], st + 1, 0)
        streak[t] = st
    below_prev = pd.DataFrame(np.vstack([np.zeros((1, len(codes)), dtype=np.int16), streak[:-1]]),
                              index=calendar, columns=codes)
    hist_count = has_bar.cumsum()
    log("roll features ready")
    return {
        "close_ff": c, "ma5": ma5, "ma20": ma20,
        "ret1": ret1, "ret5": ret5, "ret20": ret20, "ret60": ret60,
        "dd60": dd60, "vol20": vol20, "reclaim": reclaim,
        "above_ma5": above_ma5, "above_ma20": above_ma20,
        "below_prev": below_prev, "hist_count": hist_count,
        "close_raw": close, "open_raw": open_, "amount": amount, "has_bar": has_bar,
    }


def date_features(panel, roll, date):
    idx = panel["di"][date]
    has = roll["has_bar"].loc[date].to_numpy(bool)
    hc = roll["hist_count"].loc[date].to_numpy()
    cr = roll["close_raw"].loc[date].to_numpy()
    mask = has & (hc >= S.MIN_HISTORY_BARS) & np.isfinite(cr) & (cr > 0)
    codes = np.asarray(panel["codes"])[mask]
    if len(codes) == 0:
        return pd.DataFrame()
    df = pd.DataFrame({
        "code": codes,
        "board": panel["board_series"].reindex(codes).to_numpy(),
        "close": cr[mask],
        "open": roll["open_raw"].loc[date].to_numpy()[mask],
        "ret1": roll["ret1"].loc[date].to_numpy()[mask],
        "ret5": roll["ret5"].loc[date].to_numpy()[mask],
        "ret20": roll["ret20"].loc[date].to_numpy()[mask],
        "ret60": roll["ret60"].loc[date].to_numpy()[mask],
        "above_ma5": roll["above_ma5"].loc[date].to_numpy()[mask],
        "above_ma20": roll["above_ma20"].loc[date].to_numpy()[mask],
        "reclaim": roll["reclaim"].loc[date].to_numpy()[mask],
        "below_streak_prev": roll["below_prev"].loc[date].to_numpy()[mask].astype(int),
        "dd60": roll["dd60"].loc[date].to_numpy()[mask],
        "vol20": roll["vol20"].loc[date].to_numpy()[mask],
        "amount": roll["amount"].loc[date].to_numpy()[mask],
        "ma5": roll["ma5"].loc[date].to_numpy()[mask],
    })
    df = df[df["board"].notna() & (df["board"].astype(str).str.len() > 0)].copy()
    return df


def board_stats_and_scores(df):
    b = df.groupby("board").agg(
        n=("close", "size"),
        b_ret1=("ret1", "mean"),
        b_ret20=("ret20", "mean"),
        b_pct5=("above_ma5", "mean"),
        b_pct20=("above_ma20", "mean"),
        b_reclaim_frac=("reclaim", "mean"),
    )
    b["b_pct5"] *= 100.0
    b["b_pct20"] *= 100.0
    b["b_reclaim_frac"] *= 100.0
    el = b[(b["n"] >= CFG.board_min_members) & (~b.index.isin(CFG.exclude_boards))].copy()
    if not el.empty:
        r1 = el["b_ret1"].rank(pct=True)
        r5 = el["b_pct5"].rank(pct=True)
        r20 = el["b_pct20"].rank(pct=True)
        rr20 = el["b_ret20"].rank(pct=True)
        rrec = el["b_reclaim_frac"].rank(pct=True)
        el["s_breakout2"] = 0.35 * r1 + 0.25 * (r5 - r20) + 0.20 * (1.0 - rr20) + 0.20 * rrec
        el = el.reset_index()
        el = el.sort_values(["s_breakout2", "board"], ascending=[False, True]).reset_index(drop=True)
        el["board_rank"] = np.arange(1, len(el) + 1)
    return b, el


def gen_candidates(df, bstats, ranks, top_rank, cfg):
    mkt = float(df["ret1"].mean()) if len(df) else None
    sub = df[df["reclaim"] & df["board"].isin(list(top_rank))].copy()
    if sub.empty:
        return pd.DataFrame(), mkt
    sub["b_ret1"] = sub["board"].map(bstats["b_ret1"])
    sub["b_n"] = sub["board"].map(bstats["n"])
    sub = sub[
        (sub["below_streak_prev"] >= cfg.launch_below_days)
        & (sub["dd60"] <= cfg.launch_dd60_pct)
        & (sub["ret1"] >= cfg.trigger_ret1_pct)
    ]
    if cfg.board_trigger_rel:
        sub = sub[sub["b_ret1"] >= (mkt if mkt is not None else 1e9)]
    else:
        sub = sub[sub["b_ret1"] >= cfg.trigger_board_ret1_pct]
    sub = sub[sub["ret1"] >= cfg.strong_ret1_pct]
    sub = sub[sub["rank_ret1"] > 1]
    sub = sub[(sub["pct_ret60"] >= cfg.weak_ret60_pct) & (sub["pct_ret20"] >= cfg.weak_ret20_pct)]
    if cfg.avoid_large_amount:
        sub = sub[~((sub["pct_amt"] <= cfg.large_amount_pct))]
    if sub.empty:
        return pd.DataFrame(), mkt
    sub["board_rank"] = sub["board"].map(lambda x: top_rank[x][0])
    sub["board_score"] = sub["board"].map(lambda x: top_rank[x][1])
    return sub, mkt


def generate_for_date(df, top_scores, comp, names):
    """top_scores: [(board, score), ...] 已按名次排序前 5；返回信号列表。"""
    if df.empty:
        return [], {"mkt_ret1": None}
    bstats, _ = board_stats_and_scores(df)
    top_rank = {b: (i + 1, float(s)) for i, (b, s) in enumerate(top_scores[:CFG.top_n_boards])}
    # 板块内排名
    ranks = {
        "rank_ret1": df.groupby("board")["ret1"].rank(method="min", ascending=False),
        "pct_ret20": df.groupby("board")["ret20"].rank(pct=True, ascending=False, method="average"),
        "pct_ret60": df.groupby("board")["ret60"].rank(pct=True, ascending=False, method="average"),
        "pct_amt": df.groupby("board")["amount"].rank(pct=True, ascending=False, method="average"),
    }
    df = df.copy()
    for k, v in ranks.items():
        df[k] = v.to_numpy()
    eff = S.config_for_sentiment(comp, CFG)
    weak_paused = bool(CFG.sentiment_weak_no_entry and comp is not None and float(comp) < float(CFG.sentiment_stable_min))
    mkt_ret1 = float(df["ret1"].mean())
    sig_list = []
    diag = {"mkt_ret1": round(mkt_ret1, 2), "weak_paused": weak_paused}
    if weak_paused:
        # 防御子策略（与板块排名无关，两臂相同）
        core_codes = set(str(c).zfill(6) for c in CFG.weak_defense_core_codes)
        d = df[df["code"].isin(core_codes) & df["reclaim"]].copy()
        d = d[d["ret1"].notna()]
        if not d.empty:
            d["_vol"] = d["vol20"].apply(lambda x: float(x) if S._num(x) is not None else 1e9)
            d = d.sort_values(["_vol", "ret1", "code"], ascending=[True, False, True])
            r = d.iloc[0]
            sig_list.append({
                "code": str(r["code"]), "name": names.get(str(r["code"]), ""),
                "board": str(r["board"]), "board_rank": 1, "board_score": None,
                "close": round(float(r["close"]), 3), "ret1": round(float(r["ret1"]), 2),
                "strategy": "defense_weak", "defense": True,
                "relaxed_only": False, "core": False,
                "signal_date": None,
            })
        diag["defense_signals"] = len(sig_list)
        return sig_list, diag

    res_eff, _ = gen_candidates(df, bstats, ranks, top_rank, eff)
    if eff != CFG:
        res_strict, _ = gen_candidates(df, bstats, ranks, top_rank, CFG)
        strict_codes = set(str(c) for c in res_strict["code"]) if not res_strict.empty else set()
        kept = []
        for _, r in res_eff.iterrows():
            code = str(r["code"])
            relaxed_only = code not in strict_codes
            if relaxed_only and bool(CFG.sentiment_relax_require_mkt_up):
                if mkt_ret1 is None or float(mkt_ret1) <= float(CFG.sentiment_relax_mkt_min):
                    continue
            p60 = float(r["pct_ret60"]) if S._num(r["pct_ret60"]) is not None else None
            p20 = float(r["pct_ret20"]) if S._num(r["pct_ret20"]) is not None else None
            core = bool(p60 is not None and p20 is not None
                        and p60 >= float(CFG.weak_ret60_pct) and p20 >= float(CFG.weak_ret20_pct))
            rec = r.to_dict()
            rec.update({"name": names.get(code, ""), "strategy": "main", "defense": False,
                        "relaxed_only": relaxed_only, "core": core})
            kept.append(rec)
        kept.sort(key=lambda x: (int(x["board_rank"]), 0 if x["core"] else 1,
                                 -float(x["ret1"] or 0.0), str(x["code"])))
    else:
        kept = []
        for _, r in res_eff.iterrows():
            rec = r.to_dict()
            code = str(r["code"])
            rec.update({"name": names.get(code, ""), "strategy": "main", "defense": False,
                        "relaxed_only": False, "core": True})
            kept.append(rec)
        kept.sort(key=lambda x: (int(x["board_rank"]), -float(x["ret1"] or 0.0), str(x["code"])))
    diag["n_final"] = len(kept)
    diag["relaxed_only_n"] = sum(1 for x in kept if x["relaxed_only"])
    return kept, diag


def build_signals_for_arm(panel, roll, hunter_top, signal_dates, arm, eligible_hunter=False):
    comp_map = S.load_composite_temp()
    names = panel["names"]
    out = {}
    rows = []
    for d in signal_dates:
        df = date_features(panel, roll, d)
        comp = comp_map.get(d)
        if arm == "srot":
            bstats, el = board_stats_and_scores(df)
            if el.empty:
                continue
            top = [(str(r["board"]), float(r["s_breakout2"])) for _, r in el[el["board_rank"] <= CFG.top_n_boards].iterrows()]
        else:
            ht = hunter_top.get(d) or []
            if eligible_hunter:
                boards_present = set(df["board"].astype(str)) if not df.empty else set()
                ht2 = [(b, avg) for b, avg in ht if b in boards_present]
                ht2 = [(b, avg) for b, avg in ht2 if b not in CFG.exclude_boards]
                # 同生产：主板块成分 >=20
                counts = df["board"].astype(str).value_counts()
                ht2 = [(b, avg) for b, avg in ht2 if int(counts.get(b, 0)) >= CFG.board_min_members]
                top = ht2[:CFG.top_n_boards]
            else:
                top = ht[:CFG.top_n_boards]
        if not top:
            continue
        sigs, diag = generate_for_date(df, top, comp, names)
        for s in sigs:
            s["signal_date"] = d
            rows.append(s)
        if sigs:
            out[d] = sigs
    return out, rows


def simulate(panel, roll, signals_by_date, label, start=START, end=END, cost=True):
    """T 日收盘信号 → T+1 开盘买；收盘破 MA5 → 次日开盘卖；5 槽 x 20%，100 股。"""
    calendar = panel["calendar"]
    dates = [d for d in calendar if start <= d <= end]
    date_pos = {d: i for i, d in enumerate(calendar)}
    comp_map = S.load_composite_temp()
    names = panel["names"]
    bmap = panel["board_map"]
    # map exec_date -> signals
    buy_by_exec = {}
    for sd, sigs in signals_by_date.items():
        si = date_pos.get(sd)
        if si is None or si + 1 >= len(calendar):
            continue
        ed = calendar[si + 1]
        if ed < start or ed > end:
            continue
        buy_by_exec.setdefault(ed, []).extend(sigs)
    cash = INITIAL
    positions = {}  # code -> dict
    pending_sells = {}  # code -> reason
    daily = []
    trades = []
    rejects = []
    last_close = {}

    def px_open(d, code):
        i = panel["ci"][code]
        j = date_pos[d]
        v = float(panel["open"][i, j])
        if math.isfinite(v) and v > 0:
            return v
        v = float(panel["close"][i, j])
        return v if math.isfinite(v) and v > 0 else None

    def px_close(d, code):
        i = panel["ci"][code]
        j = date_pos[d]
        v = float(panel["close"][i, j])
        return v if math.isfinite(v) and v > 0 else None

    def prev_close(d, code):
        j = date_pos[d]
        i = panel["ci"][code]
        if j <= 0:
            return None
        v = float(panel["close"][i, j - 1])
        if math.isfinite(v) and v > 0:
            return v
        # 往前找最近有效
        for k in range(j - 2, max(-1, j - 10), -1):
            v = float(panel["close"][i, k])
            if math.isfinite(v) and v > 0:
                return v
        return None

    def limit_pct(code):
        nm = str(names.get(code, "") or "")
        if "ST" in nm.upper():
            return 0.05
        if code.startswith(("300", "301", "688", "689")):
            return 0.20
        return 0.10

    for d in dates:
        j = date_pos[d]
        # 1) 开盘：先卖
        for code in list(pending_sells.keys()):
            if code not in positions:
                pending_sells.pop(code, None)
                continue
            op = px_open(d, code)
            if op is None:
                continue  # 停牌/无价，下一日再试
            pos = positions.pop(code)
            sell_px = op * (1.0 - SLIP) if cost else op
            amt = sell_px * pos["qty"]
            fee = amt * (FEE_SELL if cost else 0.0)
            cash += amt - fee
            gross_ret = (op / pos["entry_raw_open"] - 1.0) * 100.0
            net_ret = ((amt - fee) / pos["entry_cost"] - 1.0) * 100.0
            trades.append({
                "code": code, "name": names.get(code, ""), "board": pos["board"],
                "strategy": pos["strategy"], "signal_date": pos["signal_date"],
                "entry_date": pos["entry_date"], "exit_date": d,
                "entry_open": round(pos["entry_raw_open"], 4),
                "exit_open": round(op, 4),
                "qty": pos["qty"], "entry_cost": round(pos["entry_cost"], 2),
                "exit_amount": round(amt - fee, 2),
                "gross_return_pct": round(gross_ret, 3),
                "net_return_pct": round(net_ret, 3),
                "holding_days": j - date_pos[pos["entry_date"]],
                "exit_reason": pending_sells.get(code, ""),
            })
            pending_sells.pop(code, None)

        # 2) 开盘：买入（按信号顺序和槽位规则；主策略与防御分开计划）
        buys = buy_by_exec.get(d) or []
        if buys:
            total_cap = cash
            for c, p in positions.items():
                op = px_open(d, c) or last_close.get(c) or p["entry_raw_open"]
                total_cap += p["qty"] * op
            main_buys = [s for s in buys if str(s.get("strategy") or "") != "defense_weak"]
            def_buys = [s for s in buys if str(s.get("strategy") or "") == "defense_weak"]

            def build_valid(sig_list):
                prices = {}
                valid = []
                for sig in sig_list:
                    code = str(sig["code"])
                    if code in positions:
                        continue
                    op = px_open(d, code)
                    if op is None:
                        continue
                    # 涨停/一字买不进：次日开盘价达到涨停价即拒
                    pc = prev_close(d, code)
                    if pc:
                        lim = limit_pct(code)
                        lp = math.floor(pc * (1.0 + lim) * 100.0 + 0.5) / 100.0
                        if op >= lp - 1e-4:
                            rejects.append({"date": d, "code": code, "name": names.get(code, ""),
                                            "board": sig.get("board"), "reason": "open_limit_up",
                                            "open": op, "prev_close": pc, "signal_date": sig.get("signal_date")})
                            continue
                    prices[code] = op * 1.02  # 价格保护 sizing，与实际生产一致
                    valid.append(sig)
                return valid

            plans = []  # (order, is_defense, sig)
            if main_buys:
                sig_valid = build_valid(main_buys)
                if sig_valid:
                    prices = {str(s["code"]): px_open(d, str(s["code"])) * 1.02 for s in sig_valid
                              if px_open(d, str(s["code"])) is not None}
                    mplan = S.plan_slot_orders(
                        sig_valid, total_capital=total_cap, available_cash=cash,
                        held_codes=list(positions.keys()), prices=prices,
                        max_slots=MAX_SLOTS, slot_pct=SLOT_PCT, lot_size=100,
                        fee_buy=FEE_BUY, max_per_board=MAX_PER_BOARD, board_map=bmap,
                    )
                    for o in mplan:
                        sig = next((s for s in sig_valid if str(s["code"]) == o["code"]), None)
                        plans.append((o, False, sig))
            if def_buys and bool(CFG.weak_defense_enabled):
                sig_valid = build_valid(def_buys)
                if sig_valid:
                    prices = {str(s["code"]): px_open(d, str(s["code"])) * 1.02 for s in sig_valid
                              if px_open(d, str(s["code"])) is not None}
                    held_def = [c for c, p in positions.items() if p["strategy"] == "defense_weak"]
                    dplan = S.plan_slot_orders(
                        sig_valid, total_capital=total_cap, available_cash=cash,
                        held_codes=held_def, prices=prices,
                        max_slots=max(1, int(CFG.weak_defense_max_positions)),
                        slot_pct=float(CFG.weak_defense_slot_pct), lot_size=100,
                        fee_buy=FEE_BUY,
                    )
                    for o in dplan:
                        sig = next((s for s in sig_valid if str(s["code"]) == o["code"]), None)
                        plans.append((o, True, sig))
            for plan, is_def, sig in plans:
                code = str(plan["code"])
                if code in positions:
                    continue
                op = px_open(d, code)
                if op is None:
                    continue
                buy_px = op * (1.0 + SLIP) if cost else op
                qty = int(plan["qty"])
                cost_total = qty * buy_px * (1.0 + (FEE_BUY if cost else 0.0))
                if cost_total > cash + 1e-6:
                    qty = int(cash // (buy_px * (1.0 + (FEE_BUY if cost else 0.0)) * 100)) * 100
                    if qty <= 0:
                        continue
                    cost_total = qty * buy_px * (1.0 + (FEE_BUY if cost else 0.0))
                if qty <= 0:
                    continue
                cash -= cost_total
                pos = {
                    "code": code, "qty": qty, "board": str((sig or {}).get("board") or bmap.get(code, "")),
                    "strategy": "defense_weak" if is_def else "main",
                    "signal_date": (sig or {}).get("signal_date"), "entry_date": d,
                    "entry_raw_open": op, "entry_price": buy_px, "entry_cost": cost_total,
                    "board_rank": (sig or {}).get("board_rank"),
                }
                positions[code] = pos
                last_close[code] = px_close(d, code) or op

        # 3) 收盘：估值、更新 last_close、计算次日卖单
        mv = 0.0
        for code, p in positions.items():
            cp = px_close(d, code)
            if cp is not None:
                last_close[code] = cp
            cp_use = cp or last_close.get(code) or p["entry_raw_open"]
            mv += p["qty"] * cp_use
        equity = cash + mv
        daily.append({"date": d, "equity": round(equity, 2), "cash": round(cash, 2),
                      "market_value": round(mv, 2), "positions_n": len(positions)})
        # 判断卖出（基于今日收盘；次日开盘卖）
        jma5 = roll["ma5"].loc[d]
        for code, p in list(positions.items()):
            cp = px_close(d, code)
            if cp is None:
                continue
            if p["strategy"] == "defense_weak":
                comp_today = comp_map.get(d)
                if comp_today is not None and float(comp_today) >= float(CFG.sentiment_stable_min):
                    pending_sells[code] = "defense_recover_comp_ge_40"
            else:
                m5 = None
                try:
                    m5 = float(jma5.get(code))
                except Exception:
                    m5 = None
                if m5 is not None and math.isfinite(m5) and cp < m5:
                    pending_sells[code] = "break_ma5"

    # 未平仓视作持有到期末（市值按最后收盘），不强制计入 trades？记录 open positions
    open_positions = []
    for code, p in positions.items():
        cp = last_close.get(code) or p["entry_raw_open"]
        open_positions.append({"code": code, "board": p["board"], "strategy": p["strategy"],
                               "qty": p["qty"], "entry_date": p["entry_date"],
                               "entry_price": round(p["entry_price"], 4),
                               "last_close": round(cp, 4)})
    df_daily = pd.DataFrame(daily)
    if df_daily.empty:
        metrics = {}
    else:
        eq = df_daily["equity"].astype(float)
        rets = eq.pct_change().fillna(eq.iloc[0] / INITIAL - 1.0)
        total = eq.iloc[-1] / INITIAL - 1.0
        peak = np.maximum.accumulate(np.r_[INITIAL, eq.to_numpy()])
        vals = np.r_[INITIAL, eq.to_numpy()]
        dd = vals / peak - 1.0
        mdd = float(dd.min() * 100.0)
        n_days = len(eq)
        ann = (1.0 + total) ** (242.0 / max(1, n_days)) - 1.0 if total > -1 else -1.0
        trades_df = pd.DataFrame(trades)
        closed = trades_df[trades_df["strategy"] == "main"] if len(trades_df) else pd.DataFrame()
        closed_all = trades_df
        metrics = {
            "label": label,
            "start": dates[0], "end": dates[-1], "sessions": int(n_days),
            "initial": INITIAL, "final_equity": round(float(eq.iloc[-1]), 2),
            "total_return_pct": round(float(total * 100.0), 3),
            "annualized_pct": round(float(ann * 100.0), 3),
            "max_drawdown_pct": round(mdd, 3),
            "daily_win_pct": round(float((rets > 0).mean() * 100.0), 2),
            "avg_positions": round(float(df_daily["positions_n"].mean()), 2),
            "flat_day_pct": round(float((df_daily["positions_n"] == 0).mean() * 100.0), 1),
            "trades_closed": int(len(closed_all)),
            "main_trades_closed": int(len(closed)),
            "win_rate_pct": round(float((closed["net_return_pct"] > 0).mean() * 100.0), 2) if len(closed) else None,
            "mean_trade_return_pct": round(float(closed["net_return_pct"].mean()), 3) if len(closed) else None,
            "median_trade_return_pct": round(float(closed["net_return_pct"].median()), 3) if len(closed) else None,
            "mean_gross_return_pct": round(float(closed["gross_return_pct"].mean()), 3) if len(closed) else None,
            "avg_holding_days": round(float(closed["holding_days"].mean()), 2) if len(closed) else None,
            "open_positions": len(open_positions),
            "rejects": len(rejects),
            "defense_trades": int((trades_df["strategy"] == "defense_weak").sum()) if len(trades_df) else 0,
        }
    return {
        "metrics": metrics, "daily": df_daily, "trades": pd.DataFrame(trades),
        "rejects": pd.DataFrame(rejects), "open_positions": open_positions,
    }


def main():
    panel = build_panel()
    calendar = panel["calendar"]
    trading_dates = [d for d in calendar if START <= d <= END]
    hset = set(trading_dates)
    hunter_top = load_hunter_top(hset)
    roll = compute_roll(panel)
    # 校验：2026-12-28 与生产 run_scan 对齐
    vdate = "2026-12-28"
    dfv = date_features(panel, roll, vdate)
    bstats_v, el_v = board_stats_and_scores(dfv)
    topv = [(str(r["board"]), round(float(r["s_breakout2"]), 4)) for _, r in el_v.head(5).iterrows()]
    log("VALIDATE", vdate, "features", len(dfv), "eligible_boards", len(el_v), "top5", topv)

    # hunter data availability
    hunter_dates = sorted(d for d in trading_dates if d in hunter_top)
    log("hunter dates overlap", len(hunter_dates), hunter_dates[0] if hunter_dates else None,
        hunter_dates[-1] if hunter_dates else None)
    # 最近连续区间
    seg_start = None
    for i in range(len(trading_dates) - 1, -1, -1):
        d = trading_dates[i]
        if d in hunter_top:
            seg_start = d
        else:
            break
    log("latest continuous hunter segment start", seg_start)
    seg_dates = [d for d in trading_dates if seg_start and d >= seg_start]

    # 全区间生产 arm（183日参考）
    sig_srot_all, rows_srot_all = build_signals_for_arm(panel, roll, hunter_top, trading_dates, "srot")
    sim_srot_all = simulate(panel, roll, sig_srot_all, "s_breakout2_top5_full183")
    # 匹配日期（118日 hunter 有数据）两臂
    sig_srot_match, rows_srot_match = build_signals_for_arm(panel, roll, hunter_top, hunter_dates, "srot")
    sig_hunter_match, rows_hunter_match = build_signals_for_arm(panel, roll, hunter_top, hunter_dates, "hunter", eligible_hunter=False)
    sig_hunter_elig, rows_hunter_elig = build_signals_for_arm(panel, roll, hunter_top, hunter_dates, "hunter", eligible_hunter=True)
    # 连续段（约61日）
    sig_srot_seg, rows_srot_seg = build_signals_for_arm(panel, roll, hunter_top, seg_dates, "srot")
    sig_hunter_seg, rows_hunter_seg = build_signals_for_arm(panel, roll, hunter_top, seg_dates, "hunter", eligible_hunter=False)

    sims = {
        "full_srot": sim_srot_all,
        "match_srot": simulate(panel, roll, sig_srot_match, "s_breakout2_top5_match", start=hunter_dates[0], end=END),
        "match_hunter": simulate(panel, roll, sig_hunter_match, "hunter_top5_match", start=hunter_dates[0], end=END),
        "match_hunter_elig": simulate(panel, roll, sig_hunter_elig, "hunter_top5_eligible_match", start=hunter_dates[0], end=END),
        "seg_srot": simulate(panel, roll, sig_srot_seg, "s_breakout2_top5_seg", start=seg_dates[0], end=END),
        "seg_hunter": simulate(panel, roll, sig_hunter_seg, "hunter_top5_seg", start=seg_dates[0], end=END),
    }
    # 也跑无成本版本，看 gross 差异
    sims_gross = {
        "match_srot_gross": simulate(panel, roll, sig_srot_match, "srot_match_gross", start=hunter_dates[0], end=END, cost=False),
        "match_hunter_gross": simulate(panel, roll, sig_hunter_match, "hunter_match_gross", start=hunter_dates[0], end=END, cost=False),
    }
    summary = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "method": {
            "signal_rule": "sector_rotation_ma5 v1.12: Top5 boards + reclaim + launch/strict/relax + ret8 + nonleader + pct60/pct20>=0.4 + board-b_ret1>=2% + comp gate + weak defense",
            "execution": "T+1 open buy (reject open limit-up), close<MA5 -> next open sell; 5 slots x 20%; lot=100; max_per_board=4",
            "cost": {"fee_buy": FEE_BUY, "fee_sell": FEE_SELL, "slippage_each_side": SLIP},
            "sample": {"start": START, "end": END, "hunter_dates": len(hunter_dates),
                       "continuous_segment": [seg_start, END], "continuous_days": len(seg_dates)},
            "board_ranking": {
                "srot": "production s_breakout2 top5 (n>=20, exclude style boards)",
                "hunter": "图一选股猎手 daily_summary 平均分 top5 (as displayed; no n>=20 filter)",
                "hunter_eligible": "图一平均分 top5 after same n>=20 & exclude style boards filter",
            },
        },
        "validation_20261228": {"features": len(dfv), "eligible_boards": len(el_v), "top5": topv},
        "signal_counts": {
            "full_srot_days": len(sig_srot_all), "full_srot_rows": len(rows_srot_all),
            "match_srot_days": len(sig_srot_match), "match_srot_rows": len(rows_srot_match),
            "match_hunter_days": len(sig_hunter_match), "match_hunter_rows": len(rows_hunter_match),
            "match_hunter_elig_days": len(sig_hunter_elig), "match_hunter_elig_rows": len(rows_hunter_elig),
            "seg_srot_days": len(sig_srot_seg), "seg_srot_rows": len(rows_srot_seg),
            "seg_hunter_days": len(sig_hunter_seg), "seg_hunter_rows": len(rows_hunter_seg),
        },
        "metrics": {k: v["metrics"] for k, v in {**sims, **sims_gross}.items()},
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in {**sims, **sims_gross}.items():
        if not v["daily"].empty:
            v["daily"].to_csv(OUT / f"daily_{k}.csv", index=False)
        if not v["trades"].empty:
            v["trades"].to_csv(OUT / f"trades_{k}.csv", index=False)
        if not v["rejects"].empty:
            v["rejects"].to_csv(OUT / f"rejects_{k}.csv", index=False)
    pd.DataFrame(rows_srot_all).to_csv(OUT / "signals_srot_full.csv", index=False)
    pd.DataFrame(rows_hunter_match).to_csv(OUT / "signals_hunter_match.csv", index=False)
    pd.DataFrame(rows_srot_match).to_csv(OUT / "signals_srot_match.csv", index=False)
    pd.DataFrame(rows_hunter_elig).to_csv(OUT / "signals_hunter_elig_match.csv", index=False)
    for k, m in summary["metrics"].items():
        log(k, json.dumps(m, ensure_ascii=False))
    log("signal_counts", json.dumps(summary["signal_counts"], ensure_ascii=False))
    log("saved", OUT)


if __name__ == "__main__":
    main()
