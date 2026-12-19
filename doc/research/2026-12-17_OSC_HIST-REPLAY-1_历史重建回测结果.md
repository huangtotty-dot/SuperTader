# OSC HIST-REPLAY-1 · 历史重建回测结果

> 日期：2026-12-18（预注册版本：`osc-hist-replay-1`，2026-12-17）  
> 施工单：`doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测预注册.md`  
> 本文件：Kimi 验收 `RETURN_FOR_FIX` 后的修复与重跑版；旧官方运行 `hist1_20261218_003` 保留未覆盖。  
> 研究性质：历史归档重建估计，仅用于研究；不构成生产放行、实盘授权或策略晋级。  
> 样本角色：`archived_decision_replay`（主通道）；未混入 `reconstructed_pool`、synthetic 或 engineering_only 样本。

---

## 一、结论先行

**策略研究最终状态：`INCONCLUSIVE_EXTEND_HISTORY`**

| 项目 | 结果 |
|---|---:|
| 候选归档日期（2026-10-19～2026-12-17） | 44 |
| `archive_decision_missing` | 8 |
| 进入数据审计 | 36 |
| 最终 `eligible`（两臂均完整闭合） | **17**（其中零交易日 4、活跃日 13） |
| 每臂闭合往返 | **asc 38 / desc 37** |
| 主指标 `mean(Δ_final)`（17 配对日） | **−0.54068pp** |
| 主指标 `median(Δ_final)` | 0.00000 |
| 配对 t | −1.34364 |
| 升序/降序费后均值 | 升序 **−0.86938%** / 降序 **−0.32871%** |
| 升序最大 cohort MDD（含期初现金） | **12.0668%** |
| 降序最大 cohort MDD（含期初现金） | **11.4291%** |
| MDD 差（升序−降序） | **+0.6377pp（升序更高，风险方向偏负）** |

样本闸门：预注册 G1 要求最终历史经济裁决至少 **20 个两臂均完整闭合的入场日且每臂 ≥40 笔闭合往返**；当前 17 日、38/37 笔未达最终闸门，因此只能判 `INCONCLUSIVE_EXTEND_HISTORY`，不得写成 `REJECT_HISTORICAL` 或 `HISTORICAL_PASS_TO_PAPER`。

初步读数偏负：主口径 `mean(Δ_final)=-0.54068pp`、20bp 后仍为 −0.54505pp；修正 MDD（含期初现金）后升序最大回撤较降序高 0.6377pp；若仅按当前诊断值套用 G2，多项核心条件会触发（`mean<=0`、`asc_absolute_mean<=0`、`mean_20bp<=0`、最差单日差 −7.1428pp < −2.00pp、`asc_mdd > desc_mdd + 0.50pp`、去最大正贡献日后仍 ≤0）。但 **G1 未达样，本次不作最终否决**；按预注册应先扩展更早同一归档重建数据，达到 G1 后再一次性最终裁决。

---

## 二、运行身份与输入

- 修复版官方运行：`t_io/validation/osc_hist_replay1/hist1_20261218_005/`
- `run_id`：`hist1_20261218_005`
- `simulation_time`：`2026-12-17 23:59:59`（历史访问硬过滤 `event_time <= simulation_time`，`retrospective_history=true`）
- 预注册哈希（已同步写入 `config.json`）：`ed7736139ba87c34100406efb639de0b72063fc4da730ee9c61f461a9fa03c9a`
- 冻结参数：`top_n=4`、`starting_cash=400000`、`daily_budget=400000`、`single_budget=100000`、`cash_headroom=0.95`、`min_gap=0`、`temp=40`、买卖费 `0.0000954/0.0005954`
- 主价格源声明：
  - 入场排序/入场价主口径：`archived_decision`（decision gap × prescreen PIT prev_close；有 decision price 时校验一致）；
  - 退出/EOD：`tushare_mins_5min_raw`（原始 5 分钟 close；历史 EOD 用原始 15:00 close，不用事后复权日线估值）；
  - 跨源一致性预定义容差：相对 `0.10%` 或绝对 `0.01 元`；超差只做审计标记并进入统一分钟价敏感性，不根据结果事后换源。
