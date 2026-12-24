# -*- coding: utf-8 -*-
"""测试专用：检测生产树被修改，供统一回归入口 fail-closed。

这是**回归后验审计**，不是操作系统沙箱，也不宣称能阻止恶意代码瞬时写盘后恢复。
它捕获正常测试/导入子进程留下的文件创建、删除、size 或 mtime_ns 变化。
直接 unittest 调用另由静态生产写路径守卫约束；统一回归必须启用本审计。
"""
from __future__ import annotations

import os
from pathlib import Path
import re

# 测试自身的临时产物、解释器缓存和 VCS 不属于生产数据。
_IGNORED_DIRS = {".git", ".agent_tmp", ".pytest_cache", "__pycache__",
                 "node_modules", ".venv", "venv", "tests"}
# 2026-12-24 无测试 6 秒对照实测：watcher/quote_bus 仍由外部活跃进程更新。
# 仅这些精确运行文件可并列记录；其余生产文件（包括其他日志）没有豁免。
_EXTERNAL_RUNTIME_FILES = {"t_io/bridge/watcher_heartbeat.json",
                           "t_io/state/quote_bus.json",
                           "t_io/logs/gui_freeze.log",
                           # gui.py 的展示快照和浏览器主动诊断；不扩到其他缓存/日志。
                           "t_io/cache/overview_snapshots/indices.json",
                           "t_io/logs/gui_client_diag.jsonl"}
_DAILY_TRADER_LOG = re.compile(r"t_io/logs/t_trader_sys_\d{4}-\d{2}-\d{2}\.log$")


def _is_external_runtime_file(rel: str) -> bool:
    # QuoteBus 原子替换可能遗留同进程 tmp；与已登记的共享档同属一个写者。
    return (rel in _EXTERNAL_RUNTIME_FILES
            or rel.startswith("t_io/state/quote_bus.json.tmp.")
            or bool(_DAILY_TRADER_LOG.fullmatch(rel)))


def capture_production_tree(root: Path) -> tuple[dict[str, tuple[int, int, int]], list[str]]:
    root = Path(root).resolve()
    out: dict[str, tuple[int, int, int]] = {}
    errors: list[str] = []

    def walk(directory: Path, prefix: str):
        try:
            entries = sorted(os.scandir(directory), key=lambda x: x.name)
        except OSError as exc:
            errors.append(f"{prefix or '.'}:{type(exc).__name__}")
            return
        for entry in entries:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in _IGNORED_DIRS:
                        walk(Path(entry.path), rel)
                elif entry.is_file(follow_symlinks=False) and not entry.name.endswith(".pyc"):
                    st = entry.stat(follow_symlinks=False)
                    out[rel.replace(os.sep, "/")] = (int(st.st_mode), int(st.st_size),
                                                    int(st.st_mtime_ns))
            except OSError as exc:
                errors.append(f"{rel}:{type(exc).__name__}")

    walk(root, "")
    return out, sorted(errors)


def diff_production_tree(before, after) -> dict[str, list[str]]:
    old, old_errors = before
    new, new_errors = after
    changed = {"created": sorted(set(new) - set(old)),
               "deleted": sorted(set(old) - set(new)),
               "modified": sorted(k for k in set(old) & set(new) if old[k] != new[k])}
    external = sorted({p for paths in changed.values() for p in paths
                       if _is_external_runtime_file(p)})
    return {kind: [p for p in paths if not _is_external_runtime_file(p)]
            for kind, paths in changed.items()} | {
                "read_errors": sorted(set(old_errors) | set(new_errors)),
                "external_concurrent": external}


class ProductionTreeGuard:
    """统一回归的上下文守卫；发现任何变化即给出非空违规映射。"""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.before = None
        self.violations: dict[str, list[str]] = {}

    def __enter__(self):
        self.before = capture_production_tree(self.root)
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.violations = diff_production_tree(
            self.before, capture_production_tree(self.root))
        return False

    @property
    def clean(self) -> bool:
        return not any(self.violations.get(kind) for kind in
                       ("created", "deleted", "modified", "read_errors"))

    def summary(self, limit=40) -> str:
        lines = []
        for kind, paths in self.violations.items():
            lines.append(f"{kind}: {len(paths)}")
            lines.extend(f"  {p}" for p in paths[:limit])
            if len(paths) > limit:
                lines.append(f"  ... {len(paths) - limit} more")
        return "\n".join(lines)
