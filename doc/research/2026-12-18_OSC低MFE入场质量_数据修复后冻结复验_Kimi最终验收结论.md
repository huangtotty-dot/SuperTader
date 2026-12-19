# 2026-12-18 OSC 低 MFE 入场质量：数据修复后冻结复验 Kimi 最终验收结论

> 验收对象：`doc/research/2026-12-18_OSC低MFE入场质量_数据修复后冻结复验.md`（2026-12-18 02:17 返修版）  
> 前次结论：`RETURN_FOR_FIX`，原因是 B 的基线与延迟臂跨数据源。  
> 本次独立产物：`t_io/validation/osc_entry_quality_discovery_20261218_repaired_kimi_final_acceptance/`  
> 独立验收脚本：`scripts/experiment/verify_osc_entry_quality_repaired_final_acceptance.py`

## 一、最终裁决

**`ACCEPT_REPAIRED_RESEARCH_DISPOSITION`：接受返修后的历史研究结论，本轮以“无稳定入场因子、延迟确认判负、D 不启动、无提名”收口。**

上一轮的 B 跨源关键问题已经消除，overlay 哈希和 D 状态两项披露也已修正。独立复算 **71 项检查，关键失败 0**。

本裁决只接受研究口径和负向结论：

- `formal_challenger_authorized=false`；
- `production_change_authorized=false`；
- 不授权新生产规则、模拟盘新规则或实盘；
- 不将历史复验包装成独立前向或未见样本外。

## 二、上一轮退回项的复核

### 1. B 已改为同源对照：通过

新版官方 cohort 基线与独立统一 overlay 基线逐日一致，延迟臂也使用同一 overlay；两个 variant 均声明并实际满足 `baseline_mode=uniform_overlay`、`both_arms_same_source=true`。

独立重算的 13 个配对日、38 笔原入选、14 笔确认、24 笔跳过与报告一致。旧 hist005 结果仅保留作差异诊断，不再作为新版规则收益差的基线。

| 指标 | 10:30 主臂 | 10:15 敏感性 |
|---|---:|---:|
| 费后均值差 | −0.1668% | −0.1376% |
| 费后中位差 | −1.0981% | −1.0981% |
| paired t | −0.1431 | −0.1258 |
| 另加 10bp/侧 | −0.0763% | −0.0470% |
| 另加 20bp/侧 | +0.0143% | +0.0436% |
| 最差单日差 | −7.9711% | −7.9711% |
| 去最大正贡献日后 | −0.9825% | −0.7179% |

报告已正确披露 20bp 情景略微转正，同时没有利用这一微小均值宣称改善。费后均值、中位、去最大贡献、最差尾部、时间块和 pop 右尾仍不支持当前定义，故接受 B 为 `DISCOVERY_NEGATIVE`，不提名、不继续扫窗口或调参。

### 2. overlay 哈希披露：通过

`input_manifest.json` 已写入：

`minute_overlay_manifest_sha256 = 0bbf474c49580383a4341b1dba409121c6b529878939ef2dca72c7fcc172416c`

并与 `summary.input_hashes`、修复审计及实际文件一致。返修后脚本哈希 `56e9e677abb5c0bddd0621019e4a273b0ed99dccd2b40d0a69453eebb984bd8b` 也一致。

### 3. D 状态语义：通过

D 已改为 `NOT_STARTED_NO_FORMAL_STABLE_AC_FACTOR`。严格 PIT 完整日已达 23 日，未启动的直接原因是 A／C 没有正式稳定因子，而不是分钟数据门槛未过。C 的前一 EOD 板块特征继续单独保留 `BLOCKED_DATA`，口径正确。

## 三、核心结果独立复算

- 修复 overlay：922 个文件，来源、事件时间、覆盖和实际行数完整，独立完整性问题 0。
- 统一研究序列：3,249,537 行、66,322 个代码·日。
- 候选：1,173 条；标签完整日 24，严格 PIT 完整日 23，严格主样本 513 条。
- 闭合路径：1,145 条，独立退出与费用复算不一致数 0。
- A 与 C 同日特征：10 个因子均未通过冻结稳定筛选，接受 `DISCOVERY_NEGATIVE`。
- `range_position_30m`：严格主样本 512 条／17 个有效分组日，低 MFE 改善中位 0、方向胜率 29.4%、正方向块 0、去最大日 0，不作为否决器或新阈值依据。
- `nominations=[]`，没有隐藏提名或生产授权。

接受统一 Tushare overlay 作为本轮内部一致的研究序列，不等于生产缓存已经修复，也不授权将 overlay 回写生产。

## 四、测试实跑

Kimi 本轮独立实跑：

- `python -W error::ResourceWarning -m unittest tests.phase3.test_osc_entry_quality_discovery -v`：**23 项全部通过，无 ResourceWarning**。
- `python scripts/run_regression.py --fast`：**83 项，失败／错误 0，基线外新增 0，守卫层全绿**。
- 独立最终验收：**71 项检查全部通过，关键失败 0**。

测试通过证明实现及返修满足断言，不把负收益规则转化为可上线规则。

## 五、最终处置

1. 关闭本轮已评价的 A、B 与 C 同日入场质量线索，不继续调参或挑选相对好看的因子上线。
2. C 前一 EOD 板块特征仍是数据阻塞，不伪造负向或正向结论；没有可追溯逐日 PIT 历史前不启动。
3. D 不启动，本轮无正式 challenger。
4. 后续研究资源转到新的预注册任务，不在本报告上继续挖掘。
5. 前次退回报告与本次最终验收证据均保留，历史修改留痕不覆盖。

**最终结论：返修验收通过，研究按无提名收口；不等于生产放行，也不等于实盘放行。**
