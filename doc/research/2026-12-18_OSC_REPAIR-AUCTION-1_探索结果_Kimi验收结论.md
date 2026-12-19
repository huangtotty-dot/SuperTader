# 2026-12-18 OSC REPAIR-AUCTION-1：Kimi 独立验收结论

> 验收对象：`doc/research/2026-12-18_OSC_REPAIR-AUCTION-1_探索结果.md`  
> 独立机器验收：`t_io/validation/osc_repair_auction_1_acceptance_kimi/acceptance_summary.json`  
> 独立验收实现：`scripts/experiment/verify_osc_repair_auction_1_acceptance.py`  
> 验收边界：不导入被验 core/replay 重建主状态机；不打开 VALIDATION，不运行 RA1，不调整参数，不修改生产策略或委托链。

---

## 1. 一句话裁决

**研究结论验收为 `ACCEPT_DISCOVERY_NEGATIVE`：TRAIN 五个冻结修复因子均无提名，停止 VALIDATION 与 RA1 的处理正确；但原产物存在一项独立的摘要一致性缺陷，标记 `ARTIFACT_FIX_REQUIRED`，只要求同步确定性摘要，不要求重做研究。**

这意味着：

- 接受“当前五个固定定义在 E1 训练段未获得提名”的负结果；
- 不接受把 R2／R5 的反向显著翻转成新卖点，也不接受用 VALIDATION 或 RA1 收益事后救场；
- 不授权 challenger、模拟盘参数变更、生产或实盘变更；
- 原报告中的 `deterministic_digest.txt` 与最终核心产物不一致，需按第 6 节做限定修复。

---

## 2. 独立验收方法

本次不是只重放同一代码，而是分两路核对：

1. **同代码重放**：在两个全新输出目录分别运行 TRAIN，比较核心 CSV、冻结哈希与确定性摘要。
2. **按任务书独立重建**：验收脚本不导入 `core/osc_repair_auction_1.py` 或被验 replay，直接读取冻结候选、交易日历及统一 5 分钟 overlay，逐棒重建：
   - running high、armed、首次回撤启动；
   - provisional low、low_age、首次确认及冻结 mid；
   - 确认棒方向成交量、确认棒 reclaim 初始状态、后续 true→false；
   - 确认后破低、完全修复、路径结束删失；
   - R1～R5、t+1～t+6 同日标签、每日 IC、聚簇 t／p、BH q、去最大入场日与提名。

旧指标及 ATTACK 控制列仅用于重叠审计复核，不参与主因子、标签或状态机重建。

---

## 3. 样本、episode 与逐事件复核：全部通过

| 核对项 | 原报告 | 独立重建 | 裁决 |
|---|---:|---:|---|
| TRAIN 严格候选 | 183 | 183 | 一致 |
| 合法 D+1～D+5 路径 | 182 | 182 | 一致 |
| 非法路径 | 1 | 1 | 一致 |
| 未启动 episode | 94 | 94 | 一致 |
| 确认前完全修复 | 14 | 14 | 一致 |
| confirmed episode | 74 | 74 | 一致 |
| full_repair | 47 | 47 | 一致 |
| path_end_censored | 27 | 27 | 一致 |
| 状态事件 | 4,499 | 4,499 | 一致 |
| 有事件独立路径 | 61 | 61 | 一致 |
| 状态日 | 21 | 21 | 一致 |
| 入场日 | 9 | 9 | 一致 |
| candidate×entry×event_date 聚簇 | 150 | 150 | 一致 |

- 非法路径仍为 `002795／2026-10-21`，原因是缺 `2026-10-26 13:20` 棒，未填 0、未缩窗口、未进入事件。
- episode 汇总与全部 4,499 个事件的主字段逐项核对：**0 个差异**。
- 确认棒方向成交量从 `repair_confirm_index` 当棒开始累计；确认棒 reclaim 状态用于后续 true→false 判断。独立 spec 重算与最终事件完全一致，未发现确认棒漏算。
- 完全修复棒不作为继续进行中的失败状态事件；完全修复后不会重启第二段 episode。

机器结果：`state_machine_pass=true`，`episode_or_event_mismatch_n=0`。

---

## 4. 五因子与提名复核：负结果成立

独立重算的 pooled IC、逐入场日 IC、入场日均／中位 IC、方向胜率、聚簇 t／p、BH q、去最大日、切片和提名均与原结果一致；每日 IC 为 **0 个差异**，汇总统计为 **0 个差异**。

