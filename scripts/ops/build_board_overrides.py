# -*- coding: utf-8 -*-
"""把「未分类」个股归到现有概念板块（2026-11-28 owner）。

背景：突破箱体结果里大量股票 行业=未分类 —— `watchlist_concept.json` 的
`category*` 为空（2539/5406 只），而 sector/concept 字段其实还有信息。
本脚本按**关键词优先表**把它们归入现有 35 个概念板块，产出：

  · `config/board_overrides.json`  {code: 板块}（供扫描/展示兜底）
  · 直接回写已预跑的 `t_io/cache/breakout_{date}.json` 的 industry 字段

关键词表按"越具体越前"排序（半导体 在 电子 前、煤化工 在 化工 前…），
命中第一条即采用。`--dry` 只统计不写盘。
"""
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

JY_FP = os.path.join(ROOT, "stock_hunter", "watchlist_concept.json")
OUT_FP = os.path.join(ROOT, "config", "board_overrides.json")
CACHE_DIR = os.path.join(ROOT, "t_io", "cache")

# 顺序 = 优先级（具体 → 泛化）。key 做子串匹配。
RULES = [
    # 半导体 / 电子
    ("半导体", "半导体"), ("芯片", "半导体"), ("集成电路", "半导体"), ("光刻", "半导体"),
    ("封装测试", "半导体"), ("晶圆", "半导体"), ("分立器件", "半导体"),
    ("印制电路", "PCB"), ("PCB", "PCB"), ("覆铜板", "PCB"),
    ("光模块", "光通信"), ("光纤", "光通信"), ("光通信", "光通信"),
    ("电信、广播电视和卫星传输", "光通信"),
    ("消费电子", "消费电子"), ("手机", "消费电子"), ("光学元件", "消费电子"),
    ("面板", "消费电子"), ("计算机、通信和其他电子设备制造", "消费电子"),
    # 算力 / 软件
    ("液冷", "液冷"), ("温控", "液冷"), ("散热", "液冷"),
    ("算力", "算力租赁"), ("数据中心", "算力租赁"), ("IDC", "算力租赁"),
    ("超节点", "超节点"), ("服务器", "超节点"), ("交换机", "超节点"),
    ("云计算", "云计算"), ("云服务", "云计算"), ("SaaS", "云计算"),
    ("数据要素", "数据要素"), ("大数据", "数据要素"), ("数据确权", "数据要素"),
    ("网络安全", "网络安全"), ("信息安全", "网络安全"),
    ("人工智能", "AI应用"), ("大模型", "AI应用"), ("AI", "AI应用"),
    ("软件和信息技术服务", "AI应用"), ("软件", "AI应用"), ("互联网", "AI应用"),
    ("信息技术服务", "AI应用"), ("专业技术服务", "AI应用"),
    ("科技推广和应用服务", "AI应用"), ("研究和试验发展", "AI应用"),
    ("工业母机", "工业母机"), ("机器人", "机器人"), ("自动化设备", "机器人"), ("专用设备制造", "机器人"),
    ("通用设备制造", "机器人"), ("仪器仪表", "机器人"),
    ("物理AI", "物理AI"), ("具身智能", "物理AI"),
    # 新能源
    ("电池", "电池"), ("锂电", "电池"), ("储能", "电池"), ("电解液", "电池"),
    ("正极", "电池"), ("负极", "电池"), ("隔膜", "电池"),
    ("光伏", "光伏"), ("太阳能", "光伏"), ("硅料", "光伏"), ("组件", "光伏"),
    ("逆变器", "光伏"),
    ("可控核聚变", "可控核聚变"), ("核聚变", "可控核聚变"),
    ("核电", "电力"), ("电力", "电力"), ("电网", "电力"), ("特高压", "电力"),
    ("水力发电", "电力"), ("火力发电", "电力"), ("风力发电", "电力"),
    ("燃气", "电力"), ("热力", "电力"), ("水的生产和供应", "电力"),
    ("电气机械和器材制造", "电力"), ("输配电", "电力"),
    ("生态保护和环境治理", "电力"), ("公共设施管理", "电力"),
    # 能源化工
    ("煤炭开采", "煤炭"), ("焦煤", "煤炭"), ("动力煤", "煤炭"), ("煤炭", "煤炭"),
    ("煤化工", "煤化工"), ("焦化", "煤化工"), ("焦炭", "煤化工"),
    ("有机硅", "有机硅"),
    ("石油", "石油"), ("油气", "石油"), ("炼化", "石油"), ("天然气", "石油"),
    ("化学原料和化学制品", "化工"), ("化工", "化工"), ("化学纤维", "化工"),
    ("橡胶和塑料", "化工"), ("化肥", "化工"), ("农药", "化工"), ("氟化工", "化工"),
    ("钛白粉", "化工"), ("涂料", "化工"), ("树脂", "化工"), ("新材料", "化工"),
    # 医药 / 消费 / 农业
    ("医药", "医药"), ("生物", "医药"), ("医疗", "医药"), ("疫苗", "医药"),
    ("中药", "医药"), ("原料药", "医药"), ("CXO", "医药"), ("卫生", "医药"),
    ("医疗器械", "医药"),
    ("农业", "大农业"), ("种植", "大农业"), ("养殖", "大农业"), ("饲料", "大农业"),
    ("种业", "大农业"), ("渔业", "大农业"), ("林业", "大农业"), ("畜牧业", "大农业"),
    ("农副食品加工", "大消费"), ("食品制造", "大消费"), ("酒、饮料", "大消费"),
    ("烟草", "大消费"), ("纺织", "大消费"), ("服装", "大消费"), ("家具", "大消费"),
    ("木材加工", "大消费"), ("造纸", "大消费"), ("印刷", "大消费"),
    ("文教", "大消费"), ("批发", "大消费"), ("零售", "大消费"), ("住宿", "大消费"),
    ("餐饮", "大消费"), ("道路运输", "大消费"), ("水上运输", "大消费"),
    ("航空运输", "大消费"), ("装卸搬运", "大消费"), ("仓储", "大消费"),
    ("邮政", "大消费"), ("教育", "大消费"), ("新闻和出版", "大消费"),
    ("广播、电视、电影", "大消费"), ("文化艺术", "大消费"), ("修理业", "大消费"),
    ("居民服务", "大消费"), ("娱乐", "大消费"), ("品牌", "大消费"),
    ("化妆品", "大消费"), ("美容", "大消费"), ("家电", "大消费"), ("日用", "大消费"),
    # 金融 / 地产 / 军工 / 交运
    ("金融", "金融"), ("银行", "金融"), ("证券", "金融"), ("保险", "金融"),
    ("信托", "金融"), ("期货", "金融"), ("资本市场服务", "金融"),
    ("货币金融服务", "金融"),
    ("地产", "地产"), ("房地产", "地产"), ("建筑", "地产"), ("建材", "地产"),
    ("水泥", "地产"), ("物业", "地产"), ("土木工程", "地产"), ("房屋建筑", "地产"),
    ("非金属矿物制品", "地产"),
    ("国防", "军工"), ("军工", "军工"), ("船舶", "军工"), ("航空航天", "军工"),
    ("铁路、船舶、航空航天和其他运输设备制造", "军工"), ("兵器", "军工"),
    ("雷达", "军工"), ("导弹", "军工"),
    ("商业航天", "商业航天"), ("卫星", "商业航天"), ("火箭", "商业航天"),
    ("低空", "低空经济"), ("无人机", "低空经济"), ("通用航空", "低空经济"),
    ("eVTOL", "低空经济"),
    ("汽车", "汽车"), ("整车", "汽车"), ("零部件", "汽车"), ("汽配", "汽车"),
    ("轮胎", "汽车"), ("摩托车", "汽车"),
    ("有色金属", "有色金属"), ("黑色金属", "有色金属"), ("金属制品", "有色金属"),
    ("铜", "有色金属"), ("铝", "有色金属"), ("锂", "有色金属"), ("稀土", "有色金属"),
    ("黄金", "有色金属"), ("小金属", "有色金属"), ("钨", "有色金属"),
    # ── 第二轮补漏（2026-11-28，按仍缺样本的 sector 串）──
    ("光学光电子", "消费电子"), ("电子纸", "消费电子"), ("MicroLED", "消费电子"),
    ("MiniLED", "消费电子"), ("柔性屏", "消费电子"), ("元件", "消费电子"),
    ("电容", "消费电子"), ("CPO", "消费电子"), ("计算机设备", "消费电子"),
    ("通信设备", "光通信"), ("6G", "光通信"), ("5G", "光通信"),
    ("航运", "大消费"), ("港口", "大消费"), ("物流", "大消费"), ("冷链", "大消费"),
    ("贸易", "大消费"), ("商务服务", "大消费"), ("多式联运", "大消费"),
    ("铁路运输", "大消费"), ("皮革", "大消费"), ("制鞋", "大消费"),
    ("家用电器", "大消费"), ("乳品", "大消费"), ("乳业", "大消费"),
    ("家居", "大消费"), ("传媒", "大消费"), ("文化", "大消费"), ("文娱", "大消费"),
    ("体育", "大消费"), ("IP经济", "大消费"), ("饮料", "大消费"),
    ("化学制药", "医药"), ("制药", "医药"), ("维生素", "医药"), ("仿制药", "医药"),
    ("工程机械", "机器人"), ("机械", "机器人"), ("减速器", "机器人"),
    ("专用设备", "机器人"), ("电源设备", "电力"), ("风电", "电力"),
    ("充电桩", "电力"), ("环境治理", "电力"), ("污水处理", "电力"),
    ("固废", "电力"), ("环保", "电力"), ("废弃资源", "电力"),
    ("管网", "地产"), ("城镇化", "地产"), ("地下管网", "地产"),
    ("军民融合", "军工"), ("兵装", "军工"), ("轨交", "军工"), ("高铁", "军工"),
    ("开采", "石油"),
    ("农机", "大农业"), ("白酒", "大消费"),
    ("冰雪", "冰雪经济"), ("滑雪", "冰雪经济"),
    ("中特估", "同花顺中特估100"), ("央企", "同花顺中特估100"), ("国企改革", "同花顺中特估100"),
    ("一带一路", "同花顺中特估100"),
]

