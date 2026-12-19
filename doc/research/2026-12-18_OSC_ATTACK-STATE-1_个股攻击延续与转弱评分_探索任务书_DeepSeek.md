# OSC_ATTACK-STATE-1：个股攻击延续与转弱评分探索任务书（交 DeepSeek）

> 冻结日期：2026-12-18  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 版本：`osc-attack-state-1`  
> 定位：**先发现因果状态因子，再做一次冻结动态退出的历史机制检验；不是生产改造，不是高点预测承诺，不是独立样本外。**

## 一、研究问题与为什么换路

当前问题不是“10:00 这个时刻永远错误”，而是**把持有期退出绑在固定时刻或持有天数上，无法区分仍在攻击与已经失去跟随的股票**。本任务研究：

> 个股已有浮盈后，更高高点／更高低点是否延续、突破是否被守住、上攻效率是否下降、多久没有再创新高，能否区分“继续攻击”与“浮盈但不再走强”？当攻击状态持续衰减时，动态退出能否相对 P1 改善费后结果，同时控制右尾误杀？

借鉴选股猎手“分数变化”的思想，但**不得假设历史选股猎手分数序列存在，也不得使用当前板块分类回填历史**。本轮主研究只使用个股统一 5 分钟 OHLCV 构造完全因果的攻击状态分；板块／cohort 分数只可作为未来另立任务的数据接口，不是本轮必要输入。

本任务不预测绝对最高点，不追求卖在最高价，不处理低 MFE 入场质量，不产生真实卖单。

## 二、先读与禁止重做

先读：

1. `doc/research/2026-12-17_OSC亏损来源与下一阶段方向.md`
2. `doc/research/2026-12-18_OSC低MFE入场质量_数据修复后冻结复验_Kimi验收结论.md`
3. `doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_探索结果_Kimi验收结论.md`
4. `doc/research/2026-12-18_OSC_COHORT-RESIDUAL-1_探索结果_Kimi验收结论.md`
5. `doc/research/2026-12-16_OSC高点捕捉引擎_V0预注册.md`
6. `doc/research/2026-12-16_候选㊲_重放裁决与影子落地.md`
7. `doc/research/2026-12-17_OSC_BE1_P1浮盈后成本保本退出_预注册.md`

禁止：

- 把 RSI／MACD／EMA／ATR／VWAP／上影线／volume_score 换名后作为新主因子；
- 直接重做 V0～V4、BE1、J1、COHORT C1，或重新扫描其阈值；
- 固定 10:00 全卖、固定持有天数全卖、扫描卖出时钟／gap／top_n／目标价；
- 使用未来棒计算当前状态，使用全样本高低点归一化当前特征；
- 用当前 watchlist、当前板块分类或不存在的“历史选股猎手分数”替代 PIT 数据；
- 在全样本扫完阈值后包装成预注册，或根据收益挑选时间块、因子、参数；
- 把辅助候选样本的收益与真实 42 笔持仓混算。

若实现与旧规则只有名称或参数差异，输出 `NO_NEW_INFORMATION` 并停止。

## 三、统一数据、样本与证据等级

### 3.1 唯一行情序列

只读：

- `t_io/validation/osc_entry_quality_repair_20261218/minutes/`
- `t_io/validation/osc_entry_quality_repair_20261218/repair_manifest.json`

不得混用旧生产缓存，不得回写生产缓存。输入 manifest 必须固定 overlay manifest、候选、退出路径、代码与配置哈希。

### 3.2 A 阶段：较大候选状态面板

使用：

- `t_io/validation/osc_entry_quality_discovery_20261218_repaired/candidate_panel.csv`
- `t_io/validation/osc_entry_quality_discovery_20261218_repaired/outcome_panel.csv`
- `coverage_summary.json` 中 23 个 `strict_pit_complete_day_dates`

仅纳入严格 PIT 完整日且 `outcome_status=closed_data_complete` 的候选。逐候选从统一 overlay 重建 D+1～D+5 路径；`candidate_panel.entry_price` 只作为辅助候选的研究参考价，不冒充真实成交价。缺失、开放、非法路径单列，不能前填或删成有利样本。

### 3.3 B 阶段：真实持仓历史机制确认

