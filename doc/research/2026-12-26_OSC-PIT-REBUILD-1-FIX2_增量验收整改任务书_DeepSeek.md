# OSC-PIT-REBUILD-1-FIX2：增量验收整改任务书（交 DeepSeek）

> 冻结日期：2026-12-26  
> 委托方：Kimi／owner  
> 执行方：DeepSeek  
> 工作目录：`E:\superTrader`  
> 父任务：`doc/research/2026-12-26_OSC-PIT-REBUILD-1-FIX1_验收整改任务书_DeepSeek.md`  
> 被验收报告：`doc/research/2026-12-26_OSC-PIT-REBUILD-1-FIX1_整改结果与机制裁决.md`  
> 版本：`osc-pit-rebuild-1-fix2-v1`  
> `research_only=true`  
> `production_change_authorized=false`  
> 定位：**只闭合 FIX1 增量验收剩余的 F5 审计血缘与 F7 回归阻断，并修正两处文档表述；不重做统计研究，不扫参，不恢复生产。**

---

## 一、任务来源与当前裁决

Kimi 已对 FIX1 的代码、冻结输入、A/B revision、逐笔机制臂、组合原始明细、恢复门槛和回归结果进行独立增量复核。

### 1.1 已通过、必须原样保留的成果

1. **F1 通过**：242 笔 B4 均按统一入场价分母完成加和净收益对账，独立复算最大绝对残差约 `1.16e-14 pp`；组件均值合计 `−0.7835011684%`。
2. **F2 通过**：B0/B1 共同 resolved 样本 242 笔；配对差均值 `+0.4292424050 pp`，日期整簇 95% CI `[−0.0511761819%, +0.9304682566%]`；只能表述为“未检出明确差异”。
3. **F3 通过**：无 confirmatory OOS 时正确使用 `observed=null`、`na_reason=confirmatory_oos_not_available`；逐笔、日等权和组合日收益 CI 均参与门槛；未授权生产或 canary。
4. **F4 通过**：13,375 个冻结文件和 13,331 条运行输入哈希全部匹配，工作区外输入为 0；A/B 核心代码及预注册哈希一致。
5. **F6 通过**：S0/S1 数值可重算，涨停成交假设与真实排队事实已区分；宇宙来源、哈希、NA 原因和 pool_source 分层均已落盘。
6. OSC 目标测试 **109 项通过**：22＋12＋16＋59。
7. 快速回归 **95 项通过、基线外失败 0、退出码 0**。

**FIX2 不得推翻、重选或弱化上述成果。**

### 1.2 当前验收结论

**FIX1 增量验收不通过，暂不签收 `RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW`。**

独立审计脚本共 21 项检查，20 项通过，唯一失败为：

```text
f5_portfolio_summary_input_manifest_hash_present
```

另有两个必须闭环的工作包：

| 编号 | 工作包 | 当前阻断 |
|---|---|---|
| F5.1 | 组合输入 Manifest 哈希 | `portfolio_summary.json` 的 `input_manifest_sha256=null`，组合审计血缘不完整 |
| F7.1 | 结构预取专项与全量回归 | 当前默认 `python` 下专项 2 errors＋3 failures；全量有 3 个基线外新增唯一失败，退出码 1 |

另有两处不阻断数值结论、但必须修正的文档问题：B1-only 示例代码写错，以及 block_3 的 CI 措辞不符合实际区间。

### 1.3 唯一允许保留的生产裁决

> **当前没有生产级正期望证据，恢复条件未满足，不得恢复生产或 canary。**

全部 380 笔仍为 `proxy_replay`，不得升级为 production-grade。本任务完成只表示研究审计和回归阻断闭合，**不表示策略盈利、不表示可以恢复交易**。

---

## 二、范围、现场保护与禁止事项

### 2.1 允许修改

1. `scripts/experiment/osc_pit_rebuild1_20261226.py`：仅修复冻结清单哈希向组合汇总传递的路径及必要的失败关闭处理；
2. `core/osc_pit_rebuild1.py`：仅当组合汇总字段映射确有必要时做最小修改，不得改变收益、成交、退出、费用、样本状态或门槛语义；
3. `tests/phase3/test_osc_pit_rebuild1_portfolio.py` 及必要的 OSC 研究测试：新增哈希非空、真实匹配和异常失败测试；
4. `tests/phase3/test_struct_prefetch_equivalence.py`：只修复测试数据构造和测试隔离，不删除已有隔离断言；
5. 新增 FIX2 revision、研究产物和整改报告；
6. 新增一份 FIX2 裁决文档，不覆盖 FIX1 文档。

