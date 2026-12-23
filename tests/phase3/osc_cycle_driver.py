# -*- coding: utf-8 -*-
"""超跌跳空确认 · **两日全周期纸面演练**（离线段驱动，由 test_osc_full_cycle 以子进程调用）。

与 `gm_main_hook_driver.py` 的区别：那个只验"钩子闸与定序"（钩子被换成记录器）；
**本驱动把钩子真跑一遍**——预筛→买→成交回报→入账本→次日早盘卖→14:50 止损，
用可编程假 GM（取数/账户/下单全假）在**沙箱目录**走完两天。不触生产状态、不下真单。

假件三件：
  · `fake provider` + `fake sym2board_map`（注入 prescreen）→ 确定性造「热门板块 + 超跌票」
  · `gm.api.history` → 按 (frequency, fields) 造 10:00 棒 / 早盘最高 / 14:50 现价
  · `gm.api.order_volume` + `FakeAccount` → 记录委托；驱动把成交回报喂回 `GM.on_order_status`，
    让**真实**的成交入账与账本登记路径跑起来。

输出一行 `RESULT <json>` 供测试断言。
"""
import json
import os
import sys
import tempfile
import types
from datetime import datetime, timedelta

ROOT = os.environ.get("SMOKE_ROOT") or r"E:\superTrader"
TMP = tempfile.mkdtemp(prefix="osc_cycle_")
BOOK = os.path.join(TMP, "book")
os.makedirs(BOOK, exist_ok=True)
os.environ["GM_BRIDGE_DIR"] = os.path.join(TMP, "bridge")
os.environ["SUPERTRADER_ROOT"] = ROOT

import pandas as pd                                                    # noqa: E402

BASE = 10.0        # 合成票的基准价
NDAYS = 29         # 日线根数（>20 供 MA20）

# 每票剧本：slope=日线斜率(负=超跌) / gap=10:00 相对昨收的涨幅 / lu=是否昨日涨停(提供热门板块票数)
#          pop=次日早盘最高相对入场价倍数 / eod=14:50 收盘相对入场价倍数
SPEC = {
    # 三只超跌票（候选；slope 负 ⇒ 昨收 < MA20）
    "600001": {"slope": -0.004, "gap": 0.05, "lu": False, "pop": 1.05, "eod": 0.99},
    # 深超跌（dev20 < −7%，供 sl5_deep）× 14:50 跌 8%；
    # 2026-12-20 起生产三档 pop 目标统一 −0.5%：600002/600003 早盘最高分别只到
    # 入场价 0.994× / 0.99×（均低于 0.995× 阈值 ⇒ 早盘 hold），让跨日加仓合并与
    # 14:50 SL5 只深止损场景继续被真实执行路径覆盖。
    "600002": {"slope": -0.012, "gap": 0.08, "lu": False, "pop": 0.994, "eod": 0.92},
    "600003": {"slope": -0.004, "gap": 0.03, "lu": False, "pop": 0.99, "eod": 1.00},
    # 第 2 天加入：账户持有但无人认领（归属硬锁必须拦住它的买单）
    "600099": {"slope": -0.004, "gap": 0.06, "lu": False, "pop": 1.00, "eod": 1.00},
    # 三只昨日大涨票（只贡献"板块涨停家数"⇒ 半导体成为热门板块；自己不是超跌票）
    "600004": {"slope": 0.006, "gap": 0.00, "lu": True, "pop": 1.00, "eod": 1.00},
    "600005": {"slope": 0.006, "gap": 0.00, "lu": True, "pop": 1.00, "eod": 1.00},
    "600006": {"slope": 0.006, "gap": 0.00, "lu": True, "pop": 1.00, "eod": 1.00},
}
SECTOR_CODES = list(SPEC)
ACCOUNT_CASH = 320000.0    # 2026-10-19 任务B：fill 事件价改喂真实入场价（见 feed_fills），
                           # d1 买入现金占用较旧口径（昨收价）多 ~1.5 万 ⇒ 期初现金补齐，
                           # 保持 d2 现金轨道与历史断言校准点一致（600002 跨日加仓 2600 股档）。


