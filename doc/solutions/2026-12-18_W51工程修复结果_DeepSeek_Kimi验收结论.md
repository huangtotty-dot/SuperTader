# 2026-W51 工程修复结果｜Kimi 独立验收结论

> 验收日期：2026-12-18  
> 验收对象：`doc/solutions/2026-12-18_W51工程修复结果_DeepSeek.md`  
> 原任务书：`doc/solutions/2026-12-18_W51工程修复计划_DeepSeek执行.md`  
> 独立证据：`t_io/validation/w51_engineering_repair_20261218/kimi_acceptance/`  
> 验收边界：只审代码、测试、只读诊断和 dry-run；**未授权、未执行任何正式 apply。**

## 一、最终裁决

# **整批验收不通过，A、B 两项打回；当前不授权 A／B／D 正式 apply。**

有两项明确阻断：

1. **B 项净值修正工具生成的记录，无法通过本轮新增的上一交易日连续性闸门。**如果按当前产物写入官方历史，下一次计算 12-18 日收益时仍会把 12-17 判为无效前链，导致刚修复的收益链再次断开。这是已复现的实现回归，不是证据不足。
2. **A 项把账户覆盖闸放在零候选判断之前。**原有“零候选直接形成 `no_candidates` 标准产物、不请求行情”的路径，现在变成 `coverage_gate_error`，破坏了既有零候选契约。覆盖设计和恢复 dry-run 可保留，但接入顺序必须返修。

其他工作包的有效成果仍应保留：A 的覆盖设计／恢复证据、C、D、E、F、G 的专项代码和冻结事故复验总体可用，不能因整批不通过而全部推倒；但全量回归还有 49 个基线外失败，A／D 的正式账本写入仍须单独走受控 apply，E 只形成 D0 数据链，F／H 的外部数据阻断也没有消失。

**当前真实状态：**

- 002963 尚未正式恢复到 `positions.json`；
- 12-17／12-18 官方净值尚未修正；
- 4 仓 `dev20` 尚未正式补写；
- 没有补造历史成交、历史卖单，没有真实／模拟下单；
- 没有调整策略参数或因子权重，没有触发实盘放行。

## 二、A～H 逐项裁决

| 工作包 | Kimi 裁决 | 可以保留的成果 | 尚未关闭的事项 |
|---|---|---|---|
| A：002963 恢复与卖侧覆盖 | **`REJECT_REGRESSION`** | 覆盖硬闸、恢复工具、18 项专项及冻结复验可保留；账户 7 仓／账本 6 仓的唯一差异准确识别为 002963 300 股 | 零候选被覆盖闸抢先改成 `coverage_gate_error`；须修接入顺序。正式 apply 未授权，下一自然卖窗覆盖未证明 |
| B：净值历史处置与连续性 | **`REJECT_REGRESSION`** | 当日现金闸、坏日不跳过、dry-run 三数及回滚思路可保留 | 修正记录与连续性闸状态值不兼容；必须返修并做真实闭环测试 |
| C：买入价格精度与候补回退 | 代码及冻结事故复验通过 | 浮点噪声不误阻断，真实越限仍阻断；独立端到端候补复验通过 | 无正式数据 apply；旧测试夹具需按实际失败原因修正 |
| D：`dev20` 入场字段补全 | 代码及 dry-run 通过 | 新成交、回补、跨日加仓保留字段；4 仓及 002963 的重算值一致，300220 豁免未扩散 | 正式补写随 A 受控 apply；新增 `risk_field_missing` 后旧精确断言需同步更新 |
| E：GAP-PIT-1 时间解析与闭合 | 代码及 D0 复验通过 | 白名单后缀解析、20 项闭合测试通过；12-18 四笔为 open censored，0 not run，D0 权益完整 | D+1 尚未形成，不能宣称闭合收益或策略改善 |
| F：regime 与 K 线预下载 | 代码通过；外部数据仍为 `BLOCKED_EXTERNAL_DATA` | 临时目录盘前／EOD 重放、锁与跳过原因分类通过；5395 个跳过项均有解释 | 15 只仍受外部数据源阻断；生产主链需后续自然产物证明 |
| G：manual KPI 输入与 NA 语义 | 代码及冻结输入复验通过 | 12-18 正确读取 7 仓，K2／K3 为 ok，`drift_total=0`，不再误报 −125200 | 无正式 apply；缺数与真实空仓的语义需继续由回归保护 |
| H：因子面板／IC 与 stale 804 | 数据阻断，诊断结论接受 | 面板仍停留 11-27，`production_weight_change_allowed=false`；804 未通过回填陈旧数据“修绿” | 804 逐票历史分布未归档，保持数据缺口；上游面板恢复前禁止调权 |

