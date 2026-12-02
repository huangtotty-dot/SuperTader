# -*- coding: utf-8 -*-
"""情绪打分优化：量能分项改用「相对昨日/近期」的增量，而不是绝对量能（2026-12-02 owner）。

问题：现有 ③ 量能温度 = 两市成交额 5 日均值的 60 日分位（**绝对高低**）。
owner 认为应看「今天比昨天（或近 5 日比前 5 日）是放量还是缩量」。

本脚本比较 4 个相对量能口径 × 2 种温度映射，并重新定三分项权重：
  口径 R1：当日额 / 昨日额 − 1                       （逐日增量）
  口径 R2：近 5 日均额 / 前 5 日均额 − 1              （周级增量，推荐候选）
  口径 R3：当日额 / 前 20 日均额 − 1                  （量比式）
  口径 R4：近 5 日均额 / 前 20 日均额 − 1             （中期放量）
  映射 M1：60 日滚动分位 ×100（与 ①② 同一套"分位"语义）
  映射 M2：50 + 50·tanh(x / s)，s=全样本稳健标准差   （固定中枢 50 = 不增不减）

评估：
  · 与 ① 涨跌停温度 / ② 上涨家数占比 的相关、PCA 第一主成分权重（全/前后半段）；
  · 各口径温度与上证未来 5/20 日收益的 rank IC；
  · 与"绝对量能温度"（现行）对照：相关、IC、PCA 权重差异；
  · 权重再定：PCA → 整数百分比（合计 100%），并给出候选权重相关性。

运行：python scripts/experiment/sentiment_volume_relative_20261202.py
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


def _rows():
    import gui
    return (gui.Api().load_market_sentiment(1200) or {}).get("series") or []


def _fill(rows):
    """① sent_ma；② 上涨占比 5 日均值（与生产同口径）。"""
    ratio = []
    for r in rows:
        u, n = r.get("up"), r.get("dn")
        ratio.append(100.0 * u / (u + n) if (u is not None and n is not None and (u + n) > 0) else None)

    def ma5(vals):
        out = []
        for i in range(len(vals)):
            seg = [v for v in vals[max(0, i - 4):i + 1] if v is not None]
            out.append(round(sum(seg) / len(seg), 1) if len(seg) >= 3 else None)
        return out
    return [r.get("sent_ma") for r in rows], ma5(ratio)


def _turnover():
    """TDX parquet（2021-08 起） + 指数缓存（覆盖重叠/更新到今日）→ {date: 元}。"""
    out = {}
    try:
        import pandas as pd
        fp = os.path.join(ROOT, "t_io", "tdx", "tdx_daily.parquet")
        df = pd.read_parquet(fp, columns=["code", "date", "amount"],
                             filters=[("code", "in", ["999999", "399001"])])
        for d, a in zip(df["date"].astype(str), df["amount"]):
            d = str(d)[:10]
            try:
                a = float(a or 0)
            except (TypeError, ValueError):
                continue
            if len(d) == 10 and a > 0:
                out[d] = out.get(d, 0.0) + a
    except Exception:
        pass
    for name in ("index_sh000001.json", "index_sz399001.json"):
        try:
            rows = json.loads(open(os.path.join(DAILY, name), encoding="utf-8").read()).get("rows") or []
        except Exception:
            continue
        for r in rows:
            d = str(r.get("date"))[:10]
            try:
                a = float(r.get("amount") or 0)
            except (TypeError, ValueError):
                continue
            if len(d) == 10 and a > 0:
                out[d] = out.get(d, 0.0) + a
    return out


def _metrics(amounts):
    """按交易日序列计算 4 个相对量能口径 → {date: x}。"""
    ds = sorted(amounts)
    a = [amounts[d] for d in ds]
    out = {k: {} for k in ("R1", "R2", "R3", "R4")}
    for i, d in enumerate(ds):
        if i >= 1 and a[i - 1] > 0:
            out["R1"][d] = a[i] / a[i - 1] - 1
        if i >= 10:
            prev5 = sum(a[i - 9:i - 4]) / 5.0
            cur5 = sum(a[i - 4:i + 1]) / 5.0
            if prev5 > 0:
                out["R2"][d] = cur5 / prev5 - 1
        if i >= 20:
            prev20 = sum(a[i - 20:i]) / 20.0
            if prev20 > 0:
                out["R3"][d] = a[i] / prev20 - 1
                cur5 = sum(a[i - 4:i + 1]) / 5.0
                out["R4"][d] = cur5 / prev20 - 1
    return out


def _pct_rank_map(dates, vals):
    """在完整交易日序列上做 60 日滚动分位 → {date: 0~100}。"""
    out = {}
    for i, d in enumerate(dates):
        v = vals[i]
        seg = [x for x in vals[max(0, i - 59):i + 1] if x is not None]
        out[d] = (100.0 * sum(1 for x in seg if x <= v) / len(seg)
                  if v is not None and len(seg) >= 30 else None)
    return out


def _tanh_map(vals, s):
    return {d: (None if v is None else 50.0 + 50.0 * math.tanh(v / s))
            for d, v in vals.items()}


def _pca_weights(mat):
    m = np.asarray(mat, float)
    sd = m.std(axis=0)
    if np.any(sd == 0):
        return None
    z = (m - m.mean(axis=0)) / sd
    w, v = np.linalg.eigh(np.cov(z, rowvar=False))
    pc = v[:, int(np.argmax(w))]
    if (pc < 0).sum() > len(pc) / 2:
        pc = -pc
    s = float(pc.sum())
    return [float(x / s) for x in pc]


def _ic(x, y):
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None and np.isfinite(b)]
    if len(pairs) < 80:
        return None
    a = np.array([p[0] for p in pairs], float)
    b = np.array([p[1] for p in pairs], float)

    def rk(z):
        o = z.argsort()
        r = np.empty(len(z))
        r[o] = np.arange(len(z))
        return r
    ra, rb = rk(a), rk(b)
    ra -= ra.mean()
    rb -= rb.mean()
    d = math.sqrt(float((ra ** 2).sum() * (rb ** 2).sum()))
    return float((ra * rb).sum() / d) if d else None


def _ints(ws):
    raw = [w * 100.0 for w in ws]
    base = [int(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda k: -(raw[k] - base[k]))[:100 - sum(base)]:
        base[i] += 1
    return base


def main():
    rows = _rows()
    dates = [str(r["date"])[:10] for r in rows]
    c1, c2 = _fill(rows)
    amounts = _turnover()
    all_dates = sorted(amounts)
    mets = _metrics(amounts)
    print(f"情绪行 {len(rows)}（{dates[0]} ~ {dates[-1]}）· 成交额 {len(all_dates)} 天"
          f"（{all_dates[0]} ~ {all_dates[-1]}）")

    # 现行绝对量能温度（5 日均额的 60 日分位）——作对照
    amt5 = []
    for i, d in enumerate(all_dates):
        seg = [amounts[all_dates[j]] for j in range(max(0, i - 4), i + 1)]
        amt5.append(sum(seg) / len(seg) if len(seg) >= 3 else None)
    abs_map = _pct_rank_map(all_dates, amt5)
    abs_t = [abs_map.get(d) for d in dates]

    # 相对量能：每口径 × 映射
    vols = {}
    for key in ("R1", "R2", "R3", "R4"):
        vals = [mets[key].get(d) for d in all_dates]
        vols[key + "-P"] = [(_pct_rank_map(all_dates, vals).get(d)) for d in dates]
    for key in ("R1", "R2", "R3", "R4"):
        vals = [mets[key].get(d) for d in all_dates]
        arr = np.array([x for x in vals if x is not None], float)
        s = 1.4826 * float(np.median(np.abs(arr - np.median(arr)))) if len(arr) > 100 else 0.2
        vols[key + "-T"] = [_tanh_map(mets[key], max(s, 1e-6)).get(d) for d in dates]

    # 上证未来 5/20 日收益
    _, close_sh = {}, {}
    try:
        rr = json.loads(open(os.path.join(DAILY, "index_sh000001.json"), encoding="utf-8").read()).get("rows") or []
        close_sh = {str(x["date"])[:10]: float(x.get("close") or 0) for x in rr}
    except Exception:
        pass
    cls = [close_sh.get(d) for d in dates]
    fwd5, fwd20 = [None] * len(rows), [None] * len(rows)
    for i in range(len(rows)):
        for h, out in ((5, fwd5), (20, fwd20)):
            if i + h < len(rows) and cls[i] and cls[i + h]:
                out[i] = (cls[i + h] / cls[i] - 1) * 100

    def stats(name, v):
        ok = [i for i in range(len(rows)) if None not in (c1[i], c2[i], v[i])]
        if len(ok) < 200:
            print(f"{name}: 完整样本不足（{len(ok)}）")
            return None
        mat = [[c1[i], c2[i], v[i]] for i in ok]
        w = _pca_weights(mat)
        h = len(mat) // 2
        w1, w2 = _pca_weights(mat[:h]), _pca_weights(mat[h:])
        comp = [sum(w[j] * x[j] for j in range(3)) for x in mat]
        print(f"\n{name}: n={len(ok)}  PCA权重={[round(x,3) for x in w]}"
              f"  前半={[round(x,3) for x in w1]}  后半={[round(x,3) for x in w2]}")
        print(f"  相关: ①{np.corrcoef(mat, rowvar=False)[0,2]:+.3f} "
              f"②{np.corrcoef(mat, rowvar=False)[1,2]:+.3f}")
        print(f"  IC fwd5 {_ic(v, fwd5)} / fwd20 {_ic(v, fwd20)}")
        comp_series = [None] * len(rows)
        for k, i in enumerate(ok):
            comp_series[i] = comp[k]
        print(f"  合成 IC fwd5 {_ic(comp_series, fwd5)} / fwd20 {_ic(comp_series, fwd20)}")
        return {"w": w, "ints": _ints(w), "comp": comp_series}

    print("\n===== 对照：现行绝对量能温度 =====")
    res_abs = stats("绝对量能(5日均额60日分位)", abs_t)
    results = {}
    for key in ("R1-P", "R2-P", "R3-P", "R4-P", "R1-T", "R2-T", "R3-T", "R4-T"):
        print(f"\n===== 相对量能 {key} =====")
        results[key] = stats(key, vols[key])

    # 选出与 ①② 相关最高且前后半段稳定的口径（PCA 第一载荷为正且权重稳定）
    def stable_score(r):
        if not r:
            return -9
        w = r["w"]
        return float(w[2] - abs(w[2] - 0.30))
    best = max(results, key=lambda k: stable_score(results[k]))
    print(f"\n===== 推荐口径：{best} =====")
    r = results[best]
    print("  整数权重: " + " / ".join(f"{p}%" for p in r["ints"]))
    print("  → 综合 = %.2f×① + %.2f×② + %.2f×③" % tuple(p / 100.0 for p in r["ints"]))
    # 与现行绝对量能合成的相关
    if res_abs:
        ok = [i for i in range(len(rows)) if r["comp"][i] is not None and res_abs["comp"][i] is not None]
        cc = np.corrcoef([r["comp"][i] for i in ok], [res_abs["comp"][i] for i in ok])[0, 1]
        print(f"  与现行（绝对量能）综合温度相关: {cc:.4f}")


if __name__ == "__main__":
    main()