| 因子 | 独立入场日均 IC | 独立 BH q | 独立提名裁决 |
|---|---:|---:|---|
| R1 修复比例 | −0.146141874571 | 0.114620291270 | 方向不符，无提名 |
| R2 方向成交量份额 | −0.082766085171 | 0.061775251804 | 显著但方向与预设相反，无提名 |
| R3 中位收复失败次数 | −0.044435314057 | 0.516766959813 | 方向及重叠增量通过，但 FDR 失败，无提名 |
| 确认后破低 R4 | +0.008513097257 | 0.773853705097 | 方向不符，无提名 |
| R5 固定修复分 | −0.096003592258 | 0.061775251804 | 显著但方向与预设相反，无提名 |

特别确认：

- R2／R5 的 q≤0.10 不能解释为假设成立，因为预设方向为正，实测入场日均 IC 为负；禁止事后翻转方向。
- R3 是唯一方向、去最大日及旧信号／ATTACK 分层增量均通过的因子，但 q=0.5168，距 FDR 闸很远，不能提名。
- `factor_nominations=[]` 被独立重建，非因样本不足或程序异常导致的空结果。

机器结果：`statistics_pass=true`、`daily_ic_mismatch_n=0`、`nominations_match=true`。

---

## 5. 隔离、冻结、停止条件与测试：通过

### 5.1 哈希与隔离

- 配置哈希、core／replay 哈希、任务书、候选面板、覆盖摘要、上游 manifest、overlay manifest 均与当前文件一致。
- `train_freeze_hash=7bf3bc1f4c264f8833390b045d9e281a397a597fb6ca35cd99e7d2f89a01b5eb` 独立重算一致。
- TRAIN 只使用 13 个不晚于 `2026-11-13` 的严格 PIT 完整日；候选面板不含 outcome／MFE／MAE／退出收益标签。
- 原目录不存在 `validation/`；`validation_confirmation.json` 为 `NOT_RUN_A_STAGE_NO_NOMINATION`。
- `performance_executed=false`、`performance=null`；`signals.csv`、`pairs.csv`、`exit_audit.csv` 均为 0 数据行。
- `formal_challenger_authorized=false`、`production_change_authorized=false`。

### 5.2 实跑测试

- `tests.phase3.test_osc_repair_auction_1`：14 项通过。
- `tests.phase3.test_osc_attack_state_1`：11 项通过。
- 合计：25 项通过。
- `python scripts/run_regression.py --fast`：83 项，失败／错误 0，基线外新增 0。

---

## 6. 唯一缺陷：原确定性摘要未与最终产物对齐

### 6.1 实测现象

| 项目 | deterministic digest |
|---|---|
| 原根目录及原 train 目录 | `b3c4250ca6c7d10c56a92e08d3f4fe5e31c345089047e2ce347f62b779dd92ea` |
| Kimi 新进程重放 1 | `0439b4553e8116d072569b80481eaa3b3aacd88ab95d40c627f12f0127fc7ed1` |
| Kimi 新进程重放 2 | `0439b4553e8116d072569b80481eaa3b3aacd88ab95d40c627f12f0127fc7ed1` |

两个新进程的摘要一致，且下列核心 CSV 与原产物逐字节一致：

- `repair_state_events.csv`
- `repair_episodes.csv`
- `factor_summary.csv`
- `factor_daily_ic.csv`
- `old_signal_overlap.csv`
- `factor_nominations.json`

TRAIN freeze hash 也保持一致。因此，该问题**不影响样本、因子、提名或负结果**，但原报告第 9 节列出的 digest 不能作为当前最终产物的可复现指纹。

### 6.2 限定修复要求

只允许做产物一致性修复：

1. 用当前冻结代码与输入重跑 TRAIN，同步根目录与 `train/` 的 `deterministic_digest.txt` 以及报告中的 digest。
2. 修复后核心 CSV 必须继续逐字节一致，freeze hash 必须仍为上述值，`factor_nominations` 必须仍为空。
3. 增加“原产物 digest 与全新重放 digest 一致”的回归断言；现有测试只比较两个新进程，未覆盖原产物是否同步。
4. 不得借摘要修复改变状态机、事件、因子、阈值、样本、提名、VALIDATION 或 RA1 状态。

完成以上限定修复后，产物层面也可关闭；无需重新进行机制探索或收益回测。

---

## 7. 最终边界

本轮证据只否定：**E1 训练段、当前首次回撤 episode 定义、当前五个固定修复因子及其预设方向，未满足预注册提名条件。**

它不证明“修复失败机制永远无效”，也不提供任何卖出收益改善证据。由于 TRAIN 无提名，本轮没有 VALIDATION 机制确认、没有 RA1 真实持仓绩效、没有右尾误杀或成本后增量结论。

**最终裁决：研究负结果接受；摘要产物限定返修；VALIDATION／RA1 继续关闭；生产与实盘继续不变。**
