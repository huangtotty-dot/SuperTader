# coding=utf-8
r"""
gm_bridge/watcher.py — 事件桥监听进程（去重/限流/心跳监控/旁路风控/飞书推送）

独立进程，通过 tail 事件文件实现实时通知。
不与 gm3 策略进程耦合——watcher 挂掉不影响交易。

使用方式:
  python gm_bridge/watcher.py [--date YYYYMMDD]

依赖:
  - E:\06_T\config.py 的 send_feishu_payload（若不可用则降级为 print）
"""

import json
import os
import sys
import time
import signal
from datetime import datetime, timedelta
from typing import Dict, Set, Optional
try:
    from core.diag_metrics import swallow as _swallow
except ImportError:  # 路径未就绪的极端环境：计数降级为空操作，绝不崩主链（P1-6）
    def _swallow(*_a, **_k):
        return None

# ── 桥路径（0806 迁移：与手工做T系统分离，统一由 writer 决定） ──
try:
    from writer import BRIDGE_DIR, _events_path, _heartbeat_path
except ImportError:  # python -m gm_bridge.watcher 方式启动
    from gm_bridge.writer import BRIDGE_DIR, _events_path, _heartbeat_path

# ── 股票「名称 + 代码 + 所属行业」标签（2026-10-16 owner 要求）──────────────
# owner：「发送的飞书消息，要有股票代码同时要有股票的中文名称以及所属行业」。
#
# 原实现是**硬编码 7 只**的 `STOCK_NAMES`（旧引擎时代的遗留）⇒ 2026-10-16 买入的
# 603168/600127/601118/601949 **一个都不在表里**，推出去的标题只有光秃秃的 6 位码
# （`🔵 成交 — 603168`），**行业从来没有过**。
#
# 真源改读 `t_io/rotation/industry_map.csv`（列：代码/名称/行业名称，5593 行）——
# 与 `prescreen.full_market_meta()` 和 GUI 的行业列**同一个文件**，不另建一份。
# ⚠️ 必须 **stdlib 直读 csv**：watcher 是独立进程（`python watcher.py`、cwd=execution/auto），
#    走 `core.market_data.*` 会把 pandas/facade 整条链拖进来（启动变重、且可能缺依赖）。
# ⚠️ 该表是**静态快照**：未收录/新上市的码取不到名 ⇒ **如实退回纯代码，不编造**
#    （本仓忌讳"把无数据画成有数据"）。
_META_TTL_SEC = 300          # 表几乎不变，5 分钟足够；读失败时**保留旧缓存**
_META: dict = {}             # 6 位码 -> (名称, 行业)
_META_AT = 0.0

# 兜底名表：industry_map 里没有的码（ETF/指数/未收录）。**只放确定知道的**，
# 取不到就只显示代码。588170 这类 ETF 本来就不在该表（申万行业表只含个股）。
_FALLBACK_NAMES = {
    "588170": "科创芯片ETF",
}


def _meta_path() -> str:
    """行业表路径。仓根**自解析**（勿硬编码本机路径）：
    本文件在 `execution/auto/_gm/gm_bridge/watcher.py` ⇒ 从文件本身向上 **5 层**
    （gm_bridge → _gm → auto → execution → 仓根）。⚠️ 层数错一层会**静默**落到
    `execution/t_io/...`（不存在）⇒ 标签全退化裸码——本条的单元测试就是钉这个。"""
    root = os.path.abspath(__file__)
    for _ in range(5):
        root = os.path.dirname(root)
    if os.environ.get("SUPERTRADER_ROOT"):
        root = os.environ["SUPERTRADER_ROOT"]
    return os.path.join(root, "t_io", "rotation", "industry_map.csv")


