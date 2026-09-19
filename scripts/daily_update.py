#!/usr/bin/env python3
"""每日增量更新（Phase 5 會由排程觸發此腳本）。"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import ingest, pit_universe
from twquant.data.finmind import FinMindClient
from twquant.data.quality import run_all


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    c = FinMindClient()
    ids = pit_universe.prescreen_from_price()
    print(f"增量更新 {len(ids):,} 檔…")
    print(ingest.daily_increment(c, ids, lookback_days=10))
    pit_universe.build()
    checks, ok = run_all()
    for ch in checks:
        if not ch.passed:
            print("  " + str(ch))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
