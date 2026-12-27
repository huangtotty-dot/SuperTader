# OSC-PIT-REBUILD-1：研究验证体系重构结果与机制裁决

- 日期：2026-12-26
- 任务书：`doc/research/2026-12-26_OSC-PIT-REBUILD-1_研究验证体系重构任务书_DeepSeek.md`
- 版本：`osc-pit-rebuild-1-v1`；`research_only=true`；`production_change_authorized=false`
- **最终状态：`RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW`**
- 研究产物：`t_io/validation/osc_pit_rebuild1/run_20261226_a/`（与 `run_20261226_b/` 双进程一致）
- 勘误与版本边界：`doc/research/2026-12-26_OSC真实口径期望重算_勘误与版本边界.md`

> 本任务完成标志是“研究证据可复现、机制结论有边界、生产恢复有门槛”，不是“回测翻正”或“自动恢复交易”。本任务未停开新仓、未改生产参数/代码/账本/缓存、未创建 KILL_SWITCH、未重启进程、未执行任何委托、未 Git 提交。

---

## 0. 一句话结论

研究底座、PIT 数据切面、生产纯函数适配、Manifest 身份、样本状态/删失、费用单位、三个 estimand 的匹配 CI、机制臂 B0~B4、事件驱动组合仿真、版本隔离与账户对账均已重建并通过合成数据测试；但在**全部样本均为 `proxy_replay`（缺 VWAP/amount 与 1min 可成交路径）**的前提下，新 PIT 重放 **扣费后逐笔均值 −0.7835%（按入场日整簇 95% CI [−1.8757%, +0.3387%]）**，仍**没有可证实的正期望**，机制拆解亦不支持可执行正优势；历史窗口不足以构成 confirmatory 样本外验证，当前版本自然仿真仅 1 笔闭合；恢复生产门槛未满足，仅可提交 owner 评审。

---

## 1. 交付物与修改清单（生产零变更）

### 1.1 新增文件（仅研究侧；未修改任何生产文件）

| 文件 | 作用 |
|---|---|
| `core/osc_pit_rebuild1.py` | 纯研究底座：生产纯函数适配、PIT 切片、选股冻结、生产卖侧逐日重放、状态/删失、费用单位/最低佣金、三 estimand 统计、Manifest/指纹、机制臂、组合仿真、对账、版本隔离、合成夹具；**不被生产运行时导入** |
| `scripts/experiment/osc_pit_rebuild1_20261226.py` | 研究重放入口：只读生产输入（支持冻结输入快照）、只写 `t_io/validation/osc_pit_rebuild1/<run_id>/`；含 `--freeze-input` / `--frozen-input` / `--compare-runs` / `--tests-to-runs` |
| `tests/phase3/test_osc_pit_rebuild1.py` | P0 核心约束（21 用例） |
| `tests/phase3/test_osc_pit_rebuild1_mechanism.py` | P1 机制臂（7 用例） |
| `tests/phase3/test_osc_pit_rebuild1_portfolio.py` | P2 组合/对账/版本（9 用例） |
| `doc/research/2026-12-26_OSC真实口径期望重算_勘误与版本边界.md` | 原报告勘误与版本边界 |
| 本文档 | 重构结果与机制裁决 |
| `t_io/validation/osc_pit_rebuild1/run_20261226_a/`、`run_20261226_b/` | 两套最终研究产物（16 项 + 冻结输入清单；含全部必需文件） |

### 1.2 生产零变更证明

- `core/cost_model.py`、`execution/auto/oversold_gap_confirm/{decision,executor,prescreen,hooks}.py` 等生产文件本轮**零修改**；`git status` 中既存的 `core/eod_research_chain.py`、`t_io/state/trade_history_ledger.json` 等改动不是本轮引入（初始工作区快照即存在）。
- 受保护原现场 23 个文件（原报告、原 3 个实验脚本、Kimi 复核 8 文件、原输出/冻结输入 11 项）运行前后 SHA256 全部一致：`protected_files_unchanged=true`、`protected_files_changed=[]`。
- 研究/测试写路径：测试通过拦截所有写模式 `open` 证明 `run_rebuild` 只写 `out_dir`；`scripts/run_regression.py --fast` 通过（含生产树写隔离规则）。
- 未创建/修改 `KILL_SWITCH`，未停开新仓，未调预算，未重启 GUI/进程，未执行任何真实或模拟委托，未建立 Git 提交。

