# -*- coding: utf-8 -*-
"""超跌跳空确认 · 时点钩子（包内模块 `hooks`）—— 从 gm_main 搬入（2026-10-12）。

## 六个时点（都是**每日一次**，仅 MODE_LIVE）

    init   prescreen_init    P0-3（2026-10-26）：盘前预筛**主路径前移到 init**（事件循环开始前
                             跑完全市场批量取数；原来在 09:31 钩子里跑，实测 169s~472s、
                             最差 1344.5s，阻塞期间 fill 回调排队、心跳停写——10-15/17/18/22
                             的 09:43 心跳中断红告警根因）。预筛只用 D-1 及之前日线、
                             与盘中行情无关 ⇒ 前移完全等价。fail-open：失败不阻止启动。
    09:31  prepare           盘前预筛**兜底**（init 已成功 ⇒ 跳过；init 未跑/失败 ⇒ 照旧执行）
    10:00  try_morning_sell  D+1 持仓早盘冲高 ≥ 入场价×(1+target) → 卖（**先于买侧**）
    10:00  try_buy           10:00 棒 → 决策核 → gap top-N → 下单
    10:08  try_backfill #1   未成交 → 撤单 → 候补复检 → 顺移（2026-10-14 新增）
    10:14  try_backfill #2   同上第二轮；**10:20 后不再开新仓**
    14:50  try_sell          SL5只深 close 止损 + 满 N 日到期平仓
                             （P1-7，2026-10-26：每日一次标记改「成功才置位」——
                             抛异常 ⇒ 下一根 bar 重试，上限 3 次 / 最晚 14:58，
                             耗尽 ⇒ 放弃 + risk 告警；早盘冲高卖同型，最晚 10:30）

由 `on_bar(rt, context, now, today, t)` 统一分发：内部做**时间窗 + 每日一次 + 模式**闸，
每个钩子各自 try/except（一条钩子炸不影响别的，也不阻断主循环）。

## 依赖注入

本模块**不 import gm.api**（仓规：只有 gm_main 能）。全部掘金能力与宿主服务经 `Runtime`（`rt`）
传入：`rt.gm.*`（原语）/ `rt.sdk_call` / `rt.gateway(context)` / `rt.param` / `rt.audit` /
`rt.risk` / `rt.log` / `rt.book_dir` / `rt.kill_switch` / `rt.is_live`。
执行核与预筛是同包模块（`executor` / `prescreen`），决策核是同包 `decision`，
买不进替补的纯函数在 `backfill`。

## ⚠️ 为什么补单做成**新时点钩子**而不是在 `try_buy` 里循环

`_place_and_poll` 会 sleep；要在 `try_buy` 里等到 10:08 就得阻塞约 480s，而
`gm_main` 顶部注释（2026-09-11 事故）明写 **`on_bar` 阻塞会连坐 SDK 事件派发线程、让 fill 永久排队**。
bar 循环本就 60s 一跳 ⇒ 10:08/10:14 是**免费定时器**，且与首轮解耦后任一补单轮失败都不影响首轮留痕。
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
import time as _time
from collections import Counter
from datetime import time as dtime
from functools import partial

import pandas as pd

from core.data_kernel.batch import (BATCH_PARTITION, DataBatch, PartitionPolicy,
                                    resolve_partitions)
from core.data_kernel.contracts import NAReason, PartitionIssue
from . import account_coverage, backfill, console_status as _console, executor, fillbackfill, preplace_probe, prescreen
try:
    from core.diag_metrics import swallow as _swallow
except ImportError:  # 路径未就绪的极端环境：计数降级为空操作，绝不崩主链（P1-6）
    def _swallow(*_a, **_k):
        return None

# 每日一次状态（原先散在 gm_main 的模块级全局 `_OSC_*_DONE_DATE` + `context._osc_candidates`）
_STATE = {"date": None, "prepare": False, "buy": False, "sell": False,
          "morning": False, "candidates": {},
          # P1-7（2026-10-26）：卖侧「成功才置位」的重试计数（见 on_bar 卖侧两格）
          "sell_retries": 0, "morning_retries": 0,
          # ── 买不进替补（2026-10-14）──
          "fills": None,      # 当日首轮 fills dict（额度账 committed 由它算）
          "pending": [],      # 待补单（未成交买单）
          "spares": [],       # 顺移候补（gap 降序）
          "done_codes": set(),  # 今日已碰过的 code（防重复顺移/追价）
          "backfill": {},     # {round_idx: True} 每日一次标记
          "buy_done": False,  # 首轮已执行（落盘，防进程重启后重复下单）
          # W45 P1：本轮分板过滤完成证明 + 永久 tombstone；写盘失败当日闭锁。
          "board_gate": {}, "board_gate_blocked_codes": set(),
          "board_gate_unproved": False, "board_gate_persist_failed": False,
          # 盘前宇宙/板块档位（2026-10-17）：只给「每日选股记录」落盘用
          "prescreen_meta": {},
          # P0-3（2026-10-26）：init 前移主路径的标记
          "prepare_via": None,        # "init" = init 阶段已成功（09:31 钩子据此跳过）
          "prepare_skip_logged": False,  # 09:31 钩子「跳过」日志只打一行（不刷屏）
          # 预挂目标限价 S0 影子探测（2026-10-19，只记录不下单）
          "probe_plan": False, "probe_final": False,
          # 候选㊲全持有期 P1/P2 独立影子（2026-12-16，只记录不下单）
          "full_hold_plan": False, "full_hold_final": False,
          # 卖侧 A/B/C 影子日检：14:57 起自然 bar 有界尝试，核验成功才完成。
          "exit_shadow": False, "exit_shadow_attempts": 0, "exit_shadow_status": {},
          # W49：卖前真实基线、已确认净回款、固定 10:00 快照与跨 bar 接力。
          "morning_cash": {}, "cash_relay": {},
          # W50：撤单解冻延迟后的下一轮复检；与早盘卖款 cash_relay 严格分离。
          "cash_release_relay": {},
          }


def reset_day(today, preserve_prescreen: bool = False) -> None:
    """按日重置；仅 init 后的首次重置可保留已完成的预筛结果。"""
    _keep = None
    if (preserve_prescreen and _STATE.get("prepare")
            and _STATE.get("prepare_via") == "init"):
        _keep = {k: _STATE.get(k) for k in
                 ("candidates", "prepare", "prepare_via", "prescreen_meta",
                  "prepare_skip_logged")}
    _STATE.update(date=today, prepare=False, buy=False, sell=False,
                  morning=False, candidates={}, fills=None, pending=[], spares=[],
                  done_codes=set(), backfill={}, buy_done=False, prescreen_meta={},
                  board_gate={}, board_gate_blocked_codes=set(),
                  board_gate_unproved=False, board_gate_persist_failed=False,
                  prepare_via=None, prepare_skip_logged=False,
                  sell_retries=0, morning_retries=0,
                  probe_plan=False, probe_final=False,
                  full_hold_plan=False, full_hold_final=False,
                  exit_shadow=False, exit_shadow_attempts=0, exit_shadow_status={},
                  morning_sell_proceeds=0.0, cash_before_morning_sell=None,
                  morning_cash={}, cash_relay={}, cash_release_relay={},
                  console_sig=None, console_bucket=None, console_minute=None,
                  console_opened=False)
    if _keep is not None:
        _STATE.update(_keep)


def _write_prescreen(rt, date, cand, meta, ok=True, last_attempt_ok=None,
                     degraded=False, last_attempt_error=None) -> str | None:
    """盘前候选名单 → `prescreen_{date}.json`（2026-10-17，供 GUI「每日选股记录」）。

    ⚠️ **绝不抛**：这是纯展示留痕，写失败不该影响预筛/下单（fail-closed 语义不在这里）。
    ⚠️ 原子写（tmp+replace）：GUI 可能正在读，普通写会让它读到半截 JSON。
    `ok=False`（P0-3）：本次预筛**异常失败**的标记——`_read_prescreen_cache` 据此
    不把这份空名单当「当日新鲜结果」（否则 init 失败写出的空缓存会在重启时骗过兜底）。
    若失败时仍有旧候选，`ok` 保持有效结果语义，另记本次尝试与降级状态。
    """
    try:
        fp = os.path.join(str(rt.book_dir), "prescreen_%s.json" % str(date))
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        payload = {"date": str(date),
                   "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "ok": bool(ok),
                   "universe": (meta or {}).get("universe", ""),
                   "board_top_n": (meta or {}).get("board_top_n"),
                   "freshness": (meta or {}).get("freshness"),
                   "candidates_n": len(cand or {}),
                   "candidates": {str(c): {"prev_close": v.get("prev_close"),
                                           "ma20": v.get("ma20"),
                                           "board": v.get("board", ""),
                                           "name": v.get("name", "")}
                                  for c, v in (cand or {}).items() if isinstance(v, dict)}}
        if last_attempt_ok is not None:
            payload.update(last_attempt_ok=bool(last_attempt_ok),
                           degraded=bool(degraded),
                           last_attempt_error=last_attempt_error)
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, fp)
        return fp
    except Exception as e:
        try:
            rt.log(f"[OSC] ⚠️ 盘前候选留痕写入失败（不阻断）: {e}")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks._write_prescreen")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None


# ── 当日状态落盘（2026-10-14）────────────────────────────────────────────
# 为什么必须落盘：`_STATE` 在内存里，掘金策略中途重启就全没了 ⇒
#   ① 挂单会一直冻结到 15:00（**正是 10-14 的事故形态**）；
#   ② `buy` 标记被清 ⇒ 下一根 bar 会**再跑一次首轮**（可能重复下单）。
# 落在账本目录（与 `fills_{date}.json` 同处），文件名 `day_state_{date}.json`。
def _day_state_fp(rt, date):
    return os.path.join(str(rt.book_dir), "day_state_%s.json" % str(date))


def save_day_state(rt, date) -> bool:
    """持久化补单、早盘卖完成态、真实现金目标与固定快照接力状态。"""
    try:
        fp = _day_state_fp(rt, date)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": str(date), "buy_done": bool(_STATE.get("buy_done")),
                       "morning_done": bool(_STATE.get("morning")),
                       "morning_cash": _STATE.get("morning_cash") or {},
                       "cash_relay": _STATE.get("cash_relay") or {},
                       "cash_release_relay": _STATE.get("cash_release_relay") or {},
                       "pending": _STATE.get("pending") or [],
                       "spares": _STATE.get("spares") or [],
                       "done_codes": sorted(_STATE.get("done_codes") or []),
                       "board_gate": _STATE.get("board_gate") or {},
                       "board_gate_blocked_codes": sorted(
                           _STATE.get("board_gate_blocked_codes") or []),
                       "backfill": {str(k): v for k, v in (_STATE.get("backfill") or {}).items()}},
                      f, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, fp)
        return True
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.save_day_state")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return False


def load_day_state(rt, date, force=False) -> bool:
    """回读当日状态；`force=True` 供 fill 回调后的接力读取最新磁盘真源。

    无当日分板过滤证明的旧状态仍会标记为不可执行。完成标记采用内存/磁盘 OR，
    避免旧磁盘 false 覆盖内存 true；其余挂单与接力字段以磁盘为准。
    """
    if not force and (_STATE.get("pending") or _STATE.get("buy_done")):
        return False
    try:
        fp = _day_state_fp(rt, date)
        if not os.path.exists(fp):
            return False
        with open(fp, encoding="utf-8") as f:
            d = json.load(f) or {}
        if str(d.get("date")) != str(date):
            return False
        _STATE["buy_done"] = bool(_STATE.get("buy_done") or d.get("buy_done"))
        _STATE["morning"] = bool(_STATE.get("morning") or d.get("morning_done"))
        _STATE["morning_cash"] = dict(d.get("morning_cash") or {})
        _STATE["cash_relay"] = dict(d.get("cash_relay") or {})
        _STATE["cash_release_relay"] = dict(d.get("cash_release_relay") or {})
        _cash = _STATE["morning_cash"]
        _STATE["cash_before_morning_sell"] = _cash.get("baseline_available")
        _STATE["morning_sell_proceeds"] = float(
            _cash.get("confirmed_net_proceeds") or 0.0)
        _STATE["pending"] = list(d.get("pending") or [])
        _STATE["spares"] = list(d.get("spares") or [])
        _STATE["done_codes"] = set(d.get("done_codes") or [])
        _gate = d.get("board_gate") if isinstance(d.get("board_gate"), dict) else {}
        _stage = str(_gate.get("stage") or "")
        _proof = _gate.get("input_proof")
        _stage_valid = bool((_stage == "initial" and _gate.get("filter_complete") is False)
                            or (_stage == "filtered" and _gate.get("filter_complete") is True))
        _gate_valid = bool(_gate.get("version") == 2 and _stage_valid
                           and str(_gate.get("date")) == str(date)
                           and isinstance(_proof, dict) and str(_proof.get("date")) == str(date)
                           and isinstance(_proof.get("boards"), dict))
        _STATE["board_gate"] = dict(_gate) if _gate_valid else {}
        _STATE["board_gate_blocked_codes"] = set(
            d.get("board_gate_blocked_codes") or _gate.get("blocked_codes") or [])
        _STATE["board_gate_unproved"] = not _gate_valid
        _STATE["board_gate_persist_failed"] = False
        # ⚠️ 2026-10-16 修：**合并**而不是覆盖轮次标记。`on_bar` 在调 `try_backfill` **之前**
        #    就把本轮标 True；而 `try_backfill` 开头的 `load_day_state` 若整体覆盖，
        #    会把刚打的标记冲掉 ⇒ 同一轮在后续 bar 被**重复触发**（生产上 buy_done=True
        #    恰好挡住，10-16 单测以 buy_done=False + 空 pending 复现了这条潜伏路径）。
        _bf = _STATE.setdefault("backfill", {})
        for k, v in (d.get("backfill") or {}).items():
            _bf.setdefault(int(k), v)
        return True
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.load_day_state")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return False


def _param_flag(rt, key, default=False) -> bool:
    """布尔参数健壮解析：PARAMS 给 bool、掘金终端参数给字符串，两种都认。"""
    v = rt.param(key, default)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def enabled(rt) -> bool:
    return bool(rt.param("osc_enabled", False))


def sell_enabled(rt) -> bool:
    return bool(rt.param("osc_sell_enabled", True))


def prepare(rt, context, now, today):
    """盘前预筛（每日一次）。返回是否**成功跑完**（异常 ⇒ False；0 只候选仍是成功）。

    P0-3（2026-10-26）起有两条入口：init 前移主路径（`prescreen_init`，开盘前跑）与
    09:31 钩子兜底。无旧候选时取数失败仍 fail-closed；已有候选则降级保留。
    """
    _top = int(rt.param("osc_board_top_n", 5))
    # 宇宙总闸（2026-10-14）：True=全市场扩展（当前行为）；False=退回猎手池。
    # 存在的理由：扩展只有行为证据、**没有通过的回测证据**（见 prescreen.universe_board_map 注释）
    # ⇒ 要一个当天可翻、不用改代码也不用动数据文件（industry_map.csv）的回退闸。
    _full = bool(rt.param("osc_universe_full_market", True))
    _t0 = _time.time()
    rt.log(f"[OSC] ── 盘前预筛开始 ──（前{_top}热门板块 ∩ "
           f"{'全市场' if _full else '猎手池(已回退)'} ∩ 昨收<MA20）")
    _ok = True
    _error = None
    _previous = dict(_STATE.get("candidates") or {})
    _fresh = {}

    def _progress(msg):
        try:
            rt.log(str(msg))
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.prepare.progress")

    try:
        try:
            _cand = prescreen.premarket_candidates(_top, str(today), full_market=_full,
                                                   stats=_fresh, progress=_progress)
        except TypeError as _te:
            # 兼容注入的旧测试/旧 provider 签名（不接受 progress 形参）。
            if "progress" not in str(_te):
                raise
            _cand = prescreen.premarket_candidates(_top, str(today), full_market=_full,
                                                   stats=_fresh)
    except Exception as _e:
        _error = str(_e)
        rt.log(f"[OSC] 盘前预筛失败: {_e}")
        rt.audit({"event": "osc_prepare_fail", "date": str(today),
                      "error": _error[:200]})
        _cand = _previous
        _ok = False
        if _previous:
            rt.log(f"[OSC] 保留此前 {len(_previous)} 只有效候选（degraded）")
    _STATE["candidates"] = _cand
    _el = _time.time() - _t0
    rt.log(f"[OSC] 盘前超跌候选 {len(_cand)} 只（前{_top}板块内 且 昨收<MA20）· 耗时 {_el:.1f}s")
    if _cand:
        # 板块分布 + 最超跌样例：让人一眼看出"池子长什么样"，而不是只有一个数字
        _bc = Counter(v.get("board", "") for v in _cand.values())
        rt.log("[OSC]   板块分布: " + " / ".join(f"{b} {n}只" for b, n in _bc.most_common(8)))
        _deep = sorted(_cand.items(),
                       key=lambda kv: (kv[1].get("prev_close", 0) / (kv[1].get("ma20") or 1))
                       if kv[1].get("ma20") else 0)[:5]
        rt.log("[OSC]   最超跌 5 只(昨收/MA20-1): " + " / ".join(
            f"{c} {v['prev_close'] / v['ma20'] - 1:+.1%}" for c, v in _deep if v.get("ma20")))
    else:
        rt.log("[OSC]   [!] 0 只候选 -> 今日买侧不下单（fail-closed）")
    rt.audit({"event": "osc_prepare", "date": str(today), "candidates": len(_cand),
              "universe": "full_market" if _full else "hunter_pool"})
    # 2026-10-17：盘前候选**名单**落盘（此前只有审计里的一个数量，名单只在内存
    # `_STATE["candidates"]` ⇒ 进程重启即丢，GUI 也无从回看）。供「每日选股记录」用。
    _STATE["prescreen_meta"] = {"universe": "full_market" if _full else "hunter_pool",
                                "board_top_n": _top}
    if _fresh:
        # 2026-12-15：昨收新鲜度留痕——预筛把「最后一根日线不是上一交易日」的票剔除了多少
        _STATE["prescreen_meta"]["freshness"] = dict(_fresh)
        rt.log(f"[OSC]   昨收新鲜度: 昨收应为 {_fresh.get('expected_prev_date')} · "
               f"新鲜 {_fresh.get('fresh')} / 陈旧剔除 {_fresh.get('stale_dropped')} / "
               f"无日线 {_fresh.get('no_daily')}"
               + ("（交易日历不可用，仅按全池最新一根判定）"
                  if _fresh.get("calendar_source") == "unavailable" else ""))
        rt.audit({"event": "osc_prescreen_freshness", "date": str(today), **_fresh})
    if _ok:
        _write_prescreen(rt, today, _cand, _STATE["prescreen_meta"], ok=True)
    else:
        _write_prescreen(rt, today, _cand, _STATE["prescreen_meta"],
                         ok=bool(_cand), last_attempt_ok=False,
                         degraded=bool(_cand), last_attempt_error=_error)
    return _ok


def _read_prescreen_cache(rt, today):
    """读 `{book_dir}/prescreen_{today}.json`——**仅当 date==今日 且 ok 不为 False** 才算新鲜。

    返回候选 dict（合法的「0 只候选」结果返回 {}）；文件缺失/读坏/隔日/失败标记 ⇒ None。
    配套 P0-3：进程盘中重启时 init 预筛直接装载缓存（秒级），不再重复全市场批量取数；
    顺带恢复 `prescreen_meta`（重启后 10:00 买侧的 prescreen_meta 留痕不断档）。
    """
    try:
        fp = os.path.join(str(rt.book_dir), "prescreen_%s.json" % str(today))
        if not os.path.exists(fp):
            return None
        with open(fp, encoding="utf-8") as f:
            d = json.load(f) or {}
        if str(d.get("date")) != str(today):
            return None
        if d.get("ok") is False:            # 失败写出的空名单不算「新鲜结果」（2026-10-26 P0-3）
            return None
        cand = {}
        for c, v in (d.get("candidates") or {}).items():
            if not isinstance(v, dict):
                continue
            try:
                pc, ma = float(v.get("prev_close")), float(v.get("ma20"))
            except (TypeError, ValueError):
                _swallow("exec.oversold_gap_confirm.hooks._read_prescreen_cache")  # 原静默吞点：计数化（P1-6 三批），行为等价
                continue
            if pc > 0 and ma > 0:
                cand[str(c)] = {"prev_close": pc, "ma20": ma,
                                "board": v.get("board", ""), "name": v.get("name", "")}
        _STATE["prescreen_meta"] = {"universe": d.get("universe", ""),
                                    "board_top_n": d.get("board_top_n"),
                                    "freshness": d.get("freshness")}
        return cand
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._read_prescreen_cache")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None


def prescreen_init(rt, today=None) -> bool:
    """P0-3 实时性修复（2026-10-26）：盘前预筛从 09:31 事件钩子**前移到策略 init**。

    等价性：`prescreen.premarket_candidates` 只用 D-1 及之前的完整日线（date 闸剔除
    当日 forming bar），与盘中行情无关 ⇒ init（开盘前、事件循环开始前）跑与 09:31 跑
    结果一致；而 init 阶段跑 169s~472s 的全市场批量取数**不会**连坐 fill 派发与心跳。

    语义：
      · 有当日新鲜缓存（重启场景）⇒ **只装载不重跑**，置 `prepare`/`prepare_via="init"`；
      · 无缓存 ⇒ 现场执行 `prepare`；成功（含 0 只候选）同样置位，09:31 钩子跳过；
      · 失败/异常 ⇒ **不动任何状态**（fail-open：绝不阻止策略启动），
        09:31 钩子看到 `prepare` 未置位会照旧执行（兜底重跑一次）。
    返回是否拿到当日可用结果。
    """
    if not enabled(rt):
        return False
    _today = str(today or _dt.date.today())
    _t0 = _time.time()
    _ok = False
    _src = "init_run"
    try:
        _cached = _read_prescreen_cache(rt, _today)
        if _cached is not None:
            _STATE["candidates"] = _cached
            _ok = True
            _src = "cache"
            rt.log(f"[OSC] init 预筛：发现当日新鲜缓存（{_today}）⇒ 直接装载 "
                   f"{len(_cached)} 只候选（进程重启补载，不再重复取数）")
        else:
            rt.log("[OSC] init 预筛：无当日缓存 ⇒ 开盘前现场执行"
                   "（P0-3 主路径，事件循环开始前完成，不再占用 09:31 事件线程）")
            _ok = bool(prepare(rt, None, None, _today))
    except Exception as _e:
        rt.log(f"[OSC] ⚠️ init 预筛异常: {_e}")
        _ok = False
    _el = _time.time() - _t0
    if _ok:
        _STATE["prepare"] = True
        _STATE["prepare_via"] = "init"
        rt.log(f"[OSC] init 预筛完成：{len(_STATE.get('candidates') or {})} 只候选 · "
               f"来源 {_src} · 总耗时 {_el:.1f}s（09:31 钩子将跳过）")
        try:
            rt.audit({"event": "osc_prescreen_init", "date": _today, "source": _src,
                      "candidates": len(_STATE.get("candidates") or {}),
                      "elapsed_sec": round(_el, 1)})
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.prescreen_init")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return True
    rt.log("[OSC] ⚠️ init 预筛未成功（fail-open：策略照常启动，09:31 钩子兜底重跑一次）")
    try:
        rt.audit({"event": "osc_prescreen_init_fail", "date": _today,
                  "elapsed_sec": round(_el, 1)})
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.prescreen_init")  # 原静默吞点：计数化（P1-6 三批），行为等价
    return False



_OSC_10AM_FIELDS = ("symbol", "eob", "open", "high", "low", "close", "volume", "amount")
_OSC_10AM_NUMERIC_FIELDS = _OSC_10AM_FIELDS[2:]
_OSC_10AM_FIELD_STR = ",".join(_OSC_10AM_FIELDS)

#: 仅数值内容异常可逐票隔离（2026-12-21 任务书 3.1）。字段缺失、
#: 时间/重复/行归属类异常一律不在白名单，未登记新原因默认阻断。
_ISOLATABLE_INVALID_REASONS = frozenset({
    "ohlc_not_positive",
    "volume_not_positive",
    "amount_not_positive",
    "high_low_invalid",
    "vwap_not_finite",
    "vwap_out_of_range",
})
_ISOLATABLE_REASON_PREFIXES = ("non_numeric:", "non_finite:")


def _is_isolatable_invalid_reason(reason) -> bool:
    reason = str(reason or "")
    if reason in _ISOLATABLE_INVALID_REASONS:
        return True
    for prefix in _ISOLATABLE_REASON_PREFIXES:
        if reason.startswith(prefix):
            return reason[len(prefix):] in _OSC_10AM_NUMERIC_FIELDS
    return False


def _evidence_json_value(value):
    """把原始行标量转为严格 JSON 值；NaN/Inf 写 null（原因由 reasons 说明）。"""
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            converted = value.item()
            if converted is not value:
                return _evidence_json_value(converted)
        except Exception:
            pass
    if isinstance(value, (_dt.datetime, _dt.date)):
        try:
            if isinstance(value, _dt.datetime):
                return value.isoformat(sep=" ")
            return value.isoformat()
        except Exception:
            return str(value)
    if isinstance(value, pd.Timestamp):
        try:
            return value.isoformat(sep=" ")
        except Exception:
            return str(value)
    try:
        missing = pd.isna(value)
        if isinstance(missing, bool) and missing:
            return None
    except Exception:
        pass
    try:
        return value.isoformat(sep=" ")
    except Exception:
        return str(value)


def _raw_evidence_row(row):
    """保留原始字段（非法行八字段齐全；非映射行保留可用 value）。"""
    if not isinstance(row, dict):
        return {"value": _evidence_json_value(row)}
    raw = {}
    for field in _OSC_10AM_FIELDS:
        raw[field] = _evidence_json_value(row.get(field)) if field in row else None
    return raw


def _derive_vwap(row):
    """独立计算派生 VWAP；绝不覆盖原始 volume/amount，无法安全计算为 None。"""
    if not isinstance(row, dict):
        return None
    try:
        volume = float(row.get("volume"))
        amount = float(row.get("amount"))
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(volume) and math.isfinite(amount) and volume > 0):
        return None
    vwap = amount / volume
    return vwap if math.isfinite(vwap) else None


def _make_evidence_entry(attempt, round_idx, chunk_idx, row_index, code, symbol,
                         reasons, raw, derived):
    return {
        "attempt": attempt,
        "round": round_idx,
        "chunk": chunk_idx,
        "row_index": row_index,
        "code": code,
        "symbol": symbol,
        "reasons": list(reasons or []),
        "raw": raw,
        "derived": derived,
    }


def _add_bar_invalid(invalid: dict, code: str, reason: str) -> None:
    reasons = invalid.setdefault(str(code), [])
    if reason not in reasons:
        reasons.append(reason)


def _add_row_reason(item: dict, reason: str) -> None:
    reasons = item.setdefault("reasons", [])
    if reason not in reasons:
        reasons.append(reason)


def _data_status_codes(value):
    if value is None:
        return []
    if isinstance(value, dict):
        value = list(value.keys())
    if isinstance(value, (str, bytes)):
        value = [value]
    out = []
    for item in value:
        code = str(item)
        if code and code not in out:
            out.append(code)
    return out


def classify_buy_data_disposition(data_status: dict) -> dict:
    """集中判定 10:00 买侧数据链最终处置（纯函数，2026-12-21）。

    数值异常仍须满足白名单和唯一目标行证明。整票缺棒只有在首轮后已被单独重试、
    该轮仍明确返回缺棒且没有错误／冲突证据时，才可按单票隔离；批量响应缺票、
    请求异常、全池无有效棒或任何其他阻断项仍然整日零委托。
    """
    status = data_status if isinstance(data_status, dict) else {}
    _codes = _data_status_codes

    requested_raw = status.get("requested")
    valid_list = _codes(status.get("valid"))
    valid_set = set(valid_list)
    incomplete_list = _codes(status.get("incomplete"))
    invalid_raw = status.get("invalid") if isinstance(status.get("invalid"), dict) else {}
    invalid_map = {}
    for key, value in invalid_raw.items():
        if isinstance(value, (list, tuple, set)):
            reasons = [str(r) for r in value]
        elif value is None:
            reasons = []
        else:
            reasons = [str(value)]
        invalid_map[str(key)] = reasons
    duplicates_list = _codes(status.get("duplicates"))
    duplicates_set = set(duplicates_list)
    missing_list = _codes(status.get("missing"))
    if "blocking_row_errors" in status:
        row_errors = (status.get("blocking_row_errors")
                      if isinstance(status.get("blocking_row_errors"), list) else [])
    else:
        row_errors = (status.get("row_errors")
                      if isinstance(status.get("row_errors"), list) else [])
    errors = status.get("errors") if isinstance(status.get("errors"), list) else []
    stop_reason = str(status.get("stop_reason") or "")

    if requested_raw is None:
        requested = sorted(valid_set | set(incomplete_list) | set(invalid_map)
                           | duplicates_set | set(missing_list))
    else:
        requested = _codes(requested_raw)
    requested_set = set(requested)
    computed_incomplete = [c for c in requested if c not in valid_set]
    incomplete_set = set(incomplete_list) | set(computed_incomplete)

    # 集合一致性：无法解释的 incomplete / missing 或互相矛盾的状态默认阻断。
    malformed = []
    for code in incomplete_list:
        if code not in requested_set:
            malformed.append("unexpected_incomplete:" + code)
        elif code in valid_set:
            malformed.append("incomplete_but_valid:" + code)
    for code in missing_list:
        if code not in requested_set:
            malformed.append("unexpected_missing:" + code)
        elif code in valid_set:
            malformed.append("missing_but_valid:" + code)
        elif code in invalid_map:
            malformed.append("missing_but_invalid:" + code)
        elif code in duplicates_set:
            malformed.append("missing_but_duplicate:" + code)
    malformed = list(dict.fromkeys(malformed))

    missing_codes = [c for c in requested
                     if c not in valid_set and c not in invalid_map
                     and c not in duplicates_set]

    blocking_global = []
    blocking_invalid = {}
    isolatable = {}
    counts = status.get("invalid_row_counts")
    counts_is_dict = isinstance(counts, dict)

    for code in sorted(set(invalid_map) | duplicates_set):
        reasons = list(invalid_map.get(code) or [])
        if code in duplicates_set and "duplicate_rows" not in reasons:
            reasons.append("duplicate_rows")
        if not reasons:
            reasons = ["unknown_invalid_reason"]
        if code not in requested_set:
            blocking_invalid[code] = reasons + (["not_requested"]
                                                if "not_requested" not in reasons else [])
            continue
        if code in duplicates_set:
            blocking_invalid[code] = reasons
            continue
        if code in valid_set:
            blocking_invalid[code] = reasons + (["valid_invalid_conflict"]
                                                if "valid_invalid_conflict" not in reasons else [])
            continue
        if not all(_is_isolatable_invalid_reason(r) for r in reasons):
            blocking_invalid[code] = reasons
            continue
        # 唯一目标行证明是硬条件：字段缺失/缺代码/None/非法值一律不得放行。
        if not counts_is_dict or code not in counts:
            blocking_invalid[code] = reasons + ["unique_target_row_unproven"]
            continue
        raw_count = counts.get(code)
        if isinstance(raw_count, bool) or not isinstance(raw_count, (int, float)):
            blocking_invalid[code] = reasons + ["unique_target_row_unproven"]
            continue
        try:
            row_count = float(raw_count)
        except (TypeError, ValueError, OverflowError):
            blocking_invalid[code] = reasons + ["unique_target_row_unproven"]
            continue
        if not math.isfinite(row_count) or row_count != 1.0:
            blocking_invalid[code] = reasons + ["target_row_not_unique"]
            continue
        isolatable[code] = reasons

    def _targeted_missing_retry_proven(code):
        """缺棒隔离必须有一轮针对该代码的独立空响应，不能拿批量短响应凑证明。"""
        attempts = status.get("attempt_details")
        if not isinstance(attempts, list):
            return False
        for rec in attempts:
            if not isinstance(rec, dict) or _codes(rec.get("requested")) != [code]:
                continue
            try:
                attempt_no = int(rec.get("attempt") or 0)
                round_no = int(rec.get("round") or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if attempt_no <= 1 and round_no <= 0:
                continue
            if code not in _codes(rec.get("incomplete")):
                continue
            if (code in _codes(rec.get("valid")) or code in _codes(rec.get("invalid"))
                    or code in _codes(rec.get("duplicates"))):
                return False
            if rec.get("errors") or rec.get("row_errors"):
                return False
            return True
        return False

    unresolved_missing = []
    for code in missing_codes:
        if _targeted_missing_retry_proven(code):
            isolatable[code] = ["missing_bars_after_targeted_retry"]
        else:
            unresolved_missing.append(code)
            blocking_global.append("missing_bars:" + code)
    unexpected_valid = sorted(valid_set - requested_set)
    if unexpected_valid:
        blocking_global.append("unexpected_valid_codes:" + ",".join(unexpected_valid))
    for item in malformed:
        blocking_global.append(item)
    if row_errors:
        blocking_global.append("row_errors")
        row_reasons = []
        for rec in row_errors:
            reason = str((rec or {}).get("reason") or "unknown") if isinstance(rec, dict) else "unknown"
            if reason not in row_reasons:
                row_reasons.append(reason)
        for reason in row_reasons:
            blocking_global.append("row_error:" + reason)
    if incomplete_set:
        if errors:
            blocking_global.append("request_errors:%d" % len(errors))
        if stop_reason:
            blocking_global.append("stop_reason:" + stop_reason)

    has_invalid_state = bool(blocking_invalid or row_errors or unexpected_valid or malformed)
    if has_invalid_state or unresolved_missing or blocking_global:
        decision = "block"
        if has_invalid_state:
            reason = "data_invalid"
        elif valid_set:
            reason = "data_incomplete"
        elif isolatable:
            reason = "data_invalid"
        elif errors or stop_reason:
            reason = "fetch_failed"
        else:
            reason = "no_bars"
        isolated = {}
        eligible = []
    elif incomplete_set:
        if valid_set:
            decision = "continue_with_isolation"
            reason = "none"
            isolated = dict(isolatable)
            eligible = sorted(valid_set)
        else:
            decision = "block"
            reason = "data_invalid"
            blocking_global.append("no_valid_bars")
            isolated = {}
            eligible = []
    else:
        decision = "continue_complete"
        reason = "none"
        isolated = {}
        eligible = sorted(valid_set)

    return {
        "decision": decision,
        "reason": reason,
        "isolated": isolated,
        "isolatable": isolatable,
        "blocking_invalid": blocking_invalid,
        "blocking_global": blocking_global,
        "eligible_codes": eligible,
    }


def _buy_data_quality_projection(data_status: dict, bars: dict, result: dict):
    """买侧旧状态 → 统一 DataBatch；隔离许可只来自既有严格证明结果。"""
    status = data_status if isinstance(data_status, dict) else {}
    # 与 classify_buy_data_disposition 保持同一兼容契约：旧调用方可省略 requested，
    # 此时由全部状态集合推导；不得把“字段缺席”误投影成空请求而触发 parity 闭锁。
    requested_raw = status.get("requested")
    if requested_raw is None:
        requested = tuple(sorted(set(_data_status_codes(status.get("valid")))
                                 | set(_data_status_codes(status.get("incomplete")))
                                 | set(_data_status_codes(status.get("invalid")))
                                 | set(_data_status_codes(status.get("duplicates")))
                                 | set(_data_status_codes(status.get("missing")))))
    else:
        requested = tuple(_data_status_codes(requested_raw))
    requested_set = set(requested)
    values = {c: v for c, v in (bars or {}).items() if str(c) in requested_set}
    values = {str(c): v for c, v in values.items()}
    missing = {str(c) for c in (status.get("missing") or [])}
    invalid = status.get("invalid") if isinstance(status.get("invalid"), dict) else {}
    incomplete = {str(c) for c in (status.get("incomplete") or [])}
    incomplete.update(c for c in requested if c not in values)
    issues = []
    for code in requested:
        if code not in incomplete:
            continue
        raw_reasons = invalid.get(code) or []
        if isinstance(raw_reasons, str):
            raw_reasons = [raw_reasons]
        is_missing = code in missing and not raw_reasons
        issues.append(PartitionIssue(
            partition=code,
            reason=NAReason.MISSING_PARTITION if is_missing else NAReason.INVALID_SCHEMA,
            detail=("missing_bars" if is_missing else ",".join(str(x) for x in raw_reasons)
                    or "invalid_or_incomplete"),
            source="gm", retryable=bool(is_missing)))
    for reason in result.get("blocking_global") or []:
        text = str(reason)
        if text.startswith("missing_bars:"):
            continue  # 已归属具体分区；全局阻断由该分区隔离证明不足表达。
        issues.append(PartitionIssue(
            partition=BATCH_PARTITION, reason=NAReason.INVALID_SCHEMA,
            detail=text, source="gm"))
    batch = DataBatch(dataset_id="market.equity_intraday", requested=requested,
                      values=values, source="gm", issues=tuple(issues),
                      metadata={"window": dict(status.get("window") or {}),
                                "attempts": int(status.get("attempts") or 0)})
    policy = PartitionPolicy(
        allow_partial=True,
        isolatable_reasons=(NAReason.MISSING_PARTITION, NAReason.INVALID_SCHEMA),
        isolation_proofs=tuple(str(c) for c in (result.get("isolatable") or {})))
    decision = resolve_partitions(batch, policy)
    legacy_continue = str(result.get("decision") or "").startswith("continue")
    parity = decision.allowed == legacy_continue
    if decision.allowed:
        parity = parity and sorted(decision.values) == sorted(result.get("eligible_codes") or [])
        parity = parity and set(decision.isolated) == set(result.get("isolated") or {})
    quality = batch.to_dict()
    quality["partition_decision"] = decision.to_dict()
    quality["protocol_parity"] = bool(parity)
    return quality, parity


def _apply_buy_data_disposition(data_status: dict, result: dict | None = None,
                                bars: dict | None = None) -> dict:
    """写回审计字段；统一协议与旧裁决不一致时 fail-closed，绝不自行放宽。"""
    result = result or classify_buy_data_disposition(data_status)
    quality = None
    if bars is not None:
        try:
            quality, parity = _buy_data_quality_projection(data_status, bars, result)
        except Exception as exc:
            quality = {"schema": "data-batch/v1", "quality_status": "invalid",
                       "protocol_parity": False,
                       "error": f"{type(exc).__name__}:{str(exc)[:160]}"}
            parity = False
        if not parity:
            result = dict(result)
            result.update(decision="block", reason="data_invalid", isolated={},
                          eligible_codes=[])
            blockers = list(result.get("blocking_global") or [])
            blockers.append("partition_protocol_parity_failed")
            result["blocking_global"] = list(dict.fromkeys(blockers))
    data_status["isolated"] = dict(result.get("isolated") or {})
    data_status["isolated_count"] = len(data_status["isolated"])
    data_status["isolatable"] = dict(result.get("isolatable") or {})
    data_status["disposition"] = result.get("decision")
    data_status["disposition_reason"] = result.get("reason")
    data_status["eligible_codes"] = list(result.get("eligible_codes") or [])
    data_status["blocking_invalid"] = dict(result.get("blocking_invalid") or {})
    data_status["blocking_global"] = list(result.get("blocking_global") or [])
    if quality is not None:
        quality["final_disposition"] = result.get("decision")
        data_status["data_quality"] = quality
    return result


def _parse_10am_response_detailed(df, codes, now, symbol_to_code=None,
                                  attempt=None, round_idx=None, chunk_idx=None):
    """严格解析一轮 GM 响应，并返回结构化原始留证。

    返回 `(有效棒, 非法代码原因, 重复代码, 行级错误, evidence)`。evidence 含：
      · invalid: {code: [entry, ...]}（重复行保留全部目标原始行）
      · row_errors: [entry, ...]（无法归属坏行）
      · entries: 本轮全部证据（供 data_status/attempt_details 留档）
      · row_counts: {code: 目标原始行数}（供唯一目标行判定）
    四元组兼容入口仍是 `_parse_10am_response()`。
    """
    codes = [str(c) for c in (codes or [])]
    requested = set(codes)
    out, invalid, duplicates, row_errors = {}, {}, [], []
    row_evidence, evidence_entries, invalid_evidence, row_counts = [], [], {}, {}
    if symbol_to_code is None:
        # 兼容旧的直接调用；try_buy 主链会传入本批 rt.code_to_gm 的精确映射。
        symbol_to_code = {}
        for code in codes:
            for prefix in ("", "SHSE.", "SZSE.", "BJSE."):
                symbol_to_code[prefix + code] = code
    else:
        symbol_to_code = {str(s): str(c) for s, c in symbol_to_code.items()}
    if df is None:
        return out, invalid, duplicates, row_errors, {
            "invalid": {}, "row_errors": [], "entries": [], "row_counts": {}}
    try:
        if isinstance(df, (list, tuple)):
            rows = list(df)
        else:
            rows = df.to_dict("records")
    except Exception as e:
        rec = {"row": None, "row_index": None, "reason": "invalid_dataframe",
               "reasons": ["invalid_dataframe"],
               "error": "%s:%s" % (type(e).__name__, str(e)[:160]),
               "raw": {}, "derived": {"vwap": None}}
        row_errors.append(rec)
        row_evidence.append(_make_evidence_entry(
            attempt, round_idx, chunk_idx, None, None, None,
            ["invalid_dataframe"], {}, {"vwap": None}))
        return out, invalid, duplicates, row_errors, {
            "invalid": {}, "row_errors": row_evidence, "entries": list(row_evidence),
            "row_counts": {}}
    if not rows:
        return out, invalid, duplicates, row_errors, {
            "invalid": {}, "row_errors": [], "entries": [], "row_counts": {}}

    target_rows = {c: [] for c in codes}
    attributed = {c: [] for c in codes}
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raw = _raw_evidence_row(row)
            reasons = ["row_not_mapping"]
            rec = {"row": idx, "row_index": idx, "reason": "row_not_mapping",
                   "reasons": list(reasons), "raw": raw,
                   "derived": {"vwap": None}}
            row_errors.append(rec)
            entry = _make_evidence_entry(
                attempt, round_idx, chunk_idx, idx, None, None, reasons,
                raw, {"vwap": None})
            row_evidence.append(entry)
            evidence_entries.append(entry)
            continue
        raw_symbol = str(row.get("symbol") or "").strip()
        code = symbol_to_code.get(raw_symbol)
        if code not in requested:
            reason = ("missing_field:symbol" if not raw_symbol
                      else "symbol_not_requested")
            raw = _raw_evidence_row(row)
            derived = {"vwap": _derive_vwap(row)}
            rec = {"row": idx, "row_index": idx, "symbol": raw_symbol,
                   "reason": reason, "reasons": [reason],
                   "raw": raw, "derived": derived}
            row_errors.append(rec)
            entry = _make_evidence_entry(
                attempt, round_idx, chunk_idx, idx, None, raw_symbol,
                [reason], raw, derived)
            row_evidence.append(entry)
            evidence_entries.append(entry)
            continue
        raw = _raw_evidence_row(row)
        derived = {"vwap": _derive_vwap(row)}
        item = {"row_index": idx, "symbol": raw_symbol, "raw": raw,
                "derived": derived, "reasons": [], "row": row}
        attributed[code].append(item)
        for field in _OSC_10AM_FIELDS:
            if field not in row or row.get(field) is None:
                _add_bar_invalid(invalid, code, "missing_field:" + field)
                _add_row_reason(item, "missing_field:" + field)
        raw_eob = row.get("eob")
        try:
            eob = pd.to_datetime(raw_eob, errors="raise")
            if pd.isna(eob):
                raise ValueError("NaT")
        except Exception:
            _add_bar_invalid(invalid, code, "eob_invalid")
            _add_row_reason(item, "eob_invalid")
            continue
        if eob.date() != now.date():
            _add_bar_invalid(invalid, code, "stale_date")
            _add_row_reason(item, "stale_date")
            continue
        if eob.strftime("%H:%M:%S") != "10:00:00":
            _add_bar_invalid(invalid, code, "eob_not_1000")
            _add_row_reason(item, "eob_not_1000")
            continue
        target_rows[code].append(item)

    for code in codes:
        candidates = target_rows.get(code) or []
        if len(candidates) > 1:
            duplicates.append(code)
            _add_bar_invalid(invalid, code, "duplicate_rows")
            for item in candidates:
                _add_row_reason(item, "duplicate_rows")
            continue
        if len(candidates) != 1:
            continue
        item = candidates[0]
        row = item["row"]
        values = {}
        for field in _OSC_10AM_NUMERIC_FIELDS:
            raw = row.get(field)
            if raw is None:
                continue  # 前面已记录 missing_field
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                _add_bar_invalid(invalid, code, "non_numeric:" + field)
                _add_row_reason(item, "non_numeric:" + field)
                continue
            if not math.isfinite(value):
                _add_bar_invalid(invalid, code, "non_finite:" + field)
                _add_row_reason(item, "non_finite:" + field)
                continue
            values[field] = value
        if len(values) != len(_OSC_10AM_NUMERIC_FIELDS):
            continue
        open_, high = values["open"], values["high"]
        low, close = values["low"], values["close"]
        volume, amount = values["volume"], values["amount"]
        if min(open_, high, low, close) <= 0:
            _add_bar_invalid(invalid, code, "ohlc_not_positive")
            _add_row_reason(item, "ohlc_not_positive")
        if volume <= 0:
            _add_bar_invalid(invalid, code, "volume_not_positive")
            _add_row_reason(item, "volume_not_positive")
        if amount <= 0:
            _add_bar_invalid(invalid, code, "amount_not_positive")
            _add_row_reason(item, "amount_not_positive")
        if high < low or not (low <= open_ <= high and low <= close <= high):
            _add_bar_invalid(invalid, code, "high_low_invalid")
            _add_row_reason(item, "high_low_invalid")
        if volume > 0:
            vwap = amount / volume
            if not math.isfinite(vwap):
                _add_bar_invalid(invalid, code, "vwap_not_finite")
                _add_row_reason(item, "vwap_not_finite")
            elif not (low <= vwap <= high):
                # amount/volume 必须落在本棒高低价内，防止量纲/复权错位进入信号。
                _add_bar_invalid(invalid, code, "vwap_out_of_range")
                _add_row_reason(item, "vwap_out_of_range")
        if invalid.get(code):
            continue
        out[code] = {field: values[field] for field in _OSC_10AM_NUMERIC_FIELDS}

    for code in codes:
        reasons = invalid.get(code) or []
        if not reasons:
            continue
        entries = []
        for item in attributed.get(code) or []:
            row_reasons = list(item.get("reasons") or [])
            if not row_reasons:
                continue
            entries.append(_make_evidence_entry(
                attempt, round_idx, chunk_idx, item["row_index"], code,
                item["symbol"], row_reasons, item["raw"], item["derived"]))
        if not entries:
            entries.append(_make_evidence_entry(
                attempt, round_idx, chunk_idx, None, code, None,
                list(reasons), _raw_evidence_row({}), {"vwap": None}))
        invalid_evidence[code] = entries
        row_counts[code] = len(target_rows.get(code) or [])
        evidence_entries.extend(entries)

    return out, invalid, duplicates, row_errors, {
        "invalid": invalid_evidence,
        "row_errors": row_evidence,
        "entries": evidence_entries,
        "row_counts": row_counts,
    }


def _parse_10am_response(df, codes, now, symbol_to_code=None):
    """严格解析一轮 GM 响应；返回 (有效棒, 非法代码原因, 重复代码, 行级错误)。

    只有日期为决策日、eob=10:00:00、symbol 属于本批请求集且八字段齐全有效的行
    才能进入决策。相同代码出现多条目标棒一律拒绝（包括内容相同的重复行），绝不
    再用首行掩盖冲突。`row_errors` 用于无法归属到具体请求代码的坏行/异码。
    原始留证通过 `_parse_10am_response_detailed()` 读取；四元组签名保持兼容。
    """
    out, invalid, duplicates, row_errors, _evidence = _parse_10am_response_detailed(
        df, codes, now, symbol_to_code=symbol_to_code)
    return out, invalid, duplicates, row_errors


def bars_from_10am_df(df, codes, now, symbol_to_code=None, parse_status=None):
    """GM history(df=True) → 严格有效的 10:00 棒；可选带出结构化解析状态。"""
    out, invalid, duplicates, row_errors, evidence = _parse_10am_response_detailed(
        df, codes, now, symbol_to_code=symbol_to_code)
    if parse_status is not None:
        parse_status.update(valid=sorted(out), invalid=invalid,
                            duplicates=duplicates, row_errors=row_errors,
                            invalid_evidence=evidence.get("invalid") or {},
                            row_evidence=evidence.get("row_errors") or [],
                            invalid_row_counts=evidence.get("row_counts") or {})
    return out


def fetch_10am_bars(rt, codes, now, monotonic=None, sleep_fn=None):
    """在一次买侧时点内取齐全池 10:00 棒；失败只重试缺失/非法代码。

    首轮固定全池一次；随后最多两轮、每轮按 40 只分片（均可由 rt.param 收紧/调整）。
    总预算使用单调时钟，只约束新请求与退避，无法强行中断已经进入的 GM SDK 调用。
    备用源审计结论：现有腾讯/日K/快照/缓存均不满足个股批量 30 分钟 + amount +
    ADJUST_PREV，本链只接 gm.history，绝不伪装备用数据。
    """
    monotonic = monotonic or _time.monotonic
    sleep_fn = sleep_fn or _time.sleep
    codes = list(dict.fromkeys(str(c) for c in (codes or []) if c))
    started = float(monotonic())

    def _float_param(key, default):
        try:
            value = float(rt.param(key, default))
            return value if math.isfinite(value) else float(default)
        except (TypeError, ValueError, OverflowError):
            return float(default)

    def _int_param(key, default):
        try:
            return int(rt.param(key, default))
        except (TypeError, ValueError, OverflowError):
            return int(default)

    budget = max(0.0, _float_param("osc_buy_data_time_budget_sec", 45.0))
    retry_limit = min(2, max(0, _int_param("osc_buy_data_retry_rounds", 2)))
    chunk_size = max(1, _int_param("osc_buy_data_retry_chunk_size", 40))
    retry_sleep = max(0.0, _float_param("osc_buy_data_retry_sleep_sec", 0.2))
    start = now.strftime("%Y-%m-%d 09:25:00")
    end = now.strftime("%Y-%m-%d 10:01:00")
    symbols = {c: rt.code_to_gm(c) for c in codes}
    symbol_to_code = {symbols[c]: c for c in codes}
    bars = {}
    current_invalid, invalid_history = {}, {}
    current_invalid_counts, current_evidence = {}, {}
    evidence_all = []
    current_duplicates, duplicate_history = set(), set()
    errors, row_errors, attempt_details = [], [], []
    blocking_row_errors = []
    last_response_had_row_errors = False
    attempts = 0
    retry_rounds = 0
    had_failure = False
    stop_reason = ""

    def _elapsed():
        return max(0.0, float(monotonic()) - started)

    def _expired():
        return _elapsed() >= budget

    pending = list(codes)
    for round_idx in range(retry_limit + 1):
        if not pending or stop_reason:
            break
        if round_idx > 0 and retry_sleep > 0:
            remaining = budget - _elapsed()
            if remaining <= 0:
                stop_reason = "time_budget"
                break
            sleep_fn(min(retry_sleep, remaining))
        batches = ([pending] if round_idx == 0 else
                   [pending[i:i + chunk_size] for i in range(0, len(pending), chunk_size)])
        for chunk_idx, batch in enumerate(batches):
            if _expired():
                stop_reason = "time_budget"
                break
            if round_idx > 0 and chunk_idx == 0:
                retry_rounds += 1
            attempts += 1
            detail = {"round": round_idx, "chunk": chunk_idx,
                      "requested": list(batch), "attempt": attempts}
            try:
                df = rt.sdk_call("osc_10am_bars", partial(
                    rt.gm.history, symbol=[symbols[c] for c in batch], frequency="1800s",
                    start_time=start, end_time=end, fields=_OSC_10AM_FIELD_STR,
                    adjust=rt.gm.ADJUST_PREV, df=True))
            except Exception as e:
                error = {"round": round_idx, "chunk": chunk_idx, "codes": list(batch),
                         "error": "%s:%s" % (type(e).__name__, str(e)[:200])}
                errors.append(error)
                detail["error"] = error["error"]
                attempt_details.append(detail)
                had_failure = True
                try:
                    rt.log("[OSC][进度] 10:00 取数 第%d/%d次失败: 第%d轮第%d批 %d只 · %s · 累计 %.1fs"
                           % (attempts, retry_limit + 1, round_idx + 1, chunk_idx + 1,
                              len(batch), error["error"], _elapsed()))
                except Exception:
                    _swallow("exec.oversold_gap_confirm.hooks.fetch_10am_bars.progress")
                continue

            got, invalid, duplicates, rejected_rows, evidence = _parse_10am_response_detailed(
                df, batch, now, symbol_to_code=symbol_to_code,
                attempt=attempts, round_idx=round_idx, chunk_idx=chunk_idx)
            last_response_had_row_errors = bool(rejected_rows)
            attempt_evidence = list(evidence.get("entries") or [])
            evidence_all.extend(attempt_evidence)
            # 最新一次成功响应决定该代码当前是否仍非法；历史另存，供恢复审计。
            for code in batch:
                current_invalid.pop(code, None)
                current_invalid_counts.pop(code, None)
                current_evidence.pop(code, None)
            current_duplicates.difference_update(batch)
            for code, reasons in invalid.items():
                for reason in reasons:
                    _add_bar_invalid(invalid_history, code, reason)
                if code not in got:
                    current_invalid[code] = list(reasons)
                    current_invalid_counts[code] = int(
                        (evidence.get("row_counts") or {}).get(code, 0))
                    current_evidence[code] = list(
                        (evidence.get("invalid") or {}).get(code) or [])
            current_duplicates.update(c for c in duplicates if c not in got)
            duplicate_history.update(duplicates)
            for rec in rejected_rows:
                row_errors.append({**rec, "round": round_idx, "chunk": chunk_idx})
            if rejected_rows:
                blocking_row_errors.extend(rejected_rows)
            elif set(batch) >= set(codes) and set(got) >= set(codes):
                # 仅当后续一次成功响应重新覆盖全请求集且全部有效时，
                # 才把早期无法归属的行级异常视为“最终恢复”；否则保留阻断。
                blocking_row_errors = []
            bars.update(got)
            unresolved = [c for c in batch if c not in got]
            had_failure = had_failure or bool(unresolved) or bool(rejected_rows)
            detail.update(valid=sorted(got), incomplete=unresolved,
                          invalid={c: rs for c, rs in invalid.items() if c not in got},
                          duplicates=[c for c in duplicates if c not in got],
                          row_errors=rejected_rows,
                          invalid_evidence=evidence.get("invalid") or {},
                          row_evidence=evidence.get("row_errors") or [],
                          evidence=attempt_evidence)
            attempt_details.append(detail)
            try:
                rt.log("[OSC][进度] 10:00 取数 第%d/%d次: 第%d轮第%d批 · 请求%d只 → 有效%d只 / 缺失%d只 · 累计 %.1fs"
                       % (attempts, retry_limit + 1, round_idx + 1, chunk_idx + 1,
                          len(batch), len(got), len(unresolved), _elapsed()))
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.fetch_10am_bars.progress")
        pending = [c for c in codes if c not in bars]
        if not pending:
            break

    incomplete = [c for c in codes if c not in bars]
    if not incomplete and not last_response_had_row_errors:
        # 全池最终全部合法且最后一次成功响应无行级异常 ⇒ 早期异常按恢复处理；
        # 历史证据仍完整保留在 row_errors/evidence 中。
        blocking_row_errors = []
    invalid = {c: current_invalid[c] for c in incomplete if c in current_invalid}
    duplicates = sorted(c for c in incomplete if c in current_duplicates)
    missing = [c for c in incomplete if c not in invalid and c not in duplicates]
    status = {
        "requested": list(codes), "requested_count": len(codes),
        "valid": sorted(bars), "valid_count": len(bars),
        "incomplete": incomplete, "missing": missing, "invalid": invalid,
        "duplicates": duplicates,
        "invalid_row_counts": {c: int(current_invalid_counts.get(c, 0)) for c in invalid},
        "invalid_evidence": {c: list(current_evidence.get(c) or []) for c in invalid},
        "evidence": evidence_all,
        "invalid_history": {c: sorted(rs) for c, rs in sorted(invalid_history.items())},
        "duplicate_history": sorted(duplicate_history),
        "errors": errors, "row_errors": row_errors,
        "blocking_row_errors": blocking_row_errors,
        "attempts": attempts, "request_count": attempts, "retry_rounds": retry_rounds,
        "attempt_details": attempt_details, "had_failure": bool(had_failure),
        "stop_reason": stop_reason, "elapsed_sec": round(_elapsed(), 3),
        "source": "gm.history", "backup": "not_qualified",
        "window": {"decision_now": now.isoformat(), "start": start, "end": end,
                   "frequency": "1800s", "fields": _OSC_10AM_FIELD_STR,
                   "adjust": "ADJUST_PREV"},
        "config": {"time_budget_sec": budget, "retry_rounds": retry_limit,
                   "retry_chunk_size": chunk_size, "retry_sleep_sec": retry_sleep},
    }
    _apply_buy_data_disposition(status, bars=bars)
    return bars, status


def _buy_data_failure_reason(data_status: dict):
    """数据未完成时的互斥原因；完整数据不在这里判 no_picks。"""
    result = classify_buy_data_disposition(data_status)
    return None if str(result.get("decision") or "").startswith("continue") else result["reason"]


def _emit_buy_data_risk(rt, now, kind: str, data_status: dict, disposition: str,
                        day_state_persisted=None) -> None:
    """risk 事件 detail 使用 JSON，watcher 无需猜测自然语言即可组专用卡。"""
    disposition_state = str(data_status.get("disposition") or "")
    if disposition_state.startswith("continue"):
        skip_reason = None
    else:
        skip_reason = (data_status.get("disposition_reason")
                       or _buy_data_failure_reason(data_status))
    isolated = data_status.get("isolated") if isinstance(data_status.get("isolated"), dict) else {}
    try:
        isolated_count = int(data_status.get("isolated_count"))
    except (TypeError, ValueError, OverflowError):
        isolated_count = len(isolated)
    payload = {
        "incident": now.isoformat(timespec="seconds"),
        "candidates": int(data_status.get("requested_count") or 0),
        "valid": int(data_status.get("valid_count") or 0),
        "retry_rounds": int(data_status.get("retry_rounds") or 0),
        "attempts": int(data_status.get("attempts") or 0),
        "source": data_status.get("source") or "gm.history",
        "backup": data_status.get("backup") or "not_qualified",
        "disposition": disposition,
        "skip_reason": skip_reason,
        "missing_count": len(data_status.get("incomplete") or []),
        "invalid_count": len(data_status.get("invalid") or {}),
        "isolated": {str(k): list(v or []) for k, v in isolated.items()},
        "isolated_count": isolated_count,
        "isolated_codes": sorted(str(k) for k in isolated),
        "blocking_invalid": dict(data_status.get("blocking_invalid") or {}),
        "blocking_global": list(data_status.get("blocking_global") or []),
        "day_state_persisted": day_state_persisted,
    }
    try:
        rt.risk(str(now), kind, json.dumps(payload, ensure_ascii=False, allow_nan=False), code="")
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._emit_buy_data_risk")


def _write_buy_data_failure(rt, context, now, data_status: dict, reason: str):
    """数据仍不完整：写完整零委托产物并尝试保存当日 buy_done，不进执行器。"""
    try:
        cash0 = float(rt.gateway(context).get_cash() or 0)
    except Exception:
        cash0 = 0.0
    res = executor._write_fills(
        str(now.date()), "live", now.strftime("%Y-%m-%d %H:%M:%S"),
        [], [], cash0, 0.0, dict(executor.DEFAULTS), rt.book_dir,
        note=reason, spares=[], skip_reason=reason, data_status=data_status)
    rt.audit({"event": "osc_skip", "reason": reason, "time": str(now),
              "data_status": data_status})
    try:
        _iso = data_status.get("isolated") if isinstance(data_status.get("isolated"), dict) else {}
        _iso_txt = (" · 已隔离 %s" % ",".join(sorted(str(k) for k in _iso))) if _iso else ""
        rt.log(f"[OSC] 10:00 买侧闭锁: {reason} → 今日零委托{_iso_txt}"
               f"（数据链路未通过安全校验；详见 osc_skip/风控告警）")
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._write_buy_data_failure.log")
    if reason == "fetch_failed":
        rt.audit({"event": "osc_fetch_fail", "time": str(now),
                  "error": (data_status.get("errors") or [{}])[-1].get("error", ""),
                  "data_status": data_status})
    day_state_persisted = _stamp_after_buy(rt, context, now, res, {})
    _emit_buy_data_risk(rt, now, "osc_buy_data_failure", data_status,
                        "zero_orders:" + reason, day_state_persisted=day_state_persisted)
    return res


def _expected_regime_effective_date(requested_date, mode):
    """买闸接受的已完成输入日；周末顺延，无法确认的节假日宁可 fail-closed。"""
    day = _dt.date.fromisoformat(str(requested_date)[:10])
    if mode in ("eod", "tail"):
        return day.isoformat()
    if mode not in ("morning", "live"):
        return None
    day -= _dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= _dt.timedelta(days=1)
    return day.isoformat()


def _board_context_errors(board_ctx, symbol, regime, now) -> list:
    """校验买侧消费的是本轮、同指数、同方向且输入新鲜的 detect 上下文。"""
    if not isinstance(board_ctx, dict) or not board_ctx:
        return ["context_missing"]
    errors = []
    requested = str(now.date()) if hasattr(now, "date") else str(now)[:10]
    mode = str(board_ctx.get("mode") or "")
    expected_effective = _expected_regime_effective_date(requested, mode)
    if str(board_ctx.get("requested_date") or "") != requested:
        errors.append("wrong_round")
    if str(board_ctx.get("index_symbol") or "") != str(symbol):
        errors.append("index_symbol_mismatch")
    if board_ctx.get("regime") != regime:
        errors.append("regime_mismatch")
    if expected_effective is None:
        errors.append("mode_invalid")
    effective = str(board_ctx.get("effective_date") or "")
    input_last = str(board_ctx.get("input_last_date") or "")
    if expected_effective and effective != expected_effective:
        errors.append("stale_input")
    if mode in ("morning", "live"):
        if input_last not in (requested, expected_effective):
            errors.append("input_last_date_invalid")
        if input_last == requested and not bool(board_ctx.get("forming_bar_removed")):
            errors.append("forming_bar_not_removed")
    elif mode in ("eod", "tail") and input_last != requested:
        errors.append("input_last_date_invalid")
    if str(board_ctx.get("expected_effective_date") or expected_effective) != expected_effective:
        errors.append("expected_effective_date_mismatch")
    if not str(board_ctx.get("input_version") or "").startswith("sha256:"):
        errors.append("input_version_missing")
    try:
        if int(board_ctx.get("input_rows") or 0) <= 0 or int(board_ctx.get("effective_rows") or 0) <= 0:
            errors.append("input_rows_invalid")
    except Exception:
        errors.append("input_rows_invalid")
    return errors


def _regime_input_proof(context, now) -> dict:
    """从真实 detect context 生成可落盘、可比较的当轮输入证明（不使用常量假证明）。"""
    fields = ("requested_date", "index_symbol", "regime", "mode", "data_source",
              "input_last_date", "effective_date", "expected_effective_date",
              "input_version", "forming_bar_removed", "input_rows", "effective_rows")

    def _part(ctx):
        ctx = ctx if isinstance(ctx, dict) else {}
        out = {k: ("" if ctx.get(k) is None else str(ctx.get(k))) for k in fields}
        out["degraded"] = [str(x) for x in (ctx.get("degraded") or [])]
        return out

    boards = getattr(context, "board_regime_ctx", None)
    boards = boards if isinstance(boards, dict) else {}
    regimes = getattr(context, "board_regime", None)
    regimes = regimes if isinstance(regimes, dict) else {}
    return {"date": str(now.date()),
            "last_index_regime": str(getattr(context, "last_index_regime", "") or ""),
            "market": _part(getattr(context, "last_index_regime_ctx", None)),
            "board_regime": {str(k): str(v) for k, v in sorted(regimes.items())},
            "boards": {str(k): _part(v) for k, v in sorted(boards.items())}}


def _record_premarket_regime_sidecar(rt, context, now, today):
    """第一次拿到真实 GM regime context 即留旁路记录；失败绝不阻断交易。"""
    key = (os.path.abspath(str(rt.book_dir)), str(today))
    if _STATE.get("regime_sidecar_premarket_key") == key:
        return None
    market = getattr(context, "last_index_regime_ctx", None)
    if not isinstance(market, dict) or not market:
        return None
    # 每日本目录最多尝试一次，避免坏盘在每根 60s bar 上重复写/刷日志。
    _STATE["regime_sidecar_premarket_key"] = key
    try:
        from .regime_sidecar import record_premarket
        result = record_premarket(
            rt.book_dir, str(today), _regime_input_proof(context, now),
            gate_enabled=_param_flag(rt, "osc_regime_gate_enabled", False), now=now)
        if result.get("status") not in ("appended", "duplicate_ok"):
            rt.log("[OSC] ⚠️ 盘前 regime sidecar 未追加（不阻断）: %s"
                   % result.get("status"))
        return result
    except Exception as exc:
        try:
            rt.log("[OSC] ⚠️ 盘前 regime sidecar 异常（不阻断）: %s:%s"
                   % (type(exc).__name__, exc))
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.regime_sidecar")
        return {"status": "write_failed", "error": str(exc)[:200]}


def _board_buy_candidates(context, codes, now) -> dict:
    """按个股所属板裁剪买侧执行候选；缺/错轮/旧输入上下文均逐票 fail-closed。"""
    try:
        from core.board_index import index_gm_symbol, resolve_index
    except Exception as e:
        _swallow("exec.oversold_gap_confirm.hooks._board_buy_candidates", e)  # 原静默吞点：计数化（P1-6 三批），行为等价
        return {"allowed": [], "blocked": [], "unavailable": [
            {"code": str(c), "index_symbol": None, "reason": "board_regime_unavailable",
             "error": "board_index_import:%s" % e} for c in (codes or [])]}

    regimes = getattr(context, "board_regime", None)
    regimes = regimes if isinstance(regimes, dict) else {}
    contexts = getattr(context, "board_regime_ctx", None)
    contexts = contexts if isinstance(contexts, dict) else {}
    allowed, blocked, unavailable = [], [], []
    for code in (codes or []):
        code = str(code)
        symbol = None
        try:
            index_code, _ = resolve_index(code)
            symbol = index_gm_symbol(index_code)
            regime = regimes.get(symbol)
            board_ctx = contexts.get(symbol)
            degraded_raw = (board_ctx.get("degraded") or []) if isinstance(board_ctx, dict) else []
            degraded = ([degraded_raw] if isinstance(degraded_raw, str) else list(degraded_raw))
            context_errors = _board_context_errors(board_ctx, symbol, regime, now)
            if degraded:
                context_errors.append("degraded")
            if regime not in ("range", "uni_up", "uni_down"):
                context_errors.append("regime_invalid")
            if context_errors:
                unavailable.append({"code": code, "index_symbol": symbol,
                                    "regime": regime, "degraded": degraded,
                                    "context_errors": context_errors,
                                    "reason": "board_regime_unavailable"})
            elif regime == "uni_down":
                blocked.append({"code": code, "index_symbol": symbol,
                                "regime": regime, "reason": "board_regime_uni_down"})
            else:
                allowed.append(code)
        except Exception as e:
            unavailable.append({"code": code, "index_symbol": symbol,
                                "reason": "board_regime_unavailable",
                                "error": "%s:%s" % (type(e).__name__, str(e)[:160])})
    return {"allowed": allowed, "blocked": blocked, "unavailable": unavailable}


def _audit_board_buy_filter(rt, context, now, stage, result, round_idx=None) -> None:
    """拦截及同轮 regime 输入一起留痕；无拦截时不增加审计噪声。"""
    result = result or {}
    if not (result.get("blocked") or result.get("unavailable")):
        return
    rec = {"event": "osc_board_regime_filter", "stage": stage,
           "time": str(now), "allowed": list(result.get("allowed") or []),
           "blocked": list(result.get("blocked") or []),
           "unavailable": list(result.get("unavailable") or []),
           "regime_context": {
               "market": getattr(context, "last_index_regime_ctx", {}) or {},
               "board_regime": dict(getattr(context, "board_regime", {}) or {}),
               "boards": getattr(context, "board_regime_ctx", {}) or {}}}
    if round_idx is not None:
        rec["round"] = int(round_idx)
    rt.audit(rec)


def gate_sample_path(book_dir, date: str):
    """门控样本落盘路径：<base>/t_io/validation/gate_samples/{date}.json（纯函数，可测）。

    只接受**绝对** book_dir：空串/None 时按 dirname 推导会得到相对路径，
    `write_gate_sample` 就会在进程 CWD 下凭空建目录 —— 一律返回 None 拒绝。
    """
    try:
        bd = str(book_dir or "")
        if not bd or not os.path.isabs(bd):
            return None
        base = os.path.dirname(os.path.dirname(os.path.dirname(bd)))
        return os.path.join(base, "t_io", "validation", "gate_samples", f"{date}.json")
    except Exception:
        return None


def write_gate_sample(path, payload) -> bool:
    """原子写门控样本（tmp + os.replace）。成功 True，失败 False（不抛）。"""
    if not path:
        return False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _persist_gate_sample(rt, now, bars, prev_close, ma20, board, regime, data_status,
                         params=None, board_gate=None):
    """把本次 10:00 的**全候选**快照落盘（研究用 PIT 样本，非交易产物）。

    这些棒就是引擎决策用的同一批 GM history 行（1800s、ADJUST_PREV、
    eob=10:00:00、八字段严格校验后才进 `bars`）。schema 2 即使最终缺棒也保留
    全候选元数据、请求/有效集合和当时决策参数；缺一只即整日研究不运行。
    只写 `t_io/validation/gate_samples/`，调用方保证写失败不影响交易。
    """
    from core.osc_gap_pit1 import build_gate_coverage

    date = str(now.date())
    status = data_status or {}
    candidate_codes = (set(prev_close or {}) | set(ma20 or {}) | set(board or {})
                       | set(status.get("requested") or []))
    candidates = {
        c: {"prev_close": (prev_close or {}).get(c),
            "ma20": (ma20 or {}).get(c),
            "board": (board or {}).get(c, "")}
        for c in sorted(candidate_codes)
    }
    clean_bars = {c: dict(v or {}) for c, v in (bars or {}).items()}
    isolated = status.get("isolated") if isinstance(status.get("isolated"), dict) else {}
    try:
        isolated_count = int(status.get("isolated_count"))
    except (TypeError, ValueError, OverflowError):
        isolated_count = len(isolated)
    payload = {
        "schema": 2,
        "date": date,
        "captured_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "gm_history_1800s_adjust_prev_eob_1000",
        "regime": regime,
        "candidates": candidates,
        "bars": clean_bars,
        "data_status": status,
        "coverage": build_gate_coverage(candidates, clean_bars, status),
        "isolated": {str(k): list(v or []) for k, v in isolated.items()},
        "isolated_count": isolated_count,
        "disposition": status.get("disposition"),
        "disposition_reason": status.get("disposition_reason"),
        "eligible_codes": list(status.get("eligible_codes") or []),
        "blocking_invalid": dict(status.get("blocking_invalid") or {}),
        "blocking_global": list(status.get("blocking_global") or []),
        "execution_params": dict(params) if isinstance(params, dict) else None,
        "board_gate": dict(board_gate) if isinstance(board_gate, dict) else None,
    }
    return write_gate_sample(gate_sample_path(getattr(rt, "book_dir", ""), date), payload)


def try_buy(rt, context, now) -> int:
    """10:00 超跌跳空确认买入（每日一次）。返回已下单腿数。fail-closed：候选/棒缺失当日不下单。"""
    _exec = executor
    # KILL_SWITCH（人工红按钮，存在即禁新开仓）：2026-10-12 之前只有已删除的旧引擎读它，
    # 删后由本条（**本策略唯一的开仓路径**）承接，避免整个系统失去这道人工闸。
    try:
        if rt.kill_switch():
            rt.log(f"[OSC] [X] KILL_SWITCH 存在 -> 今日不开新仓")
            rt.audit({"event": "osc_skip", "reason": "kill_switch", "time": str(now)})
            return 0
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.try_buy")  # 原静默吞点：计数化（P1-6 三批），行为等价
    _cand = dict(_STATE["candidates"])
    _skip_reason = None
    # 候选㊸（owner 2026-11-26 拍板）：撤大盘 uni_down 总闸。证据 doc/solutions/
    # 2026-11-26_regime闸门AB对照.md——被闸信号费后均值 +1.32%/胜率 66.7%，
    # 闸门 71 天少赚 11.8 万、风险调整后也是无闸优；弱势日风控由 Tcombo
    # （temp≤40：pop+2%/3日/-3%普适止损）独立兜底。
    # 回滚：掘金参数 osc_regime_gate_enabled=1 恢复「uni_down 零 BUY」旧熔断。
    # 注意：分板闸（_board_buy_candidates）不在本次范围内，uni_down 日沪市主板
    # 候选仍可能被 board_regime_uni_down 拦截，复盘对照 skip_reason 可见。
    _regime = getattr(context, "last_index_regime", None)
    if _regime == "uni_down":
        if _param_flag(rt, "osc_regime_gate_enabled", False):
            _skip_reason = "index_regime_uni_down"
            rt.log("[OSC] [X] 大盘 regime=uni_down -> 今日零 BUY（不读取 10:00 个股行情）")
            rt.audit({"event": "osc_skip", "reason": _skip_reason,
                      "regime": "uni_down", "time": str(now)})
        else:
            rt.log("[OSC] [i] 大盘 regime=uni_down：总闸已撤（㊸）-> 买侧照常，风控=Tcombo")
            rt.audit({"event": "osc_regime_note", "regime": "uni_down",
                      "gate": "removed_cand43", "time": str(now)})
    if _skip_reason is None:
        if not _cand:
            _skip_reason = "no_candidates"
            rt.audit({"event": "osc_skip", "reason": _skip_reason, "time": str(now)})
        else:
            # W45⑳：首发候选拆分前逐板过滤；预筛 candidates 本身保持不变。
            _gate = _board_buy_candidates(context, sorted(_cand), now)
            _audit_board_buy_filter(rt, context, now, "initial", _gate)
            _allowed = set(_gate.get("allowed") or [])
            _cand = {c: v for c, v in _cand.items() if c in _allowed}
            if not _cand:
                _skip_reason = ("board_regime_unavailable" if _gate.get("unavailable")
                                else "board_regime_uni_down")
                rt.log(f"[OSC] [X] 分板买闸后无合法候选 -> 今日零 BUY（{_skip_reason}）")
                rt.audit({"event": "osc_skip", "reason": _skip_reason, "time": str(now)})
    if _skip_reason is None:
        # 覆盖闸只在存在真实买入意图（候选非空且通过分板闸）时执行；
        # 零候选/no_candidates 必须先按既有标准产物返回，不调用账户/行情覆盖检查。
        try:
            if bool(rt.param("osc_coverage_gate_enabled", True)):
                _cov_buy = _coverage_snapshot(rt, context, str(now.date()), now)
                if not _cov_buy.get("buy_side_allowed"):
                    _skip_reason = "account_book_coverage_incomplete"
                    rt.log(f"[OSC] [X] 账户—账本未对账（{_cov_buy.get('coverage_status')}）"
                           f" -> 禁止新 BUY；卖侧已知仓不受影响")
                    rt.audit({"event": "osc_coverage_buy_block", "time": str(now),
                              "reason": _skip_reason,
                              "coverage_status": _cov_buy.get("coverage_status"),
                              "account_only": _cov_buy.get("account_only"),
                              "quantity_mismatch": _cov_buy.get("quantity_mismatch"),
                              "unclassified_account_positions":
                                  _cov_buy.get("unclassified_account_positions")})
        except Exception as _e:
            rt.log(f"[OSC] 覆盖闸检查异常 -> 禁止新 BUY: {_e}")
            _skip_reason = "coverage_gate_error"
    if _skip_reason:
        try:
            _cash0 = float(rt.gateway(context).get_cash() or 0)
        except Exception:
            _cash0 = 0.0
        _res = _exec._write_fills(
            str(now.date()), "live", now.strftime("%Y-%m-%d %H:%M:%S"),
            [], [], _cash0, 0.0, dict(_exec.DEFAULTS), rt.book_dir,
            note="no_picks", spares=[], skip_reason=_skip_reason)
        _stamp_after_buy(rt, context, now, _res, {})
        return 0
    _pc, _ma = prescreen.split_into_prev_close_ma20(_cand)
    _board = {c: v.get("board", "") for c, v in _cand.items()}
    _names = {c: (v.get("name") or "") for c, v in _cand.items()}   # 仅用于判定过程显示
    _codes = sorted(_cand)
    # pack_v2（2026-11-26 owner 拍板直投）：B40 日预算 + G8 跳空上限 + Tcombo 温度分层出场。
    # 回滚 = 掘金参数 osc_pack_v2 设 "0"（默认值随之退回旧口径），无需改代码。
    # 参数必须在取数前固定并写入 PIT 快照，后续不得用当前配置回猜历史决策。
    _v2 = str(rt.param("osc_pack_v2", "1")).strip() == "1"
    _params = {
        "top_n": int(rt.param("osc_top_n", 4)),
        "single_budget": float(rt.param("osc_single_budget", 100000.0)),
        "daily_budget": float(rt.param("osc_daily_budget", 400000.0 if _v2 else 200000.0)),
        "cash_headroom": float(rt.param("osc_cash_headroom", 0.95)),
        "gap_cap": (0.08 if _v2 else None),
        "tcombo": _v2,
        # GAP-PIT-1：反事实股票不会进入真实账本，必须在入场快照冻结同一 T-1 温度。
        # 仅作研究元数据；executor 仍按原逻辑交易，缺失时保持 mid 档，绝不回填历史。
        "temp": _exec._latest_sent_ma(),
        "order_poll_rounds": int(rt.param("osc_order_poll_rounds", 3)),
        "order_poll_sleep_sec": float(rt.param("osc_order_poll_sleep_sec", 2.0)),
        "cash_recovery_poll_rounds": int(rt.param("osc_cash_recovery_poll_rounds", 3)),
        "cash_recovery_poll_sleep_sec": float(
            rt.param("osc_cash_recovery_poll_sleep_sec", 2.0)),
    }
    # 决策 now / 窗口 / 频率 / 字段 / 复权方式在本次 try_buy 内固定；绝不交给后续 on_bar 重试。
    _bars, _data_status = fetch_10am_bars(rt, _codes, now)
    _disp = _apply_buy_data_disposition(_data_status, bars=_bars)
    _isolated_codes = set(str(c) for c in (_disp.get("isolated") or {}))
    _data_tail = ""
    if _disp.get("decision") == "block":
        _data_tail = (f"（仍缺 {len(_data_status.get('incomplete') or [])} 只，零委托）")
    elif _isolated_codes:
        _data_tail = ("（隔离 %d 只：%s，其余合法候选继续）"
                      % (len(_isolated_codes), ",".join(sorted(_isolated_codes))))
    rt.log(f"[OSC] 10:00 取数: 有效 {len(_bars)}/{len(_codes)} 只，"
           f"请求 {_data_status.get('attempts', 0)} 次 / 重试 {_data_status.get('retry_rounds', 0)} 轮"
           + _data_tail)
    # GAP-PIT-1：失败日也保存全候选和缺口，完整日保存同一决策输入。纯研究写盘，
    # 必须先于数据失败 return；任何异常 fail-open，不改变零委托或正常交易主链。
    # 注意：样本始终传原始全候选 pc/ma/board 与原始 status（含隔离项），
    # 覆盖完整性仍为 false，不得为继续交易洗成完整。
    try:
        _persist_gate_sample(rt, now, _bars, _pc, _ma, _board,
                             getattr(context, "last_index_regime", None), _data_status,
                             params=_params, board_gate=_gate)
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.try_buy")   # 样本落盘失败绝不影响交易
    _data_reason = _disp.get("reason")
    if _disp.get("decision") == "block":
        _write_buy_data_failure(rt, context, now, _data_status,
                                str(_data_reason or "data_invalid"))
        return 0
    rt.audit({"event": "osc_buy_data", "time": str(now), "data_status": _data_status})
    if _disp.get("decision") == "continue_with_isolation":
        # 隔离继续是独立风险事件，绝不复用绿色“数据恢复”语义。
        _emit_buy_data_risk(rt, now, "osc_buy_data_isolated", _data_status,
                            "continue_with_isolation")
    elif _data_status.get("had_failure"):
        # 首轮或任一中途重试曾不完整/异常，但最终代码齐全且全部合法 ⇒ 恢复卡。
        _emit_buy_data_risk(rt, now, "osc_buy_data_recovered", _data_status,
                            "complete_continue_to_executor")
    # 隔离只影响本次合法决策输入：原请求集合、历史非法原因与覆盖完整性
    # 仍保留在 _data_status；执行器/接力快照只接收过滤后的合法候选。
    if _isolated_codes:
        _exec_pc = {c: v for c, v in _pc.items() if str(c) not in _isolated_codes}
        _exec_ma = {c: v for c, v in _ma.items() if str(c) not in _isolated_codes}
        _exec_board = {c: v for c, v in _board.items() if str(c) not in _isolated_codes}
        _exec_names = {c: v for c, v in _names.items() if str(c) not in _isolated_codes}
        _exec_bars = {c: v for c, v in _bars.items() if str(c) not in _isolated_codes}
    else:
        _exec_pc, _exec_ma, _exec_board = _pc, _ma, _board
        _exec_names, _exec_bars = _names, _bars
    _book = rt.book_dir
    # 只有早盘卖单确有成交、部分成交或仍在等待时，才启用真实现金接力。
    _cash = dict(_STATE.get("morning_cash") or {})
    try:
        _proceeds = float(_cash.get("confirmed_net_proceeds") or 0.0)
    except (TypeError, ValueError, OverflowError):
        _proceeds = 0.0
    _target = _cash.get("target_available")
    _awaiting = list(_cash.get("awaiting_codes") or [])
    _coordinated = bool(_target is not None or _proceeds > 0 or _awaiting)
    _require_target = bool(_coordinated and _target is None)
    _stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    if _coordinated:
        # 执行前先落完整固定快照。若进程在执行中消失，重启只闭锁对账，绝不重发 BUY。
        _relay_obj = {
            "version": 1, "date": str(now.date()), "status": "executing",
            "created_at": _stamp, "decision_time": _stamp, "last_attempt_at": _stamp,
            "attempt_count": 0, "history": [],
            "prev_close": _exec_pc, "ma20": _exec_ma, "bars": _exec_bars,
            "board": _exec_board, "names": _exec_names, "params": _params,
            "prescreen_meta": _STATE.get("prescreen_meta") or {}}
        if _isolated_codes:
            _relay_obj["data_status"] = _data_status
        _STATE["cash_relay"] = _relay_obj
        if not save_day_state(rt, str(now.date())):
            _STATE["cash_relay"].update(
                status="blocked", reason="relay_state_persist_failed")
            try:
                rt.risk(str(now), "osc_cash_relay_persist_failed",
                        "固定 10:00 快照/executing 未能落盘，首轮 BUY 未调用", code="")
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.try_buy.relay_persist")
            return 0
    try:
        _res = executor.run_buy_exec(
            rt.gateway(context), str(now.date()), prev_close=_exec_pc, ma20=_exec_ma,
            bars=_exec_bars, board=_exec_board, allowed_boards=None, book_dir=_book,
            params=_params, dry_run=False, log=print, names=_exec_names,
            prescreen_meta=_STATE.get("prescreen_meta") or {},
            cash_target=_target, require_cash_target=_require_target,
            data_status=(_data_status if _isolated_codes else None))
        _sm = (_res or {}).get("summary") or {}
        if _coordinated:
            _relay = _STATE["cash_relay"]
            _reason = str(_sm.get("skip_reason") or "")
            if _reason in ("cash_recovery_timeout", "cash_read_failed",
                           "cash_target_unavailable"):
                _status = "waiting"
            elif _reason in ("cash_target_invalid", "cash_recovery_unconfirmed"):
                _status = "blocked"
            else:
                _status = "done"
            _history = list(_relay.get("history") or [])
            _history.append({"time": _stamp, "phase": "initial", "status": _status,
                             "reason": _reason, "buys_placed": _sm.get("buys_placed"),
                             "cash_available": _sm.get("cash_available"),
                             "cash_target": _sm.get("cash_target")})
            _relay.update(status=_status, reason=_reason,
                          last_attempt_at=_stamp,
                          attempt_count=int(_relay.get("attempt_count") or 0) + 1,
                          history=_history[-8:])
        _exec_audit = {"event": "osc_buy_exec", "date": str(now.date()),
                       "candidates": _sm.get("candidates"), "buys": _sm.get("buys_placed"),
                       "rejected": _sm.get("rejected_count"),
                       "cash_target_confirmed": _sm.get("cash_target_confirmed"),
                       "cash_relay": (_STATE.get("cash_relay") or {}).get("status"),
                       "picks": [p["code"] for p in (_res or {}).get("picks") or []]}
        if _isolated_codes:
            _exec_audit.update({
                "data_disposition": "continue_with_isolation",
                "isolated": sorted(_isolated_codes),
                "isolated_count": len(_isolated_codes),
                "isolated_reasons": {c: list(v or []) for c, v in
                                     (_data_status.get("isolated") or {}).items()},
            })
        rt.audit(_exec_audit)
        _pk = (_res or {}).get("picks") or []
        if _pk:
            rt.log("[OSC] 10:00 选中(gap 降序): " + " / ".join(
                f"{p['code']} gap{p['gap']:+.1%}" for p in _pk))
        else:
            rt.log("[OSC] 10:00 无信号触发（缺口未守住/未站上昨收或 VWAP）-> 今日不买")
        rt.log(_console_buy_summary(_res, _sm))
        _stamp_after_buy(rt, context, now, _res, _exec_pc)
        return int(_sm.get("buys_placed") or 0)
    except Exception as _e:
        # 协调路径保留磁盘 executing；随后的接力/重启将其闭锁，不把异常当可重试。
        rt.log(f"[OSC] 买侧执行失败（不阻断主循环）: {_e}")
        try:
            rt.risk(str(now), "osc_exec_error", f"超跌跳空确认执行异常: {str(_e)[:200]}", code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.try_buy")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return 0


def _stamp_after_buy(rt, context, now, res, prev_close) -> bool:
    """登记首轮买侧状态并保存 initial gate，返回 day_state 的真实保存结果。

    `buy_done` 会先在内存置位；只有 save_day_state 返回 True 才代表落盘成功。
    保存失败或登记异常必须留下日志和独立风险事件，既有调用方仍可忽略返回值。
    """

    def _persist_failed(detail):
        try:
            rt.log(f"[OSC] ⚠️ 补单状态登记失败（不阻断）: {detail}")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks._stamp_after_buy.log")
        try:
            rt.risk(str(now), "osc_day_state_persist_failed", detail, code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks._stamp_after_buy.risk")

    try:
        _res = res or {}
        _fills = dict(_res)
        # fills 里的 buys 才够重建待补单；`_write_fills` 已带 order_id/qty_remaining
        try:
            _pend = backfill.pending_from_fills(_fills)
        except Exception:
            _pend = []
        _spares = list(_res.get("spares") or [])
        # 无未成交 ⇒ 没有可撤的、也没必要顺移（首轮全成）
        if not _pend:
            _spares = []
        _done = set(_STATE.get("done_codes") or ())
        for p in (_res.get("picks") or []):
            if p.get("code"):
                _done.add(str(p["code"]))
        for b in (_res.get("buys") or []):
            if b.get("code"):
                _done.add(str(b["code"]))
        _STATE["fills"] = _fills
        _STATE["pending"] = _pend
        _STATE["spares"] = _spares
        _STATE["done_codes"] = _done
        _STATE["buy_done"] = True
        _STATE["board_gate"] = {
            "version": 2, "date": str(now.date()), "stage": "initial", "round": None,
            "filter_complete": False, "input_proof": _regime_input_proof(context, now),
            "blocked_codes": []}
        _STATE["board_gate_blocked_codes"] = set()
        _STATE["board_gate_unproved"] = False
        _STATE["board_gate_persist_failed"] = False
    except Exception as _e:
        _persist_failed(f"day_state 状态登记异常，保存未完成；重启防重无保证: {_e}")
        return False

    try:
        persisted = bool(save_day_state(rt, str(now.date())))
    except Exception as _e:
        _persist_failed(f"day_state 保存异常；buy_done 仅内存置位，重启防重无保证: {_e}")
        return False
    if not persisted:
        _persist_failed("day_state 保存失败：save_day_state 返回 False；"
                        "buy_done 仅内存置位，重启防重无保证")
        return False

    try:
        if _pend:
            rt.log("[OSC] 10:00 未成交 %d 只（%s）→ 等候补轮（%d 只候补、%s 起）" % (
                len(_pend), "/".join(p["code"] for p in _pend), len(_spares),
                _hhmm_str(backfill_times(rt)[0]) if backfill_times(rt) else "-"))
        elif _spares:
            rt.log("[OSC] 10:00 首轮全部成交，无需补单（已备候补 %d 只）" % len(_spares))
    except Exception:
        # 此处状态已经保存成功，后续日志异常不能伪报成落盘失败。
        _swallow("exec.oversold_gap_confirm.hooks._stamp_after_buy.log")
    return True


def try_cash_relay(rt, context, now, today) -> int:
    """下一根 bar 复用固定 10:00 快照，等待真实回款后接力买侧。

    不重新取更晚行情、不重跑早盘卖。磁盘 `executing` 表示上次执行结果可能未知，
    重启/异常后一律 fail-closed 人工对账；10:20（含）到期，不再接力开仓。
    """
    today = str(today)
    load_day_state(rt, today, force=True)
    _relay = dict(_STATE.get("cash_relay") or {})
    if not _relay:
        return 0
    _status = str(_relay.get("status") or "")
    _stamp = now.strftime("%Y-%m-%d %H:%M:%S")

    if _status == "executing":
        # 可能已下单但结果尚未登记；自动续单会重复买入，只能闭锁。
        _relay.update(status="blocked", reason="restart_during_execution",
                      blocked_at=_stamp)
        _STATE["cash_relay"] = _relay
        save_day_state(rt, today)
        rt.log("[OSC] ⛔ 现金接力读到 executing：上次 BUY 结果未知，"
               "禁止自动续单，需人工对账")
        try:
            rt.risk(str(now), "osc_cash_relay_restart_during_execution",
                    "现金接力在 executing 状态中断，已闭锁；先人工对账再处理", code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.try_cash_relay.executing")
        return 0
    if _status != "waiting":
        return 0
    if str(_relay.get("last_attempt_at") or "") == _stamp:
        return 0
    try:
        if rt.kill_switch():
            rt.audit({"event": "osc_cash_relay", "status": "waiting",
                      "reason": "kill_switch", "time": str(now)})
            return 0
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.try_cash_relay.kill_switch")
    if now.time() >= backfill_deadline(rt):
        _relay.update(status="expired", reason="backfill_deadline",
                      expired_at=_stamp, last_attempt_at=_stamp)
        _STATE["cash_relay"] = _relay
        save_day_state(rt, today)
        rt.audit({"event": "osc_cash_relay", "status": "expired",
                  "reason": "backfill_deadline", "time": str(now)})
        rt.log("[OSC] 现金接力已到补单截止点（含本刻）⇒ expired，零 BUY")
        return 0

    # fill/终态回调直接更新磁盘；这里强制重算，兼容重启后内存尚未收到回调。
    try:
        _cash = fillbackfill.sync_morning_cash_state(rt.book_dir, today)
        if isinstance(_cash, dict):
            _STATE["morning_cash"] = dict(_cash)
            _STATE["cash_before_morning_sell"] = _cash.get("baseline_available")
            _STATE["morning_sell_proceeds"] = float(
                _cash.get("confirmed_net_proceeds") or 0.0)
    except Exception as _e:
        rt.log(f"[OSC] ⚠️ 接力前现金目标重算失败（沿用已持久化状态，不虚构回款）: {_e}")
    _cash = dict(_STATE.get("morning_cash") or {})
    _awaiting = list(_cash.get("awaiting_codes") or [])
    _target_raw = _cash.get("target_available")
    try:
        _proceeds = float(_cash.get("confirmed_net_proceeds") or 0.0)
    except (TypeError, ValueError, OverflowError):
        _proceeds = 0.0
    if _target_raw is None:
        if _awaiting:
            _relay.update(status="waiting", reason="morning_sell_awaiting_fill")
            _STATE["cash_relay"] = _relay
            save_day_state(rt, today)
            rt.audit({"event": "osc_cash_relay", "status": "waiting",
                      "reason": "morning_sell_awaiting_fill", "time": str(now),
                      "awaiting_codes": sorted(set(_awaiting))})
            return 0
        _reason = ("cash_target_unavailable" if _proceeds > 0
                   else "morning_sell_terminal_without_fill")
        _relay.update(status="blocked", reason=_reason, blocked_at=_stamp,
                      last_attempt_at=_stamp)
        _STATE["cash_relay"] = _relay
        save_day_state(rt, today)
        rt.audit({"event": "osc_cash_relay", "status": "blocked",
                  "reason": _reason, "time": str(now)})
        rt.log(f"[OSC] ⛔ 早盘卖单已无在途回款且恢复目标不可用 ⇒ {_reason}，零 BUY")
        return 0
    try:
        _target = float(_target_raw)
        if not math.isfinite(_target) or _target < 0:
            raise ValueError("invalid_cash_target")
    except (TypeError, ValueError, OverflowError):
        _relay.update(status="blocked", reason="cash_target_invalid",
                      blocked_at=_stamp, last_attempt_at=_stamp)
        _STATE["cash_relay"] = _relay
        save_day_state(rt, today)
        return 0

    _required = ("prev_close", "ma20", "bars", "board", "names", "params")
    # 隔离继续日仍可使用已冻结的合法快照；_relay_data_status 仅作审计留痕。
    if (str(_relay.get("date")) != today
            or any(not isinstance(_relay.get(k), dict) for k in _required)
            or not _relay.get("prev_close") or not _relay.get("ma20")
            or not _relay.get("bars")):
        _relay.update(status="blocked", reason="fixed_snapshot_invalid",
                      blocked_at=_stamp, last_attempt_at=_stamp)
        _STATE["cash_relay"] = _relay
        save_day_state(rt, today)
        try:
            rt.risk(str(now), "osc_cash_relay_snapshot_invalid",
                    "固定 10:00 快照缺失/损坏，禁止用更晚行情替代", code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.try_cash_relay.snapshot")
        return 0

    # 每次真正进入执行器前，executing 必须先落盘；保存失败则本轮零 BUY。
    _relay.update(status="executing", reason="", last_attempt_at=_stamp)
    _STATE["cash_relay"] = _relay
    if not save_day_state(rt, today):
        _relay.update(status="blocked", reason="relay_state_persist_failed")
        try:
            rt.risk(str(now), "osc_cash_relay_persist_failed",
                    "接力 executing 落盘失败，未调用 BUY", code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.try_cash_relay.persist")
        return 0
    _relay_data_status = (_relay.get("data_status")
                          if isinstance(_relay.get("data_status"), dict) else None)
    try:
        _res = executor.run_buy_exec(
            rt.gateway(context), today,
            prev_close=dict(_relay["prev_close"]), ma20=dict(_relay["ma20"]),
            bars=dict(_relay["bars"]), board=dict(_relay["board"]),
            allowed_boards=None, book_dir=rt.book_dir,
            params=dict(_relay["params"]), dry_run=False, log=print,
            names=dict(_relay["names"]),
            prescreen_meta=dict(_relay.get("prescreen_meta") or {}),
            cash_target=_target, require_cash_target=True,
            persist_decision=False, data_status=_relay_data_status)
    except Exception as _e:
        _relay.update(status="blocked", reason="execution_unknown",
                      blocked_at=_stamp, error=str(_e)[:200])
        _STATE["cash_relay"] = _relay
        save_day_state(rt, today)
        try:
            rt.risk(str(now), "osc_cash_relay_execution_unknown",
                    f"接力 BUY 异常，结果未知且已闭锁: {str(_e)[:200]}", code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.try_cash_relay.exec")
        return 0

    _sm = (_res or {}).get("summary") or {}
    _reason = str(_sm.get("skip_reason") or "")
    if _reason in ("cash_recovery_timeout", "cash_read_failed",
                   "cash_target_unavailable"):
        _next = "waiting"
    elif _reason in ("cash_target_invalid", "cash_recovery_unconfirmed"):
        _next = "blocked"
    else:
        _next = "done"
    _history = list(_relay.get("history") or [])
    _history.append({"time": _stamp, "phase": "relay", "status": _next,
                     "reason": _reason, "buys_placed": _sm.get("buys_placed"),
                     "cash_available": _sm.get("cash_available"),
                     "cash_target": _sm.get("cash_target")})
    _relay.update(status=_next, reason=_reason,
                  attempt_count=int(_relay.get("attempt_count") or 0) + 1,
                  history=_history[-8:])
    _STATE["cash_relay"] = _relay
    _stamp_after_buy(rt, context, now, _res, dict(_relay["prev_close"]))
    rt.audit({"event": "osc_cash_relay", "status": _next, "reason": _reason,
              "time": str(now), "decision_time": _relay.get("decision_time"),
              "buys_placed": _sm.get("buys_placed"),
              "cash_available": _sm.get("cash_available"),
              "cash_target": _sm.get("cash_target")})
    rt.log(f"[OSC] 固定 10:00 快照现金接力: {_next} · "
           f"真实 available={_sm.get('cash_available')} · BUY={_sm.get('buys_placed') or 0}")
    return int(_sm.get("buys_placed") or 0)


def backfill_times(rt) -> list:
    """补单轮次时点列表（由参数派生）。总闸关闭 ⇒ 返回空表（等于没有这个机制）。"""
    if not bool(rt.param("osc_backfill_enabled", False)):
        return []
    try:
        first = int(rt.param("osc_backfill_first_hhmm", 1008))
        gap = int(rt.param("osc_backfill_interval_min", 6))
        rounds = int(rt.param("osc_backfill_rounds", 2))
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.hooks.backfill_times")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return []
    out = []
    for i in range(max(0, rounds)):
        hhmm = first + i * gap
        out.append(dtime(hhmm // 100, hhmm % 100))
    return out


def backfill_deadline(rt):
    """补单截止时点（**此点之后不再开新仓**，与"最多 N 轮"双保险）。"""
    try:
        v = int(rt.param("osc_backfill_deadline_hhmm", 1020))
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.hooks.backfill_deadline")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return dtime(10, 20)
    return dtime(v // 100, v % 100)


def _hhmm_str(t):
    return "%02d:%02d" % (t.hour, t.minute)


def fetch_current_snapshot(rt, codes, now) -> dict:
    """盘中实时快照（**一次调用拿全复检三样**）：{code: {price, vwap, ask_v}}。

    用 `gm.current` 而不是 `history(1800s)`：前者一次往返同时给出现价、**当日累计量额**
    （`cum_amount`/`cum_volume`）与盘口 `quotes[0].ask_v` —— 补单是加在轮询里的，
    多打一次接口就是多一次冻结风险（本仓对轮询速度是硬约束）。
    取数失败/字段缺失 → 该 code 不入表 ⇒ 复检 fail-closed 跳过。
    """
    codes = [c for c in (codes or []) if c]
    if not codes:
        return {}
    syms = [rt.code_to_gm(c) for c in codes]
    try:
        rows = rt.sdk_call("osc_backfill_current",
                           partial(rt.gm.current, symbols=syms))
    except Exception as _e:
        rt.log(f"[OSC] ⚠️ 补单取数失败（本轮放弃补单）: {_e}")
        return {}
    out = {}
    for r in (rows if isinstance(rows, (list, tuple)) else [rows]):
        if r is None:
            continue
        try:
            sym = (r.get("symbol") if isinstance(r, dict) else getattr(r, "symbol", None))
            if not sym:
                continue
            code = str(sym).split(".")[-1]
            def _g(k):
                return r.get(k) if isinstance(r, dict) else getattr(r, k, None)
            price = float(_g("price") or 0)
            if price <= 0:
                continue
            q0 = (_g("quotes") or [{}])
            q0 = q0[0] if q0 else {}
            out[str(code)] = {
                "price": price,
                "vwap": backfill.day_vwap(_g("cum_amount"), _g("cum_volume")),
                "ask_v": (q0.get("ask_v") if isinstance(q0, dict)
                          else getattr(q0, "ask_v", None)),
            }
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.fetch_current_snapshot")  # 原静默吞点：计数化（P1-6 三批），行为等价
            continue
    return out


def _backfill_gate_abort(rt, now, round_idx, reason, message) -> int:
    """分板过滤证明不可用：审计 + 风险后，在行情/撤单/BUY 之前硬停。"""
    rt.log(f"[OSC] [X] {message}")
    rt.audit({"event": "osc_backfill_skip", "reason": reason,
              "round": int(round_idx), "time": str(now),
              "board_gate": _STATE.get("board_gate") or {},
              "blocked_codes": sorted(_STATE.get("board_gate_blocked_codes") or [])})
    try:
        rt.risk(str(now), reason, message, code="")
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._backfill_gate_abort")  # 原静默吞点：计数化（P1-6 三批），行为等价
    return 0


def _backfill_lifecycle(rt, now, round_idx, status, **fields) -> None:
    """逐轮状态审计；与既有 osc_backfill/_skip 明细并存，不参与任何交易判断。"""
    rt.audit({"event": "osc_backfill_state", "status": str(status),
              "date": str(now.date()), "round": int(round_idx), "time": str(now),
              **fields})


def _cash_release_incident(date, round_idx, cash_release):
    ids = sorted(str(o.get("order_id")) for o in (cash_release or {}).get("orders") or []
                 if o.get("order_id"))
    return "osc_cash_release:%s:r%d:%s" % (
        str(date), int(round_idx) + 1, ",".join(ids) or "no-order-id")


def _build_cash_release_relay(now, round_idx, res, spares, prev_close, params,
                              input_proof, ma20=None):
    """只保存本轮已确认 status=5、仍需等待解冻且订单 ID 完整的恢复上下文。"""
    res = res or {}
    cash = dict(res.get("cash_release") or {})
    cancel = dict(res.get("cancel") or {})
    orders = list(cash.get("orders") or [])
    terminals = list(cancel.get("released_orders") or [])
    try:
        expected = float(cash.get("expected"))
    except (TypeError, ValueError, OverflowError):
        expected = 0.0
    if res.get("note") != "cash_release_unconfirmed" or expected <= 0 \
            or not orders or not terminals or res.get("budget_bound_breaches"):
        return {}
    if any(not str(o.get("order_id") or "") for o in orders + terminals):
        return {}
    incident = _cash_release_incident(now.date(), round_idx, cash)
    return {"version": 1, "date": str(now.date()), "status": "waiting",
            "source_round": int(round_idx), "expires_round": int(round_idx) + 1,
            "attempt_count": 0, "created_at": str(now), "last_attempt_at": None,
            "incident": incident, "baseline": cash.get("baseline"),
            "expected": cash.get("expected"), "required": cash.get("required"),
            "orders": [dict(o) for o in orders],
            "terminal_orders": [dict(t) for t in terminals],
            "spares": [dict(s) for s in (spares or [])],
            "prev_close": dict(prev_close or {}),
            "ma20": dict(ma20 or {}),
            "daily_budget": float(params.get("daily_budget") or 0),
            "single_budget": float(params.get("single_budget") or 0),
            "input_proof": input_proof, "history": []}


def _relay_for_round(relay, date, round_idx):
    relay = dict(relay or {})
    if str(relay.get("date") or "") != str(date) \
            or str(relay.get("status") or "") != "waiting" \
            or int(relay.get("version") or 0) != 1 \
            or int(relay.get("attempt_count") or 0) != 0 \
            or int(relay.get("source_round") or 0) != int(round_idx) - 1 \
            or int(relay.get("expires_round") or -1) != int(round_idx):
        return {}
    return relay


def _emit_cash_release_risk(rt, now, kind, relay, res):
    cash = (res or {}).get("cash_release") or {}
    detail = {"incident": (relay or {}).get("incident"),
              "date": str(now.date()), "source_round": (relay or {}).get("source_round"),
              "status": (relay or {}).get("status"), "note": (res or {}).get("note"),
              "available": cash.get("available"), "required": cash.get("required"),
              "expected": cash.get("expected"), "confirmed": cash.get("confirmed"),
              "buys_placed": len((res or {}).get("placed") or []),
              "message": "现金恢复只证明可用资金门槛；不代表必然发生候补买入"}
    # 审计 round 由调用处的 osc_backfill 记录为准，避免把 source_round 误写成当前轮。
    detail.pop("round", None)
    try:
        rt.risk(str(now), kind, json.dumps(detail, ensure_ascii=False, sort_keys=True), code="")
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.cash_release.risk")


def try_backfill(rt, context, now, today, round_idx) -> int:
    """补单入口：统一触发/启始/失败状态；关闭总闸时保持完全无审计的旧行为。"""
    if not bool(rt.param("osc_backfill_enabled", False)):
        return 0
    _backfill_lifecycle(rt, now, round_idx, "triggered")
    _backfill_lifecycle(rt, now, round_idx, "started")
    try:
        return _try_backfill_impl(rt, context, now, today, round_idx)
    except Exception as exc:
        rt.log(f"[OSC] 补单第{int(round_idx) + 1}轮异常（fail-closed，不阻断主循环）: {exc}")
        _backfill_lifecycle(rt, now, round_idx, "failed",
                            error="%s:%s" % (type(exc).__name__, exc))
        return 0


def _try_backfill_impl(rt, context, now, today, round_idx) -> int:
    """一轮补单：**未成交 ⇒ 撤单 ⇒ 候补复检 ⇒ 顺移**（2026-10-14）。

    返回本轮新下单腿数。全程 fail-closed：取数失败/无候补/额度不足 ⇒ 这轮不动（既不撤也不买）。
    """
    if not bool(rt.param("osc_backfill_enabled", False)):
        return 0
    try:
        if rt.kill_switch():
            rt.log("[OSC] [X] KILL_SWITCH 存在 -> 补单轮中止（不撤单、不开新仓）")
            rt.audit({"event": "osc_backfill_skip", "reason": "kill_switch",
                      "round": int(round_idx), "time": str(now)})
            return 0
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.try_backfill")  # 原静默吞点：计数化（P1-6 三批），行为等价
    try:
        if bool(rt.param("osc_coverage_gate_enabled", True)):
            _cov_bf = _coverage_snapshot(rt, context, str(today), now)
            if not _cov_bf.get("buy_side_allowed"):
                rt.log(f"[OSC] [X] 覆盖闸未通过（{_cov_bf.get('coverage_status')}）"
                       f" -> 补单轮中止（不撤单、不开新仓）")
                rt.audit({"event": "osc_backfill_skip",
                          "reason": "account_book_coverage_incomplete",
                          "coverage_status": _cov_bf.get("coverage_status"),
                          "round": int(round_idx), "time": str(now)})
                _backfill_lifecycle(rt, now, round_idx, "skipped",
                                    reason="account_book_coverage_incomplete")
                return 0
    except Exception as _e:
        rt.log(f"[OSC] 覆盖闸检查异常 -> 补单轮中止: {_e}")
        _backfill_lifecycle(rt, now, round_idx, "skipped",
                            reason="coverage_gate_error")
        return 0
    # 与首轮同一口径（候选㊸，2026-11-26）：总闸已撤时补单轮照常；
    # osc_regime_gate_enabled=1 恢复旧熔断：uni_down 下保留原挂单，不撤单、不取复检行情、不补新仓。
    if (getattr(context, "last_index_regime", None) == "uni_down"
            and _param_flag(rt, "osc_regime_gate_enabled", False)):
        rt.log("[OSC] [X] 大盘 regime=uni_down -> 补单轮中止（不撤单、不开新仓）")
        rt.audit({"event": "osc_backfill_skip", "reason": "index_regime_uni_down",
                  "regime": "uni_down", "round": int(round_idx), "time": str(now)})
        return 0
    load_day_state(rt, str(now.date()), force=True)
    if _STATE.get("board_gate_persist_failed"):
        return _backfill_gate_abort(
            rt, now, round_idx, "board_gate_persist_failed",
            "分板过滤结果此前落盘失败，当日补单闭锁（不取行情、不撤单、不开新仓）")
    if _STATE.get("board_gate_unproved"):
        return _backfill_gate_abort(
            rt, now, round_idx, "board_gate_unproved_after_reload",
            "重启读到旧版无证明或 filtering 未完成状态，补单 fail-closed（不允许 range 洗白）")
    _input_proof = _regime_input_proof(context, now)
    _prior_gate = _STATE.get("board_gate") or {}
    if _prior_gate and _prior_gate.get("input_proof") != _input_proof:
        return _backfill_gate_abort(
            rt, now, round_idx, "board_gate_input_proof_mismatch",
            "当前 regime/input_version 与已落盘证明不一致，补单保守闭锁")
    # 撤单前必须重读最新 fills：异步成交/终态可能已在上一轮之后落盘。
    # `no_open_order` 本身不是清 pending 的证据；只有这里重建后确实无剩余量才清除。
    _recon = fillbackfill.reconcile_day_state(rt.book_dir, str(now.date()))
    if _recon:
        _STATE["fills"] = _recon["fills"]
        _STATE["pending"] = _recon["pending"]
        if _recon.get("day_state") is not None:
            save_day_state(rt, str(now.date()))
    _pend = list(_STATE.get("pending") or [])
    _relay_state = dict(_STATE.get("cash_release_relay") or {})
    _relay = _relay_for_round(_relay_state, str(now.date()), round_idx) if not _pend else {}
    if not _pend and str(_relay_state.get("status") or "") == "executing":
        return _backfill_gate_abort(
            rt, now, round_idx, "cash_release_relay_execution_unknown",
            "上一轮现金恢复在 executing 后中断，委托结果未知；禁止重发候补")
    if not _pend and not _relay:
        if str(_relay_state.get("status") or "") == "waiting" \
                and int(_relay_state.get("expires_round") or 0) <= int(round_idx):
            _relay_state.update(status="expired", reason="relay_window_expired")
            _STATE["cash_release_relay"] = _relay_state
            save_day_state(rt, str(now.date()))
            _backfill_lifecycle(rt, now, round_idx, "noop",
                                reason="cash_release_relay_expired")
        else:
            _backfill_lifecycle(rt, now, round_idx, "noop", reason="no_pending")
        return 0
    if _relay and now.time() >= backfill_deadline(rt):
        _relay.update(status="expired", reason="backfill_deadline")
        _STATE["cash_release_relay"] = _relay
        save_day_state(rt, str(now.date()))
        _backfill_lifecycle(rt, now, round_idx, "noop", reason="cash_release_relay_deadline")
        return 0
    # 候补按 done_codes 与当日持久化 tombstone 剪枝；relay 只含上一轮原候选。
    _done0 = set(_STATE.get("done_codes") or ())
    _tombstones = set(_STATE.get("board_gate_blocked_codes") or ())
    _spare_source = _relay.get("spares") if _relay else _STATE.get("spares")
    _spares = [s for s in (_spare_source or [])
               if str(s.get("code")) not in _done0
               and str(s.get("code")) not in _tombstones]
    # 先持久化 filtering：若过滤完成后的保存失败，重启能看到“开始但未完成”而非首轮 initial。
    _STATE["board_gate"] = {
        "version": 2, "date": str(now.date()), "stage": "filtering",
        "round": int(round_idx), "filter_complete": False,
        "input_proof": _input_proof, "blocked_codes": sorted(_tombstones)}
    if not save_day_state(rt, str(now.date())):
        _STATE["board_gate_persist_failed"] = True
        return _backfill_gate_abort(
            rt, now, round_idx, "board_gate_persist_failed",
            "分板 filtering 状态落盘失败，本轮硬停（不取行情、不撤单、不开新仓）")
    # W45⑳：每轮复检行情前重查同一轮分板判定；缺判定只封对应候补，不回退 range。
    _gate = _board_buy_candidates(context, [s.get("code") for s in _spares], now)
    _audit_board_buy_filter(rt, context, now, "backfill", _gate, round_idx=round_idx)
    _allowed = set(_gate.get("allowed") or [])
    _round_blocked = {str(b.get("code")) for b in (_gate.get("blocked") or [])
                      if b.get("code")}
    _tombstones.update(_round_blocked)
    _spares = [s for s in _spares if str(s.get("code")) in _allowed]
    _STATE["spares"] = _spares
    _STATE["board_gate_blocked_codes"] = _tombstones
    _STATE["board_gate"] = {
        "version": 2, "date": str(now.date()), "stage": "filtered",
        "round": int(round_idx), "filter_complete": True,
        "input_proof": _input_proof, "blocked_codes": sorted(_tombstones),
        "round_blocked_codes": sorted(_round_blocked),
        "unavailable_codes": sorted(str(u.get("code")) for u in (_gate.get("unavailable") or [])
                                    if u.get("code")),
        "allowed_codes": sorted(_allowed)}
    # 本轮过滤结果与 tombstone 必须先持久化；失败不得继续行情、撤单或 BUY。
    if not save_day_state(rt, str(now.date())):
        _STATE["board_gate_persist_failed"] = True
        return _backfill_gate_abort(
            rt, now, round_idx, "board_gate_persist_failed",
            "分板过滤结果/tombstone 落盘失败，本轮硬停（不取行情、不撤单、不开新仓）")
    _STATE["board_gate_persist_failed"] = False
    _fills = _STATE.get("fills") or {}
    if not _spares and not _relay:
        rt.log(f"[OSC] 补单第{int(round_idx) + 1}轮：有 {len(_pend)} 只未成交但**候补已耗尽** "
               f"⇒ 只撤单不再开仓")
    _codes = [p["code"] for p in _pend] + [s["code"] for s in _spares]
    _pc_fallback, _ma_fallback = prescreen.split_into_prev_close_ma20(
        _STATE.get("candidates") or {})
    _pc = (dict(_relay.get("prev_close") or {}) if _relay else _pc_fallback)
    _ma = (dict(_relay.get("ma20") or {}) if _relay and _relay.get("ma20")
           else _ma_fallback)
    _quotes = fetch_current_snapshot(rt, _codes, now) if _codes else {}
    if not _quotes and _codes:
        if _relay:
            _relay.update(status="expired", reason="no_quotes", last_attempt_at=str(now))
            _STATE["cash_release_relay"] = _relay
            save_day_state(rt, str(now.date()))
        rt.log(f"[OSC] 补单第{int(round_idx) + 1}轮：取数失败 ⇒ 本轮放弃（不撤单、不开新仓）")
        rt.audit({"event": "osc_backfill_skip", "reason": "no_quotes",
                  "round": int(round_idx), "time": str(now)})
        return 0
    _v2 = str(rt.param("osc_pack_v2", "1")).strip() == "1"
    _params = {
        "single_budget": float(rt.param("osc_single_budget", 100000.0)),
        "daily_budget": float(rt.param("osc_daily_budget", 400000.0 if _v2 else 200000.0)),
        "cash_headroom": float(rt.param("osc_cash_headroom", 0.95)),
        "order_poll_rounds": int(rt.param("osc_order_poll_rounds", 3)),
        "order_poll_sleep_sec": float(rt.param("osc_order_poll_sleep_sec", 2.0)),
        "cash_release_poll_rounds": int(rt.param("osc_cash_release_poll_rounds", 3)),
        "cash_release_poll_sleep_sec": float(rt.param("osc_cash_release_poll_sleep_sec", 2.0)),
    }
    _cash_notice = None
    if _relay:
        # 崩溃闭环防线：磁盘 executing 永不再作为重发授权；仅本地 waiting 副本进函数。
        _attempt = dict(_relay, status="waiting", attempt_count=0)
        _executing = dict(_relay, status="executing", attempt_count=1,
                          last_attempt_at=str(now))
        _STATE["cash_release_relay"] = _executing
        if not save_day_state(rt, str(now.date())):
            return _backfill_gate_abort(
                rt, now, round_idx, "cash_release_relay_persist_failed",
                "恢复 executing 未能落盘，禁止调用现金恢复 BUY")
        _res = backfill.resume_cash_release_exec(
            rt.gateway(context), str(now.date()), _fills, _attempt, _spares, _pc, _quotes,
            positions=None, params=_params, dry_run=False,
            sleep_fn=_time.sleep, log=print, book_dir=rt.book_dir, ma20=_ma)
        _history = list(_relay.get("history") or [])
        _history.append({"time": str(now), "round": int(round_idx),
                         "confirmed": (_res.get("cash_release") or {}).get("confirmed"),
                         "available": (_res.get("cash_release") or {}).get("available"),
                         "required": (_res.get("cash_release") or {}).get("required"),
                         "placed": len(_res.get("placed") or []), "note": _res.get("note")})
        _relay = dict(_relay, status=("done" if (_res.get("cash_release") or {}).get("confirmed")
                                      else "expired"),
                      reason=_res.get("note"), attempt_count=1, last_attempt_at=str(now),
                      history=_history[-4:])
        _STATE["cash_release_relay"] = _relay
        _cash_notice = _relay
    else:
        # 执行异常交外层统一写 failed；外层仍按原行为吞回主循环，且不下新 BUY。
        _res = backfill.run_backfill_exec(
            rt.gateway(context), str(now.date()), _fills, _pend, _spares, _pc, _quotes,
            positions=None, params=_params, dry_run=False,
            sleep_fn=_time.sleep, log=print, book_dir=rt.book_dir, ma20=_ma)
        _new_relay = _build_cash_release_relay(
            now, round_idx, _res, _spares, _pc, _params, _input_proof, ma20=_ma)
        if _new_relay:
            _STATE["cash_release_relay"] = _new_relay
            _cash_notice = _new_relay
        elif _res.get("note") == "cash_release_unconfirmed":
            _cash_notice = {"incident": _cash_release_incident(
                now.date(), round_idx, _res.get("cash_release") or {}),
                "source_round": int(round_idx), "status": "unconfirmed"}

    _cr = _res.get("cancel") or {}
    _placed = _res.get("placed") or []
    rt.log("[OSC] 补单第%d轮: 撤单确认 %d / 未确认 %d / 失败 %d · 释放额度 %s · "
           "顺移下单 %d 只 · 跳过 %s" % (
               int(round_idx) + 1, len(_cr.get("released") or []),
               len(_cr.get("unconfirmed") or []), len(_cr.get("failed") or []),
               _res.get("cash_budget"), len(_placed),
               ",".join("%s:%s" % (s["code"], s["reason"]) for s in
                        (_res.get("skipped") or [])[:6]) or "-"))
    rt.audit({"event": "osc_backfill", "date": str(now.date()), "round": int(round_idx),
              "released": _cr.get("released"), "unconfirmed": _cr.get("unconfirmed"),
              "failed": _cr.get("failed"), "cash_budget": _res.get("cash_budget"),
              "cash_release": _res.get("cash_release") or {},
              "cash_release_relay": {"status": (_STATE.get("cash_release_relay") or {}).get("status"),
                                     "incident": (_STATE.get("cash_release_relay") or {}).get("incident"),
                                     "resumed": bool((_res.get("relay") or {}).get("resumed"))},
              "placed": [{"code": p["code"], "qty": p["qty"], "status": p["status"]}
                         for p in _placed],
              "skipped": _res.get("skipped"), "note": _res.get("note"),
              "time": str(now)})

    # 先把逐委托 terminal/race 写回 fills，再合并本轮 summary；绝不按 code 批量释放。
    _terminal_orders = list(_cr.get("terminal_orders") or [])
    if not _terminal_orders:                  # 兼容旧注入结果；真实执行器始终给 terminal_orders
        for _code in (_cr.get("released") or []):
            _matches = [p for p in _pend if str(p.get("code")) == str(_code)]
            if len(_matches) == 1:
                _terminal_orders.append({
                    "code": _code, "order_id": _matches[0].get("order_id"),
                    "qty_placed": _matches[0].get("qty_placed"), "raw_status": 5,
                    "status": "cancelled"})
    for _t in _terminal_orders:
        _code = str(_t.get("code") or "")
        _oid = str(_t.get("order_id") or "")
        try:
            if int(_t.get("raw_status") or 0) == 5:
                fillbackfill.apply_cancelled(rt.book_dir, str(now.date()), _code,
                                             _oid, log=print)
            else:
                fillbackfill.apply_reject(rt.book_dir, {
                    "time": str(now), "code": _code, "side": "BUY",
                    "qty": int(_t.get("qty_placed") or _t.get("filled_qty") or 0),
                    "order_id": _oid, "status": int(_t.get("raw_status") or 0),
                    "rej_detail": _t.get("message") or ""}, log=print)
        except Exception as _ce:
            rt.log(f"[OSC] ⚠️ terminal 留痕失败 {_code}/{_oid}（不阻断）: {_ce}")
    for _f in (_cr.get("filled") or []):
        try:
            fillbackfill.apply_race_fill(
                rt.book_dir, str(now.date()), _f.get("code"), _f.get("qty"),
                price=_f.get("price"), order_id=_f.get("order_id") or "", log=print)
        except Exception as _fe:
            rt.log(f"[OSC] ⚠️ 竞态成交留痕失败 {_f.get('code')}（不阻断）: {_fe}")

    # ── 留痕 + 入账（2026-10-16 生产施工）────────────────────────────────
    # ① 本轮结果并入 fills_{date}.json：buys 带 round/shift_from，撤单明细进 backfill_rounds；
    # ② 顺移买入**并入持仓账本**——不并的话，顺移买到的票 14:50 止损/次日早盘冲高卖
    #    根本看不见（卖侧真源 = positions.json）⇒ 孤儿持仓。纪律与首轮一致：
    #    「挂单即入账 + 每次卖前按账户夹紧」（executor.reconcile_book）。
    _shift_from = ([str(o.get("code")) for o in (_relay.get("orders") or []) if o.get("code")]
                   if (_res.get("relay") or {}).get("resumed")
                   else list(_cr.get("released") or []))
    _gap_of = {str(s.get("code")): s.get("gap") for s in _spares}
    _recs = None
    try:
        _recs = executor.merge_backfill_fills(
            rt.book_dir, str(now.date()), int(round_idx) + 1, _res,
            placed=[dict(p, gap=_gap_of.get(str(p.get("code")))) for p in _placed],
            shift_from=_shift_from, log=print)
    except Exception as _e:
        rt.log(f"[OSC] ⚠️ 补单轮 fills 留痕失败（不阻断）: {_e}")
    if _recs:
        try:
            _pc_all, _ma_all = ((_pc, {}) if (_res.get("relay") or {}).get("resumed") else
                                prescreen.split_into_prev_close_ma20(
                                    _STATE.get("candidates") or {}))
            _picks_like = [{"code": str(s.get("code")), "board": s.get("board", "")}
                           for s in _spares]
            executor.register_buys_to_book(rt.book_dir, str(now.date()), _recs,
                                           _picks_like, _pc_all, _ma_all, print)
        except Exception as _e:
            rt.log(f"[OSC] ⚠️ 顺移买入入账失败（不阻断；卖前对账会夹紧）: {_e}")

    # pending 以合并后的最新 fills 重建；同 code 多单只按各自 qty_remaining 存活。
    _done = set(_STATE.get("done_codes") or ())
    for p in _placed:
        _done.add(str(p["code"]))
    _recon_after = fillbackfill.reconcile_day_state(rt.book_dir, str(now.date()))
    if _recon_after:
        _STATE["fills"] = _recon_after["fills"]
        _STATE["pending"] = _recon_after["pending"]
    else:
        # 无 fills 文件的旧注入测试/异常路径仅作兼容兜底，生产正常不会走这里。
        _released = set(_cr.get("released") or [])
        for _f in (_cr.get("filled") or []):
            if _f.get("code"):
                _released.add(_f["code"])
        _next_pend = [p for p in _pend if p["code"] not in _released]
        for p in _placed:
            if p.get("qty_remaining") and p.get("status") not in (
                    "filled", "rejected", "expired", "cancelled"):
                _next_pend.append({"code": p["code"], "order_id": p.get("order_id"),
                                   "gap": None, "price": float(p.get("price") or 0),
                                   "qty_placed": int(p.get("qty") or 0),
                                   "filled_qty": int(p.get("filled_qty") or 0),
                                   "qty_remaining": int(p.get("qty_remaining") or 0),
                                   "ref_price": float(p.get("filled_price")
                                                      or p.get("price") or 0)})
        _STATE["pending"] = _next_pend
    _STATE["done_codes"] = _done
    _state_saved = bool(save_day_state(rt, str(now.date())))
    _backfill_lifecycle(
        rt, now, round_idx, "completed", placed_count=len(_placed),
        released_count=len(_cr.get("released") or []),
        unconfirmed_count=len(_cr.get("unconfirmed") or []),
        failed_count=len(_cr.get("failed") or []),
        pending_after=len(_STATE.get("pending") or []),
        cash_release_relay_status=(_STATE.get("cash_release_relay") or {}).get("status"),
        note=_res.get("note") or "", state_saved=_state_saved)
    if _cash_notice:
        if not _state_saved:
            try:
                rt.risk(str(now), "osc_cash_release_relay_persist_failed",
                        json.dumps({"incident": _cash_notice.get("incident"),
                                    "date": str(now.date()), "state_saved": False},
                                   ensure_ascii=False, sort_keys=True), code="")
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.cash_release.persist")
        elif (_res.get("relay") or {}).get("resumed") \
                and (_res.get("cash_release") or {}).get("confirmed"):
            _emit_cash_release_risk(rt, now, "osc_cash_release_recovered", _cash_notice, _res)
        elif _res.get("note") == "cash_release_unconfirmed":
            _emit_cash_release_risk(rt, now, "osc_cash_release_unconfirmed", _cash_notice, _res)
    return len(_placed)


def _coverage_exemptions(rt):
    try:
        return account_coverage.normalize_exemptions(
            rt.param("osc_coverage_exemptions", None))
    except Exception:
        return {}


def _coverage_snapshot(rt, context, today, now):
    """账户—账本统一覆盖口径；异常时 fail-closed（禁止新 BUY，不跳过账本已知卖侧）。"""
    try:
        gw = rt.gateway(context)
        book = executor.load_book(rt.book_dir)
        if not hasattr(gw, "get_positions_snapshot"):
            # 兼容旧测试/旧网关：无显式快照接口时不臆测不一致，保留账本已知仓业务；
            # 生产 OscGateway 始终提供 get_positions_snapshot，走下方严格覆盖闸。
            return {"coverage_status": "legacy_gateway_no_snapshot_interface",
                    "buy_side_allowed": True,
                    "covered_sell_codes": sorted((book.get("open") or {}).keys()),
                    "account_only": [], "book_only": [], "quantity_mismatch": {},
                    "unclassified_account_positions": [], "exempted_codes": [],
                    "alerts": []}
        snap = gw.get_positions_snapshot()
        evidence = account_coverage.collect_osc_evidence(rt.book_dir, str(today))
        # 当日已知终态时间（BUY/SELL 终态留痕），用于快照新旧核验
        latest_terminal = None
        try:
            for fn in (f"sells_morning_{today}.json", f"sells_close_{today}.json",
                       f"fills_{today}.json"):
                fp = os.path.join(str(rt.book_dir), fn)
                if not os.path.exists(fp):
                    continue
                with open(fp, encoding="utf-8") as fh:
                    payload = json.load(fh)
                for row in (payload.get("buys") or payload.get("sells") or []):
                    if not isinstance(row, dict):
                        continue
                    if str(row.get("status") or "") not in (
                            "filled", "filled_by_event", "cancelled", "rejected",
                            "expired", "error"):
                        continue
                    ts = (row.get("expire_confirmed_at") or row.get("cancel_confirmed_at")
                          or row.get("fill_confirmed_at") or row.get("finished_at")
                          or row.get("updated_at"))
                    if ts and (latest_terminal is None or str(ts) > str(latest_terminal)):
                        latest_terminal = str(ts)
        except Exception:
            latest_terminal = None
        res = account_coverage.evaluate_account_book_coverage(
            snap.get("positions") or {},
            book,
            evidence=evidence,
            exemptions=_coverage_exemptions(rt),
            snapshot_at=snap.get("snapshot_at"),
            latest_order_terminal_at=latest_terminal,
            today=str(today),
            snapshot_ok=bool(snap.get("ok")),
            snapshot_error=str(snap.get("error") or ""),
        )
        try:
            rt.audit({"event": "osc_account_book_coverage", "date": str(today),
                      "time": str(now), "coverage_status": res.get("coverage_status"),
                      "buy_side_allowed": res.get("buy_side_allowed"),
                      "account_only": res.get("account_only"),
                      "book_only": res.get("book_only"),
                      "quantity_mismatch": res.get("quantity_mismatch"),
                      "unclassified_account_positions":
                          res.get("unclassified_account_positions"),
                      "covered_sell_codes": res.get("covered_sell_codes"),
                      "exempted_codes": res.get("exempted_codes"),
                      "alerts": res.get("alerts")})
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.coverage.audit")
        return res
    except Exception as exc:
        book_codes = []
        try:
            book_codes = sorted((executor.load_book(rt.book_dir).get("open") or {}))
        except Exception:
            pass
        return {
            "coverage_status": "coverage_error", "buy_side_allowed": False,
            "covered_sell_codes": book_codes, "account_only": [], "book_only": [],
            "quantity_mismatch": {}, "unclassified_account_positions": [],
            "exempted_codes": [], "alerts": [{"severity": "P0", "kind": "coverage_error",
                                              "message": str(exc)[:200]}],
        }


def sell_codes(rt, coverage=None) -> list:
    """当前超跌跳空确认账本在持仓的 6 位码列表（空=无需卖侧检查）。"""
    try:
        if isinstance(coverage, dict) and "covered_sell_codes" in coverage:
            return sorted(str(c) for c in (coverage.get("covered_sell_codes") or []))
        _book = rt.book_dir
        return sorted((executor.load_book(_book).get("open") or {}).keys())
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.sell_codes")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return []


def latest_close_from_df(df, codes, now):
    """GM history(df=True) → {code: 当日最新一根 bar 的 close}。防御式。"""
    out = {}
    if df is None or len(df) == 0:
        return out
    try:
        df = df.copy()
        df["_code"] = df["symbol"].astype(str).str.split(".").str[-1]
        df = df.sort_values("eob")
        for c in codes:
            _row = df[df["_code"] == c]
            if _row.empty:
                continue
            _r = _row.iloc[-1]
            try:
                close = float(_r.get("close") or 0)
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.latest_close_from_df")  # 原静默吞点：计数化（P1-6 三批），行为等价
                continue
            if close > 0:
                out[c] = close
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.latest_close_from_df")  # 原静默吞点：计数化（P1-6 三批），行为等价
    return out



def sell_time(rt):
    """卖侧检查时点（dtime）。"""
    _hhmm = int(rt.param("osc_sell_time_hhmm", 1450))
    return dtime(_hhmm // 100, _hhmm % 100)


# ── P1-7（2026-10-26）：卖侧每日一次标记「成功才置位」──────────────────────
# 缺陷原型（10-26 性能审计 H7）：标记原先在钩子执行**前置位**
# （`_STATE["sell"] = True` 先于 try_sell）——钩子一抛异常，卖侧**当日永久缺席**
# （与历史「14:55 尾盘归位未执行」事故同型；卖侧是风控腿，缺席 = 止损/到期不执行）。
# 现改为：执行成功才置位；抛异常 ⇒ 不置位 + 计一次重试，下一根 60s bar 再试；
# **重试上限 + 最晚时限双保险**防死循环；耗尽 ⇒ 置位放弃 + risk 告警（让 watcher 推出去）。
SELL_RETRY_MAX = 3          # 14:50 卖侧：首次失败后的最大重试次数（60s bar ⇒ ~3 分钟内耗尽）


def sell_retry_deadline(rt):
    """卖侧重试最晚时限（过了不再重试；默认 14:58，给 14:50 首试留 ~8 分钟窗）。

    注意：首试**不受此时限限制**（14:59 才启动的进程也该卖一次）；时限只闸重试。
    """
    try:
        v = int(rt.param("osc_sell_retry_deadline_hhmm", 1458))
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.hooks.sell_retry_deadline")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return dtime(14, 58)
    return dtime(v // 100, v % 100)


def try_sell(rt, context, now, today) -> int:
    """14:50 超跌跳空确认卖侧（每日一次）：SL5只深 close 止损 + 到期平仓。返回已下单腿数。

    P1-7（2026-10-26）：取数/执行失败**记证后 re-raise** 给 on_bar——由它回滚每日标记
    并在下一根 bar 重试（原 fail-closed「一次失败当日不卖」= 卖侧当日永久缺席）。
    正常路径（含「无持仓」「无价格」）依旧返回 int，不抛。
    """
    _exec = executor
    _reconcile_book(rt, context)                 # ⚠️ 必须先对账（同上）
    _cov_res = _coverage_snapshot(rt, context, str(today), now)
    _sell_scope = list(_cov_res.get("covered_sell_codes") or [])
    _codes = sell_codes(rt, coverage=_cov_res)
    if not _codes:
        rt.log("[OSC] 14:50 卖侧: 账本无持仓，跳过")
        return 0
    rt.log(f"[OSC] 14:50 卖侧: 持仓 {len(_codes)} 只 → {_codes}")
    _syms = [rt.code_to_gm(c) for c in _codes]
    _start = now.strftime("%Y-%m-%d 09:25:00")
    _end = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _df = rt.sdk_call("osc_sell_bars", partial(
            rt.gm.history, symbol=_syms, frequency="60s", start_time=_start, end_time=_end,
            fields="symbol,eob,close", adjust=rt.gm.ADJUST_PREV, df=True))
    except Exception as _e:
        rt.log(f"[OSC] 卖侧现价取数失败（本次放弃，下一根 bar 重试）: {_e}")
        rt.audit({"event": "osc_sell_fetch_fail", "error": str(_e)[:200], "time": str(now)})
        raise
    _prices = latest_close_from_df(_df, _codes, now)
    if not _prices:
        rt.audit({"event": "osc_sell_skip", "reason": "no_prices", "time": str(now)})
        return 0
    _book = rt.book_dir
    # ㉘（2026-11-13）：注入交易日历——days_held 由「入场日+交易日历」推导，
    # 自愈计数器跨周末/漏跑/回退滞后（688652 满5日漏卖红线）；取数失败退化为旧行为。
    _trading_days = None
    try:
        _td_start = (now - _dt.timedelta(days=45)).strftime("%Y-%m-%d 00:00:00")
        _td_end = now.strftime("%Y-%m-%d 15:30:00")
        _td_df = rt.sdk_call("osc_trading_days", partial(
            rt.gm.history, symbol="SHSE.000001", frequency="1d",
            start_time=_td_start, end_time=_td_end,
            # `_GmPrimitives` 只暴露 ADJUST_PREV（ADJUST_NONE 不在类体，直接引用会
            # AttributeError——2026-11-16 生产首日即因此退化为计数器）。日历只消费
            # eob 日期，复权方式不影响日期序列，故用 ADJUST_PREV。
            fields="symbol,eob", adjust=rt.gm.ADJUST_PREV, df=True))
        if _td_df is not None and len(_td_df):
            _trading_days = sorted({str(x)[:10] for x in _td_df["eob"]})
            if str(today) not in _trading_days:
                _trading_days.append(str(today))   # 当日正在运行，必为交易日
    except Exception as _e:
        rt.log(f"[OSC] 交易日历取数失败（days_held 退化为计数器推进）: {_e}")
        _trading_days = None
    _params = {
        "hold_days": int(rt.param("osc_hold_days", 5)),
        "stop_pct": float(rt.param("osc_stop_pct", 0.05)),
        "stop_deep_dev20": float(rt.param("osc_stop_deep_dev20", -0.07)),
        # Tcombo 温度分层出场（弱势 3日/-3%普适止损，随 osc_pack_v2 总开关）
        "tcombo": str(rt.param("osc_pack_v2", "1")).strip() == "1",
        "order_poll_rounds": int(rt.param("osc_order_poll_rounds", 3)),
        "order_poll_sleep_sec": float(rt.param("osc_order_poll_sleep_sec", 2.0)),
    }
    try:
        _res = executor.run_sell_exec(rt.gateway(context), str(today), _prices,
                                  book_dir=_book, params=_params, dry_run=False, log=print,
                                  trading_days=_trading_days,
                                  sell_scope_codes=_sell_scope)
        _sm = (_res or {}).get("summary") or {}
        rt.audit({"event": "osc_sell_exec", "date": str(today),
                      "sells": _sm.get("sells_placed"), "stops": _sm.get("stop_count"),
                      "expired": _sm.get("expired_count"),
                      "open_before": _sm.get("open_before"),
                      "open_after": _sm.get("open_after"),
                      "open_after_decision": _sm.get("open_after_decision"),
                      "open_confirmed": _sm.get("open_confirmed"),
                      "open_confirmed_at": _sm.get("open_confirmed_at"),
                      "open_after_scope": _sm.get("open_after_scope"),
                      "rejected": _sm.get("rejected_count")})
        rt.log(_console_sell_summary("14:50 卖侧", _sm))
        return int(_sm.get("sells_placed") or 0)
    except Exception as _e:
        rt.log(f"[OSC] 卖侧执行失败（本次放弃，下一根 bar 重试）: {_e}")
        try:
            rt.risk(str(now), "osc_sell_error", f"超跌跳空确认卖侧异常: {str(_e)[:200]}", code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.try_sell")  # 原静默吞点：计数化（P1-6 三批），行为等价
        raise


def morning_high_from_df(df, codes, now):
    """GM history(df=True) → {code: 早盘(09:30~当前)最高价}。防御式，取 high 列最大值。"""
    out = {}
    if df is None or len(df) == 0:
        return out
    try:
        df = df.copy()
        df["_code"] = df["symbol"].astype(str).str.split(".").str[-1]
        for c in codes:
            _row = df[df["_code"] == c]
            if _row.empty:
                continue
            try:
                hi = float(_row["high"].max())
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.morning_high_from_df")  # 原静默吞点：计数化（P1-6 三批），行为等价
                continue
            if hi > 0:
                out[c] = hi
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.morning_high_from_df")  # 原静默吞点：计数化（P1-6 三批），行为等价
    return out


def morning_sell_time(rt):
    """早盘冲高卖检查时点（dtime）。"""
    _hhmm = int(rt.param("osc_morning_sell_time_hhmm", 1000))
    return dtime(_hhmm // 100, _hhmm % 100)


MORNING_SELL_RETRY_MAX = 3      # P1-7：早盘冲高卖首次失败后的最大重试次数


def morning_sell_retry_deadline(rt):
    """早盘冲高卖重试最晚时限（默认 10:30；「早盘冲高」语义只适用于上午，防全天死循环）。

    与卖侧同款：首试不受时限限制，时限只闸重试。
    """
    try:
        v = int(rt.param("osc_morning_sell_retry_deadline_hhmm", 1030))
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.hooks.morning_sell_retry_deadline")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return dtime(10, 30)
    return dtime(v // 100, v % 100)


# ── 预挂目标限价 · S0 影子探测（2026-10-19，只记录不下单）────────────────
# 设计：doc/research/2026-10-19_预挂目标限价_paper实验设计.md §六 S0
# 开关默认关；开启后 09:31 写计划、10:00 用 60s 棒回填触及/参照价，不碰任何委托。
def preplace_probe_enabled(rt) -> bool:
    try:
        return bool(rt.param("osc_preplace_probe_enabled", False))
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.preplace_probe_enabled")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return False


def probe_preplace_plan(rt, now, today, context=None) -> int:
    """09:31：把当日 D+1 持仓的目标限价落盘（时间戳证明"盘前已知"）。"""
    if not preplace_probe_enabled(rt):
        return 0
    try:
        _book = executor.load_book(rt.book_dir)
        _open = _book.get("open") or {}
        if context is not None:
            _cov_res = _coverage_snapshot(rt, context, str(today), now)
            _allowed = set(_cov_res.get("covered_sell_codes") or [])
            _open = {c: v for c, v in _open.items() if c in _allowed}
        _target = float(rt.param("osc_pop_target_pct", 0.03))
        _rows = preplace_probe.build_plan(_open, today,
                                          target_pct=_target)
        preplace_probe.write(rt.book_dir, today, "plan", _rows, _target)
        rt.audit({"event": "osc_preplace_probe_plan", "date": str(today),
                  "n": len(_rows), "codes": [r["code"] for r in _rows],
                  "time": str(now)})
        if _rows:
            rt.log("[OSC] 预挂探测(计划): %s" % " · ".join(
                "%s@%.2f" % (r["code"], r["limit_px"]) for r in _rows))
        return len(_rows)
    except Exception as _e:
        rt.log(f"[OSC] 预挂探测(计划)失败（不影响主循环）: {_e}")
        return 0


def probe_preplace_final(rt, context, now, today) -> int:
    """10:00：只用 60s 行情回填——触及时点 / 10:00 参照价 / 保守成交口径。"""
    if not preplace_probe_enabled(rt):
        return 0
    try:
        _target = float(rt.param("osc_pop_target_pct", 0.03))
        _payload = preplace_probe.read(rt.book_dir, today) or {}
        _rows = _payload.get("rows") if _payload.get("phase") == "plan" else None
        if not _rows:                      # 进程在 09:31 之后才启动：重建计划（无前视）
            _book = executor.load_book(rt.book_dir)
            _open = _book.get("open") or {}
            _cov_res = _coverage_snapshot(rt, context, str(today), now)
            _allowed = set(_cov_res.get("covered_sell_codes") or [])
            _open = {c: v for c, v in _open.items() if c in _allowed}
            _rows = preplace_probe.build_plan(_open, today, target_pct=_target)
        if not _rows:
            preplace_probe.write(rt.book_dir, today, "final", [], _target,
                                 extra={"note": "no_d1_positions"})
            return 0
        _codes = [r["code"] for r in _rows]
        _syms = [rt.code_to_gm(c) for c in _codes]
        _start = now.strftime("%Y-%m-%d 09:25:00")
        _end = now.strftime("%Y-%m-%d %H:%M:%S")
        _df = rt.sdk_call("osc_preplace_probe_bars", partial(
            rt.gm.history, symbol=_syms, frequency="60s", start_time=_start, end_time=_end,
            fields="symbol,eob,high,low,close", adjust=rt.gm.ADJUST_PREV, df=True))
        _cut = _dt.datetime.combine(now.date(), morning_sell_time(rt))
        _enriched = preplace_probe.enrich(_rows, _df, cutoff=_cut)
        preplace_probe.write(rt.book_dir, today, "final", _enriched, _target,
                             extra={"cutoff": _cut.strftime("%Y-%m-%d %H:%M:%S")})
        rt.audit({"event": "osc_preplace_probe_final", "date": str(today),
                  "n": len(_enriched),
                  "touched": sum(1 for r in _enriched if r.get("touch_time")),
                  "conservative": sum(1 for r in _enriched if r.get("conservative_fill")),
                  "time": str(now)})
        rt.log("[OSC] 预挂探测(完成): " + " · ".join(
            "%s 目标%.2f 触及=%s 10:00=%.2f" %
            (r["code"], r["limit_px"], r.get("touch_time") or "否",
             r.get("px_10am_ref") or 0) for r in _enriched))
        return len(_enriched)
    except Exception as _e:
        rt.log(f"[OSC] 预挂探测(完成)失败（不影响主循环）: {_e}")
        try:
            rt.audit({"event": "osc_preplace_probe_fail", "error": str(_e)[:200],
                      "time": str(now)})
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.probe_preplace_final")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return 0


def _reconcile_book(rt, context) -> None:
    """卖前先把账本按**账户实际持仓**夹紧（挂单未成交/部分成交都会让账本虚高）。

    见 `executor.reconcile_book` 的说明 —— 上线首日实测出现过「账本 5 只 / 账户 3 只」。
    """
    try:
        _gw = rt.gateway(context)
        if hasattr(_gw, "get_positions_snapshot"):
            snap = _gw.get_positions_snapshot()
            if not snap.get("ok"):
                rt.log(f"[OSC] 账本对账跳过：账户快照不可用（不按空仓删账本）: {snap.get('error')}")
                return
            _positions = snap.get("positions") or {}
        else:
            _positions = _gw.get_positions() or {}
        _acct = {str(c).split(".")[-1]: int((v or {}).get("qty") or 0)
                 for c, v in _positions.items()}
        _n = executor.reconcile_book(rt.book_dir, _acct)
        if _n:
            rt.log(f"[OSC] 账本对账: 按账户夹紧/剔除 {_n} 笔（挂单未成交 or 部分成交）")
    except Exception as _e:
        rt.log(f"[OSC] 账本对账失败（不阻断本次卖出）: {_e}")


def try_morning_sell(rt, context, now, today) -> int:
    """10:00 早盘卖；卖前基线只用于构造恢复目标，绝不虚增买侧预算。"""
    _exec = executor
    _cash = dict(_STATE.get("morning_cash") or {})
    if _cash.get("execution_started") and not _STATE.get("morning"):
        # 已进入过执行器，重发卖单可能重复减仓；由 on_bar 转为当日闭锁。
        raise RuntimeError("morning_sell_execution_already_started")
    _reconcile_book(rt, context)                 # ⚠️ 必须先对账：挂单未成交会让账本虚高
    _cov_res = _coverage_snapshot(rt, context, str(today), now)
    _sell_scope = list(_cov_res.get("covered_sell_codes") or [])
    if not _cash.get("baseline_captured"):
        _cash = {"version": 1, "date": str(today),
                 "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                 "baseline_captured": True, "baseline_available": None,
                 "execution_started": False, "confirmed_net_proceeds": 0.0,
                 "target_available": None, "awaiting_codes": [], "terminal_codes": []}
        try:
            _snap = executor._read_available_cash(rt.gateway(context))
            _cash["baseline_available"] = float(_snap["available"])
            _cash["baseline_source"] = _snap.get("source")
        except Exception as _e:
            # 读取失败不是 0；保留 None，后续有成交但没有合法基线时买侧闭锁。
            _cash["baseline_read_error"] = "%s:%s" % (type(_e).__name__, str(_e)[:160])
        _STATE["morning_cash"] = _cash
        _STATE["cash_before_morning_sell"] = _cash.get("baseline_available")
        save_day_state(rt, str(today))
    _book = rt.book_dir
    _params = {
        "pop_target_pct": float(rt.param("osc_pop_target_pct", 0.03)),
        # 2026-12-20 owner 直投生产：早盘 pop 目标三档统一下调至 -0.5%
        "pop_target_weak": float(rt.param("osc_pop_target_weak",
                                          executor.DEFAULTS["pop_target_weak"])),
        "pop_target_mid": float(rt.param("osc_pop_target_mid",
                                         executor.DEFAULTS["pop_target_mid"])),
        "pop_target_hot": float(rt.param("osc_pop_target_hot",
                                         executor.DEFAULTS["pop_target_hot"])),
        "tcombo": str(rt.param("osc_pack_v2", "1")).strip() == "1",
        "order_poll_rounds": int(rt.param("osc_order_poll_rounds", 3)),
        "order_poll_sleep_sec": float(rt.param("osc_order_poll_sleep_sec", 2.0)),
    }
    _codes = sell_codes(rt, coverage=_cov_res)
    if not _codes:
        _open_pos = dict((executor.load_book(_book).get("open") or {}))
        _res = executor._finish_sell(
            str(today), "live", now.strftime("%Y-%m-%d %H:%M:%S"), [], _open_pos,
            "no_d1_positions", "morning", _book, {**executor.DEFAULTS, **_params})
        _sm = _res.get("summary") or {}
        rt.audit({"event": "osc_morning_sell_exec", "date": str(today),
                  "sells": 0, "pops": 0, "open_before": _sm.get("open_before"),
                      "open_after": _sm.get("open_after"),
                      "open_after_decision": _sm.get("open_after_decision"),
                      "open_confirmed": _sm.get("open_confirmed"),
                      "open_confirmed_at": _sm.get("open_confirmed_at"),
                      "open_after_scope": _sm.get("open_after_scope"),
                  "rejected": 0, "note": "no_d1_positions"})
        rt.log("[OSC] 10:00 早盘冲高卖: 无 D+1 持仓，已落 no_d1_positions 标准产物")
        return 0
    rt.log(f"[OSC] 10:00 早盘冲高卖: 持仓 {len(_codes)} 只 → {_codes}")
    _syms = [rt.code_to_gm(c) for c in _codes]
    _start = now.strftime("%Y-%m-%d 09:25:00")
    _end = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _df = rt.sdk_call("osc_morning_high_bars", partial(
            rt.gm.history, symbol=_syms, frequency="1800s", start_time=_start, end_time=_end,
            fields="symbol,eob,high", adjust=rt.gm.ADJUST_PREV, df=True))
    except Exception as _e:
        # 尚未进入执行器，保留原取数失败重试语义；首次基线不随重试改写。
        rt.log(f"[OSC] 早盘最高价取数失败（本次放弃，下一根 bar 重试）: {_e}")
        rt.audit({"event": "osc_morning_sell_fetch_fail", "error": str(_e)[:200], "time": str(now)})
        raise
    _highs = morning_high_from_df(_df, _codes, now)
    if not _highs:
        rt.audit({"event": "osc_morning_sell_skip", "reason": "no_highs", "time": str(now)})
        return 0
    _cash = dict(_STATE.get("morning_cash") or {})
    _cash.update(execution_started=True,
                 execution_started_at=now.strftime("%Y-%m-%d %H:%M:%S"))
    _STATE["morning_cash"] = _cash
    if not save_day_state(rt, str(today)):
        raise RuntimeError("morning_sell_execution_started_persist_failed")
    try:
        _res = executor.run_morning_sell_exec(
            rt.gateway(context), str(today), _highs, book_dir=_book,
            params=_params, dry_run=False, log=print,
            sell_scope_codes=_sell_scope)
        _sm = (_res or {}).get("summary") or {}
        try:
            _synced = fillbackfill.sync_morning_cash_state(rt.book_dir, str(today))
            if isinstance(_synced, dict):
                _STATE["morning_cash"] = dict(_synced)
        except Exception as _e:
            # 同步失败不得虚构回款；接力会再次从卖单留痕重算。
            rt.log(f"[OSC] ⚠️ 早盘现金目标同步失败（等待接力重算）: {_e}")
        _cash = dict(_STATE.get("morning_cash") or {})
        _cash["executor_returned"] = True
        _STATE["morning_cash"] = _cash
        _STATE["morning_sell_proceeds"] = float(
            _cash.get("confirmed_net_proceeds") or 0.0)
        _STATE["cash_before_morning_sell"] = _cash.get("baseline_available")
        _proceeds = float(_cash.get("confirmed_net_proceeds") or 0.0)
        _target = _cash.get("target_available")
        if _proceeds > 0:
            rt.log(f"[OSC] 早盘卖已确认净回款 {_proceeds:.0f}"
                   + (f" → 真实现金恢复目标 {float(_target):.0f}（不直接计入预算）"
                      if _target is not None else "（无合法卖前基线，不设目标）"))
        if not save_day_state(rt, str(today)):
            raise RuntimeError("morning_sell_result_persist_failed")
        rt.audit({"event": "osc_morning_sell_exec", "date": str(today),
                      "sells": _sm.get("sells_placed"), "pops": _sm.get("pop_count"),
                      "open_before": _sm.get("open_before"),
                      "open_after": _sm.get("open_after"),
                      "open_after_decision": _sm.get("open_after_decision"),
                      "open_confirmed": _sm.get("open_confirmed"),
                      "open_confirmed_at": _sm.get("open_confirmed_at"),
                      "open_after_scope": _sm.get("open_after_scope"),
                      "rejected": _sm.get("rejected_count"),
                      "confirmed_net_proceeds": _proceeds,
                      "cash_target": _target,
                      "awaiting_codes": _cash.get("awaiting_codes") or []})
        rt.log(_console_sell_summary("10:00 早盘冲高卖", _sm))
        return int(_sm.get("sells_placed") or 0)
    except Exception as _e:
        rt.log(f"[OSC] 早盘冲高卖执行异常: {_e}；若已发委托，下一根 bar 将闭锁防重")
        try:
            rt.risk(str(now), "osc_morning_sell_error",
                    f"超跌跳空确认早盘卖侧异常: {str(_e)[:200]}", code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.try_morning_sell")
        raise

# ── H6 峰后降温影子：早盘卖后、买前；只读行情/持仓，绝不进入委托链 ──────────
def _h6_morning_shadow_status() -> str:
    cash = _STATE.get("morning_cash") or {}
    explicit = str(cash.get("shadow_status") or "")
    if explicit in ("pending", "completed", "unknown", "gaveup"):
        return explicit
    if not _STATE.get("morning"):
        return "pending"
    if cash.get("execution_started") and (
            not cash.get("executor_returned") or not cash.get("synced_at")):
        return "unknown"
    return "completed"


def run_h6_postpeak_shadow(rt, context, now, today) -> dict:
    """生产旁路适配器；所有外部能力经 rt 注入，所有产物由 H6 写入影子目录。"""
    from core import h6_postpeak_shadow as H6

    if not rt.is_live(context):
        return {"status": "no_action", "reason": "mode_not_live", "production_gate": False}
    status = _h6_morning_shadow_status()
    if status != "completed":
        return {"status": "no_action", "reason": "morning_" + status,
                "production_gate": False}
    root = H6.root_for_book_dir(rt.book_dir)
    codes = H6.pending_action_codes(str(today), root=root)
    if not codes:
        return {"status": "no_action", "reason": "no_pending_actions",
                "production_gate": False}

    # get_positions 是只读接口；这里不保存网关、不调用任何 place/order/save 方法。
    gateway = rt.gateway(context)
    account_positions = rt.sdk_call("osc_h6_shadow_positions", partial(gateway.get_positions))
    symbols = {code: rt.code_to_gm(code) for code in codes}
    symbol_to_code = {symbol: code for code, symbol in symbols.items()}
    index_symbol = "SHSE.000001"
    request_symbols = list(symbols.values())
    if index_symbol not in request_symbols:
        request_symbols.append(index_symbol)
    symbol_to_code[index_symbol] = "INDEX_SH000001"
    start = now.strftime("%Y-%m-%d 09:30:00")
    end = now.strftime("%Y-%m-%d %H:%M:%S")
    response = rt.sdk_call("osc_h6_shadow_first_60s", partial(
        rt.gm.history, symbol=request_symbols, frequency="60s", start_time=start,
        end_time=end, fields="symbol,eob,open", adjust=rt.gm.ADJUST_PREV, df=True))
    bars = H6.history_open_bars(response, symbol_to_code, str(today))
    proof = bars.pop("INDEX_SH000001", None)
    if not H6.positive_number((proof or {}).get("open")):
        proof = next((bar for _, bar in sorted(bars.items())
                      if H6.positive_number(bar.get("open")) is not None), None)

    # 缺个股当日首根 60 秒棒就是无价/停牌风险；绝不读取 current.open 补价，
    # 动作时增量 MTM 固定为 -fee，后续估值由 mark_events 按观察时间另行留痕。
    result = H6.run_actions(
        str(today), root=root, book_dir=rt.book_dir, mode="live",
        account_positions=account_positions, bars=bars, live_bar=proof,
        awaiting_codes=(_STATE.get("morning_cash") or {}).get("awaiting_codes") or [],
        morning_status=status, now=now)
    rt.log("[OSC] H6影子(不下单): %s；%s" %
           (result.get("status"), result.get("reason") or "详见 shadow actions"))
    return result


# ── 候选㊲全持有期影子：09:31 冻结全仓计划，14:57 结算；绝不下单 ──────────
def full_hold_shadow_enabled(rt) -> bool:
    return _param_flag(rt, "osc_full_hold_shadow_enabled", False)


def run_full_hold_plan(rt, now, today) -> int:
    from core import osc_full_hold_shadow as FH
    root = _root_from_book_dir(rt.book_dir)
    book = executor.load_book(rt.book_dir)
    payload, path = FH.save_plan(root, str(today), book.get("open") or {}, now=now,
                                 natural=now.time() <= dtime(9, 31))
    rows = payload.get("positions") or []
    rt.audit({"event": "osc_full_hold_shadow_plan", "date": str(today),
              "natural": payload.get("natural"), "positions": len(rows),
              "p1_active": sum(bool(r.get("p1_active")) for r in rows),
              "p2_armed": sum(bool(r.get("p2_armed")) for r in rows),
              "path": path, "time": str(now)})
    rt.log("[OSC] 候选㊲全持有期影子(只记录): %d 仓 / P2退潮 %d · %s" % (
        len(rows), sum(bool(r.get("p2_armed")) for r in rows),
        "自然计划" if payload.get("natural") else "late_start不计自然样本"))
    return len(rows)


def run_full_hold_final(rt, context, now, today) -> dict:
    from core import osc_full_hold_shadow as FH
    root = _root_from_book_dir(rt.book_dir)
    plan, _ = FH.load_plan(root, str(today))
    if not plan or plan.get("phase") != "plan":
        return {"status": "plan_missing_or_final", "date": str(today)}
    codes = [r["code"] for r in plan.get("positions") or []]
    history = None
    if codes:
        symbols = [rt.code_to_gm(c) for c in codes]
        history = rt.sdk_call("osc_full_hold_shadow_bars", partial(
            rt.gm.history, symbol=symbols, frequency="60s",
            start_time=now.strftime("%Y-%m-%d 09:25:00"),
            end_time=now.strftime("%Y-%m-%d %H:%M:%S"),
            fields="symbol,eob,open,high,low,close", adjust=rt.gm.ADJUST_PREV, df=True))
    result = FH.finalize(root, str(today), executor.load_book(rt.book_dir), history, now=now)
    if result.get("natural"):
        FH.build_summary(root)
    rt.audit({"event": "osc_full_hold_shadow_final", "date": str(today),
              "status": result.get("status"), "natural": result.get("natural"),
              "positions": len(result.get("positions") or []), "time": str(now)})
    rt.log("[OSC] 候选㊲全持有期影子结算: %s（只读，不下单）" % result.get("status"))
    return result


# ════════════════════════ 分发（宿主唯一入口）════════════════════════

EXIT_SHADOW_RETRY_MAX = 3


def exit_shadow_time(rt):
    """自然 bar 可能止于 14:57/14:58，不再把 14:59 当作独立定时器。"""
    try:
        value = int(rt.param("osc_exit_shadow_time_hhmm", 1457))
    except (TypeError, ValueError):
        value = 1457
    return dtime(value // 100, value % 100)


def _root_from_book_dir(book_dir):
    # <root>/t_io/state/weak_strong_book → <root>
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(str(book_dir)))))


def run_exit_shadow_refresh(rt, today, trigger="natural_bar", now=None,
                            root=None, out_dir=None, audit_dir=None):
    """统一 S0 wrapper；仅 natural_bar 核验成功可置内存完成态。"""
    from core.osc_exit_shadow import safe_refresh_window
    today = str(today)
    now = now or _dt.datetime.now()
    root = root or _root_from_book_dir(rt.book_dir)

    def _risk(kind, detail):
        try:
            rt.risk(str(now), kind, detail, code="")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.exit_shadow.risk")

    if trigger == "natural_bar":
        _STATE["exit_shadow_attempts"] = int(_STATE.get("exit_shadow_attempts") or 0) + 1
    try:
        report = safe_refresh_window(today, root=root, out_dir=out_dir,
                                     audit_dir=audit_dir, trigger=trigger, risk=_risk)
    except Exception as exc:
        report = {"date": today, "trigger": trigger, "completed": False, "ok": False,
                  "target": {"status": "refresh_error", "state": "missing",
                             "error": "%s:%s" % (type(exc).__name__, exc)},
                  "incident": "osc_exit_shadow:%s:refresh_error" % today}
        _risk("refresh_error", json.dumps({
            "incident": report["incident"], "date": today, "trigger": trigger,
            "error": report["target"]["error"]}, ensure_ascii=False, sort_keys=True))
    _STATE["exit_shadow_status"] = dict(report)
    completed = bool(report.get("completed"))
    if trigger == "natural_bar" and completed:
        _STATE["exit_shadow"] = True
    try:
        rt.audit({"event": "osc_exit_shadow_refresh", "date": today, "trigger": trigger,
                  "completed": completed, "ok": report.get("ok"),
                  "status": (report.get("target") or {}).get("status"),
                  "incident": report.get("incident"),
                  "audit_path": report.get("audit_path"), "time": str(now)})
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.exit_shadow.audit")
    if trigger == "natural_bar" and not completed \
            and int(_STATE.get("exit_shadow_attempts") or 0) >= EXIT_SHADOW_RETRY_MAX:
        _risk("osc_exit_shadow_retry_exhausted", json.dumps({
            "incident": "osc_exit_shadow:%s:retry_exhausted" % today,
            "date": today, "trigger": trigger,
            "attempts": int(_STATE.get("exit_shadow_attempts") or 0),
            "last_status": (report.get("target") or {}).get("status")},
            ensure_ascii=False, sort_keys=True))
    rt.log("[OSC] 卖侧影子刷新 trigger=%s status=%s completed=%s（只读，不影响交易）" % (
        trigger, (report.get("target") or {}).get("status"), completed))
    return report


def _console_buy_summary(res, sm) -> str:
    """买侧执行结果人读摘要（完整明细仍在 fills/exec_report，不刷 JSON 大段）。"""
    try:
        picks = len((res or {}).get("picks") or [])
        buys = (res or {}).get("buys") or []
        filled_qty = sum(int(b.get("filled_qty") or 0) for b in buys)
        return ("[OSC] 10:00 买侧执行: 选中 %d只 · 计划 %s笔 · 下单 %s笔 · 成交 %d股"
                " · 拒单 %s · 撤单 %s · 过期 %s · 延迟 %s · 现金前 %.0f"
                % (picks, sm.get("buys_planned", len(buys)),
                   sm.get("buys_placed", 0), filled_qty,
                   sm.get("rejected_count", 0), sm.get("cancelled_count", 0),
                   sm.get("expired_count", 0), sm.get("deferred_count", 0),
                   float(sm.get("cash_before") or 0)))
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._console_buy_summary")
        return "[OSC] 10:00 买侧执行完成"


def _console_sell_summary(label: str, sm) -> str:
    """早盘卖/收盘卖执行结果人读摘要。"""
    try:
        return ("[OSC] %s执行: 计划 %s只 · 下单 %s笔 · 成交 %s笔 · 拒单 %s · 撤单 %s"
                " · 过期 %s · 错误 %s · 触发pop %s · 止损 %s · 到期 %s · 持仓 %s→%s · 占用 %.0f元"
                % (label, sm.get("sells_planned", 0), sm.get("sells_placed", 0),
                   sm.get("sells_filled", 0), sm.get("rejected_count", 0),
                   sm.get("cancelled_count", 0), sm.get("order_expired_count", 0),
                   sm.get("error_count", 0), sm.get("pop_count", 0),
                   sm.get("stop_count", 0), sm.get("horizon_expired_count", 0),
                   sm.get("open_before", "?"), sm.get("open_after", "?"),
                   float(sm.get("notional_placed") or 0)))
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._console_sell_summary")
        return "[OSC] %s执行完成" % label


def _console_schedule(rt, today=None) -> list:
    """当日时点表（只读内存状态，供控制台计划与状态展示）。"""
    actions = []

    def _add(time_obj, label, done, key):
        actions.append(_console.make_action(time_obj, label, done, key))

    try:
        if enabled(rt):
            _add(dtime(9, 31), "预筛检查", _STATE.get("prepare"), "prepare")
        if preplace_probe_enabled(rt):
            _add(dtime(9, 31), "预挂计划", _STATE.get("probe_plan"), "probe_plan")
        if full_hold_shadow_enabled(rt):
            _add(dtime(9, 31), "全持有影子计划", _STATE.get("full_hold_plan"), "full_hold_plan")
        if sell_enabled(rt):
            _add(morning_sell_time(rt), "早盘冲高卖", _STATE.get("morning"), "morning")
        if enabled(rt):
            _add(dtime(10, 0), "买侧",
                 bool(_STATE.get("buy") or _STATE.get("buy_done")), "buy")
        if preplace_probe_enabled(rt):
            _add(morning_sell_time(rt), "预挂完成探测", _STATE.get("probe_final"), "probe_final")
        for idx, bt in enumerate(backfill_times(rt)):
            _add(bt, "补单第%d轮" % (idx + 1),
                 bool((_STATE.get("backfill") or {}).get(idx)), "backfill%d" % idx)
        if sell_enabled(rt):
            _add(sell_time(rt), "收盘卖(止损/到期)", _STATE.get("sell"), "sell")
        if full_hold_shadow_enabled(rt):
            _add(exit_shadow_time(rt), "全持有影子结算",
                 _STATE.get("full_hold_final"), "shadow_final")
        if today is not None and str(today) >= "2026-12-07":
            _add(exit_shadow_time(rt), "卖侧影子日检",
                 _STATE.get("exit_shadow"), "exit_shadow")
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._console_schedule")
    return _console.sort_actions(actions)


def _console_done_text(rt) -> str:
    parts = []
    try:
        if enabled(rt):
            parts.append("预筛" + ("已" if _STATE.get("prepare") else "待"))
        if sell_enabled(rt):
            parts.append("早盘卖" + ("已" if _STATE.get("morning") else "待"))
        if enabled(rt):
            parts.append("买侧" + ("已" if (_STATE.get("buy") or _STATE.get("buy_done")) else "待"))
        _bf = backfill_times(rt)
        if _bf:
            _done_n = sum(1 for i in range(len(_bf)) if (_STATE.get("backfill") or {}).get(i))
            parts.append("补单%d/%d" % (_done_n, len(_bf)))
        if sell_enabled(rt):
            parts.append("收盘卖" + ("已" if _STATE.get("sell") else "待"))
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._console_done_text")
    return " ".join(parts) if parts else "策略关闭"


def console_startup_lines(rt, now, today, context=None, symbols_n=None) -> list:
    """供宿主在 init 完成时打印「今日运行总览」（只读，绝不抛）。"""
    try:
        if not enabled(rt):
            return ["[OSC][计划] 策略开关关闭（osc_enabled=False），今日不交易"]
        try:
            _live = bool(rt.is_live(context)) if context is not None else True
        except Exception:
            _live = True
        _mode = "LIVE" if _live else "BACKTEST"
        _account = str(getattr(context, "account", "") or "-") if context is not None else "-"
        _switches = [
            "买侧=" + ("开" if enabled(rt) else "关"),
            "卖侧=" + ("开" if sell_enabled(rt) else "关"),
        ]
        _bf = backfill_times(rt)
        _switches.append("补单=" + ("开(%d轮)" % len(_bf) if _bf else "关"))
        _switches.append("预挂探测=" + ("开" if preplace_probe_enabled(rt) else "关"))
        _switches.append("全持有影子=" + ("开" if full_hold_shadow_enabled(rt) else "关"))
        _switches.append("卖侧影子=" + ("开" if str(today) >= "2026-12-07" else "关"))
        try:
            _v2 = str(rt.param("osc_pack_v2", "1")).strip() == "1"
            _top = int(rt.param("osc_top_n", 4))
            _single = float(rt.param("osc_single_budget", 100000.0))
            _daily = float(rt.param("osc_daily_budget", 400000.0 if _v2 else 200000.0))
            _head = float(rt.param("osc_cash_headroom", 0.95))
            _pop = (executor.DEFAULTS.get("pop_target_mid") if _v2
                    else executor.DEFAULTS.get("pop_target_pct"))
            _pop_txt = ("%.2f%%" % (float(_pop) * 100.0)) if isinstance(_pop, (int, float)) else "?"
            _gap = executor.DEFAULTS.get("gap_cap") if _v2 else None
            _gap_txt = ("%.0f%%" % (float(_gap) * 100.0)) if isinstance(_gap, (int, float)) else "关"
            _params_txt = ("top_n=%d 单票预算=%.0f 日预算=%.0f 现金预留=%.0f%% 跳空上限=%s"
                           " | 早盘卖目标=%s | Tcombo=%s"
                           % (_top, _single, _daily, _head * 100.0, _gap_txt,
                              _pop_txt, "开" if _v2 else "关"))
        except Exception:
            _params_txt = ""
        _cctx = getattr(context, "_osc_console_ctx", None) if context is not None else None
        _cctx = _cctx if isinstance(_cctx, dict) else {}
        _plan_actions = _console_schedule(rt, today=today)
        if _bf:
            _plan_actions = _plan_actions + [_console.make_action(
                backfill_deadline(rt), "补单截止(此后停止开新仓)", True, "deadline")]
        if _live:
            _plan_actions = _plan_actions + [_console.make_action(
                dtime(14, 57), "持仓真源回写", True, "writeback")]
        return _console.render_startup_lines(
            today, mode=_mode, account=_account,
            symbols_n=int(symbols_n or 0), candidates_n=len(_STATE.get("candidates") or {}),
            positions_n=len(sell_codes(rt)), switches=_switches,
            params_text=_params_txt, actions=_plan_actions,
            watcher_alive=_cctx.get("watcher_alive"),
            log_file=_cctx.get("log_file") or "")
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.console_startup_lines")
        return []


def console_session_line(rt, now, today, kind) -> str:
    """午休/收盘/恢复一次性的控制台阶段提示（供 gm_main 调用）。"""
    try:
        if not enabled(rt):
            return ""
        positions = len(sell_codes(rt)) if kind == "close" else None
        return _console.render_session_marker(kind, now, positions=positions)
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks.console_session_line")
        return ""


def _console_tick(rt, context, now, today, t, live) -> None:
    """自适应控制台状态行：动作窗每 bar / 静默每5分钟 / 状态变化立即输出。

    只读内存与账本小文件，纯展示，任何异常都不影响交易主链。
    """
    if not live or not enabled(rt) or t < dtime(9, 30) or t > dtime(15, 0):
        return
    try:
        actions = _console_schedule(rt, today=today)
        next_text, _next_a = _console.next_action(actions, now)
        _next_key = ((_next_a.get("key"), _next_a.get("hhmm")) if _next_a else "done")
        phase = _console.current_phase(t)
        positions = len(sell_codes(rt))
        pending = len(_STATE.get("pending") or [])
        spares = len(_STATE.get("spares") or [])
        done_text = _console_done_text(rt)
        # 状态签名不含倒计时文本，否则静默窗口每根 bar 都会因倒计时变化而刷屏。
        sig = (phase, positions, pending, spares, done_text, _next_key)
        minute_key = "%04d-%02d-%02d %02d:%02d" % (
            now.year, now.month, now.day, now.hour, now.minute)
        if _STATE.get("console_minute") == minute_key and _STATE.get("console_sig") == sig:
            return
        bucket = _console.status_bucket(now)
        active = _console.is_active_window(t)
        should = (active or bucket != _STATE.get("console_bucket")
                  or sig != _STATE.get("console_sig"))
        if not should:
            return
        cctx = getattr(context, "_osc_console_ctx", None) if context is not None else None
        cctx = cctx if isinstance(cctx, dict) else {}
        line = _console.render_status_line(
            now, phase=phase, positions=positions, pending=pending, spares=spares,
            done_text=done_text, next_text=next_text,
            cash=cctx.get("cash"), watcher_alive=cctx.get("watcher_alive"),
            bar_count=cctx.get("bar_symbols"),
            account_positions=cctx.get("account_positions"),
            regime=cctx.get("regime"))
        rt.log(line)
        _STATE["console_sig"] = sig
        _STATE["console_bucket"] = bucket
        _STATE["console_minute"] = minute_key
    except Exception:
        _swallow("exec.oversold_gap_confirm.hooks._console_tick")


def on_bar(rt, context, now, today, t) -> None:
    """四个钩子的时间窗 + 每日一次 + 模式闸。异常一律吞掉（不阻断主循环）。"""
    if not enabled(rt):
        return
    live = rt.is_live(context)
    if live and t >= dtime(9, 30) and not _STATE.get("console_opened"):
        _STATE["console_opened"] = True
        try:
            rt.log(f"[OSC] {now:%H:%M} 进入连续竞价监控 · 策略持仓 {len(sell_codes(rt))} 只"
                   f" · 候选 {len(_STATE.get('candidates') or {})} 只 · 60s bar 驱动")
        except Exception:
            _swallow("exec.oversold_gap_confirm.hooks.on_bar.console_open")
    # 首次真实 regime context 到达即记盘前旁路；迟到启动也在买前接缝留痕。
    if live and t >= dtime(9, 31):
        _record_premarket_regime_sidecar(rt, context, now, today)
    # 09:31 盘前预筛（候选要先于 10:00 备好）
    # P0-3（2026-10-26）：主路径已前移到 init（`prescreen_init`，由宿主 gm_main.init 调）。
    # 本钩子保留为**兜底**：`prepare` 未置位（init 未跑/失败，或进程盘中重启且当日无结果）
    # 时照旧执行；init 已成功（`prepare_via=="init"`，含当日新鲜缓存装载）时跳过——
    # 不再在事件派发线程上重复跑全市场批量取数（169s~472s 阻塞的原始事故现场）。
    if live and t >= dtime(9, 31) and not _STATE["prepare"]:
        _STATE["prepare"] = True
        try:
            prepare(rt, context, now, today)
        except Exception as _e:
            rt.log(f"[OSC] 盘前预筛失败（不阻断主循环）: {_e}")
    elif (live and t >= dtime(9, 31) and _STATE.get("prepare_via") == "init"
          and not _STATE.get("prepare_skip_logged")):
        _STATE["prepare_skip_logged"] = True
        rt.log("[OSC] 09:31 预筛钩子：init 阶段已成功（候选已就绪）⇒ 跳过兜底重跑")
    # 09:31 预挂目标限价 S0 探测（只落盘计划，不下单）
    if live and t >= dtime(9, 31) and not _STATE["probe_plan"] and preplace_probe_enabled(rt):
        _STATE["probe_plan"] = True
        try:
            probe_preplace_plan(rt, now, today, context=context)
        except Exception as _e:
            rt.log(f"[OSC] 预挂探测(计划)失败（不阻断主循环）: {_e}")
    # 09:31 候选㊲全持有期影子计划（覆盖所有 T+1 可卖仓，独立于旧 S0 D+1 探测）
    if live and t >= dtime(9, 31) and not _STATE["full_hold_plan"] and full_hold_shadow_enabled(rt):
        _STATE["full_hold_plan"] = True
        try:
            run_full_hold_plan(rt, now, today)
        except Exception as _e:
            rt.log(f"[OSC] 候选㊲影子计划失败（不阻断主循环）: {_e}")
    # 10:00 早盘冲高卖（**先于买侧**：先回笼现金再买）
    # P1-7（2026-10-26）：每日一次标记改为「成功才置位」——原前置位写法令
    # 钩子一抛异常就当日上午永久缺席。抛异常 ⇒ 不置位 + 计重试，下一根 bar 再试；
    # 重试上限/最晚时限（默认 10:30）耗尽 ⇒ 置位放弃 + risk 告警。首试不受时限限制。
    if live and t >= morning_sell_time(rt):
        # 重启后先恢复 morning_done，避免在早盘卖分发前重跑同一卖单。
        load_day_state(rt, today, force=True)
    if (live and sell_enabled(rt) and t >= morning_sell_time(rt)
            and not _STATE["morning"]):
        _mc = _STATE.get("morning_cash") or {}
        if _mc.get("execution_started"):
            _mc["shadow_status"] = "unknown"
            _STATE["morning_cash"] = _mc
            _STATE["morning"] = True
            save_day_state(rt, today)
            rt.log("[OSC] ⛔ 早盘卖单曾进入执行器但完成态未确认 ⇒ 当日闭锁，禁止重发")
            try:
                rt.risk(str(now), "osc_morning_sell_execution_unknown",
                        "早盘卖单执行中异常/重启，禁止自动重发；需人工对账", code="")
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.on_bar.morning_unknown")
        else:
            _mr = int(_STATE.get("morning_retries") or 0)
            if _mr > 0 and (_mr >= MORNING_SELL_RETRY_MAX
                            or t > morning_sell_retry_deadline(rt)):
                _mc["shadow_status"] = "gaveup"
                _STATE["morning_cash"] = _mc
                _STATE["morning"] = True
                save_day_state(rt, today)
                rt.log(f"[OSC] 10:00 早盘冲高卖：已重试 {_mr} 次仍失败 / 已过重试时限 ⇒ 今日放弃"
                       f"（D+1 持仓交 14:50 卖侧兜底）")
                try:
                    rt.risk(str(now), "osc_morning_sell_giveup",
                            f"早盘冲高卖重试 {_mr} 次仍失败，今日放弃该钩子", code="")
                except Exception:
                    _swallow("exec.oversold_gap_confirm.hooks.on_bar")
            else:
                try:
                    _mc["shadow_status"] = "pending"
                    _STATE["morning_cash"] = _mc
                    try_morning_sell(rt, context, now, today)
                    _mc = _STATE.get("morning_cash") or {}
                    _mc["shadow_status"] = (
                        "unknown" if _mc.get("execution_started") and not _mc.get("synced_at")
                        else "completed")
                    _STATE["morning_cash"] = _mc
                    _STATE["morning"] = True
                    save_day_state(rt, today)
                except Exception as _e:
                    _STATE["morning_retries"] = _mr + 1
                    rt.log(f"[OSC] 10:00 早盘冲高卖失败（第 {_mr + 1} 次；"
                           f"若已入执行器则下根闭锁）: {_e}")
    # 10:00 买侧：buy_done 或任一接力状态都表明首轮已启动，不得重入 try_buy。
    if live and t >= dtime(10, 0) and not _STATE["buy"]:
        load_day_state(rt, today, force=True)
        _relay_status = str((_STATE.get("cash_relay") or {}).get("status") or "")
        if _STATE.get("buy_done") or _relay_status:
            _STATE["buy"] = True
            rt.log("[OSC] 10:00 买侧：首轮完成/接力状态已回读 ⇒ 跳过，不重复下单")
        else:
            _STATE["buy"] = True
            try:
                rt.log(f"[OSC] 10:00 买侧检查开始 · 候选 {len(_STATE.get('candidates') or {})} 只"
                       f" · 大盘 {getattr(context, 'last_index_regime', None) or '?'}")
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.on_bar.buy_start")
            try:
                run_h6_postpeak_shadow(rt, context, now, today)
            except Exception as _e:
                rt.log(f"[OSC] H6影子失败（不阻断买侧/不通知）: {_e}")
            try:
                try_buy(rt, context, now)
            except Exception as _e:
                rt.log(f"[OSC] 10:00 买侧失败（不阻断主循环）: {_e}")
    # 固定 10:00 快照的现金接力；必须早于原补单轮，且同 bar 由 last_attempt_at 去重。
    if live and t >= dtime(10, 0):
        try:
            try_cash_relay(rt, context, now, today)
        except Exception as _e:
            rt.log(f"[OSC] 现金接力失败（未获授权重试 BUY）: {_e}")
            try:
                rt.risk(str(now), "osc_cash_relay_error",
                        f"现金接力异常: {str(_e)[:200]}", code="")
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.on_bar.cash_relay")
    # 10:00 预挂目标限价 S0 探测完成（**排在卖侧/买侧之后**：交易时效优先；只读行情）
    if (live and preplace_probe_enabled(rt) and t >= morning_sell_time(rt)
            and not _STATE["probe_final"]):
        _STATE["probe_final"] = True
        try:
            probe_preplace_final(rt, context, now, today)
        except Exception as _e:
            rt.log(f"[OSC] 预挂探测(完成)失败（不阻断主循环）: {_e}")
    # 10:08 / 10:14 补单轮（买不进替补，2026-10-14）—— 这两格是"每日一次 + 时间窗"
    for _i, _bt in enumerate(backfill_times(rt)):
        if (live and _STATE.get("buy") and t < backfill_deadline(rt)
                and t >= _bt and not (_STATE["backfill"] or {}).get(_i)):
            _STATE.setdefault("backfill", {})[_i] = True
            try:
                rt.log(f"[OSC] {_hhmm_str(_bt)} 补单第{_i + 1}轮触发 · 挂单 "
                       f"{len(_STATE.get('pending') or [])} 只 / 候补 {len(_STATE.get('spares') or [])} 只")
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.on_bar.backfill_trigger")
            try:
                try_backfill(rt, context, now, today, _i)
            except Exception as _e:
                rt.log(f"[OSC] 补单第{_i + 1}轮失败（不阻断主循环）: {_e}")
            try:
                save_day_state(rt, today)
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.on_bar")  # 原静默吞点：计数化（P1-6 三批），行为等价
    # 14:50 止损/到期
    # P1-7（2026-10-26）：每日一次标记改为「成功才置位」——卖侧是风控腿，前置位写法
    # 令 try_sell 一抛异常就当日永久缺席（与历史「14:55 尾盘归位未执行」事故同型）。
    # 抛异常 ⇒ 不置位 + 计重试，下一根 bar 再试；重试上限（SELL_RETRY_MAX）/
    # 最晚时限（默认 14:58）耗尽 ⇒ 置位放弃 + risk 告警。首试不受时限限制
    # （14:59 才启动的进程也该卖一次）。
    if (live and sell_enabled(rt) and t >= sell_time(rt) and not _STATE["sell"]):
        _sr = int(_STATE.get("sell_retries") or 0)
        if _sr > 0 and (_sr >= SELL_RETRY_MAX or t > sell_retry_deadline(rt)):
            _STATE["sell"] = True
            rt.log(f"[OSC] 14:50 卖侧：已重试 {_sr} 次仍失败 / 已过 {_hhmm_str(sell_retry_deadline(rt))} "
                   f"重试时限 ⇒ 今日放弃（持仓未平，需人工介入）")
            try:
                rt.risk(str(now), "osc_sell_giveup",
                        f"14:50 卖侧重试 {_sr} 次仍失败，今日放弃：止损/到期未执行，持仓过夜",
                        code="")
            except Exception:
                _swallow("exec.oversold_gap_confirm.hooks.on_bar")  # 原静默吞点：计数化（P1-6 三批），行为等价
        else:
            try:
                try_sell(rt, context, now, today)
                _STATE["sell"] = True
            except Exception as _e:
                _STATE["sell_retries"] = _sr + 1
                rt.log(f"[OSC] 14:50 卖侧失败（第 {_sr + 1} 次，下一根 bar 重试，"
                       f"不阻断主循环）: {_e}")

    # ── 14:57 候选㊲全持有期影子结算：排在真实卖侧后，读最新账本 ─────────────
    if (live and t >= exit_shadow_time(rt) and not _STATE.get("full_hold_final")
            and full_hold_shadow_enabled(rt)):
        _STATE["full_hold_final"] = True
        try:
            run_full_hold_final(rt, context, now, today)
        except Exception as _e:
            rt.log(f"[OSC] 候选㊲影子结算异常（不影响交易）: {_e}")

    # ── 14:57 起卖侧 A/B/C 影子日检：自然 bar 不是独立定时器 ─────────────────
    # 成功才置完成；失败可在后续自然 bar 有界重试。盘后无 bar 时由独立 EOD CLI 兜底。
    if (live and str(today) >= "2026-12-07" and t >= exit_shadow_time(rt)
            and not _STATE.get("exit_shadow")
            and int(_STATE.get("exit_shadow_attempts") or 0) < EXIT_SHADOW_RETRY_MAX):
        try:
            run_exit_shadow_refresh(rt, str(today), trigger="natural_bar", now=now)
        except Exception as _e:
            # wrapper 自身已尽量留风险；这里只隔离研究异常，绝不改变交易标记。
            rt.log(f"[OSC] 卖侧影子日检异常（不影响交易）: {_e}")

    # ── 自适应状态行（2026-12-21 控制台优化）────────────────────────────────
    # 旧实现每 30 分钟一行“心跳”，信息量太低（owner 反馈不知道策略实时在做什么）。
    # 新逻辑：动作窗 09:30-10:20 / 14:45-15:00 每根 60s bar 输出；静默时段每 5 分钟
    # 输出；持仓/挂单/候补/下一动作等状态变化立即输出。纯展示，绝不参与判定。
    _console_tick(rt, context, now, today, t, live)
