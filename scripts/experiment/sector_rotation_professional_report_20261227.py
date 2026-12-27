# -*- coding: utf-8 -*-
"""装配板块轮动近三年回测的 Markdown、图表与可审计 Excel。"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.formatting.rule import CellIsRule, ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

BASE = Path(__file__).resolve().parents[2]
WORK = BASE / "t_io" / "validation" / "sector_rotation_professional_20261227"
OUT = BASE / "reports" / "sector_rotation_3y_20261227"
ASSETS = OUT / "assets"
REPORT = OUT / "板块轮动策略_近三年专业回测_20231222_20261222.md"
WORKBOOK = OUT / "板块轮动策略_近三年专业回测_20231222_20261222.xlsx"
NAVY = "17324D"
BLUE = "2F6BFF"
RED = "C00000"
GREEN = "008000"
GREY = "667085"
LIGHT = "EEF2F7"
WHITE = "FFFFFF"

S = json.loads((WORK / "summary.json").read_text(encoding="utf-8"))
SCHEDULE_META = json.loads((WORK / "schedule.json").read_text(encoding="utf-8"))["meta"]
D = pd.read_csv(WORK / "daily.csv", parse_dates=["date"])
T = pd.read_csv(WORK / "trades.csv")
Y = pd.read_csv(WORK / "yearly_returns.csv")
M = pd.read_csv(WORK / "monthly_returns.csv")
SC = pd.read_csv(WORK / "scenario_metrics.csv")
EX = pd.read_csv(WORK / "exclusions.csv")
OP = pd.read_csv(WORK / "open_positions.csv")
BIAS = pd.read_csv(WORK / "bias_checks.csv")
B = S["baseline"]
BM = S["benchmark_equal_weight_all_a"]
B20 = S["benchmark_20pct_equal_weight_80pct_cash"]
AUD = S["audit"]


def f(x, n=2):
    return f"{float(x):,.{n}f}"


def pct(x, n=2, signed=False):
    return f"{float(x):+.{n}f}%" if signed else f"{float(x):.{n}f}%"


def pnum(v):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)


def make_charts():
    ASSETS.mkdir(parents=True, exist_ok=True)
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150
    colors = {"strategy": "#17324D", "benchmark": "#D97706", "20pct": "#6B7280"}

    fig, ax = plt.subplots(figsize=(10.5, 4.8))
    ax.plot(D.date, D.strategy_nav / 500000 * 100, label="策略 Strategy", color=colors["strategy"], lw=2)
    ax.plot(D.date, D.benchmark_nav / 500000 * 100, label="全A等权 Equal-weight All-A", color=colors["benchmark"], lw=1.4)
    ax.plot(D.date, D.benchmark_20pct_nav / 500000 * 100, label="20%全A+80%现金", color=colors["20pct"], lw=1.2)
    ax.axhline(100, color="#98A2B3", lw=.7)
    ax.set_title("净值曲线 / Equity Curves（起点=100）", loc="left", weight="bold")
    ax.set_ylabel("净值 / NAV")
    ax.grid(axis="y", alpha=.2)
    ax.legend(frameon=False, ncol=3, loc="upper left")
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(ASSETS / "equity_curves.png", bbox_inches="tight")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10.5, 4.2))
    strat_dd = D.strategy_drawdown_pct.to_numpy(dtype=float)
    bench_nav = D.benchmark_nav.to_numpy(dtype=float)
    bench_dd = (bench_nav / np.maximum.accumulate(np.r_[500000.0, bench_nav])[-len(bench_nav):] - 1.0) * 100.0
    ax.fill_between(D.date, strat_dd, 0, color=colors["strategy"], alpha=.25, label="策略 Strategy")
    ax.plot(D.date, bench_dd, color=colors["benchmark"], lw=1.1, label="全A等权 All-A")
    ax.set_title("回撤 / Drawdown", loc="left", weight="bold")
    ax.set_ylabel("回撤 / Drawdown (%)")
    ax.grid(axis="y", alpha=.2)
    ax.legend(frameon=False)
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(ASSETS / "drawdown.png", bbox_inches="tight")
    plt.close(fig)

    yy = Y[Y.period.astype(str).isin(["2024", "2025", "2026"])]
    fig, ax = plt.subplots(figsize=(9.5, 4.5))
    x = np.arange(len(yy)); w = .24
    ax.bar(x - w, yy.strategy_return_pct, w, label="策略", color=colors["strategy"])
    ax.bar(x, yy.benchmark_return_pct, w, label="全A等权", color=colors["benchmark"])
    ax.bar(x + w, yy.benchmark_20pct_return_pct, w, label="20%全A+80%现金", color=colors["20pct"])
    ax.axhline(0, color="#667085", lw=.8)
    ax.set_xticks(x, yy.period.astype(str))
    ax.set_ylabel("年度收益 / Annual return (%)")
    ax.set_title("分年度收益 / Calendar-year Returns", loc="left", weight="bold")
    ax.grid(axis="y", alpha=.2)
    ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(ASSETS / "yearly_returns.png", bbox_inches="tight")
    plt.close(fig)

    labels = {
        "baseline": "基准10bp", "zero_cost_diagnostic": "零成本诊断", "cost_5bp": "5bp",
        "cost_20bp": "20bp压力", "intraday_exit": "盘中离场近似", "delayed_one_session": "延迟1日",
        "liquidity_50m": "成交额≥5000万",
    }
    ss = SC.copy(); ss["short"] = ss.scenario.map(labels)
    fig, ax = plt.subplots(figsize=(10.5, 4.7))
    bars = ax.bar(ss.short, ss.total_return_pct, color=["#17324D" if x == "baseline" else "#7A9CC6" for x in ss.scenario])
    ax.axhline(0, color="#667085", lw=.8)
    ax.set_ylabel("三年总收益 / Total return (%)")
    ax.set_title("情景与稳健性 / Scenario Sensitivity", loc="left", weight="bold")
    ax.tick_params(axis="x", rotation=25)
    ax.grid(axis="y", alpha=.2)
    ax.bar_label(bars, fmt="%.1f", padding=2, fontsize=8)
    fig.tight_layout()
    fig.savefig(ASSETS / "scenario_returns.png", bbox_inches="tight")
    plt.close(fig)


def make_markdown():
    cost0 = SC.loc[SC.scenario == "zero_cost_diagnostic"].iloc[0]
    cost20 = SC.loc[SC.scenario == "cost_20bp"].iloc[0]
    intra = SC.loc[SC.scenario == "intraday_exit"].iloc[0]
    delay = SC.loc[SC.scenario == "delayed_one_session"].iloc[0]
    liq = SC.loc[SC.scenario == "liquidity_50m"].iloc[0]
    y24, y25, y26 = [Y[Y.period.astype(str) == str(y)].iloc[0] for y in (2024, 2025, 2026)]
    top = T.nlargest(5, "net_pnl")
    top_rows = "\n".join(
        f"| {str(r.code).zfill(6)} | {r.board} | {r.signal_date} | {r.entry_date} | {r.exit_date} | {pct(r.net_return_pct, signed=True)} | {f(r.net_pnl)} |"
        for r in top.itertuples())
    scenario_rows = []
    for name, label in [("zero_cost_diagnostic", "零成本诊断（非可交易结果）"), ("cost_5bp", "单边 5 bp"),
                        ("baseline", "基准：单边 10 bp"), ("cost_20bp", "压力：单边 20 bp"),
                        ("intraday_exit", "盘中破 MA5 日线近似"), ("delayed_one_session", "入场延迟一个交易日"),
                        ("liquidity_50m", "执行日成交额 ≥ 5,000 万元")]:
        r = SC[SC.scenario == name].iloc[0]
        scenario_rows.append(f"| {label} | {pct(r.total_return_pct, signed=True)} | {pct(r.cagr_pct, signed=True)} | {pct(r.max_drawdown_pct)} | {f(r.sharpe_rf0)} | {int(r.closed_trades)} | {pct(r.mean_trade_return_pct, signed=True)} |")
    bias_rows = "\n".join(f"| {r.item} | {r.status} | {r.evidence} |" for r in BIAS.itertuples())
    md = f"""# 板块轮动策略：近三年专业回测 / Sector Rotation — 3-Year Backtest