### 1.3 现场勘误与旧修订

- 原报告保留不改，另增勘误文档；旧结论按 `superseded` / `needs_recompute` 标注。
- 因代码修订产生的中间 run 目录保留为 `superseded_*`（未覆盖）；最终以 `run_20261226_a/b` 为准。

---

## 2. D1～D8 逐项修复位置、测试与仍存限制

| 缺陷 | 修复位置与机制 | 证明测试 | 仍存限制 |
|---|---|---|---|
| **D1** 10:00 使用 D 日收盘前视 | `pit_daily_slice()` 严格只取 `< D` 日线并校验昨收=`上一交易日`；`select_dates()` 先完成全池评估/排序/top4 冻结（`freeze_digest`），`build_trades()` 才读未来 | `test_future_d_close_and_after1000_do_not_change_selection`（改 D 收盘与 10:00 后走势，picks/日志/冻结摘要不变） | 重建池 82 天缺生产快照，依赖本地日线/分钟缓存；已显式记录 `pool_source` |
| **D2** 实验复制生产规则不完整 | 适配层直接调用生产 `decision.evaluate`（缺口守住/站上昨收/站上 VWAP/gap_cap/G8/`MIN_POOL`/确定性 tie-break）、`executor.layered_exit_params`、`build_morning_sell_plan`、`build_sell_plan`、`build_buy_plan`、`_days_held_by_calendar` | `test_adapter_calls_production_functions`（运行时计数：evaluate/morning/close/layered/buy 均被调用）；`test_layered_exit_params_production_installed` | 30min 缓存无 amount；VWAP 为显式代理（5min 量权典型价或 10:00 棒典型价），只能 `proxy_replay` |
| **D3** 未来闭合影响 top4 | top4 只基于 10:00 可见 `evaluate` picks 冻结；未闭合保留 `open_censored`、缺数据 `missing_data`、涨停封死 `no_fill`，不删除不补 0 | `test_future_closure_does_not_change_top4`；`test_synthetic_full_run_funnel_and_no_zero_fill`；`test_open_censored_kept_and_not_zero` | 30min/5min/快照 picks 的入场棒缺失进入 `missing_data`（8 个快照 pick） |
| **D4** A/B 臂把 `dev20` 浮点当布尔 | 研究侧只调用生产 `layered_exit_params`/`build_sell_plan` 的布尔分层（`universal/deep` 显式）；旧 A/B 保留并标 `needs_recompute` | `test_shallow_dev20_does_not_trigger_deep_only_stop`（temp=50 时 `dev20=-0.03` 不触发 sl5_deep；`-0.08` 同路径触发） | 旧 A/B 旧输出未重算覆盖（按任务要求保留） |
| **D5** 费用文字单位放大 10 倍 | 统一 `core.cost_model` 真源；`fee_rates()` 显式给 decimal/%/bp；`fee_yuan()`/`net_return_pct_with_fees()` 建模 5 元最低佣金与 100 股整手；`min_commission_round_trip_pct()` 给 1/3/5/10 万敏感性 | `test_cost_units_and_min_commission`；`test_round_lot_budget_cash_constraints` | 历史逐笔统计用比例费率（与生产假设单笔≥10万一致）；最低佣金仅在组合仿真与小额敏感性建模 |
| **D6** 身份不能由策略名证明 | `run_manifest.json`（13323 输入路径/字节/SHA256/事件日期/可见时间 + 7 码文件 SHA256 + git commit/dirty + 配置哈希 + 输出/父 revision + digest）；易变输入冻结快照（`frozen_input_manifest.json`）；输入或代码变化产生新 revision，冲突拒绝覆盖 | `test_double_process_rerun_identical`（双进程 digest/逐笔/选股/预注册字节一致）；`test_manifest_contains_hashes_and_dirty_identity`；`test_revision_conflict_and_new_revision_no_overwrite` | 生产 `decision_*.json` 快照 picked 行缺 bar 字段（119 个归档 pick 中 0 行含 low/close/vwap/prev_close/ma20）→ 仅 failed 行可用精确快照字段复现（11660/11660=100% 失败原因一致）；picks 复评一致 28/40，12 天因代理 VWAP/缺棒不一致，已如实记录 |
| **D7** 自然仿真版本不可混算 | `ledger_version_of()` 按生效区间分层；`version_comparability.csv` 逐版本 n/价格均值/规则/不可合并原因；浮动持仓单列 `open_marks_not_final` | `test_version_comparability_not_merged` | 账本记录无原生 `strategy_version` 字段，按 entry_date 区间推导；legacy 45 条中 2 条无有效价格 |
| **D8** 账户与策略未对账 | `build_account_reconciliation()`：账户恒等式、账户市值 vs 账本持仓市值、累计权益变动 vs 账本已实现+浮动；未对账时禁止输出精确 OSC 收益率 | `test_account_reconciliation_unreconciled_gap_forbids_exact_return`；`test_summary_reports_unreconciled_flag` | 快照可对平（差 0.00），但累计差额 **−58,400.42 元** `UNRECONCILED`；`osc_exact_return_reported=false`，仅保留风险线索 |

