# 2026-W51 工程修复结果｜Kimi 第三轮独立验收结论

> 验收日期：2026-12-18  
> 验收对象：`doc/solutions/2026-12-18_W51工程修复结果_DeepSeek.md` 的第三轮返修  
> 关联记录：`doc/solutions/2026-12-18_W51剩余回归项处理记录.md`  
> 本轮独立证据：`t_io/validation/w51_engineering_repair_20261218/kimi_acceptance_third/`  
> 验收边界：只审代码、测试、只读诊断、dry-run 和临时目录 apply；**未执行任何正式账本或官方净值写入。**

## 一、最终裁决

# **第三轮验收通过。A／B／D 达到 `ACCEPT_CODE_READY_FOR_CONTROLLED_APPLY`，可以进入分别受控写入阶段。**

第二轮的两项阻断均已关闭：

1. **B 的正式 apply 元数据闭环已修复。**缺少或使用占位审批引用会零写入拒绝；合法临时写入后，记录转为最终已批准／已应用状态，不再保留 dry-run 待批准文案。
2. **全量回归闸已满足原标准。**Kimi 独立复跑 3,069 条，退出码 0，基线外新增 0；25 个失败唯一 id 全部属于脚本既有 BASELINE。

同时补做了 A／D 组合演练：**A 恢复 002963 → D 补其余 4 仓 → 二次 fresh plan 无可补字段 → 按 D→A 反向回滚**，全部通过。两个工具不仅能单独运行，也能按正确顺序组合执行。

**本结论的含义仅限“具备受控 apply 条件”：**

- 不代表 002963 已恢复、官方净值已修正或 `dev20` 已写入；
- 不代表 A 的下一自然卖窗已经前向验证；
- 不代表 B 写入后的周净值桥已经复核；
- 不代表策略收益改善、生产闭环或实盘放行。

## 二、逐项裁决

| 工作包 | 第三轮裁决 | 仍需后续完成 |
|---|---|---|
| A：002963 恢复与卖侧覆盖 | **代码、当前 dry-run 及组合执行验收通过；可受控 apply** | apply 时重新核对账户仍为 300 股及输入哈希；写入后需下一自然卖窗前向证明 |
| B：净值历史处置与连续性 | **数值链、审批元数据、最终状态幂等及回滚全部通过；可受控 apply** | 使用真实审批引用单独写入；写后重算 12-18 并核对 W51 周净值桥 |
| C：买入价格精度与候补回退 | 维持第二轮代码及事故复验通过 | 无正式数据 apply |
| D：`dev20` 入场字段补全 | **dry-run、A→D 组合写入及反向回滚通过；可随 A 受控 apply** | 在 A 后重新生成计划，只补其余 4 仓；保留 300220 豁免 |
| E：GAP-PIT-1 时间解析与闭合 | 维持代码、审计 v2 及 D0 范围验收通过 | D+1 未闭合，不宣称收益改善 |
| F：regime 与 K 线预下载 | 维持 scoped 代码通过 | 外部数据及生产自然产物仍需后续验证 |
| G：manual KPI 输入与 NA 语义 | 维持代码及冻结输入复验通过 | 无正式 apply |
| H：因子面板／IC 与 stale 804 | 维持数据阻断与禁止调权 | 上游面板恢复前不得调权 |

## 三、B 的独立闭环证据

### 3.1 定向测试

独立执行：

```text
python -W error::ResourceWarning -m unittest \
  tests.phase3.test_w51_engineering_repair.TestB_EquityContinuityAndRepair -v
```

结果：**4／4 通过，OK**。覆盖净值连续性、坏日不跳过、最终写入状态、二次 NOOP 和回滚。

日志：`test_B_targeted.log`。

### 3.2 独立临时目录探针

Kimi 另行编写探针，不复用 DeepSeek 的结果文件。所有写入只发生在临时 metrics 目录。

| 检查 | 实际结果 |
|---|---|
| dry-run 计划 | 12-17／12-18 均保留 `PENDING_KIMI_APPROVAL_NOT_APPLIED` |
| 空审批引用 | `REFUSED_APPROVAL_REF_MISSING`，零写入 |
| `PENDING...`／`dry-run` 占位引用 | 同样拒绝，零写入 |
| 合法临时 apply | `APPLIED` |
| 最终审批状态 | 两日均为 `APPROVED_AND_APPLIED` |
| 最终审计字段 | `approval_ref/applied_by/applied_at` 齐全 |
| 最终来源文案 | 不含 pending／dry-run／待批准／未 apply 残留 |
| 原始来源 | 仍保存在 `repair.original_source` |
| 第二次 apply（不同审计字段） | `ALREADY_APPLIED_NOOP`，文件字节不变，无新备份 |
| 无审批参数的函数重入 | `ALREADY_APPLIED_NOOP`，文件字节不变 |
| 篡改最终记录后重入 | `REFUSED_FILE_CHANGED_SINCE_DRYRUN`，不会误判 NOOP |
| rollback | 两日文件均恢复 dry-run 输入哈希 |
| apply 是否污染 dry-run 计划 | 否，内存计划仍保持待批准状态 |

净值数值保持不变：

- 12-17 修正权益：330,565.40764816233 元；
- 12-18 权益：328,301.1582932845 元；
- 12-18 日收益：−0.00684962583044324，约 **−0.684963%**。

证据：`B_final_apply_probe.log`。

## 四、A／D 组合执行与当前 dry-run

### 4.1 当前 A  dry-run

本轮重新读取当前正式账本和账户快照：

