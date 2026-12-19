# OSC ORF-1 阶段 0：Kimi 独立验收结论

> 验收对象：`2026-12-18_OSC_ORF-1_数据预审与事件覆盖审计结果.md` 及其正式机器现场。  
> 验收范围：数据完整性、候选集合、开盘区间、ORF 状态机、因果边界、无效／删失处理、事件覆盖及运行确定性。  
> 不在本轮范围：阶段 A 因子标签／收益研究、阶段 B 退出回测、参数扫描、生产变更或上线授权。

## 1. 验收裁决

**`ACCEPT_READY_FOR_KIMI_PHASE_A_REVIEW`：阶段 0 验收通过。**

DeepSeek 报告中的关键数量、状态机输出和覆盖闸门，经 Kimi 独立重放及不导入被验实现的全样本复算后一致。当前结果足以证明“已有合法、可复现、覆盖达到冻结门槛的 ORF 事件，可提交阶段 A 方案审查”。

**这不等于 ORF 能改善收益，也不等于阶段 A／B 已自动获准执行。** 本轮没有计算收益，没有运行阶段 A 或阶段 B，没有修改生产策略或交易链。

## 2. 独立验证方法

1. 阅读原任务书、结果报告、13 个正式产物、核心纯函数、审计脚本和测试。
2. 在全新目录 `t_io/validation/osc_orf_1_data_audit_kimi_replay_20261218/` 重跑审计，与正式现场逐文件比较 SHA256。
3. 新增独立验收脚本 `scripts/experiment/verify_osc_orf_1_data_audit_acceptance.py`：**不导入 `core/osc_orf_1.py` 或被验审计脚本**，直接读取冻结候选、交易日历、overlay manifest 和原始 5 分钟 OHLC，重新实现并计算全部 513 个候选的开盘区间、逐棒破位／回抽／收复状态、首次事件、当时 MFE、下一棒覆盖及开放删失。
4. 将独立复算结果与正式 CSV 逐事件、逐字段核对，并检查输入清单和产物是否含收益输入或收益字段。
5. 独立实跑 ORF 测试、相关攻击状态回归测试及项目快速守卫。

机器验收摘要：`t_io/validation/osc_orf_1_data_audit_kimi/acceptance_summary.json`。

## 3. 独立复算结果

| 项目 | Kimi 独立复算 | 验收 |
|---|---:|---|
| 严格 PIT 日期 / 候选 | 23 日 / 513 个唯一候选 | PASS |
| 使用 overlay 的候选代码 | 455 个 | PASS |
| 完整开盘区间 | 513 / 513，100% | PASS |
| 首次 ORF 事件 | 174 条，覆盖 16 个 entry_date | PASS |
| `low_mfe_to_event=true` | 126 条，覆盖 11 个 entry_date | PASS |
| 下一棒存在且合法 | 174 / 174 | PASS |
| 无效／删失记录 | 62 条：1 缺棒＋61 开放删失 | PASS |
| 输入清单 | 553 个；禁止收益输入路径 0 | PASS |
| 正式现场与全新重放 | 13 / 13 文件 SHA256 完全一致 | PASS |

独立复算的路径状态为：

- `complete_event = 174`
- `complete_no_event = 277`
- `insufficient_after_gap = 1`
- `open_censored = 61`

合计 513，与正式结果完全一致。174 个事件的 **3,591 项字段比较**全部一致，包括事件时间、首次破位时间、OR_HIGH／OR_LOW、entry_ref、事件棒 OHLC、截至事件时点的 MFE、低 MFE 标记、D+n 位置和下一棒覆盖。513 个开盘区间的 **3,591 项字段比较**也全部一致。

### 分段覆盖

| 分段 | ORF 事件 / 覆盖 entry_date | 低 MFE 事件 / 覆盖 entry_date | 阶段 0 判定 |
|---|---:|---:|---|
| E1 TRAIN | 63 / 8 | 48 / 5 | 过闸 |
| E2 VALIDATION | 14 / 3 | 7 / 1 | 过冻结闸，但覆盖集中 |
| E3 VALIDATION | 97 / 5 | 71 / 5 | 过闸 |
| E2＋E3 VALIDATION | 111 / 8 | 78 / 6 | 过闸 |

正式与重放的确定性摘要均为：

`3d785c191f6916abb85bea6a98bf02ad3c657605f5c4ea2fec266e80bf9d22f8`

## 4. 因果与数据边界验收

- 开盘区间只使用入场日 `09:35～10:00` 六根已完成棒；09:30 快照和入场后价格不改写区间。
- D+1 在 `10:05` 后才开始破位状态；D+2～D+5 从 `09:35` 开始；可动作事件截止 `14:35`。
- 破位棒本身不触发 ORF；只有后续棒满足 `high >= OR_LOW && close < OR_LOW` 才形成首次收复失败事件。
- `close >= OR_LOW` 的收复会复位状态；每候选最多一个事件。
- MFE 只累计 D+1 `09:35` 至事件棒的已完成高点，包含 D+1 10:00 前高点，不含买入前或事件后高点。
- 缺棒、重复棒和非法 OHLC 均 fail-closed；未来未形成路径保留为 `open_censored`，未填零、未前填、未当作“无事件”。
- 553 个输入未发现 outcome、pairs、trades、equity、MDD 或 forward-return 输入；正式 JSON 产物未出现禁止收益字段。
- `performance_executed=false`、`performance=null`、`phase_a_authorized=false`、`phase_b_authorized=false` 保持一致。

## 5. Kimi 实跑测试

| 检查 | 结果 |
|---|---|
| `tests.phase3.test_osc_orf_1_data_audit` | 14 / 14 通过 |
| `tests.phase3.test_osc_attack_state_1` | 11 / 11 通过 |
| `python scripts/run_regression.py --fast` | 83 条，失败／错误 0，基线外新增 0 |

## 6. 必须保留的两项限制

1. **E2 证据较薄。** 全候选 E2 虽以 14 个事件／3 个 entry_date 达到冻结门槛，但低 MFE 子组只有 7 个事件／1 个 entry_date。后续阶段 A 必须分别披露 E2、E3 及合并 VALIDATION，不能用 E3 的较多事件掩盖 E2 的时间集中，也不能把 E2 描述为强独立验证。
2. **研究 entry_ref 不等于真实持仓入场价。** 统一 overlay 的 10:00 close 与 archived entry_price 有 278 个候选不同、235 个相同，最大绝对差 1.32。该口径已由任务书允许用于候选事件研究，不是本轮失败项；但若进入真实持仓的阶段 B，必须按实际 archived entry price 重新配对和审计，不能直接沿用本阶段 MFE 口径。

## 7. 下一步边界

下一步只能基于本验收结果**另行编写并冻结阶段 A 任务书**，明确标签时点、对照组、TRAIN／E2／E3 隔离、统计闸门和失败停止条件，再决定是否执行。

本轮验收不直接运行阶段 A，不授权阶段 B，不调整卖点，不上线 ORF，也不做任何真实或模拟委托。
