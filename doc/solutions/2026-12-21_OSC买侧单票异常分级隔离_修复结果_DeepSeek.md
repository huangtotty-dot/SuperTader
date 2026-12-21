# OSC 买侧单票异常分级隔离修复结果（DeepSeek）

> 日期：2026-12-21  
> 任务书：`doc/solutions/2026-12-21_OSC买侧单票异常分级隔离_修复任务书_DeepSeek.md`  
> Kimi 验收结论：`doc/solutions/2026-12-21_OSC买侧单票异常分级隔离_修复结果_DeepSeek_Kimi验收结论.md`  
> 状态：**DONE_CODE（已按 Kimi 打回项 1/2/3 返工，待复验）**（未部署、未补单、未放开实盘）

## 一、状态与边界声明

- 交付状态：**DONE_CODE**（提交 Kimi 验收；不代表生产已上线）。
- **未修改**任何正式账本（`positions.json` 等）、历史 gate sample、成交/持仓/净值数据。
- **未修改**任何策略参数：`gap`、top N、价格容差、预算、板块闸、regime、pop、SL5、持有期均未动。
- **未下单**（真实或模拟）、未运行 `MODE_LIVE`、未补发 12-21/12-16 委托、未推送真实飞书、未访问生产柜台。
- 未改动 `t_io/validation/gate_samples/2026-12-21.json` 原冻结样本；离线重放全部写在
  `t_io/validation/osc_buy_data_isolation_20261221/` 新目录。
- 施工前基线 `git status --short`：工作区已有无关改动（`core/scanners.py`、`gui.py`、
  `t_io/rotation/industry_map.csv`、`t_io/state/weak_strong_book/positions.json` 与任务书文件）。
  本任务未清理、未覆盖这些改动；OSC 任务实际修改文件见下节。
- 未执行 git commit / push / reset / rebase / clean。

## 二、Kimi 验收打回项返工修复（2026-12-21）

验收原判 `REJECT_REGRESSION`，三处边界缺陷已全部修复，改动集中在
`hooks.classify_buy_data_disposition()` 与对应测试，未改解析留证、watcher、gate coverage、
执行器主流程或策略参数：

1. **唯一目标行证明缺失/非法不得放行（P0）**
   - `invalid_row_counts` 必须是字典，且 `code in counts`；缺字段/缺代码/`None`/非数值
     （字符串、`bool`）→ `blocking_invalid[code] += ["unique_target_row_unproven"]`。
   - 数值必须有限且严格等于 `1.0`；`0`/`2`/`1.5`/`NaN` → `["target_row_not_unique"]`。
   - 只有合法值 `1` 才进入 `isolatable`；所有白名单隔离测试夹具已显式补齐计数证明。
2. **预算耗尽/最终阻断项不得被忽略（P0）**
   - 当 `blocking_global` 非空（`stop_reason:time_budget`、`request_errors`、缺棒、
     malformed 等）时不再进入 `continue_with_isolation`。
   - 有部分有效棒 → `block` / `data_incomplete`；无有效棒 → 按 `data_invalid`／既有
     `fetch_failed`／`no_bars` 闭锁，不伪装 `no_picks`。
   - 历史请求异常若最终全部恢复，`incomplete_set` 为空，不写入 `blocking_global`，仍走恢复语义。
   - 新增真实 `fetch_10am_bars()` 可控单调时钟探针 + `try_buy()` 零委托集成测试。
3. **无法解释的 `incomplete`/集合冲突默认闭锁（P1）**
   - 新增 `malformed` 检测：请求集外 `incomplete`、`incomplete` 同时为 valid、
     `missing` 为 valid/invalid/duplicate、请求集外 `missing`、请求集外 valid 等均阻断，
     记入 `blocking_global` 并以 `data_invalid` 零委托。
   - 新增畸形状态参数化测试；`continue_*` 结果均断言 `blocking_global == []`。