- 代码哈希：
  - `core/osc_hist_replay1.py`：`261e7489ad8fecdd920b6e13f7ca609ca683c9fcc35afdb0c2e4ab08affa1653`
  - `scripts/experiment/osc_hist_replay1_20261217.py`：`626b23cc9a0f91943acd136f21be4ed55eac3004876a3309450dca187a96d7f6`
  - `scripts/experiment/osc_hist_replay1_gm_check_20261217.py`：`a82f500c67113db3cba8768757c5346346e231cbe17357c0b4ea8d2ed3dce59f`
  - `core/osc_gap_pit1_close.py`：`0b9b2707f694e0771093363e9f150ddd8604ee6be5d8a380ad5f7af02d81f58a`
  - `scripts/experiment/gap_range_ordering_w50.py`：`bbf36636c6d3ab126215abbf0a01ae4c01dc9c390b6f4e3e5f441bd98c90e046`
- 全部输入 SHS256 清单见 `run_manifest.json`；历史分钟/日线缓存标注 `retrieved_at` 与 `retrospective_history=true`，未伪造 `saved_at`。

---

## 三、样本流、排除与零交易日披露

```text
候选归档日期（2026-10-19～2026-12-17；prescreen∪decision） 44
  ├─ 无 archived decision：archive_decision_missing          8
  └─ 有 decision：进入 data audit                             36
       ├─ insufficient_data                                 19
       ├─ open_censored                                       0
       └─ eligible（两臂均闭合）                             17
            ├─ 活跃日（至少一臂有闭合交易）                  13
            ├─ 零交易日                                      4
            └─ 合计闭合往返                        asc 38 / desc 37
```

- `archive_decision_missing` 8 日：`2026-10-28、11-06、11-09、11-23、11-26、12-01、12-07、12-16`。
- `eligible` 17 日：`2026-10-19、10-23、10-29、10-30、11-02、11-03、11-10、11-11、11-12、11-13、11-16、11-17、11-19、11-20、11-25、11-30、12-04`。
  - 零交易日 4 日：`2026-10-23、11-16、11-17、11-20`（两臂均无闭合交易）。
- `insufficient_data` 19 日原因：
  - 入选 counterfactual 股票缺入场 5 分钟棒：10-20、10-21、10-26、10-27、11-04、11-05、11-18、11-27、12-08、12-10、12-11、12-14、12-15、12-17；
  - 缺 D+1／持有期 5 分钟棒：11-24、12-03、12-09；
  - 缺 15:00 原始 5 分钟 EOD 棒：12-02；
  - prescreen 生成时点晚于 10:00（`prescreen_not_premarket`）：10-22。
- 审计：`qualified_pool/{date}.csv` 从 decision `stocks` 全部 `reason=ok` 重建（全库 1,173 个 ok 行，不使用 picks/spares 反推）；36/36 archived decision 日期 `funnel_reconciled=True`。prescreen/decision 差异：25 日集合直接相等，11 日由历史 `osc_board_regime_filter` 留痕（allowed/blocked/unavailable）对账，未解释差异 0。
- 排除日志 `exclusions.csv` 共 12,472 行：decision 未过闸 10,724 行（gap_not_held 9,785、not_above_vwap 893、gap_capped 18、not_above_prev_close 15、bar_missing 13 等），board filter 1,748 行（board_regime_uni_down）。任一入选股票必要数据缺失时两臂同时阻断。

### 活跃日诊断（不改变预注册主口径）

| 口径 | 入场日 | 闭合 asc/desc | asc 均值 | desc 均值 | mean(Δ) | 配对 t |
|---|---:|---:|---:|---:|---:|---:|
| 预注册主口径（含零交易日） | 17 | 38 / 37 | −0.8694% | −0.3287% | −0.5407pp | −1.344 |
| 诊断：活跃日（至少一臂有交易） | **13** | 38 / 37 | **−1.1369%** | **−0.4298%** | **−0.7070pp** | **−1.354** |

