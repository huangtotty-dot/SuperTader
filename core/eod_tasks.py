# -*- coding: utf-8 -*-
"""收盘后（EOD）任务簇（2026-11-13 从 main.py 抽出）：情绪子进程 / 通达信日线校准 / regime EOD 落库。

这几个任务都是「15:30/15:40 后交易日每日一次」的收盘后任务，与盯盘热路径（scan_once
持仓扫描）无共享引擎状态 —— 唯一耦合是 `log`/`_now`/`BASE_DIR`/daily_sentiment 的
导入函数。故整簇搬到本模块，`main.py` 只留调用点。

子进程隔离背景：补算链会触发 akshare 新浪/东财接口，首次使用 py_mini_racer(V8) 初始化时
若在后台线程执行会 FATAL 崩溃拖垮盯盘主进程（2026-08-24 事故），故强制独立进程。
"""
from __future__ import annotations

import json
import os
import sys
import threading as _threading
from datetime import datetime, timedelta, time as dtime

from config import log
from core.data_fetcher import _now
from execution.daily_sentiment import (
    compute_daily_sentiment, load_sentiment_history, save_sentiment_record,
    sentiment_log_dir,
)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 2026-10-19：收盘后 EOD 热度/regime 当日落库（修「跨日 S 图停在上一交易日」）
_sentiment_eod_state = {"date": "", "attempts": 0, "next_try": 0.0}
# 2026-10-30：通达信日线校准的「当日已跑」标记（进程内；跨进程标记在 core.tdx_calibrate）
_tdx_cal_state = {"date": ""}
# 2026-11-26（候选㊴）：「今日行校验修复」的当日已跑标记（独立于 tdx 校准，主钩门 15:12）
_today_bar_repair_state = {"date": "", "status": "idle", "next_try": 0.0}


def _run_today_bar_repair(now: datetime) -> dict:
    """实际执行一次今日行修复并返回报告；调用方不得把“已启动”冒充“已成功”。

    2026-12-30：修复完今日行后立刻做一次**轻量数据质量门禁**（最近 12 行 + 今日
    amount/quote 交叉校验），在策略 15:15 首扫之前把单位错/缺口状态落盘到
    `t_io/state/data_quality_{date}.json`；失败由 `_today_bar_repair_ok` 判为未成功。
    """
    from core import daily_repair as _dr
    _log_fp = os.path.join(_ROOT, "t_io", "logs",
                           f"repair_today_bar_{now.strftime('%Y%m%d')}.jsonl")
    _st = _dr.fix_today_rows(workers=6, log_fp=_log_fp)
    if _st.get("patched") or _st.get("fetch_err"):
        log.info("今日行校验修复：%s", _st)
    try:
        from core import data_quality as _dq
        q = _dq.run_daily_quality(now.strftime("%Y-%m-%d"), mode="prescan",
                                  repair=True, recent_rows=_dq.EOD_PRESCAN_ROWS)
        _st["data_quality"] = q
        if q.get("status") == "fail":
            log.warning("盘前数据质量门禁未通过(%s)：%s",
                        now.strftime("%Y-%m-%d"), q.get("fail_issues"))
    except Exception as e:
        _st["data_quality_error"] = "%s:%s" % (type(e).__name__, str(e)[:160])
        log.warning("盘前数据质量门禁异常：%s", _st["data_quality_error"])
    return _st


def _today_bar_repair_ok(report: dict) -> bool:
    """只有完整跑完且无未解决错误/数据质量失败才成功；停牌零量由修复器单独分类，不算错误。"""
    if not isinstance(report, dict):
        return False
    bad = ("fetch_err", "provider_no_bar", "provider_bad_bar", "patch_err", "race_skip")
    if any(int(report.get(k) or 0) > 0 for k in bad):
        return False
    if report.get("data_quality_error"):
        return False
    q = report.get("data_quality")
    if isinstance(q, dict) and q.get("status") == "fail":
        return False
    return True


