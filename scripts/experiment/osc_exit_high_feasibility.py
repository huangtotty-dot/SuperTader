"""OSC 卖侧高抛可行性 · 预注册四臂同样本对照（离线研究，不改生产）

背景 / 纪律：doc/review/复盘清单.md §10.4 OSC-EXIT-HIGH
  - 只做离线对照；生产仍执行 Tcombo / pop / SL5 / 到期。
  - 同样本、同费用口径；禁止用事后最高价冒充可实现收益。
  - 对照臂：A 现行 10:00 pop（实盘成交回填） / B S0 预挂目标价 / C 高点确认后卖出。

数据：
  - 真实卖侧账本 t_io/state/weak_strong_book/positions.json `closed`
  - 5 分钟 K 线 t_io/cache/tushare_mins/{code}.*_5min.json（bar 以结束时间标记）
  - 入场日情绪温度 t_io/index_regime/composite_temp.json `sent_ma`（MA3，PIT：D+1 早盘已知）

口径：
  - 目标价 = entry × (1 + Tcombo(target))，Tcombo: temp<=40 → 2%，40<temp<=60 → 3%，temp>60 → 5%
  - A = 账本真实成交价（pop 日 ≈ 10:00 棒 close）
  - B_am = 仅 09:30–10:00 有效的目标价限价单（首根 high>=target 成交，价=max(target, open)）
  - B_day = 同一限价单挂到 14:55
  - C = 10:00 高点确认：close10>=target 且 close10>=早盘高×(1-0.3%) → 自 10:05 滚动高点回撤 x% 卖，否则 10:00 卖
  - oracle / hold_close 只作事后标尺，不进入可实现对照
  - 费用：每笔卖出 0.07%（双边同费，A/B/C 各一次卖出，费用相抵；仅作备注）

运行：python scripts/experiment/osc_exit_high_feasibility.py [--json PATH]
"""
import argparse
import glob
import json
import os
import statistics as st
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BOOK = os.path.join(ROOT, "t_io", "state", "weak_strong_book", "positions.json")
COMP = os.path.join(ROOT, "t_io", "index_regime", "composite_temp.json")
MINS_DIR = os.path.join(ROOT, "t_io", "cache", "tushare_mins")
OUT_DEFAULT = os.path.join(ROOT, "t_io", "validation", "osc_exit_high", "feasibility.json")

FEE = 0.0007  # 单边卖出费率（研究口径）
CONFIRM_TOL = 0.003  # C 臂：10:00 close 距早盘高 0.3% 内算“仍强”
TRAIL_PCT = 0.015    # C 臂主口径：滚动高点回撤 1.5%

# 两笔历史手工回填（账本无 exit_reason/exit_date，见 RECONCILE_2026-10-15/16 附录）
MANUAL = {
    "301373": {"exit_date": "2026-10-16", "exit_price": 99.85, "exit_reason": "sl5_deep"},
    "688003": {"exit_date": "2026-10-16", "exit_price": 59.993, "exit_reason": "horizon_expired"},
}


TARGET_MODE = "tcombo"
TEMP_LAG = 1  # 1=T-1（生产买入时最新值，近似）；0=入场日 sent_ma（上界口径）
POP_SCOPE = "actual"  # actual=只认账本 pop_sell；target=按研究目标价重判 D+1 早盘高


def tcombo_target(temp):
    if TARGET_MODE == "flat3":
        return 0.03
    if temp is None:
        return 0.03
    if temp <= 40:
        return 0.02
    if temp > 60:
        return 0.05
    return 0.03


def load_bars5(code):
    fs = glob.glob(os.path.join(MINS_DIR, "%s.*_5min.json" % code.split(".")[0]))
    if not fs:
        return {}
    raw = json.load(open(fs[0], encoding="utf-8"))
    out = {}
    for r in raw.get("rows", []):
        out.setdefault(r["time"][:10], []).append(r)
    for d in out:
        out[d].sort(key=lambda x: x["time"])
    return out


