# -*- coding: utf-8 -*-
"""GUI 性能三条铁律的静态源码守卫（2026-11-22）。

依据：`doc/solutions/2026-11-22_UI实时性深度诊断与架构优化.md` 第五节「三条铁律工程化」
——11 月的 UI 卡顿病全是"新代码绕过老纪律"，把纪律从注释变成闸门。
先例：tests/phase3/test_http_pool_shared.py 的「读源码做断言」模式。

**全离线、秒级**：只读 `gui.py` / `web/app.js` / `core/**` 源码做正则断言——
不发任何网络请求、不 import gui、不碰 t_io 数据；解析对换行/空白宽容。

铁律① TTL ≠ 前端轮询周期：TTL 落在危险带 `(0.8×周期, 周期]` 即相位病
         （每拍穿透缓存打网络；同型已复发 3 次：P1-9 → mw_head_stats → sentiment_live）。
铁律② js_api 调用线程禁裸网络：`urlopen(` 必须 0（东财 3 处已收编 http_pool）；
         `requests.get/post` 登记基线防新增（既有登记即可，不强制清零）。
铁律③ 行情消费必走 QuoteBus：`TencentProvider()` 直实例化 = 冻结白名单；
         fail-open 回退位置必须在同一函数体内带 `quote_bus` 引用。
         扫描范围（2026-11-23 P1-4 扩）：gui.py + core/ + analysis/ + stock_hunter/
         + sector_rotation/ + scripts/；扩范围部分的首轮实例按裁决登记于
         _TENCENT_EXEMPT_OUTER（带同文本行出现次数钉）。

行号漂移说明：铁律②③的白名单按 (文件, 行号) 冻结。业务代码正常演进导致行号移动时，
按失败信息**更新行号**即可（顺带核对理由仍成立）；**新增**位置则必须先「走 pooled_get /
走 QuoteBus」，或按格式登记豁免理由——这正是闸门要拦的事。

运行：python -m unittest tests.phase3.test_architecture_guards -v
"""
import ast
import re
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = Path(__file__).resolve().parents[2]

_GUI_SRC = (_ROOT / "gui.py").read_text(encoding="utf-8")
_APP_JS_SRC = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")


def _parse_number(src, pattern, what):
    """从源码解析一个数值常量/字面量。**解析不到即失败**（不许跳过）——
    常量改名/挪位时必须同步更新本守卫的注册表。"""
    m = re.search(pattern, src)
    if not m:
        raise AssertionError(
            f"解析不到 {what}（正则 {pattern!r} 无匹配）——"
            f"请核对常量是否改名/挪位，并同步更新 test_architecture_guards 的注册表"
        )
    return float(m.group(1))


# ════════════════════════════════════════════════════════════════
# 铁律① TTL 相位守卫：注册表（数据驱动，新端点必须登记）
# ════════════════════════════════════════════════════════════════
# 每条字段：
#   endpoint : 端点名（js_api 入口）
#   ttl_name : gui.py 中 TTL 常量/缓存的定位名（仅用于报告）
#   ttl_re   : 从 gui.py 捕获 TTL 秒数的正则（唯一捕获组）
#   poll_re  : 从 web/app.js 捕获前端轮询毫秒数的正则（唯一捕获组）
#   exempt   : 豁免理由（SWR / 刻意取舍），None ⇒ 必须满足相位关系
# 关系合法 ⇔ TTL > 周期（隔拍命中，网络减半）
#           或 TTL ≤ 0.8×周期（拍内去重，每拍至多一次真取数）
#           或 登记了豁免理由。
_LIVE_BUNDLE_RE = r'_startStaggered\("live"[\s\S]{0,300}?,\s*(\d+)\s*,\s*\d+\s*\)'

