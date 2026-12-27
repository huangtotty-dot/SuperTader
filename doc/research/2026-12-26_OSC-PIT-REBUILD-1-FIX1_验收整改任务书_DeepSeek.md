# OSC-PIT-REBUILD-1-FIX1：验收整改任务书（交 DeepSeek）

> 冻结日期：2026-12-26  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 父任务：`doc/research/2026-12-26_OSC-PIT-REBUILD-1_研究验证体系重构任务书_DeepSeek.md`  
> 被验收报告：`doc/research/2026-12-26_OSC-PIT-REBUILD-1_重构结果与机制裁决.md`  
> 版本：`osc-pit-rebuild-1-fix1-v1`  
> `research_only=true`  
> `production_change_authorized=false`  
> 定位：**只整改本轮验收发现的统计、审计、复现、门槛和测试缺陷；不重新扫参，不新增策略，不恢复生产。**

---

## 一、任务来源与当前裁决

Kimi 已对父任务的代码、测试、A／B 两套运行产物、逐笔样本、统计口径、组合与账户对账进行独立验收。

### 1.1 已通过、必须保留的成果

1. D1 价格前视修复、top4 先冻结再读取未来路径；
2. D2 生产 decision／executor 纯函数适配；
3. D3 未闭合、缺数据、未成交状态保留，未补 0；
4. D4 新管线卖侧布尔语义修复，旧 A／B 保留 `needs_recompute`；
5. D5 费用单位、最低佣金和整手处理；
6. D7 自然仿真版本分层，未混算；
7. D8 未对账时禁止输出 OSC 精确收益率的禁报门；账户快照虽可对平，但累计差额 −58,400.42 元仍未解释，本任务不得通过改账本来消除差额；
8. Manifest 输入、代码和 Git 身份记录，以及 A／B 双运行核心产物一致性。

独立复算已确认：

- 13 项核心产物 A／B 字节一致；
- Manifest 输入均为 13,323 项；
- 380 笔 selected 中，resolved 242、no_fill 122、missing_data 15、open_censored 1；
- 非闭合收益均为空，闭合收益均非空；
- B0 扣费逐笔均值 −0.7835011684%，日期整簇 95% CI [−1.8756883074%，+0.3387075722%]；
- 日等权均值 −0.2831579032%，95% CI [−1.5753448909%，+1.0208587563%]；
- 5 日块 95% CI [−1.6578394940%，+1.1066713297%]。

**本任务不是推倒重做，不得破坏上述已经通过的约束。**

### 1.2 当前验收结论

**最终验收不通过，原裁决文档暂不签收。**

必须整改的七个工作包为：

| 编号 | 工作包 | 当前问题 |
|---|---|---|
| F1 | B4 收益时段分解 | 只验证乘法毛收益恒等式，却把它写成各段加和贡献已对账 |
| F2 | B1 卖侧机制比较 | B0／B1 resolved 样本不同，却直接比较条件均值并解释显著性 |
| F3 | OOS 与恢复门槛 | OOS 名称下使用全样本、组合 CI 判定不完整、若干条件硬编码、空样本仍 READY |
| F4 | 冻结输入与 revision | 最终运行依赖工作区外 Temp 冻结目录 |
| F5 | 组合与机制逐笔审计 | 组合及 B1～B3 缺原始逐日／逐笔产物，汇总值不能独立重算 |
| F6 | 代理边界 | 涨停 no_fill 被写成实际不可成交；82 天重建池缺历史 as-of 宇宙血缘 |
| F7 | 回归阻断 | 全量回归有 2 个基线外失败，不能沿用“基线外 0”的交付结论 |

### 1.3 唯一允许保留的生产裁决

> **当前没有生产级正期望证据，恢复条件未满足，不得恢复生产。**

这表示“尚未证实正期望”，不表示“已经证明长期期望恒等于 0”，也不表示“已经证明未来必然亏损”。全部 380 笔仍为 `proxy_replay`，不得升级为 production-grade。

