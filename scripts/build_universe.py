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

from twquant.data import pit_universe


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=["flag", "exclude"], default="flag")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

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