def _run_post_tdx_data_quality(now: datetime) -> dict:
    """15:40 通达信校准/deepen/forming 修复之后的深度数据质量核对（后台线程内调用）。"""
    from core import data_quality as _dq
    return _dq.run_daily_quality(now.strftime("%Y-%m-%d"), mode="post_tdx",
                                 repair=True, recent_rows=_dq.EOD_POST_TDX_ROWS)


def _launch_sentiment_subprocess(date_str: str, mode: str = "eod", tag: str = "sentiment_backfill"):
    """子进程跑 daily_sentiment.py 独立 CLI（默认 --mode eod --no-push）。

    子进程隔离：补算链会触发 akshare 新浪/东财接口，首次使用 py_mini_racer(V8) 初始化时
    若在后台线程执行会 FATAL 崩溃拖垮盯盘主进程（2026-08-24 事故），故强制独立进程。

    ⚠️ 2026-10-19 修：脚本按**绝对路径**启动时 `sys.path[0]=execution/`，`import core`
    必然 `ModuleNotFoundError`（10-12~10-16 的 sentiment_backfill 日志全在报）⇒ 显式
    `PYTHONPATH=_ROOT`。同日新增 mode 入参：收盘后 EOD 落库复用同一条链路。
    """
    import subprocess
    script = os.path.join(_ROOT, "execution", "daily_sentiment.py")
    log_dir = os.path.join(_ROOT, "t_io", "logs")
    os.makedirs(log_dir, exist_ok=True)
    out_fp = open(os.path.join(log_dir, f"{tag}_{date_str}.log"), "a", encoding="utf-8")
    _env = os.environ.copy()
    _env["PYTHONPATH"] = _ROOT + (
        os.pathsep + _env["PYTHONPATH"] if _env.get("PYTHONPATH") else "")
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [sys.executable, script, "--date", date_str, "--mode", mode, "--no-push"],
            cwd=_ROOT, env=_env, creationflags=flags,
            stdout=out_fp, stderr=subprocess.STDOUT,
        )
    finally:
        out_fp.close()   # 子进程已持有句柄副本，父进程立即关闭
    log.info(f"📡 热度子进程已启动({mode}): {date_str} (pid={proc.pid}) → t_io/logs/{tag}_{date_str}.log")
    return proc


def _launch_sentiment_backfill(date_str: str) -> None:
    _launch_sentiment_subprocess(date_str, "eod", "sentiment_backfill")


def _maybe_backfill_sentiment():
    """启动时检查最近一个交易日的 sentiment 数据是否存在，缺失则后台补算。

    目标日 = 昨天起向前跳过周末（08-24 周一不会对周日 08-23 做无意义补算）。
    补算在独立子进程执行（_launch_sentiment_backfill），避免主进程后台线程
    首次初始化 akshare→py_mini_racer(V8) 崩溃连累盯盘主循环。"""
    try:
        if 'load_sentiment_history' in globals():
            hist = load_sentiment_history() or []
        else:
            hist = []
        target = _now() - timedelta(days=1)
        while target.weekday() >= 5:   # 跳过周末（简单交易日近似；节假日不影响进程安全）
            target -= timedelta(days=1)
        target_str = target.strftime("%Y-%m-%d")
        has_target = any(str(r.get("date")) == target_str for r in hist if isinstance(r, dict))
        if has_target:
            return
        log.info(f"📡 缺失{sentiment_log_dir()}: {target_str}热度记录，启动后台补算...")
        if 'compute_daily_sentiment' in globals() and 'save_sentiment_record' in globals():
            _launch_sentiment_backfill(target_str)
    except Exception as e:
        log.warning(f"⚠️ backfill_sentiment 异常: {str(e)[:100]}")


def _regime_state_last_date() -> str:
    """读 index_regime/state.json 的最后一交易日（失败返回空串）。"""
    try:
        fp = os.path.join(_ROOT, "t_io", "index_regime", "state.json")
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
        h = d.get("history") or []
        return str((h[-1] or {}).get("date") or "") if h else ""
    except Exception:
        return ""


