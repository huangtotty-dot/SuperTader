# -*- coding: utf-8 -*-
"""daily_review GBK 控制台摘要专项回归（子进程级；只写临时沙箱）。"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "t_io" / "validation" / "daily_review" / "daily_review.py"
DATE = "2026-12-28"


def _snapshot_meta(paths):
    out = {}
    for base in paths:
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                st = p.stat()
                out[p.relative_to(ROOT).as_posix()] = (st.st_mode, st.st_size, st.st_mtime_ns)
    return out


class TestDailyReviewGBK(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.script = self.root / "t_io" / "validation" / "daily_review" / "daily_review.py"
        self.script.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT, self.script)
        (self.root / "t_io" / "state").mkdir(parents=True)
        (self.root / "t_io" / "logs").mkdir(parents=True)
        (self.root / "t_io" / "logs" / "closure_audit.jsonl").write_text("", encoding="utf-8")
        (self.root / "t_io" / "logs" / f"t_trader_sys_{DATE}.log").write_text("", encoding="utf-8")
        (self.root / "doc" / "每日复盘").mkdir(parents=True)
        (self.root / "doc" / "每日复盘" / f"{DATE}_复盘.md").write_text("# 复盘\n", encoding="utf-8")
        # 合法空仓：避免外部行情依赖，聚焦控制台编码与产物
        (self.root / "t_io" / "state" / f"holdings_daily_{DATE}.json").write_text(
            json.dumps({"date": DATE, "eod": True, "holdings": []}, ensure_ascii=False),
            encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _env(self):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "gbk"
        env["PYTHONUTF8"] = "0"
        env.pop("PYTHONPATH", None)
        return env

    def _run(self, env=None):
        return subprocess.run(
            [sys.executable, str(self.script), "--date", DATE],
            cwd=str(self.root), env=env or self._env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)

    def test_gbk_environment_is_actually_non_utf8(self):
        cp = subprocess.run([sys.executable, "-c", "import sys;sys.stdout.write(sys.stdout.encoding)"],
                            env=self._env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertIn(cp.stdout.decode("ascii", "replace").lower(), ("gbk", "cp936"))

    def test_alpha_beta_missing_branch_rc0_and_artifacts(self):
        prod_outputs = [ROOT / "t_io" / "validation" / "daily_review" / f"daily_review_{DATE}.json",
                        ROOT / "t_io" / "validation" / "daily_review" / f"kpi_{DATE}.json",
                        ROOT / "doc" / "每日复盘" / f"{DATE}_复盘.md"]
        def prod_meta():
            out = {}
            for fp in prod_outputs:
                out[fp.as_posix()] = (fp.exists(),
                                      (fp.stat().st_size, fp.stat().st_mtime_ns) if fp.exists() else None)
            return out
        before = prod_meta()
        cp = self._run()
        raw = cp.stdout
        text = raw.decode("utf-8", "replace")
        self.assertEqual(cp.returncode, 0, text[-2000:])
        self.assertIn("⚪ 未落盘", text)
        self.assertNotIn("UnicodeEncodeError", text)
        self.assertNotIn("Traceback (most recent call last)", text)
        res = json.loads((self.root / "t_io" / "validation" / "daily_review" /
                          f"daily_review_{DATE}.json").read_text(encoding="utf-8"))
        kpi = json.loads((self.root / "t_io" / "validation" / "daily_review" /
                          f"kpi_{DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(res["date"], DATE)
        self.assertEqual(kpi["date"], DATE)
        self.assertTrue(Path(res["alpha_beta_file"]).as_posix().endswith(f"t_io/metrics/equity_daily_{DATE}.json"))
        report = (self.root / "doc" / "每日复盘" / f"{DATE}_复盘.md").read_text(encoding="utf-8")
        self.assertIn("α/β 未落盘", report)
        self.assertEqual(before, prod_meta(), "测试不得写生产输出路径（只写临时沙箱）")

    def test_alpha_beta_existing_branch_rc0_and_artifacts(self):
        mdir = self.root / "t_io" / "metrics"
        mdir.mkdir(parents=True, exist_ok=True)
        (mdir / f"equity_daily_{DATE}.json").write_text(json.dumps({
            "date": DATE, "equity": 500000.0, "market_value": 0.0, "cash": 500000.0,
            "account_ret": 0.0, "benchmark_ret": 0.0, "benchmark_aux_ret": 0.0,
            "alpha": 0.0, "t0_realized": 0.0, "source": "test"}, ensure_ascii=False),
            encoding="utf-8")
        cp = self._run()
        text = cp.stdout.decode("utf-8", "replace")
        self.assertEqual(cp.returncode, 0, text[-2000:])
        self.assertIn("α/β: 已落盘", text)
        self.assertNotIn("UnicodeEncodeError", text)
        self.assertNotIn("Traceback (most recent call last)", text)
        res = json.loads((self.root / "t_io" / "validation" / "daily_review" /
                          f"daily_review_{DATE}.json").read_text(encoding="utf-8"))
        self.assertTrue(Path(res["alpha_beta_file"]).exists())
        report = (self.root / "doc" / "每日复盘" / f"{DATE}_复盘.md").read_text(encoding="utf-8")
        self.assertIn("α/β 收益日统计", report)
        self.assertNotIn("α/β 未落盘", report)
        self.assertTrue((self.root / "t_io" / "validation" / "daily_review" /
                         f"kpi_{DATE}.json").exists())

    def test_business_failure_still_nonzero(self):
        (self.root / "t_io" / "state" / f"holdings_daily_{DATE}.json").unlink()
        cp = self._run()
        self.assertEqual(cp.returncode, 2)
        text = cp.stdout.decode("utf-8", "replace")
        self.assertIn("insufficient_data", text)
        self.assertFalse((self.root / "t_io" / "validation" / "daily_review" /
                          f"daily_review_{DATE}.json").exists())

    def test_console_helper_handles_none_and_no_reconfigure(self):
        import ast
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        node = next(n for n in tree.body
                    if isinstance(n, ast.FunctionDef) and n.name == "_configure_console_stream")
        ns = {"io": io, "sys": sys}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SCRIPT), "exec"), ns)
        fn = ns["_configure_console_stream"]
        self.assertIsNone(fn(None))

        class NoReconf:
            def __init__(self):
                self.buffer = io.BytesIO()
        wrapped = fn(NoReconf())
        self.assertIsInstance(wrapped, io.TextIOWrapper)
        wrapped.write("⚪ 测试")
        wrapped.flush()
        self.assertTrue(wrapped.buffer.getvalue().decode("utf-8").startswith("⚪"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
