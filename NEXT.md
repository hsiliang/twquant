# 接續指令

> 每次回來先看這裡。最後更新：2026-09-24

## 下一步

```bash
cd ~/Documents/VS\ code\ project/Claude/Finance

# 1) Stage 2 回補 —— 剩 5 個資料集約 5,771 requests，約 10.5 小時
#    （--plan 的 20.6 小時未扣除已完成的 checkpoint）
#    可 Ctrl-C 中斷，重跑本指令即續傳
uv run python scripts/backfill.py --stage 2

# 2) 重建 Point-in-Time Universe
uv run python scripts/build_universe.py

# 3) Phase 1 驗收（error 級檢查須全過）
uv run python scripts/check_quality.py
```

環境有問題時先跑：`uv run python scripts/doctor.py`

## 目前狀態

| 項目 | 狀態 |
|---|---|
| 專案骨架 + 合成測試（6 項斷言） | ✅ |
| FinMind client / 資料湖 / PIT Universe / 品質檢查 | ✅ |
| Stage 1 回補（股價 1,730 檔） | ✅ |
| Stage 2 回補：income / balance / cash_flow / dividend | ✅ 1,259 檔 |
| Stage 2 回補：inst_investors 524/1259、margin / shareholding / per / month_revenue 0 | ⏳ 待續跑 |
| Phase 1 驗收 | ⏳ |

驗收目前卡在兩項，都靠上面的指令解決：
- `prerequisite.datasets` — 尚缺 inst_investors / margin / shareholding（Stage 2）
- `warmup.sufficient` — 需 Stage 1 以延長後的區間跑完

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

## Phase 1 收尾待辦

1. Stage 2 完成後啟用市值篩選：`close × NumberOfSharesIssued`
2. 量測已下市股票缺產業別對 `max_industry_weight` 的影響
3. 特徵層強制套用財報公告日 lag（季報 45 / 年報 90 / 月營收 10 天）
