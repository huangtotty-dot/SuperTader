# OSC-PIT-REBUILD-1-FIX2：整改结果与增量裁决

> 完成日期：2026-12-27（任务书冻结 2026-12-26）
> 版本：`osc-pit-rebuild-1-fix2-v1`
> `research_only=true`
> `production_change_authorized=false`
> `production_ready=false`
> 父 revision：`run_20261226_fix01_a`
> 新 revision：`run_20261226_fix02_a` / `run_20261226_fix02_b`
> 范围：只闭合 F5.1（组合输入 Manifest 哈希血缘）与 F7.1（结构预取测试夹具／回归阻断），并修正 FIX1 文档两处表述（DOC-1／DOC-2）。不重做统计研究、不扫参、不恢复生产。

---

## 1. 最终状态

- **FIX2 增量整改完成，验收状态：`RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW`**（仅表示研究审计字段可追溯、回归阻断闭合，供 owner 审核）。
- **`production_change_authorized=false`；`production_ready=false`；`canary_not_authorized=true`；`recovery_eligible=false`。**
- 全部 380 笔 selected 仍为 `proxy_replay`，`vwap_exact_ratio=0.0`、`minute_path_1min_ratio=0.0`；**当前没有生产级正期望证据，恢复条件未满足，不得恢复生产或 canary。**
- 账户累计未解释差额仍为 `−58,400.42447092121` 元（`UNRECONCILED`）；`osc_exact_return_allowed=false`、`osc_exact_return_reported=false`，禁止输出 OSC 精确收益率。
- FIX1 已通过项 **F1／F2／F3／F4／F6 未重做，沿用已验收结论**。

---

## 2. 修改文件清单、diff 摘要与生产零变更证明

### 2.1 本轮修改文件

| 文件 | diff 摘要 |
|---|---|
| `scripts/experiment/osc_pit_rebuild1_20261226.py` | ① 新增 `_frozen_manifest_path()` 唯一清单入口（`frozen_input_manifest.json` 优先、旧名 `freeze_manifest.json` 兜底、两者皆无显式 `FileNotFoundError`），`_apply_frozen_globals()` 与 `build_real_bundle()` 共用该入口；② `freeze_info["manifest_sha256"]` 由实际清单文件运行时计算并校验格式；③ `bundle["freeze_manifest_sha256"]` 改为 `freeze_info.get("manifest_sha256")`（同源同值，失败时留 `freeze_manifest_error`，不再吞异常留空值）；④ `PARENT_REVISION="run_20261226_fix01_a"`；⑤ 新 run 目录复制 FIX2 验收参考脚本/结果并在 manifest.artifacts 登记。 |
| `core/osc_pit_rebuild1.py` | ① `DEFAULT_CONFIG` 升级为 `version_id=osc-pit-rebuild-1-fix2-v1`、`prereg_id=osc-pit-rebuild-1-fix2-prereg-v1`；② 新增 `is_valid_sha256_hex()`、`validate_input_manifest_hash()`、`resolve_input_manifest_sha256()`（`freeze_info` 与旧字段同源校验；缺失/空/非法格式/与清单不匹配/清单不可读/上游 error → 返回失败原因）；③ `portfolio_summary.json` 写 `input_manifest_sha256`、`input_manifest_sha256_valid`，失败时写 `input_manifest_sha256_error`；④ `summary.json` 写同源哈希/错误并进入 `blocked_reasons`；⑤ 清单哈希失败时 `final_status=BLOCKED_DATA`（失败关闭，不出 READY）。**收益、成交、退出、费用、样本状态与恢复门槛语义零改动。** |
| `tests/phase3/test_osc_pit_rebuild1.py` | 新增 1 项：`test_fix2_frozen_manifest_path_single_source`（22 → 23）。 |
| `tests/phase3/test_osc_pit_rebuild1_portfolio.py` | 新增 `TestFix2F5InputManifestHash` 6 项（16 → 22）：`freeze_info` 哈希流入 summary、旧字段同源必须一致、审计校验拒绝 `None`/空/非64位小写hex/错值、非法或错值 `BLOCKED_DATA`、清单缺失/不可读/上游错误 `BLOCKED_DATA`、`resolve_input_manifest_sha256` 同源。既有组合约束测试全部保留通过。 |
| `tests/phase3/test_struct_prefetch_equivalence.py` | `_daily()` 日期轴改为固定起点 `pd.bdate_range(start=pd.Timestamp("2025-12-25"), periods=n)`，构造前硬断言 `assert len(dates) == len(px) == n`；保留 FIX1 全部隔离措施与断言，未改 `_cmp()` 语义。 |

