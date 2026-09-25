"""價值軌因子面板（規格見 docs/phase2-value-spec.md §3）。

基本面一律經由 features.pit 取得，自動套用公告延遲；本模組不直接讀 lake 的財報。
"""
from __future__ import annotations

import pandas as pd

from ..data import lake
from . import pit

NET_INCOME = "EquityAttributableToOwnersOfParent"   # 損益表中此欄 = 歸屬母公司「淨利」（名稱易誤解）
NET_INCOME_PRE_IFRS = "NetIncome"                   # 2012 年以前（IFRS 前）只有本期淨利，含少數股權
EQUITY = "EquityAttributableToOwnersOfParent"       # 資產負債表中此欄 = 歸屬母公司「權益」
TTM_MAX_SPAN_DAYS = 370                              # 近四季的期末日跨度上限（確保連續）
VOL_WINDOW, VOL_MIN_OBS = 250, 200


def quarterly_fundamentals() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(損益表 TTM 淨利, 資產負債表 權益與負債比)，各自附 available_date。"""
    # IFRS（2013 起）用歸屬母公司淨利；之前沒有此欄，退回本期淨利。
    # 若只讀 IFRS 欄位，TTM 要等 2014 年中才湊滿四季，2013 整年會無法選股。
    inc = pit.load("income_statement",
                   where=f"type IN ('{NET_INCOME}', '{NET_INCOME_PRE_IFRS}')",
                   columns="date, stock_id, type, value")
    inc["_pref"] = (inc["type"] != NET_INCOME).astype(int)
    inc = (inc.sort_values(["stock_id", "date", "_pref"])
              .drop_duplicates(["stock_id", "date"], keep="first").drop(columns="_pref"))
    bs = pit.load("balance_sheet",
                  where=f"type IN ('{EQUITY}', 'Equity', 'NoncontrollingInterests', "
                        "'Liabilities', 'TotalAssets')",
                  columns="date, stock_id, type, value")

    inc = inc.sort_values(["stock_id", "date"])
    inc["_d"] = pd.to_datetime(inc["date"])
    g = inc.groupby("stock_id")
    inc["ni_ttm"] = g["value"].transform(lambda s: s.rolling(4).sum())
    span = (inc["_d"] - g["_d"].shift(3)).dt.days
    inc.loc[~(span <= TTM_MAX_SPAN_DAYS), "ni_ttm"] = pd.NA   # 缺季 → 不算

    b = bs.pivot_table(index=["stock_id", "date"], columns="type", values="value",
                       aggfunc="last").reset_index()
    avail_bs = bs.groupby(["stock_id", "date"])["available_date"].max().reset_index()
    b = b.merge(avail_bs, on=["stock_id", "date"])
    # 金融業資產負債表沒有「歸屬母公司權益」欄，改用 權益總計 − 非控制權益
    parent = b["Equity"] - b.get("NoncontrollingInterests", 0).fillna(0)
    eq = b[EQUITY].fillna(parent) if EQUITY in b else parent
    b["equity"] = eq.where(eq > 0)
    b["debt_ratio"] = b["Liabilities"] / b["TotalAssets"]
    # 損益表與資產負債表分開回傳、分開 asof：若合併成同一列，某季只有損益表時
    # asof 會挑中這筆「權益為空」的最新列，ROE 就憑空消失（實測 2013-06 少了 17%）
    return (inc[["stock_id", "date", "available_date", "ni_ttm"]].dropna(subset=["ni_ttm"]),
            b[["stock_id", "date", "available_date", "equity", "debt_ratio"]].dropna(subset=["equity"]))


def volatility(ret: pd.DataFrame) -> pd.DataFrame:
    """250 日還原日報酬標準差（至少 200 個觀測值）。"""
    return ret.rolling(VOL_WINDOW, min_periods=VOL_MIN_OBS).std()


def factor_panel(signal_dates: list[str], ret: pd.DataFrame) -> pd.DataFrame:
    """每個換股日 × 合格股票的原始因子值（尚未轉百分位）。"""
    dates_sql = ",".join(f"'{d}'" for d in signal_dates)
    uni = lake.query(f"""
        SELECT date, stock_id, industry, market_cap FROM {{pit_universe}}
        WHERE eligible AND date IN ({dates_sql})
    """)
    uni["stock_id"] = uni["stock_id"].astype(str)
    uni["date"] = uni["date"].astype(str)

    per = lake.query(f"""
        SELECT date, stock_id, PER, dividend_yield FROM {{per}}
        WHERE date >= '{min(signal_dates)[:4]}-01-01'
    """)
    per["stock_id"] = per["stock_id"].astype(str)
    per = per.assign(available_date=pd.to_datetime(per["date"]))
    out = pit.asof_attach(uni, per[["stock_id", "available_date", "PER", "dividend_yield"]])
    # PER 資料若超過 5 個日曆日未更新就不用（停牌或資料缺漏）
    last_per = pit.asof_attach(uni, per[["stock_id", "available_date"]].assign(
        per_date=per["available_date"]), ["per_date"])
    stale = (pd.to_datetime(out["date"]) - last_per["per_date"]).dt.days > 5
    out.loc[stale.values, ["PER", "dividend_yield"]] = pd.NA

    inc, bs = quarterly_fundamentals()
    out = pit.asof_attach(out, inc, ["ni_ttm"])
    out = pit.asof_attach(out, bs, ["equity", "debt_ratio"])
    out["roe_ttm"] = out["ni_ttm"] / out["equity"]

    vol = volatility(ret).stack().rename("vol").reset_index()
    vol.columns = ["date", "stock_id", "vol"]
    out = out.merge(vol[vol["date"].isin(signal_dates)], on=["date", "stock_id"], how="left")

    fin = pit._financial_ids()
    out["is_financial"] = out["stock_id"].isin(fin)
    return out
