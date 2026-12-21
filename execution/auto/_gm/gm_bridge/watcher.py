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

import hashlib
import json
import math
import os
import sys
import threading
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
_message_delivered = None
_deadletter_exists = None
_resend_deadletters = None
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
    # PUSH-19006：均为可选追加能力，旧 feishu 模块缺失时保持原推送路径可用。
    try:
        try:
            from gm_bridge.feishu import was_message_delivered as _message_delivered
            from gm_bridge.feishu import deadletter_exists as _deadletter_exists
            from gm_bridge.feishu import resend_deadletters as _resend_deadletters
        except ImportError:
            from feishu import was_message_delivered as _message_delivered
            from feishu import deadletter_exists as _deadletter_exists
            from feishu import resend_deadletters as _resend_deadletters
    except Exception:
        _message_delivered = None
        _deadletter_exists = None
        _resend_deadletters = None


def _log_push(title: str, content: str, level: str, sent: bool, error: str = "",
              message_id: str = "", action: str = ""):
    """推送留痕；稳定 message_id 同时进入 pushes 与 deadletter，支持跨重启对账。"""
    try:
        rec = {"time": datetime.now().isoformat(timespec="seconds"),
               "title": title, "level": level, "sent": sent,
               "content": content[:300]}
        if error:
            rec["error"] = error[:300]
        if message_id:
            rec["message_id"] = message_id
        if action:
            rec["action"] = action
        path = os.path.join(BRIDGE_DIR, f"pushes_{datetime.now().strftime('%Y%m%d')}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        _swallow("exec.gm_bridge.watcher._log_push")  # 原静默吞点：计数化（P1-6 三批），行为等价


def _push(title: str, content: str, level: str = "info", message_id: str = "") -> bool:
    """推送通知；原三参数调用不变，fill 可额外传稳定 message_id 做持久防重。"""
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
                    trigger_urgent_alarm_after_success=(level == "red"),
                    message_id=message_id)
                sent = bool(sent)
            else:  # 旧版 feishu 模块（无 _ex）兼容回退：不传新增参数
                sent = bool(_send_feishu(payload=card, success_log="", error_prefix="watcher",
                                         trigger_urgent_alarm_after_success=(level == "red")))
                err = ""
            _log_push(title, content, level, sent, "" if sent else err, message_id)
            return sent
        except Exception as e:
            _log_push(title, content, level, False, f"{type(e).__name__}: {e}", message_id)
            print(f"[watcher] 推送异常 {title}: {e}")
            return False
    _log_push(title, content, level, False, "feishu_unavailable", message_id)
    print(f"[watcher] {level.upper()} {title}: {content[:200]}")
    return False


# ── 去重与限流 ──
_seen_signals: Set[str] = set()
_last_push: Dict[str, float] = {}  # 同类事件 60s 不重复推
_last_heartbeat_ok = True


def _dedup_key(rec: dict) -> str:
    """去重键：event + code + action + bar"""
    return f"{rec.get('event')}|{rec.get('code','')}|{rec.get('action',rec.get('side',''))}|{rec.get('time','')}"


def _fill_message_id(rec: dict) -> str:
    """由 writer 原始稳定字段生成确定 ID；禁止随机 UUID，重启回放结果必须一致。"""
    identity = {k: rec.get(k, "") for k in
                ("event", "code", "side", "time", "order_id", "qty", "price")}
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return "gm_fill_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _fill_already_sent(message_id: str) -> bool:
    """先查 feishu 持久回执，再查 pushes 成功记录（回执落盘失败时的本地兜底）。"""
    try:
        if callable(_message_delivered) and _message_delivered(message_id):
            return True
    except Exception:
        _swallow("exec.gm_bridge.watcher._fill_already_sent")
    try:
        for name in os.listdir(BRIDGE_DIR):
            if not (name.startswith("pushes_") and name.endswith(".jsonl")):
                continue
            with open(os.path.join(BRIDGE_DIR, name), encoding="utf-8") as f:
                for ln in f:
                    try:
                        rec = json.loads(ln)
                    except Exception:
                        continue
                    if isinstance(rec, dict) and rec.get("sent") is True \
                            and rec.get("message_id") == message_id:
                        return True
    except Exception:
        _swallow("exec.gm_bridge.watcher._fill_already_sent")
    return False


def _fill_deadletter_pending(message_id: str) -> bool:
    """已在死信队列的 fill 不再走正常发送，等待统一的有界补投。"""
    try:
        return bool(callable(_deadletter_exists) and _deadletter_exists(message_id))
    except Exception:
        _swallow("exec.gm_bridge.watcher._fill_deadletter_pending")
        return False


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

