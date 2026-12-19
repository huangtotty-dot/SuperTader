# OSC HIST-REPLAY-1：扩展预注册与数据预审任务书（交 DeepSeek）

> 冻结日期：2026-12-18  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 版本：`osc-hist-replay-1-extension-audit-v1`  
> 定位：**候选 1 的第一阶段——只审扩展数据来源、冻结样本选择算法，不计算新增样本收益，不自行启动正式扩样。**  
> ORF 及其他新机制：本任务不启动。

---

## 一、任务目标与唯一交付状态

005 已被 Kimi 接受为初步扩展基线，但经济状态仍是：

```text
INCONCLUSIVE_EXTEND_HISTORY
```

当前样本：17 个配对入场日，asc 38 笔／desc 37 笔闭合往返；G1 仍要求至少 20 个两臂完整闭合入场日且每臂至少 40 笔。

本任务只完成：

1. 盘点主样本区间之外的合法 archived decision 来源；
2. 在不计算新增样本收益的前提下，形成扩展日期候选及排除原因；
3. 冻结扩展样本的选择算法、时间块和后续运行边界；
4. 交 Kimi 审核具体日期清单。

本任务结束时只能是以下之一：

```text
READY_FOR_KIMI_DATE_FREEZE
EXTENSION_SOURCE_NOT_FOUND
BLOCKED_DATA
FAIL_IMPLEMENTATION
```

**不得输出 `REJECT_HISTORICAL`、`HISTORICAL_PASS_TO_PAPER` 或新增样本的经济方向。**

---

## 二、必须先读的冻结文件

1. `doc/research/2026-12-18_OSC研究方向组合审查.md`
2. `doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测预注册.md`
3. `doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测结果_Kimi第三轮验收结论.md`
4. `doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测结果.md`
5. `t_io/validation/osc_hist_replay1/hist1_20261218_005/summary.json`
6. `t_io/validation/osc_hist_replay1/hist1_20261218_005/run_manifest.json`

005 是只读基线现场。不得覆盖或修改 001～005 及任何 Kimi 复算目录。

---

## 三、两阶段硬隔离

### 阶段 A：本任务唯一授权阶段——来源审计

允许：

- 读取文件元数据、历史 archived prescreen／decision、必要的输入完整性信息；
- 只读检查 Git 历史中的同路径文件；
- 重建候选池并核对漏斗、字段和 PIT 时点；
- 标记开放右删失和必要数据缺失；
- 输出日期候选清单，不计算收益。

禁止：

- 对新增日期生成两臂 trades、net return、equity、MDD、Δ、t 或成本后收益；
- 根据新增日期的收益、pop、股票涨跌或两臂差异选择日期；
- 直接运行现有 replay 到新增日期后再补写预注册；
- 修改 005 的 core／replay 来“顺便支持扩展”；
- 把 reconstructed pool 拼入主统计；
- 自行批准阶段 B。

### 阶段 B：正式扩样——当前未授权

只有 Kimi 根据阶段 A 产物另写“日期冻结与运行授权”后才能执行。授权文件必须明确：

- 精确新增日期集合；
- simulation_time；
- 新 run_id；
- 输入源及哈希；
- 合并样本的时间块；
- 是否满足运行 G1 最终裁决的数据条件。

没有该授权文件，阶段 A 完成后立即停止。

---

## 四、基线与不可变规则

### 4.1 原样本边界不变

```text
原主区间：2026-10-19 ～ 2026-12-17
```

原时间块保持：

| 时间块 | 日期范围 | 处置 |
|---|---|---|
| S1 | 2026-10-19～2026-11-13 | 不重写、不移动 |
| S2 | 2026-11-16～2026-11-27 | 不重写、不移动 |
| S3 | 2026-11-30～2026-12-17 | 不重写、不移动 |

新增扩展块预命名为：

| 扩展块 | 日期范围 | 用途 |
|---|---|---|
| B0 | 所有经批准且早于 2026-10-19 的日期 | 更早历史扩展，单独披露 |
| S4 | 所有经批准且晚于 2026-12-17 的日期 | 后向自然新增样本，单独披露 |

B0／S4 不得并入 S1 来改变原块结果。最终合并样本必须同时报告“原 005 结果不变”“新增块结果”“合并结果”。B0／S4 不替代原 G3 对 S1／S2／S3 的时间块要求。

### 4.2 策略与组合规则不变

- 两臂仅为 `gap_ascending` 与 `gap_descending`；
- 同一完整 `reason=ok` 池；
- `top_n=4`、`min_gap=0`；
- 主研究 `temp=40`；
- 每 cohort 起始现金 400000 元，单票预算及整手规则沿用原预注册；
- 买卖费用、10／20bp 情景、T+1、D+1 E1、14:50 到期、止损及成交约束不变；
- archived decision 主口径与统一 Tushare 10:00 close 敏感性双轨不变；
- G1／G2／G3／G4 阈值不变；
- MDD 必须把 400000 元期初现金放在权益路径起点；
- 缺数不得当 hold 或零收益，开放样本不得当闭合亏损。

### 4.3 005 代码身份基线

