# OSC-PIT-REBUILD-1-FIX1：验收整改结果与机制裁决

- 日期：2026-12-26
- 任务书：`doc/research/2026-12-26_OSC-PIT-REBUILD-1-FIX1_验收整改任务书_DeepSeek.md`
- 版本：`osc-pit-rebuild-1-fix1-v1`；`research_only=true`；`production_change_authorized=false`
- **最终状态：`RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW`**
- 新研究产物：`t_io/validation/osc_pit_rebuild1/run_20261226_fix01_a/` 与 `run_20261226_fix01_b/`（双进程同 Manifest/digest）
- 旧产物**永久保留、未覆盖**：`run_20261226_a/`、`run_20261226_b/`、上一轮裁决文档 `2026-12-26_OSC-PIT-REBUILD-1_重构结果与机制裁决.md`、勘误文档与原始输入。

> 唯一允许保留的生产裁决：**当前没有生产级正期望证据，恢复条件未满足，不得恢复生产；全部 380 笔仍为 `proxy_replay`。** 本任务未扫参、未新增策略臂、未改生产代码/配置/账本/缓存、未创建 KILL_SWITCH、未停开新仓、未执行任何委托、未提交 Git。

---

## 1. 修改文件清单与 OSC 生产零变更证明

**修改/新增（仅研究、测试隔离与文档）**

- `core/osc_pit_rebuild1.py`（F1～F6 逻辑与产物）
- `scripts/experiment/osc_pit_rebuild1_20261226.py`（F4 冻结输入迁移/工作区校验、F6 血缘、验收证据归档）
- `tests/phase3/test_osc_pit_rebuild1.py`（21→22 用例，新增 F4 迁移校验）
- `tests/phase3/test_osc_pit_rebuild1_mechanism.py`（7→12 用例：F1 加和/篡改、F2 配对、F5 重算、F6 敏感性与 pool_source）
- `tests/phase3/test_osc_pit_rebuild1_portfolio.py`（9→16 用例：F3 门槛 6 项、F5 组合明细重算）
- `tests/phase3/test_struct_prefetch_equivalence.py`（F7 仅测试夹具/隔离加固：新增 1 个“不写生产缓存与账本”用例，共 5 用例；**未改被测语义与生产代码**）
- 新增本文件；新增工作区冻结输入 `t_io/validation/osc_pit_rebuild1/frozen_inputs/fi-fb6651a54e306a3c/`（只读输入）
- 新 run：`run_20261226_fix01_a/`、`run_20261226_fix01_b/`（含父任务 16 项 + FIX1 新增全部产物）

**OSC 生产零变更证明**

- OSC 买侧/卖侧/top4/排序/预算/委托/通知/账本/生产参数零修改；`core/cost_model.py`、`decision.py`、`executor.py`、`prescreen.py`、`hooks.py` 哈希与上一轮末一致（见 §3 Manifest）。
- 旧 run、旧文档、原报告、原脚本、Kimi 复核证据未被覆盖或修改；受保护原现场校验 `protected_files_unchanged=true`。
- F7 修复范围仅测试夹具（`tests/phase3/test_struct_prefetch_equivalence.py`）；**未改 `core/position_structure_feed.py`、`core/chart_cache.py`、`core/data_kernel/test_isolation.py` 或任何生产数据层**；回归基线脚本未修改。

---

## 2. F1～F6 整改明细

### F1 B4 加和净收益对账（已修复）

`decompose_trade_periods()` 统一以入场价 `E` 为分母输出百分点贡献，并新增 `additive_net_residual_pct()`：

```text
contrib_d0_after10_pct = (C0 - E)  / E × 100
contrib_overnight_pct  = (O1 - C0) / E × 100
contrib_d1_morning_pct = (M1 - O1) / E × 100
contrib_residual_pct   = 0 (若 D+1 10:00 pop_sell) 否则 (X - M1) / E × 100
fee_drag_pct           = net_ret_pct - gross_ret_pct
逐笔: contrib_d0 + contrib_overnight + contrib_d1 + contrib_residual + fee_drag = net_ret_pct
```

- 保留乘法毛收益检查但改名 `multiplicative_gross_reconciled`；`reconciled` 仅表示加和净收益对账 `additive_net_reconciled`；新增 `additive_net_residual_pct`。
- 实测（242 笔 resolved）：全部 `additive_net_reconciled=True`，**最大绝对加和残差 `1.2434497875801753e-14 pp`**（容差 1e-7 pp）；`multiplicative_gross_reconciled=True` 仅作独立毛收益检查。
- 组件均值（加和口径，与验收参考逐位一致）：

