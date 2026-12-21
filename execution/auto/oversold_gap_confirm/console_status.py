# -*- coding: utf-8 -*-
"""OSC 控制台可观测性格式化（纯函数，2026-12-21）。

背景：自动盘 CMD 窗口原先只在高频事件和每 30 分钟心跳时输出，盘中长时间
只有一行“心跳”，owner 无法判断策略此刻在等什么、是否还活着、下一动作是什么。
本模块只做**纯展示格式化**：不读写文件、不发网络、不参与任何交易判定。
真实状态由 hooks/gm_main 收集后传入。
"""
from __future__ import annotations

import datetime as _dt


def fmt_hhmm(value) -> str:
    """time/datetime → HH:MM。"""
    if value is None:
        return "--:--"
    return "%02d:%02d" % (int(getattr(value, "hour", 0)), int(getattr(value, "minute", 0)))


def fmt_duration(seconds) -> str:
    """把剩余秒数格式化成紧凑中文（1分05秒 / 2小时03分）。"""
    try:
        sec = int(max(0.0, float(seconds)))
    except (TypeError, ValueError, OverflowError):
        return "--"
    if sec < 60:
        return "%d秒" % sec
    if sec < 3600:
        return "%d分%02d秒" % (sec // 60, sec % 60)
    hours, rem = divmod(sec, 3600)
    return "%d小时%02d分" % (hours, rem // 60)


def fmt_money(value) -> str:
    """金额紧凑显示；None/NaN/Inf → --。"""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return "--"
    if number != number or number in (float("inf"), float("-inf")):
        return "--"
    if abs(number) >= 10000:
        return "%.2f万" % (number / 10000.0)
    return "%.0f" % number


def make_action(time_obj, label: str, done: bool, key: str) -> dict:
    return {
        "time": time_obj,
        "hhmm": fmt_hhmm(time_obj),
        "label": str(label),
        "done": bool(done),
        "key": str(key),
    }


def sort_actions(actions) -> list:
    """按时刻稳定排序；同一时刻保持调用方给定顺序（早盘卖先于买侧等）。"""
    return sorted(list(actions or []),
                  key=lambda a: (a["time"].hour, a["time"].minute))


def next_action(actions, now):
    """返回 (下一动作说明, action或None)。

    - 已到点但尚未完成的动作显示“已到点/待处理”，不假装已完成；
    - 全部完成返回“今日时点任务已完成”。
    """
    pending = [a for a in sort_actions(actions) if not a.get("done")]
    if not pending:
        return "今日时点任务已完成", None
    now_s = now.hour * 3600 + now.minute * 60 + now.second
    for action in pending:
        t = action["time"]
        target = t.hour * 3600 + t.minute * 60
        if target >= now_s:
            return ("%s %s（还有%s）"
                    % (action["hhmm"], action["label"],
                       fmt_duration(target - now_s))), action
    first = pending[0]
    return ("%s %s（已到点/待处理）" % (first["hhmm"], first["label"])), first


def current_phase(t, actions=None) -> str:
    """当前所处交易阶段（不依赖策略判定，只按墙钟分段落展示）。"""
    if t < _dt.time(9, 30):
        return "盘前准备"
    if t < _dt.time(9, 31):
        return "盘前就绪"
    if t < _dt.time(10, 0):
        return "早盘监控"
    if t < _dt.time(10, 20):
        return "开盘动作窗"
    if t < _dt.time(14, 45):
        return "持仓监控"
    if t < _dt.time(14, 57):
        return "收盘卖检查"
    if t <= _dt.time(15, 0):
        return "收盘结算"
    return "已收盘"


def is_active_window(t) -> bool:
    """高频动作窗口：每根 60s bar 输出一次状态。"""
    return ((_dt.time(9, 30) <= t <= _dt.time(10, 20))
            or (_dt.time(14, 45) <= t <= _dt.time(15, 0)))


def status_bucket(now) -> str:
    """静默窗口的 5 分钟节拍键。"""
    return "%s %02d:%02d" % (now.strftime("%Y-%m-%d"),
                             int(now.hour), (int(now.minute) // 5) * 5)


def render_status_line(now, *, phase: str, positions: int, pending: int,
                       spares: int, done_text: str, next_text: str,
                       cash=None, watcher_alive=None, bar_count=None,
                       regime=None, account_positions=None) -> str:
    """单行实时状态；字段缺省时省略，绝不输出 None 字面量。"""
    bits = [
        "%s [状态] 阶段:%s" % (now.strftime("%H:%M:%S"), phase),
        "策略持仓%d 挂单%d 候补%d" % (int(positions), int(pending), int(spares)),
    ]
    if account_positions is not None:
        bits.append("账户持仓%d" % int(account_positions))
    if cash is not None:
        bits.append("现金:%s" % fmt_money(cash))
    if watcher_alive is not None:
        bits.append("watcher:%s" % ("正常" if watcher_alive else "异常"))
    if bar_count is not None:
        bits.append("bar:%d只" % int(bar_count))
    if regime:
        bits.append("大盘:%s" % str(regime))
    bits.append("下一动作:%s" % next_text)
    bits.append("进度:%s" % done_text)
    return "[OSC] " + " | ".join(bits)


def render_startup_lines(today, *, mode: str, account: str, symbols_n: int,
                         candidates_n: int, positions_n: int,
                         switches, params_text: str, actions,
                         deadline_hhmm: str = "", watcher_alive=None,
                         log_file: str = "") -> list:
    """启动时的今日运行总览（多行，便于 CMD 窗口一眼看懂）。"""
    lines = ["[OSC][计划] ======= 今日运行计划 %s =======" % str(today)]
    header = ("策略: 超跌跳空确认(OSC) | 模式:%s | 账户:%s | 订阅:%s只 | "
              "候选:%s只 | 策略持仓:%s只"
              % (str(mode or "-"), str(account or "-"), int(symbols_n or 0),
                 int(candidates_n or 0), int(positions_n or 0)))
    lines.append("[OSC][计划] " + header)
    if switches:
        lines.append("[OSC][计划] 开关: " + " · ".join(str(s) for s in switches))
    if params_text:
        lines.append("[OSC][计划] 参数: " + str(params_text))
    if watcher_alive is not None or log_file:
        sys_bits = []
        if watcher_alive is not None:
            sys_bits.append("watcher:%s" % ("正常" if watcher_alive else "异常"))
        if log_file:
            sys_bits.append("日志:%s" % str(log_file))
        lines.append("[OSC][计划] 系统: " + " | ".join(sys_bits))
    lines.append("[OSC][计划] 今日时间表:")
    grouped = []
    for action in sort_actions(actions):
        if grouped and grouped[-1][0] == action["hhmm"]:
            grouped[-1][1].append(action["label"])
        else:
            grouped.append((action["hhmm"], [action["label"]]))
    for hhmm, labels in grouped:
        lines.append("[OSC][计划]   %s  %s" % (hhmm, " → ".join(labels)))
    if deadline_hhmm:
        lines.append("[OSC][计划]   %s  补单截止 / 此后不再开新仓" % str(deadline_hhmm))
    lines.append("[OSC][计划] 状态输出: 60s bar 驱动；静默时段每5分钟 + "
                 "09:30-10:20/14:45-15:00 每根bar + 状态变化立即打印")
    return lines


def render_session_marker(kind: str, now, positions=None) -> str:
    """午休/收盘一次性阶段提示。"""
    hhmm = now.strftime("%H:%M")
    if kind == "lunch":
        return ("[OSC] %s 午间休市 · 上午任务已结算，等待 13:00 恢复盘中监控"
                % hhmm)
    if kind == "close":
        extra = (" · 策略持仓 %d 只" % int(positions)) if positions is not None else ""
        return "[OSC] %s 收盘 · 今日交易时段结束%s（进程保持运行，等待掘金停止）" % (hhmm, extra)
    if kind == "resume":
        return "[OSC] %s 13:00 恢复盘中监控" % hhmm
    return "[OSC] %s %s" % (hhmm, kind)
