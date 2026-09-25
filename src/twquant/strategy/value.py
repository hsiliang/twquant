"""中長線價值軌：品質價值 + 低波動（規格見 docs/phase2-value-spec.md §2–4）。

輸入是換股日的因子面板，輸出是目標權重。本模組不碰價格與成交，
可單獨以合成資料測試。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

FACTOR_GROUPS: dict[str, list[str]] = {
    "value": ["ep", "dividend_yield"],
    "quality": ["roe_ttm", "low_debt"],
    "lowvol": ["low_vol"],
}


@dataclass
class ValueParams:
    n_holdings: int = 20
    buffer_rank: int = 40            # 既有持股在前 40 名內即續抱
    max_industry_weight: float = 0.30
    max_equity_exposure: float = 0.80   # = 1 − min_cash_ratio
    bear_equity_exposure: float = 0.40
    groups: dict[str, list[str]] = field(default_factory=lambda: dict(FACTOR_GROUPS))


def screen(df: pd.DataFrame) -> pd.DataFrame:
    """§2：近四季獲利為正，且三個面向的原始資料皆可得。"""
    ok = (df["ni_ttm"] > 0) & (df["PER"] > 0) & df["roe_ttm"].notna() & df["vol"].notna()
    ok &= df["dividend_yield"].notna()
    ok &= df["debt_ratio"].notna() | df["is_financial"]
    return df[ok.fillna(False)].copy()


def score(df: pd.DataFrame, groups: dict[str, list[str]]) -> pd.DataFrame:
    """§3：單一換股日內，各子因子轉百分位，面向內等權，面向間等權。"""
    d = df.copy()
    d["ep"] = 1.0 / d["PER"]
    d["low_debt"] = -d["debt_ratio"]
    d["low_vol"] = -d["vol"]
    for cols in groups.values():
        for c in cols:
            d[f"r_{c}"] = d[c].rank(pct=True)
    # 金融業的負債比不可比 → 給中位數
    if "r_low_debt" in d:
        d.loc[d["is_financial"], "r_low_debt"] = 0.5
    for g, cols in groups.items():
        d[f"s_{g}"] = d[[f"r_{c}" for c in cols]].mean(axis=1)
    d["score"] = d[[f"s_{g}" for g in groups]].mean(axis=1)
    d["rank"] = d["score"].rank(ascending=False, method="first").astype(int)
    return d.sort_values("rank")


def select(scored: pd.DataFrame, current: set[str], p: ValueParams) -> list[str]:
    """§4：緩衝續抱 + 依分數遞補，同時遵守產業上限。"""
    max_per_industry = max(1, int(p.max_industry_weight * p.n_holdings + 1e-9))
    keep = scored[scored["stock_id"].isin(current) & (scored["rank"] <= p.buffer_rank)]
    picked: list[str] = []
    ind_count: dict[str, int] = {}

    def try_add(row) -> None:
        ind = row.industry if isinstance(row.industry, str) else f"_unknown_{row.stock_id}"
        if ind_count.get(ind, 0) >= max_per_industry or len(picked) >= p.n_holdings:
            return
        picked.append(row.stock_id)
        ind_count[ind] = ind_count.get(ind, 0) + 1

    for row in keep.itertuples():            # 續抱者優先（依分數排序）
        try_add(row)
    for row in scored.itertuples():          # 遞補
        if row.stock_id not in picked:
            try_add(row)
    return picked


def target_weights(scored: pd.DataFrame, current: set[str], bear: bool,
                   p: ValueParams) -> dict[str, float]:
    names = select(scored, current, p)
    if not names:
        return {}
    exposure = p.bear_equity_exposure if bear else p.max_equity_exposure
    w = exposure / len(names) if len(names) >= p.n_holdings else exposure / p.n_holdings
    # 合格標的不足 20 檔時，每檔仍維持 1/20 權重，剩餘留現金（不集中加碼）
    return dict.fromkeys(names, w)