---

## 二、范围、现场保护与禁止事项

### 2.1 本任务允许修改

- `core/osc_pit_rebuild1.py`；
- `scripts/experiment/osc_pit_rebuild1_20261226.py`；
- 对应的 OSC 研究测试文件；
- 为解决 F7 而必须修改的测试夹具、测试隔离代码；
- 新增的 FIX1 文档和新 revision 研究产物。

若 F7 的证据证明根因不在测试夹具，而在非 OSC 生产数据层，必须单列根因、最小修改范围和影响证明；只允许修复取数／测试隔离缺陷，不得改变任何交易信号或策略行为。

### 2.2 明确禁止

1. 不修改 OSC 生产买侧、卖侧、top4、排序、预算、委托、通知、账本和生产参数；
2. 不新增机制臂，不扫 pop、止损、缺口、情绪、超跌或板块参数；
3. 不通过删除 no_fill、missing_data、open_censored 或不利样本来改善结果；
4. 不把未闭合、未成交或缺数据收益填 0；
5. 不修改 `scripts/run_regression.py` 基线，不新增豁免，不删除、跳过或弱化失败测试；
6. 不覆盖 `run_20261226_a`、`run_20261226_b`、原裁决文档、原任务书和原始输入；
7. 不修改或清理 owner 的既有 tracked／untracked 改动，不 checkout、reset、rebase；
8. 不创建或修改 KILL_SWITCH，不停开新仓，不执行真实或模拟委托；
9. 不提交 Git、不上传仓库；
10. 不在工作区外创建新的研究输出或冻结副本。

### 2.3 现场保护

只读参考证据：

- `.agent_tmp/osc_pit_rebuild1_acceptance_checks.py`
- `.agent_tmp/osc_pit_rebuild1_acceptance_checks.json`
- `t_io/validation/osc_pit_rebuild1/run_20261226_a/`
- `t_io/validation/osc_pit_rebuild1/run_20261226_b/`

上述文件不得覆盖。需要引用时复制到新 run 目录，并记录源路径、字节数和 SHA256。

---

## 三、F1：重做 B4 加和贡献与净收益对账

### 3.1 当前缺陷

`core/osc_pit_rebuild1.py` 的 `decompose_trade_periods()` 当前验证：

```text
(1+r_d0)(1+r_overnight)(1+r_d1_morning)(1+r_residual)-1 = gross_return
```

该恒等式只说明分段简单收益连乘可还原毛收益，不能说明：

```text
D0贡献 + 隔夜贡献 + D+1早盘贡献 + 残余贡献 + 费用 = 净收益
```

当前交付数据中：

- 报告组件均值加费用：−0.8034450962%；
- B0 净均值：−0.7835011684%；
- 平均加和残差：−0.0199439278 个百分点；
- 单笔最大绝对加和残差：3.7235141164 个百分点。

因此原文“全部 reconciled=True”和“负贡献”解释尚不能签收。

### 3.2 必须实现的统一口径

对每笔 resolved 交易，令：

- `E`：D 日 10:00 入场价；
- `C0`：D 日收盘价；
- `O1`：D+1 开盘价；
- `M1`：D+1 10:00 价格；
- `X`：最终退出价。

以入场价 `E` 为统一分母，输出百分比贡献：

```text
contrib_d0_after10_pct = (C0 - E)  / E × 100
contrib_overnight_pct  = (O1 - C0) / E × 100
contrib_d1_morning_pct = (M1 - O1) / E × 100
```

若交易在 D+1 10:00 按 `pop_sell` 退出：

```text
contrib_residual_pct = 0
```

否则：

```text
contrib_residual_pct = (X - M1) / E × 100
```

费用字段保持：

```text
gross_ret_pct = (X / E - 1) × 100
fee_drag_pct  = net_ret_pct - gross_ret_pct
```

必须逐笔满足：

```text
contrib_d0_after10_pct
+ contrib_overnight_pct
+ contrib_d1_morning_pct
+ contrib_residual_pct
+ fee_drag_pct
= net_ret_pct
```

