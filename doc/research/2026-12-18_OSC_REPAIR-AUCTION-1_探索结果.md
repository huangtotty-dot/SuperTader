# 2026-12-18 OSC REPAIR-AUCTION-1：首次浮盈回撤修复失败探索结果

> 任务书：`doc/research/2026-12-18_OSC_REPAIR-AUCTION-1_首次回撤修复失败_探索任务书_DeepSeek.md`  
> 版本：`osc-repair-auction-1`  
> 实现：`core/osc_repair_auction_1.py`、`scripts/experiment/osc_repair_auction_1_replay_20261218.py`、`tests/phase3/test_osc_repair_auction_1.py`  
> 产物目录：`t_io/validation/osc_repair_auction_1_20261218/`  
> 安全边界：只读统一研究 overlay 与冻结候选；未修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。

---

## 1. 一句话裁决

**`DISCOVERY_NEGATIVE`（TRAIN 五因子无提名）——TRAIN 阶段五个固定修复因子均未满足冻结提名条件；按两阶段锁与任务书规则，VALIDATION 与 RA1 收益均未运行，`performance_executed=false`、`performance=null`。**

`formal_challenger_authorized=false`；`production_change_authorized=false`。

---

## 2. 训练／验证隔离

- 已实现两个独立阶段入口：
  - `--stage train --out t_io/validation/osc_repair_auction_1_20261218/train`
  - `--stage validate --out t_io/validation/osc_repair_auction_1_20261218/validation --train-freeze <hash>`
- **TRAIN 隔离**：只筛选严格 PIT 完整日中入场日 `<= 2026-11-13`（E1，13 个日期）的 `candidate_panel` 与统一 overlay D+1～D+5 路径；**未读取 `outcome_panel.csv`**（严格 PIT 完整日已保证全部闭合），未读取任何 VALIDATION 标签、因子统计或收益。`summary.json.train_isolation.outcome_panel_read=false`、`validation_labels_read=false`。
- TRAIN 输出并固定 `train_freeze.json`：`train_freeze_hash = 7bf3bc1f4c264f8833390b045d9e281a397a597fb6ca35cd99e7d2f89a01b5eb`，包含 config/core/script 哈希、输入文件哈希、五因子定义哈希、提名哈希、RA1 规则哈希。
- **VALIDATION 未运行**：因 TRAIN 无提名，按任务书停止；根目录 `validation_confirmation.json` 记录 `status=NOT_RUN_A_STAGE_NO_NOMINATION`、`validation_labels_read=false`、`performance_executed=false`。不存在 `validation/` 收益或验证因子产物。
- 冻结防篡改测试：用错误 freeze hash 调用 `--stage validate` 被立即拒绝（`TRAIN_FREEZE_MISMATCH`，未读取 validation 标签）；配置/核心/规则哈希校验在冻结验证逻辑中固定。

---

## 3. 三道前置闸（G0：覆盖、因果、新奇性）

### 3.1 覆盖 `coverage_by_candidate.csv` / `repair_episodes.csv`

- TRAIN 严格候选：**183** 条（13 个入场日，E1）；
- 合法 D+1～D+5 路径：**182** 条；
- 非法路径：**1** 条，单列：`002795`（2026-10-21）`missing_bars:2026-10-26:13:20`，未进入事件；
- 开放右删失：严格 PIT 完整日定义下无开放候选混入（0）；
- 参考价来自 `candidate_panel.entry_price` 及 `entry_price_source` 逐行留痕；
- 参考价缺失/零、缺失棒、重复棒、非法棒均 invalid，不填 0、不缩减窗口。

### 3.2 Episode 覆盖 `repair_episodes.csv`

| 状态 | 数量（182 合法路径） |
|---|---:|
| 未启动 repair episode | 94 |
| 启动但未确认前完全修复（`full_repair_before_confirm`，不再找第二段） | 14 |
| 确认 episode（`repair_confirmed=true`） | **74** |
| 其中：`full_repair` 结束 | 47 |
| 其中：`path_end_censored`（路径结束仍处于 episode） | 27 |
| 状态事件 `repair_state_events.csv` | **4,499** 行 |

- 发生状态事件的独立路径 61，状态日 21，入场日 9，`candidate×date×event_date` 聚簇 150；有效入场日：R1/R2/R3/R5=9、R4=8（均≥6）；confirmed episode 74（≥20）。
- 每路径只使用首次修复 episode；第一段未确认即完全修复或结束后不寻找第二段（单测覆盖）。