def _maybe_run_tdx_calibrate(now: datetime) -> None:
    """15:40 后交易日每日一次：用**通达信本地 `.day`** 校准日线缓存（2026-10-30 owner）。

    背景：301079 邵阳液压缓存末行停在 10-26 而通达信/同花顺已到 10-30 —— 中间四根被画成
    "一根从 26 跳到 36.79 的巨柱"；另有 000006 这类**盘中快照根**（量只有真实的 10%）
    一直没被真实收盘覆盖（腾讯 fqkline 被 WAF 挡、GM 不可达时尤其明显）。
    `core.tdx_calibrate` 会按"锚点（最后一天量对得上的重叠日）之前只读、之后按通达信重写"修复；
    跨进程标记保证一天只跑一次。找不到通达信目录时静默跳过。
    """
    try:
        from core import tdx_calibrate as _tc
        _st = _tdx_cal_state
        today = now.strftime("%Y-%m-%d")
        if _st.get("date") == today:
            return
        if now.weekday() >= 5 or now.strftime("%H:%M") < "15:40":
            return
        _st["date"] = today

        def _work():
            try:
                rep = _tc.run_daily_once(fix=True, now=now)
                if rep is None:
                    return
                if rep.get("missing_home"):
                    log.info("通达信日线校准：未找到 vipdoc，跳过")
                    return
                log.info("通达信日线校准：%s（落后 %d 只 / 比率异常 %d 只 / 历史偏短 %d 只）",
                         rep.get("summary"), len(rep.get("behind") or []),
                         len(rep.get("ratio_bad") or []), len(rep.get("short") or []))
                # 2026-10-30：历史偏短的票用长窗口补（每天限量，约 13 天补齐 5147 只）。
                # 数据源不可用（腾讯 fqkline 被 WAF、GM 不可达）时 `deepen_daily` 会先探针后直接跳过。
                short = sorted((rep.get("short") or []),
                               key=lambda r: -(int(r.get("tdx_rows") or 0)
                                               - int(r.get("cache_rows") or 0)))
                if short:
                    from core import chart_cache as _cc
                    st = _cc.deepen_daily([r["code"] for r in short], limit=600, days=800, now=now)
                    log.info("日线补长历史：%s", st)
            except Exception as e:
                log.warning("通达信日线校准失败：%s", e)
            # 2026-11-03（owner：「11-02 的 K 线明显不对」）：通达信 `.day` 没更新到当天时，
            # 当天早盘的**快照根**会一直挂着 forming，次日被当成收盘。这里用腾讯日线兜底：
            # 找出「过去某天仍标 forming」的缓存，逐只重拉真数据覆盖（最多 3000 只/天）。
            try:
                from core import daily_repair as _dr
                _log_fp = os.path.join(_ROOT, "t_io", "logs",
                                       f"fix_forming_{now.strftime('%Y%m%d')}.jsonl")
                _st = _dr.fix_forming_tails(workers=4, limit=3000, log_fp=_log_fp)
                if _st.get("total"):
                    log.info("日线 forming 根修复：%s", _st)
            except Exception as e:
                log.warning("日线 forming 根修复失败：%s", e)
            # 2026-11-25（候选㊴，owner 批准）：「今日行 + forming 标记已清」的快照污染
            # 上面的 forming 修复命中不了（它只修「过去某天仍挂 forming」）。
            # 这里对「末行==今天」的缓存逐只用 quote 快照比对，不一致就整行补丁——
            # 保护 H4 假说结算、复盘脚本等一切盘后读 daily_kline 的模块。
            # 2026-11-26：本修复已提前到 15:12 独立钩（_maybe_run_today_bar_repair，
            # 复盘脚本 15:00 出头就跑，15:40 太晚——当日实测 98.6% 今日行仍是快照）。
            # 未成功才兜底；失败也走统一状态机与重试节流，不直接绕闸执行。
            try:
                if _today_bar_repair_state.get("status") != "succeeded":
                    _maybe_run_today_bar_repair(now)
            except Exception as e:
                log.warning("今日行校验修复失败：%s", e)
            # 2026-12-30：所有盘后写入（TDX 校准/deepen/forming/今日行兜底）完成后，
            # 做一次深度数据质量核对并落盘到 data_quality_{date}.json（供每日复盘/巡检）。
            try:
                q = _run_post_tdx_data_quality(now)
                log.info("盘后数据质量核对（post_tdx）：status=%s 修复行=%s 今日行=%s 异常=%s",
                         q.get("status"),
                         (q.get("volume_repair") or {}).get("changed_rows"),
                         (q.get("today_audit") or {}).get("today_rows_n"),
                         [x.get("code") for x in (q.get("fail_issues") or [])])
            except Exception as e:
                log.warning("盘后数据质量核对失败：%s", e)

        _threading.Thread(target=_work, daemon=True, name="tdx-calibrate").start()
    except Exception:
        pass


