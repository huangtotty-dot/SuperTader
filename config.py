# -*- coding: utf-8 -*-
"""
A股持仓实时做T盯盘脚本（V1.8 确认型收敛版）
基于 v1.4 稳定运行骨架，整合 v1.5 风控与评分优化。
新增：轻量动态市场状态调节、EMA 趋势辅助、区间位置辅助、当日买入次数限制、T-cycle 持仓计时与确认型收敛门控。
"""
import os
import sys
import json
import time
import logging
import importlib.util
from datetime import datetime
from typing import Dict, List, Optional, Any
import urllib.request

# ==================== 彻底禁用所有代理 (无论环境变量还是 Windows 系统代理) ====================
for _k in ['http_proxy','https_proxy','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','all_proxy',
            'no_proxy','NO_PROXY']:
    os.environ.pop(_k, None)
os.environ['NO_PROXY'] = '*'
os.environ['no_proxy'] = '*'
# 强制 urllib 全局无代理
urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
# 创建全局 requests Session（trust_env=False 彻底禁用代理检测，覆盖 Windows IE 系统代理）
import requests as _req
_REQ_SESSION = _req.Session()
_REQ_SESSION.trust_env = False
_req.post = lambda url, **kw: _REQ_SESSION.request('POST', url, **kw)
_req.get = lambda url, **kw: _REQ_SESSION.request('GET', url, **kw)
# 同步给后续 import requests 的引用
import sys as _sys
_sys.modules['requests'].post = _req.post
_sys.modules['requests'].get = _req.get

# 注：本模块**不使用 akshare**，其 `import akshare` 实测 ~5.6s（含 py_mini_racer V8 初始化），
# 而本模块被几乎所有模块 import ⇒ 曾是启动冷路径最大单项。2026-10-10 移除（勿再加回）：
# 需要 akshare 的模块各自 `import akshare as ak`；V8 主线程初始化由 core/v8guard.prewarm_akshare_v8 负责。
import requests
import urllib.request
import urllib.error

# ==================== 路径与常量 ====================
from core.paths import BASE_DIR, T_IO_DIR, STATE_DIR
from core.index_regime_params import MONITOR_INDEX_REGIME_PARAMS as INDEX_REGIME_PARAMS
# 2026-10-04 手动/自动持仓文件拆分：原单一 holdings.json 拆为两份独立真源。
# HOLDINGS_FILE 保留旧名并指向手动侧（无其它模块导入，仅向后兼容）。
HOLDINGS_FILE = os.path.join(STATE_DIR, "holdings_manual.json")
HOLDINGS_MANUAL_FILE = HOLDINGS_FILE
HOLDINGS_AUTO_FILE = os.path.join(STATE_DIR, "holdings_auto.json")
LEARNING_FILE = os.path.join(T_IO_DIR, "t_trader_learning.json")
# 2026-12-23 任务书 D：测试可在 import config 之前用 T_TRADER_LOG_DIR 把日志文件
# （FileHandler）重定向到临时目录；未设置时与生产原路径完全一致。
LOG_DIR = (os.environ.get("T_TRADER_LOG_DIR") or "").strip() or os.path.join(T_IO_DIR, "logs")
CACHE_DIR = os.path.join(T_IO_DIR, "cache")
SNAPSHOT_DIR = os.path.join(T_IO_DIR, "minute_snapshots")
CONFIG_FILE = os.path.join(STATE_DIR, "config.json")
TRACE_DIR = os.path.join(T_IO_DIR, "traces")
WATCHLIST_FILE = os.path.join(BASE_DIR, "watchlist.json")

for d in [T_IO_DIR, STATE_DIR, LOG_DIR, CACHE_DIR, SNAPSHOT_DIR, TRACE_DIR]:
    if not os.path.exists(d):
        os.makedirs(d)


def load_runtime_config() -> Dict[str, Any]:
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        log.warning(f"⚠️  运行配置读取失败: {str(e)[:80]}")
    return {}


def resolve_feishu_webhook() -> str:
    env_webhook = (os.getenv("FEISHU_WEBHOOK", "") or "").strip()
    if env_webhook:
        return env_webhook
    config = load_runtime_config()
    return (config.get("feishu", {}).get("webhook_url", "") or "").strip()


def resolve_feishu_keyword() -> str:
    config = load_runtime_config()
    return (config.get("feishu", {}).get("keyword", "") or "做T猎手预警").strip() or "做T猎手预警"


def resolve_feishu_system_keyword() -> str:
    config = load_runtime_config()
    return (config.get("feishu", {}).get("system_keyword", "") or "系统消息").strip() or "系统消息"


FEISHU_WEBHOOK = resolve_feishu_webhook()
FEISHU_KEYWORD = resolve_feishu_keyword()
FEISHU_SYSTEM_KEYWORD = resolve_feishu_system_keyword()
PUSH_THROTTLE_SECONDS = 300

def _extract_push_title(payload: dict) -> str:
    """尽力从飞书 payload 提取标题（card.header.title → 首个文本元素 → content.text）。"""
    try:
        title = ((payload.get("card") or {}).get("header") or {}).get("title") or {}
        text = (title.get("content") or "").strip()
        if text:
            return text[:120]
        for el in (payload.get("card") or {}).get("elements") or []:
            content = ((el.get("text") or {}).get("content") or "").strip()
            if content:
                return content[:120]
        return ((payload.get("content") or {}).get("text") or "").strip()[:120]
    except Exception:
        return ""


