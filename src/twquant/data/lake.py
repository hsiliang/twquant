"""資料湖：Parquet（Hive 分區）+ DuckDB 查詢層。

為什麼不用資料庫伺服器：台股全市場 15 年壓成 Parquet 約 1–3 GB，
DuckDB 可直接查詢，零維運、單檔備份，且 Phase 5 換成 R2 物件儲存時
只要改路徑前綴，查詢邏輯完全不動。

分區策略：<dataset>/year=YYYY/month=MM/data.parquet
月分區在「檔案數量」與「續跑時的重寫成本」之間取得平衡：
15 年 × 12 月 = 180 檔／資料集，續跑只需重寫當月。
"""
from __future__ import annotations

import logging
from pathlib import Path

import duckdb
import pandas as pd

from ..settings import RAW_DIR

log = logging.getLogger(__name__)

# 各資料集的唯一鍵，用於 flush 時去重（續跑或重跑不會產生重複列）
PRIMARY_KEYS: dict[str, list[str]] = {
    "price": ["date", "stock_id"],
    "inst_investors": ["date", "stock_id", "name"],
    "margin": ["date", "stock_id"],
    "shareholding": ["date", "stock_id"],
    "per": ["date", "stock_id"],
    "month_revenue": ["date", "stock_id", "revenue_month"],
    "income_statement": ["date", "stock_id", "type"],
    "balance_sheet": ["date", "stock_id", "type"],
    "cash_flow": ["date", "stock_id", "type"],
    "dividend": ["date", "stock_id"],
    # 一檔多列（大類＋細類、興櫃→上市）；唯一值由 pit_universe.stock_attributes() 決定
    "stock_info": ["stock_id", "type", "industry_category"],
    "stock_info_with_warrant": ["stock_id"],
    "delisting": ["stock_id"],
    "twse_delisted": ["stock_id", "date"],
    "disposition": ["stock_id", "date"],
    "pit_universe": ["date", "stock_id"],
    "dividend_result": ["date", "stock_id"],
    "capital_reduction": ["date", "stock_id"],
    "par_value_change": ["date", "stock_id"],
    "split_price": ["date", "stock_id"],
    "taiex": ["date", "stock_id"],
    "taiex_total_return": ["date", "stock_id"],
    "material_info": ["date", "time", "stock_id", "subject"],     # 每日重大訊息（只有當日快照 → 每日累積）
    "risk_snapshot": ["date", "stock_id", "flag", "detail"],      # 全額交割／處置／質押…每日快照
    "holiday_schedule": ["date"],                                 # TWSE 開休市日曆（每年只給當年 → 累積）
    "news_headlines": ["date", "stock_id", "title"],              # 持股新聞標題（無法回補 → 每日累積，供 H3）
}


def partition_path(name: str, year: int, month: int | None = None) -> Path:
    p = RAW_DIR / name / f"year={year}"
    if month is not None:
        p = p / f"month={month:02d}"
    return p


def write_partition(name: str, df: pd.DataFrame, year: int, month: int | None = None) -> Path:
    """寫入單一分區；若已存在則合併去重後重寫（冪等，可安全重跑）。"""
    if df.empty:
        return partition_path(name, year, month) / "data.parquet"
    d = partition_path(name, year, month)
    d.mkdir(parents=True, exist_ok=True)
    target = d / "data.parquet"
    if target.exists():
        existing = pd.read_parquet(target)
        df = pd.concat([existing, df], ignore_index=True)
    keys = [k for k in PRIMARY_KEYS.get(name, []) if k in df.columns]
    if keys:
        df = df.drop_duplicates(subset=keys, keep="last")
    sort_cols = [c for c in ("date", "stock_id") if c in df.columns]
    if sort_cols:
        df = df.sort_values(sort_cols, kind="stable")
    df.to_parquet(target, index=False, compression="zstd")
    return target


def write_flat(name: str, df: pd.DataFrame) -> Path:
    """不分區的小型資料表（stock_info、delisting 等）。"""
    d = RAW_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    target = d / "data.parquet"
    keys = [k for k in PRIMARY_KEYS.get(name, []) if k in df.columns]
    if keys and not df.empty:
        df = df.drop_duplicates(subset=keys, keep="last")
    df.to_parquet(target, index=False, compression="zstd")
    return target


