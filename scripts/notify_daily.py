#!/usr/bin/env python3
"""每日通知（白話、簡短）。只有「有事」才發：換股、每月轉入、週報（每週最後一個交易日）、系統異常。

    uv run python scripts/notify_daily.py            # 依今天的事件發送
    uv run python scripts/notify_daily.py --preview  # 只印出內容，不發送
    uv run python scripts/notify_daily.py --force    # 不管有沒有事件都發（測試通知管道用）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from twquant import notify
from twquant.backtest import report
from twquant.data import calendar, pit_universe
from twquant.paper.ledger import LEDGER_DIR, Ledger
from twquant.settings import account_config, today_tw

SLEEVE_LABEL = {"核心ETF": "台灣50 ETF（每月定期定額）", "價值軌": "穩健選股（便宜＋體質好＋波動小）",
                "動能軌": "成長選股（營收持續成長）"}
FOOTER = "※ 這是模擬帳戶，不是投資建議。"


def money(x: float) -> str:
    return f"NT${x:,.0f}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--root", type=Path, default=LEDGER_DIR, help="帳本目錄（本機測試用）")
    a = ap.parse_args()

    led = Ledger(a.root)
    if led.state is None or led.nav().empty:
        print("尚無帳本，不發通知")
        return 0
    st, navdf = led.state, led.nav()
    today = st.last_date
    names = pit_universe.stock_attributes().set_index("stock_id")["stock_name"].to_dict()
    name = lambda s: f"{names.get(s, s)}（{s}）"  # noqa: E731
    closed = calendar.holidays()
    d = date.fromisoformat(today)
    nxt = calendar.next_trading_day(d, closed)
    week_end = nxt.isocalendar()[1] != d.isocalendar()[1]

    nav = navdf.pivot(index="date", columns="sleeve", values="nav")
    contrib = navdf.pivot(index="date", columns="sleeve", values="contributed") if "contributed" in navdf else None
    total, invested = nav.iloc[-1].sum(), (contrib.iloc[-1].sum() if contrib is not None else nav.iloc[0].sum())
    trades = pd.read_csv(led.root / "trades.csv", dtype={"stock_id": str}) if (led.root / "trades.csv").exists() \
        else pd.DataFrame(columns=["date", "sleeve", "stock_id", "side", "notional", "signal_date"])
    hp = a.root / "health.json"
    health = json.loads(hp.read_text()) if hp.exists() else []
    last_h = health[-1] if health else {}
    # 上次成功執行（＝上次通知）時帳本所在日：之後的成交全部要報，漏跑的日子不會被跳過。
    # 本機預覽（沒有 GITHUB_RUN_ID）時，健康紀錄的最後一筆就是上次雲端執行，只看今天以前的紀錄
    run_id = os.getenv("GITHUB_RUN_ID")
    prior = [r.get("ledger_day") or r["trading_day"] for r in health
             if r.get("ok") and r.get("run_id") != run_id]
    prior = [x for x in prior if run_id or x < today]
    since = max(prior) if prior else None
    already = since is not None and since >= today      # 同一天重跑（例如手動補跑後排程又跑）：不重發
    new_tr = trades[(trades["date"] > since) & (trades["date"] <= today)] if since \
        else trades[trades["date"] == today]

    events, body = [], []
    # ⓪ 這次執行中途失敗（健康檢查沒跑到）：帳本與健康紀錄都是上次的，不能當成今天的消息再發一次
    #   （2026-10-01 事故：重發了 09/30 的換股通知，還標示「系統：正常」）
    run_failed = os.getenv("JOB_STATUS") == "failure"
    failed_body = [f"⚠ 今天的自動更新沒有完成，帳本仍停在 {d:%m/%d}（上面的市值是那天的）。",
                   "・已排定的換股不會遺失：下次更新成功時，會照原訂日期的開盤價補上",
                   "（系統會在下個交易日自動補抓；若連續兩天都這樣，請看 GitHub Actions 的紀錄）", ""]
    # ① 系統異常
    if last_h and not last_h.get("ok", True):
        events.append("⚠ 系統異常")
        body += ["⚠ 系統今天沒有正常完成：", *[f"・{p}" for p in last_h.get("problems", [])],
                 "（系統會在下個交易日自動補抓；若連續兩天都這樣，請看 GitHub Actions 的紀錄）", ""]
    sys_events, sys_body = list(events), list(body)
    # ② 上次通知之後的成交（含每月定期定額）：逐日列出
    for day, g in new_tr.groupby("date", sort=True):
        when_d = "今天" if day == today else f"{date.fromisoformat(day):%m/%d} "
        dep = g[g["side"] == "deposit"]
        if not dep.empty:
            events.append("每月轉入")
            body += [f"💰 {when_d}轉入 {money(dep['notional'].sum())}（模擬發薪後定期投入）"]
        buys, sells = g[g["side"] == "buy"], g[g["side"].isin(["sell", "delist"])]
        if not buys.empty or not sells.empty:
            events.append("今日成交" if day == today else "補報成交")
            body.append(f"✅ {when_d}開盤已成交：")
            for sl, gg in pd.concat([buys, sells]).groupby("sleeve", sort=False):
                b = [name(s) for s in gg[gg["side"] == "buy"]["stock_id"]]
                x = [name(s) for s in gg[gg["side"] != "buy"]["stock_id"]]
                acts = ([f"買 {'、'.join(b)}"] if b else []) + ([f"賣 {'、'.join(x)}"] if x else [])
                body.append(f"・{SLEEVE_LABEL.get(sl, sl)}：{'；'.join(acts)}")
            body.append("")
    if since and set(new_tr["date"]) - {today}:
        body.insert(len(sys_body), f"（{date.fromisoformat(since):%m/%d} 之後有幾天沒有發通知，一併補報）")
    # ③ 今晚新下的單（明天開盤執行）
    pend = {k: v for k, v in st.sleeves.items() if v.pending}
    when = "明天" if (nxt - d).days == 1 else "下個交易日"
    dca = {k: v for k, v in st.sleeves.items()
           if v.standing_target and k in nav and v.cash > 0.01 * nav[k].iloc[-1] and not v.shares}
    for k, v in dca.items():
        events.append("定期定額")
        etf = next(iter(v.standing_target))
        body += [f"🛒 {when}（{nxt:%m/%d}）開盤：{SLEEVE_LABEL.get(k, k)}用約 {money(v.cash)} 買 {name(etf)}", ""]
    if pend:
        events.append("換股通知")
        body.append(f"🔁 {when}（{nxt:%m/%d}）開盤要換股：")
        for sl, v in pend.items():
            tgt = v.pending["target"]
            cur = set(v.shares)
            new = [s for s in tgt if s not in cur]
            out = [s for s in cur if s not in tgt]
            sl_nav = nav[sl].iloc[-1] if sl in nav else 0
            expo = sum(tgt.values())
            body.append(f"・{SLEEVE_LABEL.get(sl, sl)}（{len(tgt)} 檔，約投入 {money(sl_nav * expo)}）")
            if expo < 0.6:
                body.append(f"  （最近股市波動較大，這一軌只投入 {expo:.0%}，其餘先留現金降低風險）")
            if new:
                body.append("  買進：" + "、".join(name(s) for s in new))
            if out:
                body.append("  賣出：" + "、".join(name(s) for s in out))
        rv = sorted([*(a.root / "reviews").glob("*/review.json"),
                     *(ROOT / "data" / "meta" / "reviews").glob("*/review.json")], key=lambda p: p.parent.name)
        if rv:
            veto = [(r["candidate"]["stock_id"], r) for t in json.loads(rv[-1].read_text(encoding="utf-8")).values()
                    for r in t if r["status"] in ("rule_veto", "llm_veto")]
            for sid, r in veto:
                why = r["flags"][0]["rule"] if r["flags"] else (r["review"] or {}).get("veto_category", "")
                body.append(f"  排除：{name(sid)} —— {why}")
        body.append("")
    # ④ 週報
    if week_end:
        events.append("週報")
        wk = nav.sum(axis=1)
        # 上週最後一個交易日的市值為基準（扣除本週轉入，避免把新投入的錢算成獲利）
        week_ago = (d - pd.Timedelta(days=7)).isoformat()
        before = wk[wk.index <= week_ago]
        start = before.index[-1] if len(before) else wk.index[0]
        new_money = trades[(trades["date"] > start) & (trades["side"] == "deposit")]["notional"].sum()
        chg = (wk.iloc[-1] - new_money) / wk.loc[start] - 1
        tr = report.taiex_total_return(start, today)
        mk = tr.iloc[-1] / tr.iloc[0] - 1 if len(tr) > 1 else float("nan")
        body += [f"📅 本週：帳戶 {chg:+.1%}，大盤 {mk:+.1%}" if mk == mk else f"📅 本週：帳戶 {chg:+.1%}"]

    if run_failed:      # ①–④ 都是上次執行的內容，不重發
        events, body = ["⚠ 系統異常"], failed_body
    elif already:       # ②–④ 這一天已經通知過
        events, body = sys_events, sys_body
    events = list(dict.fromkeys(events))
    if not events and not a.force:
        print(f"{today}：沒有需要通知的事件")
        return 0

    streak = sum(1 for r in health if r.get("ok") and r.get("event") == "schedule")
    ok = last_h.get("ok", True) and not run_failed
    gain = total - invested
    lines = [f"帳戶市值 {money(total)}", f"累計投入 {money(invested)}，{'賺' if gain >= 0 else '虧'} {money(abs(gain))}"
             f"（{gain / invested:+.1%}）", ""]
    lines += body
    lines += [f"每月 {account_config()['monthly_contribution']:,} 元定期投入；配置：台灣50 ETF 70%、選股 30%",
              f"系統：{'正常' if ok else '異常'}（已自動執行 {streak} 個交易日）"]
    if os.getenv("GITHUB_RUN_ID"):
        lines.append(f"詳細：{os.getenv('GITHUB_SERVER_URL')}/{os.getenv('GITHUB_REPOSITORY')}/actions/runs/"
                     f"{os.getenv('GITHUB_RUN_ID')}")
    lines += ["", FOOTER]
    subject = f"台股小助手｜{today_tw() if run_failed else d:%m/%d} {'、'.join(events) or '測試'}"
    text = "\n".join(lines)
    print(subject + "\n\n" + text)
    if not a.preview:
        print("\n發送結果：", notify.notify(subject, text) or "未設定通知管道")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
