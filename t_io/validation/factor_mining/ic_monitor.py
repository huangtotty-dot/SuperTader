# -*- coding: utf-8 -*-
"""S3 监控线：选股因子 roll60 IC 衰减监控（增量日更，供每日复盘调用）。

背景：D1 衰减归因（doc/experiment/2026-10-10_S2_后半段衰减归因.md）发现
短名单选股因子 2026-02-24 后结构性衰减、2026-08 起修复。防御机制：
    某因子 roll60 IC < 0 持续 >= 20 个交易日 → 告警（建议该因子权重减半）
    连续 < 0 达 10 日 → 预警（提前关注）
本脚本把这个规则工程化为可每日增量运行的监控线。

IC 口径（与 fullhist_robustness_2026-10-09 / decay_diag 完全一致，不为结果调参）：
    因子：REV10 / GAP / AMOUNT_CHG_inv / PRICE_POS60_inv（方向统一做多）
    前瞻收益 buy_open h=5：open(t+6)/open(t+1)-1（T+1 开盘买，持有 5 日后开盘卖）
    过滤器：上市>=120 交易日 + AMOUNT20>=5000 万 + 剔停牌(volume=0) + 剔ST
    RankIC：按日截面 Spearman（组内平均秩 + pearson），覆盖率下限 30 只
    roll60：rolling(60, min_periods=40).mean()（同 decay_diag）

复用（只读 import，不修改）：
    ic_layer.load_panel / evaluate_factor
    volatility_screen._prep_panel / load_universe
    daily_selection_screen.compute_factor_series / build_tradable_mask /
        apply_filter / to_factor_frame

CLI（单命令 <300s；首次全量重算约 2~4 分钟，日常增量走窗口面板缓存秒级）：
    python ic_monitor.py --date 2026-09-17              # 增量更新到指定日
    python ic_monitor.py --date 2026-09-17 --rebuild    # 清空缓存全量重算
    python ic_monitor.py --date 2026-09-17 --validate   # 与官方IC/decay_diag对拍
    python ic_monitor.py --start 2024-03-05 --warn 10 --alarm 20

产物（t_io/validation/factor_mining/results/ic_monitor/）：
    ic_daily_h5.csv        日度 IC 存储（宽表，增量追加）
    roll60_ic.csv          roll60 IC 序列 + 各因子连续<0天数
    monitor_status.json    最新告警状态（复盘程序读这个）
    ic_roll60_monitor.png  四因子 roll60 走势图（中文标注）
    validation.json        --validate 对拍结果
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ic_layer import evaluate_factor, load_panel, _forward_returns  # noqa: E402
from volatility_screen import _prep_panel, load_universe  # noqa: E402
from daily_selection_screen import (  # noqa: E402
    apply_filter,
    build_tradable_mask,
    compute_factor_series,
    to_factor_frame,
)

WORKSPACE = Path(__file__).resolve().parents[3]
PANEL_DIR = WORKSPACE / "t_io" / "validation" / "xsection" / "panel"
OUT = Path(__file__).resolve().parent / "results" / "ic_monitor"
FH_DIR = Path(__file__).resolve().parent / "results" / "fullhist_robustness_2026-10-09"
DECAY_DIR = Path(__file__).resolve().parent / "results" / "decay_diag"

FACTORS = ["REV10", "GAP", "AMOUNT_CHG_inv", "PRICE_POS60_inv"]
H = 5                      # 前瞻持有期（buy_open h5）
FWD_NEED = 1 + H           # t 日 IC 需要 t+1..t+6 共 6 行后续 open
MIN_COVERAGE = 30          # 截面覆盖率下限（同官方）
ROLL_WIN = 60
ROLL_MINP = 40             # 同 decay_diag
WARMUP_CAL_DAYS = 300      # 面板截断缓冲（>120 交易日上市闸 + 60 日因子窗）

IC_STORE = OUT / "ic_daily_h5.csv"
ROLL_CSV = OUT / "roll60_ic.csv"
STATUS_JSON = OUT / "monitor_status.json"
PNG_OUT = OUT / "ic_roll60_monitor.png"
TMP = OUT / "_tmp"
PANEL_CKPT = TMP / "panel_win.parquet"
PANEL_META = TMP / "panel_win_meta.json"


def _new_run_id() -> str:
    return f"{pd.Timestamp.now().strftime('%Y%m%dT%H%M%S_%f')}_{uuid.uuid4().hex[:8]}"


def _read_status(path: Path) -> dict:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _payload_sha256(payload: dict) -> str | None:
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(raw).hexdigest()


def _atomic_status(path: Path, payload: dict) -> None:
    """复用数据内核的严格 JSON + fsync + 原子替换，不写生产交易状态。"""
    if str(WORKSPACE) not in sys.path:
        sys.path.insert(0, str(WORKSPACE))
    from core.data_kernel.store import atomic_json
    atomic_json(Path(path), payload)


def _last_success(previous: dict) -> dict | None:
    if previous.get("data_status") == "ready":
        return {k: previous.get(k) for k in (
            "generated_at", "attempted_at", "run_id", "as_of", "data_status",
            "ic_end", "panel_end", "expected_panel_end")} | {
                "status_sha256": _payload_sha256(previous)}
    old = previous.get("last_success")
    return dict(old) if isinstance(old, dict) else None


def _publish_failure_status(*, as_of, run_id: str, attempted_at: str,
                            stage: str, exc: Exception, previous_status: dict,
                            calendar: dict | None = None, panel_end=None,
                            expected_panel_end=None, ic_end=None) -> dict:
    """失败也留下目标日当前状态和不可变 attempt；许可始终 fail-closed。"""
    previous = previous_status if isinstance(previous_status, dict) else {}
    as_of_ts = pd.Timestamp(as_of).normalize()
    expected_ts = pd.Timestamp(expected_panel_end or as_of_ts).normalize()
    panel_ts = pd.Timestamp(panel_end).normalize() if panel_end is not None else None
    ic_ts = pd.Timestamp(ic_end).normalize() if ic_end is not None else None
    old_factors = previous.get("factors") if isinstance(previous.get("factors"), dict) else {}
    factors = {}
    for name in FACTORS:
        row = dict(old_factors.get(name) or {})
        row["candidate_weight_mult"] = None
        row["suggested_weight_mult"] = None
        factors[name] = row
    old_overall = previous.get("overall") if isinstance(previous.get("overall"), dict) else {}
    historical_alarm = list(old_overall.get("historical_alarm_factors")
                            or old_overall.get("alarm_factors") or [])
    historical_warn = list(old_overall.get("historical_warn_factors")
                           or old_overall.get("warn_factors") or [])
    error_text = str(exc)[:500]
    cal = {
        "verified": bool((calendar or {}).get("calendar_verified", False)),
        "source": (calendar or {}).get("calendar_source", "unavailable_due_to_failure"),
        "reason": (calendar or {}).get("calendar_reason") or f"{stage}_failed",
    }
    status = {
        "schema": 1,
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "attempted_at": attempted_at,
        "run_id": run_id,
        "status": "failed",
        "as_of": str(as_of_ts.date()),
        "ic_end": str(ic_ts.date()) if ic_ts is not None else None,
        "panel_end": str(panel_ts.date()) if panel_ts is not None else None,
        "expected_panel_end": str(expected_ts.date()),
        "stale": (bool(panel_ts < expected_ts) if panel_ts is not None else None),
        "data_status": "ic_calculation_failed",
        "failed_stage": stage,
        "error_type": type(exc).__name__,
        "error": error_text,
        "calendar": cal,
        "params": dict(previous.get("params") or {}),
        "factors": factors,
        "overall": {
            "any_alarm": False,
            "alarm_factors": [],
            "warn_factors": [],
            "historical_alarm_factors": historical_alarm,
            "historical_warn_factors": historical_warn,
            "production_weight_change_allowed": False,
            "action": (f"IC 监控失败（{stage}，{type(exc).__name__}: {error_text}）；"
                       "禁止据此调整生产权重"),
        },
        "data_gate": {
            "consumption": "block", "allowed": False,
            "reasons": ["ic_monitor_failed"], "dataset_id": "ic.monitor",
            "trade_date": str(as_of_ts.date()), "revision": None,
        },
        "last_success": _last_success(previous),
    }
    attempt_path = STATUS_JSON.parent / "attempts" / f"{as_of_ts.date()}_{run_id}.json"
    status["failure_attempt_path"] = str(attempt_path)
    _atomic_status(attempt_path, status)
    _atomic_status(STATUS_JSON, status)
    return status


# D1 归因确认的结构拐点（仅用于图上标注，不参与判定逻辑）
BP_ANNOTATE = "2026-02-24"


# ---------------------------------------------------------------------------
# 面板加载（带窗口缓存：日常增量运行不必每次读 9.7M 行全量分片）
# ---------------------------------------------------------------------------
def _shards_newer_than_ckpt() -> bool:
    """任一面板分片比缓存新 → 缓存失效（面板被刷新过）。"""
    if not PANEL_CKPT.exists():
        return True
    ckpt_mt = PANEL_CKPT.stat().st_mtime
    shard_dir = PANEL_DIR / "shards"
    files = list(shard_dir.glob("*.parquet")) if shard_dir.is_dir() else []
    files += [p for p in PANEL_DIR.glob("*.parquet") if p.name != "universe.parquet"]
    return any(p.stat().st_mtime > ckpt_mt for p in files)


def _load_window_panel(need_start: pd.Timestamp, need_end: pd.Timestamp) -> pd.DataFrame:
    """返回 [need_start - 已在截断时处理, need_end] 覆盖的预处理后窗口面板。

    缓存命中条件：缓存起点 <= need_start 且缓存终点 >= need_end，
    且面板分片不比缓存新。缓存未命中：全量 load_panel 后按 need_start
    截断并写缓存。
    """
    if PANEL_CKPT.exists() and PANEL_META.exists():
        meta = json.loads(PANEL_META.read_text(encoding="utf-8"))
        if (pd.Timestamp(meta["date_min"]) <= need_start
                and pd.Timestamp(meta["date_max"]) >= need_end
                and not _shards_newer_than_ckpt()):
            df = pd.read_parquet(PANEL_CKPT)
            df["date"] = pd.to_datetime(df["date"])
            print(f"[panel] 命中窗口缓存 {meta['date_min']}~{meta['date_max']} "
                  f"({len(df):,} 行)", flush=True)
            return df
        print("[panel] 缓存窗口不覆盖本次需求，重建 ...", flush=True)

    t0 = time.perf_counter()
    print(f"[panel] 全量加载 <- {PANEL_DIR}", flush=True)
    panel = _prep_panel(load_panel(str(PANEL_DIR)))
    print(f"[panel] {panel['symbol'].nunique()} 只, {len(panel):,} 行, "
          f"{panel['date'].min().date()}~{panel['date'].max().date()} "
          f"({time.perf_counter() - t0:.0f}s)", flush=True)
    win = panel[panel["date"] >= need_start].reset_index(drop=True)
    TMP.mkdir(parents=True, exist_ok=True)
    win.to_parquet(PANEL_CKPT, index=False)
    PANEL_META.write_text(json.dumps(
        {"date_min": str(win["date"].min().date()),
         "date_max": str(win["date"].max().date()),
         "rows": int(len(win))}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[panel] 窗口截断至 >= {need_start.date()} 并写缓存 "
          f"({len(win):,} 行)", flush=True)
    return win


# ---------------------------------------------------------------------------
# 日度 IC 增量计算
# ---------------------------------------------------------------------------
def _compute_ic(panel: pd.DataFrame, universe, date_min: pd.Timestamp,
                date_max: pd.Timestamp) -> pd.DataFrame:
    """在窗口面板上算四因子 buy_open h5 日度 RankIC，返回宽表（索引=date）。"""
    t0 = time.perf_counter()
    factors = compute_factor_series(panel)
    mask = build_tradable_mask(panel, factors, universe)
    factors_f = apply_filter(factors, mask)
    factors_f["AMOUNT_CHG_inv"] = -factors_f["AMOUNT_CHG"]
    factors_f["PRICE_POS60_inv"] = -factors_f["PRICE_POS60"]
    print(f"[factor] 因子+过滤完成 ({time.perf_counter() - t0:.0f}s), "
          f"可交易 {int(mask.sum()):,}/{len(mask):,} 行", flush=True)

    out = {}
    for name in FACTORS:
        t1 = time.perf_counter()
        fdf = to_factor_frame(factors_f, name)
        fdf = fdf[(fdf["date"] >= date_min) & (fdf["date"] <= date_max)]
        ev = evaluate_factor(fdf, panel, horizons=(H,), min_coverage=MIN_COVERAGE)
        ic = ev[H]["buy_open"]["ic_series"]
        ic = ic[(ic.index >= date_min) & (ic.index <= date_max)]
        out[name] = ic
        print(f"[ic] {name}: {len(ic)} 日, mean={ic.mean():+.4f} "
              f"({time.perf_counter() - t1:.0f}s)", flush=True)
    df = pd.DataFrame(out)
    df.index.name = "date"
    return df.sort_index()


def _latest_ic_end(panel: pd.DataFrame, as_of: pd.Timestamp) -> pd.Timestamp | None:
    """按真实 buy_open 前瞻覆盖选择末端，忽略只有零星股票的部分尾日。"""
    forward = _forward_returns(panel, (H,))
    coverage = forward.groupby("date")[f"buy_open_{H}"].count()
    coverage = coverage[(coverage.index <= as_of) & (coverage >= MIN_COVERAGE)]
    return pd.Timestamp(coverage.index.max()) if len(coverage) else None


def update_ic_store(as_of: pd.Timestamp, start: pd.Timestamp,
                    rebuild: bool, with_panel_end: bool = False) -> tuple:
    """增量维护日度 IC 存储；可选同时返回面板实际末端，供陈旧度判定。"""
    store = pd.DataFrame()
    if IC_STORE.exists() and not rebuild:
        store = pd.read_csv(IC_STORE, index_col=0, parse_dates=True)
        store = store.reindex(columns=FACTORS)

    # 目标 IC 末端：as_of 往前 6 个面板交易日（buy_open h5 需要 t+6 open）
    # 需要面板交易日历；窗口面板加载后确定（need_end=as_of，面板刷新会触发缓存重建）
    first_missing = start if store.empty else store.index.max() + pd.Timedelta(days=1)
    need_start = first_missing - pd.Timedelta(days=WARMUP_CAL_DAYS)
    panel = _load_window_panel(need_start, as_of)

    cal = pd.DatetimeIndex(sorted(panel["date"].unique()))
    cal = cal[cal <= min(as_of, cal.max())]
    if len(cal) < FWD_NEED + 1:
        raise RuntimeError(f"面板交易日不足（{len(cal)} 天），无法计算 h{H} 前瞻 IC")
    ic_end = _latest_ic_end(panel, as_of)
    if ic_end is None:
        raise RuntimeError(f"面板没有覆盖至少 {MIN_COVERAGE} 只股票的完整 h{H} 前瞻截面")
    print(f"[cal] 面板末端 {cal.max().date()}, as_of={as_of.date()}, "
          f"最新可算 IC 日 = {ic_end.date()}（按真实前瞻覆盖）", flush=True)

    if store.empty:
        missing_min, missing_max = start, ic_end
    else:
        missing_min = max(store.index.max() + pd.Timedelta(days=1), start)
        missing_max = ic_end

    if missing_min <= missing_max:
        new_ic = _compute_ic(panel, load_universe(PANEL_DIR),
                             pd.Timestamp(missing_min), pd.Timestamp(missing_max))
        if len(new_ic):
            store = pd.concat([store, new_ic])
            store = store[~store.index.duplicated(keep="last")].sort_index()
            print(f"[store] 新增 {len(new_ic)} 日 "
                  f"({new_ic.index.min().date()}~{new_ic.index.max().date()})", flush=True)
    else:
        print("[store] 无新增交易日，直接复用既有存储", flush=True)

    store = store[store.index >= start]
    if store.empty:
        raise RuntimeError(
            f"IC 存储为空：监控起点 {start.date()} 晚于最新可算 IC 日 "
            f"{ic_end.date()}，请检查 --start/--date 参数")
    OUT.mkdir(parents=True, exist_ok=True)
    store.to_csv(IC_STORE, encoding="utf-8")
    print(f"[store] 存储 {len(store)} 日 -> {IC_STORE}", flush=True)
    if with_panel_end:
        return store, ic_end, pd.Timestamp(cal.max())
    return store, ic_end


# ---------------------------------------------------------------------------
# roll60 + 连续<0 计数 + 告警状态
# ---------------------------------------------------------------------------
def _consec_neg(s: pd.Series) -> pd.Series:
    """每个时点上「截至当日 roll60 连续 <0 的天数」（NaN/正数都清零）。"""
    neg = (s < 0).astype(int)
    # 经典连续计数：按「非负段」分组累加
    grp = neg.ne(neg.shift()).cumsum()
    return neg.groupby(grp).cumsum().where(neg == 1, 0)


def build_monitor(store: pd.DataFrame, ic_end: pd.Timestamp, as_of: pd.Timestamp,
                  warn_days: int, alarm_days: int,
                  panel_end: pd.Timestamp | None = None,
                  expected_panel_end: pd.Timestamp | None = None,
                  calendar_verified: bool = True,
                  calendar_source: str = "unspecified",
                  calendar_reason: str | None = None,
                  run_id: str | None = None,
                  attempted_at: str | None = None) -> dict:
    """生成 IC 状态；面板或日历不合时点数可以展示，但绝不输出生产调权建议。

    h5 的 ``ic_end`` 自然落后面板六个交易日，不属于陈旧。stale 只比较面板实际
    末端与预期末端；末端未知、越过 as_of、或交易日历未核验同样 fail-closed。
    """
    panel_end_ts = pd.Timestamp(panel_end) if panel_end is not None else None
    expected_ts = (pd.Timestamp(expected_panel_end) if expected_panel_end is not None
                   else pd.Timestamp(as_of))
    panel_stale = panel_end_ts is None or panel_end_ts < expected_ts
    panel_ahead = panel_end_ts is not None and panel_end_ts > expected_ts
    panel_exact = panel_end_ts is not None and panel_end_ts == expected_ts
    panel_usable = panel_exact and bool(calendar_verified)
    data_status = ("panel_end_unknown" if panel_end_ts is None else
                   "stale_panel" if panel_stale else
                   "panel_ahead_of_as_of" if panel_ahead else
                   "calendar_unverified" if not calendar_verified else "ready")

    roll = store.rolling(ROLL_WIN, min_periods=ROLL_MINP).mean()
    consec = pd.DataFrame({f: _consec_neg(roll[f]) for f in FACTORS})

    out_df = roll.copy()
    out_df.columns = [f"roll60_{c}" for c in out_df.columns]
    for f in FACTORS:
        out_df[f"consec_neg_{f}"] = consec[f].astype(int)
    out_df.index.name = "date"
    out_df.to_csv(ROLL_CSV, encoding="utf-8")
    print(f"[roll60] -> {ROLL_CSV}", flush=True)

    def status_of(n: int) -> str:
        if n >= alarm_days:
            return "告警"
        if n >= warn_days:
            return "预警"
        return "正常"

    factors_status = {}
    for f in FACTORS:
        r = roll[f].dropna()
        c = consec[f]
        last_date = r.index.max() if len(r) else None
        last_roll = float(r.iloc[-1]) if len(r) else None
        n_neg = int(c.loc[last_date]) if last_date is not None else 0
        alarm_mask = c >= alarm_days
        factors_status[f] = {
            "last_date": str(last_date.date()) if last_date is not None else None,
            "ic_last": round(float(store[f].dropna().iloc[-1]), 4) if store[f].notna().any() else None,
            "ic_mean20": round(float(store[f].dropna().iloc[-20:].mean()), 4) if store[f].notna().any() else None,
            "roll60": round(last_roll, 4) if last_roll is not None else None,
            "consec_neg_days": n_neg,
            "status": status_of(n_neg),
            # 本脚本只产出候选值；是否允许调权由 S1/IC 完整版本闭包统一裁决。
            # 即使 panel 新鲜，scores/nav parity 或 GM 尚未闭合并不能直接放行。
            "candidate_weight_mult": ((0.5 if n_neg >= alarm_days else 1.0)
                                      if panel_usable else None),
            "suggested_weight_mult": None,
            "hist_alarm_days": int(alarm_mask.sum()),
            "hist_max_consec_neg": int(c.max()),
            "hist_last_alarm_date": (str(c.index[alarm_mask].max().date())
                                     if alarm_mask.any() else None),
        }

    alarm_now = [f for f, s in factors_status.items() if s["status"] == "告警"]
    warn_now = [f for f, s in factors_status.items() if s["status"] == "预警"]
    if not panel_usable:
        if panel_exact and not calendar_verified:
            action = (f"交易日历未核验（{calendar_source}，{calendar_reason or 'unknown'}）；"
                      "禁止据此调整生产权重，请先核验本地指数交易日历")
        else:
            action = (f"面板末端 {panel_end_ts.date() if panel_end_ts is not None else '未知'}，"
                      f"预期 {expected_ts.date()}（{data_status}）；禁止据此调整生产权重，"
                      "请先更新并核验面板")
    elif alarm_now:
        action = (f"{'/'.join(alarm_now)} roll60 IC 连续<0 ≥{alarm_days}日 → "
                  "候选权重系数已生成；须等待 S1/IC 同版本门禁放行，当前禁止调权")
    elif warn_now:
        action = (f"{'/'.join(warn_now)} 连续<0 ≥{warn_days}日，进入预警观察；"
                  "生产许可仍由统一版本门禁裁决")
    else:
        action = "无动作"

    status = {
        "generated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "attempted_at": attempted_at or pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "run_id": run_id or _new_run_id(),
        "as_of": str(as_of.date()),
        "ic_end": str(ic_end.date()),
        "panel_end": str(panel_end_ts.date()) if panel_end_ts is not None else None,
        "expected_panel_end": str(expected_ts.date()),
        "stale": bool(panel_stale),
        "data_status": data_status,
        "calendar": {"verified": bool(calendar_verified), "source": calendar_source,
                     "reason": calendar_reason},
        "params": {"h": H, "forward": "buy_open open(t+6)/open(t+1)-1",
                   "roll_win": ROLL_WIN, "roll_min_periods": ROLL_MINP,
                   "warn_days": warn_days, "alarm_days": alarm_days,
                   "min_coverage": MIN_COVERAGE,
                   "freshness_rule": "panel_end 必须等于 expected_panel_end 且 calendar.verified=true；h5 的 ic_end 自然滞后不算 stale",
                   "monitor_start": str(store.index.min().date())},
        "factors": factors_status,
        "overall": {"any_alarm": bool(alarm_now) and panel_usable,
                    "alarm_factors": alarm_now if panel_usable else [],
                    "warn_factors": warn_now if panel_usable else [],
                    "historical_alarm_factors": alarm_now if not panel_usable else [],
                    "historical_warn_factors": warn_now if not panel_usable else [],
                    # 独立运行监控永不授予生产许可；publish_s1_ic_snapshot 才能投影放行。
                    "production_weight_change_allowed": False,
                    "action": action},
    }
    _atomic_status(STATUS_JSON, status)
    print(f"[status] -> {STATUS_JSON}", flush=True)
    return status


# ---------------------------------------------------------------------------
# 走势图（中文标注，CJK 字体）
# ---------------------------------------------------------------------------
def plot_monitor(store: pd.DataFrame, status: dict) -> None:
    import matplotlib
    matplotlib.use("Agg")
    try:
        sys.path.insert(0, str(Path(sys.executable).resolve().parent.parent.parent))
        from daimon_runtime import setup_plot
        setup_plot()
    except Exception:
        matplotlib.rcParams["font.sans-serif"] = [
            "Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
        matplotlib.rcParams["axes.unicode_minus"] = False
    import matplotlib.pyplot as plt

    roll = store.rolling(ROLL_WIN, min_periods=ROLL_MINP).mean()
    alarm_days = status["params"]["alarm_days"]
    bp = pd.Timestamp(BP_ANNOTATE)
    colors = {"正常": "#3a7d44", "预警": "#c8862a", "告警": "#b03a2e"}

    fig, axes = plt.subplots(2, 2, figsize=(13, 8), sharex=True)
    for ax, f in zip(axes.ravel(), FACTORS):
        r = roll[f]
        ax.plot(r.index, r.values, lw=1.4, color="#33527a", label="roll60 IC")
        ax.axhline(0, color="#888", lw=0.8, ls="--")
        ax.fill_between(r.index, r.values, 0, where=(r.values < 0),
                        color="#b03a2e", alpha=0.18, interpolate=True)
        # 历史告警段（连续<0 ≥ alarm_days）标红点
        c = _consec_neg(r)
        am = c >= alarm_days
        if am.any():
            ax.scatter(r.index[am], r.values[am], s=8, color="#b03a2e",
                       zorder=3, label=f"告警段(≥{alarm_days}日)")
        if r.index.min() <= bp <= r.index.max():
            ax.axvline(bp, color="#c8862a", lw=1.0, ls=":",
                       label="结构拐点 2026-02-24")
        st = status["factors"][f]
        ax.set_title(f"{f}  ｜ 当前: {st['status']}（连续<0 {st['consec_neg_days']}日, "
                     f"roll60={st['roll60']:+.3f}）",
                     color=colors[st["status"]], fontsize=11)
        ax.legend(loc="upper left", fontsize=8)
        ax.grid(alpha=0.25)
        ax.set_ylabel("roll60 IC")
    fig.suptitle(
        f"选股因子 roll60 IC 衰减监控（buy_open h{H} RankIC，滚动{ROLL_WIN}日）"
        f"　截至 {status['ic_end']}", fontsize=13)
    fig.autofmt_xdate()
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(PNG_OUT, dpi=140, bbox_inches="tight")
    plt.close(fig)
    print(f"[png] -> {PNG_OUT}", flush=True)


# ---------------------------------------------------------------------------
# 对拍验证：官方 ic_daily CSV + decay_diag rolling60
# ---------------------------------------------------------------------------
def validate(store: pd.DataFrame) -> dict:
    res = {"ic_vs_official": {}, "roll60_vs_decay_diag": {}}
    roll = store.rolling(ROLL_WIN, min_periods=ROLL_MINP).mean()
    for f in FACTORS:
        off_csv = FH_DIR / f"ic_daily_{f}_h{H}.csv"
        if off_csv.exists():
            off = pd.read_csv(off_csv, index_col=0, parse_dates=True)["ic"]
            ov = store[f].dropna().index.intersection(off.dropna().index)
            if len(ov) >= 30:
                a, b = store[f].loc[ov], off.loc[ov]
                res["ic_vs_official"][f] = {
                    "overlap_days": int(len(ov)),
                    "corr": round(float(a.corr(b)), 4),
                    "mean_abs_diff": round(float((a - b).abs().mean()), 5),
                }
        dd_csv = DECAY_DIR / "rolling60_ic_4factors.csv"
        if dd_csv.exists():
            dd = pd.read_csv(dd_csv, index_col=0, parse_dates=True)[f]
            ov = roll[f].dropna().index.intersection(dd.dropna().index)
            if len(ov) >= 30:
                a, b = roll[f].loc[ov], dd.loc[ov]
                res["roll60_vs_decay_diag"][f] = {
                    "overlap_days": int(len(ov)),
                    "corr": round(float(a.corr(b)), 4),
                    "mean_abs_diff": round(float((a - b).abs().mean()), 5),
                }
    (OUT / "validation.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[validate] " + json.dumps(res, ensure_ascii=False), flush=True)
    return res


# ---------------------------------------------------------------------------
def resolve_as_of(today=None, cache_dir=None) -> dict:
    """由独立交易所日历解析目标交易日，不读取待验收行情缓存。

    ``cache_dir`` 仅为旧调用兼容保留。日历回答“目标日应为哪天”；GM／面板是否
    已经到齐由后续数据质量闸判断，二者不再互相冒充。
    """
    from datetime import datetime, time as dtime
    from core.data_kernel.calendar import get_calendar
    try:
        # 测试／历史调用传的是“参考日期”，包含当日；生产空调用仍按真实收盘时刻。
        now = pd.Timestamp(today).to_pydatetime() if today is not None else datetime.now()
        close_time = dtime(0, 0) if today is not None else dtime(15, 0)
        d = get_calendar().latest_completed(now, close_time=close_time)
        return {"as_of": pd.Timestamp(d), "calendar_verified": True,
                "calendar_source": "sse_calendar",
                "calendar_path": str(get_calendar().config_path),
                "calendar_reason": None}
    except Exception as exc:
        d = pd.Timestamp(today).normalize() if today is not None else pd.Timestamp.now().normalize()
        return {"as_of": d, "calendar_verified": False,
                "calendar_source": "calendar_unverified", "calendar_path": None,
                "calendar_reason": str(exc)[:300]}


def _default_as_of(today=None, cache_dir=None) -> pd.Timestamp:
    """兼容旧调用：只返回日期；生产 ``main()`` 同时消费可信度和来源元数据。"""
    return resolve_as_of(today=today, cache_dir=cache_dir)["as_of"]


def _main_impl(context=None) -> None:
    context = context if isinstance(context, dict) else {}
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="roll60 IC 衰减监控线")
    ap.add_argument("--date", default=None,
                    help="截至日期 YYYY-MM-DD；显式指定用于历史回放，默认从本地已完成指数日线解析")
    ap.add_argument("--start", default="2024-03-05",
                    help="监控窗起点（默认 2024-03-05，与 D1 归因主窗对齐）")
    ap.add_argument("--warn", type=int, default=10, help="预警阈值：连续<0天数")
    ap.add_argument("--alarm", type=int, default=20,
                    help="告警阈值：连续<0天数（→建议权重减半）")
    ap.add_argument("--rebuild", action="store_true", help="清空存储与面板缓存重算")
    ap.add_argument("--validate", action="store_true",
                    help="与官方 ic_daily / decay_diag rolling60 对拍")
    ap.add_argument("--no-plot", action="store_true")
    args = ap.parse_args()
    context["stage"] = "rebuild" if args.rebuild else "resolve_calendar"
    context["as_of"] = (pd.Timestamp(args.date).normalize() if args.date
                        else pd.Timestamp.now().normalize())

    if args.rebuild:
        for p in (IC_STORE, PANEL_CKPT, PANEL_META):
            if p.exists():
                p.unlink()
        print("[rebuild] 已清空 IC 存储与面板窗口缓存", flush=True)

    start = pd.Timestamp(args.start)
    context["stage"] = "resolve_calendar"
    if args.date:
        from core.data_kernel.calendar import get_calendar
        calendar = get_calendar().resolve(as_of=args.date)
        calendar["as_of"] = pd.Timestamp(calendar["as_of"])
        as_of = calendar["as_of"]
    else:
        calendar = resolve_as_of()
        as_of = calendar["as_of"]
        print(f"[cal] 预期面板末端={as_of.date()} source={calendar['calendar_source']} "
              f"verified={calendar['calendar_verified']}", flush=True)

    context["calendar"] = calendar
    context["as_of"] = as_of

    t0 = time.perf_counter()
    context["stage"] = "update_ic_store"
    store, ic_end, panel_end = update_ic_store(
        as_of, start, args.rebuild, with_panel_end=True)
    context["ic_end"] = ic_end
    context["panel_end"] = panel_end
    context["stage"] = "build_monitor"
    status = build_monitor(store, ic_end, as_of, args.warn, args.alarm,
                           panel_end=panel_end, expected_panel_end=as_of,
                           calendar_verified=calendar["calendar_verified"],
                           calendar_source=calendar["calendar_source"],
                           calendar_reason=calendar.get("calendar_reason"),
                           run_id=context.get("run_id"),
                           attempted_at=context.get("attempted_at"))
    if not args.no_plot:
        context["stage"] = "plot_monitor"
        plot_monitor(store, status)
    if args.validate:
        context["stage"] = "validate"
        validate(store)

    print("\n== 监控状态汇总 =", flush=True)
    for f in FACTORS:
        s = status["factors"][f]
        print(f"  {f:<16} roll60={s['roll60']:+.4f} 连续<0 {s['consec_neg_days']:>2}日 "
              f"-> {s['status']} (权重系数建议 x{s['suggested_weight_mult']}) "
              f"| 历史告警 {s['hist_alarm_days']} 日, 最深连负 {s['hist_max_consec_neg']} 日",
              flush=True)
    print(f"  总体: {status['overall']['action']}", flush=True)
    print(f"[done] 总耗时 {time.perf_counter() - t0:.0f}s, 产物 -> {OUT}", flush=True)


def main() -> None:
    """运行监控；任何计算／发布异常均留下失败证据并保留非零退出。"""
    run_id = _new_run_id()
    context = {
        "run_id": run_id,
        "attempted_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "stage": "resolve_calendar",
        "as_of": pd.Timestamp.now().normalize(),
    }
    previous_status = _read_status(STATUS_JSON)
    try:
        return _main_impl(context)
    except Exception as exc:
        as_of = pd.Timestamp(context.get("as_of") or pd.Timestamp.now()).normalize()
        try:
            _publish_failure_status(
                as_of=as_of, run_id=run_id,
                attempted_at=context["attempted_at"],
                stage=context.get("stage") or "unknown", exc=exc,
                previous_status=previous_status,
                calendar=context.get("calendar"),
                panel_end=context.get("panel_end"),
                expected_panel_end=as_of, ic_end=context.get("ic_end"))
        except Exception as status_exc:
            print(f"[status] 失败状态落盘也失败: {type(status_exc).__name__}: {status_exc}",
                  file=sys.stderr, flush=True)
        raise


if __name__ == "__main__":
    main()
