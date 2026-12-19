# -*- coding: utf-8 -*-
"""fake GM API/context 驱动：不连真实终端，验证回测适配器完整状态机。

由 test_osc_gap_pit1_gm_adapter.py 以子进程方式调用，输出一行 `RESULT {json}`。
不写生产目录；全部产物落在临时目录的 t_io/validation/... 下。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core import osc_gap_pit1_gm_adapter as A  # noqa: E402


class FakeAPI:
    MODE_LIVE = 1
    MODE_BACKTEST = 2
    ADJUST_PREV = 1
    OrderType_Market = 2
    OrderSide_Buy = 1
    OrderSide_Sell = 2
    PositionEffect_Open = 1
    PositionEffect_Close = 2

    def __init__(self):
        self.subscribed = []
        self.order_calls = []
        self._next = 0
        self._entry_bars = {
            "000001": {"eob": "2026-12-18 10:00:00", "open": 9.5, "high": 9.55,
                       "low": 9.45, "close": 9.5, "volume": 100000.0, "amount": 950000.0},
            "000002": {"eob": "2026-12-18 10:00:00", "open": 10.1, "high": 10.15,
                       "low": 10.05, "close": 10.1, "volume": 100000.0, "amount": 1010000.0},
            "000003": {"eob": "2026-12-18 10:00:00", "open": 10.2, "high": 10.25,
                       "low": 10.15, "close": 10.2, "volume": 100000.0, "amount": 1020000.0},
        }

    def subscribe(self, **kwargs):
        self.subscribed.append(kwargs)

    def history_n(self, symbol, frequency, count, end_time=None, fields=None,
                  adjust=None, df=False, **kwargs):
        code = str(symbol)[-6:]
        bar = self._entry_bars.get(code)
        if bar is None:
            return []
        out = dict(bar)
        out["symbol"] = symbol
        out["frequency"] = frequency
        return [out]

    def order_volume(self, **kwargs):
        self.order_calls.append(dict(kwargs))
        self._next += 1
        return {"order_id": f"o{self._next}", "status": "submitted"}

    def order_value(self, **kwargs):
        self.order_calls.append({"order_value": dict(kwargs)})
        self._next += 1
        return {"order_id": f"ov{self._next}"}

    def get_version(self):
        return "fake-gm-0"


class FakeAccount:
    def __init__(self, cash=40000.0):
        self._cash = cash

    def cash(self):
        return {"available": self._cash, "balance": self._cash}


class FakeCtx:
    def __init__(self, mode=2, cash=40000.0):
        self.mode = mode
        self.now = datetime(2026, 12, 18, 10, 0, 0)
        self._acct = FakeAccount(cash)

    def account(self):
        return self._acct


def _bar(symbol, stamp, o, h, l, c, v=100000.0, a=None):
    return {"symbol": symbol, "frequency": "300s", "eob": stamp,
            "open": o, "high": h, "low": l, "close": c, "volume": v,
            "amount": a if a is not None else c * v}


def _write_daily(root: Path, code: str, dates):
    payload = {
        "date": "2026-12-21", "saved_at": "2026-12-21 15:30:00", "forming": [],
        "eod_verified": list(dates), "eod_verified_at": "2026-12-21 15:30:00",
        "rows": [{"date": d, "open": 10.0, "high": 10.2, "low": 9.9,
                  "close": 10.0, "volume": 1000.0} for d in dates],
    }
    fp = root / "t_io" / "cache" / "daily_kline" / f"{code}.json"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(payload), encoding="utf-8")


def main():
    tmp = tempfile.mkdtemp(prefix="gap_pit1_gm_fake_")
    root = Path(tmp)
    out_dir = A.research_root(root) / "fake_run"
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_daily(root, "000001", ["2026-12-18", "2026-12-21"])
    _write_daily(root, "000002", ["2026-12-18", "2026-12-21"])
    params = {"top_n": 2, "gap_cap": 0.08, "single_budget": 10000.0,
              "daily_budget": 40000.0, "cash_headroom": 0.95, "temp": 50}
    config = {
        "schema": "osc-gap-pit1-gm-backtest.v1", "run_id": "fake_run",
        "root": str(root), "out_dir": str(out_dir),
        "strategy_id": "fake_gap_pit1", "mode": "backtest",
        "entry_date": "2026-12-18", "arm": "gap_ascending",
        "sample_role": "engineering_only", "research_only": False,
        "starting_cash": 40000.0, "params": params,
        "params_hash": "fake", "as_of": "2026-12-21 23:59:59",
        "backtest_start_time": "2026-12-18 09:30:00",
        "backtest_end_time": "2026-12-21 15:05:00",
        "engineering": {
            "entry_date": "2026-12-18",
            "candidates": {
                "000001": {"prev_close": 10.0, "ma20": 12.0, "board": "测试"},
                "000002": {"prev_close": 10.0, "ma20": 12.0, "board": "测试"},
                "000003": {"prev_close": 10.0, "ma20": 12.0, "board": "测试"},
            },
            "params": params, "starting_cash": 40000.0,
        },
    }
    (out_dir / "config.json").write_text(json.dumps(config, ensure_ascii=False),
                                         encoding="utf-8")
    os.environ["GAP_PIT1_GM_CONFIG"] = str(out_dir / "config.json")

    import execution.auto.gap_pit1_gm_backtest as B
    api = FakeAPI()
    B._GM_OVERRIDE = api
    ctx = FakeCtx(mode=api.MODE_BACKTEST, cash=40000.0)
    B.init(ctx)
    # 入场日 10:00 触发工程意图构造与下单
    ctx.now = datetime(2026, 12, 18, 10, 0, 0)
    B.on_bar(ctx, [
        _bar("SZSE.000001", "2026-12-18 10:00:00", 9.5, 9.55, 9.45, 9.5),
        _bar("SZSE.000002", "2026-12-18 10:00:00", 10.1, 10.15, 10.05, 10.1),
        _bar("SZSE.000003", "2026-12-18 10:00:00", 10.2, 10.25, 10.15, 10.2),
    ])
    # 000001 部分成交 400 → 重复回调 → 成交 1000；000002 拒单。
    ctx.now = datetime(2026, 12, 18, 10, 0, 2)
    B.on_order_status(ctx, {"id": "o1", "symbol": "SZSE.000001", "side": 1,
                            "status": 2, "volume": 1000, "filled_volume": 400,
                            "filled_vwap": 9.51, "native_fee": 3.8,
                            "ord_rej_reason_detail": ""})
    B.on_order_status(ctx, {"id": "o1", "symbol": "SZSE.000001", "side": 1,
                            "status": 2, "volume": 1000, "filled_volume": 400,
                            "filled_vwap": 9.51, "native_fee": 3.8})
    B.on_order_status(ctx, {"id": "o1", "symbol": "SZSE.000001", "side": 1,
                            "status": 3, "volume": 1000, "filled_volume": 1000,
                            "filled_vwap": 9.52, "native_fee": 9.5})
    B.on_order_status(ctx, {"id": "o2", "symbol": "SZSE.000002", "side": 1,
                            "status": 8, "volume": 900, "filled_volume": 0,
                            "filled_vwap": 0, "ord_rej_reason_detail": "cash"})
    # 下一交易日 09:35~10:00 六根 5min 棒；000001 E1 high 触发 pop_sell。
    d1 = "2026-12-21"
    clocks = ["09:35", "09:40", "09:45", "09:50", "09:55", "10:00"]
    for i, clock in enumerate(clocks):
        ctx.now = datetime(2026, 12, 21, 9, 35, 0) + timedelta(minutes=5 * i)
        high = 10.4 if clock == "10:00" else 9.8
        close = 10.3 if clock == "10:00" else 9.6
        # GM 中同一时点按 symbol 分别回调；先送未持仓/拒单的 000002，再送 000001，
        # 防止适配器拿首条回调替全池决策。
        B.on_bar(ctx, [_bar("SZSE.000002", f"{d1} {clock}:00", 9.6, 9.8, 9.5, 9.6)])
        B.on_bar(ctx, [_bar("SZSE.000001", f"{d1} {clock}:00", 9.6, high, 9.5, close)])
    # 卖出回报：o3 成交
    ctx.now = datetime(2026, 12, 21, 10, 0, 5)
    B.on_order_status(ctx, {"id": "o3", "symbol": "SZSE.000001", "side": 2,
                            "status": 3, "volume": 1000, "filled_volume": 1000,
                            "filled_vwap": 10.29, "native_fee": 10.0})
    B.on_backtest_finished(ctx, {"total_return": 0.0})

    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    out = {
        "tmp": tmp,
        "order_calls": api.order_calls,
        "subscribed": api.subscribed,
        "files": sorted(p.name for p in out_dir.iterdir()),
        "summary": summary,
        "orders": (out_dir / "orders.csv").read_text(encoding="utf-8-sig"),
        "fills": (out_dir / "fills.csv").read_text(encoding="utf-8-sig"),
        "equity": (out_dir / "equity_daily.csv").read_text(encoding="utf-8-sig"),
        "intentions": (out_dir / "intentions.csv").read_text(encoding="utf-8-sig"),
    }
    shutil.rmtree(tmp, ignore_errors=True)
    return out


if __name__ == "__main__":
    result = main()
    print("RESULT " + json.dumps(result, ensure_ascii=False))
