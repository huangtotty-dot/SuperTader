# -*- coding: utf-8 -*-
"""抓 2026-12-05 自动填充股的东财三级行业链，用于同类错挂普查（2026-12-06）。

背景：中洲特材（300963）暴露出 12-05 `unclassified_fill` 的通用缺陷——
当时只有 legacy `sector`（证监会/东财**一级**行业名），细化 token 匹配不到时
一律落到该一级行业的**默认三级**，而默认三级往往是窄类目：

    汽车制造业            → 汽车/底盘与传动/底盘结构        （含长安汽车等整车）
    电气机械和器材制造业  → 电力/电网设备/开关与成套设备    （含 LED、电池、家电）
    计算机、通信和其他电子设备制造业 → 消费电子/其他电子元件
    化学原料和化学制品制造业 → 化工/精细化工/基础与中间体   （含化肥、食品添加剂）
    专用设备制造业        → 机器人/智能装备与机床/自动化
    金属制品业/黑色金属   → 有色金属/其他材料与配套/钢铁与制品

本脚本对这些记录逐只抓东财「所属板块」（`push2.eastmoney.com/api/qt/slist/get?spt=3`，
keep-alive 复用，实测 ~0.06s/只），缓存到 `t_io/cache/em_boards_20261206.json`，
输出 `t_io/validation/unclassified/autofill_boards_audit_20261206.json`：
  · em：东财行业链前三级（一级/二级/三级，EM 顺序偶有 Ⅱ/Ⅲ 倒置，原样保留）
  · cur：当前板块/三级
只读不写 watchlist。

用法：
    python stock_hunter/audit_autofill_boards_20261206.py            # 用缓存，缺的现抓
    python stock_hunter/audit_autofill_boards_20261206.py --refetch  # 全部重抓
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.market_data.http_pool import pooled_get          # noqa: E402
from core.market_data.codec import market_of               # noqa: E402

WL = ROOT / "stock_hunter" / "watchlist_concept.json"
CACHE = ROOT / "t_io" / "cache" / "em_boards_20261206.json"
OUT = ROOT / "t_io" / "validation" / "unclassified" / "autofill_boards_audit_20261206.json"
H = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
REGION_SUF = ("板块",)
CONCEPT_HINT = ("概念", "股", "融资融券", "深股通", "沪股通", "基金", "重仓", "减持",
                "增持", "回购", "破发", "破净", "低价", "小盘", "中盘", "大盘", "超跌",
                "高送转", "预增", "扭亏", "亏损", "ST", "标普", "富时", "MSCI")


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


def industry_chain(names):
    """取板块列表开头的行业链（到第一个地区/概念标记为止，最多 3 段）。"""
    out = []
    for n in names:
        if n.endswith(REGION_SUF) or any(h in n for h in CONCEPT_HINT):
            break
        out.append(n)
        if len(out) == 3:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refetch", action="store_true")
    args = ap.parse_args()

    wl = json.loads(WL.read_text(encoding="utf-8"))
    targets = {c: r for c, r in wl.items()
               if isinstance(r, dict) and r.get("unclassified_fill_20261205")}
    cache = {}
    if CACHE.exists() and not args.refetch:
        cache = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"目标 {len(targets)} 只；缓存已有 {len([c for c in targets if c in cache])}")

    todo = [c for c in targets if c not in cache]
    t0 = time.time()
    for i, code in enumerate(todo, 1):
        cache[code] = fetch(code)
        if i % 50 == 0:
            print(f"  {i}/{len(todo)}  {time.time()-t0:.0f}s", flush=True)
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    empty = [c for c in targets if not cache.get(c)]
    rows = []
    for code, r in sorted(targets.items()):
        rows.append({
            "code": code, "name": r.get("name"),
            "legacy": (r.get("sector") or "").split("|")[0],
            "cur": f"{r.get('category1')}/{r.get('concept1')}",
            "em_all": cache.get(code) or [],
            "em": industry_chain(cache.get(code) or []),
        })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "n": len(rows), "empty": empty, "rows": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"写入 {OUT}（{len(rows)} 行，空 {len(empty)}）")


if __name__ == "__main__":
    main()
