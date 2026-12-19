# OSC_ORF-1：阶段 A 因子标签与同期对照验证任务书（交 DeepSeek）

> 冻结日期：2026-12-18  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 版本：`osc-orf-1-phase-a-v1`  
> 定位：**只验证冻结 ORF 事件与未来 30 分钟路径的关系，并用当时可得的同期非 ORF 候选做对照；不运行退出回测，不调整或上线卖点。**

---

## 一、任务授权与唯一研究问题

阶段 0 已由 Kimi 独立验收，裁决为 `ACCEPT_READY_FOR_KIMI_PHASE_A_REVIEW`。本任务书现在**只授权阶段 A**。

唯一研究问题：

> 在严格 PIT 全候选中，已经发生 `ORF_RECLAIM_FAILURE` 的候选，其事件后六根完成棒的收益是否为负；扣除同一入场日、同一时刻、相同因果分层下尚未触发 ORF 的候选收益后，负向关系是否仍然存在？

预设方向固定为负：

```text
H0：ORF 事件后 30 分钟收益均值 >= 0
H1：ORF 事件后 30 分钟收益均值 < 0

同期对照差 = ORF 事件收益 − 同期非 ORF 对照均值
预设同期对照差 < 0
```

本任务不研究新因子，不扫描窗口或参数，不判断 ORF 相对 P1 是否能改善真实卖出收益。后者属于未来阶段 B，必须另发任务书。

---

## 二、必须先读的冻结文件

1. `doc/research/2026-12-18_OSC_ORF-1_数据预审与覆盖审计任务书_DeepSeek.md`；
2. `doc/research/2026-12-18_OSC_ORF-1_数据预审与事件覆盖审计结果.md`；
3. `doc/research/2026-12-18_OSC_ORF-1_数据预审与事件覆盖审计结果_Kimi验收结论.md`；
4. `t_io/validation/osc_orf_1_data_audit_20261218/summary.json`；
5. `t_io/validation/osc_orf_1_data_audit_20261218/config.json`；
6. `t_io/validation/osc_orf_1_data_audit_20261218/orf_events.csv`；
7. `t_io/validation/osc_orf_1_data_audit_20261218/opening_range_coverage.csv`；
8. `t_io/validation/osc_orf_1_data_audit_20261218/invalid_samples.csv`；
9. `t_io/validation/osc_orf_1_data_audit_kimi/acceptance_summary.json`。

阶段 0 的 Kimi 独立复算脚本只能作为验收证据阅读，不得复制成被验实现来代替本轮独立实现。

---

## 三、冻结输入与不得漂移的定义

### 3.1 输入现场

只使用以下正式现场，不得改用 Kimi replay 或重新生成一套事件替代：

```text
t_io/validation/osc_orf_1_data_audit_20261218/
```

阶段 0 确定性摘要必须仍为：

```text
3d785c191f6916abb85bea6a98bf02ad3c657605f5c4ea2fec266e80bf9d22f8
```

分钟数据只使用：

```text
t_io/validation/osc_entry_quality_repair_20261218/minutes/{code}.{EX}_5min.json
```

冻结哈希保持不变：

```text
minute_overlay_manifest_sha256
= 0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c

hist_run
= t_io/validation/osc_hist_replay1/hist1_20261218_005

qualified_pool_manifest_sha256
= 44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828

simulation_time
= 2026-12-17 23:59:59
```

不得读取 `outcome_panel.csv`、真实持仓 trades／equity、P1／V3 pairs 或任何既有退出收益来生成本轮标签。未来标签只能从统一 overlay 的事件后 OHLC 重新计算。

### 3.2 主样本

- 严格 PIT **23 日／513 候选**；
- 阶段 0 首次 ORF **174 条**，必须逐键全部保留并说明标签是否完整；
- 其中 `complete_event=174` 是事件样本，`complete_no_event=277`、`open_censored=61` 和 `insufficient_after_gap=1` 只按本任务对照规则使用，不得改写成 ORF 事件；
- 开放删失候选只要在当前对照时点和标签窗口内数据完整，就可进入当时风险集；不得因为它后来尚未形成 D+5 全路径而提前排除；
- 缺棒候选在缺棒前已经合法形成的 ORF 事件仍可评价；当前对照时点或标签窗口遇到数据断链时才排除该对照，不向前或向后借棒。

