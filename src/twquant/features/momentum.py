"""動能軌因子面板（規格見 docs/phase2-momentum-spec.md §2–3）。

月營收一律經由 features.pit 取得（available_date = 次月 1 日 + 10 天）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..data import lake
from . import pit
from .value import quarterly_fundamentals

YOY_CAP = 2.0          # 年增率上限 +200%
TREND_MA = 60
PMOM_LOOKBACK, PMOM_SKIP = 120, 20


def revenue_momentum() -> pd.DataFrame:
    """每檔每個營收月份一列：3 個月年增率、6 個月持續性、available_date。"""
    return revenue_signals(pit.load(
        "month_revenue", columns="date, stock_id, revenue, revenue_year, revenue_month"))


def revenue_signals(rev: pd.DataFrame) -> pd.DataFrame:
    """純計算（可單獨測試）：rev 須含 stock_id, revenue, revenue_year, revenue_month, available_date。"""
    rev = rev.copy()
    rev["stock_id"] = rev["stock_id"].astype(str)
    rev["p"] = rev["revenue_year"].astype(int) * 12 + rev["revenue_month"].astype(int) - 1
    rev = rev.sort_values("available_date").drop_duplicates(["stock_id", "p"], keep="last")

    out = []
    for sid, g in rev.groupby("stock_id"):
        # 補齊缺月 → rolling 遇到缺月自然得到 NaN，確保「連續月份」
        g = g.set_index("p").reindex(range(g["p"].min(), g["p"].max() + 1))
        r = g["revenue"].astype(float)
        r = r.where(r > 0)
        yoy1 = r / r.shift(12) - 1
        r3 = r.rolling(3).sum()
        yoy3 = (r3 / r3.shift(12) - 1).clip(upper=YOY_CAP)
        pos = (yoy1 > 0).astype(float).where(yoy1.notna())
        persist6 = pos.rolling(6).sum()
        out.append(pd.DataFrame({
            "stock_id": sid, "p": g.index, "available_date": g["available_date"],
            "rev_yoy3": yoy3, "rev_persist6": persist6, "rev_yoy1": yoy1.clip(upper=YOY_CAP),
        }).dropna(subset=["available_date"]))
    return pd.concat(out, ignore_index=True)


def factor_panel(signal_dates: list[str], ret: pd.DataFrame) -> pd.DataFrame:
    dates_sql = ",".join(f"'{d}'" for d in signal_dates)
    uni = lake.query(f"""
        SELECT date, stock_id, industry FROM {{pit_universe}}
        WHERE eligible AND date IN ({dates_sql})
    """)
    uni["stock_id"] = uni["stock_id"].astype(str)
    uni["date"] = uni["date"].astype(str)

    inc, _ = quarterly_fundamentals()
    out = pit.asof_attach(uni, inc, ["ni_ttm"])
    out = pit.asof_attach(out, revenue_momentum(), ["rev_yoy3", "rev_persist6"])

    # 還原總報酬指數；停牌日為 NaN，不得用來判斷趨勢
    tri = (1 + ret.fillna(0.0)).cumprod().where(ret.notna())
    ma = tri.rolling(TREND_MA, min_periods=TREND_MA).mean()
    trend = (tri > ma).where(tri.notna() & ma.notna())
    pmom = tri.ffill().shift(PMOM_SKIP) / tri.ffill().shift(PMOM_LOOKBACK) - 1

    def at(df: pd.DataFrame, name: str) -> pd.DataFrame:
        s = df.loc[df.index.isin(signal_dates)].stack(future_stack=True).rename(name).reset_index()
        s.columns = ["date", "stock_id", name]
        return s

    for df, name in ((trend, "trend"), (pmom, "pmom")):
        out = out.merge(at(df, name), on=["date", "stock_id"], how="left")
    out["trend"] = out["trend"].astype("boolean")
    out["pmom"] = out["pmom"].replace([np.inf, -np.inf], np.nan)
    return out
