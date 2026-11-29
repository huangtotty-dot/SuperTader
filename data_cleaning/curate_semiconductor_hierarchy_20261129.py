# -*- coding: utf-8 -*-
"""半导体二级/三级概念治理（2026-11-29）。

默认 dry-run：只生成预览、逐股审计和 apply 状态。
--apply：要求先 dry-run，校验源文件 SHA256 未变后备份并原子写入。
不连接行情、不连接柜台、不修改非目标股票。
"""
import copy
import csv
import hashlib
import json
import os
import shutil
import sys
from collections import Counter, OrderedDict
from datetime import datetime
from pathlib import Path

from category_cleanup_lib_20261129 import apply_category_overrides, synchronize_concept_metadata

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(r"E:\superTrader")
SRC = ROOT / "stock_hunter" / "watchlist_concept.json"
# 10:37 备份在磁盘上不存在；选用当天最早备份及粗分类脚本前备份保护其他板块。
PROTECTS = [
    ROOT / "stock_hunter" / "watchlist_concept.json.bak_20261129_semi_sub",
    ROOT / "stock_hunter" / "watchlist_concept.json.bak_20261129",
]
OLD_AUDIT = ROOT / "data_cleaning" / "semiconductor_audit_20261027.json"
TAXONOMY = ROOT / "data_cleaning" / "semiconductor_taxonomy_20261129.json"
PROFILE = ROOT / "data_cleaning" / "ifind_semiconductor_20261129" / "profile_summary.tsv"
PROFILE_DIR = ROOT / "data_cleaning" / "ifind_semiconductor_20261129" / "remaining"
PREVIEW = ROOT / "data_cleaning" / "watchlist_concept_semiconductor_hierarchy_20261129.json"
AUDIT_OUT = ROOT / "data_cleaning" / "semiconductor_audit_20261129.json"
STATE = ROOT / "data_cleaning" / "semiconductor_hierarchy_apply_state_20261129.json"
DATE = "2026-11-29"


def toks(value):
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return [x.strip() for x in str(value or "").split("|") if x.strip()]


def _pairs_from_slots(rec, numbered_only):
    out = []
    numbered = any(str(rec.get(f"category{i}") or "").strip() for i in range(1, 10))
    slots = list(range(1, 10)) if numbered else [0]
    if not numbered_only:
        slots = list(range(1, 10)) + [0]
    for i in slots:
        ck, nk = (f"category{i}", f"concept{i}") if i else ("category", "concept")
        cats, cons = toks(rec.get(ck)), toks(rec.get(nk))
        # 与 DataLoader 一致：多板块/多概念按位置配对；只有单板块才允许一对多。
        # 禁止 cat × concept 笛卡尔积，否则「半导体|中特估」会互相串标签。
        if len(cats) == 1:
            pairs = [(cats[0], con) for con in cons] if cons else [(cats[0], "")]
        elif len(cons) == 1:
            pairs = [(cat, cons[0]) for cat in cats]
        else:
            pairs = [(cat, cons[i] if i < len(cons) else "") for i, cat in enumerate(cats)]
        for pair in pairs:
            if pair not in out:
                out.append(pair)
    return out


def active_pairs(rec):
    """与 GUI 读取口径一致：有编号字段就不使用 legacy 回退。"""
    return _pairs_from_slots(rec, numbered_only=True)


def all_pairs(rec):
    """保护标签时读取全部槽位，避免旧字段中的其他板块被编号字段遮蔽。"""
    return _pairs_from_slots(rec, numbered_only=False)


def numbered_pairs(rec):
    if not any(str(rec.get(f"category{i}") or "").strip() for i in range(1, 10)):
        return []
    return active_pairs(rec)


def legacy_pairs(rec):
    legacy = {"category": rec.get("category"), "concept": rec.get("concept")}
    return _pairs_from_slots(legacy, numbered_only=True)


def semi_concepts(rec):
    return [con for cat, con in active_pairs(rec) if cat == "半导体" and con]


def load_profiles():
    profiles = {}
    with PROFILE.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f, delimiter="\t"):
            if len(row) >= 4:
                profiles[row[0]] = {"name": row[1], "products": row[2], "business": row[3]}
    for path in sorted(PROFILE_DIR.glob("profile_*.csv")):
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                code = str(row.get("thscode") or "").split(".")[0]
                if code:
                    profiles[code] = {
                        "name": row.get("ths_stock_short_name_stock") or "",
                        "products": row.get("ths_mo_product_name_stock") or "",
                        "business": row.get("ths_main_businuess_stock") or "",
                    }
    return profiles


def load_taxonomy():
    raw = json.loads(TAXONOMY.read_text(encoding="utf-8"))
    valid = {f"{second}-{third}" for second, node in raw.items() for third in node["children"]}
    return raw, valid


