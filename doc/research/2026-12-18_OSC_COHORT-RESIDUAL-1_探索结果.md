# 2026-12-18 OSC COHORT-RESIDUAL-1：同期候选组退潮 × 个股冲高回撤探索结果

> 任务书：`doc/research/2026-12-18_OSC_COHORT-RESIDUAL-1_同期候选组退潮_任务书_DeepSeek.md`  
> 版本：`osc-cohort-residual-1`  
> 实现：`core/osc_cohort_residual_1.py`、`scripts/experiment/osc_cohort_residual_1_replay_20261218.py`、`tests/phase3/test_osc_cohort_residual_1.py`  
> 产物目录：`t_io/validation/osc_cohort_residual_1_20261218/`  
> 安全边界：只读冻结归档与统一 overlay；未修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。

---

## 1. 一句话裁决

**`BLOCKED_DATA` —— G0-A 定义层新奇性通过，但 G0-B 未达到 42/42 合法同期 cohort 与完整覆盖：11 个持仓 peer 数不足 4（`invalid_cohort_too_small`），且有 24 根 peer 必要棒缺失、35 个持仓存在参考价/overlay 价格基冲突、2 个持仓存在公司行动/价格基比值跳变；按任务书未进入 G0-C 与 C1 收益重放，无任何收益或晋级结论。**

`formal_challenger_authorized=false`；`production_change_authorized=false`。

---

## 2. 三道前置闸

### 2.1 G0-A：经济机制与旧信号重叠审计（`PASS_DEFINITION_DISTINCT`）

`novelty_audit.csv` 逐项对照 P1、P2、V3/V4 R3、V6、BE1、J1：

| 对照旧规则 | 旧规则核心信息 | C1 新机制 | 是否同义 |
|---|---|---|---|
| P1 | 全持有期目标限价；未触则 SL5/到期 | 在 P1 残差上增加“同期 OSC 候选 cohort 退潮 × 个股回撤”提前退出 | 否 |
| P2 | 前一 EOD 板块排名跌出前5，下一交易日 10:00 退出 | 不使用行业/概念板块成员或 EOD 排名；使用同一入场日 `reason=ok` 全候选 cohort，逐 5min 棒因果 | 否 |
| V3/V4 R3 | EOD 板块排名恶化 + 个股 VWAP/mom3/EMA/MACD | 无技术指标、无 EOD 排名；cohort 为策略同期候选池而非行业板块 | 否 |
| V6 | EOD 热度年龄 H2 概率<0.50 | 无热度年龄/生存概率；cohort 为同日 OSC 候选相对冻结 entry 参考价的 below-entry share | 否 |
| BE1 | armed 后成本保本线退出（同棒不退出） | 无成本保本线；giveback>=1% + cohort share>=60% + delta<=−20pp + median<0（armed 同棒可信号） | 否 |
| J1 | 盘中行业/概念完整成员 below-VWAP 广度/30m/median mom15；需要不可恢复 PIT 成员 | **不使用任何行业/概念成员**；peer 为同入场日 OSC `reason=ok` 策略 cohort；指标为 peer close vs entry 参考价的 below-entry share/delta/median；不是 J1 换皮 | 否 |

G0-A 通过仅表示定义层有新信息，不等于机制有效；由于 G0-B 未通过，没有生成 C1 事件，不能给出事件级重叠/新增退出数量。

### 2.2 G0-B：同期候选组 PIT 与分钟覆盖（`BLOCKED_DATA`）

**来源与 cohort 校验（通过的部分）：**

- 冻结配置：`config_hash` 固定；`qualified_pool_manifest_sha256` 重算为 `44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828`，与 repaired input_manifest 记录一致。
- 44 个 `qualified_pool` 文件、1,173 行，与 `candidate_panel.csv` 的 `date × code` 集合 1:1 匹配（1,173 行）。
- 22 个入场日逐一回查 `decision_{date}.json`：42 个共同键自身 `reason=ok` 缺失去配 0；每行记录 decision `generated_at`、raw decision sha、qualified pool 文件 sha、entry 参考价与来源。
- `cohort_members.csv` 共 **1,874** 行（42 个 self 行 + 1,832 个 peer 行）；每个持仓 peer = `cohort_set − {held_code}`，self 行 `included_in_peer_calc=false`，后续/当前池不参与冻结。