_TTL_REGISTRY = [
    dict(endpoint="load_mw_head_stats", ttl_name="_SECTOR_PCT_MEM",
         # 2026-11-24：改为 **SWR**（有旧值立即返，过期才后台单飞刷新；js_api 零网络），
         # 判定式由 `< 12.0`（同步直返）变为 `age >= 12.0`（触发后台刷新）。
         ttl_re=r"_SECTOR_PCT_MEM[\s\S]{0,1600}?age\s*>=\s*(\d+(?:\.\d+)?)",
         poll_re=r"setInterval\(mwSectorTick,\s*(\d+)\)",
         exempt=None),                       # 12s > 10s：隔拍命中内存热缓存（SWR 后不再阻塞桥）
    dict(endpoint="load_sentiment_live", ttl_name="_SENT_LIVE_MEM（盘中 TTL）",
         ttl_re=r"_ttl\s*=\s*(\d+(?:\.\d+)?)\s+if\s+_in_sess\b",
         poll_re=r"setTimeout\(loadSentimentLive,\s*(\d+)\)",
         exempt=None),                       # 75s > 60s：P0-5 二次修正（55s 在「完成后重排」
                                             # 轮询模型下不成立，经守卫批次实测指出后调大）
    dict(endpoint="load_turnover_live", ttl_name="_turnover_live_mem（实例缓存）",
         ttl_re=r'"_turnover_live_mem"[\s\S]{0,300}?<\s*(\d+(?:\.\d+)?)',
         poll_re=r"setInterval\(mwTurnTick,\s*(\d+)\)",
         exempt=None),                       # 6s ≤ 8s(=0.8×10s)：P0-4 拍内去重
    dict(endpoint="load_indices", ttl_name="_INDICES_TTL",
         ttl_re=r"_INDICES_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=_LIVE_BUNDLE_RE,            # 经 poll_live_bundle 随 10s live 拍回来
         exempt=None),                       # 12s > 10s
    dict(endpoint="load_multi_chart（九宫格）", ttl_name="_MW_TTL",
         ttl_re=r"_MW_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"MW_PERIOD_MS\s*=\s*(\d+)",
         exempt=None),                       # 4.6s > 2s（2026-12-21 前端 4s→2s）
    dict(endpoint="load_quotes", ttl_name="_QUOTES_SWR_FRESH",
         ttl_re=r"_QUOTES_SWR_FRESH\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=_LIVE_BUNDLE_RE,            # 顶部行情条经 poll_live_bundle 随 10s live 拍回来
         exempt=("P0-2 起语义为：fresh 直返；stale **同步**走 QuoteBus（共享档 max_age=8s，"
                 "bus 命中本征毫秒级），异常回旧值不抛。TTL 不再承担「省网络」职责"
                 "（stale 拍经 bus 同步取数，无相位病），登记豁免。")),
    dict(endpoint="load_intraday_multi", ttl_name="_INTRADAY_MULTI_MIN_REFRESH",
         ttl_re=r"_INTRADAY_MULTI_MIN_REFRESH\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"INTRADAY_POLL_MS\s*=\s*(\d+)",
         exempt=None),                       # 3s ≤ 0.8×5s：拍内去重；历史 600s +
                                             # 今日 tail 都在后台单飞，js_api 只读内存
    dict(endpoint="load_monthly_macd_red", ttl_name="_MONTHLY_MACD_RED_TTL",
         ttl_re=r"_MONTHLY_MACD_RED_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"MONTHLY_MACD_RED_TTL_MS\s*=\s*(\d+)",
         exempt=None),                       # 86400s > 300s：日频个股扫描（选股猎手月线MACD翻红）；后台单飞
    dict(endpoint="load_sector_structure", ttl_name="_SECTOR_STRUCT_TTL",
         ttl_re=r"_SECTOR_STRUCT_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"SECTOR_STRUCT_TTL_MS\s*=\s*(\d+)",
         exempt=None),                       # 86400s > 300s：日频资金结构快照，后台单飞
    dict(endpoint="load_sector_box_table", ttl_name="_SECTOR_BOX_TTL",
         ttl_re=r"_SECTOR_BOX_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"SECTOR_BOX_TTL_MS\s*=\s*(\d+)",
         exempt=None),                       # 86400s > 300s：日频表；调用线程只排序，实算在后台
    dict(endpoint="load_sector_cycle", ttl_name="_SECTOR_CYCLE_TTL",
         ttl_re=r"_SECTOR_CYCLE_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"SECTOR_CYCLE_TTL_MS\s*=\s*(\d+)",
         exempt=None),                       # 86400s > 300s：日频表，后台单飞实算（~30s）
                                             # 只在跨日时重算；前端 5 分钟轮询只读缓存
    dict(endpoint="load_index_leaders", ttl_name="_IDX_LEADERS_TTL",
         ttl_re=r"_IDX_LEADERS_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"_IDX_LEADERS_TTL_MS\s*=\s*(\d+)",
         exempt=None),                       # 86400s > 60s：名单日频（市值前10），
                                             # 重建在 core.index_leaders 后台单飞，前端只读缓存
    dict(endpoint="load_index_members", ttl_name="_IDX_MEMBERS_TTL",
         ttl_re=r"_IDX_MEMBERS_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"INDEX_MEMBERS_POLL_MS\s*=\s*(\d+)",
         exempt=None),                       # 15s > 10s：指数全成分弹窗打开期间 10s 轮询，
                                             # 隔拍命中；成分表读 + QuoteBus 取数在后台单飞
    dict(endpoint="load_board_mktcap", ttl_name="_BOARD_MKTCAP_TTL",
         ttl_re=r"_BOARD_MKTCAP_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"setInterval\(boardMktcapTick,\s*(\d+)\)",
         exempt=None),                       # 300s > 60s：板块总市值快照求和，
                                             # 实算（概念表+3200只快照）在后台单飞；
                                             # 概念表 mtime 变化额外立即失效
    dict(endpoint="load_auto_pnl", ttl_name="_AUTO_PNL_TTL",
         ttl_re=r"_AUTO_PNL_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r'_startStaggered\("auto"[\s\S]{0,500}?,\s*(\d+)\s*,\s*\d+\s*\)',
         exempt=("P1-3 起为到期 SWR：旧值立返 + 后台单飞重算（全量 fill 重算 3~5s "
                 "不进调用线程）——TTL 到期不阻塞调用方，无相位病，登记豁免。"
                 "（120s > 10s 本也满足错位关系。）")),
    dict(endpoint="load_sector_rotation_auto", ttl_name="_SROT_AUTO_TTL",
         ttl_re=r"_SROT_AUTO_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r'_startStaggered\("auto"[\s\S]{0,500}?,\s*(\d+)\s*,\s*\d+\s*\)',
         exempt=None),                       # 15s > 10s：自动盘·板块轮动页只读本地小 JSON，缓存隔拍命中
    dict(endpoint="load_main_wave_auto", ttl_name="_MW_AUTO_TTL",
         ttl_re=r"_MW_AUTO_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r'_startStaggered\("auto"[\s\S]{0,500}?,\s*(\d+)\s*,\s*\d+\s*\)',
         exempt=None),                       # 15s > 10s：自动盘·主升浪页只读本地小 JSON，缓存隔拍命中
    dict(endpoint="load_main_wave_followup", ttl_name="_MW_FOLLOWUP_TTL",
         ttl_re=r"_MW_FOLLOWUP_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"MAIN_WAVE_FOLLOWUP_CACHE_MS\s*=\s*(\d+)",
         exempt=None),                       # 30s <= 0.8*60s：每日后续股点击读取，前端缓存拍内去重
    dict(endpoint="load_market_style_rotator", ttl_name="_STYLE_ROTATOR_TTL",
         ttl_re=r"_STYLE_ROTATOR_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r'_startStaggered\("styleRotation"[\s\S]{0,300}?,\s*(\d+)\s*,\s*\d+\s*\)',
         exempt=None),                       # 3600s > 600s：周度指标后台单飞重算；
                                             # 2026-12-20 卡死优化：移出 auto 10s 拍，改 auto tab 10min 低频轮询
    dict(endpoint="load_market_turnover（成交额窗口）", ttl_name="_TURNOVER_TTL",
         ttl_re=r"_TURNOVER_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"TURNOVER_WIN_PERIOD_MS\s*=\s*(\d+)",
         exempt=None),                       # 60s > 30s（P1-9 窗口轮询 10s→30s）
    dict(endpoint="load_etf_fund_panel（资金面 ETF 流向）", ttl_name="_ETF_FLOW_TTL",
         ttl_re=r"_ETF_FLOW_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"ETFFLOW_POLL_MS\s*=\s*(\d+)",
         exempt=None),                       # 180s > 60s：全市场快照 17 页 ~12s 在后台单飞，
                                             # js_api 只读内存/磁盘（SWR）；前后端只在本页可见时刷新
    dict(endpoint="stock_boards（K线速查「所属板块概念」）", ttl_name="_STOCK_BOARDS_TTL",
         ttl_re=r"_STOCK_BOARDS_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"_STOCK_BOARDS_TTL_MS\s*=\s*(\d+)",
         exempt=None),                       # 900s > 600s：纯本地概念表（按 mtime 失效），
                                             # 调用线程零网络零重算，前端同码重开只读内存
    dict(endpoint="load_sector_rank_history（星轨点击近3个月排名）", ttl_name="_SECTOR_RANK_HIST_TTL",
         ttl_re=r"_SECTOR_RANK_HIST_TTL\s*=\s*(\d+(?:\.\d+)?)",
         poll_re=r"SECTOR_RANK_HIST_CACHE_MS\s*=\s*(\d+)",
         exempt=None),                       # 120s > 60s：点击触发（非轮询），日频数据；
                                             # daily_summary mtime 记忆化 + 后端 TTL + 前端 60s 缓存
]