允许浮点误差：小数收益口径 `1e-9`，或百分点口径 `1e-7`。不得用四舍五入后的展示值完成对账。

### 3.3 字段与测试要求

1. 保留原乘法检查，但改名为 `multiplicative_gross_reconciled`；
2. 新增 `additive_net_reconciled` 和 `additive_net_residual_pct`；
3. `reconciled` 若保留，只能表示加和净收益对账，不得再仅表示乘法毛收益对账；
4. 测试必须覆盖普通多日退出、D+1 10:00 退出、正收益、负收益和费用拖累；
5. 测试应故意破坏任一分段，确认对账会失败，防止恒真断言；
6. 不改变 B0 入场、退出、费用、样本状态和收益本身。

### 3.4 同输入下的验收参考值

以下仅为验收反证和复算参考，不是调参目标：

| 组件 | 加和口径均值 |
|---|---:|
| D 日 10:00 后 | −0.2673393696% |
| 隔夜 | −0.1057872534% |
| D+1 早盘 | +0.0877779630% |
| 残余多日 | −0.4294981282% |
| 费用 | −0.0686543802% |
| 合计／B0 净均值 | −0.7835011684% |

若新结果偏离上述参考，必须给出逐笔差异和代码原因，不得静默漂移。

---

## 四、F2：B1 改为共同样本配对推断

### 4.1 当前缺陷

原报告：

- B0 resolved=242；
- B1 resolved=245；
- 直接用两个 resolved-only 条件均值差解释“改善约 +0.41pp”；
- 用 B1 自身 CI 跨 0 支持“两臂差异不显著”。

两种说法都不成立。不同闭合集合的条件均值差包含样本选择影响；单臂 CI 也不能替代两臂差值的 CI。

### 4.2 必须交付的配对统计

以 `date + code` 为交易键，在同一冻结 selected 集合、同一入场、同一费用和同一切片下比较 B0／B1：

1. 输出 B0／B1 全状态转移矩阵；
2. 输出 common_resolved、b0_only_resolved、b1_only_resolved、两者均非 resolved 的数量；
3. 对两臂均为 resolved 的共同集合计算逐笔差：

```text
paired_diff_i = ret_net_pct_B1_i - ret_net_pct_B0_i
```

4. 报告共同样本数、配对差均值、中位数、标准差；
5. 配对差的主要 CI 必须按入场日整簇 bootstrap：每次重抽样日期簇后，同时取该日期的两臂差值，不得分别 bootstrap 两臂再相减区间；
6. 同时给日等权配对敏感性：每日先在共同样本内等权，再对日期做对应 CI；
7. 对非共同闭合样本给出清单和状态原因，必要时做最佳／最差边界敏感性，不得补 0；
8. 预注册、随机种子、bootstrap 次数和日期簇定义必须与 B0 保持可追溯一致。

### 4.3 文档措辞门槛

- 只有配对差 CI 才能支持“B1 相对 B0 改善／恶化及不确定性”；
- CI 跨 0 时只能写“未检出明确差异”，不能写“证明无差异”；
- 未完成配对推断前，撤回“改善约 +0.41pp”和“差异不显著”；
- 不得根据配对结果新增卖侧参数或选择最优退出规则。

---

## 五、F3：修复 OOS、恢复门槛与空样本状态

### 5.1 OOS 条件必须来自真正 OOS

当前 `oos_net_mean_above_frozen_threshold` 使用全样本 B0 的逐笔／日等权均值，名称与数据来源不符。

整改要求：

1. 全样本 B0 只能标为 descriptive；
2. 当前只有描述性时间块、没有 confirmatory OOS 时，该门槛必须：
   - `passed=false`；
   - `observed=null` 或明确 NA；
   - `na_reason=confirmatory_oos_not_available`；
3. 不得再用全样本 B0 数值冒充 OOS 观测值；
4. 若未来新增真正 walk-forward，必须另开预注册和 revision，本任务不补做参数训练。

