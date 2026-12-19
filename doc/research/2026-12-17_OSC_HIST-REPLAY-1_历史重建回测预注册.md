# OSC HIST-REPLAY-1：历史重建回测预注册与 DeepSeek 施工单

> 日期：2026-12-17  
> 版本：`osc-hist-replay-1`  
> 状态：**结果运行前预注册**  
> 工作目录：`E:\superTrader`  
> 假设提出与 G1／验收：Kimi  
> 历史重建实现与执行：DeepSeek  
> 研究定位：用大样本历史重建尽快判断 GAP 排序是否值得继续；不以等待前向样本代替历史研究。  
> 边界：不修改生产策略、排序、卖点、参数或账本，不运行 `MODE_LIVE`，不下真实或模拟盘委托，不提交 Git。

---

## 一、任务目标与决策问题

### 1. 主问题

在完全相同的历史 PIT 合格池、资金、预算、整手、费用和退出规则下：

> **gap 升序是否相对当前 gap 降序带来更好的费后收益与可接受尾部风险？**

唯一主实验差异为排序方向：

- challenger：`gap_ascending`；
- baseline：`gap_descending`。

### 2. 本研究要缩短什么周期

- 用历史归档样本完成主要经济判断，不等待 20 个前向交易日才开始研究；
- 历史结果足够差时，尽快停止本假设并转向其他策略；
- 历史结果足够好且稳健时，进入受控 paper／前向实现确认；
- 前向样本继续自然积累，但不再作为开始收益研究的唯一入口。

### 3. 与原 GAP-PIT-1 的关系

原 `OSC_GAP-PIT-1` 的严格快照重放和独立前向闸门继续有效，不事后修改其样本或阈值。本计划新增的是：

> **固定研究规则的历史重建实验 `OSC_HIST-REPLAY-1`。**

它不能冒充原协议的 `independent_forward`，也不能把历史通过写成生产放行。其决策权限为：

- `REJECT_HISTORICAL`：停止当前排序假设，转入其他策略研究；
- `HISTORICAL_PASS_TO_PAPER`：允许受控 paper 和实现确认，不直接改生产；
- `INCONCLUSIVE_EXTEND_HISTORY`：扩展历史数据，不调参包装成同一假设；
- `BLOCKED_DATA`／`FAIL_IMPLEMENTATION`：先修数据或实现。

---

## 二、已盘点的数据基础

截至本计划形成时，工作区实际存在：

| 数据 | 当前盘点 | 主实验用途 |
|---|---:|---|
| `t_io/state/weak_strong_book/prescreen_*.json` | 44 份，覆盖 2026-10-19～2026-12-17 的已保存交易日 | 历史盘前 full-market 候选、PIT prev_close／ma20／board |
| `t_io/state/weak_strong_book/decision_*.json` | 36 份 | 历史 10:00 全漏斗与全部股票评估留痕，主样本入口 |
| `t_io/state/weak_strong_book/day_state_*.json` | 49 份 | 辅助诊断，不作为主实验温度回填来源 |
| `t_io/cache/tushare_mins/*_5min.json` | 4424 个文件 | 入选股票的 D+1 E1、14:50 和持有期退出 |
| `t_io/cache/daily_kline/*.json` | 6108 个文件 | EOD 与公司行动／复权一致性检查 |
| `t_io/validation/gate_samples/*.json` | 仅 2026-12-15／17 两份 | 原严格协议使用；本历史重建不要求逐日补齐该文件 |

关键事实：2026-10-19 的 `decision` 留痕 `generated_at=2026-10-19 10:00:07`，包含当日全漏斗、全部已评估股票及其 `low／close／vwap／prev_close／ma20／gates／reason`。因此主实验可以直接重建完整 `reason=ok` 池，而不是只研究实际入选股票。

**以上是文件数量与格式盘点，不是数据完整性通过声明。每日是否合格仍须由脚本审计。**