class TestTtlPhaseGuard(unittest.TestCase):
    """铁律①：TTL 必须 ≠ 前端轮询周期（或登记豁免）。"""

    def test_registry_well_formed(self):
        seen = set()
        for e in _TTL_REGISTRY:
            self.assertNotIn(e["endpoint"], seen, f"注册表端点重复: {e['endpoint']}")
            seen.add(e["endpoint"])
            for k in ("ttl_name", "ttl_re", "poll_re", "exempt"):
                self.assertIn(k, e, f"{e['endpoint']} 缺字段 {k}")
            re.compile(e["ttl_re"])
            re.compile(e["poll_re"])

    def test_entries_parse(self):
        """每条注册项都必须能解析出 TTL 与轮询周期的**当前值**（解析不到即失败，不跳过）。"""
        for e in _TTL_REGISTRY:
            with self.subTest(endpoint=e["endpoint"]):
                _parse_number(_GUI_SRC, e["ttl_re"], f"gui.py TTL 常量 {e['ttl_name']}")
                _parse_number(_APP_JS_SRC, e["poll_re"], f"app.js 轮询周期（{e['endpoint']}）")

    def test_ttl_phase_relation(self):
        for e in _TTL_REGISTRY:
            ttl = _parse_number(_GUI_SRC, e["ttl_re"], f"gui.py TTL 常量 {e['ttl_name']}")
            poll_ms = _parse_number(_APP_JS_SRC, e["poll_re"], f"app.js 轮询周期（{e['endpoint']}）")
            period = poll_ms / 1000.0
            with self.subTest(endpoint=e["endpoint"], ttl=ttl, period=period):
                if e["exempt"] is not None:
                    continue  # 已登记豁免（SWR / 刻意取舍），理由见注册表
                ok = (ttl > period) or (ttl <= period * 0.8)
                self.assertTrue(
                    ok,
                    f"铁律①违反：{e['endpoint']} TTL({ttl}s) 落在相位危险带 "
                    f"({period * 0.8:.1f}s, {period}s]（0.8×周期 < TTL ≤ 周期）。"
                    f"修法二选一：① 把 TTL 调到 >{period:.0f}s（隔拍命中、网络减半）"
                    f"或 ≤{period * 0.8:.1f}s（拍内去重）；"
                    f"② 若该端点已 SWR 化/刻意取舍，在 _TTL_REGISTRY 对应条登记豁免理由。",
                )


