"""Layer A → Layer B：當期候選清單（規格見 docs/phase4-agent-spec.md §1）。

正選 = 兩軌回測在最近一個訊號日執行後的持股（含續抱緩衝，與實盤一致）；
備取 = 同一訊號日排名緊接在後、未入選的股票，被否決時依序遞補。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import pandas as pd

from ..backtest import runs
from ..data import pit_universe
from ..strategy import momentum as sm
from ..strategy import value as sv

N_BACKUP = 10
VALUE_FIELDS = ["PER", "dividend_yield", "roe_ttm", "debt_ratio", "vol", "s_value", "s_quality", "s_lowvol", "score"]
MOM_FIELDS = ["rev_yoy3", "rev_persist6", "trend", "score"]


@dataclass
class Candidate:
    track: str
    stock_id: str
    name: str
    industry: str
    signal_date: str
    rank: int
    weight: float          # 0 = 備取
    factors: dict

    def context(self) -> dict:
        """送給 LLM 的結構化輸入（不含新聞與重大訊息，由呼叫端補上）。

        因子一律轉成「中文名稱＋單位」：原始值（例如營收年增 2.0 = +200%）會讓模型誤讀單位。
        """
        return {"stock_id": self.stock_id, "name": self.name, "industry": self.industry,
                "track": self.track, "signal_date": self.signal_date,
                "rank_in_track": f"{self.track}第 {self.rank} 名",
                "factors": readable_factors(self.factors)}


def _pct(v, cap=None):
    s = f"{v:+.1%}"
    return f"{s}（已達上限）" if cap is not None and v >= cap else s


# 因子 → （中文名稱, 格式化函式）
FACTOR_LABELS = {
    "PER": ("本益比（倍）", lambda v: f"{v:.1f}"),
    "dividend_yield": ("現金殖利率", lambda v: f"{v:.2f}%"),
    "roe_ttm": ("近四季 ROE", lambda v: f"{v:.1%}"),
    "debt_ratio": ("負債比", lambda v: f"{v:.0%}"),
    "vol": ("近 250 日日報酬波動度", lambda v: f"{v:.2%}"),
    "s_value": ("價值面分數（宇宙內百分位）", lambda v: f"{v:.0%}"),
    "s_quality": ("品質面分數（宇宙內百分位）", lambda v: f"{v:.0%}"),
    "s_lowvol": ("低波動分數（宇宙內百分位）", lambda v: f"{v:.0%}"),
    "rev_yoy3": ("近 3 個月營收年增率", lambda v: _pct(v, cap=2.0)),
    "rev_persist6": ("近 6 個月中營收年增為正的月數", lambda v: f"{int(v)} 個月"),
    "trend": ("股價在 60 日均線之上", lambda v: "是" if str(v) == "True" else "否"),
}


def readable_factors(f: dict) -> dict:
    out = {}
    for k, v in f.items():
        if k == "score" or v is None:
            continue                              # 模型總分對投資人沒有意義，不提供
        label, fmt = FACTOR_LABELS.get(k, (k, str))
        out[label] = fmt(v)
    return out


def _round(d: dict) -> dict:
    return {k: (round(float(v), 4) if isinstance(v, (int, float)) and pd.notna(v) else
                (None if not isinstance(v, (bool, str)) and pd.isna(v) else v)) for k, v in d.items()}


def _pack(track: str, scored: pd.DataFrame, weights: dict[str, float], fields: list[str],
          names: dict[str, str], date: str) -> list[Candidate]:
    held = scored[scored["stock_id"].isin(weights)]
    backup = scored[~scored["stock_id"].isin(weights)].head(N_BACKUP)
    out = []
    for df in (held, backup):
        for r in df.itertuples():
            out.append(Candidate(track, r.stock_id, names.get(r.stock_id, r.stock_id), r.industry, date,
                                 int(r.rank), float(weights.get(r.stock_id, 0.0)),
                                 _round({f: getattr(r, f, None) for f in fields})))
    return out


def current(m: runs.Market) -> list[Candidate]:
    """持股數依 config/account.yaml（小資金每軌 10 檔、續抱緩衝 = 2 倍持股數，與研究版 20／40 同比例）。"""
    from ..settings import account_config
    from ..strategy import adopted
    n = int(account_config()["holdings_per_track"])
    ov = {"n_holdings": n, "buffer_rank": 2 * n}
    # 已自動採用的研究假說（docs/research-protocol.md）：H1 品質面只用 ROE、H2 續抱緩衝放寬為 3 倍持股數
    v_ov = {**ov, "buffer_rank": 3 * n} if adopted.is_on("H2", "價值軌") else ov
    m_ov = {**ov, "buffer_rank": 3 * n} if adopted.is_on("H2", "動能軌") else ov
    v_groups = {**sv.FACTOR_GROUPS, "quality": ["roe_ttm"]} if adopted.is_on("H1", "價值軌") else sv.FACTOR_GROUPS
    names = pit_universe.stock_attributes().set_index("stock_id")["stock_name"].to_dict()

    vres, screened, vsig, _ = runs.value_track(m, {"價值軌": v_groups}, param_overrides={"價值軌": v_ov})
    vd = vsig[-1]
    vh = vres["價值軌"].holdings
    vw = vh.loc[vh.index > vd].iloc[0].dropna() if (vh.index > vd).any() else vh.iloc[-1].dropna()
    vscored = sv.score(screened[vd], v_groups)
    out = _pack("價值軌", vscored, vw[vw > 0].to_dict(), VALUE_FIELDS, names, vd)

    mres, msig, mfp = runs.momentum_track(m, {"動能軌": m_ov})
    md = msig[-1]
    mh = mres["動能軌"].holdings
    mw = mh.loc[mh.index > md].iloc[0].dropna() if (mh.index > md).any() else mh.iloc[-1].dropna()
    base = {k: getattr(runs.value_params(), k) for k in (
        "n_holdings", "max_industry_weight", "max_equity_exposure", "bear_equity_exposure")}
    p = replace(sm.MomentumParams(), **{**base, **m_ov})
    mscored = sm.score(sm.screen(mfp[mfp["date"] == md], p), p.factors)
    out += _pack("動能軌", mscored, mw[mw > 0].to_dict(), MOM_FIELDS, names, md)
    return out
