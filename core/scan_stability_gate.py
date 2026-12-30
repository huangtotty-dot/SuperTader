# -*- coding: utf-8 -*-
"""双策略收盘扫描输入稳定性门禁（2026-12-30 任务书 F5/D5）。

复用 EOD 的 waiting_state / eod_input_fingerprint（不改 EOD 起始终了强一致闸门）：
  · 扫描开始前：写入依赖（今日行修复/breadth EOD）不处于运行中，且能取得有效输入指纹；
  · 扫描结束后：依赖仍不在运行，且输入指纹与开始前一致；
  · 任一不满足 → 调用方不得写 pending/scan/followup、不得推送、不得设置当日 scan_done，
    后续 16:05/16:35/17:05 槽位仍可重试。
"""
from __future__ import annotations

from pathlib import Path

# 2026-12-30：策略扫描门禁只关心「数据输入」是否稳定；策略自身的输出（两个策略
# 的 pending/scan_latest/slot_ledger/history/events）不属于数据输入，且双策略在
# 15:15/16:05 同槽并发扫描，彼此的发布会改写这些文件 ⇒ 必须从指纹里排除，否则
# 先发布的一方会把另一方的 end_scan_gate 顶成 inputs_changed_during_scan。
_SCAN_EXCLUDE_PREFIXES = (
    "t_io/state/sector_rotation_ma5",
    "t_io/state/main_wave",
)


def _module(root=None):
    from core import eod_research_chain as _erc
    return _erc


def _fingerprint(erc, day, root):
    try:
        return erc.eod_input_fingerprint(day, root, exclude_paths=_SCAN_EXCLUDE_PREFIXES)
    except TypeError:
        # 兼容测试里只接受 (day, root) 的 mock / 旧签名
        return erc.eod_input_fingerprint(day, root)


def begin_scan_gate(as_of: str, root=None) -> dict:
    day = str(as_of or "")[:10]
    r = Path(root) if root is not None else None
    try:
        erc = _module()
        r = r if r is not None else erc.ROOT
        try:
            wait = erc.waiting_state(day, r)
        except Exception as exc:
            return {"ok": False, "reason": "input_waiting_check_failed",
                    "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        if wait is not None:
            return {"ok": False, "reason": "input_writer_running", "waiting": wait}
        try:
            snap = _fingerprint(erc, day, r)
        except Exception as exc:
            return {"ok": False, "reason": "input_fingerprint_unavailable",
                    "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        sha = snap.get("sha256") if isinstance(snap, dict) else None
        if not isinstance(sha, str) or not sha:
            return {"ok": False, "reason": "input_fingerprint_unavailable",
                    "error": "fingerprint_missing_sha256"}
        return {"ok": True, "as_of": day, "sha256": sha,
                "code_version": snap.get("code_version"), "root": str(r)}
    except Exception as exc:
        return {"ok": False, "reason": "input_fingerprint_unavailable",
                "error": f"{type(exc).__name__}: {str(exc)[:160]}"}


def end_scan_gate(as_of: str, begin: dict, root=None) -> dict:
    day = str(as_of or "")[:10]
    if not isinstance(begin, dict) or begin.get("ok") is not True:
        return {"ok": False, "reason": "scan_gate_not_started",
                "begin": begin}
    r = Path(root) if root is not None else None
    try:
        erc = _module()
        r = r if r is not None else erc.ROOT
        try:
            wait = erc.waiting_state(day, r)
        except Exception as exc:
            return {"ok": False, "reason": "input_waiting_check_failed",
                    "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        if wait is not None:
            return {"ok": False, "reason": "input_writer_running", "waiting": wait}
        try:
            snap = _fingerprint(erc, day, r)
        except Exception as exc:
            return {"ok": False, "reason": "input_fingerprint_unavailable",
                    "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        end_sha = snap.get("sha256") if isinstance(snap, dict) else None
        if not isinstance(end_sha, str) or not end_sha:
            return {"ok": False, "reason": "input_fingerprint_unavailable",
                    "error": "fingerprint_missing_sha256"}
        begin_sha = begin.get("sha256")
        if end_sha != begin_sha:
            return {"ok": False, "reason": "inputs_changed_during_scan",
                    "begin_sha256": begin_sha, "end_sha256": end_sha}
        return {"ok": True, "as_of": day, "sha256": end_sha}
    except Exception as exc:
        return {"ok": False, "reason": "input_fingerprint_unavailable",
                "error": f"{type(exc).__name__}: {str(exc)[:160]}"}


__all__ = ["begin_scan_gate", "end_scan_gate"]
