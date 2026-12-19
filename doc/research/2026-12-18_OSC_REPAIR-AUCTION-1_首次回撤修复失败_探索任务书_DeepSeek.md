# OSC_REPAIR-AUCTION-1：首次浮盈回撤后的修复失败探索任务书（交 DeepSeek）

> 冻结日期：2026-12-18  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 版本：`osc-repair-auction-1`  
> 定位：**真正分开训练段与验证段的新机制研究；不是 ATTACK-STATE-1 调参，不是生产改造，不是独立前向或实盘放行。**

## 一、新假设：不再预测持续攻击，改看回撤后的修复质量

上一轮 ATTACK-STATE-1 的六个固定攻击因子未获提名，本任务不得翻转其方向或调整其窗口、权重、尺度。本轮改问一个不同的市场机制问题：

> 股票已有至少 2% 的盘中浮盈，首次从高点回撤至少 1% 后，低点附近出现的反弹能否收复回撤？如果反弹成交量支持不足、收复中位失败或再次跌破确认低点，这种“修复失败”是否能识别后续继续转弱，并相对 P1 提供费后退出增量？

与旧方向的本质区别：

- 不在全持有期持续评价“有没有新高”，只在**首次浮盈回撤形成的第一段修复事件**内评价；
- 研究对象从趋势延续转为**回撤—反弹—修复／失败的条件路径**；
- 使用相对确认低点的修复比例、固定中位收复失败、方向成交量支持，不是 F1～F6 换名；
- 不处理 MFE<2% 的低质量入场亏损池，不预测绝对最高点，不产生真实卖单。

## 二、先读与禁止事项

先读：

1. `doc/research/2026-12-17_OSC亏损来源与下一阶段方向.md`
2. `doc/research/2026-12-18_OSC_ATTACK-STATE-1_个股攻击延续与转弱评分_探索任务书_DeepSeek.md`
3. `doc/research/2026-12-18_OSC_ATTACK-STATE-1_探索结果_Kimi验收结论.md`
4. `doc/research/2026-12-18_OSC_COHORT-RESIDUAL-1_探索结果_Kimi验收结论.md`
5. `doc/research/2026-12-18_OSC低MFE入场质量_数据修复后冻结复验_Kimi验收结论.md`
6. `doc/research/2026-12-17_OSC_BE1_P1浮盈后成本保本退出_预注册.md`

禁止：

- 重做或翻转 ATTACK F1～F6，扫描 1%／2%／3 棒／6 棒／50% 等冻结参数；
- 将 EMA／MACD／RSI／ATR／VWAP／上影线或旧 `volume_score` 换名为修复因子；
- 重做 V0～V4、BE1、J1、COHORT C1 或固定 10:00／持有天数全卖；
- 使用完整板块成员、当前 watchlist、当前板块分类或虚构历史选股猎手分数；
- 用全样本最低价／最高价、未来确认低点或未来成交量计算当前特征；
- 看过验证段后改训练段提名、规则、样本或阈值；
- 把辅助候选收益与真实持仓收益混算。

若实现只有旧规则改名或参数差异，输出 `NO_NEW_INFORMATION` 并停止。

## 三、数据与训练／验证硬隔离

### 3.1 数据

只读统一研究 overlay：

- `t_io/validation/osc_entry_quality_repair_20261218/minutes/`
- `repair_manifest.json`
- `osc_entry_quality_discovery_20261218_repaired/candidate_panel.csv`
- `outcome_panel.csv`
- `coverage_summary.json` 中 23 个严格 PIT 完整日

真实持仓对照固定：

`t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv`

不得混用旧生产缓存，不得回写生产缓存。

### 3.2 时间切分

- **训练段 TRAIN：入场日 2026-10-19～2026-11-13（原 E1）**；只允许用于覆盖、因子发现和提名。
- **验证段 VALIDATION：入场日不早于 2026-11-16（原 E2＋E3）**；训练提名及配置冻结后才允许读取其标签和运行验证。
- 验证段内保留 E2 `2026-11-16～2026-11-27` 与 E3 `2026-11-30～2026-12-17` 分块披露，不挑块。
- 历史验证仍不是独立前向；真正独立样本只能从本任务冻结后新入场且随后闭合的持仓累计。

### 3.3 两阶段执行锁

实现必须提供两个独立阶段：

```bash
python <replay> --stage train --out t_io/validation/osc_repair_auction_1_20261218/train
python <replay> --stage validate --out t_io/validation/osc_repair_auction_1_20261218/validation --train-freeze <train_freeze_hash>
```

