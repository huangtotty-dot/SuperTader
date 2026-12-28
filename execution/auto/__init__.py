# -*- coding: utf-8 -*-
"""execution/auto — 掘金自动/模拟盘策略入口包（2026-12-28 清理 OSC 后）。

当前保留策略：
  · gm_main_main_wave.py          主升浪趋势策略（新掘金 ID f07270e0…，模拟盘）
  · gm_main_sector_rotation.py    板块轮动 × 首次站上5日线（新掘金 ID 842bcd59…，模拟盘）
  · sector_rotation_gm_backtest.py 板块轮动离线/掘金回测入口
  · _gm/gm_bridge/feishu.py       通用飞书推送工具（iopv_snapshot 等复用）
"""
