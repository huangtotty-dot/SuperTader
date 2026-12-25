# -*- coding: utf-8 -*-
"""OSC 完整生产逻辑 · 掘金 MODE_BACKTEST 长期离线回测启动器（2026-12-19）。

边界：
  · 只调用 `gm.api.run(..., mode=MODE_BACKTEST)`，绝不触碰 MODE_LIVE；
  · 每次运行独立输出目录（默认 t_io/validation/osc_full_gm_backtest_20261219/runs/...）；
  · 在 sandbox 内复制只读参考输入，生产账本/事件桥/通知/持仓真源零写入；
  · token 只从本机终端动态发现，不落盘。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
AUTO = REPO / "execution" / "auto"
STRATEGY_SRC = AUTO / "osc_full_gm_backtest_strategy.py"
DEFAULT_OUT_ROOT = REPO / "t_io" / "validation" / "osc_full_gm_backtest_20261219" / "runs"
PRODUCTION_STRATEGY_ID = "95e85ee3-a287-11f1-9a76-98fa9b8df5e7"

REFERENCE_INPUTS = [
    ("t_io/rotation/industry_map.csv", True),
    ("stock_hunter/watchlist_concept.json", True),
    ("t_io/cache/daily_kline/index_sh000001.json", True),
    ("t_io/index_regime/composite_temp.json", True),
    ("stock_hunter/history/daily_summary.json", False),
]

CODE_GLOBS = [
    "execution/auto/osc_full_gm_backtest_strategy.py",
    "execution/auto/gm_main.py",
    "execution/auto/oversold_gap_confirm/*.py",
    "execution/auto/framework/*.py",
    "execution/auto/_gm/config/params.py",
    "execution/auto/_gm/analysis/index_regime.py",
    "core/index_regime_params.py",
    "core/board_index.py",
    "core/osc_gap_pit1.py",
    "core/osc_full_hold_shadow.py",
    "core/osc_exit_shadow.py",
    "config/auto_pool.py",
]


def _sha256(path: Path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _inside(child: Path, parent: Path):
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except Exception:
        return False


def _copy_reference_inputs(sandbox: Path):
    copied = {}
    for rel, required in REFERENCE_INPUTS:
        src = REPO / rel
        dst = sandbox / rel
        if not src.exists():
            if required:
                raise FileNotFoundError("missing required reference input: %s" % src)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied[rel] = {"src": str(src), "dst": str(dst), "sha256": _sha256(dst),
                       "size": dst.stat().st_size}
    return copied


def _code_hashes():
    out = {}
    for pat in CODE_GLOBS:
        for p in sorted(REPO.glob(pat)):
            if p.is_file() and "__pycache__" not in str(p):
                out[str(p.relative_to(REPO)).replace("\\", "/")] = {
                    "sha256": _sha256(p), "size": p.stat().st_size}
    return out


def main():
    ap = argparse.ArgumentParser(description="OSC full-logic GM MODE_BACKTEST runner")
    ap.add_argument("--start", default="2026-06-22 09:25:00")
    ap.add_argument("--end", default="2026-12-18 15:30:00")
    ap.add_argument("--initial-cash", type=float, default=200000.0)
    ap.add_argument("--commission-ratio", type=float, default=0.00015)
    ap.add_argument("--commission-unit", type=float, default=0.0)
    ap.add_argument("--slippage-ratio", type=float, default=0.0001)
    ap.add_argument("--match-mode", type=int, default=1)
    ap.add_argument("--adjust", default="PREV", choices=["PREV", "POST", "NONE"])
    ap.add_argument("--strategy-id", default=PRODUCTION_STRATEGY_ID)
    ap.add_argument("--run-name", default="")
    ap.add_argument("--run-dir", default="")
    ap.add_argument("--allow-production-strategy-id", action="store_true",
                    help="确认允许使用生产策略 ID 跑离线回测（用户已明确选择）")
    args = ap.parse_args()

    if not STRATEGY_SRC.exists():
        raise FileNotFoundError(STRATEGY_SRC)
    sid_norm = args.strategy_id.strip().lower()
    if sid_norm == PRODUCTION_STRATEGY_ID and not args.allow_production_strategy_id:
        raise SystemExit("拒绝：--strategy-id 为生产策略 ID；如已获授权请显式加 "
                         "--allow-production-strategy-id（不会停止/重启生产进程）")

    if args.run_dir:
        run_dir = Path(args.run_dir).resolve()
        if not _inside(run_dir, DEFAULT_OUT_ROOT):
            raise SystemExit("run_dir 必须在 %s 下" % DEFAULT_OUT_ROOT)
    else:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        name = args.run_name or ("full_%s_%s_%s" % (
            args.start[:10].replace("-", ""), args.end[:10].replace("-", ""), stamp))
        run_dir = DEFAULT_OUT_ROOT / name
    run_dir.mkdir(parents=True, exist_ok=True)
    sandbox = run_dir / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    book_dir = sandbox / "t_io" / "state" / "weak_strong_book"
    book_dir.mkdir(parents=True, exist_ok=True)

    refs = _copy_reference_inputs(sandbox)
    code_hashes = _code_hashes()
    # snapshot strategy file into run dir for gm.run import & exact audit
    shutil.copy2(STRATEGY_SRC, run_dir / STRATEGY_SRC.name)
    strategy_hash = _sha256(run_dir / STRATEGY_SRC.name)

    # gm.api constants
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    import gm.api as gm
    adjust_map = {"PREV": gm.ADJUST_PREV, "POST": gm.ADJUST_POST, "NONE": gm.ADJUST_NONE}
    adjust_value = adjust_map[args.adjust]

    config = {
        "schema": "osc-full-gm-backtest-run.v1",
        "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "repo_root": str(REPO),
        "run_dir": str(run_dir),
        "sandbox_root": str(sandbox),
        "book_dir": str(book_dir),
        "start": args.start,
        "end": args.end,
        "strategy_id": args.strategy_id,
        "strategy_id_canonical_lower": sid_norm,
        "is_production_strategy_id": sid_norm == PRODUCTION_STRATEGY_ID,
        "initial_cash": args.initial_cash,
        "commission_ratio": args.commission_ratio,
        "commission_unit": args.commission_unit,
        "slippage_ratio": args.slippage_ratio,
        "match_mode": args.match_mode,
        "adjust": args.adjust,
        "adjust_enum": int(adjust_value),
        "reference_inputs": refs,
        "code_hashes": code_hashes,
        "strategy_snapshot": {"path": str(run_dir / STRATEGY_SRC.name), "sha256": strategy_hash},
        "mode": "MODE_BACKTEST",
    }
    cfg_path = run_dir / "run_config.json"
    cfg_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    os.environ["SUPERTRADER_ROOT"] = str(sandbox)
    os.environ["OSC_FULL_BT_CONFIG"] = str(cfg_path)
    os.environ["OSC_INDUSTRY_MAP_FP"] = str(sandbox / "t_io" / "rotation" / "industry_map.csv")
    os.environ["OSC_CALENDAR_FP"] = str(sandbox / "t_io" / "cache" / "daily_kline" / "index_sh000001.json")

    from core.market_data.gm_token import load_token
    token = load_token()
    if not token:
        raise SystemExit("无法获取掘金终端 token")
    # token 绝不写入文件/日志
    print("[runner] run_dir=%s" % run_dir, flush=True)
    print("[runner] strategy_id=%s (production_id=%s) %s ~ %s" % (
        args.strategy_id, sid_norm == PRODUCTION_STRATEGY_ID, args.start, args.end), flush=True)
    print("[runner] cash=%s comm=%s slip=%s match=%s adjust=%s" % (
        args.initial_cash, args.commission_ratio, args.slippage_ratio,
        args.match_mode, args.adjust), flush=True)

    sys.path.insert(0, str(run_dir))
    os.chdir(str(run_dir))
    for _stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(_stream, "reconfigure"):
                _stream.reconfigure(errors="replace")
        except Exception:
            pass
    saved_argv = list(sys.argv)
    sys.argv = [saved_argv[0]]
    try:
        status = gm.run(
            strategy_id=args.strategy_id,
            filename=STRATEGY_SRC.name,
            mode=gm.MODE_BACKTEST,
            token=token,
            backtest_start_time=args.start,
            backtest_end_time=args.end,
            backtest_initial_cash=args.initial_cash,
            backtest_commission_ratio=args.commission_ratio,
            backtest_commission_unit=args.commission_unit,
            backtest_slippage_ratio=args.slippage_ratio,
            backtest_adjust=adjust_value,
            backtest_match_mode=args.match_mode,
        )
    finally:
        sys.argv = saved_argv
    print("[runner] gm.run returned status=%r" % (status,), flush=True)
    finish = run_dir / "finish_summary.json"
    print("[runner] finish_summary_exists=%s path=%s" % (finish.exists(), finish), flush=True)
    (run_dir / "runner_result.json").write_text(json.dumps({
        "status": status if isinstance(status, (int, float, str, dict, list)) else str(status),
        "finish_summary_exists": finish.exists(),
        "finished_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if finish.exists() else 2


if __name__ == "__main__":
    raise SystemExit(main())