复验机器探针结果：`t_io/validation/osc_buy_data_isolation_20261221/rework_boundary_probe_result.json`
（缺失唯一证明 → `block/data_invalid/unique_target_row_unproven`；预算耗尽 → `block/data_incomplete`；
未知 incomplete → `block/data_invalid/unexpected_incomplete:600002`）。

## 三、实际 diff 文件清单与改动理由

| 文件 | 改动 | 理由 |
|---|---|---|
| `execution/auto/oversold_gap_confirm/hooks.py` | 新增白名单常量、`classify_buy_data_disposition()` 纯函数、`_apply_buy_data_disposition()`；新增 `_parse_10am_response_detailed()` 原始留证与 `_parse_10am_response()` 四元组兼容包装；`fetch_10am_bars()` 累积逐轮证据/唯一目标行计数/最终行级异常标记，并在返回前写入处置字段；`try_buy()` 统一按纯函数处置，过滤执行器/现金接力输入，隔离继续时发 `osc_buy_data_isolated`、fills/exec_report 和审计带隔离摘要；gate sample 新增隔离/处置字段；保留原有严格校验与策略参数。**返工：**唯一目标行证明硬校验、`blocking_global` 纳入阻断判定、malformed incomplete/集合冲突闭锁。 | 满足任务书第三至六节及 Kimi 验收打回项 1/2/3：白名单隔离、集中判定、原始留证、研究覆盖完整性、独立告警、执行器/接力不泄漏隔离代码。 |
| `execution/auto/oversold_gap_confirm/executor.py` | `run_buy_exec()` 新增可选 `data_status: dict \| None = None`，透传到三处 `_write_fills()`。默认 `None` 保持原行为。 | 让隔离继续日的 fills / exec_report 与审计可反查隔离摘要与原始证据；不改任何策略或排序逻辑。 |
| `execution/auto/_gm/gm_bridge/watcher.py` | `_push_osc_buy_data()` 支持 `osc_buy_data_isolated`：橙色卡、标题“OSC买侧单票异常隔离”、含候选/有效/隔离数/代码及原因/请求次数/最终处置与指定文案；`handle_event()` 路由新 kind；去重键仍含 `kind + incident`，失败可重试。既有故障/恢复卡文案与红/绿级别不变。 | 满足任务书第六节：隔离不得误报为恢复或零委托，不同 kind 不互相去重。 |
| `core/osc_gap_pit1.py` | `build_gate_coverage()` 输出增加 `isolated`、`isolated_count`、`disposition`；`complete` 判定逻辑不变。 | 让 gate sample 的覆盖完整性与风控隔离分开表达；不降低 GAP-PIT 研究门槛。 |
| `tests/phase3/test_osc_buy_data_chain.py` | 从 15 个用例扩到 48 个（新增 33 个），覆盖 A 解析留证、B 处置纯函数、C `try_buy()` 集成、D watcher 卡；返工新增唯一目标行缺失/非法 6 组、预算耗尽纯函数/真实 fetch/try_buy 3 项、畸形状态参数化 1 项，并补齐既有白名单夹具的唯一行证明。 | 任务书第七节与 Kimi 复验要求，离线、发送层 mock、不访问真实飞书/网络/柜台。 |

## 四、最终白名单与完整处置矩阵

### 4.1 白名单（仅以下最终原因允许逐票隔离）

```text
ohlc_not_positive
volume_not_positive
amount_not_positive
high_low_invalid
vwap_not_finite
vwap_out_of_range
non_numeric:<数值字段>     # <数值字段> 仅限 open/high/low/close/volume/amount
non_finite:<数值字段>      # 同上
```

不纳入白名单：`missing_field:*`、`stale_date`、`eob_invalid`、`eob_not_1000`、`duplicate_rows`、
任何未登记的新原因、无法归属的行级异常（`row_not_mapping` / `symbol_not_requested` /
`invalid_dataframe` 等）。

