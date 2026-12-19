# OSC_COHORT-RESIDUAL-1：同期候选组退潮 × 个股冲高回撤任务书（交 DeepSeek）

> 冻结日期：2026-12-18  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 研究定位：**一次性、可证伪的历史机制研究；不是生产改造，不是直接晋级。**  
> 版本：`osc-cohort-residual-1`

## 一、为什么是它：新机制，不再补历史板块名单

上一方向 J1 需要入场日完整行业／概念板块成员，现有历史数据无法合规恢复，已封存。本任务不再使用任何板块成员名单，改问一个经济上不同的问题：

> **同一入场日、同一 OSC 决策时点已经可见的整批候选，在持有期同步跌回各自入场参考价之下时，是否代表本轮策略交易机会整体退潮？若持仓个股同时从浮盈高点回撤，提前退出能否相对 P1 带来费后增量？**

这里研究的是**策略 cohort（同期候选组）状态**，不是行业板块热度：

- 同行不一定同组，同组也不一定同行；
- 候选组由入场日 OSC 决策池确定，与之后 watchlist／板块分类无关；
- 同期候选组整体跌回入场参考价下，表示该批次交易逻辑普遍失效；
- 个股从已有浮盈回撤是另一条独立确认，不能把低 MFE 从未反弹的亏损池包装成利润保护。

本任务不预测最高点，不处理低 MFE 入场质量，不产生真实卖单。

## 二、先读文件与禁止重做方向

先读：

1. `doc/research/2026-12-17_OSC亏损来源与下一阶段方向.md`
2. `doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_盘中板块退潮与冲高回撤_任务书_DeepSeek.md`
3. `doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_探索结果_Kimi验收结论.md`
4. `doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_PIT板块成员补建与G0-B复验结果_Kimi验收结论.md`
5. `doc/research/2026-12-18_OSC低MFE入场质量_数据修复后冻结复验_Kimi验收结论.md`
6. `doc/research/2026-12-16_候选㊲_重放裁决与影子落地.md`
7. `doc/research/2026-12-17_OSC_BE1_P1浮盈后成本保本退出_预注册.md`

禁止直接重做：

- RSI／MACD／EMA／ATR／VWAP／上影线复杂高点预测及 R2／R3 调参；
- EOD 跌出前 5、深排名恶化、热度年龄或生存概率直接卖出；
- BE1 成本保本、非 pop D+1 10:00 全卖；
- 扫描 gap、top_n、持有天数、固定目标价；
- 把低 MFE 入场因子换名成卖出因子；
- 重新使用完整／近似行业板块成员，或把本任务写成 J1 换皮。

如果 cohort 规则与上述旧规则只有名称、阈值或信号优先级差别，输出 `NO_NEW_INFORMATION` 并停止。

## 三、三道前置闸：未过闸不得看收益

## G0-A：经济机制与旧信号重叠审计

先输出 `novelty_audit.csv`，逐项对照 P1、P2、V3／V4 R3、V6、BE1、J1：

1. 明确本任务没有行业／概念成员，没有 EOD 排名，没有当前 watchlist；
2. 候选组来自同一入场日 OSC `reason=ok` 决策池，而不是持仓股的事后板块标签；
3.  cohort 参考价来自各候选入场日已经冻结的决策价，不是未来高点；
4. 持仓股自身从 peer 分母剔除，避免把个股回撤重复计算成“全组退潮”；
5. 如果实现后所有新增退出均与某旧规则完全相同，或没有新增可评价事件，停止为 `NO_NEW_INFORMATION`。

G0-A 通过只表示定义层有新信息，不等于机制有效。

## G0-B：同期候选组 PIT 与分钟覆盖

### 1. 候选组来源

优先使用修复实验已冻结的 44 份 qualified pool 原始归档及其 manifest：

- `t_io/validation/osc_entry_quality_discovery_20261218_repaired/input_manifest.json`
- `qualified_pool_manifest_sha256=44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828`
- `t_io/validation/osc_entry_quality_discovery_20261218_repaired/candidate_panel.csv`

`candidate_panel.csv` 是计算表，不能只凭它反推决策资格。必须回查原始 qualified pool／决策归档，证明每个 `date × code` 在入场决策时为 `reason=ok`，并固定原始哈希、决策时间和参考价来源。

### 2. 冻结 cohort

对共同 fresh 42 笔的每个持仓：

