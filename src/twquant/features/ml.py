"""Phase 3 特徵與標籤（規格見 docs/phase3-ml-spec.md §3–4）。

每個訊號日 × 合格股票一列。特徵只用訊號日（含）以前可得的資料；基本面經 features.pit。
標籤 = 訊號日收盤 → 下一個訊號日收盤的還原總報酬（只用於訓練與評估，絕不進入特徵）。
"""
from __future__ import annotations

from itertools import pairwise

import numpy as np
import pandas as pd

from ..data import lake
from . import pit
from .momentum import revenue_momentum
from .value import quarterly_fundamentals

FEATURES = [
    "ep", "dividend_yield", "bp",                              # 價值
    "roe_ttm", "debt_ratio",                                   # 品質
    "rev_yoy3", "rev_persist6", "rev_yoy1",                    # 營收
    "ret_20", "ret_120_skip20", "vol_60", "vol_250",           # 價格
    "trend_gap", "high_gap",
    "log_mcap", "log_turnover",                                # 規模／流動性
    "foreign_chg_20", "inst_net_20", "margin_chg_20",          # 籌碼
]
CHIP_WINDOW = 20


def _at(df: pd.DataFrame, dates: list[str], name: str) -> pd.DataFrame:
    s = df.loc[df.index.isin(dates)].stack(future_stack=True).rename(name).reset_index()
    s.columns = ["date", "stock_id", name]
    return s


def _chips(dates: list[str], cal: pd.Index, ids: list[str]) -> list[pd.DataFrame]:
    """籌碼特徵：以交易日曆往前 20 個交易日比較。"""
    ids_sql = ",".join(f"'{s}'" for s in ids)
    start = cal[0]
    sh = lake.query(f"""
        SELECT date, stock_id, ForeignInvestmentSharesRatio AS fr, NumberOfSharesIssued AS shares
        FROM {{shareholding}} WHERE date >= '{start}' AND stock_id IN ({ids_sql})
    """)
    inst = lake.query(f"""
        SELECT date, stock_id, sum(buy - sell) AS net FROM {{inst_investors}}
        WHERE date >= '{start}' AND stock_id IN ({ids_sql}) GROUP BY 1, 2
    """)
    mg = lake.query(f"""
        SELECT date, stock_id, MarginPurchaseTodayBalance AS bal FROM {{margin}}
        WHERE date >= '{start}' AND stock_id IN ({ids_sql})
    """)
    piv = lambda d, v: (d.assign(date=d["date"].astype(str), stock_id=d["stock_id"].astype(str))  # noqa: E731
                         .pivot_table(index="date", columns="stock_id", values=v, aggfunc="last")
                         .reindex(cal))
    fr, shares = piv(sh, "fr"), piv(sh, "shares").ffill()
    net, bal = piv(inst, "net"), piv(mg, "bal")
    foreign = fr.ffill() - fr.ffill().shift(CHIP_WINDOW)
    inst_net = net.fillna(0).rolling(CHIP_WINDOW, min_periods=CHIP_WINDOW // 2).sum() / shares
    margin = bal.ffill() / bal.ffill().shift(CHIP_WINDOW).replace(0, np.nan) - 1
    return [_at(foreign, dates, "foreign_chg_20"), _at(inst_net, dates, "inst_net_20"),
            _at(margin, dates, "margin_chg_20")]


def feature_panel(signal_dates: list[str], ret: pd.DataFrame) -> pd.DataFrame:
    """原始特徵值（未轉百分位）＋ 標籤欄位 fwd_ret、label_end。"""
    dates_sql = ",".join(f"'{d}'" for d in signal_dates)
    uni = lake.query(f"""
        SELECT date, stock_id, industry, market_cap, turnover_ma20 FROM {{pit_universe}}
        WHERE eligible AND date IN ({dates_sql})
    """)
    uni["stock_id"] = uni["stock_id"].astype(str)
    uni["date"] = uni["date"].astype(str)

    per = lake.query(f"SELECT date, stock_id, PER, dividend_yield, PBR FROM {{per}} "
                     f"WHERE date >= '{min(signal_dates)[:4]}-01-01'")
    per = per.assign(stock_id=per["stock_id"].astype(str), available_date=pd.to_datetime(per["date"]))
    per["per_date"] = per["available_date"]
    out = pit.asof_attach(uni, per[["stock_id", "available_date", "PER", "dividend_yield", "PBR", "per_date"]])
    stale = (pd.to_datetime(out["date"]) - out["per_date"]).dt.days > 5
    out.loc[stale, ["PER", "dividend_yield", "PBR"]] = np.nan
    out["ep"] = (1 / out["PER"]).where(out["PER"] > 0)
    out["bp"] = (1 / out["PBR"]).where(out["PBR"] > 0)

    inc, bs = quarterly_fundamentals()
    out = pit.asof_attach(out, inc, ["ni_ttm"])
    out = pit.asof_attach(out, bs, ["equity", "debt_ratio"])
    out["roe_ttm"] = out["ni_ttm"] / out["equity"]
    out = pit.asof_attach(out, revenue_momentum(), ["rev_yoy3", "rev_persist6", "rev_yoy1"])

    tri = (1 + ret.fillna(0.0)).cumprod().where(ret.notna())
    trf = tri.ffill()
    price = {
        "ret_20": trf / trf.shift(20) - 1,
        "ret_120_skip20": trf.shift(20) / trf.shift(120) - 1,
        "vol_60": ret.rolling(60, min_periods=40).std(),
        "vol_250": ret.rolling(250, min_periods=200).std(),
        "trend_gap": tri / tri.rolling(60, min_periods=60).mean() - 1,
        "high_gap": tri / tri.rolling(252, min_periods=200).max() - 1,
    }
    for name, df in price.items():
        out = out.merge(_at(df.replace([np.inf, -np.inf], np.nan), signal_dates, name),
                        on=["date", "stock_id"], how="left")
    out["log_mcap"] = np.log(out["market_cap"].where(out["market_cap"] > 0))
    out["log_turnover"] = np.log(out["turnover_ma20"].where(out["turnover_ma20"] > 0))

    ids = sorted(out["stock_id"].unique())
    for chip in _chips(signal_dates, ret.index[ret.index >= f"{int(min(signal_dates)[:4]) - 1}-01-01"], ids):
        out = out.merge(chip, on=["date", "stock_id"], how="left")

    # 標籤：t 收盤 → 下一個訊號日收盤（下市者以最後價格計，保留虧損，不剔除）
    nxt = dict(pairwise(signal_dates))
    out["label_end"] = out["date"].map(nxt)
    lvl = _at(trf, signal_dates, "_tri")
    out = out.merge(lvl, on=["date", "stock_id"], how="left")
    end = lvl.rename(columns={"date": "label_end", "_tri": "_tri_end"})
    out = out.merge(end, on=["label_end", "stock_id"], how="left")
    out["fwd_ret"] = out["_tri_end"] / out["_tri"] - 1
    return out.drop(columns=["_tri", "_tri_end", "per_date"])


def rank_features(df: pd.DataFrame) -> pd.DataFrame:
    """每個訊號日內轉百分位（0–1），缺值保留 NaN。"""
    d = df.copy()
    d[FEATURES] = d.groupby("date")[FEATURES].rank(pct=True)
    return d


def decile_label(df: pd.DataFrame) -> pd.Series:
    pct = df.groupby("date")["fwd_ret"].rank(pct=True)
    return np.floor(pct * 10).clip(0, 9)