def prev_close(code):
    """与 daily_many 生成的末根收盘一致（昨收）。"""
    return BASE * (1.0 + SPEC[code]["slope"] * (NDAYS - 1))


def entry_price(code):
    """10:00 收盘 = 昨收 ×(1+gap) —— 入场价口径。"""
    return prev_close(code) * (1.0 + SPEC[code]["gap"])


# ══════════════ 假 gm.api ══════════════
gm_api = types.ModuleType("gm.api")
for k, v in {"MODE_LIVE": 1, "MODE_BACKTEST": 2, "ADJUST_PREV": 1, "ADJUST_NONE": 0,
             "OrderSide_Buy": 1, "OrderSide_Sell": 2, "OrderType_Market": 1,
             "OrderType_Limit": 2, "PositionEffect_Open": 1, "PositionEffect_Close": 2,
             "PositionSide_Long": 1}.items():
    setattr(gm_api, k, v)
gm_api.subscribe = lambda **k: None
gm_api.history_n = lambda **k: []
gm_api.current = lambda *a, **k: []


def _history(symbol=None, frequency=None, fields=None, start_time=None, end_time=None,
             df=False, **kw):
    """按 (frequency, fields) 分辨调用方，返回合成的 df。"""
    syms = symbol if isinstance(symbol, list) else [symbol]
    day = str(start_time)[:10]
    rows = []
    for s in syms:
        c = str(s).split(".")[-1]
        sp = SPEC.get(c)
        if not sp or c not in ACTIVE:                     # ACTIVE：当天可交易的合成票
            continue
        pc = prev_close(c)
        if df and frequency == "1800s" and "low" in (fields or ""):        # 10:00 买侧棒
            rows.append({"symbol": s, "eob": "%s 10:00:00" % day, "open": pc,
                         "high": pc * (1 + sp["gap"]), "low": pc,          # low == 昨收 ⇒ 缺口未回补
                         "close": pc * (1 + sp["gap"]),
                         "volume": 1000.0, "amount": pc * 1000.0})         # VWAP == low < close
        elif df and frequency == "1800s" and "high" in (fields or ""):     # 次日早盘最高
            rows.append({"symbol": s, "eob": "%s 10:00:00" % day,
                         "high": entry_price(c) * sp["pop"]})
        elif df and frequency == "60s":                                    # 14:50 现价
            rows.append({"symbol": s, "eob": "%s 14:50:00" % day,
                         "close": entry_price(c) * sp["eod"]})
    return pd.DataFrame(rows)


gm_api.history = _history
sys.modules["gm.api"] = gm_api


class FakeProvider(object):
    """`daily_many(codes, days)` → {code: DataFrame(date, close)}。"""

    def daily_many(self, codes, days=40):
        dates = (["2026-09-%02d" % (d + 1) for d in range(20)]
                 + ["2026-10-%02d" % (d + 1) for d in range(1, 10)])[:NDAYS]
        out = {}
        for c in codes:
            sp = SPEC.get(c)
            if not sp or c not in ACTIVE:  # 未激活票不进预筛，避免制造全池 10:00 数据不完整
                continue
            closes = [BASE * (1.0 + sp["slope"] * i) for i in range(NDAYS)]
            if sp["lu"]:
                closes[-1] = closes[-2] * 1.10                 # 昨日 +10% ⇒ 计入涨停家数
            out[c] = pd.DataFrame({"date": dates, "close": closes})
        return out


class FakeAccount(object):
    def __init__(self):
        self.cash = ACCOUNT_CASH
        self.pos = {}

    def cash(self):
        return {"available": self.cash, "total": self.cash}

    def positions(self, symbol=None, side=None):
        out = []
        for s, v in self.pos.items():
            if symbol and s != symbol:
                continue
            out.append(types.SimpleNamespace(symbol=s, volume=v["qty"],
                                             available=v["available"], vwap=v["vwap"]))
        return out