# ════════════════════════════════════════════════════════════════
# 铁律② js_api 调用线程禁裸网络
# ════════════════════════════════════════════════════════════════
class TestCallThreadNoBareNetwork(unittest.TestCase):
    # urlopen 白名单：{行号: 理由}。http_pool（2026-10-20 core 5 处 + 2026-11-22 P1-6
    # 东财 3 处收编）后必须为 0；确有刻意保留的裸 urlopen，逐条登记行号+理由。
    _URL_OPEN_WHITELIST: dict = {}

    # requests 基线（2026-11-22 登记，防新增裸 requests；既有登记即可，不强制清零）：
    #   requests.get ×7 → gui.py:483/544/593（同花顺涨停/板块）、635（腾讯指数三腿）、
    #                      680（同花顺板块）、706（东财 ulist 家数）、743（选股宝风向标）
    #   requests.post ×0
    _REQUESTS_GET_BASELINE = 7
    _REQUESTS_POST_BASELINE = 0

    def test_no_bare_urlopen(self):
        found = {i for i, ln in enumerate(_GUI_SRC.splitlines(), 1) if "urlopen(" in ln}
        want = set(self._URL_OPEN_WHITELIST)
        self.assertEqual(
            found, want,
            "铁律②违反：gui.py 裸 urlopen 位置与白名单不一致。\n"
            f"  源码扫出: {sorted(found) or '无'}\n  白名单登记: {sorted(want) or '无'}\n"
            "修法：新出网一律走 core.market_data.http_pool.pooled_get（keep-alive 复用，"
            "裸 urlopen 每次新建 TLS ≈290ms）；刻意保留的在 _URL_OPEN_WHITELIST 登记行号+理由；"
            "行号漂移则更新白名单行号。",
        )
        for ln_no, reason in self._URL_OPEN_WHITELIST.items():
            self.assertTrue(str(reason).strip(), f"urlopen 白名单 gui.py:{ln_no} 缺理由")

    def test_requests_baseline(self):
        n_get = _GUI_SRC.count("requests.get(")
        n_post = _GUI_SRC.count("requests.post(")
        self.assertEqual(
            n_get, self._REQUESTS_GET_BASELINE,
            f"铁律②基线漂移：gui.py `requests.get(` {n_get} 处 ≠ 基线 {self._REQUESTS_GET_BASELINE}。"
            "新增裸 requests 前先评估改走 http_pool.pooled_get；刻意保留则更新基线并在注释登记理由。",
        )
        self.assertEqual(
            n_post, self._REQUESTS_POST_BASELINE,
            f"铁律②基线漂移：gui.py `requests.post(` {n_post} 处 ≠ 基线 {self._REQUESTS_POST_BASELINE}。"
            "新增裸 requests 前先评估改走 http_pool.pooled_get；刻意保留则更新基线并在注释登记理由。",
        )


# ════════════════════════════════════════════════════════════════
# 铁律③ 行情消费必走 QuoteBus：TencentProvider() 直实例化冻结白名单
# ════════════════════════════════════════════════════════════════
# (文件相对路径, 行内容片段): (类别, 理由)
#   片段 = 含 TencentProvider() 那一行 strip 后的完整文本——**行号漂移免疫**
#   （2026-11-22 修订：原按行号冻结，gui.py 任何编辑都会误报失配）；
#   只有这行代码本体被改动才失配（正是需要重新评审的时刻）。
#   类别 "failopen"   ⇒ bus 异常/取空后的回退直调；断言**同一函数体内**出现 quote_bus 引用
#   类别 "registered" ⇒ 基础设施/用户触发一次性/历史日线等登记豁免（非轮询实时行情消费）
# 新增未登记位置 ⇒ 测试失败：走 QuoteBus（core.market_data.quote_bus.get_quotes）或登记豁免。
_TENCENT_FREEZE = {
    # 2026-12-07：load_quotes_for 的同步回退已删除（改为 peek_quotes + 后台补齐），
    # 由 _kick_quotes_for_bg 走 QuoteBus，不再有独立直连。
    ("gui.py", "snaps = TencentProvider().snapshot_auction(list(symbols.keys()))"): (
        "failopen", "_load_quotes_build：bus 异常 ⇒ 回退直调（2026-10-26 P2 收编）"),
    ("gui.py", "_snaps = TencentProvider().snapshot_auction([base]) or {}"): (
        "failopen", "_fetch_live_quote（九宫格）：bus 空/异常 ⇒ 回退直调（2026-11-22 P1-5 收编）"),
    ("gui.py", "lambda: TencentProvider().snapshot([_direct]), 2.0)"): (
        "registered", "K线弹窗开图前存在性校验：用户手输码的一次性校验（~60ms），非轮询行情消费"),
    ("gui.py", "d = TencentProvider().daily(_c, min_rows=int(min_rows or 0))"): (
        "registered", "_fetch_daily_bounded：K线弹窗日线取数腾讯优先（历史日线，非实时快照；GM 兜底链上游）"),
    ("gui.py", "snap = TencentProvider().snapshot([base]).get(base)"): (
        "registered", "forming bar 单只快照回退：K线弹窗用户触发一次性，腾讯优先 GM 兜底"),
    ("gui.py", "snap = TencentProvider().snapshot_auction([query])"): (
        "registered", "search_stock 精确码名称直查：用户触发一次性"),
    ("core/ma5_pullback.py", "return TencentProvider().snapshot_auction_many(codes) or {}"): (
        "failopen", "P0-6（2026-11-22）：bus 空/异常 ⇒ 回退直调"),
    ("core/market_data/facade.py", "self._tx = TencentProvider()"): (
        "registered", "provider 门面本体：facade 是 GM/腾讯兜底链基础设施"),
    ("core/market_data/quote_bus.py", "return TencentProvider().snapshot_auction_many(list(codes)) or {}"): (
        "registered", "QuoteBus 出网腿本体（bus 唯一腾讯直连点）"),
    ("core/market_data/quote_bus.py", "return TencentProvider().snapshot_auction_many(list(codes), chunk_size=int(chunk_size)) or {}"): (
        "registered", "QuoteBus 全市场统计腿（get_market_snapshot：不写共享档；2026-12-02 A股平均股价）"),
    ("core/style_rotation.py", "df = TencentProvider().index_daily(sym, count, end_date=date)"): (
        "registered", "风格轮动指数日线补缺：盘后批算历史日线（index_daily），非实时快照消费"),
}

