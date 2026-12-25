import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from t_io.validation.factor_mining import ic_monitor as IM
from t_io.validation.factor_mining import ic_layer as IL

TARGET = pd.Timestamp("2026-12-15")
panel = pd.read_parquet(IM.PANEL_CKPT)
panel["date"] = pd.to_datetime(panel["date"])
universe = IM.load_universe(IM.PANEL_DIR)
factors = IM.compute_factor_series(panel)
mask = IM.build_tradable_mask(panel, factors, universe)
factors_f = IM.apply_filter(factors, mask)
fdf = IM.to_factor_frame(factors_f, "REV10")
fdf = fdf[fdf["date"] == TARGET]
m, gid, uniques = IL._merge_eval_frame(fdf, panel, (5,))
mt = m[m["date"] == TARGET] if not m.empty else m
rets = IL._forward_returns(panel, (5,))
rt = rets[rets["date"] == TARGET]
ev = IL.evaluate_factor(fdf, panel, horizons=(5,), min_coverage=IM.MIN_COVERAGE)
stats = ev[5]["buy_open"]
result = {
    "panel_dates": {str(d.date()): int((panel["date"] == d).sum())
                    for d in pd.bdate_range("2026-12-15", "2026-12-23")},
    "fdf_rows_target": int(len(fdf)),
    "fdf_finite_target": int(np.isfinite(fdf["value"].to_numpy(float)).sum()),
    "merged_rows": int(len(m)),
    "merged_target_rows": int(len(mt)),
    "merged_target_valid_buy_open": int(mt["buy_open_5"].notna().sum()) if len(mt) else 0,
    "returns_target_rows": int(len(rt)),
    "returns_target_valid_buy_open": int(rt["buy_open_5"].notna().sum()),
    "factor_symbols": sorted(fdf["symbol"].astype(str).unique())[:5],
    "panel_symbols": sorted(panel["symbol"].astype(str).unique())[:5],
    "ic_n_days": int(stats["n_days"]),
    "ic_series": {str(k): (None if pd.isna(v) else float(v))
                  for k, v in stats["ic_series"].items()},
}
print(json.dumps(result, ensure_ascii=False, indent=2))
