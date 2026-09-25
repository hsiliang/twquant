"""還原股價 —— 回測報酬必須含股利。

官方還原價 TaiwanStockPriceAdj 需付費，因此自行由「事件前收盤價 ÷ 事件參考價」
算出調整因子 adj。回測引擎不改寫價格，而是在事件日把持股數乘上 adj：

    持股價值（事件後）= 股數 × adj × 參考價 = 股數 × 事件前收盤價

也就是現金股利、股票股利、減資退還的現金都「再投入同一檔股票」，這是總報酬的標準定義。
成交永遠使用當日的原始價格，不會出現「以還原價成交」這種不存在的價格。

日還原報酬 r_t = close_t × adj_t ÷ close_{t−1} − 1（低波動因子用這個算）。
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from ..data import lake

log = logging.getLogger(__name__)

# (資料集, 事件前價格欄, 事件參考價欄)；同一檔同一天有多筆時取第一個來源
EVENT_SOURCES = (
    ("dividend_result", "before_price", "after_price"),
    ("capital_reduction", "ClosingPriceonTheLastTradingDay", "PostReductionReferencePrice"),
    ("par_value_change", "before_close", "after_ref_close"),
    ("split_price", "before_price", "after_price"),
)


def corporate_events() -> pd.DataFrame:
    """所有除權息／減資／面額變更事件 → (stock_id, date, adj)。"""
    frames = []
    for name, before, after in EVENT_SOURCES:
        df = lake.read(name)
        if df.empty or before not in df.columns or after not in df.columns:
            continue
        b = pd.to_numeric(df[before], errors="coerce")
        a = pd.to_numeric(df[after], errors="coerce")
        ok = (b > 0) & (a > 0)
        frames.append(pd.DataFrame({
            "stock_id": df.loc[ok, "stock_id"].astype(str),
            "date": df.loc[ok, "date"].astype(str),
            "adj": (b[ok] / a[ok]).values,
            "source": name,
        }))
    if not frames:
        return pd.DataFrame(columns=["stock_id", "date", "adj", "source"])
    ev = pd.concat(frames, ignore_index=True)
    ev = ev.drop_duplicates(["stock_id", "date"], keep="first")
    # adj == 1 的事件（例如 0 元除息）不影響任何計算
    return ev[~np.isclose(ev["adj"], 1.0)].reset_index(drop=True)


def align_events(events: pd.DataFrame, trading_days: pd.DataFrame) -> pd.DataFrame:
    """把事件日對齊到「該股事件後第一個有交易的日子」。

    減資恢復買賣日、或資料日期落在停牌期間時，事件日不一定是該股的交易日；
    若不對齊，調整因子會被默默丟掉，報酬就錯了。
    trading_days：該股實際有報價的 (stock_id, date)。
    """
    if events.empty:
        return events.assign(trade_date=pd.Series(dtype=str))
    ev = events.assign(_d=pd.to_datetime(events["date"])).sort_values("_d")
    td = trading_days[["stock_id", "date"]].assign(_d=pd.to_datetime(trading_days["date"]))
    td = td.rename(columns={"date": "trade_date"}).sort_values("_d")
    out = pd.merge_asof(ev, td, on="_d", by="stock_id", direction="forward")
    dropped = out["trade_date"].isna().sum()
    if dropped:
        log.info("有 %d 筆事件之後已無報價（多為下市前最後事件），略過", dropped)
    out = out.dropna(subset=["trade_date"])
    # 同一交易日多個事件（例如停牌期間先減資再除息）→ 因子相乘
    return (out.groupby(["stock_id", "trade_date"], as_index=False)["adj"].prod()
               .rename(columns={"trade_date": "date"}))


def load_panel(stock_ids: list[str] | None = None, start: str | None = None) -> dict[str, pd.DataFrame]:
    """回測用的寬表：open / close / adj（index = 交易日，columns = stock_id）。"""
    where = []
    if stock_ids is not None:
        ids = ",".join(f"'{s}'" for s in stock_ids)
        where.append(f"stock_id IN ({ids})")
    if start:
        where.append(f"date >= '{start}'")
    cond = ("WHERE " + " AND ".join(where)) if where else ""
    px = lake.query(f"""
        SELECT date, stock_id, open, close, Trading_Volume
        FROM {{price_clean}} {cond}
    """)
    px["date"] = px["date"].astype(str)
    px["stock_id"] = px["stock_id"].astype(str)
    # 成交量 0 的日子沒有真實成交價，不可作為成交或計值依據
    px = px[(px["Trading_Volume"] > 0) & (px["close"] > 0)]

    ev = align_events(corporate_events(), px)
    px = px.merge(ev, on=["stock_id", "date"], how="left")
    px["adj"] = px["adj"].fillna(1.0)

    wide = {c: px.pivot(index="date", columns="stock_id", values=c).sort_index()
            for c in ("open", "close", "adj")}
    wide["adj"] = wide["adj"].fillna(1.0)
    return wide


def adjusted_returns(close: pd.DataFrame, adj: pd.DataFrame) -> pd.DataFrame:
    """日還原報酬；停牌日為 NaN，復牌日的報酬相對於停牌前最後收盤價。"""
    prev = close.ffill().shift(1)
    return close * adj / prev - 1
