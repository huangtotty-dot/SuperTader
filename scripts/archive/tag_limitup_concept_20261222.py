# -*- coding: utf-8 -*-
"""2026-12-22 涨停复盘 → 核对并调整/补齐选股猎手板块。

来源：owner 提供的 2026-12-22 涨停列表截图（31 只，与 breadth_2026-12-22 zt_count=31
一致；两张截图有重叠行）。31 只全部已在 watchlist_concept.json，无缺票。

口径：按截图涨停原因 + 公司公告/主营/公开资讯交叉核对：
  · 高确定性遗漏 → 追加新分类槽位（APPEND，只增不改）；
  · 已有分类内遗漏/细化 → EXTEND 追加概念（原概念保留在前）；
  · 明显错配 → ADJUST 在同一一级分类内改派概念（保留一级分类）；
  · 题材外延、占比极小/未量产、公司否认或既有审计已摘除 → SKIP_NOTE，只留报告不改库。
改前自动备份 watchlist_concept.json → backup/。

用法：
    python scripts/archive/tag_limitup_concept_20261222.py            # dry-run
    python scripts/archive/tag_limitup_concept_20261222.py --apply
"""
import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE / "scripts"))

from daily_recap_ingest import get_pairs, put_pairs  # noqa: E402

WL = BASE / "stock_hunter" / "watchlist_concept.json"
DESC_FP = BASE / "config" / "concept_desc.json"
MARK = "limitup_tag_20261222"

# ① 新分类槽位追加（已有分类不挪位/不重复）
APPEND = {
    # 机器人（结构件/自动化集成）
    "603352": [
        ("机器人", "智能装备与机床|智能装备与机床-自动化"),
        # 至信股份：子公司重庆衍数自动化做工业机器人工作站及智能制造集成，
        # 2026H1 机器人工作站及集成收入 1735 万元（占比 0.93%，虽小但真实业务）
    ],
    "301268": [
        ("机器人", "结构件与材料|结构件与材料-轻量化"),
        ("液冷", "冷板式液冷|冷板式液冷-液冷模组"),
        # 铭利达：精密压铸/铝型材结构件；2026 半年报明确液冷散热+机器人（含人形）
        # 为新赛道，客户送样/小批交付；液冷结构件/冷板/管路归冷板式液冷模组
    ],
    "603178": [
        ("机器人", "核心零部件-传动|核心零部件-传动-减速器"),
        ("液冷", "CDU与温控|CDU与温控-CDU柜"),
        # 圣龙股份：合资圣龙理研研发机器人关节驱动（无刷电机+行星齿轮减速器，
        # 样件/客户交流）；超充液冷油泵研发成功推广、电子泵/温控阀切入液冷
    ],
    "002101": [
        ("机器人", "结构件与材料|结构件与材料-轻量化"),
        ("低空经济", "材料与结构|材料与结构-结构件与精密件"),
        # 广东鸿图：2026-06 新增机器人概念（关节模组壳体/外壳精密结构件）；
        # 低空经济已实现飞行汽车电机壳体/机身结构件开发及定点，小鹏汇天为客户
    ],
    # 电池（第二增长曲线）
    "002662": [
        ("电池", "电池制造|电池制造-动力与储能电池"),
        # 峰璟股份：一期 2GWh 新型钛酸锂电池工程全面建设完成、产品下线并达
        # 批量生产状态（处客户洽谈），应用于新能源车动力与储能/AIDC
    ],
    # 农机/工程机械（橡胶履带应用）
    "001325": [
        ("大农业", "农机与农服|农机与农服-农机装备"),
        ("通用机械", "重型与搬运装备|重型与搬运装备-工程机械"),
        # 元创股份：橡胶履带国内市占率第一，为联合收割机/挖掘机/装载机等
        # 履带式农机与工程机械的行走部件配套（农机履带占营收 56.8%）
    ],
}