def _refresh_breadth_after_repair(date_str: str) -> dict:
    """今日行修复成功后的 breadth EOD 钩子，并在真实写盘后触发研究 DAG。

    旧实现到“后台已启动”就结束，composite/假说可能整天不跑。回调只负责触发；
    节点依赖由研究 DAG 裁决，失败或陈旧结果会闭锁对应下游并落报告，绝不拿旧温度补当日结论。
    """
    try:
        from core import breadth_daily as _bd

        def _after_breadth(result):
            try:
                from core.eod_research_chain import (run_after_breadth, _eod_retryable,
                                                     retry_after_failure)
                report = run_after_breadth(date_str, breadth_result=result,
                                           trigger="auto_breadth_callback")
                _today_bar_repair_state["research_eod"] = {
                    "status": report.get("status"), "data_status": report.get("data_status"),
                    "run_id": report.get("run_id"), "error": report.get("error"),
                    "inputs_stable": report.get("inputs_stable"),
                    "as_of": date_str, "finished_at": report.get("finished_at")}
                log.info("EOD 研究数据链完成：%s", _today_bar_repair_state["research_eod"])
                if _eod_retryable(report):
                    # 2026-12-30（任务书 D）：输入写入中变化失败 → 等写入静默后自然重试，
                    # 失败旧 run 保留；重试产生新 run_id；不自动放宽输入一致闸门。
                    def _quiet_retry_worker(first=report):
                        try:
                            final = retry_after_failure(
                                date_str, first, breadth_result=result,
                                trigger="auto_breadth_callback")
                            _today_bar_repair_state["research_eod"] = {
                                "status": final.get("status"),
                                "data_status": final.get("data_status"),
                                "run_id": final.get("run_id"),
                                "error": final.get("error"),
                                "inputs_stable": final.get("inputs_stable"),
                                "retry_audit": final.get("retry_audit"),
                                "as_of": date_str, "finished_at": final.get("finished_at")}
                            log.info("EOD 研究数据链静默重试完成：%s",
                                     _today_bar_repair_state["research_eod"])
                        except Exception as e2:
                            _today_bar_repair_state["research_eod"] = {
                                "status": "failed", "as_of": date_str,
                                "error": "quiet_retry:%s" % str(e2)[:260]}
                            log.warning("EOD 研究数据链静默重试异常：%s", e2)
                    _threading.Thread(target=_quiet_retry_worker, daemon=True,
                                      name="eod-quiet-retry").start()
            except Exception as e:
                _today_bar_repair_state["research_eod"] = {
                    "status": "failed", "as_of": date_str, "error": str(e)[:300]}
                log.warning("EOD 研究数据链失败：%s", e)

        launched = _bd.refresh_eod(date_str, on_complete=_after_breadth)
        return {"status": "queued" if launched else "queued_after_running", "date": date_str,
                "research_chain": "callback_registered"}
    except Exception as e:
        return {"status": "failed", "date": date_str, "error": str(e)[:200]}


def _repair_running_marker(date_str: str) -> str:
    return os.path.join(_ROOT, "t_io", "logs",
                        f"repair_today_bar_{str(date_str).replace('-', '')}.running.json")