隔离还必须同时满足：代码属于原请求集、最近一次成功响应中目标行唯一
（`invalid_row_counts` 必须是字典、包含该 code、值为有限数值且严格等于 `1.0`；缺字段/缺 code/
`None`/字符串/`bool` → `unique_target_row_unproven`，数值不为 1 → `target_row_not_unique`）、
最终 `invalid[code]` 原因全部在白名单内、且该代码不在有效棒/重复行集合中。

### 4.2 处置矩阵（`classify_buy_data_disposition()` 唯一判定）

| 输入状态 | `decision` | `reason` | 行为 |
|---|---|---|---|
| 全部候选均有合法棒、最终无行级异常 | `continue_complete` | `none` | 原流程；若曾有异常后恢复，仍发绿色 `osc_buy_data_recovered` |
| 有效棒 ≥1；其余全部仅为白名单异常且唯一目标行；无缺棒/重复/行级错误/其他阻断 | `continue_with_isolation` | `none` | 隔离这些代码；其余合法代码过滤后进入执行器 |
| 多只代码均为白名单异常 | `continue_with_isolation` | `none` | 逐票全部隔离，不只处理第一只 |
| 白名单异常 + 任一缺棒 | `block` | `data_incomplete`（有有效棒时；无有效棒混合缺棒亦按闭锁） | 整日零委托，不因可隔离异常忽略缺棒 |
| 白名单异常 + 时间异常（`stale_date`/`eob_invalid`/`eob_not_1000`） | `block` | `data_invalid` | 整日零委托 |
| 白名单异常 + `duplicate_rows` | `block` | `data_invalid` | 整日零委托（同内容重复也拒绝） |
| 白名单异常 + `missing_field:*` | `block` | `data_invalid` | 整日零委托 |
| 白名单异常 + 无法归属行级异常 | `block` | `data_invalid` | 整日零委托（最终/未恢复行级异常） |
| 未登记新原因 / 唯一目标行未证明或不唯一 / 非法代码不在请求集 / 有效与非法冲突 | `block` | `data_invalid` | 默认阻断 |
| 请求集外 `incomplete`、`incomplete` 同时为 valid、`missing` 为 valid/invalid/duplicate 等畸形状态 | `block` | `data_invalid` | malformed 记入 `blocking_global`，默认闭锁 |
| 所有候选均为白名单异常且有效棒为 0 | `block` | `data_invalid` | 零委托；写标准 fills/report，不伪装 `no_picks`；不调执行器 |
| 请求异常/预算耗尽（`stop_reason`）导致仍有未解决代码 | `block` | 有部分有效棒时为 `data_incomplete`；无有效棒且无白名单可隔离时为 `fetch_failed`（全白名单无有效棒为 `data_invalid`） | 保持既有闭锁语义；`blocking_global` 非空不得 continue |
| 早期异常、最终全部恢复合法（含早期 `invalid_dataframe` 后全量成功响应） | `continue_complete` | `none` | 既有恢复卡与继续执行语义；历史证据仍保留在 `row_errors`/`evidence`；`blocking_global=[]` |

输出字段：`decision`、`reason`、`isolated`、`isolatable`、`blocking_invalid`、`blocking_global`、
`eligible_codes`。`block` 时 `isolated={}`（隔离未实际生效）、`eligible_codes=[]`；
白名单候选记入 `isolatable` 供审计。所有 `continue_*` 结果保证 `blocking_global == []`。

### 4.3 执行隔离

- `bars` 天然不含非法代码；`try_buy()` 再按 `isolated` 过滤 `prev_close`、`ma20`、`board`、`names`、
  `bars` 后才传入 `run_buy_exec()`、`cash_relay` 固定快照与后续接力。
