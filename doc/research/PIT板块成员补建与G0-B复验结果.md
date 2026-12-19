# 2026-12-18 OSC INTRADAY-RESIDUAL-1：PIT 板块成员补建与 G0-B 复验结果

> 任务书：`doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_PIT板块成员补建与G0-B复验_任务书_DeepSeek.md`  
> 产物目录：`t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218/`  
> 执行范围：仅阶段 P0 来源盘点与可恢复性裁决；**未运行 P1/P2/P3，未运行 J1 收益，未调参，未改生产**。  
> 冻结配置语义 SHA256 已核对：`8ea516784846638f7314b4f269084ee36bae862426a313b8e2efedd184b0f4de`（`config.json` 去 `config_sha256` 后的规范哈希与 `core.osc_intraday_residual_1.config_hash()` 一致）。

---

## 1. 一句话状态

**`UNRECOVERABLE_PIT` —— 无法用入场日当时可见、完整且可追溯的数据重建 42 笔持仓所属板块的 PIT 成员；没有来源同时证明完整代码—板块分类、运行时使用、当日 `category_merge`/生成代码版本与自定义分类逐股同义，因此按任务书第五节在 P0 停止。**

- 可恢复样本：**0 / 42**；
- 不可恢复样本：**42 / 42**；
- `performance_executed=false`、`performance=null`、`formal_challenger_authorized=false`、`production_change_authorized=false`。

---

## 2. 42 笔来源恢复、成员完整性与冻结窗口覆盖

- 共同样本：`t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv` **42** 个唯一 fresh 键（pop 19／非 pop 23），22 个入场日 `2026-10-20`～`2026-12-10`；未增删、未替换。
- 冻结配置：`config_hash_ok=true`、`core_config_hash_ok=true`、`sample_ok=true`。

### 2.1 来源盘点规模

- 来源清单 `source_inventory.csv`：**213** 行；其中历史/编辑前/归档/清洗等 watchlist 快照文件 **186** 个，另有 `daily_summary.json`、`sector_breadth.json`、prescreen 归档、日行情快照、Git 候选（22 个入场日）与外部通用分类来源各条目。
- 逐仓可恢复性 `sample_recoverability.csv`：42 行，**recoverable=true 为 0**，`complete_pit_membership_source_found=false` 为 42/42。

### 2.2 三条恢复路线裁决

| 路线 | 状态 | 关键证据 |
|---|---|---|
| **A 当时归档的完整运行输入/输出** | `FAIL` | 186 个备份/归档文件中，入场日当天存在的备份均为事后编辑前副本或旧归档复制（例如 11-18 15:06、11-19 15:29、12-08 13:10/13:20 均在开盘后）；即使较早备份在物理时间上早于某入场日，也无运行时使用日志/输入哈希/锁版证据。所有来源均缺当日有效 `category_merge` 与 `DataLoader`/归并代码版本哈希；证明“内容完整 + 入场日运行时使用”的完整快照 **0** 个。 |
| **B 可确定复现的历史输入组合（Git 候选）** | `FAIL` | 22 个入场日截点（09:31）前最近相关 Git 提交中，**18/22** 日有 watchlist 文件，**4/22** 日无文件（已被 `949c40b` 解跟踪）；18 个有文件的日期中，目标板块股票数与当日 `daily_summary.股票数` 完全匹配仅 **2/22** 日，全板块计数匹配 **0/22** 日（例如 2026-10-30 大消费 Git 重建 144 vs 归档 160；2026-12-03 大消费 209 vs 496；2026-12-04 网络安全 38 vs 40）。`stock_hunter/config.json` 未入 Git，无法锁定当日 `category_merge`；按任务书，Git 提交时间只能作为线索，不能证明入场日运行时使用。 |
| **C 外部历史成分数据** | `UNAVAILABLE` | 通用申万/中信行业、当前东财概念、当前同花顺概念或名称相似板块，未证明与选股猎手自定义板块（大消费、华为产业链、物理AI等）逐股同义且历史版本一致，不采用。 |

- 冻结窗口 D+1～D+5 成员冻结：因入场日完整成员来源 **0/42**，**0/42** 可进入冻结；未进入 P1 生成 `membership.csv`，未用当前/事后名单回填，未缩减分母。

---

## 3. 分钟补齐规模、失败清单与统一口径审计

- **P2 未执行**：分钟新增抓取 **0** 只、**0** 行；未生成 `minute_manifest.json`、`minute_failures.csv`、`member_minute_coverage.csv`、`overlap_conflict_audit.json`。
- 原因：P0 未形成合规恢复路径，任务书要求立即停止；在完整 PIT 冻结成员表不存在时补拉分钟无合法分母，且禁止先跑部分样本。
- 现有统一 overlay（上一轮 repair 的 922 只候选代码，3,249,537 行）只覆盖候选代码而非完整板块成员，不能作为本轮完整成员分钟来源；原冻结要求“任一冻结成员缺必要棒即 invalid、不得用 0/缩分母”保持不变，本轮未发明停牌豁免或任何新口径。
- 因此本轮未进入分钟数据审计、公司行动/价格基/成交单位/一字棒/重叠冲突的本轮补建环节；相关既有 overlay 审计留档保留在原 repair 目录，未修改。

