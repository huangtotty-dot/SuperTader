# -*- coding: utf-8 -*-
"""OSC GAP-PIT-1 · 隔离的掘金 MODE_BACKTEST 单入场日单臂回测入口。

边界：
  · 只允许 --mode backtest；任何 order wrapper 在调用前再次检查 context.mode == MODE_BACKTEST；
  · 不 import gm_main、不写生产账本/真实委托/事件桥/通知，不读取 token 到输出；
  · 每次运行只写独立输出目录（必须在研究根目录 t_io/validation/gap_pit1_gm_crosscheck_20261217 下）。

研究 crosscheck 使用冻结快照/本地审计产物生成意图；工程 smoke 使用显式固定工程配置 +
GM 原生历史行情。合成/工程样本标 engineering_only/synthetic，不进入独立样本。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

# 路径：execution/auto/gap_pit1_gm_backtest.py
ROOT = Path(__file__).resolve().parents[2]
AUTO_DIR = Path(__file__).resolve().parent
for _p in (str(ROOT), str(AUTO_DIR), str(ROOT / "execution" / "auto" / "_gm" / "gm_bridge")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core import osc_gap_pit1 as G  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402
from core import osc_gap_pit1_gm_adapter as A  # noqa: E402

SCHEMA = "osc-gap-pit1-gm-backtest.v1"
PRODUCTION_STRATEGY_IDS = {
    "e8bb1f4d-87ce-11f1-97f7-98fa9b8df5e7",
}
_GM_OVERRIDE = None
_ACTIVE_SESSION = None


def _gm_api():
    """允许离线测试注入 fake gm.api；运行时才 import 真 SDK。"""
    if _GM_OVERRIDE is not None:
        return _GM_OVERRIDE
    import importlib
    return importlib.import_module("gm.api")


def _get(obj, *names, default=None):
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return default
    for name in names:
        if hasattr(obj, name):
            val = getattr(obj, name)
            if val is not None:
                return val
    return default


def _write_json(path: Path, payload):
    path.write_text(json.dumps(A.json_safe(payload), ensure_ascii=False,
                               indent=2, sort_keys=True, allow_nan=False) + "\n",
                    encoding="utf-8")


def _write_csv(path: Path, fields: list[str], rows: list[dict]):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            out = {}
            for field in fields:
                value = row.get(field)
                if value is None:
                    out[field] = "NA"
                elif isinstance(value, (list, tuple, dict)):
                    out[field] = json.dumps(A.json_safe(value), ensure_ascii=False,
                                            sort_keys=True, allow_nan=False)
                elif isinstance(value, bool):
                    out[field] = "true" if value else "false"
                else:
                    out[field] = value
            writer.writerow(out)


def _append_event(out_dir: Path, event: dict):
    with (out_dir / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(A.json_safe(event), ensure_ascii=False,
                           allow_nan=False, sort_keys=True) + "\n")


def _append_log(out_dir: Path, msg: str):
    with (out_dir / "run.log").open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _load_token():
    try:
        from _gm.utils.gm_token import load_token
        return load_token()
    except Exception:
        return None


def _native_account(context):
    """只读提取 GM 账户字段，分开保留原始字段与可复算的 available+market_value。"""
    out = {"available": None, "balance": None, "market_value": None,
           "frozen": None, "nav_raw": None, "nav": None, "equity": None,
           "raw": None}
    try:
        acct = context.account() if callable(getattr(context, "account", None)) else getattr(context, "account", None)
        if acct is None:
            return out
        cash_fn = getattr(acct, "cash", None)
        if callable(cash_fn):
            try:
                cash = cash_fn()
            except TypeError:
                cash = cash_fn(account_id=None)
        else:
            cash = cash_fn
        if isinstance(cash, dict):
            out["raw"] = A.json_safe(cash)
            out["available"] = A._float_or_none(cash.get("available"))
            out["balance"] = A._float_or_none(cash.get("balance"))
            out["market_value"] = A._float_or_none(cash.get("market_value"))
            out["frozen"] = A._float_or_none(cash.get("frozen"))
            out["nav_raw"] = A._float_or_none(cash.get("nav"))
            # 2026-12-17 真实 GM 实证：account().cash().nav 是 available+frozen（不含未实现
            # 浮动市值）；终端 /v3/backtests/{id}/results 的 cash.nav = available+market_value。
            # 这里把可对账的现货权益按 available+market_value 计算，并保留 nav_raw 原值。
            if out["available"] is not None and out["market_value"] is not None:
                out["equity"] = out["available"] + out["market_value"]
                out["nav"] = out["equity"]
            elif out["nav_raw"] is not None:
                out["nav"] = out["nav_raw"]
    except Exception:
        pass
    return out


def _extract_order_id(resp) -> str:
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp.strip()
    if isinstance(resp, (list, tuple)) and resp:
        return _extract_order_id(resp[0])
    for key in ("order_id", "id", "cl_ord_id"):
        val = _get(resp, key, default="")
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _make_minute_rows_for_bars(bars, known_codes, fallback_now=None):
    rows = []
    for b in (bars or []):
        nb = A.normalize_gm_bar(b, known_codes)
        if not nb:
            continue
        if not nb.get("date") or not nb.get("clock"):
            dt = A.parse_dt(fallback_now)
            if dt and not nb.get("date"):
                nb["date"] = dt.strftime("%Y-%m-%d")
                nb["clock"] = dt.strftime("%H:%M")
                nb["time"] = dt.strftime("%Y-%m-%d %H:%M:%S")
        if not nb.get("date") or not nb.get("clock"):
            continue
        freq = str(nb.get("frequency") or "").lower()
        if freq and freq not in ("300s", "5m", "5min", "5minute"):
            continue
        rows.append(nb)
    return rows


class _Session:
    def __init__(self, config: dict, api, context):
        self.config = dict(config or {})
        self.api = api
        self.context = context
        self.out_dir = A.validate_output_dir(self.config.get("root", ROOT),
                                             self.config.get("out_dir"))
        self.entry_date = str(self.config.get("entry_date") or "")
        self.arm = str(self.config.get("arm") or "")
        self.sample_role = str(self.config.get("sample_role") or "engineering_only")
        self.research_only = bool(self.config.get("research_only"))
        self.starting_cash = float(self.config.get("starting_cash") or 0.0)
        self.params = dict(self.config.get("params") or {})
        self.as_of = str(self.config.get("as_of") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.seq = 0
        self.ledger = A.ExecutionLedger(self.entry_date, self.arm, self.starting_cash)
        self.order_client = A.GuardedOrderClient(context, api)
        self.intentions_payload = {}
        self.intentions = []
        self.intent_by_code = {}
        self.reference_bars = {}
        self.qualified_codes = []
        self.audit_codes = []
        self.qualified_pool_check = {}
        self.research_data_blocked = False
        self.data_gate_blocked = False
        self.data_insufficient_dates = set()
        self.data_insufficient_reasons = []
        self.held_codes_by_date = defaultdict(set)
        self.exit_dates = {}
        self.exit_reasons = {}
        self.known_codes = {}
        self.bar_rows = defaultdict(lambda: defaultdict(list))  # date -> code -> rows
        self.seen_dates = set()
        self.current_date = None
        self.day_finalized = set()
        self.positions_rows = []
        self.equity_rows = []
        self.evaluated_e1 = set()
        self.evaluated_1450 = set()
        self.exit_signal_sent = set()
        self.entry_processed = False
        self.finalized = False
        self.input_bar_mismatches = []
        self.entry_bars_events = {}
        self.local_daily_cache = {}
        self.trading_days = self._load_calendar()
        self.native_equity_rows = {}
        self.native_indicator = None
        self.errors = []
        self.counts = defaultdict(int)

    def _load_calendar(self):
        cal = {str(row.get("date"))[:10] for row in
               (_load_json(Path(self.config.get("root", ROOT)) /
                           "t_io" / "cache" / "daily_kline" /
                           "index_sh000001.json").get("rows") or [])
               if isinstance(row, dict) and row.get("date")}
        if not cal:
            cal = {str(d)[:10] for d in (self.config.get("trading_days") or [])}
        return sorted(cal)

    def _calendar(self):
        return sorted(set(self.trading_days) | set(self.seen_dates))

    def log(self, kind: str, **fields):
        self.seq += 1
        ev = {"seq": self.seq, "event": kind,
              "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              "run_id": self.config.get("run_id"), "sample_role": self.sample_role}
        ev.update(fields)
        _append_event(self.out_dir, ev)
        return ev

    def _local_daily(self, code: str):
        if code not in self.local_daily_cache:
            root = Path(self.config.get("root", ROOT))
            self.local_daily_cache[code] = _load_json(
                root / "t_io" / "cache" / "daily_kline" / f"{code}.json")
        return self.local_daily_cache[code]

    def _subscribe_symbols(self, codes):
        if not codes:
            return
        # 2026-12-17 真实 GM 多日回归实测：一次传逗号拼接的多标的只收到首个标的
        # (002242) 的 on_bar，其余持仓在 D+1 全部缺棒。逐个 symbol 订阅才可靠。
        for code in sorted(set(codes)):
            try:
                self.api.subscribe(symbols=A.gm_symbol(code), frequency="300s", count=1,
                                   fields="symbol,eob,open,high,low,close,volume,amount")
            except Exception as exc:
                self.errors.append("subscribe_failed:" + code + ":" + type(exc).__name__)
                self.log("subscribe_failed", code=code, error=type(exc).__name__,
                         message=str(exc)[:200])

    def init(self):
        _append_log(self.out_dir, f"[init] run_id={self.config.get('run_id')} "
                                  f"entry_date={self.entry_date} arm={self.arm} "
                                  f"sample_role={self.sample_role} mode=backtest")
        if not self.research_only:
            eng = self.config.get("engineering") or {}
            codes = list((eng.get("candidates") or {}).keys())
            self.known_codes = {A.gm_symbol(c): c for c in codes}
            self._subscribe_symbols(codes)
            self.subscribed_codes = sorted(codes)
        else:
            path = self.out_dir / "intentions.json"
            payload = _load_json(path)
            self.intentions_payload = payload
            self.intentions = list(payload.get("intentions") or [])
            self.reference_bars = dict(payload.get("reference_bars") or {})
            selected_codes = sorted({str(i.get("code")) for i in self.intentions if i.get("code")})
            self.qualified_codes = sorted({str(c) for c in (payload.get("qualified_codes") or [])})
            self.audit_codes = sorted(set(self.qualified_codes) | set(selected_codes))
            # 输入审计覆盖完整合格池；只有实际下单/行情订阅可限制为 selected。
            self.known_codes = {A.gm_symbol(c): c for c in self.audit_codes}
            self.ledger = A.ExecutionLedger(self.entry_date, self.arm,
                                            self.starting_cash, self.known_codes)
            for intent in self.intentions:
                self.ledger.add_intent(intent)
                self.intent_by_code[str(intent["code"])] = intent
            self._subscribe_symbols(selected_codes)
            self.subscribed_codes = selected_codes
        if not hasattr(self, "subscribed_codes"):
            self.subscribed_codes = []
        self.log("init", mode="backtest", entry_date=self.entry_date, arm=self.arm,
                 sample_role=self.sample_role, subscribed=len(getattr(self, "subscribed_codes", [])),
                 starting_cash=self.starting_cash, params_hash=self.config.get("params_hash"))

    def _fetch_native_1800s(self, code: str):
        """在 10:00 时点读取 GM 原生 1800s 棒；必须精确 date==entry_date 且 EOB 10:00。"""
        try:
            rows = self.api.history_n(
                symbol=A.gm_symbol(code), frequency="1800s", count=1,
                end_time=f"{self.entry_date} 10:00:00",
                fields=G.EXPECTED_FIELD_STR, adjust=self.api.ADJUST_PREV, df=False)
            if rows is None:
                rows = []
            checked = A.select_exact_entry_bar(
                list(rows), self.entry_date, code, self.known_codes)
            if not checked.get("ok"):
                self.log("native_entry_bar_rejected", code=code,
                         reason=checked.get("reason"),
                         rejected_reasons=checked.get("rejected_reasons") or [])
                return None
            bar = dict(checked["bar"])
            bar["source"] = "gm_native_1800s"
            return bar
        except Exception as exc:
            self.log("native_entry_bar_error", code=code,
                     error=type(exc).__name__, message=str(exc)[:200])
            return None

    def _build_engineering_intentions(self):
        eng = self.config.get("engineering") or {}
        candidates_meta = eng.get("candidates") or {}
        gm_bars = {}
        for code in sorted(candidates_meta):
            bar = self._fetch_native_1800s(code)
            self.entry_bars_events[code] = bar
            self.log("native_entry_bar", code=code, bar=bar,
                     available=bar is not None)
            if bar is not None:
                gm_bars[code] = bar
        res = A.build_intentions_from_gm_bars(
            self.entry_date, self.arm, candidates_meta, gm_bars,
            self.starting_cash, self.params, sample_role=self.sample_role)
        self.intentions_payload = res
        return res

    def _write_intentions(self):
        payload = dict(self.intentions_payload or {})
        # 不把 run_id/generated_at 写进确定性意图文件，重复运行可逐字节比较。
        det = {k: payload.get(k) for k in (
            "schema", "status", "entry_date", "arm", "params_hash", "params",
            "starting_cash", "reference_cash_after", "qualified_codes", "pool_n",
            "intentions", "sample_role", "research_only", "reasons", "reference_bars")}
        _write_json(self.out_dir / "intentions.json", det)
        fields = ["date", "arm", "code", "gap", "rank", "reference_entry_price",
                  "reference_qty", "reference_fee", "params_hash", "intent_id",
                  "selection_rank", "reference_notional", "reference_cash_after",
                  "entry_status", "prev_close", "ma20", "dev20", "temp"]
        _write_csv(self.out_dir / "intentions.csv", fields,
                   list(payload.get("intentions") or []))

    def process_entry(self, context):
        if self.entry_processed:
            return
        self.entry_processed = True
        if not self.research_only:
            res = self._build_engineering_intentions()
            self.intentions = list(res.get("intentions") or [])
            self.intentions_payload = res
            if res.get("status") != "ready":
                self.errors.extend(res.get("reasons") or [])
                self.data_gate_blocked = True
                self.log("entry_intent_insufficient", reasons=res.get("reasons") or [])
                self._write_intentions()
                return
            self.ledger = A.ExecutionLedger(self.entry_date, self.arm,
                                            self.starting_cash, self.known_codes)
            for intent in self.intentions:
                self.ledger.add_intent(intent)
                self.intent_by_code[str(intent["code"])] = intent
            self._write_intentions()
            self.log("entry_intent_ready", arm=self.arm, pool_n=res.get("pool_n"),
                     selected=len(self.intentions))
        else:
            # 研究层：决策意图已由本地冻结快照生成；输入审计覆盖完整 qualified_codes 全集。
            self.log("entry_intent_ready", arm=self.arm,
                     pool_n=self.intentions_payload.get("pool_n"),
                     selected=len(self.intentions))
            gm_bars = {}
            for code in self.audit_codes:
                native = self._fetch_native_1800s(code)
                self.entry_bars_events[code] = native
                gm_bars[code] = native
            check = A.check_qualified_entry_bars(
                self.audit_codes, self.reference_bars, gm_bars)
            self.qualified_pool_check = check
            self.input_bar_mismatches = list(check.get("mismatches") or [])
            self.log("qualified_pool_entry_check", check=check,
                     input_match=check.get("ok"))
            for row in check.get("checked") or []:
                self.log("entry_bar_compare", code=row.get("code"),
                         comparison=row, input_match=row.get("match"))
            if not check.get("ok"):
                self.research_data_blocked = True
                self.errors.extend(check.get("reasons") or ["qualified_pool_entry_input_mismatch"])
                self.log("entry_blocked_qualified_pool", mismatches=check.get("mismatches"),
                         missing=check.get("missing"), reasons=check.get("reasons"))
                return
        # 下单：只按参考意图；原生实际成交只认回报。
        for intent in sorted(self.intentions, key=lambda x: (x.get("rank") or 999, str(x.get("code")))):
            if intent.get("entry_status") != "filled" or int(intent.get("reference_qty") or 0) <= 0:
                self.log("entry_skip_unexecutable", code=intent.get("code"),
                         entry_status=intent.get("entry_status"))
                continue
            code = str(intent["code"])
            qty = int(intent["reference_qty"])
            ref_price = A._float_or_none(intent.get("reference_entry_price"))
            ref_fee = A._float_or_none(intent.get("reference_fee")) or 0.0
            if ref_price is None or ref_price <= 0:
                self.ledger.execution_unknown = True
                self.errors.append("reference_entry_price_invalid:" + code)
                continue
            expected_cost = ref_price * qty + ref_fee
            acct = _native_account(context)
            avail = acct.get("available")
            if avail is not None and expected_cost > avail + 1e-6:
                self.log("entry_skip_cash_insufficient", code=code,
                         expected_cost=expected_cost, available=avail)
                continue
            try:
                resp = self.order_client.buy(
                    symbol=A.gm_symbol(code), volume=qty,
                    order_type=self.api.OrderType_Market,
                    position_effect=self.api.PositionEffect_Open)
            except Exception as exc:
                self.ledger.execution_unknown = True
                self.errors.append("buy_order_submit_failed:" + code)
                self.log("order_submit_failed", code=code, side="BUY",
                         intent_id=intent.get("intent_id"),
                         error=type(exc).__name__, message=str(exc)[:200])
                continue
            oid = _extract_order_id(resp)
            if not oid:
                self.ledger.execution_unknown = True
                self.errors.append("buy_order_no_order_id:" + code)
                self.log("order_submitted_no_id", code=code, side="BUY",
                         intent_id=intent.get("intent_id"), response=A.json_safe(resp))
                continue
            self.ledger.register_order(intent.get("intent_id"), oid, "BUY", qty,
                                       created_at=f"{self.entry_date} 10:00:00")
            self.counts["orders_submitted"] += 1
            self.log("order_submitted", order_id=oid, intent_id=intent.get("intent_id"),
                     code=code, side="BUY", volume=qty,
                     reference_price=ref_price)

    def _mark_data_insufficient(self, date: str, reason: str):
        self.data_insufficient_dates.add(str(date))
        if reason not in self.data_insufficient_reasons:
            self.data_insufficient_reasons.append(reason)
        err = "data_insufficient:" + reason
        if err not in self.errors:
            self.errors.append(err)
        self.log("data_insufficient", date=date, reason=reason)

    def _on_clock(self, context, date: str, clock: str, only_code=None):
        if date == self.entry_date:
            if clock == "10:00":
                self.process_entry(context)
            return
        codes = [str(only_code)] if only_code else sorted(self.ledger.positions)
        if clock == "10:00":
            # G2-01：E1／pop 只允许发生在 D+1；D+2 及以后不检查 E1。
            if A.days_held(self.entry_date, date, self._calendar()) != 1:
                return
            for code in codes:
                if self.ledger.position_qty(code) <= 0:
                    continue
                key = (date, code)
                if key in self.evaluated_e1:
                    continue
                intent = self.intent_by_code.get(code) or {}
                entry_price = A._float_or_none(intent.get("reference_entry_price"))
                rows = self.bar_rows[date].get(code) or []
                res = A.evaluate_e1(entry_price, rows, date, self.params.get("temp"),
                                    saved_at=f"{date} 10:00:00")
                self.log("e1_evaluation", date=date, code=code, result=res,
                         entry_price=entry_price, temp=self.params.get("temp"))
                if res.get("status") == "complete":
                    self.evaluated_e1.add(key)
                    if res.get("reason") == "pop_sell":
                        self._send_exit(context, date, code, "pop_sell",
                                        res.get("exit_price"), intent,
                                        visible={
                                            "e1_high": res.get("visible_high"),
                                            "e1_close": res.get("visible_close"),
                                            "trigger_high": res.get("trigger_high"),
                                            "pop_target": res.get("pop_target"),
                                        })
                elif res.get("status") == "open_censored":
                    self.log("e1_open_censored", date=date, code=code)
                else:
                    self._mark_data_insufficient(
                        date, "e1:" + code + ":" + "|".join(res.get("reasons") or [str(res.get("status"))]))
        elif clock == "14:50":
            days_h = A.days_held(self.entry_date, date, self._calendar())
            for code in codes:
                if self.ledger.position_qty(code) <= 0:
                    continue
                key = (date, code)
                if key in self.evaluated_1450:
                    continue
                if code in self.exit_signal_sent:
                    continue
                intent = self.intent_by_code.get(code) or {}
                entry_price = A._float_or_none(intent.get("reference_entry_price"))
                rows = self.bar_rows[date].get(code) or []
                res = A.evaluate_1450(
                    self.entry_date, date, entry_price, rows, days_h,
                    intent.get("dev20"), self.params.get("temp"),
                    saved_at=f"{date} 14:50:00")
                self.log("close_evaluation", date=date, code=code,
                         days_held=days_h, result=res,
                         entry_price=entry_price, dev20=intent.get("dev20"),
                         temp=self.params.get("temp"))
                reason = res.get("reason")
                if res.get("status") == "complete":
                    self.evaluated_1450.add(key)
                    if reason in ("horizon_expired", "sl5_deep"):
                        self._send_exit(context, date, code, reason,
                                        res.get("exit_price"), intent,
                                        visible={
                                            "price_1450": res.get("price_1450"),
                                            "days_held": days_h,
                                            "dev20": intent.get("dev20"),
                                            "temp": self.params.get("temp"),
                                        })
                elif res.get("status") == "open_censored":
                    self.log("close_open_censored", date=date, code=code)
                else:
                    self._mark_data_insufficient(
                        date, "1450:" + code + ":" + "|".join(res.get("reasons") or [str(res.get("status"))]))

    def _send_exit(self, context, date: str, code: str, reason: str,
                   exit_price, entry_intent: dict, visible: dict):
        if code in self.exit_signal_sent:
            return
        self.exit_signal_sent.add(code)
        self.exit_dates[str(code)] = str(date)
        self.exit_reasons[str(code)] = str(reason)
        if str(date) <= self.entry_date:
            self.log("exit_blocked_t1", date=date, code=code, reason=reason)
            return
        exit_price = A._float_or_none(exit_price)
        ref_qty = int(entry_intent.get("reference_qty") or 0)
        exit_intent_id = A.make_intent_id(self.entry_date, self.arm, code,
                                          "sell_" + reason)
        ref_fee = (ref_qty * exit_price * float(A.FEE_SELL)
                   if exit_price is not None else None)
        exit_intent = {
            "intent_id": exit_intent_id, "date": str(date), "arm": self.arm,
            "code": str(code), "action": "SELL", "reason": reason,
            "reference_exit_price": exit_price, "reference_qty": ref_qty,
            "reference_fee": ref_fee, "entry_intent_id": entry_intent.get("intent_id"),
        }
        self.ledger.add_intent(exit_intent)
        self.log("exit_signal", date=date, code=code, reason=reason,
                 intent_id=exit_intent_id, reference_exit_price=exit_price,
                 reference_qty=ref_qty, reference_fee=ref_fee,
                 entry_reference_price=entry_intent.get("reference_entry_price"),
                 visible=visible)
        actual_qty = self.ledger.position_qty(code)
        if actual_qty <= 0:
            self.log("exit_no_native_position", date=date, code=code, reason=reason)
            return
        self.ledger.mark_exit_attempted(code, reason)
        try:
            resp = self.order_client.sell(
                symbol=A.gm_symbol(code), volume=actual_qty,
                order_type=getattr(self.api, "OrderType_Market", 2),
                position_effect=getattr(self.api, "PositionEffect_Close", 2))
        except Exception as exc:
            self.ledger.execution_unknown = True
            self.errors.append("sell_order_submit_failed:" + code)
            self.log("order_submit_failed", date=date, code=code, side="SELL",
                     intent_id=exit_intent_id, error=type(exc).__name__,
                     message=str(exc)[:200])
            return
        oid = _extract_order_id(resp)
        if not oid:
            self.ledger.execution_unknown = True
            self.errors.append("sell_order_no_order_id:" + code)
            self.log("order_submitted_no_id", date=date, code=code, side="SELL",
                     intent_id=exit_intent_id, response=A.json_safe(resp))
            return
        _now = getattr(context, "now", None)
        _created = (f"{A.date_str(_now)} {A.clock_str(_now)}:00" if _now else f"{date} 10:00:00")
        self.ledger.register_order(exit_intent_id, oid, "SELL", actual_qty,
                                   created_at=_created)
        self.counts["orders_submitted"] += 1
        self.log("order_submitted", date=date, order_id=oid, intent_id=exit_intent_id,
                 code=code, side="SELL", volume=actual_qty,
                 reference_price=exit_price, reason=reason)

    def _finalize_day(self, context, date: str):
        if not date or date in self.day_finalized:
            return
        if date < self.entry_date:
            return
        self.day_finalized.add(date)
        # G2-05：持有中的交易日必须完成 14:50 评估（pop 当日 10:00 已退出者除外）；
        # 缺整日 5min 棒时这里兜底 fail-closed，避免静默当作 hold。
        if date > self.entry_date:
            for code in sorted(self.held_codes_by_date.get(date, set())):
                if (date, code) in self.evaluated_1450:
                    continue
                if self.exit_dates.get(code) == date and self.exit_reasons.get(code) == "pop_sell":
                    continue
                if self.exit_dates.get(code) == date and self.exit_reasons.get(code) in ("horizon_expired", "sl5_deep"):
                    continue
                self._mark_data_insufficient(date, "missing_1450_evaluation:" + code)
        self.positions_rows.extend(self.ledger.position_rows(date))
        acct = _native_account(context)
        native_equity = acct.get("equity")
        native_source = ("gm_account_available_plus_market_value"
                         if native_equity is not None else "unavailable")
        payloads = {code: self._local_daily(code)
                    for code, qty in self.ledger.positions.items() if qty > 0}
        row = A.compute_equity_row(
            date, self.ledger, payloads, self.as_of,
            gm_native_cash=acct.get("available"),
            gm_native_equity=native_equity,
            gm_native_equity_source=native_source)
        row["native_balance"] = acct.get("balance")
        row["native_market_value"] = acct.get("market_value")
        row["native_frozen"] = acct.get("frozen")
        row["native_account_nav_raw"] = acct.get("nav_raw")
        row["native_account_raw"] = acct.get("raw")
        if date in self.data_insufficient_dates:
            reasons = list(row.get("reasons") or [])
            reasons.extend(r for r in self.data_insufficient_reasons
                           if r not in reasons)
            row.update({"status": "not_run/insufficient_data",
                        "market_value": None, "total_equity": None,
                        "reasons": reasons + ["day_data_insufficient"]})
        self.equity_rows.append(row)
        self.log("day_finalized", date=date, equity=row)

    def on_bar(self, context, bars):
        rows = _make_minute_rows_for_bars(bars, self.known_codes,
                                          fallback_now=getattr(context, "now", None))
        if not rows:
            return
        # 先按日期归档；日期滚动时把上一交易日定格；最后一个日期在 backtest_finished 定格。
        clocks_by_date = defaultdict(set)
        for row in rows:
            date = row["date"]
            code = row["code"]
            self.seen_dates.add(date)
            self.bar_rows[date][code].append(A.minute_row_from_gm(row, date))
            clocks_by_date[date].add(row["clock"])
        for date in sorted(clocks_by_date):
            if self.current_date and date > self.current_date:
                self._finalize_day(context, self.current_date)
            self.current_date = date
            for code, qty in self.ledger.positions.items():
                if qty > 0:
                    self.held_codes_by_date[date].add(str(code))
        # GM 回测按 symbol 逐个回调 on_bar，同一时点其他标的的 bar 可能尚未到达；
        # 因此 10:00 / 14:50 必须按「本条 bar 自己的 code」触发，不能拿首条回调替全池决策。
        triggers = sorted({
            (row["date"], row["code"], row["clock"])
            for row in rows if row["clock"] in ("10:00", "14:50")
        })
        for date, code, clock in triggers:
            if date == self.entry_date and clock == "10:00":
                self.process_entry(context)
            elif date > self.entry_date:
                self._on_clock(context, date, clock, only_code=code)

    def on_order_status(self, context, order):
        ev_time = getattr(context, "now", None) or datetime.now()
        ev_date = A.date_str(ev_time)
        res = self.ledger.apply_order_status(order, event_time=ev_date + " " + A.clock_str(ev_time) + ":00")
        fill = res.get("fill")
        if fill is not None:
            self.counts["fills"] += 1
            self.counts["fill_qty_" + str(fill.get("side")).lower()] += int(fill.get("incremental_qty") or 0)
        for code, qty in self.ledger.positions.items():
            if qty > 0 and ev_date:
                self.held_codes_by_date[ev_date].add(str(code))
        self.counts["order_status_events"] += 1
        if res.get("duplicate"):
            self.counts["duplicate_status_callbacks"] += 1
        self.log("order_status", result=res, event_time=str(ev_time))

    def on_backtest_finished(self, context, indicator):
        try:
            self.native_indicator = A.json_safe(indicator)
        except Exception:
            self.native_indicator = str(indicator)
        self.log("backtest_finished", indicator=self.native_indicator)
        if self.current_date:
            self._finalize_day(context, self.current_date)
        self.finalize_outputs()

    def finalize_outputs(self):
        if self.finalized:
            return
        self.finalized = True
        if not (self.out_dir / "intentions.json").exists():
            self._write_intentions()
        elif self.research_only:
            # 研究意图已由主进程写；这里保证 CSV 与当前载入内容一致。
            if not (self.out_dir / "intentions.csv").exists():
                self._write_intentions()
        # orders.csv
        order_rows = []
        for oid, row in sorted(self.ledger.orders.items()):
            order_rows.append(dict(row))
        _write_csv(self.out_dir / "orders.csv", [
            "intent_id", "order_id", "side", "created_at", "volume", "status",
            "reject_reason", "filled_volume", "fill_vwap", "native_fee",
            "normalized_fee"], order_rows)
        # fills.csv
        _write_csv(self.out_dir / "fills.csv", [
            "order_id", "intent_id", "fill_time", "incremental_qty",
            "cumulative_qty", "fill_vwap", "native_fee", "normalized_fee",
            "side", "code", "status"], self.ledger.fills)
        # positions_daily.csv
        _write_csv(self.out_dir / "positions_daily.csv", [
            "date", "code", "qty", "available", "cost", "source"],
            self.positions_rows)
        # equity_daily.csv
        _write_csv(self.out_dir / "equity_daily.csv", [
            "date", "entry_date", "arm", "status", "cash", "market_value",
            "total_equity", "open_positions", "normalized_fee_total",
            "native_fee_total", "native_cash", "native_balance",
            "native_market_value", "native_frozen", "native_account_nav_raw",
            "native_equity", "native_equity_source", "eod_source", "eod_closes",
            "reasons"], self.equity_rows)
        # counts + summary
        orders = list(self.ledger.orders.values())
        counts = {
            "intentions": len(self.intentions),
            "reference_filled_intentions": sum(
                1 for i in self.intentions
                if i.get("entry_status") == "filled" and int(i.get("reference_qty") or 0) > 0),
            "orders": len(orders),
            "orders_submitted": int(self.counts.get("orders_submitted") or 0),
            "orders_filled": sum(1 for o in orders if str(o.get("status")) == "Filled"),
            "orders_rejected": sum(1 for o in orders if str(o.get("status")) == "Rejected"),
            "orders_canceled": sum(1 for o in orders if str(o.get("status")) == "Canceled"),
            "orders_partially_filled": sum(1 for o in orders
                                           if str(o.get("status")) == "PartiallyFilled"),
            "orders_unknown": sum(1 for o in orders if str(o.get("status")) not in (
                "New", "PartiallyFilled", "Filled", "DoneForDay", "Canceled", "Rejected",
                "Stopped", "Suspended", "Expired", "PendingNew", "Calculated",
                "AcceptedForBidding", "PendingReplace", "PendingCancel", "submitted")),
            "fills": len(self.ledger.fills),
            "fill_qty_buy": int(self.counts.get("fill_qty_buy") or 0),
            "fill_qty_sell": int(self.counts.get("fill_qty_sell") or 0),
            "positions_open": sum(1 for q in self.ledger.positions.values() if q > 0),
            "open_censored_trades": sum(1 for q in self.ledger.positions.values() if q > 0),
            "equity_rows": len(self.equity_rows),
            "equity_complete_rows": sum(1 for r in self.equity_rows if r.get("status") == "complete"),
            "equity_na_rows": sum(1 for r in self.equity_rows if r.get("status") != "complete"),
            "input_bar_mismatches": len(self.input_bar_mismatches),
            "order_status_events": int(self.counts.get("order_status_events") or 0),
            "duplicate_status_callbacks": int(self.counts.get("duplicate_status_callbacks") or 0),
        }
        gm_version = None
        try:
            gm_version = self.api.get_version()
        except Exception:
            try:
                import gm
                gm_version = getattr(gm, "__version__", None)
            except Exception:
                gm_version = None
        source_files = [
            ROOT / "core" / "osc_gap_pit1_gm_adapter.py",
            Path(__file__).resolve(),
            ROOT / "core" / "osc_gap_pit1.py",
            ROOT / "core" / "osc_gap_pit1_close.py",
            ROOT / "execution" / "auto" / "oversold_gap_confirm" / "decision.py",
        ]
        source_hashes = {}
        for fp in source_files:
            info = A.file_sha256(fp)
            source_hashes[fp.name] = info
        input_manifest_path = self.out_dir / "input_manifest.json"
        input_manifest = _load_json(input_manifest_path)
        config_path = self.out_dir / "config.json"
        config_hash = A.file_sha256(config_path)
        # 先写 summary 之外文件，再计算输出哈希（排除 summary 自身）。
        data_blocked = bool(
            self.research_data_blocked
            or self.data_gate_blocked
            or self.data_insufficient_dates
            or any(r.get("status") == "not_run/insufficient_data" for r in self.equity_rows)
        )
        status = ("not_run/insufficient_data" if data_blocked else
                  ("completed_research_crosscheck" if self.research_only
                   else "completed_engineering_only"))
        counts["data_insufficient_days"] = len(self.data_insufficient_dates)
        counts["qualified_codes_checked"] = len(self.audit_codes) if self.research_only else None
        reasons_all = list(self.ledger.reasons) + list(self.data_insufficient_reasons)
        for r in self.equity_rows:
            if r.get("status") == "not_run/insufficient_data":
                detail = "|".join(str(x) for x in (r.get("reasons") or [])) or "unknown"
                reasons_all.append(f"equity_row_not_run:{r.get('date')}:{detail}")
        if self.research_data_blocked:
            reasons_all.append("qualified_pool_entry_input_mismatch")
        summary = {
            "schema": SCHEMA,
            "run_id": self.config.get("run_id"),
            "mode": "MODE_BACKTEST",
            "mode_literal": "backtest",
            "entry_date": self.entry_date,
            "arm": self.arm,
            "sample_role": self.sample_role,
            "research_only": self.research_only,
            "status": status,
            "data_blocked": data_blocked,
            "data_insufficient_reasons": list(self.data_insufficient_reasons),
            "qualified_pool_check": self.qualified_pool_check or None,
            "starting_cash": self.starting_cash,
            "params_hash": self.config.get("params_hash"),
            "params": A.json_safe(self.params),
            "gm_version": gm_version,
            "strategy_id": self.config.get("strategy_id"),
            "input_bar_mismatches": sorted(set(self.input_bar_mismatches)),
            "counts": counts,
            "execution_unknown": bool(self.ledger.execution_unknown),
            "negative_cash": bool(self.ledger.negative_cash),
            "errors": sorted(set(self.errors)),
            "reasons": sorted(set(reasons_all)),
            "native_indicator": self.native_indicator,
            "input_manifest_path": "input_manifest.json",
            "input_manifest": input_manifest,
            "config_hash": config_hash,
            "source_file_hashes": source_hashes,
            "performance_comparison": ("not_run/engineering_only" if not self.research_only
                                        else "not_run/crosscheck_readiness_only"),
            "production_change_authorized": False,
            "research_boundary": ("本运行只验证实现、数据和执行语义；不构成策略晋级或实盘放行"),
        }
        output_hashes = A.output_file_hashes(self.out_dir)
        summary["output_file_hashes"] = output_hashes
        _write_json(self.out_dir / "summary.json", summary)
        _append_log(self.out_dir, f"[finalize] status={summary['status']} "
                                  f"orders={counts['orders']} fills={counts['fills']} "
                                  f"open={counts['positions_open']}")


def _session(context) -> _Session:
    sess = getattr(context, "_gap_pit1_session", None)
    if sess is None and _ACTIVE_SESSION is not None:
        sess = _ACTIVE_SESSION
    if sess is None:
        raise RuntimeError("gap_pit1_session_not_initialized")
    return sess


def init(context):
    global _ACTIVE_SESSION
    api = _gm_api()
    A.require_backtest_mode(getattr(context, "mode", None),
                            getattr(api, "MODE_BACKTEST", None),
                            getattr(api, "MODE_LIVE", None))
    cfg_path = os.environ.get("GAP_PIT1_GM_CONFIG")
    if not cfg_path:
        raise RuntimeError("GAP_PIT1_GM_CONFIG_missing")
    config = _load_json(Path(cfg_path))
    if not config:
        raise RuntimeError("GAP_PIT1_GM_CONFIG_unreadable")
    A.assert_mode_literal(config.get("mode"))
    s = _Session(config, api, context)
    context._gap_pit1_session = s
    _ACTIVE_SESSION = s
    s.init()


def on_bar(context, bars):
    api = _gm_api()
    A.require_backtest_mode(getattr(context, "mode", None),
                            getattr(api, "MODE_BACKTEST", None),
                            getattr(api, "MODE_LIVE", None))
    try:
        _session(context).on_bar(context, bars)
    except Exception as exc:
        s = _session(context)
        s.errors.append("on_bar_exception:" + type(exc).__name__)
        s.log("on_bar_exception", error=type(exc).__name__, message=str(exc)[:300])


def on_order_status(context, order):
    api = _gm_api()
    A.require_backtest_mode(getattr(context, "mode", None),
                            getattr(api, "MODE_BACKTEST", None),
                            getattr(api, "MODE_LIVE", None))
    try:
        _session(context).on_order_status(context, order)
    except Exception as exc:
        s = _session(context)
        s.errors.append("on_order_status_exception:" + type(exc).__name__)
        s.log("on_order_status_exception", error=type(exc).__name__,
              message=str(exc)[:300])


def on_backtest_finished(context, indicator):
    try:
        _session(context).on_backtest_finished(context, indicator)
    except Exception as exc:
        try:
            s = _session(context)
            s.errors.append("on_backtest_finished_exception:" + type(exc).__name__)
            s.log("on_backtest_finished_exception", error=type(exc).__name__,
                  message=str(exc)[:300])
        except Exception:
            pass


# ── 主入口：准备输入/配置，调用 GM run ──────────────────────────────
def _load_research_inputs(root: Path, entry_date: str):
    state = root / "t_io" / "state" / "weak_strong_book"
    samples = root / "t_io" / "validation" / "gate_samples"
    paths = {
        "gate_sample": samples / f"{entry_date}.json",
        "decision": state / f"decision_{entry_date}.json",
        "prescreen": state / f"prescreen_{entry_date}.json",
        "day_state": state / f"day_state_{entry_date}.json",
        "exec_report": state / f"exec_report_{entry_date}.json",
    }
    data = {k: _load_json(p) for k, p in paths.items()}
    manifest = [{"role": k, "path": str(p), **A.file_sha256(p)}
                for k, p in sorted(paths.items())]
    return data, manifest


def _starting_cash(report: dict):
    summary = (report or {}).get("summary") or {}
    try:
        cash = float(summary.get("cash_available"))
    except (TypeError, ValueError, OverflowError):
        return None, ["exec_report_cash_available_missing_or_invalid"]
    problems = []
    if not math.isfinite(cash) or cash < 0:
        problems.append("exec_report_cash_available_missing_or_invalid")
    if summary.get("cash_read_ok") is not True:
        problems.append("exec_report_cash_read_not_ok")
    return (cash if not problems else None), problems


def _make_blocked_outputs(out_dir: Path, config: dict, manifest: list,
                          reason: str, reasons: list,
                          intentions_payload: dict | None = None):
    _write_json(out_dir / "config.json", config)
    _write_json(out_dir / "input_manifest.json", {
        "schema": SCHEMA, "run_id": config.get("run_id"),
        "inputs": manifest, "code_hashes": config.get("code_hashes"),
    })
    payload = intentions_payload or {
        "schema": A.SCHEMA, "status": "not_run/insufficient_data",
        "entry_date": config.get("entry_date"), "arm": config.get("arm"),
        "reasons": reasons, "intentions": [],
    }
    _write_json(out_dir / "intentions.json", payload)
    _write_csv(out_dir / "intentions.csv", [
        "date", "arm", "code", "gap", "rank", "reference_entry_price",
        "reference_qty", "reference_fee", "params_hash", "intent_id",
        "selection_rank", "reference_notional", "reference_cash_after",
        "entry_status", "prev_close", "ma20", "dev20", "temp"], [])
    _write_csv(out_dir / "orders.csv", [
        "intent_id", "order_id", "side", "created_at", "volume", "status",
        "reject_reason", "filled_volume", "fill_vwap", "native_fee",
        "normalized_fee"], [])
    _write_csv(out_dir / "fills.csv", [
        "order_id", "intent_id", "fill_time", "incremental_qty",
        "cumulative_qty", "fill_vwap", "native_fee", "normalized_fee",
        "side", "code", "status"], [])
    _write_csv(out_dir / "positions_daily.csv", [
        "date", "code", "qty", "available", "cost", "source"], [])
    _write_csv(out_dir / "equity_daily.csv", [
        "date", "entry_date", "arm", "status", "cash", "market_value",
        "total_equity", "open_positions", "normalized_fee_total",
        "native_fee_total", "native_cash", "native_balance", "native_equity",
        "native_equity_source", "eod_source", "eod_closes", "reasons"], [])
    _append_event(out_dir, {
        "seq": 1, "event": "blocked", "run_id": config.get("run_id"),
        "sample_role": config.get("sample_role"), "reason": reason,
        "reasons": reasons, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    _append_log(out_dir, f"[blocked] {reason}: {'; '.join(reasons)}")
    summary = {
        "schema": SCHEMA, "run_id": config.get("run_id"),
        "mode": "MODE_BACKTEST", "mode_literal": "backtest",
        "entry_date": config.get("entry_date"), "arm": config.get("arm"),
        "sample_role": config.get("sample_role"),
        "research_only": bool(config.get("research_only")),
        "status": "not_run/insufficient_data",
        "reasons": reasons, "blocked_reason": reason,
        "starting_cash": config.get("starting_cash"),
        "params_hash": config.get("params_hash"),
        "counts": {"intentions": 0, "orders": 0, "fills": 0,
                   "positions_open": 0, "open_censored_trades": 0,
                   "equity_rows": 0},
        "gm_started": False,
        "performance_comparison": "not_run/insufficient_data",
        "production_change_authorized": False,
        "output_file_hashes": A.output_file_hashes(out_dir),
    }
    _write_json(out_dir / "summary.json", summary)
    return summary


def _read_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--entry-date", required=True)
    ap.add_argument("--arm", required=True, choices=A.ARMS)
    ap.add_argument("--mode", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--engineering-config", default=None)
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--strategy-id", default=None)
    ap.add_argument("--end-date", default=None)
    ap.add_argument("--initial-cash", type=float, default=None)
    return ap.parse_args(argv)


def main(argv=None):
    args = _read_args(argv)
    A.assert_mode_literal(args.mode)  # live 等一律在导入/启动 GM 前拒绝
    root = Path(args.root).resolve()
    out_dir = A.prepare_new_run_dir(root, args.out)
    now = datetime.now()
    run_id = args.run_id or f"{args.entry_date}_{args.arm}_{now:%Y%m%d_%H%M%S}"
    strategy_id = (args.strategy_id or "gap_pit1_gm_backtest_engineering")
    if strategy_id in PRODUCTION_STRATEGY_IDS:
        raise SystemExit("拒绝使用生产 strategy_id")
    as_of = args.as_of or now.strftime("%Y-%m-%d %H:%M:%S")
    code_hashes = {}
    for fp in (root / "core" / "osc_gap_pit1_gm_adapter.py",
               Path(__file__).resolve(),
               root / "core" / "osc_gap_pit1.py",
               root / "core" / "osc_gap_pit1_close.py",
               root / "execution" / "auto" / "oversold_gap_confirm" / "decision.py"):
        code_hashes[fp.name] = A.file_sha256(fp)
    base_config = {
        "schema": SCHEMA, "run_id": run_id,
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "root": str(root), "out_dir": str(out_dir),
        "strategy_id": strategy_id, "mode": "backtest",
        "entry_date": args.entry_date, "arm": args.arm, "as_of": as_of,
        "gm_commission_ratio": 0.0003, "gm_commission_unit": 5.0,
        "gm_slippage_ratio": 0.0, "gm_adjust": "ADJUST_PREV",
        "code_hashes": code_hashes,
    }

    if args.engineering_config:
        eng_path = Path(args.engineering_config).resolve()
        eng = _load_json(eng_path)
        if not eng:
            raise SystemExit("engineering_config_unreadable")
        if str(eng.get("entry_date") or args.entry_date) != str(args.entry_date):
            raise SystemExit("engineering_config_entry_date_mismatch")
        eng_cfg = dict(eng)
        eng_cfg["candidates"] = dict(eng.get("candidates") or {})
        if not eng_cfg["candidates"]:
            raise SystemExit("engineering_config_candidates_missing")
        params = dict(eng.get("params") or {})
        starting_cash = args.initial_cash if args.initial_cash is not None else eng.get("starting_cash")
        if starting_cash is None:
            raise SystemExit("engineering_config_starting_cash_missing")
        start_time = str(eng.get("backtest_start_time") or f"{args.entry_date} 09:30:00")
        end_date = args.end_date or str(eng.get("backtest_end_date") or args.entry_date)
        end_time = str(eng.get("backtest_end_time") or f"{end_date} 15:05:00")
        config = {
            **base_config, "sample_role": "engineering_only", "research_only": False,
            "starting_cash": float(starting_cash), "params": params,
            "params_hash": A.params_hash(params),
            "backtest_start_time": start_time, "backtest_end_time": end_time,
            "symbols": sorted(eng_cfg["candidates"]),
            "engineering": eng_cfg,
        }
        manifest = [
            {"role": "engineering_config", "path": str(eng_path), **A.file_sha256(eng_path)},
            {"role": "source:adapter", **code_hashes["osc_gap_pit1_gm_adapter.py"]},
            {"role": "source:backtest", **code_hashes["gap_pit1_gm_backtest.py"]},
            {"role": "source:decision", **code_hashes["decision.py"]},
        ]
        _write_json(out_dir / "config.json", config)
        _write_json(out_dir / "input_manifest.json", {
            "schema": SCHEMA, "run_id": run_id, "inputs": manifest,
            "code_hashes": code_hashes})
    else:
        data, manifest = _load_research_inputs(root, args.entry_date)
        snapshot = data["gate_sample"]
        decision = data["decision"]
        prescreen = data["prescreen"]
        day_state = data["day_state"]
        report = data["exec_report"]
        audit = G.audit_day(snapshot, decision, prescreen, day_state, args.entry_date)
        params = snapshot.get("execution_params") if isinstance(snapshot, dict) else None
        starting_cash, cash_problems = _starting_cash(report)
        param_problems = A.validate_execution_params(params)
        if not audit.get("entry_snapshot_ready") or param_problems or cash_problems:
            reasons = []
            if not audit.get("entry_snapshot_ready"):
                reasons.extend(audit.get("reasons") or ["entry_snapshot_not_ready"])
            reasons.extend(param_problems)
            reasons.extend(cash_problems)
            config = {
                **base_config, "sample_role": ("independent_forward" if args.entry_date >= G.INDEPENDENT_ENTRY_START
                                               else "historical_mechanism"),
                "research_only": True,
                "starting_cash": starting_cash,
                "params": A.json_safe(params if isinstance(params, dict) else {}),
                "params_hash": A.params_hash(params) if isinstance(params, dict) else None,
                "backtest_start_time": f"{args.entry_date} 09:30:00",
                "backtest_end_time": f"{args.entry_date} 15:05:00",
                "symbols": [],
            }
            summary = _make_blocked_outputs(out_dir, config, manifest,
                                            "entry_or_cash_gate_not_passed", reasons)
            print(json.dumps({"out": str(out_dir), "status": summary["status"],
                              "reasons": summary["reasons"]}, ensure_ascii=False))
            return 0
        intent = A.build_intentions_from_audited(
            args.entry_date, args.arm, snapshot, audit, starting_cash, params)
        if intent.get("status") != "ready":
            config = {
                **base_config, "sample_role": ("independent_forward" if args.entry_date >= G.INDEPENDENT_ENTRY_START
                                               else "historical_mechanism"),
                "research_only": True, "starting_cash": starting_cash,
                "params": A.json_safe(params), "params_hash": A.params_hash(params),
                "backtest_start_time": f"{args.entry_date} 09:30:00",
                "backtest_end_time": f"{args.entry_date} 15:05:00",
                "symbols": [],
            }
            summary = _make_blocked_outputs(out_dir, config, manifest,
                                            "intention_not_ready",
                                            intent.get("reasons") or ["intent_not_ready"],
                                            intentions_payload=intent)
            print(json.dumps({"out": str(out_dir), "status": summary["status"],
                              "reasons": summary["reasons"]}, ensure_ascii=False))
            return 0
        # G2-02：参考 10:00 棒必须覆盖完整 qualified_codes 全集，而不只是最终入选票；
        # 未入选的第 3/4 名输入棒同样可能改变排序与入选集合。
        qualified_codes = sorted({str(c) for c in (audit.get("decision_replay", {}).get("qualified_codes") or [])})
        reference_bars = {}
        missing_local_bars = []
        for code in qualified_codes:
            if code in (snapshot.get("bars") or {}):
                reference_bars[code] = dict(snapshot["bars"][code])
            else:
                missing_local_bars.append(code)
        if missing_local_bars:
            reasons = ["qualified_local_reference_bar_missing:" + "|".join(missing_local_bars)]
            config = {
                **base_config, "sample_role": config_role(args.entry_date),
                "research_only": True, "starting_cash": starting_cash,
                "params": A.json_safe(params), "params_hash": A.params_hash(params),
                "backtest_start_time": f"{args.entry_date} 09:30:00",
                "backtest_end_time": f"{args.entry_date} 15:05:00",
                "symbols": [],
            }
            summary = _make_blocked_outputs(out_dir, config, manifest,
                                            "qualified_local_reference_bar_missing", reasons,
                                            intentions_payload={**intent, "reasons": reasons})
            print(json.dumps({"out": str(out_dir), "status": summary["status"],
                              "reasons": summary["reasons"]}, ensure_ascii=False))
            return 0
        intent_payload = {**intent, "qualified_codes": qualified_codes,
                          "sample_role": config_role(args.entry_date),
                          "research_only": True, "reference_bars": reference_bars}
        _write_json(out_dir / "intentions.json", intent_payload)
        _write_csv(out_dir / "intentions.csv", [
            "date", "arm", "code", "gap", "rank", "reference_entry_price",
            "reference_qty", "reference_fee", "params_hash", "intent_id",
            "selection_rank", "reference_notional", "reference_cash_after",
            "entry_status", "prev_close", "ma20", "dev20", "temp"],
            intent.get("intentions") or [])
        # 计算回测结束日：入场日 + 所需持有期（temp 分层）内的日历交易日，不读取未来价格。
        _, hold_days, _, _ = C.layered_exit_params(params.get("temp"))
        cal = [str(r.get("date"))[:10] for r in
               (_load_json(root / "t_io" / "cache" / "daily_kline" /
                           "index_sh000001.json").get("rows") or [])
               if isinstance(r, dict) and r.get("date")]
        later = [d for d in sorted(set(cal)) if d >= args.entry_date]
        end_date = args.end_date or (later[min(len(later) - 1, int(hold_days))]
                                     if later else args.entry_date)
        config = {
            **base_config, "sample_role": config_role(args.entry_date),
            "research_only": True, "starting_cash": float(starting_cash),
            "params": A.json_safe(params), "params_hash": A.params_hash(params),
            "backtest_start_time": f"{args.entry_date} 09:30:00",
            "backtest_end_time": f"{end_date} 15:05:00",
            "symbols": sorted({str(i["code"]) for i in intent.get("intentions") or []}),
            "qualified_codes": qualified_codes,
            "reference_bars": reference_bars,
        }
        _write_json(out_dir / "config.json", config)
        _write_json(out_dir / "input_manifest.json", {
            "schema": SCHEMA, "run_id": run_id, "inputs": manifest,
            "code_hashes": code_hashes})

    # 真正启动 GM 前写 run.log 与 config env；不把 token 落盘。
    _append_log(out_dir, "[main] launching MODE_BACKTEST (mode literal=backtest)")
    gm_api = _gm_api()
    token = _load_token()
    if not token:
        return _fail_after_config(out_dir, config, "token_unavailable")
    os.environ["GAP_PIT1_GM_CONFIG"] = str((out_dir / "config.json").resolve())
    saved_argv = list(sys.argv)
    saved_cwd = os.getcwd()
    sys.argv = [saved_argv[0]]  # 防止自定义参数进入 gm.api.basic.run 的 OptionParser
    try:
        # GM SDK 会在进程 cwd 创建 gmcache/；切到本次 run 输出目录内，保证不越界。
        os.chdir(str(out_dir))
        gm_api.run(
            strategy_id=config["strategy_id"],
            filename=os.path.basename(__file__),
            mode=gm_api.MODE_BACKTEST,
            token=token,
            backtest_start_time=config["backtest_start_time"],
            backtest_end_time=config["backtest_end_time"],
            backtest_initial_cash=config["starting_cash"],
            backtest_transaction_ratio=1,
            backtest_commission_ratio=config.get("gm_commission_ratio", 0.0),
            backtest_commission_unit=config.get("gm_commission_unit", 0.0),
            backtest_slippage_ratio=config.get("gm_slippage_ratio", 0.0),
            backtest_adjust=getattr(gm_api, "ADJUST_PREV", 1),
        )
    except Exception as exc:
        msg = str(exc)
        if token:
            msg = msg.replace(token, "***")
        _append_event(out_dir, {"event": "gm_run_exception", "error": type(exc).__name__,
                                "message": msg[:400]})
        _append_log(out_dir, f"[main] gm.run exception {type(exc).__name__}: {msg[:300]}")
        return _fail_after_config(out_dir, config, "gm_run_exception:" + type(exc).__name__)
    finally:
        sys.argv = saved_argv
        try:
            os.chdir(saved_cwd)
        except Exception:
            pass
    if not (out_dir / "summary.json").exists():
        _append_log(out_dir, "[main] gm.run returned without on_backtest_finished summary")
        return _fail_after_config(out_dir, config, "no_finalize_summary")
    _append_log(out_dir, "[main] gm.run completed")
    print(json.dumps({"out": str(out_dir), "status": "completed",
                      "summary": str(out_dir / "summary.json")}, ensure_ascii=False))
    return 0


def config_role(entry_date: str) -> str:
    return "independent_forward" if str(entry_date) >= G.INDEPENDENT_ENTRY_START else "historical_mechanism"


def _fail_after_config(out_dir: Path, config: dict, reason: str):
    if not (out_dir / "summary.json").exists():
        _append_event(out_dir, {"event": "run_failed", "reason": reason,
                                "run_id": config.get("run_id"),
                                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        _write_json(out_dir / "summary.json", {
            "schema": SCHEMA, "run_id": config.get("run_id"),
            "mode": "MODE_BACKTEST", "mode_literal": "backtest",
            "entry_date": config.get("entry_date"), "arm": config.get("arm"),
            "sample_role": config.get("sample_role"), "status": "failed",
            "reasons": [reason], "gm_started": True,
            "performance_comparison": "not_run/engineering_only",
            "production_change_authorized": False,
            "output_file_hashes": A.output_file_hashes(out_dir),
        })
    print(json.dumps({"out": str(out_dir), "status": "failed", "reason": reason},
                     ensure_ascii=False))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
