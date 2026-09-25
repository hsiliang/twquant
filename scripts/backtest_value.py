#!/usr/bin/env python3
"""Phase 2 中長線價值軌回測（規格：docs/phase2-value-spec.md）。

    uv run python scripts/backtest_value.py

輸出：data/meta/backtest_value/ 下的 report.md、nav.csv、holdings.csv、trades.csv
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import engine, report, runs
from twquant.settings import META_DIR
from twquant.strategy import value as strat

OUT = META_DIR / "backtest_value"
MAIN = "策略（三面向）"


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    OUT.mkdir(parents=True, exist_ok=True)
    m = runs.load_market()
    print(f"公司事件 {m.n_events:,} 筆；還原後仍 >±11% 的日報酬 {m.n_jumps:,} 筆")

    variants = {
        MAIN: strat.FACTOR_GROUPS,
        "單因子：價值": {"value": strat.FACTOR_GROUPS["value"]},
        "單因子：品質": {"quality": strat.FACTOR_GROUPS["quality"]},
        "單因子：低波動": {"lowvol": strat.FACTOR_GROUPS["lowvol"]},
    }
    results, screened, sig, fp = runs.value_track(m, variants)
    print(f"換股訊號 {len(sig)} 次：{sig[0]} ~ {sig[-1]}；每期通過篩選中位數 "
          f"{int(np.median([len(g) for g in screened.values()]))} 檔")

    # 基準一：宇宙等權（全部通過篩選者、100% 曝險、同樣成本）
    def ew(d, current):
        g = screened.get(d)
        return {} if g is None or g.empty else dict.fromkeys(g["stock_id"], 1.0 / len(g))
    results["基準：篩選後宇宙等權"] = engine.run(m.panel, sig, ew, start=sig[0])

    navs = {k: v.nav for k, v in results.items()}
    navs["基準：加權報酬指數"] = report.taiex_total_return(sig[0], navs[MAIN].index[-1])

    industry = fp.drop_duplicates("stock_id").set_index("stock_id")["industry"]
    lines = report.build("價值軌回測報告", "docs/phase2-value-spec.md", MAIN, navs, results, industry, [
        f"- 空頭濾網啟動比例 {m.tx.loc[sig, 'bear'].mean():.1%} 的換股月",
        f"- 公司事件 {m.n_events:,} 筆；還原後仍 >±11% 的日報酬 {m.n_jumps:,} 筆",
    ])
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    pd.DataFrame(navs).to_csv(OUT / "nav.csv")
    results[MAIN].holdings.to_csv(OUT / "holdings.csv")
    results[MAIN].trades.to_csv(OUT / "trades.csv", index=False)
    print("\n".join(lines))
    print(f"\n報告：{OUT / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
