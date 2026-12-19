# OSC HIST-REPLAY-1 · 扩展预注册与数据预审结果（阶段 A）

> 任务版本：`osc-hist-replay-1-extension-audit-v1`  
> 审计编号：`audit_20261218_001`  
> 输出现场：`t_io/validation/osc_hist_replay1_extension_audit/audit_20261218_001/`  
> 边界：阶段 A 只做来源与数据裁决；未计算任何新增样本收益，未启动阶段 B，未修改生产与 005 现场。

## 一、阶段 A 裁决

**阶段 A 裁决：`BLOCKED_DATA`。** 主区间前（B0）没有合法 archived prescreen／decision，主区间后（S4）唯一潜在来源 `2026-12-18` 虽具备归档 prescreen／decision，但必需字段、入场分钟数据与 D+1 闭合状态均未满足主通道候选资格，因此当前没有任何可进入 `proposed_main_dates` 的新增日期，等待 Kimi 作数据缺口与日期处置决定。

## 二、盘点范围与来源 provenance

- 盘点当前工作区 `t_io/state/weak_strong_book/`、`t_io/traces/`、`t_io/validation/gate_samples/`，只读查询 Git 历史，扫描 `t_io/state/snapshots/`、`t_io/.archive_state/`、`backup/`、`doc/review/`，并记录 owner 外部档案未提供。
- `source_inventory.csv` 共 **89 行**：`workspace_archived_prescreen` 45、`workspace_archived_decision` 37、`workspace_other_engine_trace` 3、`workspace_gate_sample_auxiliary` 1、`git_history_query` 1、`backup_snapshot_scan` 1、`owner_external_archive` 1。
- 主区间外（`< 2026-10-19` 或 `> 2026-12-17`）发现日期 6 个：`2026-10-12`、`2026-10-13`、`2026-10-14`、`2026-10-15`、`2026-10-16`、`2026-12-18`。
- **B0（早于 2026-10-19）**：工作区无任何 archived prescreen／decision（早期仅有 day_state、执行留痕及 10-14／15／16 的 swing engine `decision_trace`）；Git 历史查询命中 **0** 条（`t_io/*` 被忽略，tracked 仅 `RECONCILE_2026-10-15.md`、`positions.json`）；备份／快照扫描主区间外 archived decision 命中 **0**；没有 owner 外部档案。早期 `decision_trace_*.jsonl` 字段为 `scan_time/code/price/vwap/rsi/decision/...`，属于另一引擎且缺 OSC prescreen／decision 全池，已作为不兼容来源排除。
- **S4（晚于 2026-12-17）**：仅有 `2026-12-18` 的 `prescreen_2026-12-18.json`、`decision_2026-12-18.json`（另有 `gate_samples/2026-12-18.json` 辅助 GM bars，及 swing engine trace；未作为主通道 decision 来源）。文件路径、字节数与 SHA256 均已固定在 `source_inventory.csv`。
- `recovered_source_manifest.json` 记录 Git／备份查询结果；本轮无恢复来源（`recovered_sources=[]`）。任何未来恢复仍须带 commit、原路径、blob／内容哈希和恢复方式。

## 三、原 005 哈希与现场保护

阶段 A 开始与结束时核对，全部一致：

| 文件／对象 | 当前 SHA256 | 与 005 基线 |
|---|---|---|
| `core/osc_hist_replay1.py` | `261e7489ad8fecdd920b6e13f7ca609ca683c9fcc35afdb0c2e4ab08affa1653` | 一致 |
| `scripts/experiment/osc_hist_replay1_20261217.py` | `626b23cc9a0f91943acd136f21be4ed55eac3004876a3309450dca187a96d7f6` | 一致 |
| `scripts/experiment/osc_hist_replay1_gm_check_20261217.py` | `a82f500c67113db3cba8768757c5346346e231cbe17357c0b4ea8d2ed3dce59f` | 一致 |
| `core/osc_gap_pit1_close.py` | `0b9b2707f694e0771093363e9f150ddd8604ee6be5d8a380ad5f7af02d81f58a` | 一致 |
| `scripts/experiment/gap_range_ordering_w50.py` | `bbf36636c6d3ab126215abbf0a01ae4c01dc9c390b6f4e3e5f441bd98c90e046` | 一致 |
| 原预注册文档 | `ed7736139ba87c34100406efb639de0b72063fc4da730ee9c61f461a9fa03c9a` | 一致 |

