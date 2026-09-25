# 台股低風險智慧投資助理

僅鎖定台股上市（TWSE），雙軌策略（短線動能 / 中長線價值），
以「確定性運算層 + LLM 敘事層」分離的架構建構，部署於零成本雲端。

**接續指令見 [NEXT.md](NEXT.md)。** 策略變更規則見 [研究守則](docs/research-protocol.md)；
模擬帳戶為小資金設定（10 萬＋每月 5,000、70% ETF＋30% 選股，見 [small-account.md](docs/small-account.md)）。

---

## 架構原則

```
Layer A  確定性運算層（無 LLM，100% 可重現）
         資料擷取 → 特徵工程 → 規則過濾 → LightGBM 排序 → 風控約束
         輸出：每日 5~15 檔候選清單 + 量化分數 + 風險標記
              ↓ 僅傳結構化 JSON（2~4 KB）
Layer B  Agentic 敘事層（Gemini/開源模型 + Skills）
         針對候選清單查新聞與財報 → 情緒解析 → 投資論點
         LLM 不做決策，只有「否決權」與「說明義務」
              ↓
Layer C  模擬交易與回饋
         Paper Trading 帳本 → Sharpe / MDD → 月度再訓練
```

## 技術選型

| 層 | 選型 | 月成本 |
|---|---|---|
| 資料源 | 歷史回補：FinMind（免費 600 req/hr）；每日更新：TWSE 全市場端點（約 30 req/日） | $0 |
| 儲存 | Parquet + DuckDB；雲端排程用 Cloudflare R2 同步 | $0 |
| 排程 | GitHub Actions cron（[設定](docs/cloud-setup.md)） | $0 |
| 批次運算 | GitHub Actions（若 TWSE 擋海外 IP 再改 Cloud Run asia-east1） | $0 |
| 模型訓練 | GitHub Actions | $0 |
| 回測 | 自建向量化 cross-sectional | $0 |
| ML | LightGBM（排序／分類，非報酬率回歸） | $0 |
| LLM | 免費層路由：Gemini Flash-Lite → Groq gpt-oss-120b → Gemini 3 Flash（`config/llm.yaml`） | $0 |
| 下單 | 永豐 Shioaji（官方 Agent Skill） | $0 |

## Roadmap

| Phase | 目標 | 驗收標準 | 狀態 |
|---|---|---|---|
| **P1** | 資料底座 | 任取 2015 年某日能還原當日真實可交易清單（含日後下市股） | ✅ 2026-09-25 |
| P2 | 規則基準線（先不上 ML） | 中長線軌 15 年 Sharpe > 0.8、MDD < 25% 且可歸因 | ✅ 價值 0.88 / −22%、動能 1.02 / −22%、50/50 組合 1.06 / −21%（大盤 1.09 / −28.6%） |
| P3 | LightGBM + Walk-Forward | OOS Sharpe 較 P2 提升 > 20%，否則回退規則策略 | ❌ 1.14 vs 1.17 → 已回退規則策略（[結果](docs/phase3-results.md)） |
| P4 | Agentic Skills + LLM | 每檔有論點，risk-guard 能攔下已知地雷股 | ✅ 地雷 recall 100%、誤否決 0%，40/40 檔有論點（[結果](docs/phase4-results.md)） |
| P5 | 雲端上線 | 連續 20 交易日無人工介入，月成本 < US$5 | |

---

## Phase 1 快速開始

### 前置：安裝 uv（第一次才需要）

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```
裝完後開一個新的終端機讓 PATH 生效（VS Code: Ctrl+Shift+`）。
若仍找不到指令，執行 `source $HOME/.local/bin/env`。

> 不想裝 uv 也可以：`python3 -m venv .venv && source .venv/bin/activate && pip install -e .`
> 之後把下列指令的 `uv run python` 換成 `python`，但每開一個新終端機都要先 activate。

> Python 版本由 `.python-version` 釘在 3.14，uv 會自動下載對應版本，
> 確保本機、GitHub Actions 與 Cloud Run 容器三者一致。

### 步驟

```bash
# 1. 安裝依賴
uv sync

# 2. 設定 FinMind token（免費註冊可從 300 提升到 600 req/hr）
#    註冊： https://finmindtrade.com/analysis/#/account/login
cp .env.example .env
code .env        # 用編輯器填入 FINMIND_TOKEN=<你的key>（= 兩邊不要有空格、不要加引號）

#    確認有讀到（不會印出 key 本身）
uv run python -c "from twquant.settings import finmind_token as t; k=t(); print('OK', len(k)) if k else print('讀不到')"

# 3. 【必做】驗證資料源假設 —— 在花 25 小時回補之前先跑這支
uv run python scripts/verify_finmind.py

# 4. 15 年回補（可 Ctrl-C 中斷，重跑即續傳）
uv run python scripts/backfill.py --plan    # 先看預估 request 數與時數
uv run python scripts/backfill.py --stage 1 # 股價（約 3 小時）
uv run python scripts/backfill.py --stage 2 # 其餘 8 個資料集（約 20 小時）

# 5. 重建 Point-in-Time Universe
uv run python scripts/build_universe.py

# 6. Phase 1 驗收
uv run python scripts/check_quality.py
```

## 為什麼這樣設計

**逐股抓取、兩階段回補（策略經實測修正）。**
FinMind 免費層擋掉「查某日全市場」（需 Backer NT$459/月）。但實測顯示逐股查詢
可一次帶回整段區間（2330 查 15 年回傳 3,846 列，無筆數上限），所以逐日需
3,700 次/資料集，逐股只需「股票數」次 —— **付費解鎖的那條路反而更貴**。
Stage 1 只抓股價並剔除殭屍股，Stage 2 只對倖存者抓其餘 8 個資料集：
全量硬抓約 30,000 次(55hr)，兩階段約 13,000 次(24hr)。

**倖存者偏差靠「宇宙種子」消除。**
`TaiwanStockInfo` 只含現存公司，用它回測等於只在活下來的公司上測試策略，
夏普值會虛高 30–50%。逐股路線下宇宙不會自己浮現，因此種子清單 =
`TaiwanStockInfo`（現存）∪ `TaiwanStockDelisting`（1995–2026 已下市 725 檔）。
實測已確認 FinMind 保留下市股票歷史：奇美電(2010)、日月光(2018)、華映(2019) 皆可取得。

**低風險 = 低週轉率，這是數學而非偏好。**
手續費 0.1425%×折扣 + 證交稅 0.3%。月週轉一次 → 年化交易成本約 5.4%。
`config/universe.yaml` 的 `transaction_cost` 必須套進每一次回測。

## 目錄結構

```
config/         universe.yaml（低風險守則）、datasets.yaml（抓取策略）
src/twquant/
  settings.py   設定載入
  data/
    finmind.py      限流 client（滑動視窗 + 指數退避）
    lake.py         Parquet 分區 + DuckDB 查詢層
    checkpoint.py   續跑檢查點
    ingest.py       回補與增量
    pit_universe.py Point-in-Time Universe ★
    quality.py      資料品質檢查（Phase 1 驗收）
scripts/        verify_finmind / backfill / build_universe / check_quality / daily_update
data/           Parquet 資料湖（已 gitignore）
```

## 免責聲明

本專案為個人研究與學習用途。所有回測結果均為歷史模擬，不代表未來績效，
亦不構成任何投資建議。實際交易前請自行評估風險。
