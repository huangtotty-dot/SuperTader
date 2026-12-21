# coding=utf-8
"""
gm_main.py — 掘金量化策略入口（P4-1 迁入自 goldminer main.py，v1.1.0 WIP）

⚠️ 2026-10-12 owner 决策「超跌跳空确认接管 / 旧引擎删干净」后的**唯一策略链**：
  超跌跳空确认（超跌跳空确认）10:00 买侧 / 10:00 早盘冲高卖 / 14:50 止损与到期。
  旧镜像做T引擎（BASE 建仓/信号/卖出门链 + sell_channels/sell_state/t_engine_auto）、
  开盘强制对齐（OPEN_ALIGN）、开盘低开反转（OGR）**均已整链删除**，勿照旧文档复原。
"""

from __future__ import print_function, absolute_import, division
from gm.api import *


def _gm_primitive_or_none(_name):
    """从 `gm.api` 模块取一个原语，**取不到返回 None**（不抛）。

    为什么需要它：`from gm.api import *` 是**通配导入** ⇒ 拿不到模块对象本身，没法对
    "版本间可能不存在"的原语做 getattr。而把原语**直接写进 `_GmPrimitives` 类体**
    （如 `order_cancel = staticmethod(order_cancel)`）会在**类定义时** NameError ⇒
    连 `import gm_main` 都失败 ⇒ 整个引擎起不来。撤单原语（2026-10-14 新增）正属此类：
    本机 `gm` 是**空命名空间桩**（`site-packages/gm` 无成员），名字无从验证。
    ⇒ 统一走本函数：缺席置 None，消费方（`GmGateway.cancel_order`）据此降级。

    ⚠️ 测试打桩：`from gm.api import *` 之后**类属性在定义时已固定**，故桩要写
    `GM._GmPrimitives.order_cancel = staticmethod(fake)`（与既有 `order_volume` 打桩同款）。
    """
    import sys as _sys
    _mod = _sys.modules.get("gm.api")
    return getattr(_mod, _name, None) if _mod is not None else None


import pandas as pd
from datetime import datetime, time as dtime
import os
import sys
import json
import math

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
# P4-1: 支撑模块整体副本在 _gm/（goldminer 内部 import 相对路径不变，仅指向 _gm）。
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)
_GM_DIR = os.path.join(PROJECT_DIR, "_gm")
if _GM_DIR not in sys.path:
    sys.path.insert(0, _GM_DIR)

# 仓根：让 `core.*`（cost_model / market_data.facade …）可导入。
# ⚠️ 必须 **append 而不是 insert**：insert 会把仓根顶到 `_gm/` 之前，于是
#    `import analysis.index_regime` 解析到仓根副本 ⇒ init 的 fail-loud 守卫直接 raise
#    （2026-10-12 实测就是这么把策略搞起不来的）。append 则 `_gm/` 优先级不变。
# ⚠️ PROJECT_DIR = execution/auto ⇒ 仓根要再上溯一层（dirname 两次）
_ROOT_DIR = os.environ.get("SUPERTRADER_ROOT") or os.path.dirname(os.path.dirname(PROJECT_DIR))
if _ROOT_DIR not in sys.path:
    sys.path.append(_ROOT_DIR)

from config.params import PARAMS
from utils.helpers import _now
from gm_bridge.writer import (
    write_order, write_order_ack, write_fill, write_reject, write_order_terminal,
    write_risk, write_heartbeat, check_kill_switch,
)
from gm_bridge import ops_guard

# 策略框架（2026-10-12）：多策略共存接缝层。framework/ 内**不得** import gm.api（仓规）⇒
# 掘金能力经 GmServices 注入；归属硬锁（一票一策略）在 framework/ownership.py。
from framework.ownership import Ownership, default_path as _ownership_path_fn
from framework.services import GmServices

# 唯一策略：超跌跳空确认（实现全在同名包内；本文件只做宿主与注入）
import oversold_gap_confirm as osc
# 2026-10-19 任务B：fill 事件驱动回填（成交回报即修 OSC 账本 + fills 留痕）。
from oversold_gap_confirm import fillbackfill as _osc_fillbackfill

# 策略账本目录（目录名由**策略包**声明：`osc.BOOK_DIRNAME` 刻意沿用历史名 weak_strong_book，
# 改名会让在途持仓与卖侧失联）。宿主用它做归属判定与 Runtime 注入。
_OSC_BOOK_DIR = os.path.join(
    os.environ.get("SUPERTRADER_ROOT", r"E:\superTrader"),
    "t_io", "state", osc.BOOK_DIRNAME)

# F1(2026-09-09) 退出留痕：gm SDK 把所有退出接到 os._exit（无 traceback、不跑 atexit），
# 死亡只能二分定位——注册自己的 atexit（LIFO 先于 gm 逻辑执行）写 risk:strategy_exit + 横幅。
# 有 banner/事件 = 优雅退出路径；硬 kill(taskkill/终止) 无 banner → 由 watcher 心跳兜底告警。
import atexit as _atexit


def _gm_atexit_banner():
    try:
        _ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # JSONL 审计按 run_id 去重；原有 risk/横幅保留，供 watcher 与控制台使用。
        _audit_strategy_exit("atexit")
        write_risk(_ts, "strategy_exit", "策略进程退出(atexit 优雅路径)")
        print(f"\n===== strategy exit atexit {_ts} (pid={os.getpid()}) =====", flush=True)
    except Exception:
        _swallow("exec.gm_main._gm_atexit_banner")  # 原静默吞点：计数化（P1-6 三批），行为等价


_atexit.register(_gm_atexit_banner)


# ── P0-2 Fix B/C(2026-09-11 Q-20260911-2): fill 记账与下单解耦（轮询兜底版，低风险替代抽取） ──
def _pending_recon_candidates(context, sym, side=None):
    """兼容旧单槽 fixture，并读取新多委托记录；只返回未关闭候选项。"""
    out = []
    for key, rec in (getattr(context, "_pending_recon", None) or {}).items():
        if not isinstance(rec, dict) or rec.get("closed"):
            continue
        rec_sym = rec.get("sym") or str(key).split("#")[0]
        if str(rec_sym) != str(sym):
            continue
        if side is not None and str(rec.get("side") or "").upper() != str(side).upper():
            continue
        out.append(rec)
    return out


def _find_pending_recon(context, sym, order_id="", side=None):
    """真实 ID 只精确匹配；空 ID 仅在 symbol+side 候选唯一时认领。"""
    candidates = _pending_recon_candidates(context, sym, side=side)
    wanted = str(order_id or "")
    if wanted:
        hits = [rec for rec in candidates
                if wanted in {str(i) for i in (rec.get("order_ids") or []) if i}]
        return hits[0] if len(hits) == 1 else None
    return candidates[0] if len(candidates) == 1 else None


def _mark_pending_recon(context, code, sym, side, qty, px, orders,
                        order_price_kind="market_protection"):
    """逐委托登记参考价；同 symbol 新委托使用独立键，绝不覆盖旧委托。"""
    try:
        if getattr(context, "mode", None) != MODE_LIVE:
            return
        _ids = []
        for _o in (orders if isinstance(orders, list) else [orders]):
            if isinstance(_o, dict):
                _i = _o.get("id") or _o.get("order_id")
                if _i:
                    _ids.append(str(_i))
        _rec = getattr(context, "_pending_recon", None)
        if _rec is None:
            context._pending_recon = {}
            _rec = context._pending_recon
        key = str(sym)
        if key in _rec:
            suffix = _ids[0] if len(_ids) == 1 else str(len(_rec) + 1)
            key = "%s#%s" % (sym, suffix)
            seq = 2
            while key in _rec:
                key = "%s#%s-%d" % (sym, suffix, seq)
                seq += 1
        _rec[key] = {"code": code, "sym": sym, "side": side, "qty": int(qty or 0),
                     "px": float(px or 0),
                     "order_price_kind": str(order_price_kind or "market_protection"),
                     "ts_dt": datetime.now(), "order_ids": _ids, "closed": False}
    except Exception:
        _swallow("exec.gm_main._mark_pending_recon")  # 原静默吞点：计数化（P1-6 三批），行为等价


def _pending_recon_close(context, sym, order_id="", side=None):
    try:
        rec = _find_pending_recon(context, sym, order_id=order_id, side=side)
        if rec is not None:
            rec["closed"] = True
    except Exception:
        _swallow("exec.gm_main._pending_recon_close")  # 原静默吞点：计数化（P1-6 三批），行为等价


def _poll_pending_recon(context, now):
    """回调失效轮询兜底；多委托逐条恢复，空 ID 多候选保持 pending。"""
    try:
        if context.mode != MODE_LIVE:
            return
        _prec = getattr(context, "_pending_recon", None)
        if not _prec:
            return
        for _key, _rec in list(_prec.items()):
            try:
                if _rec.get("closed"):
                    _prec.pop(_key, None)
                    continue
                _sym = _rec.get("sym") or str(_key).split("#")[0]
                _ts = _rec.get("ts_dt")
                if _ts and (now - _ts).total_seconds() < 90:
                    continue
                try:
                    _orders = _sdk_call("get_orders_poll", _partial(get_orders, symbol=_sym))
                except TypeError:
                    _orders = _sdk_call("get_orders_poll_all", get_orders)
                _ids = {str(_i) for _i in (_rec.get("order_ids") or []) if _i}
                if not _ids and _find_pending_recon(
                        context, _sym, side=_rec.get("side")) is not _rec:
                    continue
                _hits = []
                for _o in (_orders or []):
                    try:
                        if not isinstance(_o, dict) or str(_o.get("symbol") or "") != str(_sym):
                            continue
                        _oid = str(_o.get("id") or _o.get("order_id") or "")
                        if _ids and _oid not in _ids:
                            continue
                        if int(_o.get("status") or 0) == 3 and int(_o.get("volume") or 0) > 0:
                            _hits.append(_o)
                    except Exception:
                        _swallow("exec.gm_main._poll_pending_recon")  # 原静默吞点：计数化（P1-6 三批），行为等价
                        continue
                if len(_hits) != 1:
                    continue
                _hit = _hits[0]
                on_order_status(context, _hit)
                _rec["closed"] = True
                try:
                    write_risk(str(now), "fill_recovered_by_poll",
                               f"{_sym} 回调失效,轮询补记 fill qty={_hit.get('volume')}",
                               code=_rec.get("code", ""))
                except Exception:
                    _swallow("exec.gm_main._poll_pending_recon")  # 原静默吞点：计数化（P1-6 三批），行为等价
            except Exception:
                _swallow("exec.gm_main._poll_pending_recon")  # 原静默吞点：计数化（P1-6 三批），行为等价
                continue
    except Exception:
        _swallow("exec.gm_main._poll_pending_recon")  # 原静默吞点：计数化（P1-6 三批），行为等价


# P0-2 Fix A(2026-09-11 Q-20260911-2): gm SDK 同步直调（history_n/current/positions/account/order_volume）
# 无超时——挂死不返回也不抛，连坐 SDK 事件派发线程（09-11 14:50 on_bar 阻塞→fill 永久排队）。
# 统一套单 worker 线程池 + 15s 硬超时（略宽于数据侧 facade 12s），超时弃池重建抛 TimeoutError，
# 由各调用点既有 except 接住走拒单/告警/fail-open 路径。
import concurrent.futures as _cfmod
from functools import partial as _partial

try:
    from core.diag_metrics import swallow as _swallow
except ImportError:  # 路径未就绪的极端环境：计数降级为空操作，绝不崩主链（P1-6）
    def _swallow(*_a, **_k):
        return None

_SDK_CALL_TIMEOUT = 15.0
_SDK_POOL = _cfmod.ThreadPoolExecutor(max_workers=1, thread_name_prefix="gm-sdk")


def _sdk_call(desc, fn, *a, **k):
    """gm SDK 调用硬超时包装。注意：超时≠未成（单可能已报柜台）→ 须配合 Fix B 对账。"""
    global _SDK_POOL
    _fut = _SDK_POOL.submit(fn, *a, **k)
    try:
        return _fut.result(timeout=_SDK_CALL_TIMEOUT)
    except _cfmod.TimeoutError:
        try:
            _SDK_POOL.shutdown(wait=False)
        except Exception:
            _swallow("exec.gm_main._sdk_call")  # 原静默吞点：计数化（P1-6 三批），行为等价
        _SDK_POOL = _cfmod.ThreadPoolExecutor(max_workers=1, thread_name_prefix="gm-sdk")
        raise TimeoutError(f"gm SDK {desc} 超时>{_SDK_CALL_TIMEOUT}s（挂死，弃池）")