---

## 三、两条历史通道，主结果不得混用

### A. 主通道：`archived_decision_replay`

主结果只使用同时满足以下条件的历史日期：

1. 存在 `prescreen_{date}.json`；
2. 存在 `decision_{date}.json`，且生成时点与 10:00 决策语义一致；
3. 全漏斗和全部 `reason=ok` 股票可以完整重建；
4. 入选股票的后续退出和权益数据完整。

主通道直接读取历史留痕，不要求该日存在 schema 2 gate sample，也不读取历史 `exec_report` 现金。

### B. 扩展通道：`reconstructed_pool`

缺少历史 decision 的日期，可在主实验完成后，使用盘前 prescreen＋GM 原生 1800s 棒＋冻结纯决策核重新构造。

要求：

- 单独标 `sample_role=reconstructed_pool`；
- 单独报告，不与主通道拼接成同一组统计量；
- 不得因为它结果更好而替代主通道；
- 缺数日期不得根据收益结果选择补或不补。

---

## 四、冻结研究规则

### 1. 主实验参数

| 参数 | 冻结值 | 说明 |
|---|---:|---|
| 市场 | CN-A | 仅历史盘前 full-market 留痕 |
| 入场时点 | 每交易日 10:00 | 使用历史 10:00 决策留痕 |
| `top_n` | **4** | 沿用原 GAP-PIT-1 预注册 TOP4；近期 top_n=2 工程 smoke 不定义本研究 |
| `starting_cash` | **400000 元／cohort** | 明确为固定反事实研究现金，不是历史账户现金回填 |
| `daily_budget` | 400000 元 | 每入场日独立 cohort |
| `single_budget` | 100000 元 | 单票预算 |
| `cash_headroom` | 0.95 | 沿用冻结预算口径 |
| 整手 | 100 股 | CN-A 买入约束 |
| `min_gap` | 0 | 主实验不新增过滤 |
| `temp` | **40** | 固定规则：+2% pop、3 日到期、−3% 普适止损；用于缩短闭合周期 |
| 买费 | 0.0000954 | 标准化研究费用 |
| 卖费 | 0.0005954 | 标准化研究费用 |
| 主要成本情景 | 基准、另加 10bp、另加 20bp | 冲击成本按买卖双方每侧另加，分别报告 |

`temp=40` 是本历史重建的固定研究规则，不宣称复现历史动态温度，也不把当前默认温度倒填为“当时实际参数”。temp=50／70 只做预注册稳健性检查，不用于挑选最优温度。

### 2. gap 与排序

```text
gap = 历史 10:00 close / 历史 PIT prev_close - 1
```

- 不用 `open_gap`；
- 不用当前日线重算或覆盖 PIT prev_close；
- 并列时按 code 字典序；
- 两臂共享完全相同的完整合格池；
- 只有排序方向不同，资金分配顺序随之变化；
- 不根据结果增加 gap 过滤或改变 top_n。

### 3. 退出与会计

复用 `core/osc_gap_pit1_close.py` 的冻结语义：

- 入场当日 T+1 禁止卖出；
- D+1 10:00 前六根 5 分钟棒检查 E1，D+2 及以后不得再检查 E1；
- pop 参考成交为同一 D+1 10:00 close；
- 非 pop 持有日要求完整 46 根 5 分钟棒及 14:50；
- 14:50 先到期、后止损；
- temp=40 使用 3 日到期；
- 已平仓持仓按现金记账，未平仓才需要已验证 EOD；
- 权益必须等于现金＋全部持仓市值；
- 未知历史数据为 `not_run/insufficient_data`，自然尚未发生的数据才是 `open_censored`。

---

## 五、PIT、防未来函数与幸存者偏差控制

### 1. 信号时间戳

