# -*- coding: utf-8 -*-
"""板块轮动三大改进方向研究用 schedule 变体生成（2026-12-27）。

基于 v1.11 生产合并日历 `.agent_tmp/schedule_weak_core33_lowvol20.json`：
  1) core_global：主策略候选跨板块 core 优先：排序 (noncore?1:0, board_rank, -ret1, code)；
  2) strong_weak20：strong 区(comp>=60)恢复 stable 弱过滤 pct60/20>=0.2（v1.9 强势区为 0/0）；
  3) strong_weak40：strong 区恢复 R2 严格弱过滤 pct60/20>=0.4；
  4) strong_strict_only：strong 区仅保留 strict_only（relaxed_only=False）信号；
  防守信号不动；exit_by_date / exit_open_by_date 不动（全市场退出日历与买入选择独立）。
"""
from __future__ import annotations
import copy, json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / ".agent_tmp" / "schedule_weak_core33_lowvol20.json"
COMP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
OUTDIR = ROOT / ".agent_tmp"


def main():
    sched = json.loads(BASE.read_text(encoding="utf-8"))
    comp_raw = json.loads(COMP.read_text(encoding="utf-8"))
    comp = {str(k)[:10]: float(v["comp"]) for k, v in comp_raw.items()
            if isinstance(v, dict) and v.get("comp") is not None}

    def base_day_map():
        return {d: list(arr) for d, arr in (sched.get("buy_by_date") or {}).items()}

    variants = {}
    variants["core_global"] = base_day_map()
    for d, arr in variants["core_global"].items():
        defs = [x for x in arr if x.get("strategy") == "defense_weak"]
        mains = [x for x in arr if x.get("strategy") != "defense_weak"]
        mains.sort(key=lambda x: (0 if x.get("core") else 1, int(x.get("board_rank") or 99),
                                  -float(x.get("ret1") or 0.0), str(x.get("code") or "")))
        variants["core_global"][d] = mains + defs

    def strong_filter(mode):
        out = {}
        for d, arr in (sched.get("buy_by_date") or {}).items():
            kept = []
            for x in arr:
                if x.get("strategy") == "defense_weak":
                    kept.append(x); continue
                sd = str(x.get("signal_date") or "")[:10]
                cfg = comp.get(sd)
                strong = cfg is not None and cfg >= 60.0
                if strong:
                    if mode == "weak20":
                        p60 = x.get("pct_ret60_in_board"); p20 = x.get("pct_ret20_in_board")
                        if p60 is None or p20 is None or float(p60) < 0.2 or float(p20) < 0.2:
                            continue
                    elif mode == "weak40":
                        p60 = x.get("pct_ret60_in_board"); p20 = x.get("pct_ret20_in_board")
                        if p60 is None or p20 is None or float(p60) < 0.4 or float(p20) < 0.4:
                            continue
                    elif mode == "strict_only":
                        if x.get("relaxed_only"):
                            continue
                kept.append(x)
            if kept:
                out[d] = kept
        return out

    variants["strong_weak20"] = strong_filter("weak20")
    variants["strong_weak40"] = strong_filter("weak40")
    variants["strong_strict_only"] = strong_filter("strict_only")

    for name, bmap in variants.items():
        s2 = copy.deepcopy(sched)
        s2["buy_by_date"] = bmap
        s2.setdefault("meta", {})["research_variant"] = name
        fp = OUTDIR / f"schedule_variant_{name}.json"
        fp.write_text(json.dumps(s2, ensure_ascii=False), encoding="utf-8")
        n_main = sum(1 for arr in bmap.values() for x in arr if x.get("strategy") != "defense_weak")
        n_def = sum(1 for arr in bmap.values() for x in arr if x.get("strategy") == "defense_weak")
        # counts 2026 H1 strong removals
        print(name, "main", n_main, "def", n_def, "->", fp)


if __name__ == "__main__":
    main()
