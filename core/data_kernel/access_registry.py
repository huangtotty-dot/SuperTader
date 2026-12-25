# -*- coding: utf-8 -*-
"""阶段 0 数据访问登记：主生产链的直接生产者、消费者和写路径。

登记来源是生产代码实读，而非从数据文件名猜测。scripts/experiment 与历史归档
不是生产链消费者，不在这里伪装成受控读端。``authority`` 区分已接管版本门禁、
只发布 Manifest 和仍待迁移的旧文件；后者绝不能被当成已经接入 ReadyGate。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DatasetAccess:
    dataset_id: str
    write_paths: tuple[str, ...]
    producers: tuple[str, ...]
    consumers: tuple[str, ...]
    authority: str
    note: str = ""
    legacy_write_paths: tuple[str, ...] = ()


def _a(dataset_id, paths, producers, consumers, authority="legacy_pending", note="",
       legacy_write_paths=()):
    return DatasetAccess(dataset_id, tuple(paths), tuple(producers), tuple(consumers),
                         authority, note, tuple(legacy_write_paths))


_ACCESSES = (
    _a("market.quote.realtime", ("t_io/state/quote_bus.json",),
       ("core/market_data/quote_bus.py",),
       ("gui.py", "core/market_data/facade.py"),
       note="get_quotes_with_quality 返回 DataBatch；旧字典接口仅作兼容与展示兜底。"),
    _a("market.equity_intraday", ("t_io/validation/gate_samples/{trade_date}.json",),
       ("execution/auto/oversold_gap_confirm/hooks.py::fetch_10am_bars",
        "execution/auto/oversold_gap_confirm/hooks.py::_persist_gate_sample"),
       ("execution/auto/oversold_gap_confirm/executor.py", "core/osc_gap_pit1.py"),
       note="30 分钟买侧输入使用 DataBatch；隔离证明与原始覆盖缺失分别留痕。"),
    _a("market.equity_daily", ("t_io/cache/daily_kline/*.json",),
       ("core/chart_cache.py", "scripts/equity_daily.py"),
       ("core/breadth_daily.py", "core/eod_research_chain.py",
        "scripts/s1_data_update.py")),
    _a("market.index_eod", ("t_io/cache/daily_kline/index_*.json",),
       ("core/chart_cache.py", "scripts/equity_daily.py"),
       ("scripts/ops/rebuild_composite_temp.py", "scripts/osc_decision_regime.py")),
    _a("xsection.panel",
       ("t_io/validation/xsection/panel/shards/shard_*.parquet",
        "t_io/validation/xsection/panel/universe.parquet",
        "t_io/validation/factor_mining/results/daily_selection_screen_2026-10-09/factors_filtered.parquet"),
       ("scripts/s1_data_update.py",), ("core/data_kernel/s1_ic.py",),
       "manifest_authority"),
    _a("xsection.scores",
       ("t_io/validation/factor_mining/s0_account/results/scores.parquet",
        "t_io/validation/factor_mining/s0_account/results/pivots.pkl",
        "t_io/validation/factor_mining/s0_account/results/s1_hygiene_mask.pkl"),
       ("t_io/validation/factor_mining/s0_account/s0_prep.py",
        "t_io/validation/factor_mining/s0_account/s1_prep.py"),
       ("core/s1_daily_scheduler.py", "core/data_kernel/s1_ic.py"),
       "manifest_authority"),
    _a("xsection.nav",
       ("t_io/validation/factor_mining/s0_account/results/s1_nav/nav_s1_eq_N4_M8_H1_A.csv",
        "t_io/validation/factor_mining/s0_account/results/s1_hygiene_daily.csv"),
       ("t_io/validation/factor_mining/s0_account/s1_sim.py",),
       ("core/data_kernel/s1_ic.py",), "manifest_authority"),
    _a("market.breadth", ("t_io/cache/breadth_daily.json",),
       ("core/breadth_daily.py",),
       ("gui.py::load_market_breadth", "core/eod_research_chain.py",
        "scripts/ops/rebuild_composite_temp.py")),
    _a("sentiment.composite",
       ("t_io/index_regime/composite_temp.json", "t_io/index_regime/composite_temp.meta.json"),
       ("scripts/ops/rebuild_composite_temp.py",),
       ("core/eod_research_chain.py", "core/h6_postpeak_shadow.py",
        "core/osc_sentiment_entry_shadow.py", "core/osc_exit_shadow.py")),
    _a("osc.decision", ("t_io/state/weak_strong_book/decision_{trade_date}.json",),
       ("execution/auto/oversold_gap_confirm/executor.py::_write_decision",),
       ("core/eod_research_chain.py", "core/osc_sentiment_entry_shadow.py",
        "core/osc_cash_buffer_shadow.py", "scripts/osc_decision_regime.py")),
    _a("eod.research",
       ("t_io/validation/eod_research_chain/versions/{trade_date}/{run_id}/inputs.json",
        "t_io/validation/eod_research_chain/versions/{trade_date}/{run_id}/report.json",
        "t_io/validation/eod_research_chain/chain_{trade_date}.json",
        "t_io/validation/eod_research_chain/latest.json"),
       ("core/eod_research_chain.py",),
       ("core/eod_research_chain.py::run_after_breadth", "core/eod_tasks.py"),
       "manifest_publish_only",
       "已做输入版本幂等、不可变发布、显式 DAG 和核心/影子独立依赖；自然样本冻结由影子记录契约保证。",
       legacy_write_paths=(
           "t_io/validation/eod_research_chain/chain_{trade_date}.json",
           "t_io/validation/eod_research_chain/latest.json")),
    _a("ic.monitor",
       ("t_io/validation/factor_mining/results/ic_monitor/ic_daily_h5.csv",
        "t_io/validation/factor_mining/results/ic_monitor/roll60_ic.csv",
        "t_io/validation/factor_mining/results/ic_monitor/monitor_status.json"),
       ("t_io/validation/factor_mining/ic_monitor.py",
        "core/data_kernel/s1_ic.py::publish_s1_ic_snapshot",
        "core/s1_daily_scheduler.py::block_ic"),
       ("core/s1_daily_scheduler.py::ic_gate", "core/data_kernel/readiness.py::project_ic_status"),
       "manifest_authority",
       "monitor_status.json 是 ReadyGate 投影；独立监控不直接授予生产调权。"),
)

DATASET_ACCESS_REGISTRY = {x.dataset_id: x for x in _ACCESSES}


def validate_access_registry(dataset_ids) -> list[str]:
    """返回契约错误；调用方（测试/发布前检查）必须非空即失败。"""
    errors, expected = [], set(dataset_ids)
    if set(DATASET_ACCESS_REGISTRY) != expected:
        errors.append("dataset_access_ids_mismatch:"
                      f"missing={sorted(expected - set(DATASET_ACCESS_REGISTRY))},"
                      f"extra={sorted(set(DATASET_ACCESS_REGISTRY) - expected)}")
    for key, row in DATASET_ACCESS_REGISTRY.items():
        if not row.write_paths or not row.producers or not row.consumers:
            errors.append(f"incomplete_dataset_access:{key}")
        if row.authority not in {"manifest_authority", "manifest_publish_only", "legacy_pending"}:
            errors.append(f"unknown_dataset_authority:{key}:{row.authority}")
        unknown_legacy = set(row.legacy_write_paths) - set(row.write_paths)
        if unknown_legacy:
            errors.append(f"unknown_legacy_write_path:{key}:{sorted(unknown_legacy)}")
    return errors