def upsert_flat(name: str, df: pd.DataFrame) -> int:
    """不分區小表的增量寫入：與既有資料合併、依主鍵去重（新資料優先）。回傳新增的列數。"""
    target = RAW_DIR / name / "data.parquet"
    if target.exists():
        existing = pd.read_parquet(target)
        before = len(existing)
        df = pd.concat([existing, df], ignore_index=True)
    else:
        before = 0
    write_flat(name, df)
    return len(pd.read_parquet(target)) - before


def exists(name: str) -> bool:
    """該資料集是否已有任何 Parquet 檔。"""
    return any((RAW_DIR / name).rglob("*.parquet"))


def glob_for(name: str) -> str:
    base = RAW_DIR / name
    if (base / "data.parquet").exists():
        return str(base / "data.parquet")
    return str(base / "**" / "*.parquet")


# ── 價格清洗 ────────────────────────────────────────────────────────────────
# 實測（3,931,779 列）：close 與 max/min 完全自洽（違規 0 列），但 open 有
# 61,167 列（1.55%）落在 [min, max] 之外，偏離中位數 0.67%、p95 3.87%。
# 2011 年佔 2.37%，逐年下降到 2026 年的 0.21%。
#
# 這不是無害的瑕疵：回測的成交假設是「次一交易日開盤價」，若 open > max，
# 賣單就會以一個當天從未成交過的價格成交，回測憑空賺錢且完全不會報錯。
#
# 修法是把 open 夾回 [min, max] —— 真實開盤價依定義必在此區間內。
# 以 {price_clean} 取代 {price} 即自動套用；所有下游（特徵、回測、成交模擬）
# 都必須走這個入口，否則這個修正會被遺忘。
PRICE_CLEAN_TEMPLATE = """(
    SELECT date, stock_id, Trading_Volume, Trading_money,
           least(greatest(open, "min"), "max") AS open,
           "max", "min", close, spread, Trading_turnover,
           (open > "max" OR open < "min") AS open_repaired
    FROM {src}
)"""


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET enable_progress_bar=false")
    return con


def read(name: str, where: str | None = None, columns: str = "*") -> pd.DataFrame:
    """以 DuckDB 讀取某資料集（自動套用 Hive 分區裁剪）。"""
    path = glob_for(name)
    if not list(Path(RAW_DIR / name).rglob("*.parquet")):
        return pd.DataFrame()
    sql = f"SELECT {columns} FROM read_parquet('{path}', hive_partitioning=true)"
    if where:
        sql += f" WHERE {where}"
    with connect() as con:
        return con.execute(sql).fetchdf()


def query(sql: str) -> pd.DataFrame:
    """執行任意 SQL；用 {price}、{margin} 等佔位符引用資料集。"""
    if "{price_clean}" in sql:
        src = f"read_parquet('{glob_for('price')}', hive_partitioning=true)"
        sql = sql.replace("{price_clean}", PRICE_CLEAN_TEMPLATE.format(src=src))
    for n in set(PRIMARY_KEYS):
        token = "{" + n + "}"
        if token in sql:
            sql = sql.replace(token, f"read_parquet('{glob_for(n)}', hive_partitioning=true)")
    with connect() as con:
        return con.execute(sql).fetchdf()


def dataset_summary() -> pd.DataFrame:
    rows = []
    for d in sorted(RAW_DIR.glob("*")):
        if not d.is_dir():
            continue
        files = list(d.rglob("*.parquet"))
        if not files:
            continue
        size_mb = sum(f.stat().st_size for f in files) / 1e6
        try:
            info = query(
                "SELECT count(*) n, min(date) d0, max(date) d1 "
                f"FROM read_parquet('{glob_for(d.name)}', hive_partitioning=true)"
            )
            n, d0, d1 = int(info.iloc[0]["n"]), info.iloc[0]["d0"], info.iloc[0]["d1"]
        except Exception:
            n, d0, d1 = -1, None, None
        rows.append({"dataset": d.name, "files": len(files), "size_MB": round(size_mb, 1),
                     "rows": n, "start": d0, "end": d1})
    return pd.DataFrame(rows)
