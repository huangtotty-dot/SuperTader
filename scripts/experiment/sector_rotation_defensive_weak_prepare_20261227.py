# -*- coding: utf-8 -*-
"""板块轮动 v1.9 + 弱势区防御子策略 · 合并信号日历（Backtrader 研究用，2026-12-27）。

背景：v1.9 在综合情绪弱势区（comp<40）暂停新开仓。本脚本生成研究用合并日历：
  · 弱势区（信号日 T 收盘 comp<40）允许买入防御板块股票：
      - 规则：T 日首次站上 MA5（close>MA5 且 前收<前MA5）→ T+1 开盘买；
             收盘跌破 MA5 → 次日开盘卖；
      - 防御股票池（variant）：
          def8  = 申万一级 {银行,煤炭,石油石化,公用事业,交通运输,食品饮料,家用电器,环保}
          def5  = 申万一级 {银行,煤炭,石油石化,公用事业,交通运输}
          core33 = 避风港湾核心33只(t_io/validation/safe_harbor/safe_harbor_20261205.json)
      - 候选按当日涨幅 ret1 降序（最多保留 max_signals 个/日；5 槽足够覆盖）；
      - 与非弱势区的主策略共用 5 槽/每槽≤20%；主策略 v1.9 弱势区本无新开仓，合并后弱势区只由防御子策略开仓。
  · 非弱势区（comp>=40 或 comp 缺失）保持主策略原日历不变；
  · 卖出规则统一：收盘破 MA5 → 次日开盘卖（主策略原有 exit_by_date 合并防御买单的 exit 日期）。

输出：合并后的 schedule.json（结构同 v1.9，buy_by_date 里的弱势防御信号带 strategy=defense_weak）。
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
EXT = ROOT / "t_io" / "validation" / "sector_rotation_ma5_ext_20261226"
BASE_SCHED = ROOT / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "schedule.json"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
SAFE_FP = ROOT / "t_io" / "validation" / "safe_harbor" / "safe_harbor_20261205.json"
WL_FP = ROOT / "stock_hunter" / "watchlist_concept.json"

DEF8 = {"银行", "煤炭", "石油石化", "公用事业", "交通运输", "食品饮料", "家用电器", "环保"}
DEF5 = {"银行", "煤炭", "石油石化", "公用事业", "交通运输"}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", choices=["def8", "def5", "core33"], default="def8")
    ap.add_argument("--base-schedule", default=str(BASE_SCHED))
    ap.add_argument("--out", default="")
    ap.add_argument("--start", default="2023-10-11")
    ap.add_argument("--end", default="2026-12-22")
    ap.add_argument("--max-signals", type=int, default=20)
    ap.add_argument("--comp-threshold", type=float, default=40.0)
    ap.add_argument("--rank-rule", choices=["ret1", "lowvol20", "lowvol60"], default="ret1",
                    help="候选排序：ret1(生产v1.10) / lowvol20(20日波动最低) / lowvol60")
    a = ap.parse_args(argv)

    sched = json.loads(Path(a.base_schedule).read_text(encoding="utf-8"))
    z = np.load(EXT / "ext_panel.npz", allow_pickle=True)
    dates = np.array([str(x) for x in z["dates"]])
    codes = np.array([str(x) for x in z["codes"]])
    close = np.asarray(z["close"], dtype=float)
    openp = np.asarray(z["open"], dtype=float)
    valid = np.isfinite(close).sum(axis=0) >= 10
    last_valid = np.nonzero(valid)[0][-1]
    dates = dates[: last_valid + 1]
    close = close[:, : last_valid + 1]
    openp = openp[:, : last_valid + 1]
    di = {d: i for i, d in enumerate(dates)}
    start_i = di[str(a.start)[:10]]
    end_i = di[str(a.end)[:10]]
    T = close.shape[1]

    # MA5 / reclaim / ret1（与策略同口径：close > MA5 且 前收 < 前MA5）
    ma5 = np.full_like(close, np.nan)
    for k in range(4, T):
        seg = close[:, k - 4:k + 1]
        ok = np.isfinite(seg).all(axis=1)
        ma5[ok, k] = seg[ok].mean(axis=1)
    prev_close = np.full_like(close, np.nan); prev_close[:, 1:] = close[:, :-1]
    prev_ma5 = np.full_like(ma5, np.nan); prev_ma5[:, 1:] = ma5[:, :-1]
    reclaim = (close > ma5) & (prev_close < prev_ma5)
    ret1 = close / prev_close - 1.0
    dret = np.full_like(close, np.nan); dret[:, 1:] = close[:, 1:] / close[:, :-1] - 1.0
    def _vol_at(ci, t, win):
        lo = max(0, t - win + 1)
        seg = dret[ci, lo:t + 1]
        seg = seg[np.isfinite(seg)]
        if len(seg) < max(5, win // 2):
            return None
        return float(np.std(seg, ddof=1) * np.sqrt(252.0) * 100.0)

    comp_raw = json.loads(COMP_FP.read_text(encoding="utf-8"))
    comp = {str(k)[:10]: (v or {}).get("comp") for k, v in comp_raw.items() if isinstance(v, dict)}

    # 防御池
    sw = pd.read_parquet(EXT / "events_sw_tradable_with_scores.parquet", columns=["code", "date", "board"])
    sw["board"] = sw["board"].replace({"ú̿": "煤炭"})
    ind = sw.sort_values("date").groupby("code")["board"].last().to_dict()
    wl = json.loads(WL_FP.read_text(encoding="utf-8"))
    names = {str(k): str(v.get("name") or "") for k, v in wl.items() if isinstance(v, dict)}
    if a.variant == "core33":
        safe = json.loads(SAFE_FP.read_text(encoding="utf-8"))
        univ = {str(x.get("code")) for x in (safe.get("core") or []) if x.get("code")}
        label = "避风港湾核心33"
    else:
        pool = DEF8 if a.variant == "def8" else DEF5
        univ = {c for c in codes if ind.get(str(c)) in pool}
        label = "申万防御8行业" if a.variant == "def8" else "申万防御5行业"
    u_mask = np.array([str(c) in univ for c in codes])
    u_idx = np.nonzero(u_mask)[0]

    # 防御信号日：T 收盘 comp<40（弱勢）且 T+1 开盘有效
    buy_by_date = {str(k): list(v) for k, v in (sched.get("buy_by_date") or {}).items()}
    def_codes = set()
    n_sig = 0
    sig_days = []
    for t in range(start_i, end_i):        # t+1 <= end_i
        d_t = dates[t]
        cv = comp.get(d_t)
        if cv is None or float(cv) >= float(a.comp_threshold):
            continue
        cands = []
        for ci in u_idx:
            if not reclaim[ci, t]:
                continue
            px = openp[ci, t + 1]
            r1 = ret1[ci, t]
            if not np.isfinite(px) or px <= 0 or not np.isfinite(r1):
                continue
            vol = None
            if a.rank_rule == "lowvol20":
                vol = _vol_at(ci, t, 20)
            elif a.rank_rule == "lowvol60":
                vol = _vol_at(ci, t, 60)
            cands.append((ci, float(r1), float(px), vol))
        if not cands:
            continue
        if a.rank_rule == "ret1":
            cands.sort(key=lambda x: (-x[1], str(codes[x[0]])))
        else:
            cands.sort(key=lambda x: (x[3] if x[3] is not None else 1e9, str(codes[x[0]])))
        cands = cands[: max(1, int(a.max_signals))]
        exec_date = dates[t + 1]
        arr = buy_by_date.setdefault(exec_date, [])
        for ci, r1, px, vol in cands:
            code = str(codes[ci])
            board = str(ind.get(code) or "")
            if not board:
                # core33 fallback：用 watchlist category1
                info = wl.get(code, {}) if isinstance(wl, dict) else {}
                board = str(info.get("category1") or info.get("category") or "")
            arr.append({
                "code": code, "name": names.get(code, ""), "board": board,
                "board_rank": 1, "board_score": None,
                "signal_date": d_t, "exec_date": exec_date,
                "close": round(float(close[ci, t]), 3) if np.isfinite(close[ci, t]) else None,
                "ret1": round(r1 * 100, 2),
                "rank_ret1_in_board": None,
                "pct_ret60_in_board": None, "pct_ret20_in_board": None,
                "pct_amt_in_board": None,
                "dd60": None, "below_streak_prev": None,
                "exec_open": round(px, 4),
                "strategy": "defense_weak", "relaxed_only": True, "core": False,
            })
            def_codes.add(code)
            n_sig += 1
        sig_days.append(d_t)

    # 防御买单的离场日历：收盘破 MA5 → 次日开盘卖
    exits = {str(k): set(v) for k, v in (sched.get("exit_by_date") or {}).items()}
    exit_open = {str(k): dict(v) for k, v in (sched.get("exit_open_by_date") or {}).items()}
    ci_map = {str(c): i for i, c in enumerate(codes)}
    for code in sorted(def_codes):
        ci = ci_map.get(code)
        if ci is None:
            continue
        for t in range(start_i, end_i):
            c = close[ci, t]; m = ma5[ci, t]
            if not (np.isfinite(c) and np.isfinite(m) and c < m):
                continue
            px = openp[ci, t + 1]
            if not np.isfinite(px) or px <= 0:
                continue
            ed = dates[t + 1]
            exits.setdefault(ed, set()).add(code)
            exit_open.setdefault(ed, {})[code] = round(float(px), 4)

    sched["buy_by_date"] = {k: v for k, v in sorted(buy_by_date.items()) if v}
    sched["exit_by_date"] = {k: sorted(v) for k, v in sorted(exits.items()) if v}
    sched["exit_open_by_date"] = {k: v for k, v in sorted(exit_open.items()) if v}
    meta = dict(sched.get("meta") or {})
    meta.update({
        "defense_variant": a.variant,
        "defense_label": label,
        "defense_universe_codes": int(len(univ)),
        "defense_signal_days": len(sig_days),
        "defense_signals": int(n_sig),
        "defense_buy_codes": len(def_codes),
        "defense_rule": "weak comp<40: reclaim MA5 (close>MA5 & prev_close<prev_MA5) → T+1 open buy; recovery comp>=40 → next open sell",
        "defense_rank_rule": a.rank_rule,
        "criteria": (str(sched.get("meta", {}).get("criteria", ""))
                     + f" | weak-defense({a.variant}): comp<{a.comp_threshold:g} + {label} + rank={a.rank_rule} + MA5 reclaim; recovery comp>=40 exit"),
    })
    sched["meta"] = meta
    out = Path(a.out) if a.out else (ROOT / ".agent_tmp" / f"schedule_{a.variant}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(sched, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "variant": a.variant, "label": label, "universe_codes": int(len(univ)),
        "weak_days": len(sig_days), "defense_signals": int(n_sig),
        "defense_buy_codes": len(def_codes), "out": str(out),
        "file_MB": round(out.stat().st_size / 1e6, 2),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
