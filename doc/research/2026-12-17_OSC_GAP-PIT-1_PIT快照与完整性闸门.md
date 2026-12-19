# OSC GAP-PIT-1：PIT 全候选快照与完整性闸门

> 日期：2026-12-17。定位：只读数据基础设施，不是排序回测、收益证明或生产放行。  
> 冻结假设仍以 `2026-12-17_OSC_GAP-PIT-1_入场gap排序_预注册.md` 为准，本文不修改样本、排序或晋级条件。

## 一、这次解决了什么

此前 gate sample 主要保存成功取得分钟棒的候选，取数失败或部分失败时可能留下不完整证据，无法证明某一日的完整候选池。现在 snapshot schema 2 在取数前固定当日参数，候选覆盖以下集合并集：

- 当日预筛提供的 `prev_close`、`ma20`、`board`；
- 实际请求股票的 `data_status.requested`。

即使部分或全部缺棒，也会先落全候选快照，再按原失败路径返回零委托。快照写入异常仅记日志，不改变原有 fail-open 行为，也不让研究留痕阻断交易链。

每个快照同时保存：

- `candidates`：全候选及 PIT `prev_close／ma20／board`；
- `bars`：同一 PIT 10:00 已完成棒的 OHLCV、amount；
- `coverage` 与 `data_status`：请求、有效、缺失、非法、重复和错误的逐只集合；
- `execution_params`：当时 `top_n`、`gap_cap`、预算及 T-1 `temp`，禁止用今天的默认值或温度回填历史；
- `board_gate`：允许池、逐只板块排除与不可用记录。

## 二、完整性闸门

`core/osc_gap_pit1.py` 为纯函数审计核，零 IO、零网络、零订单。任何必要集合或字段不一致，整日直接 `not_run/insufficient_data`，不能只在数据完整的子集上比较。

1. **快照身份**：日期、10:00 捕获时点、range regime 与原始来源一致。
2. **分钟数据**：`expected = bars = requested = valid`；最终缺失、非法、不完整和重复集合均为空。
3. **字段合法性**：OHLC 为正且高低关系合法，volume、amount 为正，`amount / volume` 落在 low～high；`prev_close`、`ma20` 为正。合法 OHLCV 仍不等于真实可成交保证。
4. **预筛全集勾稽**：`预筛全集 = 板块允许池 + blocked + unavailable`，三组不重叠，且快照候选与允许池完全一致。快照和预筛的 `prev_close／ma20／board` 必须逐只相等。
5. **range 证明**：日期、morning、`requested_date` 和 `forming_bar_removed=True` 全部一致，防止把形成中的棒或另一交易日数据混入。
6. **完整合格池勾稽**：用快照全候选重新调用生产同一个 `decision.evaluate`，不是从 `decision.stocks` 反推候选。逐项核对 `pool_n`、`n_tradable`、`n_failures`、gates、reason counts、`rejected_gap`、完整 `reason=ok` 池、`picks` 顺序和 `gap_capped`。

只有全部通过，才标记 `entry_snapshot_ready/open_censored`。这只证明入场输入可重算，不代表该日交易已经闭合。

### schema 1 的兼容边界

旧快照可以审计，但缺 `board_gate` 时只能做旧集合相等检查；缺历史 `top_n／gap_cap` 时必须返回 `not_run/insufficient_data`。不得事后推定旧日板块过滤已放行，也不得拿当前默认参数补齐历史。

## 三、真实留痕审计结果

运行命令：

```bash
python scripts/experiment/gap_pit1_readiness_20261217.py --dates 2026-12-15 2026-12-17
```

默认省略 `--dates` 时扫描 `t_io/validation/gate_samples` 的全部日期。输入按原文件只读，记录字节数与 SHA256；输出仅写入 `t_io/validation/gap_pit1_readiness_20261217/`。

| 日期 | 快照 | 分钟覆盖 | 预筛勾稽 | range | 决策重算 | 最终状态 |
|---|---:|---|---|---|---|---|
| 2026-12-15 | schema 1 | 172／172，通过 | 失败 | 通过 | 缺历史决策参数 | `not_run/insufficient_data` |
| 2026-12-17 | schema 1 | 203／203，通过 | 通过 | 通过 | 缺历史决策参数 | `not_run/insufficient_data` |

- 2026-12-15 的预筛全集为 192，快照为 172，差的 20 只为 688 候选。当日 `SHSE.000688=uni_down` 与科创板过滤一致，但 schema 1 没有保存逐只 `board_gate`，不能事后把板块状态当作完整排除证明。
- 2026-12-17 的覆盖、预筛集合和 range 均通过，仅缺历史 `top_n／gap_cap`，仍不得放行。
- 两日都是 development；真正独立样本仍从 **2026-12-18** 起累计。本次独立入场通过 0 日，构造闭合往返 0 笔。

这些结果是否定旧证据的完整性，不是新 schema 2 取数失败，更不是 gap 升序或降序的收益结论。

## 四、使用方式与研究边界

- 每日研究复核：运行上述 readiness 脚本，先看 `decision.md`，再按 `days.csv` 和 `summary.json` 定位失败集合。
- 交易留痕：`execution/auto/oversold_gap_confirm/hooks.py` 的 `_persist_gate_sample` 持续生成 schema 2；审计脚本不会主动补行情。
- 后续新增交易日只要数据链完整，可自然积累独立入场样本；未通过日必须保留失败原因，不能删除或择优。

后续闭合数据链与组合权益工具见 `2026-12-17_OSC_GAP-PIT-1_闭合数据链与组合权益.md`。该工具已覆盖 D+1 E1、后续 5 分钟／14:50、T+1、费用、开放删失，以及两臂逐日现金＋全部持仓市值；仍然只标记 readiness，不计算两臂收益。

目前仍未完成：

1. 新 schema 2 独立快照与真实闭合样本积累；
2. 公司行动核查；无法验证时只能标 `unavailable`；
3. 独立至少 20 个入场日、两臂各 40 笔闭合及预注册统计闸门。

生产 `execution/auto/oversold_gap_confirm/decision.py` 继续保持 gap 降序，未新增 `min_gap`，未授权 paper 或实盘变更。

## 五、验证

- 89 项交易决策、快照、数据链和研究回归全部通过；
- 快速静态守卫与基线外新增失败检查按仓库流程执行；
- 相关测试：`tests/phase3/test_osc_gap_pit1.py`、`test_osc_gate_sample.py`、`test_osc_buy_data_chain.py`。