**区间：2023-12-22 至 2026-12-22｜初始资金：500,000 元｜币种：CNY｜结果属性：历史假设表现估计，不是收益预测**

## 执行摘要 / Executive Summary

- **主结果 / Headline：**策略三年总收益估计 **{pct(B['total_return_pct'], signed=True)}**，CAGR **{pct(B['cagr_pct'])}**，最大回撤 **{pct(B['max_drawdown_pct'])}**，Sharpe（rf=0）**{f(B['sharpe_rf0'])}**；全 A 等权参考分别为 **{pct(BM['total_return_pct'], signed=True)} / {pct(BM['cagr_pct'])} / {pct(BM['max_drawdown_pct'])} / {f(BM['sharpe_rf0'])}**。
- **风险收益 / Risk-return：**收益仅比全 A 等权参考高 **{f(B['total_return_pct']-BM['total_return_pct'])} 个百分点**，但回撤较小；平均股票敞口仅 **{pct(B['average_exposure_pct'])}**、**{pct(B['flat_days_pct'])}** 的交易日空仓，最大敞口却达到 **{pct(B['max_exposure_pct'])}**，属于“多数时间等待、局部时段集中暴露”的策略。
- **核心保留意见 / Key reservation：**收益高度集中。2024 年 **{pct(y24.strategy_return_pct, signed=True)}**、2025 年 **{pct(y25.strategy_return_pct, signed=True)}**、2026 年 **{pct(y26.strategy_return_pct, signed=True)}**；前 5 笔交易盈利 **{f(B['top5_pnl'])} 元**，为已实现净利润的 **{pct(B['top5_pnl_over_net_pnl_pct'])}**，剔除前 5 笔后单笔均值为 **{pct(B['ex_top5_mean_trade_return_pct'], signed=True)}**。
- **统计证据 / Statistical evidence：**年化 alpha 估计 **{pct(B['alpha_annualized_rf0_pct'], signed=True)}**，beta **{f(B['beta_vs_equal_weight_all_a'],3)}**；HAC(5) alpha t={f(B['alpha_hac5_t_stat'])}、p={f(B['alpha_hac5_p_value_normal_approx'],3)}，不显著。按信号日聚类 bootstrap 的单笔均值 95% 区间为 **[{pct(B['mean_trade_return_ci95_low_pct'], signed=True)}, {pct(B['mean_trade_return_ci95_high_pct'], signed=True)}]**，同样跨 0。
- **专业判断 / Analyst read：**这是一套有历史正收益、低平均仓位和右尾驱动特征的事件型轮动策略，但尚不能认定为稳定 alpha。当前最合理的定位是 **review_ready（可内部复核）**，下一步是冻结规则做前向影子验证，而不是继续调参。

![净值曲线](assets/equity_curves.png)

## 1. 回测口径 / Methodology

| 项目 | 主回测口径 |
|---|---|
| 策略 | 概念主板块弱转强 Top3；首次站上 MA5；线下至少 5 日、距 60 日高点回撤至少 15%；个股当日涨幅 ≥8%；非板块涨幅第 1；20/60 日相对弱；回避板块成交额前 20% |
| 股票池 | 本地 GM 前复权全 A 面板 5,570 只；价格面板含退市股；每次信号要求当时至少 250 根历史 K 线 |
| 信号与成交 | T 日收盘生成信号，T+1 开盘买；开盘涨停不追，无有效开盘则放弃；卖出先执行，现金可用于当日买入 |
| 离场 | 主回测：收盘跌破 MA5，次日开盘卖；开盘跌停或停牌则顺延；买入当日受 T+1 限制不可卖 |
| 资金 | 5 槽，每槽含买入费不超过当时总权益 20%；100 股整数倍；不重复持有同一代码 |
| 成本 | 买入费率 0.00954%，卖出费率 0.05954%（含卖出印花税），主回测单边滑点 10 bp；最低佣金 0；现金利息 0 |
| 估值 | GM ADJUST_PREV 前复权日线；未另建分红送股现金/份额台账 |
| 基准 | 全 A 等权日收益（非可直接投资、未扣基准交易成本）；另列 20% 全 A +80% 现金每日再平衡参考 |
| 指标 | 年化交易日 242；Sharpe/Sortino 无风险利率 0；收益和回撤均按账户权益复利计算 |

