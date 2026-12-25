# coding=utf-8
"""
gm_bridge/feishu.py — 项目内飞书推送基建（0817 内移，去除 E:\\06_T 依赖）

背景：watcher 原依赖 E:\\06_T\\config.py 的 send_feishu_payload；0817 该文件随
E:\\06_T 暂停被清理删除，导致全天推送 sent=false（复盘 2026-08-17 异常 #1）。

webhook 读取顺序（不入库，runtime/ 已 gitignore）：
  1. 环境变量 GM_FEISHU_WEBHOOK
  2. 项目 runtime/feishu_webhook.txt（纯 URL 一行）

安全说明：自定义机器人用关键词校验（默认"掘金模拟盘"），卡片文案需含关键词。

2026-11-23 限频治理（历史事故：多路推送共用 webhook 触发频率限制时，推送静默丢失，
仅 print 留痕）：
  - 限频识别：返回体 code==11232，或 msg 含 频率/rate/limit/frequency/too frequent/
    too many（英文词边界，防 "operate" 含 "rate" 误命中），或 HTTP 429；
  - 限频走独立长退避 RATE_LIMIT_BACKOFF = (5s, 15s, 30s)，最多重试 3 次；
  - 重试耗尽 → 死信落盘 t_io/logs/feishu_deadletter.jsonl（append 一行 JSON），
    并 print 明确告警；resend_deadletters() 供手动/调度重投（成功移除、失败保留并计数）；
  - 关键词/签名等永久业务错误维持原判：不重试、不落死信（向后兼容）；
  - 网络/解析瞬时异常维持 10-14 语义：max_attempts 次，退避 2s/4s（向后兼容）。

2026-12-04 PUSH-19006：
  - code==19006（internal error）是可重试瞬时服务错误，与普通网络异常共用 2s/4s
    有界退避；网络/解析/19006 耗尽均落死信，19024 等确定性业务错误仍不重试；
  - 调用方可传稳定 message_id。送达回执与死信均按该 ID 去重，重投不递归走正常推送；
  - 外部 webhook 在“服务器已接收但响应丢失”时无法提供严格 exactly-once；这里提供
    本地持久化 at-least-once 补投与已知送达防重，不夸大外部投递保证。
"""

import json
import os
import re
import threading
import time
import urllib.request
try:
    from core.diag_metrics import swallow as _swallow
except ImportError:  # 路径未就绪的极端环境：计数降级为空操作，绝不崩主链（P1-6）
    def _swallow(*_a, **_k):
        return None

FEISHU_KEYWORD = "掘金模拟盘"

_WEBHOOK_CACHE = None
_DEADLETTER_LOCK = threading.RLock()  # 进程内死信去重/重写；跨进程仍由 watcher 单例约束

# ── 限频治理常量（2026-11-23） ──
RATE_LIMIT_BACKOFF = (5, 15, 30)      # 限频长退避秒表：第 1/2/3 次重试前的等待
_RATE_LIMIT_CODES = {11232}           # 飞书自定义机器人「频率限制」错误码
_TRANSIENT_SERVICE_CODES = {19006}    # 飞书 internal error：服务侧瞬时错误，可有界重试
RESEND_BATCH_LIMIT = 50               # 单次手动/自动补投的硬上限，防无界循环
# 限频关键词判据：英文用词边界（"operate" 含 "rate" 子串但非限频）；中文直接匹配
_RATE_LIMIT_RE = re.compile(
    r"频率|\brate\b|\blimit\b|\bfrequency\b|too\s+frequent|too\s+many", re.I)


def get_webhook() -> str:
    """读取 webhook 地址；找不到返回空串。"""
    global _WEBHOOK_CACHE
    if _WEBHOOK_CACHE is not None:
        return _WEBHOOK_CACHE
    url = os.environ.get("GM_FEISHU_WEBHOOK", "").strip()
    if not url:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "runtime", "feishu_webhook.txt")
        try:
            with open(path, encoding="utf-8") as f:
                url = f.read().strip()
        except OSError:
            url = ""
    _WEBHOOK_CACHE = url
    return url


# ── 死信与限频工具（2026-11-23） ──

