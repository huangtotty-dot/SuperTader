# -*- coding: utf-8 -*-
"""主升浪之间的「箱体」特征研究（2026-12-01 owner）。

问题（为提升猎手箱体突破推送质量）：
  1000 只股票里，**两段主升浪之间的整理箱体**长什么样？
  什么样的箱体之后更容易接出下一段主升浪、突破后能走多远？

方法（全离线，只用本地日线缓存 t_io/cache/daily_kline）
  · 样本：按代码排序后等距抽 1000 只（确定性，可复现）；每只取全部缓存日线（约 800 根）。
  · 浪的切分：10% 反转阈值的 ZigZag（高低点交替）。
      - 主升浪 = 低点→高点的上升腿，涨幅 ≥ 20%，持续 5~120 个交易日；
      - 箱体   = 主升浪高点 → 下一段上升腿低点 之间的区间（≥10 个交易日才有意义）。
  · 箱体特征（都在箱体终点可得，无前视）：
      持续天数、箱体宽度、回撤深度（吃掉上一浪的百分比）、量能收缩、
      均线收敛度、MA60 斜率、是否在 MA60 上方、箱体顶被触及次数、箱体终点在区间中的位置、
      上一浪涨幅。
  · 结果变量：
      next_gain = 下一段上升腿涨幅（L→H）；capture = 箱体顶 → 下一段高点（突破买入能吃到多少）。
      “主升” = next_gain ≥ 20%。
  · 统计：分位数分组的中位/均值 + Spearman 秩相关（对 capture / next_gain）。

运行：
  python scripts/experiment/wave_box_features_20261201.py         # 1000 只抽样（默认）
  python scripts/experiment/wave_box_features_20261201.py --all   # 全市场 5500+ 只复查
"""
import json
import math
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np

DAILY = os.path.join(ROOT, "t_io", "cache", "daily_kline")
N_STOCKS = 1000
# 主口径：15% 反转 ZigZag + 主升浪 ≥30%。否则 10% 的小回抽会把一整段主升浪切碎成若干
# 小上升腿，"浪与浪之间的箱体"就退化成普通回调。
REV = 0.15
MIN_WAVE = 0.30
MIN_BOX_DAYS = 10   # 箱体至少 10 个交易日
MIN_BARS = 300      # 样本股至少 300 根日线


