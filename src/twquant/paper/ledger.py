"""Paper Trading 帳本（規格見 docs/phase5-paper-spec.md §2）。

每個 sleeve（價值軌、動能軌）是獨立帳戶。每日 step() 的順序與回測引擎完全相同，
並直接呼叫引擎的 apply_events / liquidate_delisted / rebalance / mark_to_market：
  1. 公司事件調整股數   2. 下市轉現金   3. 待執行訂單以今日開盤成交   4. 收盤計值
訂單由 set_orders() 在訊號日晚間寫入，只會在「之後」的交易日執行。
"""
from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

from ..backtest import engine
from ..settings import DATA_DIR

LEDGER_DIR = DATA_DIR / "ledger"


@dataclass
class Sleeve:
    cash: float
    shares: dict[str, float] = field(default_factory=dict)
    pending: dict | None = None          # {"signal_date": str, "target": {sid: weight}, "source": str}
    standing_target: dict | None = None  # 定期定額帳戶（例如 {"006208": 1.0}）：有新資金就在當日開盤買入
    contributed: float = 0.0             # 累計投入（起始資金＋每月轉入）


@dataclass
class State:
    start_date: str
    last_date: str | None
    sleeves: dict[str, Sleeve]
    orders_from: dict[str, str] = field(default_factory=dict)   # sleeve → 已下單的訊號日（避免重複下單）


class Ledger:
    def __init__(self, root: Path = LEDGER_DIR):
        self.root = root
        self.state_path = root / "state.json"
        self.state: State | None = None
        if self.state_path.exists():
            d = json.loads(self.state_path.read_text(encoding="utf-8"))
            d["sleeves"] = {k: Sleeve(**v) for k, v in d["sleeves"].items()}
            self.state = State(**d)

    # ── 建帳與存檔 ────────────────────────────────────────────────────────────
    def open(self, start_date: str, capital: float, sleeves: dict[str, float]) -> None:
        if self.state is not None:
            raise RuntimeError("帳本已存在；不可重新開帳（會覆蓋交易紀錄）")
        self.state = State(start_date, None, {k: Sleeve(cash=capital * w, contributed=capital * w)
                                               for k, w in sleeves.items()})
        self.save()

    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self.state), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.state_path)

    def _append(self, name: str, rows: list[dict]) -> None:
        if not rows:
            return
        p = self.root / name
        new = not p.exists()
        with p.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            if new:
                w.writeheader()
            w.writerows(rows)

    # ── 下單與每日推進 ────────────────────────────────────────────────────────
    def set_orders(self, sleeve: str, signal_date: str, target: dict[str, float], source: str) -> bool:
        """寫入待執行訂單；同一個訊號日只下一次單。回傳是否有新下單。"""
        st = self.state
        if st.orders_from.get(sleeve) == signal_date:
            return False
        st.sleeves[sleeve].pending = {"signal_date": signal_date, "target": target, "source": source}
        st.orders_from[sleeve] = signal_date
        return True

    def step(self, d: str, open_row: pd.Series, close_row: pd.Series, mark_row: pd.Series | None,
             adj_row: pd.Series, delisted: set[str], costs: engine.Costs | None = None,
             min_trade_frac: float = 0.01, flows: dict[str, float] | None = None,
             whole_shares: bool = False) -> dict[str, float]:
        """推進一個交易日。close_row 與 mark_row 需已 ffill（停牌股沿用最後收盤價）。

        flows：{帳戶: 金額}，當日開盤前入帳（每月轉入）。
        """
        st = self.state
        if st.last_date is not None and d <= st.last_date:
            raise ValueError(f"{d} 已記帳（最後記帳日 {st.last_date}）")
        costs = costs or engine.Costs.from_config()
        navs, trades, navrows = {}, [], []
        flows = flows or {}
        for name, sl in st.sleeves.items():
            if flows.get(name):
                sl.cash += flows[name]
                sl.contributed += flows[name]
                trades.append({"date": d, "stock_id": "現金", "side": "deposit", "notional": flows[name],
                               "cost": 0.0, "sleeve": name})
            engine.apply_events(sl.shares, adj_row)
            sl.cash, t, _ = engine.liquidate_delisted(sl.shares, sl.cash, d, delisted, mark_row, costs)
            trades += [{**x, "sleeve": name} for x in t]
            mark = mark_row if mark_row is not None else close_row
            if sl.pending and d > sl.pending["signal_date"]:
                sl.cash, t, _, _ = engine.rebalance(sl.shares, sl.cash, sl.pending["target"], open_row,
                                                    mark, d, costs, min_trade_frac, whole_shares)
                trades += [{**x, "sleeve": name, "signal_date": sl.pending["signal_date"]} for x in t]
                sl.pending = None
            elif sl.standing_target and sl.cash > 0 and d > st.start_date and (flows.get(name) or not sl.shares):
                # 開帳日不交易：開帳發生在當日收盤後，不能回頭用當日開盤價成交。
                # 定期定額：只在「有新資金」（或尚未建倉）的那天開盤買入 —— 零頭留到下個月一起買，
                # 不每天用零錢下小單。金額買不起 1 股時 rebalance 會自動略過。
                sl.cash, t, _, _ = engine.rebalance(sl.shares, sl.cash, sl.standing_target, open_row,
                                                    mark, d, costs, 0.0, whole_shares)
                trades += [{**x, "sleeve": name, "signal_date": "定期定額"} for x in t]
            nav = engine.mark_to_market(sl.shares, sl.cash, close_row)
            navs[name] = nav
            navrows.append({"date": d, "sleeve": name, "nav": round(nav, 2), "cash": round(sl.cash, 2),
                            "positions": len(sl.shares), "exposure": round(1 - sl.cash / nav, 4) if nav else 0,
                            "contributed": round(sl.contributed, 2)})
        st.last_date = d
        self._append("nav.csv", navrows)
        self._append("trades.csv", [{"date": x["date"], "sleeve": x["sleeve"], "stock_id": x["stock_id"],
                                     "side": x["side"], "notional": round(x["notional"], 2),
                                     "cost": round(x["cost"], 2), "signal_date": x.get("signal_date", "")}
                                    for x in trades])
        self.save()
        return navs

    def nav(self) -> pd.DataFrame:
        p = self.root / "nav.csv"
        return pd.read_csv(p, dtype={"date": str}) if p.exists() else pd.DataFrame()