### 2.1 任务之外发现并纳入管线的数据问题

- **复权/除权错位**：`daily_kline`（复权）与 `tushare_mins`（原始价）在部分股票不一致（例 688110 2026-08-05 daily 73.371 vs 30min 109.92）。新管线校验“分钟前收 vs 日线昨收”差 >0.5% 即排除：`corporate_action_or_adjustment_mismatch=3790` 候选行；缺前收分钟数据排除 371 行；停牌 2 行。
- **生产快照快照字段缺口**：`decision_*.json` 仅 failed 行保留 low/close/vwap/prev_close/ma20；picked 行无 bar 字段。
- **并行外部进程写缓存**：研究期间观察到另一进程持续更新 `t_io/cache/tushare_mins/*`（约每 8 分钟一批、每次 100~200 文件），导致两次相同代码运行选股池出现漂移（例 2026-07-14 pool 243→304）。为满足“双进程同 Manifest 一致”，新增 `--freeze-input` 冻结输入快照并在冻结输入上完成最终 A/B 双进程；A/B `inputs` 哈希一致（13323 项）、代码哈希一致、核心 digest 一致。

---

## 3. Manifest / 身份 / 冻结输入与双运行 digest（最终 run）

- Run ID：`run_20261226_a` / `run_20261226_b`
- `core_digest`（A=B）：`0207e8e2afcf808852c3503453b2324cf513ee3d934e082cf3d5f3c80fad9cd7`
- `preregistration_sha256`（文件 SHA256）：`742df00189a62b87290f707f027e683deafd6e9f7b17c9b09cc38e6324a10490`
- Manifest 输入：13323 项（daily 4939 + minute 8312 + decision 快照 40 + 原报告 1 + 原脚本 3 + Kimi 8 + 原输出 11 + 代码 7 + equity 快照 2）；A/B inputs 字典 SHA256 一致
- 冻结输入清单：`frozen_input_manifest.json` 13,375 文件 / 1,721,784,159 字节，sha256 `1453224fcaec4535bdf66bb0e9ee86c48234ba0542219a507ad42e72ecc7a7d9`
- Git：`75127036e8ee093106abdd42da8dc5ca60fe2a4d`，dirty=True（24 项，含既有未提交改动与本次新增研究文件）；dirty 下仍记录关键代码 SHA256：
  - `core/osc_pit_rebuild1.py` `2954236577bb6b752ab66ae0caf3651d69c1995ae943a25d5c71d33d4413d1d3`（170,692 B）
  - `scripts/experiment/osc_pit_rebuild1_20261226.py` `1a041cfc679a81504593cabe3d9e6f44dcee27aa90c1a2b390d33e7c3fdef997`（32,541 B）
  - `core/cost_model.py` `4777fa15fe9f9df0a2261397ab5c2361a76e7acd45585a1bf5cc034a16a93140`
  - `decision.py` `b108de7491659c350346625acb0c9c0a04a97c6abd1861834c85615566be226e`
  - `executor.py` `cc1ed8e98cb1fdd79acaa10c888c4d51fecc209abf7f508ab991a23b01873e29`
  - `prescreen.py` `73c39102ef07408ee7ea1795538264c9a61b04844edf89f647f56571d9465ca6`
  - `hooks.py` `e5e38f8718317e088e77f97b0ff2439bb7f553c09d580c3b853b6a2fae38a878`
