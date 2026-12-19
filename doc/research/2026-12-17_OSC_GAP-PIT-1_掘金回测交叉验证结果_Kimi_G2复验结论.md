# OSC_GAP-PIT-1 掘金回测交叉验证——Kimi 第二轮 G2 复验结论

- 复验日期：2026-12-17
- 复验对象：`doc/research/2026-12-17_OSC_GAP-PIT-1_掘金回测交叉验证结果.md` 修正版
- 前序反馈：`doc/research/2026-12-17_OSC_GAP-PIT-1_掘金回测交叉验证结果_Kimi_G2验收反馈.md`
- 工程判定：**`accept_g2_engineering`**
- 研究判定：**继续 `BLOCKED_DATA`**
- 生产判定：**不修改生产排序、选股、卖点或账本，不授权收益晋级或实盘放行**

---

## 一、最终判词

上一轮 G2-01～G2-07 的实现、比较器、测试与报告问题均已得到实质性修复。Kimi 核对了当前代码哈希、关键实现、新增测试、真实 GM 新运行目录和比较产物，并独立复跑回归；本轮没有发现需要继续退回的 P0／P1 工程实现问题。

因此，本次可以接受为：

> **掘金适配与交叉验证工程实现通过第二轮 G2；研究绩效仍为 `BLOCKED_DATA`，等待合格独立样本。**

这不表示 GAP-PIT-1 已证明有效，也不表示已证伪；只表示当前用于后续交叉验证的工程通道已达到本轮验收要求。

---

## 二、代码身份与生产边界核验

当前文件 SHA256 与修正版报告 §0.2／§1.1 完全一致：

| 文件 | 当前 SHA256 | 核验 |
|---|---|---|
| `core/osc_gap_pit1_gm_adapter.py` | `432aebcfa23fd9393564b3b1a037edff1b452bcfec45496354c38812d4d70d42` | 一致 |
| `execution/auto/gap_pit1_gm_backtest.py` | `7099ea3b103edca062e723dffe5d0d98a5d18d9876f94019dc50c851bd8c6b5e` | 一致 |
| `scripts/experiment/gap_pit1_gm_crosscheck_20261217.py` | `d1a312521ada5e4149473825e233a9c703e569a03da10d9cb6769b8e8f7050ab` | 一致 |
| `execution/auto/oversold_gap_confirm/decision.py` | `b108de7491659c350346625acb0c9c0a04a97c6abd1861834c85615566be226e` | 生产决策哈希未变 |

抽查 `gm_g2_final_smoke_20261217_asc`、`gm_g2_final_pop_asc`、`gm_g2_final_hold_asc` 的 `summary.json`，其 `source_file_hashes` 与上述当前代码一致，真实产物确由修正版代码生成。

---

## 三、七项问题逐条复验

| 项目 | 复验结果 | 核验依据 |
|---|---|---|
| G2-01 E1 仅限 D+1 | **通过** | `_on_clock()` 在 10:00 先要求 `days_held == 1`；新增测试覆盖 D+1 不 pop、D+2 高点不得触发 E1、D+2 14:50 规则仍执行；真实 pop／hold 新目录仅在 2026-12-14 出现 D+1 E1 事件。 |
| G2-02 完整合格池核对 | **通过** | 主脚本写入完整 `qualified_codes` 与 `reference_bars`；运行时逐只获取 GM 棒并由 `check_qualified_entry_bars()` 比较；非入选票缺棒／不一致会阻断且不下单；测试包含全集一致对照路径。 |
| G2-03 精确 10:00 EOB | **通过** | `select_exact_entry_bar()` 校验目标日期、10:00、有效 EOB、必需 OHLCVA 和棒合法性；`_fetch_native_1800s()` 只接受通过校验的棒；错误前日、09:30、空 eob 均有拒绝测试。 |
| G2-04 权益 residual 归因 | **通过** | 比较器已拆解成交价、数量、标准化费用、持仓数量和 EOD 影响；`residual=total_diff-explained_diff`；超容差才记 `unexplained`，`explained` 由类别计算；订单无成交无原因保持未知。 |
| G2-05 历史缺数阻断 | **通过** | evaluated 集合仅在审计 complete 后更新；历史缺数进入 `data_insufficient_dates/reasons` 和 errors；整日 finalize 有 14:50 兜底；summary 对数据不足强制 `not_run/insufficient_data`。 |
| G2-06 覆盖范围矛盾 | **通过** | 新增覆盖矩阵，明确单日 smoke、多日 engineering、fake GM／单测的不同证据；旧矛盾句已删除。 |
| G2-07 工程池边界 | **通过** | 报告明确工程池只验证适配器、委托、账本和部分退出执行，不证明生产完整选股链路；正式研究仍读取 audited qualified pool。 |