ACCT = FakeAccount()
ORDERS = []
ACTIVE = set(SPEC) - {"600099"}   # 当天"可交易"的合成票（600099 第 2 天才进池）


def _order_volume(**kw):
    ORDERS.append(kw)
    return [{"id": "O%d" % len(ORDERS), "status": 0}]     # 与 _get_orders 的编号一致


gm_api.order_volume = _order_volume


_ACCT_SELL_APPLIED = set()


def _get_orders(symbol=None, **kw):
    """轮询终态：把已记录的委托当作"全部成交"（真实 GM 也会这么回）。

    卖出同步回报 status=3 时，账户持仓应与账本扣减保持一致（W51 覆盖闸按真实
    账户快照校验；不能让假账户停在旧仓位造成伪 account_only）。现金仍由后续
    feed_fills 回调入账，保留早盘卖→现金接力等待的既有时间线。
    """
    out = []
    for i, od in enumerate(ORDERS):
        if symbol and od["symbol"] != symbol:
            continue
        px = float(od.get("price") or 0)
        oid = "O%d" % (i + 1)
        if int(od.get("side") or 0) == 2 and oid not in _ACCT_SELL_APPLIED:
            _ACCT_SELL_APPLIED.add(oid)
            sym = od["symbol"]
            if sym in ACCT.pos:
                v = ACCT.pos[sym]
                nq = max(0, int(v["qty"]) - int(od["volume"]))
                na = max(0, int(v["available"]) - int(od["volume"]))
                if nq <= 0:
                    ACCT.pos.pop(sym, None)
                else:
                    ACCT.pos[sym] = {"qty": nq, "available": na, "vwap": v["vwap"]}
        out.append({"id": oid, "status": 3, "symbol": od["symbol"],
                    "volume": int(od["volume"]), "filled_volume": int(od["volume"]),
                    "filled_vwap": px, "price": px})
    return out


gm_api.get_orders = _get_orders

# ══════════════ 导入真 gm_main ══════════════
sys.path.insert(0, os.path.join(ROOT, "execution", "auto"))
import importlib.util                                                  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "gm_main", os.path.join(ROOT, "execution", "auto", "gm_main.py"))
GM = importlib.util.module_from_spec(spec)
sys.modules["gm_main"] = GM
spec.loader.exec_module(GM)
OSC = sys.modules["oversold_gap_confirm"]

GM._AUDIT_LOG_PATH = os.path.join(TMP, "backtrace.jsonl")
GM._AUDIT_MIRROR_PATH = os.path.join(TMP, "auto_backtrace.jsonl")
# W51：本 legacy 全周期演练固定 mid 温度（>40 <=60），不得读取真实仓库 composite_temp.json
# 当前值污染 +3% 场景；独立 Tcombo 专项测试仍覆盖 +2%/+3%/+5% 生产分层。
_TEMP_FP = os.path.join(TMP, "composite_temp.json")
with open(_TEMP_FP, "w", encoding="utf-8") as _tf:
    json.dump({"2026-10-09": {"sent_ma": 50.0}}, _tf)
OSC.executor._TEMP_FP = _TEMP_FP
OSC.executor._TEMP_CACHE.update({"date": None, "value": None})
GM.ops_guard = type("_OG", (), {"bootstrap_logging": lambda *a, **k: None,
                                "ensure_watcher": lambda *a, **k: None})()
import atexit                                                          # noqa: E402
try:
    atexit.unregister(GM._gm_atexit_banner)
except Exception:
    pass