- Manifest digest：`cc7255a772c622e02d84e32f1ec11e20d73f6aed25448cad02f94fd9d739346d`；`research_only=true`、`production_change_authorized=false`、`production_ready=false`
- `deterministic_digest.txt`：`identical=True`，`differing_components=none`（run A/B）
- 预注册时间顺序：`preregistration.json` 在选股/机制结果前落盘；`mechanism_results.csv` 每行引用同一 `preregistration_sha256` 与 `preregistration_file_sha256`；`test_prereg_written_before_mechanism_results_and_arm_validation` 验证运行时预注册文件已存在且结果未写，新增未登记臂报 `NEW_ARM_REQUIRES_NEW_REVISION`。

---

## 4. 样本漏斗（最终 A=B）

窗口 2026-07-01 ~ 2026-12-25，122 个交易日；真实 40 天使用生产 decision 快照（归档 picks 权威），82 天用 as-of 日线重建池；全部 380 笔交易 `proxy_replay`、`production_ready=false`。

| 状态 | 数量 | 说明 |
|---|---:|---|
| **selected** | **380** | top4 冻结 picks（40 天快照归档 picks 共 119 个 + 82 天重建池评估 picks 261；含 8 个快照 pick 无入场棒） |
| **resolved** | **242** | 完整退出（pop_sell 171 / horizon_expired 39 / sl5_deep 32） |
| **open_censored** | **1** | 2026-12-25 入场无未来交易日（`no_future_calendar`） |
| **missing_data** | **15** | `snapshot_pick_entry_bar_missing` 8、`missing_10am_bar` 6、`price_adjustment_mismatch` 1 |
| **no_fill** | **122** | 全部 `entry_no_fill_limit_up`：10:00 收盘封死涨停（gap10 9.85%~20.04%，主板≈10%/创业板科创板≈20%），涨停价买入不可成交 |
| rejected_before_selection | 65085 | 池候选 65465 行（含 82 天重建池 + 40 天快照池全部候选） |

拒绝原因（选股期显式原因，全部可追溯）：`gap_not_held(low<prev_close)` 38693、`bar_missing_no_1000` 16264、`corporate_action_or_adjustment_mismatch` 3790、`below_top_n` 3058、`not_above_vwap` 2741、`prev_close_unverified_no_prev_minute` 371、`not_weak` 66、`not_above_prev_close` 61、`gap_capped` 37、`halted_no_daily` 2、`no_minute_bars` 2。

> 漏斗重要含义：即使按生产闸门选出 top4，约 **32%（122/380）在 10:00 收盘价已封涨停而无法买入**；旧研究把 10:00 收盘价一律视为可成交，系统性高估了可实现性。2026-10-19~12-25 快照期 failed 行闸门复现 11660/11660=100%。

### 4.1 快照复现审计