def _st_root() -> str:
    """仓库根目录：feishu.py → gm_bridge → _gm → auto → execution → <root>（与 writer.py 同款 5 级推导）。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))))


def _deadletter_path() -> str:
    """死信文件路径（manual 侧 config.py 写同一文件，靠 channel 字段区分来源）。"""
    return os.path.join(_st_root(), "t_io", "logs", "feishu_deadletter.jsonl")


def _delivery_log_path() -> str:
    """稳定 message_id 的持久送达回执；用于 watcher 重启后的防重。"""
    return os.path.join(_st_root(), "t_io", "logs", "feishu_delivered.jsonl")


def _resend_audit_path() -> str:
    """补投审计独立于死信文件，成功移除死信后仍保留可追溯记录。"""
    return os.path.join(_st_root(), "t_io", "logs", "feishu_resend_audit.jsonl")


def _append_record(path: str, record: dict, metric: str) -> bool:
    """尽力追加审计；磁盘失败只计数，不反向炸掉通知主链。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except Exception:
        _swallow(metric)
        return False


def was_message_delivered(message_id: str, path: str = "") -> bool:
    """查询持久送达回执。无稳定 ID 时不猜测、不跨消息去重。"""
    mid = str(message_id or "").strip()
    if not mid:
        return False
    try:
        with open(path or _delivery_log_path(), encoding="utf-8") as f:
            for ln in f:
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue  # 坏审计行不影响其他回执查询
                if isinstance(rec, dict) and rec.get("event") == "feishu_delivered" \
                        and str(rec.get("message_id") or "") == mid:
                    return True
    except FileNotFoundError:
        return False
    except Exception:
        _swallow("exec.gm_bridge.feishu.was_message_delivered")
    return False


def _record_delivery(message_id: str, source: str) -> bool:
    """送达后落回执；重复记录直接省略。仅具备稳定 ID 的通知启用。"""
    mid = str(message_id or "").strip()
    if not mid:
        return False
    with _DEADLETTER_LOCK:
        if was_message_delivered(mid):
            return True
        return _append_record(
            _delivery_log_path(),
            {"event": "feishu_delivered",
             "time": time.strftime("%Y-%m-%d %H:%M:%S"),
             "_ts": time.time(), "message_id": mid, "source": source},
            "exec.gm_bridge.feishu._record_delivery")


def deadletter_exists(message_id: str, path: str = "") -> bool:
    """同稳定 ID 已有待补投记录时返回 True；坏行原样忽略，绝不改写。"""
    mid = str(message_id or "").strip()
    if not mid:
        return False
    try:
        with open(path or _deadletter_path(), encoding="utf-8") as f:
            for ln in f:
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                if isinstance(rec, dict) and str(rec.get("message_id") or "") == mid:
                    return True
    except FileNotFoundError:
        return False
    except Exception:
        _swallow("exec.gm_bridge.feishu.deadletter_exists")
    return False


def _write_resend_audit(entry: dict, sent: bool, error: str = "",
                        already_sent: bool = False) -> None:
    """每次实际补投（或发现已送达）都留审计；不调用 _push，绝无递归通知。"""
    _append_record(
        _resend_audit_path(),
        {"event": "feishu_deadletter_resend",
         "time": time.strftime("%Y-%m-%d %H:%M:%S"),
         "_ts": time.time(), "message_id": str(entry.get("message_id") or ""),
         "title": str(entry.get("title") or ""), "sent": bool(sent),
         "already_sent": bool(already_sent),
         "resend_attempts": int(entry.get("resend_attempts", 0) or 0),
         "error": str(error or "")[:500]},
        "exec.gm_bridge.feishu._write_resend_audit")


def _is_transient_service_body(body) -> bool:
    """飞书 19006 internal error：服务侧瞬时失败，不是关键词等业务拒绝。"""
    return isinstance(body, dict) and (
        body.get("code") in _TRANSIENT_SERVICE_CODES
        or body.get("StatusCode") in _TRANSIENT_SERVICE_CODES)


