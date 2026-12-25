# -*- coding: utf-8 -*-
"""只读审计 GM 参数单源化与监控/GM regime 兼容投影。

不导入生产 ``config.py``，不导入 ``gm.api``，不访问网络或生产状态目录。
唯一执行的是无 I/O 的 ``core/index_regime_params.py``；其余源码均以 AST 检查。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
CANONICAL_PATH = ROOT / "core" / "index_regime_params.py"
GM_PARAMS_PATH = ROOT / "execution" / "auto" / "_gm" / "config" / "params.py"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _defined_names(path: Path) -> set[str]:
    names = set()
    for node in _tree(path).body:
        if isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _literal_dict(path: Path, name: str) -> dict[str, Any]:
    for node in _tree(path).body:
        target = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        if isinstance(target, ast.Name) and target.id == name:
            if not isinstance(value, ast.Dict):
                raise AssertionError(f"{path}:{node.lineno} {name} 必须是静态字典字面量")
            return ast.literal_eval(value)
    raise AssertionError(f"{path} 缺少顶层参数字典 {name}")


def _import_source(path: Path, local_name: str) -> str | None:
    """返回顶层 ``from X import Y as local_name`` 的 ``X.Y``，其余写法返回 None。"""
    for node in _tree(path).body:
        if not isinstance(node, ast.ImportFrom):
            continue
        for alias in node.names:
            bound = alias.asname or alias.name
            if bound == local_name:
                return f"{node.module}.{alias.name}"
    return None


def _load_canonical(path: Path):
    # 固定唯一模块名，不注册进 sys.modules；该文件无 import / I/O，适合离线审计。
    spec = importlib.util.spec_from_file_location("_gm_param_canonical_audit", str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载纯参数模块: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stable_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def audit_parameters(root: Path = ROOT) -> dict[str, Any]:
    root = Path(root)
    canonical_path = root / "core" / "index_regime_params.py"
    gm_path = root / "execution" / "auto" / "_gm" / "config" / "params.py"
    config_path = root / "config.py"
    full_path = root / "analysis" / "index_regime.py"
    errors: list[str] = []

    canonical = _load_canonical(canonical_path)
    defaults = dict(canonical.INDEX_REGIME_DEFAULT_PARAMS)
    monitor = dict(canonical.MONITOR_INDEX_REGIME_PARAMS)
    gm_regime = dict(canonical.GM_INDEX_REGIME_PARAMS)
    monitor_only = set(canonical.MONITOR_ONLY_PARAM_KEYS)
    e5_source = set(canonical.E5_SOURCE_PARAM_KEYS)

    expected_monitor = {k: v for k, v in defaults.items() if k not in monitor_only}
    expected_gm = {k: v for k, v in expected_monitor.items() if k not in e5_source}
    if monitor != expected_monitor:
        errors.append("监控 regime 投影不等于唯一真源减去监控独有键")
    if gm_regime != expected_gm:
        errors.append("GM regime 投影不等于监控投影减去 E5 数据源键")
    if monitor_only & e5_source:
        errors.append("监控独有键与 E5 数据源键分组重叠")

    gm_params = _literal_dict(gm_path, "PARAMS")
    osc = {k: v for k, v in gm_params.items() if k.startswith("osc_")}
    non_osc = set(gm_params) - set(osc)
    if non_osc != {"commission_ratio"}:
        errors.append(f"GM PARAMS 含非 OSC 活跃键: {sorted(non_osc)}")
    if not osc:
        errors.append("GM PARAMS 缺少 OSC 参数")

    gm_names = _defined_names(gm_path)
    legacy_tables = sorted(gm_names & {
        "STOCK_PARAMS", "INDEX_INTRADAY_PARAMS", "SENTIMENT_PARAMS",
    })
    if legacy_tables:
        errors.append(f"GM 旧做 T/空占位参数表复活: {legacy_tables}")

    wiring = {
        "config.INDEX_REGIME_PARAMS": _import_source(config_path, "INDEX_REGIME_PARAMS"),
        "analysis.IR_DEFAULT_PARAMS": _import_source(full_path, "IR_DEFAULT_PARAMS"),
        "gm.INDEX_REGIME_PARAMS": _import_source(gm_path, "INDEX_REGIME_PARAMS"),
    }
    expected_wiring = {
        "config.INDEX_REGIME_PARAMS":
            "core.index_regime_params.MONITOR_INDEX_REGIME_PARAMS",
        "analysis.IR_DEFAULT_PARAMS":
            "core.index_regime_params.INDEX_REGIME_DEFAULT_PARAMS",
        "gm.INDEX_REGIME_PARAMS":
            "core.index_regime_params.GM_INDEX_REGIME_PARAMS",
    }
    if wiring != expected_wiring:
        errors.append(f"参数兼容投影接线漂移: {wiring!r}")

    # 手动做 T 是独立策略，清理 GM 副本时不得误删根目录真源。
    for name in ("PARAMS", "STOCK_PARAMS"):
        try:
            if not _literal_dict(config_path, name):
                errors.append(f"手动侧 {name} 为空")
        except AssertionError as exc:
            errors.append(str(exc))

    return {
        "schema": "gm-param-single-source.v1",
        "osc": osc,
        "commission_ratio": gm_params.get("commission_ratio"),
        "regime_defaults": defaults,
        "monitor_regime": monitor,
        "gm_regime": gm_regime,
        "counts": {"osc": len(osc), "defaults": len(defaults),
                   "monitor": len(monitor), "gm_regime": len(gm_regime)},
        "hashes": {"osc": _stable_hash(osc), "defaults": _stable_hash(defaults),
                   "monitor": _stable_hash(monitor), "gm_regime": _stable_hash(gm_regime)},
        "wiring": wiring,
        "legacy_tables": legacy_tables,
        "errors": errors,
    }


def _jsonable(result: dict[str, Any]) -> dict[str, Any]:
    # 所有值均为 JSON 可序列化字面量；排序保证重复运行输出逐字节稳定。
    return json.loads(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))


def render_markdown(result: dict[str, Any]) -> str:
    counts = result["counts"]
    lines = [
        "# GM 参数单源化审计",
        "",
        "> 只读离线审计；未导入生产 config、gm.api，未访问网络或生产状态目录。",
        "",
        f"- OSC：**{counts['osc']}** 项；参数 hash：`{result['hashes']['osc']}`。",
        f"- regime 唯一真源：**{counts['defaults']}** 项；监控投影 **{counts['monitor']}** 项；GM 投影 **{counts['gm_regime']}** 项。",
        f"- `commission_ratio`：`{result['commission_ratio']!r}`。",
        f"- 旧 GM 参数表：`{result['legacy_tables']}`。",
        "",
        "## 兼容投影",
        "",
    ]
    lines.extend(f"- `{key}` ← `{value}`" for key, value in sorted(result["wiring"].items()))
    lines.extend(["", "## 结论", ""])
    if result["errors"]:
        lines.extend(f"- FAIL：{error}" for error in result["errors"])
    else:
        lines.append("- PASS：单源接线、投影边界与手动侧独立真源均通过。")
    return "\n".join(lines) + "\n"


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="写入报告；默认输出到 stdout")
    parser.add_argument("--json", action="store_true", help="输出确定性 JSON")
    args = parser.parse_args(list(argv) if argv is not None else None)
    result = audit_parameters()
    text = (json.dumps(_jsonable(result), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            if args.json else render_markdown(result))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
