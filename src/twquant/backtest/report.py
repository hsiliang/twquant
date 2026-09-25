"""兩軌共用：訊號日、大盤濾網、基準、報告產出。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..data import lake
from ..settings import universe_config
from . import engine, metrics

PERIODS = [("2013-01-01", "2017-12-31"), ("2018-01-01", "2022-12-31"), ("2023-01-01", "2099-12-31")]


def taiex() -> pd.DataFrame:
    """加權指數與 200 日均線空頭旗標（index = 交易日）。"""
    tx = lake.read("taiex").sort_values("date")
    tx["date"] = tx["date"].astype(str)
    tx["ma"] = tx["close"].rolling(universe_config()["market_regime_filter"]["ma_window"]).mean()
    tx["bear"] = tx["close"] < tx["ma"]
    return tx.set_index("date")


def month_end_signals(tx: pd.DataFrame, start: str) -> list[str]:
    """每月最後一個交易日。

    資料最新日所在的月份：只有當 TWSE 開休市日曆確認「今天就是本月最後一個交易日」時才算訊號日
    （Phase 5：讓價值軌在月底當天晚上就審查、隔天開盤成交，與回測一致）；
    沒有該年度日曆時沿用保守規則 —— 等下個月出現資料才確認上個月已結束。
    """
    from datetime import date

    from ..data import calendar
    d = pd.Series(tx.index)
    ends = d.groupby(d.str[:7]).max()
    last = d.max()
    closed = calendar.holidays()
    has_cal = any(h[:4] == last[:4] for h in closed)
    month_done = has_cal and last == calendar.last_trading_day_of_month(
        date.fromisoformat(last), closed).isoformat()
    return [x for x in ends if start <= x and (x < last or month_done)]


def monthly_day_signals(tx: pd.DataFrame, start: str, day: int) -> list[str]:
    """每月 `day` 日起的第一個交易日。"""
    d = pd.Series(tx.index)
    d = d[d.str[8:10].astype(int) >= day]
    return [x for x in d.groupby(d.str[:7]).min() if x >= start]


def taiex_total_return(start: str, end: str) -> pd.Series:
    tr = lake.read("taiex_total_return").sort_values("date")
    tr["date"] = tr["date"].astype(str)
    tr = tr.set_index("date")["price"]
    return tr[(tr.index >= start) & (tr.index <= end)]


def _fmt(x):
    return f"{x:.2%}" if isinstance(x, float) and not np.isnan(x) else x


def _md(df: pd.DataFrame, index: bool = False) -> str:
    d = df.copy()
    if "sharpe" in d:
        d["sharpe"] = d["sharpe"].map("{:.2f}".format)
    return d.map(_fmt).to_markdown(index=index)


def summary_table(navs: dict[str, pd.Series], results: dict[str, engine.Result]) -> pd.DataFrame:
    rows = []
    for k, nav in navs.items():
        m = metrics.summarize(nav)
        res = results.get(k)
        rows.append({
            "series": k, "CAGR": m["CAGR"], "vol": m["vol"], "sharpe": m["sharpe"],
            "MDD": m["MDD"], "MDD 區間": f"{m['MDD_peak']} → {m['MDD_trough']}",
            "年週轉": metrics.turnover(res.trades, nav) if res else np.nan,
            "成本/年": (res.costs_total / nav.mean() / m["years"]) if res else np.nan,
        })
    return pd.DataFrame(rows)


def build(title: str, spec: str, main: str, navs: dict[str, pd.Series],
          results: dict[str, engine.Result], industry: pd.Series,
          extra: list[str]) -> list[str]:
    m0 = metrics.summarize(navs[main])
    h = results[main].holdings
    ind_w = h.T.join(industry).groupby("industry").sum().T.mean().sort_values(ascending=False)
    n_hold = h.notna().sum(axis=1)
    return [
        f"# {title}", "",
        f"規格：{spec}；期間 {navs[main].index[0]} ~ {navs[main].index[-1]}", "",
        "## 總覽", "", _md(summary_table(navs, results)), "",
        "## 驗收（Sharpe > 0.8、MDD < 25%）", "",
        f"- Sharpe {m0['sharpe']:.2f} → {'✅' if m0['sharpe'] > 0.8 else '❌'}",
        f"- MDD {m0['MDD']:.2%} → {'✅' if m0['MDD'] > -0.25 else '❌'}", "",
        "## 分期", "", _md(metrics.period_table(navs, PERIODS)), "",
        "## 逐年報酬", "",
        pd.DataFrame({k: metrics.yearly_returns(v) for k, v in navs.items()}).map(_fmt).to_markdown(), "",
        "## 產業曝險（換股後平均權重）", "",
        ind_w.head(10).map("{:.1%}".format).to_frame("平均權重").to_markdown(), "",
        "## 其他", "",
        f"- 平均持股 {n_hold[n_hold > 0].mean():.1f} 檔（有持股的換股期）",
        *extra,
    ]
