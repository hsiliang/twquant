"""Paper Trading 帳本的合成斷言 —— 不需網路與資料湖。

核心：以同一組價格與目標權重「重播」帳本，淨值必須與回測引擎逐日一致。
若不一致，代表實盤帳本與回測用的是不同的成交或成本邏輯，回測結果就無法代表實盤。
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.backtest import engine
from twquant.data import calendar
from twquant.paper.ledger import Ledger

DAYS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-01-05", periods=60)]


def _panel() -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(3)
    ids = ["1101", "2330", "2454", "3008", "9999"]
    close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.01, (60, 5)), axis=0), index=DAYS, columns=ids)
    opn = close.shift(1).fillna(100) * (1 + rng.normal(0, 0.003, (60, 5)))
    close.loc[DAYS[45]:, "9999"] = np.nan                  # 9999 在第 45 天後下市
    opn.loc[DAYS[45]:, "9999"] = np.nan
    close.loc[DAYS[20], "2454"] = np.nan                   # 2454 第 20 天停牌（剛好是換股執行日）
    opn.loc[DAYS[20], "2454"] = np.nan
    adj = pd.DataFrame(1.0, index=DAYS, columns=ids)
    adj.loc[DAYS[30], "2330"] = 1.03                       # 2330 除息
    close.loc[DAYS[30]:, "2330"] /= 1.03
    opn.loc[DAYS[30]:, "2330"] /= 1.03
    return {"open": opn, "close": close, "adj": adj}


def main() -> int:
    fails: list[str] = []

    def check(label, cond, detail=""):
        if not cond:
            fails.append(f"{label} {detail}")

    p = _panel()
    signals = [DAYS[i] for i in (0, 19, 39)]
    plans = {DAYS[0]: {"1101": .3, "2454": .3, "9999": .3},
             DAYS[19]: {"2330": .4, "2454": .2, "9999": .3},
             DAYS[39]: {"1101": .25, "2330": .25, "3008": .2, "9999": .2}}
    tf = lambda d, cur: plans[d]  # noqa: E731
    ref = engine.run(p, signals, tf, start=DAYS[0], capital=5_000_000)

    led = Ledger(Path(tempfile.mkdtemp(prefix="ledger_")))
    led.open(DAYS[0], 5_000_000, {"s": 1.0})
    last_px = p["close"].apply(lambda s: s.last_valid_index())
    lc = p["close"].ffill()
    for i, d in enumerate(DAYS):
        gone = {s for s in led.state.sleeves["s"].shares if d > last_px[s]}
        led.step(d, p["open"].loc[d], lc.loc[d], lc.loc[DAYS[i - 1]] if i else None, p["adj"].loc[d], gone)
        if d in plans:
            led.set_orders("s", d, plans[d], "test")
    nav = led.nav().set_index("date")["nav"]
    diff = float((nav - ref.nav.reindex(nav.index)).abs().max())
    check("帳本重播 = 回測引擎", diff < 0.05, f"最大差異 {diff:.4f} 元")
    tr = pd.read_csv(led.root / "trades.csv", dtype={"stock_id": str})
    check("停牌日無 2454 成交", tr[(tr["date"] == DAYS[20]) & (tr["stock_id"] == "2454")].empty)
    dl = tr[tr["side"] == "delist"]
    check("下市轉現金", len(dl) == 1 and dl["stock_id"].iloc[0] == "9999", f"{dl.to_dict('records')}")

    # 同一訊號日不重複下單；已記帳日期不可重跑
    check("不重複下單", led.set_orders("s", DAYS[39], plans[DAYS[39]], "test") is False)
    try:
        led.step(DAYS[-1], p["open"].loc[DAYS[-1]], lc.loc[DAYS[-1]], lc.loc[DAYS[-2]], p["adj"].loc[DAYS[-1]], set())
        fails.append("重複記帳未被拒絕")
    except ValueError:
        pass
    # 帳本重新載入後狀態一致
    again = Ledger(led.root)
    check("狀態可重新載入", again.state.last_date == DAYS[-1]
          and abs(sum(again.state.sleeves["s"].shares.values()) - sum(led.state.sleeves["s"].shares.values())) < 1e-9)
    try:
        again.open(DAYS[0], 1, {"s": 1.0})
        fails.append("重新開帳未被拒絕")
    except RuntimeError:
        pass

    # 定期定額帳戶：開帳日不交易（避免用開帳前的開盤價成交）；每月轉入後當日開盤買入、只買整數股
    led2 = Ledger(Path(tempfile.mkdtemp(prefix="ledger_dca_")))
    led2.open(DAYS[0], 10_000, {"core": 1.0})
    led2.state.sleeves["core"].standing_target = {"1101": 1.0}
    c1 = engine.Costs(0.001425, 0.6, 1.0, 0.003, 30)
    for i, d in enumerate(DAYS[:25]):
        fl = {"core": 5_000.0} if i == 21 else None
        led2.step(d, p["open"].loc[d], lc.loc[d], lc.loc[DAYS[i - 1]] if i else None, p["adj"].loc[d], set(),
                  costs=c1, flows=fl, whole_shares=True)
    tr2 = pd.read_csv(led2.root / "trades.csv", dtype={"stock_id": str})
    buys = tr2[tr2["side"] == "buy"]
    check("開帳日不交易", DAYS[0] not in set(buys["date"]), f"{buys['date'].tolist()}")
    check("定期定額：開帳隔日與轉入日買入", set(buys["date"]) == {DAYS[1], DAYS[21]}, f"{buys['date'].tolist()}")
    q = led2.state.sleeves["core"].shares["1101"]
    check("只買整數股", q == int(q), f"{q}")
    check("累計投入", led2.state.sleeves["core"].contributed == 15_000, f"{led2.state.sleeves['core'].contributed}")

    # 開休市日曆
    closed = {"2026-09-25", "2026-09-28"}
    ltd = calendar.last_trading_day_of_month(date(2026, 9, 1), closed)
    check("月底最後交易日（遇假日往前）", ltd == date(2026, 9, 30), f"{ltd}")
    check("下一交易日（跳過週末與假日）", calendar.next_trading_day(date(2026, 9, 24), closed) == date(2026, 9, 29))
    check("最近交易日", calendar.latest_trading_day(date(2026, 9, 27), closed) == date(2026, 9, 24))

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print(f"全部帳本斷言通過 —— 重播與回測一致（最大差異 {diff:.6f} 元）、停牌、除息、下市、防重複、日曆。")
    return 0


def test_paper():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