- 40 天生产快照；`snapshot_picks_match=True` 40/40（归档 picks 与快照 picks 一致）；
- failed 行用快照精确字段调用生产 `decision.evaluate`：`snapshot_failed_reproduced_n / total = 11660 / 11660`（失败原因逐行一致）；
- picked 行精确快照字段 = 0/119（D6 血缘缺口）；有 30min 10:00 入场棒 111/119，缺 8/119（计入 missing_data）；
- 用代理 VWAP 对全池重评 picks 与归档一致 28/40 天，不一致 12 天（因 picked 行缺快照 VWAP，代理条件不等价；如实披露，不把它当生产复现）。

---

## 5. 统计结果（全部 resolved_only，proxy_replay，扣 base 费）

| Estimand | n / 入场日 | 均值 | 中位 | 胜率 | 标准差 | 95% CI（匹配方法） |
|---|---|---:|---:|---:|---:|---|
| 逐笔加权收益 | 242 / 100 | **−0.7835%** | −0.1271% | 46.6942% | 6.8376% | **[−1.8757%, +0.3387%]**（date-cluster bootstrap pooled trades） |
| 日等权组合收益 | 242 / 100 | **−0.2832%** | −0.2933% | 45.00% | 6.5124% | **[−1.5753%, +1.0209%]**（date-cluster bootstrap daily means） |
| 时间块敏感性 | 242 / 100 | −0.2832% | — | — | — | **[−1.6578%, +1.1067%]**（5 日循环块 bootstrap） |

- 成熟样本（入场 ≤2026-12-18）：selected 366、resolved 235；逐笔加权 −0.9037% CI [−1.9873%, +0.1946%]；日等权 −0.4284% CI [−1.7017%, +0.8482%]。结果并非只由末端未闭合样本造成。
- 额外往返成本敏感性（逐笔加权 / 日等权均值）：+10bp −0.8835% / −0.3832%；+20bp −0.9835% / −0.4832%；+40bp −1.1835% / −0.6832%；+62.172bp −1.4052% / −0.9049%；+100bp −1.7835% / −1.2832%。
- 5 元最低佣金敏感性（往返）：1 万 15.2bp、3 万 8.5333bp、5 万 7.2bp、10 万 6.908bp。
- 费用单位：买 0.0000954=0.954bp=0.00954%；卖 0.0005954=5.954bp=0.05954%；往返 6.908bp=0.06908%。
- 数据等级：`production_grade=0`、`proxy_replay=380`（降级原因：典型价代理 VWAP 206、5min 代理 VWAP 166、退出价 30min/日线代理 372、缺 1min 路径 372、入场缺棒 8）。
- 旧样本核对：原报告 437（444−7 `missing_entry_bar`）vs 独立 436（444−8 `missing_exact_entry_1000`，其中 1 行入场棒与 E1 不同）；独立闸门审计 436 行中 `low<prev_close` 104 行、开盘 gap>8% 8 行、10:00 缺 amount 436/436。

---

## 6. 机制臂（同冻结切片、同费用；全部 proxy_replay）

| 臂 | n_selected / resolved | 逐笔加权均值 / CI | 日等权均值 | 关键读数 |
|---|---|---|---:|---|
| **B0 冻结基线** | 380 / 242 | **−0.7835% / [−1.8757%, +0.3387%]** | −0.2832% | no_fill 122、missing 15、open_censored 1；exit pop_sell/horizon/sl5 = 171/39/32 |
| **B1 固定 D+1 10:00 退出** | 380 / 245 | −0.3773% / [−1.2296%, +0.4907%] | +0.1169% | 仅改退出；CI 仍跨 0；相对 B0 改善约 +0.41pp 均值但无统计显著性 |
| **B2 匹配对照** | 54 控制 / 46 | 控制组 +0.6974% / [−0.6479%, +1.9152%] | +0.4062% | 匹配 54（gap_not_held 47、not_above_vwap 7）、匹配失败 326；**配对差 +0.0046%（95% CI [−1.5295%, +2.0002%]，配对 45）**——入场机制相对同板块/超跌/缺口近似对照无正增量 |
| **B3 10:00 后回踩限价（−0.5%）** | 380 / 209 | −0.8598% / [−1.9571%, +0.2325%] | −0.1515% | 成交 216（fill rate 86.4%）；未触限价 no_fill 34，机会成本均值 **+3.4775%**（踏空的反事实赢家），不追价并非免费 |
| **B4 收益时段分解** | 380 / 242（分解 242） | 与 B0 相同 | 与 B0 相同 | 全部 `reconciled=True`；均值：D 10:00 后 **−0.2673%**、隔夜 **−0.1276%**、D+1 早盘 **+0.1139%**、残余多日 **−0.4538%**、费用拖累 **−0.0687%** |