- `cohort_date = entry_date`；
- 成员为同一入场日完整 `reason=ok` 候选代码；
- `peer_set = cohort_set − {持仓股自身}`；
- 全持有期冻结，后续候选池变化不得回改；
- peer 数至少 4 只，否则该持仓 `invalid_cohort_too_small`，不得改从其他日期或板块借股票；
- 每个 peer 的入场参考价取当日已冻结 `entry_price`／决策价，并确认与统一 overlay 价格基一致。

### 3. 分钟数据

统一只读：

`t_io/validation/osc_entry_quality_repair_20261218/minutes/`

及其 repair manifest。不得混用旧生产缓存，不得回写生产缓存。

对 42 个持仓逐一检查完整 peer 在 D+1～D+5／原持有路径所需的 5 分钟 OHLCV、46 时钟、15:00 尾棒、重复棒、非法棒、公司行动和价格基：

- 正式信号时点要求 peer 及必要棒 **100% 覆盖**；
- 缺任一 peer 或必要棒即为 invalid，不得缩减分母、填 0、前填补价或只保留有数据股票；
- 停牌、缺棒、价格基异常分别记录，不发明新豁免；
- 若需补拉，只能写独立 validation 目录并记录完整请求与哈希；
- 辅助候选样本不能救助 42 笔主样本覆盖。

G0-B 要求 42／42 均具备合法 cohort 和必要覆盖；否则输出 `BLOCKED_DATA`，不进入收益。

## G0-C：事件覆盖闸

只在 G0-A／G0-B 通过后，按下一节冻结规则生成信号，但先不看收益：

- 新增退出至少 5 笔、覆盖至少 3 个真实 A 退出日；
- 至少 2 个不同入场 cohort 日期；
- 若不足，输出 `INSUFFICIENT_EVENTS`，不计算或披露绩效晋级结论；
- 不得为凑事件调整 armed、回撤、广度、窗口或 peer 数量。

## 四、唯一主规则 C1：同期候选组退潮 × 个股回撤

### 1. 个股启动与回撤

完全沿用 P1 残差口径：

- D+1 10:00 前不新增退出，入场日绝不卖出；
- 当前已完成棒使 D+1 以来 `running_high >= entry_price × 1.02` 后进入 armed；
- armed 同棒允许形成信号，但只能下一棒 open 反事实成交；
- `stock_giveback = 1 − current_close / running_high_since_D1 >= 1.0%`。

### 2. 同期候选组指标

每根已完成 5 分钟棒，对冻结 peer 逐股因果计算：

```text
peer_return_since_entry_i = peer_current_close_i / peer_entry_reference_i − 1
peer_below_entry_i = peer_current_close_i < peer_entry_reference_i
cohort_below_entry_share = peer_below_entry 数量 / 冻结 peer 总数
cohort_delta_30m = 当前 cohort_below_entry_share − 六根棒前同口径比例
cohort_median_return = 全部 peer_return_since_entry 的中位数
```

- peer_entry_reference 必须在入场日决策时已冻结，不能改用未来收盘价或最高价为分母；
- 六根棒前不足只记 warmup，不得当成 0 或不恶化；
- 任一 peer 缺当前或回看必要棒，该时点正式 cohort 指标为 invalid；
- 持仓股自身不得进入 peer 指标。

### 3. C1 冻结触发条件

armed 后，当前完成棒同时满足：

1. `stock_giveback >= 1.0%`；
2. `cohort_below_entry_share >= 60%`；
3. `cohort_delta_30m <= −20pp`；
4. `cohort_median_return < 0`。

满足后在下一棒 open 记一次反事实退出。该组阈值在本任务开始前冻结，**不得扫描其他比例、回看棒数、参考价或时间窗口**。

## 五、成交、公平比较与消融

1. 主基准为 candidate_37_P1；真实 pop 和共享 P1 目标必须与纯 P1 同价、同日、同时、同原因。
2. 每棒顺序：前棒信号在当前 open 执行 → 检查当前棒 P1 目标 → 当前棒未触目标才生成 C1 → 到点执行原 SL5／到期。
3. P1 限价触价沿用冻结 `high >= target + 0.01`，不得放宽。
4. 下一棒一字下跌等不可保证成交时记 `locked_sell_skip`，不得虚构成交；只在规则仍满足时重试。
5. 研究净收益沿用 `exit_price / entry_price − 1 − 0.0006908`；C1 新增退出另做 10／20bp 单边冲击，共享退出不重复收费。
6. 提前退出后不得同时享受后续 P1 或原退出收益；逐笔记录放弃的后续目标、最高 close、原退出及机会损失。
7. 5 分钟重放不证明排队、部分成交、整手、最低佣金或真实滑点。