TAX, VALID = load_taxonomy()


def C(second, *thirds):
    result = [f"{second}-{third}" for third in thirds]
    assert set(result) <= VALID, set(result) - VALID
    return result


# 现行文件中、非 10-27 旧审计覆盖的股票：每一只保留项均须显式归类。
NEW_MAP = {
    "000628": C("功率半导体", "功率器件与模块") + C("晶圆制造与IDM", "特色工艺IDM"),
    "000670": C("半导体分销与供应链", "授权分销与供应链"),
    "002008": C("半导体设备", "激光与微加工"),
    "002077": C("封装测试", "测试服务"),
    "002584": C("半导体材料", "电子特气与湿化学品"),
    "002617": C("半导体材料", "化合物衬底"),
    "002643": C("半导体材料", "光刻胶与配套试剂"),
    "002685": C("半导体股权与产业投资", "参股与产业投资"),
    "002819": C("半导体设备", "量测与检测"),
    "002889": C("半导体分销与供应链", "供应链与进出口服务"),
    "003022": C("半导体材料", "电子特气与湿化学品"),
    "003043": C("设备核心零部件", "精密零部件"),
    "300285": C("半导体材料", "封装材料"),
    "300398": C("半导体材料", "光刻胶与配套试剂", "电子特气与湿化学品"),
    "300429": C("半导体材料", "光刻胶与配套试剂"),
    "300456": C("晶圆制造与IDM", "MEMS代工"),
    "300812": C("半导体设备", "封装设备"),
    "301095": C("EDA/IP与设计服务", "EDA与测试芯片") + C("半导体设备", "量测与检测"),
    "301128": C("半导体设备", "探针台与测试接口"),
    "301319": C("半导体材料", "封装材料"),
    "301348": C("封装测试", "封装代工"),
    "301583": C("设备核心零部件", "工艺零部件"),
    "301611": C("半导体材料", "石英与陶瓷部件") + C("设备核心零部件", "设备洗净与表面处理"),
    "301666": C("存储模组与系统", "企业级SSD与存储系统"),
    "301697": C("半导体材料", "封装材料"),
    "301717": C("设备核心零部件", "工艺零部件"),
    "600353": C("半导体材料", "封装材料"),
    "600651": C("封装测试", "测试服务"),
    "600770": C("芯片设计", "MCU与嵌入式", "FPGA与特种集成电路"),
    "603005": C("封装测试", "先进封装"),
    "603297": C("设备核心零部件", "光学部件"),
    "603306": C("半导体股权与产业投资", "参股与产业投资"),
    "603360": C("半导体设备", "涂胶显影", "清洗", "薄膜沉积", "其他专用设备"),
    "603375": C("芯片设计", "MCU与嵌入式", "FPGA与特种集成电路"),
    "603800": C("半导体设备", "其他专用设备"),
    "603948": C("半导体材料", "电子特气与湿化学品"),
    "605589": C("半导体材料", "光刻胶与配套试剂", "电子树脂与功能材料"),
    "688035": C("半导体材料", "封装材料"),
    "688045": C("芯片设计", "模拟与电源管理"),
    "688127": C("半导体材料", "光学晶圆与玻璃基板"),
    "688135": C("封装测试", "测试服务"),
    "688141": C("芯片设计", "模拟与电源管理"),
    "688146": C("半导体材料", "电子特气与湿化学品"),
    "688167": C("设备核心零部件", "光学部件"),
    "688172": C("晶圆制造与IDM", "特色工艺IDM") + C("功率半导体", "功率器件与模块") + C("芯片设计", "模拟与电源管理"),
    "688199": C("半导体材料", "光刻胶与配套试剂"),
    "688286": C("芯片设计", "传感器与MEMS"),
    "688347": C("晶圆制造与IDM", "晶圆代工"),
    "688362": C("封装测试", "先进封装"),
    "688372": C("封装测试", "测试服务"),
    "688409": C("设备核心零部件", "精密零部件"),
    "688432": C("半导体材料", "硅片与硅部件"),
    "688502": C("设备核心零部件", "光学部件"),
    "688515": C("芯片设计", "互连与接口芯片"),
    "688530": C("半导体材料", "靶材与蒸镀材料"),
    "688536": C("芯片设计", "模拟与电源管理"),
    "688550": C("半导体材料", "光刻胶与配套试剂", "封装材料"),
    "688582": C("芯片设计", "传感器与MEMS"),
    "688593": C("芯片设计", "显示驱动芯片"),
    "688652": C("半导体设备", "温控与工艺环境设备", "洁净与厂务设备"),
    "688702": C("芯片设计", "互连与接口芯片"),
    "688720": C("半导体材料", "光刻胶与配套试剂", "电子特气与湿化学品"),
    "688727": C("半导体材料", "光刻胶与配套试剂", "其他关键材料"),
    "688757": C("封装测试", "第三方检测分析"),
    "688797": C("设备核心零部件", "工艺零部件", "设备洗净与表面处理"),
    "688807": C("芯片设计", "光通信芯片"),
    "688809": C("半导体设备", "探针台与测试接口"),
    "688820": C("封装测试", "先进封装", "测试服务"),
    "688835": C("设备核心零部件", "真空与流体控制"),
    "920138": C("芯片设计", "SoC与端侧AI", "射频与通信芯片"),
    "920139": C("封装测试", "测试服务"),
    "920179": C("半导体材料", "石英与陶瓷部件"),
    "920181": C("半导体材料", "封装材料"),
    "920186": C("设备核心零部件", "真空与流体控制"),
    "920189": C("半导体材料", "封装材料"),
    "920249": C("半导体分销与供应链", "授权分销与供应链"),
    "920298": C("设备核心零部件", "精密零部件"),
    "920526": C("半导体材料", "封装材料"),
    "920570": C("设备核心零部件", "精密零部件"),
    "301660": C("晶圆制造与IDM", "晶圆代工"),
}