def _set_repair_running(date_str: str) -> None:
    try:
        os.makedirs(os.path.dirname(_repair_running_marker(date_str)), exist_ok=True)
        with open(_repair_running_marker(date_str), "w", encoding="utf-8") as f:
            json.dump({"date": date_str, "pid": os.getpid(),
                       "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}, f)
    except Exception:
        pass


def _clear_repair_running(date_str: str) -> None:
    try:
        os.remove(_repair_running_marker(date_str))
    except Exception:
        pass


def _maybe_run_today_bar_repair(now: datetime) -> None:
    """15:12 后修复今日行；running/succeeded/failed 三态供复盘与预下载等待。"""
    try:
        _st = _today_bar_repair_state
        today = now.strftime("%Y-%m-%d")
        if now.weekday() >= 5 or now.strftime("%H:%M") < "15:12":
            return
        if _st.get("date") == today and _st.get("status") in ("running", "succeeded"):
            return
        if _st.get("date") == today and _now().timestamp() < float(_st.get("next_try") or 0):
            return
        _st.update({"date": today, "status": "running", "next_try": 0.0})
        _set_repair_running(today)

        def _work():
            try:
                report = _run_today_bar_repair(now)
                if _today_bar_repair_ok(report):
                    breadth = _refresh_breadth_after_repair(today)
                    _st.update({"status": "succeeded", "report": report, "next_try": 0.0,
                                "breadth_eod": breadth})
                    log.info("今日行修复完成，复盘/预下载输入闸已放行：%s；breadth=%s",
                             report, breadth)
                else:
                    _st.update({"status": "failed", "report": report,
                                "next_try": _now().timestamp() + 600})
                    log.warning("今日行修复存在未解决错误，600s 后重试：%s", report)
            except Exception as e:
                _st.update({"status": "failed", "next_try": _now().timestamp() + 600})
                log.warning("今日行校验修复失败（600s 后重试）：%s", e)
            finally:
                _clear_repair_running(today)

        _threading.Thread(target=_work, daemon=True, name="today-bar-repair").start()
    except Exception as e:
        _today_bar_repair_state.update({"status": "failed", "next_try": _now().timestamp() + 600})
        log.warning("今日行修复调度失败（600s 后重试）：%s", e)


def _maybe_run_s1_daily_update(now: datetime) -> dict:
    """15:45 后轻量钩子：只启动独立后台单飞 S1 runner；绝不同步执行全量 S1。"""
    try:
        from core.s1_daily_scheduler import maybe_start_daily_update
        res = maybe_start_daily_update(now=now)
        if res.get("status") == "spawned":
            log.info("S1 数据日更后台 runner 已启动: %s", res)
        elif res.get("status") == "failed":
            log.warning("S1 数据日更后台 runner 启动失败: %s", res)
        return res
    except Exception as e:
        log.warning("S1 数据日更后台调度异常: %s", e)
        return {"status": "failed", "error": str(e)[:200]}


def _maybe_run_sentiment_eod(now: datetime) -> None:
    """15:30 后交易日每日一次：当日 EOD 热度/regime 落库。

    为什么必须有：14:30 尾盘钩子用 mode="tail"，模块**明确不写** state/trace
    （保持 EOD 状态机纯净），而 state.json 是「大盘跨日 S」图的唯一数据源 ⇒
    没有这条，当日 S 只能等**次日启动**的 morning 推送补"上一完成日"
    （2026-10-19 实测：图停在 10-16）。子进程隔离 + 失败 10 分钟重试（≤3 次/日）。
    """
    try:
        t = now.time()
        if now.weekday() >= 5 or not (dtime(15, 30) <= t <= dtime(17, 0)):
            return
        today = now.strftime("%Y-%m-%d")
        if _regime_state_last_date() >= today:     # 已落库（ISO 日期可直接比较）
            return
        st = _sentiment_eod_state
        if st.get("date") != today:
            st.update({"date": today, "attempts": 0, "next_try": 0.0})
        if int(st.get("attempts", 0)) >= 3:
            return
        if _now().timestamp() < float(st.get("next_try", 0.0)):
            return
        st["attempts"] = int(st.get("attempts", 0)) + 1
        st["next_try"] = _now().timestamp() + 600
        _launch_sentiment_subprocess(today, "eod", "sentiment_eod")
    except Exception as e:
        log.warning(f"⚠️ 收盘 EOD 热度/regime 落库失败（10 分钟重试）: {str(e)[:120]}")