# 噪声词：这些片段不参与匹配（地域/指数层级）
NOISE = ("板块", "Ⅰ", "Ⅱ", "Ⅲ", "融资融券", "深股通", "沪股通", "专精特新",
         "创业板", "微盘", "沪深300", "上证50", "中证500", "转债", "ST")


def _texts(info: dict) -> str:
    parts = []
    for k in ("sector", "concept", "category"):
        v = info.get(k)
        if isinstance(v, str):
            parts.append(v)
    for k in ("concept_boards", "industry_boards"):
        v = info.get(k)
        if isinstance(v, list):
            parts.extend(str(x) for x in v)
    for i in range(1, 10):
        v = info.get(f"concept{i}") or ""
        if v:
            parts.append(str(v))
    t = " | ".join(parts)
    for n in NOISE:
        t = t.replace(n, " ")
    return t


def _match(text: str) -> str:
    if not text.strip():
        return ""
    for kw, board in RULES:
        if kw in text:
            return board
    return ""


def board_for(info: dict) -> str:
    return _match(_texts(info))


def board_for_em(code: str) -> str:
    """东财「所属板块」兜底（em_boards.json，仅 ~700 只有缓存）。"""
    try:
        em = _em_load()
        rec = em.get(str(code)) or {}
        names = [str(b.get("name") or "") for b in (rec.get("boards") or []) if isinstance(b, dict)]
        return _match(" | ".join(names))
    except Exception:
        return ""


