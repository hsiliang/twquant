# 接續指令

> 每次回來先看這裡。最後更新：2026-09-25

## 下一步

**2026-09-26 依使用者回饋調整**（使用者是投資新手、授權系統自主決定策略）：
- 模擬帳戶改為**起始 10 萬＋每月 5,000**，配置 **70% 台灣50 ETF（006208，定期定額）＋ 30% 選股（每軌 10 檔）**
  —— 理由見 [docs/small-account.md](docs/small-account.md)；舊的千萬帳本已封存（R2 `ledger/archive/`）
- 外部資源評估與採納決定：[docs/external-sources.md](docs/external-sources.md)
- 研究假說符合條件時**自動採用**（[研究守則](docs/research-protocol.md)），不需使用者核准
- 主動通知：**Email 已設定並測試成功**（2026-09-26）；LINE 可選（[docs/notify-setup.md](docs/notify-setup.md)）
- 新帳本於 9/28（週一）晚間排程開帳，9/29 開盤第一次成交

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
uv run python scripts/monthly_review.py          # 候選審查（需 GEMINI_API_KEY／GROQ_API_KEY；--dry-run 只跑規則）
uv run python scripts/eval_risk_guard.py         # 地雷測試集（換 LLM 模型後必跑）
uv run python scripts/sync_lake.py pull && uv run python scripts/paper_trade.py status   # 看帳本
uv run python scripts/health.py --check          # 健康狀態
uv run python scripts/quarterly_research.py --skip-llm   # 本機試跑每季研究報告（不上傳）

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
| 7 | **Phase 4 敘事層**：確定性風控＋免費 LLM 論點與否決；地雷 recall 100%／誤否決 0% | ✅ 2026-09-26（[結果](docs/phase4-results.md)） |
| 8 | **價值軌審查晚一天**：以 TWSE 開休市日曆在月底當天判斷最後交易日 | ✅ 2026-09-26 |
| 11 | **小資金配置＋主動通知＋自動採用**：10 萬＋每月 5,000、70/30、Email 通知 | ✅ 2026-09-26 |
| 12 | **Phase 5 最終驗收**：連續 20 個排程交易日（預計 2026-10-28） | ⏳ 自動累積中 |
| 13 | **真錢小額試單**（若決定進行）：開零股帳戶、手動照模擬帳本下單、每月比對差距 | 2026-11 起，使用者決定 |
| 10 | **每季研究報告**：凍結後追蹤、帳本 vs 回測、研究假說、LightGBM 重跑、LLM 地雷測試＋事後檢查；只報告不自動套用（[守則](docs/research-protocol.md)） | ✅ 每季 1/5、4/5、7/5、10/5 |
| 9 | **Phase 5 Paper Trading**：帳本（重播＝回測）、健康檢查、成本量測 | 🔄 累積 20 交易日中 |
| 6 | **研究假說**：H1 拿掉低負債、H2 緩衝放寬到 60 —— 已登記於 [研究守則](docs/research-protocol.md)，由每季研究報告以新樣本外檢驗（≥ 24 個月才做結論） | 自動追蹤中 |
| 3 | **每日更新改寫**：TWSE 全市場單日端點，約 30 requests／2 分鐘；對 FinMind 同日資料逐欄比對 0 不一致；季度財報仍用 FinMind 逐股 | ✅ 2026-09-25 |
| 5 | **雲端排程**：GitHub Actions（每日 21:40、每季 3 晚）＋ R2 存資料湖；每日 21:40 GitHub Actions 自動執行，資料湖在 R2；實測整段約 2.5 分鐘（[docs/cloud-setup.md](docs/cloud-setup.md)）。季度 workflow 尚未實跑，首次排程 11/15 | ✅ 2026-09-25 |

## 2026-09-25 發現：股票屬性取決於 API 順序

`stock_info` 一檔多列（大類＋細類、轉板前後），過去以「保留最後一列」去重，
重抓後 125 檔產業別、2 檔市場別改變，回測跟著變。已改為固定規則（`pit_universe.stock_attributes`：
細類產業、最新市場別），並加回歸測試。修正後「組合改善 2018–2022」由 ✅ 變 ❌。

## 已知限制（記錄，不處理）

- 金融業季報 62 天是保守假設，未逐條查證法規；若影響價值軌金融股訊號時效再查。
- FinMind 只保留財報最新版，重編前的舊值不可得 —— 這塊前視偏差無法消除。