时间块活跃日分布：S1 9 日、S2 2 日、S3 2 日（主口径 S1/S2/S3 分别为 10/5/2 日）。S2 主口径 5 日中 3 日为零交易日，不能解释为 5 个有交易稳健样本。按预注册不事后修改主指标或 G1 门槛，但与主口径并列披露。

---

## 四、主指标、成本、尾部与时间块

### 1. 主配对 cohort（预注册口径，17 日）

| 指标 | gap_ascending | gap_descending | 差（asc−desc） |
|---|---:|---:|---:|
| 配对入场日 | 17（活跃 13） | 17（活跃 13） | — |
| 闭合往返 | 38 | 37 | — |
| 费后平均收益/cohort | −0.86938% | −0.32871% | **−0.54068pp** |
| 中位差 Δ_final | — | — | 0.00000 |
| 配对 t | — | — | −1.34364 |
| cohort 正收益比例 | 47.06% | 47.06% | 0 |
| 单票平均费后收益 | −1.59475% | −0.58347% | — |
| 单票胜率 | 55.26% | 59.46% | — |
| pop 率 | 36.84% | 62.16% | — |
| 到期率 | 36.84% | 8.11% | — |
| 止损率 | 26.32% | 29.73% | — |
| **最大 cohort MDD（含期初 400000）** | **12.0668%** | **11.4291%** | **+0.6377pp（asc 更高）** |
| 最差单日权益差 `min(Δ_day)` | — | — | **−7.1428pp** |
| 去最大正贡献入场日后 mean(Δ) | — | — | **−0.6424pp** |

- 修正前 `_max_drawdown` 漏掉期初现金导致旧报告 asc 7.6869%/desc 8.2726% 且方向写反；本版已把 `starting_cash` prepend 到每个 cohort 权益路径，修正后 asc 12.0668%、desc 11.4291%，最大所在 cohort 为 2026-11-12，升序风险更高，触及 G2 的 `asc_mdd > desc_mdd + 0.50pp`（若样本达 G1 则触发）。

### 2. 成本情景与价格源敏感性

| 情景 | 配对日 | mean(Δ_final) |
|---|---:|---:|
| 基准 0bp | 17 | −0.54068pp |
| 另加 10bp/侧 | 17 | −0.54286pp |
| 另加 20bp/侧 | 17 | −0.54505pp |
| 统一 Tushare 10:00 close 入场（同区间同规则） | 15 | **−0.31597pp**（t −0.783；asc −0.8984% / desc −0.5824%；闭合 30/29） |

统一分钟价敏感性仍为负；该敏感性缺失 2 个配对日（缺完整分钟价覆盖），只作口径敏感性披露，不替换主结果。

### 3. 时间块

| 时间块 | 日期范围 | 配对日 | asc 均值 | desc 均值 | mean(Δ) | 配对 t | 闭合 asc/desc |
|---|---|---:|---:|---:|---:|---:|---:|
| S1 | 2026-10-19～11-13 | 10 | −0.7020% | +0.0823% | −0.7843pp | −1.163 | 27 / 26 |
| S2 | 2026-11-16～11-27 | 5 | −0.0094% | −0.0094% | 0.0000 | NA | 3 / 3 |
| S3 | 2026-11-30～12-17 | 2 | −3.8563% | −3.1822% | −0.6741pp | −0.961 | 8 / 8 |

### 4. 其他稳健性（`robustness.csv`）

- `temp=50`：15 日、30/29 笔、mean(Δ)=+0.3042pp（t=1.20），asc 绝对均值仍 −0.7022%；
- `temp=70`：14 日、26/25 笔、mean(Δ)=+0.3809pp（t=1.04），asc 绝对均值 −0.6767%；
- `min_gap=0.1%／0.2%`：17 日，入选 gap 均高于 0.2%，与主口径相同；
- 辅助参数方向不稳定且样本更小，未用于挑选主结果。

