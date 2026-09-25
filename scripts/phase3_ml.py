#!/usr/bin/env python3
"""Phase 3：LightGBM ＋ walk-forward，與 Phase 2 規則策略同期比較（規格：docs/phase3-ml-spec.md）。

    uv run python scripts/phase3_ml.py

輸出：data/meta/phase3_ml/ 下的 report.md、nav.csv、pred.parquet、importance.csv
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import metrics, report, runs
from twquant.features import ml
from twquant.model import walkforward as wf
from twquant.settings import META_DIR

OUT = META_DIR / "phase3_ml"
FIRST_TEST_YEAR, TRAIN_START = 2016, "2013-05-01"
BASE = "Phase 2 基準：價值 50% ＋ 動能 50%"
ML = "LightGBM（5 seed 平均）"


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    r = run()
    print("\n".join(r["lines"]))
    print(f"\n報告：{OUT / 'report.md'}")
    return 0


def run(m: runs.Market | None = None) -> dict:
    """完整 walk-forward 與同期比較；回傳報告行與關鍵數字（每季研究報告也會呼叫）。"""
    OUT.mkdir(parents=True, exist_ok=True)
    m = m or runs.load_market()
    sig = report.monthly_day_signals(m.tx, "2012-12-01", 11)

    fp = ml.feature_panel(sig, m.ret)
    fp = fp[fp["ni_ttm"] > 0]                                     # 與兩軌相同的底線
    panel = ml.rank_features(fp)
    panel["label"] = ml.decile_label(panel).where(panel["label_end"].notna())
    print(f"特徵面板 {len(panel):,} 列、{panel['date'].nunique()} 個訊號日")

    res = wf.run(panel, ml.FEATURES, FIRST_TEST_YEAR, TRAIN_START)
    pred = res.pred
    pred.to_parquet(OUT / "pred.parquet")
    for f in res.folds:
        print(f"  {f.test_year}：訓練 {len(f.train_dates)} 期（{f.train_dates[0]}~{f.train_dates[-1]}）、"
              f"驗證 {f.valid_dates[0]}~{f.valid_dates[-1]}、best_iter {res.best_iter[f.test_year]}")

    seed_cols = [c for c in pred.columns if c.startswith("score_s")]
    mlres = runs.ml_track(m, pred, fp, ["score", *seed_cols])

    # Phase 2 基準（兩軌全期回測後，截取同一段 OOS）
    val, _, _, _ = runs.value_track(m)
    mom, _, _ = runs.momentum_track(m, {"動能軌": {}})
    start = mlres["score"].nav.index[0]
    cut = lambda s: s[s.index >= start]  # noqa: E731
    navs = {
        ML: cut(mlres["score"].nav),
        BASE: runs.blend([cut(val["價值軌"].nav), cut(mom["動能軌"].nav)], [0.5, 0.5]),
        "Phase 2 價值軌": cut(val["價值軌"].nav),
        "Phase 2 動能軌": cut(mom["動能軌"].nav),
        "基準：加權報酬指數": report.taiex_total_return(start, mlres["score"].nav.index[-1]),
    }
    seed_navs = {c: cut(mlres[c].nav) for c in seed_cols}
    results = {ML: mlres["score"], "Phase 2 價值軌": val["價值軌"], "Phase 2 動能軌": mom["動能軌"]}

    s_ml, s_base = metrics.summarize(navs[ML]), metrics.summarize(navs[BASE])
    target = 1.2 * s_base["sharpe"]
    seed_sh = {c: metrics.summarize(n)["sharpe"] for c, n in seed_navs.items()}
    n_seed_ok = sum(v > target for v in seed_sh.values())
    passed = s_ml["sharpe"] > target and s_ml["MDD"] > -0.25 and n_seed_ok >= 4

    # Rank IC（OOS）
    ev = pred.merge(fp[["date", "stock_id", "fwd_ret"]], on=["date", "stock_id"]).dropna(subset=["fwd_ret"])
    ic = ev.groupby("date").apply(lambda g: g["score"].corr(g["fwd_ret"], method="spearman"), include_groups=False)
    ic_year = ic.groupby(ic.index.str[:4]).agg(["mean", "count"])
    # 各特徵自身的 OOS Rank IC（同期，供比較模型是否優於單一因子）
    feat_ic = {f: ev.merge(panel[["date", "stock_id", f]], on=["date", "stock_id"]).groupby("date")
               .apply(lambda g, f=f: g[f].corr(g["fwd_ret"], method="spearman"), include_groups=False).mean()
               for f in ml.FEATURES}
    imp = (res.importance.T / res.importance.sum(axis=1)).T
    imp.to_csv(OUT / "importance.csv")

    fmt = lambda x: f"{x:.2%}" if isinstance(x, float) and not np.isnan(x) else x  # noqa: E731
    summ = report.summary_table(navs, results)
    lines = [
        "# Phase 3 LightGBM 回測報告", "",
        f"規格：docs/phase3-ml-spec.md；OOS 期間 {start} ~ {navs[ML].index[-1]}（walk-forward，每年重訓）", "",
        "## 總覽（同一段 OOS 期間）", "", report._md(summ), "",
        "## 驗收", "",
        f"- 基準（{BASE}）OOS Sharpe {s_base['sharpe']:.2f} → 門檻 1.2 × = **{target:.2f}**",
        f"- LightGBM OOS Sharpe **{s_ml['sharpe']:.2f}** → {'✅' if s_ml['sharpe'] > target else '❌'}",
        f"- MDD {s_ml['MDD']:.2%} → {'✅' if s_ml['MDD'] > -0.25 else '❌'}",
        f"- 5 個 seed 超過門檻：{n_seed_ok} 個 → {'✅' if n_seed_ok >= 4 else '❌'}"
        f"（各 seed Sharpe：{', '.join(f'{v:.2f}' for v in seed_sh.values())}）",
        f"- **結論：{'通過，採用 LightGBM' if passed else '未通過 → 依 README 回退 Phase 2 規則策略'}**", "",
        "## 分期", "", report._md(metrics.period_table(navs, [("2016-01-01", "2017-12-31"),
                                                            ("2018-01-01", "2022-12-31"),
                                                            ("2023-01-01", "2099-12-31")])), "",
        "## OOS Rank IC（預測分數 vs 實際下月報酬）", "",
        f"- 全期平均 {ic.mean():.4f}、IC > 0 的月份 {(ic > 0).mean():.0%}、IC 資訊比 {ic.mean() / ic.std():.2f}", "",
        ic_year.rename(columns={"mean": "平均 IC", "count": "月數"}).map(
            lambda x: f"{x:.4f}" if isinstance(x, float) else x).to_markdown(), "",
        "## 單一特徵的 OOS Rank IC（同期對照）", "",
        pd.Series(feat_ic).sort_values(ascending=False).map("{:+.4f}".format).to_frame("平均 IC").to_markdown(), "",
        "## 特徵重要度（gain 佔比，各年平均）", "",
        imp.mean().sort_values(ascending=False).map("{:.1%}".format).to_frame("佔比").to_markdown(), "",
        "## 逐年報酬", "",
        pd.DataFrame({k: metrics.yearly_returns(v) for k, v in navs.items()}).map(fmt).to_markdown(),
    ]
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    pd.DataFrame({**navs, **{f"seed {c[7:]}": n for c, n in seed_navs.items()}}).to_csv(OUT / "nav.csv")
    return {"lines": lines, "sharpe_ml": s_ml["sharpe"], "sharpe_base": s_base["sharpe"], "target": target,
            "mdd_ml": s_ml["MDD"], "n_seed_ok": n_seed_ok, "passed": passed, "oos_ic": float(ic.mean()),
            "oos_start": start, "oos_end": navs[ML].index[-1]}


if __name__ == "__main__":
    raise SystemExit(main())
