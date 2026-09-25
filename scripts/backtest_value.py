#!/usr/bin/env python3
"""Phase 2 中長線價值軌回測（規格：docs/phase2-value-spec.md）。

    uv run python scripts/backtest_value.py

輸出：data/meta/backtest_value/ 下的 report.md、nav.csv、holdings.csv、trades.csv
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import engine, metrics, prices
from twquant.data import lake, pit_universe
from twquant.features import value as fv
from twquant.settings import META_DIR, universe_config
from twquant.strategy import value as strat

OUT = META_DIR / "backtest_value"
PERIODS = [("2013-01-01", "2017-12-31"), ("2018-01-01", "2022-12-31"), ("2023-01-01", "2099-12-31")]


def month_end_signals(start: str) -> tuple[list[str], pd.DataFrame]:
    tx = lake.read("taiex").sort_values("date")
    tx["date"] = tx["date"].astype(str)
    tx["ma200"] = tx["close"].rolling(universe_config()["market_regime_filter"]["ma_window"]).mean()
    tx["bear"] = tx["close"] < tx["ma200"]
    ym = tx["date"].str[:7]
    ends = tx.groupby(ym)["date"].max()
    # 資料最新日所在的月份尚未結束，其「月底」只是最新一天，不當訊號日
    last = tx["date"].max()
    sig = [d for d in ends if start <= d < last]
    return sig, tx.set_index("date")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ucfg = universe_config()
    bt_start = ucfg["backfill"]["backtest_start"]
    OUT.mkdir(parents=True, exist_ok=True)

    ids = pit_universe.all_stock_ids_ever()
    print(f"載入 {len(ids)} 檔曾經合格股票的價格…")
    panel = prices.load_panel(ids, start="2011-06-01")
    ret = prices.adjusted_returns(panel["close"], panel["adj"])
    n_events = int((panel["adj"] != 1.0).sum().sum())

    # 還原品質：還原後仍超過 ±11% 的日報酬（台股漲跌幅 10%）→ 可能是漏掉的事件
    jumps = (ret.abs() > 0.11).stack()
    jumps = jumps[jumps]
    print(f"公司事件 {n_events:,} 筆；還原後仍 >±11% 的日報酬 {len(jumps):,} 筆")

    # 第一個訊號日 = 回測起點前最後一個交易日，讓 2013 第一個交易日就建倉
    prev_month = (pd.Timestamp(bt_start) - pd.offsets.MonthBegin(1)).strftime("%Y-%m-%d")
    sig, tx = month_end_signals(prev_month)
    print(f"換股訊號 {len(sig)} 次：{sig[0]} ~ {sig[-1]}")

    fp = fv.factor_panel(sig, ret)
    screened = {d: strat.screen(g) for d, g in fp.groupby("date")}
    print("每期通過篩選檔數：中位數", int(np.median([len(g) for g in screened.values()])))

    P = strat.ValueParams(
        max_industry_weight=ucfg["portfolio_constraints"]["max_industry_weight"],
        n_holdings=ucfg["portfolio_constraints"]["max_holdings"],
        max_equity_exposure=1 - ucfg["portfolio_constraints"]["min_cash_ratio"],
        bear_equity_exposure=ucfg["market_regime_filter"]["bear_max_exposure"],
    )

    def make_fn(groups):
        cache = {d: strat.score(g, groups) for d, g in screened.items()}

        def fn(d, current):
            if d not in cache or cache[d].empty:
                return {s: 0.0 for s in current}
            return strat.target_weights(cache[d], current, bool(tx.at[d, "bear"]), P)
        return fn

    variants = {
        "策略（三面向）": strat.FACTOR_GROUPS,
        "單因子：價值": {"value": strat.FACTOR_GROUPS["value"]},
        "單因子：品質": {"quality": strat.FACTOR_GROUPS["quality"]},
        "單因子：低波動": {"lowvol": strat.FACTOR_GROUPS["lowvol"]},
    }
    results: dict[str, engine.Result] = {}
    for name, groups in variants.items():
        print(f"回測 {name}…")
        results[name] = engine.run(panel, sig, make_fn(groups), start=sig[0])

    # 基準一：宇宙等權（全部通過篩選者、100% 曝險、同樣成本）
    def ew(d, current):
        g = screened.get(d)
        return {} if g is None or g.empty else dict.fromkeys(g["stock_id"], 1.0 / len(g))
    print("回測 基準：宇宙等權…")
    results["基準：篩選後宇宙等權"] = engine.run(panel, sig, ew, start=sig[0])

    navs = {k: v.nav for k, v in results.items()}
    tr = lake.read("taiex_total_return").sort_values("date")
    tr["date"] = tr["date"].astype(str)
    tr = tr.set_index("date")["price"]
    navs["基準：加權報酬指數"] = tr[(tr.index >= sig[0]) & (tr.index <= navs["策略（三面向）"].index[-1])]

    # ── 報告
    rows = []
    for k, nav in navs.items():
        m = metrics.summarize(nav)
        res = results.get(k)
        rows.append({
            "series": k, "CAGR": m["CAGR"], "vol": m["vol"], "sharpe": m["sharpe"],
            "MDD": m["MDD"], "MDD 區間": f"{m['MDD_peak']} → {m['MDD_trough']}",
            "年週轉": metrics.turnover(res.trades, nav) if res else np.nan,
            "成本/年": (res.costs_total / nav.mean() / m["years"]) if res else np.nan,
        })
    summary = pd.DataFrame(rows)
    yearly = pd.DataFrame({k: metrics.yearly_returns(v) for k, v in navs.items()})
    periods = metrics.period_table(navs, PERIODS)

    main_res = results["策略（三面向）"]
    h = main_res.holdings
    ind = fp.drop_duplicates("stock_id").set_index("stock_id")["industry"]
    ind_w = (h.T.join(ind).groupby("industry").sum().T.mean().sort_values(ascending=False))
    n_hold = h.notna().sum(axis=1)
    bear_share = float(tx.loc[sig, "bear"].mean())

    fmt = lambda x: f"{x:.2%}" if isinstance(x, float) and not np.isnan(x) else x  # noqa: E731
    lines = [
        "# 價值軌回測報告", "",
        f"規格：docs/phase2-value-spec.md；期間 {sig[0]} ~ {navs['策略（三面向）'].index[-1]}", "",
        "## 總覽", "",
        summary.assign(sharpe=summary["sharpe"].map("{:.2f}".format)).map(fmt).to_markdown(index=False), "",
        "## 驗收（Sharpe > 0.8、MDD < 25%）", "",
    ]
    m0 = metrics.summarize(navs["策略（三面向）"])
    lines += [f"- Sharpe {m0['sharpe']:.2f} → {'✅' if m0['sharpe'] > 0.8 else '❌'}",
              f"- MDD {m0['MDD']:.2%} → {'✅' if m0['MDD'] > -0.25 else '❌'}", "",
              "## 分期", "",
              periods.assign(sharpe=periods["sharpe"].map("{:.2f}".format)).map(fmt).to_markdown(index=False), "",
              "## 逐年報酬", "", yearly.map(fmt).to_markdown(), "",
              "## 產業曝險（換股後平均權重）", "",
              ind_w.head(10).map("{:.1%}".format).to_frame("平均權重").to_markdown(), "",
              "## 其他", "",
              f"- 平均持股 {n_hold.mean():.1f} 檔（最少 {n_hold.min()}）",
              f"- 空頭濾網啟動比例 {bear_share:.1%} 的換股月",
              f"- 公司事件 {n_events:,} 筆；還原後仍 >±11% 的日報酬 {len(jumps):,} 筆",
              ]
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    pd.DataFrame(navs).to_csv(OUT / "nav.csv")
    h.to_csv(OUT / "holdings.csv")
    main_res.trades.to_csv(OUT / "trades.csv", index=False)
    print("\n".join(lines))
    print(f"\n報告：{OUT / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