未修改：`scripts/run_regression.py`（基线/例外均未动）、`core/position_structure_feed.py`、`core/chart_cache.py`、`core/market_data.py`、OSC 生产买侧/卖侧/top4/排序/预算/委托/通知/配置/账本/运行状态文件、旧 run 目录、冻结输入、FIX1 任务书与裁决文档。未安装/升级/降级任何依赖。

### 2.2 生产零变更证明

- OSC 生产关键文件哈希与 FIX1 记录逐一一致（本轮两侧 manifest 的 `code_files`，且 `manifest_code_hashes_current` 独立检查 7/7 通过）：
  - `core/cost_model.py 4777fa15fe9f9df0a2261397ab5c2361a76e7acd45585a1bf5cc034a16a93140`（3,703 B）
  - `decision.py b108de7491659c350346625acb0c9c0a04a97c6abd1861834c85615566be226e`（13,593 B）
  - `executor.py cc1ed8e98cb1fdd79acaa10c888c4d51fecc209abf7f508ab991a23b01873e29`（100,870 B）
  - `prescreen.py 73c39102ef07408ee7ea1795538264c9a61b04844edf89f647f56571d9465ca6`（23,210 B）
  - `hooks.py e5e38f8718317e088e77f97b0ff2439bb7f553c09d580c3b853b6a2fae38a878`（200,721 B）
  - 仅研究侧两文件变化：`core/osc_pit_rebuild1.py 47d6dae8b27cd669ced7059c7000b64bd3196863bc8d34d52ebbb5b288a3244b`（243,234 B）；`scripts/experiment/osc_pit_rebuild1_20261226.py 9daf99917c854efc64ef460a9dc8bafbc5a71017c0c1b853bcb1759b37da6f3a`（41,842 B）。
- `t_io/state/trade_history_ledger.json` 仍为任务开始前 owner 既有未提交改动（本轮未写账本、未改账）；`core/eod_research_chain.py` 亦为 owner 既有改动。
- 本轮未创建/修改 KILL_SWITCH、未停开新仓、未执行任何真实或模拟委托、未重启任何生产进程。
- 说明：首次全量回归尝试（见 §5.4）中，运行中的 OSC 实盘策略进程与既有回归测试的当日冷缓存写入被生产树审计记录为文件变化（见该节清单）；FIX2 代码与命令未主动写生产树，第二次全量在工作区静止窗口运行且审计 0 违规。未扩大审计例外、未把该现象收入基线。

---

## 3. F5.1 组合输入 Manifest 哈希血缘（已闭合）

### 3.1 根因与最小修复

根因：runner 已在 `freeze_info` 读取 `frozen_input_manifest.json` 并算出正确哈希，但后续仍尝试读取不存在的 `freeze_manifest.json`，异常被吞后 `bundle["freeze_manifest_sha256"]` 留空，`portfolio_summary.json.input_manifest_sha256=null`。

修复：
1. `scripts/experiment/osc_pit_rebuild1_20261226.py:101` 新增唯一入口 `_frozen_manifest_path()`；`593-616` 区域 `freeze_info` 从实际清单计算并校验 `manifest_sha256`（失败记录 error，不静默）；`698` 处 `bundle["freeze_manifest_sha256"] = freeze_info.get("manifest_sha256")` 同源同值。
2. `core/osc_pit_rebuild1.py:2108-2171` 新增 `is_valid_sha256_hex / validate_input_manifest_hash / resolve_input_manifest_sha256`；`4259-4315` 区域将解析结果写入 `portfolio_summary.json` 与 `summary.json`，异常时 `final_status=BLOCKED_DATA` 并写入 `blocked_reasons`。
3. 哈希运行时从实际文件计算，代码无硬编码参考值。