# NAV-ALERT：按“高仓位状态”去重，而不是按心跳行去重。心跳每根 bar 覆写，但账户
# 快照可能仍是 gm_main 的 5 分钟缓存；snapshot_at + 账户内容才是快照身份。
_NAV_ALERT_THRESHOLD = 0.80
_NAV_ALERT_MAX_ATTEMPTS = 3
_NAV_ALERT_RETRY_SEC = 30.0
_NAV_ALERT_STATE = {
    "active": False,             # 已成功告警且尚未见到恢复快照
    "attempts": 0,              # 本次高仓位状态的推送尝试数（含失败）
    "next_retry_at": 0.0,
    "pending_fill": None,        # 成交时只有旧快照：等待新账户快照补报
}


def _account_truth_today():
    """账户真源：heartbeat 尾行中的可用现金、NAV 与全量持仓；文件不可用 ⇒ None。

    2026-12-02 起仓位分母只认账户真源 NAV。撤单冻结款不等于可用现金，旧公式
    `成本市值/(可用现金+成本市值)` 会把冻结款漏出分母，制造 97% 满仓假告警。
    缺 NAV 时仍返回持仓快照，但调用方不得告警，也不回退旧公式。
    任一非空心跳行损坏都按不可读处理，避免拿前一行旧账户状态补位。
    """
    fp = os.path.join(BRIDGE_DIR, "heartbeat_%s.jsonl" % datetime.now().strftime("%Y-%m-%d"))
    try:
        last = None
        with open(fp, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    last = json.loads(line)
        if not isinstance(last, dict) or last.get("cash") is None:
            return None
        positions = {}
        for sym, v in (last.get("positions") or {}).items():
            code = str(sym).split(".")[-1]
            qty = int((v or {}).get("qty") or 0)
            if qty > 0:
                positions[code] = {"qty": qty, "cost": float((v or {}).get("cost") or 0)}
        nav = last.get("account_nav")
        truth = {"cash": float(last["cash"]), "positions": positions,
                 "account_nav": float(nav) if nav is not None else None,
                 "snapshot_at": last.get("account_snapshot_at"),
                 # 缺字段仅兼容 12-02 前的历史夹具；writer 新记录始终显式写 True/False。
                 "account_snapshot_ok": last.get("account_snapshot_ok"),
                 "cash_available": last.get("cash_available"),
                 "cash_frozen": last.get("cash_frozen")}
        identity = {"snapshot_at": truth["snapshot_at"],
                    "cash": truth["cash"], "account_nav": truth["account_nav"],
                    "positions": truth["positions"],
                    "account_snapshot_ok": truth["account_snapshot_ok"],
                    "cash_available": truth["cash_available"],
                    "cash_frozen": truth["cash_frozen"]}
        # 刻意不含 heartbeat.time/_ts：缓存快照被重复写入时指纹保持不变。
        truth["fingerprint"] = json.dumps(identity, ensure_ascii=False, sort_keys=True,
                                          separators=(",", ":"), default=str)
        return truth
    except Exception:
        _swallow("exec.gm_bridge.watcher._account_truth_today")
        return None


def _position_alarm_assessment(truth: dict) -> dict:
    """纯仓位评估：只读账户快照，不读文件、不推送，便于离线复用。

    NAV 缺失/非有限数/<=0、快照显式失败或成本估值非法均返回 ok=False；
    任何情况下都不得回退“可用现金 + 成本估值”的旧分母。
    """
    invalid = {"ok": False, "over_limit": False}
    if not isinstance(truth, dict) or truth.get("account_snapshot_ok") is False:
        return invalid
    import math
    try:
        nav = float(truth.get("account_nav"))
        if not math.isfinite(nav) or nav <= 0:
            return invalid
        cash = float(truth.get("cash"))
        total_mv = sum(float(p["qty"]) * float(p["cost"])
                       for p in (truth.get("positions") or {}).values())
        if not math.isfinite(total_mv) or total_mv < 0:
            return invalid
        ratio = total_mv / nav
        if not math.isfinite(ratio):
            return invalid
        return {"ok": True, "over_limit": ratio > _NAV_ALERT_THRESHOLD,
                "nav": nav, "cash": cash, "cost_mv": total_mv, "ratio": ratio,
                "snapshot_at": truth.get("snapshot_at"),
                "fingerprint": truth.get("fingerprint")}
    except (TypeError, ValueError, KeyError, OverflowError):
        return invalid


def _parse_alarm_time(value):
    """解析 fill/snapshot 时间；无法比较时由调用方退到快照指纹口径。"""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _snapshot_stale_for_fill(truth: dict, fill_at) -> bool:
    """有成交时间时，旧于/等于成交的账户快照不能作为成交后告警依据。

    无 fill.time 仅用于兼容既有离线入口与历史回放；真实 writer.write_fill 必带时间。
    有 fill.time 却无可比较的 snapshot_at 时保守延后，等指纹变化再评估。
    """
    if not fill_at:
        return False
    fill_dt = _parse_alarm_time(fill_at)
    snapshot_dt = _parse_alarm_time((truth or {}).get("snapshot_at"))
    if fill_dt is not None and snapshot_dt is not None:
        try:
            return snapshot_dt <= fill_dt
        except TypeError:  # naive/aware 混用：不能证明新鲜，按旧快照处理
            return True
    return True


def _snapshot_refreshes_pending_fill(truth: dict, pending: dict) -> bool:
    """主循环据此决定成交后的补报时机；缓存重写不会被误判为新账户快照。"""
    fill_dt = _parse_alarm_time(pending.get("time"))
    snapshot_dt = _parse_alarm_time(truth.get("snapshot_at"))
    if fill_dt is not None and snapshot_dt is not None:
        try:
            return snapshot_dt > fill_dt
        except TypeError:
            pass
    # 缺时间戳时只认账户内容指纹变化；当前 writer 会写 snapshot_at。
    return truth.get("fingerprint") != pending.get("baseline_fingerprint")


def _push_position_alarm(assessment: dict, source: str, code: str = "") -> bool:
    """统一告警文案：NAV、现金、成本估值、来源与快照时间均可审计。"""
    ratio = assessment["ratio"]
    if source == "fill":
        trigger = f"{_stock_label(code)} 成交后，按账户真源复核"
    elif source == "fill_snapshot":
        trigger = f"{_stock_label(code)} 成交后新账户快照补报，按账户真源复核"
    else:
        trigger = "账户快照变化，按账户真源复核"
    snapshot_at = assessment.get("snapshot_at") or "未提供"
    return bool(_push(
        "⚠️ 仓位超限",
        f"账户总仓位 {ratio:.2%} > 80%（{trigger}；持仓按成本估值）\n"
        f"账户NAV：{assessment['nav']:.2f} 元｜可用现金：{assessment['cash']:.2f} 元\n"
        f"成本估值：{assessment['cost_mv']:.2f} 元｜触发来源：{source}\n"
        f"快照时间：{snapshot_at}",
        "orange"))


def _evaluate_position_alarm(truth: dict, source: str = "snapshot", code: str = ""):
    """可复用告警状态机：fill 与 heartbeat/账户快照共用同一评估和去重口径。

    返回评估 dict；无效快照、未到重试时间或已告警的高仓位状态均不推送。
    只有真实有效快照恢复到 <=80% 才重新武装；无效快照不会伪造“恢复”。
    """
    state = _NAV_ALERT_STATE
    assessment = _position_alarm_assessment(truth)
    if not assessment["ok"]:
        return assessment
    if not assessment["over_limit"]:
        state.update(active=False, attempts=0, next_retry_at=0.0)
        return assessment
    if state["active"] or state["attempts"] >= _NAV_ALERT_MAX_ATTEMPTS:
        return assessment
    now = time.time()
    if now < state["next_retry_at"]:
        return assessment
    state["attempts"] += 1  # 限本次高仓位状态的总尝试数，包含发送失败
    if _push_position_alarm(assessment, source, code):
        state["active"] = True
        state["next_retry_at"] = 0.0
    else:
        state["next_retry_at"] = now + _NAV_ALERT_RETRY_SEC
    return assessment


def _check_position_snapshot():
    """主循环入口：无 fill 也检查账户快照；必要时完成成交后的延后补报。"""
    truth = _account_truth_today()
    if truth is None:
        return None
    pending = _NAV_ALERT_STATE["pending_fill"]
    if pending is not None:
        if not _snapshot_refreshes_pending_fill(truth, pending):
            return None
        _NAV_ALERT_STATE["pending_fill"] = None
        return _evaluate_position_alarm(truth, "fill_snapshot", pending.get("code", ""))
    return _evaluate_position_alarm(truth, "snapshot")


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
        truth = _account_truth_today()
        fill_at = rec.get("time")
        if fill_at and _snapshot_stale_for_fill(truth, fill_at):
            # gm_main 虽已在成交回调失效缓存，但下一根 bar 前 heartbeat 仍是旧账户快照。
            # 不在此处猜成交后仓位；主循环会在 snapshot_at/指纹更新后补报。
            _NAV_ALERT_STATE["pending_fill"] = {
                "time": fill_at, "code": code,
                "baseline_fingerprint": (truth or {}).get("fingerprint"),
            }
            return
        if truth is not None:
            _evaluate_position_alarm(truth, "fill", code)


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
    """OSC 数据故障/恢复/单票隔离专用分支；同一 incident 成功推送一次，失败允许重试。

    去重键显式包含 kind：同一时点的 failure / recovered / isolated 是不同事件，
    绝不互相吞掉。沿用 `_should_push` / `_mark_pushed` 的“发送成功才标记”语义。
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
    isolated_kind = kind == "osc_buy_data_isolated"
    if failed:
        title = "🚨 OSC买侧数据故障｜掘金模拟盘"
    elif isolated_kind:
        title = "🟧 OSC买侧单票异常隔离｜掘金模拟盘"
    else:
        title = "✅ OSC买侧数据恢复｜掘金模拟盘"
    reason = str(payload.get("skip_reason") or "unknown")
    isolated = payload.get("isolated")
    isolated = isolated if isinstance(isolated, dict) else {}
    isolated_parts = []
    for raw_code in sorted(isolated, key=str):
        reasons = isolated.get(raw_code)
        if isinstance(reasons, (list, tuple)):
            rs = "/".join(str(r) for r in reasons)
        else:
            rs = str(reasons or "")
        code = str(raw_code)
        isolated_parts.append(f"{code}（{rs}）" if rs else code)
    try:
        isolated_count = int(payload.get("isolated_count"))
    except (TypeError, ValueError, OverflowError):
        isolated_count = len(isolated)
    if failed:
        persisted = payload.get("day_state_persisted")
        if persisted is True:
            persist_text = "day_state 保存成功"
        elif persisted is False:
            persist_text = "day_state 保存失败；重启防重无保证，需人工核查"
        else:
            persist_text = "day_state 保存结果未确认，需人工核查"
        disposition = f"零委托（{reason}）；{persist_text}"
        content = (
            f"候选数：{payload.get('candidates', '?')}\n"
            f"有效数：{payload.get('valid', '?')}\n"
            f"重试次数：{payload.get('retry_rounds', 0)} 轮"
            f"（GM 请求 {payload.get('attempts', '?')} 次）\n"
            f"来源：{payload.get('source', 'gm.history')}"
            f"｜备用源：{payload.get('backup', 'not_qualified')}\n"
            f"最终处置：{disposition}"
        )
        level = "red"
    elif isolated_kind:
        iso_text = "、".join(isolated_parts) if isolated_parts else "无（见审计）"
        disposition = ("continue_with_isolation；异常股票已禁止入场，其余合法候选继续；"
                       "原始数据仍不完整。")
        content = (
            f"候选数：{payload.get('candidates', '?')}\n"
            f"有效数：{payload.get('valid', '?')}\n"
            f"隔离数：{isolated_count}\n"
            f"隔离代码及原因：{iso_text}\n"
            f"重试次数：{payload.get('retry_rounds', 0)} 轮"
            f"（GM 请求 {payload.get('attempts', '?')} 次）\n"
            f"来源：{payload.get('source', 'gm.history')}"
            f"｜备用源：{payload.get('backup', 'not_qualified')}\n"
            f"最终处置：{disposition}"
        )
        level = "orange"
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
        level = "green"
    if not _push(title, content, level):
        return False
    _mark_pushed(kind, dedup_key)
    return True


def _stable_notification_id(prefix, identity):
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return prefix + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _push_order_terminal(rec: dict) -> bool:
    """只通知 writer 明确的 status=5/12 终态；PendingCancel(6) 绝不是已撤单。"""
    try:
        raw_status = int(rec.get("raw_status"))
    except (TypeError, ValueError):
        return False
    terminal = str(rec.get("terminal") or "")
    if (raw_status, terminal) not in ((5, "cancelled"), (12, "expired")):
        return False
    code = str(rec.get("code") or "")
    order_id = str(rec.get("order_id") or "")
    message_id = _stable_notification_id("gm_order_terminal_", {
        k: rec.get(k, "") for k in
        ("event", "time", "code", "side", "qty", "order_id", "terminal", "raw_status")})
    event_type = "order_terminal|" + message_id  # 每委托独立节流，互不吞通知。
    if _fill_already_sent(message_id) or _fill_deadletter_pending(message_id):
        _seen_signals.add(message_id)
        return False
    if not _should_push(event_type, message_id):
        return False
    side_cn = "买入" if rec.get("side") == "BUY" else "卖出"
    title = ("🟧 委托已撤单" if raw_status == 5 else "🟧 委托已过期") + " — " + _stock_label(code)
    content = (f"{side_cn}委托 {rec.get('qty', 0)}股｜order_id: {order_id or 'NA'}\n"
               f"柜台终态: status={raw_status} {terminal}\n"
               f"柜台原文: {rec.get('detail') or '无'}")
    if not _push(title, content, "orange", message_id=message_id):
        return False
    _mark_pushed(event_type, message_id)
    return True


def _push_osc_cash_release(rec: dict) -> bool:
    """撤单资金未恢复/延迟恢复专用卡；incident 与 message_id 跨重启稳定。"""
    kind = str(rec.get("kind") or "")
    if kind not in ("osc_cash_release_unconfirmed", "osc_cash_release_recovered"):
        return False
    try:
        payload = json.loads(rec.get("detail") or "{}")
        if not isinstance(payload, dict):
            payload = {}
    except (TypeError, ValueError):
        payload = {}
    incident = str(payload.get("incident") or
                   "osc_cash_release:%s" % str(rec.get("time") or "unknown"))
    message_id = _stable_notification_id(
        "gm_osc_cash_release_", {"kind": kind, "incident": incident})
    event_type = kind + "|" + incident
    dedup_key = kind + "|" + incident
    if _fill_already_sent(message_id) or _fill_deadletter_pending(message_id):
        _seen_signals.add(dedup_key)
        return False
    if not _should_push(event_type, dedup_key):
        return False

    def _num(key):
        value = payload.get(key)
        try:
            return "NA" if value is None else "%.6f" % float(value)
        except (TypeError, ValueError, OverflowError):
            return "NA"

    recovered = kind == "osc_cash_release_recovered"
    title = ("✅ OSC撤单资金已恢复｜掘金模拟盘" if recovered
             else "🚨 OSC撤单资金恢复未确认｜掘金模拟盘")
    content = (
        f"incident：{incident}\n"
        f"来源轮次：{payload.get('source_round', 'NA')}｜状态：{payload.get('status', 'NA')}\n"
        f"真实可用：{_num('available')} 元｜恢复门槛：{_num('required')} 元\n"
        f"预期解冻（仅核验，绝不计入现金）：{_num('expected')} 元\n"
        f"本轮候补委托数：{payload.get('buys_placed', 0)}\n"
        "说明：现金恢复不等于候选必然买入；未确认时继续零新 BUY。"
    )
    if not _push(title, content, "green" if recovered else "red", message_id=message_id):
        return False
    _mark_pushed(event_type, dedup_key)
    return True


def _fill_position_text(rec: dict) -> str:
    """成交持仓文案严格区分 GM 真源、本地推导与未知，绝不伪造 0/None 股。"""
    value = rec.get("pos_after")
    if value is None:
        return "成交后持仓: 待 heartbeat 确认"
    try:
        number = float(value)
        if not math.isfinite(number):
            return "成交后持仓: 待 heartbeat 确认"
        qty = str(int(number)) if number.is_integer() else ("%g" % number)
    except (TypeError, ValueError, OverflowError):
        return "成交后持仓: 待 heartbeat 确认"
    source = str(rec.get("pos_after_source") or "")
    if source == "gm_absolute":
        return f"成交后持仓(GM账户口径): {qty}股"
    if source == "local_derived":
        return f"本地成交后持仓: {qty}股（待 heartbeat 复核）"
    return f"本地成交后持仓(旧事件口径): {qty}股（待 heartbeat 复核）"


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
        _track_position(rec)  # 防重只作用于通知，不影响既有持仓/NAV 事件处理
        message_id = _fill_message_id(rec)
        if _fill_already_sent(message_id):
            _seen_signals.add(dk)  # 重启后重读同一 writer 事件：不得再次推送
        elif _fill_deadletter_pending(message_id):
            _seen_signals.add(dk)  # 已由补投链路接管；不重复发送/落多条死信
        elif _should_push("fill", dk, code):
            side = rec.get("side", "")
            emoji = "🔵" if side == "BUY" else "🔴"
            side_cn = "买入" if side == "BUY" else "卖出"
            if _push(
                    f"{emoji} 成交 — {label}",
                    f"{side_cn} {rec.get('qty',0)}股 @ {rec.get('price',0):.2f} | "
                    f"{_fill_position_text(rec)}",
                    "green", message_id=message_id):
                _mark_pushed("fill", dk, code)  # S-2: 发送成功才写防重

    elif event == "reject":
        side_cn = "买入" if rec.get("side") == "BUY" else "卖出"
        _push(
            f"❌ 委托被拒 — {label}",
            f"{side_cn} {rec.get('qty',0)}股 | "
            f"原因: {rec.get('reason','未知')}",
            "red"
        )

    elif event == "order_terminal":
        return _push_order_terminal(rec)

    elif event == "risk":
        kind = rec.get("kind", "")
        if kind in ("osc_cash_release_unconfirmed", "osc_cash_release_recovered"):
            return _push_osc_cash_release(rec)
        if kind in ("osc_buy_data_failure", "osc_buy_data_recovered",
                    "osc_buy_data_isolated"):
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


# ── PUSH-19006：低频、有界、单飞的后台死信补投 ──
_DEADLETTER_RESEND_INTERVAL_SEC = 300
_DEADLETTER_RESEND_BATCH_SIZE = 2
_DEADLETTER_RESEND_STATE = {"running": False, "next_at": 0.0, "thread": None}
_DEADLETTER_RESEND_LOCK = threading.Lock()


def _deadletter_resend_worker():
    """只调 feishu 单次直投接口；审计写日志，不调用 _push，不产生递归通知。"""
    try:
        report = _resend_deadletters(limit=_DEADLETTER_RESEND_BATCH_SIZE) or {}
        for result in report.get("results", []):
            sent = bool(result.get("sent"))
            mid = str(result.get("message_id") or "")
            title = ("✅ 死信补投 — " if sent else "⚠️ 死信补投待重试 — ") + (
                str(result.get("title") or "") or "无标题")
            content = f"message_id: {mid or 'legacy-no-id'}"
            if result.get("already_sent"):
                content += "\n已有送达回执，仅清理死信，未再次请求 webhook"
            _log_push(title, content, "green" if sent else "orange", sent,
                      "" if sent else str(result.get("error") or "unknown"),
                      message_id=mid, action="deadletter_resend")
    except Exception as e:
        print(f"[watcher] 死信补投后台异常: {type(e).__name__}: {e}")
        _swallow("exec.gm_bridge.watcher._deadletter_resend_worker")
    finally:
        with _DEADLETTER_RESEND_LOCK:
            _DEADLETTER_RESEND_STATE["running"] = False


def _maybe_resend_deadletters(now=None) -> bool:
    """主循环低频触发；后台 daemon 单飞，网络等待不阻塞 fill/风控主链。"""
    if not FEISHU_AVAILABLE or not callable(_resend_deadletters):
        return False
    now = time.time() if now is None else float(now)
    with _DEADLETTER_RESEND_LOCK:
        if _DEADLETTER_RESEND_STATE["running"] \
                or now < _DEADLETTER_RESEND_STATE["next_at"]:
            return False
        _DEADLETTER_RESEND_STATE.update(running=True, next_at=now + _DEADLETTER_RESEND_INTERVAL_SEC)
        try:
            worker = threading.Thread(target=_deadletter_resend_worker,
                                      name="feishu-deadletter-resend", daemon=True)
            _DEADLETTER_RESEND_STATE["thread"] = worker
        except Exception as e:
            _DEADLETTER_RESEND_STATE["running"] = False
            print(f"[watcher] 死信补投线程创建失败: {type(e).__name__}: {e}")
            return False
    try:
        worker.start()
        return True
    except Exception as e:
        with _DEADLETTER_RESEND_LOCK:
            _DEADLETTER_RESEND_STATE["running"] = False
        print(f"[watcher] 死信补投线程启动失败: {type(e).__name__}: {e}")
        return False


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
            _NAV_ALERT_STATE.update(active=False, attempts=0, next_retry_at=0.0,
                                    pending_fill=None)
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

        # 正常常驻模式才自动补投；--date 历史回放绝不产生额外外部发送。
        if not fixed_date:
            _maybe_resend_deadletters()
        # NAV-ALERT：账户快照可能在没有新 fill 时变为高仓位，主循环每拍都实际复核。
        _check_position_snapshot()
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
