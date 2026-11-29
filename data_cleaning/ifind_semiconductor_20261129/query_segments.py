# -*- coding: utf-8 -*-
"""对边界股补查 2025 年业务分部，区分半导体与通用产品（只读）。"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "segments"
TOOL = Path(r"C:/Users/Lenovo/AppData/Roaming/kimi-desktop/daimon-share/daimon/runtime/kimi-code/home/plugins/managed/ifind/scripts/ifind_tool.py")
CODES = ["603360", "002643", "300331", "601208", "605589", "300537", "688127", "688502", "603297",
         "603306", "300398", "300990", "603155", "603928", "920570", "920971", "300285", "003022"]


def ticker(code):
    if code.startswith("92"):
        return code + ".BJ"
    return code + (".SH" if code.startswith("6") else ".SZ")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    log = []
    for i in range(0, len(CODES), 3):
        batch = CODES[i:i + 3]
        csv_path = OUT / f"segments_{i // 3 + 1:02d}.csv"
        params = {"ticker": ",".join(ticker(c) for c in batch), "file_path": str(csv_path),
                  "financial_parameter": "20251231", "format": "json"}
        proc = subprocess.run([sys.executable, str(TOOL), "call", "--api-name",
                               "ifind_get_stock_business_segmentation", "--params-json",
                               json.dumps(params, ensure_ascii=False)], cwd=ROOT, text=True,
                              encoding="utf-8", errors="replace", capture_output=True, timeout=120)
        item = {"codes": batch, "returncode": proc.returncode, "stdout": proc.stdout,
                "stderr": proc.stderr, "csv_exists": csv_path.exists()}
        log.append(item)
        print(batch, proc.returncode, csv_path.exists())
        if proc.returncode or not csv_path.exists():
            print(proc.stdout[:3000], proc.stderr[:1000])
    (OUT / "query_log.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    return int(any(x["returncode"] or not x["csv_exists"] for x in log))


if __name__ == "__main__":
    raise SystemExit(main())