GM._OSC_BOOK_DIR = BOOK
GM.OSC_RT.book_dir = BOOK
OSC.prescreen.default_provider = lambda: FakeProvider()
OSC.prescreen.sym2board_map = lambda: {c: "半导体" for c in SECTOR_CODES}
# ㉚（2026-11-13 fail-closed）后：猎手表覆盖不再扩大宇宙——合成票必须同时是
# industry_map 的合法成员（非 ST/退市/北交所/B股）才会进预筛宇宙。
# 旧驱动只注入 sym2board_map、industry_map 走生产真表（不含 6000xx 合成码）⇒ 全宇宙被剔。
# 修法：写沙箱版 industry_map.csv（合成码 → 半导体），并指向它。
import csv as _csv                                                       # noqa: E402
_IM_FP = os.path.join(TMP, "industry_map.csv")
with open(_IM_FP, "w", encoding="utf-8-sig", newline="") as _f:
    _w = _csv.writer(_f)
    _w.writerow(["代码", "名称", "行业名称"])
    for _c in SECTOR_CODES:
        _w.writerow([_c, "合成%s" % _c, "半导体"])
OSC.prescreen._INDUSTRY_MAP_FP = _IM_FP
# 2026-12-15：预筛新增「昨收新鲜度」校验（以交易日历为准）。合成票日线止于 2026-10-09，而驱动的
# 「今天」取真实当日 ⇒ 注入与 FakeProvider.daily_many 夹具同日的日历，合成票才不会被当成陈旧票剔除。
OSC.prescreen._calendar_trading_days = lambda: (
    ["2026-09-%02d" % (d + 1) for d in range(20)]
    + ["2026-10-%02d" % (d + 1) for d in range(1, 10)])
# P0-3（2026-10-26）：init 预筛主路径置 no-op——本驱动验的是逐日全周期交易行为，
# 不让 init 预筛抢跑 09:31 钩子的戏份；prescreen_init 自身由 test_osc_prescreen_init 覆盖。
OSC.prescreen_init = lambda *a, **k: False
from tests.phase3.regime_fixtures import valid_board_regime_ctx, valid_regime_ctx  # noqa: E402


class Ctx(object):
    def __init__(self, mode=1):
        self.mode = mode
        self.now = None
        self.account = (lambda: ACCT)


ctx = Ctx()
GM.init(ctx)

# 正常全周期使用结构完整的 range detect 返回；冻结 uni_down 仍由 W45 专项测试覆盖。
import analysis.index_regime as _ir                                   # noqa: E402
_ir.GM_DATA_READY = True
GM._index_daily_df = lambda *a, **k: types.SimpleNamespace(empty=False)
GM._append_index_forming = lambda df, symbol: df


def _fake_range_detect(**kwargs):
    regime = "range"
    symbol = kwargs.get("index_symbol") or "SHSE.000001"
    context = valid_regime_ctx(kwargs["as_of"], symbol, regime,
                               mode=kwargs.get("mode") or "morning")
    return type("_Regime", (), {"value": regime})(), 0.0, context


_ir.detect_index_regime = _fake_range_detect
out = {"stock_n": len(GM.STOCKS), "days": {}}
FED = set()


def feed_fills():
    """把尚未回报的委托当作"全部成交"喂回 on_order_status（走真实入账/账本路径）。

    ⚠️ 成交价口径（2026-10-19 任务B 起必须真实）：市价委托 `od` 不带 price，原先回退
    `prev_close` 只是"随便给个正数"（成交回报从不进账本，价格无人消费）。
    任务B 后 `fillbackfill.apply_fill` 会把事件价**写进账本 entry_price** ⇒
    必须喂**真实意图价**：买 = 10:00 收盘（`entry_price`，executor 的下单参考价），
    卖 = 决策价（本驱动里卖点价格不影响后续断言，回退昨收即可）。
    """
    for i, od in enumerate(ORDERS):
        if i in FED:
            continue
        FED.add(i)
        sym = od["symbol"]
        qty = int(od["volume"])
        side = int(od["side"])
        _c0 = str(sym).split(".")[-1]
        px = float(od.get("price") or 0) or \
            (entry_price(_c0) if side == 1 else prev_close(_c0))
        GM.on_order_status(ctx, {"symbol": sym, "status": 3, "volume": qty, "side": side,
                                 "filled_vwap": px, "price": px,
                                 "id": "F%d" % i})
        c = f"SHSE.{sym.split('.')[-1]}" if str(sym).split(".")[-1][:1] in "569" \
            else f"SZSE.{sym.split('.')[-1]}"
        prev = ACCT.pos.get(c) or {"qty": 0, "available": 0, "vwap": px}
        if side == 1:                       # 买：当日 available=0（T+1）
            ACCT.cash -= qty * px
            ACCT.pos[c] = {"qty": prev["qty"] + qty, "available": prev["available"],
                           "vwap": px}
        else:                               # 卖
            ACCT.cash += qty * px
            if "O%d" % (i + 1) in _ACCT_SELL_APPLIED:
                continue                    # 持仓扣减已由同步成交回报完成，避免重复扣
            nq = max(0, prev["qty"] - qty)
            if nq == 0:
                ACCT.pos.pop(c, None)
            else:
                ACCT.pos[c] = {"qty": nq, "available": max(0, prev["available"] - qty),
                               "vwap": prev["vwap"]}