# 明确补入的核心半导体股票；不得默认保留未映射新增项。
ADD_MAP = {
    "002049": C("芯片设计", "FPGA与特种集成电路", "MCU与嵌入式"),
    "300046": C("功率半导体", "晶闸管与功率器件"),
    "300053": C("芯片设计", "SoC与端侧AI", "FPGA与特种集成电路"),
    "300077": C("芯片设计", "MCU与嵌入式", "模拟与电源管理", "射频与通信芯片"),
    "300327": C("芯片设计", "MCU与嵌入式", "模拟与电源管理", "显示驱动芯片"),
    "300623": C("功率半导体", "功率器件与模块"),
    "300661": C("芯片设计", "模拟与电源管理"),
    "300671": C("芯片设计", "模拟与电源管理", "MCU与嵌入式") + C("功率半导体", "功率器件与模块"),
    "300782": C("芯片设计", "射频与通信芯片"),
    "600198": C("芯片设计", "MCU与嵌入式", "FPGA与特种集成电路"),
    "603160": C("芯片设计", "传感器与MEMS", "显示驱动芯片", "模拟与电源管理", "射频与通信芯片"),
    "603501": C("芯片设计", "传感器与MEMS", "显示驱动芯片", "模拟与电源管理"),
    "688048": C("芯片设计", "光通信芯片"),
    "688052": C("芯片设计", "模拟与电源管理", "传感器与MEMS"),
    "688107": C("芯片设计", "FPGA与特种集成电路"),
    "688153": C("芯片设计", "射频与通信芯片"),
    "688213": C("芯片设计", "传感器与MEMS"),
    "688216": C("封装测试", "封装代工", "测试服务"),
    "688230": C("功率半导体", "功率器件与模块") + C("芯片设计", "模拟与电源管理"),
    "688234": C("半导体材料", "化合物衬底"),
    "688249": C("晶圆制造与IDM", "晶圆代工"),
    "688325": C("芯片设计", "模拟与电源管理"),
    "688352": C("封装测试", "先进封装", "测试服务"),
    "688380": C("芯片设计", "MCU与嵌入式", "模拟与电源管理", "SoC与端侧AI") + C("功率半导体", "功率器件与模块"),
    "688381": C("芯片设计", "模拟与电源管理"),
    "688403": C("封装测试", "先进封装", "测试服务"),
    "688458": C("芯片设计", "模拟与电源管理", "传感器与MEMS"),
    "688478": C("半导体设备", "晶体生长设备"),
    "688484": C("芯片设计", "模拟与电源管理"),
    "688486": C("芯片设计", "互连与接口芯片", "显示驱动芯片"),
    "688498": C("芯片设计", "光通信芯片"),
    "688508": C("芯片设计", "模拟与电源管理") + C("功率半导体", "功率器件与模块"),
    "688584": C("半导体材料", "硅片与硅部件"),
    "688728": C("芯片设计", "传感器与MEMS", "显示驱动芯片"),
    "688783": C("半导体材料", "硅片与硅部件"),
    "688798": C("芯片设计", "模拟与电源管理", "SoC与端侧AI"),
    "688981": C("晶圆制造与IDM", "晶圆代工"),
}