# ② 已有分类内追加二级/三级概念（原 concept 保留在前，只增不改）
EXTEND = {
    "000573": ("机器人", "核心零部件-传动|核心零部件-传动-丝杠"),
    # 粤宏远A：已完成收购金旺达 100% 股权（2026-12-16 工商变更）；金旺达
    # 主营精密直线导轨/滚珠丝杠/行星滚柱丝杠/减速机，原槽仅有二级「核心零部件-传动」，
    # 补三级「丝杠」；机器人相关微型丝杠收入占比不足 1%（风险已在报告注明）
    "603395": ("大农业", "农资与农药|农资与农药-氮肥"),
    # 红四方：主营复合肥+氮肥（尿素/脲铵氮肥/农用硫酸铵，尿素产能 30 万吨），
    # 原槽仅「磷复肥」，补「氮肥」；煤化工主槽保留（新疆煤制合成氨-尿素项目）
    "000908": ("医药", "中药|中药-中药制剂"),
    # 石药景峰：2026 重整后存量业务以中成药为主、化药为辅，研发平台以中药
    # 创新药为主；截图「中药创新药」；原创新药/化学制药槽保留
}

# ③ 一级分类内明显错配 → 同分类内改派概念（保留一级分类）
ADJUST = [
    {
        "code": "000736",
        "cat": "地产",
        "old_con": "住宅开发|住宅开发-民营与混合",
        "new_con": "商业地产与物业|商业地产与物业-物业与经纪",
        "reason": "中交发展（000736）：2025 重大资产重组剥离房地产开发，2026H1 "
                  "物业服务（含资产管理与运营）收入 7.56 亿元、占营收 97.26% "
                  "（在管面积 5860.78 万㎡），已从传统房企转型轻资产城市/交通服务；"
                  "截图轻资产运营+物业服务。2026-12-22 改派 地产/商业地产与物业-物业与经纪"
                  "（数据中心为轻资产新业态、未达披露标准，不单列云计算）。",
        "mark": "board_adjust_20261222_zhongjiao",
    },
    {
        "code": "603196",
        "cat": "电池",
        "old_con": "电解液与添加剂|电解液与添加剂-电解质与添加剂",
        "new_con": "辅材与结构件|辅材与结构件-其他辅材",
        "reason": "璞源材料（603196，原日播时尚）：2026 年收购四川茵地乐 71% 股权并表，"
                  "主营 PAA（聚丙烯酸）锂电池水性粘结剂（负极/隔膜/正极边涂粘结剂），"
                  "2026 前三季度粘结剂收入 7.02 亿元、占营收约 57%，为国内 PAA 负极"
                  "粘结剂市占率第一；粘结剂属电池辅材，非电解液添加剂。"
                  "2026-12-22 改派 电池/辅材与结构件-其他辅材（一级电池不变）。",
        "mark": "board_adjust_20261222_puyuan",
    },
]