### 3.3 冻结事件定义

`OR_HIGH／OR_LOW／entry_ref／break_time／event_time／mfe_to_event／low_mfe_to_event` 全部直接继承阶段 0 正式事件，不得重算后择优替换。

本轮若发现事件定义或数据哈希不一致，输出 `BLOCKED_DATA`，不得修改 `core/osc_orf_1.py`、阶段 0 CSV 或阈值后继续。

---

## 四、时间隔离与执行顺序

### 4.1 固定时间块

| 分区 | 日期块 | 用途 | 阶段 0 全候选事件 / 入场日 |
|---|---|---|---:|
| TRAIN = E1 | 2026-10-19～2026-11-13 | 唯一发现与提名 | 63 / 8 |
| VALIDATION-E2 | 2026-11-16～2026-11-27 | 独立时间块确认 | 14 / 3 |
| VALIDATION-E3 | 2026-11-30～2026-12-17 | 晚期时间块确认 | 97 / 5 |

VALIDATION = E2＋E3。这里的“独立”只指 ORF 本轮时间隔离；这些日期曾被其他研究观察，**不得称为全局未见样本外**。

### 4.2 两段执行

必须先运行：

```bash
python scripts/experiment/osc_orf_1_phase_a_20261218.py --stage train
```

TRAIN 阶段只允许计算 E1 的标签、对照和统计，不得生成 E2／E3 收益统计。无论 TRAIN 是否通过，都要保存 `train_decision.json`；只有提名时生成可用于验证的 `train_freeze.json`。

TRAIN 提名后，才可运行：

```bash
python scripts/experiment/osc_orf_1_phase_a_20261218.py --stage validation --train-freeze <path>
```

VALIDATION 必须校验任务配置、事件输入、代码及 TRAIN 冻结哈希。E2 与 E3 同时计算、分别披露，不得先看结果后选择只报告其中一块。

TRAIN 无提名时：

- `validation_status=NOT_RUN_TRAIN_NO_NOMINATION`；
- 不计算 VALIDATION 标签统计；
- 不运行阶段 B；
- 不得换对照、标签或显著性口径重试。

---

## 五、唯一主标签与辅助诊断标签

### 5.1 棒序列

沿用阶段 0 的同日 5 分钟棒结束时间序列：

```text
09:35～11:30，每 5 分钟；
13:05～14:50，每 5 分钟。
```

午休后的第一根棒 `13:05` 是 `11:30` 的下一根交易棒。即使 overlay 存在 `09:30／14:55／15:00`，本轮也不得把它们加入标签序列。

### 5.2 主标签

对事件完成棒 `t`：

```text
forward_close_return_30m
= close[t+6] / close[t] - 1
```

其中 `t+1…t+6` 必须是**同一 event_date** 上紧接着的六根完成棒，全部存在、唯一且 OHLC 合法。

- 标签从 `t+1` 开始，当前事件棒 `t` 不得计入未来；
- 不跨交易日，不用次日棒补足；
- 因序列固定在 14:50 结束，最晚具有完整六棒标签的事件棒是 **14:20**；14:25、14:30、14:35 的事件标记 `label_insufficient_same_day`，不得填 0 或静默删除；
- 任一必要棒缺失、重复或非法，标记 `label_invalid_bar`，不得缩窗口；
- 所有事件，包括开放删失路径上的事件，都按同一规则判断；
- 标签时间不得晚于 `simulation_time`。

### 5.3 辅助标签，只作机制与右尾诊断

```text
forward_high_return_30m
= max(high[t+1:t+6]) / close[t] - 1

forward_low_return_30m
= min(low[t+1:t+6]) / close[t] - 1

forward_close_reclaim_or_low_30m
= max(close[t+1:t+6]) >= OR_LOW
```

主标签永远只有 `forward_close_return_30m`。不得因为主标签不显著而改用辅助标签晋级，也不得把辅助标签解释成卖出净收益。

---

## 六、同期非 ORF 对照组

### 6.1 因果切片定义

对任一候选在时点 `t` 计算：