阶段 A 开始时核对并记录当前哈希；若与下列 005 基线不同，只报告差异，不得自行视为同一代码：

| 文件 | 005 SHA256 |
|---|---|
| `core/osc_hist_replay1.py` | `261e7489ad8fecdd920b6e13f7ca609ca683c9fcc35afdb0c2e4ab08affa1653` |
| `scripts/experiment/osc_hist_replay1_20261217.py` | `626b23cc9a0f91943acd136f21be4ed55eac3004876a3309450dca187a96d7f6` |
| `scripts/experiment/osc_hist_replay1_gm_check_20261217.py` | `a82f500c…e59f`（须从 005 manifest 取完整值） |
| `core/osc_gap_pit1_close.py` | `0b9b2707f694e0771093363e9f150ddd8604ee6be5d8a380ad5f7af02d81f58a` |
| `scripts/experiment/gap_range_ordering_w50.py` | `bbf36636c6d3ab126215abbf0a01ae4c01dc9c390b6f4e3e5f441bd98c90e046` |

原预注册 SHA256：

`ed7736139ba87c34100406efb639de0b72063fc4da730ee9c61f461a9fa03c9a`

---

## 五、来源预审范围与资格

### 5.1 当前已知事实

当前 `t_io/state/weak_strong_book/` 可见：

- prescreen 最早为 **2026-10-19**；
- 没有现成早于 2026-10-19 的本地 prescreen；
- 已存在 2026-12-18 的新文件，但其是否满足完整闭合与主通道要求必须审计，不能默认计入。

“扩展更早历史”是研究方向，不是数据已经存在的声明。

### 5.2 允许盘点的来源

按优先级逐类盘点：

1. **当前工作区内已有归档**：主区间外的 prescreen／decision；
2. **当前仓库 Git 历史**：同路径已删除或更早版本的 archived decision，只允许 read-only 查询，不 checkout、reset、rebase 或提交；
3. **工作区内其他不可变备份**：只有具备完整字段、事件时点和可验证 provenance 时才可列入候选；
4. **owner 后续提供的外部档案**：先复制到本任务独立来源目录再审计，不直接读取或修改工作区外文件。

不得搜索或依赖无法说明来源、生成时点和完整链路的“相似文件”。

### 5.3 主通道单日候选资格

每个日期必须同时满足：

1. 存在合格 archived prescreen／decision，日期、universe、generated_at 相互一致；
2. generated_at 与盘前／10:00 决策时点相容，不使用未来生成文件冒充当时留痕；
3. 包含完整漏斗、全部已评估股票及必要 `low／close／vwap／prev_close／ma20／gates／reason`；
4. 可以从全部评估记录重建完整 `reason=ok` 池，而不是从 picks／spares 反推；
5. 文件来源、实际路径、字节数和 SHA256 可固定；
6. Git 恢复文件必须记录 commit、原路径、blob／内容哈希和恢复方式；commit 时间只能证明归档，不得冒充事件时间；
7. 必要入场与退出数据的状态可以标记为 complete／insufficient／open_censored，但阶段 A 不计算收益；
8. 排除只依赖数据质量，不依赖股票、gap 方向或后续表现。

任一不满足则不得进入主通道候选，但必须保留排除记录。

### 5.4 reconstructed pool 的边界

缺 archived decision 的日期可单独登记为 `reconstructed_pool_candidate`，但：

- 不进入本任务的 G1 主样本候选计数；
- 不与 archived decision 主结果拼接；
- 不用当前生产参数或当前 watchlist 倒填历史；
- 是否另开 reconstructed 研究由 Kimi 后续决定，本任务不执行。

---

## 六、日期选择算法：先冻结，禁止看收益后挑选

阶段 A 只能按以下算法生成候选：

1. 原 005 的 17 个 eligible 配对日原样保留，不重算、不替换；
2. 对主区间外所有可发现日期逐一审计，不只挑“看起来数据好”的日期；
3. 所有满足第五节日志资格的日期进入 `proposed_main_dates`，按日期升序排列；
4. B0 优先用于更早历史扩展；S4 只纳入在预定 simulation_time 前已自然形成且闭合状态可审计的日期；
5. 开放右删失保留为 `open_censored`，不得假装闭合，也不得用 0 收益补齐；
6. 一旦 Kimi 批准日期清单，正式运行必须包含清单内全部日期；不得在运行后删除亏损日、零交易日或不利股票；
7. 若合并后仍未达到 G1，继续 `INCONCLUSIVE_EXTEND_HISTORY`，不得降低门槛；
8. 若根本无合法新增来源，输出 `EXTENSION_SOURCE_NOT_FOUND`，不是策略判负。

**不得把“达到 20 日”理解为可以只挑足够的三天；阶段 A 必须披露全部合格候选，由 Kimi 在收益运行前一次性冻结。**

---

## 七、阶段 A 实施要求

### 7.1 输出目录

只写新的独立目录：

```text
t_io/validation/osc_hist_replay1_extension_audit/<audit_id>/
```

禁止写入 `hist1_20261218_001～005`，禁止覆盖已有审计目录。

如需新增实现，仅允许：

