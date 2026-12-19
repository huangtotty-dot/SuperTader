# OSC HIST-REPLAY-1 · Kimi 修复版第二轮复验结论

> 复验日期：2026-12-18  
> 被验报告：`doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测结果.md`  
> 官方运行：`t_io/validation/osc_hist_replay1/hist1_20261218_004/`  
> 独立复算：`t_io/validation/osc_hist_replay1/kimi_acceptance_hist1_20261218_004/recalculation.json`  
> 边界：只读研究验收，不修改生产排序、选股、卖点、参数或账本，不运行 `MODE_LIVE`，不进行真实或模拟盘委托，不提交 Git。

---

## 一、验收处置

**本轮处置：`RETURN_FOR_FIX`，但允许带着已披露限制扩展更早历史；阻断正式 G1 经济裁决和任何 G3／paper／生产放行。**

需要把两件事分开：

1. **当前主结果数值验收通过。** 主配对收益、成本、MDD、逐笔费用和权益勾稽均可由官方 CSV 独立复算，报告中的主要数字没有发现错报。
2. **修复版整单尚未验收通过。** 统一分钟价敏感性只有汇总、没有逐笔与配对明细，无法独立复算；公司行动汇总漏列一个 `not_checked` 状态；更重要的是，公司行动和 GM 结果没有完整接入最终 verdict 流程，未来达到 G1 后存在绕过 G3 数据质量阻断的实现缺口。

因此，当前策略研究状态仍应是：

```text
INCONCLUSIVE_EXTEND_HISTORY
```

这不是 `REJECT_HISTORICAL`，也不是 `HISTORICAL_PASS_TO_PAPER`。当前 17 个配对日、asc 38／desc 37 笔仍未达到 20 日且每臂 40 笔的最终样本闸门。

---

## 二、独立复算通过的项目

### 1. 主收益与风险指标

以下均为历史重建模拟估计。Kimi 从 `trades.csv`、`cohort_daily_equity.csv` 和 `paired_cohort_returns.csv` 独立重建，没有调用项目的指标函数。

| 指标 | 官方报告 | Kimi 独立复算 | 处置 |
|---|---:|---:|---|
| 配对入场日 | 17 | 17 | 一致 |
| 活跃日／零交易日 | 13／4 | 13／4 | 一致 |
| 闭合往返 asc／desc | 38／37 | 38／37 | 一致 |
| `mean(Δ_final)` | −0.540678pp | −0.540678pp | 一致 |
| `median(Δ_final)` | 0 | 0 | 一致 |
| 配对 t | −1.343639 | −1.343639 | 一致 |
| asc 费后均值 | −0.869384% | −0.869384% | 一致 |
| desc 费后均值 | −0.328705% | −0.328705% | 一致 |
| 活跃日 `mean(Δ)` 诊断 | −0.707041pp | −0.707041pp | 一致 |
| 另加 10bp／侧 | −0.542862pp | −0.542862pp | 一致 |
| 另加 20bp／侧 | −0.545045pp | −0.545045pp | 一致 |
| 去最大正贡献日后 `mean(Δ)` | −0.642431pp | −0.642431pp | 一致 |
| 最差逐日权益差 | −7.142822pp | −7.142822pp | 一致 |
| asc 最大 cohort MDD（含期初） | 12.066783% | 12.066783% | 一致 |
| desc 最大 cohort MDD（含期初） | 11.429120% | 11.429120% | 一致 |
| MDD 差 asc−desc | +0.637663pp | +0.637663pp | 一致，升序更差 |

MDD 最大值均位于 2026-11-12 cohort。旧版漏掉期初现金的问题已经修复，本轮逐 cohort prepend 400000 元后的复算与官方结果一致，最大单 cohort 差异仅为浮点误差量级。

### 2. 会计与成交勾稽

独立检查的买卖名义额、买卖费用、卖出净现金、逐笔净损益、最终权益和“现金＋持仓市值”均为零超限残差：

- 所有检查项 `bad_over_1e-6 = 0`；
- 最大绝对残差约 `5.82e-11`，属于浮点误差；
- 入选排序从完整 `qualified_pool` 重建，未发现排序不一致；
- 12,472 行排除日志与报告的阶段计数一致。

### 3. 跨源入场价审计

本轮所有代码列均按字符串读取，避免 `000xxx` 被静默转成整数。独立重算结果：

