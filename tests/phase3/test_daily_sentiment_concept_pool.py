# -*- coding: utf-8 -*-
"""`compute_concept_top3` 的概念列口径 / 空池兜底（2026-11-16，全离线）。

背景（owner 报「尾盘市场温度不更新」）：`execution/daily_sentiment.py` 原来按
`概念板块 != ""` 过滤，而 report_gen 的 DataLoader 现在把分类放在 `韭研分类`/`韭研概念`，
`概念板块`（旧 concept_boards）恒空 ⇒ 过滤后 0 行 ⇒ `fetch_for_date([])` 里
`ThreadPoolExecutor(max_workers=min(N, 0))` 抛 ValueError ⇒ 14:30 尾盘任务整个中断，
e5 涨跌停缓存 / sentiment_daily.jsonl 都没有当天行。

这里钉住两条契约：
  A. 概念列按**实际有值的列**取（韭研概念 > 概念板块 > concept），旧档仍可用；
  B. 一列都没有 / 池子为空 ⇒ 返回 NA/unavailable，**不出网、不抛**（不再让异常吞掉整张日档）。

运行：python -m unittest tests.phase3.test_daily_sentiment_concept_pool -v
"""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pandas as pd  # noqa: E402

import execution.daily_sentiment as ds  # noqa: E402


def _fake_mods(df, seen, empty_market=False, score=10):
    """替掉 report_gen 的三个模块：DataLoader / MarketDataFetcher / ConceptScorer。"""

    class DataLoader:
        def __init__(self, *a, **k):
            pass

        def load_watchlist(self):
            return df

    class MarketDataFetcher:
        def __init__(self, *a, **k):
            self.last_failed = []

        def fetch_for_date(self, codes, date_str):
            seen["codes"] = list(codes)
            if not codes:                      # 生产里就是这样炸的
                raise ValueError("max_workers must be greater than 0")
            if empty_market:
                return pd.DataFrame()
            return pd.DataFrame({"代码": list(codes), "涨跌幅": [1.0] * len(codes)})

    class ConceptScorer:
        def __init__(self, dimensions=None):
            pass

        def compute_batch(self, stock_list):
            out = []
            for s in stock_list:
                c = dict(s)
                c["总得分"] = score
                out.append(c)
            return out

    return {"rg_data_loader": types.SimpleNamespace(DataLoader=DataLoader),
            "rg_market_data": types.SimpleNamespace(MarketDataFetcher=MarketDataFetcher),
            "rg_scorer": types.SimpleNamespace(ConceptScorer=ConceptScorer)}


