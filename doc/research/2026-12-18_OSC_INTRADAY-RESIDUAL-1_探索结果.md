# 2026-12-18 OSC INTRADAY-RESIDUAL-1：盘中板块退潮 × 冲高回撤残差引擎探索结果

> 任务书：[2026-12-18_OSC_INTRADAY-RESIDUAL-1_盘中板块退潮与冲高回撤_任务书_DeepSeek.md](2026-12-18_OSC_INTRADAY-RESIDUAL-1_盘中板块退潮与冲高回撤_任务书_DeepSeek.md)  
> 版本：`osc-intraday-residual-1`  
> 实现：`core/osc_intraday_residual_1.py`、`scripts/experiment/osc_intraday_residual_1_replay_20261218.py`、`tests/phase3/test_osc_intraday_residual_1.py`  
> 产物目录：`t_io/validation/osc_intraday_residual_1_20261218/`  
> 安全边界：只读历史归档与 validation overlay；未修改生产选股、排序、买卖点、参数、通知链、账本、委托链或生产缓存；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。

已阅读任务书指定的 10 份前置文档（V0 预注册／重放路线、V3 P1残差、V4 R3 裁决、V5/V6 裁决、候选㊲裁决、BE1 预注册、亏损来源与下一阶段方向、低 MFE 修复复验 Kimi 验收结论）。

---

## 1. 一句话裁决

**`BLOCKED_DATA` —— G0-B 未通过：无法取得“入场日可见并冻结至 D+1～D+5 的完整 PIT 板块成员名单”，统一分钟 overlay 也只覆盖 922 只候选代码而非完整板块成员；按任务书第三节立即终止，未进入 J1 收益重放，本轮不输出任何收益表或晋级结论。**

`formal_challenger_authorized=false`；`production_change_authorized=false`。

---

## 2. G0-A 新奇性与 G0-B 数据覆盖

### 2.1 G0-A：新奇性审计（信息定义层面通过）

`novelty_audit.csv` 逐项对照 V0 R3／V3 C3、P2、V6、BE1：

| 对照旧规则 | 旧规则信息 | J1 新信息 | 规则是否同义 | G0-A |
|---|---|---|---|---|
| V0 R3 / V3 C3 `EXIT_SECTOR_BREAK` | 前一 EOD `daily_summary` 板块排名跌出前5／rank>10且恶化；个股 close<VWAP、mom3<0、EMA/MACD弱 | 盘中 PIT 板块成员 below-VWAP share、30m breadth delta、成员 median mom15；个股 running-high giveback>=1%+close<intraday VWAP | 不同义 | 通过 |
| P2 | 前一 EOD 板块排名跌落前5，下一交易日 10:00 全仓退出 | 不依赖 EOD 排名；D+1 10:00 后及 D+2..原退出日残差逐棒评估 | 不同义 | 通过 |
| V6 | 前一日 EOD V5 H2 Age-only 热度年龄概率<0.50 | 不使用年龄/生存概率；只用盘中成员 below-VWAP 广度 | 不同义 | 通过 |
| BE1 | P1+个股 high>=+2% armed 后 close<=成本保本线（同棒不退出） | 不使用保本线；running-high 回撤>=1%+close<vwap+盘中板块广度；armed 同棒可形成信号 | 不同义 | 通过 |

旧规则既有证据（用于说明并非换名重启）：V0 R3 fresh 4 笔（+1.070pp）、V3 C3 common 42 笔中改变3笔（+0.144pp，聚簇 t=0.886，不晋级）、V4 common R3 3笔（误杀代理2，不晋级）、P2 valid 10/no_event 46（+0.441pp，证据不足）、V6 改变1笔（+0.261pp，t=1.0，不晋级）、BE1 armed 7/退出3（均值−0.114pp，闸门失败）。

> 说明：G0-A 在“规则定义、信息字段、信息时点、板块集合、成交顺序均不同”层面通过；由于 G0-B 失败，没有生成 J1 事件，因此事件级“新增可评价退出数”无法在共同历史上计算。任务书要求 G0-A 或 G0-B 任一失败即终止，本次最终裁决由 G0-B 的 `BLOCKED_DATA` 决定。

### 2.2 G0-B：PIT 板块成分与分钟覆盖（失败）

共同 fresh 42 键（`common_p1.csv`，真实 pop 19／非 pop 23，全部 fresh）逐仓审计见 `invalid_samples.csv`、`coverage_by_date.csv`：