TRAIN 阶段不得读取 VALIDATION 的标签、因子统计或收益。TRAIN 结束写 `train_freeze.json`，固定输入、代码、配置、五个因子定义、提名及 RA1 规则哈希。

VALIDATION 只有 TRAIN 至少一个因子提名时才可运行，并先核验 `train_freeze_hash`、代码、配置与规则均未变化。无提名时输出 `DISCOVERY_NEGATIVE`，验证标签不得用于事后补做分析。

## 四、G0：覆盖、因果与新奇性

在因子或收益之前输出：

1. `novelty_audit.csv`：对照 V0～V4、BE1、J1、COHORT C1、ATTACK F1～F6／AS1；说明条件路径及成交量信息与旧定义的差异。
2. `coverage_by_candidate.csv`：严格候选、参考价、D+1～D+5 必要棒、缺失／重复／非法棒、开放右删失。
3. `repair_episodes.csv`：每条路径首次修复 episode 的 anchor high、回撤触发、确认低点、确认时间、结束原因；没有合法 episode 必须如实记录。
4. `feature_causality_audit.csv`：逐字段证明 anchor high、provisional low、确认低点、方向成交量和收复状态均只使用当前及此前完成棒。
5. 当前棒只产生状态，任何卖出只能下一棒 open；缺失为 invalid／warmup，不填 0、不缩分母、不用未来补全。
6. 每候选路径只使用**第一段合法修复 episode**，不得从多段中事后挑最有利或最不利的一段。

严格候选仅纳入 `strict_pit_complete_day` 且 `closed_data_complete`；D+1～D+5 路径不完整者单列，不进入事件。辅助 `entry_price` 是研究参考价，不冒充真实成交价。

## 五、唯一 episode 状态机：确认低点必须完全因果

### 5.1 浮盈与回撤启动

对每条路径按时间顺序处理 D+1～D+5 的 46 个日内时钟：

- `H_t` 为 D+1 起 running high；
- 首次 `H_t >= entry_reference × 1.02` 后 armed；
- armed 后首次完成棒满足 `close[t] <= H_t × 0.99`，启动第一段 repair episode；
- `anchor_high = 启动时的 H_t`，本 episode 内冻结；
- 启动后跟踪 `provisional_low = min(low[启动棒..t])`，它只能随已出现的新低更新。

入场日不参与新退出研究；A 阶段可研究 D+1～D+5 路径，B 阶段仍遵守 D+1 10:00 前无 RA1。

### 5.2 低点确认

启动后，若某根完成棒使 provisional low 严格下降，则 `low_age=0`；其后每根未再创新低的完成棒使 `low_age+=1`。启动棒若就是当前最低，则当棒 `low_age=0`。

首次 `low_age>=3` 时，标记 `repair_confirmed`，并冻结：

```text
repair_low = 当前 provisional_low
mid_level = (anchor_high + repair_low) / 2
repair_confirm_index = 当前全局棒序号
```

- 确认前不得使用 repair_low 或 mid_level 生成正式事件；
- 确认后 repair_low 和 mid_level 不再随未来新低回改；
- 后续 `low < repair_low` 只记 `new_low_after_confirmation=true`，不得重置出一个“更理想”的确认低点；
- `close >= anchor_high` 表示完全修复并结束 episode；原路径结束则记 episode censored；
- 每路径只取首次 confirmed episode。若第一段未确认即完全修复或结束，记无合法事件，不得转找第二段。

### 5.3 正式状态事件

从 `repair_confirm_index` 起至少经过 6 根完成棒，且 t+1～t+6 同日标签完整时，每棒记录一行 `repair_state_events.csv`。回看不足为 warmup；标签不足只排除该事件，不改用更短标签。

主标签：

```text
forward_close_return_30m = close[t+6] / close[t] − 1
```

辅助标签：

```text
forward_high_return_30m = max(high[t+1:t+6]) / close[t] − 1
forward_adverse_from_anchor_30m = 1 − min(low[t+1:t+6]) / anchor_high
forward_full_repair_30m = max(high[t+1:t+6]) >= anchor_high
```

不得根据结果更换主标签或标签窗口。

## 六、五个冻结修复因子

在 confirmed episode 的 t 时点：

**R1 修复比例 `repair_ratio`，预期正向**

```text
repair_ratio = (close[t] − repair_low) / (anchor_high − repair_low)
```

分母必须>0；不 clip 原始因子，负值表示收在确认低点下，>1 表示超过 anchor high。另保存 clip[0,1] 版本仅供固定评分。

**R2 方向成交量支持 `up_volume_share`，预期正向**

