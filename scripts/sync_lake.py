#!/usr/bin/env python3
"""資料湖與物件儲存（R2）同步。

    uv run python scripts/sync_lake.py push --dry-run   # 看會上傳哪些檔
    uv run python scripts/sync_lake.py push             # 首次：把本機 346 MB 資料湖傳上去
    uv run python scripts/sync_lake.py pull             # 雲端排程開頭：取回最新資料湖
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant import storage


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("direction", choices=["push", "pull"])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    plan = (storage.push if a.direction == "push" else storage.pull)(dry_run=a.dry_run)
    verb = "將" if a.dry_run else "已"
    print(f"{a.direction}：{verb}傳送 {len(plan.transfer)} 個檔案、{plan.skipped} 個未變動")
    for k in plan.transfer[:20]:
        print("  ", k)
    if len(plan.transfer) > 20:
        print(f"   …另 {len(plan.transfer) - 20} 個")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