def hhmm(bar):
    return bar["time"][11:16]


def morning_bars(bars):
    return [b for b in bars if hhmm(b) <= "10:00"]


def bar10(bars):
    for b in bars:
        if hhmm(b) == "10:00":
            return b
    return None


def next_trading_day(cal, d):
    for x in cal:
        if x > d:
            return x
    return None


def limit_fill(bars, target, morning_only=False):
    """限价卖单：返回 (fill_price, time) 或 (None, None)。首根触及即成交。"""
    for b in bars:
        if morning_only and hhmm(b) > "10:00":
            break
        if b["high"] >= target:
            return max(target, b["open"]), hhmm(b)
    return None, None


def trail_exit(bars, start_anchor, pct, start_idx=0):
    """从 start_idx 起滚动高点回撤 pct 卖出；bar close 触发，成交=该 bar close。未触发=最后一根 close。"""
    anchor = float(start_anchor)
    for b in bars[start_idx:]:
        if b["close"] <= anchor * (1 - pct):
            return b["close"], hhmm(b), False
        anchor = max(anchor, b["high"])
    return bars[-1]["close"], hhmm(bars[-1]), True


def arm_c(bars, target, tol=CONFIRM_TOL, pct=None):
    """高点确认：早盘高未达目标 → 等同 A 的 10:00 流程（此处返回 None 由调用方回退）；
    close10>=target 且 close10>=早盘高×(1-tol) → 滚动高点回撤 pct；否则 10:00 卖。"""
    if pct is None:
        pct = TRAIL_PCT
    m = morning_bars(bars)
    b10 = bar10(bars)
    if not m or not b10:
        return None
    mh = max(b["high"] for b in m)
    if not (mh >= target and b10["close"] >= target and b10["close"] >= mh * (1 - tol)):
        return {"exit": b10["close"], "time": "10:00", "mode": "confirm_fail"}
    i10 = bars.index(b10)
    anchor = max(mh, b10["close"])
    px, t, exhausted = trail_exit(bars, anchor, pct, start_idx=i10 + 1)
    return {"exit": px, "time": t, "mode": "trail" if not exhausted else "trail_no_trigger"}


