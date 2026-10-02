#!/usr/bin/env python3
"""每日健康檢查與成本量測（docs/phase5-paper-spec.md §4–5）。

    uv run python scripts/health.py            # 雲端：記錄本次執行並檢查
    uv run python scripts/health.py --check    # 本機：只看目前狀態，不寫紀錄

失敗條件（exit 1 → GitHub 寄信）：資料不新鮮、帳本沒推進到最新交易日。
「連續自動執行交易日數」只計排程觸發（schedule）且成功的交易日；手動觸發不計入 —— Phase 5 驗收需 ≥ 20。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant import storage
from twquant.data import calendar, daily
from twquant.paper.ledger import LEDGER_DIR, Ledger
from twquant.settings import META_DIR, TZ_TAIPEI

HEALTH = LEDGER_DIR / "health.json"
FREE = {"actions_minutes": 2000, "r2_gb": 10.0}
PRICE = {"actions_per_min": 0.008, "r2_per_gb": 0.015}     # 超出免費額度後的單價（US$）
TARGET_STREAK = 20


def expected_trading_day(now: datetime, closed: set[str]) -> date:
    """21:00 前 TWSE 當日資料可能還沒齊，以前一個交易日為準。"""
    asof = now.date() if now.hour >= 21 else now.date() - timedelta(days=1)
    return calendar.latest_trading_day(asof, closed)


def actions_minutes(month_start: str) -> float | None:
    repo, token = os.getenv("GITHUB_REPOSITORY"), os.getenv("GH_TOKEN")
    if not (repo and token):
        return None
    total, page = 0.0, 1
    while True:
        r = requests.get(f"https://api.github.com/repos/{repo}/actions/runs", timeout=30,
                         headers={"Authorization": f"Bearer {token}"},
                         params={"created": f">={month_start}", "per_page": 100, "page": page})
        if r.status_code != 200:
            return None
        runs = r.json().get("workflow_runs", [])
        for x in runs:
            if x.get("run_started_at") and x.get("updated_at"):
                a = datetime.fromisoformat(x["run_started_at"].replace("Z", "+00:00"))
                b = datetime.fromisoformat(x["updated_at"].replace("Z", "+00:00"))
                total += max((b - a).total_seconds(), 0) / 60
        if len(runs) < 100:
            return total
        page += 1


def r2_gb() -> float | None:
    try:
        s3, bucket, _ = storage._client()
        n = 0
        for pg in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=storage.PREFIX):
            n += sum(o["Size"] for o in pg.get("Contents", []))
        return n / 1e9
    except Exception:
        return None


def llm_calls(month: str) -> int:
    n = 0
    for p in (META_DIR / "reviews").glob(f"{month}-*/review.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        n += sum(1 for rows in d.values() for r in rows if r.get("review"))
    return n


def streak(records: list[dict], upto: date, closed: set[str]) -> int:
    ok_days = {r["trading_day"] for r in records if r["ok"] and r["event"] == "schedule"}
    n, d = 0, upto
    while d.isoformat() in ok_days:
        n += 1
        d = calendar.latest_trading_day(d - timedelta(days=1), closed)
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只檢查，不寫入健康紀錄")
    a = ap.parse_args()
    now = datetime.now(TZ_TAIPEI)
    closed = calendar.holidays()
    exp = expected_trading_day(now, closed)
    price_last = daily.last_date("price")
    led = Ledger()
    ledger_last = led.state.last_date if led.state else None

    problems = []
    if price_last is None or price_last < exp:
        problems.append(f"資料不新鮮：資料湖最新 {price_last}，應為 {exp}")
    if ledger_last is None or ledger_last < (price_last.isoformat() if price_last else ""):
        problems.append(f"帳本未推進：帳本最新 {ledger_last}，資料 {price_last}")
    ok = not problems

    records = json.loads(HEALTH.read_text()) if HEALTH.exists() else []
    event = os.getenv("GITHUB_EVENT_NAME", "local")
    if not a.check and event != "local":
        records = [r for r in records if not (r["trading_day"] == exp.isoformat() and r["event"] == event)]
        records.append({"trading_day": exp.isoformat(), "run_at": now.isoformat(timespec="seconds"),
                        "event": event, "run_id": os.getenv("GITHUB_RUN_ID"), "ok": ok, "problems": problems,
                        "ledger_day": ledger_last})    # 通知據此判斷「上次報到哪一天」
        HEALTH.parent.mkdir(parents=True, exist_ok=True)
        HEALTH.write_text(json.dumps(records[-400:], ensure_ascii=False, indent=1))
    n = streak(records, exp, closed)

    month = now.strftime("%Y-%m")
    mins, gb, calls = actions_minutes(f"{month}-01"), r2_gb(), llm_calls(month)
    cost = 0.0
    if mins is not None:
        cost += max(mins - FREE["actions_minutes"], 0) * PRICE["actions_per_min"]
    if gb is not None:
        cost += max(gb - FREE["r2_gb"], 0) * PRICE["r2_per_gb"]
    fmt = lambda v, f: "無法量測" if v is None else f.format(v)  # noqa: E731
    md = "\n".join([
        f"## 健康檢查（{now:%Y-%m-%d %H:%M}，應有資料至 {exp}）", "",
        f"- 狀態：{'✅ 正常' if ok else '❌ ' + '；'.join(problems)}",
        f"- 資料湖最新交易日 {price_last}；帳本最新 {ledger_last}",
        f"- **連續自動執行交易日：{n} / {TARGET_STREAK}**（只計排程觸發）",
        f"- 本月成本估計 **US${cost:.2f}**（目標 < US$5）："
        f"Actions {fmt(mins, '{:.0f}')} / {FREE['actions_minutes']} 分鐘、"
        f"R2 {fmt(gb, '{:.2f}')} / {FREE['r2_gb']:.0f} GB、LLM {calls} 次（免費層）",
    ])
    print(md)
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md + "\n\n")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
