# -*- coding: utf-8 -*-
"""
core/board_index.py — 个股 → 所属板块指数映射（分板规则单一来源，2026-09-07 D1）

原 resolve_index 位于 analysis/index_resonance.py:58，被买卖多侧消费。A-1 提升为公共函数，
所有消费点 import 本模块同一函数，禁止第二份前缀规则。config.INDEX_RESONANCE_MAP 覆盖表不变
（个股/ETF 显式覆盖在默认板块规则之上）。
"""
_OVERRIDES = None


def _overrides() -> dict:
    """config.INDEX_RESONANCE_MAP 覆盖表（惰性读取 + 单例缓存，防 config 重依赖拖慢热路径）。"""
    global _OVERRIDES
    if _OVERRIDES is None:
        try:
            from config import INDEX_RESONANCE_MAP
            _OVERRIDES = INDEX_RESONANCE_MAP or {}
        except Exception:
            _OVERRIDES = {}
    return _OVERRIDES


def resolve_index(code: str):
    """个股代码 → (index_code, index_name)。剥离 _A/_B 后缀，先查覆盖表，再按板块默认。

    与 2026-09-07 前 index_resonance.resolve_index 行为逐字节一致（A-1 纯搬移）：
      60xxxx    → sh000001 上证指数（沪主板）
      68/588xxx → sh000688 科创50（科创板/科创 ETF）
      30xxxx    → sz399006 创业板指
      00/001/002/003 → sz399001 深证成指（深主板）
    """
    base = str(code).split("_")[0]
    ov = _overrides().get(base)
    if ov:
        return ov[0], ov[1]
    if base.startswith("60"):
        return "sh000001", "上证指数"
    if base.startswith(("68", "588")):
        return "sh000688", "科创50"
    if base.startswith("30"):
        return "sz399006", "创业板指"
    if base.startswith(("00", "001", "002", "003")):
        return "sz399001", "深证成指"
    return "sh000001", "上证指数"


def index_gm_symbol(index_code: str) -> str:
    """指数代码 → GM 全称（供 auto 侧 history_n / GM_INDEX_CACHE 键）：sh000001→SHSE.000001、
    sz399006→SZSE.399006；已是 GM 格式（含 "SHSE."/"SZSE."）原样返回（大小写归一）。"""
    c = str(index_code)
    if "." in c or c.upper().startswith(("SHSE", "SZSE")):
        return c.upper()
    if c.startswith(("sh", "SH")):
        return "SHSE." + c[2:]
    if c.startswith(("sz", "SZ")):
        return "SZSE." + c[2:]
    return c


# ---------------------------------------------------------------------------
# GUI 指数实时状态板（2026-09-28）
# ---------------------------------------------------------------------------
# 盘中实时面板顶部展示的 7 个指数。**单一真源**——gui.load_indices 与
# analysis.index_divergence 共用本表，禁止第二份列表。
#
# source 语义：
#   "gm" —— 真交易所指数，实时报价走掘金 gm.api.current(index_snapshot)，
#           日线/分钟走 get_provider().index_daily / index_minute
#   "em" —— 东财合成条目（平均股价非交易所指数，掘金无此标的），
#           走东财 secid 47.800005（gui 既有分支）
GUI_INDEX_BOARD = [
    {"name": "上证指数", "symbol": "sh000001",     "gm": "SHSE.000001", "ts_code": "000001.SH", "source": "gm"},
    {"name": "深证成指", "symbol": "sz399001",     "gm": "SZSE.399001", "ts_code": "399001.SZ", "source": "gm"},
    {"name": "科创50",   "symbol": "sh000688",     "gm": "SHSE.000688", "ts_code": "000688.SH", "source": "gm"},
    {"name": "中证500",  "symbol": "sh000905",     "gm": "SHSE.000905", "ts_code": "000905.SH", "source": "gm"},
    {"name": "中证1000", "symbol": "sh000852",     "gm": "SHSE.000852", "ts_code": "000852.SH", "source": "gm"},
    # 2026-12-06 owner：「盘中实时增加中证1000和中证A500」——中证1000 原就在，这里补 A500
    {"name": "中证A500", "symbol": "sh000510",     "gm": "SHSE.000510", "ts_code": "000510.SH", "source": "gm"},
    # 2026-12-06 owner：「还是少了中证2000」——932000 是**中证指数公司**发布的指数，
    # 腾讯/新浪都没有这条行情（实测 qt.gtimg.cn / hq.sinajs.cn 均返回空），
    # 走中证官网 oneday 接口（source="csindex"，`cs_index` 为官网 indexCode）。
    {"name": "中证2000", "symbol": "cs932000",    "gm": None,          "ts_code": None,        "source": "csindex",
     "cs_index": "932000"},
    # 2026-10-26 owner：「平均股价请使用通达信进行读取修复」——东财 push2delay 常被风控，
    # 卡片长期显示「—」。通达信本地 `vipdoc/sh/lday/sh880003.day` 就有这条（880003 = 平均股价），
    # 由通达信客户端自己更新 ⇒ 优先读它，读不到才退回东财。`tdx` 字段就是映射。
    {"name": "平均股价", "symbol": "em47.800005",  "gm": None,          "ts_code": None,        "source": "em",
     "tdx": "880003"},
    {"name": "创业板指", "symbol": "sz399006",     "gm": "SZSE.399006", "ts_code": "399006.SZ", "source": "gm"},
]


def tdx_code_for(symbol: str):
    """GUI 指数板条目 → 通达信本地代码（读 `vipdoc/*/lday/*.day` 用）。无映射返回 None。

    2026-10-26：平均股价在通达信里是 **880003**，在通达信客户端本地就有；
    东财 push2delay/push2his 常年风控，卡片和 K 线都取不到。映射只写在这里，
    gui 那边通过本函数取，避免符号表散落两处。
    """
    s = str(symbol or "")
    for it in GUI_INDEX_BOARD:
        if it.get("symbol") == s:
            return it.get("tdx")
    return None


def gui_board(source: str | None = None) -> list:
    """GUI 指数板条目。source 给定时只返回该类（"gm"/"em"）。"""
    if source is None:
        return list(GUI_INDEX_BOARD)
    return [i for i in GUI_INDEX_BOARD if i.get("source") == source]


def gui_board_by_symbol(symbol: str) -> dict | None:
    """按 symbol（如 "sh000001" / "em47.800005"）取条目。"""
    s = str(symbol)
    for i in GUI_INDEX_BOARD:
        if i["symbol"] == s:
            return i
    return None