DROP_CURRENT = set("""000422 000711 000859 001269 001358 002081 002165 002455 002559 002768
002811 300063 300200 300203 300331 300412 300414 300446 300497 300522 300535 300537
300700 300797 300801 300806 300809 300905 300990 301036 301209 301256 301421 301568
301599 600076 600228 600587 600850 601208 603002 603004 603030 603120 603125 603155
603289 603738 603773 603823 603928 605178 688010 688056 688093 688125 688157 688179
688181 688195 688307 688359 688378 688571 688602 688603 688669 920015 920117 920178
920193 920206 920489 920491 920509 920690 920961 920971 920981 300538 300721""".split())
OLD_DROP = {"002881", "300293", "300457", "300638", "301226", "600619", "603236", "688503"}
DROP = DROP_CURRENT | OLD_DROP

FOUNDRY = {"688981", "688249", "688347", "301660"}
MEMS_FOUNDRY = {"300456"}
STORAGE_FOUNDRY = {"688825"}
ADVANCED = {"002156", "002185", "600584", "603005", "688362", "688820"}
TEST = {"002077", "600651", "688135", "688372", "920139"}
STORAGE_MODULE = {"001309", "002213", "300042", "300475", "300857", "301308", "688525"}
STORAGE_SYSTEM = {"300302", "301666", "300475"}
EDA_MAP = {
    "688521": "半导体IP与芯片定制", "688262": "芯片定制与设计服务",
    "688691": "芯片定制与设计服务", "301095": "EDA与测试芯片",
}
COMPONENT_MAP = {
    "300260": ["真空与流体控制"], "300316": ["精密零部件"],
    "300666": ["精密零部件"], "301297": ["设备洗净与表面处理"],
    "688605": ["精密零部件"], "688610": ["光学部件"], "688665": ["气体监测与分析"],
}


def convert_old(code, concepts):
    out = []
    for con in concepts:
        if con == "芯片设计-功率半导体":
            out += C("功率半导体", "功率器件与模块")
        elif con in VALID:
            out.append(con)
        elif con == "晶圆制造与IDM":
            third = "晶圆代工" if code in FOUNDRY else "存储晶圆制造" if code in STORAGE_FOUNDRY else "MEMS代工" if code in MEMS_FOUNDRY else "特色工艺IDM"
            out += C(con, third)
        elif con == "封装测试":
            third = "先进封装" if code in ADVANCED else "测试服务" if code in TEST else "第三方检测分析" if code == "688757" else "封装代工"
            out += C(con, third)
        elif con == "存储模组与系统":
            if code in STORAGE_MODULE:
                out += C(con, "存储模组")
            if code in STORAGE_SYSTEM:
                out += C(con, "企业级SSD与存储系统")
            assert code in STORAGE_MODULE | STORAGE_SYSTEM, (code, con)
        elif con == "半导体分销与供应链":
            out += C(con, "授权分销与供应链")
        elif con == "EDA/IP与设计服务":
            out += C(con, EDA_MAP[code])
        elif con == "设备核心零部件":
            out += C(con, *COMPONENT_MAP[code])
        elif con == "洁净室与厂务工程":
            out += C(con, "空气净化与过滤" if code == "688376" else "洁净室工程")
        elif con == "IC载板":
            out += C(con, "IC封装基板")
        elif con == "半导体股权与产业投资":
            out += C(con, "参股与产业投资")
        elif con == "半导体材料-其他关键材料" and code == "603260":
            out += C("半导体材料", "化合物衬底")
        else:
            raise AssertionError(f"旧概念无映射：{code} {con}")
    # 万通发展真实产品是 PCIe Switch，不是存储主控或 GPU。
    if code == "600246":
        out = [x for x in out if x != "芯片设计-存储主控与接口"] + C("芯片设计", "互连与接口芯片")
    return list(dict.fromkeys(out))