def _is_rate_limit_body(body) -> bool:
    """返回体限频判据：code==11232，或返回体 JSON 文本命中限频关键词。"""
    if not isinstance(body, dict):
        return False
    if body.get("code") in _RATE_LIMIT_CODES or body.get("StatusCode") in _RATE_LIMIT_CODES:
        return True
    try:
        text = json.dumps(body, ensure_ascii=False)
    except Exception:
        text = str(body)
    return bool(_RATE_LIMIT_RE.search(text))


def _is_rate_limit_exc(e: Exception) -> bool:
    """异常限频判据：HTTP 429（urllib 对 4xx 抛 HTTPError，.code==429），
    或错误文本命中限频关键词；HTTPError 可能带 JSON 错误体，尽力再核一次返回体判据。"""
    if getattr(e, "code", None) == 429:
        return True
    if _RATE_LIMIT_RE.search(str(e)):
        return True
    if hasattr(e, "read"):  # HTTPError 带响应体：试解析 code 11232
        try:
            return _is_rate_limit_body(json.loads(e.read().decode("utf-8")))
        except Exception:
            _swallow("exec.gm_bridge.feishu._is_rate_limit_exc")  # 原静默吞点：计数化（P1-6 三批），行为等价
            return False
    return False


def _post_once(url: str, data: bytes) -> dict:
    """单次 POST，返回飞书 JSON object；网络/解码/结构异常均交调用方有界重试。"""
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        body = json.loads(r.read().decode("utf-8"))
    if not isinstance(body, dict):
        raise ValueError(f"飞书响应不是 JSON object: {type(body).__name__}")
    return body


def _payload_summary(payload: dict) -> str:
    """尽力提取推送文案摘要（卡片标题 → 首个文本元素 → content.text），限 120 字。"""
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
        _swallow("exec.gm_bridge.feishu._payload_summary")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return ""


def _write_deadletter(payload: dict, error: str, attempts: int, channel: str,
                      message_id: str = "") -> bool:
    """瞬时错误耗尽后落死信；同稳定 ID 已送达或已在队列时不重复落行。

    任何异常吞掉——落盘失败绝不能再把推送判负链路炸掉。返回是否新增一行。
    """
    mid = str(message_id or "").strip()
    try:
        path = _deadletter_path()
        with _DEADLETTER_LOCK:
            if mid and (was_message_delivered(mid) or deadletter_exists(mid, path)):
                return False
            os.makedirs(os.path.dirname(path), exist_ok=True)
            record = {
                "event": "feishu_deadletter",
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "_ts": time.time(),
                "channel": channel,                 # auto / manual（同一文件区分来源）
                "message_id": mid,                  # 稳定事件身份；无 ID 的旧调用保留空串
                "error": str(error)[:500],
                "attempts": attempts,               # 落死信前的总尝试次数（首试 + 重试）
                "resend_attempts": 0,               # 重投计数，resend_deadletters 失败时累加
                "title": _payload_summary(payload),
                "payload": payload,                 # 原文留存，供重投
            }
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except Exception:
        _swallow("exec.gm_bridge.feishu._write_deadletter")  # 落盘异常不得炸主链
        return False


def send_feishu_payload(payload: dict, success_log: str = "", error_prefix: str = "feishu",
                        trigger_urgent_alarm_after_success: bool = False,
                        message_id: str = "") -> bool:
    """发送卡片/文本到自定义机器人。返回 True=成功。

    原四个参数及顺序不变；稳定 message_id 为可选追加参数，旧调用无需修改。
    trigger_urgent_alarm_after_success 参数保留兼容（当前自建机器人无升级告警通道）。
    """
    sent, _err = send_feishu_payload_ex(
        payload, success_log, error_prefix, trigger_urgent_alarm_after_success,
        message_id=message_id)
    return sent