- `status=PROPOSED_RECOVERY`；
- 002963 账户实际数量仍为 **300 股**；
- 账户快照时间仍为 `2026-12-18T14:55:59`；
- 账本输入 SHA256 仍为冻结值；
- 拟恢复 `entry_price=15.49`、`dev20=-0.011412`；
- `formal_ledger_modified=false`。

证据：`A_current/recovery_plan.json`。

### 4.2 A→D→反向回滚组合演练

临时账本实际执行结果：

1. A：恢复 002963 300 股，状态 `APPLIED`；
2. D：只补其余 4 仓，状态 `APPLIED`、`changed_positions=4`；
3. 组合后共 7 仓，数值为：
   - 300097：`dev20=-0.050159`；
   - 301276：`dev20=-0.023866`；
   - 603839：`dev20=-0.01518`；
   - 603776：`dev20=-0.01074`；
   - 002963：`dev20=-0.011412`；
4. 300220 的完整记录保持不变；
5. 重新生成 D 计划后，返回 `NOOP_NO_APPLICABLE_CHANGES`；
6. 先回滚 D，精确恢复 A 后哈希；再回滚 A，精确恢复原始账本哈希及字节。

证据：`AD_sequence_probe.log`。

因此，正式操作应采用 **A 先、D 后，回滚则 D 先、A 后** 的顺序；D 必须在 A 后重新 dry-run，不应直接复用旧的六仓计划。

## 五、其余 35 项回归修复审查

抽查代码、测试及生产改动后，接受本轮责任域修复：

- `test_box_breakout_watch`／`test_intraday_multi` 转为等价 unittest，分别 9／12 项真实用例，不再依赖托管环境的 pytest loader；
- 月线轮巡改为先 `_mm_save_state()`，再发布 `running=False`，修复“轮询已完成但结果文件尚未生成”的竞态；
- 前端补齐 ECharts 按需加载 guard、PB／OB 空行及错误行 colspan，版本串同步到 `app.js?v=20261218a43`；
- 行情测试改按 QuoteBus 现行契约打桩，假连接接收 `context`，没有恢复同步网络调用；
- 分类数据、UI 文案和版本串按当前真源对齐，保留逐票、逐字段或精确计数约束；
- 半导体未动记录测试当前实际为 **`assertEqual(64, untouched_n)`**，比范围阈值更严格；
- `scripts/run_regression.py` 无 diff，未把失败批量塞入基线；
- `git diff --check` rc=0，仅既有 CRLF 提示。

**非阻断文档纠偏：**`2026-12-18_W51剩余回归项处理记录.md` 第 13 项文字仍写“未动记录阈值 `>=60`”，实际代码已是精确等于 64。应以代码为准并修正文档，避免验收记录与实现不一致。

## 六、Kimi 独立完整全量回归

```text
命令：PYTHONIOENCODING=utf-8 python scripts/run_regression.py
实际退出码：0
总条数：3069
失败／错误：25 个唯一 id（28 个失败事件）
基线内：25
基线外新增：0
耗时：475.1 秒
```

独立集合检查：

- 任务相关失败残留：0；
- 第一轮 36 项非 W51 分流清单中的基线外失败残留：0；
- 本次基线外失败：0；
- `regression_gate_passed=true`。

这里的“通过”是指 **失败集全部属于既有基线**，不是所有 3,069 条都无失败。当前 25 个基线内失败主要包括托管 Python 无 pytest 的既有 loader 项、既有数据漂移项和 node 路径项；没有借本轮修复扩大基线。

证据：`run_regression_full.log`、`final_evidence.json`。

## 七、正式文件未被修改的最终复核

全量回归结束后，四份正式文件 SHA256 与冻结值全部一致：

| 正式文件 | SHA256 |
|---|---|
| `t_io/state/weak_strong_book/positions.json` | `b5de05e3b68c3e3ce7695a81a27b300f9b310dd8ab7a2c646fe13a3578565130` |
| `t_io/metrics/equity_daily_2026-12-17.json` | `d7bec339195bc6c6f09dd7a6c6b359816e5a818ea62698b6da82ee7231c143c0` |
| `t_io/metrics/equity_daily_2026-12-18.json` | `351ef91e77e555ab487420a7599307abf04a36230a86a4e1a442986c32fe832e` |
| `t_io/state/holdings_daily_2026-12-18.json` | `89a692af2ba6a146fca5fd96bc9f79dff1adb3c1e12a83521c9bdb06e6d0f6ec` |

机器记录：`final_evidence.json`，`all_formal_files_unchanged=true`。

## 八、后续受控 apply 的执行边界

若 owner 下一步明确批准正式写入，应分工作包执行，不把三项当成一个不可回滚的大事务：

1. **A：**执行前重新 dry-run，确认账户仍为 002963 300 股、证据和账本哈希未漂移；备份后 apply；不补造历史 fill、不补发历史卖单、不改现金。
2. **D：**A 完成后重新生成七仓计划，只补其余 4 仓；核对 300220 未动；保留独立备份。需要回滚时先 D 后 A。
3. **B：**单独重新 dry-run，使用当次真实 `approval_ref`、操作人和时间 apply；写后检查最终状态、12-18 重算链、二次 NOOP 与周净值桥。B 与 A／D 不共享回滚顺序。
4. 任一输入哈希、账户数量或证据状态漂移，均应停止并重新验收，不得强行写入。

## 九、一句话结论

**第三轮已经把 B 的写入审计问题和全量回归闸全部关闭，A／B／D 可以进入受控 apply；当前仍只是代码与临时演练验收通过，正式账本和官方净值尚未改变，生产闭环还需写入后的自然卖窗与净值桥证据。**
