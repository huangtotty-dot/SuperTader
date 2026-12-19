# OSC HIST-REPLAY-1 · Kimi 第三轮验收结论

> 验收日期：2026-12-18  
> 被验报告：`doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测结果.md`  
> 官方运行：`t_io/validation/osc_hist_replay1/hist1_20261218_005/`  
> 独立复算：`t_io/validation/osc_hist_replay1/kimi_acceptance_hist1_20261218_005/recalculation.json`  
> 边界：研究验收，不修改生产排序、选股、卖点、参数或账本，不运行 `MODE_LIVE`，不进行真实或模拟盘委托，不提交 Git。

---

## 一、最终处置

**验收处置：`ACCEPT_AS_PRELIMINARY_EXTENSION_BASELINE`。**

即：接受 005 作为后续扩展更早历史的初步研究基线，第二轮提出的 P0／P1／P2 返修全部关闭，不再需要围绕同一口径返工。

这只是验收层级结论。策略研究的唯一经济状态仍为：

```text
INCONCLUSIVE_EXTEND_HISTORY
```

原因没有改变：17 个配对入场日、asc 38／desc 37 笔闭合往返，未达到预注册 G1 的 20 日且每臂 40 笔。当前不能判 `REJECT_HISTORICAL`，也不能判 `HISTORICAL_PASS_TO_PAPER`。

---

## 二、第二轮问题关闭情况

| 上轮问题 | 本轮证据 | 处置 |
|---|---|---|
| G3 未完整接入 GM／公司行动／价格源 | 主运行显式传入三项状态；GM Step5 后读取真实汇总重算 verdict；新增人为满足 G1＋G2＋t＋时间块的阻断测试 | **关闭** |
| 统一分钟价敏感性只有汇总 | 五类敏感性明细已落盘；Kimi 从逐笔净损益独立重建全部核心指标 | **关闭** |
| 公司行动 135 笔状态不完整 | 133 verified＋1 partial_unavailable＋1 not_checked＝135；闭合 126 笔单独勾稽 | **关闭** |
| GM 组合分类可能绕过未归因 | `unattributable` 已参与判定；`explained=true` 的组合 selection mismatch 仍计入未归因 | **关闭** |

报告列出的五个代码哈希已与当前文件逐一核对一致：

- `core/osc_hist_replay1.py`：`261e7489…a1653`；
- `scripts/experiment/osc_hist_replay1_20261217.py`：`626b23cc…d7f6`；
- `scripts/experiment/osc_hist_replay1_gm_check_20261217.py`：`a82f500c…e59f`；
- `core/osc_gap_pit1_close.py`：`0b9b2707…f58a`；
- `scripts/experiment/gap_range_ordering_w50.py`：`bbf36636…e046`。

---

## 三、主结果独立复算

以下均为历史重建模拟估计。Kimi 使用独立 pandas 脚本，从官方 CSV 重建，不调用项目指标函数。

| 指标 | 官方 005 | Kimi 复算 | 结论 |
|---|---:|---:|---|
| 配对入场日 | 17 | 17 | 一致 |
| 活跃日／零交易日 | 13／4 | 13／4 | 一致 |
| 闭合 asc／desc | 38／37 | 38／37 | 一致 |
| `mean(Δ_final)` | −0.540678pp | −0.540678pp | 一致 |
| 配对 t | −1.343639 | −1.343639 | 一致 |
| asc 费后均值 | −0.869384% | −0.869384% | 一致 |
| desc 费后均值 | −0.328705% | −0.328705% | 一致 |
| 活跃日 `mean(Δ)` | −0.707041pp | −0.707041pp | 一致 |
| 另加 20bp／侧 | −0.545045pp | −0.545045pp | 一致 |
| 去最大正贡献日后 | −0.642431pp | −0.642431pp | 一致 |
| 最差逐日权益差 | −7.142822pp | −7.142822pp | 一致 |
| asc 最大 cohort MDD | 12.066783% | 12.066783% | 一致 |
| desc 最大 cohort MDD | 11.429120% | 11.429120% | 一致 |

主样本的买卖名义额、费用、净现金、逐笔净损益、最终权益和现金＋持仓市值均为零超限残差，最大绝对残差约 `5.82e-11`。

---

## 四、统一分钟价敏感性已独立验证

新增明细完整存在：

```text
price_source_sensitivity_daily_data_audit.csv
price_source_sensitivity_trades.csv
price_source_sensitivity_cohort_daily_equity.csv
price_source_sensitivity_paired_cohort_returns.csv
price_source_sensitivity_metrics.json
```

Kimi 从敏感性逐笔 `net_pnl` 和逐日权益独立重建：

