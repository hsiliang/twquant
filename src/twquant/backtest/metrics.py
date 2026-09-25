"""績效指標。Sharpe 以日報酬年化、rf = 0（規格 §7）。"""
from __future__ import annotations

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def summarize(nav: pd.Series) -> dict[str, float]:
    nav = nav.dropna()
    r = nav.pct_change().dropna()
    years = len(r) / TRADING_DAYS
    dd = nav / nav.cummax() - 1
    trough = dd.idxmin()
    peak = nav.loc[:trough].idxmax()
    cagr = (nav.iloc[-1] / nav.iloc[0]) ** (1 / years) - 1 if years > 0 else np.nan
    vol = r.std() * np.sqrt(TRADING_DAYS)
    return {
        "CAGR": cagr,
        "vol": vol,
        "sharpe": r.mean() / r.std() * np.sqrt(TRADING_DAYS) if r.std() > 0 else np.nan,
        "MDD": dd.min(),
        "MDD_peak": peak,
        "MDD_trough": trough,
        "calmar": cagr / -dd.min() if dd.min() < 0 else np.nan,
        "years": years,
    }


def yearly_returns(nav: pd.Series) -> pd.Series:
    s = nav.copy()
    s.index = pd.to_datetime(s.index)
    y = s.groupby(s.index.year).last()
    out = y.pct_change().fillna(y.iloc[0] / s.iloc[0] - 1)
    # 起點所在年份若不足 20 個交易日（例如 12/28 起算），不列為一個年度
    n0 = (s.index.year == y.index[0]).sum()
    return out.iloc[1:] if n0 < 20 else out


def period_table(navs: dict[str, pd.Series], periods: list[tuple[str, str]]) -> pd.DataFrame:
    rows = []
    for label, nav in navs.items():
        for a, b in periods:
            seg = nav[(nav.index >= a) & (nav.index <= b)]
            if len(seg) < 20:
                continue
            m = summarize(seg)
            rows.append({"series": label, "period": f"{a[:4]}–{b[:4]}",
                         "CAGR": m["CAGR"], "sharpe": m["sharpe"], "MDD": m["MDD"]})
    return pd.DataFrame(rows)


def turnover(trades: pd.DataFrame, nav: pd.Series) -> float:
    """年化單邊週轉率 = 年均（買 + 賣成交額）/ 2 ÷ 平均淨值。"""
    if trades.empty:
        return 0.0
    t = trades[trades["side"].isin(["buy", "sell"])]
    years = len(nav) / TRADING_DAYS
    return t["notional"].sum() / 2 / nav.mean() / years


def time_weighted(nav: pd.Series, flows: dict[str, float]) -> pd.Series:
    """扣除轉入資金後的「每單位淨值」：衡量投資本身的報酬與回撤，不被新投入的錢灌水。"""
    f = pd.Series(flows).reindex(nav.index).fillna(0.0)
    r = (nav - f) / nav.shift(1) - 1
    return (1 + r.fillna(0.0)).cumprod()


def xirr(nav: pd.Series, flows: dict[str, float], initial: float) -> float:
    """資金加權年化報酬（考慮每筆投入的時間點），用二分法求解。"""
    import datetime as _dt
    t0 = _dt.date.fromisoformat(nav.index[0])
    cfs = [(0.0, -initial)] + [((_dt.date.fromisoformat(d) - t0).days / 365.25, -a)
                               for d, a in flows.items() if d in nav.index and d != nav.index[0]]
    cfs.append(((_dt.date.fromisoformat(nav.index[-1]) - t0).days / 365.25, float(nav.iloc[-1])))
    npv = lambda r: sum(c / (1 + r) ** t for t, c in cfs)  # noqa: E731
    lo, hi = -0.99, 1.0
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if npv(mid) > 0 else (lo, mid)
    return (lo + hi) / 2