def unlock_all():
    """跨日：T+1 解锁（隔夜后 available = qty）。"""
    for s, v in list(ACCT.pos.items()):
        ACCT.pos[s] = {"qty": v["qty"], "available": v["qty"], "vwap": v["vwap"]}


def drive(day_idx, plan):
    """按时点依次打 on_bar；**每个时点后立刻喂成交回报**（真实 fill 回调在委托后 1s 内到）。"""
    day = (datetime.now() + timedelta(days=day_idx)).date()
    for hh, mm in plan:
        ctx.now = datetime(day.year, day.month, day.day, hh, mm)
        GM.on_bar(ctx, [])
        feed_fills()
    return str(day)


def book():
    fp = os.path.join(BOOK, "positions.json")
    if not os.path.exists(fp):
        return {}
    try:
        return json.load(open(fp, encoding="utf-8")).get("open") or {}
    except Exception:
        return {}


def jload(name):
    fp = os.path.join(BOOK, name)
    return json.load(open(fp, encoding="utf-8")) if os.path.exists(fp) else {}


def events():
    fp = os.path.join(os.environ["GM_BRIDGE_DIR"],
                      "events_%s.jsonl" % datetime.now().strftime("%Y%m%d"))
    rows = []
    if os.path.exists(fp):
        for ln in open(fp, encoding="utf-8"):
            try:
                e = json.loads(ln)
            except Exception:
                continue
            if e.get("event") == "order":
                rows.append((e.get("code"), e.get("order_type"), e.get("side")))
    return rows


# ══════════════ 第 1 天 ══════════════
# 2026-10-14：把**买不进替补**的总闸打开并补上 10:08 / 10:14 两格 —— 本场景里三笔首单
# 都会回报成交（`_get_orders` 恒回 status=3）⇒ `pending` 为空 ⇒ 补单轮**空转**（不撤单、
# 不下新单）。用途：验证两个新钩子在**真 gm_main.on_bar** 里确实被分发到，且不影响既有行为。
GM.PARAMS["osc_backfill_enabled"] = True
# 现金恢复有界等待在离线驱动中不退让语义，只消除真实 sleep。
GM.PARAMS["osc_cash_recovery_poll_rounds"] = 3
GM.PARAMS["osc_cash_recovery_poll_sleep_sec"] = 0.0
d1 = drive(0, [(9, 31), (10, 0), (10, 8), (10, 14), (14, 50)])
f1 = jload("fills_%s.json" % d1)
out["days"]["d1"] = {
    "date": d1,
    "candidates": sorted(OSC.hooks._STATE["candidates"]),
    "orders": [(o["symbol"].split(".")[-1], int(o["volume"]), int(o["side"])) for o in ORDERS],
    "buys": [(b["code"], b["qty_placed"], b["status"]) for b in f1.get("buys", [])],
    "summary": f1.get("summary"),
    "book_before_fill": sorted(book()),
    "sell_d1": jload("sells_close_%s.json" % d1).get("summary"),
    "lock_events": 0,
}
out["days"]["d1"]["acct"] = {s: v["qty"] for s, v in ACCT.pos.items()}
out["days"]["d1"]["book_after_fill"] = {c: {k: v[k] for k in ("entry_date", "entry_price", "qty", "dev20")}
                                        for c, v in book().items()}
