# -*- coding: utf-8 -*-
"""机器人板块瘦身：非机器人主业按主业迁出（2026-12-06）。

owner：「机器人板块继续核查 我总觉得太杂了 不大对劲」。
定稿口径（owner 三选全取推荐项）：
  1. 「智能装备与机床」只留**真自动化**（机床/刀具、工业自动化、工控、物流自动化、
     机器人集成、3C/显示设备）；印刷包装/纺织/玻璃/焊接/制药等专用设备按主业迁出。
  2. 汽车零部件**只留机器人链**（双环传动 RV、豪能丝杠、拓普执行器、三花机电执行器、
     万向钱潮丝杠、夏厦/中大/五洲/贝斯特/双林/国机精工等），纯汽车件回汽车。
  3. 长尾按主业全部迁出（工程机械→通用机械；环保→环保与公用；农机→大农业；
     电梯→通用机械；医疗→医药；眼镜/家电→大消费；油气装备→石油；建筑→地产；
     化工材料→化工）。

判定依据：`t_io/validation/unclassified/robot_board_audit_20261206.json` 里
每只票的东财三级行业链（2026-12-06 抓取），迁移表逐只人工核对。

保留但需说明的例外（不迁）：
  · 爱仕达（002403）：自有钱江机器人（工业机器人整机），非纯家电；
  · 汉宇集团（300403）：子公司同川科技做谐波减速器；
  · 同益中/南山智尚：UHMWPE 纤维=机器人腱绳材料；
  · 中欣氟材/新瀚新材：DFBP→PEEK 机器人轻量化材料链；
  · 恒立液压/艾迪精密：丝杠/减速器在研或量产（工程机械主业之外的机器人第二曲线）；
  · 富临精工/震裕科技：电关节/丝杠已量产。

只改机器人槽：迁出=删该槽+目标板块槽（若无）；其它槽位与 legacy 字段不动。
备份 `backup/`，审计 `t_io/validation/unclassified/robot_board_cleanup_20261206.json`。

用法：
    python stock_hunter/cleanup_robot_board_20261206.py            # dry-run
    python stock_hunter/cleanup_robot_board_20261206.py --apply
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
MARK = "robot_board_cleanup_20261206"
SRC = "机器人"

GM = "通用机械"
GM_HEAVY = "重型与搬运装备-重型装备"
GM_FORK = "重型与搬运装备-叉车与仓储"
GM_PORT = "重型与搬运装备-起重与港口"
GM_POWER = "重型与搬运装备-动力机械"
GM_HEAT = "压缩与通风-热能设备"
GM_COMP = "压缩与通风-压缩机"
GM_FAN = "压缩与通风-风机与通风"
GM_ELEV = "电梯与楼宇-电梯整机"
GM_ELEV_P = "电梯与楼宇-电梯部件"
GM_TOOL = "基础件与工具-工具与模具"
GM_INST = "基础件与工具-精密件与仪器"
GM_BEAR = "基础件与工具-轴承与传动件"

ENV = "环保与公用"
ENV_WATER = "环保与水务-环境治理"
ENV_GAS = "燃气与供热-燃气"

AGRI = "大农业"
AGRI_MACH = "农机与农服-农机装备"

PHARMA = "医药"
PHARMA_DEV = "医疗器械与诊断-医疗设备"
PHARMA_IMPL = "医疗器械与诊断-医疗器械"

CONSUMER = "大消费"
C_APPL_PERSONAL = "家电-个护电器"
C_APPL_SMALL = "家电-小家电"
C_APPL_KITCHEN = "家电-厨电"
C_APPL_WHITE = "家电-白电"
C_STATIONERY = "商贸零售-文化用品"

LIGHT = "轻工制造"
LIGHT_HOME = "家居家具-家居"

CHEM = "化工"
CHEM_FINE = "精细化工-基础与中间体"
CHEM_POLY = "高分子材料-塑料与橡胶"

AUTO = "汽车"
A_CHASSIS = "底盘与传动-底盘结构"
A_DRIVE = "底盘与传动-传动与离合"
A_BRAKE = "底盘与传动-转向与制动"
A_ENGINE = "发动机与热管理-发动机零部件"
A_THERMAL = "发动机与热管理-热管理与管路"
A_BODY = "车身与内外饰-车身与冲压件"
A_TRIM = "车身与内外饰-内外饰件"
A_ELEC = "汽车电子与安全-电子电气与座舱"
A_WHEEL = "车轮轮胎与压铸-轮毂与压铸"
A_TIRE = "车轮轮胎与压铸-轮胎与钢圈"
A_TOOL = "制造装备-装备与模具"
A_MOTO = "整车与摩托-摩托与设计"

MIL = "军工"
MIL_GROUND = "地面装备与无人系统-地面兵装"
MIL_ELEC = "军工电子与元器件-连接器与被动元件"

OIL = "石油"
OIL_EQ = "油气装备-油气设备"

ESTATE = "地产"
ESTATE_PARK = "商业地产与物业-商业地产"
ESTATE_INFRA = "基建施工-基建施工"
ESTATE_GARDEN = "工程设计与园林-园林与市政"

BAT = "电池"
BAT_EQ_FRONT = "锂电设备-前段与极片设备"
BAT_EQ_MID = "锂电设备-中后段设备"
BAT_EQ_TEST = "锂电设备-检测设备"

PWR = "电力"
PWR_GEN = "发电设备与工程-发电整机与辅机"
PWR_SWITCH = "电网设备-开关与成套设备"
PWR_CABLE = "电网设备-电线电缆"
PWR_PSU = "电力电子与电源-电源与磁性组件"

SEMI = "半导体"
SEMI_TEST = "半导体设备-量测与检测"
SEMI_PKG = "半导体设备-封装设备"
SEMI_SOC = "芯片设计-SoC与端侧AI"
SEMI_ANA = "芯片设计-模拟与电源管理"

CE = "消费电子"
CE_OPT = "光学与显示-光学元件与镜头"
CE_PANEL = "光学与显示-显示面板与模组"
CE_EMS = "消费电子制造-组装与EMS"
CE_STRUCT = "消费电子制造-精密结构件"
CE_CONN = "消费电子制造-连接器与线材"
CE_PASS = "被动元件与精密件-其他电子元件"

PCB = "PCB"
PCB_RIGID = "通用板与FPC-通用刚性板"

AI = "AI应用"
AI_VISION = "AI视觉-AI视觉"
AI_IND = "AI企业服务-行业应用"

CLOUD = "云计算"
CLOUD_MSG = "云通信与运营商-云通信与消息"

NONF = "有色金属"
NONF_STEEL = "其他材料与配套-钢铁与制品"

# code: (板块, 二级|三级, 迁出理由)
MOVES = {
    # ── 工程机械 / 矿山 / 重型装备 → 通用机械 ──
    "920839": (GM, GM_HEAVY, "万通液压：液压油缸（工程机械/煤机）"),
    "603280": (GM, GM_HEAVY, "南方路机：沥青/混凝土搅拌设备"),
    "600815": (GM, GM_HEAVY, "厦工股份：装载机/挖掘机"),
    "920599": (GM, GM_HEAVY, "同力股份：矿用宽体自卸车"),
    "603273": (GM, GM_HEAVY, "天元智能：加气混凝土装备（原标签误挂本体与整机-人形）"),
    "920245": (GM, GM_HEAVY, "威博液压：液压动力单元"),
    "000680": (GM, GM_HEAVY, "山推股份：推土机/工程机械"),
    "000425": (GM, GM_HEAVY, "徐工机械：工程机械整机"),
    "920101": (GM, GM_HEAVY, "志高机械：凿岩机/工程机械"),
    "920942": (GM, GM_HEAVY, "恒立钻具：盾构/矿用钻具"),
    "001226": (GM, GM_HEAVY, "拓山重工：工程机械零部件"),
    "000528": (GM, GM_HEAVY, "柳工：装载机/挖掘机"),
    "603338": (GM, GM_HEAVY, "浙江鼎力：高空作业平台"),
    "300201": (GM, GM_HEAVY, "海伦哲：高空作业车/电力抢修车"),
    "301079": (GM, GM_HEAVY, "邵阳液压：液压件（工程机械）"),
    "920706": (GM, GM_HEAVY, "铁拓机械：沥青混合料搅拌设备"),
    "605389": (GM, GM_HEAVY, "长龄液压：液压中央回转接头/张紧装置"),
    "300210": (GM, GM_HEAVY, "森远股份：道路养护/除雪机械"),
    "600528": (GM, GM_HEAVY, "中铁工业：盾构机/TBM/道岔"),
    "603135": (GM, GM_HEAVY, "中重科技：冶金成套装备"),
    "600262": (GM, GM_HEAVY, "北方股份：矿用自卸车"),
    "603012": (GM, GM_HEAVY, "创力集团：煤矿综采装备"),
    "600582": (GM, GM_HEAVY, "天地科技：煤矿开采装备与安全"),
    "002526": (GM, GM_HEAVY, "山东矿机：煤矿输送/支护装备"),
    "300099": (GM, GM_HEAVY, "尤洛卡：煤矿安全监测装备"),
    "300837": (GM, GM_HEAVY, "浙矿股份：矿山破碎筛分装备"),
    "300818": (GM, GM_HEAVY, "耐普矿机：矿机耐磨备件"),
    "600980": (GM, GM_HEAVY, "北矿科技：矿冶装备/磁选"),
    "920061": (GM, GM_HEAVY, "西磁科技：磁选除铁设备"),
    "300092": (GM, GM_HEAVY, "科新机电：化工压力容器"),
    "300402": (GM, GM_HEAVY, "宝色股份：化工/冶金特材设备"),
    "688633": (GM, GM_HEAVY, "星球石墨：石墨换热/塔器设备"),
    "601717": (GM, GM_HEAVY, "中创智领（郑煤机）：煤机+汽车零部件"),
    "300415": (GM, GM_HEAVY, "伊之密：注塑机/压铸机"),
    "603289": (GM, GM_HEAVY, "泰瑞机器：注塑机"),
    "002613": (GM, GM_HEAVY, "北玻股份：玻璃深加工设备"),
    "920229": (GM, GM_HEAVY, "世纪数码：数码喷印设备"),
    "603076": (GM, GM_HEAVY, "乐惠国际：啤酒/饮料装备"),
    "001395": (GM, GM_HEAVY, "亚联机械：人造板生产线"),
    "000856": (GM, GM_HEAVY, "冀东装备：水泥装备"),
    "920475": (BAT, BAT_EQ_FRONT, "三友科技：电解铜箔生箔机（锂电铜箔）"),
    "920870": (GM, GM_HEAVY, "恒进感应：感应热处理装备"),
    "002337": (GM, GM_HEAVY, "赛象科技：轮胎成型机械"),
    "002073": (GM, GM_HEAVY, "软控股份：轮胎智能装备"),
    "300293": (GM, GM_HEAVY, "蓝英装备：轮胎/清洗自动化装备"),
    "300103": (GM, GM_HEAVY, "达刚控股：筑养路机械"),
    "688092": (GM, GM_HEAVY, "爱科科技：柔性材料裁剪设备"),
    "300756": (GM, GM_HEAVY, "金马游乐：大型游乐设施"),
    "300902": (GM, GM_HEAVY, "国安达：消防自动灭火装备"),
    "300193": (GM, GM_HEAVY, "佳士科技：焊机"),
    "300154": (GM, GM_HEAVY, "瑞凌股份：焊机"),
    "300412": (GM, GM_HEAVY, "迦南科技：固体制剂制药装备"),
    "603194": (GM, GM_FORK, "中力股份：叉车/仓储搬运"),
    "301279": (GM, GM_FORK, "金道科技：叉车变速箱"),
    "002685": (GM, GM_PORT, "华东重机：港口机械/数控机床"),
    "605259": (GM, GM_POWER, "绿田机械：发电机组/高压清洗机"),
    "603320": (CONSUMER, C_APPL_WHITE, "迪贝电气：冰箱压缩机电机"),
    "601956": (CONSUMER, C_APPL_WHITE, "东贝集团：冰箱压缩机"),
    "300217": (CONSUMER, C_APPL_WHITE, "东方电热：PTC 电热元件/家电部件"),
    "603657": (CONSUMER, C_APPL_WHITE, "春光科技：吸尘器软管/家电部件"),
    "003028": (CONSUMER, C_APPL_WHITE, "振邦智能：家电智能控制器"),
    "300126": (GM, GM_TOOL, "锐奇股份：电动工具"),
    "301689": (GM, GM_INST, "电科思仪：电子测量仪器"),
    "300557": (GM, GM_INST, "理工光科：光纤传感仪表"),
    "300203": (GM, GM_INST, "聚光科技：环境/工业分析仪器"),
    "301360": (GM, GM_INST, "荣旗科技：视觉检测装备"),
    "300813": (GM, GM_INST, "泰林生物：制药无菌隔离器/微生物检测仪"),
    "920931": (GM, GM_HEAT, "无锡鼎邦：换热器"),
    "920703": (GM, GM_HEAT, "广厦环能：高效换热器"),
    "301468": (GM, GM_HEAT, "博盈特焊：锅炉/压力容器部件"),
    "603282": (GM, GM_HEAT, "亚光股份：制药真空冷冻干燥设备"),
    "300004": (GM, GM_FAN, "南风股份：核电通风与空气处理"),
    # 电梯/楼宇
    "300931": (GM, GM_ELEV, "通用电梯：电梯整机"),
    "600894": (GM, GM_ELEV_P, "广日股份：电梯整机与部件"),
    "002960": (GM, GM_ELEV_P, "青鸟智控：楼宇自控/消防报警设备"),
    "301083": (GM, GM_ELEV_P, "百胜智能：道闸/停车场管理设备"),
    # ── 环保 / 公用 ──
    "301081": (ENV, ENV_WATER, "严牌股份：工业滤布/滤袋"),
    "300425": (ENV, ENV_WATER, "中建环能：磁分离水处理装备"),
    "688565": (ENV, ENV_WATER, "力源科技：水处理系统"),
    "688309": (ENV, ENV_WATER, "恒誉科技：热裂解环保装备"),
    "001336": (ENV, ENV_WATER, "楚环科技：废气治理"),
    "001230": (ENV, ENV_WATER, "劲旅环境：环卫装备与运营"),
    "603686": (ENV, ENV_WATER, "福龙马：环卫装备与环卫服务"),
    "920717": (ENV, ENV_GAS, "瑞星股份：燃气调压/输配设备"),
    "001331": (ENV, ENV_GAS, "胜通能源：LNG 接收分销"),
    # ── 农机 ──
    "300879": (AGRI, AGRI_MACH, "大叶股份：园林机械/割草机"),
    "301260": (AGRI, AGRI_MACH, "格力博：OPE 园林机械"),
    "002890": (AGRI, AGRI_MACH, "弘宇股份：拖拉机提升器"),
    "920855": (AGRI, AGRI_MACH, "浙江大农：植保喷雾机械"),
    "002931": (AGRI, AGRI_MACH, "锋龙股份：园林机械零配件"),
    # ── 医疗 ──
    "600587": (PHARMA, PHARMA_DEV, "新华医疗：灭菌/放疗医疗设备"),
    "688310": (PHARMA, PHARMA_DEV, "迈得医疗：医疗自动化装备"),
    "688329": (PHARMA, PHARMA_DEV, "艾隆科技：药房自动化"),
    "605186": (PHARMA, PHARMA_DEV, "健麾信息：智慧药房自动化"),
    "002105": (PHARMA, PHARMA_IMPL, "信隆健康：康复器材/自行车零配件"),
    # ── 大消费 / 轻工 ──
    "301101": (CONSUMER, C_STATIONERY, "明月镜片：镜片（东财行业=文化用品）"),
    "920199": (CONSUMER, C_APPL_PERSONAL, "倍益康：筋膜枪/按摩器具"),
    "603219": (CONSUMER, C_APPL_SMALL, "富佳股份：吸尘器/清洁小家电"),
    "301187": (CONSUMER, C_APPL_SMALL, "欧圣电气：清洁电器/空压机"),
    "603992": (LIGHT, LIGHT_HOME, "松霖科技：卫浴家居"),
    # ── 化工材料（非机器人链） ──
    "688386": (CHEM, CHEM_POLY, "泛亚微透：ePTFE 汽车密封材料"),
    "001296": (CHEM, CHEM_FINE, "长江材料：铸造用覆膜砂"),
    "603028": (NONF, NONF_STEEL, "赛福天：钢丝绳"),
    "600558": (NONF, NONF_STEEL, "大西洋：焊接材料"),
    # ── 汽车（纯汽车件回汽车；机器人链另留） ──
    "001282": (AUTO, A_CHASSIS, "三联锻造：汽车锻件"),
    "603037": (AUTO, A_CHASSIS, "凯众股份：减震/踏板总成"),
    "002283": (AUTO, A_ENGINE, "天润工业：曲轴/连杆"),
    "920896": (AUTO, A_DRIVE, "旺成科技：齿轮/离合器"),
    "603048": (AUTO, A_ENGINE, "浙江黎明：气门/缸体零部件"),
    "300611": (AUTO, A_CHASSIS, "美力科技：悬架弹簧"),
    "600960": (AUTO, A_CHASSIS, "渤海汽车：活塞/轮毂"),
    "603926": (AUTO, A_DRIVE, "铁流股份：离合器"),
    "603006": (AUTO, A_BODY, "联明股份：车身冲压件"),
    "301529": (AUTO, A_TRIM, "福赛科技：内外饰件"),
    "603730": (AUTO, A_TRIM, "岱美股份：遮阳板/内饰件"),
    "603179": (AUTO, A_TRIM, "新泉股份：内外饰件"),
    "605068": (AUTO, A_TRIM, "明新旭腾：汽车真皮/内饰"),
    "603767": (AUTO, A_DRIVE, "中马传动：变速器齿轮"),
    "300473": (AUTO, A_BRAKE, "德尔股份：转向泵/电液转向"),
    "920978": (AUTO, A_ELEC, "开特股份：汽车传感器/执行器"),
    "605333": (AUTO, A_ELEC, "沪光股份：汽车线束"),
    "002823": (AUTO, A_ELEC, "凯中精密：换向器/精密零件"),
    "603119": (AUTO, A_TRIM, "浙江荣泰：云母绝缘材料"),
    "300613": (SEMI, SEMI_SOC, "富瀚微：视频/端侧芯片"),
    "688045": (SEMI, SEMI_ANA, "必易微：模拟/电源管理芯片"),
    "603933": (CE, CE_PASS, "睿能科技：芯片分销/缝纫机电控"),
    "002962": (CE, CE_OPT, "五方光电：光学镀膜滤光片"),
    "600071": (CE, CE_OPT, "凤凰光学：光学元件/镜头"),
    "003019": (CE, CE_PANEL, "宸展光电：商用显示模组"),
    "300916": (CE, CE_EMS, "朗特智能：智能控制器"),
    # ── 半导体设备 ──
    "688001": (SEMI, SEMI_TEST, "华兴源创：面板/芯片检测设备"),
    "688531": (SEMI, SEMI_TEST, "日联科技：工业 X 射线检测"),
    "688328": (SEMI, SEMI_PKG, "深科达：固晶/贴合半导体设备"),
    "300480": (SEMI, SEMI_TEST, "光力科技：半导体划片机（兼煤矿安全）"),
    # ── 锂电设备 ──
    "688573": (BAT, BAT_EQ_FRONT, "信宇人：锂电涂布设备"),
    "301662": (BAT, BAT_EQ_FRONT, "宏工科技：锂电粉体/搅拌设备"),
    "688155": (BAT, BAT_EQ_MID, "先惠技术：锂电装配线"),
    "688638": (BAT, BAT_EQ_MID, "誉辰智能：锂电装配设备"),
    "300648": (BAT, BAT_EQ_TEST, "星云股份：锂电检测设备"),
    # ── 电力 / 军工 / 石油 ──
    "002366": (PWR, PWR_GEN, "融发核电：核电装备"),
    "688785": (PWR, PWR_PSU, "恒运昌：电源产品"),
    "002730": (PWR, PWR_SWITCH, "电光科技：矿用防爆电器"),
    "603855": (PWR, PWR_SWITCH, "华荣股份：防爆电器"),
    "603897": (PWR, PWR_CABLE, "长城科技：电磁线"),
    "002265": (MIL, MIL_GROUND, "建设工业：轻武器"),
    "600855": (MIL, MIL_ELEC, "航天长峰：军工电子/安保"),
    "300471": (OIL, OIL_EQ, "厚普股份：加氢/加气站装备"),
    "920158": (OIL, OIL_EQ, "长江能科：油气处理装备"),
    "300540": (OIL, OIL_EQ, "蜀道装备：天然气液化/空分"),
    "002177": (ESTATE, ESTATE_PARK, "御银股份：ATM 转产业园运营"),
    "603955": (ESTATE, ESTATE_GARDEN, "大千生态：园林工程"),
    "002593": (ESTATE, ESTATE_INFRA, "日上集团：钢结构工程"),
    "001396": (ESTATE, ESTATE_INFRA, "誉帆科技：城市管网修复"),
    # ── AI / 云 ──
    "002148": (CLOUD, CLOUD_MSG, "北纬科技：通信增值服务"),
    "002362": (AI, AI_VISION, "汉王科技：OCR/手写识别"),
    "603990": (AI, AI_IND, "麦迪科技：医疗信息化"),
    # ── 汽车模具 → 汽车制造装备 ──
    "301186": (AUTO, A_TOOL, "超达装备：汽车模具"),
    "002997": (AUTO, A_TOOL, "瑞鹄模具：汽车模具/焊装线"),
    "301022": (AUTO, A_TOOL, "海泰科：汽车注塑模具"),
    "300998": (AUTO, A_TOOL, "宁波方正：汽车模具"),
    "300707": (AUTO, A_TOOL, "威唐工业：汽车冲压模具"),
    "300549": (AUTO, A_TOOL, "优德精密：汽车模具零件"),
    "002786": (AUTO, A_TOOL, "银宝山新：汽车模具/结构件"),
    "603159": (AUTO, A_TOOL, "上海亚虹：汽车模具"),
    "920455": (AUTO, A_ENGINE, "汇隆活塞：活塞"),
    # ── 印刷包装机械 / 纺织服装设备（owner：按主业迁出） ──
    "300512": (GM, GM_HEAVY, "中亚股份：液态食品包装机械"),
    "920553": (GM, GM_HEAVY, "凯腾精工：凹印制版设备"),
    "301138": (GM, GM_HEAVY, "华研精机：注塑瓶坯模具/设备"),
    "300509": (GM, GM_HEAVY, "新美星：液体灌装包装设备"),
    "920810": (GM, GM_HEAVY, "春光智能：包装机械"),
    "001256": (GM, GM_HEAVY, "炜冈科技：标签印刷设备"),
    "300521": (GM, GM_HEAVY, "爱司凯：喷墨印刷设备"),
    "002209": (GM, GM_HEAVY, "达意隆：饮料包装机械"),
    "300195": (GM, GM_HEAVY, "长荣股份：印刷包装设备"),
    "301105": (GM, GM_HEAVY, "鸿铭股份：包装机械"),
    "002021": (GM, GM_HEAVY, "中捷资源：缝纫机"),
    "920093": (GM, GM_HEAVY, "信胜科技：刺绣机"),
    "600545": (GM, GM_HEAVY, "卓郎智能：纺织机械"),
    "688789": (GM, GM_HEAVY, "宏华数科：数码印花设备"),
    "300307": (GM, GM_HEAVY, "慈星股份：针织机械"),
    "003036": (GM, GM_HEAVY, "泰坦股份：纺织机械"),
    "603095": (GM, GM_HEAVY, "越剑智能：纺机"),
    "301053": (GM, GM_HEAVY, "远信工业：印染定型设备"),
    "605189": (CONSUMER, "服装化妆品-服装", "富春染织：纱线印染加工（纺织服装上游）"),
    # ── 其余行业专用设备（非自动化主业） ──
    "603081": (GM, GM_HEAVY, "大丰实业：舞台机械/文体设施"),
    "920025": (GM, GM_HEAVY, "凯达重工：锻造/重工装备"),
    "920091": (GM, GM_HEAVY, "大鹏工业：工业清洗设备"),
    "300382": (GM, GM_HEAVY, "斯莱克：易拉罐/金属包装设备"),
    "002833": (GM, GM_HEAVY, "弘亚数控：板式家具机械"),
    "920856": (GM, GM_HEAVY, "浩淼科技：消防车/应急救援装备"),
    "920284": (GM, GM_HEAVY, "灵鸽科技：粉体物料输送设备"),
    "920080": (GM, GM_HEAT, "奥美森：换热器/空调设备"),
    "301598": (GM, GM_INST, "博科测试：测试设备"),
    "688113": (GM, GM_INST, "联测科技：测试设备"),
    "920112": (AUTO, A_TOOL, "巴兰仕：汽车举升机/维修设备"),
    "688813": (BAT, BAT_EQ_FRONT, "泰金新能：电解铜箔设备"),
    "300151": (PHARMA, "医疗器械与诊断-医疗耗材", "昌红科技：精密模具+医疗耗材"),
    "688755": (PHARMA, "CXO与生命科学上游-生命科学上游", "汉邦科技：生物制药纯化/色谱设备"),
    "920020": (AUTO, A_TIRE, "泰凯英：工程机械轮胎（OTR）"),
    "920781": (GM, GM_HEAVY, "瑞奇智造：核电/压力容器装备"),
    "688420": (GM, GM_HEAVY, "美腾科技：煤炭智能分选装备"),
    "603109": (GM, GM_POWER, "神驰机电：小型发电机组"),
    "301119": (AUTO, A_DRIVE, "正强股份：汽车万向节/传动轴"),
    "688383": (SEMI, SEMI_PKG, "新益昌：LED/半导体固晶机"),
    "002347": (GM, GM_BEAR, "泰尔股份：万向联轴器/冶金传动件"),
}

# 留在机器人但三级缺失/挂错的（本次顺手修正）
RETAG = {
    "002048": ("本体与整机", "本体与整机-人形",
               "宁波华翔：子公司华翔启源为智元机器人代工双足整机与关节模组总成，"
               "2026H1 机器人业务收入 2999.92 万元、毛利率 25.66%。"),
    "603683": ("电机电控与感知", "电机电控与感知-传感器",
               "晶华新材：控股子公司晶智感做多模态柔性触觉传感器/电子皮肤"
               "（0.038mm 压阻膜，2025 年与硅谷灵巧手公司 TetherIA 合作、"
               "Q3 已向多家人形机器人/灵巧手厂商交付），属机器人触觉传感链。"),
    # 板块内三级缺失的补挂
    "603305": ("结构件与材料", "结构件与材料-轻量化",
               "旭升集团：铝镁合金执行器壳体/躯干结构件已获具身智能客户定点，"
               "泰国基地机器人结构件产线 2026-11 到位、12 月小批量试产。"),
    "002921": ("结构件与材料", "结构件与材料-轻量化",
               "联诚精密：向埃斯顿等工业机器人企业批量供应底座/大臂/小臂/转座等铝结构件。"),
    "003033": ("本体与整机", "本体与整机-人形",
               "征和工业：链式灵巧手「臻手」2026 年订单约 2000 万元，"
               "上海年产 1000 只产线 2026 年底建成。"),
    "002765": ("核心零部件", "核心零部件-传动-减速器",
               "蓝黛科技：2026H1 关节模组收入约 3500 万元（占营收 2.14%），"
               "子公司蓝黛自动化营收 6154 万元（+209%）。"),
    "605288": ("电机电控与感知", "电机电控与感知-电控",
               "凯迪股份：线性驱动/电动推杆（机器人线性执行器）"),
    "603370": ("电机电控与感知", "电机电控与感知-电机", "华新精科：电机铁芯"),
    "688125": ("智能装备与机床", "智能装备与机床-自动化", "安达智能：点胶自动化设备"),
    "603283": ("智能装备与机床", "智能装备与机床-自动化", "赛腾股份：3C/半导体自动化设备"),
    "300885": ("核心零部件", "核心零部件-传动-轴承", "海昌新材：粉末冶金轴承/结构件"),
    "002915": ("结构件与材料", "结构件与材料-轻量化", "中欣氟材：DFBP→PEEK 轻量化材料链"),
    "301076": ("结构件与材料", "结构件与材料-轻量化", "新瀚新材：DFBP（PEEK 核心原料）供应商"),
    "002779": ("本体与整机", "本体与整机-人形",
               "中坚科技：子公司中坚智氪一体化关节模组量产供货（63-125mm、24-400N·m），"
               "另有四足机器人/割草机器人整机。"),
    "002126": ("核心零部件", "核心零部件-传动",
               "银轮股份：旋转关节模组/线性执行器/灵巧手模组已获定点并小批量生产，"
               "具身智能热管理 2026-10 量产。"),
    "603626": ("结构件与材料", "结构件与材料-轻量化",
               "科森科技：机器人核心结构件及模组已小批量试产，头部终端品牌一级供应商。"),
    "603633": ("电机电控与感知", "电机电控与感知-电控",
               "徕木股份：机器人连接器/线束 2026H1 收入 1152.76 万元，"
               "已获智元、星动纪元认证并小批量量产。"),
}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    # 目标 L3 必须在 concept_desc 里登记
    bad = [(c, l3) for c, (_, l3, _) in MOVES.items() if l3 not in descs]
    if bad:
        raise SystemExit(f"目标三级未登记：{bad[:5]}")

    not_in = [c for c in MOVES
              if not any((data.get(c) or {}).get(f"category{i}") == SRC
                         for i in range(1, 10))]
    if not_in:
        print(f"⚠️ 不在机器人槽的代码 {len(not_in)}：{not_in[:8]}")

    audit, n = [], 0
    for code, (board, l3, why) in MOVES.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        slots = []
        moved = False
        first_cat = None
        for i in range(1, 10):
            cat = rec.get(f"category{i}")
            if not cat:
                continue
            if first_cat is None:
                first_cat = cat
            cons = _split(rec.get(f"concept{i}"))
            if cat == SRC:
                moved = True
                continue
            slots.append((cat, cons))
        if not moved:
            continue
        l2 = l3.split("-")[0]
        slot = f"{l2}|{l3}"
        if any(c == board for c, _ in slots):
            for idx, (c, cons) in enumerate(slots):
                if c != board:
                    continue
                for x in (l2, l3):
                    if x not in cons:
                        cons = cons + [x]
                slots[idx] = (c, cons)
        elif first_cat == SRC:
            # 机器人原来是主板块（槽1）：迁入板块接任主板块，别让次要槽位顶上
            slots.insert(0, (board, [slot]))
        else:
            slots.append((board, [slot]))
        new = {k: v for k, v in rec.items()
               if not (k.startswith("category") and k[8:].isdigit())
               and not (k.startswith("concept") and k[7:].isdigit())}
        for idx, (cat, cons) in enumerate(slots, 1):
            new[f"category{idx}"] = cat
            new[f"concept{idx}"] = "|".join(cons)
        new["category"] = new.get("category1", "")
        new["concept"] = new.get("concept1", "")

        used = {x.split("-")[0] for _, cs in slots for x in cs if x}
        d = {k: v for k, v in (rec.get("concept_desc") or {}).items()
             if k.split("-")[0] in used or k in used}
        l2 = l3.split("-")[0]
        d.setdefault(l2, descs.get(l2, ""))
        d.setdefault(l3, descs.get(l3, ""))
        new["concept_desc"] = d

        rs = dict(rec.get("concept_reason") or {})
        alive = {c for c, _ in slots} | {x for _, cs in slots for x in cs}
        for k in list(rs):
            if k.split("|")[0] not in alive and k not in alive:
                rs.pop(k, None)
        rs[slot] = (f"{why}。原「机器人」槽系历史归类或 2026-12-05 自动填充"
                    f"（legacy 行业关键词），经东财三级行业链核对与机器人主业无关，"
                    f"2026-12-06 按主业迁出。")
        new["concept_reason"] = rs
        new[MARK] = {"at": now, "from": SRC, "to": f"{board}/{l3}", "why": why}
        new["updated_at"] = now
        data[code] = new
        audit.append({"code": code, "name": rec.get("name"), "to": f"{board}/{l3}",
                      "why": why})
        n += 1

    # 留在机器人但三级需修正的
    for code, (l2, l3, why) in RETAG.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        for i in range(1, 10):
            if rec.get(f"category{i}") != SRC:
                continue
            # 整槽替换：原标签（无三级/错二级）一律不作保留，三级以本次核定为准
            rec[f"concept{i}"] = f"{l2}|{l3}"
            break
        else:
            continue
        if rec.get("category") == SRC:
            rec["concept"] = rec.get("concept1", "")
        d = dict(rec.get("concept_desc") or {})
        d.setdefault(l2, descs.get(l2, ""))
        d[l3] = descs.get(l3, d.get(l3, ""))
        rec["concept_desc"] = d
        rs = dict(rec.get("concept_reason") or {})
        rs[f"{l2}|{l3}"] = f"{why}（2026-12-06 补三级）"
        rec["concept_reason"] = rs
        rec[MARK] = {"at": now, "to": f"{SRC}/{l2}|{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"),
                      "to": f"{SRC}/{l2}|{l3}", "why": why})
        n += 1

    print(f"迁出 {n} 只；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_robot_cleanup_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "robot_board_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "moved": n, "changes": audit,
                              "backup": str(bak)}, ensure_ascii=False, indent=1),
                  encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
