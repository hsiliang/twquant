#!/usr/bin/env python3
"""驗證 TWSE 日更的欄位對應：對同一天，逐欄比對 TWSE 轉換結果與資料湖中的 FinMind 資料。

    uv run python scripts/verify_twse_daily.py                 # 預設 2026-09-24 與 2025-06-16
    uv run python scripts/verify_twse_daily.py --dates 2024-03-15

任何欄位不一致率 > 0.5% 即視為對應錯誤（exit 1）。約需 1 分鐘（每 3 秒 1 request）。
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import lake
from twquant.data import twse_daily as td

KEYS = {"price": ["date", "stock_id"], "per": ["date", "stock_id"], "shareholding": ["date", "stock_id"],
        "margin": ["date", "stock_id"], "inst_investors": ["date", "stock_id", "name"],
        "dividend_result": ["date", "stock_id"], "capital_reduction": ["date", "stock_id"],
        "month_revenue": ["date", "stock_id"], "taiex": ["date"], "taiex_total_return": ["date"]}
SKIP_COLS = {"year", "create_time", "note", "Note", "stock_name", "country"}
MAX_BAD = 0.005


def compare(name: str, new: pd.DataFrame, where: str) -> tuple[bool, list[str]]:
    old = lake.query(f"SELECT * FROM {{{name}}} WHERE {where}")
    if new.empty or old.empty:
        return False, [f"  {name}: TWSE {len(new)} 列、FinMind {len(old)} 列 —— 無法比對"]
    k = KEYS[name]
    for df in (new, old):
        df["stock_id"] = df["stock_id"].astype(str) if "stock_id" in df else None
        df["date"] = df["date"].astype(str)
    m = new.merge(old, on=k, suffixes=("_tw", "_fm"))
    lines = [f"  {name}: TWSE {len(new):,} 列、FinMind {len(old):,} 列、共同 {len(m):,} 列"]
    ok = len(m) > 0
    cols = [c for c in new.columns if c not in k and c not in SKIP_COLS and f"{c}_fm" in m]
    for c in cols:
        a, b = m[f"{c}_tw"], m[f"{c}_fm"]
        if pd.api.types.is_numeric_dtype(a) and pd.api.types.is_numeric_dtype(b):
            bad = ~np.isclose(a.astype(float), b.astype(float), rtol=1e-4, atol=1e-6, equal_nan=True)
        else:
            bad = a.astype(str).str.strip() != b.astype(str).str.strip()
        rate = bad.mean()
        flag = "✅" if rate <= MAX_BAD else "❌"
        ok &= rate <= MAX_BAD
        detail = ""
        if bad.any():
            ex = m.loc[bad, [*k, f"{c}_tw", f"{c}_fm"]].head(2).to_dict("records")
            detail = f"  例：{ex}"
        lines.append(f"    {flag} {c:34s} 不一致 {int(bad.sum()):5d}（{rate:.2%}）{detail}")
    return ok, lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", nargs="*", default=["2026-09-24", "2025-06-16"])
    a = ap.parse_args()
    c = td.TwseClient()
    all_ok = True
    for ds in a.dates:
        d = date.fromisoformat(ds)
        print(f"\n== {ds}")
        pi = td.price_and_index(c, d)
        if pi is None:
            print("  非交易日")
            continue
        for name in ("price", "taiex", "taiex_total_return"):
            ok, lines = compare(name, pi[name], f"date = '{ds}'")
            all_ok &= ok
            print("\n".join(lines))
        for name, fn in td.DAILY.items():
            ok, lines = compare(name, fn(c, d), f"date = '{ds}'")
            all_ok &= ok
            print("\n".join(lines))

    s, e = date(2026, 6, 1), date(2026, 9, 24)
    print(f"\n== 事件 {s} ~ {e}")
    for name, fn, s0 in (("dividend_result", td.dividend_result, s),
                         ("capital_reduction", td.capital_reduction, date(2025, 1, 1))):
        new = fn(c, s0, e)
        ids = ",".join(f"'{x}'" for x in new["stock_id"].unique()) or "''"
        ok, lines = compare(name, new, f"date BETWEEN '{s0}' AND '{e}' AND stock_id IN ({ids})")
        all_ok &= ok
        print("\n".join(lines))

    rev = td.month_revenue(c)
    ok, lines = compare("month_revenue", rev, f"date = '{rev['date'].iloc[0]}'")
    all_ok &= ok
    print(f"\n== 月營收（最新月份 {rev['date'].iloc[0]}）\n" + "\n".join(lines))

    print("\n" + ("全部欄位對應正確。" if all_ok else "有欄位對應錯誤，請檢查上方 ❌。"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
