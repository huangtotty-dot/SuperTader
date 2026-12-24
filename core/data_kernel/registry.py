# -*- coding: utf-8 -*-
"""生产数据集注册表；新增生产数据产品必须先登记。"""
from __future__ import annotations

from .contracts import ContractError, DatasetSpec, Finality, SourcePolicy


def _derived(dataset_id: str, deps=(), checks=(), deadline=None) -> DatasetSpec:
    return DatasetSpec(
        dataset_id=dataset_id, partition_key="trade_date",
        source_policy=SourcePolicy(("derived",), allow_mixed=False,
                                   allow_stale_display=True),
        dependencies=tuple(deps), required_checks=tuple(checks),
        freshness_deadline=deadline)


_DATASETS = (
    DatasetSpec("market.quote.realtime", "symbol",
                SourcePolicy(("tencent",), allow_stale_display=True),
                finality=Finality.FORMING, min_coverage=0.0),
    DatasetSpec("market.equity_intraday", "symbol,trade_date",
                SourcePolicy(("gm",), allow_mixed=False, allow_stale_display=False),
                finality=Finality.FORMING, min_coverage=0.0),
    DatasetSpec("market.equity_daily", "symbol,trade_date",
                SourcePolicy(("gm", "tencent", "bj_em"), allow_mixed=False),
                min_coverage=0.0),
    DatasetSpec("market.index_eod", "index,trade_date",
                SourcePolicy(("gm", "eastmoney", "tencent"), allow_mixed=False),
                min_coverage=1.0, required_checks=("target_date_valid",)),
    DatasetSpec("xsection.panel", "symbol,trade_date",
                SourcePolicy(("gm",), allow_mixed=False, allow_stale_display=False),
                dependencies=("market.equity_daily",), min_coverage=1.0,
                required_checks=("calendar_verified", "panel_fresh", "fetch_closed")),
    _derived("xsection.scores", ("xsection.panel",),
             ("panel_fresh", "scores_baseline_rows")),
    _derived("xsection.nav", ("xsection.scores",), ("nav_parity",)),
    _derived("market.breadth", ("market.equity_daily",),
             ("target_date_valid", "coverage_valid"), "15:40"),
    _derived("sentiment.composite", ("market.breadth",), ("target_date_valid",), "16:00"),
    DatasetSpec("osc.decision", "symbol,trade_date",
                SourcePolicy(("production",), allow_mixed=False,
                             allow_stale_display=False),
                min_coverage=0.0),
    _derived("eod.research", ("market.breadth", "sentiment.composite"),
             ("breadth_ready", "hypothesis_ready"), "16:30"),
    _derived("ic.monitor", ("xsection.panel", "xsection.scores", "xsection.nav"),
             ("calendar_verified", "panel_fresh", "fetch_closed",
              "scores_baseline_rows", "nav_parity"), "17:30"),
)

DATASET_REGISTRY = {x.dataset_id: x for x in _DATASETS}


def get_dataset_spec(dataset_id: str) -> DatasetSpec | None:
    return DATASET_REGISTRY.get(str(dataset_id))


def require_dataset_spec(dataset_id: str) -> DatasetSpec:
    spec = get_dataset_spec(dataset_id)
    if spec is None:
        raise ContractError(f"unregistered_dataset:{dataset_id}")
    return spec
