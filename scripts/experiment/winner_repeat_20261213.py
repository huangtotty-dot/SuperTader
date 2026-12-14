# -*- coding: utf-8 -*-
"""「历史盈利票是否被反复炒」动量/记忆效应实验（2026-12-13 owner）。

问题（owner）：「对于历史上的盈利票是否有反复被炒的可能性，需要对历史有一定的记忆，
看看这个是否可以提升目前的盈利水平。」

拆解成可检验的假设：过去 N 天盈利（上涨）的票，未来 M 天是否继续盈利（被资金反复炒）。
  · 若赢家继续跑赢（动量）⇒ 「记住历史盈利票、下次优先」能提升盈利；
  · 若赢家反转（均值回归）⇒ 记忆是负资产，反而该回避历史大涨票；
  · 若无差别 ⇒ 记忆无信息量。

口径（复用 up30_forward5 的稳健框架，见该脚本 docstring 的 v1 坑）：
  · 形成期动量 mom_N = close / close[N 日前] − 1（N 天累计涨幅，%）
  · 持有期收益 fwd_M = close[M 日后] / open[次日] − 1（次日开盘买、M 天后收盘卖，可执行）
  · 分组按「当日截面」mom_N 分位（赢家 top20% / 次强 20~40% / 中 40~60% / 次弱 / 输家 bottom20%）
  · 超额 = 当日截面去均值（每个截面 1%/99% 缩尾后再算均值）
  · t = 日聚类 + Newey-West(lag=M)（M 日窗口重叠，普通 t 会被放大）
  · 只留当日截面 ≥300 只的日期（早期缓存稀疏，截面均值无意义）

数据 = t_io/cache/daily_kline/*.json（腾讯前复权）；首次构建面板约 12 分钟，
缓存到 tmp/momentum_panel.parquet，重跑秒开。

运行：python scripts/experiment/winner_repeat_20261213.py
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

PANEL = Path("tmp/momentum_panel.parquet")
MIN_XS = 300          # 当日截面至少这么多只才算"全市场"
WINS = (0.01, 0.99)   # 每个截面缩尾
FORM = [5, 10, 20, 40, 60]   # 形成期（天）
HOLD = [5, 10, 20]           # 持有期（天）


def load_panel() -> pd.DataFrame:
    rows = []
    for fp in sorted(glob.glob("t_io/cache/daily_kline/*.json")):
        code = fp.replace("\\", "/").rsplit("/", 1)[-1][:-5]
        if code.startswith("index_"):
            continue
        try:
            d = json.loads(open(fp, encoding="utf-8").read())
        except Exception:
            continue
        rr = d.get("rows") if isinstance(d, dict) else d
        if not rr:
            continue
        for r in rr:
            rows.append((code, r.get("date"), r.get("open"), r.get("close")))
    df = pd.DataFrame(rows, columns=["code", "date", "open", "close"])
    for c in ("open", "close"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["close", "open"]).query("close > 0 and open > 0")
    return df.sort_values(["code", "date"]).reset_index(drop=True)


def build() -> pd.DataFrame:
    if PANEL.exists():
        return pd.read_parquet(PANEL)
    print("载入面板（首次解析 5540 个日线 JSON，约 12 分钟）…", flush=True)
    df = load_panel()
    tmp = PANEL.with_suffix(".tmp.parquet")
    df.to_parquet(tmp, index=False)
    tmp.replace(PANEL)
    print(f"面板已缓存 → {PANEL}", flush=True)
    return df


def nw_t(s: pd.Series, lag: int) -> float:
    x = s.dropna().to_numpy()
    T = len(x)
    if T < 30:
        return float("nan")
    xc = x - x.mean()
    var = float(xc @ xc) / T
    for l in range(1, lag + 1):
        var += 2.0 * (1.0 - l / (lag + 1.0)) * float(xc[l:] @ xc[:-l]) / T
    se = np.sqrt(max(var, 1e-18) / T)
    return float(x.mean() / se)


def ic_spearman(x: pd.DataFrame, mom: str, fwd: str) -> tuple[float, float]:
    """每日截面 Spearman(mom, fwd) 均值与 NW t。"""
    s = x.groupby("date").apply(
        lambda d: d[mom].corr(d[fwd], method="spearman") if len(d) >= 50 else np.nan)
    s = s.dropna()
    return float(s.mean()), nw_t(s, 5)


def quintile(x: pd.DataFrame) -> pd.DataFrame:
    """按当日截面 mom 分 5 档（q1=最弱 bottom20% … q5=最强 top20%）。"""
    x = x.copy()
    x["q"] = x.groupby("date")["mom"].transform(
        lambda s: pd.qcut(s.rank(method="first"), 5, labels=False) + 1)
    return x


def _stats(tag: str, x: pd.DataFrame, fwd: str, lag: int) -> dict:
    daily = x.groupby("date")[fwd + "_ex"].mean()
    return {"组": tag, "样本": len(x), "股票": x["code"].nunique(), "天数": len(daily),
            "未来收益%": x[fwd + "_w"].mean(), "中位%": x[fwd].median(),
            "胜率%": 100 * (x[fwd] > 0).mean(),
            "超额%(日权)": daily.mean(), "t(NW)": nw_t(daily, lag)}


def run(N: int, M: int, raw: pd.DataFrame):
    df = raw.copy()
    g = df.groupby("code", sort=False)
    df["mom"] = (g["close"].transform(lambda s: s / s.shift(N) - 1.0)) * 100.0
    df["open1"] = g["open"].transform(lambda s: s.shift(-1))
    df["closeM"] = g["close"].transform(lambda s: s.shift(-M))
    df[f"fwd{M}"] = (df["closeM"] / df["open1"] - 1.0) * 100.0
    df = df.dropna(subset=["mom", f"fwd{M}"]).copy()
    # 截面够大的日期
    cnt = df.groupby("date").size()
    df = df[df["date"].isin(cnt[cnt >= MIN_XS].index)].copy()
    # 缩尾 + 超额
    fwd = f"fwd{M}"
    ql = df.groupby("date")[fwd].transform(lambda s: s.quantile(WINS[0]))
    qh = df.groupby("date")[fwd].transform(lambda s: s.quantile(WINS[1]))
    df[fwd + "_w"] = df[fwd].clip(ql, qh)
    df[fwd + "_ex"] = df[fwd + "_w"] - df.groupby("date")[fwd + "_w"].transform("mean")
    ic, ict = ic_spearman(df, "mom", fwd)
    print(f"\n########## 形成期 {N} 天 → 持有期 {M} 天 ##########")
    print(f"样本 {len(df):,} 行 / {df['code'].nunique():,} 只 / {df['date'].nunique()} 天 "
          f"({df['date'].min()}~{df['date'].max()})")
    print(f"截面 Spearman IC（{N}日涨幅 vs 未来{M}日）：{ic:+.4f}  t(NW) {ict:+.2f}")
    q = quintile(df)
    rows = [_stats("【全池】", q, fwd, M)]
    names = {1: "q1 输家(底20%)", 2: "q2 次弱", 3: "q3 中", 4: "q4 次强", 5: "q5 赢家(顶20%)"}
    for k in (1, 2, 3, 4, 5):
        rows.append(_stats(names[k], q[q["q"] == k], fwd, M))
    out = pd.DataFrame(rows)
    with pd.option_context("display.width", 200, "display.max_columns", 20,
                           "display.float_format", lambda v: f"{v:9.2f}"):
        print(out.to_string(index=False))
    # 赢家 − 输家（多空）
    w = q[q["q"] == 5]; l = q[q["q"] == 1]
    wd = w.groupby("date")[fwd + "_ex"].mean()
    ld = l.groupby("date")[fwd + "_ex"].mean()
    spread = wd - ld
    print(f"赢家−输家 多空超额：{spread.mean():+.3f}%/期  t(NW) {nw_t(spread, M):+.2f}  "
          f"（>0=动量/记忆有效，<0=反转/记忆有害）")


def main():
    raw = build()
    print(f"面板 {len(raw):,} 行 / {raw['code'].nunique():,} 只 / {raw['date'].min()}~{raw['date'].max()}")
    for N in FORM:
        for M in HOLD:
            run(N, M, raw)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