只设两个机制消融，不作为挑优版本：

- `D-COHORT`：armed 后只保留 cohort 三项条件；
- `D-STOCK`：armed 后只保留个股 giveback 条件。

消融用于判断增量来自哪一侧，不允许根据结果改主规则再跑一次。

## 六、样本与证据分层

### 主样本

- `t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv`
- 共同 fresh 42 键，pop 19／非 pop 23，未过闸不得删样本；
- 历史样本已经参与过多轮研究，只能算历史机制证据，不能称为独立样本外。

### 辅助样本

qualified pool 及 candidate panel 只可用于 cohort 构建、覆盖、事件频率和机制诊断，不能与 42 笔实际持仓收益混算，也不能用辅助样本的正结果救助主检验。

### 时间切分

固定 E1 `2026-10-19～2026-11-13`、E2 `2026-11-16～2026-11-27`、E3 `2026-11-30～2026-12-17`，并报告既有早期／晚期切分。切分只作稳健性披露，不得挑选有利块。

真正独立样本只能从本任务冻结后新入场、随后结算且 fresh 的持仓累计；本任务不授权启动生产钩子或前向交易。

## 七、一次性历史晋级闸

只有 G0-A／G0-B／G0-C 全过，才运行一次收益并同时满足：

1. 共同 fresh 42 键全部有效；
2. C1−P1 均值 >0、中位数 ≥0、按真实 A 退出日聚簇 t ≥2；
3. 最差逐笔增量 ≥−2.00pp；
4. 另加 20bp 后均值仍 >0；
5. 去除最大正贡献单笔后均值仍 >0；
6. 晚期非 pop 增量 ≥0；
7. 日等权逐仓增量 MDD 相对 P1 增幅 ≤0.50pp；
8. E1／E2／E3、不同 cohort 日期、大消费及右尾误杀全部披露，无隐藏集中性失败；
9. 配置、输入、cohort 与 overlay 哈希固定，重复运行确定。

全部通过也只能写 `HISTORICAL_MECHANISM_SUPPORTED`，再交 Kimi 验收；不等于独立前向、paper、生产或实盘放行。任一失败写 `NOT_ADVANCED_PREREGISTERED_GATE_FAILED`，不得调参重试。

## 八、输出与安全边界

所有产物只写：

`t_io/validation/osc_cohort_residual_1_20261218/`

至少包括：

- `config.json`、`input_manifest.json`
- `novelty_audit.csv`
- `cohort_members.csv`（含来源、参考价、peer 排除自身证明）
- `cohort_coverage_by_position.csv`、`invalid_samples.csv`
- `signals.csv`、`pairs.csv`、`exit_audit.csv`
- `ablation_pairs.csv`、`summary.json`、`decision.md`
- `experiments.jsonl`、`deterministic_digest.txt`
- `2026-12-18_OSC_COHORT-RESIDUAL-1_探索结果.md`（放 `doc/research/`）

若前置闸失败，绩效 CSV 只能为空表头，`performance_executed=false`、`performance=null`。

禁止修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；禁止 `MODE_LIVE`、真实／模拟盘委托及 Git 提交。

## 九、测试与交付

至少覆盖：

1. 后续候选池变化不改入场日冻结 cohort；
2. 持仓股自身不进入 peer 分母；
3. 少 peer、少必要棒、重复棒均 invalid，不缩分母；
4. warmup 不等于安全，缺失不填 0；
5. C1 不在入场日或 D+1 10:00 前卖出；
6. 信号只能下一棒 open，P1 目标优先且只退出一次；
7. 一字下跌不虚构成交；
8. 提前退出不重复享受后续 P1；
9. 前置闸失败不能生成绩效；
10. 配置、输入与重复运行确定性。

完成后实跑：

```bash
python -W error::ResourceWarning -m unittest <本轮测试模块> -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 -v
python scripts/run_regression.py --fast
```

最终报告依次写：一句话裁决、三道前置闸、cohort 覆盖、C1 相对 P1 结果与全部闸门、全部新增退出及右尾误杀、消融、时间块与成本、测试、生产零变更声明。完成后交 Kimi 独立验收。