# ── 标的池（P3-2 池分管：auto 侧候选池单一真源 = superTrader config/auto_pool.py）──
# 原 hardcode 17 票迁出；消费方式与 utils/gm_token.py 读取 superTrader 配置同源（SUPERTRADER_ROOT）。
# 用绝对路径 importlib 加载：goldminer 自身也有 config 包，`from config.auto_pool` 会命中本仓 config。
def _load_auto_pool():
    import importlib.util as _ilu
    root = os.environ.get("SUPERTRADER_ROOT", r"E:\superTrader")
    path = os.path.join(root, "config", "auto_pool.py")
    if not os.path.exists(path):
        raise RuntimeError(f"auto 池配置缺失（P3-2 池分管依赖）: {path}")
    _spec = _ilu.spec_from_file_location("auto_pool", path)
    _m = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_m)
    return _m


_auto_pool = _load_auto_pool()
STOCKS = {code: v["gm_symbol"] for code, v in _auto_pool.AUTO_POOL.items()}

STOCK_NAMES = {code: v["name"] for code, v in _auto_pool.AUTO_POOL.items()}


# ── 持仓真源回写（2026-09-14 并表）──────────────────────────────
def _load_holdings_repo():
    """经 SUPERTRADER_ROOT 加载 src/holdings_repo.py（该模块自述设计为 goldminer 可跨仓 import）。"""
    import importlib.util as _ilu
    root = os.environ.get("SUPERTRADER_ROOT", r"E:\superTrader")
    path = os.path.join(root, "src", "holdings_repo.py")
    if not os.path.exists(path):
        return None
    _spec = _ilu.spec_from_file_location("holdings_repo", path)
    _m = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_m)
    return _m


_WB_DONE_DATE = None


def _writeback_holdings(context) -> int:
    """收盘后把**账户实际 qty/cost** 写回 superTrader 的 holdings.json（唯一持仓真源）。

    2026-09-14 并表：holdings.json 现承载 身份+实际持仓+目标底仓；本函数只同步"实际持仓"。
    **磁盘为基 + 只补丁 qty/cost**（沿用 Q-20260914-1 补丁语义）——绝不整写、绝不碰
    base（目标底仓）与 pre_close。只回写引擎**实际跟踪**的标的，未跟踪的跳过（不臆造）。
    返回回写票数。
    """
    repo = _load_holdings_repo()
    if repo is None:
        return 0
    disk = repo.load_auto()
    rev = {v: k for k, v in STOCKS.items()}          # gm_symbol → 6 位 code
    patch = {}
    for gm_sym, mp in (getattr(context, "manual_position", {}) or {}).items():
        code = rev.get(gm_sym)
        if not code or code not in disk:
            continue
        try:
            h = _get_holding(context, code, gm_sym)
        except Exception:
            _swallow("exec.gm_main._writeback_holdings")  # 原静默吞点：计数化（P1-6 三批），行为等价
            continue
        e = dict(disk[code])                          # 磁盘新值全保留
        e["qty"] = int(h.get("qty", 0) or 0)          # 唯一允许写的字段
        e["cost"] = round(float(h.get("cost", 0) or 0), 4)
        patch[code] = e
    if not patch:
        return 0
    repo.save_auto(patch, actor="auto_eod", reason="eod_writeback_qty_cost")
    print(f"[WRITEBACK] 持仓真源已回写 {len(patch)} 票（qty/cost；base/pre_close 未动）")
    return len(patch)


# ── 唯一策略：超跌跳空确认 ────────────────────────────────────────────
# 策略实现（决策核/预筛/执行核/四时点钩子/下单通道）整体在
# `execution/auto/oversold_gap_confirm/` 包里；本文件只剩宿主职责：
#   gm 回调 · 共享服务（服务容器/归属锁/审计/心跳/回写/指数态势）· 经 Runtime 注入。
# 策略细节见该包 __init__ 与 doc/solutions/2026-10-12_超跌跳空确认_策略详解.md。


# 历史常量：模拟盘初始资金（仅作「账户 cash 读不到时」的兜底估值；不再参与任何预算计算——
# 旧引擎的预算表/个股预算已随其删除）。
INITIAL_CASH = 150000

# ── P1-6(2026-10-26)：心跳降频 ──
# 原实现每根 60s bar 都打 2 次 SDK（全账户 positions + account cash），~480 次/日，
# 全挤在 max_workers=1 的 SDK 池里，是池排队的主要来源（纯监控产物不参与决策，
# 见 doc/research/2026-10-26_auto链路性能分析_实时性与负载.md H4）。
# 现改为**快照缓存**：距上次 SDK 刷新 ≥ _HB_SNAPSHOT_INTERVAL_SEC 才重取，其余 bar 写缓存值。
# ⚠️ 配套结论：heartbeat.json 的**文件写节拍不变**（仍每根 bar 覆写）——
#    watcher._check_heartbeat（gap>600s 告警）与 scripts/auto_process_guardian.py
#    （HEARTBEAT_STALE_SEC=180 判死拉起）都以文件 mtime 判活，mtime 节拍不变 ⇒
#    两处看门狗阈值**无需**联动放宽。SDK 调用量 480 → ~100 次/日。
_HB_SNAPSHOT_INTERVAL_SEC = 300
_HB_CACHE = {"ts": None, "positions": {}, "cash": None, "account_snapshot": None}


def _raw_code(symbol: str) -> str:
    return symbol.replace("SHSE.", "").replace("SZSE.", "").replace("BJ.", "")


def _maybe_clear_audit_log(context):
    """D8/F10: 仅回测模式清空审计文件；模拟盘(MODE_LIVE)保留追加。

    2026-07-31 上午段 backtrace 被 13:09 重启清空——回测设计误伤模拟盘审计。"""
    try:
        _is_live = context.mode == MODE_LIVE
    except Exception:
        _is_live = False
    if _is_live:
        return False
    try:
        _audit_close()  # 先释放句柄，否则 Windows 下 remove 失败
        if os.path.exists(_AUDIT_LOG_PATH):
            os.remove(_AUDIT_LOG_PATH)
            return True
    except Exception:
        _swallow("exec.gm_main._maybe_clear_audit_log")  # 原静默吞点：计数化（P1-6 三批），行为等价
    return False


def _get_holding(context, code: str, gm_symbol: str) -> dict:
    """多源持仓读取，按优先级：

    1. context.manual_position（即时缓存）
    2. context.account().positions()（优先，每30分钟对账）
    3. context.executed_orders（回退）
    """
    default = {"name": STOCK_NAMES.get(code, code), "qty": 0,
               "available": 0, "t_qty": 0, "cost": 0,
               "type": "stock", "pre_close": 0}
    now = _now()

    # 1. 每30分钟跟 gm.api positions 对账一次
    reconcile_interval = 1800
    # 2026-09-30 复盘实证：对账节流必须**按 symbol** 记账——原全局单时间戳使每个 30min
    # 窗口只有 STOCKS 序首那一票真正对账（09-29/09-30 的 reconcile_fix 全落在 588170），
    # 其余票的台账残影永远轮不到自愈（002451/603667 残留全天的直接原因之二）。
    _recs = getattr(context, "_last_position_reconcile", None)
    if not isinstance(_recs, dict):          # 兼容旧的全局 datetime 形态
        _recs = {}
        context._last_position_reconcile = _recs
    last_rec = _recs.get(gm_symbol)
    # F2: 模拟盘模式启用对账，回测模式跳过
    try:
        _is_live = context.mode == MODE_LIVE
    except Exception:
        _is_live = False
    _skip_reconcile = not _is_live
    if not _skip_reconcile and (last_rec is None or (now - last_rec).total_seconds() > reconcile_interval):
        _recs[gm_symbol] = now
        try:
            pos = _sdk_call("positions_reconcile",
                            lambda: context.account().positions(symbol=gm_symbol, side=PositionSide_Long))
            if pos and len(pos) > 0:
                p = pos[0]
                gm_pos = {
                    "name": STOCK_NAMES.get(code, code),
                    "qty": int(p.volume),
                    "available": int(p.available),
                    "t_qty": int(p.volume),
                    "cost": float(p.vwap or 0),
                    "type": "stock",
                    "pre_close": float(p.vwap or 0),   # 原「回退到昨收」的源随旧引擎删除
                }
                mp = context.manual_position.get(gm_symbol)
                if mp and abs(int(mp.get("qty", 0)) - int(p.volume)) > 0:
                    _my_cost = mp.get("cost", gm_pos["cost"])
                    context.manual_position[gm_symbol] = gm_pos
                    context.manual_position[gm_symbol]["cost"] = _my_cost
                    _audit_write({"event": "reconcile_fix", "code": code, "time": str(now),
                                  "old_qty": mp.get("qty"), "new_qty": gm_pos["qty"]})
                # ①-1: manual_position cost=0时用gm vwap修正(市价单price=0兜底)
                if mp and float(mp.get("cost", 0) or 0) <= 0 and float(gm_pos.get("cost", 0) or 0) > 0:
                    mp["cost"] = gm_pos["cost"]
                    _audit_write({"event": "cost_fix", "code": code, "time": str(now),
                                  "cost": gm_pos["cost"]})
                # qty 一致时返回 manual_position（我们跟踪的成本），不返回 gm_pos
                # gm_pos 的 vwap 可能含前复权调整，与真实买入成本不一致
                if mp and int(mp.get("qty", 0) or 0) > 0:
                    return mp
            else:
                # F11: 终端已无持仓而台账仍有余量 → 向下对账归零
                # (2026-07-31 PANIC清仓000988后 心跳仍报300股：空仓查询返回空列表
                # 走不到向上对账分支，台账残影永远不自愈)
                mp = context.manual_position.get(gm_symbol)
                if mp and int(mp.get("qty", 0) or 0) > 0:
                    _old_q = int(mp.get("qty", 0))
                    mp["qty"] = 0
                    mp["available"] = 0
                    mp["t_qty"] = 0
                    _audit_write({"event": "reconcile_fix", "code": code, "time": str(now),
                                  "old_qty": _old_q, "new_qty": 0})
        except Exception:
            _swallow("exec.gm_main._get_holding")  # 原静默吞点：计数化（P1-6 三批），行为等价

    # 2. manual_position
    mp = context.manual_position.get(gm_symbol)
    if mp and int(mp.get("qty", 0) or 0) > 0:
        return mp

    # 3. executed_orders
    if gm_symbol in context.executed_orders:
        return context.executed_orders[gm_symbol]
    return default


def _account_positions_all(context) -> dict:
    """全账户持仓快照 {gm_symbol: {qty, cost}}（**不按 STOCKS 池过滤**）。

    2026-10-13 修复：心跳与 [OWN] 归属诊断原先只逐票轮询 STOCKS 池内标的，
    池外真实持仓（旧引擎 10-12 留下的 605198×1800 / 688003×1700）被读成
    「账户空仓」（positions={} / 账户持有 0 只），而 cash 是全账户口径所以一直准。
    本函数与现金同一口径（`account().positions()` 无 symbol 过滤）。
    仅用于监控/诊断展示（心跳、[OWN] 启动行），不参与任何交易决策；
    失败静默返回 {}（调用方按原池内口径继续）。
    """
    out = {}
    try:
        _is_live = context.mode == MODE_LIVE
    except Exception:
        _is_live = False
    if not _is_live:
        return out
    try:
        poss = _sdk_call("positions_all", lambda: context.account().positions())
        for p in (poss or []):
            try:
                vol = int(getattr(p, "volume", 0) or 0)
                sym = str(getattr(p, "symbol", "") or "")
                if vol <= 0 or not sym:
                    continue
                out[sym] = {"qty": vol, "cost": float(getattr(p, "vwap", 0) or 0)}
            except Exception:
                _swallow("exec.gm_main._account_positions_all")  # 原静默吞点：计数化（P1-6 三批），行为等价
                continue
    except Exception as _e:
        print(f"[hb] 全账户持仓查询失败（按池内口径继续）: {_e}")
    return out


