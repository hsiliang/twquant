"""回測引擎與策略的合成資料斷言 —— 不需網路與資料湖。

每一條都是「會讓回測結果悄悄出錯、卻不會報錯」的地方：
除息沒還原、用訊號日收盤價成交、成本算錯、下市股憑空消失、產業上限失效。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import engine, metrics, prices
from twquant.strategy import value as strat

DAYS = [f"2020-01-{d:02d}" for d in range(1, 11)]
ZERO = engine.Costs(0.0, 1.0, 0.0, 0.0, 0.0)


def _panel(open_: dict, close: dict, adj: dict | None = None) -> dict[str, pd.DataFrame]:
    o = pd.DataFrame(open_, index=DAYS)
    c = pd.DataFrame(close, index=DAYS)
    a = pd.DataFrame(adj or {}, index=DAYS, columns=c.columns).fillna(1.0)
    return {"open": o, "close": c, "adj": a}


def main() -> int:
    fails: list[str] = []

    def check(label: str, cond: bool, detail: str = "") -> None:
        if not cond:
            fails.append(f"{label} {detail}")

    all_in = lambda d, cur: {"A": 1.0}  # noqa: E731

    # 1) 除息：價格 100 → 除息參考價 95（adj = 100/95），總報酬應 ≈ 0 而非 −5%
    px = [100.0] * 5 + [95.0] * 5
    p = _panel({"A": px}, {"A": px}, {"A": {DAYS[5]: 100 / 95}})
    r = engine.run(p, [DAYS[0]], all_in, DAYS[0], capital=1e6, costs=ZERO)
    check("除息還原", abs(r.nav.iloc[-1] / 1e6 - 1) < 1e-9, f"NAV 比 {r.nav.iloc[-1] / 1e6:.4f}")
    ret = prices.adjusted_returns(p["close"], p["adj"])
    check("還原日報酬", abs(ret.loc[DAYS[5], "A"]) < 1e-12, f"{ret.loc[DAYS[5], 'A']}")

    # 2) 成交時點：訊號日收盤 100、次日開盤 110 → 必須以 110 買進
    o = [100.0, 110.0] + [110.0] * 8
    p = _panel({"A": o}, {"A": [100.0] + [110.0] * 9})
    r = engine.run(p, [DAYS[0]], all_in, DAYS[0], capital=1e6, costs=ZERO)
    buy = r.trades[r.trades["side"] == "buy"].iloc[0]
    check("次日開盤成交", buy["date"] == DAYS[1], f"成交日 {buy['date']}")
    check("不以訊號日收盤成交", abs(r.nav.iloc[-1] - 1e6) < 1e-6,
          f"NAV {r.nav.iloc[-1]:.2f}（若以 100 買進會變成 1.1e6）")

    # 3) 成本：買進後全數賣出，扣除額 = 手續費×2 + 證交稅 + 滑價×2
    c = engine.Costs(0.001425, 0.6, 20, 0.003, 30)
    flat = [100.0] * 10
    p = _panel({"A": flat}, {"A": flat})
    tf = lambda d, cur: {"A": 1.0} if d == DAYS[0] else {}  # noqa: E731
    r = engine.run(p, [DAYS[0], DAYS[3]], tf, DAYS[0], capital=1e6, costs=c)
    loss = 1 - r.nav.iloc[-1] / 1e6
    expect = 0.001425 * 0.6 * 2 + 0.003 + 0.003 * 2
    check("交易成本", abs(loss - expect) < 5e-4, f"實際 {loss:.5f} 預期約 {expect:.5f}")
    check("成本統計", abs(r.costs_total / 1e6 - loss) < 5e-4, f"{r.costs_total / 1e6:.5f} vs {loss:.5f}")

    # 4) 下市：B 在第 5 天後無報價 → 以最後收盤價轉現金，不可消失或沿用到永遠
    b = [50.0] * 5 + [np.nan] * 5
    p = _panel({"A": flat, "B": b}, {"A": flat, "B": b})
    tf = lambda d, cur: {"B": 1.0}  # noqa: E731
    r = engine.run(p, [DAYS[0]], tf, DAYS[0], capital=1e6, costs=ZERO)
    check("下市轉現金", (r.trades["side"] == "delist").sum() == 1 and abs(r.nav.iloc[-1] - 1e6) < 1e-6,
          f"NAV {r.nav.iloc[-1]:.2f}")

    # 5) 事件對齊：事件落在停牌日 → 移到下一個交易日
    ev = pd.DataFrame({"stock_id": ["A"], "date": ["2020-01-04"], "adj": [2.0]})
    td = pd.DataFrame({"stock_id": ["A"] * 3, "date": ["2020-01-02", "2020-01-06", "2020-01-07"]})
    al = prices.align_events(ev, td)
    check("事件對齊", al["date"].tolist() == ["2020-01-06"], f"{al['date'].tolist()}")

    # 6) 策略：產業上限 30%（20 檔 → 每產業最多 6 檔）、緩衝續抱
    n = 60
    df = pd.DataFrame({
        "stock_id": [f"{1000 + i}" for i in range(n)],
        "industry": ["半導體"] * 30 + [f"產業{i}" for i in range(30)],
        "PER": np.linspace(5, 50, n), "dividend_yield": np.linspace(8, 1, n),
        "roe_ttm": np.linspace(0.3, 0.05, n), "debt_ratio": np.linspace(0.2, 0.7, n),
        "vol": np.linspace(0.01, 0.04, n), "ni_ttm": 1.0, "is_financial": False,
    })
    sc = strat.score(strat.screen(df), strat.FACTOR_GROUPS)
    P = strat.ValueParams()
    names = strat.select(sc, set(), P)
    semi = sum(1 for s in names if sc.set_index("stock_id").at[s, "industry"] == "半導體")
    check("產業上限", len(names) == 20 and semi == 6, f"持股 {len(names)}、半導體 {semi}")
    rank35 = sc[sc["rank"] == 35]["stock_id"].iloc[0]
    rank45 = sc[sc["rank"] == 45]["stock_id"].iloc[0]
    kept = strat.select(sc, {rank35, rank45}, P)
    check("緩衝續抱", rank35 in kept and rank45 not in kept, "")
    w = strat.target_weights(sc, set(), bear=True, p=P)
    check("空頭曝險", abs(sum(w.values()) - 0.40) < 1e-9, f"{sum(w.values()):.2f}")

    # 7) 指標：MDD 與年化
    nav = pd.Series([100, 120, 90, 130], index=["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06"])
    check("MDD", abs(metrics.summarize(nav)["MDD"] - (-0.25)) < 1e-12, "")

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print("全部回測斷言通過 —— 除息還原、次日開盤成交、成本、下市、事件對齊、產業上限、緩衝、曝險、MDD。")
    return 0


def test_backtest_synthetic():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
