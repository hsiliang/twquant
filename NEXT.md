# 接續指令

> 每次回來先看這裡。最後更新：2026-09-25

## 下一步

Phase 3 完成（2026-09-25）：**LightGBM 未通過 → 正式策略維持 Phase 2 規則策略**（[結果](docs/phase3-results.md)）。
- OOS 2016–2026：LightGBM Sharpe 1.14 vs 規則基準 1.17（門檻 1.41）；OOS Rank IC −0.012，典型過度擬合
- 正式策略：價值軌 50% ＋ 動能軌 50%（全期 Sharpe 1.06 / MDD −21%）
- 動能軌的最大脆弱點：**換股時點**（晚一天 Sharpe 1.02 → 0.93）—— 實盤必須 11 日收盤後產生訊號、12 日開盤成交

下一個 Phase：P4 Agentic Skills ＋ LLM 敘事層（見 README roadmap）。

```bash
cd ~/Documents/VS\ code\ project/Claude/Finance

# 每日／季度更新已由 GitHub Actions 自動執行（見 docs/cloud-setup.md），本機只需取回最新資料：
uv run python scripts/sync_lake.py pull
gh run list --limit 5                          # 看最近幾次雲端執行結果

# 手動執行（雲端排程暫停時才用；不要與雲端同時寫入）
uv run python scripts/daily_update.py

# 每季財報期限隔天：4/1、5/16、8/15、11/15；金融業再於 6/2、9/1、12/1 —— 約 5 小時，可續傳
uv run python scripts/quarterly_update.py

# 回測（各約 10 秒）
uv run python scripts/backtest_value.py
uv run python scripts/backtest_momentum.py
uv run python scripts/phase3_ml.py           # LightGBM walk-forward（約 20 秒；需 brew install libomp）
uv run python scripts/phase3_diagnostics.py

# TWSE 欄位對應若有疑慮（例如 TWSE 改版）：逐欄比對 TWSE 與 FinMind 同日資料
uv run python scripts/verify_twse_daily.py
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
| 4 | **Phase 3**：LightGBM ＋ walk-forward；未通過、回退規則策略；附帶檢討換股時點、週轉來源、2018–22 | ✅ 2026-09-25（[結果](docs/phase3-results.md)） |
| 6 | **研究假說（需新資料驗證，不可直接套用）**：拿掉「低負債」子因子（幾乎每年負 IC）、放寬續抱緩衝降週轉、空頭濾網與 20% 現金的實際貢獻 | 有新資料時 |
| 3 | **每日更新改寫**：TWSE 全市場單日端點，約 30 requests／2 分鐘；對 FinMind 同日資料逐欄比對 0 不一致；季度財報仍用 FinMind 逐股 | ✅ 2026-09-25 |
| 5 | **雲端排程**：GitHub Actions（每日 21:40、每季 3 晚）＋ R2 存資料湖；每日 21:40 GitHub Actions 自動執行，資料湖在 R2；實測整段約 2.5 分鐘（[docs/cloud-setup.md](docs/cloud-setup.md)）。季度 workflow 尚未實跑，首次排程 11/15 | ✅ 2026-09-25 |

## 2026-09-25 發現：股票屬性取決於 API 順序

`stock_info` 一檔多列（大類＋細類、轉板前後），過去以「保留最後一列」去重，
重抓後 125 檔產業別、2 檔市場別改變，回測跟著變。已改為固定規則（`pit_universe.stock_attributes`：
細類產業、最新市場別），並加回歸測試。修正後「組合改善 2018–2022」由 ✅ 變 ❌。

## 已知限制（記錄，不處理）

- 金融業季報 62 天是保守假設，未逐條查證法規；若影響價值軌金融股訊號時效再查。
- FinMind 只保留財報最新版，重編前的舊值不可得 —— 這塊前視偏差無法消除。