### 3.2 预期哈希、实际哈希与异常分支

- 冻结目录：`t_io/validation/osc_pit_rebuild1/frozen_inputs/fi-fb6651a54e306a3c/`（13,375 文件，1,721,784,159 B，content_digest `fb6651a54e306a3cb51700f3689564b51f72708390067823ff6d77067938e915`）。
- 实际 `frozen_input_manifest.json` SHA256 = **`7c452fe61573579bc69c17c6b2dec430e9976f59bd422e6ec8104d5637180f0c`**（与任务书验收参考一致）。
- A/B 两 run 的 `portfolio_summary.json.input_manifest_sha256`、`summary.json.input_manifest_sha256`、`summary.json.frozen_input_info.manifest_sha256` 均等于上述实际值；`input_manifest_sha256_valid=true`，无 `input_manifest_sha256_error`。
- 异常分支测试（`tests.phase3.test_osc_pit_rebuild1_portfolio.TestFix2F5InputManifestHash`，6 项）：
  - `None`、空串、`"abc"`、63/65 位、大写十六进制、非 hex、前后空白、换行 → 校验 False，产 `BLOCKED_DATA`；
  - 与清单实际哈希不匹配（`0…0`）→ `BLOCKED_DATA`，`input_manifest_sha256=null`、`_valid=false`、带 error；
  - 若保留旧字段 `freeze_manifest_sha256`，必须与 `freeze_info["manifest_sha256"]` 同值，不同值 → `BLOCKED_DATA`；
  - 清单路径缺失 / 文件不存在不可读 / 上游已记录读取 error → `BLOCKED_DATA`，不产出 READY；
  - 清单入口 `_frozen_manifest_path()` 新名优先、旧名兜底、均无抛 `FileNotFoundError`（`test_fix2_frozen_manifest_path_single_source`）。

---

## 4. F7.1 结构预取测试夹具与回归阻断（已闭合）

### 4.1 根因

`tests/phase3/test_struct_prefetch_equivalence.py::_daily()` 原用 `pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=260)`；在任务书记录的 Kimi 环境（Python 3.12.16 / pandas 3.0.2，2026-12-26 为周六）实测 `len(dates)=259` 而 `len(px)=260`，构造 DataFrame 抛 `ValueError: All arrays must be of the same length`，继而触发次生 provider 兜底/tearDown 失败。

### 4.2 修复

- 日期轴改为确定性构造 `pd.bdate_range(start=pd.Timestamp("2025-12-25"), periods=n)`，与运行日/周末/节假日/Timestamp.today() 解耦；构造前硬断言 `assert len(dates) == len(px) == n`（无 zip/截断）。
- 保留 FIX1 全部隔离措施：`core.market_data.get_provider` 抛错桩、`chart_cache.write_daily_history/save_minute_history` 抛错桩、`tearDown` 断言 provider 调用 0 与真实缓存写 0、测试前后生产缓存/弱强账本/`trade_history_ledger.json` 元数据不变断言、`external_concurrent` 单独报告、`_cmp()` 逐元素等价语义不变。
- 未修改 `core/position_structure_feed.py`、`core/chart_cache.py`、`core/market_data.py`，未删除/跳过/弱化断言，未改基线。

### 4.3 专项实测（本机默认 `python`：`C:\Users\Lenovo\AppData\Local\Programs\Python\Python311\python.exe`）

- `python -m unittest tests.phase3.test_struct_prefetch_equivalence -v` → **5 tests OK（3.192s，exit 0）**：`test_不写生产缓存与账本`、`test_腾讯空则回退tushare`、`test_逐元素等价`、`test_预取只取两次且参数一致`、`test_预取后不再出网`；provider 调用 0、真实缓存写 0、生产账本变化 0。
- OSC 目标测试（均 `-W error::ResourceWarning`）：
  - `test_osc_pit_rebuild1` 23 tests OK；`test_osc_pit_rebuild1_mechanism` 12 tests OK；`test_osc_pit_rebuild1_portfolio` 22 tests OK；既有 5 模块（cost_model／osc_decision_record／osc_days_held_calendar／osc_pack_v2／osc_prescreen_tiebreak）59 tests OK。
  - 合计 **116 项通过**（FIX1 109 + 本轮新增 7：1 项 runner 清单入口 + 6 项 F5.1 哈希血缘；旧测试无删除）。
