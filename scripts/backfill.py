#!/usr/bin/env python3
"""15 年歷史回補 —— 逐股、兩階段。可中斷、可續跑（重跑本指令即接續）。

    uv run python scripts/backfill.py --plan        # 只估算，不動用額度
    uv run python scripts/backfill.py --stage 1     # 只抓股價
    uv run python scripts/backfill.py --stage 2     # 抓其餘資料集
    uv run python scripts/backfill.py               # 依序跑完兩階段
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import ingest, pit_universe
from twquant.data.finmind import FinMindClient, FinMindQuotaExhausted
from twquant.data.lake import dataset_summary, exists
from twquant.settings import datasets_config


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--stage", type=int, choices=[1, 2, 3])
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--plan", action="store_true", help="只估算 request 數與時間，不呼叫 API")
    ap.add_argument("--force", action="store_true",
                    help="清除 checkpoint 後重抓（延長回補區間時使用；寫入層會自動去重）")
    a = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    d0, d1 = ingest.default_backfill_range()
    start, end = a.start or d0, a.end or d1
    rph = datasets_config()["api"]["requests_per_hour"]
    c = FinMindClient()

    if a.force:
        from twquant.settings import CHECKPOINT_DIR
        stages = (["datasets_stage1"] if a.stage == 1 else
                  ["datasets_stage2"] if a.stage == 2 else
                  ["datasets_stage3"] if a.stage == 3 else
                  ["datasets_stage1", "datasets_stage2"])
        names = [n for st in stages for n in datasets_config()[st]
                 if not a.only or n in a.only]
        for n in names:
            f = CHECKPOINT_DIR / f"by_stock_{n}.json"
            if f.exists():
                f.unlink()
                print(f"  已清除 checkpoint: {n}")

    # ── 一次性資料表（宇宙種子的來源）
    if not (exists("stock_info") and exists("delisting")):
        print("→ 抓取 stock_info 與 delisting（宇宙種子）…")
        if not a.plan:
            print("  ", ingest.ingest_once(c))

    seed = pit_universe.universe_seed()
    if seed.empty:
        print("種子清單為空，請先讓 ingest_once 成功執行。")
        return 1
    n_listed = int((seed["status"] == "listed").sum())
    n_delisted = int((seed["status"] == "delisted").sum())
    print(f"\n宇宙種子：{len(seed):,} 檔（現存上市 {n_listed:,} + 已下市 {n_delisted:,}）")
    print(f"回補區間：{start} ~ {end}")

    # ── Stage 1：股價
    if a.stage in (None, 1):
        n1 = len(seed)
        print(f"\n【Stage 1】股價：{n1:,} 檔 × 1 資料集 = {n1:,} requests ≈ {n1/rph:.1f} 小時")
        if not a.plan:
            print("  ", ingest.ingest_by_stock(
                c, seed["stock_id"].tolist(), start, end,
                stage="datasets_stage1", only=a.only))

    # ── Stage 2：其餘資料集，只對通過初篩者
    if a.stage in (None, 2):
        if not exists("price"):
            print("\n【Stage 2】尚無股價資料，請先完成 Stage 1。")
            return 1
        ids = pit_universe.prescreen_from_price()
        n_ds = len(a.only) if a.only else len(datasets_config()["datasets_stage2"])
        total = len(ids) * n_ds
        print(f"\n【Stage 2】通過流動性初篩 {len(ids):,} 檔"
              f"（自 {len(seed):,} 檔剔除 {len(seed)-len(ids):,} 檔殭屍股）")
        print(f"  {len(ids):,} 檔 × {n_ds} 資料集 = {total:,} requests ≈ {total/rph:.1f} 小時")
        if not a.plan:
            print("  ", ingest.ingest_by_stock(
                c, ids, start, end, stage="datasets_stage2", only=a.only))

    # ── Stage 3：除權息／減資（回測還原股價用），只對曾經合格的股票
    if a.stage == 3:
        if not exists("pit_universe"):
            print("\n【Stage 3】尚無 pit_universe，請先執行 build_universe.py。")
            return 1
        ids = pit_universe.all_stock_ids_ever()
        n_ds = len(a.only) if a.only else len(datasets_config()["datasets_stage3"])
        n_once = len(datasets_config()["datasets_market_once"])
        total = len(ids) * n_ds + n_once
        print(f"\n【Stage 3】曾經合格 {len(ids):,} 檔 × {n_ds} 資料集 + 全市場 {n_once} 表"
              f" = {total:,} requests ≈ {total/rph:.1f} 小時")
        if not a.plan:
            print("  ", ingest.ingest_market_once(c, start, end))
            print("  ", ingest.ingest_by_stock(
                c, ids, start, end, stage="datasets_stage3", only=a.only))

    if a.plan:
        print("\n（--plan 模式，未呼叫 API）")
        return 0

    print("\n→ 資料湖現況：")
    s = dataset_summary()
    print(s.to_string(index=False) if not s.empty else "  （空）")
    print("\n下一步：uv run python scripts/build_universe.py")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FinMindQuotaExhausted, KeyboardInterrupt) as e:
        print(f"\n已中斷（{type(e).__name__}），進度已存檔。重跑同一指令即續傳。")
        raise SystemExit(130 if isinstance(e, KeyboardInterrupt) else 2) from None
