"""TWSE 官方資料（不佔 FinMind 額度）。

終止上市公司清單是「已下市股票市場別」的權威來源：
TaiwanStockDelisting 沒有 type 欄位，無法區分上市/上櫃。實測（2026-09-25）
市場別未解析的 57 檔已下市股全數不在本清單中 —— 也就是 100% 為上櫃股，
其中 32 檔曾被判為合格、混入了「僅上市」的宇宙。
"""
from __future__ import annotations

import re

import pandas as pd
import requests

from .lake import write_flat

DELISTED_URL = "https://www.twse.com.tw/rwd/zh/company/suspendListingCsvAndHtml"

# 清單最早一筆為民國 90 年 01 月（2001-01）；更早下市者無法以本清單判定
COVERAGE_START = "2001-01-01"

_ROW = re.compile(r"<td>(\d+)年(\d+)月(\d+)日</td>\s*<td>(.*?)</td>\s*<td>(\w+)</td>")


def fetch_delisted(timeout: int = 30) -> pd.DataFrame:
    resp = requests.get(DELISTED_URL, params={"type": "html", "lang": "zh"}, timeout=timeout)
    resp.raise_for_status()
    rows = _ROW.findall(resp.text)
    if not rows:
        raise RuntimeError("TWSE 終止上市清單解析失敗：頁面格式可能已變更")
    return pd.DataFrame([
        {"stock_id": sid, "stock_name": name.strip(),
         "date": f"{int(y) + 1911:04d}-{int(m):02d}-{int(d):02d}"}
        for y, m, d, name, sid in rows
    ])


def ingest_delisted() -> int:
    df = fetch_delisted()
    write_flat("twse_delisted", df)
    return len(df)