### 5.2 组合 estimand CI 判定

`portfolio_estimand_ci95_lower_gt_zero` 不得只检查逐笔 CI。

至少同时输出并判断：

- 逐笔均值对应的日期整簇 CI 下界；
- 日等权均值对应的日期 CI 下界；
- 若声明事件组合收益通过门槛，必须使用事件组合日收益自身的匹配 CI，不能用逐笔 CI 代替。

当前预注册若要求逐笔／日等权均通过，则两者任一缺失或下界不大于 0，条件均为失败。

### 5.3 消除硬编码，保留生产禁授权

1. `natural_forward_same_version_sufficient` 必须从实际版本、闭合样本数、账本和规则身份计算；
2. `data_completeness_and_manifest` 必须从 proxy 比例、VWAP／1min 覆盖、Manifest 完整性计算；
3. `no_unexplained_version_mixing` 必须读取实际版本对账结果；
4. 使用 `all_conditions_passed = all(condition.passed)`，不得留下未使用的 `failed_any`；
5. 可以计算 `recovery_eligible = all_conditions_passed`，但即使为 true，也只能表示“可提交 owner 审核”；
6. 无论结果如何，本任务始终输出：
   - `production_change_authorized=false`；
   - `canary_not_authorized=true`；
   - `production_ready=false`（只要仍为 proxy）。

### 5.4 空样本与状态词表

- `selected=0` 时不得返回 READY；
- 应返回 `BLOCKED_DATA`，保留空表表头、原因和 Manifest；
- resolved=0、OOS 不可用、组合日序列不足时均不得伪造通过；
- 状态词表沿用父任务，不新增含混的 succeeded／ready 来掩盖数据缺口。

### 5.5 必增合成测试

1. 全样本均值很高但没有 confirmatory OOS，门槛仍失败；
2. 逐笔 CI 下界为正、日等权 CI 跨 0，组合 CI 条件失败；
3. 所有条件构造为通过时，`all_conditions_passed=true`，但生产授权仍 false；
4. 任一条件失败时，`recovery_eligible=false`；
5. 自然前向样本数变化会改变对应条件，而非硬编码；
6. selected=0 返回 `BLOCKED_DATA`；
7. proxy 数据无论收益多高都不能令 `production_ready=true`。

---

## 六、F4：迁移冻结输入并生成新 revision

### 6.1 当前缺陷

最终 A／B 运行实际依赖：

`C:\Users\Lenovo\AppData\Local\Temp\osc_pit_rebuild1_frozen_20261226`

共 13,375 个文件、1,721,784,159 字节，全部在工作区外。Temp 清理后将无法按交付 Manifest 复现。

### 6.2 整改要求

1. 将现有冻结输入复制到：

```text
t_io/validation/osc_pit_rebuild1/frozen_inputs/<frozen_input_id>/
```

2. `<frozen_input_id>` 应来自内容 digest，不得使用容易冲突的日期目录；
3. 复制后逐文件核对相对路径、字节数和 SHA256；
4. 新 `frozen_input_manifest.json` 同时记录源 Temp 路径和新工作区路径；路径变化不得改变内容哈希；
5. A／B 两个新 run 必须共享同一冻结目录，不得各复制一份后发生漂移；
6. 新 run 的所有实际输入路径必须位于工作区内；
7. 冻结目录完成后按只读输入对待，运行过程中不得更新；
8. 输入或代码变化必须产生新 revision，不覆盖旧 run。

### 6.3 新运行身份

建议使用：

```text
run_20261226_fix01_a
run_20261226_fix01_b
```

若目录已存在且身份不同，拒绝覆盖并递增 revision。旧 `run_20261226_a/b` 永久保留为父 revision。

---

## 七、F5：补齐组合与机制臂原始审计产物

### 7.1 组合仿真必须新增

