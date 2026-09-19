# 接續指令

> 每次回來先看這裡。最後更新：2026-09-19

## 下一步

```bash
cd ~/Documents/VS\ code\ project/Claude/Finance

# 1) Stage 2 回補 —— 1,259 檔 × 9 資料集，約 20.6 小時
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
| Stage 1 回補（股價 1,730 檔） | 🔄 2026-09-19 進行中 |
| Stage 2 回補（9 個資料集） | ⏳ 待執行 |
| Phase 1 驗收 | ⏳ |

驗收目前卡在兩項，都靠上面的指令解決：
- `prerequisite.datasets` — 尚缺 inst_investors / margin / shareholding（Stage 2）
- `warmup.sufficient` — 需 Stage 1 以延長後的區間跑完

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
