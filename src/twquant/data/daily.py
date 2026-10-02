"""每日／季度更新流程。

每日（TWSE 全市場端點，約 30 requests、2–3 分鐘，不佔 FinMind 額度）：
  price、taiex、taiex_total_return、per、shareholding、inst_investors、margin
  → 從資料湖最新日往前 LOOKBACK_DAYS 天重抓：實測 TWSE 會在當晚之後修正三大法人數字
    （2026-09-24 有 0.4% 列在 FinMind 21:08 抓取後被修正），重抓成本很低。
  dividend_result、capital_reduction（區間查詢，各 1 request，回看 EVENT_LOOKBACK_DAYS）
  month_revenue（OpenAPI 最新月份，1 request；每日重抓可補齊晚申報者）
  stock_info、delisting、par_value_change、split_price（FinMind 全市場表，4 requests）
  twse_delisted（TWSE 終止上市清單，1 request）
  material_info、risk_snapshot（重大訊息與風險清單，TWSE 只給當日快照 → 每日累積；約 9 requests）

季度（FinMind 逐股，財報只有逐股端點）：
  income_statement、balance_sheet、cash_flow、dividend，只抓近 QUARTERLY_LOOKBACK_DAYS 天。
  在財報公告期限後執行：3/31（年報）、5/15、8/14、11/14；金融業 +62 天（6/1、8/31、11/30）。
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

import pandas as pd

from ..settings import datasets_config, ensure_dirs
from . import lake, twse
from . import twse_daily as td
from .finmind import FinMindClient

log = logging.getLogger(__name__)

LOOKBACK_DAYS = 7
EVENT_LOOKBACK_DAYS = 45
QUARTERLY_LOOKBACK_DAYS = 400
QUARTERLY_DATASETS = ("income_statement", "balance_sheet", "cash_flow", "dividend")
COMMON_STOCK = r"[1-9]\d{3}"   # 與 pit_universe.universe_seed 相同：只留普通股
KEEP_ETFS = ("0050", "006208")  # 小資金核心部位的 ETF（config/account.yaml）也要每日更新


def _common(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty or "stock_id" not in df:
        return df
    sid = df["stock_id"].astype(str)
    return df[sid.str.fullmatch(COMMON_STOCK) | sid.isin(KEEP_ETFS)]


def _write_by_year(name: str, frames: list[pd.DataFrame]) -> int:
    frames = [f for f in frames if not f.empty]
    if not frames:
        return 0
    df = pd.concat(frames, ignore_index=True)
    df["_y"] = df["date"].astype(str).str[:4].astype(int)
    for y, part in df.groupby("_y"):
        lake.write_partition(name, part.drop(columns="_y"), int(y))
    return len(df)


def last_date(name: str) -> date | None:
    if not lake.exists(name):
        return None
    d = lake.query(f"SELECT max(date) AS d FROM {{{name}}}").iloc[0]["d"]
    return date.fromisoformat(str(d)[:10]) if d is not None else None


def update_daily(end: date, start: date | None = None, c: td.TwseClient | None = None) -> dict[str, int]:
    """抓 [start, end] 每個交易日的全市場資料；start 預設 = 資料湖股價最新日 − LOOKBACK_DAYS。"""
    ensure_dirs()
    c = c or td.TwseClient()
    if start is None:
        last = last_date("price")
        start = (last - timedelta(days=LOOKBACK_DAYS)) if last else end - timedelta(days=LOOKBACK_DAYS)
    buf: dict[str, list[pd.DataFrame]] = {k: [] for k in ("price", "taiex", "taiex_total_return", *td.DAILY)}
    # 回看區間內資料湖已有的日子：重抓只為了拿到 TWSE 事後修正，失敗就保留舊資料（2026-10-01 MI_QFIIS 事故）
    have = {name: last_date(name) for name in td.DAILY}
    days = 0
    d = start
    while d <= end:
        if d.weekday() < 5:
            pi = td.price_and_index(c, d)
            if pi is not None:          # None = 休市
                days += 1
                buf["price"].append(_common(pi["price"]))
                buf["taiex"].append(pi["taiex"])
                buf["taiex_total_return"].append(pi["taiex_total_return"])
                for name, fn in td.DAILY.items():
                    try:
                        df = fn(c, d)
                    except RuntimeError as e:
                        if have[name] is None or d > have[name]:
                            raise
                        log.warning("%s %s 重抓失敗，保留資料湖既有資料（%s）", name, d, e)
                        continue
                    if df.empty:
                        log.warning("%s %s 尚未公布（下次執行會補抓）", name, d)
                    buf[name].append(_common(df))
                log.info("%s 完成", d)
        d += timedelta(days=1)

    out = {"trading_days": days}
    for name in ("price", *td.DAILY):
        out[name] = _write_by_year(name, buf[name])
    for name in ("taiex", "taiex_total_return"):
        frames = [f for f in buf[name] if not f.empty]
        out[name] = lake.upsert_flat(name, pd.concat(frames, ignore_index=True)) if frames else 0

    ev_start = start - timedelta(days=EVENT_LOOKBACK_DAYS)
    out["dividend_result"] = _write_by_year("dividend_result", [_common(td.dividend_result(c, ev_start, end))])
    out["capital_reduction"] = _write_by_year("capital_reduction",
                                              [_common(td.capital_reduction(c, ev_start, end))])
    out["month_revenue"] = _write_by_year("month_revenue", [_common(td.month_revenue(c))])

    # Phase 5：開休市日曆（判斷月底最後交易日）
    from . import calendar
    out["holiday_schedule"] = calendar.update(c)

    # Phase 4 風控：TWSE 只提供當下快照，沒有歷史 → 每天存下來
    from ..agent import sources
    out["material_info"] = _write_by_year("material_info", [_common(sources.material_info(c))])
    out["risk_snapshot"] = _write_by_year("risk_snapshot", [_common(sources.risk_snapshot(c, end))])
    return out


def ensure_etf_history(client: FinMindClient, end: date) -> dict[str, int]:
    """核心 ETF 的完整歷史（股價＋除息）：資料湖缺早年資料時才向 FinMind 補抓（每檔 2 requests）。

    每日 TWSE 更新只帶當天；ETF 不在逐股回補的宇宙種子內，因此由這裡自我修復。
    """
    out: dict[str, int] = {}
    for sid in KEEP_ETFS:
        # 以加權指數的交易日為準，檢查這檔 ETF 從 2013 起「每個交易日」都有資料（缺任何一段都補抓）
        gap = lake.query(f"""
            SELECT count(*) AS n FROM {{taiex}} t
            LEFT JOIN (SELECT date FROM {{price}} WHERE stock_id = '{sid}') p USING (date)
            WHERE t.date >= '2013-01-01' AND p.date IS NULL
        """).iloc[0]["n"]
        if gap <= 10:              # 容許少數停牌日（例如 0050 於 2025-06 分割停止交易 5 天）
            continue
        for name, ds in (("price", "TaiwanStockPrice"), ("dividend_result", "TaiwanStockDividendResult")):
            df = client.get(ds, data_id=sid, start_date="2011-01-01", end_date=end.isoformat())
            out[f"{sid}_{name}"] = _write_by_year(name, [df])
    return out


def update_reference(client: FinMindClient, end: date) -> dict[str, int]:
    """宇宙種子與全市場事件表（FinMind 4 requests ＋ TWSE 1 request）＋ 核心 ETF 歷史自我修復。"""
    out: dict[str, int] = ensure_etf_history(client, end)
    for name, spec in datasets_config()["datasets_once"].items():
        df = client.get(spec["dataset"])
        if df.empty:
            raise RuntimeError(f"{name} 回傳空值，保留舊檔")
        lake.write_flat(name, df)
        out[name] = len(df)
    for name in ("par_value_change", "split_price"):
        spec = datasets_config()["datasets_market_once"][name]
        df = client.get(spec["dataset"], start_date="2011-01-01", end_date=end.isoformat())
        lake.write_flat(name, df)
        out[name] = len(df)
    out["twse_delisted"] = twse.ingest_delisted()
    return out


def update_quarterly(client: FinMindClient, ids: list[str], end: date) -> dict[str, int]:
    """財報類逐股重抓近 400 天（寫入層自動去重）。

    checkpoint 以「當月」命名（例如 quarterly_202611_income_statement）：
    同一個月內中斷後重跑會續傳；下個季度自然是新的 checkpoint，不需手動清除。
    """
    from .ingest import ingest_by_stock
    start = (end - timedelta(days=QUARTERLY_LOOKBACK_DAYS)).isoformat()
    return ingest_by_stock(client, ids, start, end.isoformat(), stage="datasets_stage2",
                           only=list(QUARTERLY_DATASETS), ckpt_prefix=f"quarterly_{end:%Y%m}_")
