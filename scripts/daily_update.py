#!/usr/bin/env python3
"""每日更新（TWSE 全市場端點；Phase 5 由排程觸發）。

    uv run python scripts/daily_update.py                       # 從資料湖最新日往前 7 天補到今天
    uv run python scripts/daily_update.py --start 2026-09-01    # 指定起點（補漏）
    uv run python scripts/daily_update.py --skip-reference      # 不更新宇宙種子／事件表

建議在交易日 21:30 之後執行（融資融券約 21:00 才公布）；未公布的資料集會在下次執行時補抓。
約 30–40 requests、2–3 分鐘；FinMind 只用 4 requests。
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import daily, pit_universe
from twquant.data.finmind import FinMindClient
from twquant.data.quality import run_all
from twquant.settings import today_tw


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--skip-reference", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    end = a.end or today_tw()

    print(f"→ TWSE 全市場日更（至 {end}）")
    print("  ", daily.update_daily(end, start=a.start))
    if not a.skip_reference:
        print("→ 宇宙種子與事件表")
        print("  ", daily.update_reference(FinMindClient(), end))
    print("→ 重建 PIT universe")
    pit_universe.build()

    checks, ok = run_all()
    for ch in checks:
        if not ch.passed:
            print("  " + str(ch))
    print("品質檢查", "通過" if ok else "未通過")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
