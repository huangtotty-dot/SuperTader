# coding=utf-8
r"""
config/params.py — 全局参数

融合自 E:\06_T\config.py，仅保留回测所需参数。
gm.api 环境下不使用飞书/系统报警/文件IO等功能。

注意: signals/ 目录（非 signal/）避免覆盖 Python stdlib
"""

# ==================== 核心做T参数 ====================
PARAMS = {
    "poll_interval": 15,
    "rsi_period": 14,
    "rsi_overbought": 78,
    "rsi_oversold": 35,
    "bb_period": 20,
    "bb_std": 2.0,
    "ema_fast_period": 8,
    "ema_slow_period": 21,
    "min_amplitude": 0.015,
    "commission_rate": 0.00015,
    "cooldown_minutes": 30,
    "sell_floor_ratio": 0.5,
    "index_regime_intraday_lock": True,
    "max_single_position_pct": 0.80,
    # WP-B19-rev(2026-08-28): -8% 硬止损替代 MA5 破位清仓（见 exit_strategy_mining_20260828 报告）
    # TODO(PhaseD): 8% 为日线 close 模拟最优值，实盘/分钟级触发可微调
    "hard_stop_pct": 0.08,
    "repeat_signal_gap_minutes": 60,
    "repeat_signal_price_move": 0.004,
    "repeat_signal_score_boost": 10,
    "buy_signal_price_move": 0.004,
    "buy_signal_score_boost": 4,
    "add_pos_signal_price_move": 0.003,
    "add_pos_signal_score_boost": 3,
    "sell_repeat_block_minutes": 60,
    "sell_signal_price_move": 0.003,
    "sell_signal_score_boost": 4,
    "panic_sell_signal_price_move": 0.002,
    "panic_sell_signal_score_boost": 2,
    "stand_down_min_amplitude": 0.010,
    "stand_down_flat_range_gap": 0.0015,
    "stand_down_score_gap": 10,
    "idle_log_minutes": 10,
    "scan_timeout_seconds": 12,
    "cache_ttl_seconds": 180,
    "cache_cleanup_limit": 200,
    "vol_ratio_confirm": 1.5,
    "vol_confirm_boost": 3,
    "macd_strong_threshold": 0.0008,
    "macd_strong_boost": 3,
    "max_buy_times_per_stock": 1,
    "max_sell_times_per_stock": 3,
    "max_holding_minutes": 30,
    "sell_score_boost_holding": 1,
    "sell_holding_min_minutes": 20,
    "sell_holding_strict_minutes": 35,
    "sell_score_boost_eod": 8,
    "sell_momentum_drop_threshold": 0.002,
    "sell_momentum_bonus": 8,
    "buy_confirm_min_seconds": 30,
    "buy_confirm_min_factors": 1,
    "buy_confirm_min_score": 25,
    "buy_rebound_min_score_gap": 4,
    "buy_priority_margin": 2,
    "buy_soft_margin": 2,
    "buy_soft_min_support_factors": 1,
    "buy_starvation_days": 3,
    "buy_starvation_relax_seconds": 25,
    "buy_starvation_relax_factors": 2,
    "buy_starvation_relax_gap": 2,
    "buy_starvation_relax_ttl_days": 2,
    "sell_fast_path_min_gap": 20,
    "post_sell_rebuild_min_seconds": 30,
    "post_sell_rebuild_buy_threshold_penalty": 2,
    "post_sell_rebuild_relax_gap": 4,
    "post_sell_rebuild_relax_factors": 3,
    "post_sell_rebuild_weak_gate_discount": 0.5,
    "sell_confirm_min_factors": 3,
    "sell_confirm_min_seconds": 30,
    "max_t_cycles_per_stock": 4,
    "post_sell_rebuild_minutes": 12,
    "post_sell_rebuild_price_gap": 0.003,
    "post_sell_rebuild_score_gap": 6,
    "awaiting_buyback_ttl_minutes": 240,
    # WP-B18: 回补记忆跨日持久化有效期（交易日数，覆盖隔夜+短回踩，拒绝死单；Phase D 寻优域）
    "buyback_persist_days": 3,
    "awaiting_buyback_score_boost": 15,
    "awaiting_buyback_score_boost_weak": 8,
    "awaiting_buyback_threshold_relax": 10,
    "awaiting_buyback_threshold_relax_weak": 5,
    "awaiting_buyback_price_gap": 0.003,
    "awaiting_buyback_vwap_gap": 0.998,
    "awaiting_buyback_rsi_strong": 45,
    "awaiting_buyback_rsi_weak": 50,
    # WP-B07 回补价格记忆·高接门控（2026-08-08 W32表决）：
    # 回补价 > 前卖价×(1+delay_pct) → BUY_LOW 延迟；(downgrade_pct, delay_pct] 区间 → 数量降档减半
    # TODO(PhaseD): 以下两值为临时定值，寻优前日常复盘只记录不调整
    "buyback_above_sell_delay_pct": 0.01,
    "buyback_above_sell_downgrade_pct": 0.0,
    "peak_decline_pct_threshold": 0.01,
    "peak_decline_min_minutes": 3,
    "peak_decline_penalty": 5,
    "double_top_pullback_threshold": 0.015,
    "double_top_min_gap_minutes": 30,
    "double_top_vol_shrink_threshold": 0.75,
    "double_top_rsi_threshold": 75,
    "double_top_price_proximity": 0.995,
    "trend_today_ret_threshold": 0.025,
    "trend_vwap_dev_threshold": 0.004,
    "market_state_threshold_bias": 3,
    "range_pos_low_threshold": 0.18,
    "range_pos_high_threshold": 0.85,
    "daily_context_enabled": True,
    "daily_cache_ttl_seconds": 1800,
    "daily_context_min_rows": 65,
    "index_regime_context_enabled": True,
    "index_temp_hot_score": 25.0,
    "index_temp_cold_score": -15.0,
    "index_temp_freeze_score": -25.0,
    "index_temp_clear_score": -40.0,
    "index_deterioration_delta": -10.0,
    "index_deterioration_days": 2,
    "index_stabilize_score": -10.0,
    "index_stabilize_days": 2,
    "index_pos_factor_uni_down": 0.6,
    "index_pos_factor_range": 1.0,
    "index_pos_factor_uni_up": 1.1,
    "index_pos_factor_cold": 0.6,
    "index_pos_factor_reduce": 0.4,
    "index_pos_factor_clear": 0.0,
    "index_defensive_buy_penalty": 8,
    "index_freeze_buy_penalty": 100,
    "index_defensive_sell_relief": 3,
    "index_reduce_sell_boost": 10,
    "index_clear_sell_boost": 100,
    "daily_ma_support_gap": 0.025,
    "daily_ma_support_loose_gap": 0.04,
    "daily_ma_breakdown_gap": 0.015,
    "daily_ma_hard_breakdown_gap": 0.035,
    "daily_overheat_ma10_gap": 0.08,
    "daily_overheat_ma20_gap": 0.12,
    "daily_overheat_day_ret": 0.065,
    "daily_support_buy_boost": 6,
    "daily_base_buy_boost": 3,
    "daily_trend_buy_boost": 2,
    "daily_overheat_buy_penalty": 8,
    "daily_breakdown_buy_penalty": 10,
    "daily_downtrend_buy_penalty": 5,
    "daily_breakdown_sell_boost": 7,
    "daily_overheat_sell_boost": 4,
    "daily_risk_buy_threshold_penalty": 8,
    "daily_overheat_buy_threshold_penalty": 6,
    "daily_support_buy_threshold_relief": 2,
    "profit_guard_open_gap_threshold": 0.005,
    "profit_guard_profit_max": 0.04,
    "profit_guard_profit_min": 0.0,
    "profit_guard_minutes_end": 600,
    "profit_guard_buy_threshold_add": 15,
    "profit_guard_buy_score_penalty": 8,
    "min_profit_space": 0.008,
    "morning_no_sell_until_minute": 10,
    "morning_no_sell_min_ret": 0.02,
    "morning_no_sell_until": 940,
    "min_15min_bars": 3,
    "rsi_15m_oversold": 35,
    "macd_15m_exhaustion_threshold": -0.001,
    "kinetic_exhaustion_boost": 10,
    "support_15m_boost": 8,
    "multi_bottom_15m_boost": 6,
    "ema_15m_improve_boost": 3,
    "volume_reversal_boost": 28,
    "bullish_reversal_min_pct": 0.01,
    "bullish_reversal_body_ratio": 0.60,
    "bullish_reversal_vol_multiplier": 1.0,
    "bullish_reversal_engulf": 0.995,
    "open_dip_max_mins": 15,
    "open_dip_decline_threshold": -0.015,
    "open_dip_buy_penalty": 25,
    "etf_stand_down_gap": 0.003,
    "notify_buy_threshold": 68,
    "notify_sell_threshold": 65,
    "notify_sell_early_threshold": 75,
    "notify_sell_panic_threshold": 60,
    "hard_sell_threshold_cap": 80,
    "hard_buy_threshold_cap": 80,
    "stock_qty_base_pct": 0.30,
    "stock_qty_strong_pct": 0.40,
    "stock_qty_weak_pct": 0.20,
    "stock_rebuild_base_pct": 0.50,
    "stock_rebuild_strong_pct": 0.80,
    "stock_rebuild_weak_pct": 0.30,
    "stock_min_trade_unit": 100,
    "stock_first_add_pct": 0.20,
    "stock_first_add_strong_pct": 0.30,
    "stock_first_add_weak_pct": 0.10,
    "stock_rebuild_tight_pct": 0.30,
    "vwap_buy_deviation": -0.020,
    # G4 支撑建仓闸（2026-08-05 owner决策：回踩支撑+RSI/MACD/BOLL联动+缩量才建仓）
    # TODO(PhaseD): 以下三值为临时定值，寻优前日常复盘只记录不调整
    "entry_rsi_low": 30,
    "entry_rsi_high": 55,
    "entry_vol_shrink": 0.95,
    # ── 超跌跳空确认的下单通道参数（`_OscGmGateway`）──
    # ⚠️ 2026-10-12：S1 执行器 / S1 与旧引擎的四个挂起闸（s1_mode_enabled、
    #    s1_open_align_enabled、s1_tail_enabled、s1_legacy_engine_enabled、
    #    legacy_engine_enabled）与 OGR 的两个开关（open_gap_reversal_shadow_enabled /
    #    open_gap_reversal_live_enabled）**均随其代码删除** —— 不再有任何读取方。
    #    （参数表里"开关制挂起"的历史理由：见 docs/solutions 的 S1 执行集成文档。）
    # 仅本键保留：它被 `_OscGmGateway.place_order` 读取，**超跌跳空确认共用该类**。
    "osc_limit_slippage_bp": 0,          # 0=市价单（沿用 gm_main 风格）；>0=限价 开盘价±bp

    # ── 超跌跳空确认选股策略 · 10:00 买侧（2026-10-10 施工，WS2；owner 决策：直接接掘金模拟盘
    #    实单，选股范围=猎手靠前板块成分股，无影子期）──
    # ⚠️ 2026-10-14 owner 决策：**选股宇宙扩展为全 A 股**（剔 ST/退市/北交所/B股，见
    #    prescreen.universe_board_map）；板块强度排名保留但按全市场口径现算。
    #    ⚠️ exp24 的 86% 触发率、exp9 的 Sharpe 顶点（top_n=4）、exp15 的板块口径均基于
    #    **猎手池**标定 —— 宇宙扩展后原标定结论需重验证，下列 top_n/board_top_n 数值
    #    **暂保持不动**（owner 未批准改数值），待全市场回测后再调。
    # 规则（冻结，见 execution/auto/oversold_gap_confirm/decision.py）：日线超跌(昨收<MA20) + 盘中 10:00 跳空高开守住
    #   (10:00棒 low≥昨收 且 close>昨收 且 close>VWAP) ⇒ 10:00 收盘买入，按 gap 取 top-N。
    # ⚠️ 默认 off（owner 翻启）：买+卖两侧全通。卖侧三件套已接线（次日早盘冲高卖 10:00 +
    #    SL5只深止损 14:50 + 满5交易日平仓）；板块过滤用「涨停数替身」（前一日涨幅≥9.5%家数
    #    top-N 板块，exp15/21 定稿，非 daily_summary 排名）。翻启后只在掘金模拟盘下单；
    #    ⚠️ 2026-10-12 起本策略独占该账户（S1 已整链删除），osc_daily_budget 是自身上限。
    # ⚠️ 必须落在 PARAMS（gm_main 闸函数读这张表；B7 开关错放 INDEX_REGIME_PARAMS 的前科）。
    "osc_enabled": True,   # 超跌跳空确认 10:00 买侧总闸（2026-10-12 owner 决策 C：翻启，接替 S1）
    "osc_top_n": 4,              # 每日按 gap 取最强前 N（exp9 Sharpe 顶点）
    "osc_board_top_n": 5,        # 盘前取全市场前 N 热门板块的成分股为候选范围（2026-10-14 起全市场口径；数值沿用猎手池标定，待重验证）
    # 宇宙总闸（2026-10-14 新增）：True=全市场（当前行为）；False=退回猎手池（扩展前）。
    # 为什么留这个闸：宇宙扩展只有**行为证据**（候选 292→357、热门板块换成医药生物/军工），
    #   没有**通过的回测证据** —— exp9/exp24 的标定都在猎手池上，而补做的那次 A/B
    #   （t_io/validation/weak_strong/exp27_osc_universe.py）因"窄臂用今天的韭研快照"带事后选择偏差
    #   而**判为无效**（ΔSharpe −0.964 不可采信）。⇒ 要一个当天能翻的回退闸，
    #   不必改代码、也不必动 industry_map.csv（那会让入库文件变成工作区改动）。
    "osc_universe_full_market": True,
    "osc_single_budget": 100000.0,  # 单票名义上限（元，对齐 OGR 10 万/腿）
    # B40：owner 2026-11-26 批准 pack_v2 日预算 40 万；GM 显式参数必须与 hooks 默认一致，
    # 否则这里的旧值会覆盖 DEFAULTS，令已批准配置静默失效。pack_v2 观察期不因此重置。
    "osc_daily_budget": 400000.0,   # 每日名义总额度（元，B40；2026-11-26 owner 直投）
    "osc_cash_headroom": 0.95,      # 单票占用现金封顶比例
    "osc_exec_time_hhmm": 1000,     # 10:00 触发（GM 1800s 首根 10:00 棒）
    "osc_order_poll_rounds": 3,
    "osc_order_poll_sleep_sec": 2.0,
    # 候选㊻：status=5 后再核验账户真实可用现金恢复；预期解冻额绝不直接计入预算。
    "osc_cash_release_poll_rounds": 3,
    "osc_cash_release_poll_sleep_sec": 2.0,
    # 候选㊾：早盘卖单回款只等待真实 available；目标金额绝不直接计入买入预算。
    "osc_cash_recovery_poll_rounds": 3,
    "osc_cash_recovery_poll_sleep_sec": 2.0,
    # 10:00 买侧数据链：同一 try_buy 内首轮全池 + 最多两轮缺失代码重试。
    # 预算只约束新请求/退避，不能中断已陷入阻塞的 GM SDK 调用；备用源仍未接入。
    "osc_buy_data_time_budget_sec": 45.0,
    "osc_buy_data_retry_rounds": 2,
    "osc_buy_data_retry_chunk_size": 40,
    "osc_buy_data_retry_sleep_sec": 0.2,
    # ── 买不进替补（顺移）：2026-10-14 首日事故对策 ────────────────────────────
    # 事故：gap 最大的两只全天封死涨停，市价单排巨量封单后到 15:00 才过期，19.8 万冻结一天。
    # 方案：10:00 首单未成交 ⇒ 撤单 ⇒ 候补**时效复检**（现价≥昨收 且 ≥当日累计VWAP 且非封死）
    #       ⇒ 通过才顺移额度。依据 doc/solutions/2026-10-14_OSC买不进替补机制设计.md（推荐 B）。
    # ✅ 2026-10-16 owner 拍板上线：回测过闸（Sharpe 0.384→0.518、年化 17.8%→24.0%，
    #    8 点稳健性网格全过，doc/solutions/2026-10-16_替补机制B方案回测验证.md）⇒ 默认开启。
    #    开关保留：翻 False 即回到"不撤不补"现状（行为与上线前逐位一致，单测钉住）。
    # ⚠️ 翻此键需重启策略进程（.gszq 壳一次性加载 PARAMS）。
    # ── 大盘 uni_down 买侧熔断 ───────────────────────────────────────────────
    # 候选㊸（2026-11-26）曾按 E0 口径（次日全天 high 触 pop）拍板撤除；2026-12-07
    # 用 E1 口径（10:00 棒 close 触 pop）重做 regime A/B 翻案：E0 把 uni_down 日
    # pop 率高估成 58%，E1 真实仅 33%、费后 -2.37%/笔；恢复总闸收益差 +414.7%
    # （见 doc/research/2026-12-07_11月至今盈亏深度归因.md 第八节）。
    # owner 2026-12-07 拍板恢复：uni_down 日零 BUY，range/uni_up 照买。
    # 弱势日风控由 Tcombo（temp≤40：pop+2%/3日/-3%普适止损）独立兜底。
    # 回滚 = 置 False（候选㊸ 的撤闸态）；注意边界：分板闸仍独立拦截。
    "osc_regime_gate_enabled": True,  # 大盘 uni_down 总闸（2026-12-07 候选㊿-v1 恢复，owner 授权）
    "osc_backfill_enabled": True,    # 总闸（owner 2026-10-16 拍板上线）
    "osc_backfill_rounds": 2,        # 最多补 N 轮
    "osc_backfill_first_hhmm": 1008,  # 首轮补单时点（10:08）
    "osc_backfill_interval_min": 6,   # 轮次间隔（分钟）
    "osc_backfill_deadline_hhmm": 1020,  # 此点之后**不再开新仓**（与"最多N轮"双保险）
    # ── 卖侧（2026-10-10 接线，exp19 owner 拍板 SL5只深；只动掘金模拟盘）──
    "osc_sell_enabled": True,        # 卖侧总闸（随 paper_enabled 一起生效）
    "osc_stop_pct": 0.05,            # 深超跌 close 止损线（−5%）
    "osc_stop_deep_dev20": -0.07,    # dev20 < 此值才挂止损（SL5只深）
    "osc_hold_days": 5,              # 持有满 N 交易日到期平仓（死拿5天 horizon）
    "osc_pop_target_pct": 0.03,      # 非 Tcombo 回退/探测旧目标（+3%）
    # 2026-12-20 owner 直投生产：Tcombo 早盘 pop 目标三档统一下调至 -0.5%（概率稳妥档）
    "osc_pop_target_weak": -0.005,
    "osc_pop_target_mid": -0.005,
    "osc_pop_target_hot": -0.005,
    "osc_morning_sell_time_hhmm": 1000,  # 早盘冲高卖检查时点（10:00，与买侧同刻）
    "osc_sell_time_hhmm": 1450,      # 收盘止损检查时点（14:50）
    # ── 预挂目标限价 S0 影子探测（2026-10-19，只记录不下单）──
    # 开启后 09:31 落盘计划、10:00 用 60s 棒回填触及/参照价到 preplace_probe_{date}.json。
    # 设计与判据：doc/research/2026-10-19_预挂目标限价_paper实验设计.md
    "osc_preplace_probe_enabled": True,    # S0 影子探测（2026-10-19 owner 批准开始）；只记录不下单
    # 候选㊲：覆盖全部 T+1 可卖持仓的 P1 目标限价 / P2 板块退潮独立影子。
    # 仅写 validation；不调用委托、不改账本。迟到启动只进 late_start，不计自然样本。
    "osc_full_hold_shadow_enabled": True,  # 2026-12-16 owner 要求立即启动；重启后生效
    # 文档：doc/research/2026-10-10_超跌跳空确认第一轮实验结论.md §8（接线定稿）
}