### 2.2 默认不得修改

本任务没有证据证明生产数据层存在新增缺陷，因此默认不得修改：

- `core/position_structure_feed.py`；
- `core/chart_cache.py`；
- `core/market_data.py`；
- OSC 生产买侧、卖侧、top4、排序、预算、委托、通知、账本、配置和运行状态。

修复测试夹具后，如果仍能独立复现真实 provider 兜底，必须保留最小复现、调用栈和生产树元数据证据，先以 `BLOCKED_IMPLEMENTATION` 回报并另开生产数据层任务；**不得在本任务中顺手改生产行为来追求测试变绿。**

### 2.3 明确禁止

1. 不修改 `scripts/run_regression.py` 基线，不新增豁免，不删除、跳过、弱化或拆分失败断言；
2. 不删除 `tearDown` 的 provider／真实缓存写入检查，不放宽 `production_tree_write_isolation`；
3. 不通过捕获并忽略异常、缩短测试数据后绕开断言、伪造哈希或硬编码验收值来消错；
4. 不重新扫参，不新增机制臂，不改变 no_fill、missing_data、open_censored 的处理；
5. 不把未闭合、未成交或缺数据收益填 0；
6. 不修改真实账户账本，不用改账方式消除累计差额 `−58,400.42447092121` 元；
7. 不覆盖 `run_20261226_a/b`、`run_20261226_fix01_a/b`、冻结输入、旧任务书和旧裁决文档；
8. 不清理或回退 owner 既有 tracked／untracked 改动，不 checkout、reset、rebase；
9. 不创建或修改 KILL_SWITCH，不停开新仓，不执行真实或模拟委托；
10. 不提交 Git、不上传仓库；
11. 不在工作区外创建新的研究输出、冻结副本或验收证据。

### 2.4 只读复核证据

以下文件只读，不得覆盖或改写：

- `.agent_tmp/osc_pit_fix1_acceptance_checks.py`；
- `.agent_tmp/osc_pit_fix1_acceptance_checks.json`；
- `.agent_tmp/osc_pit_fix1_full_regression_20261226.log`；
- `t_io/validation/osc_pit_rebuild1/run_20261226_fix01_a/`；
- `t_io/validation/osc_pit_rebuild1/run_20261226_fix01_b/`；
- `t_io/validation/osc_pit_rebuild1/frozen_inputs/fi-fb6651a54e306a3c/`。

若新 revision 需要引用复核证据，应按既有 Manifest 规范登记源路径、字节数和 SHA256，不得修改原文件。

---

## 三、F5.1：修复组合输入 Manifest 哈希血缘

### 3.1 已确认根因

当前产物：

```text
t_io/validation/osc_pit_rebuild1/run_20261226_fix01_a/portfolio_summary.json
```

第 54 行实际为：

```json
"input_manifest_sha256": null
```

runner 已在前面的 `freeze_info` 构造中读取正确文件并计算哈希：

```python
_fman = _FROZEN_ROOT / "frozen_input_manifest.json"
...
"manifest_sha256": R.sha256_file(_fman)
```

但后面 `scripts/experiment/osc_pit_rebuild1_20261226.py:685-690` 又只尝试：

```python
bundle["freeze_manifest_sha256"] = R.sha256_file(
    _FROZEN_ROOT / "freeze_manifest.json"
)
```

新冻结目录使用的是 `frozen_input_manifest.json`，旧文件名不存在，异常被吞掉后留下空值。`core/osc_pit_rebuild1.py` 的组合汇总只是读取该空 bundle 字段，不是统计计算错误。

### 3.2 最小修复要求

1. 组合汇总所需哈希必须来自本次实际使用的 `frozen_input_manifest.json`；优先复用已经计算的 `freeze_info["manifest_sha256"]`，避免维护两个可能漂移的文件名来源；
2. 若保留 `bundle["freeze_manifest_sha256"]` 字段，必须确保它与 `freeze_info["manifest_sha256"]` 同源、同值；
3. 当前冻结清单的验收参考 SHA256 为：

```text
7c452fe61573579bc69c17c6b2dec430e9976f59bd422e6ec8104d5637180f0c
```

该值是**当前冻结输入的审计参考**，不是允许写死在代码里的常量。运行时必须从实际文件计算；

