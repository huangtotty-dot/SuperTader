# -*- coding: utf-8 -*-
"""忠实重放猎手 D1~D12 打分管线 → 板块平均分/排名（800 天，2026-12-08 owner）。

背景：daily_summary.json 只有 ~123 天真排名（按真实平均分）；要跑满 800 天必须重放
打分管线。启用维度（config.scoring.dimensions，满分 47）：
  D1 强势新高 8 + D2 强势形态 6 + D4 首板 3 + D5 突破10日 2 + D6 突破5日 1
  + D7 连板 5 + D8 一字板 6 + D9 近10日涨停 3 + D11 刚站上5日线 2
  + 大成交额 3 + D12 站上20日线 8  = 47（D10 箱体突破未启用）

全部字段从个股日线 OHLCV 重算（t_io/cache/daily_kline，800+ 天，离线）：
  · 涨停 = close ≥ round(昨收×(1+ratio),2)；ratio 主板10%/创业科创20%/北交30%
  · 连板天数 = 连续涨停天数；首板 = 连板==1；一字板 = 今开≥涨停价 且 涨停
  · 近N日最高 = 前 N 日最高（不含当日）；近5日涨幅 = close/close(-5)-1
  · MA5/MA20 = 含当日收盘均值；刚站上5日线 = 昨收<昨MA5 且 今收>今MA5
  · 站上20日线 = 今收>今MA20；成交额 ≈ volume(手)×100×close

产出：
  · t_io/validation/d12_replay/score_panel.json —— {date: {board: {score,n,lu}}}
  · 校验报告（对照 84 份市场 CSV 的涨停/连板/站上20日线 match，及 daily_summary 平均分 Spearman）

用法：python -I scripts/experiment/replay_d12_score_20261208.py
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "stock_hunter"))

import numpy as np  # noqa: E402

CACHE = os.path.join(ROOT, "t_io", "cache", "daily_kline")
SUMMARY = os.path.join(ROOT, "stock_hunter", "history", "daily_summary.json")
MARKET = os.path.join(ROOT, "stock_hunter", "data")
OUT = os.path.join(ROOT, "t_io", "validation", "d12_replay")
MIN_BOARDS = 16
N_LOOKBACK = 160          # 算 150 日最高 + MA20 需要的前置交易日


def trading_days():
    rows = json.loads(open(os.path.join(CACHE, "index_sh000001.json"), encoding="utf-8")
                      .read())["rows"]
    return [str(r["date"])[:10] for r in rows]


def board_members():
    from modules.data_loader import DataLoader
    df = DataLoader().load_watchlist()
    out = {}
    for _, r in df.iterrows():
        b = str(r.get("概念分类") or "").strip()
        c = str(r.get("代码") or "").strip()
        if b and c.isdigit():
            out.setdefault(b, set()).add(c)
    return out


def industry_members():
    """行业口径（sector 首段）：归属本质稳定、无概念标签的前视偏差（见 memory）。

    ⚠️ 直接读 watchlist JSON（DataLoader 的 DataFrame 里没有 sector 列）。
    """
    wl = json.load(open(os.path.join(ROOT, "stock_hunter", "watchlist_concept.json"),
                       encoding="utf-8"))
    out = {}
    for c, v in wl.items():
        if not isinstance(v, dict) or not c.isdigit():
            continue
        seg = (str(v.get("sector") or "") or "").split("/")
        b = seg[0].strip() if seg else ""
        if b and b not in ("其他", ""):
            out.setdefault(b, set()).add(c)
    return out


def limit_ratio(code):
    if code.startswith(("920", "83", "87", "88")):
        return 0.30
    if code.startswith(("300", "688")):
        return 0.20
    return 0.10


def score_stock(close, open_, high, volume, ratio):
    """给定一只票的 OHLCV 序列（含 160 天前置），返回逐日 D1~D12 总得分。"""
    n = len(close)
    score = np.zeros(n)
    if n < N_LOOKBACK + 1:
        return score
    # 涨停价与涨停
    limit_price = np.round(close[:-1] * (1 + ratio), 2)
    limitup = np.zeros(n, dtype=bool)
    limitup[1:] = close[1:] >= (limit_price - 1e-6)
    # 连板天数
    streak = np.zeros(n, dtype=int)
    run = 0
    for i in range(n):
        if limitup[i]:
            run += 1
        else:
            run = 0
        streak[i] = run
    # 一字板
    yiziban = np.zeros(n, dtype=bool)
    yiziban[1:] = limitup[1:] & (open_[1:] >= (limit_price - 1e-6))
    # 近 N 日最高（前 N 日，不含当日）
    def roll_max(win):
        out = np.full(n, np.nan)
        for i in range(win, n):
            out[i] = high[i - win:i].max()
        return out
    hi5 = roll_max(5); hi10 = roll_max(10); hi20 = roll_max(20); hi150 = roll_max(150)
    # MA
    def ma(win):
        out = np.full(n, np.nan)
        c = np.concatenate([[np.nan] * 0, close])
        cs = np.cumsum(np.nan_to_num(close))
        for i in range(win - 1, n):
            s = cs[i] - (cs[i - win] if i >= win else 0)
            out[i] = s / win
        return out
    ma5 = ma(5); ma20 = ma(20)
    # 成交额（手→股→元）
    amount = volume * 100 * close
    for i in range(N_LOOKBACK, n):
        s = 0
        # D1 强势新高
        if hi150[i] > 0 and high[i] > hi150[i]:
            s += 8
        # D2 强势形态：近5日涨幅>20 且 high>近20日最高
        if i >= 5:
            chg5 = (close[i] / close[i - 5] - 1) * 100
            if chg5 > 20 and hi20[i] > 0 and high[i] > hi20[i]:
                s += 6
        # D4 首板
        if streak[i] == 1:
            s += 3
        # D5 突破10日
        d5 = 1 if (hi10[i] > 0 and high[i] > hi10[i]) else 0
        if d5:
            s += 2
        # D6 突破5日（非涨停、不满足D5、high>近5日最高）
        if not d5 and hi5[i] > 0 and high[i] > hi5[i] and not limitup[i]:
            s += 1
        # D7 连板
        if streak[i] >= 2:
            s += 5
        # D8 一字板
        if yiziban[i]:
            s += 6
        # D9 近10日涨停（含当日）
        if np.any(limitup[max(0, i - 9):i + 1]):
            s += 3
        # D11 刚站上5日线：昨收<昨MA5 且 今收>今MA5
        if i >= 1 and np.isfinite(ma5[i]) and np.isfinite(ma5[i - 1]):
            if close[i - 1] < ma5[i - 1] and close[i] > ma5[i]:
                s += 2
        # D12 站上20日线
        if np.isfinite(ma20[i]) and close[i] > ma20[i]:
            s += 8
        # 大成交额 >= 50亿
        if amount[i] >= 5e9:
            s += 3
        score[i] = s
    return score


def load_stock(code):
    try:
        rows = json.loads(open(os.path.join(CACHE, code + ".json"), encoding="utf-8")
                          .read())["rows"]
    except Exception:
        return code, None
    rows = [r for r in rows if r.get("close") and r.get("high") and r.get("volume") is not None]
    rows.sort(key=lambda r: str(r["date"])[:10])
    return code, rows


def main():
    days = trading_days()
    members = board_members()
    all_codes = sorted({c for cs in members.values() for c in cs})
    print(f"交易日 {len(days)}｜板块 {len(members)}｜个股 {len(all_codes)}")

    # 每票算得分序列
    scores = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for code, rows in ex.map(load_stock, all_codes):
            if not rows:
                continue
            close = np.array([float(r["close"]) for r in rows])
            open_ = np.array([float(r.get("open") or r["close"]) for r in rows])
            high = np.array([float(r["high"]) for r in rows])
            vol = np.array([float(r["volume"]) for r in rows])
            ratio = limit_ratio(code)
            sc = score_stock(close, open_, high, vol, ratio)
            bydate = {str(r["date"])[:10]: sc[i] for i, r in enumerate(rows)}
            scores[code] = bydate
    print(f"完成打分 {len(scores)} 只")
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "stock_scores.json"), "w", encoding="utf-8") as f:
        json.dump(scores, f, ensure_ascii=False)
    print("落盘 stock_scores.json（个股得分，供后续换口径聚合）")

    # 逐日逐板块聚合：平均分、涨停数、股票数
    dayidx = {d: i for i, d in enumerate(days)}

    def aggregate(member_map, min_boards):
        panel = {}
        for b, codes in member_map.items():
            for code in codes:
                s = scores.get(code)
                if not s:
                    continue
                for d, sc in s.items():
                    if d not in dayidx or sc <= 0:
                        continue
                    row = panel.setdefault(d, {}).setdefault(
                        b, {"score": 0.0, "n": 0})
                    row["score"] += sc
                    row["n"] += 1
        out = {}
        for d, boards in panel.items():
            if len(boards) < min_boards:
                continue
            out[d] = {b: {"score": round(v["score"] / v["n"], 2), "n": v["n"]}
                      for b, v in boards.items()}
        return out

    os.makedirs(OUT, exist_ok=True)
    out_panel = aggregate(members, MIN_BOARDS)
    with open(os.path.join(OUT, "score_panel.json"), "w", encoding="utf-8") as f:
        json.dump(out_panel, f, ensure_ascii=False)
    print(f"落盘 score_panel.json（概念）：{len(out_panel)} 天")

    ind_members = industry_members()
    ind_panel = aggregate(ind_members, 20)   # 行业组多（~125），阈值放宽到 20 组
    with open(os.path.join(OUT, "industry_score_panel.json"), "w", encoding="utf-8") as f:
        json.dump(ind_panel, f, ensure_ascii=False)
    print(f"落盘 industry_score_panel.json（行业 {len(ind_members)} 组）：{len(ind_panel)} 天")

    # ---- 校验 1：对照 daily_summary 真平均分（Spearman）----
    summary = json.load(open(SUMMARY, encoding="utf-8"))
    true_score = {}
    for key, rows in summary.items():
        d = f"{key[:4]}-{key[4:6]}-{key[6:8]}"
        if d in dayidx:
            true_score[d] = {r["板块"]: float(r.get("平均分") or 0) for r in rows}
    def sp(x, y):
        if len(x) < 3:
            return np.nan
        rx = np.argsort(np.argsort(np.asarray(x))).astype(float)
        ry = np.argsort(np.argsort(np.asarray(y))).astype(float)
        rx -= rx.mean(); ry -= ry.mean()
        den = np.sqrt((rx ** 2).sum() * (ry ** 2).sum())
        return float((rx * ry).sum() / den) if den else np.nan
    corrs = []
    for d in set(out_panel) & set(true_score):
        boards = [b for b in out_panel[d] if b in true_score[d]]
        if len(boards) >= 10:
            corrs.append(sp([out_panel[d][b]["score"] for b in boards],
                            [true_score[d][b] for b in boards]))
    corrs = [c for c in corrs if np.isfinite(c)]
    print(f"\n=== 校验1：重建平均分 vs daily_summary 真平均分 ===")
    print(f"  Spearman {np.mean(corrs):.3f}（n={len(corrs)} 天重叠）")


if __name__ == "__main__":
    main()
