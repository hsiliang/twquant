# Phase 3 LightGBM ＋ Walk-Forward —— 規格書

> 2026-09-25 定案。**規格在看到任何 OOS 結果之前凍結**。超參數固定、不在 OOS 上調整。

## 1. 研究依據與預期

| 發現 | 來源 | 影響 |
|---|---|---|
| 樹模型（含梯度提升）在美股橫斷面預測表現最好，收益來自**因子間的非線性交互作用** | [Gu, Kelly & Xiu (2020), RFS](https://academic.oup.com/rfs/article/33/5/2223/5758276) | 用 LightGBM，餵入 Phase 2 已驗證的因子＋籌碼面 |
| **台股的機器學習選股優勢幾乎全在難以交易的小型股**；加上流動性限制後績效崩落，換成梯度提升也一樣 | [Untradable Alpha? Evidence from Taiwan (Chang & Chiu)](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7397641) | **預期提升有限**：本專案宇宙只有市值 > 100 億、日成交 > 5,000 萬的大型股 |
| 標籤跨越未來期間時，一般交叉驗證會洩漏；需 purge（移除標籤重疊）＋ embargo（再隔一段） | [López de Prado, Advances in Financial ML](https://en.wikipedia.org/wiki/Purged_cross-validation) | walk-forward 每折都 purge ＋ embargo |

**事前預期：未必能達到「OOS Sharpe 提升 > 20%」。** 依 README 規則，未達標就回退 Phase 2 規則策略 ——
這是可以接受的結果，重點是誠實檢驗。

## 2. 模型只取代「打分」這一步

投組建構完全沿用 Phase 2 動能軌（同一套風控），差異只在排序依據：

| 步驟 | 規格 |
|---|---|
| 宇宙 | PIT `eligible` ＋ 近四季淨利 > 0（與兩軌相同的底線） |
| 訊號日 | 每月 11 日起第一個交易日（前月營收已公告；季報依 `features.pit` 延遲） |
| 排序 | **LightGBM 預測分數**（取代規則的因子平均） |
| 持股 | 前 20 檔等權、產業上限 30%、前 40 名續抱 |
| 曝險 | min(80%, 12% ÷ σ̂)，空頭（加權指數 < 200MA）再以 40% 為上限 |
| 成交／成本 | 次一交易日開盤、同 Phase 2 |

## 3. 特徵（19 個；每個訊號日在宇宙內轉為百分位，消除不同年代的水準差異）

| 類別 | 特徵 |
|---|---|
| 價值 | 盈餘殖利率（1/PER）、現金殖利率、1/PBR |
| 品質 | ROE（TTM）、負債比 |
| 營收 | 3 個月年增率、6 個月成長持續性、最新單月年增率 |
| 價格 | 20 日報酬、120 日報酬（跳過最近 20 日）、60 日波動、250 日波動、相對 60 日均線、相對 52 週高點 |
| 規模／流動性 | log 市值、log 20 日均成交額 |
| 籌碼 | 外資持股比例 20 日變化、三大法人 20 日淨買超 ÷ 發行股數、融資餘額 20 日變化率 |

全部只用訊號日（含）以前可得的資料；基本面經 `features.pit`。缺值保留為 NaN（LightGBM 原生處理）。
**不放產業別與大盤變數** —— 前者容易過度擬合，後者由規則層（空頭濾網）處理。

## 4. 標籤與模型

| 項目 | 規格 |
|---|---|
| 標籤 | 訊號日 t 收盤 → 下一個訊號日收盤的**還原總報酬**，在當期宇宙內分成 10 組（0–9） |
| 目標函數 | `lambdarank`（每個訊號日為一個 query）—— README 定調「排序，非報酬率回歸」 |
| 超參數（固定） | learning_rate 0.03、num_leaves 15、min_data_in_leaf 100、feature_fraction 0.8、bagging_fraction 0.8（每輪）、lambda_l2 1.0、最多 500 輪 |
| 提前停止 | 以**訓練窗內最後 12 個月**為驗證集（與訓練集之間同樣 purge），耐心 50 輪；只用訓練窗內資料 |
| 隨機性 | 5 個 seed 的預測取平均作為分數；另報告各 seed 單獨的結果以量測不穩定度 |

## 5. Walk-Forward

- **擴張窗、每年 1 月重訓**：訓練 = 從 2013-05 起到測試年前；測試 = 該年 12 個訊號日
- **第一個測試年 2016**（至少 3 年訓練資料，約 30 個訊號日 × 150 檔）；OOS = 2016-01 ~ 資料最新日
- **Purge**：訓練樣本的標籤結束日必須 ≤ 測試期第一個訊號日
- **Embargo**：再多移除測試期前 1 個訊號日的樣本
- 驗證集（提前停止用）與訓練集之間同樣 purge ＋ embargo

## 6. 驗收

| 指標 | 門檻 |
|---|---|
| **OOS Sharpe（2016 起）** | **> 1.2 × Phase 2 基準**（價值 50% ＋ 動能 50% 組合，在**同一段 OOS 期間**的 Sharpe） |
| 最大回撤 | < 25% |
| 穩定度 | 5 個 seed 中至少 4 個也超過基準（避免單一 seed 的運氣） |

**未達標 → 回退 Phase 2 規則策略**（README 規則），並記錄原因。

### 附帶報告（不列入驗收）

- OOS 每年的 Rank IC（預測分數與實際報酬的 Spearman 相關）
- 特徵重要度（gain），各年平均
- **Phase 2 檢討項目**：
  1. 動能軌換股時點敏感度（訊號日改為 12、15 日、月底）
  2. 週轉率來源拆解（新進／剔除 vs 曝險調整）
  3. 2018–2022 兩軌同時失效：分年檢視各因子 IC

## 7. 實作模組

```
src/twquant/features/ml.py        19 個特徵 ＋ 標籤（每訊號日百分位）
src/twquant/model/walkforward.py  折的切分（purge ＋ embargo）、訓練、預測
src/twquant/backtest/runs.py       ml_track：以預測分數排序，其餘沿用動能軌的投組規則
scripts/phase3_ml.py              walk-forward、與 Phase 2 同期比較、IC、特徵重要度、seed 穩定度
scripts/phase3_diagnostics.py     Phase 2 檢討項目（換股時點、週轉來源、分年因子 IC）
tests/test_walkforward.py         purge／embargo 無洩漏、標籤對齊、固定 seed 可重現
```
