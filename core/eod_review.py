# -*- coding: utf-8 -*-
"""收盘后 EOD 任务簇（2026-11-13 从 main.py 抽出）：每日复盘 / K线预下载 / 新鲜度巡检 / 每日盈亏落库。

四个都是「交易时段后一次性触发」的调度器，各自带当日占位 + 失败重试状态，互不共享引擎
状态。与盯盘热路径的耦合仅剩三处只读引用：`HOLDINGS`（config，被 `_maybe_record_daily_pnl`
原地更新 pre_close）、`DAILY_DECISION_STATS`（core.utils，只读）、`_now`（core.data_fetcher）。
"""
from __future__ import annotations

import json
import os
import sys
import threading as _threading
from datetime import datetime, time as dtime

from config import HOLDINGS, log
from core.data_fetcher import _now
from core.utils import DAILY_DECISION_STATS

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_daily_review_state = {"date": "", "next_try": 0.0}
_chart_prefetch_state = {"date": "", "next_try": 0.0}
_freshness_patrol_state = {"date": ""}   # 产物新鲜度巡检（2026-10-12）当日占位
_retention_patrol_state = {"date": ""}   # t_io 保留策略巡检（2026-11-23 P1-1）周六占位
_diag_flush_date = ""                    # diag_metrics 落盘（2026-11-23 P1-6）当日占位
_daily_pnl_push_date = ""  # 模块级：14:59推送防重复


def _maybe_flush_diag_metrics(now: datetime) -> None:
    """15:10 后每日一次：把本进程的诊断计数快照落 `t_io/logs/metrics.jsonl`（2026-11-23 P1-6 首片）。

    只落**本进程**（main 循环）的计数——GUI/gm_main/各子进程要各自接 flush（进程标记区分），
    铺开节奏见 P1-6 排期；无吞点时 flush 自跳过不写空行。
    """
    global _diag_flush_date
    try:
        if now.weekday() >= 5 or now.time() < dtime(15, 10):
            return
        today = now.strftime("%Y-%m-%d")
        if _diag_flush_date == today:
            return
        from core import diag_metrics as _dm
        _dm.set_process_tag("main")
        _dm.flush()                      # 返回 None=无吞点或写失败，都无需动作
        _diag_flush_date = today
    except Exception as e:
        log.warning(f"⚠️ 诊断指标落盘失败: {str(e)[:120]}")


def _today_repair_succeeded(today: str) -> bool:
    """复盘/预下载共享的输入闸门：只看真实完成态，不认进程启动占位。"""
    from core.eod_tasks import _today_bar_repair_state
    return (_today_bar_repair_state.get("date") == today
            and _today_bar_repair_state.get("status") == "succeeded")


