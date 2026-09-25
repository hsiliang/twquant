"""候選 → 確定性風控 → LLM 審查 → 遞補（規格見 docs/phase4-agent-spec.md §1）。

遞補順序完全由 Layer A 的排名決定；LLM 只能讓某檔「出局」，不能指定誰進來。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from . import guard, sources
from .candidates import Candidate
from .thesis import Review

MAX_MATERIAL, MAX_NEWS = 10, 10


@dataclass
class Decision:
    cand: Candidate
    status: str                          # accepted / rule_veto / llm_veto / error
    flags: list[guard.Flag] = field(default_factory=list)
    review: Review | None = None
    replaces: str | None = None          # 遞補者：取代了哪一檔
    error: str = ""
    context: dict | None = None          # 當時送給 LLM 的完整輸入（供事後查證）


def build_context(c: Candidate, flags: list[guard.Flag], material: pd.DataFrame,
                  news: list[dict], asof: date) -> dict:
    ctx = c.context()
    ctx["guard_warnings"] = [f"{f.rule}：{f.detail}" for f in flags if f.level == guard.WARN]
    mi = sources.recent_material(material, c.stock_id, asof) if not material.empty else material
    ctx["material_info"] = [{"date": r.date, "subject": r.subject, "detail": r.detail[:600]}
                            for r in mi.head(MAX_MATERIAL).itertuples()]
    ctx["news"] = news[:MAX_NEWS]
    return ctx


def run_track(cands: list[Candidate], snapshot: pd.DataFrame, material: pd.DataFrame,
              news_fn: Callable[[Candidate], list[dict]], review_fn: Callable[[dict], Review] | None,
              asof: date) -> list[Decision]:
    """review_fn = None 時只跑確定性規則（無 LLM key 的乾跑）。"""
    primary = sorted([c for c in cands if c.weight > 0], key=lambda c: c.rank)
    backups = sorted([c for c in cands if c.weight == 0], key=lambda c: c.rank)
    target = len(primary)
    out: list[Decision] = []
    accepted, pending_slots = 0, []          # pending_slots：被否決、等待遞補的正選代號
    for c in primary + backups:
        if accepted >= target:
            break
        is_backup = c.weight == 0
        if is_backup and not pending_slots:
            break
        flags = guard.check(c.stock_id, snapshot, c.factors)
        d = Decision(c, "accepted", flags)
        if is_backup:
            d.replaces = pending_slots[0]
        if guard.vetoed(flags):
            d.status = "rule_veto"
        elif review_fn is not None:
            try:
                d.context = build_context(c, flags, material, news_fn(c), asof)
                d.review = review_fn(d.context)
                if d.review.veto:
                    d.status = "llm_veto"
            except Exception as e:        # LLM 全數失敗 → 不放行也不否決，標記為待人工確認
                d.status, d.error = "error", str(e)[:300]
        out.append(d)
        if d.status in ("accepted", "error"):
            accepted += 1
            if is_backup:
                pending_slots.pop(0)
        elif not is_backup:
            pending_slots.append(c.stock_id)
        # 備取也被否決 → 同一個缺額繼續由下一位備取遞補
    return out