**数据质量闸门：**2026-12-23 本地面板只有 1 只股票有收盘记录，因此剔除该日，终点使用数据完整的 2026-12-22（5,215 只股票有收盘）。首日基准按开盘至收盘，后续按收盘至收盘。

## 2. 绩效与风险 / Performance & Risk

| 指标（估计） | 策略 | 全 A 等权 | 20% 全 A +80% 现金 |
|---|---:|---:|---:|
| 期末权益（元） | {f(B['final_equity'])} | {f(BM['final_equity'])} | {f(B20['final_equity'])} |
| 总收益 | {pct(B['total_return_pct'], signed=True)} | {pct(BM['total_return_pct'], signed=True)} | {pct(B20['total_return_pct'], signed=True)} |
| CAGR | {pct(B['cagr_pct'])} | {pct(BM['cagr_pct'])} | {pct(B20['cagr_pct'])} |
| 年化波动 | {pct(B['annual_volatility_pct'])} | {pct(BM['annual_volatility_pct'])} | {pct(B20['annual_volatility_pct'])} |
| Sharpe（rf=0） | {f(B['sharpe_rf0'])} | {f(BM['sharpe_rf0'])} | {f(B20['sharpe_rf0'])} |
| Sortino（rf=0） | {f(B['sortino_rf0'])} | {f(BM['sortino_rf0'])} | {f(B20['sortino_rf0'])} |
| 最大回撤 | {pct(B['max_drawdown_pct'])} | {pct(BM['max_drawdown_pct'])} | {pct(B20['max_drawdown_pct'])} |
| Calmar | {f(B['calmar'])} | {f(BM['calmar'])} | {f(B20['calmar'])} |
| 日 VaR 95% | {pct(B['daily_var95_pct'])} | {pct(BM['daily_var95_pct'])} | {pct(B20['daily_var95_pct'])} |
| 日 ES 95% | {pct(B['daily_es95_pct'])} | {pct(BM['daily_es95_pct'])} | {pct(B20['daily_es95_pct'])} |

策略最大回撤区间为 **{B['peak_date']} 至 {B['trough_date']}**，于 **{B['recovery_date']}** 修复，峰值到修复历时 {B['recovery_calendar_days']} 个自然日。跟踪误差 {pct(B['tracking_error_pct'])}、信息比率 {f(B['information_ratio'])}，说明相对全 A 等权的超额路径并不平稳。

![回撤](assets/drawdown.png)

### 分年度 / Calendar Years

| 年份 | 策略 | 全 A 等权 | 20% 全 A +80% 现金 | 解读 |
|---|---:|---:|---:|---|
| 2023-12-22（1 日） | {pct(Y.iloc[0].strategy_return_pct, signed=True)} | {pct(Y.iloc[0].benchmark_return_pct, signed=True)} | {pct(Y.iloc[0].benchmark_20pct_return_pct, signed=True)} | 不代表完整年度 |
| 2024 | {pct(y24.strategy_return_pct, signed=True)} | {pct(y24.benchmark_return_pct, signed=True)} | {pct(y24.benchmark_20pct_return_pct, signed=True)} | 策略负收益，未通过该年度稳健性 |
| 2025 | {pct(y25.strategy_return_pct, signed=True)} | {pct(y25.benchmark_return_pct, signed=True)} | {pct(y25.benchmark_20pct_return_pct, signed=True)} | 明显踏空上涨市场；仅 7 笔闭环 |
| 2026（截至 12-22） | {pct(y26.strategy_return_pct, signed=True)} | {pct(y26.benchmark_return_pct, signed=True)} | {pct(y26.benchmark_20pct_return_pct, signed=True)} | 全部主要利润来源，防御性突出但样本依赖强 |

![分年度收益](assets/yearly_returns.png)

## 3. 交易质量与集中度 / Trade Quality & Concentration

| 指标（估计） | 数值 |
|---|---:|
| 候选信号 / 实际买入 / 完整往返 | {B['candidate_signals']} / {B['filled_buys']} / {B['closed_trades']} |
| 未成交：无空槽 / 开盘涨停 | {S['exclusion_counts'].get('no_free_slot',0)} / {S['exclusion_counts'].get('open_limit_up_not_chased',0)} |
| 胜率 / 单笔均值 / 单笔中位数 | {pct(B['trade_win_rate_pct'])} / {pct(B['mean_trade_return_pct'], signed=True)} / {pct(B['median_trade_return_pct'], signed=True)} |
| Profit factor | {f(B['profit_factor'])} |
| 平均 / 中位持有交易日 | {f(B['average_holding_sessions'],1)} / {f(B['median_holding_sessions'],1)} |
| 最大单笔盈利 / 最大单笔亏损 | {pct(B['largest_win_pct'], signed=True)} / {pct(B['largest_loss_pct'], signed=True)} |
| 年化单边换手 | {f(B['annualized_one_side_turnover'])} 倍 |
| 期末未平仓 | {B['open_positions_at_end']} 只；估算卖出费后浮亏 {f(OP.unrealized_pnl_after_estimated_exit_fee.sum())} 元 |

“无空槽”是 5 槽资金约束，不是数据错误；它同时说明候选顺序和持仓离场速度会显著影响实际组合路径。

| 代码 | 板块 | 信号日 | 买入日 | 卖出日 | 净收益 | 净利润（元） |
|---|---|---|---|---|---:|---:|
{top_rows}

## 4. 成本与稳健性 / Costs & Robustness