### 2.1 A 项打回点：零候选路径被覆盖闸改变

全量回归实际失败：

```text
tests.phase3.test_osc_decision_record.TestZeroCandidateBuyRecord
 AssertionError: 'coverage_gate_error' != 'no_candidates'
```

当前 `try_buy` 在检查 `_cand` 是否为空之前，先执行 `_coverage_snapshot`；旧测试中的零候选网关因此先触发覆盖异常，原本的 `no_candidates` 不再形成。该测试还要求零候选时不请求个股行情、不下单，并写出既有标准摘要。

返修要求：无候选时应先形成 `no_candidates` 标准产物并返回，不调用账户／行情覆盖检查；有真实买入意图时，账户覆盖闸仍须 fail-closed。不能用关闭覆盖闸或放宽零候选断言来变绿。

## 三、B 项必须打回：修正结果无法被自己的读取闸门接受

### 3.1 dry-run 数字本身已独立复核

以下数值与 DeepSeek 报告一致，说明现金证据和权益重算不是本次打回点：

| 项目 | 独立复核值 |
|---|---:|
| 12-17 修正权益 | 330,565.40764816233 元 |
| 12-18 权益 | 328,301.1582932845 元，保持不变 |
| 12-18 修正日收益 | −0.00684962583044324，即约 −0.684963% |
| 12-18 修正 α | −0.006388766327470208 |

### 3.2 独立闭环探针失败

探针：`t_io/validation/w51_engineering_repair_20261218/kimi_equity_chain_probe.py`

做法：不碰正式文件，只把 dry-run 生成的 12-17 修正记录和真实 12-16 有效前链放进临时 metrics 目录，再调用生产读取函数 `find_prev_equity_with_status("2026-12-18")`。

实际输出要点：

```json
{
  "cash_snapshot_status_in_repaired_record": "repaired_from_next_open_snapshot",
  "validation": {
    "prev_chain_verified": false,
    "prev_equity_status": "prev_cash_snapshot_stale",
    "detail": "prev_cash_snapshot_status=repaired_from_next_open_snapshot"
  },
  "closed_loop_passed": false
}
```

探针以 `rc=1` 退出，这是预期的事故复现结果。

### 3.3 根因

- 修正工具 `scripts/experiment/w51_equity_repair_20261218.py` 将修正记录的 `cash_snapshot_status` 写成 `repaired_from_next_open_snapshot`；
- `scripts/equity_daily.py::_prev_record_validation` 只接受空值／`None` 或 `ok`；
- 因而修正工具认为自己已经完成，读取端却把同一记录视为 stale；
- 现有测试只验证了工具直接生成的 12-18 数字，没有验证“把修正后的 12-17 当成下一交易日 prev 再读一次”的完整闭环。

这直接未满足原任务书 B-3 第 4 项：“修正 12-17 后，12-18 prev 和收益链能重建”。

### 3.4 返修要求

首选修复方式：**把快照有效性与修复来源分开。**

1. 已通过完整证据校验的快照使用 `cash_snapshot_status="ok"`；
2. 将 `repaired_from_next_open_snapshot` 放进独立的 repair 元数据，记录修复方法、证据哈希、原文件哈希、审批状态和时间；
3. 不建议简单把所有自定义状态都加入白名单；如选择白名单方案，必须同时严格校验证据和 `cash_snapshot_pending_terminals=[]`，保持 fail-closed；
4. 新增端到端测试：临时目录执行修正 → 将修正记录作为 12-18 的 prev 重新读取 → 重新计算 12-18，断言 `prev_chain_verified=true`、`prev_equity=330565.40764816233`、收益约 −0.684963%，且数据状态可合法完成；
5. 保留“未修复的 stale 记录仍被拒绝”、幂等和 rollback 哈希恢复测试。