- fast 回归：`python scripts/run_regression.py --fast` → **exit 0，95 条，失败 0（基线外 0），7.9s，守卫层全绿**。
- 全量回归：`python scripts/run_regression.py` → **exit 0，3396 条，3 个唯一失败（6 失败事件）全部基线内，基线外新增 0，守卫层失败 0，耗时 357.9s**；`production_tree_write_isolation` 通过、`test_struct_prefetch_equivalence` 通过；详见 §5。

---

## 5. 回归环境、实测与日志

### 5.1 环境（如实记录）

- OS：Windows 10 Pro 10.0.19043；工作目录 `E:\superTrader`。
- 本机默认 `python`：`C:\Users\Lenovo\AppData\Local\Programs\Python\Python311\python.exe`，**Python 3.11.9**，**pandas 1.5.3**，numpy 1.26.4，pytest 9.1.1。
- 任务书 §4.1 记录的 Kimi 环境为 Python 3.12.16 / pandas 3.0.2；本机不存在该解释器（`py -0p` 仅 3.11）。按 §4.4.5 如实记录当前默认解释器实测结果并声明 3.11.9 实测；未安装/升级/降级依赖。
- 回归窗口要求：无并行改码、无并行写工作区任务、GUI／生产主循环不写工作区。全量回归仅在静止窗口运行；运行期间未编辑工作区。

### 5.2 fast 回归

- 命令：`python scripts/run_regression.py --fast`
- 结果：exit 0；总条数 95；唯一失败 0（失败事件 0）；基线内 0、基线外 0；守卫层失败 0；耗时 7.9s；"✅ 守卫层全绿"。
- 日志：`.agent_tmp/osc_pit_fix2_fast_regression_20261227.log`

### 5.3 全量回归（验收采用：第二次，工作区静止窗口）

- 命令：`python scripts/run_regression.py`（时间 2026-12-27 12:31–12:38 +08:00）
- 结果：
  - **exit code = 0**
  - 总条数 **3396**
  - 唯一失败 **3**（失败事件 6，subTest 同 id 合并）；**基线内 3，基线外新增 0**
  - 守卫层失败 0（基线外 0）；集成层失败 3（全部基线内）
  - `production_tree_write_isolation` = **通过**；`test_struct_prefetch_equivalence` = **通过**
  - 耗时 357.9s；脚本判定 "✅ 通过：失败集 ⊆ 基线"
- 基线内既存失败（未修改、未跳过、未豁免）：
  1. `phase3.test_sector_ma_weekly_macd.TestFlags.test_最后一天与状态同口径`（D：603028 周线滚动红柱漂移）
  2. `phase3.test_w45_regime_board_gate.TestRealCacheFormingReplay.test_1105_1106_regime_score_version_effective_date_and_temp_artifact`（C：历史 sha256 漂移，4 subTests）
  3. `phase3.test_weekly_macd_scan.TestBeaconWm.test_按代码取状态且带记忆`（D：周线红柱漂移）
- 日志：`.agent_tmp/osc_pit_fix2_full_regression_20261227b.log`

### 5.4 第一次全量尝试（环境不静止，未采信）