- 隔离代码不会进入 `picks`、`buys`、`spares`、`pending`、补单/现金接力计划或 Gateway 委托。
- `data_status` 保留原始 `requested`、`invalid`、`invalid_history`、`incomplete` 等，不改写请求集合
  或历史非法原因；新增 `isolated`、`isolated_count`、`isolatable`、`disposition`、
  `disposition_reason`、`eligible_codes`、`blocking_invalid`、`blocking_global`、
  `invalid_evidence`、`invalid_row_counts`、`evidence`、`blocking_row_errors`。
- `coverage.complete` 仍严格表示原请求候选全部有合法棒；隔离继续日为 `false`。

## 五、原始非法行留证与序列化说明

实现位置：`hooks._parse_10am_response_detailed()` 与 `fetch_10am_bars()`。
保留四元组 `_parse_10am_response()` 兼容入口；`bars_from_10am_df()` 的 `parse_status` 也带出证据。

- 每条证据固定字段：`attempt`、`round`、`chunk`、`row_index`、`code`、`symbol`、`reasons`、
  `raw`（八字段 `symbol/eob/open/high/low/close/volume/amount`）、`derived`（`{"vwap": ...}`）。
- `raw` 不覆盖原始 `volume`/`amount`；VWAP 仅独立计算，`volume<=0` 或无法安全计算时为 `null`。
- 时间（含 `pd.Timestamp`/`numpy.datetime64`）转明确字符串（如 `2026-12-21 10:00:00`）；
  numpy/pandas 标量用 `.item()` 等转原生 JSON 值；NaN/Inf 写 `null`，原因由 `reasons` 记录；
  `json.dumps(..., allow_nan=False)` 全部通过。
- 重复行：保留该代码全部目标原始行（每条独立 `row_index` + `raw`），不取首行掩盖。
- 无法归属坏行：保留 `row_index`、可用 `raw` 字段、`reason`/`reasons`，不归属到请求代码。
- 证据同时进入：`data_status`（`evidence` 全轮次、`invalid_evidence` 最终未解决代码最新响应证据、
  `attempt_details` 每轮 `invalid_evidence`/`row_evidence`/`evidence`）、故障日 fills/exec_report、
  `osc_skip`/`osc_buy_data` 审计、gate sample、隔离继续日 fills/exec_report 与 `osc_buy_exec` 审计摘要。
- 不记录 token、配置全文、账户信息或无关响应。

样例（来自 12-21 离线重放，688130 为 **synthetic 夹具**，不是生产原始行）：

```json
{
  "attempt": 3,
  "round": 2,
  "chunk": 0,
  "row_index": 0,
  "code": "688130",
  "symbol": "SHSE.688130",
  "reasons": ["vwap_out_of_range"],
  "raw": {
    "symbol": "SHSE.688130",
    "eob": "2026-12-21 10:00:00",
    "open": 10.0,
    "high": 10.5,
    "low": 9.5,
    "close": 10.0,
    "volume": 1000.0,
    "amount": 100000.0
  },
  "derived": {"vwap": 100.0}
}
```

## 六、新增/修改测试清单

`tests/phase3/test_osc_buy_data_chain.py`（15 → 48，新增 33）：

- **A 解析与原始留证（6）**：`vwap_out_of_range` 八字段/行号/轮次/派生 VWAP；多票非法逐票留证；
  重复行保留全部原始行；NaN/Inf/numpy 严格 JSON；非映射/缺 symbol/非请求 symbol 坏行证据；
  `fetch_10am_bars` 跨轮证据与最终 `invalid_evidence` 保留；四元组兼容入口。
- **B 分类纯函数（17）**：单票/多票白名单隔离；白名单+缺棒/时间异常/重复/字段缺失/row error 阻断；
  全票白名单有效 0 阻断 `data_invalid`；未登记原因及非法前缀阻断；历史异常恢复不误阻断；
  历史行级异常带 `blocking_row_errors=[]` 恢复；唯一目标行元数据校验；**返工新增**：唯一目标行
  证明缺失/缺代码/None/字符串/bool/0/2/1.5/NaN 全部阻断且仅值 1 放行；预算耗尽纯函数阻断；
  未知 incomplete 与集合冲突参数化阻断。所有 `continue_*` 断言 `blocking_global=[]`。
