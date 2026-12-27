# -*- coding: utf-8 -*-
"""板块轮动策略 · 掘金 MODE_BACKTEST 长周期回测启动器（2026-12-27）。

只调用 gm.api.run(mode=MODE_BACKTEST)，不触碰生产/实盘策略：
  · 回测 strategy_id 默认 = 终端项目 ID（842bcd59…，仅在 MODE_BACKTEST 下使用，不触碰实盘/模拟盘进程）；
  · 独立 run_dir（默认 t_io/validation/sector_rotation_gm_backtest_20261227/runs/...）；
  · token 仅从本机终端动态发现，不落盘；
  · 输入：schedule.json（PIT 信号日历）+ 策略文件快照；输出：run_dir/out/*。
"""
from __future__ import annotations
import argparse, datetime as dt, hashlib, json, os, shutil, sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STRATEGY_SRC = REPO / "execution" / "auto" / "sector_rotation_gm_backtest.py"
DEFAULT_SCHEDULE = REPO / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "schedule.json"
DEFAULT_RUN_ROOT = REPO / "t_io" / "validation" / "sector_rotation_gm_backtest_20261227" / "runs"
# 2026-12-27：GM 终端「我的策略→回测记录」按 /v3/backtests/<项目ID>/results 查询，
# 必须使用终端项目 ID（842bcd59…）跑 MODE_BACKTEST 才能在该策略下看到回测记录。
BACKTEST_ID = "842bcd59-013d-11f2-a35e-98fa9b8df5e7"


def _sha256(p: Path):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2018-10-01 09:00:00")
    ap.add_argument("--end", default="2026-12-23 15:10:00")
    ap.add_argument("--initial-cash", type=float, default=500000.0)
    ap.add_argument("--commission-ratio", type=float, default=0.0005954)
    ap.add_argument("--commission-unit", type=float, default=0.0)
    ap.add_argument("--slippage-ratio", type=float, default=0.0001)
    ap.add_argument("--match-mode", type=int, default=0)
    ap.add_argument("--adjust", default="PREV", choices=["PREV", "POST", "NONE"])
    ap.add_argument("--strategy-id", default=BACKTEST_ID)
    ap.add_argument("--max-slots", type=int, default=5)
    ap.add_argument("--slot-pct", type=float, default=0.20)
    ap.add_argument("--schedule", default=str(DEFAULT_SCHEDULE))
    ap.add_argument("--run-name", default="")
    a = ap.parse_args(argv)

    schedule = Path(a.schedule)
    if not schedule.exists():
        raise SystemExit("缺少信号日历: %s（先跑 scripts/experiment/sector_rotation_gm_backtest_prepare_20261227.py）" % schedule)
    if not STRATEGY_SRC.exists():
        raise SystemExit("缺少策略文件: %s" % STRATEGY_SRC)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    name = a.run_name or ("bt_%s_%s_%s" % (a.start[:10].replace("-", ""), a.end[:10].replace("-", ""), stamp))
    run_dir = DEFAULT_RUN_ROOT / name
    run_dir.mkdir(parents=True, exist_ok=True)
    out_dir = run_dir / "out"
    out_dir.mkdir(exist_ok=True)
    shutil.copy2(STRATEGY_SRC, run_dir / STRATEGY_SRC.name)
    shutil.copy2(schedule, run_dir / "schedule.json")
    cfg = {
        "schema": "sector-rotation-gm-backtest-config.v1",
        "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "start": a.start, "end": a.end, "initial_cash": a.initial_cash,
        "commission_ratio": a.commission_ratio, "commission_unit": a.commission_unit,
        "slippage_ratio": a.slippage_ratio, "match_mode": a.match_mode,
        "adjust": a.adjust, "strategy_id": a.strategy_id,
        "max_slots": a.max_slots, "slot_pct": a.slot_pct,
        "schedule_path": str(run_dir / "schedule.json"),
        "out_dir": str(out_dir),
        "strategy_snapshot": {"path": str(run_dir / STRATEGY_SRC.name), "sha256": _sha256(run_dir / STRATEGY_SRC.name)},
        "schedule_sha256": _sha256(run_dir / "schedule.json"),
    }
    cfg_fp = run_dir / "run_config.json"
    cfg_fp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.environ["SECTOR_ROTATION_BT_CONFIG"] = str(cfg_fp)
    os.environ["SUPERTRADER_ROOT"] = str(REPO)

    sys.path.insert(0, str(REPO))
    import gm.api as gm
    from core.market_data.gm_token import load_token
    token = load_token()
    if not token:
        raise SystemExit("无法获取掘金终端 token")
    adjust_map = {"PREV": gm.ADJUST_PREV, "POST": gm.ADJUST_POST, "NONE": gm.ADJUST_NONE}
    print("[runner] run_dir=%s strategy_id=%s %s ~ %s cash=%s comm=%s slip=%s match=%s" % (
        run_dir, a.strategy_id, a.start, a.end, a.initial_cash, a.commission_ratio,
        a.slippage_ratio, a.match_mode), flush=True)
    os.chdir(str(run_dir))
    sys.path.insert(0, str(run_dir))
    saved_argv = list(sys.argv)
    sys.argv = [saved_argv[0]]
    try:
        status = gm.run(
            strategy_id=a.strategy_id,
            filename=STRATEGY_SRC.name,
            mode=gm.MODE_BACKTEST,
            token=token,
            backtest_start_time=a.start,
            backtest_end_time=a.end,
            backtest_initial_cash=a.initial_cash,
            backtest_commission_ratio=a.commission_ratio,
            backtest_commission_unit=a.commission_unit,
            backtest_slippage_ratio=a.slippage_ratio,
            backtest_adjust=adjust_map[a.adjust],
            backtest_match_mode=a.match_mode,
        )
    finally:
        sys.argv = saved_argv
    finish = out_dir / "finish_summary.json"
    res = {"status": status if isinstance(status, (int, float, str, dict, list)) else str(status),
           "finish_exists": finish.exists(), "finished_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "run_dir": str(run_dir), "out_dir": str(out_dir)}
    (run_dir / "runner_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[runner] gm.run returned; finish_exists=%s" % finish.exists(), flush=True)
    return 0 if finish.exists() else 2


if __name__ == "__main__":
    raise SystemExit(main())