```text
scripts/experiment/osc_hist_replay1_extension_audit_20261218.py
tests/phase3/test_osc_hist_replay1_extension_audit.py
```

阶段 A 不修改 `core/osc_hist_replay1.py`、现有 replay、生产 decision、排序、退出、账本或委托链。

### 7.2 必需产物

至少输出：

- `source_inventory.csv`：逐来源路径、来源族、事件日期、generated_at、provenance、字节数、SHA256；
- `extension_date_audit.csv`：逐日期候选资格、来源、B0／S4、完整池审计、数据状态、排除原因；
- `recovered_source_manifest.json`：如有 Git／备份恢复，记录 commit、blob、原路径和恢复哈希；
- `qualified_pool/{date}.csv`：只对候选日重建完整池，不含收益；
- `exclusions.csv`：全部排除记录；
- `proposed_date_freeze.json`：全部合格候选、原 17 日、预计合并日数，不得含收益；
- `data_audit_summary.json`：来源数、候选数、各类排除数、开放删失数；
- `summary.json`：阶段 A 状态、代码和输入哈希、`performance_executed=false`、`performance=null`；
- `decision.md`：只写来源与数据裁决，不写经济方向；
- `deterministic_digest.txt`：对阶段 A 核心产物做双进程一致性核对。

`proposed_date_freeze.json` 不得包含 `net_return`、`mean_delta`、`paired_t`、`MDD`、pop 收益或任何两臂绩效字段。

### 7.3 最少测试

1. 当前目录没有更早文件时不得虚构 B0；
2. Git 恢复必须保留 commit／原路径／哈希，缺 provenance 不合格；
3. 只有 picks／spares、没有完整股票评估集合时不得重建主池；
4. generated_at 晚于合法决策时点或日期不一致时 fail-closed；
5. reconstructed pool 不进入主 G1 候选；
6. 开放右删失不写 0 收益、不进入闭合候选；
7. 全部合格日期按时间进入候选，不按代码、gap 或收益筛选；
8. 原 005 文件及哈希不被修改；
9. 两次全新进程来源审计产物和 digest 一致；
10. 阶段 A 不生成 trades／equity／绩效文件。

完成后实跑：

```bash
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_hist_replay1_extension_audit -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_hist_replay1 -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_gap_pit1_close tests.phase3.test_osc_gap_pit1_gm_adapter -v
python scripts/run_regression.py --fast
```

按实际数量报告，不得沿用旧测试数冒充本轮结果。

---

## 八、阶段 A 状态判定

### `READY_FOR_KIMI_DATE_FREEZE`

至少一个新增日期满足主通道候选资格，且全部来源、排除、哈希、候选池和测试产物完整。完成后停止，等待 Kimi 冻结精确运行日期。

### `EXTENSION_SOURCE_NOT_FOUND`

已完成当前工作区及可用 Git 历史的合规盘点，但没有任何主区间外新增主通道候选。必须列出盘点范围和空结果，不得转而降低资格或运行 reconstructed pool 补数。

### `BLOCKED_DATA`

存在潜在来源，但 provenance、PIT、完整池或必要数据问题使候选资格无法判定。列明缺口，不计算收益。

### `FAIL_IMPLEMENTATION`

出现不确定重放、哈希未固定、原 005 被改动、绕过收益隔离或测试失败等实现问题。

---

## 九、后续阶段 B 的预注册约束（现在不执行）

Kimi 批准日期后，正式扩样必须：

1. 使用新 run_id，保留 005 与本审计现场；
2. 先证明原 17 日核心结果与 005 一致，再合并批准的新日期；
3. 原 S1／S2／S3、新 B0／S4、合并样本分别落盘；
4. 保留主口径和统一 Tushare 敏感性全部逐笔／逐日明细；
5. 达到 G1 后一次性应用原 G2；任一核心条件失败即 `REJECT_HISTORICAL`，不调 top_n、min_gap、temp 或退出参数；
6. 只有经济闸全部通过才检查 G3；GM 非 complete、unexplained、公司行动非 verified、价格源未确认均继续阻断 paper；
7. 历史通过也不等于独立前向、生产或实盘放行。

现有 replay 没有扩展日期 CLI 入口。不得在未获阶段 B 授权时自行修改该入口或运行新增日期。

---

## 十、安全边界与最终报告

禁止：

- 修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；
- 运行 `MODE_LIVE`，进行真实或模拟盘委托；
- Git 提交、checkout、reset、rebase 或清理他人修改；
- 启动 ORF、板块、ATTACK、REPAIR 或其他新机制研究；
- 在阶段 A 输出新增样本收益或经济裁决。

最终报告依次写：

1. 一句话阶段 A 裁决；
2. 盘点范围与来源 provenance；
3. 原 005 哈希与现场保护；
4. 逐日候选、排除和开放删失；
5. 全部拟冻结日期及 B0／S4 分组；
6. 未生成绩效的证明；
7. 双运行确定性、测试和生产零变更；
8. 需要 Kimi 决定的具体日期清单。

**本任务完成标志是“可以冻结日期”，不是“已经跑完扩样”。**
