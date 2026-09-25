#!/usr/bin/env python3
"""Paper Trading（規格：docs/phase5-paper-spec.md）。

    uv run python scripts/paper_trade.py step      # 帳本推進到資料湖最新交易日（首次執行會開帳）
    uv run python scripts/paper_trade.py orders    # 依最新審查結果下單（次一交易日開盤成交）
    uv run python scripts/paper_trade.py status    # 淨值、持股、與大盤比較

每日雲端流程：daily_update → step → monthly_review（有新訊號才跑）→ orders → health → push。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import engine, prices, report
from twquant.data import lake, pit_universe
from twquant.paper.ledger import LEDGER_DIR, Ledger
from twquant.settings import META_DIR, account_config

ACC = account_config()
CAPITAL = float(ACC["initial_capital"])
SLEEVES = dict(ACC["allocation"])
CORE = "核心ETF"
STOCK_SLEEVES = [k for k in SLEEVES if k != CORE]


def costs() -> engine.Costs:
    c = engine.Costs.from_config()
    return engine.Costs(c.fee_rate, c.fee_discount, float(ACC["fee_minimum"]), c.tax_rate_sell, c.slippage_bps)


def cmd_step(led: Ledger) -> int:
    tx = report.taiex()
    if led.state is None:
        start = tx.index[-1]
        led.open(start, CAPITAL, SLEEVES)
        if CORE in led.state.sleeves:
            led.state.sleeves[CORE].standing_target = {ACC["core_etf"]: 1.0}
        led.save()
        print(f"開帳：{start}，資金 NT${CAPITAL:,.0f}（{'、'.join(f'{k} {v:.0%}' for k, v in SLEEVES.items())}），"
              f"每月轉入 NT${ACC['monthly_contribution']:,}")
    last = led.state.last_date or led.state.start_date
    held = sorted({s for sl in led.state.sleeves.values() for s in sl.shares} |
                  {s for sl in led.state.sleeves.values() if sl.pending for s in sl.pending["target"]})
    start = (date.fromisoformat(last) - timedelta(days=45)).isoformat()
    ids = sorted(set(pit_universe.all_stock_ids_ever()) | set(held) | {ACC["core_etf"]})
    p = prices.load_panel(ids, start=start)
    lc = p["close"].ffill()
    days = [d for d in p["close"].index if d > last or (led.state.last_date is None and d >= last)]
    if not days:
        print(f"帳本已是最新（{last}）")
        return 0
    dl = lake.read("delisting")
    delist_date = dict(zip(dl["stock_id"].astype(str), dl["date"].astype(str), strict=False)) if not dl.empty else {}
    idx = list(p["close"].index)
    monthly = float(ACC["monthly_contribution"])
    for d in days:
        i = idx.index(d)
        gone = {s for s, dd in delist_date.items() if dd <= d}
        # 每月第一個交易日轉入（開帳當天不轉入：起始資金已入帳）
        first_of_month = i > 0 and idx[i - 1][:7] != d[:7] and d > led.state.start_date
        flows = {k: monthly * w for k, w in SLEEVES.items()} if first_of_month else None
        navs = led.step(d, p["open"].loc[d], lc.loc[d], lc.loc[idx[i - 1]] if i else None, p["adj"].loc[d], gone,
                        costs=costs(), flows=flows, whole_shares=bool(ACC["whole_shares"]))
        note = f"（轉入 {monthly:,.0f}）" if flows else ""
        parts = "、".join(f"{k} {v:,.0f}" for k, v in navs.items())
        print(f"  {d}{note}：{parts}，合計 {sum(navs.values()):,.0f}")
    return 0


def latest_review(root: Path) -> tuple[Path | None, dict | None]:
    """最新的審查結果：帳本目錄（同步到 R2）優先，其次本機 data/meta。"""
    found = sorted([*(root / "reviews").glob("*/review.json"), *(META_DIR / "reviews").glob("*/review.json")],
                   key=lambda p: p.parent.name)
    if not found:
        return None, None
    return found[-1], json.loads(found[-1].read_text(encoding="utf-8"))


def targets_from_review(rows: list[dict]) -> dict[str, float]:
    """審查通過者沿用 Layer A 權重；遞補者承接被否決者的權重；LLM 失敗（待人工確認）視同通過。"""
    weight = {r["candidate"]["stock_id"]: r["candidate"]["weight"] for r in rows}
    out = {}
    for r in rows:
        if r["status"] not in ("accepted", "error"):
            continue
        sid = r["candidate"]["stock_id"]
        out[sid] = weight[r["replaces"]] if r.get("replaces") else weight[sid]
    return out


def cmd_orders(led: Ledger) -> int:
    if led.state is None:
        print("尚未開帳，請先執行 step")
        return 1
    path, rv = latest_review(led.root)
    if rv is None:
        print("沒有審查報告，不下單")
        return 0
    placed = []
    for sleeve in STOCK_SLEEVES:
        rows = rv.get(sleeve, [])
        if not rows:
            continue
        sig = rows[0]["candidate"]["signal_date"]
        prev = led.state.orders_from.get(sleeve)
        if prev is not None and sig <= prev:
            continue                                    # 已依這個（或更新的）訊號下過單
        target = targets_from_review(rows)
        if led.set_orders(sleeve, sig, target, str(path.parent.name)):
            placed.append(f"{sleeve}（訊號 {sig}）{len(target)} 檔、曝險 {sum(target.values()):.0%}")
    led.save()
    if placed and not (led.root / "reviews" / path.parent.name / "review.json").exists():
        keep = led.root / "reviews" / path.parent.name          # 審查結果隨帳本同步到 R2 以供稽核
        keep.mkdir(parents=True, exist_ok=True)
        shutil.copy(path, keep / "review.json")
    print("下單：" + ("；".join(placed) if placed else "無新訊號"))
    return 0


def cmd_status(led: Ledger) -> int:
    if led.state is None or led.nav().empty:
        print("尚無帳本")
        return 0
    navdf = led.nav()
    last = navdf[navdf["date"] == navdf["date"].max()].set_index("sleeve")
    total = last["nav"].sum()
    invested = last["contributed"].sum() if "contributed" in last else total
    lines = [f"## 模擬帳戶（開帳 {led.state.start_date}，最新 {led.state.last_date}）", "",
             f"**市值 NT${total:,.0f}**｜累計投入 NT${invested:,.0f}｜"
             f"{'賺' if total >= invested else '虧'} NT${abs(total - invested):,.0f}"
             f"（{total / invested - 1:+.1%}）", "",
             "| 帳戶 | 市值 | 投入 | 現金 | 持股 | 等待成交 |", "|---|---|---|---|---|---|"]
    for k, sl in led.state.sleeves.items():
        row = last.loc[k] if k in last.index else None
        pend = f"{len(sl.pending['target'])} 檔" if sl.pending else "—"
        held = ("、".join(f"{s} {q:,.0f} 股" for s, q in sl.shares.items()) if sl.standing_target
                else f"{len(sl.shares)} 檔")
        lines.append(f"| {k} | {row['nav']:,.0f} | {sl.contributed:,.0f} | {sl.cash:,.0f} | {held} | {pend} |"
                     if row is not None else f"| {k} | — | — | — | — | {pend} |")
    md = "\n".join(lines)
    print(md)
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md + "\n\n")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["step", "orders", "status"])
    ap.add_argument("--root", type=Path, default=LEDGER_DIR,
                    help="帳本目錄（本機測試請指定暫存目錄；正式帳本只由雲端排程寫入）")
    a = ap.parse_args()
    led = Ledger(a.root)
    return {"step": cmd_step, "orders": cmd_orders, "status": cmd_status}[a.cmd](led)


if __name__ == "__main__":
    raise SystemExit(main())