# ④ 已核对但不调整/不追加（留报告）
SKIP_NOTE = {
    "603719": "良品铺子：大消费/休闲食品与烘焙-休闲食品准确；一品一链为供应链战略，IP/谷子非现有板块",
    "603777": "来伊份：休闲食品准确；12-21 已判 IP运营为门店品牌叙事、无独立 IP 业务证据，维持",
    "000795": "英洛华：有色金属/金属新材料-磁性材料准确（与金力永磁/中科三环同口径）；"
              "机器人磁材/执行器仍处送样验证、公司称未批量订单，不单列机器人",
    "000985": "大庆华科：石油/炼化与贸易-炼油化工准确（C5/C9 石油树脂+聚丙烯粉料）；"
              "石油树脂为炼化产品线，不另立化工槽；央企背景非板块",
    "002482": "广田集团：地产/建材与装饰-装饰工程准确；深投控增持+回购为护盘事件，非新板块",
    "002406": "远东传动：2026-10-24 已摘除「昇腾部件伙伴」（参股黄河信产为间接/公司否认直接合作），"
              "公司明确暂未开展人形机器人业务合作及产品供货；维持汽车/底盘与传动",
    "603080": "新疆火炬：燃气主业+机器人滚珠丝杠槽已存在（12-21 补齐）；"
              "燃气主槽与德龙汇能/洪通燃气同口径（化工/能源化工-石油与天然气），不调整",
    "603293": "埃泰克：汽车/汽车电子与安全-电子电气与座舱准确（车身域控/智能驾驶）",
    "603712": "七一二：军工/军工信息化与感知 + 商业航天/卫星通信设备与终端已齐全",
    "002918": "蒙娜丽莎：轻工制造/家居家具-家居准确（马可波罗/东鹏控股/帝欧水华同口径）；"
              "建筑陶瓷为产品材质，不迁地产建材",
    "605118": "力鼎光电：机器视觉/无人机光学/ARVR 为光学镜头应用延伸（12-21 已判），"
              "维持消费电子/光学与显示-光学元件与镜头",
    "603677": "奇精机械：机器人减速器钢轮 2026-10-27 审计已摘除（小批交样未量产）；"
              "光模块零部件/结构件 2026Q4 才小批试产、无收入贡献；均不新增",
    "002642": "荣联科技：数据要素/数据基础设施-数据存储 + 华为产业链/昇腾-整机与集成已覆盖"
              "华为昇腾/存储设备集采；算力服务属集成服务叙事，无独立算力运营收入，不新增算力租赁",
    "002366": "融发核电：电力/发电设备与工程-发电整机与辅机准确（核电主管道/装备）；青岛国资非板块",
    "603069": "海汽集团：免税重组 2026 仍公告重大障碍（12-18/10-25 判边缘、客运为主）；"
              "维持交运物流/交运物流-公路与铁路，不新增免税",
    "000796": "凯撒旅业：大消费/旅游酒店-旅行社与综合准确；海洋文旅/海南自贸为区域与业务叙事，"
              "免税为市场标签但无牌照/收入证据，不新增免税",
    "000525": "红太阳：化工/精细化工-农化与添加剂 + 大农业/农资与农药-农药准确；"
              "合成生物为前期业务（公司称尚未形成产业链），无独立一级板块，不单列",
    "003026": "中晶科技：半导体/半导体材料-硅片与硅部件 + 功率半导体-功率器件与模块准确",
    "603696": "安记食品：大消费/食品加工与调味品-调味品准确",
    "603755": "日辰股份：大消费/食品加工与调味品-调味品准确",
}


