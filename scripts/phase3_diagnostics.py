#!/usr/bin/env python3
"""Phase 2 檢討項目（規格 docs/phase3-ml-spec.md §6 附帶報告）。

    uv run python scripts/phase3_diagnostics.py

1. 動能軌換股時點敏感度：訊號日 11（規格）、12、15 日、月底
2. 週轉率來源拆解：新進／剔除 vs 續抱股的權重調整
3. 2018–2022 兩軌同時失效：各因子逐年 Rank IC
"""
from __future__ import annotations

import logging
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import engine, metrics, report, runs
from twquant.features import ml
from twquant.features import momentum as fm
from twquant.settings import META_DIR
from twquant.strategy import momentum as sm

OUT = META_DIR / "phase3_diagnostics"
# Phase 2 兩軌實際使用的因子；方向調成「越大越好」
FACTOR_SIGN = {"ep": 1, "dividend_yield": 1, "roe_ttm": 1, "debt_ratio": -1, "vol_250": -1,
               "rev_yoy3": 1, "rev_persist6": 1, "ret_120_skip20": 1}


def timing(m: runs.Market) -> pd.DataFrame:
    base = runs.momentum_track(m, {"x": {}})
    rows = [("11 日（規格）", base[0]["x"])]
    start = runs._first_signal_month("2013-01-01")
    variants = {"12 日": report.monthly_day_signals(m.tx, start, 12),
                "15 日": report.monthly_day_signals(m.tx, start, 15),
                "月底": report.month_end_signals(m.tx, start)}
    p = replace(sm.MomentumParams(), **{k: getattr(runs.value_params(), k) for k in (
        "n_holdings", "max_industry_weight", "max_equity_exposure", "bear_equity_exposure")})
    idx = {d: i for i, d in enumerate(m.ret.index)}
    for name, sig in variants.items():
        fp = fm.factor_panel(sig, m.ret)
        cache = {d: sm.score(s, p.factors) for d, g in fp.groupby("date") if not (s := sm.screen(g, p)).empty}

        def fn(d, current, cache=cache):
            if d not in cache:
                return dict.fromkeys(current, 0.0)
            i = idx[d]
            return sm.target_weights(cache[d], current, bool(m.tx.at[d, "bear"]),
                                     m.ret.iloc[max(0, i - p.vol_window + 1): i + 1], p)
        rows.append((name, engine.run(m.panel, sig, fn, start=sig[0])))
    out = []
    for name, r in rows:
        nav = r.nav[r.nav.index >= "2013-01-02"]
        s = metrics.summarize(nav)
        out.append({"訊號日": name, "CAGR": s["CAGR"], "sharpe": s["sharpe"], "MDD": s["MDD"],
                    "年週轉": metrics.turnover(r.trades, nav)})
    return pd.DataFrame(out)


def turnover_sources(name: str, r: engine.Result) -> dict:
    """每次換股：成交額分成「新進＋剔除」與「續抱股調整」。"""
    t = r.trades[r.trades["side"].isin(["buy", "sell"])]
    h = r.holdings.fillna(0)
    dates = list(h.index)
    entry_exit, resize = 0.0, 0.0
    for i, d in enumerate(dates):
        tt = t[t["date"] == d]
        before = set(h.columns[h.iloc[i - 1] > 0]) if i else set()
        after = set(h.columns[h.iloc[i] > 0])
        for row in tt.itertuples():
            if (row.stock_id in before) and (row.stock_id in after):
                resize += row.notional
            else:
                entry_exit += row.notional
    tot = entry_exit + resize
    return {"軌": name, "新進＋剔除": entry_exit / tot, "續抱股調整": resize / tot}


def factor_ic(m: runs.Market) -> pd.DataFrame:
    sig = report.monthly_day_signals(m.tx, "2012-12-01", 11)
    fp = ml.feature_panel(sig, m.ret)
    fp = fp[fp["ni_ttm"] > 0].dropna(subset=["fwd_ret"])
    rows = {}
    for f, sgn in FACTOR_SIGN.items():
        ic = fp.groupby("date").apply(lambda g, f=f: g[f].corr(g["fwd_ret"], method="spearman"),
                                      include_groups=False) * sgn
        rows[f] = ic.groupby(ic.index.str[:4]).mean()
    return pd.DataFrame(rows)


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    OUT.mkdir(parents=True, exist_ok=True)
    m = runs.load_market()

    t = timing(m)
    val, _, _, _ = runs.value_track(m)
    mom, _, _ = runs.momentum_track(m, {"動能軌": {}})
    to = pd.DataFrame([turnover_sources("價值軌", val["價值軌"]), turnover_sources("動能軌", mom["動能軌"])])
    ic = factor_ic(m)
    band = lambda df: df.map(lambda x: f"{x:+.3f}" if isinstance(x, float) else x)  # noqa: E731

    lines = [
        "# Phase 2 檢討項目（Phase 3 附帶報告）", "",
        "## 1. 動能軌換股時點敏感度", "", report._md(t), "",
        "## 2. 週轉率來源", "",
        to.map(lambda x: f"{x:.1%}" if isinstance(x, float) else x).to_markdown(index=False), "",
        "## 3. 各因子逐年 Rank IC（已調成越大越好；每月 11 日訊號、持有 1 個月）", "",
        band(ic).to_markdown(), "",
        "2018–2022 平均：", "",
        band(ic.loc["2018":"2022"].mean().to_frame("2018–22").T).to_markdown(), "",
        "其餘年份平均：", "",
        band(ic.drop(index=[str(y) for y in range(2018, 2023)]).mean().to_frame("其餘").T).to_markdown(),
    ]
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