# ── 扩范围登记豁免表（2026-11-23 P1-4）────────────────────────────────
# 扫描范围自 gui.py + core/ 扩至 analysis/、stock_hunter/、sector_rotation/、scripts/
# 后的首轮盘点登记（审计逐处复核为活路径/离线批处理/人工工具，均非 QuoteBus 轮询
# 实时行情消费语义，故全部为 registered 豁免，无 failopen）。
# (文件相对路径, 行内容片段): (类别, 理由, 该片段在文件内的预期出现次数)
#   片段冻结与 _TENCENT_FREEZE 同款（行号漂移免疫）；
#   **次数钉**专门对付「同文件内多行同文本」的情形（equity_daily.py 两条各 2 处）——
#   只按 (rel, 片段) 判存在性会漏掉同文本行的增删，次数不一致即失败。
_TENCENT_EXEMPT_OUTER = {
    ("core/intraday_multi.py", "df = TencentProvider().index_minute(code)"): (
        "registered",
        "多日分时（2026-11-25 owner）：腾讯 index_minute 拉**当日分时序列**（累计量差分），"
        "非 QuoteBus 实时快照共享档语义；与 index_regime_intraday 同一豁免口径",
        1),
    ("analysis/index_regime_intraday.py", "df = TencentProvider().index_minute(code)"): (
        "registered",
        "盘中指数背离/共振分析链独立取数：index_minute 拉当日分时序列做规整，"
        "非 QuoteBus 实时快照共享档语义（分析链自建通道，P1-4 裁决登记豁免）",
        1),
    ("stock_hunter/modules/market_data.py", "snap = TencentProvider().snapshot_auction(chunk)"): (
        "registered",
        "猎手管线跑在独立子进程：子进程内 QuoteBus 单飞无共享增益，"
        "批量快照由 provider 内分块直取（P1-4 裁决登记豁免）",
        1),
    ("sector_rotation/data_fetch.py", "snap = TencentProvider().snapshot_auction(keep[i : i + SNAPSHOT_BATCH])"): (
        "registered",
        "gui 端点批量取数：板块轮动全市场快照按 SNAPSHOT_BATCH 分块拉取，"
        "属批量快照非 QuoteBus 共享档轮询消费（P1-4 裁决登记豁免）",
        1),
    ("scripts/equity_daily.py", "df = TencentProvider().daily(code)"): (
        "registered",
        "离线批处理（收盘后子进程）：个股日线强制刷新 / _tencent_close 日线回退，"
        "同文件 2 处同文本行；历史日线非实时行情（P1-4 裁决登记豁免）",
        2),
    ("scripts/data_source_parity.py", "gm, tx = GmProvider(), TencentProvider()"): (
        "registered",
        "人工工具：GM/腾讯数据源一致性对照脚本，两 provider 并排实例化即其本职，"
        "非行情消费链（P1-4 裁决登记豁免）",
        1),
    ("scripts/ops/clean_daily_20261205.py", "p = TencentProvider()"): (
        "registered",
        "一次性数据清洗运维脚本（离线）：批量快照仅用于筛出 12-04 有成交的活跃股，"
        "个股日线重取走 daily_kline_raw（历史日线），非实时行情消费链（2026-12-05 登记豁免）",
        1),
}


def _tencent_freeze_all():
    """原冻结表 + 扩范围豁免表的合并视图（值统一为 (类别, 理由)）。"""
    merged = dict(_TENCENT_FREEZE)
    for key, (kind, reason, _cnt) in _TENCENT_EXEMPT_OUTER.items():
        merged[key] = (kind, reason)
    return merged


def _scan_tencent_provider():
    """扫 `TencentProvider()` 直实例化位置 → {(rel, 行文本): 行号}。

    范围（2026-11-23 P1-4 扩）：gui.py + core/ + analysis/ + stock_hunter/
    + sector_rotation/ + scripts/ 全部 .py（原仅 gui.py + core/）。"""
    files = [_ROOT / "gui.py"]
    for _sub in ("core", "analysis", "stock_hunter", "sector_rotation", "scripts"):
        files += sorted((_ROOT / _sub).rglob("*.py"))
    found = {}
    for fp in files:
        try:
            text = fp.read_text(encoding="utf-8")
        except Exception:
            continue
        rel = fp.relative_to(_ROOT).as_posix()
        for i, line in enumerate(text.splitlines(), 1):
            if "TencentProvider()" in line:
                found[(rel, line.strip())] = i
    return found


def _enclosing_def_body(lines, lineno):
    """lineno（1-based）所在的**最内层** def 的源码块（容忍换行/空白）；找不到返回空串。

    向上逐个 def 候选检查「目标行是否真的落在其函数体内」——否则嵌套 def
    （如 gui.py:6338 `_to_symbol`）会把其实位于外层函数的误判进内层。
    """
    i = lineno - 1
    while i >= 0:
        m = re.match(r"^(\s*)def\s+\w+", lines[i])
        if not m:
            i -= 1
            continue
        start, indent = i, len(m.group(1))
        end = len(lines)
        for j in range(start + 1, len(lines)):
            s = lines[j]
            if not s.strip() or s.lstrip().startswith("#"):
                continue
            if (len(s) - len(s.lstrip())) <= indent:
                end = j
                break
        if lineno <= end:                      # 目标行确实落在该 def 块内
            return "\n".join(lines[start:end])
        i = start - 1                          # 否则继续向上找外层 def
    return ""


