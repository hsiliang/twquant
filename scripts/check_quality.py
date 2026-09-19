#!/usr/bin/env python3
"""Phase 1 驗收：所有 error 級檢查必須通過。

    uv run python scripts/check_quality.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data.lake import dataset_summary
from twquant.data.quality import run_all


def main() -> int:
    print("資料湖現況：")
    s = dataset_summary()
    print(s.to_string(index=False) if not s.empty else "  （空）")
    print("\n品質檢查：")
    checks, ok = run_all()
    for c in checks:
        print("  " + str(c))
    print("\n" + ("Phase 1 驗收通過。" if ok else "存在 FAIL 項目，尚未通過驗收。"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
