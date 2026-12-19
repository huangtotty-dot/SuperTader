# OSC_ORF-1 阶段 A 确定性修复与双运行验收——Kimi 验收结论

日期：2026-12-18  
验收对象：`doc/research/2026-12-18_OSC_ORF-1_阶段A确定性修复与双运行验收结果.md`  
前序阻断：`FAIL_IMPLEMENTATION_DETERMINISM`

## 一、最终裁决

```text
ACCEPT_TRAIN_DISCOVERY_NEGATIVE
```

**确定性修复验收通过，前序唯一阻断项关闭。**

本裁决的准确含义是：

- 正式接受“当前冻结 ORF 机制在 TRAIN 未获提名”的否定结论；
- 当前 ORF 路线本轮停止，不进入 VALIDATION，不进入阶段 B；
- 这不是策略有效、收益改善或上线授权；
- 不得通过改标签、改对照、改窗口或调参，对同一批样本继续救场。

## 二、独立验收证据

Kimi 使用修复后的代码，在全新目录再次执行 TRAIN：

```text
t_io/validation/osc_orf_1_phase_a_20261218_fixed_kimi_replay/
```

未运行 `--stage validation`，未运行阶段 B。

独立验收脚本：

```text
scripts/experiment/verify_osc_orf_1_phase_a_determinism_fix_acceptance.py
```

机器验收结果：

```text
t_io/validation/osc_orf_1_phase_a_fixed_kimi/acceptance_summary.json
```

该验收从阶段 0 正式 CSV、冻结日历和原始 5 分钟 overlay 重新构建标签、对照和统计，没有导入被验核心或被验执行脚本。

## 三、确定性闸门：通过

以下四个现场均为 16 个文件，逐文件 SHA256 完全一致：

| 现场 | 文件数 | digest |
|---|---:|---|
| 修复后正式 TRAIN 现场 | 16 | `850cc0a2429f8364a297d213f1db7f16287542d84254de34d66838ea8cd5cfc6` |
| DeepSeek replay1 | 16 | 同上 |
| DeepSeek replay2 | 16 | 同上 |
| Kimi 独立重放 | 16 | 同上 |

Kimi 独立重放与修复后正式现场没有任何差异文件，严格双运行及跨归档重放要求均已满足。

## 四、研究口径和统计零漂移：通过

### 4.1 原现场保留

原正式现场未被覆盖，digest 仍为：

```text
85b0115d7f67050d80d118d7b3d75097b2d67c567ef8674b4d732b2ebaac9b4c
```

原 `train_decision.json` 哈希也保持不变。

### 4.2 原现场与修复现场的差异范围

差异严格限于以下 4 个文件：

```text
decision.md
deterministic_digest.txt
input_manifest.json
summary.json
```

其中：

- `decision.md` 仅改为固定 12 位数字文本及固定失败闸门排序；
- `input_manifest.json` 除阶段 A 代码身份外，其余内容完全一致；
- `summary.json` 除代码哈希、产物哈希和 digest 外，其余内容完全一致；
- `deterministic_digest.txt` 因上述合法变化而更新。

以下 12 个研究产物与原现场逐字节一致：

```text
orf_event_labels.csv
control_members.csv
matched_event_controls.csv
label_coverage.csv
daily_statistics.csv
block_statistics.csv
subgroup_statistics.csv
feature_label_causality_audit.csv
config.json
train_decision.json
validation_confirmation.json
experiments.jsonl
```

阶段 0 核心 `core/osc_orf_1.py` 哈希未变；当前代码文件与修复现场 manifest 中的 SHA256 全部一致。

### 4.3 原始数据独立复算

独立重建结果继续满足：

- 174 个事件标签完整保留，165 条完整、9 条同日标签不足；
- E1 60 个完整标签事件中 57 个 matched、3 个 unmatched；
- 2763 条对照 memberships、131 个唯一对照、最大复用 38 次；
- 标签、对照键、对照均值、事件减对照及主要统计全部一致；
- 原 9 项失败闸门不变；
- `TRAIN_DISCOVERY_NEGATIVE` 不变。

关键统计保持为：

| 统计项 | pooled | entry_date 聚簇 | 去最有利日 |
|---|---:|---:|---:|
| E1 原始主标签 | -0.000620064258 | +0.002403161717 | +0.004796501382 |
| E1 同期对照差 | +0.001722698002 | +0.005380972708 | +0.007590560095 |
| E1 低 MFE 原始聚簇 | — | -0.002025135000 | — |
| E1 低 MFE 对照差聚簇 | — | +0.001788761235 | — |

因此，本次修复只消除了浮点文本及求和顺序的非确定性，没有改变研究方向或裁决。

## 五、隔离与边界：通过

- `validation_status=NOT_RUN_TRAIN_NO_NOMINATION`；
- E2／E3／VALIDATION 未进入 TRAIN 对照或统计；
- 四个修复后现场均未生成 `train_freeze.json`；
- 未运行 VALIDATION 或阶段 B；
- 未计算退出绩效、费用、MDD 或真实持仓配对；
- 507 项输入中未发现禁止收益输入；
- `performance_executed=false`、`performance=null`；
- `phase_b_authorized=false`、`phase_b_executed=false`；
- 本轮验收未修改生产策略、卖点、参数或交易链。

## 六、测试实跑

Kimi 独立实跑结果：

```text
阶段 A 专项测试：18／18 通过
阶段 0 数据审计专项测试：14／14 通过
快速架构守卫：83／83 通过，基线外新增失败 0
```

新增 `test_18_archived_fixed_site_matches_fresh_process_file_sha256` 已覆盖“归档修复现场对全新进程逐文件 SHA256 比较”，不再只比较同一测试内的新目录。

## 七、执行结论

1. 前序 `FAIL_IMPLEMENTATION_DETERMINISM` 正式关闭。
2. 本轮最终结论为 `ACCEPT_TRAIN_DISCOVERY_NEGATIVE`。
3. 当前冻结 ORF 路线停止，不进入 VALIDATION／阶段 B，不上线。
4. 模拟盘是否继续运行不受本次研究验收影响；本次没有给予任何生产变更授权。
5. 后续若再次研究 ORF，必须提出真正不同的新机制或新增前向证据，并重新预注册，不能借本次确定性修复重跑同一假设。
