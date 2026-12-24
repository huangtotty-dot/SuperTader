# -*- coding: utf-8 -*-
"""2026-12-24 涨停复盘 → 核对并修正选股猎手板块。

来源：owner 提供的 2026-12-24 涨停榜截图（62 只，与同花顺涨停聚焦当日池 62 只一致；
三张截图有重叠行）。62 只全部已在 watchlist_concept.json，无缺票。

口径：按截图涨停原因 + 公司主营/既有审计交叉核对：
  · 高确定性遗漏 → 追加新分类槽位（APPEND，只增不改）；
  · 已有分类内遗漏/细化 → EXTEND 追加概念（原概念保留在前）；
  · 明显错配 → ADJUST 在同一一级分类内改派概念；
  · 既有审计已摘除/公司否认/事件催化未落地 → SKIP_NOTE，只留报告不改库。
改前自动备份 watchlist_concept.json → backup/。

用法：
    python scripts/archive/tag_limitup_concept_20261224.py            # dry-run
    python scripts/archive/tag_limitup_concept_20261224.py --apply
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
MARK = "limitup_tag_20261224"

APPEND = {
    # ── 量子安全 / AI 安全 ────────────────────────────────────────────
    "002212": [("量子科技", "抗量子密码")],                 # 天融信：后量子密码+AI安全（网络安全槽另 EXTEND 内容与AI安全）
    "002017": [("量子科技", "抗量子密码")],                 # 东信和平：后量子密码+数字身份安全
    "003040": [("量子科技", "抗量子密码")],                 # 楚天龙：量子加密+数字人民币+eSIM
    # ── 算力 / 跨界算力 ───────────────────────────────────────────────
    "002005": [("算力租赁", "跨界转型算力|跨界转型算力-制造与材料跨界")],  # 德豪润达：LED主业跨界算力
    "002232": [("云计算", "云基础设施|云基础设施-IDC与数据中心"),
                ("数据要素", "行业数据|行业数据-交通数据")],  # 启明信息：数据中心+车路云
    # ── AI 金融 / AI 医疗 / AI 制药 ───────────────────────────────────
    "600571": [("AI应用", "AI企业服务|AI企业服务-金融IT")],  # 信雅达：AI金融+智能体（银行IT/量子安全已有）
    "603122": [("AI应用", "AI企业服务|AI企业服务-医疗IT")],  # 合富中国：AI医疗+医药流通
    # ── 机器人（结构件/减速器/机床相关）───────────────────────────────
    "000026": [("机器人", "核心零部件-传动|核心零部件-传动-减速器")],  # 飞亚达：精密减速器（截图涨停原因）
    "000700": [("机器人", "结构件与材料")],                 # 模塑科技：人形机器人外覆盖件/汽车外饰
    "603028": [("机器人", "核心零部件-传动")],              # 赛福天：人形机器人钢丝绳/腱绳
    "002347": [("机器人", "本体与整机|本体与整机-工业机器人")],  # 泰尔股份：工业机器人+冶金装备
    "603348": [("机器人", "结构件与材料|结构件与材料-轻量化")],  # 文灿股份：机器人铸件+镁合金压铸
    "603112": [("机器人", "结构件与材料|结构件与材料-轻量化")],  # 华翔股份：人形机器人+机器人零部件
    "301160": [("机器人", "结构件与材料")],                 # 翔楼新材：机器人材料/精密冲压材料
    "301119": [("机器人", "核心零部件-传动|核心零部件-传动-减速器")],  # 正强股份：谐波减速器凸轮+关节模组
    "002870": [("机器人", "电机电控与感知|电机电控与感知-传感器")],  # 香山股份：机器人电子皮肤
    # ── 机器人/制造主业补全（汽车、消费电子、有色、通用机械）──────────
    "600114": [("有色金属", "金属新材料|金属新材料-粉末冶金与金属粉体"),
                ("消费电子", "消费电子制造|消费电子制造-精密结构件")],  # 东睦股份：粉末冶金+折叠屏铰链
    "603626": [("消费电子", "消费电子制造|消费电子制造-精密结构件")],  # 科森科技：消费电子+苹果供应链
    "301550": [("汽车", "底盘与传动|底盘与传动-转向与制动")],  # 斯菱智驱：汽车轴承（机器人减速器已有）
    "603337": [("通用机械", "重型与搬运装备|重型与搬运装备-纺织机械")],  # 杰克科技：缝制机械主业
    "603106": [("金融", "金融科技|金融科技-银行IT与金融软件")],  # 恒银科技：金融信创/智能终端
    # ── 消费/IP 主业补全 ─────────────────────────────────────────────
    "002292": [("大消费", "教育传媒|教育传媒-影视营销|文化用品与农批|文化用品与农批-文化用品")],  # 奥飞娱乐：喜羊羊大电影/IP+潮玩
    "002681": [("消费电子", "消费电子制造|消费电子制造-组装与EMS")],  # 奋达科技：消费电子整机/智能戒指
}

# 已有分类内追加二级/三级概念（原概念保留在前，只增不改）
EXTEND = {
    "002212": ("网络安全", "内容与AI安全"),                 # 天融信：AI安全
    "002903": ("机器人", "智能装备与机床|智能装备与机床-机床"),  # 宇环数控：数控磨床/机器人加工
    "000837": ("机器人", "智能装备与机床|智能装备与机床-机床"),  # 秦川机床：机床+RV减速器
    "001339": ("物理AI", "智能控制"),                       # 智微智能：具身智能控制器
    "601777": ("汽车", "整车与摩托|整车与摩托-摩托与设计"),   # 千里科技：智能驾驶+摩托车
    "688265": ("医药", "创新药与生物制药|创新药与生物制药-AI制药"),  # 南模生物：基因修饰模型+CRO+AI制药
}

# 一级分类内明显错配 → 同分类内改派概念（保留一级分类）
ADJUST = [
    {
        "code": "603976",
        "cat": "医药",
        "old_con": "医疗器械与诊断|医疗器械与诊断-医疗器械",
        "new_con": "医疗器械与诊断|医疗器械与诊断-药用包装与实验室耗材",
        "reason": "正川股份：主营药用玻璃瓶/预灌封注射器等药用包装材料（截图涨停原因："
                  "药用玻璃+预灌封注射器）；原槽「医疗器械-医疗器械」过泛，"
                  "2026-12-24 同分类内细化到「医疗器械与诊断-药用包装与实验室耗材」。",
        "mark": "board_adjust_20261224_zhengchuan",
    },
]

# 已核对但不调整/不追加（留报告）
SKIP_NOTE = {
    "603221": "爱丽家居：PVC地板/家居主业；欧康诺存储测试为拟收购事件（未完成），暂不单列半导体",
    "603755": "日辰股份：复合调味品主业分类准确；烘焙食品为下游应用场景，不单列",
    "002969": "嘉美包装：实控人/追觅事件催化，金属包装/饮料包装主业未变，维持轻工制造/包装印刷",
    "600293": "三峡新材：平板玻璃/光伏玻璃主业；2026-10-24 已判电池电解液错标并移除，维持光伏玻璃",
    "603135": "中重科技：公司公告明确主营冶金智能装备，不生产人形机器人本体/无相关收入",
    "002172": "澳洋健康：脑机接口为市场题材，2026-12-07 脑机审计明确无脑机业务，维持医药/专科医院",
    "002724": "海洋王：专业照明已有分类；海洋工程/珠海航展为应用场景外延",
    "603662": "柯力传感：物理AI/传感器已覆盖力/力矩与机器人感知；不重复加机器人槽",
    "603580": "艾艾精工：轻型输送带/精密金属结构件；消费电子为应用延伸，维持通用机械",
    "600579": "中化装备：机器人/智能装备-自动化已有；并购重组/央企非独立板块",
    "000985": "大庆华科：石油树脂/聚丙烯/炼油化工分类准确；央企背景非板块",
    "002347_skip_note": "泰尔股份商业航天未见公开主营收入证据，仅补工业机器人",
    "000026_skip_note": "飞亚达液冷细分未获公开主营披露，仅补机器人/减速器",
    "603112_skip_note": "华翔股份液冷为并购事件，未落地不单列液冷",
    "002870_skip_note": "香山股份算力参股/拟转让子公司为事件，仅补机器人电子皮肤传感器",
    "603106_skip_note": "恒银科技AI金融应用以物理AI智能终端+金融科技承载，不重复扩AI应用",
    "002292_skip_note": "奥飞娱乐AI玩具已由物理AI智能终端覆盖，本次补大消费/IP与潮玩",
    "603221_skip_note": "见 603221",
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
        reason or "2026-12-24 涨停复盘/主营核对补齐（只增不改）")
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
        _merge_desc(wl, e, add_tokens, descs)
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
            if not c.endswith("_skip_note"):
                print(f"  {c} {why}")
        print("\n[dry-run] 加 --apply 写入")
        return
    wl["updated_at"] = now
    bak = BASE / "backup" / f"watchlist_concept_before_limitup_tag_20261224_{datetime.now():%H%M%S}.json"
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(wl, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    print(f"[backup] {bak}")
    print("[apply] 写入完成；skip-note 只留报告不改库")


if __name__ == "__main__":
    main()