- 命令同上，时间 2026-12-27 12:10–12:17 +08:00，耗时 407.7s。
- 结果：总条数 3396；唯一失败 4（事件 7）——基线内 3、**基线外 1：`phase3.production_tree_write_isolation`**。
- 审计清单：created `t_io/cache/stock_tags/2026-12-27.json`、`t_io/cache/trend30_slot/2026-12-27_1530.json`；deleted `t_io/cache/stock_tags/2026-12-26.json`、`t_io/cache/trend30_slot/2026-12-25_1530.json`；modified `execution/auto/gmcache/backtrace.jsonl`、`execution/auto/logs/strategy_20261227.log`、`t_io/cache/sector_box.json`、`t_io/logs/auto_backtrace.jsonl`；external_concurrent `t_io/state/quote_bus.json`。
- 归因（独立探针核实，非 FIX2 代码）：① 当时存在运行中的 OSC 实盘策略进程（PID 25264，掘金 `gm_main.py` MODE_LIVE），在 12:11–12:25 间写入运行日志/回执（后续 12:25:10 探针捕到 `ORPHAN_FILL` 追加）；② 2026-12-27 当日键生产缓存尚未预热，既有回归用例在当日首次运行时写入 `stock_tags`/`trend30_slot`/`sector_box`。两者均非 FIX2 改动所致。
- 处置：按任务书 §4.4.1–3 与 `AGENTS.md` 在线误报纪律，判为工作区非静止（环境不满足），**不采信、不改基线、不扩审计例外**；保留日志 `.agent_tmp/osc_pit_fix2_full_regression_20261227.log`。当日缓存预热后于 12:31–12:38 静止窗口复跑即 §5.3 通过。

### 5.5 说明

- 任务书 §4.3 提到 FIX1 报告所称 3365/exit 0 无法复现；`FIX1` 日志 `.agent_tmp/osc_pit_fix1_full_regression_20261226.log` 实为 Kimi 环境（3385 条/24 基线内/3 基线外）。本报告不沿用历史通过日志，仅记录本轮真实解释器命令输出。
- 基线已过时列表（本次已绿的 24 项 pytest/环境类基线）未清理，按任务书禁止修改基线要求保持原样。

---

## 6. 新 A/B revision、身份与数值零漂移

### 6.1 身份

- A/B：`t_io/validation/osc_pit_rebuild1/run_20261226_fix02_a/`、`run_20261226_fix02_b/`
- 父 revision：`run_20261226_fix01_a`；版本 `osc-pit-rebuild-1-fix2-v1`；两 run 使用同一冻结目录 `fi-fb6651a54e306a3c`。
- 输入：13,331 条输入记录全部实际路径在工作区内（outside=0），哈希逐条匹配；冻结目录 13,375 文件全量哈希与 content_digest 独立重构一致。
- Git 身份：commit `75127036e8ee093106abdd42da8dc5ca60fe2a4d`，dirty=true（含 owner 既有改动与 FIX2 新增文件；manifest 记录全部关键代码 SHA256）。
- A/B 核心统计产物逐字节一致：`core_digest = 7499085141e6d272b9e31baf3af20bbaaefe6bc62239c07e7c1c6b600a645ede`；`preregistration_sha256 = 3ef4a8525e0cc585d833edbc0447922dca67bbf3d2e1cd52527f1dadc67ef0d6`；`deterministic_digest.txt` identical=true、differing_components=none；原始字节差异仅 `run_manifest.json`、`summary.json`。
- `manifest_digest`：A `a64e1b2ff2160a4cfd4ef7a804c4611673d77ac1fa8d113b8aeacb8c2746c498`；B `3babfeebd06a152c8715d9149507e5109a91c953326d2a74d72fec9ee172e703`（因 `run_id` 不同属预期；核心 payload 摘要一致）。
- `core_digest` 相对 FIX1 变化仅来自 `version_id/配置/预注册` 版本字段（payload 组件差异：arms/config_hash/preregistration_sha256/statistics 中版本标识），数值语义零漂移（下表）。

### 6.2 数值零漂移对照（FIX1 参考 = FIX2 A = FIX2 B）

