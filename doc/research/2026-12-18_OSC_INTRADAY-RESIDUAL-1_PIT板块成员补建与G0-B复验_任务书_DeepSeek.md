# OSC_INTRADAY-RESIDUAL-1：PIT 板块成员补建与 G0-B 复验任务书（交 DeepSeek）

> 冻结日期：2026-12-18  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 任务边界：**只补建可追溯数据并复验 G0-B；不运行 J1 收益重放，不调参，不改生产。**

## 一、任务背景与唯一目标

上一轮已验收为 `ACCEPT_BLOCKED_DATA`：共同 fresh 42 笔中，入场日板块条目找到 41／42，但完整 PIT 成员名单、完整冻结窗口和 G0-B 有效样本均为 0／42。部分列出成员并集 1,188 只，统一 overlay 只覆盖其中 437 只。

本轮唯一目标是回答：

> 能否用入场日当时可见、完整且可追溯的数据，重建 42 笔持仓所属板块的 PIT 成员，并补齐冻结成员的统一 5 分钟数据，使原冻结定义下的 G0-B 真正通过？

即使 G0-B 通过，本轮也只能输出 `G0B_PASS_DATA_ONLY`，交 Kimi 验收后另行决定是否运行 J1；不得直接生成收益、晋级或上线结论。

## 二、必须先读的冻结文件

1. `doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_盘中板块退潮与冲高回撤_任务书_DeepSeek.md`
2. `doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_探索结果.md`
3. `doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_探索结果_Kimi验收结论.md`
4. `t_io/validation/osc_intraday_residual_1_20261218/config.json`
5. `t_io/validation/osc_intraday_residual_1_20261218/summary.json`
6. `t_io/validation/osc_intraday_residual_1_20261218/invalid_samples.csv`
7. `t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv`

冻结配置 SHA256 必须保持：

`8ea516784846638f7314b4f269084ee36bae862426a313b8e2efedd184b0f4de`

## 三、已查明的数据事实与线索

### 1. `daily_summary.json` 不能直接补全成员

`stock_hunter/modules/data_loader.py` 当前实现会：

- 每个板块只保留最多 12 个细分；
- 每个细分只保留最多 10 只个股；
- 将结果写入 `细分明细／个股`。

因此，`细分明细` 本质上是截断后的展示数据，不是完整成员归档。不得把已列出的 top-N 当成全体成员，也不得按 `股票数` 补齐未知代码。

### 2. 逐日 `market_YYYYMMDD.csv` 只是辅助线索

`stock_hunter/data/` 存在逐日行情快照，例如 `market_20261030.csv`、`market_20261204.csv`。抽查其字段只有代码、行情和技术字段，没有 `概念分类／概念板块／原分类`。

它们可用于核对当日股票宇宙、上市／交易状态和代码存在性，但**不能单独恢复板块成员**。不得拿当前 `watchlist_concept.json` 给这些历史代码打标签后冒充 PIT。

### 3. 板块生成依赖历史分类与合并配置

`DataLoader` 以 `watchlist_concept.json` 为分类来源，并经 `category_merge` 映射生成板块。历史重建必须同时固定：

- 当时完整的代码—概念分类／概念板块数据；
- 当时有效的 `category_merge`；
- 当时实际运行的合并、拆分和去重逻辑版本；
- 当日行情宇宙快照及其运行使用证据。

只有当前代码、当前分类和当前配置，不足以证明历史 PIT。

## 四、输出目录与生产隔离

所有新产物只写入：

`t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218/`

分钟数据写入其独立子目录，例如：

`t_io/validation/osc_intraday_residual_1_pit_rebuild_20261218/minutes/`

禁止：

- 覆盖上一轮被验产物或 Kimi 独立重放产物；
- 回写生产行情缓存、watchlist、daily_summary、stock_tags 或板块文件；
- 修改生产策略、参数、买卖点、通知链、账本和委托链；
- 运行 `MODE_LIVE`，发起真实或模拟盘委托；
- 通过缩短窗口、减少样本、调 J1 阈值或缩减广度分母换取通过。

## 五、阶段 P0：来源盘点与可恢复性裁决

先盘点，不得直接大规模补拉分钟。

