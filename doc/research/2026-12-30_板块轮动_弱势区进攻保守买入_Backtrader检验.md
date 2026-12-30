# 板块轮动 · 弱势区（comp<40）进攻侧「保守姿态买入」Backtrader 检验（2026-12-30）

> **落地状态（2026-12-30 owner 拍板）**：已接入生产 **v1.13**（`strategies/sector_rotation_ma5.py` / `execution/auto/gm_main_sector_rotation.py`），2026-12-31 起执行——弱势区 comp<40 在保留核心33 防御 1槽×20% 的同时，新增 `weak_offense` 进攻保守仓：仅 `relaxed_only=True`（平稳区放宽）+ `mkt_ret1>0` 信号，每日最多 1 只、单独 1 槽×5%、破 MA5 或 comp≥40 次日开盘清仓。开关 `StrategyConfig.weak_offense_enabled`，回退设 False 即可。

> **结论（先看）**
> 1. **不能简单放开现有严格进攻信号**：comp<40 的严格 R2 信号 112 笔、单笔均益 **−2.33%**、中位 −3.87%、胜率 24.1%（t=−3.43），2024 与 2026 都为负；Backtrader 里给 1 槽×20% 会把 3 年总收益从 **+159.63% 打到 +116.25%**（10% 也降到 +131.82%），不建议。
> 2. **若一定要在弱势区参与进攻，只能用「仅情绪未过」的平稳区放宽信号（UI 绿色行 relaxed_only，且 mkt_ret1>0）+ 最多 1 只/日 + 单独小预算 + comp≥40 次日开盘清仓**：严格 R2 信号全亏损，放宽信号靠少数右尾（如 603628 +75.8%、688682 +47.0%）才略有正贡献。
> 3. **最接近「不影响收益」的是 1 槽 × 5%（单票占总资金 5%，单独预算）**：默认执行口径 3 年 **+165.90%** vs 基线 **+159.63%**（+6.27pp）、Sharpe **1.334** vs 1.299、最大回撤 −23.68% vs −23.17%（略深 0.5pp）；但**分年不占优**：2024 −1.40pp、2026 −1.98pp，增益来自 2023/2025。10% 与 20% 总收益更高（+162.71% / +175.79%），但 2026 分别低 9.34pp / 13.01pp，且更依赖 2023/2025 右尾。
> 4. **实现上有一个必须同时处理的问题**：弱区仓位若占用现金，情绪恢复日（comp≥40）主策略要买 5 槽时会因「卖出款未计入可用现金」少买/买小（本研究里默认执行口径下 600641、688248 等主策略大赢家被挤掉）。生产若要接入 weak_offense，必须保证卖出回款/刷新现金后主策略仍能正常占满 5 槽，否则会显著伤主策略收益。
> 5. **建议**：若 owner 要「不是完全不买」，先按 **1 槽×5%、只买绿色行（relaxed_only + mkt_ok）、1 只/日、comp≥40 次日清仓** 做**预注册前向影子**（记录信号与收益、不直接下单），观察 30+ 笔/季度后再决定是否上生产；不建议直接把 10%/20% 或严格 R2 放开。

## 1. 测试口径

- 策略基线：**v1.12 生产结构**（Top5 `s_breakout2`、情绪分区放宽、强区 strong_weak40 0.4/0.4、弱势区暂停主策略 + 避风港核心33 `lowvol20` 防御子策略 1 槽×20%、5 槽×20%、单板块上限 4）。
- 信号日历：`sector_rotation_gm_backtest_prepare_20261227.py` 生成 v1.12 主策略日历 → `sector_rotation_defensive_weak_prepare_20261227.py --variant core33 --rank-rule lowvol20` 合并弱势防御；再用 `sector_rotation_weak_offense_prepare_20261230.py` 叠加弱势进攻候选（`strategy=weak_offense`）。
- 区间：**2023-10-11 ~ 2026-12-22**（comp 数据自 2023-10 起；778 个交易日）；初始 50 万；Backtrader 1.9.78.123；佣金 0.0005954、滑点 0.0001、限价保护 2%、不足半槽不碎仓；T 收盘挂单 → T+1 开盘成交。
- 弱势进攻候选类别：
  - **strict**：与现行严格 R2 完全相同（launch≥5日&dd60≤−15%、ret1≥8%、非龙头、pct60/20≥0.4、b_ret1≥2%）。
  - **relaxed**：UI 绿色行口径——按平稳区放宽（launch≥2日&dd60≤−10%、pct60/20≥0.2/0.2），且满足 `mkt_ret1>0`，并排除 strict 已命中者。
  - 排序同生产：`板块名次 → core(pct60/20≥0.4) 优先 → 当日涨幅 → 代码`，每日最多取 1 只。
  - 退出：收盘破 MA5 → 次日开盘卖（同主策略）；另加 **comp≥40 → 次日开盘清仓**（同防御恢复退出）；防御 core33 保持不变。
