#!/usr/bin/env python3
"""由歷史報價重建 Point-in-Time Universe。

    uv run python scripts/build_universe.py
    uv run python scripts/build_universe.py --policy exclude
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import lake, pit_universe, twse


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=["flag", "exclude"], default="flag")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    # 已下市股的市場別來源（TWSE 官方，1 個 request，不佔 FinMind 額度）；每次重建都刷新
    try:
        print(f"TWSE 終止上市清單：{twse.ingest_delisted()} 筆")
    except Exception as e:
        if not lake.exists("twse_delisted"):
            raise
        print(f"⚠ TWSE 終止上市清單更新失敗，沿用舊檔：{e}")

    df = pit_universe.build(unresolved_policy=a.policy)
    latest = df["date"].max()
    today = df[(df["date"] == latest) & df["eligible"]]
    print(f"\n最新交易日 {latest} 合格標的 {len(today)} 檔，前 15 檔：")
    print(today.nlargest(15, "turnover_ma20")[
        ["stock_id", "close", "turnover_ma20", "industry"]].to_string(index=False))

    fails = df.loc[~df["eligible"], "fail_reasons"].str.split(";").explode()
    print("\n排除原因分布：")
    print(fails[fails != ""].value_counts().to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