### 5. 机会成本（非重叠交易，单票净收益 pp 求和）

| 方向 | 非重叠交易数 | missed gain | avoided loss | signed net opportunity cost |
|---|---:|---:|---:|---:|
| asc 相对 desc-only | 23 | 65.41 | 55.70 | +9.71 |
| desc 相对 asc-only | 24 | 34.53 | 63.83 | −29.30 |

定义：`signed_net_opportunity_cost = missed_gain − avoided_loss`；仅描述机会成本，不作晋级判据。

---

## 五、Kimi 验收问题修复记录

### P0-1 MDD 漏掉期初现金（已修复）

- `core/osc_hist_replay1.py::_max_drawdown` 增加 `starting_cash`，以固定 400000 作为初始峰值后再遍历逐日权益；
- `compute_metrics` 每条 cohort 传入 `starting_cash`；`asc_max_cohort_mdd=12.0668%`、`desc_max_cohort_mdd=11.4291%`、差 `+0.6377pp`；
- 新增 `test_p0_1_mdd_includes_starting_cash_and_direction`：覆盖首日低于期初且继续下跌、以及两臂风险方向不反转；同时覆盖 MDD 条件进入 G2 判定的方向。

### P0-2 跨源入场价差异落盘与统一分钟价敏感性（已修复）

- 新增 `entry_price_source_audit.csv`：覆盖全部 1,173 个 archived decision 候选行和 153 个入选行标记（含 `selected_asc/selected_desc/selected_any`），字段包含 decision 价、decision price source、Tushare 10:00 close、bar 时间戳、Tushare minute file/saved_at、绝对差、相对差、是否在预定义容差内、`source_conflict`、数据源和状态；
- 容差预定义：相对 `0.10%` 或绝对 `0.01 元`；超差处理规则：**不静默删除、不事后换主源**，仅标 `source_conflict`，同时输出同区间同规则统一 Tushare 10:00 close 敏感性（`price_source_sensitivity.json`、`robustness.csv`）；G3 前需 Kimi 确认统一价格源。
- 审计计数（全 archived decision 候选 1,173 行）：
  - 可比较 940、不可用 233、容差内 544、source_conflict 396；最大相对差 2.1394%；
  - 入选行 153、selected source_conflict 37；最大入选相对差 0.8410%；
  - eligible 子集（17 日）：可比较 269、conflict 131；入选日期×股票 62 行、conflict 11、最大入选相对差 0.8410%。
- 三个回归样例已入 CSV 和测试：
  - 2026-10-30 / 688411：decision 136.75 vs Tushare 135.60（−0.8410%，conflict）；
  - 2026-11-10 / 300534：decision 11.35 vs Tushare 11.27（−0.7048%，conflict）；
  - 2026-11-30 / 688627：decision 239.85 vs Tushare 241.09（+0.5170%，conflict）。
- 主口径明确：入场排序/入场价仍用 archived decision（原预注册定义），退出/EOD 用 Tushare 5min raw；统一分钟价敏感性 15 配对日仍为 mean(Δ)=−0.3160pp，没有出现方向反转；不根据结果选择价格源。
- 新增测试：`test_p0_2_price_source_audit_three_regression_samples`、`test_p0_2_uniform_minute_price_helpers_and_tolerance`。

### P0-3 GM 抽样未解释计数与状态汇总（已修复）

