# -*- coding: utf-8 -*-
"""数据链 DAG 的最小契约：显式依赖、稳定拓扑序和可审计阻断原因。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DagNode:
    name: str
    requires: tuple[str, ...] = ()
    critical: bool = True
    group: str = "core"

    def to_dict(self) -> dict:
        return {"name": self.name, "requires": list(self.requires),
                "critical": bool(self.critical), "group": self.group}


def validate_dag(nodes) -> tuple[DagNode, ...]:
    """校验唯一性、依赖存在性和无环性，并返回稳定拓扑序。

    同等就绪的节点保持声明顺序，避免重构无意改变旧链执行次序。
    任何契约错误都在模块加载/测试阶段直接暴露，不做静默修复。
    """
    declared = tuple(nodes)
    names = [node.name for node in declared]
    if not declared or any(not name for name in names):
        raise ValueError("dag_node_name_required")
    if len(set(names)) != len(names):
        raise ValueError("dag_duplicate_node")
    known = set(names)
    for node in declared:
        if len(set(node.requires)) != len(node.requires):
            raise ValueError(f"dag_duplicate_dependency:{node.name}")
        missing = sorted(set(node.requires) - known)
        if missing:
            raise ValueError(f"dag_unknown_dependency:{node.name}:{','.join(missing)}")
        if node.name in node.requires:
            raise ValueError(f"dag_self_dependency:{node.name}")
        if node.group not in {"core", "shadow", "optional"}:
            raise ValueError(f"dag_unknown_group:{node.name}:{node.group}")

    pending = list(declared)
    ordered: list[DagNode] = []
    completed: set[str] = set()
    while pending:
        ready = next((node for node in pending
                      if all(dep in completed for dep in node.requires)), None)
        if ready is None:
            raise ValueError("dag_cycle:" + ",".join(node.name for node in pending))
        ordered.append(ready)
        completed.add(ready.name)
        pending.remove(ready)
    return tuple(ordered)


def dependency_blockers(node: DagNode, completed: set[str]) -> tuple[str, ...]:
    """只把已成功完成的依赖视为就绪；失败/not_run 会沿 DAG 向下传播。"""
    return tuple(dep for dep in node.requires if dep not in completed)