| 指标 | 官方 005 | Kimi 复算 | 结论 |
|---|---:|---:|---|
| 配对日 | 15 | 15 | 一致 |
| 闭合 asc／desc | 30／29 | 30／29 | 一致 |
| `mean(Δ_final)` | −0.315970pp | −0.315970pp | 一致 |
| `median(Δ_final)` | 0 | 0 | 一致 |
| 配对 t | −0.783215 | −0.783215 | 一致 |
| asc 均值 | −0.898405% | −0.898405% | 一致 |
| desc 均值 | −0.582435% | −0.582435% | 一致 |

官方值与复算值之差仅为约 `1e-17～5e-15` 的浮点误差。敏感性会计同样全部勾稽通过；83 笔闭合交易的入场价来源均为 `tushare_mins_1000_close`，入场价与分钟 close 最大差为 0，gap 重算最大残差约 `9.71e-17`。

主口径 17 个 eligible 日中，敏感性排除的恰好是：

- 2026-11-10：池内多只股票缺 Tushare 10:00 close；
- 2026-11-30：603115 缺 Tushare 10:00 close。

两天的状态和原因均已在每日审计中落盘，不是根据收益事后删日。

### 价格源复核意见

接受本实验继续采用预注册双轨：

1. 主结果：`archived_decision` 决定历史入场价和排序；
2. 敏感性：统一 Tushare 10:00 close 重算入场价和 gap，退出／EOD 继续使用 Tushare 原始 5 分钟数据。

本轮已证明统一分钟价子样本方向仍为负，因此当前“初步偏负”不是只由 archived decision 与 Tushare 的价差造成。**该确认只适用于当前初步结果和继续扩样；扩展样本达到 G1 后，仍需对完整扩样的价格源覆盖和敏感性重新验收，不能把本次确认当成未来 G3 的永久通行证。**

---

## 五、公司行动与 GM 的最终边界

### 公司行动

独立统计与报告一致：

```text
全部 filled：135
  verified                 133
  partial_unavailable        1
  not_checked                1

闭合：126
  verified                 125
  partial_unavailable        1
  not_checked                0
```

`not_checked` 是 2026-12-02 asc／600558 的非闭合、数据不足记录，不进入主收益样本。闭合 partial 仍是 2026-11-10 desc／300816，退出日原始 15:00 棒缺失。当前 preliminary 可带披露保留，但该笔继续阻断未来 G3 的“公司行动全部通过”。

### GM

真实 GM 汇总仍为：

- 6／6 抽样运行非 complete；
- `explained_false_count=1`；
- `unexplained_count=1`；
- 总体 `partial_or_blocked`。

Step5 后 `recomputed_verdict` 已实际写回，且与 `summary.status` 一样保持 `INCONCLUSIVE_EXTEND_HISTORY`。G3 接线问题已修复，但 GM 证据本身仍未通过；这两件事不能混为一谈。

---

## 六、测试实跑

本轮实际执行并确认：

```bash
python -m unittest tests.phase3.test_osc_hist_replay1 -v
```

**15 项全部通过。** 新增测试覆盖完整经济条件下 GM 占位／非 complete／explained=false、公司行动 partial／closed not_checked／inconsistent、价格源未确认均不得通过 G3，以及 GM 组合分类语义。

```bash
python -m unittest tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_gap_pit1_close tests.phase3.test_osc_gap_pit1_gm_adapter -v
```

**61 项全部通过。**

```bash
python scripts/run_regression.py --fast
```

**83 项守卫层全绿，失败／错误 0，基线外新增失败 0。**

---

## 七、后续执行指令

1. **停止对 005 同一口径继续返工，开始扩展更早历史。** 新运行必须使用新 `run_id`，保留 003／004／005 及所有 Kimi 复算现场。
2. 主通道继续只使用 `archived_decision_replay`；`reconstructed_pool` 必须单独报告，不得拼接主统计。
3. 冻结 top_n=4、temp=40、资金、费用、退出规则和 G1／G2／G3 阈值，不因当前负向结果调参。扩样运行前追加一页预注册，冻结新增日期范围及包含更早样本后的时间切分；不得看完扩样收益后移动边界，原 005 的时间块和结果保留不重写。
4. 主口径和统一 Tushare 敏感性继续双轨落盘，保留全部缺数排除原因。
5. 达到 G1 后一次性执行最终经济裁决：若负向条件仍触发，按预注册判 `REJECT_HISTORICAL` 并停止 gap 升序路线；若经济方向转正，也必须等 GM、公司行动、价格源及全部质量闸门通过后才可考虑 paper。
6. GM 6／6 非 complete 和闭合公司行动 partial 仍是未来 G3 阻断项，但不妨碍当前先扩展历史、缩短经济证伪周期。
7. 本次验收不授权生产变更、模拟盘晋级或实盘。

**当前最合理的动作不是继续打磨同一批 17 日结果，而是按冻结规则补更早历史，尽快决定这条排序假设应继续还是停止。**
