# 雲端排程設定

本機不一定每天開機，因此每日／季度更新改由 **GitHub Actions** 定時執行，資料湖放在 **Cloudflare R2**。

```
GitHub Actions（排程＋運算，私人 repo 每月 2,000 分鐘免費）
   每日 21:40  ─ pull 資料湖 ─ daily_update.py ─ 品質檢查通過才 push
   每季 3 晚   ─ pull 資料湖 ─ quarterly_update.py（330 分鐘上限，隔晚續傳）─ push
        ↕  只傳變動的檔案（MD5 比對）
Cloudflare R2（資料湖 ~350 MB，免費額度 10 GB、下載流量不收費）
```

## 為什麼是 GitHub Actions ＋ R2，而不是 README 原規劃的 Cloudflare Cron ＋ Cloud Run

| | GitHub Actions ＋ R2 | Cloudflare Cron ＋ Cloud Run ＋ R2 |
|---|---|---|
| 要設定的服務 | 2 個 | 3 個（另需 GCP 帳號與容器映像） |
| 排程 | 內建 cron | Cron Trigger → 呼叫 Cloud Run Job |
| 成本 | $0（每日約 5 分鐘 × 22 天 ≈ 110 分鐘/月） | $0 |
| 機器位置 | 美國 | 可選 asia-east1（台灣） |

唯一的風險是 **TWSE 可能擋海外 IP**。**2026-09-25 實測：GitHub 美國機器對 www.twse.com.tw 與
openapi.twse.com.tw 皆回傳 HTTP 200 與正常資料**（run 36139527755）。每日 workflow 第一步仍保留連線檢查，
若日後被擋會明確報錯；屆時再把同一套腳本搬到 Cloud Run asia-east1（腳本不需修改，只換觸發方式）。

## 一次性設定

### 1. Cloudflare R2（約 5 分鐘）

1. 登入 <https://dash.cloudflare.com> → 左側 **R2 Object Storage**
   （首次使用需綁定付款方式；10 GB 以內不收費）
2. **Create bucket**：名稱例如 `twquant-lake`，位置選 Automatic
3. **Manage R2 API Tokens** → **Create API token**
   - 權限：**Object Read & Write**
   - 範圍：只限剛建立的 bucket
4. 記下四個值：**Account ID**、**Access Key ID**、**Secret Access Key**、bucket 名稱
5. 填入本機 `.env`（`R2_ACCOUNT_ID`、`R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY`、`R2_BUCKET`）

### 2. 首次上傳資料湖（本機，約數分鐘）

```bash
uv run python scripts/sync_lake.py push --dry-run   # 確認會傳哪些檔
uv run python scripts/sync_lake.py push
```

### 3. GitHub repo 與 secrets

私人 repo 已建立：<https://github.com/hsiliang/twquant>（2026-09-25）。

```bash
# 把 .env 裡的五個值設成 GitHub secrets（不會印出內容）
gh secret set -f .env
```

`gh secret set -f .env` 會把 `.env` 中所有有值的變數設為 secrets；
需要的是 `FINMIND_TOKEN`、`R2_ACCOUNT_ID`、`R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY`、`R2_BUCKET`。

### 4. 手動觸發一次確認

```bash
gh workflow run daily-update.yml
gh run watch
```

## 資料湖在雲端怎麼搬

每次執行：還原 GitHub Actions 快取（上次的資料湖）→ 從 R2 只下載變動檔 → 更新 → 上傳變動檔 → 存新快取。
- 首次（無快取）平行下載 363 MB；逐檔循序下載曾實測要 33 分鐘，已改為 16 路平行。
- 快取每次約 363 MB，repo 上限 10 GB，舊快取由 GitHub 自動淘汰。**R2 才是正本**，快取只是加速。

## 日常

- **失敗通知**：GitHub 預設會寄信給 repo 擁有者（Settings → Notifications → Actions）。
- **漏跑**：每次執行都回看 7 天，某天失敗隔天會自動補齊；更久的缺口可手動指定起始日：
  `gh workflow run daily-update.yml -f start=2026-10-01`
- **本機分析**：`uv run python scripts/sync_lake.py pull` 取回雲端最新資料湖。
- **不要本機與雲端同時寫入**：push 以檔案為單位覆蓋，兩邊同時改同一個分區會互相蓋掉。
  本機只讀（pull 後跑回測）即可；需要本機寫入時先暫停排程（`gh workflow disable daily-update.yml`）。
