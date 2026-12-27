# -*- coding: utf-8 -*-
"""冰点/极冰点 硬核防御股 · 10:00 真实口径重跑（仅 2026-07-17~2026-12-22，30分钟数据窗口）。

目的：在承认“D 开盘买/全天高目标价”旧口径乐观之后，用与实盘一致的 10:00 入场/10:00 退出
重看 2026 年中的冰点事件；样本极小（30min 数据覆盖限制），仅作方向/一致性检查。

规则对照（均等权 4 只，费后）：
  · 池：hlv50/lowvol4（红利低波50最低波4）、csi_div/lowvol4、high_div4/lowvol4（PIT≥4%低波4）、
        high_div3/dy4、sw_core/lowvol4（申万硬核防御行业低波4）、all_liq/liq4（对照）
  · 入场：D 10:00 收盘价（30min c1000）
  · 退出：ice_exit(prev comp>25) / comp30 / sent50 / fixed10 / ma5 / ice_or_ma5
        全部按 30min 10:00 收盘价退出（next day 10:00），ma5 破位后次日 10:00 ；缺失→跳过
  · 同事件日对照：OSC 真实口径（osc_realistic_expectancy_1/trades.csv 的 D_tcombo_pop05）
        注意 OSC 持有 1~5 日，与防御持有窗口不同，仅作同事件日参考。
输出 t_io/validation/osc_ice_defense_realistic_1/{summary.json,event_rows.csv,run.log}
"""
from __future__ import annotations

import bisect
import collections
import csv
import glob
import json
import math
import statistics
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "t_io" / "validation" / "osc_ice_defense_realistic_1"
KLINE = ROOT / "t_io" / "cache" / "daily_kline"
MINS = ROOT / "t_io" / "cache" / "tushare_mins"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
IND_FP = ROOT / "t_io" / "rotation" / "industry_map.csv"
DIV_FP = ROOT / "t_io" / "cache" / "fundamental" / "eastmoney_dividend" / "raw_dividend.json"
IDX_FP = ROOT / "t_io" / "validation" / "osc_ice_defense_2" / "index_constituents.json"
E1_REAL_FP = ROOT / "t_io" / "validation" / "osc_realistic_expectancy_1" / "trades.csv"
FEE_BUY, FEE_SELL = 0.0000954, 0.0005954
VOL_WIN = 60
WINDOW_START = "2026-07-17"


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def net(b, s):
    return (s * (1 - FEE_SELL) - b * (1 + FEE_BUY)) / b * 100.0


def is_sw_defense(name):
    if not name:
        return False
    if "银行" in name:
        return True
    if "煤" in name or name == "ú̿":
        return True
    if any(k in name for k in ("石油", "油气", "油服", "炼化")):
        return True
    if ("电力" in name or "发电" in name or "公用事业" in name or name.startswith("环保")) \
            and "电力设备" not in name and "环保设备" not in name:
        return True
    if any(k in name for k in ("交通运输", "航运", "航运港口", "公交", "铁路", "公路", "港口", "物流")):
        return True
    if name == "电信运营商":
        return True
    if any(k in name for k in ("食品饮料", "白酒", "啤酒", "非白酒", "零食", "预加工食品",
                               "烘焙食品", "粮油加工", "食用菌", "其他农产品加工")):
        return True
    if any(k in name for k in ("家用电器", "白色家电", "小家电", "厨房小家电",
                               "清洁小家电", "厨卫电器", "厨房电器", "其他家电")):
        return True
    return False