4. `portfolio_summary.json.input_manifest_sha256` 必须是非空的 64 位小写十六进制 SHA256，并与本次 revision 对应冻结清单的实际文件哈希完全一致；
5. 冻结模式声明了 `_FROZEN_ROOT`，但清单缺失、不可读或哈希无法计算时，不得静默产出 `READY`／可提交审核状态。应明确失败或进入 `BLOCKED_DATA`，并记录原因；
6. 不修改 Manifest 内容 digest、frozen_input_id、文件清单和既有冻结输入字节。

### 3.3 必须新增的测试

至少覆盖：

1. 正确哈希从 `freeze_info`／真实清单传入组合 summary；
2. `None`、空字符串、非 64 位十六进制、与清单不匹配的哈希均不能通过审计；
3. 冻结清单缺失或不可读时不会伪造 READY；
4. 现有组合现金、持仓、费用、T+1、整手、不加仓、每日预算、收益和回撤测试继续通过。

单元测试应使用小型临时夹具，不要为了单测重复复制或哈希 1.7 GB 冻结目录；实际冻结清单匹配由新 revision 的产物级验收完成。

### 3.4 数值零漂移门槛

使用同一冻结输入重新生成 FIX2 A/B 后，以下值必须保持不变：

| 指标 | 必须保持的参考值 |
|---|---:|
| selected | 380 |
| B0 resolved / no_fill / missing_data / open_censored | 242 / 122 / 15 / 1 |
| B0 扣费逐笔均值 | −0.7835011684% |
| 组合 fills / closed / no_fill / open | 445 / 221 / 156 / 3 |
| 最终现金 | 35,520.56655420004 元 |
| 最终权益 | 320,430.5665542 元 |
| 总收益 | −35.91388668915999% |
| 最大回撤 | −47.19024727327765% |
| 已实现盈亏 | −170,789.41809100012 元 |
| 未实现盈亏 | −8,780.015354800014 元 |
| 总费用 | 12,379.4334458 元 |
| 账户累计未解释差额 | −58,400.42447092121 元 |

允许纯展示精度按既有格式输出，不允许底层数值漂移。若发生漂移，必须停止交付并给出逐笔差异与代码原因，不得更新参考值来迎合新结果。

---

## 四、F7.1：修复结构预取测试夹具并闭合全量回归

### 4.1 本轮真实复现结果

环境：

```text
Python 3.12.16
pandas 3.0.2
```

命令：

```bash
python -m unittest tests.phase3.test_struct_prefetch_equivalence -v
```

实际结果：**5 项中 2 个 errors＋3 个 failures。**

两个直接错误的共同位置：

```text
tests/phase3/test_struct_prefetch_equivalence.py:82-89
```

当前 `_daily()` 使用：

```python
n = 260
px = 10 + np.cumsum(rng.normal(0, 0.05, n))
dates = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=n)
```

本环境实际诊断得到：

```text
len(dates) = 259
len(px)    = 260
```

因此构造 DataFrame 时抛出：

```text
ValueError: All arrays must be of the same length
```

另外三个失败在 `tearDown` 检出：

```text
provider_calls = [[]]
```

现有证据指向夹具构造异常后的次生 provider 兜底。不得仅凭这一点修改生产数据层，也不得删除该检查。

### 4.2 夹具修复要求

1. 日期轴必须确定性生成，且与 `px` 等长；不得依赖运行日、周末、节假日或 `Timestamp.today()` 的隐式行为；
2. 推荐从固定起点生成明确的 n 个工作日日期，或显式构造 n 个固定日期；保持既有价格随机种子 `default_rng(7)` 和测试语义；
3. 在 DataFrame 构造前加入硬断言：

```python
assert len(dates) == len(px) == n
```

该断言是夹具自校验，不得用 `zip`、`truncate` 或静默截断来隐藏不等长；

4. 保留以下 FIX1 新增隔离措施：
   - `core.market_data.get_provider` 抛错桩；
   - `write_daily_history`／`save_minute_history` 抛错桩；
   - `tearDown` 对 provider 和真实缓存写入均为 0 的断言；
   - 测试前后生产缓存、弱强账本和 `trade_history_ledger.json` 元数据不变检查；
   - `external_concurrent` 与测试自身写入分开报告。
5. 不修改 `_cmp()` 的逐元素等价语义，不降低新旧路径比较精度；
6. 修复后单独运行 5 项必须全部通过，且不得写生产树。

### 4.3 当前全量回归阻断

Kimi 本轮全量实测：

| 项目 | 实测结果 |
|---|---:|
| 总条数 | 3385 |
| 唯一失败／错误 | 27 |
| 失败事件 | 32 |
| 基线内唯一失败 | 24 |
| 基线外新增唯一失败 | 3 |
| 耗时 | 429.9 秒 |
| 退出码 | 1 |