- `osc_hist_replay1_gm_check_20261217.py` 的 `_summarize_arm_rows()` 将任何 `explained=false` 或不可归因分类都计入 `unexplained_count`，并单列 `explained_false_count / unexplained_rows`；
- `_overall_status()`：任一抽样 GM 运行非 complete 或存在 `explained=false/unexplained` → `partial_or_blocked`（不再把 `unexplained=0` 当作通过）；
- 修复后重跑 `gm_crosscheck_summary.json`（官方 run 004）：
  - `status=partial_or_blocked`；
  - 3 日×2 臂共 **6 个 GM 运行**，`gm_status_counts = {not_run/insufficient_data: 6}`，`gm_runs_complete=0`、`gm_runs_noncomplete=6`；
  - `unexplained_count=1`、`explained_false_count=1`；具体为 2026-11-12 `gap_ascending` 的 `002281`：selection 行 `input_data_mismatch|selection_mismatch` 且 `explained=false`（GM 原生 1800s close 108.5057 与 archived decision 108.97 的跨源输入差），同时该股票被计入 `unexplained_rows`；
  - 其余差异仍归因 `eod_difference`（GM 历史日 daily EOD 未验证）、`native_fill_difference`、`fee_difference`；三项抽样无 `unexplained` 字面分类但 `partial_or_blocked` 不被写成全量 crosscheck pass；
- G3 已加硬阻断：`decide_verdict` 接受 `gm_crosscheck` 时，非 `compared` 或 `explained_false_count>0/unexplained_count>0` 直接进入 G3 fail；
- 新增 `test_p0_3_gm_explained_false_is_unexplained_and_partial`。

### P1-1 公司行动/复权因子显式闸门（已修复并披露覆盖）

- `replay_trade_historical()` 对每个持有交易日检查 `daily_kline(事后复权 close) / 原始 15:00 5min close` 的复权因子链；相邻日因子跳变 >0.5% 立即记 `corporate_action_status=inconsistent`，整笔/当日按 `not_run/insufficient_data` 阻断（`corporate_action_or_adjustment_factor_jump`）；
- 产出 `corporate_action_audit.csv` 与 `summary.corporate_action`：
  - 检查 filled trade 135 笔的完整状态分布：`verified=133`、`partial_unavailable=1`、`unavailable=0`、`inconsistent=0`、`not_checked=1`，各状态计数之和 = 135（`status_counts_balanced=true`）；
  - 其中 `not_checked=1` 为非闭合、未进入主收益样本的 2026-12-02 `gap_ascending` 600558（`round_trip_status=not_run/insufficient_data`，检查 0/0 日）；
  - 闭合交易 126 笔：`closed_verified=125`、`closed_partial_or_unavailable=1`、`closed_unavailable=0`、`closed_inconsistent=0`、`closed_not_checked=0`；
  - partial_unavailable 为 2026-11-10 `gap_descending` `300816`：exit day 2026-11-11 的 15:00 原始 bar 缺失（持有期其他日可验证，未检测到因子跳变；该 1 日不可验证已披露）；持有日 observation 覆盖 315 天、不可验证 1 天；
  - 不把“未使用复权日线估值”写成“公司行动全部通过”；无异常跳变，但覆盖限制明确披露。
- 新增 `test_p1_1_corporate_action_factor_jump_blocks_trade`：构造持有期中间复权因子 1.0→0.8 跳变必须阻断且不产生收益；对照恒定因子可正常 pop 闭合。
- 仍有限制：该链依赖本地 `daily_kline` 与原始 15:00 分钟数据，缺少独立公司行动日历；部分退出日 15:00 缺 bar 的样本仅标 partial_unavailable，不删除样本也不声称全覆盖。

### 其他披露修复

- `config.json` 已直接写入 `preregistration_sha256`（与当前预注册文件 SHA256 一致：`ed7736...a03c9a`）；
- 报告同时披露 4 个零交易日（10-23、11-16、11-17、11-20）、活跃日 13 日及活跃日诊断指标（−0.7070pp、t −1.354），不把 S2 的 5 日零差误读为 5 个有交易样本；预注册主口径保持 17 日不变。

---

### Kimi 第二轮复验返修（P0/P1/P2）