| 组件 | 均值 |
|---|---:|
| D 日 10:00 后 | −0.2673393696% |
| 隔夜 | −0.1057872534% |
| D+1 早盘 | +0.0877779630% |
| 残余多日 | −0.4294981282% |
| 费用拖累 | −0.0686543802% |
| 合计 | −0.7835011684% = B0 净均值 |

- 测试：`test_b4_decomposition_additive_net_reconciles`（D+1 10:00 退出/多日退出、正/负收益、费用拖累、均值可由明细重算）、`test_b4_tampered_component_fails_reconciliation`（故意破坏任一分段必须失败）。
- 旧文档中把乘法毛收益恒等式当“各段加和贡献已对账”的表述与基于乘法分段的“隔夜/早盘/残余”均值解释**已修正**；B0 入场/退出/费用/样本/收益未变。

### F2 B1 改为共同样本配对推断（已修复）

`build_paired_arm_stats()` 以 `date+code` 为交易键，在同一冻结 selected 集合、同一入场/费用/切片下比较 B1−B0：

- 全状态转移矩阵：`resolved→resolved 242`、`no_fill→no_fill 122`、`missing_data→missing_data 12 / resolved 3`、`open_censored→open_censored 1`。
- 共同样本：`common_resolved=242`、`b0_only_resolved=0`、`b1_only_resolved=3`、`both_non_resolved=135`。
- **主口径配对差（B1−B0，共同 242 笔）**：均值 **+0.429242%**，中位 0.0%，标准差 3.423570%，B1 更好占比 16.12%；**按入场日整簇 bootstrap（4000 次，seed=20261226，每次同时取同日两臂差值）95% CI [−0.051176%, +0.930468%]**。
- 日等权配对敏感性：均值 +0.444077%，日期整簇 CI [−0.007693%, +0.944348%]，5 日循环块 CI [−0.068571%, +1.076523%]。
- 非共同样本清单（`non_common_list`）保留 600003 等 3 笔 b1_only 及 135 笔 both_non，不补 0；边界敏感性为假设界（用各臂已观测 min/max，`hypothetical_only=true`）：下界 +0.079569%、上界 +0.723802%。
- **结论措辞**：配对差 CI 跨 0 → 只能写“**未检出明确差异**”，不能写“证明无差异”；**首轮基于不同 resolved 集合条件均值差的“改善约 +0.41pp”与“单臂 CI 跨 0 即差异不显著”已正式撤回**（`paired_mechanism_stats.json.reference_retracted` 与 decision.md 均记录）。B1 单臂仍为 −0.377263% CI [−1.229554%, +0.490705%]。
- 产物：`paired_mechanism_stats.json`、`mechanism_trades.csv`（B0～B3 长表）、B1 arm 汇总字段。测试：`test_b1_paired_inference_common_sample`。

### F3 OOS / 恢复门槛 / 空样本状态（已修复）

- `oos_results.json`：仅描述性时间块（full-sample B0 按入场日切块），`confirmatory_oos_claim=false`、`confirmatory_oos_available=false`、`walk_forward_rule_selection_performed=false`；块内附 `by_pool_source` 分层。
- `recovery_gate.json`（每项观测来源与实算结果）：
  1. `oos_net_mean_above_frozen_threshold`：`passed=false`、`observed=null`、`na_reason=confirmatory_oos_not_available`；全样本 B0 仅列 `descriptive_full_sample_only`，**不再冒充 OOS**。
  2. `portfolio_estimand_ci95_lower_gt_zero`：同时检查三口径 → 逐笔 CI 下界 −1.875688%、日等权 CI 下界 −1.575345%、**事件组合日收益自身日期整簇 CI [−0.776890%, +0.126422%]** 下界 −0.776890% → 任一不正即失败。
  3. `stability_across_time_blocks`：4 个描述性块下界均为负（−3.22496 / −3.17495 / −3.60336 / −0.77156）→ false；同时披露块内 pool_source。
  4. `natural_forward_same_version_sufficient`：实算账本 `positions.closed` 当前版本（≥2026-12-20）闭合记录 1、有价格 1、不同入场日 1，阈值 50/30 → false（`rule_identity_consistent=true`）。
  5. `data_completeness_and_manifest`：实算 `n_selected=380, n_production_grade=0, n_proxy_replay=380, proxy_ratio=1.0, vwap_exact_ratio=0.0, minute_path_1min_ratio=0.0, manifest_complete=true` → false。
  6. `no_unexplained_version_mixing`：读取实际版本对账（`all_versions_combinable=False`、`unversioned_closed=0`）→ true。