def send_feishu_payload_ex(payload: dict, success_log: str = "", error_prefix: str = "feishu",
                           trigger_urgent_alarm_after_success: bool = False,
                           max_attempts: int = 3, message_id: str = ""):
    """同 send_feishu_payload，但返回 (sent: bool, error: str) 供调用方落盘留痕。

    原 max_attempts 位置与语义不变；message_id 仅在末尾可选追加。
    - 网络/解析异常、19006 internal error → 共用 max_attempts 与 2s/4s 有界退避；
    - 限频仍走独立 5s/15s/30s 退避，耗尽落死信；
    - 19024 关键词/签名等确定性业务错误 → 不重试、不落死信；
    - 已送达稳定 ID 直接判成功；仍在死信队列的稳定 ID 交给补投入口，不另起发送。
    """
    mid = str(message_id or "").strip()
    if mid and was_message_delivered(mid):
        return True, ""
    if mid and deadletter_exists(mid):
        err = f"message_id 已在死信队列，等待补投: {mid}"
        print(f"[{error_prefix}] {err}")
        return False, err
    url = get_webhook()
    if not url:
        err = "webhook 未配置（GM_FEISHU_WEBHOOK 或 runtime/feishu_webhook.txt）"
        print(f"[{error_prefix}] {err}")
        return False, err
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err = ""
    net_retries = 0   # 网络/解析/19006 已重试次数（2s/4s，上限 max_attempts-1 次）
    rl_retries = 0    # 限频已重试次数（RATE_LIMIT_BACKOFF 长退避，独立预算）
    attempts = 0      # 总尝试次数（含两通道），写入死信记录
    while True:
        attempts += 1
        try:
            body = _post_once(url, data)
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            if _is_rate_limit_exc(e):
                # 限频异常（HTTP 429 等）：长退避重试；耗尽落死信
                if rl_retries < len(RATE_LIMIT_BACKOFF):
                    wait = RATE_LIMIT_BACKOFF[rl_retries]
                    rl_retries += 1
                    print(f"[{error_prefix}] 触发飞书频率限制，{wait}s 后第{rl_retries}次重投: {last_err[:120]}")
                    time.sleep(wait)
                    continue
                _write_deadletter(payload, last_err, attempts, "auto", mid)
                print(f"[{error_prefix}] ❌ 限频重试{rl_retries}次仍失败，已落死信 "
                      f"{_deadletter_path()}（resend_deadletters 可重投）: {last_err[:200]}")
                return False, last_err
            # 普通瞬时异常：维持 10-14 语义（max_attempts 次尝试，退避 2s/4s）
            if net_retries < max(1, max_attempts) - 1:
                net_retries += 1
                wait = net_retries * 2
                print(f"[{error_prefix}] 第{net_retries}次发送失败，{wait}s 后重试: {last_err[:120]}")
                time.sleep(wait)
                continue
            _write_deadletter(payload, last_err, attempts, "auto", mid)
            print(f"[{error_prefix}] {max(1, max_attempts)}次尝试均失败，已落死信 "
                  f"{_deadletter_path()}: {last_err[:200]}")
            return False, last_err
        ok = body.get("code") == 0 or body.get("StatusCode") == 0
        if ok:
            _record_delivery(mid, "send")
            return True, ""
        if _is_rate_limit_body(body):
            # 限频返回体（code 11232 / 频率关键词）：长退避重试；耗尽落死信
            last_err = f"飞书限频: {body}"
            if rl_retries < len(RATE_LIMIT_BACKOFF):
                wait = RATE_LIMIT_BACKOFF[rl_retries]
                rl_retries += 1
                print(f"[{error_prefix}] 触发飞书频率限制，{wait}s 后第{rl_retries}次重投: {str(body)[:120]}")
                time.sleep(wait)
                continue
            _write_deadletter(payload, last_err, attempts, "auto", mid)
            print(f"[{error_prefix}] ❌ 限频重试{rl_retries}次仍失败，已落死信 "
                  f"{_deadletter_path()}（resend_deadletters 可重投）: {last_err[:200]}")
            return False, last_err
        if _is_transient_service_body(body):
            # 19006 是普通有界瞬时通道，不得落入下面的永久业务错误分支。
            last_err = f"飞书返回异常: {body}"
            if net_retries < max(1, max_attempts) - 1:
                net_retries += 1
                wait = net_retries * 2
                print(f"[{error_prefix}] 飞书 19006 瞬时服务错误，{wait}s 后第{net_retries}次重试")
                time.sleep(wait)
                continue
            _write_deadletter(payload, last_err, attempts, "auto", mid)
            print(f"[{error_prefix}] ❌ 19006 重试耗尽，已落死信 "
                  f"{_deadletter_path()}: {last_err[:200]}")
            return False, last_err
        # 永久业务错误（19024 关键词不匹配/签名校验等）：重试无意义，直接判负，不落死信
        err = f"飞书返回异常: {body}"
        print(f"[{error_prefix}] {err}")
        return False, err


