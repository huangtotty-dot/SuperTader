# OSC 买侧单票异常分级隔离修复 · Kimi 第二轮验收结论

> 日期：2026-12-21  
> 验收对象：DeepSeek 第二轮返工结果  
> 第一轮结论：`REJECT_REGRESSION`  
> 第二轮判词：**ACCEPT_CODE_READY_FOR_REVIEW（代码与离线证据验收通过）**  
> 边界：**不补发 12-21／12-16 委托；不等于实盘 GO；是否及何时加载到后续模拟盘仍需受控部署。**

## 一、最终结论

第一轮发现的三个安全边界缺陷均已关闭，主体功能、原始留证、执行过滤、告警和研究覆盖语义保持有效。本轮未发现新的基线外回归。

**同意该修复通过代码验收。**其实际效果是：

- 对证据完整的白名单数值非法股票，只禁止异常股票入场，其余合法候选可继续；
- 缺棒、字段缺失、时间错位、重复行、无法归属坏行、未知原因、集合矛盾、唯一性未证明及预算耗尽，仍然整日零委托；
- 交易允许继续不会把研究样本伪装成数据完整。

## 二、三个打回项的独立复验

### 1. 唯一目标行证明：已关闭

第二轮代码要求：

- `invalid_row_counts` 必须是字典且包含目标代码；
- 值必须是非 bool 的 int／float；
- 转换为数值后必须有限且严格等于 1；
- 缺字段、缺代码、None、字符串、bool 均记 `unique_target_row_unproven`；
- 0、2、1.5、NaN 等记 `target_row_not_unique`。

Kimi 独立探针在完全不提供 `invalid_row_counts` 时，实际结果已从第一轮的继续改为：

```text
decision=block
reason=data_invalid
isolated={}
blocking_invalid[688130]=[vwap_out_of_range, unique_target_row_unproven]
eligible_codes=[]
```

### 2. 预算耗尽：已关闭

Kimi 再次通过真实 `fetch_10am_bars()` 和可控单调时钟构造“一票有效＋一票持续 VWAP 非法＋首轮后预算耗尽”。第二轮实际结果：

```text
stop_reason=time_budget
disposition=block
reason=data_incomplete
blocking_global=[stop_reason:time_budget]
eligible_codes=[]
```

不再出现“存在阻断项但仍继续”的矛盾。新增 `try_buy()` 集成测试也证明该形态执行器不调用、零委托。

### 3. 无法解释的 incomplete／集合冲突：已关闭

Kimi 重放在 incomplete 中加入未请求的 600002，实际结果：

```text
decision=block
reason=data_invalid
blocking_global=[unexpected_incomplete:600002]
eligible_codes=[]
```

代码同时对 incomplete 为 valid、missing 为 valid／invalid／duplicate、请求集外 valid 等状态增加了闭锁和参数化测试。

第二轮机器探针：

```text
t_io/validation/osc_buy_data_isolation_20261221/kimi_boundary_probe_round2.json
```

## 三、独立测试与事故重放

| 检查 | 第二轮独立结果 |
|---|---|
| `python -m unittest tests.phase3.test_osc_buy_data_chain -v` | **48 项通过** |
| 12-21 冻结反事实 | 359 请求、358 合法输入、688130 被隔离、执行器 mock 恰好调用 1 次；原决策复核 50 信号／48 可交易／4 首选一致 |
| 12-16 最小形态 | 688130 数值异常＋603183 缺棒，执行器 0 次、零委托 |
| 候补、现金接力、通知可靠性合并复跑 | **171 项通过** |
| `python scripts/run_regression.py --fast` | **83 项，失败 0，基线外新增 0** |
| 相关文件 `git diff --check` | 无空白错误，只有既存换行提示 |

继续确认：

- 688130 不进入执行器的 bars、prev_close、ma20、board 或 names；
- 隔离代码不进入 picks、buys、spares、pending 或 Gateway 委托；
- synthetic 坏行被明确标注，不冒充生产原始行；
- `coverage.complete=false`，研究完整性未被改写；
- 隔离继续使用独立橙色事件，没有冒充恢复；
- 所有 `continue_*` 测试结果均无最终 `blocking_global` 残留。

## 四、扩展回归中的 3 个失败

第二轮扩展套件仍为 89 项中 3 个失败，失败集合没有变化：

- `test_t5_next_day_morning_pop_sell`
- `test_t6_cross_day_add_merges_instead_of_overwriting`
- `test_t7_sl5_deep_only_deep`

第一轮已经通过独立 `git archive HEAD` 基线目录复现同样三项失败，因此它们不是本修复引入的新增回归。

本验收只判定“买侧单票异常隔离”代码可进入受控部署评审，**不关闭上述全周期工程债**。尤其 entry_date 相关失败仍需单独核查和修复，不得因本判词被忽略。

## 五、部署边界与后续观察

1. 今天不补单，不重写任何历史 fills、gate sample、账本或委托。
2. 不在交易时段为加载代码而随意重启；如需部署，应在受控维护窗口确认进程、日期状态、卖侧保护和回滚点。
3. 首个自然生效日重点核查：
   - 隔离代码与原因是否和原始行一致；
   - 执行器收到的合法集合是否恰好等于 `eligible_codes`；
   - 是否只产生一张隔离卡；
   - 隔离代码是否从零委托以外的所有后续买侧链路排除；
   - gate sample 是否仍保持 `coverage.complete=false`。
4. 若出现未知异常、集合冲突、时间错位、重复或预算耗尽，应保持零委托；任何“带阻断项继续”都视为回退触发条件。
5. 本验收不涉及收益改善，不改变 OSC 策略晋级状态，也不满足实盘放行标准。

**最终判词：第二轮通过代码验收；保留全部安全边界，后续仅在受控模拟盘部署和自然前向样本中继续验证。**
