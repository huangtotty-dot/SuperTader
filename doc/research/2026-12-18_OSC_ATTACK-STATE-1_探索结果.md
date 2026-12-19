# 2026-12-18 OSC ATTACK-STATE-1：个股攻击延续与转弱评分探索结果

> 任务书：`doc/research/2026-12-18_OSC_ATTACK-STATE-1_个股攻击延续与转弱评分_探索任务书_DeepSeek.md`  
> 版本：`osc-attack-state-1`  
> 实现：`core/osc_attack_state_1.py`、`scripts/experiment/osc_attack_state_1_replay_20261218.py`、`tests/phase3/test_osc_attack_state_1.py`  
> 产物目录：`t_io/validation/osc_attack_state_1_20261218/`  
> 安全边界：只读统一 overlay 与冻结归档；未修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。

---

## 1. 一句话裁决

**`DISCOVERY_NEGATIVE`（A 阶段无因子提名）——六个固定价格结构状态因子在严格 PIT 完整日候选路径上均未满足冻结提名条件；因 A 阶段无提名，B 阶段 AS1 未运行，`performance_executed=false`、`performance=null`，无数值收益、成本或晋级结论。**

`formal_challenger_authorized=false`；`production_change_authorized=false`。

---

## 2. 三道前置闸（G0：数据、因果、新奇性）

### 2.1 新奇性 `novelty_audit.csv`

逐项对照 V0/R1-R4、V1/V2、V3、V4、BE1、J1、COHORT C1：

- 新因子只使用个股统一 5 分钟 OHLC 的**价格结构**：F1 突破保持、F2 HH/HL、F3 上攻效率、F4 无新高棒数、F5 固定分、F6 分数差；
- 不使用 RSI/MACD/EMA/ATR/VWAP 作为主特征，不使用行业/概念板块成员、EOD 排名、当前 watchlist 或不存在的选股猎手历史分数；
- 与 V0~V4/BE1/J1/COHORT C1 规则定义均不同义，`novelty_pass=true`；旧指标只进入 `old_signal_overlap.csv` 对照。

### 2.2 数据覆盖 `coverage_by_candidate.csv`

- 严格 PIT 完整日 **23 个**（`coverage_summary.strict_pit_complete_day_dates`），严格主样本候选 **513** 条；全部为 `outcome_status=closed_data_complete`，无开放删失混入（excluded_open_or_nonclosed=0）。
- 逐候选从统一 overlay 重建 D+1～D+5 路径（按 46 时钟 09:35～14:50 校验）：
  - 合法路径 **383** 条；
  - 非法/缺路径 **130** 条，全部单列并写明原因：
    - 127 条 `insufficient_future_calendar_days_for_D1_D5`（12-11、12-14 入场候选的 D+5 超出 overlay/模拟截止 2026-12-17）；
    - 3 条具体缺棒：`2026-10-26 13:20`、`2026-11-30 14:40`、`2026-12-02 13:15`。
  - 未前填、未把缺失填 0、未从其他日期借路径；无效路径不进入 state_events。
- 覆盖明细：`coverage_by_candidate.csv`、`invalid_samples.csv`；路径状态、参考价来源（`candidate_panel.entry_price_source`）均逐行记录。

### 2.3 因果性 `feature_causality_audit.csv`

每个因子与标签列均记录输入字段、回看窗口、最新输入时间与标签开始时间：

- F1/F3 需要 t-6，F2 最近六棒，F4 用 D+1..t running high，F6 需要 score[t-6]（有效需同日完整回看；不足为 warmup）；
- 所有特征只使用 ≤t 的已完成棒；标签严格只用 t+1..t+6；`feature_time_lt_label_time=true`；
- 所有滚动窗口固定同日 6 棒（30 分钟），缺少/重复/非法棒即 invalid，不缩分母、不填 0、warmup 不当作安全；
- 状态事件 `state_events.csv` 共 **31,059** 行：独立持仓路径 **257** 条、状态日 **42** 个、入场日 **18** 个、`candidate×date×event_date` 聚簇 **1,138** 个；有效独立入场日 18≥15，E1/E2/E3 块日期数分别为 11/4/3，均非空。

---

## 3. 六因子定义层与旧信号重叠审计

固定定义（未扫描任何窗口/尺度/权重）：

- F1 `breakout_hold_30m = close[t]/H_run[t-6]-1`
- F2 `hh_hl_state_30m = int(max(high[B])>max(high[A])) + int(min(low[B])>min(low[A]))`（最近六棒 A/B 各三棒）
- F3 `attack_efficiency_30m = net_move/path`，`path=0` 记 invalid（不填 0）
- F4 `no_new_high_bars`：最近一次严格抬高 running high 的已完成棒到 t 的完整棒数；`profit_no_progress = close>entry and no_new_high_bars>=6`
- F5 `attack_score = mean(clip(F1/0.02,-1,1), F2/2, F3, exp(-F4/6))`
- F6 `attack_score_delta_30m = attack_score[t]-attack_score[t-6]`