- `hist1_20261218_005/` 全目录聚合哈希前后均为 `28233ac78f64c4efdb1acaaa3ccedd384df925667a6016a636b7e825ca654ded`，`baseline_dir_unchanged=true`；17 个 paired dates 与基线 CSV 完全一致。
- `run_manifest.json` 中两项非代码输入当前哈希与 005 清单不同，仅记录差异、不修改也不重定义代码身份：
  - `t_io/cache/daily_kline/index_sh000001.json`：005=`b2e35860...`，当前=`e0831686...`；
  - `t_io/logs/auto_backtrace.jsonl`：005=`f504a043...`，当前=`2aff7940...`。
- 本轮只新增允许的两个实现文件和指定审计输出目录；未改动 core／replay／005／Kimi 复算目录／生产文件。

## 四、逐日候选、排除与开放删失

`extension_date_audit.csv` 共 6 个主区间外日期；`exclusions.csv` 共 19 条记录（date 14、source 5）。

| 日期 | 块 | 归档 prescreen／decision | 审计结果 |
|---|---|---|---|
| `2026-10-12` | B0 | 否／否 | 仅 day_state 等执行留痕；排除 `archive_decision_missing`、`prescreen_missing`，不入候选 |
| `2026-10-13` | B0 | 否／否 | 同上；不入候选 |
| `2026-10-14` | B0 | 否／否 | 同上；另 `decision_trace` 为其他引擎不兼容来源，排除 |
| `2026-10-15` | B0 | 否／否 | 同上；另 `decision_trace` 不兼容，排除 |
| `2026-10-16` | B0 | 否／否 | 同上；另 `decision_trace` 不兼容，排除 |
| `2026-12-18` | S4 | 是／是 | **未达主通道候选资格，状态阻塞**；详见下 |

`2026-12-18` 详细审计：

- `prescreen.generated_at=2026-12-18 09:49:40`、`decision.generated_at=2026-12-18 10:00:06`，日期均一致，universe=`full_market`，PIT 时点相容；`funnel_reconciled=true`、`board_reconciliation_ok=true`（96 只评估股票集合直接相等）。
- 从 decision 全部 `stocks` 的 `reason=ok` 行可重建 15 只池（不是从 picks／spares 反推；picks=4、spares=11，池文件 `qualified_pool/2026-12-18.csv` 共 15 行、无收益列）。
- **字段缺口**：15 条 `reason=ok` 行均缺 `low`、`close`、`vwap`、`prev_close`、`ma20`、`gates`（各 15／15；61 条失败行字段完整）；不满足 5.3(3) 的必要字段要求，因此 `required_fields_complete=false`、`main_channel_candidate=false`，并按数据质量规则记录排除 `evaluated_stocks_missing_required_fields`、`ok_rows_missing_required_decision_fields`。
- **入场数据**：统一修复 overlay `t_io/validation/osc_entry_quality_repair_20261218/minutes/` 中 15 只合格股票 10:00 5 分钟 bar **0／15**；生产 `t_io/cache/tushare_mins/` 中当日 10:00 bar **0／15**；辅助 `gate_samples/2026-12-18.json` 的 GM bars 15／15，但它不是 archived decision 主通道或统一 Tushare 敏感性来源，不替代缺口。`entry_data_status=insufficient`。
- **退出数据**：`2026-12-18` 为入场当日，D+1 尚未形成；按审计参考时点 `2026-12-18 23:59:59` 标记 `exit_data_status=open_censored`、`data_status=open_censored`、`closed_eligible=false`、`open_censored=true`。没有写成 0 收益，也没有当作闭合亏损。
- 结论：`2026-12-18` 作为潜在来源列入 `blocked_dates`，未进入 `proposed_main_dates`／`S4_dates`；`gate_samples` 与 trace 作为辅助／不兼容来源分别记入排除。

