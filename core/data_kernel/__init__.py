# -*- coding: utf-8 -*-
"""本地数据控制面。

顶层保持轻量：不导入 pandas、数据源或任何生产状态，供 GUI／调度器安全复用。
"""

from .contracts import (  # noqa: F401
    Consumption,
    DataManifest,
    DataRequirement,
    DatasetSpec,
    Finality,
    NAReason,
    PartitionIssue,
    QualityStatus,
)
from .batch import DataBatch, PartitionDecision, PartitionPolicy, resolve_partitions  # noqa: F401
from .parallel import ParallelObservation, ParallelStore, RetirementProof  # noqa: F401