def board_online(code: str) -> str:
    """东财实时 f127（行业）兜底：仅对本地两源都无信息的少量股票调用（--online）。"""
    try:
        from core.market_data.http_pool import pooled_get
        c = str(code).split("_")[0]
        sec = ("1." if c.startswith(("6", "5", "9")) else "0.") + c
        H = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
        d = json.loads(pooled_get("push2.eastmoney.com",
                                  f"/api/qt/stock/get?secid={sec}&fields=f57,f127",
                                  8.0, H, encoding="utf-8"))
        ind = str(((d or {}).get("data") or {}).get("f127") or "")
        return _match(ind)
    except Exception:
        return ""


_EM_STATE = {"data": None}


def _em_load() -> dict:
    if _EM_STATE["data"] is None:
        try:
            with open(os.path.join(CACHE_DIR, "em_boards.json"), encoding="utf-8") as f:
                d = json.load(f)
            _EM_STATE["data"] = d if isinstance(d, dict) else {}
        except Exception:
            _EM_STATE["data"] = {}
    return _EM_STATE["data"]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    dry = "--dry" in sys.argv
    online = "--online" in sys.argv
    jy = json.load(open(JY_FP, encoding="utf-8")) if os.path.exists(JY_FP) else {}
    from core.concept_tags import board_of
    over = {}
    hit = 0
    miss = []
    for code, info in jy.items():
        if not isinstance(info, dict):
            continue
        if str(board_of(code) or "").strip():
            continue                                  # 已有主板块，不动
        b = board_for(info) or board_for_em(code)
        if not b and online:
            b = board_online(code)
        if b:
            over[str(code)] = b
            hit += 1
        else:
            miss.append((code, str(info.get("sector") or "")[:40]))
    print(f"未分类 {hit + len(miss)} 只 → 归类 {hit} 只 · 仍缺 {len(miss)} 只")
    print("归类分布:", Counter(over.values()).most_common(15))
    if miss[:10]:
        print("仍缺样本:", miss[:10])
    if dry:
        return
    os.makedirs(os.path.dirname(OUT_FP), exist_ok=True)
    tmp = OUT_FP + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"generated_at": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "rules": len(RULES), "count": len(over), "map": over}, f, ensure_ascii=False)
    os.replace(tmp, OUT_FP)
    print("已写:", OUT_FP)

    # 回写已预跑的突破缓存
    import glob
    patched = 0
    for fp in glob.glob(os.path.join(CACHE_DIR, "breakout_*.json")):
        try:
            d = json.load(open(fp, encoding="utf-8"))
        except Exception:
            continue
        if d.get("schema") != 2:
            continue
        ch = False
        for s in d.get("stocks") or []:
            ind = str(s.get("industry") or "").strip()
            if not ind or ind == "未分类":
                b = over.get(str(s.get("code")))
                if b:
                    s["industry"] = b
                    ch = True
        if ch:
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, fp)
            patched += 1
    print(f"回写突破缓存: {patched} 个文件")


if __name__ == "__main__":
    main()