从 `repair_confirm_index` 至 t 累计：

```text
up_volume = sum(volume[j]，当 close[j] > close[j−1])
down_volume = sum(volume[j]，当 close[j] < close[j−1])
up_volume_share = up_volume / (up_volume + down_volume)
```

平盘棒成交量不进入方向分母；`j−1` 必须是按时间顺序的前一完成棒，可位于确认前，但不得取未来。分母为 0 时该因子与固定评分均 invalid，不填 0.5。

该因子是基于价格方向的条件成交量份额，不是旧成交量大小、`volume_score` 或放量倍数。必须额外做旧 `volume_score` 重叠审计。

**R3 中位收复失败次数 `failed_reclaim_count`，预期负向**

确认后使用冻结 mid_level：

```text
reclaim_state[t] = close[t] >= mid_level
failed_reclaim_count = reclaim_state 从 true 变为 false 的累计次数
```

确认棒之前的穿越不计；mid_level 不随未来低点变化。初始 false 不计失败。

**R4 确认后破低 `new_low_after_confirmation`，预期负向**

确认后任一已完成棒 `low < repair_low` 即保持 true，不可逆；确认当棒不追溯判断。

**R5 固定修复分 `repair_score`，预期正向**

```text
s1 = clip(repair_ratio, 0, 1)
s2 = up_volume_share
s3 = exp(−failed_reclaim_count)
s4 = 0 if new_low_after_confirmation else 1
repair_score = mean(s1, s2, s3, s4)
```

任一分量 invalid 则总分 invalid；不得缩权、训练权重或扫描尺度。

## 七、TRAIN：因子发现与提名

以 `candidate_code × entry_date × event_date` 为相关簇，并按入场日聚簇；同一 episode 的逐棒事件不是独立样本。披露事件数、独立路径、episode 数、状态日和有效入场日。

每个因子报告主标签 Spearman IC、入场日均／中位 IC、方向胜率、聚簇 t／p、去最大贡献日、pop／非 pop、大消费及旧信号重叠。五个因子为固定检验族，BH-FDR `q=0.10`。

旧 EMA／MACD／RSI／ATR／VWAP／volume_score 及 ATTACK F1～F6 只允许在 `old_signal_overlap.csv` 作对照，不进入 RA1。报告相关与旧状态分层内增量方向。

TRAIN 提名须同时满足：

1. 有效入场日≥6，独立 confirmed episode≥20，否则 `INSUFFICIENT_EVIDENCE`；
2. 入场日均 IC 与预设方向一致，且 FDR 通过；
3. 去最大正贡献入场日后不反向；
4. 旧信号及 ATTACK 因子分层内存在同向新增信息；
5. 覆盖和因果审计通过。

只能输出 `factor_nominations` 或 `DISCOVERY_NEGATIVE／INSUFFICIENT_EVIDENCE／NO_NEW_INFORMATION`。无提名则整个任务停止，VALIDATION 与 RA1 收益均不运行。

## 八、VALIDATION-A：只确认，不再挑因子

TRAIN 提名冻结后，对 VALIDATION 候选计算同一五因子：

1. E2、E3 均非空且合计有效入场日≥4，否则 `INSUFFICIENT_EVIDENCE`；
2. 至少一个 TRAIN 提名因子的验证段入场日均 IC 同向；
3. 该因子 E2、E3 均不反向，去最大贡献日后不反向；
4. 不允许改用另一个未提名因子救场，不允许重新计算或调整 RA1 条件。

满足才写 `VALIDATION_MECHANISM_CONFIRMED` 并进入 VALIDATION-B；否则写 `VALIDATION_NOT_CONFIRMED`，RA1 收益不运行。因子确认不等于卖出规则有效。

## 九、VALIDATION-B：唯一冻结退出 RA1

只对共同 fresh 42 键中**入场日不早于 2026-11-16**的真实持仓运行一次；TRAIN 持仓不得混入验证绩效。基准仍为 candidate_37_P1。

D+1 10:00 前不新增退出、入场日绝不卖出。此边界只用于保留真实 pop 与公平比较，不是固定 10:00 卖出。

D+1 10:00 后，在第一段 confirmed repair episode 中，同时满足：

1. 已满足 `H>=entry×1.02` 和首次 `close<=H×0.99` 的回撤启动；
2. 当前 close>entry，仍有浮盈；
3. repair confirm 后已经过至少 6 根完成棒；
4. `repair_ratio<0.5`；
5. `up_volume_share<0.5`；
6. `failed_reclaim_count>=1` 或 `new_low_after_confirmation=true`。