1. `portfolio_daily.csv`：日期、现金、持仓市值、权益、日收益、回撤、已实现／未实现盈亏、费用、持仓数和数据状态；
2. `portfolio_fills.csv`：成交日期、代码、方向、数量、价格、金额、费用、现金后值、成交后来源持仓；
3. `portfolio_closed_trades.csv`：入场／退出、数量、费用、净收益、持有天数、退出原因；
4. `portfolio_no_fill.csv`：日期、代码、原因、反事实收益及其来源；
5. `portfolio_open_positions.csv`：代码、数量、入场、期末标价、浮动盈亏和右删失原因；
6. `portfolio_summary.json`：样本区间、初始现金、期末权益、总收益、最大回撤、闭合数、未成交数、内部对账和输入／代码哈希。

### 7.2 组合对账必须可由原始表重算

至少验证：

- 每日 `cash + market_value = equity`；
- 初始现金、现金流、费用、已实现和未实现盈亏可解释期末权益；
- 最大回撤可由 `portfolio_daily.csv` 重算；
- 闭合交易数、no_fill 数和开放持仓数与明细一致；
- 现金不足、整手、最低佣金、T+1 和持仓不加仓约束没有被绕开；
- `portfolio_reconciliation.csv` 的真实账户对账与组合仿真对账分文件或分 `scope` 明确区分，不能混用。

当前报告参考值：组合总收益 −35.9138866892%、最大回撤 −47.1902472733%、闭合 221 笔、未成交 156 笔。新增落盘不应静默改变结果；如发生变化，必须给逐笔原因。

### 7.3 机制臂必须新增逐笔明细

推荐输出长表 `mechanism_trades.csv`，至少包含：

```text
arm_id, date, code, status, entry, exit_date, exit_price,
ret_net_pct, fee_drag_pct, no_fill_reason, opportunity_cost_pct,
match_id, pool_source, proxy_flag
```

B0～B3 均须覆盖，键值可与 selection／trades 对照。B4 使用 `returns_by_period.csv`。汇总 CSV 中的每个数字都必须能由明细重算。

---

## 八、F6：收紧涨停成交与历史宇宙代理边界

### 8.1 涨停 no_fill

当前规则 `high=close=涨停价` 是保守代理，不是盘口排队事实。122 笔中仅 1 笔为 `low=high=close`，其余 121 笔均为 `low<high=close`。

必须整改：

1. 正文统一写“按保守代理规则记为未成交”，不得写成已观察到的“实际无法买入”；
2. 保留当前规则作为主口径，不为了改善收益改规则；
3. 新增 `execution_sensitivity.csv`，至少包含：
   - S0：当前保守 no_fill；
   - S1：仅对 121 笔 `low<high=close` 做显式“假设可按 10:00 收盘价＋既定成本成交”的乐观敏感性；1 笔一字板仍 no_fill；
4. 敏感性必须保留后续退出、费用、删失和状态，不得把新增成交当无风险收益；
5. 报告样本占比变化及其对均值、CI、组合结果的影响；
6. 没有盘口数据时，不把 S1 解释为真实可成交，只解释为假设边界。

### 8.2 82 天重建池的宇宙与板块血缘

当前 82 个无生产快照日使用当前 `full_market_meta()`、`universe_board_map()`、watchlist／industry_map 重建历史池，不是历史 as-of 宇宙。它不是价格前视，但可能产生宇宙和板块归属偏差。

必须在 selection、trades、source_inventory 和报告中明确：

- `pool_source=production_snapshot` 或 `current_universe_reconstructed`；
- universe、watchlist、board map 的来源路径、内容哈希、可见时间；
- 无历史 as-of 时填 NA 原因，不得伪造 visible_time；
- `price_pit_pass=true` 不等于 `universe_pit_pass=true`；
- 按 pool_source 分层报告 selected／resolved／no_fill／missing、均值和匹配 CI；
- 时间块结论需同时披露 pool_source，不得把全部差异解释为市场阶段。

验收诊断参考：重建池 168 笔闭合均值 −0.9819137709%，快照池 74 笔闭合均值 −0.3330509357%。两组均为负只说明“不恢复生产”的方向暂未改变，不证明估计无偏。