# ── 审计 JSONL ──
# P0-2(2026-08-31): backtrace 实际落盘 gmcache/backtrace.jsonl；复盘清单期待 t_io/logs/auto_backtrace.jsonl。
# 双写镜像到清单路径（口径修复，历史不回改；当日已 281 条在 gmcache，明日 B-2 起清单路径可查）。

_AUDIT_LOG_PATH = os.path.join(PROJECT_DIR, "gmcache", "backtrace.jsonl")
# 2026-09-01: 修镜像路径——PROJECT_DIR=execution/auto，dirname×2 才是项目根；
# 此前 dirname×1 解析到 execution/ → 镜像误写到 execution/t_io/logs/（已清）。
_AUDIT_MIRROR_PATH = os.path.join(
    os.environ.get("SUPERTRADER_ROOT", os.path.dirname(os.path.dirname(PROJECT_DIR))),
    "t_io", "logs", "auto_backtrace.jsonl")
_audit_file = None
_audit_mirror_file = None
_AUDIT_RUN_ID = ""
_STRATEGY_EXIT_RUN_ID = ""


def _audit_write(rec: dict):
    """追加一条决策审计记录；本轮 run_id 由宿主统一补齐。"""
    rec['_run_id'] = _AUDIT_RUN_ID
    global _audit_file, _audit_mirror_file
    try:
        if _audit_file is None:
            os.makedirs(os.path.dirname(_AUDIT_LOG_PATH), exist_ok=True)
            _audit_file = open(_AUDIT_LOG_PATH, "a", encoding="utf-8")
        _audit_file.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        _audit_file.flush()
    except Exception:
        _swallow("exec.gm_main._audit_write")  # 原静默吞点：计数化（P1-6 三批），行为等价
    # P0-2 镜像写：复盘清单路径（失败静默，不阻断主链）
    try:
        if _audit_mirror_file is None:
            os.makedirs(os.path.dirname(_AUDIT_MIRROR_PATH), exist_ok=True)
            _audit_mirror_file = open(_AUDIT_MIRROR_PATH, "a", encoding="utf-8")
        _audit_mirror_file.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        _audit_mirror_file.flush()
    except Exception:
        _swallow("exec.gm_main._audit_write")  # 原静默吞点：计数化（P1-6 三批），行为等价


def _audit_close():
    global _audit_file, _audit_mirror_file
    if _audit_file:
        _audit_file.close()
        _audit_file = None
    if _audit_mirror_file:
        _audit_mirror_file.close()
        _audit_mirror_file = None


def _audit_strategy_start(context=None) -> None:
    """每次 init 写一条带 run_id 的启动事件；审计失败仍不阻断主链。"""
    _audit_write({"event": "strategy_start", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                  "pid": os.getpid(), "mode": getattr(context, "mode", None)})


def _audit_strategy_exit(exit_path, context=None) -> bool:
    """每个 run_id 只写一条 strategy_exit，并明确首个观察到的优雅退出路径。

    on_backtest_finished / run() 返回 / atexit 可能相继触发，去重避免同一运行重复计退出。
    硬 kill 与 os._exit 不执行 Python 回调，仍只能由 watcher 心跳发现，不能伪造本事件。
    """
    global _STRATEGY_EXIT_RUN_ID
    if not _AUDIT_RUN_ID or _STRATEGY_EXIT_RUN_ID == _AUDIT_RUN_ID:
        return False
    # 先认领再写：_audit_write 自身 fail-open，重入不会刷出多条无法证明已落盘的事件。
    _STRATEGY_EXIT_RUN_ID = _AUDIT_RUN_ID
    _audit_write({"event": "strategy_exit", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                  "pid": os.getpid(), "mode": getattr(context, "mode", None),
                  "exit_path": str(exit_path)})
    return True


def _recovered_position_record(p):
    """把一条 GM position 转为本地台账；查询/字段异常向上抛，绝不静默当空仓。"""
    vol = int(getattr(p, "volume", 0) or 0)
    sym = str(getattr(p, "symbol", "") or "")
    if vol < 0:
        raise ValueError(f"negative position volume: {sym} {vol}")
    if vol == 0:
        return sym, None
    if not sym:
        raise ValueError("position with positive volume has no symbol")
    code = _raw_code(sym)
    cost = float(getattr(p, "vwap", 0) or 0)
    available = int(getattr(p, "available", 0) or 0)
    name = str(getattr(p, "name", "") or STOCK_NAMES.get(code, code))
    return sym, {"name": name, "qty": vol, "available": available,
                 "t_qty": vol, "cost": cost, "type": "stock", "pre_close": cost}


def _store_recovered_position(context, sym, rec):
    context.executed_orders[sym] = dict(rec)
    context.manual_position[sym] = dict(rec)
    # 只有新的 GM 快照才能解除此前的未知基线；普通本地累计不得解除。
    unknown = getattr(context, "_position_baseline_unknown_symbols", None)
    if unknown is not None:
        unknown.discard(sym)
    _audit_write({"event": "reconcile_init", "code": _raw_code(sym),
                  "name": rec["name"], "qty": rec["qty"],
                  "available": rec["available"], "cost": rec["cost"],
                  "source": "gm_positions", "time": str(datetime.now())})
    print(f"[INIT] {_raw_code(sym)} {rec['name']} 持仓对账: "
          f"{rec['qty']}股 可用{rec['available']} 成本{rec['cost']:.2f}")


def _position_baseline_qty(context, symbol):
    """返回可信本地成交前数量；基线未知返回 None，禁止把缺失字典当 0。

    一旦某票成交暴露基线未知，该标记优先于任何旧本地台账，直到新 GM 快照
    重新定锚。全账户查询成功后，未出现的新票才是已知零仓；degraded 逐票
    回退只证明查询成功的池内 symbol。非 LIVE 的空台账是明确回测初始状态。
    """
    if symbol in (getattr(context, "_position_baseline_unknown_symbols", None) or set()):
        return None
    local = (getattr(context, "executed_orders", None) or {}).get(symbol)
    if isinstance(local, dict) and not local.get("baseline_unknown"):
        try:
            qty = int(local.get("qty", 0))
            if qty >= 0:
                return qty
        except (TypeError, ValueError, OverflowError):
            pass
    if getattr(context, "_position_baseline_complete", False):
        return 0
    if symbol in (getattr(context, "_position_baseline_symbols", None) or set()):
        return 0
    if getattr(context, "mode", None) != MODE_LIVE:
        return 0
    return None


def _reconcile_positions_at_init(context):
    """启动时以一次全账户 ``positions()`` 恢复真实持仓（含动态 OSC/池外票）。

    成功返回 ``[]`` 才是已知空仓；异常、``None`` 或字段非法均为基线未知。
    全量失败时保留旧逐票查询作为显式 degraded 回退，只把查询成功的池内
    symbol 标为已知，绝不伪称全量恢复成功。仅 MODE_LIVE 执行。
    """
    try:
        _is_live = context.mode == MODE_LIVE
    except Exception:
        _is_live = False
    if not _is_live:
        return
    context._position_baseline_complete = False
    context._position_baseline_symbols = set()
    context._position_baseline_status = "unknown"
    try:
        poss = _sdk_call("positions_recover_all", lambda: context.account().positions())
        if poss is None:
            raise RuntimeError("positions() returned None; empty baseline is unknown")
        recovered = {}
        for p in list(poss):
            sym, rec = _recovered_position_record(p)
            if rec is not None:
                recovered[sym] = rec
        for sym, rec in recovered.items():
            _store_recovered_position(context, sym, rec)
        context._position_baseline_complete = True
        context._position_baseline_status = "ok"
        # 全量成功（包括成功空列表）重新证明所有 symbol，清除旧的未知标记。
        context._position_baseline_unknown_symbols = set()
        _audit_write({"event": "reconcile_init_complete", "source": "gm_positions_all",
                      "positions": len(recovered), "time": str(datetime.now())})
        print(f"[INIT] 全账户持仓恢复成功: {len(recovered)} 只（含池外）")
        return
    except Exception as e:
        context._position_baseline_status = "degraded"
        print(f"[INIT] ⚠️ 全账户持仓查询失败，进入逐票 degraded 回退（池外基线未知）: {e}")
        _audit_write({"event": "reconcile_init_full_failed", "error": str(e),
                      "baseline": "unknown", "time": str(datetime.now())})

    known_symbols = set()
    errors = {}
    for code, sym in STOCKS.items():
        try:
            pos = _sdk_call("positions_recover",
                            lambda sym=sym: context.account().positions(
                                symbol=sym, side=PositionSide_Long))
            if pos is None:
                raise RuntimeError("positions(symbol) returned None")
            pos = list(pos)
            known_symbols.add(sym)  # 成功返回空列表 = 该票已知零仓
            if not pos:
                continue
            _sym, rec = _recovered_position_record(pos[0])
            if rec is not None:
                _store_recovered_position(context, sym, rec)
        except Exception as e:
            errors[sym] = str(e)
            print(f"[INIT] {code} 持仓对账失败（该票基线未知）: {e}")
    context._position_baseline_symbols = known_symbols
    unknown = getattr(context, "_position_baseline_unknown_symbols", None)
    if unknown is not None:
        unknown.difference_update(known_symbols)
    _audit_write({"event": "reconcile_init_degraded", "known_symbols": len(known_symbols),
                  "failed_symbols": sorted(errors), "out_of_pool_baseline": "unknown",
                  "time": str(datetime.now())})


def _append_index_forming(idx_df, gm_symbol="SHSE.000001"):
    """指数日线补当日 forming bar（2026-08-31，对齐手动链 facade 的 _maybe_append_index_forming）：
    gm history_n 盘中不含当日指数 bar → build_decision/regime 用昨日收盘误判市场方向。
    用 gm.current(gm_symbol) 实时行情补当日 OHLC；失败/盘前(未开盘)/已含当日/周末不补。
    仅 MODE_LIVE 调用（回测不得用实时数据污染历史）。A-7: gm_symbol 参数化（分板 4 指数各自补）。"""
    import datetime as _dt
    _now = _dt.datetime.now()
    today = _now.strftime("%Y-%m-%d")
    if _now.weekday() >= 5 or not ("09:15" <= _now.strftime("%H:%M") <= "16:00"):
        return idx_df
    if idx_df is None or idx_df.empty or str(idx_df["date"].iloc[-1]) >= today:
        return idx_df
    try:
        rows = _sdk_call("current", current, gm_symbol)
    except Exception:
        _swallow("exec.gm_main._append_index_forming")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return idx_df
    if not rows:
        return idx_df
    r = rows[0] if isinstance(rows, list) else rows
    px = float(r.get("price") or 0)
    if px <= 0:
        return idx_df
    fb = pd.DataFrame([{
        "date": today,
        "open": float(r.get("open") or px),
        "high": float(r.get("high") or px),
        "low": float(r.get("low") or px),
        "close": px,
        "volume": float(r.get("cum_volume") or 0) / 100.0,  # 股 → 手
    }])
    return pd.concat([idx_df, fb], ignore_index=True)


# ═══════════════════════════════════════════
# A-7 分板指数（2026-09-07）：个股按所属板（沪主板/深主板/创业板/科创）参考对应指数，
# 不再恒用上证。resolve_index 规则单一来源 = superTrader core/board_index（A-1 公共函数，
# 与 manual 侧 timing_gate/index_resonance 同源，禁止在本仓复制第二份前缀规则）。
# ═══════════════════════════════════════════
_BOARD_INDEX_MOD = None


def _board_index_module():
    """加载 superTrader core/board_index（与 build_decision_auto._load_build_decision 同款：
    常规 import 优先，.gszq 部署无 superTrader 根时回退 SUPERTRADER_ROOT importlib）。"""
    global _BOARD_INDEX_MOD
    if _BOARD_INDEX_MOD is not None:
        return _BOARD_INDEX_MOD
    import importlib.util as _ilu
    try:
        from core import board_index as _m
    except ImportError:
        _root = os.environ.get("SUPERTRADER_ROOT") or os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        _path = os.path.join(_root, "core", "board_index.py")
        if not os.path.exists(_path):
            raise RuntimeError(f"分板规则缺失（A-7 依赖）: {_path}")
        _spec = _ilu.spec_from_file_location("core.board_index", _path)
        _m = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_m)
    _BOARD_INDEX_MOD = _m
    return _m