def main():
    global TRAIL_PCT, TARGET_MODE, TEMP_LAG, POP_SCOPE
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default=OUT_DEFAULT)
    ap.add_argument("--trail", type=float, default=TRAIL_PCT, help="滚动回撤比例，如 0.015")
    ap.add_argument("--target-mode", choices=("tcombo", "flat3"), default="tcombo")
    ap.add_argument("--temp-lag", type=int, choices=(0, 1), default=1, help="1=T-1（生产口径）；0=入场日（上界）")
    ap.add_argument("--pop-scope", choices=("actual", "target"), default="actual",
                    help="actual=账本 pop_sell；target=按研究目标价重判 D+1 早盘高")
    args = ap.parse_args()
    TRAIL_PCT = args.trail
    TARGET_MODE = args.target_mode
    TEMP_LAG = args.temp_lag
    POP_SCOPE = args.pop_scope

    book = json.load(open(BOOK, encoding="utf-8"))["closed"]
    comp = json.load(open(COMP, encoding="utf-8"))
    cal = sorted(comp)

    trades = []
    skipped = []
    for key, rec in sorted(book.items()):
        rec = dict(rec)
        if key in MANUAL:
            rec.update(MANUAL[key])
        entry_date = rec.get("entry_date")
        d1 = next_trading_day(cal, entry_date) if entry_date else None
        if not d1:
            skipped.append((key, "no D+1"))
            continue
        bars_map = load_bars5(key)
        d1_bars = bars_map.get(d1)
        if not d1_bars:
            skipped.append((key, "no D+1 bars"))
            continue
        exit_date = rec.get("exit_date")
        exit_bars = bars_map.get(exit_date) or []
        entry = float(rec.get("entry_price") or 0)
        temp = rec.get("temp")
        if temp is None:
            temp_date = entry_date
            if TEMP_LAG and entry_date in cal:
                i = cal.index(entry_date)
                temp_date = cal[i - 1] if i > 0 else entry_date
            temp = (comp.get(temp_date) or {}).get("sent_ma")
        if not entry or not temp:
            skipped.append((key, "no entry/temp"))
            continue
        target = entry * (1 + tcombo_target(temp))
        actual = float(rec.get("exit_price") or 0)
        if not actual:
            skipped.append((key, "no exit price"))
            continue

        m = morning_bars(d1_bars)
        b10 = bar10(d1_bars)
        if not m or not b10:
            skipped.append((key, "no 10:00 bar"))
            continue
        mh = max(b["high"] for b in m)
        c10 = b10["close"]
        day_high = max(b["high"] for b in d1_bars)
        dh_bar = max(d1_bars, key=lambda b: b["high"])
        pop = (rec.get("exit_reason") == "pop_sell") if POP_SCOPE == "actual" else (mh >= target)

        # B 臂
        fill_am, t_am = limit_fill(d1_bars, target, morning_only=True)
        fill_day, t_day = limit_fill(d1_bars, target, morning_only=False)
        # B_hold：挂单从 D+1 开盘一直有效到真实卖出日（含），首触即成交
        fill_hold, t_hold = fill_day, t_day
        hold_ok = True
        if fill_hold is None and exit_date and exit_date > d1:
            for d in cal:
                if d <= d1 or d > exit_date:
                    continue
                db = bars_map.get(d)
                if not db:
                    hold_ok = False
                    break
                px, tm = limit_fill(db, target)
                if px is not None:
                    fill_hold, t_hold = px, d + " " + tm
                    break
        b_hold_px = fill_hold if fill_hold is not None else actual
        # B 臂若未成交，回退到真实卖出（后续仍按现有 SL/到期纪律）
        b_am_px = fill_am if fill_am is not None else actual
        b_day_px = fill_day if fill_day is not None else actual

        # C 臂：仅对 “早盘高已触发 pop” 的样本有替代含义；否则回退 A
        c_res = arm_c(d1_bars, target) if pop else None
        c_px = c_res["exit"] if c_res else actual

        # 滚动止损臂（仅 pop 样本；nopop 回退 A）
        # T_open：自 09:35 起从盘中滚动高点回撤 x% 卖（需要盘前就能挂跟踪止损/逐棒轮询）
        # T_1000：10:00 起以早盘高为锚回撤 x% 卖（只需 10:00 之后的轮询）
        t_open = {}
        t_1000 = {}
        if pop:
            px_o, tm_o, ex_o = trail_exit(d1_bars, d1_bars[0]["high"], TRAIL_PCT, start_idx=1)
            t_open = {"ret": (px_o - entry) / entry, "time": tm_o, "exhausted": ex_o}
            i10 = d1_bars.index(b10)
            px_t, tm_t, ex_t = trail_exit(d1_bars, mh, TRAIL_PCT, start_idx=i10 + 1)
            t_1000 = {"ret": (px_t - entry) / entry, "time": tm_t, "exhausted": ex_t}

        # 分批臂（仅 pop 样本；nopop 回退 A）：50% 目标价 + 50% 高点确认滚动回撤 / 50% 10:00
        if pop:
            h_trail_px = 0.5 * b_day_px + 0.5 * (t_open.get("ret", (actual - entry) / entry) * entry + entry)
            h_1000_px = 0.5 * b_day_px + 0.5 * actual
        else:
            h_trail_px = actual
            h_1000_px = actual

        trades.append({
            "code": key,
            "entry_date": entry_date,
            "d1": d1,
            "exit_date": exit_date,
            "exit_reason": rec.get("exit_reason"),
            "held": rec.get("days_held"),
            "entry": entry,
            "temp": temp,
            "target_pct": tcombo_target(temp),
            "target": target,
            "pop": pop,
            "morning_high": mh,
            "close10": c10,
            "d1_high": day_high,
            "d1_high_t": hhmm(dh_bar),
            "d1_close": d1_bars[-1]["close"],
            "actual": actual,
            "b_am": b_am_px, "b_am_time": t_am, "b_am_filled": fill_am is not None,
            "b_day": b_day_px, "b_day_time": t_day, "b_day_filled": fill_day is not None,
            "b_hold": b_hold_px, "b_hold_time": t_hold, "b_hold_filled": fill_hold is not None,
            "c": c_px, "c_mode": (c_res or {}).get("mode"),
            "c_time": (c_res or {}).get("time"),
            "h_trail": h_trail_px, "h_1000": h_1000_px,
            "t_open": t_open, "t_1000": t_1000,
            "ret_actual": (actual - entry) / entry,
            "ret_b_am": (b_am_px - entry) / entry,
            "ret_b_day": (b_day_px - entry) / entry,
            "ret_b_hold": (b_hold_px - entry) / entry,
            "ret_c": (c_px - entry) / entry,
            "ret_h_trail": (h_trail_px - entry) / entry - (FEE if pop else 0.0),
            "ret_h_1000": (h_1000_px - entry) / entry - (FEE if pop else 0.0),
            "ret_t_open": t_open.get("ret", (actual - entry) / entry),
            "ret_t_1000": t_1000.get("ret", (actual - entry) / entry),
            "ret_oracle": (day_high - entry) / entry,
            "ret_close": (d1_bars[-1]["close"] - entry) / entry,
        })

    def summ(sub, label):
        if not sub:
            return {"label": label, "n": 0}
        d_bam = [(t["ret_b_am"] - t["ret_actual"]) for t in sub]
        d_bday = [(t["ret_b_day"] - t["ret_actual"]) for t in sub]
        d_bhold = [(t["ret_b_hold"] - t["ret_actual"]) for t in sub]
        d_c = [(t["ret_c"] - t["ret_actual"]) for t in sub]
        d_ht = [(t["ret_h_trail"] - t["ret_actual"]) for t in sub]
        d_h1 = [(t["ret_h_1000"] - t["ret_actual"]) for t in sub]
        d_to = [(t["ret_t_open"] - t["ret_actual"]) for t in sub]
        d_t1 = [(t["ret_t_1000"] - t["ret_actual"]) for t in sub]
        return {
            "label": label, "n": len(sub),
            "mean_actual": st.mean(t["ret_actual"] for t in sub),
            "mean_b_am": st.mean(t["ret_b_am"] for t in sub),
            "mean_b_day": st.mean(t["ret_b_day"] for t in sub),
            "mean_b_hold": st.mean(t["ret_b_hold"] for t in sub),
            "mean_c": st.mean(t["ret_c"] for t in sub),
            "mean_h_trail": st.mean(t["ret_h_trail"] for t in sub),
            "mean_h_1000": st.mean(t["ret_h_1000"] for t in sub),
            "mean_t_open": st.mean(t["ret_t_open"] for t in sub),
            "mean_t_1000": st.mean(t["ret_t_1000"] for t in sub),
            "d_bam_mean": st.mean(d_bam), "d_bam_med": st.median(d_bam),
            "d_bday_mean": st.mean(d_bday), "d_bday_med": st.median(d_bday),
            "d_bhold_mean": st.mean(d_bhold), "d_bhold_med": st.median(d_bhold),
            "d_c_mean": st.mean(d_c), "d_c_med": st.median(d_c),
            "d_ht_mean": st.mean(d_ht), "d_ht_med": st.median(d_ht),
            "d_h1_mean": st.mean(d_h1), "d_h1_med": st.median(d_h1),
            "d_to_mean": st.mean(d_to), "d_to_med": st.median(d_to),
            "d_t1_mean": st.mean(d_t1), "d_t1_med": st.median(d_t1),
            "d_bday_win": sum(1 for x in d_bday if x > 0) / len(d_bday),
            "d_c_win": sum(1 for x in d_c if x > 0) / len(d_c),
            "d_ht_win": sum(1 for x in d_ht if x > 0) / len(d_ht),
            "d_h1_win": sum(1 for x in d_h1 if x > 0) / len(d_h1),
            "d_to_win": sum(1 for x in d_to if x > 0) / len(d_to),
            "d_t1_win": sum(1 for x in d_t1 if x > 0) / len(d_t1),
        }

    def bucket(t):
        if t is None:
            return "NA"
        if t <= 40:
            return "<=40"
        if t <= 60:
            return "40-60"
        if t <= 70:
            return "60-70"
        return ">70"

    groups = {
        "all": trades,
        "pop": [t for t in trades if t["pop"]],
        "nopop": [t for t in trades if not t["pop"]],
        "reason:pop_sell": [t for t in trades if t["exit_reason"] == "pop_sell"],
        "reason:horizon_expired": [t for t in trades if t["exit_reason"] == "horizon_expired"],
        "reason:sl5_deep": [t for t in trades if t["exit_reason"] == "sl5_deep"],
    }
    for b in ("<=40", "40-60", "60-70", ">70"):
        groups["temp:" + b] = [t for t in trades if bucket(t["temp"]) == b]

    summary = {k: summ(v, k) for k, v in groups.items()}

    result = {
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "n_trades": len(trades),
        "skipped": skipped,
        "params": {"fee": FEE, "confirm_tol": CONFIRM_TOL, "trail_pct": TRAIL_PCT},
        "summary": summary,
        "trades": trades,
    }
    os.makedirs(os.path.dirname(args.json), exist_ok=True)
    json.dump(result, open(args.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print("n=%d skipped=%d" % (len(trades), len(skipped)))
    for s in skipped:
        print("  skip", s)
    print()
    print("%-22s %3s %8s %8s %8s %8s %8s %8s | %8s %8s | %8s %8s" % (
        "group", "n", "A", "B_day", "B_hold", "C", "T_open", "T_1000",
        "dB_day", "win", "dT_open", "win"))
    for k, s in summary.items():
        if not s.get("n"):
            continue
        print("%-22s %3d %+7.3f %+7.3f %+7.3f %+7.3f %+7.3f %+7.3f | %+7.3f %7.1f%% | %+7.3f %7.1f%%" % (
            k, s["n"], 100 * s["mean_actual"], 100 * s["mean_b_day"],
            100 * s["mean_b_hold"], 100 * s["mean_c"],
            100 * s["mean_t_open"], 100 * s["mean_t_1000"],
            100 * s["d_bday_mean"], 100 * s["d_bday_win"],
            100 * s["d_to_mean"], 100 * s["d_to_win"]))
    print("\nwrote", args.json)

    # 逐笔明细（pop 样本按 d_bday 排序）
    print("\npop 样本逐笔（pp）：")
    for t in sorted(groups["pop"], key=lambda x: -(x["ret_b_day"] - x["ret_actual"])):
        print("%-10s %s T=%5.1f tgt=%+.0f%% mh=%+.2f%% c10=%+.2f%% | A=%+.2f%% B_am=%+.2f%% B_day=%+.2f%% C=%+.2f%% (%s)" % (
            t["code"], t["d1"], t["temp"], 100 * t["target_pct"],
            100 * (t["morning_high"] / t["entry"] - 1), 100 * (t["close10"] / t["entry"] - 1),
            100 * t["ret_actual"], 100 * t["ret_b_am"], 100 * t["ret_b_day"],
            100 * t["ret_c"], t["c_mode"]))


if __name__ == "__main__":
    main()