class TestQuoteBusConsumptionGuard(unittest.TestCase):
    """铁律③：行情消费必走 QuoteBus（直实例化冻结白名单 + fail-open 必须挂 bus）。"""

    def test_freeze_set_matches(self):
        found = _scan_tencent_provider()
        registered_all = _tencent_freeze_all()
        new_ones = sorted(set(found) - set(registered_all))
        gone = sorted(set(registered_all) - set(found))
        msg = []
        if new_ones:
            msg.append(
                "新增未登记的 TencentProvider() 直实例化 ⇒ 走 QuoteBus "
                "（core.market_data.quote_bus.get_quotes）或登记豁免"
                "（gui.py/core/ 入 _TENCENT_FREEZE；analysis/、stock_hunter/、"
                "sector_rotation/、scripts/ 入 _TENCENT_EXEMPT_OUTER）：\n  "
                + "\n  ".join(f"{rel}:{found[(rel, snip)]}  {snip}" for rel, snip in new_ones)
            )
        if gone:
            msg.append(
                "白名单登记的代码行已不存在（行内容被修改/删除）⇒ 核对后更新片段：\n  "
                + "\n  ".join(f"{rel}  {snip}" for rel, snip in gone)
            )
        self.assertFalse(new_ones or gone, "铁律③违反：\n" + "\n".join(msg))

    def test_outer_exemptions_still_present(self):
        """反向断言（防豁免烂尾）：扩范围豁免表 _TENCENT_EXEMPT_OUTER 中每条登记的
        位置必须**仍存在** TencentProvider()，且同文本行**出现次数**与登记一致——
        equity_daily.py 两条豁免各 2 处同文本行，靠次数钉住增删。"""
        found = _scan_tencent_provider()
        for (rel, snip), (kind, reason, cnt) in sorted(_TENCENT_EXEMPT_OUTER.items()):
            with self.subTest(at=f"{rel}  {snip[:40]}"):
                fp = _ROOT / rel
                self.assertTrue(fp.exists(), f"{rel} 不存在（豁免条目失效：{reason}）")
                self.assertIn(
                    (rel, snip), found,
                    f"{rel} 中找不到豁免登记的 TencentProvider() 行（{reason}）：{snip}"
                    "——代码已改请同步更新/删除豁免登记")
                hits = sum(1 for ln in fp.read_text(encoding="utf-8").splitlines()
                           if ln.strip() == snip)
                self.assertEqual(
                    hits, cnt,
                    f"{rel} 中豁免行出现 {hits} 次 ≠ 登记 {cnt} 次（{reason}）——"
                    "同文本行被增删：新增须改走 QuoteBus 或更新登记，删除须同步减计数")

    def test_failopen_has_bus_reference(self):
        """fail-open 回退位置：同一函数体内必须同时出现 `quote_bus` 引用
        （直连只许作为 bus 的兜底存在，不许独立于 bus）。"""
        found = _scan_tencent_provider()
        for (rel, snip), (kind, reason) in sorted(_TENCENT_FREEZE.items()):
            if kind != "failopen":
                continue
            with self.subTest(at=f"{rel}  {snip[:50]}"):
                fp = _ROOT / rel
                if not fp.exists():
                    self.fail(f"{rel} 不存在（白名单条目失效：{reason}）")
                ln = found.get((rel, snip))
                self.assertIsNotNone(
                    ln, f"{rel} 中找不到登记行（{reason}）：{snip}")
                body = _enclosing_def_body(fp.read_text(encoding="utf-8").splitlines(), ln)
                self.assertIn(
                    "quote_bus", body,
                    f"{rel}:{ln} 登记为 fail-open 回退（{reason}），但其所在函数体内"
                    "找不到 quote_bus 引用——直连回退必须挂在 bus 调用之后；"
                    "若语义已变，请修正代码或改为 registered 并写明豁免理由。",
                )


# ════════════════════════════════════════════════════════════════
# 数据控制面守卫：防止“状态字段绕开版本门禁”和“同日成功永久幂等”复发
# ════════════════════════════════════════════════════════════════
def _function_source(rel, name):
    fp = _ROOT / rel
    src = fp.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(fp))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"找不到函数 {rel}:{name}；数据控制面入口不得静默改名")


_WRITE_CALLS = {"write_text", "write_bytes", "mkdir", "makedirs", "unlink", "rmtree",
                "replace", "rename", "to_csv", "to_parquet", "copy", "copy2", "move"}


