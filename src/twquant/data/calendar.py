"""TWSE 開休市日曆（規格見 docs/phase5-paper-spec.md §3）。

OpenAPI `holidaySchedule` 只提供「當年」的休市日；名稱含「開始交易」「最後交易」者是交易日的註記，
不是休市。臨時休市（颱風）不在表內 —— 呼叫端必須能容忍「預期的最後交易日沒有資料」。
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from . import lake
from .twse_daily import TwseClient, roc_date

TRADING_NOTES = ("開始交易", "最後交易")


def fetch(c: TwseClient | None = None) -> pd.DataFrame:
    c = c or TwseClient()
    rows = [{"date": roc_date(r.get("Date")), "name": str(r.get("Name", "")).strip()}
            for r in c.openapi("holidaySchedule/holidaySchedule") if r.get("Date")]
    df = pd.DataFrame(rows, columns=["date", "name"])
    df["closed"] = ~df["name"].str.contains("|".join(TRADING_NOTES))
    return df


def update(c: TwseClient | None = None) -> int:
    """與既有日曆合併（每年只提供當年，累積保存歷年）。TWSE 回傳空值時保留舊日曆，不中斷每日更新。"""
    df = fetch(c)
    return lake.upsert_flat("holiday_schedule", df) if not df.empty else 0


def holidays() -> set[str]:
    df = lake.read("holiday_schedule")
    return set(df.loc[df["closed"].astype(bool), "date"]) if not df.empty else set()


def is_trading_day(d: date, closed: set[str] | None = None) -> bool:
    closed = holidays() if closed is None else closed
    return d.weekday() < 5 and d.isoformat() not in closed


def next_trading_day(d: date, closed: set[str] | None = None) -> date:
    closed = holidays() if closed is None else closed
    n = d + timedelta(days=1)
    while not is_trading_day(n, closed):
        n += timedelta(days=1)
    return n


def last_trading_day_of_month(d: date, closed: set[str] | None = None) -> date:
    closed = holidays() if closed is None else closed
    n = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    while not is_trading_day(n, closed):
        n -= timedelta(days=1)
    return n


def latest_trading_day(asof: date, closed: set[str] | None = None) -> date:
    """asof（含）以前最近的一個交易日。"""
    closed = holidays() if closed is None else closed
    n = asof
    while not is_trading_day(n, closed):
        n -= timedelta(days=1)
    return n