def _code_board_index(code):
    """个股代码 → (index_code, index_gm)。失败回落市场级 (sh000001, SHSE.000001)。"""
    try:
        m = _board_index_module()
        ic, _name = m.resolve_index(code)
        return ic, m.index_gm_symbol(ic)
    except Exception:
        _swallow("exec.gm_main._code_board_index")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return "sh000001", "SHSE.000001"


def _index_daily_df(gm_symbol):
    """拉 gm 指数日线 900 根 → df(date,open,high,low,close,volume)；失败/不足返回 None。"""
    idx_data = _sdk_call("history_n_index900", _partial(
        history_n, symbol=gm_symbol, frequency="1d", count=900,
        fields="eob,open,high,low,close,volume", fill_missing="Previous"))
    if idx_data is None or len(idx_data) <= 10:
        return None
    rows = []
    for bar in idx_data:
        rows.append({
            "date": str(bar["eob"])[:10],
            "open": float(bar["open"]),
            "high": float(bar["high"]),
            "low": float(bar["low"]),
            "close": float(bar["close"]),
            "volume": float(bar["volume"]) if bar["volume"] is not None else 0,
        })
    return pd.DataFrame(rows).sort_values("date").reset_index(drop=True)


def _needed_index_gm_symbols():
    """本池所需板块指数 GM 符号集合（distinct resolve(STOCKS) ∪ 上证市场级恒有）。"""
    out = {"SHSE.000001"}  # 市场级上证恒拉（大盘 regime/兼容字段依赖）
    for _c in STOCKS:
        try:
            _ic, _gm = _code_board_index(_c)
            out.add(_gm)
        except Exception:
            _swallow("exec.gm_main._needed_index_gm_symbols")  # 原静默吞点：计数化（P1-6 三批），行为等价
    return sorted(out)


def init(context):
    global _AUDIT_RUN_ID, _STRATEGY_EXIT_RUN_ID
    _AUDIT_RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S")
    _STRATEGY_EXIT_RUN_ID = ""
    # 版本探针：用于确认掘金策略加载的是哪一版 gm_main.py（2026-10-26 = P0-3 预筛前移 init 版）
    print(f"[INIT] gm_main.py 2026-10-26 ws-only+P0-3 loaded")
    # 运维自举（0806 红日整改）：控制台日志落盘 + watcher 自动拉起
    ops_guard.bootstrap_logging(PROJECT_DIR)
    ops_guard.ensure_watcher(PROJECT_DIR)
    # 控制台着色（2026-10-15）：只有 bootstrap 确认控制台吃 ANSI 才开——否则控制台会把
    # 转义序列当普通字符打出来，比不上色更糟。策略侧只**产生**色码；写日志文件那份由
    # ops_guard._TeeStream 剥离，故 strategy_*.log 仍是纯文本。
    try:
        osc.style.enable(ops_guard.ansi_enabled())
    except Exception:
        _swallow("exec.gm_main.init")  # 原静默吞点：计数化（P1-6 三批），行为等价
    # P3-2 池分管校验：manual 池与 auto 池交集冲突 → 拒绝启动（fail-closed）
    _wl = os.path.join(os.environ.get("SUPERTRADER_ROOT", r"E:\superTrader"),
                       "t_io", "state", "watchlist_buy.json")
    _pool_conflicts = _auto_pool.validate_pool_split(_wl)
    if _pool_conflicts:
        raise RuntimeError(
            f"P3-2 池分管冲突：{_pool_conflicts} 同属 manual 池与 auto 池，拒绝启动。"
            f"请修正 superTrader watchlist_buy.json 的 pool 字段或 config/auto_pool.py。")
    # D8/F10: 仅回测模式清空审计文件（模拟盘重启不丢当日段）
    _maybe_clear_audit_log(context)
    # 必须放在回测清档之后，否则 strategy_start 会被同一轮 init 自己删除。
    _audit_strategy_start(context)
    # 数据源自检（2026-10-12）：盘前预筛靠 `core.market_data.facade`，路径不对会**静默**
    # fail-closed（当日永不下单）⇒ 启动时就探一次并显式告警（08:55 看见，而不是 09:31 才猜）。
    try:
        from core.market_data import facade as _facade_probe      # noqa: F401
        print(f"[init] 数据源就绪: {_facade_probe.__file__}")
    except Exception as _fe:
        print(f"⚠️⚠️ [init] core.market_data.facade 不可导入（盘前预筛将 fail-closed、当日不下单）: "
              f"{type(_fe).__name__}: {_fe}｜sys.path={sys.path[:3]}")

    # ── P0-3 实时性修复（2026-10-26）：盘前预筛从 09:31 事件钩子前移到 init ──
    # 原 09:31 钩子在 SDK 事件派发线程上串行跑全市场 ~5000 只 × 25 批日线
    # （实测 169s~472s，最差 1344.5s），阻塞期间 fill 回调排队、心跳停写
    # （10-15/17/18/22 的 09:43 心跳中断红告警根因）。预筛只用 D-1 及之前日线、
    # 与盘中行情无关 ⇒ 前移到 init（事件循环开始前）完全等价。
    # fail-open：osc.prescreen_init 内部全兜底，失败绝不阻止策略启动；
    # 09:31 钩子保留兜底（init 失败 / 盘中重启且当日无新鲜缓存时补跑一次）。
    try:
        if context.mode == MODE_LIVE:
            osc.prescreen_init(OSC_RT)
    except Exception as _pse:
        print(f"[init] ⚠️ P0-3 init 预筛异常（不阻止启动，09:31 钩子兜底）: {_pse}")
    # 卖侧影子日检：启动补算与自然 bar 严格分来源；统一 wrapper 负责读回核验、
    # 标准缺失告警和审计。init_backfill 不得置 natural_bar 完成态，也不调 gateway/下单。
    if context.mode == MODE_LIVE:
        _shadow_today = datetime.now().strftime("%Y-%m-%d")
        if _shadow_today >= "2026-12-07":       # 预注册窗口前不产生任何留痕
            try:
                _sr = osc.hooks.run_exit_shadow_refresh(
                    OSC_RT, _shadow_today, trigger="init_backfill", now=datetime.now())
                print(f"[init] OSC 卖侧影子补算：{_sr.get('dates', 0)} 个日期 / "
                      f"{_sr.get('positions', 0)} 笔持仓 / "
                      f"target={(_sr.get('target') or {}).get('status')}（只读）")
            except Exception as _sre:
                print(f"[init] OSC 卖侧影子日检跳过（不影响启动）: {_sre}")
    context.executed_orders = {}
    context.last_index_regime = "range"
    context.last_index_score = 0.0
    context.last_index_regime_ctx = {}  # 市场级本轮输入/降级审计，供买闸留痕
    context.board_regime = {}      # A-7: {GM指数sym: regime} 分板 regime（上证=市场级恒有，键 GM 全称）
    context.board_regime_ctx = {}  # 同轮 {GM指数sym: detect ctx}；原 board_regime 结构不变
    context._board_gm_symbols = _needed_index_gm_symbols()  # A-7: 本池所需板块指数（预取/每日刷新共用）
    context.manual_position = {}
    context.cur_date = None
    context.rejected_order_count = 0

    # F1: 启动全量持仓对账（账户 → executed_orders/manual_position；心跳与收盘回写的数据源）
    _reconcile_positions_at_init(context)

    # 归属锁（一票一策略）：override 允许人工豁免 ⇒ 每次启动重读（改文件+重启即生效）；
    # 并把当前归属打印出来，让"谁持有哪只票"在启动日志里可见（多策略下这行会变长）。
    try:
        OWNERSHIP.reload_overrides()
        if OWNERSHIP.load_error:
            print(f"[OWN] ⚠️ override 读取失败: {OWNERSHIP.load_error}")
        _snap = OWNERSHIP.snapshot()
        _held = {}
        for _c, _s in STOCKS.items():
            try:
                _h = _get_holding(context, _c, _s)
                if int(_h.get("qty", 0) or 0) > 0:
                    _held[_c] = int(_h.get("qty", 0))
            except Exception:
                _swallow("exec.gm_main.init")  # 原静默吞点：计数化（P1-6 三批），行为等价
                continue
        # 2026-10-13 修复：补池外全账户真实持仓——否则旧引擎遗留单被报成
        # 「账户持有 0 只」，unclaimed（LEGACY 锁定）告警也不会触发。
        for _as, _ap in _account_positions_all(context).items():
            _ac = _raw_code(_as)
            if _ac and _ac not in _held and int(_ap.get("qty", 0) or 0) > 0:
                _held[_ac] = int(_ap["qty"])
        print(f"[OWN] 归属表(账本认领)={_snap or '{}'}｜账户持有 {len(_held)} 只")
        _unclaimed = sorted(set(_held) - set(_snap))
        if _unclaimed:
            print(f"[OWN] ⚠️ 账户持有但无策略认领（对全部策略锁定）: "
                  f"{[(c, _held[c]) for c in _unclaimed]}")
    except Exception as _e:
        print(f"[OWN] ⚠️ 归属初始化失败（锁仍生效，按无 override 运行）: {_e}")

    # S-1(2026-08-31): 启动自检 GM 交易会话登录态 + cash>0——未通过即写风险事件（watcher 推飞书加急）。
    # 对应今日账号未登录 2.5h、6 笔拒单事故；cash 读取失败/为 0 视为会话失效。
    if context.mode == MODE_LIVE:
        _cashv = 0.0
        try:
            _acct = _sdk_call("account", context.account)
            _c = getattr(_acct, "cash", None)
            if _c is not None:
                _c = _c() if callable(_c) else _c
                if isinstance(_c, dict):
                    _cashv = float(_c.get("available") or _c.get("available_cash")
                                   or _c.get("cash") or _c.get("total") or 0)
                else:
                    _cashv = float(_c or 0)
        except Exception:
            _cashv = 0.0
        if _cashv <= 0:
            print(f"⚠️⚠️ [S-1] GM 交易会话异常: cash={_cashv}（未登录或会话失效——曾 2.5h 拒单事故）")
            try:
                write_risk(str(datetime.now()), "session_down",
                           f"启动自检: cash={_cashv}，交易会话可能未登录", code="")
            except Exception:
                _swallow("exec.gm_main.init")  # 原静默吞点：计数化（P1-6 三批），行为等价

    context._pending_recon = {}    # Fix B: 下单成功待对账 {sym: {...}}
    context._fills_done = set()    # Fix B: fill 防重 key 集合（回调/轮询共用）

    # 预取板块指数日线（A-7 分板：本池标的所属板指数逐指数预取 + 上证市场级恒有）。
    # 2026-08-28 复审修复（隐性遮蔽显式化）：本模块必须解析到 _gm/analysis 副本
    # （其 GM_INDEX_CACHE/GM_DATA_READY 是本策略的指数数据契约；superTrader 侧同名模块
    # 是另一套带 IO 的实现）。_GM_DIR 在 sys.path 最前，正常即命中 _gm 副本；
    # 若未来 sys.path 被外部改动（如 .gszq 壳误注入仓库根）而遮蔽到 superTrader 侧，立即 fail-loud。
    import analysis.index_regime as ir
    if "_gm" not in ir.__file__:
        raise RuntimeError(f"analysis.index_regime 解析错误（应命中 _gm 副本）: {ir.__file__}")
    for _gm_idx in context._board_gm_symbols:
        try:
            df_idx = _index_daily_df(_gm_idx)
            if df_idx is None or getattr(df_idx, "empty", False):
                raise ValueError("index_prefetch_empty")
            # 2026-08-31: 实盘补当日 forming bar（gm history_n 盘中不含当日指数 → 否则 regime 用昨日收盘）
            if context.mode == MODE_LIVE:
                df_idx = _append_index_forming(df_idx, _gm_idx)
            if df_idx is None or getattr(df_idx, "empty", False):
                raise ValueError("index_prefetch_empty")
            ir.GM_INDEX_CACHE[_gm_idx] = df_idx
            print(f"[init] 指数日线已缓存 {_gm_idx}: {len(df_idx)} 行, "
                  f"{df_idx['date'].iloc[0]} ~ {df_idx['date'].iloc[-1]}")
        except Exception as e:
            # W45 P1：同进程二次 init 不得由上一轮旧缓存重建 readiness。
            ir.GM_INDEX_CACHE.pop(_gm_idx, None)
            print(f"[init] 指数日线预取失败/为空 {_gm_idx}: {e}")
    # 每次 init 都按本轮缓存重算；上证预取失败/为空后不得保留旧 True。
    ir.GM_DATA_READY = bool(ir.GM_INDEX_CACHE.get("SHSE.000001") is not None
                            and not ir.GM_INDEX_CACHE["SHSE.000001"].empty)

    # 订阅 60s bar：on_bar 的节拍来源（时间窗钩子/心跳/指数态势全走它）。
    # 2026-10-12：原「再额外 subscribe 一遍市场代理池」随 OGR 删除一并移除（代理池只为 mkt_gap 存在）。
    # subscribe 的 count=240 历史上供「盘前 60s 预取进 bar_cache」——该预取与 bar_cache 一并删除
    # 后，count 仅剩「首帧回补 240 根」语义（无消费方），保留数值不动以免改变首帧到达形态。
    symbols = list(STOCKS.values())
    subscribe(symbols=symbols, frequency="60s", count=240,
              fields="symbol,eob,open,high,low,close,volume,amount")
    # 确保事件桥目录存在
    from gm_bridge.writer import BRIDGE_DIR
    os.makedirs(BRIDGE_DIR, exist_ok=True)
    print(f"[init] 事件桥: {BRIDGE_DIR}")
    print(f"[init] 策略初始化完成: {len(symbols)} 只标的")
    # 控制台运行总览（2026-12-21）：把今日调度/开关/参数/持仓/候选/下一动作一次性说清。
    try:
        context._osc_console_ctx = {
            "watcher_alive": bool(ops_guard.watcher_alive()),
            "log_file": os.path.join(
                PROJECT_DIR, "logs", "strategy_%s.log" % datetime.now().strftime("%Y%m%d")),
        }
        for _cl in osc.hooks.console_startup_lines(
                OSC_RT, datetime.now(), datetime.now().date(),
                context=context, symbols_n=len(symbols)):
            _safe_log(_cl)
    except Exception:
        _swallow("exec.gm_main.init.console_summary")


