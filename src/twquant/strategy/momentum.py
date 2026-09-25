"""短線動能軌：月營收動能 + 趨勢確認 + 波動度曝險（規格見 docs/phase2-momentum-spec.md）。

產業上限與換股緩衝沿用 strategy.value.select（兩軌規則相同）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .value import ValueParams, select

FACTORS = ["rev_yoy3", "rev_persist6"]


@dataclass
class MomentumParams(ValueParams):
    factors: list[str] = field(default_factory=lambda: list(FACTORS))
    use_trend: bool = True
    vol_target: float | None = 0.12     # None = 不做波動度控管
    vol_window: int = 60


def screen(df: pd.DataFrame, p: MomentumParams) -> pd.DataFrame:
    ok = df["ni_ttm"] > 0
    for c in p.factors:
        ok &= df[c].notna()
    if p.use_trend:
        ok &= df["trend"].fillna(False).astype(bool)
    return df[ok.fillna(False)].copy()


def score(df: pd.DataFrame, factors: list[str]) -> pd.DataFrame:
    d = df.copy()
    d["score"] = pd.concat([d[c].rank(pct=True) for c in factors], axis=1).mean(axis=1)
    d["rank"] = d["score"].rank(ascending=False, method="first").astype(int)
    return d.sort_values("rank")


def realized_vol(ret_window: pd.DataFrame, names: list[str]) -> float:
    """目標持股等權組合的已實現年化波動（只用訊號日以前的報酬）。"""
    cols = [s for s in names if s in ret_window.columns]
    if not cols:
        return np.nan
    port = ret_window[cols].mean(axis=1, skipna=True).dropna()
    return float(port.std() * np.sqrt(252)) if len(port) >= 20 else np.nan


def target_weights(scored: pd.DataFrame, current: set[str], bear: bool,
                   ret_window: pd.DataFrame, p: MomentumParams) -> dict[str, float]:
    names = select(scored, current, p)
    if not names:
        return {}
    exposure = p.max_equity_exposure
    if p.vol_target is not None:
        vol = realized_vol(ret_window, names)
        if np.isfinite(vol) and vol > 0:
            exposure = min(exposure, p.vol_target / vol)
    if bear:
        exposure = min(exposure, p.bear_equity_exposure)
    return dict.fromkeys(names, exposure / max(len(names), p.n_holdings))
