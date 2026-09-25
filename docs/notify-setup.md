# 通知設定（Email／LINE）

系統會在「有事」的日子主動通知你：換股、每月定期投入、每週五的週報、系統異常、每季研究報告。
沒事的日子不發，避免打擾。兩種管道可以只設一種，也可以都設。

> LINE 以前的「LINE Notify」已在 2025-03-31 停止服務，現在要用「LINE 官方帳號」來發訊息（免費方案每月約 200 則，
> 本系統每月約 10–15 則，夠用）。

---

## 方案一：Email（Gmail，約 5 分鐘，最簡單）

1. 用你的 Gmail 帳號開啟「兩步驟驗證」：<https://myaccount.google.com/signinoptions/twosv>
2. 建立「應用程式密碼」：<https://myaccount.google.com/apppasswords>
   - 名稱隨便填，例如「台股小助手」→ 按「建立」
   - 畫面會出現一組 **16 個字母的密碼**（只會顯示一次），複製起來
3. 在 VS Code 終端機輸入 `code .env`，在最後加上三行（`=` 兩邊不要空格、不要加引號）：
   ```
   SMTP_USER=你的Gmail帳號@gmail.com
   SMTP_PASSWORD=剛剛那16個字母（空格可以不打）
   NOTIFY_EMAIL_TO=要收通知的信箱（可以跟上面同一個）
   ```
4. 存檔後告訴我，我會幫你測試並設定到雲端。

## 方案二：LINE（約 15 分鐘）

1. 到 **LINE Official Account Manager** 建立一個官方帳號（免費）：<https://manager.line.biz/>
   - 用你的 LINE 帳號登入 → 「建立帳號」→ 名稱例如「我的台股小助手」，其他照預設
2. 在官方帳號的「設定 → Messaging API」按 **啟用 Messaging API**（會要你建立一個 Provider，名稱隨便填）
3. 到 **LINE Developers**：<https://developers.line.biz/console/> → 點剛剛的 Provider → 點這個頻道
   - 「Messaging API」分頁最下面：**Channel access token（long-lived）** 按「Issue」，複製
   - 「Basic settings」分頁最下面：**Your user ID**（U 開頭的一串），複製
   - 「Messaging API」分頁有 QR code：用手機 LINE 掃描，**把這個官方帳號加為好友**（沒加好友收不到）
4. `code .env`，在最後加上兩行：
   ```
   LINE_CHANNEL_ACCESS_TOKEN=剛剛的 token
   LINE_USER_ID=U開頭的那串
   ```
5. 存檔後告訴我，我會幫你測試並設定到雲端。

---

## 通知長什麼樣子（範例）

```
台股小助手｜10/01 每月轉入、換股通知

帳戶市值 NT$105,230
累計投入 NT$105,000，賺 NT$230（+0.2%）

💰 今天轉入 NT$5,000（模擬發薪後定期投入）
🔁 明天（10/02）開盤要換股：
・穩健選股（便宜＋體質好＋波動小）（10 檔，約投入 NT$12,500）
  買進：泰博（4736）、葡萄王（1707）
  賣出：聯陽（3014）

每月 5,000 元定期投入；配置：台灣50 ETF 70%、選股 30%
系統：正常（已自動執行 5 個交易日）

※ 這是模擬帳戶，不是投資建議。
```