- Backtrader 研究脚本新增 `--weak-offense-max-pos / --weak-offense-slot-pct`：weak_offense 单独预算（与主策略/防御槽位隔离），并在 `--recover-exit` 下同防御一起按 comp≥40 清仓。结果在 `reports/sector_rotation_weak_offense_20261230/variant_summary.csv`。

## 2. 事件层：弱势区严格 signal 是负期望，放宽信号靠右尾

概念口径（`events_concept`，2023-10~2026-12，`y_ma5_rt` = 按破 MA5 次日卖出的费前往返收益）：

| 信号类 | n | 均值 | 中位 | 胜率 |
|---|---:|---:|---:|---:|
| strict R2 · comp<40 | 112 | **−2.33%** | −3.87% | 24.1% |
| relaxed（平稳放宽+mkt_up，排除 strict） | 211 | −0.68% | −3.02% | 28.4% |
| relaxed · 每日 Top1（本研究） | 48 | +2.48% | −1.36% | 37.5% |
| relaxed · 每日 Top1 · core_only | 25 | −0.09% | −2.83% | 32.0% |

strict 分年：2024 −1.31%（n=37）、2025 +3.24%（n=6）、2026 −3.43%（n=68）；所有简单保守过滤（低波动 vol20≤4.5、市场广度 mkt_pct5≥20、大盘反弹 mkt_ret1≥3、深蹲 below≥10、情绪回升 comp>MA3 等）都无法把均值稳定翻正（详见复现脚本参数）。relaxed Top1 的 +2.48% 均值主要来自 2023-12 的 603628（+75.8%）与 2025-11 的 688682（+47.0%），中位数仍为 −1.36%——属于右尾依赖，不是稳定 alpha。

## 3. Backtrader 组合结果（2023-10-11 ~ 2026-12-22，50 万）

默认执行（与既有 12-27/12-29 报告同口径：买入计划不预支同日卖出回款）：

| 方案 | 期末权益 | 3年收益 | CAGR | 最大回撤 | Sharpe | 胜率 | 成交 | 空仓日 | 2023 | 2024 | 2025 | 2026 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **基线 v1.12 + core33 防御（生产）** | **1,298,131** | **+159.63%** | 34.76% | **−23.17%** | 1.299 | 47.0% | 564 | 22.2% | 2.29 | 27.22 | 28.61 | 55.12 |
| **relaxed Top1 · 1槽×5%** | **1,329,475** | **+165.90%** | **35.77%** | **−23.68%** | **1.334** | 46.1% | 641 | 22.5% | 6.03 | 25.82 | 30.15 | 53.14 |
| relaxed Top1 · 1槽×10% | 1,313,534 | +162.71% | 35.26% | −23.88% | 1.316 | 45.7% | 647 | 22.5% | 9.76 | 24.89 | 31.46 | 45.78 |
| relaxed Top1 · 1槽×20% | 1,378,954 | +175.79% | 37.33% | −23.90% | 1.360 | 45.3% | 639 | 22.5% | 17.41 | 23.57 | 33.76 | 42.11 |
| relaxed core Top1 · 1槽×10% | 1,271,918 | +154.38% | 33.91% | −22.79% | 1.278 | 46.2% | 605 | 22.5% | 2.25 | 29.15 | 26.66 | 52.08 |
| strict Top1 · 1槽×10% | 1,159,089 | +131.82% | 30.07% | −24.12% | 1.170 | 46.3% | 617 | 22.5% | 2.49 | 22.61 | 28.20 | 43.89 |
| strict Top1 · 1槽×20% | 1,081,264 | +116.25% | 27.28% | −24.79% | 1.079 | 45.6% | 613 | 22.5% | 2.70 | 19.98 | 27.00 | 38.20 |

> 同口径敏感性（`--use-sale-proceeds`，把同日卖出回款计入买单可用现金）：基线 +149.35%，relaxed Top1 1槽×5% 为 +158.63%（+9.28pp vs 同口径基线）、1槽×10% +164.68%、1槽×20% +179.32%（但最大回撤 −26.62% > 基线 −25.08%）。方向与默认执行一致，结论不依赖执行口径。