- `all_conditions_passed=false`、`recovery_eligible=false`、`production_change_authorized=false`、`canary_not_authorized=true`、`production_ready=false`；即使全部条件为 true 也只表示“可提交 owner 审核”，绝不授权生产/canary。
- 空样本：`selected=0` 时 `final_status=BLOCKED_DATA`，保持全部 CSV 表头、`blocked_reasons` 与 Manifest；resolved=0 / OOS 不可用 / 组合对账失败均不得伪造通过。
- 测试：新增 6 项（全样本高均值但无 confirmatory OOS 仍失败；逐笔/日等权/组合 CI 任一不通过；全部通过仍无生产授权；任一条件失败 recovery=false；自然前向计数随数据变化；selected=0→BLOCKED_DATA；proxy 收益再高也不得 production_ready）。

### F4 冻结输入迁入工作区与新 revision（已修复）

- 原 Temp 冻结副本（`C:\Users\Lenovo\AppData\Local\Temp\osc_pit_rebuild1_frozen_20261226`，13,375 文件 / 1,721,784,159 字节）已复制到工作区：
  - `t_io/validation/osc_pit_rebuild1/frozen_inputs/fi-fb6651a54e306a3c/`
  - `<frozen_input_id>` 来自内容 digest：`content_digest = fb6651a54e306a3cb51700f3689564b51f72708390067823ff6d77067938e915`（对 `sorted [[rel,size,sha256]]` 的 canonical JSON 做 SHA256）
  - 迁移时逐文件核对 rel/size/SHA256：`mismatch_count=0`
  - 新 `frozen_input_manifest.json` 同时记录每个文件的 `workspace_path`、`temp_path`、`source_path`、size、sha256；`migrated_from_manifest_sha256=1453224f…`；新 manifest 文件 sha256 `7c452fe6…`。
- 新 run A/B 共享同一冻结目录；run manifest 中全部输入实际路径 `outside workspace paths = 0`（13,331 条输入记录，含新增 universe/watchlist/board-map 血缘与 Kimi 验收参考只读证据 2 条）；运行期间冻结目录只读不改。
- 新 revision：`run_20261226_fix01_a` / `run_20261226_fix01_b`；`core_digest` 双运行一致 `38e1c045d5e939fb4282df5591c936be80b25590c3fc3c9666a6bfd260d0ef23`；`preregistration_sha256 = ee5b74978eb1d574535d9966aa682f0a0305279dfeab44d59dfdf81a2c779ae2`；旧 `run_20261226_a/b` 永久保留为父 revision。
- 因代码修订产生的中间 `superseded_*` 目录保留，未覆盖。

### F5 组合与机制臂原始审计产物（已修复）

- 新增并落盘：
  - `portfolio_daily.csv`（日期/现金/持仓市值/权益/日收益/回撤/已实现累计/未实现/费用/持仓数/成交数/未成交数/数据状态）
  - `portfolio_fills.csv`（seq/日期/代码/方向/数量/价格/参考价/金额/费用/现金后值/成交后持仓/原因/来源）
  - `portfolio_closed_trades.csv`（入退场/数量/费用/净收益/持有交易日/退出原因）
  - `portfolio_no_fill.csv`（日期/代码/原因/反事实收益/来源）
  - `portfolio_open_positions.csv`（代码/数量/入场/期末标价/浮动盈亏/右删失原因）
  - `portfolio_summary.json`（区间/初始现金/期末权益/总收益/最大回撤/闭合/未成交/内部对账/输入与代码哈希）
  - `mechanism_trades.csv`（B0～B3 逐笔长表；B4 用 `returns_by_period.csv`）
  - `paired_mechanism_stats.json`、`recovery_gate.json`、`execution_sensitivity.csv`、`regression_results.txt`、`fix_acceptance_matrix.md`
