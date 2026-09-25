#!/usr/bin/env python3
"""季度更新：財報三表＋股利（FinMind 逐股，只抓近 400 天）。

    uv run python scripts/quarterly_update.py --plan
    uv run python scripts/quarterly_update.py

執行時機（財報公告期限的隔天）：4/1（年報）、5/16、8/15、11/15；
金融業期限較晚，再於 6/2、9/1、12/1 各跑一次。
對象 = 目前上市且曾經合格的股票 ∪ 今天合格的股票；約 4 × 700 = 2,800 requests ≈ 5 小時，可中斷續跑。
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import daily, lake, pit_universe
from twquant.data.finmind import FinMindClient, FinMindQuotaExhausted
from twquant.settings import datasets_config, today_tw


def targets() -> list[str]:
    listed = set(pit_universe.universe_seed().query("status == 'listed'")["stock_id"])
    ever = set(pit_universe.all_stock_ids_ever())
    latest = lake.query("SELECT max(date) AS d FROM {pit_universe}").iloc[0]["d"]
    today = set(pit_universe.on_date(str(latest))["stock_id"].astype(str))
    return sorted((ever & listed) | today)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--max-minutes", type=int, default=0,
                    help="時間到就存檔停下（雲端 job 有 6 小時上限；被強制終止會來不及上傳進度）")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ids = targets()
    n = len(ids) * len(daily.QUARTERLY_DATASETS)
    rph = datasets_config()["api"]["requests_per_hour"]
    print(f"季度更新：{len(ids)} 檔 × {len(daily.QUARTERLY_DATASETS)} 資料集 = {n:,} requests ≈ {n / rph:.1f} 小時")
    if a.plan:
        return 0
    timed_out = False
    if a.max_minutes:
        def _stop(*_):
            nonlocal timed_out
            timed_out = True
            raise KeyboardInterrupt
        signal.signal(signal.SIGALRM, _stop)
        signal.alarm(a.max_minutes * 60)
    try:
        print(daily.update_quarterly(FinMindClient(), ids, today_tw()))
    except (FinMindQuotaExhausted, KeyboardInterrupt) as e:
        if timed_out:
            print(f"達到 {a.max_minutes} 分鐘上限，進度已存檔；同一個月內下次執行會續傳。")
            return 0
        print(f"已中斷（{type(e).__name__}）。同一個月內重跑即續傳。")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