满足后在**下一棒 open**记一次反事实退出。一字下跌等无法保证成交记 `locked_sell_skip`，不得虚构成交；只在条件仍满足时重试。

公平比较：

- 真实 pop 与共享 P1 目标必须同价、同日、同时、同原因；
- 每棒顺序：前棒信号当前 open 执行 → 当前棒 P1 目标 → 未触目标才生成 RA1 → 原 SL5／到期兜底；
- P1 触价固定 `high>=target+0.01`，目标优先、单次退出；
- 净收益 `exit/entry−1−0.0006908`；RA1 新增退出另做 10／20bp 单边冲击；
- 提前退出不得再享受后续 P1 或原退出收益；
- 全部新增退出记录放弃的后续目标、最高 close／high、原退出和右尾机会损失。

不设消融臂，不扫描阈值，不用第二规则补结果。

## 十、事件与历史验证闸

### 10.1 事件覆盖

VALIDATION-B 新增退出至少 3 笔、覆盖至少 2 个真实 A 退出日、至少 2 个入场日；不足输出 `INSUFFICIENT_EVENTS`，不得调参凑事件。

### 10.2 一次性历史验证

覆盖通过后同时满足：

1. 验证段真实持仓全部保留且合法，无选择性删样本；
2. RA1−P1 均值>0、中位数≥0、按真实 A 退出日聚簇 t≥2；
3. 最差逐笔增量≥−2.00pp；
4. 另加 20bp 后均值仍>0；
5. 去最大正贡献单笔后均值仍>0；
6. E2、E3 均不隐藏反向集中性，非 pop 增量≥0；
7. 日等权逐仓增量 MDD 相对 P1 增幅≤0.50pp；
8. 大消费、pop／非 pop、全部右尾误杀完整披露；
9. 训练冻结、输入、代码、配置哈希固定，两个全新进程重放核心产物和摘要完全一致。

全部通过只能写 `HISTORICAL_VALIDATION_SUPPORTED`，交 Kimi 验收；不等于独立前向、paper、生产或实盘放行。任一失败写 `NOT_ADVANCED_PREREGISTERED_GATE_FAILED`，不得调参重试。

## 十一、输出与测试

机器产物只写：

`t_io/validation/osc_repair_auction_1_20261218/`

至少包括：

- `train/` 与 `validation/` 分阶段产物；
- `config.json`、`input_manifest.json`、`train_freeze.json`
- `novelty_audit.csv`、`coverage_by_candidate.csv`、`repair_episodes.csv`
- `feature_causality_audit.csv`、`repair_state_events.csv`
- `factor_daily_ic.csv`、`factor_summary.csv`、`old_signal_overlap.csv`
- `factor_nominations.json`、`validation_confirmation.json`
- `signals.csv`、`pairs.csv`、`exit_audit.csv`
- `summary.json`、`decision.md`、`experiments.jsonl`、`deterministic_digest.txt`
- `doc/research/2026-12-18_OSC_REPAIR-AUCTION-1_探索结果.md`

前置或因子阶段失败时，绩效 CSV 只能为空表头，`performance_executed=false`、`performance=null`。

至少测试：

1. 确认前不能使用未来 repair_low／mid_level；
2. provisional low、low_age、确认后破低与完全修复状态机；
3. 每路径只使用第一段 confirmed episode，不能挑第二段；
4. 固定 mid_level 的 true→false 失败计数；
5. 方向成交量、平盘剔除、分母 0 invalid；
6. 回看／标签不足、缺失／重复／非法棒不填 0；
7. TRAIN 不读取 VALIDATION，freeze hash 改动会拒绝验证；
8. 无 TRAIN 提名、验证不确认或事件不足时无绩效；
9. D+1 10:00 前无 RA1，信号下一棒 open，P1 优先、单次退出；
10. 一字跳过、提前退出不重复享受 P1、费用与 MDD 勾稽；
11. 主方向使用入场日聚簇 IC，pooled 与聚簇反向不得提名；
12. 两个全新进程实际双运行，核心产物与确定性摘要一致。

完成后实跑：

```bash
python -W error::ResourceWarning -m unittest <本轮测试模块> -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_attack_state_1 -v
python scripts/run_regression.py --fast
```

禁止修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；禁止 `MODE_LIVE`、真实／模拟盘委托及 Git 提交。最终报告依次写：一句话裁决、训练／验证隔离、三道前置闸、episode 覆盖、TRAIN 五因子、VALIDATION 确认、RA1 全部闸门、新增退出与右尾误杀、成本和时间块、双运行确定性、测试与生产零变更声明。完成后交 Kimi 独立验收。