def resend_deadletters(path: str = "", limit: int = 20) -> dict:
    """有界死信重投；由 watcher 低频后台线程或人工显式调用。

    - 每批最多处理 min(limit, RESEND_BATCH_LIMIT) 条，未处理记录原样保留；
    - 成功/已送达 → 从死信文件移除并写送达回执与补投审计；
    - 失败 → 保留并累加 resend_attempts、记录 last_resend_error/time 与审计；
    - 每条仅单次 _post_once，不调用 send_feishu_payload_ex，不递归重试/落新死信；
    - 原子重写：先写 .tmp 再 os.replace；坏行、未处理行及期间新追加行均保留；
    - 空文件/仅空白行直接返回，不做无意义重写，避免 watcher 周期任务刷新文件 mtime；
    - 返回 {"total", "resent", "kept", "path", "results"}，results 供 watcher 落 pushes。
    """
    path = path or _deadletter_path()
    if not os.path.exists(path):
        return {"total": 0, "resent": 0, "kept": 0, "path": path, "results": []}
    try:
        batch_limit = max(0, min(int(limit), RESEND_BATCH_LIMIT))
    except (TypeError, ValueError):
        batch_limit = 20
    with open(path, encoding="utf-8") as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    if not lines:
        return {"total": 0, "resent": 0, "kept": 0, "path": path, "results": []}
    url = get_webhook() if batch_limit else ""
    kept, results, resent, total = [], [], 0, 0
    for ln in lines:
        try:
            entry = json.loads(ln)
            if not isinstance(entry, dict):
                raise ValueError("deadletter is not an object")
        except Exception:
            kept.append(ln)  # 坏行原样保留，不占本批有效消息额度
            continue
        if total >= batch_limit:
            kept.append(ln)  # 本批未处理：保留原始行，不虚增失败计数
            continue
        total += 1
        mid = str(entry.get("message_id") or "").strip()
        ok, err, already_sent = False, "", False
        if mid and was_message_delivered(mid):
            # 正常发送已成功但死信删除前曾崩溃：只清理，不再次调用 webhook。
            ok, already_sent = True, True
        elif not url:
            err = "webhook 未配置"
        else:
            try:
                body = _post_once(url, json.dumps(entry.get("payload") or {},
                                                  ensure_ascii=False).encode("utf-8"))
                ok = body.get("code") == 0 or body.get("StatusCode") == 0
                if not ok:
                    err = f"飞书返回异常: {body}"
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
        if ok:
            resent += 1
            _record_delivery(mid, "resend")
            print(f"[feishu] 死信重投成功（{entry.get('time', '?')} {entry.get('title', '')}）")
        else:
            entry["resend_attempts"] = int(entry.get("resend_attempts", 0) or 0) + 1
            entry["last_resend_error"] = str(err)[:500]
            entry["last_resend_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
            kept.append(json.dumps(entry, ensure_ascii=False))
            print(f"[feishu] 死信重投失败（第{entry['resend_attempts']}次），保留待下次: {str(err)[:120]}")
        _write_resend_audit(entry, ok, err, already_sent)
        results.append({"message_id": mid, "title": str(entry.get("title") or ""),
                        "sent": ok, "error": str(err or ""),
                        "already_sent": already_sent})
    # 网络阶段不持有锁，主推送可继续落死信；最终短暂锁内保留其新追加行并原子替换。
    with _DEADLETTER_LOCK:
        with open(path, encoding="utf-8") as f:
            current = [ln for ln in f.read().splitlines() if ln.strip()]
        if current[:len(lines)] != lines:
            # 另一个写入者改了本次快照：宁可中止重写，也不能覆盖其数据。
            raise RuntimeError("死信文件在补投期间被外部修改，本次重写已中止")
        trailing = current[len(lines):]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for kept_ln in kept + trailing:
                f.write(kept_ln + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    return {"total": total, "resent": resent, "kept": len(kept) + len(trailing),
            "path": path, "results": results}