主样本固定：

`t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv`

共同 fresh 42 键，pop 19／非 pop 23。保留真实入场、原实际退出和 P1 对照口径；不得删亏、删右尾或只留触发样本。

**所有历史数据均已参与过多轮研究。A／B 两阶段都只是历史机制证据，不是独立样本外。真正独立样本只能从本任务冻结后新入场且随后闭合的持仓累计。**

### 3.4 时间块

固定 E1 `2026-10-19～2026-11-13`、E2 `2026-11-16～2026-11-27`、E3 `2026-11-30～2026-12-17`，另披露早期／晚期 `2026-11-24` 切分、大消费、pop／非 pop。不得选择有利块。

## 四、G0：数据、因果与新奇性闸

在看任何收益或因子分组结果前输出：

1. `novelty_audit.csv`：逐项对照 V0～V4、BE1、J1、COHORT C1；说明新因子只用价格结构，不是旧技术指标换名。
2. `coverage_by_candidate.csv`：候选键、必要日期／棒、缺失／重复／非法棒、open censored、参考价来源。
3. `feature_causality_audit.csv`：每个字段所需最早与最晚输入时间、标签开始时间，证明 `feature_time < label_time`。
4. 信号仅由已完成棒生成，成交在下一棒 open；当前棒及未来棒不得进入当前特征。
5. 正式状态事件所需当前及回看棒必须完整；缺失为 invalid／warmup，不填 0、不当作安全、不缩分母。
6. 数据不足时输出 `BLOCKED_DATA`；前置失败不能生成绩效。

## 五、A 阶段：六个冻结状态因子，不扫指标和窗口

### 5.1 状态事件与标签

对每条闭合候选路径：

- `H_t`：D+1 起至当前已完成棒 t 的 running high；
- 首次 `H_t >= entry_reference × 1.02` 后进入 armed；armed 同棒可记录状态，但任何交易信号只能下一棒执行；
- 在 armed 后每根具有完整回看和未来标签的 5 分钟棒记录一行 `state_events.csv`；
- 所有滚动窗口固定为 6 根棒（30 分钟），不足 6 根为 warmup；
- 特征只使用 t 及以前；标签只使用 t+1～t+6，不能使用 t 棒代替未来。

固定标签：

```text
forward_close_return_30m = close[t+6] / close[t] − 1
forward_high_return_30m = max(high[t+1:t+6]) / close[t] − 1
forward_adverse_from_high_30m = 1 − min(low[t+1:t+6]) / H_t
forward_new_high_30m = max(high[t+1:t+6]) > H_t
```

主标签为 `forward_close_return_30m`，其余为机制与右尾诊断。不得根据结果更换主标签。

### 5.2 原始因子定义

在 t 时点，`C=close`、`H=high`、`L=low`，`H_run[t]` 为 D+1 起 running high：

**F1 突破保持 `breakout_hold_30m`**

```text
breakout_hold_30m = close[t] / H_run[t−6] − 1
```

衡量当前收盘是否仍站在六棒前已可见高点之上；不使用未来最高。

**F2 高低点结构 `hh_hl_state_30m`**

将最近六棒分为较早三棒 A 与最近三棒 B：

```text
HH = max(high[B]) > max(high[A])
HL = min(low[B])  > min(low[A])
hh_hl_state_30m = int(HH) + int(HL)   # 0、1、2
```

另保留 HH、HL 两个原始布尔列，不把均线交叉换名成 HH／HL。

**F3 上攻效率 `attack_efficiency_30m`**

```text
net_move = close[t] − close[t−6]
path = sum(abs(close[j] − close[j−1]), j=t−5..t)
attack_efficiency_30m = net_move / path
```

`path=0` 记 invalid，不能填 0 后当成有效中性状态。

**F4 无新高持续 `no_new_high_bars`**

从最近一次使 running high 严格增加的已完成棒计至 t 的完整棒数；当前刚创新高为 0。armed 前不定义正式值。另记录：

```text
profit_no_progress = close[t] > entry_reference and no_new_high_bars >= 6
```

这只是冻结状态标志，不得在 A 阶段扫描 6 根的其他取值。

