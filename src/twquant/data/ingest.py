"""擷取管線 —— 逐股、兩階段。

【為什麼是逐股】
免費層擋掉了「查某日全市場」（需 Backer NT$459/月）。但實測顯示逐股查詢
可一次帶回整段區間（2330 查 15 年回傳 3,846 列，無筆數上限），所以：

    逐日：3,700 交易日 × 每個資料集
    逐股：  ~1,800 檔   × 每個資料集      ← 少一半以上

付費解鎖的那條路反而更貴。免費層完全夠用。

【為什麼分兩階段】
Stage 1 只抓股價（每檔 1 次），據此剔除「15 年來從未有過像樣成交量」的殭屍股；
Stage 2 只對倖存者抓其餘 8 個資料集。全量硬抓約 30,000 次(55hr)，兩階段約 13,000 次(24hr)。

【倖存者偏差怎麼處理】
宇宙種子 = TaiwanStockInfo（現存）∪ TaiwanStockDelisting（1995–2026 已下市 725 檔）。
逐股路線下宇宙不會自己浮現，種子清單的完整性就是偏差的有無 —— 見 pit_universe.universe_seed()。
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pandas as pd
from tqdm import tqdm

from ..settings import datasets_config, ensure_dirs, today_tw, universe_config
from .checkpoint import Checkpoint
from .finmind import FinMindClient, FinMindQuotaExhausted
from .lake import write_flat, write_partition

log = logging.getLogger(__name__)

CALENDAR_PROXY = "2330"  # 台積電：上市以來無長期停牌，是最可靠的交易日代理


def build_trading_calendar(client: FinMindClient, start: str, end: str) -> list[str]:
    """以單一長期正常交易的個股推導交易日曆（1 個 request）。

    注意：這是「近似」日曆。回補完成後 quality.verify_calendar() 會用
    全市場實際出現的日期做校正。
    """
    df = client.get("TaiwanStockPrice", data_id=CALENDAR_PROXY, start_date=start, end_date=end)
    if df.empty:
        raise RuntimeError("無法取得交易日曆：TaiwanStockPrice 回傳空值（請檢查 token 與網路）")
    return sorted(df["date"].astype(str).unique().tolist())


def ingest_once(client: FinMindClient) -> dict[str, int]:
    """抓取不隨日期變動的小型資料表。"""
    ensure_dirs()
    out: dict[str, int] = {}
    for name, spec in datasets_config()["datasets_once"].items():
        df = client.get(spec["dataset"])
        write_flat(name, df)
        out[name] = len(df)
        log.info("%s: %d 列", name, len(df))
    return out


def ingest_by_stock(
    client: FinMindClient,
    stock_ids: list[str],
    start: str,
    end: str,
    stage: str = "datasets_stage2",
    only: list[str] | None = None,
) -> dict[str, int]:
    """逐股抓取；每檔每個資料集只需 1 次 request（一次帶回整段區間）。"""
    ensure_dirs()
    specs = datasets_config()[stage]
    if only:
        specs = {k: v for k, v in specs.items() if k in only}

    counts: dict[str, int] = {}
    for name, spec in specs.items():
        ckpt = Checkpoint(f"by_stock_{name}")
        pending = [s for s in stock_ids if s not in ckpt]
        log.info("%s：待抓 %d 檔（已完成 %d）", name, len(pending), ckpt.count)
        buffer: list[pd.DataFrame] = []
        rows = 0
        try:
            ds_start = max(start, spec.get("available_from", start))
            for i, sid in enumerate(tqdm(pending, desc=f"ingest {name}", unit="stock")):
                df = client.get(spec["dataset"], data_id=sid, start_date=ds_start, end_date=end)
                if not df.empty:
                    buffer.append(df)
                    rows += len(df)
                ckpt.add(sid)
                if len(buffer) >= 200 or i == len(pending) - 1:
                    _flush_by_stock(name, buffer)
                    buffer = []
                    ckpt.save()
        except (FinMindQuotaExhausted, KeyboardInterrupt) as e:
            log.warning("%s 中斷（%s）—— 重跑即可續跑。", name, type(e).__name__)
        finally:
            if buffer:
                _flush_by_stock(name, buffer)
            ckpt.save()
        counts[name] = rows
    return counts


def _flush_by_stock(name: str, buffer: list[pd.DataFrame]) -> None:
    if not buffer:
        return
    df = pd.concat(buffer, ignore_index=True)
    df["_year"] = df["date"].astype(str).str[:4].astype(int)
    for y, part in df.groupby("_year"):
        write_partition(name, part.drop(columns=["_year"]), int(y))


def daily_increment(
    client: FinMindClient,
    stock_ids: list[str],
    lookback_days: int = 10,
) -> dict[str, int]:
    """每日增量：只抓近 N 日，並清掉 checkpoint 以強制重抓（去重由 write_partition 保證）。

    回看 10 天是因為籌碼面與財報常延遲公布；重抓的成本很低（區間短），
    但漏掉一次補正的成本是特徵悄悄用到錯誤的值。
    """
    end = today_tw()
    start = (end - timedelta(days=lookback_days)).isoformat()
    out: dict[str, int] = {}
    for stage in ("datasets_stage1", "datasets_stage2"):
        for name in datasets_config()[stage]:
            ck = Checkpoint(f"by_stock_{name}")
            for sid in stock_ids:
                ck._done.discard(sid)
            ck.save()
        out.update(ingest_by_stock(client, stock_ids, start, end.isoformat(), stage=stage))
    return out


def default_backfill_range() -> tuple[str, str]:
    cfg = universe_config()["backfill"]
    return cfg["start_date"], today_tw().isoformat()