| 子集 | 总行数 | 可比较 | 不可用 | 容差内 | 冲突 | 最大相对差 |
|---|---:|---:|---:|---:|---:|---:|
| 全 archived decision 候选 | 1,173 | 940 | 233 | 544 | 396 | 2.1394% |
| 入选标记行 | 189 | 153 | 36 | 116 | 37 | 0.8410% |
| 17 个 eligible 日期 | 300 | 269 | 31 | 138 | 131 | 2.1394% |
| eligible 且入选 | 62 | 62 | 0 | 51 | 11 | 0.8410% |

报告中的 1,173／940／233／544／396、入选 153／37、eligible 269／131、eligible 入选 62／11 均复算一致，`source_conflict` 标志无不一致行。入选最大差样例 2026-10-30／688411 也一致：decision 136.75，Tushare 10:00 close 135.60，差 −0.8410%。

**通过的是价差审计落盘与计数，不代表两个价格源相同，也不代表统一分钟价敏感性已经验收。**

### 4. GM 当前汇总

独立遍历 `gm_crosscheck_summary.json` 确认：

- 3 日×2 臂共 6 个 GM 运行全部为 `not_run/insufficient_data`；
- `explained_false_count = 1`，`unexplained_count = 1`；
- 总体 `partial_or_blocked` 与明细一致；
- 旧版“`explained=false` 被计数器掩盖”的当前输出问题已修复。

但 GM 抽样仍不是完整实现通过证据，未来不得据此放行 G3。

---

## 三、公司行动复核

### 1. 135 笔的真实状态分布

独立统计 `corporate_action_audit.csv`：

```text
verified                 133
partial_unavailable        1
not_checked                1
合计                     135
```

报告只列出 133＋1＋0＋0＝134，漏写了 1 笔 `not_checked`。该笔为：

- 2026-12-02，`gap_ascending`，600558；
- `round_trip_status = not_run/insufficient_data`；
- 检查日 0／总日 0；
- 不属于 17 个 eligible 配对日的闭合收益样本。

所以这不是一笔“未解释但已闭合”的交易，不改变本轮主收益数值；但汇总必须显式列出 `not_checked`，并区分“非闭合、未进入主样本”和“闭合但未验证”，不能靠读者自行反推差额。

### 2. 闭合样本仍有 1 笔部分不可验证

全部 135 笔 filled 记录中，闭合交易状态为：

```text
closed + verified               125
closed + partial_unavailable      1
```

部分不可验证交易为 2026-11-10 desc／300816，2026-11-11 退出日缺原始 15:00 棒。该交易在 pop 后闭合，退出会计本身可以闭合，但公司行动因子链覆盖只有 1／2 日。当前 preliminary 可以保留并披露；G3 的“公司行动审计全部通过”不能把它算作通过。

Kimi 另外从原始缓存独立检查 17 个配对日的唯一闭合交易：61 笔中 60 笔具有至少两个可比复权因子日，未发现超过 0.5% 的相邻因子跳变；剩余覆盖不足仍按限制披露，不能写成 135 笔全部验证通过。

---

## 四、必须返修的问题

### P0：G3 verdict 没有完整接入公司行动与 GM 结果

源码证据：

1. `scripts/experiment/osc_hist_replay1_20261217.py` 在主运行中调用 `decide_verdict` 时，固定传入 `gm_unexplained=0`、`sensitivity=None`，且没有传入 `gm_crosscheck` 或公司行动汇总。
2. `osc_hist_replay1_gm_check_20261217.py` 后续只更新 `summary.json` 的 `gm_crosscheck` 小节，没有重新计算 `status` 和 `verdict`。
3. `core/osc_hist_replay1.py::decide_verdict` 虽能在外部显式传入 GM 失败时阻断 G3，但主流程没有使用该能力，也没有公司行动覆盖参数。

当前 17 日样本不足，所以本次没有实际错误晋级；但一旦扩展样本达到 G1 且经济指标转正，现有主流程可能在 GM 仍 `not_run/partial_or_blocked`、公司行动仍有闭合 `partial_unavailable` 时给出不应当出现的通过状态。

**要求：**

- 主运行在公司行动、价格源和 GM 审计未完成时，不得输出 `HISTORICAL_PASS_TO_PAPER`；
- GM Step5 完成后必须用真实 `gm_crosscheck_summary`、公司行动汇总和价格源复核状态重新计算 verdict，并同步更新 `summary.status`；
- 任何闭合交易 `corporate_action_status != verified`，至少阻断 G3；若口径无法一致，则按预注册将对应日期两臂记数据不足；
- 增加“完整 G1＋G2＋t＋时间块均人为满足”的集成测试，分别证明 GM 占位、GM 非 complete、`explained=false`、公司行动 partial／not_checked 都不能通过 G3。

### P1：统一分钟价敏感性缺少可复算明细

官方只有 `price_source_sensitivity.json` 和 `robustness.csv` 汇总：