| 指标 | 任务书参考 | FIX2 A/B 实测 | 核对 |
|---|---:|---:|---|
| selected | 380 | 380 | 一致 |
| B0 resolved / no_fill / missing_data / open_censored | 242 / 122 / 15 / 1 | 242 / 122 / 15 / 1 | 一致 |
| B0 扣费逐笔均值 | −0.7835011684% | −0.7835011684296143% | 一致 |
| 组合 fills / closed / no_fill / open | 445 / 221 / 156 / 3 | 445 / 221 / 156 / 3 | 一致 |
| 最终现金 | 35,520.56655420004 元 | 35520.56655420004 | 一致 |
| 最终权益 | 320,430.5665542 元 | 320430.5665542 | 一致 |
| 总收益 | −35.91388668915999% | −35.91388668915999% | 一致 |
| 最大回撤 | −47.19024727327765% | −47.19024727327765% | 一致 |
| 已实现盈亏 | −170,789.41809100012 元 | −170789.41809100023 | FIX1/FIX2 逐位相同；与参考差 1.1e-10 元（相对 6.4e-16）为展示舍入 |
| 未实现盈亏 | −8,780.015354800014 元 | −8780.015354800014 | 一致 |
| 总费用 | 12,379.4334458 元 | 12379.433445800008 | 一致（展示精度） |
| 账户累计未解释差额 | −58,400.42447092121 元 | −58400.42447092121 | 一致且仍 UNRECONCILED |

另：F1（B4 加和残差最大 1.2434e-14 pp）、F2（共同 242 笔，配对差均值 +0.4292424050 pp，日期整簇 CI [−0.0511761819%, +0.9304682566%]）、F3（`observed=null`、`na_reason=confirmatory_oos_not_available`、三 estimand 全查、`recovery_eligible=false`）、F4（冻结文件/输入哈希全匹配）、F6（S0/S1、pool_source、血缘）经 21 项独立验收检查全部通过，结论未变。

---

## 7. 产物级独立核验（可由 Kimi 重跑）

- 验收脚本：`python .agent_tmp/osc_pit_fix2_acceptance_checks.py`（只读；21 项检查，输出 `.agent_tmp/osc_pit_fix2_acceptance_checks.json`）。本轮结果：**21/21 PASS，0 失败**；新 run 内已复制参考副本 `reference_osc_pit_fix2_acceptance_checks.py/.json` 并登记 manifest.artifacts。
- 验收脚本覆盖：
  1. `f5_portfolio_summary_input_manifest_hash_present`：A/B `portfolio_summary.json.input_manifest_sha256` 为合法 64 位小写 hex，且等于 run 内与实际冻结目录 `frozen_input_manifest.json` 的 SHA256、`summary.json`/`frozen_input_info` 同值、`parent_revision=run_20261226_fix01_a`、`version_id=osc-pit-rebuild-1-fix2-v1`、`final_status=RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW`；
  2. `f5_portfolio_daily_summary_recompute` / `f5_portfolio_fill_cash_position_constraints_replay` / `f5_closed_open_nofill_details_recompute`：由 `portfolio_daily/fills/closed_trades/no_fill/open_positions.csv` 独立重算最终现金/权益/收益/回撤/费用/成交持仓计数与 T+1/整手/不加仓/单票与每日预算约束；
  3. B0/B1/B4、S0/S1、pool_source 汇总与 FIX1 参考逐项一致（`f1_*`/`f2_*`/`f5_mechanism_*`/`f6_*`）；
  4. `f3_no_production_or_canary_authorization`：`recovery_eligible=false`、`production_ready=false`、`production_change_authorized=false`、`canary_not_authorized=true`；
  5. `f5_reconciliation_scopes_and_exact_return_gate`：账户累计差额 −58,400.42447092121 元 `UNRECONCILED`，`osc_exact_return_reported=false`。
- 人工复核命令示例：
  ```bash
  python -c "import hashlib,json,pathlib; p=pathlib.Path('t_io/validation/osc_pit_rebuild1/frozen_inputs/fi-fb6651a54e306a3c/frozen_input_manifest.json'); h=hashlib.sha256(p.read_bytes()).hexdigest(); ps=json.loads(pathlib.Path('t_io/validation/osc_pit_rebuild1/run_20261226_fix02_a/portfolio_summary.json').read_text(encoding='utf-8')); print(h, ps['input_manifest_sha256'], h==ps['input_manifest_sha256'])"
  ```
- 交付文件：两 run 各 33 项 artifacts（FIX1 全部核心产物与组合/机制原始明细 + 新 `run_manifest.json`、`regression_results.txt`、`fix2_acceptance_matrix.md`、验收参考副本等）。

---

## 8. DOC-1／DOC-2 修正

