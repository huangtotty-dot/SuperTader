# -*- coding: utf-8 -*-
"""分板闸（board_regime_uni_down）A/B 对照 —— 候选㊿ 离线筛查骨架（2026-12-07 起草）。

背景：候选㊸（2026-11-26）撤掉**大盘** uni_down 总闸后，**分板闸**成为唯一买侧拦截源
（2026-12-07 实例：748 只候选因 4 板块全 uni_down 被清零，`skip_reason=board_regime_uni_down`）。
§九已预登记「若成为主要拦截源需补分板 A/B 再拍板」，本脚本就是那个对照。

────────────────────────────────────────────────────────────────────────────
测的是什么（口径钉死）
────────────────────────────────────────────────────────────────────────────
生产行为（hooks.py `_board_buy_candidates`）：对每个 10:00 候选，按 `core.board_index.resolve_index`
归到所属板块指数（60→上证 sh000001 / 68·588→科创50 sh000688 / 30→创业板 sz399006 /
00·001·002·003→深成 sz399001），该板块 `detect_index_regime(index_code=board)` == "uni_down"
⇒ 该候选被 `board_regime_uni_down` 拦截（不再进三条件确认，也不进 gap 降序 top-4）。

对照问题：**被分板闸拦下的候选，若放行（照买），费后收益 vs 现行拦截（不买）差多少？**
与候选㊸的 regime A/B 是同一方法论、不同粒度（㊸=大盘总闸，㊿=个股所属板块闸）。

────────────────────────────────────────────────────────────────────────────
三臂（其余完全相同 = 生产 pack_v2：B40 日 40 万 / 单票 10 万 / G8 gap≤8% / Tcombo 出场 / 本金 33 万）
────────────────────────────────────────────────────────────────────────────
  分板ON    生产行为：uni_down 板块的候选被拦，其余照买
  分板OFF   反事实：无视板块 regime，全部候选照买（分板闸若不存在会怎样）
  逆分板    只在 uni_down 板块候选上买、其余不买（直接暴露被闸信号的事后质量）

另输出「信号质量 × 候选所属板块 regime」透视表（uni_down 板 / range 板 / uni_up 板），
这是分板闸合理性的最直接证据——与 ㊸ 的「信号质量 × 当日大盘 regime」完全对偶。

────────────────────────────────────────────────────────────────────────────
分板 regime 重放（本骨架的关键新增，与 ㊸ 脚本的最大差异）
────────────────────────────────────────────────────────────────────────────
㊸ 直接读大盘 regime traces（`t_io/index_regime/traces/index_regime_*.jsonl`）。
分板 regime **没有持久化 trace/state 文件**（生产只在策略日志打 `[ir] 分板: …` 一行，
`osc_board_regime_filter` 审计只在拦截日进 backtrace，都不成完整序列）⇒ 只能**离线重放**：
按日历逐日、每板逐日调 `detect_index_regime(index_code=board, as_of=date, mode="morning")`，
靠 `state_{sym}.json` 的状态机 carryover 串成序列。

⚠️ 已知局限（周六跑前必须核）：
  1. 状态机 carryover 依赖 `state_{sym}.json` 逐日落盘；离线环境首日从 `_ir_default_state()`
     起跑，`days_in_regime` 会从 1 开始 —— 但**分板闸只看 `regime=="uni_down"` 这个值**，
     跃迁边界的「持续天数」可能有 ±1 日偏差，不影响门是开还是关的判定主体。
  2. `mode="morning"` 对齐到 as_of 之前最近完成交易日（生产 10:00 买时口径）。
  3. 已验证（2026-12-04 morning）：上证/深成/创业板=uni_down、科创50=range，与生产日志一致。

产物：t_io/validation/board_regime_ab/summary.json + 控制台矩阵。
"""
from __future__ import annotations

import importlib.util as _ilu
import json
import os
import sys
import time
from collections import Counter, defaultdict

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

# —— 复用 ㊸ 的信号扫描（粗候选→板块替身→G8→Tcombo 出场，与生产同口径）——
_spec = _ilu.spec_from_file_location(
    "osc_prescreen_offline",
    os.path.join(_ROOT, "execution", "auto", "oversold_gap_confirm", "prescreen.py"))
