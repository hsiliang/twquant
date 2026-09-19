#!/usr/bin/env python3
"""Phase 1 第 0 步 —— 在花 25 小時回補資料之前，先驗證三件事。

這支程式回答的問題，決定了整個資料層是否成立：

  A. 「逐日全市場查詢」真的可行嗎？（決定 request 數是 1.5 萬還是 500 萬）
  B. FinMind 是否保留已下市股票的歷史報價？（決定倖存者偏差能否消除）
  C. 市值篩選需要的「流通股數」該從哪個資料集拿？（目前尚未確認）

請在你自己的終端機執行（本專案的雲端沙箱無法連線 FinMind）：
    uv run python scripts/verify_finmind.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data.finmind import FinMindClient
from twquant.settings import finmind_token

# 已確定下市的個股（用來驗證資料源是否保留歷史）
DELISTED_CASES = [
    ("2475", "華映", "2019-10-01", "2019-11-30"),      # 2019/11 下市
    ("3009", "奇美電", "2010-01-01", "2010-03-31"),     # 2010 合併入群創
    ("2311", "日月光", "2018-01-01", "2018-04-30"),     # 2018 轉換為 3711 日月光投控
]
PROBE_DATE = "2024-03-15"  # 一般交易日


def hr(t: str) -> None:
    print("\n" + "─" * 66 + f"\n{t}\n" + "─" * 66)


def main() -> int:
    tok = finmind_token()
    print(f"FinMind token: {'已設定（600 req/hr）' if tok else '未設定（300 req/hr，建議先註冊）'}")
    c = FinMindClient()
    verdicts: list[tuple[str, bool, str]] = []

    # ── A. 逐日全市場查詢
    hr("A. 逐日全市場查詢（data_id 留空）")
    for ds in ("TaiwanStockPrice", "TaiwanStockInstitutionalInvestorsBuySell",
               "TaiwanStockMarginPurchaseShortSale"):
        try:
            df = c.get(ds, start_date=PROBE_DATE, end_date=PROBE_DATE)
            n_stock = df["stock_id"].nunique() if "stock_id" in df else 0
            ok = n_stock > 500
            print(f"  {ds:48} {len(df):>7} 列 / {n_stock:>5} 檔  {'OK' if ok else '不足'}")
            if not df.empty:
                print(f"      欄位：{list(df.columns)}")
            verdicts.append((f"A.{ds}", ok, f"{n_stock} 檔"))
        except Exception as e:
            print(f"  {ds:48} 錯誤：{e}")
            verdicts.append((f"A.{ds}", False, str(e)[:80]))

    # ── B. 下市股票歷史保留（最關鍵）
    hr("B. 已下市股票是否保留歷史報價（倖存者偏差）")
    hits = 0
    for sid, nm, s, e in DELISTED_CASES:
        try:
            df = c.get("TaiwanStockPrice", data_id=sid, start_date=s, end_date=e)
            ok = not df.empty
            hits += ok
            tail = f"最後一筆 {df.iloc[-1]['date']} close={df.iloc[-1]['close']}" if ok else "無資料"
            print(f"  {sid} {nm:6} {s}~{e}  {len(df):>4} 列  {tail}")
        except Exception as ex:
            print(f"  {sid} {nm:6} 錯誤：{ex}")
    ok_b = hits >= 2
    verdicts.append(("B.survivorship", ok_b, f"{hits}/{len(DELISTED_CASES)} 檔有歷史"))
    print("\n  結論：" + (
        "資料源保留下市股票 → PIT universe 可直接由報價重建。" if ok_b else
        "資料源可能已清除下市股票 → 必須改用 TWSE 官方逐日檔案，Phase 1 工作量會增加。"))

    # ── C. 輔助資料集欄位探測
    hr("C. 輔助資料集欄位探測")
    probes = [
        ("TaiwanStockInfo", {}),
        ("TaiwanStockDelisting", {}),
        ("TaiwanStockDispositionSecuritiesPeriod", {"start_date": "2024-01-01", "end_date": "2024-12-31"}),
        ("TaiwanStockShareholding", {"data_id": "2330", "start_date": PROBE_DATE, "end_date": PROBE_DATE}),
        ("TaiwanStockPER", {"data_id": "2330", "start_date": PROBE_DATE, "end_date": PROBE_DATE}),
    ]
    for ds, kw in probes:
        try:
            df = c.get(ds, **kw)
            print(f"  {ds:44} {len(df):>6} 列")
            print(f"      欄位：{list(df.columns)}")
            if not df.empty:
                print(f"      範例：{df.iloc[0].to_dict()}")
        except Exception as ex:
            print(f"  {ds:44} 錯誤：{ex}")
    print("\n  → 請確認上列哪個資料集含『流通/發行股數』，市值篩選才能啟用。")

    # ── 總結
    hr("總結")
    for name, ok, detail in verdicts:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    print(f"\n  本次共用掉 {c.limiter.used} 次 request 額度。")
    return 0 if all(v[1] for v in verdicts) else 1


if __name__ == "__main__":
    raise SystemExit(main())