RELATED = set("""000628 002008 002584 002617 002643 002685 002819 002889 003022 003043
300429 301128 301697 301717 600353 600651 600770 600198 603297 603306 603800 603948
605589 688127 688167 688199 688502 688530 688550 920249""".split())
CUSTOM_REASON = {
    "600246": "本次按 PCIe Switch 等高速互连产品归入互连与接口芯片；不是 GPU，也不再把相关产品笼统写成存储主控。上市公司地产及数字科技转型标签另按原记录保留。",
    "603360": "芯慧联已具有黄光制程涂胶显影、湿法清洗、电化学沉积及产线自动化等半导体设备业务，2025 年业务分部单列半导体业务。显示面板刻蚀等非半导体产品不混入本标签。",
    "688127": "保留的是用于半导体光刻、封装或键合的玻璃/晶体光学晶圆及衬底业务，不是光刻胶；AR 显示波导不计入本半导体口径。",
    "688502": "已核实光刻及半导体量检测光学元件产业化，归入半导体设备光学部件，不是光刻胶；其他下游收入不并入半导体。",
    "603297": "年报明确光刻、量检测元组件已实现小批量交付，因此归入设备光学部件；不把通用光学产品全部算作半导体。",
    "605589": "保留有明确半导体用途的光刻胶配套树脂及封装用电子树脂，PCB 等其他板块标签原样保留；仅用于其他下游的树脂不并入。",
    "002643": "已销售半导体光刻胶单体、树脂和光酸等材料，因此归入光刻胶配套试剂，不把公司写成光刻机厂商。",
    "603306": "仅按实际参股或产业投资保留半导体股权联系；上市公司主营汽车安全部件，不写成光刻机或光刻胶自营业务。",
    "603800": "保留已有产品依据的半导体陶瓷基材板镀膜等专用设备，不写成晶圆薄膜沉积设备。",
    "300398": "半导体材料已形成单列且规模明确的业务，按光刻胶配套试剂和湿电子化学品归类，其他电子材料不混入。",
    "688720": "公司半导体材料业务按光刻胶配套试剂与湿电子化学品归类，保留真实产品边界。",
    "688727": "按半导体光刻胶配套材料与前驱体等其他关键材料归类，不写成光刻机企业。",
    "301697": "仅保留有明确半导体封装用途的材料；LED 等其他用途不计入半导体口径。",
    "688199": "按已有半导体光刻胶配套用途的光引发剂等材料保留，其他下游光引发剂不并入半导体。",
}
DROP_REASON = {
    "300537": "年报所列实际销售光刻胶主要面向 PCB、显示和光伏，未取得半导体光刻胶业务证据，移出半导体；股票及其他真实板块不删除。",
    "601208": "现有资料未能证明直接半导体材料业务，移出半导体；PCB、可控核聚变等其他标签保留。",
    "300331": "通用光学及微纳结构的潜在用途不能替代半导体业务证据，按严格口径移出。",
    "300990": "通用温控产品的潜在下游用途不能替代半导体专用设备证据，按严格口径移出。",
    "603155": "通用助剂或有机硅产品不能替代直接半导体材料业务证据，按严格口径移出。",
    "603928": "通用树脂及材料的潜在用途不能替代直接半导体业务证据，按严格口径移出。",
    "300538": "现有公司资料为中高端化工及电子材料销售，未形成明确半导体产品或业务口径，移出半导体。",
    "300721": "现有公司资料为醇醚、醇醚酯等有机化工产品，未形成直接半导体材料业务证据，移出半导体。",
}
EVIDENCE = {
    "603360": ("百傲化学：2025年年度报告", "2026-04-28", "http://static.cninfo.com.cn/finalpage/2026-04-28/1225219560.PDF"),
    "688127": ("蓝特光学：2025年年度报告", "2026-03-17", "http://static.cninfo.com.cn/finalpage/2026-03-17/1225013060.PDF"),
    "688502": ("茂莱光学：2025年年度报告", "2026-04-11", "http://static.cninfo.com.cn/finalpage/2026-04-11/1225096022.PDF"),
    "605589": ("圣泉集团：2025年年度报告", "2026-04-25", "https://static.cninfo.com.cn/finalpage/2026-04-25/1225187103.PDF"),
    "002643": ("万润股份：投资者关系活动记录", "2025-05-15", "https://static.cninfo.com.cn/finalpage/2025-05-15/1223557836.PDF"),
    "300537": ("广信材料：2025年年度报告", "2026-04-29", "http://static.cninfo.com.cn/finalpage/2026-04-29/1225224606.PDF"),
    "603297": ("永新光学：2025年年度报告", "2026-04-23", "http://dataclouds.cninfo.com.cn/shgonggao/hsomarket/2026/20260423/448b76eae61a4a319ca23a7b04870752.PDF"),
    "688727": ("恒坤新材：2025年年度报告", "2026-04-27", "http://dataclouds.cninfo.com.cn/shgonggao/hsomarket/2026/20260427/f905a36a51984ea8a2d4f15d24019a04.PDF"),
    "688720": ("艾森股份：2025年年度报告", "2026-04-25", "https://static.cninfo.com.cn/finalpage/2026-04-25/1225196094.PDF"),
}


def make_reason(code, concepts, profiles):
    if code in CUSTOM_REASON:
        return CUSTOM_REASON[code]
    p = profiles.get(code, {})
    business = str(p.get("business") or "").strip()
    products = str(p.get("products") or "").strip()
    thirds = "、".join(x.split("-", 1)[1] for x in concepts)
    detail = f"主营为「{business[:180]}」，主要产品包括「{products[:220]}」。" if business or products else "结合公司既有主营资料，"
    return f"iFinD 公司资料显示，{detail}本次仅按已核实的{thirds}业务建立半导体标签；通用产品、其他下游或潜在用途不并入，相关度按上市公司主业边界判定。"


