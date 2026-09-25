#!/usr/bin/env python3
"""小資金模擬：起始 10 萬、每月第一個交易日轉入 5,000，比較不同配置（含真實的最低手續費）。

    uv run python scripts/small_account.py
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import engine, metrics, runs
from twquant.settings import META_DIR

INITIAL, MONTHLY, START = 100_000, 5_000, "2013-06-03"
WHOLE = "--fractional" not in sys.argv      # 預設：只能買整數股（台股盤中零股最小 1 股）


def month_starts(days: list[str]) -> list[str]:
    s = pd.Series(days)
    return [d for d in s.groupby(s.str[:7]).min() if d > START]


def etf_dca(m, etf: str, capital: float, flows: dict, costs: engine.Costs) -> pd.Series:
    """每月轉入後，於當月第一個交易日開盤全數買入 ETF（訊號＝前一交易日）。"""
    days = list(m.panel["close"].index)
    sig = [days[days.index(d) - 1] for d in [START, *flows]]
    return engine.run(m.panel, sig, lambda d, c: {etf: 1.0}, start=days[days.index(START) - 1],
                      capital=capital, costs=costs, contributions=flows, min_trade_frac=0.0,
                      whole_shares=WHOLE).nav


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    m = runs.load_market()
    days = [d for d in m.panel["close"].index if d >= START]
    flows_all = dict.fromkeys(month_starts(days), float(MONTHLY))
    out, rows = {}, []
    for fee_min in (20.0, 1.0):
        c = engine.Costs.from_config()
        c = engine.Costs(c.fee_rate, c.fee_discount, fee_min, c.tax_rate_sell, c.slippage_bps)
        tag = f"最低手續費 {fee_min:.0f} 元"

        def split(w):
            return INITIAL * w, {d: a * w for d, a in flows_all.items()}

        ci, fi = split(0.5)
        kw = {"costs": c, "whole_shares": WHOLE}
        val, _, _, _ = runs.value_track(m, capital=ci, contributions=fi, **kw)
        mom, _, _ = runs.momentum_track(m, {"x": {}}, capital=ci, contributions=fi, **kw)
        strat = (val["價值軌"].nav + mom["x"].nav).dropna()
        strat = strat[strat.index >= days[0]]
        etf = etf_dca(m, "006208", INITIAL, flows_all, c)
        ci7, fi7 = split(0.7)
        ci3, fi3 = split(0.15)
        core = etf_dca(m, "006208", ci7, fi7, c)
        v3, _, _, _ = runs.value_track(m, capital=ci3, contributions=fi3, **kw)
        m3, _, _ = runs.momentum_track(m, {"x": {}}, capital=ci3, contributions=fi3, **kw)
        cs = (core + v3["價值軌"].nav.reindex(core.index).ffill() + m3["x"].nav.reindex(core.index).ffill()).dropna()
        for name, nav in ((f"A. 全部定期定額 006208（{tag}）", etf),
                          (f"B. 全部用選股策略（{tag}）", strat),
                          (f"C. 70% 006208 ＋ 30% 選股（{tag}）", cs)):
            nav = nav[nav.index >= days[0]]
            fl = {d: a for d, a in flows_all.items() if d in nav.index}
            tw = metrics.time_weighted(nav, fl)
            s = metrics.summarize(tw)
            invested = INITIAL + sum(fl.values())
            rows.append({"配置": name, "投入本金": invested, "期末市值": nav.iloc[-1],
                         "資金加權年化報酬": metrics.xirr(nav, fl, INITIAL),
                         "最大回撤": s["MDD"], "報酬波動": s["vol"], "Sharpe": s["sharpe"]})
            out[name] = nav
    df = pd.DataFrame(rows)
    fmt = df.copy()
    for col in ("投入本金", "期末市值"):
        fmt[col] = fmt[col].map("{:,.0f}".format)
    for col in ("資金加權年化報酬", "最大回撤", "報酬波動"):
        fmt[col] = fmt[col].map("{:.2%}".format)
    fmt["Sharpe"] = fmt["Sharpe"].map("{:.2f}".format)
    md = (f"# 小資金模擬（{START} 起，起始 {INITIAL:,}、每月 {MONTHLY:,}；"
          f"{'只能買整數股' if WHOLE else '允許零點幾股（不實際）'}）\n\n" + fmt.to_markdown(index=False))
    (META_DIR / "small_account.md").write_text(md, encoding="utf-8")
    pd.DataFrame(out).to_csv(META_DIR / "small_account_nav.csv")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