```text
MFE_to_t = max(high[D+1 09:35 ... t]) / entry_ref - 1
low_mfe_to_t = MFE_to_t < 0.02

pre1000_pop
= max(high[D+1 09:35 ... 10:00]) / entry_ref - 1 >= 0.02
```

- 两个字段只能使用 `t` 及以前完成棒；
- `pre1000_pop` 在 D+1 10:00 已固定，用于保护原早盘 pop 机制的全候选切片；
- 它是候选研究口径，不声称代表真实持仓的 archived pop 成交；
- D+1 10:00 前的棒参与 MFE 和 pop，但不产生 ORF，与阶段 0 一致。

### 6.2 每个 ORF 事件的对照风险集

对事件 `e=(entry_date,code,event_time=t)`，对照候选必须同时满足：

1. 与事件具有相同 `entry_date`；
2. 在相同 `event_date／event_clock=t` 有合法完成棒；
3. 截至 `t` 尚未发生首次 ORF；`event_time < t` 的候选必须排除，`event_time == t` 的其他 ORF 候选也排除；
4. `event_time > t` 或以后一直无 ORF 的候选**允许作为当时对照**，因为 later event 在 `t` 尚不可知；
5. 与事件具有相同 `pre1000_pop`；
6. 与事件具有相同 `low_mfe_to_t`；事件的该值必须与阶段 0 `low_mfe_to_event` 一致；
7. 当前及 `t+1…t+6` 标签棒完整、唯一、合法；
8. 数据断链只能按时间排除：断链发生在 `t` 或标签窗口内则不可用，断链晚于标签窗口不影响本次对照。

不得按后续收益、后续 ORF 方向、全持有期 MFE、股票名称、板块强弱或未来 pop 选择对照。

### 6.3 对照聚合与配对差

若风险集为 `C(e)`，先计算每个对照的同一主标签，再等权平均：

```text
control_forward_close_return_30m[e]
= mean(forward_close_return_30m[c]), c in C(e)

orf_minus_control_30m[e]
= forward_close_return_30m[e] - control_forward_close_return_30m[e]
```

- 每个对照在同一事件内权重相同；
- 每个事件只产生一个对照均值和一个差值，不把 `事件×对照` 笛卡尔积当成独立样本；
- `control_n >= 1` 才能形成 matched event；无对照记 `no_exact_causal_control`，不得降低匹配条件救样；
- 同一对照可服务同一时刻的多个事件，必须保存复用次数和最大复用集中度，统计时继续按 entry_date 聚簇；
- 不额外按 board、代码相似度或最近邻挑对照，避免引入第二个匹配方案。

辅助标签也对同一风险集计算对照均值和差值，但只作诊断。

---

## 七、覆盖与数据闸门

### 7.1 标签覆盖

所有 174 个事件必须在 `orf_event_labels.csv` 中有且仅有一行，状态属于：

```text
label_complete
label_insufficient_same_day
label_invalid_bar
label_after_simulation_time
```

`label_complete` 样本必须继续满足阶段 0 的最低覆盖要求：

| 项目 | 最低要求 |
|---|---:|
| 全部标签完整事件 | ≥40 条且 ≥12 个 entry_date |
| E1 | ≥12 条且 ≥5 个 entry_date |
| E2＋E3 | ≥12 条且 ≥5 个 entry_date |
| E2 | ≥3 个 entry_date |
| E3 | ≥3 个 entry_date |
| 低 MFE 标签完整事件 | ≥20 条且 ≥8 个 entry_date |

不足则 `INSUFFICIENT_LABEL_COVERAGE`，不得用标签不完整为理由改事件窗口。

### 7.2 对照覆盖

分别对 E1、E2、E3 检查：

```text
matched_coverage
= 有合法对照的标签完整事件数 / 标签完整事件数
```

- 每块 `matched_coverage >= 80%`；
- matched 事件覆盖日数仍须满足：E1≥5、E2≥3、E3≥3；
- 每块至少 5 个 matched 事件，E1 至少 12 个；
- 保存无对照事件的全部原因，不得只在报告中写总数。

不足则 `INSUFFICIENT_MATCHED_CONTROL`。原始事件标签结果仍可披露，但不得提名。

### 7.3 数据与实现

必须满足：