---

## 4. G0-B 逐项判定

| 必要条件 | 判定 | 说明 |
|---|---|---|
| 1. 共同 42 键无增删替换、全部 fresh | 通过 | 42 唯一键，pop 19／非 pop 23，fresh 全部为 true；冻结配置哈希未变 |
| 2. 42/42 入场日板块有完整、同义、时间有效 PIT 成员来源 | **失败** | 完整可证明来源 0/42；路径 A/B/C 均失败 |
| 3. 42/42 成员代码集合通过对账与偏差审计 | **失败** | 无合法成员表；Git 候选仅 2/22 日目标板块计数匹配、0/22 日全板块匹配 |
| 4. 42/42 研究窗口使用入场日冻结成员 | **失败** | 无入场日冻结成员；冻结窗口 0/42 |
| 5. 每样本每信号时点冻结成员及必要棒 100% 覆盖 | **未执行/失败** | P2 未启动；无完整成员分母 |
| 6. 缺失、重复、公司行动、价格基、停牌、单位均按原规则处理 | **未执行** | 无本轮成员/分钟补建；不静默剔除或填 0 |
| 7. 配置哈希不变、全输入/代码/成员/分钟清单哈希、重复运行一致 | **部分/失败** | 配置哈希不变、重复运行确定性摘要一致；但成员与分钟清单不存在，无法满足全套清单条件 |
| 8. `performance_executed=false`、`performance=null`、绩效表不存在或空表头 | 通过 | 未生成 `signals.csv`/`pairs.csv`/`exit_audit.csv`/`ablation_pairs.csv` 任何绩效表；`performance=null` |
| 9. `formal_challenger_authorized=false`、`production_change_authorized=false` | 通过 | 两者均 false |

**最终状态：`UNRECOVERABLE_PIT`**（不允许写 `G0B_PASS_DATA_ONLY`、`HISTORICAL_MECHANISM_SUPPORTED`、challenger 或生产放行）。

---

## 5. 测试实跑结果与复现

- 新增测试：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1_pit_rebuild -v` → **9 项全部通过**：
  1. 当前/后续名单变化不得改写入场日冻结集合；
  2. 候选来源无 PIT 时间/运行证据不能进入正式成员表；
  3. 只有日期无时刻或晚于 09:31 的快照被时间规则拒绝；
  4. 成员数相等但代码集合不同仍对账失败；
  5. 少成员/少必要棒/重复棒使覆盖失败（不缩分母）；
  6. 缺失不填 0、warmup 不得当安全；
  7. 42 键与冻结配置哈希不被补建过程改变；
  8. P0 失败时不生成收益/P1/P2/P3 产物且授权标志 false；
  9. 同一输入确定性摘要稳定。
- 既有专项测试：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 -v` → **11 项全部通过**。
- 架构守卫：`python scripts/run_regression.py --fast` → **83 项，失败 0，守卫层全绿**。
- 确定性摘要：`3f56ee7d6f95741e72194114051e5662ceef8bb02a2408c60e4e90f4d0ba0f60`（`deterministic_digest.txt`）。
- 复现命令：`python scripts/experiment/osc_intraday_residual_1_pit_rebuild_20261218.py`。

### 产物清单

`t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218/`：
- `source_inventory.csv`（213 行）
- `source_provenance.json`（来源元数据、Git 逐日对账明细、方法规则）
- `recovery_route_decision.md`
- `p0_summary.json`（与 `summary.json` 同内容）
- `sample_recoverability.csv`（42 键逐仓记录）
- `deterministic_digest.txt`
- `experiments.jsonl`（本次运行 1 条，状态 `UNRECOVERABLE_PIT`）

---

## 6. 边界声明

- **未运行 J1 收益重放**；无任何收益、t 值、MDD、成本敏感性、消融或晋级结论；未生成任何绩效表。
- **未调参**：J1 冻结参数、样本键、时点与执行定义未变；配置语义哈希保持 `8ea516...`。
- **未改生产**：未修改生产选股、排序、买卖点、参数、通知链、账本、委托链、生产行情缓存、watchlist、`daily_summary`、`stock_tags` 或板块文件；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。
- **未授权晋级**：`formal_challenger_authorized=false`、`production_change_authorized=false`、无 challenger、无生产/模拟盘/实盘放行。
- 本轮结果不能证明 H1 机制无效；仅证明在现有可审计数据下无法合规恢复 PIT 板块成员，G0-B 仍无法通过。
