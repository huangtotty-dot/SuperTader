# OSC_INTRADAY-RESIDUAL-1 探索结果：Kimi 独立验收结论

- 验收日期：2026-12-18
- 被验报告：`2026-12-18_OSC_INTRADAY-RESIDUAL-1_探索结果.md`
- 验收裁决：**ACCEPT_BLOCKED_DATA（接受数据阻断及停止处置）**
- 机制有效性：**尚未验证**
- 正式 challenger：**不授权**
- 生产／模拟盘／实盘变更：**不授权**

## 一、结论

DeepSeek 本轮遵守了预注册停止规则：G0-A 仅在规则定义层面通过，但 G0-B 的完整 PIT 板块成员与统一分钟覆盖要求失败，因此在 J1 收益重放前停止。报告的 `BLOCKED_DATA` 真实成立，不是策略已经被历史收益证伪，也不是机制已经有效。

本轮没有产生可用于判断收益改善的信号、成交配对或绩效结果，H1“盘中板块退潮 × 个股冲高回撤具有费后增量”仍未回答。

## 二、独立数据复核

独立验收程序未导入被验 replay，直接读取共同样本、历史板块快照、统一研究 overlay 与提交产物，23 项交叉检查全部通过：

| 核对项 | 独立复核结果 |
|---|---:|
| 共同 fresh 样本 | 42 笔，42 个唯一键 |
| `invalid_samples.csv` 与共同样本键 | 42／42 一一对应 |
| 入场日板块条目可找到 | 41／42 |
| 入场日完整成员名单 | **0／42** |
| 子段名单及数量完整 | **0／42** |
| D+1～D+5 可冻结的完整成员窗口 | **0／42** |
| G0-B 有效样本 | **0／42** |
| 部分列出成员去重并集 | 1,188 只 |
| 上述成员与统一 overlay 的交集 | 437 只（36.8%） |
| 统一 overlay 文件 | 922 只候选代码，不等于完整板块成员 |

完整性由板块 `股票数`、`细分数量`、`细分明细／个股` 的行数、去重代码数和子段股票数独立重算。入场日完整名单是冻结窗口的必要条件，因此完整名单为 0／42 已足以确认 G0-B 失败；没有通过缩减分母、缺失填 0 或当前分类回填继续计算。

全部实际输入文件哈希与 `input_manifest.json` 一致，配置哈希及冻结参数一致；独立重放的确定性摘要与提交产物相同：

`ebb24c77804c187f2c9a331d0e30080529ad5cd7b20261a2eb44da1b7858d211`

## 三、停止规则与空产物核验

- `summary.json`：`status=BLOCKED_DATA`、`performance_executed=false`、`performance=null`。
- `signals.csv`、`pairs.csv`、`exit_audit.csv`、`ablation_pairs.csv`：均只有表头，数据行均为 0。
- 未评价收益、t 值、MDD、成本敏感性或消融闸门。
- `formal_challenger_authorized=false`，`production_change_authorized=false`。
- G0-A 的 `PASS_DEFINITION_DISTINCT` 只说明 J1 与旧 EOD R3／P2／V6／BE1 在定义和信息时点上不同；由于没有生成 J1 事件，不能据此声称事件级新增退出或机制有效。

## 四、实跑验证

- 专项测试：11／11 通过。
- 快速架构守卫回归：83／83 通过，基线外新增失败 0。
- 独立重放：再次得到 `BLOCKED_DATA`、41／42 板块条目、0／42 完整成员、0／42 冻结窗口、未运行收益。
- 独立验收程序：23／23 项检查通过。

## 五、后续唯一合规路径

只有取得**可追溯的逐日完整 PIT 板块成员名单**，并为入场日冻结成员补齐统一 5 分钟 OHLCV 后，才能按同一冻结定义重新执行 G0-B。不得借补数据之名调整 J1 阈值、改用当前板块分类、缩减成员分母或先运行收益再补审计。

在 G0-B 真正通过之前，本轮只允许保留为“数据阻断的探索记录”，不得晋级、上线或作为卖出收益改善证据。

## 六、验收留痕

- 独立验收脚本：`scripts/experiment/verify_osc_intraday_residual_1_acceptance.py`
- 独立重放目录：`t_io/validation/osc_intraday_residual_1_20261218_kimi_replay/`
- 机器验收结果：`t_io/validation/osc_intraday_residual_1_20261218_kimi_replay/kimi_independent_acceptance.json`

本次仅新增研究验收脚本、独立重放产物与本验收文档，未修改生产策略、参数、买卖点、通知链、账本或委托链。