def _load_meta() -> dict:
    """读行业表 → {6位码: (名称, 行业)}。带 TTL 缓存。

    ⚠️ 读失败/文件缺失 ⇒ **保留旧缓存**（别把已知名字清空成裸码）；
    首次就失败则返回空 dict ⇒ 标签退回纯代码（降级但不崩，也不编造）。
    """
    global _META, _META_AT
    _now = time.time()
    if _META and (_now - _META_AT) < _META_TTL_SEC:
        return _META
    out = {}
    try:
        import csv
        with open(_meta_path(), encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                code = str(row.get("代码") or "").strip().zfill(6)
                if not (code.isdigit() and len(code) == 6):
                    continue
                out[code] = (str(row.get("名称") or "").strip(),
                             str(row.get("行业名称") or "").strip())
    except Exception as e:
        print(f"[watcher] 行业表读取失败（沿用旧缓存）: {type(e).__name__}: {e}")
    if out:
        _META = out
        _META_AT = _now
    return _META


def _stock_label(code: str) -> str:
    """飞书里的股票标识 → `名称(代码｜行业)`。

    降级链（**不编造**）：有名称+行业 → `名称(代码｜行业)`；只有名称 → `名称(代码)`；
    都没有 → 纯 6 位码。空 code → 空串（调用方自己会看出问题）。
    """
    _c = str(code or "").strip()
    if not _c:
        return ""
    _name, _ind = _load_meta().get(_c, ("", ""))
    if not _name:
        _name = _FALLBACK_NAMES.get(_c, "")
    if _name and _ind:
        return f"{_name}({_c}｜{_ind})"
    if _name:
        return f"{_name}({_c})"
    return _c


# ── 飞书推送（0817 内移：项目内 gm_bridge/feishu.py 优先，去除 E:\06_T 硬依赖） ──
FEISHU_AVAILABLE = False
_send_feishu = None
_send_feishu_ex = None
_FEISHU_KEYWORD = "掘金模拟盘"

try:
    try:
        from gm_bridge.feishu import send_feishu_payload as _send_feishu, FEISHU_KEYWORD as _FEISHU_KEYWORD
    except ImportError:  # 脚本方式直接运行 gm_bridge/watcher.py
        from feishu import send_feishu_payload as _send_feishu, FEISHU_KEYWORD as _FEISHU_KEYWORD
    FEISHU_AVAILABLE = True
except Exception as e:
    print(f"[watcher] 飞书不可用 ({e}), 降级为 stdout")

# 2026-10-14: 可选增强接口（带重试+错误带出）；旧 feishu 模块无此函数时回退旧调用
if FEISHU_AVAILABLE:
    try:
        try:
            from gm_bridge.feishu import send_feishu_payload_ex as _send_feishu_ex
        except ImportError:
            from feishu import send_feishu_payload_ex as _send_feishu_ex
    except Exception:
        _send_feishu_ex = None


def _log_push(title: str, content: str, level: str, sent: bool, error: str = ""):
    """推送留痕（0806 红日整改）：每次推送尝试落 pushes_YYYYMMDD.jsonl，
    C1-5 对账不再依赖做T系统共用的 sender 日志。
    2026-10-14 起失败记录附 error 字段——当日成交推送 sent=false 无任何错误信息，
    watcher stdout 又未落盘（非 ops_guard 拉起），故障完全不可观测。"""
    try:
        rec = {"time": datetime.now().isoformat(timespec="seconds"),
               "title": title, "level": level, "sent": sent,
               "content": content[:300]}
        if error:
            rec["error"] = error[:300]
        path = os.path.join(BRIDGE_DIR, f"pushes_{datetime.now().strftime('%Y%m%d')}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        _swallow("exec.gm_bridge.watcher._log_push")  # 原静默吞点：计数化（P1-6 三批），行为等价


def _push(title: str, content: str, level: str = "info") -> bool:
    """推送通知（飞书优先，不可用时 print）；每次尝试落 pushes 留痕。返回是否发送成功(sent)。"""
    if FEISHU_AVAILABLE:
        try:
            template = {"green": "green", "orange": "orange", "red": "red"}.get(level, "blue")
            card = {
                "msg_type": "interactive",
                "card": {
                    "config": {"wide_screen_mode": True},
                    "header": {
                        "title": {"tag": "plain_text", "content": title},
                        "template": template,
                    },
                    "elements": [{"tag": "markdown", "content": content}],
                },
            }
            if _send_feishu_ex is not None:
                sent, err = _send_feishu_ex(
                    payload=card, success_log="", error_prefix="watcher",
                    trigger_urgent_alarm_after_success=(level == "red"))
                sent = bool(sent)
            else:  # 旧版 feishu 模块（无 _ex）兼容回退
                sent = bool(_send_feishu(payload=card, success_log="", error_prefix="watcher",
                                         trigger_urgent_alarm_after_success=(level == "red")))
                err = ""
            _log_push(title, content, level, sent, "" if sent else err)
            return sent
        except Exception as e:
            _log_push(title, content, level, False, f"{type(e).__name__}: {e}")
            print(f"[watcher] 推送异常 {title}: {e}")
            return False
    _log_push(title, content, level, False, "feishu_unavailable")
    print(f"[watcher] {level.upper()} {title}: {content[:200]}")
    return False


# ── 去重与限流 ──
_seen_signals: Set[str] = set()
_last_push: Dict[str, float] = {}  # 同类事件 60s 不重复推
_last_heartbeat_ok = True


def _dedup_key(rec: dict) -> str:
    """去重键：event + code + action + bar"""
    return f"{rec.get('event')}|{rec.get('code','')}|{rec.get('action',rec.get('side',''))}|{rec.get('time','')}"


def _should_push(event_type: str, dedup_key: str, code: str = "") -> bool:
    # S-2(2026-08-31): 只判断可推性，防重标记由调用方在 _push 发送成功后才写入（_mark_pushed）——
    # 否则 sent=false(webhook 缺失)时 key 已写 → 该事件全天不再推（002451 拦截可见性零感知 bug）。
    if dedup_key in _seen_signals:
        return False
    now = time.time()
    _throttle_key = f"{event_type}|{code}" if code else event_type
    return now - _last_push.get(_throttle_key, 0) >= 60


def _mark_pushed(event_type: str, dedup_key: str, code: str = ""):
    """S-2: 发送成功后写防重标记（_seen_signals + 限流 _last_push）。"""
    _seen_signals.add(dedup_key)
    _throttle_key = f"{event_type}|{code}" if code else event_type
    _last_push[_throttle_key] = time.time()


# ── 旁路风控 ──
_positions: Dict[str, Dict] = {}
_cash_estimate: float = 200000


def _account_truth_today():
    """账户真源：heartbeat 尾行中的可用现金、NAV 与全量持仓；文件不可用 ⇒ None。

    2026-12-02 起仓位分母只认账户真源 NAV。撤单冻结款不等于可用现金，旧公式
    `成本市值/(可用现金+成本市值)` 会把冻结款漏出分母，制造 97% 满仓假告警。
    缺 NAV 时仍返回持仓快照，但调用方不得告警，也不回退旧公式。
    """
    fp = os.path.join(BRIDGE_DIR, "heartbeat_%s.jsonl" % datetime.now().strftime("%Y-%m-%d"))
    try:
        last = None
        with open(fp, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    last = json.loads(line)
        if not last or last.get("cash") is None:
            return None
        positions = {}
        for sym, v in (last.get("positions") or {}).items():
            code = str(sym).split(".")[-1]
            qty = int((v or {}).get("qty") or 0)
            if qty > 0:
                positions[code] = {"qty": qty, "cost": float((v or {}).get("cost") or 0)}
        nav = last.get("account_nav")
        return {"cash": float(last["cash"]), "positions": positions,
                "account_nav": float(nav) if nav is not None else None,
                "snapshot_at": last.get("account_snapshot_at")}
    except Exception:
        _swallow("exec.gm_bridge.watcher._account_truth_today")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None


def _track_position(rec: dict):
    global _positions, _cash_estimate
    code = rec.get("code", "")
    if rec["event"] == "fill":
        side = rec.get("side", "")
        qty = rec.get("qty", 0)
        price = rec.get("price", 0)
        if code not in _positions:
            _positions[code] = {"qty": 0, "cost": 0}
        if side == "BUY":
            old_q = _positions[code]["qty"]
            old_c = _positions[code]["cost"]
            new_q = old_q + qty
            _positions[code]["qty"] = new_q
            _positions[code]["cost"] = (old_c * old_q + price * qty) / new_q if new_q > 0 else price
            _cash_estimate -= qty * price
        else:  # SELL
            _positions[code]["qty"] = max(0, _positions[code]["qty"] - qty)
            _cash_estimate += qty * price
        # 持仓按成本估值，分母只认账户 NAV；NAV/心跳不可读时不告警，绝不回退现金+成本估算。
        truth = _account_truth_today()
        if truth is not None:
            import math
            cash_t, pos_t = truth["cash"], truth["positions"]
            nav = truth.get("account_nav")
            total_mv = sum(p["qty"] * p["cost"] for p in pos_t.values())
            if nav is not None and math.isfinite(nav) and nav > 0 \
                    and total_mv / nav > 0.80:
                _push("⚠️ 仓位超限",
                      f"账户总仓位 {total_mv/nav:.0%} > 80%（{_stock_label(code)} 成交后，"
                      f"按账户真源复核；持仓按成本估值）\n"
                      f"账户NAV：{nav:.2f} 元｜可用现金：{cash_t:.2f} 元",
                      "orange")


# ── 心跳监控 ──
_last_hb_ts: float = time.time()


def _in_trading_window(dt: datetime) -> bool:
    """O-02(2026-08-07 W32表决): 仅在交易时段内允许心跳告警——
    午休(11:30-13:00)与收盘后策略本就不写心跳，0807 每日两条假警报(11:39/15:08)。
    窗口留缓冲：09:33 起（等首根 bar 心跳落地）、11:35/15:05 止。"""
    t = dt.time()
    from datetime import time as _t
    return (_t(9, 33) <= t <= _t(11, 35)) or (_t(12, 55) <= t <= _t(15, 5))


def _push_throttled(key: str, title: str, content: str, level: str, window: int = 120):
    """O-04(2026-08-10 复盘①)：推送级去重安全网——
    0810 实战多实例并存致同一告警双发/三发（12:55×2、13:01×3）。
    单例锁为主防线，此处兜底：同 key 推送 window 秒内只发一次。
    S-2(2026-08-31): 发送成功才写防重 key（sent=false 时下次仍可推）。"""
    now = time.time()
    if now - _last_push.get(key, 0) < window:
        return
    if _push(title, content, level):
        _last_push[key] = now


def _push_risk_throttled(code: str, kind: str, title: str, content: str,
                         level: str, window: int = 1800):
    """O-13: 同票同 kind 风控推送节流——每日首次推送 + 之后 window 秒（默认30分钟）节流。
    事件桥 jsonl 原文照写（审计流不减，只节推送层）；键含日期，日切自清（同 B-15 mute 思路）。
    S-2(2026-08-31): 发送成功才写防重 key。"""
    _k = f'risk_{code}_{kind}_{datetime.now().strftime("%Y-%m-%d")}'
    _now = time.time()
    if _now - _last_push.get(_k, 0) < window:
        return
    if _push(title, content, level):
        _last_push[_k] = _now


def _check_heartbeat():
    global _last_hb_ts, _last_heartbeat_ok
    now = time.time()
    # O-04(2026-08-10 复盘①)：非交易时段冻结基线=当前时间并清除报警态。
    # 0810 实战：旧逻辑只清报警态不动基线，12:55 进入午后窗口时以 11:29 的
    # 陈旧心跳计算 gap≈86min → 开门即误报"中断"，13:01 再报"恢复"。
    if not _in_trading_window(datetime.now()):
        _last_hb_ts = now
        _last_heartbeat_ok = True
        return
    try:
        if os.path.exists(_heartbeat_path()):
            # max()：窗口外冻结的基线带入窗内，进窗 gap 从 ~0 起算；
            # 有新心跳（mtime 更新）则自然取代基线
            _last_hb_ts = max(_last_hb_ts, os.path.getmtime(_heartbeat_path()))
    except Exception:
        _swallow("exec.gm_bridge.watcher._check_heartbeat")  # 原静默吞点：计数化（P1-6 三批），行为等价
    gap = now - _last_hb_ts
    if gap > 600 and _last_heartbeat_ok:
        _last_heartbeat_ok = False
        _push_throttled("hb|down", "🚨 心跳中断",
                        f"最后心跳 {gap/60:.0f} 分钟前，策略可能已停止", "red")
    elif gap <= 600 and not _last_heartbeat_ok:
        _last_heartbeat_ok = True
        _push_throttled("hb|up", "✅ 心跳恢复", f"心跳已恢复 ({gap:.0f}s)", "green")


def _ensure_singleton():
    """O-04(2026-08-10 复盘①)：watcher 单例锁（newest-wins）——
    0810 实战确诊多实例并存：周五 21:34 启动的旧代码实例 + 当日策略自动拉起
    的新实例同时运行，同一告警双发/三发。ensure_watcher 以心跳文件 mtime 判活，
    无法感知"另一个实例正在写心跳"，双击 start_monitor.bat 也会叠加实例。
    策略：启动时若自心跳 30s 内由他进程刷新（文件由其本人刚写，pid 可信），
    终止该实例并接管——保证最新代码生效；心跳过期则直接接管（旧实例已死/僵死）。"""
    hb = os.path.join(BRIDGE_DIR, "watcher_heartbeat.json")
    try:
        if os.path.exists(hb) and (time.time() - os.path.getmtime(hb)) < 30:
            with open(hb, "r", encoding="utf-8") as f:
                pid = int(json.load(f).get("pid", 0) or 0)
            if pid and pid != os.getpid():
                try:
                    os.kill(pid, signal.SIGTERM)  # Windows: TerminateProcess
                    print(f"[watcher] 检测到存活实例 pid={pid}，已终止并接管（单例）")
                    time.sleep(1)
                except OSError:
                    _swallow("exec.gm_bridge.watcher._ensure_singleton")  # 原静默吞点：计数化（P1-6 三批），行为等价
    except Exception:
        _swallow("exec.gm_bridge.watcher._ensure_singleton")  # 原静默吞点：计数化（P1-6 三批），行为等价


# ── OSC 买侧数据链专用卡 ──
def _push_osc_buy_data(rec: dict) -> bool:
    """OSC 数据故障/恢复专用分支；同一 incident 成功推送一次，失败允许重试。

    去重键显式包含 kind：同一时点的 failure 与 recovered 是不同事件，绝不互相吞掉。
    沿用 `_should_push` / `_mark_pushed` 的“发送成功才标记”语义。
    """
    kind = str(rec.get("kind") or "")
    try:
        payload = json.loads(rec.get("detail") or "{}")
        if not isinstance(payload, dict):
            payload = {}
    except (TypeError, ValueError):
        payload = {}
    incident = str(payload.get("incident") or rec.get("time") or "")
    dedup_key = f"osc_buy_data|{kind}|{incident}"
    if not _should_push(kind, dedup_key):
        return False
    failed = kind == "osc_buy_data_failure"
    title = ("🚨 OSC买侧数据故障｜掘金模拟盘" if failed
             else "✅ OSC买侧数据恢复｜掘金模拟盘")
    reason = str(payload.get("skip_reason") or "unknown")
    if failed:
        persisted = payload.get("day_state_persisted")
        if persisted is True:
            persist_text = "day_state 保存成功"
        elif persisted is False:
            persist_text = "day_state 保存失败；重启防重无保证，需人工核查"
        else:
            persist_text = "day_state 保存结果未确认，需人工核查"
        disposition = f"零委托（{reason}）；{persist_text}"
    else:
        disposition = "数据完整，继续既有买侧筛选/执行"
    content = (
        f"候选数：{payload.get('candidates', '?')}\n"
        f"有效数：{payload.get('valid', '?')}\n"
        f"重试次数：{payload.get('retry_rounds', 0)} 轮"
        f"（GM 请求 {payload.get('attempts', '?')} 次）\n"
        f"来源：{payload.get('source', 'gm.history')}"
        f"｜备用源：{payload.get('backup', 'not_qualified')}\n"
        f"最终处置：{disposition}"
    )
    if not _push(title, content, "red" if failed else "green"):
        return False
    _mark_pushed(kind, dedup_key)
    return True


# ── 事件处理 ──
def handle_event(rec: dict):
    event = rec.get("event", "")
    dk = _dedup_key(rec)

    code = rec.get("code", "")
    label = _stock_label(code)

    if event == "signal":
        # 2026-08-13 owner决策：关闭信号推送（动作/评分/持仓类飞书噪音）；事件仍落盘留痕
        return

    elif event == "fill":
        _track_position(rec)
        if _should_push("fill", dk, code):
            side = rec.get("side", "")
            emoji = "🔵" if side == "BUY" else "🔴"
            side_cn = "买入" if side == "BUY" else "卖出"
            if _push(
                    f"{emoji} 成交 — {label}",
                    f"{side_cn} {rec.get('qty',0)}股 @ {rec.get('price',0):.2f} | "
                    f"成交后持仓: {rec.get('pos_after', '?')}股",
                    "green"):
                _mark_pushed("fill", dk, code)  # S-2: 发送成功才写防重

    elif event == "reject":
        side_cn = "买入" if rec.get("side") == "BUY" else "卖出"
        _push(
            f"❌ 委托被拒 — {label}",
            f"{side_cn} {rec.get('qty',0)}股 | "
            f"原因: {rec.get('reason','未知')}",
            "red"
        )

    elif event == "risk":
        kind = rec.get("kind", "")
        if kind in ("osc_buy_data_failure", "osc_buy_data_recovered"):
            return _push_osc_buy_data(rec)
        if kind == "kill_switch":
            _push(f"🛑 KILL_SWITCH — {label}", rec.get("detail", ""), "red")
        elif kind in ("position_limit", "floor_protection"):
            pass  # 不推飞书（噪音），仅记录
        elif kind == "cash_insufficient":
            _push_risk_throttled(code, kind, f"💰 现金不足 — {label}",
                                 rec.get("detail", ""), "orange")
        else:
            # O-13: 同票同 kind 风控推送节流（每日首次+30分钟；覆盖 entry_gate 等）
            _push_risk_throttled(code, kind, f"⚠️ 风控 — {label}",
                                 f"{kind}: {rec.get('detail','')}", "orange")

    elif event == "order":
        pass  # 订单事件不单独推送，等 fill 再推

    elif event == "heartbeat":
        _last_hb_ts = time.time()


# ── 主循环 ──
def _roll_events_path(cur_date: str, fixed_date: bool):
    """O-05: 跨日滚动判定。返回 (日期, 路径, 是否发生滚动)。
    显式 --date 回放模式（fixed_date=True）不滚动。"""
    if fixed_date:
        return cur_date, _events_path(cur_date), False
    today = datetime.now().strftime("%Y%m%d")
    return today, _events_path(today), today != cur_date


def run(date_str: str = None):
    _ensure_singleton()  # O-04: 单例锁，newest-wins
    fixed_date = date_str is not None  # 显式 --date 回放模式不滚动
    cur_date = date_str or datetime.now().strftime("%Y%m%d")
    path = _events_path(cur_date)
    print(f"[watcher] 监听 {path}")
    print(f"[watcher] 飞书: {'可用' if FEISHU_AVAILABLE else '不可用(stdout)'}")
    # P0-1(2026-08-31): 启动自检「webhook 可解析」——缺失时打印明显错误（防第三次"聋子日"：
    # runtime/feishu_webhook.txt 缺失 + GM_FEISHU_WEBHOOK 未设 → 全天 43/43 sent=false）
    if FEISHU_AVAILABLE:
        _wh = None
        try:
            from gm_bridge.feishu import get_webhook as _get_wh
        except ImportError:
            from feishu import get_webhook as _get_wh
        try:
            _wh = _get_wh()
        except Exception:
            _wh = None
        if not _wh:
            print("⚠️⚠️ [watcher] 飞书 webhook 未配置！GM_FEISHU_WEBHOOK 未设 且 runtime/feishu_webhook.txt 缺失 —— "
                  "今日推送将全部 sent=false（聋子日）。请立即提供「掘金模拟盘」机器人 webhook（P0-1）")

    last_size = 0
    while True:
        # O-05(2026-08-11 复盘①)：跨日滚动——旧实现启动时定死事件文件日期，
        # 长驻实例次日仍 tail 昨日文件，当日事件全天零推送（0811 实战：
        # 6 笔成交+4 条信号飞书零推送）。每个循环核对日期，跨日切换文件
        # 并重置去重/限流状态（新一日的事件不应被昨日 key 挡掉）。
        new_date, path, rolled = _roll_events_path(cur_date, fixed_date)
        if rolled:
            cur_date = new_date
            last_size = 0
            _seen_signals.clear()
            _last_push.clear()
            print(f"[watcher] 跨日切换 → {path}")
        try:
            if os.path.exists(path):
                size = os.path.getsize(path)
                if size > last_size:
                    with open(path, "r", encoding="utf-8") as f:
                        f.seek(last_size)
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                rec = json.loads(line)
                                handle_event(rec)
                            except json.JSONDecodeError:
                                _swallow("exec.gm_bridge.watcher.run")  # 原静默吞点：计数化（P1-6 三批），行为等价
                    last_size = size
        except Exception as e:
            print(f"[watcher] 读取异常: {e}")

        _write_self_heartbeat()
        _check_heartbeat()
        time.sleep(2)


def _write_self_heartbeat():
    """watcher 自心跳（0806 红日整改）：供策略侧双向看门狗检测 watcher 死活。"""
    try:
        rec = {"event": "watcher_heartbeat",
               "time": datetime.now().isoformat(timespec="seconds"),
               "pid": os.getpid()}
        with open(os.path.join(BRIDGE_DIR, "watcher_heartbeat.json"), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
    except Exception:
        _swallow("exec.gm_bridge.watcher._write_self_heartbeat")  # 原静默吞点：计数化（P1-6 三批），行为等价


if __name__ == "__main__":
    date_arg = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--date" else None
    signal.signal(signal.SIGINT, lambda s, f: sys.exit(0))
    run(date_arg)
