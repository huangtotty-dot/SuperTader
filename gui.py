# -*- coding: utf-8 -*-
"""
gui.py — 做T实盘·盘后复盘决策看板（pywebview 桌面壳）
用法: python gui.py

数据只读，不改动任何现有系统行为。前端为 web/ 目录下的纯 HTML/CSS/JS，
通过 pywebview js_api 调用本文件的 Api 方法获取聚合后的当日决策数据。

数据源（全部由现有系统落盘）:
  t_io/validation/daily_review/daily_review_{date}.json   日复盘主聚合
  t_io/validation/daily_review/kpi_{date}.json            K1-K5 KPI 独立文件
  t_io/validation/daily_review/stage_board.json           阶段看板
  t_io/traces/position_builder_{date}.jsonl               建仓扫描逐行日志
  doc/每日复盘/{date}_复盘.md                              复盘报告 markdown
  holdings.json / t_io/state/holdings_daily_{date}.json     持仓（当前 + GUI 日快照；旧 holdings_{date}.json 已于 2026-08-30 清理）
"""
import array as _array
import atexit as _atexit
import copy
import json
import math
import os
import re
import subprocess
import sys
import threading
import time as _time_mod
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

# Windows 终端 UTF-8 修复（避免 GBK 乱码）
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass  # 刻意保留裸 pass：此处先于 _swallow 的 import 执行，计数化会 NameError（P1-6 唯一豁免点）

BASE = Path(__file__).resolve().parent  # 自解析：生产机 E:\06_T 与本机仓库位置均正确（与 position_builder/config 一致）
OUT = BASE / "t_io" / "validation" / "daily_review"
TRACES = BASE / "t_io" / "traces"
STATE_DIR = BASE / "t_io" / "state"
# 2026-10-04 双文件拆分：手动盘页读 holdings_manual.json；自动盘页经 holdings_repo 读自动侧。
HOLDINGS_MANUAL = STATE_DIR / "holdings_manual.json"
IDX_REGIME = BASE / "t_io" / "index_regime"
LOGS_DIR = BASE / "t_io" / "logs"
INTRADAY_STATE = BASE / "t_io" / "intraday_state.json"
PORTFOLIO = STATE_DIR / "accounts_config.json"  # 2026-08-30 合并：账户配置唯一源头（原 portfolio_config.json 已并入）
PORTFOLIO_LEGACY = STATE_DIR / "portfolio_config.json"  # 旧部署回退（.gszq 等）
BRIDGE_DIR = BASE / "t_io" / "bridge"  # P4-2/3: 自动盘事件总线（heartbeat.json + events_*.jsonl + KILL_SWITCH）
TRADE_HISTORY_LEDGER = STATE_DIR / "trade_history_ledger.json"  # 券商交割单解析后的逐股盈亏台账（2026-10-10 owner 需求3）
IMPORT_SNAPSHOT_DIR = STATE_DIR / "snapshots"  # 导入历史成交后的状态快照（测试可 patch）


def _save_import_snapshot(led: dict, keep: int = 20) -> str:
    """导入历史成交后保存**最新状态快照**（2026-12-02 owner）。

    拷贝：交割单台账 / accounts_config / 手动持仓 / 自动持仓 + manifest（范围、笔数、盈亏）。
    只保留最近 `keep` 份；返回快照目录。失败由调用方吞掉（不阻断导入）。
    """
    import shutil
    root = IMPORT_SNAPSHOT_DIR
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = root / f"import_{stamp}"
    dst.mkdir(parents=True, exist_ok=True)
    files = []
    for fp in (TRADE_HISTORY_LEDGER, PORTFOLIO, HOLDINGS_MANUAL,
               STATE_DIR / "holdings_auto.json"):
        try:
            if fp.exists():
                shutil.copy2(fp, dst / fp.name)
                files.append(fp.name)
        except Exception:
            continue
    manifest = {
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": led.get("source") or "",
        "imported_at": led.get("imported_at") or "",
        "range": led.get("range") or {},
        "data_through": led.get("data_through"),
        "total_realized": led.get("total_realized"),
        "total_unrealized": led.get("total_unrealized"),
        "total_pnl": led.get("total_pnl"),
        "files": files,
    }
    try:
        (dst / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    try:
        old = sorted(root.glob("import_*"))
        for d in old[:-keep]:
            shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass
    return str(dst)

# 内置名称映射（数据缺失 code 时兜底；可由 holdings/sig_stat/trace 补充）
NAMES = {
    "000988": "华工科技", "588170": "科创半导体ETF华夏", "600176": "中国巨石",
    "600481": "双良节能", "603667": "五洲新春", "002639": "雪人集团",
    "300153": "科泰电源", "300364": "中文在线",
}

# 名称**兜底层**（2026-10-13）：概念 watchlist 覆盖 **5382 个代码**，含持仓/auto 池之外的票。
# 为什么需要：逐笔流水的 name 是"读取端反查补"的（引擎 write_fill 不带股票名），
# 而原来源只有 `NAMES` + `holdings_auto.json` 两处 ⇒ 两处都没有的代码（实测 auto 流水里的
# **605198 安德利 / 688003 天准科技**）只能渲染成"605198 605198"，看起来像坏了。
# ⚠️ 该文件 **2MB**，必须按 mtime 缓存 —— 否则每轮 `_compute_auto_pnl` 都要解析一次。
_JY_NAMES_CACHE = {"mtime": None, "map": {}}
# 沪深300 按板块分组用：{6位码: 一级板块}（2026-12-06 owner「沪深300按照板块分类显示」）
_SECTOR_MAP_CACHE = {"mtime": None, "map": {}}
# 指数/机构口径的"板块"不是行业 ⇒ 分组时跳过，落到下一个行业槽位
_SECTOR_EXCLUDE = {"同花顺漂亮100", "同花顺中特估100", "北交所", "成分股"}
# 与 `_concept_board()` 同一套合并（子公司板块并到父板块，避免同义两组）
_SECTOR_MERGES = {"创新药": "医药", "中药": "医药", "有机硅": "化工",
                  "煤化工": "化工", "冰雪经济": "大消费"}
# **仅用于展示分组**：沪深300 里有 35 只从未进过我们的板块表（只有指数槽位），
# 用 legacy `sector` 的首段（申万/同花顺行业）映射到板块名。不改任何数据。
_SECTOR_LEGACY_MAP = {
    "白色家电": "大消费", "食品制造业": "大消费", "一般零售": "大消费",
    "农副食品加工业": "大农业",
    "消费电子": "消费电子", "计算机、通信和其他电子设备制造业": "消费电子",
    "乘用车": "汽车", "汽车制造业": "汽车", "汽车零部件": "汽车",
    "电池": "电池",
    "工程机械": "通用机械", "铁路、船舶、航空航天和其他运输设备制造业": "通用机械",
    "保险业": "金融",
    "小金属": "有色金属", "工业金属": "有色金属", "黑色金属冶炼和压延加工业": "有色金属",
    "煤炭开采和洗选业": "煤炭",
    "房地产业": "地产", "土木工程建筑业": "地产", "非金属矿物制品业": "地产",
    "燃气生产和供应业": "环保与公用",
    "铁路公路": "交运物流",
    "计算机设备": "云计算",
}
# 概念档的**概念/行业**标签（个股联动用）：{6位码: {"concepts":[...], "sector": "..."}}，按 mtime 记忆
_LINK_META_CACHE = {"mtime": None, "map": {}}


# 不是题材、只作标记的「板块」名（不进星空图/站上均线占比）
NON_BOARD_LABELS = {"北交所", "央企"}


# 选股猎手一级板块科普指南：今日与历史 payload 共用这一份数据。
# 前端按板块名精确匹配；未配置的板块不显示指南，不影响原有展开/折叠行为。
CATEGORY_GUIDES = {
    "云计算": {
        "title": "什么是云计算？",
        "sections": [
            {
                "heading": "一句话理解",
                "text": "云计算是把服务器、存储、数据库和软件放在远端数据中心，通过网络按需使用，"
                        "并按用量或订阅付费。就像不自己买发电机，而是接电厂的电：需要多少用多少，"
                        "不必先买下整套设备。",
            },
            {
                "heading": "三种常见服务",
                "items": [
                    "IaaS（基础设施即服务）：租计算、存储和网络资源。",
                    "PaaS（平台即服务）：租用于开发、部署和运行应用的平台。",
                    "SaaS（软件即服务）：直接使用线上软件，不必自己安装和维护底层系统。",
                ],
            },
            {
                "heading": "本系统如何划边界",
                "items": [
                    "IDC 机柜不自动等于云，CDN 不自动等于云。",
                    "云安全、SASE 属于安全服务，不因此直接归为云计算。",
                    "普通硬件销售、系统集成、传统软件授权，以及与 DeepSeek 合作，都不等于云计算。",
                ],
            },
            {
                "heading": "标签相关度口径",
                "items": [
                    "核心：云计算是明确主营业务、重要收入来源，或已有规模化产品。",
                    "相关：有真实产品或项目，但仍属新业务，或收入占比较低。",
                    "从严摘除：只有规划、参股或内部上云，不作为云计算核心或相关标的。",
                ],
            },
        ],
    },
    "网络安全": {
        "title": "什么是网络安全？",
        "sections": [
            {
                "heading": "一句话理解",
                "text": "网络安全是保护网络、系统、应用、数据及云环境，阻止攻击、泄露和中断，"
                        "让个人与企业的信息和服务更安全、可持续地使用。",
            },
            {
                "heading": "常见产品与服务",
                "items": [
                    "边界与终端安全：保护网络出入口、电脑、服务器和移动设备。",
                    "身份与数据安全：管理谁能访问什么，并防止数据被窃取或滥用。",
                    "安全运营与 SOC：持续监测、分析和处置安全威胁。",
                    "云安全与 SaaS 安全：保护云上工作负载、配置和线上软件的使用安全。",
                    "SASE：把网络连接与安全能力结合，为分支和远程访问提供统一保护。",
                ],
            },
            {
                "heading": "本系统如何划边界",
                "items": [
                    "保护云环境不等于提供云计算，云安全与 SASE 按安全服务理解。",
                    "普通 IT 集成、硬件销售、等保咨询单次项目，不自动等于核心网络安全。",
                    "使用安全产品或进行内部安全建设，不等于对外提供安全业务。",
                ],
            },
            {
                "heading": "标签相关度口径",
                "items": [
                    "核心：网络安全是明确主营业务、重要收入来源，或已有规模化安全产品。",
                    "相关：有真实安全产品或项目，但仍属新业务，或收入占比较低。",
                    "从严摘除：只有规划、合作、参股或内部使用，且无对外商业化证据，不作为网络安全核心或相关标的。",
                ],
            },
        ],
    },
}


HW_SECOND_LEVEL = {"昇腾（AI芯片）", "鲲鹏（通用算力）", "欧拉（服务器OS）",
                   "CANN/昇思（AI框架）", "盘古（大模型）", "MLOps（工程化）",
                   "灵衢（高速互联）", "配套（液冷/PCB/电源）"}


def _is_hw_chain_tag(x) -> bool:
    x = str(x or "")
    return x in HW_SECOND_LEVEL or x.startswith(
        ("昇腾-", "鲲鹏-", "欧拉-", "盘古-", "MLOps-", "灵衢-", "配套-", "框架-"))


_DAILY_SUMMARY_MEM = {"mt": None, "val": {}}


def _daily_summary_rows():
    """`daily_summary.json` 的 (mtime, size) 记忆化读取（零网络）。"""
    fp = BASE / "stock_hunter" / "history" / "daily_summary.json"
    try:
        st = fp.stat()
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _DAILY_SUMMARY_MEM["mt"] == key and _DAILY_SUMMARY_MEM["val"]:
        return _DAILY_SUMMARY_MEM["val"]
    try:
        val = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return _DAILY_SUMMARY_MEM["val"]
    _DAILY_SUMMARY_MEM.update({"mt": key, "val": val})
    return val


HIER_L2 = {
    "PCB": {"高多层与服务器板", "HDI与任意层互连", "IC载板", "通用板与FPC",
            "覆铜板与材料", "PCB设备与化学品", "PCB设计与SMT"},
    "光通信": {"光模块与CPO", "光芯片与光器件", "光纤光缆", "光连接与配套", "设备与工程"},
    "液冷": {"冷板式液冷", "浸没式液冷", "CDU与温控", "液冷服务器与整机",
           "冷却介质与材料"},
    "机器人": {"核心零部件-传动", "电机电控与感知", "本体与整机",
            "智能装备与机床", "结构件与材料"},
    # 2026-12-28：工业母机从机器人一级板块拆出（机床整机/数控系统/刀具磨具）
    "工业母机": {"智能装备与机床"},
    "化工": {"能源化工", "精细化工", "高分子材料", "涂料与电子化学品"},
    "煤炭": {"煤炭"},
    "电力": {"发电运营", "风电设备", "电网设备", "电力电子与电源", "发电设备与工程"},
    "环保与公用": {"环保与水务", "燃气与供热"},
    "交运物流": {"交运物流"},
    "电池": {"电池制造", "正极材料", "负极材料", "电解液与添加剂", "隔膜与涂覆",
           "辅材与结构件", "锂资源", "锂电设备"},
    "大农业": {"种业", "种植与加工", "养殖", "饲料与动保", "农资与农药", "农机与农服"},
    "光伏": {"硅料与硅片", "电池与组件", "辅材与结构", "设备", "电站与应用"},
    "金融": {"券商与期货", "银行", "保险", "金融科技", "多元金融"},
    "军工": {"航空装备", "材料与零部件", "军工电子与元器件", "军工信息化与感知",
           "地面装备与无人系统", "舰船与海洋防务", "航天与导弹"},
    "商业航天": {"卫星通信与运营", "卫星制造与载荷", "航天材料与配套",
             "火箭与发射", "地面与数据应用"},
    "消费电子": {"消费电子终端", "消费电子制造", "光学与显示", "LED与照明",
             "被动元件与精密件"},
    # 2026-12-08：新增二级「金属新材料」（同花顺口径：有色金属 → 贵金属/工业金属/
    # 小金属/金属新材料）。原先新材料与钢铁、贸易混在兜底的「其他材料与配套」里。
    "有色金属": {"贵金属", "工业金属", "稀有金属", "金属新材料", "其他材料与配套"},
    "汽车": {"整车与摩托", "底盘与传动", "发动机与热管理", "车身与内外饰",
           "汽车电子与安全", "车轮轮胎与压铸", "制造装备"},
    "低空经济": {"整机与飞行器", "动力与电驱", "材料与结构", "空管与通信导航",
             "基础设施与保障", "低空装备", "应用与运营", "规划设计与配套"},
    "地产": {"住宅开发", "商业地产与物业", "基建施工", "专业工程",
           "工程设计与园林", "建材与装饰"},
    "云计算": {"云基础设施", "IaaS与边缘计算", "PaaS平台", "企业SaaS",
            "行业SaaS", "云通信与运营商"},
    "石油": {"油气开采", "油服工程", "油气装备", "炼化与贸易"},
    "算力租赁": {"算力运营", "算力设备与工程", "广电与边缘算力", "跨界转型算力"},
    "可控核聚变": {"磁体与超导", "第一壁与材料", "真空低温与电源",
              "阀门密封与电缆", "工程与业主"},
    # 以下三个板块的标签本身已是多值分组（一票多标签），只注册 L2 成组、不写 L3。
    "物理AI": {"具身本体", "智能控制", "传感器",
             "机器视觉", "数据采集", "智能终端",
             "通信模组", "仿真训练", "动作捕捉"},
    "网络安全": {"边界与云安全", "安全运营与服务", "数据安全", "内容与AI安全",
             "终端与移动安全", "密码与身份认证", "网络可视化与流量安全"},
    "量子科技": {"量子通信与量子网络", "抗量子密码", "量子材料与光器件",
             "量子精密测量", "量子计算"},
    "脑机接口": {"侵入式与神经外科", "非侵入式与脑电采集", "脑机芯片与核心器件",
             "神经康复与调控", "算法平台与内容应用", "临床科研与产业配套"},
    "医药": {"创新药与生物制药", "中药", "CXO与生命科学上游",
           "医疗器械与诊断", "医药商业与服务"},
    "大消费": {"白酒", "饮料与乳制品", "食品加工与调味品", "休闲食品与烘焙",
            "预制菜与保健食品", "免税", "跨境电商", "百货与连锁", "批发与供应链",
            "文化用品与农批", "服装", "化妆品", "白电", "小家电", "厨电", "家电零部件",
            "教育传媒", "旅游酒店", "宠物经济", "冰雪经济"},
    "轻工制造": {"造纸包装", "家居家具"},
    "数据要素": {"数据基础设施", "行业数据", "数据运营与确权", "网络可视化监管"},
    "AI应用": {"AI内容", "AI企业服务", "AI视觉"},
    "通用机械": {"重型与搬运装备", "泵阀与流体", "压缩与通风", "电梯与楼宇", "基础件与工具"},
    "专业服务": {"检测与认证", "计量与技术服务", "人力与商务"},
}


def _top_subs(board, subs):
    """当日该板块排名前三的**二级概念**（按平均分降序）。

    · 华为产业链：只保留 L2（昇腾（AI芯片）…），L3 是更细的标签不作「二级」；
    · 半导体：`细分明细` 是「二级-三级」全串，先按 `-` 前缀聚合成二级（股票数加权平均分）；
    · 其余板块：沿用原细分。
    """
    items = [x for x in (subs or []) if isinstance(x, dict) and x.get("细分")]
    # 指数板块保留「成分股」；普通题材板块把它当噪声剔除
    if board not in ("同花顺漂亮100", "同花顺中特估100"):
        items = [x for x in items if str(x.get("细分")) != "成分股"]
    if board == "华为产业链":
        items = [x for x in items if str(x.get("细分")) in HW_SECOND_LEVEL]
    elif board in HIER_L2:
        # 这些板块的 `细分明细` 同时含 L2/L3；「二级前三」只取 L2，细节留在展开表
        items = [x for x in items if str(x.get("细分")) in HIER_L2[board]]
    elif board == "半导体":
        agg = {}
        for x in items:
            k = str(x.get("细分")).split("-")[0]
            n = int(x.get("股票数") or 0)
            a = float(x.get("平均分") or 0)
            e = agg.setdefault(k, {"name": k, "n": 0, "score": 0.0, "lu": 0})
            e["n"] += n
            e["score"] += a * n
            e["lu"] += int(x.get("涨停数") or 0)
        items = [{"细分": v["name"], "股票数": v["n"],
                  "平均分": round(v["score"] / v["n"], 2) if v["n"] else 0,
                  "涨停数": v["lu"]} for v in agg.values()]
    top = sorted(items, key=lambda x: -(float(x.get("平均分") or 0)))[:3]
    return [{"name": str(x.get("细分") or ""),
             "avg": round(float(x.get("平均分") or 0), 2),
             "n": int(x.get("股票数") or 0),
             "lu": int(x.get("涨停数") or 0)} for x in top]


def _concept_board() -> dict:
    """概念 watchlist → {6位码: 主板块}。**与 `oversold_gap_confirm.prescreen.sym2board_map()`
    同口径**（取第 1 个有值的 `category{1..9}`，再过 MERGES；全空则按 `category`
    的 `|` 拆分取首段）。

    ⚠️ 这是**刻意的第二份实现**，不是疏漏：gui 不该 import 策略包（`execution/auto/` 是
    实盘宿主目录、且策略包只在一个部署里存在）。两份口径由
    `tests/phase3/test_market_beacon.py::TestBoardMapSingleSource` 逐码比对守卫 ——
    **改任一侧都要同步另一侧**，否则测试红。这是 2026-10-13 背离那次的教训（副本漂移无人知）。
    """
    fp = BASE / "stock_hunter" / "watchlist_concept.json"
    try:
        if _JY_BOARD_CACHE["mtime"] == fp.stat().st_mtime:
            return _JY_BOARD_CACHE["map"]
    except OSError:
        return _JY_BOARD_CACHE["map"]
    merges = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费"}
    out = {}
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        for code, info in d.items():
            if not isinstance(info, dict) or not str(code).isdigit():
                continue
            cats = []
            for i in range(1, 10):
                c = str(info.get(f"category{i}", "") or "").strip()
                if c:
                    cats.append(merges.get(c, c))
            if not cats:
                c0 = str(info.get("category", "") or "")
                cats = [merges.get(x.strip(), x.strip()) for x in c0.split("|") if x.strip()]
            # 2026-10-25：「北交所 / 央企」是**机构/市场标签**，不是题材板块 ⇒ 不参与板块统计
            cats = [c for c in cats if c not in NON_BOARD_LABELS]
            out[str(code)] = cats[0] if cats else ""
        _JY_BOARD_CACHE.update({"mtime": fp.stat().st_mtime, "map": out})
    except Exception:
        _swallow("gui._concept_board")  # 原裸 pass：计数化（P1-6），行为等价
    return _JY_BOARD_CACHE["map"]


_JY_BOARD_CACHE = {"mtime": None, "map": {}}


def _concept_boards_all() -> dict:
    """概念 watchlist → {6位码: [全部非机构板块]}（同一票可属多个题材）。

    用途：**只用于按板块名撮合 `daily_summary` 的展示场景**（市场风向标）。主板块归属仍以
    `_concept_board()` 的第一个槽为准（OSC/扫描口径），本函数不改任何归属。

    2026-12-07：新增的独立主题板块（脑机接口、量子科技等）都是**追加槽**，票的第一槽
    仍是医药/半导体等 ⇒ `_concept_board()` 里这些板块一只都没有，而 `daily_summary`
    又按全槽统计出「脑机接口」行 ⇒ 风向标 join 不上、面板静默少一行（owner 报
    「迟迟不更新」时顺带暴露）。这里给这些板块一个成员兜底。
    """
    fp = BASE / "stock_hunter" / "watchlist_concept.json"
    try:
        if _JY_BOARD_ALL_CACHE["mtime"] == fp.stat().st_mtime:
            return _JY_BOARD_ALL_CACHE["map"]
    except OSError:
        return _JY_BOARD_ALL_CACHE["map"]
    merges = {"创新药": "医药", "中药": "医药", "有机硅": "化工", "煤化工": "化工", "冰雪经济": "大消费"}
    out = {}
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        for code, info in d.items():
            if not isinstance(info, dict) or not str(code).isdigit():
                continue
            cats = []
            for i in range(1, 10):
                c = str(info.get(f"category{i}", "") or "").strip()
                if c:
                    cats.append(merges.get(c, c))
            if not cats:
                c0 = str(info.get("category", "") or "")
                cats = [merges.get(x.strip(), x.strip()) for x in c0.split("|") if x.strip()]
            cats = [c for c in cats if c not in NON_BOARD_LABELS]
            out[str(code)] = list(dict.fromkeys(cats))
        _JY_BOARD_ALL_CACHE.update({"mtime": fp.stat().st_mtime, "map": out})
    except Exception:
        _swallow("gui._concept_boards_all")
    return _JY_BOARD_ALL_CACHE["map"]


_JY_BOARD_ALL_CACHE = {"mtime": None, "map": {}}


def _board_index() -> dict:
    """概念 watchlist → {6位码: {"name", "slots": [{"board", "concepts": [...]}]}}（2026-12-06）。

    `slots` = 编号槽位 `category{i}` / `concept{i}` 一一配对；concept 串按 `|` 拆成
    `[二级, 二级-三级]`（与 watchlist 现行格式一致，见 2026-12-05 分类工程）。
    没有编号槽位的老记录退回 `category`/`concept` 单串。

    用途：「K线速查」「K线弹窗」列出该股**全部**所属板块概念（owner 2026-12-06）。
    纯本地读、按 mtime 缓存 —— js_api 线程上零网络、毫秒级，符合 AGENTS.md 铁律 2。
    """
    fp = BASE / "stock_hunter" / "watchlist_concept.json"
    try:
        _mt = fp.stat().st_mtime
    except OSError:
        return _BOARD_INDEX_CACHE["map"]
    if _BOARD_INDEX_CACHE["mtime"] == _mt and _BOARD_INDEX_CACHE["map"]:
        return _BOARD_INDEX_CACHE["map"]

    def _split(v):
        if isinstance(v, (list, tuple)):
            raw = [str(x) for x in v]
        else:
            raw = [str(v or "")]
        out = []
        for r in raw:
            for x in r.split("|"):
                x = x.strip()
                if x and x not in out:
                    out.append(x)
        return out

    out = {}
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        for code, info in d.items():
            if not isinstance(info, dict):
                continue
            c6 = str(code).split("_")[0]
            if not c6.isdigit():
                continue
            slots = []
            for i in range(1, 10):
                cat = str(info.get(f"category{i}", "") or "").strip()
                cs = _split(info.get(f"concept{i}"))
                if cat or cs:
                    slots.append({"board": cat, "concepts": cs})
            if not slots:
                cat = str(info.get("category", "") or "").strip()
                cs = _split(info.get("concept"))
                if cat or cs:
                    # 旧字段是 `a|b` 混合串：首段板块、其余按概念拆
                    parts = [x.strip() for x in cat.split("|") if x.strip()]
                    slots.append({"board": parts[0] if parts else "",
                                  "concepts": (parts[1:] if len(parts) > 1 else []) + cs})
            if slots:
                out[c6] = {"name": str(info.get("name") or ""), "slots": slots}
        _BOARD_INDEX_CACHE.update({"mtime": _mt, "map": out})
    except Exception:
        _swallow("gui._board_index")
    return _BOARD_INDEX_CACHE["map"]


_BOARD_INDEX_CACHE = {"mtime": None, "map": {}}

def _linked_indexes(code):
    """个股 → 所属指数名（沪深300/上证50/中证500/中证1000/科创50/创业板指/创业板50/
    深证成指/北证50）。纯本地档 `core/index_membership.py`（7 天 TTL，缺档后台单飞重建），
    js_api 线程零网络；任何异常返回 []（联动面板少一行，不影响主表）。"""
    try:
        from core.index_membership import indexes_of
        return list(indexes_of(code) or [])
    except Exception:
        _swallow("gui._linked_indexes")
        return []


#: `stock_boards` 逐码结果的内存缓存（秒）。前端 `_STOCK_BOARDS_TTL_MS` = 600s（同码重开
#: 不再过桥），后端 900s > 前端 600s ⇒ 隔拍命中（AGENTS.md 铁律①）；概念表一变立即失效。
_STOCK_BOARDS_TTL = 900.0
_BOARDS_MEMO = {}


def _memo_boards(key, res):
    """`stock_boards` 结果进内存（容量上限 500，防全池无界增长）。"""
    try:
        if len(_BOARDS_MEMO) > 500:
            _BOARDS_MEMO.clear()
        _BOARDS_MEMO[key] = (_time_mod.time(), res)
    except Exception:
        _swallow("gui._memo_boards")


def _sector_map() -> dict:
    """概念 watchlist → {6位码: 一级板块}，**跳过指数/机构板块**（沪深300 分组用）。

    取第 1 个不在 `_SECTOR_EXCLUDE` 的 `category{1..9}`（与 `_concept_board` 同源、不同取舍：
    那里要的是"主板块"，这里要的是**行业**，否则工商银行会整组挂在「同花顺中特估100」下）。
    全空 → legacy `sector` 的首段 → "未分类"。按文件 mtime 缓存。
    """
    fp = BASE / "stock_hunter" / "watchlist_concept.json"
    try:
        _mt = fp.stat().st_mtime
    except OSError:
        return _SECTOR_MAP_CACHE["map"]
    if _SECTOR_MAP_CACHE["mtime"] == _mt:
        return _SECTOR_MAP_CACHE["map"]
    out = {}
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        for code, info in d.items():
            if not isinstance(info, dict) or not str(code).isdigit():
                continue
            cat = ""
            for i in range(1, 10):
                c = str(info.get(f"category{i}", "") or "").strip()
                if c and c not in _SECTOR_EXCLUDE:
                    cat = _SECTOR_MERGES.get(c, c)
                    break
            if not cat:
                _legacy = str(info.get("sector") or "").split("/")[0].strip()
                cat = _SECTOR_LEGACY_MAP.get(_legacy, "")
            # 仍未命中 → 「其他（未归类）」。不直接拿 legacy 行业名当组名，
            # 否则会出现「黑色金属冶炼和压延加工业」这种和板块表不同轴的组名。
            out[str(code)] = cat or "其他（未归类）"
        _SECTOR_MAP_CACHE.update({"mtime": _mt, "map": out})
    except Exception:
        _swallow("gui._sector_map")
    return _SECTOR_MAP_CACHE["map"]


def _concept_names() -> dict:
    """概念 watchlist → {6位码: 名称}。首次/文件变更时解析一次，之后走缓存；失败返回上次结果。"""
    fp = BASE / "stock_hunter" / "watchlist_concept.json"
    try:
        _mt = fp.stat().st_mtime
    except OSError:
        return _JY_NAMES_CACHE["map"]
    if _JY_NAMES_CACHE["mtime"] == _mt:
        return _JY_NAMES_CACHE["map"]
    try:
        _d = json.loads(fp.read_text(encoding="utf-8"))
        _m = {str(k).split("_")[0]: v["name"]
              for k, v in _d.items() if isinstance(v, dict) and v.get("name")}
        _JY_NAMES_CACHE.update({"mtime": _mt, "map": _m})
    except Exception:
        _swallow("gui._concept_names")  # 原裸 pass：计数化（P1-6），行为等价
    return _JY_NAMES_CACHE["map"]


# ── 当日涨停清单（2026-11-03 owner：「异常监控池按某日把当天涨停股累加进来」）────
# 数据源 = 猎手每日扫描落盘的 `stock_hunter/data/market_YYYYMMDD.csv`，零网络。
# 列里有 `涨停`(1/0) 与 `连板天数`(1=首板, 2=二板 …)；`名称` 列常为空（猎手只存代码），
# 所以名称以概念表为准、CSV 兜底。
def _market_csv_fp(date):
    """日期(YYYY-MM-DD 或 YYYYMMDD) → 当日市场快照 CSV 路径；格式不对返回 None。"""
    d = str(date or "").replace("-", "").strip()
    if len(d) != 8 or not d.isdigit():
        return None
    return BASE / "stock_hunter" / "data" / f"market_{d}.csv"


def _limitup_from_market_csv(fp):
    """读一天的市场快照 CSV → 当日涨停清单 ``[{code, name, board, data_date}]``（按连板数降序）。

    · `涨停` 列 = 1 才算；
    · `board` = `连板天数`（1=首板、2=二板…），缺失/坏值按 1；
    · `data_date` = CSV 里的 `数据日期` 列（⚠️ 周末补跑的 `market_20261031.csv`
      实际装的是 **10-30** 的行情 ⇒ 板数/涨停日均以这一列为准，别信文件名）；
    · 文件不存在/读坏 → ``[]``（调用方据此提示"该日没有快照"）。
    """
    import csv as _csv
    out = []
    try:
        with open(fp, encoding="utf-8-sig", newline="") as f:
            for x in _csv.DictReader(f):
                if str(x.get("涨停", "")).strip() not in ("1", "1.0"):
                    continue
                code = str(x.get("代码", "")).strip().zfill(6)
                if len(code) != 6 or not code.isdigit():
                    continue
                try:
                    board = int(float(x.get("连板天数") or 1))
                except Exception:
                    board = 1
                try:
                    limit_price = float(x.get("涨停价") or 0)
                except Exception:
                    limit_price = 0.0
                out.append({"code": code,
                            "name": str(x.get("名称") or "").strip(),
                            "board": max(1, board),
                            "limit_price": limit_price,
                            "data_date": str(x.get("数据日期") or "").strip()[:10]})
    except Exception:
        return []
    out.sort(key=lambda r: (-r["board"], r["code"]))
    return out


def _limitup_ratio(code, name=""):
    """涨跌停比例（用于「市场快照缺失时按昨收推算涨停价」）。

    ST/退市 5%；创业板(30/301/302)、科创板(688/689) 20%；北交所(4/8/92 开头) 30%；其余 10%。
    """
    c = str(code or "")
    nm = str(name or "").upper()
    if "ST" in nm or "退" in nm:
        return 0.05
    if c.startswith(("30", "301", "302", "688", "689")):
        return 0.20
    if c.startswith(("4", "8", "92")):
        return 0.30
    return 0.10


def _limitup_from_recap(date, fp=None):
    """概念复盘成员（`sector_breadth.json` 当天 sections.members）→ 涨停清单。

    市场快照 `market_YYYYMMDD.csv` 缺失时的**兜底**（2026-11-03 实报：主循环当天没落快照，
    但 11-03 的复盘已入库）。`board` = 「N天M板」里的 M。
    ⚠️ 与市场快照的「连板天数」不完全同义（复盘是 N 天内 M 次涨停，不一定连续）。
    """
    if fp is None:
        fp = BASE / "stock_hunter" / "data" / "sector_breadth.json"
    d0 = str(date or "")[:10]
    seen = {}
    try:
        d = json.loads(Path(fp).read_text(encoding="utf-8"))
        rec = ((d.get("days") or {}).get(d0) or {})
        for sec, v in (rec.get("sections") or {}).items():
            for m in ((v or {}).get("members") or []):
                code = str(m.get("code") or "").zfill(6)
                if len(code) != 6 or not code.isdigit():
                    continue
                try:
                    b = max(1, int(m.get("board") or 1))
                except Exception:
                    b = 1
                cur = seen.get(code)
                if cur is None or b > cur["board"]:
                    seen[code] = {"code": code, "name": str(m.get("name") or ""),
                                  "board": b, "limit_price": 0.0, "data_date": d0}
    except Exception:
        return []
    return sorted(seen.values(), key=lambda r: (-r["board"], r["code"]))


# 涨停题材索引（2026-11-15 owner：「每一日按韭研复盘题材分类」，仿全天涨停复盘简图）：
# {date: {code: 题材名}}，读 stock_hunter/data/sector_breadth.json 的 sections.members。
# 与「每日复盘 → 主线广度」同一真源；按 (文件, mtime) 缓存（复盘 append-only，mtime 变了才重读）。
_SECTOR_BREADTH_THEME = {"fp": None, "mtime": 0.0, "idx": None}
_SECTOR_BREADTH_THEME_LOCK = threading.Lock()


def _limitup_theme_index(fp=None):
    """sector_breadth.json → {date: {code: 题材名}}（纯本地、零网络）。

    同一只票同一天若出现在多个题材（极少），取先出现的那个（复盘里一票一题材）。
    """
    if fp is None:
        fp = BASE / "stock_hunter" / "data" / "sector_breadth.json"
    key_fp = str(fp)
    try:
        mt = Path(fp).stat().st_mtime
    except Exception:
        return {}
    with _SECTOR_BREADTH_THEME_LOCK:
        if (_SECTOR_BREADTH_THEME["fp"] == key_fp
                and _SECTOR_BREADTH_THEME["mtime"] == mt
                and _SECTOR_BREADTH_THEME["idx"] is not None):
            return _SECTOR_BREADTH_THEME["idx"]
    idx = {}
    try:
        d = json.loads(Path(fp).read_text(encoding="utf-8"))
        for day, rec in (d.get("days") or {}).items():
            m = {}
            for sec, v in (rec.get("sections") or {}).items():
                for mem in (v.get("members") or []):
                    code = str(mem.get("code") or "").zfill(6)
                    if len(code) == 6 and code.isdigit():
                        m.setdefault(code, str(sec))
            idx[str(day)] = m
    except Exception:
        idx = {}
    with _SECTOR_BREADTH_THEME_LOCK:
        _SECTOR_BREADTH_THEME["fp"] = key_fp
        _SECTOR_BREADTH_THEME["mtime"] = mt
        _SECTOR_BREADTH_THEME["idx"] = idx
    return idx


# 涨停题材手工分类（2026-11-15 owner「逐一分类」）：{days: {date: {code: 题材名}}}。
# 同花顺涨停聚焦接口**不回涨停原因**，韭研 sector_breadth 只覆盖概念池；超出部分由 owner
# 逐日手工归类（11-02 首批 125 只）。手工分类优先于韭研复盘（名字更贴近同花顺题材口径）。
_LIMITUP_MANUAL_THEME_FP = BASE / "config" / "market" / "limitup_theme_manual.json"
_LIMITUP_MANUAL_THEME = {"fp": None, "mtime": 0.0, "idx": None}
_LIMITUP_MANUAL_THEME_LOCK = threading.Lock()


def _limitup_manual_theme_index(fp=None):
    """config/market/limitup_theme_manual.json → {date: {code: 题材名}}（纯本地、零网络）。

    owner 逐日手工归类（同花顺「涨停原因」口径），优先于韭研复盘 sector_breadth。
    """
    if fp is None:
        fp = _LIMITUP_MANUAL_THEME_FP
    key_fp = str(fp)
    try:
        mt = Path(fp).stat().st_mtime
    except Exception:
        return {}
    with _LIMITUP_MANUAL_THEME_LOCK:
        if (_LIMITUP_MANUAL_THEME["fp"] == key_fp
                and _LIMITUP_MANUAL_THEME["mtime"] == mt
                and _LIMITUP_MANUAL_THEME["idx"] is not None):
            return _LIMITUP_MANUAL_THEME["idx"]
    idx = {}
    try:
        d = json.loads(Path(fp).read_text(encoding="utf-8"))
        for day, m in (d.get("days") or {}).items():
            if isinstance(m, dict):
                idx[str(day)] = {str(c).zfill(6): str(t) for c, t in m.items() if t}
    except Exception:
        idx = {}
    with _LIMITUP_MANUAL_THEME_LOCK:
        _LIMITUP_MANUAL_THEME["fp"] = key_fp
        _LIMITUP_MANUAL_THEME["mtime"] = mt
        _LIMITUP_MANUAL_THEME["idx"] = idx
    return idx


# —— 一票多日（2026-11-15 owner：同一只票多日涨停要各列一行，别再被「更晚日期」吞掉）——
def _abn_limit_dates(e):
    """异常监控池条目 → {涨停日: {board, time, sealed, time_gran}}。

    新格式存 `limit_dates`；旧格式只有单字段（limit_date/limit_board/limit_time/
    limit_sealed/limit_time_gran），就地视为一个事件返回（迁移不落盘，写回由调用方负责）。
    """
    if not isinstance(e, dict):
        return {}
    ld = e.get("limit_dates")
    if isinstance(ld, dict):
        out = {}
        for dd, ev in ld.items():
            dd = str(dd or "")
            if not dd:
                continue
            ev = ev if isinstance(ev, dict) else {}
            out[dd] = {"board": int(ev.get("board") or 0),
                       "time": str(ev.get("time") or ""),
                       "sealed": ev.get("sealed"),
                       "time_gran": str(ev.get("time_gran") or "")}
        return out
    dd = str(e.get("limit_date") or "")
    if not dd:
        return {}
    return {dd: {"board": int(e.get("limit_board") or 0),
                 "time": str(e.get("limit_time") or ""),
                 "sealed": e.get("limit_sealed"),
                 "time_gran": str(e.get("limit_time_gran") or "")}}


def _abn_sync_limit_legacy(e):
    """把 `limit_dates` 的最新事件镜像回旧单字段（limit_date/limit_board/limit_time/…），
    供旧读取路径与测试直接读原始池 JSON。无事件则清掉旧字段。"""
    if not isinstance(e, dict):
        return e
    dates = _abn_limit_dates(e)
    if not dates:
        for k in ("limit_date", "limit_board", "limit_time", "limit_sealed", "limit_time_gran"):
            e.pop(k, None)
        return e
    latest = max(dates.keys())
    ev = dates[latest]
    e["limit_date"] = latest
    e["limit_board"] = int(ev.get("board") or 0)
    e["limit_time"] = ev.get("time") or ""
    e["limit_time_gran"] = ev.get("time_gran") or ""
    e["limit_sealed"] = ev.get("sealed")
    return e


# 同花顺涨停聚焦 dataapi（2026-11-15 owner「用同花顺的股票数量」）——全市场涨停清单。
# 与 analysis/index_regime.py 的 `_ir_fetch_limit_counts_ths` 同源，但这里取 `info[]` 全名单。
_THS_LIMIT_URL = "http://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool"
_THS_LIMIT_UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
]


def _limitup_from_ths(date, timeout=12.0, retries=2):
    """同花顺涨停聚焦 → 当日全市场涨停清单 ``[{code, name, board, data_date, tag}]``。

    · 全市场口径（不限于猎手概念池），owner 2026-11-15 实报 11-02 = 125 只；
    · 该接口**不回连板天数**（high_days_value 实测恒 null）⇒ `board` 用 change_tag 粗判：
      FIRST_LIMIT=1（首板）、其余（LIMIT_BACK=回封/连板）=2（下界，后续用猎手 CSV/复盘精修）；
    · `name` 字段服务端返回是乱码（双重编码）⇒ 不用它，名称由 `_concept_names()` 兜底；
    · 接口只回 2025-07-08 以后；更早日期 status_code=-1 ⇒ 返回 []（调用方降级猎手 CSV/复盘）。
    """
    import random as _random
    import requests
    d_dashed = str(date or "").strip()[:10]
    d0 = d_dashed.replace("-", "")
    if len(d0) != 8 or not d0.isdigit():
        return []
    out = []
    page = 1
    # 接口 limit 上限约 200（1000/500 都 status_code=-1）⇒ 翻页拉全；≤5 页兜底。
    while page <= 5:
        params = {"page": page, "limit": 200, "date": d0, "_": int(_time_mod.time() * 1000)}
        got = False
        for attempt in range(max(1, int(retries) + 1)):
            headers = {
                "User-Agent": _random.choice(_THS_LIMIT_UAS),
                "Referer": "http://data.10jqka.com.cn/",
                "cookie": "v=AaBb1234567890abcdefghijklmnopqrstuv",
            }
            try:
                r = requests.get(_THS_LIMIT_URL, params=params, headers=headers, timeout=timeout)
                if r.status_code != 200 or not r.content:
                    _time_mod.sleep(0.5 + attempt)
                    continue
                j = json.loads(r.content.decode("utf-8", errors="replace"))
                if j.get("status_code") != 0:
                    _time_mod.sleep(0.5 + attempt)
                    continue
                info = (j.get("data") or {}).get("info") or []
                for x in info:
                    code = str(x.get("code") or "").zfill(6)
                    if len(code) != 6 or not code.isdigit():
                        continue
                    tag = str(x.get("change_tag") or "")
                    board = 1 if tag == "FIRST_LIMIT" else 2
                    out.append({"code": code, "name": "", "board": board,
                                "data_date": d_dashed, "tag": tag})
                got = True
                if len(info) < 200:          # 这一页没拉满 ⇒ 没有下一页了
                    page = 99
                break
            except Exception:
                _time_mod.sleep(0.5 + attempt)
        if not got:
            break
        page += 1
    out.sort(key=lambda r: (-r["board"], r["code"]))
    return out


# 东方财富涨停池（2026-11-15 owner「板数用东财 lbc，比同花顺粗判准」）——回**真实连板数**。
# 同花顺涨停聚焦只给 FIRST_LIMIT/LIMIT_BACK 下界（1/2）；东财 `lbc` 是真连板数（如 11-10
# 闽发铝业 7 连板），`fbt` 是首次封板时间（HHMMSS），`hybk` 是东财行业。用于板数精修。
_THS_EM_URL = "https://push2ex.eastmoney.com/getTopicZTPool"
_THS_EM_UT = "7eea3edcaed734bea9cbfc24409ed989"


def _limitup_from_em(date, timeout=12.0, retries=2):
    """东方财富涨停池 → ``{code: 连板数}``（真实连板数，全市场口径，纯网络）。

    · `lbc`=连板数（1=首板、2=二板…），比同花顺 change_tag 粗判准得多；
    · 网络失败/日期无数据 → ``{}``（调用方降级猎手 CSV/韭研复盘）；
    · 东财涨停池默认只回沪深 A 股（`dpt=wz.ztzt`），北交所等可能不在内，不影响降级链。
    """
    import random as _random
    import requests
    d0 = str(date or "").strip()[:10].replace("-", "")
    if len(d0) != 8 or not d0.isdigit():
        return {}
    out = {}
    page = 0
    while page <= 3:          # 涨停数一般 <200，1 页够；多页兜底
        params = {"ut": _THS_EM_UT, "dpt": "wz.ztzt",
                  "Pageindex": str(page), "pagesize": "200",
                  "sort": "fbt:asc", "date": d0,
                  "_": int(_time_mod.time() * 1000)}
        got = False
        for attempt in range(max(1, int(retries) + 1)):
            headers = {"User-Agent": _random.choice(_THS_LIMIT_UAS),
                       "Referer": "https://quote.eastmoney.com/"}
            try:
                r = requests.get(_THS_EM_URL, params=params, headers=headers, timeout=timeout)
                if r.status_code != 200 or not r.content:
                    _time_mod.sleep(0.5 + attempt)
                    continue
                j = json.loads(r.content.decode("utf-8", errors="replace"))
                pool = ((j.get("data") or {}).get("pool") or [])
                for x in pool:
                    code = str(x.get("c") or "").zfill(6)
                    if len(code) != 6 or not code.isdigit():
                        continue
                    try:
                        lbc = max(1, int(x.get("lbc") or 1))
                    except Exception:
                        lbc = 1
                    out[code] = lbc
                got = True
                if len(pool) < 200:      # 这一页没拉满 ⇒ 没有下一页了
                    page = 99
                break
            except Exception:
                _time_mod.sleep(0.5 + attempt)
        if not got:
            break
        page += 1
    return out


def _limit_counts_from_ths(date, timeout=8.0, retries=1):
    """同花顺涨停聚焦 → 当日 涨停/跌停/触板/炸板 计数（单请求 limit=1，供情绪面板盘中读数）。

    · 与 `analysis/index_regime.py::_ir_fetch_limit_counts_ths` 同源，但**不落盘** —— 只读盘中
      读数，不污染 `e5_ths_cache.json` 那份 14:30 尾盘快照；返回 {zt, dt, touch, zb_rate}；
    · 盘中涨停/跌停是**形成中**的数字（未定型），只在交易时段调用；
    · 失败 / 非交易日（today 全 0）→ None（调用方隐藏盘中读数）。
    """
    import random as _random
    import requests
    d_dashed = str(date or "").strip()[:10]
    d0 = d_dashed.replace("-", "")
    if len(d0) != 8 or not d0.isdigit():
        return None
    params = {"page": 1, "limit": 1, "date": d0, "_": int(_time_mod.time() * 1000)}
    for attempt in range(max(1, int(retries) + 1)):
        headers = {
            "User-Agent": _random.choice(_THS_LIMIT_UAS),
            "Referer": "http://data.10jqka.com.cn/",
            "cookie": "v=AaBb1234567890abcdefghijklmnopqrstuv",
        }
        try:
            r = requests.get(_THS_LIMIT_URL, params=params, headers=headers, timeout=timeout)
            if r.status_code != 200 or not r.content:
                _time_mod.sleep(0.4 + attempt)
                continue
            j = json.loads(r.content.decode("utf-8", errors="replace"))
            if j.get("status_code") != 0:
                _time_mod.sleep(0.4 + attempt)
                continue
            data = j.get("data") or {}
            up = (data.get("limit_up_count") or {}).get("today") or {}
            down = (data.get("limit_down_count") or {}).get("today") or {}
            zt, dt = up.get("num"), down.get("num")
            if zt is None or dt is None:
                _time_mod.sleep(0.4 + attempt)
                continue
            if int(zt) == 0 and int(dt) == 0:
                return None                     # 非交易日/未开盘 → 无盘中读数
            touched = up.get("history_num")
            zb = up.get("open_num")
            zb_rate = (round(zb / touched, 4) if (zb is not None and touched) else None)
            return {
                "zt": int(zt), "dt": int(dt),
                "touch": (int(touched) if touched is not None else None),
                "zb_rate": (round(float(zb_rate) * 100, 2) if zb_rate is not None else None),
            }
        except Exception:
            _time_mod.sleep(0.4 + attempt)
    return None


_TX_INDEX_LEGS = ("sh000001", "sz399106", "bj899050")


# 指数代码（带交易所前缀的 6 位）：上证 sh000xxx/中证 sh000xxx、深证 sz399xxx、北证 bj899xxx。
# 只用于"取数时必须保留前缀"的判定；裸 6 位一律按个股处理。
_INDEX_CODE_RE = re.compile(r"^(sh000|sh880|sh950|sz399|bj899)\d{3}$", re.I)


def _is_index_code(code) -> bool:
    return bool(_INDEX_CODE_RE.match(str(code or "").split("_")[0].strip()))


def _tx_index_amount():
    """腾讯指数**实时快照**三腿成交额 → {code: 元}（字段 f[37]，单位万元）。

    三腿 = 沪 上证指数 + 深 深证综指 + 北 北证50（口径沿用原桌面浮窗，浮窗已于 2026-11-17 删除）。

    失败/缺腿 ⇒ 返回已取到的部分（调用方按 `len(legs)` 判完整度），绝不抛。
    """
    try:
        import requests
        r = requests.get("https://qt.gtimg.cn/q=" + ",".join(_TX_INDEX_LEGS),
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=3.0)
        raw = r.content.decode("gbk", "ignore")
    except Exception:
        return {}
    out = {}
    for line in raw.split(";"):
        line = line.strip()
        if not line.startswith("v_") or '="' not in line:
            continue
        code = line.split("=", 1)[0][2:].strip()
        body = line.split('="', 1)[1].rstrip('"')
        f = body.split("~")
        if len(f) < 38:
            continue
        try:
            out[code] = float(f[37]) * 1e4        # 万元 → 元
        except Exception:
            continue
    return out


# 证券/银行/保险 三大板块（2026-11-21 owner：「用同花顺的 881155/881156/881157」）。
# 同花顺行业板块实时：JSONP `d.10jqka.com.cn/v6/realhead/48_<code>/last.js`，
# items["199112"] = 涨跌幅(%)、["264648"] = 涨跌额（两者自洽，页面同口径）。
# 与中证行业指数（399975/399986/399809）不是一个口径 —— owner 以同花顺 App 为准。
_SECTOR_PCT_CODES = (("证券", "881157"), ("银行", "881155"), ("保险", "881156"))
_THS_SECTOR_URL = "https://d.10jqka.com.cn/v6/realhead/48_{code}/last.js"
# 同花顺全A(沪深京) 883957 的 realhead：涨跌家数兜底源（2026-12-16）。
# 字段：37=总家数、38=上涨家数、39=下跌家数（平盘/停牌 = 37−38−39）。
# 实测 14:05 三市场相加 == 全A：沪 2359=737+1551+71、深 2941=932+1925+84、北 282 ⇒
# 全A 5582=1751+3683+148。口径与东财三腿（上证+深证综指+北证50）一致。
_THS_ALL_A_PATH = "/v6/realhead/48_883957/last.js"


def _ths_market_breadth():
    """同花顺全A(沪深京) → (上涨, 下跌, 平盘, "ths")；失败返回 (None, None, None, "ths")。

    2026-12-16 实报「多窗口涨跌家数又消失」：东财 push2 断连（RemoteDisconnected）
    与韭研连接超时**同时挂** ⇒ 只剩这一源可用（与证券/银行/保险同域，该时刻可达，
    pooled_get 实测 ~0.2s）。走 pooled_get（AGENTS.md 铁律②：出网复用连接）。
    """
    try:
        from core.market_data.http_pool import pooled_get
        txt = pooled_get("d.10jqka.com.cn", _THS_ALL_A_PATH, 4.0,
                         {"User-Agent": "Mozilla/5.0",
                          "Referer": "http://q.10jqka.com.cn/"},
                         encoding="utf-8", errors="replace")
        m = re.search(r"\((.*)\)\s*$", txt or "", re.S)
        items = (json.loads(m.group(1)) if m else {}).get("items") or {}
        up, dn, tot = int(items.get("38")), int(items.get("39")), int(items.get("37"))
        flat = (tot - up - dn) if (up >= 0 and dn >= 0 and tot >= up + dn) else None
        return (up, dn, flat, "ths")
    except Exception:
        _swallow("gui._ths_market_breadth")
        return (None, None, None, "ths")


def _ths_sector_pcts():
    """同花顺三大行业板块 → [(名称, None, 涨跌幅%), ...]（顺序同 `_SECTOR_PCT_CODES`）。

    逐码单个 JSONP（每码 ~1.2KB，10 秒一轮三请求，量级与涨停池接口同一档）；
    失败/解析不出就跳过该项，**绝不抛**。
    """
    import random as _random
    import re
    import requests
    headers = {"User-Agent": (_random.choice(_THS_LIMIT_UAS) if _THS_LIMIT_UAS else "Mozilla/5.0"),
               "Referer": "http://q.10jqka.com.cn/",
               "cookie": "v=AaBb1234567890abcdefghijklmnopqrstuv"}
    out = []
    for name, code in _SECTOR_PCT_CODES:
        try:
            r = requests.get(_THS_SECTOR_URL.format(code=code), headers=headers, timeout=4.0)
            m = re.search(r"\((.*)\)\s*$", r.text, re.S)
            items = (json.loads(m.group(1)) if m else {}).get("items") or {}
            pct = float(items.get("199112"))
            out.append((name, None, pct))
        except Exception:
            continue
    return out


def _em_market_breadth():
    """东财 ulist 快照 → (上涨, 下跌, 平盘, src)，沪深北合计；东财不可用 → 韭研兜底(src="xgb")。

    **为什么不用 clist 逐只数**：`clist/get` 的 pz 上限 100 行，全市场 5900 只需翻 60 页
    （10 秒一轮根本扛不住）；指数快照的 `f104/f105/f106` 直接就是该市场全体的涨/跌/平家数
    （实测上证 159/2176/20、深市 142/2785/11），一次两行、~200ms。
    ⚠️ 只有 `ulist.np`（多标的）回这三列；`stock/get` 单标的对指数回的是 `-`。
    """
    try:
        import random as _random   # 2026-12-14 修：此前缺这一行 → NameError 被外层 except
        import requests             # 吞掉 → 永远落到韭研兜底 → 涨跌家数显示为空
        # 三腿 = 上证指数 + 深证综指 + 北证50（0.899050）——2026-11-21 实报「家数和东财页面
        # 对不上」：只算沪深会少掉北交所 270+ 只（当天 涨301/跌4961 vs 页面 313/5236）。
        # ⚠️ 东财对高频请求会直接断连（RemoteDisconnected）⇒ 这里 2 次重试 + 换 UA。
        diff = []
        for _attempt in range(2):
            try:
                r = requests.get("https://push2.eastmoney.com/api/qt/ulist.np/get",
                                 params={"fltt": "2", "invt": "2",
                                         "secids": "1.000001,0.399106,0.899050",
                                         "fields": "f12,f14,f104,f105,f106"},
                                 headers={"User-Agent": _random.choice(_THS_LIMIT_UAS) if _THS_LIMIT_UAS else "Mozilla/5.0",
                                          "Referer": "https://quote.eastmoney.com/"},
                                 timeout=4.0)
                diff = ((r.json() or {}).get("data") or {}).get("diff") or []
                break
            except Exception:
                if _attempt:
                    break          # 两次都失败 → 走韭研兜底（不再直接返回 None）
    except Exception:
        return (None, None, None)
    up = dn = fl = None
    for x in diff:
        try:
            _u, _d, _f = int(x.get("f104")), int(x.get("f105")), int(x.get("f106"))
        except Exception:
            continue
        up = (_u if up is None else up + _u)
        dn = (_d if dn is None else dn + _d)
        fl = (_f if fl is None else fl + _f)
    if up is None:
        # 2026-12-16：东财断连时先走同花顺全A(沪深京)（口径与东财三腿一致、实测可达），
        # 再退韭研（口径略小：不含北交所/部分 ST）。
        _tu, _td, _tf, _tsrc = _ths_market_breadth()
        if _tu is not None:
            return (_tu, _td, _tf, _tsrc)
        u2, d2, _f2 = _xgb_market_breadth()
        return (u2, d2, None, "xgb")
    return (up, dn, fl, "eastmoney")


def _xgb_market_breadth():
    """韭研(xuangubao) 涨跌家数兜底 → (上涨, 下跌, None)。

    实测 11-20 收盘：rise 297 / fall 4897（东财全A 313/5236 —— 其口径略小），
    仅在东财不可用时兜底，正常以东财为准。
    """
    try:
        import requests
        r = requests.get("https://flash-api.xuangubao.cn/api/market_indicator/line"
                         "?fields=rise_count,fall_count",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=4.0)
        arr = (r.json() or {}).get("data") or []
        x = arr[-1] if arr else {}
        return (int(x.get("rise_count")), int(x.get("fall_count")), None)
    except Exception:
        return (None, None, None)


# 2026-12-02 研究（scripts/experiment/sentiment_volume_relative_20261202.py，
# 791 个三分项齐全日；量能改为**相对增量**：近 5 日均额 / 前 20 日均额 − 1）：
# PCA 第一主成分载荷 → 涨跌停 0.368 / 上涨家数 0.329 / 量能 0.302；
# 前后半段稳定（0.359/0.328/0.314 vs 0.383/0.332/0.286）⇒ 取整数百分比
# 37% / 33% / 30%（合计 100%）。
# ⚠️ 这只是"共识温度"的可读性权重，不是预测力权重：各分项与上证未来收益的 IC 很弱
#    （涨跌停 ≈0、上涨家数 ≈0、量能 +0.07~0.16），面板仍只做温度计。
_SENT_SMOOTH_N = 3          # 2026-12-04：分项平滑窗口 5→3 日（灵敏度研究见 scripts/experiment/sentiment_sensitivity_20261204.py）
_SENT_W_LIMIT = 0.37
_SENT_W_BREADTH = 0.33
_SENT_W_VOLUME = 0.30
_TURNOVER_MEM = {"mtime": None, "val": {}}
# 2026-12-02：本地指数日线缓存只回溯 800 个交易日（约 2023-08 起），而情绪行从 2023-07-26
# 开始；为了**历史综合温度也能从第一天算起**，用 TDX 日线 parquet 的 999999/399001 成交额
# 把量能序列往前补到 2021-08（两边重叠段数值完全一致：实测 2026-10-20/23 均为 7000/8987 亿、
# 7561/10576 亿）。parquet 271MB、过滤读约 1.2s ⇒ **后台线程构建一次**（按 mtime 记忆），
# 调用线程只做字典合并（零秒级重算，符合 js_api 铁律）。
_TURNOVER_TDX = {"mtime": None, "val": {}, "run": False}


def _kick_turnover_tdx():
    try:
        mt = (BASE / "t_io" / "tdx" / "tdx_daily.parquet").stat().st_mtime
    except OSError:
        return
    if _TURNOVER_TDX["mtime"] == mt and _TURNOVER_TDX["val"]:
        return
    if _TURNOVER_TDX["run"]:
        return
    _TURNOVER_TDX["run"] = True

    def _bg():
        try:
            import pandas as _pd
            df = _pd.read_parquet(BASE / "t_io" / "tdx" / "tdx_daily.parquet",
                                  columns=["code", "date", "amount"],
                                  filters=[("code", "in", ["999999", "399001"])])
            out = {}
            for code, date, amt in zip(df["code"].astype(str), df["date"].astype(str),
                                       df["amount"]):
                d = str(date)[:10]
                try:
                    a = float(amt or 0)
                except (TypeError, ValueError):
                    continue
                if len(d) == 10 and a > 0:
                    out[d] = out.get(d, 0.0) + a
            _TURNOVER_TDX.update({"mtime": mt, "val": out})
        except Exception:
            pass
        finally:
            _TURNOVER_TDX["run"] = False
    threading.Thread(target=_bg, daemon=True, name="turnover-tdx").start()


def _turnover_with_tdx(base):
    """指数缓存成交额 + TDX 老历史（重叠段以指数缓存为准）。"""
    try:
        _kick_turnover_tdx()
        if _TURNOVER_TDX["val"]:
            m = dict(_TURNOVER_TDX["val"])
            m.update(base or {})
            return m
    except Exception:
        pass
    return base or {}


def _market_turnover_daily():
    """本地指数日线 → {date: 两市成交额(元)}（`index_sh000001` + `index_sz399001`）。

    实测 `sz399001.amount` 与深证综指 `sz399106` 的全市场成交额**相关 1.000、比值 1.00**
    （399001 的缓存由 provider 回全市场额），两档都更新到今日 ⇒ 零网络即可得两市量能。
    按 mtime 记忆，读不到返回 {}。
    """
    import json as _json
    fps = [BASE / "t_io" / "cache" / "daily_kline" / "index_sh000001.json",
           BASE / "t_io" / "cache" / "daily_kline" / "index_sz399001.json"]
    try:
        mt = tuple(p.stat().st_mtime for p in fps)
    except OSError:
        return {}
    if _TURNOVER_MEM["mtime"] == mt and _TURNOVER_MEM["val"]:
        return _turnover_with_tdx(_TURNOVER_MEM["val"])
    out = {}
    for p in fps:
        try:
            rows = _json.loads(p.read_text(encoding="utf-8")).get("rows") or []
        except Exception:
            continue
        for r in rows:
            d = str(r.get("date"))[:10]
            try:
                a = float(r.get("amount") or 0)
            except (TypeError, ValueError):
                continue
            if len(d) == 10 and a > 0:
                out[d] = out.get(d, 0.0) + a
    _TURNOVER_MEM.update({"mtime": mt, "val": out})
    return _turnover_with_tdx(out)


_VOL_REL_S = 0.12          # tanh 尺度：较前 20 日均量 ±12% ⇒ 温度约 76 / 24


def _volume_rel_series(turnover):
    """相对量能：近 5 日均额 / 前 20 日均额 − 1 → {date: x}。

    2026-12-02 owner：量能要看「缩量还是增量」，不看绝对高低。
    用 5 日/20 日均额（而不是当日/昨日）是为了抹掉单日噪声：
    实测逐日增量与涨跌停/家数温度相关仅 0.04~0.06、PCA 权重塌到 7%~9%，
    而本口径相关 0.55/0.33、权重 30%，前后半段稳定。
    """
    ds = sorted(turnover)
    a = [turnover[d] for d in ds]
    out = {}
    for i, d in enumerate(ds):
        if i >= 20:
            cur5 = sum(a[i - 4:i + 1]) / 5.0
            prev20 = sum(a[i - 20:i]) / 20.0
            if prev20 > 0:
                out[d] = cur5 / prev20 - 1.0
    return out


def _sent_volume_temp(dates, turnover):
    """量能温度（0~100）：相对量能经 `50 + 50·tanh(x/0.12)` 映射。

    **50 = 与前 20 日均量持平；>50 放量；<50 缩量**（不再用绝对成交额的滚动分位）。
    在成交额完整交易日序列上算（TDX 补到 2021-08），第一天情绪行就有值。
    """
    if not turnover:
        return [None] * len(dates)
    rel = _volume_rel_series(turnover)
    return [None if rel.get(str(d)[:10]) is None
            else round(50.0 + 50.0 * math.tanh(rel[str(d)[:10]] / _VOL_REL_S), 1)
            for d in dates]


def _sent_volume_rel_pct(dates, turnover):
    """相对量能原始值（%）：近 5 日均额较前 20 日均额 ±x%（tooltip 用）。"""
    if not turnover:
        return [None] * len(dates)
    rel = _volume_rel_series(turnover)
    return [None if rel.get(str(d)[:10]) is None
            else round(rel[str(d)[:10]] * 100.0, 1) for d in dates]


def _sent_roll_pct(vals, w=60, min_n=20):
    """滚动分位（**含当日**，窗口 w，最少 min_n 个有效样本）；不足 → None。

    市场情绪温度指数的唯一口径源：历史行（`load_market_sentiment`）与
    今日盘中行（`load_sentiment_live`）都走这里，避免两条路各写一份漂移。
    """
    out = []
    for j, v in enumerate(vals):
        seg = [x for x in vals[max(0, j - w + 1):j + 1] if x is not None]
        out.append(round(sum(1 for x in seg if x <= v) / len(seg), 4)
                   if (v is not None and len(seg) >= min_n) else None)
    return out


def _sent_pct_of(seg, x, min_n=20):
    """x 在 seg（已定型历史值，**不含 x 自身**）里的分位；样本不足/无效 → None。

    今日盘中值用它：一根未定型的数不该给自己打分（自包含会把分布整体抬一档）。
    """
    vals = [v for v in (seg or []) if v is not None]
    if x is None or len(vals) < min_n:
        return None
    return round(sum(1 for v in vals if v <= x) / len(vals), 4)


def _limit_time_from_min_df(df, day, limit_price):
    """分钟 K 帧 → 当日「首次触及涨停价」的 HH:MM + 是否收盘封板（纯函数，供测试/复用）。

    `df` 需含 time/open/high/low/close；`time` 可以是 str 或 Timestamp。
    ⚠️ 腾讯 m5 的 **time 是 K 线右端**（09:35 覆盖 09:30~09:35，且不含 09:30 竞价棒）
    ⇒ 5 分钟档算出来的时间只会落在 :35/:40/…，属于"不晚于"的上界。
    """
    try:
        d0 = str(day or "")[:10]
        if df is None or getattr(df, "empty", True) or not d0 or not limit_price:
            return "", None
        tcol = df["time"].astype(str)
        d = df[tcol.str.startswith(d0)]
        if d.empty:
            return "", None
        tol = 0.005
        hit = d[d["high"].astype(float) >= float(limit_price) - tol]
        t = str(hit["time"].iloc[0])[11:16] if not hit.empty else ""
        sealed = bool(float(d["close"].iloc[-1]) >= float(limit_price) - tol)
        return t, sealed
    except Exception:
        return "", None


# 腾讯分钟线补算的进程内缓存：(code, day) -> (time, sealed, gran)；同一会话不重复请求
_TX_LIMIT_CACHE: dict = {}


# ── K线弹窗「买卖点标记」数据源（2026-10-21 owner）────────────────────────────
# 券商成交台账 → 某 code 的成交行 [{ts, side, qty, price, account}]。
# ⚠️ **直接读文件**：`load_trade_history()` 下发前端前会把 `trades` 字段 pop 掉，
#    K线路径要的恰恰是这批原始成交行。文件 <1MB（2MB 内），按 mtime 缓存，
#    与上面 `_JY_NAMES_CACHE` 同款模式，热路径不重复解析。
_TRADE_LEDGER_CACHE = {"mtime": None, "map": {}}


def _chart_trades(code):
    """台账 → 该 code 的成交行（时间升序）：[{ts, side:"B"/"S", qty, price, account}]。

    `ts` 有成交时间时为 "YYYY-MM-DD HH:MM:SS"；老行 time 为空 ⇒ ts 只带日期
    （分钟图无法落桶、前端跳过；日线仍按日期落点）。
    文件不存在/解析失败 ⇒ 返回上次缓存（或空表），绝不抛异常卡住图表链路。
    """
    _c = str(code).split("_")[0]
    try:
        _mt = TRADE_HISTORY_LEDGER.stat().st_mtime
    except OSError:
        return _TRADE_LEDGER_CACHE["map"].get(_c, [])
    if _TRADE_LEDGER_CACHE["mtime"] != _mt:
        _m = {}
        try:
            _d = json.loads(TRADE_HISTORY_LEDGER.read_text(encoding="utf-8"))
            for _t in (_d.get("trades") or []):
                if not isinstance(_t, dict) or _t.get("non_trade"):
                    continue
                _side = {"买入": "B", "卖出": "S"}.get(str(_t.get("op") or ""))
                if not _side:
                    continue
                _code = str(_t.get("code") or "").split("_")[0]
                _date = str(_t.get("date") or "")
                if not _code or not _date:
                    continue
                # `_clean` 同款防护：qty/price 出现 None/NaN/inf 时给 None，不污染 JSON 桥
                _qty = _t.get("qty")
                _px = _t.get("price")
                if isinstance(_qty, float) and (math.isnan(_qty) or math.isinf(_qty)):
                    _qty = None
                if isinstance(_px, float) and (math.isnan(_px) or math.isinf(_px)):
                    _px = None
                _tm = str(_t.get("time") or "").strip()
                _m.setdefault(_code, []).append({
                    "ts": f"{_date} {_tm}" if _tm else _date,
                    "side": _side, "qty": _qty, "price": _px,
                    "account": str(_t.get("account") or "")})
            for _rows in _m.values():
                _rows.sort(key=lambda r: r["ts"])
            _TRADE_LEDGER_CACHE.update({"mtime": _mt, "map": _m})
        except Exception:
            _swallow("gui._chart_trades")  # 原裸 pass：计数化（P1-6），行为等价
    return _TRADE_LEDGER_CACHE["map"].get(_c, [])


_JY_ROLE_CACHE = {"mtime": None, "map": {}}


def _concept_roles() -> dict:
    """概念 watchlist → {6位码: {"role": 龙头/中军, "reason": 定性理由}}。

    2026-10-20 机器人/军工板块整治起写入（`stock_hunter/tag_robot_military_fix_20261020.py`）：
    研究核实的**真龙头/中军**静态标签，与 `_tier_sector_stocks` 的当日动态分层**互补**——
    梯队列静态优先（有静态用静态、跳过算法），个股资料面板同步下发。
    与 `_concept_names` 同构：按 mtime 缓存，失败返回上次结果。
    """
    fp = BASE / "stock_hunter" / "watchlist_concept.json"
    try:
        _mt = fp.stat().st_mtime
    except OSError:
        return _JY_ROLE_CACHE["map"]
    if _JY_ROLE_CACHE["mtime"] == _mt:
        return _JY_ROLE_CACHE["map"]
    out = {}
    try:
        _d = json.loads(fp.read_text(encoding="utf-8"))
        for code, info in _d.items():
            if not isinstance(info, dict):
                continue
            r = str(info.get("role") or "").strip()
            if r in ("龙头", "中军"):
                out[str(code).split("_")[0]] = {
                    "role": r,
                    "reason": str(info.get("role_reason") or "").strip(),
                }
        _JY_ROLE_CACHE.update({"mtime": _mt, "map": out})
    except Exception:
        _swallow("gui._concept_roles")  # 原裸 pass：计数化（P1-6），行为等价
    return _JY_ROLE_CACHE["map"]


# ── 每日选股记录（OSC 超跌跳空确认）读取/还原（2026-10-17）────────────────────
# 数据优先吃新落盘（decision_/prescreen_），历史日从 fills + 策略日志还原。
OSC_BOOK = STATE_DIR / "weak_strong_book"
OSC_LOG_DIR = BASE / "execution" / "auto" / "logs"
_OSC_BT_CACHE = {"key": None, "map": {}}     # auto_backtrace 解析缓存（~28MB，勿每次读）

_OSC_RE_PREP = re.compile(r"^\[OSC\] 盘前超跌候选 (\d+) 只", re.M)
_OSC_RE_PREP_START = re.compile(r"盘前预筛开始 ──（前(\d+)热门板块 ∩ (全市场|猎手池\(已回退\))")
_OSC_RE_BARS = re.compile(r"\[OSC\] 10:00 取数: 拿到 (\d+)/(\d+) 只的 10:00 棒")
_OSC_RE_FUNNEL = re.compile(
    r"\[OSC\] 10:00 判定漏斗: 池 (\d+) \| 超跌\(昨收<MA20\) (\d+) \| "
    r"①全程不破昨收 (\d+) \| ②站上昨收 (\d+) \| ③站上VWAP (\d+) \| 三全过 (\d+)")
_OSC_RE_REASONS = re.compile(r"\[OSC\] 10:00 首个未过关: (.+)")
_OSC_RE_NEAR_HDR = re.compile(r"最接近\(gap 降序 (\d+)/(\d+) 只\)")
_OSC_RE_NEAR_ROW = re.compile(
    r"^\s{4,}(\d{6})\s+(\S+)\s+(\S+)\s+gap\s*([+-][\d.]+)%\s+差:(\S+)", re.M)
_OSC_RE_PICKS = re.compile(r"\[OSC\] 10:00 选中\(gap 降序\): (.+)")
_OSC_RE_PICK_ITEM = re.compile(r"(\d{6}) gap([+-][\d.]+)%")


def _osc_parse_log(date):
    """解析 `execution/auto/logs/strategy_YYYYMMDD.log` 的 [OSC] 段（只读、纯文本）。

    ⚠️ 漏斗/首个未过关/最接近 三段是 **2026-10-15 才上线的日志** ⇒ 更早的日期解析不到，
    调用方须把缺失项如实置 None（**不要填 0**，那会把"没记录"误读成"没有"）。
    ⚠️ 同日可能有多段（进程重启）⇒ 取**最后一段**。
    """
    fp = OSC_LOG_DIR / ("strategy_%s.log" % str(date).replace("-", ""))
    out = {"premarket_n": None, "universe": None, "board_top_n": None,
           "bars_n": None, "bars_want": None, "funnel": None, "reason_counts": None,
           "near": None, "picks": None, "runs": 0}
    try:
        txt = fp.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    m = _OSC_RE_PREP.findall(txt)
    if m:
        out["premarket_n"] = int(m[-1])          # 多段 ⇒ 最后一次
        out["runs"] = len(m)
    ms = _OSC_RE_PREP_START.findall(txt)
    if ms:
        out["board_top_n"] = int(ms[-1][0])
        out["universe"] = "full_market" if ms[-1][1] == "全市场" else "hunter_pool"
    mb = _OSC_RE_BARS.findall(txt)
    if mb:
        out["bars_n"], out["bars_want"] = int(mb[-1][0]), int(mb[-1][1])
    mf = _OSC_RE_FUNNEL.findall(txt)
    if mf:
        p, w, g1, g2, g3, a = [int(x) for x in mf[-1]]
        out["funnel"] = {"pool_n": p, "weak": w, "g1": g1, "g2": g2, "g3": g3, "all": a}
    mr = _OSC_RE_REASONS.findall(txt)
    if mr:
        rc = {}
        for part in mr[-1].split("·"):
            mm = re.match(r"\s*(\S+)\s+(\d+)\s*$", part)
            if mm:
                rc[mm.group(1)] = int(mm.group(2))
        out["reason_counts"] = rc
    if _OSC_RE_NEAR_HDR.search(txt):
        out["near"] = [{"code": c, "name": n, "board": b,
                        "gap": float(g) / 100.0, "reason_cn": why}
                       for c, n, b, g, why in _OSC_RE_NEAR_ROW.findall(txt)]
    mp = _OSC_RE_PICKS.findall(txt)
    if mp:
        out["picks"] = [{"code": c, "gap": float(g) / 100.0}
                        for c, g in _OSC_RE_PICK_ITEM.findall(mp[-1])]
    return out


def _osc_backtrace_candidates(date):
    """**最后手段**：从审计镜像取该日盘前候选数。

    ⚠️ 只读 `t_io/logs/auto_backtrace.jsonl`（镜像）；`execution/auto/gmcache/backtrace.jsonl`
    含**离线测试伪造事件**（600001/600002/600003 那批），绝不能读。
    ⚠️ 该文件 ~28MB / 8 万行 ⇒ 按 (mtime,size) 缓存解析结果，且只在日志解析不到时才走到这里。
    """
    fp = LOGS_DIR / "auto_backtrace.jsonl"
    try:
        st = fp.stat()
    except OSError:
        return None
    key = (st.st_mtime, st.st_size)
    if _OSC_BT_CACHE.get("key") != key:
        idx = {}
        try:
            with open(fp, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if "osc_prepare" not in line:
                        continue
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    if o.get("event") != "osc_prepare":
                        continue
                    d = str(o.get("date") or "")
                    rid = str(o.get("_run_id") or "")
                    # 回放/测试污染：_run_id 的日期前缀与事件日期对不上 ⇒ 丢
                    if rid and rid[:8] != d.replace("-", ""):
                        continue
                    idx[d] = int(o.get("candidates") or 0)
        except Exception:
            idx = {}
        _OSC_BT_CACHE.update({"key": key, "map": idx})
    return _OSC_BT_CACHE.get("map", {}).get(str(date))


# W33 A1: 双通道 8 键标签（与 position_builder.CHANNEL_COND_KEYS 同序）
# 方案A (2026-08-15): 建仓条件=时机门控，与 position_builder.COND_LABELS 一致
# 条件详情卡「按当前规则实时重算」的进程内缓存（2026-10-15）：{(code,date): scan_stock 结果}。
# ⚠️ 进程级 ⇒ **规则改动本来就要求重启 GUI**，重启即自动失效，故不需要再挂版本号。
_COND_FRESH_CACHE = {}

COND_LABELS = {
    "t_regime": "市场有方向",
    "t_trend": "多头结构",
    "t_drawdown": "回撤到位",
    # 2026-10-15：GO 与得分口径一致新增的两条**硬约束**（timing_decision 的
    # go_require_above_ma20 / go_require_above_ma5）——不加进来，面板/条件卡就少显示两条，
    # 用户看到 NO-GO 却找不到原因。与 position_builder 写入侧、condition_detail 渲染侧三处同步。
    "t_ma20": "站上MA20(硬约束)",
    "t_ma5": "站上MA5(硬约束)",
    "t_golden": "MACD金叉(加分)",
}


# 图表算法与全市场扫描器：实现位于轻量 core 模块，这里仅保留兼容别名。
from core import chart_analytics as _chart_analytics
from core import scanners as _scanners
from core.log_rotation import cap_log_file as _cap_log
from core.diag_metrics import swallow as _swallow, set_process_tag as _diag_set_tag, flush as _diag_flush

_FIB_LOOKBACK = _chart_analytics._FIB_LOOKBACK
_FIB_FRACTAL_N = _chart_analytics._FIB_FRACTAL_N
_FIB_MIN_AMP = _chart_analytics._FIB_MIN_AMP
_FIB_RETRACE = _chart_analytics._FIB_RETRACE
_FIB_EXTENSION = _chart_analytics._FIB_EXTENSION

HUNTER_DIR = BASE / "stock_hunter"
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))  # stock_hunter 模块在 stock_hunter/ 下导入
if str(HUNTER_DIR) not in sys.path:
    sys.path.insert(0, str(HUNTER_DIR))

# 2026-08-15: 选股猎手后台运行状态（进度条轮询用）。进度细节来自 market_data.MARKET_PROGRESS。
import threading as _th
HUNTER_RUN_STATE = {"date": None, "running": False, "result": None}
# 2026-11-22（P2-4）：猎手管线改**子进程**执行（core/hunter_worker.py）——
# 此前在同进程后台线程跑 1~2min 全管线：取数挤 GM facade 的 max_workers=1 串行池
# （与 K线弹窗/指数板的 GM 调用互排），批算纯 GIL 活只能靠 sleep 给 UI 让路。
# 子进程有独立 GIL 与 GM 池；进度经 t_io/state/hunter_run_status.json 回传、
# 结果经 t_io/state/hunter_run_result.json 回收，前端契约（run_hunter /
# hunter_progress / load_hunter 三端点）零改动。
_HUNTER_PROC_LOCK = _th.Lock()
_HUNTER_PROC = {"proc": None, "log_fp": None}
_HUNTER_STATUS_FP = STATE_DIR / "hunter_run_status.json"
_HUNTER_RESULT_FP = STATE_DIR / "hunter_run_result.json"
_HUNTER_WORKER = BASE / "core" / "hunter_worker.py"


def _write_json_atomic(fp, obj):
    """tmp + os.replace 原子写（供猎手状态档；与 _focus_save 同款）。"""
    fp = Path(fp)
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_suffix(fp.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, fp)


def _terminate_hunter_proc():
    """GUI 退出时收掉猎手子进程（atexit 注册）。

    覆盖「关窗/优雅退出」路径；GUI 被 terminate/kill 或 Ctrl+C 看门狗 os._exit 时
    本函数不会跑 ⇒ worker 侧的**父进程看门狗**（--parent-pid）兜底自杀，双保险。
    """
    try:
        with _HUNTER_PROC_LOCK:
            proc, fp = _HUNTER_PROC.get("proc"), _HUNTER_PROC.get("log_fp")
            _HUNTER_PROC["proc"] = None
            _HUNTER_PROC["log_fp"] = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    _swallow("gui._terminate_hunter_proc")  # 原裸 pass：计数化（P1-6），行为等价
        if fp is not None:
            try:
                fp.close()
            except Exception:
                _swallow("gui._terminate_hunter_proc")  # 原裸 pass：计数化（P1-6），行为等价
    except Exception:
        _swallow("gui._terminate_hunter_proc")  # 原裸 pass：计数化（P1-6），行为等价


_atexit.register(_terminate_hunter_proc)


def _terminate_review_proc():
    """GUI 退出时收掉复盘子进程（atexit 注册）。与 _terminate_hunter_proc 同款：
    管优雅退出；GUI 横死时本函数不跑 ⇒ worker 侧父进程看门狗兜底自杀。"""
    try:
        with _REVIEW_PROC_LOCK:
            proc, fp = _REVIEW_PROC.get("proc"), _REVIEW_PROC.get("log_fp")
            _REVIEW_PROC["proc"] = None
            _REVIEW_PROC["log_fp"] = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    _swallow("gui._terminate_review_proc")  # 原裸 pass：计数化（P1-6），行为等价
        if fp is not None:
            try:
                fp.close()
            except Exception:
                _swallow("gui._terminate_review_proc")  # 原裸 pass：计数化（P1-6），行为等价
    except Exception:
        _swallow("gui._terminate_review_proc")  # 原裸 pass：计数化（P1-6），行为等价


_atexit.register(_terminate_review_proc)
# 2026-10-10: 原「开盘后每小时自动跑」定时器已删除（owner 需求6，扫描一律按钮触发）。
_CHART_PREFETCH_STATE = {"started": False}  # 盘后 K线预下载调度（2026-10-04）
# 主线程(js_api)心跳：高频轮询方法每次更新；看门狗发现停跳 ⇒ 判界面卡死并落线程栈（2026-10-08）
_GUI_HB = {"ts": 0.0}

# 带超时的 evaluate_js（2026-11-13）。pywebview 原版**没有超时**：`webview.Invoke(...)`
# 之后 `semaphore.acquire()` 一直等渲染进程回结果。渲染进程一旦僵死（当天实测：主窗口最小化
# 一个多小时后，页面不再执行任何脚本 —— CPU 0%、没有崩溃对话框、窗口也 restore 不回来），
# 这个 js_api 线程就**永久卡住**，桥接槽位被它吃掉、后续调用全排队。
# 这里丢到后台线程 + join(timeout)：超时就放弃这一帧（下一帧还会再来），
# 连续 5 次超时判"渲染进程已死"，本进程不再尝试（避免线程越堆越多）。
_EVAL_GUARD = {"busy": False, "fail": 0}


def _eval_js_guarded(win, script, tag="", timeout=3.0):
    """→ True=已执行 / False=跳过或超时。**永不阻塞超过 timeout**。"""
    if win is None or _EVAL_GUARD["fail"] >= 5 or _EVAL_GUARD["busy"]:
        return False
    _EVAL_GUARD["busy"] = True
    res = {"ok": False}

    def _run():
        try:
            win.evaluate_js(script)
            res["ok"] = True
        except Exception:
            _swallow("gui._run")  # 原裸 pass：计数化（P1-6），行为等价
        finally:
            _EVAL_GUARD["busy"] = False

    t = _th.Thread(target=_run, daemon=True, name=f"evaljs-{tag or 'x'}")
    t.start()
    t.join(float(timeout))
    if t.is_alive():
        _EVAL_GUARD["fail"] += 1
        _EVAL_GUARD["busy"] = False
        try:
            print(f"[WARN] evaluate_js({tag}) 超时 {timeout}s —— 渲染进程疑似僵死"
                  f"（连续 {_EVAL_GUARD['fail']} 次）", flush=True)
        except Exception:
            _swallow("gui._run")  # 原裸 pass：计数化（P1-6），行为等价
        return False
    if res["ok"]:
        _EVAL_GUARD["fail"] = 0
    return res["ok"]
def _install_webview_eval_serializer():
    """2026-12-17 GUI 卡死：pywebview `evaluate_js` 并发 Invoke + GIL 死锁保护。

    现场（py-spy native dump）：一个 js_api `_call` 线程卡在 `edgechromium.py:152`
    `self.webview.Invoke(...)`；WinForms UI 线程（Dummy-9）卡在同一段 lambda
    `PyEval_RestoreThread` 等 GIL；所有其它 Python 线程（watchdog/thread-watch/pollbundle）
    全部在等 GIL、CPU=0 ⇒ 整个 GUI 进程永久僵死（窗口"未响应"）。
    根因：多路 js_api 结果同时返回 / 定时器回调 / `_eval_js_guarded` 并发进入
    `evaluate_js` → 多个 `Control.Invoke` + Python lambda 在 UI 线程与 GIL 上互相等待。
    处置：① 全局 RLock 串行化所有 EdgeChrome.evaluate_js（同一时刻只允许一个
    Invoke/lambda 在飞）；② 把原实现里无限等待的 `semaphore.acquire()` 改成 10s 超时 +
    1.5s 熔断冷却，渲染进程僵死时只丢这一拍结果，不永久占锁/堆线程。
    """
    try:
        from webview.platforms import edgechromium as _ec
        if getattr(_ec.EdgeChrome, "_st_eval_serialized", False):
            return True
        _lock = _th.RLock()
        _state = {"fail_until": 0.0}
        _WAIT_S = 10.0          # 少于前端 apiCall 默认 20s 超时：坏一拍就丢，别把桥拖死
        _COOL_S = 1.5           # 连续超时后的熔断冷却，避免几十个回调线程排队各等 10s

        def _eval_serialized(self, script, parse_json):
            if not _lock.acquire(timeout=_WAIT_S + 0.5):
                return None
            try:
                if _time_mod.time() < _state["fail_until"]:
                    return None                # 渲染进程刚超时过：直接跳过，稍后再试
                from threading import Semaphore
                import json as _json
                result = None
                semaphore = Semaphore(0)

                def _callback(res):
                    nonlocal result
                    if parse_json and res is not None:
                        try:
                            result = _json.loads(res)
                        except Exception:
                            result = res
                    else:
                        result = res
                    semaphore.release()

                try:
                    self.webview.Invoke(
                        _ec.Func[_ec.Object](
                            lambda: self.webview.ExecuteScriptAsync(script).ContinueWith(
                                _ec.Action[_ec.Task[_ec.String]](
                                    lambda task: _callback(_json.loads(task.Result))),
                                self.syncContextTaskScheduler,
                            )
                        )
                    )
                except Exception:
                    return None
                if not semaphore.acquire(timeout=_WAIT_S):
                    _state["fail_until"] = _time_mod.time() + _COOL_S
                    print(f"[WARN] evaluate_js 返回超时 {_WAIT_S:g}s（渲染进程未响应；"
                          f"熔断 {_COOL_S:g}s 后重试）", flush=True)
                    return None
                return result
            finally:
                _lock.release()

        _ec.EdgeChrome.evaluate_js = _eval_serialized
        _ec.EdgeChrome._st_eval_serialized = True
        print("[webview2] evaluate_js 已串行化 + 10s 超时（防并发 Invoke/GIL 死锁）", flush=True)
        return True
    except Exception as e:
        try:
            print(f"[WARN] evaluate_js 串行化安装失败（不阻断）: {type(e).__name__}: {str(e)[:120]}",
                  flush=True)
        except Exception:
            pass
        return False


# 建仓推送的「当日去重」状态：自动运行只在候选集变化时推，避免一天重复刷屏
_HUNTER_BUILD_PUSHED_FP = STATE_DIR / "hunter_build_pushed.json"
ROTATION_RUN_STATE = {"running": False, "error": None}
# 2026-08-22: 板块轮动结果缓存（内存+磁盘）——build_rotation_model 约 15s，重复点击/切 view 秒回
_ROTATION_CACHE_DIR = BASE / "t_io" / "cache" / "sector_rotation"

# 2026-10-11: 日线缓存目录的**本地常量**。此前若干处为了拿这个路径去
# `from core.position_builder import _DAILY_CACHE_DIR`，而那会连锁导入
# core.market_data → facade → **pandas**（实测 ~2.3s）。它砸在 GUI 冷启动首帧上：
# `_compute_auto_pnl` 只用它拼 `{code}.json` 路径，却把整条 pandas 链拖进首帧的 import 锁。
# 值必须与 core/position_builder.py::_DAILY_CACHE_DIR 一致（同为 BASE/t_io/cache/daily_kline）。
_DAILY_KLINE_DIR = BASE / "t_io" / "cache" / "daily_kline"
# 涨停阶段分类的行读缓存（2026-11-15）：`_pool_rows` 每 60s 全刷会重读全池 273 份日线 JSON
# ≈0.7s；按 (code, date, 文件mtime) 缓存 phase 结果（微小 dict），日线档 append-only、mtime 变才失效。
_LIMITUP_PHASE_CACHE = {}
_LIMITUP_PHASE_LOCK = threading.Lock()
# 池表（异常监控池 / 避风港湾）整表结果：**单飞 + 上一拍兜底**（2026-11-16 owner 报
# 「后端 load_abnormal_pool 超时 45000ms」）。池子涨到 571 只 / 844 行后整表冷算要 30~50s
# （阶段 22s + 标签里的 ma5_streak 9s + 建仓符合度 7.6s），前端 15s 一次的短轮询会同时
# 压两三个整表计算 ⇒ 谁都被拖过超时、结果全被丢弃（表一直空着）。
# 这里只做两件事：同一 (池子成员, 日期) 同时只让一个线程算；算的时候后来的请求直接拿
# **上一拍**的结果（行数据不变的部分占绝对多数），不再叠加一份 CPU。
_POOL_ROWS_RUN: set = set()          # 正在算的 key（前台同步算 + 后台 SWR 重算共用单飞）
# key -> {"payload": 上一拍结果, "ts": 算完时刻, "fp": 输入文件指纹(mtime,size)}
# 2026-11-22 P1-1：整表 SWR 化 —— 新鲜(30s 且指纹没变)直返；过期/指纹变但有旧值 ⇒
# 立返旧值 + 后台单飞重算；无旧值（首次）才同步算（旧行为）。原来只在并发重叠时兜底，
# 等于每次轮询都全量重算（avg 6.6s / max 84s 压在 js_api 线程上）。
_POOL_ROWS_MEM: dict = {}
_POOL_ROWS_LOCK = threading.Lock()
# 2026-11-24：冷算默认**挪后台**（646 只 43s 会堵死 js_api 串行队列）。
# 测试/离线工具需要同步语义时置 True（只影响「无旧值同步算」那条分支）。
_POOL_ROWS_SYNC_COLD = False
_POOL_ROWS_TTL = 30.0                # 整表缓存新鲜期（秒）
# 市场情绪面板的数据源：同花顺涨停池按日缓存（`analysis.index_regime` 每天 14:30 落盘一次，
# append-only）。面板**只读、零网络**；测试会 patch 这个常量。
_E5_THS_FP = BASE / "t_io" / "index_regime" / "e5_ths_cache.json"
# 同花顺只回 2025-07-08 以后 ⇒ 更早的历史由本地日线自算补（`scripts/ops/build_sentiment_local.py`）。
# 与同花顺重叠段相关 0.943（涨停）/ 0.853（跌停），仅用于补历史；同日以同花顺为准。
_SENT_LOCAL_FP = BASE / "t_io" / "cache" / "sentiment_local.json"
# ---- 年限宽度：每日站上 365 日均线的股票占比（2026-10-18）----
# 数据源 = 全部个股日线缓存（t_io/cache/daily_kline/*.json）。全量解析约 5500 个文件 ≈10s（本机
# 单线程实测），故：**后台线程算 + 内存/磁盘 SWR**，前端未就绪时短轮询。磁盘缓存按"数据日"复用，
# 一天只算一次（盘中猎手回写当日 bar 后由 stale 标记触发重算）。
_MA365_CACHE_FP = BASE / "t_io" / "cache" / "ma365_breadth.json"
# 2026-10-18 owner：「给出 2024-09-01 至今的年限宽度」——本地日线缓存只有 800 根（起点≈2023-06），
# 2024-09 的 MA365 回看窗口不够 ⇒ 由 scripts/experiment/ma365_breadth_hist_20240901.py
# 用 GM 批量日线（900 根）一次性补算，落这个文件；面板"自2024-09-01"档直接读它。
_MA365_HIST_FP = BASE / "t_io" / "cache" / "ma365_breadth_20240901.json"
_MA365_STATE: dict = {"running": False, "done": 0, "total": 0, "started": 0.0}
_MA365_LOCK = threading.Lock()
_MA365_MEM: dict = {"ts": 0.0, "val": None}
_MA365_MEM_TTL = 300.0
_MA365_MAX_DAYS = 250          # 一次最多算 250 个交易日（前端按需切片）
# 2026-10-20 owner：「年限宽度下方加上 站上20线公司占比，周期和年限宽度保持一致」。
# MA20 宽度与 MA365 **同一次解析顺手算**（滑动和 O(1)/根，几乎不增加成本），但要覆盖
# 「自2024-09-01」那一档（≈510 个交易日）⇒ 单独用 600 天的窗口。MA20 只要 20 根回看，
# 本地 800 根日线缓存足够，**不需要**像 MA365 那样用 GM 补算历史。
_MA20_MAX_DAYS = 600
_MA365_WORKERS = 1             # JSON 解析持 GIL：实测 **1 线程 9.2s 反而快于 2 线程 14s**
                               #（两线程互抢 GIL + 与 GUI 争），且更不容易造成界面卡顿
# 建仓符合度（GO/时机列）的进程内结果缓存（2026-10-17 提速）。
# 键 = (6位码, 日期, regime, 文件 mtime_ns)：**任何一项变就重算** ⇒ 猎手回写当日 bar 后
# mtime 变 ⇒ 自动失效，不会拿陈旧序列算（那正是「误报破5日线」的老坑）。
# ⚠️ 曾试过把日线截到尾 120 根再算，实测只快 1.17x（真正的成本是整份 json.loads），
#    却会让 Wilder RSI/EMA 的预热种子产生微小漂移 ⇒ **不做截尾**，保持逐位同结果。
_HUNTER_CONF_CACHE = {}
# 2026-12-02（CPU 优化）：再叠一层 **60s TTL**。原缓存键含文件 mtime_ns，而盘中当日 forming
# bar 每隔几分钟被回写 ⇒ 猎手/风向标/异常池三条路径都会整批重算同一票（main 峰值里 hunter
# 线程约 32%、GUI 的 beacon-enrich 约 10%）。GO/得分对这种分钟级波动不敏感，60s 内直接复用。
# 键 = (6位码, 日期, regime)；命中时同时回填精确缓存，`_pool_conformance_budgeted` 的
# "已算过"判据不受影响。测试若改同一票/日的数据，先清这两个缓存（见 conftest 说明）。
_HUNTER_CONF_TTL = 60.0
_HUNTER_CONF_TTL_CACHE = {}
_HUNTER_CONF_TTL_LOCK = threading.Lock()
# 2026-12-16 GUI 卡死（多窗口 + 冷启动）：`_hunter_build_conformance` 一次全池几十秒 pandas 活，
# 却被 3 条路径（`_pool_rows_compute` 池行、`_beacon_enrich` 风向标、`_load_hunter_impl` 猎手）
# 同时调用 ⇒ dump 里同时 2~3 个 `_hunter_build_conformance` 线程 + 6 个 `_mw_worker`。
# 这里给符合度计算一把串行锁 + 循环内每只让 2ms GIL（同 tags 的 `_tags_one_yield`），
# 保证 pywebview UI 线程的 `Thread.start()` 永远抢得到调度。
_HUNTER_CONF_RUN_LOCK = threading.Lock()
# 「排名持续提升」的判定阈值（load_sector_constellation）：至少过半天数名次变好 + 净提升 ≥5 名。
_SUSTAIN_UPS_MIN = 5
_SUSTAIN_NET_MIN = 5
# 星轨图点击板块 → 近3个月排名走势（load_sector_rank_history）。
# 日频数据 + 本地 daily_summary 缓存，调用线程零网络；TTL 120s > 前端缓存周期 60s。
_SECTOR_RANK_HIST_TTL = 120.0
_SECTOR_RANK_HIST_MEM = {"key": None, "ts": 0.0, "val": None}
_ROTATION_CACHE_MEM = {}
# 2026-08-23: 每日大盘复盘（LLM）运行状态；2026-11-23 起改**子进程**执行
# （core/review_worker.py，骨架公共件 core/subprocess_job.py）——此前在同进程后台
# 线程跑：LLM 网络挂死会长期占着 GUI 线程池，且数据收集+流式生成 1~10min 全程与
# GUI 抢同一个 GIL。子进程挂死至多占住自己：monitor 带硬超时强杀；流式文本经
# t_io/state/review_run_status.json 回传、结果经 review_run_result.json 回收，
# 前端契约（run_daily_review / daily_review_progress 两端点、三字段
# running/error/output）零改动。
_REVIEW_RUN_STATE = {"running": False, "error": None}
_REVIEW_PROC_LOCK = _th.Lock()
_REVIEW_PROC = {"proc": None, "log_fp": None}
_REVIEW_STATUS_FP = STATE_DIR / "review_run_status.json"
_REVIEW_RESULT_FP = STATE_DIR / "review_run_result.json"
_REVIEW_WORKER = BASE / "core" / "review_worker.py"
# 复盘硬超时（权威在父侧 monitor，子进程不自定时，避免双侧计时口径漂移）：
# 正常 1~10min（数据收集 ~1min + LLM 生成 1~8min），推理模型长思考给到 30min 上限。
_REVIEW_TIMEOUT_SEC = 1800
# 2026-10-10: 自动盘盈亏账单缓存（load_auto_pnl；纯磁盘读，30s TTL 足够）
# 2026-11-22 P1-3：+ running 单飞闸（TTL 到期有旧值 ⇒ 立返旧值 + 后台重算，不再压调用线程）
_AUTO_PNL_CACHE = {"ts": 0.0, "date": None, "data": None, "running": False}
# 2026-10-20：自动盘盈亏/成本是**纯磁盘全量重算**（实测 3~5s），30s TTL 会在盘中
# 每半分钟把 UI 线程压住一次（K 线弹窗首帧正好撞上就明显变慢）。fill 是事件驱动的，
# 面板摘要 2 分钟刷新足够 ⇒ TTL 提到 120s，重算频率降 4 倍。
_AUTO_PNL_TTL = 120.0
# 2026-10-10: 自动盘持仓成本派生缓存（load_auto_status 10s 轮询，避免每轮重读 events_*.jsonl）
_AUTO_COST_CACHE = {"ts": 0.0, "data": None}
_AUTO_COST_TTL = 120.0     # 2026-10-20：同 _AUTO_PNL_TTL（全量 fill 重算 3~5s）
# 2026-12-27：自动盘·板块轮动策略页（只读 t_io/state/sector_rotation_ma5 小 JSON）。
# 纯磁盘组装 ~毫秒级、零网络；TTL=15s > auto 10s 轮询（铁律①已登记 _TTL_REGISTRY）。
_SROT_AUTO_CACHE = {"ts": 0.0, "data": None}
_SROT_AUTO_TTL = 15.0
# 2026-12-28：自动盘·主升浪策略页（只读 t_io/state/main_wave 小 JSON）。
# TTL=15s > auto 10s 轮询；followup 为点击触发、前端缓存 60s，TTL=30s <= 0.8*60s。
_MW_AUTO_CACHE = {"ts": 0.0, "data": None}
_MW_AUTO_TTL = 15.0
_MW_FOLLOWUP_CACHE = {"ts": 0.0, "date": None, "data": None}
_MW_FOLLOWUP_TTL = 30.0

# 2026-12-20：自动盘「市场风格轮动器」——按周更新（每周取最后交易日打分）。
# 后台单飞加载指数日线 + 板块广度 + 涨跌停宽度，算出最近 40 周的风格快照；
# js_api 线程只读内存/磁盘缓存 + 返回所选周，零网络、零秒级重算。
# TTL=3600s > auto 10s 轮询（铁律①已登记 _TTL_REGISTRY）。
_STYLE_ROTATOR_TTL = 3600.0
_STYLE_ROTATOR_CACHE = {"ts": 0.0, "date": None, "inputs": None, "weekly": None,
                        "running": False, "error": None, "disk_tried": False}
_STYLE_ROTATOR_LOCK = threading.Lock()
_STYLE_ROTATOR_DIR = BASE / "t_io" / "cache" / "market_style_rotator"
_STYLE_ROTATOR_INPUTS_FP = _STYLE_ROTATOR_DIR / "inputs.json"
_STYLE_ROTATOR_HISTORY_FP = _STYLE_ROTATOR_DIR / "history.json"


def _read_auto_fills():
    """按时间序读出 t_io/bridge/events_*.jsonl 里全部 fill 事件。

    GM 引擎的 write_fill 不带股票名/净发生金额/成交前持仓，但 code/side/qty/price/fee/pos_after
    是齐的；这里只做「跨日排序」这一件事，语义补齐交给各调用方。
    """
    fills = []
    try:
        for fp in sorted(BRIDGE_DIR.glob("events_*.jsonl")):
            try:
                with open(fp, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line or '"fill"' not in line:
                            continue
                        try:
                            e = json.loads(line)
                        except Exception:
                            continue
                        if e.get("event") == "fill":
                            fills.append(e)
            except Exception:
                continue
    except Exception:
        _swallow("gui._read_auto_fills")  # 原裸 pass：计数化（P1-6），行为等价
    fills.sort(key=lambda e: (str(e.get("time") or ""), float(e.get("_ts") or 0)))
    return fills


def _daily_last_close(code):
    """日线缓存（t_io/cache/daily_kline）里的最新收盘价；零网络、无缓存 → 0.0。"""
    _DAILY_CACHE_DIR = _DAILY_KLINE_DIR   # 本地常量（2026-10-11）：原 import core.position_builder 会连带 pandas
    try:
        rows = json.loads(
            (_DAILY_CACHE_DIR / f"{code}.json").read_text(encoding="utf-8")).get("rows") or []
        if rows:
            return float(rows[-1].get("close") or 0)
    except Exception:
        _swallow("gui._daily_last_close")  # 原裸 pass：计数化（P1-6），行为等价
    return 0.0


def _auto_fill_costs():
    """从 fill 流复原各票**当前持仓的加权平均成本**（不含手续费，同券商「持仓均价」口径）。

    返回 `{code: {"qty": n, "cost": avg}}`（只含派生持仓 > 0 的票）。

    ⚠️ 为什么不能直接用 heartbeat 的 `cost`：引擎在**加仓时不重新加权**。实测 600584
    2026-10-09 加买 800@61.497 后 heartbeat 仍写 64.35（加仓**前**的均价），而券商终端
    的持仓均价是 (400×64.35 + 800×61.497)/1200 = 62.448 —— 直接采信 heartbeat 会让
    浮盈差 32 元。费用**不计入**成本才能与券商逐只对齐（含费会再偏 0.01~0.03/股）。

    但 heartbeat 的**数量**才是准的（fill 流会漏掉仿真终端手工单/orphan_fill），
    所以数量一律用 heartbeat，只有「派生数量 == heartbeat 数量」时才采信派生成本。
    """
    import time as _t
    c = _AUTO_COST_CACHE
    if c["data"] is not None and (_t.time() - c["ts"] < _AUTO_COST_TTL):
        return c["data"]
    run = {}
    for e in _read_auto_fills():
        code = str(e.get("code") or "").split("_")[0]
        if not code:
            continue
        try:
            qty = int(e.get("qty") or 0)
            price = float(e.get("price") or 0)
        except Exception:
            continue
        st = run.setdefault(code, [0, 0.0])
        if str(e.get("side") or "").upper() == "BUY":
            st[0] += qty
            st[1] += price * qty                      # 成交金额，刻意不含手续费
        else:
            avg = (st[1] / st[0]) if st[0] else 0.0
            matched = min(qty, st[0])
            st[0] = max(0, st[0] - qty)
            st[1] = max(0.0, st[1] - matched * avg)
            if st[0] == 0:
                st[1] = 0.0
    out = {k: {"qty": v[0], "cost": round(v[1] / v[0], 6)}
           for k, v in run.items() if v[0] > 0}
    c.update({"ts": _t.time(), "data": out})
    return out



def _concept_concepts(info):
    """合并股票记录的所有概念板块（编号字段 concept1..9 + 旧普通字段）。
    返回用 | 连接的去重字符串；无概念返回空串。
    2026-10-19：概念值允许 list/tuple 多标签（医药板块整合起）——逐元素展开，
    否则 str(list) 会把 Python repr（"['临床CRO', …]"）漏进所有下游显示。"""
    if not isinstance(info, dict):
        return ""
    parts = []

    def _collect(v):
        if isinstance(v, (list, tuple)):
            for x in v:
                if x and str(x).strip():
                    parts.append(str(x).strip())
        elif v and str(v).strip():
            parts.append(str(v).strip())

    for i in range(1, 10):
        _collect(info.get(f"concept{i}"))
    if not parts:
        _collect(info.get("concept"))
    seen = set()
    out = []
    for p in parts:
        for c in p.split("|"):
            c = c.strip()
            if c and c not in seen:
                seen.add(c)
                out.append(c)
    return "|".join(out)


def _concept_concept_descs(info, concepts=None):
    """该股概念板块的注释映射 {概念: 解释}（watchlist 的 `concept_desc` 字段，
    2026-10-19 医药板块整合起写入）。concepts 给定时只保留其中出现的键；无注释返回 {}。"""
    if not isinstance(info, dict):
        return {}
    d = info.get("concept_desc")
    if not isinstance(d, dict) or not d:
        return {}
    if concepts is None:
        return {str(k): str(v) for k, v in d.items() if k and v}
    keep = set(concepts)
    return {str(k): str(v) for k, v in d.items() if k in keep and v}


_CONCEPT_DESCS_CACHE = {"key": None, "data": {}}


def _concept_all_concept_descs():
    """全表合并的概念板块注释 {概念: 解释}（前端分组头/概念列 tooltip 用）。

    2026-12-05 owner：「三级概念需要更详细的解释，尤其是出现英文缩写，请给出全称」⇒
    `config/concept_desc.json` 作为**总表**优先（532 条，含中英文全称），watchlist 里
    逐条记录的 `concept_desc` 只作兜底。改措辞只动这一个文件，不必逐条改 watchlist。
    读失败返回 {}（非致命）。

    2026-12-06：加 **(概念表 mtime, 总表 mtime) 键缓存** —— 原实现每次全表扫 5.6MB
    watchlist（秒级），`stock_boards` 在 js_api 线程上逐次调用会违反 AGENTS.md 铁律②。"""
    try:
        _key = ((HUNTER_DIR / "watchlist_concept.json").stat().st_mtime,
                (BASE / "config" / "concept_desc.json").stat().st_mtime)
    except OSError:
        _key = None
    if _key is not None and _CONCEPT_DESCS_CACHE["key"] == _key \
            and _CONCEPT_DESCS_CACHE["data"]:
        return _CONCEPT_DESCS_CACHE["data"]
    out = {}
    try:
        _global = _load_json(BASE / "config" / "concept_desc.json", {})
        if isinstance(_global, dict):
            for k, v in _global.items():
                if k and v:
                    out[str(k)] = str(v)
    except Exception:
        _swallow("gui._concept_all_concept_descs")  # 总表读不到就走 watchlist 兜底
    try:
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
        for info in (jy.values() if isinstance(jy, dict) else []):
            if not isinstance(info, dict):
                continue
            d = info.get("concept_desc")
            if not isinstance(d, dict):
                continue
            for k, v in d.items():
                if k and v and k not in out:
                    out[str(k)] = str(v)
    except Exception:
        _swallow("gui._concept_all_concept_descs")  # 原裸 pass：计数化（P1-6），行为等价
    if _key is not None and out:
        _CONCEPT_DESCS_CACHE.update({"key": _key, "data": out})
    return out


def _concept_concept_reasons(info, concepts=None):
    """该股「为什么算这个概念」{概念: 理由}（watchlist 的 `concept_reason`，
    2026-10-24 数据要素板块纯正性排查起写入）。concepts 给定时只保留其中出现的键。"""
    if not isinstance(info, dict):
        return {}
    d = info.get("concept_reason")
    if not isinstance(d, dict) or not d:
        return {}
    if concepts is None:
        return {str(k): str(v) for k, v in d.items() if k and v}
    keep = set(concepts)
    return {str(k): str(v) for k, v in d.items() if k in keep and v}


_PROFILE_CACHE = {"mtime": None, "data": {}}


def _company_profiles():
    """`t_io/cache/company_profile.json`（东财 F10 一句话业务）按 mtime 缓存。
    只用于「个股为什么在这个板块」的兜底理由——brief_title 一句话，比 watchlist 里
    「主营XX制造业」有用得多。"""
    fp = BASE / "t_io" / "cache" / "company_profile.json"
    try:
        mt = fp.stat().st_mtime
    except OSError:
        return {}
    if _PROFILE_CACHE["mtime"] == mt and _PROFILE_CACHE["data"]:
        return _PROFILE_CACHE["data"]
    d = _load_json(fp, {})
    if not isinstance(d, dict):
        d = {}
    _PROFILE_CACHE.update({"mtime": mt, "data": d})
    return d


def _concept_tag_verdicts():
    """{代码: [判词, 理由]} —— 逐股「标签与主营的相关度」，猎手个股行名字后面直接显示小标。

    来源：watchlist 的 `tag_verdict`（核心/相关/边缘/错标，2026-10-24 起逐批人工判）
    + `concept_reason` 里该股第一条理由（做 tooltip）。没判过的票不下发。
    """
    out = {}
    try:
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
        for code, info in (jy.items() if isinstance(jy, dict) else []):
            if not isinstance(info, dict):
                continue
            v = str(info.get("tag_verdict") or "").strip()
            if not v:
                # 没人工判过的：给「未核」（业务文本能对上该概念，仅是自动比对的参考）
                if str(info.get("tag_evidence") or "") == "text":
                    out[str(code)] = ["未核", "还没逐只核过（业务文本能对上该概念，仅供参考）"]
                continue
            reason = ""
            d = info.get("concept_reason")
            if isinstance(d, dict):
                for k in _concept_concepts(info).split("|"):
                    reason = str(d.get(k) or "").strip()
                    if reason:
                        break
            out[str(code)] = [v, reason]
    except Exception:
        _swallow("gui._concept_tag_verdicts")  # 原裸 pass：计数化（P1-6），行为等价
    return out


def _concept_all_concept_reasons():
    """全表合并的 {概念: [[名称, 理由], ...]}（猎手二级分组头 tooltip 用）。
    同概念下按 watchlist 顺序追加；读失败返回 {}（非致命）。"""
    out = {}
    try:
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
        for code, info in (jy.items() if isinstance(jy, dict) else []):
            if not isinstance(info, dict):
                continue
            nm = str(info.get("name") or code)
            d = info.get("concept_reason")
            if not isinstance(d, dict):
                d = {}
            # 兜底理由（2026-10-24）：没人工写过的，用「主营」原文——只认**具体**的主营，
            # 「主营XX制造业」这种空话不要（会变成一屏废话）。
            biz = str(info.get("business_summary") or "").strip()
            fallback = ""
            prof = _company_profiles().get(code) or {}
            ptxt = str(prof.get("brief_title") or "").strip()
            if not ptxt:
                ptxt = str(prof.get("brief") or "").strip()[:58]
            if ptxt:
                fallback = "主营：" + ptxt[:58]
            elif biz and not biz.startswith("主营") and len(biz) > 8:
                fallback = "主营：" + biz[:46]
            for k in _concept_concepts(info).split("|"):
                k = k.strip()
                if not k:
                    continue
                v = str(d.get(k) or "").strip() or fallback
                if v:
                    out.setdefault(k, []).append([nm, v, str(info.get("tag_verdict") or "")])
    except Exception:
        _swallow("gui._concept_all_concept_reasons")  # 原裸 pass：计数化（P1-6），行为等价
    return out


# 行业粗分类规则（2026-09-29，突破箱体按行业分组用）。
#
# 为什么需要它：watchlist 的 `sector` 首段是**国民经济行业分类大类**（约 90 个，且部分条目
# 首段是概念而非行业）⇒ 直接用会碎成「125 只命中 → 55 组、其中 34 组只有 1 只」，反而不直观。
# 这里按关键词收敛到 ~32 个申万一级式大类：实测 125 只命中 → 24 组（单只组仅 5）。
#
# ⚠️ 两条关键约束（都是踩过的）：
#  1. **只匹配首段**，不拼接后续段：后续段是概念，会劫持匹配
#     （`汽车零部件/参股保险/…` 曾被 '保险' 抢成非银金融、`软件开发/互联网保险` 同理）。
#  2. **顺序敏感，特定先于宽泛**：`非金属矿物制品业` 含 '金属'、`黑色金属冶炼` 含 '金属'、
#     `水上运输业` 含 '水'、`酒店` 含 '酒' —— 都必须让更特定的规则先命中。
# 更新规则后请复跑 tests/phase3/test_breakout_daily_breakout.py 里的行业用例。
_INDUSTRY_RULES = (
    ('医药', '医药生物'), ('医疗', '医药生物'), ('中药', '医药生物'), ('生物', '医药生物'),
    ('卫生', '医药生物'), ('化学制药', '医药生物'),
    ('货币金融', '银行'), ('银行', '银行'), ('保险', '非银金融'), ('证券', '非银金融'),
    ('信托', '非银金融'), ('资本市场', '非银金融'), ('期货', '非银金融'), ('金融', '非银金融'),
    ('房地产', '房地产'), ('房屋', '房地产'), ('物业', '房地产'),
    ('半导体', '电子'), ('电子化学品', '电子'), ('消费电子', '电子'), ('军工电子', '电子'),
    ('光学', '电子'), ('元件', '电子'), ('面板', '电子'), ('电子', '电子'),
    ('软件', '计算机'), ('IT服务', '计算机'), ('计算机', '计算机'), ('互联网', '计算机'),
    ('通信', '通信'),
    ('电池', '电力设备'), ('光伏', '电力设备'), ('风电', '电力设备'), ('电网', '电力设备'),
    ('电力设备', '电力设备'), ('电气机械', '电力设备'), ('电机', '电力设备'), ('电源设备', '电力设备'),
    ('汽车', '汽车'),
    ('专用设备', '机械设备'), ('通用设备', '机械设备'), ('工程机械', '机械设备'),
    ('仪器仪表', '机械设备'), ('自动化', '机械设备'), ('机床', '机械设备'), ('轨交', '机械设备'),
    ('运输设备', '机械设备'), ('金属制品', '机械设备'), ('机械', '机械设备'),
    # 建材/钢铁必须排在 metals 之前：'非金属矿物'/'黑色金属' 都含 '金属'
    # ⚠️ 不要加裸的 ('冶','钢铁')：'有色金属冶炼和压延加工业' 含 '冶'，会被它抢成钢铁。
    ('非金属矿物', '建筑材料'), ('建材', '建筑材料'), ('水泥', '建筑材料'), ('玻璃', '建筑材料'),
    ('黑色金属', '钢铁'), ('钢铁', '钢铁'),
    ('建筑', '建筑装饰'), ('装饰', '建筑装饰'), ('土木', '建筑装饰'),
    ('化学', '基础化工'), ('化工', '基础化工'), ('塑料', '基础化工'), ('橡胶', '基础化工'),
    ('石化', '石油石化'), ('石油', '石油石化'), ('油气', '石油石化'),
    ('有色', '有色金属'), ('小金属', '有色金属'), ('工业金属', '有色金属'), ('金属', '有色金属'),
    ('煤炭', '煤炭'), ('采掘', '煤炭'),
    ('酒店', '社会服务'), ('教育', '社会服务'), ('旅游', '社会服务'), ('餐饮', '社会服务'),
    ('服务', '社会服务'),
    ('电力', '公用事业'), ('燃气', '公用事业'), ('水的生产', '公用事业'),
    ('环保', '环保'), ('环境', '环保'),
    ('食品', '食品饮料'), ('饮料', '食品饮料'), ('酒', '食品饮料'), ('精制茶', '食品饮料'),
    ('农林', '农林牧渔'), ('农业', '农林牧渔'), ('农副', '农林牧渔'), ('畜牧', '农林牧渔'),
    ('渔业', '农林牧渔'), ('饲料', '农林牧渔'),
    ('纺织', '纺织服饰'), ('服装', '纺织服饰'), ('服饰', '纺织服饰'),
    ('皮革', '纺织服饰'), ('制鞋', '纺织服饰'),
    ('家电', '家用电器'), ('厨', '家用电器'),
    ('物流', '交通运输'), ('运输', '交通运输'), ('航运', '交通运输'), ('航空', '交通运输'),
    ('港口', '交通运输'), ('铁路', '交通运输'), ('道路', '交通运输'), ('交运', '交通运输'),
    ('批发', '商贸零售'), ('零售', '商贸零售'), ('贸易', '商贸零售'),
    ('商业', '商贸零售'), ('商贸', '商贸零售'),
    ('传媒', '传媒'), ('新闻', '传媒'), ('出版', '传媒'), ('广播', '传媒'),
    ('影视', '传媒'), ('游戏', '传媒'),
    ('造纸', '轻工制造'), ('家具', '轻工制造'), ('包装', '轻工制造'),
    ('轻工', '轻工制造'), ('文教', '轻工制造'), ('玩具', '轻工制造'),
    ('国防', '国防军工'), ('航天', '国防军工'), ('军工', '国防军工'), ('船舶', '国防军工'),
    ('其他', '其他'), ('综合', '综合'),
    # —— 2026-09-29 补充：首段来自**东财行业三级名/长尾大类**，上面的关键词覆盖不到。
    # 按实测未分类 Top30 补齐（加完未分类从 354 只降到 ~150 只）。都是较特定的词，
    # 追加在末尾不会被前面的宽泛规则遮蔽（已复跑审查确认）。
    ('家用电器', '家用电器'), ('照明', '家用电器'),
    ('乘用车', '汽车'), ('商用车', '汽车'), ('底盘', '汽车'), ('车身', '汽车'),
    ('减速器', '机械设备'), ('工控', '机械设备'), ('能源及重型', '机械设备'),
    ('木材', '轻工制造'), ('印刷', '轻工制造'), ('家居', '轻工制造'), ('文娱', '轻工制造'),
    ('仓储', '交通运输'), ('装卸', '交通运输'), ('邮政', '交通运输'),
    ('耐火', '建筑材料'), ('专业工程', '建筑装饰'),
    ('农化', '基础化工'), ('原料药', '医药生物'),
    ('数字媒体', '传媒'), ('住宿', '社会服务'), ('公共设施', '公用事业'),
    ('芯片', '电子'), ('航海', '国防军工'),
)

#: 归不到任何大类时的桶名。与源数据里字面的「其他」区分开——后者是真的"其他"，
#: 前者是**我们不知道**（首段是概念、或 sector 为空），混在一起会误导。
_INDUSTRY_UNKNOWN = "未分类"


# 代码级行业修正表（2026-11-29）。
# 2026-12-21：双良节能(600481) 原被粗规则按首段「光伏设备」映射到泛化的
# 「电力设备」；公司 2025 年光伏产品收入 44.20 亿（单晶硅棒/硅片/组件，占大头），
# 另有新能源装备（多晶硅还原炉等），应归入光伏上游「光伏主材」。
# 与 `t_io/rotation/industry_map.csv` 中 600481 的修正保持同一口径。
# owner 澄清「中国巨石是从**二级概念"建材"**移到"电子布与玻纤材料"，一级板块仍是 PCB」
# ⇒ 不改行业列的那次不在此表。
_INDUSTRY_CODE_FIX = {"600481": "光伏主材"}


def _stock_industry(info, code=None) -> str:
    """股票记录 → 粗行业名（申万一级式）。见 `_INDUSTRY_RULES` 的两条约束。

    `code` 可选：给了就先查代码级修正表（`_INDUSTRY_CODE_FIX`），再走规则表。
    """
    _c = str(code or "").split("_")[0]
    if _c in _INDUSTRY_CODE_FIX:
        return _INDUSTRY_CODE_FIX[_c]
    if not isinstance(info, dict):
        return _INDUSTRY_UNKNOWN
    first = str(info.get("sector") or "").split("/")[0].strip()
    if not first:
        return _INDUSTRY_UNKNOWN
    for kw, ind in _INDUSTRY_RULES:
        if kw in first:
            return ind
    return _INDUSTRY_UNKNOWN


def _stock_concepts(info, em_boards=None) -> list:
    """该股的「概念」列表（离线两源合并 + 可选东财第三源，2026-09-30）。

    源：
      1) 概念板块 `concept1..9` / `concept`（见 `_concepts`）
      2) `sector` **首段以外**的板块段（首段是行业，已由「行业」列表达）
      3) 可选 `em_boards`：东财「所属板块」[{name,kind}]，**仅当 1+2 全空时启用**，
         取 kind=="概念" 的板块名并去掉「概念」后缀（"MicroLED概念"→"MicroLED"）。
         沿用第 2 源的剔除规则（地域/申万层级/与粗行业同名）。

    第 2 源要剔三类噪音，否则会把行业当成概念列出来：
      · **地域**：以「板块」结尾（福建板块）——不是概念
      · **申万层级**：以 Ⅰ/Ⅱ/Ⅲ 结尾（`IT服务Ⅱ`）——是行业层级，不是概念
      · **与粗行业同名**：如 `计算机`（`_stock_industry` 已归入「计算机」）——重复

    ⚠️ 离线覆盖率仅 **46.6%**（两源任一有）。`sector` 是东财「所属板块」混合串，
       而 legacy 条目只有一个行业段 ⇒ **贵州茅台这类完全没有概念**，是数据本身的限制，
       不是 bug。第 3 源由调用方通过 `_em_boards_disk_cached` 按需传入（逐只接口，
       只补命中票；见 `_scan_breakout`）。
    """
    if not isinstance(info, dict):
        return []
    out, seen = [], set()

    def _add(x):
        x = str(x).strip()
        if x and x not in seen:
            seen.add(x)
            out.append(x)

    for x in _concept_concepts(info).split("|"):
        _add(x)
    ind = _stock_industry(info)
    for p in str(info.get("sector") or "").split("/")[1:]:
        p = p.strip()
        if not p or p.endswith("板块") or p in ind or p.endswith(("Ⅰ", "Ⅱ", "Ⅲ")):
            continue
        _add(p)
    # 第 3 源：离线两源全空时，东财「所属板块」里 kind=="概念" 的板块名
    if not out and em_boards:
        for b in em_boards:
            if not isinstance(b, dict) or b.get("kind") != "概念":
                continue
            nm = str(b.get("name") or "").strip()
            if nm.endswith("概念"):
                nm = nm[:-2].strip()
            if not nm or nm.endswith("板块") or nm in ind or nm.endswith(("Ⅰ", "Ⅱ", "Ⅲ")):
                continue
            _add(nm)
    return out


def _clean(obj):
    """递归清洗为 JSON 可序列化类型：nan/inf -> None，numpy 标量 -> 原生。"""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def _load_json(fp, default=None):
    try:
        with open(fp, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _tail_last_json_line(fp, max_bytes=65536):
    """读 jsonl 的**最后一条完整行**并解析（只读尾块，禁整文件读）。

    heartbeat_*.jsonl 单文件 1~4MB 且逐分钟追加，只取当日末条心跳时整文件读会拖慢
    pywebview 串行主线程。此处 seek 到末尾读 max_bytes，丢弃首个不完整行（除非恰好从行首开始），
    返回最后一条能 json.loads 的行；失败返回 None。
    """
    try:
        with open(fp, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            start = max(0, size - int(max_bytes))
            f.seek(start)
            buf = f.read()
    except Exception:
        return None
    text = buf.decode("utf-8", "replace")
    if start > 0:
        nl = text.find("\n")
        if nl < 0:
            return None
        text = text[nl + 1:]
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _parse_jsonl_text(text):
    """jsonl 文本 → dict 行列表（跳过空行/坏行），与 load_live 原全量读的解析口径一致。"""
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def _tail_decision_rows(fp, chunk_bytes=524288):
    """P0-1：decision_trace 尾部读（load_live 10s 轮询热路径，禁整文件读）。

    load_live 的结果尾部由「非HOLD + 近阈HOLD + 全部HOLD」拼接后取 [-20:] 构成：
    当文件里 HOLD 行 ≥20 时，结果**恰为最后 20 条 HOLD 行**，与靠前的非HOLD/近阈行无关。
    因此尾块（默认 512KB）内只要数出 ≥20 条 HOLD 行，用尾块算出的结果与全量读**完全一致**；
    否则（早盘文件还小、或尾块 HOLD 不足 20 条）回退全量读，保证返回契约逐字节不变。
    """
    try:
        size = fp.stat().st_size
        if size <= 0:
            return []
        with open(fp, "rb") as f:
            if size <= chunk_bytes:          # 小文件直接全读（≡原逻辑）
                return _parse_jsonl_text(f.read().decode("utf-8", "replace"))
            f.seek(size - chunk_bytes)
            buf = f.read()
        text = buf.decode("utf-8", "replace")
        nl = text.find("\n")
        if nl < 0:                            # 尾块内没有一条完整行 → 回退全量读
            raise ValueError("no full line in tail chunk")
        rows = _parse_jsonl_text(text[nl + 1:])
        n_hold = sum(1 for r in rows if r.get("decision") == "HOLD")
        if n_hold >= 20:                      # 尾块已足够复现「最后 20 条 HOLD」⇒ 与全量读等价
            return rows
    except Exception:
        _swallow("gui._tail_decision_rows")  # 原裸 pass：计数化（P1-6），行为等价
    # 回退：全量读（仅早盘/异常时触发）
    try:
        with open(fp, encoding="utf-8") as f:
            return _parse_jsonl_text(f.read())
    except Exception:
        return []


# ---- K线弹窗「30分/60分」分时取数（2026-10-04）----
# 在线走 tushare **原生** freq；不复用 divergence._resample_minutes（它用 dt.floor，
# A股午休会把 60min 桶错位）。无 token / 超频 → 回退本地 tushare_mins 缓存（零网络）。
# 内存按「30 分钟时段」缓存：同一时段内秒回，跨时段自动重取。
_MIN_BARS_DIR = BASE / "t_io" / "cache" / "tushare_mins"
_MIN_BARS_CACHE: dict = {}
_MIN_BARS_LOCK = threading.Lock()
MIN_BARS_KEEP = 320                                    # 计算口径保留根数（OB 体检/历史判定热路径）
_MIN_BARS_DAYS = {"5min": 40, "10min": 45, "30min": 70, "60min": 130, "120min": 260}
#                                                          ↑ 自然日：够 320 根（48/日、24/日、8/日、4/日）
# 10min：**tushare 无原生 10min** ⇒ 由 5min 合成（复用仓位结构层同一个
# `position_structure.resample_5min_to_10min`，保证 K 线与结构层 10min 口径一致）。

# ── 图表展示档深度（2026-10-30，仅 K 线弹窗取数链用）──────────────────────────
# owner：5/10 分钟图要能回看**近 3 个月**（≈65 交易日：5min ≈ 48 根/日 × 65 ≈ 3120，
# 10min ≈ 24 根/日 × 65 ≈ 1560）。30/60min 维持 320（与 MIN_BARS_KEEP 相同，行为不变）。
# ⚠️ 为什么单独一张表、不改 MIN_BARS_KEEP：后者被**计算热路径**复用
#    （`_m30_bars_cache_only` / `_min_bars_asof` 等的 tail 截断），那里变深会拖慢体检。
#    而 `_fetch_min_bars` 的 5/10min 调用方**全部是**图表路径（弹窗建图 / 实时尾 /
#    10min 合成兜底），已逐处核实（2026-10-30），故在 `_fetch_min_bars` 尾部按本表加深。
MIN_BARS_CHART = {"5min": 3200, "10min": 1600, "30min": 320, "60min": 320, "120min": 320}
# 历史深度来源：磁盘 plain+_d540 合并档；不足时**一次性** tushare 补 95 自然日（≈65 交易日）。
# 只列 5min —— 10min 严禁单独请求 tushare（无此 freq），由深 5min 合成。
_MIN_CHART_DEEP_DAYS = {"5min": 95}

# K 线弹窗的分钟档 **单一真源**（2026-10-20 加 5 分档）。
# ⚠️ 档位清单只在这里写一次：payload 键、按需取数、strip/keep 白名单、版本签名、周期校验
#    全从这三张表取。原来同一个元组 `("min10","min30","min60")` 在 6 处各写一份，
#    加一档就得改 6 遍、漏一处就是"某个 Tab 永远空白"（10min 合成 bug 就是这么卡了两天）。
_MIN_PERIODS = ("min5", "min10", "min30", "min60", "min120")
_MIN_PERIOD_FREQ = {"min5": "5min", "min10": "10min", "min30": "30min", "min60": "60min",
                      "min120": "120min"}
_MIN_PERIOD_MINUTES = {"min5": 5, "min10": 10, "min30": 30, "min60": 60, "min120": 120}

# ── tushare 分钟线的熔断（2026-10-18，GUI 卡死专项）──────────────────────────
# 卡死栈实测：`refresh_ob_m30` 的 3 个 worker 同时卡在 tushare 的
# `socket.getaddrinfo`（DNS 解析**不受 requests 的 timeout 约束**），叠加 tushare 默认
# 30s 超时 + 3 次重试 ⇒ 单只可挂 90s+，界面心跳被拖停。处置：①腾讯优先（见
# `_fetch_min_bars`）；②tushare 调用放守护线程里**硬等 8s**；③失败/超时/过慢 ⇒ 冷却 5 分钟。
_TUSHARE_MIN_COOLDOWN_S = 300.0
_TUSHARE_MIN_STATE = {"until": 0.0}
_TUSHARE_MIN_LOCK = threading.Lock()

# ---- 盘中实时 K 线（2026-10-17）----
# 前端在弹窗打开期间每 3s 调 `load_chart_realtime`；整图 10s 轮询也会撞进来。
# 2 秒内同 (code, period) 只打一次网络（腾讯 mkline + 快照 ≈0.1~0.3s）。
# 2026-10-18：改为 **SWR**（`load_chart_realtime` 只读缓存、后台线程算）——
#   真实进程里这个入口原要 1.5~3.0s（`gui_slow_calls.log`），每 3s 投递一次会拖死
#   pywebview 的串行 `evaluate_js`。_CHART_LIVE_STATE 记录每个键是否已有 worker 在跑。
_CHART_LIVE_TTL = 1.2           # 2026-10-19：持仓 K 线 2s 一拉 ⇒ TTL 必须 <2s 才能每拉都刷新
_CHART_LIVE_MIN_KICK = 0.8      # 两次后台刷新之间的最小间隔（防抖）
# 2026-10-20：10 分钟图盘中按 1s 轮询（owner 重点盯的周期）⇒ SWR 也要更短，
# 否则 1s 的请求一直吃同一个缓存帧。10/30/60 分统一用这组更短的阈值。
# 2026-10-20 二轮（owner：5/10 分要「极其实时」）：worker 拆成**并行两跳**后实测
# 从 ~270ms 降到 ~200ms，故 TTL/kick 再收紧到 0.4/0.35，配合前端 0.5s 轮询 ⇒ 约 2 帧/秒。
_CHART_LIVE_TTL_MINUTE = 0.4
_CHART_LIVE_MIN_KICK_MINUTE = 0.35
_CHART_LIVE_CACHE: dict = {}
_CHART_LIVE_STATE: dict = {}
_CHART_LIVE_LOCK = threading.Lock()
_CHART_LIVE_MAX = 200

# ---- 多窗口看盘的**轻量帧**缓存（2026-10-21）----
# 六宫格不复用单图的实时尾：那条现在建立在 3 个月深档（近 3000 根）上，~1s/只，
# 6 只并发全卡 GIL ⇒ 一帧几十秒，界面上就是"K 线几乎不更新"。这里另开一套只算
# K 线/MA5/成交额（120 根）。
# P1-8（2026-10-25）：TTL 4.0 → 4.6。前端 mwTick 现为 2s 一跳（2026-12-21，
# app.js MW_PERIOD_MS=2000）；K 线帧 TTL 保持 4.6s 隔拍重算，现价另走快速价格通道
# （_MW_QUOTE_FRESH_AGE=1.5s / 后台 1.0s 单飞刷新），不再等 K 线帧。
_MW_CACHE: dict = {}
_MW_RUN: dict = {}
_MW_LOCK = threading.Lock()
# 2026-12-16 GUI 卡死（冷启动 + 开多窗口）：6~9 格同时踢 `_mw_worker`（各自 pandas + 网络），
# 14:20:47 dump 里 6 个 `_mw_worker` 同时在 `_fetch_live_quote`。全局限制多窗口计算并发。
# 2026-12-16 晚：2 个名额让 9 格切换/刷新要排 5 波（owner：切 2×2/3×3/3×2 更新很慢）⇒ 放宽到 4；
# 配合前端布局切换不重建 + warming 600ms 快补拍。
_MW_SEM = threading.BoundedSemaphore(4)
_MW_TTL = 4.6
# 2026-11-05：**非交易时段**放宽到 60s —— 盘前/盘后分钟线不会变，4.6s 一次全量取数
# （6 只 × 网络）纯属白烧，还会和 GUI 的其它计算抢 GIL、把 pywebview 返回通道堵死。
_MW_TTL_QUIET = 60.0
_MW_TTL_AUCTION = 10.0     # 09:15-09:30 集合竞价：价格在动、K 线不动 ⇒ 别用 60s，也别 4.6s
# 2026-12-21 owner「能不能再快些」：多窗口现价独立于 K 线帧（帧仍 4.6s 重算）
# 前端 4s→2s 轮询；快速价格展示允许 15s 旧值兜底，超过 1.5s 就触发后台刷新，
# 后台单飞最小间隔 1.0s（< 2s 轮询，保证每拍能刷到新价；旧值 2.0s 会与 2s 轮询错拍漏拍）。
_MW_QUOTE_FRESH_AGE = 1.5
_MW_QUOTE_DISPLAY_AGE = 15.0
_MW_QUOTE_MIN_INTERVAL = 1.0

def _mw_ttl_now() -> float:
    """当前该用的分钟帧 TTL（交易 4.6s / 竞价 10s / 其余 60s）。"""
    now = datetime.now()
    try:
        from core.hunter_poll import in_trading_hours
        if in_trading_hours(now):
            return _MW_TTL
    except Exception:
        return _MW_TTL
    hm = now.strftime("%H:%M")
    if "09:15" <= hm < "09:30":
        return _MW_TTL_AUCTION
    return _MW_TTL_QUIET


def _slim_if_same(frame, known_sig):
    """前端已持有同一帧（`known_sig` == 帧的 sig）⇒ **不重复传序列**。

    一帧分钟序列实测 **102 KB**；5/10 分按 0.5s 轮询时，行情没动的每一跳都在把同样的
    100KB 塞过 pywebview 的串行 `evaluate_js`。这里只回 sig/quote（<1KB），前端拿到
    `unchanged=true` 就跳过重画 —— 传输量在静止时降两个数量级。
    没有 `known_sig`（老前端/刚切周期）就照旧回整帧，行为完全兼容。
    """
    if not known_sig or not frame:
        return frame
    if str(known_sig) != str(frame.get("sig") or ""):
        return frame
    o = {k: v for k, v in frame.items() if k != "series"}
    o["series"] = None
    o["unchanged"] = True
    return o

# ---- 手动盘「K线速查」：名称/代码 → 标的（2026-10-18）----
# 本地名称表（概念 5382 + NAMES + 持仓）600s 缓存；在线搜索（腾讯 smartbox）结果 600s 缓存
# （空结果只缓存 60s，网络抖动后能快速重试）。
_SEARCH_CACHE: dict = {}
_SEARCH_CACHE_TTL = 600.0
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE_MAX = 200
_INSTRUMENT_NAMES = {"ts": 0.0, "map": {}}
_INSTRUMENT_NAMES_TTL = 600.0
_INSTRUMENT_NAMES_LOCK = threading.Lock()

# ---- 东财请求 60s 负缓存（2026-11-22 P1-6）----
# push2his/push2delay/push2 间歇风控时，原来每个请求点都各自重试（8 次 × 6~10s），
#  GUI 线程被白等拖死。连续失败记一笔，60s 内同一 key 直接走兜底、不再重试。
_EM_NEG: dict = {}
_EM_NEG_LOCK = threading.Lock()
_EM_NEG_TTL = 60.0


def _em_neg_fresh(key):
    """东财负缓存命中（60s 内失败过）→ True。"""
    with _EM_NEG_LOCK:
        ts = _EM_NEG.get(key)
    return ts is not None and (_time_mod.time() - ts) < _EM_NEG_TTL


def _em_neg_store(key):
    with _EM_NEG_LOCK:
        if len(_EM_NEG) > 500:
            _EM_NEG.clear()
        _EM_NEG[key] = _time_mod.time()

# ---- 持仓体检（OB）30 分钟快照层（2026-10-09）----
# 背景：体检表趋势/背离/风险提醒改用 30min 口径。`load_ob_analysis` 跑在 pywebview 串行主线程，
# 任何网络调用都会冻界面 ⇒ 该层**只读磁盘/内存缓存**（零网络），由后台按 30 分钟时段预热。
_M30_OB_ENABLED = True                                 # 回滚开关：False ⇒ 体检表退回日线口径
_OB_M30_STATE: dict = {}                               # 刷新守护线程幂等标记 {"started": bool}
_DIAG_REPORTER_STATE: dict = {}                        # 吞点计数落盘线程幂等标记 {"started": bool}（P1-6）
# 磁盘预热单飞（2026-10-18）：OB 表发现当前 slot 未热时按需补算（零网络）。
# 背景：`start_ob_m30_refresher` 的**在线**刷新已改成只在交易时段跑；周末/盘后 slot 每 30 分钟
# 变一次而没人填充 ⇒ 体检表「30min 判定」永远停在「计算中」（owner 截图 2026-10-18）。
_OB_M30_DISK_WARM: dict = {"running": False, "slot": None}
_OB_M30_DISK_LOCK = threading.Lock()
# 在线按需补（2026-10-30）：当前 slot 未热且**允许出网**时，用腾讯拉当日 bars，单飞、按 slot 去重。
# 背景：磁盘 30min 实测整体停在上一交易日（2026-10-30 12:35 抽查 600362/002176/300054 全部
# 只到 10-29 15:00）⇒ 午休重启 GUI 后全表「⚠旧」。详见 `_m30_online_allowed`。
_OB_M30_ONLINE_WARM: dict = {"running": False, "slot": None}
_OB_M30_ONLINE_LOCK = threading.Lock()
_M30_SNAP_CACHE: dict = {}                             # {f"{base}_{slot}": snapshot}
_M30_SNAP_LOCK = threading.Lock()
_M30_SNAP_MAX = 2000                                   # 无界增长防护
_M30_MIN_BARS = 60                                     # == Trend30Config.min_bars / m30_features.MIN_BARS
_M30_DISPLAY_MAX_GAP_DAYS = 12                         # 与 chart_cache.MAX_DISPLAY_GAP_DAYS 一致

# ---- 建仓信号扫描「30min 判定」列（2026-10-09）----
# 与体检表**同口径**（`m30_features.verdict_from_features`），但判定只用 feats+div、**不用 trend**
# ⇒ 跳过 trend30 状态机（~300ms/只），只算顶部特征+背离（~17ms/只）。整池 ~53 只 ≈ 0.9s（后台）。
# 独立缓存（键 {code}_{slot}），与体检表的全量快照 `_M30_SNAP_CACHE` 互不覆盖。
_PB_M30_CACHE: dict = {}
_PB_M30_LOCK = threading.Lock()
_PB_M30_MAX = 3000
_PB_M30_WARM: dict = {"slot": None, "queued": set(), "running": False}   # 按 code 排队（原"每时段一轮"闸会被建仓表 10s 轮询抢走 ⇒ 风向标 30min 判定整列卡 ⏳ 30min）
_PB_M30_WARM_LOCK = threading.Lock()
_PB_M30_QUEUE_MAX = 500                              # 单槽位排队上限（风向标 ~323 只 + 建仓池）

# ---- 市场风向标「重列」的 SWR 缓存（2026-10-13）----
# 88 只 × `_hunter_build_conformance` ≈ 4.8s，**绝不能在 pywebview 主线程同步算**（见
# `load_market_beacon` 的注释）。首帧只给轻列、重列后台算完落这里、前端短轮询补齐。
# key = (数据日, 代表股元组)；换板块/换日自然失配 ⇒ 重算。
_BEACON_ENRICH: dict = {"key": None, "ts": 0.0, "rows": None, "running": False}
# 骨架（成分/涨幅/分档）SWR：全部板块要读 ~1300 个日线缓存 ≈6s ⇒ 同样后台算
_BEACON_SKELETON: dict = {"key": None, "ts": 0.0, "val": None, "running": False}
_BEACON_LOCK = threading.Lock()
# 组包产物记忆化（2026-11-22 P1-2）：骨架/重列两级 SWR 之后，主线程每拍还要
# ~34 板块 × ~270 行逐行 update + _pb_struct_get/_m30_verdict_pb + tags 映射 + _clean
# 深递归（200~400KB，慢日志 13,785 次 avg 1.8s）。按指纹键（骨架ts/重列ts/tags ts/
# 30min 时段/结构&m30 缓存预热进度）记忆化：指纹没变直接回上次组包结果。
# ver = 指纹摘要，供前端版本握手（传 client_ver 且未变 ⇒ 只回 {"unchanged": true}）。
_BEACON_PKG: dict = {"ver": None, "payload": None, "key": None, "ts": 0.0}
_BEACON_PKG_LOCK = threading.Lock()
# 标签过期时只踢后台刷新（2026-12-07）：原来在 `load_market_beacon` 的 js_api 线程上
# 同步调 `load_stock_tags_batch(all_codes)`。风向标行数已到 1592，那个函数即使返回旧缓存
# 也要为每只算 ma5_streak / 结构映射，实测 >20s ⇒ 前端 api_timeout 整包丢弃
# （2026-12-07 09:32~10:19 连续 18 次）；面板永远停在旧 payload。改为后台单飞 + 节流。
_BEACON_TAGS_KICK: dict = {"running": False, "ts": 0.0}
_BEACON_TAGS_KICK_MIN_INTERVAL = 120.0
# 成分股 涨幅/成交额 的 mtime 缓存（见 load_market_beacon 内 _daily_stats 的注释）
_BEACON_STATS: dict = {}
# 风向标全市场批量快照的内存缓存（2026-12-07）：骨架每 90s 重算一次，若每次都
# `quote_bus.get_quotes(5000+)` 会把总线共享档来回淘汰。原 120s 复用，但板块实时均涨跌
# （rt_avg，2026-12-11 owner 要实时排名）跟着这批涨跌走 ⇒ 降到 60s 让排名 1 分钟内跟上。
_BEACON_QUOTE_MEM: dict = {"ts": 0.0, "stats": {}}
_BEACON_QUOTE_MEM_TTL = 60.0
# 猎手最近一轮结果里的 build_* 字段缓存：风向标重列 ~1000 行逐只重算 conformance
# 要 1~3 分钟（且 120s TTL 跑完即过期）。猎手每 30min 已把这些字段算好落盘，直接复用；
# 只有不在结果里的票才现算。键 = 文件 mtime，猎手一跑自动失效。
_HUNTER_RESULT_BUILD: dict = {"mtime": None, "date": None, "map": {}}


def _hunter_result_build_map() -> dict:
    fp = STATE_DIR / "hunter_run_result.json"
    try:
        mt = fp.stat().st_mtime_ns
    except OSError:
        return {}
    if _HUNTER_RESULT_BUILD.get("mtime") == mt:
        return _HUNTER_RESULT_BUILD.get("map") or {}
    out = {}
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        res = d.get("result") or {}
        for rows in (res.get("sector_stocks") or {}).values():
            for r in rows or []:
                c = str((r or {}).get("code") or "")
                if c:
                    out[c] = r
        _HUNTER_RESULT_BUILD.update({"mtime": mt, "date": str(d.get("date") or ""),
                                     "map": out})
    except Exception:
        _swallow("gui._hunter_result_build_map")
    return _HUNTER_RESULT_BUILD.get("map") or {}
# `poll_live_bundle` 的常驻小线程池（2026-12-07）：原先每 10s 新建 9 个线程再销毁，
# pywebview 的每次 js_api 调用都要在 UI 线程 `Thread.start()`，线程 churn 本身就是延迟源。
_BUNDLE_EX = None
_BUNDLE_EX_LOCK = threading.Lock()


def _bundle_executor():
    global _BUNDLE_EX
    with _BUNDLE_EX_LOCK:
        if _BUNDLE_EX is None:
            from concurrent.futures import ThreadPoolExecutor as _TPE
            _BUNDLE_EX = _TPE(max_workers=9, thread_name_prefix="pollbundle")
    return _BUNDLE_EX
# 历史日「30min 判定」（2026-10-10）：键 {base}_{date}，值 = {level,label,reason,asof} 或 None。
# 由「扫描该日」时从**磁盘 30min 缓存**截到该日预算好（零网络），load_day 浏览历史只回填、不现算。
_PB_M30_HIST: dict = {}
_PB_M30_HIST_LOCK = threading.Lock()
_PB_M30_HIST_MAX = 5000

# ---- 建仓信号扫描「仓位结构」列（2026-10-11）----
# 30min/10min **结构参考**（止损位/阻力/补仓三档/阶段/中期方向），供**仓位管理**用。
# ⚠️ 不是买卖信号：本层模块 `core/position_structure.py` 已实测——机械按"阶段2加仓/阶段3减仓"
#    做仓位择时的纯择时贡献不显著，唯一有证据的是"破位后在**下档支撑**挂限价补仓"。
# 取数与纪律完全沿用「30min 判定」列：**后台预热 + 按 30min 时段缓存，主线程零计算零网络**
# （pywebview 串行主线程，任何网络都会冻界面）。数据源 = tushare 5min(→10min)/30min + 日线。
_PB_STRUCT_CACHE: dict = {}
_PB_STRUCT_LOCK = threading.Lock()

# ---- 后台「纯 pandas」批活的全局限额（2026-10-22）----------------------------------
# 实测（20:37 哨兵栈）：GUI 进程 106% 单核、7 个线程同时在 `_one`（仓位结构预热 4 + 标签批 3），
# 而 pywebview 的 UI 线程**每处理一个 js_api 调用都要 `Thread.start()` 并等新线程被调度**
# —— 这种 GIL 争用下它会长时间拿不到时间片，界面上就是"点什么都没反应"，可 CPU 只有 1 核。
# 本机 4 物理核；把**这两类批活合计**压到最多 2 个并发（原来最高 7），给 UI 线程让出 CPU。
# 代价：批活墙钟≈翻倍（都是懒加载列，晚几秒自填，前端本就轮询补齐）。
_BG_PANDAS_MAX = 2
_BG_PANDAS_SEM = threading.BoundedSemaphore(_BG_PANDAS_MAX)
_PB_STRUCT_MAX = 3000
# 预热队列（2026-10-13 改造）：原来是「全局每 30min 时段只放一轮」的闸 —— 建仓表 10s 轮询
# 总是先抢到名额，OB 表/风向标的预热请求同一时段内被静默丢弃 ⇒ 结构列最长卡 30 分钟。
# 改为按 code 排队：槽位内去重、worker 循环分批排干（每轮 ≤_PB_STRUCT_POOL_MAX、2 线程）。
_PB_STRUCT_WARM: dict = {"slot": None, "queued": set(), "running": False}
_PB_STRUCT_WARM_LOCK = threading.Lock()
_PB_STRUCT_QUEUE_MAX = 240                              # 单槽位排队上限（防误传全池打爆 tushare）
# 历史日「仓位结构」：键 {base}_{date}。由「扫描该日」时**纯磁盘、零网络**截到该日预算好。
_PB_STRUCT_HIST: dict = {}
_PB_STRUCT_HIST_LOCK = threading.Lock()
_PB_STRUCT_HIST_MAX = 5000
_PB_STRUCT_POOL_MAX = 60                                # 单轮预热标的数上限（防误传全池打爆 tushare）

# ---- P0-2：_agg_position_builder 整文件指纹缓存（refresh_pb 10s 轮询热路径）-----------
# 原实现每次轮询都 open().read().splitlines() 全量解析 position_builder_{date}.jsonl
# （单调增长，越到尾盘越卡），外加 watchlist_buy.json / holdings_manual.json / holdings_auto.json
# 三次 _load_json。改为按 4 个文件的 (mtime, size) 元组做指纹：任一变化才重算，否则返回上次结果。
# 缓存 key 含 date ⇒ 跨天天然失效；命中/写入都走 deepcopy，隔绝调用方对 rows 的原位改写。
_PB_AGG_CACHE: dict = {}         # (date, filter_high_confidence) -> (fingerprint, deepcopy(result))
_PB_AGG_LOCK = threading.Lock()


def _file_sig(p):
    """(mtime, size) 指纹；文件不存在/ stat 失败返回 None（None 本身也是合法指纹位）。"""
    try:
        st = os.stat(p)
        return (st.st_mtime, st.st_size)
    except Exception:
        return None

# ---- 当日「均线回站」+ 突破时刻（2026-10-23 owner）----------------------------------
# 「建仓信号扫描 / 持仓 30 分钟风险体检 / 异常监控池」三张表共用这一份缓存：
#   某只票**当日**刚站上 5/10/20/30/60 日线 → 给出**突破的那一分钟**。
# 口径见 `core/ma_reclaim.reclaim_today`（与 `ma5_state` 逐字同源，只是周期可变）；
# 时刻用**今日 5min bar** 逐根回放（腾讯 m5，含未收盘根，约 100~300ms/只）
# ⇒ 必须后台预热，主线程只读缓存（pywebview 主线程任何网络/重活都会冻界面）。
_MA_RC_CACHE: dict = {}          # code -> {"date":..., "ts":..., "ma": {period: {time,ma,dev_pct}}}
_MA_RC_LOCK = threading.Lock()
_MA_RC_WARM: dict = {"queued": set(), "running": False}
_MA_RC_WARM_LOCK = threading.Lock()
_MA_RC_TTL = 120.0               # 盘中 120s；收盘后 6h（分钟已定稿）
_MA_RC_QUEUE_MAX = 300
_MA_RC_ERR_TTL = 600.0           # 取数失败（停牌/北交所无分时/网络）的负缓存：10 分钟就重试，
                                 # 别用 6 小时把一列永久钉成「—」（那是"收盘后 TTL"的副作用）


def _ma_rc_fresh(rec, date, now, ttl):
    """缓存条目是否可用：同一日期 + 未过期；**失败条目**用更短的 `_MA_RC_ERR_TTL`。"""
    if not rec or rec.get("date") != date:
        return False
    cap = _MA_RC_ERR_TTL if rec.get("err") else ttl
    return (now - rec.get("ts", 0)) < cap



def _min_bars_ts_code(code):
    """6 位股票/指数码 → tushare ts_code（sh000001→000001.SH）。
    不复用 divergence._ts_code：它不认 sh/sz 前缀（指数会拼错），且有其它调用方。"""
    c = str(code).split("_")[0]
    pre = c[:2].lower()
    if pre in ("sh", "sz", "bj") and c[2:].isdigit():
        return c[2:] + "." + {"sh": "SH", "sz": "SZ", "bj": "BJ"}[pre]
    if len(c) == 9 and c[3] == "." and c[:3].isdigit():       # 已是 ts_code 形式
        return c.upper()
    if len(c) == 6 and c.isdigit():
        ex = "SH" if c[0] in "56" else ("BJ" if c[0] in "48" else "SZ")
        return f"{c}.{ex}"
    return ""


def _min_bars_slot():
    """当前 30 分钟时段键（跨时段才重取）。"""
    now = datetime.now()
    return now.strftime("%Y-%m-%d %H:") + ("00" if now.minute < 30 else "30")


def _postclose_finalize_window(now=None):
    """盘后补刷窗口 **15:30–16:30**（2026-10-28，owner 报「赛微电子低位却提示减仓/避高」）。

    机理：末根 15:00 的 30min bar 要到 **15:30** 才算收盘（`drop_forming_bar` 按 bar_time+30min
    判）。而 `_min_bars_slot()` 一过 15:30 就翻到新键 ⇒ 旧键的快照作废 ⇒
    `_kick_ob_m30_disk` 用**磁盘**分钟线补算，而磁盘 30min 缓存实测**整体停在上一交易日**
    （2026-10-28 15:00 抽查 300456/600362/002176/300054 全部只到 10-27）
    ⇒ 体检表 15:30 之后显示的是**昨天的**顶部特征（那就是那条"低位票要求减仓"的来源）。

    `refresh_ob_m30`（在线）原来只在 09:15-11:35 / 12:55-15:05 跑，收盘后永远不修正。
    这里放开一个补刷窗，让 15:00 那根真收盘后重算一次。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return "15:30" <= hm <= "16:30"


def _in_trading_session(now=None):
    """**粗口径**交易时段（含 09:15 竞价与 15:05 收盘后缓冲）。

    ⚠️ 只用来选**缓存策略/取数源**，不是交易闸 —— 误判的代价只是"多打一次网络"
    或"少打一次网络"，不会影响任何下单语义。周末/节假日一律 False（节假日会被判成
    交易日，代价同样只是一次空请求）。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return ("09:15" <= hm <= "11:35") or ("12:55" <= hm <= "15:05")


def _m30_online_allowed(now=None):
    """30min 快照允许**出网**的时段（2026-10-30，owner 报「30min判定整列显示⚠旧」）。

    原 `refresh_ob_m30` 只在 `_in_trading_session()`（09:15–11:35 / 12:55–15:05）或
    15:30–16:30 补刷窗跑 —— **午休被排除**。于是午休重启 GUI 时没人翻新当前 slot，
    体检表退回磁盘分钟线，而磁盘 30min 实测整体停在**上一交易日**（2026-10-30 12:35 抽查
    600362/002176/300054 全部只到 10-29 15:00）⇒ 每一行都是「⚠旧」。

    午休时腾讯照常返回当日 bars（末根 11:30，12:00 之后已是完成根），拉一次即可。
    只在工作日放开（周末/节假日没有新 bar，白打网络，也是 2026-10-18 卡死后的硬约束）。
    """
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return ("09:15" <= hm <= "15:35") or _postclose_finalize_window(now)


def _minute_bucket_end(now, minutes):
    """当前**正在形成/刚完成**的分钟 K 线右端时间（A股 09:30-11:30 / 13:00-15:00）。

    2026-10-19：持仓 K 线实时性加固。腾讯的 m30/m60 序列**不一定**在每个 tick 都更新
    未收盘根的 close（观察到的行为是桶边界推进），而持仓用户盯的就是最后一根 —— 用实时
    快照把最后一根补/修成当前价格，见 `_patch_forming_minute_bar`。
    返回 datetime；09:30 前返回 None；午休返回 11:30；收盘后返回 15:00。
    """
    minutes = max(1, int(minutes))
    am0 = now.replace(hour=9, minute=30, second=0, microsecond=0)
    am1 = now.replace(hour=11, minute=30, second=0, microsecond=0)
    pm0 = now.replace(hour=13, minute=0, second=0, microsecond=0)
    pm1 = now.replace(hour=15, minute=0, second=0, microsecond=0)
    if now < am0:
        return None
    if now > pm1:
        return pm1
    if am1 < now < pm0:
        return am1

    def _ceil(base, t):
        elapsed = (t - base).total_seconds() / 60.0
        k = int(math.ceil(elapsed / minutes - 1e-9))
        k = max(1, min(k, 120 // minutes))
        return base + timedelta(minutes=k * minutes)

    return _ceil(am0, now) if now <= am1 else _ceil(pm0, now)


def _patch_forming_minute_bar(df, minutes, quote, now):
    """用实时快照把分钟 K 线的**最后一根**修正/补齐为当前正在形成的 bar。

    · 末根时间 == 当前桶 ⇒ 修正 close/high/low（不动 volume，快照只有当日累计量）；
    · 末根时间 < 当前桶 ⇒ 补一根 O=上一根收盘（当日首根用当日开盘）、C=现价、H/L=max/min(O,C)、量=0。
    只在 `quote.ts_date == 今天` 时动手（休市/节假日不造根）。失败原样返回。
    """
    import pandas as pd
    if df is None or getattr(df, "empty", True):
        return df
    if not quote or not quote.get("price"):
        return df
    today = now.strftime("%Y-%m-%d")
    if str(quote.get("ts_date") or "") != today:
        return df
    px = float(quote.get("price") or 0)
    if px <= 0:
        return df
    end = _minute_bucket_end(now, minutes)
    if end is None:
        return df
    _end = pd.Timestamp(end)
    last_t = pd.Timestamp(df["time"].iloc[-1])
    if last_t >= _end:
        if str(last_t)[:10] == today:
            _i = df.index[-1]
            _c = float(df.at[_i, "close"])
            df.at[_i, "close"] = px
            df.at[_i, "high"] = max(float(df.at[_i, "high"]), px, _c)
            df.at[_i, "low"] = min(float(df.at[_i, "low"]), px, _c)
        return df
    if str(last_t)[:10] == today:
        op = float(df["close"].iloc[-1])
    else:
        op = float(quote.get("open") or px)
    row = {"time": _end, "open": op, "high": max(op, px), "low": min(op, px),
           "close": px, "volume": 0.0}
    return pd.concat([df, pd.DataFrame([row])], ignore_index=True)


def _min_bars_slot_live(now=None):
    """**盘中**的分钟线缓存键：10 秒一档（原 30 分钟一档会让分钟 K 线在盘中冻住半小时）。

    只给 `_fetch_min_bars`（K 线弹窗的在线路径）用；体检/热身那条离线路径仍用
    `_min_bars_slot` 的 30 分钟语义（它靠跨时段来触发重算，绝不能被改成 10 秒）。
    """
    now = now or datetime.now()
    return now.strftime("%Y-%m-%d %H:%M:") + f"{now.second // 10}0"


def _norm_min_bars(df):
    """统一分时帧列名/类型/排序；缺列或空 → 空 DataFrame。"""
    import pandas as pd
    if df is None or getattr(df, "empty", True):
        return pd.DataFrame()
    df = df.rename(columns={"trade_time": "time", "vol": "volume", "date": "time"})
    need = {"time", "open", "high", "low", "close", "volume"}
    if not need.issubset(df.columns):
        return pd.DataFrame()
    df = df[["time", "open", "high", "low", "close", "volume"]].copy()
    df["time"] = pd.to_datetime(df["time"], errors="coerce")
    df = df.dropna(subset=["time"]).sort_values("time").drop_duplicates(subset=["time"])
    return df.reset_index(drop=True)


# K 线图显示的均线周期（2026-11-20 owner：「均线用斐波那契数列 5 13 21 34 55 …」）：
# 全部为斐波那契；**233 替代原 365 作「年线」**（前端青色虚线），再补一条 **610** 长线
# （2026-11-20 owner：「365 换 233，另加 610」）。610 需要 ≥610 根日线才出数。
# 2026-12-05 owner：「K线图要显示144日均线」⇒ 在 89 与 233 之间插入 **144**（第 7 条）。
# ⚠️ 这是**图表展示口径**；仓位结构/量比/MA20占比/站上365日线占比等业务口径不变，别混。
# ⚠️ 顺序即前端 MA_PERIODS 的下标；改这里必须同步 web/app.js 并 bump 图表 payload schema
#    （core.chart_cache.schema 5→6），否则旧档只有 8 条 ma，144 会缺位。
_CHART_MA_PERIODS = (5, 13, 21, 34, 55, 89, 144, 233, 610)


def _calc_ma_and_indicators(d):
    """MA(_CHART_MA_PERIODS 条)/MACD/RSI(Wilder)/BOLL。2026-10-04 从 _build_chart_from_df 的嵌套函数抽出，
    供 K线 payload 缓存「仅补日线末根」时复用（避免整图重建）。"""
    d = d.copy()
    for n in _CHART_MA_PERIODS:
        d[f"ma{n}"] = d["close"].rolling(n).mean()
    ema12 = d["close"].ewm(span=12, adjust=False).mean()
    ema26 = d["close"].ewm(span=26, adjust=False).mean()
    d["dif"] = ema12 - ema26
    d["dea"] = d["dif"].ewm(span=9, adjust=False).mean()
    d["macd_hist"] = (d["dif"] - d["dea"]) * 2
    from analysis.indicators import wilder_rsi as _wilder_rsi
    d["rsi"] = _wilder_rsi(d["close"], 14)
    # 2026-12-11 owner：K 线图 RSI 也要 6/12/24 三周期（与多窗口一致）
    d["rsi6"] = _wilder_rsi(d["close"], 6)
    d["rsi12"] = _wilder_rsi(d["close"], 12)
    d["rsi24"] = _wilder_rsi(d["close"], 24)
    d["boll_mid"] = d["close"].rolling(20).mean()
    d["boll_std"] = d["close"].rolling(20).std()
    d["boll_up"] = d["boll_mid"] + 2 * d["boll_std"]
    d["boll_dn"] = d["boll_mid"] - 2 * d["boll_std"]
    return d


_DIV_SCHEMA = 2      # 2 = 2026-10-20 展示口径（周期缩放 + 柱线动量衰减）；改逻辑时 bump


def _attach_divergence(payload):
    """给 K 线 payload 增加 `divergence`：各周期顶/底背离事件（2026-10-19 owner 需求）。

    只做**标注**，不参与任何交易判定。口径复用
    `analysis.divergence.detect_divergence_events`（价格创新高/低 + MACD DIF 未创新高/低，
    含 price_excess / DIF 价区 / 摆动门槛三道过滤）。

    两类标注合并：
      1. DIF 两峰背离（`detect_divergence_events`，经典口径）；
      2. **柱线动量衰减**（`detect_hist_fade_events`，价格新高但红柱已缩短；标注「·柱」）。
     科创50 2026-06-30/07-01 属于第 2 类——标准 DIF 两峰没有背离（DIF 反而创新高）。

    ⚠️ **展示口径 ≠ 信号口径**（2026-10-19）：摆动门槛按周期缩放，见函数内 `_PROFILE`。
    信号路径（`detect_minute_divergence_detail` / 建仓表）**保持原参数不动**。

    `period_data[*].ohlc` 的顺序是 **ECharts candlestick 口径 [open, close, low, high]**。
    事件携带 `index`（该周期 dates 的下标）供前端直接画点。
    """
    # 2026-10-20 提速：payload 已是当前口径 ⇒ **先返回，连 import 都不做**。
    # 这是「打开 K 线变慢」的直接修复——之前每次缓存命中都白 import pandas+analysis.divergence
    # （冷 ~1.5s；热也会白算 6 个周期 ~56ms）。
    if payload.get("divergence_schema") == _DIV_SCHEMA and isinstance(payload.get("divergence"), dict):
        return payload
    try:
        import pandas as pd
        from analysis import divergence as _dv
    except Exception:
        payload.setdefault("divergence", {})
        return payload
    # 展示口径 ≠ 信号口径（2026-10-19 owner：「MACD 背离漏掉很多」）：
    #   · 摆动门槛 2.5×/4× 是**用分钟线标定**的；日线中位振幅 2.6~5.4% ⇒ 要求 7~22% 的
    #     逆向摆动才算「两个峰」，绝大多数真实背离被误杀（实测 000988 6→10、300475 3→8、
    #     002202 3→8）。展示时按周期缩放：日/周/月 1.0×/1.5×，分钟 1.5×/2.0×。
    #   · 周/月线根数天然少（800 日≈38 月），最小窗口按周期放宽，否则月线永远无标注。
    #   · price_excess / require_dif_zone 保持与信号口径一致（owner 2026-09-20 报 002202
    #     的「微新高」与「DIF 深负区小反弹」假阳性就是这两道闸挡掉的）。
    _PROFILE = {
        "daily":   dict(swing_mult=1.0, swing_mult_top=1.5, min_bars=40),
        "weekly":  dict(swing_mult=1.0, swing_mult_top=1.5, min_bars=30),
        "monthly": dict(swing_mult=1.0, swing_mult_top=1.5, min_bars=24),
        "min5":    dict(swing_mult=1.5, swing_mult_top=2.0, min_bars=40),
        "min10":   dict(swing_mult=1.5, swing_mult_top=2.0, min_bars=40),
        "min30":   dict(swing_mult=1.5, swing_mult_top=2.0, min_bars=40),
        "min60":   dict(swing_mult=1.5, swing_mult_top=2.0, min_bars=40),
        "min120":  dict(swing_mult=1.5, swing_mult_top=2.0, min_bars=40),
    }
    out = {}
    for name, s in (payload.get("period_data") or {}).items():
        try:
            dates = (s or {}).get("dates") or []
            ohlc = (s or {}).get("ohlc") or []
            n = min(len(dates), len(ohlc))
            _kw = _PROFILE.get(name, dict(swing_mult=1.5, swing_mult_top=2.0, min_bars=40))
            if n < int(_kw["min_bars"]):
                continue
            df = pd.DataFrame({
                "time": dates[:n],
                "open": [r[0] for r in ohlc[:n]],
                "close": [r[1] for r in ohlc[:n]],
                "low": [r[2] for r in ohlc[:n]],
                "high": [r[3] for r in ohlc[:n]],
            })
            ev = _dv.detect_divergence_events(df, **_kw)
            # 第二类：MACD 柱线动量衰减（价格新高但红柱已缩短；行情软件常用口径）。
            # 科创50 2026-06-30/07-01 就是这类——DIF 两峰对比无背离，柱峰却已回落。
            fade = _dv.detect_hist_fade_events(df)
            _by_idx = {}
            for e in ev:
                _by_idx[int(e["index"])] = {
                    "index": int(e["index"]), "time": str(e.get("time")),
                    "type": "顶" if e.get("type") == "顶" else "底",
                    "price": float(e.get("price")),
                    "consec": bool(e.get("consec")),
                    "bars_ago": int(e.get("bars_ago", 0)),
                    "dif": round(float(e.get("dif") or 0), 4),
                    "source": "dif_swing",
                }
            for e in fade:                      # 同一根已有 DIF 事件时以 DIF 为准
                _i = int(e["index"])
                if _i in _by_idx:
                    continue
                _by_idx[_i] = {
                    "index": _i, "time": str(e.get("time")),
                    "type": "顶" if e.get("type") == "顶" else "底",
                    "price": float(e.get("price")),
                    "consec": bool(e.get("consec")),
                    "bars_ago": int(e.get("bars_ago", 0)),
                    "dif": round(float(e.get("dif") or 0), 4),
                    "hist": round(float(e.get("hist") or 0), 4),
                    "source": "hist_fade",
                }
            out[name] = [_by_idx[k] for k in sorted(_by_idx)][-80:]  # 上限防 payload 过大
        except Exception:
            continue
    payload["divergence"] = out
    payload["divergence_schema"] = _DIV_SCHEMA
    return payload


def _daily_rows_before_today(code):
    """日线缓存**原始行**，只保留「已完成日」（date < 今天）。

    2026-11-06（owner 截图：多窗口跑一段时间后很多票没有日均线）：
    盘中缓存一旦写入**当天半成品根**，`chart_cache.load_daily_display` 的
    `is_unconfirmed_today_bar` 闸就会返回 None ⇒ 依赖它的日线均线 / 支撑压力 / 贴均线标记
    整批消失（指数和还没写当天根的票不受影响，所以看起来是"部分票"）。
    这些计算本来**只用已完成日**（MAn 的基准里当日由实时价代替），完全不需要那道闸。
    """
    try:
        import core.chart_cache as _cc
        _d = _load_json(_cc.daily_fp(code), {}) or {}
        _rows = _d.get("rows") or []
        _today = datetime.now().strftime("%Y-%m-%d")
        return [r for r in _rows if str(r.get("date"))[:10] < _today]
    except Exception:
        return []


def _prev_day_pct(rows, date):
    """「昨日涨幅」（%，2026-12-01 owner：选股猎手个股展开表新增列）。

    口径 = 目标日**前一交易日**的日涨跌幅：`close(昨日) / close(前一日) − 1`。
      · 目标日那根已在缓存（盘中回写实时 bar / 历史日）⇒ 昨日 = 它前面一根；
      · 盘前缓存只到昨日 ⇒ 昨日就是最后一根，取最后两根。
    纯本地日线缓存、零网络；数据不足/价格非法 ⇒ None（前端显示 —，绝不拿 0 冒充平盘）。
    """
    try:
        _rs = sorted(rows or [], key=lambda r: str(r.get("date"))[:10])
        _sub = [r for r in _rs if str(r.get("date"))[:10] <= str(date)]
        if len(_sub) < 2:
            return None
        _y = len(_sub) - 1
        if str(_sub[_y].get("date"))[:10] >= str(date):
            _y -= 1
        if _y < 1:
            return None
        _c1 = float(_sub[_y].get("close") or 0)
        _c0 = float(_sub[_y - 1].get("close") or 0)
        if _c0 <= 0 or _c1 <= 0:
            return None
        return round((_c1 / _c0 - 1) * 100, 2)
    except Exception:
        return None


def _index_code(code) -> bool:
    """带市场前缀的**指数**码（sh000001 / sz399001 / sh000300 / bj899050…）。

    裸 6 位 `000001` 是**平安银行**不是上证指数 ⇒ 只在带前缀时才判指数
    （与 `core.order_flow._index_like` 同口径）。
    """
    c = str(code).strip().lower()
    if c[:2] not in ("sh", "sz", "bj") or not c[2:].isdigit():
        return False
    _d = c[2:]
    # ⚠️ 不能只认「0000/3990」这几个前缀：沪深300=sh000300、中证500=sh000905、
    #    科创50=sh000688 都是 `000xxx`，只判 `0000` 会把它们当成个股。
    #    带前缀时：sh 的 `000…` 全是指数（沪市个股 60/68、ETF 5、债 1）；
    #    sz 的 `399…` 是指数（深市个股 00/30）；bj 的 `899…` 是指数。
    return ((c[:2] == "sh" and _d.startswith("000"))
            or (c[:2] == "sz" and _d.startswith("399"))
            or (c[:2] == "bj" and _d.startswith("899")))


def _ensure_amount(df, code=None):
    """给日线/分钟帧补 `amount`（元）—— 2026-10-20 owner：「显示成交额，我不要成交量」。

    腾讯的 K 线只有 `volume`（**手**），没有成交额字段；GM 的日线同样没有。
    用 VWAP 近似：`amount = (high+low+close)/3 × volume × 100`
    （×100 = 每股/手；本仓缓存里 688 的 volume 也已归一到手，见 provider）。
    精度：实测 688008 当日 41.36 亿 vs 东财 41.32 亿（差 0.1%），够看量能。
    已有 `amount` 列的帧原样返回（将来接入真成交额时无需改这里）。

    ⚠️ **指数不算成交额**（2026-10-21）：`× close` 对指数没有意义（点位不是股价）——
    实测上证指数 5 分钟会算出 **2.7 万亿**。指数没有 amount 就原样返回，
    前端自动回落「成交量(手)」并如实标注口径，绝不编一个假成交额。
    """
    try:
        if df is None or getattr(df, "empty", True) or "amount" in df.columns:
            return df
        if code is not None and _index_code(code):
            return df
        d = df.copy()
        _mid = (d["high"].astype(float) + d["low"].astype(float) + d["close"].astype(float)) / 3.0
        d["amount"] = _mid * d["volume"].astype(float) * 100.0
        return d
    except Exception:
        return df


def _ema_macd(closes, fast=12, slow=26, signal=9):
    """收盘价 → (DIF, DEA, HIST)。`HIST = (DIF - DEA) × 2`（国内行情软件口径）。

    与单图 `_calc_ma_and_indicators` 里的 MACD 同参数。⚠️ 多窗口只展示 120 根，
    但**必须先把完整序列喂进来**再截尾：EMA 的头几十根严重受种子影响，
    只喂 120 根算出来的 MACD 与单图对不上。
    """
    dif, dea, hist = [], [], []
    _ef = _es = _ed = None
    _kf, _ks, _kd = 2.0 / (fast + 1), 2.0 / (slow + 1), 2.0 / (signal + 1)
    for c in closes:
        _ef = c if _ef is None else c * _kf + _ef * (1 - _kf)
        _es = c if _es is None else c * _ks + _es * (1 - _ks)
        _d = _ef - _es
        _ed = _d if _ed is None else _d * _kd + _ed * (1 - _kd)
        dif.append(_d)
        dea.append(_ed)
        hist.append((_d - _ed) * 2.0)
    return dif, dea, hist


def _to_series(d, intraday=False):
    """DataFrame → 前端序列 dict（与 _build_chart_from_df 同口径；抽出以复用）。"""
    import pandas as pd
    _fmt = "%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"
    out = {
        "dates": [x.strftime(_fmt) for x in d["date"]],
        "ohlc": [[round(o, 3), round(c, 3), round(l, 3), round(h, 3)]
                 for o, c, l, h in zip(d["open"], d["close"], d["low"], d["high"])],
        "volume": [round(float(v), 0) for v in d["volume"]],
        "ma": [[round(x, 3) if not pd.isna(x) else None for x in d[f"ma{n}"]]
               for n in _CHART_MA_PERIODS],
        "macd": {"dif": [round(x, 3) if not pd.isna(x) else None for x in d["dif"]],
                 "dea": [round(x, 3) if not pd.isna(x) else None for x in d["dea"]],
                 "hist": [round(x, 3) if not pd.isna(x) else None for x in d["macd_hist"]]},
        "rsi": [round(x, 1) if not pd.isna(x) else None for x in d["rsi"]],
        # 2026-12-11 owner：K 线图 RSI 也要 6/12/24 三周期（与多窗口一致）
        "rsi6": [round(x, 1) if not pd.isna(x) else None for x in d["rsi6"]],
        "rsi12": [round(x, 1) if not pd.isna(x) else None for x in d["rsi12"]],
        "rsi24": [round(x, 1) if not pd.isna(x) else None for x in d["rsi24"]],
        "boll": {"mid": [round(x, 3) if not pd.isna(x) else None for x in d["boll_mid"]],
                 "up": [round(x, 3) if not pd.isna(x) else None for x in d["boll_up"]],
                 "dn": [round(x, 3) if not pd.isna(x) else None for x in d["boll_dn"]]},
    }
    # 成交额（2026-10-20）：前端「成交量」窗口改画成交额。没有该列就不下发（前端自动回落成交量）。
    if "amount" in d.columns:
        out["amount"] = [round(float(v), 0) if not pd.isna(v) else None for v in d["amount"]]
    return out


def _run_bounded(fn, timeout):
    """在**守护线程**里跑 fn，最多等 timeout 秒 → (ok, value, exc)。

    ok=False 表示超时（线程留后台自生自灭，不回收）；**调用方永远不会被 DNS/网络无限期挂住**。
    这是 GUI 卡死专项的一部分：requests 的 timeout 管不到 `getaddrinfo`。"""
    box = {}
    def _go():
        try:
            box["v"] = fn()
        except BaseException as e:      # noqa: BLE001 —— 原样回传给调用方
            box["e"] = e
    t = threading.Thread(target=_go, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return False, None, None
    return True, box.get("v"), box.get("e")


def _tushare_min_cooldown(why):
    with _TUSHARE_MIN_LOCK:
        _TUSHARE_MIN_STATE["until"] = _time_mod.time() + _TUSHARE_MIN_COOLDOWN_S


def _fetch_min_bars_online(ts_code, freq, days):
    """tushare 原生分钟线。异常/超时/冷却中 → 空 DataFrame（由调用方回退）。

    2026-10-18：**硬超时 8s + 失败冷却 5 分钟**。此前它没有上限：tushare 默认 30s×3 次重试，
    而 DNS 解析不受 timeout 约束 —— GUI 卡死栈里 3~4 个线程同时挂在 `getaddrinfo`，
    `refresh_ob_m30` 的 3 个 worker 全被占死。现在最多占用调用方 8 秒。"""
    import pandas as pd
    with _TUSHARE_MIN_LOCK:
        if _time_mod.time() < _TUSHARE_MIN_STATE["until"]:
            return pd.DataFrame()

    def _call():
        from analysis.index_regime_intraday import _iri_tushare_pro
        pro = _iri_tushare_pro()
        start = (datetime.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
        end = datetime.now().strftime("%Y-%m-%d")
        return pro.stk_mins(ts_code=ts_code, freq=freq,
                            start_date=f"{start} 09:00:00", end_date=f"{end} 19:00:00")

    _t0 = _time_mod.time()
    ok, df, err = _run_bounded(_call, 8.0)
    if not ok:
        _tushare_min_cooldown("timeout")
        return pd.DataFrame()
    if err is not None:
        _tushare_min_cooldown(type(err).__name__)
        return pd.DataFrame()
    if (_time_mod.time() - _t0) > 6.0:
        _tushare_min_cooldown("slow")      # 拿到了但明显偏慢 ⇒ 下一轮别再等它
    return _norm_min_bars(df)


def _fetch_min_bars_day(ts_code, freq, day):
    """**指定某一天**的分钟线（2026-10-26，owner 有 tushare 权限，要近三年）。

    为什么单开一个：`_fetch_min_bars_online` 按「最近 N 天」取，窗口只有约 3 个月
    （`_MIN_BARS_DAYS`），再早的日期整条链都拿不到。这里用
    `start_date=end_date=当天` 只拉 48 根 —— 一次调用就够，既解锁深历史又不拖慢。

    超时/冷却沿用同一套（8s 硬超时 + 失败冷却），拿不到就返回空表由调用方降级。
    """
    import pandas as pd
    with _TUSHARE_MIN_LOCK:
        if _time_mod.time() < _TUSHARE_MIN_STATE["until"]:
            return pd.DataFrame()

    def _call():
        from analysis.index_regime_intraday import _iri_tushare_pro
        pro = _iri_tushare_pro()
        d = str(day)[:10]
        return pro.stk_mins(ts_code=ts_code, freq=freq,
                            start_date=f"{d} 09:00:00", end_date=f"{d} 19:00:00")

    ok, df, err = _run_bounded(_call, 10.0)
    if not ok:
        _tushare_min_cooldown("timeout")
        return pd.DataFrame()
    if err is not None:
        _tushare_min_cooldown(type(err).__name__)
        return pd.DataFrame()
    return _norm_min_bars(df)


def _fetch_min_bars_disk(ts_code, freq):
    """本地缓存兜底。2026-10-04：优先读**新鲜**的 plain 档（盘后预下载写这里），
    再回退历史档；多档间按末行时间取**最新者**（原来固定优先陈旧的 `_d540`，
    当 plain 档更新时会被陈旧数据掩盖）。"""
    import pandas as pd
    try:
        from core import chart_cache as _cc
        fresh = _cc.load_minute_history(ts_code, freq)
        if fresh is not None and not fresh.empty:
            return fresh
    except Exception:
        _swallow("gui._fetch_min_bars_disk")  # 原裸 pass：计数化（P1-6），行为等价
    best, best_last = pd.DataFrame(), ""
    for name in (f"{ts_code}_{freq}_d540.json", f"{ts_code}_{freq}.json"):
        fp = _MIN_BARS_DIR / name
        if not fp.exists():
            continue
        try:
            rows = (json.loads(fp.read_text(encoding="utf-8")) or {}).get("rows") or []
            df = _norm_min_bars(pd.DataFrame(rows)) if rows else pd.DataFrame()
        except Exception:
            continue
        if df.empty:
            continue
        _last = str(df["time"].iloc[-1])
        if _last >= best_last:
            best, best_last = df, _last
    return best


# 分钟K 8s 共享缓存（2026-11-22 P1-5）：九宫格一拍 9 格可能重复取同一 (code,freq)，
# 相邻拍（4s 轮询）也大概率可复用 —— 原实现每次现拉腾讯（~95ms 固定开销/次）。
# 键 (code6, freq, 日期)；只缓存**非空**结果（空=失败，不钉住，调用方兜底链行为不变）。
# 命中回**副本**（各调用方原语义是各自拿到新帧，防有人就地改列互相污染）。
_MWBARS_CACHE: dict = {}
_MWBARS_LOCK = threading.Lock()
_MWBARS_TTL = 8.0


def _fetch_min_bars_tencent(code, freq):
    """腾讯分钟 K 线（**盘中唯一实时源**，含未收盘根）→ 规范帧。

    2026-10-17：tushare `stk_mins` 盘中只回到上一交易日（见 `position_structure_feed`
    的实测注释），分钟 K 线在盘中是**死的**；腾讯 mkline 盘中随行情更新。
    10min 由 m5 两两配对合成（与仓位结构层同一个 `resample_5min_to_10min`）。
    失败/空 → 空 DataFrame（调用方回退 tushare / 磁盘）。

    取多少根（2026-10-20 实时尾提速）：腾讯接口实测 **每次请求 ~95ms 固定开销 + 每根 ~0.12ms**
    （n=640→165ms、n=340→125ms、n=20→96ms）。实时尾只要够 `MIN_BARS_KEEP` 根，
    多取的那几百根纯属白等 ⇒ 非 10min 档只取 `MIN_BARS_KEEP+20`。
    ⚠️ 10min 必须保持 640：它是 m5 两两合成的，取一半只剩 170 根（前端会判"序列变短"跳过替换）。
    2026-11-22 P1-5：加 8s 共享缓存（`_MWBARS_CACHE`，见上）。
    """
    import pandas as pd
    _m = {"5min": "m5", "10min": "m5", "15min": "m15", "30min": "m30", "60min": "m60"}.get(freq)
    if not _m:
        return pd.DataFrame()
    _ck = (str(code).split("_")[0], freq, datetime.now().strftime("%Y-%m-%d"))
    _now = _time_mod.time()
    with _MWBARS_LOCK:
        _hit = _MWBARS_CACHE.get(_ck)
    if _hit is not None and (_now - _hit[0]) < _MWBARS_TTL:
        return _hit[1].copy()
    _n = 640 if freq == "10min" else (MIN_BARS_KEEP + 20)
    try:
        from core.market_data.tencent_provider import minute_kline
        df = minute_kline(code, _m, _n)
    except Exception:
        return pd.DataFrame()
    if df is None or df.empty:
        return pd.DataFrame()
    if freq == "10min":
        try:
            from core.position_structure import resample_5min_to_10min
            _d10 = resample_5min_to_10min(df.rename(columns={"time": "dt"}))
            _d10 = _d10.rename(columns={"dt": "time"})
            # ⚠️ `resample_5min_to_10min` 的输出里还带一列 `date`（分组键）；若原样喂给
            # `_norm_min_bars`，它会把 `date` 也 rename 成 `time` ⇒ **两个 time 列** ⇒
            # `pd.to_datetime` 抛 "cannot assemble with duplicate keys" ⇒ 10min 永远空。
            # （2026-10-17 打开 10 分 Tab 时才实测到；此前该路径从未被 UI 调用过。）
            _d10 = _d10[[c for c in ("time", "open", "high", "low", "close", "volume")
                         if c in _d10.columns]]
            df = _d10
        except Exception:
            return pd.DataFrame()
    out = _norm_min_bars(df)
    if not out.empty:
        with _MWBARS_LOCK:
            if len(_MWBARS_CACHE) > 600:      # 无界增长防护（9格×4周期远小于此）
                _MWBARS_CACHE.clear()
            _MWBARS_CACHE[_ck] = (_time_mod.time(), out)
    return out if out.empty else out.copy()


# ── 图表展示档：深底座 + 实时尾合并（2026-10-30）──────────────────────────────
_MIN_DEEP_BASE_CACHE: dict = {}   # (ts_code, freq) -> (YYYY-MM-DD, df)；当日内存缓存（零网络底座）
_MIN_DEEP_TRIED: dict = {}        # (ts_code, freq, YYYY-MM-DD) -> True；tushare 补深当日至多一次
_MIN_DEEP_LOCK = threading.Lock()


def _merge_min_frames(base, tail, keep=0):
    """历史底座 + 实时尾按 time 去重合并（**尾覆盖历史**），keep>0 时截尾。空 → 空 DataFrame。"""
    import pandas as pd
    frames = [d for d in (base, tail) if d is not None and not getattr(d, "empty", True)]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df = df.sort_values("time").drop_duplicates(subset=["time"], keep="last").reset_index(drop=True)
    if keep and len(df) > keep:
        df = df.tail(keep).reset_index(drop=True)
    return df


def _resample_10min(df5):
    """5min 规范帧 → 10min（与仓位结构层**同一个** `resample_5min_to_10min`）。

    ⚠️ 合成结果带 `date` 分组列，必须丢掉再 rename —— 否则出现两个 `time` 列，
    `pd.to_datetime` 抛 "cannot assemble with duplicate keys"（2026-10-17 实测坑）。"""
    import pandas as pd
    if df5 is None or getattr(df5, "empty", True):
        return pd.DataFrame()
    try:
        from core.position_structure import resample_5min_to_10min
        d10 = resample_5min_to_10min(df5.rename(columns={"time": "dt"}))
        d10 = d10.rename(columns={"dt": "time"})
        d10 = d10[[c for c in ("time", "open", "high", "low", "close", "volume")
                   if c in d10.columns]]
        return _norm_min_bars(d10)
    except Exception:
        return pd.DataFrame()


def _resample_min_bars(df, minutes, src_min=None):
    """分钟帧 → N 分钟（按 A 股交易时段切桶：上午 09:30 起、下午 13:00 起各自数）。

    与 `_tdx_min_df` 的桶算法一致；目前用于 60min → 120min（一天 2 根：09:30/13:00）。
    """
    import pandas as pd
    if df is None or getattr(df, "empty", True) or "time" not in df.columns:
        return pd.DataFrame()
    try:
        d = df.copy()
        d["time"] = pd.to_datetime(d["time"])
        m_ = d["time"].dt.hour * 60 + d["time"].dt.minute

        def _bucket(t, _n=int(minutes)):
            t = int(t)
            if t <= 690:
                t = 570 if t <= 570 else min(t - 1, 689)
                return 570 + ((t - 570) // _n) * _n
            t = 780 if t <= 780 else min(t - 1, 899)
            return 780 + ((t - 780) // _n) * _n

        _bs = m_.map(_bucket)
        _start = d["time"].dt.normalize() + pd.to_timedelta(_bs, unit="m")
        agg = {"open": ("open", "first"), "high": ("high", "max"),
               "low": ("low", "min"), "close": ("close", "last"),
               "volume": ("volume", "sum")}
        if "amount" in d.columns:
            agg["amount"] = ("amount", "sum")
        out = (d.assign(_s=_start).groupby("_s", as_index=False).agg(**agg)
                .rename(columns={"_s": "time"}))
        return _norm_min_bars(out)
    except Exception:
        return pd.DataFrame()


def _min_bars_deep_base(code, freq="5min", allow_topup=True):
    """图表展示档的**历史底座**（仅 5min；10min 底座由它合成）：磁盘 plain+`_d540` 合并
    （`chart_cache.load_minute_asof`，零网络、单档解析有记忆化），不足目标深度 85% 时
    **一次性** tushare 补 `_MIN_CHART_DEEP_DAYS` 自然日并落盘（之后零网络）。

    「当日已试过」闸：新股/长期停牌票 tushare 也拿不出更多，不能每次开图都白等 8s 硬超时。
    ⚠️ 返回的可能是**缓存本体**，调用方不得就地修改（本模块消费方都经 `_merge_min_frames`
    concat 出新帧，安全）。空/缺 → 空 DataFrame。"""
    import pandas as pd
    import core.chart_cache as _cc
    ts_code = _min_bars_ts_code(code)
    if not ts_code:
        return pd.DataFrame()
    today = datetime.now().strftime("%Y-%m-%d")
    ck = (ts_code, freq)
    with _MIN_DEEP_LOCK:
        hit = _MIN_DEEP_BASE_CACHE.get(ck)
        if hit and hit[0] == today:
            return hit[1]
    try:
        base = _cc.load_minute_asof(ts_code, freq)       # 纯磁盘合并（plain 覆盖 _d540）
    except Exception:
        base = pd.DataFrame()
    target = MIN_BARS_CHART.get(freq, MIN_BARS_KEEP)
    if allow_topup and (base is None or base.empty or len(base) < int(target * 0.85)):
        tk = (ts_code, freq, today)
        with _MIN_DEEP_LOCK:
            tried = tk in _MIN_DEEP_TRIED
            if not tried:
                _MIN_DEEP_TRIED[tk] = True
                if len(_MIN_DEEP_TRIED) > 5000:          # 防无界（全池轮流开图）
                    _MIN_DEEP_TRIED.clear()
        if not tried and freq in _MIN_CHART_DEEP_DAYS:
            # 一次性补深：tushare stk_mins 95 自然日 ≈ 65 交易日（沿用 8s 硬超时 + 熔断）。
            net = _fetch_min_bars_online(ts_code, freq, _MIN_CHART_DEEP_DAYS[freq])
            if net is not None and not net.empty:
                base = _merge_min_frames(base, net)      # 不截尾：完整落盘
                try:
                    # cap 按 chart_cache._MIN_SAVE_CAP 分档（5min 3600），深度留得住
                    _cc.save_minute_history(ts_code, freq, base)
                except Exception:
                    _swallow("gui._min_bars_deep_base")  # 原裸 pass：计数化（P1-6），行为等价
    if base is None:
        base = pd.DataFrame()
    # ⚠️ **单位归一（2026-10-21）**：磁盘/tushare 的分钟成交量是**股**，而腾讯尾与本仓日线
    #    都是**手** —— 差 100 倍（实测 600000 14:55 `base=3,395,200` vs `tail=33,952`；
    #    688008 同样 100 倍）。不归一就直接 merge ⇒ 历史那几百根的量能/成交额大 100 倍，
    #    y 轴被拉爆、当天那几根反而贴地（owner 报「多窗口成交额不对」就是这么来的）。
    #    只在**返回前**复制一份换算：磁盘档（`save_minute_history` 存的是股）与其它消费端
    #    （仓位结构按比值用成交量，量纲无关）一律不动。
    if not base.empty and "volume" in base.columns:
        base = base.copy()
        base["volume"] = base["volume"].astype(float) / 100.0
    # 缓存/返回前截尾到「目标深度 + 400 余量」：`_d540` 长历史档合并后可达 ~1.8 万行
    # （实测 600584 = 18424 行 / 0.84MB），而展示档最多只要 3200 根 —— 余量只为
    # 实时尾合并后仍能截满目标深度。⚠️ 截尾必须放在**落盘之后**（上面存的是完整历史）。
    _base_keep = int(target) + 400
    if len(base) > _base_keep:
        base = base.tail(_base_keep).reset_index(drop=True)
    with _MIN_DEEP_LOCK:
        # 防无界：截尾后单帧 ≤3600 行 ≈ 0.17MB，120 条上限 ≈ 20MB 封顶（4GB 机器须克制）；
        # 实际同时打开的票屈指可数，这里只是兜底。清整表最简单可靠。
        if len(_MIN_DEEP_BASE_CACHE) > 120:
            _MIN_DEEP_BASE_CACHE.clear()
        _MIN_DEEP_BASE_CACHE[ck] = (today, base)
    return base


def _fetch_min_bars(code, freq="30min", days=None):
    """分钟线（5/10/30/60）。30/60min 最近 MIN_BARS_KEEP 根；5/10min 走**图表展示档**
    （`MIN_BARS_CHART`：3200/1600 根 ≈ 近 3 个月，2026-10-30）。

    取数源（2026-10-18 起）：**腾讯 mkline 永远第一**（实时、含未收盘根、keep-alive <100ms、
    640 根原生够用）。tushare 只作兜底，且带**熔断 + 8s 硬超时**；磁盘最后。
    盘中缓存键用 10 秒粒度 —— 原来的 30 分钟时段键会让分钟 K 线在盘中**冻住半小时**。
    任何失败都返回空 DataFrame，调用方据此降级为「该周期无分时数据」。

    深度合并（仅 5/10min）：腾讯实时尾 + `_min_bars_deep_base` 的磁盘历史底座按 time 去重
    （实时尾覆盖历史）。⚠️ 本函数的 5/10min 调用方已逐处核实**全是图表路径**（弹窗建图 /
    实时尾 / 10min 合成兜底）；OB 体检等计算热路径只用 30min 且走 `_m30_bars_cache_only`
    / `_min_bars_asof`（仍 tail(MIN_BARS_KEEP)=320），不受此处加深影响。"""
    import pandas as pd
    ts_code = _min_bars_ts_code(code)
    if not ts_code or freq not in _MIN_BARS_DAYS:
        return pd.DataFrame()
    if freq == "120min":
        # 腾讯/TDX 都没有原生 120min：由 60min 两根合成（一天 09:30 / 13:00 各一根）。
        return _resample_min_bars(_fetch_min_bars(code, "60min"), 120)
    days = days or _MIN_BARS_DAYS[freq]
    ck = (ts_code, freq, days)
    _live = _in_trading_session()
    slot = _min_bars_slot_live() if _live else _min_bars_slot()
    with _MIN_BARS_LOCK:
        hit = _MIN_BARS_CACHE.get(ck)
        if hit and hit[0] == slot:
            return hit[1].copy()

    if freq == "10min":
        # 由 5min 合成（tushare 无 10min；合成函数与仓位结构层**同一个**）。
        # 优先腾讯 m5：它给 640 根 ⇒ 320 根 10min 实时尾（≈13 日）；
        # 3 个月深度由下方「深底座合并」从磁盘 5min 深档合成补全（不单独请求 tushare 10min）。
        df = _fetch_min_bars_tencent(code, "10min")
        if df.empty:
            b5 = _fetch_min_bars(code, "5min", _MIN_BARS_DAYS["5min"])
            if b5 is None or b5.empty:
                return pd.DataFrame()
            df = _resample_10min(b5)
            if df.empty:
                return pd.DataFrame()
    else:
        # 2026-10-18：**腾讯永远第一**（含盘后）。它走 keep-alive、中位 <100ms，640 根
        # 原生全历史够 `MIN_BARS_KEEP`；tushare 退为兜底（有熔断+硬超时），磁盘最后。
        # 原先是"盘中腾讯、盘后 tushare"——正是盘后这条把 3 个预热 worker 挂在 DNS 上。
        df = _fetch_min_bars_tencent(code, freq)
        if df.empty:
            df = _fetch_min_bars_online(ts_code, freq, days)
        if df.empty:
            df = _fetch_min_bars_disk(ts_code, freq)
    if df.empty:
        return df
    keep = MIN_BARS_CHART.get(freq, MIN_BARS_KEEP)
    if freq == "5min":
        # 展示档深底：磁盘 plain+_d540（近3月级），不足时一次性 tushare 补 95 日并落盘；
        # 腾讯实时尾（含未收盘根）覆盖历史同刻根。
        df = _merge_min_frames(_min_bars_deep_base(code, "5min"), df, keep)
    elif freq == "10min":
        # 10min 深底 = 深 5min 底座两两合成（tushare 无 10min，严禁单独请求）。
        df = _merge_min_frames(_resample_10min(_min_bars_deep_base(code, "5min")), df, keep)
    else:
        df = df.tail(keep).reset_index(drop=True)
    if df.empty:
        return df
    with _MIN_BARS_LOCK:
        if len(_MIN_BARS_CACHE) > 2000:      # 无界增长防护（2026-10-04）：超限整表清空
            _MIN_BARS_CACHE.clear()
        _MIN_BARS_CACHE[ck] = (slot, df)
    return df.copy()


def _m30_bars_cache_only(code, freq="30min"):
    """**零网络** 30min bars：读内存(同 slot) → 磁盘（`_fetch_min_bars_disk`：新鲜 plain → _d540）。
    供持仓体检（OB）热路径用；绝不出网。返回最近 MIN_BARS_KEEP 根的副本（或空 DataFrame）。"""
    import pandas as pd
    ts_code = _min_bars_ts_code(code)
    if not ts_code or freq not in _MIN_BARS_DAYS:
        return pd.DataFrame()
    ck = (ts_code, freq, "offline")
    slot = _min_bars_slot()
    with _MIN_BARS_LOCK:
        hit = _MIN_BARS_CACHE.get(ck)
        if hit and hit[0] == slot:
            return hit[1].copy()
    df = _fetch_min_bars_disk(ts_code, freq)           # 纯磁盘（plain→_d540），无网络
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.tail(MIN_BARS_KEEP).reset_index(drop=True)  # 必须：_d540 有 ~4300 根，须截断
    with _MIN_BARS_LOCK:
        if len(_MIN_BARS_CACHE) > 2000:
            _MIN_BARS_CACHE.clear()
        _MIN_BARS_CACHE[ck] = (slot, df)
    return df.copy()


def _build_m30_snapshot(df):
    """由 30min bars 组装持仓体检快照：{t30, div, feats, bar_time, n_bars}。空/不足 → {}（纯计算）。"""
    if df is None or getattr(df, "empty", True):
        return {}
    try:
        from analysis.trend30.adapter import evaluate_bars
        from analysis.trend30.indicators import drop_forming_bar
        from analysis import m30_features, divergence as _dv
        dbars = drop_forming_bar(df)                    # 丢掉未收盘根（与 trend30 管线一致）
        if len(dbars) < _M30_MIN_BARS:
            return {}
        t30 = evaluate_bars(dbars)
        evs = _dv.detect_divergence_events(dbars)
        last = _dv._latest_fresh(evs, _dv.MAX_AGE_BARS.get("30min", 32))
        return {
            "t30": t30 if t30.get("state") else {},
            "div": (None if last is None else {
                "type": "顶背离" if last.get("type") == "顶" else "底背离",
                "consec": bool(last.get("consec")),
                "bars_ago": int(last.get("bars_ago", 0)),
                "time": str(last.get("time", "")),
                "price": last.get("price")}),
            # dif_zone=True：T1 顶背离须在 DIF>0 区（对齐 同花顺/通达信；滤「下行深负区小反弹」
            # 这一类已知假阳性，见 002202）。精度调优见 t_io/validation/m30_top/调优_m30_precision.md。
            "feats": m30_features.detect_top_features(dbars, dif_zone=True),
            "bar_time": str(dbars["time"].iloc[-1]),
            "n_bars": len(dbars),
        }
    except Exception:
        return {}


def _build_m30_light(df):
    """建仓表「30min 判定」用的**轻量**快照：{feats, div, bar_time}。**跳过 trend30 状态机**
    （`verdict_from_features` 不用 trend；状态机 ~300ms vs 本函数 ~17ms）⇒ 整池预热才 ~0.9s。
    空/不足 → {}。"""
    if df is None or getattr(df, "empty", True):
        return {}
    try:
        from analysis.trend30.indicators import drop_forming_bar
        from analysis import m30_features, divergence as _dv
        dbars = drop_forming_bar(df)
        if len(dbars) < _M30_MIN_BARS:
            return {}
        evs = _dv.detect_divergence_events(dbars)
        last = _dv._latest_fresh(evs, _dv.MAX_AGE_BARS.get("30min", 32))
        return {
            "div": (None if last is None else {
                "type": "顶背离" if last.get("type") == "顶" else "底背离",
                "bars_ago": int(last.get("bars_ago", 0))}),
            # dif_zone=True：T1 顶背离须在 DIF>0 区（对齐 同花顺/通达信；滤「下行深负区小反弹」
            # 这一类已知假阳性，见 002202）。精度调优见 t_io/validation/m30_top/调优_m30_precision.md。
            "feats": m30_features.detect_top_features(dbars, dif_zone=True),
            "bar_time": str(dbars["time"].iloc[-1]),
        }
    except Exception:
        return {}


# ---- 重点关注标记（2026-10-31）：t_io/state/focus_stocks.json ----
_FOCUS_FP = BASE / "t_io" / "state" / "focus_stocks.json"
_FOCUS_LOCK = threading.Lock()


def _focus_load() -> dict:
    """读标记表；损坏/缺失 → 空表（绝不抛，别让一个坏 JSON 把五个表打挂）。"""
    try:
        d = json.loads(_FOCUS_FP.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("codes"), dict):
            return d
    except Exception:
        _swallow("gui._focus_load")  # 原裸 pass：计数化（P1-6），行为等价
    return {"codes": {}}


def _focus_save(d: dict) -> None:
    """原子写（tmp + replace）；失败静默（标记丢一次不影响交易）。"""
    try:
        _FOCUS_FP.parent.mkdir(parents=True, exist_ok=True)
        tmp = _FOCUS_FP.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _FOCUS_FP)
    except Exception:
        _swallow("gui._focus_save")  # 原裸 pass：计数化（P1-6），行为等价


# ---- 选股猎手「手动标红加粗」标记（2026-11-09 owner）：t_io/state/hunter_red_marks.json ----
# 与 focus_stocks.json 同构但**独立文件**：前端猎手每行的「标红」按钮，点一下变红加粗、
# 再点取消。只影响显示，不参与判定/排序/推送。
# ⚠️ 落后端而不是只存 localStorage（owner 2026-11-09 实报「标记过，下次扫描后标红消失」）：
# 猎手扫描可能伴随页面重载 / GUI 重启，localStorage 在 WebView2 下不保证跨会话存活。
_REDMARK_FP = BASE / "t_io" / "state" / "hunter_red_marks.json"
_REDMARK_LOCK = threading.Lock()


def _redmark_load() -> dict:
    """读标红表；**缺失/损坏 → 空表（绝不抛）**。

    2026-11-24：文件不存在是常态（没人点过标红），不该按"吞异常"计数——metrics 里
    10 次/分 的 swallow 噪音就是它，查卡顿时会误导归因。"""
    try:
        d = json.loads(_REDMARK_FP.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("codes"), list):
            return d
    except FileNotFoundError:
        pass
    except Exception:
        _swallow("gui._redmark_load")
    return {"codes": []}


def _redmark_save(d: dict) -> None:
    """原子写（tmp + replace）；失败静默（标记丢一次不影响交易）。"""
    try:
        _REDMARK_FP.parent.mkdir(parents=True, exist_ok=True)
        tmp = _REDMARK_FP.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _REDMARK_FP)
    except Exception:
        _swallow("gui._redmark_save")  # 原裸 pass：计数化（P1-6），行为等价


# ---- 周线 MACD 柱子翻红 → 自动标重点关注（2026-10-31 owner）----
# 「轮巡所有板块一遍」：遍历概念池（watchlist 里有 category 的票），对每只算
# **周线 MACD(12,26,9)**；若**上一周柱子 ≤0 且本周 >0**（翻红）⇒ 自动写进 focus_stocks.json。
# 只看本地日线缓存（前复权），零网络；结果与人工标记共存，不覆盖、不取消。
_WM_SCAN = {"running": False, "done": 0, "total": 0, "hits": [], "matched": [],
            "mode": "red", "started_at": None, "finished_at": None, "error": ""}
_WM_LOCK = threading.Lock()
# 2026-10-31：**上一次轮巡的结果落盘**（进程重启后还能看到"上次什么时候跑的、标了几只"）。
# 注意：命中本身早已写进 focus_stocks.json（紫色标记是持久的）；这里只存"这次扫描的摘要"。
_WM_STATE_FP = BASE / "t_io" / "state" / "weekly_macd_scan.json"
_WM_LAST = {}
# 2026-12-17 owner：「增加一个月线MACD轮询」——与周线轮巡并行的一套月线状态/扫描
_MM_SCAN = {"running": False, "done": 0, "total": 0, "hits": [], "matched": [],
            "mode": "red", "started_at": None, "finished_at": None, "error": ""}
_MM_LOCK = threading.Lock()
_MM_STATE_FP = BASE / "t_io" / "state" / "monthly_macd_scan.json"
_MM_LAST = {}


def _wm_load_state() -> dict:
    try:
        d = json.loads(_WM_STATE_FP.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _wm_save_state(d: dict) -> None:
    try:
        _WM_STATE_FP.parent.mkdir(parents=True, exist_ok=True)
        tmp = _WM_STATE_FP.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _WM_STATE_FP)
    except Exception:
        _swallow("gui._wm_save_state")  # 原裸 pass：计数化（P1-6），行为等价


_WM_LAST = _wm_load_state()


def _mm_load_state() -> dict:
    try:
        d = json.loads(_MM_STATE_FP.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _mm_save_state(d: dict) -> None:
    try:
        _MM_STATE_FP.parent.mkdir(parents=True, exist_ok=True)
        tmp = _MM_STATE_FP.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _MM_STATE_FP)
    except Exception:
        _swallow("gui._mm_save_state")


_MM_LAST = _mm_load_state()


def _macd_series(closes):
    """收盘序列 → (dif, dea, hist)；不足 35 根返回 None。周/月/MACD 快照共用。

    ⚠️ 与 A 股软件同口径：EMA12/EMA26 → DIF；EMA9(DIF) → DEA；柱子 = DIF − DEA。
    """
    import numpy as _np
    c = _np.asarray([float(x) for x in (closes or []) if x == x], dtype=float)
    if len(c) < 35:
        return None
    a12, a26, a9 = 2.0 / 13.0, 2.0 / 27.0, 2.0 / 10.0
    e12 = e26 = c[0]
    dif = _np.empty(len(c))
    for i, v in enumerate(c):
        e12 = a12 * v + (1 - a12) * e12
        e26 = a26 * v + (1 - a26) * e26
        dif[i] = e12 - e26
    dea = _np.empty(len(c))
    _d = dif[0]
    for i, v in enumerate(dif):
        _d = a9 * v + (1 - a9) * _d
        dea[i] = _d
    hist = dif - dea
    return dif, dea, hist


def weekly_macd_hist(closes):
    """收盘序列 → 周 MACD 柱子（hist = DIF − DEA）。调用方先按**周**取最后一个收盘。

    ⚠️ 与 A 股软件同口径：EMA12/EMA26 → DIF；EMA9(DIF) → DEA；柱子 = DIF − DEA。
    返回 numpy 数组；不足 35 周返回 None（EMA26+DEA9 的预热不够，不硬算）。
    """
    r = _macd_series(closes)
    return None if r is None else r[2]


def weekly_macd_turned_red(closes):
    """周收盘序列 → True=**本周**柱子翻红（上周 ≤0 < 本周）；数据不足 → None。"""
    h = weekly_macd_hist(closes)
    if h is None or len(h) < 2:
        return None
    return bool(h[-1] > 0 and h[-2] <= 0)


def _macd_state_from_hist(h):
    """MACD 柱子序列 → {red, flip, flip_bars_ago}（周线/月线共用同一判据）。"""
    if h is None or len(h) < 2:
        return None
    flip_idx = None
    for i in range(len(h) - 1, 0, -1):
        if h[i] > 0 and h[i - 1] <= 0:
            flip_idx = i
            break
    return {"red": bool(h[-1] > 0),
            "flip": bool(h[-1] > 0 and h[-2] <= 0),
            "flip_bars_ago": (None if flip_idx is None else len(h) - 1 - flip_idx)}


def weekly_macd_state(closes):
    """周收盘序列 → {red, flip, flip_bars_ago}；数据不足 → None。

    2026-10-31 owner 报「赛福天周线 MACD 已经是红柱却没被扫出来」：原判据只认"**本周**翻红"，
    而它是 8 周前就翻红了。这里把"状态"和"跃迁"分开：
      · red           = 本周柱子 > 0（红柱，**状态**）
      · flip          = 上周 ≤0 < 本周（**本周刚翻红**）
      · flip_bars_ago = 最近一次由绿翻红距今几根（0=本周；None=数据里没有过翻转）
    """
    return _macd_state_from_hist(weekly_macd_hist(closes))


def monthly_macd_hist(closes):
    """月收盘序列 → 月 MACD 柱子（同 EMA12/26/9 口径；不足 35 月返回 None）。"""
    return weekly_macd_hist(closes)


def monthly_macd_turned_red(closes):
    """月收盘序列 → True=**本月**柱子翻红（上月 ≤0 < 本月）；数据不足 → None。"""
    h = monthly_macd_hist(closes)
    if h is None or len(h) < 2:
        return None
    return bool(h[-1] > 0 and h[-2] <= 0)


def monthly_macd_state(closes):
    """月收盘序列 → {red, flip, flip_bars_ago}（单位=月；判据同周线）。"""
    r = _macd_series(closes)
    return _macd_state_from_hist(None if r is None else r[2])


def monthly_macd_snapshot(closes):
    """月收盘序列 → 月线 MACD 状态 + 最新 DIF/DEA/柱（供选股猎手「月线MACD翻红」表用）。"""
    r = _macd_series(closes)
    if r is None:
        return None
    dif, dea, hist = r
    st = _macd_state_from_hist(hist)
    if not st:
        return None
    return {"red": st["red"], "flip": st["flip"], "flip_bars_ago": st["flip_bars_ago"],
            "dif": round(float(dif[-1]), 4), "dea": round(float(dea[-1]), 4),
            "hist": round(float(hist[-1]), 4),
            "hist_prev": round(float(hist[-2]), 4)}


def _wm_state_of_code(code):
    """按代码取**周线 MACD 状态**（给风向标每行用）。**零重活**：走共享磁盘/内存缓存
    `_macd_states_of_code`（与月线状态一次解析、按日线 mtime/size 记忆）。

    2026-12-17 GUI 崩溃修复：原实现每次冷启动/换日都要重新 json.load + pandas resample，
    叠加月线后被风向标/指数方格同时触发上百次 ⇒ 与启动预热争 GIL，pywebview 注入超 8s
    后端连接失败。现在统一落 `t_io/cache/macd_states.json`，冷启动直接命盘。
    """
    rec = _macd_states_of_code(code) or {}
    return rec.get("wm")


def _weekly_macd_flags_by_date(dates, closes):
    """日线序列 → **每个交易日**「周线 MACD 柱子是否 >0」（2026-11-01 owner：
    「板块站上5/20日线」面板里加一条周线 MACD 翻红占比）。

    口径与 `weekly_macd_state()` 完全一致（EMA12/26 → DIF；EMA9(DIF) → DEA；柱子 = DIF−DEA），
    区别只是**逐日推进**：当周未走完时把当日收盘当作本周临时收盘（等价于
    `resample("W-FRI").last()` 里最后一组）；跨周时把上一周最后收盘落成一根已完成周线。
    不足 35 周 → 返回 None（不做判断，与扫描器同一预热门槛）。
    返回与 `dates` 等长的列表：True/False/None。
    """
    import datetime as _dtm
    a12, a26, a9 = 2.0 / 13.0, 2.0 / 27.0, 2.0 / 10.0
    e12 = e26 = dea = None
    prev_week = None
    prev_close = None
    weeks = 0
    flags = []
    for d, c in zip(dates, closes):
        try:
            _x = float(c)
        except Exception:
            flags.append(None)
            continue
        try:
            _d = _dtm.datetime.strptime(str(d)[:10], "%Y-%m-%d")
            wk = (_d.isocalendar()[0], _d.isocalendar()[1])
        except Exception:
            flags.append(None)
            continue
        if prev_week is not None and wk != prev_week:
            # 上一周结束：把上周末收盘落成一根完整周线并推进 EMA
            if e12 is None:
                e12 = e26 = float(prev_close)
                dea = 0.0
            else:
                e12 = a12 * prev_close + (1 - a12) * e12
                e26 = a26 * prev_close + (1 - a26) * e26
                _dif = e12 - e26
                dea = _dif if dea is None else a9 * _dif + (1 - a9) * dea
            weeks += 1
        prev_week = wk
        prev_close = _x
        if e12 is None or weeks < 34:
            flags.append(None)
            continue
        _e12 = a12 * _x + (1 - a12) * e12
        _e26 = a26 * _x + (1 - a26) * e26
        _dif = _e12 - _e26
        _dea = a9 * _dif + (1 - a9) * dea
        flags.append(bool(_dif - _dea > 0))
    return flags


def _macd_match_state(st, mode: str = "red", recent_n: int = 4) -> bool:
    """MACD 状态命中判据（周线/月线共用；recent_n 单位随调用方=周或月）。"""
    if not st:
        return False
    m = str(mode or "red").lower()
    a = st.get("flip_bars_ago")
    if m == "flip":
        return bool(st["flip"])
    if m in ("recent", "recent4"):
        return bool(st["red"] and a is not None and a < max(1, int(recent_n or 4)))
    if m == "recent8":
        return bool(st["red"] and a is not None and a < 8)
    return bool(st["red"])


def weekly_macd_match_state(st, mode: str = "red", recent_weeks: int = 4) -> bool:
    """按 `weekly_macd_state()` 的结果判是否命中（轮巡与单测共用同一口径）。"""
    return _macd_match_state(st, mode, recent_weeks)


def monthly_macd_match_state(st, mode: str = "red", recent_months: int = 4) -> bool:
    """按月线 MACD 状态判命中（mode 同周线：red/flip/recent/recent4/recent8）。"""
    return _macd_match_state(st, mode, recent_months)


def weekly_macd_match(closes, mode: str = "red", recent_weeks: int = 4):
    """轮巡匹配：mode ∈ red（当前红柱）/ flip（本周刚翻红）/ recent（近 N 周内翻红且当前红柱）。"""
    return weekly_macd_match_state(weekly_macd_state(closes), mode, recent_weeks)


def monthly_macd_match(closes, mode: str = "red", recent_months: int = 4):
    """月线轮巡匹配：mode 同周线，recent 的 N 单位为月。"""
    return monthly_macd_match_state(monthly_macd_state(closes), mode, recent_months)


def _weekly_closes_from_rows(rows):
    """日线 rows → 周收盘序列（按周最后交易日收盘；含当周未走完的那根）。

    2026-12-17：改纯 Python 按 ISO 周（周一~周日，与 resample("W-FRI") 同组）取每周最后一个
    交易日收盘。原 pandas per-code DataFrame+resample 实测 ~18ms/只 ⇒ 全池 5500 只 ~90s；
    纯 Python ~3~4s（只用于状态缓存预计算，口径与单测 [10.4,10.9] 一致）。
    """
    if not rows:
        return []
    import datetime as _dtm
    by = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "")[:10]
        if len(d) < 10:
            continue
        try:
            dt = _dtm.date(int(d[:4]), int(d[5:7]), int(d[8:10]))
            c = float(r.get("close"))
        except (TypeError, ValueError):
            continue
        if c != c:
            continue
        wk = (dt.isocalendar()[0], dt.isocalendar()[1])
        prev = by.get(wk)
        if prev is None or dt >= prev[0]:
            by[wk] = (dt, c)
    return [float(by[k][1]) for k in sorted(by, key=lambda k: by[k][0])]


def _monthly_closes_from_rows(rows):
    """日线 rows → 月收盘序列（按自然月取最后一个收盘；含当月未走完的那根）。"""
    if not rows:
        return []
    by = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "")[:10]
        if len(d) < 7:
            continue
        try:
            c = float(r.get("close"))
        except (TypeError, ValueError):
            continue
        if c != c:                         # NaN
            continue
        m = d[:7]
        prev = by.get(m)
        if prev is None or d >= prev[0]:
            by[m] = (d, c)
    return [float(by[k][1]) for k in sorted(by)]


# ── 周线/月线 MACD 状态共享缓存（2026-12-17）──────────────────────────────
# 同一码的日线缓存只解析一次，同时算 weekly/monthly state；落盘 t_io/cache/macd_states.json，
# 冷启动直接命中（避免每次启动把 500~5000 个日线 JSON 重新 load+pandas，拖死 pywebview 注入）。
_MACD_STATE_MEM = {}
_MACD_STATE_LOCK = threading.Lock()
_MACD_STATE_FP = BASE / "t_io" / "cache" / "macd_states.json"
_MACD_STATE_META = {"loaded": False, "dirty": 0, "last_save": 0.0}


def _macd_states_load_disk():
    with _MACD_STATE_LOCK:
        if _MACD_STATE_META["loaded"]:
            return
        _MACD_STATE_META["loaded"] = True
    try:
        if _MACD_STATE_FP.exists():
            d = json.loads(_MACD_STATE_FP.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                with _MACD_STATE_LOCK:
                    for k, v in d.items():
                        if isinstance(v, dict):
                            _MACD_STATE_MEM[str(k)] = v
    except Exception:
        pass


def _macd_states_save(force=False):
    now = _time_mod.time()
    with _MACD_STATE_LOCK:
        if not force and (not _MACD_STATE_META["dirty"]
                          or (_MACD_STATE_META["dirty"] < 150
                              and (now - float(_MACD_STATE_META["last_save"] or 0.0)) < 15.0)):
            return
        data = dict(_MACD_STATE_MEM)
        _MACD_STATE_META["dirty"] = 0
        _MACD_STATE_META["last_save"] = now
    try:
        _MACD_STATE_FP.parent.mkdir(parents=True, exist_ok=True)
        tmp = _MACD_STATE_FP.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                       encoding="utf-8")
        os.replace(tmp, _MACD_STATE_FP)
    except Exception:
        _swallow("gui._macd_states_save")


def _macd_states_of_code(code):
    """按日线缓存指纹返回 {wm: 周线状态, mm: 月线状态}（一份 JSON 一次解析）。永不抛。"""
    c = str(code).split("_")[0]
    fp = BASE / "t_io" / "cache" / "daily_kline" / f"{c}.json"
    try:
        stt = fp.stat()
        mt, sz = stt.st_mtime_ns, stt.st_size
    except OSError:
        return {}
    _macd_states_load_disk()
    with _MACD_STATE_LOCK:
        rec = _MACD_STATE_MEM.get(c)
    if isinstance(rec, dict) and rec.get("mt") == mt and rec.get("sz") == sz:
        return {"wm": rec.get("wm"), "mm": rec.get("mm")}
    wm = mm = None
    try:
        rows = (json.loads(fp.read_text(encoding="utf-8")) or {}).get("rows") or []
        wm = weekly_macd_state(_weekly_closes_from_rows(rows))
        mm = monthly_macd_state(_monthly_closes_from_rows(rows))
    except Exception:
        pass
    with _MACD_STATE_LOCK:
        _MACD_STATE_MEM[c] = {"mt": mt, "sz": sz, "wm": wm, "mm": mm}
        _MACD_STATE_META["dirty"] = int(_MACD_STATE_META.get("dirty") or 0) + 1
    _macd_states_save(force=False)
    return {"wm": wm, "mm": mm}


_MM_STATE_CACHE = {}
_MM_STATE_LOCK = threading.Lock()

# 2026-12-17：市场风向标「指数市值前 N」方格里的个股也要打周★/月🌙 logo。
# 名单来自 core.index_leaders（日频缓存），这里做**后台单飞**补 wm/mm 状态（按日线缓存指纹记忆）；
# load_index_leaders 的 js_api 线程只读本字典，首次缺失时标 marks_pending=True 并踢后台。
_IL_MARKS = {"data": {}, "ts": 0.0}
_IL_MARKS_LOCK = threading.Lock()
_IL_MARKS_RUN = {"running": False}
_IL_MARKS_TTL = 300.0


def _il_marks_kick(codes, force=False):
    """后台补齐指数方格个股的周线/月线 MACD 状态（零网络，只读共享状态缓存）。"""
    codes = [str(c).split("_")[0] for c in dict.fromkeys(codes or []) if c]
    if not codes:
        return
    now = _time_mod.time()
    with _IL_MARKS_LOCK:
        if _IL_MARKS_RUN.get("running"):
            return
        data = _IL_MARKS["data"]
        missing = [c for c in codes if c not in data]
        stale = (now - float(_IL_MARKS.get("ts") or 0.0)) >= _IL_MARKS_TTL
        if not missing and not stale and not force:
            return
        _IL_MARKS_RUN["running"] = True
        todo = list(codes)

    def _bg():
        try:
            out = {}
            for i, c in enumerate(todo):
                if i and i % 100 == 0:
                    _time_mod.sleep(0.002)      # 让出 GIL
                rec = _macd_states_of_code(c) or {}
                out[c] = {"wm": rec.get("wm"), "mm": rec.get("mm")}
            _macd_states_save(force=False)
            with _IL_MARKS_LOCK:
                _IL_MARKS["data"].update(out)
                _IL_MARKS["ts"] = _time_mod.time()
        except Exception:
            _swallow("gui._il_marks_kick")
        finally:
            with _IL_MARKS_LOCK:
                _IL_MARKS_RUN["running"] = False

    _th.Thread(target=_bg, daemon=True, name="idx-leaders-marks").start()


def _mm_state_of_code(code):
    """按代码取**月线 MACD 状态**（市场风向标每行用）。走共享缓存，零重活。"""
    rec = _macd_states_of_code(code) or {}
    return rec.get("mm")

def _m30_snap_put(key, snap):
    """写体检 30min 快照缓存：**只许更新，不许降级**（2026-10-30）。

    磁盘预热（`_warm_ob_m30_disk`）与在线刷新（`refresh_ob_m30`）会写同一个 slot 键。
    磁盘分钟线实测落后一交易日 ⇒ 若它的 bar_time 比缓存里已有的旧，直接丢弃，
    否则会把在线拉到的新鲜快照覆盖回昨天，整表「⚠旧」。"""
    if not snap:
        return
    with _M30_SNAP_LOCK:
        old = _M30_SNAP_CACHE.get(key) or {}
        if str(snap.get("bar_time") or "") < str(old.get("bar_time") or ""):
            return
        if len(_M30_SNAP_CACHE) > _M30_SNAP_MAX:
            _M30_SNAP_CACHE.clear()
        _M30_SNAP_CACHE[key] = snap


_MIN_BARS_ASOF_FILES = ("{ts}_{freq}.json", "{ts}_{freq}_d540.json")


def _min_bars_asof(code, date_str, freq="30min"):
    """历史日 30min bars：**纯磁盘（零网络）**，合并各档（plain 覆盖近月、_d540 覆盖长历史）
    按时序去重后只留 `<= date_str` 的根，供「历史日 30min 判定」。

    与 `_fetch_min_bars_disk` 的差别：后者固定取「末行最新」的一档（可能不覆盖历史日），
    本函数按目标日截取、跨档合并，保证任意历史日都能取到当时为止的 bars。空/不足 → 空 DataFrame。"""
    import pandas as pd
    ts_code = _min_bars_ts_code(code)
    if not ts_code or freq not in _MIN_BARS_DAYS:
        return pd.DataFrame()
    frames = []
    for tpl in _MIN_BARS_ASOF_FILES:
        fp = _MIN_BARS_DIR / tpl.format(ts=ts_code, freq=freq)
        if not fp.exists():
            continue
        try:
            rows = (json.loads(fp.read_text(encoding="utf-8")) or {}).get("rows") or []
        except Exception:
            continue
        if rows:
            _d = _norm_min_bars(pd.DataFrame(rows))
            if not _d.empty:
                frames.append(_d)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df = df.sort_values("time").drop_duplicates(subset=["time"], keep="last").reset_index(drop=True)
    _end = pd.Timestamp(date_str) + pd.Timedelta(hours=23, minutes=59, seconds=59)
    df = df[df["time"] <= _end].reset_index(drop=True)
    if df.empty:
        return df
    return df.tail(MIN_BARS_KEEP).reset_index(drop=True)


_ACCT_MAP_CACHE = {"ts": 0.0, "map": {}}


# ---- 总览页冷启动快照 + 单飞刷新（2026-10-10） ----
# 症状：每次打开 GUI，首帧的指数板/成交额/成交额历史三个接口都因**冷缓存 + GM 单 worker 池
# 串行 4s 超时**而返回占位符（实测 load_indices → {"indices":[],"error":"指数板取数超时"} 2571ms、
# load_market_turnover → {"available":false} 2567ms）⇒ 用户看到**空白卡片**。
# 同时 `_bounded` 超时后 shutdown(wait=False) 把 worker 连同已经算出的结果一起丢弃（弃工），
# 16 路并发首帧扇出实测活线程 49-55（本征仅 19ms 的接口也被拖到 2.4-3.5s）。
# 对策：把上次**成功且有效**的结果落盘（跨进程复用，内存 TTL 缓存做不到），冷启动立即返回快照
# 并标 stale，后台**单飞**刷新；刷新到达后前端下一轮 10s 轮询自然替换。
#
# ⚠️ 安全契约（交易台不得把过期快照渲染成实时值）：
#   1) 后端一旦从磁盘出数，**必须**带 stale=True + snapshot_day + snapshot_ts；
#   2) 前端必须在 stale 时渲染可见标记（灰显 + "快照 HH:MM:SS"），不得静默替换；
#   3) **只落盘有效结果**（见 _snapshot_write 的调用点校验），绝不落盘 _bounded 的占位符。
_OVERVIEW_SNAPSHOT_DIR = BASE / "t_io" / "cache" / "overview_snapshots"
_OVERVIEW_SNAPSHOT_MAX_AGE = 26 * 3600.0     # 绝对上限：防周一早上把上周五收盘当实时
_SNAPSHOT_LOCK = threading.Lock()

# 单飞在飞表：key -> threading.Event。**不用** `_bounded` 那个每调用新建的池——它超时时
# `shutdown(wait=False)`，之后再 submit 会 RuntimeError: cannot schedule new futures after shutdown。
_OVERVIEW_INFLIGHT = {}
_OVERVIEW_INFLIGHT_LOCK = threading.Lock()


def _snapshot_read(key):
    """读磁盘快照 → {"written_at","snapshot_day","age_sec","payload"} 或 None。

    fail-open：文件坏/缺/超龄 = 没缓存，绝不抛。有效期为 _OVERVIEW_SNAPSHOT_MAX_AGE
    （调用方各自再做同日/跨日判定——实时价类仅当日可用）。
    """
    fp = _OVERVIEW_SNAPSHOT_DIR / f"{key}.json"
    with _SNAPSHOT_LOCK:
        rec = _load_json(fp, None)
    if not isinstance(rec, dict) or not isinstance(rec.get("payload"), dict):
        return None
    try:
        age = _time_mod.time() - float(rec.get("written_at") or 0)
    except Exception:
        return None
    if age < 0 or age > _OVERVIEW_SNAPSHOT_MAX_AGE:
        return None
    rec["age_sec"] = age
    return rec


def _snapshot_write(key, payload):
    """写磁盘快照（tmp + 原子替换；沿用 `_em_boards_disk_cached` 的写法）。

    fail-open：写失败忽略。**调用方必须保证 payload 有效**（非占位、且过 _clean）。
    """
    if not isinstance(payload, dict):
        return
    fp = _OVERVIEW_SNAPSHOT_DIR / f"{key}.json"
    rec = {"written_at": _time_mod.time(),
           "snapshot_day": datetime.now().strftime("%Y-%m-%d"),
           "payload": payload}
    try:
        blob = json.dumps(rec, ensure_ascii=False, default=str)
    except Exception:
        return
    try:
        with _SNAPSHOT_LOCK:
            fp.parent.mkdir(parents=True, exist_ok=True)
            tmp = fp.with_suffix(".tmp")
            tmp.write_text(blob, encoding="utf-8")
            tmp.replace(fp)
    except Exception:
        _swallow("gui._snapshot_write")  # 原裸 pass：计数化（P1-6），行为等价


# ── 沪深逐日成交额「冻结」缓存（2026-10-16）────────────────────────────────
# **为什么需要**：历史日成交额是**事实**，算对一次就永远对；而算它的两条腿会被
# `facade.index_daily` 的**降级**污染 —— 腾讯 ifzq 的指数日线**只有 6 列、没有成交额**，
# `tencent_provider` 在缺字段时**用 volume 顶替 amount**（`:445` 与 `_idx_ensure_cols`，
# 那条为 ratio 口径刻意保留，不能动）⇒ 一旦某腿回退腾讯，该腿 amount 只剩 ~1e8~1e9，
# 与另一腿（GM 真值 ~1e11）相加 = **当天腰斩**且完全静默（owner 2026-10-16 截图：
# 图上一半高、环比 +99%、5 日均量 9108 亿 —— 而真值 1.65 万亿）。
# ⇒ 只把「两腿都可信」的值写进本缓存，**降级的计算绝不覆盖已冻结的好值**。
_HS_DAILY_CACHE_FP = BASE / "t_io" / "state" / "turnover_hs_daily.json"
_HS_CACHE_LOCK = threading.Lock()


def _load_hs_daily_cache() -> dict:
    """{日期: 沪深合计成交额(元)}。文件坏/缺 ⇒ {}（fail-open，绝不抛）。"""
    try:
        d = json.loads(_HS_DAILY_CACHE_FP.read_text(encoding="utf-8"))
        rows = d.get("days") if isinstance(d, dict) else None
        return {str(k): float(v) for k, v in (rows or {}).items()}
    except Exception:
        return {}


def _save_hs_daily_cache(days: dict) -> None:
    """原子写 + 截到最近 400 日（够 1 年窗口 + 裕度，别无限长）。失败静默。"""
    try:
        _items = sorted(days.items())[-400:]
        rec = {"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "note": "沪深两市逐日成交额（元）。**只写入两腿都可信的值**，降级计算不覆盖。",
               "days": dict(_items)}
        with _HS_CACHE_LOCK:
            _HS_DAILY_CACHE_FP.parent.mkdir(parents=True, exist_ok=True)
            tmp = _HS_DAILY_CACHE_FP.with_suffix(".tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_HS_DAILY_CACHE_FP)
    except Exception:
        _swallow("gui._save_hs_daily_cache")  # 原裸 pass：计数化（P1-6），行为等价


def _kick_overview_refresh(key, fn):
    """按 key **单飞**起一次后台刷新；返回 (本次是否由我起, Event)。

    锁内**只做 dict 读写**，绝不跨慢活持锁——否则并发调用者会无界阻塞、失去超时语义。
    失败不毒化单飞：finally 里无论成败都清在飞表，下一轮照常重试（异常绝不当作成功缓存）。
    """
    with _OVERVIEW_INFLIGHT_LOCK:
        ev = _OVERVIEW_INFLIGHT.get(key)
        if ev is not None:
            return False, ev
        ev = threading.Event()
        _OVERVIEW_INFLIGHT[key] = ev

    def _bg():
        try:
            fn()
        except Exception:
            _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
        finally:
            with _OVERVIEW_INFLIGHT_LOCK:
                _OVERVIEW_INFLIGHT.pop(key, None)
            ev.set()

    _th.Thread(target=_bg, name=f"ovw-refresh-{key}", daemon=True).start()
    return True, ev


def _stale_wrap(snap):
    """把磁盘快照包装成可下发的 payload（附 stale 元信息，见安全契约第 1 条）。"""
    out = dict(snap["payload"])
    ts = out.get("ts")
    out.update({"stale": True,
                "stale_age_sec": int(snap["age_sec"]),
                "snapshot_day": snap.get("snapshot_day"),
                "snapshot_ts": ts if isinstance(ts, str) else None,
                "stale_reason": "cold_start"})
    return _clean(out)


def _is_today(snap):
    return snap.get("snapshot_day") == datetime.now().strftime("%Y-%m-%d")


# ---- 东财「所属板块」磁盘缓存层（2026-09-30，突破面板概念列补拉专用） ----


# ---- 东财「所属板块」磁盘缓存层（2026-09-30，突破面板概念列补拉专用） ----
#: 结构 {code: {"ts": epoch, "boards": [{name,kind}]}}；概念不常变，正缓存 7 天，
#: 负缓存（拉空=风控或真无板块）1 天，防风控期反复 8 次重试拖慢扫描。
_EM_BOARDS_DISK_FP = BASE / "t_io" / "cache" / "em_boards.json"
_EM_BOARDS_DISK_TTL = 7 * 86400.0
_EM_BOARDS_DISK_NEG_TTL = 1 * 86400.0
_EM_BOARDS_DISK_LOCK = threading.Lock()
_EM_BOARDS_DISK_MEM = {"data": None}     # 整文件内存镜像，避免逐只重复读盘


def _em_boards_disk_cached(api, code) -> list:
    """东财「所属板块」三级取数：Api 内存缓存(600s) → 磁盘(7天/负1天) → 在线。

    读写全部 **fail-open**（文件坏=没缓存；写失败=忽略），绝不抛。
    `Api._profile_cache` 的 600s TTL 面板重开即失效，磁盘层负责跨进程复用。
    """
    c = str(code).split("_")[0]
    now = _time_mod.time()
    hit = Api._profile_cache.get(c)
    if hit and (now - hit[0]) < Api._PROFILE_TTL:
        return hit[1]
    with _EM_BOARDS_DISK_LOCK:
        if _EM_BOARDS_DISK_MEM["data"] is None:
            raw = _load_json(_EM_BOARDS_DISK_FP, None)
            _EM_BOARDS_DISK_MEM["data"] = raw if isinstance(raw, dict) else {}
        disk = _EM_BOARDS_DISK_MEM["data"]
        rec = disk.get(c)
        if isinstance(rec, dict) and isinstance(rec.get("boards"), list):
            boards = rec["boards"]
            ttl = _EM_BOARDS_DISK_TTL if boards else _EM_BOARDS_DISK_NEG_TTL
            try:
                fresh = (now - float(rec.get("ts") or 0)) < ttl
            except Exception:
                fresh = False
            if fresh:
                Api._profile_cache[c] = (now, boards)
                return boards
    boards = api._em_stock_boards(c)       # 在线补拉（自身 8 次重试、永不抛）
    with _EM_BOARDS_DISK_LOCK:
        disk[c] = {"ts": now, "boards": boards}
        try:
            _EM_BOARDS_DISK_FP.parent.mkdir(parents=True, exist_ok=True)
            tmp = _EM_BOARDS_DISK_FP.with_suffix(".tmp")
            tmp.write_text(json.dumps(disk, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_EM_BOARDS_DISK_FP)
        except Exception:
            _swallow("gui._em_boards_disk_cached")  # 原裸 pass：计数化（P1-6），行为等价
    return boards


def _hunter_is_intraday(date) -> bool:
    """该日期是否为「今日且盘中」（工作日 9:15-15:00）。

    盘中判定集中在此，供「盘中手动跑只算不推飞书」等处复用（2026-09-29）。
    """
    now = datetime.now()
    return (str(date) == now.strftime("%Y-%m-%d")
            and 915 <= now.hour * 100 + now.minute <= 1500
            and now.weekday() < 5)


def _account_of(code) -> str:
    """code → 账户名。**优先**取自「历史成交」台账的 (资金账号, 代码) 持仓，取不到才回退
    accounts_config.json 的 holdings 清单声明（TTL 300s）。

    2026-10-10 owner 定：全站账户信息统一以历史成交为源。历史成交是券商真实成交底账，
    账户名就是券商的资金账号；config 里的 holdings 是人工维护的名单，只在成交流没覆盖到
    （比如另一个账户压根没导）时兜底。
    """
    import time as _t
    base = str(code).split("_")[0]
    if _t.time() - _ACCT_MAP_CACHE["ts"] > 300:
        m = {}
        led = _load_json(TRADE_HISTORY_LEDGER, None)
        if isinstance(led, dict):
            for s in (led.get("stocks") or []):
                acc = s.get("account") or ""
                c = str(s.get("code") or "").split("_")[0]
                if acc and c:
                    m[c] = acc
        cfg = _load_json(STATE_DIR / "accounts_config.json", {}) or {}
        for a, v in (cfg.get("accounts") or {}).items():
            for c in ((v or {}).get("holdings") or []):
                m.setdefault(str(c).split("_")[0], a)   # 历史成交优先，config 只补空缺
        _ACCT_MAP_CACHE.update({"ts": _t.time(), "map": m})
    return _ACCT_MAP_CACHE["map"].get(base, "")


def _trade_history_accounts():
    """历史成交台账里的账户清单（全站账户列表的唯一来源）。未导入 → []。"""
    led = _load_json(TRADE_HISTORY_LEDGER, None)
    if not isinstance(led, dict):
        return []
    return [a for a in (led.get("accounts") or []) if a.get("account")]


def _reconcile_cash():
    """现金口径（净值法 §八）：accounts_config 最新人工 reconcile 的各启用账户
    available（可用资金）之和。取不到返回 (None, "missing")——净值法下 cash 缺失时
    equity/alpha 必须置 null 并标注，禁止硬算。
    2026-09-27：跳过 paper=true 的仿真账户（账户C 国盛掘金仿真），
    防止纸面现金混入真实净值口径（holdings_daily 市值侧也只有实盘持仓）。"""
    fp = PORTFOLIO if PORTFOLIO.exists() else PORTFOLIO_LEGACY
    cfg = _load_json(fp, {}) or {}
    accs = cfg.get("accounts") or {}
    total, found = 0.0, False
    for a in accs.values():
        if not isinstance(a, dict) or not a.get("enabled", True):
            continue
        if a.get("paper"):
            continue
        v = a.get("available")
        if isinstance(v, (int, float)):
            total += float(v)
            found = True
    if not found:
        return None, "missing"
    return round(total, 2), "accounts_config"


# 技术标签 TTL 缓存：GUI 每 10s 轮询 refresh_pb → load_stock_tags_batch（单次约 7-12s，
# 期间大量 pandas + 网络在 pywebview 主线程执行会冻结界面）。改为 TTL 缓存 + 后台异步重算，
# 轮询永远读缓存即时返回，界面不卡。TTL 取 120s：标签变化慢，过长 TTL 减少后台重算的 CPU 尖峰。
# 盘中标签缓存 TTL（2026-10-21 定 120s；**2026-10-30 起 300s**）。
# 实测（t_io/logs/thread_cpu.jsonl 10-30 上午）：每 30 分钟边界起 6~11 个池线程，
# 单核占用冲到 55~62%，全天峰值 69%；而 120s 到期就整批重算一次是持续底噪（安静窗口仍有 18%）。
# 放宽到 300s 后"重复算"约降 2.5×；历史部分由**日线缓存指纹**兜底（缓存一变立刻重算），
# 只牺牲"含当日 forming bar"那几项（bias5/破线/乖离）的新鲜度，最坏晚 5 分钟。
_TAGS_TTL = 300.0

# 30 分钟趋势判定（2026-10-04，方案 doc/solutions/2026-10-04_30分钟趋势判定方案.md）：
# 技术标签的「上行/下行/震荡」由日线斜率改按 30min 三层状态机。开关便于回滚；
# 数据不可用（网络/根数不足）时自动回退日线斜率，保持旧行为。
_TREND30_ENABLED = True
_TAGS_CACHE: dict = {}
_TAGS_LOCK = threading.Lock()
# 正在算的**批次键**集合（2026-10-28 由"全局布尔"改成"按键单飞"，见 _spawn_bg）
_TAGS_RUNNING: set = set()


def _tags_daily_sig(code: str):
    """该票**日线缓存文件**的版本指纹 `(mtime_ns, size)`；取不到 → None。

    为什么需要（2026-10-29 owner 报「688102 明明站上 5 日线，技术标签却写破 5 日线」）：
    标签（MA5/破线/乖离/背离…）**完全由这份日线缓存算出来**，而逐只标签缓存原来只按
    `(代码, offline, 日期)` + TTL 记 —— **缓存补上了新 bar 它也不会重算**。
    实测那天 688102 的标签是在缓存还停在 10-27（收 23.90）时算的（→ 破5日线、乖离 −5.0%），
    之后缓存合并进 10-28/10-29（收 26.47 / 27.21），标签仍被 TTL 钉着，整晚都是错的。
    把指纹并进 key：缓存一变，标签自动作废重算。
    """
    try:
        import core.chart_cache as _cc
        st = _cc.daily_fp(code).stat()
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None


def _tags_key(code, offline, date=None):
    """逐只标签缓存的键 = (代码, offline, 日期, **日线缓存指纹**)。"""
    return (str(code).split("_")[0], bool(offline), str(date or "")[:10],
            _tags_daily_sig(code))


def _tags_ttl_now() -> float:
    """标签缓存 TTL —— **盘中 300s、收盘后 6 小时**（盘中 120s→300s，2026-10-30）。

    实证：15:28 打开 K 线报「load_stock_chart 超时 20000ms」，`gui_freeze.log` 的现场栈里
    6 个线程全在 `_stock_tags_one → get_trend30 → _ir_adx/_ir_atr_wilder`（pandas ewm）
    与 `detect_daily_divergence`（numpy median）—— **盘后每 2 分钟一次的全量标签重算**
    把 GIL 吃满，图表请求排在后面等到超时。

    盘后日线已定稿，标签（30min 状态机 / 背离 / 箱体）**不会再变** ⇒ 没有理由还按 120s 重算。
    """
    try:
        now = datetime.now()
        if now.weekday() >= 5:
            return 6 * 3600.0
        hm = now.strftime("%H:%M")
        if hm >= "15:00" or hm < "09:15":
            return 6 * 3600.0
    except Exception:
        _swallow("gui._tags_ttl_now")  # 原裸 pass：计数化（P1-6），行为等价
    return _TAGS_TTL
# 单只标签的**跨批次**缓存（2026-10-18）：批量缓存按「代码集合指纹」存，猎手(offline=True)/
# 风向标(288 只代表股)/建仓表 的集合各不相同 ⇒ 同一只票会被重复算（每只 ~300ms 的 pandas：
# 精密箱体 + 30min 状态机）。按 (code, offline) 单独缓存，TTL 与批量一致，三处互相复用。
_TAGS_ONE_CACHE: dict = {}
_TAGS_ONE_TTL = 120.0
_TAGS_ONE_MAX = 6000

# ── 逐只标签**落盘缓存**（2026-12-14）──────────────────────────────────────
# 背景：盘中重启 GUI 会丢掉 `_TAGS_ONE_CACHE` 全量内存缓存 ⇒ 猎手池 ~1000 只
# 逐只 0.35s（30min 状态机 pandas）在 2 并发的预算下要连续压 ~3 分钟 GIL，
# 实测 14:06 重启后 GUI 主线程反复冻结 12~48s（gui_freeze.log），多窗口看盘因此
# 长时间不更新。`offline=True` 口径**不含当日 forming bar**，同一天内结果稳定
# ⇒ 天然适合按天落盘。重启后直接读盘，冷启动从分钟级降到秒级。
# 只落 offline=True（批量视图）结果；在线口径（含实时）不落盘，避免把瞬时值固化。
# 键与内存缓存同源（含日线指纹）：缓存补了新 bar ⇒ 指纹变 ⇒ 旧条目自然失效。
_TAGS_DISK_DIR = BASE / "t_io" / "cache" / "stock_tags"
_TAGS_DISK = {"date": None, "mtime": None, "map": {}, "dirty": 0, "last_flush": 0.0}
_TAGS_DISK_LOCK = threading.Lock()


def _tags_disk_key(key) -> str:
    code, offline, d, sig = key
    s = "-" if not sig else f"{sig[0]}:{sig[1]}"
    return f"{code}|{int(bool(offline))}|{d}|{s}"


def _tags_disk_load(day: str) -> dict:
    """当天标签落盘表（mtime 记忆化）；失败/缺失 → {}。"""
    fp = _TAGS_DISK_DIR / f"{day}.json"
    try:
        mt = fp.stat().st_mtime_ns
    except OSError:
        return {}
    with _TAGS_DISK_LOCK:
        if _TAGS_DISK["date"] == day and _TAGS_DISK["mtime"] == mt and _TAGS_DISK["map"]:
            return _TAGS_DISK["map"]
    try:
        m = json.loads(fp.read_text(encoding="utf-8"))
        m = (m.get("items") if isinstance(m, dict) and "items" in m else m) or {}
    except Exception:
        return {}
    if not isinstance(m, dict):
        return {}
    with _TAGS_DISK_LOCK:
        _TAGS_DISK.update({"date": day, "mtime": mt, "map": m, "dirty": 0})
    return m


def _tags_disk_put(day: str, key, val) -> None:
    """写一条（内存表 + 攒够 25 条或 10s 落一次盘）；永不抛。"""
    ks = _tags_disk_key(key)
    data = None
    now = _time_mod.time()
    with _TAGS_DISK_LOCK:
        if _TAGS_DISK["date"] != day:
            _TAGS_DISK.update({"date": day, "mtime": None, "map": {}, "dirty": 0})
        m = _TAGS_DISK["map"]
        m[ks] = {"t": now, "v": val}
        _TAGS_DISK["dirty"] += 1
        if (len(m) > 20000
                or _TAGS_DISK["dirty"] >= 25
                or (now - float(_TAGS_DISK.get("last_flush") or 0.0)) >= 10.0):
            data = dict(m)
            _TAGS_DISK["dirty"] = 0
            _TAGS_DISK["last_flush"] = now
    if data is None:
        return
    try:
        _TAGS_DISK_DIR.mkdir(parents=True, exist_ok=True)
        fp = _TAGS_DISK_DIR / f"{day}.json"
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps({"schema": 1, "day": day, "items": data},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, fp)
        # 只留今天的文件（昨天的已在重启前用不上；历史日查询走内存重算，不依赖这里）
        for old in _TAGS_DISK_DIR.glob("*.json"):
            if old.stem != day:
                try:
                    old.unlink()
                except OSError:
                    pass
    except Exception:
        _swallow("gui._tags_disk_put")

# 「得分相比上一交易日 ↑/↓」用的上一日得分表（2026-10-21）。
# key = 日期字符串，value = (trace 文件 mtime, {code: score})。见 `Api._prev_day_score_map`。
_PREV_SCORE_CACHE: dict = {}

# 突破扫描状态/缓存的同步锁（2026-09-29）。此前 `_breakout_scan`/`_breakout_cache` **零同步**：
# 后台 daemon 线程写、pywebview 线程每 800ms 读 ⇒ 可读到 "status=done 但 stocks 还是上一批"
# 的中间态；force 重扫还能与残留线程重叠写同一 state/磁盘。
_BREAKOUT_LOCK = _scanners._BREAKOUT_LOCK  # 同一锁保护 core.scanners 内的结果缓存


def _sector_avg_pct(stocks):
    """板块内**涨幅有效**成分股的等权平均 → (round(avg, 2) | None, 有效只数)。

    2026-12-01 owner：「选股猎手每个板块的汇总显示平均的涨幅」。
    只算 `pct_valid` 的票——数据缺失/NaN 在行里被兜成 0，直接平均会把板块涨幅拖向 0。
    """
    vals = []
    for s in stocks or []:
        if not isinstance(s, dict) or not s.get("pct_valid"):
            continue
        try:
            vals.append(float(s.get("change_pct")))
        except (TypeError, ValueError):
            continue
    if not vals:
        return None, 0
    return round(sum(vals) / len(vals), 2), len(vals)


def _tier_sector_stocks(stocks, min_members=5):
    """**就地**给一个板块的个股打 龙头/中军/杂毛 —— **按阈值自适应，无固定数量、也不硬凑**。

    设计意图（owner）：**交易替代梯队** —— 龙头涨停买不到时，顺着梯队往下选。
    故三档都用**阈值**判定，数量由板块自身决定：

      · **龙头** = 涨幅 ≥ `max(9.5%, 板块最高涨幅 − LEAD_GAP)`（默认 gap=2pp）＝「最强一档」。
        · 可 **0 个**（板块当日没行情 ⇒ 无龙头，不硬凑）；可 **多个**（并列/接近 ⇒ 多龙头）。
        · 不用"涨停"单一判据：科创板/创业板涨停是 20%，实测半导体当日最强 +14.1%（未涨停）
          ⇒ 按涨停判会得出"最大板块没有龙头"这种废结论。
      · **中军** = 非龙头中 **成交额 ≥ 板块中位数 × MID_MULT**（默认 5 倍）＝资金主战场/核心大票。
        同样可 0 个；数量随板块大小自适应（实测半导体 14 / 锂电池 4 / 电力 5 / AI应用 12）。
      · **杂毛** = 其余。
      · 板块当日成分 < `min_members` 一律不标（1 只的"板块"谈不上梯队）。

    实测输出（2026-10-10 收盘，概念分类口径）：
      半导体150只 最高+14.1% → 龙头1(和林微纳) 中军14(寒武纪/兆易创新/中微公司…)
      锂电池 88只 最高+15.9% → 龙头1(科恒股份)  中军4(天赐材料/赣锋锂业/龙蟠/恩捷)
      电力   44只 最高+10.0% → **龙头2**(振华股份+雄韬股份，并列涨停) 中军5
      机器人 76只 最高 +1.1% → **龙头0**(不硬凑)  中军10

    ⚠️ **实测无前瞻区分度，别当依据用**（`t_io/validation/sector_tier/exp1|exp2`，
    977 池 × 2009 日，行业口径、同板块同日配对、按日聚类 t、分半窗）：
      四种定义（涨幅头名 / 涨幅前3 / 成交额头名 / **连板龙头**）× 4 个持有期 ≈ 全部无差异：
      涨幅头名 vs 杂毛 H=5 仅 −0.021pp(t=−0.40)；成交额头名反而 **−0.302pp(t=−5.7)**；
      连板龙头限定"板块内有连板"时 H=1 **−0.112pp(t=−1.71)**；**分半窗符号翻转**
      （龙头 h1 +0.282 / h2 −0.217）。效应量 ±0.05~0.13pp 远低于往返成本 0.13~0.35pp。
    ⇒ 它的价值在**能不能买到 / 是不是这个板块的钱**（可执行性），**不在预测收益**。

    2026-10-20 静态优先（机器人/军工板块整治）：watchlist 里带 `role`
    （研究核实的真龙头/中军，见 `_roles`）的票**直接用静态标签、跳过动态算法**，
    也不参与阈值统计；`tier_static=True` + `tier_reason` 供前端区分徽章。
    无静态标签的票照旧走下方动态分层（其它板块的唯一来源）。
    """
    roles = _concept_roles()
    for s in stocks:
        st = roles.get(str(s.get("code", "")))
        if st:
            s["tier"] = st["role"]
            s["tier_static"] = True
            if st.get("reason"):
                s["tier_reason"] = st["reason"]
        else:
            s["tier"] = ""
    # 动态分层只覆盖**无静态标签**的票（静态票不进阈值统计、不被改写）
    ok = [s for s in stocks
          if not s.get("tier_static") and s.get("amount") and s.get("change_pct") is not None]
    if len(stocks) < min_members or len(ok) < min_members:
        return
    chgs = [float(s.get("change_pct") or 0) for s in ok]
    amts = sorted(float(s.get("amount") or 0) for s in ok)
    med = amts[len(amts) // 2]
    lead_thr = max(9.5, max(chgs) - LEAD_GAP)
    leads = [s for s in ok if float(s.get("change_pct") or 0) >= lead_thr]
    for s in leads:
        s["tier"] = "龙头"
    mid_thr = med * MID_MULT
    for s in ok:
        if not s["tier"] and float(s.get("amount") or 0) >= mid_thr:
            s["tier"] = "中军"
    # 整个板块**一只都没分层**（无静态、无动态龙头且无中军）⇒ 全不标。
    # 否则会把这批票一律打成"杂毛"——它们只是"板块成员"，不是杂毛（不硬凑的反面同样适用）。
    if not any(s["tier"] for s in stocks):
        return
    for s in ok:
        if not s["tier"]:
            s["tier"] = "杂毛"



LEAD_GAP = 2.0      # 龙头带宽（pp）：涨幅在"板块最高 − 2pp"以内的都算最强一档
MID_MULT = 5.0      # 中军门槛：成交额 ≥ 板块中位数 × 此倍数（资金主战场）


def _market_latest_date():
    """市场最新交易日：优先读指数日线缓存末行（1 个文件、零网络）。"""
    for name in ("index_sh000001.json", "index_sz399001.json"):
        try:
            rows = (_load_json(_DAILY_KLINE_DIR / name, {}) or {}).get("rows") or []
            if rows:
                return str(rows[-1].get("date"))[:10]
        except Exception:
            _swallow("gui._market_latest_date")  # 原裸 pass：计数化（P1-6），行为等价
    return datetime.now().strftime("%Y-%m-%d")


def _compute_ma365_breadth(days=_MA365_MAX_DAYS):
    """全部个股日线缓存 → 每日「收盘价 > MA365（年限）」的股票占比。

    口径（2026-10-18 owner「每日站上年限的股票占比」）：
      · **样本** = 日线缓存 ≥365 根、且**末行 = 最新交易日**的个股 —— 保证是当前仍有行情的票；
        停牌/退市/陈旧缓存不进分母，避免把"没数据"算成"跌破年限"。
      · 每日分母 = 该日有 bar 的样本股；分子 = 当日收盘 > 365 日均线。
      · 只算最近 `days` 个交易日；MA365 用滚动和（O(n)），不建 DataFrame。
      · 全程后台；**单线程 JSON 解析 ~10s**（5500 个文件），2 线程压一下 I/O。

    返回 {computed_at, latest_date, series:[…365…], series20:[…20…], coverage:{files,cohort}}。

    `series20`（2026-10-20 owner：「站上20线公司占比」）= 同一批样本、同一遍解析里顺手算的
    「收盘价 > MA20」占比，窗口 `_MA20_MAX_DAYS`（600 个交易日，够覆盖「自2024-09-01」档）。
    """
    from collections import defaultdict
    from concurrent.futures import ThreadPoolExecutor
    # P2-15（2026-10-26）：整目录 JSON 解析改走 core.chart_cache 的共享记忆化层
    # （dates+closes 轻量投影，键=(路径,mtime_ns,size)）。与板块 MA 宽度共用同一份解析结果，
    # 文件没变 ⇒ 零重解析；猎手回写当日 bar ⇒ mtime 变 ⇒ 只重解析改动的那批。
    # 语义与旧实现逐位一致：len<365 跳过、末行日期闸、close=float(r.get("close") or 0)、
    # 任一行转不动 = 整档跳过（原 try/except → None，层内吞异常 → ((),()) → n<365 → None）。
    from core.chart_cache import daily_close_series as _daily_close_series
    latest = _market_latest_date()
    # 2026-11-26 修复（owner 报「年限宽度 09:30 只剩 1 只样本」）：指数的当日 forming bar
    # 会在 09:1x 就写进指数缓存 ⇒ `latest` 已是"今天"，而个股缓存**还没有**今天的 bar
    # ⇒ 末行闸 `dates[-1] == latest` 把全市场都筛掉，cohort 只剩 1 只（恰好有集合竞价根的）。
    # 开盘前（<09:35）额外接受"上一交易日"作为末行；数据日仍按**实际有数据的最后一天**显示。
    _accept_prev = None
    try:
        _rows0 = (_load_json(_DAILY_KLINE_DIR / "index_sh000001.json", {}) or {}).get("rows") or []
        _ds0 = [str(r.get("date"))[:10] for r in _rows0 if r.get("date")]
        _ds0 = [d for d in _ds0 if d < latest]
        _accept_prev = _ds0[-1] if _ds0 else None
    except Exception:
        _accept_prev = None
    files = [p for p in _DAILY_KLINE_DIR.glob("*.json")
             if p.stem.isdigit() and len(p.stem) == 6]
    total = len(files)
    with _MA365_LOCK:
        _MA365_STATE.update({"done": 0, "total": total, "started": _time_mod.time()})
    counts = defaultdict(lambda: [0, 0])       # date -> [above, total]
    counts20 = defaultdict(lambda: [0, 0])     # 同上，但口径是 20 日均线
    cohort = 0

    def _one(p):
        dates, closes = _daily_close_series(p)
        n = len(closes)
        if n < 365:
            return None
        if dates[-1] != latest and not (_accept_prev and dates[-1] == _accept_prev):
            return None     # 只接受"最新交易日"或"上一交易日"末行（盘中个股当日 bar 可能还没生成）
        start = max(364, n - days)
        s = sum(closes[start - 364:start + 1])
        out = []
        for i in range(start, n):
            ma = s / 365.0
            if ma > 0 and closes[i] > 0:
                out.append((dates[i], closes[i] > ma))
            if i + 1 < n:
                s += closes[i + 1] - closes[i - 364]
        # 站上 20 日线占比（2026-10-20）：同一次解析顺手算，样本/停牌口径与 MA365 完全一致，
        # 只是回看窗口短（20 根）⇒ 能覆盖到本地缓存最早的那根，足以撑起「自2024-09-01」档。
        start20 = max(19, n - _MA20_MAX_DAYS)
        s20 = sum(closes[start20 - 19:start20 + 1])
        out20 = []
        for i in range(start20, n):
            ma20 = s20 / 20.0
            if ma20 > 0 and closes[i] > 0:
                out20.append((dates[i], closes[i] > ma20))
            if i + 1 < n:
                s20 += closes[i + 1] - closes[i - 19]
        return out, out20

    done = 0
    try:
        with ThreadPoolExecutor(max_workers=_MA365_WORKERS) as ex:
            for res in ex.map(_one, files):
                done += 1
                if res:
                    cohort += 1
                    for d, above in res[0]:
                        c = counts[d]
                        c[1] += 1
                        if above:
                            c[0] += 1
                    for d, above in res[1]:
                        c20 = counts20[d]
                        c20[1] += 1
                        if above:
                            c20[0] += 1
                if done % 100 == 0:
                    with _MA365_LOCK:
                        _MA365_STATE["done"] = done
    except Exception:
        _swallow("gui._compute_ma365_breadth")  # 原裸 pass：计数化（P1-6），行为等价

    _MIN_SAMPLE = 200      # 当日样本 <200 只 ⇒ 该日不计入（开盘头几分钟只有少数票有当日 bar，
                           # 0%/100% 这类读数纯属噪声；等盘中有量了自然补上）

    def _to_series(cnt, keep):
        out = []
        for d in sorted(cnt):
            above, tot = cnt[d]
            if tot >= _MIN_SAMPLE:
                out.append({"date": d, "above": above, "total": tot,
                            "pct": round(above / tot * 100, 2)})
        return out[-keep:]

    series = _to_series(counts, days)
    series20 = _to_series(counts20, _MA20_MAX_DAYS)
    # 数据日 = **series 里最后真正有数据的那天**（盘前没 today 的 bar 时就是昨天），
    # 别写 latest（指数 forming bar 的"今天"），否则面板会显示"今天 0%"误导。
    _last_data_day = (series[-1]["date"] if series else
                      (series20[-1]["date"] if series20 else latest))
    rec = {"computed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "latest_date": _last_data_day, "ref_latest": latest,
           "series": series, "series20": series20,
           "coverage": {"files": total, "cohort": cohort}}
    try:
        _MA365_CACHE_FP.parent.mkdir(parents=True, exist_ok=True)
        tmp = _MA365_CACHE_FP.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_MA365_CACHE_FP)
    except Exception:
        _swallow("gui._compute_ma365_breadth")  # 原裸 pass：计数化（P1-6），行为等价
    with _MA365_LOCK:
        _MA365_STATE["done"] = total
    return rec


# ---- 板块「站上5日线 / 20日线」成分股占比（2026-10-20 owner：星空图下方多坐标轴）----
# 数据源 = 概念主板块映射（`_concept_board()`，与 daily_summary 的板块名同源）+ 个股日线缓存。
# 只扫**有主板块**的代码（实测 1690 只 / 5382），单线程解析约 6~8s ⇒ 与年限宽度同一套
# 后台 + 内存/磁盘 SWR，磁盘缓存按数据日复用。
_SECTOR_MA_CACHE_FP = BASE / "t_io" / "cache" / "sector_ma_breadth.json"
_SECTOR_MA_MEM: dict = {"ts": 0.0, "val": None}
_SECTOR_MA_MEM_TTL = 300.0
_SECTOR_MA_STATE: dict = {"running": False, "done": 0, "total": 0}
_SECTOR_MA_LOCK = threading.Lock()
_SECTOR_MA_MAX_DAYS = 520      # 2026-11-29 owner：板块指标拓展到近两年 ⇒ 一次算 520 个交易日
# 历史 end 的单独缓存（2026-10-23 owner：「选了 4月8日，面板没跟着变」）。
# 磁盘档只存**最新**那档；历史日按需后台算、只进内存（cap 12 档，LRU 淘汰）。
_SECTOR_MA_BY_END: dict = {}
_SECTOR_MA_END_RUNNING: set = set()
_SECTOR_MA_END_MAX = 12
# 缓存口径版本：**改样本口径/板块来源时 +1**（否则旧磁盘档会被当新鲜直接回放）。
# 2（2026-10-21）：样本容忍 5 个自然日滞后 + 缓存键加板块指纹 board_fp。
_SECTOR_MA_SCHEMA = 6   # v6: 加多头占比（pct_bull/n_bull，2026-11-04）
                        # v5: 加周线 MACD 红柱占比（pct_wm/n_wm，2026-11-01）


def _watchlist_fp():
    """概念 watchlist 的 mtime 指纹（打标/改板块后必变）。读不到返回 ""。"""
    try:
        return str((BASE / "stock_hunter" / "watchlist_concept.json").stat().st_mtime)
    except Exception:
        return ""


# ---- daily_summary.json（8.3MB）解析产物记忆化（2026-11-22 P1-8）----
# `available_hunter_dates` 只要日期 keys、`_sector_ma_payload` 只要「最新日排名映射」，
# 原来两处各自全量 json.load（实测 0.21s/次）。按 (mtime,size) 指纹记忆化三份产物：
# keys（全量日期键）/ valid_days（值为非空 list 的日期键，升序）/ rank（按日懒建的
# {板块: 排名} 映射，cap 8 日）。文件没变直接回缓存；变了重解析一次重建。全 GUI 共享一份。
_DAILY_SUMMARY_FP = BASE / "stock_hunter" / "history" / "daily_summary.json"
_DAILY_SUMMARY_MEMO: dict = {"fp": None, "keys": None, "valid_days": None, "rank": {}}
_DAILY_SUMMARY_MEMO_LOCK = threading.Lock()


def _dsum_stat_fp():
    """daily_summary.json 的 (mtime,size) 指纹；读不到 → None。"""
    try:
        st = _DAILY_SUMMARY_FP.stat()
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


def _dsum_parse():
    """读文件 → (指纹, dict|None)。解析失败给 None（调用方按空处理，与旧 except 同义）。"""
    fp = _dsum_stat_fp()
    try:
        d = json.loads(_DAILY_SUMMARY_FP.read_text(encoding="utf-8"))
        return fp, (d if isinstance(d, dict) else None)
    except Exception:
        return fp, None


def _dsum_keys():
    """→ (all_keys, valid_days_sorted)；按文件指纹记忆化（P1-8）。"""
    fp = _dsum_stat_fp()
    with _DAILY_SUMMARY_MEMO_LOCK:
        m = _DAILY_SUMMARY_MEMO
        if m["fp"] == fp and m["keys"] is not None:
            return m["keys"], m["valid_days"]
    fp2, d = _dsum_parse()
    keys, valid = [], []
    if d:
        keys = [str(k) for k in d.keys()]
        valid = sorted(str(k) for k, v in d.items() if isinstance(v, list) and v)
    with _DAILY_SUMMARY_MEMO_LOCK:
        m = _DAILY_SUMMARY_MEMO
        if m["fp"] != fp2:
            m["fp"] = fp2
            m["rank"] = {}
        m["keys"], m["valid_days"] = keys, valid
        return m["keys"], m["valid_days"]


def _dsum_rank_for(day):
    """指定日的 {板块名: 排名} 映射；按文件指纹记忆化 + 按日懒建（P1-8）。"""
    if not day:
        return {}
    fp = _dsum_stat_fp()
    with _DAILY_SUMMARY_MEMO_LOCK:
        m = _DAILY_SUMMARY_MEMO
        if m["fp"] == fp and day in m["rank"]:
            return m["rank"][day]
    fp2, d = _dsum_parse()
    rank = {}
    if d:
        try:
            rank = {str(r.get("板块") or "").strip(): int(r.get("排名") or 9999)
                    for r in (d.get(day) or [])}
        except Exception:
            rank = {}
    with _DAILY_SUMMARY_MEMO_LOCK:
        m = _DAILY_SUMMARY_MEMO
        if m["fp"] != fp2:
            m["fp"] = fp2
            m["keys"], m["valid_days"] = None, None     # 指纹变了 ⇒ keys 懒重建
            m["rank"] = {}
        if len(m["rank"]) > 8:
            m["rank"].clear()
        m["rank"][day] = rank
        return rank


def _compute_sector_ma_breadth(days=_SECTOR_MA_MAX_DAYS, end=None):
    """每个板块每日「收盘站上 5 日线 / 20 日线」的成分股占比。

    口径：
      · **板块** = `_concept_board()` 的概念主板块（每只股票只归一个板块，不重复计数）；
        与 `daily_summary.json`（星空图数据源）的板块名同源。
      · **样本** = 该板块内**日线缓存末行 = 最新交易日**的个股 —— 停牌/陈旧缓存不进分母，
        否则会把"没数据"算成"跌破均线"。
      · **站上** = 当日收盘 > N 日简单均线（含当日），与得分里 −70 悬崖 / 20日线观察列同口径。

    返回 {computed_at, latest_date, sectors:[{name, points:[{date,pct5,pct20,pct_conv,
          pct_wm,pct_bull,n,...}]}], coverage:{codes, scanned}}。
    """
    from collections import defaultdict
    # P2-15（2026-10-26）：JSON 解析改走 core.chart_cache 共享记忆化层（详见
    # `_compute_ma365_breadth` 注释）。两个全目录扫描面板共用同一份 (mtime,size) 键的
    # dates+closes 投影 ⇒ 先跑的面板把整池解析热好，后跑的 6~8s → 近零。
    from core.chart_cache import daily_close_series as _daily_close_series
    # `end` 给定时窗口锚在**那一天**（历史日期回看），否则锚在最新交易日。
    latest = str(end).strip()[:10] if end else _market_latest_date()
    board = _concept_board()
    mine = {c: s for c, s in board.items() if s}
    files = [p for p in _DAILY_KLINE_DIR.glob("*.json")
             if p.stem.isdigit() and len(p.stem) == 6 and p.stem in mine]
    total = len(files)
    with _SECTOR_MA_LOCK:
        _SECTOR_MA_STATE.update({"done": 0, "total": total, "started": _time_mod.time()})
    # sec -> date -> [a5, a20, n, aconv, n60, wm红, n_wm, 多头, n_bull]
    #   n60 = 当日有 60 根以上历史（粘合分母）；n_wm = 有 ≥35 周历史（周线 MACD 分母）；
    #   n_bull = 有 80 根以上历史（MA60 的 20 日前值可算，多头分母）
    counts = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0, 0, 0]))
    scanned = 0

    def _one(p):
        sec = mine.get(p.stem)
        # dates/closes 是**缓存本体**（tuple / array）⇒ 只读；end 过滤另行产出新列表，
        # 与原「rows = [r for r in rows if date <= latest]」保序过滤同义。
        # ⚠️ 已知边角差异（实务不发生）：若某档在 end 之后存在非数值 close 串，
        # 旧实现先过滤再转换 ⇒ 能逃过；本层解析期转换 ⇒ 整档跳过。两者都是"该档不计入"，
        # 且本缓存由自有管线 json.dumps 数值写出，不会产生非数值 close。
        dates, closes = _daily_close_series(p)
        # 历史 end：只取 ≤ 该日的 bar（否则算的还是最新那段）
        if end:
            _f = [(d, c) for d, c in zip(dates, closes) if d <= latest]
            dates = [d for d, _ in _f]
            closes = [c for _, c in _f]
        if len(dates) < 20:
            return None
        _last = dates[-1]
        # 2026-10-21：**容忍 5 个自然日的滞后**（原来要求"末行=最新交易日"，一刀切）。
        # 起因：owner 新加的大消费/黄金/数据要素 194 只此前不在猎手池 ⇒ 从没被扫过 ⇒
        # 缓存停在 T-1，被这条闸整批剔除 ⇒ 新能源板块样本塌成 n=6 / n=1 / n=0，占比看着像坏了。
        # 停牌/长期不更新的仍排除（超过 5 天不进分母，否则会把"没数据"算成"跌破均线"）。
        if _last != latest:
            try:
                _lag = (datetime.strptime(latest, "%Y-%m-%d")
                        - datetime.strptime(_last, "%Y-%m-%d")).days
            except Exception:
                _lag = 99
            if _lag > 5:
                return None
            _carry = True
        else:
            _carry = False
        n = len(closes)
        _wflags = _weekly_macd_flags_by_date(dates, closes)   # 周线 MACD 红柱（逐日）
        # 2026-11-04 owner：「再增加一个指标，多头占比」——口径 = 日线三态的多头
        # （MA60 的 20 交易日变化率 > +3%，与 core.position_structure.MA60_FLAT_PCT 同源）。
        # 这里预先把 MA60 逐日算出来（O(n) 滑窗），判定时再取 20 日前那根。
        from core.position_structure import MA60_FLAT_PCT as _MA60_FLAT
        _ma60 = [None] * n
        _run60 = 0.0
        for _i in range(n):
            _run60 += closes[_i]
            if _i >= 60:
                _run60 -= closes[_i - 60]
            if _i >= 59:
                _ma60[_i] = _run60 / 60.0
        start = max(19, n - days)
        s5 = sum(closes[start - 4:start + 1])
        s20 = sum(closes[start - 19:start + 1])
        # 2026-10-23 owner：「这个面板再加一个**均线粘合占比**」。
        # 口径与 `core.ma_reclaim.convergence_state` 完全一致：MA5/10/20/30/60 的相对离散度
        # (max-min)/close ≤ 3%。⚠️ 需要 ≥60 根历史 ⇒ 分母单独算（`n60`），
        # 上市不足 60 天的票不算进粘合的分母（否则会把"没数据"算成"不粘合"）。
        from core.ma_reclaim import (CONV_THR as _CONV_THR,
                                     CONV_THR_SHORT as _CONV_THR_S,
                                     RECLAIM_PERIODS as _MAS)
        rolls = {p: sum(closes[start - p + 1:start + 1]) for p in _MAS if start - p + 1 >= 0}
        _can_conv = len(rolls) == len(_MAS)
        out = []
        for i in range(start, n):
            if closes[i] > 0:
                conv = None
                if _can_conv:
                    _m = [rolls[p] / p for p in _MAS]
                    _sp5 = (max(_m) - min(_m)) / closes[i] * 100.0
                    _ms = _m[:3]
                    _sps = (max(_ms) - min(_ms)) / closes[i] * 100.0
                    # 与「均线粘合」标签同一条规则：五线≤3% **或** 短线(5/10/20)≤2%
                    conv = (_sp5 <= _CONV_THR) or (_sps <= _CONV_THR_S)
                _wf = _wflags[i] if _wflags else None
                # 多头：需要 i-20 那根 MA60（i≥79）；判不了 ⇒ None（不进分母）
                _bull = None
                if i >= 79 and _ma60[i - 20]:
                    _bull = bool((_ma60[i] / _ma60[i - 20] - 1.0) > _MA60_FLAT)
                out.append((dates[i], closes[i] > s5 / 5.0, closes[i] > s20 / 20.0, conv, _wf, _bull))
            if i + 1 < n:
                s5 += closes[i + 1] - closes[i - 4]
                s20 += closes[i + 1] - closes[i - 19]
                for _p in rolls:
                    rolls[_p] += closes[i + 1] - closes[i + 1 - _p]
        # 2026-10-21：缓存停在 T-1 的（停牌 / 还没被本轮扫描刷到）**把最后状态顺延到今天**。
        # 不顺延的话，最新那一天的分子分母只算到"当天有 bar 的股票"——新加的板块 123 只里
        # 只有 6 只有今日 bar ⇒ 图上显示"50%（6只）"，看着像坏了。顺延用的是它自己的收盘与均线
        # （停牌股价格本来就不动），不是把"没数据"当成"跌破均线"。
        if _carry and out:
            out.append((latest,) + tuple(out[-1][1:]))    # 全部指标按最后状态顺延
        return sec, out

    done = 0
    try:
        for p in files:                     # 单线程（JSON 解析持 GIL，与 ma365 同一结论）
            res = _one(p)
            done += 1
            if res:
                sec, out = res
                scanned += 1
                per = counts[sec]
                for d, a5, a20, conv, wf, bull in out:
                    c = per[d]
                    c[2] += 1
                    if a5:
                        c[0] += 1
                    if a20:
                        c[1] += 1
                    if conv is not None:
                        c[4] += 1                      # n60：有 60 根历史、可判粘合的只数
                        if conv:
                            c[3] += 1
                    if wf is not None:                 # 周线 MACD（需 ≥35 周历史，分母单独算）
                        c[6] += 1
                        if wf:
                            c[5] += 1
                    if bull is not None:               # 多头（需 80 根历史：MA60 要跟 20 日前比）
                        c[8] += 1
                        if bull:
                            c[7] += 1
            if done % 200 == 0:
                with _SECTOR_MA_LOCK:
                    _SECTOR_MA_STATE["done"] = done
    except Exception:
        _swallow("gui._compute_sector_ma_breadth")  # 原裸 pass：计数化（P1-6），行为等价

    sectors = []
    for sec, per in counts.items():
        pts = [{"date": d, "pct5": round(a5 / t * 100, 2), "pct20": round(a20 / t * 100, 2), "n": t,
                "pct_conv": (round(ac / n60 * 100, 2) if n60 else None), "n60": n60,
                # 2026-11-01：周线 MACD 柱子 >0 的占比（分母=有 ≥35 周历史的只数）
                "pct_wm": (round(wr / wn * 100, 2) if wn else None), "n_wm": wn,
                # 2026-11-04：日线多头（MA60 20 日变化率 > +3%）占比（分母=有 80 根以上历史的只数）
                "pct_bull": (round(ab / nb * 100, 2) if nb else None), "n_bull": nb}
               for d, (a5, a20, t, ac, n60, wr, wn, ab, nb) in sorted(per.items()) if t]
        if pts:
            sectors.append({"name": sec, "points": pts[-days:]})
    rec = {"schema": _SECTOR_MA_SCHEMA,
           "computed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "latest_date": latest, "end_date": latest, "sectors": sectors,
           # 2026-10-21：**把板块映射的指纹一起存**。原来只比 `latest_date` ⇒ owner 新加
           # 「大消费/黄金/数据要素」后，数据日没变 ⇒ 永远判"新鲜" ⇒ 面板一直显示旧板块集，
           # 新板块不出现（"占比没有更新"）。指纹 = watchlist mtime，任何打标都会变。
           "board_fp": _watchlist_fp(),
           "coverage": {"codes": len(mine), "scanned": scanned}}
    if not end:                       # 只有"最新"那档写磁盘；历史档只进内存
        try:
            _SECTOR_MA_CACHE_FP.parent.mkdir(parents=True, exist_ok=True)
            tmp = _SECTOR_MA_CACHE_FP.with_suffix(".tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_SECTOR_MA_CACHE_FP)
        except Exception:
            _swallow("gui._one")  # 原裸 pass：计数化（P1-6），行为等价
    with _SECTOR_MA_LOCK:
        _SECTOR_MA_STATE["done"] = total
    return rec




# ---- 首帧信号（2026-10-22）---------------------------------------------------------
# 开机预热（`_boot_warmup`：一只票的完整 load_stock_chart + 三路并行预热）会一口气拉起
# 十条 GIL 重的线程；而前端首帧的 `available_dates` 也在这时到 —— 冷启动的 import 锁 +
# 预热线程一起抢，实测首帧调用可能被拖到 20s 投递上限之外，页面直接报「无法连接后端」白开一次。
# 这里让预热**等首帧的第一次 js_api 调用到达**再开始（最多等 20s，后端卡死时不至于永挂）。
_UI_SEEN = threading.Event()
# 2026-12-16：首帧 `load_day` 返回后打点（`Api.load_day` finally 里 set）。开机预热里的
# `load_stock_chart(_first)` 是 5s 级重活；只等 `_UI_SEEN`（available_dates 就打点）会让它
# 与首帧 load_day / 首轮轮询同时起 —— 实测 load_day 往返 6.1s、load_quotes 2.1s、
# poll_live_bundle 5.3s。等这个事件再开跑重活，把首帧渲染窗口让出来。
_FIRST_LOAD_DONE = threading.Event()
# 2026-12-16：`import-prewarm` 线程完成打点。gm-health-probe 与它同时 import `core.market_data`
# 链时会互相卡 import 锁（实测 probe 从 ~1s 被拖到 16s）；等它完成再跑 GM 探测。
_IMPORT_PREWARM_DONE = threading.Event()

# ---- 启动耗时探针（2026-12-16）-----------------------------------------------------
# 设环境变量 `GUI_BOOT_TRACE=1` 时把关键节点带相对时间打到 stdout（main.py 拉起 GUI 时
# stdout 是 DEVNULL，排查需手工 `python gui.py` 或重定向）。默认关闭、零开销。
_BOOT_PROBE_T0 = _time_mod.time()


def _boot_trace(msg):
    try:
        _on = str(os.environ.get("GUI_BOOT_TRACE") or "").strip()
        if not _on or _on == "0":
            return
        print(f"[boot +{_time_mod.time() - _BOOT_PROBE_T0:.2f}s] {msg}", flush=True)
    except Exception:
        pass


class Api:
    """暴露给前端的 js_api 方法（pywebview 序列化返回值）。"""

    # 东财标的（平均股价）短缓存 {secid: (ts, price, pre_close, src)}，见 _em_last_price
    _em_cache = {}
    # 东财「所属板块」缓存 {code: (ts, boards)}，见 load_stock_profile（TTL 见 _PROFILE_TTL）
    _profile_cache = {}
    _PROFILE_TTL = 600.0
    # 两市成交额缓存 {"payload": (ts, payload)}，见 load_market_turnover
    _turnover_cache = {}
    # 近 N 日成交额缓存 {天数: (ts, payload)} —— **按天数分槽**（2026-10-16）：
    # 单槽时"60 天先预热、250 天请求"会拿到 60 天的数据。见 load_turnover_history
    _turnover_hist_cache = {}
    # 指数板缓存 {"payload": (ts, payload)}，见 load_indices（2026-10-10：原先**无** TTL，
    # 每 10s 轮询都重打 GM index_snapshot，是冷启动窗口 GM 负载的直接来源）
    _indices_cache = {}
    # P1-9（2026-10-25）：TTL 10.0 → 12.0。前端 refreshIndexBoard 挂在 refreshLive 的
    # 10s 非重叠轮询上（app.js startLivePoll），TTL == 轮询周期即相位对齐。
    # ⚠️ 方向必须是 TTL **大于**轮询周期：SWR 的 miss 条件是 age >= TTL，worker
    # （GM index_snapshot + 东财兜底，~1-2s）完成后才写时间戳 ⇒ 下一拍缓存年龄
    # ≈ 10 - 1.5 ≈ 8.5s。TTL=8.0 会让**每一拍**都 miss（每 10s 必重拉，比现状更差）；
    # TTL=12.0 > 8.5s ⇒ 隔拍命中内存热缓存，实际约 20s 才重拉一次，负载减半。
    _INDICES_TTL = 12.0
    # 持仓日快照落盘指纹 {str(fp): fingerprint}（P1-10，见 _write_daily_holdings）：
    # 内容没变就跳过全量重写。dict 读写靠 GIL 即可，竞态最坏多写一次、绝不丢写。
    _holdings_write_fp = {}

    def __init__(self):
        self._dates_cache = None
        # 建仓/加仓信号增量轮询内存态
        self._pos = {"date": None, "offset": 0, "seen": set()}

    # ---------- 日期发现 ----------
    def available_dates(self):
        _boot_trace("available_dates called")
        _UI_SEEN.set()          # 首帧已到 ⇒ 允许开机预热开跑（见 `_boot_warmup`）
        dates = set()
        for p in OUT.glob("daily_review_*.json"):
            stem = p.stem
            if stem.startswith("daily_review_") and len(stem) == len("daily_review_") + 10:
                dates.add(stem[len("daily_review_"):])
        # 2026-10-09：支持「对历史任意一天扫描/复盘」——补入有建仓扫描留痕的日期 + 最近 60 个交易日，
        # 使前端日期下拉可选中历史日（选中后点「盘后重跑」即对该日重放扫描）。
        for p in TRACES.glob("position_builder_*.jsonl"):
            stem = p.stem
            if stem.startswith("position_builder_") and len(stem) == len("position_builder_") + 10:
                dates.add(stem[len("position_builder_"):])
        from datetime import timedelta
        _d = datetime.now()
        _added = 0
        while _added < 60:
            _d -= timedelta(days=1)
            if _d.weekday() < 5:                       # 近似交易日（节假日空跑无副作用）
                dates.add(_d.strftime("%Y-%m-%d"))
                _added += 1
        today = datetime.now().strftime("%Y-%m-%d")
        dates.add(today)  # 今天始终在首位（默认选中今天进入LIVE，即使盘前尚无数据）
        return sorted(dates, reverse=True)

    # ---------- 单日完整载荷 ----------
    def _pb_cold_start_ready(self) -> bool:
        """冷启动判定：`load_day` 是否该同步算建仓表聚合。

        背景（2026-10-11 实测）：`load_day` → `_agg_position_builder` → 首次 `import
        pandas / analysis.divergence / analysis.m30_features` 要 ~1.8s，而前端首帧正好
        撞在预热线程还没导完的时刻 ⇒ **全堵在 import 锁**上。实测把这一项打桩后，
        首帧 **2.11s → 0.92s**，`load_day` 本身 **1854ms → 133ms**。

        为什么可以跳过而不错：`refresh_pb`（[`gui.py:refresh_pb`]）调的是**同一个**
        `_agg_position_builder`，且前端 `_startStaggered("live", …, offset=0)` 在
        `init()` 之后**几乎立即**触发 `refreshLive` → `refresh_pb`，把结果**覆盖**回去
        （而且它的版本还多带个股技术标签）。即冷启动那次同步计算**算了就扔**。

        ⚠️ 只在**模块尚未导入**时跳过。稳态（已导入）仍同步计算 ⇒ 切日期等既有路径
        行为**完全不变**，不引入"切日期后建仓表空 10s"的回归。
        """
        return "pandas" in sys.modules and "analysis.divergence" in sys.modules

    def _init_marks_payload(self):
        """启动三小件并入 load_day（2026-11-22 P2-5）：重点关注 / 猎手标红 / 周线MACD上次轮巡。

        原来前端 init 阶段各发一个 apiCall（load_focus_codes / load_red_marks /
        weekly_macd_status），与首帧 10+ 个扇出挤 6 个在飞名额。载荷即各端点原样
        返回（前端按原形状消费）；单键失败静默，绝不影响 load_day 主载荷。
        """
        out = {}
        for key, fn in (("focus_codes", self.load_focus_codes),
                        ("red_marks", self.load_red_marks),
                        ("weekly_macd_status", self.weekly_macd_status),
                        ("monthly_macd_status", self.monthly_macd_status)):
            try:
                out[key] = fn()
            except Exception:
                _swallow("gui._init_marks_payload")  # 原裸 pass：计数化（P1-6），行为等价
        return out

    def load_day(self, date=None):
        """首帧日期加载（2026-12-16：薄包装 — 完成后置 `_FIRST_LOAD_DONE` 供开机预热错峰）。"""
        _t0 = _time_mod.time()
        try:
            return self._load_day_impl(date)
        finally:
            _FIRST_LOAD_DONE.set()
            _boot_trace(f"load_day handler {_time_mod.time() - _t0:.2f}s date={date}")

    def _load_day_impl(self, date=None):
        if not date:
            dates = self.available_dates()
            if not dates:
                return {"date": None, "error": "未找到 daily_review_*.json，请先运行 daily_review.py"}
            date = dates[0]

        out = {"date": date}
        today = datetime.now().strftime("%Y-%m-%d")
        dr_path = OUT / f"daily_review_{date}.json"
        if not dr_path.exists():
            # 今天盘中可能尚无 daily_review；**历史交易日**也返回部分载荷，供「对历史任意一天
            # 扫描/复盘」——daily_review 缺失不应挡住建仓表渲染（未扫过则该表显示"无扫描结果"，
            # 用户点「盘后重跑」即对该日重放）。
            try:
                _wd = datetime.strptime(date, "%Y-%m-%d").weekday()
            except Exception:
                _wd = 5
            if date == today or (TRACES / f"position_builder_{date}.jsonl").exists() or _wd < 5:
                out.update({
                    "sig_stat": {}, "shadow": {"total": None, "near": {}},
                    "qty_freeze": {}, "closed_loop": {}, "audit_problems": None,
                    "settle": {}, "watch": {}, "kpi": {},
                    "positions": self._load_positions(date, {}),
                    # 冷启动（模块未导入）跳过同步聚合 → 首帧不等那 ~1.8s 首次导入；
                    # 前端 init 后立即调 refresh_pb 补齐（同款见上方 _pb_cold_start_ready）
                    "position_builder": (self._agg_position_builder(date)
                                         if self._pb_cold_start_ready()
                                         else {"rows": [], "counts": {},
                                               "cold_start_pending": True}),
                    "stage_board": self._load_stage_board(),
                    "portfolio_config": self.load_portfolio_config(),
                    "state_revision": self.state_revision(),
                    "report_md": "", "name_map": {},
                })
                out.update(self._init_marks_payload())   # P2-5：启动三小件并入
                return _clean(out)
            return {"date": date, "error": f"无 {date} 复盘数据"}

        try:
            dr = json.loads(open(dr_path, encoding="utf-8").read())
        except Exception as e:
            return {"date": date, "error": f"读取 {dr_path.name} 失败: {e}"}

        out["sig_stat"] = dr.get("sig_stat", {})
        out["shadow"] = {"total": dr.get("shadow_total"), "near": dr.get("shadow_near_±3", {})}
        out["qty_freeze"] = dr.get("qty_freeze", {})
        out["closed_loop"] = dr.get("closed_loop", {})
        out["audit_problems"] = dr.get("audit_problems")
        out["settle"] = dr.get("settle", {})
        out["watch"] = dr.get("watch", {})

        # KPI：优先独立文件，缺失时回退到日复盘内嵌 kpi
        kpi_fp = OUT / f"kpi_{date}.json"
        if kpi_fp.exists():
            out["kpi"] = _load_json(kpi_fp, {})
        else:
            out["kpi"] = dr.get("kpi", {})

        out["positions"] = self._load_positions(date, out.get("kpi", {}))
        # 同 1050 行处：冷启动跳过同步聚合（见 _pb_cold_start_ready 的说明）
        out["position_builder"] = (self._agg_position_builder(date)
                                   if self._pb_cold_start_ready()
                                   else {"rows": [], "counts": {},
                                         "cold_start_pending": True})
        out["stage_board"] = self._load_stage_board()

        out["portfolio_config"] = self.load_portfolio_config()
        # 2026-11-02：文件版本指纹（holdings/accounts/ledger 的 mtime+size）——
        # 前端比对后只重拉受影响的面板（仓位管理器 / 图表分析），不必整页重载。
        out["state_revision"] = self.state_revision()
        out["name_map"] = self._build_name_map(
            out["sig_stat"], out["position_builder"], out["positions"]["current"]
        )
        out.update(self._init_marks_payload())   # P2-5：启动三小件并入（见该方法说明）
        return _clean(out)

    def _build_name_map(self, sig_stat, pb, current):
        """汇总各数据源构建 {code: name} 映射，供信号条/持仓/结算显示股票名。
        （828fcea6 误删本方法只留调用，load_day 完整路径会 AttributeError；此处恢复原实现）"""
        names = dict(NAMES)
        for src in (sig_stat, current):
            for code, info in (src or {}).items():
                nm = info.get("name") if isinstance(info, dict) else None
                if nm:
                    names[code] = nm
        for code, rec in ((pb or {}).get("by_code") or {}).items():
            for bucket in rec.values():
                row = bucket.get("best") or bucket.get("latest")
                if row and row.get("name"):
                    names[code] = row["name"]
        return names

    # ---------- K4 跨日胜率 ----------
    def kpi_trend(self, days=10):
        dates = self.available_dates()[: int(days)]
        pts = []
        for d in reversed(dates):
            k4 = None
            kpi_fp = OUT / f"kpi_{d}.json"
            if kpi_fp.exists():
                k4 = _load_json(kpi_fp, {}).get("K4_rolling_wr")
            else:
                dr = _load_json(OUT / f"daily_review_{d}.json", {})
                k4 = dr.get("kpi", {}).get("K4_rolling_wr")
            if not k4:
                continue
            buy = k4.get("buy") or {}
            sell = k4.get("sell") or {}
            pts.append({
                "date": d,
                "buy_wr": buy.get("wr"),
                "buy_n": buy.get("n"),
                "sell_wr": sell.get("wr"),
                "sell_n": sell.get("n"),
            })
        return _clean(pts)

    # ---------- 两市成交额（2026-09-30） ----------
    # 成交额只看分钟线（见 _market_turnover 的三条口径说明），60s 去重：GUI 10s 轮询不至于每轮打两次 GM。
    _TURNOVER_TTL = 60.0

    @staticmethod
    def _turnover_ttl_for(payload):
        """内存去重窗口：**有效结果 60s，失败结果只压 8s**（2026-10-21）。

        原来失败也按 60s 缓存 ⇒ 一次瞬时 GM 失败就让卡片空白整整一分钟，而下一分钟还要再
        付一次 GM 超时（12s×2 腿）。失败不是有价值的信息，不该长期占坑。
        """
        return Api._TURNOVER_TTL if (payload or {}).get("available") is True else 8.0

    def load_market_turnover(self):
        """两市成交额。三段式（2026-10-10）：内存热 → 磁盘快照(stale) → 踢单飞刷新+短等。

        **不再走 `_bounded`**：那个超时会 shutdown(wait=False) 把 worker 连结果一起丢弃（弃工），
        冷启动每 10s 白跑一次完整慢路径。现在慢路径活在单飞后台线程里、必然跑完并写缓存+落盘。
        策略：冷启动立即返回**当日**磁盘快照并标 stale（首屏不再空白），后台刷新到达后前端
        下一轮 10s 轮询自然替换。跨日快照直接丢弃——指数板/成交额是**实时价**，隔夜值当实时是误读。
        """
        now = _time_mod.time()
        hit = Api._turnover_cache.get("payload")
        if hit and (now - hit[0]) < self._turnover_ttl_for(hit[1]):
            return hit[1]                                      # 1) 内存热
        _, ev = _kick_overview_refresh("market_turnover", self._market_turnover_impl)
        snap = _snapshot_read("market_turnover")
        if snap and _is_today(snap):
            return _stale_wrap(snap)                           # 2) 当日快照 + stale
        if ev.wait(0.8):                                       # 3) 首次运行（无快照）：短等真实值
            hit = Api._turnover_cache.get("payload")
            if hit:
                return hit[1]
        return {"available": False, "warming": True}

    def load_turnover_live(self):
        """多窗口看盘的「两市成交额」小卡（2026-11-17 owner：把成交额读数嵌进看盘窗）。

        口径沿用原桌面浮窗（浮窗已于 2026-11-17 删除），两件事分开取：
          · 分子 = 腾讯指数实时快照三腿（10 秒级，**含正在走的那根 5min bar**）；
          · 分母 = 上一交易日**同一时刻**累计 —— 用 `load_market_turnover()` 下发的
            `prev_cum`（逐 **1min** 累计曲线）按当前秒插值（`core.turnover_base`）。
        分母缺曲线时才退回 5min 边界值，并在 `src` 如实标注。

        返回 {available, amount, base, delta, pct, projected, hm, day, prev_day, src,
              label, bse_included, fetched_at}。

        P0-4（2026-11-22）：原先**无任何缓存**，前端 10s 一拍每拍都直连腾讯三腿快照。
        加 6s 实例内存缓存（与 `_quotes_cache` 同款 getattr 惰性模式；实例级而非类级——
        类级会让逐用例新建 Api() 的离线测试串档），命中直接回**深拷贝**
        （防调用方改缓存；pywebview 序列化侧本来就不改，双保险）。失败结果同样缓存，
        腾讯挂掉时不打网络风暴。
        """
        _now_ts = _time_mod.time()
        _mem = getattr(self, "_turnover_live_mem", None)
        if _mem and (_now_ts - float(_mem.get("ts") or 0.0)) < 6.0:
            return copy.deepcopy(_mem["payload"])      # 命中直接回（深拷贝防改缓存）
        from core.turnover_base import interp_prev_base
        pay = self.load_market_turnover() or {}
        # 2026-12-17 卡顿修复：腾讯三腿 requests.get（timeout 3s）原来**在 js_api 线程同步**，
        # 慢网/被墙时一次 3s+ 堵死 pywebview 串行队列（慢日志 load_turnover_live 7~17s）。
        # 改为实例内 SWR：首个请求取一次同步兜底（测试/首帧契约），之后过期只踢后台单飞，
        # 永远立刻返回上一份（旧值立返）。
        _tmem = getattr(self, "_tx_legs_mem", None)
        if _tmem is None:
            _tmem = self._tx_legs_mem = {"ts": 0.0, "val": None, "running": False, "lock": threading.Lock()}
        _lt_now = _time_mod.time()
        with _tmem["lock"]:
            _lt_val = _tmem["val"]
            _lt_age = _lt_now - float(_tmem["ts"] or 0.0)
            _lt_run = bool(_tmem["running"])
        if _lt_val is None:
            # 首帧：保留一次性同步（含测试 mock 契约）；之后走后台
            legs = _tx_index_amount()
            if legs:
                with _tmem["lock"]:
                    _tmem["val"] = dict(legs)
                    _tmem["ts"] = _time_mod.time()
        else:
            legs = _lt_val
            if _lt_age >= 5.0 and not _lt_run:
                with _tmem["lock"]:
                    if not _tmem["running"]:
                        _tmem["running"] = True
                        _run_bg = True
                    else:
                        _run_bg = False
                if _run_bg:
                    def _refresh_legs(_m=_tmem):
                        try:
                            _v = _tx_index_amount()
                            if _v:
                                with _m["lock"]:
                                    _m["val"] = dict(_v)
                                    _m["ts"] = _time_mod.time()
                        except Exception:
                            _swallow("gui.load_turnover_live.legs")
                        finally:
                            with _m["lock"]:
                                _m["running"] = False
                    threading.Thread(target=_refresh_legs, daemon=True,
                                     name="turnover-live-legs").start()
        live = sum(legs.get(c, 0.0) for c in _TX_INDEX_LEGS) if legs else 0.0
        if not (live > 0):
            out = _clean({"available": False, "error": "腾讯指数快照不可用（三腿全缺）"})
            self._turnover_live_mem = {"ts": _now_ts, "payload": copy.deepcopy(out)}
            return out
        now = datetime.now()
        hm = now.strftime("%H:%M")
        in_session = now.weekday() < 5 and "09:15" <= hm <= "15:00"
        base, src = None, ""
        if in_session:
            base, src = interp_prev_base(pay.get("prev_cum"), now), "插值"
        if not (isinstance(base, (int, float)) and base > 0):
            base = pay.get("amount_prev_same_hm") if in_session else pay.get("amount_prev")
            src = "5min边界" if in_session else "全日"
        out = {"available": True, "amount": live, "hm": hm,
               "day": pay.get("day"), "prev_day": pay.get("prev_trading_day"),
               "bse_included": bool(legs.get("bj899050")),
               "src": src,
               "fetched_at": now.strftime("%H:%M:%S"),
               "label": "vs昨日同期" if in_session else "vs昨日全日"}
        if isinstance(base, (int, float)) and base > 0:
            out.update({"base": float(base), "delta": live - float(base),
                        "pct": (live / float(base) - 1.0) * 100.0})
            # 预计全日：沿用卡片那条 U 型外推的比例（历史同时刻占全日比）
            frac = pay.get("proj_frac")
            if isinstance(frac, (int, float)) and 0 < frac <= 1:
                out["projected"] = live / frac
        out = _clean(out)
        self._turnover_live_mem = {"ts": _now_ts, "payload": copy.deepcopy(out)}
        return out

    # 证券/银行/保险 涨幅 + 涨跌家数（2026-11-21 owner）：多窗口看盘标题栏、10 秒级。
    _SECTOR_PCT_MEM: dict = {"ts": 0.0, "val": None}
    _SECTOR_PCT_RUN: dict = {"running": False}
    _SECTOR_PCT_LOCK = threading.Lock()
    # 最后一次**成功**的涨跌家数（2026-11-25 owner「实时未更新」）：情绪面板那条 60s 盘中
    # 读数首拍常撞上"内存还没热"（东财 12s SWR 冷启）⇒ 显示 —。这里留一份 last-good，
    # 只要成功过一次就永远有数（带来源时间，前端如实标）。
    _BREADTH_LAST: dict = {"up": None, "down": None, "flat": None, "ts": "", "src": ""}

    def load_mw_head_stats(self):
        """多窗口标题栏：证券/银行/保险 涨幅 + 沪深北涨跌家数（10 秒刷新）。

        **SWR，js_api 线程零网络**（2026-11-24 owner 报 UI 卡顿；AGENTS.md 铁律②）：
          · 有旧值 ⇒ **立即返回**（哪怕略旧），过期(≥12s)时后台单飞刷新；
          · 从未成功过 ⇒ 返回 {warming: True}，前端显示"读取中"；
          · 绝不在调用线程上打网络：此前每 10s 一拍在本线程同步跑 1(THS×3)+1(东财) 个请求，
            慢网下 0.8~4s，pywebview 串行队列被堵 ⇒ 整界面"点了没反应"。
        返回 {available, items:[{name,price,pct}], up, down, flat, src, ts}。
        """
        now = _time_mod.time()
        mem = self._SECTOR_PCT_MEM
        val = mem.get("val")
        age = now - float(mem.get("ts") or 0.0)
        if val is None or age >= 12.0:
            with self._SECTOR_PCT_LOCK:
                if not self._SECTOR_PCT_RUN["running"]:
                    self._SECTOR_PCT_RUN["running"] = True
                    threading.Thread(target=self._refresh_mw_head_stats, daemon=True,
                                     name="mw-head-stats").start()
        if val is None:
            return _clean({"available": False, "warming": True})
        return val

    def _refresh_mw_head_stats(self):
        """后台刷新（单飞）。成功才写内存；失败保持旧值，下一拍再试。"""
        try:
            rows = _ths_sector_pcts()
            items = [{"name": n, "price": p, "pct": c} for n, p, c in rows if c is not None]
            up, dn, fl, _src = _em_market_breadth()
            _ts = datetime.now().strftime("%H:%M:%S")
            if items:
                out = {"available": True, "items": items, "up": up, "down": dn, "flat": fl,
                       "src": _src, "ts": _ts}
            elif up is not None:
                out = {"available": True, "items": [], "up": up, "down": dn, "flat": fl,
                       "src": _src, "ts": _ts}
            else:
                out = None
            if out is not None:
                self._SECTOR_PCT_MEM.update({"ts": _time_mod.time(), "val": _clean(out)})
                if up is not None:
                    Api._BREADTH_LAST.update({"up": up, "down": dn, "flat": fl,
                                              "ts": _ts, "src": _src})
        except Exception:
            _swallow("gui._refresh_mw_head_stats")
        finally:
            with self._SECTOR_PCT_LOCK:
                self._SECTOR_PCT_RUN["running"] = False

    # 指数「市值前 N」名单（2026-11-24 owner：「每个指数选取市值最大的股票，
    # 用方格显示涨幅」；2026-12-01：科创50/上证50/创业板50 各 50 只，其余前 10）。
    # 名单日频（市值排序盘中几乎不变）⇒ 服务周期 = 1 天；
    # 前端只读缓存，跨日重建在 core.index_leaders 的后台单飞线程里跑（js_api 零网络）。
    _IDX_LEADERS_TTL = 86400.0

    def load_index_leaders(self):
        """各指数「总市值前 N」名单 → {date, built_at, items:{指数名:[{code,name,mktcap}]}, pending}。

        口径见 `core/index_leaders`（宽基=对应板块市值前 N；中证500/1000=先取成分表再排）。
        本方法只做**缓存读 + 后台单飞重建调度**：名单未就绪时返回 pending=True，
        前端显示"名单准备中"，下一拍自然补齐。
        """
        try:
            from core import index_leaders as _il
            pay = _il.get_cached(self._IDX_LEADERS_TTL)
            # 2026-12-06 owner：「上证50 和 科创50 做同样的操作」（沪深300 按板块小框分组）
            # ——行上补一级板块（`_sector_map()`，mtime 缓存、零网络），前端按它分格。
            try:
                _smap = _sector_map()
                for _nm, _rows in (pay.get("items") or {}).items():
                    if _nm not in ("沪深300", "上证50", "科创50"):
                        continue
                    for _r in _rows:
                        if isinstance(_r, dict) and "sector" not in _r:
                            _r["sector"] = _smap.get(str(_r.get("code"))) or "其他（未归类）"
            except Exception:
                _swallow("gui.load_index_leaders")
            # 2026-12-17 owner：「市场风向中的个股打上上面两个logo」——指数方格个股补
            # wm(周线 MACD 状态)/mm(月线 MACD 状态)。状态在后台单飞算，js_api 只读字典。
            try:
                _codes = sorted({str(r.get("code")).split("_")[0]
                                 for _rows in (pay.get("items") or {}).values()
                                 for r in (_rows or [])
                                 if isinstance(r, dict) and r.get("code")})
                with _IL_MARKS_LOCK:
                    _mk = dict(_IL_MARKS.get("data") or {})
                _il_marks_kick(_codes)     # 内部判缺失/过期/在飞；js_api 只做缓存读
                _pending_mk = False
                for _rows in (pay.get("items") or {}).values():
                    for r in (_rows or []):
                        if not isinstance(r, dict):
                            continue
                        _c = str(r.get("code") or "").split("_")[0]
                        _m = _mk.get(_c)
                        if _m is None:
                            _pending_mk = True
                            continue
                        if _m.get("wm") is not None:
                            r["wm"] = _m["wm"]
                        if _m.get("mm") is not None:
                            r["mm"] = _m["mm"]
                pay["marks_pending"] = bool(_pending_mk)
            except Exception:
                _swallow("gui.load_index_leaders.marks")
            return _clean(pay)
        except Exception:
            _swallow("gui.load_index_leaders")
            return _clean({"date": None, "items": {}, "pending": True})

    # ── 指数全成分（2026-12-06 owner：「盘中实时增加中证1000和中证A500；增加一个按钮，
    #    点击后查看所有成分股的涨幅和市值」）────────────────────────────────────────
    # 名单 = core.index_membership 的本地档（东财完整档，读文件毫秒级）；
    # 行情 = QuoteBus 共享快照（跨进程热档；取数/落盘都发生在后台线程）。
    # 服务周期 15s：前端弹窗打开期间 10s 轮询（INDEX_MEMBERS_POLL_MS）⇒ TTL > 周期，隔拍命中。
    # 铁律②：实算（成分表读 + QuoteBus 补齐）全在后台单飞线程，js_api 线程零网络。
    _IDX_MEMBERS_TTL = 15.0
    _IDX_MEMBERS_MEM = {}          # name -> {"ts": epoch, "val": payload}
    _IDX_MEMBERS_LOCK = threading.Lock()
    _IDX_MEMBERS_RUN = set()       # 在飞指数名（单飞）
    # 只开放宽基/板块指数（上证综合类 2000+ 只没意义，不进按钮）
    _IDX_MEMBER_NAMES = ("中证A500", "中证1000", "中证2000", "中证500", "沪深300", "上证50",
                         "科创50", "创业板指", "创业板50", "深证成指", "北证50")

    def _idx_members_bg(self, name):
        """后台算一只指数的全成分行情（quote_bus 共享档）→ 写 _IDX_MEMBERS_MEM。永不抛。"""
        try:
            from core.index_membership import members_of
            codes = [str(c) for c in (members_of(name) or [])]
            rows = []
            if codes:
                try:
                    from core.market_data.quote_bus import get_quotes
                    qs = get_quotes(codes, max_age_sec=8.0) or {}
                except Exception:
                    qs = {}
                for c in codes:
                    q = qs.get(c) or {}

                    def _num(k):
                        try:
                            v = float(q.get(k))
                            return None if v != v else v
                        except Exception:
                            return None

                    rows.append({"code": c,
                                 "name": str(q.get("name") or c),
                                 "price": _num("price"),
                                 "change_pct": _num("pct"),
                                 "mktcap": _num("mktcap")})
            val = {"available": bool(rows), "name": name, "count": len(rows),
                   "rows": rows,
                   "ts": _time_mod.strftime("%H:%M:%S") if rows else None,
                   "date": _time_mod.strftime("%Y-%m-%d")}
            with self._IDX_MEMBERS_LOCK:
                self._IDX_MEMBERS_MEM[name] = {"ts": _time_mod.time(), "val": val}
        except Exception:
            _swallow("gui._idx_members_bg")
        finally:
            with self._IDX_MEMBERS_LOCK:
                self._IDX_MEMBERS_RUN.discard(name)

    def load_index_members(self, name):
        """指数**全部成分** + 实时涨幅/总市值 → {available, name, count, rows:[{code,name,price,change_pct,mktcap}], ts, stale|pending}。

        SWR：有旧值立即返（过期标 stale 并后台单飞刷新）；无值回 pending，前端 10s 轮询补齐。
        mktcap 单位 = 亿元（腾讯快照 f45 口径）；change_pct 单位 = %。
        """
        name = str(name or "").strip()
        if name not in self._IDX_MEMBER_NAMES:
            return _clean({"available": False, "name": name, "rows": [],
                           "error": "该指数没有全成分档（支持：" + "/".join(self._IDX_MEMBER_NAMES) + "）"})
        now = _time_mod.time()
        kick = False
        with self._IDX_MEMBERS_LOCK:
            rec = self._IDX_MEMBERS_MEM.get(name)
            age = (now - rec["ts"]) if rec else 1e9
            if age >= self._IDX_MEMBERS_TTL and name not in self._IDX_MEMBERS_RUN:
                self._IDX_MEMBERS_RUN.add(name)
                kick = True
        if kick:
            threading.Thread(target=self._idx_members_bg, args=(name,), daemon=True,
                             name="idx-members").start()
        if rec and rec.get("val"):
            out = dict(rec["val"])
            out["stale"] = age >= self._IDX_MEMBERS_TTL
            return _clean(out)
        return _clean({"available": False, "pending": True, "name": name, "rows": [],
                       "error": "成分行情取数中…"})

    # 各板块总市值排名（2026-12-05 owner：「选股猎手增加一个表格，列出各个板块的市值，
    # 从高到低排名；板块个股有变化可以动态刷新」）。
    # 口径：板块成分 = watchlist_concept.json 的 category→code（与猎手板块同一 loader，
    # 含「中药/创新药→医药」合并）；总市值 = 成分股腾讯快照 f[45] 求和（亿元，按代码去重）。
    # 服务周期 300s；**概念表 mtime 变化（板块个股增减）视为立即过期** ⇒ 下一拍自动重算，
    # 无需重启 GUI。实算（读 5.6MB 概念表 + 3241 只快照）全在后台单飞线程，js_api 零网络。
    _BOARD_MKTCAP_TTL = 300.0
    _BOARD_MKTCAP_MEM = {"ts": 0.0, "val": None, "wl_mtime": 0.0}
    _BOARD_MKTCAP_LOCK = threading.Lock()
    _BOARD_MKTCAP_RUN = {"running": False}
    # 指数/机构口径的「板块」不是行业板块，不参与市值排名（与猎手卡片一致）
    _BOARD_MKTCAP_EXCLUDE = {"同花顺漂亮100", "同花顺中特估100"}

    def load_board_mktcap(self):
        """各板块总市值排名（SWR）：旧值立返；过期或概念表变动 → 后台单飞重算。

        返回 `{available, rows:[{board,n,covered,mktcap,float_mktcap}], ts, pending}`；
        `mktcap`/`float_mktcap` 单位亿元，按 `mktcap` 降序。首次未就绪 ⇒ pending=True。
        """
        try:
            _mt = os.path.getmtime(str(HUNTER_DIR / "watchlist_concept.json"))
        except Exception:
            _mt = 0.0
        now = _time_mod.time()
        mem = Api._BOARD_MKTCAP_MEM
        val = mem.get("val")
        age = now - float(mem.get("ts") or 0.0)
        changed = abs(float(mem.get("wl_mtime") or 0.0) - _mt) > 0.5
        if val is None or changed or age >= self._BOARD_MKTCAP_TTL:
            with Api._BOARD_MKTCAP_LOCK:
                if not Api._BOARD_MKTCAP_RUN["running"]:
                    Api._BOARD_MKTCAP_RUN["running"] = True
                    threading.Thread(target=self._refresh_board_mktcap, daemon=True,
                                     name="board-mktcap").start()
        if val is None:
            return _clean({"available": False, "pending": True, "rows": []})
        return val

    def _refresh_board_mktcap(self):
        """后台单飞重算（只写内存；失败保留旧值，下一拍重试）。"""
        try:
            from modules.data_loader import WatchlistLoader as _WL, category_concept_map as _ccm
            from core.market_data.quote_bus import get_quotes as _gq
            fp = HUNTER_DIR / "watchlist_concept.json"
            _mt = os.path.getmtime(str(fp))
            cfg = _load_json(HUNTER_DIR / "config.json", {}) or {}
            df = _WL(category_merge=cfg.get("category_merge")).load(str(fp))
            board_codes = {}
            for cat, code_map in (_ccm(df) or {}).items():
                if not cat or cat in Api._BOARD_MKTCAP_EXCLUDE:
                    continue
                codes = sorted(str(c) for c in (code_map or {}).keys())
                if codes:
                    board_codes[cat] = codes
            union = sorted({c for cs in board_codes.values() for c in cs})
            qs = _gq(union, max_age_sec=240) or {}
            rows = []
            for cat, cs in board_codes.items():
                total = flt = 0.0
                covered = 0
                for c in cs:
                    q = qs.get(c) or {}
                    try:
                        mv = float(q.get("mktcap") or 0.0)
                    except Exception:
                        mv = 0.0
                    try:
                        fv = float(q.get("float_mktcap") or 0.0)
                    except Exception:
                        fv = 0.0
                    if mv > 0:
                        covered += 1
                        total += mv
                        flt += fv
                rows.append({"board": cat, "n": len(cs), "covered": covered,
                             "mktcap": round(total, 1), "float_mktcap": round(flt, 1)})
            rows.sort(key=lambda r: -r["mktcap"])
            out = {"available": True, "pending": False, "rows": rows,
                   "ts": datetime.now().strftime("%H:%M:%S")}
            with Api._BOARD_MKTCAP_LOCK:
                Api._BOARD_MKTCAP_MEM.update({"ts": _time_mod.time(),
                                              "val": _clean(out), "wl_mtime": _mt})
        except Exception:
            _swallow("gui._refresh_board_mktcap")
        finally:
            with Api._BOARD_MKTCAP_LOCK:
                Api._BOARD_MKTCAP_RUN["running"] = False

    def _market_turnover_impl(self):
        now = _time_mod.time()
        hit = Api._turnover_cache.get("payload")
        if hit and (now - hit[0]) < self._turnover_ttl_for(hit[1]):
            return hit[1]
        try:
            out = self._market_turnover()
        except Exception as e:                      # 兜底：绝不让一张卡片拖垮指数板
            out = {"available": False, "error": f"{type(e).__name__}: {str(e)[:80]}"}
        Api._turnover_cache["payload"] = (now, out)
        if out.get("available") is True:            # 只落盘有效结果（安全契约第 3 条）
            _snapshot_write("market_turnover", _clean(out))
        return out

    def _turnover_daily_fallback(self):
        """收盘后的**日线兜底**（owner 2026-10-15：盘内读分钟线、盘后直接读快照）。

        数据源 = **本地日线缓存快照** `t_io/cache/daily_kline/index_*.json`（就是 owner 说的"快照"）。
        为什么不用 `provider.index_daily`：那是 **GM 优先**，而 GM 的日线在盘后初段仍**不含当日**
        （本函数 docstring 第 2 条 + 实测 2026-10-15 16:xx：GM 路径取到的最后一行还是昨天），
        而**本地缓存里已经有当日 bar**（盘中 merge 回写过）⇒ 直接用缓存。
        也正因为读的是本地文件，**GM 挂掉时它依然可用** —— 这才是这次真正需要它救场的场景。

        ⚠️ **两腿在日线口径下要用 sh000001 + sz399001（深证成指），不是 sz399106（深证综指）**：
        见 `_market_turnover` docstring 第 1 条 ——「深证成指的**日线** amount 是深市全市场
        （≈深证综指）」，两者日线数值一致；而**分钟**口径下才必须用深证综指。
        实测佐证：`index_sz399106.json` 本地缓存**停在 2026-09-30**（陈旧），
        `index_sz399001.json` 有当日。验算 7744亿+8586亿=1.633万亿，加北交所 ≈1.645万亿，
        与分钟口径 1.646万亿吻合。

        何时返回 None（⇒ 调用方照旧报"分钟线不可得"）：
          · 缓存里**没有今天**的 bar —— 那是"还没收盘/当日未落库"的直接证据。
            用它当判据、而不是比时钟：数据自证，且天然不会在盘中误降级
            （盘中降级会把昨天的成交额当今天报出去，比报错更糟 —— 它看起来是真的）。
          · 非交易日同理（最后一根是上一交易日）⇒ 也不会回来冒充"今日"。

        ⚠️ 北交所日线**无 amount** ⇒ 走新浪 30 分钟线按日求和（与 `_turnover_history_impl` 同口径）；
        取不到就如实降级标 `bse_turnover`，不静默少算 ~120 亿。
        """
        from core.market_data import sina_index
        # ⚠️ **盘中绝不降级**：缓存里**盘中就有当日的 bar**（猎手本轮 merge 回写过实时 bar），
        #    若只看"今天有 bar"就会在盘中把**半天的额**当"全日"报出去 —— 比报错更糟（像真的）。
        #    故先按会话相位挡一道（owner 的口径：盘内读分钟线、盘后读快照），再看数据自证。
        if datetime.now().strftime("%H:%M") < "15:00":
            return None
        today = datetime.now().strftime("%Y-%m-%d")
        tot = {}
        for sym in ("sh000001", "sz399001"):        # 日线口径用深证成指（见上）
            try:
                rows = _load_json(BASE / "t_io" / "cache" / "daily_kline"
                                  / ("index_%s.json" % sym), {}).get("rows") or []
            except Exception:
                return None
            if not rows:
                return None
            for r in rows[-15:]:
                d = str(r.get("date"))[:10]
                tot[d] = tot.get(d, 0.0) + float(r.get("amount") or 0.0)
        if not tot or today not in tot:
            return None                      # 今天没有日线 bar ⇒ 不冒充"今日"
        ds = sorted(tot)
        amt = tot[today]
        prev_day = ds[ds.index(today) - 1] if ds.index(today) > 0 else None
        prev = tot.get(prev_day) if prev_day else None

        degraded = ["minute_unavailable_daily_fallback"]
        bse_included = False
        try:
            sm = sina_index.fetch_index_minutes("bj899050", scale=30, datalen=1500)
            if sm is not None and not sm.empty:
                sm = sm.copy()
                sm["_d"] = sm["time"].astype(str).str[:10]
                byd = sm.groupby("_d")["amount"].sum().to_dict()
                if float(byd.get(today) or 0) > 0:
                    amt += float(byd[today])
                    if prev is not None:
                        prev += float(byd.get(prev_day) or 0)   # 昨日也要加北交所，否则同比偏大
                    bse_included = True
        except Exception:
            _swallow("gui._turnover_daily_fallback")  # 原裸 pass：计数化（P1-6），行为等价
        if not bse_included:
            degraded.append("bse_turnover")

        return {"available": True,
                "amount": amt, "amount_prev": prev,
                "delta": (amt - prev) if prev else None,
                "pct": ((amt / prev - 1.0) * 100.0) if prev else None,
                "basis": "全日", "as_of": "15:00",
                # 这条兜底只在 ≥15:00 走，此刻"同期"与"全日"是同一个数 —— 补上同样的三个字段，
                # 浮窗不必为降级路径再写一套分支
                "amount_prev_same_hm": prev if prev else None,
                "prev_trading_day": prev_day, "hm": "15:00",
                "day": today, "prev_day": prev_day,
                "by_leg": {}, "legs": ["sh000001", "sz399106"],
                "bse_included": bse_included, "degraded": degraded}

    def _market_turnover_live(self):
        """给 `_turnover_history_impl` 用的实时成交额：只读内存/当日快照，**绝不**再踢刷新。

        2026-10-10：原先它调 `self.load_market_turnover()`——那本身又是个 `_bounded` 抛弃池，
        一次冷 `load_turnover_history` 会起 ≥2 个池。改为只读，消掉嵌套池。
        """
        hit = Api._turnover_cache.get("payload")
        if hit:
            return hit[1]
        snap = _snapshot_read("market_turnover")
        if snap and _is_today(snap):
            return snap["payload"]
        return None


    def _market_turnover(self):
        """两市成交额 + 与**昨日同期**的变化（owner 2026-09-30）。

        三条口径（都是实测踩过才知道的）：

        1) **两条腿 = 上证指数 + 深证综指(sz399106)**，不是深证成指(sz399001)。
           实测 2026-09-30 分钟线「分时合计 ÷ 日线 amount」：
             上证指数 1.000、深证综指 1.000、**深证成指 0.471**。
           ⇒ 深证成指的**日线** amount 是深市全市场（≈深证综指），但它的**分钟** amount
             只有成分股。盘中要按分时累计，用深证成指会把深市少算一半。
           注：本口径与 `analysis/index_regime._two_market_amount`（上证+深证成指）**数值一致**
           —— 因为那用的是日线字段，而深证成指日线 == 深证综指日线。

        2) **只读分钟线**（不用日线）：日线在盘中/盘后初段**不含当日 bar**
           （gm history_n 实测 16:00 后仍只返回到昨日），要拿当日得走 forming bar，
           而 forming bar 只在 `end_date is None` 时拼接、会回写共享长历史缓存
           （见 memory「指数日线缓存会被静默截短」）。分钟线一次拿到今昨两天，零缓存风险。

        3) **盘中比昨日同期、收盘比全日**：今日是累计值，10:00 时可能才走 20%，
           直接比昨日全日会显示 −80%，严重误导。故盘中取昨日**同一时刻**的累计值对比
           （owner 选定的口径）；已收盘（或今天不是交易日）则两边都取全日。

        返回 {available, amount, amount_prev, amount_prev_same_hm, prev_trading_day, hm,
              pct, basis: "同期"|"全日", as_of, day, prev_day, legs, bse_included}。
        """
        from core.market_data.facade import get_provider
        from core.market_data import sina_index
        per_leg, legs, degraded = {}, [], []

        def _norm(df):
            d = df.copy()
            d["_day"] = d["time"].astype(str).str[:10]
            d["_hm"] = d["time"].astype(str).str[11:16]
            return d

        _today = datetime.now().strftime("%Y-%m-%d")
        _hm_now = datetime.now().strftime("%H:%M")
        _in_session = datetime.now().weekday() < 5 and "09:15" <= _hm_now <= "15:05"

        def _stale_day(df):
            """盘中却停在上一交易日 ⇒ 该源"新鲜度"不合格（不能拿昨天的额当今天报）。"""
            try:
                return _in_session and str(df["time"].astype(str).max())[:10] < _today
            except Exception:
                return False

        def _leg_frame(sym):
            """一条腿的分钟线：**GM 优先 → 新浪兜底**（2026-10-21，owner 报"盘中经常读不到"）。

            原来两腿**只走 GM**，终端重启/令牌轮换/冷却窗一命中，整张卡片就是空白
            （卡片只剩一行「分钟线不可得(sh000001)」）。新浪这条源实测与 GM **逐日完全一致**
            —— 2026-10-19/20/21 三天：沪 6870.1/6999.7/6427.5 亿、深 7505.0/7561.4/7865.9 亿，
            浮点都不差（`tmp/probe_turnover_sources.py`）。同口径 ⇒ 可以直接顶替，无需换算。

            优先级：GM 且新鲜 → 新浪且新鲜 → **两者都不新鲜时仍回退给已有的那一份**
            （节假日/长假里"今天"本来就没有 bar，此时显示上一交易日**全日**额是对的，
             不能因为"不是今天"就把卡片打成空白 —— 那等于每逢假期就坏）。
            """
            _empty = lambda d: d is None or getattr(d, "empty", True)     # noqa: E731
            gm = None
            try:
                _prov = get_provider()
                # 冷却窗内直接走新浪：这张是**展示卡片**，不该为它再付一次 12s 的 GM 硬超时
                # （那正是"等半天还是空白"的体感来源）。
                # ⚠️ 只能读 `_gm_down_until`，**不能**先调 `_gm_ok_wait()` 探一句 ——
                #    那会占掉半开探针窗，`index_minute` 内部的 `_gm_ok()` 随即判"窗被占"⇒
                #    直接返空表，等于把本来健康的 GM 也废掉（实测踩到：正常态被判成 sina 兜底）。
                _down = getattr(_prov, "_gm_down_until", None)
                if _down is None or datetime.now() >= _down:
                    # 2026-11-24 owner：浮窗「量能全天分布」要更密 ⇒ 主口径升到 **1 分钟**
                    # （此前 5min ×48 根，图上一天只有 48 个点）。1600 根 ≈ 6.6 个交易日，
                    # 足够今日/昨日对比 + 近几日外推；响应体变大但请求数不变。
                    gm = _prov.index_minute(sym, count_bars=1600, freq="60s")
            except Exception:
                gm = None
            if not _empty(gm) and not _stale_day(gm):
                return gm
            # 新浪 scale=1 并非官方文档口径（实测有的节点只认 5/15/30/60）⇒ 先试 1 分钟，
            # 拿不到再退回 5 分钟。**绝不能因为"想要更密"把分母这条腿弄没**。
            sdf = None
            for _sc, _n in ((1, 1000), (5, 400)):
                try:
                    sdf = sina_index.fetch_index_minutes(sym, scale=_sc, datalen=_n)
                except Exception:
                    sdf = None
                if sdf is not None and not getattr(sdf, "empty", True):
                    break
            if not _empty(sdf) and not _stale_day(sdf):
                degraded.append("index_minute_sina")
                return sdf
            if not _empty(gm):
                degraded.append("index_minute_prevday")      # 假期/盘前：用上一交易日整日值
                return gm
            if not _empty(sdf):
                degraded.append("index_minute_prevday")
                return sdf
            return None

        # 沪深两腿：指数分钟线（含 amount）
        _minute_fail = None
        for sym in ("sh000001", "sz399106"):     # 上证指数 + 深证综指
            df = _leg_frame(sym)
            if df is None:
                _minute_fail = sym
                break
            per_leg[sym] = _norm(df)
            legs.append(sym)

        if _minute_fail:
            # owner 2026-10-15：「盘内可以读分钟线，**盘后直接读快照**」。
            # 分钟线不可得（GM 终端挂掉/限流/权限断）时，**盘后**降级走日线快照。
            # ⚠️ 绝不盘中降级：盘中日线不含当日 bar，降级会把"昨天的成交额"当今天报出去 ——
            #    那比报错更糟，因为它看起来是真的。判据见 `_turnover_daily_fallback`。
            _fb = self._turnover_daily_fallback()
            if _fb:
                return _fb
            return {"available": False, "error": f"分钟线不可得({_minute_fail})",
                    "degraded": ["index_minute"]}

        # 北交所腿：只能走新浪（见 sina_index 模块 docstring）。取不到则**如实降级为沪深口径**，
        # 而不是静默少算 ~120 亿 —— 那正是本次与同花顺对不上的原因。
        bse = None
        for _sc, _n in ((1, 1000), (5, 400)):     # 同 `_leg_frame`：1min 不可用退回 5min
            try:
                bse = sina_index.fetch_index_minutes("bj899050", scale=_sc, datalen=_n)
            except Exception:
                bse = None
            if bse is not None and not getattr(bse, "empty", True):
                break
        bse_included = (bse is not None and not bse.empty
                        and float(bse["amount"].sum()) > 0 and not _stale_day(bse))
        if bse_included:
            per_leg["bj899050"] = _norm(bse)
            legs.append("bj899050")
        else:
            degraded.append("bse_turnover")

        out = Api._turnover_from_minutes(per_leg, datetime.now())
        out["legs"] = legs
        out["bse_included"] = bse_included
        if degraded:
            out["degraded"] = list(dict.fromkeys(degraded))   # 去重（两腿各记一次会出现重复）
        return out


    def _turnover_from_minutes(per_leg, now):
        """纯计算（无 IO，便于离线单测）：{腿: 分钟线} + 当前时刻 → 成交额与变化。

        见 `_market_turnover` 的三条口径说明。关键点：
          · 「当前交易日」取分钟数据里的**最新一天**，不是日历日期 ⇒ 周末/节假日自动落到上一交易日
          · 盘中取两边 **≤ 当前时刻** 的累计；收盘后（或今天非交易日）两边都取全日
        """
        cur_day = max(d["_day"].max() for d in per_leg.values())
        days = sorted({x for d in per_leg.values() for x in d["_day"].unique()})
        prior = [x for x in days if x < cur_day]
        if not prior:
            return {"available": False, "error": "分钟线里没有上一交易日", "degraded": ["index_minute"]}
        prev_day = prior[-1]

        hm = now.strftime("%H:%M")
        # 盘中 = 今天就是当前交易日 且 未到收盘；否则（周末/收盘后）两边都按全日
        intraday = (cur_day == now.strftime("%Y-%m-%d") and hm < "15:00")

        def _sum(day):
            per, as_of = {}, None
            for sym, d in per_leg.items():
                sub = d[d["_day"] == day]
                if intraday:
                    sub = sub[sub["_hm"] <= hm]
                if len(sub):
                    per[sym] = float(sub["amount"].sum())
                    last = str(sub["_hm"].iloc[-1])
                    as_of = last if as_of is None else max(as_of, last)
            return per, as_of

        per_cur, as_of = _sum(cur_day)
        per_prev, _ = _sum(prev_day)
        amount, amount_prev = sum(per_cur.values()), sum(per_prev.values())
        if not amount or not amount_prev:
            return {"available": False, "error": "成交额累计为 0", "degraded": ["index_minute"]}

        # 2026-10-28 owner：「两市成交额比的时**昨天的此时**，不是全天」。
        # 「昨日同期」基准要单独给一份，不能复用上面的 amount_prev —— 开盘头几分钟当日还没有
        # 5min bar（bar 按**结束时刻**打戳：09:30-09:35 那根叫 09:35），cur_day 因此停在昨天，
        # `intraday` 判假 ⇒ amount_prev 变成"**前日**全日"。浮窗拿它去配 10 秒级实时分子，
        # 09:33 就显示 −91.92%（1,301亿 对 10-26 的 16,088亿 全日），既不是昨日也不同期。
        # 这里**只按时钟 hm 截断、且取上一交易日**，与该退化路径彻底解耦。
        _today_s = now.strftime("%Y-%m-%d")
        _prior_td = [d for d in days if d < _today_s]
        prev_trading_day = max(_prior_td) if _prior_td else None
        amount_prev_same_hm = None
        if prev_trading_day:
            _acc = 0.0
            for _sym, _d in per_leg.items():
                _sub = _d[(_d["_day"] == prev_trading_day) & (_d["_hm"] <= hm)]
                if len(_sub):
                    _acc += float(_sub["amount"].sum())
            amount_prev_same_hm = _acc if _acc > 0 else None

        # 2026-11-17：给成交额小卡一张**上一交易日的 5min 累计曲线**，让它按秒插值。
        # 为什么不能再只给一个「≤hm 的累计」：5min bar 按**右端**打戳 ⇒ 那个点只到上一根边界
        # （10:04 拿到的其实是"10:00 那根收完"），而浮窗分子是 10 秒级实时（**含正在走的这根**）。
        # 实测 2026-11-17 10:05：分母 4,878.7 亿 vs 真实同期 5,355.9 亿（差一根 477 亿）
        # ⇒ 浮窗显示 "-61 亿 / -1.24%"，真实是 "-538 亿 / -10.0%"（财联社 -12.2%）。
        prev_cum = []
        if prev_trading_day:
            _by_hm: dict = {}
            for _d in per_leg.values():
                _sub = _d[_d["_day"] == prev_trading_day]
                for _h, _a in zip(_sub["_hm"].tolist(), _sub["amount"].tolist()):
                    _by_hm[_h] = _by_hm.get(_h, 0.0) + float(_a)
            _run = 0.0
            for _h in sorted(_by_hm):
                _run += _by_hm[_h]
                prev_cum.append([_h, round(_run, 2)])

        # 2026-11-24 owner：「双击成交额卡片后要支持**成交量能全天分布**」。
        # 给浮窗下发今昨两天的**逐 1min 成交额**（不是累计；累计前端可自算）。
        # 口径与 amount 完全同源：同一批指数分钟线按腿合计，bar 时间戳是**右端**
        # （09:31 = 09:30~09:31），别在前端重贴标签。
        def _slot_sum(day, trunc=None):
            _acc = {}
            for _d in per_leg.values():
                _sub = _d[_d["_day"] == day]
                for _h, _a in zip(_sub["_hm"].tolist(), _sub["amount"].tolist()):
                    _acc[_h] = _acc.get(_h, 0.0) + float(_a)
            _keys = [h for h in sorted(_acc) if (not trunc or h <= trunc)]
            return [[_h, round(_acc[_h], 2)] for _h in _keys]

        # 今日截到当前时刻（与 amount 同口径，含"正在走的 bar 不计入"）；昨日给全量槽位
        # ⚠️ 变量名不要叫 intraday：上面那个布尔还用于 basis（"同期"/"全日"）。
        _intra_bars = {"day": cur_day, "prev_day": prev_trading_day,
                       "bars": _slot_sum(cur_day, hm if intraday else None)}
        if prev_trading_day:
            _intra_bars["prev_bars"] = _slot_sum(prev_trading_day)

        out = {
            "available": True,
            "amount": amount, "amount_prev": amount_prev,
            # 浮窗「量能全天分布」小图：今昨两天逐 1min 成交额（元）
            "intraday": _intra_bars,
            # 浮窗的「同期」分母（元）；开盘首 5 分钟昨日还没有任何 bar ⇒ None，宁可不给对比
            "amount_prev_same_hm": amount_prev_same_hm,
            # 上一交易日逐 **1min** 的累计成交额 [[HH:MM, 元], …]（浮窗按秒插值用）
            "prev_cum": prev_cum,
            "prev_trading_day": prev_trading_day,
            "hm": hm,
            # 2026-10-23 owner：「要显示增量多少资金」——绝对值（元），不是只有百分比。
            # 盘中是"比昨日同期"、收盘后是"比昨日全日"，与 pct 同分母。
            "delta": amount - amount_prev,
            "pct": (amount / amount_prev - 1.0) * 100.0,
            "basis": "同期" if intraday else "全日",
            "as_of": as_of, "day": cur_day, "prev_day": prev_day,
            "by_leg": per_cur,          # 分腿拆解（前端 tooltip 用）
        }
        if intraday:
            # 2026-10-23 owner：「预测今天的成交额有多少」。
            out.update(Api._project_full_day(per_leg, prior, hm, amount))
        return out

    # 预测口径参数：拿最近多少天的「同一时刻累计占比」做外推
    _PROJ_DAYS = 10

    @staticmethod
    def _project_full_day(per_leg, prior_days, hm, amount):
        """盘中按「近 N 日**同一时刻**的累计占全日比例」外推今日全日成交额。

        为什么不是简单的 `amount / 已过时间占比`：A 股日内成交是 **U 型**（开盘半小时和
        尾盘各占一大块），线性外推在上午会**系统性低估**、午后**高估**。
        这里改用历史同日时刻的经验占比（多腿合计、取**中位数**抗单日异常），
        精度只取决于"今天的日内节奏和最近十天像不像"，不依赖任何形态假设。

        * 样本不足（分钟线只覆盖 1 天）⇒ 退回**线性时间占比**并如实标 `proj_method="elapsed"`。
        * 返回 projected(元) / proj_frac(已走完的占比) / proj_days(样本天数) / proj_method。
        """
        def _frac_of(day):
            full = cum = 0.0
            seen = False
            for d in per_leg.values():
                sub = d[d["_day"] == day]
                if not len(sub):
                    continue
                seen = True
                full += float(sub["amount"].sum())
                cum += float(sub[sub["_hm"] <= hm]["amount"].sum())
            return (cum / full) if (seen and full > 0 and cum > 0) else None

        fr = [x for x in (_frac_of(d) for d in list(prior_days)[-Api._PROJ_DAYS:]) if x]
        if not fr:
            # 没有"同一时刻"的历史占比就**不给数**：线性时间外推在 U 型日内系统性偏离
            # （上午低估 ~3 倍），给一个看起来像真的假数比不给更糟。
            return {"projected": None, "proj_frac": None, "proj_days": 0,
                    "proj_method": "no_history"}
        fr.sort()
        frac = fr[len(fr) // 2] if len(fr) % 2 else (fr[len(fr) // 2 - 1] + fr[len(fr) // 2]) / 2.0
        # 占比太小时外推是 ×20 以上的放大，噪声压过信号（09:30~09:40）⇒ 不给数，前端就不显示
        if not (0.05 <= frac < 1.0):
            return {"projected": None, "proj_frac": round(frac, 4),
                    "proj_days": len(fr), "proj_method": "near_days_same_time"}
        return {"projected": amount / frac, "proj_frac": round(frac, 4),
                "proj_days": len(fr), "proj_method": "near_days_same_time"}

    # ---------- 近 N 日成交额（「盘中状态」卡柱状图，2026-09-30） ----------
    _TURNOVER_HIST_TTL = 120.0
    # 柱状图窗口（交易日）。2026-10-16 owner：「增加到一年」⇒ 60 → 250（≈1 年）。
    # ⚠️ **它必须是默认值**：`prewarm_overview` 用裸调 `self.load_turnover_history`
    #    预热，若默认仍是 60，预热出来的那份 60 天缓存会顶掉前端要的 250 天
    #    （缓存键当年不含 days，见下）。
    _TURNOVER_HIST_DAYS = 250

    def load_turnover_history(self, days=None):
        """近 N 日全市场成交额。三段式（2026-10-10，同 load_market_turnover，见其 docstring）。

        与前两者**跨日规则不同**：柱状图跨日依然有意义，故快照**允许跨日**显示——
        但存的 `in_progress`/`day`/`as_of`/`basis` 必须**原样重放**（`_stale_wrap` 只加 stale 元信息、
        不重算任何字段），否则昨天的最后一根会被当成今天正在走的实时柱。

        ⚠️ **`days` 必须进缓存键（内存 + 磁盘快照 + 单飞 key 三处）**，2026-10-16 修：
        原实现是**单槽** `_turnover_hist_cache["payload"]` + 单名快照 `turnover_history.json`，
        `days` 完全不参与 ⇒ **谁先填谁说了算，一填管 120 秒**。而 `prewarm_overview` 启动时
        用**裸调**（当时默认 60）预热 ⇒ 前端问 250 却拿到那份 60 天的缓存，
        表现就是**图上只有 ~60 根、标题却写着"近1年"**（owner 当场截图报回来的）。
        """
        days = int(self._TURNOVER_HIST_DAYS if days is None else days)
        _k = "turnover_history_%d" % days
        now = _time_mod.time()
        hit = Api._turnover_hist_cache.get(days)
        if hit and (now - hit[0]) < self._TURNOVER_HIST_TTL:
            return hit[1]                                      # 1) 内存热（按天数分槽）
        _, ev = _kick_overview_refresh(
            _k, lambda: self._turnover_history_cached(days))
        snap = _snapshot_read(_k)
        if snap:
            return _stale_wrap(snap)                           # 2) 快照（可跨日）+ stale
        if ev.wait(0.8):                                       # 3) 首次运行：短等真实值
            hit = Api._turnover_hist_cache.get(days)
            if hit:
                return hit[1]
        return {"available": False, "warming": True, "days": []}

    def _turnover_history_cached(self, days=None):
        """近 N 个交易日的**全市场**成交额（柱状图用）。失败返回 {available: False, error}，永不抛。

        ⚠️ 缓存与快照**都按天数分槽**（2026-10-16，理由见 `load_turnover_history` docstring）：
        单槽时"60 天先预热、250 天请求"会拿到 60 天的数据。
        """
        days = int(self._TURNOVER_HIST_DAYS if days is None else days)
        now = _time_mod.time()
        hit = Api._turnover_hist_cache.get(days)
        if hit and (now - hit[0]) < self._TURNOVER_HIST_TTL:
            return hit[1]
        try:
            out = self._turnover_history_impl(days)
        except Exception as e:
            out = {"available": False, "error": f"{type(e).__name__}: {str(e)[:80]}"}
        Api._turnover_hist_cache[days] = (now, out)
        if out.get("available") is True:            # 只落盘有效结果（安全契约第 3 条）
            _snapshot_write("turnover_history_%d" % days, _clean(out))
        return out

    def _turnover_history_impl(self, days):
        """拼装近 N 日全市场成交额（与 `load_market_turnover` 同口径：沪 + 深 + 北）。

        三源：
          · 沪深：`index_daily(上证指数/深证综指)` 的 amount。**传 end_date** ⇒ provider 不回写
            共享长历史缓存（不传会把 800 行截短，见 memory「指数日线缓存会被静默截短」）。
          · 北交所：新浪 `bj899050` **30 分钟**线按日求和。为什么不用别的精度：
            日线**无 amount**（只有 volume）；5 分钟线 `datalen` 上限只够 ~32 天；
            30 分钟 `datalen=1500` 给 188 天，且按日合计与 5 分钟口径**逐位一致**（实测 125.3/122.4 亿）。
          · 今日那一根：用 `load_market_turnover()` 的实时值**覆盖** ⇒ 柱状图最后一根与
            第 8 张卡片上的数字严格一致，不会出现"图上和卡上不一样"。

        ⚠️ 盘中 GM 日线不含当日 ⇒ 若实时交易日不在日线序列里，**补一根**。
        """
        from core.market_data.facade import get_provider
        from core.market_data import sina_index
        today = datetime.now().strftime("%Y-%m-%d")
        prov = get_provider()

        # ── 沪深两腿：**必须两腿都是"真成交额"才可信**（2026-10-16 修，见 `_HS_DAILY_CACHE_FP` 注释）
        # 判据用**量级**而不是 source 标签：真·指数日成交额必 ≥ 1e10 元；腾讯回退塞进来的
        # volume 只有 ~1e8~1e9。低量级那一腿记为不可信，**当天整条不进 hs**（宁缺勿假）。
        _frames = []
        for sym in ("sh000001", "sz399106"):
            df = prov.index_daily(sym, days=int(days) + 60, end_date=today)
            if df is None or df.empty:
                return {"available": False, "error": f"指数日线不可得({sym})",
                        "degraded": ["index_daily"]}
            _frames.append(df)
        _good, _bad = Api._hs_daily_from_frames(_frames)

        _cache = _load_hs_daily_cache()
        _new = {d: v for d, v in _good.items() if _cache.get(d) != v}
        if _new:
            _cache.update(_new)
            _save_hs_daily_cache(_cache)
        hs = dict(_cache)                            # 用**冻结**值（含本次补上的好值）
        # 2026-11-27 owner：「三年还是只显示一年」：GM/腾讯日线在离线时只回 ~400 行 ⇒ 前段缺。
        # 本地指数日线缓存（801 行≈3.2 年，含真实 amount）可直接补齐**缺失日期**；
        # 已冻结的好值不覆盖（沿用"算对过的不再被降级计算改写"的规则）。
        try:
            _deep = {}
            _rows_sh = (_load_json(_DAILY_KLINE_DIR / "index_sh000001.json", {}) or {}).get("rows") or []
            _rows_sz = (_load_json(_DAILY_KLINE_DIR / "index_sz399001.json", {}) or {}).get("rows") or []
            _sh = {str(r.get("date"))[:10]: float(r.get("amount") or 0) for r in _rows_sh}
            _sz = {str(r.get("date"))[:10]: float(r.get("amount") or 0) for r in _rows_sz}
            for d0 in set(_sh) & set(_sz):
                tot = _sh[d0] + _sz[d0]
                if tot >= 1e10:                      # 真·成交额量级（volume 冒充会被挡掉）
                    _deep[d0] = tot
            _add = {d0: v for d0, v in _deep.items() if d0 not in hs}
            if _add:
                hs.update(_add)
                _cache.update(_add)
                _save_hs_daily_cache(_cache)
        except Exception:
            _swallow("gui._turnover_history_impl.local_deep")
        if not hs:
            return {"available": False, "error": "沪深日线为空", "degraded": ["index_daily"]}

        live = self._market_turnover_live() or {}     # 只读，绝不再起嵌套池（2026-10-10）
        live_day = live.get("day") if live.get("available") else None
        live_amount = live.get("amount") if live.get("available") else None

        bse = {}
        sm = sina_index.fetch_index_minutes("bj899050", scale=30, datalen=1500)
        if sm is not None and not sm.empty:
            sm = sm.copy()
            sm["_d"] = sm["time"].astype(str).str[:10]
            bse = sm.groupby("_d")["amount"].sum().to_dict()

        return Api._assemble_turnover_history(hs, bse, days, live_day, live_amount,
                                             datetime.now(), _bad)


    def _hs_daily_from_frames(frames, min_leg_amt=1e10):
        """两条腿（沪/深）的日线帧 → `({date: 沪深合计}, [不可信日期])`。**纯函数，可离线单测**。

        ⚠️ **为什么要有它**（2026-10-16 实盘缺陷）：`facade.index_daily` 会回退到腾讯，而腾讯
        ifzq 的指数日线**只有 6 列、没有成交额** ⇒ `tencent_provider` 用 `volume` 顶替 `amount`
        （那条为 ratio 口径刻意保留）。于是某腿的"成交额"只有 ~1e8~1e9（成交量级），
        与另一腿的真值 ~1e11 **相加 = 当天腰斩**，且完全静默 —— owner 当场截图：图上一半高、
        环比 +99%、5 日均量 9108 亿（真值 1.65 万亿）。

        判据用**量级**而不是 source 标签：真·指数日成交额必 ≥ `min_leg_amt`(1e10 元)。

        **两腿不全可信的日子整条不进结果**（宁缺勿假 —— 宁可少一根柱，不画半截的柱）。
        调用方再用「逐日冻结缓存」把算对过的历史值补回来（历史成交额是事实，算对一次就永远对）。
        """
        legs = {}
        for df in frames:
            try:
                for _, r in df.iterrows():
                    a = float(r.get("amount") or 0.0)
                    legs.setdefault(str(r["date"]), []).append(a if a >= min_leg_amt else None)
            except Exception:
                continue
        good = {d: sum(v) for d, v in legs.items() if len(v) == 2 and all(x is not None for x in v)}
        bad = sorted(d for d in legs if d not in good)
        return good, bad

    def _assemble_turnover_history(hs, bse, days, live_day, live_amount, now, hs_bad=None):
        """纯计算（无 IO，便于离线单测）：沪深/北交所按日成交额 + 实时值 → 柱状图数据。

        · 交易日集合 = 沪深日线日期 ∪ {实时交易日}（盘中 GM 日线不含当日 ⇒ 必须补这一根）
        · 最后一根的 amount 用**实时值覆盖** ⇒ 与「两市成交额」卡片数字严格一致
        · `in_progress` 只标最后一根，且仅在「该日就是今天且未到 15:00」时
        · `delta_pct` 环比**前一交易日**；首日无前值 ⇒ None
        """
        all_dates = sorted(set(hs) | ({live_day} if live_day else set()))
        dates = all_dates[-int(days):]
        rows = [{"date": d, "amount": float(hs.get(d, 0.0)) + float(bse.get(d, 0.0))} for d in dates]
        if live_day and live_amount is not None and rows and rows[-1]["date"] == live_day:
            rows[-1]["amount"] = float(live_amount)
        today = now.strftime("%Y-%m-%d")
        in_progress = bool(rows and rows[-1]["date"] == today and now.strftime("%H:%M") < "15:00")
        for i, r in enumerate(rows):
            prev = rows[i - 1]["amount"] if i > 0 else None
            r["delta_pct"] = ((r["amount"] / prev - 1.0) * 100.0) if prev else None
            r["in_progress"] = bool(in_progress and i == len(rows) - 1)
            r["bse"] = float(bse.get(r["date"], 0.0))
            # 2026-10-16（owner 要「近 1 年」）：北交所腿**够不到一年**，必须逐日如实标注。
            # 源 = 新浪 bj899050 **30 分钟**线，`datalen` 硬上限 1500 根 = **188 个交易日**
            # （实测再往上（2500/3000/5000）直接返反爬桩 "新浪指数K线响应异常"）。
            # 缺的那段 `amount` 只有沪深两腿 ⇒ 比真实值**少约 120 亿/日（~0.6%）**。
            # ⚠️ 0.6% 在图上只有 ~1 像素，**静默**过去就会被当成"那阵子缩量" ⇒ 必须能看出来。
            r["bse_missing"] = bool(bse) and (r["date"] not in bse)
        return {"available": True, "days": rows, "in_progress": in_progress,
                # ⚠️ 2026-10-16：某日沪深两腿不全可信（腾讯回退塞 volume）⇒ 该日**不进 hs**、
                # 自然从序列里消失（宁缺勿假，不画半截的柱）。这里只报个数供前端提示。
                "hs_leg_unreliable_days": len(hs_bad or []),
                "bse_included": bool(bse),
                # 北交所腿的覆盖区间（前端据此说明"哪一段少算了北交所"）
                "bse_days": len(bse), "bse_from": (min(bse) if bse else None),
                "legs": ["sh000001", "sz399106", "bj899050"]}

    # ---------- 主要指数概览（2026-09-28：GUI_INDEX_BOARD 单一真源 + 掘金主源） ----------
    # 2026-10-10: 原 `_bounded(fn, timeout, default)`（每调用新建 max_workers=1 池 + 超时
    # `shutdown(wait=False)`）已删除——它的三个调用方（load_indices / load_market_turnover /
    # load_turnover_history）全部改走「内存热 → 磁盘快照 → 单飞刷新」三段式。
    # 删它的理由：超时后遗弃的 worker 继续跑完整慢路径、结果被丢弃（弃工），且每调用漏一个线程；
    # 单飞刷新让慢路径必然跑完并写缓存+落盘，不需要再"钉时间上界"。

    # ---------- 年限宽度：每日站上 365 日均线的股票占比（2026-10-18） ----------
    def load_ma365_breadth(self, days=120, start=None):
        """**每日站上 365 日均线（年限）的股票占比** → 柱状图数据。SWR：主线程零计算。

        全量解析 5500 个日线缓存 ≈10s ⇒ 后台线程算 + 磁盘缓存（按数据日复用）。
        未就绪回 `warming`（带进度），前端短轮询；就绪后回 `series`（按 `days` 切片）。
        样本/分母口径见 `_compute_ma365_breadth`（停牌/陈旧缓存不进分母，避免误算）。

        `start`（2026-10-18）：如 "2024-09-01" ⇒ 读**预先补算好的长历史档**
        （`_MA365_HIST_FP`，由 scripts/experiment 用 GM 900 根一次性补算）。本地 800 根缓存
        凑不满 2024-09 的 MA365 回看窗口，必须在别处补历史。
        """
        if start:
            try:
                _rec = json.loads(_MA365_HIST_FP.read_text(encoding="utf-8"))
                _series = [x for x in (_rec.get("series") or [])
                           if str(x.get("date")) >= str(start)[:10]]
            except Exception:
                return _clean({"available": False, "historical": True, "error":
                               "历史区间尚未计算：先运行 scripts/experiment/"
                               "ma365_breadth_hist_20240901.py"})
            if not _series:
                return _clean({"available": False, "historical": True,
                               "error": "历史档里没有该区间数据"})
            # MA20 历史档不走 GM 补算：只要 20 根回看，本地 800 根缓存就够 ⇒ 直接取本地这份
            # 计算结果，右端按 365 档的 latest_date 截齐（两张图横轴终点必须一致）。
            _s20 = self._ma20_hist_series(str(start)[:10], _rec.get("latest_date"))
            if not _s20:
                self._kick_ma365_breadth()      # 旧缓存没有 series20 / 尚未算过 → 后台补一次
            return _clean({"available": True, "historical": True,
                           "start": str(start)[:10],
                           "latest_date": _rec.get("latest_date"),
                           "computed_at": _rec.get("computed_at"),
                           "series": _series, "coverage": _rec.get("coverage") or {},
                           "last": _series[-1], "stale": False,
                           "series20": _s20, "last20": _s20[-1] if _s20 else {},
                           "ma20_warming": not _s20})
        try:
            days = max(30, min(int(days or 120), _MA365_MAX_DAYS))
        except Exception:
            days = 120
        now = _time_mod.time()
        with _MA365_LOCK:
            mem = dict(_MA365_MEM)
        # 内存值必须**带 series20** 才算命中（2026-10-20 之前算出来的值没有这一项）——
        # 否则退回磁盘那份，别让用户看到"年限宽度有、下面那张空着"。
        if (mem.get("val") and (mem["val"] or {}).get("series20")
                and (now - mem.get("ts", 0.0)) < _MA365_MEM_TTL):
            return _clean(self._ma365_payload(mem["val"], days, stale=False))

        disk = None
        try:
            if _MA365_CACHE_FP.exists():
                disk = json.loads(_MA365_CACHE_FP.read_text(encoding="utf-8"))
        except Exception:
            disk = None
        latest = _market_latest_date()
        if disk and disk.get("series"):
            # 旧缓存（2026-10-20 之前）没有 `series20` ⇒ 同样判 stale，后台补算一次；
            # 这期间年限宽度照常出图，站上20线那张显示"计算中"。
            stale = (str(disk.get("latest_date") or "") < latest
                     or not (disk.get("series20") or []))
            if stale:
                self._kick_ma365_breadth()
            return _clean(self._ma365_payload(disk, days, stale=stale))

        self._kick_ma365_breadth()
        with _MA365_LOCK:
            st = dict(_MA365_STATE)
        return _clean({"available": False, "warming": True, "days": days,
                       "progress": {"done": int(st.get("done") or 0),
                                    "total": int(st.get("total") or 0)}})

    # ---------- 市场情绪（涨跌停温度，2026-11-13 owner）----------
    # owner：「在站上20线公司占比下面加一块 市场情绪，用什么指标请研究下」。
    # 指标是**选过**的（doc/research/2026-11-13_市场情绪指标筛选.md，328 个交易日 × 全 A 等权）：
    #   · **涨停家数 / 触板总数** 对未来 20 日等权收益是**反指**：rank IC −0.16~−0.26
    #     （2025 −0.16/−0.22、2026 −0.21/−0.26，两年同向），Q5−Q1 −5.1pp（t=−4.6，重叠窗），
    #     扣掉当日涨跌后更强（残差 IC −0.14/−0.17）⇒ 不是"今天涨多了明天回落"的换皮；
    #   · **炸板率单指标没有信息**（IC≈0，Q5−Q1 −0.14pp t=−0.25）；
    #   · 三项（涨停−跌停−炸板）**简单合成反而把信号洗掉**（t=−0.4）⇒ 面板不做合成分。
    # ⇒ 这块只做「情绪温度计」：涨停/跌停家数 + 炸板率三件套，不做信号、不给分数。
    # 数据源 = 同花顺涨停池按日缓存（`analysis.index_regime` 每天 14:30 尾盘拉一次并落盘），
    # 本方法**只读该档、零网络**；与本地日线缓存自算的涨停家数相关 0.944（口径已互验）。
    _SENT_MEM: dict = {"ts": 0.0, "mtime": None, "val": None}

    def load_market_sentiment(self, days=120):
        """市场情绪面板数据 → 每日 涨停/跌停/炸板/封板 + 最新值与 60 日分位。只读、零网络。

        数据源**两段合并**（2026-11-13 owner 要 360 日视图）：
          · `e5_ths_cache.json` 同花顺涨停池 —— 权威，但接口只回 2025-07-08 以后；
          · `sentiment_local.json` 本地日线自算（`scripts/ops/build_sentiment_local.py`）——
            补 2023-07 起的历史，与同花顺重叠段相关 0.943（涨停）/ 0.853（跌停）。
        **同一天两边都有时以同花顺为准**，每行用 `src` 标出来源。
        """
        fp = _E5_THS_FP
        if not fp.exists():
            fp = STATE_DIR / "e5_ths_cache.json"
        loc_fp = _SENT_LOCAL_FP
        try:
            days = max(20, min(int(days or 120), 1200))
        except Exception:
            days = 120
        try:
            mt = (fp.stat().st_mtime,
                  (loc_fp.stat().st_mtime if loc_fp.exists() else 0.0))
        except OSError:
            return _clean({"available": False, "error": "涨跌停缓存不存在（index_regime 尚未跑过一次）"})
        now = _time_mod.time()
        mem = self._SENT_MEM
        if mem.get("val") and mem.get("mtime") == mt and (now - float(mem.get("ts") or 0)) < 300:
            rec = mem["val"]
        else:
            try:
                rec = json.loads(fp.read_text(encoding="utf-8"))
            except Exception as e:
                return _clean({"available": False, "error": f"涨跌停缓存读取失败: {type(e).__name__}"})
            local = {}
            if loc_fp.exists():
                try:
                    local = (json.loads(loc_fp.read_text(encoding="utf-8")) or {}).get("series") or {}
                except Exception:
                    local = {}
            rec = {"ths": rec, "local": local}
            self._SENT_MEM = {"ts": now, "mtime": mt, "val": rec}
        ths, local = (rec.get("ths") or {}), (rec.get("local") or {})

        def _iso(x):
            x = str(x)
            if len(x) == 8 and x.isdigit():
                return f"{x[:4]}-{x[4:6]}-{x[6:]}"
            return x[:10]

        merged = {}
        for d, v in local.items():                      # 先铺本地历史
            # 覆盖家数不足的日期（早期缓存不全 / 盘中半成品）不要：家数会被系统性低估
            if int(v.get("n") or 0) < 2000:
                continue
            d = _iso(d)
            if len(d) != 10:
                continue
            zt, dt = int(v.get("zt") or 0), int(v.get("dt") or 0)
            touch = v.get("touch")
            zb = v.get("zb_rate")
            merged[d] = {
                "date": d, "zt": zt, "dt": dt, "net": zt - dt,
                "touch": (int(touch) if touch is not None else None),
                "zb_rate": (round(float(zb) * 100, 2) if zb is not None else None),
                "seal_rate": (round((1.0 - float(zb)) * 100, 2) if zb is not None else None),
                "src": "local",
            }
        for k, v in ths.items():                        # 同花顺覆盖同日（权威）
            if v.get("zt_count") is None or v.get("dt_count") is None:
                continue
            k = str(k)
            if len(k) != 8:
                continue
            zt, dt = int(v["zt_count"]), int(v["dt_count"])
            touch, zb = v.get("zt_touched"), v.get("zb_rate")
            merged[f"{k[:4]}-{k[4:6]}-{k[6:]}"] = {
                "date": f"{k[:4]}-{k[4:6]}-{k[6:]}", "zt": zt, "dt": dt, "net": zt - dt,
                "touch": (int(touch) if touch is not None else None),
                "zb_rate": (round(float(zb) * 100, 2) if zb is not None else None),
                "seal_rate": (round((1.0 - float(zb)) * 100, 2) if zb is not None else None),
                "src": "ths",
            }
        rows = [merged[d] for d in sorted(merged)]
        if not rows:
            return _clean({"available": False, "error": "涨跌停缓存里没有有效记录"})

        # 2026-11-25 owner：「加一张每日涨跌家数图，5 日均线平滑，并类比画出三区」。
        # 涨跌家数来自本地日线全池自算（`core.breadth_daily`，日频缓存 + 后台重建），
        # 与涨跌停家数**来源独立** ⇒ 每行按 date 补 up/dn/flat/n，缺的日期给 None。
        _bd_meta = {}
        try:
            from core import breadth_daily as _bd
            _bd_meta = _bd.merge_into(rows, 86400.0)   # 日频缓存（盘后重建一次/天）
        except Exception:
            _swallow("gui.load_market_sentiment.breadth")

        # ── 情绪温度指数（0~100）：owner 2026-11-13「指标太多看着乱，加权合成一个指数」。
        # 权重按**证据**定（scripts/experiment/sentiment_index_screen_20261113.py）：
        #   0.5 × 触板总数的 60 日分位      —— 单项信息量最大（IC −0.259）；"今天有多少票去摸过板"
        # + 0.3 × (1 − 炸板率分位)         —— 封板质量；单指标 IC≈0，但用来区分"摸板多而封不住"
        # + 0.2 × (1 − 跌停家数分位)       —— 亏钱效应
        # ⚠️ 合成**比单看触板更弱**（分位差 3.35pp → 1.39pp），且信息集中在 2026 后半段
        #   ⇒ 它是**可读性工具**，不是更好用的信号；面板上照实写。
        # 不用上涨家数占比：IC 方向与上证温度相反（+0.056）且与指数相关 0.71，加进去只会稀释。
        p_touch = _sent_roll_pct([r["touch"] for r in rows])
        p_zb = _sent_roll_pct([r["zb_rate"] for r in rows])
        p_dt = _sent_roll_pct([r["dt"] for r in rows])

        # 2026-12-04 owner：「过度平滑导致情绪缺乏灵敏度」——分项平滑窗口 5→3 日。
        # 研究（801 个交易日）：3 日均值相对 5 日，日变化幅度 +39%、同日指数相关
        # 0.233→0.310、分区切换 50→68 次/年；whipsaw 85→149，仍在可读范围。
        # 先把三个分位各自取 3 日均值，再加权 —— 线性等价于"先合成再平均"。
        def _ma_sent(vals):
            out = []
            for j in range(len(vals)):
                seg = [v for v in vals[max(0, j - (_SENT_SMOOTH_N - 1)):j + 1]
                       if v is not None]
                out.append(round(sum(seg) / len(seg), 4)
                           if len(seg) >= max(2, _SENT_SMOOTH_N - 1) else None)
            return out

        p_touch_ma, p_zb_ma, p_dt_ma = _ma_sent(p_touch), _ma_sent(p_zb), _ma_sent(p_dt)
        for j, r in enumerate(rows):
            # sent = 当日原始温度（tooltip 里给对照）；sent_ma = 3 日均值 = **面板展示/分区/跨越口径**
            r["sent"] = (round(100.0 * (0.5 * p_touch[j]
                                        + 0.3 * (1.0 - p_zb[j])
                                        + 0.2 * (1.0 - p_dt[j])), 1)
                         if None not in (p_touch[j], p_zb[j], p_dt[j]) else None)
            r["sent_ma"] = (round(100.0 * (0.5 * p_touch_ma[j]
                                           + 0.3 * (1.0 - p_zb_ma[j])
                                           + 0.2 * (1.0 - p_dt_ma[j])), 1)
                            if None not in (p_touch_ma[j], p_zb_ma[j], p_dt_ma[j]) else None)
        # 2026-12-02 owner：综合温度加入「量能」；三分项权重按 PCA 研究定为
        # 涨跌停 0.37 / 上涨家数 0.33 / 量能 0.30（见 _SENT_W_* 注释）。
        try:
            _ratio = []
            for r in rows:
                u, n = r.get("up"), r.get("dn")
                _ratio.append(100.0 * u / (u + n)
                              if (u is not None and n is not None and (u + n) > 0) else None)
            _bre = []
            for j in range(len(_ratio)):
                seg = [v for v in _ratio[max(0, j - (_SENT_SMOOTH_N - 1)):j + 1]
                       if v is not None]
                _bre.append(round(sum(seg) / len(seg), 1)
                            if len(seg) >= max(2, _SENT_SMOOTH_N - 1) else None)
            _turn = _market_turnover_daily()
            _vol = _sent_volume_temp([r["date"] for r in rows], _turn)
            _vrel = _sent_volume_rel_pct([r["date"] for r in rows], _turn)
            for j, r in enumerate(rows):
                r["breadth_temp"] = _bre[j]
                r["vol_temp"] = _vol[j]
                r["vol_rel"] = _vrel[j]
                a, b, c = r.get("sent_ma"), _bre[j], _vol[j]
                r["comp_temp"] = (round(_SENT_W_LIMIT * a + _SENT_W_BREADTH * b
                                        + _SENT_W_VOLUME * c, 1)
                                  if None not in (a, b, c) else None)
        except Exception:
            _swallow("gui.load_market_sentiment.composite")
        # ── 5 日斜率（2026-11-19 owner：「斜率陡 → 时间持续不长？」）───────────────
        # 口径：slope5 = (sent_ma[t] − sent_ma[t−5]) / 5（点/日），曲线为 3 日均值口径。
        # 研究（2023-07-26~2026-11-19，783 行，见 doc/solutions/2026-11-19_情绪温度斜率判词.md）：
        #   · 陡峭上行段（斜率 ≥ P80 ≈ +2.6/日）历史 54 段，**中位只持续 3 天**（最长 7）
        #     ⇒ owner 的"斜率陡，它时间不会长"在**温度自身寿命**上成立；
        #   · 段末之后 5 日温度平均回落 ~10 点（>80% 的段 5 日内转跌）；
        #   · **但同期上证未来 5 日 +0.67%、胜率 59%**（平缓段 −0.15%/44%）⇒ 它不是卖点/买点，
        #     只能当"这波温度还剩下几天"的可读性提示。面板上照实写。
        _sv = [r.get("sent_ma") for r in rows]
        for _j, _r in enumerate(rows):
            if _j >= 5 and _sv[_j] is not None and _sv[_j - 5] is not None:
                _r["slope5"] = round((_sv[_j] - _sv[_j - 5]) / 5.0, 2)
            else:
                _r["slope5"] = None
        _slopes = [x for x in (r["slope5"] for r in rows) if x is not None]
        slope_info = {"threshold": None, "episodes": 0, "median_len": None, "max_len": None,
                      "fwd5_temp_mean": None, "fwd5_fall_ratio": None, "starts": [],
                      "cur": None, "cur_pct": None}
        if len(_slopes) >= 60:
            _sorted = sorted(_slopes)
            _th = round(_sorted[int(len(_sorted) * 0.8)], 2)
            _eps = []
            _i = 0
            while _i < len(rows):
                _sl = rows[_i]["slope5"]
                if _sl is not None and _sl >= _th:
                    _j2 = _i
                    while (_j2 + 1 < len(rows) and rows[_j2 + 1]["slope5"] is not None
                           and rows[_j2 + 1]["slope5"] >= _th):
                        _j2 += 1
                    _eps.append((_i, _j2))
                    _i = _j2 + 1
                else:
                    _i += 1
            _lens = [b - a + 1 for a, b in _eps]
            _fwd5 = [_sv[b + 5] - _sv[b] for a, b in _eps
                     if b + 5 < len(rows) and _sv[b] is not None and _sv[b + 5] is not None]
            slope_info.update({
                "threshold": _th, "episodes": len(_eps),
                "median_len": sorted(_lens)[len(_lens) // 2] if _lens else None,
                "max_len": max(_lens) if _lens else None,
                "fwd5_temp_mean": round(sum(_fwd5) / len(_fwd5), 1) if _fwd5 else None,
                "fwd5_fall_ratio": (round(sum(1 for x in _fwd5 if x < 0) / len(_fwd5), 2)
                                    if _fwd5 else None),
                "starts": [rows[a]["date"] for a, _ in _eps],
            })
        _cur = rows[-1].get("slope5")
        if _cur is not None and _slopes:
            slope_info["cur"] = _cur
            slope_info["cur_pct"] = round(sum(1 for x in _slopes if x <= _cur) / len(_slopes), 2)

        # ── 弱势区 → 强势区 的跨越（2026-11-13 owner：「跨越的时间标注出来」）。
        # 用**全量 rows** 算，不受前端区间切片影响（切到近 120 日也还是同一批跨越）。
        # 口径跑在 **3 日均值**上（与曲线/分区一致），否则标记点和色带对不上。
        def _zone(v):
            if v is None:
                return None
            return 0 if v < 40 else (1 if v < 60 else 2)

        transitions = self._sent_transitions([r.get("sent_ma") for r in rows],
                                             [r["date"] for r in rows])
        cycles = self._sent_cycles([r.get("sent_ma") for r in rows],
                                   [r["date"] for r in rows])
        swings = self._sent_swings([r.get("sent_ma") for r in rows],
                                   [r["date"] for r in rows])
        _sent_by_date = {r["date"]: r.get("sent_ma") for r in rows}
        for t in transitions:
            t["sent"] = _sent_by_date.get(t["to"])   # 跨越当日的（平滑后）温度值，前端打点用
        _td = [t["days"] for t in transitions]
        series = rows[-days:]

        def _pct_rank(vals, x, w=60):
            seg = [v for v in vals[-w:] if v is not None]
            if not seg or x is None:
                return None
            return round(sum(1 for v in seg if v <= x) / len(seg), 3)

        zt_all = [r["zt"] for r in rows]
        zb_all = [r["zb_rate"] for r in rows]
        last = series[-1]
        j_last = len(rows) - 1
        # 当前区 + 已连续几天：从尾往前数，遇到换区就停（口径 = 3 日均值，与曲线一致）
        _zone_last = _zone(last.get("sent_ma"))
        _zone_days = 0
        if _zone_last is not None:
            for _k in range(1, len(rows) + 1):
                if _zone(rows[-_k].get("sent_ma")) != _zone_last:
                    break
                _zone_days = _k
        stats = {
            "zt_p60": _pct_rank(zt_all, last["zt"]),
            "zb_rate_p60": _pct_rank(zb_all, last["zb_rate"]),
            "zt_ma5": round(sum(zt_all[-5:]) / len(zt_all[-5:]), 1) if zt_all else None,
            "n_days": len(rows),
            # 指数分项（解释"这个数是怎么来的"）：**3 日均值后的分位**，与展示的指数同口径
            "sent_parts": {"touch": p_touch_ma[j_last], "zb": p_zb_ma[j_last],
                           "dt": p_dt_ma[j_last]},
            "sent_p60": _pct_rank([r["sent_ma"] for r in rows], last.get("sent_ma")),
            # 数据来源构成：让面板能说清"哪一段是同花顺、哪一段是本地自算"
            "src_ths": sum(1 for r in rows if r.get("src") == "ths"),
            "src_local": sum(1 for r in rows if r.get("src") == "local"),
            "trans": ({"n": len(_td),
                       "median": sorted(_td)[len(_td) // 2] if _td else None,
                       "mean": round(sum(_td) / len(_td), 1) if _td else None,
                       "min": min(_td) if _td else None,
                       "max": max(_td) if _td else None} if _td else
                      {"n": 0, "median": None, "mean": None, "min": None, "max": None}),
            # 当前处于哪个区 + 已连续几天（弱势区里"第几天"最有参考价值）
            "zone": _zone_last,
            "zone_days": _zone_days,
            # 5 日斜率：当前值/历史百分位 + 陡峭上行段（≥P80）的寿命统计（2026-11-19）
            "slope": slope_info,
        }
        return _clean({"available": True, "source": "ths_limit_up_pool",
                       "days": days, "series": series, "last": last, "stats": stats,
                       "weights": {"touch": 0.5, "zb": 0.3, "dt": 0.2},
                       "transitions": transitions,
                       "cycles": cycles,          # 情绪周期（强弱段）
                       "swings": swings,          # 峰谷摆段（极高↔极低，竖线+天数）
                       # 每日涨跌家数（2026-11-25）：缓存元信息给前端做「重建中→30s 后重取」
                       "breadth": {"built_at": (_bd_meta or {}).get("built_at") or "",
                                   "n_days": int((_bd_meta or {}).get("n_days") or 0),
                                   "pending": bool((_bd_meta or {}).get("stale"))},
                       "start": series[0]["date"], "end": last["date"],
                       "latest_date": last["date"]})

    # 盘中实时情绪读数（2026-11-16 owner「盘中情绪盘内无法实时更新」）：上面的
    # `load_market_sentiment` 只读 14:30 尾盘快照 ⇒ 盘中（约 09:25~14:30）面板数字是昨天的。
    # 这里补一条**独立**盘中读数：同花顺涨停池 limit=1 计数（与日频同源、零缓存写入），
    # 只在交易时段发起、~60s 内存缓存；前端标「今日盘中（实时，未定型）」。
    # **不写进日频 series** —— 60 日分位 / 3 日均值不能被一根未定型的盘中数污染。
    # ── 板块「箱体震荡」扫描（2026-11-28 owner：「板块扫描增加一个扫描：处在箱体内震荡」）──
    # 口径：板块**等权指数**（成分股日收益均值 → 累计）最近 40 个交易日：
    #   · 箱体振幅 (hi−lo)/lo ≤ 15%
    #   · 趋势斜率（首末 5 个 3 日均值差 / 均值 / 天数）|≤| 0.15%/日
    #   · 现价在箱体内部（距上下沿都 ≥2%，即 pos∈[5%,95%] 且最近 5 日未创新高/新低）
    # 结果日频缓存，后台单飞计算（全池日线一遍 ~10s）；星轨接口只做合并。
    _SECTOR_BOX_TTL = 86400.0
    _SECTOR_BOX_FP = BASE / "t_io" / "cache" / "sector_box.json"
    _SECTOR_BOX_MEM: dict = {"ts": 0.0, "key": None, "val": None}
    _SECTOR_BOX_RUN: dict = {"running": False}
    _SECTOR_BOX_LOCK = threading.Lock()

    def load_sector_box(self):
        """板块箱体状态（SWR）：日频缓存 + 后台单飞重算。返回 {date, computed_at, rows:{板块:{...}}}。"""
        today = datetime.now().strftime("%Y-%m-%d")
        now = _time_mod.time()
        with self._SECTOR_BOX_LOCK:
            mem = self._SECTOR_BOX_MEM
            val = mem.get("val") if (mem.get("key") == today
                                     and (now - float(mem.get("ts") or 0.0)) < self._SECTOR_BOX_TTL) else None
            running = bool(self._SECTOR_BOX_RUN.get("running"))
        if val is None:
            try:
                d = json.loads(self._SECTOR_BOX_FP.read_text(encoding="utf-8"))
                if isinstance(d, dict) and d.get("date") == today:
                    val = d
                    with self._SECTOR_BOX_LOCK:
                        self._SECTOR_BOX_MEM = {"ts": now, "key": today, "val": d}
            except Exception:
                val = None
        if (val is None or str(val.get("date") or "") != today) and not running:
            with self._SECTOR_BOX_LOCK:
                self._SECTOR_BOX_RUN["running"] = True

            def _bg():
                try:
                    out = self._compute_sector_box()
                    if out.get("rows"):
                        self._SECTOR_BOX_FP.parent.mkdir(parents=True, exist_ok=True)
                        tmp = self._SECTOR_BOX_FP.with_suffix(".tmp")
                        tmp.write_text(json.dumps(_clean(out), ensure_ascii=False), encoding="utf-8")
                        tmp.replace(self._SECTOR_BOX_FP)
                        with self._SECTOR_BOX_LOCK:
                            self._SECTOR_BOX_MEM = {"ts": _time_mod.time(), "key": today,
                                                    "val": _clean(out)}
                except Exception:
                    _swallow("gui._compute_sector_box")
                finally:
                    with self._SECTOR_BOX_LOCK:
                        self._SECTOR_BOX_RUN["running"] = False
            _th.Thread(target=_bg, daemon=True, name="sector-box").start()
        return _clean(val or {"date": today, "rows": {}})

    # ── 箱体震荡**个股**扫描（2026-11-28 owner 澄清：要的是个股检索，不是板块表）──
    # 口径（全离线，读本地日线）：当前箱体（rel=0）满足
    #   · 箱体跨度 ≥60 自然日、振幅 ≤20%、近 60 日箱内占据 ≥20 天
    #   · 现价在箱体中部 12%~88%（排除贴上沿/下沿的"准突破/准破位"）
    #   · 当日涨跌幅 |≤9.5%|（涨停/跌停不算震荡）
    # 结果按日缓存到 `t_io/cache/box_osc_{date}.json`；首次后台计算 ~15~30s。
    _BOX_OSC_TTL = 86400.0
    _BOX_OSC_MEM: dict = {"ts": 0.0, "key": None, "val": None}
    _BOX_OSC_RUN: dict = {"running": False}
    _BOX_OSC_PROG: dict = {}          # {date: {"done","total","t0"}} —— 前端进度条用
    _BOX_OSC_LOCK = threading.Lock()

    def load_box_osc(self, date=None):
        """箱体震荡个股表 → {available, date, computed_at, count, stocks, warming}。SWR。"""
        day = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        key = day
        now = _time_mod.time()
        with self._BOX_OSC_LOCK:
            mem = self._BOX_OSC_MEM
            val = mem.get("val") if (mem.get("key") == key
                                     and (now - float(mem.get("ts") or 0.0)) < self._BOX_OSC_TTL) else None
            running = bool(self._BOX_OSC_RUN.get("running"))
        fp = BASE / "t_io" / "cache" / f"box_osc_{day}.json"
        _BOX_OSC_SCHEMA = 2      # v2 = 长箱体门槛 + 评分/分档（旧档没有 tier，必须重算）
        if val is None:
            try:
                d = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(d, dict) and d.get("date") == day                         and int(d.get("schema") or 0) == _BOX_OSC_SCHEMA:
                    val = d
                    with self._BOX_OSC_LOCK:
                        self._BOX_OSC_MEM = {"ts": now, "key": key, "val": d}
            except Exception:
                val = None
        stale = val is None or str(val.get("date") or "") != day
        if stale and not running:
            with self._BOX_OSC_LOCK:
                self._BOX_OSC_RUN["running"] = True

            def _bg():
                try:
                    out = self._compute_box_osc(day)
                    if out.get("stocks") is not None:
                        fp.parent.mkdir(parents=True, exist_ok=True)
                        tmp = fp.with_suffix(".tmp")
                        tmp.write_text(json.dumps(_clean(out), ensure_ascii=False), encoding="utf-8")
                        tmp.replace(fp)
                        with self._BOX_OSC_LOCK:
                            self._BOX_OSC_MEM = {"ts": _time_mod.time(), "key": key, "val": _clean(out)}
                except Exception:
                    _swallow("gui._compute_box_osc")
                finally:
                    with self._BOX_OSC_LOCK:
                        self._BOX_OSC_RUN["running"] = False
                        self._BOX_OSC_PROG.pop(day, None)
            _th.Thread(target=_bg, daemon=True, name="box-osc").start()
        if val is None:
            prog = dict(self._BOX_OSC_PROG.get(day) or {})
            return _clean({"available": False, "warming": True, "date": day,
                           "stocks": [], "count": 0, "progress": prog})
        return _clean(val)

    def _compute_box_osc(self, day):
        """全池扫描"处在箱体震荡"的个股（后台线程）。"""
        try:
            from core import chart_cache as _cc
            from core.scanners import _box_for, _cons_bars
            from core.breadth_daily import is_stock
        except Exception:
            return {"available": False, "date": day, "stocks": [], "count": 0, "error": "依赖不可用"}
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {}) or {}
        bmap = _concept_board()
        codes = [c for c in sorted({str(x) for x in jy.keys() if str(x).isdigit()} | set(bmap.keys()))
                 if is_stock(c)]
        total = len(codes)
        with self._BOX_OSC_LOCK:
            self._BOX_OSC_PROG[day] = {"done": 0, "total": total, "t0": _time_mod.time()}
        out, seen = [], 0
        _dir = BASE / "t_io" / "cache" / "daily_kline"
        for _i, code in enumerate(codes):
            if _i and _i % 100 == 0:
                with self._BOX_OSC_LOCK:
                    _pg = self._BOX_OSC_PROG.setdefault(day, {})
                    _pg.update({"done": _i, "total": total})
                _time_mod.sleep(0.003)             # 让出 GIL（UI 线程/桥接不被饿死）
            # ── 原始 JSON 预筛（不建 DataFrame，快 ~10 倍）──
            # 条件都很宽松，只用来砍掉明显不是箱体的：60 日振幅 >28%、|斜率| >0.6%/日、
            # 现价 <2 元、当日涨跌停、行数 <80。
            try:
                raw = _load_json(_dir / f"{code}.json", {}) or {}
                rows = raw.get("rows") or []
            except Exception:
                continue
            if len(rows) < 45:
                continue
            rows = [r for r in rows if str(r.get("date") or "")[:10] <= day]
            if len(rows) < 45:
                continue
            try:
                _cl = [float(r.get("close") or 0) for r in rows[-60:]]
            except Exception:
                continue
            if len(_cl) < 35 or min(_cl) <= 2.0:
                continue
            _hi, _lo = max(_cl), min(_cl)
            if _lo <= 0 or (_hi - _lo) / _lo > 0.35:
                continue
            _a = sum(_cl[-5:]) / 5
            _z = sum(_cl[:5]) / 5
            _mean = (_a + _z) / 2 or 1e-9
            if abs((_z - _a) / _mean / max(1, len(_cl) - 5)) > 0.008:
                continue
            if abs(_cl[-1] / _cl[-2] - 1) > 0.10:
                continue
            try:
                df = _cc.load_daily_display(code)
            except Exception:
                df = None
            if df is None or getattr(df, "empty", True) or len(df) < 60:
                continue
            try:
                _dates = df["date"].astype(str)
                _today = datetime.now().strftime("%Y-%m-%d")
                if str(_dates.iloc[-1]) != day:        # 按 as-of 截断
                    df = df[_dates <= day]
                    if df.empty:
                        continue
                    # 历史日期扫描必须**真有那一天的 bar**：本地缓存末根早于目标日
                    # （停牌/未更新）时，拿更旧的 bar 当"那天"会把历史数量算多
                    # （2026-11-28 实测：11-27 因此虚增到 258，真实 151）。
                    if day < _today and str(df["date"].astype(str).iloc[-1]) != day:
                        continue
                seen += 1
                # 统一口径：门槛/评分/分档全部走 core.box_osc.evaluate（与历史统计同源）
                from core.box_osc import evaluate as _eval_box_osc
                _m = _eval_box_osc(df)
                if not _m:
                    continue
                info = jy.get(code) if isinstance(jy.get(code), dict) else {}
                _prev = float(df["close"].iloc[-2]) if len(df) >= 2 else 0
                _chg = (_m["close"] / _prev - 1) * 100 if _prev > 0 else 0.0
                out.append({"code": code,
                            "name": str((info or {}).get("name") or code),
                            "board": str(bmap.get(code) or ""),
                            "price": _m["close"], "chg": round(_chg, 2),
                            "pos": _m["pos"], "amp": _m["amp"],
                            "slope": _m["slope"],
                            "days": _m["days"], "cons": _m["cons"],
                            "score": _m["score"], "tier": _m["tier"],
                            "box_hi": _m["hi"], "box_lo": _m["lo"]})
            except Exception:
                continue
        with self._BOX_OSC_LOCK:
            self._BOX_OSC_PROG.pop(day, None)
        # 按酝酿质量评分降序（时长权重最大），同分再按振幅
        out.sort(key=lambda x: (-x.get("score", 0), x["amp"]))
        return {"available": True, "date": day, "schema": 2,
                "computed_at": datetime.now().strftime("%H:%M:%S"),
                "scanned": seen, "count": len(out), "stocks": out}

    # ── 月线 MACD 翻红个股扫描（2026-12-17 owner：「选股猎手中的箱体震荡个股 换成扫描月线MACD翻红」）──
    # 全池（概念池∪主板块映射，过滤 ST/非股票）读本地日线缓存；月线=自然月收盘（含当月未走完），
    # EMA12/26/9 → DIF/DEA/柱；月柱 > 0 即命中（翻红月数 flip_bars_ago 见 monthly_macd_state，
    # 0=本月刚翻红）。结果按日缓存 `t_io/cache/monthly_macd_red_{date}.json`；后台单飞，SWR。
    _MONTHLY_MACD_RED_TTL = 86400.0
    _MMR_MEM: dict = {"ts": 0.0, "key": None, "val": None}
    _MMR_RUN: dict = {"running": False}
    _MMR_PROG: dict = {}
    _MMR_LOCK = threading.Lock()

    def load_monthly_macd_red(self, date=None):
        """月线 MACD 红柱个股表 → {available, date, computed_at, scanned, count, stocks, warming}。SWR。"""
        day = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        key = day
        now = _time_mod.time()
        with self._MMR_LOCK:
            mem = self._MMR_MEM
            val = mem.get("val") if (mem.get("key") == key
                                     and (now - float(mem.get("ts") or 0.0)) < self._MONTHLY_MACD_RED_TTL) else None
            running = bool(self._MMR_RUN.get("running"))
        fp = BASE / "t_io" / "cache" / f"monthly_macd_red_{day}.json"
        _SCHEMA = 2      # v2 = 修 DEA 标量 bug 后的正确月线 MACD 快照
        if val is None:
            try:
                d = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(d, dict) and d.get("date") == day and int(d.get("schema") or 0) == _SCHEMA:
                    val = d
                    with self._MMR_LOCK:
                        self._MMR_MEM = {"ts": now, "key": key, "val": d}
            except Exception:
                val = None
        stale = val is None or str(val.get("date") or "") != day
        if stale and not running:
            with self._MMR_LOCK:
                self._MMR_RUN["running"] = True

            def _bg():
                try:
                    out = self._compute_monthly_macd_red(day)
                    if out.get("stocks") is not None:
                        fp.parent.mkdir(parents=True, exist_ok=True)
                        tmp = fp.with_suffix(".tmp")
                        tmp.write_text(json.dumps(_clean(out), ensure_ascii=False), encoding="utf-8")
                        tmp.replace(fp)
                        with self._MMR_LOCK:
                            self._MMR_MEM = {"ts": _time_mod.time(), "key": key, "val": _clean(out)}
                except Exception:
                    _swallow("gui._compute_monthly_macd_red")
                finally:
                    with self._MMR_LOCK:
                        self._MMR_RUN["running"] = False
                        self._MMR_PROG.pop(day, None)
            _th.Thread(target=_bg, daemon=True, name="monthly-macd-red").start()
        if val is None:
            prog = dict(self._MMR_PROG.get(day) or {})
            return _clean({"available": False, "warming": True, "date": day,
                           "stocks": [], "count": 0, "progress": prog})
        return _clean(val)

    def _compute_monthly_macd_red(self, day):
        """全池扫描月线 MACD 红柱（后台线程；零网络，只读日线缓存）。"""
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {}) or {}
        bmap = _concept_board()
        try:
            from core.breadth_daily import is_stock
        except Exception:
            is_stock = lambda c: len(str(c)) == 6 and str(c).isdigit()  # noqa: E731
        codes = [c for c in sorted({str(x) for x in jy.keys() if str(x).isdigit()} | set(bmap.keys()))
                 if is_stock(c)]
        total = len(codes)
        with self._MMR_LOCK:
            self._MMR_PROG[day] = {"done": 0, "total": total, "t0": _time_mod.time()}
        try:
            names = self._instrument_names() or {}
        except Exception:
            names = {}
        out = []
        _dir = BASE / "t_io" / "cache" / "daily_kline"
        _today = datetime.now().strftime("%Y-%m-%d")
        for _i, code in enumerate(codes):
            if _i and _i % 100 == 0:
                with self._MMR_LOCK:
                    _pg = self._MMR_PROG.setdefault(day, {})
                    _pg.update({"done": _i, "total": total})
                _time_mod.sleep(0.003)             # 让出 GIL
            try:
                raw = _load_json(_dir / f"{code}.json", {}) or {}
                rows = raw.get("rows") or []
                if len(rows) < 300:
                    continue
                rows = [r for r in rows if str(r.get("date") or "")[:10] <= day]
                if len(rows) < 300:
                    continue
                if day < _today and str(rows[-1].get("date") or "")[:10] != day:
                    continue                       # 历史日没有当日 bar（停牌/未更新）不算
                closes = _monthly_closes_from_rows(rows)
                snap = monthly_macd_snapshot(closes)
                if not snap or not snap.get("red"):
                    continue
                info = jy.get(code) if isinstance(jy.get(code), dict) else {}
                _prev = float(rows[-2].get("close") or 0) if len(rows) >= 2 else 0.0
                _px = float(rows[-1].get("close") or 0)
                _chg = (_px / _prev - 1) * 100 if _prev > 0 else 0.0
                out.append({
                    "code": code,
                    "name": str((info or {}).get("name") or names.get(code) or code),
                    "board": str(bmap.get(code) or ""),
                    "price": round(_px, 3),
                    "chg": round(_chg, 2),
                    "month": str(rows[-1].get("date") or "")[:7],
                    "dif": snap["dif"], "dea": snap["dea"], "hist": snap["hist"],
                    "hist_prev": snap.get("hist_prev"),
                    "flip_bars_ago": snap["flip_bars_ago"],
                    "flip": bool(snap.get("flip")),
                })
            except Exception:
                continue
        with self._MMR_LOCK:
            self._MMR_PROG.pop(day, None)
        out.sort(key=lambda x: ((x.get("flip_bars_ago") if x.get("flip_bars_ago") is not None else 9999),
                                -float(x.get("hist") or 0)))
        return {"available": True, "date": day, "schema": 2,
                "computed_at": datetime.now().strftime("%H:%M:%S"),
                "scanned": total, "count": len(out), "stocks": out}

    # ── 箱体震荡 A/B/C 数量历史（近 3 年，2026-11-28 owner）──────────────────
    # 口径为**近似**（30 日分位箱体向量化，见 core/box_osc_hist.py 模块 docstring）；
    # 日频缓存 + 后台单飞重建（全池 ~1~2 分钟），调用线程只读文件。
    _BOX_OSC_HIST_TTL = 86400.0
    _BOX_OSC_HIST_MEM: dict = {"ts": 0.0, "val": None}
    _BOX_OSC_HIST_RUN: dict = {"running": False}
    _BOX_OSC_HIST_LOCK = threading.Lock()

    def load_box_osc_hist(self):
        """近 3 年箱体震荡 A/B/C 数量 → {dates, A, B, C, built_at, approx, warming}。"""
        import core.box_osc_hist as _boh
        now = _time_mod.time()
        with self._BOX_OSC_HIST_LOCK:
            mem = self._BOX_OSC_HIST_MEM
            val = mem.get("val") if (now - float(mem.get("ts") or 0.0)) < self._BOX_OSC_HIST_TTL else None
            running = bool(self._BOX_OSC_HIST_RUN.get("running"))
        if val is None:
            d = _boh.read_cache()
            if d:
                val = d
                with self._BOX_OSC_HIST_LOCK:
                    self._BOX_OSC_HIST_MEM = {"ts": now, "val": d}
        fresh = bool(val) and str(val.get("built_at") or "")[:10] == datetime.now().strftime("%Y-%m-%d")
        if (not fresh) and not running:
            with self._BOX_OSC_HIST_LOCK:
                self._BOX_OSC_HIST_RUN["running"] = True

            def _bg():
                try:
                    out = _boh.build()
                    if out:
                        with self._BOX_OSC_HIST_LOCK:
                            self._BOX_OSC_HIST_MEM = {"ts": _time_mod.time(), "val": _clean(out)}
                except Exception:
                    _swallow("gui._compute_box_osc_hist")
                finally:
                    with self._BOX_OSC_HIST_LOCK:
                        self._BOX_OSC_HIST_RUN["running"] = False
            _th.Thread(target=_bg, daemon=True, name="box-osc-hist").start()
        if not val:
            return _clean({"available": False, "warming": True, "dates": [], "A": [], "B": [], "C": []})
        out = dict(val)
        out["available"] = True
        out["warming"] = bool(not fresh and running)
        # 综合情绪温度（2026-11-28 owner：与 A/B/C 同图画在右轴）
        out["temp"] = self._sent_comp_for_dates(out.get("dates") or [])
        return _clean(out)

    def _sent_comp_for_dates(self, dates):
        """综合温度（按日期对齐）：0.37×涨跌停温度 + 0.32×上涨家数温度 + 0.32×量能温度。

        分项与权重在 `load_market_sentiment` 里统一算好（`comp_temp`），
        这里只做日期对齐；缺失日期给 None（前端断线，不插值）。
        权重依据：`scripts/experiment/sentiment_composite_weights_20261202.py`（PCA 共识）。
        """
        if not dates:
            return []
        try:
            rows = (self.load_market_sentiment(1200) or {}).get("series") or []
        except Exception:
            return [None] * len(dates)
        comp = {str(r.get("date"))[:10]: r.get("comp_temp")
                for r in rows if r.get("comp_temp") is not None}
        return [comp.get(str(d0)[:10]) for d0 in dates]

    def load_sector_box_table(self):
        """箱体震荡板块表（前端卡片用）：读日频缓存 → 按 震荡优先/振幅升序 排序。

        SWR：不在调用线程上算（`load_sector_box` 会踢后台单飞），这里只做排序与状态标注。
        """
        d = self.load_sector_box() or {}
        rows = d.get("rows") or {}
        out = []
        for name, b in rows.items():
            if not isinstance(b, dict):
                continue
            try:
                osc = bool(b.get("osc"))
                amp = float(b.get("amp") or 0)
                slope = float(b.get("slope") or 0)
            except Exception:
                continue
            pos_v = b.get("pos")
            try:
                pos_v = float(pos_v) if pos_v is not None else None
            except Exception:
                pos_v = None
            if osc:
                state = "osc"
            elif not b.get("no_break", True) and pos_v is not None and pos_v >= 95:
                state = "above"            # 站上箱体上沿（突破）
            elif not b.get("no_break", True) and pos_v is not None and pos_v <= 5:
                state = "below"            # 跌破箱体下沿
            elif pos_v is not None and pos_v > 100:
                state = "above"
            elif pos_v is not None and pos_v < 0:
                state = "below"
            elif not b.get("no_break", True):
                state = "break"
            elif slope >= 0.20:
                state = "up"
            elif slope <= -0.20:
                state = "down"
            else:
                state = "edge"
            out.append({"board": name, "state": state, "osc": osc,
                        "pos": b.get("pos"), "amp": round(amp, 1),
                        "slope": b.get("slope"), "up_dist": b.get("up_dist"),
                        "dn_dist": b.get("dn_dist"), "days": b.get("days")})
        out.sort(key=lambda x: (0 if x["osc"] else 1, x["amp"]))
        return _clean({"available": bool(out), "date": d.get("date") or "",
                       "computed_at": d.get("computed_at") or "",
                       "n": len(out), "n_osc": sum(1 for x in out if x["osc"]),
                       "rows": out,
                       "warming": not bool(out)})

    def _compute_sector_box(self, lookback=80, win=40):
        """实算：板块等权指数 → 箱体指标（后台线程用）。"""
        try:
            from core import chart_cache as _cc
        except Exception:
            return {"date": datetime.now().strftime("%Y-%m-%d"), "rows": {}}
        # 交易日：指数日线缓存
        try:
            _rows = (_load_json(_DAILY_KLINE_DIR / "index_sh000001.json", {}) or {}).get("rows") or []
            tdays = [str(r.get("date"))[:10] for r in _rows if r.get("date")][-int(lookback):]
        except Exception:
            tdays = []
        if len(tdays) < win:
            return {"date": datetime.now().strftime("%Y-%m-%d"), "rows": {}}
        bmap = _concept_board()
        boards = {}
        for c, b in bmap.items():
            b = str(b or "").strip()
            if b:
                boards.setdefault(b, []).append(c)
        base = BASE / "t_io" / "cache" / "daily_kline"
        reten = {}
        for codes in boards.values():
            for c in codes:
                if c in reten:
                    continue
                try:
                    ds, cl = _cc.daily_close_series(base / f"{c}.json")
                except Exception:
                    continue
                if len(cl) < 20:
                    continue
                m = {}
                for i in range(1, len(cl)):
                    if cl[i - 1] > 0:
                        m[ds[i]] = cl[i] / cl[i - 1] - 1
                reten[c] = m
        out = {}
        for b, codes in boards.items():
            acc = []
            idx = 100.0
            covered = 0
            for d0 in tdays:
                rs = [reten[c][d0] for c in codes if c in reten and d0 in reten[c]]
                if len(rs) < 3:
                    acc.append(None)
                    continue
                covered += 1
                idx *= (1 + sum(rs) / len(rs))
                acc.append(idx)
            closes = [v for v in acc if v is not None][-int(win):]
            if len(closes) < int(win) * 0.8 or covered < int(win) * 0.8:
                continue
            # 箱体用**前 30 日**建立，最近 10 日只做"是否仍在箱内"的检验 ——
            # 若 hi/lo 把最后 10 天也算进去，价格按构造永远在箱内，就失去"突破检测"的意义。
            n = len(closes)
            nb = max(20, n - 10)
            box, tail = closes[:nb], closes[nb:]
            if len(box) < 20 or not tail:
                continue
            hi, lo = max(box), min(box)
            if lo <= 0:
                continue
            amp = (hi - lo) / lo
            c_now = closes[-1]
            pos = (c_now - lo) / (hi - lo) if hi > lo else 0.5
            k = min(5, nb)
            a = sum(box[:k]) / k
            z = sum(box[-k:]) / k
            mean = (a + z) / 2 or 1e-9
            slope = (z - a) / mean / max(1, nb - k)     # 日斜率（相对）
            # 未突破：最近 10 日的高低点都在 [lo*0.99, hi*1.01] 内（1% 缓冲）
            no_break = max(tail) <= hi * 1.01 and min(tail) >= lo * 0.99
            middle = 0.08 <= pos <= 0.92
            osc = bool(amp <= 0.20 and abs(slope) <= 0.0020 and no_break and middle)
            out[b] = {
                "osc": osc,
                "pos": round(pos * 100, 1),            # 箱体位置 %（0=下沿 100=上沿）
                "amp": round(amp * 100, 1),            # 箱体振幅 %（前 30 日）
                "slope": round(slope * 100, 3),        # 日斜率 %/日
                "up_dist": round((hi - c_now) / c_now * 100, 1),   # 距箱体上沿 %
                "dn_dist": round((c_now - lo) / c_now * 100, 1),   # 距箱体下沿 %
                "no_break": bool(no_break),
                "days": n,
            }
        return {"date": datetime.now().strftime("%Y-%m-%d"),
                "computed_at": datetime.now().strftime("%H:%M:%S"),
                "rows": out}

    # ── 板块 × 情绪周期（顺/逆）表（2026-11-28 owner）────────────────────────
    # 研究口径：综合温度 = 0.5×涨停/跌停温度 + 0.5×涨跌家数温度（上涨占比3日均值）。
    # 板块收益 = 成分股等权日收益；市场基准 = 全池等权日收益。
    # 关键指标 = **超额收益对温度变化的相关**（把市场 beta 扣掉后，才看得出"跟不跟情绪周期"）：
    #   · 超额相关 ≥ +0.20 ⇒ 顺情绪（情绪回暖时跑赢、退潮时跑输）
    #   · 超额相关 ≤ −0.20 ⇒ 逆情绪（防御/红利型）
    #   · 其余 ⇒ 中性
    # 另有 beta10 = 温度每 +10 点，板块超额收益（%）与 t 值。
    _SECTOR_CYCLE_TTL = 86400.0
    _SECTOR_CYCLE_FP = BASE / "t_io" / "cache" / "sector_cycle.json"
    _SECTOR_CYCLE_MEM: dict = {"ts": 0.0, "key": None, "val": None}
    _SECTOR_CYCLE_RUN: dict = {"running": False}
    _SECTOR_CYCLE_LOCK = threading.Lock()

    def load_sector_cycle(self, days=120):
        """板块 × 情绪周期（顺/逆）表 → {available, rows, date, computed_at, days}。

        SWR：只读内存/磁盘缓存 + 后台单飞重算（全池日线一遍 ~10~20s），js_api 零重活。
        """
        try:
            days = max(60, min(int(days or 120), 250))
        except Exception:
            days = 120
        today = datetime.now().strftime("%Y-%m-%d")
        key = (today, days)
        now = _time_mod.time()
        with self._SECTOR_CYCLE_LOCK:
            mem = self._SECTOR_CYCLE_MEM
            val = mem.get("val") if (mem.get("key") == key
                                     and (now - float(mem.get("ts") or 0.0)) < self._SECTOR_CYCLE_TTL) else None
            running = bool(self._SECTOR_CYCLE_RUN.get("running"))
        if val is None:
            try:
                d = json.loads(self._SECTOR_CYCLE_FP.read_text(encoding="utf-8"))
                if isinstance(d, dict) and d.get("date") == today and int(d.get("days") or 0) == days:
                    val = d
                    with self._SECTOR_CYCLE_LOCK:
                        self._SECTOR_CYCLE_MEM = {"ts": now, "key": key, "val": d}
            except Exception:
                val = None
        stale = val is None or str(val.get("date") or "") != today
        if stale and not running:
            with self._SECTOR_CYCLE_LOCK:
                self._SECTOR_CYCLE_RUN["running"] = True

            def _bg():
                try:
                    out = self._compute_sector_cycle(days)
                    if out.get("available"):
                        self._SECTOR_CYCLE_FP.parent.mkdir(parents=True, exist_ok=True)
                        tmp = self._SECTOR_CYCLE_FP.with_suffix(".tmp")
                        tmp.write_text(json.dumps(_clean(out), ensure_ascii=False), encoding="utf-8")
                        tmp.replace(self._SECTOR_CYCLE_FP)
                        with self._SECTOR_CYCLE_LOCK:
                            self._SECTOR_CYCLE_MEM = {"ts": _time_mod.time(), "key": key,
                                                      "val": _clean(out)}
                except Exception:
                    _swallow("gui._compute_sector_cycle")
                finally:
                    with self._SECTOR_CYCLE_LOCK:
                        self._SECTOR_CYCLE_RUN["running"] = False
            _th.Thread(target=_bg, daemon=True, name="sector-cycle").start()
        if val is None:
            return _clean({"available": False, "warming": True, "days": days, "rows": []})
        return _clean(val)

    def _compute_sector_cycle(self, days=120):
        """实算：板块等权收益 × 综合温度变化 → 顺/逆表（后台线程用，约 10~20s）。"""
        import math
        try:
            from core import chart_cache as _cc
        except Exception:
            return {"available": False, "error": "chart_cache 不可用"}
        rows = (self.load_market_sentiment(max(int(days) + 60, 250)) or {}).get("series") or []
        if len(rows) < 60:
            return {"available": False, "error": "情绪序列不足"}
        dates = [r["date"] for r in rows]
        sent = [r.get("sent_ma") for r in rows]
        ratio = []
        for r in rows:
            u, n = r.get("up"), r.get("dn")
            ratio.append((u / (u + n) * 100) if (u is not None and n is not None and (u + n) > 0) else None)

        def _ma_sent(x):
            out = []
            for i in range(len(x)):
                w = [v for v in x[max(0, i - (_SENT_SMOOTH_N - 1)):i + 1] if v is not None]
                out.append(sum(w) / len(w) if len(w) >= max(2, _SENT_SMOOTH_N - 1) else None)
            return out

        bre = _ma_sent(ratio)
        comp = [(0.5 * sent[i] + 0.5 * bre[i])
                if (sent[i] is not None and bre[i] is not None) else None
                for i in range(len(rows))]
        bmap = _concept_board()
        boards = {}
        for c, b in bmap.items():
            b = str(b or "").strip()
            if b:
                boards.setdefault(b, []).append(c)
        base = BASE / "t_io" / "cache" / "daily_kline"
        reten = {}
        for codes in boards.values():
            for c in codes:
                if c in reten:
                    continue
                try:
                    ds, cl = _cc.daily_close_series(base / f"{c}.json")
                except Exception:
                    continue
                if len(cl) < 30:
                    continue
                m = {}
                for i in range(1, len(cl)):
                    if cl[i - 1] > 0:
                        m[ds[i]] = cl[i] / cl[i - 1] - 1
                reten[c] = m
        mkt = {}
        for m in reten.values():
            for d0, v in m.items():
                mkt.setdefault(d0, []).append(v)
        mkt = {d0: sum(v) / len(v) for d0, v in mkt.items() if len(v) >= 100}
        start = max(0, len(dates) - int(days))
        dT = [None] * (len(dates) - 1)
        for i in range(1, len(dates)):
            if comp[i] is not None and comp[i - 1] is not None:
                dT[i - 1] = comp[i] - comp[i - 1]

        def _stats(xs, ys):
            n = len(xs)
            if n < 40:
                return None
            mx = sum(xs) / n
            my = sum(ys) / n
            cov = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
            vx = sum((x - mx) ** 2 for x in xs)
            vy = sum((y - my) ** 2 for y in ys)
            if vx <= 0 or vy <= 0:
                return None
            corr = cov / math.sqrt(vx * vy)
            beta = cov / vx
            t = corr * math.sqrt((n - 2) / max(1e-12, 1 - corr * corr))
            return n, corr, beta, t

        out_rows = []
        for b, codes in boards.items():
            rs = {}
            for c in codes:
                m = reten.get(c)
                if not m:
                    continue
                for d0, v in m.items():
                    rs.setdefault(d0, []).append(v)
            xs, ya, ye = [], [], []
            for i in range(start, len(dates)):
                d0 = dates[i]
                dti = dT[i - 1] if i - 1 < len(dT) else None
                if dti is None or d0 not in rs or d0 not in mkt or len(rs[d0]) < 3:
                    continue
                r0 = sum(rs[d0]) / len(rs[d0])
                xs.append(dti)
                ya.append(r0)
                ye.append(r0 - mkt[d0])
            s_abs = _stats(xs, ya)
            s_ex = _stats(xs, ye)
            if not s_abs or not s_ex:
                continue
            n, corr, beta_ex, t_ex = s_ex
            cls = "顺" if corr >= 0.20 else ("逆" if corr <= -0.20 else "中")
            out_rows.append({
                "board": b, "n": n,
                "corr": round(s_abs[1], 3),
                "ex_corr": round(corr, 3),
                "beta10": round(beta_ex * 10 * 100, 3),
                "t": round(t_ex, 1),
                "cls": cls,
            })
        out_rows.sort(key=lambda x: -x["ex_corr"])
        return {"available": True, "date": datetime.now().strftime("%Y-%m-%d"),
                "computed_at": datetime.now().strftime("%H:%M:%S"), "days": int(days),
                "start": dates[start] if start < len(dates) else "",
                "end": dates[-1] if dates else "", "rows": out_rows}

    _SENT_LIVE_MEM: dict = {"ts": None, "date": None, "val": None}

    def load_sentiment_live(self):
        """盘中实时情绪读数（只读、独立于日频 series）。

        返回 {available, intraday, paused, date, zt, dt, touch, zb_rate, sent, sent_ma,
        zone, zone_days, fetched_at}；
        放行窗口 = 交易时段(09:15-11:35 / 12:55-15:05) ∪ 午休(11:35-12:55, paused=True)
        ∪ 收盘后到当晚(15:05 之后)；其余（开盘前/周末/网络失败）→ {available: False}
        （前端隐藏盘中条）。

        `sent` / `sent_ma` = 用**同一套权重**把今日盘中计数折算成情绪温度：
          · `sent`    = 当日原始温度（今日分位 vs 历史最近 60 行，**不含今日自身**）；
          · `sent_ma` = 3 日均值（前 2 个已定型交易日各自的原始分位 + 今日）；
        只是把已有的日频读数往今天延一格，**不落盘**、不参与跨越统计。
        """
        now = datetime.now()
        today = now.strftime("%Y%m%d")
        hm = now.strftime("%H:%M")
        _in_sess = _in_trading_session(now)
        # 2026-11-17（owner 再报「实盘更新消失」）：**午休 11:35~12:55 也要给今日读数**。
        # 原来只放行 `_in_sess` 与收盘后 ⇒ 11:35 一到 📡 整行就从面板消失、12:55 才回来；
        # 午休恰好是 owner 白天看盘的时间。上午收盘的涨停/跌停数在午休期间是定型的
        # （下午还会变 ⇒ 仍算"今日盘中"，前端标「午休」），绝不能整行隐藏。
        _lunch = (now.weekday() < 5 and "11:35" < hm < "12:55")
        # 2026-11-16：收盘后（15:05~当晚）也算「今日读数」——同一接口这会儿给的是**已定型**
        # 的收盘数（实测 15:2x 仍返回 涨停32/跌停60/触板48）。原来 15:05 一到就 available:False，
        # 面板整天退回上一交易日，直到次日 14:30 才有当天行（owner 说的"尾盘不更新"就是这个）。
        _after_close = (now.weekday() < 5 and hm > "15:05")
        if not (_in_sess or _lunch or _after_close):
            return _clean({"available": False, "intraday": False})
        mem = self._SENT_LIVE_MEM
        # 2026-11-22 P0-5（二次修正）：盘中 60 → 75 —— TTL 与前端 60s 轮询**等长**即相位对齐，
        # 每拍都穿透缓存打网络（同 `_INDICES_TTL` 错位论证）。注意前端是「完成后才排下一次」，
        # 到达时缓存年龄恒 >60s ⇒ TTL≤60 时每拍必穿透（首版 55s 无效，守卫批次实测指出）；
        # TTL 75s ⇒ 隔拍命中内存热缓存、读数最多陈旧 ~75s，网络减半。
        _ttl = 75 if _in_sess else 600          # 午休/收盘后数字不再变 ⇒ 少打网络
        fresh = (mem.get("date") == today and mem.get("ts")
                 and (now - mem.get("ts")).total_seconds() < _ttl)
        if not fresh:
            try:
                val = _limit_counts_from_ths(now.strftime("%Y-%m-%d"))
            except Exception:
                val = None
            if val:
                self._SENT_LIVE_MEM = {"ts": now, "date": today, "val": val}
            elif mem.get("date") == today:
                # 2026-11-25 owner 报「运行一段时间后整条消失」：THS 涨停池偶发返空/超时，
                # 原来会把 val=None **缓存 75s** ⇒ 面板读数连消失 1~2 拍。
                # 现在失败**不写缓存**（下一拍立即重试），并沿用今天最后一次成功值。
                val = mem.get("val")
        else:
            val = mem.get("val")
        # —— 先把今日涨跌家数取出来（后面既做可用性兜底，也作为宽度口径下发）——
        _up = _dn = _fl = None
        _bts = _bsrc = None
        try:
            _hs = self.load_mw_head_stats() or {}
            _up, _dn, _fl = _hs.get("up"), _hs.get("down"), _hs.get("flat")
            _bts, _bsrc = _hs.get("ts"), _hs.get("src")
            if _up is None and Api._BREADTH_LAST.get("up") is not None:
                # 冷启动/瞬时失败 ⇒ 用最后一次成功值兜底（绝不显示 —）
                _up = Api._BREADTH_LAST.get("up")
                _dn = Api._BREADTH_LAST.get("down")
                _fl = Api._BREADTH_LAST.get("flat")
                _bts, _bsrc = Api._BREADTH_LAST.get("ts"), Api._BREADTH_LAST.get("src")
        except Exception:
            _swallow("gui.load_sentiment_live.breadth")
        if not val and _up is None:
            return _clean({"available": False, "intraday": bool(_in_sess or _lunch),
                           "date": now.strftime("%Y-%m-%d")})
        _val = val or {}
        out = {"available": True, "intraday": bool(_in_sess or _lunch),
               "paused": bool(_lunch),          # 午休：数字停在上午收盘，前端据此换标签
               "date": now.strftime("%Y-%m-%d"),
               "zt": _val.get("zt"), "dt": _val.get("dt"),
               "touch": _val.get("touch"), "zb_rate": _val.get("zb_rate"),
               "ths_missing": val is None,
               "fetched_at": now.strftime("%H:%M:%S")}
        # 今日家数已在上面取好（`load_mw_head_stats` SWR：只读内存 + 踢后台刷新，零网络）
        out["up"], out["dn"], out["flat"] = _up, _dn, _fl
        out["breadth_ts"], out["breadth_src"] = _bts, _bsrc
        out.update(self._sent_today_parts(_val, today=out["date"]))
        return _clean(out)

    def _sent_today_parts(self, val, today=None):
        """今日盘中计数 → 情绪温度（`sent` / `sent_ma` / `zone` / `zone_days`）。

        历史行取 `load_market_sentiment(1200)`（300s 内存缓存、零网络），算法与日频
        **逐项同口径**（`_sent_roll_pct` 同一实现）：
          · 今日分位：与历史**最后 60 行**比，且**不含今日自身**（未定型值不给自己打分）；
          · 3 日均值：前 2 个已定型交易日的分位 + 今日分位（不足 2 个 → None）。
        任何一步缺数据 → 对应字段给 None，前端退回"只有计数"的盘中条。

        ⚠️ **今日已在日频序列里**（14:30 尾盘快照落盘之后）⇒ 直接回定型值，不再自己折算：
        否则会出现「大数字 46.2（定型）/ 📡 行 32.4（折算）」这种自相矛盾的两套数。
        """
        empty = {"sent": None, "sent_ma": None, "zone": None, "zone_days": None,
                 "parts": {"touch": None, "zb": None, "dt": None}}
        try:
            rows = (self.load_market_sentiment(1200) or {}).get("series") or []
        except Exception:
            rows = []
        if len(rows) < 20:
            return empty
        _d = str(today or "")[:10]
        if _d and str(rows[-1].get("date") or "")[:10] == _d:
            v = rows[-1].get("sent_ma")
            if v is None:
                return empty
            zone = 0 if v < 40 else (1 if v < 60 else 2)
            days = 0
            for r in reversed(rows):
                x = r.get("sent_ma")
                if x is None:
                    continue
                z = 0 if x < 40 else (1 if x < 60 else 2)
                if z != zone:
                    break
                days += 1
            return {"sent": rows[-1].get("sent"), "sent_ma": v, "zone": zone,
                    "zone_days": days, "parts": {"touch": None, "zb": None, "dt": None}}
        t_v = [r.get("touch") for r in rows]
        z_v = [r.get("zb_rate") for r in rows]
        d_v = [r.get("dt") for r in rows]
        p_t = _sent_pct_of(t_v[-60:], val.get("touch"))
        p_z = _sent_pct_of(z_v[-60:], val.get("zb_rate"))
        p_d = _sent_pct_of(d_v[-60:], val.get("dt"))

        def _ma_sent(last_n, today):
            # 今日分位拿不到 ⇒ 整格不给（否则会出一条"没有今日"却顶在今日头上的均值）
            if today is None:
                return None
            seg = [x for x in (list(last_n or [])[-(_SENT_SMOOTH_N - 1):] + [today])
                   if x is not None]
            return round(sum(seg) / len(seg), 4) if len(seg) >= max(2, _SENT_SMOOTH_N - 1) else None

        mt = _ma_sent(_sent_roll_pct(t_v), p_t)
        mz = _ma_sent(_sent_roll_pct(z_v), p_z)
        md = _ma_sent(_sent_roll_pct(d_v), p_d)

        out = dict(empty)
        out["parts"] = {"touch": mt, "zb": mz, "dt": md}
        if None not in (p_t, p_z, p_d):
            out["sent"] = round(100.0 * (0.5 * p_t + 0.3 * (1.0 - p_z)
                                         + 0.2 * (1.0 - p_d)), 1)
        if None not in (mt, mz, md):
            out["sent_ma"] = round(100.0 * (0.5 * mt + 0.3 * (1.0 - mz)
                                            + 0.2 * (1.0 - md)), 1)
            out["zone"] = 0 if out["sent_ma"] < 40 else (1 if out["sent_ma"] < 60 else 2)
            # 已连续几天在这个区：今天的值先顶上这一格，再从尾往前数历史同区行
            out["zone_days"] = 1
            for r in reversed(rows):
                v = r.get("sent_ma")
                if v is None:
                    continue
                z = 0 if v < 40 else (1 if v < 60 else 2)
                if z != out["zone"]:
                    break
                out["zone_days"] += 1
        return out

    @staticmethod
    def _sent_swings(vals, dates, thr=8.0):
        """情绪温度的**峰谷摆段**（2026-11-27 owner：「竖线要从极高点到极低点、再极低点到极高点，
        天数标在竖线中间」）。

        用简单 zigzag 找枢轴（回撤 ≥ thr 点才算转折，滤掉噪声）：
          · 极低点 → 极高点 = 上升段；极高点 → 极低点 = 下降段；
          · 每段返回 {from, to, days, y0, y1, dir}（y0=起点温度、y1=终点温度，
            days=两个枢轴之间的**交易日数**）。前端在 from 的 x 上画一条 y0↔y1 的竖线，
            并把 "N天" 标在竖线中点。
        """
        pts = []
        for i, v in enumerate(vals or []):
            if v is None:
                continue
            pts.append((i, float(v)))
        if len(pts) < 3:
            return []
        piv = []          # [(idx, value, 'H'|'L')]
        direction = 0     # 1=上行, -1=下行
        ext_i, ext_v = pts[0]
        for i, v in pts[1:]:
            if direction >= 0:
                if v >= ext_v:
                    ext_i, ext_v = i, v
                elif ext_v - v >= thr:
                    piv.append((ext_i, ext_v, "H"))
                    direction, ext_i, ext_v = -1, i, v
            if direction <= 0:
                if v <= ext_v:
                    ext_i, ext_v = i, v
                elif v - ext_v >= thr:
                    piv.append((ext_i, ext_v, "L"))
                    direction, ext_i, ext_v = 1, i, v
        piv.append((ext_i, ext_v, "H" if direction >= 0 else "L"))
        out = []
        for a, b in zip(piv, piv[1:]):
            out.append({
                "from": str(dates[a[0]]), "to": str(dates[b[0]]),
                "days": int(b[0] - a[0]),
                "y0": round(a[1], 1), "y1": round(b[1], 1),
                "dir": "up" if b[1] > a[1] else "down",
            })
        return out

    @staticmethod
    def _sent_cycles(vals, dates):
        """情绪周期（2026-11-27 owner：「用竖线把周期标出来」）。

        口径：**进入强势区(≥60) 为起点，首次跌出强势区(<60) 为终点**；
        尚未跌出的最后一个周期 `end=None`（前端只画起点竖线）。返回
        [{start, end|None, days}]（days = 所在交易日数，同序列下标差）。
        None（滚动窗不足）跳过、不打断状态。
        """
        out, cur, cur_i = [], None, None
        for j, v in enumerate(vals or []):
            if v is None:
                continue
            in_strong = v >= 60
            if cur is None and in_strong:
                cur, cur_i = str(dates[j]), j
            elif cur is not None and not in_strong:
                out.append({"start": cur, "end": str(dates[j]), "days": j - cur_i})
                cur, cur_i = None, None
        if cur is not None:
            out.append({"start": cur, "end": None, "days": len(vals) - 1 - cur_i})
        return out

    @staticmethod
    def _sent_transitions(vals, dates):
        """情绪温度「弱势区(<40) → 强势区(≥60)」的跨越 → [{from, to, days}]。

        口径：`from` = **最后一天还在弱势区**，`to` = **之后首次进入强势区**，
        `days` = 两者的**交易日数**（同一 `vals/dates` 序列里的下标差）。
        中途若回到弱势区就重新计时（只认单程）；一次跨越只记一次。
        `vals` 里的 None（滚动窗不足）跳过，不打破当前状态。

        为什么不是"从整个弱势段第一天算"：那段常与上一轮跨越重叠，
        会把"弱势已经持续多久"和"这次冲出去花了多久"混成一个数。
        """
        out, weak = [], None
        for j, v in enumerate(vals or []):
            if v is None:
                continue
            if v < 40:
                weak = j
            elif v >= 60 and weak is not None:
                out.append({"from": dates[weak], "to": dates[j], "days": j - weak})
                weak = None
        return out

    @staticmethod
    def _ma365_payload(rec, days, stale=False):
        series = (rec.get("series") or [])[-days:]
        series20 = (rec.get("series20") or [])[-days:]
        cov = rec.get("coverage") or {}
        last = series[-1] if series else {}
        return {"available": True, "stale": bool(stale), "days": days,
                "step": (2 if days > 260 else 1),
                "latest_date": rec.get("latest_date") or last.get("date"),
                "computed_at": rec.get("computed_at"), "series": series,
                "coverage": cov, "last": last,
                "series20": series20, "last20": series20[-1] if series20 else {},
                "ma20_warming": not series20}

    @staticmethod
    def _ma20_hist_series(start, end=None):
        """「站上20日线占比」历史档：从本地计算结果按 `[start, end]` 收边（内存优先、磁盘兜底）。

        与 MA365 的历史档不同，这里**不需要** GM 补算 —— MA20 只要 20 根回看，本地 800 根
        日线缓存足以覆盖 2024-09 至今。`end` 传 365 档的 latest_date，让两张图右端对齐。
        """
        rec = None
        with _MA365_LOCK:
            mem = dict(_MA365_MEM)
        if (mem.get("val") or {}).get("series20"):
            rec = mem["val"]
        if not rec:                      # 内存没有/是旧口径 ⇒ 退回磁盘
            try:
                _disk = json.loads(_MA365_CACHE_FP.read_text(encoding="utf-8"))
                rec = (_disk if _disk.get("series20") else None)
            except Exception:
                rec = None
        start = str(start or "")
        end = str(end or "")
        out = []
        for x in ((rec or {}).get("series20") or []):
            d = str(x.get("date") or "")
            if not d or (start and d < start) or (end and d > end):
                continue
            out.append(x)
        return out

    def _kick_ma365_breadth(self):
        """后台算一次年限宽度（单飞）。仅后台线程跑；失败静默。"""
        with _MA365_LOCK:
            if _MA365_STATE.get("running"):
                return
            _MA365_STATE.update({"running": True, "done": 0, "total": 0,
                                 "started": _time_mod.time()})

        def _bg():
            try:
                val = _compute_ma365_breadth(_MA365_MAX_DAYS)
                with _MA365_LOCK:
                    _MA365_MEM.update({"ts": _time_mod.time(), "val": val})
            except Exception:
                _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
            finally:
                with _MA365_LOCK:
                    _MA365_STATE["running"] = False
        _th.Thread(target=_bg, daemon=True, name="ma365-breadth").start()

    def ping(self):
        """**投递层探针**（2026-10-10）：什么都不做，立即返回。

        用途：前端每 2s 调一次并量往返。这个端点本征耗时 ~0，所以量到的任何延迟都是
        **纯投递开销**（pywebview 排队 + UI 线程 Invoke + evaluate_js 的 semaphore + JS 主线程阻塞）。
        背景：`load_console` 进程内本征 4ms，生产日志却记 23202ms ⇒ 慢的绝大部分不在后端计算。
        这个探针把"后端慢"与"投递慢"彻底分开。
        """
        return {"t": _time_mod.time()}

    def report_client_diag(self, kind, value, note="", tab="", rid=""):
        """前端上报的**客户端侧**诊断（2026-10-10）→ `t_io/logs/gui_client_diag.jsonl`。

        kind: "jsblock"（JS 主线程阻塞 ms）| "ping"（空端点往返 ms）| "api_timeout" 等
        value: 毫秒数
        2026-11-23（P2-3）：改 JSONL（每行一个 JSON），加 tab（哪个页面）+ rid（哪次调用链），
        与 gui_slow_calls.jsonl 同构（ts/tab/ms/rid 键对齐）⇒ 归因从"什么慢"到"在哪、哪次链上慢"。
        tab/rid 为可选尾参——旧前端（未刷新页面）按 3 参调用照常工作。失败静默。
        """
        try:
            log_fp = BASE / "t_io" / "logs" / "gui_client_diag.jsonl"
            log_fp.parent.mkdir(parents=True, exist_ok=True)
            _cap_log(log_fp)
            rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                   "tab": str(tab)[:24], "kind": str(kind)[:16],
                   "ms": round(float(value), 1), "note": str(note)[:80],
                   "rid": str(rid)[:24]}
            with open(log_fp, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            _swallow("gui.report_client_diag")
        return {"ok": True}

    def dump_threads(self, tag=""):
        """**按需落线程栈**（2026-10-10）：前端测到投递层极慢时自动调它。

        为什么需要：看门狗（`_stargui_freeze_watchdog`）只在**心跳停 >12s** 时才落栈，而 2s 的
        `load_console` 一直在续心跳 ⇒ 即使每次调用 20s 也触发不了。这里由前端主动触发，
        把"投递层慢时 Python 侧卡在哪一帧"抓下来。失败静默。
        """
        try:
            import faulthandler
            log_fp = BASE / "t_io" / "logs" / "gui_thread_dumps.log"
            log_fp.parent.mkdir(parents=True, exist_ok=True)
            _cap_log(log_fp)
            with open(log_fp, "a", encoding="utf-8") as f:
                f.write(f"\n===== 按需线程栈 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                        f" tag={str(tag)[:60]} 活线程={_th.active_count()} =====\n")
                faulthandler.dump_traceback(file=f, all_threads=True)
        except Exception:
            _swallow("gui.dump_threads")  # 原裸 pass：计数化（P1-6），行为等价
        return {"ok": True}

    def report_slow_call(self, name, ms, tab="", rid=""):
        """前端上报的慢 js_api 调用（>=800ms）→ 追加到 `t_io/logs/gui_slow_calls.jsonl`。
        2026-10-07：GUI 无自身日志，卡死只能靠外部探测；这里给"卡在哪"留痕。失败静默。
        2026-11-23（P2-3）：改 JSONL，加 tab + rid（与 gui_client_diag.jsonl 键对齐，
        同 rid 的超时/jsblock/慢调用可串链归因）。tab/rid 可选——旧前端 2 参调用照常。"""
        try:
            log_fp = BASE / "t_io" / "logs" / "gui_slow_calls.jsonl"
            log_fp.parent.mkdir(parents=True, exist_ok=True)
            _cap_log(log_fp)
            rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                   "tab": str(tab)[:24], "name": str(name)[:40],
                   "ms": round(float(ms)), "rid": str(rid)[:24]}
            with open(log_fp, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            _swallow("gui.report_slow_call")
        return {"ok": True}

    def report_chart_event(self, event, detail=""):
        """前端 K 线缩放/重绘事件 → `t_io/logs/chart_zoom.log`（每行一条 JSON）。

        2026-10-20：日线缩放"约 1 分钟后失效"反复复现，前端状态是黑盒 ⇒ 加专用事件流，
        用来对齐「render / dataZoom 事件 / 缩放按钮 / 周期切换 / 20s 轮询」的时序。
        纯诊断，失败静默，不参与任何判定。
        """
        try:
            fp = BASE / "t_io" / "logs" / "chart_zoom.log"
            fp.parent.mkdir(parents=True, exist_ok=True)
            _cap_log(fp)
            rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                   "event": str(event)[:60], "detail": str(detail)[:600]}
            with open(fp, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            _swallow("gui.report_chart_event")  # 原裸 pass：计数化（P1-6），行为等价
        return {"ok": True}

    def load_indices(self):
        """指数状态板。三段式（2026-10-10）：内存热 → 当日磁盘快照(stale) → 踢单飞刷新+短等。

        原先走 `_bounded(2.5s)`：冷启动必超时返回 {"indices":[],"error":"指数板取数超时"} ⇒
        **首屏空白**，而被丢弃的 worker 还在后台跑完整慢路径。现在慢路径在单飞线程里必然跑完。
        快照**仅当日可用**：指数板本就只在 `isToday` 展示（web/app.js:215），隔夜价当实时是误读。
        """
        now = _time_mod.time()
        hit = Api._indices_cache.get("payload")
        if hit and (now - hit[0]) < self._INDICES_TTL:
            return hit[1]                                      # 1) 内存热
        _, ev = _kick_overview_refresh("indices", self._load_indices_impl)
        snap = _snapshot_read("indices")
        if snap and _is_today(snap):
            return _stale_wrap(snap)                           # 2) 当日快照 + stale
        if ev.wait(0.8):                                       # 3) 首次运行：短等真实值
            hit = Api._indices_cache.get("payload")
            if hit:
                return hit[1]
        return {"ts": None, "indices": [], "regime": None, "error": "指数板取数中"}

    def _load_indices_impl(self):
        """拉指数板实时行情 + 大盘 regime。返回 {ts, indices:[{symbol,name,price,change,change_pct,source}], ...}

        指数列表来自 core.board_index.GUI_INDEX_BOARD（**单一真源**，7 项）。
        实时源：**GM 主源** —— get_provider().index_snapshot()（内部 gm.api.current，指数符号经
        _gm_index_symbol 正确编码）；GM 不可用时 facade 内建降级腾讯 index_auction。
        返回的 source 字段标明本条实际来自 "gm" 还是 "tencent"。
        平均股价（source="em"）非交易所指数、掘金无此标的 → 单列走东财 push2delay。
        """
        out = {"ts": None, "indices": [], "regime": None, "days_in_regime": None}
        try:
            import os as _os
            import urllib.request as _ur
            for _k in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                       "ALL_PROXY", "all_proxy"]:
                _os.environ.pop(_k, None)
            _os.environ["NO_PROXY"] = "*"

            from core.board_index import gui_board
            board = gui_board()

            # 真指数：GM 主源（facade 内建腾讯兜底）
            gm_items = [i for i in board if i.get("source") == "gm"]
            snaps = {}
            if gm_items:
                try:
                    from core.market_data import get_provider
                    snaps = get_provider().index_snapshot([i["symbol"] for i in gm_items]) or {}
                except Exception:
                    snaps = {}

            for i in board:
                sym, name, src = i["symbol"], i["name"], i.get("source")
                if src == "gm":
                    d = snaps.get(sym) or {}
                    price = d.get("price")
                    if not price:
                        # 取不到也占位：卡片置灰显示原因，不静默消失（否则用户不知道为什么少一个）
                        out["indices"].append({"symbol": sym, "name": name,
                                               "error": "掘金与腾讯均取不到", "source": "gm"})
                        continue
                    out["indices"].append({
                        "symbol": sym, "name": name, "price": price,
                        "change": (round(d["change"], 3) if d.get("change") is not None else None),
                        "change_pct": (round(d["change_pct"], 2)
                                       if d.get("change_pct") is not None else None),
                        "source": d.get("source") or "gm",
                    })
                elif src == "csindex":
                    # 中证指数公司官网（2026-12-06 owner：「还是少了中证2000」）：
                    # 932000 这类 CSI 发布的指数腾讯/新浪都没有行情，改走官网 oneday 接口。
                    price, pre_close, c_asof, c_pct = self._csindex_last(i.get("cs_index"))
                    if not price:
                        out["indices"].append({"symbol": sym, "name": name,
                                               "error": "中证指数官网取不到", "source": "csindex"})
                        continue
                    chg = (price - pre_close) if pre_close else None
                    out["indices"].append({
                        "symbol": sym, "name": name, "price": price,
                        "change": round(chg, 3) if chg is not None else None,
                        "change_pct": (round(c_pct, 2) if c_pct is not None
                                       else (round(chg / pre_close * 100.0, 2)
                                             if (chg is not None and pre_close) else None)),
                        "source": "csindex",
                        "asof": c_asof,
                        "stale": bool(c_asof) and str(c_asof) != datetime.now().strftime("%Y-%m-%d"),
                    })
                elif src == "em":
                    # 东财特殊条目（A股平均股价等）：非交易所指数，掘金无此标的。
                    # 2026-10-26 owner：「平均股价请使用通达信进行读取修复」——东财 push2delay
                    # 间歇风控时卡片长期是「—」；而通达信本地 vipdoc 就有 880003（平均股价）。
                    # 顺序：通达信本地 → 东财 → 置灰。
                    secid = str(sym)[2:] if str(sym).startswith("em") else str(sym)
                    price = pre_close = esrc = e_asof = None
                    _tcode = i.get("tdx")
                    if _tcode:
                        price, pre_close, e_asof = self._tdx_index_last(_tcode)
                        if price:
                            esrc = "tdx"
                    if not price:
                        price, pre_close, esrc = self._em_last_price_bounded(secid)
                        e_asof = None
                    if not price:
                        out["indices"].append({"symbol": sym, "name": name,
                                               "error": "通达信本地/东财均取不到", "source": "em"})
                        continue
                    chg = (price - pre_close) if pre_close else None
                    out["indices"].append({
                        "symbol": sym, "name": name, "price": price,
                        "change": round(chg, 3) if chg is not None else None,
                        "change_pct": (round(chg / pre_close * 100.0, 2)
                                       if (chg is not None and pre_close) else None),
                        "source": esrc,
                        # 通达信本地数据的**日期**（它只在客户端下载后才更新）⇒ 前端要能看出
                        # 这一格是不是滞后一天，而不是把昨天的收盘当实时价。
                        "asof": e_asof,
                        "stale": bool(e_asof) and str(e_asof) != datetime.now().strftime("%Y-%m-%d"),
                    })
            out["ts"] = datetime.now().strftime("%H:%M:%S")
        except Exception:
            _swallow("gui._load_indices_impl")  # 原裸 pass：计数化（P1-6），行为等价
        # 大盘 regime 状态
        try:
            state = _load_json(IDX_REGIME / "state.json", {})
            out["regime"] = state.get("last_regime")
            out["days_in_regime"] = state.get("days_in_regime")
        except Exception:
            _swallow("gui._load_indices_impl")  # 原裸 pass：计数化（P1-6），行为等价
        clean = _clean(out)
        # 写内存 TTL + 落盘快照（2026-10-10）。**只在确实拿到行情时**落盘——空/占位不写，
        # 否则冷启动会把"空指数板"固化成快照，下次开面板秒显一个假的空态（安全契约第 3 条）。
        real = [i for i in (clean.get("indices") or []) if i.get("price")]
        if real:
            Api._indices_cache["payload"] = (_time_mod.time(), clean)
            _snapshot_write("indices", clean)
        return clean

    # ---------- 通达信本地指数报价（平均股价等；2026-10-26） ----------
    # `TDX_HOME` 与 `scripts/import_tdx_all.py` 同一个约定（默认 C:\new_tdx）。
    _TDX_VIPDOC = Path(os.environ.get("TDX_HOME") or r"C:\new_tdx") / "vipdoc"

    def _tdx_day_path(self, code: str):
        """通达信 `.day` 路径（按代码段判市场）。找不到返回 None。

        880xxx/999xxx 是通达信的**板块/指数**段（880003 = 平均股价、999999 = 上证指数），
        都在 sh 下；沪市个股 6 开头、深市 0/3 开头、北交所 4/8/920 开头。
        """
        code = str(code)
        if code.startswith(("88", "99")):
            mk = "sh"
        elif code.startswith(("60", "68", "56", "51", "58")):
            mk = "sh"
        elif code.startswith(("43", "83", "87", "92", "920")):
            mk = "bj"
        elif code.startswith(("39", "15", "16", "00", "30", "12")):
            mk = "sz"
        else:
            mk = "sh"
        fp = self._TDX_VIPDOC / mk / "lday" / f"{mk}{code}.day"
        return fp if fp.exists() else None

    def _tdx_index_rows(self, symbol: str, limit: int = 900):
        """GUI 指数板 symbol（如 `em47.800005`）→ 通达信本地日线 rows。

        ⚠️ 通达信 volume 是**股**、amount 是**元**；本仓图表口径 volume 用**手**
        （与 `save_daily_cache` 一致）⇒ volume ÷100。带上 amount，免得下游再用
        「典型价 × 量 × 100」去估（对 880003 这种合成指数没意义）。
        """
        try:
            from core.board_index import tdx_code_for
            code = tdx_code_for(symbol)
            if not code:
                return []
            fp = self._tdx_day_path(code)
            if fp is None:
                return []
            import struct
            raw = fp.read_bytes()
            n = len(raw) // 32
            rows = []
            for i in range(max(0, n - limit), n):
                d, o, h, l, c, amt, vol, _ = struct.unpack("<IIIIIfII", raw[i * 32:(i + 1) * 32])
                ds = str(d)
                if len(ds) != 8:
                    continue
                rows.append({"date": f"{ds[:4]}-{ds[4:6]}-{ds[6:]}",
                             "open": o / 100.0, "close": c / 100.0,
                             "high": h / 100.0, "low": l / 100.0,
                             "volume": vol / 100.0, "amount": float(amt)})
            return rows
        except Exception:
            return []

    def _tdx_min_df(self, symbol: str, minutes: int = 5, day=None):
        """通达信本地分钟线 → DataFrame；没有就返回 None。

        2026-10-26 owner：「5 分钟离现在太远会读不到，我用通达信下载到了 2015 年」。
        实测本机：`vipdoc/*/fzline`（5 分钟 .lc5）**是空目录**，但 `minline`（1 分钟 .lc1）
        有 1.2 万个文件、每个约 3 个月（2026-07 起）—— 所以这里**先用 .lc5，没有就从 .lc1 合成**。

        `day`（YYYY-MM-DD）：只取那一天。分钟文件是**按日期排序**的，这里二分定位后只读当天
        那几百条，不再把整个文件（深历史可达几十 MB）全解析一遍。

        记录格式 32 字节 `<HHfffffII>`：
            date  = (year-2004)*2048 + month*100 + day
            minute= 当日第几分钟（570 = 09:30）
            o/h/l/c float，amount float（元），volume uint32（**股**）⇒ 本仓口径 ÷100 转**手**
        """
        try:
            code = str(symbol)
            try:
                from core.board_index import tdx_code_for
                code = tdx_code_for(symbol) or code
            except Exception:
                _swallow("gui._tdx_min_df")  # 原裸 pass：计数化（P1-6），行为等价
            code = code.split("_")[0]
            import struct
            import pandas as pd
            fp_day = self._tdx_day_path(code)
            if fp_day is None:
                return None
            base = fp_day.parent.parent            # vipdoc/{mk}
            mk = fp_day.name[:2]
            # 优先 5 分钟原生档；没有就从 1 分钟合成
            src, src_min = None, None
            if minutes >= 5:
                c5 = base / "fzline" / f"{mk}{code}.lc5"
                if c5.exists() and c5.stat().st_size >= 64:
                    src, src_min = c5, 5
            if src is None:
                c1 = base / "minline" / f"{mk}{code}.lc1"
                if c1.exists() and c1.stat().st_size >= 64:
                    src, src_min = c1, 1
            if src is None:
                return None

            raw = src.read_bytes()
            n = len(raw) // 32
            i0, i1 = 0, n
            if day:
                try:
                    _y, _m, _d = (int(x) for x in str(day)[:10].split("-"))
                    dk = (_y - 2004) * 2048 + _m * 100 + _d
                    # 二分：日期字段在记录头 2 字节，单调递增
                    lo, hi = 0, n
                    while lo < hi:
                        mid = (lo + hi) // 2
                        if struct.unpack_from("<H", raw, mid * 32)[0] < dk:
                            lo = mid + 1
                        else:
                            hi = mid
                    i0 = lo
                    lo, hi = i0, n
                    while lo < hi:
                        mid = (lo + hi) // 2
                        if struct.unpack_from("<H", raw, mid * 32)[0] <= dk:
                            lo = mid + 1
                        else:
                            hi = mid
                    i1 = lo
                except Exception:
                    i0, i1 = 0, n
            if i1 <= i0:
                return None

            recs = []
            for i in range(i0, i1):
                d, t, o, h, l, c, amt, vol, _ = struct.unpack("<HHfffffII", raw[i * 32:(i + 1) * 32])
                if d < 1:
                    continue
                y, md = divmod(d, 2048)
                mo, dy = divmod(md, 100)
                try:
                    ts = pd.Timestamp(year=2004 + y, month=mo, day=dy,
                                      hour=t // 60, minute=t % 60)
                except Exception:
                    continue
                recs.append({"time": ts, "open": o, "high": h, "low": l, "close": c,
                             "volume": vol / 100.0, "amount": float(amt)})
            if len(recs) < 2:
                return None
            df = pd.DataFrame(recs).sort_values("time").reset_index(drop=True)
            if minutes > src_min or (minutes >= 5 and src_min == 1):
                # 重采样：按**交易时段**切桶（上午 09:30 起、下午 13:00 起各自数），
                # 用桶起点做标签 ⇒ 与 A 股标准边界（10:30/11:30/14:00/15:00）一致。
                m_ = df["time"].dt.hour * 60 + df["time"].dt.minute

                def _bucket(t, _n=minutes):
                    t = int(t)
                    if t <= 690:
                        t = 570 if t <= 570 else min(t - 1, 689)
                        return 570 + ((t - 570) // _n) * _n
                    t = 780 if t <= 780 else min(t - 1, 899)
                    return 780 + ((t - 780) // _n) * _n

                _bs = m_.map(_bucket)
                _start = df["time"].dt.normalize() + pd.to_timedelta(_bs, unit="m")
                df = (df.assign(_s=_start)
                        .groupby("_s", as_index=False)
                        .agg(open=("open", "first"), high=("high", "max"),
                             low=("low", "min"), close=("close", "last"),
                             volume=("volume", "sum"), amount=("amount", "sum"))
                        .rename(columns={"_s": "time"}))
            return df
        except Exception:
            return None

    def _limit_price_guess(self, code: str, date: str) -> float:
        """市场快照缺失时按「昨收 × 涨跌停比例」推算涨停价（读本地日线缓存，零网络）。

        ⚠️ 缓存是**前复权**：若目标日前发生除权，推算值会有偏差；正常近期交易日没问题。
        """
        try:
            import math
            c = str(code).split("_")[0]
            d = json.loads((_DAILY_KLINE_DIR / f"{c}.json").read_text(encoding="utf-8"))
            rows = d.get("rows") or []
            d0 = str(date or "")[:10]
            prev = 0.0
            for r in rows:
                if str(r.get("date"))[:10] < d0:
                    prev = float(r.get("close") or 0)
                else:
                    break
            if not prev:
                return 0.0
            nm = _concept_names().get(c, "")
            return math.floor(prev * (1 + _limitup_ratio(c, nm)) * 100 + 0.5) / 100.0
        except Exception:
            return 0.0

    def _tdx_first_limit_time(self, code: str, day: str, limit_price: float):
        """通达信本地 **1 分钟线** → 当日「首次触及涨停价」的分钟 + 是否收盘封板。

        返回 ``(time_str, sealed, last_date)``：
          · time_str = "HH:MM"（1 分钟 K 的**结束时刻**标签，09:31 = 开盘第一分钟）；
          · sealed   = 收盘价是否仍在涨停价（True/False/None=无数据）；
          · last_date = 该票本地 1 分钟线**覆盖到的最后一天** —— 用来告诉用户
            "通达信数据只到 X，请先下载分钟线后重试"。

        ⚠️ 性能：**不整文件读**。`.lc1` 是日期单调的定长记录，先二分定位当天那段
        （~240 条 ≈ 7.7KB），再顺序扫，80 只票 <0.3s。整文件读 + pandas 要 ~0.2s/只，
        那样点一次"加入当日涨停"就得等十几秒。
        ⚠️ 本机实测（2026-11-03）`vipdoc/*/minline` 只到 **2026-10-14**，用户需要在
        通达信里「盘后数据下载 → 1 分钟线」更新后重算。
        """
        import struct
        fp_day = self._tdx_day_path(code)
        if fp_day is None:
            return "", None, ""
        mk = fp_day.name[:2]
        src = fp_day.parent.parent / "minline" / f"{mk}{str(code).split('_')[0]}.lc1"
        if not src.exists():
            return "", None, ""
        try:
            _y, _m, _d = (int(x) for x in str(day)[:10].split("-"))
            dk = (_y - 2004) * 2048 + _m * 100 + _d
        except Exception:
            return "", None, ""
        try:
            n = src.stat().st_size // 32
            if n < 1:
                return "", None, ""
            with open(src, "rb") as f:
                def _rec(i):
                    f.seek(i * 32)
                    return struct.unpack("<HHfffffII", f.read(32))
                # 覆盖范围：最后一条记录的日期（与请求日无关）
                _ld = _rec(n - 1)[0]
                _ly, _lmd = divmod(_ld, 2048)
                _lmo, _ldy = divmod(_lmd, 100)
                last_date = f"{2004 + _ly}-{_lmo:02d}-{_ldy:02d}" if _ld > 0 else ""
                lo, hi = 0, n
                while lo < hi:                      # 当天第一条
                    mid = (lo + hi) // 2
                    if _rec(mid)[0] < dk:
                        lo = mid + 1
                    else:
                        hi = mid
                i0 = lo
                lo, hi = i0, n
                while lo < hi:                      # 当天最后一条之后
                    mid = (lo + hi) // 2
                    if _rec(mid)[0] <= dk:
                        lo = mid + 1
                    else:
                        hi = mid
                i1 = lo
                if i1 <= i0:
                    return "", None, last_date      # 这一天不在本地数据里
                t_first, close_last = "", None
                tol = 0.005                          # 半分钱容差（价格是 float）
                for i in range(i0, i1):
                    _d, t, _o, h, _l, c, _a, _v, _x = _rec(i)
                    if not t_first and limit_price and h >= limit_price - tol:
                        t_first = f"{t // 60:02d}:{t % 60:02d}"
                    close_last = c
                sealed = None if close_last is None or not limit_price else \
                    bool(close_last >= limit_price - tol)
                return t_first, sealed, last_date
        except Exception:
            return "", None, ""

    def _tencent_limit_time(self, code: str, day: str, limit_price: float):
        """腾讯分钟线补算「首次触及涨停价」的时间（TDX 本地没覆盖该日时的兜底）。

        返回 ``(time, sealed, gran)``：gran = "1m" / "5m" / ""。
        覆盖（2026-11-03 实测）：m1 640 根 ≈ **最近 3 个交易日**；m5 640 根 ≈ **14 个交易日**。
        先试 m1（分钟精度），该日不在 m1 窗口再退 m5（5 分钟粒度）。
        结果进进程内缓存 `_TX_LIMIT_CACHE`（同一会话只请求一次）。
        """
        key = (str(code).split("_")[0], str(day or "")[:10])
        hit = _TX_LIMIT_CACHE.get(key)
        if hit is not None:
            return hit
        out = ("", None, "")
        try:
            from core.market_data.tencent_provider import minute_kline
        except Exception:
            return out
        for freq, gran in (("m1", "1m"), ("m5", "5m")):
            try:
                df = minute_kline(key[0], freq, 640)
            except Exception:
                continue
            if df is None or getattr(df, "empty", True):
                continue
            t, sealed = _limit_time_from_min_df(df, key[1], limit_price)
            if t:
                out = (t, sealed, gran)
                break
            # 该日不在这个频率的窗口里 ⇒ 换下一个（m1 只有最近 3 天）
        # 只缓存**成功**结果：网络抖动/该日为空的失败下次还会重试
        if out[0]:
            if len(_TX_LIMIT_CACHE) > 2000:
                _TX_LIMIT_CACHE.clear()
            _TX_LIMIT_CACHE[key] = out
        return out

    def _tdx_index_last(self, code: str):
        """通达信本地 `.day` 的最后两根 → (price, pre_close, asof)；读不到返回 (None, None, None)。

        为什么读 vipdoc 而不是 `t_io/tdx/tdx_daily.parquet`：那个 parquet 是
        `scripts/import_tdx_all.py` **手动导入的快照**（2026-10-26 时点是 10-23），
        而 vipdoc 下的 .day 由**通达信客户端自己更新** —— 用户打开一次通达信下载，
        这里就是最新的。两者都不新鲜时，`asof` 会让前端把"数据日"标出来，不冒充实时。

        `.day` 记录格式：32 字节/条，`<IIIIIfII` = 日期/开/高/低/收/成交额/成交量/保留，
        价格 ×100（880003 平均股价同理）。⚠️ 单位与个股一致，别再除一次。
        """
        import struct
        try:
            fp = self._tdx_day_path(code)
            if fp is None:
                return None, None, None
            n = fp.stat().st_size // 32
            if n < 2:
                return None, None, None
            with open(fp, "rb") as f:
                f.seek((n - 2) * 32)
                a = struct.unpack("<IIIIIfII", f.read(32))
                b = struct.unpack("<IIIIIfII", f.read(32))
            _d = str(b[0])
            if len(_d) != 8:
                return None, None, None
            return (round(b[4] / 100.0, 3), round(a[4] / 100.0, 3),
                    f"{_d[:4]}-{_d[4:6]}-{_d[6:]}")
        except Exception:
            return None, None, None

    # ---------- 东财特殊标的报价（平均股价等；2026-09-28） ----------
    def _em_last_price(self, secid: str):
        """东财标的实时价 → (price, pre_close, src)；取不到返回 (None, None, None)。

        push2delay/push2his 均有**间歇风控**（仓库既有注释：重试 8 次多数能成），
        故两条路都重试。全部失败时返回 None，由调用方决定是否跳过该卡片。
        退到 K 线时**只在能确定昨收时才给 pre_close**——宁可不显示涨跌幅，也不显示错的。
        """
        import os as _os
        import time as _t
        # 短缓存：本函数在 10s 轮询里被调，若东财持续风控，
        # 每次都跑「4 次实时重试 + 2×8 次 K 线重试」会把界面拖死。
        # 成功缓存 120s，**失败也缓存 60s**（负缓存）——否则东财一挂，每轮都白等几秒。
        # 代价只是 平均股价 最多滞后 2 分钟（情绪展示指标，不影响交易）。
        _cache = Api._em_cache
        _hit = _cache.get(secid)
        if _hit:
            _ttl = 120 if _hit[1] else 60
            if (_t.time() - _hit[0]) < _ttl:
                return _hit[1], _hit[2], _hit[3]
        for _k in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                   "ALL_PROXY", "all_proxy"]:
            _os.environ.pop(_k, None)
        _os.environ["NO_PROXY"] = "*"
        # 2026-11-22 P1-6：收编进 `core.market_data.http_pool` 共享 keep-alive 会话
        # （raw http.client 天然不走环境代理，与上面清代理语义一致；原来每次新建 TLS ≈290ms）。
        from core.market_data.http_pool import pooled_get
        # 1) 实时（带重试）——2026-10-07：重试 4→2、超时 5→3s（东财风控时原设置首拉要 ~14s，冻界面）
        for _ in range(2):
            try:
                ed = (json.loads(pooled_get(
                    "push2delay.eastmoney.com",
                    f"/api/qt/stock/get?secid={secid}&fields=f43,f44,f45,f57,f58",
                    3, {"User-Agent": "Mozilla/5.0",
                        "Referer": "https://quote.eastmoney.com/"},
                    encoding="utf-8", errors="ignore")).get("data") or {})
                px, pc = (ed.get("f43") or 0) / 100.0, (ed.get("f44") or 0) / 100.0
                if px and pc:
                    _cache[secid] = (_t.time(), px, pc, "em")
                    return px, pc, "em"
            except Exception:
                _t.sleep(0.4)
        # 2) 退到 K 线（analysis.index_divergence._em_bars 自带 8 次重试）
        try:
            from analysis.index_divergence import _em_bars
            bars = _em_bars("em" + str(secid), "30min")
            if bars is not None and not bars.empty:
                px = float(bars["close"].iloc[-1])
                pc = None
                daily = _em_bars("em" + str(secid), "日线")
                today = datetime.now().strftime("%Y-%m-%d")
                if daily is not None and not daily.empty and len(daily) >= 2:
                    # 仅当日线最新一根是今天时，才能确定昨收 = 倒数第二根
                    # （不引 pandas：gui 只在函数内局部 import pd）
                    if str(daily["time"].iloc[-1])[:10] == today:
                        pc = float(daily["close"].iloc[-2])
                if pc:
                    _cache[secid] = (_t.time(), px, pc, "em-kline")
                return px, pc, "em-kline"
        except Exception:
            _swallow("gui._em_last_price")  # 原裸 pass：计数化（P1-6），行为等价
        _cache[secid] = (_t.time(), None, None, None)      # 负缓存，见函数开头注释
        return None, None, None

    # ---------- 中证指数公司官网报价（中证2000 等 CSI 指数；2026-12-06） ----------
    # 932000（中证2000）腾讯/新浪都没有行情；中证官网 oneday 接口给「最新交易日」的
    # intraDayHeader：current/closePre/changePct/tradeDate（收盘后为全日值）。
    # ⚠️ 只允许在**后台单飞线程**（_load_indices_impl）里调用 —— js_api 线程零网络（铁律②）。
    # 中证官网偶发读超时（实测 8s 超时一次、随即成功）⇒ 60s 进程内缓存 + 失败回旧值，
    # 宁可显示上一分钟的值并标 stale，也不要把卡片打成「取不到」。
    _csindex_cache = {}     # code -> (ts, price, pre_close, asof, pct)

    def _csindex_last(self, index_code):
        """中证官网 → (price, pre_close, asof_date, change_pct)；失败回旧值/None 四元组。"""
        if not index_code:
            return None, None, None, None
        key = str(index_code)
        hit = Api._csindex_cache.get(key)
        if hit and (_time_mod.time() - hit[0]) < 60.0:
            return hit[1], hit[2], hit[3], hit[4]
        last = hit[1:] if hit else (None, None, None, None)
        for attempt in range(2):
            try:
                from core.market_data.http_pool import pooled_get
                path = "/csindex-home/perf/index-perf-oneday?indexCode=" + key
                txt = pooled_get("www.csindex.com.cn", path, 10.0,
                                 {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0",
                                  "Referer": "https://www.csindex.com.cn/"}, encoding="utf-8")
                h = ((json.loads(txt) or {}).get("data") or {}).get("intraDayHeader") or {}

                def _f(k):
                    try:
                        return float(h.get(k))
                    except Exception:
                        return None

                price, pre = _f("current"), _f("closePre")
                if price:
                    pct = _f("changePct")
                    asof = str(h.get("tradeDate") or "") or None
                    Api._csindex_cache[key] = (_time_mod.time(), price, pre, asof, pct)
                    return price, pre, asof, pct
            except Exception:
                _swallow("gui._csindex_last")
        return last

    def _em_last_price_bounded(self, secid, timeout=1.0):
        """`_em_last_price` 的**非阻塞**取用（2026-10-10 改造，原为带硬超时的抛弃池）。

        原实现每次调用新建一个 `max_workers=1` 池并 `shutdown(wait=False)`——冷启动时指数板里
        每个东财条目（平均股价等）都起一个抛弃池，池里的 worker 跑完「2×重试 + 8 次 K 线兜底」
        的结果**被丢弃**，只是白烧时间和线程。
        现在：命中 `Api._em_cache`（成功 120s / 失败负缓存 60s）就直接返回；未命中则**单飞**踢一个
        后台线程去补，本次先返回占位——下一轮 10s 轮询即命中缓存。慢路径一个字节都不浪费。
        """
        c = str(secid)
        hit = Api._em_cache.get(c)
        if hit:
            ttl = 120 if hit[1] else 60
            if (_time_mod.time() - hit[0]) < ttl:
                return hit[1], hit[2], hit[3]
        _kick_overview_refresh(f"em_price_{c}", lambda: self._em_last_price(c))
        return None, None, None

    # ---------- 指数背离（2026-09-28） ----------
    _div_cache = {}          # {"t": ts, "v": res}——见 load_index_divergence 的 TTL 说明
    _DIV_TTL = 180           # 秒

    def load_index_divergence(self):
        """指数板各指数 30min/60min/日线的顶/底背离（**观察提示，非交易信号**）。

        检测核复用 analysis.divergence；证据分级与免责说明随每条返回。
        同一事件按 key 去重（前端与飞书共用同一 key）。

        ⚠️ **必须带 TTL 缓存**：一次检测要打 12+ 次 GM 调用（7 指数 × 分时/日线），
        而前端把它挂在 **10s** 的实时轮询上。无缓存时若 GM 变慢，每轮都要等十几秒，
        请求堆积会把 pywebview 拖到窗口释放（2026-09-28 实测：GM 超时期间日志出现
        `index_minute ... 超时>12s` + `[pywebview] Error` + ObjectDisposedException）。
        背离是低频事件，180s 粒度足够（后端 main.py 的推送钩子本身也是 300s 节奏）。
        """
        import time as _t
        now = _t.time()
        hit = Api._div_cache
        if hit.get("v") is not None and (now - hit.get("t", 0)) < Api._DIV_TTL:
            return hit["v"]
        # 2026-10-07 SWR：冷/过期时**后台算 + 立即返回**（旧值或 warming），不再在主线程等 ~6s
        # （一次检测 12+ 次 GM 调用）。前端挂在 60s 的 loadAndRender 上 ⇒ 后台算完下一轮即出。
        if not getattr(self, "_div_running", False):
            self._div_running = True

            def _bg():
                try:
                    from analysis.index_divergence import detect_index_divergence
                    res = _clean(detect_index_divergence())
                except Exception as e:
                    res = _clean({"alerts": [], "watching": [], "health": {},
                                  "error": f"{type(e).__name__}: {str(e)[:160]}"})
                Api._div_cache = {"t": _t.time(), "v": res}
                self._div_running = False
            _th.Thread(target=_bg, daemon=True).start()
        if hit.get("v") is not None:
            return hit["v"]
        return _clean({"alerts": [], "watching": [], "health": {}, "warming": True})

    # ---------- 持仓成本历史 ----------
    def load_cost_history(self):
        """读全部 holdings 快照 + 人工校准文件，按股按日聚合 cost。
        校准优先（src=人工校准），否则快照值（src=快照）。"""
        dates, stocks = [], {}
        calib = _load_json(STATE_DIR / "cost_calibration.json", {}).get("calibrations", {})
        for fp in sorted(STATE_DIR.glob("holdings_*.json")):
            if "holdings_daily" in fp.stem:
                continue  # 跳过 holdings_daily_* 文件（结构不同）
            d = fp.stem.replace("holdings_", "")
            # 2026-10-04 拆分：holdings_manual/auto.json 也匹配 holdings_* 通配，
            # 只接受日期名（YYYY-MM-DD）的快照文件，防新文件名被当成 bogus 日期污染成本图。
            if len(d) != 10 or d[4] != "-" or d[7] != "-":
                continue
            try:
                snap = json.loads(open(fp, encoding="utf-8").read())
            except Exception:
                continue
            if not snap:
                continue
            dates.append(d)
            calib_day = calib.get(d, {})
            for code, info in snap.items():
                if not isinstance(info, dict):
                    continue
                cost = info.get("cost")
                if cost is None:
                    continue
                src = "快照"
                if code in calib_day and calib_day[code] is not None:
                    cost = float(calib_day[code])
                    src = "人工校准"
                st = stocks.setdefault(code, {"name": info.get("name", code), "points": []})
                qty = info.get("qty", 0) or 0
                pc = info.get("pre_close") or 0
                pnl_amt = round((pc - float(cost)) * qty, 2) if (pc and qty) else None
                pnl_pct = round((pc / float(cost) - 1) * 100, 2) if (pc and float(cost)) else None
                st["points"].append({"date": d, "cost": float(cost), "src": src,
                                     "pnl_amt": pnl_amt, "pnl_pct": pnl_pct,
                                     "qty": qty, "pre_close": pc})

        # 今日有效成本（校准优先，否则当前 holdings）供预填
        today = datetime.now().strftime("%Y-%m-%d")
        cur = _load_json(HOLDINGS_MANUAL, {})
        effective = {}
        calib_today = calib.get(today, {})
        for code, info in cur.items():
            if not isinstance(info, dict):
                continue
            if code in calib_today and calib_today[code] is not None:
                effective[code] = {"cost": float(calib_today[code]), "src": "人工校准"}
            elif info.get("cost") is not None:
                effective[code] = {"cost": float(info["cost"]), "src": "快照"}
        return _clean({"dates": dates, "stocks": stocks,
                       "effective_today": effective,
                       "calibrated_dates": sorted(calib.keys())})

    def save_cost_calibration(self, date, costs):
        """保存人工校准成本（date → {code: cost}），原子写。"""
        fp = STATE_DIR / "cost_calibration.json"
        data = _load_json(fp, {})
        if not isinstance(data, dict) or "calibrations" not in data:
            data = {"version": 1, "calibrations": {}}
        calib = data.setdefault("calibrations", {})
        day = calib.setdefault(date, {})
        if isinstance(costs, dict):
            for code, cost in costs.items():
                try:
                    val = float(cost)
                except (TypeError, ValueError):
                    continue
                day[code] = val if val > 0 else None
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            tmp = fp.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            tmp.replace(fp)
            return {"ok": True, "updated_at": data["updated_at"]}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------- 实时行情（顶部行情条） ----------
    # P0-2（2026-11-22）：弃用「略旧立返旧值 + 后台刷新」的 SWR——fresh=8s vs 前端 10s
    # 轮询相位错开，每拍到达时缓存年龄 11~13s > 8s ⇒ 恒走旧值分支，盘面价结构性滞后
    # 10~25s（相位病，同 `_INDICES_TTL` 论证：TTL ≈ 轮询周期即每拍穿透）。
    # 现改为：stale 即**同步**走 `_load_quotes_sync` —— 其内部已走 QuoteBus（共享档
    # max_age=8s），命中是本征毫秒级、只有 bus 也 stale 才真出网（~230ms）；
    # 异常时返回旧值（fail-open，不抛）。显示值年龄从「上一拍」降到「本拍」。
    _QUOTES_SWR_FRESH = 8.0     # 新鲜期：直接返回（与 QuoteBus 共享档 max_age 同档）

    def load_quotes(self):
        """腾讯实时行情（新鲜直返；stale ⇒ **后台**刷新 + 先回旧值，异常不抛）。

        2026-12-07：P0-2 当时的「stale 同步刷新」在 UI 拥挤时会把 js_api 线程拖到 20s
        （client_diag 今日 ping p50 2s、load_quotes p50 2.8s/p95 13s）——同步出网 + 桥排队
        形成正反馈。改回 SWR，但避开相位病：fresh=8s 小于前端 10s，所以每拍仍会触发一次
        **后台**刷新，返回的是上一拍值（最多滞后一拍 ≈10s）。冷启动无旧值时同步拉一次。
        """
        c = getattr(self, "_quotes_cache", None)
        if c is not None:
            _ts, _val = c
            if _time_mod.time() - _ts < self._QUOTES_SWR_FRESH:
                return _val
            self._kick_quotes_bg()
            return _val              # fail-open：先回旧值，后台刷新
        self._kick_quotes_bg()       # 冷启动也不许同步出网（首帧下一拍补齐）
        return {"source": "pending", "ts": None, "quotes": []}

    def _kick_quotes_bg(self):
        """后台单飞刷新顶栏行情（`_load_quotes_sync` 会走 QuoteBus）。"""
        if getattr(self, "_quotes_bg_running", False):
            return
        self._quotes_bg_running = True

        def _bg():
            try:
                self._load_quotes_sync()
            except Exception:
                _swallow("gui._kick_quotes_bg")
            finally:
                self._quotes_bg_running = False
        threading.Thread(target=_bg, name="quotes-refresh", daemon=True).start()

    def _load_quotes_sync(self):
        """阻塞拉取一次并写入缓存。"""
        _r = self._load_quotes_build()
        self._quotes_cache = (_time_mod.time(), _r)
        return _r

    # 单次批量实时快照的代码上限：只服务"当前渲染的行"（猎手展开页），**绝不整池**。
    # 2026-10-12 由 120 提到 400：前端已改为**把所有展开板块并成一次请求**，
    # 多个板块展开时并集会超 120 ⇒ 原来的截断会让"排在 120 之后"的股票**永远显示 ⏳**（静默）。
    # 400 覆盖 8~10 个板块 × 每板块 20~50 行的常见情形；服务端再分块（`snapshot_auction_many`）。
    # 2026-12-06：风向标指数方格加了沪深300 全成分（300 只）+ 板块卡 936 只 ⇒
    # 一次要 1200+ 只。原上限 400 会把后面的票**静默截掉**（市值/涨幅永远 ⏳）。
    # QuoteBus 内部按块取（腾讯 URL 悬崖 ~1000/条），1200 只是两次请求，可接受。
    _QUOTES_FOR_MAX = 1300

    def load_quotes_for(self, codes, date=None, with_ma5=True):
        """一批代码的**实时快照** → {6位码: {price, change_pct, ts_date}}。2026-10-12 新增。

        `with_ma5=False`（2026-12-17 GUI 卡顿）：只回 `quotes`，跳过逐只 `_ma5_streak_info`
        （419 只指数方格/风向标只用到价与市值；此前每 15s 在 js_api 线程上逐只扫日线缓存，
        实测把 load_quotes_for 拖到 1.6~7.8s 并烧掉 GUI 一个核）。旧调用方不传则保持原行为。

        为什么必须单独有：猎手面板的行是**扫描时**的快照 —— 价与涨跌幅都停在"跑扫描那一刻"
        （实测 300821 显示 10-09 收盘的 +20.01%，而当天实时只有 +5.83%）
        ⇒ 展示层需要一个能按需取**当下**值的入口。只给当前渲染页用（上限 `_QUOTES_FOR_MAX`）、
        **不缓存不落盘**、**永不抛**（失败回空 dict，前端保持"⏳"并重试）。
        """
        out = {}
        _t0 = _time_mod.time()
        try:
            want = []
            for c in (codes or []):
                b = str(c).split("_")[0].strip()
                if b and b not in want:
                    want.append(b)
            want = want[:self._QUOTES_FOR_MAX]
            if not want:
                return out
            # 2026-12-07：**只读** QuoteBus 共享档（`peek_quotes` 永不触发网络），缺的码
            # 交给后台单飞补齐。原来 here 同步 `get_quotes`：bus 一 stale 就在 js_api 线程
            # 打腾讯（1300 只 ≈ 两次分块请求），叠上桥排队实测 p95 17s、直接 20s 超时
            # （今日 169 次慢调用 / 1041 秒）。前端 15s 轮询下一拍自然补上。
            snaps = {}
            try:
                from core.market_data.quote_bus import peek_quotes as _bus_peek
                snaps = _bus_peek(want, 60.0) or {}
                # 60s 外的旧值也比 ⏳ 强（盘中先展示上一拍），但不参与“新鲜”判断
                _miss = [c for c in want if c not in snaps]
                if _miss:
                    snaps.update(_bus_peek(_miss, None) or {})
                    _miss = [c for c in want if c not in snaps]
                if _miss:
                    self._kick_quotes_for_bg(_miss)
            except Exception:
                snaps = snaps or {}
            for base, d in snaps.items():
                px = d.get("price") or 0
                if not px:
                    continue          # 取不到就不给值（别拿 0 冒充"平盘"）
                out[str(base)] = {"price": round(float(px), 3),
                                  "change_pct": round(float(d.get("pct") or 0.0), 2),
                                  # 市值（亿元）：猎手「市值」列用。取不到就是 None（前端显示 —），
                                  # 绝不填 0 冒充"零市值"。
                                  "mktcap": (round(float(d.get("mktcap") or 0.0), 1)
                                             if d.get("mktcap") else None),
                                  "float_mktcap": (round(float(d.get("float_mktcap") or 0.0), 1)
                                                   if d.get("float_mktcap") else None),
                                  "ts_date": d.get("ts_date")}
        except Exception as e:
            # ⚠️ **不许静默**（2026-10-12）：这条链断在哪一层，光看界面分不出来。
            # 写进与 jsblock/ping 同一个诊断通道 —— gui 没有日志处理器，`log.info` 落不到文件。
            self.report_client_diag("hunter_hq", (_time_mod.time() - _t0) * 1000,
                                    f"EXC {type(e).__name__}: {str(e)[:50]}")
            return {}
        # 每次都记一条：req=请求只数 / got=拿到几只。断点在后端还是前端，一眼可判。
        self.report_client_diag("hunter_hq", (_time_mod.time() - _t0) * 1000,
                                f"req={len(want)} got={len(out)}")
        # ⚠️ **契约必须与 `load_quotes` 一致**（都包在 `quotes` 键里）。
        # 2026-10-12 踩过：本方法原先返回**裸字典**，而前端照 `load_quotes` 的写法读 `r.quotes`
        # ⇒ 永远读到空 ⇒ 重试耗尽 ⇒ 整列永远 ⏳。诊断日志一次就定死了：
        # `hunter_hq req=47 got=47` 对上 `hunter_hq_js req=47 got=0 patched=2438`。
        #
        # 2026-11-13：**搭同一趟车**下发「站上5日线天数」（owner：该列盘中不更新）。
        # 猎手那列原本只在标签批里取一次并被 `hunterStreakCache` 钉死 ⇒ 盘中永远是开盘前那份。
        # 这里与价同源同拍（10s），`date` 由前端带（历史日 ⇒ `_ma5_streak` 自会按那天算、不掺实时价）。
        # 多一个键不影响老前端（它只读 `quotes`）。
        # 2026-12-17 卡顿修复：原来 4 个方法各算一次 `_ma5_streak_info`（=4×日线扫描 +
        # 4×QuoteBus 读），419 只的指数方格会把 js_api 线程打穿 7~20s。改成每只只调一次。
        if with_ma5:
            _info = {}
            try:
                for c in want:
                    try:
                        _info[c] = self._ma5_streak_info(c, date)
                    except Exception:
                        _info[c] = None
            except Exception:
                _info = {}

            def _pick(i):
                return {c: ((_info.get(c) or (None,) * 4)[i] if _info.get(c) else None)
                        for c in want}

            return {"quotes": out, "count": len(out),
                    "ma5_streak": _pick(0),
                    "ma5_streak_prev": _pick(1),
                    "ma5_streak_prev_break": _pick(3),
                    "ma5_streak_break": _pick(2)}
        # 轻量模式：不需要站上5日线天数（指数方格/风向标只补价+市值）
        return {"quotes": out, "count": len(out)}

    def _kick_quotes_for_bg(self, codes):
        """后台补齐 `load_quotes_for` 缺失的码（单飞 + 按码去重，绝不阻塞 js_api 线程）。"""
        if getattr(self, "_qf_lock", None) is None:
            self._qf_lock = threading.Lock()
            self._qf_refreshing = set()
        with self._qf_lock:
            todo = [c for c in dict.fromkeys(codes) if c not in self._qf_refreshing]
            if not todo:
                return
            self._qf_refreshing.update(todo)

        def _bg():
            try:
                from core.market_data.quote_bus import get_quotes as _bus_get
                _bus_get(todo, max_age_sec=20.0)
            except Exception:
                _swallow("gui._kick_quotes_for_bg")
            finally:
                with self._qf_lock:
                    self._qf_refreshing.difference_update(todo)

        threading.Thread(target=_bg, name="quotes-for-refresh", daemon=True).start()

    def load_order_flow(self, code, force=False, step=10):
        """5 / 10 分钟 K 线的「多单/空单」分布（2026-10-20 owner）。

        `step`：5 或 10（分钟），与 K 线弹窗当前周期对齐；两档各自缓存。
        **只在当天有分笔时才给得出数**：腾讯逐笔明细只有当天、无历史日期参数
        （`&d=`/`&date=` 实测全被忽略），所以历史桶靠 `core.order_flow` 每天落盘累积。
        慢：首次抓全天约 68 页 ≈ 1~2s（并行 keep-alive），之后走增量/缓存 0.3s 以内。
        **永不抛**（前端按 `ok` 分支显示原因，不把它当致命错误）。
        """
        try:
            from core.order_flow import load as _load_flow
            return _load_flow(code, force=bool(force), step=int(step or 10))
        except Exception as e:
            return {"ok": False, "code": str(code), "bars": [],
                    "note": f"{type(e).__name__}: {str(e)[:100]}"}

    def _load_quotes_build(self):
        """拉腾讯实时行情（持仓 + watchlist 候选股），失败回退 pre_close。"""
        cur = dict(_load_json(HOLDINGS_MANUAL, {}))
        # 合并 watchlist_buy 候选股（非持仓的也拉，供建仓表实时价）
        wl = _load_json(STATE_DIR / "watchlist_buy.json", {})
        for code, info in (wl.get("stocks", {}) or {}).items():
            if code not in cur and isinstance(info, dict):
                cur[code] = {"name": info.get("name", code), "qty": 0, "cost": None,
                             "pre_close": 0, "in_watchlist": True}
        # 2026-10-17：原先这里把**自动盘池**并进行情清单，只为「自动盘建仓信号扫描」表的
        # 「价」列服务；该表已删 ⇒ 一并移除（不再为它多拉一批行情）。
        out = {"source": "fallback", "ts": None, "quotes": []}
        if not cur:
            return out
        def _to_symbol(c):
            """600176→sh600176, 000988→sz000988。后缀 _B 等剥离。"""
            base = c.split("_")[0]
            return ("sh" + base if base[0] in "56" else "sz" + base)
        symbols = {}
        for code in cur:
            sym = _to_symbol(code)
            if sym not in symbols.values():  # 同一只股票（如 000988/000988_B）只请求一次
                symbols[code] = sym
        # 2026-10-26（P2）：直调腾讯改走 QuoteBus 总线（core.market_data.quote_bus.get_quotes，
        # 进程内共享快照缓存，max_age 与下方 SWR 新鲜窗同为 8s）。**fail-open**：总线模块
        # 不存在 / 调用抛错 ⇒ 回退原有直调路径，行为与接入前完全一致。
        snaps = None
        try:
            from core.market_data.quote_bus import get_quotes as _bus_get_quotes
            snaps = _bus_get_quotes(list(symbols.keys()), max_age_sec=8.0)
        except Exception:
            snaps = None
        if snaps is None:
            # P1-2 收敛：tencent_provider.snapshot_auction（快照/竞价专用保留腾讯）
            from core.market_data.tencent_provider import TencentProvider
            snaps = TencentProvider().snapshot_auction(list(symbols.keys()))
        # 2026-10-06: 保留批量快照（含 ts_date/open/high/low/vol_hand）供 K线「补当日 bar」复用，
        # 免去每只票单独打一次快照（假期/首帧实测 1.9s/只）。
        try:
            self._quotes_snaps = (_time_mod.time(), snaps or {})
        except Exception:
            _swallow("gui._load_quotes_build")  # 原裸 pass：计数化（P1-6），行为等价

        ts = datetime.now().strftime("%H:%M:%S")
        out["ts"] = ts
        if not snaps:
            # 回退：用 pre_close
            out["source"] = "fallback"
            for code, info in cur.items():
                if not isinstance(info, dict):
                    continue
                pc = info.get("pre_close") or 0
                out["quotes"].append({
                    "code": code, "name": info.get("name", code),
                    "price": pc, "pre_close": pc, "change": 0.0, "change_pct": 0.0,
                    "mktcap": None, "float_mktcap": None,
                    "cost": info.get("cost"), "pnl_pct": None, "offline": True,
                    "qty": info.get("qty", 0), "base": info.get("base", 0),
                    "t_qty": info.get("t_qty", 0),
                })
            self._write_daily_holdings(out)
            return out

        out["source"] = "live"
        # 1) snapshot_auction → {base_code: {price,pre_close,change,change_pct}}
        px = {}
        for base, d in snaps.items():
            price = d.get("price") or 0
            pre_close = d.get("pre_close") or 0
            px[base] = {
                "price": price, "pre_close": pre_close,
                "change": round(price - pre_close, 3) if price and pre_close else 0.0,
                "change_pct": d.get("pct") or 0.0,
                # 2026-10-22：市值（亿元）——建仓表 / 持仓体检 / 风向标三张表的「市值」列都用它，
                # 与 `load_quotes_for` 同源（腾讯快照 f45=总市值、f44=流通市值）。
                "mktcap": (round(float(d.get("mktcap") or 0.0), 1) if d.get("mktcap") else None),
                "float_mktcap": (round(float(d.get("float_mktcap") or 0.0), 1)
                                 if d.get("float_mktcap") else None),
            }

        # 2) 按 holdings 条目驱动 → 每个条目用自己的 code/cost/qty，查同一个 base 的价格
        for code, info in cur.items():
            if not isinstance(info, dict):
                continue
            base = code.split("_")[0]    # 000988_B → 000988
            p = px.get(base)
            if p is None:
                continue
            cost = info.get("cost")
            pnl = (p["price"] / cost - 1) * 100 if cost else None
            out["quotes"].append({
                "code": code, "name": info.get("name", code),
                "price": p["price"], "pre_close": p["pre_close"],
                "change": p["change"], "change_pct": p["change_pct"],
                "mktcap": p.get("mktcap"), "float_mktcap": p.get("float_mktcap"),
                "cost": cost, "pnl_pct": pnl, "offline": False,
                "qty": info.get("qty", 0), "base": info.get("base", 0),
                "t_qty": info.get("t_qty", 0),
            })
        self._write_daily_holdings(out)
        return _clean(out)

    def save_daily_holdings(self):
        """写今日持仓每日快照（含数量/成本/盈亏）。走同步路径取**新鲜**报价，不用 SWR 旧值。

        显式保存 = 关键时点 ⇒ force=True **绕过内容指纹节流**（P1-10），保证立即落盘。"""
        return self._write_daily_holdings(self._load_quotes_sync(), force=True)

    def _write_daily_holdings(self, q, force=False):
        """数量/成本读用户每天更新的 holdings.json，盈亏按盘中实时价计算。
        2026-09-27 净值法改造：summary 增加 cash/available/cash_source（现金口径
        = accounts_config 各启用账户 available 之和，取不到为 null + "missing"）；
        顶层增加 eod 标志（交易日 15:00 后写 = true，复盘只认 eod=true 的行）。

        P1-10（2026-10-25）落盘节流：原来每次行情 SWR 刷新（~8s 一拍）都全量重写
        整个 holdings_daily_{today}.json（indent=2 + tmp/replace）。现在先算**内容指纹**
        （序列化剔除 updated_at，sort_keys 定序），与上次写入一致且文件仍在 ⇒ 跳过写盘。
        · EOD 不丢：eod 标志本身参与指纹，15:00 边界那一拍 false→true 必然变指纹 ⇒ 必写；
          进程重启后指纹缓存为空，首次调用也必写。
        · 显式保存（save_daily_holdings）走 force=True，任何情况立即写。
        返回值新增 "skipped": true 表示本次被节流（向后兼容，原调用方只看 ok/path）。"""
        today = datetime.now().strftime("%Y-%m-%d")
        fp = STATE_DIR / f"holdings_daily_{today}.json"
        cur = _load_json(HOLDINGS_MANUAL, {})
        rows = []
        total_value = total_cost = total_pnl = 0.0
        for qq in q.get("quotes", []):
            code = qq.get("code")
            info = cur.get(code, {})
            if not isinstance(info, dict):
                continue
            qty = info.get("qty", 0)
            cost = info.get("cost")
            price = qq.get("price")
            pnl_amt = None
            if cost and price and qty:
                pnl_amt = round((price - cost) * qty, 2)
                total_value += price * qty
                total_cost += cost * qty
                total_pnl += (price - cost) * qty
            rows.append({
                "code": code, "name": qq.get("name", code),
                "account": _account_of(code), "type": info.get("type", ""),
                "qty": qty, "base": info.get("base", 0),
                "cost": cost, "pre_close": info.get("pre_close"),
                "price": price, "change_pct": qq.get("change_pct"),
                "pnl_pct": qq.get("pnl_pct"), "pnl_amt": pnl_amt,
                "offline": bool(qq.get("offline")),
            })
        summary = {
            "total_value": round(total_value, 2) if total_value else None,
            "total_cost": round(total_cost, 2) if total_cost else None,
            "total_pnl": round(total_pnl, 2) if total_pnl else None,
            "total_pnl_pct": round(total_pnl / total_cost * 100, 2) if total_cost else None,
        }
        # 现金落盘（净值法 equity = 持仓市值 + 现金）：accounts_config 最新 reconcile
        cash, cash_source = _reconcile_cash()
        summary["cash"] = cash
        summary["available"] = cash
        summary["cash_source"] = cash_source
        # EOD 定值：交易日 15:00 后快照价格即收盘价，标 eod=true；盘中/周末 eod=false。
        # 交易日按 weekday<5 近似（沿用仓库既有口径，法定节假日会误判为 eod=true）。
        now = datetime.now()
        is_eod = now.weekday() < 5 and now.strftime("%H:%M") >= "15:00"
        data = {
            "date": today,
            "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "source": q.get("source", "fallback"),
            "eod": is_eod,
            "holdings": rows,
            "summary": summary,
        }
        clean = _clean(data)
        # P1-10 内容指纹：剔除 updated_at（每拍必变），其余字段 sort_keys 定序序列化。
        # eod 标志参与指纹 ⇒ 15:00 边界 false→true 必变 ⇒ "收盘后必写"那一拍不会丢。
        try:
            fp_payload = dict(clean)
            fp_payload.pop("updated_at", None)
            fingerprint = json.dumps(fp_payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), default=str)
        except Exception:
            fingerprint = None
        key = str(fp)
        if not force and fingerprint is not None and fp.exists() \
                and Api._holdings_write_fp.get(key) == fingerprint:
            return {"ok": True, "path": key, "skipped": True}
        try:
            tmp = fp.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(clean, f, ensure_ascii=False, indent=2)
            tmp.replace(fp)
            if fingerprint is not None:
                if len(Api._holdings_write_fp) > 8:   # 跨日滚存，防无限增长
                    Api._holdings_write_fp.clear()
                Api._holdings_write_fp[key] = fingerprint
            return {"ok": True, "path": key}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------- 实时 console ----------
    KEY_LINE_WORDS = ["推送", "信号得分", "拦截", "阻断", "熔断", "告警", "建仓",
                      "策略卡", "竞价", "接回", "WARNING", "ERROR", "异常",
                      "仓控", "急跌", "追涨", "成交", "闭环", "已推送",
                      "大盘", "评分=", "进攻", "防守", "触发",
                      "已卖", "已买", "未接回", "启动自检"]
    NOISE_LINE_WORDS = ["扫描心跳", "缓存", "数据更新完成", "poll", "网络重试",
                        "本轮耗时", "等待", "进入下一轮", "非交易时段", "低频保活"]

    def load_console(self, date, since=0):
        """增量读日志。since=字节偏移，返回新增行+新偏移。"""
        _GUI_HB["ts"] = _time_mod.time()   # 前端 2s 轮询打点：看门狗据此判界面是否卡死
        fp = LOGS_DIR / f"t_trader_sys_{date}.log"
        out = {"lines": [], "offset": since, "exists": fp.exists(), "eof": True}
        if not fp.exists():
            return out
        try:
            size = fp.stat().st_size
            if size < since:
                since = 0  # 日志轮转/重建
            with open(fp, encoding="utf-8", errors="replace") as f:
                f.seek(since)
                data = f.read()
            out["offset"] = size
            out["eof"] = size == 0 or data == "" or data.endswith("\n")
            for line in data.splitlines():
                if not line.strip():
                    continue
                out["lines"].append(self._parse_log_line(line))
        except Exception:
            _swallow("gui.load_console")  # 原裸 pass：计数化（P1-6），行为等价
        return out

    def _ensure_daily_ctx_indicators(self, code, daily_ctx):
        """补算 daily_ctx 的日线 MACD/趋势字段（旧快照缺失时）。就地更新 daily_ctx。"""
        try:
            import pandas as pd
            _c6 = str(code).split("_")[0]
            # 2026-10-09: **本地日线缓存优先**——原来逐只 `fetch_daily_kline` 走 GM（实测 ~1.8s/只），
            # 在 `load_day`（主线程）上跑 9 只 ⇒ 17.3s 冻界面（看门狗抓到）。
            df = None
            try:
                import core.chart_cache as _cc
                df = _cc.load_daily_display(_c6)
            except Exception:
                df = None
            if df is None or df.empty:
                from core.position_builder import fetch_daily_kline
                df = fetch_daily_kline(_c6)
            if df.empty or len(df) < 30:
                return
            c = df["close"].astype(float)
            ema12 = c.ewm(span=12, adjust=False).mean()
            ema26 = c.ewm(span=26, adjust=False).mean()
            macd_dif = (ema12 - ema26).values
            macd_dea = pd.Series(macd_dif).ewm(span=9, adjust=False).mean().values
            s_dif, s_dea = pd.Series(macd_dif), pd.Series(macd_dea)
            cross_up = (s_dif > s_dea) & (s_dif.shift(1) <= s_dea.shift(1))
            daily_ctx["daily_macd_dif"] = float(macd_dif[-1])
            daily_ctx["daily_macd_dea"] = float(macd_dea[-1])
            daily_ctx["daily_macd_golden"] = bool(cross_up.tail(5).any())
            # 趋势背景：用 MA 排列粗略推断（上行/下行/震荡）
            ma5 = float(c.rolling(5).mean().iloc[-1])
            ma20 = float(c.rolling(20).mean().iloc[-1])
            ma60 = float(c.rolling(60).mean().iloc[-1]) if len(c) >= 60 else ma20
            cur_px = float(c.iloc[-1])
            if not daily_ctx.get("daily_trend_bg"):
                if cur_px < ma60 and ma20 <= ma60:
                    daily_ctx["daily_trend_bg"] = "downtrend"
                elif ma5 > ma20 > ma60 and cur_px >= ma5:
                    daily_ctx["daily_trend_bg"] = "uptrend"
                else:
                    daily_ctx["daily_trend_bg"] = "range"
        except Exception:
            _swallow("gui._ensure_daily_ctx_indicators")  # 原裸 pass：计数化（P1-6），行为等价

    # ---------- 突破箱体判定（建仓+加仓共用） ----------
    def check_box_breakout(self, code):
        """判定是否突破当前/刚突破箱体上沿 + 分级突破质量。
        返回 {broken, level, box, price, pct_above, confidence}。

        突破等级（level）：
          - signal: 信号级(0.5-1%)，敏感但低可靠，仅提示
          - reliable: 可靠突破(1-3%)，需辅助确认，可作参考
          - strong: 强势突破(3%+)，高概率后续，适合加仓
          - far_away: 已远离>8%，看不出是否有效
        """
        # 2026-10-09: 本函数只用到 `boxes` 与 `current_price`（**都是日线派生**）——改读**本地日线缓存**
        # + `_detect_boxes`，不再走 `load_stock_chart` 全量建图（含分钟/指标；盘中每 2 分钟重建，
        # 9 只持仓 ⇒ `load_day` 主线程阻塞 17s，看门狗抓到）。缓存 miss 才回退原路径。
        boxes, _h_price = [], None
        try:
            import core.chart_cache as _cc
            _dfd = _cc.load_daily_display(str(code).split("_")[0])
            if _dfd is not None and not _dfd.empty:
                boxes = self._detect_boxes(_dfd)
                _h_price = float(_dfd["close"].iloc[-1])
        except Exception:
            boxes = []
        if not boxes:
            h = self.load_stock_chart(code)
            if not h.get("available"):
                return {"broken": False, "level": None, "error": h.get("error", "")}
            boxes = h.get("boxes", [])
            _h_price = h.get("current_price")
        # fix P0-4: 现价改用 load_quotes 实时报价（30秒缓存避免逐股重复拉网），失败回退日线收盘
        now = datetime.now()
        qc = getattr(self, "_box_quote_cache", None)
        if not qc or (now - qc[0]).total_seconds() > 30:
            px_map = {}
            try:
                for qq in self.load_quotes().get("quotes", []):
                    if qq.get("price") and not qq.get("offline"):
                        px_map[qq.get("code")] = float(qq["price"])
            except Exception:
                px_map = {}
            qc = (now, px_map)
            self._box_quote_cache = qc
        cur = qc[1].get(code) or qc[1].get(code.split("_")[0]) or _h_price
        if not cur:
            return {"broken": False, "level": None, "error": "无可用现价"}
        # fix P0-4: 候选箱体纳入 rel==1（刚突破）；rel 判定基于日线收盘，与实时现价解耦
        cur_boxes = [b for b in boxes if b.get("rel") in (0, 1)]
        # 现价 > 候选箱体上沿 → 判定突破级别
        for box in cur_boxes:
            if cur > box["high"]:
                pct_above = (cur - box["high"]) / box["high"] * 100 if box["high"] else 0
                # 根据突破幅度判定级别（box宽度作为质量权重）
                box_width_pct = (box["high"] - box["low"]) / box["low"] * 100 if box["low"] else 0
                # 宽度作为确信度：宽箱体(>10%)突破容差可更松，窄箱体(<5%)必须严格
                confidence = min(100, max(10, box_width_pct))  # confidence: 10~100

                if pct_above <= 0.5:
                    level = None  # 未达突破阈值
                elif pct_above <= 1:
                    level = "signal"  # 信号级：敏感但易误报
                elif pct_above <= 3:
                    level = "reliable"  # 可靠突破：推荐用于加仓参考
                elif pct_above <= 8:
                    level = "strong"  # 强势突破：已形成上升趋势
                else:
                    level = "far_away"  # 已远离，无法判定是否有效

                if level:
                    return {"broken": True, "level": level, "box": {"low": box["low"], "high": box["high"]},
                            "price": cur, "pct_above": round(pct_above, 2), "confidence": round(confidence, 0)}
                else:
                    return {"broken": False, "level": None, "price": cur,
                            "near_box": {"low": box["low"], "high": box["high"]},
                            "pct_above": round(pct_above, 2),
                            "reason": "未达突破阈值(仅0.5%以下)"}
        # 无候选箱体或现价在箱体内 → 未突破
        return {"broken": False, "level": None, "price": cur}

    # ---------- 持仓日线超买/顶背离体检 ----------
    _OB_TTL = 45.0          # 体检结果缓存新鲜期（秒）
    # 风向标「重列」缓存新鲜期（秒）。2026-12-07：120 → 600。重列要逐只跑
    # `_hunter_build_conformance` + 周线 MACD，行数 ~1000 时一轮 1~3 分钟；120s TTL
    # 等于**跑完即过期**，后台线程几乎常驻，持续抢 GIL。重列只是判定/得分等慢列，
    # 10 分钟刷新足够；轻列（价/涨幅/板块排名）仍由骨架 90s + QuoteBus 保持。
    _BEACON_TTL = 600.0
    _BEACON_SKELETON_TTL = 90.0   # 骨架缓存新鲜期（秒）；过期后台重算，先给旧值
    # 组包最小间隔（秒）：指纹变了也别立刻重组。2026-11-23 P0-4 对账：预热期结构/m30 缓存
    # 规模每拍都在变 ⇒ 3s 轮询 × 逐拍重组 1.2~8.5s，开盘 5 分钟把桥线程压死、连累
    # poll_live_bundle（当日慢日志 81 次 beacon + 23 次 bundle 全部集中在 08:53~09:35）。
    _BEACON_REPACK_MIN_INTERVAL = 10.0

    # ── 资金面 tab（2026-12-17，参考 lishenqi.vip/#/fund）：ETF 资金流向 ──
    _ETF_FLOW_TTL = 180.0

    def load_etf_fund_panel(self, force=False):
        """全市场 ETF 资金流向面板（SWR：内存/磁盘立即返回，后台单飞刷新）。

        数据/聚合在 `core.etf_flow`；本方法只读内存/磁盘，js_api 线程零网络零重算。
        TTL=180s > 前端 60s 轮询（AGENTS.md 铁律①，已登记 _TTL_REGISTRY）。
        """
        try:
            from core.etf_flow import get_panel
            return _clean(get_panel(ttl=self._ETF_FLOW_TTL, force=bool(force)))
        except Exception as e:
            return _clean({"available": False, "warming": False,
                           "error": f"{type(e).__name__}: {str(e)[:120]}"})

    def load_ob_analysis(self, date=None):
        """持仓体检（SWR 包装，2026-10-10）：逐只算 KDJ/CCI/标签/30min 判定是**纯 Python 重活**
        （9 只 ~3~11s，叠加预热线程竞争更久），同步跑会冻 pywebview 主线程（看门狗实测 9~11s）。

        改为：命中缓存直返；冷启动/过期起**后台算 + 立即返回**（冷启动返回 `pending`，前端已有
        重试补拉）。判定口径见 `_load_ob_analysis_impl`。

        2026-10-13：返缓存前**就地覆盖易变字段**（`_ob_overlay_live`：structure/price 都是纯内存
        读，µs 级）——否则 45s TTL 会把"后台已预热好"的结构列继续钉成 ⏳、把现价钉旧；
        struct/m30 pending 也改用短 TTL，让 30min 判定及时重算。"""
        now = _time_mod.time()
        _hsig = _file_sig(HOLDINGS_MANUAL)
        _c = getattr(self, "_ob_cache", None)
        _stale_keep = None
        if _c is not None and getattr(self, "_ob_cache_hsig", None) != _hsig:
            # 2026-12-16 owner：「每次上传持仓图后持仓股要同步更新」。holdings_manual 变了
            # （截图对账/换股/改成本）⇒ 旧缓存作废：本轮仍回旧表但标 pending 让前端 3s 重试，
            # 后台立刻按新持仓重算，不用等 45s TTL 或重启 GUI。
            _stale_keep = _c[1]
            self._ob_cache = None
            _c = None
        if _c is not None:
            self._ob_overlay_live(_c[1])
            # 结果不完整（图表未热 / 结构层未热 / 30min 判定未热）时用短 TTL：前端重试即重算；
            # 完整则 45s 内直返（结构列/现价由上面的覆盖保持新鲜，不受 TTL 钉住）。
            _stale = (_c[1].get("pending") or _c[1].get("struct_pending")
                      or _c[1].get("m30_pending") or _c[1].get("scan_pending"))
            _ttl = 10.0 if _stale else self._OB_TTL
            if (now - _c[0]) < _ttl:
                return _c[1]
        if not getattr(self, "_ob_running", False):
            self._ob_running = True
            _hsig_run = _hsig

            def _bg():
                try:
                    _r = self._load_ob_analysis_impl(date)
                    self._ob_cache = (_time_mod.time(), _r)
                    self._ob_cache_hsig = _hsig_run
                except Exception:
                    _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
                finally:
                    self._ob_running = False
            _th.Thread(target=_bg, name="ob-analysis", daemon=True).start()
        if _c is not None:
            self._ob_overlay_live(_c[1])
            return _c[1]
        if _stale_keep is not None:
            try:
                out = dict(_stale_keep)
                out["pending"] = True
                return out
            except Exception:
                pass
        return {"stocks": [], "pending": True}

    def _ob_overlay_live(self, out):
        """返缓存前就地覆盖每行的 structure/price（**全部纯内存读、零网络零重算**）。

        structure：`_pb_struct_get` 只读内存缓存——后台预热一好，下一轮 3s 重试立即显示，
        不等 45s TTL 过期重算；未热则 kick 预热队列。price：`_today_forming_bar` 读
        `load_quotes` 每 10s 的快照缓存，现价随调用即新。"""
        try:
            stocks = (out or {}).get("stocks") or []
        except Exception:
            return
        # 每轮重算「均线突破」的 pending 标记：否则一旦某轮挂上 True 就**永远粘住**，
        # 前端会一直按 3s 重拉（实测：算完之后 OB 表仍在 3s 轮询，白拉一整天）。
        try:
            out.pop("ma_reclaim_pending", None)
        except Exception:
            _swallow("gui._ob_overlay_live")  # 原裸 pass：计数化（P1-6），行为等价
        if not stocks:
            return
        _struct_pending = False
        for s in stocks:
            if not isinstance(s, dict):
                continue
            _base = str(s.get("code") or "").split("_")[0]
            if not _base:
                continue
            try:
                _st = _clean(self._pb_struct_get(_base))   # 缓存在 _clean 之后注入 ⇒ 这里补清洗
                s["structure"] = _st
                if _st.get("pending"):
                    _struct_pending = True
            except Exception:
                _swallow("gui._ob_overlay_live")  # 原裸 pass：计数化（P1-6），行为等价
            try:
                _live = self._today_forming_bar(_base, allow_network=False)
                if _live and _live.get("close"):
                    s["price"] = float(_live["close"])
            except Exception:
                _swallow("gui._ob_overlay_live")  # 原裸 pass：计数化（P1-6），行为等价
            try:                                  # 当日均线回站 + 突破时刻（只读缓存，µs 级）
                s["ma_reclaim"] = self._ma_reclaim_get(_base, kick=False)
            except Exception:
                s["ma_reclaim"] = {"pending": True}
            try:                                  # 2026-11-11：站上5日线天数（替代 30min判定 列）
                _ms = self._ma5_streak_fields(_base)
                if _ms is None:
                    s["ma5_streak"] = s["ma5_streak_prev"] = None
                    s["ma5_streak_prev_break"] = s["ma5_streak_break"] = None
                else:
                    s["ma5_streak"], s["ma5_streak_prev"], \
                        s["ma5_streak_break"], s["ma5_streak_prev_break"] = _ms
            except Exception:
                s["ma5_streak"] = None
                s["ma5_streak_prev"] = None
                s["ma5_streak_prev_break"] = None
                s["ma5_streak_break"] = None
            if isinstance(s.get("ma_reclaim"), dict) and s["ma_reclaim"].get("pending"):
                out["ma_reclaim_pending"] = True
        if _struct_pending:
            out["struct_pending"] = True
            try:
                self._kick_pb_struct_warm([s.get("code") for s in stocks if isinstance(s, dict)])
            except Exception:
                _swallow("gui._ob_overlay_live")  # 原裸 pass：计数化（P1-6），行为等价
        else:
            out.pop("struct_pending", None)
        if out.get("ma_reclaim_pending"):
            try:
                self._kick_ma_reclaim_warm([s.get("code") for s in stocks if isinstance(s, dict)])
            except Exception:
                _swallow("gui._ob_overlay_live")  # 原裸 pass：计数化（P1-6），行为等价
        else:
            out.pop("ma_reclaim_pending", None)

    def _kick_cold_chart_warm(self, codes):
        """给**图表不在内存缓存**的持仓补一次后台取数（2026-10-12）。

        为什么必须有：`_load_ob_analysis_impl` 只读 `self._stock_chart_cache`、**从不补取**，
        所以 `prewarm_holdings_charts` 一旦漏掉某只（启动预热失败 / 新增持仓 / 重启后未预热完），
        那只就会**永远不出现**在持仓体检表里 —— 界面上只表现为"少了一行"，
        owner 实测报「少了江西铜业(600362)」，而数据侧（holdings_manual / holdings_daily /
        load_quotes / load_stock_chart）**全都在**，查起来毫无线索。

        ⚠️ **必须节流**：OB 在 `pending>0` 期间 TTL 只有 10s，会反复重算 ⇒ 不节流就会反复起线程池
        （本仓被"线程数爆炸"咬过，见 memory `gui_cold_start_burst`）。这里 30s 内至多一次，
        且只对**缺的那几只**取数（不重复整池预热），并发压到 2。
        """
        now = _time_mod.time()
        if now - getattr(self, "_cold_warm_at", 0.0) < 30:
            return
        self._cold_warm_at = now
        codes = [c for c in dict.fromkeys(codes or []) if c]
        if not codes:
            return

        def _bg():
            try:
                from concurrent.futures import ThreadPoolExecutor

                def _one(c):
                    try:
                        self.load_stock_chart(c)      # 当日内存缓存命中则秒回
                    except Exception:
                        _swallow("gui._one")  # 原裸 pass：计数化（P1-6），行为等价
                with ThreadPoolExecutor(max_workers=2) as ex:
                    list(ex.map(_one, codes))
            except Exception:
                _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
        _th.Thread(target=_bg, name="ob-cold-warm", daemon=True).start()

    def _load_ob_analysis_impl(self, date=None):
        """每只持仓：**30min 趋势 / 30min 背离 / 30min 顶部特征(T1–T4)风险提醒** + 日线超买(RSI/KDJ-J/CCI/BOLL)。

        2026-10-09 口径变更（owner 需求）：趋势/判定改用 **30 分钟线**。前端只显示一列
        **「30min 判定」**（`verdict`，由 `m30_features.verdict_from_features` 综合趋势+顶部/底背离特征）。
        关键：只有 **T1顶背离/T2量价背离** 触发「减仓」（981只×540日离线验证 H=4 跌占比 +29/+32pp）；
        T3顶分型/T4均线压制 **无区分度** ⇒ 不单独报警。数据来自 `_m30_top_snapshot`（**只读缓存、零网络**）。

        2026-10-04 卡顿修复：原来逐只 `load_stock_chart`（冷取数）⇒ 冷启动实测 **14.3s** 同步阻塞
        在 pywebview 主线程。改为**只用已预热的图表缓存**：未就绪的持仓本轮跳过、计入 `pending`，
        由前端稍后重拉（启动时 `prewarm_holdings_charts` 已在后台填缓存）。UI 不再被冻住。
        """
        import numpy as np
        import pandas as pd
        cur = _load_json(HOLDINGS_MANUAL, {})
        out = {"stocks": []}
        _today = datetime.now().strftime("%Y-%m-%d")
        _chart_cache = getattr(self, "_stock_chart_cache", {})
        pending = 0
        m30_pending = False          # 有持仓的 30min 判定尚未热（前端稍后重拉，不等 12s）
        _m30_cold = []               # 当前 slot 未热的持仓 ⇒ 本轮结束时补一次**磁盘**预热（零网络）
        _cold = []                   # 图表不在内存缓存 ⇒ 本轮跳过（下面兜底补取，见 _kick_cold_chart_warm）

        for code, info in cur.items():
            if not isinstance(info, dict) or code.startswith("_"):
                continue
            if not (info.get("qty") or 0):
                continue  # fix 2026-08-20: 已清仓(qty=0)不进入持仓体检
            base_code = code.split("_")[0]  # 000988_B → 000988
            _hit = _chart_cache.get(f"{_today}_{base_code}")
            if _hit is None:
                pending += 1          # 图表尚未预热好：跳过，不计入本轮（前端会重拉）
                _cold.append(base_code)   # ⚠️ 记下来：本路径**只读缓存、从不补取**，
                continue                  #    预热漏过一次就永远不出现（2026-10-12 见下）
            h = _hit[1]
            if not h.get("available"):
                out["stocks"].append({"code": code, "name": info.get("name", code),
                                      "error": h.get("error", "无数据")})
                continue
            d = h["period_data"]["daily"]
            # 30min 快照（2026-10-09）：趋势/判定改 30 分钟口径。**主线程只读缓存、绝不算**（重算 ~300ms/只
            # 会冻界面）；未热 → 本行判定显示「计算中」，由后台 `_warm_ob_m30_disk`/`refresh_ob_m30` 填充。
            _m30 = self._m30_top_snapshot(base_code) if _M30_OB_ENABLED else {}
            _m30_warm = _m30 is not None
            if _M30_OB_ENABLED and not _m30_warm:
                _m30_cold.append(base_code)
            _m30 = _m30 or {}
            _t30 = _m30.get("t30") or {}
            _feats = _m30.get("feats") or {}
            # 技术标签（2026-10-07）：与建仓表同口径（复用 `_stock_tags_from_df`）。用已缓存的
            # 日线 payload 重建 df，**零额外网络**；标签口径/顺序与建仓表完全一致。
            _live_close = None
            try:
                import pandas as _pd
                _tdf = _pd.DataFrame({
                    "date": _pd.to_datetime(d["dates"]),
                    "open": [x[0] for x in d["ohlc"]], "close": [x[1] for x in d["ohlc"]],
                    "low": [x[2] for x in d["ohlc"]], "high": [x[3] for x in d["ohlc"]],
                    "volume": [float(v) for v in d["volume"]],
                })
                # 2026-10-09: 图表**内存缓存盘中最多 15 分钟旧** ⇒ 用**实时快照**（load_quotes 每 10s 的
                # 批量快照）校正当日那根，否则标签/现价会停在旧价（实测 600362 价已回 MA5 上方、
                # 标签仍显示 15 分钟前的「破5日线」）。零额外网络；非当日/无快照则原样。
                _live = self._today_forming_bar(base_code, allow_network=False)
                if _live and str(_live["date"]) == str(_tdf["date"].iloc[-1])[:10]:
                    _li = _tdf.index[-1]
                    _tdf.at[_li, "close"] = float(_live["close"])
                    _tdf.at[_li, "high"] = max(float(_tdf.at[_li, "high"]), float(_live["high"]))
                    _tdf.at[_li, "low"] = min(float(_tdf.at[_li, "low"]), float(_live["low"]))
                    _live_close = float(_live["close"])
                _tagres = self._stock_tags_from_df(
                    _tdf, base_code,
                    t30=(_t30 if _t30.get("trend") else False))
                _tags = _tagres.get("tags", [])
                # 20 日线观察（2026-10-14 owner 需求：体检表补「是否站上20日线」列，
                # 与建仓表/猎手表同口径）。口径 = 收盘价 > 20 日简单均线。
                # ⚠️ 必须先剔**尾部假当日根**（盘前快照造的 price=开盘价/vol=0 占位根）再算——
                # 与 `_stock_tags_from_df` 同一处自愈逻辑，否则那根假 bar 会把 MA20 和参照收盘
                # 一起带偏（2026-10-11 实测 600362 就是这么误报「破5日线」的）。
                # 现价优先用实时快照校正后的 `_live_close`（同现价列），未校正则用末根收盘。
                _d20 = _tdf
                while len(_d20) > 0:
                    _l20 = _d20.iloc[-1]
                    if (float(_l20.get("volume") or 0) <= 0
                            and float(_l20.get("high") or 0) == float(_l20.get("low") or 0)):
                        _d20 = _d20.iloc[:-1]
                    else:
                        break
                if len(_d20) >= 20:
                    _c20 = _pd.to_numeric(_d20["close"], errors="coerce").tail(20)
                    _m20raw = float(_c20.mean()) if _c20.notna().all() else float("nan")
                    _r20 = float(_live_close) if _live_close else float(_d20["close"].iloc[-1])
                    # 非有限值一律当「数据不足」→ None（前端显示「—」）。
                    # **绝不**让 NaN 比较落成 False：那会在界面上变成「破位」这个断言。
                    if _m20raw == _m20raw and _r20 == _r20 and _m20raw > 0:   # NaN != NaN
                        _above_ma20 = bool(_r20 > _m20raw)
                        _ma20_d = round(_m20raw, 3)
                    else:
                        _ma20_d, _above_ma20 = None, None
                else:
                    _ma20_d, _above_ma20 = None, None      # 不足 20 根 → 前端显示「—」，不猜
            except Exception:
                _tagres = {}
                _tags = []
                _ma20_d, _above_ma20 = None, None
            closes = [x[1] for x in d["ohlc"]]
            highs = [x[3] for x in d["ohlc"]]
            lows = [x[2] for x in d["ohlc"]]
            rsi = d["rsi"]
            boll_up = d["boll"]["up"]
            n = len(closes)
            if n < 30:
                # ⚠️ 原来这里**直接 continue**：不加分析、也**不留行** ⇒ 界面上"少了一只"，
                # 没有任何线索（owner 2026-10-12 报「持仓体检少了江西铜业」就是这么消失的：
                # 日线缓存被短窗口覆盖成 21 根 → payload 存 21 根 → 这里静默丢）。
                # 改为**留一行并写明原因**（与上面 `available=False` 分支同款，前端可渲染）。
                out["stocks"].append({"code": code, "name": info.get("name", code),
                                      "error": f"日线不足({n}根，需≥30) —— 缓存可能被短窗口写入截短"})
                continue

            # KDJ(9,3,3)
            k_arr, d_arr, j_arr = [50.0], [50.0], [50.0]
            for i in range(1, n):
                hh = max(highs[max(0, i - 8):i + 1])
                ll = min(lows[max(0, i - 8):i + 1])
                rsv = (closes[i] - ll) / (hh - ll) * 100 if hh != ll else 50
                k = 2 / 3 * k_arr[-1] + 1 / 3 * rsv
                dd = 2 / 3 * d_arr[-1] + 1 / 3 * k
                k_arr.append(k); d_arr.append(dd); j_arr.append(3 * k - 2 * dd)

            # CCI(14)
            cci_arr = []
            for i in range(n):
                if i < 13:
                    cci_arr.append(None); continue
                tp = (highs[i] + lows[i] + closes[i]) / 3
                ma_tp = sum((highs[j] + lows[j] + closes[j]) / 3
                            for j in range(i - 13, i + 1)) / 14
                md = sum(abs((highs[j] + lows[j] + closes[j]) / 3 - ma_tp)
                         for j in range(i - 13, i + 1)) / 14
                cci_arr.append((tp - ma_tp) / (0.015 * md) if md else 0)

            # 当前超买状态
            cur_rsi = rsi[-1] if rsi and rsi[-1] is not None else 0
            cur_j = j_arr[-1]
            cur_cci = cci_arr[-1] or 0
            cur_close = _live_close if _live_close else closes[-1]   # 现价优先实时快照（见上方校正）
            cur_boll = boll_up[-1] if boll_up and boll_up[-1] is not None else 0
            ob = {
                "rsi": bool(cur_rsi > 70),
                "kdj": bool(cur_j > 100),
                "cci": bool(cur_cci > 100),
                "boll": bool(cur_boll and cur_close > cur_boll),
            }
            ob["count"] = sum(1 for v in ob.values() if v)

            # 背离（2026-10-09）：改 **30 分钟** MACD 背离（已验证口径 detect_divergence_events
            # + 新鲜度 MAX_AGE_BARS['30min']）；无 30min 数据 → 置空（不冒充日线结论）。
            _dve = (_m30 or {}).get("div") or {}
            div = {"type": _dve.get("type"), "consec": bool(_dve.get("consec")),
                   "bars_ago": _dve.get("bars_ago"), "time": _dve.get("time"),
                   "count": 1 if _dve.get("type") else 0}

            # 趋势方向（2026-10-09）：改 **30 分钟三层状态机趋势**（与行内技术标签同源，
            # 二者从此一致）；无 30min 数据 → 回退日线通道方向（保持旧行为）。
            ch = (h.get("channel") or {})
            if _t30.get("trend"):
                trend, trend_src = _t30["trend"], "30min"
            else:
                trend, trend_src = ch.get("direction", "flat"), "daily"

            # 30min 综合判定（2026-10-09 定稿口径）：**「30min 判定」列的唯一来源**。
            # 依据 t_io/validation/m30_top/报告_m30_top.md：只有 T1顶背离/T2量价背离 前瞻强
            # （z≈97/88），T3顶分型/T4均线压制 无区分度 ⇒ 只有 T1/T2 触发「减仓」，T3/T4 不单独报警。
            from analysis import m30_features as _m30f
            if not _M30_OB_ENABLED:
                _vlevel, _vlabel, _vreason = "na", "—", ""
            elif not _m30_warm:
                _vlevel, _vlabel, _vreason = "pending", "⏳ 计算中", "30min 判定后台计算中…（稍后自动刷新）"
                m30_pending = True
            else:
                _vlevel, _vlabel, _vreason = _m30f.verdict_from_features(
                    _feats, trend, div.get("type"), div.get("bars_ago"))
            # risk/advice 保留（回滚路径 `_M30_OB_ENABLED=False` 仍用旧日线 RSI 口径）。
            if _M30_OB_ENABLED:
                risk, advice = _m30f.risk_from_features(_feats)
            else:                                   # 回滚：日线 RSI 口径（2026-09-11 校准）
                _td = ch.get("direction")
                if cur_rsi > 80:
                    risk, advice = "高", "🚨 RSI极度超买(>80)：实证 T+5 转平、56% 下跌，注意回落/减仓"
                elif cur_rsi > 70 and _td == "down":
                    risk, advice = "高", "🚨 RSI超买+趋势下行：回落风险高，反弹减仓/回避"
                elif cur_rsi > 70:
                    risk, advice = "中", "⚠ RSI超买(>70)：短线偏热，注意回调（实证跌占52%>基线45%）"
                elif _td == "down":
                    risk, advice = "中", "⚠ 趋势下行：不追高，反弹减仓"
                else:
                    risk, advice = "低", "✓ 指标中性（KDJ/CCI/BOLL 偏强属动能）：持有/关注"

            out["stocks"].append({
                "code": code, "name": info.get("name", code),
                "price": cur_close,
                "qty": info.get("qty"),
                "trend": trend,
                "trend_src": trend_src,
                "verdict": {"level": _vlevel, "label": _vlabel, "reason": _vreason},
                "risk": risk,
                "overbought": {"rsi": round(cur_rsi, 1), "kdj": round(cur_j, 1),
                               "cci": round(cur_cci, 1), "boll": bool(ob["boll"]), "count": ob["count"]},
                "divergence": div,
                "top_features": _feats,
                "bar_time": (_m30 or {}).get("bar_time"),
                "advice": advice,
                "tags": _tags,
                # 偏离 365 日线（2026-10-23 owner：把「依据」列换成它）
                "dev365": _tagres.get("dev365"),
                # 5 日乖离度（2026-10-28 owner：四张表都要这一列）
                "bias5": _tagres.get("bias5"),
                "up30": _tagres.get("up30"),
                "up30_prev": _tagres.get("up30_prev"),
                "chg5": _tagres.get("chg5"),
                # 20 日线观察（2026-10-14）：`above_ma20` True/False/None(数据不足)，
                # `ma20_daily` 供 tooltip。**观察列、不驱动任何判定**（前端 ma20FlagCellHtml 同款）。
                "above_ma20": _above_ma20,
                "ma20_daily": _ma20_d,
                # 仓位结构（2026-10-11）：与建仓表**同一真源**（`_pb_struct_get` 只读缓存，
                # 主线程零计算零网络）。是**结构参考、不是买卖信号**（见 core/position_structure.py）。
                "structure": self._pb_struct_get(base_code),
                # 破5日线实时重算分子（近 4 根收盘之和，不含当日实时价）：前端 10s 用实时价
                # 重算 MA5=(sum4+现价)/5，让「破5日线」标签/行底色盘中及时切换（2026-12-11 owner）。
                "ma5_prev4_sum": round(sum(closes[-5:-1]), 4) if len(closes) >= 5 else None,
            })
        # 总资金（现有总资金 = 持仓市值 + 可用现金），供前端「占总资金%」列与汇总（2026-12-09 owner）
        _tot_mv = sum(float(s.get("qty") or 0) * float(s.get("price") or 0)
                      for s in out["stocks"])
        _avail, _ = _reconcile_cash()
        out["total_capital"] = round(_tot_mv + (float(_avail) if _avail else 0.0), 2)
        if pending:
            out["pending"] = pending      # 未就绪的持仓数（>0 ⇒ 前端稍后重拉）
        if _cold:
            # 2026-10-12 owner 报「持仓体检少了江西铜业」：本路径**只读** `_stock_chart_cache`、
            # **从不补取** ⇒ 预热一旦漏掉某只（启动预热失败/新增持仓/重启），那只就**永远不出现**，
            # 且界面上只表现为"少了一行"，没有任何线索。⇒ 兜底：对它**补一次后台取数**
            # （带节流，见 `_kick_cold_chart_warm`），下一轮（≤10s，pending 期间 TTL 就是这么短）即出现。
            # 同时把 code 列出来，让"少了谁"可见。
            out["chart_pending"] = len(_cold)
            out["chart_pending_codes"] = list(_cold)
            try:
                self._kick_cold_chart_warm(_cold)
            except Exception:
                _swallow("gui._load_ob_analysis_impl")  # 原裸 pass：计数化（P1-6），行为等价
        if m30_pending:
            out["m30_pending"] = True     # 30min 判定未热（>0 ⇒ 前端 3s 快速重拉，不等 12s）
            # 2026-10-18：当前 slot 未热时**按需**补一次磁盘预热（零网络、单飞）。
            # 在线刷新只在交易时段跑 ⇒ 周末/盘后没人翻新 slot，体检表会永远「计算中」。
            if _m30_cold:
                try:
                    # 2026-10-30：优先在线（磁盘停在上一交易日 ⇒ 只走磁盘就是整列「⚠旧」）
                    self._kick_ob_m30_fill(_m30_cold)
                except Exception:
                    _swallow("gui._load_ob_analysis_impl")  # 原裸 pass：计数化（P1-6），行为等价
        # 仓位结构未热：后台预热持仓（按 code 排队、槽位内去重），前端按 struct_pending 快速重拉
        _struct_pending = any((s.get("structure") or {}).get("pending") for s in out["stocks"])
        if _struct_pending:
            out["struct_pending"] = True
            try:
                self._kick_pb_struct_warm([s.get("code") for s in out["stocks"] if s.get("code")])
            except Exception:
                _swallow("gui._load_ob_analysis_impl")  # 原裸 pass：计数化（P1-6），行为等价
        # 2026-12-02 owner：「持仓股的列的显示和建仓信号扫描对齐」——用建仓表同款行构造
        # （`_pool_rows_compute`，与异常监控池/避风港湾同源）给每只持仓补一份 `scan` 行，
        # 前端直接复用建仓表的 池/得分/通过/突破/时机条件 渲染。
        # ⚠️ 不能走 `_pool_rows` 包装：它在冷启动时会持锁 join 后台线程（本文件既有死锁），
        #    在 OB 的后台算里套用会卡住整只表。这里直接单飞后台算 + 60s 内存缓存。
        try:
            _hold = {}
            for s in out["stocks"]:
                _bc = str(s.get("code") or "").split("_")[0]
                if _bc:
                    _hold.setdefault(_bc, str(s.get("name") or _bc))
            if _hold:
                _ck = (str(_today), tuple(sorted(_hold)))
                _mem = getattr(self, "_ob_scan_mem", None)
                _fresh = (_mem and _mem.get("key") == _ck
                          and (_time_mod.time() - float(_mem.get("ts") or 0)) < 60)
                _smap = dict((_mem or {}).get("val") or {}) if _fresh else {}
                if not _fresh and not getattr(self, "_ob_scan_running", False):
                    self._ob_scan_running = True

                    def _bg_scan(_h=dict(_hold), _k=_ck, _d=str(_today)):
                        try:
                            _pay = self._pool_rows_compute(
                                {c: {"name": n} for c, n in _h.items()},
                                _d, "持仓股：与建仓信号扫描同源")
                            self._ob_scan_mem = {
                                "key": _k, "ts": _time_mod.time(),
                                "val": {r.get("code"): r for r in (_pay.get("rows") or [])}}
                        except Exception:
                            _swallow("gui._load_ob_analysis_impl.scan")
                        finally:
                            self._ob_scan_running = False

                    _th.Thread(target=_bg_scan, daemon=True, name="ob-scan").start()
                _miss = 0
                for s in out["stocks"]:
                    s["scan"] = _smap.get(str(s.get("code") or "").split("_")[0])
                    if s["scan"] is None:
                        _miss += 1
                # 只在「首轮还没算完」时短轮询；若算完仍缺（无日线缓存等），别让前端 3s 空转
                if _miss and (getattr(self, "_ob_scan_running", False) or not _mem):
                    out["scan_pending"] = True
        except Exception:
            _swallow("gui._load_ob_analysis_impl.scan")
        return _clean(out)

    # ---------- 入场三层评判（L1/L2/L3建议） ----------
    def load_entry_verdict(self, date=None):
        """候选股入场评判：L1追高风险 + L2缩量支撑 + L3日内共振 → 综合建议。

        返回格式:
        {
          "stocks": [
            {
              "code": "300058",
              "name": "蓝色光标",
              "market_regime": "range_up",
              "market_score": 60,
              "l1": {"status": "✅", "detail": "安全", "risk_score": 0, "threshold": 35},
              "l2": {"status": "✅", "detail": "缩量0.60x", "is_consolidating": True},
              "l3": {"status": "❌", "detail": "放量不足", "resonance": False},
              "verdict": "wait_resonance",
              "action": "等待日内共振",
              "expected_when": "盘中"
            },
            ...
          ]
        }
        """
        try:
            from strategies.universal_precise_entry import batch_check_all_candidates
            from datetime import datetime as dt

            date_str = date or dt.now().strftime("%Y-%m-%d")
            results = batch_check_all_candidates(date_str)

            # 从候选池加载股票名称
            try:
                candidates = _load_json(BASE / "candidates.json", {})
            except:
                candidates = {}

            stocks = []
            for r in results:
                code = r.get("code", "")
                if not code:
                    continue

                # 构建L1状态
                l1_info = r.get("l1", {})
                l1_detail = l1_info.get("detail", "未知")
                l1_risk = l1_info.get("risk_score", 0)
                l1_threshold = l1_info.get("risk_threshold", 35)
                if l1_risk <= l1_threshold:
                    l1_status = "✅"
                elif l1_risk > l1_threshold * 1.5:
                    l1_status = "❌"
                else:
                    l1_status = "⚠️"

                # 构建L2状态
                l2_info = r.get("l2", {})
                l2_is_ok = l2_info.get("is_consolidating", False)
                l2_detail = l2_info.get("detail", "待评估")
                l2_status = "✅" if l2_is_ok else "❌"

                # 构建L3状态
                l3_info = r.get("l3", {})
                l3_is_ok = l3_info.get("resonance", False)
                l3_detail = l3_info.get("detail", "待评估")
                l3_status = "✅" if l3_is_ok else "❌"

                # 生成行动建议和预期时间
                verdict = r.get("verdict", "unknown")
                if verdict == "ready_to_buy":
                    action = "🟢 可以买入"
                    expected_when = "立即"
                elif verdict == "wait_resonance":
                    action = "⏳ 等待日内共振"
                    expected_when = "盘中"
                elif verdict == "wait_consolidation":
                    action = "⏳ 继续缩量巩固"
                    expected_when = "3-5天"
                elif verdict == "wait_cool_down":
                    action = "⏳ 等待冷却"
                    expected_when = "1-3天"
                elif verdict == "avoid_chase":
                    action = "🔴 避免追高"
                    expected_when = "观察"
                else:
                    action = "❓ 未知"
                    expected_when = "-"

                stocks.append({
                    "code": code,
                    "name": candidates.get(code, {}).get("name", code),
                    "market_regime": r.get("market_regime", "unknown"),
                    "market_score": int(r.get("market_score", 0)),
                    "l1": {
                        "status": l1_status,
                        "detail": l1_detail,
                        "risk_score": int(l1_risk),
                        "threshold": int(l1_threshold)
                    },
                    "l2": {
                        "status": l2_status,
                        "detail": l2_detail,
                        "is_consolidating": bool(l2_is_ok)
                    },
                    "l3": {
                        "status": l3_status,
                        "detail": l3_detail,
                        "resonance": bool(l3_is_ok)
                    },
                    "verdict": verdict,
                    "action": action,
                    "expected_when": expected_when
                })

            return _clean({
                "date": date_str,
                "stocks": stocks,
                "summary": {
                    "total": len(stocks),
                    "ready": len([s for s in stocks if s["verdict"] == "ready_to_buy"]),
                    "wait_resonance": len([s for s in stocks if s["verdict"] == "wait_resonance"]),
                    "waiting": len([s for s in stocks if s["verdict"] in ["wait_consolidation", "wait_cool_down"]]),
                    "avoid": len([s for s in stocks if s["verdict"] == "avoid_chase"])
                }
            })
        except Exception as e:
            return _clean({
                "error": f"入场评判失败: {str(e)}",
                "stocks": []
            })

    # ---------- 严重顶背离报警 ----------
    def alert_severe_divergence(self, date=None):
        """严重顶背离告警——已停用（2026-08-19）。

        极值后市确认验证（37只候选池、约3年、1819事件，见 t_io/validation/w35_divergence/
        divergence_验证报告_daily.md）显示：count≥2 顶背离命中率53.4%反而低于无背离基线
        57.8%，告警无区分度、会大量误报，故不再推送飞书/触发独立警报。
        持仓体检表(load_ob_analysis)仍展示顶背离信息，供与超买/趋势组合参考。"""
        return _clean({"alerts": [], "disabled": True})

    # ---------- 个股技术分析弹窗 ----------
    def _min1_days_tencent(self, code):
        """腾讯 mkline m1（640 根≈近 2.6 个交易日）→ {date: DataFrame}（含 amount 估算）。

        2026-12-24 owner：双击日K要的是**分时图**（1 分钟线），不是 5 分钟 K 线。
        腾讯 m1 是盘中唯一实时源（含正在形成的那一分钟），但它只有 640 根，最近 3 个交易日。
        """
        import pandas as pd
        out = {}
        try:
            from core.market_data.tencent_provider import minute_kline
            df = minute_kline(code, "m1", 640)
            if df is None or getattr(df, "empty", True):
                return out
            df = df.copy()
            df["time"] = pd.to_datetime(df["time"], errors="coerce")
            df = df.dropna(subset=["time"])
            for d, sub in df.groupby(df["time"].dt.strftime("%Y-%m-%d")):
                sub = sub.copy()
                if "amount" not in sub.columns or sub["amount"].isna().all():
                    sub["amount"] = (sub["close"].astype(float)
                                     * sub["volume"].astype(float) * 100.0)
                out[str(d)] = sub
        except Exception:
            _swallow("gui._min1_days_tencent")
        return out

    def _min1_day_df(self, code, day, tx_days=None):
        """某一天的 1 分钟分时 → (DataFrame, source)。

        取数顺序：腾讯 mkline m1（近 3 日、盘中含未收盘分钟）→ 通达信本地 .lc1（本机只到
        2026-10-14，可能陈旧，但本地毫秒级）→ tushare 单日 1min（历史深、盘后当日也全）。
        历史日优先满 200 根（完整交易日 241 根）；当日允许盘中部分数据。
        """
        day = str(day)[:10]
        today = datetime.now().strftime("%Y-%m-%d")
        allow_partial = (day >= today)

        def _good(df, partial):
            if df is None or getattr(df, "empty", True):
                return False
            return len(df) >= (20 if partial else 200)

        txd = (tx_days or {}).get(day)
        if _good(txd, allow_partial):
            return txd.copy(), "tencent"
        td = None
        try:
            td = self._tdx_min_df(code, 1, day=day)
        except Exception:
            _swallow("gui._min1_day_df")
        if _good(td, allow_partial):
            return _ensure_amount(td, code), "tdx"
        try:
            ts_code = _min_bars_ts_code(code)
            if ts_code:
                tdf = _fetch_min_bars_day(ts_code, "1min", day)
                if _good(tdf, allow_partial):
                    # tushare stk_mins 的 volume 单位是**股**；本仓分钟帧统一为手（÷100），
                    # 否则 _ensure_amount 的 ×100 会再放大 100 倍（实测 002432 12-22 得 4193 亿）。
                    tdf = tdf.copy()
                    tdf["volume"] = tdf["volume"].astype(float) / 100.0
                    return _ensure_amount(tdf, code), "tushare"
        except Exception:
            _swallow("gui._min1_day_df")
        # 都不完整时，有部分也比完全没有好（腾讯 640 根截断 / 早盘刚开始几分钟）
        if txd is not None and not getattr(txd, "empty", True):
            return txd.copy(), "tencent"
        if td is not None and not getattr(td, "empty", True):
            return _ensure_amount(td, code), "tdx"
        return None, ""

    @staticmethod
    def _min1_series(df, day=None):
        """1 分钟分时帧 → {dates(HH:MM), prices, avg_prices, volumes(手), amounts(元)}。

        只保留连续竞价 09:30~11:30 / 13:00~15:00；均价 = 当日累计成交额 / 累计成交股数。
        """
        import pandas as pd
        out = {"dates": [], "prices": [], "avg_prices": [], "volumes": [], "amounts": []}
        if df is None or getattr(df, "empty", True):
            return out
        d = df.copy()
        d["time"] = pd.to_datetime(d["time"], errors="coerce")
        d = d.dropna(subset=["time"]).sort_values("time")
        d = d.drop_duplicates(subset=["time"])
        if day:
            d = d[d["time"].dt.strftime("%Y-%m-%d") == str(day)[:10]]
        if d.empty:
            return out
        _hm_num = d["time"].dt.hour * 100 + d["time"].dt.minute
        d = d[((_hm_num >= 930) & (_hm_num <= 1130))
              | ((_hm_num >= 1300) & (_hm_num <= 1500))]
        if d.empty:
            return out
        _ca, _cv = 0.0, 0.0
        for _, r in d.iterrows():
            try:
                px = float(r.get("close") or 0)
                vol = float(r.get("volume") or 0)
            except (TypeError, ValueError):
                continue
            if px <= 0:
                continue
            try:
                amt = float(r.get("amount"))
            except (TypeError, ValueError):
                amt = None
            if amt is None or not (amt > 0):
                # 指数/缺 amount 的源用典型价×量近似（腾讯 m1 本就没有 amount 列）
                amt = px * vol * 100.0
            _ca += amt
            _cv += vol * 100.0
            out["dates"].append(r["time"].strftime("%H:%M"))
            out["prices"].append(round(px, 3))
            out["avg_prices"].append(round((_ca / _cv) if _cv > 0 else px, 3))
            out["volumes"].append(round(vol, 2))
            out["amounts"].append(round(amt, 2))
        return out

    def load_day_intraday(self, code, date):
        """**某一天的分时图**（2026-12-24 owner：双击日K弹出分时图 + 当天/昨天量能变化）。

        2026-10-26 初版返回该日 5 分钟 K 线；owner 明确「弹出的应该是分时图，配合当天和
        昨天的量能变化，而不是 5 分钟图」⇒ 改用 1 分钟序列，并附带前一交易日的同分钟序列
        供前端画「累计较昨日」量能对比（口径与多日分时一致）。

        返回：
          dates/prices/avg_prices/volumes/amounts —— 当日 1 分钟分时 + 累计均价
          prev_dates/prev_prices/prev_avg_prices/prev_volumes/prev_amounts —— 前一交易日同分钟
          prev_date/prev_close/last_close —— 昨收（画 0 轴）、当日末价
          source/prev_source —— tencent=腾讯 m1 / tdx=通达信 1min / tushare=单日 1min
        """
        day = str(date)[:10]
        out = {"code": code, "name": code, "date": day, "prev_date": "",
               "available": False, "error": "",
               "dates": [], "prices": [], "avg_prices": [], "volumes": [], "amounts": [],
               "prev_dates": [], "prev_prices": [], "prev_avg_prices": [],
               "prev_volumes": [], "prev_amounts": [],
               "prev_close": None, "last_close": None, "ma": {},
               "source": "", "prev_source": ""}
        _base = str(code or "").split("_")[0]
        if _base[:2].lower() in ("sh", "sz", "bj") and _base[2:].isdigit():
            _base = _base[2:]
        try:
            jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
            _e = jy.get(code) if isinstance(jy.get(code), dict) else {}
            if not _e:
                _e = jy.get(_base) if isinstance(jy.get(_base), dict) else {}
            out["name"] = (_e or {}).get("name") or _base or code
        except Exception:
            _swallow("gui.load_day_intraday")  # 原裸 pass：计数化（P1-6），行为等价

        # ── 日线缓存：前一交易日日期（用于取昨日分时做同分钟对比）+ 当日日线均线 ──
        prev_day, daily_prev_close = "", None
        daily_closes, daily_last_date = [], ""
        try:
            import core.chart_cache as _cc
            _fp = _cc.daily_fp(code)
            _rows = (_load_json(_fp, {}) or {}).get("rows") or []
            _rows = sorted([r for r in _rows if str(r.get("date"))[:10] <= day],
                           key=lambda r: str(r.get("date") or ""))
            if _rows:
                daily_last_date = str(_rows[-1].get("date"))[:10]
                daily_closes = [float(r.get("close") or 0) for r in _rows
                                if r.get("close") not in (None, "")]
            _before = [r for r in _rows if str(r.get("date"))[:10] < day]
            if _before:
                prev_day = str(_before[-1].get("date"))[:10]
                try:
                    daily_prev_close = float(_before[-1].get("close") or 0) or None
                except (TypeError, ValueError):
                    daily_prev_close = None
        except Exception:
            _swallow("gui.load_day_intraday")

        # ── 腾讯 m1（仅近 7 天内查询；更早日期直接走 TDX/tushare）──
        tx_days = {}
        try:
            _age = abs((datetime.now() - datetime.strptime(day, "%Y-%m-%d")).days)
            if _age <= 7:
                tx_days = self._min1_days_tencent(code)
        except Exception:
            _swallow("gui.load_day_intraday")

        df, src = self._min1_day_df(code, day, tx_days)
        if df is None or getattr(df, "empty", True):
            out["error"] = (f"{day} 没有 1 分钟分时数据：腾讯/TDX/tushare 都没取到"
                            f"（权限/交易日/停牌）。可在通达信「盘后数据下载 → 分钟线」补本地 1 分钟档")
            return out
        _s = self._min1_series(df, day)
        if not _s["dates"]:
            out["error"] = f"{day} 的分钟数据为空（非连续竞价时段或无成交）"
            return out
        out.update(_s)
        out["source"] = src
        out["last_close"] = out["prices"][-1] if out["prices"] else None

        # ── 当日日线均线（主图同周期：MA5/13/21/34/55/89/144/233/610）──
        # 口径：日线缓存截至该日（含当日收盘）；当日日线缓存还没落盘时用分时末价补当日。
        try:
            _cl = list(daily_closes)
            if (_cl and daily_last_date != day and day >= datetime.now().strftime("%Y-%m-%d")
                    and out["last_close"]):
                _cl.append(float(out["last_close"]))
            out["ma"] = {str(n): (round(sum(_cl[-n:]) / n, 3) if len(_cl) >= n else None)
                         for n in _CHART_MA_PERIODS}
        except Exception:
            _swallow("gui.load_day_intraday.ma")

        # ── 前一交易日分时（量能同分钟对比的基准）──
        if not prev_day:
            _cand = sorted(str(x) for x in tx_days if str(x) < day)
            if _cand:
                prev_day = _cand[-1]
        out["prev_date"] = prev_day
        if prev_day:
            pdf, psrc = self._min1_day_df(code, prev_day, tx_days)
            if pdf is not None and not getattr(pdf, "empty", True):
                _ps = self._min1_series(pdf, prev_day)
                if _ps["dates"]:
                    out["prev_dates"] = _ps["dates"]
                    out["prev_prices"] = _ps["prices"]
                    out["prev_avg_prices"] = _ps["avg_prices"]
                    out["prev_volumes"] = _ps["volumes"]
                    out["prev_amounts"] = _ps["amounts"]
                    out["prev_source"] = psrc
                    out["prev_close"] = _ps["prices"][-1]
        if out["prev_close"] is None and daily_prev_close:
            out["prev_close"] = round(float(daily_prev_close), 3)
        out["available"] = True
        return out

    def load_stock_chart(self, code, version=None, want_minutes=False, period=None, force=False):
        """日线(本地缓存秒回/网络兜底) → 7 条 MA + MACD/RSI/BOLL → resample 周/月 + 30分/60分
        → 支撑压力。支持带前缀指数代码(sh000001/sz399001 等)。内存缓存：同一标的当日重复用。

        version：前端持有的上一次版本号。若与缓存一致 ⇒ 只回 `{"unchanged": True}`（几百字节），
        不序列化那 300KB payload —— 前端每 10s 轮询一次，这个握手把桥上的传输整个省掉。

        want_minutes（2026-10-06）：**默认 False ⇒ 不取 30/60分**。分钟线只能逐只打 tushare
        （实测 1.6s/周期、无法批量），是日线视图首次打开的主延迟。前端仅在切到 30分/60分 Tab
        时才传 True，日线/周/月视图因此不再被分钟取数阻塞。

        **2026-10-21：want_minutes 在非分钟视图上一律降级为 False。**
        现场（`chart_zoom.log` 15:28:22）：前端在**月线 Tab**上仍传 `wantMin=true`
        （`_wantMinutes()` 只要上一份 payload 带过 min30 就为真），而后端判"period 不是分钟档
        ⇒ 无从知道要哪一档 ⇒ **四档全抓**。这一次重建实测 **12.5s**（min5 3200 + min10 1600
        + min30/60 各 320 根，逐周期取数 + 指标），并发时直接越过前端 20s ⇒ owner 截图里的
        「K线加载失败 … 投递层积压」。日线/周/月视图根本不渲染分钟序列（`strip_minutes` 还会
        把它剥掉）⇒ 在这里收口，任何旧前端/缓存都不再触发全量分钟重建。
        """
        if period is not None and period not in _MIN_PERIODS:
            want_minutes = False

        out = {"code": code, "name": code, "available": False, "error": ""}
        if not hasattr(self, "_stock_chart_cache"):
            self._stock_chart_cache = {}
        cache_key = f"{datetime.now().strftime('%Y-%m-%d')}_{code}"
        # 2026-10-26：`force=True` = 前端「🔄 重读」按钮。跳过内存缓存与 em 磁盘缓存，
        # 直接重读数据源（通达信本地 .day/.lc5、日线缓存），用于用户在通达信下载完
        # 分钟数据后立即看到新图，而不用关窗重开或等 15 分钟 TTL。
        if force:
            self._stock_chart_cache.pop(cache_key, None)
        if (not force) and cache_key in self._stock_chart_cache:
            _ts, _res = self._stock_chart_cache[cache_key]
            # fix P0-15: 盘前缓存的图缺今日K线(最后日期<今天)，或盘中超15分钟 → 重算，避免图停在昨日。
            # 2026-10-04 卡顿修复：原来只看「最后日期<今天」就判 stale ⇒ 周末/假期**每次轮询都全量重建**
            # （实测热路径 2.8s、冷 16.7s，跑在主线程上直接冻界面）。补两道闸：非交易日不可能出新K线；
            # 交易日内也最多 2 分钟重建一次，而不是每 10s 一次。
            _dates = _res.get("period_data", {}).get("daily", {}).get("dates") or []
            _last = str(_dates[-1]) if _dates else ""
            _now = datetime.now()
            _today = _now.strftime("%Y-%m-%d")
            _age = (_now - _ts).total_seconds()
            _new_bar_possible = (_last < _today and _now.weekday() < 5
                                 and _now.strftime("%H:%M") >= "09:30")
            _stale = ((_new_bar_possible and _age > 120)
                      or (_last == _today and _age > 15 * 60))
            # 2026-10-20（owner：日线只显示 40 根）：内存缓存里的日线可能来自**短缓存重建**
            # （40 根）；只要磁盘 payload 有更长的历史就判 stale，强制走 payload/长历史路径。
            if not _stale and len(_dates) < 120:
                try:
                    import core.chart_cache as _cc0
                    _hp = _cc0.load_payload(str(code).split("_")[0]) or {}
                    if len(_hp.get("daily_rows") or []) > len(_dates) * 2:
                        _stale = True
                except Exception:
                    _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价
            if not _stale:
                # want_minutes 但缓存里没有分时（首帧为提速未取）⇒ 落到重建（带分时）。
                # 2026-10-17：**三档都要**（10min 之前因合成 bug 常缺，只查 min30 会命中残缺缓存）。
                # 2026-10-20（加 5 分档）：改成**按当前周期判**。`_payload_to_result` 现在按
                # `keep_minute` 只留当前那一档，用"三档齐全"判会让分钟视图每次都判缺失、白重建。
                _pd = _res.get("period_data") or {}
                _min_keys = ((period,) if period in _MIN_PERIODS
                             else ("min10", "min30", "min60", "min120"))
                _has_min = all(bool(_pd.get(k)) for k in _min_keys)
                if not (want_minutes and not _has_min):
                    _v = _res.get("version")
                    if version is not None and _v is not None and version == _v:
                        return {"code": code, "available": True, "unchanged": True, "version": _v}
                    return _res

        # 东财标的(em前缀)磁盘缓存：K线静态(每日更新)，当日缓存避免东财接口重试
        # ⚠️ force 时跳过 —— 否则「🔄 重读」读到的还是这份当天旧档。
        if str(code).startswith("em") and not force:
            try:
                _em_cache = BASE / "t_io" / "cache" / f"em_kline_{str(code)[2:]}.json"
                if _em_cache.exists():
                    _c = _load_json(_em_cache, None)
                    if _c and _c.get("date") == datetime.now().strftime("%Y-%m-%d") and _c.get("rows"):
                        _cdf = pd.DataFrame(_c["rows"])
                        _cdf["date"] = pd.to_datetime(_cdf["date"])
                        out["name"] = _c.get("name") or code
                        return self._build_chart_from_df(_cdf, out, code)
            except Exception:
                _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价

        code_str = str(code)
        # em前缀 → 东财secid(如 em47.800005=A股平均股价)；sx000000 → 指数；纯6位 → 股票
        is_em = code_str.startswith("em")
        is_index = code_str[:2] in ("sh", "sz", "bj") and code_str[2:].isdigit()
        symbol = code_str if is_index else ("sh" + code_str if code_str[0] in "56" else "sz" + code_str)
        # 2026-08-24: 指数/东财日线磁盘缓存（当日秒回，避免每次网络拉 400 根慢）
        chart_cache_fp = BASE / "t_io" / "cache" / "stock_chart" / f"{code_str}.json"
        if is_index or is_em:
            try:
                if chart_cache_fp.exists():
                    _cc = json.loads(chart_cache_fp.read_text(encoding="utf-8"))
                    if _cc.get("date") == datetime.now().strftime("%Y-%m-%d") and _cc.get("rows"):
                        rows = _cc["rows"]
            except Exception:
                _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价

        # 2026-10-04 cache-first：盘后预下载的「图表 payload」命中则**瞬开**，不走 GM 优先路径
        # （GM 不可达时每次卡满 12s 超时）。miss 时行为完全不变。
        # 2026-10-06：**覆盖指数**（此前 `not is_index` 把指数排除 → 指数每次走网络、且用错取数函数）。
        if not is_em:
            _hit = self._serve_payload_cache(code_str, version, want_minutes,
                                             allow_network=True, period=period)
            if _hit is not None:
                return _hit

        # 本地日线缓存（个股 `{code}.json` / 指数 `index_{code}.json`）
        rows = []
        _df = None
        if not is_em:
            rows = self._daily_rows_cache_first(code_str, allow_network=True)
            # 2026-10-20（owner：「日线只能显示一部分」）：扫描类短窗口（如 _RC_BARS=30）
            # 会给**没有旧缓存**的票写入 30~40 根日线 ⇒ K 线图只画得出这一小段。
            # 这里发现缓存过短就补拉一次长历史，并 merge 回共享缓存（下次直接够用）。
            if rows and not is_index and len(rows) < 120:
                try:
                    _long = self._fetch_daily_bounded(code_str, min_rows=250)
                    if _long is not None and not _long.empty and len(_long) > len(rows):
                        try:
                            from core.chart_cache import write_daily_history
                            write_daily_history(code_str, _long)   # merge，不截短
                        except Exception:
                            _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价
                        rows = [{"date": str(_r.date), "open": float(_r.open),
                                 "close": float(_r.close), "high": float(_r.high),
                                 "low": float(_r.low), "volume": float(_r.volume)}
                                for _r in _long.itertuples(index=False)]
                except Exception:
                    _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价
            if not rows:
                # 北交所：日线四源全不通（memory），`bj_daily.fetch_bj_daily` 逐只重试 8 次 ≈18s
                # ⇒ 卡死主线程。有缓存/payload 的 BJ 码已在上面命中；无缓存则**立即优雅降级**。
                try:
                    from core.market_data.codec import market_of
                    if not is_index and market_of(code_str) == "BJ":
                        out["error"] = "北交所行情源暂不可用（已知受限）"
                        return _clean(out)
                except Exception:
                    _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价
                try:
                    # miss → 带 6s 硬超时，防慢源冻主线程（指数走 index_daily）
                    _df = self._fetch_daily_bounded(code_str)
                    if _df is not None and not _df.empty:
                        for _r in _df.itertuples(index=False):
                            rows.append({"date": str(_r.date), "open": float(_r.open),
                                         "close": float(_r.close), "high": float(_r.high),
                                         "low": float(_r.low), "volume": float(_r.volume)})
                except Exception:
                    rows = []

        # 本地缓存不可用 → 走网络拉 400 根
        if not rows:
            # 2026-10-18：腾讯优先的 bounded 取数**明确返空**（代码不存在/已退市）⇒ 直接失败。
            # 不能再落到下面的 provider（GM 优先）再等 4.5s 限流窗 —— 实测手输错码开图 7~11s，
            # owner 反馈「搜寻后加载特别慢」。超时（_df is None）仍保留原兜底路径。
            if not is_em and _df is not None and getattr(_df, "empty", True):
                out["error"] = "无日线数据（代码可能不存在或已退市）"
                return _clean(out)
            import os as _os, urllib.request as _ur
            for _k in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                       "ALL_PROXY", "all_proxy"]:
                _os.environ.pop(_k, None)
            _os.environ["NO_PROXY"] = "*"

            if is_em:
                # 东财 secid (em47.800005 → 47.800005)，平均股价等腾讯无代码的标的
                # push2his 间歇断连(风控)，重试 8 次，多数 3-6 次内成功
                data = {}
                # 2026-10-26 owner：「平均股价请使用通达信进行读取修复」——卡片已经改读通达信，
                # 点开 K 线却还走东财 push2his（风控时 8 次重试 × 10s 才报「东财拉取日线失败」）。
                # 这里**通达信本地优先**：磁盘读、毫秒级；读不到才退回东财那套重试。
                # 2026-11-22 P1-6：东财请求收编 `http_pool` 共享 keep-alive 会话
                # （原来每次新建 TLS ≈290ms），并加 60s 负缓存：风控/连续失败时 60s 内
                # 不再重试，直接走兜底报错（成功结果本就落当日磁盘缓存，见下）。
                rows = self._tdx_index_rows(code_str)
                _neg_k = f"kline:{code_str}"
                _neg_hit = _em_neg_fresh(_neg_k)
                for _att in range(0 if (rows or _neg_hit) else 8):
                    try:
                        secid = code_str[2:]
                        from core.market_data.http_pool import pooled_get
                        raw = pooled_get(
                            "push2his.eastmoney.com",
                            f"/api/qt/stock/kline/get?secid={secid}"
                            f"&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
                            f"&klt=101&fqt=1&beg=0&end=20500101&lmt=400",
                            10, {"User-Agent": "Mozilla/5.0",
                                 "Referer": "https://quote.eastmoney.com/"},
                            encoding="utf-8", errors="ignore")
                        data = json.loads(raw)
                        klines = (data.get("data") or {}).get("klines") or []
                        if not klines:
                            continue
                        rows = []
                        for item in klines:
                            parts = item.split(",")
                            if len(parts) >= 6:
                                rows.append({
                                    "date": parts[0], "open": float(parts[1]), "close": float(parts[2]),
                                    "high": float(parts[3]), "low": float(parts[4]), "volume": float(parts[5]),
                                })
                        if rows:
                            break
                    except Exception:
                        import time as _t
                        _t.sleep(1)
                if not rows and not _neg_hit:
                    # 本轮真打过仍失败才记负缓存（命中负缓存跳过的轮次不续期，否则永不过期）
                    _em_neg_store(_neg_k)
                if rows:
                    _nm = (data.get("data") or {}).get("name")
                    if not _nm:      # 走的是通达信本地 ⇒ 东财那边没返回，名字从指数板条目取
                        try:
                            from core.board_index import gui_board
                            _nm = next((b["name"] for b in gui_board()
                                        if b.get("symbol") == code_str), None)
                        except Exception:
                            _nm = None
                    out["name"] = _nm or code
                elif not out["error"]:
                    out["error"] = "通达信本地与东财均取不到日线"
                    return out
            else:
                # P1-2 收敛：market_data provider（gm 主源/腾讯兜底）；指数走 index_daily
                from core.market_data import get_provider
                try:
                    _prov = get_provider()
                    if is_index:
                        # 传 end_date ⇒ 不回写共享长历史缓存（防静默截短 index_*.json）
                        df = _prov.index_daily(code, 400, end_date=datetime.now().strftime("%Y-%m-%d"))
                    else:
                        df = _prov.daily(code, 400)
                    rows = []
                    if df is not None and not df.empty:
                        for r in df.itertuples():
                            rows.append({"date": r.date, "open": r.open, "close": r.close,
                                         "high": r.high, "low": r.low, "volume": r.volume})
                except Exception as e:
                    out["error"] = f"拉取日线失败: {e}"
                    return out

        # 2026-08-24: 网络拉取的指数/东财日线写磁盘缓存（当日，下次秒回）
        if rows and (is_index or is_em):
            try:
                chart_cache_fp.parent.mkdir(parents=True, exist_ok=True)
                chart_cache_fp.write_text(
                    json.dumps({"date": datetime.now().strftime("%Y-%m-%d"), "rows": rows},
                               ensure_ascii=False), encoding="utf-8")
            except Exception:
                _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价

        if not rows:
            out["error"] = "无日线数据"
            return out
        if out["name"] == code:
            try:
                jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
                nm = (jy.get(code, {}) or {}).get("name", "") if isinstance(jy.get(code), dict) else ""
                if nm:
                    out["name"] = nm
            except Exception:
                _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价

        try:
            import pandas as pd
            df = pd.DataFrame(rows)
            df["date"] = pd.to_datetime(df["date"])
            df = df.sort_values("date").reset_index(drop=True)
            out = self._build_chart_from_df(
                df, out, code,
                min_frames={} if not want_minutes else None,
                want_min_period=period if want_minutes else None)
        except Exception as e:
            out["error"] = f"计算失败: {e}"
            return out

        result = _clean(out)
        # 东财标的写磁盘缓存（当日有效，避免后续东财接口重试）
        if str(code).startswith("em") and result.get("available"):
            try:
                _em_cache = BASE / "t_io" / "cache" / f"em_kline_{str(code)[2:]}.json"
                _em_cache.write_text(json.dumps({
                    "date": datetime.now().strftime("%Y-%m-%d"),
                    "name": result.get("name"),
                    "rows": rows,
                }, ensure_ascii=False), encoding="utf-8")
            except Exception:
                _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价
        self._cache_chart(cache_key, result)
        # 机会式 payload 落盘（2026-10-06）：任何**真正建完**的图都落一份磁盘 payload，
        # 使非小池码「这次开了、下次（含新会话）瞬开」。后台、失败静默、有 LRU 容量上限。
        if result.get("available") and not is_em:
            try:
                import core.chart_cache as _cc
                # 2026-10-20：**禁止用短图覆盖长 payload**。短日线缓存重建出的 40 根图
                # 一旦落盘，下次打开就永久只剩 40 根（owner「日线只显示一部分」的成因）。
                _old = _cc.load_payload(code_str) or {}
                _old_n = len(_old.get("daily_rows") or [])
                if not (_old_n and len(rows) * 2 < _old_n):
                    _cc.save_payload(code_str, result, rows)
            except Exception:
                _swallow("gui.load_stock_chart")  # 原裸 pass：计数化（P1-6），行为等价
        return result

    # ---------- 盘中实时 K 线（2026-10-17） ----------
    def load_chart_realtime(self, code, period="daily", known_sig=None):
        """**盘中实时补丁**：只重算「当前显示周期」，给 K 线弹窗每 3s 一次地喂新尾。

        为什么必须单开一个入口（而不是让 `load_stock_chart` 自己变实时）——三层闸
        各自都把旧数据钉死了：
          ① tushare `stk_mins` 盘中只回到**上一交易日收盘**（实测 2026-10-14 14:13
             仍止于 10-13 15:00）⇒ 分钟图在盘中是死的；
          ② `_fetch_min_bars` 的内存缓存键是**30 分钟时段**⇒ 即便源是活的也冻半小时；
          ③ 前端版本握手只认 (末日期:根数) ⇒ 当日/当根**价格在动但签名不变**，
             回 `unchanged`、不重画。
        本入口绕开这三层：现取腾讯分钟 K 线（盘中的未收盘根就是实时价）+ 实时快照，
        重算该周期的 MA/MACD/RSI/BOLL/黄金分割，回前端**整段**（几十 KB）。
        前端只替换该周期、保留缩放。

        返回：{available, period, session, ts, quote, series, sig, error}
        `sig` = 末根 (时间:收:根数) —— 前端据此跳过没变化的重绘。
        **永不抛**；任何失败回 available=False（前端保留上一帧）。

        ⚠️ 2026-10-18 改成 **SWR（非阻塞）**：调用线程**零网络、零 pandas**，只做字典读写；
        真正的取数/重算丢到守护线程。原因：GUI 卡死专项里实测本入口在真实进程里要
        **1.5~3.0s**（`gui_slow_calls.log`），而它每 3s 就要投递一次结果 —— pywebview 的
        `evaluate_js` 是串行的，慢 js_api 会把界面投递排队拖死。
        现在：有缓存就立刻回（`stale=true`），没有就回 `warming=true`，前端快速重试。

        2026-10-20（owner：5/10 分要「极其实时」）两处提速：
          · worker 拆**并行两跳**（快照 ∥ 分钟取数）+ 非 10min 档只取 340 根
            ⇒ 实测 min5 365ms → **173ms**、min10 333ms → **224ms**；
          · `known_sig`：前端把已持有的 sig 传上来，没变就**不回 102KB 序列**（实测降到 0.36KB）。
        配合前端 0.5s 轮询 + TTL 0.4s ⇒ 每分钟图约 **2 帧/秒**。
        """
        base = str(code).split("_")[0]
        period = str(period or "daily")
        out = {"code": base, "available": False, "period": period, "session": False,
               "ts": datetime.now().strftime("%H:%M:%S"), "quote": {}, "series": None,
               "sig": "", "error": "", "warming": False, "stale": False}
        if period not in ("daily", "weekly", "monthly") + _MIN_PERIODS:
            out["error"] = f"未知周期: {period}"
            return out
        _fr, _state = self._chart_live_frame(base, period)
        if _state == "fresh":
            return _slim_if_same(_fr, known_sig)   # TTL 内直接回（分钟 0.4s / 日线 1.2s）
        if _state == "stale":                      # 有旧快照：立刻回它，后端在刷新
            _o = dict(_fr)
            _o["stale"] = True
            return _slim_if_same(_o, known_sig)
        out["warming"] = True
        out["session"] = _in_trading_session()
        return out

    def _chart_live_frame(self, base, period):
        """SWR 取帧（**零网络、零 pandas**）：返回 `(frame|None, state)`。

        state: `fresh`（TTL 内，可直接用）/ `stale`（旧帧，已顺手 kick 刷新）/ `warming`（还没有帧）。
        抽出来是为了让**多窗口看盘**（`load_multi_chart`，一次 6 只票）复用它 ——
        否则那 6 个窗口要么各写一份 SWR、要么绕开缓存直接算，两条都会把主线程拖住。
        """
        ck = (base, period)
        _t = _time_mod.time()
        _is_min = str(period).startswith("min")
        _ttl = _CHART_LIVE_TTL_MINUTE if _is_min else _CHART_LIVE_TTL
        _kick = _CHART_LIVE_MIN_KICK_MINUTE if _is_min else _CHART_LIVE_MIN_KICK
        with _CHART_LIVE_LOCK:
            hit = _CHART_LIVE_CACHE.get(ck)
            _st = _CHART_LIVE_STATE.get(ck) or {}
            _running = bool(_st.get("running"))
            _last_kick = float(_st.get("ts") or 0.0)
        if hit and (_t - hit[0]) < _ttl:
            return hit[1], "fresh"
        if not _running and (_t - _last_kick) > _kick:
            with _CHART_LIVE_LOCK:
                _CHART_LIVE_STATE[ck] = {"running": True, "ts": _t}
            _th.Thread(target=self._chart_live_worker, args=(base, period),
                       daemon=True, name=f"chart-live-{base}-{period}").start()
        if hit:
            return hit[1], "stale"
        return None, "warming"

    def open_multi_window(self, codes=None, opts=None):
        """把「多窗口看盘」开成**独立原生窗口**（owner 2026-10-22：要能独立于 GUI 拖动）。

        为什么必须是真窗口：页面内的浮层是 DOM，**拖不出 WebView 的视口**——只能在主窗口
        里面挪（还会被夹在边界内）。要挪到别的显示器、或者让主窗口缩到一角而看盘窗保持大，
        只能开第二个原生窗口。

        实现取巧但零重复：新窗口**加载同一个 index.html**，加载完成后由前端
        `mwEnterWindowMode()` 把界面切进"看盘模式"（隐藏其它 DOM、停掉主界面的轮询、
        让九宫格铺满整个窗口）。图表渲染/选股/刷新全部复用现有代码，不存在第二份实现。

        失败（pywebview 版本不支持运行期建窗等）返回 ok=False，前端自动退回页面内浮层。
        """
        try:
            import webview
        except Exception as e:
            return {"ok": False, "error": f"webview 不可用: {e}"}
        try:
            w = getattr(self, "_mw_window", None)
            if w is not None:
                try:
                    w.show()
                    w.restore()
                    # 2026-11-02：复用窗口不会再触发 loaded ⇒ 主动把开关状态同步过去，
                    # 否则主窗口刚打开的「密集成交区」在看盘窗里还是上次的值。
                    _o = opts if isinstance(opts, dict) else {}
                    if _o:
                        try:
                            import json as _json
                            _eval_js_guarded(w, "_mwApplyOpts && _mwApplyOpts(%s)" % _json.dumps(_o),
                                             "mw-opts")
                        except Exception:
                            _swallow("gui.open_multi_window")  # 原裸 pass：计数化（P1-6），行为等价
                    return {"ok": True, "reused": True}
                except Exception:
                    self._mw_window = None          # 旧窗口已销毁 ⇒ 重建
            entry = Path(__file__).parent / "web" / "index.html"
            # 2026-10-26 owner：「多窗口显示感觉太小了，适当放大」。
            # 原来硬编码 1180×820 —— 比主窗口（1440×920）还小，九宫格每格只剩 ~380×250，
            # K线/量能/MACD 三个窗挤在一起根本看不清。改成按**主屏物理分辨率**铺 94%。
            # ⚠️ 用 physical_* 而不是 width/height：本机 150% 缩放，Screen.width 是逻辑
            #    1280×720、physical 才是 1920×1080，而 create_window 收的是物理像素
            #    （主窗口 1440×920 就是按物理给的）。
            _sw, _sh = 1920, 1080
            try:
                _scr = webview.screens[0]
                _sw = int(getattr(_scr, "physical_width", 0) or _scr.width or _sw)
                _sh = int(getattr(_scr, "physical_height", 0) or _scr.height or _sh)
            except Exception:
                _swallow("gui.open_multi_window")  # 原裸 pass：计数化（P1-6），行为等价
            # 再留出**任务栏 + 标题栏**的余量（按比例算会顶到屏幕边，拖不动）：
            # 实测 1080p 上 0.94 会得到 1015，加上标题栏就出屏了 ⇒ 另加 -120 / -80 的硬约束。
            _mw_w = max(1200, min(int(_sw * 0.94), _sw - 80, 2600))
            _mw_h = max(780, min(int(_sh * 0.94), _sh - 120, 1500))
            # 2026-12-17（GUI 卡顿）：独立看盘窗带 `?mode=multi` ⇒ 前端跳过整套主界面 init()
            # （原来加载同一个 index.html 会先跑一遍 load_day + 全部 10s 轮询，mwEnterWindowMode
            # 停晚了还会再启动一条 live 轮询 ⇒ 主窗口/看盘窗双份桥流量，且看盘窗的 tab 标成 charts）。
            win = webview.create_window(
                "多窗口看盘 (5分K)",
                str(entry) + "?mode=multi",
                js_api=self,
                width=_mw_w,
                height=_mw_h,
                min_size=(900, 620),
            )
            self._mw_window = win

            # 把主窗口当前选的票带过去：独立窗口可能是**另一个 origin**（file:// vs http），
            # localStorage 不通 ⇒ 九格会全是「— 选择标的 —」（2026-10-22 首版实测）。
            _codes = [str(c).split("_")[0] for c in (codes or []) if str(c).strip()][:12]
            # 2026-11-02：前端开关状态（当前只有密集成交区 vp）一并透传，
            # 否则主窗口开了、看盘窗还是默认关（独立窗口是另一个 JS 上下文）。
            _opts = opts if isinstance(opts, dict) else {}

            def _on_loaded():
                try:
                    import json as _json
                    _eval_js_guarded(
                        win,
                        "mwEnterWindowMode && mwEnterWindowMode(%s, %s)"
                        % (_json.dumps(_codes), _json.dumps(_opts)),
                        "mw-enter")
                except Exception:
                    _swallow("gui._on_loaded")  # 原裸 pass：计数化（P1-6），行为等价

            def _on_closed():
                self._mw_window = None

            try:
                win.events.loaded += _on_loaded
                win.events.closed += _on_closed
            except Exception:
                _swallow("gui.open_multi_window")  # 原裸 pass：计数化（P1-6），行为等价
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}

    def close_multi_window(self):
        """关掉独立看盘窗（窗口模式里右上角 × 走这条，而不是隐藏浮层）。"""
        w = getattr(self, "_mw_window", None)
        self._mw_window = None
        if w is None:
            return {"ok": True, "already": True}
        try:
            w.destroy()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}

    def _log_turnover_win(self, msg: str) -> None:
        """成交额独立窗口的留痕（2026-10-27）。

        为什么必须有：这条链的任何失败原本都只是前端 `console.warn`，界面上什么都看不见，
        表现为"点了按钮没反应"——本仓最忌讳的静默失败。写进文件，出问题时能直接看。
        """
        try:
            fp = BASE / "t_io" / "logs" / "turnover_window.log"
            fp.parent.mkdir(parents=True, exist_ok=True)
            with open(fp, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        except Exception:
            _swallow("gui._log_turnover_win")  # 原裸 pass：计数化（P1-6），行为等价

    def open_turnover_window(self):
        """薄壳：js_api 方法**绝不能把 traceback 抛给前端**（前端只会看到"调用失败"，
        真正的异常反而丢了）。这里兜住所有意外异常并落盘，实现见 `_open_turnover_window_impl`。"""
        try:
            return self._open_turnover_window_impl()
        except Exception as e:
            self._log_turnover_win(f"FAIL unexpected: {type(e).__name__}: {e}")
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:150]}"}

    def _open_turnover_window_impl(self):
        """把「两市成交额」开成**独立原生窗口**（owner 2026-10-27：要能拖到另一个显示器）。

        与 `open_multi_window` 同源、同理由：页面内的浮层是 DOM，**拖不出 WebView 视口**，
        也就不可能跨显示器。想要第二个显示器上常驻一张成交额图，只能是第二个原生窗口。

        ⚠️ 与多窗口看盘的一处**关键差异**：那边是"接管整个 App"（停掉主窗口所有轮询、
        铺满屏幕）；这边是**旁挂一个视图**——主 GUI 在主窗口里照常跑，副窗口只管画成交额。
        所以这里用 `?mode=turnover` 让前端**跳过整个 init()**（否则副窗口会白跑一遍
        available_dates / loadAndRender / 全套轮询，把 apiCall 通道和 CPU 都占掉），
        而不是"加载完再切模式"。

        ⚠️ 2026-10-27 实测更正：**不要**用 `screen=` 自动丢到第二块屏。pywebview 会按
        `webview.screens` 的顺序定位，一旦系统枚举出幽灵屏/顺序不合预期，窗口就开在
        **屏幕外**——用户看到的就是"点了没反应"。这里改成固定在主屏可见位置打开，
        跨屏由用户拖过去（原生窗口本来就随便拖）。

        失败返回 ok=False + 原因，前端**把原因显示在界面上**（不再静默退回浮层）。
        """
        try:
            import webview
        except Exception as e:
            self._log_turnover_win(f"FAIL import webview: {type(e).__name__}: {e}")
            return {"ok": False, "error": f"webview 不可用: {e}"}
        w = getattr(self, "_turnover_window", None)
        if w is not None:
            try:
                w.show()
                w.restore()
                self._log_turnover_win("REUSE 已有窗口")
                return {"ok": True, "reused": True}
            except Exception as e:
                self._log_turnover_win(f"旧窗口不可用，重建: {type(e).__name__}: {e}")
                self._turnover_window = None

        entry = Path(__file__).parent / "web" / "index.html"
        self._turnover_loaded = False
        # ① 带 ?mode=turnover：副窗口跳过 init（最省）
        # ② 不带查询串 + loaded 事件切模式：多窗口看盘验证过的兜底路径
        attempts = [
            ("query", str(entry) + "?mode=turnover", True),
            ("loaded", str(entry), False),
        ]
        errs = []
        for name, url, use_query in attempts:
            win = None
            try:
                win = webview.create_window(
                    "两市成交额",
                    url,
                    js_api=self,
                    width=460,             # 只显示三行数字，不需要大窗
                    height=240,
                    min_size=(220, 120),
                )
            except Exception as e:
                errs.append(f"{name}: {type(e).__name__}: {str(e)[:150]}")
                self._log_turnover_win(f"FAIL {name}: {type(e).__name__}: {e}")
                continue
            if win is None:
                errs.append(f"{name}: create_window 返回 None")
                self._log_turnover_win(f"FAIL {name}: create_window 返回 None")
                continue
            self._turnover_window = win
            self._turnover_window_via = name

            def _on_loaded(_w=win, _use_query=use_query):
                self._turnover_loaded = True
                self._log_turnover_win(f"LOADED via={self._turnover_window_via}")
                if not _use_query:     # 兜底路径：加载完再把界面切进成交额模式
                    try:
                        if not _eval_js_guarded(
                                _w, "turnoverEnterWindowMode && turnoverEnterWindowMode()",
                                "turnover-enter"):
                            self._log_turnover_win("evaluate_js 超时/失败（渲染进程可能已僵死）")
                    except Exception as ee:
                        self._log_turnover_win(f"evaluate_js 失败: {ee}")

            def _on_closed():
                self._turnover_window = None
                self._log_turnover_win("CLOSED")

            try:
                win.events.loaded += _on_loaded
                win.events.closed += _on_closed
            except Exception as e:
                self._log_turnover_win(f"事件绑定失败: {type(e).__name__}: {e}")
            self._log_turnover_win(f"OK via={name}")
            return {"ok": True, "via": name}

        msg = " | ".join(errs)[:400]
        self._log_turnover_win(f"FAIL all: {msg}")
        return {"ok": False, "error": msg}

    def turnover_window_status(self):
        """独立成交额窗的自检（前端点完 ⧉ 约 2.5s 后来问一次）。

        `exists` = 后端手里有窗口对象；`loaded` = 页面真的加载完成过。
        两者都要真，否则前端要把原因写在界面上（窗口开在屏幕外/白屏时只能靠这个发现）。
        """
        return {"exists": getattr(self, "_turnover_window", None) is not None,
                "loaded": bool(getattr(self, "_turnover_loaded", False)),
                "via": getattr(self, "_turnover_window_via", "")}

    def close_turnover_window(self):
        """关掉独立成交额窗（窗口模式里右上角 × 走这条，而不是隐藏浮层）。"""
        w = getattr(self, "_turnover_window", None)
        self._turnover_window = None
        if w is None:
            return {"ok": True, "already": True}
        try:
            w.destroy()
            self._log_turnover_win("DESTROY by user")
            return {"ok": True}
        except Exception as e:
            self._log_turnover_win(f"DESTROY FAIL: {type(e).__name__}: {e}")
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}

    # 多日分时（2026-11-25 owner）：上证/科创50/创业板指 · 若干天连排 · 量能对昨日 · 强实时。
    # 服务周期：今日 tail 3s（> 前端 5s 轮询的 0.8×=4s？不，3 ≤ 4 ✓ 拍内去重），
    # 历史 600s 后台单飞；js_api 线程只读内存。
    _INTRADAY_MULTI_MIN_REFRESH = 3.0

    def load_intraday_multi(self, days=5, hist_sig=None, codes=None, labels=None, depths=None):
        """多日分时 + 今日实时尾 → {items, days, warming}（口径见 core.intraday_multi）。

        codes 省略 = 三大指数；K 线窗里点「多日分时」会传该股（如 ["sh600584"]）+ labels。
        """
        try:
            from core import intraday_multi as _im
            return _clean(_im.get_cached(days, hist_sig, codes, labels, depths))
        except Exception:
            _swallow("gui.load_intraday_multi")
            return _clean({"items": {}, "days": days, "warming": True})

    def open_sector_ma_window(self, name="", days=500):
        """把「板块指标」某一板块开成独立原生窗口（`?mode=sector_ma&name=...&days=...`）。

        2026-11-29 owner：双击某格 → 独立窗口最大化查看。窗口复用同一个 pywebview 实例，
        关闭后置 None（同多日分时）；失败返回 ok=False，前端回退为就地放大。
        """
        try:
            import webview
        except Exception as e:
            return {"ok": False, "error": f"webview 不可用: {e}"}
        from urllib.parse import quote as _q
        _nm = str(name or "").strip()
        try:
            _days = max(10, min(int(days or 500), _SECTOR_MA_MAX_DAYS))
        except Exception:
            _days = 500
        w = getattr(self, "_sector_ma_window", None)
        if w is not None:
            try:
                w.show()
                w.restore()
                return {"ok": True, "reused": True}
            except Exception:
                self._sector_ma_window = None
        entry = Path(__file__).parent / "web" / "index.html"
        _url = f"{entry}?mode=sector_ma&days={_days}"
        if _nm:
            _url += "&name=" + _q(_nm)
        try:
            win = webview.create_window(f"板块指标 · {_nm or '板块'}",
                                        _url, js_api=self, width=1180, height=780,
                                        min_size=(720, 480))
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:150]}"}
        self._sector_ma_window = win
        try:
            def _closed():
                self._sector_ma_window = None
            win.events.closed += _closed
        except Exception:
            pass
        return {"ok": True}

    def open_intraday_window(self):
        """把「多日分时」开成独立原生窗口（`?mode=intraday`）；失败返回 ok=False，前端退回浮层。"""
        try:
            import webview
        except Exception as e:
            return {"ok": False, "error": f"webview 不可用: {e}"}
        w = getattr(self, "_intraday_window", None)
        if w is not None:
            try:
                w.show()
                w.restore()
                return {"ok": True, "reused": True}
            except Exception:
                self._intraday_window = None
        entry = Path(__file__).parent / "web" / "index.html"
        try:
            win = webview.create_window("多日分时 · 上证/科创50/创业板指",
                                        str(entry) + "?mode=intraday",
                                        js_api=self, width=1180, height=900,
                                        min_size=(720, 520))
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:150]}"}
        self._intraday_window = win
        try:
            def _closed():
                self._intraday_window = None
            win.events.closed += _closed
        except Exception:
            pass
        return {"ok": True}

    def close_intraday_window(self):
        """关掉独立多日分时窗（窗口模式里 × 走这条）。"""
        w = getattr(self, "_intraday_window", None)
        self._intraday_window = None
        if w is None:
            return {"ok": True, "already": True}
        try:
            w.destroy()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}

    def load_multi_chart(self, codes, period="min5", tail=90, known_sigs=None):
        """**多窗口看盘**：一次给多只票的实时尾。

        ⚠️ 2026-10-21 改走 `_mw_frame`（**多窗口专用轻量帧**），不再复用单图的 SWR。
        原因：单图实时尾现在建立在「3 个月深档」（近 3000 根）上，实测约 **1s/只**；
        六宫格 6 只并发全卡在 GIL 上 ⇒ 一帧要好几十秒，owner 看到的就是
        「K 线几乎不更新」。细胞只要 ~48 根，深档对它纯属浪费。

        · 单次最多 12 只（防误传整池）；**永不抛**。
        """
        items = []
        _tail = max(20, int(tail or 90))
        # 2026-11-04：周期可选 5/10/30/60 分钟（非法值回落 min5）
        _p = period if period in self._MW_PERIODS else "min5"
        if not isinstance(known_sigs, dict):
            known_sigs = {}
        # 2026-12-14 owner：「多窗口价格更新太慢」——价格不再等 K 线帧（帧 TTL 4.6s ⇒
        # 实际约 8s 才换一个数）。这里加**快速价格通道**：每拍读进程内最新快照缓存
        # （后台刷新写入，包含个股与指数）+ QuoteBus 共享档兜底；盘中展示允许 15s 旧值，
        # 但超过 1.5s（< 前端 2s 轮询）即触发后台单飞刷新（js_api 线程零网络，铁律②）。
        # 2026-12-21 owner「能不能再快些」：前端 4s→2s；后台刷新写本地快照，下一拍
        # 立即显示新价，不再受 K 线帧 TTL 限制；指数用 _fetch_live_quote 同步进同一快照。
        _all_codes = [str(c).split("_")[0].strip() for c in (codes or [])[:12]]
        _all_codes = [c for c in _all_codes if c]
        try:
            _in_sess = bool(_in_trading_session())
        except Exception:
            _in_sess = False
        _fast_q = {}
        _now_q = _time_mod.time()
        _display_age = _MW_QUOTE_DISPLAY_AGE if _in_sess else 300.0
        try:
            with Api._MW_LIVE_Q_LOCK:
                _local_q = dict(Api._MW_LIVE_Q)
            for c in _all_codes:
                ent = _local_q.get(c)
                if ent and (_now_q - float(ent[0] or 0.0)) <= _display_age:
                    _fast_q[c] = dict(ent[1] or {})
            _peek_q = None
            try:
                from core.market_data.quote_bus import peek_quotes as _peek_q
            except Exception:
                _peek_q = None
            _bus_codes = [c for c in _all_codes if not _index_code(c)]
            _bus_age = _MW_QUOTE_FRESH_AGE if _in_sess else 300.0
            _fresh_q = {}
            if _peek_q is not None and _bus_codes:
                try:
                    _fresh_q = _peek_q(_bus_codes, max_age_sec=_bus_age) or {}
                except Exception:
                    _fresh_q = {}
                for _c, _q in _fresh_q.items():
                    if _c not in _fast_q and isinstance(_q, dict):
                        _fast_q[_c] = _q
            if _in_sess:
                _stale_codes = []
                for _c in _all_codes:
                    _ent = _local_q.get(_c)
                    _fresh_local = bool(
                        _ent and (_now_q - float(_ent[0] or 0.0)) <= _MW_QUOTE_FRESH_AGE)
                    if _index_code(_c):
                        if not _fresh_local:
                            _stale_codes.append(_c)
                    elif (not _fresh_local) and not ((_fresh_q.get(_c) or {}).get("price")):
                        _stale_codes.append(_c)
                if _stale_codes:
                    self._kick_mw_quote_refresh(_stale_codes)
        except Exception:
            _fast_q = {}
        for c in (codes or [])[:12]:
            _c = str(c).split("_")[0].strip()
            if not _c:
                continue
            try:
                fr, st = self._mw_frame(_c, _p)
                if not fr:
                    # 首帧还在后台取（warming）也要带名称：手输的票第一拍就显示名称，别先闪代码。
                    # 2026-12-14：价格走快速通道先给（首开窗口时价格不必等 K 线帧）。
                    _wq = _fast_q.get(_c) or {}
                    _witem = {"code": _c, "ok": False, "warming": True,
                              "name": self._instrument_name(_c)}
                    if _wq.get("price"):
                        try:
                            _witem["quote"] = {"price": round(float(_wq["price"]), 3),
                                               "change_pct": round(float(_wq.get("pct") or 0.0), 2)}
                        except (TypeError, ValueError):
                            pass
                    items.append(_witem)
                    continue
                _at = lambda a: (a[-_tail:] if isinstance(a, list) else a)   # noqa: E731
                _q = dict(fr.get("quote") or {})
                # 快速价格通道覆盖（只盖价格三列，其余字段沿用帧内快照）
                _bq = _fast_q.get(_c) or {}
                if _bq.get("price"):
                    try:
                        _q["price"] = round(float(_bq["price"]), 3)
                        if _bq.get("pct") is not None:
                            _q["change_pct"] = round(float(_bq["pct"]), 2)
                        if _bq.get("pre_close"):
                            _q["pre_close"] = _bq["pre_close"]
                    except (TypeError, ValueError):
                        pass
                _item = {
                    "code": _c, "ok": bool(fr.get("dates")),
                    "stale": st == "stale",
                    "sig": fr.get("sig") or "",
                    "name": self._instrument_name(_c),
                    "quote": _q,
                    # 日线 MA5/13/21/34/55 参考线：**只在 5/10/15 分格子里画**
                    # （2026-11-25 owner：30/60/日/周 不需要这些"当日 5/13/21 等均线"）
                    # 2026-12-16 owner：多窗口新增 15 分钟档，沿用短周期口径（日线 MA 参考线）
                    "dma": (self._daily_ma_bundle(_c, _q.get("price"))
                            if _p in ("min5", "min10", "min15") else {}),
                    # 日线 MA5「走平上翘」标记（2026-11-26 owner：多窗口要能看出来）
                    "ma5flag": self._ma5_flag(_c, _q.get("price")),
                    # 支撑/压力位（同单图同一个 `_calc_support_resistance`）
                    "levels": self._daily_levels(_c),
                    # 买卖点（券商成交台账）—— 裁到本格窗口内，前端按 5 分钟桶归位
                    "trades": self._mw_trades(_c, fr.get("dates")),
                }
                # 2026-11-05：前端已持有同一帧（sig 相同）⇒ **不回序列**（每格 ~30KB × 6 格）。
                # pywebview 的 evaluate_js 是串行的，静止时反复搬同样的 100KB+ 会把返回通道堵死。
                if known_sigs and str(known_sigs.get(_c) or "") == str(fr.get("sig") or ""):
                    _item["unchanged"] = True
                else:
                    _item["series"] = {
                        "dates": _at(fr.get("dates")), "ohlc": _at(fr.get("ohlc")),
                        "volume": _at(fr.get("volume")), "amount": _at(fr.get("amount")),
                        "ma5": _at(fr.get("ma5")),
                        # 量差·昨日（2026-11-25）：**别漏**——前端没有它就只能退回"120 根内自算"，
                        # 显示区第一天会因找不到前一日基准而整段空白（owner 截图实报）
                        "voldiff": _at(fr.get("voldiff")),
                        # 本周期斐波那契均线 5/13/21/34/55（2026-11-20；**别漏**：这里曾只拷
                        # ma5/macd 的白名单，`_mw_compute` 新加的 mas/rsi 因此到不了前端）
                        "mas": [_at(a) for a in (fr.get("mas") or [])],
                        # 与 mas 同序的周期表（日线窗口第 6 条是 610；旧帧缺省则前端按 5 条兜底）
                        "ma_periods": list(fr.get("ma_periods") or []),
                        # MACD 三条线也要按 tail 截齐（2026-10-21 owner：多窗口要 MACD）
                        "macd": {k: _at(v) for k, v in (fr.get("macd") or {}).items()},
                        # RSI 6/12/24（2026-11-20 owner：多窗口要 RSI）
                        "rsi": {k: _at(v) for k, v in (fr.get("rsi") or {}).items()},
                    }
                items.append(_item)
            except Exception as e:
                items.append({"code": _c, "ok": False,
                              "error": f"{type(e).__name__}: {str(e)[:60]}"})
        return {"items": items, "period": _p}

    # 多窗口快速价格通道：后台单飞批量刷 QuoteBus/本地快照（2026-12-14）。
    # 2026-12-21：min 间隔 2s→1.0s，配合前端 2s 轮询；个股走 QuoteBus，指数走已有
    # 带前缀的 _fetch_live_quote，结果统一写入进程内鲜价缓存供下一拍展示。
    _MWQ_LOCK = threading.Lock()
    _MWQ_RUN: dict = {"running": False, "ts": 0.0}
    _MW_LIVE_Q_LOCK = threading.Lock()
    _MW_LIVE_Q: dict = {}

    def _kick_mw_quote_refresh(self, codes):
        """后台单飞批量刷快速价格缓存（js_api 线程零网络，铁律②）。"""
        if not codes:
            return
        now = _time_mod.time()
        with Api._MWQ_LOCK:
            if Api._MWQ_RUN["running"] or (now - float(Api._MWQ_RUN.get("ts") or 0.0)) < _MW_QUOTE_MIN_INTERVAL:
                return
            Api._MWQ_RUN["running"] = True
            Api._MWQ_RUN["ts"] = now

        def _bg(_cs=list(codes)):
            try:
                _stock, _idx = [], []
                for _c in _cs:
                    (_idx if _index_code(_c) else _stock).append(_c)
                _got = {}
                if _stock:
                    try:
                        from core.market_data.quote_bus import get_quotes as _gq
                        _res = _gq(_stock, max_age_sec=0.0) or {}
                        for _c, _q in _res.items():
                            if isinstance(_q, dict) and _q.get("price"):
                                _got[str(_c)] = {"price": _q.get("price"),
                                                 "pct": _q.get("pct"),
                                                 "pre_close": _q.get("pre_close")}
                    except Exception:
                        _swallow("gui._kick_mw_quote_refresh")
                for _c in _idx:
                    try:
                        _q = self._fetch_live_quote(_c) or {}
                    except Exception:
                        _q = {}
                    if isinstance(_q, dict) and _q.get("price"):
                        _got[_c] = {"price": _q.get("price"),
                                    "pct": _q.get("change_pct"),
                                    "pre_close": _q.get("pre_close")}
                if _got:
                    _ts = _time_mod.time()
                    with Api._MW_LIVE_Q_LOCK:
                        for _c, _q in _got.items():
                            Api._MW_LIVE_Q[_c] = (_ts, _q)
                        if len(Api._MW_LIVE_Q) > 200:
                            _cut = sorted(
                                Api._MW_LIVE_Q.items(),
                                key=lambda kv: float((kv[1] or (0,))[0] or 0.0),
                                reverse=True)
                            Api._MW_LIVE_Q.clear()
                            Api._MW_LIVE_Q.update(dict(_cut[:120]))
            except Exception:
                _swallow("gui._kick_mw_quote_refresh")
            finally:
                with Api._MWQ_LOCK:
                    Api._MWQ_RUN["running"] = False
        threading.Thread(target=_bg, daemon=True, name="mw-quote-refresh").start()

    def _mw_trades(self, code, dates):
        """该 code 的成交行，**裁到九宫格窗口内**（只画最近 48 根 5 分 K）。

        台账本身按 mtime 缓存（见 `_chart_trades`），这里只是过滤 + 截断，零 IO。
        """
        try:
            if not dates:
                return []
            _from = str(dates[0])[:10]
            _t = _chart_trades(code) or []
            _out = [x for x in _t if str((x or {}).get("ts") or "")[:10] >= _from]
            return _out[-200:]
        except Exception:
            return []

    # 2026-11-25 owner：「多窗口看盘要支持日线、周线」
    # 2026-12-16 owner：「多窗口看盘中 支持15分钟图」→ 加 min15（腾讯原生 m15）
    _MW_PERIODS = ("min5", "min10", "min15", "min30", "min60", "min120", "day", "week")

    def _mw_frame(self, code, period="min5"):
        """多窗口专用的**轻量帧**（SWR 取）：返回 `(frame|None, state)`。

        2026-11-04 owner：「窗口看盘可以选择 5 分钟 / 30 分钟 / 60 分钟」——
        缓存键必须带周期（`code|period`），否则切周期会命中上一个周期的帧。

        只算 K 线 / MA5 / 成交额，**不碰** MACD/RSI/BOLL/黄金分割/深档 ——
        细胞只有 1/6 屏宽，48 根就够，深档的代价（~1s/只 × 6 只并发）直接把它拖成"不动"。
        TTL 见 `_MW_TTL`（4.6s；现价由前端 2s 轮询的快速价格通道刷新，K 线帧仍按 4.6s 隔拍重算）。
        """
        _c = str(code).split("_")[0]
        _p = period if period in self._MW_PERIODS else "min5"
        _k = f"{_c}|{_p}"
        _now = _time_mod.time()
        _ttl = _mw_ttl_now()
        with _MW_LOCK:
            hit = _MW_CACHE.get(_k)
            _run = bool(_MW_RUN.get(_k))
        if hit is not None and (_now - hit[0]) < _ttl:
            return hit[1], "fresh"
        if not _run:
            with _MW_LOCK:
                _MW_RUN[_k] = True
            _th.Thread(target=self._mw_worker, args=(_c, _p), daemon=True,
                       name=f"mw-{_c}-{_p}").start()
        if hit is not None:
            return hit[1], "stale"
        return None, "warming"

    def _mw_worker(self, code, period="min5"):
        _k = f"{str(code).split('_')[0]}|{period}"
        try:
            with _MW_SEM:                       # 2026-12-16：多窗口计算全局并发 ≤4
                fr = self._mw_compute(code, period)
            if fr:
                with _MW_LOCK:
                    if len(_MW_CACHE) > 200:
                        _MW_CACHE.clear()
                    _MW_CACHE[_k] = (_time_mod.time(), fr)
        except Exception as e:
            print(f"[WARN] [多窗口] {code}({period}) 取帧失败: {type(e).__name__}: {str(e)[:120]}")
        finally:
            with _MW_LOCK:
                _MW_RUN[_k] = False

    def _mw_compute(self, code, period="min5"):
        """轻量帧本体：腾讯 m5 尾（340 根，含未收盘根=实时）→ 最近 120 根 + MA5 + MACD + 成交额。

        ⚠️ MACD 在**完整 340 根**上算完再截尾，不能只喂 120 根：EMA12/26 的头几十根
        严重受种子影响，只给 120 根会让 MACD 与单图对不上。截尾只切数组、不重算。
        """
        # ⚠️ 直接用**腾讯 m5 尾 340 根**，不走 `_fetch_min_df`：后者会再跟「3 个月深档」
        # （近 3000 行）做一次 concat+去重，而九宫格每格只要 120 根 —— 实测白烧 ~80ms/只/轮。
        # 340 根也够 MACD 收敛（EMA26 的 3 倍预热期 ≈ 78 根），与单图逐位一致（见测试）。
        if period in ("day", "week"):
            # 日线/周线（2026-11-25 owner）：日线走腾讯优先的 `_fetch_daily_bounded`（带磁盘缓存），
            # 周线 = 日线按"周五收盘"重采样（开=首、高=max、低=min、收=末、量=求和）。
            _c0 = str(code).split("_")[0]
            # 腾讯日线只认 6 位码；指数要带 sh/sz 前缀（`_fetch_daily_bounded` 内部据此走 index_daily）
            _arg = _c0 if _index_code(_c0) else (
                _c0[2:] if _c0[:2].lower() in ("sh", "sz", "bj") else _c0)
            df = self._fetch_daily_bounded(_arg, min_rows=600)
            if (df is None or getattr(df, "empty", True)) and _index_code(_c0):
                # 指数日线兜底：GM 终端离线 + 腾讯 fqkline 被 WAF 501 时，
                # `_fetch_daily_bounded` 会整条空 ⇒ 直接读本地共享缓存 index_shXXXXXX.json
                try:
                    import json as _json2
                    import pandas as _pd0
                    _fp0 = BASE / "t_io" / "cache" / "daily_kline" / f"index_{_c0}.json"
                    _rows0 = (_json2.loads(_fp0.read_text(encoding="utf-8")) or {}).get("rows") or []
                    if _rows0:
                        df = _pd0.DataFrame(_rows0)
                except Exception:
                    pass
            if df is None or getattr(df, "empty", True):
                return None
            # 2026-12-22：日线窗口要出 MA610（≥610 根）。指数路径 `_fetch_daily_bounded`
            # 只取 400 根 ⇒ 用本地长历史（index_shXXXXXX.json）兜底，避免指数 610 线恒缺。
            if period == "day" and len(df) < 611:
                try:
                    _dfp = (BASE / "t_io" / "cache" / "daily_kline" /
                            (f"index_{_c0.lower()}.json" if _index_code(_c0) else f"{_c0}.json"))
                    _drows = (json.loads(_dfp.read_text(encoding="utf-8")) or {}).get("rows") or []
                    if len(_drows) > len(df):
                        import pandas as _pd_long
                        df = _pd_long.DataFrame(_drows)
                except Exception:
                    pass
            try:
                import pandas as _pd
                d0 = df.copy()
                d0["time"] = _pd.to_datetime(d0["date"])
                if period == "week":
                    # 按自然周（周五收）聚合；标签用该周**最后一个实际交易日**
                    # （resample 的 W-FRI 会标成周五，遇节假日/未收盘那周会与真实日期不符）
                    d0["_wk"] = d0["time"].dt.to_period("W-FRI")
                    g = d0.groupby("_wk")
                    agg = g.agg(open=("open", "first"), high=("high", "max"),
                                low=("low", "min"), close=("close", "last"),
                                volume=("volume", "sum"), date=("date", "last"))
                    d0 = agg.reset_index(drop=True)
                    d0["time"] = _pd.to_datetime(d0["date"])
                else:
                    d0["date"] = d0["time"].dt.strftime("%Y-%m-%d")
                df = d0[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)
            except Exception:
                return None
        else:
            _freq = {"min5": "5min", "min10": "10min", "min15": "15min", "min30": "30min",
                     "min60": "60min", "min120": "120min"}.get(period, "5min")
            df = _fetch_min_bars_tencent(code, _freq)
            if (df is None or getattr(df, "empty", True)) and period == "min15":
                # 腾讯 m15 偶发空 → 用 m5 尾按交易时段 3 根合成 15 分钟兜底（仍含实时根）
                _d5 = _fetch_min_bars_tencent(code, "5min")
                if _d5 is not None and not getattr(_d5, "empty", True):
                    df = _resample_min_bars(_d5, 15)
            if df is None or getattr(df, "empty", True):
                df = self._fetch_min_df(code, period if period in self._MW_PERIODS else "min5")
            if df is None or getattr(df, "empty", True):
                return None
        _closes_all = [float(x) for x in df["close"].astype(float).values]
        _dif, _dea, _hist = _ema_macd(_closes_all)
        n = len(df)
        # 量差（对昨日同一时刻，2026-11-25 owner：「前一天的也要显示」）：
        # 必须用**完整 340 根**里的前一日做基准 —— 只用截尾后的 120 根时，第一天找不到前一日
        # ⇒ 那一整天的量差全是空的。
        _is_idx = _index_code(code)
        _dates_all = [str(x)[:16] for x in df["time"].astype(str).values]
        _vol_all = [float(v) for v in df["volume"]]
        _amt_all = (None if _is_idx else [
            round(((float(h) + float(l) + float(c)) / 3.0) * float(v) * 100.0)
            for h, l, c, v in zip(df["high"], df["low"], df["close"], df["volume"])])
        _metric_all = _vol_all if _is_idx else _amt_all
        _day_hh = [(d[:10], d[11:16]) for d in _dates_all]
        _prev_same = {}
        _days_seen = []
        for _i, (_d0, _h0) in enumerate(_day_hh):
            if not _days_seen or _days_seen[-1] != _d0:
                _days_seen.append(_d0)
            _prev_same[(_d0, _h0)] = _i
        _prev_day = {}
        for _k, _d0 in enumerate(_days_seen):
            _prev_day[_d0] = _days_seen[_k - 1] if _k > 0 else None
        df = df.tail(120).reset_index(drop=True)
        _cut = max(0, n - 120)
        _closes = _closes_all[_cut:]
        # RSI 6/12/24（2026-11-20 owner：多窗口也要 RSI）。
        # 真相源 = `analysis.indicators.wilder_rsi`（与单图/持仓表同一实现）；在**完整 340 根**上
        # 算完再截尾，和 MACD 同一纪律（只喂 120 根会让长周期 RSI 的种子段偏掉）。
        try:
            import pandas as _pd
            from analysis.indicators import wilder_rsi as _wilder_rsi
            _cs = _pd.Series(_closes_all, dtype="float64")
            _rsi = {}
            for _p in (6, 12, 24):
                _arr = _wilder_rsi(_cs, _p).tolist()
                _rsi[f"rsi{_p}"] = [None if (x is None or x != x) else round(float(x), 2)
                                    for x in _arr[_cut:]]
        except Exception:
            _rsi = {}
        # 2026-11-20 owner：多窗口 K 线的本周期均线也改斐波那契（5/13/21/34/55）。
        # 与单图同口径：在**完整 340 根**上算再截尾（截尾只切数组、不重算）。
        _ma_periods = [5, 13, 21, 34, 55]
        _mas = []
        for _n in _ma_periods:
            _arr = []
            for i in range(len(_closes_all)):
                w = _closes_all[max(0, i - _n + 1): i + 1]
                _arr.append(round(sum(w) / len(w), 3) if len(w) == _n else None)
            _mas.append(_arr[_cut:])
        # 2026-12-22 owner：「多窗口看盘，要能显示610日均线」⇒ 日线窗口的本周期均线
        # 额外加 MA610；周线/分钟周期不塞（周线 610 周≈12 年无数据，且格子会太乱）。
        if period == "day":
            _ma_periods.append(610)
            _a610 = [None] * len(_closes_all)
            _ln = len(_closes_all)
            if _ln >= 610:
                _s = sum(_closes_all[:610])
                _a610[609] = round(_s / 610.0, 3)
                for _i in range(610, _ln):
                    _s += _closes_all[_i] - _closes_all[_i - 610]
                    _a610[_i] = round(_s / 610.0, 3)
            _mas.append(_a610[_cut:])
        _ma5 = _mas[0]
        # 指数不算成交额（点位 × 量没有意义，实测上证 5 分钟会算出 2.7 万亿）⇒ 交给前端回落成交量
        _amt = None if _index_code(code) else [
            round(((float(h) + float(l) + float(c)) / 3.0) * float(v) * 100.0)
            for h, l, c, v in zip(df["high"], df["low"], df["close"], df["volume"])]
        _dates_out = [str(x)[:16] for x in df["time"].astype(str).values]
        # 逐根量差 → 按日累计（零轴上下红/绿面积），单位与上面的 amount/volume 一致
        _voldiff = []
        _cum = 0.0
        _cur_day = ""
        _has_prev = False
        for _k2, _d2 in enumerate(_dates_out):
            _day2, _hh2 = _d2[:10], _d2[11:16]
            if _day2 != _cur_day:
                _cum, _has_prev, _cur_day = 0.0, False, _day2
            _pd2 = _prev_day.get(_day2)
            _j = _prev_same.get((_pd2, _hh2)) if _pd2 else None
            _v2 = _metric_all[_cut + _k2]
            if _j is not None and _v2 is not None:
                _pv2 = _metric_all[_j]
                if _pv2 is not None:
                    _has_prev = True
                    _cum += float(_v2) - float(_pv2)
            _voldiff.append(round(_cum, 3) if _has_prev else None)
        _close_last = float(df["close"].iloc[-1])
        # 版本签名（2026-11-05）：末根 (时间:收:根数)。与单图 `load_chart_realtime` 同一约定——
        # 前端把它传回来，没变就**不回序列**，省掉每格 ~30KB × 6 格过桥的串行 evaluate_js。
        _sig = f"{_dates_out[-1] if _dates_out else ''}|{_close_last:.3f}|{len(_dates_out)}"
        return {
            "sig": _sig,
            "dates": _dates_out,
            "ohlc": [[round(float(o), 3), round(float(c), 3), round(float(lo), 3),
                      round(float(hi), 3)]
                     for o, c, lo, hi in zip(df["open"], df["close"], df["low"], df["high"])],
            "volume": [round(float(v)) for v in df["volume"]],
            # 量差（按日累计，单位与 amount/volume 一致）：与「多日分时」同款口径
            "voldiff": _voldiff,
            "amount": _amt,
            "ma5": _ma5,
            # 本周期斐波那契均线 5/13/21/34/55（日线窗口另含 610）
            "mas": _mas,
            "ma_periods": _ma_periods,
            # RSI 6/12/24（Wilder，与单图同源）
            "rsi": _rsi,
            # MACD（2026-10-21 owner：多窗口也要 MACD）—— 与单图同口径 EMA12/26/9，hist 取 (DIF-DEA)×2
            "macd": {"dif": [round(x, 4) for x in _dif[_cut:]],
                     "dea": [round(x, 4) for x in _dea[_cut:]],
                     "hist": [round(x, 4) for x in _hist[_cut:]]},
            "quote": self._fetch_live_quote(code) or {},
        }

    def _instrument_name(self, code):
        """6 位码 → 名称（本地名表，600s 缓存）。取不到回空串，前端就显示代码。"""
        try:
            return str(self._instrument_names().get(str(code).split("_")[0]) or "")
        except Exception:
            return ""

    _IDX_DAILY_KICK = {"last": {}, "lock": threading.Lock()}

    def _kick_index_daily_refresh(self, sym):
        """指数日线缓存落后/缺失时，后台补一次（2026-11-23）。

        `_daily_ma_bundle` 只读磁盘缓存（js_api 线程零网络），但指数缓存由
        `facade.index_daily(end_date=None)` 才回写，不少指数停在几天~几月前
        （实测 399006 停 11-17、000905 停 09-28、000016/899050 无档）⇒ 多窗口的
        「日线均线」参考值整体失真。这里只在**发现落后**时 kick 一次（每码 10 分钟最多一次），
        后台线程补完下一拍自然变新——不阻塞调用方，符合"js_api 线程零同步网络"。
        """
        now = _time_mod.time()
        k = str(sym)
        with self._IDX_DAILY_KICK["lock"]:
            if now - float(self._IDX_DAILY_KICK["last"].get(k) or 0.0) < 600:
                return
            self._IDX_DAILY_KICK["last"][k] = now

        def _go():
            try:
                from core.market_data.facade import get_provider
                get_provider().index_daily(k, days=800, end_date=None)
            except Exception:
                _swallow("gui._go")  # 原裸 pass：计数化（P1-6），行为等价

        threading.Thread(target=_go, daemon=True, name=f"idx-daily-{k}").start()

    def _ma5_flag(self, code, price=None):
        """日线 MA5「走平上翘」判定（2026-11-26 owner；口径按 603667 实盘校正过）。

        口径（本地日线缓存，零网络；60s 记忆）：
          · MA5 = (前 4 个完成日收盘 + 当日现价) / 5；
          · **走平**：最近 4 个完成日的 MA5 极差 / 均值 ≤ 1.5%
            （原先取 5 个完成日且阈值 0.6%，会把"刚跌完刚开始横"误判成不平 —— 603667 实报）；
          · **上翘**：今日 MA5 斜率 ≥ +0.15%/日，且此前 3 日的 MA5 净变化 ≤ +2.0%
            （即"之前基本是平的/微升，今天开始翘"）。
          · 返回 state ∈ {flat_turn_up, flat, up, down, ""} + ma5/slope1/flat_range（tooltip 用）。
        """
        try:
            _c = str(code).split("_")[0]
            _now = _time_mod.time()
            _memo = getattr(self, "_ma5flag_memo", None)
            if _memo is None:
                _memo = self._ma5flag_memo = {}
            _hit = _memo.get(_c)
            if _hit is not None and (_now - _hit[0]) < 60:
                return _hit[1]
            import core.chart_cache as _cc
            df = _cc.load_daily_display(_c)
            if df is None or getattr(df, "empty", True):
                return {}
            _dates = [str(x)[:10] for x in df["date"].astype(str).values]
            _cl = [float(x) for x in df["close"].astype(float).values]
            _today = datetime.now().strftime("%Y-%m-%d")
            if _dates and _dates[-1] == _today:
                _dates, _cl = _dates[:-1], _cl[:-1]     # 今天用现价，不用缓存里的半成品
            if len(_cl) < 10:
                return {}
            # 完成日的 MA5 序列（不含今天）
            _ma5c = [sum(_cl[i - 4:i + 1]) / 5.0 for i in range(4, len(_cl))]
            if len(_ma5c) < 4:
                return {}
            _px = float(price) if price else _cl[-1]
            _today_ma5 = (sum(_cl[-4:]) + _px) / 5.0
            _prev4 = _ma5c[-4:]                          # 最近 4 个完成日 MA5
            _avg = sum(_prev4) / len(_prev4)
            _flat_range = (max(_prev4) - min(_prev4)) / _avg * 100 if _avg > 0 else 999.0
            _slope1 = ((_today_ma5 - _ma5c[-1]) / _ma5c[-1] * 100) if _ma5c[-1] else 0.0
            _slope3_prev = ((_ma5c[-1] - _ma5c[-4]) / _ma5c[-4] * 100) if _ma5c[-4] else 0.0
            _FLAT = 2.0       # 走平：最近 4 根 MA5 振幅 ≤2.0%（603667 实盘校正）
            _UP = 0.15        # 上翘：今日斜率 ≥0.15%/日
            _PRE3 = 2.0       # 上翘前提：之前 3 日净变化 ≤2.0%（基本平）
            if _flat_range <= _FLAT and _slope1 >= _UP and _slope3_prev <= _PRE3:
                _state = "flat_turn_up"
            elif _flat_range <= _FLAT and abs(_slope1) < _UP:
                _state = "flat"
            elif _slope1 >= _UP:
                _state = "up"
            elif _slope1 <= -_UP:
                _state = "down"
            else:
                _state = ""
            out = {"state": _state, "ma5": round(_today_ma5, 3),
                   "slope1": round(_slope1, 3), "flat_range": round(_flat_range, 3),
                   "slope3_prev": round(_slope3_prev, 3)}
            _memo[_c] = (_now, out)
            return out
        except Exception:
            _swallow("gui._ma5_flag")
            return {}

    def _daily_ma_bundle(self, code, price=None):
        """日线斐波那契均线 MA5/13/21/34/55（**含当日**）：`MA_n = (前 n-1 个完成日收盘 + 现价) / n`。

        与 `core.ma_reclaim.ma5_state` 同口径（日线均线该把当日算进去），数据走本地
        日线缓存 ⇒ **零网络**。60 秒记忆：六宫格每 4 秒轮询，日线基准一天只变一次，
        没必要每跳读 6 个文件。
        """
        try:
            _c = str(code).split("_")[0]
            _now = _time_mod.time()
            _memo = getattr(self, "_dma_memo", None)
            if _memo is None:
                _memo = self._dma_memo = {}
            _hit = _memo.get(_c)
            if _hit is not None and (_now - _hit[0]) < 60:
                return _hit[1]
            import core.chart_cache as _cc
            _today = datetime.now().strftime("%Y-%m-%d")
            df = _cc.load_daily_display(_c)
            if _is_index_code(_c):
                _last_d = None
                try:
                    if df is not None and not getattr(df, "empty", True):
                        _last_d = str(df["date"].astype(str).iloc[-1])[:10]
                except Exception:
                    _last_d = None
                if _last_d != _today:
                    self._kick_index_daily_refresh(_c)
            if df is not None and not getattr(df, "empty", True):
                _dts = [str(x)[:10] for x in df["date"].astype(str).values]
                _cls = [float(x) for x in df["close"].astype(float).values]
                _basis = [c for d, c in zip(_dts, _cls) if d < _today and c == c]
            else:
                # 2026-11-06：盘中有当日半成品根 ⇒ display 闸返回 None。只用已完成日 ⇒ 读原始行。
                _rows = _daily_rows_before_today(_c)
                if not _rows:
                    return None
                _cls = [float(r["close"]) for r in _rows]
                _basis = [c for c in _cls if c == c]
            if len(_basis) < 19:
                return None
            _px = float(price) if price else float(_cls[-1])
            if _px <= 0:
                return None
            # 2026-11-20 owner：多窗口 K 线的日线均线也改斐波那契（5/13/21/34/55）。
            # 2026-11-29 owner：5/10 分格子里若有 **55/89/144 日线在上方**也要画出来
            #   ⇒ 补算 ma89/ma144（日线口径，含当日；本地 800 行缓存足够）。
            # 2026-12-22 owner：「多窗口看盘，要能显示610日均线」⇒ 补 ma610；
            #   需要 ≥610 个交易日（本地长历史 800 行通常够；新股不足时不输出该键）。
            out = {f"ma{n}": round((sum(_basis[-(n - 1):]) + _px) / n, 3)
                   for n in (5, 13, 21, 34, 55, 89, 144, 610) if len(_basis) >= n - 1}
            _memo[_c] = (_now, out)
            return out
        except Exception:
            return None

    def _daily_levels(self, code):
        """日线口径的**支撑/压力位**（与单图同一个 `_calc_support_resistance`），60 秒记忆。

        六宫格每格也要画支撑压力（2026-10-21 owner）。走本地日线缓存 ⇒ **零网络**；
        该函数需要 ma20/ma60/ma180 列，故先过一次 `_calc_ma_and_indicators`（~20ms/只），
        60 秒内同票复用，3 秒轮询下等于白送。
        每方向只回**最近 2 个**（格子里画 4 条线已经不少了）。
        """
        try:
            _c = str(code).split("_")[0]
            _now = _time_mod.time()
            _memo = getattr(self, "_lvl_memo", None)
            if _memo is None:
                _memo = self._lvl_memo = {}
            try:
                _st_lv = (_DAILY_KLINE_DIR / f"{_c}.json").stat()
                _sig = (_st_lv.st_mtime_ns, _st_lv.st_size)
            except OSError:
                _sig = None
            _hit = _memo.get(_c)
            # 2026-12-17：按日线缓存指纹缓存（原 60s TTL ⇒ 多窗口 9 格每到整分钟同拍重算
            # pandas `_calc_support_resistance`，js_api 线程尖刺）。日线文件不变就复用。
            if (_hit is not None and len(_hit) >= 3 and _sig is not None
                    and _hit[0] == _sig and (_now - _hit[1]) < 600):
                return _hit[2]
            if (_hit is not None and len(_hit) == 2 and (_now - _hit[0]) < 60):
                return _hit[1]      # 兼容窗口内旧格式 memо
            import core.chart_cache as _cc
            df = _cc.load_daily_display(_c)
            if df is None or getattr(df, "empty", True):
                # 2026-11-06：盘中当日半成品根让 display 闸返回 None ⇒ 支撑压力也跟着消失。
                # 只用已完成日 ⇒ 用原始行重建（与均线同一套兜底）。
                _rows = _daily_rows_before_today(_c)
                if len(_rows) < 30:
                    _memo[_c] = (_sig, _now, None)
                    return None
                import pandas as _pd
                df = _pd.DataFrame(_rows)
            if len(df) < 30:
                _memo[_c] = (_sig, _now, None)
                return None
            # ⚠️ **不要**为了 3 条均线去跑 `_calc_ma_and_indicators`：实测 800 行要 **1.26s/只**
            #    （pandas 3 的 Arrow 字符串 + 一整套指标），9 宫格就是 11 秒。
            #    `_calc_support_resistance` 只用到 close/high/low + ma20/60/180，这里就地算，
            #    ~2ms 拿齐。⚠️ 历史不足 180 根时 ma 是 NaN ⇒ 结果里过滤掉（x==x 是 NaN 判据）。
            _d = df.copy()
            _close_s = _d["close"].astype(float)     # ⚠️ 别叫 _c —— 上面 `_c` 是代码，会被覆盖
            for _n in (20, 60, 180):
                _d[f"ma{_n}"] = _close_s.rolling(_n).mean()
            _lv = self._calc_support_resistance(_d) or {}
            _ok = lambda x: (x.get("price") == x.get("price"))   # noqa: E731  NaN 过滤
            out = {
                "supports": [round(float(x["price"]), 3)
                             for x in (_lv.get("supports") or []) if _ok(x)][:2],
                "resistances": [round(float(x["price"]), 3)
                                for x in (_lv.get("resistances") or []) if _ok(x)][:2],
            }
            _memo[_c] = (_sig, _now, out)
            return out
        except Exception:
            return None

    def _chart_live_worker(self, base, period):
        """后台计算一次实时尾并落缓存（`load_chart_realtime` 的 SWR 写端）。失败静默。"""
        ck = (base, period)
        try:
            out = self._compute_chart_live(base, period)
            if out.get("available"):
                with _CHART_LIVE_LOCK:
                    if len(_CHART_LIVE_CACHE) > _CHART_LIVE_MAX:
                        _CHART_LIVE_CACHE.clear()
                    _CHART_LIVE_CACHE[ck] = (_time_mod.time(), out)
        except Exception:
            _swallow("gui._chart_live_worker")  # 原裸 pass：计数化（P1-6），行为等价
        finally:
            with _CHART_LIVE_LOCK:
                if len(_CHART_LIVE_STATE) > _CHART_LIVE_MAX * 3:
                    _CHART_LIVE_STATE.clear()
                _st = _CHART_LIVE_STATE.get(ck) or {}
                _st["running"] = False
                _CHART_LIVE_STATE[ck] = _st

    def _fetch_live_quote(self, base):
        """单只实时快照 → quote dict。失败回 {}。

        2026-11-22 P1-5：改走进程级 **QuoteBus**（共享档+跨进程锁+stale 兜底）——
        九宫格 9 格 × 4s 轮询原来每格直连腾讯（≈2 rps），现与 gui/main.py/猎手 watcher
        共用同一份快照。`max_age=4s` 与 `_MW_TTL=4.6` 协调（一拍内 9 格共享一跳）；
        2026-12-21 起现价优先由本地 `_MW_LIVE_Q` 鲜价缓存提供（后台 1s 节流刷新）。
        bus 异常/取空 ⇒ 回退腾讯直调（fail-open，同 P0-6 ma5_pullback 的模式：
        core/ma5_pullback.py 的 snapshot_fn）。
        """
        # 2026-11-23 实报（多窗口指数涨幅/均线全错）：QuoteBus 把代码归一到**裸 6 位**再取数，
        # 指数 `sh000001` 变成 `000001` ⇒ 腾讯按股票规则补 `sz` ⇒ 取回**平安银行**(12.46)；
        # `sh000688`→国城矿业(16.46)。错价又被 `_daily_ma_bundle` 当成"今日收盘"掺进 MA
        # （MA5=(前4日+12.46)/5=2859，图上均线整体失真）。指数必须**带前缀**取数 ⇒ 直连快照。
        _is_idx = _is_index_code(base)
        try:
            try:
                if _is_idx:
                    _snaps = {}          # 指数不进 bus（裸码寻址会串到个股），走下面的直连快照
                else:
                    from core.market_data.quote_bus import get_quotes as _bus_get_quotes
                    _snaps = _bus_get_quotes([base], max_age_sec=4.0) or {}
            except Exception:
                _snaps = {}
            if not _snaps:
                from core.market_data.tencent_provider import TencentProvider
                _snaps = TencentProvider().snapshot_auction([base]) or {}
            # `snapshot_auction` 的返回键是**裸 6 位码**（它把 v_sh000001 统一剥了前缀）；
            # 指数的 K 线弹窗传的是 sh000001 ⇒ 两个键都试。
            _q = _snaps.get(base) or _snaps.get(base[2:] if base[:2].lower() in
                                                  ("sh", "sz", "bj") else "") or {}
            if not _q.get("price"):
                return {}
            # 科创板(688)的快照成交量是**股**、其余是**手** ⇒ 这里统一成"手"，
            # 因为下游 `_mk_forming_bar` 会把它写进**手**口径的日线序列（差 100 倍会让
            # 量能窗口整根爆掉）。实测 688008：vol_hand=24,597,313 vs 缓存 245,973 手。
            _vol = _q.get("vol_hand")
            if _vol is not None and str(base).split("_")[0].startswith("688"):
                try:
                    _vol = float(_vol) / 100.0
                except (TypeError, ValueError):
                    _vol = None
            return {"price": round(float(_q["price"]), 3),
                    "change_pct": round(float(_q.get("pct") or 0.0), 2),
                    "pre_close": _q.get("pre_close"),
                    "open": _q.get("open"), "high": _q.get("high"),
                    "low": _q.get("low"), "volume": _vol,
                    "ts_date": _q.get("ts_date")}
        except Exception:
            return {}

    def _compute_chart_live(self, base, period):
        """真正干活的同步实现：快照 + 腾讯分钟K线 → 该周期序列。仅供后台线程调用。

        2026-10-20（owner：5/10 分要「极其实时」）拆成**并行两跳**：快照（43ms）与
        分钟取数（125~165ms）互不依赖，原来串行 ≈210ms，并行后只花长的那个；
        CPU 部分（修末根+指标+黄金分割 ≈55ms）等两边都回来再做，因为修末根要用快照价。
        """
        out = {"code": base, "available": False, "period": period, "session": False,
               "ts": datetime.now().strftime("%H:%M:%S"), "quote": {}, "series": None,
               "sig": "", "error": "", "warming": False, "stale": False}
        _now = datetime.now()
        _session = _in_trading_session(_now)
        out["session"] = _session

        try:
            if period in _MIN_PERIOD_FREQ:
                # ① 快照 ∥ 分钟取数
                import concurrent.futures as _cf
                _df = None
                with _cf.ThreadPoolExecutor(max_workers=2,
                                            thread_name_prefix="chart-live") as _ex:
                    _fq = _ex.submit(self._fetch_live_quote, base)
                    _fd = _ex.submit(self._fetch_min_df, base, period)
                    try:
                        out["quote"] = _fq.result() or {}
                    except Exception:
                        out["quote"] = {}
                    try:
                        _df = _fd.result()
                    except Exception:
                        _df = None
                # ② CPU：修末根（用快照现价）+ 指标 + 黄金分割
                out["series"] = self._build_min_series(base, period, _df,
                                                       out.get("quote") or {})
            else:
                out["quote"] = self._fetch_live_quote(base)
                out["series"] = self._live_bar_series(base, period, _now, _session,
                                                      out.get("quote") or {})
            if out["series"] and (out["series"].get("dates") or []):
                _d = out["series"]["dates"]
                _c = out["series"]["ohlc"][-1][1] if out["series"].get("ohlc") else None
                out["sig"] = f"{_d[-1]}:{_c}:{len(_d)}"
                out["available"] = True
            else:
                out["error"] = "该周期暂无实时数据"
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {str(e)[:80]}"

        return _clean(out)         # numpy 标量/nan → JSON 可序列化（与 load_stock_chart 同纪律）

    def _live_bar_series(self, code, period, now, session, quote=None):
        """日/周/月周期的实时序列：磁盘日线缓存 + **当日 forming bar** → 指标 → 序列。

        当日根优先用腾讯 `fqkline`（前复权、与日线缓存同口径、OHLCV 一次给全）；
        拿不到再退回实时快照造的 forming bar（`_mk_forming_bar`，量的单位按快照口径）。
        """
        import pandas as pd
        import core.chart_cache as _cc
        df = None
        # 2026-10-20（chart_zoom.log：实时尾 n=40 把 801 根整段替换）：
        # `load_daily_display` 可能只有扫描类写入的 40 根；实时尾必须优先用 payload 的
        # **长日线**（801 根），否则盘中每 5s 一次的日线尾会把整图从 801 根缩成 40 根。
        try:
            _hit = _cc.load_payload(str(code).split("_")[0]) or {}
            _prows = _hit.get("daily_rows") or []
            if len(_prows) >= 120:
                df = pd.DataFrame(_prows)
        except Exception:
            df = None
        if df is None or df.empty:
            try:
                df = _cc.load_daily_display(code)
            except Exception:
                df = None
        if df is None or df.empty:
            _rows = self._daily_rows_cache_first(code, allow_network=False)
            if _rows:
                df = pd.DataFrame(_rows)
        if df is None or df.empty:
            return None
        df = df.copy()
        df["date"] = pd.to_datetime(df["date"])
        df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last")
        _today = now.strftime("%Y-%m-%d")
        _has_today_quote = bool(quote) and str(quote.get("ts_date") or "") == _today
        # 盘中必然要补；**收盘后 15:05~缓存刷新前**也要补（否则图会停在一个"半天的当日根"上）。
        if session or _has_today_quote:
            today_bar = None
            if session or _has_today_quote:
                # 收盘后也取：用**完整**的当日根覆盖盘中的半成品（缓存刷新前图不会停在半天）
                try:
                    from core.market_data.tencent_provider import daily_kline_raw
                    _dk = daily_kline_raw(code, days=3)
                    if _dk is not None and not _dk.empty and str(_dk["date"].iloc[-1])[:10] == _today:
                        _bar = {k: float(_dk.iloc[-1][k]) for k in
                                ("open", "high", "low", "close", "volume")}
                        # 与 `_mk_forming_bar` 同一条盘前防伪闸：集合竞价后开盘前的快照会给出
                        # O=H=L=C、量=0 的假当日根（曾导致「600362 误报破 5 日线」）。
                        if not (_bar["volume"] <= 0 and _bar["high"] == _bar["low"]):
                            today_bar = _bar
                except Exception:
                    today_bar = None
            if today_bar is None:
                _snap = self._today_forming_bar(code, allow_network=False)
                if _snap and str(_snap.get("date")) == _today:
                    today_bar = {k: float(_snap[k]) for k in
                                 ("open", "high", "low", "close", "volume")}
            if today_bar is None and _has_today_quote:
                # 快照兜底（fqkline 万一盘中不带当日根）：与本文件既有的 forming bar 同口径
                # （`_mk_forming_bar`：无成交且无振幅 ⇒ 视为还没开始交易，不造根）
                _b = self._mk_forming_bar(_today, quote.get("price"), quote.get("open"),
                                          quote.get("high"), quote.get("low"),
                                          quote.get("volume"))
                if _b:
                    today_bar = {k: float(_b[k]) for k in
                                 ("open", "high", "low", "close", "volume")}
            if today_bar:
                _last = str(df["date"].iloc[-1])[:10]
                _row = {"date": pd.Timestamp(_today), **today_bar}
                if _last == _today:
                    # 当日根：**以实时为准**（缓存里的当日根可能停在几十分钟前）
                    df = df.iloc[:-1]
                if _last <= _today:
                    df = pd.concat([df, pd.DataFrame([_row])], ignore_index=True)
        # 成交额：补在**补完当日根之后**，当天那根也才有值（2026-10-20 面板改画成交额）
        df = _ensure_amount(df, code)
        _agg_rt = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        if "amount" in df.columns:      # 指数没有 amount ⇒ 别写死（否则 pandas 报 Label 不存在）
            _agg_rt["amount"] = "sum"
        if period == "weekly":
            df = df.resample("W-FRI", on="date").agg(_agg_rt).dropna().reset_index()
        elif period == "monthly":
            _maj, _min = (int(x) for x in pd.__version__.split(".")[:2])
            df = df.resample("ME" if (_maj, _min) >= (2, 2) else "M",
                             on="date").agg(_agg_rt).dropna().reset_index()
        d = _calc_ma_and_indicators(df)
        s = _to_series(d)
        try:
            s["fib"] = self._calc_fibonacci(d, period)
        except Exception:
            _swallow("gui._live_bar_series")  # 原裸 pass：计数化（P1-6），行为等价
        return s

    def _fetch_min_df(self, code, period):
        """分钟档**只取数**（纯网络/回退，无 CPU）—— 供实时尾与快照**并行**跑。

        拆出来的理由（2026-10-20 实测）：一次实时尾 = 快照 43ms + m5 取数 165ms + CPU 55ms，
        原来三者串行 ~270ms；快照与取数互不依赖，并行后只花 max(43,165)+55 ≈ 220ms。

        2026-10-30（展示档深底）：5/10min 的实时尾必须与**历史底座**合并后再下发 ——
        只回 320 根会被前端「明显更短」闸挡掉（live_skip_short），「近3月/全部」档也需要
        完整深度。底座走 `_min_bars_deep_base`（当日内存缓存 + 磁盘深档，**零网络**），
        每跳只现取腾讯尾（5min 340 根 / 10min 640 根 m5 合成），不重复拉 3 个月历史。
        """
        _freq = _MIN_PERIOD_FREQ.get(period)
        if not _freq:
            return None
        # 根数由 `_fetch_min_bars_tencent` 按 freq 决定（10min 需 640 根 m5，其它够 320 即可）
        df = _fetch_min_bars_tencent(code, _freq)
        if df is None or df.empty:
            df = _fetch_min_bars(code, _freq)      # 兜底链内部已含深底合并与截尾
            if df is None or df.empty:
                return None
            return df
        keep = MIN_BARS_CHART.get(_freq, MIN_BARS_KEEP)
        if _freq == "5min":
            df = _merge_min_frames(_min_bars_deep_base(code, "5min"), df, keep)
        elif _freq == "10min":
            df = _merge_min_frames(_resample_10min(_min_bars_deep_base(code, "5min")), df, keep)
        else:
            df = df.tail(MIN_BARS_KEEP).reset_index(drop=True)
        if df is None or df.empty:
            return None
        return df

    def _build_min_series(self, code, period, df, quote=None):
        """已完成帧 + 实时快照 → 该周期序列（修末根 + 指标 + 黄金分割）。纯 CPU ≈ 55ms。

        2026-10-19（owner：持仓 K 线要更实时）：腾讯 m30/m60 的**未收盘根不一定每个 tick
        都更新 close**，而持仓用户盯的就是最后一根 ⇒ 用快照把末根补/修成当前价格
        （`_patch_forming_minute_bar`），并让 MA/BOLL 等指标吃到这个实时收盘。
        """
        if df is None or getattr(df, "empty", True):
            return None
        try:
            df = _patch_forming_minute_bar(
                df, _MIN_PERIOD_MINUTES.get(period, 30),
                quote or {}, datetime.now())
        except Exception:
            _swallow("gui._build_min_series")  # 原裸 pass：计数化（P1-6），行为等价
        d = _calc_ma_and_indicators(df.rename(columns={"time": "date"}))
        s = _to_series(d, intraday=True)
        try:
            s["fib"] = self._calc_fibonacci(d, period)
        except Exception:
            _swallow("gui._build_min_series")  # 原裸 pass：计数化（P1-6），行为等价
        return s

    def _live_minute_series(self, code, period, quote=None):
        """分钟周期的实时序列（取数 + 建序列的组合；实时尾走并行版，见 `_compute_chart_live`）。

        10min 由 m5 合成（与仓位结构层同一个函数）。腾讯失败时退回 `_fetch_min_bars`
        （tushare/磁盘，至少能出历史，前端会标明不是实时）。
        """
        if period not in _MIN_PERIOD_FREQ:
            return None
        return self._build_min_series(code, period, self._fetch_min_df(code, period), quote)

    # ---------- 手动盘「K线速查」（2026-10-18） ----------
    def _instrument_names(self):
        """本地 名称→代码 表（概念 watchlist 5382 + NAMES + 手动/自动持仓），600s 缓存。

        只收裸 6 位码；指数/ETF 不在这里（它们留给在线搜索，腾讯 smartbox 带权威类型）。
        多来源合并顺序：概念 → NAMES → 持仓（后者覆盖前者，用户自己的命名最权威）。
        """
        now = _time_mod.time()
        with _INSTRUMENT_NAMES_LOCK:
            if _INSTRUMENT_NAMES["map"] and (now - _INSTRUMENT_NAMES["ts"]) < _INSTRUMENT_NAMES_TTL:
                return _INSTRUMENT_NAMES["map"]
        m = {}
        try:
            jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {}) or {}
            for code, info in jy.items():
                c = str(code).split("_")[0]
                nm = str((info or {}).get("name") or "").strip() if isinstance(info, dict) else ""
                if nm and len(c) == 6 and c.isdigit():
                    m[c] = nm
        except Exception:
            _swallow("gui._instrument_names")  # 原裸 pass：计数化（P1-6），行为等价
        try:
            for c, nm in (NAMES or {}).items():
                c = str(c).split("_")[0]
                if len(c) == 6 and c.isdigit() and nm:
                    m[c] = str(nm)
        except Exception:
            _swallow("gui._instrument_names")  # 原裸 pass：计数化（P1-6），行为等价
        for fp in (HOLDINGS_MANUAL, STATE_DIR / "holdings_auto.json"):
            try:
                for c, info in (_load_json(fp, {}) or {}).items():
                    c = str(c).split("_")[0]
                    nm = str((info or {}).get("name") or "").strip() if isinstance(info, dict) else ""
                    if nm and len(c) == 6 and c.isdigit():
                        m[c] = nm
            except Exception:
                _swallow("gui._instrument_names")  # 原裸 pass：计数化（P1-6），行为等价
        with _INSTRUMENT_NAMES_LOCK:
            _INSTRUMENT_NAMES["map"] = m
            _INSTRUMENT_NAMES["ts"] = now
        return m

    @staticmethod
    def _guess_instrument_type(code):
        """裸 6 位码 → 粗类型（本地表没有类型字段；仅用于本地搜索结果的展示）。"""
        c = str(code)
        if c.startswith("bj"):
            return "北交所"
        if c[:2] in ("15", "16", "18") or c[:2] in ("50", "51", "52", "56", "58"):
            return "场内基金"
        return "A股"

    def stock_boards(self, code):
        """该股**全部所属板块概念**（2026-12-06 owner：「K线速查要能看到所属板块概念」）。

        数据源 = `stock_hunter/watchlist_concept.json`（本地、零网络、按 mtime 缓存）。
        返回::

            {code, name, ok, slots: [{board, concepts: [...], descs: {概念: 解释}}],
             boards: ["一级板块", ...], note, error}

        `descs` 取 `config/concept_desc.json` 总表（悬停显示全称/口径），没有就空。
        ETF/指数/港美股不在概念表里 ⇒ `ok=True, slots=[]`，`note` 说明（不做网络兜底：
        东财「所属板块」是另一套口径且受风控，K线速查要的是秒回，走「📋 公司资料」看东财）。
        永不抛。
        """
        import re as _re
        _raw = str(code or "").strip()
        out = {"code": _raw, "name": "", "ok": False,
               "slots": [], "boards": [], "note": "", "error": ""}
        # ⚠️ 不能直接 re.sub(r"\D")：指数 `sh000001` 去掉前缀 = 000001（平安银行），会串号。
        _m = _re.match(r"^(\d{6})(?:[_.].*)?$", _raw)
        if not _m:
            # 指数 / ETF（sh000001、510300）不在 watchlist 概念表里；直接给空槽位提示
            out["ok"] = True
            out["note"] = "指数/场内基金不在概念表里（无板块概念）"
            return _clean(out)
        c6 = _m.group(1)
        _key = (c6, _BOARD_INDEX_CACHE.get("mtime"))
        _hit = _BOARDS_MEMO.get(_key)
        if _hit and (_time_mod.time() - _hit[0]) < _STOCK_BOARDS_TTL:
            return _hit[1]
        try:
            rec = _board_index().get(c6)
        except Exception as e:
            out["error"] = f"读概念表失败: {e}"
            return _clean(out)
        out["ok"] = True
        if not rec:
            out["note"] = "概念表里没有这只（ETF/指数/港美股或未入池）"
            res = _clean(out)
            _memo_boards(_key, res)
            return res
        descs_all = {}
        try:
            descs_all = _concept_all_concept_descs()
        except Exception:
            _swallow("gui.stock_boards.descs")  # 注释缺失不影响列表
        out["name"] = rec.get("name") or ""
        boards = []
        for s in rec.get("slots") or []:
            cs = list(s.get("concepts") or [])
            # concept 串形如 `二级|二级-三级`：三级条目同时带上二级注释的兜底
            d = {}
            for k in cs + [s.get("board") or ""]:
                v = descs_all.get(k)
                if v:
                    d[k] = v
                elif "-" in k:
                    v2 = descs_all.get(k.split("-")[0])
                    if v2:
                        d[k] = v2
            out["slots"].append({"board": s.get("board") or "", "concepts": cs, "descs": d})
            b = s.get("board") or ""
            if b and b not in boards:
                boards.append(b)
        out["boards"] = boards
        res = _clean(out)
        _memo_boards(_key, res)
        return res

    def search_instrument(self, query, limit=12):
        """手动盘「K线速查」：名称/拼音/代码 → 可画 K 线的标的列表。

        口径（为什么这样裁）：
          · **可画**：A股(GP-A，沪深/北交所) / 指数(ZS) / 场内基金(ETF、LOF)；
          · **不可画**：场外基金(jj/KJ，无交易所 K 线)、港美股(hk/us，本仓 K 线链路不支持)
            ⇒ 计入 `excluded` 并在 `note` 里说明，不混进结果让用户点了报错；
          · 本地表**精确名命中**直接回（零网络、秒回）；否则打腾讯 smartbox（带硬超时 4s，
            失败退回本地模糊匹配）。

        返回 {query, results:[{code,name,type,note}], excluded, note, source, error}。**永不抛**。
        `code` 已换成 `openStockChart` 能吃的形式（指数带 sh/sz 前缀，其余裸 6 位）。
        """
        import re as _re
        q = str(query or "").strip()
        out = {"query": q, "results": [], "excluded": 0, "note": "", "source": "", "error": ""}
        if not q:
            out["error"] = "请输入名称或代码"
            return out
        ck = q.lower()
        with _SEARCH_CACHE_LOCK:
            hit = _SEARCH_CACHE.get(ck)
        if hit and (_time_mod.time() - hit[0]) < hit[1]:
            return hit[2]

        names = self._instrument_names()
        by_code = {}
        order = []

        def _add(code, name, typ, note=""):
            code = str(code)
            if code in by_code:
                x = by_code[code]
                if name and (not x["name"] or x["name"] == code):
                    x["name"] = name
                if typ:
                    x["type"] = typ
                return
            by_code[code] = {"code": code, "name": name or code, "type": typ or "标的",
                             "note": note}
            order.append(code)

        mcode = _re.match(r"^(?:(sh|sz|bj))?(\d{6})$", ck)
        _direct = None
        if mcode:
            _pre, _c = mcode.group(1), mcode.group(2)
            if _pre:
                _add(_pre + _c, names.get(_c) or "", "指数")
            else:
                # 裸 6 位码**有歧义**（000001=上证指数/平安银行，000300=沪深300/无此股）
                # ⇒ 先不猜，等在线结果给权威类型；在线失败才退回本地猜测。
                _direct = _c

        # 本地名模糊匹配（精确 > 前缀 > 包含），最多 limit 条
        _q = q.lower()
        _local = []
        for c, nm in names.items():
            _nn = str(nm)
            if _nn == q:
                _local.append((0, c, _nn))
            elif _nn.startswith(q):
                _local.append((1, c, _nn))
            elif q in _nn:
                _local.append((2, c, _nn))
        _local.sort(key=lambda x: (x[0], len(x[2])))
        for _score, c, nm in _local[:limit]:
            _add(c, nm, self._guess_instrument_type(c))

        # 在线搜索：代码输入、或本地没有精确名命中时才打（精确名用户最常用，省一次网络）
        _need_online = bool(mcode) or not any(s == 0 for s, _, _ in _local)
        _online_ok = False          # 在线搜索**成功返回**（哪怕 0 条）：区分"没这只票" vs "网络失败"
        if _need_online:
            try:
                from core.market_data.tencent_provider import search_instruments
                ok, got, _err = _run_bounded(
                    lambda: search_instruments(q, max(int(limit) * 2, 12)), 4.0)
            except Exception:
                ok, got, _err = False, None, True
            _online_ok = bool(ok and not _err)
            if ok and got:
                for it in got:
                    mk = str(it.get("market") or "").lower()
                    cd = str(it.get("code") or "")
                    nm = str(it.get("name") or "")
                    typ = str(it.get("type") or "")
                    if typ.startswith("GP-A") and mk in ("sh", "sz", "bj") and cd.isdigit():
                        _add(cd, nm, "北交所" if mk == "bj" else "A股",
                             "北交所分钟数据源受限" if mk == "bj" else "")
                    elif typ == "ZS" and mk in ("sh", "sz", "bj"):
                        _add(mk + cd, nm, "指数")
                    elif typ in ("ETF", "LOF") and mk in ("sh", "sz"):
                        _add(cd, nm, typ)
                    else:
                        out["excluded"] += 1
                out["source"] = "local+online" if _local else "online"
            else:
                out["source"] = "local"
        else:
            out["source"] = "local"

        if _direct and not order:
            # 裸 6 位码、在线没给结果：不能无脑打开（用户手输错码 688374 会开一张等 6s 的失败图）。
            # ⚠️ 校验放在**在线搜索之后**：000300 这类裸码可能是**指数**（sh000300），
            #    smartbox 能解析；先做股票快照校验会把它误判成"不存在"。
            if _direct in names:
                _add(_direct, names.get(_direct) or "", self._guess_instrument_type(_direct))
            elif _online_ok:
                # 在线成功但 0 条 ⇒ 用一次腾讯快照做存在性校验（有效 ~60ms，无效也快）
                try:
                    from core.market_data.tencent_provider import TencentProvider
                    _okq, _snap, _ = _run_bounded(
                        lambda: TencentProvider().snapshot([_direct]), 2.0)
                except Exception:
                    _okq, _snap = False, None
                if _okq and _snap and _snap.get(_direct):
                    _add(_direct, names.get(_direct) or "", self._guess_instrument_type(_direct))
                else:
                    out["error"] = f"未找到代码 {_direct}（请确认代码是否正确）"
            else:
                # 在线搜索本身失败（网络抖动）⇒ 保留猜测，不因网络问题误拒可能是对的代码
                _add(_direct, names.get(_direct) or "", self._guess_instrument_type(_direct))

        # 2026-10-21 owner：搜「领益制造」0 条（实为「领益智造」，打错一个字）。
        # 精确/前缀/包含 + 腾讯 smartbox **都只做字面匹配** ⇒ 错一个字就全空。
        # 这里再兜一层**共同字**匹配（仅在前面全空时启用，不污染正常搜索）。
        if not order and not mcode and len(q) >= 2:
            _fz = []
            _qs = set(q)
            for c, nm in names.items():
                _nn = str(nm or "")
                if not _nn:
                    continue
                _pre = 0
                for _a, _b in zip(q, _nn):
                    if _a != _b:
                        break
                    _pre += 1
                _shared = sum(1 for ch in _qs if ch in _nn)
                # ≥2 字共同前缀，或「几乎全部字都在名字里」——两个条件都偏严，避免噪声
                if _pre >= 2 or _shared >= max(3, len(q) - 1):
                    _fz.append((_pre, _shared, len(_nn), c, _nn))
            _fz.sort(key=lambda x: (-x[0], -x[1], x[2]))
            for _pre, _sh, _ln, c, nm in _fz[:max(int(limit), 1)]:
                _add(c, nm, self._guess_instrument_type(c), "模糊匹配")
            if order:
                out["source"] = (out.get("source") or "local") + "+fuzzy"
                out["note"] = "原词没搜到，以下是名称最接近的（请确认是不是这只）"

        results = [by_code[c] for c in order][:max(int(limit), 1)]
        # 2026-12-06 owner：「K线速查要能看到所属板块概念」⇒ A股结果直接带本地概念表标签
        # （零网络；指数/ETF 不在概念表里，不查 —— "sh000001" 去前缀后是平安银行，会串号）。
        try:
            _bidx = _board_index()
        except Exception:
            _bidx = {}
        for _x in results:
            _c = str(_x.get("code") or "")
            if _x.get("type") not in ("A股", "北交所") or not _c.isdigit():
                continue
            _rec = _bidx.get(_c)
            if not _rec:
                continue
            _bs, _cs = [], []
            for _s in _rec.get("slots") or []:
                _b = _s.get("board") or ""
                if _b and _b not in _bs:
                    _bs.append(_b)
                for _v in _s.get("concepts") or []:
                    _l2 = _v.split("-")[0]
                    if _l2 and _l2 not in _cs:
                        _cs.append(_l2)
            _x["boards"] = _bs[:3]
            _x["concepts"] = _cs[:6]
        out["results"] = results
        if out["excluded"]:
            out["note"] = f"另有 {out['excluded']} 条场外基金/港美股结果（暂无 K 线）"
        elif not results:
            out["note"] = "未找到可画 K 线的标的（支持 A股 / ETF / LOF / 指数）"
        out = _clean(out)
        with _SEARCH_CACHE_LOCK:
            if len(_SEARCH_CACHE) > _SEARCH_CACHE_MAX:
                _SEARCH_CACHE.clear()
            # 有结果缓存 10 分钟；空结果只缓存 60 秒（网络抖动后能快速重试）
            _SEARCH_CACHE[ck] = (_time_mod.time(),
                                 _SEARCH_CACHE_TTL if results else 60.0, out)
        return out

    # ---------- 公司资料（K 线弹窗「📋 公司资料」） ----------

    def _em_secid(self, code):
        """6 位码 → 东财 secid。沪市=1.，深市/北交所=0.（东财北交所亦用 0.）。"""
        from core.market_data.codec import market_of
        c = str(code).split("_")[0]
        return ("1." if market_of(c) == "SH" else "0.") + c

    def _em_stock_boards(self, code):
        """东财「所属板块」→ [{name, kind}]；取不到返回 []（永不抛）。

        ⚠️ 只走 `push2.eastmoney.com/api/qt/slist/get`：2026-09-29 实测本机
        `push2his`（K线）**整体不可达**（对照组平安银行亦 RemoteDisconnected，已排除代理），
        `clist`/`stock/get` 同样被风控，只有 `slist/get` 稳定可用。故不依赖其它东财主机。

        `kind` 是**板块名启发式**（含"概念"→概念；以"板块"结尾→地域；其余→其他），
        **不是**东财语义 —— 该接口不带板块类型字段（实测 f13/f152 恒定）。界面上如实标注。
        """
        import os as _os
        import time as _t
        c = str(code).split("_")[0]
        _hit = Api._profile_cache.get(c)
        # 2026-11-22 P1-6：正缓存仍 600s（_PROFILE_TTL），**负缓存收窄到 60s**——
        # 东财风控一缓过来就能自愈，不用等满 10 分钟。
        if _hit and (_t.time() - _hit[0]) < (Api._PROFILE_TTL if _hit[1] else 60.0):
            return _hit[1]
        if _em_neg_fresh(f"boards:{c}"):
            return []                            # 60s 内刚失败过 ⇒ 直接兜底，别再 8 次重试
        for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                   "ALL_PROXY", "all_proxy"):
            _os.environ.pop(_k, None)
        _os.environ["NO_PROXY"] = "*"
        # 2026-11-22 P1-6：收编 `core.market_data.http_pool` 共享 keep-alive 会话
        # （raw http.client 不走环境代理，与上面清代理语义一致；原来每次新建 TLS ≈290ms）。
        from core.market_data.http_pool import pooled_get
        _path = ("/api/qt/slist/get?spt=3&fltt=2&invt=2"
                 f"&fields=f12,f14&secid={self._em_secid(c)}&pn=1&np=1&pz=100")
        for _ in range(8):                       # 东财间歇风控，仓库既有对策=8 次重试
            try:
                data = (json.loads(pooled_get(
                    "push2.eastmoney.com", _path, 6,
                    {"User-Agent": "Mozilla/5.0",
                     "Referer": "https://quote.eastmoney.com/"},
                    encoding="utf-8", errors="ignore")).get("data") or {})
                diff = data.get("diff") or []
                boards = []
                for x in diff:
                    nm = str(x.get("f14") or "").strip()
                    if not nm:
                        continue
                    if "概念" in nm:
                        kind = "概念"
                    elif nm.endswith("板块"):
                        kind = "地域"
                    else:
                        kind = "其他"
                    boards.append({"name": nm, "kind": kind})
                if boards:
                    Api._profile_cache[c] = (_t.time(), boards)
                    return boards
            except Exception:
                _t.sleep(0.6)
        Api._profile_cache[c] = (_t.time(), [])   # 负缓存：别让每次点开都等 8 次重试
        _em_neg_store(f"boards:{c}")
        return []

    # ---------- 公司简介（2026-10-17）：东财 F10「核心题材」补全 ----------
    # 本地 `business_summary` 只有一句"主营专用设备制造业"（东财旧 F10 被风控 ⇒ 长期没更新），
    # owner 要求"通过查询提前补充"。数据源实测可用：
    #   https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax?code=SH688499
    #   → hxtc[] = [{KEYWORD, MAINPOINT_CONTENT}]，第 1 项是**经营范围**，第 2 项起是
    #     "主营业务/业务描述"（三只样本一致：关键词就是业务名），后面是行业/竞争优势条目。
    # 落盘缓存 `t_io/cache/company_profile.json`；GUI 读缓存，缺的**后台补**（不阻塞主线程）。
    def _fetch_company_profile(self, code):
        """抓一只票的简介。**网络调用** ⇒ 只许在后台线程/预取脚本里调。返回 dict 或 None。"""
        c = str(code).split("_")[0]
        if len(c) != 6 or not c.isdigit():
            return None
        secucode = ("SH" if c[0] in "56" else ("BJ" if c[0] in "48" or c.startswith("920") else "SZ")) + c
        path = "/PC_HSF10/CoreConception/PageAjax?code=" + secucode
        try:
            # ⚠️ 东财**有些响应是 gzip 压缩的**（实测 002639/601318 等 4/52 只返回 `\x1f\x8b`），
            # urllib 不会自动解压 ⇒ 直接 decode 会得到乱码、json 解析失败。
            # 双保险：请求头显式要 identity，再加魔数兜底解压。
            # 2026-10-20：改走共享 keep-alive 连接池 —— 原来裸 urlopen 每只票都要重新
            # DNS+TCP+TLS，实测首只 **969ms**、复用连接后 **140~170ms**（差 6 倍）。
            # "业务简介特别慢"就是这一跳。
            from core.market_data.http_pool import pooled_get_raw
            raw = pooled_get_raw("emweb.securities.eastmoney.com", path, 10, {
                "User-Agent": "Mozilla/5.0", "Referer": "http://quote.eastmoney.com/",
                "Accept-Encoding": "identity"})
            if raw[:2] == b"\x1f\x8b":
                import gzip
                raw = gzip.decompress(raw)
            d = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return None
        items = [{"kw": str(x.get("KEYWORD") or "").strip(),
                  "text": str(x.get("MAINPOINT_CONTENT") or "").strip()}
                 for x in (d.get("hxtc") or []) if isinstance(x, dict)]
        items = [x for x in items if x["kw"] and x["text"]]
        if not items:
            return None
        scope = next((x["text"] for x in items if x["kw"] == "经营范围"), "")
        rest = [x for x in items if x["kw"] != "经营范围"]
        brief = rest[0] if rest else {"kw": "", "text": ""}
        return {"code": c,
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "brief": brief["text"], "brief_title": brief["kw"],
                "scope": scope,
                "points": rest[1:9]}          # 行业/竞争优势，最多 8 条

    def _company_profile(self, code, allow_fetch=True):
        """读简介缓存；未命中则（可选）kick 后台抓取，返回 (profile|None, pending)。"""
        c = str(code).split("_")[0]
        # 指数/东财合成标的（sh000001、em47.800005…）没有 F10 简介 ⇒ 直接判无，
        # 别为它起一个必然失败的后台线程、再打一条"抓取为空"的警告。
        if len(c) != 6 or not c.isdigit():
            return None, False
        cache = _load_json(BASE / "t_io" / "cache" / "company_profile.json", {}) or {}
        hit = cache.get(c)
        if isinstance(hit, dict) and hit.get("brief"):
            return hit, False
        if not allow_fetch:
            return None, False
        # 单飞：同一只票不并发重复抓
        inflight = getattr(self, "_prof_inflight", None)
        if inflight is None:
            inflight = self._prof_inflight = set()
        if c in inflight:
            return None, True
        inflight.add(c)

        def _bg():
            # ⚠️ 这里**不许裸 except: pass**（2026-10-20 排查"业务简介一直不补上"时踩到）：
            #    线上真凶是本函数里 `os.replace` 抛 NameError —— **gui 当时没有 module 级
            #    `import os`**，而异常被 `except: pass` 吞掉 ⇒ 缓存从 2026-10-17 起**一次都没写进去过**，
            #    界面永远停在「⏳ 正在查询完整简介」。静默失败查了两小时，最后靠"手工复刻这段代码"
            #    才看出差一个 import。教训：后台线程的失败必须留痕。
            try:
                p = self._fetch_company_profile(c)
                if p:
                    _cur = _load_json(BASE / "t_io" / "cache" / "company_profile.json", {}) or {}
                    _cur[c] = p
                    _fp = BASE / "t_io" / "cache" / "company_profile.json"
                    _fp.parent.mkdir(parents=True, exist_ok=True)
                    _tmp = str(_fp) + ".tmp"
                    with open(_tmp, "w", encoding="utf-8") as f:
                        json.dump(_cur, f, ensure_ascii=False)
                    os.replace(_tmp, str(_fp))
                else:
                    print(f"[WARN] [公司简介] {c} 抓取为空（东财风控/网络），本次不缓存")
            except Exception as e:
                print(f"[WARN] [公司简介] {c} 后台抓取/落盘失败: {type(e).__name__}: {str(e)[:160]}")
            finally:
                inflight.discard(c)
        threading.Thread(target=_bg, name="company-profile", daemon=True).start()
        return None, True

    def load_stock_profile(self, code, live=False):
        """公司资料。两层（owner 2026-09-29：本地先显示 + 按钮拉实时）：

          - **本地层**（`live=False`，秒开、零网络）：`watchlist_concept.json` 的
            `business_summary`（主营一句话）、`sector`（`/` 拼接的行业+概念混列）、
            `_concepts`（概念板块）
          - **实时层**（`live=True`）：东财「所属板块」（见 `_em_stock_boards`）

        三条口径说明（避免过度承诺）：
          - 东财板块列表不带类型字段 ⇒ 行业/概念/地域只能按**板块名启发式**划分，界面标注。
          - 本地 `sector` 是历史遗留混合串，行业与概念混在一起，**原样展示、不擅自归类**。
          - 该文件的 `concept_boards`/`industry_boards` 字段 **0/5041 全空**（从未写入），故不读。

        与 `load_stock_chart` 同契约：**永不抛**，失败置 `error` 且 `ok=False`。
        """
        out = {"code": str(code), "name": None, "ok": False, "error": None,
               "business_summary": "", "sector": "", "sector_list": [],
               "local_concepts": [], "boards": [], "boards_source": None,
               "local_role": None, "local_role_reason": None,
               "profile": None, "profile_pending": False,
               "boards_note": "东财口径；行业/概念/地域按板块名启发式划分"}
        try:
            jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
            info = jy.get(str(code).split("_")[0]) if isinstance(jy, dict) else None
            if isinstance(info, dict):
                out["name"] = info.get("name")
                out["business_summary"] = str(info.get("business_summary") or "").strip()
                sec = str(info.get("sector") or "").strip()
                out["sector"] = sec
                out["sector_list"] = [s.strip() for s in sec.split("/") if s.strip()]
                out["local_concepts"] = [s for s in _concept_concepts(info).split("|") if s]
                # 2026-10-19：概念注释 {概念: 解释} 下发（前端 chip 悬停显示，医药板块起）
                out["concept_descs"] = _concept_concept_descs(info, out["local_concepts"])
                # 2026-10-24：逐股「为什么算这个概念」（数据要素板块起），资料面板 chip 悬停用
                out["concept_reasons"] = _concept_concept_reasons(info, out["local_concepts"])
                # 2026-10-20：研究核实的静态 龙头/中军（机器人/军工板块整治起）——资料面板徽章
                _role = str(info.get("role") or "").strip()
                if _role in ("龙头", "中军"):
                    out["local_role"] = _role
                    out["local_role_reason"] = str(info.get("role_reason") or "").strip()
            out["ok"] = True
        except Exception as e:
            out["error"] = f"读取本地资料失败: {e}"
            return _clean(out)

        # 公司简介（2026-10-17）：本地一句“主营X”太薄 ⇒ 读 F10 缓存；没缓存就后台补
        try:
            _prof, _pend = self._company_profile(str(code))
            out["profile"] = _prof
            out["profile_pending"] = bool(_pend)
        except Exception:
            out["profile"] = None
            out["profile_pending"] = False

        if live:
            try:
                boards = self._em_stock_boards(str(code))
                if boards:
                    out["boards"] = boards
                    out["boards_source"] = "em"
                else:
                    out["error"] = "东财所属板块取不到（风控或网络）"
            except Exception as e:                # 兜底：本地层仍可用
                out["error"] = f"东财取数失败: {e}"
        return _clean(out)

    # ---------- K线 cache-first（2026-10-04） ----------
    def _cache_chart(self, key, res):
        """写内存图表缓存（容量上限 500，防全池无界增长）。"""
        if not hasattr(self, "_stock_chart_cache"):
            self._stock_chart_cache = {}
        if len(self._stock_chart_cache) > 500:
            self._stock_chart_cache.clear()
        self._stock_chart_cache[key] = (datetime.now(), res)


    def warm_stock_profile(self, code):
        """**后台**预取公司简介（K 线弹窗一打开就调）。立即返回，不等网络。

        2026-10-20 owner：「业务简介特别的慢」。慢在**缓存没命中**：`_company_profile`
        发现 miss 才 kick 后台抓取，而用户往往开图后立刻点「📋 公司资料」⇒ 正好撞在
        "还没抓完"那一段上。开图就先预取，把这段等待挪到用户看图的几秒里。
        已在缓存/正在抓 ⇒ 什么都不做（`inflight` 单飞）。
        """
        try:
            self._company_profile(str(code))
        except Exception:
            _swallow("gui.warm_stock_profile")  # 原裸 pass：计数化（P1-6），行为等价
        return {"ok": True, "code": str(code)}


    def _handshake(self, res, version):
        """版本握手：数据未变只回 {unchanged:true}（省掉 ~300KB 过桥 + 重画）。"""
        _v = res.get("version")
        if version is not None and _v is not None and version == _v:
            return {"code": res.get("code"), "available": True, "unchanged": True, "version": _v}
        return res

    def _serve_payload_cache(self, code, version, want_minutes=False, allow_network=False,
                             period=None):
        """盘后预下载/机会式落盘的图表 payload 命中 → 瞬开结果；未命中返回 None。

        want_minutes 但 payload 内无分时 ⇒ 返回 None（落到重建带分时）。
        `period`（2026-10-20）：只要求**当前切换到的那个分钟档**在 payload 里即可。
        原来要求三档齐全 ⇒ 打开一个分钟 Tab 会串行抓三档（4.8s）；现在按需只抓一档。
        period 为空（预下载/旧调用）仍按三档齐全判。
        allow_network：payload 的日线停在上一交易日时，是否允许拉一次**单只快照**
        补当日 forming bar（K 线弹窗自己那一只：True；批量/热路径：False）。
        """
        try:
            import core.chart_cache as _cc
            hit = _cc.load_payload(code)
            if not hit:
                return None
            # schema<4 的旧档一律不可信 ⇒ 重建一次：
            #   · <2：10min 合成有 bug / 不足 30 根；
            #   · <3：科创板(688)的**成交量单位没归一**（腾讯按股、其余按手，差 100 倍）⇒
            #     那一档算出来的成交额能到 2000 亿（owner 截图）。这条闸原来只判在
            #     `want_minutes` 里面，日 K 视图照样会回放旧档 ⇒ 现在**所有视图**都拦。
            #   · <4（2026-10-30）：min5/min10 只有 320 根；展示档已加深到近 3 个月
            #     （MIN_BARS_CHART 3200/1600），旧档切到 5/10 分 Tab 时按需重建一次。
            #   · <5（2026-11-20）：均线改斐波那契 5/13/21/34/55/89/233/610 ⇒ 旧档 ma 是
            #     7 条旧周期，回放会让图上均线整套错位。
            #   · <6（2026-12-05）：均线插入 144（第 7 条）⇒ 旧档 8 条从 233 起错位。
            if int(hit.get("schema") or 0) < 6:
                return None
            # 2026-10-21：payload 里若含**盘中半成品根**（相邻日跳空超过涨跌停上限）⇒ 不可回放。
            # 现场：002929 的 payload 存着 10-20 收 46.10（真实是涨停 51.04），而日线缓存已修好；
            # 若只比"日期/长度"，payload 看着仍是当日的、会被直接回放 ⇒ 图上永远显示错的那根。
            try:
                from core.market_data.tencent_provider import has_impossible_gap
                if has_impossible_gap(hit.get("daily_rows") or [], code):
                    return None
            except Exception:
                _swallow("gui._serve_payload_cache")  # 原裸 pass：计数化（P1-6），行为等价
            if want_minutes:
                _pd = (hit.get("payload") or {}).get("period_data") or {}
                _need = period if period in _MIN_PERIODS else None
                if _need:
                    if not _pd.get(_need):
                        return None
                elif not all(_pd.get(k) for k in ("min10", "min30", "min60", "min120")):
                    return None
            # 2026-10-08: payload 比**日线缓存**旧 ⇒ 判过期、回落日线缓存路径（零网络、序列完整）。
            # 背景：`MAX_DISPLAY_GAP_DAYS=12` 容忍长假，会把「缺了 1 个交易日」的 payload 也当新鲜
            # 直接回放（实测 600362：payload 停在 09-30、日线缓存已到 10-08 ⇒ MA5 用旧序列 ⇒ 误报破5日线）。
            try:
                _dfc = _cc.load_daily_display(code)
                if _dfc is not None and not _dfc.empty:
                    _prows0 = hit.get("daily_rows") or []
                    # 2026-10-20（owner：「日线只显示一部分」）：日线缓存可能是**短窗口**
                    # （扫描写 30~40 根）却比 payload 新 1 天 ⇒ 旧逻辑直接重建，
                    # 用短缓存建出 40 根图、再覆盖掉 800 根的 payload ⇒ 永久只剩一小段。
                    # 缓存明显比 payload 短 ⇒ 不采信它的"更新"，继续回放长 payload。
                    _cache_short = bool(_prows0) and len(_dfc) * 2 < len(_prows0)
                    if (str(hit.get("last_daily_date") or "") < str(_dfc["date"].iloc[-1])[:10]
                            and not _cache_short):
                        return None
                    # 2026-11-03（owner 报「11-02 K 线明显不对」）：payload 与日线缓存**同一天
                    # 但收盘价对不上** ⇒ payload 里存的是盘中快照根。日期/长度闸都拦不住它，
                    # 这里按值比对（>1% 或 >0.011 元）判过期，逼重建。
                    try:
                        _lastd = str(_dfc["date"].iloc[-1])[:10]
                        _pl = next((r for r in reversed(_prows0)
                                    if str(r.get("date"))[:10] == _lastd), None)
                        if _pl is not None:
                            _pc = float(_pl.get("close") or 0)
                            _dc = float(_dfc["close"].iloc[-1])
                            if _pc > 0 and _dc > 0 and abs(_pc - _dc) > max(0.011, _dc * 0.01):
                                return None
                    except Exception:
                        _swallow("gui._serve_payload_cache")  # 原裸 pass：计数化（P1-6），行为等价
                    # 2026-10-12: 除了"更新"，还要看"**更少**"。日线缓存被短窗口写入截短过之后
                    # （`save_daily_cache` 曾是盲覆盖），payload 会带着**残缺序列**被当成新鲜直接回放
                    # —— 日期闸拦不住（实测 600362：缓存 801 根、payload 只 21 根，
                    # 两者末根都是 10-12 ⇒ 判"不旧" ⇒ 回放 21 根 ⇒ 持仓体检 `n < 30` 静默丢行，
                    # owner 报「少了江西铜业」）。这里顺手判长度 ⇒ 触发重建。
                    # 正常情况两者**同为完整序列**（长度≈相等），只有被截短才会差出量级。
                    _prows = hit.get("daily_rows") or []
                    if _prows and len(_prows) * 2 < len(_dfc):
                        return None
            except Exception:
                _swallow("gui._serve_payload_cache")  # 原裸 pass：计数化（P1-6），行为等价
            res = self._payload_to_result(
                hit, code, allow_network=allow_network,
                strip_minutes=not want_minutes,
                keep_minute=(period if want_minutes else None))
            if not res or not res.get("available"):
                return None
            self._cache_chart(f"{datetime.now().strftime('%Y-%m-%d')}_{code}", res)
            return self._handshake(res, version)
        except Exception:
            return None

    def _fetch_daily_bounded(self, code, timeout=6.0, min_rows=0):
        """带硬超时的日线取数（2026-10-06）：防止任何慢/挂死的数据源把 pywebview 主线程冻住。
        超时返回 None（取数线程继续在后台跑完，不回收）。指数走 `index_daily`（`daily` 解不了指数码）。

        2026-10-18：**K 线弹窗的单只取数改为腾讯优先**。实测同一台机器 `facade.daily()`（GM 优先）
        对单只在 **0.8~6.6s** 之间波动（GM 单 worker + 4.5s 限流窗）；而腾讯日线走 keep-alive
        + 磁盘缓存，通常 <0.5s。K 线是展示用途，不需要 GM 的"与自动盘同源"保证。
        对**本地名表不认识的码**（用户手输错码，如 688374）腾讯返回空即**快速失败**——
        不再白等 GM 的限流窗（实测从 6.4s 降到 <1s）。"""
        import concurrent.futures as _cf
        _c = str(code).split("_")[0]
        _is_index = _c[:2].lower() in ("sh", "sz", "bj") and _c[2:].isdigit()
        try:
            from core.market_data import get_provider
            from core.position_builder import fetch_daily_kline
        except Exception:
            return None

        def _go():
            if _is_index:
                # 传 end_date ⇒ provider **不回写**共享长历史缓存（否则 400 行会静默截短 index_*.json）
                return get_provider().index_daily(_c, 400,
                                                  end_date=datetime.now().strftime("%Y-%m-%d"))
            try:
                from core.market_data.tencent_provider import TencentProvider
                d = TencentProvider().daily(_c, min_rows=int(min_rows or 0))
                if d is not None and not d.empty:
                    return d
                # 腾讯**明确返空**（源里没有这只票，如手输错码 688374）⇒ 返回**空帧**（不是 None），
                # 让调用方区分"明确没数据"与"超时"，从而快速失败、不再等 GM 的 4.5s 限流窗。
                return d
            except Exception:
                _swallow("gui._go")  # 原裸 pass：计数化（P1-6），行为等价
            # 腾讯**异常**（网络/WAF）才走 GM 兜底 —— 此时 GM 有可能救回
            return fetch_daily_kline(_c)
        ex = _cf.ThreadPoolExecutor(max_workers=1)
        try:
            return ex.submit(_go).result(timeout=timeout)
        except Exception:
            return None
        finally:
            ex.shutdown(wait=False)

    def _daily_rows_cache_first(self, code, allow_network=False):
        """盘后预下载的日线历史缓存（+当日 forming bar）→ rows；miss 返回 []。

        补当日 bar **复用 `_today_forming_bar`（走 load_quotes 批量快照）**，不用
        `facade.append_forming_bar` —— 后者会**逐只单打一次网络快照**（实测 ~1.9s/只）。
        allow_network=True 时，不在批量快照池里的票会单独打一次快照（K 线弹窗自己那一只）。
        """
        try:
            import core.chart_cache as _cc
            df = _cc.load_daily_display(code)
            if df is None or df.empty:
                return []
            rows = [{"date": str(_r.date), "open": float(_r.open), "close": float(_r.close),
                     "high": float(_r.high), "low": float(_r.low), "volume": float(_r.volume)}
                    for _r in df.itertuples(index=False)]
            try:
                _now = datetime.now()
                _today = _now.strftime("%Y-%m-%d")
                _last = str(rows[-1]["date"]) if rows else ""
                # 周末/盘前**不补**：那时的快照 `ts_date` 必然是上一交易日，白打一次网络
                # （原来每次开图都要多 ~0.3s，周末尤其明显）。
                _can_probe = (_now.weekday() < 5 and _now.strftime("%H:%M") >= "09:15")
                if _last < _today and _can_probe:
                    bar = self._today_forming_bar(code, allow_network=allow_network)
                    if bar and str(bar["date"]) > _last:
                        rows.append(bar)
            except Exception:
                _swallow("gui._daily_rows_cache_first")  # 原裸 pass：计数化（P1-6），行为等价
            return rows
        except Exception:
            return []

    def _payload_to_result(self, hit, code, allow_network=False, strip_minutes=False,
                           keep_minute=None):
        """payload 缓存 → 结果 dict。日内（可能出新 bar）把当日那根补进 daily 序列并重算日线指标；
        非交易时段直接返回收盘态（真·瞬开）。其他周期/箱体/通道沿用收盘态（≤1 根偏差）。

        `strip_minutes`（2026-10-20）：日/周/月视图不把 10/30/60 分序列发给前端
        （payload 里三档 320 根 ≈ 2/3 体积，桥传输+首帧渲染都变慢）；切到分钟 Tab 时
        前端会带 period 再取一次，这样首屏只传当前周期。
        """
        import copy
        payload = copy.deepcopy(hit.get("payload") or {})
        if not payload:
            return None
        payload["code"] = code
        payload.setdefault("name", code)
        # 买卖点标记（2026-10-21 owner）：成交台账按 code 精简行挂顶层 trades 键。
        # 放最前面：后面 `_rebuild_payload_daily` 重算 version 时要把它混进签名。
        payload["trades"] = _chart_trades(code)
        daily_rows = list(hit.get("daily_rows") or [])
        last = str(hit.get("last_daily_date") or "")
        _now = datetime.now()
        _today = _now.strftime("%Y-%m-%d")
        _in_session = (_now.weekday() < 5 and _now.strftime("%H:%M") >= "09:30")
        _new_bar_possible = (last < _today and _in_session)
        # 2026-10-20（688003 天准科技：已站上 10 日线但日线显示在下方）：
        # **payload 里已经带了今天那一根**时，原来这条分支直接跳过 —— 可那根是开盘时
        # 写下的半成品（实测 09:31 的 close=61.08，当日实际 66.42），而 payload 的新鲜度
        # 只看 `last_daily_date == 今天` ⇒ 一整天不再更新，均线全按 9 小时前的价算。
        # 所以 **last == 今天** 时同样要拿实时快照把那一根**替换**掉。
        _today_bar_refresh = (last == _today and _in_session)
        if _new_bar_possible or _today_bar_refresh:
            bar = self._today_forming_bar(code, allow_network=allow_network)
            if bar and str(bar["date"]) == last and daily_rows:
                try:
                    self._rebuild_payload_daily(payload, daily_rows[:-1] + [bar])   # 覆盖半成品
                except Exception:
                    _swallow("gui._payload_to_result")  # 原裸 pass：计数化（P1-6），行为等价
            elif bar and str(bar["date"]) > last:
                try:
                    self._rebuild_payload_daily(payload, daily_rows + [bar])
                except Exception:
                    _swallow("gui._payload_to_result")  # 原裸 pass：计数化（P1-6），行为等价
        _pdta = payload.get("period_data") or {}
        if strip_minutes:
            for _k in _MIN_PERIODS:
                _pdta.pop(_k, None)
        elif keep_minute in _MIN_PERIODS:
            # 分钟视图只带当前 Tab 的那一档（磁盘 payload 仍是各档齐全，切 Tab 再按需取）
            for _k in _MIN_PERIODS:
                if _k != keep_minute:
                    _pdta.pop(_k, None)
        # 老 payload 里没有 amount（成交额是 2026-10-20 新增的）⇒ 就地用 volume+ohlc 补，
        # 不必等重建。口径与 `_ensure_amount` 完全一致：(high+low+close)/3 × volume × 100。
        # `_to_series` 的 ohlc = [open, close, low, high]。
        for _k in ("daily",) + _MIN_PERIODS:
            _s = _pdta.get(_k) or {}
            # 指数不补成交额（点位 × 量没有意义）
            if (_s and not _index_code(code) and "amount" not in _s
                    and _s.get("volume") and _s.get("ohlc")):
                try:
                    _s["amount"] = [round((o[3] + o[2] + o[1]) / 3.0 * float(v) * 100.0)
                                    for v, o in zip(_s["volume"], _s["ohlc"])]
                except Exception:
                    _swallow("gui._payload_to_result")  # 原裸 pass：计数化（P1-6），行为等价
        # 重算 version：磁盘 payload 里的旧版本号不含 trades 段；必须混入成交签名
        # （条数 + 末笔 ts），否则新导入的成交被前端「unchanged 不刷新」握手吞掉。
        payload["version"] = self._chart_version(_pdta, payload.get("trades"))
        return _attach_divergence(payload)


    def _mk_forming_bar(self, today, px, o, h, l, v):
        """造「当日 forming bar」；**无成交且无振幅 ⇒ 返回 None**（视为还没开始交易）。

        ⚠️ 2026-10-11 事故：集合竞价后、开盘前（如 09:28）快照会给出 price=**开盘价**、vol=0，
        照此造 bar 得到 `O=H=L=C`、`volume=0` 的假当日根，被写进 chart_payload。
        实测 600362：假根 close=41.5 ⇒ cur(41.5) < MA5(41.57) ⇒ **误报「破5日线」**，
        而真实 10-09 收盘是 42.51（站上）。旧代码只闸 `_px > 0`，拦不住这种盘前占位。
        判据用「成交量≤0 **且** 高==低」——不依赖 vol_hand 字段存在（缺字段时不会误杀正常盘中根）。
        """
        if px is None or px <= 0:
            return None
        o = o or px
        h = h or px
        l = l or px
        v = v or 0.0
        if float(v) <= 0 and float(h) == float(l):
            return None
        return {"date": today, "open": o, "high": h, "low": l, "close": px, "volume": v}

    def _today_forming_bar(self, code, allow_network=True):
        """腾讯快照 → 当日 forming bar（ts_date 闸，与 facade._maybe_append_forming 同口径）。

        2026-10-06：**优先复用 `load_quotes` 每 10s 批量拉的快照**（含 ts_date/open/high/low/vol_hand）
        —— 小池标的零额外网络；快照非当日（休市/假期）直接判「不补」，不再白打一次 1.9s 的单只快照。

        allow_network=False：不在批量快照内就**不单独打网络**（快路径用，保证打开即出图）。
        """
        try:
            base = str(code).split("_")[0]
            today = datetime.now().strftime("%Y-%m-%d")
            _c = getattr(self, "_quotes_snaps", None)
            if _c and (_time_mod.time() - _c[0]) < 120:
                _s = (_c[1] or {}).get(base)
                if _s:
                    if _s.get("ts_date") != today:
                        return None       # 快照非当日 ⇒ 休市/假期，不补（免无谓网络）
                    _px = _s.get("price") or 0
                    if _px > 0:
                        # ⚠️ 批量快照的 `vol_hand` 对**科创板(688)是「股」**（腾讯按板块给不同单位），
                        #    而 forming bar 要写进按「手」的日线序列 ⇒ 这里必须 ÷100。
                        #    这就是 owner 截图里「10-20 那根成交额画到 2000 亿」的直接来源：
                        #    该票在批量快照池里（持仓/watchlist），拿到的是 24,597,313 股。
                        _v = _s.get("vol_hand")
                        if _v and base.startswith("688"):
                            try:
                                _v = float(_v) / 100.0
                            except (TypeError, ValueError):
                                _v = None
                        return self._mk_forming_bar(today, _px, _s.get("open"), _s.get("high"),
                                                    _s.get("low"), _v)
            if not allow_network:
                return None               # 快路径：不在批量快照内即不补（不打网络）
            # 回退：单只快照（网络）。**2026-10-21：腾讯优先，GM 只做兜底。**
            # 为什么：`get_provider().snapshot()` 是 GM 优先，而 GM 调用池**只有 1 个 worker**
            # （`facade._gm_call`，为硬超时故意如此）。开 K 线时若后台预热/标签/扫描正在排队，
            # 这一只快照就得排在**它们后面**——实测开图时本函数耗时 **8.5s**（单独跑只要 0.3s），
            # 是 `load_stock_chart` 越过前端 20s 投递上限的主项（`bench_boot5` 分阶段计时）。
            # K 线弹窗是展示用途，不需要"与自动盘同源"的 GM 保证 —— 与 2026-10-18 日线取数
            # 改腾讯优先同一取舍；腾讯直连也绕开 `_gm_ok` 的半开探针窗。
            snap, _from_tx = None, False
            try:
                from core.market_data.tencent_provider import TencentProvider
                snap = TencentProvider().snapshot([base]).get(base)
                _from_tx = True
            except Exception:
                snap = None
            if not snap or not snap.get("price"):
                from core.market_data import get_provider
                snap, _from_tx = get_provider().snapshot([base]).get(base), False
            if not snap or not snap.get("price"):
                return None
            if snap.get("ts_date") != today:
                return None
            px = snap["price"]
            _v = snap.get("volume")
            # 腾讯 f[6] 成交量**按板块不同单位**：主板/创业板/ETF 是「手」、科创板 688 是「股」，
            # 差 100 倍（memory: qt_quote_volume_unit_by_board）。forming bar 要写进按「手」的
            # 日线序列 ⇒ 688 必须 ÷100（与上面批量快照分支同口径）。GM 那份本来就是手，别再除。
            if _from_tx and _v and str(base).startswith("688"):
                try:
                    _v = float(_v) / 100.0
                except (TypeError, ValueError):
                    _v = None
            return self._mk_forming_bar(today, px, snap.get("open"), snap.get("high"),
                                        snap.get("low"), _v)
        except Exception:
            return None

    def _rebuild_payload_daily(self, payload, daily_rows):
        """用 raw daily rows 重算日线序列，替换 payload 的 daily + current_price + version。"""
        import pandas as pd
        df = pd.DataFrame(daily_rows)
        df["date"] = pd.to_datetime(df["date"])
        df = df.sort_values("date").reset_index(drop=True)
        d = _calc_ma_and_indicators(df)
        payload["period_data"]["daily"] = _to_series(d)
        payload["current_price"] = round(float(d["close"].iloc[-1]), 3)
        # trades 段必须与两条建图路径同口径（`_payload_to_result` 已先把 trades 挂进 payload）
        payload["version"] = self._chart_version(payload["period_data"],
                                                 payload.get("trades"))

    def _patch_daily_today(self, df, code):
        """日线序列里「今天那一根」用**实时快照**覆盖掉缓存里的半成品（2026-10-20）。

        为什么必须有（owner 报 688003 天准科技「已经爬上了 10 日均线，日线显示不对」）：
        本地日线缓存/图表 payload 的当日根是**开盘那会儿**写下的快照（实测 688003 的缓存
        09:31:26 落盘，close=61.08 / high=61.99），而 `daily_kline` 的新鲜度闸只看
        `date == 今天` ⇒ 一整天都被当成"新鲜"不再更新。于是 MA5/MA10/MA20、current_price、
        支撑压力/箱体全部按 9 小时前的价格算；真实当日 66.42、high 67.98 ⇒ 明明站上 MA10
        却画在下方。

        边界：只在「末根 == 今天 且 已开盘」时动手；同票 20 秒内复用快照（体检会逐只调用，
        别把批量快照打爆）。**取不到快照 / 日期对不上 ⇒ 原样返回**，绝不猜、不造根
        （沿用 `_mk_forming_bar` 的盘前假根闸）。
        """
        try:
            if df is None or getattr(df, "empty", True) or "date" not in df.columns:
                return df
            _now = datetime.now()
            if _now.weekday() >= 5 or _now.strftime("%H:%M") < "09:30":
                return df
            _today = _now.strftime("%Y-%m-%d")
            if str(df["date"].iloc[-1])[:10] != _today:
                return df          # 末根不是今天 ⇒ 交给"补当日根"那套逻辑，本函数不造根
            _key = str(code).split("_")[0]
            _memo = getattr(self, "_daily_patch_memo", None)
            if _memo is None:
                _memo = self._daily_patch_memo = {}
            _ts = _time_mod.time()
            _hit = _memo.get(_key)
            if _hit is not None and (_ts - _hit[0]) < 20:
                bar = _hit[1]
            else:
                bar = self._today_forming_bar(code, allow_network=True)
                _memo[_key] = (_ts, bar)
            if not bar or str(bar.get("date")) != _today:
                return df
            out = df.copy()
            _i = out.index[-1]
            for _k in ("open", "high", "low", "close", "volume"):
                if _k in out.columns and bar.get(_k) is not None:
                    out.at[_i, _k] = float(bar[_k])
            return out
        except Exception:
            return df

    def _build_chart_from_df(self, df, out, code, min_frames=None, want_min_period=None):
        """由日线 DataFrame 构建 K 线弹窗数据（MA/MACD/RSI/BOLL + 周/月/30分/60分 + 支撑箱体通道）。

        min_frames: {"min30": df, "min60": df} 直接注入（测试用，避免联网）；None → 自行取数
        （仅普通个股；指数/em 标的跳过 ⇒ 这两个 Tab 显示「无分时数据」）。
        注：levels/boxes/channel/current_price **仍只用日线算、全 Tab 共用**（owner 2026-10-04 决定）。
        """
        import pandas as pd

        calc_ma_and_indicators = _calc_ma_and_indicators   # 模块级（2026-10-04 抽出，供 payload 补 bar 复用）

        # 2026-10-20（owner 报 688003 天准科技「已经站上 10 日线，日线却显示不对」）：
        # 日线序列里**今天那一根**常常是缓存里 **09:3x 写下的半成品**（实测 close 61.08，
        # 而当日实际 66.42，高 67.98）——所有均线都建立在它之上 ⇒ 整张图按 9 小时前的价算。
        # 这里在算指标**之前**用实时快照把当日根换掉（取不到就原样，绝不猜）。
        df = self._patch_daily_today(df, code)
        df = _ensure_amount(df, code)    # 成交额（2026-10-20：面板改画成交额）
        daily = calc_ma_and_indicators(df)
        # 指数没有 amount（见 `_ensure_amount`）⇒ 聚合字典要按**实际列**拼，不能写死
        _agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        if "amount" in df.columns:
            _agg["amount"] = "sum"
        weekly = calc_ma_and_indicators(df.resample("W-FRI", on="date").agg(
            _agg).dropna().reset_index())
        # 月线频率兼容：pandas≥2.2 用 "ME"，旧版用 "M"
        # 2026-08-24 fix: pandas 3.x 次版本为 0，原 split[1]>="2" 误判为旧 "M"(已移除)；用版本元组比较
        _maj, _min = (int(x) for x in pd.__version__.split(".")[:2])
        _month_freq = "ME" if (_maj, _min) >= (2, 2) else "M"
        monthly = calc_ma_and_indicators(df.resample(_month_freq, on="date").agg(
            _agg).dropna().reset_index())

        to_series = _to_series   # 模块级（2026-10-04 抽出）

        out["period_data"] = {
            "daily": to_series(daily),
            "weekly": to_series(weekly),
            "monthly": to_series(monthly),
        }

        # 30分/60分（2026-10-04）：原生分钟线，日期带时间。取不到就**不放这两个键**，
        # 前端据此显示「该周期无分时数据」，而不是抛错。
        _raw = min_frames
        if _raw is None:
            _raw = {}
            _c = str(code).split("_")[0]
            if not _c.startswith("em"):      # em 是合成标的(如A股平均股价)，无分时源
                # 2026-10-20 提速：三个分钟档**并行取**。原来串行 3×~1.6s=4.8s，
                # 是 `load_stock_chart 4839ms`（gui_slow_calls.log）的主要来源。
                _jobs = tuple((k, _MIN_PERIOD_FREQ[k]) for k in _MIN_PERIODS)
                if want_min_period in _MIN_PERIODS:
                    # 2026-10-20：按需只取当前 Tab 的分钟档（切到哪个抓哪个），
                    # 不再为了一个 Tab 把各档全抓（首次切分钟从 ~4.8s 降到 ~1s 内）。
                    _jobs = ((want_min_period, _MIN_PERIOD_FREQ[want_min_period]),)
                try:
                    import concurrent.futures as _cf
                    with _cf.ThreadPoolExecutor(max_workers=3,
                                                thread_name_prefix="minfetch") as _ex:
                        _futs = {k: _ex.submit(_fetch_min_bars, _c, f) for k, f in _jobs}
                        for k, _fu in _futs.items():
                            try:
                                _raw[k] = _fu.result()
                            except Exception:
                                _raw[k] = None
                except Exception:
                    for _key, _freq in _jobs:      # 线程池不可用：退回串行（行为不变）
                        try:
                            _raw[_key] = _fetch_min_bars(_c, _freq)
                        except Exception:
                            _raw[_key] = None
            else:
                # 2026-10-26：em 合成标的（平均股价等）没有腾讯/tushare 分时源，但**通达信本地**
                # 可能下载过 5 分钟线（`vipdoc/*/fzline/*.lc5`）。读不到就什么都不放 ⇒
                # 仍走原来的「该周期无分时数据」，行为不变。
                _keys = ([want_min_period] if want_min_period in _MIN_PERIODS
                         else list(_MIN_PERIODS))
                for _key in _keys:
                    _mf = self._tdx_min_df(_c, _MIN_PERIOD_MINUTES[_key])
                    if _mf is not None and not _mf.empty:
                        _raw[_key] = _mf
        _frames = {"daily": daily, "weekly": weekly, "monthly": monthly}
        for _key in _MIN_PERIODS:
            _mf = (_raw or {}).get(_key)
            # 太短算不出 MA20/BOLL，放出来只会是一片空缺
            if _mf is None or getattr(_mf, "empty", True) or len(_mf) < 30:
                continue
            _mf = _mf.rename(columns={"time": "date"}) if "time" in _mf.columns else _mf
            _mf = _ensure_amount(_mf, code)    # 分钟档同样下发成交额
            _frames[_key] = _mf
            out["period_data"][_key] = to_series(calc_ma_and_indicators(_mf), intraday=True)

        # 黄金分割按周期各算一份（前端切 Tab 即换锚点）
        for _name, _d in _frames.items():
            out["period_data"][_name]["fib"] = self._calc_fibonacci(_d, _name)
        out["levels"] = self._calc_support_resistance(daily)
        out["boxes"] = self._detect_boxes(daily)
        out["channel"] = self._detect_channel(daily)
        out["current_price"] = round(float(daily["close"].iloc[-1]), 3)
        # 买卖点标记（2026-10-21 owner）：券商成交台账 → 顶层 trades 键，前端在 K 线主图
        # 叠 B/S 三角。读文件带 mtime 缓存；台账没导入过 ⇒ 空表，图表照常。
        out["trades"] = _chart_trades(code)
        # 数据身份版本号（不是时间）：前端拿它做「没变就别重传/重画」的握手，见 load_stock_chart。
        out["version"] = self._chart_version(out["period_data"], out["trades"])
        out["available"] = True
        _attach_divergence(out)      # 各周期顶/底背离标注（只读展示）
        return out


    def _chart_version(self, period_data, trades=None):
        """数据身份版本号：各周期 (末日期:根数) 串联 + 成交标记签名（t<条数>:<末笔ts>）。
        build 与 payload 补 bar 共用，保证握手一致。
        trades 段是 2026-10-21 加的——版本号原来只覆盖 period_data，新导入的成交会被
        前端「unchanged 不刷新」握手吞掉，图上看不到新买卖点。trades=None（老调用）
        保持旧格式，行为不变。"""
        def _sig(k):
            _s = (period_data or {}).get(k)
            _d = (_s or {}).get("dates") or []
            return f"{_d[-1]}:{len(_d)}" if _d else "-:0"
        _v = "|".join(_sig(k) for k in
                      ("daily", "weekly", "monthly") + _MIN_PERIODS)
        if trades is not None:
            _v += f"|t{len(trades)}:{trades[-1]['ts'] if trades else '-'}"
        return _v

    def _detect_boxes(self, daily):
        """箱体检测薄封装；as-of 规则为 now_dt = _dt.datetime.strptime(str(last_date)[:10], "%Y-%m-%d")。"""
        return _chart_analytics._detect_boxes(daily)

    def _detect_channel(self, daily):
        return _chart_analytics._detect_channel(daily)

    def _calc_support_resistance(self, daily):
        return _chart_analytics._calc_support_resistance(daily)

    def _calc_fibonacci(self, daily, period="daily"):
        return _chart_analytics._calc_fibonacci(daily, period)

    # ---------- 选股猎手（概念评分，与 Excel 报告一致） ----------
    def run_hunter(self, date=None, auto=False):
        """后台运行选股猎手（**子进程**，2026-11-22 P2-4），立即返回；前端轮询 hunter_progress 看进度。

        子进程 = `sys.executable core/hunter_worker.py --date <date>`，管线本体复用
        `_load_hunter_impl` 唯一真源；stdout/stderr 落 t_io/logs/hunter_run_{ts}.log，
        进度走 hunter_run_status.json、结果走 hunter_run_result.json（monitor 线程回收）。
        auto=True 为保留参数（原定时自动运行已删，见 2026-10-10 owner 需求6）：
        该分支只在候选集变化时才推飞书；手动运行(auto=False)每次都推。
        """
        date = date or datetime.now().strftime("%Y-%m-%d")
        with _HUNTER_PROC_LOCK:
            if HUNTER_RUN_STATE.get("running") and HUNTER_RUN_STATE.get("date") == date:
                return {"started": True, "running": True, "date": date}
            if HUNTER_RUN_STATE.get("running"):
                # 另一日期正在跑：两个子进程会写**同一份**状态/结果档 ⇒ 拒跑（防重入）。
                # 原线程版这里会叠加起跑、互相覆盖 HUNTER_RUN_STATE，子进程化必须收紧。
                return {"started": False, "running": True,
                        "date": HUNTER_RUN_STATE.get("date"),
                        "error": f"选股猎手正在运行（{HUNTER_RUN_STATE.get('date')}），结束后重试"}
            # 残留子进程（状态未标 running 但进程还活着，理论上 monitor 会收尾，兜底）⇒
            # 先收尸再起跑，防两个 worker 同时写状态档。
            _old = _HUNTER_PROC.get("proc")
            if _old is not None:
                try:
                    if _old.poll() is None:
                        _old.terminate()
                except Exception:
                    _swallow("gui.run_hunter")  # 原裸 pass：计数化（P1-6），行为等价
                _HUNTER_PROC["proc"] = None
            _fp_old = _HUNTER_PROC.get("log_fp")
            if _fp_old is not None:
                try:
                    _fp_old.close()
                except Exception:
                    _swallow("gui.run_hunter")  # 原裸 pass：计数化（P1-6），行为等价
                _HUNTER_PROC["log_fp"] = None
            # 清除旧结果，防读到上一个日期的缓存
            HUNTER_RUN_STATE["date"] = date
            HUNTER_RUN_STATE["running"] = True
            HUNTER_RUN_STATE["result"] = None
            _log_fp = None
            try:
                LOGS_DIR.mkdir(parents=True, exist_ok=True)
                _log_fp = open(LOGS_DIR / f"hunter_run_{datetime.now():%Y%m%d_%H%M%S}.log", "a",
                               encoding="utf-8", errors="replace")
                _log_fp.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 猎手子进程启动 "
                              f"date={date} =====\n")
                _log_fp.flush()
                # 首拍进度（worker 首写前的空窗）：父进程先落一份，前端立即有画面
                _write_json_atomic(_HUNTER_STATUS_FP,
                                   {"running": True, "date": date, "pid": None,
                                    "phase": "启动子进程", "done": 0, "total": 0,
                                    "msg": "", "ts": _time_mod.time()})
                proc = subprocess.Popen(
                    [sys.executable, str(_HUNTER_WORKER), "--date", date,
                     "--parent-pid", str(os.getpid()),
                     "--status-file", str(_HUNTER_STATUS_FP),
                     "--result-file", str(_HUNTER_RESULT_FP)],
                    cwd=str(BASE),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    stdout=_log_fp, stderr=subprocess.STDOUT)
                _HUNTER_PROC["proc"] = proc
                _HUNTER_PROC["log_fp"] = _log_fp
                _t0 = _time_mod.time()
            except Exception as e:
                if _log_fp is not None:
                    try:
                        _log_fp.close()
                    except Exception:
                        _swallow("gui.run_hunter")  # 原裸 pass：计数化（P1-6），行为等价
                HUNTER_RUN_STATE["running"] = False
                HUNTER_RUN_STATE["result"] = {"available": False,
                                              "error": f"猎手子进程启动失败: {e}"}
                return {"started": False, "running": False, "date": date,
                        "error": str(e)[:150]}

        def _work():
            """子进程回收线程：wait → 读结果档 → 推送 → 复位状态（与原线程版同序同契约）。"""
            try:
                _rc = proc.wait()
                res = None
                try:
                    _d = json.loads(_HUNTER_RESULT_FP.read_text(encoding="utf-8"))
                    # 日期匹配 + 文件新于本次起跑（防吃到上一轮的残留结果档）
                    if (isinstance(_d, dict) and str(_d.get("date")) == str(date)
                            and _HUNTER_RESULT_FP.stat().st_mtime >= _t0 - 1):
                        res = _d.get("result")
                except Exception:
                    res = None
                if not isinstance(res, dict):
                    res = {"available": False,
                           "error": f"猎手子进程异常退出（code={_rc}），"
                                    f"详见 t_io/logs/hunter_run_*.log"}
                HUNTER_RUN_STATE["result"] = res
                # 2026-09-29 owner 拍板：**盘中手动运行只算不推**。
                # 背景：盘中 GO 列现在会算出候选（见 _hunter_build_conformance），而手动运行是
                # dedup=False（每次全推）⇒ 反复点「刷新数据」会把飞书群刷屏。
                # 定时自动档(auto)盘中的建仓推送**保持原样**——2026-09-21 拍板放开的正是它。
                if auto or not _hunter_is_intraday(date):
                    self._push_hunter_build_candidates(res, date, dedup=auto)
            except Exception as e:
                HUNTER_RUN_STATE["result"] = {"available": False, "error": f"选股猎手运行失败: {e}"}
            finally:
                HUNTER_RUN_STATE["running"] = False
                with _HUNTER_PROC_LOCK:
                    if _HUNTER_PROC.get("proc") is proc:
                        _HUNTER_PROC["proc"] = None
                        _HUNTER_PROC["log_fp"] = None
                try:
                    _log_fp.close()
                except Exception:
                    _swallow("gui._work")  # 原裸 pass：计数化（P1-6），行为等价

        _th.Thread(target=_work, daemon=True, name="hunter-proc-mon").start()
        return {"started": True, "running": True, "date": date}

    def _push_hunter_build_candidates(self, res, date, dedup=False):
        """猎手跑完后，把「符合建仓条件」的股票**按板块逐条**推送到飞书（无候选则不推）。

        口径 = GUI「建仓」列的绿色 x·GO —— 即 _hunter_build_conformance 的时机门控
        （市场有方向/多头结构/回撤到位/金叉加分）。2026-09-21 owner 需求。

        dedup=True（定时自动运行）：**按板块去重** —— 某板块候选集与当日已推的相同则跳过，
        出现新票才推该板块；dedup=False（手动运行）每次全推。
        任何失败只打印，绝不影响猎手结果。可用 stock_hunter/config.json 的
        feishu.push_build_signals=false 关闭。
        """
        try:
            from modules.push_feishu import build_build_candidates, send_build_candidates
            import modules.data_loader as _hdl
            _cfg = _hdl.load_config()
            if not (_cfg.get("feishu", {}) or {}).get("push_build_signals", True):
                print("[建仓推送] 已由配置关闭（feishu.push_build_signals=false），跳过")
                return
            groups = build_build_candidates((res or {}).get("sector_stocks") or {})
            if not groups:
                print("[建仓推送] 无符合建仓条件的股票，跳过")
                return
            _d = str(date).replace("-", "")

            # 当日已推状态（按板块记候选集）；跨日自然清空
            _prev = _load_json(_HUNTER_BUILD_PUSHED_FP, {}) or {}
            _pushed = dict(_prev.get("sectors") or {}) if str(_prev.get("date")) == _d else {}
            if dedup:
                _todo = [g for g in groups
                         if _pushed.get(g["sector"]) != sorted(s["代码"] for s in g["stocks"])]
                if not _todo:
                    print(f"[建仓推送] 各板块候选集均未变化，跳过（{len(groups)} 个板块）")
                    return
                groups = _todo

            total = sum(len(g["stocks"]) for g in groups)
            r = send_build_candidates(_cfg, groups, _d)

            # 记录已推板块的候选集（自动/手动都记，供后续自动运行比对）
            for g in groups:
                _pushed[g["sector"]] = sorted(s["代码"] for s in g["stocks"])
            try:
                _HUNTER_BUILD_PUSHED_FP.write_text(json.dumps(
                    {"date": _d, "sectors": _pushed,
                     "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False),
                    encoding="utf-8")
            except Exception:
                _swallow("gui._push_hunter_build_candidates")  # 原裸 pass：计数化（P1-6），行为等价
            print(f"[建仓推送] {total} 只 / {len(groups)} 个板块 → 成功{r.get('sent')} 失败{r.get('failed')}")
        except Exception as e:
            print(f"[建仓推送] 失败（已忽略，不影响猎手）: {str(e)[:150]}")

    def hunter_progress(self):
        """返回选股猎手运行进度（供前端进度条轮询）。

        2026-11-22（P2-4）：管线在**子进程**里跑，进度经 `hunter_run_status.json`
        回传（worker ~0.8s 一写）；文件缺失/日期不符时回落进程内 MARKET_PROGRESS
        （兼容旧路径与单测），返回结构与前端契约完全不变。
        """
        mp = None
        try:
            _d = json.loads(_HUNTER_STATUS_FP.read_text(encoding="utf-8"))
            if isinstance(_d, dict) and str(_d.get("date")) == str(HUNTER_RUN_STATE.get("date")):
                mp = _d
        except Exception:
            mp = None
        if mp is None:
            try:
                from modules.market_data import MARKET_PROGRESS as _MP
                mp = dict(_MP)
            except Exception:
                mp = {"running": False, "phase": "", "done": 0, "total": 0, "msg": ""}
        return {
            "running": bool(HUNTER_RUN_STATE.get("running")),
            "ready": bool(HUNTER_RUN_STATE.get("result")),
            "date": HUNTER_RUN_STATE.get("date"),
            "phase": mp.get("phase", ""),
            "done": int(mp.get("done") or 0),
            "total": int(mp.get("total") or 0),
            "msg": mp.get("msg", ""),
        }


    # ---------- 价格突破提醒（2026-10-28 owner）----------
    # K 线图上画价位线 → **每次**穿越 main.py 的 10s watcher 都推飞书、GUI 轮询到事件后响铃。
    # 存储/读写全部走 `core.price_alerts`（GUI 与 main.py 两个进程共用，原子落盘）。
    def save_price_box(self, code, upper, lower, x0=None, x1=None, ref_px=None):
        """存一个画框（K线工具栏「▭ 画框」拖出来的矩形）。

        上沿向上突破 / 下沿向下跌破**每次都报**（同侧需价格先退回框内才再报）；
        `ref_px` = 画框时的现价（判穿越用）。
        """
        try:
            from core import price_alerts as pa
            items = pa.add_box(code, upper, lower, x0=x0, x1=x1, ref_px=ref_px)
            return _clean({"ok": bool(items), "code": str(code).split("_")[0], "items": items})
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:80]}"}

    def update_price_box(self, code, alert_id, upper, lower, ref_px=None):
        """改某个画框的上下沿（原地改、并重置两侧触发状态）。"""
        try:
            from core import price_alerts as pa
            items = pa.update_box(code, alert_id, upper, lower, ref_px=ref_px)
            return _clean({"ok": bool(items), "code": str(code).split("_")[0], "items": items})
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:80]}"}

    def delete_price_alert(self, code, alert_id=None):
        """删一条（alert_id）或清空该票全部提醒。"""
        try:
            from core import price_alerts as pa
            items = pa.remove(code, alert_id or None)
            return _clean({"ok": True, "code": str(code).split("_")[0], "items": items})
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:80]}"}

    def load_price_alerts(self, code=None):
        """读提醒：code 给定时只回该票的 items（画线用）；events 恒回最近 50 条（GUI 响铃用）。"""
        try:
            from core import price_alerts as pa
            d = pa.load()
            c = str(code).split("_")[0] if code else ""
            items = ({c: d["items"].get(c) or []} if c else d["items"])
            return _clean({"items": items, "events": d.get("events") or []})
        except Exception as e:
            return {"items": {}, "events": [], "error": f"{type(e).__name__}: {str(e)[:80]}"}

    def load_ma_reclaim(self, codes):
        """给「选股猎手」**展开板块的可见个股**补「当日均线突破时刻」（2026-10-23 owner）。

        为什么单独开一个端点：猎手池 2000+ 只，全量算要 ~5 分钟；这张表一次只展开一两个板块、
        每页 50 只 ⇒ 由前端把**当前渲染出来的那些码**传上来，只算这些（主线程只读缓存 + 踢预热）。
        """
        code_list = []
        for c in (codes or []):
            b = str(c).split("_")[0]
            if b and b not in code_list:
                code_list.append(b)
        code_list = code_list[:200]
        if not code_list:
            return _clean({"items": {}})
        try:
            self._kick_ma_reclaim_warm(code_list)
        except Exception:
            _swallow("gui.load_ma_reclaim")  # 原裸 pass：计数化（P1-6），行为等价
        items = {}
        for c in code_list:
            try:
                items[c] = self._ma_reclaim_get(c, kick=False)
            except Exception:
                items[c] = {"pending": True}
        return _clean({"items": items})

    def _attach_hier_concepts(self, result):
        """2026-12-04：给 PCB/光通信/液冷/机器人/化工/煤炭 的猎手个股补当前 L2/L3 概念。

        猎手结果是按钮跑完后冻结的快照；watchlist 改了层级标签后，旧结果只有旧概念 ⇒
        三级 chip 不显示。这里在**读**路径按当前 watchlist 过滤该板块 taxonomy 后补一次
        （每板块 ≤ 全池数量，零网络），不必为标签重跑全池。

        2026-12-05 owner：「量子科技里出现福晶科技，但它还有光通信-激光器芯片没显示
        ——这个问题应该很普遍」⇒ 除本板块过滤后的 `concepts`（分组用）外，再给
        **全部板块**的每只票补 `concepts_all`（跨板块全量概念，≤16 条；前端据此把
        「其它概念」用红字标出）。老结果的 `concepts` 被过滤成单板块，缺了这层信息。
        """
        try:
            from core.concept_tags import concepts_of
            sectors = (result or {}).get("sector_stocks") or {}
            for cat, rows in sectors.items():
                _board = cat
                if _board not in HIER_L2:
                    # 板块名本身可能就是某个 L2（如「能源化工」）
                    for b, l2s in HIER_L2.items():
                        if cat in l2s:
                            _board = b
                            break
                l2s = HIER_L2.get(_board)
                for s in rows or []:
                    if not isinstance(s, dict):
                        continue
                    cs_all = []
                    for x in (concepts_of(s.get("code")) or []):
                        x = str(x)
                        if x and x not in cs_all:
                            cs_all.append(x)
                    if cs_all:
                        s["concepts_all"] = cs_all[:16]
                    if not l2s:
                        continue
                    cs = [x for x in cs_all
                          if x in l2s or any(x.startswith(y + "-") for y in l2s)]
                    if cs:
                        s["concepts"] = cs
        except Exception:
            _swallow("gui._attach_hier_concepts")

    def _attach_top_subs(self, result):
        """2026-12-03：给猎手汇总行补「当日前三二级概念」。

        旧结果没有 `top_subs`（新跑由 `_load_hunter_impl` 直接写入）；这里从
        `daily_summary.json` 的 `细分明细` 现算一次（按细分平均分降序），按 mtime 缓存。
        """
        try:
            rows = result.get("summary_rows") or []
            if not rows or all(r.get("top_subs") is not None for r in rows):
                return
            days = _daily_summary_rows()
            if not days:
                return
            ymd = str(result.get("date") or "").replace("-", "")[:8]
            keys = sorted(k for k in days if not ymd or str(k) <= ymd)
            if not keys:
                return
            by_board = {str(x.get("板块") or ""): x for x in (days[keys[-1]] or [])
                        if isinstance(x, dict)}
            for r in rows:
                if r.get("top_subs") is not None:
                    continue
                src = by_board.get(str(r.get("板块") or "")) or {}
                r["top_subs"] = _top_subs(r.get("板块"), src.get("细分明细") or [])
        except Exception:
            _swallow("gui._attach_top_subs")

    def _attach_hw_chain_concepts(self, result):
        """2026-12-03：给猎手结果的华为产业链个股挂**当前** L2/L3 概念。

        猎手结果是按钮跑完后冻结的快照；watchlist 改了二级/三级标签后，旧结果里的
        `s.concepts` 只有旧二级 ⇒ 三级 chip 不显示。这里在**读**路径按代码补一次
        （只补华为板块，≤61 只，零网络），不必为了标签重新跑全池。
        """
        try:
            from core.concept_tags import concepts_of
            sectors = (result or {}).get("sector_stocks") or {}
            for cat, rows in sectors.items():
                if cat != "华为产业链" and cat not in HW_SECOND_LEVEL:
                    continue
                for s in rows or []:
                    if not isinstance(s, dict):
                        continue
                    cs = [x for x in (concepts_of(s.get("code")) or []) if _is_hw_chain_tag(x)]
                    if cs:
                        s["concepts"] = cs
        except Exception:
            _swallow("gui._attach_hw_chain_concepts")

    def load_hunter(self, date=None):
        """选股猎手数据。运行中→running；有该日结果→返回；都没有→返回空（**不再懒触发扫描**）。

        2026-10-10 owner 需求6：所有扫描一律由按钮（run_hunter）发起，打开页面/轮询不得自动跑。
        """
        date = date or datetime.now().strftime("%Y-%m-%d")
        if HUNTER_RUN_STATE.get("running") and HUNTER_RUN_STATE.get("date") == date:
            return {"available": False, "running": True, "date": date}
        if HUNTER_RUN_STATE.get("date") == date and HUNTER_RUN_STATE.get("result"):
            _r = HUNTER_RUN_STATE["result"]
            self._attach_hw_chain_concepts(_r)
            self._attach_hier_concepts(_r)
            self._attach_top_subs(_r)
            return _r
        return {"available": False, "running": False, "date": date}

    def _hunter_build_conformance(self, codes, date):
        """各股建仓信号符合度的**串行入口**（2026-12-16）：同一时刻只跑一份全池计算。

        `_pool_rows_compute` / `_beacon_enrich` / `_load_hunter_impl` 三条背景路径会并发调用，
        以前各起一条 pandas 线程一起烧 GIL（14:20:47 dump 同时 2~3 条 `_hunter_build_conformance`
        + 6 条 `_mw_worker`）⇒ pywebview UI 线程卡在 `Thread.start()`。这里按全局锁串行。
        """
        with _HUNTER_CONF_RUN_LOCK:
            result = self._hunter_build_conformance_locked(codes, date)
        return result

    def _hunter_build_conformance_locked(self, codes, date):
        """计算各股建仓信号符合度（时机门控 GO：市场有方向/多头结构/回撤到位/金叉加分）。

        读 t_io/cache/daily_kline 日线缓存算特征（零网络；全池约 20s；未缓存跳过显示"—"）。

        2026-09-29 起**盘中不再跳过**（原为「手动点击时维持原状」以省资源）——owner 要求
        盘中点按钮即按当时实时 K 线算出建仓符合度。之所以敢放开：该缓存已由猎手本轮拉取
        **回写当日实时 bar**（见 market_data 的 merge_daily_cache 调用），零网络也能拿到实时价；
        此前不放开的后半段理由（缓存陈旧、GO 列是昨天的）已随回写一并消除。
        返回 {code: {go, regime, met, conds:{t_*:bool}, reason}}。"""
        result = {}
        try:
            import pandas as _pd
            _DAILY_CACHE_DIR = _DAILY_KLINE_DIR   # 本地常量（2026-10-11），见模块顶部说明
            from config import ENTRY_TIMING_PARAMS as _ETP
            # 指数 regime（读指数日线缓存，零网络）
            regime_by_date = {}
            try:
                _idx = json.loads((BASE / "t_io" / "cache" / "daily_kline" / "index_sh000001.json").read_text(encoding="utf-8")).get("rows", [])
                _idx_df = _pd.DataFrame(_idx)
                _idx_df["close"] = _pd.to_numeric(_idx_df["close"])
                _idx_df["ma60"] = _idx_df["close"].rolling(60).mean()
                _idx_df["date"] = _idx_df["date"].astype(str)
                for _, _r in _idx_df.iterrows():
                    if _r["close"] > _r["ma60"]:
                        regime_by_date[str(_r["date"])] = "trend_up"
                    elif _r["close"] < _r["ma60"] * 0.97:
                        regime_by_date[str(_r["date"])] = "trend_dn"
                    else:
                        regime_by_date[str(_r["date"])] = "range"
            except Exception:
                _swallow("gui._hunter_build_conformance")  # 原裸 pass：计数化（P1-6），行为等价
            _regime = regime_by_date.get(str(date), "range")
            for i, code in enumerate(codes):
                _time_mod.sleep(0.002)   # 2026-12-16：每只让 2ms GIL 给 UI 线程（同 tags 的做法）
                if i % 50 == 0:
                    try:
                        from modules.market_data import MARKET_PROGRESS as _MP
                        _MP.update({"done": i, "total": len(codes), "msg": f"计算建仓符合度 {i}/{len(codes)}"})
                    except Exception:
                        _swallow("gui._hunter_build_conformance")  # 原裸 pass：计数化（P1-6），行为等价
                _c6 = str(code).split("_")[0]
                _fp = _DAILY_CACHE_DIR / f"{_c6}.json"
                try:
                    _mt = _fp.stat().st_mtime_ns
                except OSError:
                    continue
                _ck = (_c6, str(date), _regime, _mt)
                _hit = _HUNTER_CONF_CACHE.get(_ck)
                if _hit is not None:
                    # 同一 (票, 日期, regime, 文件版本) 已算过 ⇒ 直接复用。
                    # 猎手 / 风向标 `_beacon_enrich` / GO 历史回算 三条路径共用这份结果，
                    # 正是它们同时跑同一算法把耗时放大 2~4 倍的解药（2026-10-17）。
                    result[str(code)] = _hit
                    continue
                # 60s TTL 层（2026-12-02）：文件 mtime 因盘中 forming 回写而变化时，
                # 同一票同一日不重复算；命中后回填精确缓存，分批预算照旧认它"已算过"。
                _tkey = (_c6, str(date), _regime)
                with _HUNTER_CONF_TTL_LOCK:
                    _te = _HUNTER_CONF_TTL_CACHE.get(_tkey)
                if _te is not None and (_time_mod.time() - float(_te[0])) < _HUNTER_CONF_TTL:
                    result[str(code)] = _te[1]
                    _HUNTER_CONF_CACHE[_ck] = _te[1]
                    continue
                try:
                    rows = json.loads(_fp.read_text(encoding="utf-8")).get("rows", [])
                    if len(rows) < 61:
                        continue
                    from core import build_decision as _bd
                    _df = _pd.DataFrame(rows)
                    _f = _bd.features_from_daily(_df, str(date))
                    if not _f:
                        continue
                    # 2026-12-01 owner（选股猎手个股列）：「昨日涨幅」（纯本地日线缓存，零网络）
                    _prev_pct = _prev_day_pct(rows, date)
                    # 2026-10-08 owner：猎手个股行与**建仓信号扫描同规则同展示** —— 一律走
                    # build_decision 的单一真源（features_from_daily/timing_decision/verdict_from_timing），
                    # 不再自己手算，保证 判定/得分/通过X/3/条件/否决 与建仓表逐列一致。
                    _dec = _bd.timing_decision(_f, _regime, _ETP)
                    _verdict, _score = _bd.verdict_from_timing(bool(_dec["go"]), _regime, _f, False, _ETP)
                    _reachable = _regime in ("trend_up", "trend_dn")
                    _trend = bool(_f.get("trend_multihead"))
                    _dd_ok = _bd.dd_threshold_ok(float(_f["drawdown"]), _regime) if "drawdown" in _f else False
                    _golden = bool(_f.get("macd_golden_5d"))
                    # 2026-10-16 owner：「选股猎手的时机条件列与建仓信号扫描保持一致」。
                    # 缺口在**键集**：本处原先只给 5 键，而真源 COND_LABELS 已是 6 条 ——
                    # 10-15 新增的 t_ma20/t_ma5 两条硬约束正是"解释 NO-GO 为什么 NO-GO"的两条，
                    # 猎手侧没有 ⇒ 同一只票在猎手表里 4 个圆点、在建仓表里 7 个（少 3 个，
                    # 其中 2 个是本次新增），且 tooltip 与建仓表不同源。
                    # ⇒ 与 `core/position_builder.py` 逐字同口径（那里也是 `is True`）补齐。
                    _ma20_ok = _f.get("above_ma20") is True
                    _ma5_ok = _f.get("above_ma5") is True
                    conds = {"t_regime": bool(_reachable), "t_trend": _trend, "t_drawdown": _dd_ok,
                             "t_golden": _golden, "t_veto": not _dec["veto"],
                             "t_ma20": _ma20_ok, "t_ma5": _ma5_ok}
                    result[str(code)] = {
                        "go": bool(_dec["go"]), "regime": _regime,
                        "met": int(_reachable) + int(_trend) + int(_dd_ok),
                        "conds": conds, "reason": "；".join(_dec["reasons"]),
                        # 2026-10-11：与 position_builder 同步——得分已**移出市场项**（横截面 IC 恒 0），
                        # 故恒可满 0~100；旧的"range 市上限 70"不再成立。signal_reachable 仍只由 regime 定。
                        "score": int(_score), "score_ceiling": 100,
                        "signal_reachable": bool(_reachable), "verdict": _verdict,
                        "veto": list(_dec["veto"]), "above_ma5": _f.get("above_ma5"),
                        "above_ma20": _f.get("above_ma20"),
                        "price": _f.get("price"),
                        "ma5_prev4_sum": _f.get("ma5_prev4_sum"),
                        # 日线阶段：**本函数已算出**（features_from_daily 的副产品）⇒ 白给，零额外取数。
                        # 2026-11-04 改三态（多头/震荡/空头，显示列）；得分里的阶段项是另一个字段
                        # stage4_code（旧四阶段），刻意不在这张表里显示。
                        # 猎手池 5000+ 只，30min/10min 那两列要逐只出网（实测 ~1.5s/只、400 只 >5min），
                        # 故猎手个股表**只给这一列**（见 doc/solutions §5.10）。
                        "stage": _f.get("stage_daily_code"),
                        "stage_slope20": _f.get("ma60_slope20"),   # 供 tooltip 解释「为什么是震荡」
                        # 昨日涨幅（2026-12-01 owner）：目标日前一交易日的日涨跌幅（%）
                        "prev_pct": _prev_pct,
                    }
                    # 写进进程内缓存（键含 mtime ⇒ 缓存文件一变就重算）。
                    # 只存"算成功"的；条数上限防进程长跑无限增长（每周新日期都会进来）。
                    if len(_HUNTER_CONF_CACHE) > 50000:
                        _HUNTER_CONF_CACHE.clear()
                    _HUNTER_CONF_CACHE[_ck] = result[str(code)]
                    with _HUNTER_CONF_TTL_LOCK:
                        if len(_HUNTER_CONF_TTL_CACHE) > 20000:
                            _HUNTER_CONF_TTL_CACHE.clear()
                        _HUNTER_CONF_TTL_CACHE[_tkey] = (_time_mod.time(), result[str(code)])
                except Exception:
                    continue
        except Exception:
            _swallow("gui._hunter_build_conformance")  # 原裸 pass：计数化（P1-6），行为等价
        return result

    def _score_dims(self, sm):
        """概念 D1~D11 打分 → {短名: 分}（只留**非零**维度 + 大成交额）。

        短名取 `D<数字>` 前缀（"D11刚站上5日线" → "D11"）；"大成交额额外加分" → "大额"。
        全池均值仅 ~0.8，绝大多数票为空 ⇒ 只传非零项，payload 体积可忽略。
        纯函数、不抛：打分字典缺键/值非法都跳过（它只喂展示，不影响任何判定）。
        """
        out = {}
        for k, v in (sm or {}).items():
            ks = str(k)
            try:
                vi = int(float(v or 0))
            except Exception:
                continue
            if not vi:
                continue
            if ks == "大成交额额外加分":
                out["大额"] = vi
                continue
            m = re.match(r"^(D\d+)", ks)
            if m:
                out[m.group(1)] = vi
        return out

    def _load_hunter_impl(self, date=None):
        """运行 stock_hunter 打分管线，返回 DataLoader 原生产出的表格数据。
        与 Excel 报告 Sheet 1/2/3 数据结构对齐。"""
        if not date:
            date = datetime.now().strftime("%Y-%m-%d")
        out = {"date": date, "available": False, "error": ""}
        try:
            import pandas as pd
            from modules.data_loader import DataLoader as HLoader, category_concept_map
            from modules.market_data import MarketDataFetcher
            from modules.scorer import ConceptScorer
            from modules.ranker import Top5Ranker
        except Exception as e:
            out["error"] = f"stock_hunter 模块加载失败: {e}"
            return out

        try:
            cfg_path = HUNTER_DIR / "config.json"
            if not cfg_path.exists():
                out["error"] = "stock_hunter/config.json 不存在"
                return out
            with open(cfg_path, encoding="utf-8") as f:
                hunter_cfg = json.load(f)
        except Exception as e:
            out["error"] = f"加载配置失败: {e}"
            return out

        try:
            loader = HLoader(config=hunter_cfg)
            watchlist = loader.load_watchlist()
            if watchlist is None or watchlist.empty:
                # 诊断信息：输出更多细节帮助排查问题
                # ⚠️ 2026-10-21：这里原来写的是 `log.warning(...)`，而 gui.py **没有 `log`**
                # （没有模块级 logger）⇒ 这条"加载失败"分支自己会抛 NameError，把
                # `out["error"]` 的干净返回变成异常。本文件日志口径是 print(flush=True)。
                watchlist_path = HUNTER_DIR / "watchlist_concept.json"
                print("[HUNTER] watchlist 加载失败", flush=True)
                print(f"  - watchlist_path: {watchlist_path}", flush=True)
                print(f"  - exists: {watchlist_path.exists()}", flush=True)
                if watchlist_path.exists():
                    try:
                        test_data = json.loads(watchlist_path.read_text(encoding='utf-8'))
                        print(f"  - file size: {watchlist_path.stat().st_size} bytes", flush=True)
                        print(f"  - records: {len(test_data)}", flush=True)
                    except Exception as e:
                        print(f"  - read error: {e}", flush=True)
                out["error"] = f"watchlist 加载失败 (path: {watchlist_path}, exists: {watchlist_path.exists()})"
                return out

            df_pool = watchlist[watchlist["概念板块"].str.strip().ne("")].copy()
            codes = list(dict.fromkeys(df_pool["代码"].astype(str).tolist()))

            st_codes = set()
            if "名称" in watchlist.columns:
                st_mask = watchlist["名称"].str.startswith(("*ST", "ST", "SST", "S*ST")).fillna(False)
                st_codes = set(watchlist.loc[st_mask, "代码"].astype(str).tolist())
            fetcher = MarketDataFetcher(data_dir=str(HUNTER_DIR / "data"), st_codes=st_codes)
            # fix 2026-08-24: 行情拉取近乎全空 → 报错；2026-08-25: 腾讯限流多为瞬态，
            # 不足阈值先整轮重试一次（5s 后），仍不足才报错，避免偶发限流整日断供
            _min_ok = max(1, int(len(codes) * 0.01))
            market_df = pd.DataFrame()
            for _attempt in range(2):
                market_df = fetcher.fetch_for_date(codes, date)
                if len(market_df) >= _min_ok:
                    break
                if _attempt == 0:
                    try:
                        from modules.market_data import MARKET_PROGRESS as _MP
                        _MP.update({"phase": f"行情拉取异常(仅{len(market_df)}只)，5s后整轮重试",
                                    "done": 0, "total": 0, "msg": ""})
                    except Exception:
                        _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价
                    import time as _t
                    _t.sleep(5)
            try:
                from modules.market_data import MARKET_PROGRESS as _MP
                # done/total 归零 → 前端显示不确定进度条，避免继承拉取期的"100%"误导卡死观感
                _MP.update({"phase": "概念打分", "done": 0, "total": 0, "msg": f"已拉取行情 {len(market_df)} 只，正在打分"})
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价
            if len(market_df) < _min_ok:
                out["error"] = (f"行情拉取失败：仅获取 {len(market_df)}/{len(codes)} 只，无法评分。"
                                f"多为腾讯接口限流/网络异常，请稍后重试。"
                                f"若反复失败，可检查 stock_hunter/data/market_{date.replace('-', '')}.csv 缓存是否损坏。")
                return out
            if not market_df.empty:
                if "名称" in market_df.columns:
                    market_df = market_df.drop(columns=["名称"])
                watchlist = watchlist.merge(market_df, on="代码", how="left")
                loader.set_watchlist(watchlist)
                # 用含行情数据的 watchlist 重建 pool
                df_pool = watchlist[watchlist["概念板块"].str.strip().ne("")].copy()

            # 打分（含行情数据的 pool）
            dims = hunter_cfg.get("scoring", {}).get("dimensions", [])
            scorer = ConceptScorer(dimensions=dims if dims else None)
            stock_list = []
            for _, row in df_pool.iterrows():
                s = row.to_dict()
                s.setdefault("涨停", int(row.get("涨停", 0)) if pd.notna(row.get("涨停")) else 0)
                s.setdefault("连板天数", 0)
                stock_list.append(s)
            scored = scorer.compute_batch(stock_list)
            try:
                from modules.market_data import MARKET_PROGRESS as _MP
                _MP.update({"phase": "构建板块/个股明细", "done": 0, "total": 0, "msg": f"打分完成 {len(scored)} 只"})
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价

            score_map = {str(s.get("代码", "")): s for s in scored}
            for col in ["总得分", "涨停", "D1强势形态且新高", "D2强势形态",
                        "D4首板资金池", "D5潜在突破10日", "D6潜在突破5日",
                        "D7持续性", "D8情绪分数", "D9活跃程度",
                        "D11刚站上5日线", "D12趋势性", "大成交额额外加分"]:
                watchlist[col] = watchlist["代码"].map(
                    lambda x, c=col: score_map.get(str(x), {}).get(c, 0))
            loader.set_watchlist(watchlist)  # ← 关键：评分写入后必须回传
        except Exception as e:
            out["error"] = f"数据/评分失败: {e}"
            return out

        try:
            # 使用 DataLoader 原生方法生成 Excel 同款表格
            import numpy as np
            df_summary = loader.load_concept_summary()
            df_detail = loader.load_detail_ranking()
            top5_list = []  # TOP5 按概念
            top5_ranker = Top5Ranker()
            # 2026-10-11 删除空循环：原为 `for _, row in df_pool.iterrows(): pass`
            # ——遍历整个猎手池、逐行构造 Series，循环体是 `pass`，纯浪费（删后行为零变化）。
            # 按概念分类聚合并选 TOP5
            for category in sorted(df_pool["概念分类"].unique()):
                if not category: continue
                cat_df = df_pool[df_pool["概念分类"] == category]
                stocks = []
                for _, row in cat_df.iterrows():
                    d = row.to_dict()
                    for k, v in (score_map.get(str(d.get("代码", "")), {}) or {}).items():
                        d[k] = v
                    stocks.append(d)
                if stocks:
                    t5 = top5_ranker.select(stocks)
                    top5_list.append({
                        "category": category,
                        "stocks": [{"name": t.get("名称", ""), "code": t.get("代码", ""),
                                    "score": int(float(t.get("总得分", 0) or 0) if str(t.get("总得分")) != "nan" else 0),
                                    "change_pct": round(float(t.get("涨跌幅", 0) or 0), 2) if str(t.get("涨跌幅")) not in ("nan", "None", "") else 0.0}
                                   for t in (t5 or [])[:5]],
                    })

            # DataFrame → 可序列化
            def df_to_rows(df):
                if df is None or df.empty: return [], []
                cols = [str(c) for c in df.columns]
                rows = []
                for _, row in df.iterrows():
                    rows.append({str(c): (None if isinstance(row[c], float) and np.isnan(row[c]) else row[c]) for c in cols})
                return cols, rows


            # 板块热度趋势（对比前一日）
            heat_trends = {}
            try:
                from modules.heat_tracker import load_history as load_heat_history
                heat_hist = load_heat_history()
                today_k = date.replace("-", "")
                dates_sorted = sorted(heat_hist.keys())
                prev_k = dates_sorted[-2] if len(dates_sorted) >= 2 and dates_sorted[-1] == today_k else (
                    dates_sorted[-1] if dates_sorted and dates_sorted[-1] < today_k else None)
                today_heat = {s["板块"]: s for s in heat_hist.get(today_k, [])}
                prev_heat = {s["板块"]: s for s in heat_hist.get(prev_k, [])} if prev_k else {}
                for name, t in today_heat.items():
                    p = prev_heat.get(name, {})
                    heat_trends[name] = {
                        "heat": t.get("热度分"), "trend": t.get("趋势", ""),
                        "prev_heat": p.get("热度分"), "prev_trend": p.get("趋势", ""),
                        "stock_count": t.get("股票数量"), "up_pct": t.get("上涨家数占比%"),
                        "limit_up": t.get("涨停数"), "vol_ratio": t.get("成交额放大倍数"),
                    }
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价

            # 板块→个股明细（D5/D6 异常信息）。概念按加载器已拆好的当前 category 行收集，
            # 不能调用 _concept_concepts(整只股票)，否则其他板块标签会全部串进本板块。
            category_concepts = category_concept_map(df_pool)
            sector_stocks = {}
            try:
                for category in sorted(df_pool["概念分类"].unique()):
                    if not category: continue
                    cat_df = df_pool[df_pool["概念分类"] == category]
                    stocks = []
                    for _, row in cat_df.iterrows():
                        d = row.to_dict()
                        code = str(d.get("代码", ""))
                        sm = score_map.get(code, {}) or {}
                        d5 = sm.get("D5潜在突破10日", 0) or 0
                        d6 = sm.get("D6潜在突破5日", 0) or 0
                        d9 = sm.get("D9活跃程度", 0) or 0
                        total = sm.get("总得分", 0) or 0
                        try: total = int(float(total))
                        except: total = 0
                        try: d5 = int(float(d5))
                        except: d5 = 0
                        try: d6 = int(float(d6))
                        except: d6 = 0
                        try: d9 = int(float(d9))
                        except: d9 = 0
                        # 2026-10-17：逐只 D1~D11 打分明细（概念原始评分，与「得分」列的
                        # 建仓综合得分 0~100 是两回事）。此前只带 d5/d6/d9、且只用于板块级
                        # 「D5×N」计数 ⇒ 展开个股后看不到明细，表尾却在解释 D5/D6/D9。
                        # 只取当前 category 对应该 code 的概念；行概念用于空映射时的安全回退。
                        _con_live = "|".join(category_concepts.get(category, {}).get(code) or [])
                        # 2026-12-01：板块「平均涨幅」用——区分「真 0%」与「数据缺失兜成的 0」
                        _raw_pct = d.get("涨跌幅")
                        _pct_ok = str(_raw_pct) not in ("nan", "None", "")
                        try:
                            _pct = round(float(_raw_pct), 2) if _pct_ok else 0.0
                        except (TypeError, ValueError):
                            _pct, _pct_ok = 0.0, False
                        stocks.append({
                            "name": d.get("名称", ""), "code": code,
                            "dims": self._score_dims(sm),
                            # 细分（概念板块，| 分隔多分类）——供前端展开板块后按下一级分类分组
                            "concepts": [c.strip() for c in str(
                                _con_live or d.get("概念板块", "")).split("|") if c.strip()],
                            "score": total, "d5": d5, "d6": d6, "d9": d9,
                            "change_pct": _pct, "pct_valid": _pct_ok,
                            "limit_up": int(float(d.get("涨停", 0) or 0)) if str(d.get("涨停")) not in ("nan", "None", "") else 0,
                            # 成交额：**已在 df_pool 里**（零额外取数），仅供板块内分层用
                            "amount": (float(d.get("成交额", 0) or 0)
                                       if str(d.get("成交额")) not in ("nan", "None", "") else 0.0),
                        })
                    stocks.sort(key=lambda x: -x["score"])
                    sector_stocks[category] = stocks
            except Exception:
                pass  # 个股明细非致命

            # 板块内 龙头/中军/杂毛（**描述性标签**，零额外取数：只用已在该表里的 涨跌幅/成交额）。
            # ⚠️ 实测无前瞻区分度，勿当依据 —— 见 `_tier_sector_stocks` docstring。
            for _cat, _ss in sector_stocks.items():
                _tier_sector_stocks(_ss)
            # 2026-11-08 owner：「电力运营每支股一个标签：火电/核电/水电/储能相关？」
            # 发电方式写在 watchlist 的 `power_type`（tag_power_type_20261108.py），
            # 这里随个股行下发，前端在名字后面显示小徽章。
            # 2026-11-17 owner：「GUI按类别分组显示 + 核心资产标注」——同一次 _wl_raw
            # 读取顺带下发 industry_group（行业类别，写在 watchlist，见
            # tag_industry_group_20261117.py）与 core_asset（核心资产=同时入选
            # 「同花顺漂亮100」，category/sector 双字段判定，不落盘、实时算）。
            try:
                _wl_raw = _load_json(HUNTER_DIR / "watchlist_concept.json", {}) or {}
                for _ss in sector_stocks.values():
                    for _s in _ss:
                        _info = _wl_raw.get(str(_s.get("code"))) or {}
                        _t = str(_info.get("power_type") or "")
                        if _t:
                            _s["power_type"] = _t
                        _g = str(_info.get("industry_group") or "").strip()
                        if _g:
                            _s["industry_group"] = _g
                        if "漂亮100" in (str(_info.get("category") or "") + "|"
                                         + str(_info.get("sector") or "")):
                            _s["core_asset"] = True
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价

            # 盘后建仓信号符合度注入（实盘盘中跳过省资源；盘后点击"今日数据"时显示）
            try:
                from modules.market_data import MARKET_PROGRESS as _MP
                _MP.update({"phase": "计算建仓符合度", "done": 0, "total": len(codes), "msg": ""})
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价
            _build_n = 0
            try:
                build_conf = self._hunter_build_conformance(codes, date)
                _build_n = len(build_conf or {})
                if build_conf:
                    for cat, stocks in sector_stocks.items():
                        for s in stocks:
                            c = build_conf.get(str(s.get("code", "")))
                            if c:
                                s["build_go"] = c["go"]
                                s["build_regime"] = c["regime"]
                                s["build_met"] = c["met"]
                                s["build_conds"] = c["conds"]
                                s["build_reason"] = c["reason"]
                                s["build_score"] = c.get("score")
                                s["build_ceiling"] = c.get("score_ceiling")
                                s["build_reachable"] = c.get("signal_reachable")
                                s["build_verdict"] = c.get("verdict")
                                s["build_veto"] = c.get("veto") or []
                                s["build_above_ma5"] = c.get("above_ma5")
                                s["build_above_ma20"] = c.get("above_ma20")
                                s["build_stage"] = c.get("stage")
                                s["build_stage_slope20"] = c.get("stage_slope20")
                                s["build_price"] = c.get("price")
                                # 选股猎手个股列「昨日涨幅」（2026-12-01 owner）
                                s["build_prev_pct"] = c.get("prev_pct")
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价
            # 建仓符合股靠前显示：GO(时机放行)优先 → 符合条件数 → 建仓得分（与建仓表同口径）
            for cat, stocks in sector_stocks.items():
                stocks.sort(key=lambda s: (
                    -(1 if s.get("build_go") else 0),
                    -(s.get("build_met") or 0),
                    -(s.get("build_score") or 0),
                ))

            # 3) 生成排名表 + 注入热度/趋势/股票数
            sum_cols, sum_rows = df_to_rows(df_summary)
            for row in sum_rows:
                cat = row.get("板块", "")
                ht = heat_trends.get(cat, {})
                row["股票数"] = len(sector_stocks.get(cat, []))
                # 2026-12-01 owner：板块汇总显示「平均涨幅」（等权、只用涨幅有效的票）
                _avg_pct, _pct_n = _sector_avg_pct(sector_stocks.get(cat, []))
                row["平均涨幅"] = _avg_pct
                row["涨幅样本"] = _pct_n
                row["热度"] = ht.get("heat")
                trend_str = (ht.get("trend") or "")
                if ht.get("heat") is not None and ht.get("prev_heat") is not None:
                    delta = int(ht["heat"] - ht["prev_heat"])
                    trend_str += (" +" if delta >= 0 else " ") + str(delta)
                row["趋势"] = trend_str
            # 2026-11-08：二级细分拆解（星轨图点板块看贡献度）——load_concept_summary 挂在 attrs
            try:
                _subd = dict((getattr(df_summary, "attrs", {}) or {}).get("sub_details") or {})
                for _r in sum_rows:
                    _subs = _subd.get(_r.get("板块"), []) or []
                    _r["细分明细"] = _subs
                    # 2026-12-03 owner：卡片显示当日排名前三的二级概念（按平均分）
                    try:
                        _r["top_subs"] = _top_subs(_r.get("板块"), _subs)
                    except Exception:
                        _r["top_subs"] = []
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价
            sum_cols = ["排名", "板块", "平均分", "涨停数", "热度", "趋势", "前三强", "股票数"]

            # 4) 概念得分趋势（近14天热度+均分）
            concept_trends = {}
            try:
                from modules.heat_tracker import load_history as load_heat_history
                heat_hist = load_heat_history()
                all_dates = sorted(heat_hist.keys())[-14:]
                for cat in set(r["板块"] for r in sum_rows):
                    pts = []
                    for d in all_dates:
                        items = heat_hist.get(d, [])
                        hit = next((s for s in items if s["板块"] == cat), None)
                        pts.append({
                            "date": d[4:],  # MMDD
                            "heat": hit.get("热度分") if hit else None,
                            "avg": hit.get("平均分") if hit else None,
                        })
                    concept_trends[cat] = pts
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价

            # 2026-08-16: 自动保存 heat history 快照（板块汇总），日期列表/历史视图随运行积累
            # 2026-10-13：保存前**合并回 热度分/热度版本/成交额总额** —— 本文件还有一个写入方
            # （CLI 管线 `_save_sector_history`，带热度分字段，供 `_get_past_scores` 趋势回归用）。
            # GUI 这份 sum_rows 没有热度分，直接覆盖会把 CLI 算好的当日热度分**抹掉**
            # （趋势回归对缺字段的条目直接跳过 ⇒ 热度趋势断档）。按板块名合并保住。
            try:
                from modules.heat_tracker import save_daily_summary as _save_hs
                from modules.heat_tracker import load_history as _load_hs
                _exist = {s.get("板块"): s for s in (_load_hs().get(date.replace("-", "")) or [])
                          if isinstance(s, dict) and "热度分" in s}
                if _exist:
                    for _r in sum_rows:
                        _e = _exist.get(_r.get("板块"))
                        if _e:
                            for _k in ("热度分", "热度版本", "成交额总额", "成交额放大倍数",
                                       "上涨家数占比%", "前排率%"):
                                if _k in _e:
                                    _r[_k] = _e[_k]
                _save_hs(date.replace("-", ""), list(sum_rows))
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价

            out["available"] = True
            out["pool_size"] = len(codes)
            out["summary_cols"] = sum_cols
            # 2026-11-08：`细分明细`（含每细分 ≤10 只个股）体积不小，且只有星轨图的
            # `load_sector_contrib` 用得到（它直接读 daily_summary）⇒ 落盘之后就从
            # 猎手的大 payload 里摘掉，别让每次 run_hunter 多背 ~150KB 过 js_api。
            for _r in sum_rows:
                _r.pop("细分明细", None)
            out["summary_rows"] = sum_rows
            out["top5"] = top5_list
            out["heat_trends"] = heat_trends
            out["sector_stocks"] = sector_stocks
            # 2026-10-16：时机条件列的**标签真源**下发给前端（与建仓表 payload 的 `cond_labels` 同一个
            # `COND_LABELS`）。此前猎手前端**自己硬编码只列 3 个条件键**，与真源（6 条）脱钩 ⇒
            # 10-15 新增 t_ma20/t_ma5 时漏改，同一只票在两张表里圆点数不同。下发后端真源即消除重复。
            out["cond_labels"] = COND_LABELS
            # 2026-10-11：把"建仓符合度算了多少"报给前端 —— 表格渲染后这段时间界面**没有反馈**
            # （owner：展开板块后各列空着，不知道是不是在更新）。前端据此显示进度/原因。
            out["build_n"] = _build_n
            out["build_total"] = len(codes)
            out["concept_trends"] = concept_trends
            # 2026-10-24：板块生命周期阶段（首现/发酵/高潮/退潮/扩散）——数据源 = 概念复盘广度
            # （stock_hunter/data/sector_breadth.json），与「每日复盘 → 主线广度」同一真源。
            # 取不到/没录入当日复盘时返回 {}，前端回退到原来的趋势阶段，不影响渲染。
            try:
                from modules.sector_phase import all_category_phases
                out["sector_phase"] = all_category_phases(date)
            except Exception:
                out["sector_phase"] = {}
            # 2026-10-19：概念二级概念注释 {概念: 解释} 全局下发——前端细分分组头/概念列
            # 悬停显示「这个标签是什么意思」（医药板块 13 个二级概念起，后续板块沿用同字段）。
            out["concept_descs"] = _concept_all_concept_descs()
            # 2026-10-24：逐股理由 {概念: [[名称, 理由], ...]} ——二级分组头 tooltip 里列本组成员为什么入选
            out["concept_reasons"] = _concept_all_concept_reasons()
            # 一级板块科普指南 {板块: {标题, 内容}}，与二级概念说明互不混用。
            out["category_guides"] = CATEGORY_GUIDES
            # 2026-10-24：逐股判词 {代码: [核心/相关/边缘/错标, 理由]}——个股行名字后直接显示小标
            out["tag_verdicts"] = _concept_tag_verdicts()
            out["refreshed_at"] = datetime.now().strftime("%H:%M:%S")
            try:
                from modules.market_data import MARKET_PROGRESS as _MP
                _MP.update({"running": False, "phase": "完成", "done": 1, "total": 1, "msg": "选股猎手运行完成"})
            except Exception:
                _swallow("gui._load_hunter_impl")  # 原裸 pass：计数化（P1-6），行为等价
        except Exception as e:
            out["error"] = f"排名生成失败: {e}"
            return out

        return _clean(out)

    # ---------- 批量通道标注（板块成分股） ----------
    def load_channel_batch(self, codes):
        """批量拉日线算通道方向（分批并发，支持全部成分股）。返回 {code: trend}。"""
        import threading
        from core.position_builder import fetch_daily_kline
        codes = [str(c) for c in (codes or []) if c]
        result = {}
        lock = threading.Lock()

        def work(code):
            try:
                df = fetch_daily_kline(code)
                if df.empty or len(df) < 25:
                    trend = "flat"
                else:
                    import numpy as np
                    recent = df.tail(40)
                    closes = recent["close"].values
                    slope = np.polyfit(np.arange(len(closes)), closes, 1)[0]
                    norm = slope / (closes.mean() or 1e-9)
                    trend = "up" if norm > 0.0015 else ("down" if norm < -0.0015 else "flat")
                with lock:
                    result[code] = trend
            except Exception:
                with lock:
                    result[code] = "flat"

        # 分批并发（每批 30，避免太多线程）
        for i in range(0, len(codes), 30):
            batch = codes[i:i + 30]
            threads = [threading.Thread(target=work, args=(c,), daemon=True) for c in batch]
            for t in threads: t.start()
            for t in threads: t.join(timeout=20)
        return _clean({"trends": result})

    # ---------- 个股技术标签引擎 ----------
    def _live_quote_forming(self, code):
        """实时快照 → {price, open, high, low, volume, ts_date} 或 None。P1-2 收敛：走 market_data provider。
        K线主机(ifzq)被 WAF 501 拦截时 fetch_daily_kline 会静默回退缺当日K线的旧缓存，
        用实时快照补一条当日 forming bar，避免技术标签按昨日收盘误判。
        ts_date 新鲜度语义保留：开盘前/快照陈旧时返回昨日日期，_stock_tags_one 据此不补 forming bar。"""
        from core.market_data import get_provider
        base = str(code).split("_")[0]
        return get_provider().snapshot([base]).get(base)

    def _m30_top_snapshot(self, code, allow_compute=False):
        """持仓体检 30min 快照（趋势/背离/顶部特征）：**只读内存/磁盘、零网络**、按 30min 时段记忆。

        `allow_compute`（2026-10-09 性能）：`_build_m30_snapshot` 里 `evaluate_bars`（趋势状态机管线）
        单只 ~300ms，7 只就是 ~2s——**绝不能在 pywebview 主线程跑**（实测 load_ob_analysis 冷启动 5.4s）。
        故：缓存 miss 且 `allow_compute=False`（主线程热路径）→ 直接返回 `None`（调用方走"计算中"，
        由后台 `_warm_ob_m30_disk`/`refresh_ob_m30` 填充）。`allow_compute=True` 仅后台线程用。
        返回 {t30,div,feats,bar_time,n_bars} / {}（已算但无数据）/ None（未热，未算）。"""
        base = str(code).split("_")[0]
        key = f"{base}_{_min_bars_slot()}"
        with _M30_SNAP_LOCK:
            if key in _M30_SNAP_CACHE:
                return _M30_SNAP_CACHE[key]
        if not allow_compute:
            return None
        snap = _build_m30_snapshot(_m30_bars_cache_only(base))
        _m30_snap_put(key, snap)      # 磁盘算的，不许盖掉在线更新的（2026-10-30）
        return snap

    def _m30_verdict_pb(self, code):
        """建仓表「30min 判定」：读轻量缓存产出判定 dict（**主线程零计算**）。未热 → pending。
        与体检表同口径（`m30_features.verdict_from_features`）。"""
        from analysis import m30_features as _m30f
        base = str(code).split("_")[0]
        key = f"{base}_{_min_bars_slot()}"
        with _PB_M30_LOCK:
            snap = _PB_M30_CACHE.get(key)
        if snap is None:
            return {"level": "pending", "label": "⏳ 计算中", "reason": "30min 判定后台计算中…（约1s内就绪）"}
        _dv = snap.get("div") or {}
        lv, lb, rs = _m30f.verdict_from_features(
            snap.get("feats") or {}, None, _dv.get("type"), _dv.get("bars_ago"))
        return {"level": lv, "label": lb, "reason": rs}

    def _pb_m30_hist_verdict(self, code, date, compute=False):
        """历史日「30min 判定」：从**磁盘 30min 缓存**取覆盖 date 的 bars（零网络）→ 同口径判定。
        结果按 `{base}_{date}` 缓存；compute=False 时未算过返回 None（load_day 浏览历史不触发计算，
        由「扫描该日」预先算好——见 `recompute_pb`）。与今日列同口径（verdict_from_features）。"""
        from analysis import m30_features as _m30f
        base = str(code).split("_")[0]
        key = f"{base}_{date}"
        with _PB_M30_HIST_LOCK:
            if key in _PB_M30_HIST:
                return _PB_M30_HIST[key]
        if not compute:
            return None
        _v = None
        try:
            df = _min_bars_asof(base, date)
            snap = _build_m30_light(df) if (df is not None and not df.empty) else {}
            if snap:
                _dv = snap.get("div") or {}
                lv, lb, rs = _m30f.verdict_from_features(
                    snap.get("feats") or {}, None, _dv.get("type"), _dv.get("bars_ago"))
                _v = {"level": lv, "label": lb, "reason": rs, "asof": snap.get("bar_time")}
        except Exception:
            _v = None
        with _PB_M30_HIST_LOCK:
            if len(_PB_M30_HIST) > _PB_M30_HIST_MAX:
                _PB_M30_HIST.clear()
            _PB_M30_HIST[key] = _v
        return _v

    def _kick_pb_m30_warm(self, codes):
        """后台预热 30min 轻量快照（守护线程）。`_build_m30_light` ~17ms/只 ⇒ 53 只 ≈ 0.9s CPU。

        2026-10-13 队列化（与 `_kick_pb_struct_warm` 同形）：原来是「全局每 30min 时段只起一轮」
        ——建仓表 10s 轮询总是先抢到名额，风向标的 323 只同一时段内被静默丢弃 ⇒ 「30min 判定」
        整列卡 ⏳ 最长 30 分钟。改为按 code 排队、槽位内去重，worker 循环分批排干（每轮 ≤200 只，
        3 线程；`_fetch_min_bars` 有 per-slot 内存缓存，重复入队天然去重）。"""
        codes = [str(c).split("_")[0] for c in (codes or []) if c]
        if not codes:
            return
        if (_time_mod.time() - self._PROC_T0) < self._WARM_STAGGER_SEC:
            return                      # 启动错峰：20s 内不排（下一拍轮询会再进来）
        slot = _min_bars_slot()
        with _PB_M30_WARM_LOCK:
            if _PB_M30_WARM.get("slot") != slot:
                _PB_M30_WARM.update({"slot": slot, "queued": set()})
            queued = _PB_M30_WARM["queued"]
            with _PB_M30_LOCK:
                todo = [c for c in dict.fromkeys(codes)
                        if f"{c}_{slot}" not in _PB_M30_CACHE and c not in queued]
            if not todo:
                return
            room = max(0, _PB_M30_QUEUE_MAX - len(queued))
            queued.update(todo[:room])
            if _PB_M30_WARM.get("running"):
                return                                # worker 会排干队列（含新入队的）
            _PB_M30_WARM["running"] = True

        def _run():
            from concurrent.futures import ThreadPoolExecutor
            try:
                while True:
                    with _PB_M30_WARM_LOCK:
                        batch = []
                        for c in list(_PB_M30_WARM["queued"]):
                            if len(batch) >= 200:
                                break
                            _PB_M30_WARM["queued"].discard(c)
                            batch.append(c)
                        if not batch:
                            _PB_M30_WARM["running"] = False
                            return

                    def _one(bc):
                        key = f"{bc}_{slot}"
                        with _PB_M30_LOCK:
                            if key in _PB_M30_CACHE:
                                return
                        try:
                            df = _fetch_min_bars(bc, "30min")       # 在线→磁盘兜底（后台线程）
                        except Exception:
                            df = None
                        snap = _build_m30_light(df)
                        with _PB_M30_LOCK:
                            if len(_PB_M30_CACHE) > _PB_M30_MAX:
                                _PB_M30_CACHE.clear()
                            _PB_M30_CACHE[key] = snap
                    with ThreadPoolExecutor(max_workers=2,   # 2026-11-24：3→2（同上，让 GIL）
                                            thread_name_prefix="pb-m30") as ex:
                        list(ex.map(_one, batch))
            except Exception:
                with _PB_M30_WARM_LOCK:
                    _PB_M30_WARM["running"] = False

        _th.Thread(target=_run, daemon=True, name="pb-m30-warm").start()

    # ---------------- 仓位结构（30min/10min 结构参考）----------------
    def load_market_beacon(self, date=None, top_n=None, client_ver=None, focus=None):
        """…（`focus` = 前端当前**展开的板块名**列表，2026-12-07 懒加载优化）。

        默认卡片全部收起（前端 `display:none` 仍把 ~1000 行塞在 DOM 里）。原来后端无差别
        为全部行算 tags/重列/预热结构+30min，白烧 CPU。现在 `focus` 非 None 时：
          · tags / 重列 / m30+结构预热 只针对展开板块的行；
          · 收起板块的行仍带轻列（价/涨幅/梯队），展开哪张卡下一拍只补那张卡。
        `focus=None`（老前端/测试）保持原全量行为。

        **市场风向标**：人气概念板块 × 该板块的代表公司（龙头 + 中军），列沿用建仓信号扫描。

        ⚠️⚠️ **纯描述性看盘，不是信号**。`_tier_sector_stocks` 的实测结论是
        「龙头/中军**无前瞻区分度**」（977 池 × 2009 日、行业口径、同板块同日配对、按日聚类 t、
        分半窗翻号；涨幅头名 vs 杂毛 H=5 仅 −0.021pp t=−0.40，**成交额头名反而 −0.302pp t=−5.7**）。
        ⇒ 本面板只回答「**今天的钱在哪个板块、谁在场**」，**不要当买卖依据**。

        口径
          · 人气板块 = `stock_hunter/history/daily_summary.json` 里 **≤ date 的最近一日**，按
            `平均分` 降序（与「选股猎手」GUI 板块表同口径）；`top_n=None/0` ⇒ **全部板块**
            （owner 2026-10-13：不再只取前 N）。
          · 成分股 = `_concept_board()`（概念主板块，与 `prescreen.sym2board_map()` 同口径）。
          · 每只的 涨幅/成交额：盘后读 `market_{day}.csv`；盘中（09:15 后）读 **QuoteBus
            批量快照**（共享档，一次全市场，后台线程）；都拿不到才回本地日线缓存。
            `_tier_sector_stocks` 只用 `amount` 参与**比值**（板块中位数 × 5），
            故单位因子整体约掉，不必纠结手/股（QuoteBus 的万元会先乘 1e4 对齐元）。
          · 代表公司 = **龙头(全部) + 中军(全部)**（owner 2026-10-13 明确：中军不做截断）。

        **两级 SWR**（2026-10-13）—— 两级都**不在 pywebview 主线程上算**，这是本仓每次 GUI
        冻死的老形状。量级实测：
          · **骨架**（成分 → 涨幅/成交额 → 分档 → 龙头/中军）：全部板块要读 ~1300 个日线缓存 ≈ **6s**
          · **重列**（建仓判定/得分/通过/阶段 + 技术标签）：~330 只 ≈ **18s**
        主线程只做**缓存读**（骨架/重列命中 + 仓位结构 + 30min 判定）。
        2026-11-22 P1-2：组包产物按指纹**记忆化**（骨架ts/重列ts/tags ts/30min 时段/预热进度），
        指纹没变直接回上次结果（此前每拍都逐行重组 200~400KB，慢日志 13,785 次 avg 1.8s，
        自称"稳态 ~50ms"名不副实）；另支持可选 `client_ver` 版本握手——前端回传上次的
        `ver` 且指纹未变 ⇒ 只回 `{"unchanged": true, "ver": ...}`（几百字节）。
        前端按"齐没齐"切 TTL：未齐 3s 短轮询、齐了 60s（见 `web/app.js::_beaconReady`）。
        """
        # 键里带 daily_summary.json 的 mtime：猎手跑完重写该文件 ⇒ 骨架缓存立即失效、
        # 下一轮轮询即重算，板块排名与选股猎手对齐（原来要等 90s TTL + 前端 60s 轮询）。
        try:
            _sum_mt = (BASE / "stock_hunter" / "history" / "daily_summary.json").stat().st_mtime
        except OSError:
            _sum_mt = 0.0
        key = (str(date or ""), int(top_n or 0), datetime.now().strftime("%Y-%m-%d"), _sum_mt)
        with _BEACON_LOCK:
            sk = _BEACON_SKELETON
            have = sk.get("val") if sk.get("key") == key else None
            fresh = have is not None and (_time_mod.time() - sk.get("ts", 0.0)) < self._BEACON_SKELETON_TTL
            running = bool(sk.get("running"))
        if not fresh and not running:
            with _BEACON_LOCK:
                _BEACON_SKELETON["running"] = True

            def _bg_sk(_k=key, _d=date, _t=top_n):
                try:
                    v = self._beacon_skeleton(_d, _t)
                    with _BEACON_LOCK:
                        _BEACON_SKELETON.update({"key": _k, "ts": _time_mod.time(), "val": v})
                except Exception:
                    _swallow("gui._bg_sk")  # 原裸 pass：计数化（P1-6），行为等价
                finally:
                    with _BEACON_LOCK:
                        _BEACON_SKELETON["running"] = False
            threading.Thread(target=_bg_sk, name="beacon-skel", daemon=True).start()
        if have is None:
            # 骨架还没算完：返回 pending（**不是**空错误）—— 前端短轮询即可（实测 ~6s 出）
            return _clean({"available": True, "pending": True, "sectors": [],
                           "date": "", "n_codes": 0, "enrich_pending": True})
        _day, sectors, all_codes = have
        # 展开板块（focus）→ 只给这些板块的行做重活；None = 老前端，全量。
        _focus = None if focus is None else tuple(sorted({str(x) for x in focus if str(x or "").strip()}))
        _focus_codes = []
        if _focus is not None:
            _focus_codes = list(dict.fromkeys(
                m["code"] for s in sectors if s.get("name") in _focus
                for m in (s.get("rows") or [])))
        _work_codes = _focus_codes if _focus is not None else list(all_codes)
        if not all_codes:
            return _clean({"available": True, "date": _day, "trade_date": str(date or ""),
                           "pending": False, "top_n": int(top_n or 0), "sectors": sectors,
                           "n_codes": 0, "enrich_pending": False,
                           "cond_labels": COND_LABELS})
        # ── 重列：同样后台算 ──
        ekey = (_day, tuple(sorted(_work_codes)), _focus)
        with _BEACON_LOCK:
            en = _BEACON_ENRICH
            rows = en.get("rows") if en.get("key") == ekey else None
            efresh = rows is not None and (_time_mod.time() - en.get("ts", 0.0)) < self._BEACON_TTL
            erunning = bool(en.get("running"))
        if not efresh and not erunning:
            with _BEACON_LOCK:
                _BEACON_ENRICH["running"] = True

            def _bg_en(_codes=list(_work_codes), _date=str(date or _day), _k=ekey):
                try:
                    r = self._beacon_enrich(_codes, _date) if _codes else {}
                    with _BEACON_LOCK:
                        _BEACON_ENRICH.update({"key": _k, "ts": _time_mod.time(), "rows": r})
                except Exception:
                    _swallow("gui._bg_en")  # 原裸 pass：计数化（P1-6），行为等价
                finally:
                    with _BEACON_LOCK:
                        _BEACON_ENRICH["running"] = False
            threading.Thread(target=_bg_en, name="beacon-enrich", daemon=True).start()
        # ── 主线程只做缓存读 ──
        try:
            if _work_codes:                       # focus 为空（全部收起）⇒ 不预热，省 CPU
                self._kick_pb_m30_warm(_work_codes)      # 每 30min 时段节流一次
                # 仓位结构列（日线阶段/仓位结构/30m MA5 同源）：原来只读不预热 ⇒ 风向标本面板
                # 这三列永远 ⏳。2026-10-13 预热队列化（按 code 去重、60只/轮×2线程渐进排干、
                # 磁盘优先）后补上路，不再抢闸/饿死。
                self._kick_pb_struct_warm(_work_codes)
        except Exception:
            _swallow("gui.load_market_beacon")  # 原裸 pass：计数化（P1-6），行为等价
        # ── 组包记忆化 + 版本握手（2026-11-22 P1-2）──
        # 指纹 = (骨架key+ts, 重列ts, 重列是否就绪, tags缓存ts, 30min时段, 结构/m30缓存规模)。
        # 结构/m30 缓存规模反映**预热进度**（懒列自填中指纹持续变 ⇒ 逐拍重组包=旧行为；
        # 预热齐了规模稳定 ⇒ 直接回上次组包产物）。指纹没变时 tags 缓存若已过期，
        # 顺手踢一脚它的后台重算（不阻塞、不取结果），新 ts 落地后指纹自然变 ⇒ 重组包。
        import hashlib as _hl
        _today_s = datetime.now().strftime("%Y-%m-%d")
        _codes_fp = _hl.md5(",".join(sorted({str(c) for c in _work_codes})).encode()).hexdigest()[:12]
        with _TAGS_LOCK:
            _tags_ent = _TAGS_CACHE.get(f"{_today_s}::{_codes_fp}")
        _tags_ts = float((_tags_ent or {}).get("ts") or 0.0)
        _tags_stale = (_tags_ent is None
                       or (_time_mod.time() - _tags_ts) >= _tags_ttl_now())
        with _BEACON_LOCK:
            _sk_ts = float(_BEACON_SKELETON.get("ts") or 0.0)
            _en_ts = float(_BEACON_ENRICH.get("ts") or 0.0)
        with _PB_STRUCT_LOCK:
            _n_struct = len(_PB_STRUCT_CACHE)
        with _PB_M30_LOCK:
            _n_m30 = len(_PB_M30_CACHE)
        _pkg_key = (key, _focus)
        ver = _hl.md5(repr((_pkg_key, _sk_ts, _en_ts, rows is None, _tags_ts,
                            _min_bars_slot(), _n_struct, _n_m30)).encode()).hexdigest()[:16]
        with _BEACON_PKG_LOCK:
            _pkg_pay = _BEACON_PKG.get("payload") if _BEACON_PKG.get("ver") == ver else None
        if _pkg_pay is not None:
            if _tags_stale and _work_codes:
                self._kick_beacon_tags_bg(_work_codes)   # 后台单飞，绝不阻塞 js_api 线程
            if client_ver and str(client_ver) == ver:
                return _clean({"unchanged": True, "ver": ver})
            return _pkg_pay          # ⚠️ 下游（pywebview 串行化）只读不改，无需深拷贝
        # ── 指纹变了 ⇒ **后台组包（SWR）**（2026-12-06 提速②）──
        # 加「沪深300 全成分卡」后行数 330→1075：组包里的 tags/站上5日线批算是逐只的
        # （实测 8.96s，冷启动更久），叠加骨架 22s，把 js_api 打穿 20s（前端报
        # 「投递层积压，该次结果已丢弃」）。改成后台单飞组包，接口退化为 O(1)：
        # 有上一版就先回上一版，没有就回 pending，前端轮询自然补齐。
        with _BEACON_PKG_LOCK:
            _pk_running = bool(_BEACON_PKG.get("running"))
            _last_key = _BEACON_PKG.get("key")
            _last_pay = _BEACON_PKG.get("payload")
            _last_ver = _BEACON_PKG.get("ver")
        if not _pk_running:
            with _BEACON_PKG_LOCK:
                _BEACON_PKG["running"] = True

            def _bg_pack(_k=_pkg_key, _v=ver, _secs=sectors, _codes=list(_work_codes),
                         _day=_day, _date=str(date or _day), _rows=rows, _tn=top_n):
                try:
                    _pay = self._beacon_pack(_secs, _codes, _day, _date, _tn, _rows, _v)
                    with _BEACON_PKG_LOCK:
                        _BEACON_PKG.update({"ver": _v, "payload": _pay, "key": _k,
                                            "ts": _time_mod.time()})
                except Exception:
                    _swallow("gui._beacon_bg_pack")
                finally:
                    with _BEACON_PKG_LOCK:
                        _BEACON_PKG["running"] = False
            threading.Thread(target=_bg_pack, name="beacon-pack", daemon=True).start()
        if _last_pay is not None and _last_key == _pkg_key:
            if client_ver and str(client_ver) == str(_last_ver):
                return _clean({"unchanged": True, "ver": _last_ver})
            return _last_pay
        # focus 刚变（展开/收起）⇒ 新包还没好：先回同一天上一版，别把面板清空。
        if _last_pay is not None and _last_pay.get("date") == _day:
            return _last_pay
        # 首次（或切了 date/top_n）且还没组过包：回 pending，前端显示"计算中"
        return _clean({"available": True, "pending": True, "sectors": [], "date": "",
                       "n_codes": len(all_codes), "enrich_pending": True})

    def _kick_beacon_tags_bg(self, codes):
        """风向标标签过期 ⇒ **后台**踢一次批量重算（单飞 + 120s 节流）。

        绝不能在本函数返回前调用 `load_stock_tags_batch`：它即便命中旧缓存也要逐只算
        `ma5_streak`/结构映射，1592 行时 >20s，会打穿前端 api_timeout（2026-12-07 实报）。
        """
        now = _time_mod.time()
        with _BEACON_LOCK:
            if _BEACON_TAGS_KICK.get("running"):
                return
            if now - float(_BEACON_TAGS_KICK.get("ts") or 0.0) < _BEACON_TAGS_KICK_MIN_INTERVAL:
                return
            _BEACON_TAGS_KICK.update({"running": True, "ts": now})

        def _bg():
            try:
                self.load_stock_tags_batch(codes, offline=True, include_streak=False)
            except Exception:
                _swallow("gui._beacon_tags_kick")
            finally:
                with _BEACON_LOCK:
                    _BEACON_TAGS_KICK["running"] = False

        threading.Thread(target=_bg, name="beacon-tags-kick", daemon=True).start()

    def _beacon_pack(self, sectors, all_codes, _day, date, top_n, rows, ver):
        """（**只许后台线程调**）骨架 + 重列 → 可下发 payload。

        2026-12-06：从 `load_market_beacon` 里挪出来后台跑 —— 逐只批算（tags / 站上5日线）
        在 1075 行时要 ~9s，冷启动更久，放在 js_api 线程上会打穿前端 20s 超时。
        """
        try:
            # 2026-10-18：**offline=True**（批量视图铁律）。288 只代表股若走在线路径，每只都会
            # `_append_today_forming_bar` → 单只快照（2s 超时）⇒ 恢复/盘后高峰把 6 个工作线程
            # 全压在网络上，是卡顿大户；且风向标只做展示，日线缓存 + 批量快照已够。
            _tags_map = (self.load_stock_tags_batch(all_codes, offline=True,
                                                    include_streak=False) or {}).get("tags") or {}
        except Exception:
            _tags_map = {}
        for sec in sectors:
            for m in sec["rows"]:
                m.update((rows or {}).get(m["code"]) or {})
                m["structure"] = self._pb_struct_get(m["code"])
                m["m30_verdict"] = self._m30_verdict_pb(m["code"])
                # ma5_streak 由后台 `_beacon_enrich` 一并算好（别在调用线程读日线文件）
                m["tags"] = (_tags_map.get(m["code"]) or {}).get("tags") or []
        return _clean({"available": True, "date": _day, "trade_date": str(date or ""),
                       "pending": False, "top_n": int(top_n or 0), "sectors": sectors,
                       "n_codes": len(all_codes), "enrich_pending": rows is None,
                       # 2026-10-16：时机条件列的**标签真源**（同猎手表 payload）。本表列沿用
                       # 「建仓信号扫描」那套，该列也必须同源，否则同一只票三张表三种圆点数。
                       "cond_labels": COND_LABELS,
                       "ver": ver})

    def _beacon_skeleton(self, date, top_n):
        """（**只许后台线程调**）人气板块 + 成分 + 分档 → `(day, sectors, all_codes)`。

        本面板最贵的一段：全部板块要读 ~1300 个日线缓存（实测 ~6s）。
        """
        from collections import defaultdict
        try:
            _sum = json.loads((BASE / "stock_hunter" / "history" / "daily_summary.json")
                              .read_text(encoding="utf-8"))
        except Exception:
            return "", [], []
        _d0 = str(date or datetime.now().strftime("%Y-%m-%d")).replace("-", "")[:8]
        _days = sorted(k for k in _sum if str(k) <= _d0)
        if not _days:
            return "", [], []
        _day = _days[-1]
        # 排序口径 = 「选股猎手」GUI 板块表：`load_concept_summary` 按 **平均分** 降序
        # （data_loader.py），前端按后端顺序渲染 ⇒ 这里必须同口径按平均分，否则两边排名错位。
        # ⚠️ 不要改成文件顺序或热度分：daily_summary.json 有两个写入方（GUI 保存=平均分序、
        #    CLI 管线=_save_sector_history=热度分序），文件顺序不稳定；只有重排平均分才恒定对齐。
        _rank = sorted((x for x in (_sum.get(_day) or []) if isinstance(x, dict)),
                       key=lambda x: -(x.get("平均分") or 0))
        if top_n:
            _rank = _rank[:max(1, int(top_n))]
        bmap = _concept_board()
        members = defaultdict(list)
        for c, b in bmap.items():
            if b:
                members[b].append(c)
        # 追加槽主题板块（脑机接口/量子科技…）在主板块映射里没有成员 ⇒ 用全槽映射兜底。
        members_all = defaultdict(list)
        for c, _bs in _concept_boards_all().items():
            for _b in _bs:
                members_all[_b].append(c)
        names = _concept_names()

        # 2026-12-06 提速①：当日全市场行情直接读 `market_{day}.csv`（猎手日频落盘，一次读
        # 5000+ 只的 涨跌幅/成交额），比逐只解析日线缓存 JSON（~1600 次 × 12ms ≈ 20s）
        # 快两个数量级；也让冷启动的长脚本不再长时间占 GIL（js_api 超时的真因）。
        # 口径更准：原来取的是"日线缓存最新一天"，现在取**汇总日当天**。
        _day_stats = {}
        try:
            import csv as _csv
            _fp = BASE / "stock_hunter" / "data" / f"market_{_day}.csv"
            with open(_fp, encoding="utf-8-sig", newline="") as _f:
                for _row in _csv.DictReader(_f):
                    _c = str(_row.get("代码") or "").strip()
                    if len(_c) != 6 or not _c.isdigit():
                        continue
                    try:
                        _p = float(_row.get("涨跌幅") or "nan")
                        _a = float(_row.get("成交额") or 0.0)
                    except Exception:
                        continue
                    if _p != _p:      # NaN
                        continue
                    _day_stats[_c] = (round(_p, 2), _a)
        except Exception:
            _day_stats = {}

        # 2026-12-07 修「风向标迟迟不更新」：`market_{day}.csv` 只在**盘后**落盘（盘中
        # `fetch_for_date` 不复用缓存，也就不会写文件），原来盘中只能逐只读日线缓存 —— 那些
        # 快照停在 09:32 的预热结果，整块面板的涨幅/成交额一整天不动，且 5394 只 × mtime
        # 读文件 ≈30s。改为：盘中（09:15 后）先用 **QuoteBus 批量快照**（后台线程允许出网，
        # 铁律③：行情消费只走 QuoteBus），一次拿全市场涨跌幅/成交额；拿不到的码再回日线缓存。
        _nowdt = datetime.now()
        _today_s = _nowdt.strftime("%Y%m%d")
        # 单测（test_market_beacon 明确要求「只读缓存，零网络」）不触发批量快照；
        # pytest 会自动设置 PYTEST_CURRENT_TEST。生产/手工脚本不受影响。
        _net_ok = not os.environ.get("PYTEST_CURRENT_TEST")
        if (_net_ok and (not _day_stats) and _day == _today_s
                and (_nowdt.hour * 100 + _nowdt.minute) >= 915):
            try:
                _nowts = _time_mod.time()
                _mem = _BEACON_QUOTE_MEM
                if _mem.get("stats") and (_nowts - float(_mem.get("ts") or 0.0)) < _BEACON_QUOTE_MEM_TTL:
                    _day_stats.update(_mem["stats"])
                else:
                    _need = []
                    for _x in _rank:
                        _nm = str(_x.get("板块") or "")
                        _nm = {"超节点": "华为产业链"}.get(_nm, _nm)
                        _need.extend(members.get(_nm) or members_all.get(_nm, []))
                    _need = list(dict.fromkeys(_need))
                    if _need:
                        from core.market_data import quote_bus as _qb
                        _qs = _qb.get_quotes(_need, 60.0) or {}
                        _tstr = _nowdt.strftime("%Y-%m-%d")
                        for _c, _q in _qs.items():
                            if str((_q or {}).get("ts_date") or "") != _tstr:
                                continue          # 昨收/停牌快照：不能冒充今日
                            _p = _q.get("pct")
                            if _p is None:
                                continue
                            try:
                                # quote 的成交额单位是**万元**；CSV/日线缓存是元
                                _day_stats[str(_c)] = (round(float(_p), 2),
                                                       float(_q.get("amount_wan") or 0.0) * 1e4)
                            except Exception:
                                continue
                    if _day_stats:
                        _mem.update({"ts": _nowts, "stats": dict(_day_stats)})
            except Exception:
                _swallow("gui._beacon_quote_fill")

        def _daily_stats(code):
            """→ (change_pct 百分数, amount)。读不到 → (None, None)（`_tier_sector_stocks` 会跳过）。

            ⚠️ 必须按 **文件 mtime** 缓存：逐只读 JSON ≈ 12ms、全池 ≈6s。mtime 既判新旧
            （盘中日线缓存会被回写），又避免同一轮里重复解析。
            """
            _hit_day = _day_stats.get(code)
            if _hit_day is not None:
                return _hit_day
            fp = _DAILY_KLINE_DIR / f"{code}.json"
            try:
                mt = fp.stat().st_mtime
            except OSError:
                return None, None
            hit = _BEACON_STATS.get(code)
            if hit and hit[0] == mt:
                return hit[1], hit[2]
            try:
                rows = json.loads(fp.read_text(encoding="utf-8")).get("rows") or []
                if len(rows) < 2:
                    return None, None
                cur, prev = rows[-1], rows[-2]
                pc, cc = float(prev.get("close") or 0), float(cur.get("close") or 0)
                if pc <= 0 or cc <= 0:
                    return None, None
                vol = float(cur.get("volume") or 0)
                _BEACON_STATS[code] = (mt, round((cc / pc - 1) * 100, 2), cc * vol)
                if len(_BEACON_STATS) > 8000:      # 无界增长防护（全池也就 5000+）
                    _BEACON_STATS.clear()
                return _BEACON_STATS[code][1], _BEACON_STATS[code][2]
            except Exception:
                return None, None

        sectors, all_codes = [], []
        _alias = {"超节点": "华为产业链"}      # 2026-12-03 概念改名：历史 daily_summary 仍用旧名
        _seen = set()
        for x in _rank:
            name = str(x.get("板块") or "")
            if not name:
                continue
            name = _alias.get(name, name)
            if name in _seen:
                continue
            _seen.add(name)
            _pool = members.get(name) or members_all.get(name, [])
            ms = []
            for c in _pool:
                pct, amt = _daily_stats(c)
                if pct is None:
                    continue
                ms.append({"code": c, "name": names.get(c, c),
                           "change_pct": pct, "amount": amt})
            _tier_sector_stocks(ms)                      # 就地打 tier
            reps = [m for m in ms if m.get("tier") in ("龙头", "中军")]
            if not reps:
                continue                                  # 该板块无分层 ⇒ 如实不显示（不硬凑）
            reps.sort(key=lambda m: (m["tier"] != "龙头", -(m.get("amount") or 0)))
            _rt = [m.get("change_pct") for m in ms if m.get("change_pct") is not None]
            sectors.append({"name": name, "avg": x.get("平均分"), "limitup": x.get("涨停数"),
                            "members": len(_pool), "rows": reps,
                            "rt_avg": round(sum(_rt) / len(_rt), 2) if _rt else None})
            all_codes += [m["code"] for m in reps]
        # 2026-12-11 owner：「板块排名没有根据最新状态实时排名」——盘中按**实时均涨跌**(rt_avg)
        # 降序重排概念板块（沪深300 index 卡在下方单独追加、固定排最后，不参与重排）。
        sectors.sort(key=lambda s: -(s.get("rt_avg") if s.get("rt_avg") is not None else -999))
        # ── 2026-12-06 owner：「市场风向标中补充沪深300中的全部成分股」──
        # 单独一张卡，**排在最后**：不参与前 10 名配色、也不会挤乱「前3名易主」的变化告警。
        # 行**不按龙头/中军过滤**（owner 要全部成分），tier 仍算出来只用于配色。
        try:
            from core.index_membership import members_of as _idx_members
            _hs = _idx_members("沪深300")
        except Exception:
            _hs = []
        if _hs:
            # 2026-12-06 owner：「沪深300按照板块分类显示」——行上带一级板块
            # （`_sector_map()`：取第 1 个**非指数/机构**的 category{1..9}，legacy sector 兜底），
            # 前端按它分组渲染；无板块的落「其他（未归类）」。
            _bmap = _sector_map()
            ms = []
            for c in _hs:
                pct, amt = _daily_stats(c)
                if pct is None:
                    continue
                ms.append({"code": c, "name": names.get(c, c),
                           "change_pct": pct, "amount": amt,
                           "sector": _bmap.get(c) or "其他（未归类）"})
            if ms:
                _tier_sector_stocks(ms)
                # 指数卡按**当日涨幅降序**（风向标要看"谁在涨"；概念卡的龙头/中军序不动）
                ms.sort(key=lambda m: -(m.get("change_pct") if m.get("change_pct") is not None
                                        else -99))
                _lu = sum(1 for m in ms if (m.get("change_pct") or 0) >= 9.5)
                _avg = round(sum(m["change_pct"] for m in ms) / len(ms), 2)
                sectors.append({"name": "沪深300", "avg": _avg, "limitup": _lu,
                                "members": len(ms), "rows": ms, "kind": "index"})
                all_codes += [m["code"] for m in ms]
        return _day, sectors, list(dict.fromkeys(all_codes))
    def _beacon_enrich(self, codes, date):
        """后台补「重列」：建仓判定/得分/通过/阶段/时机 + 技术标签。**只许后台线程调。**"""
        out = {}
        # 2026-12-07 提速：猎手每 30min 已把 build_* 算好落盘（hunter_run_result.json），
        # 直接复用；~1000 行逐只重算 conformance 要 1~3 分钟，是风向标后台常驻 CPU 的大头。
        # `date` 有两种形态（骨架给 20261207，猎手文件是 2026-12-07）⇒ 先归一。
        _dd = str(date or "")
        if len(_dd) == 8 and _dd.isdigit():
            _dd = f"{_dd[:4]}-{_dd[4:6]}-{_dd[6:]}"
        _cached_all = _hunter_result_build_map()      # 按文件 mtime 缓存，首读一次 6MB
        _cached = (_cached_all
                   if str(_HUNTER_RESULT_BUILD.get("date") or "").replace("-", "") == _dd.replace("-", "")
                   else {})
        _todo = [c for c in codes if str(c) not in _cached]
        try:
            conf = self._hunter_build_conformance(_todo, _dd) or {} if _todo else {}
        except Exception:
            conf = {}

        def _g(c):
            r = _cached.get(str(c))
            if r is not None:
                return {"go": r.get("build_go"), "regime": r.get("build_regime"),
                        "met": r.get("build_met"), "conds": r.get("build_conds"),
                        "reason": r.get("build_reason"), "score": r.get("build_score"),
                        "score_ceiling": r.get("build_ceiling"),
                        "signal_reachable": r.get("build_reachable"),
                        "verdict": r.get("build_verdict"), "veto": r.get("build_veto"),
                        "above_ma5": r.get("build_above_ma5"),
                        "above_ma20": r.get("build_above_ma20"),
                        "stage": r.get("build_stage"),
                        "stage_slope20": r.get("build_stage_slope20"),
                        "price": r.get("build_price")}
            return conf.get(c) or {}

        # ⚠️ tags **不在这里取**：`load_stock_tags_batch` 冷启动是"起后台算 + 立即返空"，
        # 在这里取会把**空 tags 钉进 120s 缓存**（实测踩到）。它本身设计成可 10s 轮询的
        # 便宜调用（命中缓存即时返回）⇒ 放主线程，见调用点。
        for c in codes:
            g = _g(c)
            try:
                _ms = self._ma5_streak_fields(c, date)
            except Exception:
                _ms = None
            out[c] = {
                "build_go": g.get("go"), "build_regime": g.get("regime"),
                "build_met": g.get("met"), "build_conds": g.get("conds"),
                "build_reason": g.get("reason"), "build_score": g.get("score"),
                "build_ceiling": g.get("score_ceiling"),
                "build_reachable": g.get("signal_reachable"),
                "build_verdict": g.get("verdict"), "build_veto": g.get("veto") or [],
                "build_above_ma5": g.get("above_ma5"),
                "build_above_ma20": g.get("above_ma20"), "build_stage": g.get("stage"),
                "build_stage_slope20": g.get("stage_slope20"),
                "build_price": g.get("price"),
                # 2026-11-11：站上5日线天数（替代 30min判定 列）；后台算，主线程只读
                # 2026-12-17：一次取四元组（原 4 调 × 1000 只）
                **({} if _ms is None else {
                    "ma5_streak": _ms[0], "ma5_streak_prev": _ms[1],
                    "ma5_streak_break": _ms[2], "ma5_streak_prev_break": _ms[3]}),
                # 2026-10-31 owner：「市场风向也要显示周线 MACD 是否翻红」——
                # 后台 enrich 时顺带算好（零网络、按缓存 mtime 记忆），主线程只读。
                "wm": _wm_state_of_code(c),
                # 2026-12-17 owner：「市场风向中的个股打上上面两个logo」⇒ 月线同口径一并下发，
                # 前端用 紫★(周红)/青🌙(月红) 与持仓股表同款标识。
                "mm": _mm_state_of_code(c),
            }
        try:
            _macd_states_save(force=False)
        except Exception:
            _swallow("gui._beacon_enrich.save")
        try:
            self._kick_pb_m30_warm(codes)      # 每 30min 时段节流一次
        except Exception:
            _swallow("gui._beacon_enrich")  # 原裸 pass：计数化（P1-6），行为等价
        return out

    def _pb_struct_get(self, code):
        """建仓表「仓位结构」：读缓存（**主线程零计算零网络**）。未热 → pending。"""
        base = str(code).split("_")[0]
        key = f"{base}_{_min_bars_slot()}"
        with _PB_STRUCT_LOCK:
            st = _PB_STRUCT_CACHE.get(key)
        if st is None:
            return {"ok": False, "pending": True,
                    "reason": "结构层后台计算中…（整池首轮约 10~30s，之后按 30min 时段刷新）"}
        return st

    # ---------- 当日「均线回站」+ 突破时刻（2026-10-23 owner） ----------
    # 「建仓信号扫描 / 持仓 30 分钟风险体检 / 异常监控池」三张表**同一份缓存、同一个渲染器**。
    # 口径：`core.ma_reclaim.reclaim_today`；时刻 = 今日 5min bar 里**第一次**收盘价站上 MA(p) 的那根。
    # 纪律与 30min 判定/仓位结构一致：**后台预热 + 主线程只读**、未热给 pending、前端轮询自填。
    @staticmethod
    def _ma_reclaim_ttl():
        try:
            now = datetime.now()
            hm = now.strftime("%H:%M")
            if now.weekday() >= 5 or hm >= "15:00" or hm < "09:15":
                return 6 * 3600.0
        except Exception:
            _swallow("gui._ma_reclaim_ttl")  # 原裸 pass：计数化（P1-6），行为等价
        return _MA_RC_TTL

    def _ma_reclaim_compute(self, code, date):
        """单只：截至昨日的日线收盘 + 今日 5min bar → {"basis": 均线基准日, "ma": {period: {time, ma, dev_pct}}}。

        返回 None = 取数失败（停牌/北交所无分时/网络）；worker 会给它记一条**短负缓存**，
        避免每次轮询都重踢同几个不可能成功的码。
        """
        from core.ma_reclaim import reclaim_today
        c6 = str(code).split("_")[0]
        try:
            blob = json.loads((_DAILY_KLINE_DIR / f"{c6}.json").read_text(encoding="utf-8"))
        except Exception:
            return None
        closes, cdates = [], []
        for r in blob.get("rows") or []:
            d = str(r.get("date"))[:10]
            if d >= date:                      # 基准**不含当日**（MA 用「前 p-1 日 + 今日价」）
                break
            try:
                v = float(r.get("close"))
            except (TypeError, ValueError):
                continue
            if v > 0:
                closes.append(v)
                cdates.append(d)
        if len(closes) < 59:                   # 最长周期 60 天要 59 根做阈值
            return {"basis": (cdates[-1] if cdates else None), "ma": {}}
        # ⚠️ **必须先把分钟数据拿去补日线缓存缺的最近几天**，再判回站（2026-10-23 owner 实报）：
        #    监控池里的票本地日线缓存可能停在几天前（深圳华强 002056 停在 10-20），
        #    于是"昨收"是 10-20 的、昨 MA(p) 也是旧的 ⇒ 明明今天刚站上 5 日线却判成"不算"，
        #    行底色（也用旧收盘算）还会显示成跌破。分钟线一次拿 340 根 ≈ 最近 7 个交易日，
        #    按日取最后一根收盘就能把这几天补齐，零额外网络。
        bars_all = _fetch_min_bars_tencent(c6, "5min")
        if bars_all is None or getattr(bars_all, "empty", True):
            return None
        try:
            _bd = bars_all["time"].astype(str).str[:10]
        except Exception:
            return None
        _last = cdates[-1] if cdates else ""
        for _d, _g in bars_all.assign(_d=_bd).groupby("_d", sort=True):
            if _d <= _last or _d >= str(date):
                continue                       # 缓存已有的、以及今天的，都不并进来
            try:
                _c = float(_g["close"].iloc[-1])
            except Exception:
                continue
            if _c > 0:
                closes.append(_c)
                cdates.append(str(_d))
        _basis = cdates[-1] if cdates else None
        # **必要条件的廉价预筛**：回站要求「昨收 < 昨MA(p)」。用的已是**补齐后**的昨收。
        from core.ma_reclaim import RECLAIM_PERIODS
        prev_close = closes[-1]
        cand = [p for p in RECLAIM_PERIODS
                if len(closes) >= p and prev_close < float(sum(closes[-p:]) / p)]
        # 行底色要用的「现价 vs 5 日线」也用同一份新鲜基准（前端优先读这个，见 abnormal pool）
        bars = bars_all.assign(_d=_bd)
        bars = bars[bars["_d"] == str(date)]
        if bars.empty:
            return None                        # 今天还没分钟数据（盘前/停牌/北交所）
        try:
            _price = float(bars["close"].iloc[-1])
        except Exception:
            return None
        out = {"basis": _basis, "ma": {}, "price": round(_price, 3)}
        for _p, _k in ((5, "above5"), (20, "above20")):
            if len(closes) >= _p:
                _thr = float(sum(closes[-(_p - 1):]) / (_p - 1))
                out[_k] = bool(_price > _thr)
                out[_k + "_ma"] = round((_thr * (_p - 1) + _price) / _p, 3)
        # ① 「回站」口径（昨收 < 昨MA、今日站上）—— 只算预筛剩的那几条均线；
        #    basis = 均线基准日（缓存陈旧时前端 tooltip 会如实标出）
        if cand:
            try:
                out["ma"] = reclaim_today(closes, bars, periods=cand) or {}
            except Exception:
                out["ma"] = {}
        # ② 「盘内 V 反转」口径（2026-10-27 owner 实报 600900 长江电力）：
        #    昨收**已在** MA 上方 ⇒ 回站永远不成立，但今日先跌破、午后又收回，交易上就是
        #    「站上5日线」。飞书那条链（`position_builder.scan_ma_reclaims` 的 V 反转分支）
        #    早就认这个口径，GUI 这一列原来只认回站 ⇒ 同一件事一边有提示、另一边显示「—」。
        #    这里补齐，口径与飞书完全一致（动态 MA：(前 p-1 日收盘和 + 当根价) / p）。
        self._ma_reclaim_add_v(out, closes, bars)
        return out

    @staticmethod
    def _ma_reclaim_add_v(out: dict, closes: list, bars) -> None:
        """把「今日先跌破、之后首次收回站上 MA(p)」的时刻补进 `out["ma"]`（kind=vrev）。

        只在**昨收已在 MA 上方**（回站不成立）且今日确实先跌破过时才补，
        避免与 ① 的回站时刻重复；已在 ma 里的周期不动。
        """
        try:
            import numpy as _np
            times = [str(t) for t in bars["time"]]
            px = [float(c) for c in bars["close"]]
        except Exception:
            return
        ma = out.setdefault("ma", {})
        arr = _np.asarray(closes, dtype=float)
        if len(px) < 2:
            return
        # ⚠️ 只算 5/10 日：与飞书那条链（reclaim5/reclaim10）完全对齐。
        #    20/30/60 也跑过一版，但长周期「盘中短暂跌破又收回」极其常见（一次小回调就命中），
        #    会把这一列刷满噪音；回站口径仍覆盖 5/10/20/30/60 不变。
        for _p in (5, 10):
            if _p in ma or len(arr) < _p:
                continue
            prev_close = float(arr[-1])
            prev_ma = float(arr[-_p:].mean())
            if prev_close < prev_ma:
                continue                     # 回站口径，① 已处理
            prior = float(arr[-(_p - 1):].sum())
            dipped = False
            for _t, _c in zip(times, px):
                cur_ma = (prior + _c) / _p
                if cur_ma <= 0:
                    continue
                if _c <= cur_ma:
                    dipped = True
                elif dipped:
                    ma[_p] = {"time": _t[11:16], "ma": round(cur_ma, 3),
                              "dev_pct": round((_c / cur_ma - 1.0) * 100.0, 2),
                              "kind": "vrev"}
                    break

    def _ma_reclaim_get(self, code, date=None, kick=True):
        """读缓存；过期/未热则踢预热并（有过期值时）先给旧值（SWR）。

        `kick=False`：调用方已经批量踢过（`_attach_ma_reclaim` / OB 覆盖层），这里只读，
        避免每次轮询对每只票各加一次锁（76 只 × 每 10s 是无谓开销）。
        """
        date = str(date or datetime.now().strftime("%Y-%m-%d"))
        if date != datetime.now().strftime("%Y-%m-%d"):
            return {"na": True}                # 历史视图没有当日分钟，"突破时刻"无从谈起
        key = str(code).split("_")[0]
        with _MA_RC_LOCK:
            rec = _MA_RC_CACHE.get(key)
        now = _time_mod.time()
        fresh = _ma_rc_fresh(rec, date, now, self._ma_reclaim_ttl())
        if not fresh and kick:
            self._kick_ma_reclaim_warm([key], date)
        if rec and rec.get("date") == date:
            return {"date": date, "basis": rec.get("basis"), "ma": rec.get("ma") or {},
                    "above5": rec.get("above5"), "above20": rec.get("above20"),
                    "price": rec.get("price")}
        return {"pending": True}

    def _kick_ma_reclaim_warm(self, codes, date=None):
        """按 code 排队预热（同一 code 在队列里只排一次；单 worker 循环排干）。

        ⚠️ **必须先剔掉缓存仍然新鲜的码**（2026-10-23 实盘修）：原来只按"在不在队列里"去重，
        而建仓表每 10s 就 `_attach_ma_reclaim` 踢一次 48 只 ⇒ 缓存明明没过期也被重新排队重算
        ⇒ worker **永不停歇**（实测常驻 5~12% 单核），新来的票（持仓体检那 10 只）排在后面等一分钟，
        界面上就是「均线突破时刻更新太慢」。
        """
        date = str(date or datetime.now().strftime("%Y-%m-%d"))
        code_list = [str(c).split("_")[0] for c in (codes or []) if c][:_MA_RC_QUEUE_MAX]
        if not code_list:
            return
        _now = _time_mod.time()
        _ttl = self._ma_reclaim_ttl()
        with _MA_RC_LOCK:
            fresh = {c for c in code_list
                     if _ma_rc_fresh(_MA_RC_CACHE.get(c), date, _now, _ttl)}
        todo_all = [c for c in dict.fromkeys(code_list) if c not in fresh]
        if not todo_all:
            return                            # 全都新鲜 ⇒ 一次都不排
        with _MA_RC_WARM_LOCK:
            todo = [c for c in todo_all if c not in _MA_RC_WARM["queued"]]
            room = max(0, _MA_RC_QUEUE_MAX - len(_MA_RC_WARM["queued"]))
            _MA_RC_WARM["queued"].update(todo[:room])
            if _MA_RC_WARM["running"] or not _MA_RC_WARM["queued"]:
                return
            _MA_RC_WARM["running"] = True

        def _run():
            global _MA_RC_CACHE
            try:
                while True:
                    with _MA_RC_WARM_LOCK:
                        batch = list(_MA_RC_WARM["queued"])[:20]
                        for c in batch:
                            _MA_RC_WARM["queued"].discard(c)
                        if not batch:
                            _MA_RC_WARM["running"] = False
                            return
                    for c in batch:
                        try:
                            # ⚠️ **不抢 `_BG_PANDAS_SEM`**：本活 95% 在等网络（腾讯 m5 约 150ms/只），
                            #    pandas 部分只有一次 JSON 解析 + 极小数组。抢那 2 个名额会和标签批
                            #   排在一起 ⇒ 实测「突破时刻」要等一分钟才自填（owner 报"更新太慢"）。
                            #   GIL 用「每只之间睡 5ms」让出（同 `_tags_one_yield` 的做法）。
                            ma = self._ma_reclaim_compute(c, date)
                        except Exception:
                            ma = None
                        finally:
                            _time_mod.sleep(0.005)
                        if ma is None:
                            # 取数失败（停牌/北交所无分时/网络）⇒ 记一个 **短负缓存**，
                            # 否则每次轮询都会重踢、把队列打满（失败的重试没有收益）
                            with _MA_RC_LOCK:
                                _MA_RC_CACHE[c] = {"date": date, "ts": _time_mod.time(),
                                                   "basis": None, "ma": {}, "err": True}
                            continue
                        with _MA_RC_LOCK:
                            if len(_MA_RC_CACHE) > 2000:
                                _MA_RC_CACHE.clear()
                            _MA_RC_CACHE[c] = {"date": date, "ts": _time_mod.time(),
                                               "basis": ma.get("basis"), "ma": ma.get("ma") or {},
                                               "above5": ma.get("above5"), "above20": ma.get("above20"),
                                               "price": ma.get("price")}
            except Exception:
                _swallow("gui._run")  # 原裸 pass：计数化（P1-6），行为等价
            finally:
                with _MA_RC_WARM_LOCK:
                    _MA_RC_WARM["running"] = False

        _th.Thread(target=_run, name="ma-reclaim-warm", daemon=True).start()

    def _attach_ma_reclaim(self, rows, date=None):
        """给一批行（dict，含 code）挂上 `ma_reclaim` 字段，并踢预热。"""
        rows = [r for r in (rows or []) if isinstance(r, dict) and r.get("code")]
        if not rows:
            return
        date = str(date or datetime.now().strftime("%Y-%m-%d"))
        self._kick_ma_reclaim_warm([r["code"] for r in rows], date)
        for r in rows:
            try:
                r["ma_reclaim"] = self._ma_reclaim_get(r["code"], date, kick=False)
            except Exception:
                r["ma_reclaim"] = {"pending": True}
            try:                                  # 2026-11-11：站上5日线天数（异常监控池/避风港湾等）
                _ms = self._ma5_streak_fields(r["code"], date)
                if _ms is None:
                    r["ma5_streak"] = r["ma5_streak_prev"] = None
                    r["ma5_streak_prev_break"] = r["ma5_streak_break"] = None
                else:
                    r["ma5_streak"], r["ma5_streak_prev"], \
                        r["ma5_streak_break"], r["ma5_streak_prev_break"] = _ms
            except Exception:
                r["ma5_streak"] = None
                r["ma5_streak_prev"] = None
                r["ma5_streak_prev_break"] = None
                r["ma5_streak_break"] = None

    def _pb_struct_hist(self, code, date, compute=False):
        """历史日「仓位结构」：**纯磁盘、零网络**、截到该日（`load_structure(allow_network=False)`）。
        compute=False 时未算过返回 None（浏览历史不触发计算，由「扫描该日」预算好）。"""
        base = str(code).split("_")[0]
        key = f"{base}_{date}"
        with _PB_STRUCT_HIST_LOCK:
            if key in _PB_STRUCT_HIST:
                return _PB_STRUCT_HIST[key]
        if not compute:
            return None
        try:
            from core.position_structure_feed import load_structure
            _st = load_structure(base, date_str=date, allow_network=False)
        except Exception as e:
            _st = {"ok": False, "reason": str(e)[:80]}
        with _PB_STRUCT_HIST_LOCK:
            if len(_PB_STRUCT_HIST) > _PB_STRUCT_HIST_MAX:
                _PB_STRUCT_HIST.clear()
            _PB_STRUCT_HIST[key] = _st
        return _st

    # 2026-11-24：GUI 启动后 20s 内**不排**「仓位结构 / 30min 判定」预热 —— 重启瞬间
    # tags/beacon/ma-reclaim 已经在抢 CPU，再叠 7 个 pandas 线程 ⇒ 60~70% 占用，
    # js_api 排队到 10s+（owner 报"卡顿"）。错峰后由后续轮询自然补排。
    _WARM_STAGGER_SEC = 20.0
    _PROC_T0 = _time_mod.time()

    def _kick_pb_struct_warm(self, codes, force=False):
        """后台预热「仓位结构」（守护线程）。磁盘优先（`load_structure` 内部：新鲜 plain 档 →
        陈旧才出网补并落盘）。`max_workers=2`：比 30min 判定列克制——本层每只要多打一次 5min（~0.5s）。

        2026-10-13 队列化：原来是「全局每 30min 时段只放一轮」——建仓表 10s 轮询总是先抢到
        名额，OB 表/风向标的请求同一时段内被静默丢弃 ⇒ 持仓股结构列最长卡 30 分钟全 ⏳。
        改为**按 code 排队**：槽位内去重（已缓存/已排队的跳过），worker 循环分批排干
        （每轮 ≤`_PB_STRUCT_POOL_MAX` 只）。`force` 保留兼容（新设计下 per-code 去重已幂等，
        两种调用等价）。"""
        codes = [str(c).split("_")[0] for c in (codes or []) if c]
        if not codes:
            return
        if not force and (_time_mod.time() - self._PROC_T0) < self._WARM_STAGGER_SEC:
            return                      # 启动错峰：20s 内不排（下一拍轮询会再进来）
        slot = _min_bars_slot()
        with _PB_STRUCT_WARM_LOCK:
            if _PB_STRUCT_WARM.get("slot") != slot:
                _PB_STRUCT_WARM.update({"slot": slot, "queued": set()})
            queued = _PB_STRUCT_WARM["queued"]
            with _PB_STRUCT_LOCK:
                todo = [c for c in dict.fromkeys(codes)
                        if f"{c}_{slot}" not in _PB_STRUCT_CACHE and c not in queued]
            if not todo:
                return
            room = max(0, _PB_STRUCT_QUEUE_MAX - len(queued))
            queued.update(todo[:room])
            if _PB_STRUCT_WARM.get("running"):
                return                                # worker 会排干队列（含新入队的）
            _PB_STRUCT_WARM["running"] = True

        def _run():
            from concurrent.futures import ThreadPoolExecutor
            from core.position_structure_feed import load_structure, prefetch_minutes
            try:
                while True:
                    with _PB_STRUCT_WARM_LOCK:
                        batch = []
                        for c in list(_PB_STRUCT_WARM["queued"]):
                            if len(batch) >= _PB_STRUCT_POOL_MAX:
                                break
                            _PB_STRUCT_WARM["queued"].discard(c)
                            batch.append(c)
                        if not batch:
                            _PB_STRUCT_WARM["running"] = False
                            return

                    def _one(bc):
                        key = f"{bc}_{slot}"
                        with _PB_STRUCT_LOCK:
                            if key in _PB_STRUCT_CACHE:
                                return
                        try:
                            # 2026-10-30：**取数（IO）挪到信号量外**。原来整个 `load_structure`
                            # 都在 `_BG_PANDAS_SEM` 里，而它默认出网（单只 0.9~3.6s，纯磁盘 0.12s）
                            # ⇒ 2 个 pandas 名额被网络等待占住，标签批排后面，30 分钟边界堆成
                            # 3~5 分钟尖峰。现在：预取分钟线（不吃名额）→ 信号量里只算 CPU。
                            # 等价性见 tests/phase3/test_struct_prefetch_equivalence.py（逐元素）。
                            # 日线同样先取好：`load_structure` 内部在**本地缓存缺失**时会回退
                            # `provider.daily()`（GM 优先，4.5s 限流窗）——那也是一次网络等待，
                            # 不能放进信号量。取法与其内部**逐行同款**（缓存 → provider）。
                            _dly = None
                            try:
                                from core import chart_cache as _cc_d
                                _dly = _cc_d.load_daily_display(bc)
                            except Exception:
                                _dly = None
                            if _dly is None or getattr(_dly, "empty", True):
                                try:
                                    from core.market_data import get_provider as _gp
                                    _dly = _gp().daily(bc)
                                except Exception:
                                    _dly = None
                            _src = prefetch_minutes(bc)
                            with _BG_PANDAS_SEM:             # 全局最多 2 个 pandas 批活并发
                                st = load_structure(bc, allow_network=False, daily_df=_dly)
                            if isinstance(st, dict) and isinstance(st.get("data_asof"), dict) and _src:
                                st["data_asof"].update({f"src_{k}": v for k, v in _src.items()})
                        except Exception as e:
                            st = {"ok": False, "reason": str(e)[:80]}
                        with _PB_STRUCT_LOCK:
                            if len(_PB_STRUCT_CACHE) > _PB_STRUCT_MAX:
                                _PB_STRUCT_CACHE.clear()
                            _PB_STRUCT_CACHE[key] = st
                        # 2026-10-22：**每只之间让一次 GIL**。4 个 pandas 线程连续跑时，pywebview
                        # 的 UI 线程连 `Thread.start()`（每个 js_api 调用都要新起线程、并等它被调度）
                        # 都抢不到切换 ⇒ 界面上表现为"点什么都没反应"，而后端 CPU 才 1 核。
                        # macOS/Win 上 sleep(0) 不保证让出，用 5ms（单只 0.5s 的量级下无感）。
                        _time_mod.sleep(0.005)
                    # 2026-10-17：2 → 4。每只已从 1.8s 降到 ~0.5s（见 position_structure_feed
                    # 的日线缓存 + position_structure 的 strftime 优化），4 线程把 10 只持仓的
                    # 排干时间从 7.3s 压到 ~2s；仍是**固定小池**（不是每请求开线程），
                    # 不会重演「线程爆炸拖死 UI 线程」那类事故。
                    # 2026-10-30：命名（"pb-struct"）。此前是**未命名**的 ThreadPoolExecutor，
                    # 在 `thread_cpu.jsonl` 里与其它十几个池混成一组 ⇒ 每 30 分钟边界的 60% 单核
                    # 尖峰无法归因（占全部线程采样 60%）。命名后 `--threads-report` 可直接点名。
                    # 2026-11-24 owner 报 UI 卡顿：4→2。4 物理核上同时跑
                    # tags×3 + pb-struct×4 + pb-m30×3 + beacon/ma-reclaim 时 CPU 60~68%，
                    # pywebview 主线程抢不到 GIL ⇒ js_api 排队 1~14s。2 线程排干 10 只
                    # 持仓约 4s（可接受），换取 UI 响应。
                    with ThreadPoolExecutor(max_workers=2,
                                            thread_name_prefix="pb-struct") as ex:
                        list(ex.map(_one, batch))
            except Exception:
                with _PB_STRUCT_WARM_LOCK:
                    _PB_STRUCT_WARM["running"] = False

        _th.Thread(target=_run, daemon=True, name="pb-struct-warm").start()

    def _kick_pb_struct_hist_warm(self, codes, date):
        """**历史日**「仓位结构」后台预热（守护线程，纯磁盘、零网络）。

        ⚠️ 必须异步：单只中位 0.72s（要解析整档 `_d540` JSON 再截到该日），50 只 ≈55s。
        原先同步跑在 `recompute_pb` 里 ⇒ 前端 20s 投递层上限直接打爆，
        表现为「重跑失败: 后端 recompute_pb 超时 20000ms」，而后端其实还在算。"""
        codes = [str(c).split("_")[0] for c in (codes or []) if c][:_PB_STRUCT_POOL_MAX]
        if not codes:
            return

        def _run():
            try:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=2,
                                        thread_name_prefix="pb-hist") as ex:
                    list(ex.map(lambda c: self._pb_struct_hist(c, date, compute=True), codes))
            except Exception:
                _swallow("gui._run")  # 原裸 pass：计数化（P1-6），行为等价

        _th.Thread(target=_run, daemon=True, name="pb-struct-hist-warm").start()

    def load_structure_batch(self, codes):
        """批量取「仓位结构」（**主线程零计算零网络**）：只回**已热**的，未热的进后台预热。

        契约与 `load_stock_tags_batch` 一致（前端**只缓存非空**、空则稍后重试）——但本接口
        天然会回"部分就绪"，前端按 code 增量填充即可。返回 {"structures": {code: st}, "pending": n}。

        ⚠️ 猎手池可达 5000+ 只，**绝不整池预热**：只预热本次传入的代码，且上限
        `_PB_STRUCT_POOL_MAX`（调用方按"展开的板块"传入，通常几十~几百只）。
        """
        codes = [str(c).split("_")[0] for c in (codes or []) if c]
        if not codes:
            return _clean({"structures": {}, "pending": 0})
        out = {}
        for c in codes:
            s = self._pb_struct_get(c)
            if not s.get("pending"):
                out[c] = s
        n_pending = len(codes) - len(out)
        if n_pending:
            # 只对**尚未命中缓存**的排队，且限流（猎手池可达数千只）。限"未热的"而非"入参前 N 个"：
            # 前端会重试，每轮已热的自然出队 ⇒ 逐轮推进剩下的，不会永远卡在同一批。
            _todo = [c for c in codes if c not in out][:_PB_STRUCT_POOL_MAX]
            self._kick_pb_struct_warm(_todo, force=True)
        return _clean({"structures": out, "pending": n_pending})

    def _warm_ob_m30_disk(self, codes):
        """后台**磁盘**预热 OB 30min 快照（零网络，比在线刷新快 ~2s 内填满）。仅后台线程调用。"""
        try:
            from concurrent.futures import ThreadPoolExecutor
            codes = [str(c).split("_")[0] for c in (codes or [])]
            if not codes:
                return
            with ThreadPoolExecutor(max_workers=1,
                                    thread_name_prefix="ob-m30-disk") as ex:  # CPU 密集
                list(ex.map(lambda c: self._m30_top_snapshot(c, allow_compute=True), codes))
        except Exception:
            _swallow("gui._warm_ob_m30_disk")  # 原裸 pass：计数化（P1-6），行为等价

    def _kick_ob_m30_disk(self, codes):
        """**按需**磁盘预热当前 slot 的 OB 30min 快照（零网络、单飞）。

        为什么必须按需：`refresh_ob_m30`（在线）现在只在交易时段跑；周末/盘后每 30 分钟
        `_min_bars_slot()` 就变一次，若没人重算，`_M30_SNAP_CACHE` 里只有旧 slot 的键 ⇒
        体检表「30min 判定」永远「计算中」（2026-10-18 owner 截图）。这里在 OB 表发现
        当前 slot 未热时补一次**磁盘**计算（`load_minute_asof` 零网络），下一轮 3s 轮询即显示。"""
        codes = [str(c).split("_")[0] for c in (codes or []) if c]
        if not codes:
            return
        with _OB_M30_DISK_LOCK:
            if _OB_M30_DISK_WARM.get("running"):
                return
            _OB_M30_DISK_WARM["running"] = True
            _OB_M30_DISK_WARM["slot"] = _min_bars_slot()

        def _bg():
            try:
                self._warm_ob_m30_disk(codes)
            except Exception:
                _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
            finally:
                with _OB_M30_DISK_LOCK:
                    _OB_M30_DISK_WARM["running"] = False
        _th.Thread(target=_bg, daemon=True, name="ob-m30-disk-warm").start()

    def _kick_ob_m30_online(self, codes):
        """**按需在线**补当前 slot 的 OB 快照（腾讯优先，单飞、按 slot 去重）。

        2026-10-30：磁盘分钟线整体落后一交易日，午休/冷启动时磁盘预热只会把「昨天」写满缓存
        ⇒ 体检表整列「⚠旧」。允许出网的时段（`_m30_online_allowed`）里改成先出网：
        当天 bars 一次拿全，bar_time 立刻回到今天；失败时才由调用方回退磁盘预热。"""
        codes = [str(c).split("_")[0] for c in (codes or []) if c]
        if not codes:
            return
        slot = _min_bars_slot()
        with _OB_M30_ONLINE_LOCK:
            if _OB_M30_ONLINE_WARM.get("running"):
                return
            _OB_M30_ONLINE_WARM["running"] = True
            _OB_M30_ONLINE_WARM["slot"] = slot

        def _bg():
            try:
                self.refresh_ob_m30(codes)
            except Exception:
                _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
            finally:
                # 在线失败/不全 → **磁盘兜底**：否则体检表一直「计算中」，前端 3s 轮询会反复打网络
                # （磁盘算出来的 bar_time 是昨天，界面照实标「⚠旧」，但至少不再挂 pending）。
                try:
                    _slot = _min_bars_slot()
                    with _M30_SNAP_LOCK:
                        _left = [c for c in codes if f"{c}_{_slot}" not in _M30_SNAP_CACHE]
                    if _left:
                        self._warm_ob_m30_disk(_left)
                except Exception:
                    _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
                with _OB_M30_ONLINE_LOCK:
                    _OB_M30_ONLINE_WARM["running"] = False
        _th.Thread(target=_bg, daemon=True, name="ob-m30-online-warm").start()

    def _kick_ob_m30_fill(self, codes):
        """当前 slot 未热时补一次：**能出网就出网，否则磁盘**（2026-10-30）。

        磁盘 30min 实测停在上一交易日（抽查 600362/002176/300054 全部只到 10-29 15:00）
        ⇒ 午休重启后只走磁盘 = 整表「⚠旧」。所以这里先看 `_m30_online_allowed()`：
        允许 → 在线补（`refresh_ob_m30` 自己会写缓存、失败静默）；不允许 → 原磁盘预热。"""
        if _m30_online_allowed():
            self._kick_ob_m30_online(codes)
        else:
            self._kick_ob_m30_disk(codes)

    def refresh_ob_m30(self, codes=None):
        """后台预热当前 30min 时段内的持仓 OB 快照（走 `_fetch_min_bars` ⇒ 腾讯优先）。
        只在**后台线程**调用（会出网）。codes 缺省 = 持仓（qty>0）∪ 自动盘持仓。失败静默。

        2026-10-18：**仅交易时段出网**。周末/盘后调这条链毫无收益，而卡死栈实测
        3 个 worker 同时卡在 tushare 的 `getaddrinfo`（DNS 不受 timeout 管）⇒ 直接返回。
        2026-10-28：**加开 15:30–16:30 补刷窗**（见 `_postclose_finalize_window`）——
        否则 15:30 slot 翻页后，体检表用磁盘（落后一天）的分钟线重算，显示**昨天**的信号。"""
        _postclose = _postclose_finalize_window()
        if not _m30_online_allowed():
            return
        try:
            from concurrent.futures import ThreadPoolExecutor
            if codes is None:
                codes = []
                for fp in (HOLDINGS_MANUAL,):
                    cur = _load_json(fp, {})
                    for code, info in cur.items():
                        if isinstance(info, dict) and not code.startswith("_") and (info.get("qty") or 0):
                            bc = str(code).split("_")[0]
                            if bc and bc not in codes:
                                codes.append(bc)
            codes = [str(c).split("_")[0] for c in (codes or [])]
            if not codes:
                return
            slot = _min_bars_slot()

            _today = datetime.now().strftime("%Y-%m-%d")

            def _one(bc):
                key = f"{bc}_{slot}"
                # 盘后补刷：这个 slot 的快照**已经包含今天 15:00 那根** ⇒ 已是最新，别再出网
                if _postclose:
                    try:
                        with _M30_SNAP_LOCK:
                            _cur = _M30_SNAP_CACHE.get(key) or {}
                        if str(_cur.get("bar_time") or "") >= _today + " 15:00":
                            return
                    except Exception:
                        _swallow("gui._one")  # 原裸 pass：计数化（P1-6），行为等价
                try:
                    df = _fetch_min_bars(bc, "30min")       # 在线→磁盘兜底（后台线程）
                except Exception:
                    df = None
                snap = _build_m30_snapshot(df)
                if not snap:                                # 失败/空 → 不覆盖已热（可能是磁盘档）
                    return
                _m30_snap_put(key, snap)                    # 在线档更新鲜 → 覆盖磁盘预热
            with ThreadPoolExecutor(max_workers=3,
                                    thread_name_prefix="ob-m30") as ex:
                list(ex.map(_one, codes))
        except Exception:
            _swallow("gui.refresh_ob_m30")  # 原裸 pass：计数化（P1-6），行为等价

    def _trend30_trend(self, code):
        """30 分钟趋势判定（2026-10-04 方案）。返回 (trend|None, src)。
        不可用（开关关闭/网络/根数不足）→ (None, src)，调用方回退日线斜率。"""
        if not _TREND30_ENABLED:
            return None, "disabled"
        try:
            from analysis.trend30.adapter import get_trend30
            r = get_trend30(code)
        except Exception as e:
            return None, f"error:{type(e).__name__}"
        if r.get("source") != "30min" or not r.get("trend"):
            return None, str(r.get("source") or "error")
        return r["trend"], "30min"

    def _stock_tags_one(self, code, offline=False, date=None):
        """单只标签（**跨批次缓存**）→ `_stock_tags_compute`。

        2026-10-18：批量缓存按代码集合指纹存 ⇒ 猎手/风向标/建仓表的集合不同，同一只票会
        重复算（每只约 300ms 的 pandas）。这里按 `(6位码, offline, 日期)` 再缓存一层，TTL 120s，
        三个调用方互相复用，显著降低后台 CPU 尖峰（卡顿的直接来源之一）。
        `date`（2026-10-23）：猎手看历史日时必须按**那一天**的日线切片算，键里必须带日期，
        否则今天的标签会被当成历史日的。"""
        _c = str(code).split("_")[0]
        # 键里带**日线缓存指纹**：缓存补了新 bar ⇒ 旧标签作废（2026-10-29 fix，见 _tags_daily_sig）
        _ck = _tags_key(_c, offline, date)
        _now = _time_mod.time()
        with _TAGS_LOCK:
            _hit = _TAGS_ONE_CACHE.get(_ck)
        if _hit and (_now - _hit[0]) < _tags_ttl_now():
            return _hit[1]
        # 2026-12-14：只有 offline=True（批量视图）才查/写落盘表——在线口径含实时语义，
        # 落盘会把瞬时值固化。键含日线指纹，缓存补新 bar 后自然失效，不会读到旧标签。
        _day = datetime.now().strftime("%Y-%m-%d")
        if offline:
            try:
                _dm = _tags_disk_load(_day)
                _de = _dm.get(_tags_disk_key(_ck))
                if isinstance(_de, dict) and isinstance(_de.get("v"), dict):
                    _v = _de["v"]
                    with _TAGS_LOCK:
                        if len(_TAGS_ONE_CACHE) > _TAGS_ONE_MAX:
                            _TAGS_ONE_CACHE.clear()
                        _TAGS_ONE_CACHE[_ck] = (_time_mod.time(), _v)
                    return _v
            except Exception:
                _swallow("gui._stock_tags_one")   # 落盘读失败 → 照常重算
        _res = self._stock_tags_compute(code, offline, date)
        with _TAGS_LOCK:
            if len(_TAGS_ONE_CACHE) > _TAGS_ONE_MAX:
                _TAGS_ONE_CACHE.clear()
            _TAGS_ONE_CACHE[_ck] = (_time_mod.time(), _res)
        if offline:
            try:
                if isinstance(_res, dict):
                    _tags_disk_put(_day, _ck, _res)
            except Exception:
                _swallow("gui._stock_tags_one")   # 落盘写失败不影响标签返回
        return _res

    def _stock_tags_compute(self, code, offline=False, date=None):
        """单只股票技术标签 → `_stock_tags_from_df`。`offline=True`：批量视图用，**零网络**。

        **2026-10-11 性能修复：日线改为「本地缓存优先」，缺才回退 provider。**
        原因（实测）：`facade.daily()` 是 **GM 优先**，而 GM 调用池是 `max_workers=1`
        （`facade._gm_call` 为硬超时**故意**如此）⇒ 逐只 GM 调用**全部串行**，
        6 线程并发形同虚设：150 只 **44.0s**（293ms/只）。
        改读本地日线缓存后 6 线程**真并行**：**150 只 2.0s（13ms/只，22×）**，
        且**趋势仍走 30min**（`t30=None` 不传）⇒ **显示口径完全不变**。
        顺带：本仓已有 `_hunter_build_conformance` 走同样的"读日线缓存"零网络路线。
        """
        import pandas as pd
        # ① 本地缓存优先（`_daily_rows_cache_first` 内部还会用**批量快照**补当日 forming bar，零网络）
        df = None
        _today = datetime.now().strftime("%Y-%m-%d")
        _d = str(date or "")[:10]
        _hist = bool(_d and _d < _today)          # 历史日回看（2026-10-23）
        try:
            _rows = self._daily_rows_cache_first(code)
            if _hist and _rows:
                _rows = [r for r in _rows if str(r.get("date"))[:10] <= _d]
            if _rows and len(_rows) >= 30:
                df = pd.DataFrame(_rows)
        except Exception:
            df = None
        if df is not None:
            # `offline=True`（猎手批量）：当日 bar 已由 `_daily_rows_cache_first` 用**批量快照**补过
            #   （零网络）⇒ 到此为止。**不能**再走下面那段补 bar：它调 `_live_quote_forming`
            #   （逐只网络快照，且同为 GM 优先 ⇒ 又串行化，~1.9s/只），会把刚拿到的提速全还回去。
            # `offline=False`（建仓表/持仓体检，小池且喂决策）：缓存只省了"取日线"，
            #   当日 bar 仍按老逻辑用实时快照补，**行为与此前一致**。
            if not offline and not _hist:
                df = self._append_today_forming_bar(df, code)
            # 历史日：30min 趋势拿不到当天的（那接口只有实时）⇒ 显式转日线斜率，别拿今天的冒充
            return self._stock_tags_from_df(df, code, t30=False if _hist else None)
        # ② 本地无缓存（或过旧被新鲜度闸拦掉）→ 回退网络；这类标的数量少，不拖累批量
        from core.position_builder import fetch_daily_kline
        df = fetch_daily_kline(code)
        if df is None or df.empty or len(df) < 30:
            return {"trend": "flat", "tags": []}
        # P0: ifzq K线主机被 WAF 501 拦截时 fetch_daily_kline 静默回退旧缓存（缺当日 forming bar），
        # 破5/10日线 等标签会用昨日收盘误判（现价已站上均线仍显示破线）。补当日实时 forming bar。
        df = self._append_today_forming_bar(df, code)
        return self._stock_tags_from_df(df, code)

    def _append_today_forming_bar(self, df, code):
        """日线末根不是今天时，用**实时快照**补一根当日 forming bar（可能出网，仅小池/回退路径用）。"""
        import pandas as pd
        try:
            # 仅当实时快照时间戳为今日才补 forming bar：开盘前/快照陈旧时腾讯返回昨收，
            # 补进去会把昨收重复计入 MA5 → cur 看似低于虚高的 MA5，误判"破5日线"（08-28 事故）。
            if str(df["date"].iloc[-1]) != datetime.now().strftime("%Y-%m-%d"):
                live = self._live_quote_forming(code)
                if live and live.get("ts_date") == datetime.now().strftime("%Y-%m-%d"):
                    fb = pd.DataFrame([{"date": datetime.now().strftime("%Y-%m-%d"),
                                        "open": live["open"], "close": live["price"],
                                        "high": live["high"], "low": live["low"],
                                        "volume": live["volume"]}])
                    df = pd.concat([df, fb], ignore_index=True)
        except Exception:
            _swallow("gui._append_today_forming_bar")  # 原裸 pass：计数化（P1-6），行为等价
        return df

    def _stock_tags_from_df(self, df, code, t30=None):
        """由**日线 df** 计算技术标签（纯计算，无取数）。批量标签与持仓体检共用同一口径。

        `t30`（可选，2026-10-09）：调用方传入的 30min 趋势 dict，避免主线程再出网——
          · None（默认）→ 走既有 `_trend30_trend`（建仓表/批量路径，可能出网）；
          · dict 且含 trend → 直接用（OB 命中已预热快照）；
          · False → 显式离线（OB 无 30min 数据），直接回退日线斜率。"""
        import numpy as np
        import pandas as pd
        # 2026-10-11：剔除**尾部**「无成交且无振幅」的占位根（盘前快照造的假当日 bar）。
        # 写入侧已加闸（`_mk_forming_bar`），但**磁盘上已存在的坏 payload 也要能自愈**——
        # 实测 600362 的 payload 里那根假 10-09（close=41.5、vol=0）会把 MA5/cur 污染成
        # 「破5日线」，而真实收盘 42.51 是站上。只剔尾部：中间根可能是停牌/无成交的真实历史。
        while len(df) > 0:
            _last = df.iloc[-1]
            if (float(_last.get("volume") or 0) <= 0
                    and float(_last.get("high") or 0) == float(_last.get("low") or 0)):
                df = df.iloc[:-1]
            else:
                break
        if len(df) < 2:
            return {"trend": "flat", "tags": []}
        closes = df["close"].values
        highs = df["high"].values
        lows = df["low"].values
        volumes = df["volume"].values
        cur = float(closes[-1])
        n = len(closes)

        # 通道方向（2026-10-04：改按 30 分钟趋势判定；不可用时回退日线斜率）
        recent = df.tail(40)
        rc = recent["close"].values
        slope = np.polyfit(np.arange(len(rc)), rc, 1)[0]
        norm = slope / (rc.mean() or 1e-9)
        daily_trend = "up" if norm > 0.0015 else ("down" if norm < -0.0015 else "flat")
        if t30 is False:                       # 显式离线（OB 无 30min 数据）→ 禁止出网
            trend, _trend_src = daily_trend, "daily"
        elif isinstance(t30, dict) and t30.get("trend"):   # OB 已预热快照 → 直接复用（单一口径）
            trend, _trend_src = t30["trend"], "30min"
        else:                                  # 默认路径：建仓表/批量（可能出网）
            trend, _trend_src = self._trend30_trend(code)
            if trend is None:                  # 30min 不可用 → 回退日线（保持旧行为）
                trend, _trend_src = daily_trend, "daily"

        # 精密箱体（365日滑窗+斜率+触及验证+重叠合并）
        boxes = self._detect_boxes(df)
        cur_box = next((b for b in boxes if b.get("rel") == 0), None)
        near_box = boxes[0] if boxes else None

        tags = []
        # 箱体位置 + 突破/跌破
        if cur_box:
            lo, hi = cur_box["low"], cur_box["high"]
            if hi > lo:
                pos = (cur - lo) / (hi - lo)
                if pos > 0.85:
                    tags.append({"label": "箱体上沿", "color": "up"})
                elif pos < 0.15:
                    tags.append({"label": "箱体下沿", "color": "down"})
                else:
                    tags.append({"label": "箱体内部", "color": "neutral"})
                if cur > hi:
                    pct = (cur - hi) / hi * 100
                    if pct <= 8:
                        tags.append({"label": "向上突破", "color": "up"})
                    else:
                        # 高于箱体上沿 >8% → 已完全脱离箱体（区别于刚突破的"向上突破"）
                        tags.append({"label": "完全突破", "color": "up"})
                elif cur < lo:
                    tags.append({"label": "跌破下沿", "color": "down"})
        elif near_box and cur > near_box["high"]:
            pct = (cur - near_box["high"]) / near_box["high"] * 100
            if pct <= 8:
                tags.append({"label": "向上突破", "color": "up"})
            else:
                tags.append({"label": "完全突破", "color": "up"})

        # 筑底/筑顶（近20日横盘）
        win = closes[-20:]
        win_vol = volumes[-20:]
        vol_shrink = win_vol.mean() < (volumes[-60:-20].mean() or 1e9) * 0.8 if len(volumes) >= 60 else False
        price_flat = (max(win) - min(win)) / (win.mean() or 1e-9) < 0.10
        if price_flat and trend == "flat":
            if cur_box and cur < (cur_box["low"] + cur_box["high"]) / 2:
                tags.append({"label": "筑底" if vol_shrink else "筑底中", "color": "neutral"})
            elif cur_box and cur > (cur_box["low"] + cur_box["high"]) / 2:
                tags.append({"label": "筑顶", "color": "warn"})

        # 背离（**日线**口径，2026-10-17 重写）
        #
        # ⚠️ 这里原先是 `analysis/divergence.py` 的**一份手抄副本**（只比"最后两个局部高点"），
        #    漏掉了主模块早已补上的三道闸，实测把 owner 坑了：
        #      ① **没有新鲜度** ⇒ 13 个交易日前的顶背离一直挂在标签上
        #         （002536 飞龙股份：09-21 的高点，10-16 已从 56.8 跌到 40.6，标签还在报顶背离）；
        #      ② **没有摆动门槛** ⇒ 同一段筑顶里的两个小峰被当成"两个顶"
        #         （300475 案例：两谷仅隔 5 根、中间只反弹 2.26%）；
        #      ③ **没有价格超出量** ⇒ 高出 0.1% 就算新高（002202 案例）。
        #    ⇒ 改为**直接调用** `analysis.divergence.detect_daily_divergence`
        #      （内部 = detect_divergence_events：DIF 分区 + PRICE_EXCESS 0.3% +
        #       SWING_MULT_TOP 4.0 摆动深度 + DAILY_ALERT_MAX_AGE_BARS=4 新鲜度）。
        #    模块 docstring 已声明「日线单次 MACD 背离本身未验证」⇒ 标签只是参考，不是信号。
        try:
            from analysis.divergence import detect_daily_divergence as _det_daily
            _dv = _det_daily(df) or {}
        except Exception:
            _dv = {}
        # 标签**必须带周期**（owner 2026-10-17：否则看不出是日线还是 30 分钟，而右边
        # 「30min判定」用的是 30 分钟口径 —— 两列不一致时根本无从对账）。
        if _dv.get("type") == "顶背离":
            tags.append({"label": "日线顶背离", "color": "warn",
                         "title": "日线 MACD 顶背离（近 60 个交易日高低点）· 确认于 %s 根前（%s）"
                                  % (_dv.get("bars_ago"), _dv.get("time", ""))})
        elif _dv.get("type") == "底背离":
            tags.append({"label": "日线底背离", "color": "neutral",
                         "title": "日线 MACD 底背离（近 60 个交易日高低点）· 确认于 %s 根前（%s）"
                                  % (_dv.get("bars_ago"), _dv.get("time", ""))})

        # RSI — Wilder 平滑（2026-09-21 统一口径）
        from analysis.indicators import wilder_rsi as _wilder_rsi2
        rsi = _wilder_rsi2(pd.Series(closes), 14).values

        # 超买/超卖
        cur_rsi = rsi[-1] if not np.isnan(rsi[-1]) else 50
        if cur_rsi > 70:
            tags.append({"label": "超买", "color": "warn"})
        elif cur_rsi < 30:
            tags.append({"label": "超卖", "color": "neutral"})

        # 破5日线/破10日线（现价处于均线下方）
        # 2026-10-13：标签带上**实测数字**（`cur`/`ma`，均为**日线**口径）。
        #   owner 第 3 次拿 30 分钟图的 MA5 来对账（600362：图上 30min MA5=40.94「站上」，
        #   而日线 5 日线=41.712「在下方」——两个数根本不是一个东西）。悬停即见数字，
        #   不必再问；这也是本仓第 3 次因这一列产生"系统报错了"的误判。
        _ma5_s = pd.Series(closes).rolling(5).mean()
        _ma10_s = pd.Series(closes).rolling(10).mean()
        if not np.isnan(_ma5_s.iloc[-1]) and cur < _ma5_s.iloc[-1]:
            tags.append({"label": "破5日线", "color": "down",
                         "cur": round(cur, 3), "ma": round(float(_ma5_s.iloc[-1]), 3)})
        if not np.isnan(_ma10_s.iloc[-1]) and cur < _ma10_s.iloc[-1]:
            tags.append({"label": "破10日线", "color": "down",
                         "cur": round(cur, 3), "ma": round(float(_ma10_s.iloc[-1]), 3)})

        # 通道标签（放最前）
        trend_label = {"up": {"label": "上行", "color": "up"},
                       "down": {"label": "下行", "color": "down"},
                       "flat": {"label": "震荡", "color": "neutral"}}[trend]
        tags.insert(0, trend_label)

        # 均线粘合（2026-10-23 owner）：MA5/10/20/30/60 的相对离散度 ≤3%。
        # ⚠️ **描述性标签，不参与任何打分/排序** —— 先做的实验（666,205 股票·日 / 1932 只 /
        #    700 天）显示它描述的是"低波动蓄势"，没有正向 alpha：
        #      spread≤3% 的 T+5 超额 −0.07%(t=−2.75)，越紧越差（≤1.5% 时 −0.22%, t=−3.62），
        #      未来 5 日振幅 7.1% vs 非粘合 10.9%；分年符号还翻转（2023 +0.12 / 2026 −0.11）。
        #    见 doc/research/2026-10-23_均线粘合_前向收益实验.md。
        try:
            from core.ma_reclaim import convergence_state as _conv_state
            _cv = _conv_state(closes) if n >= 60 else None
            if _cv and _cv.get("conv"):
                # 两种口径：五线(5/10/20/30/60)≤3% 或 短线(5/10/20)≤2%（2026-10-23 补短口径，
                # 股民说的"粘合"多半指短三条；实测两者都无正向 alpha，只是描述）
                tags.insert(1, {"label": "均线粘合", "color": "neutral",
                                "title": "%s粘合：五线(5/10/20/30/60) 离散 %.1f%%（≤3%%）· "
                                         "短线(5/10/20) %.1f%%（≤2%%）· 低波动蓄势；"
                                         "实测无正向 alpha（五线≤3%% 时 T+5 超额 −0.07%%），仅描述"
                                         % (_cv.get("why") or "均线", _cv["spread"],
                                            _cv.get("spread_short") or 0.0)})
        except Exception:
            _swallow("gui._stock_tags_from_df")  # 原裸 pass：计数化（P1-6），行为等价

        box_pos = None
        if cur_box and cur_box["high"] > cur_box["low"]:
            box_pos = round((cur - cur_box["low"]) / (cur_box["high"] - cur_box["low"]), 2)
        # 2026-10-23 owner：四张表把「理由/依据」列换成**偏离 365 日线**
        # =（现价 − MA365）/ MA365 × 100。不足 365 根 → None（前端显示 —，不猜）。
        dev365 = None
        try:
            if n >= 365:
                _m365 = float(np.mean(closes[-365:]))
                if _m365 > 0:
                    dev365 = round((cur - _m365) / _m365 * 100, 2)
        except Exception:
            dev365 = None
        # 5 日乖离度 =（现价 − MA5）/ MA5 × 100（2026-10-28 owner：各板块加一列）。
        # ⚠️ **描述列，不是买卖信号**。实测前复权 235 万股票·日 / 5,529 只
        #    （tmp/bias5_study.py → doc/research/2026-10-28_5日乖离度_次日调整概率实验.md）：
        #    乖离升高放大的是**次日振幅**（bias5 0~3% 时 3.61% → 8~15% 时 7.89% → ≥15% 时 10.80%），
        #    「跌>1%」31.8%→43.6% 与「涨>1%」28.0%→41.9% **同步升** ⇒ 是波动不是方向；
        #    ≥+15% 档「涨>1%」反超（48.8% vs 43.8%），次日收益 +1.45%（超额 +1.56%/t≈9，两段同号）。
        #    「次日下跌概率」峰值只在 +4~+6%（≈53% vs 基线 50%），高 3pp，扣成本无价值。
        bias5 = None
        try:
            if n >= 5:
                _m5 = float(_ma5_s.iloc[-1])
                if not np.isnan(_m5) and _m5 > 0:
                    bias5 = round((cur - _m5) / _m5 * 100, 2)
        except Exception:
            bias5 = None
        # 近 30 日上涨次数占比（2026-10-30 owner：五张表加一列）。
        # = 最近 30 个日收益里 >0 的天数 / 30 × 100。**描述列**：衡量"这一个月涨的天数多不多"
        # （持续性/胜率口径），不是涨幅——大涨两天 + 阴跌 28 天 也可能是 7%。
        # 不足 31 根（要 30 个收益）→ None，绝不拿不足的窗口糊一个数。
        up30 = None
        try:
            if n >= 31:
                _c30 = closes[-31:]
                _r30 = _c30[1:] / _c30[:-1] - 1.0
                if len(_r30) == 30:
                    up30 = round(float((_r30 > 0).mean() * 100.0), 1)
        except Exception:
            up30 = None
        # **5 个交易日前的同口径比值**（2026-10-30 owner：这一列要能看出在升还是在降）。
        # 窗口同样取 30 个收益，只是整体往前挪 5 根：closes[-36:-5]。
        # 前端用 (up30 − up30_prev) 判方向；不足 36 根 → None（不画箭头，绝不猜）。
        up30_prev = None
        try:
            if n >= 36:
                _cp = closes[-36:-5]
                _rp = _cp[1:] / _cp[:-1] - 1.0
                if len(_rp) == 30:
                    up30_prev = round(float((_rp > 0).mean() * 100.0), 1)
        except Exception:
            up30_prev = None
        # 近 5 日涨幅（2026-12-02 owner：「建仓信号扫描增加一列近5日涨幅」）
        # = 现价 / 5 个交易日前收盘 − 1，**描述列**；不足 6 根 → None（显示 —，不猜）。
        chg5 = None
        try:
            if n >= 6:
                _c5 = float(closes[-6])
                if _c5 > 0:
                    chg5 = round((cur / _c5 - 1.0) * 100.0, 2)
        except Exception:
            chg5 = None
        return {"trend": trend, "box_pos": box_pos, "price": round(cur, 3),
                "dev365": dev365, "bias5": bias5, "up30": up30, "up30_prev": up30_prev,
                "chg5": chg5, "trend_src": _trend_src, "tags": tags[:7]}

    @staticmethod
    def _tags_partial(codes, offline, date=None):
        """从**逐只**缓存里捞已经算好的标签（`_TAGS_ONE_CACHE`，TTL 同 `_tags_ttl_now`）。

        批量路径的 `_TAGS_CACHE` 是整批算完才落盘的，而 `_stock_tags_one` 每算完一只就写
        逐只缓存 ⇒ 用这个做**增量交付**：前端每 3s 来问一次，能拿几只拿几只。
        """
        now = _time_mod.time()
        try:
            ttl = _tags_ttl_now()
        except Exception:
            ttl = 120.0
        out = {}
        _d = str(date or "")[:10]
        today = datetime.now().strftime("%Y-%m-%d")
        # **当日兜底**（2026-10-28，owner：各表"计算中"太久）：同一天的标签，不管哪条链路
        # 先用 (offline, date) 的哪种组合算完，都可以先拿来显示。原来只认**完全相同**的键，
        # 而 `prewarm_stock_tags`/`refresh_pb` 用 (False, None)、猎手用 (True, 今天)、
        # 异常监控池用 (True, 今天) —— 互不可见 ⇒ 增量交付形同虚设，界面一直"⏳"。
        # 只对"今天/未指定日期"兜底；历史日的标签绝不跨日借用。
        _same_day = (not _d) or (_d >= today)
        idx = None
        _need = []
        with _TAGS_LOCK:
            for c in codes or []:
                base = str(c).split("_")[0]
                _k = _tags_key(base, offline, _d)
                hit = _TAGS_ONE_CACHE.get(_k)
                if hit and (now - hit[0]) < ttl and isinstance(hit[1], dict):
                    out[c] = hit[1]
                elif _same_day:
                    _need.append((c, base, _k))
            # 2026-12-17：只有精确键没命中时才扫描全店建兜底索引（原实现每拍都遍历 6000 条）
            if _need:
                idx = {}
                for _k0, _h in _TAGS_ONE_CACHE.items():
                    # 防御：只认新形状的 4 元组键（旧键/测试里手工塞的 3 元组一律跳过，
                    # 别为一条过期缓存把整张表打成异常）
                    if not (isinstance(_k0, tuple) and len(_k0) == 4):
                        continue
                    _cb, _ob, _db, _dsig = _k0
                    if _db and _db < today:
                        continue
                    if not (now - _h[0] < ttl and isinstance(_h[1], dict)):
                        continue
                    _prev = idx.get(_cb)
                    # 优先同 offline 口径（是否含当日 forming bar 的唯一差别）
                    if _prev is None or (_ob == bool(offline) and _prev[0] != bool(offline)):
                        idx[_cb] = (_ob, _h[1], _dsig)
                for c, base, _k in _need:
                    # 兜底**也要看日线指纹**：缓存补了新 bar 之后，别的口径算出的旧标签
                    # 同样不许再借（2026-10-29：否则 sig 只挡住"精确命中"，兜底那条路照样
                    # 把"破5日线"喂给 688102）。
                    if base in idx and idx[base][2] == _k[3]:
                        out[c] = idx[base][1]
        # 幂等清洗：老缓存里可能已累积重复的 PE/PB 标签（2026-11-29 修复前的历史脏数据），
        # 读侧统一去重（按 label），前端就不再出现"PE 35.7 ×10 连排"。
        for _c, _t in out.items():
            if isinstance(_t, dict) and isinstance(_t.get("tags"), list):
                _seen, _keep = set(), []
                for _tg in _t["tags"]:
                    _lb = str((_tg or {}).get("label") or "")
                    if _lb in _seen:
                        continue
                    _seen.add(_lb)
                    _keep.append(_tg)
                _t["tags"] = _keep
        return out

    def load_stock_tags_batch(self, codes, offline=False, date=None, include_streak=True):
        """批量拉技术标签（并发，ThreadPoolExecutor），带 TTL 缓存 + 后台异步重算。
        返回 {code: {trend, box_pos, tags}}。GUI 每 10s 轮询 refresh_pb 时走缓存即时返回，
        避免 7-12s 的批量计算（pandas + 网络）阻塞 pywebview 主线程冻结界面。"""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        global _TAGS_RUNNING
        codes = [str(c) for c in (codes or []) if c]
        if not codes:
            return _clean({"tags": {}})
        today = datetime.now().strftime("%Y-%m-%d")
        now = _time_mod.time()
        # P0 修复(2026-09-01): 缓存 key 加 codes 指纹——此前只按日期键 → 突破扫描 17 批/不同板块
        # 全部命中第 1 批缓存，只扫前 80 只且互相污染标签。改为 (today, codes指纹) 隔离各批次。
        import hashlib
        _codes_fp = hashlib.md5(",".join(sorted(set(codes))).encode()).hexdigest()[:12]
        _dkey = str(date or "")[:10]
        _cache_key = f"{today}:{_dkey}:{_codes_fp}"

        def _compute():
            result = {}
            # ⚠️ 并发度 40 → 6（2026-10-10）。这是 GUI「卡死」的**主因**，实测证据：
            #   一次卡死现场抓 6 份线程栈（t_io/logs/gui_thread_dumps.log），里面
            #   25~38 个线程常驻在 pandas，且 160/162 个来自 `futures._worker`——
            #   业务帧高度集中在本批算上：`_stock_tags_from_df` 121、`_stock_tags_one` 120、
            #   `adapter.get_trend30` 119、`evaluate_bars` 101。
            #   为什么线程数会引发"卡死"而不是"慢"：pywebview 的 `js_bridge_call` 是**在 UI 线程上**
            #   执行 `Thread(target=_call).start()` 的（edgechromium.py:251 → util.py:336），
            #   而 `Thread.start()` 会**阻塞到新 OS 线程真正被调度**（threading.py:969 `_started.wait()`）。
            #   环境里有 100+ 线程时这个等待变长 ⇒ UI 线程跑不了 `ExecuteScriptAsync` 回调 ⇒
            #   那些 `semaphore.acquire()`（无超时，edgechromium.py:160）的线程永不退出 ⇒ 线程更多
            #   ⇒ **自我强化的死亡螺旋**。
            #   为什么降到 6 几乎不损吞吐：这些线程大部分时间在等 facade 那个**单 worker 的 GM 池**
            #   （栈里可见 `facade.py:_gm_call`），40 并发换不到并行度，只换来 40 倍线程压力。
            #   代价：标签批算整体变慢，首次进建仓表/破位表时标签"稍后才自填"（前端本就轮询补齐）。
            def _tags_one_yield(c):
                """单只标签 + **让一次 GIL**（2026-10-22）。

                纯 pandas 活（30min 状态机 ~0.3s/只）；3 个线程连着跑时，pywebview 的 UI 线程
                连 `Thread.start()`（每个 js_api 调用都要新起线程并等它被调度）都可能被饿到
                ⇒ 界面上"点什么都没反应"、后端 CPU 却只有 1 核。每只之间睡 5ms 基本无感
                （单只 0.3s 量级），但能把 GIL 稳定让出去。
                """
                try:
                    with _BG_PANDAS_SEM:                 # 与仓位结构预热**共用**这 2 个名额
                        # 同日跨口径复用（2026-10-28，owner：切 tab 变慢）：同一只票今天已经用
                        # 别的 (offline, date) 组合算过了就别再算一遍。原来 prewarm（False,None）
                        # 算完 120 只后，猎手（True,今天）还要把同一批**完整重算**一遍 ——
                        # 纯重复 CPU，而 pywebview 的 js_bridge_call 是在 UI 线程上起线程的，
                        # 后台越忙、切 tab 越迟钝。口径差异只是"含不含当日 forming bar"，
                        # 当日展示可以接受（与 `_tags_partial` 的同日兜底同一规则）。
                        _re = self._tags_partial([c], offline, date)
                        if _re.get(c):
                            return _re[c]
                        return self._stock_tags_one(c, offline, date)
                finally:
                    _time_mod.sleep(0.005)

            # ① 30min bars **8 路并发取回来**（纯网络 I/O，不占 pandas 名额）。
            #    不拆的话，每只 190ms 的取数会占满 `_BG_PANDAS_SEM` 的 2 个名额
            #    ⇒ 50 只的板块 30~40s 才出标签（owner 2026-10-23 报「技术标签太慢」）。
            # ② **按块流水**（2026-10-28，owner：各表"计算中"太久）：原来"先预取全部 50 只
            #    （冷连接 ≈10s）→ 再逐只算（≈10s）"，**第一只标签也要等 10 秒**；前端虽然每
            #    3s 轮询 `_tags_partial`，但那时一只都还没算出来。改成 12 只一块：预取→算→
            #    预取→算…，第一块出结果约 2s，整页总耗时不变甚至更短（网络与计算重叠）。
            _CHUNK = 12
            try:
                from analysis.trend30.adapter import prefetch_30min as _pf30
            except Exception:
                _pf30 = None
            with ThreadPoolExecutor(max_workers=2,
                                    thread_name_prefix="tags") as ex:   # 6→3（2026-10-21）→2（2026-11-24：纯 GIL 活，让 UI）
                for _i in range(0, len(codes), _CHUNK):
                    part = codes[_i:_i + _CHUNK]
                    if _pf30 is not None:
                        try:
                            _pf30(part, workers=8)
                        except Exception:
                            _swallow("gui._tags_one_yield")  # 原裸 pass：计数化（P1-6），行为等价
                    futures = {ex.submit(_tags_one_yield, c): c for c in part}
                    for fut in as_completed(futures, timeout=90):
                        code = futures[fut]
                        try:
                            result[code] = fut.result()
                        except Exception:
                            result[code] = {"trend": "flat", "tags": []}
            # 标签算完，再排结构层（它要出网，别在标签期间抢那 2 个 pandas 名额）
            try:
                self._kick_pb_struct_warm(codes)
            except Exception:
                _swallow("gui._compute")  # 原裸 pass：计数化（P1-6），行为等价
            # 2026-11-28 owner：「个股技术标签里给出最新 PE 与 PB」
            # 走 QuoteBus 批量取（共享档 60s 内复用，不逐只出网）；PE=市盈率(TTM)、PB=市净率。
            try:
                from core.market_data import quote_bus as _qb
                _qs = _qb.get_quotes([str(c) for c in codes], 60.0) or {}
                for _c, _t in result.items():
                    if not isinstance(_t, dict):
                        continue
                    _q = _qs.get(str(_c)) or {}
                    try:
                        _pe = float(_q.get("pe") or 0)
                        _pb = float(_q.get("pb") or 0)
                    except Exception:
                        _pe = _pb = 0.0
                    # ⚠ 幂等：先把旧的 PE/PB 标签剔除再追加。否则每轮重算都往**同一份缓存**
                    #   里插一次 ⇒ 技术标签列重复十几遍（2026-11-29 owner 截图实报）。
                    _tags = _t.setdefault("tags", [])
                    _tags = [t for t in _tags
                             if str(t.get("label") or "")[:3] not in ("PE ", "PB ")]
                    _t["tags"] = _tags
                    if _pe > 0:
                        _tags.insert(1 if _tags else 0,
                                     {"label": f"PE {_pe:.1f}", "color": "neutral",
                                      "title": "市盈率(TTM) · 腾讯实时快照"})
                    elif _pe < 0:
                        _tags.append({"label": "PE 亏损", "color": "neutral",
                                      "title": "市盈率为负（亏损）· 腾讯实时快照"})
                    if 0 < _pb < 9999:
                        _tags.append({"label": f"PB {_pb:.2f}", "color": "neutral",
                                      "title": "市净率 · 腾讯实时快照"})
                    _t["pe"] = _pe if _pe else None
                    _t["pb"] = _pb if _pb else None
            except Exception:
                _swallow("gui._compute.valuation")
            return result

        def _cache_store(tags):
            with _TAGS_LOCK:
                if len(_TAGS_CACHE) > 60:  # 防指纹 key 无限增长：超阈值清空（重算成本可接受）
                    _TAGS_CACHE.clear()
                _TAGS_CACHE[_cache_key] = {"ts": _time_mod.time(), "tags": tags}

        def _spawn_bg():
            """后台重算一次（**按键单飞**：同一批只算一次，不同批互不阻塞）。

            2026-10-28（owner：各表"计算中"太久）：原来是一个**全局布尔**，于是
            `prewarm_stock_tags`（offline=False, date=None）一跑，猎手那张
            （offline=True, date=今天）的请求就被**整个吞掉**；等预热跑完（实测 30s+），
            猎手还得从零再算一遍自己的 50 只 ⇒ 一屏"⏳ 技术标签"能挂一分钟以上。
            现在按 `_cache_key` 单飞：不同 (代码集, offline, date) 各自算、互不吞请求。
            并发压力仍由 `_BG_PANDAS_SEM`（2 个 pandas 名额）兜底，不会被这个改动放大。
            """
            global _TAGS_RUNNING
            if _cache_key in _TAGS_RUNNING:
                return
            _TAGS_RUNNING.add(_cache_key)

            def _bg():
                global _TAGS_RUNNING
                try:
                    _cache_store(_compute())
                except Exception:
                    _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
                finally:
                    _TAGS_RUNNING.discard(_cache_key)
            threading.Thread(target=_bg, daemon=True).start()

        # 2026-10-17 owner：「选股猎手加上一列 30min MA5，与 30 分钟风险体验同源」
        # ⇒ 随标签批算一起下发**仓位结构层**（`_pb_struct_get` 读缓存，主线程零计算零网络）。
        #   同源 = 与持仓 30min 体检 / 风向标**同一个函数、同一份缓存**（`position_structure`）。
        #   未热就**排队后台算**（`_kick_pb_struct_warm`），本批先回 pending，前端轮询补齐。
        _struct = {}
        _struct_pending = False
        try:
            for c in codes:
                _struct[str(c)] = self._pb_struct_get(c)
            _struct_pending = any((v or {}).get("pending") for v in _struct.values())
        except Exception:
            _struct = {}

        def _maybe_kick_struct():
            """⚠️ 2026-10-23：标签批在跑时**先不排**结构层预热。两者共用 `_BG_PANDAS_SEM` 的
            2 个名额，而结构层每只都要出网取 5min/30min（且是在**持有名额**的情况下等网络）
            ⇒ 实测把 50 只板块的标签从 7.5s 拖到 19.5s。
            ⚠️ 必须在 `_spawn_bg()` **之后**调用：`_TAGS_RUNNING` 是 `_spawn_bg` 里置的，
            先置后判才有效（先前放在算 `_struct` 那一坨里 ⇒ 首帧永远是 False ⇒ 照排）。
            """
            if _struct_pending and not _TAGS_RUNNING:
                try:
                    self._kick_pb_struct_warm(codes)
                except Exception:
                    _swallow("gui._maybe_kick_struct")  # 原裸 pass：计数化（P1-6），行为等价

        def _with_struct(payload):
            # 结构层走**独立键** `struct`：若塞进 tags 条目里，前端「标签是否取齐」的判据
            # （`tagsMap[code]` 是否存在）会把"只有结构、没有标签"误判成取齐。
            out = dict(payload or {})
            # 2026-11-11：站上5日线天数**独立键**下发（猎手行用；按可见 code ≤50，mtime 缓存）。
            # 不塞进 tags 条目：前端「标签是否取齐」按 `tagsMap[code]` 存在判，塞进去会把
            # 「只有天数、标签还没算」误判成取齐（与 struct 同理）。
            if include_streak:
                try:
                    # 2026-12-15：每只只调一次 `_ma5_streak_info`（返回 4 元组）再拆四张表。
                    # 原实现 4 个方法各调一次 ⇒ 同一只票每拍 4 次 `os.stat` + 4 次 key 计算
                    # （实测 50 只 0.5s 的 80% 都在这里）。语义完全一致。
                    _s_map, _p_map, _b_map, _pb_map = {}, {}, {}, {}
                    _info = self._ma5_streak_info
                    for c in codes:
                        _sc = str(c)
                        _iv = _info(c, date)
                        if _iv is None:
                            _s_map[_sc] = _p_map[_sc] = _b_map[_sc] = _pb_map[_sc] = None
                        else:
                            _s_map[_sc], _p_map[_sc], _b_map[_sc], _pb_map[_sc] = _iv
                    out["ma5_streak"] = _s_map
                    out["ma5_streak_prev"] = _p_map
                    out["ma5_streak_prev_break"] = _pb_map
                    out["ma5_streak_break"] = _b_map
                except Exception:
                    _swallow("gui._with_struct")  # 原裸 pass：计数化（P1-6），行为等价
            out["struct"] = {str(c): (_struct.get(str(c)) or {"pending": True}) for c in codes}
            # 幂等清洗（2026-11-29）：整批缓存里可能累积了重复的 PE/PB 标签，出参前按 label 去重
            try:
                _tm = out.get("tags") or {}
                for _c, _t in _tm.items():
                    if isinstance(_t, dict) and isinstance(_t.get("tags"), list):
                        _seen, _keep = set(), []
                        for _tg in _t["tags"]:
                            _lb = str((_tg or {}).get("label") or "")
                            if _lb in _seen:
                                continue
                            _seen.add(_lb)
                            _keep.append(_tg)
                        _t["tags"] = _keep
            except Exception:
                pass
            return _clean(out)

        with _TAGS_LOCK:
            cached = _TAGS_CACHE.get(_cache_key)
            if cached and (now - cached["ts"]) < _tags_ttl_now():
                _maybe_kick_struct()
                return _with_struct({"tags": cached["tags"]})
            if cached:
                # 缓存过期 → 后台重算，先返回旧值，界面不阻塞
                _spawn_bg()
                _maybe_kick_struct()
                return _with_struct({"tags": cached["tags"]})
        # 冷启动（无缓存）：2026-10-04 改为后台算 + 立即返回空，不再同步阻塞。
        # 原实现首次进建仓表/破位表会同步跑 40 线程 pandas+网络（实测 23~35s），把 pywebview
        # 主线程冻住。代价：标签首次先空着，前端 10s 轮询，约 20s 后自填。调用方均 `.get(code, {})`
        # 守卫，空 map 安全。
        _spawn_bg()
        _maybe_kick_struct()
        # 冷启动时标签还没算出来，但**结构**是独立缓存 —— 能拿到就先给，前端可先显示 MA5。
        # ⚠️ 2026-10-23：批量缓存是「整批算完才落」，而逐只结果早就在 `_TAGS_ONE_CACHE` 里了
        #   ⇒ 这里先回**已算好的那部分**（增量交付）。否则 50 只的板块要等最慢那只（30~40s）
        #   才一次性出现，owner 报「技术标签更新实在太慢」就是它。
        return _with_struct({"tags": self._tags_partial(codes, offline, date)})

    # ---------- 突破箱体股票聚合 ----------
    # 当日有效突破参数（2026-09-29 owner 口径：昨收 ≤ 上沿 < 今价）
    # 2026-10-25 收紧（依据 doc/research/2026-10-23_箱体突破_第二轮_回踩与站稳.md §3）：
    #   · 幅度 3~5% 档 T+5 超额 −0.65%，0.3~1% 档只有 −0.15% ⇒ 上限 8% → 3%
    #   · 当日涨幅 >7% 档 −0.58%（最差）⇒ 显式剔除
    #   · 量比 >2.5 档 −0.47%、缩量档 +0.05%（唯一不亏）⇒ 不打"放量确认"，改成缩量加分
    _BK_MIN_PCT = 0.3
    _BK_MAX_PCT = 3.0
    _BK_MAX_CHG = 0.07
    _BK_MIN_BARS = 30      # _detect_boxes 在 <30 根时静默返回 []，必须显式挡在前面
    # 2026-11-28 owner：「经过长时间震荡突破后才真正有价值」⇒ 长箱体双闸：
    # 箱体跨度 ≥60 自然日 + 近 60 日在箱内占据 ≥20 个交易日
    _BK_MIN_CONS_BARS = 20
    _BK_MIN_BOX_DAYS = 60
    _BK_SCAN_BARS = 200    # 取数窗口：_detect_boxes 只用 tail(150)，200 根足够且能开大 batch
    # 2026-10-08：900 → 200。900 只×200 根 ≈ 18 万行，GM SDK 里 pandas 由 list-of-dicts 拼表 +
    # 逐码 groupby 会**长时间持 GIL**，实测把 pywebview 主线程饿死（freeze 看门狗抓到主线程卡在
    # evaluate_js、后台 `_scan_breakout→daily_many`）。降到 200 每次只 ~4 万行、GIL 持有缩 ~4.5×，
    # 批间再显式让出，界面不再冻（代价：GM 调用次数变多、整轮慢一些，但在后台线程）。
    _BK_BATCH = 200
    # 批量取数整批空时的等待（疑 GM 冷却窗/瞬时不可达）；覆盖为 0 可让测试不真等。
    # 2026-10-29：62 → **8**。实测今天 15:2x 一次扫描里 GM 连续 13 批全部 25s 超时
    # ⇒ "等满 62 秒再重试"只会在已经卡死的路径上再白等一分钟（`core.scanners` 现在
    # 一批拿不到就直接切本地缓存，不再逐批空等）。
    _GM_BATCH_RETRY_WAIT = 8

    def _breakout_pool_codes(self):
        """扫描池 = watchlist_concept.json 的**全部** 6 位码。

        2026-09-29 改：去掉 `_concepts(i).strip()` 过滤。原过滤把 5041 只砍到 **1258 只**
        （多数条目没有概念字段），与 owner「扫该文件里出现的所有股票」的要求不符。
        """
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
        return [c for c, i in jy.items() if isinstance(i, dict) and c.isdigit()]

    _BK_CACHE_DIR = BASE / "t_io" / "cache" / "daily_kline"
    _TDX_FP = BASE / "t_io" / "tdx" / "tdx_daily.parquet"
    # `last` = code → 该 row group 的**最大日期**（parquet 元数据自带），供 `_tdx_last` 查表
    _TDX_IDX = {"mtime": None, "map": {}, "pf": None, "last": {}}

    def _tdx_index(self):
        """通达信 parquet 的 code → row_group 索引（按 row group 的 code 统计建，只读元数据）。"""
        try:
            mt = self._TDX_FP.stat().st_mtime
        except OSError:
            return None
        if self._TDX_IDX["mtime"] == mt and self._TDX_IDX["map"]:
            return self._TDX_IDX["pf"]
        try:
            import pyarrow.parquet as pq
            pf = pq.ParquetFile(str(self._TDX_FP))
            md = pf.metadata          # ⚠️ 必须取一次；每次 `pf.metadata` 都会重新解析元数据（9506 组会卡死）
            # date 列**按名字定位**，不写死 1 —— 列顺序变了不能静默取到别的列
            try:
                _dcol = [md.schema.column(i).name for i in range(md.num_columns)].index("date")
            except Exception:
                _dcol = None
            idx, idx_last = {}, {}
            for rg in range(md.num_row_groups):
                st = md.row_group(rg).column(0).statistics
                if st is None or st.min is None:
                    continue
                lo, hi = str(st.min), str(st.max)
                if lo == hi:
                    idx[lo] = rg
                    # 2026-10-26：顺手记下该组的**最大日期**（同一份元数据里就有），
                    # 供 `_tdx_last` 查表 —— 不再为"末根是哪天"去 read_row_group。
                    if _dcol is not None:
                        sd = md.row_group(rg).column(_dcol).statistics
                        if sd is not None and sd.max is not None:
                            idx_last[lo] = str(sd.max)[:10]
            self._TDX_IDX.update({"mtime": mt, "map": idx, "pf": pf, "last": idx_last})
            return pf
        except Exception:
            return None

    def _tdx_df(self, code, days=200):
        """从通达信 parquet 取单只日线（不复权，成交量=股）。表结构与 daily_kline 缓存同形。"""
        pf = self._tdx_index()
        if pf is None:
            return None
        rg = self._TDX_IDX["map"].get(str(code))
        if rg is None:
            return None
        try:
            t = pf.read_row_group(rg, columns=["date", "open", "high", "low", "close", "volume"])
            df = t.to_pandas()
            if df.empty:
                return None
            df = df.tail(days).reset_index(drop=True)
            df["date"] = df["date"].astype(str)
            return df
        except Exception:
            return None

    def _bk_daily_many(self, chunk, budget_s=25):
        """带硬超时的 daily_many（2026-10-25）。

        GM 未连接时 facade 会「报错 → 冷却 60s → 逐只走腾讯兜底」，一批 200 只要好几分钟，
        整轮扫描看着就是卡死。这里给单批一个预算，超时直接放弃 GM（后续批走本地缓存）。
        """
        from core.market_data.facade import get_provider
        box = {}

        def _run():
            try:
                box["v"] = get_provider().daily_many(chunk, days=self._BK_SCAN_BARS)
            except Exception as e:
                box["e"] = e

        th = threading.Thread(target=_run, daemon=True, name="bk-daily-many")
        th.start()
        th.join(budget_s)
        if th.is_alive():
            print(f"[WARN] breakout daily_many 超时({budget_s}s, {len(chunk)}只) ⇒ 放弃 GM，改用本地缓存",
                  flush=True)
            return {}
        if "e" in box:
            print(f"[WARN] breakout daily_many 失败({len(chunk)}只): "
                  f"{type(box['e']).__name__}: {str(box['e'])[:80]}", flush=True)
            return {}
        return box.get("v") or {}

    def _bk_cache_covers(self, codes, target, sample=80):
        """本地日线缓存对目标交易日的覆盖率（抽样 ≤sample 只）。

        2026-10-25：owner 报「突破箱体经常跑不出结果」，实测卡在 `daily_many`（GM 不可达时
        整批阻塞数分钟）。**缓存能覆盖就不该等 GM** —— 猎手每天本来就在更新这份缓存。
        覆盖率 ≥80% 直接走缓存（快、可离线、结果稳定）；低于则仍以 GM 为主、缓存兜底。
        """
        picked = codes[:sample] if len(codes) > sample else codes
        if not picked:
            return 0.0
        hit = 0
        for c in picked:
            p = self._BK_CACHE_DIR / f"{c}.json"
            last = None
            try:
                rows = (_load_json(p, {}) or {}).get("rows") or []
                last = str(rows[-1].get("date"))[:10] if rows else None
            except Exception:
                last = None
            if (last is None or last < target):
                t = self._tdx_last(c)      # 通达信 parquet 兜底（~3ms/只）
                if t and (last is None or t > last):
                    last = t
            if last and last >= target:
                hit += 1
        return hit / len(picked)

    def _bk_head_date(self, code):
        """`daily_kline/{code}.json` 的**截止日** —— 只读文件头 256 字节。

        2026-10-26（owner 报「跑突破箱体卡顿」）：原来为了拿"末根是哪天"把 53KB 的 rows
        全 `json.load` 一遍，实测 6.2ms/只；顶层 `date` 就在前 ~30 字节，只读 256B 是
        0.48ms/只（13x）。

        ⚠️ 顶层 `date` 是 `rows[-1].date` 的**上界**，不是等号：抽样 1200 只里有 27 只
        （2.3%）顶层更新 —— 全是停牌/退市票（例 `000024` 顶层 2026-08-07、末根 2015-12-07）。
        所以这里只当"够不够新"的判断，真正的末根仍由 `_bk_cached_df` 从 rows 里取。
        """
        try:
            with open(self._BK_CACHE_DIR / f"{code}.json", "r", encoding="utf-8") as f:
                head = f.read(256)
        except Exception:
            return None
        i = head.find('"date"')
        if i < 0:
            return None
        j = head.find('"', i + 7)
        k = head.find('"', j + 1) if j > 0 else -1
        if not (0 < j < k):
            return None
        return head[j + 1:k][:10]

    def _bk_cache_last(self, code, target=None):
        """本地缓存的**可用截止日**（不建 DataFrame）—— 全池扫描时绝大多数票在这步就被筛掉。

        2026-10-26 改：**一个调用只读一次盘**
          · 日期来自文件头（`_bk_head_date`），不再解析整个 rows；
          · 传了 `target` 且文件头已经够新 ⇒ **完全不碰通达信**（省一次 row group 读）；
          · 不够新时才查 `_tdx_last`，而它现在走 parquet 元数据（0.0005ms，见该函数）。
        返回值是"上界"语义（见 `_bk_head_date` 的警告），调用方必须再用 rows 核一遍。
        """
        hd = self._bk_head_date(code)
        if target is not None and hd is not None and hd >= target:
            return hd
        t = self._tdx_last(code)
        if t and (hd is None or t > hd):
            return t
        return hd

    def _tdx_last(self, code):
        """通达信日线的末根日期 —— 查 parquet **元数据**，不读数据。

        2026-10-26：原来是 `read_row_group(rg, columns=["date"])`，1.37ms/只，
        全池 5400 只就是 7.4s。row group 的 date 统计本来就存着 min/max，
        `_tdx_index()` 建索引时顺手记下 ⇒ 这里只剩一次 dict 查表（0.0005ms，快 2709x）。
        """
        if self._tdx_index() is None:
            return None
        return self._TDX_IDX.get("last", {}).get(str(code))

    def _bk_cached_df(self, code, days, target=None):
        return _scanners._bk_cached_df(
            code, days, target, cache_dir=self._BK_CACHE_DIR,
            min_bars=self._BK_MIN_BARS, load_json=_load_json, tdx_df=self._tdx_df)

    def _box_top_for(self, hist):
        return _scanners._box_top_for(hist, min_bars=self._BK_MIN_BARS)

    def _breakout_probe_one(self, code, df, date=None):
        return _scanners._breakout_probe_one(
            code, df, date, min_bars=self._BK_MIN_BARS,
            min_pct=self._BK_MIN_PCT, max_pct=self._BK_MAX_PCT,
            max_chg=self._BK_MAX_CHG, min_cons_bars=self._BK_MIN_CONS_BARS,
            min_box_days=self._BK_MIN_BOX_DAYS)

    def _breakout_disk_path(self, today):
        return BASE / "t_io" / "cache" / f"breakout_{today}.json"

    def _scan_breakout(self, codes, state, date=None):
        """注入批量 daily_many 与缓存数据源，调用 core.scanners 完成扫描。"""
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
        from core.market_data.facade import get_provider
        from core.market_data.codec import market_of
        result = _scanners._scan_breakout(
            codes, state, date, jy=jy,
            daily_many=self._bk_daily_many,
            retry_daily_many=lambda chunk: get_provider().daily_many(
                chunk, days=self._BK_SCAN_BARS),
            market_of=market_of, cache_covers=self._bk_cache_covers,
            cache_last=self._bk_cache_last, cached_df=self._bk_cached_df,
            probe_one=self._breakout_probe_one,
            stock_concepts=_stock_concepts, stock_industry=_stock_industry,
            concept_descs=_concept_concept_descs,
            em_boards=lambda code: _em_boards_disk_cached(self, code),
            batch=self._BK_BATCH, scan_bars=self._BK_SCAN_BARS,
            retry_wait=self._GM_BATCH_RETRY_WAIT)
        if state is not None:
            state.setdefault("no_data", 0)
        return result

    def _bk_cache_get(self, key):
        return _scanners._bk_cache_get(key)

    def _bk_cache_put(self, key, val):
        _scanners._bk_cache_put(key, val)

    def load_breakout_stocks(self, date=None):
        """同步全量扫描突破箱体（前端走后端后台线程时用 start_breakout_scan）。
        `date` 缺省=今日；可传任意交易日做历史扫描。结果缓存到内存+磁盘（按日），避免重复扫描。"""
        today = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        cache_key = "breakout_" + today
        hit = self._bk_cache_get(cache_key)
        if hit is not None:
            return hit
        disk_fp = self._breakout_disk_path(today)
        if disk_fp.exists():
            disk = _load_json(disk_fp, None)
            if disk and isinstance(disk, dict) and "stocks" in disk                         and int(disk.get("schema") or 0) == 2                         and not disk.get("partial"):
                self._bk_cache_put(cache_key, disk)
                return disk

        codes = self._breakout_pool_codes()
        if not codes:
            return {"stocks": [], "count": 0}
        st = {}
        breakouts = self._scan_breakout(codes, st, today)
        result = _clean({"date": today, "schema": 2, "stocks": breakouts, "count": len(breakouts),
                         "no_data": st.get("no_data", 0),
                         "rest_no_data": st.get("rest_no_data", 0),
                         "bj_no_data": st.get("bj_no_data", 0),
                         "stale": st.get("stale", 0), "ok": st.get("ok", 0),
                         "fetch_failed": bool(st.get("fetch_failed", False))})
        if not result.get("fetch_failed"):
            self._bk_cache_put(cache_key, result)
            try:
                disk_fp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            except Exception:
                _swallow("gui.load_breakout_stocks")  # 原裸 pass：计数化（P1-6），行为等价
        return result

    def start_breakout_scan(self, force=False, date=None):
        """启动后台突破扫描（幂等：内存/磁盘缓存命中→立即 done；扫描中→返回当前进度）。
        `date` 缺省=今日；可传任意交易日做历史扫描（结果按日缓存到 `breakout_{date}.json`）。
        force=True 绕开该日缓存强制重扫（前端「🔄 重新扫描」）。
        返回 {status: idle|running|done|error, date, total, done, found, stocks, no_data?, error?}。

        2026-09-29：状态与缓存全部改由 `_BREAKOUT_LOCK` 保护；「扫描中」判定与
        `self._breakout_scan` 赋值在同一临界区内完成，防止两个 force 重扫并发跑同一池。
        """
        today = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        cache_key = "breakout_" + today
        if not force:
            hit = self._bk_cache_get(cache_key)
            if hit is not None:
                return {"status": "done", "date": today, "total": 0, "done": 0,
                        "found": hit.get("count", 0), "stocks": hit.get("stocks", []),
                        "no_data": hit.get("no_data", 0),
                        "rest_no_data": hit.get("rest_no_data", 0),
                        "bj_no_data": hit.get("bj_no_data", 0),
                        "stale": hit.get("stale", 0), "ok": hit.get("ok", 0),
                        "fetch_failed": bool(hit.get("fetch_failed", False))}
            disk_fp = self._breakout_disk_path(today)
            if disk_fp.exists():
                disk = _load_json(disk_fp, None)
                if disk and isinstance(disk, dict) and "stocks" in disk                         and int(disk.get("schema") or 0) == 2                         and not disk.get("partial"):
                    self._bk_cache_put(cache_key, disk)
                    return {"status": "done", "date": today, "total": 0, "done": 0,
                            "found": disk.get("count", 0), "stocks": disk.get("stocks", []),
                            "no_data": disk.get("no_data", 0),
                            "rest_no_data": disk.get("rest_no_data", 0),
                            "bj_no_data": disk.get("bj_no_data", 0),
                            "stale": disk.get("stale", 0), "ok": disk.get("ok", 0),
                            "fetch_failed": bool(disk.get("fetch_failed", False))}

        with _BREAKOUT_LOCK:
            cur = getattr(self, "_breakout_scan", None)
            if cur and cur.get("status") == "running":
                return dict(cur)
            codes = self._breakout_pool_codes()
            if not codes:
                return {"status": "done", "total": 0, "done": 0, "found": 0, "stocks": []}
            state = {"status": "running", "date": today, "total": len(codes), "done": 0, "found": 0,
                     "stocks": [], "no_data": 0}
            self._breakout_scan = state
            if force:
                # 强制重扫必须**先失效**旧缓存：`get_breakout_scan` 优先返回缓存，
                # 否则前端 poll 第一次就拿到上一轮结果、判为 done 并停止轮询 ⇒
                # 用户看到的是旧数据，"重新扫描"形同无效。
                # （状态已在上方置 running，故此刻起 poll 会读到 running 而非 idle。）
                _scanners._bk_cache_pop(cache_key)
                try:
                    self._breakout_disk_path(today).unlink(missing_ok=True)
                except Exception:
                    _swallow("gui.start_breakout_scan")  # 原裸 pass：计数化（P1-6），行为等价

        def run():
            try:
                breakouts = self._scan_breakout(codes, state, today)
                result = _clean({"date": today, "schema": 2, "stocks": breakouts, "count": len(breakouts),
                                 "no_data": state.get("no_data", 0),
                                 "rest_no_data": state.get("rest_no_data", 0),
                                 "bj_no_data": state.get("bj_no_data", 0),
                                 "stale": state.get("stale", 0), "ok": state.get("ok", 0),
                                 "fetch_failed": bool(state.get("fetch_failed", False))})
                # 取数失败（GM 整池不可达 / 非交易日 / 行情未就绪）→ **不落盘**，
                # 避免把"假 0"缓存成当日定论（2026-10-09 事故：整池 no_data 被当成真 0）。
                if not result.get("fetch_failed"):
                    self._bk_cache_put(cache_key, result)
                    try:
                        self._breakout_disk_path(today).write_text(
                            json.dumps(result, ensure_ascii=False), encoding="utf-8")
                    except Exception:
                        _swallow("gui.run")  # 原裸 pass：计数化（P1-6），行为等价
                with _BREAKOUT_LOCK:
                    state.update({"status": "done", "done": len(codes),
                                  "found": len(breakouts), "stocks": breakouts})
            except Exception as e:
                with _BREAKOUT_LOCK:
                    state.update({"status": "error", "error": str(e)})

        threading.Thread(target=run, daemon=True).start()
        return dict(state)

    def get_breakout_scan(self, date=None):
        """轮询后台突破扫描进度。done 后返回完整结果（含磁盘/内存缓存命中）。
        `date` 缺省=今日；扫描中且日期匹配才返回 running，否则 idle。

        返回的是**快照副本**（`dict(state)`），避免 800ms 读线程读到
        「status=done 但 stocks 仍是上一批」的中间态。
        """
        today = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        cache_key = "breakout_" + today
        hit = self._bk_cache_get(cache_key)
        if hit is not None:
            return {"status": "done", "date": today, "total": 0, "done": 0,
                    "found": hit.get("count", 0), "stocks": hit.get("stocks", []),
                    "no_data": hit.get("no_data", 0),
                    "rest_no_data": hit.get("rest_no_data", 0),
                    "bj_no_data": hit.get("bj_no_data", 0),
                    "stale": hit.get("stale", 0), "ok": hit.get("ok", 0),
                    "fetch_failed": bool(hit.get("fetch_failed", False))}
        with _BREAKOUT_LOCK:
            cur = getattr(self, "_breakout_scan", None)
            if cur and cur.get("date") == today:
                return dict(cur)
        return {"status": "idle", "date": today, "total": 0, "done": 0, "found": 0, "stocks": []}

    # ---------- 全市场「刚刚站上5日线」扫描（2026-10-09） ----------
    # 口径复用 core/position_builder.check_ma_break 的 reclaim5（只做「隔夜回站」）：
    #   basis=截至昨日的收盘；prev_MA5=mean(basis[-5:])；cur_MA5=(sum(basis[-4:])+price)/5；
    #   reclaim5 = prev_close < prev_MA5 and price > cur_MA5。
    # 取数走 daily_many 批量帧（当日 forming bar 的 close=最新价），零逐只调用；池沿用突破扫描的全市场池。
    _RC_BARS = 30
    _RC_BATCH = 200

    def _reclaim_probe_one(self, code, df, date=None):
        return _scanners._reclaim_probe_one(code, df, date)

    def _reclaim_disk_path(self, today):
        return BASE / "t_io" / "cache" / f"reclaim_{today}.json"

    def _rc_cache_get(self, key):
        return _scanners._rc_cache_get(key)

    def _rc_cache_put(self, key, val):
        _scanners._rc_cache_put(key, val)

    def _scan_reclaim(self, codes, state, date=None):
        """注入批量 daily_many；state 进度与 fetch_failed 结构保持不变。"""
        jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
        from core.market_data.facade import get_provider
        from core.market_data.codec import market_of
        return _scanners._scan_reclaim(
            codes, state, date, jy=jy,
            daily_many=lambda chunk: get_provider().daily_many(
                chunk, days=self._RC_BARS),
            market_of=market_of, probe_one=self._reclaim_probe_one,
            stock_concepts=_stock_concepts, stock_industry=_stock_industry,
            concept_descs=_concept_concept_descs,
            em_boards=lambda code: _em_boards_disk_cached(self, code),
            batch=self._RC_BATCH, retry_wait=self._GM_BATCH_RETRY_WAIT)

    def load_reclaim_stocks(self, date=None):
        """同步全市场扫描「刚刚站上5日线」。结果缓存内存+磁盘（按日）；取数失败不落盘。"""
        today = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        cache_key = "reclaim_" + today
        hit = self._rc_cache_get(cache_key)
        if hit is not None:
            return hit
        disk_fp = self._reclaim_disk_path(today)
        if disk_fp.exists():
            disk = _load_json(disk_fp, None)
            if disk and isinstance(disk, dict) and "stocks" in disk                         and int(disk.get("schema") or 0) == 2                         and not disk.get("partial"):
                self._rc_cache_put(cache_key, disk)
                return disk
        codes = self._breakout_pool_codes()
        if not codes:
            return {"stocks": [], "count": 0}
        st = {}
        hits = self._scan_reclaim(codes, st, today)
        result = _clean({"date": today, "stocks": hits, "count": len(hits),
                         "no_data": st.get("no_data", 0),
                         "rest_no_data": st.get("rest_no_data", 0),
                         "bj_no_data": st.get("bj_no_data", 0),
                         "stale": st.get("stale", 0), "ok": st.get("ok", 0),
                         "fetch_failed": bool(st.get("fetch_failed", False))})
        if not result.get("fetch_failed"):
            self._rc_cache_put(cache_key, result)
            try:
                disk_fp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            except Exception:
                _swallow("gui.load_reclaim_stocks")  # 原裸 pass：计数化（P1-6），行为等价
        return result

    def start_reclaim_scan(self, force=False, date=None):
        """启动后台「刚刚站上5日线」全市场扫描（幂等：缓存命中→done；扫描中→进度）。
        force=True 绕开该日缓存强制重扫（前端「🔄 扫描该日」）。"""
        today = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        cache_key = "reclaim_" + today
        if not force:
            hit = self._rc_cache_get(cache_key)
            if hit is not None:
                return {"status": "done", "date": today, "total": 0, "done": 0,
                        "found": hit.get("count", 0), "stocks": hit.get("stocks", []),
                        "no_data": hit.get("no_data", 0),
                        "rest_no_data": hit.get("rest_no_data", 0),
                        "bj_no_data": hit.get("bj_no_data", 0),
                        "stale": hit.get("stale", 0), "ok": hit.get("ok", 0),
                        "fetch_failed": bool(hit.get("fetch_failed", False))}
            disk_fp = self._reclaim_disk_path(today)
            if disk_fp.exists():
                disk = _load_json(disk_fp, None)
                if disk and isinstance(disk, dict) and "stocks" in disk                         and int(disk.get("schema") or 0) == 2                         and not disk.get("partial"):
                    self._rc_cache_put(cache_key, disk)
                    return {"status": "done", "date": today, "total": 0, "done": 0,
                            "found": disk.get("count", 0), "stocks": disk.get("stocks", []),
                            "no_data": disk.get("no_data", 0),
                            "rest_no_data": disk.get("rest_no_data", 0),
                            "bj_no_data": disk.get("bj_no_data", 0),
                            "stale": disk.get("stale", 0), "ok": disk.get("ok", 0),
                            "fetch_failed": bool(disk.get("fetch_failed", False))}

        with _BREAKOUT_LOCK:
            cur = getattr(self, "_reclaim_scan", None)
            if cur and cur.get("status") == "running":
                return dict(cur)
            codes = self._breakout_pool_codes()
            if not codes:
                return {"status": "done", "total": 0, "done": 0, "found": 0, "stocks": []}
            state = {"status": "running", "date": today, "total": len(codes), "done": 0, "found": 0,
                     "stocks": [], "no_data": 0}
            self._reclaim_scan = state
            if force:
                _scanners._rc_cache_pop(cache_key)
                try:
                    self._reclaim_disk_path(today).unlink(missing_ok=True)
                except Exception:
                    _swallow("gui.start_reclaim_scan")  # 原裸 pass：计数化（P1-6），行为等价

        def run():
            try:
                hits = self._scan_reclaim(codes, state, today)
                result = _clean({"date": today, "stocks": hits, "count": len(hits),
                                 "no_data": state.get("no_data", 0),
                                 "rest_no_data": state.get("rest_no_data", 0),
                                 "bj_no_data": state.get("bj_no_data", 0),
                                 "stale": state.get("stale", 0), "ok": state.get("ok", 0),
                                 "fetch_failed": bool(state.get("fetch_failed", False))})
                if not result.get("fetch_failed"):
                    self._rc_cache_put(cache_key, result)
                    try:
                        self._reclaim_disk_path(today).write_text(
                            json.dumps(result, ensure_ascii=False), encoding="utf-8")
                    except Exception:
                        _swallow("gui.run")  # 原裸 pass：计数化（P1-6），行为等价
                with _BREAKOUT_LOCK:
                    state.update({"status": "done", "done": len(codes),
                                  "found": len(hits), "stocks": hits})
            except Exception as e:
                with _BREAKOUT_LOCK:
                    state.update({"status": "error", "error": str(e)})

        threading.Thread(target=run, daemon=True).start()
        return dict(state)

    def get_reclaim_scan(self, date=None):
        """轮询后台「刚刚站上5日线」扫描进度。done 后返回完整结果（含缓存命中）。"""
        today = str(date) if date else datetime.now().strftime("%Y-%m-%d")
        cache_key = "reclaim_" + today
        hit = self._rc_cache_get(cache_key)
        if hit is not None:
            return {"status": "done", "date": today, "total": 0, "done": 0,
                    "found": hit.get("count", 0), "stocks": hit.get("stocks", []),
                    "no_data": hit.get("no_data", 0),
                    "rest_no_data": hit.get("rest_no_data", 0),
                    "bj_no_data": hit.get("bj_no_data", 0),
                    "stale": hit.get("stale", 0), "ok": hit.get("ok", 0),
                    "fetch_failed": bool(hit.get("fetch_failed", False))}
        with _BREAKOUT_LOCK:
            cur = getattr(self, "_reclaim_scan", None)
            if cur and cur.get("date") == today:
                return dict(cur)
        return {"status": "idle", "date": today, "total": 0, "done": 0, "found": 0, "stocks": []}

    # ---------- 选股猎手历史 ----------
    def available_hunter_dates(self):
        """返回可选日期（降序）：heat history 日期 + 最近 120 个工作日，支持扫描任意日期。"""
        dates = set()
        try:
            # 2026-11-22 P1-8：原来每次全量 json.load 8.3MB `daily_summary.json` 只为取
            # keys（实测 0.21s/次）⇒ 改走按 (mtime,size) 记忆化的共享产物（`_dsum_keys`）。
            _keys, _ = _dsum_keys()
            dates.update(_keys)
        except Exception:
            _swallow("gui.available_hunter_dates")  # 原裸 pass：计数化（P1-6），行为等价
        from datetime import timedelta
        _today = datetime.now().date()
        for _i in range(120):
            _d = _today - timedelta(days=_i)
            if _d.weekday() < 5:
                dates.add(_d.strftime("%Y%m%d"))
        return [{"date": d[:4] + "-" + d[4:6] + "-" + d[6:8]} for d in sorted(dates, reverse=True)]

    _SECTOR_STRUCT_TTL = 86400.0

    def load_sector_structure(self):
        """板块资金结构快照（涨停家数 / 连板高度 / 成交额占比变化）——**描述性**，非信号。

        数据见 `core/sector_structure.py`（日频缓存 + 后台单飞，只读文件）。
        """
        try:
            import core.sector_structure as _ss
            return _clean(_ss.get_cached())
        except Exception as e:
            return _clean({"available": False, "error": f"{type(e).__name__}: {str(e)[:80]}",
                           "boards": {}})

    def load_sector_ma_breadth(self, days=10, end_date=None):
        """**每个板块每日「站上5日线 / 20日线」的成分股占比**（2026-10-20 owner：
        星空图下方多坐标轴小图）。SWR：主线程零计算，后台扫一次全池日线缓存（≈6~8s）。

        口径见 `_compute_sector_ma_breadth`。两点与上方星轨图的耦合是刻意的：
          ① `end_date` 同样只取 **≤ 该日** 的数据（跟全局日期选择器走）；
          ② 板块顺序 = `daily_summary.json` 里该日的**排名**顺序 ⇒ 网格顺序与星轨图右端
             直标一致，不用来回找板块。
        """
        try:
            n = max(3, min(int(days or 10), _SECTOR_MA_MAX_DAYS))
        except Exception:
            n = 10
        end = str(end_date or "").replace("-", "")[:8]
        latest_now = _market_latest_date()
        _end_d = str(end_date or "").strip()[:10]
        # 2026-10-23 owner：「选了 4月8日，站上5/20日线占比没跟着变」。
        # 磁盘/内存档只覆盖**最新**那 40 天；历史日必须**锚在那一天重算**（只进内存）。
        if _end_d and _end_d < latest_now:
            with _SECTOR_MA_LOCK:
                hit = _SECTOR_MA_BY_END.get(_end_d)
            if (hit and int(hit.get("schema") or 0) == _SECTOR_MA_SCHEMA
                    and str(hit.get("board_fp") or "") == _watchlist_fp()):
                return _clean(self._sector_ma_payload(hit, n, end, stale=False))
            self._kick_sector_ma_breadth(_end_d)
            return _clean({"available": False, "warming": True, "end_date": _end_d})
        now = _time_mod.time()
        with _SECTOR_MA_LOCK:
            mem = dict(_SECTOR_MA_MEM)
        rec = mem.get("val") if (now - mem.get("ts", 0.0)) < _SECTOR_MA_MEM_TTL else None
        latest = _market_latest_date()
        if not rec:
            try:
                if _SECTOR_MA_CACHE_FP.exists():
                    rec = json.loads(_SECTOR_MA_CACHE_FP.read_text(encoding="utf-8"))
            except Exception:
                rec = None
        if rec and rec.get("sectors"):
            # 两个失效条件：数据日过期（明天了）**或板块映射变了**（新加/改板块）。
            # 后者 2026-10-21 补：owner 加了大消费/黄金/数据要素后，数据日没变 ⇒ 面板一直
            # 显示旧板块集 ⇒ "占比没有更新"。
            stale = (str(rec.get("latest_date") or "") < latest
                     or str(rec.get("board_fp") or "") != _watchlist_fp()
                     or int(rec.get("schema") or 0) != _SECTOR_MA_SCHEMA)
            if stale:
                self._kick_sector_ma_breadth()
            return _clean(self._sector_ma_payload(rec, n, end, stale=stale))
        self._kick_sector_ma_breadth()
        with _SECTOR_MA_LOCK:
            st = dict(_SECTOR_MA_STATE)
        return _clean({"available": False, "warming": True,
                       "progress": {"done": int(st.get("done") or 0),
                                    "total": int(st.get("total") or 0)}})

    @staticmethod
    def _sector_ma_payload(rec, days, end="", stale=False):
        # 网格顺序 = 该日板块排名（daily_summary 与星轨图同一份；不重复维护第二套排序）
        # 2026-11-22 P1-8：8.3MB `daily_summary.json` 原来每次组包都全量重读重解析只为
        # 排名映射 ⇒ 改走按 (mtime,size) 记忆化的共享产物（`_dsum_keys`/`_dsum_rank_for`）。
        try:
            _, _vdays = _dsum_keys()
            _ks = [k for k in _vdays if not end or k <= end]
            rank = _dsum_rank_for(_ks[-1]) if _ks else {}
        except Exception:
            rank = {}
        secs = []
        for s in (rec.get("sectors") or []):
            pts = [p for p in (s.get("points") or [])
                   if not end or str(p.get("date") or "").replace("-", "") <= end]
            pts = pts[-days:]
            # 大窗口（>260 天）**每 2 天取 1 点**：payload 从 ~2.8MB 降到 ~1.4MB，
            # pywebview 桥每次轮询都要传一遍，不抽稀前端会明显发顿（2 年视图仍是 2 日粒度，
            # 工具栏放大到 1 个月时足够细）。
            if days > 260 and len(pts) > 260:
                _keep_last = pts[-1]
                pts = pts[::2]
                if pts and pts[-1] is not _keep_last:
                    pts.append(_keep_last)
            if not pts:
                continue
            secs.append({"name": s.get("name"), "points": pts,
                         "last5": pts[-1].get("pct5"), "last20": pts[-1].get("pct20"),
                         "last_conv": pts[-1].get("pct_conv"),      # 2026-10-23 标题里也显示具体数值
                         "last_wm": pts[-1].get("pct_wm"),          # 2026-11-01 周线 MACD 红柱占比
                         "n_wm": pts[-1].get("n_wm"),
                         "last_bull": pts[-1].get("pct_bull"),      # 2026-11-04 日线多头占比
                         "n_bull": pts[-1].get("n_bull"),
                         "n": pts[-1].get("n")})
        # 2026-11-29 owner「不够直观」⇒ 默认**按当前站上5日线占比降序**（强的排前面），
        # 同值再按当日板块排名。想看与星轨图同序时，点任意排序无关——数字仍逐格标注。
        secs.sort(key=lambda x: (-(x.get("last5") if x.get("last5") is not None else -1),
                                 rank.get(str(x.get("name") or ""), 9999),
                                 str(x.get("name") or "")))
        return {"available": True, "stale": bool(stale), "days": days,
                "step": (2 if days > 260 else 1),
                "latest_date": rec.get("latest_date"), "computed_at": rec.get("computed_at"),
                "sectors": secs, "coverage": rec.get("coverage") or {}}

    def _kick_sector_ma_breadth(self, end=None):
        """后台算一次板块均线占比（单飞）。仅后台线程跑；失败静默。

        `end` 给定 = **历史档**：窗口锚在那一天，结果只进内存（`_SECTOR_MA_BY_END`）。
        """
        if end:
            with _SECTOR_MA_LOCK:
                if end in _SECTOR_MA_END_RUNNING:
                    return
                _SECTOR_MA_END_RUNNING.add(end)

            def _bg_hist():
                try:
                    val = _compute_sector_ma_breadth(_SECTOR_MA_MAX_DAYS, end=end)
                    with _SECTOR_MA_LOCK:
                        _SECTOR_MA_BY_END[end] = val
                        while len(_SECTOR_MA_BY_END) > _SECTOR_MA_END_MAX:
                            _SECTOR_MA_BY_END.pop(next(iter(_SECTOR_MA_BY_END)))
                except Exception:
                    _swallow("gui._bg_hist")  # 原裸 pass：计数化（P1-6），行为等价
                finally:
                    with _SECTOR_MA_LOCK:
                        _SECTOR_MA_END_RUNNING.discard(end)
            _th.Thread(target=_bg_hist, daemon=True, name="sector-ma-hist").start()
            return
        with _SECTOR_MA_LOCK:
            if _SECTOR_MA_STATE.get("running"):
                return
            _SECTOR_MA_STATE.update({"running": True, "done": 0, "total": 0,
                                     "started": _time_mod.time()})

        def _bg():
            try:
                val = _compute_sector_ma_breadth(_SECTOR_MA_MAX_DAYS)
                with _SECTOR_MA_LOCK:
                    _SECTOR_MA_MEM.update({"ts": _time_mod.time(), "val": val})
            except Exception:
                _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
            finally:
                with _SECTOR_MA_LOCK:
                    _SECTOR_MA_STATE["running"] = False
        _th.Thread(target=_bg, daemon=True, name="sector-ma-breadth").start()

    def load_sector_constellation(self, days=5, end_date=None):
        """近 N 个交易日的板块「星轨」：位置 = 当日排名，星的大小 = 平均分，轨迹 = 排名变化。

        数据源 `stock_hunter/history/daily_summary.json`（猎手每次运行后按日重写，一日一档）。
        `end_date` 给定时只取 **≤ 该日** 的最近 N 个交易日（跟全局日期选择器走）。

        ⚠️ 两条必须随图一起展示的口径（都是真的会误导人的点）：
          ① **排名只在当日集合内可比** —— 板块数 23(10-15) → 28(10-16)，新题材一进来，
             老板块的排名会被整体下压，这不是"变弱"。
          ② **平均分不能跨"入池日"直接比** —— 低空经济/冰雪经济/大消费等是从加入那天起
             才有分数，且成分股与老板块不是同一批。10-16/10-17 的 10~14 分**不是**因为
             市场变好，而是这几只新板块的样本极小（如大消费 3 只、化工 2 只）。
        """
        try:
            n = max(1, min(int(days or 5), 30))
        except Exception:
            n = 5
        fp = BASE / "stock_hunter" / "history" / "daily_summary.json"
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as e:                                  # noqa: BLE001
            return {"available": False, "error": f"读 daily_summary.json 失败: {e}",
                    "dates": [], "sectors": [], "max_rank": 0, "note": ""}
        end = str(end_date or "").replace("-", "")
        keys_all = sorted(k for k, v in d.items()
                          if isinstance(v, list) and v and (not end or k <= end))
        # 2026-10-17：**只保留真正的交易日**。猎手在周末/法定假日也会被手动跑
        # （10-10 周六、10-04 周日、10-06/10-07 国庆休市…），而这些快照的行情就是
        # **上一交易日的收盘** ⇒ 画进图里等于一段假平线、白占一个横向格子。
        # 日历以指数日线缓存为准（`index_sh000001.json` 的真实 bar 日期），
        # 读不到才退回"工作日"近似（会把假日当交易日，属可接受的降级）。
        _trading = None
        try:
            _idx = json.loads((BASE / "t_io" / "cache" / "daily_kline" / "index_sh000001.json")
                              .read_text(encoding="utf-8")).get("rows", [])
            _trading = {str(r.get("date"))[:10].replace("-", "") for r in _idx if r.get("date")}
        except Exception:
            _trading = None
        if _trading:
            keys = [k for k in keys_all if k in _trading]
        else:
            def _weekday(k):
                try:
                    return datetime.strptime(k, "%Y%m%d").weekday() < 5
                except Exception:
                    return True
            keys = [k for k in keys_all if _weekday(k)]
        keys = keys[-n:]
        if not keys:
            return {"available": False, "error": "该日期之前没有板块排名记录",
                    "dates": [], "sectors": [], "max_rank": 0, "note": ""}
        per = {}
        _alias = {"超节点": "华为产业链", "冰雪经济": "大消费", "有机硅": "化工", "煤化工": "化工"}
        for k in keys:
            # 2026-12-03 owner：卡片排名与星轨不一致——daily_summary 的 `排名` 字段
            # 是多写入方留下的旧值（会出现 1,2,10,27… 的非连续排名），而卡片按
            # 平均分排序。这里**按当日平均分重算名次**，与卡片同口径。
            _day_rows = {}
            for r in d[k]:
                nm = str(r.get("板块") or "").strip()
                if not nm:
                    continue
                nm = _alias.get(nm, nm)
                try:
                    _row = {
                        "score": float(r.get("平均分") or 0.0),
                        "lu": int(r.get("涨停数") or 0),
                        "top": str(r.get("最强细分") or ""),
                        "n": int(r.get("股票数") or 0),
                    }
                except Exception:
                    continue
                # 同一天两个旧名归并到同一板块时，保留平均分更高的一行
                if nm not in _day_rows or _row["score"] > _day_rows[nm]["score"]:
                    _day_rows[nm] = _row
            for _rank, nm in enumerate(sorted(_day_rows, key=lambda x: (-_day_rows[x]["score"], x)), 1):
                _row = dict(_day_rows[nm]); _row["rank"] = _rank
                per.setdefault(nm, {})[k] = _row
        # 「排名持续提升」口径（2026-10-17 owner 要按钮筛出来）：
        #   ① 窗口内**至少过半的天数**名次变好（`_SUSTAIN_UPS_MIN`）——排除"靠某一天暴涨"；
        #   ② **首尾净提升 ≥ 5 名**（`_SUSTAIN_NET_MIN`）——排除天天小步上挪但最终没上去的。
        # 实测（09-28~10-16，25 个板块）：没有任何板块做到**每天都**变好（最长的连续严格提升只有 3 天），
        # 所以不能按"严格单调"定义，否则永远筛不出东西。
        sectors = []
        for nm, pts in per.items():
            seq = [dict(pts[k], ymd=k) for k in keys if k in pts]
            if not seq:
                continue
            _ups = sum(1 for i in range(1, len(seq)) if seq[i]["rank"] < seq[i - 1]["rank"])
            _net = (seq[0]["rank"] - seq[-1]["rank"]) if len(seq) >= 2 else None
            sectors.append({
                "name": nm,
                "points": seq,
                "last_rank": seq[-1]["rank"],
                "first_rank": seq[0]["rank"],
                # >0 = 排名前进。只上榜 1 天的板块没有"变化"可言 ⇒ None（前端显示「—」），
                # 别把它当 0 混进"变动最大"的排序里。
                "delta": _net,
                "ups": _ups,                       # 窗口内名次变好的天数
                "sustained": bool(_net is not None and _net >= _SUSTAIN_NET_MIN
                                  and _ups >= _SUSTAIN_UPS_MIN),
                "max_score": max(p["score"] for p in seq),
                "days": len(seq),
            })
        # 有最新一日成绩的排前面（最后一天没上榜的排后面），再按最新排名升序
        sectors.sort(key=lambda s: (s["points"][-1]["ymd"] != keys[-1], s["last_rank"], s["name"]))
        # 板块箱体状态（2026-11-28）：日频缓存合并进来（缺/计算中 → box=None）
        _box_ready = False
        try:
            _bx = self.load_sector_box() or {}
            _bm = _bx.get("rows") or {}
            for _s0 in sectors:
                _s0["box"] = _bm.get(_s0["name"])
            _box_ready = bool(_bm)
        except Exception:
            _swallow("gui.load_sector_constellation.box")
        return _clean({
            "available": True,
            "dates": [{"ymd": k, "label": f"{k[4:6]}-{k[6:]}"} for k in keys],
            "max_rank": max((p["rank"] for s in sectors for p in s["points"]), default=0),
            "max_score": max((s["max_score"] for s in sectors), default=0.0),
            "sectors": sectors,
            "box_ready": _box_ready,
            "box_computed_at": "",
            "note": f"{len(keys)} 个交易日（周末/法定休市日的猎手快照不画 —— 那些天的行情"
                    "就是上一交易日收盘，画进去只是一段假平线）。"
                    "全部用当前池子重算（含 D12 趋势性），不是各日当天的池子 ⇒ 分数可跨日比较，"
                    "但与当日实盘的历史截图会有出入；排名只在当日集合内可比。",
        })

    def load_hunter_history(self, date):
        """读指定日期选股猎手数据：heat history 快照（秒级）优先；非快照日期 → 全量运行（支持扫描任意日期）。"""
        out = {"date": date, "available": False, "error": ""}
        try:
            from modules.heat_tracker import load_history as load_heat_history
            hist = load_heat_history()
            key = date.replace("-", "")
            items = hist.get(key, [])
            if not items:
                # 2026-08-16: 非历史快照日期 → 全量运行（拉取该日行情+计算），支持任意日期扫描
                return self._load_hunter_impl(date)
            rows = []
            for i, s in enumerate(items):
                rows.append({
                    "排名": i + 1,
                    "板块": s.get("板块", ""),
                    "股票数量": s.get("股票数量", 0),
                    "平均分": s.get("平均分", 0),
                    "涨停数": s.get("涨停数", 0),
                    "热度": s.get("热度分"),
                    "趋势": s.get("趋势", ""),
                    "前三强": "",
                    # 历史视图没有实时价 ⇒ 不伪造平均涨幅（前端显示 —）
                    "平均涨幅": None, "涨幅样本": 0,
                })
            # 板块→成分股（精确 category/concept 配对，非实时价）。
            # 不再用 sector/全概念文本模糊匹配：那会把一只股票误塞进多个不相干板块。
            sector_stocks = {}
            try:
                from modules.data_loader import WatchlistLoader as HWatchlistLoader, category_concept_map
                jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
                hunter_cfg = _load_json(HUNTER_DIR / "config.json", {}) or {}
                _wl_df = HWatchlistLoader(category_merge=hunter_cfg.get("category_merge")).load(
                    str(HUNTER_DIR / "watchlist_concept.json"))
                _category_concepts = category_concept_map(_wl_df)
                for s in items:
                    sector = str(s.get("板块") or "").strip()
                    if not sector:
                        continue
                    for code, concepts in _category_concepts.get(sector, {}).items():
                        info = jy.get(code) or {}
                        if not isinstance(info, dict):
                            continue
                        nm = info.get("name", info.get("名称", code))
                        # 历史视图无实时价、不走 _tier_sector_stocks；静态 龙头/中军直接落到 tier。
                        _role = str(info.get("role") or "").strip()
                        _stk = {"code": code, "name": nm, "concepts": list(concepts),
                                "score": 0, "d5": 0, "d6": 0,
                                "d9": 0, "change_pct": 0, "limit_up": 0}
                        _g = str(info.get("industry_group") or "").strip()
                        if _g:
                            _stk["industry_group"] = _g
                        if "漂亮100" in (str(info.get("category") or "") + "|"
                                         + str(info.get("sector") or "")):
                            _stk["core_asset"] = True
                        if _role in ("龙头", "中军"):
                            _stk["tier"] = _role
                            _stk["tier_static"] = True
                            _rsn = str(info.get("role_reason") or "").strip()
                            if _rsn:
                                _stk["tier_reason"] = _rsn
                        sector_stocks.setdefault(sector, []).append(_stk)
            except Exception:
                _swallow("gui.load_hunter_history")  # 原裸 pass：计数化（P1-6），行为等价

            out["available"] = True
            out["summary_cols"] = ["排名", "板块", "股票数量", "平均分", "涨停数", "热度", "趋势", "前三强"]
            out["summary_rows"] = rows
            out["sector_stocks"] = sector_stocks
            # 2026-10-24：历史视图同样下发板块阶段（asof=查看日，口径与今日数据一致）
            try:
                from modules.sector_phase import all_category_phases
                out["sector_phase"] = all_category_phases(date)
            except Exception:
                out["sector_phase"] = {}
            # 2026-10-19：历史视图同样下发概念注释（细分分组头 tooltip 与「今日数据」一致）
            out["concept_descs"] = _concept_all_concept_descs()
            # 历史快照也使用当前一级板块指南，保证今日/历史口径一致。
            out["category_guides"] = CATEGORY_GUIDES
            # 2026-10-16：历史视图**没有** build_* 字段（`sector_stocks` 是现搭的），
            # 但"时机条件"列仍要画出一致的圆点槽位 ⇒ 标签真源照样下发，否则该列会退化成空白。
            out["cond_labels"] = COND_LABELS
            out["is_history"] = True
            out["refreshed_at"] = date
            # 2026-12-05：历史视图同样补 `concepts`（本板块过滤）/`concepts_all`（跨板块），
            # 与今日数据同口径 ⇒ 行内「其它概念」红字在两处一致。
            self._attach_hier_concepts(out)
            return _clean(out)
        except Exception as e:
            out["error"] = f"读取历史失败: {e}"
            return out

    def load_sector_rank_history(self, board, days=66, end_date=None):
        """某板块近 N 个交易日（默认近3个月≈66交易日）的排名走势（星轨图点击板块用）。

        口径与 `load_sector_constellation` 完全一致：
          · 数据源 `stock_hunter/history/daily_summary.json`（写入方按日覆盖，一次运行一日一档）；
          · 只保留真正交易日（index_sh000001 日线日历）；周末/假日手动快照不画；
          · 每日按**平均分**重排名（不信任旧「排名」字段；别名归并、同分按板块名排序）；
          · 当天未上榜的日期 ranks/score 返回 None（前端折线在该日断开）。
        数据为日频、本地 mtime 记忆化读取；js_api 调用线程零网络，返回前做短 TTL 缓存。
        """
        board = str(board or "").strip()
        if not board:
            return {"available": False, "error": "缺少板块名"}
        try:
            n = max(5, min(int(days or 66), 120))
        except Exception:
            n = 66
        end = str(end_date or "").replace("-", "")[:8]
        fp = _dsum_stat_fp()
        _ck = (fp, board, n, end)
        _now = _time_mod.time()
        _mem = _SECTOR_RANK_HIST_MEM
        if (_mem.get("key") == _ck and _mem.get("val") is not None
                and _now - float(_mem.get("ts") or 0) < _SECTOR_RANK_HIST_TTL):
            return _mem["val"]
        d = _daily_summary_rows()
        if not d:
            return {"available": False, "error": "读 daily_summary.json 失败",
                    "board": board, "dates": [], "ranks": [], "points": []}
        keys_all = sorted(k for k, v in d.items()
                          if isinstance(v, list) and v and (not end or str(k) <= end))
        # 交易日过滤（与星轨图同口径）
        try:
            _idx = json.loads((BASE / "t_io" / "cache" / "daily_kline" / "index_sh000001.json")
                              .read_text(encoding="utf-8")).get("rows", [])
            _trading = {str(r.get("date"))[:10].replace("-", "") for r in _idx if r.get("date")}
        except Exception:
            _trading = None
        if _trading:
            keys = [k for k in keys_all if k in _trading]
        else:
            def _weekday(k):
                try:
                    return datetime.strptime(k, "%Y%m%d").weekday() < 5
                except Exception:
                    return True
            keys = [k for k in keys_all if _weekday(k)]
        keys = keys[-n:]
        if not keys:
            return {"available": False, "error": "该日期之前没有板块排名记录",
                    "board": board, "dates": [], "ranks": [], "points": []}
        _alias = {"超节点": "华为产业链", "冰雪经济": "大消费", "有机硅": "化工", "煤化工": "化工"}
        _target = _alias.get(board, board)
        dates, ranks, scores, totals, points = [], [], [], [], []
        for k in keys:
            _day_rows = {}
            for r in d[k]:
                nm = str(r.get("板块") or "").strip()
                if not nm:
                    continue
                nm = _alias.get(nm, nm)
                try:
                    _row = {
                        "score": float(r.get("平均分") or 0.0),
                        "lu": int(r.get("涨停数") or 0),
                        "n": int(r.get("股票数") or 0),
                    }
                except Exception:
                    continue
                if nm not in _day_rows or _row["score"] > _day_rows[nm]["score"]:
                    _day_rows[nm] = _row
            _ranked = sorted(_day_rows, key=lambda x: (-_day_rows[x]["score"], x))
            _total = len(_ranked)
            dates.append({"ymd": k, "label": f"{k[4:6]}-{k[6:]}"})
            totals.append(_total)
            if _target in _day_rows:
                _rk = _ranked.index(_target) + 1
                _r = _day_rows[_target]
                ranks.append(_rk)
                scores.append(round(float(_r["score"]), 3))
                points.append({
                    "ymd": k, "date": f"{k[:4]}-{k[4:6]}-{k[6:]}",
                    "label": f"{k[4:6]}-{k[6:]}",
                    "rank": _rk, "score": round(float(_r["score"]), 3),
                    "lu": int(_r["lu"]), "n": int(_r["n"]), "total": _total,
                })
            else:
                ranks.append(None)
                scores.append(None)
        if not points:
            return {"available": False, "error": f"{board} 在最近 {len(keys)} 个交易日没有排名记录",
                    "board": board, "dates": dates, "ranks": ranks, "scores": scores, "points": []}
        latest = points[-1]
        first = points[0]
        best = min(points, key=lambda p: p["rank"])
        worst = max(points, key=lambda p: p["rank"])
        avg_rank = round(sum(p["rank"] for p in points) / len(points), 2)
        out = _clean({
            "available": True,
            "board": board,
            "n_days": len(keys),
            "present_days": len(points),
            "date_start": keys[0],
            "date_end": keys[-1],
            "latest": latest,
            "first": first,
            "delta": int(first["rank"] - latest["rank"]),   # >0 = 相比窗口起点名次前进
            "best": best,
            "worst": worst,
            "avg_rank": avg_rank,
            "max_rank": max(totals) if totals else 0,
            "dates": dates,
            "ranks": ranks,
            "scores": scores,
            "totals": totals,
            "points": points,
            "note": f"近{len(keys)}个交易日（约3个月）· 按当日平均分重排名（含当前池重算口径）；"
                    "未上榜日期折线断开。",
        })
        _SECTOR_RANK_HIST_MEM.update({"key": _ck, "ts": _now, "val": out})
        return out

    def load_sector_contrib(self, board, days=10, end_date=None):
        """某板块最近 N 个交易日的**二级细分贡献**（星轨图点板块时用）。

        数据源 = daily_summary.json 的 `细分明细`（2026-11-08 起猎手每次运行都会写，
        历史 10 个交易日已由 `scripts/backfill_sector_subdetail.py` 回填）。
        返回每天该板块的 排名/平均分/涨停数/股票数 + 细分列表；前端用「最新 vs 前一日」算 Δ。

        ⚠️ 一只票可同时计入多个细分（`概念板块` 用 | 分隔）⇒ 各细分「股票数」之和
        **≥** 板块股票数；「得分和」同理，不要当成互斥拆分去加总。
        """
        try:
            n = max(2, min(int(days or 10), 30))
        except Exception:
            n = 10
        board = str(board or "").strip()
        if not board:
            return {"available": False, "error": "缺少板块名"}
        _alias = {"华为产业链": "超节点", "超节点": "华为产业链"}
        _names = [board] + ([_alias[board]] if board in _alias else [])
        fp = BASE / "stock_hunter" / "history" / "daily_summary.json"
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as e:
            return {"available": False, "error": f"读 daily_summary.json 失败: {e}"}
        end = str(end_date or "").replace("-", "")
        keys_all = sorted(k for k, v in d.items()
                          if isinstance(v, list) and v and (not end or k <= end))
        # 交易日过滤：与星轨图同一口径（周末/假日被手动跑出的快照不算）
        try:
            _idx = json.loads((BASE / "t_io" / "cache" / "daily_kline" / "index_sh000001.json")
                              .read_text(encoding="utf-8")).get("rows", [])
            _trading = {str(r.get("date"))[:10].replace("-", "") for r in _idx if r.get("date")}
        except Exception:
            _trading = None
        if _trading:
            keys_all = [k for k in keys_all if k in _trading]
        keys = keys_all[-n:]
        out_days = []
        for k in keys:
            row = next((r for r in d[k] if str(r.get("板块")) in _names), None)
            if not row:
                continue
            # 与星轨/卡片同口径：名次按当日平均分重算（不信任旧 `排名` 字段）
            _cur = float(row.get("平均分") or 0)
            _same = [(_alias.get(str(x.get("板块") or ""), str(x.get("板块") or "")),
                      float(x.get("平均分") or 0)) for x in d[k] if x.get("板块")]
            _rank = 1 + sum(1 for n, a in _same
                            if a > _cur or (a == _cur and n < board))
            out_days.append({
                "ymd": k, "date": f"{k[:4]}-{k[4:6]}-{k[6:]}",
                "rank": _rank,
                "score": _cur,
                "lu": int(row.get("涨停数") or 0),
                "n": int(row.get("股票数") or 0),
                "subs": row.get("细分明细") or [],
            })
        if not out_days:
            return {"available": False, "error": f"{board} 在最近 {n} 个交易日没有排名记录"}
        return {"available": True, "board": board, "days": out_days,
                "has_detail": any(x.get("subs") for x in out_days)}

    def sector_history(self, sector):
        """板块历史：近 N 日该板块的热度/均分/涨停/股票数趋势。"""
        try:
            from modules.heat_tracker import load_history as load_heat_history
            hist = load_heat_history()
            points = []
            for d in sorted(hist.keys()):
                hit = next((s for s in hist.get(d, []) if s.get("板块") == sector), None)
                if hit:
                    points.append({
                        "date": d[4:6] + "-" + d[6:8],
                        "heat": hit.get("热度分"),
                        "avg": hit.get("平均分"),
                        "limit_up": hit.get("涨停数"),
                        "count": hit.get("股票数量"),
                    })
            return _clean({"sector": sector, "points": points[-30:]})
        except Exception as e:
            return {"sector": sector, "error": str(e), "points": []}

    # ---------- 板块轮动（移植自 sector-rotation-v2） ----------


    def _rotation_df_to_rows(self, df):
        """DataFrame → JSON 安全行列表。"""
        if df is None or df.empty:
            return []
        import numpy as np
        import pandas as pd
        rows = []
        for _, row in df.iterrows():
            item = {}
            for c in df.columns:
                v = row[c]
                if isinstance(v, (np.integer,)):
                    v = int(v)
                elif isinstance(v, (np.floating,)):
                    v = float(v)
                elif isinstance(v, np.bool_):
                    v = bool(v)
                elif isinstance(v, (pd.Timestamp, datetime)):
                    v = str(v)
                item[str(c)] = v
            rows.append(item)
        return _clean(rows)

    def sector_rotation_dates(self):
        """板块轮动可用交易日 + 缓存就绪状态。"""
        try:
            from sector_rotation import data_fetch as _df
            dates = _df.available_dates()
            ready, message = _df.cache_readiness()
            return {"ready": ready, "dates": dates, "message": message}
        except Exception as e:
            return {"ready": False, "dates": [], "message": f"板块轮动初始化失败: {e}"}

    def sector_rotation_progress(self):
        """板块轮动日线缓存构建进度（供前端轮询）。"""
        try:
            from sector_rotation import data_fetch as _df
            prog = dict(_df.ROTATION_PROGRESS)
        except Exception:
            prog = {"running": False, "phase": "", "done": 0, "total": 0, "msg": ""}
        return {
            "running": bool(ROTATION_RUN_STATE.get("running")) or bool(prog.get("running")),
            "error": ROTATION_RUN_STATE.get("error"),
            "phase": prog.get("phase", ""),
            "done": int(prog.get("done") or 0),
            "total": int(prog.get("total") or 0),
            "msg": prog.get("msg", ""),
        }

    def _rotation_bootstrap_work(self, codes):
        try:
            from sector_rotation import data_fetch as _df
            _df.bootstrap_daily_cache(codes)
        except Exception as e:
            ROTATION_RUN_STATE["error"] = str(e)
        finally:
            ROTATION_RUN_STATE["running"] = False

    def _build_rotation(self, date, view, tail_days):
        from sector_rotation import data_fetch as _df
        from sector_rotation.engine import build_rotation_model
        daily, industry, dates = _df.load_rotation_inputs(view, date)
        if daily.empty:
            raise ValueError("日线缓存为空，请先构建。")
        if not date or date not in dates:
            date = dates[-1]
        _ckey = (view, str(date), int(tail_days or 18))
        # 命中缓存（内存 → 磁盘），避免 build_rotation_model(~15s) 重复计算
        _cached = _ROTATION_CACHE_MEM.get(_ckey)
        if _cached is None:
            try:
                _fp = _ROTATION_CACHE_DIR / f"{_ckey[0]}_{_ckey[1]}_{_ckey[2]}.json"
                if _fp.exists():
                    _cached = json.loads(_fp.read_text(encoding="utf-8"))
            except Exception:
                _cached = None
        if _cached is not None:
            return _cached
        model = build_rotation_model(
            daily, industry,
            as_of=date, tail_days=int(tail_days or 18),
            include_growth_indices=(view == "industry"),
        )
        _result = {
            "as_of": model.as_of,
            "market_state": model.market_state,
            "summary": _clean(model.summary),
            "sector_frame": self._rotation_df_to_rows(model.sector_frame),
            "trail_frame": self._rotation_df_to_rows(model.trail_frame),
            "family_frame": self._rotation_df_to_rows(model.family_frame),
            "leaders_frame": self._rotation_df_to_rows(model.leaders_frame),
            "dates": dates,
        }
        try:
            _ROTATION_CACHE_MEM[_ckey] = _result
            _ROTATION_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            (_ROTATION_CACHE_DIR / f"{_ckey[0]}_{_ckey[1]}_{_ckey[2]}.json").write_text(
                json.dumps(_result, ensure_ascii=False), encoding="utf-8")
        except Exception:
            _swallow("gui._build_rotation")  # 原裸 pass：计数化（P1-6），行为等价
        return _result

    def load_sector_rotation(self, date=None, view="industry", tail_days=18):
        """板块轮动主入口。缓存未就绪 → 后台 bootstrap 并返回进度；就绪 → 返回轮动模型。"""
        try:
            from sector_rotation import data_fetch as _df
            try:
                _df.update_today_if_needed()   # 工作日收盘后自动补当日快照
            except Exception:
                _swallow("gui.load_sector_rotation")  # 原裸 pass：计数化（P1-6），行为等价
            ready, message = _df.cache_readiness()
            if not ready:
                if not ROTATION_RUN_STATE.get("running") and not _df.ROTATION_PROGRESS.get("running"):
                    ROTATION_RUN_STATE["running"] = True
                    ROTATION_RUN_STATE["error"] = None
                    codes = _df.full_market_codes()
                    _th.Thread(target=self._rotation_bootstrap_work, args=(codes,), daemon=True).start()
                return {"status": "bootstrapping", "message": message, "progress": self.sector_rotation_progress()}
            try:
                result = self._build_rotation(date, view, tail_days)
            except Exception as e:
                return {"status": "error", "message": str(e)}
            return {"status": "ok", **result}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    # ---------- 每日大盘复盘（LLM，2026-08-23 新增；2026-11-23 子进程化） ----------
    def get_llm_config(self):
        from core.market_review import load_llm_config
        return load_llm_config()

    def save_llm_config(self, base_url, model, api_key, reasoning_effort=""):
        from core.market_review import save_llm_config as _s
        return _s(base_url, model, api_key, reasoning_effort)

    def run_daily_review(self, date, base_url, model, api_key, reasoning_effort=""):
        """大盘复盘（**子进程**，2026-11-23），立即返回；前端轮询 daily_review_progress。

        子进程 = `sys.executable core/review_worker.py --date <date>`，复盘本体复用
        `core.market_review.run_market_review_stream` 唯一真源（算法零改动）；
        stdout/stderr 落 t_io/logs/review_run_{ts}.log，流式文本走
        review_run_status.json、结果走 review_run_result.json（monitor 线程回收）。
        返回结构与前端契约不变：{status: running/error[, message]}。
        """
        try:
            from core.market_review import save_llm_config
        except Exception as e:
            return {"status": "error", "message": f"market_review 加载失败: {e}"}
        cfg = save_llm_config(base_url, model, api_key, reasoning_effort)
        if not cfg.get("saved"):
            return {"status": "error", "message": "模型配置不完整（base_url / model / api_key 必填）"}
        with _REVIEW_PROC_LOCK:
            if _REVIEW_RUN_STATE.get("running"):
                return {"status": "running", "message": "已有复盘进行中"}
            # 残留子进程（状态未标 running 但进程还活着，兜底）⇒ 先收尸再起跑，
            # 防两个 worker 同时写状态档（同 run_hunter 的防重入纪律）。
            _old = _REVIEW_PROC.get("proc")
            if _old is not None:
                try:
                    if _old.poll() is None:
                        _old.terminate()
                except Exception:
                    _swallow("gui.run_daily_review")  # 原裸 pass：计数化（P1-6），行为等价
                _REVIEW_PROC["proc"] = None
            _fp_old = _REVIEW_PROC.get("log_fp")
            if _fp_old is not None:
                try:
                    _fp_old.close()
                except Exception:
                    _swallow("gui.run_daily_review")  # 原裸 pass：计数化（P1-6），行为等价
                _REVIEW_PROC["log_fp"] = None
            _REVIEW_RUN_STATE.update({"running": True, "error": None, "output": "", "date": date})
            _log_fp = None
            try:
                LOGS_DIR.mkdir(parents=True, exist_ok=True)
                _log_fp = open(LOGS_DIR / f"review_run_{datetime.now():%Y%m%d_%H%M%S}.log", "a",
                               encoding="utf-8", errors="replace")
                _log_fp.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 复盘子进程启动 "
                              f"date={date} =====\n")
                _log_fp.flush()
                # 首拍（worker 首写前的空窗）：父进程先落一份，前端立即有画面
                _write_json_atomic(_REVIEW_STATUS_FP,
                                   {"running": True, "date": date, "pid": None,
                                    "output": "启动复盘子进程…\n", "ts": _time_mod.time()})
                # api_key 不上命令行（进程列表可见）：上面 save_llm_config 已落盘，
                # worker 启动后 load_llm_config() 自行读回。
                proc = subprocess.Popen(
                    [sys.executable, str(_REVIEW_WORKER), "--date", date,
                     "--parent-pid", str(os.getpid()),
                     "--status-file", str(_REVIEW_STATUS_FP),
                     "--result-file", str(_REVIEW_RESULT_FP)],
                    cwd=str(BASE),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    stdout=_log_fp, stderr=subprocess.STDOUT)
                _REVIEW_PROC["proc"] = proc
                _REVIEW_PROC["log_fp"] = _log_fp
                _t0 = _time_mod.time()
            except Exception as e:
                if _log_fp is not None:
                    try:
                        _log_fp.close()
                    except Exception:
                        _swallow("gui.run_daily_review")  # 原裸 pass：计数化（P1-6），行为等价
                _REVIEW_RUN_STATE.update({"running": False,
                                          "error": f"复盘子进程启动失败: {e}"})
                return {"status": "error", "message": f"复盘子进程启动失败: {str(e)[:150]}"}

        def _work():
            """子进程回收线程：wait（带硬超时）→ 读结果档 → 复位 _REVIEW_RUN_STATE。"""
            try:
                from core.subprocess_job import wait_with_timeout
                _rc, _timed_out = wait_with_timeout(proc, _REVIEW_TIMEOUT_SEC)
                _out, _err = None, None
                try:
                    _d = json.loads(_REVIEW_RESULT_FP.read_text(encoding="utf-8"))
                    # 日期匹配 + 文件新于本次起跑（防吃到上一轮的残留结果档，同 run_hunter）
                    if (isinstance(_d, dict) and str(_d.get("date")) == str(date)
                            and _REVIEW_RESULT_FP.stat().st_mtime >= _t0 - 1):
                        _r = _d.get("result") or {}
                        _out = _r.get("output") or ""
                        if not _d.get("ok"):
                            _err = str(_r.get("error") or "复盘失败")[:500]
                except Exception:
                    _out = None
                if _timed_out:
                    _err = (f"复盘子进程超时（>{int(_REVIEW_TIMEOUT_SEC)}s）已强制终止，"
                            f"详见 t_io/logs/review_run_*.log")
                elif _out is None:
                    _err = (f"复盘子进程异常退出（code={_rc}），"
                            f"详见 t_io/logs/review_run_*.log")
                if _out is None:
                    # 异常/超时：状态档里可能还留着已流出的部分文本，带给前端当排障上下文
                    try:
                        _sd = json.loads(_REVIEW_STATUS_FP.read_text(encoding="utf-8"))
                        if isinstance(_sd, dict) and str(_sd.get("date")) == str(date):
                            _out = _sd.get("output") or ""
                    except Exception:
                        _out = ""
                _REVIEW_RUN_STATE["output"] = _out
                _REVIEW_RUN_STATE["error"] = _err
            except Exception as e:
                _REVIEW_RUN_STATE["error"] = f"复盘运行失败: {e}"
            finally:
                _REVIEW_RUN_STATE["running"] = False
                with _REVIEW_PROC_LOCK:
                    if _REVIEW_PROC.get("proc") is proc:
                        _REVIEW_PROC["proc"] = None
                        _REVIEW_PROC["log_fp"] = None
                try:
                    _log_fp.close()
                except Exception:
                    _swallow("gui._work")  # 原裸 pass：计数化（P1-6），行为等价

        _th.Thread(target=_work, daemon=True, name="review-proc-mon").start()
        return {"status": "running"}

    def daily_review_progress(self):
        """复盘进度（前端 800ms 轮询）。返回 {running, error, output}（契约不变）。

        运行中：流式文本由子进程周期落在状态档 ⇒ 读档返回（进程内 _REVIEW_RUN_STATE
        只有启动拍）；读档失败/日期不符 ⇒ 回退进程内状态（worker 首写前的空窗）。
        """
        if _REVIEW_RUN_STATE.get("running"):
            try:
                _d = json.loads(_REVIEW_STATUS_FP.read_text(encoding="utf-8"))
                if (isinstance(_d, dict)
                        and str(_d.get("date")) == str(_REVIEW_RUN_STATE.get("date"))):
                    return {"running": True, "error": None,
                            "output": _d.get("output") or ""}
            except Exception:
                _swallow("gui.daily_review_progress")  # 原裸 pass：计数化（P1-6），行为等价
        return {"running": bool(_REVIEW_RUN_STATE.get("running")),
                "error": _REVIEW_RUN_STATE.get("error"),
                "output": _REVIEW_RUN_STATE.get("output") or ""}

    def get_daily_review(self, date):
        fp = BASE / "t_io" / "validation" / "daily_review" / f"market_review_{date}.md"
        data = {}
        jp = BASE / "t_io" / "validation" / "daily_review" / f"market_review_{date}.json"
        try:
            if jp.exists():
                data = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        try:
            if fp.exists():
                return {"text": fp.read_text(encoding="utf-8"), "exists": True, "data": data}
        except Exception:
            _swallow("gui.get_daily_review")  # 原裸 pass：计数化（P1-6），行为等价
        return {"text": "", "exists": False, "data": {}}

    def get_daily_review_list(self):
        """历史复盘日期列表（2026-08-23：存档翻看）。"""
        d = BASE / "t_io" / "validation" / "daily_review"
        dates = []
        try:
            for fp in sorted(d.glob("market_review_*.md")):
                st = fp.stem.replace("market_review_", "")
                if st and len(st) == 10:
                    dates.append(st)
        except Exception:
            _swallow("gui.get_daily_review_list")  # 原裸 pass：计数化（P1-6），行为等价
        return {"dates": dates}

    def get_sector_breadth(self, days=25, asof=None):
        """概念复盘广度/阶段（2026-10-24）。

        数据源 `stock_hunter/data/sector_breadth.json`（每日复盘入口：
        `scripts/daily_recap_ingest.py`）。供**每日复盘页的主线广度表**与
        **选股猎手的板块阶段徽章**共用同一套口径（`modules/sector_phase.py`）。
        asof 给定时按该日截断（历史复盘日期可回看当时的阶段）。
        """
        try:
            from modules.sector_phase import snapshot
            return snapshot(max_days=int(days or 25), asof=asof or None)
        except Exception as e:
            return {"error": str(e), "asof": "", "dates": [], "themes": [],
                    "ai_chain": [], "categories": {}}

    def get_theme_members(self, kind="theme", label="", date=""):
        """广度表点数字 → 当天该主题/分支/板块的涨停个股（2026-11-09 owner）。"""
        try:
            from modules.sector_phase import members_of
            return members_of(str(kind or "theme"), str(label or ""), str(date or ""))
        except Exception as e:
            return {"available": False, "error": str(e), "members": [], "count": 0}

    def get_margin_balance(self, days=30):
        """近 N 日两融余额（融资融券余额），供每日复盘两融面板（2026-08-29）。"""
        try:
            from core.market_review import fetch_margin_balance
            return fetch_margin_balance(None, days=int(days or 30))
        except Exception as e:
            return {"missing": True, "reason": str(e)[:120], "series": []}

    def get_zt_dt_history(self, days=30):
        """近 N 日涨停/跌停数（读 sentiment_daily.jsonl），供每日复盘涨停跌停面板走势图（2026-08-29）。"""
        fp = BASE / "t_io" / "logs" / "sentiment_daily.jsonl"
        try:
            rows = []
            if fp.exists():
                with open(fp, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            d = json.loads(line)
                        except Exception:
                            continue
                        if d.get("date"):
                            rows.append({"date": d["date"], "zt": d.get("zt_count"), "dt": d.get("dt_count")})
            rows.sort(key=lambda r: r["date"])
            # 按 date 去重（同一天多次生成 eod/tail 快照，保留最后一条）
            dedup = {}
            for r in rows:
                dedup[r["date"]] = r
            rows = [dedup[k] for k in sorted(dedup)]
            n = int(days) if days else 0
            return {"series": rows[-n:] if n > 0 else rows}
        except Exception:
            return {"series": []}

    # ---------- 独立配置（账户总资金+已实现亏损） ----------
    def load_portfolio_config(self):
        """读 t_io/state/accounts_config.json（独立于 holdings.json，用户更新持仓不会覆盖）。
        2026-08-30 起账户配置唯一源头为 accounts_config.json；旧 portfolio_config.json 仅作回退。"""
        fp = PORTFOLIO if PORTFOLIO.exists() else PORTFOLIO_LEGACY
        data = _load_json(fp, {})
        return _clean({
            "accounts": data.get("accounts", {}),
            "realized_loss": data.get("realized_loss", {}),
            # 2026-11-02：有符号的累计已实现（含已清仓，来自交割单台账）。
            # 之前这里**只回这两把**，`realized_pnl` 被 `_clean` 之外的白名单直接丢掉
            # ⇒ 侧栏「已实现」永远走旧口径（只数当前持仓）⇒ 恒为 0。
            "realized_pnl": data.get("realized_pnl", {}),
            "updated": data.get("_updated", ""),
        })

    def state_revision(self):
        """账户/持仓/成交台账的**版本指纹**（mtime_ns + size），供前端判断"要不要重拉面板"。

        2026-11-02 owner：「每次更新的时候要把仓位管理器、图表分析的信息都更新掉」——
        更新是通过改文件发生的（交割单台账 / holdings_manual / accounts_config），
        前端只需要一个便宜的指纹，变了就重拉受影响的面板，不用刷新整页。
        ⚠️ 用 `st_mtime_ns` 而不是秒级 `st_mtime`：同一秒内连写两次且大小相同时，
        秒级指纹不会变 ⇒ 面板静默不刷新。
        """
        out = {}
        for key, fp in (("holdings", HOLDINGS_MANUAL),
                        ("accounts", PORTFOLIO),
                        ("ledger", TRADE_HISTORY_LEDGER)):
            try:
                st = fp.stat()
                out[key] = f"{st.st_mtime_ns}-{st.st_size}"
            except OSError:
                out[key] = ""
        return out

    def load_osc_day(self, date=None):
        """每日选股记录（OSC 超跌跳空确认）：盘前候选 → 10:00 三关漏斗 → 选中 + 逐只原因。

        来源优先级：
          ① `decision_{date}.json`（2026-10-17 起由策略落盘）⇒ `source="recorded"`
          ② 否则**读时还原**（`prescreen_`/`fills_` + 策略日志 [+ 审计镜像]）⇒ `source="reconstructed"`

        ⚠️ 拿不到的字段一律返回 `None`（前端显示「未记录」），**绝不填 0** ——
           "没记录"与"确实是 0 只"是两件事。
        ⚠️ 判定漏斗各关是**独立通过数**，不是"上一关的幸存者"（见 decision.evaluate 注释）。
        ⚠️ `fills.summary.candidates` = `len(picks)`，**不是**盘前候选数，别用。
        """
        date = str(date or datetime.now().strftime("%Y-%m-%d"))
        names = _concept_names()
        rec = _load_json(OSC_BOOK / f"decision_{date}.json", None)
        pre = _load_json(OSC_BOOK / f"prescreen_{date}.json", None)
        fills = _load_json(OSC_BOOK / f"fills_{date}.json", None) or {}

        def _nm(code):
            return names.get(str(code), "")

        # 实际下单/成交（10:00 决策 ≠ 成交：可能被拒/资金不足/顺移）
        buys = {}
        try:
            for b in (fills.get("buys") or []):
                c = str(b.get("code"))
                if c:
                    buys[c] = {"status": b.get("status"), "filled_qty": b.get("filled_qty"),
                               "filled_price": b.get("filled_price"),
                               "qty_placed": b.get("qty_placed"),
                               "defer_reason": b.get("defer_reason"), "round": b.get("round")}
        except Exception:
            buys = {}

        if isinstance(rec, dict) and rec.get("stocks") is not None:
            pm = rec.get("premarket") or {}
            pre_d = (pre or {})
            cand = pre_d.get("candidates") or {}
            bd = {}
            for v in cand.values():
                if isinstance(v, dict) and v.get("board"):
                    bd[v["board"]] = bd.get(v["board"], 0) + 1
            return _clean({
                "available": True, "date": date, "source": "recorded", "partial": False,
                "missing": [],
                "premarket": {"candidates_n": pre_d.get("candidates_n"),
                              "universe": pm.get("universe") or pre_d.get("universe"),
                              "board_top_n": pm.get("board_top_n") or pre_d.get("board_top_n"),
                              "board_dist": dict(sorted(bd.items(), key=lambda kv: -kv[1])[:8])},
                "funnel": rec.get("funnel"), "reason_counts": rec.get("reason_counts"),
                "n_failures": (rec.get("funnel") or {}).get("n_failures"),
                "picks": [dict(p, name=p.get("name") or _nm(p.get("code")))
                          for p in (rec.get("picks") or [])],
                "stocks": [dict(s, name=s.get("name") or _nm(s.get("code")))
                           for s in (rec.get("stocks") or [])],
                "buys": buys,
            })

        # ── 还原：历史日（10-13~10-16）只有部分字段 ──
        lg = _osc_parse_log(date)
        n_cand = (pre or {}).get("candidates_n")
        if n_cand is None:
            n_cand = lg.get("premarket_n")
        if n_cand is None:
            n_cand = _osc_backtrace_candidates(date)     # 最后手段（28MB，带缓存）
        universe = (pre or {}).get("universe") or lg.get("universe")
        top_n = (pre or {}).get("board_top_n") or lg.get("board_top_n")

        picks = []
        if fills.get("picks"):
            picks = [{"code": str(p.get("code")), "gap": p.get("gap"),
                      "board": p.get("board", "")} for p in fills["picks"]]
        elif lg.get("picks"):
            picks = lg["picks"]
        for i, p in enumerate(picks):
            p["rank"] = i + 1
            p["status"] = "picked"
            p["reason"] = "ok"
            p["name"] = _nm(p.get("code"))

        rows = []
        for s in (fills.get("spares") or []):
            rows.append({"code": str(s.get("code")), "name": _nm(s.get("code")),
                         "board": s.get("board", ""), "gap": s.get("gap"),
                         "status": "spare", "reason": "ok"})
        for r in (lg.get("near") or []):                 # 只有当日日志记下的若干只
            rows.append({"code": r["code"], "name": r.get("name") or _nm(r["code"]),
                         "board": r.get("board", ""), "gap": r.get("gap"),
                         "status": "failed", "reason": r.get("reason_cn")})
        rows = picks + rows
        rows.sort(key=lambda r: -((r.get("gap") if r.get("gap") is not None else -1e9)))

        missing = []
        if n_cand is None:
            missing.append("盘前候选数")
        if not lg.get("funnel"):
            missing.append("10:00 判定漏斗")
        if not rows:
            missing.append("逐只原因")
        available = bool(n_cand is not None or picks or lg.get("funnel") or fills)
        return _clean({
            "available": available, "date": date,
            "source": "reconstructed" if available else "none",
            "partial": bool(missing), "missing": missing,
            "premarket": {"candidates_n": n_cand, "universe": universe,
                          "board_top_n": top_n, "board_dist": {}},
            "funnel": lg.get("funnel"),
            "reason_counts": lg.get("reason_counts"),
            "n_failures": None,
            "bars": {"got": lg.get("bars_n"), "want": lg.get("bars_want")},
            "picks": picks, "stocks": rows, "buys": buys,
        })

    def load_auto_status(self):
        """P4-3 自动盘页：读 t_io/bridge（heartbeat.json + 当日 events + KILL_SWITCH）。
        返回 heartbeat{positions/cash/index_regime/index_score} + order/fill/reject/risk 计数
        + 最新 10 条事件 + kill_switch 状态。GM 格式持仓 key 经 codec 转内部码。

        2026-10-10: 持仓成本改用 fill 流派生的加权均价（见 `_auto_fill_costs`）——引擎的
        heartbeat cost 在**加仓后不重新加权**，与券商终端对不上。"""
        hb = _load_json(BRIDGE_DIR / "heartbeat.json", {})
        out = {"heartbeat": None, "events": {"order": 0, "fill": 0, "reject": 0, "risk": 0},
               "latest": [], "kill_switch": (BRIDGE_DIR / "KILL_SWITCH").exists(),
               "bridge_dir": str(BRIDGE_DIR)}
        if hb:
            try:
                from core.market_data.codec import to_internal
            except Exception:
                to_internal = lambda g: str(g).split(".")[-1]
            # 名称源（heartbeat positions 只有 qty/cost）：
            #   NAMES 常量 → holdings_auto.json → **watchlist 概念表**（覆盖全池，2026-11-30）
            _names = dict(NAMES)
            try:
                _names.update(_concept_names())
            except Exception:
                _swallow("gui.load_auto_status.names")
            try:
                for _c, _h in (_load_json(STATE_DIR / "holdings_auto.json", {}) or {}).items():
                    if isinstance(_h, dict) and _h.get("name"):
                        _names[str(_c).split("_")[0]] = _h["name"]
            except Exception:
                _swallow("gui.load_auto_status")  # 原裸 pass：计数化（P1-6），行为等价
            derived = _auto_fill_costs()
            positions = {}
            for gk, p in (hb.get("positions", {}) or {}).items():
                try:
                    c6 = to_internal(str(gk))
                except Exception:
                    c6 = str(gk)
                pp = dict(p) if isinstance(p, dict) else {"qty": p}
                key = str(c6).split("_")[0]
                if not pp.get("name"):
                    pp["name"] = _names.get(key, "")
                # 派生均价只在「数量对得上」时采信（数量对不上说明有手工单，成本也就无从复原）
                dv = derived.get(key)
                if dv and int(pp.get("qty") or 0) == dv["qty"]:
                    pp["cost"] = dv["cost"]
                    pp["cost_src"] = "fill派生"
                else:
                    pp["cost_src"] = "引擎快照"
                # 市值/浮盈（同券商「持仓市值/浮动盈亏」口径：收盘价 × 数量 − 成本 × 数量）
                try:
                    _q = int(pp.get("qty") or 0)
                    _c = float(pp.get("cost") or 0)
                    _px = _daily_last_close(key) if _q > 0 else 0.0
                    if _px:
                        pp["last_price"] = round(_px, 3)
                        pp["market_value"] = round(_px * _q, 2)
                        pp["unreal_pnl"] = round(_px * _q - _c * _q, 2)
                except Exception:
                    _swallow("gui.load_auto_status")  # 原裸 pass：计数化（P1-6），行为等价
                positions[c6] = pp
            out["heartbeat"] = {
                "time": hb.get("time"), "bar": hb.get("bar"),
                "positions": positions, "cash": hb.get("cash"),
                "index_regime": hb.get("index_regime"), "index_score": hb.get("index_score"),
            }
        date_str = datetime.now().strftime("%Y%m%d")
        ep = BRIDGE_DIR / f"events_{date_str}.jsonl"
        # 2026-11-22 P1-7：按 (offset,size) 增量读（模式同 `poll_new_position_signals`）。
        # 原来每 10s 全量逐行 json.loads 当日 events（只为计数 + latest-10），
        # 随当日 fill 数线性恶化（10-26 P0-1 的同型模式）。
        # 文件被截断/换日（size 变小或文件名变）⇒ 全量重读重建基线。
        ev_st = getattr(self, "_auto_events_st", None)
        if ev_st is None:
            ev_st = self._auto_events_st = {
                "path": None, "offset": 0,
                "counts": {"order": 0, "fill": 0, "reject": 0, "risk": 0}, "latest": []}
        try:
            size = ep.stat().st_size if ep.exists() else 0
        except Exception:
            size = 0
        if ev_st["path"] != str(ep) or size < ev_st["offset"]:
            ev_st.update({"path": str(ep), "offset": 0,
                          "counts": {"order": 0, "fill": 0, "reject": 0, "risk": 0},
                          "latest": []})
        if size > ev_st["offset"]:
            try:
                with open(ep, "rb") as f:
                    f.seek(ev_st["offset"])
                    data = f.read()
                # 末行可能只写了一半：只消费到最后一个换行，剩下的下轮再读
                cut = data.rfind(b"\n")
                if cut >= 0:
                    ev_st["offset"] += cut + 1
                    for raw in data[:cut].split(b"\n"):
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        try:
                            e = json.loads(line)
                        except Exception:
                            continue
                        ev = e.get("event")
                        if ev in ev_st["counts"]:
                            ev_st["counts"][ev] += 1
                            ev_st["latest"].append(e)
                    ev_st["latest"] = ev_st["latest"][-10:]
            except Exception:
                _swallow("gui.load_auto_status")  # 原裸 pass：计数化（P1-6），行为等价
        out["events"] = dict(ev_st["counts"])
        out["latest"] = list(ev_st["latest"])
        return _clean(out)

    def load_sector_rotation_auto(self):
        """自动盘·板块轮动策略页（2026-12-27）：只读本地状态文件，毫秒级返回。

        数据源：t_io/state/sector_rotation_ma5/*.json + daily_kline 最新收盘价。
        与 OSC 自动盘完全独立（新掘金 ID 的独立模拟盘账户）。TTL=15s 缓存，
        js_api 线程零网络、零重算；已登记 `_TTL_REGISTRY`。
        """
        import time as _t
        c = _SROT_AUTO_CACHE
        if c.get("data") is not None and (_t.time() - float(c.get("ts") or 0.0)) < _SROT_AUTO_TTL:
            return c["data"]
        try:
            from core import sector_rotation_ui as _srui
            data = _srui.build_view()
        except Exception as _e:
            data = {"schema": "sector-rotation-auto-ui.v1", "available": False,
                    "error": "%s: %s" % (type(_e).__name__, str(_e)[:160])}
        c.update({"ts": _t.time(), "data": _clean(data)})
        return c["data"]

    def load_main_wave_auto(self):
        """自动盘·主升浪策略页：只读 t_io/state/main_wave 小 JSON，毫秒级返回。

        数据源：heartbeat/live_status/pending/slot_ledger/scan_latest/events + followup 索引。
        js_api 线程零网络、零重算；TTL=15s > auto 10s 轮询（已登记 `_TTL_REGISTRY`）。
        """
        import time as _t
        c = _MW_AUTO_CACHE
        if c.get("data") is not None and (_t.time() - float(c.get("ts") or 0.0)) < _MW_AUTO_TTL:
            return c["data"]
        try:
            from core import main_wave_ui as _mwui
            data = _mwui.build_view()
        except Exception as _e:
            data = {"schema": "main-wave-auto-ui.v1", "available": False,
                    "error": "%s: %s" % (type(_e).__name__, str(_e)[:160])}
        c.update({"ts": _t.time(), "data": _clean(data)})
        return c["data"]

    def load_main_wave_followup(self, date=None):
        """主升浪「每日后续股」：按日期读 t_io/state/main_wave/followup/{date}.json。

        用户选择日期触发（不轮询）；前端缓存 MAIN_WAVE_FOLLOWUP_CACHE_MS=60000ms，
        后端 TTL=30s <= 0.8*60s（拍内去重）。js_api 线程零网络、只读本地 JSON。
        """
        import time as _t
        d = str(date or "")[:10]
        c = _MW_FOLLOWUP_CACHE
        now = _t.time()
        if (c.get("data") is not None and c.get("date") == d
                and (now - float(c.get("ts") or 0.0)) < _MW_FOLLOWUP_TTL):
            return c["data"]
        try:
            from core import main_wave_ui as _mwui
            data = _mwui.load_followup(date=d or None)
        except Exception as _e:
            data = {"schema": "main-wave-followup.v1", "available": False,
                    "error": "%s: %s" % (type(_e).__name__, str(_e)[:160])}
        c.update({"ts": now, "date": d, "data": _clean(data)})
        return c["data"]

    def load_market_style_rotator(self, force=False, week=None):
        """自动盘「市场风格轮动器」（周度口径，2026-12-20）。

        · 16 个风格方格独立打分 0-100；按周计算（每周最后一个交易日），返回该周 top/top3/排名/周环比；
        · 后台单飞加载指数日线 + 38 板块广度 + 涨跌停宽度，算出最近 40 周快照并落盘；
        · 可选参数 `week`（如 "2026-W27"）查看历史周；默认最新一周；
        · js_api 线程只读缓存 + 毫秒级组装，零同步网络；TTL=3600s > auto 10s 轮询，
          已登记 `tests/phase3/test_architecture_guards.py::_TTL_REGISTRY`。
        """
        import time as _t
        today = datetime.now().strftime("%Y-%m-%d")
        now = _t.time()
        c = _STYLE_ROTATOR_CACHE
        with _STYLE_ROTATOR_LOCK:
            inputs = c.get("inputs")
            weekly = c.get("weekly")
            ts = float(c.get("ts") or 0.0)
            # 冷启动先尝试读上次落盘输入（首屏不空等），weekly 仍需后台现算
            if inputs is None and not c.get("disk_tried"):
                c["disk_tried"] = True
                try:
                    disk = json.loads(_STYLE_ROTATOR_INPUTS_FP.read_text(encoding="utf-8"))
                    if (isinstance(disk, dict) and isinstance(disk.get("index_series"), dict)
                            and disk.get("index_series")):
                        inputs = disk
                        c["inputs"] = inputs
                        c["date"] = disk.get("loaded_date")
                except Exception:
                    pass
            stale = bool(inputs is None or weekly is None or c.get("date") != today
                         or (now - ts) >= _STYLE_ROTATOR_TTL)
            run_bg = (stale or bool(force)) and not c.get("running")
            if run_bg:
                c["running"] = True

        if run_bg:
            def _bg():
                import time as _bt
                try:
                    from core import market_style_rotator as _msr
                    inp = _msr.load_inputs(allow_fetch=True)
                    inp["loaded_date"] = today
                    try:
                        _STYLE_ROTATOR_DIR.mkdir(parents=True, exist_ok=True)
                        tmp = _STYLE_ROTATOR_INPUTS_FP.with_suffix(".tmp")
                        tmp.write_text(json.dumps(_clean(inp), ensure_ascii=False), encoding="utf-8")
                        os.replace(tmp, _STYLE_ROTATOR_INPUTS_FP)
                    except Exception:
                        _swallow("gui.style_rotator.save_inputs")
                    weekly_res = _msr.compute_weekly_style_rotator(inp, weeks=40)
                    # 周度历史台账（week → 榜首/各风格分数/指标），保留最近 120 周
                    try:
                        if weekly_res.get("available"):
                            hist = {}
                            try:
                                old = json.loads(_STYLE_ROTATOR_HISTORY_FP.read_text(encoding="utf-8"))
                                if isinstance(old, dict):
                                    # 周度台账只保留 week 键（兼容清理旧日度试验键）
                                    hist = {k: v for k, v in old.items() if "-W" in str(k)}
                            except Exception:
                                hist = {}
                            for w in weekly_res.get("weeks") or []:
                                wk = str(w.get("week") or "")
                                if not wk:
                                    continue
                                hist[wk] = {
                                    "week": wk,
                                    "week_start": w.get("week_start"),
                                    "week_end": w.get("week_end"),
                                    "as_of": w.get("as_of"),
                                    "top": w.get("top"),
                                    "top3": w.get("top3"),
                                    "scores": w.get("scores") or {},
                                    "generated_at": _bt.strftime("%Y-%m-%d %H:%M:%S"),
                                }
                            for k in sorted(hist)[:-120]:
                                hist.pop(k, None)
                            _STYLE_ROTATOR_DIR.mkdir(parents=True, exist_ok=True)
                            tmp_h = _STYLE_ROTATOR_HISTORY_FP.with_suffix(".tmp")
                            tmp_h.write_text(json.dumps(_clean(hist), ensure_ascii=False), encoding="utf-8")
                            os.replace(tmp_h, _STYLE_ROTATOR_HISTORY_FP)
                    except Exception:
                        _swallow("gui.style_rotator.history")
                    with _STYLE_ROTATOR_LOCK:
                        c.update({"inputs": inp, "weekly": weekly_res,
                                  "ts": _bt.time(), "date": today, "error": None})
                except Exception as e:
                    with _STYLE_ROTATOR_LOCK:
                        c["error"] = f"{type(e).__name__}: {str(e)[:160]}"
                finally:
                    with _STYLE_ROTATOR_LOCK:
                        c["running"] = False
            threading.Thread(target=_bg, name="style-rotator-swr", daemon=True).start()

        with _STYLE_ROTATOR_LOCK:
            inputs = c.get("inputs")
            weekly = c.get("weekly")
            running = bool(c.get("running"))
            err = c.get("error")
            stale_disk = bool(c.get("date") != today)
        if not inputs or not weekly or not weekly.get("available"):
            return _clean({"schema": "market-style-rotator.weekly.v1", "mode": "weekly",
                           "available": False, "warming": True, "styles": [], "weeks": [],
                           "error": err or "",
                           "message": "市场风格周度指标计算中（后台加载指数/板块数据）"})
        details = weekly.get("details") or {}
        req_week = str(week).strip() if week else ""
        latest_week = str(weekly.get("week") or "")
        sel_week = req_week if (req_week and req_week in details) else latest_week
        det = dict(details.get(sel_week) or {})
        det.pop("details", None)
        # 2026-12-20 GUI 卡死优化：周摘要只下发前端下拉需要的字段（week/日期/榜首），
        # 不再把 40 周×16 风格分数/ top3 每次 10s 轮询都推过桥（39KB→~12KB）。
        weeks_summary = [{
            "week": w.get("week"), "week_start": w.get("week_start"),
            "week_end": w.get("week_end"), "as_of": w.get("as_of"),
            "top": w.get("top"),
        } for w in (weekly.get("weeks") or [])]
        det.update({
            "schema": "market-style-rotator.weekly.v1",
            "mode": "weekly",
            "update_mode": "weekly",
            "week": sel_week,
            "week_start": det.get("week_start") or next(
                (w.get("week_start") for w in weeks_summary if w.get("week") == sel_week), ""),
            "week_end": det.get("week_end") or next(
                (w.get("week_end") for w in weeks_summary if w.get("week") == sel_week), ""),
            "week_as_of": det.get("as_of"),
            "in_progress": bool(sel_week == latest_week and weekly.get("in_progress")),
            "latest_week": latest_week,
            "weeks": weeks_summary,
            "refreshing": running,
            "stale": stale_disk,
        })
        # styles 给前端渲染用：去掉内部打分明细 components（体积大且不显示）
        if isinstance(det.get("styles"), list):
            det["styles"] = [{k: v for k, v in s.items() if k != "components"}
                             for s in det["styles"]]
        if err:
            det["bg_error"] = err
        return _clean(det)

    def load_auto_pnl(self, fills_sig=None, fills_limit=None):
        """自动盘盈亏账单（2026-10-10 需求5）：按 code 用 fill.pos_after 归零切分
        「建仓→清仓」周期，汇总每周期已实现盈亏；未平仓周期用日线缓存最新收盘算浮盈。
        同一只票清仓后再次建仓 → 新周期（重新计算）。

        纯磁盘（t_io/bridge/events_*.jsonl + t_io/cache/daily_kline），零网络，SWR 缓存 120s。
        名称缺失问题一并修（holdings_auto.json → NAMES 兜底）。

        2026-11-22 P1-3：
          ① **重算 SWR 化**：TTL 到期且有旧值 ⇒ 立返旧值 + 后台单飞重算（到期那拍不再在
             pywebview 调用线程上同步压 3~5s）；无旧值（冷启动/跨天）才同步算。
          ② **流水增量瘦帧**：可选 `fills_sig`/`fills_limit`（不传 = 现状全量，其他调用方
             不受影响）。fills 是 append-only，指纹 = md5(条数 + 最新一条)；前端回传的 sig
             与当前一致 ⇒ 响应**省略 fills 字段**并带 `fills_unchanged: true`（~1MB → KB 级）；
             不一致且给了 limit ⇒ 只回**尾 limit 条**（disp_fills 已按时间倒序）+ `fills_total`。
        """
        import time as _t
        today = datetime.now().strftime("%Y-%m-%d")
        c = _AUTO_PNL_CACHE
        hit = c["data"] if (c["data"] is not None and c["date"] == today) else None
        fresh = hit is not None and (_t.time() - c["ts"] < _AUTO_PNL_TTL)
        if not fresh:
            if hit is not None:
                # SWR：有旧值 ⇒ 立返旧值 + 后台单飞重算（沿用 load_index_divergence 的模板）
                if not c.get("running"):
                    c["running"] = True

                    def _bg(_d=today):
                        try:
                            data = self._compute_auto_pnl(_d)
                            c.update({"ts": _t.time(), "date": _d, "data": data})
                        except Exception:
                            pass          # 重算失败保留旧值，下一拍再试
                        finally:
                            c["running"] = False
                    threading.Thread(target=_bg, name="auto-pnl-swr", daemon=True).start()
            else:
                # 无旧值（冷启动/跨天）⇒ 同步算（现状行为）
                try:
                    hit = self._compute_auto_pnl(today)
                except Exception as e:
                    return {"error": str(e)[:200], "stocks": [], "summary": {}}
                c.update({"ts": _t.time(), "date": today, "data": hit})
        return self._auto_pnl_trim(hit, fills_sig, fills_limit)

    @staticmethod
    def _auto_pnl_trim(data, fills_sig, fills_limit):
        """按 fills 指纹/条数瘦帧（见 load_auto_pnl ②）；两个参数都不传 ⇒ 原样返回。"""
        if data is None or "fills" not in data or (fills_sig is None and fills_limit is None):
            return data
        import hashlib as _hl
        fills = data.get("fills") or []
        # disp_fills 已按 (date,time) 倒序 ⇒ [0] 即最新一笔；append-only ⇒ 条数+末条即稳定指纹
        cur_sig = _hl.md5(repr((len(fills), fills[0] if fills else None)).encode()).hexdigest()[:16]
        if fills_sig is not None and str(fills_sig) == cur_sig:
            out = {k: v for k, v in data.items() if k != "fills"}
            out["fills_unchanged"] = True
            out["fills_sig"] = cur_sig
            out["fills_total"] = len(fills)
            return out
        out = dict(data)                        # 浅拷贝：绝不原位改写缓存里的 data
        out["fills_sig"] = cur_sig
        out["fills_total"] = len(fills)
        if fills_limit:
            try:
                out["fills"] = fills[:max(1, int(fills_limit))]
            except Exception:
                pass                            # limit 非法 ⇒ 全量（与不传参一致）
        return out

    def _compute_auto_pnl(self, today):
        """账本体（纯函数式磁盘读，无副作用）。"""
        _DAILY_CACHE_DIR = _DAILY_KLINE_DIR   # 本地常量（2026-10-11）：原 import 会连带 pandas 进首帧
        # 名称源三层（后者覆盖前者，最权威的放最后）：
        #   概念 watchlist（5382 码，最广）→ NAMES 常量 → holdings_auto.json（用户自己的名字）
        names = dict(_concept_names())
        names.update(NAMES)
        try:
            for code, h in (_load_json(STATE_DIR / "holdings_auto.json", {}) or {}).items():
                if isinstance(h, dict) and h.get("name"):
                    names[str(code).split("_")[0]] = h["name"]
        except Exception:
            _swallow("gui._compute_auto_pnl")  # 原裸 pass：计数化（P1-6），行为等价
        # 按时间序读全部 fill（跨日排序）——与 _auto_fill_costs 同源，避免两处解析漂移
        fills = _read_auto_fills()
        cost_map = _auto_fill_costs()

        # ---- 逐笔流水 + 按日累计已实现（移动加权平均成本，随时间顺序全局跑一遍）----
        # 引擎 write_fill 不带股票名/净发生金额/成交前持仓 ⇒ 读取端补齐：name 反查、
        # net 按 BUY 出金/SELL 入金、pos_after 直接用事件自带余额。
        disp_fills = []
        realized_by_date = {}
        _run = {}                                   # code -> [qty, cost_incl_fee]
        for e in fills:
            code = str(e.get("code") or "").split("_")[0]
            if not code:
                continue
            side = str(e.get("side") or "").upper()
            try:
                qty = int(e.get("qty") or 0)
                price = float(e.get("price") or 0)
                fee = float(e.get("fee") or 0)
                pos_after = int(e.get("pos_after") or 0)
            except Exception:
                continue
            amt = price * qty
            tstr = str(e.get("time") or "")
            st = _run.setdefault(code, [0, 0.0])
            if side == "BUY":
                st[0] += qty
                st[1] += amt + fee
                net = -(amt + fee)
            else:
                avg = (st[1] / st[0]) if st[0] else 0.0
                matched = min(qty, st[0])
                # 只对**配对到的那部分**计提价差。若直接写 (amt-fee) - matched*avg，
                # 卖出腿没有对应买入腿时（持仓在事件流起点之前建的）matched=0 ⇒ 整笔卖出款
                # 被当成纯利润，realized_cum 会凭空虚高。
                per = ((amt - fee) / qty) if qty else 0.0
                rl = matched * (per - avg)
                st[0] = max(0, st[0] - qty)
                st[1] = max(0.0, st[1] - matched * avg)
                if st[0] == 0:
                    st[1] = 0.0
                realized_by_date[tstr[:10]] = realized_by_date.get(tstr[:10], 0.0) + rl
                net = amt - fee
            disp_fills.append({
                "date": tstr[:10], "time": tstr[11:19], "code": code,
                "name": names.get(code, code), "side": side,
                "qty": qty, "price": round(price, 3), "amount": round(amt, 2),
                "net": round(net, 2), "fee": round(fee, 2), "pos_after": pos_after,
            })
        disp_fills.sort(key=lambda r: (r["date"], r["time"]), reverse=True)

        # 逐 code 切周期
        by_code = {}
        for e in fills:
            code = str(e.get("code") or "").split("_")[0]
            if not code:
                continue
            by_code.setdefault(code, []).append(e)

        def _last_close(code):
            fp = _DAILY_CACHE_DIR / f"{code}.json"
            try:
                rows = json.loads(fp.read_text(encoding="utf-8")).get("rows") or []
                if rows:
                    return float(rows[-1].get("close") or 0)
            except Exception:
                _swallow("gui._last_close")  # 原裸 pass：计数化（P1-6），行为等价
            return 0.0

        stocks = []
        tot_realized = 0.0
        tot_unreal = 0.0
        tot_mv = 0.0
        tot_cost = 0.0
        for code, evs in by_code.items():
            cycles = []
            cur = None
            prev_pos = 0
            for e in evs:
                side = str(e.get("side") or "").upper()
                try:
                    qty = int(e.get("qty") or 0)
                    price = float(e.get("price") or 0)
                    fee = float(e.get("fee") or 0)
                    pos_after = int(e.get("pos_after") or 0)
                except Exception:
                    continue
                if cur is None:
                    # 新周期起点。prev_pos>0 ⇒ 历史被截断（无 0 起点），标注不规整
                    cur = {"start": str(e.get("time") or "")[:10], "end": None,
                           "buy_qty": 0, "buy_amt": 0.0, "buy_fee": 0.0,
                           "sell_qty": 0, "sell_amt": 0.0, "sell_fee": 0.0,
                           "irregular": prev_pos > 0}
                if side == "BUY":
                    cur["buy_qty"] += qty
                    cur["buy_amt"] += price * qty
                    cur["buy_fee"] += fee
                elif side == "SELL":
                    cur["sell_qty"] += qty
                    cur["sell_amt"] += price * qty
                    cur["sell_fee"] += fee
                # 位置连续性护栏：pos_after 与 prev_pos ± qty 不符 ⇒ 标记 irregular
                expect = prev_pos + qty if side == "BUY" else prev_pos - qty
                if pos_after != expect:
                    cur["irregular"] = True
                prev_pos = pos_after
                if pos_after <= 0:
                    cur["end"] = str(e.get("time") or "")[:10]
                    cycles.append(cur)
                    cur = None
                    prev_pos = 0
            if cur is not None:
                cycles.append(cur)  # 未平仓（open）

            # 汇总每个周期
            last_px = _last_close(code) if any(
                c["buy_qty"] > c["sell_qty"] for c in cycles) else None
            out_cycles = []
            stock_realized = 0.0
            stock_unreal = 0.0
            stock_mv = 0.0
            stock_cost = 0.0
            open_qty_total = 0
            # 2026-10-24 owner：「自动盘根据逐步流水模仿手动盘给出每支股票的盈亏状态」
            # ⇒ 补上手动盘那张逐股表有的列：买入额/卖出额/费用/收益率/区间/现价/持仓成本
            stock_buy_amt = 0.0
            stock_sell_amt = 0.0
            stock_fees = 0.0
            _starts, _ends = [], []
            for c in cycles:
                closed = c["end"] is not None
                matched = min(c["buy_qty"], c["sell_qty"])
                unit_cost = ((c["buy_amt"] + c["buy_fee"]) / c["buy_qty"]) if c["buy_qty"] else 0.0
                realized = (c["sell_amt"] - c["sell_fee"]) - matched * unit_cost if matched else 0.0
                residual = c["buy_qty"] - c["sell_qty"]
                unreal = 0.0
                unit_disp = unit_cost
                if not closed and residual > 0:
                    px = float(last_px or 0)
                    # 在场浮盈用**券商口径成本**（fill 派生、不含手续费），与终端「浮动盈亏」
                    # 逐只对齐；派生数量对不上（有手工单）才退回本周期含费均价。
                    dv = cost_map.get(code)
                    unit_disp = dv["cost"] if (dv and dv["qty"] == residual) else unit_cost
                    remain_cost = residual * unit_disp
                    unreal = px * residual - remain_cost if px else 0.0
                    stock_unreal += unreal
                    stock_mv += px * residual
                    stock_cost += remain_cost
                    open_qty_total += residual
                stock_realized += realized
                stock_buy_amt += c["buy_amt"]
                stock_sell_amt += c["sell_amt"]
                stock_fees += c["buy_fee"] + c["sell_fee"]
                if c["start"]:
                    _starts.append(c["start"])
                _ends.append(c["end"] or today)
                cost_basis = matched * unit_cost
                out_cycles.append({
                    "start": c["start"], "end": c["end"],
                    "days": self._pnl_days(c["start"], c["end"] or today),
                    "status": "closed" if closed else "open",
                    "buy_qty": c["buy_qty"], "sell_qty": c["sell_qty"],
                    "avg_buy": round(unit_cost, 3),
                    # 在场周期的券商口径成本价（不含费）；前端「均买」优先显示它
                    "cost_price": round(unit_disp, 3) if not closed else None,
                    "avg_sell": round((c["sell_amt"] / c["sell_qty"]), 3) if c["sell_qty"] else 0,
                    "fees": round(c["buy_fee"] + c["sell_fee"], 2),
                    "realized_pnl": round(realized, 2),
                    "pnl_pct": round(realized / cost_basis * 100, 2) if cost_basis else 0,
                    "open_qty": residual if not closed else 0,
                    "last_price": round(float(last_px or 0), 3) if (not closed and last_px) else None,
                    "unreal_pnl": round(unreal, 2),
                    "irregular": bool(c.get("irregular")),
                })
            out_cycles.sort(key=lambda x: x["start"], reverse=True)
            tot_realized += stock_realized
            tot_unreal += stock_unreal
            tot_mv += stock_mv
            tot_cost += stock_cost
            _tot = stock_realized + stock_unreal
            _dv = cost_map.get(code) or {}
            stocks.append({
                "code": code,
                "name": names.get(code, code),
                "realized_pnl": round(stock_realized, 2),
                "unreal_pnl": round(stock_unreal, 2),
                "total_pnl": round(_tot, 2),
                "pnl_pct": round(_tot / stock_buy_amt * 100, 2) if stock_buy_amt else None,
                "open_qty": open_qty_total,
                "market_value": round(stock_mv, 2),
                "buy_amt": round(stock_buy_amt, 2),
                "sell_amt": round(stock_sell_amt, 2),
                "fees": round(stock_fees, 2),
                "last_price": round(float(last_px or 0), 3) if last_px else None,
                "cost_price": round(float(_dv.get("cost") or 0), 3) if _dv.get("qty") else None,
                "first": min(_starts) if _starts else "",
                "last": max(_ends) if _ends else "",
                "trades_n": len(evs),
                "round_trips": sum(1 for c in cycles if c["end"] is not None),
                "cycles": out_cycles,
            })
        stocks.sort(key=lambda s: -(s["realized_pnl"] + s["unreal_pnl"]))

        # ---- 每日账户盈亏：逐日取 heartbeat_YYYY-MM-DD.jsonl **末条**心跳 ----
        # 引擎只写「当日现金 + 收盘持仓{qty,cost}」，账户权益需配日线缓存收盘价复算。
        # 末条 = 当日收盘快照 ⇒ day_pnl 差分即当日盈亏。只读尾块，禁整文件读（见 _tail_last_json_line）。
        try:
            from core.market_data.codec import to_internal as _to_int
        except Exception:
            _to_int = lambda g: str(g).split(".")[-1]
        _close_memo = {}

        def _close_on(code, ds):
            """该 code 在 ds 当日（含）之前的最后收盘价；日线缓存无此票 → 0。"""
            if code not in _close_memo:
                m = {}
                try:
                    rows = json.loads(
                        (_DAILY_CACHE_DIR / f"{code}.json").read_text(encoding="utf-8")
                    ).get("rows") or []
                    for r in rows:
                        d0 = str(r.get("date") or "")[:10]
                        if d0:
                            m[d0] = float(r.get("close") or 0)
                except Exception:
                    _swallow("gui._close_on")  # 原裸 pass：计数化（P1-6），行为等价
                _close_memo[code] = m
            m = _close_memo[code]
            if not m:
                return 0.0
            if ds in m:
                return m[ds]
            prior = [d0 for d0 in m if d0 <= ds]
            return m[max(prior)] if prior else m[min(m)]

        # ---- 2026-11-22 口径修正：每日序列以 equity_daily 官方口径为准 ----
        # 背景：心跳末条是 14:58 冻结态（收盘后拒单解冻/资金事件不回写心跳文件），
        # 用末条现算会把「冻结现金」画成权益深坑（10-30 差 -20 万）、把入金画成暴涨
        # （10-15 +19.8 万）。equity_daily 是收盘后唯一经完整资金事件处理的净值口径
        # （equity/cash/market_value/alpha/account_ret），每日复盘 α/β 也用它。
        # 心跳口径留 hb_diff 作对照，差异 >2% 前端标注。
        _ed_map = {}
        try:
            _met_dir = BASE / "t_io" / "metrics"
            for _ef in _met_dir.glob("equity_daily_*.json"):
                try:
                    _ed = _load_json(_ef, {})
                    if isinstance(_ed, dict) and _ed.get("date"):
                        _ed_map[str(_ed["date"])] = _ed
                except Exception:
                    continue
        except Exception:
            _ed_map = {}

        _real_dates = sorted(realized_by_date)
        daily = []
        prev_equity = None
        cum_realized = 0.0
        # 2026-12-13 owner：起点提前到 08-31 —— 遍历 equity_daily 覆盖的完整日期范围，
        # 而非只遍历 heartbeat（10-14 起）。08-31~10-13 无 heartbeat 文件，equity/cash/mv
        # 直接取 equity_daily 官方口径；10-14 起 heartbeat 与 equity_daily 并存。
        _days = sorted(set(_ed_map) | {
            fp.name[len("heartbeat_"):-len(".jsonl")] for fp in BRIDGE_DIR.glob("heartbeat_*.jsonl")
        })
        for ds in _days:
            _hb_fp = BRIDGE_DIR / f"heartbeat_{ds}.jsonl"
            hb = _tail_last_json_line(_hb_fp) if _hb_fp.exists() else None
            mv = 0.0
            cost_tot = 0.0
            if hb:
                for gk, p in (hb.get("positions") or {}).items():
                    if not isinstance(p, dict):
                        continue
                    try:
                        q = int(p.get("qty") or 0)
                        cst = float(p.get("cost") or 0)
                    except Exception:
                        continue
                    if q <= 0:
                        continue
                    try:
                        c6 = str(_to_int(str(gk))).split("_")[0]
                    except Exception:
                        c6 = str(gk)
                    cost_tot += q * cst
                    mv += q * _close_on(c6, ds)
            csh = hb.get("cash") if hb else None
            equity_hb = (float(csh) if isinstance(csh, (int, float)) else 0.0) + mv
            # ---- 官方口径优先：equity_daily 是收盘后经完整资金事件处理的净值 ----
            _ed = _ed_map.get(ds) or {}
            _ed_eq = _ed.get("equity")
            equity = float(_ed_eq) if isinstance(_ed_eq, (int, float)) else (equity_hb if hb else None)
            _cash_ed = _ed.get("cash") if isinstance(_ed.get("cash"), (int, float)) else None
            _mv_ed = _ed.get("market_value") if isinstance(_ed.get("market_value"), (int, float)) else None
            cash_show = float(_cash_ed) if _cash_ed is not None else (float(csh) if isinstance(csh, (int, float)) else None)
            mv_show = float(_mv_ed) if _mv_ed is not None else mv
            # 心跳口径与官方口径的偏差（拒单解冻/入金等资金事件的量）；无心跳日无偏差
            hb_diff = round(equity_hb - equity, 2) if (hb and equity is not None) else 0.0
            # 累计已实现：把 ds（含）之前所有成交日的已实现全部算入（含无心跳的交易日）
            for d0 in _real_dates:
                if d0 <= ds:
                    cum_realized += realized_by_date[d0]
            _real_dates = [d0 for d0 in _real_dates if d0 > ds]
            day_pnl = round(equity - prev_equity, 2) if (prev_equity is not None and equity is not None) else None
            _flow = _ed.get("flow_adjust") if isinstance(_ed.get("flow_adjust"), (int, float)) else 0.0
            daily.append({
                "date": ds,
                "cash": round(cash_show, 2) if cash_show is not None else None,
                "market_value": round(mv_show, 2),
                "cost": round(cost_tot, 2),
                "equity": round(equity, 2) if equity is not None else None,
                "unreal_pnl": round(mv_show - cost_tot, 2),
                "day_pnl": day_pnl,
                "realized_cum": round(cum_realized, 2),
                # 2026-11-22：挂接官方净值序列的 α / 当日收益率 / 资金流调整（前端叠加显示）
                "alpha": _ed.get("alpha") if isinstance(_ed.get("alpha"), (int, float)) else None,
                "account_ret": _ed.get("account_ret") if isinstance(_ed.get("account_ret"), (int, float)) else None,
                "flow_adjust": round(float(_flow), 2) if _flow else 0.0,
                # 心跳 14:58 冻结态口径与官方口径的偏差；>2% 视为资金事件日（拒单解冻/入金）
                "hb_diff": hb_diff if abs(hb_diff) > 1 else 0.0,
                # 权益日间跳变 >15%（官方口径）⇒ 资金流动或记账异常，前端打标。
                "suspect": bool(day_pnl is not None and prev_equity
                                and abs(day_pnl) > 0.15 * abs(prev_equity)),
                "suspect_flow": bool(equity is not None and abs(hb_diff) > 0.02 * abs(equity)),
            })
            prev_equity = equity
        daily.sort(key=lambda r: r["date"])
        cash = None
        try:
            cash = _load_json(BRIDGE_DIR / "heartbeat.json", {}).get("cash")
        except Exception:
            _swallow("gui._compute_auto_pnl")  # 原裸 pass：计数化（P1-6），行为等价
        _cash = round(float(cash), 2) if isinstance(cash, (int, float)) else None

        # ---- 2026-11-22 owner：仿掘金绩效面板（18 项指标）----
        # 口径：equity_daily 官方序列（资金流调整后的 account_ret），rf=2% 固定。
        # 纯 Python 计算（gui.py 不引 numpy/pandas，防拖慢首帧）。掘金从 50 万建账日起算，
        # 这里从净值序列首日（prev_equity）起算，天数口径不同 ⇒ 绝对值与掘金不完全一致。
        def _perf():
            recs = [x for x in (_ed_map.get(r["date"]) for r in daily)
                    if isinstance(x, dict) and isinstance(x.get("account_ret"), (int, float))]
            recs.sort(key=lambda x: str(x.get("date")))
            n = len(recs)
            if n < 5:
                return None
            rs = [float(x["account_ret"]) for x in recs]
            bs = [float(x.get("benchmark_ret") or 0.0) for x in recs]
            TD = 244.0
            rf_y, rf_d = 0.02, 0.02 / TD

            def mean(a):
                return sum(a) / len(a) if a else 0.0

            def std(a, ddof=1):
                if len(a) <= ddof:
                    return 0.0
                m = mean(a)
                return (sum((x - m) ** 2 for x in a) / (len(a) - ddof)) ** 0.5

            cum = 1.0
            navs = []
            for r in rs:
                cum *= (1 + r)
                navs.append(cum)
            cum_ret = cum - 1
            cum_bench = 1.0
            for b in bs:
                cum_bench *= (1 + b)
            cum_bench -= 1
            peak, mdd = 1.0, 0.0
            for v in navs:
                peak = max(peak, v)
                mdd = min(mdd, v / peak - 1)
            ann = (1 + cum_ret) ** (TD / n) - 1 if cum_ret > -1 else -1.0
            vol = std(rs) * TD ** 0.5
            mb, mr = mean(bs), mean(rs)
            var_b = sum((b - mb) ** 2 for b in bs) / (len(bs) - 1) if len(bs) > 1 else 0.0
            cov_rb = sum((rs[i] - mr) * (bs[i] - mb) for i in range(n)) / (n - 1) if n > 1 else 0.0
            beta = cov_rb / var_b if var_b > 0 else None
            alpha_capm = ((mr - rf_d) - beta * (mb - rf_d)) * TD if beta is not None else None
            sd = std(rs)
            sharpe = (mr - rf_d) / sd * TD ** 0.5 if sd > 0 else None
            downs = [r for r in rs if r < 0]
            dsd = std(downs) if len(downs) > 1 else 0.0
            sortino = (mr - rf_d) / dsd * TD ** 0.5 if dsd > 0 else None
            calmar = ann / abs(mdd) if mdd < 0 else None
            ex = [rs[i] - bs[i] for i in range(n)]
            sex = std(ex)
            ir = mean(ex) / sex * TD ** 0.5 if sex > 0 else None
            treynor = (ann - rf_y) / beta if beta else None
            win = sum(1 for r in rs if r > 0) / n
            # 期初/期末与累计盈亏：序列首日 prev_equity → 末日 equity，减资金流调整
            eq0 = recs[0].get("prev_equity")
            eq1 = recs[-1].get("equity")
            flow_sum = sum(float(x.get("flow_adjust") or 0.0) for x in recs)
            fees_sum = sum(float(s.get("fees") or 0.0) for s in stocks)
            return {
                "days": n,
                "equity_start": round(float(eq0), 2) if isinstance(eq0, (int, float)) else None,
                "equity_end": round(float(eq1), 2) if isinstance(eq1, (int, float)) else None,
                "cum_pnl": round((float(eq1) - float(eq0) - flow_sum), 2)
                if isinstance(eq0, (int, float)) and isinstance(eq1, (int, float)) else None,
                "fees_total": round(fees_sum, 2),
                "cum_ret": round(cum_ret, 4),
                "cum_bench": round(cum_bench, 4),
                "excess_ret": round(cum_ret - cum_bench, 4),
                "ann_ret": round(ann, 4),
                "max_drawdown": round(mdd, 4),
                "win_rate": round(win, 4),
                "volatility": round(vol, 4),
                "alpha": round(alpha_capm, 4) if alpha_capm is not None else None,
                "beta": round(beta, 4) if beta is not None else None,
                "sharpe": round(sharpe, 2) if sharpe is not None else None,
                "sortino": round(sortino, 2) if sortino is not None else None,
                "calmar": round(calmar, 2) if calmar is not None else None,
                "info_ratio": round(ir, 2) if ir is not None else None,
                "treynor": round(treynor, 2) if treynor is not None else None,
                "risk_free": 0.02,
            }

        def _perf_safe():
            try:
                return _perf()
            except Exception:
                return None

        return _clean({
            "summary": {
                "realized_pnl": round(tot_realized, 2),
                "unreal_pnl": round(tot_unreal, 2),
                "market_value": round(tot_mv, 2),
                "cost_basis": round(tot_cost, 2),
                "cash": _cash,
                "total_assets": round((_cash or 0.0) + tot_mv, 2),
                # 2026-11-02 owner：「GUI 没有显示当日盈亏」——侧栏自动盘也加一行，
                # 直接取每日权益序列最后一天的 day_pnl（相对上一快照日的权益差）。
                "day_pnl": (daily[-1].get("day_pnl") if daily else None),
                "day_pnl_date": (daily[-1].get("date") if daily else None),
                "positions_count": len([s for s in stocks if s["open_qty"] > 0]),
                # 2026-11-22：掘金式 18 项绩效指标（equity_daily 官方口径）；
                # 指标是增强不是地基，任何异常不许拖垮账本体（隔离后降级 None）。
                "perf": _perf_safe(),
            },
            "stocks": stocks,
            "fills": disp_fills,
            "daily": daily,
        })


    def _pnl_days(self, start, end):
        try:
            d0 = datetime.strptime(str(start)[:10], "%Y-%m-%d")
            d1 = datetime.strptime(str(end)[:10], "%Y-%m-%d")
            return max(1, (d1 - d0).days + 1)
        except Exception:
            return 0

    def load_buy_confirm_pending(self):
        """人工确认闸（2026-08-30）：读 BUY_PENDING.json（引擎写）待确认买入请求 + 当日已拒绝清单，
        并从 BUY_DECISION.json 组出已应答集合（防 GUI 重启重弹）。date!=今日 → 忽略。"""
        today = datetime.now().strftime("%Y-%m-%d")
        bp = _load_json(BRIDGE_DIR / "BUY_PENDING.json", {})
        if not isinstance(bp, dict) or bp.get("date") != today:
            return {"date": today, "pending": [], "rejected_today": [], "answered": {}}
        reqs = [r for r in (bp.get("pending") or {}).values()
                if isinstance(r, dict) and r.get("code")]
        reqs.sort(key=lambda r: (r.get("request_ts") or 0))
        dec = _load_json(BRIDGE_DIR / "BUY_DECISION.json", {})
        answered = {}
        if isinstance(dec, dict):
            for code, d in (dec.get("decisions") or {}).items():
                if isinstance(d, dict) and d.get("request_id"):
                    answered[code] = d["request_id"]
        return _clean({"date": today, "pending": reqs,
                       "rejected_today": bp.get("rejected_today") or [],
                       "answered": answered})

    def respond_buy_confirm(self, code, request_id, decision):
        """人工确认闸：写用户确认/拒绝到 BUY_DECISION.json（GUI 单写者，tmp+replace 原子写）。
        引擎只消费 request_id 与内存 pending 匹配的 decision，陈旧/错配一律忽略。"""
        if decision not in ("confirm", "reject"):
            return {"ok": False, "error": "decision 必须为 confirm/reject"}
        if not code or not request_id:
            return {"ok": False, "error": "code/request_id 不能为空"}
        fp = BRIDGE_DIR / "BUY_DECISION.json"
        data = _load_json(fp, {})
        if not isinstance(data, dict) or "decisions" not in data:
            data = {"date": datetime.now().strftime("%Y-%m-%d"), "decisions": {}}
        (data.setdefault("decisions", {}))[code] = {
            "request_id": request_id, "decision": decision,
            "ts": datetime.now().timestamp()}
        data["date"] = datetime.now().strftime("%Y-%m-%d")
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            tmp = fp.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            tmp.replace(fp)
            return {"ok": True, "request_id": request_id, "decision": decision}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------- 历史成交（券商 xls/xlsx）→ 逐股盈亏台账（2026-10-10 需求3） ----------
    # 券商「历史成交」是账户维度的成交底账（各账户唯一的真实成交来源）；解析后落盘缓存，
    # 前端「图表分析」页按每只票的累计已实现盈亏出图，全站账户名也以它为准（见 _account_of）。
    # 输入统一为 xls/xlsx（各券商列序/列名不一 ⇒ 表头驱动），且**可一次选多个**文件。

    def load_accounts(self):
        """全站账户列表 —— 唯一来源是导入的历史成交台账；未导入 → 空列表。"""
        accs = _trade_history_accounts()
        return _clean({"imported": bool(accs), "accounts": accs})

    def load_trade_history(self):
        """读已导入的历史成交台账；未导入过 → {imported: False}。

        缓存里另存了合并后的原始成交行（`trades`，供下次导入增量合并），不下发前端。
        """
        d = _load_json(TRADE_HISTORY_LEDGER, None)
        if not isinstance(d, dict) or not d.get("stocks"):
            return {"imported": False}
        try:
            self._ledger_append_today(d)
        except Exception:
            _swallow("gui.load_trade_history")  # 原裸 pass：计数化（P1-6），行为等价
        try:
            self._ledger_mtd_reduction(d)       # 逐股「本月减亏额度」（2026-11-11 owner）
        except Exception:
            _swallow("gui.load_trade_history")  # 原裸 pass：计数化（P1-6），行为等价
        # 2026-12-02：旧台账没有逐股月度已实现 ⇒ 读时从 trades 补算（不落盘），
        # 供「逐股明细 → 点击看月度柱状图」立即生效。
        try:
            if d.get("trades"):
                from core.trade_history import monthly_realized_by_stock
                _ms = monthly_realized_by_stock(d["trades"])
                for _s in (d.get("stocks") or []):
                    if _s.get("monthly"):
                        continue
                    _s["monthly"] = [
                        {"month": k, "realized": round(round(v, 2), 2)}
                        for (a, c, k), v in sorted(_ms.items(), key=lambda kv: kv[0][2])
                        if a == (_s.get("account") or "") and c == (_s.get("code") or "")]
        except Exception:
            _swallow("gui.load_trade_history.monthly")
        d.pop("trades", None)                  # 原始成交行只留在磁盘里
        return _clean(d)

    def load_stock_monthly(self, code, account=""):
        """单只股票的月度盈亏（合计 = 已实现 + 浮动变动，口径见 core.trade_history）。

        2026-12-02 owner：逐股明细点击看「每月盈亏」——只算卖出腿会漏掉浮盈浮亏，
        这里用交割单成交重放 + 每月末收盘价把浮动变动也算进来；各月合计之和 = 该股合计盈亏。
        """
        base = str(code or "").split("_")[0]
        d = _load_json(TRADE_HISTORY_LEDGER, None) or {}
        trades = [t for t in (d.get("trades") or [])
                  if str(t.get("code") or "") == base
                  and (not account or str(t.get("account") or "") == str(account))]
        if not trades:
            return _clean({"available": False, "code": base, "account": account, "months": []})
        try:
            from core.trade_history import monthly_pnl_for_stock, daily_close_on
            months = monthly_pnl_for_stock(trades, lambda day: daily_close_on(base, day))
        except Exception as e:
            return _clean({"available": False, "code": base, "account": account,
                           "months": [], "error": f"{type(e).__name__}: {str(e)[:160]}"})
        return _clean({"available": True, "code": base, "account": account, "months": months})

    @staticmethod
    def _ledger_mtd_reduction(d) -> None:
        """给每只票加 `mtd_reduction` = 当前合计盈亏 − **上月末最后一个交易日**的合计盈亏。

        2026-11-11 owner：「逐股明细中增加一列：本月减亏额度」。
        口径：合计 = 已实现 + 浮动（与表内「合计」同源）；正 = 本月减亏/改善，负 = 本月增亏/恶化。
        上月末的逐股盈亏用同一套 `build_ledger` 重放（同一移动加权成本口径）：
          · 只取 baseline 日（含）之前的成交；
          · 浮动用该股 baseline 日收盘价（`daily_close_on`，零网络）。
        当天值来自 `stocks[].total_pnl`（`_ledger_append_today` 已把它刷到最新收盘）。
        """
        trades = d.get("trades") or []
        if not trades:
            return
        from core.trade_history import build_ledger, daily_close_on
        from core.position_builder import _DAILY_CACHE_DIR

        # 上一个月末的**交易日**：用 000001 日线缓存当交易日历（排除周末/节假日）
        now = datetime.now()
        cur_y, cur_m = now.year, now.month
        prev_y, prev_m = (cur_y - 1, 12) if cur_m == 1 else (cur_y, cur_m - 1)
        prev_end = f"{prev_y:04d}-{prev_m:02d}-31"
        try:
            rows = json.loads((_DAILY_CACHE_DIR / "000001.json").read_text(encoding="utf-8")).get("rows") or []
            cal = sorted({str(r.get("date"))[:10] for r in rows if r.get("date")})
        except Exception:
            cal = []
        base = max((x for x in cal if x <= prev_end), default="")
        if not base:
            return

        sub = [t for t in trades if str(t.get("date") or "")[:10] <= base]
        led0 = build_ledger(sub, price_fn=lambda c: daily_close_on(c, base))
        base_map = {(s.get("account") or "", s.get("code")): float(s.get("total_pnl") or 0.0)
                    for s in (led0.get("stocks") or [])}
        for s in d.get("stocks") or []:
            key = (s.get("account") or "", s.get("code"))
            cur = float(s.get("total_pnl") or 0.0)
            base_v = base_map.get(key, 0.0)
            s["mtd_reduction"] = round(cur - base_v, 2)
            s["mtd_base"] = base
            # 2026-12-08：把上月末的合计盈亏**存下来** ⇒ 前端用实时价重算 `total_pnl` 后
            # 仍能重算「本月减亏额度」（否则只能看着旧值）。
            s["mtd_base_pnl"] = round(base_v, 2)

        # 2026-12-24 owner：「最近两个月由亏转盈」逐股特殊标记。
        # 基线 = 两个月前当天（含）之前最近交易日；与上月末 `mtd_base_pnl` 一起交给前端：
        # 当前合计 >=0 且 两个月前或上月末基线 <0 ⇒ 最近两个月内由亏转盈。
        # （前端实时价 overlay 会改 total_pnl，所以判定放前端、基线留这里。）
        try:
            from core.trade_history import months_back, stock_pnl_snapshot
            base2 = max((x for x in cal if x <= months_back(now.date(), 2).isoformat()),
                        default="")
            if base2:
                base2_map = stock_pnl_snapshot(
                    trades, base2, lambda c: daily_close_on(c, base2))
                for s in d.get("stocks") or []:
                    key = (s.get("account") or "", s.get("code"))
                    s["turn2_base"] = base2
                    s["turn2_base_pnl"] = round(base2_map.get(key, 0.0), 2)
        except Exception:
            _swallow("gui.load_trade_history.turn2")

    @staticmethod
    def _ledger_eod_target(now):
        """返回本地交易日历中最近一个已完成交易日；盘中不借用未完成的当日 bar。"""
        cutoff = (now.date() if now.strftime("%H:%M") >= "15:00"
                  else now.date() - timedelta(days=1))
        try:
            from core.position_builder import _DAILY_CACHE_DIR
            rows = json.loads((_DAILY_CACHE_DIR / "000001.json").read_text(
                encoding="utf-8")).get("rows") or []
            days = sorted({str(r.get("date"))[:10] for r in rows if r.get("date")})
        except Exception:
            _swallow("gui._ledger_eod_target")
            return None
        eligible = [day for day in days if day <= cutoff.isoformat()]
        return eligible[-1] if eligible else None

    @staticmethod
    def _ledger_append_today(d, now=None):
        """给没有成交的最近交易日补累计曲线点，周末也能回补上一个交易日。

        `cum`/`cum_all` 原始序列只覆盖成交日；没有新成交时，已实现和累计买入不变，
        但持仓浮动会随已完成交易日的收盘价变化。目标日由本地指数交易日历决定：
        盘中最多取上一交易日，收盘后/周末/节假日取最近已完成交易日。
        补点 `today_est` 为兼容前端的既有字段，真实价格日另存 `price_date`。

        2026-12-08 owner：「导入最新交割单后，盈亏没跟着最新股价走」。分两段：
        ① **浮动刷新**每次都做（日线缓存最后一根；与 data_through 无关）；
        ② 补点仍只在台账未覆盖 target 时做（盘中不补今日点）。
        """
        now = now or datetime.now()
        target = Api._ledger_eod_target(now)
        cum, cum_all = d.get("cum") or [], d.get("cum_all") or []
        if not target or not cum or not cum_all:
            return
        # ── ① 浮动刷新：与补点**解耦**（2026-12-08）──
        # 原来 `thru >= target` 就整体 return ⇒ 导入的台账已覆盖目标日时，浮动永远停在
        # 导入那一刻（盘中价格再走也不动；收盘后也不刷新）。现在每次都按日线缓存**最后
        # 一行**重算在场持仓：盘中是当日 forming 根（≈最新价），收盘后即当日收盘。
        # 更实时的盘中价由前端用 10s `state.quotes` 再叠一层（见 app.js `_thLiveOverlay`）。
        try:
            from core.trade_history import daily_last_close
            _acc_u, _acc_mv, _acc_b = {}, {}, {}
            _stocks = d.get("stocks") or []
            # 2026-12-08 owner：「拓维的盈亏还是不对」。券商 App 的「参考盈亏」= 实持股数 ×
            # (现价 − **券商摊薄成本**)，只算**当前持仓段**（清仓后再买会重置）；台账的
            # 「已实现」是全历史。两者既不能相加也不能互相替换（券商的摊薄成本里已经包含
            # 本段的已实现，直接拿来当成本基数会重复计算），所以这里**并排**再给一组券商
            # 口径：`pos_qty / pos_cost / pos_gap / broker_pnl`。
            # 数据源 = 持仓截图对账过的 holdings_manual.json（qty/base 的唯一写入源）。
            _hm = _load_json(HOLDINGS_MANUAL, {})
            _hold_ok = (isinstance(_hm, dict) and bool(_hm)
                        and len({str(x.get("account") or "") for x in _stocks}) == 1)
            for s in _stocks:
                q = int(s.get("open_qty") or 0)
                hq, hc = 0, 0.0
                if _hold_ok:
                    _h = _hm.get(str(s.get("code") or ""))
                    if isinstance(_h, dict):
                        try:
                            hq = int(float(_h.get("qty") or 0))
                            hc = float(_h.get("cost") or 0.0)
                        except Exception:
                            hq, hc = 0, 0.0
                px = daily_last_close(s.get("code")) if (q > 0 or hq > 0) else None
                if q > 0 and px and px > 0:
                    s["last_price"] = round(float(px), 3)
                    s["market_value"] = round(float(px) * q, 2)
                    s["unrealized"] = round(s["market_value"] - float(s.get("cost_basis") or 0), 2)
                    # 合计含「其他收支」（股息/补扣），与券商「期间盈亏」同口径（2026-12-08）
                    s["total_pnl"] = round(float(s.get("realized") or 0) + s["unrealized"]
                                           + float(s.get("misc") or 0), 2)
                if hq > 0 and hc > 0:
                    _hp = float(px) if (px and px > 0) else float(s.get("last_price") or 0)
                    s["pos_qty"] = hq
                    s["pos_cost"] = round(hc, 4)
                    s["pos_gap"] = hq - q          # >0：有成交还没导入（如当日买入）
                    if _hp > 0:
                        s["broker_pnl"] = round(_hp * hq - hc * hq, 2)
                if q <= 0:
                    # 已清仓：合计 = 已实现 + 其他收支（股息/补扣）。旧台账落盘时还没把 misc
                    # 并进 total_pnl，这里读时补算一次（纯算术、零成本），不必等重导。
                    try:
                        s["total_pnl"] = round(float(s.get("realized") or 0)
                                               + float(s.get("unrealized") or 0)
                                               + float(s.get("misc") or 0), 2)
                    except Exception:
                        _swallow("gui._ledger_append_today.closed")
                    continue
                a = s.get("account") or ""
                _acc_u[a] = _acc_u.get(a, 0.0) + float(s.get("unrealized") or 0)
                _acc_mv[a] = _acc_mv.get(a, 0.0) + float(s.get("market_value") or 0)
                if s.get("broker_pnl") is not None:
                    _acc_b[a] = _acc_b.get(a, 0.0) + float(s["broker_pnl"])
            # 账户级「其他收支」按**逐股求和**（旧台账的账户行没存 misc，不能依赖它）
            _acc_m = {}
            for s in _stocks:
                _a = s.get("account") or ""
                _acc_m[_a] = _acc_m.get(_a, 0.0) + float(s.get("misc") or 0)
            for a in d.get("accounts") or []:
                k = a.get("account") or ""
                if k in _acc_u:
                    a["unrealized"] = round(_acc_u[k], 2)
                    a["market_value"] = round(_acc_mv[k], 2)
                    a["misc"] = round(_acc_m.get(k, 0.0), 2)
                    a["total_pnl"] = round(float(a.get("realized") or 0) + a["unrealized"]
                                           + a["misc"], 2)
                    _buy = float(a.get("buy_amt") or 0)
                    if _buy:
                        a["total_pct"] = round(a["total_pnl"] / _buy * 100.0, 3)
                # 券商口径的持仓盈亏（= 券商 App 账户页的「持仓盈亏」）；未对账的账户不给
                if k in _acc_b:
                    a["broker_pnl"] = round(_acc_b[k], 2)
            if _acc_u:
                d["total_unrealized"] = round(sum(_acc_u.values()), 2)
            d["total_pnl"] = round(float(d.get("total_realized") or 0.0)
                                   + float(d.get("total_unrealized") or 0.0)
                                   + float(d.get("total_misc") or 0.0), 2)
        except Exception:
            _swallow("gui._ledger_append_today")
        # ── ② 补点：仅在台账还没覆盖 target 时（保持「盘中不补今日点」原语义）──
        thru = str(d.get("data_through") or "")
        if not thru or thru >= target:
            return
        unreal_by_acc = {}
        for s in d.get("stocks") or []:
            a = s.get("account") or ""
            unreal_by_acc[a] = unreal_by_acc.get(a, 0.0) + float(s.get("unrealized") or 0.0)
        last_by_acc = {}
        for e in cum:
            last_by_acc[e.get("account")] = e
        for a, e in last_by_acc.items():
            if str(e.get("date") or "") >= target:
                continue
            total = round(float(e.get("cum_realized") or 0.0) + unreal_by_acc.get(a, 0.0), 2)
            buy = float(e.get("cum_buy") or 0.0)
            cum.append({"account": a, "date": target,
                        "cum_realized": e.get("cum_realized"), "cum_buy": e.get("cum_buy"),
                        "pct": e.get("pct"), "cum_total": total,
                        "pct_total": round(total / buy * 100.0, 3) if buy else None,
                        "today_est": True, "price_date": target})
        e = cum_all[-1]
        if str(e.get("date") or "") < target:
            total = round(float(d.get("total_realized") or 0.0)
                          + float(d.get("total_unrealized") or 0.0), 2)
            buy = float(e.get("cum_buy") or 0.0)
            cum_all.append({"date": target,
                            "cum_realized": d.get("total_realized"), "cum_buy": e.get("cum_buy"),
                            "pct": (round(float(d.get("total_realized") or 0.0) / buy * 100.0, 3)
                                    if buy else None),
                            "cum_total": total,
                            "pct_total": round(total / buy * 100.0, 3) if buy else None,
                            "delta_total": round(total - float(e.get("cum_total") or 0.0), 2),
                            "today_est": True, "price_date": target})
        if cum_all:
            d["curve_through"] = str(cum_all[-1].get("date") or "")

    def import_trade_history(self, path=None):
        """导入历史成交（xls/xlsx/伪-xls/PDF）：path 为空 → 弹系统文件选择器（**可多选**）。

        `path` 可为单个路径字符串或路径列表（CLI/测试用）。**增量导入**：与上一次已落盘的
        成交行合并去重后再跑台账——券商是「每期一份」，日常只导新那几天，不能把老数据冲掉。
        """
        return self._import_trade_files(path)

    def import_trade_statement(self, path=None, account=None):
        """「添加历史交割单」（2026-12-08 owner）：把**另一个资金账号**/另一种导出并进同一本台账。

        与「导入历史成交」的区别只有账户归属：
          · 文件里有资金账号列 ⇒ 照它归户（多账户各自建账）；
          · PDF 交割单没有账户列 ⇒ 先返回 `needs_account`，由前端问清账户名后带 `account`
            再调一次（否则会被旧启发式并进主账户，或兜底成 table/交割单 这类假账户）。
        之后与增量导入完全同一条链：合并去重 → 重跑台账 → 落盘 → 回写 accounts_config，
        账户汇总/做T/累计曲线自动按多账户重算。
        """
        return self._import_trade_files(path, statement=True, account=account)

    def _import_trade_files(self, path=None, statement=False, account=None):
        """导入/追加成交文件的公共实现（见上面两个公开入口的 docstring）。"""
        src = path
        if not src:
            try:
                import webview
                wins = getattr(webview, "windows", None) or []
                if not wins:
                    return {"imported": False, "error": "窗口未就绪，稍后重试"}
                # pywebview 6.x 无模块级 create_file_dialog，须走 Window 实例
                picked = wins[0].create_file_dialog(
                    webview.OPEN_DIALOG, allow_multiple=True,
                    file_types=("交割单 (*.xls;*.xlsx;*.pdf)", "Excel (*.xls;*.xlsx)",
                                "PDF (*.pdf)", "所有文件 (*.*)"))
                if not picked:
                    return {"imported": False, "cancelled": True}
                src = picked
            except Exception as e:
                return {"imported": False, "error": f"打开文件选择器失败: {e}"}
        paths = [src] if isinstance(src, (str, Path)) else list(src)
        fps = [Path(str(p)) for p in paths]
        missing = [str(p) for p in fps if not p.exists()]
        if missing:
            return {"imported": False, "error": f"文件不存在: {missing[0]}"}
        # 增量导入：把上一次落盘的成交行一起送进去合并（只导新那几天也不能把历史冲掉）
        prev = _load_json(TRADE_HISTORY_LEDGER, None)
        prev_trades = (prev or {}).get("trades") if isinstance(prev, dict) else None
        prev_through = (prev or {}).get("data_through") if isinstance(prev, dict) else None
        # 旧台账的来源（没记过就当「历史成交」导的）—— 决定全量重导替换哪一份流水
        prev_source = ((prev or {}).get("import_mode") or "history") \
            if isinstance(prev, dict) else "history"
        existing_accs = sorted({str(t.get("account") or "").strip()
                                for t in (prev_trades or [])} - {""})
        # 「添加历史交割单」：它与「历史成交」**互为补充、同属一个账户** ⇒ 台账只有一个账户时
        # 直接并进去，不问账户名。只有「没有账户列 + 台账里 0 个或多个账户」才需要前端问。
        if statement and not str(account or "").strip():
            if len(existing_accs) == 1:
                account = existing_accs[0]
            else:
                try:
                    from core.trade_history import trades_of as _trades_of, _is_generic_account_name
                    _no_acc = False
                    for _p in fps:
                        try:
                            _rows = _trades_of(_p)
                        except Exception:
                            continue                  # 解析失败交给下面的 build 报错
                        if _rows and not any((t.get("account") or "").strip() for t in _rows):
                            _no_acc = True
                            break
                    if _no_acc:
                        _stem = os.path.splitext(fps[0].name)[0]
                        return {"imported": False, "needs_account": True,
                                "files": [str(p) for p in fps],
                                "choices": existing_accs,
                                "suggest": "" if _is_generic_account_name(_stem) else _stem,
                                "message": "这份文件没有资金账号列，请指定它属于哪个账户"}
                except Exception:
                    _swallow("gui.import_trade_statement.probe")
        try:
            from core.trade_history import build_from_files
            led = build_from_files(fps, prev_trades=prev_trades, account=account,
                                   source=("statement" if statement else "history"),
                                   prev_source=prev_source)
        except Exception as e:
            return {"imported": False, "error": f"解析失败: {str(e)[:200]}"}
        if not led.get("stocks"):
            detail = "；".join((led.get("parse_warnings") or [])[:3])
            return {"imported": False,
                    "error": "未解析到任何成交记录（确认是券商历史成交，且含「成交日期/证券代码/操作」列）"
                             + (f"：{detail}" if detail else "")}
        # 「记忆已导入到哪一天」：台账本身就是记忆（data_through = 覆盖到的最后交易日），
        # 下次导入应导该日**之后**的成交。重复导入旧文件时 advanced=False，前端据此提示。
        end = (led.get("range") or {}).get("end")
        led["imported"] = True
        led["data_through"] = end
        led["prev_data_through"] = prev_through
        led["advanced"] = bool(end and (not prev_through or end > prev_through))
        # 记住最后一次导入的来源：下次给旧台账补 `_src`（互为补充的两份不能互相覆盖）
        led["import_mode"] = "statement" if statement else "history"
        if statement:
            # 追加交割单：全局 data_through 可能被主账户占着，按「成交总数是否增加」判新增
            _prev_n = int(((prev or {}).get("range") or {}).get("n_trades") or 0) \
                if isinstance(prev, dict) else 0
            _new_n = int((led.get("range") or {}).get("n_trades") or 0)
            led["advanced"] = bool(_new_n > _prev_n or led["advanced"])
        srcs = led.get("sources") or [p.name for p in fps]
        led["source"] = " + ".join(srcs) if len(srcs) > 1 else (srcs[0] if srcs else "")
        led["imported_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 保存时间也落进台账（导入响应/后续加载都能显示"状态已保存"）
        led["saved_at"] = led["imported_at"]
        # 2026-12-02 owner：「加载最新交割单后更新所有的盈亏信息」——
        # ① 台账补到最近已完成交易日（浮动/合计跟当日收盘）；
        # ② 把台账的有符号已实现写回 accounts_config.realized_pnl（侧栏/账户汇总的单一来源）。
        try:
            self._ledger_append_today(led)
        except Exception:
            _swallow("gui.import_trade_history.append")
        try:
            TRADE_HISTORY_LEDGER.parent.mkdir(parents=True, exist_ok=True)
            tmp = TRADE_HISTORY_LEDGER.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(led, f, ensure_ascii=False)
            tmp.replace(TRADE_HISTORY_LEDGER)
        except Exception as e:
            return {"imported": False, "error": f"写缓存失败: {str(e)[:200]}"}
        try:
            _rp = {}
            for _s in (led.get("stocks") or []):
                _c = str(_s.get("code") or "")
                if _c:
                    _rp[_c] = round(_rp.get(_c, 0.0) + float(_s.get("realized") or 0.0), 2)
            if _rp:
                _acc = _load_json(PORTFOLIO, {}) or {}
                _acc["realized_pnl"] = _rp
                _rng = led.get("range") or {}
                _acc["_updated"] = (
                    f"{datetime.now():%Y-%m-%d %H:%M} 导入历史成交后按台账更新"
                    f"（{_rng.get('start')}~{_rng.get('end')}，{_rng.get('n_trades')} 笔）")
                PORTFOLIO.parent.mkdir(parents=True, exist_ok=True)
                _tmp = PORTFOLIO.with_suffix(".tmp")
                with open(_tmp, "w", encoding="utf-8") as f:
                    json.dump(_acc, f, ensure_ascii=False, indent=1)
                _tmp.replace(PORTFOLIO)
        except Exception:
            _swallow("gui.import_trade_history.realized")
                # 2026-12-02 owner：「更新后要保存最新状态」——把**导入后的全套状态**落一份快照，
        # 台账/账户配置/手动持仓/自动持仓各拷一份 + manifest；只保留最近 20 份。
        # 这样即使后续误操作或次日增量导入出问题，也能回到这次导入后的状态。
        try:
            _snap = _save_import_snapshot(led)
            led["snapshot_dir"] = _snap
        except Exception:
            _swallow("gui.import_trade_history.snapshot")
        _ACCT_MAP_CACHE.update({"ts": 0.0, "map": {}})   # 账户名以新台账为准，立即失效重算
        led.pop("trades", None)                          # 原始成交行只落盘，不下发前端
        return _clean(led)

    def _parse_log_line(self, line):
        """HH:MM:SS [LEVEL] msg  →  {t, level, msg}。"""
        t, level, msg = "", "", line
        try:
            if len(line) >= 8 and line[2] == ":" and line[5] == ":":
                t = line[:8]
                rest = line[8:].strip()
                if rest.startswith("[") and "]" in rest:
                    level, msg = rest[1:rest.index("]")], rest[rest.index("]") + 1:].strip()
                else:
                    msg = rest
        except Exception:
            _swallow("gui._parse_log_line")  # 原裸 pass：计数化（P1-6），行为等价
        return {"t": t, "level": level, "msg": msg,
                "key": Api._is_key_line(line)}


    def _is_key_line(line):
        for w in Api.KEY_LINE_WORDS:
            if w in line:
                return True
        for w in Api.NOISE_LINE_WORDS:
            if w in line:
                return False
        return False

    # ---------- 盘中实时载荷（仅今天） ----------
    def load_live(self, date):
        """decision_trace 尾部 + intraday_state + 大盘盘中尾部。"""
        _GUI_HB["ts"] = _time_mod.time()   # 10s 轮询打点
        out = {"signals": [], "intraday_state": {}}

        fp = TRACES / f"decision_trace_{date}.jsonl"
        if fp.exists():
            # P0-1：尾部读（默认尾 512KB），不再整文件逐行 json.loads；
            # 尾块 HOLD ≥20 条时与全量读结果完全一致，否则内部自动回退全量读。
            rows = _tail_decision_rows(fp)
            # 取尾部：非 HOLD 优先 + 近阈 HOLD（差 5 分内）+ 普通 HOLD 补足到 20
            non_hold = [r for r in rows if r.get("decision") not in ("HOLD", None)]
            near_hold = [
                r for r in rows if r.get("decision") == "HOLD"
                and ((r.get("buy_score") or 0) >= (r.get("buy_threshold") or 99) - 5
                     or (r.get("sell_score") or 0) >= (r.get("sell_threshold") or 99) - 5)
            ]
            tail = (non_hold + near_hold + [r for r in rows if r.get("decision") == "HOLD"])[-20:]
            def _sig(r):
                bs = r.get("buy_score") or 0; ss = r.get("sell_score") or 0
                bt = r.get("buy_threshold") or 99; st = r.get("sell_threshold") or 99
                near = r.get("decision") == "HOLD" and (bs >= bt - 5 or ss >= st - 5)
                sw = r.get("swing_meta") or {}
                reason = r.get("decision_reason")
                if r.get("decision") == "HOLD" and sw.get("wait"):
                    reason = sw.get("wait")
                return {
                    "scan_time": r.get("scan_time"), "code": r.get("code"),
                    "name": r.get("name"), "price": r.get("price"),
                    "buy_score": bs, "sell_score": ss, "decision": r.get("decision"),
                    "reason": reason,
                    "swing_meta": sw,
                    "buy_threshold": bt, "sell_threshold": st,
                    "near": near,
                }
            out["signals"] = [_sig(r) for r in tail]

        out["intraday_state"] = _load_json(INTRADAY_STATE, {})
        # 2026-10-10: 「今日盘中 S」图表下线 ⇒ 删掉这里的 market_intraday。它每次 10s 轮询都要
        # 解析整个 index_regime_{date}.jsonl（50~220KB / 约 4400 行）且**跑在主线程**，
        # 是纯浪费。（跨日 S 图已随「概览仪表盘 / 大盘趋势」一并下线。）
        return _clean(out)

    # ---------- 建仓/加仓信号增量轮询 ----------
    def poll_new_position_signals(self, date):
        """增量读 position_builder，返回新增 signal（scan_type=intraday）。
        in_holdings=true → 加仓，false → 建仓。首次/切日期/轮转只建基线。"""
        out = {"signals": [], "baseline": True}
        fp = TRACES / f"position_builder_{date}.jsonl"
        if not fp.exists():
            self._pos["date"] = None
            self._pos["offset"] = 0
            self._pos["seen"] = set()
            return out
        try:
            size = fp.stat().st_size
        except Exception:
            return out

        st = self._pos
        if st["date"] != date or size < st["offset"]:
            st["date"] = date
            st["offset"] = size
            st["seen"] = set()
            return out
        if size <= st["offset"]:
            return {"signals": [], "baseline": False}

        try:
            with open(fp, encoding="utf-8", errors="replace") as f:
                f.seek(st["offset"])
                data = f.read()
        except Exception:
            return out
        st["offset"] = size
        out["baseline"] = False

        for line in data.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("scan_type") != "intraday" or r.get("verdict") != "signal":
                continue
            key = (r.get("scan_time"), r.get("code"))
            if key in st["seen"]:
                continue
            st["seen"].add(key)
            in_hold = bool(r.get("in_holdings"))
            out["signals"].append({
                "scan_time": r.get("scan_time"),
                "code": r.get("code"), "name": r.get("name"),
                "price": r.get("price"),
                "composite_score": r.get("composite_score"),
                "verdict": r.get("verdict"),
                "in_holdings": in_hold,
                "type": "加仓" if in_hold else "建仓",
                "suggested_qty": (r.get("position") or {}).get("suggested_qty")
                    if isinstance(r.get("position"), dict) else r.get("suggested_qty"),
                "suggested_price": (r.get("position") or {}).get("suggested_price")
                    if isinstance(r.get("position"), dict) else r.get("suggested_price"),
            })
        return _clean(out)

    # ---------- 建仓股池增删 ----------
    def search_stock(self, query):
        """按代码或名称模糊搜索股票。返回匹配列表（最多10条）。"""
        import urllib.request as _ur, os as _os
        for _k in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                   "ALL_PROXY", "all_proxy"]:
            _os.environ.pop(_k, None)
        _os.environ["NO_PROXY"] = "*"
        query = (query or "").strip()
        if not query:
            return {"results": []}
        results = []
        # 1. 精确代码: provider 快照直查（名称；竞价/快照专用腾讯，gm 无中文名）
        if query.isdigit() and len(query) == 6:
            try:
                from core.market_data.tencent_provider import TencentProvider
                snap = TencentProvider().snapshot_auction([query])
                if query in snap and snap[query].get("name"):
                    results.append({"code": query, "name": snap[query]["name"]})
            except Exception:
                _swallow("gui.search_stock")  # 原裸 pass：计数化（P1-6），行为等价
        # 2. 名称模糊: 从 watchlist_concept.json 匹配（{code: {name,...}} 或 list）
        if not results:
            try:
                jy = _load_json(HUNTER_DIR / "watchlist_concept.json", {})
                if isinstance(jy, dict):
                    for code, info in jy.items():
                        name = str(info.get("名称", "") if isinstance(info, dict) else "")
                        if query in name or query in code:
                            results.append({"code": code, "name": name})
                            if len(results) >= 10:
                                break
                elif isinstance(jy, list):
                    for s in jy[:800]:
                        code = str(s.get("代码", ""))
                        name = str(s.get("名称", ""))
                        if query in name or query in code:
                            results.append({"code": code, "name": name})
                            if len(results) >= 10:
                                break
            except Exception:
                _swallow("gui.search_stock")  # 原裸 pass：计数化（P1-6），行为等价
        return _clean({"results": results})

    # ---------- 异常监控池（2026-10-22 owner）----------
    # 「建仓信号扫描」下面的手动自选监控表：搜索代码/名称加入、逐行可删。
    # 数据来源与建仓表/猎手**同一真源**（`_hunter_build_conformance` → `core.build_decision`），
    # 只读本地日线缓存 ⇒ 零网络，单只 ~0.1s（有 (code,date,regime,mtime) 缓存，重复更便宜）。
    _ABN_FP = STATE_DIR / "abnormal_pool.json"

    def _abn_read(self):
        d = _load_json(self._ABN_FP, {})
        st = (d or {}).get("stocks") if isinstance(d, dict) else None
        return st if isinstance(st, dict) else {}

    def _abn_write(self, stocks):
        try:
            self._ABN_FP.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._ABN_FP.with_suffix(".tmp")
            tmp.write_text(json.dumps({"stocks": stocks, "updated_at":
                                       datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._ABN_FP)
            return True
        except Exception:
            return False

    def abnormal_pool_add(self, text):
        """按 6 位代码或名称加入异常监控池。名称在概念表中模糊匹配，唯一才加。"""
        t = str(text or "").strip()
        if not t:
            return {"ok": False, "error": "请输入代码或名称"}
        names = _concept_names()
        code = t if (len(t) == 6 and t.isdigit()) else ""
        if not code:
            hits = [c for c, n in names.items() if str(n) == t] or                    [c for c, n in names.items() if t in str(n)]
            if not hits:
                return {"ok": False, "error": f"没找到「{t}」（概念表里没有）"}
            if len(hits) > 1:
                return {"ok": False, "error": f"「{t}」匹配到多只，请输入完整代码："
                                              + "、".join(hits[:8])}
            code = hits[0]
        stocks = self._abn_read()
        if code in stocks:
            return {"ok": True, "code": code, "already": True}
        stocks[code] = {"name": names.get(code) or code,
                        "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        return {"ok": self._abn_write(stocks), "code": code}

    def abnormal_pool_remove(self, code):
        stocks = self._abn_read()
        c = str(code or "").split("_")[0]
        if c in stocks:
            stocks.pop(c, None)
        return {"ok": self._abn_write(stocks), "code": c}

    def abnormal_pool_set_reason(self, code, text):
        """手动写/改**涨停原因**（2026-10-22 owner）。

        只存人写的这一行字，不参与任何判定；行情/判定仍走 build_decision。
        `text` 传空串 = 清空。
        """
        c = str(code or "").split("_")[0]
        stocks = self._abn_read()
        if c not in stocks:
            return {"ok": False, "error": "该票不在异常监控池里"}
        e = stocks[c] if isinstance(stocks.get(c), dict) else {"name": c}
        txt = str(text if text is not None else "").strip()
        if txt:
            e["reason"] = txt[:120]              # 一句话就够，防误贴长文
        else:
            e.pop("reason", None)
        e["reason_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if txt else ""
        stocks[c] = e
        return {"ok": self._abn_write(stocks), "code": c, "reason": txt[:120]}

    def abnormal_pool_add_limitup(self, date=None):
        """把某个交易日的**全部涨停股**累加进异常监控池（2026-11-03 owner）。

        口径（2026-11-15 owner「用同花顺的股票数量」+ 一票多日）：
          · **累加**：已存在的票不删、不改名、不动手动填的涨停原因；只是补上「涨停日+连板数」；
          · **一票多日**：同一只票多日涨停**各记一个事件**（存 `limit_dates`），不再被「更晚日期」吞掉；
          · **标注**：每只按日写 `board`（1=首板、2=二板…），前端显示 首板/2板/3板；
          · **数据源**：①同花顺涨停聚焦（全市场口径，最多）→ ②猎手当日 market CSV → ③韭研复盘名单。
          · **板数精修**：同花顺只给首板/非首板下界 ⇒ 猎手 CSV「连板天数」> 韭研「N天M板」> 东财 `lbc`（真连板数）> 同花顺下界。

        返回 {ok, date, total, added, updated, unchanged, pool, source}；该日三源皆空时 ok=False。
        """
        d = str(date or datetime.now().strftime("%Y-%m-%d"))[:10]
        # 数据源优先级（2026-11-15）：同花顺（全市场，11-02 实测 125 只）优先于猎手概念池（79）。
        lst = _limitup_from_ths(d)
        src = "ths"
        if not lst:
            fp = _market_csv_fp(d)
            if fp is None:
                return {"ok": False, "error": "日期格式应为 YYYY-MM-DD"}
            lst = _limitup_from_market_csv(fp)
            src = "market"
        if not lst:
            # 2026-11-03 实报：主循环当天没落 market_YYYYMMDD.csv，但复盘已入库 ⇒ 用复盘名单兜底
            lst = _limitup_from_recap(d)
            src = "recap"
        if not lst:
            try:
                fp = _market_csv_fp(d)
                ds = sorted(p.stem.replace("market_", "") for p in fp.parent.glob("market_*.csv"))
            except Exception:
                ds = []
            near = "、".join(ds[-8:]) if ds else "（无）"
            return {"ok": False, "date": d,
                    "error": f"{d} 既没有同花顺涨停池、没有市场快照（market_{d.replace('-', '')}.csv），"
                             f"复盘库里也没有这天的成员。可用市场快照：{near}"}
        names = _concept_names()
        stocks = self._abn_read()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 以「数据日期」为准（周末补跑的 market_20261031.csv 实际装的是 10-30 行情）
        data_date = next((r.get("data_date") for r in lst if r.get("data_date")), "") or d
        data_date = str(data_date)[:10]
        # 板数精修（2026-11-15 owner「同花顺数量 → 东财板数 → 猎手/韭研精修」）：
        # 同花顺只给「首板/非首板」下界 ⇒ 猎手 CSV「连板天数」、韭研「N天M板」、东财 `lbc`
        # 都更准，按 猎手 CSV > 韭研 > 东财 > 同花顺下界 覆盖（src=="market" 时 lst 本身即 CSV）。
        if src != "market":
            try:
                _csv_fp = _market_csv_fp(d)
                _csv_map = {r["code"]: r["board"]
                            for r in _limitup_from_market_csv(_csv_fp)} if _csv_fp else {}
            except Exception:
                _csv_map = {}
            try:
                _recap_map = {r["code"]: r["board"] for r in _limitup_from_recap(d)}
            except Exception:
                _recap_map = {}
            try:
                _em_map = _limitup_from_em(d)
            except Exception:
                _em_map = {}
            for r in lst:
                if r["code"] in _csv_map:
                    r["board"] = _csv_map[r["code"]]
                elif r["code"] in _recap_map:
                    r["board"] = _recap_map[r["code"]]
                elif r["code"] in _em_map:
                    r["board"] = _em_map[r["code"]]
        # 复盘来源没有「涨停价」⇒ 按昨收 × 涨跌停比例推算，供后续算涨停时间
        if src == "recap":
            for r in lst:
                if not r.get("limit_price"):
                    r["limit_price"] = self._limit_price_guess(r["code"], data_date)
        added = updated = unchanged = 0
        for r in lst:
            c = r["code"]
            e = stocks.get(c)
            if isinstance(e, dict):
                dates = _abn_limit_dates(e)
                cur = dates.get(data_date)
                if cur is not None and int(cur.get("board") or 0) == r["board"]:
                    unchanged += 1          # 该日已记、板数没变 ⇒ 不动
                    continue
                ev = {"board": r["board"], "time": "", "sealed": None, "time_gran": ""}
                if cur is not None:         # 该日已有（板数变）⇒ 保留已算的涨停时间
                    ev["time"] = cur.get("time") or ""
                    ev["sealed"] = cur.get("sealed")
                    ev["time_gran"] = cur.get("time_gran") or ""
                dates[data_date] = ev
                e["limit_dates"] = dates
                e["limit_at"] = now
                stocks[c] = _abn_sync_limit_legacy(e)
                updated += 1
            else:
                stocks[c] = _abn_sync_limit_legacy({
                    "name": names.get(c) or r["name"] or c,
                    "added_at": now,
                    "added_from": f"limitup:{data_date}",
                    "limit_dates": {data_date: {"board": r["board"], "time": "",
                                                "sealed": None, "time_gran": ""}},
                    "limit_at": now})
                added += 1
        # 涨停时间（2026-11-03 owner）：用通达信本地 1 分钟线算「首次触及涨停价」的时刻。
        # 只补空值（已有时间不重算；要重算点「⏱ 补涨停时间」）。读不到就留空并回传覆盖日期。
        price_map = {r["code"]: (r.get("limit_price") or 0) for r in lst}
        tdx_last, time_filled = "", 0
        for r in lst:
            c = r["code"]
            e = stocks.get(c)
            if not isinstance(e, dict):
                continue
            dates = _abn_limit_dates(e)
            ev = dates.get(data_date)
            if not ev or ev.get("time"):
                continue
            tstr, sealed, last_date = self._tdx_first_limit_time(c, data_date, price_map.get(c, 0))
            if last_date and last_date > tdx_last:
                tdx_last = last_date
            if tstr:
                ev["time"] = tstr
                if sealed is not None:
                    ev["sealed"] = bool(sealed)
                ev["time_gran"] = "1m"
                dates[data_date] = ev
                e["limit_dates"] = dates
                _abn_sync_limit_legacy(e)
                time_filled += 1
        ok = self._abn_write(stocks)
        out = {"ok": ok, "date": data_date, "requested": d, "total": len(lst),
               "source": src,
               "added": added, "updated": updated, "unchanged": unchanged,
               "pool": len(stocks), "time_filled": time_filled, "tdx_last": tdx_last}
        if src == "recap":
            out["note"] = (f"{d} 的市场快照尚未生成（猎手今天还没跑扫描），"
                           f"已用**概念复盘名单**兜底（{len(lst)} 只；板数取「N天M板」的 M）")
        elif src == "ths" and data_date == d:
            out["note"] = (f"已用**同花顺全市场涨停池**（{len(lst)} 只，含概念池外的票）。"
                           f"板数以 猎手快照/复盘/东财连板数 精修")
        elif data_date != d:
            out["note"] = f"所选 {d} 的快照实际是 {data_date} 的行情（周末补跑），已按 {data_date} 计板数"
        if tdx_last and tdx_last < data_date:
            out["time_note"] = (f"通达信 1 分钟线只到 {tdx_last}；在通达信「盘后数据下载」"
                                f"勾选 1 分钟线更新后，点「⏱ 补涨停时间」重算")
        return out

    def abnormal_pool_fill_limit_times(self, date=None):
        """给池内票补算「首次涨停时间」（通达信 1 分钟线；2026-11-03 owner）。

        · 只补 `limit_time` 为空的（已有时间不动）；
        · `date` 为空 = 所有带 `limit_date` 的票；给定日期 = 只补那一天的；
        · 涨停价取自当日 `market_YYYYMMDD.csv` 的「涨停价」列。
        返回 {ok, date, filled, missing, tdx_last, note?}
        """
        stocks = self._abn_read()
        d0 = str(date or "")[:10]
        # 2026-11-03 实报：日期框默认是「今天」(11-03)，而池里那批是 11-02 涨停的 ⇒ 一只都
        # 匹配不上、看起来"补了没变化"。这里**自动退回池里最近的涨停日**并在 note 里说明。
        # 一票多日（2026-11-15）：事件日期来自 `limit_dates`（含旧单字段迁移）。
        _dated = [dd for e in stocks.values() if isinstance(e, dict)
                  for dd in _abn_limit_dates(e)]
        _requested, _auto = d0, False
        if d0 and _dated and not any(d == d0 for d in _dated):
            d0 = max(_dated)
            _auto = True
        price_cache = {}
        tdx_last, filled, from_tx = "", 0, 0
        todo = []            # TDX 没覆盖的票 → 交给腾讯分钟线兜底
        for c, e in stocks.items():
            if not isinstance(e, dict):
                continue
            dates = _abn_limit_dates(e)
            changed = False
            for dd, ev in dates.items():
                if not dd or (d0 and dd != d0):
                    continue
                if ev.get("time"):
                    continue
                if dd not in price_cache:
                    fp = _market_csv_fp(dd)
                    price_cache[dd] = ({r["code"]: (r.get("limit_price") or 0)
                                        for r in _limitup_from_market_csv(fp)} if fp else {})
                # 市场快照里没有这只（复盘/同花顺兜底进来的）⇒ 按昨收推算涨停价
                lp = price_cache[dd].get(c, 0) or self._limit_price_guess(c, dd)
                tstr, sealed, last_date = self._tdx_first_limit_time(c, dd, lp)
                if last_date and last_date > tdx_last:
                    tdx_last = last_date
                if tstr:
                    ev["time"] = tstr
                    ev["time_gran"] = "1m"
                    if sealed is not None:
                        ev["sealed"] = bool(sealed)
                    changed = True
                    filled += 1
                else:
                    todo.append((c, dd, lp))
            if changed:
                e["limit_dates"] = dates
                _abn_sync_limit_legacy(e)
        # 腾讯分钟线兜底（2026-11-03 owner 实报「补时间没变化」：本机通达信只到 10-14，
        # 而 11-02 的票可以用腾讯 m1/m5 拿回来）。并发 6 路，80 只约 3~8 秒；结果进进程缓存。
        if todo:
            from concurrent.futures import ThreadPoolExecutor

            def _tx_one(it):
                try:
                    return it, self._tencent_limit_time(it[0], it[1], it[2])
                except Exception:
                    return it, ("", None, "")

            try:
                with ThreadPoolExecutor(max_workers=6, thread_name_prefix="tx-limit") as ex:
                    for (c, _d, _lp), (tstr, sealed, gran) in ex.map(_tx_one, todo):
                        e = stocks.get(c)
                        if not isinstance(e, dict):
                            continue
                        dates = _abn_limit_dates(e)
                        ev = dates.get(_d)
                        if not ev or ev.get("time"):
                            continue
                        if tstr:
                            ev["time"] = tstr
                            ev["time_gran"] = gran or ""
                            if sealed is not None:
                                ev["sealed"] = bool(sealed)
                            e["limit_dates"] = dates
                            _abn_sync_limit_legacy(e)
                            filled += 1
                            from_tx += 1
            except Exception:
                _swallow("gui.abnormal_pool_fill_limit_times")  # 原裸 pass：计数化（P1-6），行为等价
        missing = len(todo) - from_tx
        ok = self._abn_write(stocks)
        out = {"ok": ok, "date": d0, "requested": _requested, "auto": _auto,
               "filled": filled, "missing": missing,
               "from_tx": from_tx, "tdx_last": tdx_last,
               "with_limit": len(_dated)}
        notes = []
        if _auto:
            notes.append(f"所选 {_requested} 池里没有涨停票，已按最近的 {d0} 补算")
        if missing:
            tips = []
            if tdx_last:
                tips.append(f"通达信 1 分钟线只到 {tdx_last}")
            tips.append("腾讯分钟线只覆盖最近约 14 个交易日")
            notes.append("；".join(tips) + "。更早的日期需在通达信「盘后数据下载」勾选 1 分钟线后再补")
        if notes:
            out["note"] = "；".join(notes)
        return out

    def _limitup_phase_rows(self, codes, names, date):
        """池表每只票算「涨停阶段」标签（2026-11-15 owner：按时期分类，找介入点）。

        纯组织、零网络，读本地日线缓存 `t_io/cache/daily_kline`（与 `_hunter_build_conformance`
        同一份档）。独立于 conformance 预算：后者分批算、可能 pending，阶段必须首拍就有。
        结果按 (code, date, mtime) 缓存——日线档 append-only，盘中阶段只看已收盘的最后一根，
        mtime 不变就复用（省 60s 全刷的 ~0.7s 重复解析）。
        """
        from core.limitup_phase import limitup_phase
        out = {}
        _d = str(date or "")
        for c in codes:
            _c6 = str(c).split("_")[0]
            try:
                _fp = _DAILY_KLINE_DIR / f"{_c6}.json"
                _key = (_c6, _d, _fp.stat().st_mtime)
                with _LIMITUP_PHASE_LOCK:
                    _hit = _LIMITUP_PHASE_CACHE.get(_key)
                if _hit is not None:
                    out[c] = _hit
                    continue
                _rows = json.loads(_fp.read_text(encoding="utf-8")).get("rows", [])
            except Exception:
                _rows = []
                _key = None
            _ph = limitup_phase(_rows, _d, code=_c6, name=names.get(c) or "")
            if _key is not None:
                with _LIMITUP_PHASE_LOCK:
                    if len(_LIMITUP_PHASE_CACHE) > 20000:
                        _LIMITUP_PHASE_CACHE.clear()
                    _LIMITUP_PHASE_CACHE[_key] = _ph
            out[c] = _ph
        return out

    def _pool_rows(self, stocks, date, note, src_fp=None):
        """「建仓表同款」行构造 —— **异常监控池 / 避风港湾共用**（两表的列与样式必须一模一样）。

        `stocks`: {code: {name, added_at, reason?, ...}}；`note`: 表尾那句说明。
        `src_fp`: 池子状态档路径（指纹失效用；不传则只按 30s TTL 过期）。
        行字段刻意做成**建仓表的形状**（verdict/composite_score/conditions/…），
        前端直接复用同一套单元格渲染（色阶、圆点、阶段徽章），不另写一份样式。

        ⚠️ 外层这层只做**缓存读 + 单飞调度**（2026-11-22 P1-1 整表 SWR 化，语义见
        `_POOL_ROWS_MEM` 注释）：整表算一次在池子 571 只时要 30~50s，而前端在 pending>0
        时每 15s 就来一发；原来每发都同步重算，慢日志 avg 6.6s / max 84s。现在重算挪
        后台线程（`_POOL_ROWS_RUN` 单飞，防并发羊群），请求路径只读缓存。真正的行构造在
        `_pool_rows_compute`。
        """
        date = str(date or datetime.now().strftime("%Y-%m-%d"))
        codes = list(stocks.keys())
        if not codes:
            return _clean({"has_data": True, "date": date, "rows": [], "counts": {},
                           "cond_labels": COND_LABELS, "note": "", "pending": 0})
        import hashlib
        key = (date, hashlib.md5(",".join(sorted(codes)).encode()).hexdigest()[:12])
        # 输入文件指纹 (mtime,size)：池子被改（加票/删票/改理由）⇒ 立即判过期触发后台重算，
        # 不等 30s TTL。文件读不到 ⇒ fp=None，退化成纯 TTL 语义。
        fp = None
        if src_fp is not None:
            try:
                _st = src_fp.stat()
                fp = (_st.st_mtime, _st.st_size)
            except OSError:
                fp = None
        now = _time_mod.time()
        with _POOL_ROWS_LOCK:
            ent = _POOL_ROWS_MEM.get(key)
            if (ent is not None and (now - ent.get("ts", 0.0)) < _POOL_ROWS_TTL
                    and (fp is None or ent.get("fp") == fp)):
                return ent["payload"]                       # ① 新鲜直返
            # 2026-11-30：阈值 24 → **6**。避风港湾涨到 18 只后，编辑触发这条同步重算，
            # 而重算要和风向标/标签的后台预抢 `_BG_PANDAS_SEM`，实测把 js_api 拖到 120s
            # （前端报「load_shelter_pool 超时 120000ms」）。现在只有 ≤6 只的手动小池
            # 同步（单测语义不变），其余走 SWR：先回旧值 + 后台单飞，前端 15s 轮询补齐。
            if (ent is not None and fp is not None and ent.get("fp") != fp
                    and len(codes) <= 6 and key not in _POOL_ROWS_RUN):
                # ②小池（≤24 只，如避风港湾/手动池）**池子被改**（加票/删票/改涨停原因）
                #   ⇒ 同步重算，保证"改完立刻看到"（2026-11-24：P1-1 的纯 SWR 会让这类
                #   编辑最多滞后 30s；单测 test_set_and_read_back 等 4 例也因此挂红）。
                #   大池（异常监控池 646 只）仍走下面的 SWR：冷/热算一次 43s，绝不能堵 js_api。
                _POOL_ROWS_RUN.add(key)
                try:
                    payload = self._pool_rows_compute(stocks, date, note)
                    if len(_POOL_ROWS_MEM) > 8:
                        _POOL_ROWS_MEM.clear()
                    _POOL_ROWS_MEM[key] = {"payload": payload,
                                           "ts": _time_mod.time(), "fp": fp}
                    return payload
                finally:
                    _POOL_ROWS_RUN.discard(key)
            if ent is not None and key not in _POOL_ROWS_RUN:
                # ② 过期/指纹变但有旧值 ⇒ 立返旧值，后台单飞重算（SWR）
                _POOL_ROWS_RUN.add(key)

                def _bg(_stocks=stocks, _date=date, _note=note, _key=key, _fp=fp):
                    try:
                        payload = self._pool_rows_compute(_stocks, _date, _note)
                        with _POOL_ROWS_LOCK:
                            if len(_POOL_ROWS_MEM) > 8:
                                _POOL_ROWS_MEM.clear()
                            _POOL_ROWS_MEM[_key] = {"payload": payload,
                                                    "ts": _time_mod.time(), "fp": _fp}
                    except Exception:
                        pass                                # 下轮轮询再试，旧值继续兜底
                    finally:
                        with _POOL_ROWS_LOCK:
                            _POOL_ROWS_RUN.discard(_key)
                threading.Thread(target=_bg, daemon=True, name="pool-rows-swr").start()
            if ent is not None:
                return ent["payload"]
            # ③ 无旧值（首次/池子刚增删且无缓存）：**不再同步算**。
            #    2026-11-24 实测：异常监控池 646 只冷算 **43s**，在 pywebview 串行队列里
            #    把后面所有 js_api 一起堵死（期间 hunter_progress/beacon 全部 10s+）。
            #    改为后台单飞算、本拍回 warming；前端按 pending/warming 15s 短轮询自取。
            if ent is None and _POOL_ROWS_SYNC_COLD:
                # 测试/离线工具路径：同步算（生产不走这里）
                _POOL_ROWS_RUN.add(key)
                try:
                    payload = self._pool_rows_compute(stocks, date, note)
                    if len(_POOL_ROWS_MEM) > 8:
                        _POOL_ROWS_MEM.clear()
                    _POOL_ROWS_MEM[key] = {"payload": payload,
                                           "ts": _time_mod.time(), "fp": fp}
                    return payload
                finally:
                    _POOL_ROWS_RUN.discard(key)
            if key not in _POOL_ROWS_RUN:
                # 2026-12-02 修死锁：原实现在**持 `_POOL_ROWS_LOCK` 的状态下** `join(1.2)`
                # 等后台线程，而后台线程算完第一件事就是抢同一把锁 ⇒ 实测 `load_abnormal_pool`
                # / `load_shelter_pool` 永久卡死（py-spy: _pool_rows + pool-rows-cold 互相等锁，
                # 60s 超时退出）。⇒ 小池（≤6）直接同步算（不建线程）；大池后台算、**不 join**，
                # 本拍回 warming 由前端 15s 轮询取。
                if len(codes) <= 6:
                    _POOL_ROWS_RUN.add(key)
                    try:
                        payload = self._pool_rows_compute(stocks, date, note)
                        if len(_POOL_ROWS_MEM) > 8:
                            _POOL_ROWS_MEM.clear()
                        _POOL_ROWS_MEM[key] = {"payload": payload,
                                               "ts": _time_mod.time(), "fp": fp}
                        return payload
                    finally:
                        _POOL_ROWS_RUN.discard(key)
                _POOL_ROWS_RUN.add(key)

                def _bg_cold(_stocks=stocks, _date=date, _note=note, _key=key, _fp=fp):
                    try:
                        payload = self._pool_rows_compute(_stocks, _date, _note)
                        with _POOL_ROWS_LOCK:
                            if len(_POOL_ROWS_MEM) > 8:
                                _POOL_ROWS_MEM.clear()
                            _POOL_ROWS_MEM[_key] = {"payload": payload,
                                                    "ts": _time_mod.time(), "fp": _fp}
                    except Exception:
                        pass
                    finally:
                        with _POOL_ROWS_LOCK:
                            _POOL_ROWS_RUN.discard(_key)
                threading.Thread(target=_bg_cold, daemon=True,
                                 name="pool-rows-cold").start()
        return _clean({"has_data": True, "date": date, "rows": [], "counts": {},
                       "cond_labels": COND_LABELS, "note": note, "pending": 0,
                       "warming": True})

    def _pool_rows_compute(self, stocks, date, note):
        """`_pool_rows` 的实算部分（见上）。"""
        codes = list(stocks.keys())
        # 2026-11-03：池子变大后一次冷算会卡住 js_api ⇒ 分批（已算的复用，新算每拍 ≤24 只）
        conf = {}
        _pending = 0
        try:
            _calc_codes, _pending = self._pool_conformance_budgeted(codes, date)
            conf = self._hunter_build_conformance(_calc_codes, date) or {}
        except Exception:
            conf = {}
        # 技术标签（2026-10-23 owner：「异常监控池没有显示技术标签」）—— 与建仓表**同一来源**
        # `load_stock_tags_batch`（命中缓存即时返回；冷启动是"起后台算 + 立即返空"，前端轮询自填）。
        # ⚠️ 不要挪到后台线程里取：那会把**空 tags** 钉进缓存（见 `_beacon_enrich` 的注释）。
        # ⚠️ **offline=True**（批量视图铁律，同风向标 7896 行）：这张是**展示表**，若走在线路径
        #    每只都会 `_trend30_trend` → GM（池子 max_workers=1，串行）⇒ 18 只排满 GM，
        #    把 K 线/指数/成交额等**真正需要实时的**调用全堵在后面（2026-10-23 GUI 卡顿排查）。
        try:
            _tags_map = (self.load_stock_tags_batch(codes, offline=True, date=date) or {}).get("tags") or {}
        except Exception:
            _tags_map = {}
        names = _concept_names()
        # 涨停阶段（2026-11-15 owner：按时期分类）——独立于 conformance 预算，首拍就有。
        try:
            _phase_map = self._limitup_phase_rows(codes, names, date)
        except Exception:
            _phase_map = {}
        # 涨停题材（2026-11-15 owner：按题材分类）——手工分类（owner 逐一归类）优先，
        # 韭研复盘 sector_breadth 兜底；两份都纯本地、零网络。
        try:
            _theme_idx = _limitup_theme_index()
        except Exception:
            _theme_idx = {}
        try:
            _manual_idx = _limitup_manual_theme_index()
        except Exception:
            _manual_idx = {}

        def _limit_theme(code, dd):
            return (_manual_idx.get(dd) or {}).get(code) \
                or (_theme_idx.get(dd) or {}).get(code) or ""

        rows = []
        for c in codes:
            meta = stocks.get(c) or {}
            k = conf.get(c) or {}
            _nm = meta.get("name") or names.get(c) or c
            _events = _abn_limit_dates(meta)
            # 一票多日（2026-11-15）：同一只票每个涨停日各出一行；没涨停事件的（纯手动）出一行空日期。
            _event_items = sorted(_events.items(), key=lambda kv: kv[0], reverse=True) \
                if _events else [(("", {"board": 0, "time": "", "sealed": None, "time_gran": ""}))]
            _reason = meta.get("reason") or ""
            _reason_at = meta.get("reason_at") or ""
            _added_at = meta.get("added_at") or ""
            _ph = _phase_map.get(c) or {"phase": "无数据", "board": 0, "gap": None, "rebound": False}
            _tags = ((_tags_map.get(c) or {}).get("tags") or [])
            _dev365 = (_tags_map.get(c) or {}).get("dev365")
            _bias5 = (_tags_map.get(c) or {}).get("bias5")
            _up30 = (_tags_map.get(c) or {}).get("up30")
            _up30_prev = (_tags_map.get(c) or {}).get("up30_prev")
            _chg5 = (_tags_map.get(c) or {}).get("chg5")
            for _ld, _ev in _event_items:
                _ld10 = str(_ld)[:10]
                rows.append({
                    "code": c,
                    "name": _nm,
                    "added_at": _added_at,
                    # 手动写的涨停原因（owner 2026-10-22）：只展示，不参与判定
                    "reason_manual": _reason,
                    "reason_at": _reason_at,
                    # 涨停累加（2026-11-03 owner）：1=首板、2=二板…；0/空 = 不是按涨停加进来的
                    "limit_board": int(_ev.get("board") or 0),
                    "limit_date": _ld10,
                    # 涨停题材（手工分类优先，韭研复盘 section 兜底；都不在=空，前端归「其他」）
                    "limit_theme": _limit_theme(c, _ld10),
                    # 涨停时间（通达信 1 分钟线首个触及涨停价的分钟）；sealed=收盘是否仍封板
                    "limit_time": _ev.get("time") or "",
                    "limit_time_gran": _ev.get("time_gran") or "",
                    "limit_sealed": _ev.get("sealed"),
                    # 涨停阶段（2026-11-15）：连板中/反包/今日首板/断板D+1/断板回踩/断板走远…
                    "limitup_phase": _ph,
                    # 技术标签（空数组 = 后台还在批算，前端显示 ⏳ 标签 并按 15s 轮询补）
                    "tags": _tags,
                    "dev365": _dev365,
                    "bias5": _bias5,
                    "up30": _up30,
                    "up30_prev": _up30_prev,
                    "chg5": _chg5,
                    # —— 以下与建仓表同名列同义 ——
                    "verdict": k.get("verdict") or ("insufficient_data" if not k else "pending"),
                    "composite_score": int(k.get("score") or 0),
                    "score_ceiling": int(k.get("score_ceiling") or 100),
                    "signal_reachable": bool(k.get("signal_reachable", False)),
                    "conditions": k.get("conds") or {},
                    "timing": None,
                    "timing_features": {"above_ma5": k.get("above_ma5"),
                                        "above_ma20": k.get("above_ma20")},
                    "build_stage": k.get("stage"), "build_stage_slope20": k.get("stage_slope20"),
                    # 与建仓表「通过 X/3」同口径：t_regime + t_trend + t_drawdown 三条
                    "build_met": int(k.get("met") or 0) if k else None,
                    "build_above_ma20": k.get("above_ma20"),
                    "build_above_ma5": k.get("above_ma5"),
                    "build_ma5_prev4_sum": k.get("ma5_prev4_sum"),
                    "build_reason": k.get("reason") or "",
                    "pool": "manual",
                    "in_holdings": False,
                    "scan_time": "",
                    "_scans": 0,
                    "_has_conf": bool(k),
                })
        # 当日「均线回站」+ 突破时刻（2026-10-23 owner，三张表同源）
        try:
            self._attach_ma_reclaim(rows, date)
        except Exception:
            _swallow("gui._pool_rows_compute")  # 原裸 pass：计数化（P1-6），行为等价
        # 排序（2026-11-03 owner：「太多了很乱，按时间的顺序显示」）：
        #   · 有涨停日期的票在前（**新日期在前**），再按**首次涨停时间**升序；
        #   · 没算到时间的排在当日末尾（"99:99"），板数高的靠前，最后按代码稳定排序；
        #   · 池里一张涨停票都没有（纯手动池）⇒ 退回原来的「按得分降序」。
        def _limit_key(r):
            # 2026-11-15：先按阶段分组（连板中→反包→今日首板→断板D+1→回踩→走远），
            # 组内再按涨停日期新→旧、涨停时间、板数降序、代码稳定排序。
            from core.limitup_phase import PHASE_ORDER
            _ph = ((r.get("limitup_phase") or {}).get("phase")) or "无数据"
            _ord = PHASE_ORDER.get(_ph, PHASE_ORDER["无数据"])
            d = str(r.get("limit_date") or "")
            dn = int(d.replace("-", "")) if d else 0
            return (_ord, -dn, str(r.get("limit_time") or "99:99"),
                    -int(r.get("limit_board") or 0), str(r.get("code") or ""))
        if any(str(r.get("limit_date") or "") for r in rows):
            rows.sort(key=_limit_key)
        else:
            rows.sort(key=lambda r: -int(r.get("composite_score") or 0))
        return _clean({"has_data": True, "date": date, "rows": rows,
                       "counts": {"total": len(rows)},
                       "pending": int(_pending or 0),
                       "cond_labels": COND_LABELS,
                       "note": note})

    # ---------- 重点关注标记（2026-10-31 owner）----------
    # 五个表（持仓 30min 体检 / 建仓信号扫描 / 异常监控池 / 避风港湾 / 选股猎手）每行一个
    # 星标按钮，点一下变紫、再点取消。**只是人工标记**，不参与任何判定/排序/推送。
    # 存 `t_io/state/focus_stocks.json`（跨进程、跨重启）。
    def load_focus_codes(self):
        """重点关注代码表（前端启动时拉一次；星标按它渲染）。

        `codes` 保持旧形状（列表）；`items` 给前端做**颜色深浅**：
          {code: {"src": "manual|weekly_macd:red|…", "ago": 距最近一次翻红几周(可空), "at": …}}
        """
        with _FOCUS_LOCK:
            d = _focus_load()
        items = {}
        for c, v in (d.get("codes") or {}).items():
            vv = v if isinstance(v, dict) else {}
            it = {"src": str(vv.get("src") or "manual"),
                  "ago": vv.get("ago"), "at": vv.get("at") or ""}
            # 2026-12-17：周线/月线轮巡可同时命中同一只票 —— 主标（src/ago）
            # 之外另存 monthly 嵌套标（月线 logo 与周线星标并存，互不覆盖）。
            if isinstance(vv.get("monthly"), dict):
                mv = vv["monthly"]
                it["monthly"] = {"src": str(mv.get("src") or "monthly_macd"),
                                 "ago": mv.get("ago"), "at": mv.get("at") or ""}
            items[str(c)] = it
        return _clean({"codes": sorted(items.keys()), "items": items,
                       "updated_at": d.get("updated_at") or ""})

    def toggle_focus(self, code):
        """切换某只票的重点关注标记 → {code, on, codes}。幂等、线程安全、原子落盘。"""
        c = str(code).split("_")[0][:6]
        if not c:
            return _clean({"error": "empty code"})
        with _FOCUS_LOCK:
            d = _focus_load()
            codes = d.setdefault("codes", {})
            if c in codes:
                codes.pop(c, None)
                on = False
            else:
                codes[c] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
                on = True
            d["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _focus_save(d)
        return _clean({"code": c, "on": on, "codes": sorted(codes.keys())})

    # ---------- 选股猎手「手动标红加粗」（2026-11-09 owner）----------
    # 猎手每行一个「标红」按钮：点一下该股代码+名称变红加粗、再点取消。
    # 与紫色★独立；只影响显示。落 `t_io/state/hunter_red_marks.json` ⇒
    # 猎手重跑 / 页面重载 / GUI 重启后仍在（localStorage 只当首屏缓存）。
    def load_red_marks(self):
        """标红代码表（前端启动时拉一次）→ {codes: [...]}。"""
        with _REDMARK_LOCK:
            d = _redmark_load()
        return _clean({"codes": sorted(str(c) for c in (d.get("codes") or [])),
                       "updated_at": d.get("updated_at") or ""})

    def toggle_red_mark(self, code):
        """切换某只票的标红状态 → {code, on, codes}。幂等、线程安全、原子落盘。"""
        c = str(code).split("_")[0][:6]
        if not c:
            return _clean({"error": "empty code"})
        with _REDMARK_LOCK:
            d = _redmark_load()
            codes = {str(x) for x in (d.get("codes") or [])}
            if c in codes:
                codes.discard(c)
                on = False
            else:
                codes.add(c)
                on = True
            d["codes"] = sorted(codes)
            d["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _redmark_save(d)
        return _clean({"code": c, "on": on, "codes": sorted(codes)})

    # ---------- 周线 MACD 翻红 · 全池轮巡（2026-10-31 owner）----------
    def start_weekly_macd_scan(self, codes=None, mode="red"):
        """一键轮巡：所有（概念）板块的票算周线 MACD，翻红的自动标重点（紫色）。

        只加不删；已在关注里的票跳过（不重复计数）。**后台线程**跑，接口立即返回；
        前端轮询 `weekly_macd_status()` 拿进度/结果。零网络（只读本地日线缓存）。
        """
        with _WM_LOCK:
            if _WM_SCAN["running"]:
                return _clean({"started": False, "running": True,
                               "done": _WM_SCAN["done"], "total": _WM_SCAN["total"]})
            pool = codes
            if not pool:
                try:
                    wl = _load_json(BASE / "stock_hunter" / "watchlist_concept.json", {}) or {}
                    pool = [c for c, e in wl.items()
                            if isinstance(e, dict) and str(c)[:1].isdigit()
                            and (e.get("category") or e.get("category1"))]
                except Exception:
                    pool = []
            pool = [str(c).split("_")[0] for c in dict.fromkeys(pool or [])]
            _mode = str(mode or "red").lower()
            if _mode not in ("red", "flip", "recent", "recent4", "recent8"):
                _mode = "red"
            _WM_SCAN.update({"running": True, "done": 0, "total": len(pool), "hits": [],
                             "matched": [], "mode": _mode,
                             "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                             "finished_at": None, "error": ""})
        if not pool:
            with _WM_LOCK:
                _WM_SCAN["running"] = False
            return _clean({"started": False, "total": 0, "error": "池为空"})

        def _one(c):
            try:
                fp = BASE / "t_io" / "cache" / "daily_kline" / f"{c}.json"
                rows = (json.loads(fp.read_text(encoding="utf-8")) or {}).get("rows") or []
                closes = _weekly_closes_from_rows(rows)
                st = weekly_macd_state(closes)
                return (c, st) if weekly_macd_match_state(st, mode) else None
            except Exception:
                return None
            finally:
                with _WM_LOCK:
                    _WM_SCAN["done"] = int(_WM_SCAN["done"]) + 1

        def _work():
            hits = []
            try:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=4, thread_name_prefix="wm-scan") as ex:
                    for r in ex.map(_one, pool):
                        if r:
                            hits.append(r)
                # 一次性落盘（只加不删；已在标记里的跳过）
                with _FOCUS_LOCK:
                    d = _focus_load()
                    codes_map = d.setdefault("codes", {})
                    added = []
                    _src = f"weekly_macd:{_WM_SCAN.get('mode', 'red')}"
                    for c, st in hits:
                        ago = (st or {}).get("flip_bars_ago")
                        if c not in codes_map:
                            codes_map[c] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                            "src": _src, "ago": ago}
                            added.append(c)
                        elif str((codes_map.get(c) or {}).get("src", "")).startswith("weekly_macd"):
                            # 已在自动标记里 ⇒ 只刷新"翻红多久"（颜色深浅），不算新增、不动人工标记
                            codes_map[c]["ago"] = ago
                            codes_map[c]["src"] = _src
                            codes_map[c]["at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        elif str((codes_map.get(c) or {}).get("src", "")).startswith("monthly_macd"):
                            # 月线先标、之后周线也命中：主标升级为周线（紫★），月线降为嵌套月标保留
                            old_e = codes_map.get(c) or {}
                            codes_map[c] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                            "src": _src, "ago": ago,
                                            "monthly": {"at": old_e.get("at") or "",
                                                        "src": old_e.get("src") or "monthly_macd",
                                                        "ago": old_e.get("ago")}}
                    d["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    _focus_save(d)
                with _WM_LOCK:
                    _WM_SCAN["hits"] = sorted(added)
                    _WM_SCAN["matched"] = sorted(c for c, _ in hits)
            except Exception as e:
                with _WM_LOCK:
                    _WM_SCAN["error"] = f"{type(e).__name__}: {e}"
            finally:
                with _WM_LOCK:
                    _WM_SCAN["running"] = False
                    _WM_SCAN["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    _last = {k: _WM_SCAN[k] for k in ("started_at", "finished_at", "total",
                                                      "hits", "matched", "error", "mode")}
                global _WM_LAST
                _WM_LAST = _last
                _wm_save_state(_last)

        _th.Thread(target=_work, daemon=True, name="weekly-macd-scan").start()
        return _clean({"started": True, "total": len(pool)})

    def weekly_macd_status(self):
        """周线 MACD 轮巡进度/结果：{running, done, total, hits(新加紫的), matched, error}。"""
        with _WM_LOCK:
            out = dict(_WM_SCAN)
        out["last"] = _WM_LAST or {}      # 上次轮巡摘要（落盘、跨重启）
        return _clean(out)

    # ---------- 月线 MACD 翻红 · 全池轮巡（2026-12-17 owner）----------
    def start_monthly_macd_scan(self, codes=None, mode="red"):
        """一键轮巡：所有（概念）板块的票算**月线** MACD，命中的自动标重点（紫色）。

        与周线轮巡同一套判据/接口形状，只是把周期换成自然月（月收盘序列，含当月未走完的那根）；
        只加不删：人工标记与周线自动标记都不覆盖（只刷新 monthly_macd 自己的条目）。
        后台线程 + 前端轮询 `monthly_macd_status()`；零网络（只读本地日线缓存）。
        """
        with _MM_LOCK:
            if _MM_SCAN["running"]:
                return _clean({"started": False, "running": True,
                               "done": _MM_SCAN["done"], "total": _MM_SCAN["total"]})
            pool = codes
            if not pool:
                try:
                    wl = _load_json(BASE / "stock_hunter" / "watchlist_concept.json", {}) or {}
                    pool = [c for c, e in wl.items()
                            if isinstance(e, dict) and str(c)[:1].isdigit()
                            and (e.get("category") or e.get("category1"))]
                except Exception:
                    pool = []
            pool = [str(c).split("_")[0] for c in dict.fromkeys(pool or [])]
            _mode = str(mode or "red").lower()
            if _mode not in ("red", "flip", "recent", "recent4", "recent8"):
                _mode = "red"
            _MM_SCAN.update({"running": True, "done": 0, "total": len(pool), "hits": [],
                             "matched": [], "mode": _mode,
                             "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                             "finished_at": None, "error": ""})
        if not pool:
            with _MM_LOCK:
                _MM_SCAN["running"] = False
            return _clean({"started": False, "total": 0, "error": "池为空"})

        def _one(c):
            try:
                fp = BASE / "t_io" / "cache" / "daily_kline" / f"{c}.json"
                rows = (json.loads(fp.read_text(encoding="utf-8")) or {}).get("rows") or []
                closes = _monthly_closes_from_rows(rows)
                st = monthly_macd_state(closes)
                return (c, st) if monthly_macd_match_state(st, mode) else None
            except Exception:
                return None
            finally:
                with _MM_LOCK:
                    _MM_SCAN["done"] = int(_MM_SCAN["done"]) + 1

        def _work():
            hits = []
            try:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=4, thread_name_prefix="mm-scan") as ex:
                    for r in ex.map(_one, pool):
                        if r:
                            hits.append(r)
                with _FOCUS_LOCK:
                    d = _focus_load()
                    codes_map = d.setdefault("codes", {})
                    added = []
                    _src = f"monthly_macd:{_MM_SCAN.get('mode', 'red')}"
                    for c, st in hits:
                        ago = (st or {}).get("flip_bars_ago")
                        if c not in codes_map:
                            codes_map[c] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                            "src": _src, "ago": ago}
                            added.append(c)
                        elif str((codes_map.get(c) or {}).get("src", "")).startswith("monthly_macd"):
                            codes_map[c]["ago"] = ago
                            codes_map[c]["src"] = _src
                            codes_map[c]["at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        else:
                            # 人工/周线主标不动；把月线命中挂到 monthly 嵌套标（前端另画月线 logo）
                            codes_map[c]["monthly"] = {
                                "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "src": _src, "ago": ago}
                    d["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    _focus_save(d)
                with _MM_LOCK:
                    _MM_SCAN["hits"] = sorted(added)
                    _MM_SCAN["matched"] = sorted(c for c, _ in hits)
            except Exception as e:
                with _MM_LOCK:
                    _MM_SCAN["error"] = f"{type(e).__name__}: {e}"
            finally:
                # 先落盘终态、再发布 running=False：轮询方看到“已完成”时结果文件必已存在，
                # 消除 test_轮巡结果落盘偶发竞态（旧序：running=False 先于 _mm_save_state）。
                global _MM_LAST
                with _MM_LOCK:
                    _MM_SCAN["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    _last = {k: _MM_SCAN[k] for k in ("started_at", "finished_at", "total",
                                                      "hits", "matched", "error", "mode")}
                _MM_LAST = _last
                _mm_save_state(_last)
                with _MM_LOCK:
                    _MM_SCAN["running"] = False

        _th.Thread(target=_work, daemon=True, name="monthly-macd-scan").start()
        return _clean({"started": True, "total": len(pool)})

    def monthly_macd_status(self):
        """月线 MACD 轮巡进度/结果（形状同 weekly_macd_status）。"""
        with _MM_LOCK:
            out = dict(_MM_SCAN)
        out["last"] = _MM_LAST or {}
        return _clean(out)

    def _pool_conformance_budgeted(self, codes, date, budget=24):
        """池表算「建仓符合度」时的**分批预算**（2026-11-03 owner 报 GUI 卡死）。

        背景：池子涨到 100+ 只后，`_hunter_build_conformance` 一次冷算要几十秒；
        pywebview 的 js_api 投递是串行的 ⇒ 一个长调用把其它调用全堵在后面，界面像卡死。
        做法：
          · 已算过的（`_HUNTER_CONF_CACHE` 命中）照常带上 —— 复用是零成本；
          · 有日线缓存但没算过的，**每次最多新算 `budget` 只**，其余留给下一拍（前端 15s 短轮询）；
          · 连缓存文件都没有的票照常带上（函数里 stat 失败秒跳），且**不计 pending**，
            避免"永远算不完 ⇒ 永远短轮询"。
        返回 `(参与本次计算的 codes, pending 数)`。
        """
        try:
            _cached = {k[0] for k in list(_HUNTER_CONF_CACHE.keys())
                       if isinstance(k, tuple) and len(k) > 1 and str(k[1]) == str(date)}
        except Exception:
            _cached = set()
        passthru, fresh = [], []
        for c in codes:
            _c6 = str(c).split("_")[0]
            if _c6 in _cached:
                passthru.append(c)
                continue
            try:
                (_DAILY_KLINE_DIR / f"{_c6}.json").stat()
            except OSError:
                passthru.append(c)      # 没本地日线缓存 ⇒ conformance 本来也会 skip
                continue
            fresh.append(c)
        _n = max(0, int(budget or 0))
        take = fresh[:_n] if _n else fresh
        return passthru + take, max(0, len(fresh) - len(take))

    @staticmethod
    def _pool_sort_codes(stocks):
        """池子排序：最近涨停日降序 → 加入时间降序 → 代码。

        2026-11-29：涨停池累加后异常监控池涨到 971 只，整表构造 60~100s ⇒ 桥超时。
        排序后分页，第一页就是"最近还在涨停的票"，其余按需翻页。
        """
        def _key(c):
            e = stocks.get(c) or {}
            ld = e.get("limit_dates") if isinstance(e.get("limit_dates"), dict) else {}
            last = str(e.get("limit_date") or "")
            if ld:
                last = max(last, max(ld.keys()))
            return (last, str(e.get("added_at") or ""), str(c))
        return sorted((str(c) for c in (stocks or {})), key=_key, reverse=True)

    def load_abnormal_pool(self, date=None, offset=0, limit=150):
        """异常监控池（**分页**）→ 与「建仓信号扫描」同列的数据（行构造见 `_pool_rows`）。

        2026-11-29：池子 971 只后整表构造令 js_api 超过 120s 超时；改为按
        「最近涨停日 → 加入时间」排序后分页（默认每页 150），返回 total/offset/limit/has_more。
        """
        stocks = self._abn_read()
        try:
            offset = max(0, int(offset or 0))
            limit = max(1, min(int(limit or 150), 400))
        except Exception:
            offset, limit = 0, 150
        order = self._pool_sort_codes(stocks)
        page = order[offset:offset + limit]
        sub = {c: stocks.get(c) or {} for c in page}
        r = self._pool_rows(sub, date,
                            "判定/得分与建仓信号扫描同源（build_decision）；"
                            "未在本地日线缓存里的票显示 —", src_fp=self._ABN_FP)
        try:
            r = dict(r)
            r.update({"total": len(order), "offset": offset, "limit": limit,
                      "has_more": offset + limit < len(order)})
        except Exception:
            pass
        return r

    # ---------- 多窗口看盘：记忆上次的股票与布局（2026-11-04 owner）----------
    # 为什么落到后端而不是只用 localStorage：多窗口常用**独立原生窗口**，它与主窗口
    # 可能是不同 origin（file:// vs http），localStorage 不通 ⇒ 在那边改的票回来就丢；
    # 而且主窗口开窗时会把内存里的 codes 作为 seed 传过去，反而覆盖掉看盘窗自己存的列表。
    # 落一个共享状态文件后，两个窗口/重启都以它为准。
    _MW_STATE_FP = STATE_DIR / "multi_watch.json"
    _MW_LAYOUTS = ("3x3", "3x2", "2x2")

    def load_multi_watch(self):
        """多窗口记忆：{codes: [最多9个], layout: '3x3'|'3x2'|'2x2', updated_at}。"""
        d = _load_json(self._MW_STATE_FP, {}) or {}
        # ⚠️ 保留空位（槽位=格子）：某格空着不能把后面的票往前挤
        codes = [str(x or "").strip() for x in (d.get("codes") or [])][:9]
        layout = str(d.get("layout") or "")
        period = str(d.get("period") or "")
        return _clean({"codes": codes,
                       "layout": layout if layout in self._MW_LAYOUTS else "",
                       "period": period if period in self._MW_PERIODS else "",
                       "updated_at": str(d.get("updated_at") or "")})

    def save_multi_watch(self, codes=None, layout=None, period=None):
        """写多窗口记忆（原子替换）。codes 传 None = 不动；layout/period 非法值忽略。"""
        try:
            cur = _load_json(self._MW_STATE_FP, {}) or {}
            if codes is not None:
                cur["codes"] = [str(c or "").strip() for c in (codes or [])][:9]
            if layout in self._MW_LAYOUTS:
                cur["layout"] = layout
            if period in self._MW_PERIODS:
                cur["period"] = period
            cur["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._MW_STATE_FP.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._MW_STATE_FP.with_suffix(".tmp")
            tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._MW_STATE_FP)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}

    # ---------- 避风港湾（2026-10-29 owner）----------
    # 「建仓信号扫描」下方的**第二个手动池**：大盘不好的时候拿来看"我打算躲进去的票"。
    # 与异常监控池**同一套行构造**（`_pool_rows`）⇒ 列与样式天然一致，不会各写一份漂掉。
    _SHELTER_FP = STATE_DIR / "shelter_pool.json"

    def _shelter_read(self):
        d = _load_json(self._SHELTER_FP, {})
        st = (d or {}).get("stocks") if isinstance(d, dict) else None
        return st if isinstance(st, dict) else {}

    def _shelter_write(self, stocks):
        try:
            self._SHELTER_FP.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._SHELTER_FP.with_suffix(".tmp")
            tmp.write_text(json.dumps({"stocks": stocks, "updated_at":
                                       datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._SHELTER_FP)
            return True
        except Exception:
            return False

    def load_shelter_pool(self, date=None, offset=0, limit=150):
        """避风港湾（同样分页，通常很小）→ 与「建仓信号扫描」同列的数据。"""
        stocks = self._shelter_read()
        try:
            offset = max(0, int(offset or 0))
            limit = max(1, min(int(limit or 150), 400))
        except Exception:
            offset, limit = 0, 150
        order = self._pool_sort_codes(stocks)
        page = order[offset:offset + limit]
        sub = {c: stocks.get(c) or {} for c in page}
        r = self._pool_rows(sub, date,
                            "判定/得分与建仓信号扫描同源（build_decision）；"
                            "手动池，自己往里加票；未在本地日线缓存里的票显示 —",
                            src_fp=self._SHELTER_FP)
        try:
            r = dict(r)
            r.update({"total": len(order), "offset": offset, "limit": limit,
                      "has_more": offset + limit < len(order)})
        except Exception:
            pass
        return r

    def load_pool_members(self):
        """各手动池的**成员名单**（只读状态档，零计算/零网络/毫秒级）。

        2026-11-13 owner：「多窗口可以选择避风港湾中的股票」——多窗口看盘的下拉只需要名单。
        ⚠️ **别用 `load_abnormal_pool` / `load_shelter_pool` 来填下拉**：那两个要整表算
        建仓符合度（254 行实测 3~12s、还会起预热线程），为了几十个下拉选项不值得。
        """
        _names = {}

        def _lst(stocks):
            out = []
            for code, info in (stocks or {}).items():
                c = str(code).split("_")[0]
                if len(c) != 6 or not c.isdigit():
                    continue
                nm = (info or {}).get("name")
                if not nm:
                    if not _names:
                        _names.update(_concept_names())
                    nm = _names.get(c) or c
                out.append({"code": c, "name": nm})
            return out

        return _clean({"shelter": _lst(self._shelter_read()),
                       "abnormal": _lst(self._abn_read())})

    # ---------- 个股联动（2026-11-13 owner：「搜一只个股 → 找到相关的联动股票」）----------
    # 口径**用数据选过**（tmp/linkage_study.py，300 个交易日 × 120 目标 × 每 20 日一个时点）：
    #   用「过去 N 日收益相关」挑 top10，看它们与目标在**未来 20 日**的相关性：
    #     N=20 → 0.422 ｜ N=40 → 0.471 ｜ N=60 → 0.505 ｜ **N=120 → 0.533**（随机基准 ≈0.26）
    #   同样 10 只，改成"同概念的随机 10 只"只有 0.46、"同 sector" 0.40
    #   ⇒ **相关性比概念更强**，而且概念只覆盖 36% 的票 ⇒ 用相关性排序，概念只做**解释**
    #     （列表里标出"共同概念"，但不用它筛候选，否则会漏掉跨概念的统计联动）。
    # 2026-12-06 排序升级（`scripts/experiment/linkage_refine_20261206.py` /
    #   `linkage_refine2_20261206.py`，矩阵 249 日 × 5498 只、11 时点 × 120 目标）：
    #   排序分 = 0.5·z(秩相关 120d) + 0.5·z(残差秩相关 120d)。配对检验（分块 bootstrap）：
    #     未来 20 日残差相关 +0.029 [+0.026,+0.032]（0.376→0.405，K=25）
    #     未来 20 日原始相关 +0.009 [+0.006,+0.012]（0.533→0.542）
    #     共同概念/行业命中 20.0% → 21.6%
    #   纯残差（F）残差相关更高（+0.037）但原始相关不升 ⇒ 取两者各半；"整体节奏"与
    #   "专属联动"都不牺牲。近 60 日权重（M40）与强门槛（N）无额外增益。
    # 性能：全池 5300 只逐只取日线冷解析要 32.5s ⇒ 改成扁平矩阵档
    #   （`scripts/ops/build_linkage_matrix.py` → 250 日 × 5487 只 float32，4.4MB），
    #   加载 ~30ms、相关是一次向量化 ~1ms。
    _LINK_MEM: dict = {"mtime": None, "data": None}
    _LINK_BUILD: dict = {"running": False, "at": 0.0}

    _LINK_FP = None          # 测试注入用；None = 生产路径

    @classmethod
    def _link_matrix_fp(cls):
        return cls._LINK_FP or (BASE / "t_io" / "cache" / "linkage_matrix.npz")

    def _link_matrix(self):
        """→ (codes, dates, R) 或 None（档缺失/损坏）。按文件 mtime 记忆，npz 只解一次。"""
        import numpy as np
        fp = self._link_matrix_fp()
        try:
            mt = fp.stat().st_mtime
        except OSError:
            return None
        mem = self._LINK_MEM
        if mem.get("data") is not None and mem.get("mtime") == mt:
            return mem["data"]
        try:
            z = np.load(fp, allow_pickle=False)
            data = (list(z["codes"]), list(z["dates"]), z["R"])
        except Exception:
            return None
        self._LINK_MEM = {"mtime": mt, "data": data}
        return data

    def _kick_link_matrix_build(self):
        """后台重算联动矩阵（单飞 + 1 小时节流）。只重建一次，失败下次再试。"""
        import subprocess
        st = self._LINK_BUILD
        if st.get("running") or (_time_mod.time() - float(st.get("at") or 0)) < 3600:
            return
        st["running"] = True
        st["at"] = _time_mod.time()

        def _bg():
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.run([sys.executable, str(BASE / "scripts" / "ops" / "build_linkage_matrix.py")],
                               cwd=str(BASE), creationflags=flags, timeout=600,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                _swallow("gui._bg")  # 原裸 pass：计数化（P1-6），行为等价
            finally:
                st["running"] = False

        _th.Thread(target=_bg, name="link-matrix-build", daemon=True).start()

    @staticmethod
    def _link_meta():
        """概念档里的概念/行业标签 {code: {"concepts": [...], "sector": str}}（按 mtime 记忆）。"""
        fp = BASE / "stock_hunter" / "watchlist_concept.json"
        try:
            mt = fp.stat().st_mtime
        except OSError:
            return {}
        cache = _LINK_META_CACHE
        if cache.get("mtime") == mt:
            return cache["map"]
        out = {}
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            for k, v in d.items():
                if not isinstance(v, dict):
                    continue
                c = str(k).split("_")[0]
                if len(c) != 6 or not c.isdigit():
                    continue
                # 2026-12-06：原来只读 concept1..3 —— 12-05 分类后每票最多 9 个槽位，
                # 「共同概念」列会漏掉大半共享关系。现在读全套（编号槽位优先，旧字段兜底），
                # 另带一级板块（category{i}），用于「同板块」解释。
                tags, boards = [], []
                for i in range(1, 10):
                    t = v.get(f"concept{i}")
                    if isinstance(t, str) and t.strip():
                        for x in t.split("|"):
                            x = x.strip()
                            if x and x not in tags:
                                tags.append(x)
                    b = str(v.get(f"category{i}", "") or "").strip()
                    if b and b not in boards:
                        boards.append(b)
                if not tags:
                    t = v.get("concept")
                    if isinstance(t, str):
                        for x in t.split("|"):
                            x = x.strip()
                            if x and x not in tags:
                                tags.append(x)
                if not boards:
                    b = str(v.get("category", "") or "").split("|")[0].strip()
                    if b:
                        boards.append(b)
                sec = str(v.get("sector") or "").split("/")[0].strip()
                out[c] = {"concepts": tags, "boards": boards, "sector": sec}
        except Exception:
            return cache.get("map") or {}
        cache.update({"mtime": mt, "map": out})
        return out

    def load_linked_stocks(self, code, days=120, top=25):
        """一只股票的**联动股**：全池过去 `days` 日收益相关性降序（只取正相关）。

        `code` 可以是 6 位代码，也可以是名称（走概念名表，必须唯一命中）。
        """
        import numpy as np
        raw = str(code or "").strip()
        base = raw.split("_")[0]
        if not (len(base) == 6 and base.isdigit()):
            hits = [k for k, v in _concept_names().items() if str(v) == raw]
            if len(hits) != 1:
                return _clean({"available": False,
                               "error": (f"「{raw}」没匹配到唯一一只，请输完整代码"
                                         if not hits else f"「{raw}」匹配到多只，请输代码")})
            base = hits[0]
        mat = self._link_matrix()
        if mat is None:
            self._kick_link_matrix_build()
            return _clean({"available": False, "warming": True,
                           "error": "联动矩阵还没生成（首次约 30s），稍后自动出现"})
        # 档过期（>20h 且已收盘）⇒ 后台重算一次；本次仍用旧档出结果，不等它
        try:
            _age = _time_mod.time() - self._link_matrix_fp().stat().st_mtime
            if _age > 20 * 3600 and datetime.now().strftime("%H:%M") >= "15:40":
                self._kick_link_matrix_build()
        except Exception:
            _swallow("gui.load_linked_stocks")  # 原裸 pass：计数化（P1-6），行为等价
        codes, dates, R = mat
        try:
            j = codes.index(base)
        except ValueError:
            return _clean({"available": False,
                           "error": f"{base} 不在联动矩阵里（可能停牌/次新，或矩阵档太旧）"})
        n = max(20, min(int(days or 120), R.shape[0]))
        W = R[-n:, :]
        x = W[:, j]
        # 每列 z 化（忽略 NaN），NaN 填 0（对相关贡献为 0，等价于"该日缺测"）
        # 有些列整列都是 NaN（长期停牌/次新）⇒ nanmean 会打 RuntimeWarning，静音即可
        import warnings as _warn
        with _warn.catch_warnings():
            _warn.simplefilter("ignore", RuntimeWarning)
            mu = np.nanmean(W, axis=0)
            sd = np.nanstd(W, axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            Z = (W - mu) / sd
        Z = np.nan_to_num(Z, nan=0.0, posinf=0.0, neginf=0.0)
        zx = Z[:, j]
        corr = (Z.T @ zx) / float(n)
        # 2026-12-06 口径升级（研究：scripts/experiment/linkage_refine2_20261206.py）：
        #   排序分 = 0.5·z(120 日**秩**相关) + 0.5·z(剥离全市场等权收益后的**残差秩**相关)。
        #   K=25 配对检验（11 个时点、1320 样本、按时点分块 bootstrap）：
        #     未来 20 日残差相关 +0.029 [+0.026,+0.032]、原始相关 +0.009 [+0.006,+0.012]、
        #     共同概念/行业命中 20.0% → 21.6% —— 两项都不牺牲，秩化还挡涨停/异常收益。
        #   残差项专治"只靠同涨同跌（beta）凑出来的假联动"；纯残差(F)更极端但原始相关不升，
        #   故取两者各半。
        Wres = W - np.nanmean(W, axis=1, keepdims=True)   # 剥离当日全市场等权收益

        def _rank_z(X):
            """逐列秩变换再 z 化（NaN 列全 0）；秩化的 Pearson = Spearman。

            向量化两次 argsort（曾经的逐列 Python 循环在这台机器上要 1.9s，踩铁律②）。
            """
            okcol = np.isfinite(X)
            R = np.argsort(np.argsort(np.where(okcol, X, np.inf), axis=0), axis=0)
            R = R.astype(np.float32)
            R[~okcol] = np.nan
            with _warn.catch_warnings():
                _warn.simplefilter("ignore", RuntimeWarning)
                _m2 = np.nanmean(R, axis=0)
                _s2 = np.nanstd(R, axis=0)
            with np.errstate(invalid="ignore", divide="ignore"):
                R = (R - _m2) / (_s2 + 1e-12)
            return np.nan_to_num(R, nan=0.0, posinf=0.0, neginf=0.0)

        Rw = _rank_z(W)
        Rr = _rank_z(Wres)
        rank_corr = (Rw.T @ Rw[:, j]) / float(n)
        resid_rank_corr = (Rr.T @ Rr[:, j]) / float(n)
        # 展示用：残差**皮尔逊**相关（用户看得懂 0~1；排序仍用上面的秩版本）
        with _warn.catch_warnings():
            _warn.simplefilter("ignore", RuntimeWarning)
            _mr = np.nanmean(Wres, axis=0)
            _sr = np.nanstd(Wres, axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            _Zr = (Wres - _mr) / _sr
        _Zr = np.nan_to_num(_Zr, nan=0.0, posinf=0.0, neginf=0.0)
        resid_corr = (_Zr.T @ _Zr[:, j]) / float(n)

        def _z(v):
            with _warn.catch_warnings():
                _warn.simplefilter("ignore", RuntimeWarning)
                _mu2, _sd2 = np.nanmean(v), np.nanstd(v)
            return np.nan_to_num((v - _mu2) / (_sd2 + 1e-12), nan=0.0,
                                 posinf=0.0, neginf=0.0)

        score = 0.5 * _z(rank_corr) + 0.5 * _z(resid_rank_corr)
        # 同涨同跌率（只数两边都有值的日子）
        valid = np.isfinite(W) & np.isfinite(x)[:, None]
        same = ((np.sign(W) == np.sign(x)[:, None]) & valid).sum(axis=0)
        cnt = valid.sum(axis=0)
        same_day = np.where(cnt > 0, same / np.maximum(cnt, 1), np.nan)
        # 只留正相关（原始）、非自身、有足够样本；按合成分排序
        order = np.argsort(-score)
        names = _concept_names()
        meta = self._link_meta()
        tgt = meta.get(base) or {}
        rows = []
        for k in order:
            if k == j or not np.isfinite(corr[k]) or corr[k] <= 0:
                continue
            if cnt[k] < n * 0.7:
                continue
            c = codes[k]
            m = meta.get(c) or {}
            shared = [t for t in m.get("concepts", []) if t in (tgt.get("concepts") or [])]
            shared_b = [b for b in (m.get("boards") or []) if b in (tgt.get("boards") or [])]
            rows.append({
                "code": c, "name": names.get(c) or c,
                "corr": round(float(corr[k]), 3),
                "corr_resid": (round(float(resid_corr[k]), 3)
                               if np.isfinite(resid_corr[k]) else None),
                "score": round(float(score[k]), 3),
                "same_day": (round(float(same_day[k]), 3) if np.isfinite(same_day[k]) else None),
                "concepts_same": shared[:6],
                "boards_same": shared_b[:3],
                "sector_same": bool(m.get("sector") and m.get("sector") == tgt.get("sector")),
                "last_pct": (round(float(R[-1, k]) * 100, 2) if np.isfinite(R[-1, k]) else None),
            })
            if len(rows) >= max(5, min(int(top or 25), 100)):
                break
        return _clean({
            "available": True, "code": base, "name": names.get(base) or base,
            "days": n, "window": [dates[-n], dates[-1]],
            "target": {"concepts": tgt.get("concepts") or [],
                       "boards": tgt.get("boards") or [], "sector": tgt.get("sector") or "",
                       # 2026-12-06 owner：「联动界面里继续显示所属的指数，多个就都列出来」。
                       # 本地成分档（`core/index_membership.py`，7 天 TTL、后台单飞重建），
                       # js_api 线程零网络；档还没生成 ⇒ []（下次自动出现）。
                       "indexes": _linked_indexes(base),
                       "last_pct": (round(float(R[-1, j]) * 100, 2)
                                    if np.isfinite(R[-1, j]) else None)},
            "rows": rows, "matrix_date": dates[-1], "universe": len(codes),
        })

    def shelter_pool_add(self, code, name=None):
        """加入避风港湾（代码或名称，同异常监控池的容错口径）。"""
        t = str(code or "").strip()
        if not t:
            return {"ok": False, "error": "请输入代码或名称"}
        names = _concept_names()
        c = str(t).split("_")[0]
        if not (len(c) == 6 and c.isdigit()):
            hits = [k for k, n in names.items() if str(n) == t] or \
                   [k for k, n in names.items() if t in str(n)]
            if not hits:
                return {"ok": False, "error": f"没找到「{t}」（概念表里没有）"}
            if len(hits) > 1:
                return {"ok": False, "error": f"「{t}」匹配到多只，请输入完整代码："
                                              + "、".join(hits[:8])}
            c = hits[0]
        stocks = self._shelter_read()
        if c in stocks:
            return {"ok": True, "code": c, "already": True}
        stocks[c] = {"name": name or names.get(c) or c,
                     "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        return {"ok": self._shelter_write(stocks), "code": c}

    def shelter_pool_remove(self, code):
        stocks = self._shelter_read()
        c = str(code or "").split("_")[0]
        stocks.pop(c, None)
        return {"ok": self._shelter_write(stocks), "code": c}


    def add_to_watchlist(self, code, name):
        """将股票加入 watchlist_buy.json（status=monitoring）。

        人工盘/自动盘**互不阻塞**（2026-09-20 owner 拍板）：auto 池标的也可加入人工盘，
        人工盘建仓表会显示它（带「自动」徽章）。仍照旧写 pool=auto，
        以免触发引擎 validate_pool_split 的启动守卫（pool=manual 且属 AUTO_POOL 才冲突）。
        """
        fp = STATE_DIR / "watchlist_buy.json"
        wl = _load_json(fp, {"stocks": {}, "total_capital": 300000, "max_per_stock_pct": 0.2})
        stocks = wl.setdefault("stocks", {})
        # 2026-11-17 owner：「手动加的持仓票也要显示」⇒ 记下显式添加时刻，
        # `_agg_position_builder._visible` 据此对持仓放行（其余持仓仍按 10-17 规则隐藏）。
        _now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if code in stocks:
            stocks[code]["status"] = "monitoring"
            stocks[code]["manual_added_at"] = _now
        else:
            # T-4(2026-09-02): 新建条目缺省 manual 会与 auto 池标的冲突（002409 教训）——
            # 若该码属 auto/both 池则照抄持仓池归属。
            # fix 2026-09-21: 原先一律写 "auto" 把 both 压平 → _is_manual_pool 判 False
            # → 该标的永远不进人工盘扫描（表现：建仓表一直"等待扫描"）。照抄原值即可
            # 满足启动守卫（守卫只拒 pool=="manual"）。
            _entry = {"name": name, "status": "monitoring", "composite_score": 0,
                      "criteria_met": {}, "suggested_qty": 0, "in_holdings": False,
                      "manual_added_at": _now}
            try:
                from core.holdings_repo import get_entry
                _h = get_entry(code)
                if _h and str(_h.get("pool") or "") in ("auto", "both"):
                    _entry["pool"] = str(_h.get("pool"))
            except Exception:
                _swallow("gui.add_to_watchlist")  # 原裸 pass：计数化（P1-6），行为等价
            stocks[code] = _entry
        try:
            tmp = fp.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(wl, f, ensure_ascii=False, indent=2)
            tmp.replace(fp)
            return {"ok": True, "code": code}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def add_and_scan(self, code, name):
        """加入建仓股池并**立即单股扫描**，返回可展示的成败明细（GUI「+ 添加」用）。

        为什么需要它：扫描表 _agg_position_builder 只从扫描轨迹
        position_builder_{date}.jsonl 构行，而 add_to_watchlist 只写 watchlist_buy.json
        ⇒ 新加的股不扫描就永远不出现在表里，用户会误判"没加成功"。

        返回 {ok, code, name, scan_date, visible_in_manual, scan:{verdict,
        composite_score, block_reason, reason}, scan_error}；失败 {ok:False, error}。
        """
        r = self.add_to_watchlist(code, name)
        if not r.get("ok"):
            return r

        # 扫描只写"今天"的轨迹，不写历史文件（避免篡改历史）；
        # 若用户正在看历史日期，前端据此提示"切回今日可见该行"
        scan_date = datetime.now().strftime("%Y-%m-%d")
        scan = None
        scan_error = None
        try:
            from core.position_builder import run_position_scan
            res = run_position_scan(date_str=scan_date, target_code=code,
                                    scan_type="manual", silent=True, no_feishu=True) or []
            if res:
                _r0 = res[0]
                # reason = 卡点 > 扫描内部错误 > note，兜底给一句人话，
                # 避免 insufficient_data（无分钟数据/未开盘）这类情况前端只能显示英文枚举
                _errs = [str(x) for x in (_r0.get("errors") or []) if str(x).strip()]
                _note = str(_r0.get("note") or "").strip()
                scan = {
                    "verdict": _r0.get("verdict"),
                    "composite_score": int(_r0.get("composite_score") or 0),
                    "block_reason": _r0.get("block_reason"),
                    "reason": _r0.get("block_reason") or (_errs[0] if _errs else (_note or None)),
                }
                # 单股扫描异常不阻断整轮（position_builder 的既有约定），这里如实带回
                if _r0.get("scan_error"):
                    scan_error = str(_r0.get("scan_error"))[:200]
            else:
                scan_error = "扫描未返回结果（该码可能不在股池中）"
        except Exception as e:
            scan_error = str(e)[:200]

        # 该股会不会出现在建仓表里 —— 与 `_agg_position_builder._visible` **同口径**。
        # 2026-11-17 修：原实现无条件返回 True，而 10-17 的规则会把持仓票藏掉 ⇒
        # 前端只报"已加入并扫描"、表里却没有行（002690 实报）。现在诚实回传，
        # 前端据此把「为什么看不到」讲清楚。
        _wl_now = (_load_json(STATE_DIR / "watchlist_buy.json", {}).get("stocks") or {})
        _entry_now = _wl_now.get(code) or {}
        held_qty, held_pool = 0, ""
        try:
            from core.holdings_repo import load_union as _load_union
            _h = (_load_union() or {}).get(code) or {}
            held_qty = int(_h.get("qty") or 0)
            held_pool = str(_h.get("pool") or "")
        except Exception:
            _swallow("gui.add_and_scan")  # 原裸 pass：计数化（P1-6），行为等价
        visible = (code in _wl_now) and (held_qty <= 0 or bool(_entry_now.get("manual_added_at")))
        out = {"ok": True, "code": code, "name": name, "scan_date": scan_date,
               "visible_in_manual": visible, "scan": scan, "scan_error": scan_error}
        if held_qty > 0:
            out["held_qty"] = held_qty
            out["held_pool"] = held_pool
        if not visible:
            out["hidden_reason"] = (f"该股已持仓 {held_qty} 股（{held_pool or '人工盘'}），"
                                    f"且不是手动添加 ⇒ 建仓表按规则不显示；请到「持仓体检」查看")
        return out

    def remove_from_watchlist(self, code):
        """从 watchlist_buy.json 删除股票。"""
        fp = STATE_DIR / "watchlist_buy.json"
        wl = _load_json(fp, {})
        stocks = wl.get("stocks", {})
        if code in stocks:
            del stocks[code]
            try:
                tmp = fp.with_suffix(".tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(wl, f, ensure_ascii=False, indent=2)
                tmp.replace(fp)
                return {"ok": True, "code": code}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        return {"ok": False, "error": "股票不在股池中"}

    # ---------- W33 G3: 人工确认建仓（回写 signal_history，喂 forward_tracker） ----------
    def confirm_position(self, code, price=None, qty=None):
        """人工确认建仓 → signal_history 追加 {confirmed, confirm_price, confirm_time, confirm_qty}，
        状态置 confirmed（不再重复出建仓建议）。forward_tracker 以 confirm_price 为基准算前瞻收益。"""
        fp = STATE_DIR / "watchlist_buy.json"
        wl = _load_json(fp, {})
        stocks = wl.get("stocks", {})
        if code not in stocks:
            return {"ok": False, "error": "股票不在股池中"}
        stock = stocks[code]
        hist = stock.setdefault("signal_history", [])
        confirm_price = float(price) if price else float(stock.get("suggested_price") or 0)
        confirm_qty = int(qty) if qty else int(stock.get("suggested_qty") or 0)
        entry = {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "confirm_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "confirmed": True,
            "confirm_price": confirm_price,
            "confirm_qty": confirm_qty,
            "source": "gui_confirm",
        }
        hist.append(entry)
        stock["status"] = "confirmed"
        try:
            tmp = fp.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(wl, f, ensure_ascii=False, indent=2)
            tmp.replace(fp)
            return {"ok": True, "code": code, "entry": entry}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_signal_condition_detail(self, code, date=None):
        """获取某支股票的详细条件检查报告（用于 GUI 折叠式面板）。
        返回 {conditions_met, conditions_total, conditions: [{name, status, message, detail}], blockers: [...]}"""
        if not date:
            date = datetime.now().strftime("%Y-%m-%d")

        fp = TRACES / f"position_builder_{date}.jsonl"
        if not fp.exists():
            return {"available": False, "error": "扫描数据不可用"}

        # 查找该股票的最新扫描记录
        latest_record = None
        try:
            lines = open(fp, encoding="utf-8").read().splitlines()
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    if r.get("code") == code:
                        latest_record = r
                        break
                except Exception:
                    continue
        except Exception:
            _swallow("gui.get_signal_condition_detail")  # 原裸 pass：计数化（P1-6），行为等价

        if not latest_record:
            return {"available": False, "error": f"未找到 {code} 的扫描记录"}

        # 2026-10-15 owner：「卡片中的信息要和现在的实现保持一致」。
        # 记录是**扫描当时的快照** ⇒ 规则改动后老记录永远显示旧口径（用户点开 09-15 的卡
        # 仍看到旧得分/旧条件）。故打开时**按当前规则实时重算这一天**。
        # fail-safe：重算失败就退回快照，并在卡上标明（不静默把旧值当现值）。
        _live_ok = False
        try:
            from core import position_builder as _pb
            _si = {"代码": str(code), "名称": str(latest_record.get("name") or code)}
            # 进程内缓存：同一 (code,date) 重复点开秒回（实测单只 1~3.5s）。
            # 规则改动必须重启 GUI 才生效 ⇒ 进程重启即自动失效，不必再挂版本号。
            _ck = (str(code), str(date))
            _fresh = _COND_FRESH_CACHE.get(_ck)
            if _fresh is None:
                _fresh = _pb.scan_stock(str(code), _si, str(date))
                if _fresh:
                    if len(_COND_FRESH_CACHE) > 200:
                        _COND_FRESH_CACHE.clear()
                    _COND_FRESH_CACHE[_ck] = _fresh
            if _fresh:
                _stored_scan_time = latest_record.get("scan_time")
                latest_record = {**latest_record, **_fresh}
                latest_record["scan_time"] = _stored_scan_time      # 保留"哪次扫的"
                latest_record["recomputed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _live_ok = True
        except Exception:
            _live_ok = False

        # 构建条件详情列表：先时机门控条件（现行判定，2026-08-27 对齐），再旧双通道（参考级）
        conditions_detail = []
        channels = latest_record.get("channels", {})
        conditions = latest_record.get("conditions", {})
        verdict = latest_record.get("verdict", "")
        blockers_raw = latest_record.get("blockers", [])
        timing = latest_record.get("timing") or {}

        _bk_by_key = {b.get("key"): b for b in blockers_raw if isinstance(b, dict)}

        # 1) 时机门控条件（trace 中 conditions 为 bool 映射；此前面板只显示旧双通道，
        #    真正的建仓条件不可见——"条件不符合没说清楚"的根源）
        for _k, _label, _required in (
                ("t_regime", "市场有方向", True),
                ("t_trend", "多头结构", True),
                ("t_drawdown", "回撤到位", True),
                # 2026-10-15：GO 与得分口径一致新增的两条硬约束（与 position_builder 写入侧同步）
                ("t_ma20", "站上MA20", True),
                ("t_ma5", "站上MA5", True),
                ("t_golden", "MACD金叉(近5日)", False)):
            if _k not in conditions:
                continue
            _ok = bool(conditions.get(_k))
            _bk = _bk_by_key.get(_k)
            if _ok:
                _msg = "已满足"
            elif _bk:
                _msg = f"未满足：{_bk.get('gap_txt', '')}（需：{_bk.get('need', '')}）"
            else:
                _msg = "未满足"
            conditions_detail.append({
                "category": "timing",
                "name": _label if _required else f"{_label}（加分项，不影响判定）",
                "verdict": "pass" if _ok else "fail",
                "message": _msg,
            })
        # 否决因子（2026-08-27 因子挖掘：爆量/远离MA60，仅触发时存在于 conditions）
        if conditions.get("t_veto") is False:
            _bk = _bk_by_key.get("t_veto") or {}
            conditions_detail.append({
                "category": "timing",
                "name": "否决因子（爆量≥3倍 / 偏离MA60>+20%）",
                "verdict": "fail",
                "message": f"已触发否决：{_bk.get('gap_txt') or timing.get('reason') or ''}",
            })

        # 2) 旧双通道（参考级·未验收 W33 A4，不驱动判定）
        for ch_name in ("iceberg", "breakout"):
            ch = channels.get(ch_name, {})
            if not ch:
                continue
            conditions_detail.append({
                "category": ch_name,
                "name": f"（参考）{ch.get('name', ch_name)}",
                "verdict": ch.get("verdict", ""),
                "score": ch.get("score", 0),
                "message": f"得分 {ch.get('score', 0)}/100，状态: {ch.get('verdict', '未知')}（参考级，不影响判定）"
            })

        # 增强 blockers 信息：计算具体指标值
        blockers_detail = []
        for b in blockers_raw:
            blocker_info = {
                "key": b.get("key", ""),
                "label": b.get("label", ""),
                "current": b.get("cur", ""),
                "required": b.get("need", ""),
                "gap": b.get("gap_txt", ""),
                "message": f"【{b.get('label', '未知')}】{b.get('gap_txt', '条件未满足')}"
            }

            # 增强特定卡点的信息
            if b.get("key") == "t_regime":
                # 计算具体的指数目标值
                blocker_info["detail"] = self._compute_regime_targets(latest_record)
            elif b.get("key") == "t_drawdown":
                # 添加回撤逻辑说明
                blocker_info["detail"] = self._compute_drawdown_detail(latest_record)

            blockers_detail.append(blocker_info)

        # 计算满足的必要条件数（时机门控 3 必要条件；trace 中 conditions 为 bool 映射，
        # 此前按 dict.get('passed') 取值恒为 0——已修复）
        _NECESSARY = ("t_regime", "t_trend", "t_drawdown")
        if any(k in conditions for k in _NECESSARY):
            conditions_met = sum(1 for k in _NECESSARY if conditions.get(k))
            conditions_total = 3
        else:
            conditions_met = 0
            conditions_total = 0

        return {
            "available": True,
            "code": code,
            "name": latest_record.get("name", code),
            "verdict": verdict,
            "composite_score": latest_record.get("composite_score", 0),
            "scan_time": latest_record.get("scan_time", ""),
            "conditions_met": conditions_met,
            "conditions_total": conditions_total,
            "conditions_detail": conditions_detail,
            "blockers": blockers_detail,
            "divergence": latest_record.get("divergence_detail", {}),
            # 2026-10-15：卡片是否按**当前规则**实时重算过（false=重算失败、显示的是扫描快照）
            "live_recomputed": bool(_live_ok),
            "recomputed_at": latest_record.get("recomputed_at") or "",
        }

    def _compute_regime_targets(self, record: dict) -> dict:
        """从 blockers 或特征中计算市场方向条件的具体指数目标值"""
        # 2026-08-27: regime 改读 timing（trace 顶层无 regime 字段，此前恒为空导致详情错乱）
        regime = (record.get("timing") or {}).get("regime") or record.get("regime", "")
        blockers = record.get("blockers", [])

        # 尝试从 blockers 中提取指数信息
        regime_blocker = None
        for b in blockers:
            if b.get("key") == "t_regime":
                regime_blocker = b
                break

        detail = {
            "regime": regime,
            "raw_message": regime_blocker.get("gap_txt") if regime_blocker else "未知",
        }

        # 2026-08-28: 给出具体指数点位（当前值/多头线/空头线/各差多少）。
        # 优先读 trace timing.index（新格式）；旧 trace 无该字段时从指数缓存现算（口径同 timing_gate）。
        # A-4(2026-09-07): 旧 trace 兜底按 code 所属板读对应缓存——原恒读 index_sh000001，
        # 深主板/创业板/科创板个股（30x/00x/68x/588x）会错用上证点位。新 trace 的
        # timing.index.index_code 已带板指数，直接采用；缺时按 code resolve_index 回落。
        idx_info = (record.get("timing") or {}).get("index") or {}
        close, up_line, dn_line, ma60 = (idx_info.get("close"), idx_info.get("up_line"),
                                         idx_info.get("dn_line"), idx_info.get("ma60"))
        if not (close and up_line and dn_line):
            try:
                _idx_code = idx_info.get("index_code")
                if not _idx_code:
                    from core.board_index import resolve_index as _ri
                    _idx_code = _ri(str(record.get("code") or "sh000001"))[0]
                import json as _json
                _cache = TRACES.parent / "cache" / "daily_kline" / f"index_{_idx_code}.json"
                _rows = _json.loads(_cache.read_text(encoding="utf-8"))["rows"]
                import pandas as _pd
                _c = _pd.Series([float(x["close"]) for x in _rows])
                close = float(_c.iloc[-1])
                ma60 = float(_c.rolling(60).mean().iloc[-1])
                up_line = round(ma60 * 1.005, 1)   # 与 timing_gate._regime 同口径
                dn_line = round(ma60 * 0.97, 1)
            except Exception:
                close = up_line = dn_line = ma60 = None

        if close and up_line and dn_line:
            detail["action"] = "需要指数突破 MA60 缓冲带（确立方向）"
            detail["rule"] = (f"多头线：站上 {up_line:.1f}（MA60 {ma60:.1f} × 1.005）｜"
                              f"空头线：跌破 {dn_line:.1f}（MA60 × 0.97）")
            detail["message"] = (f"当前指数 {close:.2f}，位于缓冲带 {dn_line:.1f} ~ {up_line:.1f} 内（无方向）："
                                 f"距多头线 {(up_line / close - 1) * 100:+.2f}%，"
                                 f"距空头线 {(dn_line / close - 1) * 100:+.2f}%")
        elif regime_blocker:
            gap_txt = regime_blocker.get("gap_txt", "")
            detail["message"] = gap_txt
            if "MA60" in gap_txt:
                detail["action"] = "需要指数通过 MA60 缓冲带的检查"
                if regime == "trend_up":
                    detail["rule"] = "指数需站上 MA60×1.005（多头确认）"
                elif regime == "trend_dn":
                    detail["rule"] = "指数需跌破 MA60×0.97（空头确认）"
                else:
                    detail["rule"] = "指数需突破 MA60±缓冲带（确立方向）"

        return detail

    def _compute_drawdown_detail(self, record: dict) -> dict:
        """计算回撤到位条件的详细说明"""
        # 2026-08-27: regime/drawdown 改读 timing/timing_features（trace 顶层无 features 字段，
        # 此前 drawdown 恒 0.0 → 详情永远显示"已满足"，严重误导）
        regime = (record.get("timing") or {}).get("regime") or record.get("regime", "")
        feats = record.get("timing_features") or record.get("features") or {}
        dd = feats.get("drawdown")
        if dd is None:
            # 旧 trace 无 timing_features（2026-08-27 前落盘）：从回撤卡点的 cur 文本回补（如 "-5.0%"）
            for _b in record.get("blockers", []):
                if _b.get("key") == "t_drawdown" and _b.get("cur"):
                    try:
                        dd = float(str(_b["cur"]).replace("%", "")) / 100
                    except (ValueError, TypeError):
                        _swallow("gui._compute_drawdown_detail")  # 原裸 pass：计数化（P1-6），行为等价
                    break

        detail = {
            "regime": regime,
            "current_drawdown": None,
        }
        if dd is None:
            detail.update({
                "threshold": None, "type": "回撤", "rule": "个股日线数据不足",
                "explanation": "个股日线拉取失败或不足61根，回撤无法计算。\n请检查数据管道（缓存/网络/腾讯WAF拦截）后重扫。",
                "status": "数据不足",
            })
            return detail
        # 面板按百分数直接显示（toFixed(2)+"%"），这里换算成百分数（如 -5.0 表示 -5.0%）
        detail["current_drawdown"] = round(dd * 100, 2)

        if regime == "trend_up":
            detail["threshold"] = -0.03
            detail["type"] = "浅回撤"
            detail["rule"] = "多头趋势下，需要浅回撤≥-3%"
            detail["explanation"] = (
                "在多头趋势中，股价应该快速回撤到位后继续上升。\n"
                "浅回撤（-3% 以内）表示多头力度足，适合建仓。\n"
                "若回撤超过 -3%，说明多头动能不足，需要等待。"
            )
            detail["status"] = "已满足" if dd >= -0.03 else f"未满足（差 {((-0.03) - dd) * 100:.2f}pp）"
        elif regime == "trend_dn":
            detail["threshold"] = -0.10
            detail["type"] = "深回撤"
            detail["rule"] = "空头趋势下，需要深回撤<-10%"
            detail["explanation"] = (
                "在空头趋势中，股价应该深度回撤后再继续下跌。\n"
                "深回撤（< -10%）表示有充分的获利回吐机会，适合建仓。\n"
                "若回撤不足 -10%，说明跌幅还不够深，继续等待。"
            )
            detail["status"] = "已满足" if dd < -0.10 else f"未满足（差 {(dd - (-0.10)) * 100:.2f}pp）"
        else:  # range
            detail["threshold"] = -0.03
            detail["type"] = "浅回撤"
            detail["rule"] = "震荡市中，按浅回撤≥-3% 判断"
            detail["explanation"] = (
                "在震荡市中，没有明确的主方向，保守按浅回撤标准。\n"
                "等待指数破位后确立方向，然后再调整标准。"
            )
            detail["status"] = "已满足" if dd >= -0.03 else f"未满足（差 {((-0.03) - dd) * 100:.2f}pp）"

        return detail

    def get_high_confidence_signals(self, date):
        """获取高置信度建仓信号（仅 signal/approaching 且有连续背离或无背离数据）。
        筛选规则：排除所有 weak 信号 + 单次无效背离，只显示核心信号。"""
        result = self._agg_position_builder(date, filter_high_confidence=True)
        # 更新刷新时间和技术标签
        try:
            _pb_fp = TRACES / f"position_builder_{date}.jsonl"
            result["refreshed_at"] = datetime.fromtimestamp(_pb_fp.stat().st_mtime).strftime("%H:%M:%S")
        except Exception:
            result["refreshed_at"] = ""
        # 批量个股技术标签
        try:
            codes = [r.get("code") for r in result.get("rows", []) if r.get("code")]
            if codes:
                tag_res = self.load_stock_tags_batch(codes, date=date)
                tags_map = tag_res.get("tags", {})
                for r in result.get("rows", []):
                    code = r.get("code")
                    info = tags_map.get(code, {})
                    if info:
                        r["tags"] = info.get("tags", [])
                        r["trend"] = info.get("trend")
                        r["dev365"] = info.get("dev365")
                        r["bias5"] = info.get("bias5")
                        r["up30"] = info.get("up30")
                        r["up30_prev"] = info.get("up30_prev")
                        r["chg5"] = info.get("chg5")
        except Exception:
            _swallow("gui.get_high_confidence_signals")  # 原裸 pass：计数化（P1-6），行为等价
        return result

    def poll_live_bundle(self, date=None, pb_sig=None):
        """10 秒实时刷新的**合并端点**（2026-10-28）：6 次桥往返 → 1 次。

        2026-11-22 P1-4：可选 `pb_sig`（不传 = 现状全量）。pb 大表（数百行 ≈100-300KB）
        每拍全量过串行桥太亏 ⇒ 对 pb rows 内容算 md5 指纹：与前端回传一致 ⇒ pb 键只回
        `{sig, unchanged: true}`（几百字节）；不一致 ⇒ 全量 rows + 新 sig。指纹按**内容**
        派生（含后台自填的技术标签/均线突破），与后端重启、切日期天然兼容。

        为什么（实测）：pywebview 每次 js_api 调用都要在 **UI 线程**上 `Thread.start()`，
        返回时还要抢同一个全局 semaphore —— **空端点 `ping` 都要 0.4~3.8s**，
        `load_buy_confirm_pending`（后端只读两个小 JSON）被拖到 6.4s。耗时与后端计算无关、
        与**调用次数**强相关。而 live 刷新一拍要发 6 个调用：
        live / indices / market_turnover / index_divergence / quotes / refresh_pb
        ⇒ 光桥接就吃掉 3~7s，切 tab 时这些调用还在队列里排着，体感就是"点了没反应"。

        这里在后端**并发**跑这 6 个（都是缓存读，本征毫秒级），一次返回一个 dict。
        任一子项失败只在该键上给 `{"__error__": ...}`，前端按原样降级（保留上一帧），
        不会因为一项挂了整包作废。

        超时：整包 8s 截止（2026-12-07 由「每项 12s 串行等」改）。先到的先收，到点未完成的
        键回 `__error__` 让前端保留上一帧（线程照旧跑完）。
        """
        _d = str(date or datetime.now().strftime("%Y-%m-%d"))[:10]
        jobs = {
            "live": lambda: self.load_live(_d),
            "indices": lambda: self.load_indices(),
            "turnover": lambda: self.load_market_turnover(),
            "divergence": lambda: self.load_index_divergence(),
            "quotes": lambda: self.load_quotes(),
            # P1-4：pb 瘦帧（pb_sig 命中 ⇒ 不带 rows，只回 {sig, unchanged}）
            "pb": lambda: self._pb_slim(self.refresh_pb(_d), pb_sig),
            # 2026-10-28 第二批并入：这两个原本各自挂在一个 10s / 5s 的轮询器上，
            # 后端只是「读小文件 + 比对增量」（本征 <5ms），却各付一次 0.5~3s 的桥往返。
            "signals": lambda: self.poll_new_position_signals(_d),
            "buyconfirm": lambda: self.load_buy_confirm_pending(),
            # 2026-11-02：账户/持仓/交割单台账的文件指纹（3 次 stat，本征微秒级）——
            # 搭这一拍回来，前端据此只重拉「仓位管理器 / 图表分析」，零额外桥往返。
            "state_rev": lambda: self.state_revision(),
        }
        out = {}
        ex = _bundle_executor()          # 常驻池：不再每拍新建/销毁 9 个线程
        futs = {k: ex.submit(fn) for k, fn in jobs.items()}
        # 2026-12-07：原来**每个键各等 12s**，串起来最坏 9×12=108s（p95 已到 14.6s）。
        # 改为**整包 8s 截止**：到点没算完的键回 `__error__`（前端保留上一帧），
        # 先把 bundle 的桥占用钉死，避免一个慢子项拖垮 10s 轮询。
        _deadline = _time_mod.time() + 8.0
        for k, f in futs.items():
            try:
                out[k] = f.result(timeout=max(0.05, _deadline - _time_mod.time()))
            except Exception as e:
                out[k] = {"__error__": f"{type(e).__name__}: {str(e)[:80]}"}
        return _clean(out)

    @staticmethod
    def _pb_slim(result, pb_sig):
        """P1-4 pb 瘦帧：rows 内容指纹命中 ⇒ 只回 {sig, unchanged: true}（不传 pb_sig ⇒ 原样全量）。
        指纹取 rows 全内容（含后台自填的 tags/trend/ma_reclaim 等懒列）⇒ 懒列落地时 sig 变、
        自动补发一次全量；md5(数百行×~1KB) 本征 ~1ms，远小于 deepcopy+桥序列化。"""
        if pb_sig is None or not isinstance(result, dict):
            return result
        import hashlib as _hl
        try:
            sig = _hl.md5(json.dumps(result.get("rows") or [], sort_keys=True,
                                     ensure_ascii=False, default=str).encode("utf-8")
                          ).hexdigest()[:16]
        except Exception:
            return result                          # 指纹算不出来 ⇒ 全量（与不传参一致）
        if str(pb_sig) == sig:
            return {"sig": sig, "unchanged": True}
        out = dict(result)
        out["sig"] = sig
        return out

    # ---------- 轻量 PB 刷新（盘中实时） ----------
    def refresh_pb(self, date):
        """仅重读 position_builder jsonl 并返回聚合结果 + 个股技术标签。"""
        result = self._agg_position_builder(date)
        # fix P0-14: refreshed_at 改为 jsonl 最后写入时间（不再用服务器当前时间冒充"实时"）
        try:
            _pb_fp = TRACES / f"position_builder_{date}.jsonl"
            result["refreshed_at"] = datetime.fromtimestamp(_pb_fp.stat().st_mtime).strftime("%H:%M:%S")
        except Exception:
            result["refreshed_at"] = ""
        # 批量个股技术标签
        try:
            codes = [r.get("code") for r in result.get("rows", []) if r.get("code")]
            if codes:
                tag_res = self.load_stock_tags_batch(codes)
                tags_map = tag_res.get("tags", {})
                for r in result.get("rows", []):
                    code = r.get("code")
                    info = tags_map.get(code, {})
                    if info:
                        r["tags"] = info.get("tags", [])
                        r["trend"] = info.get("trend")
                        r["dev365"] = info.get("dev365")
                        r["bias5"] = info.get("bias5")
                        r["up30"] = info.get("up30")
                        r["up30_prev"] = info.get("up30_prev")
                        r["chg5"] = info.get("chg5")
        except Exception:
            _swallow("gui.refresh_pb")  # 原裸 pass：计数化（P1-6），行为等价
        # 当日「均线回站」+ 突破时刻（2026-10-23 owner，三张表同源）
        try:
            self._attach_ma_reclaim(result.get("rows") or [], date)
        except Exception:
            _swallow("gui.refresh_pb")  # 原裸 pass：计数化（P1-6），行为等价
        return result

    def prewarm_stock_tags(self, date=None):
        """启动预热（2026-10-04）：后台算一次当日建仓池技术标签，避免首次进建仓表标签先空约 20s。
        无返回值；仅触发 load_stock_tags_batch 的后台分支。失败静默（预热不该影响启动）。

        **2026-10-28 加 limit（GUI 卡死第六轮）**：原来一次性把**整个建仓池**（几百只）丢进去，
        每只 ~0.3s、`_BG_PANDAS_SEM` 只有 2 个名额 ⇒ 启动后**头几分钟 2 个核被打满**。
        而 pywebview 的 `js_bridge_call` 是在 **UI 线程**上 `Thread.start()` 的，GIL 被饿住时
        那个 start 就要等 ⇒ 界面表现为"打开就卡死"。
        现在只预热**判定靠前的前 120 只**（正是建仓表首屏会显示的），其余进表时按需算
        （前端本来就有"⏳ 标签 → 轮询补齐"的路径）。
        """
        _LIMIT = 120
        try:
            date = date or datetime.now().strftime("%Y-%m-%d")
            rows = self._agg_position_builder(date).get("rows") or []
            _pri = {"signal": 0, "approaching": 1, "watch_signal": 2}
            rows = sorted(rows, key=lambda r: _pri.get(str((r or {}).get("verdict") or ""), 9))
            codes = [r.get("code") for r in rows if r.get("code")][:_LIMIT]
            if codes:
                self.load_stock_tags_batch(codes)  # 无缓存 ⇒ 起后台算，立即返回
        except Exception:
            _swallow("gui.prewarm_stock_tags")  # 原裸 pass：计数化（P1-6），行为等价

    def prewarm_overview(self):
        """启动预热（2026-10-07）：后台**并发**跑一遍指数板/大盘成交额/成交额历史/指数背离等重端点，
        把冷启动成本（东财重试、多笔指数日线、12+ GM 调用）挪到后台，避免前端首帧在主线程上等十几秒
        （实测这几个端点冷启动合计 ~15s）。失败静默。"""
        from concurrent.futures import ThreadPoolExecutor

        def _safe(fn):
            try:
                fn()
            except Exception:
                _swallow("gui._safe")  # 原裸 pass：计数化（P1-6），行为等价
        try:
            # 2026-10-28：4 并发 → 2。这四个都是"读缓存 + 网络"的重端点，启动瞬间与首帧扇出、
            # 与标签批算抢同一批核；降到 2 只是晚几秒备好，但不会把 UI 线程饿住。
            with ThreadPoolExecutor(max_workers=2,
                                    thread_name_prefix="prewarm-ov") as ex:
                list(ex.map(_safe, [self.load_indices, self.load_market_turnover,
                                    self.load_turnover_history, self.load_index_divergence]))
        except Exception:
            _swallow("gui.prewarm_overview")  # 原裸 pass：计数化（P1-6），行为等价

    def prewarm_holdings_charts(self):
        """启动预热（2026-10-04）：后台**低并发**预热持仓的个股图表缓存。

        为什么：`load_ob_analysis`（持仓日线体检）逐只调 `load_stock_chart`，冷启动实测 **14.3s**
        阻塞在主线程（热路径只需 60ms）。预热把这段冷取数挪到后台，让前端首次调用即命中热缓存。
        并发压到 3：预热是「顺便」，不该和 UI/其它后台任务（如标签批算）抢 CPU/GIL 把整体拖涩。
        失败静默；已在缓存内的标的直接跳过。"""
        try:
            cur = _load_json(HOLDINGS_MANUAL, {})
            codes = []
            for code, info in cur.items():
                if not isinstance(info, dict) or code.startswith("_"):
                    continue
                if not (info.get("qty") or 0):
                    continue  # 已清仓不体检（与 load_ob_analysis 同口径）
                bc = str(code).split("_")[0]
                if bc and bc not in codes:
                    codes.append(bc)
            if not codes:
                return
            if not hasattr(self, "_stock_chart_cache"):
                self._stock_chart_cache = {}   # 先建，避免并发首次各建一份互相覆盖
            from concurrent.futures import ThreadPoolExecutor
            _today = datetime.now().strftime("%Y-%m-%d")

            def _one(c):
                # 建图（当日内存缓存命中则秒回）
                try:
                    self.load_stock_chart(c)
                except Exception:
                    _swallow("gui._one")  # 原裸 pass：计数化（P1-6），行为等价
                # 2026-10-07：顺带预热**技术标签**（持仓体检表要显示标签）。`_stock_tags_from_df`
                # 里最贵的是 30min 趋势 `get_trend30`（~0.8s/只、有 per-code 缓存），预热后
                # `load_ob_analysis` 命中缓存 → 不卡主线程。
                try:
                    import core.chart_cache as _cc2
                    _df = _cc2.load_daily_display(c)
                    if _df is not None and not _df.empty:
                        self._stock_tags_from_df(_df, c)
                except Exception:
                    _swallow("gui._one")  # 原裸 pass：计数化（P1-6），行为等价
            with ThreadPoolExecutor(max_workers=3) as ex:
                list(ex.map(_one, codes))
            # 2026-10-09：预热**持仓体检 30min 快照**（趋势/背离/顶部特征）→ OB 表零计算读取。
            # 只做**磁盘**预热（快、零网络）；**在线**刷新交给 `start_ob_m30_refresher`（启动即触发一次），
            # 避免此处与它重复各算一遍（`_build_m30_snapshot` ~300ms/只）。
            self._warm_ob_m30_disk(codes)
        except Exception:
            _swallow("gui.prewarm_holdings_charts")  # 原裸 pass：计数化（P1-6），行为等价

    def _build_and_save_payloads(self, codes):
        """盘后预下载（小池）：逐只（低并发 3）建图并落盘 `chart_payload/`，供次日**瞬开**。
        已有新鲜 payload 则跳过。返回统计。失败静默。"""
        try:
            import pandas as pd
            import core.chart_cache as _cc
            from concurrent.futures import ThreadPoolExecutor
            codes = [str(c).split("_")[0] for c in (codes or [])]
            stat = {"requested": len(codes), "built": 0, "skipped": 0, "miss": 0}

            def _one(c):
                try:
                    if _cc.load_payload(c):
                        return "skip"
                    df = _cc.load_daily_display(c)
                    if df is None or df.empty:
                        from core.position_builder import fetch_daily_kline
                        df = fetch_daily_kline(c)
                    if df is None or df.empty:
                        return "miss"
                    try:
                        from core.market_data import get_provider
                        df = get_provider().append_forming_bar(df, c)
                    except Exception:
                        _swallow("gui._one")  # 原裸 pass：计数化（P1-6），行为等价
                    df = df.copy()
                    df["date"] = pd.to_datetime(df["date"])
                    df = df.sort_values("date").reset_index(drop=True)
                    rows = [{"date": str(_r.date), "open": float(_r.open), "close": float(_r.close),
                             "high": float(_r.high), "low": float(_r.low), "volume": float(_r.volume)}
                            for _r in df.itertuples(index=False)]
                    out = {"code": c, "name": c, "available": False, "error": ""}
                    res = self._build_chart_from_df(df, out, c)
                    if res.get("available") and _cc.save_payload(c, res, rows):
                        return "built"
                except Exception:
                    return "err"
                return "miss"

            with ThreadPoolExecutor(max_workers=3) as ex:
                for r in ex.map(_one, codes):
                    if r == "built":
                        stat["built"] += 1
                    elif r == "skip":
                        stat["skipped"] += 1
                    else:
                        stat["miss"] += 1
            return stat
        except Exception as e:
            return {"error": str(e)[:120]}

    def recompute_pb(self, date):
        """盘后重跑建仓扫描。返回 {position_builder, error?}。
        重跑用 eod 档、不推送飞书（避免重复打扰）；run_position_scan 会更新 watchlist_buy。
        fix 2026-08-27: 不再静默吞异常——失败记录并随返回带 error，前端可见。
        fix 2026-08-27(2): 重跑前热重载 config/timing_gate/position_builder——GUI 进程常驻，
        不重启时 import 缓存的是启动时的旧模块，"盘后重跑"会跑旧逻辑。重载顺序保证依赖新鲜：
        config → position_builder → timing_gate（timing_gate 顶部 from position_builder import）。
        重载失败回退普通 import（用当前内存模块），不阻断重跑。"""
        err = None
        # 1) 重跑建仓扫描（eod 档）
        try:
            import importlib
            try:
                import config as _cfg
                import core.position_builder as _pb_mod
                import core.timing_gate as _tg_mod
                importlib.reload(_cfg)
                importlib.reload(_pb_mod)
                importlib.reload(_tg_mod)
            except Exception as _re:
                print(f"⚠️ 模块热重载失败（回退当前内存模块）: {str(_re)[:120]}")
            from core.position_builder import run_position_scan
            run_position_scan(date_str=date, scan_type="eod", silent=True, no_feishu=True)
        except Exception as e:
            err = str(e)[:200]
            print(f"⚠️ 盘后重跑建仓扫描失败: {err}")
        # 2) 历史日：预算「30min 判定」列（读磁盘 30min 缓存截到该日，零网络）写入缓存，
        #    使刷新后的建仓表带出该列；今日走实时轻量缓存路径（_agg_position_builder），不在此算。
        #    同批预算「仓位结构」列（纯磁盘 5min/30min + 日线，零网络）。
        if date != datetime.now().strftime("%Y-%m-%d"):
            try:
                _rows = self._agg_position_builder(date).get("rows") or []
                for _r in _rows:
                    if _r.get("code"):
                        self._pb_m30_hist_verdict(_r["code"], date, compute=True)
                # 仓位结构**必须异步**：纯磁盘也算得慢（单只中位 0.72s、50 只 ≈55s）——
                # 原来同步跑在这里，把前端 20s 投递层上限打爆（2026-10-11 报「重跑失败: 超时」）。
                self._kick_pb_struct_hist_warm(
                    [_r.get("code") for _r in _rows if _r.get("code")], date)
            except Exception:
                _swallow("gui.recompute_pb")  # 原裸 pass：计数化（P1-6），行为等价
        # 3) 聚合新 trace（含技术标签）
        pb = self.refresh_pb(date)
        out = {"position_builder": pb}
        if err:
            out["error"] = err
        return _clean(out)

    # ---------- 内部聚合 ----------
    def _load_stage_board(self):
        sb = _load_json(OUT / "stage_board.json", {})
        return sb.get("stages", [])

    def _prev_day_score_map(self, date):
        """**上一个有 trace 的交易日**里每只票的综合得分 → {code: score}。

        2026-10-21 owner：建仓表「得分」旁要一个 ↑/↓，表示**相比昨天**在升还是在降。
        口径与表格里的「得分」同源：同一只票取该日 `scan_time` **最新**那条记录的
        `composite_score`（不是当日最高分快照 —— 那张是 `_eod_best_score` 的老口径）。

        性能：单日 trace 5~6MB / 2700+ 行，按 `(日期, mtime)` 缓存 ⇒ 上一交易日的文件当天
        不会再变，整个进程生命周期里最多解析一次；`refresh_pb` 每 10s 调一次也不会重读。
        """
        try:
            d0 = str(date)
            files = sorted(TRACES.glob("position_builder_*.jsonl"),
                           key=lambda p: p.stem.rsplit("_", 1)[-1])
            prev = None
            for fp in files:
                d = fp.stem.rsplit("_", 1)[-1]
                if d < d0:
                    prev = (d, fp)          # 取"最近的一个更早日期"（跳过周末/节假日）
            if prev is None:
                return {}
            _d, _fp = prev
            try:
                _mt = _fp.stat().st_mtime
            except Exception:
                return {}
            hit = _PREV_SCORE_CACHE.get(_d)
            if hit and hit[0] == _mt:
                return hit[1]
            out, _last_t = {}, {}
            for line in _fp.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                c = r.get("code")
                if not c:
                    continue
                t = r.get("scan_time") or ""
                if c not in _last_t or t > _last_t[c]:
                    _last_t[c] = t
                    out[c] = r.get("composite_score")
            if len(_PREV_SCORE_CACHE) >= 3:
                _PREV_SCORE_CACHE.clear()          # 只留最近几天，别无限长
            _PREV_SCORE_CACHE[_d] = (_mt, out)
            return out
        except Exception:
            return {}

    # 2026-10-24 owner：「建仓信号扫描 站上5日线该绿、破了该红，现在全是白的」。
    # 根因：整行底色读的是 trace 里的 `timing_features.above_ma5`，而**历史日/旧 trace 根本没有这个字段**
    # （4月8日那天 49 行全是 None）⇒ 不着色。这里按**该日期**的本地日线补齐，带 (码,日期,mtime) 缓存。
    _PB_TF_CACHE: dict = {}

    # 2026-11-11 owner：「把 30min判定 列换成站上5日线的天数（从第一次站上算起，用醒目 logo）」。
    # 全表共用：持仓股 / 建仓信号扫描 / 市场风向标 三张表都挂这个字段。
    _MA5_STREAK_CACHE: dict = {}
    # 2026-12-15：`_ma5_streak_info` 的「截至昨日的状态」缓存（键**不含**实时价）。
    # 盘中实时价每几秒变，旧缓存键 (filekey, date, live_px) 几乎永不命中 ⇒ 每次
    # `_with_struct` 都在 js_api 线程重扫全池 800 根日线（实测 300 只 4.2s、界面卡顿）。
    _MA5_STREAK_BASE: dict = {}
    _MA5_STREAK_BASE_MAX = 12000

    @staticmethod
    def _ma5_runs_state(cl):
        """收盘序列 → (streak, prev, cur_break, prev_break) 原始状态（无展示规则）。<5 根 → None。

        与旧实现逐字等价（滚动和替代切片求和，避免每根创建 slice 对象）。
        """
        n = len(cl)
        if n < 5:
            return None
        runs = []
        s = float(cl[0]) + float(cl[1]) + float(cl[2]) + float(cl[3]) + float(cl[4])
        for k in range(4, n):
            if k > 4:
                s += float(cl[k]) - float(cl[k - 5])
            ab = bool(float(cl[k]) > s / 5.0)
            if runs and runs[-1][0] == ab:
                runs[-1][1] += 1
            else:
                runs.append([ab, 1])
        if not runs:
            return None
        streak = runs[-1][1] if runs[-1][0] else 0
        cur_break = 0 if runs[-1][0] else runs[-1][1]
        if runs[-1][0]:
            prev_break = runs[-2][1] if len(runs) >= 2 and not runs[-2][0] else 0
            prev = runs[-3][1] if len(runs) >= 3 and runs[-3][0] else 0
        else:
            prev = runs[-2][1] if len(runs) >= 2 and runs[-2][0] else 0
            prev_break = runs[-3][1] if len(runs) >= 3 and not runs[-3][0] else 0
        return (streak, prev, cur_break, prev_break)

    @staticmethod
    def _ma5_append_state(state, ab):
        """单步状态转移：在旧状态上追加今日涨/跌破 MA5 的一天（O(1)，语义=旧实现 runs 追加）。"""
        streak, prev, cur_break, prev_break = state
        if ab:
            if streak > 0:
                return (streak + 1, prev, 0, prev_break)
            return (1, prev, 0, cur_break)
        if streak > 0:
            return (0, streak, 1, prev_break)
        return (0, prev, cur_break + 1, prev_break)

    @staticmethod
    def _norm_ymd(date=None) -> str:
        s = str(date or "").strip()
        if len(s) >= 10 and s[4] == "-":
            return s[:10]
        if len(s) == 8 and s.isdigit():
            return f"{s[:4]}-{s[4:6]}-{s[6:]}"
        return datetime.now().strftime("%Y-%m-%d")

    @classmethod
    def _ma5_series(cls, base):
        """日线缓存 → `(key, dates, closes, forming)`，走 `core.chart_cache` 的**全进程共享**投影层。

        2026-11-13（GUI 卡顿）：**不要自己解析**。单档 80KB JSON 冷解析 ≈7~14ms，猎手/建仓表
        每轮 254 只 ⇒ 秒级；自己再维护一份 LRU 还会与「板块站上均线宽度」各解析一遍。
        `daily_close_series_keyed` 与后者共用同一份 LRU（6000 档 / ~77MB 行预算），一次解析全表复用；
        它顺手返回本层的键（路径, mtime_ns, size），**省掉本函数自己那次 `stat`**
        （本机实测 `nt.stat` ≈1.5ms/次，几百只就是 0.4s）。
        """
        from core.chart_cache import daily_close_series_keyed
        return daily_close_series_keyed(_DAILY_KLINE_DIR / f"{base}.json")

    @classmethod
    def _live_price_for(cls, base, day):
        """QuoteBus 共享档里的**当日实时价**；非当日/无价 ⇒ None。

        **纯读共享档、零网络**（`peek_quotes`）：与前端「现价」列同源（都走 QuoteBus），
        但绝不为了一列徽标去打腾讯。超过 180s 没刷新的档也不用（宁可用昨日收盘口径）。
        """
        try:
            from core.market_data.quote_bus import peek_quotes
            q = (peek_quotes([base], max_age_sec=180.0) or {}).get(base) or {}
        except Exception:
            return None
        try:
            if str(q.get("ts_date") or "")[:10] != day:
                return None
            px = float(q.get("price") or 0.0)
        except (TypeError, ValueError):
            return None
        return px if px > 0 else None

    @classmethod
    def _ma5_streak(cls, code, date=None):
        """当前**连续站上 5 日线**的天数（兼容旧调用；内部走 `_ma5_streak_info`）。"""
        info = cls._ma5_streak_info(code, date)
        return None if info is None else info[0]

    @classmethod
    def _ma5_streak_prev(cls, code, date=None):
        """**上一轮**站上 5 日线的总天数（当前轮之前最近一段连续站上）。"""
        info = cls._ma5_streak_info(code, date)
        return None if info is None else info[1]

    @classmethod
    def _ma5_streak_break(cls, code, date=None):
        """**当前**连续跌破 5 日线的天数（站上时为 0）。"""
        info = cls._ma5_streak_info(code, date)
        return None if info is None else info[2]

    @classmethod
    def _ma5_streak_prev_break(cls, code, date=None):
        """**上一轮**连续跌破 5 日线的天数（当前上方轮次之前的破线）。"""
        info = cls._ma5_streak_info(code, date)
        return None if info is None else info[3]

    @classmethod
    def _ma5_streak_fields(cls, code, date=None):
        """一次返回 (streak, prev, cur_break, prev_break) 四元组；等价 4 个方法各调一次，
        但只走一次 `_ma5_streak_info`（2026-12-17 GUI 卡顿：多处 4 连调 × 数百只 = 4×日线/QuoteBus）."""
        return cls._ma5_streak_info(code, date)

    @classmethod
    def _ma5_streak_info(cls, code, date=None):
        """当前连续天数 + 上一轮总天数（含截至 date 的最后一个交易日）。

        口径：从最近一根日线往前回溯，`收盘 > 当日 MA5(含当日)` 连续成立的天数；
        **从这一轮的第一次站上开始算**，跌破即归零。今天在 MA5 下方 → 0。

        2026-11-13 owner：「站上5日线的数字没有实时更新」。原来只读**已落盘**日线 ⇒ 盘中
        今日那根要么还没有（数字停在昨天）、要么是 15min TTL 的 forming 快照（旧价）。
        现在 `date==今天` 且已开盘时，今日那根用 QuoteBus 的**实时价**顶替（forming 根）
        或追加（尚未落盘）；缓存里已是**确认收盘根**（today 不在 forming 里）时不顶替。
        按 (文件键, 日期, 实时价) 记忆（文件键含 mtime/size，改写即失效）；无缓存/不足 5 根 → None。
        """
        base = str(code or "").split("_")[0]
        if len(base) != 6 or not base.isdigit():
            return None
        d = cls._norm_ymd(date)
        try:
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            live_px = None
            # 09:30 前不顶替：集合竞价快照会造出假当日根（见 memory preopen_placeholder_bar_fake_daily）
            if d == today and now.strftime("%H:%M") >= "09:30":
                live_px = cls._live_price_for(base, today)
            key, dates, closes, forming = cls._ma5_series(base)
            if key is None or not dates:
                return None
            end = len(dates)
            if d < dates[-1]:                     # 历史日：截到 ≤ d 的最后一根
                while end > 0 and dates[end - 1] > d:
                    end -= 1
                if end == 0:
                    return None
            # 2026-11-13：**过去某天仍挂 forming** 的那根是盘中快照、不是收盘（11-12 全池 2050 只）。
            # 与展示层/`daily_repair` 同一条纪律：没被真数据确认的 bar **不许**当收盘用 ——
            # 宁可少一根（用前一日 + 今日实时价），也别用 603955 那种 37.18（真值 33.35）算 MA5。
            if end > 1 and dates[end - 1] < today and dates[end - 1] in forming:
                end -= 1
            # ── 2026-12-15 性能修复：实时价不再进缓存键 ────────────────────────
            # 旧实现 ck=(key, d, live_px)：盘中 live_px 每几秒变 ⇒ 缓存几乎永不命中
            # ⇒ 每次 `_with_struct`（js_api 线程同步）都把全池日线重扫一遍（300 只 4.2s；
            # load_stock_tags_batch 2~8s 卡顿的根因）。改为：
            #   ① 截至「基准长度」的原始状态按 (key, d, base_len) 缓存（**不含实时价**）；
            #   ② 今日实时价只做一次 O(1) 的单步状态转移（与旧 runs 追加逐字等价）。
            base_len = end
            today_px = None
            if live_px is not None and dates[-1] <= today:   # 缓存里有"未来根"就不掺实时价
                if dates[end - 1] == today:
                    if today in forming:          # 当日 forming 快照 ⇒ 用实时价顶替（去掉该行）
                        today_px = live_px
                        base_len = end - 1
                else:                             # 今天还没落盘 ⇒ 追加当日临时根
                    today_px = live_px
            if base_len < 4 and today_px is not None:
                # 极端新股（基准不足 4 根）：直接全量算（旧行为），不值得为它维护增量状态
                cl = list(closes[:base_len]) + [today_px]
                st = cls._ma5_runs_state(cl)
                if st is None:
                    return None
                streak, prev, cur_break, prev_break = st
                if streak == 0 and cur_break == 1:
                    prev = None
                return (streak, prev, cur_break, prev_break)
            bck = (key, d, base_len)
            state = cls._MA5_STREAK_BASE.get(bck)
            if state is None:
                state = cls._ma5_runs_state(closes[:base_len])
                if state is None:
                    return None
                if len(cls._MA5_STREAK_BASE) > cls._MA5_STREAK_BASE_MAX:
                    cls._MA5_STREAK_BASE.clear()
                cls._MA5_STREAK_BASE[bck] = state
            if today_px is not None:
                ck = (bck, today_px)
                hit = cls._MA5_STREAK_CACHE.get(ck)
                if hit is not None:
                    return hit
                s4 = 0.0
                for _j in range(base_len - 4, base_len):
                    s4 += float(closes[_j])
                ab = bool(float(today_px) > (s4 + float(today_px)) / 5.0)
                state = cls._ma5_append_state(state, ab)
            else:
                ck = (bck, None)
                hit = cls._MA5_STREAK_CACHE.get(ck)
                if hit is not None:
                    return hit
            streak, prev, cur_break, prev_break = state
            # 2026-12-04 owner：今天**第一天跌破** 5 日线时，上一轮站上天数口径不稳定
            # （刚结束的这轮是否算"上一轮"有歧义）⇒ 不展示，避免误读。
            if streak == 0 and cur_break == 1:
                prev = None
            res = (streak, prev, cur_break, prev_break)
            if len(cls._MA5_STREAK_CACHE) > 8000:
                cls._MA5_STREAK_CACHE.clear()
            cls._MA5_STREAK_CACHE[ck] = res
            return res
        except Exception:
            return None

    @classmethod
    def _backfill_timing_features(cls, rows, date):
        """给缺 `above_ma5` 的行补上（用 ≤ 该日的本地日线收盘算 MA5/MA20）。"""
        d = str(date)[:10]
        for row in rows:
            if not isinstance(row, dict):
                continue
            tf = row.get("timing_features")
            if isinstance(tf, dict) and tf.get("above_ma5") is not None:
                continue
            code = str(row.get("code") or "").split("_")[0]
            if not code:
                continue
            try:
                fp = _DAILY_KLINE_DIR / f"{code}.json"
                mt = fp.stat().st_mtime_ns
                ck = (code, d, mt)
                hit = cls._PB_TF_CACHE.get(ck)
                if hit is None:
                    rs = json.loads(fp.read_text(encoding="utf-8")).get("rows") or []
                    rs = [r for r in rs if str(r.get("date"))[:10] <= d]
                    if len(rs) < 20:
                        continue
                    cs = [float(r.get("close") or 0) for r in rs]
                    cur = cs[-1]
                    if not (cur > 0):
                        continue
                    hit = (bool(cur > sum(cs[-5:]) / 5.0),
                           bool(cur > sum(cs[-20:]) / 20.0) if len(cs) >= 20 else None)
                    if len(cls._PB_TF_CACHE) > 4000:
                        cls._PB_TF_CACHE.clear()
                    cls._PB_TF_CACHE[ck] = hit
                tf = dict(tf) if isinstance(tf, dict) else {}
                if tf.get("above_ma5") is None:
                    tf["above_ma5"] = hit[0]
                if tf.get("above_ma20") is None:
                    tf["above_ma20"] = hit[1]
                row["timing_features"] = tf
            except Exception:
                continue

    def _agg_position_builder(self, date, filter_high_confidence=False):
        fp = TRACES / f"position_builder_{date}.jsonl"
        # P0-2：指纹缓存命中 → 直接返回上次聚合结果（deepcopy，防调用方原位改写污染缓存）。
        # 指纹 = position_builder jsonl + watchlist_buy.json + holdings_manual.json
        #        + holdings_auto.json（load_auto 底层文件）4 个 (mtime, size) 元组；
        # key 含 (date, filter_high_confidence) ⇒ 跨天/参数变化天然失效。
        _cache_key = (str(date), bool(filter_high_confidence))
        _fp_now = (
            _file_sig(fp),
            _file_sig(STATE_DIR / "watchlist_buy.json"),
            _file_sig(HOLDINGS_MANUAL),
            _file_sig(STATE_DIR / "holdings_auto.json"),
        )
        with _PB_AGG_LOCK:
            _hit = _PB_AGG_CACHE.get(_cache_key)
            if _hit is not None and _hit[0] == _fp_now:
                return copy.deepcopy(_hit[1])
        wl = _load_json(STATE_DIR / "watchlist_buy.json", {})
        wl_stocks = wl.get("stocks", {})
        holdings = _load_json(HOLDINGS_MANUAL, {})
        empty = {"has_data": True, "counts": {}, "by_code": {}, "rows": [],
                 "cond_labels": COND_LABELS, "note": "", "progress": {}}

        verdicts = Counter()
        by_code = {}
        scanned_codes = set()
        latest_by_code = {}  # fix P0-13/P0-14: 每 code 最新一条扫描记录
        if fp.exists():
            try:
                lines = open(fp, encoding="utf-8").read().splitlines()
            except Exception:
                lines = []
            for line in lines:
                line = line.strip()
                if not line: continue
                try: r = json.loads(line)
                except Exception: continue
                code = r.get("code")
                if not code: continue
                scanned_codes.add(code)
                # fix P0-14: 跟踪每 code 最新记录（按 scan_time）
                _prev = latest_by_code.get(code)
                if _prev is None or (r.get("scan_time") or "") > (_prev.get("scan_time") or ""):
                    latest_by_code[code] = r
                st = r.get("scan_type", "manual")
                bucket = by_code.setdefault(code, {}).setdefault(
                    st, {"latest": None, "best": None, "scans": 0})
                bucket["scans"] += 1
                score = r.get("composite_score") or 0
                if bucket["latest"] is None or (r.get("scan_time") or "") > (
                    bucket["latest"].get("scan_time") or ""):
                    bucket["latest"] = r
                if bucket["best"] is None or score > (bucket["best"].get("composite_score") or 0):
                    bucket["best"] = r

        # fix P0-13: counts 按 code 去重后统计各 code 最新 verdict 的股票数（不再是扫描记录行数）
        # fix 2026-08-25: 已从股池删除的（不在 watchlist 且非持仓）不再展示 → 删除按钮后 refresh_pb 不再"复活"
        def _is_holding(code: str) -> bool:
            return bool((holdings.get(code) or {}).get("qty") or 0) or \
                bool((holdings.get(code.split("_")[0]) or {}).get("qty") or 0)
        # 建仓表可见性（**2026-10-17 owner：持仓股一律不出现**；**2026-11-17 例外：手动加的放行**）
        #
        # 沿革：2026-08-30 曾用 auto_pool.is_manual 隐藏 auto 标的 → 导致「添加成功却看不到」
        #       （600584）；2026-09-20 改成「持仓股 + 股池里的都显示」；
        #       2026-10-17 改为**已有底仓的票不该出现在"建仓候选"** —— 属「持仓体检」，
        #       列在这里会让人误以为还要再建一次。
        #       2026-11-17 owner 报「002690 加了看不到」⇒ 显式「+ 添加」的持仓票**放行**
        #       （判据 = watchlist_buy 条目的 `manual_added_at`），行上标「持仓N股」，
        #       用来直接看补仓/加仓信号；自动纳入、没显式加过的持仓仍隐藏。
        # 手动盘 / 自动盘**任一** qty>0 都算持仓（自动盘目前是仿真，但口径一致）。
        _auto_hold = set()
        _auto_qty = {}
        try:
            from core.holdings_repo import load_auto as _load_auto
            for _c, _h in (_load_auto() or {}).items():
                _q = int((_h or {}).get("qty") or 0)
                if _q > 0:
                    _auto_hold.add(str(_c))
                    _auto_qty[str(_c)] = _q
        except Exception:
            _auto_hold = set()
            _auto_qty = {}

        def _held(code: str) -> bool:
            c0 = str(code).split("_")[0]
            return _is_holding(code) or c0 in _auto_hold or str(code) in _auto_hold

        def _explicit_added(code: str) -> bool:
            """是否被「+ 添加」显式加进股池（2026-11-17 新字段 `manual_added_at`）。"""
            return bool((wl_stocks.get(code) or {}).get("manual_added_at"))

        def _visible(code: str) -> bool:
            # 必须还在股池里（watchlist_buy），且**不是持仓**；
            # 2026-11-17 owner：「手动加的持仓票也显示」—— 显式添加过的持仓票放行
            # （行上带「持仓N股」徽章），其余持仓仍按 10-17 规则隐藏，避免自动纳入的底仓
            # 混进建仓候选。
            if code not in wl_stocks:
                return False
            return (not _held(code)) or _explicit_added(code)

        for code, r in latest_by_code.items():
            if not _visible(code):
                continue
            verdicts[r.get("verdict", "")] += 1

        # 扫描过的：正常聚合
        # 2026-10-21：上一交易日的得分（前端在得分旁画 ↑/↓）。取一次即可，函数内部按日缓存。
        _prev_scores = self._prev_day_score_map(date)
        rows = []
        for code, rec in by_code.items():
            if not _visible(code):
                continue
            # fix P0-14: 行选择改为最新一条扫描记录（不再取当日最高分快照）
            eod = (rec.get("eod") or {}).get("latest")
            intraday = (rec.get("intraday") or {}).get("latest")
            row = dict(latest_by_code.get(code) or eod or intraday or {})
            row["_eod_best_score"] = (eod or {}).get("composite_score")
            row["_intraday_best_score"] = (intraday or {}).get("composite_score")
            row["_scans"] = sum(v.get("scans", 0) for v in rec.values())
            row.setdefault("scan_time", "")  # fix P0-14: 每行确保带 scan_time 字段
            # 上一个有 trace 的交易日得分（None = 昨日没扫过这只票 ⇒ 前端不画箭头，别画成"持平"）
            _p = _prev_scores.get(code)
            if isinstance(_p, str):           # 旧 trace 里偶有字符串分数
                try:
                    _p = float(_p)
                except ValueError:
                    _p = None
            row["score_prev"] = _p if isinstance(_p, (int, float)) and not isinstance(_p, bool) else None
            # fix 2026-08-20: in_holdings 实时对齐 holdings.json（qty>0 才算持仓，trace/watchlist 字段可能陈旧）
            # 2026-11-17：改用手动盘+自动盘同口径（_held）—— 显式添加的持仓票会出现在表里，
            # 「持仓」徽章必须对自动盘持仓也成立，并带上股数（前端显示「持仓600股」）。
            row["in_holdings"] = _held(code)
            _hq = int((holdings.get(code) or holdings.get(code.split("_")[0]) or {}).get("qty") or 0)
            if _hq <= 0:
                _hq = int(_auto_qty.get(str(code)) or _auto_qty.get(str(code).split("_")[0]) or 0)
            if _hq > 0:
                row["held_qty"] = _hq
            row["manual_added"] = _explicit_added(code)
            # P3-2 池分管：pool 标注（优先 holdings 权威源，回退 watchlist，缺省 manual），供 GUI 池筛选
            row["pool"] = (holdings.get(code) or {}).get("pool") or \
                (wl_stocks.get(code) or {}).get("pool") or "manual"
            rows.append(row)

        # 未扫描的 watchlist 股票：monitoring/signal → "等待扫描"；archived → "已停用"（可见但不参与扫描）
        pending = 0
        archived_cnt = 0
        for code, info in wl_stocks.items():
            if not isinstance(info, dict): continue
            if not _visible(code): continue   # fix 2026-08-30: auto 池且未持有 → 隐藏（属自动盘 tab）
            if code in scanned_codes: continue
            status = info.get("status")
            if status not in ("monitoring", "signal", "archived", None): continue
            # fix 2026-08-20: qty>0 才算持仓（已清仓的 holdings 记录不算）
            in_hold = _held(code)
            is_archived = status == "archived"
            _hq = int((holdings.get(code) or holdings.get(code.split("_")[0]) or {}).get("qty") or 0)
            if _hq <= 0:
                _hq = int(_auto_qty.get(str(code)) or _auto_qty.get(str(code).split("_")[0]) or 0)
            rows.append({
                "code": code, "name": info.get("name", code),
                "verdict": "archived" if is_archived else "pending",
                "composite_score": 0,
                "conditions": {},
                "suggested_qty": 0, "suggested_price": 0, "capital_required": 0,
                "in_holdings": in_hold,
                **({"held_qty": _hq} if _hq > 0 else {}),
                "manual_added": _explicit_added(code),
                "pool": (holdings.get(code) or {}).get("pool") or info.get("pool") or "manual",  # P3-2 池分管：GUI 池筛选（优先 holdings）
                "scan_type": "已停用" if is_archived else (
                    "自动盘(不手动扫)" if info.get("pool") == "auto" else "等待扫描"),
                "scan_time": "",  # fix P0-14: 每行确保带 scan_time 字段
                "_scans": 0,
            })
            if is_archived: archived_cnt += 1
            else: pending += 1

        # 2026-10-24 owner：「建仓表站上5日线该绿、破了该红，现在全是白的」。
        # 两个原因都要补：① 历史日/旧 trace 没有 `timing_features`；② 那天**根本没扫过**
        # （4月8日 traces 里没有 position_builder 文件 ⇒ 49 行全是"等待扫描"行，天然没有特征）。
        # 统一用**该日期的本地日线**补 above_ma5/above_ma20（带 mtime 缓存，49 行毫秒级）。
        try:
            self._backfill_timing_features(rows, date)
        except Exception:
            _swallow("gui._agg_position_builder")  # 原裸 pass：计数化（P1-6），行为等价

        rows.sort(key=lambda x: -(x.get("composite_score") or 0))
        verdicts["pending"] = pending
        verdicts["archived"] = archived_cnt
        no_data_count = verdicts.get("insufficient_data", 0)
        note_parts = []
        if no_data_count: note_parts.append(f"{no_data_count}只无快照")
        if pending: note_parts.append(f"{pending}只等待首次扫描")
        if archived_cnt: note_parts.append(f"{archived_cnt}只已停用")
        note = " · ".join(note_parts) if note_parts else ""

        total = len([c for c in wl_stocks if _visible(c)])  # fix 2026-08-30: 分母=手动盘可见候选数（auto 池未持有已隐藏）
        progress = {
            "total_candidates": total,
            "scanned": len(scanned_codes),
            # fix P0-13: online_fetched 字段名保留，语义改为"当日已扫描股票数"（前端改标签）
            "online_fetched": len(scanned_codes),
            "no_data": no_data_count,
            "pending": pending,
        }
        # 技术标签：仅当天附加（当天日线缓存新鲜，批量秒回；历史日缓存过期会走网络，跳过避免拖慢）
        if date == datetime.now().strftime("%Y-%m-%d"):
            try:
                codes = [r.get("code") for r in rows if r.get("code")]
                if codes:
                    tag_res = self.load_stock_tags_batch(codes)
                    tags_map = tag_res.get("tags", {})
                    for r in rows:
                        info = tags_map.get(r.get("code"), {})
                        if info:
                            r["tags"] = info.get("tags", [])
                            r["trend"] = info.get("trend")
            except Exception:
                _swallow("gui._visible")  # 原裸 pass：计数化（P1-6），行为等价

        # 持仓股背离兜底（2026-09-20 owner 要求"持仓股的背离也要显示"）：
        # 自动池由 _gm 侧扫描，那条路径**不产出背离**（_gm/signals/position_builder.py
        # 无背离逻辑，且其 docstring 声明"纯函数，无 IO"，不该塞网络调用）⇒ 自动池持仓
        # 的背离列恒为"—"。这里对**持仓且无背离数据**的行补算一次。
        # 与上面的技术标签同策略：仅当天、逐只 try、失败静默。
        # 成本受控：只补持仓（~17 只）× 每 (票,周期) 当日文件缓存 ⇒ 首次刷新后基本无网络。
        if date == datetime.now().strftime("%Y-%m-%d"):
            _need = [r for r in rows
                     if r.get("code") and r.get("in_holdings") and not r.get("divergence_detail")]
            if _need:
                _memo = getattr(self, "_div_memo", None)
                if _memo is None:
                    _memo = self._div_memo = {}
                try:
                    from analysis.divergence import detect_minute_divergence_detail as _det_div
                    for r in _need:
                        _c = r["code"]
                        if _c not in _memo:
                            try:
                                _memo[_c] = _det_div(_c) or {}
                            except Exception:
                                _memo[_c] = {}
                        _d = _memo[_c]
                        if _d:
                            r["divergence_detail"] = _d
                            r["divergence"] = {k: v["type"] for k, v in _d.items()}
                except Exception:
                    _swallow("gui._visible")  # 原裸 pass：计数化（P1-6），行为等价

        # 建仓表「30min 判定」列（2026-10-09）：与体检表同口径，主线程**只读轻量缓存、零计算**；
        # 未热 → 该行显示「计算中」，同时后台预热整池（每 30min 时段一次，~0.9s）。
        # 历史日（2026-10-10）：读「扫描该日」时预存的历史判定（`_PB_M30_HIST`）；**不在浏览历史时现算**
        # （load_day 会频繁切日，现算会拖慢；历史日判定由 recompute_pb 预算好）。
        _pb_m30_pending = False
        _is_today = (date == datetime.now().strftime("%Y-%m-%d"))
        if _is_today:
            _codes = [r.get("code") for r in rows if r.get("code")]
            for r in rows:
                if not r.get("code"):
                    continue
                _v = self._m30_verdict_pb(r["code"])
                r["m30_verdict"] = _v
                _ms = self._ma5_streak_fields(r["code"], date)
                if _ms is None:
                    r["ma5_streak"] = r["ma5_streak_prev"] = None
                    r["ma5_streak_prev_break"] = r["ma5_streak_break"] = None
                else:
                    r["ma5_streak"], r["ma5_streak_prev"], \
                        r["ma5_streak_break"], r["ma5_streak_prev_break"] = _ms
                if _v.get("level") == "pending":
                    _pb_m30_pending = True
            if _pb_m30_pending and _codes:
                self._kick_pb_m30_warm(_codes)
        else:
            for r in rows:
                if not r.get("code"):
                    continue
                _v = self._pb_m30_hist_verdict(r["code"], date, compute=False)
                if _v:
                    r["m30_verdict"] = _v
                _ms = self._ma5_streak_fields(r["code"], date)
                if _ms is None:
                    r["ma5_streak"] = r["ma5_streak_prev"] = None
                    r["ma5_streak_prev_break"] = r["ma5_streak_break"] = None
                else:
                    r["ma5_streak"], r["ma5_streak_prev"], \
                        r["ma5_streak_break"], r["ma5_streak_prev_break"] = _ms

        # 建仓表「仓位结构」列（2026-10-11）：30min/10min 结构参考（止损位/阻力/补仓档/阶段），
        # 供**仓位管理**用。与 30min 判定列同纪律：主线程只读缓存；未热 → 后台预热整池。
        # ⚠️ 不是买卖信号（见模块纪律）；历史日走纯磁盘 `_pb_struct_hist`。
        _pb_struct_pending = False
        if _is_today:
            _scodes = [r.get("code") for r in rows if r.get("code")]
            for r in rows:
                if not r.get("code"):
                    continue
                _s = self._pb_struct_get(r["code"])
                r["structure"] = _s
                if _s.get("pending"):
                    _pb_struct_pending = True
            if _pb_struct_pending and _scodes:
                self._kick_pb_struct_warm(_scodes)
        else:
            for r in rows:
                if not r.get("code"):
                    continue
                _s = self._pb_struct_hist(r["code"], date, compute=False)
                if _s:
                    r["structure"] = _s

        _out = {
            "has_data": True,
            "counts": dict(verdicts),
            "by_code": by_code,
            "rows": self._filter_high_confidence_signals(rows) if filter_high_confidence else rows,
            "cond_labels": COND_LABELS,
            "note": note,
            "progress": progress,
        }
        if _pb_m30_pending:
            _out["pb_m30_pending"] = True
        # P0-2：写入指纹缓存（只留最新一次，避免历史日期/参数组合堆积；
        # 存 deepcopy，之后调用方对 _out/rows 的改写不影响缓存副本）
        with _PB_AGG_LOCK:
            _PB_AGG_CACHE.clear()
            _PB_AGG_CACHE[_cache_key] = (_fp_now, copy.deepcopy(_out))
        return _out

    def _filter_high_confidence_signals(self, rows: list) -> list:
        """过滤仅保留有连续背离的信号。
        规则：必须有任何连续背离（m30 或 m60 的 consec=true），verdict 无限制。"""
        filtered = []
        for row in rows:
            div_detail = row.get("divergence_detail") or {}
            m60 = div_detail.get("m60", {})
            m30 = div_detail.get("m30", {})

            # 唯一条件：必须有连续背离
            has_consecutive_divergence = m60.get("consec") or m30.get("consec")

            if has_consecutive_divergence:
                # 计算优先级：60分钟连续底背离最优
                priority = 0
                if m60.get("type") == "底背离" and m60.get("consec"):
                    priority = 100
                elif m60.get("type") == "顶背离" and m60.get("consec"):
                    priority = 90
                elif m30.get("type") == "底背离" and m30.get("consec"):
                    priority = 80
                elif m30.get("type") == "顶背离" and m30.get("consec"):
                    priority = 70
                else:
                    priority = 50

                row["_priority"] = priority
                row["_divergence_summary"] = self._format_divergence_summary(div_detail)
                filtered.append(row)

        # 按优先级和 score 排序
        filtered.sort(key=lambda x: (
            -(x.get("_priority") or 0),
            -(x.get("composite_score") or 0)
        ))
        return filtered


    def _format_divergence_summary(self, div_detail: dict) -> str:
        """格式化背离简述，供前端显示"""
        if not div_detail:
            return ""
        parts = []
        for key in ("m30", "m60"):
            v = div_detail.get(key)
            if v:
                consec_mark = "✓" if v.get("consec") else ""
                parts.append(f"{key}:{v.get('type', '')}{consec_mark}")
        return " | ".join(parts) if parts else ""

    def _load_positions(self, date, kpi):
        current = _load_json(HOLDINGS_MANUAL, {})
        snap_today = {}
        snap_prev = {}
        prev_date = None

        # 2026-08-30: 旧格式 holdings_{date}.json 快照已清理删除，改读 GUI 每日快照
        # holdings_daily_{date}.json（{"holdings": [...]} 列表）→ 转 code 键 dict（下游口径不变）
        def _daily_to_map(snap):
            rows = snap.get("holdings") if isinstance(snap, dict) else None
            if isinstance(rows, list):
                return {r.get("code"): r for r in rows if isinstance(r, dict) and r.get("code")}
            return snap if isinstance(snap, dict) else {}

        fps = sorted(STATE_DIR.glob("holdings_daily_*.json"))
        for fp in fps:
            d = fp.stem.replace("holdings_daily_", "")
            if d == date:
                snap_today = _daily_to_map(_load_json(fp, {}))
            if d < date and (prev_date is None or d > prev_date):
                prev_date = d
        if prev_date:
            snap_prev = _daily_to_map(_load_json(STATE_DIR / f"holdings_daily_{prev_date}.json", {}))

        # 2026-09-14: manual 做T 下线——t_mode.json（正/反T）已随 manual 做T 删除，不再读入/返回。

        # 从独立配置文件读（不再依赖 holdings.json）
        pcfg = _load_json(PORTFOLIO, {})
        accounts = pcfg.get("accounts", {})
        return {
            "current": current,
            "accounts": accounts,
            "snapshot_today": snap_today,
            "snapshot_prev": snap_prev,
            "prev_date": prev_date,
            "k2": (kpi or {}).get("K2_cost_change", {}),
            "k3": (kpi or {}).get("K3_base_drift", {}),
        }


def start_chart_prefetch_scheduler(api):
    """盘后 K线预下载调度（2026-10-04）：交易日 15:10 后触发一次 `chart_cache.run_prefetch`。

    只做**小池**（日线+分钟+payload）；**全池日线不放在 GUI 进程里**（2026-11-11 卡死修复）：
      · 全池 = watchlist 全部 5405 只 × 800 天，GM `history` 的 DataFrame 构造会在进程内
        长时间占 GIL；pywebview 的 js_api 是在 UI 线程上 `Thread.start()` 的，GIL 被
        pandas/GM 长段占用时 `_started.wait()` 迟迟不返回 ⇒ 连 `ping` 都要 18s、界面卡死。
        实测 15:53 快照：Thread-2(_loop) 47% + gm-call_0 14%，心跳停 37s。
      · 全池日线由 **main.py 的独立子进程**（`_maybe_run_chart_prefetch`）负责，CPU 与 GIL
        都在另一个进程，GUI 不再被它拖死。
    另加**启动 60s 宽限**：刚起 GUI 时首屏/标签批算已很忙，别立刻再加预取。
    幂等由 `run_prefetch` 的跨进程锁 + 当日标记保证。守护线程，失败静默。"""
    if _CHART_PREFETCH_STATE.get("started"):
        return
    _CHART_PREFETCH_STATE["started"] = True
    _t0 = _time_mod.time()

    def _loop():
        while True:
            try:
                import core.chart_cache as _cc
                now = datetime.now()
                if (_time_mod.time() - _t0 >= 60
                        and now.weekday() < 5 and now.strftime("%H:%M") >= "15:10"):
                    _cc.run_prefetch(
                        full=False,
                        payload_builder=lambda codes: api._build_and_save_payloads(codes))
            except Exception:
                _swallow("gui._loop")  # 原裸 pass：计数化（P1-6），行为等价
            _time_mod.sleep(300)

    _th.Thread(target=_loop, daemon=True).start()


def start_ob_m30_refresher(api):
    """持仓体检 30min 快照刷新（2026-10-09）：每 60s 一跳，跨 30 分钟时段即后台重算持仓快照
    （`refresh_ob_m30` 走在线取数，off 主线程），使 OB 表的 30min 趋势/背离/顶部特征保持当根新鲜。
    守护线程，失败静默。仅 __main__ 显式启动。"""
    if _OB_M30_STATE.get("started"):
        return
    _OB_M30_STATE["started"] = True

    def _loop():
        _last_slot = None
        while True:
            try:
                slot = _min_bars_slot()
                if slot != _last_slot:
                    _last_slot = slot
                    # 周末/盘后不出网（见 refresh_ob_m30 内注释）；磁盘预热由面板按需触发。
                    # 2026-10-30：午休也算（原 `_in_trading_session` 排除午休 ⇒ 午休重启后全表 ⚠旧）
                    if _m30_online_allowed():
                        api.refresh_ob_m30()
            except Exception:
                _swallow("gui._loop")  # 原裸 pass：计数化（P1-6），行为等价
            _time_mod.sleep(60)

    _th.Thread(target=_loop, daemon=True, name="ob-m30-refresher").start()


def start_diag_metrics_reporter():
    """吞点计数 300s 落盘（2026-11-23 P1-6）：diag_metrics 全内存计数，本线程每 300s flush 到
    t_io/logs/metrics.jsonl，供复盘/架构评估追踪裸吞点收敛。守护线程；diag_metrics 自身绝不抛，
    循环内无需 try。仅 __main__ 显式启动（模块级不启动，避免测试 import 副作用）。"""
    if _DIAG_REPORTER_STATE.get("started"):
        return
    _DIAG_REPORTER_STATE["started"] = True

    def _loop():
        while True:
            _time_mod.sleep(300)
            _diag_flush()

    _th.Thread(target=_loop, daemon=True, name="diag-metrics-flush").start()


def _stargui_freeze_watchdog(threshold_s=12.0):
    """界面卡死看门狗（2026-10-08 需求①）：js_api 全在 pywebview 主线程串行执行，任何长阻塞都会冻界面。
    高频轮询（`load_console` 2s / `load_live` 10s）每次给 `_GUI_HB` 打点；本守护线程发现心跳停
    >threshold_s 秒即判「卡死」，把**全部线程栈**追加到 `t_io/logs/gui_freeze.log`
    （含主线程当前卡在哪一帧），供后续持续改进。单次卡死最多 30s 记一次，避免刷屏。

    另（2026-10-14）：**按需落栈** —— 建一个哨兵文件（默认路径见 `_DUMP_REQ`）等 ≤2s 即落一份
    全线程栈并自动删掉哨兵。用途：CPU 高但**没卡死**时也想知道"到底哪条线程在烧"——那种情况下
    上面的心跳判据永远不会触发（心跳一直被续着），此前只能干瞪眼。哨兵路径可用环境变量
    `TRADER_DUMP_REQ` 覆盖。"""
    import faulthandler
    import os as _os
    log_fp = BASE / "t_io" / "logs" / "gui_freeze.log"
    _DUMP_REQ = Path(_os.environ.get("TRADER_DUMP_REQ")
                     or (BASE / "t_io" / "state" / "gui_dump_request"))

    def _dump(head, tail=""):
        """落一份全线程栈。header 格式 = `===== {head} {时间}{tail} 线程栈 =====`。

        ⚠️ **时间必须在 head 之后、尾巴之前** —— 这是 `gui_freeze_regression_20261011.py`
        解析卡死段所依赖的固定形状。2026-10-14 我为加哨兵把 header 重排成"心跳停在前、
        时间在后"，**当天下午起的所有卡死段对看板直接不可见**（看板仍报 39 段、看着正常）
        —— 静默失效，正是本仓最忌讳的那类。此处恢复原形状，解析侧同时放宽成"两种顺序都收"。
        """
        try:
            log_fp.parent.mkdir(parents=True, exist_ok=True)
            _cap_log(log_fp)
            with open(log_fp, "a", encoding="utf-8") as f:
                f.write(f"\n===== {head} {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                        f"{tail} 线程栈 =====\n")
                faulthandler.dump_traceback(file=f, all_threads=True)
        except Exception:
            _swallow("gui._dump")  # 原裸 pass：计数化（P1-6），行为等价

    def _loop():
        _last = 0.0
        while True:
            try:
                _time_mod.sleep(2.0)
                # 按需落栈（哨兵文件；用完即删，天然幂等）
                try:
                    if _DUMP_REQ.exists():
                        _DUMP_REQ.unlink()
                        _dump("按需线程栈（哨兵触发，未卡死）")
                except Exception:
                    _swallow("gui._loop")  # 原裸 pass：计数化（P1-6），行为等价
                _ts = _GUI_HB.get("ts") or 0.0
                _now = _time_mod.time()
                if _ts and (_now - _ts) > threshold_s and (_now - _last) > 30:
                    _last = _now
                    _dump("疑似界面卡死", f"（主线程心跳停 {_now - _ts:.0f}s）")
            except Exception:
                _swallow("gui._loop")  # 原裸 pass：计数化（P1-6），行为等价

    _th.Thread(target=_loop, name="gui-freeze-watchdog", daemon=True).start()


def _start_ctrlc_abort_watchdog(grace_s=2.5, poll_s=0.4):
    """Ctrl+C 必须能**连带关掉 GUI**（owner 2026-10-10）。

    为什么 pywebview 自带的 SIGINT 不足——**两条路都可能断**：
    1) 它的退出路径是「信号处理器置 `_sigint_received` → **GUI 线程的 WinForms Timer 每 500ms
       检查** → `app.Exit()`」。而 `WM_TIMER` 是**最低优先级**的消息，只在消息队列空时才合成；
       界面被大量 js_api 回调/WebView2 消息堵住时（本仓实测过 18+ 并发在飞）它迟迟不触发
       ⇒ Ctrl+C 看起来毫无反应、窗口赖着不走。
    2) 即使优雅路径走通、`app.Run()` 已返回，python 退出时 atexit 会 **join 非守护的
       ThreadPoolExecutor worker**，而 GM 挂死的调用**不可取消**（见 core/market_data/facade.py）
       ⇒ 进程卡在退出上（实测：卡死的非守护 worker 让主流程已跑完的进程 12s 都退不出去，
       见 tmp/probe_exit_hang.py）。

    故这里**不依赖 UI 线程是否响应**：只轮询 pywebview 自己的标志（读一个模块全局，不改它），
    发现收到 Ctrl+C 后走优雅路径；宽限期一过还没死就 `os._exit` 强杀——窗口随进程一起消失，不留孤儿。
    优雅路径能在宽限期内完成时，本守护线程根本没机会动手。
    """
    import os as _os

    def _loop():
        try:
            from webview.platforms import winforms as _wfw
        except Exception:
            return
        seen_at = None
        while True:
            _time_mod.sleep(poll_s)
            try:
                got = bool(getattr(_wfw, "_sigint_received", False))
            except Exception:
                got = False
            if not got:
                continue
            if seen_at is None:
                seen_at = _time_mod.time()
                print("[Ctrl+C] 正在关闭界面…（宽限 %.0fs，超时强制终止）" % grace_s, flush=True)
            elif (_time_mod.time() - seen_at) > grace_s:
                print("[Ctrl+C] 界面未在宽限期内退出 → 强制终止进程", flush=True)
                try:
                    sys.stdout.flush()
                except Exception:
                    _swallow("gui._loop")  # 原裸 pass：计数化（P1-6），行为等价
                _os._exit(0)

    _th.Thread(target=_loop, name="ctrlc-abort", daemon=True).start()


def _acquire_gui_single_instance():
    """单实例闸（2026-10-28）：同一时刻只允许一个 gui 在跑。

    为什么（GUI 卡死第六轮）：**今天同时跑了两个 GUI**（09:38 那个没关，14:34 又开了一个）。
    两个进程各跑一套 10s 轮询（live/quotes/pb/indices/beacon…），pywebview 的投递是每调用
    **在 UI 线程上 `Thread.start()` + 返回时抢同一个 semaphore**，双开等于把这层直接翻倍 ⇒
    空端点 `ping` 的往返都到 1~19s，界面像死了一样。
    命名互斥量在进程退出时由内核释放，不会留下"僵尸锁"。
    返回句柄（**必须保持引用**）；已有实例 → None；守卫本身失败 → True（照常启动，别因为防重复而打不开）。
    """
    try:
        import ctypes
        _k32 = ctypes.windll.kernel32
        h = _k32.CreateMutexW(None, False, "Global\\SuperTraderGuiSingleInstance")
        if not h:
            return True                      # 调用失败 ⇒ fail-open（别因为防重复而打不开）
        if _k32.GetLastError() == 183:       # ERROR_ALREADY_EXISTS
            # ⚠️ **必须关掉这个句柄**（2026-10-28 实测踩到）：CreateMutexW 在"已存在"时
            #    仍然返回一个**有效句柄**（相当于打开），不关就等于本进程也持有了该内核对象
            #    ⇒ 旧实例退出后 mutex 也永远不会"变空"，重试循环次次失败（实测等了 20s 仍拿不到）。
            try:
                _k32.CloseHandle(h)
            except Exception:
                _swallow("gui._acquire_gui_single_instance")  # 原裸 pass：计数化（P1-6），行为等价
            return None
        return h
    except Exception:
        return True


if __name__ == "__main__":
    _boot_trace("__main__ entered")
    import webview
    _boot_trace("import webview ok")

    # 指数「市值前10」名单预热（2026-11-24）：只做"读缓存 + 必要时踢后台重建"，
    # 不阻塞启动。放在这里是为了**不等前端轮询**也把名单建起来（用户不开信号页时
    # 前端可能一整天都不问这个端点）。
    try:
        from core import index_leaders as _il0
        _il0.get_cached(86400.0)
    except Exception:
        pass
    # 涨跌家数首帧（2026-11-25）：情绪面板盘中读数 60s 才来一发，冷启动时那份指数家数
    # 还是空的 ⇒ 先起一个后台线程把「沪深北涨跌家数」热起来，首拍就有数。
    try:
        def _warm_breadth():
            # 2026-12-16：等首帧 load_day 完成后再打网络（原本在窗口创建前就跑，THS+东财
            # 在网慢时要 10s+，和首帧/首轮轮询抢桥与 GIL）。
            _UI_SEEN.wait(20)
            _FIRST_LOAD_DONE.wait(15)
            _time_mod.sleep(0.5)
            try:
                Api()._refresh_mw_head_stats()
            except Exception:
                pass
            _boot_trace("breadth-warm done")
        _th0 = threading.Thread(target=_warm_breadth, daemon=True, name="breadth-warm")
        _th0.start()
    except Exception:
        pass

    # 单实例闸（2026-10-28）：双开会把 pywebview 投递层翻倍压垮。`--allow-multi` 可强行跳过。
    #
    # ⚠️ 2026-10-28 16:06 实报：「运行 main.py 之后**始终没有跳出 GUI**」。
    #    根因就是这里**太硬**：旧 GUI 还占着锁时，新实例立刻 `sys.exit(7)`；等旧的那个若干秒后
    #    自己退出，就变成"一个窗口也没有"。**"没有窗口"比"两个窗口"糟得多。**
    #    改为：先**等 20s** 给旧实例退出；仍占着就**照常启动**（fail-open），并打印醒目提示。
    #    常见的"连点两次 main.py"仍然被挡住（第二个会等 20s 后才发现旧实例还活着——那时旧实例
    #    通常已经开着窗口，双开风险远小于"看不到界面"）。
    if "--allow-multi" not in sys.argv:
        _gw = _acquire_gui_single_instance()
        if _gw is None:
            print("⚠️ 检测到另一个 GUI 实例，等待它退出（最多 20s）…", flush=True)
            for _ in range(40):
                _time_mod.sleep(0.5)
                _gw = _acquire_gui_single_instance()
                if _gw is not None:
                    break
            if _gw is None:
                print("⚠️ 旧实例 20s 内未退出 —— 为「一定让你看到界面」**照常启动**。"
                      "此时可能同时存在两个 GUI（会变慢），请用任务管理器关掉多余的那个。",
                      flush=True)
                _gw = True      # fail-open：宁可慢，也不能没有窗口

    # GIL 切换间隔（2026-10-10）：默认 5ms。启动时 3 个预热线程与 pywebview 主线程抢 GIL，
    # 主线程的 js_api 调用被拖成数秒（实测 kpi_trend 读 10 个小 JSON 从 0.01s → 9.4s）。
    # 调到 1ms ⇒ 主线程更频繁拿到 GIL，实测同序列 39s → 12s。代价是轻微上下文切换开销。
    try:
        sys.setswitchinterval(0.001)
    except Exception:
        _swallow("gui._acquire_gui_single_instance")  # 原裸 pass：计数化（P1-6），行为等价

    # V8 预热(2026-09-08): akshare 的 py_mini_racer(V8) 首次初始化必须在主线程，见 core/v8guard.py
    try:
        from core.v8guard import prewarm_akshare_v8
        prewarm_akshare_v8()
    except Exception:
        _swallow("gui._acquire_gui_single_instance")  # 原裸 pass：计数化（P1-6），行为等价

    api = Api()
    # 冷启动 import 预热（2026-10-10）：首个 load_day 会懒加载 config/position_builder/timing_gate/
    # pandas/akshare（合计 ~5s，会冻主线程）。提前在后台线程 import，摊到窗口创建那几秒里。
    def _prewarm_imports():
        for _m in ("config", "core.position_builder", "core.timing_gate", "core.chart_cache",
                   "core.market_data", "analysis.indicators", "analysis.m30_features",
                   "analysis.divergence", "analysis.trend30.adapter"):
            try:
                __import__(_m)
            except Exception:
                _swallow("gui._prewarm_imports")  # 原裸 pass：计数化（P1-6），行为等价
        _boot_trace("import-prewarm done")
        _IMPORT_PREWARM_DONE.set()
    _th.Thread(target=_prewarm_imports, name="import-prewarm", daemon=True).start()

    # GM 健康探测（2026-10-10）：放在窗口创建**之前**，让前端加载页面那 1-2s 与探测重叠。
    # 为什么需要：facade 的 GM 熔断是「失败后才置冷却窗」，而首次失败要付满 4s。若等到前端首帧
    # 扇出时才发现 GM 不可达，几十个 js_api 线程会挤在那个**单 worker** 的 GM 池上排队（见
    # core/market_data/facade.py 的半开探针注释）。这里提前探一次：不可达 ⇒ 首帧扇出时
    # `_gm_down_until` 已置好，整波直接走腾讯。
    def _prewarm_gm_probe():
        _IMPORT_PREWARM_DONE.wait(15)   # 2026-12-16：避让 import-prewarm 的 import 锁竞争
        try:
            from core.market_data.facade import get_provider
            prov = get_provider()
            if not prov._gm_ready():
                return
            _t = datetime.now().strftime("%Y-%m-%d")
            df = prov.index_daily("sh000001", days=2, end_date=_t)   # 走 _gm_call 的 4s 硬超时
            if df is None or df.empty:
                prov._note_gm_down("startup-probe", "sh000001",
                                   RuntimeError("启动探测：指数日线为空"))
        except Exception:
            _swallow("gui._prewarm_gm_probe")  # 原裸 pass：计数化（P1-6），行为等价
        _boot_trace("gm-health-probe done")
    _th.Thread(target=_prewarm_gm_probe, name="gm-health-probe", daemon=True).start()

    # 2026-10-21：进程内**线程级** CPU 归因（外部采样拿不到别的进程的线程名，见 core/thread_watch.py）。
    # 每 5s 读一次、每 60s 落一行到 t_io/logs/thread_cpu.jsonl；只读、纯本地 syscall。
    # ⚠️ 2026-10-21 修：这段原本写的是 `PARAMS.get(...)` 与 `log.info/warning` —— 那两个名字
    # 在 gui.py 里**都不存在**（本文件没有模块级 `PARAMS`/`log`，配置在 `config.PARAMS`）。
    # 结果：`try` 里 NameError → 被 `except` 接住 → `log.warning` 再抛 NameError → **GUI 秒退**，
    # 而 main.py 拉起子进程时 stdout/stderr 都是 DEVNULL（见 main._launch_gui）⇒ 窗口不出现、
    # 也没有任何提示。此文件的日志口径是 `print(..., flush=True)`（同 Ctrl+C 看门狗）。
    try:
        import config as _cfg              # 本文件没有模块级 config（各处都是函数内 import）
        from core import thread_watch as _tw
        # 2026-12-16：采样间隔默认 5→10s。实测 GUI 稳态仅 1.5~2% 单核，其中 thread-watch
        # 自己占 1.1~2.5%（psutil.Process().threads() 每次枚举 35+ 线程 ~75ms）⇒ 一个观测
        # 线程吃掉空闲 GUI 的大半 CPU。与 main.py 同口径改为 10s（可被 PARAMS 覆盖）。
        _tw_sec = float(_cfg.PARAMS.get("thread_watch_sec", 10) or 10)
        if _tw.start(interval=_tw_sec, label="gui"):
            print(f"🧵 线程级 CPU 归因已启动（{_tw_sec:g}s 采样 / 60s 落盘 → "
                  f"t_io/logs/thread_cpu.jsonl）", flush=True)
    except Exception as _e:
        print(f"⚠️ 线程级 CPU 归因启动失败（不阻断）: {str(_e)[:120]}", flush=True)

    # 2026-10-10: 后端「猎手定时自动运行」已停（owner 需求6，扫描一律按钮触发）。
    _stargui_freeze_watchdog()      # 卡死看门狗：心跳停 >12s → 落线程栈到 t_io/logs/gui_freeze.log
    _start_ctrlc_abort_watchdog()     # Ctrl+C 连带关掉 GUI（不依赖 UI 线程响应，见其 docstring）
    start_chart_prefetch_scheduler(api)   # 盘后 15:10 预下载 K线缓存（小池 payload+分钟、全池日线）
    start_ob_m30_refresher(api)           # 持仓体检 30min 快照：跨时段后台刷新（趋势/背离/顶部特征）
    _diag_set_tag("gui")                  # P1-6：吞点计数进程标签（metrics.jsonl 中区分 gui / 自动盘）
    start_diag_metrics_reporter()         # P1-6：吞点计数 300s 落盘 → t_io/logs/metrics.jsonl
    # 启动预热（均为后台 daemon 线程，不阻塞启动；失败静默）：
    #  · 持仓图表：低并发(3)，消除 load_ob_analysis 的 14s 冷启动阻塞
    #  · 技术标签：走其内置后台分支，消除首次进建仓表/破位表的标签冷算等待
    #
    # **2026-10-21：先「单线程付一次冷启动」，再并行。**
    # 为什么（`tmp/bench_boot*.py` 实测，同一台机器）：
    #   · 三路预热 + 用户开图**同时**起 ⇒ 首次开图 **20.0s**，其中
    #     `_rebuild_payload_daily` 16s、`_today_forming_bar` 8.5s——而单独跑只要 0.07s / 0.3s；
    #   · 先让**一个线程**完整跑一遍 `load_stock_chart`（5.0s，把 import 链 / provider 单例 /
    #     pandas 首次调用全付掉），再起三路并行 ⇒ 同样场景下开图 **1.37s**。
    # 根因不是"后台太多"，而是**冷启动的懒加载在多线程里互相抢 import 锁 + 重复构造 provider**。
    # 所以把并发的起点挪到"冷启动已付完"之后。
    def _boot_warmup():
        # 先等前端首帧打第一个 js_api（`available_dates`）再开跑：宁可预热晚 1~2 秒，
        # 也不要和首帧抢 GIL/import 锁（见 `_UI_SEEN` 注释）。
        _UI_SEEN.wait(20)
        # 2026-12-16：再等首帧 load_day 返回并送过桥后再开跑重活（见 `_FIRST_LOAD_DONE`）。
        _FIRST_LOAD_DONE.wait(15)
        _time_mod.sleep(0.8)
        try:
            _cur = _load_json(HOLDINGS_MANUAL, {})
            _first = next((str(_c).split("_")[0] for _c, _i in (_cur or {}).items()
                           if isinstance(_i, dict) and not str(_c).startswith("_")
                           and (_i.get("qty") or 0)), None)
            if _first:
                api.load_stock_chart(_first)      # 冷启动一次性：import + provider + 建图全链
        except Exception:
            _swallow("gui._boot_warmup")  # 原裸 pass：计数化（P1-6），行为等价
        _boot_trace("boot-warmup first chart done")
        # 2026-10-28（GUI 卡死第六轮）：三路预热原来**同时**起 ⇒ 启动后头几分钟 CPU 打满，
        # UI 线程在 `Thread.start()` 上被饿住 ⇒ 表现为"刚打开就卡死"（giu_freeze.log 14:40:58
        # 现场：3 个线程在 `_tags_one_yield` 里跑 pandas，19 个在 evaluate_js 等 semaphore）。
        # 改**串行** + 每路之间让 1.5s：总耗时略增，但峰值并发砍一半。
        for _fn in (api.prewarm_holdings_charts, api.prewarm_stock_tags, api.prewarm_overview):
            try:
                _fn()
            except Exception:
                _swallow("gui._boot_warmup")  # 原裸 pass：计数化（P1-6），行为等价
            _time_mod.sleep(1.5)

    _th.Thread(target=_boot_warmup, daemon=True, name="boot-warmup").start()

    def _prewarm_chart_build():
        """建图冷启动预热（2026-10-06）：首次 `_build_chart_from_df` 含懒加载 import
        （analysis.indicators.wilder_rsi / pandas-numba 首次计算）≈1.9s，预热后降到 ~0.5s。
        后台线程，失败静默。2026-12-16：同样等首帧 load_day 完成后再跑（以前窗口一开就抢 GIL）。"""
        _UI_SEEN.wait(20)
        _FIRST_LOAD_DONE.wait(15)
        _time_mod.sleep(0.8)
        try:
            import pandas as pd
            # 2026-10-20：K 线背离标注的冷导入（pandas + analysis.divergence ≈1.5s）
            # 必须在这里预热掉，否则**第一次打开任意 K 线**都会额外卡 1.5s。
            from analysis import divergence as _dv   # noqa: F401
            _d = pd.DataFrame({
                "date": pd.to_datetime(["2020-01-01"] * 400),
                "open": [1.0] * 400, "high": [1.1] * 400, "low": [0.9] * 400,
                "close": [1.0] * 400, "volume": [1.0] * 400,
            })
            _calc_ma_and_indicators(_d)
        except Exception:
            _swallow("gui._prewarm_chart_build")  # 原裸 pass：计数化（P1-6），行为等价

    _th.Thread(target=_prewarm_chart_build, daemon=True).start()
    here = Path(__file__).parent
    entry = here / "web" / "index.html"

    # 2026-11-05：**关掉 WebView2 的后台/遮挡节流**。实症：GUI/多窗口被别的窗口盖住或
    # 最小化后，Chromium 把渲染进程节流/挂起 ⇒ 定时器停摆 28~33s（`gui_client_diag.log`
    # 的 `jsblock` 实测），回来后整页像"卡死"；`gui_freeze.log` 里同步表现为心跳停 12~14s。
    # WebView2 支持用环境变量追加 Chromium 参数（pywebview 自己的 AdditionalBrowserArguments
    # 仍会叠加），实测 5 个 msedgewebview2 进程都带上了这些 flag。
    _os = __import__("os")
    _wv2_args = ("--disable-background-timer-throttling --disable-renderer-backgrounding "
                 "--disable-backgrounding-occluded-windows "
                 "--disable-features=CalculateNativeWinOcclusion")
    _prev = _os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    if "--disable-background-timer-throttling" not in _prev:
        _os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (_prev + " " + _wv2_args).strip()
        try:
            print(f"[webview2] 已关闭后台/遮挡节流: {_wv2_args}", flush=True)
        except Exception:
            _swallow("gui._prewarm_chart_build")  # 原裸 pass：计数化（P1-6），行为等价

    # 2026-12-17：pywebview evaluate_js 串行化 + 超时（防并发 Invoke/GIL 死锁；安装失败不影响启动）
    _install_webview_eval_serializer()

    # 前端开发调试: 设置 WEBVIEW_DEBUG=1 打开 devtools
    debug = sys.argv[1] == "--debug" if len(sys.argv) > 1 else False

    _boot_trace("create_window called")
    window = webview.create_window(
        "trader pannel",
        str(entry),
        js_api=api,
        width=1440,
        height=920,
        min_size=(1100, 700),
    )
    try:
        window.events.loaded += lambda: _boot_trace("window loaded event (pywebview DOM ready)")
    except Exception:
        pass
    _boot_trace("webview.start called")
    webview.start(gui="edgechromium", debug=debug)
    _boot_trace("webview.start returned")
