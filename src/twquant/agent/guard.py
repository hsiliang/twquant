"""確定性風控（規格見 docs/phase4-agent-spec.md §3）。不經 LLM、100% 可重現。

客觀可查的地雷一律由這裡攔下；LLM 只處理需要讀文字才能判斷的事件。
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

VETO, WARN = "veto", "warn"
PLEDGE_VETO, PLEDGE_WARN = 50.0, 30.0
REV_DROP_WARN = -0.30
DEBT_WARN = 0.80

HARD_FLAGS = {"full_delivery": "全額交割", "suspended": "暫停交易", "disposition": "處置股"}
SOFT_FLAGS = {"notice": "注意股", "director_shortfall": "董監持股不足", "violation": "違反重大訊息規定"}


@dataclass(frozen=True)
class Flag:
    stock_id: str
    level: str
    rule: str
    detail: str


def check(stock_id: str, snapshot: pd.DataFrame, ctx: dict | None = None) -> list[Flag]:
    """snapshot：risk_snapshot 最新一日；ctx：Layer A 的因子（rev_yoy3、debt_ratio、is_financial）。"""
    ctx = ctx or {}
    out: list[Flag] = []
    rows = snapshot[snapshot["stock_id"].astype(str) == stock_id]
    for r in rows.itertuples():
        if r.flag in HARD_FLAGS:
            out.append(Flag(stock_id, VETO, HARD_FLAGS[r.flag], r.detail))
        elif r.flag == "pledge" and r.value is not None:
            if r.value >= PLEDGE_VETO:
                out.append(Flag(stock_id, VETO, "董監高質押", r.detail))
            elif r.value >= PLEDGE_WARN:
                out.append(Flag(stock_id, WARN, "董監質押偏高", r.detail))
        elif r.flag in SOFT_FLAGS:
            out.append(Flag(stock_id, WARN, SOFT_FLAGS[r.flag], r.detail))
    yoy = ctx.get("rev_yoy3")
    if yoy is not None and pd.notna(yoy) and yoy < REV_DROP_WARN:
        out.append(Flag(stock_id, WARN, "營收大幅衰退", f"近 3 個月營收年增 {yoy:.0%}"))
    debt = ctx.get("debt_ratio")
    if debt is not None and pd.notna(debt) and not ctx.get("is_financial") and debt > DEBT_WARN:
        out.append(Flag(stock_id, WARN, "高負債", f"負債比 {debt:.0%}"))
    return out


def vetoed(flags: list[Flag]) -> bool:
    return any(f.level == VETO for f in flags)