三个基线外新增唯一 ID 均来自：

```text
phase3.test_struct_prefetch_equivalence.TestPrefetchEquivalence.test_不写生产缓存与账本
phase3.test_struct_prefetch_equivalence.TestPrefetchEquivalence.test_逐元素等价
phase3.test_struct_prefetch_equivalence.TestPrefetchEquivalence.test_预取后不再出网
```

FIX1 报告所称“3365 项、只有 3 个基线内失败、基线外 0、退出码 0”在本轮默认 `python` 环境下不能复现。FIX2 报告必须记录**实际解释器、实际依赖版本和实际命令输出**，不得沿用历史通过日志。

### 4.4 回归环境纪律

1. 快速／全量回归只能在工作区静止、无 GUI／生产 Python 主循环、无并行写入时运行；
2. 回归运行期间不得编辑工作区，不得并行启动另一份回归；
3. 环境不满足时记录 `BLOCKED_ENVIRONMENT`，不得伪造通过；
4. 修复后首先在当前默认 `python`（本轮为 Python 3.12.16／pandas 3.0.2）下通过；
5. 如另行声明 Python 3.11.9 兼容性，应给出该解释器的绝对路径和独立实测结果，不能用另一解释器的成功替代默认环境失败；
6. 不安装、升级或降级依赖来绕过夹具问题；如确需环境变更，必须另报 owner，不属于本任务授权范围。

---

## 五、DOC-1／DOC-2：修正文档表述

### 5.1 DOC-1：B1-only 示例代码

FIX1 裁决文档第 74 行“600003 等 3 笔”与实际产物不符。实际三笔 B1-only 为：

| date | code |
|---|---|
| 2026-12-09 | 605299 |
| 2026-12-22 | 600518 |
| 2026-12-23 | 600328 |

FIX2 新文档必须更正，并保留完整 `non_common_list` 的产物链接／路径。不得修改原始 CSV 或把三笔并入共同样本。

### 5.2 DOC-2：block_3 CI 措辞

FIX1 裁决文档第 144 行将“重建池在后两块”统一描述为“CI 极宽”，但 block_3 重建池实际为：

```text
n=6
mean=+2.878181%
95% CI=[+1.922256%, +4.424525%]
```

该区间并未跨 0。应改为：

> block_3 重建池仅 6 笔，样本极小、估计脆弱，不能外推；其 CI 未跨 0。block_4 重建池 CI 跨 0。快照池及整体恢复结论不因该措辞修正而改变。

不得把 block_3 的小样本正向区间改写为确定盈利证据，也不得借此重选时间块或调参。

---

## 六、必须交付的新 revision 与文档

### 6.1 新 run 目录

建议：

```text
t_io/validation/osc_pit_rebuild1/run_20261226_fix02_a/
t_io/validation/osc_pit_rebuild1/run_20261226_fix02_b/
```

若目录已存在，不得覆盖，应使用新的、带明确序号的 revision 并记录父 revision。

A/B 必须继续使用同一冻结目录：

```text
t_io/validation/osc_pit_rebuild1/frozen_inputs/fi-fb6651a54e306a3c/
```

至少交付：

1. FIX1 已有的全部核心研究产物和组合／机制原始明细；
2. `portfolio_summary.json`，其中输入 Manifest 哈希非空且真实匹配；
3. 新 `run_manifest.json`，记录修改后代码哈希、Git 身份、输入血缘和父 revision；
4. `regression_results.txt`，包含本轮真实命令、环境、数量、基线内外失败和退出码；
5. `fix2_acceptance_matrix.md`，逐项列 F5.1、F7.1、DOC-1、DOC-2 的代码位置、测试、产物和剩余限制；
6. A/B 一致性结果：核心统计产物和 core digest 一致；仅允许运行身份、时间戳等已声明字段不同。

### 6.2 新整改报告

新增：

```text
doc/research/2026-12-26_OSC-PIT-REBUILD-1-FIX2_整改结果与增量裁决.md
```

不得覆盖 FIX1 裁决文档。新报告必须明确：

- F5.1 和 F7.1 的根因、最小修复和真实测试证据；
- F1～F4、F6 未被重做，仍沿用已验收结论；
- 两处文档错误已经修正；
- 数值零漂移对照；
- 全部 380 笔仍为 proxy；
- `production_change_authorized=false`，生产及 canary 均未授权。

---

## 七、必须执行的测试与回归

### 7.1 F5.1／OSC 目标测试