| 情景 | 总收益 | CAGR | 最大回撤 | Sharpe | 闭环数 | 单笔均值 |
|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(scenario_rows)}

- 零成本诊断与基准之间总收益差 **{f(cost0.total_return_pct-B['total_return_pct'])} 个百分点**，包含费用、滑点及其对仓位路径的影响；单边 20 bp 压力下仍有 **{pct(cost20.total_return_pct, signed=True)}**，但收益继续下降。
- 盘中离场日线近似收益降至 **{pct(intra.total_return_pct, signed=True)}**、回撤改善至 **{pct(intra.max_drawdown_pct)}**，同时闭环数变为 {int(intra.closed_trades)}，说明离场规则会改变后续可买信号，不能只比较单笔出场价。
- 延迟一个交易日收益反而为 **{pct(delay.total_return_pct, signed=True)}**；这不能证明延迟更优，只能证明结果对执行路径敏感，禁止据此反向调参。
- 成交额 ≥5,000 万元压力情景收益 **{pct(liq.total_return_pct, signed=True)}**、闭环 {int(liq.closed_trades)} 笔；该结果不消除当前板块成员和样本内阈值偏差。

![情景分析](assets/scenario_returns.png)

## 5. 偏差检查 / Bias Checklist

| 检查项 | 状态 | 证据与限制 |
|---|---|---|
{bias_rows}

**最重要的限制是当前概念板块快照。**价格面板含退市股并不能消除“用今天的板块成员回看历史”的前视/幸存者偏差；如果历史上强势股更容易被纳入当前概念标签，结果可能偏乐观。另有样本内阈值选择问题，因此本次结果不是纯样本外证明。

## 6. 审计与复现 / Audit & Reproducibility

- 会计恒等式差异：**{f(AUD['accounting_identity_difference'],10)} 元**；最低现金 **{f(AUD['cash_min'])} 元**；最大持仓 **{AUD['max_positions_observed']}**；单槽成本上限观测 **{pct(AUD['max_slot_cost_pct_open_equity'])}**。
- T+1 违规 **{AUD['t_plus_1_violations']}**；重复日买入 **{AUD['duplicate_daily_buy_fills']}**；负现金：**{AUD['negative_cash']}**。
- 主回测及全部情景重复运行后，`daily.csv`、`trades.csv`、`scenario_metrics.csv` 的 SHA-256 完全一致。
- Excel 工作簿含公式重算、单元格来源映射和独立审计；本报告所有数字均来自同一套脚本输出。

```bash
python scripts/experiment/sector_rotation_professional_prepare_20261227.py
python scripts/experiment/sector_rotation_professional_backtest_20261227.py
python scripts/experiment/sector_rotation_professional_report_20261227.py
```

## 7. 最终结论 / Conclusion

**策略具备继续前向验证的价值，但尚不具备“已验证稳定有效”的证据强度。**正面因素是三年正收益、相对全 A 等权更小回撤、2026 下跌环境中的防御表现；负面因素是 2024 负收益、2025 大幅踏空、交易胜率不足五成、中位单笔为负、前 5 笔利润超过全部已实现净利润，以及 alpha 不显著。最敏感的假设是历史板块成员、离场执行与少数右尾交易是否能在未来重复。

建议保持规则冻结，用真实盘前可得的板块成员、分钟级成交与费用记录做至少 3–6 个月前向影子验证；这不是加仓或实盘下单建议。

### 来源与血统 / Source Lineage