# 华工科技 000988 个股专属参数
STOCK_PARAMS = {
    "000988": {
        "min_profit_space": 0.010,
        "vol_ratio_confirm": 1.8,
        "stock_qty_base_pct": 0.3,
        "stock_qty_strong_pct": 0.29,
        "morning_no_sell_until": 1000,
        "morning_no_sell_min_ret": 0.030,
        "rsi_overbought": 75,
        "rsi_oversold": 32,
        "open_dip_decline_threshold": -0.015,
        "open_dip_buy_penalty": 10,
        "awaiting_buyback_vwap_gap": 0.975,
        "awaiting_buyback_score_boost": 25,
        "max_buy_times_per_stock": 3,
        "max_sell_times_per_stock": 2,
        "max_t_cycles_per_stock": 4,
        "cooldown_minutes": 25,
        "sell_holding_min_minutes": 15,
        "stand_down_min_amplitude": 0.015,
        "buy_confirm_min_score": 16,
        "bullish_reversal_min_pct": 0.006,
        "bullish_reversal_body_ratio": 0.50,
        "bullish_reversal_vol_multiplier": 0.7,
        "vwap_buy_deviation": -0.022,
        "high_buy_score_bypass": True,
        "high_buy_score_threshold": 90,
        "high_buy_score_vwap_gap": 0.018,
        "daily_trade_limit": 3,
        "min_profit_per_t": 0.006,
        "max_micro_profit_per_day": 3,
        "take_profit_pct": 0.0212,
        "take_profit_time_after": 1000,
        "stock_rebuild_strong_pct": 0.59,
        "stock_first_add_pct": 0.27,
        "notify_sell_threshold": 63,
        "notify_buy_threshold": 43,
    },
    # 以下标的沿用全局 PARAMS 默认值，标记为"未适配"
    "600481": {
        "_note": "双良节能 - 未适配，沿用全局默认参数",
        # WP-B22: M2 池闸个股定制——单手 435 元，留 ~8% 余量
        "m2_lot_value_min": 400,
        # 0827 owner 批复：20 日均成交额 1.97 亿 < 全局 2 亿卡线（解禁空转），覆盖为 1.5 亿
        "m2_amount20_min": 150000000,
        # 2026-08-31: 破位/过热门控保持保守（显式标注，auto 侧 RiskManager 已接入）
        "allow_breakdown_buy": False,
        "allow_overheated_buy": False,
    },
    "600176": {
        "_note": "中国巨石 - 未适配，沿用全局默认参数",
    },
    "603667": {
        "_note": "五洲新春 - 未适配，沿用全局默认参数",
    },
    "300054": {
        "_note": "鼎龙股份 - 未适配，沿用全局默认参数（2026-08-05 入池）",
    },
    "300364": {
        "_note": "中文在线 - 未适配，沿用全局默认参数（2026-08-05 入池）",
    },
    "002639": {
        "_note": "雪人集团 - 未适配，沿用全局默认参数（2026-08-05 入池）",
    },
    "300153": {
        "_note": "科泰电源 - 未适配，沿用全局默认参数（2026-08-05 入池）",
    },
    "300456": {
        "_note": "赛微电子 - 未适配，沿用全局默认参数（2026-08-05 入池）",
    },
    "002202": {
        "_note": "金风科技 - 未适配，沿用全局默认参数（2026-08-05 入池，实盘亏损票）",
    },
    "002536": {
        "_note": "飞龙股份 - 未适配，沿用全局默认参数（2026-08-05 入池，实盘亏损票）",
    },
    "002176": {
        "_note": "江特电机 - 未适配，沿用全局默认参数（2026-08-05 入池，实盘亏损票）",
    },
    "600584": {
        "_note": "长电科技 - 未适配，沿用全局默认参数（2026-08-05 入池，实盘亏损票；2026-09-28 改 pool=both 纳入自动盘）",
    },
    "688008": {
        "_note": "澜起科技 - 未适配，沿用全局默认参数（2026-09-28 入自动池，仿真对齐实盘）",
    },
    "600276": {
        "_note": "恒瑞医药 - 未适配，沿用全局默认参数（2026-09-28 入自动池，仿真对齐实盘）",
        # 2026-09-28 owner 拍板（方案A）：大盘低波动票，掘金口径 amp20=2.06% < 全局 3%
        # 会永久「仅观察」（止损后回补不回来）。覆盖到 2% 留裕度；信号少/腿薄属预期，
        # 日复盘重点跟踪其做T贡献。
        "m2_amp20_min": 0.02,
    },
    "002261": {
        "_note": "拓维信息 - 未适配，沿用全局默认参数（2026-08-05 入池，实盘亏损票）",
    },
    "600089": {
        "_note": "特变电工 - 未适配，沿用全局默认参数（2026-08-05 入池，实盘亏损票）",
    },
    "002451": {
        "_note": "摩恩电气 - 未适配，沿用全局默认参数（2026-08-05 入池，实盘亏损票）",
        # 2026-08-31: 破位/过热门控保持保守（显式标注，auto 侧 RiskManager 已接入）
        "allow_breakdown_buy": False,
        "allow_overheated_buy": False,
        # 2026-08-31: M2 池闸个股覆盖——单手≈724元、20日均成交额≈1.0亿，
        # 全局门槛(lot≥2000/amt≥2亿)导致卖出后回补通道永久关闭（回测实证），留10-20%裕量
        "m2_lot_value_min": 600,
        "m2_amount20_min": 80000000,
    },
    "515180": {
        "_note": "红利ETF 防守仓 - WP-E4 2026-08-24 纳入做T观察，低波动定制",
        # WP-B19-rev(2026-08-28): MA5 破位已替换为 -8% 硬止损；ETF 低波动，暂沿用全局 8%
        # （ TODO PhaseD: ETF 波动率显著低于个股，硬止损或可收紧至 5%）
        "hard_stop_pct": 0.08,
        # M2 池闸个股覆盖（红利ETF amp20≈0.8%、单手≈145元，全局硬编码门槛会永久拦截）
        "m2_amp20_min": 0.005,
        "m2_amount20_min": 30000000,
        "m2_lot_value_min": 100,
        # ETF 无印花税，往返佣金约 0.03%，做T目标价差 0.2%
        "min_profit_per_t": 0.002,
        "min_profit_space": 0.005,
        "vwap_buy_deviation": -0.006,
        "max_sell_times_per_stock": 2,
        "max_buy_times_per_stock": 2,
        "cooldown_minutes": 30,
        # 每笔做T量约 5,000 股（底仓 50,000 的 10%）
        "stock_qty_base_pct": 0.1,
    },
    "588170": {
        "_note": "科创芯片ETF - 未适配，沿用全局默认参数",
        "type": "etf",
        # 2026-08-31: 破位/过热个股放行（对齐根 config.py:416-422 既有设计意图，
        # ETF 激进做T；auto 侧 RiskManager 已接入该开关）
        "allow_breakdown_buy": True,
        "allow_overheated_buy": True,
        # 2026-08-31: M2 池闸个股覆盖——ETF 单手≈55~98元，全局 lot≥2000 永久拦截回补
        # （回测实证：卖出后永远补不回），参照 515180 红利ETF 口径；
        # lot_value_min 取 50（run8 实测 lot=98 元，首版 100 边界卡线未过，再修正）
        "m2_amp20_min": 0.005,
        "m2_amount20_min": 30000000,
        "m2_lot_value_min": 50,
    },
}