_mod = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
full_market_meta = _mod.full_market_meta
universe_board_map = _mod.universe_board_map

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402
from core.board_index import resolve_index  # noqa: E402  分板规则单一来源

TEMP_FP = os.path.join(_ROOT, "t_io", "index_regime", "composite_temp.json")
CACHE_DIR = os.path.join(_ROOT, "t_io", "cache", "daily_kline")
IDX_FP = os.path.join(CACHE_DIR, "index_sh000300.json")
OUT_DIR = os.path.join(_ROOT, "t_io", "validation", "board_regime_ab")

# 四个板块指数（与 resolve_index 的默认分支一一对应）
BOARDS = {
    "sh000001": "上证",
    "sh000688": "科创50",
    "sz399001": "深成",
    "sz399006": "创业板",
}
# resolve_index 返回的 index_code → 上述键（归一，防覆盖表引入别的指数）
_BOARD_BY_IDX = {"sh000001": "sh000001", "sh000688": "sh000688",
                 "sz399001": "sz399001", "sz399006": "sz399006"}

LU_PCT = 0.095
BOARD_TOP_N = 5
TOPN_KEEP = 6
MIN_ALLOC = 20000.0
FEES_MTM = FEE_BUY_STOCK + FEE_SELL_STOCK
CAPITAL = 330218.75
BASE_DAILY, BASE_SINGLE, BASE_GAPCAP = 400000.0, 100000.0, 0.08

BARS: dict = {}


def _limit_of(code: str) -> float:
    return 0.195 if code[:3] in ("300", "688") else 0.095


def _net_ret(b, s):
    return (s * (1 - FEE_SELL_STOCK) - b * (1 + FEE_BUY_STOCK)) / b * 100.0


def _sim_exit(code, i, entry, pop_pct, hold_days, stop_pct, stop_universal):
    dts, o, h, l, c = BARS[code]
    for hold in range(1, hold_days + 1):
        j = i + hold
        if j >= len(dts):
            return dts[-1], c[-1] / entry - 1.0, "open_end"
        if pop_pct is not None and hold == 1 and h[j] >= entry * (1 + pop_pct):
            return dts[j], max(entry * (1 + pop_pct), o[j]) / entry - 1.0, "pop_sell"
        if stop_universal and c[j] < entry * (1 + stop_pct):
            return dts[j], c[j] / entry - 1.0, "sl_universal"
        if hold == hold_days:
            return dts[j], c[j] / entry - 1.0, "horizon_expired"
    return dts[-1], c[-1] / entry - 1.0, "open_end"


def pol_tcombo(sig):
    t = sig["temp"]
    if t is not None and t <= 40:
        return (0.02, 3, -0.03, True)
    if t is not None and t > 60:
        return (0.05, 5, -0.05, False)
    return (0.03, 5, -0.05, False)


def _exit_for(sig):
    key = pol_tcombo(sig)
    if key not in sig["_exits"]:
        sig["_exits"][key] = _sim_exit(sig["code"], sig["_i"], sig["entry"], *key)
    return sig["_exits"][key]


# ────────────────────────────────────────────────────────────────────────────
# 分板 regime 重放（本脚本核心新增；㊸ 脚本没有这部分）
# ────────────────────────────────────────────────────────────────────────────
def replay_board_regime(cal_dates, cache_path=None):
    """逐日重放四板块 regime → {date: {board_idx: regime}}。

    cal_dates：升序交易日历（与信号扫描同一日历）。
    返回 {date: {"sh000001": "uni_down", ...}}；任一天任一板失败只记 warning、不留脏键。
    全程**零网络**（只读指数日线缓存 + 落 state_{sym}.json 到 cache_path）。
    """
    from analysis.index_regime import detect_index_regime

    out: dict = {}
    # 状态文件落盘目录 = detect 默认 state_dir（`t_io/index_regime/`，见 index_regime._ir_state_dir：
    # 默认 <BASE_DIR>/t_io/index_regime）。已实测 detect(index_code=board) 会写 state_{sym}.json。
    # ⚠️ 周六正式跑前**删掉** state_sh000001/sh000688/sz399001/sz399006.json 里的历史残留
    #    （起草期 dry-run 会污染 carryover），让状态机从窗口首日干净起跑。
    if cache_path is None:
        cache_path = os.path.join(_ROOT, "t_io", "index_regime")
    t0 = time.time()
    for i, d in enumerate(cal_dates):
        row = {}
        for idx, name in BOARDS.items():
            try:
                regime, _score, _ctx = detect_index_regime(
                    as_of=d, force=True, mode="morning", index_code=idx)
                row[idx] = str(regime)
            except Exception as e:  # noqa: BLE001 单板失败不阻断整窗
                print(f"  [warn] board regime {d} {name} 重放失败: {type(e).__name__}: {str(e)[:100]}")
        if row:
            out[d] = row
        if (i + 1) % 10 == 0:
            print(f"  [board] {d} 重放 {i + 1}/{len(cal_dates)} 天（{time.time() - t0:.0f}s）")
    return out