### 1. 来源优先级

按以下顺序寻找可审计来源：

**A. 当时归档的完整运行输入／输出**

- 入场日实际使用的完整 watchlist／概念分类快照；
- 含完整代码—板块关系的逐日运行结果、明细 Sheet、数据库或归档文件；
- 能同时证明“内容完整”和“入场日运行时确实使用”的版本化快照。

**B. 可确定复现的历史输入组合**

- 逐日完整行情宇宙；
- 当日有效的完整分类快照；
- 当日有效的 `category_merge` 和生成代码；
- 可复现的哈希、运行日志或版本证据。

只有同时满足这些条件，才允许确定性重建，并重新生成成员后与原归档聚合计数对账。

**C. 外部历史成分数据**

仅在能证明外部分类与选股猎手自定义板块**逐股同义、历史版本一致**时使用。通用申万／中信行业、当前东财概念或名称相似板块不能替代“大消费、华为产业链”等自定义分类。若只能构造“近似板块”，记录为不可用，不得进入正式 G0-B。

### 2. 时间证据要求

- 文件mtime、当前文件内容或事后备份日期本身不等于 PIT 有效时间。
- Git提交时间也只能作为线索；必须有证据说明该版本在入场日运行时有效，不能用后来提交的回填历史。
- 每个来源记录 `source_id`、绝对路径／请求标识、`as_of_date`、`available_time`、抓取／归档时间、SHA256、完整性和使用证据。
- 退市、改名、曾上市但当前不在 watchlist 的股票不得被静默删除。

### 3. P0 输出与停止条件

输出：

- `source_inventory.csv`
- `source_provenance.json`
- `recovery_route_decision.md`
- `p0_summary.json`

每个共同样本键记录：入场日、板块、候选来源、完整性、时间有效性、分类同义性、是否可重建、不可重建原因。

若任何来源无法证明完整性和 PIT 有效性，该样本不得进入“已恢复”。若无法形成合规的 42／42 恢复路径，状态写 `UNRECOVERABLE_PIT`，保留证据并停止；不得先跑部分样本收益。

## 六、阶段 P1：完整成员表重建

仅在 P0 证明可恢复后执行。

### 1. 成员主表

输出 `membership.csv`，至少包含：

```text
code, entry_date, board, as_of_date, available_time,
effective_from, effective_to, source_id, source_sha256,
classification_version, merge_config_sha256, builder_code_sha256,
inclusion_rule, membership_status
```

要求：

- 一行代表一个 `code × entry_date × board` 成员关系；
- 同一键成员代码去重，但不得把多概念归属造成的重复误算成多只股票；
- 成员以入场日快照确定，并在该持仓 D+1～D+5 研究窗口冻结，后续名单变化不得回改该持仓成员；
- 42 个共同键逐一落表，不能只保存板块级汇总。

### 2. 排除与差异日志

输出：

- `membership_rejections.csv`：每个被排除代码、日期、板块、明确规则及来源；
- `membership_reconciliation.csv`：重建成员数与 `daily_summary.股票数`、细分数量及已有归档计数的对账；
- `membership_bias_audit.json`：幸存者偏差、当前分类污染、成员随时间异常收缩、退市／停牌处理及代码变更检查。

`股票数` 对账是必要检查，不是充分证明。即使数量相等，也必须证明代码集合及时间来源正确；数量不一致必须解释，不能随意增删代码凑数。

## 七、阶段 P2：统一 5 分钟覆盖补齐

### 1. 覆盖对象

- 只针对入场日冻结的完整成员；
- 窗口为该持仓 D+1～D+5，以及原冻结实现要求的实际持有路径；
- 复用现有统一 overlay 前必须核对其来源、价格基和完整性；缺员只补到本轮独立 validation 目录；
- 禁止混入既有生产缓存中口径不同的数据来凑覆盖。

### 2. 数据审计

每只股票记录：来源、请求窗口、抓取时间、事件时间范围、行数、SHA256、失败清单。单独检查：

- 重复棒、非法 OHLCV、缺失时钟、15:00 尾棒；
- 停牌和无成交 bar；
- 公司行动、复权／价格基；
- 成交量／成交额单位；
- 一字棒和可成交性；
- 代码交易所映射及跨源重叠冲突。