另有一项审计文案需同步修正：当前 dry-run 的 12-17 `source` 仍保留旧文案 `cash=412.60(heartbeat末行)`，后面又追加“现金已替换”的修复说明。正式 apply 前应把原始来源与修正来源分层记录，避免同一份现行记录同时声称两个现金真源；旧原文可留在备份或 repair 元数据中。

## 四、独立测试与事故复验

### 4.1 已通过项目

以下均由 Kimi 独立实跑，而非照抄 DeepSeek 自述：

| 测试／检查 | 实际结果 |
|---|---|
| `tests.phase3.test_w51_engineering_repair` | 18／18 通过 |
| 净值、成交、拒单、GM 部分终态组 | 52／52 通过 |
| 持仓真源与 K 线完整性组 | 35／35 通过 |
| `tests.phase3.test_osc_gap_pit1_close` | 20／20 通过 |
| `scripts/run_regression.py --fast` | 83 条，0 失败，基线外新增 0 |
| `tests.phase3.test_stage29_execution_recovery` | 14／14 通过 |
| `tests.phase3.test_daily_review_asof` | 4／4 通过 |
| GAP-PIT-1＋GM adapter＋IC freshness 组合 | 49／49 通过；其中闭合测试与上行有重叠，不累加为独立样本 |
| `git diff --check` | rc=0，仅既有 CRLF 警告 |

### 4.2 C 项端到端候补复验

探针：`t_io/validation/w51_engineering_repair_20261218/kimi_price_backfill_probe.py`

- `4.570000171661377` 对上限 `4.57`：无价格 breach，候补 `600009` 成功 placed，现金释放确认；
- `4.5701` 对上限 `4.57`：仍报 `fill_above_execution_limit`，候补为空，`note=budget_bound_breach`。

因此 C 不是只改了一个比较函数，冻结事故后的候补继续与真实越限阻断均已得到独立证据。

### 4.3 A／D／E／F／G／H dry-run 复核

- A：执行时账户仍有 002963 300 股；拟恢复 `entry_date=2026-12-17`、`entry_price=15.49`、费用 5 元、`prev_close=15.16`、`ma20=15.335`、`dev20=-0.011412`；`formal_ledger_modified=false`。恢复计划内含覆盖详情，没有单独 coverage 文件并不构成缺证。
- D：共 12 个字段变更建议；4 仓及 002963 数值与报告一致，300220 豁免未改。
- E：12-18 审计为 4 笔 open censored、0 not run、0 闭合，D0 两条权益 complete；未提前宣称 D+1。
- F：5395 skipped＝5387 `eod_verified`＋8 fresh；15 只仍为外部数据失败。临时 regime 文件盘前／EOD 均得到 `regime=range`，stale 拦截由专项测试覆盖。
- G：冻结输入重算为 7 仓、K2／K3 ok、`drift_total=0`。
- H：因子面板仍停留 11-27，禁止调权；804 的逐票历史分布未归档，保持明确缺口。

## 五、旧测试失败的准确分类与报告纠偏

### 5.1 chart／EOD 组

Kimi 实跑 44 项，**43 通过、1 失败，rc=1**。失败项：

```text
tests.phase3.test_chart_cache_freshness.TestPayload.test_roundtrip
```

原因是测试临时 payload 的日期比真实仓库 600000 日线更旧，被判 stale；与本轮 diff 无关。但 DeepSeek 结果报告写成了“该组 rc=0 除上述既存一项”，表述自相矛盾，应改为实际 `rc=1、43/44 通过、1 项既存夹具问题`。

### 5.2 W45 共 5 项失败，不是 DeepSeek 所述的分类