def _load_desc():
    try:
        return json.loads(DESC_FP.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _merge_desc(wl, rec, tokens, descs):
    d = rec.setdefault("concept_desc", {})
    for tok in tokens:
        tok = str(tok).strip()
        if not tok or tok in d:
            continue
        v = descs.get(tok)
        if not v:
            for other in wl.values():
                if isinstance(other, dict):
                    v = (other.get("concept_desc") or {}).get(tok)
                    if v:
                        break
        if v:
            d[tok] = v
    return d


def _add_reason_tag(e, cat, con, now, reason=None, mark=None):
    e.setdefault("concept_reason", {})[f"{cat}:{con}"] = (
        reason or "2026-12-22 涨停复盘/主营核对补齐（只增不改）")
    old_tag = str(e.get(MARK) or "").strip()
    tag = f"{cat}/「{con}」"
    e[MARK] = (old_tag + "；" + tag).strip("；") if old_tag else tag
    if mark:
        e[mark] = {"at": now, "to": f"{cat}/{con}", "why": reason or ""}
    e["updated_at"] = now


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    wl = json.loads(WL.read_text(encoding="utf-8"))
    descs = _load_desc()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log = []

    for code, adds in APPEND.items():
        e = wl.get(code)
        if not isinstance(e, dict):
            log.append(f"跳过 {code}：不在 watchlist")
            continue
        pairs = get_pairs(e)
        existing_cats = {c for c, _ in pairs}
        todo = [(cat, con) for cat, con in adds
                if cat not in existing_cats and (cat, con) not in pairs]
        if not todo:
            log.append(f"跳过 {code}：已有目标分类/概念（只增不改）")
            continue
        if not args.apply:
            log.append(f"[plan] {code} {e.get('name')}：追加 " + "；".join(f"{c}/「{p}」" for c, p in todo))
            continue
        put_pairs(e, pairs + todo)
        for cat, con in todo:
            _merge_desc(wl, e, con.split("|"), descs)
            _add_reason_tag(e, cat, con, now)
        log.append(f"{code} {e.get('name')}：追加 " + "；".join(f"{c}/「{p}」" for c, p in todo))

    for code, (cat, add_con) in EXTEND.items():
        e = wl.get(code)
        if not isinstance(e, dict):
            log.append(f"跳过 {code}：不在 watchlist")
            continue
        pairs = get_pairs(e)
        hit = [i for i, (c, p) in enumerate(pairs) if c == cat]
        if not hit:
            log.append(f"跳过 {code}：没有 {cat} 分类")
            continue
        i = hit[0]
        old_con = pairs[i][1] or ""
        old_tokens = [x.strip() for x in old_con.split("|") if x.strip()]
        add_tokens = [x.strip() for x in add_con.split("|") if x.strip()]
        new_tokens = [x for x in add_tokens if x not in old_tokens]
        if not new_tokens:
            log.append(f"跳过 {code}：{cat} 已包含该概念")
            continue
        if not args.apply:
            log.append(f"[plan] {code} {e.get('name')}：{cat} 追加概念 {'|'.join(new_tokens)}")
            continue
        pairs[i] = (cat, "|".join(old_tokens + new_tokens))
        put_pairs(e, pairs)
        _merge_desc(wl, e, new_tokens, descs)
        _add_reason_tag(e, cat, add_con, now)
        log.append(f"{code} {e.get('name')}：{cat} 追加概念 {add_con}")

    for adj in ADJUST:
        code, cat = adj["code"], adj["cat"]
        e = wl.get(code)
        if not isinstance(e, dict):
            log.append(f"跳过 {code}：不在 watchlist")
            continue
        pairs = get_pairs(e)
        hit = [i for i, (c, p) in enumerate(pairs) if c == cat]
        if not hit:
            log.append(f"跳过 {code}：没有 {cat} 分类")
            continue
        i = hit[0]
        old_con = pairs[i][1] or ""
        if old_con != adj["old_con"]:
            log.append(f"跳过 {code}：{cat} 当前概念 {old_con!r} 与预期改前不匹配，需人工复核")
            continue
        if not args.apply:
            log.append(f"[plan] {code} {e.get('name')}：{cat} 改派「{old_con}」→「{adj['new_con']}」")
            continue
        pairs[i] = (cat, adj["new_con"])
        put_pairs(e, pairs)
        _merge_desc(wl, e, adj["new_con"].split("|"), descs)
        rs = e.setdefault("concept_reason", {})
        rs.pop(old_con, None)
        _add_reason_tag(e, cat, adj["new_con"], now, reason=adj["reason"], mark=adj["mark"])
        log.append(f"{code} {e.get('name')}：{cat} 改派「{old_con}」→「{adj['new_con']}」")

    print("\n".join(log))
    if not args.apply:
        print("\n[skip-note] 已核对但不追加/不调整：")
        for c, why in SKIP_NOTE.items():
            print(f"  {c} {why}")
        print("\n[dry-run] 加 --apply 写入")
        return
    wl["updated_at"] = now
    bak = BASE / "backup" / f"watchlist_concept_before_limitup_tag_20261222_{datetime.now():%H%M%S}.json"
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(wl, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    print(f"[backup] {bak}")
    print("[apply] 写入完成；skip-note 只留报告不改库")


if __name__ == "__main__":
    main()