1. **G3 verdict 完整接线**：
   - 主脚本 `decide_verdict()` 现在显式传入 `gm_crosscheck`（主运行阶段为 `not_run` 占位）、`corporate_action` 汇总与 `price_source_review`；
   - `decide_verdict` 在 G3 中硬阻断：GM 缺失/非 `compared`/`gm_runs_noncomplete>0`/`explained_false_count>0`/`unexplained_count>0`、任何闭合交易公司行动不是 `verified`、价格源 `source_confirmed=false` 均不得输出 `HISTORICAL_PASS_TO_PAPER`；
   - `osc_hist_replay1_gm_check_20261217.py` 在 Step5 更新真实 `gm_crosscheck_summary` 后，读取 `metrics.json`、公司行动和价格源状态重算 `verdict` 并同步写回 `summary.json` 的 `status/verdict`；
   - 新增 `G3VerdictWiringTests.test_full_g1_g2_t_blocks_pass_all_quality_gates`：人为满足 G1+G2+t+时间块后，分别验证 GM 占位、GM 非 complete、`explained=false`、公司行动 partial／closed not_checked／inconsistent、价格源未确认全部不能通过 G3；非闭合 `not_checked` 只披露不阻断闭合样本 G3。
2. **统一分钟价敏感性逐笔/逐日明细**：新增并写入 `price_source_sensitivity_daily_data_audit.csv`、`price_source_sensitivity_trades.csv`、`price_source_sensitivity_cohort_daily_equity.csv`、`price_source_sensitivity_paired_cohort_returns.csv`、`price_source_sensitivity_metrics.json`；保留被阻断日期及具体缺数原因。独立从逐笔 `net_pnl` 复算：15 个配对日、asc/desc 30/29 笔、`mean(Δ)=-0.315970pp`、t=-0.783215、asc=-0.898405%、desc=-0.582435%，与 `price_source_sensitivity_metrics.json` 一致。主口径 17 个 eligible 日中 2026-11-10、2026-11-30 因池内有候选缺 Tushare 10:00 close 在敏感性中标记 insufficient_data（原因已落盘）。
3. **公司行动汇总补齐**：`corporate_action` 现含 `not_checked_trades=1`、`not_checked_nonclosed_trades=1`、`closed_total=126`、`closed_verified=125`、`closed_partial_or_unavailable=1`、`closed_unavailable=0`、`closed_inconsistent=0`、`closed_not_checked=0`、`status_counts_sum=135`、`status_counts_balanced=true`；`corporate_action_audit.csv` 增加 `closed` 字段；报告不再出现 135 与 134 的未解释差额。
4. **GM 组合分类语义**：`_summarize_arm_rows()` 的 `unattributable` 集合已实际参与判定；`input_data_mismatch|selection_mismatch` 即使上游误写 `explained=true` 也进入未归因计数；新增 `test_p2_mixed_explained_true_selection_mismatch_still_unattributed`。

## 六、偏差清单与检查

| 偏差 | 检查与结论 |
|---|---|
| 前视偏差 | `HistoricalDataAccess` 对所有分钟/日线访问按 `event_time <= simulation_time` 硬过滤；10:00 前访问不含 10:00 棒；E1 仅 D+1，D+2 高开不触发测试通过。 |
| 幸存者偏差 | 历史 `prescreen universe=full_market` + archived decision 建池；未用当前 watchlist；prescreen/decision 集合由 board filter 历史留痕对账；不删后来消失股票。 |
| 选择偏差 | 合格池从 decision 全部 `reason=ok` 行重建（1,173 行），不是 picks/spares 子集；两臂同池同资金同费用仅排序不同。 |
| 日期选择偏差 | 全部 44 个候选归档日一次审计；缺 decision 8 日保留 `archive_decision_missing`，未择优删日。 |
| 参数选择偏差 | 主参数运行前冻结；temp50/70、min_gap、10/20bp 与统一分钟价敏感性全部披露，未替换主口径。 |
| 成交可行性 | 一字棒保守不假定成交；缺棒/非法 OHLCV 阻断；整手、headroom、费用逐笔可勾稽；10/20bp 冲击已报告。 |
| 复权与公司行动 | 历史 EOD 用原始 15:00 5min close；复权因子链跳变阻断，覆盖/不可验证数披露（见 P1-1）；不把未用复权日线估值声称为全部通过。 |
| 跨源价格 | 全候选/入选跨源价差已落盘（P0-2），预定义容差与超差规则、统一分钟价敏感性均披露；主口径不按结果换源。 |
| 删失与缺数 | 历史缺失 `insufficient_data`、自然未来 `open_censored` 区分；本次 17 个合格日已闭合，19 个数据不足日保留原因。 |
| 连续账户误述 | 未构造连续资金模型，不报告 CAGR／年化 Sharpe／伪账户 MDD；只报告 cohort 配对指标。 |