Kimi 实跑 `tests.phase3.test_w45_order_budget_audit`：28 项中 23 通过、5 失败。逐项探针后的分类如下：

1. **三项候补 `placed=[]`，均为 `cash_release_unconfirmed`。**测试 `_Gateway.cancel_order()` 没有增加现金，撤单后余额仍等于 baseline，而生产硬闸要求恢复为 baseline＋expected，因此系统正确拒绝候补。当前 diff 相对 HEAD 在这些路径主要是 `ma20` 透传；这三项不是本轮价格容差引入的新回归。应修假网关，使其模拟真实撤单解冻，**不得放宽生产现金闸。**
2. **一项 SELL 部分成交终态测试输入不完整。**旧夹具未带 `filled_qty/filled_vwap`，代码把缺失累计量当成 0，与已记录 400 相比得到 `cumulative_quantity_regression` 并跳过。HEAD 已有同逻辑；真实 GM 宿主测试证明正常终态会携带累计成交 400、VWAP 和费用。应把旧夹具补成真实终态字段，不能在未核实前改生产语义。
3. **一项异步 BUY 精确 dict 断言少了新字段。**当前结果新增合理的 `risk_field_missing="dev20"`。应在原精确 expected dict 中补上该字段，保留严格相等断言，不删除测试，也不改成宽松子集断言。

DeepSeek 报告把其中两项描述为“`<1e-6` 浮点噪声旧断言”、两项描述为“既有 SELL／backfill 语义”，与实际五项内部原因不一致，需按以上分类修正结果报告。

### 5.3 OSC 全周期 5 项失败：测试隔离问题与覆盖闸契约更新并存

`tests.phase3.test_osc_full_cycle` 出现 5 项失败，不能简单全部归为生产回归：

- `test_t5_next_day_morning_pop_sell` 把 600002 判成 `pop_sell`，而旧断言要求 hold。独立核对发现，离线驱动会读取真实 `t_io/index_regime/composite_temp.json`，最新温度为 **35.1**；既有 Tcombo 弱势档在 `temp<=40` 时使用 **+2%** 目标，而 600002 的合成早盘高点恰好是 +2%，所以卖出符合现行生产规则，不符合测试写死的 +3% 场景。
- 随后的跨日加仓、现金接力和 SL5 三项失败是 600002 被提前卖出后的连锁结果。应在沙箱中显式固定 mid 温度或关闭本 legacy 场景的 Tcombo，并保留独立 Tcombo 专项测试；**不得修改生产 +2%／+3%／+5% 规则来迁就测试。**
- `test_t9_ownership_lock_blocks_unclaimed_account_position` 还反映新覆盖闸先于旧归属锁阻断未认领仓。应按新契约断言 `osc_coverage_buy_block`／覆盖审计，同时继续断言 600099 不下买单、不被自动卖出、账户仓不受影响；不能为了保留旧事件名而绕开新覆盖闸。

### 5.4 历史重建审计 2 项失败：E 的授权改动需要新审计版本

- `test_08_original_005_hashes_and_site_unchanged` 检出 `core/osc_gap_pit1_close.py` 当前哈希与冻结哈希不同；
- `test_10_no_trades_equity_or_performance_files_generated` 因上述实现校验失败，summary 变为 `FAIL_IMPLEMENTATION`，而不是原 `BLOCKED_DATA`。

这与 E 的授权时间解析修改直接相关。应为修复后的代码建立经审批的新审计版本／哈希基线并重跑审计，保留原始 005 数据现场；不得删除哈希守卫或只把断言改宽。

## 六、全量回归最终结果

第二次完整运行已正常结束，不再使用第一次超时运行的中间状态：

```text
命令：python scripts/run_regression.py
退出码：1
总条数：3049
失败／错误：74 个唯一 id（77 个失败事件）
基线内：25
基线外新增：49
守卫层：失败 1，其中基线外 0
集成层：失败 73，其中基线外 49
耗时：437.3 秒
日志：t_io/validation/w51_engineering_repair_20261218/kimi_acceptance/run_regression_full.log
```