---

## 九、F7：清除两项基线外回归失败

### 9.1 当前实测结果

本轮独立全量回归：

- 总条数 3,371；
- 26 个唯一失败，其中 24 个属于脚本既存基线；
- **基线外新增 2 个，退出码 1**；
- 与原文“3,351 条、基线外 0”的交付记录不一致，必须以新实测为准。

### 9.2 `test_struct_prefetch_equivalence` 稳定失败

失败用例：

`phase3.test_struct_prefetch_equivalence.TestPrefetchEquivalence.test_逐元素等价`

错误：

`ValueError: All arrays must be of the same length`

该用例单独复跑仍失败，不能解释为全量回归随机串扰。

整改要求：

1. 查明测试夹具或生产数据层的实际根因；
2. 优先修复测试数据构造和隔离，不改变被测等价性语义；
3. 不得删除断言、跳过该用例或加入基线；
4. 若确需修改非 OSC 生产数据层，按 §2.1 提供最小根因和行为不变证明；
5. 单独运行该模块必须全部通过。

### 9.3 生产树写隔离失败

全量隔离检查发现：

`t_io/cache/daily_kline/600362.json`

被修改；单独复跑上述测试后，该文件修改时间再次更新。测试本身使用 600362，必须排查其实际写路径。

整改要求：

1. 测试声称使用假 chart_cache、不碰网络、不写磁盘，就必须真正做到；
2. 所有缓存、临时状态和写路径重定向到独立临时根目录；
3. 屏蔽真实 provider／网络调用，不能出现真实 SSL 连接或 GM／腾讯兜底访问生产缓存；
4. 不清理、不回滚 owner 既有缓存，只保证后续测试不再修改；
5. 新增前后元数据断言，证明测试不会写 `t_io/cache`、`t_io/state` 和生产 ledger；
6. `external_concurrent` 与测试自身写入分开报告，不得用外部并发掩盖测试写生产树。

### 9.4 回归环境纪律

快速／全量回归只能在工作区静止、无并行写入、GUI 主循环退出后执行。环境不满足时记录阻断，不得伪造通过，也不得新增基线例外。

---

## 十、必须交付的文件与新文档

### 10.1 新 run 目录

在 `run_20261226_fix01_a/b` 下至少交付：

1. 父任务原要求的 16 项产物；
2. 本任务新增的 6 项组合／审计产物；
3. `mechanism_trades.csv`；
4. `execution_sensitivity.csv`；
5. `paired_mechanism_stats.json`；
6. `recovery_gate.json`；
7. `regression_results.txt`；
8. `fix_acceptance_matrix.md`，逐项列 F1～F7 的代码、测试、产物和剩余限制。

### 10.2 新裁决文档

新增：

`doc/research/2026-12-26_OSC-PIT-REBUILD-1-FIX1_整改结果与机制裁决.md`

不得覆盖旧裁决文档。新文档必须明确：

- 旧文档哪些结论被修正、哪些仍有效；
- B1 使用配对差后的结论；
- B4 使用加和口径后的结论；
- 组合结果可由哪些明细重算；
- OOS 和恢复门槛的真实数据来源；
- no_fill 与重建宇宙的代理边界；
- 当前仍为 proxy，未授权生产或 canary。

---

## 十一、必须执行的测试与回归

### 11.1 OSC 目标测试

```bash
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1 -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1_mechanism -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1_portfolio -v
python -W error::ResourceWarning -m unittest tests.phase3.test_cost_model tests.phase3.test_osc_decision_record tests.phase3.test_osc_days_held_calendar tests.phase3.test_osc_pack_v2 tests.phase3.test_osc_prescreen_tiebreak -v
```

原 96 项必须继续通过，新加测试另计，不得通过删除旧测试维持数量。

### 11.2 F7 专项测试

```bash
python -m unittest tests.phase3.test_struct_prefetch_equivalence -v
```