def _code_to_gm(code: str) -> str:
    """6 位码 → gm symbol（6/5/9 开头沪市，其余深市）。"""
    return ("SHSE." if code[:1] in "569" else "SZSE.") + code


_REJ_STATUS = (4, 5, 6, 8, 12)   # 回调处理集合：4/8 拒单、5 撤单、12 过期；6 待撤在途，单独早退


# ══════════════════════════════════════════════════════════════════════
# 策略框架接线（2026-10-12）：掘金原语 → GmServices → 网关/策略
#
# 仓规：**只有本文件能 import gm.api**。framework/ 内的网关与归属锁一律经 GmServices 注入，
# 因此它们可离线单测、可换纸面网关干跑。
# ══════════════════════════════════════════════════════════════════════


class _GmPrimitives(object):
    """掘金原语的命名空间（注入给框架用，避免框架直接 import gm.api）。"""

    order_volume = staticmethod(order_volume)
    get_orders = staticmethod(get_orders)
    current = staticmethod(current)
    history = staticmethod(history)          # 列表式批量（1800s/60s 多票一次拉）——钩子取数用
    history_n = staticmethod(history_n)
    OrderSide_Buy = OrderSide_Buy
    OrderSide_Sell = OrderSide_Sell
    OrderType_Market = OrderType_Market
    OrderType_Limit = OrderType_Limit
    PositionEffect_Open = PositionEffect_Open
    PositionEffect_Close = PositionEffect_Close
    ADJUST_PREV = ADJUST_PREV

    # ── 撤单（2026-10-14，买不进替补机制要用）──────────────────────────
    # ⚠️ **必须 getattr 防御式绑定，不能写裸名字**：
    #   ① 本机 `gm` 是**空命名空间桩**（`site-packages/gm` 无成员）⇒ 撤单原语的确切名字
    #      **本机无法验证**；`from gm.api import *` 的通配导入在这里拿不到该名字。
    #   ② 开发/回测机上直接写 `order_cancel = staticmethod(order_cancel)` 会在**类定义时**
    #      抛 NameError ⇒ 连 `import gm_main` 都失败 ⇒ 整个引擎起不来（fail-loud 但代价太大）。
    #    缺席 ⇒ 置 None，`GmGateway.cancel_order` 据此降级成 `cancel_unavailable`
    #    （补单静默不生效、**不会**误下单），只在上线后看日志确认一次。
    order_cancel = staticmethod(_gm_primitive_or_none("order_cancel"))


class _OscBookOwner(object):
    """超跌跳空确认的**归属证据**：它的持仓账本（`positions.json`）就是"谁持有"的真源。

    策略增加时，每个策略挂一个这样的适配器进 `OWNERSHIP.strategies` 即可；
    归属判据本身不需要新状态文件（见 framework/ownership.py docstring）。
    """

    id = "osc"

    def _open(self) -> dict:
        # 归属证据 = 策略账本（`osc.executor.load_book`）。2026-10-12 搬进策略包时，
        # executor 的「导入时 sys.path.insert(0, ROOT)」副作用已消除（改绝对路径加载 cost_model）
        # ⇒ 本适配器对宿主零副作用，不再需要 save/restore sys.path。
        try:
            return dict((osc.executor.load_book(_OSC_BOOK_DIR).get("open") or {}))
        except Exception as _e:
            print(f"[OWN] ⚠️ 读超跌跳空确认账本失败（按无持仓——只影响归属判定，不阻断）: {_e}")
            return {}

    def owns(self, code: str) -> bool:
        return str(code) in self._open()

    def owned_codes(self):
        return sorted(self._open())


OWNERSHIP = Ownership(
    strategies=[_OscBookOwner()],
    override_path=_ownership_path_fn(os.environ.get("SUPERTRADER_ROOT", r"E:\superTrader")),
)

def _safe_log(*a, **kw):
    """**GBK 安全的 print** —— 日志永远不许中断交易。

    ⚠️ 2026-10-14 真事故：`rt.log` 直接就是 `print`，而掘金终端控制台是 **GBK** ⇒ 策略里
    任何一个 GBK 编不出的字符（实测 `−`(U+2212) / `⚠` / `⇒` / `⛔`）都会让 `print` **抛异常**。
    而 `rt.log` 是在钩子体内被调用的 ⇒ **一行日志能把整个钩子打断**：
    实测预筛那条日志行抛了 ⇒ `_STATE["candidates"]` 没被赋值 ⇒ **当日买侧完全不下单**。
    ⇒ 兜底：编不出就按 replace 降级（打 `?`），仍然失败就整条吞掉。**绝不外泄异常。**
    """
    msg = " ".join(str(x) for x in a)
    try:
        print(msg, **kw)
        return
    except UnicodeEncodeError:
        _swallow("exec.gm_main._safe_log")  # 原静默吞点：计数化（P1-6 三批），行为等价
    except Exception:
        _swallow("exec.gm_main._safe_log")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return
    try:
        enc = getattr(sys.stdout, "encoding", None) or "gbk"
        print(msg.encode(enc, "replace").decode(enc, "replace"), **kw)
    except Exception:
        _swallow("exec.gm_main._safe_log")  # 原静默吞点：计数化（P1-6 三批），行为等价


SERVICES = GmServices(
    gm=_GmPrimitives(),
    sdk_call=_sdk_call,
    write_order=write_order,
    write_order_ack=write_order_ack,
    mark_pending_recon=_mark_pending_recon,
    code_to_gm=_code_to_gm,
    raw_code=_raw_code,
    param=lambda k, d=None: PARAMS.get(k, d),
    clock=lambda ctx: (ctx.now if hasattr(ctx, "now") else datetime.now()),
    reject_statuses=_REJ_STATUS,
    ownership=OWNERSHIP,
    risk=write_risk,
    audit=_audit_write,
    kill_switch=check_kill_switch,
)

# 策略运行时句柄（账本目录 + 时钟 + 日志 + 网关工厂）—— 策略包的唯一入口
OSC_RT = osc.Runtime(
    services=SERVICES,
    book_dir=_OSC_BOOK_DIR,
    is_live=lambda ctx: getattr(ctx, "mode", None) == MODE_LIVE,
    log=_safe_log,
)


def _ir_expected_effective_date(target, mode):
    """本轮允许的有效输入日；周末顺延，节假日不确定时由买闸保守拒绝。"""
    target = str(target)[:10]
    if mode in ("eod", "tail"):
        return target
    if mode not in ("morning", "live"):
        return None
    ts = pd.Timestamp(target) - pd.Timedelta(days=1)
    while ts.weekday() >= 5:
        ts -= pd.Timedelta(days=1)
    return ts.strftime("%Y-%m-%d")


def _ir_degraded_context(target, mode, symbol, reason, error=None):
    """刷新/detect 失败的完整本轮审计；不带旧缓存版本或有效日期。"""
    ctx = {"requested_date": str(target)[:10], "input_last_date": None,
           "effective_date": None,
           "expected_effective_date": _ir_expected_effective_date(target, mode),
           "forming_bar_removed": False, "input_version": None,
           "input_rows": 0, "effective_rows": 0, "data_source": None,
           "mode": mode, "index_symbol": symbol, "date": str(target)[:10],
           "regime": None, "score": 0.0, "degraded": [str(reason)],
           "gate_advice": "normal_t"}
    if error:
        ctx["error"] = str(error)[:200]
    return ctx


def _ir_validate_regime_context(ctx, target, mode, symbol):
    """标记错轮/旧输入/forming 未剔除；标记后由买侧 fail-closed，卖侧不消费。"""
    out = dict(ctx or {})
    out["requested_date"] = str(out.get("requested_date") or str(target)[:10])
    out["mode"] = str(out.get("mode") or mode)
    out["index_symbol"] = str(out.get("index_symbol") or symbol)
    expected = _ir_expected_effective_date(target, mode)
    out["expected_effective_date"] = expected
    degraded_raw = out.get("degraded") or []
    degraded = [degraded_raw] if isinstance(degraded_raw, str) else list(degraded_raw)
    effective = str(out.get("effective_date") or "")
    input_last = str(out.get("input_last_date") or "")
    if str(out.get("requested_date")) != str(target)[:10] or out.get("index_symbol") != symbol:
        degraded.append("wrong_round_context")
    if not expected or effective != expected:
        degraded.append("stale_input")
    if mode in ("morning", "live"):
        if input_last not in (str(target)[:10], expected):
            degraded.append("stale_input")
        if input_last == str(target)[:10] and not bool(out.get("forming_bar_removed")):
            degraded.append("forming_bar_not_removed")
    elif mode in ("eod", "tail") and input_last != str(target)[:10]:
        degraded.append("stale_input")
    if not str(out.get("input_version") or "").startswith("sha256:"):
        degraded.append("input_version_missing")
    out["degraded"] = list(dict.fromkeys(str(x) for x in degraded if x))
    return out


def _ir_audit_input_degraded(now, symbol, ctx):
    """刷新失败/旧输入必须留审计与风险事件；只记录，不阻断卖侧主循环。"""
    degraded = (ctx or {}).get("degraded") or []
    if not degraded:
        return
    rec = {"event": "regime_input_degraded", "time": str(now),
           "requested_date": (ctx or {}).get("requested_date"),
           "index_symbol": symbol, "mode": (ctx or {}).get("mode"),
           "input_last_date": (ctx or {}).get("input_last_date"),
           "effective_date": (ctx or {}).get("effective_date"),
           "expected_effective_date": (ctx or {}).get("expected_effective_date"),
           "input_version": (ctx or {}).get("input_version"),
           "degraded": list(degraded), "error": (ctx or {}).get("error")}
    try:
        _audit_write(rec)
    except Exception:
        _swallow("exec.gm_main._ir_audit_input_degraded")  # 原静默吞点：计数化（P1-6 三批），行为等价
    try:
        write_risk(str(now), "regime_degraded",
                   f"{symbol} degraded={list(degraded)} effective={rec['effective_date']}", code="")
    except Exception:
        _swallow("exec.gm_main._ir_audit_input_degraded")  # 原静默吞点：计数化（P1-6 三批），行为等价