- 盘前候选只能来自当日已保存 prescreen；
- 10:00 股票状态只能来自当日 decision 留痕；
- `decision.generated_at` 必须能够支持 10:00 后已完成决策的解释；
- 后续 E1／14:50 只能读取相应时点及之前棒；
- 禁止全日 high 参与 E1；
- 禁止用后来板块热度、后来股票名单或后来修订决策替代当日留痕。

### 2. 历史下载时间与事件时间分开

本地缓存可能在历史日期之后下载或更新，这本身不等于未来函数，但必须：

- 保留 `retrieved_at／saved_at` 与 `event_time` 两个概念；
- 标 `retrospective_history=true`；
- 数据访问层在每次模拟调用时硬性过滤 `event_time <= simulation_time`；
- 不得伪造 `saved_at` 让旧缓存看起来像当日已存在；
- 当前复权日线若包含事后复权因素，不得用于重算历史 PIT prev_close／ma20。

### 3. 股票池与幸存者偏差

- 主股票池来自历史 `universe=full_market` 的 prescreen，不来自当前股票列表；
- 当时存在、后来退市或不再进入 watchlist 的股票不得被主动删除；
- 不能因某只候选后来缺数据或表现差而从当日池中单独剔除；
- 若完整 `reason=ok` 池或必要行情无法恢复，当日两臂均阻断并记录；
- 主通道只覆盖实际存在历史留痕的日期，报告必须披露“归档可用样本”而非宣称覆盖全部交易日。

### 4. 公司行动与交易可行性

- 盘前 prev_close 与 decision 中 prev_close 必须一致，否则阻断；
- 持有期发生除权且价格口径无法一致时，当日两臂均记数据不足；
- 一字棒按冻结规则保守不假定成交；
- 停牌、缺棒、非法 OHLCV、不足一手和费用后现金不足均保留排除日志；
- 不允许将信号可见但涨跌停锁死的股票当成必然可成交；
- 入场价为 10:00 close 的研究代理，不是订单簿保证；10／20bp 情景用于检验执行拖累。

---

## 六、样本范围与时间切分

### 1. 主样本候选区间

```text
2026-10-19 ～ 2026-12-17
```

只纳入存在合格 archived decision 的日期，当前最多 36 个候选入场日。缺 decision 的日期在主通道统一记 `archive_decision_missing`，不得看结果后挑选。

### 2. 预注册时间块

| 时间块 | 日期范围 | 当前候选日上限 | 用途 |
|---|---|---:|---|
| S1 | 2026-10-19～2026-11-13 | 17 | 数据链检查与历史机制估计 |
| S2 | 2026-11-16～2026-11-27 | 8 | 时间稳健性 |
| S3 | 2026-11-30～2026-12-17 | 11 | 后段历史确认 |

这些日期边界不得根据结果移动。S3 是**后段历史确认**，不冒充从未被任何研究观察过的真正独立前向样本。

### 3. 一次性运行纪律

- 数据审计后，对全部合格日期一次性运行两臂；
- 不允许先看 S1 收益调参，再把调参结果称为本计划主结果；
- 若实现错误，修复后必须全样本重跑并保留旧现场；
- 若经济假设失败，记录失败并转向新假设，不在本计划内搜索“更好看的参数”。

---

## 七、每日数据闸门

一个入场日只有同时满足以下条件才进入绩效统计：

1. prescreen／decision 文件可读，日期、universe 和生成时点一致；
2. 漏斗数量、股票评估集合、reason counts 可以勾稽；
3. 全部 `reason=ok` 股票均有 code、prev_close、ma20、10:00 close 和必要 gate 留痕；
4. 合格池不是从 picks／spares 反推，而是从全部股票评估记录重建；
5. 两臂使用同一合格池、同一 400000 元和同一 params hash；
6. 全部入选股票的入场、退出、费用和逐日权益可闭合；
7. 任一股票必要数据缺失时，当日两臂均不进入收益统计；
8. 数据排除规则只依赖数据质量，不依赖 gap 方向或后续收益。

