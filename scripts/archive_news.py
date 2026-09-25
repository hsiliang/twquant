#!/usr/bin/env python3
"""每日存下持股與候選股的新聞標題（Google News RSS，免費）。

目的：FinBERT 等新聞情緒方法需要「當時的新聞」才能公平檢驗，而新聞無法事後回補；
從現在開始累積，約兩年後可檢驗研究假說 H3（docs/research-protocol.md）。
"""
from __future__ import annotations

import logging
import re
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.agent import sources
from twquant.data import lake, pit_universe
from twquant.paper.ledger import Ledger
from twquant.settings import today_tw


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    led = Ledger()
    ids = set()
    if led.state:
        for sl in led.state.sleeves.values():
            ids |= set(sl.shares) | set((sl.pending or {}).get("target", {}))
    names = pit_universe.stock_attributes().set_index("stock_id")["stock_name"].to_dict()
    today = today_tw().isoformat()
    rows = []
    for sid in sorted(ids):
        q = f"{re.sub(r'[-*].*$|[*]', '', names.get(sid, sid)).strip() or sid} {sid}"
        try:
            for n in sources.news(q, days=2, limit=20):
                rows.append({"date": n["date"] or today, "stock_id": sid, "title": n["title"],
                             "source": n["source"], "fetched": today})
        except Exception as e:  # 單檔失敗不影響其他
            logging.warning("%s 新聞抓取失敗：%s", sid, e)
        time.sleep(1)
    if rows:
        df = pd.DataFrame(rows)
        df["_y"] = df["date"].str[:4].astype(int)
        for y, part in df.groupby("_y"):
            lake.write_partition("news_headlines", part.drop(columns="_y"), int(y))
    print(f"新聞標題：{len(ids)} 檔、{len(rows)} 則")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