并运行新增的生产树写隔离测试。专项测试必须真实执行，不得只贴历史日志。

### 11.3 快速与全量回归

```bash
python scripts/run_regression.py --fast
python scripts/run_regression.py
```

验收要求：

- fast 退出码 0；
- full 退出码 0；
- 基线外新增 0；
- `production_tree_write_isolation` 通过；
- `test_struct_prefetch_equivalence` 通过；
- 实际总数、基线内失败、基线外失败、耗时和环境全部记录；
- 基线内既存失败仍需列明，不得笼统称“全量全绿”。

---

## 十二、最终验收标准

### 12.1 数值与统计

- [ ] B4 每笔加和净收益残差在容差内，均值可由明细重算；
- [ ] B1 有共同样本配对差、日期整簇 CI、日等权配对敏感性和状态转移表；
- [ ] 不再用不同 resolved 集合的均值差或单臂 CI 解释两臂差异；
- [ ] B0／B1 非共同样本未删除、未补 0；
- [ ] 所有机制汇总均可由逐笔明细重算。

### 12.2 门槛与状态

- [ ] OOS 条件不再读取全样本 B0；
- [ ] 组合 CI 条件检查所有预注册 estimand；
- [ ] 所有门槛由实际数据计算，无硬编码通过／失败；
- [ ] selected=0 返回 `BLOCKED_DATA`；
- [ ] 任何情况下均未自动授权生产或 canary。

### 12.3 复现与审计

- [ ] 新冻结输入全部在工作区内，逐文件哈希验证通过；
- [ ] 新 A／B 同 Manifest 重跑核心产物和 digest 一致；
- [ ] 组合总收益、回撤、闭合和未成交数可由原始表重算；
- [ ] 真实账户对账与组合仿真对账未混淆；
- [ ] 账户累计差额未消失前，仍禁止 OSC 精确收益率。

### 12.4 代理与文档

- [ ] 涨停 no_fill 明确为保守代理，并有可成交敏感性；
- [ ] 82 天重建池有宇宙血缘、NA 原因和 pool_source 分层；
- [ ] 不把 CI 跨 0 写成期望为 0；
- [ ] 不把描述性时间块写成 confirmatory OOS；
- [ ] 不把 proxy 写成 production-grade。

### 12.5 回归与现场

- [ ] 原 96 项和新增测试通过；
- [ ] F7 两项基线外失败已清除；
- [ ] fast／full 满足 §11.3；
- [ ] 未修改回归基线或扩大例外；
- [ ] OSC 生产代码、配置、账本和运行状态零变更；
- [ ] 旧 run、旧文档和复核证据未被覆盖；
- [ ] 未提交 Git、未执行委托、未调整生产参数。

任一项不满足，最终状态只能是 `FAIL_IMPLEMENTATION` 或 `BLOCKED_DATA`，不得交付为验收完成。

---

## 十三、最终回报格式

DeepSeek 最终报告必须依次给出：

1. 最终状态及 `production_change_authorized=false`；
2. 修改文件清单和 OSC 生产零变更证明；
3. F1～F7 逐项修复位置、测试、产物和未决限制；
4. B4 加和公式、逐笔残差最大值和组件均值；
5. B1 共同样本、状态转移、配对差及匹配 CI；
6. OOS／恢复门槛每项真实观测来源与判定；
7. 冻结输入工作区路径、文件数、字节数、内容哈希和新旧 revision 关系；
8. 组合与机制臂原始明细路径，以及汇总值独立重算结果；
9. no_fill 敏感性和 pool_source 分层结果；
10. 实际测试命令、数量、回归环境、基线内外失败和退出码；
11. 明确声明未扫参、未恢复生产、未修改账本、未执行委托、未提交 Git；
12. 需要 owner 决定的事项只能作为后续审核建议，不得替 owner 做决定。

**本任务完成标志是“上一轮验收阻断全部有代码、测试和可重算产物闭环”，不是收益转正，也不是恢复交易。**
