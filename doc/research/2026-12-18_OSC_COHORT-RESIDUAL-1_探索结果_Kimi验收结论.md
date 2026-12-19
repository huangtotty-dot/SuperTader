# 2026-12-18 OSC COHORT-RESIDUAL-1：Kimi 独立验收结论

> 被验报告：`doc/research/2026-12-18_OSC_COHORT-RESIDUAL-1_探索结果.md`  
> 验收性质：独立数据与停止规则验收，不是独立样本外，不是生产或实盘放行。  
> 独立验收脚本：`scripts/experiment/verify_osc_cohort_residual_1_acceptance.py`  
> 机器验收结果：`t_io/validation/osc_cohort_residual_1_acceptance_kimi/acceptance_summary.json`

## 一、总裁决

**`ACCEPT_BLOCKED_DATA`：接受本轮数据阻断及停止处置。机制状态为 `NOT_TESTED`，不是机制有效，也不是机制已经被收益证伪。**

- G0-A 定义层新奇性通过可接受；
- G0-B 数据合法性及覆盖失败真实成立；
- G0-C 与收益未运行符合任务书；
- 不授权正式 challenger，不授权生产、模拟盘或实盘变更。

本轮不允许通过降低 peer 数量、缩减缺失分母、放宽参考价容差、借其他日期或板块成员来救助样本，也不允许补跑收益后再决定采用哪种数据口径。

## 二、独立复核方法与结果

验收程序没有导入被验 replay 或核心模块，直接读取 44 份冻结 qualified pool、`candidate_panel.csv`、共同 fresh 42 键、统一 5 分钟 overlay 和提交产物，独立重建 cohort 并逐笔扫描必要数据。

| 核对项 | 独立复核结果 | 与报告是否一致 |
|---|---:|---|
| 冻结 qualified pool | 44 文件、1,173 行 | 一致 |
| candidate panel 与 qualified pool 的 `date × code` | 1,173／1,173 完全匹配 | 一致 |
| 共同 fresh 持仓 | 42 个唯一键 | 一致 |
| `cohort_members.csv` | 1,874 行＝42 self＋1,832 peer | 一致 |
| 去重 peer 代码 | 754 只 | 一致 |
| 每持仓 cohort 与当日冻结池 | 42／42 完全一致，self 均剔除 | 一致 |
| peer≥4 的合法 cohort | 31／42 | 一致 |
| peer<4 的小 cohort | **11 笔，7 个入场日** | 一致 |
| 缺失 peer 成员 | 0 | 一致 |
| 缺必要棒（46 时钟＋15:00） | **24 根** | 一致 |
| 重复棒／非法棒／缺 15:00 尾棒 | 0／0／0 | 一致 |
| 参考价与入场日 overlay 10:00 close 冲突 | **797 个 peer 实例，35 个持仓** | 一致 |
| G0-B 有效持仓 | **0／42** | 一致 |

小 cohort 的 7 个日期独立重算为：2026-10-26、11-04、11-11、11-13、11-19、11-25、12-04。

参考价冲突按任务书及提交口径独立计算：`abs(overlay_10:00_close − reference) > max(0.01, 0.001 × abs(reference))`。这里没有把该条件改宽，也没有用事后价格替换冻结参考价。

### 关于公司行动／价格基跳变

本次独立程序没有重算报告中 2 个持仓的公司行动／价格基跳变标记，因此该项保留为“报告披露、未独立重算”。这不影响裁决：**11 笔小 cohort 与 24 根必要棒缺失已经分别且共同足以使 G0-B 失败**，最终结论不依赖这两个跳变标记。

## 三、哈希、停止规则与空产物

- 独立重算配置哈希为 `909f9ff749689280c6e5cae7f0797ffbc21c76e6557647dd546f9eb875e3befd`。
- 独立核验 input manifest 中 59 个实际文件路径的 SHA256，全部一致。
- qualified pool manifest 独立重算为 `44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828`。
- `summary.json` 为 `BLOCKED_DATA`、`performance_executed=false`、`performance=null`。
- `signals.csv`、`pairs.csv`、`exit_audit.csv`、`ablation_pairs.csv` 均为 0 数据行。
- G0-C 为 `NOT_RUN_G0B_FAILED`；没有收益、成本、MDD、消融或晋级结果可验收。
- `formal_challenger_authorized=false`，`production_change_authorized=false`。

独立重放再次得到同一阻断状态，确定性摘要与原件完全一致：

`8f634e67f4027bcd3dfbb88ae05aaa5286bd9416e7d652a30a91c401040821b1`

## 四、实跑验证

- 独立验收脚本：全部断言通过，机器裁决 `ACCEPT_BLOCKED_DATA`。
- 专项及相邻模块测试：23／23 通过。
- 快速架构守卫：83／83 通过，基线外新增失败 0。
- 独立重放：`BLOCKED_DATA`、小 cohort 11、参考价冲突持仓 35、公司行动标记持仓 2、未运行收益，与提交结果一致。

测试通过只证明实现、停止行为及架构守卫符合断言，不构成机制有效性证据。

## 五、处置决定

1. 本轮作为“数据阻断的探索记录”封存，不进入 challenger，不上线。
2. 只有按原冻结定义补齐合法 cohort 与必要分钟覆盖，才可原样复验；不得借修数据调整阈值或样本。
3. 不再为这条路径反复补拉近似板块名单，也不继续消耗收益试跑。
4. 新卖出研究转向不依赖缺失历史 PIT 板块成员的**个股攻击延续／转弱状态**，另立 `OSC_ATTACK-STATE-1` 任务书；它不是对本轮 C1 的放行或调参。

本次仅新增独立验收脚本、验收机器产物和本文档，未修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存，未运行 `MODE_LIVE`，未做真实或模拟盘委托，未提交 Git。