out["days"]["d1"]["order_event_types"] = sorted({t for _c, t, _s in events()})
# 2026-10-14：补单轮的接线证据（两格都跑到 ⇒ [0,1]）+ 当日状态落盘存在
out["days"]["d1"]["backfill_rounds_done"] = sorted(OSC.hooks._STATE.get("backfill", {}).keys())
out["days"]["d1"]["backfill_pending_left"] = len(OSC.hooks._STATE.get("pending") or [])
out["days"]["d1"]["day_state_exists"] = os.path.exists(
    os.path.join(BOOK, "day_state_%s.json" % d1))

# ══════════════ 第 2 天 ══════════════
unlock_all()
SCENARIO = os.environ.get("OSC_CYCLE_SCENARIO", "main")
if SCENARIO == "unclaimed":
    ACTIVE.add("600099")                              # 新票进候选，但账户已持有它（无人认领）
    ACCT.pos["SHSE.600099"] = {"qty": 500, "available": 500, "vwap": 9.0}
n_ord_before = len(ORDERS)
# 10:00 卖单留痕已确认，但 ACCT.cash 要等 on_bar 返回后的 feed_fills 才增加；
# 首轮因此 waiting，10:01 必须只复用固定快照完成接力，而不是重跑首轮。
d2 = drive(1, [(9, 31), (10, 0), (10, 1), (14, 50)])
s_m = jload("sells_morning_%s.json" % d2)
s_c = jload("sells_close_%s.json" % d2)
d2_state = jload("day_state_%s.json" % d2)
out["days"]["d2"] = {
    "date": d2,
    "candidates": sorted(OSC.hooks._STATE["candidates"]),
    "orders": [(o["symbol"].split(".")[-1], int(o["volume"]), int(o["side"]))
               for o in ORDERS[n_ord_before:]],
    "morning_sells": [(x["code"], x["reason"], x["status"]) for x in s_m.get("sells", [])],
    "morning_summary": s_m.get("summary"),
    "close_sells": [(x["code"], x["reason"], x["status"]) for x in s_c.get("sells", [])],
    "close_summary": s_c.get("summary"),
    "cash_relay": d2_state.get("cash_relay") or {},
    "morning_cash": d2_state.get("morning_cash") or {},
    "morning_sell_records": s_m.get("sells") or [],
    "book_after": {c: {k: v[k] for k in ("entry_date", "qty", "days_held")}
                   for c, v in book().items()},
    "acct": {s: v["qty"] for s, v in ACCT.pos.items()},
}
# 审计里的归属硬锁事件
conf = []
if os.path.exists(GM._AUDIT_LOG_PATH):
    for ln in open(GM._AUDIT_LOG_PATH, encoding="utf-8"):
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if e.get("event") == "strategy_lock_conflict":
            conf.append({k: e.get(k) for k in ("code", "reason", "strategy")})
out["lock_conflicts"] = conf
cov_blocks = []
if os.path.exists(GM._AUDIT_LOG_PATH):
    for ln in open(GM._AUDIT_LOG_PATH, encoding="utf-8"):
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if e.get("event") == "osc_coverage_buy_block":
            cov_blocks.append({k: e.get(k) for k in
                               ("reason", "coverage_status", "account_only",
                                "unclassified_account_positions", "quantity_mismatch")})
out["coverage_buy_blocks"] = cov_blocks
out["scenario"] = SCENARIO
out["book_files"] = sorted(os.listdir(BOOK))

try:
    GM._audit_close()
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass

print("RESULT " + json.dumps(out, ensure_ascii=False, default=str))