# ==================== 大盘态势判定参数（index_regime.py） ====================
INDEX_REGIME_PARAMS = {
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
    "streak_curve": ((1, 8.0), (3, 16.0), (5, 24.0), (8, 32.0), (10, 36.0), (13, 40.0)),
    "streak_cap": 40.0,
    "streak_late_day": 20,
    "late_penalty_mult": 2.0,
    "r1_half_factor": 0.5,
    "r0_cross_min": 3,
    "r0_vol_max": 1.0,
    "r0_pos_lo": 15.0,
    "r0_pos_hi": 65.0,
    "r0_factor": 0.6,
    "k_up_pct": 1.0,
    "k_down_pct": 1.0,
    "k_margin": 0.3,
    "k_boost": 9,
    "k_cross_bg": 2,
    "k_cross_bg_days": 15,
    "k_ma5_up_days": 3,
    "k_bull_streak_bg": 8,
    "k_anchor_recover_days": 2,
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
    "ma5_slope_eps_pct": 0.0,
    "full_above_ma5_confirm_days": 2,
    "full_above_ma5_bonus": 8,
    "ma60_break_ma5_slope_down_hard": True,
    "full_above_ma5_hard_up": True,
    "struct_hard_before_r2": True,
    "score_drop_turn_threshold": 15.0,
    "score_rise_turn_threshold": 15.0,
    "score_turn_hard_enabled": True,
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
    "breadth_ema_days": 10,
    "adl_lookback": 60,
    "vol_ratio_high": 1.2,
    "vol_ratio_low": 0.8,
    "vol_fade_factor": 0.4,
    "qvix_panic_pct": 0.85,
    "qvix_low_pct": 0.20,
    "qvix_panic_ret20": -0.05,
    "e5_dt_count": 30,
    "e5_dt_delta": -10.0,
    "e5_zt_count": 80,
    "e5_zt_delta": 10.0,
    "e5_zb_ratio": 0.45,
    "e5_zb_factor": 0.9,
    "e5_s_threshold": 15.0,
    "index_symbol_sh": "sh000001",
    "index_symbol_sz": "sz399001",
    "kline_count_sh": 900,
    "kline_count_sz": 450,
    "min_bars": 150,
    "http_timeout": 15,
    "http_retry": 2,
    "http_retry_sleep": 1.0,
}

# ==================== 大盘分时预警参数（回测中不使用，保留占位） ====================
INDEX_INTRADAY_PARAMS = {}

# ==================== 大盘热度参数（回测中暂不使用） ====================
SENTIMENT_PARAMS = {}
