# OSC_ORF-1：数据预审与事件覆盖审计任务书（交 DeepSeek）

> 冻结日期：2026-12-18  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 版本：`osc-orf-1-data-audit-v1`  
> 定位：**Opening Range Failure 的唯一阶段 0——验证 PIT 数据、固定事件定义和覆盖，不计算任何收益，不自动进入因子发现或退出回测。**

---

## 一、任务目标

组合审查已把 ORF 保留为唯一新卖侧候选，目标是最低 MFE 亏损池，而不是继续预测高点。

本任务只完成：

1. 固定入场时已经完成的唯一开盘区间；
2. 固定唯一破位、回抽和收复失败状态机；
3. 在严格 PIT 全候选样本上审计区间和事件覆盖；
4. 检查 TRAIN／VALIDATION 及低 MFE 目标池是否有足够事件；
5. 交 Kimi 决定是否另开阶段 A 因子发现。

本任务结束时只能是：

```text
READY_FOR_KIMI_PHASE_A_REVIEW
BLOCKED_DATA
INSUFFICIENT_EVENT_COVERAGE
FAIL_IMPLEMENTATION
```

不得输出 `DISCOVERY_PASS`、`HISTORICAL_PASS_TO_PAPER`、收益改善或生产晋级。

---

## 二、必须先读的冻结文件

1. `doc/research/2026-12-18_OSC研究方向组合审查.md`；
2. `doc/research/2026-12-18_OSC前向研究留痕缺口检查.md`；
3. `doc/research/2026-12-18_OSC低MFE入场质量_数据修复后冻结复验.md`；
4. `doc/research/2026-12-18_OSC_ATTACK-STATE-1_探索结果.md`；
5. `t_io/validation/osc_entry_quality_discovery_20261218_repaired/coverage_summary.json`；
6. `t_io/validation/osc_entry_quality_discovery_20261218_repaired/input_manifest.json`；
7. `t_io/validation/osc_entry_quality_repair_20261218/repair_manifest.json`。

所有旧结果只用于理解边界，不得挑选旧因子、旧阈值或旧最佳子样本替代本任务定义。

---

## 三、阶段隔离与禁止事项

### 3.1 本任务允许

- 读取冻结候选、PIT 日期清单和统一 Tushare 5 分钟 overlay；
- 计算入场日开盘区间；
- 只用事件时及以前的棒更新破位／回抽状态；
- 记录事件时间、当时 MFE、下一棒数据是否存在；
- 统计覆盖、缺数、开放删失和时间块事件数；
- 做新奇性与因果审计。

### 3.2 本任务禁止

- 计算 forward return、IC、t、p、FDR、MDD、Δ、费后收益或成本情景；
- 生成真实持仓的 ORF／P1 交易配对或退出收益；
- 读取 `outcome_panel.csv`、`delayed_entry_pairs.csv`、V3／P1 pairs 或任何收益文件作为输入；
- 根据后续 pop、MFE 全持有期标签、股票涨跌或收益选择日期、事件或阈值；
- 扫描 15／20／30／60 分钟窗口、破位 buffer、确认棒数、VWAP 条件或回抽幅度；
- 因覆盖不足改定义、降低闸门或改用最接近的次优定义；
- 自动启动阶段 A 或阶段 B。

`performance_executed=false`、`performance=null`、`phase_a_authorized=false`、`phase_b_authorized=false` 必须写入 summary。

---

## 四、冻结输入与主样本

### 4.1 统一数据

分钟数据只使用：

```text
t_io/validation/osc_entry_quality_repair_20261218/minutes/{code}.{EX}_5min.json
```

冻结：

```text
minute_overlay_manifest_sha256
= 0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c

hist_run
= t_io/validation/osc_hist_replay1/hist1_20261218_005

qualified_pool_manifest_sha256
= 44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828

simulation_time
= 2026-12-17 23:59:59
```

不得混用 `t_io/cache/tushare_mins`、GM gate sample、腾讯棒或后来补拉的其他来源。gate sample 只可用于来源交叉说明，不进入本任务事件计算。

### 4.2 严格 PIT 主样本

以修复复验 `coverage_summary.json` 的 `strict_pit_complete_day_dates` 为日期白名单，共 **23 日**；从同目录 `candidate_panel.csv` 只保留这些日期的候选，预期 **513 行**。