机制裁决：现行机制“10:00 追涨后押注隔夜/次日早盘动量”在新 PIT 口径下没有可证实的正优势；B1 显示简单 D+1 10:00 退出也不显著；B2 配对差≈0 说明收益并非来自该入场机制的特异性；B3 显示回踩限价虽降低已成交价格，但未成交机会成本高；B4 显示盈利只来自 D+1 早盘 +0.11% 量级的小段，而 D 日 10:00 后与残余多日持续负贡献。不得据此新增过滤/阈值规则（任务禁止）。

---

## 7. 样本外、组合约束与恢复门槛（P2）

### 7.1 滚动时间块（描述性，非 confirmatory）

`oos_results.json` 状态 `OOS_DESCRIPTIVE_COMPLETE`，`confirmatory_oos_claim=false`，`walk_forward_rule_selection_performed=false`（本次未做参数选择/训练，仅报告历史分块；历史单一市场阶段、块内 n 小，不足以作 confirmatory OOS）：

| 块 | 区间 | selected / resolved / no_fill | 逐笔加权均值 / 95% CI | 日等权均值 / 95% CI |
|---|---|---|---:|---|
| block_1 | 07-01~08-31 | 134 / 91 / 43 | −1.4925% / [−3.2250%, +0.0990%] | −1.7000% / [−3.6443%, +0.0810%] |
| block_2 | 09-01~10-16 | 94 / 59 / 35 | −1.2566% / [−3.1749%, +0.7908%] | −0.0661% / [−2.3833%, +2.5037%] |
| block_3 | 10-19~11-30 | 89 / 52 / 36 | −0.6761% / [−3.6034%, +2.1963%] | −0.1312% / [−3.4010%, +3.0264%] |
| block_4 | 12-01~12-25 | 63 / 40 / 8 | +1.3876% / [−0.7716%, +4.0138%] | +2.3471% / [0.0834%, +4.9738%] |

只有 12 月末块为正且仅日等权 CI 下界略 >0；3 个块为负，**稳定性不成立**，且无法排除单一末端时段贡献。

### 7.2 事件驱动组合仿真（proxy_replay，非 production-grade）

- 初始现金 500,000；单票预算 100,000；日预算 400,000；现金预留 95%；100 股整手；5 元最低佣金；core.cost_model 费率；单边滑点假设 10bp；T+1；涨停买入 no_fill；跌停封死卖出延后；停牌不顺延错位；缺 10:00 早盘数据不强行卖；每票不同时加仓（`already_held_position_no_pyramiding`）。
- 结果：**总收益 −35.9139%，最大回撤 −47.1902%，闭合 221 笔**，期末持仓为 mark-to-market；内部对账 `cash+mv=equity True`、`initial+pnl=equity True`。
- 未成交 156 笔：`entry_no_fill_limit_up` 122、`below_min_lot(不足一手)` 25、`entry_bar_missing` 8、`cash_insufficient_after_slippage_and_fee` 1；未成交机会成本取同 pick 的 B0 反事实收益（不记 0）。
- 资金占用/容量：单票 10 万、日预算 40 万、top4 等权；报告期内常受现金/涨停/不足一手约束；本组合不可当作精确 OSC 收益率，也不是生产级执行证据。

### 7.3 账户对账（`portfolio_reconciliation.csv`）