- 15 配对日；
- asc／desc 30／29 笔；
- `mean(Δ)=-0.315970pp`；
- 配对 t=-0.783215；
- asc=-0.898405%，desc=-0.582435%。

官方目录没有该情景的逐笔交易、逐日权益、配对收益和每日审计明细，因此本轮无法独立复算这些数字。**上述敏感性数值暂标 `reported_not_independently_verified`，不得作为“跨源方向已经确认”的唯一依据。**

**要求至少新增：**

```text
price_source_sensitivity_daily_data_audit.csv
price_source_sensitivity_trades.csv
price_source_sensitivity_cohort_daily_equity.csv
price_source_sensitivity_paired_cohort_returns.csv
price_source_sensitivity_metrics.json
```

字段口径与主运行一致，并保留被阻断的 2 个日期及具体缺数原因。Kimi 下一轮需要从逐笔净损益重建 15 日、30／29 笔和 −0.315970pp，而不是只比较 JSON 汇总。

### P1：公司行动汇总与闸门补齐

- 增加 `not_checked_trades` 和 `not_checked_nonclosed_trades`，确保各状态计数之和等于 `trades_checked`；
- 单列 `closed_verified／closed_partial_or_unavailable／closed_not_checked`；
- 报告将“133 verified”改为完整分布，不再出现 135 与 134 的未解释差额；
- 保持 300816 这笔限制披露，不得写成公司行动全覆盖。

### P2：GM 组合分类补一个语义测试

`_summarize_arm_rows` 定义了 `unattributable`，但实际没有使用。当前官方那笔 `explained=false` 计数正确；仍建议补 `input_data_mismatch|selection_mismatch + explained=true` 的测试，明确它究竟允许归因还是必须计入不可归因，避免未来比较器改动后由组合分类绕过计数。

---

## 五、测试实跑

本轮不是照抄报告，已实际执行：

```bash
python -m unittest tests.phase3.test_osc_hist_replay1 -v
```

结果：13 项全部通过。

```bash
python -m unittest tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_gap_pit1_close tests.phase3.test_osc_gap_pit1_gm_adapter -v
```

结果：61 项全部通过。

```bash
python scripts/run_regression.py --fast
```

结果：83 项守卫层全绿，失败／错误 0，基线外新增失败 0。

这些测试通过证明现有断言通过，但不覆盖上一节指出的完整主流程 G3 接线问题；需要新增集成测试后才能关闭该问题。

---

## 六、是否继续扩样与当前策略判断

### 可以并行做什么

可以按原预注册扩展更早的 `archived_decision_replay` 历史，固定 top_n=4、temp=40、费用、退出规则和两臂定义，保留主通道与 reconstructed_pool 分离。当前 004 主结果可作为**带披露限制的 preliminary 扩样基线**，旧运行和新运行均不得覆盖。

扩样的目的仍是尽快达到预定样本并判断这条 gap 升序假设是否应停止，不是继续寻找更好看的参数。

### 不能做什么

- 不能把当前 17 日结果写成正式否决或通过；
- 不能把统一分钟价 −0.315970pp 写成 Kimi 已独立验证；
- 不能在 GM 非 complete、公司行动部分不可验证时进入 G3／paper；
- 不能修改生产排序、卖点或账本，不能据此放行实盘。

### 当前经济读数

当前主样本的估计方向仍偏负：asc 相对 desc 的均值差为 −0.540678pp，20bp 后为 −0.545045pp，最差单日差 −7.142822pp，asc 最大 cohort MDD 还高 0.637663pp。由于 G1 未达，这些只能支持“继续扩样、初步不乐观”，不能提前把结论写成正式否决。

---

## 七、给 DeepSeek 的最小返修清单

1. 修复 G3 verdict 接线：公司行动、真实 GM 汇总和价格源复核必须进入最终状态计算，GM Step5 后重算 verdict。
2. 落盘统一 Tushare 10:00 close 敏感性的逐日审计、逐笔交易、逐日权益、配对收益和完整 metrics。
3. 公司行动汇总补 `not_checked` 与闭合子集计数，135 笔状态必须完整勾稽。
4. 增加 G3 集成阻断测试和 GM 组合分类语义测试。
5. 全样本重跑并新建运行目录，保留 003／004 和本轮 Kimi 复算现场，不覆盖旧产物。
6. 重跑 13 项定向测试、61 项关联测试和快速守卫；新增测试后按实际数量报告。
7. 返修期间可以并行扩展更早 archived decision，但正式经济裁决与 G3 必须等上述问题关闭。

**本轮只验收研究证据，不授权生产变更或实盘。**