_CONSOLE_SESSION_MARKS = set()


def _console_mark_once(context, today, name, line):
    """午休/收盘/恢复阶段提示当日只打印一次；只展示，不影响交易。"""
    key = (str(today), str(name))
    if key in _CONSOLE_SESSION_MARKS:
        return False
    _CONSOLE_SESSION_MARKS.add(key)
    if line:
        try:
            _safe_log(line)
        except Exception:
            _swallow("exec.gm_main._console_mark_once")
    return True


def on_bar(context, bars):
    now = context.now if hasattr(context, "now") else datetime.now()
    import utils.helpers as uh
    uh.SIM_NOW = now

    t = now.time()
    today = now.date()

    # ── D1: 按日重置 ──
    if context.cur_date is None or context.cur_date != today:
        _first_reset = context.cur_date is None
        context.cur_date = today
        # init 已完成预筛时，首根 bar 不得清掉候选；真实跨日仍完整重置。
        if _first_reset:
            osc.reset_day(today, preserve_prescreen=True)
        else:
            osc.reset_day(today)
        _audit_write({"event": "date_reset", "date": str(today)})

    # 双向看门狗：watcher 心跳缺失/过期自动重生（0806 红日整改）
    ops_guard.ensure_watcher(PROJECT_DIR)

    if t < dtime(9, 30):
        return
    if dtime(11, 30) < t < dtime(13, 0):
        _console_mark_once(context, today, "lunch",
                           osc.hooks.console_session_line(OSC_RT, now, today, "lunch"))
        return
    if t > dtime(15, 0):
        _console_mark_once(context, today, "close",
                           osc.hooks.console_session_line(OSC_RT, now, today, "close"))
        return
    if (dtime(13, 0) <= t <= dtime(15, 0)
            and (str(today), "lunch") in _CONSOLE_SESSION_MARKS):
        _console_mark_once(context, today, "resume",
                           osc.hooks.console_session_line(OSC_RT, now, today, "resume"))

    # ── D4: 大盘态势 + 分板态势（每交易日一次；必须先于 OSC 钩子） ──
    # 迟到启动首根 bar 直接落在 10:00 时，也要先刷新 regime，再让买侧消费，避免沿用 init 的 range。
    if today != getattr(context, "_last_ir_date", None):
        context._last_ir_date = today
        _target = now.strftime("%Y-%m-%d")
        # 先清掉上一轮可放行状态；任何后续异常都只能留下本轮 degraded 上下文。
        context.last_index_regime = "range"
        context.last_index_score = 0.0
        context.last_index_regime_ctx = _ir_degraded_context(
            _target, "morning", "SHSE.000001", "regime_refresh_pending")
        context.board_regime = {}
        context.board_regime_ctx = {}
        try:
            import analysis.index_regime as ir
            try:
                _ir_mode = ("eod" if now.time() >= dtime(15, 5) else "morning") \
                    if context.mode == MODE_LIVE else "eod"
            except Exception:
                _ir_mode = "eod"
            if not ir.GM_DATA_READY:
                ir_ctx = _ir_degraded_context(
                    _target, _ir_mode, "SHSE.000001", "gm_data_not_ready")
                context.last_index_regime_ctx = ir_ctx
                context.board_regime_ctx = {"SHSE.000001": ir_ctx}
                _ir_audit_input_degraded(now, "SHSE.000001", ir_ctx)
            else:
                # 每个交易日重新拉指数日线。失败/空返回立即移除对应旧缓存，绝不让 detect 无标记复用。
                _symbols = list(getattr(context, "_board_gm_symbols", []) or [])
                if "SHSE.000001" not in _symbols:
                    _symbols.insert(0, "SHSE.000001")
                _refresh_errors = {}
                for _gm_idx in _symbols:
                    try:
                        df_idx = _index_daily_df(_gm_idx)
                        if df_idx is None or getattr(df_idx, "empty", False):
                            raise ValueError("index_refresh_empty")
                        if context.mode == MODE_LIVE:
                            df_idx = _append_index_forming(df_idx, _gm_idx)
                        if df_idx is None or getattr(df_idx, "empty", False):
                            raise ValueError("index_refresh_empty")
                        ir.GM_INDEX_CACHE[_gm_idx] = df_idx
                    except Exception as _e2:
                        ir.GM_INDEX_CACHE.pop(_gm_idx, None)
                        _reason = ("index_refresh_empty" if str(_e2) == "index_refresh_empty"
                                   else "index_refresh_failed")
                        _refresh_errors[_gm_idx] = _ir_degraded_context(
                            _target, _ir_mode, _gm_idx, _reason, _e2)
                        print(f"[ir] 指数日线刷新失败 {_gm_idx}: {_e2}")

                # 市场级（上证腿）与分板都保存同轮、同指数、带输入版本的上下文。
                if "SHSE.000001" in _refresh_errors:
                    ir_ctx = _refresh_errors["SHSE.000001"]
                    ir_score = 0.0
                else:
                    try:
                        ir_regime, ir_score, ir_ctx = ir.detect_index_regime(
                            as_of=_target, force=True, mode=_ir_mode,
                            index_symbol="SHSE.000001")
                        ir_ctx = _ir_validate_regime_context(
                            ir_ctx, _target, _ir_mode, "SHSE.000001")
                    except Exception as _e3:
                        ir_ctx = _ir_degraded_context(
                            _target, _ir_mode, "SHSE.000001", "detect_exception", _e3)
                        ir_score = 0.0
                context.last_index_regime = str(ir_ctx.get("regime") or "range")
                context.last_index_score = float(ir_score or 0.0)
                context.last_index_regime_ctx = ir_ctx
                _br, _br_ctx = {}, {"SHSE.000001": ir_ctx}
                if not ir_ctx.get("degraded") and ir_ctx.get("regime") in ("range", "uni_up", "uni_down"):
                    _br["SHSE.000001"] = context.last_index_regime
                _ir_audit_input_degraded(now, "SHSE.000001", ir_ctx)

                for _gm_idx in _symbols:
                    if _gm_idx == "SHSE.000001":
                        continue
                    if _gm_idx in _refresh_errors:
                        _c = _refresh_errors[_gm_idx]
                    else:
                        try:
                            _r, _s, _c = ir.detect_index_regime(
                                as_of=_target, force=True, mode=_ir_mode,
                                index_symbol=_gm_idx)
                            _c = _ir_validate_regime_context(_c, _target, _ir_mode, _gm_idx)
                        except Exception as _e3:
                            print(f"[ir] {_gm_idx} 分板态势判定失败: {_e3}")
                            _c = _ir_degraded_context(
                                _target, _ir_mode, _gm_idx, "detect_exception", _e3)
                    _br_ctx[_gm_idx] = _c
                    if not _c.get("degraded") and _c.get("regime") in ("range", "uni_up", "uni_down"):
                        _br[_gm_idx] = str(_c.get("regime"))
                    _ir_audit_input_degraded(now, _gm_idx, _c)
                context.board_regime = _br
                context.board_regime_ctx = _br_ctx
                degraded = ir_ctx.get("degraded", [])
                if degraded:
                    print(f"[ir] {str(today)} regime={context.last_index_regime} score={context.last_index_score:.1f} degraded={degraded}")
                else:
                    print(f"[ir] {str(today)} regime={context.last_index_regime} score={context.last_index_score:.1f}")
                _SHORT_IDX = {"SHSE.000001": "上证", "SHSE.000300": "沪深300",
                              "SHSE.000688": "科创50", "SHSE.000905": "中证500",
                              "SHSE.000852": "中证1000", "SZSE.399001": "深成",
                              "SZSE.399006": "创业板", "SZSE.399005": "中小板"}
                print(f"[ir] {str(today)} 分板: " + "  ".join(
                    f"{_SHORT_IDX.get(_k, str(_k).split('.')[-1])}={_v}"
                    for _k, _v in (context.board_regime or {}).items()))
        except Exception as e:
            print(f"[ir] 大盘态势判定失败: {e}")
            ir_ctx = _ir_degraded_context(
                _target, "morning", "SHSE.000001", "regime_refresh_exception", e)
            context.last_index_regime_ctx = ir_ctx
            context.board_regime = {}
            context.board_regime_ctx = {"SHSE.000001": ir_ctx}
            _ir_audit_input_degraded(now, "SHSE.000001", ir_ctx)

    # ── 唯一策略：超跌跳空确认的四时点钩子（09:31 预筛 / 10:00 早盘卖 → 10:00 买 / 14:50 卖）──
    # 时间窗 · 每日一次 · MODE_LIVE 闸 · 逐钩子异常隔离**都在策略包内**（hooks.on_bar），
    # 宿主不再持有任何策略状态。详见 execution/auto/oversold_gap_confirm/。
    try:
        # 控制台状态行只读快照：现金/账户持仓来自 5 分钟缓存，watcher 存活一次 stat。
        context._osc_console_ctx = {
            "cash": _HB_CACHE.get("cash") if isinstance(_HB_CACHE, dict) else None,
            "account_positions": (len(_HB_CACHE.get("positions") or {})
                                  if isinstance(_HB_CACHE, dict) else None),
            "watcher_alive": bool(ops_guard.watcher_alive()),
            "bar_symbols": len(bars) if isinstance(bars, (list, tuple)) else 0,
            "regime": getattr(context, "last_index_regime", None),
        }
    except Exception:
        _swallow("exec.gm_main.on_bar.console_ctx")
    osc.on_bar(OSC_RT, context, now, today, t)

    global _WB_DONE_DATE
    # ── 持仓真源回写（2026-09-14 并表）：收盘后一次，把账户实际 qty/cost 写回 holdings.json ──
    # 取 14:57 每日一次（on_bar 在 15:00 后 return，没有更晚的钩子）。与 superTrader 14:59 的
    # pre_close 写并发也安全：本侧是"磁盘为基 + 只补丁 qty/cost"，且对方读后再写，两个方向都不丢。
    # ⚠️ 必须 MODE_LIVE 才回写：回测/回放里的持仓是模拟的，写回会污染生产 holdings.json
    # （2026-09-14 实证：跑回测把 588170 cost 从 0.914 改成回测播种价 0.8951）。
    if (t >= dtime(14, 57) and _WB_DONE_DATE != today
            and getattr(context, "mode", None) == MODE_LIVE):
        _WB_DONE_DATE = today
        try:
            _writeback_holdings(context)
        except Exception as _wbe:
            print(f"[WRITEBACK] 失败（不阻断主循环）: {_wbe}")

    # Fix C(2026-09-11): 回调失效轮询兜底（挂心跳前，60s bar 自然节拍；fail-open 不阻塞）
    try:
        _poll_pending_recon(context, now)
    except Exception:
        _swallow("exec.gm_main.on_bar")  # 原静默吞点：计数化（P1-6 三批），行为等价

    # ── 心跳（每根 bar 写文件；账户/持仓快照每 5 分钟才经 SDK 刷新一次——P1-6 降频） ──
    try:
        _hb_live = context.mode == MODE_LIVE
    except Exception:
        _hb_live = False
    if _hb_live:
        _hb_now = datetime.now()
        _hb_ts = _HB_CACHE.get("ts")
        if _hb_ts is None or (_hb_now - _hb_ts).total_seconds() >= _HB_SNAPSHOT_INTERVAL_SEC:
            # F11: 心跳持仓改走 _get_holding 多源对账（含终端空仓向下同步），
            # 不再裸读 manual_position（0731 心跳报000988=300 实际=0 事故）
            _hb_positions = {}
            for _hc, _hs in STOCKS.items():
                try:
                    _h = _get_holding(context, _hc, _hs)
                except Exception:
                    _swallow("exec.gm_main.on_bar")  # 原静默吞点：计数化（P1-6 三批），行为等价
                    continue
                if int(_h.get("qty", 0) or 0) > 0:
                    _hb_positions[_hs] = {"qty": int(_h.get("qty", 0)),
                                          "cost": float(_h.get("cost", 0) or 0)}
            # 2026-10-13 修复：合并**池外**全账户真实持仓（旧引擎遗留单不过滤），
            # 池内口径不变（仍走 _get_holding 多源对账，含我们跟踪的成本）。
            for _as, _ap in _account_positions_all(context).items():
                if _as not in _hb_positions and int(_ap.get("qty", 0) or 0) > 0:
                    _hb_positions[_as] = {"qty": int(_ap["qty"]),
                                          "cost": float(_ap.get("cost", 0) or 0)}
            # 候选㊻：现金/NAV 来自同一次账户真源快照；失败保持未知，不用 INITIAL_CASH 冒充。
            try:
                _hb_account = OSC_RT.gateway(context).get_account_snapshot()
                if not isinstance(_hb_account, dict):
                    raise ValueError("account_snapshot_not_dict")
            except Exception as _hae:
                _hb_account = {"ok": False, "available": None, "account_nav": None,
                               "cash_frozen": None, "snapshot_at": None,
                               "error": "%s:%s" % (type(_hae).__name__, str(_hae)[:160])}
            _hb_cash = (_hb_account.get("available")
                        if _hb_account.get("ok") else None)
            _HB_CACHE["ts"] = _hb_now
            _HB_CACHE["positions"] = _hb_positions
            _HB_CACHE["cash"] = _hb_cash
            _HB_CACHE["account_snapshot"] = _hb_account
        # 文件写**每根 bar 照走**（成本极低；watcher/guardian 以 mtime 判活，节拍不变）。
        # positions/cash 距上次 SDK 刷新最多陈旧 5 分钟（纯监控展示，不参与决策）。
        write_heartbeat(
            time_str=str(now), bar=f"{now:%H:%M}",
            positions=_HB_CACHE["positions"],
            cash=_HB_CACHE["cash"],
            index_regime=context.last_index_regime,
            index_score=context.last_index_score,
            account_snapshot=_HB_CACHE.get("account_snapshot"),
        )

    # ⚠️ 2026-10-12：逐票循环（bar 累积 / `_ogr_pc_cache` / 旧引擎决策链）已随旧引擎删除。
    #    超跌跳空确认链路不读 `bar_cache`（自取 1800s/60s 棒），故此处不再累积任何 per-bar 状态。
    if t >= dtime(15, 0):
        _console_mark_once(context, today, "close",
                           osc.hooks.console_session_line(OSC_RT, now, today, "close"))