## 五、全部拟冻结日期及 B0／S4 分组

`proposed_date_freeze.json` 仅含：

- `original_005_dates`：原 005 的 17 个配对日原样保留（`2026-10-19, 10-23, 10-29, 10-30, 11-02, 11-03, 11-10, 11-11, 11-12, 11-13, 11-16, 11-17, 11-19, 11-20, 11-25, 11-30, 12-04`），原 S1／S2／S3 时间块未移动。
- `proposed_main_dates`：`[]`（合格新增主通道日期 **0** 个）。
- `B0_dates`：`[]`；`S4_dates`：`[]`。
- `expected_merged_days=17`，`expected_merged_closed_days=17`，`expected_merged_open_censored_days=0`。
- 不包含任何 `net_return`、`mean_delta`、`paired_t`、`MDD`、pop 收益或两臂绩效字段。

## 六、未生成绩效的证明

- `summary.json` 显式记录：`performance_executed=false`、`performance=null`、`trades_generated=false`、`equity_generated=false`、`returns_computed=false`、`stage_b_authorized=false`、`production_modified=false`。
- 输出目录仅含阶段 A 产物：`source_inventory.csv`、`extension_date_audit.csv`、`recovered_source_manifest.json`、`qualified_pool/2026-12-18.csv`、`exclusions.csv`、`proposed_date_freeze.json`、`data_audit_summary.json`、`summary.json`、`decision.md`、`deterministic_digest.txt`；没有 trades／equity／paired returns／metrics 等绩效文件。
- 未调用 replay 主运行，未为新增日期生成两臂交易、净收益、权益路径、MDD、Δ、配对 t 或成本情景；候选池 CSV 只有池字段（code/name/board/gap/entry_price/prev_close/ma20/dev20/entry_price_source 等），无收益字段。

## 七、双运行确定性、测试和生产零变更

- 两次全新进程（不同 audit_id）阶段 A 审计产物逐字节一致，`deterministic_digest.txt` 一致；正式现场 digest：`fc4a46311e798fbc701c4778043b1d7b613090e7a923bf9baf51256166092ce6`。
- 实跑结果：
  - `python -W error::ResourceWarning -m unittest tests.phase3.test_osc_hist_replay1_extension_audit -v`：**11 项通过**；
  - `python -W error::ResourceWarning -m unittest tests.phase3.test_osc_hist_replay1 -v`：**15 项通过**；
  - `python -W error::ResourceWarning -m unittest tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_gap_pit1_close tests.phase3.test_osc_gap_pit1_gm_adapter -v`：**61 项通过**；
  - `python scripts/run_regression.py --fast`：**83 条，失败／错误 0（基线外新增 0），守卫层全绿**。
- 未修改生产策略、参数、排序、退出、账本、委托链、通知链或生产缓存；未运行 `MODE_LIVE`；未做任何 Git 提交／checkout／reset／rebase。此前工作区中他人／既有改动保持原状。

## 八、需要 Kimi 决定的具体日期清单

| 分组 | 日期 | 当前资格 | 需要 Kimi 决定 |
|---|---|---|---|
| B0 | 无 | 无可审计 archived prescreen／decision；Git 与备份均无合法来源 | 确认 B0 为空；不得以 reconstructed pool 或当前数据倒填补数 |
| S4 | `2026-12-18` | 归档文件存在且 PIT／漏斗／集合可读，池可重建 15 行，但缺必要字段，入场 5 分钟数据 0／15，D+1 退出 `open_censored`；**不得默认计入** | 决定是否将该日排除出主通道候选（冻结新增日期为空、合并仍为原 17 日，G1 仍未达）；或若另行允许补充来源，必须明确完整 archived decision 字段来源与 provenance、统一分钟入场数据补齐范围、D+1 形成后的 `simulation_time`，并在阶段 B 授权前重新审计 |

阶段 A 到此停止：当前可冻结的新增日期清单为空，**没有授权阶段 B**，不输出任何新增样本收益或经济方向。
