"""兩軌的回測組裝：資料 → 因子 → 目標權重函式 → 引擎。腳本只負責輸出。"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from ..data import pit_universe
from ..features import momentum as fm
from ..features import value as fv
from ..settings import universe_config
from ..strategy import momentum as sm
from ..strategy import value as sv
from . import engine, prices, report


@dataclass
class Market:
    panel: dict[str, pd.DataFrame]
    ret: pd.DataFrame
    tx: pd.DataFrame
    n_events: int
    n_jumps: int


ETFS = ("0050", "006208")      # 小資金的核心部位（元大台灣50、富邦台50，追蹤同一指數）


def load_market() -> Market:
    ids = sorted(set(pit_universe.all_stock_ids_ever()) | set(ETFS))
    panel = prices.load_panel(ids, start="2011-06-01")
    ret = prices.adjusted_returns(panel["close"], panel["adj"])
    n_events = int((panel["adj"] != 1.0).sum().sum())
    n_jumps = int((ret.abs() > 0.11).sum().sum())
    return Market(panel, ret, report.taiex(), n_events, n_jumps)


def _first_signal_month(bt_start: str) -> str:
    return (pd.Timestamp(bt_start) - pd.offsets.MonthBegin(1)).strftime("%Y-%m-%d")


def value_params() -> sv.ValueParams:
    u = universe_config()
    pc = u["portfolio_constraints"]
    return sv.ValueParams(
        n_holdings=pc["max_holdings"], max_industry_weight=pc["max_industry_weight"],
        max_equity_exposure=1 - pc["min_cash_ratio"],
        bear_equity_exposure=u["market_regime_filter"]["bear_max_exposure"],
    )


def value_track(m: Market, variants: dict[str, dict] | None = None,
                param_overrides: dict[str, dict] | None = None, **run_kw):
    """回傳 (results, 篩選後面板, 訊號日, factor panel)。

    variants: 名稱 → 因子面向；param_overrides: 名稱 → ValueParams 覆寫欄位（例如 {"buffer_rank": 60}）。
    """
    sig = report.month_end_signals(m.tx, _first_signal_month(universe_config()["backfill"]["backtest_start"]))
    fp = fv.factor_panel(sig, m.ret)
    screened = {d: sv.screen(g) for d, g in fp.groupby("date")}
    P = value_params()
    variants = variants or {"價值軌": sv.FACTOR_GROUPS}

    def make_fn(groups, p):
        cache = {d: sv.score(g, groups) for d, g in screened.items()}

        def fn(d, current):
            if d not in cache or cache[d].empty:
                return dict.fromkeys(current, 0.0)
            return sv.target_weights(cache[d], current, bool(m.tx.at[d, "bear"]), p)
        return fn

    ov = param_overrides or {}
    results = {k: engine.run(m.panel, sig, make_fn(g, replace(P, **ov.get(k, {}))), start=sig[0], **run_kw)
               for k, g in variants.items()}
    return results, screened, sig, fp


def momentum_track(m: Market, variants: dict[str, dict], **run_kw):
    """variants: 名稱 → MomentumParams 的覆寫欄位。"""
    base = replace(sm.MomentumParams(), **{k: getattr(value_params(), k) for k in (
        "n_holdings", "max_industry_weight", "max_equity_exposure", "bear_equity_exposure")})
    day = 11
    sig = report.monthly_day_signals(m.tx, _first_signal_month(universe_config()["backfill"]["backtest_start"]), day)
    fp = fm.factor_panel(sig, m.ret)
    idx = {d: i for i, d in enumerate(m.ret.index)}

    def make_fn(p: sm.MomentumParams):
        cache = {}
        for d, g in fp.groupby("date"):
            s = sm.screen(g, p)
            cache[d] = sm.score(s, p.factors) if not s.empty else s

        def fn(d, current):
            sc = cache.get(d)
            if sc is None or sc.empty:
                return dict.fromkeys(current, 0.0)
            i = idx[d]
            window = m.ret.iloc[max(0, i - p.vol_window + 1): i + 1]   # 只到訊號日（含）
            return sm.target_weights(sc, current, bool(m.tx.at[d, "bear"]), window, p)
        return fn

    results = {k: engine.run(m.panel, sig, make_fn(replace(base, **ov)), start=sig[0], **run_kw)
               for k, ov in variants.items()}
    return results, sig, fp


def blend(navs: list[pd.Series], weights: list[float]) -> pd.Series:
    """固定比例組合（日報酬加權平均 = 每日再平衡）。"""
    r = pd.concat([n.pct_change() for n in navs], axis=1).dropna()
    port = (r * np.array(weights)).sum(axis=1)
    return (1 + port).cumprod().rename("blend")


def ml_track(m: Market, pred: pd.DataFrame, fp: pd.DataFrame, score_cols: list[str]) -> dict[str, engine.Result]:
    """以預測分數排序；投組規則（產業上限、緩衝、波動度曝險、空頭上限）與動能軌完全相同。"""
    base = replace(sm.MomentumParams(), **{k: getattr(value_params(), k) for k in (
        "n_holdings", "max_industry_weight", "max_equity_exposure", "bear_equity_exposure")})
    ind = fp[["date", "stock_id", "industry"]]
    sig = sorted(pred["date"].unique())
    idx = {d: i for i, d in enumerate(m.ret.index)}
    out = {}
    for col in score_cols:
        scored = {}
        for d, g in pred.merge(ind, on=["date", "stock_id"]).groupby("date"):
            g = g.assign(score=g[col])
            g["rank"] = g["score"].rank(ascending=False, method="first").astype(int)
            scored[d] = g.sort_values("rank")

        def fn(d, current, scored=scored):
            sc = scored.get(d)
            if sc is None or sc.empty:
                return dict.fromkeys(current, 0.0)
            i = idx[d]
            window = m.ret.iloc[max(0, i - base.vol_window + 1): i + 1]
            return sm.target_weights(sc, current, bool(m.tx.at[d, "bear"]), window, base)
        out[col] = engine.run(m.panel, sig, fn, start=sig[0])
    return out