def make_drop_reason(code, profiles):
    if code in DROP_REASON:
        return DROP_REASON[code]
    p = profiles.get(code, {})
    business = str(p.get("business") or "").strip()
    products = str(p.get("products") or "").strip()
    detail = f"现有主营资料为「{business[:180]}」，产品为「{products[:220]}」。" if business or products else "现有资料"
    return f"{detail}未取得直接半导体产品、专用设备、零部件或股权联系证据，按严格口径移出半导体；股票本身及其他真实板块标签保留。"


def build_dry_run():
    # 首次写入后发现旧槽位交叉配对风险；始终从首次写入前备份重建，不在错误候选上补丁。
    base_path = SRC.with_name("watchlist_concept.json.bak_20261129_211118_semiconductor_hierarchy")
    assert base_path.exists(), f"缺少首次写入前备份：{base_path}"
    original = json.loads(base_path.read_text(encoding="utf-8"))
    current_records = json.loads(SRC.read_text(encoding="utf-8"))
    protected = [json.loads(p.read_text(encoding="utf-8")) for p in PROTECTS]
    old_rows = json.loads(OLD_AUDIT.read_text(encoding="utf-8"))
    old = {x["code"]: x for x in old_rows}
    old_codes = set(old)
    assert len(old_rows) == 161 and len(old) == 161
    assert len(original) == 5409 and sum(isinstance(v, dict) for v in original.values()) == 5408
    current_semi = {code for code, rec in original.items() if isinstance(rec, dict) and any(cat == "半导体" for cat, _ in active_pairs(rec))}
    # NEW_MAP 中 4 只股票曾被编号槽位遮蔽，也必须进入恢复目标。
    target = old_codes | current_semi | set(ADD_MAP) | set(NEW_MAP)
    expected_add = set("""002049 300046 300053 300077 300327 300623 300661 300671 300782 600198
    603160 603501 688048 688052 688107 688153 688213 688216 688230 688234 688249 688325
    688352 688380 688381 688403 688458 688478 688484 688486 688498 688508 688584 688728
    688783 688798 688981""".split())
    # 上游摘要写 38 只，但明确代码逐项去重后实际为 37 只；以代码清单为准。
    assert len(ADD_MAP) == len(expected_add) == 37 and set(ADD_MAP) == expected_add
    assert not (set(ADD_MAP) & current_semi), set(ADD_MAP) & current_semi
    unmapped = (current_semi - old_codes - set(ADD_MAP) - DROP) - set(NEW_MAP)
    assert not unmapped, f"现行保留股缺显式映射：{sorted(unmapped)}"
    assert not (DROP & set(ADD_MAP))
    data = copy.deepcopy(original)
    profiles = load_profiles()
    audit_rows = []
    counts = Counter()
    mark = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for code in sorted(target):
        assert code in data, f"目标股票不存在：{code}"
        rec = data[code]
        before_pairs = active_pairs(rec)
        expected_other = []
        # 当前正式文件也是其他板块的数据源；半导体重建不得回滚刚完成的全板块清理。
        sources = [rec] + [w.get(code, {}) for w in protected] + [current_records.get(code, {})]
        numbered_cats = {cat for source in sources for cat, _ in numbered_pairs(source)}
        for source in sources:
            # 编号槽位是明确配对；legacy 只补充任何编号槽位都没有的其他板块。
            pairs = numbered_pairs(source) + [(cat, con) for cat, con in legacy_pairs(source)
                                             if cat not in numbered_cats]
            for cat, con in pairs:
                if cat != "半导体" and (cat, con) not in expected_other:
                    expected_other.append((cat, con))
        # 其他板块下的半导体裸名也是旧串标签，不作为该板块的真实概念保留。
        expected_other = [(cat, con) for cat, con in expected_other if con not in {"半导体", "半导体存储"}]
        # 同一类别已有具体概念时，空概念只是旧槽位占位，不是一个额外标签。
        expected_other = [(cat, con) for cat, con in expected_other
                          if con or not any(c == cat and cc for c, cc in expected_other)]
        old_semi = [con for cat, con in before_pairs if cat == "半导体"]
        is_drop = code in DROP
        if is_drop:
            # 被移出股票的其他板块中，当天粗分类脚本也可能串入半导体三级名；一并清理。
            expected_other = [(cat, con) for cat, con in expected_other if con not in VALID]
            concepts = []
            verdict = "摘除"
            reason = old[code]["reason"] if code in old and old[code]["action"] == "摘除" else make_drop_reason(code, profiles)
            action = "移出"
        else:
            if code in old:
                concepts = convert_old(code, [c for p in old[code]["pairs"] if p["category"] == "半导体" for c in p["concepts"]])
                verdict = old[code]["verdict"]
                reason = CUSTOM_REASON.get(code, old[code]["reason"])
            else:
                concepts = ADD_MAP[code] if code in ADD_MAP else NEW_MAP[code]
                verdict = "相关" if code in RELATED else "核心"
                reason = make_reason(code, concepts, profiles)
            assert concepts and set(concepts) <= VALID, (code, concepts)
            action = "新增" if code in ADD_MAP else "恢复" if code in old and code not in current_semi else "纠错"
            if code not in ADD_MAP and old_semi == concepts:
                action = "保留"
        counts[action] += 1

        # 其他板块也必须经过全板块逐股决策表，禁止旧备份中的行业粗标签回潮。
        expected_other = apply_category_overrides(code, expected_other)
        groups = OrderedDict()
        for cat, con in expected_other + ([("半导体", con) for con in concepts] if concepts else []):
            groups.setdefault(cat, [])
            if con and con not in groups[cat]:
                groups[cat].append(con)
        assert len(groups) <= 9, f"标签类别超过9个：{code} {list(groups)}"
        for i in range(1, 10):
            rec.pop(f"category{i}", None)
            rec.pop(f"concept{i}", None)
        rec.pop("category", None)
        rec.pop("concept", None)
        for i, (cat, cons) in enumerate(groups.items(), 1):
            rec[f"category{i}"] = cat
            rec[f"concept{i}"] = cons[0] if len(cons) == 1 else cons if cons else ""
        cats = list(groups)
        rec["category"] = cats[0] if len(cats) == 1 else "|".join(cats)
        flat_cons = [con for cat in cats for con in groups[cat]]
        rec["concept"] = flat_cons[0] if len(cats) == 1 and len(flat_cons) == 1 else flat_cons if len(cats) == 1 else "|".join(flat_cons)

        after_pairs = active_pairs(rec)
        assert {(cat, con) for cat, con in after_pairs if cat != "半导体"} == set(expected_other), (code, expected_other, after_pairs)
        assert [con for cat, con in after_pairs if cat == "半导体"] == concepts, (code, concepts, after_pairs)
        misplaced = [(cat, con) for cat, con in after_pairs if cat != "半导体" and con in VALID]
        assert not misplaced, f"半导体三级概念串入其他板块：{code} {misplaced}"
        assert not is_drop or not any(cat == "半导体" for cat, _ in after_pairs)

        stale = set(old_semi)
        if code in old:
            stale |= {c for p in old[code]["pairs"] if p["category"] == "半导体" for c in p["concepts"]}
        for source in protected:
            stale |= {con for cat, con in all_pairs(source.get(code, {})) if cat == "半导体"}
        active_concepts = {con for _, con in after_pairs if con}
        reasons = rec.get("concept_reason") if isinstance(rec.get("concept_reason"), dict) else {}
        descs = rec.get("concept_desc") if isinstance(rec.get("concept_desc"), dict) else {}
        for key in list(reasons):
            if key in stale and key not in active_concepts:
                reasons.pop(key, None)
        for key in list(descs):
            if key in stale and key not in active_concepts:
                descs.pop(key, None)
        for con in concepts:
            second, third = con.split("-", 1)
            reasons[con] = reason
            descs[con] = TAX[second]["children"][third]
            descs[second] = TAX[second]["description"]
        if reasons:
            rec["concept_reason"] = reasons
        else:
            rec.pop("concept_reason", None)
        if descs:
            rec["concept_desc"] = descs
        else:
            rec.pop("concept_desc", None)
        synchronize_concept_metadata(rec, code, before_pairs, after_pairs)

        if concepts:
            rec["semiconductor_verdicts"] = {"半导体": verdict}
            rec["tag_verdict"] = verdict
            rec["tag_evidence"] = "text"
        else:
            rec.pop("semiconductor_verdicts", None)
            if not after_pairs:
                rec.pop("tag_verdict", None)
                rec.pop("tag_evidence", None)
        rec["semiconductor_audited_at"] = DATE
        if code in old:
            ev = old[code]
            title, ev_date, url = ev.get("evidence_title", ""), ev.get("evidence_date", ""), ev.get("evidence_url", "")
        else:
            title, ev_date, url = "iFinD 公司资料（主营与主要产品）", DATE, ""
        if code in EVIDENCE:
            title, ev_date, url = EVIDENCE[code]
        rec["semiconductor_evidence"] = {
            "title": title, "date": ev_date, "url": url,
            "profile_source": "iFinD 公司资料；旧股另沿用 2026-10-27 逐股审计证据",
            "profile_asof": DATE,
        }
        rec["semiconductor_audit_20261129"] = {
            "action": action, "old_pairs": [["半导体", con] for con in old_semi],
            "new_pairs": [["半导体", con] for con in concepts],
            "verdict": verdict, "reason": reason,
        }
        rec["updated_at"] = mark
        audit_rows.append({
            "code": code, "name": rec.get("name", ""), "action": action,
            "old_concepts": old_semi, "new_concepts": concepts,
            "verdict": verdict, "reason": reason,
            "evidence_title": title, "evidence_date": ev_date, "evidence_url": url,
        })

    # 非目标记录继承 dry-run 时的正式文件，绝不能被历史备份覆盖。
    for code, rec in current_records.items():
        if code not in target:
            data[code] = copy.deepcopy(rec)
    for code in current_records:
        if code not in target:
            assert data[code] == current_records[code], f"非目标股票被修改：{code}"
    for row in audit_rows:
        rec = data[row["code"]]
        for con in row["new_concepts"]:
            second, third = con.split("-", 1)
            assert con in VALID and third and rec["concept_reason"].get(con)
            assert rec["concept_desc"].get(con) == TAX[second]["children"][third]
            assert rec["concept_desc"].get(second) == TAX[second]["description"], (
                row["code"], con, second, rec["concept_desc"].get(second), TAX[second]["description"])
    after_semi = {code for code, rec in data.items() if isinstance(rec, dict) and any(cat == "半导体" for cat, _ in active_pairs(rec))}
    assert not (after_semi & DROP), after_semi & DROP
    assert set(ADD_MAP) <= after_semi
    forbidden = {"光刻机", "光刻胶", "半导体存储", "先进封装", "半导体", "半导体材料", "半导体设备", "晶圆制造"}
    assert not any(con in forbidden for code in after_semi for con in semi_concepts(data[code]))
    assert any(cat == "PCB" for cat, _ in active_pairs(data["002436"]))
    assert any(cat == "电池" for cat, _ in active_pairs(data["300037"]))
    assert any(cat == "超节点" for cat, _ in active_pairs(data["002436"]))
    assert any(cat == "地产" for cat, _ in active_pairs(data["600246"]))

    preview_bytes = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    PREVIEW.write_bytes(preview_bytes)
    AUDIT_OUT.write_text(json.dumps(audit_rows, ensure_ascii=False, indent=1), encoding="utf-8")
    source_sha = hashlib.sha256(SRC.read_bytes()).hexdigest()
    preview_sha = hashlib.sha256(preview_bytes).hexdigest()
    STATE.write_text(json.dumps({"source_sha256": source_sha, "preview_sha256": preview_sha, "created_at": mark}, indent=1), encoding="utf-8")
    second_counts = Counter(con.split("-", 1)[0] for code in after_semi for con in semi_concepts(data[code]))
    summary = {
        "source_records": len(original) - 1, "source_semiconductor": len(current_semi),
        "target": len(target), "after_semiconductor": len(after_semi),
        "actions": dict(counts), "second_level": len(second_counts),
        "third_level_used": len({con for code in after_semi for con in semi_concepts(data[code])}),
        "second_membership": dict(second_counts), "source_sha256": source_sha, "preview_sha256": preview_sha,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("预览：", PREVIEW)
    print("逐股审计：", AUDIT_OUT)
    print("dry-run 全部断言通过，正式文件尚未修改。")
    return summary


def apply_preview():
    state = json.loads(STATE.read_text(encoding="utf-8"))
    source_sha = hashlib.sha256(SRC.read_bytes()).hexdigest()
    assert source_sha == state["source_sha256"], "源文件在 dry-run 后已变化；请重新 dry-run，禁止覆盖并行改动"
    preview_bytes = PREVIEW.read_bytes()
    assert hashlib.sha256(preview_bytes).hexdigest() == state["preview_sha256"], "预览文件指纹不一致"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = SRC.with_name(SRC.name + f".bak_{stamp}_semiconductor_hierarchy")
    shutil.copy2(SRC, backup)
    tmp = SRC.with_name(SRC.name + f".tmp_{stamp}")
    tmp.write_bytes(preview_bytes)
    os.replace(tmp, SRC)
    assert SRC.read_bytes() == preview_bytes
    assert hashlib.sha256(backup.read_bytes()).hexdigest() == source_sha
    print("已原子写入：", SRC)
    print("写入前备份：", backup)
    print("备份指纹与 dry-run 源文件一致；未修改任何旧备份。")


if __name__ == "__main__":
    if "--apply" in sys.argv:
        apply_preview()
    else:
        build_dry_run()
