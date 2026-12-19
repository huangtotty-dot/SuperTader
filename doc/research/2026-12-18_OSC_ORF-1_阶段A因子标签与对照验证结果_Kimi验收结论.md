# OSC_ORF-1 阶段 A 因子标签与同期对照验证结果——Kimi 验收结论

日期：2026-12-18  
验收对象：`doc/research/2026-12-18_OSC_ORF-1_阶段A因子标签与对照验证结果.md`  
正式现场：`t_io/validation/osc_orf_1_phase_a_20261218/`

## 一、最终裁决

```text
FAIL_IMPLEMENTATION_DETERMINISM
```

**实质统计结论可以独立复现：TRAIN 未发现 ORF 的负向路径证据，未获 VALIDATION 提名。**

**但本次提交尚不能写成 `ACCEPT_TRAIN_DISCOVERY_NEGATIVE`。** 原因是冻结任务书明确要求两个全新进程的“产物及 deterministic digest 完全一致”，Kimi 的独立重放有 3 个文件哈希不同，严格确定性闸门未通过。

本裁决不授权：

- 运行 VALIDATION；
- 运行阶段 B；
- 改标签、改对照、改窗口或调参后重试；
- 修改生产策略、卖点、参数或交易链；
- 将本结果解释为 ORF 卖点有效或可上线。

## 二、独立复算：研究逻辑与数值均通过

Kimi 新建了独立验收脚本：

```text
scripts/experiment/verify_osc_orf_1_phase_a_acceptance.py
```

该脚本没有导入阶段 0 核心、阶段 A 核心或被验执行脚本，而是直接读取阶段 0 正式 CSV、冻结日历和原始 5 分钟 overlay，独立重建标签、对照风险集及统计。

机器验收结果：

```text
t_io/validation/osc_orf_1_phase_a_kimi/acceptance_summary.json
```

### 2.1 标签重建：通过

- 174 个阶段 0 事件全部保留且键唯一；
- `label_complete=165`；
- `label_insufficient_same_day=9`；
- `label_invalid_bar=0`；
- 完整标签分块：E1 60 条／8 个入场日，E2 14 条／3 日，E3 91 条／5 日；
- 低 MFE 完整标签 118 条／11 日，其中 E1 低 MFE 45 条／5 日；
- 主标签、辅助标签、当前收盘、标签结束时间、状态和原因均逐事件一致；
- 主标签确为同一交易日 `close[t+6]/close[t]-1`，严格从 `t+1` 开始，不跨日、不偷用 14:55／15:00。

任务书对“TRAIN 只计算 E1 标签”和“174 个事件全部标签覆盖”存在文字口径交叉。实际实现计算全部事件的标签用于覆盖审计，但只对 E1 构造对照并计算 TRAIN 统计；E2／E3 未进入 TRAIN 对照或统计。该处理满足覆盖审计和 VALIDATION 隔离的实质要求，本轮不因此否决。

### 2.2 同期对照：通过

独立重建结果与正式产物完全一致：

| 项目 | 独立复算 | 正式产物 |
|---|---:|---:|
| E1 完整标签事件 | 60 | 60 |
| matched 事件 | 57 | 57 |
| unmatched 事件 | 3 | 3 |
| matched 入场日 | 7 | 7 |
| 对照 memberships | 2763 | 2763 |
| 唯一对照 | 131 | 131 |
| 最大对照复用 | 38 | 38 |

同时确认：

- 对照与事件具有相同 entry_date、event_date、event_clock、pre1000_pop 和 low_mfe_to_t；
- 已在对照时点或之前发生 ORF 的候选被排除，later ORF 未被错误排除；
- 每个事件先对其对照等权平均，再计算事件减对照，未把笛卡尔积当成独立样本；
- 57 个 matched 事件的 control_n、对照均值和差值全部一致。

### 2.3 统计与否定方向：通过

| 统计项 | pooled | entry_date 聚簇 | 去最有利日 |
|---|---:|---:|---:|
| E1 原始主标签 | -0.000620064258 | +0.002403161717 | +0.004796501382 |
| E1 同期对照差 | +0.001722698002 | +0.005380972708 | +0.007590560095 |
| E1 低 MFE 原始主标签 | -0.001683313973 | -0.002025135000 | +0.001056135236 |
| E1 低 MFE 对照差 | +0.001077785523 | +0.001788761235 | +0.003601588212 |

E1 原始主标签单侧 `p_negative=0.681176444699`，未满足 `<=0.10`。

独立复算确认报告列出的 9 项失败闸门准确，尤其是：

