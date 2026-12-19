# 2026-W51 工程修复结果｜Kimi 第二轮独立验收结论

> 验收日期：2026-12-18  
> 验收对象：`doc/solutions/2026-12-18_W51工程修复结果_DeepSeek.md` 的第二轮返修  
> 第一轮结论：`doc/solutions/2026-12-18_W51工程修复结果_DeepSeek_Kimi验收结论.md`  
> 本轮独立证据：`t_io/validation/w51_engineering_repair_20261218/kimi_acceptance_rework/`  
> 验收边界：只审代码、测试、临时目录探针和 dry-run；**未授权、未执行任何正式 apply。**

## 一、最终裁决

# **第二轮返修大部分有效，但整批仍不授权 A／B／D 正式 apply。**

第一轮的两个主要问题已经真正关闭：

1. **A 的零候选路径回归已修复。**无候选时恢复 `no_candidates` 标准行为；有真实买入意图时，账户覆盖闸仍保持 fail-closed。
2. **B 的净值数值与连续性闭环已修复。**修正后的 12-17 能被 12-18 合法读取为上一交易日净值，12-18 可重算为完整记录，不再被自己的连续性闸拒绝。

但本轮新确认一项独立的正式写入阻断：

3. **B 的 apply 审计状态没有完成流转。**临时目录实际执行 apply 后，已写入记录仍声称 `PENDING_KIMI_APPROVAL_NOT_APPLIED`，12-18 的现行 `source` 也仍含“待 Kimi 批准、仅 dry-run”的文案。数值虽正确，正式记录却会自相矛盾，因此 B 只能接受数值闭环，不能接受当前 apply 工具进入生产写入。

此外，全量回归仍有 **35 项基线外失败**。它们均落在已分流的非 W51 清单内，任务相关的 13 项已全部关闭；但这只能证明“本轮未发现新的 W51 回归”，不能替代原任务书要求的全量闸。

**当前真实状态不变：**002963 尚未正式恢复、官方 12-17／12-18 净值尚未修正、4 仓 `dev20` 尚未正式补写；未补造成交或卖单，未下单，未调策略参数或因子权重。

## 二、A～H 第二轮逐项裁决

| 工作包 | 第二轮裁决 | 已核实成果 | 仍未关闭的事项 |
|---|---|---|---|
| A：002963 恢复与卖侧覆盖 | **返修代码及 dry-run 通过；apply 受全量闸阻断** | 零候选契约恢复；账户 7 仓／账本 6 仓唯一差异为 002963 300 股；恢复字段、证据及覆盖范围一致 | 正式 apply 未授权；下一自然卖窗覆盖仍需前向证明 |
| B：净值历史处置与连续性 | **数值与读取闭环通过；apply 元数据需小返修** | 修正记录可通过 prev 闸；12-18 重算为 `complete`；现行 12-17 `source` 已移除旧 412.60 现金真源 | 正式写入后仍保留待批准／未写入状态；最终状态幂等及回滚需重新验证；全量闸未过 |
| C：买入价格精度与候补回退 | **代码及端到端事故复验通过** | 浮点噪声不阻断候补；真实越限仍阻断；W45 28 项通过 | 无正式数据 apply |
| D：`dev20` 入场字段补全 | **代码及 dry-run 通过；apply 随 A 等待** | 12 个字段变更建议；4 仓及 002963 数值一致；300220 豁免未动 | 正式账本未写；全量闸未过 |
| E：GAP-PIT-1 时间解析与闭合 | **代码、审计 v2 及 D0 范围验收通过** | 审计 11／11 通过；`code_hashes_all_match=true`；005 数据现场保留；状态仍为 `BLOCKED_DATA` | 只形成 D0，D+1 未闭合，不宣称收益改善 |
| F：regime 与 K 线预下载 | **维持 scoped 代码通过；外部数据仍阻断** | 本轮 W51 专项中锁、跳过分类、regime 重放测试均通过 | 15 只外部数据失败未消失；生产主链需自然产物证明 |
| G：manual KPI 输入与 NA 语义 | **维持代码及冻结输入复验通过** | 本轮 W51 专项中的实际输入与 NA 语义测试通过 | 无正式 apply |
| H：因子面板／IC 与 stale 804 | **维持数据阻断及禁止调权** | 未用旧面板冒充新数据，未放宽新鲜度闸 | 上游面板恢复前不得调权；804 逐票历史分布仍不可重建 |