旧信号重叠审计（`old_signal_overlap.csv`，仅对照、绝不进入 AS1）：

| 因子 | 与旧信号最大绝对相关 | old_bull 内 IC | old_bear 内 IC | 高同义(≥0.85) | 旧信号分层新增方向 |
|---|---:|---:|---:|---|---|
| F1 | 0.599 | −0.0238 | +0.0615 | 否 | 否（两分层方向不一致） |
| F2 | 0.466 | −0.0020 | −0.0254 | 否 | 否 |
| F3 | 0.576 | +0.0076 | −0.0368 | 否 | 否 |
| F4 | 0.348 | +0.0177 | −0.0173 | 否 | 否 |
| F5 | 0.655 | −0.0081 | −0.0237 | 否 | 否 |
| F6 | 0.249 | +0.0327 | −0.0327 | 否 | 否 |

- 6 个因子与旧 EMA/MACD/RSI/ATR/VWAP 信号的最大绝对相关在 0.25–0.65，均未达到预定义高同义线 0.85；
- 但在 `old_bull` 与 `old_bear` 两个旧信号状态内，均没有形成与预设方向一致的稳定增量（两分层 IC 方向不一致/为负），因此 `old_signal_overlap_pass=false`；这不是旧信号换名，而是本轮未看到旧信号之外的增量方向。

---

## 4. 因子结果与提名（A 阶段）

主相关簇按 `candidate_code × entry_date × event_date` 与入场日聚簇；主标签 `forward_close_return_30m`。`entry_date_mean_ic` 为按入场日先算 Spearman IC 再取均值（用于聚簇 t / 胜率），`pooled IC` 为 event 行混合相关（受事件重叠/大 cohort 权重影响，仅披露）。

| 因子（预设方向） | pooled IC | 入场日均IC | 入场日中位IC | 方向胜率 | 聚簇 t (p) | BH q | E1/E2/E3 块均IC | 正块 | 晚期均IC | 去最大入场日均IC | 因子状态 |
|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|
| F1 突破保持 (+) | +0.0393 | −0.0577 | −0.0605 | 33.3% | −2.60 (0.019) | 0.0786 | −0.0788/−0.0160/−0.0358 | 0/3 | +0.0078 | −0.0679 | DISCOVERY_NEGATIVE |
| F2 HH/HL (+) | −0.0193 | −0.0224 | −0.0049 | 44.4% | −1.14 (0.270) | 0.3309 | −0.0474/+0.0214/+0.0106 | 2/3 | +0.0160 | −0.0298 | DISCOVERY_NEGATIVE |
| F3 上攻效率 (+) | −0.0228 | −0.0445 | −0.0272 | 33.3% | −2.44 (0.026) | 0.0786 | −0.0615/−0.0236/−0.0101 | 0/3 | −0.0001 | −0.0512 | DISCOVERY_NEGATIVE |
| F4 无新高棒数 (−) | −0.0086 | +0.0271 | +0.0165 | 38.9% | +1.08 (0.296) | 0.3309 | +0.0185/+0.0185/+0.0702 | 0/3 | +0.0586 | +0.0386 | DISCOVERY_NEGATIVE |
| F5 攻击分 (+) | −0.0121 | −0.0444 | −0.0202 | 38.9% | −2.14 (0.047) | 0.0944 | −0.0712/−0.0022/−0.0026 | 0/3 | +0.0170 | −0.0527 | DISCOVERY_NEGATIVE |
| F6 分数衰减 (+) | −0.0154 | −0.0190 | −0.0137 | 44.4% | −1.00 (0.331) | 0.3309 | −0.0336/−0.0055/+0.0167 | 1/3 | +0.0164 | −0.0277 | DISCOVERY_NEGATIVE |

- BH-FDR（6 因子，q=0.10）：F1/F3/F5 的 q 值通过（0.0786/0.0786/0.0944），但它们的入场日均 IC 方向为负/与预设相反，且 E1/E2/E3 块全部反向或去最大入场日后仍反向；F2/F4/F6 未过 FDR。
- F1 pooled IC 为正（+0.0393）但入场日聚簇均值 −0.0577、方向胜率33.3%、三块均反向，说明 pooled 信号由事件重叠/大 cohort 权重造成，不能当作独立入场日证据。
- F4 预设负向，pooled IC −0.0086 与预设同号，但入场日均 IC +0.0271、三块均正、聚簇 p=0.296、未过 FDR，不能提名。
- 所有因子在 pop/非 pop、大消费切片均有披露（`factor_summary.csv` 的 `pop_pooled_ic`、`nonpop_pooled_ic`、`consumer_pooled_ic`、`nonconsumer_pooled_ic`），且无因子在旧信号分层内显示一致新增方向。
- 提名结果：`factor_nominations.json` → **`factor_nominations=[]`**，`a_stage_status=DISCOVERY_NEGATIVE`。没有因子达到“方向一致 + FDR + 2/3块 + 晚期 + 去最大日 + 旧信号增量”的冻结提名条件。