**F5 固定攻击状态分 `attack_score`**

只用于把“分数变化”量化，不训练权重：

```text
s1 = clip(breakout_hold_30m / 0.02, −1, 1)
s2 = hh_hl_state_30m / 2
s3 = attack_efficiency_30m
s4 = exp(−no_new_high_bars / 6)
attack_score = mean(s1, s2, s3, s4)
```

0.02 与 6 仅为预先冻结的量纲尺度，不是本轮待优化阈值；不得扫描权重、尺度或改成机器学习评分。

**F6 分数衰减 `attack_score_delta_30m`**

```text
attack_score_delta_30m = attack_score[t] − attack_score[t−6]
```

任一分量无效则当前分和 delta 均无效，不能缩权平均。

### 5.3 重叠审计

旧 EMA／MACD／RSI／ATR／VWAP 等只允许在 `old_signal_overlap.csv` 中作为**对照**计算，不得进入新特征或卖出规则。报告新因子与旧信号的 Spearman 相关、同向状态比例及分旧信号状态后的增量方向。若某因子只是旧信号高度同义且在旧信号分层内没有新增方向信息，判 `NO_NEW_INFORMATION`，不得提名。

### 5.4 因子评价，不按收益挑最好看的一行

以 `candidate_code × date × event_date` 为相关簇，同时按入场日聚簇，披露事件数、独立持仓路径数、状态日数、入场日期数。所有棒事件高度重叠，不能把事件行数当作独立样本量。

每个因子固定报告：

- 对主标签的 Spearman IC／方向：F1、F2、F3、F5、F6 预期正向，F4 预期负向；
- 对 `forward_new_high_30m` 的方向及未来高点／回撤诊断；
- 按入场日聚合的方向胜率、聚簇区间／p 值；
- E1／E2／E3、早期／晚期、pop／非 pop、大消费；
- 去最大正贡献入场日后方向；
- 覆盖、缺失、极端值与旧信号分层后的增量。

六个因子为固定多重检验族，采用 BH-FDR `q=0.10`。因子提名须同时满足：

1. 有效独立入场日期≥15，且三个时间块均非空；不足则 `INSUFFICIENT_EVIDENCE`；
2. 主标签方向与预设一致，FDR 后仍通过；
3. 至少 2／3 时间块同向，晚期不反向；
4. 去最大入场日后不反向；
5. 旧信号重叠审计有新增信息。

结果只能是 `factor_nominations` 或 `DISCOVERY_NEGATIVE／INSUFFICIENT_EVIDENCE／NO_NEW_INFORMATION`。**提名因子不等于卖出规则晋级，更不等于可上线。A 阶段没有任何因子通过时，B 阶段不得运行收益。**

## 六、B 阶段：唯一冻结动态退出 AS1

只有 A 阶段至少一个因子通过且数据闸全过，才可对真实共同 42 键运行以下**一次**主规则。不得根据提名结果改词替换因子或重新调参。

### 6.1 触发定义

真实持仓以真实 entry price 计算，D+1 10:00 前不新增退出、入场日绝不卖出。这个边界只为保留真实 pop 并与既有 P1 残差公平比较，**不是说 AS1 在 10:00 卖出**。

D+1 10:00 后任意已完成 5 分钟棒，同时满足：

1. `H_t >= entry_price × 1.02`，已有至少 2% 的盘中浮盈高点；
2. `close[t] > entry_price`，当前仍有浮盈；
3. `no_new_high_bars >= 6`，已经 30 分钟没有新高；
4. `attack_score_delta_30m < 0`，攻击分正在下降；
5. `hh_hl_state_30m == 0`，最近三棒相对较早三棒既没有更高高点，也没有更高低点。

满足后在**下一棒 open**记一次反事实退出。若下一棒一字下跌等无法保证成交，记 `locked_sell_skip`，不得虚构成交；只在条件仍满足时重试。

### 6.2 保留与公平比较