- **组合结果未变**：总收益 **−35.9138866892%**、最大回撤 **−47.1902472733%**、闭合 **221** 笔、未成交 **156** 笔、期末持仓 3 笔（与验收参考一致）。
- `portfolio_reconciliation.csv` 以 `scope` 分文件/分范围：`portfolio_simulation` 16 项检查**全部 reconciled**（每日 cash+mv=equity、现金非负、现金流重放=fills、初始+已实现+未实现=期末权益、最大回撤重算、闭合/no_fill/持仓/成交计数与明细一致、100 股整手、最低佣金重算、T+1、不加仓）；`account_vs_ledger` 单独保留真实账户对账（快照对账 reconciled，累计差额 −58,400.42 元仍 `UNRECONCILED`，`osc_exact_return_reported=false`）。
- 测试：`test_portfolio_raw_tables_recompute_summary_and_reconciliation`、`test_mechanism_trades_recompute_summaries`（实际从 CSV 重算计数/均值/B4 组件均值/B2 配对差）。

### F6 涨停代理边界与重建宇宙血缘（已修复）

- **措辞与口径**：涨停 no_fill 统一表述为“**按保守代理规则记为未成交**（10:00 收盘=涨停价且 `high=close`），不是盘口排队事实”；保留该规则为主口径（未为改善收益改规则）。122 笔中 `low=high=close` 1 笔、`low<high=close` 121 笔。
- **`execution_sensitivity.csv`**（假设边界，非真实可成交）：

| 情景 | 说明 | no_fill | resolved | 逐笔均值 / 95% CI | 日等权均值 / CI | 组合总收益 / 最大回撤 / 闭合 |
|---|---|---:|---:|---|---|---|
| S0 | 当前保守主口径 | 122 | 242 | **−0.783501% / [−1.875688%, +0.338708%]** | −0.283158% / [−1.575345%, +1.020859%] | −35.913887% / −47.190247% / 221 |
| S1 | 仅 121 笔 `low<high=close` 假设可按 10:00 收盘价+既定费用成交；1 笔一字板仍 no_fill | 1（翻转 121、一字板 1） | 362 | **+0.128702% / [−0.944757%, +1.189668%]** | +0.444422% / [−0.617164%, +1.493485%] | −3.953250% / −27.904645% / 344 |

  S1 相对 S0：逐笔均值 +0.912203pp，组合总收益 +31.960637pp，resolved 占比 63.68%→95.26%；但仍全部保留后续退出/费用/删失，均值 CI 仍跨 0，且**仅是假设边界，不得解释为真实可成交**。
- **82 天重建池宇宙血缘**：`pool_source` 统一为 `production_snapshot`（归档生产 10:00 决策池/picks）或 `current_universe_reconstructed`（当前 `full_market_meta`/`universe_board_map` 回溯）；selection_log/trades/data_quality/source_inventory/报告均带：
  - `price_pit_pass=true`（全部）；`universe_pit_pass`：快照日 true、重建日 false；
  - 重建日 universe/watchlist/board map 的 `source_path` 与内容 SHA256（当前 `watchlist_concept.json` `081c150c…`、`industry_map.csv` `8310ebcc…`），`visible_time=NA`、`universe_na_reason=no_historical_as_of_universe_snapshot_current_meta_applied_retroactively`、`watchlist_na_reason`/`board_map_na_reason`（不伪造历史可见时间）；
  - 快照日 `universe_source_path=decision_YYYY-MM-DD.json`、`universe_source_sha256`、`visible_time=generated_at`。
- **时间块按 pool_source 同时披露**（`oos_results.json.blocks[].by_pool_source`）：

| 块 | 区间 | pool_source | selected / resolved | 逐笔均值 / 95% CI |
|---|---|---|---:|---|
| block_1 | 07-01~08-31 | current_universe_reconstructed | 134 / 91 | −1.492456% / [−3.224960%, +0.099035%] |
| block_2 | 09-01~10-16 | current_universe_reconstructed | 94 / 59 | −1.256585% / [−3.174950%, +0.790796%] |
| block_3 | 10-19~11-30 | current_universe_reconstructed | 18 / 6 | +2.878181% / [+1.922256%, +4.424525%]（n=6 极小） |
| block_3 | 10-19~11-30 | production_snapshot | 71 / 46 | −1.139727% / [−4.318111%, +1.960651%] |
| block_4 | 12-01~12-25 | current_universe_reconstructed | 15 / 12 | +2.310113% / [−1.428727%, +9.318329%] |
| block_4 | 12-01~12-25 | production_snapshot | 48 / 28 | +0.992203% / [−1.345282%, +3.242021%] |

  可见“后两月转正”并非单一市场阶段解释：重建池在后两块仅 6/12 笔且 CI 极宽，快照池后两块仍为负/不显著；不得把时间块差异全部归因市场阶段。
- **按 pool_source 分层（与验收诊断一致）**：