---

## 5. AS1 相对 P1 的全部闸门

**B 阶段未运行（A 阶段无提名）**：

- `signals.csv`、`pairs.csv`、`exit_audit.csv`、`ablation_pairs.csv` 均为空表头；
- `performance_executed=false`、`performance=null`；
- 无 AS1 相对 P1 均值/中位/聚簇 t/最差逐笔/20bp/去最大贡献/晚期/MDD 结果；`b_stage_status=NOT_RUN_A_STAGE_NO_NOMINATION`。

> AS1 核心规则（D+1 10:00前无新退出、H_t≥entry×1.02、close>entry、no_new_high_bars≥6、attack_score_delta<0、hh_hl_state==0；下一棒 open；P1 优先；一字 `locked_sell_skip`）已实现并由单测覆盖，但未用于 42 笔真实持仓收益计算。

---

## 6. 全部新增退出与右尾误杀

**未生成（B 未运行）；无 `exit_audit.csv` 数据行，无右尾误杀/被放弃后续 P1 目标结果。**

---

## 7. 消融（D-NO-FRESHNESS / D-NO-STRUCTURE）

**未运行收益（B 未运行）；`ablation_pairs.csv` 空表头。** 两个诊断臂仅已在核心函数和单测中验证，不能事后挑优。

---

## 8. 时间块、成本与确定性

- A 阶段已披露 E1/E2/E3、早期/晚期、pop/非 pop、大消费切片和去最大入场日结果（见上表与 `factor_summary.csv`、`factor_daily_ic.csv`）。
- B 阶段未运行，因此无 AS1 的 10/20bp、MDD、右尾误杀结果。
- 配置哈希：`fe48270f73d9b2c2cf51f9bb6660da9f52f529c62a6f6fa368c6410a6e20887e`；核心模块：`c14c83714874fbb020ec79409ffc3e04aa9dafea4ffe804d789b58888b2f4a0e`；回放脚本：`060e032472281fb233cac7ce3d5c0e87e25cf6e9852c137c86783da013d1f741`；input_manifest：`7f6854878d2b8ce3306e6998dc198f2e35c9993f627187a1ffb63622a529dfb9`；确定性摘要：`bfdd398f6440b6e773c69764381d77aa50f7b964b06e9d39aafc5455b516dff8`。

---

## 9. 测试实跑结果

- 新增专项：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_attack_state_1 -v` → **11 项全部通过**（未来棒不进特征、标签 t+1 起、warmup/缺失/重复/非法不填 0 不缩分母、HH/HL/效率/无新高/固定分手算、path=0/参考价缺失/开放处理、旧指标仅重叠审计、D+1 10:00 前无 AS1且非时钟触发、armed同棒仅下一棒 open、P1优先/单次退出/SL5到期/pop一致、一字跳过且不重复吃后续P1、D-NO-FRESHNESS/D-NO-STRUCTURE、成本/10-20bp/MDD勾稽、A无提名/事件不足不运行B、配置与输入确定性）。
- 既有专项：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 tests.phase3.test_osc_cohort_residual_1 -v` → **23 项全部通过**（11+12）。
- 架构守卫：`python scripts/run_regression.py --fast` → **83 项，失败 0，守卫层全绿**。
- 复现：`python scripts/experiment/osc_attack_state_1_replay_20261218.py`。

### 产物清单（`t_io/validation/osc_attack_state_1_20261218/`）

`config.json`、`input_manifest.json`、`novelty_audit.csv`、`coverage_by_candidate.csv`、`feature_causality_audit.csv`、`state_events.csv`、`factor_daily_ic.csv`、`factor_summary.csv`、`old_signal_overlap.csv`、`factor_nominations.json`、`signals.csv`（空表头）、`pairs.csv`（空表头）、`exit_audit.csv`（空表头）、`ablation_pairs.csv`（空表头）、`summary.json`、`decision.md`、`experiments.jsonl`（1 条，状态 `DISCOVERY_NEGATIVE`）、`deterministic_digest.txt`、`invalid_samples.csv`（路径 invalid 明细）。

---

## 10. 生产零变更声明

- 未运行 B 阶段 AS1 收益重放，未生成任何真实持仓收益、t 值、MDD、成本敏感性、消融或晋级结论；A 阶段标签 IC 不等同真实卖出收益。
- 未调参：6 因子定义、窗口、固定分数尺度、FDR q、提名条件和 AS1 五条件均保持任务书冻结值；`parameter_search=false`。
- 未修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链、生产缓存、watchlist、`daily_summary`、`stock_tags` 或板块文件；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。
- `formal_challenger_authorized=false`；`production_change_authorized=false`；本轮不能证明攻击状态方向永远无效，只说明当前六个固定定义在 A 阶段未过冻结提名闸。
