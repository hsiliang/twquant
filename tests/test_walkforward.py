"""Walk-forward 的合成斷言 —— 不需資料湖。

1. 切分：訓練／驗證的標籤結束日都不超過下一段的起點，且中間至少隔 1 個訊號日（embargo）
2. 雜訊特徵的 OOS Rank IC ≈ 0：若切分洩漏，模型會在雜訊上「學到」東西
3. 真實訊號的 OOS Rank IC 顯著 > 0：模型與管線是通的
4. 固定 seed 可重現
"""
from __future__ import annotations

import sys
from itertools import pairwise
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.model import walkforward as wf


def _panel(signal: float, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = [f"{y}-{m:02d}-11" for y in range(2013, 2019) for m in range(1, 13)]
    nxt = dict(pairwise(dates))
    rows = []
    for d in dates:
        x = rng.normal(size=(120, 3))
        fwd = signal * x[:, 0] + rng.normal(size=120)
        for i in range(120):
            rows.append({"date": d, "stock_id": f"{1000 + i}", "f0": x[i, 0], "f1": x[i, 1], "f2": x[i, 2],
                         "fwd_ret": fwd[i], "label_end": nxt.get(d)})
    df = pd.DataFrame(rows)
    pct = df.groupby("date")["fwd_ret"].rank(pct=True)
    df["label"] = np.floor(pct * 10).clip(0, 9)
    df.loc[df["label_end"].isna(), "label"] = np.nan
    return df


def _oos_ic(res: wf.WFResult, panel: pd.DataFrame) -> float:
    m = res.pred.merge(panel[["date", "stock_id", "fwd_ret"]], on=["date", "stock_id"]).dropna()
    return m.groupby("date").apply(lambda g: g["score"].corr(g["fwd_ret"], method="spearman")).mean()


def main() -> int:
    fails: list[str] = []

    def check(label, cond, detail=""):
        if not cond:
            fails.append(f"{label} {detail}")

    p = _panel(0.0)
    le = p.drop_duplicates("date").set_index("date")["label_end"].dropna().to_dict()
    folds = wf.make_folds(sorted(p["date"].unique()), le, 2016, "2013-01-01")
    check("折數", [f.test_year for f in folds] == [2016, 2017, 2018], f"{[f.test_year for f in folds]}")
    all_dates = sorted(p["date"].unique())
    for f in folds:
        check(f"{f.test_year} 訓練標籤不跨入驗證", max(le[d] for d in f.train_dates) <= f.valid_dates[0], "")
        check(f"{f.test_year} 驗證標籤不跨入測試", max(le[d] for d in f.valid_dates) <= f.test_dates[0], "")
        gap_v = all_dates.index(f.valid_dates[0]) - all_dates.index(f.train_dates[-1])
        gap_t = all_dates.index(f.test_dates[0]) - all_dates.index(f.valid_dates[-1])
        check(f"{f.test_year} embargo", gap_v >= 2 and gap_t >= 2, f"間隔 {gap_v}, {gap_t}")

    feats = ["f0", "f1", "f2"]
    noise = wf.run(p, feats, 2016, "2013-01-01", seeds=(1, 2))
    ic0 = _oos_ic(noise, p)
    check("雜訊特徵 OOS IC ≈ 0", abs(ic0) < 0.03, f"IC = {ic0:.4f}")

    ps = _panel(0.5, seed=1)
    real = wf.run(ps, feats, 2016, "2013-01-01", seeds=(1, 2))
    ic1 = _oos_ic(real, ps)
    check("真實訊號 OOS IC > 0.2", ic1 > 0.2, f"IC = {ic1:.4f}")
    check("特徵重要度指向真訊號", real.importance.mean().idxmax() == "f0", f"{real.importance.mean().to_dict()}")

    again = wf.run(ps, feats, 2016, "2013-01-01", seeds=(1, 2))
    check("固定 seed 可重現", np.allclose(real.pred["score"], again.pred["score"]), "")

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print(f"全部 walk-forward 斷言通過 —— purge／embargo、雜訊 IC {ic0:+.3f}、訊號 IC {ic1:+.3f}、可重現。")
    return 0


def test_walkforward():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
