"""動能軌的合成資料斷言 —— 不需網路與資料湖。

重點：營收年增率與持續性必須只用「連續且已公告」的月份；
波動度控管必須真的在高波動時降曝險，且只用訊號日以前的報酬。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import runs
from twquant.features import momentum as fm
from twquant.strategy import momentum as sm


def _rev(sid: str, months: list[tuple[int, int]], values: list[float]) -> pd.DataFrame:
    rows = []
    for (y, m), v in zip(months, values, strict=True):
        nxt = pd.Timestamp(y, m, 1) + pd.offsets.MonthBegin(1)
        rows.append({"stock_id": sid, "revenue_year": y, "revenue_month": m, "revenue": v,
                     "available_date": nxt + pd.Timedelta(days=10)})
    return pd.DataFrame(rows)


def main() -> int:
    fails: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        if not cond:
            fails.append(f"{label} {detail}")

    # 1) 年增率：今年每月 120、去年每月 100 → 3 個月年增率 20%、持續性 6
    months = [(2019, m) for m in range(1, 13)] + [(2020, m) for m in range(1, 13)]
    r = fm.revenue_signals(_rev("A", months, [100.0] * 12 + [120.0] * 12))
    last = r.sort_values("p").iloc[-1]
    check("3 個月年增率", abs(last["rev_yoy3"] - 0.2) < 1e-12, f"{last['rev_yoy3']}")
    check("持續性", last["rev_persist6"] == 6, f"{last['rev_persist6']}")
    check("可用日", str(last["available_date"].date()) == "2021-01-11", f"{last['available_date']}")

    # 2) 缺月：去掉 2020-11 → 包含缺月的 3 個月視窗與 6 個月視窗都必須是 NaN，不能跨月拼湊
    keep = [i for i, mm in enumerate(months) if mm != (2020, 11)]
    r = fm.revenue_signals(_rev("B", [months[i] for i in keep],
                                [([100.0] * 12 + [120.0] * 12)[i] for i in keep]))
    dec = r[r["p"] == 2020 * 12 + 11].iloc[0]
    check("缺月不拼湊（年增）", pd.isna(dec["rev_yoy3"]), f"{dec['rev_yoy3']}")
    check("缺月不拼湊（持續性）", pd.isna(dec["rev_persist6"]), f"{dec['rev_persist6']}")

    # 3) 年增率上限
    r = fm.revenue_signals(_rev("C", months, [1.0] * 12 + [1000.0] * 12))
    check("年增率上限", r["rev_yoy3"].max() == fm.YOY_CAP, f"{r['rev_yoy3'].max()}")

    # 4) 趨勢濾網與篩選
    df = pd.DataFrame({
        "stock_id": ["1", "2", "3"], "industry": ["x", "y", "z"], "ni_ttm": [1.0, 1.0, -1.0],
        "rev_yoy3": [0.3, 0.5, 0.9], "rev_persist6": [6.0, 3.0, 6.0], "trend": [True, False, True],
    })
    p = sm.MomentumParams()
    check("篩選（虧損、趨勢）", sm.screen(df, p)["stock_id"].tolist() == ["1"], "")
    p2 = sm.MomentumParams(use_trend=False)
    check("可關閉趨勢濾網", sorted(sm.screen(df, p2)["stock_id"]) == ["1", "2"], "")

    # 5) 波動度控管：組合年化波動 ~48% → 曝險 = 12% / 48% ≈ 25%；低波動時上限 80%
    rng = np.random.default_rng(0)
    names = [f"{1000 + i}" for i in range(20)]
    common = rng.normal(0, 0.03, 60)
    hi = pd.DataFrame({s: common for s in names})
    lo = hi * 0.05
    sc = sm.score(pd.DataFrame({"stock_id": names, "industry": [f"i{i}" for i in range(20)],
                                "rev_yoy3": np.linspace(1, 0, 20), "rev_persist6": 6.0}),
                  ["rev_yoy3", "rev_persist6"])
    w_hi = sum(sm.target_weights(sc, set(), False, hi, p).values())
    w_lo = sum(sm.target_weights(sc, set(), False, lo, p).values())
    vol = common.std(ddof=1) * np.sqrt(252)
    check("高波動降曝險", abs(w_hi - 0.12 / vol) < 1e-9, f"{w_hi:.3f} vs {0.12 / vol:.3f}")
    check("低波動封頂 80%", abs(w_lo - 0.80) < 1e-9, f"{w_lo:.3f}")
    w_bear = sum(sm.target_weights(sc, set(), True, lo, p).values())
    check("空頭上限 40%", abs(w_bear - 0.40) < 1e-9, f"{w_bear:.3f}")

    # 6) 固定比例組合
    a = pd.Series([1.0, 1.1, 1.21], index=["d1", "d2", "d3"])
    b = pd.Series([1.0, 1.0, 1.0], index=["d1", "d2", "d3"])
    bl = runs.blend([a, b], [0.5, 0.5])
    check("50/50 組合", abs(bl.iloc[-1] - 1.05 ** 2) < 1e-12, f"{bl.iloc[-1]}")

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print("全部動能軌斷言通過 —— 年增率、持續性、缺月、上限、趨勢濾網、波動度控管、空頭上限、組合。")
    return 0


def test_momentum_synthetic():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