- 市场观察：`t_io/validation/sector_rotation_ma5_ext_20261226/ext_panel.npz`，GM ADJUST_PREV 本地日线，截止 2026-12-22。
- 信号模型：`scripts/experiment/sector_rotation_professional_prepare_20261227.py` 与 `schedule.json`。
- 绩效模型：`scripts/experiment/sector_rotation_professional_backtest_20261227.py` 与 `summary.json`、CSV 明细。
- 所有绩效数字均为 **model_result / estimate**；成本和压力参数为 **scenario_input**；市场判断为 **research_view**。
"""
    REPORT.write_text(md, encoding="utf-8")


def style_sheet(ws, freeze="A2", auto_filter=True):
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = freeze
    if auto_filter and ws.max_row >= 2 and ws.max_column >= 1:
        ws.auto_filter.ref = ws.dimensions
    thin = Side(style="thin", color="D0D5DD")
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.font = Font(color=WHITE, bold=True)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin)
    ws.row_dimensions[1].height = 30
    for col in range(1, ws.max_column + 1):
        letter = get_column_letter(col)
        values = [str(ws.cell(r, col).value or "") for r in range(1, min(ws.max_row, 100) + 1)]
        width = min(max(max((len(v) for v in values), default=0) + 2, 10), 34)
        ws.column_dimensions[letter].width = width


def add_df(ws, df, percent_cols=(), currency_cols=(), date_cols=()):
    ws.append(list(df.columns))
    for row in df.itertuples(index=False, name=None):
        ws.append([None if (isinstance(v, float) and np.isnan(v)) else v for v in row])
    for idx, col in enumerate(df.columns, 1):
        if col in percent_cols:
            for r in range(2, ws.max_row + 1):
                if ws.cell(r, idx).value is not None:
                    ws.cell(r, idx).value = float(ws.cell(r, idx).value) / 100.0
                    ws.cell(r, idx).number_format = "0.00%;[Green]-0.00%"
        elif col in currency_cols:
            for r in range(2, ws.max_row + 1):
                ws.cell(r, idx).number_format = "#,##0.00;[Green]-#,##0.00"
        elif col in date_cols:
            for r in range(2, ws.max_row + 1):
                ws.cell(r, idx).number_format = "yyyy-mm-dd"
    style_sheet(ws)
    for idx, col in enumerate(df.columns, 1):
        if col in percent_cols:
            rng = f"{get_column_letter(idx)}2:{get_column_letter(idx)}{ws.max_row}"
            ws.conditional_formatting.add(rng, CellIsRule(operator="greaterThan", formula=["0"], font=Font(color=RED)))
            ws.conditional_formatting.add(rng, CellIsRule(operator="lessThan", formula=["0"], font=Font(color=GREEN)))


def make_workbook():
    wb = Workbook()
    cover = wb.active; cover.title = "封面 Cover"
    ass = wb.create_sheet("假设 Assumptions")
    met = wb.create_sheet("核心指标 Metrics")
    daily = wb.create_sheet("净值 Daily")
    yearly = wb.create_sheet("年度 Yearly")
    monthly = wb.create_sheet("月度 Monthly")
    scen = wb.create_sheet("情景 Scenarios")
    trades = wb.create_sheet("逐笔 Trades")
    open_ws = wb.create_sheet("期末持仓 Open")
    excl = wb.create_sheet("未成交 Exclusions")
    bias = wb.create_sheet("偏差 Bias Checks")
    audit = wb.create_sheet("审计 Audit")
    sources = wb.create_sheet("来源 Sources")

    # 假设：蓝色硬编码输入。
    assumptions = [
        ("Parameter / 参数", "Value / 数值", "Basis / 说明"),
        ("Start date", pd.Timestamp("2023-12-22").to_pydatetime(), "首日开盘前"),
        ("End date", pd.Timestamp("2026-12-22").to_pydatetime(), "剔除残缺的2026-12-23"),
        ("Initial cash CNY", 500000.0, "初始资金"),
        ("Max slots", 5, "最大并发持仓"),
        ("Slot cap", .20, "每槽含费成本/当时总权益"),
        ("Lot size", 100, "A股整数手"),
        ("Buy fee", .0000954, "佣金+过户费"),
        ("Sell fee", .0005954, "佣金+过户费+印花税"),
        ("Slippage each side", .001, "基准10bp"),
        ("Annualization sessions", 242, "年化交易日"),
        ("Risk-free rate", 0.0, "现金利息与rf均按0"),
        ("Buy price protection", .02, "按开盘现价上方2%限价计算股数"),
        ("Price adjustment", "ADJUST_PREV", "前复权；近似组合账"),
        ("Signal timing", "T close -> T+1 open", "PIT"),
    ]
    for r in assumptions: ass.append(list(r))
    ass["B2"].number_format = ass["B3"].number_format = "yyyy-mm-dd"
    for c in ("B4",): ass[c].number_format = "#,##0.00"
    for c in ("B6", "B8", "B9", "B10", "B12", "B13"): ass[c].number_format = "0.0000%"
    for row in range(2, ass.max_row + 1):
        ass.cell(row, 2).font = Font(color=BLUE)
    style_sheet(ass)
    ass.column_dimensions["A"].width = 30; ass.column_dimensions["B"].width = 25; ass.column_dimensions["C"].width = 46

    # 日频原始模型输出 + Excel 公式检查列。
    daily_cols = ["date","equity","cash","market_value","positions_n","exposure_pct","buy_gross","sell_gross",
                  "strategy_return","benchmark_return","benchmark_20pct_return","exposure_matched_return","daily_turnover_one_side"]
    headers = ["Date","Strategy Equity CNY","Cash CNY","Market Value CNY","Positions N","Exposure","Buy Gross CNY","Sell Gross CNY",
               "Strategy Return","Benchmark Return","20% Benchmark Return","Exposure Matched Return","One-side Turnover",
               "Strategy NAV","Benchmark NAV","20% Benchmark NAV","Strategy DD","Benchmark DD","20% Benchmark DD","Equity Check","Return Check"]
    daily.append(headers)
    for r in D[daily_cols].itertuples(index=False, name=None):
        daily.append(list(r) + [None] * 8)
    n = daily.max_row
    daily["A2"].number_format = "yyyy-mm-dd"
    for row in range(2, n + 1):
        daily.cell(row, 1).number_format = "yyyy-mm-dd"
        daily.cell(row, 6).value = float(daily.cell(row, 6).value) / 100.0
        for col in range(2, 14):
            daily.cell(row, col).number_format = "0.0000%" if col in (6,9,10,11,12,13) else "#,##0.00"
        daily.cell(row, 14).value = f"=B{row}/'假设 Assumptions'!$B$4"
        daily.cell(row, 15).value = f"=1+J{row}" if row == 2 else f"=N{row-1}*(1+J{row})"
        daily.cell(row, 16).value = f"=1+K{row}" if row == 2 else f"=O{row-1}*(1+K{row})"
        daily.cell(row, 17).value = f"=B{row}/MAX('假设 Assumptions'!$B$4,$B$2:B{row})-1"
        daily.cell(row, 18).value = f"=N{row}/MAX(1,$N$2:N{row})-1"
        daily.cell(row, 19).value = f"=O{row}/MAX(1,$O$2:O{row})-1"
        daily.cell(row, 20).value = f"=B{row}-C{row}-D{row}"
        prev = f"'假设 Assumptions'!$B$4" if row == 2 else f"B{row-1}"
        daily.cell(row, 21).value = f"=I{row}-(B{row}/{prev}-1)"
        for col in range(14, 20): daily.cell(row, col).number_format = "0.0000%"
        for col in (20,21): daily.cell(row, col).number_format = "0.0000000000"
    style_sheet(daily)
    daily.column_dimensions["A"].width = 13
    for col in range(2, 22): daily.column_dimensions[get_column_letter(col)].width = 18

    # 核心指标：公式计算 + 与脚本结果对账。
    metric_rows = [
        ("Final equity CNY", "final_equity", "currency"),
        ("Total return", "total_return_pct", "pct"),
        ("CAGR", "cagr_pct", "pct"),
        ("Annual volatility", "annual_volatility_pct", "pct"),
        ("Sharpe rf=0", "sharpe_rf0", "ratio"),
        ("Max drawdown", "max_drawdown_pct", "pct"),
        ("Calmar", "calmar", "ratio"),
        ("Beta vs All-A", "beta_vs_equal_weight_all_a", "ratio"),
        ("Alpha annualized rf=0", "alpha_annualized_rf0_pct", "pct"),
        ("Average exposure", "average_exposure_pct", "pct"),
        ("Flat days", "flat_days_pct", "pct"),
        ("Closed trades", "closed_trades", "integer"),
        ("Trade win rate", "trade_win_rate_pct", "pct"),
        ("Mean trade return", "mean_trade_return_pct", "pct"),
        ("Median trade return", "median_trade_return_pct", "pct"),
        ("Profit factor", "profit_factor", "ratio"),
    ]
    met.append(["Metric / 指标","Strategy Formula","All-A Formula","20% All-A Formula","Strategy Script","Tie Difference","Unit","Lineage"])
    last_trade = 1 + len(T)
    for i, (label, key, kind) in enumerate(metric_rows, 2):
        sf = af = bf = ""
        if key == "final_equity": sf=f"='净值 Daily'!B{n}"; af=f"='净值 Daily'!N{n}*'假设 Assumptions'!$B$4"; bf=f"='净值 Daily'!O{n}*'假设 Assumptions'!$B$4"
        elif key == "total_return_pct": sf="=B2/'假设 Assumptions'!$B$4-1"; af="=C2/'假设 Assumptions'!$B$4-1"; bf="=D2/'假设 Assumptions'!$B$4-1"
        elif key == "cagr_pct": sf="=(1+B3)^(365.25/('假设 Assumptions'!$B$3-'假设 Assumptions'!$B$2))-1"; af="=(1+C3)^(365.25/('假设 Assumptions'!$B$3-'假设 Assumptions'!$B$2))-1"; bf="=(1+D3)^(365.25/('假设 Assumptions'!$B$3-'假设 Assumptions'!$B$2))-1"
        elif key == "annual_volatility_pct": sf=f"=STDEV.S('净值 Daily'!I2:I{n})*SQRT('假设 Assumptions'!$B$11)"; af=f"=STDEV.S('净值 Daily'!J2:J{n})*SQRT('假设 Assumptions'!$B$11)"; bf=f"=STDEV.S('净值 Daily'!K2:K{n})*SQRT('假设 Assumptions'!$B$11)"
        elif key == "sharpe_rf0": sf=f"=AVERAGE('净值 Daily'!I2:I{n})/STDEV.S('净值 Daily'!I2:I{n})*SQRT('假设 Assumptions'!$B$11)"; af=f"=AVERAGE('净值 Daily'!J2:J{n})/STDEV.S('净值 Daily'!J2:J{n})*SQRT('假设 Assumptions'!$B$11)"; bf=f"=AVERAGE('净值 Daily'!K2:K{n})/STDEV.S('净值 Daily'!K2:K{n})*SQRT('假设 Assumptions'!$B$11)"
        elif key == "max_drawdown_pct": sf=f"=MIN('净值 Daily'!Q2:Q{n})"; af=f"=MIN('净值 Daily'!R2:R{n})"; bf=f"=MIN('净值 Daily'!S2:S{n})"
        elif key == "calmar": sf="=B4/ABS(B7)"; af="=C4/ABS(C7)"; bf="=D4/ABS(D7)"
        elif key == "beta_vs_equal_weight_all_a": sf=f"=SLOPE('净值 Daily'!I2:I{n},'净值 Daily'!J2:J{n})"; af="=1"; bf="=0.2"
        elif key == "alpha_annualized_rf0_pct": sf=f"=(AVERAGE('净值 Daily'!I2:I{n})-B9*AVERAGE('净值 Daily'!J2:J{n}))*'假设 Assumptions'!$B$11"; af="=0"; bf="=0"
        elif key == "average_exposure_pct": sf=f"=AVERAGE('净值 Daily'!F2:F{n})"
        elif key == "flat_days_pct": sf=f"=COUNTIF('净值 Daily'!E2:E{n},0)/COUNT('净值 Daily'!E2:E{n})"
        elif key == "closed_trades": sf=f"=COUNT('逐笔 Trades'!A2:A{last_trade})"
        elif key == "trade_win_rate_pct": sf=f"=COUNTIF('逐笔 Trades'!O2:O{last_trade},\">0\")/COUNT('逐笔 Trades'!O2:O{last_trade})"
        elif key == "mean_trade_return_pct": sf=f"=AVERAGE('逐笔 Trades'!O2:O{last_trade})"
        elif key == "median_trade_return_pct": sf=f"=MEDIAN('逐笔 Trades'!O2:O{last_trade})"
        elif key == "profit_factor": sf=f"=SUMIF('逐笔 Trades'!N2:N{last_trade},\">0\")/ABS(SUMIF('逐笔 Trades'!N2:N{last_trade},\"<0\"))"
        expected = pnum(B.get(key)); expected = expected / 100.0 if kind == "pct" and expected is not None else expected
        met.append([label,sf,af,bf,expected,f"=B{i}-E{i}" if expected is not None else "",kind,"summary.json:baseline."+key])
        for col in (2,3,4,5,6):
            met.cell(i,col).number_format = "#,##0.00" if kind == "currency" else ("0.00%" if kind == "pct" else "0.0000")
        met.cell(i,2).font = Font(color="000000")
        met.cell(i,5).font = Font(color=BLUE)
    style_sheet(met)
    met.column_dimensions["A"].width=28; met.column_dimensions["H"].width=40
    for c in ("B","C","D","E","F"): met.column_dimensions[c].width=20

    # 其余数据表。
    add_df(yearly,Y,percent_cols=[c for c in Y.columns if c.endswith("_pct")])
    add_df(monthly,M,percent_cols=[c for c in M.columns if c.endswith("_pct")])
    add_df(scen,SC,percent_cols=[c for c in SC.columns if c.endswith("_pct")],currency_cols=["initial_equity","final_equity","mean_trade_pnl","median_trade_pnl","top5_pnl","total_buy_value","total_sell_value"])
    add_df(trades,T,percent_cols=["net_return_pct","entry_amount_participation_pct"],currency_cols=["entry_price","exit_price","entry_gross","entry_fee","exit_gross","exit_fee","net_pnl","entry_day_amount"])
    add_df(open_ws,OP,percent_cols=[],currency_cols=["entry_price","mark_price","market_value","unrealized_pnl_after_estimated_exit_fee"])
    add_df(excl,EX)
    add_df(bias,BIAS)
    bias.column_dimensions["A"].width=26; bias.column_dimensions["B"].width=24; bias.column_dimensions["C"].width=100
    for row in range(2,bias.max_row+1): bias.cell(row,3).alignment=Alignment(wrap_text=True,vertical="top")

    # 审计：模型硬值 + 工作簿独立公式。
    audit.append(["Check / 检查","Workbook Formula / 工作簿公式","Script Value / 脚本值","Difference / 差异","Status / 状态"])
    audit_rows = [
        ("Final equity",f"='净值 Daily'!B{n}",B["final_equity"],"currency"),
        ("Accounting identity",f"='假设 Assumptions'!$B$4+SUM('逐笔 Trades'!N2:N{last_trade})+SUM('期末持仓 Open'!I2:I{1+len(OP)})+SUM('期末持仓 Open'!H2:H{1+len(OP)})*'假设 Assumptions'!$B$9",AUD["accounting_identity_equity"],"currency"),
        ("Max positions",f"=MAX('净值 Daily'!E2:E{n})",AUD["max_positions_observed"],"integer"),
        ("Minimum cash",f"=MIN('净值 Daily'!C2:C{n})",AUD["cash_min"],"currency"),
        ("Max absolute equity check",f"=MAX(MAX('净值 Daily'!T2:T{n}),-MIN('净值 Daily'!T2:T{n}))",0.0,"check"),
        ("Max absolute return check",f"=MAX(MAX('净值 Daily'!U2:U{n}),-MIN('净值 Daily'!U2:U{n}))",0.0,"check"),
        ("T+1 violations",f"=SUMPRODUCT(--('逐笔 Trades'!F2:F{last_trade}<='逐笔 Trades'!E2:E{last_trade}))",AUD["t_plus_1_violations"],"integer"),
    ]
    for i,(label,formula,script,kind) in enumerate(audit_rows,2):
        audit.append([label,formula,script,f"=B{i}-C{i}",f"=IF(ABS(D{i})<0.000001,\"PASS\",\"CHECK\")"])
        for col in (2,3,4): audit.cell(i,col).number_format="#,##0.00" if kind=="currency" else "0.0000000000"
    style_sheet(audit); audit.column_dimensions["A"].width=32
    for c in ("B","C","D"): audit.column_dimensions[c].width=25

    # 来源血统。
    src_rows = [
        {"Source Name":"GM ADJUST_PREV local panel","Source URL":"E:/superTrader/t_io/validation/sector_rotation_ma5_ext_20261226/ext_panel.npz","Evidence Class":"market_observation","As Of":"2026-12-22","SHA256 / Locator":SCHEDULE_META["source_panel_sha256"]},
        {"Source Name":"PIT signal schedule","Source URL":"E:/superTrader/t_io/validation/sector_rotation_professional_20261227/schedule.json","Evidence Class":"model_result","As Of":"2026-12-22","SHA256 / Locator":S["config"]["schedule_sha256"]},
        {"Source Name":"Backtest engine","Source URL":"E:/superTrader/scripts/experiment/sector_rotation_professional_backtest_20261227.py","Evidence Class":"model_result","As Of":"2026-12-22","SHA256 / Locator":S["config"]["script_sha256"]},
        {"Source Name":"Costs and scenarios","Source URL":"E:/superTrader/t_io/validation/sector_rotation_professional_20261227/summary.json","Evidence Class":"scenario_input","As Of":"2026-12-22","SHA256 / Locator":"summary.json:config.scenarios"},
    ]
    add_df(sources,pd.DataFrame(src_rows))
    sources.column_dimensions["A"].width=30; sources.column_dimensions["B"].width=95; sources.column_dimensions["E"].width=70

    # 封面及图表。
    cover.sheet_view.showGridLines=False
    cover.merge_cells("B2:J3"); cover["B2"]="板块轮动策略｜近三年专业回测\nSector Rotation — 3-Year Professional Backtest"
    cover["B2"].font=Font(size=20,bold=True,color=WHITE); cover["B2"].fill=PatternFill("solid",fgColor=NAVY); cover["B2"].alignment=Alignment(vertical="center",wrap_text=True)
    cover.row_dimensions[2].height=34; cover.row_dimensions[3].height=22
    cover["B5"]="区间 / Period"; cover["C5"]="2023-12-22 — 2026-12-22"
    cover["F5"]="Readiness"; cover["G5"]="review_ready｜历史假设表现，不是收益预测"
    cards=[("总收益 Total Return","='核心指标 Metrics'!B3","0.00%"),("CAGR","='核心指标 Metrics'!B4","0.00%"),
           ("最大回撤 Max DD","='核心指标 Metrics'!B7","0.00%"),("Sharpe","='核心指标 Metrics'!B6","0.00"),
           ("闭环交易 Closed Trades","='核心指标 Metrics'!B13","0"),("平均敞口 Avg Exposure","='核心指标 Metrics'!B11","0.00%")]
    for j,(label,formula,fmt) in enumerate(cards):
        col=2+j; cover.cell(7,col,label); cover.cell(8,col,formula); cover.cell(8,col).number_format=fmt
        cover.cell(7,col).font=Font(color=GREY,bold=True); cover.cell(8,col).font=Font(size=16,bold=True,color=NAVY)
        cover.column_dimensions[get_column_letter(col)].width=23
    cover["B11"]="核心结论 / Key Takeaways"
    cover["B11"].font=Font(size=14,bold=True,color=NAVY)
    notes=[
        "1. 三年正收益、回撤小于全A等权，但2024为负、2025明显踏空，利润主要来自2026。",
        "2. 前5笔盈利超过全部已实现净利润；中位单笔为负，右尾依赖显著。",
        "3. 成本压力后仍为正，但离场与执行路径敏感；alpha统计不显著。",
        "4. 当前概念板块快照与样本内阈值仍是重要偏差，需冻结规则前向验证。",
    ]
    for i,note in enumerate(notes,12):
        cover.merge_cells(start_row=i,start_column=2,end_row=i,end_column=10); cover.cell(i,2,note); cover.cell(i,2).alignment=Alignment(wrap_text=True)
    cover["B18"]="工作表索引 / Workbook Index"; cover["B18"].font=Font(size=13,bold=True,color=NAVY)
    for i,name in enumerate(wb.sheetnames[1:],19): cover.cell(i,2,name)
    cover.freeze_panes="B5"

    # 原生Excel图表。
    line=LineChart(); line.title="净值 / Equity Curves"; line.y_axis.title="NAV (start=1)"; line.x_axis.title="Date"; line.height=8; line.width=16
    data=Reference(daily,min_col=14,max_col=16,min_row=1,max_row=n); cats=Reference(daily,min_col=1,min_row=2,max_row=n)
    line.add_data(data,titles_from_data=True); line.set_categories(cats); line.legend.position="b"; cover.add_chart(line,"L2")
    dd=LineChart(); dd.title="回撤 / Drawdown"; dd.y_axis.title="Drawdown"; dd.x_axis.title="Date"; dd.height=8; dd.width=16
    dd.add_data(Reference(daily,min_col=17,max_col=19,min_row=1,max_row=n),titles_from_data=True); dd.set_categories(cats); dd.legend.position="b"; cover.add_chart(dd,"L18")
    ychart=BarChart(); ychart.title="年度收益 / Annual Returns"; ychart.y_axis.title="Return"; ychart.height=8; ychart.width=14
    ychart.add_data(Reference(yearly,min_col=2,max_col=4,min_row=1,max_row=yearly.max_row),titles_from_data=True)
    ychart.set_categories(Reference(yearly,min_col=1,min_row=2,max_row=yearly.max_row)); ychart.legend.position="b"; yearly.add_chart(ychart,"G2")
    schart=BarChart(); schart.title="情景总收益 / Scenario Total Return"; schart.y_axis.title="Return"; schart.height=9; schart.width=16
    # scenario_metrics 中 total_return_pct 列位置固定查找。
    tr_col=list(SC.columns).index("total_return_pct")+1
    schart.add_data(Reference(scen,min_col=tr_col,min_row=1,max_row=scen.max_row),titles_from_data=True)
    schart.set_categories(Reference(scen,min_col=1,min_row=2,max_row=scen.max_row)); schart.dataLabels=DataLabelList(); schart.dataLabels.showVal=True; scen.add_chart(schart,"A25")

    # 通用样式和打印设置。
    for ws in wb.worksheets:
        ws.sheet_properties.pageSetUpPr.fitToPage=True
        ws.page_setup.fitToWidth=1; ws.page_setup.fitToHeight=0
        ws.sheet_view.zoomScale=90
    wb.calculation.fullCalcOnLoad=True; wb.calculation.forceFullCalc=True; wb.calculation.calcMode="auto"
    OUT.mkdir(parents=True,exist_ok=True)
    wb.save(WORKBOOK)
    # 包级检查：所有图表必须有系列。
    chk=load_workbook(WORKBOOK,read_only=False,data_only=False)
    for ws in chk.worksheets:
        for ch in ws._charts:
            assert ch.series, f"empty chart: {ws.title}"
    chk.close()


def make_manifest():
    manifest={
        "schema":"sector-rotation-backtest-artifact-manifest.v1",
        "readiness":"review_ready",
        "hero_artifacts":[str(REPORT),str(WORKBOOK)],
        "support_files":[str(WORK/"summary.json"),str(WORK/"daily.csv"),str(WORK/"trades.csv"),str(WORK/"scenario_metrics.csv")],
        "sources":[
            {"source_id":"SRC-PANEL","evidence_class":"market_observation","path":str(EXT/"ext_panel.npz") if False else str(WORK.parent/"sector_rotation_ma5_ext_20261226"/"ext_panel.npz"),"as_of":"2026-12-22"},
            {"source_id":"SRC-MODEL","evidence_class":"model_result","path":str(WORK/"summary.json"),"as_of":"2026-12-22"},
        ],
        "key_figures":[
            {"metric":"total_return","value":B["total_return_pct"],"unit":"pct","workbook_cell":"核心指标 Metrics!B3","tie_status":"formula_check"},
            {"metric":"cagr","value":B["cagr_pct"],"unit":"pct","workbook_cell":"核心指标 Metrics!B4","tie_status":"formula_check"},
            {"metric":"max_drawdown","value":B["max_drawdown_pct"],"unit":"pct","workbook_cell":"核心指标 Metrics!B7","tie_status":"formula_check"},
            {"metric":"sharpe","value":B["sharpe_rf0"],"unit":"ratio","workbook_cell":"核心指标 Metrics!B6","tie_status":"formula_check"},
        ],
        "visuals":[
            {"path":str(ASSETS/"equity_curves.png"),"source":"daily.csv","purpose":"equity comparison"},
            {"path":str(ASSETS/"drawdown.png"),"source":"daily.csv","purpose":"drawdown comparison"},
            {"path":str(ASSETS/"yearly_returns.png"),"source":"yearly_returns.csv","purpose":"subperiod robustness"},
            {"path":str(ASSETS/"scenario_returns.png"),"source":"scenario_metrics.csv","purpose":"cost/execution sensitivity"},
        ],
        "review_issues":[
            {"id":"ISS-BOARD-SNAPSHOT","status":"open","release_blocker":False,"consequence":"当前板块快照可能造成前视/幸存者偏差","remedy":"重建历史板块成员并前向验证"},
            {"id":"ISS-IN-SAMPLE","status":"open","release_blocker":False,"consequence":"阈值样本内选择，alpha不显著","remedy":"冻结规则进行前向影子"},
        ],
    }
    (OUT/"artifact_manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    make_charts()
    make_markdown()
    make_workbook()
    make_manifest()
    print(REPORT)
    print(WORKBOOK)


if __name__ == "__main__":
    main()
