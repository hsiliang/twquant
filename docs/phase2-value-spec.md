# Phase 2 中長線價值軌 —— 規格書

> 2026-09-25 定案。**規格在看到任何回測結果之前凍結**：之後若要改參數，
> 必須在本文件記錄理由，且 Phase 3 的 walk-forward 會重新檢驗，避免事後挑參數（overfitting）。

## 1. 研究依據與設計取捨

| 發現 | 來源 | 對本策略的影響 |
|---|---|---|
| 台股**股價淨值比（B/M）沒有溢酬**，多篇研究一致；E/P 是唯一有效的價值指標 | [Value investing and technical analysis in Taiwan](https://www.sciencedirect.com/science/article/abs/pii/S0927538X13000711)、[Price limits and the value premium in Taiwan](https://ideas.repec.org/a/eee/pacfin/v41y2017icp26-45.html) | **不用 PBR**，價值面改用盈餘殖利率（E/P） |
| 品質因子（Piotroski F-Score、毛利率）在台股有效，F-Score 月超額 0.38%，為亞洲五市場最高 | [Quality investing in Asian stock markets (Ng et al., 2020)](https://ideas.repec.org/a/bla/acctfi/v60y2020i3p3033-3064.html) | 品質面佔 1/3 權重 |
| 品質 = 獲利力、成長、安全、配息的綜合分數，QMJ 1964–2023 Sharpe 0.47 | [Quality Minus Junk (Asness, Frazzini, Pedersen)](http://www.econ.yale.edu/~shiller/behfin/2013_04-10/asness-frazzini-pedersen.pdf)、[Alpha Architect](https://alphaarchitect.com/the-quality-factor-what-exactly-is-it-2/) | 品質用 ROE（獲利）＋負債比（安全）兩個面向 |
| 台股低波動單因子 2018–2026 Sharpe 1.22、MDD −22%，是四因子中風險調整後最好的；純價值（低 PE/PB）在 AI 行情中嚴重落後 | [FinLab 多因子選股](https://finlab.finance/blog/multi-factor-stock-selection-beat-0050) | 加入低波動，佔 1/3，也直接服務「低風險」目標 |
| 高股息＋低波動是台股主流的防禦型指數設計 | [S&P/TWSE 低波高股息指數](https://www.spglobal.com/spdji/en/documents/methodologies/methodology-sp-twse-taiwan-low-volatility-high-dividend.pdf) | 價值面納入現金殖利率 |

**結論：這是「品質價值 + 低波動」的防禦型策略，不是傳統深度價值。**
單純買便宜股在台股缺乏證據，而且 2018 年後長期落後；加入品質可以避開「便宜但爛」的價值陷阱，
加入低波動則直接壓低回撤。

## 2. 選股宇宙（每個換股日）

1. PIT universe `eligible`（上市、市值 > 100 億、20 日均成交額 > 5,000 萬、上市滿 500 交易日）
2. **近四季稅後淨利 > 0**（排除虧損股 —— 虧損股的 E/P 無意義，也是最常見的價值陷阱）
3. 能算出全部三個因子者

## 3. 因子（各自在當期宇宙內轉為百分位 0–1，越高越好）

| 面向 | 權重 | 子因子 | 定義 | 資料 |
|---|---|---|---|---|
| 價值 | 1/3 | 盈餘殖利率 | 1 / PER（PER ≤ 0 已被虧損篩除） | `per`（TWSE 每日公布，本身即時點正確） |
| | | 現金殖利率 | dividend_yield | `per` |
| 品質 | 1/3 | ROE（TTM） | 近四季歸屬母公司淨利 ÷ 最新歸屬母公司權益（2012 前無「歸屬母公司淨利」，以本期淨利代替；金融業權益 = 權益總計 − 非控制權益） | `income_statement`、`balance_sheet`（經 `pit.load` 套公告延遲） |
| | | 低負債比 | −(總負債 ÷ 總資產) | `balance_sheet`；**金融業不計**（銀行高槓桿是業態，不可比），該子因子給中位數 0.5 |
| 低波動 | 1/3 | 250 日波動度 | −(近 250 交易日「還原日報酬」標準差) | 還原股價（§6） |

面向內的子因子等權平均；總分 = 三面向等權平均。
近四季 = 最近 4 個**已公告**的單季，且期末日須連續（跨度 ≤ 370 天），否則視為缺值。

## 4. 投組建構

| 項目 | 規格 | 理由 |
|---|---|---|
| 持股數 | 總分前 **20** 檔 | `universe.yaml` 規定 8–20 檔；取上限以分散個股風險 |
| 權重 | 等權 | 最不依賴估計，對低風險策略最穩健 |
| 產業上限 | 單一產業 ≤ 30%（= 最多 6 檔）；超過則跳過該產業分數較低者，遞補下一名 | `max_industry_weight` |
| 換股緩衝 | 既有持股只要仍在前 **40** 名就續抱 | 降低週轉率 —— 月週轉一次年化成本約 5.4%，緩衝是低風險＝低週轉的關鍵 |
| 現金 | 至少 20%（股票曝險 ≤ 80%） | `min_cash_ratio` |
| 大盤濾網 | 訊號日加權指數 < 200 日均線 → 股票曝險上限 40% | `market_regime_filter` |
| 換股頻率 | 每月一次 | 基本面每季才更新，月頻已足夠；與 FinLab 等實務一致 |

## 5. 回測執行

| 項目 | 規格 |
|---|---|
| 期間 | 2013-01-01 ~ 資料最新日（約 13.7 年；由資料可用性決定，見 `universe.yaml`） |
| 實際首次建倉 | **2013-05 初**：資產負債表最早為 2012-12-31 年報，+90 天 = 2013-03-31 才可用，因此 2013-04 底是第一個能算 ROE 的訊號日。2013-01~04 持有現金 |
| 訊號日 | 每月最後一個交易日收盤後 |
| 成交 | **次一交易日開盤價**（`{price_clean}`，open 已夾回 [min, max]） |
| 成本 | 手續費 0.1425% × 6 折（最低 20 元）、賣出證交稅 0.3%、滑價 30 bps（買賣各一次） |
| 初始資金 | NT$10,000,000；允許零股（整張限制屬 Phase 2 後段的部位配置議題） |
| 下市 | 持有至最後交易日，以最後收盤價轉為現金 |
| 無成交日 | 沿用前一日價格計值，當日不交易 |
| 最小調整 | 續抱股的權重偏離 < 淨值 1% 不調整（新進／剔除一律成交）—— 避免為了等權而每月微調 |
| 基準 | 加權報酬指數（含息，`taiex_total_return`）；另附「宇宙等權」作為第二基準 |

## 6. 還原股價（報酬必須含股利）

原始股價在除息日會下跌；若不還原，高殖利率股的報酬會被系統性低估約 3–5%/年，
恰好讓本策略看起來更差（或讓波動度算錯）。官方還原價 `TaiwanStockPriceAdj` 需付費，
因此自行以參考價計算：事件日的調整因子 = 事件前收盤價 ÷ 事件參考價。

| 事件 | 資料集 |
|---|---|
| 除權息（現金＋股票股利） | `dividend_result`（before_price / after_price） |
| 減資 | `capital_reduction` |
| 面額變更／分割 | `par_value_change`、`split_price` |

日還原報酬 r_t = close_t × adj_t ÷ close_{t−1} − 1（非事件日 adj_t = 1）。
合成資料測試須驗證：除息日的還原報酬 ≈ 當日的真實漲跌，而非 −殖利率。

## 7. 驗收（README Phase 2）

| 指標 | 門檻 |
|---|---|
| Sharpe（日報酬年化，rf = 0） | > 0.8 |
| 最大回撤 | < 25% |
| 可歸因 | 報告須包含：三個單因子各自的回測、逐年報酬 vs 基準、分期（2013–17 / 2018–22 / 2023–）、產業曝險、週轉率與成本拖累 |

未達標時**不調參數去湊**，而是記錄結果與原因，再決定是否修改規格（修改須寫入本文件）。

## 8. 已知限制

- 財報只有最新版（重編前數字不可得），無法消除這部分前視偏差。
- 處置股、全額交割股在回測期間無法排除（免費層無歷史資料）；大型股受影響極小。
- 漲跌停鎖死時實際可能買不到／賣不掉；基準版不模擬，報告中量測發生次數。
- 金融業財報延遲 62 天為保守假設。

## 9. 實作模組

```
src/twquant/backtest/prices.py     還原股價與日報酬
src/twquant/features/value.py      換股日的因子面板（只經由 features.pit 取基本面）
src/twquant/strategy/value.py      篩選、打分、產業上限、緩衝、曝險
src/twquant/backtest/engine.py     逐日模擬：次日開盤成交、成本、下市處理
src/twquant/backtest/metrics.py    Sharpe / MDD / 週轉 / 逐年 / 分期
scripts/backtest_value.py          產出報告（含單因子歸因）
tests/test_backtest_synthetic.py   合成資料：還原報酬、成本、成交時點、無前視
```