def load_meta(root=ROOT):
    meta_ind = {}
    try:
        with open(ROOT / IND_FP, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                c = str(r.get("代码") or "").strip().zfill(6)
                name = str(r.get("名称") or "").strip()
                if not (c.isdigit() and len(c) == 6):
                    continue
                if c[:1] in "48" or c[:3] in ("920", "200", "900"):
                    continue
                if "ST" in name.upper() or "退" in name:
                    continue
                meta_ind[c] = (r.get("行业名称") or "").strip()
    except Exception:
        pass
    return meta_ind


def load_div():
    raw = json.loads(DIV_FP.read_text(encoding="utf-8"))
    by = collections.defaultdict(list)
    for rows in raw.values():
        for r in rows:
            c = str(r.get("SECURITY_CODE") or "").zfill(6)
            nd = str(r.get("PLAN_NOTICE_DATE") or "")[:10]
            rd = str(r.get("REPORT_DATE") or "")[:10]
            y = _f(r.get("DIVIDENT_RATIO"))
            if not (c and nd and y is not None and rd.endswith("12-31")):
                continue
            if r.get("ASSIGN_PROGRESS") == "取消分配":
                continue
            by[c].append((nd, rd, y))
    for v in by.values():
        v.sort()
    return by


def pit_dy(by, code, date):
    best = None
    for nd, rd, y in by.get(code, ()):
        if nd > date:
            break
        if best is None or rd > best[0]:
            best = (rd, y)
    return best[1] if best else None


_M30 = {}


def load30(code):
    """raw 30min → day -> {o,h,l,c,h1000,c1000,days?}"""
    if code in _M30:
        return _M30[code]
    out = {}
    suf = ".SH" if code[:1] in ("6", "9") else ".SZ"
    for fp in glob.glob(str(MINS / f"{code}.{suf[1:]}_30min.json")):
        try:
            x = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        for r in (x.get("rows") or []):
            t = str(r.get("time") or "")
            if len(t) < 16:
                continue
            day, hm = t[:10], t[11:16]
            d = out.setdefault(day, {"o": None, "h": None, "l": None, "c": None, "bars": []})
            try:
                o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
            except Exception:
                continue
            if d["o"] is None:
                d["o"] = o
            d["h"] = h if d["h"] is None else max(d["h"], h)
            d["l"] = l if d["l"] is None else min(d["l"], l)
            d["c"] = c
            d["bars"].append((hm, o, h, l, c))
    for day, d in out.items():
        b10 = None
        for hm, o, h, l, c in d["bars"]:
            if hm == "10:00":
                b10 = (h, l, c)
                break
        if b10 is None and d["bars"]:
            hm, o, h, l, c = d["bars"][0]
            b10 = (h, l, c)
        d["h1000"], d["l1000"], d["c1000"] = b10 if b10 else (None, None, None)
        d.pop("bars", None)
    _M30[code] = out
    return out


def load_daily(code):
    fp = KLINE / f"{code}.json"
    try:
        rows = [r for r in json.loads(fp.read_text(encoding="utf-8"))["rows"] if r.get("date")]
    except Exception:
        return None
    rows.sort(key=lambda r: r["date"])
    if len(rows) < 30:
        return None
    return {"d": [r["date"] for r in rows],
            "o": [_f(r.get("open")) for r in rows],
            "c": [_f(r.get("close")) for r in rows]}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    comp_raw = json.loads(COMP_FP.read_text(encoding="utf-8"))
    comp = {d: v.get("comp") for d, v in comp_raw.items() if isinstance(v, dict)}
    sent = {d: v.get("sent_ma") for d, v in comp_raw.items() if isinstance(v, dict)}
    cal = sorted(comp)
    cpos = {d: i for i, d in enumerate(cal)}
    meta_ind = load_meta()
    codes = sorted(meta_ind)
    div_by = load_div()
    idx_raw = json.loads(IDX_FP.read_text(encoding="utf-8"))
    idx_members = {k: {c for c in v["members"] if c in meta_ind} for k, v in idx_raw.items()}
    sw_core = {c for c in codes if is_sw_defense(meta_ind.get(c, ""))}

    # E1 真实口径 OSC（D_tcombo_pop05，按 entry date 聚合）
    osc_by_date = collections.defaultdict(list)
    try:
        with E1_REAL_FP.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                v = _f(r.get("D_tcombo_pop05"))
                if v is not None and r.get("date"):
                    osc_by_date[r["date"]].append(v)
    except Exception:
        pass
    e1_rows = []
    try:
        with (ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1" / "e1_trades.csv").open(
                encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                v = _f(r.get("ret_net"))
                if v is not None:
                    e1_rows.append((r["date"], v))
    except Exception:
        pass

    # events: ice days within 30min window and <=2026-12-22 (closed data)
    events = {}
    for thr in (25.0, 20.0):
        ds = []
        for i in range(1, len(cal)):
            d = cal[i]
            if d < WINDOW_START or d > "2026-12-22":
                continue
            p = comp.get(cal[i - 1])
            if p is not None and p <= thr:
                ds.append(d)
        events[f"ice{int(thr)}_all"] = (thr, ds)
    for k, (thr, ds) in events.items():
        print(k, len(ds), ds)

    # daily kline cache + raw30 near entry day for all meta codes lazily
    KL = {}
    def kline(code):
        if code not in KL:
            KL[code] = load_daily(code)
        return KL[code]

    # features PIT for event date D
    feat_cache = {}
    def features(D):
        if D in feat_cache:
            return feat_cache[D]
        k = cpos.get(D)
        prev = cal[k - 1]
        out = []
        for code in codes:
            kl = kline(code)
            if not kl:
                continue
            try:
                idx = bisect.bisect_left(kl["d"], prev)
            except Exception:
                continue
            if idx >= len(kl["d"]) or kl["d"][idx] != prev:
                continue
            if idx + 1 < 61:
                continue
            c = kl["c"]
            win = c[idx - 59:idx + 1]
            rets = [win[i] / win[i - 1] - 1.0 for i in range(1, len(win)) if win[i - 1] > 0]
            if len(rets) < 30:
                continue
            std = statistics.stdev(rets) if len(rets) >= 2 else 0.0
            if std <= 0:
                continue
            vol = std * math.sqrt(252.0)
            liq = None  # 30min window only; liquidity filter not used for pools below
            out.append({"code": code, "vol": vol, "dy": pit_dy(div_by, code, prev),
                        "close": c[idx], "ma5": statistics.mean(c[idx - 4:idx + 1])})
        feat_cache[D] = out
        return out

    def select(pool, sel, feats):
        if pool == "hlv50":
            base = [f for f in feats if f["code"] in idx_members.get("930740", set())]
        elif pool == "hlv100":
            base = [f for f in feats if f["code"] in idx_members.get("930955", set())]
        elif pool == "csi_div":
            base = [f for f in feats if f["code"] in idx_members.get("000922", set())]
        elif pool == "high_div4":
            base = [f for f in feats if f["dy"] is not None and f["dy"] >= 0.04]
        elif pool == "high_div3":
            base = [f for f in feats if f["dy"] is not None and f["dy"] >= 0.03]
        elif pool == "sw_core":
            base = [f for f in feats if f["code"] in sw_core]
        elif pool == "all_liq":
            base = feats
        else:
            raise ValueError(pool)
        if sel == "all":
            return base
        if sel == "lowvol4":
            return sorted(base, key=lambda f: (f["vol"], f["code"]))[:4]
        if sel == "dy4":
            return sorted(base, key=lambda f: (-(f["dy"] or -1), f["vol"], f["code"]))[:4]
        if sel == "liq4":  # 30min 窗口无成交额特征：以最小波动组内按代码（等价 lowvol4）避免伪装
            return sorted(base, key=lambda f: (f["vol"], f["code"]))[:4]
        raise ValueError(sel)

    VARIANTS = [("hlv50", "lowvol4"), ("hlv100", "lowvol4"), ("csi_div", "lowvol4"),
                ("high_div4", "lowvol4"), ("high_div3", "dy4"),
                ("sw_core", "lowvol4"), ("sw_core", "all"), ("all_liq", "lowvol4")]

    def exit_day(D, rule, thr):
        k = cpos[D]
        name = rule
        if name == "ice_exit":
            for e in range(k + 1, len(cal)):
                p = comp.get(cal[e - 1])
                if p is not None and p > thr:
                    return e, "ice_exit"
            return None, None
        if name in ("comp30", "comp40"):
            lim = 30.0 if name == "comp30" else 40.0
            for e in range(k + 1, len(cal)):
                p = comp.get(cal[e - 1])
                if p is not None and p > lim:
                    return e, f"{name}_exit"
            return None, None
        if name in ("sent40", "sent50"):
            lim = 40.0 if name == "sent40" else 50.0
            for e in range(k + 1, len(cal)):
                p = sent.get(cal[e - 1])
                if p is not None and p > lim:
                    return e, f"{name}_exit"
            return None, None
        if name == "fixed10":
            e = k + 10
            return (e, "fixed10") if e < len(cal) and cal[e] <= "2026-12-25" else (None, None)
        return None, None

    RULES = ["ice_exit", "comp30", "comp40", "sent40", "sent50", "fixed10", "ma5", "ice_or_ma5"]

    def raw_series(code):
        m = load30(code)
        return m

    def ret_10am(code, entry_D, exit_day_idx, rule):
        """entry D c1000；exit day cal[exit_day_idx] c1000；ma5/ice_or_ma5 用 raw 30min 日线 close MA5。"""
        m = load30(code)
        b0 = m.get(entry_D)
        if not b0 or b0.get("c1000") is None:
            return None, None
        entry = b0["c1000"]
        open_d = b0.get("o")
        k = cpos[entry_D]
        if rule in ("ma5", "ice_or_ma5"):
            # 逐日走：用 30min raw 日序列；close<MA5 则下一交易日 c1000 卖；ice_or_ma5 同时看 comp>thr
            days = [d for d in sorted(m) if d >= entry_D]
            closes = [m[d]["c"] for d in days]
            j = 1
            while j < len(days):
                d = days[j]
                # 先看情绪退出（用 D-1 comp；若 rule=ice_or_ma5）
                if rule == "ice_or_ma5":
                    pi = cpos.get(d)
                    if pi is not None and pi >= 1:
                        p = comp.get(cal[pi - 1])
                        if p is not None and p > 25.0:
                            px = m.get(d, {}).get("c1000")
                            if px is None:
                                return None, None
                            return net(entry, px), ("ice_exit" if j > 0 else "?")
                if j >= 4 and closes[j] is not None and all(x is not None for x in closes[j - 4:j + 1]):
                    ma5 = statistics.mean(closes[j - 4:j + 1])
                    if closes[j] < ma5:
                        nd = days[j + 1] if j + 1 < len(days) else None
                        px = m.get(nd, {}).get("c1000") if nd else None
                        if px is None:
                            # 末尾无次日：按当日 c1500/close 近似
                            px = closes[j]
                        return net(entry, px), "below_ma5"
                j += 1
            # 未触发：最后一天 c1000/close
            last = days[-1]
            px = m[last].get("c1000") or m[last].get("c")
            return (net(entry, px), "open_end") if px else (None, None)
        e, why = exit_day(entry_D, rule, ICE_THR_CUR[0])
        if e is None:
            return None, None
        ed = cal[e]
        b = m.get(ed)
        if not b or b.get("c1000") is None:
            return None, None
        hold_days = e - k
        return net(entry, b["c1000"]), why

    ICE_THR_CUR = [25.0]
    rows = []
    for eset, (thr, ds) in events.items():
        ICE_THR_CUR[0] = thr
        for D in ds:
            feats = features(D)
            for pool, sel in VARIANTS:
                picks = select(pool, sel, feats)
                if not picks:
                    continue
                for rule in RULES:
                    rets, chases, holds = [], [], []
                    for p in picks:
                        code = p["code"]
                        m = load30(code)
                        b0 = m.get(D)
                        if not b0 or b0.get("c1000") is None or not b0.get("o"):
                            continue
                        r, why = ret_10am(code, D, None, rule)
                        if r is None:
                            continue
                        rets.append(r)
                        chases.append((b0["c1000"] / b0["o"] - 1) * 100.0)
                        # hold days approximate: derive from exit price? store why only
                        holds.append(None)
                    if not rets:
                        continue
                    osc_vals = osc_by_date.get(D) or []
                    rows.append({
                        "event_set": eset, "date": D, "threshold": thr, "pool": pool,
                        "sel": sel, "rule": rule, "n_trades": len(rets),
                        "mean_ret": statistics.mean(rets),
                        "win_rate": sum(1 for x in rets if x > 0) / len(rets) * 100.0,
                        "mean_chase": statistics.mean(chases),
                        "osc_tcombo_pop05_mean": statistics.mean(osc_vals) if osc_vals else None,
                        "osc_n": len(osc_vals),
                    })

    # 汇总
    by_key = collections.defaultdict(list)
    for r in rows:
        by_key[(r["event_set"], r["pool"], r["sel"], r["rule"])].append(r)
    summary = {
        "research_id": "OSC-ICE-DEFENSE-REALISTIC-1",
        "date": "2026-12-25",
        "window": "2026-07-17~2026-12-22（30分钟数据覆盖窗口）",
        "note": "旧口径为 D 开盘入/次日开盘出；本表全部为 D 10:00 c1000 入、退出日 10:00 c1000 出；"
                "样本极少（30min 覆盖限制），只作方向一致性检查。",
        "events": {k: {"threshold": v[0], "n_days": len(v[1]), "dates": v[1]} for k, v in events.items()},
        "summary": [],
        "e1_osc_reference": {
            "n": len(e1_rows),
            "mean": statistics.mean(v for _, v in e1_rows) if e1_rows else None,
        },
    }
    for key, rs in sorted(by_key.items()):
        eset, pool, sel, rule = key
        rets = [r["mean_ret"] for r in rs]
        osc = [r["osc_tcombo_pop05_mean"] for r in rs if r["osc_tcombo_pop05_mean"] is not None]
        summary["summary"].append({
            "event_set": eset, "pool": pool, "sel": sel, "rule": rule,
            "n_events": len(rs),
            "mean_ret": statistics.mean(rets),
            "median_ret": statistics.median(rets),
            "win_rate": sum(1 for x in rets if x > 0) / len(rets) * 100.0,
            "min_ret": min(rets),
            "mean_chase": statistics.mean([r["mean_chase"] for r in rs]),
            "osc_mean_same_days": statistics.mean(osc) if osc else None,
            "osc_days": len(osc),
        })
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    with (OUT / "event_rows.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = list(rows[0]) if rows else []
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()})

    print("\n== summary (top by event_set/rule) ==")
    for eset in events:
        print(f"\n## {eset}")
        for rule in RULES:
            rr = [x for x in summary["summary"] if x["event_set"] == eset and x["rule"] == rule]
            if not rr:
                continue
            rr.sort(key=lambda x: -x["mean_ret"])
            print(f" {rule}:")
            for x in rr[:5]:
                print(f"   {x['pool']:10s}/{x['sel']:8s} n={x['n_events']:2d} mean={x['mean_ret']:+.2f}% "
                      f"win={x['win_rate']:.0f}% chase={x['mean_chase']:+.2f}% "
                      f"osc={x['osc_mean_same_days'] if x['osc_mean_same_days'] is None else round(x['osc_mean_same_days'],2)}")
    print("\nE1 ref", summary["e1_osc_reference"])


if __name__ == "__main__":
    main()