| 检查项 | 结果 |
|---|---:|
| 共同 fresh 持仓 | 42 |
| daily_summary 入场日找到板块条目 | 41 / 42（缺 1：301667，2026-10-20，底盘与发动机系统） |
| 完整 PIT 板块成员名单 | **0 / 42** |
| 子段（`细分明细`）成员数完整 | 0 / 42 |
| D+1～D+5 研究窗口内成员名单冻结完整 | **0 / 42** |
| sector_breadth 当日存在部分成员 | 8 / 42（仅部分强势/涨停成员，非完整成员） |
| prescreen_* 当日板块候选数可当完整成分 | 0 / 42（仅过滤后候选子集） |
| 部分列出成员去重并集 | 1,188 只 |
| 上述成员中在统一 overlay（922 只候选代码）内 | **437 / 1,188（36.8%）** |
| 部分列出成员逐行 5 日 46 棒完整覆盖 | 0 / 42 行 |
| G0-B 有效行 / 无效行 | **0 / 42** |

阻断原因：

1. `stock_hunter/history/daily_summary.json` 的板块条目只有 `股票数`、`细分数量` 与部分 `细分明细` 个股列表；多只子段 `个股` 数量小于 `股票数`（例如大消费 160 只但仅列 85 行/35 个子段中 12 段，华为产业链 61 只但列 98 行且去重 47 只、重复51），存在口径不一致与重复。无法作为完整 PIT 成员名单，更不能缩减分母后计算 breadth。
2. `stock_hunter/data/sector_breadth.json` 只到 2026-11-27，且仅含部分强势/涨停成员（如大消费15 vs 160），不是完整板块成分。
3. `prescreen_*.json` 仅含筛选后的候选（例如 2026-10-30 仅 396 只、32 板块），不是完整板块成员。
4. `stock_hunter/watchlist_concept.json`、`t_io/cache/em_boards_20261206*.json`、`t_io/cache/stock_tags/2026-12-18.json` 为当前或事后快照；任务书明确禁止拿当前分类/当前名单回填历史 PIT 成分。
5. 统一研究分钟序列 `t_io/validation/osc_entry_quality_repair_20261218/minutes` 虽 922/922 文件完整、来源与哈希固定，但只覆盖 922 只候选代码，不含完整板块成员；即使按不完整列出成员诊断，5 日 46 棒覆盖也不足（0/42 行完整）。

### 2.3 数据与价格基单独审计（G0-B 要求项）

- 统一 overlay：`tushare_stk_mins` 5min，请求窗口 `2026-09-01 09:00:00`～`2026-12-17 19:00:00`；922 文件、3,249,537 行、66,322 代码·日、新增时间戳1,311,233、替换非法旧条18、完整性审计问题0；生产缓存未修改（`production_cache_modified=false`）；manifest 哈希 `0bbf474c...`；overlay 聚合哈希 `2e705c...`（见 `input_manifest.json` 与 prior repair integrity audit）。
- 与旧缓存重叠：870/922 只代码存在数值差异，价格冲突805,296、volume冲突1,508,298、旧/新 volume 比值中位约0.01008（≈1/99）；统一 overlay 以 Tushare 同源为权威，不混合旧缓存口径。
- 主样本 42 只代码审计：重复 code-day **0**、非法棒 **0**、一字棒 **4,518**、D+1～D+5 缺46棒日 **0**、缺15:00日 **0**、事件时间范围 `2026-09-01 09:30:00`～`2026-12-17 15:00:00`。
- 公司行动/价格基：Tushare 5min 为原始日内价；`daily_kline` 与 overlay 15:00 收盘比值链检测到 **1** 处跳变（600211，2026-09-15，ratio 0.96995→1.0），已单独留痕；本任务未据此调整任何数据。板块 breadth 只用当日日内相对 VWAP 比较，不跨价格基拼接。

---

## 3. 停止位置、缺失数据与不能回答的问题

- **停止位置**：G0-B，在 J1 逐棒收益重放之前；`performance_executed=false`。
- **缺什么数据**：
  1. 入场日当时可见的**完整 PIT 板块成员名单**（并冻结至 D+1～D+5）；当前无任何逐日完整快照。
  2. 所有板块成员的**统一 5min OHLCV 研究序列**；现有 overlay 仅覆盖 922 只候选代码。
  3. 可追溯的逐日历史板块分类快照；当前 watchlist/em_boards/stock_tags 为事后或非入场日数据，禁止回填。
