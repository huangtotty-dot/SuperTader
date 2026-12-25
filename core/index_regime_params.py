# -*- coding: utf-8 -*-
"""大盘态势参数的唯一真源。

本模块只含静态字面量和确定性投影：不导入 ``config``、不访问网络、不写文件。
监控完整版与 GM 精简版是两套算法；这里只统一它们共同使用的参数，绝不借单源化
把精简版未实现的机制参数注入 GM。
"""

INDEX_REGIME_DEFAULT_PARAMS = {
    # 合成与状态机
    "trend_weight": 0.60,
    "env_weight": 0.40,
    "enter_threshold": 25.0,
    "exit_threshold": 15.0,
    "enter_confirm_days": 2,
    "smooth_ema_days": 3,
    "hurst_window": 120,
    "hurst_smooth": 20,
    "exhaust_slope_pct": 0.80,
    "exhaust_bias_pct": 0.90,
    "exhaust_factor": 0.7,
    "score_cache_ttl": 1800,
    # 趋势/环境维度内权重
    "w_ma_streak": 0.35,
    "w_structure": 0.15,
    "w_adx": 0.18,
    "w_reg_r2": 0.17,
    "w_er": 0.08,
    "w_aroon": 0.07,
    "w_breadth": 0.35,
    "w_nhnl": 0.25,
    "w_volume": 0.25,
    "w_qvix": 0.15,
    # MA streak 与晚期风险
    "streak_curve": ((1, 8.0), (3, 16.0), (5, 24.0), (8, 32.0), (10, 36.0), (13, 40.0)),
    "streak_cap": 40.0,
    "streak_late_day": 20,
    "late_penalty_mult": 2.0,
    "r1_half_factor": 0.5,
    # 监控完整版独有：止跌退出与 MA5 恢复加分
    "uni_down_exit_above_ma5": True,
    "ma5_recover_streak_min": -5,
    "ma5_recover_bonus_base": 5.0,
    "ma5_recover_bonus_streak": 0.3,
    "ma5_recover_bonus_pos20": 0.12,
    "ma5_recover_bonus_cap": 15.0,
    # R0 震荡压缩
    "r0_cross_min": 3,
    "r0_vol_max": 1.0,
    "r0_pos_lo": 15.0,
    "r0_pos_hi": 65.0,
    "r0_factor": 0.6,
    # K-day 关键日跃迁
    "k_up_pct": 1.0,
    "k_down_pct": 1.0,
    "k_margin": 0.3,
    "k_boost": 9,
    "k_cross_bg": 2,
    "k_cross_bg_days": 15,
    "k_ma5_up_days": 3,
    "k_bull_streak_bg": 8,
    "k_anchor_recover_days": 2,
    # 监控完整版独有：价格结构强化
    "ma5_persist_days": 3,
    "ma20_break_bonus": 8,
    "ma60_break_bonus": 18,
    "ma_touch_bonus": 6,
    "structure_trigger": 10.0,
    "ma5_slope_eps_pct": 0.0,
    "full_above_ma5_confirm_days": 2,
    "full_above_ma5_bonus": 8,
    "ma60_break_ma5_slope_down_hard": True,
    "full_above_ma5_hard_up": True,
    "struct_hard_before_r2": True,
    "score_drop_turn_threshold": 15.0,
    "score_rise_turn_threshold": 15.0,
    "score_turn_hard_enabled": True,
    # SHARP 指标锐化
    "sharp_full": 22,
    "sharp_map_max": 40.0,
    "sharp_trigger": 32.0,
    "sharp_decay": 0.5,
    "sharp_suppress_same_dir": True,
    "sharp_fill_cross_bg": True,
    "s_clip_max": 100.0,
    "sharp_bo5_high": 5,
    "sharp_bo5_close": 2,
    "sharp_bo3_high": 3,
    "sharp_bo3_close": 1,
    "sharp_gap": 2,
    "sharp_vol_15": 1.5,
    "sharp_vol_12": 1.2,
    "sharp_vol_hi_score": 5,
    "sharp_vol_lo_score": 3,
    "sharp_ma5": 4,
    "sharp_ma10": 4,
    "sharp_fast_enter": True,
    "sharp_fast_enter_down": False,
    # 指标窗口
    "atr_len": 14,
    "adx_len": 14,
    "reg_len": 40,
    "er_len": 10,
    "er_smooth": 5,
    "aroon_len": 25,
    "aroon_smooth": 3,
    "exhaust_reg_len": 120,
    "bias_len": 20,
    "pct_lookback": 250,
    "qvix_pct_lookback": 750,
    # 广度、量能、QVIX
    "breadth_ema_days": 10,
    "adl_lookback": 60,
    "vol_ratio_high": 1.2,
    "vol_ratio_low": 0.8,
    "vol_fade_factor": 0.4,
    "qvix_panic_pct": 0.85,
    "qvix_low_pct": 0.20,
    "qvix_panic_ret20": -0.05,
    # E5 涨跌停规则
    "e5_dt_count": 30,
    "e5_dt_delta": -10.0,
    "e5_zt_count": 80,
    "e5_zt_delta": 10.0,
    "e5_zb_ratio": 0.45,
    "e5_zb_factor": 0.9,
    "e5_s_threshold": 15.0,
    # 监控完整版独有：E5 数据源；GM 的 E5 恒降级
    "e5_source": "ths",
    "e5_em_fallback": True,
    "e5_ths_cache": None,
    # 数据与 IO；state_dir 仅供监控完整版
    "index_symbol_sh": "sh000001",
    "index_symbol_sz": "sz399001",
    "kline_count_sh": 900,
    "kline_count_sz": 450,
    "http_timeout": 15,
    "http_retry": 2,
    "http_retry_sleep": 1.0,
    "state_dir": None,
    "min_bars": 150,
}

# 算法能力边界，不是参数值白名单。新增机制参数时必须明确归属，禁止悄悄进入 GM。
MONITOR_ONLY_PARAM_KEYS = frozenset({
    "ma5_persist_days", "ma20_break_bonus", "ma60_break_bonus", "ma_touch_bonus",
    "structure_trigger", "ma5_recover_streak_min", "ma5_recover_bonus_base",
    "ma5_recover_bonus_streak", "ma5_recover_bonus_pos20", "ma5_recover_bonus_cap",
    "uni_down_exit_above_ma5", "e5_ths_cache", "state_dir",
})
E5_SOURCE_PARAM_KEYS = frozenset({"e5_source", "e5_em_fallback"})

# 兼容投影：config.py 保持原 106 键覆盖层语义；GM 保持原 104 键全集语义。
MONITOR_INDEX_REGIME_PARAMS = {
    key: value for key, value in INDEX_REGIME_DEFAULT_PARAMS.items()
    if key not in MONITOR_ONLY_PARAM_KEYS
}
GM_INDEX_REGIME_PARAMS = {
    key: value for key, value in MONITOR_INDEX_REGIME_PARAMS.items()
    if key not in E5_SOURCE_PARAM_KEYS
}

__all__ = (
    "INDEX_REGIME_DEFAULT_PARAMS", "MONITOR_INDEX_REGIME_PARAMS",
    "GM_INDEX_REGIME_PARAMS", "MONITOR_ONLY_PARAM_KEYS", "E5_SOURCE_PARAM_KEYS",
)