def _strategy_ordered_today(code: str) -> bool:
    """P2-3A(2026-09-10): 当日事件桥是否存在本策略对该 code 的 order 事件。
    账户级 on_order_status 会对非本策略成交（掘金仿真终端手工单）也回调——据此识别孤儿单。
    fail-open：读失败/文件缺失 → True（按非孤儿，不误拦本策略单）。"""
    try:
        from gm_bridge.writer import BRIDGE_DIR
        fp = os.path.join(BRIDGE_DIR, f"events_{datetime.now().strftime('%Y%m%d')}.jsonl")
        if not os.path.exists(fp):
            return True
        for _line in open(fp, encoding="utf-8", errors="replace"):
            _line = _line.strip()
            if not _line:
                continue
            try:
                _e = json.loads(_line)
            except Exception:
                _swallow("exec.gm_main._strategy_ordered_today")  # 原静默吞点：计数化（P1-6 三批），行为等价
                continue
            if _e.get("event") == "order" and str(_e.get("code")) == str(code):
                return True
        return False
    except Exception:
        _swallow("exec.gm_main._strategy_ordered_today")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return True


def _osc_sell_cumulative_fill(order, allow_full_fallback=False):
    """解析 OSC SELL 的累计成交字段；非法输入返回错误，绝不猜量/猜价/估费。

    status=2 缺累计量时严禁回退委托量；status=3 仅因“全成”语义允许该回退。
    ``filled_commission`` 是累计实收费用，缺失保持 None，不用费率估算冒充。
    """
    try:
        placed = int(order.get("volume") or 0)
    except (TypeError, ValueError, OverflowError):
        return None, "invalid_order_volume"
    if placed <= 0:
        return None, "invalid_order_volume"
    missing = object()
    raw_qty = order.get("filled_volume", missing)
    if raw_qty is missing or raw_qty is None:
        raw_qty = order.get("filled_qty", missing)
    if raw_qty is missing:
        if not allow_full_fallback:
            return None, "missing_cumulative_filled"
        cumulative = placed
    else:
        try:
            cumulative = int(raw_qty)
        except (TypeError, ValueError, OverflowError):
            return None, "invalid_cumulative_filled"
    if cumulative <= 0 or cumulative > placed:
        return None, "cumulative_filled_out_of_bounds"
    try:
        vwap = float(order.get("filled_vwap") or order.get("vwap") or 0)
    except (TypeError, ValueError, OverflowError):
        return None, "invalid_filled_vwap"
    if not math.isfinite(vwap) or vwap <= 0:
        return None, "invalid_filled_vwap"
    raw_fee = order.get("filled_commission")
    fee = None
    if raw_fee is not None:
        try:
            fee = float(raw_fee)
        except (TypeError, ValueError, OverflowError):
            return None, "invalid_filled_commission"
        if not math.isfinite(fee) or fee < 0:
            return None, "invalid_filled_commission"
    return {"qty": cumulative, "price": vwap, "fee": fee}, ""