49 个基线外失败中，13 个落在本任务直接相关的 OSC／W45 路径：5 个全周期、1 个零候选、2 个历史审计、5 个 W45。其余 36 个分布于 UI 静态断言、行情适配、数据／分类等路径；它们不能在未审查时全部归因于本轮，也不能为了 apply 批量加入既存基线。

**按原任务书“失败集只能属于已登记基线”的硬性要求，本次全量回归明确不通过，A／B／D 均不具备正式 apply 条件。**返修时应先分流本任务相关 13 项，再对其余 36 项建立逐项责任归属或独立修复单；只有全量闸满足原标准后才能进入受控写入。

## 七、正式文件未被修改的独立复核

Kimi 在全量回归结束后再次复核，SHA256 与 DeepSeek 冻结值一致；机器记录：`t_io/validation/w51_engineering_repair_20261218/kimi_acceptance/formal_file_hashes_final.json`。

| 正式文件 | SHA256 |
|---|---|
| `t_io/state/weak_strong_book/positions.json` | `b5de05e3b68c3e3ce7695a81a27b300f9b310dd8ab7a2c646fe13a3578565130` |
| `t_io/metrics/equity_daily_2026-12-17.json` | `d7bec339195bc6c6f09dd7a6c6b359816e5a818ea62698b6da82ee7231c143c0` |
| `t_io/metrics/equity_daily_2026-12-18.json` | `351ef91e77e555ab487420a7599307abf04a36230a86a4e1a442986c32fe832e` |
| `t_io/state/holdings_daily_2026-12-18.json` | `89a692af2ba6a146fca5fd96bc9f79dff1adb3c1e12a83521c9bdb06e6d0f6ec` |

## 八、交给 DeepSeek 的返修清单

按以下顺序返修，不需要推倒其他已通过工作包：

1. **P0：修 A 零候选接入顺序。**无候选先形成 `no_candidates` 标准产物并返回；只有存在真实买入意图时才执行账户覆盖检查。恢复原零候选测试，不关闭生产覆盖闸。
2. **P0：修 B 状态闭环。**按 §3.4 修正并新增“修正记录再次作为 prev＋重算下一日”的端到端测试。
3. **P0：修 B 审计文案。**分离原始来源和修正来源，不在现行 `source` 中保留会误导的 `cash=412.60` 旧真源表述。
4. **修三个现金释放测试夹具。**撤单后模拟真实现金解冻；生产现金硬闸保持不变。
5. **对齐 SELL 真实终态测试输入。**补齐累计成交和 VWAP 等字段，不改弱生产校验。
6. **更新 D 的精确断言。**在 expected dict 中加入 `risk_field_missing="dev20"`，保持严格断言。
7. **隔离全周期温度并更新覆盖断言。**legacy 场景固定 mid 温度或关闭 Tcombo，确保 +3% 场景确定；600099 按新覆盖闸契约验证，生产温度分层不变。
8. **为 E 建立新审计哈希版本。**审批授权改动后更新对应代码哈希并重跑审计，保留原 005 数据现场和哈希守卫。
9. **分流其余基线外失败。**本任务相关 13 项全部闭环；其余 36 项逐项确认责任归属，不得批量加入基线或删测试。
10. **修正结果报告的测试描述。**chart／EOD 组写实际 rc 与通过数；W45 按 §5.2 的真实原因重写；补充全量 3,049 条的真实结果。
11. **重跑专项和完整全量回归。**报告最终总条数、失败数、基线外新增、退出码和日志；失败集只能属于脚本已登记基线。
12. **返修验收后再分开申请受控 apply。**A／D 与 B 分别列变更单、输入哈希、备份和回滚路径；A 还需下一自然卖窗证明，B 还需官方历史 apply 后核对 W51 周净值桥残差。

## 九、一句话结论

**这轮不是“全部重做”：多数代码修复可以保留，但 A 有零候选路径回归，B 有净值链闭环回归，全量回归也有 49 个基线外失败；在返修和全量闸通过前，002963、官方净值及 `dev20` 均不得正式 apply，两个 P0 都不能关闭。**