class TestConceptPoolColumns(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.params = {"report_gen_dir": self.td}
        self.seen = {}

    def _run(self, df, **kwargs):
        with mock.patch.object(ds, "_load_report_gen_modules",
                               side_effect=lambda _d: _fake_mods(df, self.seen, **kwargs)):
            return ds.compute_concept_top3("2026-11-16", params=self.params)

    def test_jiuyan_concept_column_is_used(self):
        """新档（韭研分类/韭研概念有值、概念板块空）→ 打分池非空，行情按这批代码取。"""
        df = pd.DataFrame({
            "代码": ["000001", "000002", "000003"],
            "概念板块": ["", "", ""],
            "韭研分类": ["AI应用", "半导体", ""],
            "韭研概念": ["AI游戏", "存储", ""],
        })
        r = self._run(df)
        self.assertEqual(r["pool_rows"], 2, "应按 韭研概念 非空过滤出 2 行")
        self.assertEqual(sorted(self.seen["codes"]), ["000001", "000002"])
        self.assertTrue(r["top3_names"], "有池子时 TOP3 应能算出来")

    def test_legacy_concept_board_column_still_works(self):
        """旧档（只有 概念板块）照旧可用。"""
        df = pd.DataFrame({
            "代码": ["000001"],
            "概念板块": ["AI应用"],
            "韭研分类": [""],
            "韭研概念": [""],
        })
        r = self._run(df)
        self.assertEqual(r["pool_rows"], 1)
        self.assertEqual(self.seen["codes"], ["000001"])

    def test_no_concept_column_no_network(self):
        """一列概念都没有 → 记 NA 返回，不调 fetch，不伪造成真实零分。"""
        df = pd.DataFrame({"代码": ["000001", "000002"], "名称": ["A", "B"]})
        r = self._run(df)
        self.assertEqual(r["pool_rows"], 0)
        self.assertIsNone(r["top3_avg"])
        self.assertEqual(r["data_status"], "unavailable")
        self.assertNotIn("codes", self.seen, "空池不许出网")

    def test_empty_market_data_raises_instead_of_fabricating_zero_scores(self):
        df = pd.DataFrame({"代码": ["000001"], "概念板块": ["AI应用"]})
        with self.assertRaisesRegex(RuntimeError, "拒绝把缺失行情伪记为 0 分"):
            self._run(df, empty_market=True)

    def test_real_zero_score_remains_ready_and_is_not_na(self):
        df = pd.DataFrame({"代码": ["000001"], "概念板块": ["AI应用"]})
        rec = self._run(df, score=0)
        self.assertEqual(rec["top3_avg"], 0.0)
        self.assertEqual(rec["data_status"], "ready")
        self.assertEqual(rec["fetch_ok"], 1)


class TestComputeDailySentimentConceptFallback(unittest.TestCase):
    """概念段抛异常时，`compute_daily_sentiment` 仍须产出**键集完整**的日档（2026-11-18）。

    实报：14:30 尾盘任务 `⚠️ push_daily_sentiment 后台异常（已吞掉）: 'sector_avgs'`
    —— 降级字典只有 4 个键，而拼返回值时读 `concept["sector_avgs"]/["fetch_ok"]/["fetch_failed"]`
    ⇒ KeyError ⇒ e5 缓存 / sentiment_daily.jsonl 当天行全缺（市场情绪面板停在上一交易日）。
    钢钉：概念段任何异常都只能把概念字段降为 NA，不许带崩整张日档。
    """

    def test_concept_exception_keeps_payload_complete(self):
        market = {"mode": "hold", "mode_cn": "持有", "pos_factor": 1.0,
                  "reason": "test", "heat_cn": "平稳"}
        with mock.patch.object(ds, "_detect_index_regime",
                               return_value=(None, 0.0, {"date": "2026-11-18",
                                                         "regime": "range", "score": 0.0})), \
             mock.patch.object(ds, "compute_concept_top3", side_effect=RuntimeError("boom")), \
             mock.patch.object(ds, "load_sentiment_history", return_value=[]), \
             mock.patch.object(ds, "fetch_board_index_pct_changes",
                               return_value={"sh000001": None}), \
             mock.patch.object(ds, "per_stock_decisions",
                               return_value={"market": market, "per_stock": {}}), \
             mock.patch.object(ds, "_holdings", return_value={}):
            out = ds.compute_daily_sentiment(mode="tail", as_of="2026-11-18")
        self.assertEqual(out["sector_avgs"], {})
        self.assertEqual(out["pool_rows"], 0)
        self.assertEqual(out["pool_codes"], 0)
        self.assertEqual(out["fetch_ok"], 0)
        self.assertEqual(out["fetch_failed_n"], 0)
        self.assertIsNone(out["top3_avg"])
        self.assertIsNone(out["z_top3"])
        self.assertEqual(out["concept_data_status"], "unavailable")
        self.assertEqual(out["overheat_streak"], 0)
        self.assertEqual(out["t_decision"]["concept_data_status"], "unavailable")
        self.assertIn("中性热度降级", out["t_decision"]["reason"])
        self.assertTrue(any("均值=NA" in reason for reason in out["reasons"]))
        card = ds.build_sentiment_card(out)
        rendered = str(card)
        self.assertIn("均值 NA", rendered)
        self.assertIn("z_top3=NA", rendered)

    def test_na_survives_real_decision_and_strict_file_serialization(self):
        history = [{"date": "2026-11-17", "score_S": 0.0,
                    "top3_avg": None, "z_top3": None}]
        with mock.patch.object(ds, "_detect_index_regime",
                               return_value=(None, 0.0, {"date": "2026-11-18",
                                                         "regime": "range", "score": 0.0})), \
             mock.patch.object(ds, "compute_concept_top3", side_effect=RuntimeError("boom")), \
             mock.patch.object(ds, "load_sentiment_history", return_value=history), \
             mock.patch.object(ds, "fetch_board_index_pct_changes",
                               return_value={"sh000001": None}), \
             mock.patch.object(ds, "_holdings", return_value={}):
            out = ds.compute_daily_sentiment(mode="tail", as_of="2026-11-18")
        self.assertIsNone(out["top3_avg"])
        self.assertIsNone(out["z_top3"])
        self.assertEqual(out["overheat_streak"], 0)
        self.assertEqual(out["t_decision"]["concept_data_status"], "unavailable")
        self.assertIn("观测值输出NA", out["t_decision"]["reason"])
        with tempfile.TemporaryDirectory() as td:
            jsonl = os.path.join(td, "sentiment.jsonl")
            csv = os.path.join(td, "sentiment.csv")
            with mock.patch.object(ds, "sentiment_log_dir", return_value=td), \
                    mock.patch.object(ds, "sentiment_jsonl_path", return_value=jsonl), \
                    mock.patch.object(ds, "sentiment_csv_path", return_value=csv):
                ds.save_sentiment_record(out)
            with open(jsonl, "r", encoding="utf-8") as f:
                raw = f.read()
            self.assertNotIn("NaN", raw)
            self.assertNotIn("Infinity", raw)
            import json
            saved = json.loads(raw)
            self.assertIsNone(saved["top3_avg"])
            self.assertIsNone(saved["z_top3"])
            self.assertEqual(saved["concept_data_status"], "unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