输出 `daily_data_audit.csv`，每个候选日只能有一种状态：

```text
eligible / archive_decision_missing / insufficient_data / open_censored
```

绩效样本只使用 `eligible` 且两臂最终闭合的日期。

---

## 八、组合构造与主指标

### 1. 入场日 cohort

每个入场日、每个排序臂构造一个独立组合：

- 固定起始现金 400000 元；
- 当日只入场一次；
- 后续仅管理该 cohort，不新增其他日期股票；
- 两臂分别计算，不共享持仓或现金；
- 到全部平仓或冻结持有期结束为止。

主研究比较的是**同日配对 cohort**，不是把多日期现金随意串成一个看似真实的账户。

### 2. 主指标

对入场日 `d` 和持有交易日 `h`，分开定义最终闭合差与逐日权益差：

```text
R_final[d, arm] = cohort 最终费后权益 / 400000 - 1
Δ_final[d] = R_final[d, gap_ascending] - R_final[d, gap_descending]

R_day[d, h, arm] = 当日费后组合权益 / 400000 - 1
Δ_day[d, h] = R_day[d, h, gap_ascending] - R_day[d, h, gap_descending]
```

- 均值、中位数、配对 t 值、20bp 成本和去除最大贡献日均以每个入场日唯一的 `Δ_final[d]` 为主样本；
- “最差单日差”指全部 `(d,h)` 中的 `min(Δ_day[d,h])`；
- MDD 从各 cohort 的逐日权益路径计算，不能把不同 cohort 的权益直接拼接；
- 下文的 `mean(Δ)`、`median(Δ)` 未带下标时，均明确指 `Δ_final`。

至少由脚本输出：

- 合格入场日数、每臂闭合交易数；
- 两臂平均／中位费后收益；
- `mean(Δ)`、`median(Δ)`、按入场日计算的配对 t 值；
- 两臂胜率、pop 率、到期率、止损率；
- 两臂最大 cohort 回撤与最差单日差；
- 20bp 成本后的 `mean(Δ)`；
- 去除最大正贡献入场日后的 `mean(Δ)`；
- S1／S2／S3 分块结果；
- missed gain、avoided loss 和 signed net opportunity cost。

所有数值必须由确定性脚本输出并标为历史模拟估计，不由模型手算。

### 3. 连续账户指标边界

主 cohort 不直接产生可交易账户 CAGR。若要报告 CAGR、年化波动、Sharpe-like ratio 和账户 MDD，必须另建预注册的连续资金模型，处理跨日 cohort 的现金竞争与重叠持仓；否则这些字段填 `not_applicable`，不得用独立 cohort 收益拼接伪装。

主 benchmark 为同日 `gap_descending`，不以大盘指数替代两臂直接对照。

---

## 九、快速证伪与晋级闸门

### G0：实现与数据闸门

任一情况成立即 `FAIL_IMPLEMENTATION` 或 `BLOCKED_DATA`，不得看收益晋级：

- 使用未来数据或当前股票列表代替历史池；
- 只重建实际入选股票；
- 两臂输入、现金、费用或退出规则不同；
- E1 延伸到 D+2；
- 缺数被静默当 hold 或零收益；
- 权益、费用、数量无法勾稽；
- 同一输入重复运行结果不确定；
- 生产文件出现本任务新增修改。

### G1：最低样本量

正式历史经济裁决至少需要：

```text
两臂均完整闭合的入场日 >= 20
每臂闭合往返 >= 40
```

达到 10 个入场日、每臂 30 笔时允许显示初步结果，但只能标 `preliminary`，不能做最终停止或通过决定。

样本不足为 `INCONCLUSIVE_EXTEND_HISTORY`，不是策略无效；应优先补更早日期的历史归档，而不是降低样本门槛。

### G2：历史快速否决

满足 G1 后，以下任一核心条件失败，判 **`REJECT_HISTORICAL`**：