def board_of(code: str):
    """个股 → 板块指数键（仅四块，覆盖表/未识别一律回上证，与 resolve_index 默认一致）。"""
    idx, _name = resolve_index(code)
    return _BOARD_BY_IDX.get(idx, "sh000001")


def _gate_block(board_regime_row, code, mode):
    """分板闸判定。mode: ON=生产（uni_down 板拦）/ OFF=不拦 / REV=只买 uni_down 板。"""
    rg = (board_regime_row or {}).get(board_of(code))
    if mode == "OFF":
        return False
    if mode == "REV":
        return rg != "uni_down"
    return rg == "uni_down"          # ON（生产）


def run_arm(day_map, cal, close_map, mode, board_regime_map):
    cash = CAPITAL
    open_pos = []
    equity_curve = []
    taken = skip_cash = skip_budget = skip_gate = 0
    ret_sum = 0.0
    pop_hit = exp_loss = exp_all = 0
    blocked_rets = []

    for d in cal:
        if open_pos:
            still = []
            for p in open_pos:
                if p["exit_d"] <= d:
                    cash += p["alloc"] * (1.0 + p["ret"] / 100.0)
                else:
                    still.append(p)
            open_pos = still
        day_sigs = day_map.get(d)
        if day_sigs:
            brm = board_regime_map.get(d)
            lst = day_sigs[:4]
            for sig in lst:
                if _gate_block(brm, sig["code"], mode):
                    skip_gate += 1
                    if mode == "ON":     # 记录被闸信号的事后质量（反事实）
                        exit_d, gross, why = _exit_for(sig)
                        blocked_rets.append({
                            "date": d, "code": sig["code"], "board": board_of(sig["code"]),
                            "board_regime": (brm or {}).get(board_of(sig["code"])),
                            "ret": _net_ret(sig["entry"], sig["entry"] * (1.0 + gross)), "why": why})
                    continue
                if any(p["code"] == sig["code"] for p in open_pos):
                    continue
                alloc = min(BASE_SINGLE, BASE_DAILY, cash)
                if alloc < MIN_ALLOC:
                    skip_cash += (cash < MIN_ALLOC)
                    skip_budget += (cash >= MIN_ALLOC)
                    continue
                exit_d, gross, why = _exit_for(sig)
                ret = _net_ret(sig["entry"], sig["entry"] * (1.0 + gross))
                cash -= alloc
                ret_sum += ret
                pop_hit += (why == "pop_sell")
                exp_all += (why == "horizon_expired")
                exp_loss += (why == "horizon_expired" and ret < 0)
                open_pos.append({"code": sig["code"], "alloc": alloc,
                                 "entry": sig["entry"], "exit_d": exit_d, "ret": ret})
                taken += 1
        mv = sum(p["alloc"] * ((close_map.get(p["code"], {}).get(d) or p["entry"]) / p["entry"])
                 * (1.0 - FEES_MTM) for p in open_pos)
        equity_curve.append(cash + mv)

    final_eq = equity_curve[-1] if equity_curve else CAPITAL
    peak, maxdd = -1.0, 0.0
    for eq in equity_curve:
        peak = max(peak, eq)
        if peak > 0:
            maxdd = max(maxdd, 1.0 - eq / peak)
    out = {"pnl万": round((final_eq - CAPITAL) / 10000.0, 2),
           "maxdd%": round(maxdd * 100, 2),
           "taken": taken, "gate_skip": skip_gate,
           "预算堵": skip_budget, "现金堵": skip_cash,
           "ret均值%": round(ret_sum / max(1, taken), 3),
           "pop率%": round(pop_hit / max(1, taken) * 100, 1),
           "到期亏占比%": round(exp_loss / max(1, exp_all) * 100, 1) if exp_all else None}
    if blocked_rets:
        brs = [b["ret"] for b in blocked_rets]
        out["被闸信号"] = {
            "n": len(brs), "费后均值%": round(sum(brs) / len(brs), 3),
            "中位%": round(sorted(brs)[len(brs) // 2], 3),
            "pop率%": round(sum(1 for b in blocked_rets if b["why"] == "pop_sell") / len(brs) * 100, 1),
            "明细": blocked_rets}
    return out


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)

    # 温度序列（Tcombo 出场需要）、指数日线（交易日历）
    raw_temp = json.load(open(TEMP_FP, encoding="utf-8"))
    sent_map = {d: raw_temp[d].get("sent_ma") for d in raw_temp}
    idx_rows = json.load(open(IDX_FP, encoding="utf-8")).get("rows") or []
    cal = sorted(set(raw_temp.keys()) | {r["date"] for r in idx_rows if r.get("date")})
    cal_pos = {d: i for i, d in enumerate(cal)}

    meta = full_market_meta()
    board_map = universe_board_map(full_market=True)

    # —— 信号扫描（与 regime_gate_ab.py 完全同口径，不做改动）——
    lu_cnt = defaultdict(Counter)
    pre = []
    for code in sorted(meta.keys()):
        fp = os.path.join(CACHE_DIR, f"{code}.json")
        if not os.path.exists(fp):
            continue
        try:
            rows = (json.load(open(fp, encoding="utf-8")) or {}).get("rows") or []
        except Exception:
            continue
        rows = [r for r in rows if r.get("date")]
        rows.sort(key=lambda r: r["date"])
        if len(rows) < 30:
            continue
        dts = [r["date"] for r in rows]
        o = [float(r["open"]) for r in rows]
        h = [float(r["high"]) for r in rows]
        l = [float(r["low"]) for r in rows]
        c = [float(r["close"]) for r in rows]
        board = board_map.get(code, "")
        kept = False
        for i in range(21, len(rows)):
            d = dts[i]
            if d < "2023-08-24":
                continue
            chg = c[i] / c[i - 1] - 1.0
            if board and chg >= LU_PCT:
                lu_cnt[d][board] += 1
            ma20_prev = sum(c[i - 20:i]) / 20.0
            if not (c[i - 1] < ma20_prev):
                continue
            if not (o[i] > c[i - 1] and l[i] >= c[i - 1] and c[i] > c[i - 1]):
                continue
            if o[i] == h[i] == l[i] and chg >= _limit_of(code):
                continue
            pre.append({"date": d, "code": code, "board": board,
                        "dev20": c[i - 1] / ma20_prev - 1.0,
                        "gap": o[i] / c[i - 1] - 1.0, "_i": i})
            kept = True
        if kept:
            BARS[code] = (dts, o, h, l, c)
    print(f"扫描 {time.time() - t0:.0f}s：粗候选 {len(pre)} 条")

    def board_ok(date, board):
        i = cal_pos.get(date)
        if i is None or i < 1 or not board:
            return False
        top = [b for b, _ in lu_cnt.get(cal[i - 1], Counter()).most_common(BOARD_TOP_N)]
        return board in top

    day_map = {}
    close_map = {}
    for r in (r for r in pre if board_ok(r["date"], r["board"])):
        day_map.setdefault(r["date"], []).append(r)
    for d, lst in day_map.items():
        lst.sort(key=lambda r: -r["gap"])
        keep = []
        for r in lst[:TOPN_KEEP]:
            if r["gap"] > BASE_GAPCAP:
                continue
            prev_d = cal[cal_pos.get(d, 1) - 1] if 0 <= cal_pos.get(d, 1) - 1 < len(cal) else None
            r["temp"] = sent_map.get(prev_d)
            r["entry"] = BARS[r["code"]][1][r["_i"]]
            r["_exits"] = {}
            keep.append(r)
            if r["code"] not in close_map:
                close_map[r["code"]] = dict(zip(BARS[r["code"]][0], BARS[r["code"]][4]))
        day_map[d] = keep

    # —— 窗口：与 ㊸ 一致（大盘 regime traces 覆盖 08-12~最新；分板可重放故可扩）——
    # TODO(周六核)：确认是否要扩到更早（分板 regime 可离线重放，但状态机首日 fresh 的边界在
    # 越早越不可靠；先用 08-12 起的 71 天与 ㊸ 对齐，避免引入状态机冷启动噪声）。
    win_lo, win_hi = "2026-08-12", cal[-1]
    win_map = {d: v for d, v in day_map.items() if win_lo <= d <= win_hi and v}
    sim_cal = [d for d in cal if win_lo <= d <= win_hi]
    print(f"窗口 {win_lo}~{win_hi}，信号日 {len(win_map)}，信号 {sum(len(v) for v in win_map.values())} 条")

    # —— 分板 regime 重放（核心新增）——
    print("\n== 重放四板块 regime ==")
    board_regime_map = replay_board_regime(sim_cal)
    bd_cnt = Counter()
    for d, row in board_regime_map.items():
        for idx, rg in row.items():
            if rg == "uni_down":
                bd_cnt[idx] += 1
    print(f"分板 regime 覆盖 {len(board_regime_map)} 天；uni_down 天数按板：{dict(bd_cnt)}")

    # —— 三臂对照 ——
    print(f"\n== 分板闸 A/B（pack_v2 基线，窗口 {win_lo}~{win_hi}，本金 33 万） ==")
    print(f"{'臂':<9}{'PnL万':>9}{'回撤%':>7}{'成交':>6}{'闸跳':>6}{'ret均值%':>9}{'pop率%':>8}{'到期亏%':>8}")
    out = {"window": [win_lo, win_hi], "results": {}}
    for mode, label in (("ON", "分板ON(生产)"), ("OFF", "分板OFF"), ("REV", "逆分板")):
        r = run_arm(win_map, sim_cal, close_map, mode, board_regime_map)
        out["results"][label] = r
        print(f"{label:<9}{r['pnl万']:>+9}{r['maxdd%']:>7}{r['taken']:>6}{r['gate_skip']:>6}"
              f"{r['ret均值%']:>+9}{r['pop率%']:>8}"
              f"{(str(r['到期亏占比%']) if r['到期亏占比%'] is not None else '-'):>8}")

    # —— 信号质量 × 候选所属板块 regime（分板闸合理性的最直接证据）——
    pivot = defaultdict(list)
    for d, lst in win_map.items():
        brm = board_regime_map.get(d)
        for sig in lst[:4]:
            rg = (brm or {}).get(board_of(sig["code"]), "无记录")
            exit_d, gross, why = _exit_for(sig)
            pivot[rg].append((_net_ret(sig["entry"], sig["entry"] * (1.0 + gross)), why))
    print("\n== 信号质量 × 候选所属板块 regime（费后，top4 口径） ==")
    print(f"{'板块regime':<12}{'n':>5}{'均值%':>8}{'中位%':>8}{'胜率%':>7}{'pop率%':>8}{'到期亏%':>8}")
    qual = {}
    for rg in ("uni_down", "range", "uni_up", "无记录"):
        rs = pivot.get(rg, [])
        if not rs:
            continue
        rets = [x[0] for x in rs]
        n = len(rets)
        mean = sum(rets) / n
        med = sorted(rets)[n // 2]
        win = sum(1 for x in rets if x > 0) / n * 100
        pop = sum(1 for x in rs if x[1] == "pop_sell") / n * 100
        exps = [x for x in rs if x[1] == "horizon_expired"]
        exp_loss = sum(1 for x in exps if x[0] < 0)
        exp_pct = round(exp_loss / len(exps) * 100, 1) if exps else None
        qual[rg] = {"n": n, "mean%": round(mean, 3), "med%": round(med, 3),
                    "win%": round(win, 1), "pop%": round(pop, 1), "到期亏占比%": exp_pct}
        print(f"{rg:<12}{n:>5}{mean:>+8.2f}{med:>+8.2f}{win:>7.1f}{pop:>8.1f}"
              f"{(str(exp_pct) if exp_pct is not None else '-'):>8}")
    out["signal_quality_by_board_regime"] = qual

    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n完成 {time.time() - t0:.0f}s；产物 {OUT_DIR}/summary.json")


if __name__ == "__main__":
    main()