---

## 七、最终状态、产物与验证

**最终状态：`INCONCLUSIVE_EXTEND_HISTORY`**

- G1 未达：17 个配对日、asc 38/desc 37 笔闭合往返，低于 20 日且每臂 40 笔；
- 初步方向偏负：主口径 −0.5407pp，20bp 后 −0.5451pp，最差单日差 −7.1428pp，修正 MDD 升序 12.0668% 高于降序 11.4291%（+0.6377pp），活跃日口径 −0.7070pp；
- 稳健性：temp50/70 方向为正但样本更小（15/14 日）且 asc 绝对均值仍负；统一 Tushare 10:00 close 敏感性明细已落盘并可独立复算，仍为负（−0.315970pp）；主结论不依赖单一参数；
- GM 抽样仍为 `partial_or_blocked`（6/6 运行 `gm_status=not_run/insufficient_data`、`unexplained_count=1`、`explained_false_count=1`），Step5 后重算 verdict 仍为 `INCONCLUSIVE_EXTEND_HISTORY`，不构成 G3 通过；价格源 `source_confirmed=false` 仍待 Kimi 确认统一口径；
- 修复后不改变预注册主口径或 G1/G2/G3 阈值；下一步按预注册扩展更早日期，达到 G1 后再作最终裁决；若负向维持，则停止 gap 升序假设并转向其他策略。

官方运行目录（`t_io/validation/osc_hist_replay1/hist1_20261218_005/`）包含：

```text
config.json
run_manifest.json
calendar_inventory.csv
daily_data_audit.csv
qualified_pool/{date}.csv
exclusions.csv
entry_price_source_audit.csv
price_source_sensitivity.json
price_source_sensitivity_daily_data_audit.csv
price_source_sensitivity_trades.csv
price_source_sensitivity_cohort_daily_equity.csv
price_source_sensitivity_paired_cohort_returns.csv
price_source_sensitivity_metrics.json
corporate_action_audit.csv
trades.csv
cohort_daily_equity.csv
paired_cohort_returns.csv
metrics.json
time_slice_metrics.csv
robustness.csv
gm_crosscheck_summary.json
summary.json
```

复现命令：

```bash
python scripts/experiment/osc_hist_replay1_20261217.py \
  --simulation-time "2026-12-17 23:59:59" --run-id hist1_20261218_005
python scripts/experiment/osc_hist_replay1_gm_check_20261217.py \
  --run-dir t_io/validation/osc_hist_replay1/hist1_20261218_005
```

验证结果：
- `python -m unittest tests.phase3.test_osc_hist_replay1 -v`：**15 项全部通过**（原 8 项 + 5 项验收修复回归 + 2 项 G3 接线/P2 语义测试）；
- `python -m unittest tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_gap_pit1_close tests.phase3.test_osc_gap_pit1_gm_adapter`：**61 项全部通过**；
- `python scripts/run_regression.py --fast`：**83 项守卫层全绿，基线外新增失败 0**；
- 指定生产文件（`gm_main.py`、`decision.py`、`hooks.py`、`executor.py`、`runtime.py`、`gateway.py`）无本任务新增修改；未 Git commit/push。

> 本结果仅为历史模拟估计，不构成生产放行、实盘授权或策略晋级；生产继续保留现行 gap 降序与既定卖点，未修改生产参数、账本或通知链。
