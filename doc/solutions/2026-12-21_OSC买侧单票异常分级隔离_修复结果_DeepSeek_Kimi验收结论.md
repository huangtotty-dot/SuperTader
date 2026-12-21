# OSC 买侧单票异常分级隔离修复 · Kimi 验收结论

> 日期：2026-12-21  
> 验收对象：`2026-12-21_OSC买侧单票异常分级隔离_修复结果_DeepSeek.md`  
> 最终判词：**REJECT_REGRESSION（安全边界不符合任务书，打回小修）**  
> 部署状态：**不得部署；不得补发 12-21／12-16 委托。**

## 一、结论先说

主事故路径已经跑通，现有测试也证明大部分实现有效；但分类器仍有两个明确的安全边界缺陷，以及一个畸形状态未闭锁的问题：

1. **缺少“唯一目标行”证明时仍会隔离放行。**这违反任务书“唯一目标行是隔离必要条件”的约定。
2. **预算已经耗尽、`stop_reason=time_budget` 已写入 `blocking_global`，最终却仍返回 `continue_with_isolation`。**同一结果被同时标成“存在阻断项”和“继续交易”，语义矛盾，也不符合保守闭锁要求。
3. **出现请求集之外且无法解释的 `incomplete` 代码时，仍可能继续。**虽然正常 `fetch_10am_bars()` 当前不会主动制造这种输入，但集中分类器作为最后安全闸，应当对畸形状态默认阻断。

因此本轮不能验收上线。问题集中在 `classify_buy_data_disposition()`，不需要推翻原始留证、执行器过滤、watcher 或事故重放的主体实现。

## 二、已经独立通过的部分

Kimi 实际复跑，而非只读取 DeepSeek 报告：

| 检查 | 独立结果 |
|---|---|
| `python -m unittest tests.phase3.test_osc_buy_data_chain -v` | 43 项通过 |
| 12-21 冻结反事实重放 | 359 请求、358 合法输入、隔离 688130、执行器 mock 恰好调用 1 次；688130 未进入执行输入 |
| 12-16 最小形态重放 | 688130 数值异常＋603183 缺棒，执行器 0 次、零委托 |
| 候补、补单、现金接力相关测试 | 135 项通过 |
| 通知可靠性与桥接测试 | 36 项通过 |
| `python scripts/run_regression.py --fast` | 83 项，失败 0，基线外新增 0 |
| 相关文件 `git diff --check` | 无空白错误，只有既存换行提示 |

同时确认：

- 688130 的 synthetic 原始坏行和派生 VWAP 已结构化留证；
- `coverage.complete=false` 没有被洗成完整；
- 隔离卡为独立橙色语义，没有冒充恢复或零委托；
- 执行器接收的 `prev_close/ma20/bars/board/names` 均排除了隔离代码；
- 重放没有真实或模拟委托。

这些部分保留，不需重做。

## 三、三个扩展失败的基线核对

`test_osc_full_cycle` 仍有 3 个失败：

- `test_t5_next_day_morning_pop_sell`
- `test_t6_cross_day_add_merges_instead_of_overwriting`
- `test_t7_sl5_deep_only_deep`

Kimi 使用 `git archive HEAD` 在独立验证目录构造修改前基线，并在该基线目录内重跑同一全周期测试，**同样得到上述 3 个失败**。因此可以确认它们不是本次隔离修复新增的回归。

但“既存失败”不等于这些测试已经正确；尤其 entry_date 失败涉及账本归属，应另列工程债处理。本任务不得顺手修改卖侧或账本逻辑来让它们变绿。

## 四、打回项 1：唯一目标行证明缺失仍放行（P0）

当前代码只在 `invalid_row_counts` 是字典时检查数量：

```python
counts = status.get("invalid_row_counts")
if not isinstance(counts, dict):
    counts = None
...
if counts is not None:
    ...
isolatable[code] = reasons
```

所以整个字段缺失、字段为 None、或不是字典时，会跳过唯一性检查并放行。Kimi 独立输入“一个有效代码＋688130 `vwap_out_of_range`，但不提供 `invalid_row_counts`”，实际得到：

```text
decision=continue_with_isolation
isolated={688130:[vwap_out_of_range]}
eligible_codes=[600001]
```

这与结果报告第三节写出的“`invalid_row_counts[code] == 1` 是必要条件”不一致。

### 必须修复

- 只有 `invalid_row_counts` 为字典、目标代码存在且值严格等于 1，才允许进入 `isolatable`；
- 缺字段、缺代码、None、非数值、0、2 等均阻断，并给出明确原因，例如 `unique_target_row_unproven`；
- 不应为了兼容旧手工 status 而放宽生产安全闸；旧测试夹具必须补齐真实所需证明。