原规则下，信号时点任一冻结成员缺必要棒即 invalid；停牌导致的缺棒也不得用 0、前收盘价或缩减分母伪装成完整。若现有数据无法达到原冻结要求，如实保留 `BLOCKED_DATA`，不得在本轮发明新的停牌豁免。

### 3. 输出

- `minute_manifest.json`
- `minute_failures.csv`
- `member_minute_coverage.csv`
- `overlap_conflict_audit.json`

覆盖分母必须来自完整冻结成员表，而不是“已经成功下载的股票”。

## 八、阶段 P3：同一冻结配置下仅复验 G0-B

新建独立复验入口，不覆盖原 replay；可以复用已通过测试的核心函数，但不得修改 J1 参数、样本键、时点和执行定义。

复验必须固定：

- 共同 fresh 42 键及 pop 19／非 pop 23；
- 原 config SHA256；
- 入场日 PIT 成员及 D+1～D+5 冻结语义；
- 5 分钟时钟、统一 VWAP／mom15 口径及必要棒完整性；
- 缺失不填 0、不缩小分母、不删除样本。

输出：

- `g0b_recheck_by_sample.csv`
- `g0b_recheck_by_date.csv`
- `g0b_recheck_summary.json`
- `deterministic_digest.txt`
- `experiments.jsonl`
- `PIT板块成员补建与G0-B复验结果.md`

状态只允许：

- `G0B_PASS_DATA_ONLY`：全部数据闸通过，但未运行收益；
- `BLOCKED_DATA`：成员可部分恢复，但分钟或必要覆盖仍不合格；
- `UNRECOVERABLE_PIT`：无法取得可证明的完整 PIT 成员。

禁止写 `HISTORICAL_MECHANISM_SUPPORTED`、正式 challenger、生产放行或收益改善。

## 九、G0-B 通过的必要条件

必须同时满足：

1. 共同 42 键无增删、无替换，全部 fresh；
2. 42／42 入场日板块均有完整、同义、时间有效的 PIT 成员来源；
3. 42／42 成员代码集合通过对账与偏差审计；
4. 42／42 研究窗口使用入场日冻结成员，未被后续分类污染；
5. 每个样本、每个所需信号时点，冻结成员及必要棒覆盖均为 100%；
6. 所有缺失、重复、公司行动、价格基、停牌和单位问题均按原规则处理，无静默剔除；
7. 配置哈希不变，全部输入／代码／成员／分钟有清单和哈希，重复运行确定性一致；
8. `performance_executed=false`、`performance=null`，四张绩效表不存在或只有空表头；
9. `formal_challenger_authorized=false`、`production_change_authorized=false`。

任一项失败即不得写 `G0B_PASS_DATA_ONLY`。不得用 41／42、部分板块或“覆盖率已经很高”宣称通过。

## 十、测试与交付

至少新增离线测试：

1. 当前 watchlist 或后续成员变化不能改写入场日冻结集合；
2. 少一个成员、少一根必要棒、重复棒均使相应覆盖失败；
3. 缺失不得填 0，warmup 不得当成安全值；
4. 成员数相等但代码集合不同仍不能通过对账；
5. 无 PIT 时间证据的来源不能进入正式成员表；
6. 42 键和冻结配置不被补建过程改变；
7. G0-B 失败时不能生成任何收益结果；
8. 同一输入重复运行得到相同确定性摘要。

完成后实跑：

```bash
python -W error::ResourceWarning -m unittest <本轮新增测试模块> -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 -v
python scripts/run_regression.py --fast
```

最终报告按以下顺序：

1. 一句话状态：`G0B_PASS_DATA_ONLY／BLOCKED_DATA／UNRECOVERABLE_PIT`；
2. 42 笔来源恢复、成员完整性和冻结窗口覆盖；
3. 分钟补齐规模、失败清单和统一口径审计；
4. G0-B 逐项判定；
5. 测试实跑结果；
6. 明确声明未运行收益、未调参、未改生产、未授权晋级。

完成后把 `PIT板块成员补建与G0-B复验结果.md` 交给 Kimi 独立验收。