### 3.3 因果性 `feature_causality_audit.csv` 与新奇性 `novelty_audit.csv`

- `feature_causality_audit.csv` 逐字段列出 anchor high、provisional low/low_age、确认后冻结的 `repair_low/mid_level`、R1–R5、未来标签及 RA1 的输入与最新输入时间，证明当前特征只用 `≤t`，标签仅用 `t+1..t+6`；
- `novelty_audit.csv` 对照 V0~V4、BE1、J1、COHORT C1、ATTACK F1~F6/AS1：本任务首次浮盈回撤后的第一段 confirmed repair episode，使用相对确认低点修复比例、方向成交量份额、固定中位收复失败、确认后破低与固定修复分；不是旧技术指标换名，也不是 ATTACK 调参或翻转；
- 旧 EMA/MACD/RSI/ATR/VWAP/volume_score(vol_ratio代理) 与 ATTACK F1~F6 只在 `old_signal_overlap.csv` 作对照，未进入状态机特征或 RA1。

---

## 4. TRAIN 五因子结果

主方向与显著性以**入场日聚簇**为准（`entry_date_mean_ic`，非 pooled）；主标签 `forward_close_return_30m`；BH-FDR q=0.10（5 因子固定族）。

| 因子（预设方向） | 有效入场日 | pooled IC | 入场日均IC | 入场日中位IC | 方向胜率 | 聚簇 t (p) | BH q | 去最大入场日均IC | 旧信号/ATTACK增量 | 因子状态 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| R1 修复比例 (+) | 9 | −0.0044 | **−0.1461** | −0.0612 | 11.1% | −2.10 (0.069) | 0.1146 | −0.1668 | 否（old_bull false, attack inc 0/6） | DISCOVERY_NEGATIVE |
| R2 方向成交量份额 (+) | 9 | −0.0250 | **−0.0828** | −0.0931 | 22.2% | −2.79 (0.024) | 0.0618 | −0.0999 | 否（old_bull false, attack inc 0/6） | DISCOVERY_NEGATIVE |
| R3 中位收复失败次数 (−) | 9 | −0.0106 | **−0.0444** | −0.0117 | 55.6% | −0.86 (0.413) | 0.5168 | −0.0139 | 是（old_bull true, attack inc 4/6） | DISCOVERY_NEGATIVE |
| R4 确认后破低 (−) | 8 | +0.0072 | **+0.0085** | −0.0124 | 62.5% | +0.30 (0.774) | 0.7739 | +0.0234 | 否 | DISCOVERY_NEGATIVE |
| R5 固定修复分 (+) | 9 | −0.0229 | **−0.0960** | −0.0914 | 11.1% | −2.76 (0.025) | 0.0618 | −0.1201 | 否（old_bull false, attack inc 0/6） | DISCOVERY_NEGATIVE |

- R1/R2/R5 预设正向，但入场日均 IC 为负且聚簇 t 为负；R4 预设负向，入场日均 IC 为正；R2/R5 的 BH q≤0.10 是“与预设相反方向的显著”，不能解释为支持原假设。
- R3 预设负向，入场日均 IC −0.0444 与方向一致，去最大入场日不反转，且通过旧信号/ATTACK 分层增量检查（old_bull 两分层同向、4/6 ATTACK 分层同向、最大绝对相关 old 0.163 / ATTACK 0.363），但 FDR q=0.5168 未通过；不能提名。
- 逐因子 pop/非 pop 与大消费切片（pooled IC）已写入 `factor_summary.csv`（如 R1 pop +0.0035 / nonpop −0.0232 / 大消费 −0.0492；R3 pop −0.0527 / nonpop +0.0137 / 大消费 +0.0565），无隐藏的有利方向集中性足以改变结论。
- **提名结果：`factor_nominations=[]`，`a_stage_status=DISCOVERY_NEGATIVE`。**

---

## 5. VALIDATION 确认

**未运行**（TRAIN 无提名，按任务书第七/八节停止）。

- `validation_confirmation.json`：`status=NOT_RUN_A_STAGE_NO_NOMINATION`、`validation_labels_read=false`、`performance_executed=false`、`performance=null`；
- 没有读取 VALIDATION 候选标签，也没有用未提名因子事后补做分析；E2/E3 验证块无结果。

---