必须同时与 archived decision／prescreen 重新核对候选集合，不能只信任一个 CSV 行数。若集合或哈希不符，输出 `BLOCKED_DATA`，不得静默缩样。

辅助候选和真实 fresh 持仓的用途必须分开：

- 本任务及未来阶段 A：严格 PIT 全候选，用于机制覆盖和发现；
- 未来阶段 B：冻结真实 fresh 持仓，用于 ORF 相对 P1 的退出配对；
- 辅助候选事件或收益不得冒充真实持仓绩效。

### 4.3 时间隔离

按 entry_date 固定：

| 分区 | 日期块 | 严格 PIT 日数 | 用途 |
|---|---|---:|---|
| TRAIN | E1：2026-10-19～2026-11-13 | 13 | 未来唯一机制发现 |
| VALIDATION-E2 | E2：2026-11-16～2026-11-27 | 4 | 时间隔离验证，单独披露 |
| VALIDATION-E3 | E3：2026-11-30～2026-12-17 | 6 | 晚期验证，单独披露 |

VALIDATION 为 E2＋E3，共 10 日。此隔离只是 **ORF 自己的时间切分**；这些日期曾被其他研究观察，不得称为全局未见样本外。

---

## 五、唯一开盘区间定义

对每个 `candidate=(entry_date,code)`：

1. 取 entry_date 当日 eob 为 `09:35／09:40／09:45／09:50／09:55／10:00` 的六根 5 分钟棒；
2. 六根必须存在、唯一、OHLC 合法，不得用 09:30 快照或后来的棒替代；
3. 定义：

```text
OR_HIGH = max(high[09:35...10:00])
OR_LOW  = min(low[09:35...10:00])
```

4. `OR_HIGH==OR_LOW` 不伪造区间位置，保留为 `zero_range` 标记；ORF 只使用 OR_LOW；
5. 候选发现的研究入场参照 `entry_ref` 为同一 overlay 的 10:00 close；同时披露其与 archived `entry_price` 的差异，不得混用两者构造 MFE；
6. 缺任一必要棒、非法价格或 entry_ref 非正，则该候选区间状态为 `insufficient`，不得填 0。

该区间在 10:00 入场时已经完成，不使用任何入场后的高低点改写它。

---

## 六、唯一 ORF 状态机

### 6.1 观察时点

- D+1：从 **10:05** 完成棒开始更新破位状态，保护原 D+1 10:00 前 pop 决策；
- D+2～D+5：从 09:35 开始；
- 每日可动作事件只评估至 **14:35**，若未来进入退出回测，成交只能是下一根完成棒的 open，最晚 14:50；
- 超过 simulation_time 的部分记 `open_censored`，不得当作无事件或完整路径；
- 本任务只记录事件与下一棒存在性，不读取下一棒 open 作为收益。

D+1 09:35～10:00 只用于当时 MFE／pop 保护审计，不产生 ORF 破位或收复失败事件。

### 6.2 破位

在没有未解决破位的状态下，若当前完成棒满足：

```text
close[t] < OR_LOW
```

则进入 `BROKEN`，记录 `break_time=t`。破位棒本身不算收复失败。

### 6.3 回抽与收复失败

进入 `BROKEN` 后，只检查后续棒 `t > break_time`：

1. `high[t] < OR_LOW`：仍在区间下，继续等待；
2. `high[t] >= OR_LOW` 且 `close[t] < OR_LOW`：首次回抽但收不回，产生唯一 `ORF_RECLAIM_FAILURE`；
3. `high[t] >= OR_LOW` 且 `close[t] >= OR_LOW`：视为收复，`BROKEN` 复位，不产生 ORF；以后若再次破位，按同一规则重新计算。

等号严格按上述定义，不增加 tick、百分比 buffer 或额外确认棒。

### 6.4 单路径唯一事件

每个 `(entry_date,code)` 只保留第一次可动作 `ORF_RECLAIM_FAILURE`，后续事件不再生成。每条事件至少保存：

```text
entry_date, code, event_date, event_time, break_time,
OR_HIGH, OR_LOW, entry_ref, close_at_event, high_at_event,
mfe_to_event, low_mfe_to_event, next_bar_exists,
data_status, source_manifest_sha256
```

