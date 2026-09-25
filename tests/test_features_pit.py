"""公告延遲（前視偏差）斷言 —— 不需網路，只讀 config/datasets.yaml。

核心斷言：期末日為 2026-06-30 的財報，8/13 不可見、8/14 才可見。
若這條失敗，所有用到基本面的回測都在偷看答案。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.features import pit

FIN = "2881"


def _avail(name: str, rows: list[dict]) -> list[str]:
    df = pit.with_available_date(name, pd.DataFrame(rows), financial_ids={FIN})
    return df["available_date"].dt.strftime("%Y-%m-%d").tolist()


def main() -> int:
    fails: list[str] = []

    def expect(label: str, got, want) -> None:
        if got != want:
            fails.append(f"{label}：得到 {got}，預期 {want}")

    # 1) 財報：Q1–Q3 +45、Q4 +90、金融業季報 +62（年報仍 +90）
    expect("一般公司財報", _avail("income_statement", [
        {"date": "2026-03-31", "stock_id": "2330"},
        {"date": "2026-06-30", "stock_id": "2330"},
        {"date": "2025-09-30", "stock_id": "2330"},
        {"date": "2025-12-31", "stock_id": "2330"},
    ]), ["2026-05-15", "2026-08-14", "2025-11-14", "2026-03-31"])
    expect("金融業財報", _avail("balance_sheet", [
        {"date": "2026-06-30", "stock_id": FIN},
        {"date": "2025-12-31", "stock_id": FIN},
    ]), ["2026-08-31", "2026-03-31"])

    # 2) 月營收：date 已是次月 1 日
    expect("月營收", _avail("month_revenue", [{"date": "2026-09-01", "stock_id": "2330"}]),
           ["2026-09-11"])

    # 3) 股利：用公告日，不用 date；公告日缺漏時退回 date
    expect("股利", _avail("dividend", [
        {"date": "2026-06-17", "stock_id": "2330", "AnnouncementDate": "2026-05-27"},
        {"date": "2026-06-17", "stock_id": "2317", "AnnouncementDate": ""},
    ]), ["2026-05-27", "2026-06-17"])

    # 4) asof 合併：8/13 只能看到 Q1、8/14 起才看到 Q2
    feats = pit.with_available_date("income_statement", pd.DataFrame([
        {"date": "2026-03-31", "stock_id": "2330", "eps": 1.0},
        {"date": "2026-06-30", "stock_id": "2330", "eps": 2.0},
    ]), financial_ids=set())
    panel = pd.DataFrame({"stock_id": "2330",
                          "date": ["2026-05-14", "2026-05-15", "2026-08-13", "2026-08-14"]})
    got = pit.asof_attach(panel, feats, ["eps"])["eps"].tolist()
    expect("asof 合併", [None if pd.isna(x) else x for x in got], [None, 1.0, 1.0, 2.0])

    # 5) 防呆：沒有 available_date 的特徵、或偷看的合併結果，必須拒絕
    try:
        pit.asof_attach(panel, feats.drop(columns="available_date"), ["eps"])
        fails.append("缺 available_date 的特徵未被拒絕")
    except pit.LookaheadError:
        pass
    try:
        pit.assert_no_lookahead(pd.DataFrame({"date": ["2026-07-01"],
                                              "available_date": ["2026-08-14"]}))
        fails.append("偷看的資料未被攔下")
    except pit.LookaheadError:
        pass
    try:
        pit.with_available_date("price", pd.DataFrame({"date": ["2026-01-02"], "stock_id": ["2330"]}))
        fails.append("無延遲規則的資料集未被拒絕")
    except ValueError:
        pass

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print("全部 5 組公告延遲斷言通過 —— 特徵層不會用到當時尚未公告的基本面。")
    return 0


def test_features_pit():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
