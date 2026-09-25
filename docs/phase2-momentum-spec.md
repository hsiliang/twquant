# Phase 2 短線動能軌 —— 規格書

> 2026-09-25 定案。**規格在看到任何回測結果之前凍結**（同價值軌的紀律）。
> 回測引擎、成本、還原股價、PIT universe 與價值軌完全共用。

## 1. 研究依據與設計取捨

| 發現 | 來源 | 對本策略的影響 |
|---|---|---|
| **台股傳統價格動能不存在**，多篇研究一致記錄為全球例外 | [Market dynamics and momentum in Taiwan](https://www.sciencedirect.com/science/article/abs/pii/S0927538X16300397)、[Does the momentum gap explain momentum in Taiwan?](https://www.sciencedirect.com/science/article/abs/pii/S0927538X22000270) | **價格報酬不作為選股分數**，只作為趨勢濾網 |
| 52 週高點動能在台股也沒有溢酬 | [The 52-week high strategy in international markets](https://www.sciencedirect.com/science/article/abs/pii/S0261560610001099)、[52-week high and momentum in Taiwan](https://www.researchgate.net/publication/283534599_The_52-week_high_and_momentum_in_the_Taiwan_stock_market_AnchOring_or_recency_biases) | 不採用 |
| **月營收動能有效**：以年增率衡量，股價會逐步反映月營收資訊；**成長越持續，報酬越高**且長期不反轉 | [Market reaction to monthly revenue momentum (Hung, Lu, Yang, 2025)](https://www.researchgate.net/publication/392897683_Market_reaction_to_monthly_revenue_momentum_Market_reaction_to_monthly_revenue_momentumW_Hung_et_al) | **選股分數 = 營收年增率 + 營收成長持續性** |
| 「持續贏家」策略在台股中期有顯著報酬 | [Revisiting the momentum effect in Taiwan: The role of persistency](https://www.sciencedirect.com/science/article/abs/pii/S0927538X23000094) | 支持「持續性」子因子 |
| 動能策略會週期性崩盤；以已實現波動度縮放曝險幾乎消除崩盤、Sharpe 近乎翻倍 | [Momentum has its moments (Barroso & Santa-Clara, 2015)](https://www.sciencedirect.com/science/article/abs/pii/S0304405X14002566) | **波動度目標曝險** |
| 台股營收動能單因子 2018–2026 年化 20%、Sharpe 0.92、MDD −38% | [FinLab 多因子選股](https://finlab.finance/blog/multi-factor-stock-selection-beat-0050) | 回撤過深 → 必須搭配曝險控制才符合低風險 |

**結論：這是「月營收動能 + 價格趨勢確認 + 波動度控管」，不是傳統價格動能。**
台股獨有的強制月營收揭露是全球少見的資訊優勢；價格只用來避開「營收好但股價還在跌」的標的。

## 2. 選股宇宙（每個換股日）

1. PIT universe `eligible`（同價值軌）
2. 近四季稅後淨利 > 0（排除虧損股 —— 低風險專案的底線，避開營收衝高但仍在燒錢的公司）
3. **趨勢濾網**：還原收盤價 > 其 60 日均線
4. 能算出全部子因子者

## 3. 因子（當期宇宙內轉百分位，等權平均）

| 子因子 | 定義 | 資料 |
|---|---|---|
| 營收年增率（3 個月） | 最近 3 個已公告月份營收合計 ÷ 去年同 3 個月合計 − 1 | `month_revenue`（經 `pit.load`，date + 10 天） |
| 營收成長持續性 | 最近 6 個已公告月份中，單月年增率 > 0 的月數（0–6） | 同上 |

- 「已公告」= available_date ≤ 訊號日；月份須連續（缺月則該子因子視為缺值）。
- 年增率上限截在 +200%（避免基期極低的異常值主導；百分位排序本身已大致免疫，此為雙保險）。

## 4. 投組建構

| 項目 | 規格 | 理由 |
|---|---|---|
| 持股數 | 前 20 檔、等權 | 同價值軌 |
| 產業上限 | 30% | 同價值軌；動能容易集中在同一族群，上限更重要 |
| 換股緩衝 | 既有持股仍在前 40 名且仍通過趨勢濾網即續抱 | 降週轉 |
| 曝險 | min(80%, 12% ÷ σ̂)，σ̂ = 目標持股等權組合過去 60 日已實現年化波動 | Barroso & Santa-Clara；12% 目標約為價值軌實際波動（9%）的 1.3 倍 |
| 大盤濾網 | 加權指數 < 200 日均線 → 曝險再以 40% 為上限 | 同價值軌 |
| 換股頻率 | 每月一次，**訊號日 = 每月 11 日起第一個交易日**（前月營收公告期限為 10 日） | 配合資訊發布時點；次一交易日開盤成交 |

## 5. 回測執行

完全沿用價值軌 §5–§6（次日開盤成交、手續費 6 折＋證交稅＋滑價 30 bps、下市轉現金、還原股價）。
期間 2013-01-01 起；營收資料 2011-01 起，年增率與 6 個月持續性在 2012 年中即可計算，不受資產負債表限制。

## 6. 驗收

| 指標 | 門檻 |
|---|---|
| Sharpe（日報酬年化，rf = 0） | > 0.8（同價值軌） |
| 最大回撤 | < 25%（同價值軌） |
| 組合檢驗 | 價值軌＋動能軌各 50% 的組合，**2018–2022 的 Sharpe 是否高於價值軌單獨的 0.55** |
| 可歸因 | 單因子（營收年增、持續性）、有無趨勢濾網、有無波動度控管、純價格動能（120 日報酬、跳過最近 20 日；作為「台股價格動能無效」的對照組） |

未達標時照實記錄，不調參數去湊。

## 7. 已知限制

- 月營收若事後更正，FinMind 只保留最新值（同財報）。
- 月營收公告期限是 10 日，但多數公司更早公布；以 10 日為準是保守假設（晚進場），會少賺提前公布的反應。
- 50/50 組合以兩軌的日報酬平均計算（等於每日再平衡），實務上每月再平衡即可，差異很小。

## 8. 實作模組

```
src/twquant/features/momentum.py    營收動能、趨勢、價格動能（對照組）
src/twquant/strategy/momentum.py    篩選、打分、緩衝、波動度曝險
src/twquant/backtest/report.py      兩軌共用的報告產出（從 backtest_value.py 抽出）
scripts/backtest_momentum.py        動能軌回測＋歸因＋50/50 組合
```