`next_bar_exists` 只表示执行数据覆盖，不得记录或计算下一棒收益。

---

## 七、低 MFE 目标池的因果定义

事件时的 MFE 只允许使用买入后、事件时已完成的棒：

```text
MFE_to_event = max(high[D+1 09:35 ... event_time]) / entry_ref - 1
low_mfe_to_event = MFE_to_event < 0.02
```

- 不包括 entry_date 10:00 之前的高点，因为那时尚未买入；
- D+1 09:35～10:00 虽不产生 ORF，也必须计入 MFE；
- 不用全持有期 MFE 选择信号；
- 全持有期低 MFE 只能在未来结果评价中作为标签，不能反向筛选事件。

本任务分别披露全部候选事件与 `low_mfe_to_event=true` 子集覆盖，不计算它们的后续收益。

---

## 八、棒有效性与删失

1. 必要时钟唯一，时间按棒结束时间解释；重复、非正 OHLC、`high<low`、开收盘越出高低区间均 invalid；
2. 缺失不得前填、填 0、跨日借棒或换数据源；
3. 状态更新途中出现缺失棒，该候选后续段标 `insufficient_after_gap`，不得假装状态连续；
4. simulation_time 之后是 `open_censored`，不是缺数，也不是无事件；
5. 交易日历只用于确定 D+1～D+5，不得把周末或假期当交易日；
6. 所有排除逐行记录原因，且只能依赖数据质量，不能依赖收益或股票方向。

---

## 九、覆盖闸门

### 9.1 数据完整性

必须同时满足：

- 23 个严格 PIT 日期及 513 个候选集合勾稽一致；
- 输入文件、overlay manifest 和代码哈希固定；
- 可计算开盘区间的候选比例至少 **95%**；
- 事件计算无来源混合、未来棒、非法补值或未解释集合缩减；
- 两次全新进程产物及 deterministic digest 完全一致。

不满足则 `BLOCKED_DATA` 或实现问题时 `FAIL_IMPLEMENTATION`。

### 9.2 事件覆盖

在数据完整性通过后，必须同时满足：

| 项目 | 最低要求 |
|---|---:|
| 全候选首次 ORF 事件 | ≥40 条 |
| 全候选事件覆盖 entry_date | ≥12 日 |
| TRAIN 事件 | ≥12 条且 ≥5 个 entry_date |
| VALIDATION 合计事件 | ≥12 条且 ≥5 个 entry_date |
| E2 事件覆盖 | ≥3 个 entry_date |
| E3 事件覆盖 | ≥3 个 entry_date |
| `low_mfe_to_event=true` | ≥20 条且 ≥8 个 entry_date |

未达到即 `INSUFFICIENT_EVENT_COVERAGE`，不得降低门槛或改事件定义。全部通过才是 `READY_FOR_KIMI_PHASE_A_REVIEW`，仍需 Kimi 另发授权。

---

## 十、未来阶段 A 的预注册边界（现在不运行）

只有 Kimi 根据覆盖结果另发任务，才允许计算结果标签。届时不得重新选择定义：

- 唯一因子：`ORF_RECLAIM_FAILURE`，预设与后续 30 分钟收益负相关；
- 主标签：`forward_close_return_30m = close[t+6]/close[t]-1`，只使用事件后六根完成棒；
- 不足六根为开放／标签不足，不填 0；
- 主聚簇：`candidate_code × entry_date × event_date`，并按 entry_date 聚合；
- 多重检验仅一个主因子，BH-FDR `m=1，q=0.10`；
- TRAIN 要求方向为负、按入场日聚簇显著、去最大入场日后仍为负；
- VALIDATION 要求 E2／E3 分别披露且方向一致，不能只报合并显著；
- 同时披露低 MFE、非低 MFE、pop／非 pop 和去最大日；
- 阶段 A 无提名立即停止，不运行退出收益。

这些规则只用于防止后续漂移，**本任务不得计算上述标签或统计量。**

---

## 十一、未来阶段 B 的硬边界（现在不运行）

若阶段 A 有提名，也必须另写阶段 B 授权：

