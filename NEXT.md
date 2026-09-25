# 接續指令

> 每次回來先看這裡。最後更新：2026-09-25

## 下一步

Phase 2 兩軌回測完成（2026-09-25）：
- 價值軌 Sharpe 0.85 / MDD −22%（[結果](docs/phase2-value-results.md)）
- 動能軌 Sharpe 1.05 / MDD −22%（[結果](docs/phase2-momentum-results.md)）
- **50/50 組合 Sharpe 1.06 / MDD −21%**（建議作為 Phase 3 比較基準；加權報酬指數為 1.09 / −28.6%）

下一步：待辦 #3 每日更新改寫。

```bash
cd ~/Documents/VS\ code\ project/Claude/Finance
uv run python scripts/backtest_value.py      # 價值軌回測（約 10 秒）
uv run python scripts/backtest_momentum.py   # 動能軌＋歸因＋50/50 組合（約 10 秒）
uv run python scripts/backfill.py --stage 3   # 除權息／減資資料（新增曾合格股票時）
```

環境有問題時先跑：`uv run python scripts/doctor.py`

## 目前狀態

| 項目 | 狀態 |
|---|---|
| 專案骨架 + 合成測試（6 項斷言） | ✅ |
| FinMind client / 資料湖 / PIT Universe / 品質檢查 | ✅ |
| Stage 1 回補（股價 1,730 檔，至 2026-09-18） | ✅ |
| Stage 2 回補（1,259 檔 × 9 資料集，至 2026-09-24） | ✅ 2026-09-25 06:08 |
| PIT Universe 重建（3,846 交易日，合格 28.2%） | ✅ |
| Phase 1 驗收（`check_quality.py` 18 項全 PASS，含收尾後重驗） | ✅ 2026-09-25 |
| 股價補至 2026-09-24（一次性腳本，現存上市 1,088 檔） | ✅ |

抽查：2015-06-30 合格 240 檔，其中 26 檔日後下市（含日月光 2311、矽品 2325）。

## 2026-09-19 事故與修正

額度用盡時 `ingest_by_stock` 只退避約 2 分鐘就跳到下一個資料集，
於是 margin / shareholding / per / month_revenue 在額度恢復前全數空轉（0 檔）。
已改為原地冷卻 10 分鐘重試同一檔（最多 7 次）；仍失敗則整個停下，不跳資料集。
Ctrl-C 現在也會真的停止整個回補。回歸測試：`tests/test_ingest_quota.py`。

## 已定案（完整說明見專案文件「Phase 1 資料層實測發現」）

- 回測統一從 **2013-01-01** 起（資產負債表 2012-12 是硬下限），13.7 年
- 回補起點 2008-07-01 僅為暖機期
- 不付費 FinMind：逐股路線比逐日省一半 request
- 市場別未解析者納入（偏誤朝悲觀走，對低風險策略較安全）
- 所有價格查詢走 `{price_clean}`，不要直接用 `{price}`（open 欄位有 2.06% 越界）

## Phase 1 收尾（2026-09-25 完成）

1. ✅ 市值篩選：`close × NumberOfSharesIssued`（發行股數 ASOF 沿用最近值）。
   合格檔次 1,111,030 → 840,529（−24.3%）；最新交易日 2026-09-24 合格 359 檔。
   市值未知者佔合格檔次 0.53%，依 `unknown_market_cap_policy: flag` 納入。
2. ✅ 已下市股缺產業別：量測發現缺產業別 ⟺ 市場別未解析，同一批 57 檔，**全是上櫃股**
   （TWSE 終止上市清單比對 0 命中），其中 32 檔曾被判為合格。改以 TWSE 清單判定
   已下市股市場別（`src/twquant/data/twse.py`），未解析 1.97% → 0.00%，產業權重問題隨之消失。
3. ✅ 公告延遲：`src/twquant/features/pit.py` 是基本面唯一入口（`pit.load` / `asof_attach`），
   財報 +45 / 年報 +90 / 金融業季報 +62 / 月營收 +10 / 股利用 AnnouncementDate。

## 待辦清單

| # | 項目 | 時機 |
|---|---|---|
| 1 | **Phase 2 中長線價值軌**：規則基準 + 自建回測引擎 | ✅ 2026-09-25（[結果](docs/phase2-value-results.md)） |
| 2 | **Phase 2 短線動能軌**：月營收動能＋趨勢濾網＋波動度控管 | ✅ 2026-09-25（[結果](docs/phase2-momentum-results.md)） |
| 4 | **Phase 3 檢討項目**：週轉率（價值 157%、動能 257%，成本合計約 2.2%/年）、空頭濾網與 20% 現金的實際貢獻、動能軌換股時點敏感度 | Phase 3 |
| 3 | ⏭ **每日更新改寫**：`daily_update.py` 逐股 × 10 資料集 ≈ 每天 12,590 requests（免費額度約 23 小時），不可行。改走 TWSE OpenAPI「全市場單日」端點（每資料集每天 1 request），FinMind 只留給歷史回補 | 回測有結果後 |

## 已知限制（記錄，不處理）

- 金融業季報 62 天是保守假設，未逐條查證法規；若影響價值軌金融股訊號時效再查。
- FinMind 只保留財報最新版，重編前的舊值不可得 —— 這塊前視偏差無法消除。
