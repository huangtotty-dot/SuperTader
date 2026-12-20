# -*- coding: utf-8 -*-
"""市场风格轮动器（2026-12-20）。

自动盘「市场风格轮动器」的数据与打分真源：
  · 列出 16 个市场风格方格（规模×价值/成长 + 主题 + 交易状态）；
  · 每个风格按当前指数相对强弱、板块广度/动量、涨停情绪、波动/回撤等指标独立打分 0-100；
  · 当前市场与哪个风格符合度最高，返回 top / top3 / rank / 与昨日分差；
  · 每日指标计算（本地日线/板块广度/涨跌停宽度），盘中可叠加指数实时涨跌幅。

口径边界：
  · 只读本地缓存与调用方传入的输入；`compute_style_rotator` 是纯函数，便于离线单测；
  · 所有分数是「当前市场与该风格的匹配度」，不是收益率预测，也不是买卖信号；
  · 缺失数据降级为 neutral（0 分贡献），不伪造价格/广度；
  · 数据源：指数日线优先 `core.style_rotation.load_index_series`
    （缓存 + 腾讯指数日线补缺），板块广度 `t_io/cache/sector_ma_breadth.json`，
    涨跌停宽度 `t_io/index_regime/breadth_*.json`。
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]

# 与 GUI 指数板 / style_rotation.INDEX_POOL 对齐的 6 个指数（均能盘中实时叠加）
INDEX_SPECS = (
    ("上证指数", "sh000001"),
    ("中证A500", "sh000510"),
    ("中证500", "sh000905"),
    ("创业板指", "sz399006"),
    ("科创50", "sh000688"),
    ("中证1000", "sh000852"),
)
INDEX_NAMES = tuple(n for n, _s in INDEX_SPECS)

# 风格全集：16 个方格（4×4 视觉网格）
# mode: proxy=指数+板块代理；oversold/trend/range 为市场状态型打分
# bias 各项：size(+小盘强) / growth(+成长强) / lowvol(+低波) / weak(+大盘弱) / heat(+涨停投机热)
STYLES = (
    {
        "key": "large_value", "name": "大盘价值", "group": "规模×风格",
        "desc": "权重蓝筹 / 金融 / 中特估", "osc_fit": "低", "mode": "proxy",
        "indices": {"中证A500": 0.55, "上证指数": 0.25},
        "sectors": {"金融": 0.35, "同花顺中特估100": 0.35, "地产": 0.15, "石油": 0.15},
        "bias": {"size": -0.15, "growth": -0.10},
    },
    {
        "key": "large_growth", "name": "大盘成长", "group": "规模×风格",
        "desc": "核心资产 / 消费白马 / 大盘成长", "osc_fit": "中低", "mode": "proxy",
        "indices": {"中证A500": 0.50, "创业板指": 0.25},
        "sectors": {"同花顺漂亮100": 0.35, "大消费": 0.25, "消费电子": 0.20, "医药": 0.20},
        "bias": {"size": -0.10, "growth": 0.15},
    },
    {
        "key": "mid_value", "name": "中盘价值", "group": "规模×风格",
        "desc": "中证500 价值 / 周期制造", "osc_fit": "中", "mode": "proxy",
        "indices": {"中证500": 0.55, "上证指数": 0.15},
        "sectors": {"化工": 0.20, "有色金属": 0.15, "汽车": 0.15,
                    "轻工制造": 0.15, "大农业": 0.15, "通用机械": 0.20},
        "bias": {"growth": -0.15},
    },
    {
        "key": "mid_growth", "name": "中盘成长", "group": "规模×风格",
        "desc": "中证500 成长 / 制造升级", "osc_fit": "中", "mode": "proxy",
        "indices": {"中证500": 0.65, "中证A500": 0.15},
        "sectors": {"通用机械": 0.20, "军工": 0.20, "汽车": 0.20,
                    "电池": 0.20, "光伏": 0.20},
        "bias": {"growth": 0.10},
    },
    {
        "key": "small_value", "name": "小盘价值", "group": "规模×风格",
        "desc": "小盘价值 / 传统中小盘", "osc_fit": "中", "mode": "proxy",
        "indices": {"中证1000": 0.55, "上证指数": 0.15},
        "sectors": {"轻工制造": 0.20, "大农业": 0.20, "化工": 0.15,
                    "汽车": 0.15, "电力": 0.10, "环保与公用": 0.10, "专业服务": 0.10},
        "bias": {"size": 0.15, "growth": -0.15},
    },
    {
        "key": "small_growth", "name": "小盘成长", "group": "规模×风格",
        "desc": "中证1000 / 创业板小盘成长", "osc_fit": "中高", "mode": "proxy",
        "indices": {"中证1000": 0.60, "创业板指": 0.40},
        "sectors": {"半导体": 0.25, "消费电子": 0.20, "机器人": 0.20,
                    "低空经济": 0.15, "数据要素": 0.20},
        "bias": {"size": 0.15, "growth": 0.10},
    },
    {
        "key": "micro_theme", "name": "微盘/题材投机", "group": "主题/情绪",
        "desc": "微盘 / 涨停接力 / 题材投机", "osc_fit": "高", "mode": "proxy",
        "indices": {"中证1000": 0.80, "创业板指": 0.20},
        "sectors": {"商业航天": 0.15, "量子科技": 0.15, "低空经济": 0.15,
                    "数据要素": 0.15, "网络安全": 0.15, "专业服务": 0.10,
                    "轻工制造": 0.15},
        "bias": {"size": 0.20, "heat": 0.35},
    },
    {
        "key": "dividend_defensive", "name": "红利低波", "group": "主题/情绪",
        "desc": "高股息 / 低波防御 / 公用事业", "osc_fit": "低", "mode": "proxy",
        "indices": {"上证指数": 0.45, "中证A500": 0.25},
        "sectors": {"电力": 0.20, "环保与公用": 0.15, "石油": 0.15,
                    "煤炭": 0.15, "同花顺中特估100": 0.20, "金融": 0.15},
        "bias": {"size": -0.15, "growth": -0.10, "lowvol": 0.15, "weak": 0.15},
    },
    {
        "key": "tech_growth", "name": "科技成长", "group": "主题/情绪",
        "desc": "AI 算力 / 半导体 / 光通信", "osc_fit": "中高", "mode": "proxy",
        "indices": {"科创50": 0.35, "创业板指": 0.25},
        "sectors": {"半导体": 0.20, "AI应用": 0.12, "光通信": 0.10, "液冷": 0.06,
                    "云计算": 0.08, "算力租赁": 0.06, "PCB": 0.05,
                    "数据要素": 0.05, "华为产业链": 0.05, "量子科技": 0.04},
        "bias": {"growth": 0.25},
    },
    {
        "key": "advanced_mfg", "name": "高端制造", "group": "主题/情绪",
        "desc": "机器人 / 军工 / 低空 / 商业航天", "osc_fit": "中高", "mode": "proxy",
        "indices": {"中证1000": 0.30, "创业板指": 0.15},
        "sectors": {"机器人": 0.18, "通用机械": 0.12, "低空经济": 0.12,
                    "商业航天": 0.12, "军工": 0.12, "物理AI": 0.08,
                    "可控核聚变": 0.06, "电池": 0.08, "光伏": 0.06,
                    "汽车": 0.08, "消费电子": 0.04},
        "bias": {"size": 0.10, "growth": 0.10},
    },
    {
        "key": "consumer_pharma", "name": "消费医药", "group": "主题/情绪",
        "desc": "大消费 / 医药 / 农业", "osc_fit": "中", "mode": "proxy",
        "indices": {"中证A500": 0.30, "上证指数": 0.20},
        "sectors": {"大消费": 0.35, "医药": 0.35, "大农业": 0.15, "轻工制造": 0.15},
        "bias": {},
    },
    {
        "key": "cyclical", "name": "周期资源", "group": "主题/情绪",
        "desc": "有色 / 石油 / 煤炭 / 化工", "osc_fit": "中", "mode": "proxy",
        "indices": {"上证指数": 0.35, "中证500": 0.25},
        "sectors": {"有色金属": 0.22, "石油": 0.18, "煤炭": 0.16,
                    "化工": 0.18, "电力": 0.14, "环保与公用": 0.12},
        "bias": {"growth": -0.10},
    },
    {
        "key": "financial_realestate", "name": "金融地产", "group": "主题/情绪",
        "desc": "银行 / 券商 / 保险 / 地产", "osc_fit": "低", "mode": "proxy",
        "indices": {"上证指数": 0.35, "中证A500": 0.35},
        "sectors": {"金融": 0.45, "地产": 0.25, "同花顺中特估100": 0.30},
        "bias": {"size": -0.15, "growth": -0.15},
    },
    {
        "key": "oversold_rebound", "name": "超跌反弹", "group": "交易状态",
        "desc": "急跌后修复 / 高波动反弹", "osc_fit": "高", "mode": "oversold",
    },
    {
        "key": "trend_bull", "name": "趋势主升", "group": "交易状态",
        "desc": "指数站上均线 / 单边上行", "osc_fit": "低", "mode": "trend",
    },
    {
        "key": "range_balanced", "name": "均衡震荡", "group": "交易状态",
        "desc": "低波横盘 / 无明确主线", "osc_fit": "中低", "mode": "range",
    },
)
STYLE_BY_KEY = {s["key"]: s for s in STYLES}


# ---------------------------------------------------------------- 基础工具
def _norm_date(d) -> str:
    return str(d or "")[:10]


def _safe_float(v, default=0.0):
    try:
        x = float(v)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _tanh(x: float) -> float:
    return math.tanh(max(-6.0, min(6.0, float(x))))


def _pct(a, b) -> float:
    return (a / b - 1.0) * 100.0 if b else 0.0


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _std(xs) -> float:
    xs = [float(x) for x in xs if x is not None]
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


# ---------------------------------------------------------------- 数据加载
def _load_local_index(root: Path, sym: str, as_of: str):
    fp = root / "t_io" / "cache" / "daily_kline" / f"index_{sym}.json"
    try:
        blob = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {"dates": [], "closes": []}
    rows = blob.get("rows") if isinstance(blob, dict) else None
    if not rows:
        return {"dates": [], "closes": []}
    dates, closes = [], []
    for r in rows:
        d = _norm_date(r.get("date"))
        c = _safe_float(r.get("close"), 0.0)
        if d and d <= as_of and c > 0:
            dates.append(d)
            closes.append(c)
    return {"dates": dates[-400:], "closes": closes[-400:]}


def _load_index_series(root: Path, as_of: str, allow_fetch: bool):
    out = {}
    loader = None
    if allow_fetch:
        try:
            from core.style_rotation import load_index_series as loader  # noqa: F811
        except Exception:
            loader = None
    for name, sym in INDEX_SPECS:
        dates, closes, source = [], [], None
        if loader is not None:
            try:
                c_map, _v, src = loader(name, as_of)
                for d in sorted(c_map):
                    if d <= as_of and _safe_float(c_map[d], 0.0) > 0:
                        dates.append(d)
                        closes.append(float(c_map[d]))
                if close_ok(closes):
                    source = src
            except Exception:
                dates, closes = [], []
        if not dates:
            loc = _load_local_index(root, sym, as_of)
            dates, closes, source = loc["dates"], loc["closes"], "local_cache"
        out[name] = {"dates": dates[-400:], "closes": closes[-400:],
                     "source": source or "missing"}
    return out


def close_ok(closes) -> bool:
    return bool(closes) and len(closes) >= 2


def _load_sector_series(root: Path, as_of: str):
    fp = root / "t_io" / "cache" / "sector_ma_breadth.json"
    try:
        blob = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {}, ""
    out, latest = {}, ""
    for item in blob.get("sectors") or []:
        name = str(item.get("name") or "")
        if not name:
            continue
        pts = []
        for p in item.get("points") or []:
            d = _norm_date(p.get("date"))
            if not d or d > as_of:
                continue
            pts.append({
                "date": d,
                "pct5": _safe_float(p.get("pct5"), 0.0),
                "pct20": _safe_float(p.get("pct20"), 0.0),
                "pct_bull": _safe_float(p.get("pct_bull"), 0.0),
            })
            if not latest or d > latest:
                latest = d
        if pts:
            out[name] = pts[-220:]
    return out, latest


def _load_breadth_history(root: Path, as_of: str):
    """涨跌停宽度历史：合并 e5_ths_cache（2025-07 起全历史）+ breadth_*.json 逐日档。

    breadth_*.json 只有 2026-08-19 起；e5_ths_cache 覆盖完整 2026-07，支撑周度回溯。
    同一天以 breadth_*.json 为准（若字段齐全），缺失日期用 e5 补齐。
    """
    by_date = {}
    e5_fp = root / "t_io" / "index_regime" / "e5_ths_cache.json"
    try:
        e5 = json.loads(e5_fp.read_text(encoding="utf-8"))
        if isinstance(e5, dict):
            for k, v in e5.items():
                if not isinstance(v, dict):
                    continue
                ks = str(k).strip()
                if len(ks) == 8 and ks.isdigit():
                    d = f"{ks[:4]}-{ks[4:6]}-{ks[6:8]}"
                else:
                    d = _norm_date(v.get("date") or ks)
                if not d or d > as_of:
                    continue
                by_date[d] = {
                    "date": d,
                    "zt_count": int(_safe_float(v.get("zt_count"), 0)),
                    "dt_count": int(_safe_float(v.get("dt_count"), 0)),
                    "zb_rate": _safe_float(v.get("zb_rate"), 0.0),
                }
    except Exception:
        pass
    for fp in sorted((root / "t_io" / "index_regime").glob("breadth_*.json")):
        d = _norm_date(fp.stem.split("_", 1)[-1])
        if not d or d > as_of:
            continue
        try:
            b = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(b, dict):
            continue
        by_date[d] = {
            "date": d,
            "zt_count": int(_safe_float(b.get("zt_count"), 0)),
            "dt_count": int(_safe_float(b.get("dt_count"), 0)),
            "zb_rate": _safe_float(b.get("zb_rate"), 0.0),
        }
    rows = sorted(by_date.values(), key=lambda x: x["date"])
    return rows[-220:]


def _load_regime(root: Path):
    try:
        st = json.loads((root / "t_io" / "index_regime" / "state.json").read_text(encoding="utf-8"))
        return {"last_regime": st.get("last_regime"), "days_in_regime": st.get("days_in_regime")}
    except Exception:
        return {}


def load_inputs(as_of: str | None = None, allow_fetch: bool = False, root: Path | None = None) -> dict:
    """加载一次性输入（供后台线程调用；只读本地缓存，可选指数日线补缺）。"""
    root = Path(root or BASE)
    target = _norm_date(as_of) or datetime.now().strftime("%Y-%m-%d")
    index_series = _load_index_series(root, target, allow_fetch)
    sector_series, sector_latest = _load_sector_series(root, target)
    breadth = _load_breadth_history(root, target)
    # as_of 取指数/板块实际最新交易日（不超过 target）
    ds = []
    for v in index_series.values():
        if v.get("dates"):
            ds.append(v["dates"][-1])
    idx_latest = max(ds) if ds else target
    data_as_of = max([x for x in (idx_latest, sector_latest) if x] or [target])
    return {
        "as_of": data_as_of,
        "target_date": target,
        "index_series": index_series,
        "sector_series": sector_series,
        "sector_latest": sector_latest,
        "breadth": breadth,
        "regime": _load_regime(root),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------- 指标
def _index_metrics(series: dict, target: str, live_item: dict | None = None) -> dict | None:
    dates = list(series.get("dates") or [])
    closes = [float(x) for x in (series.get("closes") or [])]
    if not closes:
        return None
    # 只保留 <= target 的段；若 live 给的是 target 当日且序列未含 target，追加合成收盘
    keep = [(d, c) for d, c in zip(dates, closes) if d <= target]
    if live_item:
        pct = live_item.get("change_pct")
        price = live_item.get("price")
        if price is not None and _safe_float(price, 0.0) > 0 and keep and keep[-1][0] == target:
            # 当日已有（可能是 forming）根：用实时价覆盖最后收盘
            keep[-1] = (target, float(price))
        elif pct is not None and keep and keep[-1][0] < target:
            base = keep[-1][1]
            if base and _safe_float(pct, None) is not None:
                keep.append((target, base * (1.0 + float(pct) / 100.0)))
    if not keep:
        return None
    ds = [x[0] for x in keep]
    cs = [x[1] for x in keep]
    last = cs[-1]
    ret1 = _pct(last, cs[-2]) if len(cs) >= 2 else 0.0
    ret5 = _pct(last, cs[-6]) if len(cs) >= 6 else 0.0
    ret10 = _pct(last, cs[-11]) if len(cs) >= 11 else 0.0
    ret20 = _pct(last, cs[-21]) if len(cs) >= 21 else 0.0
    day_rets = [_pct(cs[i], cs[i - 1]) for i in range(1, len(cs))]
    vol20 = _std(day_rets[-20:]) if len(day_rets) >= 5 else 0.0
    hi20 = max(cs[-20:]) if len(cs) >= 2 else last
    dd20 = _pct(last, hi20) if hi20 else 0.0
    ma20 = _mean(cs[-20:]) if len(cs) >= 20 else None
    ma60 = _mean(cs[-60:]) if len(cs) >= 60 else None
    return {
        "last_date": ds[-1], "last": last,
        "ret1": ret1, "ret5": ret5, "ret10": ret10, "ret20": ret20,
        "vol20": vol20, "dd20": dd20,
        "ma20_dev": (_pct(last, ma20) if ma20 else 0.0),
        "ma60_dev": (_pct(last, ma60) if ma60 else 0.0),
        "above_ma20": bool(ma20 and last > ma20),
        "above_ma60": bool(ma60 and last > ma60),
    }


def _sector_metrics(sector_series: dict, target: str):
    out = {}
    for name, pts in (sector_series or {}).items():
        use = [p for p in pts if p.get("date") and p.get("date") <= target]
        if not use:
            continue
        cur = use[-1]
        prev5 = use[-6] if len(use) >= 6 else use[0]
        out[name] = {
            "date": cur["date"],
            "pct5": cur.get("pct5", 0.0),
            "pct20": cur.get("pct20", 0.0),
            "pct_bull": cur.get("pct_bull", 0.0),
            "chg20_5d": cur.get("pct20", 0.0) - prev5.get("pct20", 0.0),
            "chg5_5d": cur.get("pct5", 0.0) - prev5.get("pct5", 0.0),
        }
    return out


def _spec_heat(breadth_latest, small_vol20: float):
    if not breadth_latest:
        return 0.0
    zt = _safe_float(breadth_latest.get("zt_count"), 0.0)
    dt = _safe_float(breadth_latest.get("dt_count"), 0.0)
    zb = _safe_float(breadth_latest.get("zb_rate"), 0.30)
    return (0.40 * _tanh((zt - 45.0) / 40.0)
            + 0.25 * _tanh((0.30 - zb) / 0.15)
            + 0.20 * _tanh((8.0 - dt) / 10.0)
            + 0.15 * _tanh((small_vol20 - 1.2) / 0.6))


def _index_score(m: dict, bench: dict | None) -> float:
    b = bench or {}
    excess5 = m["ret5"] - b.get("ret5", 0.0)
    excess20 = m["ret20"] - b.get("ret20", 0.0)
    return (0.35 * _tanh(excess5 / 2.0)
            + 0.25 * _tanh(excess20 / 4.0)
            + 0.20 * _tanh(m["ret1"] / 1.2)
            + 0.20 * _tanh(m["ret5"] / 2.5))


def _sector_score(s: dict) -> float:
    return (0.35 * _tanh((s["pct20"] - 39.0) / 22.0)
            + 0.35 * _tanh((s["pct5"] - 44.0) / 22.0)
            + 0.20 * _tanh(s["chg20_5d"] / 15.0)
            + 0.10 * _tanh((s["pct_bull"] - 17.0) / 10.0))


def _weighted_available(weights: dict, scores: dict) -> tuple[float, float]:
    """返回 (weighted_score, coverage_weights)。缺失项跳过，按可用项归一。"""
    tot = 0.0
    got = 0.0
    for k, w in (weights or {}).items():
        if k in scores and scores[k] is not None:
            got += float(w) * scores[k]
            tot += float(w)
    if tot <= 0:
        return 0.0, 0.0
    return got / tot, tot


def _match_score(raw: float) -> float:
    """raw∈[-1,1] → 匹配度 0-100（50 为中性）。"""
    return round(50.0 + 45.0 * _tanh(raw * 1.25), 1)


def _round1(x):
    return round(float(x), 1) if x is not None and math.isfinite(float(x)) else None


def _compute_scores_once(inputs: dict, target: str, live: dict | None = None):
    live_idx = (live or {}).get("indices") or {}
    idx = {}
    for name in INDEX_NAMES:
        ser = (inputs.get("index_series") or {}).get(name) or {}
        li = live_idx.get(name)
        m = _index_metrics(ser, target, li)
        if m:
            idx[name] = m
    bench = idx.get("上证指数")
    large = idx.get("中证A500") or bench
    small = idx.get("中证1000") or bench
    growth = idx.get("创业板指")
    if not idx or bench is None:
        return {"styles": [], "metrics": {}, "sector_metrics": {},
                "available": False, "reason": "指数日线不足"}

    # 板块指标：取不晚于 target 的最新可用日
    sec = _sector_metrics(inputs.get("sector_series") or {}, target)
    sec_scores = {k: _sector_score(v) for k, v in sec.items()}
    sec_avg = {
        "pct20": _mean([v["pct20"] for v in sec.values()]) or 0.0,
        "pct5": _mean([v["pct5"] for v in sec.values()]) or 0.0,
        "pct_bull": _mean([v["pct_bull"] for v in sec.values()]) or 0.0,
        "chg20_5d": _mean([v["chg20_5d"] for v in sec.values()]) or 0.0,
        "n": len(sec),
        "date": max([v["date"] for v in sec.values()], default=""),
    }

    # 市场宽度/情绪
    b_rows = [b for b in (inputs.get("breadth") or []) if b.get("date") and b["date"] <= target]
    b_latest = b_rows[-1] if b_rows else None
    small_vol20 = (small or {}).get("vol20", 0.0)
    spec_heat = _spec_heat(b_latest, small_vol20)

    # 全局风格差
    size_spread = (small["ret5"] - large["ret5"]) if (small and large) else 0.0
    growth_spread = (growth["ret5"] - bench["ret5"]) if growth else 0.0
    size_sig = _tanh(size_spread / 2.0)
    growth_sig = _tanh(growth_spread / 2.0)
    lowvol_sig = _tanh((1.0 - bench["vol20"]) / 0.5)
    weak_sig = _tanh(-bench["ret5"] / 2.0)

    # 各风格
    styles = []
    for spec in STYLES:
        mode = spec.get("mode", "proxy")
        drivers = []
        comp = {}
        if mode == "proxy":
            idx_scores = {k: _index_score(idx[k], bench) for k in (spec.get("indices") or {}) if k in idx}
            iscore, icov = _weighted_available(spec.get("indices") or {}, idx_scores)
            sscore, scov = _weighted_available(spec.get("sectors") or {}, sec_scores)
            # 指数与板块合并：两者都有时 0.55/0.45；缺一按可用者
            if icov > 0 and scov > 0:
                base = 0.55 * iscore + 0.45 * sscore
            elif icov > 0:
                base = iscore
            elif scov > 0:
                base = sscore
            else:
                base = 0.0
            bias = spec.get("bias") or {}
            bias_parts = {
                "size": size_sig, "growth": growth_sig,
                "lowvol": lowvol_sig, "weak": weak_sig, "heat": spec_heat,
            }
            bias_sum = sum(float(w) for w in bias.values())
            bias_val = sum(float(w) * bias_parts[k] for k, w in bias.items()
                           if k in bias_parts) if bias_sum else 0.0
            # base 权重留 0.75，bias 原始权重直接叠加（最大约 0.3）
            raw = 0.75 * base + bias_val
            comp = {"index": round(iscore, 3), "index_cov": round(icov, 2),
                    "sector": round(sscore, 3), "sector_cov": round(scov, 2),
                    "bias": round(bias_val, 3)}
            # drivers: 取权重最大的可用指数/板块
            for name, w in sorted((spec.get("indices") or {}).items(), key=lambda kv: -kv[1])[:2]:
                if name in idx:
                    drivers.append(f"{name} 5日{idx[name]['ret5']:+.2f}%")
            for name, w in sorted((spec.get("sectors") or {}).items(), key=lambda kv: -kv[1])[:2]:
                if name in sec:
                    drivers.append(f"{name} 广度{sec[name]['pct20']:.0f}")
        elif mode == "oversold":
            drop = (0.50 * _tanh(max(0.0, -bench["ret5"]) / 3.0)
                    + 0.30 * _tanh(max(0.0, -(small or bench)["ret5"]) / 4.5)
                    + 0.20 * _tanh(max(0.0, -(small or bench)["dd20"]) / 5.0))
            rebound = (0.60 * _tanh(bench["ret1"] / 0.8)
                       + 0.40 * _tanh((small or bench)["ret1"] / 1.2))
            breadth_up = _tanh(sec_avg["chg20_5d"] / 12.0)
            vol_hi = _tanh((small_vol20 - 1.2) / 0.6)
            raw = 0.40 * drop + 0.25 * rebound + 0.20 * breadth_up + 0.15 * vol_hi
            comp = {"drop": round(drop, 3), "rebound": round(rebound, 3),
                    "breadth_up": round(breadth_up, 3), "vol_hi": round(vol_hi, 3)}
            drivers = [f"上证5日{bench['ret5']:+.2f}%",
                       f"小盘回撤{(small or bench)['dd20']:+.1f}%",
                       f"广度Δ5 {sec_avg['chg20_5d']:+.1f}"]
        elif mode == "trend":
            above = (0.50 * _tanh(bench["ma20_dev"] / 1.5)
                     + 0.30 * _tanh(bench["ma60_dev"] / 2.5)
                     + 0.20 * _tanh((small or bench)["ma20_dev"] / 2.0))
            mom = (0.40 * _tanh(bench["ret20"] / 4.0)
                   + 0.30 * _tanh(bench["ret5"] / 2.0)
                   + 0.30 * _tanh((small or bench)["ret20"] / 6.0))
            breadth_s = _tanh((sec_avg["pct20"] - 42.0) / 20.0)
            raw = 0.35 * above + 0.45 * mom + 0.20 * breadth_s
            comp = {"above": round(above, 3), "mom": round(mom, 3),
                    "breadth": round(breadth_s, 3)}
            drivers = [f"上证20日{bench['ret20']:+.2f}%",
                       f"MA20偏离{bench['ma20_dev']:+.2f}%",
                       f"板块广度{sec_avg['pct20']:.0f}"]
        else:  # range
            low_vol = _tanh((1.0 - bench["vol20"]) / 0.5)
            flat = 1.0 - 2.0 * min(1.0, abs(bench["ret5"]) / 3.0
                                   + abs(bench["ret20"]) / 6.0
                                   + 0.3 * abs((small or bench)["ret5"]) / 3.5)
            breadth_mid = 1.0 - 2.0 * min(1.0, abs(sec_avg["pct20"] - 40.0) / 35.0)
            # 均衡震荡要求「无风格领导」：小盘-大盘 / 成长-上证 的 5 日分化越大越不像震荡
            disp = min(1.0, (abs(size_spread) / 2.0 + abs(growth_spread) / 2.0) / 2.0)
            calm_disp = 1.0 - 2.0 * disp
            raw = (0.30 * low_vol + 0.25 * flat + 0.20 * breadth_mid
                   + 0.25 * calm_disp)
            comp = {"low_vol": round(low_vol, 3), "flat": round(flat, 3),
                    "breadth_mid": round(breadth_mid, 3),
                    "calm_disp": round(calm_disp, 3)}
            drivers = [f"上证波动{bench['vol20']:.2f}%",
                       f"上证5日{bench['ret5']:+.2f}%",
                       f"风格分化{disp * 100:.0f}"]
        score = _match_score(raw)
        styles.append({
            "key": spec["key"], "name": spec["name"], "group": spec.get("group", ""),
            "desc": spec.get("desc", ""), "osc_fit": spec.get("osc_fit", ""),
            "mode": mode, "score": score, "raw": round(raw, 4),
            "components": comp, "drivers": drivers[:3],
        })
    styles.sort(key=lambda x: (-x["score"], x["key"]))
    for i, s in enumerate(styles, 1):
        s["rank"] = i
        s["is_top"] = i == 1
    return {
        "available": True,
        "styles": styles,
        "metrics": {
            "indices": idx,
            "bench": bench,
            "size_spread_5": round(size_spread, 3),
            "growth_spread_5": round(growth_spread, 3),
            "spec_heat": round(spec_heat, 3),
        },
        "sector_metrics": sec_avg,
        "breadth": b_latest,
        "live": bool(live and live.get("date")),
    }


# ---------------------------------------------------------------- 对外纯函数
def compute_style_rotator(inputs: dict, live: dict | None = None,
                          target_date: str | None = None) -> dict:
    """纯计算：输入 + 可选实时指数 → 前端载荷。

    live 形状：{"date": "YYYY-MM-DD", "time": "HH:MM:SS", "indices": {指数名: {"change_pct": x, "price": y}}}
    target_date 给定时按该日回溯计算（忽略 live 除非 live 日期恰为该日）。
    """
    base_as_of = _norm_date((inputs or {}).get("as_of"))
    live_date = _norm_date((live or {}).get("date"))
    explicit_target = _norm_date(target_date) if target_date else ""
    if explicit_target:
        target = explicit_target
        use_live = live if (live_date and live_date == target) else None
    else:
        target = live_date if (live_date and live_date > base_as_of) else base_as_of
        use_live = live if live_date else None
    if not target:
        target = datetime.now().strftime("%Y-%m-%d")
    cur = _compute_scores_once(inputs or {}, target, use_live)
    if not cur.get("available"):
        return {
            "schema": "market-style-rotator.v1",
            "available": False, "warming": False,
            "error": cur.get("reason") or "指标不足",
            "as_of": target, "styles": [],
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    styles = cur["styles"]

    # 上一交易日分数 → 分差（无历史/前一交易日不足则 delta=None）
    prev_date = None
    sh_dates = ((((inputs or {}).get("index_series") or {}).get("上证指数") or {}).get("dates") or [])
    cand = [d for d in sh_dates if d < target]
    if cand:
        prev_date = cand[-1]
    prev_map = {}
    if prev_date:
        prev = _compute_scores_once(inputs or {}, prev_date, None)
        if prev.get("available"):
            prev_map = {s["key"]: s["score"] for s in prev["styles"]}
    for s in styles:
        ps = prev_map.get(s["key"])
        s["prev_score"] = ps
        s["delta"] = (round(s["score"] - ps, 1) if ps is not None else None)
        if s["delta"] is None:
            s["trend"] = "—"
        elif s["delta"] >= 1.0:
            s["trend"] = "升温"
        elif s["delta"] <= -1.0:
            s["trend"] = "降温"
        else:
            s["trend"] = "持平"
    top = styles[0]
    top3 = styles[:3]
    lead = round(top["score"] - styles[1]["score"], 1) if len(styles) >= 2 else 0.0
    idx = cur["metrics"]["indices"]
    bench = cur["metrics"]["bench"]
    sec_avg = cur["sector_metrics"]
    b = cur.get("breadth") or {}
    metrics_summary = {
        "index_ret1": round(bench.get("ret1", 0.0), 2),
        "index_ret5": round(bench.get("ret5", 0.0), 2),
        "index_ret20": round(bench.get("ret20", 0.0), 2),
        "vol20": round(bench.get("vol20", 0.0), 2),
        "sector_pct20": round(sec_avg.get("pct20", 0.0), 1),
        "sector_pct5": round(sec_avg.get("pct5", 0.0), 1),
        "sector_chg20_5d": round(sec_avg.get("chg20_5d", 0.0), 1),
        "sector_n": sec_avg.get("n", 0),
        "sector_date": sec_avg.get("date", ""),
        "small_vs_large_5": round(cur["metrics"]["size_spread_5"], 2),
        "growth_vs_sh_5": round(cur["metrics"]["growth_spread_5"], 2),
        "zt_count": b.get("zt_count"),
        "dt_count": b.get("dt_count"),
        "zb_rate": (round(b.get("zb_rate", 0.0), 4) if b else None),
        "spec_heat": round(cur["metrics"]["spec_heat"], 3),
        "regime": (inputs.get("regime") or {}).get("last_regime"),
        "regime_days": (inputs.get("regime") or {}).get("days_in_regime"),
    }
    index_rows = []
    for name in INDEX_NAMES:
        m = idx.get(name)
        if not m:
            continue
        index_rows.append({
            "name": name, "ret1": round(m["ret1"], 2), "ret5": round(m["ret5"], 2),
            "ret20": round(m["ret20"], 2), "vol20": round(m["vol20"], 2),
            "ma20_dev": round(m["ma20_dev"], 2),
        })
    out = {
        "schema": "market-style-rotator.v1",
        "available": True,
        "warming": False,
        "as_of": target,
        "data_as_of": base_as_of,
        "sector_date": sec_avg.get("date", ""),
        "live": bool(cur.get("live")),
        "live_time": (use_live or {}).get("time") if cur.get("live") else None,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "top": {"key": top["key"], "name": top["name"], "score": top["score"],
                "osc_fit": top.get("osc_fit", ""), "lead": lead},
        "top3": [{"key": s["key"], "name": s["name"], "score": s["score"]} for s in top3],
        "styles": styles,
        "metrics": metrics_summary,
        "indices": index_rows,
        "regime": inputs.get("regime") or {},
        "note": "匹配度 0-100（不是概率/买卖信号）；指数为日线+盘中实时叠加，板块/涨跌停为最近完整日。",
    }
    return out


# ---------------------------------------------------------------- 周度口径
def _iso_week_bounds(date_text: str):
    """返回 (ISO周键, 周一日期, 周五日期)；date_text 必须 YYYY-MM-DD。"""
    d = datetime.strptime(_norm_date(date_text), "%Y-%m-%d").date()
    iso = d.isocalendar()
    key = f"{iso[0]}-W{iso[1]:02d}"
    mon = d - timedelta(days=d.weekday())
    fri = mon + timedelta(days=4)
    return key, mon.isoformat(), fri.isoformat()


def _week_of(date_text: str) -> str:
    return _iso_week_bounds(date_text)[0]


def compute_weekly_style_rotator(inputs: dict, weeks: int = 30,
                                 live: dict | None = None) -> dict:
    """按周计算风格轮动：每周取最后一个交易日（或本周实时日）做一次打分。

    返回：
      · 最新一周的完整 styles（用于当前展示）；
      · weeks: 最近 N 周摘要（week/week_start/week_end/as_of/top/top3/scores/metrics）；
      · details: {week_key: 该周完整 payload}（内部用，前端按周选择时取用）；
      · 周环比：每格 delta 改为相对**上一周**分数（不是上一交易日）。
    """
    inp = inputs or {}
    sh_dates = list((((inp.get("index_series") or {}).get("上证指数") or {}).get("dates") or []))
    live_date = _norm_date((live or {}).get("date"))
    all_dates = [d for d in sh_dates if d]
    if live_date and (not all_dates or live_date > all_dates[-1]):
        all_dates.append(live_date)
    all_dates = sorted(set(all_dates))
    if not all_dates:
        return {"schema": "market-style-rotator.weekly.v1", "mode": "weekly",
                "available": False, "styles": [], "weeks": [], "details": {},
                "error": "指数日线不足"}
    # 按 ISO 周分组，取每周最后一个交易日
    by_week = {}
    for d in all_dates:
        key, mon, fri = _iso_week_bounds(d)
        if key not in by_week or d > by_week[key]["date"]:
            by_week[key] = {"week": key, "week_start": mon, "week_end": fri, "date": d}
    groups = [by_week[k] for k in sorted(by_week)]
    if weeks and int(weeks) > 0:
        groups = groups[-int(weeks):]
    details = {}
    summaries = []
    for g in groups:
        wk, last_date = g["week"], g["date"]
        use_live = live if (live_date and live_date == last_date) else None
        payload = compute_style_rotator(inp, live=use_live, target_date=last_date)
        if not payload.get("available"):
            continue
        payload["week"] = wk
        payload["week_start"] = g["week_start"]
        payload["week_end"] = g["week_end"]
        payload["week_as_of"] = last_date
        payload["note"] = ("周度口径：每周取最后一个交易日打分；匹配度 0-100（不是概率/买卖信号）；"
                           "板块/涨跌停为当周最后一个完整日。")
        details[wk] = payload
        summaries.append({
            "week": wk,
            "week_start": g["week_start"],
            "week_end": g["week_end"],
            "as_of": last_date,
            "top": payload.get("top"),
            "top3": payload.get("top3"),
            "scores": {s["key"]: s["score"] for s in payload.get("styles") or []},
        })
    if not summaries:
        return {"schema": "market-style-rotator.weekly.v1", "mode": "weekly",
                "available": False, "styles": [], "weeks": [], "details": {},
                "error": "周度打分不可用"}
    # 周环比：把 delta 口径从「上一交易日」覆盖为「上一周」
    keys = [w["week"] for w in summaries]
    for i, wk in enumerate(keys):
        det = details[wk]
        prev_scores = summaries[i - 1]["scores"] if i > 0 else {}
        for st in det.get("styles") or []:
            ps = prev_scores.get(st["key"])
            st["prev_score"] = ps
            if ps is None:
                st["delta"] = None
                st["trend"] = "—"
            else:
                delta = round(st["score"] - ps, 1)
                st["delta"] = delta
                st["trend"] = "升温" if delta >= 1.0 else ("降温" if delta <= -1.0 else "持平")
            st["delta_basis"] = "week"
        det["week"] = wk
        det["delta_basis"] = "week"
    latest_week = keys[-1]
    latest = details[latest_week]
    # 当前周是否进行中：实时日/今天仍在本周内且尚未到周五收盘（只作 UI 标注，不改变打分）
    today = datetime.now().strftime("%Y-%m-%d")
    in_progress = bool(_week_of(today) == latest_week and today <= summaries[-1]["week_end"])
    latest.update({
        "schema": "market-style-rotator.weekly.v1",
        "mode": "weekly",
        "week": latest_week,
        "week_start": next((w["week_start"] for w in summaries if w["week"] == latest_week), ""),
        "week_end": next((w["week_end"] for w in summaries if w["week"] == latest_week), ""),
        "week_as_of": summaries[-1]["as_of"],
        "in_progress": in_progress,
        "update_mode": "weekly",
        "weeks": summaries,
        "details": details,
        "note": ("周度口径：每周取最后一个交易日打分；匹配度 0-100（不是概率/买卖信号）；"
                 "板块/涨跌停为当周最后一个完整日。"),
    })
    return latest


def weekly_month_view(inputs: dict, year: int, month: int, live: dict | None = None) -> dict:
    """按自然月筛选周度结果（周一~周五；跨月首尾周按落在该月的交易日归属）。"""
    res = compute_weekly_style_rotator(inputs, weeks=60, live=live)
    if not res.get("available"):
        return res
    start = f"{int(year):04d}-{int(month):02d}-01"
    nxt_y, nxt_m = (int(year) + 1, 1) if int(month) == 12 else (int(year), int(month) + 1)
    end = f"{nxt_y:04d}-{nxt_m:02d}-01"
    weeks = []
    details = {}
    for w in res.get("weeks") or []:
        if start <= w["week_start"] < end or start <= w["week_end"] < end or (w["week_start"] < start and w["week_end"] >= start):
            # 归入「有交易日落在本月」的周（完整细节按周一是否在月内或跨月首周）
            wk = w["week"]
            if wk in (res.get("details") or {}):
                weeks.append(w)
                details[wk] = res["details"][wk]
    return {"schema": "market-style-rotator.weekly.v1", "mode": "weekly",
            "month": f"{int(year):04d}-{int(month):02d}",
            "weeks": weeks, "details": details,
            "available": bool(weeks)}


if __name__ == "__main__":
    inp = load_inputs(allow_fetch=True)
    out = compute_style_rotator(inp)
    print(json.dumps({"as_of": out.get("as_of"), "top": out.get("top"),
                      "top3": out.get("top3"),
                      "metrics": out.get("metrics")}, ensure_ascii=False, indent=2))
    for s in out.get("styles", []):
        print(f"{s['rank']:2d} {s['name']:10s} {s['score']:5.1f} {s['trend']} {s['drivers']}")
