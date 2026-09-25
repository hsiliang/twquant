"""不需連線 FinMind 的端到端驗證。

核心斷言：一檔在 2016 年下市的股票，
  - 在下市前的每一個交易日都必須出現在 PIT universe 中
  - 在下市之後必須消失
若這條斷言失敗，代表倖存者偏差機制壞了，所有回測結果都不可信。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import lake, pit_universe, quality

DELISTED = "9999"   # 2016-06-30 下市
SURVIVOR = "2330"
SMALL = "8888"      # 成交量太低，應被流動性條件排除
TINYCAP = "7777"    # 成交額夠，但市值 < 100 億，應被市值條件排除
OTC_DELISTED = "6666"  # 已下市上櫃股（不在 TWSE 終止上市清單）→ 應被市場別條件排除


def _make_price(days: pd.DatetimeIndex) -> pd.DataFrame:
    rng = np.random.default_rng(42)
    rows = []
    for sid, turnover, last_day in (
        (SURVIVOR, 2.0e10, None),
        (DELISTED, 8.0e8, "2016-06-30"),
        (SMALL, 1.0e6, None),
        (TINYCAP, 8.0e8, None),
        (OTC_DELISTED, 8.0e8, "2016-09-30"),
    ):
        px = 100.0
        for d in days:
            ds = d.strftime("%Y-%m-%d")
            if last_day and ds > last_day:
                continue
            px *= 1 + rng.normal(0, 0.012)
            px = max(px, 1.0)
            rows.append({
                "date": ds, "stock_id": sid,
                "Trading_Volume": int(turnover / px), "Trading_money": float(turnover),
                "open": px, "max": px * 1.005, "min": px * 0.995, "close": px,
                "spread": 0.0, "Trading_turnover": 1000,
            })
    return pd.DataFrame(rows)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="twquant_test_"))
    lake.RAW_DIR = tmp          # 隔離：不污染真實資料湖
    quality.lake.RAW_DIR = tmp
    pit_universe.lake.RAW_DIR = tmp

    days = pd.bdate_range("2014-01-01", "2017-12-31")
    price = _make_price(days)
    price["_y"] = price["date"].str[:4].astype(int)
    price["_m"] = price["date"].str[5:7].astype(int)
    for (y, m), part in price.groupby(["_y", "_m"]):
        lake.write_partition("price", part.drop(columns=["_y", "_m"]), int(y), int(m))

    lake.write_flat("stock_info", pd.DataFrame([
        # 注意：DELISTED 刻意不在此表中 ——
        # 模擬真實世界「下市後就從 TaiwanStockInfo 查不到」的情況
        {"stock_id": SMALL, "stock_name": "小型股", "type": "twse", "industry_category": "其他", "date": "2024-01-01"},
        # 注意：DELISTED 刻意不在此表中 —— 模擬真實世界「下市後就查不到」的情況
    ]))
    lake.write_flat("delisting", pd.DataFrame([
        {"stock_id": DELISTED, "stock_name": "已下市公司", "date": "2016-06-30", "type": "twse"},
        {"stock_id": OTC_DELISTED, "stock_name": "已下櫃公司", "date": "2016-09-30"},
    ]))
    lake.write_flat("twse_delisted", pd.DataFrame([
        {"stock_id": DELISTED, "stock_name": "已下市公司", "date": "2016-06-30"},
    ]))

    # 發行股數：SURVIVOR 10 億股（市值約 1,000 億）、TINYCAP 1,000 萬股（約 10 億）。
    # DELISTED 刻意沒有 —— 市值未知時依 flag 政策應保留，否則會剔除已下市股、重新引入倖存者偏差。
    # 每月只給一筆，順便驗證 ASOF join 會把發行股數沿用到之後的交易日。
    sh = price[price["stock_id"].isin([SURVIVOR, TINYCAP])].groupby(["stock_id", "_y", "_m"]).head(1)
    sh = sh[["date", "stock_id"]].assign(
        NumberOfSharesIssued=lambda d: d["stock_id"].map({SURVIVOR: 1e9, TINYCAP: 1e7}))
    sh["_y"] = sh["date"].str[:4].astype(int)
    for y, part in sh.groupby("_y"):
        lake.write_partition("shareholding", part.drop(columns=["_y"]), int(y))

    uni = pit_universe.build()
    fails: list[str] = []

    # ── 斷言 1：下市股票在下市前確實存在於宇宙中
    before = uni[(uni["stock_id"] == DELISTED) & (uni["date"] < "2016-06-30")]
    if len(before) < 400:
        fails.append(f"下市股票在下市前僅出現 {len(before)} 個交易日（預期 >400）")

    # ── 斷言 2：下市之後必須消失
    after = uni[(uni["stock_id"] == DELISTED) & (uni["date"] > "2016-06-30")]
    if len(after) != 0:
        fails.append(f"下市股票在下市後仍出現 {len(after)} 次")

    # ── 斷言 3：下市股票在累積足夠歷史後應通過合格檢核（成交額 8 億 > 門檻 5,000 萬）
    elig = before[before["eligible"]]
    if len(elig) < 100:
        fails.append(f"下市股票合格天數僅 {len(elig)}，流動性條件可能誤殺")
    if not elig.empty and int(elig["trading_days_listed"].min()) < 500:
        fails.append(
            "合格標的中出現上市未滿 500 交易日者，min_trading_days 未生效"
        )

    # ── 斷言 4：低流動性股票應被排除
    small = uni[(uni["stock_id"] == SMALL) & uni["eligible"]]
    if len(small) != 0:
        fails.append(f"低流動性股票未被排除（{len(small)} 天合格）")

    # ── 斷言 5：上市未滿 500 天者應被排除（2014 上半年）
    early = uni[(uni["stock_id"] == SURVIVOR) & (uni["trading_days_listed"] < 500) & uni["eligible"]]
    if len(early) != 0:
        fails.append(f"上市天數條件未生效（{len(early)} 天）")

    # ── 斷言 6：倖存者偏差檢查應判定通過
    sc = next(c for c in quality.check_survivorship() if c.name == "survivorship.delisted_present")
    if not sc.passed:
        fails.append(f"survivorship 檢查未通過：{sc.detail}")

    # ── 斷言 7：市值不足者應被排除，且排除原因記錄為 market_cap
    tiny = uni[uni["stock_id"] == TINYCAP]
    if tiny["eligible"].any():
        fails.append(f"市值不足的股票未被排除（{int(tiny['eligible'].sum())} 天合格）")
    if not tiny["fail_reasons"].str.contains("market_cap").any():
        fails.append("市值不足的股票未記錄 market_cap 排除原因")

    # ── 斷言 8：ASOF 沿用發行股數；已下市且市值未知者依 flag 政策保留
    surv = uni[(uni["stock_id"] == SURVIVOR) & (uni["trading_days_listed"] >= 500)]
    if not surv["market_cap_known"].all():
        fails.append("SURVIVOR 有交易日取不到市值，ASOF join 未沿用發行股數")
    if before["market_cap_known"].any():
        fails.append("DELISTED 不應有市值（測試資料設計錯誤）")

    # ── 斷言 9：已下市股市場別由 TWSE 終止上市清單判定
    if not (before["market"] == "twse").all():
        fails.append("在 TWSE 終止上市清單上的下市股未判為 twse")
    otc = uni[uni["stock_id"] == OTC_DELISTED]
    if not (otc["market"] == "tpex").all() or otc["eligible"].any():
        fails.append(f"已下市上櫃股未判為 tpex 或未被排除（合格 {int(otc['eligible'].sum())} 天）")

    n_days = uni["date"].nunique()
    print(f"宇宙規模：{len(uni):,} 檔次 / {n_days} 交易日")
    print(
        f"{DELISTED} 下市前 {len(before)} 天"
        f"（合格 {len(elig)}）、下市後 {len(after)} 天"
    )
    print(f"{SMALL} 合格 {len(small)} 天（預期 0）")
    print("  " + str(sc))
    print()
    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print("全部 9 項斷言通過 —— PIT universe 與倖存者偏差機制正常運作。")
    return 0


def test_synthetic_pipeline():
    """pytest 入口：CI 與 VS Code 測試面板都能直接跑。"""
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