- **C `try_buy()` 集成（10）**：12-21 形态隔离后执行器恰调用一次且 bars 不含异常码、picks/buys/spares/
  pending/Gateway 无异常码；12-16 形态白名单+缺棒仍零委托；stale/eob/重复/缺字段/row error 均不调执行器；
  全部白名单有效 0 为 `data_invalid` 非 `no_picks`；同进程后续 bar 与模拟重启不重取/不重下单；
  `day_state` 保存失败保留“重启防重无保证”告警；gate sample 写失败不改变隔离/阻断处置；
  早期白名单异常最终恢复走 recovered 而非 isolated；**返工新增**：真实 `fetch_10am_bars()` 可控
  单调时钟预算耗尽探针、`try_buy()` 该形态执行器 0 次零委托。
- **D watcher（2）**：隔离卡标题/橙色级别/内容含全部要求且不含“恢复/零委托”；同 incident 去重、
  发送失败重试、不同 kind 不互相去重；既有故障/恢复卡原测试保留并通过。

## 七、实际命令、退出码、通过数量与日志路径

日志目录：`t_io/validation/osc_buy_data_isolation_20261221/`

| 命令 | 退出码 | 结果 | 日志 |
|---|---:|---|---|
| `python -m unittest tests.phase3.test_osc_buy_data_chain -v` | 0 | **48 tests OK** | `unittest_osc_buy_data_chain.log` |
| `python scripts/run_regression.py --fast` | 0 | **83 条，失败 0，基线外 0** | `regression_fast.log` |
| `git diff --check` | 0 | 无空白错误（仅既有 LF/CRLF 提示） | `git_diff_check.log` |
| `python -m unittest tests.phase3.test_osc_backfill tests.phase3.test_osc_backfill_shift tests.phase3.test_osc_reject_backfill tests.phase3.test_osc_fill_backfill tests.phase3.test_osc_hooks_backfill tests.phase3.test_osc_cash_relay tests.phase3.test_osc_cash_release_20261202 -q` | 0 | **135 tests OK** | `unittest_osc_related_backfill_cash.log` |
| `python -m unittest tests.phase3.test_feishu_notification_reliability tests.phase3.test_bridge_push_label -q` | 0 | **36 tests OK** | `unittest_watcher_bridge.log` |
| `python -m unittest tests.phase3.test_osc_full_cycle tests.phase3.test_osc_gate_sample tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_decision_record tests.phase3.test_gm_main_osc_hooks tests.phase3.test_stage29_execution_recovery -q` | 1 | 89 tests，**3 失败均在 `test_osc_full_cycle`** | `unittest_osc_related_exec.log` |
| 离线重放：`python t_io/validation/osc_buy_data_isolation_20261221/replay_20261221_isolation.py` | 0 | 12-21 与 12-16 形态断言全过 | `replay_run.log`、`replay_20261221_result.json`、`replay_20261216_result.json`、`replay_20261221_gate_sample.json`、`replay_20261216_gate_sample.json` |

说明：上述 3 个 `test_osc_full_cycle` 失败是 2026-12-20 已投产的早盘 pop 目标下调至 −0.5%
后，旧测试仍断言 +3% 的既存期望漂移（`pop_sell` vs `hold`、`t1_same_day` vs `sl5_deep`、
entry_date 顺序），属于本任务修改前已存在的问题；本次 executor diff 只新增可选 `data_status`
透传，未改任何出场/参数逻辑。`test_osc_full_cycle` 其余用例及同批 gate sample/GAP-PIT/
decision record/gm_main hooks/stage29 全部通过。

## 八、12-21 与 12-16 离线前后对照

### 8.1 12-21 反事实重放（新目录，不改原冻结样本）