1. 只在冻结真实 fresh 持仓上相对 **P1** 配对，不只相对原始 A；
2. ORF 信号下一棒 open 成交，单次退出，费用与 P1 同源；
3. D+1 10:00 前 ORF 信号和退出必须为 0，真实 pop 优先并逐键一致；
4. P1 目标、原止损和到期优先顺序明确，缺棒及一字不可卖 fail-closed；
5. 披露费后均值／中位、按真实退出日聚簇、最差逐笔、MDD、10／20bp、晚期、低 MFE 和右尾；
6. 被 ORF 提前卖出后原本会 pop／达到 +2% 的案例必须逐笔列出，不得只看均值；
7. 历史通过也不等于自然前向、模拟盘参数变更或实盘放行。

---

## 十二、实现与产物

### 12.1 允许新增文件

```text
core/osc_orf_1.py
scripts/experiment/osc_orf_1_data_audit_20261218.py
tests/phase3/test_osc_orf_1_data_audit.py
```

不得修改生产 executor、hooks、decision、排序、退出、账本、通知、委托或生产缓存。不得修改既有 005、修复 overlay 和其他研究现场。

输出仅写新目录：

```text
t_io/validation/osc_orf_1_data_audit_20261218/
```

### 12.2 必需产物

- `config.json`：本任务完整定义、时间块和覆盖闸；
- `input_manifest.json`：所有输入路径、字节数、SHA256 和来源；
- `opening_range_coverage.csv`：逐候选区间及无效原因；
- `orf_events.csv`：只含事件与当时信息，不含未来收益；
- `event_coverage_by_date.csv`：逐日破位、收复、ORF、低 MFE、下一棒覆盖；
- `invalid_samples.csv`：缺棒、非法、重复、断链及开放删失；
- `novelty_audit.csv`：与 range_position、ATTACK、REPAIR、BE1、V0～V6 的机制差异；
- `feature_causality_audit.csv`：每个输入最新时点与事件时点；
- `coverage_summary.json`：第九节全部闸门的实际值；
- `proposed_phase_a_freeze.json`：只复述冻结定义和样本，不含绩效；
- `summary.json`／`decision.md`；
- `deterministic_digest.txt`。

### 12.3 最少测试

1. 开盘区间只用入场日六根已完成棒；
2. 入场后新高／新低不改写 OR_HIGH／OR_LOW；
3. 破位棒不当作收复失败；
4. 后续棒 high 触及但 close 未收复才触发；
5. close 收复后状态复位，可区分后续新破位；
6. 每个候选最多一个 ORF；
7. D+1 10:05 前无 ORF，14:35 后无可动作事件；
8. 当时 MFE 不含买入前高点和事件后高点；
9. 缺棒、重复、非法和开放删失分别处理，不填 0；
10. 输入无收益文件，产物无收益字段；
11. TRAIN／VALIDATION 日期不交叉；
12. 覆盖不足时不能自动进入阶段 A；
13. 双进程确定性及输入哈希一致。

完成后实跑并报告真实数量：

```bash
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_orf_1_data_audit -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_attack_state_1 -v
python scripts/run_regression.py --fast
```

---

## 十三、安全边界

禁止：

- 修改生产策略、参数、买卖点、选股排序、通知链、账本、委托链或生产缓存；
- 运行 `MODE_LIVE`，进行真实或模拟盘委托；
- Git 提交、checkout、reset、rebase 或清理他人修改；
- 新拉外部行情、混合数据源或回填生产缓存；
- 启动 GAP、板块、ATTACK、REPAIR、ORF 收益阶段或其他新机制；
- 根据事件覆盖结果放宽闸门。

## 十四、最终报告格式

依次写：

1. 一句话阶段 0 裁决；
2. 输入来源、哈希及 23 日／513 候选勾稽；
3. 开盘区间覆盖率与全部无效原因；
4. 唯一状态机及因果审计；
5. 全候选、TRAIN／VALIDATION、E2／E3、低 MFE 事件覆盖；
6. 第九节逐项闸门 PASS／FAIL；
7. 未计算收益、未读取收益输入的证明；
8. 双运行确定性、测试和生产零变更；
9. 是否建议 Kimi 另开阶段 A。

**本任务完成标志是“知道 ORF 是否有足够合法事件可研究”，不是“证明 ORF 能赚钱”。**