- 513 候选和 174 事件键与阶段 0 完全一致；
- 输入、配置和代码 SHA256 固定；
- 事件字段无未来改写，标签严格从 `t+1` 开始；
- 无跨日补标签、无缺失填 0、无来源混合；
- TRAIN 不计算 VALIDATION 标签统计；
- 两个全新进程产物及 deterministic digest 完全一致。

否则 `BLOCKED_DATA` 或 `FAIL_IMPLEMENTATION`。

---

## 八、统计口径：入场日聚簇优先

### 8.1 两个固定估计量

对主标签 `r_i` 和对照差 `d_i=orf_minus_control_30m[i]` 分别报告：

1. `pooled_mean`：所有事件等权均值，只作披露；
2. `entry_date_cluster_mean`：先计算每个 entry_date 内事件等权均值，再对 entry_date 等权平均，**这是主方向与显著性口径**。

同时报告事件数、entry_date 数、日等权中位数、日负向比例、标准差和极值。主方向要求 pooled 与 entry-date cluster 同号；若二者相反，不得提名。

### 8.2 聚簇 t 与单侧 p

设某块有 `D` 个 entry_date，每日均值为 `m_d`，块均值为 `m_bar`：

```text
t = m_bar / (sample_std(m_d, ddof=1) / sqrt(D))
df = D - 1
p_negative = StudentT_CDF(t, df)
```

这是针对 `H1: mean<0` 的单侧检验。`D<2` 或样本标准差为 0 时写 `SIGNIFICANCE_NOT_ESTIMABLE`，不能把零方差当成显著证据。

- TRAIN 唯一主检验族只有一个主因子、一个主标签：`m=1`；
- BH-FDR 固定 `q=0.10`，因此 TRAIN 原始主标签必须 `p_negative<=0.10`；
- 同期对照差是必须同向的机制稳健性检查，不另选更漂亮的 p 值替代主检验；
- VALIDATION 合计只进行一次同方向确认检验，同时必须满足 E2、E3 各自方向闸，不能用合并 p 值救反向子块；
- 所有辅助标签、子组和对照统计不作为可替换的主显著性结果。

### 8.3 去最有利入场日

对负向假设，“最有利日”定义为该估计量日均值**最负**的 entry_date。删除这一日后，对剩余日期重新等权计算：

```text
leave_most_favorable_entry_date_mean
```

TRAIN 的原始主标签与对照差在删除各自最有利日后都必须仍 `<0`。VALIDATION 合计也执行同一检查。不得改成“删除最正日”或事后选择另一日期。

---

## 九、TRAIN 提名闸门

只有数据、标签和对照覆盖全部通过，才评价以下条件。必须**全部满足**：

1. E1 原始主标签 `pooled_mean<0` 且 `entry_date_cluster_mean<0`；
2. E1 原始主标签单侧聚簇 `p_negative<=0.10`，通过 `m=1，q=0.10`；
3. E1 对照差 `pooled_mean<0` 且 `entry_date_cluster_mean<0`；
4. E1 原始主标签与对照差去各自最有利 entry_date 后，聚簇均值均仍 `<0`；
5. E1 低 MFE 子集的原始主标签聚簇均值 `<0`，对照差聚簇均值 `<0`；
6. 保存全部逐日结果、无对照事件和标签不完整原因，无选择性删样；
7. 双运行确定性和输入／配置／代码哈希通过。

全部通过才写：

```text
train_status=TRAIN_NOMINATED
```

否则按原因写：

```text
TRAIN_DISCOVERY_NEGATIVE
INSUFFICIENT_LABEL_COVERAGE
INSUFFICIENT_MATCHED_CONTROL
BLOCKED_DATA
FAIL_IMPLEMENTATION
```

不得根据结果新增第二因子、改 30 分钟窗口、改匹配分层、改显著性水平或改用辅助标签。

---

## 十、VALIDATION 确认闸门

只有 TRAIN_NOMINATED 且 freeze 校验通过，才运行一次 VALIDATION。必须**全部满足**：

