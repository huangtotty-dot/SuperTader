# coding=utf-8
r"""GM 终端兼容参数表：只保留现行 OSC 与 GM regime 投影。

旧镜像做 T 的 ``PARAMS`` / ``STOCK_PARAMS`` 已随孤立消费模块退场；手动做 T 的
唯一真源仍是仓根 ``config.py``，不得把两侧同名但异义的参数值互相对齐。

本文件仍是 ``config.params`` 的 GM 终端入口。OSC 数值在此逐项保留，GM regime
由 ``core.index_regime_params`` 的确定性投影提供；导入失败直接失败，禁止用另一份
副本或静默默认值掩盖部署缺文件。
"""

from core.index_regime_params import GM_INDEX_REGIME_PARAMS as INDEX_REGIME_PARAMS


PARAMS = {
    # 成交回报的费用试算。原表只有旧做 T 的 commission_rate，而消费者读取
    # commission_ratio 并回退 0.00015；显式登记同一有效值，不改变费用口径。
    "commission_ratio": 0.00015,

    # OSC 下单通道
    "osc_limit_slippage_bp": 0,          # 0=市价单；>0=限价开盘价±bp

    # OSC 买侧与预算。数值保持 2026-12-25 改造前有效值。
    "osc_enabled": True,
    "osc_top_n": 4,
    "osc_board_top_n": 5,
    "osc_universe_full_market": True,
    "osc_single_budget": 100000.0,
    "osc_daily_budget": 400000.0,
    "osc_cash_headroom": 0.95,
    "osc_exec_time_hhmm": 1000,
    "osc_order_poll_rounds": 3,
    "osc_order_poll_sleep_sec": 2.0,
    # 只认真实可用现金；预期解冻额/目标卖款不得直接计入预算。
    "osc_cash_release_poll_rounds": 3,
    "osc_cash_release_poll_sleep_sec": 2.0,
    "osc_cash_recovery_poll_rounds": 3,
    "osc_cash_recovery_poll_sleep_sec": 2.0,
    # 同一 try_buy 内首轮全池 + 最多两轮缺失代码重试。
    "osc_buy_data_time_budget_sec": 45.0,
    "osc_buy_data_retry_rounds": 2,
    "osc_buy_data_retry_chunk_size": 40,
    "osc_buy_data_retry_sleep_sec": 0.2,
    # uni_down 买侧总闸（2026-12-07 owner 批准恢复）。
    "osc_regime_gate_enabled": True,
    # 买不进替补：撤单、时效复检、候补顺移；10:20 后不再开新仓。
    "osc_backfill_enabled": True,
    "osc_backfill_rounds": 2,
    "osc_backfill_first_hhmm": 1008,
    "osc_backfill_interval_min": 6,
    "osc_backfill_deadline_hhmm": 1020,

    # OSC 卖侧。Tcombo 三档目标为 2026-12-20 owner 直投的 -0.5%。
    "osc_sell_enabled": True,
    "osc_stop_pct": 0.05,
    "osc_stop_deep_dev20": -0.07,
    "osc_hold_days": 5,
    "osc_pop_target_pct": 0.03,          # 非 Tcombo 回退/探测旧目标
    "osc_pop_target_weak": -0.005,
    "osc_pop_target_mid": -0.005,
    "osc_pop_target_hot": -0.005,
    "osc_morning_sell_time_hhmm": 1000,
    "osc_sell_time_hhmm": 1450,

    # 只读影子，不调用委托、不改正式账本。
    "osc_preplace_probe_enabled": True,
    "osc_full_hold_shadow_enabled": True,
}

# INDEX_REGIME_PARAMS 是 core.index_regime_params.GM_INDEX_REGIME_PARAMS 的兼容名。
# 旧的 INDEX_INTRADAY_PARAMS / SENTIMENT_PARAMS 空占位不再导出。
