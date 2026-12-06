# -*- coding: utf-8 -*-
"""AI应用板块内部重构（2026-12-06，第九批）。

触发（owner）：「AI应用看看能否继续优化」→ 选中 A/B/C/D 四包全做。

发现：
  1. `AI企业服务-行业应用` 是垃圾桶：8 家游戏、3 家电商代运营、3 家通信增值、
     1 家医疗 IT；
  2. `AI企业服务-软件开发` 77 只是 12-05 按行业名「软件和信息技术服务业」整批倒进来的，
     与描述「AI 辅助软件开发（Copilot）」不符，内含金融/医疗/政务/工业能源/通信/
     基础软件六大垂直域，以及快意电梯/金财互联/酷特智能/汽轮科技等非软件公司；
  3. 办公/大模型/制造/运维/养老等小桶也有错位；
  4. `AI视觉` 与描述矛盾：8 只安防硬件仍挂在 CV 算法组，另有 4 只视频/版权内容。

四包：
  A 板内错位归组（24 处）
  B 软件开发 77 只垂直拆分（61 只分流；东软/久其留作「综合软件」）
  C 非 AI 公司出板 + 跨板补位（20 处，EDA 两只为并列补位）
  D AI视觉语义归一（13 处：8 安防 + 大恒 → 物理AI；4 内容 → AI内容）

用法：
    python stock_hunter/cleanup_ai_app_20261206.py            # dry-run
    python stock_hunter/cleanup_ai_app_20261206.py --apply
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
DESC_FP = ROOT / "config" / "concept_desc.json"
BACKUP_DIR = ROOT / "backup"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"
MARK = "ai_app_cleanup_20261206"

NEW_DESC = {
    "AI企业服务-金融IT": "银行、保险、证券、支付与金融机具的 IT 系统与软件。",
    "AI企业服务-医疗IT": "医院信息系统（HIS/CIS）、电子病历与医疗信息化。",
    "AI企业服务-工业与能源IT": (
        "面向工业、能源、矿山、交通、建筑等垂直行业的软件与信息化"
        "（MES/工业软件/电力、矿山、轨交、建筑信息化）。"),
    "AI企业服务-通信与运营商IT": "电信运营商与通信工程的 IT 服务、计费、网管与增值服务。",
    "AI企业服务-基础软件与开发工具": (
        "操作系统、数据库、中间件、ERP/OA、CAD/EDA、OCR、字体与开发工具。"),
    # 既有三级口径更新（名字不变，避免历史键断裂）
    "AI企业服务-软件开发": (
        "综合软件开发与 IT 服务（未细分行业）；细分见金融/医疗/政务/工业/通信/"
        "基础软件三级。"),
    "AI企业服务-政务": "AI 政务与公共安全（公安、应急、财政、人社等）。",
    "AI企业服务-教育": "AI 教育、校园与考试信息化。",
    "AI企业服务-制造": "AI+制造（质检、排产）与制造业信息化。",
    "AI企业服务-行业应用": "行业应用软件（未细分行业）。",
}

# ---------- A：AI应用板内错位归组 ----------
# (code, 旧三级, [(新二级, 新三级)…], 理由)
A_INBOARD = [
    # 行业应用里的游戏 8 只
    ("002517", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "恺英网络：页游/手游研发发行"),
    ("002602", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "世纪华通：游戏（盛趣/点点互动）"),
    ("002605", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "姚记科技：扑克牌+休闲游戏"),
    ("300031", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "宝通科技：移动游戏发行"),
    ("300043", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "星辉娱乐：游戏+玩具"),
    ("300315", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "掌趣科技：移动游戏研发"),
    ("300533", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "冰川网络：网游研发运营"),
    ("603444", "AI企业服务-行业应用", [("AI内容", "AI内容-游戏")], "吉比特：网游研发运营"),
    # 电商代运营/营销
    ("003010", "AI企业服务-行业应用", [("AI内容", "AI内容-营销")], "若羽臣：品牌电商代运营"),
    ("300518", "AI企业服务-行业应用", [("AI内容", "AI内容-营销")], "新迅达：直播电商服务"),
    ("301110", "AI企业服务-行业应用", [("AI内容", "AI内容-营销")], "青木科技：电商代运营/数字营销"),
    # 通信增值 → IT 服务
    ("002467", "AI企业服务-行业应用", [("AI企业服务", "AI企业服务-IT服务")], "二六三：云通信/企业通信服务"),
    ("301382", "AI企业服务-行业应用", [("AI企业服务", "AI企业服务-IT服务")], "蜂助手：数字商品与通信增值服务"),
    ("600289", "AI企业服务-行业应用", [("AI企业服务", "AI企业服务-IT服务")], "ST信通：通信工程与 IT 服务"),
    # 医疗 IT
    ("603990", "AI企业服务-行业应用", [("AI企业服务", "AI企业服务-医疗IT")], "麦迪科技：临床医疗信息系统（CIS）"),
    # 办公桶错位
    ("002322", "AI企业服务-办公", [("AI企业服务", "AI企业服务-工业与能源IT")], "理工能科：电力造价/电力信息化软件"),
    ("002474", "AI企业服务-办公", [("AI企业服务", "AI企业服务-政务")], "榕基软件：政务/海关/质检信息化"),
    ("002995", "AI企业服务-办公", [], "天地在线：广告营销 SaaS，非办公软件（保留营销组）"),
    ("300170", "AI企业服务-办公", [("AI企业服务", "AI企业服务-基础软件与开发工具")], "汉得信息：ERP 实施与数字化服务"),
    # 大模型桶错位
    ("300002", "AI企业服务-大模型", [("AI内容", "AI内容-游戏")], "神州泰岳：游戏（壳木游戏）为收入主力，保留运维"),
    ("601949", "AI企业服务-大模型", [("AI内容", "AI内容-出版")], "中国出版：出版发行，非大模型研发"),
    # 制造桶错位
    ("688083", "AI企业服务-制造", [("AI企业服务", "AI企业服务-基础软件与开发工具")], "中望软件：CAD/CAM/CAE 研发设计软件"),
    # 运维/养老
    ("002178", "AI企业服务-运维", [("AI企业服务", "AI企业服务-智慧城市")], "延华智能：智慧城市/智能建筑，非 AIOps"),
    ("002093", "AI企业服务-养老", [("AI企业服务", "AI企业服务-教育")], "国脉科技：福州理工学院学历教育为主"),
]

# ---------- B：软件开发 77 只垂直拆分 ----------
B_GROUPS = {
    "AI企业服务-金融IT": {
        "300231": "银信科技：银行 IT 基础设施运维",
        "300380": "安硕信息：信贷风险管理与银行 IT",
        "300465": "高伟达：银行 IT 解决方案",
        "300468": "四方精创：银行 IT 解决方案",
        "300872": "天阳科技：银行 IT 解决方案",
        "688588": "凌志软件：证券/保险/银行对日 IT",
        "688590": "新致软件：保险 IT 解决方案",
        "301208": "中亦科技：金融行业 IT 运维服务",
        "300448": "浩云科技：金融安防与司法物联网",
    },
    "AI企业服务-医疗IT": {
        "300451": "创业慧康：医院信息系统（HIS）",
        "300550": "和仁科技：医院信息系统与电子病历",
        "688246": "嘉和美康：电子病历与临床信息化",
        "301337": "亚华电子：医院呼叫/护理信息化",
    },
    "AI企业服务-政务": {
        "300074": "华平股份：应急指挥与视频会议",
        "300075": "数字政通：数字城管与政务信息化",
        "300098": "高新兴：公安物联网与智慧执法",
        "300523": "辰安科技：应急管理信息化",
        "300588": "熙菱信息：公安信息化",
        "300605": "恒锋信息：政务与智慧城市信息化",
        "300730": "科创信息：政务信息化（湖南）",
        "600728": "佳都科技：轨交/公安智能化",
        "688038": "中科通达：公安交通信息化",
        "688051": "佳华科技：环保/智慧城市物联网",
        "688232": "新点软件：政务与招投标信息化",
        "688579": "地纬智能：人社/政务信息化",
    },
    "AI企业服务-教育": {
        "300235": "方直科技：中小学教育信息化",
        "300645": "正元智慧：校园一卡通/智慧校园",
        "301185": "鸥玛软件：考试与测评信息化",
    },
    "AI企业服务-工业与能源IT": {
        "300275": "梅安森：矿山安全监测信息化",
        "301195": "北路智控：智能矿山信息系统",
        "688078": "龙软科技：煤矿地理信息软件",
        "688109": "品茗科技：建筑行业软件",
        "688479": "友车科技：汽车经销 ERP",
        "300996": "普联软件：石化行业财务/ERP 软件",
        "301315": "威士顿：烟草工业软件",
        "688291": "金橙子：激光加工运动控制系统",
        "920415": "恒拓开源：航空/车联网行业软件",
    },
    "AI企业服务-通信与运营商IT": {
        "002316": "亚联发展：专网通信与行业信息化",
        "002544": "普天科技：通信工程与网络服务",
        "300025": "华星创业：通信网络优化服务",
        "300047": "天源迪科：电信运营商 IT",
        "300050": "世纪鼎利：通信测试与优化",
        "300578": "会畅科技：企业视频会议与云通信",
        "300597": "吉大通信：通信工程设计与服务",
        "300603": "立昂技术：通信工程与安防信息化",
    },
    "AI企业服务-基础软件与开发工具": {
        "301270": "汉仪股份：字体设计与字库软件",
        "300598": "诚迈科技：操作系统与软件服务",
        "603039": "泛微网络：协同办公（OA）软件",
        "688435": "英方软件：数据复制与备份软件",
        "688615": "合合信息：OCR/文档智能与商业大数据",
        "688657": "浩辰软件：CAD 软件",
        "688692": "达梦数据：数据库软件",
        "688695": "中创股份：中间件软件",
        "301269": "华大九天：EDA 工具软件",
        "688206": "概伦电子：EDA 工具与器件建模",
    },
    "AI企业服务-制造": {
        "600845": "宝信软件：钢铁 MES 与工业软件",
    },
    "AI企业服务-行业应用": {
        "300678": "中科信息：烟草/政务智能识别应用",
        "688562": "航天软件：航天军工行业软件",
    },
    "AI企业服务-软件开发": {
        "600718": "东软集团：综合 IT（医疗/社保/汽车电子）",
        "002279": "久其软件：报表与资产管理通用软件",
    },
    "AI企业服务-财税": {
        "300525": "博思软件：财政非税与电子票据",
    },
}

# ---------- C：非 AI 公司出板 + 跨板补位 ----------
# (code, 目标板块, 目标分段, 理由)
C_MOVES = [
    ("002774", "通用机械", ["电梯与楼宇", "电梯与楼宇-电梯整机"], "快意电梯：电梯整机与安装维保"),
    ("002530", "通用机械", ["压缩与通风", "压缩与通风-热能设备"], "金财互联：热处理设备（原丰东股份）"),
    ("300840", "大消费", ["服装化妆品", "服装化妆品-服装"], "酷特智能：服装 C2M 个性化定制"),
    ("300277", "电力", ["发电设备与工程", "发电设备与工程-燃机与关键零部件"], "汽轮科技：汽轮机/发电设备"),
    ("605287", "地产", ["建材与装饰", "建材与装饰-装饰工程"], "德才股份：建筑装饰工程"),
    ("300368", "金融", ["金融科技", "金融科技-支付认证与财税"], "汇金股份：金融机具（清分/硬币设备）"),
    ("300386", "网络安全", ["密码与身份认证"], "飞天诚信：USB Key/身份认证安全硬件"),
    ("300941", "金融", ["金融科技", "金融科技-支付认证与财税"], "创识科技：支付终端与银行机具"),
    ("300349", "电力", ["电网设备", "电网设备-智能电表与采集"], "金卡智能：智能燃气表与计量采集"),
    ("300789", "交运物流", ["交运物流", "交运物流-公路与铁路"], "唐源电气：轨交牵引供电检测装备"),
    ("300150", "交运物流", ["交运物流", "交运物流-公路与铁路"], "世纪瑞尔：铁路综合监控系统"),
    ("301633", "通用机械", ["重型与搬运装备", "重型与搬运装备-起重与港口"], "港迪技术：港口自动化控制系统"),
    ("300532", "通用机械", ["重型与搬运装备", "重型与搬运装备-叉车与仓储"], "今天国际：智能仓储物流系统"),
    ("301197", "电力", ["发电运营", "发电运营-综合能源服务"], "工大科雅：供热节能与智慧供热"),
    ("688191", "电力", ["电网设备", "电网设备-智能电网与自动化"], "智洋创新：电网智能巡检可视化"),
    ("688171", "电力", ["电网设备", "电网设备-智能电网与自动化"], "纬德信息：电力信息安全与物联网"),
    ("688060", "电力", ["电网设备", "电网设备-智能电网与自动化"], "云涌科技：电力信息安全设备"),
    ("002405", "汽车", ["汽车电子与安全", "汽车电子与安全-电子电气与座舱"], "四维图新：高精地图/智能驾驶"),
    ("300209", "大消费", ["商贸零售", "商贸零售-批发与供应链"], "行云科技：B2B 内贸/出口供应链"),
    ("603613", "大消费", ["商贸零售", "商贸零售-批发与供应链"], "国联股份：B2B 工业品电商"),
    # 安防硬件：按 AI视觉 描述口径归物理AI机器视觉
    ("300270", "物理AI", ["物理AI_机器视觉"], "中威电子：安防视频监控设备"),
    ("300884", "物理AI", ["物理AI_机器视觉"], "狄耐克：楼宇对讲/安防设备"),
    ("301330", "物理AI", ["物理AI_机器视觉"], "熵基科技：生物识别与安防终端"),
    ("688475", "物理AI", ["物理AI_机器视觉"], "萤石网络：智能安防摄像机"),
    ("688619", "物理AI", ["物理AI_机器视觉"], "罗普特：公共安全视频监控"),
    ("920036", "物理AI", ["物理AI_机器视觉"], "觅睿科技：安防摄像机与物联网"),
    ("920198", "物理AI", ["物理AI_机器视觉"], "微创光电：视频监控与安防设备"),
    ("002990", "物理AI", ["物理AI_机器视觉"], "盛视科技：智慧口岸视觉解决方案"),
    ("600288", "物理AI", ["物理AI_机器视觉"], "大恒科技：机器视觉与光机电"),
]

# 并列补位：保留 AI应用 槽位，同时在目标板块补一段
C_PARALLEL = [
    ("301269", "半导体", ["EDA/IP与设计服务", "EDA/IP与设计服务-EDA与测试芯片"], "华大九天：EDA 工具（并列补半导体）"),
    ("688206", "半导体", ["EDA/IP与设计服务", "EDA/IP与设计服务-EDA与测试芯片"], "概伦电子：EDA 工具（并列补半导体）"),
]

# ---------- D：AI视觉语义归一（板内） ----------
D_INBOARD = [
    ("000681", "AI视觉-AI视觉", [("AI内容", "AI内容-出版")], "视觉中国：图片版权与视觉内容素材"),
    ("300556", "AI视觉-AI视觉", [("AI内容", "AI内容-影视短剧")], "丝路视觉：CG/数字视觉内容制作"),
    ("603466", "AI视觉-AI视觉", [("AI内容", "AI内容-影视短剧")], "风语筑：数字展示与 AI 视频"),
    ("300264", "AI视觉-AI视觉", [("AI内容", "AI内容-影视短剧")], "佳创视讯：视频端到端解决方案/VR"),
]


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _ai_slot(rec):
    for i in range(1, 10):
        if rec.get(f"category{i}") == "AI应用":
            return i
    return None


def _add_to_board(rec, board, segments):
    idx = next((i for i in range(1, 10) if rec.get(f"category{i}") == board), None)
    if idx is not None:
        segs = _split(rec.get(f"concept{idx}"))
        for s in segments:
            if s not in segs:
                segs.append(s)
        rec[f"concept{idx}"] = "|".join(segs)
    else:
        free = next(i for i in range(1, 10) if not rec.get(f"category{i}"))
        rec[f"category{free}"] = board
        rec[f"concept{free}"] = "|".join(segments)
    return idx


def _prune_l2(segs):
    """删掉没有对应三级段的裸二级（AI应用板内专用的头部标记）。"""
    return [s for s in segs
            if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]


def _record_meta(rec, descs, pairs, why, now):
    desc = dict(rec.get("concept_desc") or {})
    reason = dict(rec.get("concept_reason") or {})
    for piece in pairs:
        if piece in descs:
            desc.setdefault(piece, descs[piece])
    for item in pairs:
        if isinstance(item, tuple):
            l2, l3 = item
            key = f"{l2}|{l3}"
        else:
            key = item
        reason[key] = f"{why}（2026-12-06 AI应用重构）"
    rec["concept_desc"] = desc
    rec["concept_reason"] = reason
    rec[MARK] = {"at": now, "why": why}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    # ---- 校验 ----
    bad = [k for k in NEW_DESC if k not in NEW_DESC]
    assert not bad
    current_soft = set()
    for code, rec in data.items():
        if not isinstance(rec, dict):
            continue
        for i in range(1, 10):
            if rec.get(f"category{i}") == "AI应用":
                if "AI企业服务-软件开发" in _split(rec.get(f"concept{i}")):
                    current_soft.add(code)
    b_codes = [c for g in B_GROUPS.values() for c in g]
    assert len(b_codes) == len(set(b_codes)), "B 组重复"
    moved_out = {c for c, *_ in C_MOVES}
    expect_soft = current_soft - moved_out
    if set(b_codes) != expect_soft:
        raise SystemExit(
            f"B 覆盖不闭合：多 {sorted(set(b_codes)-expect_soft)}，"
            f"少 {sorted(expect_soft-set(b_codes))}")
    for code, old, pairs, why in A_INBOARD + D_INBOARD:
        rec = data.get(code) or {}
        idx = _ai_slot(rec)
        if idx is None or old not in _split(rec.get(f"concept{idx}")):
            raise SystemExit(f"{code} 不在 {old}")
        for _, l3 in pairs:
            if l3 not in NEW_DESC and l3 not in descs:
                raise SystemExit(f"新三级未登记：{l3}")
    for code, board, segs, why in C_MOVES + C_PARALLEL:
        if code not in data:
            raise SystemExit(f"缺记录 {code}")
        for s in segs:
            if "-" in s and s not in NEW_DESC and s not in descs:
                raise SystemExit(f"目标三级未登记：{s}")

    audit = []

    # ---- A + D：板内 ----
    for code, old, pairs, why in A_INBOARD + D_INBOARD:
        rec = data[code]
        idx = _ai_slot(rec)
        segs = _split(rec.get(f"concept{idx}"))
        segs.remove(old)
        for l2, l3 in pairs:
            if l2 not in segs:
                segs.append(l2)
            if l3 not in segs:
                segs.append(l3)
        segs = _prune_l2(segs)
        if segs:
            rec[f"concept{idx}"] = "|".join(segs)
        else:
            rec.pop(f"category{idx}", None)
            rec.pop(f"concept{idx}", None)
        _record_meta(rec, {**descs, **NEW_DESC}, pairs or [old], why, now)
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "action": "inboard",
                      "from": old, "to": "|".join(l3 for _, l3 in pairs) or "（移除）", "why": why})

    # ---- B：软件开发拆分 ----
    for l3, group in B_GROUPS.items():
        for code, why in group.items():
            rec = data[code]
            idx = _ai_slot(rec)
            segs = _split(rec.get(f"concept{idx}"))
            if "AI企业服务-软件开发" not in segs:
                raise SystemExit(f"{code} 已不在软件开发")
            segs.remove("AI企业服务-软件开发")
            if "AI企业服务" not in segs:
                segs.append("AI企业服务")
            if l3 not in segs:
                segs.append(l3)
            segs = _prune_l2(segs)
            rec[f"concept{idx}"] = "|".join(segs)
            _record_meta(rec, {**descs, **NEW_DESC}, [("AI企业服务", l3)], why, now)
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "action": "split",
                          "from": "AI企业服务-软件开发", "to": l3, "why": why})

    # ---- C：出板 / 跨板补位 ----
    for code, board, segments, why in C_MOVES:
        rec = data[code]
        for i in (1, 2, 3, 4, 5, 6, 7, 8, 9):
            if rec.get(f"category{i}") == "AI应用":
                rec.pop(f"category{i}", None)
                rec.pop(f"concept{i}", None)
        _add_to_board(rec, board, segments)
        pairs = [(segments[0], segments[1])] if len(segments) == 2 else [segments[0]]
        _record_meta(rec, {**descs, **NEW_DESC}, pairs, why, now)
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "action": "out",
                      "from": "AI应用", "to": f"{board}/{segments[-1]}", "why": why})

    for code, board, segments, why in C_PARALLEL:
        rec = data[code]
        _add_to_board(rec, board, segments)
        _record_meta(rec, {**descs, **NEW_DESC}, [(segments[0], segments[1])], why, now)
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "action": "parallel",
                      "from": "AI应用", "to": f"+{board}/{segments[-1]}", "why": why})

    # ---- 收尾：legacy 字段镜像首槽 ----
    touched = {x["code"] for x in audit}
    for code in touched:
        rec = data[code]
        rec["category"] = rec.get("category1") or ""
        rec["concept"] = rec.get("concept1") or ""

    for a in audit:
        print(f"  {a['action']:8s} {a['code']} {a['name']}: {a['from']} → {a['to']}")
    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_ai_app_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "ai_app_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