1. `mean(Δ) <= 0`；
2. `median(Δ) < 0`；
3. 升序自身费后平均收益 `<= 0`；
4. 另加 20bp 后 `mean(Δ) <= 0`；
5. 最差逐日权益差 `min(Δ_day) < -2.00pp`；
6. 升序 MDD > 降序 MDD＋0.50pp；
7. 去除最大正贡献入场日后 `mean(Δ) <= 0`。

判否决后：停止当前 gap 升序假设，不继续调 top_n、min_gap、temp 或退出参数试图挽救；将研究资源转向其他策略。

### G3：历史通过至受控 paper

必须同时满足：

1. G2 的全部经济、成本和尾部条件通过；
2. 配对 `t >= 2`；
3. S1／S2／S3 至少两个时间块 `mean(Δ) > 0`，且不能仅靠单块贡献；
4. temp=50／70、min_gap=0.1%／0.2% 的敏感性完整披露，主结论不依赖某个单一辅助参数；
5. 数据、成交、费用、公司行动、T+1 和删失审计全部通过；
6. 抽取至少 3 个合格日期，用现有掘金交叉验证链核对完整池、10:00 输入、退出和权益，无 unexplained。

全部通过才判 **`HISTORICAL_PASS_TO_PAPER`**。它只允许受控 paper／前向实现确认，不直接修改生产或放行实盘。

### G4：证据不够但不失败

若经济数据方向为正，但 t＜2、时间块不稳定或辅助敏感性互相矛盾，判：

```text
INCONCLUSIVE_EXTEND_HISTORY
```

优先扩展历史区间与样本；不得把该状态写成通过，也不因不够显著直接改参数。

---

## 十、DeepSeek 施工步骤

### Step 0：冻结现场

1. 保存 `git status --short`，不得清理他人修改；
2. 对本计划、原预注册、退出核和所有输入文件计算 SHA256；
3. 新建独立输出根目录：

```text
t_io/validation/osc_hist_replay1/<run_id>/
```

4. 固定 `config.json`，至少包含 top_n=4、temp=40、现金、预算、费用、样本边界和本计划哈希；
5. 禁止覆盖已有运行目录。

### Step 1：只做数据审计，不计算收益

生成：

- `calendar_inventory.csv`：44 个 prescreen 日与 36 个 decision 日对应关系；
- `daily_data_audit.csv`；
- `qualified_pool/{date}.csv`；
- `exclusions.csv`；
- `data_audit_summary.json`。

先证明完整池重建与漏斗勾稽正确，再允许写回测结果。

### Step 2：实现独立历史重建脚本

建议新增：

```text
core/osc_hist_replay1.py
scripts/experiment/osc_hist_replay1_20261217.py
tests/phase3/test_osc_hist_replay1.py
```

要求：

- 纯函数处理池重建、排序、费用、配对指标；
- 数据加载器带 `simulation_time` 硬过滤；
- 复用既有排序分配与退出纯函数，不复制一套不同卖点；
- 不读取或写入生产 positions／orders／fills／cash；
- 不调用任何 live 委托接口。

### Step 3：合成测试与历史小样本 smoke

先使用临时合成数据验证：

1. 同日两臂共享完整池，仅排序不同；
2. 并列 gap 按 code；
3. TOP4、预算、整手和费用正确；
4. 10:00 后数据不可用于入场；
5. D+2 不触发 E1；
6. 缺棒不会静默通过；
7. 幸存股票过滤和未来复权不能改变历史池；
8. 相同输入两次运行产物一致。

随后选择**按日期排序的第一个合格日**做 smoke，不得挑选已知盈利日。

### Step 4：全样本一次性运行

输出至少：

```text
config.json
run_manifest.json
calendar_inventory.csv
daily_data_audit.csv
exclusions.csv
trades.csv
cohort_daily_equity.csv
paired_cohort_returns.csv
metrics.json
time_slice_metrics.csv
robustness.csv
gm_crosscheck_summary.json
summary.json
```