1. E2 原始主标签 pooled 与聚簇均值均 `<0`；
2. E3 原始主标签 pooled 与聚簇均值均 `<0`；
3. E2 对照差 pooled 与聚簇均值均 `<0`；
4. E3 对照差 pooled 与聚簇均值均 `<0`；
5. E2＋E3 合计原始主标签聚簇均值 `<0` 且单侧 `p_negative<=0.10`；
6. E2＋E3 合计对照差聚簇均值 `<0`；
7. E2＋E3 合计原始主标签与对照差去各自最有利 entry_date 后均仍 `<0`；
8. 低 MFE 目标池在 E2、E3 各自的原始主标签聚簇均值与对照差聚簇均值均 `<0`；
9. 不用 pooled 大 cohort、E3 大样本或合并显著性掩盖 E2 反向；
10. 配置、输入、TRAIN freeze 和双运行确定性全部通过。

全部通过才写：

```text
validation_status=VALIDATION_MECHANISM_CONFIRMED
a_stage_status=PHASE_A_NOMINATED_FOR_PHASE_B_REVIEW
```

任一方向或稳健性条件失败写：

```text
VALIDATION_NOT_CONFIRMED
```

**E2 特别限制：**阶段 0 的 E2 低 MFE 只有 7 事件／1 个 entry_date。即使符号通过，也只能称为方向一致，不能宣称低 MFE 在 E2 已形成强独立统计证据。报告必须分别列出 E2、E3 和合计结果，禁止只放合并表。

---

## 十一、固定披露子组与不得救场规则

以下子组全部披露原始标签和对照差的事件数、日期数、pooled 均值、聚簇均值及缺失数：

- `low_mfe_to_event=true／false`；
- `pre1000_pop=true／false`；
- E1／E2／E3；
- D+1 与 D+2～D+5；
- 大消费／非大消费；
- `zero_range=true／false`；
- 去最有利 entry_date；
- 对照复用次数及最大复用集中度。

低 MFE 是目标池，按第九、十节承担方向闸。其余子组是诊断，不得从其中挑一个正向子组替换全候选主假设，也不得事后新增“最佳板块／最佳时段／最佳 D+n”规则。

---

## 十二、最终状态与阶段 B 硬停止

最终只允许：

```text
PHASE_A_NOMINATED_FOR_PHASE_B_REVIEW
TRAIN_DISCOVERY_NEGATIVE
VALIDATION_NOT_CONFIRMED
INSUFFICIENT_LABEL_COVERAGE
INSUFFICIENT_MATCHED_CONTROL
BLOCKED_DATA
FAIL_IMPLEMENTATION
```

即使 `PHASE_A_NOMINATED_FOR_PHASE_B_REVIEW`，也只表示“事件后短期路径及同期对照支持继续审查”，不表示：

- ORF 相对 P1 能改善费后退出收益；
- 已证明真实持仓可成交；
- 可以运行阶段 B；
- 可以修改模拟盘或生产卖点；
- 可以前向、paper 或实盘放行。

本任务禁止生成真实持仓 ORF／P1 交易配对、退出收益、MDD、费用情景或成本后绩效。`summary.json` 必须写：

```text
labels_computed=true
forward_label_statistics_computed=true
performance_executed=false
performance=null
phase_b_authorized=false
phase_b_executed=false
production_modified=false
```

阶段 A 未提名或验证未确认时，立即停止，不运行退出收益。

---

## 十三、允许新增文件与机器产物

### 13.1 只允许新增

```text
core/osc_orf_1_phase_a.py
scripts/experiment/osc_orf_1_phase_a_20261218.py
tests/phase3/test_osc_orf_1_phase_a.py
```

不得修改 `core/osc_orf_1.py`、阶段 0 正式现场、Kimi 验收现场、生产 executor、hooks、decision、排序、退出、账本、通知、委托链或生产缓存。

机器产物只写：

```text
t_io/validation/osc_orf_1_phase_a_20261218/
```

最终报告：

```text
doc/research/2026-12-18_OSC_ORF-1_阶段A因子标签与对照验证结果.md
```

### 13.2 必需产物

