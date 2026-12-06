# -*- coding: utf-8 -*-
"""机器人板块全量核查：抓东财行业链，找「太杂」的来源（2026-12-06）。

owner：「机器人板块继续核查 我总觉得太杂了 不大对劲」。
机器人现有 389 只 = 原有 205 + 2026-12-05 `unclassified_fill` 自动填充 184。
自动填充只凭 legacy 一级行业名（专用设备制造业/通用设备制造业…）→ 默认三级
`智能装备与机床-自动化`，因此工程机械、电梯、油气装备、眼镜片、医疗设备都可能被卷进来。

本脚本抓 389 只的东财「所属板块」（slist/get，keep-alive，~0.3s/只），
缓存 `t_io/cache/em_robot_20261206.json`，输出分组清单
`t_io/validation/unclassified/robot_board_audit_20261206.json`。
只读不写 watchlist。

用法：
    python stock_hunter/audit_robot_board_20261206.py
"""
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.market_data.http_pool import pooled_get          # noqa: E402
from core.market_data.codec import market_of               # noqa: E402

WL = ROOT / "stock_hunter" / "watchlist_concept.json"
CACHE = ROOT / "t_io" / "cache" / "em_robot_20261206.json"
OUT = ROOT / "t_io" / "validation" / "unclassified" / "robot_board_audit_20261206.json"
H = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}


def fetch(code):
    secid = ("1." if market_of(code) == "SH" else "0.") + code
    path = ("/api/qt/slist/get?spt=3&fltt=2&invt=2&fields=f12,f14"
            f"&secid={secid}&pn=1&np=1&pz=100")
    for _ in range(2):
        try:
            d = (json.loads(pooled_get("push2.eastmoney.com", path, 2.5, H,
                                       encoding="utf-8")).get("data") or {})
            return [str(x.get("f14")).strip() for x in (d.get("diff") or [])
                    if str(x.get("f14") or "").strip()]
        except Exception:
            pass
    return []


def l3_of(r):
    """机器人槽的三级串（可能多段）。"""
    for i in range(1, 10):
        if r.get(f"category{i}") == "机器人":
            cons = [x for x in str(r.get(f"concept{i}") or "").split("|") if x]
            l3 = [x for x in cons if "-" in x]
            return "|".join(l3) if l3 else "(无三级)"
    return ""


def main():
    wl = json.loads(WL.read_text(encoding="utf-8"))
    mem = {c: r for c, r in wl.items()
           if isinstance(r, dict) and any(r.get(f"category{i}") == "机器人"
                                          for i in range(1, 10))}
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    todo = [c for c in mem if c not in cache]
    print(f"机器人成员 {len(mem)}，待抓 {len(todo)}", flush=True)
    t0 = time.time()
    for i, code in enumerate(todo, 1):
        cache[code] = fetch(code)
        if i % 50 == 0:
            print(f"  {i}/{len(todo)} {time.time()-t0:.0f}s", flush=True)
            CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    rows = []
    for code, r in sorted(mem.items(), key=lambda kv: kv[1].get("name") or ""):
        em = cache.get(code) or []
        # 行业链：去掉地区/概念噪声，只留开头到第 4 段
        chain = []
        for n in em:
            if n.endswith("板块") or any(h in n for h in
                                        ("概念", "股", "融资", "基金", "重仓", "增持",
                                         "减持", "回购", "破发", "低价", "小盘", "中盘",
                                         "大盘", "超跌", "预增", "扭亏", "亏损", "ST")):
                break
            chain.append(n)
            if len(chain) == 3:
                break
        rows.append({
            "code": code, "name": r.get("name"),
            "auto": bool(r.get("unclassified_fill_20261205")),
            "legacy": (r.get("sector") or "").split("|")[0],
            "em": chain, "l3": l3_of(r),
        })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "rows": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")

    # 汇总：以 EM 链的集合特征分组（用最长的行业名做键）
    grp = defaultdict(list)
    for x in rows:
        key = " / ".join(x["em"]) if x["em"] else "(空)"
        grp[key].append(x)
    print(f"\n不同行业链 {len(grp)} 组；写入 {OUT}", flush=True)
    for key, lst in sorted(grp.items(), key=lambda kv: -len(kv[1]))[:80]:
        n_auto = sum(1 for x in lst if x["auto"])
        print(f"  {len(lst):3d} (自动{n_auto:3d})  {key}  "
              f"例: {', '.join(x['name'] for x in lst[:5])}", flush=True)


if __name__ == "__main__":
    main()
