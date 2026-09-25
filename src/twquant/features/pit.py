"""特徵層的時點（Point-in-Time）入口 —— 基本面資料一律經由這裡取用。

問題：財報的 date 是「期末日」，不是「市場知道的那天」。2330 的 2026-06-30 損益表
      要到 8/14 才公告；回測若在 7/1 就用它，等於提前 6 週偷看答案。這種前視偏差
      不會報錯，只會讓回測漂亮得很合理。

解法：每一列基本面資料都附上 available_date（最早可被交易使用的日期），
      與行情合併時只准 available_date <= 交易日。規則集中在 config/datasets.yaml：

      資料集             date 的意義              available_date
      財報三表           期末日                   +45 天（Q4 +90；金融保險業 +62）
      月營收             營收月份的次月 1 日       +10 天
      股利               除權息相關日             AnnouncementDate（公告日）

      available_date 若落在非交易日，asof 合併會自然延到下一個交易日。

⚠ 已知限制：FinMind 只保留「最新版」數字，財報重編（restatement）後的舊值不可得。
  這一塊前視偏差無法消除，只能記錄。
"""
from __future__ import annotations

import pandas as pd

from ..data import lake
from ..settings import datasets_config

FUNDAMENTALS = ("income_statement", "balance_sheet", "cash_flow", "month_revenue", "dividend")
FINANCIAL_INDUSTRIES = ("金融保險", "金融保險業", "金融業")  # stock_info 實際用「金融保險」


class LookaheadError(AssertionError):
    """合併結果中出現 available_date > 交易日 —— 用到了當時還不知道的資料。"""


def _financial_ids() -> set[str]:
    info = lake.read("stock_info")
    if info.empty or "industry_category" not in info.columns:
        return set()
    fin = info["industry_category"].astype(str).isin(FINANCIAL_INDUSTRIES)
    return set(info.loc[fin, "stock_id"].astype(str))


def with_available_date(name: str, df: pd.DataFrame,
                        financial_ids: set[str] | None = None) -> pd.DataFrame:
    """為基本面資料附上 available_date；未設定規則的資料集直接拒絕，不默默放行。"""
    if name not in FUNDAMENTALS:
        raise ValueError(f"{name} 沒有公告延遲規則；只接受 {FUNDAMENTALS}")
    spec = datasets_config()["datasets_stage2"][name]
    out = df.copy()
    period = pd.to_datetime(out["date"])

    if col := spec.get("announce_date_column"):
        ann = pd.to_datetime(out[col].replace("", pd.NA), errors="coerce")
        out["available_date"] = ann.fillna(period) + pd.Timedelta(days=spec["announce_lag_days"])
        return out

    lag = pd.Series(spec["announce_lag_days"], index=out.index)
    if "annual_announce_lag_days" in spec:
        is_annual = (period.dt.month == 12) & (period.dt.day == 31)
        lag = lag.mask(is_annual, spec["annual_announce_lag_days"])
    if "financial_announce_lag_days" in spec:
        fin_ids = _financial_ids() if financial_ids is None else financial_ids
        is_fin = out["stock_id"].astype(str).isin(fin_ids)
        # 金融業取 max(原 lag, 62)：季報放寬到 62 天，年報維持 90 天
        lag = lag.mask(is_fin, lag.clip(lower=spec["financial_announce_lag_days"]))
    out["available_date"] = period + pd.to_timedelta(lag, unit="D")
    return out


def load(name: str, where: str | None = None, columns: str = "*") -> pd.DataFrame:
    """讀取基本面資料並附上 available_date。特徵工程只准走這個入口。"""
    df = lake.read(name, where=where, columns=columns)
    if df.empty:
        return df
    return with_available_date(name, df)


def asof_attach(panel: pd.DataFrame, feats: pd.DataFrame,
                value_cols: list[str] | None = None, suffix: str = "") -> pd.DataFrame:
    """把特徵以「交易日當下已公告的最新一筆」合併到行情面板。

    panel：至少含 stock_id, date（交易日）
    feats：至少含 stock_id, available_date 與特徵欄位（一檔一個 available_date 一列）
    """
    if "available_date" not in feats.columns:
        raise LookaheadError("feats 缺 available_date —— 請經由 pit.load() 或 with_available_date() 取得")
    value_cols = value_cols or [c for c in feats.columns
                                if c not in ("stock_id", "date", "available_date", "year")]
    left = panel.assign(_d=pd.to_datetime(panel["date"]),
                        stock_id=panel["stock_id"].astype(str))
    right = feats[["stock_id", "available_date", *value_cols]].assign(
        stock_id=feats["stock_id"].astype(str))
    right = right.rename(columns={c: c + suffix for c in value_cols})
    right = right.rename(columns={"available_date": "_avail"})
    out = pd.merge_asof(
        left.sort_values("_d"), right.sort_values("_avail"),
        left_on="_d", right_on="_avail", by="stock_id", direction="backward",
    )
    assert_no_lookahead(out, date_col="_d", avail_col="_avail")
    return out.drop(columns=["_d", "_avail"]).sort_values(["stock_id", "date"]).reset_index(drop=True)


def assert_no_lookahead(df: pd.DataFrame, date_col: str = "date",
                        avail_col: str = "available_date") -> None:
    bad = df[avail_col].notna() & (pd.to_datetime(df[avail_col]) > pd.to_datetime(df[date_col]))
    if bad.any():
        raise LookaheadError(f"{int(bad.sum())} 列用到交易日當時尚未公告的資料")