**G0-B 失败项：**

| 检查 | 结果 |
|---|---:|
| 共同 42 键合法 cohort（peer≥4） | 31 / 42；**11 持仓 invalid_cohort_too_small** |
| 小 cohort 日期 | 2026-10-26、11-04、11-11、11-13、11-19、11-25、12-04（7 日） |
| peer 实例总数 / 去重 peer 代码 | 1,832 / 754 |
| peer 必要棒 100% 覆盖持仓 | **0 / 42** |
| 缺 peer 成员 | 0 |
| 缺必要棒（46 时钟 + 15:00 尾棒） | **24 根**，涉及 11 个持仓（例：688652 5根、300354/300508 各4根、002549/300857/301486 各2根等） |
| 重复棒 / 非法棒 / 缺15:00尾棒 | 0 / 0 / 0 |
| 参考 entry 价 vs overlay 10:00 close 冲突（超0.1%或0.01） | **797 个 peer 实例 / 35 个持仓**（严格价格基一致性口径） |
| 公司行动/价格基 ratio 跳变（>0.5%） | **2 个持仓**（300354、300508，均为 2026-11-24 cohort 内同一 peer 跳变） |
| G0-B 有效持仓 / 无效持仓 | **0 / 42** |

11 个小 cohort 持仓清单：000681(12-04, cohort4/peer3)、002119(11-19, 2/1)、002774(11-11, 3/2)、301079(11-25, 1/0)、301117(12-04, 4/3)、600228(11-11, 3/2)、600629(11-13, 2/1)、605577(11-04, 4/3)、688228(10-26, 4/3)、688383(10-26, 4/3)、688708(11-13, 2/1)。任务书禁止从其他日期或板块借股票、禁止缩分母，因此均记 invalid。

> 注：即使将“参考价 vs overlay 10:00 close 冲突”仅作披露而不作 G0-B 否决项，11 个 peer<4 的持仓与 24 根缺失必要棒仍然使 42/42 必要覆盖不成立；`BLOCKED_DATA` 不依赖单一严格口径。

### 2.3 G0-C：事件覆盖闸（未运行）

G0-B 未通过，按任务书未生成 C1 信号，因此未统计新增退出数/真实 A 退出日/不同 cohort 日期，G0-C 状态 `NOT_RUN_G0B_FAILED`；未用“触发不足”冒充稳健。

---

## 3. Cohort 覆盖与冻结证明

- `cohort_members.csv`：1,874 行；每行含 `held_code / entry_date / held_board / cohort_member_code / role / included_in_peer_calc / self_excluded_proof / entry_reference_price / reference_source / decision_generated_at / raw_decision_reason_ok / qualified_pool_file / qualified_pool_sha256 / cohort_size / peer_count / cohort_frozen`。
- 参考价全部取入场日冻结 `qualified_pool.entry_price`（决策价/gap×prev_close 来源），不使用未来收盘/最高；价格基一致性审计见 G0-B 失败项。
- 后续候选池与当前 watchlist 变化不会改写冻结 cohort；peer 分母始终为冻结 peer 全量，不因缺数缩减。
- `cohort_coverage_by_position.csv` 与 `invalid_samples.csv` 均覆盖 42 个共同键；缺失/冲突逐项原因可见 `invalid_reasons`。

---

## 4. C1 相对 P1 结果与全部晋级闸门

**未运行收益重放（G0-B 失败），无 C1−P1 主结果，无任何晋级闸门判定。**

