#!/usr/bin/env python3
"""Phase 1 第二輪驗證 —— 針對「逐股查詢」路線。

verify_finmind.py 證實免費層不能做「查某日全市場」（需 Backer NT$459/月起）。
但逐股查詢可以一次帶回整段日期區間，反而更省 request。這支腳本要確認：

  D. 逐股查詢能否一次帶回 15 年？（有沒有單次回傳筆數上限）
  E. 宇宙種子清單夠不夠深？（TaiwanStockDelisting 涵蓋到哪一年）
  F. 華映 2475 真的沒資料，還是我上次的測試區間選錯？
  G. 逐股查詢在各資料集上是否都可用？
  H. 被擋住的處置股／下市清單，TWSE 官方 OpenAPI 能不能補？

    uv run python scripts/verify2.py
"""
from __future__ import annotations

import json
import sys
import urllib.request
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data.finmind import FinMindClient
from twquant.settings import finmind_token, today_tw

START = "2011-01-01"
END = today_tw().isoformat()


def hr(t: str) -> None:
    print("\n" + "─" * 70 + f"\n{t}\n" + "─" * 70)


def main() -> int:
    c = FinMindClient()
    verdicts: list[tuple[str, bool, str]] = []

    # ── 帳號額度
    hr("帳號額度")
    try:
        url = "https://api.finmindtrade.com/api/v4/user_info?token=" + finmind_token()
        info = json.loads(urllib.request.urlopen(url, timeout=30).read())
        print(f"  {info}")
        print(f"  → api_request_limit = {info.get('api_request_limit')}（每小時上限）")
    except Exception as e:
        print(f"  查詢失敗：{e}")

    # ── D. 單次回傳筆數上限
    hr("D. 逐股查詢能否一次帶回 15 年？")
    df = c.get("TaiwanStockPrice", data_id="2330", start_date=START, end_date=END)
    n = len(df)
    expected = 3600  # 15 年 ≈ 3,700 個交易日
    ok_d = n >= expected
    print(f"  2330 {START}~{END}：{n:,} 列")
    if n:
        print(f"  實際區間：{df['date'].min()} ~ {df['date'].max()}")
    print("  → " + ("無筆數上限，一個 request 可帶回整段歷史。" if ok_d
                     else f"疑似有上限（僅 {n} 列），回補需分段切割。"))
    verdicts.append(("D.no_row_cap", ok_d, f"{n:,} 列"))

    # ── E. 宇宙種子深度
    hr("E. 宇宙種子清單（TaiwanStockInfo ∪ TaiwanStockDelisting）")
    info_df = c.get("TaiwanStockInfo")
    del_df = c.get("TaiwanStockDelisting")
    twse = info_df[info_df["type"] == "twse"] if "type" in info_df else info_df
    print(f"  TaiwanStockInfo      {len(info_df):,} 列；其中 twse {len(twse):,} 檔")
    print(f"  TaiwanStockDelisting {len(del_df):,} 列")
    if not del_df.empty:
        yrs = Counter(str(d)[:4] for d in del_df["date"])
        print(f"  下市年份分布：{dict(sorted(yrs.items()))}")
        print(f"  最早下市日：{min(del_df['date'])}   最晚：{max(del_df['date'])}")
        dset = set(del_df["stock_id"].astype(str))
        for sid, nm, yr in (("3009", "奇美電", 2010), ("2311", "日月光", 2018), ("2475", "華映", 2019)):
            print(f"    {sid} {nm}（{yr} 下市）在下市清單中：{'YES' if sid in dset else 'NO  ← 缺口'}")
        earliest = min(str(d)[:4] for d in del_df["date"])
        ok_e = earliest <= "2011"
        print("  → " + ("涵蓋深度足夠，可直接作為宇宙種子。" if ok_e else
                        f"最早僅到 {earliest}，{START[:4]}~{earliest} 之間的下市股票會缺漏"
                        " → 需 TWSE 官方終止上市清單補齊。"))
        verdicts.append(("E.seed_depth", ok_e, f"最早 {earliest}"))
        seed = set(info_df["stock_id"].astype(str)) | dset
        print(f"  種子總數（去重）：{len(seed):,} 檔")

    # ── F. 華映重測（較寬區間）
    hr("F. 華映 2475 重測（2018-01-01 ~ 2019-12-31）")
    d2 = c.get("TaiwanStockPrice", data_id="2475", start_date="2018-01-01", end_date="2019-12-31")
    print(f"  {len(d2)} 列")
    if len(d2):
        print(f"  區間：{d2['date'].min()} ~ {d2['date'].max()}，最後收盤 {d2.iloc[-1]['close']}")
        print("  → 上次 0 列是因為它在下市前已停止買賣，不是資料缺漏。")
    else:
        print("  → 仍然 0 列，需進一步確認。")
    verdicts.append(("F.2475", len(d2) > 0, f"{len(d2)} 列"))

    # ── G. 各資料集逐股可用性
    hr("G. 逐股查詢在各資料集的可用性（以 2330 全區間測）")
    targets = [
        "TaiwanStockInstitutionalInvestorsBuySell",
        "TaiwanStockMarginPurchaseShortSale",
        "TaiwanStockShareholding",
        "TaiwanStockPER",
        "TaiwanStockMonthRevenue",
        "TaiwanStockFinancialStatements",
        "TaiwanStockBalanceSheet",
        "TaiwanStockCashFlowsStatement",
        "TaiwanStockDividend",
        "TaiwanStockHoldingSharesPer",
    ]
    all_ok = True
    for ds in targets:
        try:
            x = c.get(ds, data_id="2330", start_date=START, end_date=END)
            lo = x["date"].min() if len(x) else "-"
            hi = x["date"].max() if len(x) else "-"
            print(f"  {ds:44} {len(x):>7,} 列  {lo} ~ {hi}")
        except Exception as e:
            all_ok = False
            print(f"  {ds:44} 擋住：{str(e)[:90]}")
    verdicts.append(("G.by_stock_all", all_ok, "全部可用" if all_ok else "部分受限"))

    # ── H. TWSE 官方 OpenAPI 補位
    hr("H. TWSE 官方 OpenAPI（免費、免 key）能補哪些被擋的資料")
    endpoints = [
        ("處置有價證券", "https://openapi.twse.com.tw/v1/announcement/punish"),
        ("注意有價證券", "https://openapi.twse.com.tw/v1/announcement/notice"),
        ("終止上市公司", "https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml"),
        ("每日收盤行情(全部)", "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"),
        ("三大法人買賣超日報", "https://openapi.twse.com.tw/v1/fund/T86"),
        ("本益比殖利率淨值比", "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"),
    ]
    import requests  # 自帶 certifi 憑證庫；urllib 在 uv 的 standalone Python 上會 SSL 驗證失敗
    for label, url in endpoints:
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, timeout=30)
            r.raise_for_status()
            data = r.json()
            keys = list(data[0].keys())[:8] if isinstance(data, list) and data else []
            print(f"  [OK]   {label:22} {len(data) if isinstance(data, list) else '?'} 列  欄位：{keys}")
        except Exception as e:
            print(f"  [FAIL] {label:22} {str(e)[:80]}")

    hr("總結")
    for name, ok, detail in verdicts:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    print(f"\n  本次用掉 {c.limiter.used} 次 FinMind 額度。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