def _iter_stocks(n_stocks=N_STOCKS):
    """按文件名排序后等距抽 n_stocks 只（None=全市场），逐只 yield → 解析结果即用即弃。

    全市场 5537 只时逐只处理，内存只驻留当前这只的数组（一次性 load 约 180MB，
    与实盘进程抢内存）。
    """
    files = sorted(f for f in os.listdir(DAILY)
                   if f.endswith(".json") and not f.startswith("index_"))
    if n_stocks is not None and n_stocks < len(files):
        step = max(1, len(files) // n_stocks)
        files = files[::step][:n_stocks]
    for fn in files:
        try:
            blob = json.loads(open(os.path.join(DAILY, fn), encoding="utf-8").read())
            rows = blob.get("rows") or []
        except Exception:
            continue
        if len(rows) < MIN_BARS:
            continue
        dates = [str(r.get("date"))[:10] for r in rows]
        try:
            o = np.array([float(r.get("open") or 0) for r in rows])
            h = np.array([float(r.get("high") or 0) for r in rows])
            l = np.array([float(r.get("low") or 0) for r in rows])
            c = np.array([float(r.get("close") or 0) for r in rows])
            v = np.array([float(r.get("volume") or 0) for r in rows])
        except Exception:
            continue
        if np.any(c <= 0) or np.any(h <= 0) or np.any(l <= 0):
            continue
        yield fn[:-5], dates, o, h, l, c, v


def _zigzag(high, low, rev=REV):
    """反转阈值 ZigZag → [(idx, type, price)]，type ∈ {'H','L'}，时间顺序交替。"""
    n = len(high)
    piv = []
    if n < 2:
        return piv
    direction = 1
    hi_i, hi_p = 0, high[0]
    lo_i, lo_p = 0, low[0]
    for i in range(1, n):
        if direction == 1:
            if high[i] > hi_p:
                hi_i, hi_p = i, high[i]
            elif low[i] <= hi_p * (1 - rev):
                piv.append((hi_i, "H", float(hi_p)))
                direction = -1
                lo_i, lo_p = i, low[i]
        else:
            if low[i] < lo_p:
                lo_i, lo_p = i, low[i]
            elif high[i] >= lo_p * (1 + rev):
                piv.append((lo_i, "L", float(lo_p)))
                direction = 1
                hi_i, hi_p = i, high[i]
    return piv


def _idx_regime(dates):
    """上证指数日线 → {date: 1/0（收盘是否在 MA60 上）}。缺档 ⇒ {}。"""
    try:
        blob = json.loads(open(os.path.join(DAILY, "index_sh000001.json"), encoding="utf-8").read())
        rows = blob.get("rows") or []
        cl = np.array([float(r.get("close") or 0) for r in rows])
        ma60 = np.convolve(cl, np.ones(60) / 60, mode="full")[:len(cl)]
        out = {}
        for i, r in enumerate(rows):
            d = str(r.get("date"))[:10]
            if i >= 59 and cl[i] > 0 and ma60[i] > 0:
                out[d] = 1 if cl[i] > ma60[i] else 0
        return out
    except Exception:
        return {}


def _ma(arr, n):
    if len(arr) < n:
        return None
    return float(np.mean(arr[-n:]))


def _features(dates, o, h, l, c, v, piv, i_peak, i_trough, i_prev_trough, regime, min_wave=MIN_WAVE):
    """主升浪(prev_trough→peak) 之后的箱体 [peak → trough] 特征。"""
    p0 = int(i_prev_trough)
    p1 = int(i_peak)
    t = int(i_trough)
    seg_h = h[p1:t + 1]
    seg_l = l[p1:t + 1]
    seg_v = v[p1:t + 1]
    if len(seg_h) == 0:
        return None
    box_high = float(np.max(seg_h))
    box_low = float(np.min(seg_l))
    if box_low <= 0 or box_high <= box_low:
        return None
    box_days = t - p1
    if box_days < MIN_BOX_DAYS:
        return None
    prior_lo = float(l[p0])
    prior_hi = float(h[p1])
    if prior_hi <= prior_lo * (1 + min_wave):
        return None
    prior_gain = prior_hi / prior_lo - 1.0
    prior_days = p1 - p0
    width = box_high / box_low - 1.0
    retrace = (prior_hi - box_low) / (prior_hi - prior_lo) if prior_hi > prior_lo else None
    prior_v = float(np.mean(v[p0:p1 + 1])) if p1 > p0 else 0.0
    box_v = float(np.mean(seg_v))
    vol_ratio = (box_v / prior_v) if prior_v > 0 else None
    # 箱体终点（trough）处的均线状态
    close_t = float(c[t])
    mas = [m for m in (_ma(c[:t + 1], k) for k in (5, 10, 20, 60)) if m]
    conv = ((max(mas) - min(mas)) / close_t * 100.0) if len(mas) >= 3 and close_t > 0 else None
    ma60 = _ma(c[:t + 1], 60)
    ma60_20ago = _ma(c[:t + 1 - 20], 60) if t - 20 >= 59 else None
    slope60 = ((ma60 / ma60_20ago - 1.0) * 100.0) if (ma60 and ma60_20ago) else None
    above60 = (1 if (ma60 and close_t > ma60) else 0) if ma60 else None
    # 箱体顶被触及次数（收盘/最高价在顶 2% 以内）
    touches = int(np.sum(seg_h[1:] >= box_high * 0.98)) if len(seg_h) > 1 else 0
    # 箱体终点（低点确认那一根）的**收盘**在区间中的位置：0=贴箱底、1=贴箱顶
    end_pos = (float(c[t]) - box_low) / (box_high - box_low)
    rebound = float(c[t]) / box_low - 1.0
    return {
        "box_days": box_days, "width_pct": width * 100.0,
        "retrace_pct": (retrace * 100.0) if retrace is not None else None,
        "vol_ratio": vol_ratio, "conv_pct": conv,
        "slope60_pct": slope60, "above60": above60,
        "touches": touches, "end_pos": end_pos, "rebound_pct": rebound * 100.0,
        "prior_gain_pct": prior_gain * 100.0, "prior_days": prior_days,
        "box_top": box_high, "box_low": box_low, "end_date": dates[t],
        "regime_up": regime.get(dates[t]),
    }


def _collect_one(code, dates, o, h, l, c, v, regime, rev=REV, min_wave=MIN_WAVE):
    """单只股票 → 箱体样本列表（主升浪 + 箱体 + 下一腿结果）。"""
    rows = []
    piv = _zigzag(h, l, rev)
    if len(piv) < 3:
        return rows
    # 找相邻的 L→H→L：上一段主升浪 + 其后箱体 + 下一段上升腿
    for k in range(len(piv) - 2):
        (i0, t0, _), (i1, t1, _), (i2, t2, _) = piv[k], piv[k + 1], piv[k + 2]
        if not (t0 == "L" and t1 == "H" and t2 == "L"):
            continue
        wave_gain = float(h[i1]) / float(l[i0]) - 1.0 if float(l[i0]) > 0 else 0
        if wave_gain < min_wave:
            continue
        f = _features(dates, o, h, l, c, v, piv, i1, i2, i0, regime, min_wave)
        if not f:
            continue
        # 下一段上升腿（若有）：L→下一个 H
        nxt = None
        if k + 3 < len(piv):
            (j0, nt0, _), (j1, nt1, _) = piv[k + 2], piv[k + 3]
            if nt0 == "L" and nt1 == "H" and float(l[j0]) > 0:
                nxt = {
                    "next_gain_pct": (float(h[j1]) / float(l[j0]) - 1.0) * 100.0,
                    "next_days": j1 - j0,
                    # 突破箱体顶（=上一浪高点）后能吃到多少
                    "capture_pct": (float(h[j1]) / f["box_top"] - 1.0) * 100.0,
                    "next_main": 1 if float(h[j1]) / float(l[j0]) - 1.0 >= min_wave else 0,
                }
        f.update({"code": code, "peak_date": dates[i1], "trough_date": dates[i2],
                  **(nxt or {})})
        rows.append(f)
    return rows


def _spearman(x, y):
    """秩相关（成对剔除 None/NaN，保持配对）。"""
    pairs = [(a, b) for a, b in zip(x, y)
             if a is not None and b is not None
             and not (isinstance(a, float) and math.isnan(a))
             and not (isinstance(b, float) and math.isnan(b))]
    if len(pairs) < 30:
        return None
    x = np.asarray([p[0] for p in pairs], dtype=float)
    y = np.asarray([p[1] for p in pairs], dtype=float)

    def _rank(a):
        order = a.argsort()
        r = np.empty(len(a))
        r[order] = np.arange(len(a))
        return r
    rx, ry = _rank(x), _rank(y)
    rx -= rx.mean(); ry -= ry.mean()
    den = math.sqrt(float((rx ** 2).sum() * (ry ** 2).sum()))
    return float((rx * ry).sum() / den) if den else None


def _quartile_table(rows, key, label, q=4):
    vals = [r for r in rows if r.get(key) is not None and r.get("capture_pct") is not None]
    if len(vals) < 200:
        return []
    xs = sorted(v[key] for v in vals)
    cuts = [xs[int(len(xs) * i / q)] for i in range(1, q)]
    out = []
    for qi in range(q):
        lo = cuts[qi - 1] if qi > 0 else -math.inf
        hi = cuts[qi] if qi < q - 1 else math.inf
        grp = [v for v in vals if lo <= v[key] < hi]
        if not grp:
            continue
        cap = [v["capture_pct"] for v in grp]
        ng = [v["next_gain_pct"] for v in grp if v.get("next_gain_pct") is not None]
        main = [v["next_main"] for v in grp if v.get("next_main") is not None]
        out.append({
            "q": qi + 1, "range": (lo, hi), "n": len(grp),
            "cap_med": float(np.median(cap)), "cap_mean": float(np.mean(cap)),
            "next_med": float(np.median(ng)) if ng else None,
            "main_rate": (float(np.mean(main)) * 100.0) if main else None,
        })
    return {"label": label, "rows": out}


def _rng_txt(lo, hi):
    if math.isfinite(lo) and math.isfinite(hi):
        return f"[{lo:.1f},{hi:.1f})"
    if not math.isfinite(lo):
        return f"<{hi:.1f}"
    return f">={lo:.1f}"


def _baseline(rows, tag):
    cap = [r["capture_pct"] for r in rows if r.get("capture_pct") is not None]
    nxt = [r["next_gain_pct"] for r in rows if r.get("next_gain_pct") is not None]
    main = [r["next_main"] for r in rows if r.get("next_main") is not None]
    if not cap:
        print(f"[{tag}] 无带下一腿的样本")
        return
    print(f"[{tag}] n={len(cap)}  capture中位 {np.median(cap):6.1f}% / 均值 {np.mean(cap):6.1f}% | "
          f"下一腿涨幅中位 {np.median(nxt):5.1f}% | 下一腿≥主升 {np.mean(main)*100:5.1f}%")


def _matrix(rows, ax, bx, labels, q=3):
    """两个特征的分组矩阵（每组 capture 中位数与样本数）。"""
    def _cuts(key):
        xs = sorted(v[key] for v in rows if v.get(key) is not None)
        if len(xs) < q * 30:
            return None
        return [xs[int(len(xs) * i / q)] for i in range(1, q)]
    ca, cb = _cuts(ax), _cuts(bx)
    if not ca or not cb:
        return
    print(f"\n== {labels[0]} × {labels[1]}（格内 = capture 中位% / n）==")
    for bi in range(q):
        blo = cb[bi - 1] if bi else -math.inf
        bhi = cb[bi] if bi < q - 1 else math.inf
        cells = []
        for ai in range(q):
            alo = ca[ai - 1] if ai else -math.inf
            ahi = ca[ai] if ai < q - 1 else math.inf
            g = [r["capture_pct"] for r in rows
                 if r.get(ax) is not None and r.get(bx) is not None
                 and alo <= r[ax] < ahi and blo <= r[bx] < bhi]
            cells.append(f"{np.median(g):6.1f}/{len(g):4d}" if g else "   — /   0")
        print(f"  {_rng_txt(blo, bhi):>16} | " + " | ".join(cells))


def main():
    n_req = None if "--all" in sys.argv else N_STOCKS
    regime = _idx_regime(None)
    presets = [(0.15, 0.30), (0.20, 0.30), (0.15, 0.20)]
    buckets = {p: [] for p in presets}
    n_stocks = 0
    # 逐只解析一次，三档预设同时跑（全市场 5537 只时也只需读一遍 JSON）
    for code, dates, o, h, l, c, v in _iter_stocks(n_req):
        n_stocks += 1
        for p in presets:
            buckets[p].extend(_collect_one(code, dates, o, h, l, c, v, regime, *p))
    cache = {}
    for rev, mw in presets:
        rows = buckets[(rev, mw)]
        structural = [r for r in rows
                      if r.get("capture_pct") is not None
                      and r.get("retrace_pct") is not None and r["retrace_pct"] <= 100.0]
        cache[(rev, mw)] = structural
        _tag = "全市场" if n_req is None else f"抽样 {n_req}"
        print(f"\n{'='*88}\n预设：ZigZag 反转 {rev:.0%} · 主升浪 ≥{mw:.0%} | {_tag} · 有效样本股 {n_stocks} 只 · "
              f"箱体 {len(rows)} 个（结构内=回撤≤100%: {len(structural)} 个）")
        _baseline(rows, "全部箱体")
        _baseline(structural, "结构内   ")
    full = cache[(REV, MIN_WAVE)]
    if not full:
        print("主口径无样本")
        return
    feats = [("box_days", "箱体天数"), ("width_pct", "箱体宽度%"),
             ("retrace_pct", "回撤深度%"), ("vol_ratio", "量能比(箱体/上一浪)"),
             ("conv_pct", "均线收敛度%"), ("slope60_pct", "MA60 20日斜率%"),
             ("touches", "箱顶触及次数"), ("end_pos", "箱体终点收盘位置(0低~1高)"),
             ("rebound_pct", "终点反弹%"), ("prior_gain_pct", "上一浪涨幅%"),
             ("above60", "终点在MA60上方")]
    print("\n" + "=" * 88)
    print(f"主口径样本（回撤≤100%，n={len(full)}）分位数分组 —— capture = 突破箱顶后到下一段高点的涨幅")
    for key, label in feats:
        t = _quartile_table(full, key, label)
        if not t:
            continue
        xs = [v[key] for v in full if v.get(key) is not None]
        ic = _spearman(xs, [v["capture_pct"] for v in full if v.get(key) is not None])
        print(f"\n{label}（Spearman IC vs capture = {ic if ic is None else round(ic, 3)}）")
        for q in t["rows"]:
            print(f"  Q{q['q']} {_rng_txt(*q['range']):>16}  n={q['n']:4d}  "
                  f"capture中位 {q['cap_med']:6.1f}%  均值 {q['cap_mean']:6.1f}%  "
                  f"下一腿中位 {q['next_med']:5.1f}%  下一腿≥主升 {q['main_rate']:5.1f}%")
    _matrix(full, "width_pct", "retrace_pct", ("箱体宽度%", "回撤深度%"))
    _matrix(full, "width_pct", "conv_pct", ("箱体宽度%", "均线收敛度%"))
    # regime
    up = [r["capture_pct"] for r in full if r.get("regime_up") == 1]
    dn = [r["capture_pct"] for r in full if r.get("regime_up") == 0]
    if up and dn:
        print(f"\n箱体终点时上证在 MA60 上方：n={len(up)} capture中位 {np.median(up):.1f}%"
              f"；下方：n={len(dn)} capture中位 {np.median(dn):.1f}%")
    # 「好样本」的箱体画像（capture ≥ +10%），直接回答“长什么样”
    good = [r for r in full if r["capture_pct"] >= 10.0]
    print(f"\n== 突破后能走 +10% 以上的箱体画像（n={len(good)}）==")
    for key, label in (("box_days", "箱体天数"), ("width_pct", "宽度%"), ("retrace_pct", "回撤%"),
                       ("vol_ratio", "量能比"), ("conv_pct", "均线收敛%"),
                       ("slope60_pct", "MA60斜率%"), ("touches", "箱顶触及"),
                       ("rebound_pct", "终点反弹%")):
        vals = [r[key] for r in good if r.get(key) is not None]
        if vals:
            print(f"  {label:>10}: 中位 {np.median(vals):7.1f}  "
                  f"25%~75% [{np.percentile(vals, 25):7.1f}, {np.percentile(vals, 75):7.1f}]")
    # 组合筛选（固定口径，两半分开看稳定性）
    combos = {
        "宽度≤20%": lambda r: r["width_pct"] <= 20,
        "宽度≤20% 且 回撤≤50%": lambda r: (r["width_pct"] <= 20
                                        and r.get("retrace_pct") is not None and r["retrace_pct"] <= 50),
        "宽度≤20% 且 回撤≤50% 且 MA60斜率>0": lambda r: (r["width_pct"] <= 20
                                                     and r.get("retrace_pct") is not None and r["retrace_pct"] <= 50
                                                     and r.get("slope60_pct") is not None and r["slope60_pct"] > 0),
        "宽度≤20% 且 收敛≤6% 且 回撤≤50%": lambda r: (r["width_pct"] <= 20
                                                 and r.get("conv_pct") is not None and r["conv_pct"] <= 6
                                                 and r.get("retrace_pct") is not None and r["retrace_pct"] <= 50),
    }

    def ev(g, tag):
        if not g:
            print(f"  {tag}: 无样本")
            return
        cap = [r["capture_pct"] for r in g]
        mr = [r["next_main"] for r in g if r.get("next_main") is not None]
        print(f"  {tag}: n={len(g):4d} capture中位 {np.median(cap):6.1f}% "
              f"(胜率 {np.mean([c > 0 for c in cap])*100:4.1f}%) 下一腿≥主升 {np.mean(mr)*100:4.1f}%")

    print("\n== 组合筛选（全样本 / 按代码末位奇偶各半看稳定性）==")
    for name, pred in combos.items():
        print(name)
        ev([r for r in full if pred(r)], "  全部")
        ev([r for r in full if pred(r) and int(r["code"][-1]) % 2 == 0], "  码偶")
        ev([r for r in full if pred(r) and int(r["code"][-1]) % 2 == 1], "  码奇")

    # 现行推送口径的仿真：`find_box_breakouts` 要求箱体跨度 ≥60 自然日（≈41 个交易日）
    print("\n== 现行告警口径仿真（箱体 ≥41 交易日，约 60 自然日）==")
    cur = [r for r in full if r["box_days"] >= 41]
    ev(cur, "现行(≥41日)          ")
    ev([r for r in cur if r["width_pct"] <= 25], "+ 宽度≤25%           ")
    ev([r for r in cur if r["width_pct"] <= 25 and r.get("retrace_pct") is not None
        and r["retrace_pct"] <= 70], "+ 宽度≤25% 且 回撤≤70%")


if __name__ == "__main__":
    main()