冻结规则（已实现且单测覆盖，但未抽取绩效）：D+1 10:00 前无 C1；armed 取 D+1 以来 `running_high>=entry×1.02`；`stock_giveback>=1.0%`、`cohort_below_entry_share>=60%`、`cohort_delta_30m<=−20pp`、`cohort_median_return<0`；信号棒收盘形成 → 下一棒 open 成交；P1 目标优先；单次退出；一字下跌 `locked_sell_skip`；SL5/到期兜底；收益口径 `exit/entry−1−0.0006908`，仅 C1 新增退出另做 10/20bp 单边冲击。未扫描任何阈值、回看棒数、参考价或窗口。

---

## 5. 全部 C1 新增退出及右尾误杀

**未生成（G0-B 阻断）；`exit_audit.csv` 为空表头。** 无“被放弃的后续 P1 目标/后续最高 close/机会损失”结果，不能以旧 V0/V3/V4/V6/BE1/J1 结果替代。

---

## 6. 消融（D-COHORT / D-STOCK）

**未运行收益（G0-B 阻断）；`ablation_pairs.csv` 为空表头。** 两个诊断臂仅在核心引擎中实现并测试，不能事后挑优。

---

## 7. 时间块、成本与确定性

- 未进入收益，因此 E1/E2/E3、早期/晚期、大消费、10/20bp、去最大日、MDD 均无结果。
- 配置哈希：`909f9ff749689280c6e5cae7f0797ffbc21c76e6557647dd546f9eb875e3befd`；核心模块 SHA256：`cc2a0a2b18a2c28037b6c473f51b119a522a301c3b3d5a7f013ce706365cfce0`；回放脚本 SHA256：`c1f5da4e76bfaf452edabd9eca55cd6c96efbd5530e0f901e34cc03c9429fd7f`；input_manifest SHA256：`043ddc26870d00e187f78a05cb57e47ce71ab11d8d187cae75a14ccc45358967`。
- 确定性摘要：`8f634e67f4027bcd3dfbb88ae05aaa5286bd9416e7d652a30a91c401040821b1`（`deterministic_digest.txt`）。

---

## 8. 测试实跑结果

- 新增专项：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_cohort_residual_1 -v` → **12 项全部通过**（冻结 cohort 不可改、self 不进 peer、peer<4 invalid、缺 peer/棒/重复 invalid 不缩分母、warmup 不安全、缺失不填0、D+1 10:00 前无 C1/入场日不卖、armed 同棒信号仅下一棒 open、P1 优先/单次退出/SL5到期与 pop 一致、一字 locked_sell_skip、提前退出不重复吃 P1、C1 成本/10-20bp/MDD 勾稽、G0 失败无绩效且冻结配置不变）。
- 既有专项：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 -v` → **11 项全部通过**。
- 快速架构守卫：`python scripts/run_regression.py --fast` → **83 项，失败 0，基线外新增 0，守卫层全绿**。
- 复现：`python scripts/experiment/osc_cohort_residual_1_replay_20261218.py`。

### 产物清单（`t_io/validation/osc_cohort_residual_1_20261218/`）

`config.json`、`input_manifest.json`、`novelty_audit.csv`、`cohort_members.csv`、`cohort_coverage_by_position.csv`、`invalid_samples.csv`、`signals.csv`（空表头）、`pairs.csv`（空表头）、`exit_audit.csv`（空表头）、`ablation_pairs.csv`（空表头）、`summary.json`、`decision.md`、`experiments.jsonl`（1 条，状态 `BLOCKED_DATA`）、`deterministic_digest.txt`。

---

## 9. 生产零变更声明

- `performance_executed=false`、`performance=null`；未运行 C1 收益、未输出任何收益表或晋级结论。
- 未调参：阈值/窗口/回看棒数/参考价/执行规则未变；`parameter_search=false`。
- 未修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链、生产缓存、watchlist、`daily_summary`、`stock_tags` 或板块文件；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。
- `formal_challenger_authorized=false`；`production_change_authorized=false`；本结果只说明当前数据下 G0-B 不过，不证明 C1 机制有效或无效。