| pool_source | selected | resolved | no_fill | missing | 逐笔均值 / CI | 日等权 / CI |
|---|---:|---:|---:|---:|---|---|
| `current_universe_reconstructed`（82 天） | 261 | 168 | 91 | 2 | **−0.981914% / [−2.212608%, +0.279247%]** | −0.461385% / [−1.907437%, +0.975517%] |
| `production_snapshot`（40 天） | 119 | 74 | 31 | 13 | **−0.333051% / [−2.569481%, +1.822998%]** | +0.132705% / [−2.453383%, +2.628878%] |

  两组均为负；仅说明“不恢复生产”方向未变，不证明估计无偏；时间块 OOS 同时披露各块 `by_pool_source`。
- 测试：`test_execution_sensitivity_limit_up_proxy`、`test_pool_source_stratification_and_universe_provenance`。

---

## 3. F7 回归阻断（已清除）

### 3.1 根因与修复

- `test_struct_prefetch_equivalence` 夹具只替换 `psf._cc` 与 `core.chart_cache.load_daily_display`，但 `position_structure_feed.load_structure()` 的日线分支在异常/空返回时会兜底调用 `core.market_data.get_provider()`，且未拦截真实 `chart_cache.write_daily_history/save_minute_history`；一旦夹具路径失效或持仓缓存状态变化，测试可访问真实 provider/生产缓存并写 `t_io/cache/daily_kline/600362.json`，不同长度数据还会在 `pd.DataFrame` 处抛 `ValueError: All arrays must be of the same length`。
- 修复（仅测试隔离/夹具，不改被测语义、不改生产代码）：
  1. `setUp` 显式把 `core.market_data.get_provider` 替换为“记录调用并抛 AssertionError”的桩；把 `chart_cache.write_daily_history` / `save_minute_history` 替换为抛错桩；`tearDown` 断言 provider/真实写缓存调用均为 0；
  2. 新增 `test_不写生产缓存与账本`：运行新旧路径前后对比 `t_io/cache/daily_kline/*`（除外部索引缓存）、`t_io/cache/tushare_mins/*`、`t_io/state/weak_strong_book/*`、`t_io/state/trade_history_ledger.json` 元数据，断言 0 变化；其余外部并发文件单独列出，不混同；
  3. 未删除/跳过/弱化任何断言，未加入基线。
- 生产数据层（`core/position_structure_feed.py`、`core/chart_cache.py`）无需修改，行为零变化；未清理/回滚 owner 既有缓存。

### 3.2 实测结果（环境：Windows 10 Pro / Python 3.11.9 / GUI·main·hunter 已退出、工作区静止）

| 命令 | 结果 |
|---|---|
| `python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1 -v` | 22 tests OK |
| `python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1_mechanism -v` | 12 tests OK |
| `python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1_portfolio -v` | 16 tests OK |
| 既有 OSC/成本相关 5 模块（`test_cost_model`…`test_osc_prescreen_tiebreak`） | 59 tests OK |
| `python -m unittest tests.phase3.test_struct_prefetch_equivalence -v` | **5 tests OK**（含新增不写生产缓存与账本） |
| `python scripts/run_regression.py --fast` | exit **0**；总条数 95；失败 0；6.1s |
| `python scripts/run_regression.py` | exit **0**；总条数 **3365**；唯一失败 3 个（6 事件）**全部基线内**；基线外新增 **0**；守卫层失败 0；`production_tree_write_isolation` **通过**；`test_struct_prefetch_equivalence` **通过**；336.1s |

基线内 3 个既存失败（未变，未修改基线）：`test_sector_ma_weekly_macd.TestFlags.test_最后一天与状态同口径`；`test_w45_regime_board_gate.TestRealCacheFormingReplay.test_1105_1106_regime_score_version_effective_date_and_temp_artifact`（4 subTests）；`test_weekly_macd_scan.TestBeaconWm.test_按代码取状态且带记忆`。

说明：本机实际总数 3365 = 上一轮 3351 + 新增 14（13 新增单测 + 1 F7 不写测试）；Kimi 独立验收报告的 3371 条/26 失败（含 24 基线内）差异来自 Python 环境（pytest 可用性导致 pytest 风格基线模块在部分解释器下 loader error）；本文件按 FIX1 §9.1/§11.3 记录当前环境实测值，未修改基线、未扩例外。明细见各 run 的 `regression_results.txt`。

---

## 4. Manifest / 身份 / 双运行