- 基准固定 candidate_37_P1；真实 pop 与共享 P1 目标必须同价、同日、同时、同原因。
- 每棒顺序：前棒信号当前 open 执行 → 当前棒 P1 目标 → 未触目标才生成 AS1 → 原 SL5／到期兜底。
- P1 限价触价沿用 `high >= target + 0.01`；目标优先、单次退出。
- 净收益沿用 `exit/entry−1−0.0006908`；AS1 新增退出另做 10／20bp 单边冲击，共享退出不重复收费。
- 提前退出后不得继续享受后续 P1 或原退出收益。
- 全部新增退出记录放弃的后续目标、后续最高 close／high、原退出与机会损失，单独列出右尾误杀。

只设两个诊断消融，不允许挑优后再跑：

- `D-NO-FRESHNESS`：删除条件 3；
- `D-NO-STRUCTURE`：删除条件 5。

## 七、G0-C 与一次性历史晋级闸

### 7.1 事件覆盖

生成信号但先看覆盖：新增退出至少 5 笔、至少 3 个真实 A 退出日、至少 2 个入场日期。不足输出 `INSUFFICIENT_EVENTS`，不得为凑事件改窗口或阈值。

### 7.2 历史机制闸

覆盖通过后才运行一次收益，并同时满足：

1. 共同 fresh 42 键全部保留且合法；
2. AS1−P1 均值>0、中位数≥0、按真实 A 退出日聚簇 t≥2；
3. 最差逐笔增量≥−2.00pp；
4. 另加 20bp 后均值仍>0；
5. 去最大正贡献单笔后均值仍>0；
6. 晚期非 pop 增量≥0；
7. 日等权逐仓增量 MDD 相对 P1 增幅≤0.50pp；
8. 三个时间块、大消费、pop／非 pop、全部右尾误杀均披露，无隐藏集中性失败；
9. 配置、输入、代码哈希固定，重复运行确定。

全部通过只能写 `HISTORICAL_MECHANISM_SUPPORTED`，交 Kimi 验收；不等于独立前向、paper、生产或实盘放行。任一失败写 `NOT_ADVANCED_PREREGISTERED_GATE_FAILED`，不得调参重试。

## 八、输出产物

所有机器产物只写：

`t_io/validation/osc_attack_state_1_20261218/`

至少包括：

- `config.json`、`input_manifest.json`
- `novelty_audit.csv`、`coverage_by_candidate.csv`、`feature_causality_audit.csv`
- `state_events.csv`、`factor_daily_ic.csv`、`factor_summary.csv`
- `old_signal_overlap.csv`、`factor_nominations.json`
- `signals.csv`、`pairs.csv`、`exit_audit.csv`、`ablation_pairs.csv`
- `summary.json`、`decision.md`、`experiments.jsonl`、`deterministic_digest.txt`
- 报告 `doc/research/2026-12-18_OSC_ATTACK-STATE-1_探索结果.md`

若 A 阶段或前置闸失败，B 阶段绩效 CSV 只能为空表头，`performance_executed=false`、`performance=null`。不能用 A 阶段标签 IC 冒充真实卖出收益。

## 九、测试与安全边界

至少覆盖：

1. 当前特征不使用当前未来棒，标签严格从 t+1 开始；
2. 六根回看不足为 warmup，缺失／重复／非法棒不填 0；
3. HH／HL、效率、无新高计数和固定分手工样例；
4. path=0、参考价缺失、开放样本处理；
5. 旧指标只出现在重叠审计，不进入 AS1；
6. D+1 10:00 前无 AS1，10:00 后由状态而非时钟触发；
7. armed 同棒只能下一棒 open，P1 优先、单次退出；
8. 一字下跌不虚构成交，提前退出不重复享受后续 P1；
9. A 阶段无提名或事件不足时不运行 B 收益；
10. 配置、输入及重复运行确定性。

完成后实跑：

```bash
python -W error::ResourceWarning -m unittest <本轮测试模块> -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 tests.phase3.test_osc_cohort_residual_1 -v
python scripts/run_regression.py --fast
```

禁止修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；禁止 `MODE_LIVE`、真实／模拟盘委托及 Git 提交。最终报告依次写：一句话裁决、三道前置闸、六因子定义层及重叠审计、因子结果与提名、AS1 相对 P1 的全部闸门、全部新增退出与右尾误杀、消融、时间块与成本、测试、生产零变更声明。完成后交 Kimi 独立验收。
