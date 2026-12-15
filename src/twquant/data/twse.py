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

DELISTED_URL = "https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml"

# 清單最早一筆為民國 90 年 01 月（2001-01）；更早下市者無法以本清單判定
COVERAGE_START = "2001-01-01"

_ROC_DATE = re.compile(r"(\d{2,3})/(\d{1,2})/(\d{1,2})")


def fetch_delisted(timeout: int = 30) -> pd.DataFrame:
    resp = requests.get(
        DELISTED_URL, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, timeout=timeout
    )
    resp.raise_for_status()
    records = resp.json()
    if not isinstance(records, list) or not records:
        raise RuntimeError("TWSE 終止上市清單解析失敗：OpenAPI 回傳格式可能已變更")

    rows = []
    for record in records:
        if not isinstance(record, dict):
            raise RuntimeError("TWSE 終止上市清單解析失敗：OpenAPI 回傳格式可能已變更")
        match = _ROC_DATE.fullmatch(str(record.get("DelistingDate", "")).strip())
        if match is None or not record.get("Company") or not record.get("Code"):
            raise RuntimeError("TWSE 終止上市清單解析失敗：OpenAPI 回傳格式可能已變更")
        year, month, day = (int(value) for value in match.groups())
        rows.append({
            "stock_id": str(record["Code"]).strip(),
            "stock_name": str(record["Company"]).strip(),
            "date": f"{year + 1911:04d}-{month:02d}-{day:02d}",
        })
    return pd.DataFrame(rows)


def ingest_delisted() -> int:
    df = fetch_delisted()
    write_flat("twse_delisted", df)
    return len(df)