### 必须新增测试

1. 整个 `invalid_row_counts` 缺失；
2. 字典存在但目标代码缺失；
3. 值为 None、非法字符串、0、2；
4. 只有合法值 1 才允许继续；
5. 同步修改现有白名单测试，使它们显式提供唯一行证明，而不是依赖漏洞通过。

## 五、打回项 2：预算耗尽仍继续（P0）

Kimi 通过真实 `fetch_10am_bars()` 路径构造：一票有效、一票持续 `vwap_out_of_range`，首轮后时钟超过预算。实际输出：

```json
{
  "stop_reason": "time_budget",
  "disposition": "continue_with_isolation",
  "blocking_global": ["stop_reason:time_budget"],
  "eligible_codes": ["600001"]
}
```

根因是 `stop_reason` 虽然进入 `blocking_global`，但最终 `if` 判定没有把 `blocking_global` 作为阻断条件，后面的 `elif incomplete_set` 又直接返回继续。

### 必须修复

- 当预算耗尽或存在其他最终阻断状态时，不得进入执行器；
- 有部分有效棒时按 `data_incomplete` 闭锁；无有效棒时保持既有合理原因，不伪装正常 `no_picks`；
- `blocking_global` 不得出现“非空但 continue”的自相矛盾结果；
- 历史请求异常若已经恢复，应放入历史／恢复字段，不要一边写入 `blocking_global` 一边忽略它。

### 必须新增测试

1. 分类器纯函数：白名单异常＋`stop_reason=time_budget` 必须 block；
2. 使用真实 `fetch_10am_bars()` 和可控单调时钟复刻本次探针；
3. `try_buy()` 集成证明该形态执行器 0 次、零委托；
4. 所有 `continue_*` 结果断言 `blocking_global=[]`。

机器探针记录：

```text
t_io/validation/osc_buy_data_isolation_20261221/kimi_boundary_probe.json
```

## 六、打回项 3：无法解释的 incomplete 状态必须闭锁（P1）

当前 `incomplete_set` 会合并原始 `incomplete`，但若其中出现不属于 requested、valid、invalid、duplicates 或 missing 的代码，它不会进入 `missing_codes`，最终可能仅因 `incomplete_set` 非空而返回 `continue_with_isolation`。

Kimi 独立探针在 `incomplete` 中加入未请求的 600002，实际仍返回继续，且 `blocking_global=[]`。

### 必须修复

- 对无法解释的 `incomplete` 条目默认 block；
- 对 valid／invalid／duplicates／missing 集合之间的矛盾继续 fail-closed；
- 新增畸形 status 参数化测试，不允许静默忽略无法解释的状态。

这项是分类器鲁棒性要求，不代表当前正常 fetch 已经产生过该事故。

## 七、返工范围与复验要求

只允许围绕上述分类边界和对应测试做小修；不要重写已经通过的解析留证、watcher、gate coverage 或执行器主流程。

返工后至少重新执行：

```bash
python -m unittest tests.phase3.test_osc_buy_data_chain -v
python -m unittest tests.phase3.test_osc_backfill tests.phase3.test_osc_backfill_shift tests.phase3.test_osc_reject_backfill tests.phase3.test_osc_fill_backfill tests.phase3.test_osc_hooks_backfill tests.phase3.test_osc_cash_relay tests.phase3.test_osc_cash_release_20261202 -q
python -m unittest tests.phase3.test_feishu_notification_reliability tests.phase3.test_bridge_push_label -q
python scripts/run_regression.py --fast
python t_io/validation/osc_buy_data_isolation_20261221/replay_20261221_isolation.py
git diff --check
```

扩展全周期的 3 个失败已证实为基线既存，不需要在本修复中强行清零；但报告必须继续如实列出，不能写“全部相关测试通过”而不加限定。

## 八、复验通过条件

只有以下全部满足，才会改判 `ACCEPT_CODE_READY_FOR_REVIEW`：

1. 唯一目标行证明缺失或非法时全部闭锁；
2. 预算耗尽及其他最终阻断项不再被忽略；
3. 无法解释的 incomplete／集合冲突全部闭锁；
4. 12-21 仍隔离 688130 后继续，12-16 仍零委托；
5. 所有 `continue_*` 均无最终阻断字段残留；
6. 原 43 项及新增边界测试、相关回归和快速守卫通过；
7. 无策略参数、正式账本、历史样本、真实委托或真实飞书变更。

**本轮裁决：主体实现方向正确，但安全闸尚未达到可部署标准。保持未上线状态，等待 DeepSeek 小修后复验。**