`metrics.json` 的每个指标都应能追溯到 CSV／脚本输出，不允许只写报告结论而没有明细。

### Step 5：掘金抽样交叉核对

- 从合格日期中按固定规则抽取最早、居中、最晚各 1 日；不足 3 日则全部使用；
- 使用已通过 G2 的适配器与比较器；
- 核对完整合格池、精确 10:00 棒、排序、退出和权益；
- 原生成交差异可以存在，但必须归因；
- 抽样仅验证实现，不得替代全样本历史结果。

### Step 6：结果报告与回归

结果文件：

```text
doc/research/2026-12-17_OSC_HIST-REPLAY-1_历史重建回测结果.md
```

报告必须包含：样本流图、数据排除、主指标、时间块、成本、尾部、敏感性、偏差检查、GM 抽样、最终状态和“非生产放行”声明。

执行：

```bash
python -m unittest tests.phase3.test_osc_hist_replay1 -v
python -m unittest tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_gap_pit1_close tests.phase3.test_osc_gap_pit1_gm_adapter -v
python scripts/run_regression.py --fast
```

---

## 十一、必须披露的偏差清单

| 偏差 | 通过要求 |
|---|---|
| 前视偏差 | 所有信号和退出访问均受 simulation_time 限制，专项测试通过 |
| 幸存者偏差 | 历史 full-market prescreen 建池，不使用当前股票列表反推 |
| 选择偏差 | 全部 reason=ok 候选进入两臂，不只研究实际 picks |
| 日期选择偏差 | 全部合格归档日一次运行，时间块预先固定 |
| 参数选择偏差 | 主参数运行前冻结，辅助敏感性不用于挑最优 |
| 成交可行性 | 一字／停牌／涨跌停／整手／现金约束有日志，成本含 10／20bp |
| 复权与公司行动 | PIT prev_close 不被当前复权数据覆盖，异常日阻断 |
| 删失与缺数 | 开放与历史缺数分开，不按零收益或 hold 填补 |
| 多重比较 | 主假设唯一，所有辅助检验完整披露，不选择性报告 |
| 连续账户误述 | 未建连续资金模型时不报告伪 CAGR／Sharpe |

---

## 十二、严格禁止

1. 禁止修改生产 `decision.py`、hooks、executor、runtime、gateway、gm_main；
2. 禁止将历史缺参日期用当前默认值伪装成“当时真实参数”；
3. 禁止从当前 watchlist 或当前板块分类反推历史股票池；
4. 禁止只使用实际入选股票或盈利股票计算绩效；
5. 禁止删除缺数个股后保留当日绩效；
6. 禁止根据结果改变样本区间、时间块、TOP4、temp、成本或闸门；
7. 禁止把 temp=40 历史结果宣称为动态温度生产策略结果；
8. 禁止把工程 smoke、合成数据或 reconstructed_pool 混入主统计；
9. 禁止运行 `MODE_LIVE`、真实／模拟盘委托、生产通知或生产账本写入；
10. 禁止 Git commit／push。

---

## 十三、完成定义

DeepSeek 只有交付以下内容才算完成：

- 全量数据审计与完整合格池证据；
- 可复现脚本、配置、输入哈希和测试；
- 全样本两臂交易、逐日权益与配对收益明细；
- 主指标、时间块、成本、尾部和敏感性结果；
- 固定规则的 GM 抽样交叉核对；
- 偏差清单及回归结果；
- 唯一的最终状态：

```text
REJECT_HISTORICAL
HISTORICAL_PASS_TO_PAPER
INCONCLUSIVE_EXTEND_HISTORY
BLOCKED_DATA
FAIL_IMPLEMENTATION
```

**若历史结果否决，就停止这条排序路线并研究其他策略；若历史通过，则直接进入受控 paper 和实现确认，不再等待前向样本积累后才开始判断价值。**