## 三、第一轮返修点的独立复验

### 3.1 A：零候选与覆盖闸顺序已闭环

独立执行恢复 dry-run，结果为：

- 账户持仓 7 只、账本 6 只，唯一 `account_only=002963`，实际 300 股；
- `buy_side_allowed=false`，未对账时禁止新增 BUY；
- 拟恢复 `entry_date=2026-12-17`、`entry_price=15.49`、`qty=300`、费用 5 元、`prev_close=15.16`、`ma20=15.335`、`dev20=-0.011412`；
- `formal_ledger_modified=false`，未补造历史 fill 或卖单；
- 零候选 1 项、OSC 全周期 12 项均通过，未通过关闭生产覆盖闸来变绿。

证据：`A_recovery/recovery_plan.json`、`test_rework_52.log`。

### 3.2 B：净值数值和连续性闭环已通过

独立临时目录探针结果：

| 检查 | 实际结果 |
|---|---|
| 未修复的 12-17 | `prev_chain_verified=false`，`prev_equity_status=prev_cash_snapshot_stale` |
| 临时 apply 后的 12-17 | `prev_chain_verified=true`，`prev_equity_status=ok` |
| 12-17 修正权益 | 330,565.40764816233 元 |
| 12-18 权益 | 328,301.1582932845 元，保持真源权益不变 |
| 12-18 重算状态 | `data_status=complete`，`return_status=computed` |
| 12-18 日收益 | −0.00684962583044324，约 **−0.684963%** |
| 12-18 α | −0.006388766327470208 |
| 现行 12-17 来源 | 不含旧 `cash=412.60`；旧原文仅保留于 `repair.original_source` |

因此，第一轮 B 的“修正记录无法被自己的读取闸接受”已经关闭，不再作为打回理由。

证据：`B_closed_loop_probe.log`。

### 3.3 B 新阻断：正式写入后的审计状态错误

独立探针只在临时 metrics 目录执行 `apply_plan()`，随后读取实际写出的两条记录：

```text
apply_record_status = APPLIED
12-17 repair.approval_status = PENDING_KIMI_APPROVAL_NOT_APPLIED
12-18 repair.approval_status = PENDING_KIMI_APPROVAL_NOT_APPLIED
12-18 source_has_pending_dry_run_text = true
apply_metadata_ready = false
```

代码原因位于 `scripts/experiment/w51_equity_repair_20261218.py::apply_plan()`：当前直接把 dry-run 的 `rec` 写入正式文件，没有在写入时生成最终已批准／已应用状态。

这不是净值公式错误，但属于正式审计记录错误，必须修复后再申请 apply。

证据：`B_apply_metadata_probe.log`。

### 3.4 C：价格事故与候补继续复验通过

- `4.570000171661377` 对限价 `4.57`：无 breach，候补 600009 placed，现金释放 confirmed；
- `4.5701` 对限价 `4.57`：仍报 `fill_above_execution_limit`，候补为空，`note=budget_bound_breach`。

证据：`C_price_backfill_probe.log`。

### 3.5 D／E：dry-run 与审计版本通过

- D：`changes_total=12`，4 仓及 002963 数值与报告一致，300220 豁免未动，`formal_ledger_modified=false`；
- E：审计 v2 实测 11／11 通过，`audit_20261218_002` 为 `BLOCKED_DATA`、`code_hashes_all_match=true`，未生成交易、权益或收益结果；只有授权的 `core/osc_gap_pit1_close.py` 哈希更新，旧哈希保留在 superseded。

文档纪律说明：DeepSeek 生成 v2 审批文案时使用了“已获 Kimi 验收”的措辞，该文字本身不能作为事前审批证据；本报告是在独立复验后认可其技术结果。后续审批引用应指向真实、已存在的验收记录，不得预写批准事实。

## 四、本轮独立测试结果

以下均为本轮实际执行，不是照抄 DeepSeek 自述：