- `config.json`：完整冻结标签、对照、统计与闸门；
- `input_manifest.json`：所有输入路径、字节数、SHA256、来源及用途；
- `orf_event_labels.csv`：174 事件逐键标签、完整状态和辅助标签；
- `control_members.csv`：每个 matched event 的对照键、当时切片、标签及数据状态；
- `matched_event_controls.csv`：每事件 control_n、对照均值、对照差、无对照原因及复用统计；
- `label_coverage.csv`：按时间块和无效原因的覆盖；
- `daily_statistics.csv`：逐 entry_date 的原始标签、对照差、低 MFE 等统计；
- `block_statistics.csv`：E1、E2、E3、VALIDATION 合计的 pooled／聚簇／p／去最有利日结果；
- `subgroup_statistics.csv`：第十一节全部固定子组；
- `feature_label_causality_audit.csv`：事件、对照切片和标签各自最晚输入时间；
- `train_decision.json`：TRAIN 各闸门实际值与裁决；
- `train_freeze.json`：仅 TRAIN 提名时供验证使用，含配置和输入哈希；
- `validation_confirmation.json`：未运行时明确 `NOT_RUN_TRAIN_NO_NOMINATION`；
- `summary.json`、`decision.md`、`experiments.jsonl`；
- `deterministic_digest.txt`。

不得新增真实交易 `pairs.csv`、退出 `trades.csv` 或 `equity.csv` 冒充阶段 A 结果。

---

## 十四、最少测试

至少覆盖：

1. 主标签严格使用 `t+1…t+6`，当前事件棒不计入未来；
2. 11:30→13:05 是连续交易棒；标签不跨交易日；
3. 14:20 可取到 14:50 的完整标签，14:25 及以后为标签不足；14:55／15:00 不被偷用；
4. 缺棒、重复、非法 OHLC 不填 0、不缩窗口；
5. 174 个事件全部保留，无标签事件有明确原因；
6. 对照必须在当时尚未 ORF；早于或等于 t 的 ORF 被排除，晚于 t 的 ORF 允许作对照；
7. 对照精确匹配 entry_date、event_time、pre1000_pop、low_mfe_to_t；
8. 无对照时不降匹配条件，事件对照均值等权且笛卡尔积不增加独立样本量；
9. 对照复用被记录，后续收益不得参与对照选择；
10. entry_date 聚簇与 pooled 反向时不得提名；
11. 单侧 p、零方差不可估计和 `m=1，q=0.10` 实现正确；
12. 去“最负、最有利”entry_date 后方向闸正确；
13. TRAIN 不计算 VALIDATION，freeze 篡改会拒绝验证；
14. E2 或 E3 任一反向时，合并显著也不能通过；
15. 低 MFE 目标池方向失败时不能由非低 MFE 救场；
16. TRAIN 无提名或 VALIDATION 不确认时无阶段 B 绩效；
17. 两个全新进程真实重放产物及 deterministic digest 一致。

完成后实跑并报告真实数量：

```bash
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_orf_1_phase_a -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_orf_1_data_audit -v
python scripts/run_regression.py --fast
```

---

## 十五、安全边界

禁止：

- 修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；
- 运行 `MODE_LIVE`，进行真实或模拟盘委托；
- Git 提交、checkout、reset、rebase 或清理他人修改；
- 新拉外部行情、混合分钟来源或回填生产缓存；
- 修改阶段 0 事件、开盘区间、低 MFE 或覆盖结果；
- 扫描标签窗口、匹配规则、显著性水平、子组或阈值；
- 自动启动阶段 B 或其他新机制；
- 用标签收益宣称真实卖出改善或上线。

---

## 十六、最终报告格式

依次写：

1. 一句话阶段 A 裁决；
2. 输入、阶段 0 哈希、513 候选／174 事件勾稽；
3. 标签定义、标签覆盖与全部无效原因；
4. 对照风险集、matched 覆盖、无对照原因及复用集中度；
5. TRAIN 原始标签、同期对照差、聚簇显著性与去最有利日；
6. TRAIN 提名／失败闸门逐项实际值；
7. VALIDATION 的 E2、E3 分别结果及合计确认，不能只放合并结果；
8. 低 MFE、非低 MFE、pre1000 pop／非 pop 等固定子组；
9. 最终状态及为什么允许／不允许另审阶段 B；
10. 双运行确定性、测试、生产零变更和未运行退出收益声明。

**本任务完成标志是“知道冻结 ORF 的短期路径是否相对同期对照持续偏弱”，不是“证明 ORF 卖出能赚钱”。**