- 冻结输入：`t_io/validation/gate_samples/2026-12-21.json`，359 候选、358 个有效 10:00 棒；
  688130 原始非法行缺失，仅使用**明确标注 synthetic** 的同型 `vwap_out_of_range` 夹具。
- 修复前：359 候选 / 358 有效 / 688130 `vwap_out_of_range` ⇒ `data_invalid`，`picks=[]`、`buys=[]`、零委托。
- 修复后（离线 mock 执行器，不声明成交/收益/委托数量）：
  - `requested_count=359`、`frozen_valid_bar_count=358`、`executor_calls=1`；
  - 执行器收到 **358** 只有效代码（`executor_bars_match_frozen_valid=true`），不含 688130；
  - `isolated={"688130":["vwap_out_of_range"]}`、`isolated_count=1`、
    `disposition="continue_with_isolation"`、`eligible_codes_count=358`；
  - `coverage.complete=false`；gate sample 带 `isolated` 与 `disposition`；
  - 风险事件 `["osc_buy_data_isolated"]`；Gateway 委托 `[]`；
  - 用未修改 `decision.evaluate` 复核：`pool_n=358`、`signals=50`、`tradable=48`、
    `picks=[688692, 603955, 600234, 600650]`，与 `diagnostic_evidence.json` 完全一致；
  - 688130 证据在 `invalid_evidence_688130` 中保留（attempt=3/round=2/chunk=0/raw 八字段/derived.vwap=100）。
- 结论仅声明“隔离后 358 只有效代码会进入原执行阶段”；不声明成交、收益或委托数量。

### 8.2 12-16 形态重放（最小复刻）

- 形态：688130 白名单数值异常（synthetic `vwap_out_of_range`）+ 603183 无目标棒 + 一只正常票。
- 修复前：`data_invalid`，零委托。
- 修复后：`disposition="block"`、`disposition_reason="data_incomplete"`、`isolated={}`、
  `isolatable={"688130":["vwap_out_of_range"]}`、`blocking_global=["missing_bars:603183"]`、
  `executor_calls=0`、`fills_note="data_incomplete"`、`fills_picks=[]`、`fills_buys=[]`、
  `gateway_orders_placed=[]`、风险事件 `osc_buy_data_failure`；gate sample `complete=false`。
- 仍整日零委托，不进入执行器。

## 九、剩余风险与回退点

1. **未知真实根因未查清**：688130 原始非法行缺失，本修复只处置已分类的数值异常；若后续出现
   非白名单/未知原因仍整日闭锁（有意保守）。
2. **数据缺失与显式 NaN 的区分**：DataFrame 缺列/unkeyed 走 `missing_field:*` 阻断；显式 NaN
   仍按既有严格校验口径记 `non_finite:<field>`（白名单）。若上游把缺失格统一填成 NaN 而列仍存在，
   会被视作数值 non_finite；需结合原始留证在后续评审是否收紧（本期按任务书白名单保留）。
3. **早期行级异常的恢复边界**：只有后续成功响应重新覆盖全请求集且全部有效时，才清除
   `blocking_row_errors`；否则保留阻断，历史 `row_errors`/证据仍全量留下。
4. **未部署**：代码改动仅落盘并离线验证；上线到模拟盘需 Kimi 复核后另行确认，且不得补发
   12-21/12-16 委托。
5. **回退点**：若需回退本任务，只回退第三节列出的 5 个生产/测试文件相对本次的 diff；
   不得回退或清理工作区其他既有改动。回退后恢复旧的“任一非法即整日零委托”行为；
   无策略参数需要回滚（未改任何参数）。
6. **返工后补充风险**：唯一目标行计数依赖解析器 `invalid_row_counts` 正确写入；该字段缺失/异常
   现按 fail-closed 阻断，任何旧手工构造的 status 测试夹具必须补齐证明，不再有兼容性放行。
