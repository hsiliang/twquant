"""Walk-forward 訓練（規格見 docs/phase3-ml-spec.md §4–5）。

每年 1 月重訓、擴張窗。切分規則：
  訓練樣本的標籤結束日 ≤ 測試期第一個訊號日（purge），再移除測試期前 EMBARGO 個訊號日（embargo）。
  提前停止的驗證集 = 訓練窗最後 VALID_DATES 個訊號日，與其前方的訓練集之間同樣 purge ＋ embargo。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import lightgbm as lgb
import numpy as np
import pandas as pd

PARAMS = {
    "objective": "lambdarank", "metric": "ndcg", "eval_at": [20],
    "learning_rate": 0.03, "num_leaves": 15, "min_data_in_leaf": 100,
    "feature_fraction": 0.8, "bagging_fraction": 0.8, "bagging_freq": 1,
    "lambda_l2": 1.0, "verbose": -1, "num_threads": 4, "deterministic": True,
}
MAX_ROUNDS, PATIENCE = 500, 50
EMBARGO = 1
VALID_DATES = 12
SEEDS = (11, 23, 37, 41, 53)


@dataclass
class Fold:
    test_year: int
    train_dates: list[str]
    valid_dates: list[str]
    test_dates: list[str]


@dataclass
class WFResult:
    pred: pd.DataFrame                       # date, stock_id, score, score_s{seed}
    importance: pd.DataFrame                 # test_year × feature（gain，seed 平均）
    folds: list[Fold] = field(default_factory=list)
    best_iter: dict[int, list[int]] = field(default_factory=dict)


def _clean(dates: list[str], label_end: dict[str, str], boundary: str) -> list[str]:
    """purge：標籤結束日 ≤ boundary；embargo：再丟掉最後 EMBARGO 個日期。"""
    kept = [d for d in dates if d < boundary and label_end.get(d) is not None and label_end[d] <= boundary]
    return kept[:-EMBARGO] if EMBARGO and len(kept) > EMBARGO else kept


def make_folds(dates: list[str], label_end: dict[str, str], first_year: int, train_start: str) -> list[Fold]:
    dates = sorted(dates)
    folds = []
    for y in range(first_year, int(dates[-1][:4]) + 1):
        test = [d for d in dates if d[:4] == str(y)]
        if not test:
            continue
        pool = _clean([d for d in dates if d >= train_start], label_end, test[0])
        if len(pool) <= VALID_DATES + EMBARGO + 12:
            continue
        valid = pool[-VALID_DATES:]
        train = _clean(pool[:-VALID_DATES], label_end, valid[0])
        folds.append(Fold(y, train, valid, test))
    return folds


def _dataset(df: pd.DataFrame, feats: list[str]) -> lgb.Dataset:
    d = df.sort_values(["date", "stock_id"])
    return lgb.Dataset(d[feats].to_numpy(float), d["label"].to_numpy(int),
                       group=d.groupby("date", sort=True).size().to_numpy(), free_raw_data=False)


def run(panel: pd.DataFrame, feats: list[str], first_year: int, train_start: str,
        seeds: tuple[int, ...] = SEEDS) -> WFResult:
    """panel：已轉百分位的特徵＋ label（0–9）＋ label_end。"""
    label_end = panel.drop_duplicates("date").set_index("date")["label_end"].to_dict()
    label_end = {d: e for d, e in label_end.items() if isinstance(e, str)}
    folds = make_folds(sorted(panel["date"].unique()), label_end, first_year, train_start)
    preds, imps, best = [], [], {}
    for f in folds:
        tr = panel[panel["date"].isin(f.train_dates) & panel["label"].notna()]
        va = panel[panel["date"].isin(f.valid_dates) & panel["label"].notna()]
        te = panel[panel["date"].isin(f.test_dates)].sort_values(["date", "stock_id"]).copy()
        dtr, dva = _dataset(tr, feats), _dataset(va, feats)
        scores, gains, best[f.test_year] = [], [], []
        for s in seeds:
            m = lgb.train({**PARAMS, "seed": s}, dtr, MAX_ROUNDS, valid_sets=[dva],
                          callbacks=[lgb.early_stopping(PATIENCE, verbose=False)])
            raw = pd.Series(m.predict(te[feats].to_numpy(float), num_iteration=m.best_iteration), index=te.index)
            te[f"score_s{s}"] = raw.groupby(te["date"]).rank(pct=True)   # 各 seed 先轉百分位再平均
            scores.append(f"score_s{s}")
            gains.append(m.feature_importance("gain"))
            best[f.test_year].append(m.best_iteration)
        te["score"] = te[scores].mean(axis=1)
        preds.append(te[["date", "stock_id", "score", *scores]])
        imps.append(pd.Series(np.mean(gains, axis=0), index=feats, name=f.test_year))
    return WFResult(pd.concat(preds, ignore_index=True), pd.DataFrame(imps), folds, best)