def _maybe_run_daily_review(now: datetime) -> None:
    """今日行修复成功后，串行跑 equity_daily → daily_review → forward_tracker。

    W48：15:12 只是开始修复的时点，不是数据已确认的凭据；修复 running/failed 时等待，
    子进程成功才占位，失败 10 分钟节流重试。"""
    global _daily_review_state
    try:
        t = now.time()
        if now.weekday() >= 5 or t < dtime(15, 12):
            return
        today = now.strftime("%Y-%m-%d")
        if _daily_review_state.get("date") == today:
            return
        if _now().timestamp() < _daily_review_state.get("next_try", 0):
            return
        if not _today_repair_succeeded(today):
            if not _daily_review_state.get("waiting_repair"):
                log.warning(f"⏳ 今日行修复尚未成功，复盘等待且不读未确认缓存: {today}")
            _daily_review_state["waiting_repair"] = True
            return
        _daily_review_state["waiting_repair"] = False
        import subprocess
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        log_dir = os.path.join(_ROOT, "t_io", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_fp = os.path.join(log_dir, f"daily_review_{today}.log")
        # 子进程内部串行：equity_daily → daily_review → forward_tracker（同一进程不阻塞主循环）
        # T-1(2026-09-02): 内嵌 -c 用换行分隔（此前分号后接 for 是语法错误，子进程启动即 SyntaxError）
        _dr_dir = os.path.join(_ROOT, "t_io", "validation", "daily_review")
        # Q-20260914-4': forward_tracker 回填源改真实复盘路径 doc/review/复盘清单.md（owner 拍板 09-14）。
        # 旧口径 doc/每日复盘/ 整目录不存在 → 每日空转；按方案的①（每日 md）实测无前瞻表，仍会空转。
        # 前瞻表（加仓价/次日浮盈%、确认价/3日浮盈%）现由合并后唯一清单承载，08-28 起取代每日模板。
        _py = (
            "import subprocess, sys, os\n"
            f"dr = {_dr_dir!r}\n"
            f"base = {_ROOT!r}\n"
            f"log = open({log_fp!r}, 'a', encoding='utf-8')\n"
            "date = sys.argv[1]\n"
            "failed = []\n"
            "for sp in ['equity_daily.py', 'daily_review.py', 'forward_tracker.py']:\n"
            "    path = os.path.join(base, 'scripts', sp) if sp == 'equity_daily.py' else os.path.join(dr, sp)\n"
            "    cmd = [sys.executable, path, '--date', date]\n"
            "    if sp == 'forward_tracker.py':\n"
            "        cmd += ['--report', os.path.join(base, 'doc', 'review', '复盘清单.md')]\n"
            "    p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)\n"
            "    rc = p.wait(timeout=600)\n"
            "    print('[child] ' + sp + ' exit=' + str(rc), flush=True)\n"
            "    if rc != 0:\n"
            "        failed.append(sp + '(rc=' + str(rc) + ')')\n"
            "if failed:\n"
            "    print('[child] FAILED: ' + ', '.join(failed), flush=True)\n"
            "sys.exit(1 if failed else 0)\n"
        )
        out_fp = open(log_fp, "a", encoding="utf-8")
        try:
            proc = subprocess.Popen([sys.executable, "-c", _py, today],
                                    cwd=_ROOT, creationflags=flags,
                                    stdout=out_fp, stderr=subprocess.STDOUT)
        finally:
            out_fp.close()
        _daily_review_state.update({"date": today, "next_try": 0})

        def _watch_daily_review(pr=proc, _today=today):
            # Q-20260914-3': 退出码守护——非 0 撤销当日占位并 600s 后重试。
            # 原 fire-and-forget 不查退出码：子进程中途崩 → 当日静默断档，次日复盘才发现。
            try:
                rc = pr.wait()
            except Exception as _we:
                rc = -1
                log.warning(f"⚠️ 收盘复盘子进程等待异常: {str(_we)[:100]}")
            if rc != 0:
                log.warning(f"⚠️ 收盘复盘子进程失败(rc={rc})，撤销 {_today} 占位并 600s 后重试 → {log_fp}")
                if _daily_review_state.get("date") == _today:
                    _daily_review_state.update({"date": "", "next_try": _now().timestamp() + 600})

        _threading.Thread(target=_watch_daily_review, daemon=True).start()
        log.info(f"📊 收盘复盘已自动触发: equity_daily+daily_review+forward_tracker → {log_fp} (pid={proc.pid})")
    except Exception as e:
        _daily_review_state["next_try"] = _now().timestamp() + 600
        log.warning(f"⚠️ 收盘复盘自动触发失败（10 分钟重试）: {str(e)[:120]}")


def _handle_chart_prefetch_exit(rc: int, today: str, log_fp: str, *,
                                child_pid=None, watcher_error=None) -> None:
    """rc=3 是活跃锁合并后的延期补漏，rc>=4 是真实失败；所有退出均独立留痕。"""
    from core.chart_prefetch_audit import record_watcher

    active = _chart_prefetch_state.get("date") == today
    next_try = _now().timestamp() + 600 if rc != 0 and active else None
    try:
        record_watcher(_ROOT, today, rc, pid=child_pid, next_try=next_try,
                       watcher_error=watcher_error)
    except Exception as audit_error:
        # 审计失败不得改变既有调度，也不得冒称审计已经写入。
        log.warning(f"⚠️ K线预下载退出审计写入失败: {type(audit_error).__name__}")
    if rc == 0 or not active:
        return
    _chart_prefetch_state.update({"date": "", "next_try": next_try})
    if rc == 3:
        log.info(f"ℹ️ K线预下载与其他进程合并(rc=3)，{today} 600s 后检查补漏 → {log_fp}")
    else:
        log.warning(f"⚠️ K线预下载子进程失败(rc={rc})，撤销 {today} 占位并 600s 后重试 → {log_fp}")


def _maybe_run_chart_prefetch(now: datetime) -> None:
    """今日行修复成功后触发预下载，避免与复盘争写同一批日线缓存。

    幂等由 `core.chart_cache.run_prefetch` 的跨进程锁 + 当日标记保证（与 gui 侧互斥）。
    成功才占位，失败 600s 重试。子进程不构建图表 payload（那是 gui 的活）。
    """
    global _chart_prefetch_state
    try:
        t = now.time()
        if now.weekday() >= 5 or t < dtime(15, 12):
            return
        today = now.strftime("%Y-%m-%d")
        if _chart_prefetch_state.get("date") == today:
            return
        if _now().timestamp() < _chart_prefetch_state.get("next_try", 0):
            return
        if not _today_repair_succeeded(today):
            return
        import subprocess
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        log_dir = os.path.join(_ROOT, "t_io", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_fp = os.path.join(log_dir, f"chart_prefetch_{today}.log")
        _py = (
            "import os, sys, time\n"
            f"sys.path.insert(0, {_ROOT!r})\n"
            "from core.chart_cache import run_prefetch\n"
            "from core.chart_prefetch_audit import record_attempt\n"
            f"base = {_ROOT!r}\n"
            "today = sys.argv[1]\n"
            "res = run_prefetch(eod_verified=True, eod_source='today_bar_repair')\n"
            "print('prefetch:', res, flush=True)\n"
            "# 活跃锁被占：rc=3 由 watcher 记延期补漏，600s 后检查；不冒称本轮成功。\n"
            "# 外部 provider 失败/逐票失败同样不得标成功；600s 退避保留，下一轮只重试失败票。\n"
            "def _stage_failed(v):\n"
            "    if not isinstance(v, dict):\n"
            "        return True\n"
            "    if v.get('failed') or v.get('provider_errors'):\n"
            "        return True\n"
            "    if str(v.get('skipped') or '') in ('provider_down', 'empty') or str(v.get('skipped') or '').startswith('provider_init'):\n"
            "        return True\n"
            "    return False\n"
            "rc = 0\n"
            "if isinstance(res, dict) and res.get('skipped') == 'locked':\n"
            "    rc = 3\n"
            "elif isinstance(res, dict) and any(_stage_failed(v) for v in res.values()):\n"
            "    rc = 4\n"
            "try:\n"
            "    record_attempt(base, today, rc, res, pid=os.getpid(),\n"
            "                   next_try=time.time() + 600 if rc else None)\n"
            "except Exception as audit_error:\n"
            "    print('prefetch audit failed: ' + type(audit_error).__name__ + ': ' + str(audit_error)[:200], flush=True)\n"
            "    rc = 5\n"
            "sys.exit(rc)\n"
        )
        out_fp = open(log_fp, "a", encoding="utf-8")
        try:
            proc = subprocess.Popen([sys.executable, "-c", _py, today],
                                    cwd=_ROOT, creationflags=flags,
                                    stdout=out_fp, stderr=subprocess.STDOUT)
        finally:
            out_fp.close()
        try:
            from core.chart_prefetch_audit import record_launch
            record_launch(_ROOT, today, proc.pid, log_fp)
        except Exception as audit_error:
            log.warning(f"⚠️ K线预下载启动审计写入失败: {type(audit_error).__name__}")
        _chart_prefetch_state.update({"date": today, "next_try": 0})

        def _watch_chart_prefetch(pr=proc, _today=today, _pid=proc.pid):
            watcher_error = None
            try:
                rc = pr.wait()
            except Exception as _we:
                rc = -1
                watcher_error = f"{type(_we).__name__}: {str(_we)[:200]}"
            _handle_chart_prefetch_exit(rc, _today, log_fp, child_pid=_pid,
                                        watcher_error=watcher_error)

        _threading.Thread(target=_watch_chart_prefetch, daemon=True).start()
        log.info(f"📈 K线缓存预下载已触发 → {log_fp} (pid={proc.pid})")
    except Exception as e:
        _chart_prefetch_state["next_try"] = _now().timestamp() + 600
        log.warning(f"⚠️ K线预下载触发失败（10 分钟重试）: {str(e)[:120]}")


def _maybe_run_freshness_patrol(now: datetime) -> None:
    """15:40 后每日一次**产物新鲜度巡检** → 飞书（2026-10-12 owner P1）。

    为什么在 15:40 而不是 15:10：要等 `_maybe_run_chart_prefetch` 把当日日线/分钟线写完，
    否则会把"预下载还没跑完"误报成"陈旧"。
    为什么每类**恰好一条**：owner 说「直接推飞书，同步检查误报率」⇒ 每日一张卡（含全部数字），
    并落历史 JSONL 供事后算误报率；⚠️ 只给"与上一轮相比**新出现**"的陈旧，持续陈旧标"持续"。

    幂等：`core.freshness_patrol.run_once` 用当日标记文件判（跨重启也成立）。
    巡检本体**零网络**，在后台线程跑（读几千个小 JSON，别占主循环）。
    """
    global _freshness_patrol_state
    try:
        t = now.time()
        if now.weekday() >= 5 or t < dtime(15, 40):
            return
        today = now.strftime("%Y-%m-%d")
        if _freshness_patrol_state.get("date") == today:
            return

        def _worker(day: str) -> None:
            try:
                from core.freshness_patrol import run_once
                res = run_once()
                if res.get("skipped"):
                    _freshness_patrol_state.update({"date": day})   # 已跑过也占位，免得每轮都起线程
                    log.info(f"产物新鲜度巡检：{day} 已跑过，跳过")
                elif res.get("error"):
                    log.warning(f"⚠️ 产物新鲜度巡检失败: {res['error']}")
                else:
                    _freshness_patrol_state.update({"date": day})
                    log.info(f"产物新鲜度巡检完成（{day}）pushed={res.get('pushed')} "
                             f"新出现陈旧={res.get('newly_stale')}")
            except Exception as e:                 # 不吞：链路失败必须留痕
                log.error(f"❌ 产物新鲜度巡检链路异常: {type(e).__name__}: {e}")

        _threading.Thread(target=_worker, args=(today,), name="freshness-patrol", daemon=True).start()
    except Exception as e:
        log.warning(f"⚠️ 产物新鲜度巡检触发失败: {str(e)[:120]}")


def _maybe_run_retention_patrol(now: datetime) -> None:
    """**周六 15:50 后每周一次** t_io 保留策略巡检（dry-run）→ 飞书（2026-11-23 P1-1）。

    为什么周六：周一~周五盘子在跑，不添任何磁盘压力；周六系统空闲，报告来得及人工过目。
    为什么 **dry-run 永远不接 --apply**：删除不可逆（脚本 docstring 明示），自动链只产报告，
    真删永远人工执行（参照报告 `python scripts/retention_patrol.py --apply`）。
    幂等：`t_io/state/retention_patrol_{date}.json` 占位（跨重启成立），报告全文也落该文件。
    """
    global _retention_patrol_state
    try:
        t = now.time()
        if now.weekday() != 5 or t < dtime(15, 50):
            return
        today = now.strftime("%Y-%m-%d")
        if _retention_patrol_state.get("date") == today:
            return
        marker = os.path.join(_ROOT, "t_io", "state", f"retention_patrol_{today}.json")
        if os.path.exists(marker):
            _retention_patrol_state["date"] = today     # 已跑过也占位，免得每轮查文件
            return

        def _worker(day: str, _mk: str) -> None:
            try:
                import subprocess as _sp
                script = os.path.join(_ROOT, "scripts", "retention_patrol.py")
                cp = _sp.run([sys.executable, script], capture_output=True, text=True,
                             timeout=600, cwd=_ROOT)
                report = (cp.stdout or "")[-4000:]          # dry-run 全文（长输出截尾保底）
                ok = (cp.returncode == 0)
                if ok:
                    try:
                        with open(_mk, "w", encoding="utf-8") as f:
                            f.write(report)
                    except OSError:
                        pass
                    _retention_patrol_state["date"] = day
                # 飞书卡片：dry-run 摘要（截 ~1500 字防超长）；失败也推，链路失败不能静默
                summary = report if len(report) <= 1500 else report[:700] + "\n……（中略）……\n" + report[-700:]
                title = f"🧹 t_io 保留策略巡检（{day} · dry-run）" if ok else f"⚠️ t_io 保留策略巡检失败（{day}）"
                if not ok:
                    summary = f"rc={cp.returncode}\n{(cp.stderr or '')[:600]}\n{summary}"
                from config import send_feishu_payload
                send_feishu_payload(
                    {"msg_type": "text", "content": {"text": f"{title}\n{summary}"}},
                    "t_io 保留策略巡检周报已推送", "t_io 保留策略巡检推送")
                log.info(f"t_io 保留策略巡检完成（{day}）rc={cp.returncode} → {_mk}")
            except Exception as e:                 # 不吞：链路失败必须留痕
                log.error(f"❌ t_io 保留策略巡检链路异常: {type(e).__name__}: {e}")

        _threading.Thread(target=_worker, args=(today, marker), name="retention-patrol",
                          daemon=True).start()
    except Exception as e:
        log.warning(f"⚠️ t_io 保留策略巡检触发失败: {str(e)[:120]}")


def _maybe_record_daily_pnl(now: datetime) -> None:
    """V1.29 → 2026-09-11: 14:59 后每日一次，**只落盘** daily_pnl.jsonl（供复盘 A-1）+ 更新收盘 pre_close。
    飞书「收益汇总」推送已按 owner 裁决删除（无效信息）。"""
    global _daily_pnl_push_date
    try:
        t = now.time()
        # P1-2(2026-09-10): 去右界——原 (14:59~15:01) 窗口一旦该段无扫描（如主循环挂死/卡顿恢复晚）
        # 就永久错过当日 daily_pnl；改为 t>=14:59 即可补扫（每日一次去重仍由 _daily_pnl_push_date 保证）。
        if now.weekday() >= 5 or t < dtime(14, 59):
            return
        today = now.strftime("%Y-%m-%d")
        if _daily_pnl_push_date == today:
            return
        _daily_pnl_push_date = today

        if not HOLDINGS:
            return

        stock_records = []  # for JSONL logging
        total_t0_pnl = 0.0
        total_value = 0.0
        total_cost_value = 0.0

        for code, holding in sorted(HOLDINGS.items()):
            name = holding.get("name", code)
            qty = int(holding.get("qty", 0) or 0)
            cost = float(holding.get("cost", 0) or 0)
            pre_close = float(holding.get("pre_close", 0) or 0)

            # 当前价：从扫描缓存取
            dec = DAILY_DECISION_STATS.get(code) or {}
            price = float(dec.get("last_price") or 0) or pre_close

            # 当日浮动盈亏
            day_pnl = (price - pre_close) * qty if pre_close > 0 else 0.0
            day_pct = (price / pre_close - 1) * 100 if pre_close > 0 else 0.0

            # 持仓市值
            mkt_val = price * qty
            cost_val = cost * qty
            total_value += mkt_val
            total_cost_value += cost_val

            # manual 做T 实盈已随 manual 做T 下线（2026-09-14）删除——VIRTUAL_TRADES 台账不再存在。
            # （做T口径已于 2026-10-12 随手动做T退场移除：闭环审计/连亏熔断/做T费率工具全部删除）
            # 2026-09-15 阶段0-1 起 est_pnl 费用按真实双边分腿（卖出腿 0.00121 / 买入腿 0.00015，owner 2026-09-14 裁决）。
            t0_pnl = 0.0

            stock_records.append({
                "code": code, "name": name, "qty": qty, "price": round(price, 2),
                "day_pnl": round(day_pnl, 2), "day_pct": round(day_pct, 2),
                "mkt_val": round(mkt_val, 0), "t0_pnl": t0_pnl,
            })

        total_day_float = sum(
            (float(dec.get("last_price") or h.get("pre_close", 0) or 0) - float(h.get("pre_close", 0) or 0))
            * int(h.get("qty", 0) or 0)
            for code, h in HOLDINGS.items()
            for dec in [DAILY_DECISION_STATS.get(code) or {}]
        )

        # 2026-09-11 owner 裁决：删除 14:59「收益汇总」飞书推送（属无效信息）；
        # 保留下方 daily_pnl.jsonl 落盘（复盘 A-1 依赖）与收盘 pre_close 更新。

        # V1.29: 写 JSONL 日志供复盘
        _pnl_log_dir = os.path.join(_ROOT, "t_io", "logs")
        os.makedirs(_pnl_log_dir, exist_ok=True)
        _pnl_log_path = os.path.join(_pnl_log_dir, "daily_pnl.jsonl")
        _pnl_record = {
            "date": today,
            "pushed_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "total_value": round(total_value, 2),
            "total_cost": round(total_cost_value, 2),
            "total_pnl": round(total_value - total_cost_value, 2),
            "total_pnl_pct": round((total_value - total_cost_value) / total_cost_value * 100 if total_cost_value > 0 else 0.0, 2),
            "day_pnl_float": round(total_day_float, 2),
            "t0_realized": round(total_t0_pnl, 2),
            "stocks": stock_records,
        }
        with open(_pnl_log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(_pnl_record, ensure_ascii=False) + "\n")
        log.info(f"📝 收益汇总已写入日志: {_pnl_log_path}")

        # V1.30: 收盘自动更新持仓真源 pre_close 为当日收盘价
        # （2026-10-04 拆分后：一次写全所有副本——手动/自动两文件都更新，防某侧 pre_close 冻结）
        _prices = {}
        for code, dec in (DAILY_DECISION_STATS or {}).items():
            try:
                _cp = float((dec or {}).get("last_price") or 0)
            except (TypeError, ValueError):
                _cp = 0.0
            if _cp > 0:
                _prices[code] = _cp
                # Q-20260914-1: 同步内存 HOLDINGS，消除"磁盘新/内存旧"被后续整写回滚的源头
                if code in (HOLDINGS or {}):
                    HOLDINGS[code]["pre_close"] = _cp
        if _prices:
            try:
                from core.holdings_repo import save_pre_close  # P0-6: 改走 repo 强制审计
                _n = save_pre_close(_prices, actor="main", reason="eod_pre_close")
                log.info(f"📝 pre_close 已更新为当日收盘价（{_n} 票，审计留痕）")
            except Exception as e:
                log.warning(f"⚠️ pre_close 更新失败: {str(e)[:80]}")

    except Exception as e:
        log.warning(f"⚠️ 收益汇总推送异常（已吞掉，不影响主循环）: {str(e)[:120]}")