1. 原始主标签 pooled 为负，但 entry_date 聚簇为正，方向不一致；
2. 对照差 pooled 和聚簇均为正，与预设负向假设相反；
3. 原始与对照差去除各自最有利 entry_date 后仍为正；
4. 低 MFE 原始聚簇虽为负，但低 MFE 对照差聚簇为正。

因此，报告的实质裁决 `TRAIN_DISCOVERY_NEGATIVE` 成立。它表示**当前冻结定义和 TRAIN 样本未支持该机制**，不表示已经数学证明 ORF 在所有市场、窗口和定义下永远无效。

## 三、唯一阻断项：严格双运行确定性失败

Kimi 在全新目录执行了 TRAIN 重放：

```text
t_io/validation/osc_orf_1_phase_a_kimi_replay_20261218/
```

未运行 `--stage validation`。

### 3.1 哈希比较

正式现场与重放现场各有 16 个文件，其中 13 个逐字节一致，以下 3 个不同：

```text
decision.md
deterministic_digest.txt
summary.json
```

正式 digest：

```text
85b0115d7f67050d80d118d7b3d75097b2d67c567ef8674b4d732b2ebaac9b4c
```

Kimi 重放 digest：

```text
cc6f7a8d3ea2a5f37ed4fb52015ead514fc06f78ac78c5ebecf401db6c44b54b
```

### 3.2 差异性质

所有标签 CSV、对照 CSV、统计 CSV、配置、输入清单、`train_decision.json`、`validation_confirmation.json` 和 `experiments.jsonl` 均逐字节一致。

差异源头仅是 `decision.md` 直接输出未统一舍入的浮点数：

- 对照差 pooled 的末位出现约 `5.6e-19` 的文本差异；
- 对照差去最有利日的末位出现约 `1.7e-18` 的文本差异。

这些末位差异不改变任何已落盘的 12 位统计值、方向、显著性或裁决，但会改变 `decision.md` 哈希，并继续传导到 digest 和 summary。因此这是**产物序列化／确定性实现问题，不是研究数值问题**；同时它仍然违反任务书的明确验收条件，不能被忽略。

现有双运行测试能通过，只证明该测试自己的两次新进程相互一致，不能替代“正式归档现场对全新独立重放”的一致性验收。

## 四、隔离、边界和测试

以下项目均通过：

- E2／E3／VALIDATION 行均为未计算状态；
- E2／E3 没有对照 memberships、对照差或统计进入 TRAIN；
- `validation_status=NOT_RUN_TRAIN_NO_NOMINATION`；
- `validation_executed=false`；
- 未生成 `train_freeze.json`；
- 507 项输入中未发现禁止收益输入；
- 未计算退出收益、费用、MDD 或真实持仓配对；
- `performance_executed=false`、`performance=null`；
- `phase_b_authorized=false`、`phase_b_executed=false`。

Kimi 实跑结果：

```text
阶段 A 专项测试：17／17 通过
阶段 0 数据审计专项测试：14／14 通过
快速架构守卫：83／83 通过，基线外新增失败 0
```

## 五、返修范围：只允许确定性修复

DeepSeek 下一轮只需完成以下工作：

1. 保留当前冻结输入、事件、标签、对照、统计公式、闸门和否定裁决，全部不得改变；
2. 让 `decision.md` 与其他机器产物使用同一套固定舍入／序列化口径，并检查求和及遍历顺序，消除跨进程浮点文本漂移；
3. 增加“正式归档现场对全新独立进程重放”的逐文件 SHA256 回归，而不只比较同一次测试内的新生目录；
4. 保留原正式现场作为审计证据，提交修复后的新 TRAIN 现场及两次独立重放产物；
5. 修复后仍须满足 `TRAIN_DISCOVERY_NEGATIVE`、9 项原失败闸门及全部统计不变；
6. 不得借返修运行 VALIDATION 或阶段 B，不得调整任何研究口径。

Kimi 复核时先检查全部 16 个文件及 digest 是否逐字节一致，再确认统计未漂移。满足后才可把形式裁决改为：

```text
ACCEPT_TRAIN_DISCOVERY_NEGATIVE
```

即便完成该修复，含义也只是“正式接受本轮否定结论并停止当前路线”，不是“策略通过验证”。

## 六、当前可执行结论

- **研究层面：**当前 ORF 路线在 TRAIN 未获支持，不应继续 VALIDATION，不应上线。
- **工程层面：**先修复非确定性的 Markdown 浮点序列化，完成严格双运行验收。
- **生产层面：**无任何变更授权，现有模拟盘和生产交易链保持不动。