| 检查 | 账户值 | 账本/期望 | 差额 | 状态 |
|---|---:|---:|---:|---|
| equity == cash + market_value | 316,113.88 | 316,113.88 | 0.00 | reconciled |
| 账户市值 vs 账本 5 只持仓市值(12-25 收盘) | 315,021.00 | 315,021.00 | 0.00 | reconciled |
| 累计权益变动 vs 账本已实现+浮动 | −183,932.12 | −125,531.70 | **−58,400.42** | **UNRECONCILED** |

结论：快照可对平，但累计差额未逐笔对账，**禁止输出 OSC 精确收益率**（`osc_exact_return_reported=false`、`osc_exact_return_allowed=false`）；原报告 −36.8% 仅作未对账风险线索。账本未实现（价格口径，未扣费）−12,427.06 元；浮动盈亏不是最终收益。

### 7.4 恢复生产门槛（P2.3）

预注册经济门槛：扣费后逐笔/日等权均值 ≥ **+0.20%** 且匹配 CI 下界 >0（约 2.9× 往返费 0.069%），冻结于结果之前。逐项判定：

- [FAIL] `oos_net_mean_above_frozen_threshold`（观测均值 −0.7835% / −0.2832% vs 门槛 +0.20%）
- [FAIL] `portfolio_estimand_ci95_lower_gt_zero`（CI 下界 −1.8757% / −1.5753%）
- [FAIL] `stability_across_time_blocks`（4 块中 3 块为负）
- [FAIL] `natural_forward_same_version_sufficient`（当前版本自然仿真仅 1 笔闭合，样本不足）
- [FAIL] `data_completeness_and_manifest`（缺 VWAP/1min，全部 proxy_replay）
- [PASS] `no_unexplained_version_mixing`（版本分层披露、不可合并）

`recovery_eligible=false`，`canary_not_authorized=true`，`production_change_authorized=false`。30 日/50 笔只是最低留痕要求，不是统计晋级条件。

---

## 8. 测试与回归

- 新增合成数据 pytest/unittest 测试共 **37** 个（`-W error::ResourceWarning -m unittest ... -v` 全部 `OK`）：
  - `test_osc_pit_rebuild1`：21 个（PIT/前视、未来闭合、浅 `dev20`、数据等级、状态/删失、费用单位、整手/最低佣金、estimand CI 匹配、双进程确定性、Manifest、revision 冲突、生产树写隔离、受保护哈希、复权/缺前收分钟显式拒绝原因）
  - `test_osc_pit_rebuild1_mechanism`：7 个（B0/B1/B2/B3 前后 10:00 边界/B4 对账、预注册先于结果、新增臂拒绝、共享冻结切片）
  - `test_osc_pit_rebuild1_portfolio`：9 个（整手/预算/现金、T+1、涨停 no_fill、跌停/停牌延后、机会成本、组合对账、版本隔离、账户未对账禁止精确收益、OOS/恢复门槛不授权生产）
- 对应既有生产纯函数测试（同命令，全部通过）：`test_cost_model` 16、`test_osc_decision_record` 14、`test_osc_days_held_calendar` 17、`test_osc_pack_v2` 9、`test_osc_prescreen_tiebreak` 3（合计 59）。
- 以上合计 **96** 个测试通过，逐命令与 tail 见 `run_20261226_a/test_results.txt` / `run_20261226_b/test_results.txt`。
- 回归：
  - `python scripts/run_regression.py --fast`：退出码 0，**0 失败**（95 条守卫层，基线外 0）。
  - 全量回归：见 §8.1 / 最终报告说明（工作区受 owner 并发进程 GUI/main/hunter 实时写入影响，按 `AGENTS.md` 仅在静止+G UI 退出窗口有效；`production_tree_write_isolation` 在 GUI 在线时的误报不收入基线、不扩大例外）。

### 8.1 全量回归环境记录（实测）