- **因此不输出收益表**：`signals.csv`、`pairs.csv`、`exit_audit.csv`、`ablation_pairs.csv` 均为仅表头的空表；没有 J1−P1 均值/中位/聚簇 t/MDD/10bp/20bp/去最大贡献/早晚/大消费/消融结果，也没有任何“触发不足视为稳健”的结论。
- 不能回答：H1 联合残差假设是否成立；J1/D-STOCK/D-SECTOR 是否能识别利润回吐；是否能覆盖≥5笔/≥3个真实A退出日；是否通过历史机制闸门。
- 后续只有在取得可追溯的逐日 PIT 完整板块成员名单（入场日冻结）与全部成员统一5min数据后，才允许按同一冻结定义重新做 G0-B 审计；不得用当前分类、事后名单、0 值或缩减分母回填。

---

## 4. J1 主结果与全部预注册闸门

**未进入绩效实验（G0-B 失败），不适用，无收益结论。**

已实现但未运行于收益重放的冻结引擎参数（`config.json`）：`armed +2%`、`stock_giveback>=1.0%`、`close<intraday_vwap`、`sector_below_vwap_share>=60%`、`sector_breadth_delta_30m>=20pp`、`sector_median_mom15<0`；D+1 09:35～10:00 禁用；D+1>10:00 与 D+2..原退出日残差；信号棒收盘形成、下一棒 open 成交；P1 目标优先；单次退出；一字下跌 `locked_sell_skip`；10/20bp 只收 J1 新增退出；无参数扫描。

---

## 5. 全部 J1 退出、最差样本、右尾误杀和消融

**未生成（G0-B 阻断）；无 J1 退出明细、无误杀标签、无 D-STOCK/D-SECTOR 结果。**

`exit_audit.csv` / `ablation_pairs.csv` 为空表头；不得用旧 V0/V3/V4/V6/BE1 样本代替 J1 结果。

---

## 6. 早晚、大消费、成本、去最大贡献与 MDD

**未生成（未进入绩效实验）。**

---

## 7. 测试实跑结果、输入哈希和复现命令

- 测试：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 -v` → **11 项全部通过**（覆盖未来棒/成员变化不影响历史、缺成员棒 invalid 不缩分母、warmup、D+1 10:00 前无 J1、入场日不卖、armed 同棒信号仅下一棒 open、P1 优先/单次退出/SL5与到期兜底/pop 一致、一字下跌 locked_sell_skip、J1 提前退出不重复吃后续 P1、费用/10-20bp/MDD 勾稽、G0 失败不出绩效结论、配置/输入哈希固定与确定性摘要）。
- 架构守卫：`python scripts/run_regression.py --fast` → **83 项，失败 0，守卫层全绿**。
- 复现命令：`python scripts/experiment/osc_intraday_residual_1_replay_20261218.py`。
- 关键哈希：
  - config：`8ea516784846638f7314b4f269084ee36bae862426a313b8e2efedd184b0f4de`
  - core：`bb7188d52abd7962192f50a885a0bf3f7d06289c7f76bcbf53c746e7e0ff5a63`
  - replay script：`7fa7e7ac8922dd4c7ad61a11c85c9c283f1a0be867d0002ea66e103aa940755f`
  - input manifest：`8ff7ca299f34b2b1c465b755d4c2b2a6bfb7f12d2ae79b5f508ec49c73749540`
  - 确定性输出摘要：`ebb24c77804c187f2c9a331d0e30080529ad5cd7b20261a2eb44da1b7858d211`（独立重复运行至临时目录摘要完全一致）
- 产物清单（`t_io/validation/osc_intraday_residual_1_20261218/`）：`config.json`、`input_manifest.json`、`novelty_audit.csv`、`coverage_by_date.csv`、`invalid_samples.csv`、`signals.csv`（空表头）、`pairs.csv`（空表头）、`exit_audit.csv`（空表头）、`ablation_pairs.csv`（空表头）、`summary.json`、`decision.md`、`experiments.jsonl`（本次运行1条，状态 `BLOCKED_DATA`）、`deterministic_digest.txt`。
- `experiments.jsonl` 已记录本次失败/阻断运行；不覆盖历史。

---

## 8. 授权与边界

- `formal_challenger_authorized=false`
- `production_change_authorized=false`
- 历史样本 42 键不是独立前向；本任务未启动独立前向记录（预留起点 2026-12-19；如后续实施需 Kimi 另行验收只读方案）。
- 未修改生产选股、排序、买卖点、参数、通知链、账本、委托链或生产缓存；未运行 `MODE_LIVE`；未做真实或模拟盘委托；未提交 Git。
