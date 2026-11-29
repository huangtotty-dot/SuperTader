# -*- coding: utf-8 -*-
"""通过 iFinD 批量核验本轮非机器人空概念股票；结果只写工作区。"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(r"E:\superTrader")
OUT = ROOT / "data_cleaning" / "ifind_category_audit_20261129"
TOOL = Path(r"C:\Users\Lenovo\AppData\Roaming\kimi-desktop\daimon-share\daimon\runtime\kimi-code\home\plugins\managed\ifind\scripts\ifind_tool.py")
BATCHES = [
    ["920227.BJ", "920779.BJ", "920790.BJ"],
    ["920932.BJ", "920060.BJ", "920125.BJ"],
    ["920130.BJ", "920953.BJ", "920641.BJ"],
    ["920071.BJ", "920247.BJ", "920083.BJ"],
    ["920161.BJ", "920176.BJ", "920174.BJ"],
    ["920204.BJ", "920171.BJ", "920184.BJ"],
    ["920806.BJ", "920202.BJ", "920190.BJ"],
    ["920857.BJ", "920876.BJ", "920976.BJ"],
    ["920223.BJ", "920662.BJ", "920111.BJ"],
    ["920522.BJ", "920523.BJ", "920493.BJ"],
]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    results = []
    for index, tickers in enumerate(BATCHES, 5):
        csv_path = OUT / f"profile_{index:02d}.csv"
        params = {"ticker": ",".join(tickers), "file_path": str(csv_path).replace("\\", "/"),
                  "request_time": "2026-11-29"}
        proc = subprocess.run([
            sys.executable, str(TOOL), "call", "--api-name", "ifind_get_stock_info",
            "--params-json", json.dumps(params, ensure_ascii=False),
        ], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        (OUT / f"profile_{index:02d}.log").write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
        ok = proc.returncode == 0 and csv_path.exists()
        results.append({"batch": index, "tickers": tickers, "ok": ok, "file": str(csv_path)})
        print(f"batch {index:02d}: {'OK' if ok else 'FAILED'} {','.join(tickers)}")
        if not ok:
            print(proc.stdout[-1200:], proc.stderr[-1200:])
    (OUT / "fetch_status.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    if not all(row["ok"] for row in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