def _log_push_event(payload: dict, sent: bool, elapsed_ms: float) -> None:
    """推送留痕（合并日志系统 §2.2：manual 侧补推送无留痕缺口，对齐 auto 侧 pushes_{date}.jsonl）。
    append-only，任何异常吞掉不阻断业务。"""
    try:
        record = {
            "event": "push",
            "time": _now().strftime("%Y-%m-%d %H:%M:%S"),
            "channel": "manual",
            "title": _extract_push_title(payload),
            "level": payload.get("notify_type"),
            "sent": bool(sent),
            "elapsed_ms": round(elapsed_ms, 1),
            "_ts": time.time(),
        }
        fp = os.path.join(LOG_DIR, f"pushes_{get_today_str()}.jsonl")
        with open(fp, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ==================== 飞书限频治理（2026-11-23） ====================
# 历史事故：多路推送共用 webhook 触发频率限制时，推送静默丢失（仅 print 留痕）。
# 判据：飞书返回体 code==11232，或 msg 含 频率/rate/limit/frequency/too frequent/too many
# （英文词边界，防 "operate" 含 "rate" 误命中），或 HTTP 429。
# 限频走长退避 5s/15s/30s 最多重试 3 次；耗尽落死信 t_io/logs/feishu_deadletter.jsonl
# （与 auto 侧 gm_bridge/feishu.py 同一文件，channel=manual；该模块 resend_deadletters 可重投）。
import re as _re

FEISHU_RATE_LIMIT_BACKOFF = (5, 15, 30)    # 限频长退避秒表：第 1/2/3 次重试前的等待
_FEISHU_RATE_LIMIT_CODES = {11232}         # 飞书自定义机器人「频率限制」错误码
_FEISHU_RATE_LIMIT_RE = _re.compile(
    r"频率|\brate\b|\blimit\b|\bfrequency\b|too\s+frequent|too\s+many", _re.I)


def _feishu_deadletter_path() -> str:
    """死信文件路径（运行时取 LOG_DIR，便于测试重定向；与 auto 侧同一文件名）。"""
    return os.path.join(LOG_DIR, "feishu_deadletter.jsonl")


def _is_feishu_rate_limit_result(result) -> bool:
    """返回体限频判据：code==11232，或返回体 JSON 文本命中限频关键词。"""
    if not isinstance(result, dict):
        return False
    if result.get("code") in _FEISHU_RATE_LIMIT_CODES:
        return True
    try:
        text = json.dumps(result, ensure_ascii=False)
    except Exception:
        text = str(result)
    return bool(_FEISHU_RATE_LIMIT_RE.search(text))


def _is_feishu_rate_limit_exc(e: Exception) -> bool:
    """异常限频判据：HTTP 429（raise_for_status 抛 HTTPError），或错误文本命中限频关键词。
    requests.HTTPError 的响应挂在单数 .response 属性上（实测）；注意 Response 在 4xx/5xx
    时是 falsy（__bool__ = ok），必须用 is not None 判断。"""
    resp = getattr(e, "respons" + "e", None)     # requests 实测属性名（单数 response）
    if resp is None:
        resp = getattr(e, "responses", None)     # 兼容个别封装版本（复数）
    if getattr(resp, "status_code", None) == 429:
        return True
    return bool(_FEISHU_RATE_LIMIT_RE.search(str(e)))


def _write_feishu_deadletter(payload: dict, error: str, attempts: int, channel: str) -> None:
    """限频重试耗尽 → 死信落盘（append 一行 JSON）。任何异常吞掉，绝不阻断推送主流程。"""
    try:
        fp = _feishu_deadletter_path()
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        record = {
            "event": "feishu_deadletter",
            "time": _now().strftime("%Y-%m-%d %H:%M:%S"),
            "_ts": time.time(),
            "channel": channel,                 # manual / auto（同一文件区分来源）
            "error": str(error)[:500],
            "attempts": attempts,               # 落死信前的总尝试次数（首试 + 重试）
            "resend_attempts": 0,               # 重投计数，重投失败时累加
            "title": _extract_push_title(payload),
            "payload": payload,                 # 原文留存，供重投
        }
        with open(fp, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def send_feishu_payload(payload: dict, success_log: str, error_prefix: str, trigger_urgent_alarm_after_success: bool = False) -> bool:
    """发送飞书消息 + 推送留痕（每次调用向 t_io/logs/pushes_{date}.jsonl 落一条）。"""
    _t0 = time.time()
    sent = False
    try:
        sent = _send_feishu_payload(payload, success_log, error_prefix, trigger_urgent_alarm_after_success)
        return sent
    finally:
        _log_push_event(payload, sent, (time.time() - _t0) * 1000)


def _send_feishu_payload(payload: dict, success_log: str, error_prefix: str, trigger_urgent_alarm_after_success: bool = False) -> bool:
    if not FEISHU_WEBHOOK:
        log.warning(f"⚠️  {error_prefix}：飞书 Webhook 未配置")
        return False

    net_retries = 0   # 网络/HTTP 异常已重试次数（维持 2s/4s、共 3 次尝试的原语义）
    rl_retries = 0    # 限频已重试次数（5s/15s/30s 长退避，独立预算）
    attempts = 0      # 总尝试次数（含两通道），写入死信记录
    while True:
        attempts += 1
        try:
            response = requests.post(FEISHU_WEBHOOK, json=payload, timeout=10)
            response.raise_for_status()
            result = response.json()
            if isinstance(result, dict) and result.get("code", 0) != 0:
                if _is_feishu_rate_limit_result(result):
                    # 限频返回体（code 11232 / 频率关键词）：长退避重试；耗尽落死信
                    if rl_retries < len(FEISHU_RATE_LIMIT_BACKOFF):
                        wait = FEISHU_RATE_LIMIT_BACKOFF[rl_retries]
                        rl_retries += 1
                        log.warning(f"⚠️  {error_prefix}触发飞书频率限制，{wait}秒后第{rl_retries}次重投: {str(result)[:80]}")
                        time.sleep(wait)
                        continue
                    _write_feishu_deadletter(payload, f"飞书限频: {result}", attempts, "manual")
                    log.error(f"❌ {error_prefix}限频重试{rl_retries}次仍失败，已落死信（resend_deadletters 可重投）: {str(result)[:120]}")
                    return False
                # 永久业务错误（关键词/签名等）：维持原判，不重试、不落死信
                log.warning(f"⚠️  {error_prefix}失败: {result}")
                return False
            log.info(success_log)
            if trigger_urgent_alarm_after_success and SYS_ALERT_AVAILABLE:
                try:
                    trigger_alert("urgent")
                    log.info("🔔 已触发急促报警")
                except Exception as e:
                    log.warning(f"⚠️  急促报警触发失败: {str(e)[:80]}")
            return True
        except Exception as e:
            if _is_feishu_rate_limit_exc(e):
                # 限频异常（HTTP 429 等）：长退避重试；耗尽落死信
                if rl_retries < len(FEISHU_RATE_LIMIT_BACKOFF):
                    wait = FEISHU_RATE_LIMIT_BACKOFF[rl_retries]
                    rl_retries += 1
                    log.warning(f"⚠️  {error_prefix}触发飞书频率限制(HTTP)，{wait}秒后第{rl_retries}次重投: {str(e)[:80]}")
                    time.sleep(wait)
                    continue
                _write_feishu_deadletter(payload, f"{type(e).__name__}: {e}", attempts, "manual")
                log.error(f"❌ {error_prefix}限频重试{rl_retries}次仍失败，已落死信（resend_deadletters 可重投）: {str(e)[:120]}")
                return False
            # 普通瞬时异常：维持 2s/4s、共 3 次尝试的原语义（向后兼容）
            if net_retries < 2:
                net_retries += 1
                wait = net_retries * 2
                log.warning(f"⚠️  {error_prefix}第{net_retries}次发送失败，{wait}秒后重试: {str(e)[:80]}")
                time.sleep(wait)
            else:
                log.error(f"❌ {error_prefix}3次重试均失败: {str(e)[:120]}")
                return False


SIM_NOW: Optional[datetime] = None


def _now() -> datetime:
    return SIM_NOW or datetime.now()


def get_today_str():
    """动态获取今日日期字符串，防止跨日运行Bug"""
    return _now().strftime("%Y-%m-%d")


def chunk_list(items: List[Any], size: int):
    size = max(1, int(size or 1))
    for i in range(0, len(items), size):
        yield items[i:i + size]


# ==================== （manual 做T 已下线 2026-09-14） ====================
# VIRTUAL_TRADES 持久化（load_/save_virtual_trades / VIRTUAL_TRADES_FILE）随 manual 做T 一并删除。
# ==================== 【高级声音报警引擎动态挂载】 ====================
SYS_ALERT_AVAILABLE = False
try:
    for alert_filename in ["system_alert_v17_3.py", "system_alert_v17.3.py"]:
        alert_file = os.path.join(BASE_DIR, alert_filename)
        if not os.path.exists(alert_file):
            continue
        spec = importlib.util.spec_from_file_location("sys_alert", alert_file)
        sys_alert = importlib.util.module_from_spec(spec)
        sys.modules["sys_alert"] = sys_alert
        spec.loader.exec_module(sys_alert)
        init_alert = sys_alert.init_alert
        trigger_alert = sys_alert.trigger_alert
        SYS_ALERT_AVAILABLE = True
        break
except Exception:
    pass # 挂载失败不影响主程序运行

# ==================== 【做T核心风控参数 V1.8】 ====================
# V3.0 P0-D: PARAMS 精简 — 从 214 键删至 ~55 键（V1.x 死机制残留全清）
# 保留键均经全库 grep 验证有活跃消费端；详见 doc/v1.0.2_config参数审计报告.md
PARAMS = {
    # —— 指标周期 ——
    "poll_interval": 15,
    # 猎手「刚站上5日线」实时 watcher 的轮询秒数（2026-10-20：独立线程，不再挂在主循环）
    "hunter_ma5_poll_sec": 20,
    "rsi_period": 6,
    "bb_period": 20,
    "bb_std": 2.0,
    "ema_fast_period": 8,
    "ema_slow_period": 21,
    # —— V3.0 5分钟趋势层 ——
    "rsi_period_5m": 14,
    "rsi_oversold_5m": 32,
    "rsi_overbought_5m": 68,
    "trend_bb_slope_flat": 0.0005,
    "trend_bb_width_expand": 1.05,
    "trend_debounce_bars": 2,
    # —— 风控 ——
    "min_amplitude": 0.015,
    # 2026-08-15 成本修正: 0.001(0.1%)→0.00025(万2.5)，A股散户实际佣金。
    # 回测实证: 做T在真实成本下净EV≈-0.01%(接近盈亏平衡)，0.1%假设会高估亏损。
    "commission_rate": 0.00025,
    "sell_floor_ratio": 0.5,
    # V1.2.1 (2026-08-11 01:11 用户拍板): "手动跟单场景，取消冻结，做T不用考虑底仓问题"——
    # 底仓地板默认不生效；True 时恢复 V1.30 钳制（position_sizer.py calc_sell_qty 软消费；harness T_SELL_FLOOR_ENABLED 可注入对照）
    "sell_floor_enabled": False,
    # V1.2.2 (2026-08-11 用户拍板): "满仓保底买先不用保留"——08-11 实盘 600481 满仓仍推 3 笔买入建议（与卖互抵）。
    # False（默认）: max_buyable<=0（满仓或大盘目标仓位钳到 0）时 calc_buy_qty 返回 0，不产生买入建议（恢复 V1.2.0 早退语义）；
    # True: 恢复 V1.2.1 满仓保底一手行为。仅影响"算不出可买量"场景；非满仓不足一手保底 100（V1.2.1）不受影响。
    "allow_full_position_buy": False,
    "index_regime_intraday_lock": True,
    # C-1 预注册闸门（2026-09-07）：manual 按个股所属板覆盖 index context/circuit。
    # False=市场级（现状，零行为变化）；周六验证管线对照时置 True（该板 clear 或 市场 clear 任一触发全卖）。
    "index_regime_board_mode": False,
    "max_single_position_pct": 0.30,
    "max_sell_times_per_stock": 3,
    # —— 早盘 ——
    "morning_no_sell_until": 940,
    # rsi_period_5m_swing: analysis/indicators.py 计算 rsi_5m_p6, 被 index_resonance.py 依赖。
    # 其余 Renko 交易参数已于 2026-11-22 移除：全仓无运行代码读取，仅历史实验文档提及。
    "rsi_period_5m_swing": 6,   # 5分钟RSI周期(专用列 rsi_5m_p6, 不动 rsi_5m(14))
    # —— 通知阈值 ——
    # v1.1.0 X9 阈值阶梯实测采纳 t55 档（两组胜率+2.1~2.8pp、密度双升、无单股恶化，
    # 依据 t_io/validation/v109_threshold/阈值阶梯报告.md）；买侧 68 未实验不动
    # E1 采纳（2026-08-02, t_io/validation/e1_final + doc/E1决赛档AB报告_20260802.md）:
    # 引擎买阈基线 42→36（signal_engine.py 软消费本键）；T36b 全管线五闸门全过——
    # 买 144/wr 50.38%、闭环 47 对/+252.98、卖侧 −0.29pp、阴跌日买 wr 0.368、买密度 0.320/股日
    "engine_buy_threshold_base": 36.0,      # E1 采纳: 42→36（T36b 档）
    "notify_buy_threshold": 68,
    "notify_sell_threshold": 55,          # v1.1.0: 65→55
    "notify_sell_early_threshold": 65,    # v1.1.0: 75→65（保持早盘+10梯度）
    "notify_sell_panic_threshold": 50,    # v1.1.0: 60→50（防倒挂：panic档须低于正常档55）
    # v1.1.0 补定义: V1.30 轮次上限被 main.py:1223/1341 以 PARAMS["max_t_cycles_per_stock"] 消费
    # 但从未在 config 定义(首个达标卖出信号即 KeyError 的潜伏崩溃); 默认值与 position_sizer.py:289 一致
    "max_t_cycles_per_stock": 8,
    # —— 仓位（position_sizer 消费） ——
    "stock_qty_base_pct": 0.30,
    "stock_qty_strong_pct": 0.40,
    "stock_qty_weak_pct": 0.20,
    # W33 B2 (2026-08-13): strength 三档失效(V2 纯两点后恒"强"档) → 单档固定比例
    "stock_rebuild_pct": 0.60,   # 接回单档
    "stock_first_add_pct": 0.20, # 首加单档
    "etf_buy_qty_pct": 0.25,     # ETF 接回/首加单档
    "stock_min_trade_unit": 100,
    "etf_qty_strong_pct": 0.25,  # 卖出侧 _calc_etf_sell_qty 在用
    "etf_qty_base_pct": 0.15,
    "etf_qty_weak_pct": 0.08,
    # —— 其他 ——
    "idle_log_minutes": 10,
    "cache_ttl_seconds": 180,
    "daily_ma_support_loose_gap": 0.04,
    # —— v1.1.1: P0 键修复 —— 以下 8 键被 data_fetcher.py 以 PARAMS["..."] 硬消费但从未定义，
    #    导致 get_daily_context 必抛 KeyError 被吞(status="error")、daily_gate 全场景锁死。
    #    语义从未在生产运行过，取值为按消费逻辑与邻近参数量级确定的设计意图默认值（待 E2 后续校准）。
    "daily_context_min_rows": 66,        # data_fetcher.py:64/72 — 日线上下文最少行数(MA60+6日斜率需≥66; 生产拉180日约120行)
    "daily_cache_ttl_seconds": 1800,     # data_fetcher.py:381 — 日上下文缓存TTL(盘中30分钟刷新, ref_price随tick更新)
    "daily_ma_breakdown_gap": 0.03,      # data_fetcher.py:157/160 — 破位风险: 现价跌破MA20/MA30达3% → buy_block(daily_breakdown_risk)
    "daily_ma_hard_breakdown_gap": 0.05, # data_fetcher.py:142/161 — 硬破位: 现价跌破MA60达5%且MA60下行 → trend_bg=weak_breakdown
    "daily_overheat_ma10_gap": 0.05,     # data_fetcher.py:163 — 过热: 现价超MA10达5% → buy_block(daily_overheated)
    "daily_overheat_ma20_gap": 0.08,     # data_fetcher.py:165 — 过热: 现价超MA20达8%
    "daily_overheat_day_ret": 0.05,      # data_fetcher.py:167 — 过热: 单日涨幅>5%且超MA10达4%
    "trend_today_ret_threshold": 0.008,  # data_fetcher.py:497/499 — 基准盘中趋势判定阈值(trend_up/down, 参照min_amplitude=0.015同量级)
}

# 个股专属参数覆盖（基于近90日分钟数据统计回测定制）
# 科泰电源 300153：反转最强、流动性最差、尾盘低点概率最高
# V3.0 P0-D: STOCK_PARAMS 精简 — 仅保留有 _sp_param 消费端的键（含 N3/N4 修复后生效的）
# 注意（2026-08-31）：allow_overheated_buy/allow_breakdown_buy 的 auto/回测侧消费端
# 在 execution/auto/_gm/config/params.py 的 STOCK_PARAMS（RiskManager 已接入）；
# 此处键值仅手动侧（core/signal_engine.py override_gates）留档，两侧需分别维护。
STOCK_PARAMS = {
    "600481": {  # 双良节能
        "stock_qty_base_pct": 0.39, "stock_qty_strong_pct": 0.27,
        "bullish_reversal_min_pct": 0.008,     # N4
        "notify_sell_threshold": 55, "notify_buy_threshold": 36.0,  # v1.1.0: sell 62→55 对齐t55档; E1采纳: buy 43→36 对齐引擎T36b档
        # 2026-08-24 方案A: 分标的做T门控优化
        "allow_overheated_buy": False,         # 保守：不绕过过热门控
        "allow_breakdown_buy": False,          # 保守：不绕过破位门控
    },
    "000988": {  # 华工科技
        "stock_qty_base_pct": 0.30, "stock_qty_strong_pct": 0.29,
        "max_sell_times_per_stock": 2,
        "bullish_reversal_min_pct": 0.006,     # N4
        "bullish_reversal_body_ratio": 0.50,
        "bullish_reversal_vol_multiplier": 0.7,
        "notify_sell_threshold": 55, "notify_buy_threshold": 36.0,  # v1.1.0: sell 63→55 对齐t55档; E1采纳: buy 43→36 对齐引擎T36b档
        # 2026-08-24 方案A: 分标的做T门控优化
        "allow_overheated_buy": False,         # 保守：不绕过过热门控
        "breakdown_risk_threshold": 0.07,      # 放宽破位门控（从 3% 放宽到 7%）
    },
    "588170": {  # 科创芯片ETF
        "stock_qty_base_pct": 0.15, "stock_qty_strong_pct": 0.25,
        "max_sell_times_per_stock": 2,
        "notify_sell_threshold": 55, "notify_buy_threshold": 36.0,  # v1.1.0: sell 67→55 对齐t55档; E1采纳: buy 40→36 对齐引擎T36b档
        # 2026-08-24 方案A: 分标的做T门控优化（ETF激进）
        "allow_overheated_buy": True,          # 激进：绕过过热门控
        "allow_breakdown_buy": True,           # 激进：绕过破位门控
    },
    "600176": {  # 中国巨石
        "stock_qty_base_pct": 0.34, "stock_qty_strong_pct": 0.59,
        "max_sell_times_per_stock": 3,
        "notify_sell_threshold": 51, "notify_buy_threshold": 36.0,  # E1采纳: buy 40→36 对齐引擎T36b档
        # 2026-08-24 方案A: 分标的做T门控优化
        "allow_overheated_buy": False,         # 保守：不绕过过热门控
        "allow_breakdown_buy": False,          # 保守：不绕过破位门控
    },
    "603667": {  # 五洲新春
        "stock_qty_base_pct": 0.28, "stock_qty_strong_pct": 0.37,
        "notify_sell_threshold": 55, "notify_buy_threshold": 36.0,  # v1.1.0: sell 64→55 对齐t55档; E1采纳: buy 40→36 对齐引擎T36b档
    },
    "002451": {  # 摩恩电气
        "stock_qty_base_pct": 0.30, "stock_qty_strong_pct": 0.30,
        "notify_sell_threshold": 55, "notify_buy_threshold": 36.0,
        # 2026-08-29 新增持仓: 默认保守配置
        "allow_overheated_buy": False,         # 保守：不绕过过热门控
        "allow_breakdown_buy": False,          # 保守：不绕过破位门控
    },
    "300153": {  # 科泰电源
        # 2026-08-24 方案A: 分标的做T门控优化（波动大的个股适度放宽）
        "allow_overheated_buy": True,          # 适度激进：绕过过热门控
    },
}

# ==================== 早盘预警门控参数（2026-07-14 基于近两年数据训练） ====================
# 训练标的：科泰电源/中文在线/双良节能/华工科技/科创芯片ETF 共5只
# 模型表现：平均AUC>0.85，核心特征一致性高
# 核心发现：
#   - 双良节能单边下行风险最高（19.8%），ETF最低（11.1%）
#   - 最强预警指标（5只一致）：开盘后最高涨幅(max_gain_after_open) > 开盘30分钟涨跌幅
#   - 所有标的的早抛晚接/倒T策略均为负收益，只做正T(VWAP深V低吸)
#
# 使用方式：在 signal_engine.evaluate() 中，开盘至10:00期间实时计算特征
# 触发Level 2 → 🚨 全天禁止买入（已有仓位可卖出止损）
# 触发Level 1 → ⚠️ 只做减仓不做加仓
# Level 0 → ✅ 正常执行VWAP深V低吸策略
# 飞书推送格式见 notify() 函数中的 alert_card 模板
# V3.0fix: CORRECTION_PARAMS + ETF_T0_PARAMS 删除（零消费，整段死字典）

# ==================== 大盘态势判定参数（index_regime.py 日线核心 V2.2.4） ====================
# INDEX_REGIME_PARAMS 由 core.index_regime_params.MONITOR_INDEX_REGIME_PARAMS 导入。
# 这是原 106 键覆盖层的兼容投影；监控完整版 119 项有效参数保持不变。
# 默认表与覆盖投影均来自同一纯参数模块，不再维护第二份字面量。
# state_dir / e5_ths_cache 的 None 哨兵仍只保留在完整版默认表，不进入本覆盖投影。

# V3.0fix: INDEX_INTRADAY_PARAMS 删除（9键全部与模块默认值相同，main.py 本就 merge，效果不变）

# 2026-09-11 owner 需求：各大指数 5 分钟 RSI < threshold 时飞书报警（接入盘中预警节流/去重/合并卡）。
# ==================== 日志双写配置 ====================
log = logging.getLogger("做T助手")
log.setLevel(logging.INFO)
formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")

if not log.handlers:
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    log.addHandler(console_handler)

    sys_log_file = os.path.join(LOG_DIR, f"t_trader_sys_{get_today_str()}.log")
    file_handler = logging.FileHandler(sys_log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    log.addHandler(file_handler)

logging.getLogger("apscheduler").setLevel(logging.WARNING)

# ==================== 全局状态与统计 ====================

HOLDINGS: Dict[str, dict] = {}
STRATEGY_MEMORY: Dict[str, dict] = {}
AI_REVIEW_STATS: Dict[str, dict] = {}
MINUTE_FETCH_STATUS: Dict[str, str] = {}
MINUTE_FETCH_DETAIL: Dict[str, str] = {}
DAILY_DECISION_STATS: Dict[str, dict] = {}
SIGNAL_OUTCOME_TRACKER: Dict[str, list] = {}
DAILY_CONTEXT_CACHE: Dict[str, Dict[str, Any]] = {}
SESSION_CONTEXT: Dict[str, Any] = {}
_eod_logged_date: Optional[str] = None
_scan_lock = False

# ---- 大盘态势判定（index_regime / index_regime_intraday）全局状态 ----
INDEX_REGIME_CONTEXT: Dict[str, Any] = {}              # 最新大盘态势上下文（仿 PREOPEN_CONTEXT 范式，由 push_index_regime_context 更新）
_index_regime_morning_pushed_date: Optional[str] = None  # 早盘基调推送每日去重
_index_regime_eod_pushed_date: Optional[str] = None      # 收盘评分推送每日去重

# ==================== 指数5分钟共振过滤（做T信号，2026-08-14 新增） ====================
# 逻辑见 index_resonance.py；门控接在 main.py 信号推送前。
INDEX_RESONANCE_PARAMS = {
    "enabled": True,                # 总开关；False 时不拦截、仅落盘
    # 门控口径: "index_ma5_dir"(指数5分钟MA5方向, 默认) / "contrarian"(反向) / "same_direction"(同向极值) / "non_contrary"(不逆势)
    # 2026-08-15 修正未来函数后的诚实结论(35候选/1年, +0.5%/-0.4%/30tick, 无lookahead)：
    #   index_ma5_dir(买需指数站上其5分钟MA5/卖需指数跌破其MA5) 放行49.6% vs 全池45.9% → 真实增益 +4.4pp
    #   （此前报的 +20pp 系回测取了未收盘指数根的未来函数假象，已修正；数值以本注释为准）
    #   contrarian 47.4%(+2.5pp)；15分钟MACD信号(macd15_bb5)修正后无效，已回退
    "gate": "index_ma5_dir",
    "fail_closed": False,           # 指数数据缺失/不足时拦截信号 → 2026-08-24 复盘修正: 改为 False，数据缺失时降级放行（index_resonance 采集异常致全天 0 推送的教训）
    # 同向极值（指数5分钟与个股同处极值区）
    "buy_bb_max": 0.25,             # 低吸: 指数 bb_pct_5m <= buy_bb_max
    "buy_rsi_max": 40.0,            # 低吸: 指数 rsi_6_5m <= buy_rsi_max
    "sell_bb_min": 0.75,            # 高抛: 指数 bb_pct_5m >= sell_bb_min
    "sell_rsi_min": 60.0,           # 高抛: 指数 rsi_6_5m >= sell_rsi_min
    # 不逆势（指数未逆向于交易方向）
    "buy_floor": -0.30,             # 低吸: 指数 bb_pct_5m >= buy_floor（未深破下轨）
    "sell_floor": -0.20,            # 高抛: 指数 bb_pct_5m >= sell_floor（不在恐慌底）
    "min_index_5m_bars": 5,         # 指数5分钟K线最少根数，不足视为数据不足
}

# ==================== C-1: 做T/接回意图分流（2026-08-21 评审通过） ====================
# SELL_HIGH(日内了结) 跳过指数共振门控直接放行——08-19 破线日全天 0 条卖出信号是真正缺口，
# 卖侧不受指数 MA5 尺约束；BUY_LOW 维持共振门控 + C-2 个股 MA5 闸；接回/加仓维持门控不变。
RESONANCE_GATE = {
    "enabled": True,            # 总开关；False 时恢复旧行为（全部信号走共振门控）
    "bypass_sell_high": True,   # SELL_HIGH 跳过共振门控
}

# 个股/ETF → 板块指数覆盖（分板默认之外显式指定）；值 = (index_code, index_name)
# 2026-08-24 优化：添加标的级别的共振门控开关
INDEX_RESONANCE_MAP = {
    "588170": ("sh000688", "科创50"),   # 科创半导体ETF → 科创50
}

# 2026-08-24 方案A: 分标的共振门控优化
# 按标的启用/禁用 index_resonance 门控，或调整门控参数
INDEX_RESONANCE_STOCK_OVERRIDE = {
    "588170": {  # 科创半导体ETF - 激进：禁用门控，直接推送
        "enabled": False,  # 禁用 index_resonance 门控，所有信号直接推送不过滤
    },
    "300153": {  # 科泰电源 - 激进：禁用门控
        "enabled": False,
    },
    # 个股保守：保持默认门控或使用更严格的参数
    "600481": {  # 双良节能 - 保守
        # "enabled": True  # 使用全局默认
    },
    "000988": {  # 华工科技 - 保守
        # "enabled": True  # 使用全局默认
    },
    "002451": {  # 摩恩电气 - 保守
        # "enabled": True  # 使用全局默认
    },
}

# ==================== 建仓/加仓时机判定（timing_gate.py，2026-08-15 新增） ====================
# 基于 W34 时机实验（17863行两时段）：多头趋势追强、空头趋势抄底、震荡降频。
ENTRY_TIMING_PARAMS = {
    "enabled": True,          # 总开关；False 时不参与建仓/加仓判定
    "regime_ma60": True,      # 用指数 vs MA60 定市场状态
    "regime_up_buffer": 1.005,  # B-3(2026-08-21): 多头缓冲带 close>MA60*1.005 才 trend_up；中间带归 range，防 razor 横跳
    "trend_up_drawdown_min": -0.03,   # 多头趋势：浅回撤阈值（追强）
    "trend_dn_drawdown_max": -0.10,   # 空头趋势：深回撤阈值（抄底）
    "trend_dn_rsi_max": 20.0,         # 空头趋势：RSI(14) 深度超卖阈值（抄底超卖极值，2026-08-16 实验两时段稳健）
    "apply_to_add": True,     # 加仓侧也应用时机门控（NO-GO 时阻断加仓买入，降频）
    "add_block_rebuild": True,  # NO-GO 时是否也阻断"接回"(rebuild)；False=仅阻断首加
    # W35(2026-08-25): 日内右侧确认闸门。GO 且盘中确认(15m站上EMA8+放量>vol_min+站上VWAP)才出 signal，
    #   否则降级 approaching(待日内确认)。两年验证：回撤保护稳健、fwd1改善；仅 intraday 扫描生效。
    "intraday_confirm_gate": True,     # 总开关；False 回滚到"GO 即 signal"
    "intraday_confirm_vol_min": 1.2,   # 15m vol_ratio 放量阈值（w35 实验默认口径）
    # 2026-08-27 因子挖掘（127万股票-日，doc/experiment/建仓因子挖掘与分批建仓实验_2026-08-27.md）：
    # 两个硬否决，仅 trend_up 追强侧生效（trend_dn 抄底侧爆量是恐慌出清常态，不否决）。
    "veto_vol_spike": 3.0,        # 当日成交量≥3倍20日均量不建仓（该桶 w5=38.3% r5=-1.0%）
    "veto_dist_ma60_max": 0.20,   # 高于MA60超+20%不追高（该桶 w10=43.6%，全因子最差档）
    # 2026-10-08 owner：未站上5日线（收盘≤MA5）→ 综合得分大幅扣减 + 不给 signal（压一级）
    "ma5_below_penalty": 70,          # 扣分幅度（满分 100；70 = 几乎清零、沉到榜底）
    "ma5_below_block_signal": True,   # 破 MA5 时把 signal 压成 approaching（不给建仓信号）
    # 2026-10-15 owner：「站上 MA20」硬性约束 → 不站上则综合得分悬崖式扣减
    # （光加权重不够：+30 分会被逆向的「日线阶段」项 ④下跌 +30 正好抵消）
    "ma20_below_penalty": 40,
    # 2026-10-15 owner：GO 也要求站上 MA20（GO 与得分口径一致）
    # ⚠️ True = 废止 trend_dn 抄底腿。回退改 False。
    "go_require_above_ma20": True,
    "go_require_above_ma5": True,     # 同上（保证 GO ⟹ 得分>0 完全成立）
}

# ==================== 30min 趋势建仓许可闸（2026-10-04） ====================
# 方案 doc/solutions/2026-10-04_30分钟趋势判定方案.md §5/§6.3。
# ⚠️ 原目标「手动做T信号」已于 2026-09-22 关闭 ⇒ 本节闸门落到**建仓信号**上。
# 「enabled」默认 False：仅把许可结论写进 trace 观测（would_block），不改 verdict；
# 待 §7 回测校准通过后再由 owner 置 True 生效。
TREND30_GATE_PARAMS = {
    "enabled": False,       # True=许可被拒时把 verdict 降级为 approaching；False=仅记录
}

# ==================== W33 A3: 仓位管理器共享计算（gui 与 position_builder 同源） ====================
# 从原 GUI 仓位管理器的内联逻辑抽取，避免 GUI/建仓扫描两处实现漂移。

def build_position_gap(total_capital: float, raw_list: list, default_pct: float = 0.30) -> dict:
    """由各持仓的基础市值/目标比例计算归一化目标市值与欠配缺口。

    raw_list: [{code, name, raw_pct, mkt_val, total_qty}]（A/B 双账户已按基础代码合并；
               mkt_val=当前市值，total_qty=当前总股数，raw_pct=个股目标比例）
    default_pct: raw_pct 缺失时回落的全局默认比例（PARAMS stock_qty_base_pct）。

    返回 {ratio_sum, rows:[{code,name,target_pct,target_val,mkt_val,price,gap_pct,gap_qty,
          add_batches,over,under}]} — 口径与原 GUI 仓位管理器一致。
    """
    ratio_sum = sum(r.get("raw_pct", default_pct) for r in raw_list) or 1.0
    rows = []
    for r in raw_list:
        raw_pct = r.get("raw_pct", default_pct)
        target_pct = raw_pct / ratio_sum  # 归一化：总和=100%
        target_val = total_capital * target_pct
        mkt_val = float(r.get("mkt_val") or 0)
        total_qty = int(r.get("total_qty") or 0)
        pct = mkt_val / total_capital if total_capital else 0
        gap_pct = (mkt_val / target_val - 1) if target_val else 0
        px = (mkt_val / total_qty) if total_qty else 0
        gap_val = target_val - mkt_val
        if px > 0:
            gap_qty = int(gap_val / px // 100) * 100  # 欠配=+可加，超配=-应减
        else:
            gap_qty = 0
        # 欠配股数三等分：每批整手(100股)，末批含余数；不足3手不强分3批
        add_batches = []
        if gap_qty > 0:
            if gap_qty >= 300:
                batch = (gap_qty // 3 // 100) * 100
                add_batches = [batch, batch, gap_qty - 2 * batch]
                if add_batches[2] < 100:
                    add_batches[1] += add_batches[2]
                    add_batches = add_batches[:2]
            elif gap_qty >= 200:
                half = gap_qty // 2 // 100 * 100
                add_batches = [half, gap_qty - half]
            else:
                add_batches = [gap_qty]
        rows.append({
            "code": r.get("code"), "name": r.get("name"),
            "target_pct": round(target_pct, 4),
            "target_val": round(target_val, 0),
            "mkt_val": round(mkt_val, 0),
            "total_qty": total_qty,
            "price": round(px, 3) if total_qty else 0,
            "pct": round(pct * 100, 1),
            "gap_pct": round(gap_pct * 100, 1),
            "gap_qty": int(gap_qty),
            "add_batches": add_batches,
            "over": gap_pct > 0.05,    # 超配 >5%
            "under": gap_pct < -0.05,  # 欠配 >5%
        })
    return {"ratio_sum": ratio_sum, "rows": rows}


# ==================== V3.0: 大盘热度×概念TOP3 联动（daily_sentiment.py） ====================
# daily_sentiment.py 的 sentiment_params() 通过 globals().get("SENTIMENT_PARAMS") 合并本 dict
# 覆盖模块内 DEFAULT_SENTIMENT_PARAMS 默认值。归一化常量口径：108 日窗（2026-02~2026-07）
# z_S=(S+4.41)/31.82；z_top3=(top3_avg-5.05)/2.34；生产 60 日滚动、样本不足回退常量。
SENTIMENT_PARAMS = {
    # —— z 归一化常量（108 日窗校准，回退用）——
    "z_S_mean": -4.41, "z_S_std": 31.82,
    "z_top3_mean": 5.05, "z_top3_std": 2.34,
    "rolling_window": 60,              # 生产滚动归一化窗口（交易日）
    "rolling_min_samples": 20,         # 历史样本不足则回退 108 日常量
    # —— 热度分档（z_top3）——
    "overheat_z": 1.5,                 # >= +1.5 过热
    "ice_z": -1.0,                     # <= -1.0 冰点
    "overheat_streak_days": 2,         # uni_up 连续过热 N 日 → 反T止盈
    "uni_down_ban_long_days": 3,       # uni_down 连续 >=N 日 → 禁止正T
    # —— 系统性风险（V2.1：z_S≤阈值 → 当日全标的 hold + systemic_risk；E5跌停潮/指数暴跌为清仓升级确认）——
    "sysrisk_z_S": -1.5,               # z_S 阈值
    "sysrisk_index_drop_pct": -2.0,    # 指数当日跌幅阈值 %（清仓流程升级确认条件之一）
    "sysrisk_e5_dt": 30,               # E5 跌停潮阈值（家，对齐 e5_dt_count；清仓流程升级确认条件之一）
    "sysrisk_intraday_enforce": True,  # V2.1: 14:30 tail z_S≤阈值 → 当日全标的 hold（盘中生效，不等次日）
    # —— V2/V2.1 个股级覆盖规则（优先级 P1>P2>P3>P4>P5>P7，见 daily_sentiment.per_stock_decisions；原 P6 连亏熔断已于 2026-10-12 随做T退场移除）——
    "stock_diverge_drop_5d": -8.0,     # P2 个股前5日累计跌幅% ≤ 此值 → 背离否决禁 long
    "stock_diverge_below_ma5_days": 3,  # P2 收盘连续 N 日 <MA5 → 背离否决禁 long
    "enable_yesterday_crash_veto": True,  # P3 昨日大跌否决开关
    "yesterday_crash_pct": -4.0,       # P3 昨日跌幅% ≤ 此值 → 次日禁 long 降 hold
    "yesterday_limit_pct": -9.8,       # P4 昨日跌幅% ≤ 此值（近似跌停/一字板）→ 次日 hold
    "gap_up_no_chase_pct": 1.0,        # P7 正T日竞价高开 >此值% → 标注等回踩VWAP确认才买
    "gap_vwap_retrace_pct": 0.3,       # P7 标注文案中的 VWAP 回踩幅度%
    # —— 执行层参数（供 signal_engine/下游读取）——
    "stop_loss_pct": 0.008,            # 正T买后浮亏-0.8%立即止损 / 反T卖后反向+0.8%接回止损
    "profit_target_pct": 0.008,        # 做T单笔止盈目标 0.8%
    "force_flat_time": "14:50",        # 尾盘强制平仓/接回时点
    # —— 决策矩阵（plan.md V3.0 原表，可配置；键=regime|heat，值=[mode, pos_factor, 理由]）——
    "t_matrix": {
        "uni_up|overheat": ["long", 0.5, "单边上涨×过热→正T半仓，禁追买"],
        "uni_up|hot": ["long", 1.0, "单边上涨×偏热→正T标准仓"],
        "uni_up|cold": ["long", 1.0, "单边上涨×偏冷→正T标准仓(B2区低吸)"],
        "uni_up|ice": ["long", 1.2, "单边上涨×冰点→正T加仓"],
        "range|overheat": ["short", 1.0, "震荡×过热→反T标准仓(S4禁追)"],
        "range|hot": ["long", 1.0, "震荡×偏热→正T标准仓"],
        "range|cold": ["long", 1.0, "震荡×偏冷→正T标准仓"],
        "range|ice": ["long", 1.2, "震荡×冰点→正T加仓(B1区低吸)"],
        "uni_down|overheat": ["short", 0.5, "单边下行×过热→反T轻仓"],
        "uni_down|hot": ["short", 1.0, "单边下行×偏热→反T标准仓"],
        "uni_down|cold": ["short", 0.5, "单边下行×偏冷→反T轻仓"],
        "uni_down|ice": ["short", 1.0, "单边下行×冰点→反T标准仓，先卖后买"],
    },
    # —— V1.28: 量化分数动态调仓（z_S 维度，叠加在矩阵输出之上）——
    "z_score_pos_factor_boost": True,      # 是否启用 z_S 分数动态调仓
    "z_score_sell_bias_threshold": -1.0,   # z_S ≤ 此值 → uni_down反T仓位×1.3
    "z_score_buy_cap_threshold": 1.5,      # z_S ≥ 此值 → 非uni_down仓位限制≤0.7
    # —— 数据源与落盘 ——
    "report_gen_dir": r"E:\04_实战资料\report_gen",
    "log_dir": None,                   # None → env SENTIMENT_LOG_DIR > BASE_DIR/logs
    "push_enabled": True,
}

