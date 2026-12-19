# OSC HIST-REPLAY-1 扩展预注册与数据预审：Kimi 验收结论

> 验收日期：2026-12-18  
> 被验报告：`doc/research/2026-12-18_OSC_HIST-REPLAY-1_扩展预注册与数据预审结果.md`  
> 正式现场：`t_io/validation/osc_hist_replay1_extension_audit/audit_20261218_001/`  
> Kimi 重放现场：`t_io/validation/osc_hist_replay1_extension_audit_kimi_replay/audit_20261218_kimi/`  
> 独立交叉验收：`t_io/validation/osc_hist_replay1_extension_audit_kimi/acceptance_summary.json`

## 一、最终裁决

```text
ACCEPT_BLOCKED_DATA
```

**接受阶段 A 的实现和 `BLOCKED_DATA` 阻断判定；当前可冻结新增日期为空，不授权阶段 B 正式扩样。**

本结论只表示：来源盘点、日期排除、开放删失和原样本保护经独立复核成立。它不表示 GAP 策略通过或失败，也没有产生任何新的收益结论。原 005 的经济状态仍是：

```text
INCONCLUSIVE_EXTEND_HISTORY
```

## 二、独立验收证据

### 2.1 双现场确定性

Kimi 使用全新输出目录重新执行阶段 A，得到：

```text
status = BLOCKED_DATA
digest = fc4a46311e798fbc701c4778043b1d7b613090e7a923bf9baf51256166092ce6
```

该摘要与正式现场完全一致；两个现场的文件集合及逐文件 SHA256 也全部一致，不存在摘要一致但核心内容不同的情况。

### 2.2 独立交叉验收

新增 `scripts/experiment/verify_osc_hist_replay1_extension_audit_acceptance.py`，不导入被验审计脚本，直接读取原始归档、正式产物和 Kimi 重放产物。

```text
检查总数：50
通过：50
失败：0
```

核对范围包括来源数量、六个扩展日期、原始 decision 字段、分钟数据、排除记录、原 17 日、005 代码与现场哈希、收益隔离及双现场一致性。

### 2.3 测试实跑

| 测试 | Kimi 实跑结果 |
|---|---:|
| 扩展预审专项 | 11／11 通过 |
| 历史重建回测专项 | 15／15 通过 |
| GAP、退出及 GM 适配相关测试 | 61／61 通过 |
| 快速架构守卫 | 83／83 通过，基线外新增失败 0 |

## 三、来源与日期复核

### 3.1 来源盘点成立

来源清单共 89 行：

- archived prescreen 45 份；
- archived decision 37 份；
- 其他引擎 trace 3 条；
- 辅助 gate sample 1 份；
- Git 历史查询、备份扫描、外部档案状态各 1 条。

主区间外共发现 6 个日期：`2026-10-12` 至 `2026-10-16`，以及 `2026-12-18`。

B0 的五个日期均没有合法 archived prescreen／decision；已盘点的 Git 历史和备份扫描也未恢复来源。因此不能虚构 B0，也不能拿其他引擎 trace 或 reconstructed pool 补入主样本。

**边界说明：**B0 空结果只覆盖任务书允许且本次已盘点的工作区、Git 历史和备份范围，不宣称全机器或外部介质绝对不存在历史档案。

### 3.2 `2026-12-18` 不能进入候选

直接读取原始 prescreen／decision 后确认：

- 盘前候选 96 只，decision 完整评估集合 96 条；
- `reason=ok` 共 15 条；
- 漏斗、板块勾稽和 PIT 时点检查通过；
- 但 15 条 ok 行全部缺少 `low／close／vwap／prev_close／ma20／gates` 六项必要字段；
- 统一 overlay 与生产 `tushare_mins` 的当日 10:00 棒均为 0／15；
- 辅助 gate sample 虽为 15／15，但任务书已禁止其替代 archived decision 主通道和统一 Tushare 来源；
- D+1 尚未形成，正确标记为 `open_censored`，没有写成闭合样本或零收益。

因此 `BLOCKED_DATA` 比 `EXTENSION_SOURCE_NOT_FOUND` 更准确：S4 存在潜在 archived 来源，但必要字段和入场数据不完整，且退出仍开放。

即使之后 D+1 自然形成，也不会自动消除字段与分钟数据缺口；必须重新预审并另获 Kimi 日期冻结与阶段 B 授权。

### 3.3 排除与冻结清单一致

19 条排除记录由 14 条 date 记录和 5 条 source 记录组成，全部只基于数据质量。冻结文件为：

```text
proposed_main_dates = []
B0_dates = []
S4_dates = []
expected_merged_days = 17
```

原 005 的 17 个配对日原样保留，没有为凑够 20 日而降低资格或挑选日期。

## 四、基线与收益隔离

- 五个 005 代码哈希及原预注册哈希均独立复核一致；
- 005 目录聚合哈希保持为 `28233ac78f64c4efdb1acaaa3ccedd384df925667a6016a636b7e825ca654ded`；
- 005 的 17 个配对日独立读取一致；
- `performance_executed=false`、`performance=null`；
- 未生成新增日期的 trades、equity、returns、MDD、Δ、t 或成本情景；
- `stage_b_authorized=false`；
- 上证指数日线和 `auto_backtrace.jsonl` 自 005 后的变化已披露为输入差异，没有冒充 005 原输入。

## 五、非阻断偏差

任务书写明 `qualified_pool/{date}.csv` 只对候选日输出，但实现也为非候选日 `2026-12-18` 写入了 15 行诊断池。这是产物命名／范围偏差。

本次不据此推翻空日期结论，因为：

1. 该日的 `main_channel_candidate=false`、`proposed_main_date=false`；
2. 新增候选计数和冻结清单仍为空；
3. 排除记录完整保留；
4. 诊断池不含收益，也未进入任何统计合并。

**该 CSV 只能视为诊断材料，不得当作已合格池或后续阶段 B 输入。**后续实现应仅在候选日输出，或改名为 `diagnostic_pool`；本偏差不要求重跑本次阶段 A。

## 六、运行授权

本轮不签发“日期冻结与运行授权”，明确禁止：

- 直接启动阶段 B 或正式扩样；
- 用 gate sample 替代主通道救回 `2026-12-18`；
- 把诊断池 CSV 拼入原 005；
- 根据后续涨跌或收益重新挑选日期；
- 将本验收解释为策略通过、策略判负或实盘放行。

下一步只允许在出现新的合法 archived 日期、补齐可验证外部档案，或原有数据条件发生实质变化后，重新运行同一阶段 A 预审。只有出现合格新增日期，才另行制定精确日期、输入哈希、`simulation_time` 和新 `run_id` 的阶段 B 授权。