def _direct_test_production_writes(fp: Path):
    """按函数作用域找明确的生产写调用；不冒充任意 Python 的完整数据流分析。"""
    try:
        tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
    except (OSError, SyntaxError) as exc:
        return [(0, f"unreadable_test:{type(exc).__name__}")]
    found = []

    def target_name(node):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        return None

    def inherits(node, names):
        return (isinstance(node, ast.AST)
                and any(isinstance(x, ast.Name) and x.id in names
                        for x in ast.walk(node)))

    def update_target(target, value, names):
        name = target_name(target)
        if not name or not isinstance(value, ast.AST):
            return
        text = ast.unparse(value)
        if any(x in text for x in ("TemporaryDirectory", "mkdtemp")):
            names.discard(name)
        elif "__file__" in text and ".parents" in text or inherits(value, names):
            names.add(name)

    def production_expr(node, names):
        if isinstance(node, ast.BinOp):
            return production_expr(node.left, names) or production_expr(node.right, names)
        # `source.name` 作为复制目标的文件名，不代表 source 所在的目录。
        if isinstance(node, ast.Attribute) and node.attr in {"name", "stem", "suffix"}:
            return False
        if inherits(node, names):
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            normalized = node.value.replace("\\", "/").lower()
            return (normalized.startswith(("t_io/", "execution/", "core/", "logs/", "cache/"))
                    or str(_ROOT).lower().replace("\\", "/") in normalized)
        return False

    def inspect_call(node, names):
        name = ast.unparse(node.func)
        leaf = name.rsplit(".", 1)[-1]
        is_os_delete = name in {"os.remove", "os.unlink", "os.rename"}
        if (leaf in {"replace", "rename"} and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Call)
                and isinstance(node.func.value.func, ast.Attribute)
                and node.func.value.func.attr in {"lower", "upper", "strip"}):
            return  # 字符串规范化，不是 Path/os 文件改名。
        if leaf not in _WRITE_CALLS and leaf != "open" and not is_os_delete:
            return
        if leaf == "open":
            # open(path, "w") 的路径在首个参数；path.open("w") 的路径在接收者。
            mode_index = 0 if isinstance(node.func, ast.Attribute) else 1
            if len(node.args) <= mode_index or not isinstance(node.args[mode_index], ast.Constant):
                return
            if not any(x in str(node.args[mode_index].value) for x in ("w", "a", "x", "+")):
                return
        candidates = list(node.args)
        if isinstance(node.func, ast.Attribute) and leaf in {
                "write_text", "write_bytes", "mkdir", "unlink", "rmtree",
                "replace", "rename", "to_csv", "to_parquet", "open"}:
            candidates.insert(0, node.func.value)
        if leaf in {"copy", "copy2", "move"}:
            candidates = node.args[1:2]  # source 可读，destination 才是写路径
        if name in {"os.replace", "os.rename"}:
            candidates = node.args[1:2]
        if any(production_expr(arg, names) for arg in candidates):
            found.append((node.lineno, ast.unparse(node)[:240]))

    def visit(node, names):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            local_names = set(names)
            for child in node.body if isinstance(node.body, list) else []:
                visit(child, local_names)
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                update_target(target, node.value, names)
        elif isinstance(node, ast.With):
            for item in node.items:
                if item.optional_vars is not None:
                    update_target(item.optional_vars, item.context_expr, names)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            if inherits(node.iter, names):
                name = target_name(node.target)
                if name:
                    names.add(name)
        elif isinstance(node, ast.Call):
            inspect_call(node, names)
        for child in ast.iter_child_nodes(node):
            visit(child, names)

    for child in tree.body:
        visit(child, {"ROOT", "_ROOT"})
    return found


