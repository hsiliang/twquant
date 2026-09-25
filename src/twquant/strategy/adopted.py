"""已採用的研究假說（docs/research-protocol.md §4）。

每季研究報告在假說「符合全部採用條件」時寫入；每月選股（agent/candidates.py）讀取並套用。
使用者已授權依事先登記的條件自動採用，不需逐次核准；每次變更都記錄日期與依據，並發通知。
存在帳本目錄（同步到 R2），所以雲端與本機看到的是同一份狀態。
"""
from __future__ import annotations

import json
from datetime import date

from ..paper.ledger import LEDGER_DIR

PATH = LEDGER_DIR / "strategy_state.json"


def load() -> dict:
    return json.loads(PATH.read_text(encoding="utf-8")) if PATH.exists() else {}


def adopt(hid: str, track: str, reason: str, today: date) -> bool:
    """回傳是否為新採用（已採用者不重複寫入）。"""
    st = load()
    key = f"{hid}:{track}"
    if key in st:
        return False
    st[key] = {"adopted_on": today.isoformat(), "reason": reason}
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


def is_on(hid: str, track: str) -> bool:
    return f"{hid}:{track}" in load()