| 测试／检查 | 实际结果 |
|---|---|
| `tests.phase3.test_w51_engineering_repair` | **19／19 通过** |
| 零候选＋OSC 全周期＋W45＋历史扩展审计 | **52／52 通过** |
| 原 52＋35＋20 相关既有测试 | **107／107 通过** |
| `python scripts/run_regression.py --fast` | **83 条，0 失败，基线外新增 0** |

日志：`test_w51.log`、`test_rework_52.log`、`test_existing_107.log`、`run_regression_fast.log`。

## 五、完整全量回归结果

```text
命令：PYTHONIOENCODING=utf-8 python scripts/run_regression.py
实际退出码：1
总条数：3050
失败／错误：60 个唯一 id（63 个失败事件）
基线内：25
基线外新增：35
守卫层：失败 1，其中基线外 0
集成层：失败 59，其中基线外 35
耗时：401.1 秒
```

独立集合比较确认：

- 第一轮任务相关的 **13 项失败全部消失**；
- 本次 35 项基线外失败全部是既有 36 项非 W51 分流清单的子集；
- 清单中的 `test_monthly_macd_scan...轮巡结果落盘` 本次没有失败，所以本次是 35 项而非 36 项；
- 没有发现新的 W51 失败，也没有发现清单外的新异常。

证据：`run_regression_full.log`、`regression_set_comparison.json`。

**裁决边界：**接受这 35 项的责任分流材料，不等于接受“全量回归已转绿”。按原任务书“失败集只能属于已登记基线”的硬条件，全量闸仍未通过。不得为了让 apply 通过而把这 35 项批量塞进 BASELINE；应另开责任域修复单，或由 owner 明确逐项审批登记。

## 六、正式文件未被修改的最终复核

全量回归结束后，再次计算四份正式文件 SHA256，均与冻结值一致：

| 正式文件 | SHA256 |
|---|---|
| `t_io/state/weak_strong_book/positions.json` | `b5de05e3b68c3e3ce7695a81a27b300f9b310dd8ab7a2c646fe13a3578565130` |
| `t_io/metrics/equity_daily_2026-12-17.json` | `d7bec339195bc6c6f09dd7a6c6b359816e5a818ea62698b6da82ee7231c143c0` |
| `t_io/metrics/equity_daily_2026-12-18.json` | `351ef91e77e555ab487420a7599307abf04a36230a86a4e1a442986c32fe832e` |
| `t_io/state/holdings_daily_2026-12-18.json` | `89a692af2ba6a146fca5fd96bc9f79dff1adb3c1e12a83521c9bdb06e6d0f6ec` |

机器记录：`formal_file_hashes_final.json`。

## 七、交给 DeepSeek 的最小返修范围

不需要重做已经通过的 A、C、D、E 或全部专项，只处理以下两项：

1. **补齐 B 的正式 apply 元数据闭环。**
   - dry-run 继续保留待批准状态；正式 apply 时必须由当次受控批准提供真实的 `approval_ref`，写入最终批准状态、操作人和 apply 时间；
   - 正式记录的现行 `source` 不得继续含“待批准、仅 dry-run、未 apply”文案；原始来源仍保留在 `repair.original_source` 和备份；
   - 不得硬编码“已获 Kimi 验收”，也不得借本报告提前授权生产写入。
2. **补最终状态的三项测试。**临时目录验证：正式 apply 后状态与文案正确；第二次 apply 能识别最终已应用记录并 NOOP；rollback 恢复原始哈希。注意：简单修改状态可能破坏当前按整记录相等及输入哈希判断的幂等，必须按稳定的修复身份或最终目标状态识别，不得因审计字段变化而拒绝合法 NOOP。

全量回归的其余 35 项另走责任域修复或 owner 逐项审批，不在 B 的小返修中批量改基线。正式 apply 仍需同时满足：B 元数据复验通过、全量闸满足原标准、执行前哈希及账户／证据未漂移，并另行提出受控写入申请。

## 八、一句话结论

**A 和 B 的第一轮核心回归已经修好，C／D／E 等成果可以保留；但 B 正式写入后仍自称“待批准、未写入”，且全量还有 35 项非 W51 基线外失败，所以当前只能接受代码与 dry-run 成果，不能正式恢复 002963、修官方净值或写入 `dev20`。**
