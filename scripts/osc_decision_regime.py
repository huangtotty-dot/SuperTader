# -*- coding: utf-8 -*-
"""OSC 当日 EOD regime sidecar：只读本地指数缓存，复用 GM 判定引擎。

生产示例（不会下单或推送）：
    python scripts/osc_decision_regime.py --date 2026-12-11

测试必须向 run_eod 注入 detect_fn 和临时 book_dir；本脚本不补写历史盘前记录。
缺缓存/旧输入会留 degraded/NA，不会用昨日输入冒充当日 EOD。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import logging
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_AUTO = os.path.join(ROOT, "execution", "auto")
for _path in (ROOT, _AUTO):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from oversold_gap_confirm.regime_sidecar import ENGINE, record_eod  # noqa: E402


def _local_gm_detect(root):
    """本地 daily_kline → GM 引擎；没有完整当日行时保留显式降级。"""
    import pandas as pd

    cache = os.path.join(str(root), "t_io", "cache", "daily_kline",
                         "index_sh000001.json")
    with open(cache, encoding="utf-8") as handle:
        payload = json.load(handle)
    rows = (payload or {}).get("rows") or []
    if not rows:
        raise ValueError("local_index_cache_empty")
    df = pd.DataFrame(rows)
    required = ("date", "open", "high", "low", "close", "volume")
    if any(column not in df.columns for column in required):
        raise ValueError("local_index_cache_columns_missing")
    df = df.loc[:, list(required)].copy()
    df["date"] = pd.to_datetime(df["date"], errors="raise").dt.strftime("%Y-%m-%d")
    for column in required[1:]:
        df[column] = pd.to_numeric(df[column], errors="raise")

    # W51 F-1：显式加载 _gm 内的 GM 判定引擎，避免 sys.modules['analysis'] 已缓存根目录
    # 旧版 analysis.index_regime（其签名是 index_code 而非 index_symbol）导致 TypeError。
    gm_root = os.path.join(ROOT, "execution", "auto", "_gm")
    gm_path = os.path.join(gm_root, "analysis", "index_regime.py")
    gm_params_path = os.path.join(gm_root, "config", "params.py")
    import types
    saved_config = sys.modules.get("config")
    saved_params = sys.modules.get("config.params")
    try:
        pkg = types.ModuleType("config")
        pkg.__path__ = [os.path.join(gm_root, "config")]
        pkg.__package__ = "config"
        p_spec = importlib.util.spec_from_file_location("config.params", gm_params_path)
        params_mod = importlib.util.module_from_spec(p_spec)
        sys.modules["config"] = pkg
        sys.modules["config.params"] = params_mod
        pkg.params = params_mod
        p_spec.loader.exec_module(params_mod)
        spec = importlib.util.spec_from_file_location("_w51_gm_index_regime", gm_path)
        if spec is None or spec.loader is None:
            raise ImportError("gm_index_regime_not_loadable")
        ir = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ir)
    finally:
        if saved_config is None:
            sys.modules.pop("config", None)
        else:
            sys.modules["config"] = saved_config
        if saved_params is None:
            sys.modules.pop("config.params", None)
        else:
            sys.modules["config.params"] = saved_params
    ir.GM_INDEX_CACHE = {"SHSE.000001": df}
    ir.GM_DATA_READY = True
    return ir.detect_index_regime


def _context_with_input_guard(context, date):
    """沿用 GM 的 eod 输入日期/版本闸；只审计，不重算 regime。"""
    ctx = dict(context or {})
    degraded_raw = ctx.get("degraded") or []
    degraded = ([degraded_raw] if isinstance(degraded_raw, str)
                else [str(item) for item in degraded_raw])
    if str(ctx.get("requested_date") or "") != str(date):
        degraded.append("wrong_round_context")
    if str(ctx.get("effective_date") or "") != str(date) \
            or str(ctx.get("input_last_date") or "") != str(date):
        degraded.append("stale_input")
    if not str(ctx.get("input_version") or "").startswith("sha256:"):
        degraded.append("input_version_missing")
    ctx["degraded"] = list(dict.fromkeys(degraded))
    return ctx


def run_eod(date, book_dir, gate_enabled=None, detect_fn=None, now=None, root=ROOT):
    """独立可测试入口；注入 detect_fn 时不读取缓存、不导入 GM、不联网。"""
    date = _dt.date.fromisoformat(str(date)[:10]).isoformat()
    error_traceback = None
    try:
        detector = detect_fn or _local_gm_detect(root)
        regime, _score, context = detector(
            as_of=date, force=True, mode="eod", index_symbol="SHSE.000001")
        market = dict(context or {})
        if not market.get("regime"):
            market["regime"] = getattr(regime, "value", regime)
        market = _context_with_input_guard(market, date)
    except Exception as exc:
        error_traceback = traceback.format_exc()
        logging.getLogger("osc_decision_regime").error(
            "EOD regime detect failed full traceback:\n%s", error_traceback)
        market = {"requested_date": date, "mode": "eod", "index_symbol": "SHSE.000001",
                  "regime": None, "effective_date": None, "input_last_date": None,
                  "input_version": None,
                  "degraded": ["detect_or_local_cache_error:%s" % type(exc).__name__],
                  "diagnostic_traceback": error_traceback}
    result = record_eod(book_dir, date, market, gate_enabled=gate_enabled,
                        now=now, engine=ENGINE)
    if error_traceback is not None:
        result["diagnostic_traceback"] = error_traceback
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=_dt.date.today().isoformat())
    parser.add_argument("--root", default=ROOT, help="只读本地指数缓存的项目根/夹具根")
    parser.add_argument("--book-dir", default=None,
                        help="默认 <root>/t_io/state/weak_strong_book；测试必须给临时目录")
    parser.add_argument("--gate-enabled", action="store_true", default=None,
                        help="显式覆盖为 True；默认继承同日 premarket 的真实闸状态")
    args = parser.parse_args(argv)
    book_dir = args.book_dir or os.path.join(
        args.root, "t_io", "state", "weak_strong_book")
    result = run_eod(args.date, book_dir, gate_enabled=args.gate_enabled,
                     root=args.root)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))
    if result.get("status") not in ("appended", "duplicate_ok"):
        raise SystemExit(2)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