class TestDataControlPlaneGuard(unittest.TestCase):
    def test_registered_dataset_access_is_complete_for_current_scope(self):
        from core.data_kernel.access_registry import validate_access_registry
        from core.data_kernel.registry import DATASET_REGISTRY
        self.assertEqual(validate_access_registry(DATASET_REGISTRY), [])

    def test_realtime_quality_uses_shared_batch_and_proven_isolation(self):
        quality = _function_source("core/market_data/quote_bus.py", "get_quotes_with_quality")
        self.assertIn("DataBatch", quality)
        self.assertIn("PartitionIssue", quality)
        self.assertIn("_get_quotes_impl", quality)
        legacy = _function_source("core/market_data/quote_bus.py", "get_quotes")
        self.assertIn("_get_quotes_impl", legacy)
        self.assertNotIn("_fetch(", legacy)
        projection = _function_source("execution/auto/oversold_gap_confirm/hooks.py",
                                      "_buy_data_quality_projection")
        self.assertIn("resolve_partitions", projection)
        self.assertIn("isolation_proofs", projection)
        apply = _function_source("execution/auto/oversold_gap_confirm/hooks.py",
                                 "_apply_buy_data_disposition")
        self.assertIn("partition_protocol_parity_failed", apply)
        resolver = _function_source("core/data_kernel/batch.py", "resolve_partitions")
        self.assertIn("isolation_unproven", resolver)
        self.assertIn("Consumption.BLOCK", resolver)

    def test_tests_do_not_directly_write_production_paths(self):
        offenders = []
        for fp in (_ROOT / "tests").rglob("*.py"):
            for line, call in _direct_test_production_writes(fp):
                offenders.append(f"{fp.relative_to(_ROOT).as_posix()}:{line}: {call}")
        self.assertEqual(offenders, [], "测试直接写生产路径；请改用 tempfile 独立根目录：\n"
                         + "\n".join(offenders))
        runner = (_ROOT / "scripts" / "run_regression.py").read_text(encoding="utf-8")
        self.assertIn("ProductionTreeGuard(REPO_ROOT)", runner)
        self.assertIn("phase3.production_tree_write_isolation", runner)

    def test_write_scanner_blocks_production_but_accepts_scoped_temp_roots(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "fixture.py"
            fp.write_text(
                "from pathlib import Path\n"
                "import tempfile\n"
                "ROOT = Path.cwd()\n"
                "def bad():\n"
                "    fp = ROOT / 't_io' / 'x.json'\n"
                "    fp.write_text('x')\n"
                "    (ROOT / 't_io' / 'y.json').open('w').close()\n"
                "def good():\n"
                "    fp = Path(tempfile.mkdtemp()) / 't_io' / 'x.json'\n"
                "    fp.write_text('x')\n"
                "    (Path(tempfile.mkdtemp()) / 't_io' / 'y.json').open('w').close()\n",
                encoding="utf-8")
            found = _direct_test_production_writes(fp)
        self.assertEqual(len(found), 2)
        self.assertEqual([line for line, _ in found], [6, 7])

    def test_s1_calendar_never_derives_target_from_market_cache(self):
        body = _function_source("core/s1_daily_scheduler.py", "expected_panel_end")
        self.assertIn("get_calendar", body)
        self.assertNotIn("daily_kline", body)
        monitor = _function_source("t_io/validation/factor_mining/ic_monitor.py", "resolve_as_of")
        self.assertIn("get_calendar", monitor)
        self.assertNotIn("daily_kline", monitor)

    def test_s1_success_and_ic_refresh_require_version_closure(self):
        scheduler = _function_source("core/s1_daily_scheduler.py", "run_daily_update")
        self.assertIn("gate0.allowed", scheduler)
        self.assertIn("gate1.allowed", scheduler)
        refresh = _function_source("scripts/s1_data_update.py", "cmd_ic_refresh")
        self.assertIn("publish_s1_ic_snapshot", refresh)
        self.assertIn('if not published["allowed"]', refresh)

    def test_only_ready_gate_can_grant_ic_production_permission(self):
        roots = (_ROOT / "core", _ROOT / "scripts",
                 _ROOT / "t_io" / "validation" / "factor_mining")
        found = []
        for base in roots:
            for fp in base.rglob("*.py"):
                for lineno, line in enumerate(fp.read_text(encoding="utf-8").splitlines(), 1):
                    if ("production_weight_change_allowed" in line
                            and re.search(r"(?:=|:)\s*True\b", line)):
                        found.append((fp.relative_to(_ROOT).as_posix(), lineno, line.strip()))
        self.assertEqual({x[0] for x in found}, {"core/data_kernel/readiness.py"},
                         f"发现绕开统一门禁的生产调权放行：{found}")
        monitor = _function_source("t_io/validation/factor_mining/ic_monitor.py", "build_monitor")
        self.assertIn('"production_weight_change_allowed": False', monitor)
        self.assertIn("candidate_weight_mult", monitor)
        readiness = _function_source("core/data_kernel/readiness.py", "project_ic_status")
        self.assertIn("if decision.production_allowed", readiness)

    def test_eod_idempotency_requires_content_and_code_fingerprint(self):
        body = _function_source("core/eod_research_chain.py", "run_after_breadth")
        self.assertIn("eod_input_fingerprint", body)
        self.assertIn("same_input and same_current", body)
        self.assertIn('load_current("eod.research", day)', body)
        self.assertIn("inputs_changed_during_run", body)
        self.assertIn("_publish_versioned_report", body)
        fingerprint = _function_source("core/eod_research_chain.py", "eod_input_fingerprint")
        node = ast.parse(fingerprint).body[0]
        if ast.get_docstring(node):
            node.body = node.body[1:]
        logic = ast.unparse(node)
        for volatile in ("trigger", "run_id", "callback_status"):
            self.assertNotIn(volatile, logic)
        paths = _function_source("core/eod_research_chain.py", "_eod_input_paths")
        self.assertIn("_EOD_DAY_INPUTS", paths)
        module_src = (_ROOT / "core" / "eod_research_chain.py").read_text(encoding="utf-8")
        self.assertIn("decision_{day}.json", module_src)
        self.assertIn("t_io/cache/daily_kline/*.json", paths)

    def test_eod_uses_declared_dag_and_freezes_natural_shadow_records(self):
        body = _function_source("core/eod_research_chain.py", "run_after_breadth")
        self.assertIn("dag = eod_dag()", body)
        self.assertIn("dependency_blockers", body)
        self.assertIn('"blocked_by"', body)
        graph = _function_source("core/eod_research_chain.py", "eod_dag")
        self.assertIn("validate_dag", graph)
        self.assertIn('DagNode("hypothesis", ("composite",))', graph)
        self.assertIn('DagNode("osc_decision_regime_eod", ("breadth",)', graph)
        for rel in ("core/osc_fundamental_shadow.py",
                    "core/osc_sentiment_entry_shadow.py",
                    "core/osc_cash_buffer_shadow.py"):
            record = _function_source(rel, "build_record")
            self.assertIn("natural_sample_frozen", record)
            self.assertIn("late_input_observed", record)
            self.assertIn("observed_input_hash", record)

    def test_eod_current_switch_uses_immutable_version_artifacts(self):
        body = _function_source("core/eod_research_chain.py", "_publish_versioned_report")
        self.assertIn('"eod.research"', body)
        self.assertIn('version_dir / "inputs.json"', body)
        self.assertIn('version_dir / "report.json"', body)
        self.assertIn("store.publish(manifest)", body)
        persist = _function_source("core/eod_research_chain.py", "_persist_report")
        self.assertNotIn("store.publish", persist)

    def test_parallel_acceptance_uses_latest_versions_and_separates_retirement(self):
        run = _function_source("core/eod_research_chain.py", "run_after_breadth")
        self.assertLess(run.index("_publish_versioned_report(root, report, input_snapshot, final_snapshot)"),
                        run.index("_persist_report(root, report)"))
        self.assertLess(run.index("_persist_report(root, report)"),
                        run.index("_observe_parallel_safely(root, day)"))
        publish = _function_source("core/eod_research_chain.py", "_publish_versioned_report")
        self.assertNotIn("_observe_parallel", publish)

        parallel_src = (_ROOT / "core" / "data_kernel" / "parallel.py").read_text(encoding="utf-8")
        self.assertIn("def evaluate_parallel", parallel_src)
        self.assertIn("load_current", parallel_src)
        self.assertIn("required_days < 5", parallel_src)
        self.assertIn("_has_qualified_version", parallel_src)
        compare = _function_source("core/data_kernel/parallel.py", "_comparison")
        self.assertIn("for name in _COMPARE_DIMS", compare)
        self.assertIn('_COMPARE_DIMS = ("input_hash", "metrics", "signals", "gate")', parallel_src)
        self.assertIn("def evaluate_retirement", parallel_src)
        self.assertIn("evaluate_cutover", parallel_src)
        self.assertIn("_proof_errors", parallel_src)
        self.assertIn('"automatic_deletion_performed": False', parallel_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
