# -*- coding: utf-8 -*-
"""按 iFinD 公司资料接口分批核查半导体边界股（只读，不写 watchlist）。"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent
TOOL = Path(r"C:/Users/Lenovo/AppData/Roaming/kimi-desktop/daimon-share/daimon/runtime/kimi-code/home/plugins/managed/ifind/scripts/ifind_tool.py")
CODES = [
    "000711", "001269", "002077", "002081", "002685", "002811",
    "301583", "301660", "301697", "301717", "600076", "600228",
    "600651", "605178", "603030", "688797", "688835", "920298",
    "920015", "920117", "920193", "920489", "600641", "003043",
    "300721", "301256", "002455", "300446", "300806", "300905",
    "301599", "300203", "300797", "688125", "688056", "600587",
]


def ticker(code: str) -> str:
    if code.startswith(("92", "83", "87", "43")):
        return code + ".BJ"
    return code + (".SH" if code.startswith(("5", "6", "9")) else ".SZ")


def main() -> int:
    log = []
    for n, start in enumerate(range(0, len(CODES), 3), 1):
        batch = CODES[start:start + 3]
        csv_path = OUT / f"profile_{n:02d}.csv"
        params = {
            "ticker": ",".join(ticker(c) for c in batch),
            "file_path": str(csv_path),
            "request_time": "2026-11-29",
            "format": "json",
        }
        params_path = OUT / f"params_{n:02d}.json"
        params_path.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
        cmd = [sys.executable, str(TOOL), "call", "--api-name", "ifind_get_stock_info",
               "--params-file", str(params_path)]
        try:
            proc = subprocess.run(cmd, cwd=ROOT, text=True, encoding="utf-8",
                                  errors="replace", capture_output=True, timeout=120)
            item = {"batch": n, "codes": batch, "returncode": proc.returncode,
                    "stdout": proc.stdout, "stderr": proc.stderr,
                    "csv": str(csv_path), "csv_exists": csv_path.exists()}
        except subprocess.TimeoutExpired:
            item = {"batch": n, "codes": batch, "returncode": None,
                    "error": "timeout", "csv": str(csv_path), "csv_exists": csv_path.exists()}
        log.append(item)
        print(f"[{n:02d}] {','.join(batch)} rc={item['returncode']} csv={item['csv_exists']}")
        if item.get("stdout"):
            print(item["stdout"][:5000])
        if item.get("stderr"):
            print(item["stderr"][:1000])
        (OUT / "query_log.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(0.3)
    failed = [x for x in log if x["returncode"] != 0 or not x["csv_exists"]]
    print(f"完成：{len(log) - len(failed)}/{len(log)} 批成功；失败 {len(failed)} 批")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