### DOC-1：B1-only 示例代码（更正 FIX1 裁决第 74 行）

FIX1 裁决文档第 74 行“`non_common_list` 保留 600003 等 3 笔 b1_only”与实际产物不符。**实际 B1-only 三笔为：**

| date | code |
|---|---|
| 2026-12-09 | 605299 |
| 2026-12-22 | 600518 |
| 2026-12-23 | 600328 |

完整 `non_common_list`（138 条，含上述 3 笔 b1_only 与 135 笔 both_non）见产物：
`t_io/validation/osc_pit_rebuild1/run_20261226_fix02_a/paired_mechanism_stats.json`（`run_20261226_fix02_b` 同）。

未修改原始 CSV，也未把三笔并入共同样本；F2 结论不变（common=242；配对差均值 +0.429242%，日期整簇 95% CI [−0.051176%, +0.930468%]，仅表述“未检出明确差异”）。

### DOC-2：block_3 CI 措辞（更正 FIX1 裁决第 144 行）

FIX1 裁决文档第 144 行将“重建池在后两块”统一描述为“CI 极宽”。实际：

- block_3 重建池：`n=6`，`mean=+2.878181%`，95% CI `[+1.922256%, +4.424525%]`；**区间并未跨 0**。但仅 6 笔，样本极小、估计脆弱，不能外推，不得改写为确定盈利证据。
- block_4 重建池：`n=12`，`mean=+2.310113%`，95% CI `[−1.428727%, +9.318329%]`；**CI 跨 0**。
- 快照池：block_3 `n=46`（selected 71）`−1.139727%` CI `[−4.318111%, +1.960651%]`；block_4 `n=28`（selected 48）`+0.992203%` CI `[−1.345282%, +3.242021%]`，仍负/不显著。

修正表述：**block_3 重建池仅 6 笔，样本极小、估计脆弱，不能外推；其 CI 未跨 0。block_4 重建池 CI 跨 0。快照池及整体恢复结论不因该措辞修正而改变。** 不重选时间块、不调参。

---

## 9. 假设已关闭、未变更的结论

- **F1～F4、F6**：FIX1 已通过结论原样保留，本轮未重做、未重选、未弱化。
- **全部 380 笔仍为 proxy_replay**；无 production-grade 证据；`production_ready=false`。
- **恢复门槛**：`all_conditions_passed=false`、`recovery_eligible=false`、`production_change_authorized=false`、`canary_not_authorized=true`。
- **账户对账**：累计未解释差额 −58,400.42447092121 元 `UNRECONCILED`；`osc_exact_return_allowed=false`、`osc_exact_return_reported=false`。
- **唯一生产裁决不变**：当前没有生产级正期望证据，恢复条件未满足，不得恢复生产或 canary。

---

## 10. 仍需 owner 决定的事项（仅建议，不替 owner 决定）

1. 是否进入独立前向 / 小仓 canary 审核（前置：补 1min/amount 真实成交路径、生产级 VWAP、宇宙 as-of 冻结、账户逐笔对账、生产快照 picked 行字段完整性），以及是否另开任务修补对应生产侧数据层。
2. 是否另行授权修复本轮观察到的既有回归环境问题：当日冷缓存首次运行时的既有测试生产缓存写入（`stock_tags`/`trend30_slot`/`sector_box`），以及全量回归期间需确保 OSC 实盘策略进程不写工作区（本轮以静止窗口复跑通过，未改基线/例外）。该事项不属于 FIX2 授权范围。

---

## 11. 边界声明

- 未扫参、未新增机制臂、未修改 no_fill/missing_data/open_censored 处理、未把未闭合/缺数据收益填 0。
- 未恢复生产、未创建/修改 KILL_SWITCH、未停开新仓、未执行任何真实或模拟委托。
- 未修改真实账户账本（`trade_history_ledger.json` 保持 owner 既有状态），未用改账消除累计差额。
- 未提交 Git、未上传仓库。
- 未覆盖旧 run、冻结输入、FIX1 任务书与裁决文档及只读复核证据。
- 未安装/升级/降级依赖。
- 审计闭环不等于策略盈利或生产许可。