## 6. RA1 全部晋级闸门

**未运行**：

- `signals.csv`、`pairs.csv`、`exit_audit.csv` 均为空表头；
- `performance_executed=false`、`performance=null`；
- 无 RA1−P1 均值/中位/聚簇 t/最差逐笔/20bp/去最大贡献/E2E3/非pop/MDD 结果。

> RA1 核心状态机与成交顺序（D+1 10:00前无 RA1、下一棒 open、P1 优先、单次退出、一字 `locked_sell_skip`、提前退出不重复吃 P1、费用/MDD 勾稽）已实现并由单测覆盖；但未用于真实持仓验证绩效。

---

## 7. 新增退出与右尾误杀

**未生成（VALIDATION-B 未运行）；`exit_audit.csv` 为空表头。** 无被放弃后续 P1 目标、最高 close/high、原退出与机会损失结果。

---

## 8. 成本与时间块

- TRAIN 全部为 E1（2026-10-19～2026-11-13）；无 E2/E3 训练数据；VALIDATION E2/E3 未读取、未运行。
- RA1 未运行，因此无 10/20bp 成本、MDD、右尾或时间块绩效结果。
- 固定分与方向成交量是五种 preset 权重，未训练权重或扫描尺度；`parameter_search=false`。

---

## 9. 双运行确定性与测试

- 两个全新进程实际双运行 `--stage train`：确定性摘要与核心产物（`repair_state_events.csv`、`repair_episodes.csv`、`factor_summary.csv`、`factor_daily_ic.csv`、`old_signal_overlap.csv`、`factor_nominations.json`）逐字节一致；已采用规范化浮点序列化（12 位小数）与规范化 input manifest 哈希，避免 1e-16 尾差造成摘要漂移。
- 确定性摘要：`b3c4250ca6c7d10c56a92e08d3f4fe5e31c345089047e2ce347f62b779dd92ea`。
- 新增测试：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_repair_auction_1 -v` → **14 项全部通过**（确认前未来值禁用、provisional low/low_age/确认冻结/确认后破低/完全修复、首次 episode 不选第二段、固定 mid true→false 计数、方向成交量平盘剔除与分母0 invalid、回看/标签不足与缺失/重复/非法 invalid、TRAIN/VALIDATION 隔离与 freeze 篡改拒绝、无提名/确认失败/事件不足无绩效、D+1 10:00前无 RA1/下一棒 open/P1 优先/单次退出、一字跳过与不重复吃 P1/费用与 MDD 勾稽、入场日聚簇主方向与 pooled 反向不提名、真实双进程重复运行一致）。
- 既有专项：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_attack_state_1 -v` → **11 项全部通过**。
- 架构守卫：`python scripts/run_regression.py --fast` → **83 项，失败 0，守卫层全绿**。

### 产物清单（`t_io/validation/osc_repair_auction_1_20261218/`）

根目录：`config.json`、`input_manifest.json`、`train_freeze.json`、`novelty_audit.csv`、`coverage_by_candidate.csv`、`repair_episodes.csv`、`feature_causality_audit.csv`、`repair_state_events.csv`、`factor_daily_ic.csv`、`factor_summary.csv`、`old_signal_overlap.csv`、`factor_nominations.json`、`validation_confirmation.json`、`signals.csv`（空表头）、`pairs.csv`（空表头）、`exit_audit.csv`（空表头）、`summary.json`、`decision.md`、`experiments.jsonl`、`deterministic_digest.txt`；`train/` 含同套 TRAIN 阶段产物与 `train_freeze.json`。由于无提名，`validation/` 阶段目录未创建（未运行 VALIDATION/RA1）。

---

## 10. 生产零变更声明

- 未运行 VALIDATION-B/RA1 收益，未输出任何真实持仓收益、晋级或生产结论；TRAIN 标签 IC 不等同卖出收益。
- 未调参：2% armed、1% 回撤启动、low_age≥3、6 棒回看/标签、R1–R5 定义、BH q=0.10 与 RA1 六条件均按任务书冻结；未扫描阈值、权重或窗口。
- 未修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链、生产缓存、watchlist、`daily_summary`、`stock_tags` 或板块文件；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。
- `formal_challenger_authorized=false`；`production_change_authorized=false`。本轮结论只否定 TRAIN 当前五个固定定义的提名，不证明修复失败方向永远无效，也不授权任何 production/paper/实盘变更。