- `python scripts/run_regression.py --fast`：退出码 0，总条数 95，失败 0（基线内 0、基线外 0），耗时 6.9s，守卫层全绿。
- `python scripts/run_regression.py`（GUI 在线时首次运行）：脚本判定退出码 1；总条数 **3351**，唯一失败 4 个（7 个事件）：
  - 基线内 3 个（未变）：`test_sector_ma_weekly_macd.TestFlags.test_最后一天与状态同口径`（D: 周线滚动红柱漂移）、`test_w45_regime_board_gate.TestRealCacheFormingReplay.test_1105_1106_regime_score_version_effective_date_and_temp_artifact`（C: 历史 sha256 漂移 4 subTests）、`test_weekly_macd_scan.TestBeaconWm.test_按代码取状态且带记忆`（D: 周线红柱漂移）。
  - 基线外 1 个：`phase3.production_tree_write_isolation`。被改文件 6 个，**全部为 GUI/main 运行时文件**：`t_io/cache/daily_kline/index_sh000852.json`、`t_io/cache/overview_snapshots/market_turnover.json`、`t_io/cache/stock_tags/2026-12-26.json`、`t_io/cache/trend30_slot/2026-12-26_1530.json`、`t_io/logs/metrics.jsonl`、`t_io/logs/thread_cpu.jsonl`；另有 4 个 `external_concurrent`（`indices.json`、`gui_client_diag.jsonl`、`gui_freeze.log`、`quote_bus.json`）。耗时 351.9s。
- 按 `AGENTS.md`（2026-12-25 方案 A）判定为**环境误报**：执行时 owner 的 GUI/main/hunter 进程在线并实时写上述运行时文件；**未收进基线、未扩大审计例外清单、未修改 run_regression.py**。
- **停 GUI 后重跑确认（实测）**：GUI/main 进程退出、工作区静止后重跑 `python scripts/run_regression.py`：退出码 **0**，总条数 3351，唯一失败 3 个（6 事件）**全部在既存基线内**，基线外新增 **0**，守卫层失败 0，`production_tree_write_isolation` **通过**，耗时 333.8s → 确认第一次唯一基线外失败为 GUI 在线环境误报，失败集 ⊆ 基线。
- 本研究自身写隔离已由 `test_research_run_does_not_write_production_tree`（拦截全部写模式 `open`，断言只写 `out_dir`）与 `--fast` 通过证明。
- 全量命令、计数与 tail 已记录到 `run_20261226_a/test_results.txt` 与 `run_20261226_b/test_results.txt` 的 `### regression` 节。

---

## 9. 局限与未决问题

1. 全部 380 笔交易仅 `proxy_replay`：历史分钟缓存无 `amount`（无生产 VWAP）、无 1min 可成交路径；生产快照 picked 行缺 bar 字段。
2. 30min/5min 覆盖按股票不同（部分止于 12-04 等）；缺棒显式记 `missing_data`/停牌，但样本可能受覆盖选择影响。
3. 14:50 止损/到期以 15:00 收盘近似；10:00 买入以 10:00 收盘价近似；未建模盘口冲击/真实滑点；组合滑点 10bp 仅为假设。
4. 10:00 涨停封死 no_fill 按“收盘=涨停价且 high=close”判定，保守但非盘口队列测量；极少数盘中触板后开板情形未细分。
5. 产线 `decision_*.json` 快照缺 picked 行 bar 字段（D6 血缘缺口）——建议后续生产决策落盘补全 picked 行 low/close/vwap/prev_close/ma20/open_gap，以便未来 research 直接复现，不涉及交易逻辑改动，需 owner 另行授权。
6. 账户累计差额 −58,400.42 元未逐笔对账（D8）——对账完成前任何“OSC 精确收益率”表述禁止。
7. 当前版本自然仿真仅 1 笔闭合，不足以评估现行版本；本任务未做任何暂停/降仓/恢复动作。

---

## 10. 需 owner 决定的事项

仅限：是否进入**独立前向 / 小仓 canary 审核**（先补数据：冻结 1min/amount 来源、可成交路径、完整审计落盘与逐笔账户对账；并明确新版本冻结与预算/停止/回滚方案），以及是否授权生产决策快照补全 picked 行字段、账户逐笔对账排查。**本任务不替 owner 做决定，也未授权任何生产变更。**
