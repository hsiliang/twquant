#!/usr/bin/env python3
"""Phase 2 短線動能軌回測＋歸因＋價值／動能 50/50 組合（規格：docs/phase2-momentum-spec.md）。

    uv run python scripts/backtest_momentum.py

輸出：data/meta/backtest_momentum/ 下的 report.md、nav.csv、holdings.csv、trades.csv
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import metrics, report, runs
from twquant.settings import META_DIR

OUT = META_DIR / "backtest_momentum"
MAIN = "動能軌（規格）"
VALUE = "價值軌"
BLEND = "組合：價值 50% ＋ 動能 50%"

VARIANTS = {
    MAIN: {},
    "單因子：營收年增": {"factors": ["rev_yoy3"]},
    "單因子：營收持續性": {"factors": ["rev_persist6"]},
    "拿掉趨勢濾網": {"use_trend": False},
    "拿掉波動度控管": {"vol_target": None},
    "對照：純價格動能": {"factors": ["pmom"], "use_trend": False, "vol_target": None},
}


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    OUT.mkdir(parents=True, exist_ok=True)
    m = runs.load_market()

    mom, sig, fp = runs.momentum_track(m, VARIANTS)
    print(f"動能軌換股訊號 {len(sig)} 次：{sig[0]} ~ {sig[-1]}")
    val, _, _, _ = runs.value_track(m)
    results = {**mom, VALUE: val["價值軌"]}

    navs = {k: v.nav for k, v in results.items()}
    start = max(navs[MAIN].index[0], navs[VALUE].index[0])
    navs = {k: v[v.index >= start] for k, v in navs.items()}
    navs[BLEND] = runs.blend([navs[VALUE], navs[MAIN]], [0.5, 0.5])
    navs["基準：加權報酬指數"] = report.taiex_total_return(start, navs[MAIN].index[-1])

    # 組合檢驗：2018–2022 的 Sharpe 是否高於價值軌單獨
    seg = {k: metrics.summarize(navs[k][(navs[k].index >= "2018-01-01") & (navs[k].index <= "2022-12-31")])
           for k in (VALUE, MAIN, BLEND)}
    corr = pd.concat([navs[VALUE].pct_change(), navs[MAIN].pct_change()], axis=1).dropna().corr().iloc[0, 1]
    ok = seg[BLEND]["sharpe"] > seg[VALUE]["sharpe"]

    exp = results[MAIN].holdings.sum(axis=1)
    industry = fp.drop_duplicates("stock_id").set_index("stock_id")["industry"]
    lines = report.build("動能軌回測報告", "docs/phase2-momentum-spec.md", MAIN, navs, results, industry, [
        f"- 平均股票曝險 {exp[exp > 0].mean():.1%}（波動度控管＋空頭濾網後；上限 80%）",
        f"- 價值軌與動能軌日報酬相關係數 {corr:.2f}",
        "", "## 組合檢驗（2018–2022 Sharpe 是否高於價值軌單獨）", "",
        *[f"- {k}：Sharpe {seg[k]['sharpe']:.2f}、MDD {seg[k]['MDD']:.2%}" for k in (VALUE, MAIN, BLEND)],
        f"- 結果：{'✅ 組合改善了 2018–2022' if ok else '❌ 組合未改善 2018–2022'}",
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