def on_order_status(context, order):
    symbol = order["symbol"]
    status = order["status"]
    volume = order["volume"]
    code = _raw_code(symbol)  # 提前到price兜底之前
    # 成交价只认真实 VWAP；order["price"] 是委托价/保护价，缺失时保持 0。
    price = order.get("filled_vwap") or order.get("vwap") or 0
    # 注：原「price<=0 回退到 context.latest_pre_close（昨收）」的取数源随旧引擎（_refresh_daily_ctx）
    # 删除 ⇒ 保留 0 并交由下游（_get_holding 的 cost=0 → gm vwap 修正）兜底。
    side = order["side"]
    _event_oid = str(order.get("id") or order.get("order_id") or "")

    # 6=PendingCancel：撤单仍在途，不是拒单也不是终态；资金/委托均不得释放。
    if status == 6:
        print(f"[ORDER] {symbol} 待撤 status=6（不计拒单、不回滚、不清 pending）")
        return

    # 2=PartialFill：仅 LIVE OSC SELL 走累计量回填。部分成交不是通用“全成”事件，
    # 因而绝不写 write_fill / executed_orders / _fills_done；10:00 现金接力只读 OSC 留痕。
    if status == 2:
        _HB_CACHE["ts"] = None
        if side != 2 or getattr(context, "mode", None) != MODE_LIVE:
            return
        if not _strategy_ordered_today(code):
            try:
                write_risk(str(datetime.now()), "orphan_fill",
                           f"非本策略部分成交 {code} SELL {volume}@{price} → OSC 不动",
                           code=code)
            except Exception:
                _swallow("exec.gm_main.on_order_status.partial_orphan")
            return
        _partial, _partial_error = _osc_sell_cumulative_fill(
            order, allow_full_fallback=False)
        if _partial_error:
            print(f"[FB] ⛔ OSC SELL status=2 字段非法 {_partial_error}: {order}")
            try:
                write_risk(str(datetime.now()), "osc_partial_fill_invalid",
                           f"{code} SELL status=2 闭锁: {_partial_error}", code=code)
            except Exception:
                _swallow("exec.gm_main.on_order_status.partial_invalid")
            return
        try:
            _partial_res = _osc_fillbackfill.apply_fill(
                _OSC_BOOK_DIR,
                {"time": str(getattr(context, "now", None) or datetime.now()),
                 "code": code, "side": "SELL", "qty": _partial["qty"],
                 "price": _partial["price"], "fill_vwap": _partial["price"],
                 "order_id": _event_oid, "fee": _partial["fee"]}, log=print)
            if _partial_res:
                print(f"[FB] OSC SELL 部分成交累计={_partial['qty']}@{_partial['price']} → "
                      f"{_partial_res.get('action')} {_partial_res.get('detail', '')}")
        except Exception as _pfe:
            print(f"[FB] ⚠️ OSC SELL status=2 回填异常（不阻断）: {_pfe}")
            try:
                write_risk(str(datetime.now()), "partial_fill_backfill_error",
                           f"{code} SELL 累计回填异常: {str(_pfe)[:150]}", code=code)
            except Exception:
                _swallow("exec.gm_main.on_order_status.partial_backfill")
        return

    if status == 3:  # 全部成交
        # P0-1(2026-11-22)：成交到达 ⇒ 心跳持仓/现金快照缓存立即失效（置 ts=None），
        # 下一根 bar 强制重取——否则 P1-6 降频（_HB_SNAPSHOT_INTERVAL_SEC=300）后
        # GUI 持仓链最坏滞后 ~6 分钟，出现"看到成交、持仓不变"。放在孤儿闸**之前**：
        # 池外手工单同样改变账户真实持仓（心跳会合并 _account_positions_all）。
        # dict 单键赋值原子（GIL），回调线程与 on_bar 线程交叉读写安全（本文件无锁模式）。
        _HB_CACHE["ts"] = None
        # P2-3A(2026-09-10): 孤儿闸——账户级回调对非本策略成交（掘金仿真终端手工单）也触发，
        # 当日无本策略 order 记录 → 只留痕 risk:orphan_fill，不写 fill/不进台账（09-10 300054 串 800 股根因）。
        _side = "BUY" if side == 1 else "SELL"
        if not _strategy_ordered_today(code):
            try:
                write_risk(str(datetime.now()), "orphan_fill",
                           f"非本策略成交(疑似仿真终端手工单) {code} {_side} {volume}@{price} → 不入台账",
                           code=code)
                print(f"[{datetime.now():%H:%M:%S}] ORPHAN_FILL {code} {_side} {volume}@{price} 不入台账")
            except Exception:
                _swallow("exec.gm_main.on_order_status")  # 原静默吞点：计数化（P1-6 三批），行为等价
            return
        # Fix B(2026-09-11): fill 防重闸——回调迟到与轮询补记共用 key，防二次入账
        _oid = order.get("id") or order.get("order_id") or ""
        _fk = (symbol, _oid, int(volume or 0)) if _oid else \
            (symbol, _side, int(volume or 0), str(datetime.now())[:16])
        _done = getattr(context, "_fills_done", None)
        if _done is None:
            context._fills_done = set()
            _done = context._fills_done
        if _fk in _done:
            print(f"[fill] 重复成交已跳过 {code} {_side} {volume}@{price}")
            return
        _done.add(_fk)
        # O-06：成交前台账决定 pos_after；Stage29.2 起缺失基线不再是 0。
        # 只有已知本地数量才标 local_derived，未知/超卖矛盾均写 None，绝不伪造 0+qty。
        _pre_qty = _position_baseline_qty(context, symbol)
        _pos_after = None
        if _pre_qty is not None:
            _pos_after = (_pre_qty - int(volume or 0)) if _side == "SELL" \
                else (_pre_qty + int(volume or 0))
            if _pos_after < 0:
                _pos_after = None
        _pos_after_source = "local_derived" if _pos_after is not None else "unknown"
        try:
            # F-9/Q-20260911: 优先 gm 实收 filled_commission，缺失回退费率估算并标 fee_source
            _gm_fee = order.get("filled_commission")
            if _gm_fee is not None:
                _fee, _fsrc = float(_gm_fee), "gm"
            else:
                _fee_rate = float(PARAMS.get("commission_ratio", 0.00015) or 0.00015)
                _fee, _fsrc = round(float(price) * int(volume) * _fee_rate, 2), "estimated"
            # W45⑲：order["price"] 只是柜台委托价/市价保护价，绝不是滑点基准。
            # 策略意向价来自下单时 pending_recon.px；缺失则 reference/slippage 均落 null。
            _recon = _find_pending_recon(context, symbol, order_id=_event_oid,
                                         side=_side) or {}
            _reference_price = _recon.get("px") or None
            _order_price_kind = (order.get("order_price_kind")
                                 or _recon.get("order_price_kind") or None)
            write_fill(str(datetime.now()), _raw_code(symbol), _side, volume, price,
                       order_id=_event_oid, pos_after=_pos_after,
                       pos_before=_pre_qty, pos_after_source=_pos_after_source,
                       fee=_fee, fee_source=_fsrc,
                       order_price=(order.get("price") or None),
                       broker_order_price=(order.get("price") or None),
                       reference_price=_reference_price,
                       order_price_kind=_order_price_kind,
                       fill_vwap=(order.get("filled_vwap") or order.get("vwap") or None))
        except Exception:
            _swallow("exec.gm_main.on_order_status")  # 原静默吞点：计数化（P1-6 三批），行为等价
        _pending_recon_close(context, symbol, order_id=_event_oid, side=_side)
        if _pos_after is None:
            # OSC 独立账本仍按真实成交回报回填；通用持仓台账不在未知基数上累加。
            _unknown = getattr(context, "_position_baseline_unknown_symbols", None)
            if _unknown is None:
                context._position_baseline_unknown_symbols = set()
                _unknown = context._position_baseline_unknown_symbols
            _unknown.add(symbol)
            _audit_write({"event": "fill_position_baseline_unknown", "code": code,
                          "side": _side, "qty": int(volume or 0), "pos_after": None,
                          "time": str(getattr(context, "now", None) or datetime.now())})
            print(f"[fill] ⚠️ {code} 本地持仓基线未知/数量矛盾，pos_after=null，不按0累加")
        elif side == 1:  # 买入
            old = context.executed_orders.get(symbol, {"available": 0, "cost": price})
            old_qty = _pre_qty
            old_cost = float(old.get("cost", price))
            new_qty = _pos_after
            new_cost = (old_cost * old_qty + price * volume) / new_qty if new_qty > 0 else price
            context.executed_orders[symbol] = {
                "name": STOCK_NAMES.get(code, code),
                "qty": new_qty,
                # N25-2: 当日买入不解锁(T+1), available保持旧值
                "available": int(old.get("available", 0)),
                "t_qty": new_qty,
                "cost": new_cost,
                "type": "stock",
                "pre_close": price,
            }
        elif side == 2:  # 卖出
            old = context.executed_orders.get(symbol, {"available": 0})
            old_cost = old.get("cost", price)
            new_qty = _pos_after
            # cost 保持不变（买入成本），不覆写为卖出价
            context.executed_orders[symbol] = {
                "name": STOCK_NAMES.get(code, code),
                "qty": new_qty,
                "available": new_qty,
                "t_qty": new_qty,
                "cost": old_cost,
                "type": "stock",
                "pre_close": price,
            }
            # N26+N28: 成交时写入审计(含通道信息)
            # WP-B回放包: 回测下用仿真时钟(context.now)，否则验收无法对齐窗口日期
            _ts_now = str(getattr(context, "now", None) or datetime.now())
            _audit_write({"event": "sell", "code": code, "qty": volume, "price": price,
                          "time": _ts_now, "pos_after_sell": new_qty})
        # ── 2026-10-19 任务B：fill 事件驱动回填 OSC 账本 + fills 留痕修正（主路径）──
        # 根因：GM 仿真同步下单回报 order_id 恒空、filled_qty 恒 0，成交回报是异步事件；
        # executor 的迟确认兜底（≈6s 窗口）10-19 再度漏单（601118 成交于窗口关闭后）。
        # 此处回调收到成交即回填：卖出剔除/减量入 closed、买入按真实价量修正入账。
        # 迟确认兜底保留不删（双保险；两边都幂等——谁先回填，另一个看到账本已反映即 no-op）。
        try:
            if getattr(context, "mode", None) == MODE_LIVE:
                _fb_qty = int(volume or 0)
                _fb_price = float(price or 0)
                _fb_vwap = order.get("filled_vwap") or order.get("vwap") or None
                _fb_fee = None
                _fb_skip = ""
                if side == 2:
                    # 柜台 qty 是累计量：status=2 已记 400 时，status=3 的 1000 只补 600。
                    _sell_fill, _fb_skip = _osc_sell_cumulative_fill(
                        order, allow_full_fallback=True)
                    if not _fb_skip:
                        _fb_qty = _sell_fill["qty"]
                        _fb_price = _sell_fill["price"]
                        _fb_vwap = _sell_fill["price"]
                        _fb_fee = _sell_fill["fee"]
                else:
                    try:
                        _fb_fee = float(order.get("filled_commission")) \
                            if order.get("filled_commission") is not None else None
                    except Exception:
                        _fb_fee = None
                if _fb_skip:
                    print(f"[FB] ⛔ OSC SELL status=3 字段非法 {_fb_skip}: {order}")
                    write_risk(str(datetime.now()), "osc_fill_backfill_invalid",
                               f"{code} SELL status=3 闭锁: {_fb_skip}", code=code)
                else:
                    _fb_res = _osc_fillbackfill.apply_fill(
                        _OSC_BOOK_DIR,
                        {"time": str(getattr(context, "now", None) or datetime.now()),
                         "code": code, "side": _side,
                         "qty": _fb_qty, "price": _fb_price,
                         "order_id": _event_oid, "fee": _fb_fee,
                         "fill_vwap": _fb_vwap}, log=print)
                    if _fb_res:
                        print(f"[FB] {code} {_side} 累计{_fb_qty}@{_fb_price} → "
                              f"{_fb_res.get('action')} {_fb_res.get('detail', '')}")
        except Exception as _fbe:
            # 回填失败绝不阻断主链（账本失真由卖前 reconcile_book/迟确认兜底）
            print(f"[FB] ⚠️ fill 回填异常（不阻断）: {_fbe}")
            try:
                write_risk(str(datetime.now()), "fill_backfill_error",
                           f"{code} {_side} {volume}@{price} 回填异常: {str(_fbe)[:150]}",
                           code=code)
            except Exception:
                _swallow("exec.gm_main.on_order_status")  # 原静默吞点：计数化（P1-6 三批），行为等价
    elif status in (4, 5, 8, 12):  # 4/8 拒单；5 已撤；12 过期。6 已在上方单独早退。
        _terminal_filled = int(order.get("filled_volume") or order.get("filled_qty") or 0)
        _terminal_vwap = order.get("filled_vwap") or order.get("vwap") or None
        _terminal_fee = None
        try:
            _terminal_fee = float(order.get("filled_commission")) \
                if order.get("filled_commission") is not None else None
        except Exception:
            _terminal_fee = None
        # 通用终态仍只应用一次；同量终态的累计 VWAP/fee 修正则只重放 OSC 对账。
        _terminal_osc_only = False
        if _event_oid:
            _terminal_key = (symbol, _event_oid, int(status), int(volume or 0),
                             _terminal_filled)
            _terminal_done = getattr(context, "_terminal_done", None)
            if _terminal_done is None:
                context._terminal_done = set()
                _terminal_done = context._terminal_done
            _terminal_osc_done = getattr(context, "_terminal_osc_done", None)
            if _terminal_osc_done is None:
                context._terminal_osc_done = set()
                _terminal_osc_done = context._terminal_osc_done
            _terminal_osc_key = (_terminal_key, repr(_terminal_vwap), repr(_terminal_fee))
            if _terminal_key in _terminal_done:
                if _terminal_osc_key in _terminal_osc_done:
                    print(f"[ORDER] 重复终态已跳过 {code} status={status} order_id={_event_oid}")
                    return
                _terminal_osc_done.add(_terminal_osc_key)
                _terminal_osc_only = True
                print(f"[ORDER] 终态价费修正仅回填 OSC {code} status={status} "
                      f"order_id={_event_oid}")
            else:
                _terminal_done.add(_terminal_key)
                _terminal_osc_done.add(_terminal_osc_key)
        _rej_detail = ""
        try:
            _rej_detail = order.get("ord_rej_reason_detail", "") or ""
        except Exception:
            _swallow("exec.gm_main.on_order_status")  # 原静默吞点：计数化（P1-6 三批），行为等价
        _r_code = code
        _r_side = "BUY" if side == 1 else "SELL"
        _is_reject = status in (4, 8)
        _terminal = {4: "rejected", 8: "rejected",
                     5: "cancelled", 12: "expired"}[status]
        if not _terminal_osc_only:
            if _is_reject:
                context.rejected_order_count = getattr(context, 'rejected_order_count', 0) + 1
            print(f"[ORDER] {symbol} {_terminal} status={status} {_rej_detail}".rstrip())
            # 卖侧终态只回补未成交余量；raw4/5/8/12 的 volume 是委托量，不是成交量。
            if side == 2 and symbol in context.manual_position:
                mp = context.manual_position[symbol]
                _unfilled = max(int(volume or 0) - _terminal_filled, 0)
                mp["qty"] = mp.get("qty", 0) + _unfilled
                mp["available"] = mp.get("available", 0) + _unfilled
                mp["t_qty"] = mp.get("t_qty", 0) + _unfilled
                _audit_write({"event": "sell_rollback", "code": code, "qty": _unfilled,
                              "time": str(getattr(context, "now", None) or datetime.now())})
            try:
                _raw = {"status": status, "side": side, "volume": volume,
                        "order_id": _event_oid, "rej_detail": _rej_detail}
                if _is_reject:
                    _reason = f"status={status}" + (f" {_rej_detail}" if _rej_detail else "")
                    write_reject(str(datetime.now()), _r_code, _r_side, volume,
                                 reason=_reason, raw=_raw, order_id=_event_oid)
                    write_risk(str(datetime.now()), "order_rejected",
                               f"{_r_side} {volume}股被拒 {_reason}", code=_r_code)
                else:
                    write_order_terminal(str(datetime.now()), _r_code, _r_side, volume,
                                         terminal=_terminal, raw_status=status,
                                         order_id=_event_oid, detail=_rej_detail)
            except Exception:
                _swallow("exec.gm_main.on_order_status")  # 原静默吞点：计数化（P1-6 三批），行为等价
        # 买侧回滚虚挂份额；卖侧先按终态累计量补对真实成交，再写终态并清余量。
        try:
            if getattr(context, "mode", None) == MODE_LIVE:
                _rj_res = _osc_fillbackfill.apply_reject(
                    _OSC_BOOK_DIR,
                    {"time": str(getattr(context, "now", None) or datetime.now()),
                     "code": _r_code, "side": _r_side, "qty": int(volume or 0),
                     "order_id": _event_oid, "filled_qty": _terminal_filled,
                     "filled_vwap": _terminal_vwap,
                     "fee": _terminal_fee,
                     "status": status, "rej_detail": _rej_detail}, log=print)
                if _rj_res:
                    print(f"[FB] 终态回填 {_r_code} {_r_side} {volume} → "
                          f"{_rj_res.get('action')} {_rj_res.get('detail', '')}")
        except Exception as _rje:
            print(f"[FB] ⚠️ 终态回填异常（不阻断）: {_rje}")
            try:
                write_risk(str(datetime.now()), "reject_backfill_error",
                           f"{code} {volume}股终态回填异常: {str(_rje)[:150]}",
                           code=code)
            except Exception:
                _swallow("exec.gm_main.on_order_status")  # 原静默吞点：计数化（P1-6 三批），行为等价


def on_backtest_finished(context, indicator):
    _audit_strategy_exit("on_backtest_finished", context)
    _audit_close()
    print("*" * 50)
    print("回测已完成")
    if isinstance(indicator, dict):
        for k, v in sorted(indicator.items()):
            try:
                print(f"  {k}: {v}")
            except Exception:
                print(f"  {k}: {v}")
    print(f"  拒单笔数={getattr(context, 'rejected_order_count', 0)}")
    print("*" * 50)


if __name__ == "__main__":
    _AUDIT_RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S")
    # 合并方案 P0-2(2026-08-28): token 不再硬编码入库，统一走 utils/gm_token.py
    from utils.gm_token import load_token
    run(strategy_id="e8bb1f4d-87ce-11f1-97f7-98fa9b8df5e7",
        filename="gm_main.py", mode=MODE_LIVE,
        token=load_token())
    # F1(2026-09-09): run() 正常返回分支横幅（区分优雅结束 vs 硬 kill）
    print("===== strategy run 返回（正常结束）=====", flush=True)
    try:
        _audit_strategy_exit("run_return")
        write_risk(datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "strategy_exit", "策略 run() 返回（优雅结束）")
    except Exception:
        _swallow("exec.gm_main.<module>")  # 原静默吞点：计数化（P1-6 三批），行为等价
