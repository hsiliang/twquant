"""額度用盡的處理：必須原地冷卻重試同一檔，而不是跳到下一個資料集。

回歸 2026-09-19 的事故：inst_investors 撞到額度後，margin / shareholding / per /
month_revenue 各自在 2 分鐘退避後被標記「中斷」而跳過，4 個資料集全部 0 檔。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import ingest
from twquant.data.finmind import FinMindQuotaExhausted

SPECS = {"stage_t": {"ds_a": {"dataset": "A"}, "ds_b": {"dataset": "B"}}}


class FakeClient:
    """前 fail_times 次呼叫拋出額度用盡，之後正常回傳。"""

    def __init__(self, fail_times: int):
        self.fail_times = fail_times
        self.calls: list[tuple[str, str]] = []

    def get(self, dataset, *, data_id=None, start_date=None, end_date=None):
        self.calls.append((dataset, data_id))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise FinMindQuotaExhausted("fake")
        return pd.DataFrame([{"date": "2020-01-02", "stock_id": data_id, "v": 1}])


def _setup() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="twquant_quota_"))
    ingest.Checkpoint.__init__.__globals__["CHECKPOINT_DIR"] = tmp / "ck"
    ingest.datasets_config = lambda: SPECS
    ingest.ensure_dirs = lambda: None
    ingest._flush_by_stock = lambda name, buf: None
    ingest.time.sleep = lambda s: None
    ingest.QUOTA_COOLDOWN_SECONDS = 0


def main() -> int:
    _setup()
    ids = ["1101", "2330", "2454"]

    # 1) 冷卻後恢復：兩個資料集都要完整抓完
    c = FakeClient(fail_times=3)
    out = ingest.ingest_by_stock(c, ids, "2020-01-01", "2020-12-31", stage="stage_t")
    assert out == {"ds_a": 3, "ds_b": 3}, out
    assert c.calls[:4] == [("A", "1101")] * 4, c.calls[:4]
    print("✓ 額度用盡 → 原地冷卻重試同一檔，恢復後兩個資料集皆完整")

    # 2) 冷卻用盡：整個停下，不得碰下一個資料集
    _setup()
    c = FakeClient(fail_times=10**6)
    try:
        ingest.ingest_by_stock(c, ids, "2020-01-01", "2020-12-31", stage="stage_t")
        raise AssertionError("應拋出 FinMindQuotaExhausted")
    except FinMindQuotaExhausted:
        pass
    assert {d for d, _ in c.calls} == {"A"}, "額度未恢復時不可跳到下一個資料集"
    assert len(c.calls) == ingest.MAX_COOLDOWNS + 1, len(c.calls)
    print("✓ 冷卻用盡 → 整體中止，未空轉下一個資料集")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