---

## 四、真实 GM 产物复核

### 4.1 单日 engineering smoke

`gm_g2_final_smoke_20261217_asc/summary.json` 实际显示：

- `sample_role=engineering_only`；
- `status=completed_engineering_only`；
- 2 笔订单、2 笔成交、2 笔开放持仓；
- 1 行权益且为 complete；
- `execution_unknown=false`、`errors=[]`。

其 `equity_daily.csv` 实际显示：

- 标准化权益 `404385.1227206921`；
- GM 原生现金 `202044.63319950103`；
- GM 原生市值 `202300.0`；
- `native_account_nav_raw=399940.63120059966`；
- `native_equity=404344.633199501`。

因此修正版 §0.7 的原生权益字段桥接与真实产物一致，原生／标准化费用差可以解释两者差异。

### 4.2 多日 pop 工程复跑

`gm_g2_final_pop_asc` 与 `gm_g2_final_pop_desc` 均有真实 D+1 E1 pop 和原生卖出成交。以 asc 为例：

- 300829、002580 在 2026-12-14 触发 `pop_sell`；
- 两笔卖出委托及成交均落盘；
- 后续日期没有重复 E1 事件；
- 12-11 本地 EOD 未验证，summary 正确保持 `data_blocked=true`、`status=not_run/insufficient_data`，没有伪装成完整绩效样本。

### 4.3 多日 hold／到期工程复跑

`gm_g2_final_hold_asc` 与 `gm_g2_final_hold_desc` 实际显示：

- E1 仅在 2026-12-14（D+1）评估，结果为 hold；
- 2026-12-16 14:50 触发 `horizon_expired` 并产生原生卖出成交；
- 没有 D+2／D+3 E1 事件；
- 历史 EOD 未验证的日期权益为 NA，最终 summary 为 `not_run/insufficient_data`。

这些产物同时验证了 G2-01 和 G2-05 的真实执行效果。

### 4.4 研究比较

`comparison_g2_2026-12-17/comparison_summary.json` 实际为：

- `comparison_conclusion=BLOCKED_DATA`；
- `status=not_run/insufficient_data`；
- 阻断原因包括 `missing_historical_decision_params`、`execution_params_not_mapping`；
- 两臂均为 `not_run/insufficient_data`；
- `unexplained_count=0` 仅因未形成比较样本。

研究状态没有被工程 smoke 或多日 engineering 结果替代，处理正确。

---

## 五、Kimi 独立回归结果

已实际执行：

```bash
python -m unittest tests.phase3.test_osc_gap_pit1 tests.phase3.test_osc_gap_pit1_close tests.phase3.test_osc_gap_pit1_gm_adapter -v
python scripts/run_regression.py --fast
```

结果：

- **61 项定向测试全部通过**；
- **83 项快速守卫全部通过**；
- 基线外新增失败为 **0**。

本轮通过不再只是沿用 DeepSeek 的报告声明，已由 Kimi 独立复跑确认。

---

## 六、非阻断文档修正建议

修正版 §5.1 保留的旧 v3 历史描述仍把 `399940.6312／399940.7998` 称为“GM 原生权益”，而新 §0.7 和真实 CSV 已明确该数值属于 `native_account_nav_raw`，真正的 `native_equity` 是 available＋market_value。

建议后续整理报告时将 §5.1 明确标为“旧 v3 原始字段口径／历史现场”，或把字段名改为 `native_account_nav_raw`，避免读者与修正版 §0.7 混淆。此问题不影响本轮代码、测试和新产物结论，**不构成再次退回理由**。

---

## 七、通过范围与下一步闸门

本次通过仅覆盖：

- 掘金适配器、委托回报、费用与账本；
- D+1 E1、T+1、14:50 到期等已验证执行语义；
- 完整合格池输入审计与精确入场棒；
- 数据不足 fail-closed；
- 离线／fake GM 权益 residual 比较器。

本次没有证明：

- GAP-PIT-1 的收益优势；
- 生产完整 `signal_ok` 选股链路已在掘金复现；
- 真实研究样本的两臂决策、成交、退出和权益已对齐；
- sl5_deep、拒单、部分成交等场景已有真实 GM 覆盖；
- 可以修改生产排序／卖点或放行实盘。

下一步应保持当前代码和预注册口径，自 **2026-12-18** 起对自然形成的合格 schema 2 快照运行同一研究与比较流程。只有合格池、历史参数、精确输入棒、交易退出和逐日权益完整落库后，才进入研究绩效裁决；若数据仍不完整，继续 `BLOCKED_DATA`，不得用 engineering 样本补齐。