```bash
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1 -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1_mechanism -v
python -W error::ResourceWarning -m unittest tests.phase3.test_osc_pit_rebuild1_portfolio -v
python -W error::ResourceWarning -m unittest tests.phase3.test_cost_model tests.phase3.test_osc_decision_record tests.phase3.test_osc_days_held_calendar tests.phase3.test_osc_pack_v2 tests.phase3.test_osc_prescreen_tiebreak -v
```

既有 109 项必须继续通过，新加测试另计；不得删除旧测试维持数量。

### 7.2 F7.1 专项测试

```bash
python -m unittest tests.phase3.test_struct_prefetch_equivalence -v
```

要求：5 项全部通过，provider 调用 0，真实缓存写入 0，生产账本变化 0。

### 7.3 快速与全量回归

```bash
python scripts/run_regression.py --fast
python scripts/run_regression.py
```

验收要求：

- fast 退出码 0；
- full 退出码 0；
- 基线外新增 0；
- `test_struct_prefetch_equivalence` 通过；
- `production_tree_write_isolation` 通过；
- 守卫层基线外失败 0；
- 实际总条数、唯一失败数、失败事件数、基线内外数量、耗时、解释器和依赖版本全部记录；
- 基线内既存失败仍需逐项列出，不得笼统称“全量全绿”。

### 7.4 产物级独立核验

整改报告中必须给出可由 Kimi 重跑的核验方法，至少证明：

1. 新 A/B `portfolio_summary.json.input_manifest_sha256` 等于实际 `frozen_input_manifest.json` 的 SHA256；
2. 组合明细可重算最终现金、权益、收益、回撤、费用和成交／持仓计数；
3. B0/B1/B4、S0/S1 和 pool_source 汇总与 FIX1 参考一致；
4. `recovery_eligible=false`、`production_ready=false`、`production_change_authorized=false`；
5. 账户累计差额仍为 `UNRECONCILED`，`osc_exact_return_reported=false`。

---

## 八、最终验收清单

### 8.1 F5.1 审计血缘

- [ ] 组合 summary 的输入 Manifest 哈希非空、格式合法并与真实文件一致；
- [ ] 清单缺失／不可读时不会静默产出 READY；
- [ ] 新增测试覆盖正确、空值、错值和缺失清单分支；
- [ ] 新 A/B 使用同一冻结输入，核心统计及组合数值零漂移；
- [ ] 账户累计差额和 OSC 精确收益禁报门未改变。

### 8.2 F7.1 测试与回归

- [ ] `_daily()` 日期轴与价格轴确定等长，且有构造前硬断言；
- [ ] 结构预取专项 5／5 通过；
- [ ] provider／生产缓存／生产账本隔离断言全部保留并通过；
- [ ] fast／full 退出码均为 0，基线外新增 0；
- [ ] 未修改回归基线、未新增豁免、未删改失败断言；
- [ ] 未通过修改生产数据层或依赖版本制造通过。

### 8.3 文档、现场与生产边界

- [ ] B1-only 三笔代码和 block_3 CI 措辞已修正；
- [ ] 旧 run、旧文档、冻结输入和复核证据均未覆盖；
- [ ] OSC 生产代码、配置、账本和运行状态零变更；
- [ ] 未扫参、未恢复生产、未执行委托、未提交 Git；
- [ ] 报告未把审计闭环写成策略正期望或生产许可。

任一项不满足，最终状态只能是 `FAIL_IMPLEMENTATION`、`BLOCKED_IMPLEMENTATION`、`BLOCKED_ENVIRONMENT` 或 `BLOCKED_DATA`，不得交付为验收完成。

---

## 九、最终回报格式

DeepSeek 最终报告必须依次给出：

1. 最终状态及 `production_change_authorized=false`；
2. 修改文件清单、每处 diff 摘要和生产零变更证明；
3. F5.1 哈希传递修复位置、预期哈希、实际哈希和异常分支测试；
4. F7.1 夹具根因、等长构造修复、5 项专项实测和隔离检查；
5. fast／full 的真实环境、总条数、基线内外失败、退出码和日志路径；
6. 新 A/B revision、父 revision、代码哈希、core digest 和数值零漂移对照；
7. DOC-1／DOC-2 修正位置；
8. 仍需 owner 决定的事项只能作为后续审核建议，不得替 owner 做决定；
9. 明确声明未扫参、未恢复生产、未修改账本、未执行委托、未提交 Git。

**本任务完成标志是“审计字段真实可追溯，默认环境专项及全量回归通过，且既有统计与生产边界零漂移”；不是收益转正，也不是恢复交易。**
