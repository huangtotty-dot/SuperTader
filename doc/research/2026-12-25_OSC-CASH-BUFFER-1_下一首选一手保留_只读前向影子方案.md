# OSC-CASH-BUFFER-1：下一首选一手保留·只读前向影子

- 冻结时间：2026-12-25 收盘后
- 首个自然样本日：2026-12-28；12-25 及以前不得回填为前向样本
- 状态：`PRE_REGISTERED / SHADOW_ONLY / NO_PRODUCTION_CHANGE`
- 实现：`core/osc_cash_buffer_shadow.py`
- 输出：`t_io/validation/osc_cash_buffer_shadow/`

## 1. S0 事实与待检验问题

52 个 fills 日重建中，24 天出现 38 个原首选因不足一手未委托，历史最低观测日终现金 44.34 元，12-25 现金 1,092.88 元、市场敞口 99.65%。这证明现金约束存在，但被放弃交易的同口径结果为 NA，不能据此宣称现金缓冲增收。

研究问题：为下一只原首选保留最小可交易单位，能否以可接受的减量机会成本换取后续候选的可执行性，并提高同一可用预算下的费后结果。

## 2. 唯一冻结规则

设原 top-4 顺序为 `p[1]...p[n]`，每票参考价为 `price[i]`，最小委托单位为 `lot`：

```text
reserve[i] = price[i+1] * lot * (1 + FEE_BUY_STOCK)  # i<n
reserve[n] = 0
spendable_cash[i] = max(0, cash_left[i] - reserve[i])
```

每票将 `spendable_cash[i]` 传入生产 `build_buy_plan` 的同构纯函数，沿用当日 fills 中的 `single_budget`、`daily_budget`、`cash_headroom` 和 `min_lot`。同构函数不导入策略包或柜台，并由源码隔离对照测试逐案锁定数值结果。成交计划扣减现金后再处理下一票。

- 只处理原 top-4，不补位，不增加预算，不扫描 5%／10% 等现金比例。
- baseline 使用同一批输入和同一 `build_buy_plan`。
- baseline 的计划数量与真实 fills 原首选记录不一致时，整日记 `baseline_plan_mismatch` issue，不进入绩效样本。
- 补单或替代代码不属于原 top-4，不混入两臂对照，单独披露。

## 3. 入场、退出与费用

- 计划价：fills 原首选参考价；入场结算优先 D 日 10:00 5 分钟棒收盘，缺棒时才使用 decision 参考价并显式标记。
- D+1 09:35～10:00 出现 `high>=entry*0.995`，按 10:00 收盘记 `pop_sell`。
- 非 pop：深超跌 `dev20<-7%` 时检查 −5% SL5；其余持有到 D+5，退出均为 14:50 5 分钟收盘。
- 费率：`core.cost_model` 的 `FEE_BUY_STOCK`／`FEE_SELL_STOCK` 比例费率。该模型不含小额订单最低佣金，结论必须与真实费后成交分开解释。
- 两臂均为研究性完美成交仿真，不冒称真实柜台成交。缺必要棒记 `pending_bars`／None，开放仓记 `pending_open`，不填 0。

## 4. 四组同步结算

| 组 | 数量定义 | 用途 |
|---|---|---|
| baseline | 原计划股数 | 原预算配置的费后结果 |
| buffered | 缓冲计划股数 | 新预算配置的费后结果 |
| removed | `max(baseline-buffered,0)` | 被减量或完全删除股数的机会成本 |
| added | `max(buffered-baseline,0)` | 新增股数的机会收益 |

以同一 `cash_budget=min(cash_available,daily_budget)` 为收益分母，同时报告费后 PnL、收益率、交易数、股数、开放删失和缺棒。每个窗口硬校验：

```text
buffered_pnl - baseline_pnl = added_pnl - removed_pnl
```

残差超过 `1e-8` 元即失败，禁止把费用或数量差藏进未解释项。

## 5. 样本门禁与生产边界

- 至少 15 个已结算的有效启用日，且 baseline、buffered 各至少 30 笔闭合交易，才允许进入研究复核。
- 必须同时报告缓冲减基准、removed 机会成本、added 机会收益及计划改变日数；只统计避开亏损不构成证据。
- 达到样本门槛也只是 `review_ready`，绝不自动授权生产变更。
- 自然记录按输入指纹幂等；晚到 decision／prescreen／fills 不回写原自然样本。
- 只读 decision、prescreen、fills、交易日历和行情棒；只写独立验证目录。
- 不读 gateway、不发委托、不改生产评分、预算、订单、现金、fills、positions、官方净值或通知。