**关键观察**
- **strict 放开的伤害来自信号本身 + 现金挤占**：1槽×20% 三年少赚约 41pp；即使 10% 也少赚约 28pp。弱区严格信号整体负期望，不该按原规则放开。
- **relaxed 的关键是右尾**：总收益提升集中在 2023/2025 的少数单（603628、688682 等）；2024 与 2026 都是负贡献，尤其 20% 档 2026 从 +55.12% 降到 +42.11%。如果要求「每一年都不影响收益」，没有找到满足的方案。
- **5% 小预算最接近中性**：默认口径总收益 +6.27pp、Sharpe +0.035，但 2024/2026 仍略低 1.4~2.0pp；优点是暴露极小、对主策略路径干扰最小。
- **现金挤占证据**：默认执行下，弱区仓位持有到 comp 恢复日时与主策略同开盘买入/卖出；由于主策略买单计划未把当日卖出回款计入可用现金，5 槽买不满/买小，导致基线里的 600641、688248 等主策略大赢家被漏掉。若上生产，必须在执行层把卖出回款/卖后刷新现金纳入主策略槽位预算（或让 weak_offense 使用独立资金并在恢复日先卖后买），否则还会额外伤主策略。

## 4. 建议的「保守姿态」参数（若决定参与）

- 弱势区 comp<40 维持核心33 防御 **1槽×20%** 不变。
- 新增弱区进攻（仅 shadow 或小预算）：
  - **信号**：`sentiment_blocked_signals` 中 `relaxed_only=True` 且 `mkt_ret1 > 0` 的平稳区放宽信号（绿色行）；**不要**用 strict R2 信号；
  - **排序/数量**：生产排序 `(board_rank, core优先, ret1降序, code)`，每日最多 1 只；
  - **仓位**：单独预算 **1槽×5%**（最保守，近中性）；如接受回撤略深可用 10%，不建议 20%；
  - **退出**：收盘破 MA5 次日开盘卖；**comp≥40 次日开盘清仓**（情绪恢复即交还主策略）；防御仍忽略破 MA5 直到 comp≥40；
  - **执行**：卖出回款/刷新账户现金后再给主策略 5 槽分配（否则挤占主策略槽位）；单独记账/budget 隔离。
- 建议先以**前向影子**运行（只记录 weak_offense 每日信号、假设成交价与收益，不下单）30+ 笔/季度，确认不复现 2026 拖累后再上生产。

## 5. 复现

```bash
# 1) v1.12 主策略日历
python scripts/experiment/sector_rotation_gm_backtest_prepare_20261227.py \
  .agent_tmp/srot_weak_offense_20261230/schedule_main_v112.json
# 2) 合并 core33 lowvol20 防御
python scripts/experiment/sector_rotation_defensive_weak_prepare_20261227.py \
  --variant core33 --rank-rule lowvol20 \
  --base-schedule .agent_tmp/srot_weak_offense_20261230/schedule_main_v112.json \
  --out .agent_tmp/srot_weak_offense_20261230/schedule_base_v112_core33.json \
  --start 2023-10-11 --end 2026-12-22
# 3) 生成弱区进攻变体日历（strict/relaxed/过滤）
python scripts/experiment/sector_rotation_weak_offense_prepare_20261230.py \
  --base-schedule .agent_tmp/srot_weak_offense_20261230/schedule_base_v112_core33.json \
  --out-dir .agent_tmp/srot_weak_offense_20261230
# 4) Backtrader 示例：基线 / relaxed Top1 1槽×5%
python scripts/experiment/sector_rotation_backtrader_20261227.py \
  --start 2023-10-11 --end 2026-12-22 \
  --schedule .agent_tmp/srot_weak_offense_20261230/base.json \
  --recover-exit --ignore-defense-ma5-exit --defense-max-pos 1 --defense-slot-pct 0.20 \
  --max-per-board 4 --out-dir .agent_tmp/srot_weak_offense_20261230/bt_base
python scripts/experiment/sector_rotation_backtrader_20261227.py \
  --start 2023-10-11 --end 2026-12-22 \
  --schedule .agent_tmp/srot_weak_offense_20261230/relaxed_top1.json \
  --recover-exit --ignore-defense-ma5-exit --defense-max-pos 1 --defense-slot-pct 0.20 \
  --weak-offense-max-pos 1 --weak-offense-slot-pct 0.05 \
  --max-per-board 4 --out-dir .agent_tmp/srot_weak_offense_20261230/bt_relaxed_top1_b05_rec
```

产物：`reports/sector_rotation_weak_offense_20261230/variant_summary.csv`（全部变体/执行口径/分年收益）；逐日/逐笔明细（`fills.csv`、`closed_trades.csv`、`orders.csv`、`daily_equity.csv`、`result.json`）在 `.agent_tmp/srot_weak_offense_20261230/`（临时目录，已清理，可按上述命令重跑生成）。**本次未改生产策略代码与生产参数**；研究脚本 `sector_rotation_backtrader_20261227.py` 仅新增 weak_offense 研究参数，默认行为不变。