- 新 run：`run_20261226_fix01_a` / `run_20261226_fix01_b`
- 输入记录 13,331 项（新增 universe 2 条 + Kimi 验收参考 2 条）；**全部实际路径在工作区内**（`outside workspace paths = 0`）
- 关键代码 SHA256（run manifest 记录）：`core/osc_pit_rebuild1.py ccd3f10096a8f710c3f6d66388a299b6540a463af8b6a4a3952a49e3cc8e1273`（239,213 B）；runner `4192f4233c561e2b39572403fc899b91ddf3bf7d0f6b87228d9984c3550a5d8f`（41,043 B）；`cost_model.py 4777fa15…`；`decision.py b108de74…`；`executor.py cc1ed8e9…`；`prescreen.py 73c39102…`；`hooks.py e5e38f87…`
- Git commit `75127036e8ee093106abdd42da8dc5ca60fe2a4d`，dirty=True（28 项，含既有未提交改动与本次新增研究文件/冻结输入）；dirty 仍完整记录关键代码 SHA256
- 双运行 `core_digest` 一致：`38e1c045d5e939fb4282df5591c936be80b25590c3fc3c9666a6bfd260d0ef23`；`deterministic_digest.txt` `identical=True`、`differing_components=none`；`preregistration_sha256=ee5b74978eb1d574535d9966aa682f0a0305279dfeab44d59dfdf81a2c779ae2`
- Manifest digest：`8853f072bdabd73d9bfd4194f933cd231aa6718f6b95496578385f07a00694a3`；`research_only=true`、`production_change_authorized=false`、`production_ready=false`

---

## 5. 旧文档结论：修正 vs 仍有效

| 旧裁决文档结论 | 状态 |
|---|---|
| B4“全部 reconciled=True / 负贡献解释” | **已修正**：乘法毛收益检查不足以签收；改用加和净收益口径（残差 ≤1.24e-14pp，组件均值如上）；乘法口径改名保留 |
| B1“改善约 +0.41pp”“差异不显著” | **已撤回**：不同 resolved 集合条件均值差与单臂 CI 不能作差异结论；以共同样本配对差 +0.4292% CI [−0.0512%, +0.9305%] 表述“未检出明确差异” |
| OOS 门槛读取全样本 B0 / 组合 CI 只看逐笔 / 硬编码条件 | **已修正**：OOS NA/FAIL；三 estimand CI 全查；自然前向/数据完整性/版本混用均实算 |
| 冻结输入位于工作区外 Temp | **已修正**：迁移至工作区 `frozen_inputs/fi-fb6651a54e306a3c/`，逐文件校验，A/B 共享 |
| 组合/机制臂只有汇总值 | **已修正**：补齐 6 项组合明细 + mechanism_trades + 16 项组合内对账全部 reconciled |
| 涨停 no_fill“实际无法买入”、重建池无宇宙血缘 | **已修正**：保守代理措辞 + S0/S1 敏感性；pool_source/universe 血缘与分层统计 |
| 全量回归基线外失败记录 | **已修正**：F7 两项清除；实测 exit 0、3365 条、基线内 3、基线外 0 |
| B0 结论（380/242/122/15/1；逐笔 −0.7835% CI [−1.8757%, +0.3387%]；日等权 −0.2832%；5日块 CI；全部 proxy_replay；无正期望证据） | **仍有效**（未变） |
| D1～D5/D7/D8 已通过约束、账户累计差额 −58,400.42 元未对账禁报门 | **仍有效**（未变） |
| 自然仿真版本分层不可合并、当前版本 1 笔闭合 | **仍有效**（F3 已改为实算条件） |

---

## 6. 当前仍为 proxy，未授权生产或 canary

- 380 笔 selected 全部 `proxy_replay`、`production_ready=false`；`vwap_exact_ratio=0.0`、`minute_path_1min_ratio=0.0`。
- `recovery_eligible=false`、`all_conditions_passed=false`、`production_change_authorized=false`、`canary_not_authorized=true`。
- 账户真实对账累计差额 −58,400.42 元仍 `UNRECONCILED`；`osc_exact_return_reported=false`，不得输出 OSC 精确收益率。
- 唯一生产裁决不变：**当前没有生产级正期望证据，恢复条件未满足，不得恢复生产。**
- 需 owner 决定的事项仅限：是否进入独立前向 / 小仓 canary 审核（先补 1min/amount 数据源与生产级执行路径/宇宙 as-of 冻结/账户逐笔对账/生产快照 picked 行字段），以及是否授权相应生产侧数据修补；本任务不替 owner 决定。
