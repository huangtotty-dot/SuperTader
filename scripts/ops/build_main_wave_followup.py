# -*- coding: utf-8 -*-
"""生成主升浪策略「每日后续股」历史快照（供 UI 选日期复盘）。

只读：t_io/cache/daily_kline/*.json、watchlist_concept.json、composite_temp.json。
只写：t_io/state/main_wave/followup/{YYYY-MM-DD}.json + index.json + latest.json。
自然前向交易信号仍由 GM 策略每日收盘扫描实时生成；本脚本只做历史回填用于复盘展示。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategies import main_wave as mw  # noqa: E402


def _trading_dates_until(end: str, days: int):
    # 优先用扩展研究面板的交易日历（与 daily_kline 一致，已排除 12-28 盘中形成根）
    p = ROOT / "t_io" / "validation" / "main_wave_timing_v06_20261228" / "ext_panel_ext_20261225.npz"
    ds = None
    if p.exists():
        try:
            import numpy as np
            z = np.load(p, allow_pickle=True)
            ds = [str(x) for x in z["dates"] if str(x) <= str(end)[:10]]
        except Exception:
            ds = None
    if not ds:
        # 回退：用 daily_kline 抽样日期并集
        counts = {}
        files = sorted((ROOT / "t_io" / "cache" / "daily_kline").glob("*.json"))
        for fp in files[::max(1, len(files) // 200)]:
            code = fp.stem
            if not (len(code) == 6 and code.isdigit() and code.startswith(("00", "30", "60", "68"))):
                continue
            try:
                rows = json.loads(fp.read_text(encoding="utf-8")).get("rows") or []
            except Exception:
                continue
            for r in rows:
                d = str(r.get("date", ""))[:10]
                if d and d <= str(end)[:10]:
                    counts[d] = counts.get(d, 0) + 1
        ds = sorted(d for d, n in counts.items() if n >= 20)
    return ds[-int(days):]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--end", default="2026-12-25", help="最新完整交易日")
    ap.add_argument("--days", type=int, default=120, help="回填最近 N 个交易日")
    ap.add_argument("--out", default=str(ROOT / "t_io" / "state" / "main_wave" / "followup"))
    a = ap.parse_args()
    t0 = time.time()
    targets = _trading_dates_until(a.end, a.days)
    if not targets:
        raise SystemExit("no trading dates")
    print(f"[mw-backfill] end={a.end} days={len(targets)} range={targets[0]}~{targets[-1]}", flush=True)
    fix = mw.build_followup(a.end, targets)
    comp_map = mw.load_comp()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    dates_written = []
    for dt in targets:
        stocks = fix["stocks_by_date"].get(dt, [])
        payload = mw.make_followup_payload(dt, stocks, comp=comp_map.get(dt),
                                           universe_n=fix["universe_n"],
                                           trigger_n_today=fix["triggers_by_date"].get(dt, 0))
        (out / f"{dt}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        dates_written.append(dt)
        if dt in (targets[0], targets[-1]) or len(dates_written) % 20 == 0:
            print(f"[mw-backfill] {dt} pool={payload['pool_stocks']} signal={payload['signal_n']} comp={payload['comp']}", flush=True)
    latest = json.loads((out / f"{dates_written[-1]}.json").read_text(encoding="utf-8"))
    (out / "latest.json").write_text(json.dumps(latest, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "index.json").write_text(json.dumps({
        "schema": "main-wave-followup-index.v1", "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dates": dates_written, "latest": dates_written[-1], "source": "backfill+live",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[mw-backfill] done {len(dates_written)} files elapsed={time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
