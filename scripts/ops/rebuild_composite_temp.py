# -*- coding: utf-8 -*-
"""重建并版本化 ``t_io/index_regime/composite_temp.json``。

综合温度口径保持 2026-12-04 已上线版本：分项 MA3，权重 0.37/0.33/0.30。
原投机温度 MA5 仍是 ``h_hypothesis_daily.py`` 的独立实验臂；本模块不改它，
也不把两条序列拼接或按结果择优。

主文件维持既有 ``{date: record}`` 格式，避免破坏 OSC/研究消费者；新增同目录
``composite_temp.meta.json`` 保存代码 SHA、输入数据 SHA、序列 SHA 和当日 NA 状态。
缺数行会保留为 None/NA，不再通过丢弃该行让旧值看起来像最新值。

运行：python scripts/ops/rebuild_composite_temp.py [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TARGET_NAME = os.path.join("t_io", "index_regime", "composite_temp.json")
COMPOSITE_VERSION = "composite_ma3_w037_033_030_v1"
ORIGINAL_VERSION = "speculation_ma5_w050_030_020_v1"


def _sha256(fp: Path) -> str:
    h = hashlib.sha256()
    with fp.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def file_version(fp, root=None) -> dict:
    """可复核的文件版本；不存在是显式状态，不能省略后假装已冻结。"""
    p = Path(fp)
    out = {"path": str(p), "exists": p.is_file()}
    if root is not None:
        try:
            out["path"] = str(p.resolve().relative_to(Path(root).resolve())).replace("\\", "/")
        except (OSError, ValueError):
            pass
    if not out["exists"]:
        return out
    st = p.stat()
    out.update({"bytes": st.st_size, "mtime_ns": st.st_mtime_ns,
                "sha256": _sha256(p)})
    return out


def atomic_json(fp, payload) -> None:
    """同目录临时文件 + replace；失败不向调用方谎报成功。"""
    p = Path(fp)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _number(value):
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def build_snapshot(as_of=None, loader=None) -> list[dict]:
    """从 GUI 的单一综合口径取数，再按 as-of 截断；本函数自身不触网。

    GUI 的所有滚动窗口只向后看；这里仍在输出前硬截断，保证历史重建不会落未来行。
    测试通过 ``loader`` 注入离线序列，不读取生产缓存。
    """
    if loader is None:
        import gui
        loader = gui.Api().load_market_sentiment
    rows = (loader(1200) or {}).get("series") or []
    day = str(as_of)[:10] if as_of else None
    out = []
    for row in rows:
        d = str((row or {}).get("date") or "")[:10]
        if len(d) != 10 or (day and d > day):
            continue
        rec = dict(row)
        rec["date"] = d
        out.append(rec)
    return sorted(out, key=lambda r: r["date"])


def _record(row: dict) -> dict:
    u, n = _number(row.get("up")), _number(row.get("dn"))
    ratio = _number(row.get("up_ratio"))
    if ratio is None and u is not None and n is not None and u + n > 0:
        ratio = round(100.0 * u / (u + n), 1)
    return {
        "sent_ma": _number(row.get("sent_ma")),
        "t2_ma": _number(row.get("t2_ma") if "t2_ma" in row else row.get("breadth_temp")),
        "up_ratio": ratio,
        "vol_temp": _number(row.get("vol_temp")),
        "comp": _number(row.get("comp") if "comp" in row else row.get("comp_temp")),
    }


def _provenance(root: Path, as_of, out: dict, producer) -> dict:
    series_raw = json.dumps(out, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False).encode("utf-8")
    producer = Path(producer) if producer else Path(__file__).resolve()
    hypothesis = root / "scripts" / "experiment" / "h_hypothesis_daily.py"
    gui_fp = root / "gui.py"
    code = {
        "composite_producer": file_version(producer, root),
        "gui_formula": file_version(gui_fp, root),
        "original_hypothesis_producer": file_version(hypothesis, root),
    }
    inputs = {}
    for name, rel in {
        "breadth": "t_io/cache/breadth_daily.json",
        "ths_limit": "t_io/index_regime/e5_ths_cache.json",
        "local_limit": "t_io/cache/sentiment_local.json",
        "sh_turnover": "t_io/cache/daily_kline/index_sh000001.json",
        "sz_turnover": "t_io/cache/daily_kline/index_sz399001.json",
        "tdx_turnover": "t_io/tdx/tdx_daily.parquet",
    }.items():
        inputs[name] = file_version(root / rel, root)
    dates = sorted(out)
    na_days = [d for d in dates if out[d].get("comp") is None]
    # 未显式传 as_of 时，目标就是本次序列的末日；末日 NA 不能冒报 ready。
    target_day = str(as_of)[:10] if as_of else (dates[-1] if dates else None)
    target_record = out.get(target_day) if target_day else None
    target_status = ("missing" if target_record is None else
                     "ready" if target_record.get("comp") is not None else "na")
    return {
        "schema": 2,
        "as_of": target_day,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready" if target_status == "ready" else "partial_na",
        "target_status": target_status,
        "target": target_record,
        "rows": {"total": len(out), "valid_comp": len(out) - len(na_days),
                 "na_comp": len(na_days), "first": dates[0] if dates else None,
                 "last": dates[-1] if dates else None, "na_dates": na_days},
        "series_file": TARGET_NAME.replace("\\", "/"),
        "series_sha256": hashlib.sha256(series_raw).hexdigest(),
        "code_versions": code,
        "input_versions": inputs,
        "arms": {
            "original": {
                "version": ORIGINAL_VERSION,
                "producer": "scripts/experiment/h_hypothesis_daily.py",
                "field": "sent_ma", "smooth_days": 5, "min_periods": 3,
                "weights": {"touch_pct": 0.5, "inverse_zb_pct": 0.3,
                            "inverse_dt_pct": 0.2},
                "code_sha256": code["original_hypothesis_producer"].get("sha256"),
                "mixing_allowed": False,
            },
            "composite": {
                "version": COMPOSITE_VERSION,
                "producer": str(code["composite_producer"]["path"]),
                "field": "comp", "component_smooth_days": 3,
                "component_min_periods": 2,
                "weights": {"limit": 0.37, "breadth": 0.33, "volume": 0.30},
                "code_sha256": code["composite_producer"].get("sha256"),
                "gui_code_sha256": code["gui_formula"].get("sha256"),
                "mixing_allowed": False,
            },
        },
        "missing_policy": "目标日缺数保持 missing/NA；禁止用旧值冒充当日或跨实验臂择优",
    }


def persist_series(rows, root=ROOT, as_of=None, producer=None, backup=False) -> dict:
    """统一写入口：保留 NA 行、原子写主文件，并写同批版本元数据。"""
    root = Path(root)
    out = {}
    for row in rows or []:
        d = str((row or {}).get("date") or "")[:10]
        if len(d) == 10:
            out[d] = _record(row)
    if not out:
        raise RuntimeError("没有可写入的综合温度行（检查情绪缓存）")
    target = root / TARGET_NAME
    meta_target = target.with_name("composite_temp.meta.json")
    if backup and target.exists():
        bak = target.with_name(target.name + ".bak_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
        shutil.copy2(target, bak)
    meta = _provenance(root, as_of, out, producer)
    atomic_json(target, out)
    atomic_json(meta_target, meta)
    return {"status": meta["status"], "target_status": meta["target_status"],
            "as_of": meta["as_of"], "n_rows": len(out),
            "last": meta["rows"]["last"], "series_sha256": meta["series_sha256"],
            "series_path": str(target), "meta_path": str(meta_target), "metadata": meta}


def rebuild(as_of=None, root=ROOT, loader=None, backup=False) -> dict:
    return persist_series(build_snapshot(as_of=as_of, loader=loader), root=root,
                          as_of=as_of, producer=Path(__file__).resolve(), backup=backup)


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", default=None, help="历史硬截断日 YYYY-MM-DD")
    ap.add_argument("--no-backup", action="store_true")
    args = ap.parse_args(argv)
    result = rebuild(as_of=args.date, backup=not args.no_backup)
    print(json.dumps({k: v for k, v in result.items() if k != "metadata"},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
