# -*- coding: utf-8 -*-
from pathlib import Path
from urllib.parse import quote

items = [
    ("md-line", "原报告结论", Path(r"E:\superTrader\doc\research\2026-12-25_OSC真实口径期望重算_结论与处置建议.md"), 15,
     "现行 OSC 规则（Tcombo，三档 pop −0.5%，弱 3 日/−3% 普适止损、中强 5 日/−5% 只深）在真实 10:00 入场/30 分钟卖出口径下，扣费后平均期望约为 0"),
    ("text", "E1前视筛选", Path(r"E:\superTrader\scripts\experiment\osc_sent_down_shallow_e1_20261223.py"), None,
     "if not (opens[i] > closes[i - 1] and closes[i] > closes[i - 1]):"),
    ("text", "生产信号门槛", Path(r"E:\superTrader\execution\auto\oversold_gap_confirm\decision.py"), None,
     "osc_S10(D) :  bar0.low  >= prev_close              跳空高开、缺口未回补"),
    ("text", "独立复算", Path(r"E:\superTrader\.agent_tmp\osc_expectancy_independent_review.json"), None,
     '"trade_cluster": {\n      "mode": "trade_cluster",\n      "iterations": 10000,\n      "block": null,\n      "observed_trade_mean": 0.028403804885654763,\n      "observed_daily_equal_mean": 0.2398650137285401,\n      "ci95": [\n        -0.8532706379988019,\n        0.8832134798285981\n      ]'),
    ("text", "PIT代理重放", Path(r"E:\superTrader\.agent_tmp\osc_pit_proxy_replay.json"), None,
     '"pit_gapheld_without_vwap": {\n      "selected_signals": 453,\n      "resolved": 441,\n      "right_censored_or_missing": 12,\n      "resolved_closed_only": {\n        "n": 441,\n        "mean": -0.178084'),
    ("text", "生产费用真源", Path(r"E:\superTrader\core\cost_model.py"), None,
     "FEE_BUY_STOCK = COMMISSION + TRANSFER_FEE                      # 0.0000954"),
    ("text", "A/B止损参数错误", Path(r"E:\superTrader\scripts\experiment\osc_realistic_expectancy_20261225.py"), None,
     "a = legacy_exit(days, i, days[i][\"o\"], dev20)"),
]
for kind, label, path, line, text in items:
    if kind == "md-line":
        url = f"kimi-cite://md-line?path={quote(str(path), safe='')}&line={line}&text={quote(text, safe='')}"
    else:
        url = f"kimi-cite://text?path={quote(str(path), safe='')}&text={quote(text, safe='')}"
    print(label)
    print(url)
