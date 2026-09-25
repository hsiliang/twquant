"""逐日回測引擎（規格見 docs/phase2-value-spec.md §5）。

每個交易日的順序：
  1. 除權息／減資事件：持股數 × adj（總報酬再投入）
  2. 下市處理：已過最後報價日的持股，以最後收盤價扣賣出成本後轉現金
  3. 若昨天是訊號日 → 以「今天開盤價」執行換股（先賣後買）
  4. 以今天收盤價計值（無成交者沿用前值）

訊號在 t 日收盤後產生、t+1 日開盤成交，引擎結構上不可能用到 t+1 的資訊。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..settings import universe_config


@dataclass
class Costs:
    fee_rate: float
    fee_discount: float
    fee_minimum: float
    tax_rate_sell: float
    slippage_bps: float

    @classmethod
    def from_config(cls) -> Costs:
        c = universe_config()["transaction_cost"]
        return cls(c["fee_rate"], c["fee_discount"], c["fee_minimum"],
                   c["tax_rate_sell"], c["slippage_bps"])

    def fee(self, notional: float) -> float:
        return max(self.fee_minimum, notional * self.fee_rate * self.fee_discount)


@dataclass
class Result:
    nav: pd.Series            # 每日收盤淨值（含當日轉入的資金）
    trades: pd.DataFrame      # 每筆成交
    holdings: pd.DataFrame    # 每個換股日執行後的持股權重
    costs_total: float


# 目標權重函式：(訊號日, 目前持股集合) → {stock_id: weight}
TargetFn = Callable[[str, set[str]], dict[str, float]]


# ── 單日操作（回測引擎與 Paper Trading 帳本共用，確保兩者的成交與成本完全一致）────────

def apply_events(shares: dict[str, float], adj_row: pd.Series) -> None:
    """除權息／減資：持股數 × adj（總報酬再投入）。"""
    for s in list(shares):
        f = adj_row.get(s, 1.0)
        if f != 1.0 and not np.isnan(f):
            shares[s] *= f


def liquidate_delisted(shares: dict[str, float], cash: float, d: str, delisted: set[str],
                       last_price: pd.Series, costs: Costs) -> tuple[float, list[dict], float]:
    """delisted 中的持股，以最後收盤價（last_price，已 ffill）扣賣出成本後轉現金。

    回測：delisted = 已過最後報價日者（由價格資料推得）。
    實盤：delisted = TWSE 下市清單中的持股 —— 不能用「今天沒報價」判斷，否則會把停牌股當成下市。
    """
    trades, cost = [], 0.0
    for s in [x for x in shares if x in delisted]:
        px = last_price[s]
        notional = shares.pop(s) * px
        c = costs.fee(notional) + notional * costs.tax_rate_sell
        cash += notional - c
        cost += c
        trades.append({"date": d, "stock_id": s, "side": "delist", "notional": notional, "cost": c})
    return cash, trades, cost


def rebalance(shares: dict[str, float], cash: float, target: dict[str, float], px_now: pd.Series,
              mark: pd.Series, d: str, costs: Costs, min_trade_frac: float = 0.01,
              whole_shares: bool = False) -> tuple[float, list[dict], float, dict]:
    """以 px_now（當日開盤價）換股到 target；先賣後買，現金不足時等比例縮減。

    今天沒有開盤價（停牌）的持股以 mark（前一日收盤）計值，但今天不可交易。
    回傳 (cash, trades, 成本, 換股後權重快照)。
    """
    slip = costs.slippage_bps / 1e4
    trades, cost = [], 0.0
    V = cash + sum(q * (px_now.get(s) if not np.isnan(px_now.get(s, np.nan)) else mark.get(s, 0.0))
                   for s, q in shares.items())
    diffs = {}
    for s in set(shares) | set(target):
        if np.isnan(px_now.get(s, np.nan)):
            continue
        cur = shares.get(s, 0.0) * px_now[s]
        diffs[s] = target.get(s, 0.0) * V - cur
    # 先賣
    for s, dv in sorted(diffs.items(), key=lambda kv: kv[1]):
        if dv >= 0:
            continue
        full_exit = target.get(s, 0.0) == 0.0
        if not full_exit and -dv < min_trade_frac * V:
            continue
        px = px_now[s] * (1 - slip)
        q = shares[s] if full_exit else min(shares[s], -dv / px_now[s])
        if whole_shares and not full_exit:
            q = float(int(q))                    # 台股最小單位 1 股（盤中零股）
            if q <= 0:
                continue
        notional = q * px
        c = costs.fee(notional) + notional * costs.tax_rate_sell
        shares[s] -= q
        if shares[s] <= 1e-9:
            shares.pop(s)
        cash += notional - c
        cost += c + q * px_now[s] * slip
        trades.append({"date": d, "stock_id": s, "side": "sell", "notional": notional, "cost": c})
    # 再買（現金不足時等比例縮減）
    buys = {s: dv for s, dv in diffs.items() if dv > 0 and
            (s not in shares or dv >= min_trade_frac * V)}
    need = sum(buys.values())
    scale = min(1.0, cash / (need * (1 + slip + costs.fee_rate * costs.fee_discount) + 1e-9)) if need else 0
    for s, dv in buys.items():
        budget = dv * scale
        if budget <= costs.fee_minimum * 10:
            continue
        px = px_now[s] * (1 + slip)
        c = costs.fee(budget)
        q = (budget - c) / px
        if whole_shares:
            q = float(int(q))                    # 買不起 1 股就不買，錢留在現金
            if q <= 0:
                continue
            c = costs.fee(q * px)
            budget = q * px + c
        shares[s] = shares.get(s, 0.0) + q
        cash -= budget
        cost += c + q * px_now[s] * slip
        trades.append({"date": d, "stock_id": s, "side": "buy", "notional": budget - c, "cost": c})
    snap = {"date": d, **{s: q * px_now.get(s, np.nan) / V for s, q in shares.items()}}
    return cash, trades, cost, snap


def mark_to_market(shares: dict[str, float], cash: float, close: pd.Series) -> float:
    return cash + sum(q * close.get(s, np.nan) for s, q in shares.items()
                      if not np.isnan(close.get(s, np.nan)))


def run(panel: dict[str, pd.DataFrame], signal_dates: list[str], target_fn: TargetFn,
        start: str, capital: float = 10_000_000, costs: Costs | None = None,
        min_trade_frac: float = 0.01, contributions: dict[str, float] | None = None,
        whole_shares: bool = False) -> Result:
    """contributions：{交易日: 金額} —— 當日開盤前入帳（模擬每月發薪後轉入），於下一次換股時投入。"""
    costs = costs or Costs.from_config()
    opn, cls, adj = panel["open"], panel["close"], panel["adj"]
    days = [d for d in cls.index if d >= start]
    last_px_day = cls.apply(lambda s: s.last_valid_index())
    last_close = cls.ffill()
    signals = set(signal_dates)

    cash = capital
    shares: dict[str, float] = {}
    nav, trades, snaps = {}, [], []
    cost_total = 0.0
    pending: str | None = None

    flows = contributions or {}
    for i, d in enumerate(days):
        cash += flows.get(d, 0.0)                                              # 0) 定期轉入
        apply_events(shares, adj.loc[d])                                       # 1) 公司事件
        gone = {s for s in shares if d > last_px_day[s]}                       # 2) 下市
        cash, t, c = liquidate_delisted(shares, cash, d, gone, last_close.loc[days[i - 1]] if i else None, costs)
        trades += t
        cost_total += c
        if pending is not None:                                                # 3) 昨天的訊號，今天開盤成交
            target = target_fn(pending, set(shares))
            cash, t, c, snap = rebalance(shares, cash, target, opn.loc[d], last_close.loc[days[i - 1]],
                                         d, costs, min_trade_frac, whole_shares)
            trades += t
            cost_total += c
            snaps.append(snap)
            pending = None
        nav[d] = mark_to_market(shares, cash, last_close.loc[d])               # 4) 收盤計值
        if d in signals:
            pending = d

    return Result(
        nav=pd.Series(nav, name="nav"),
        trades=pd.DataFrame(trades),
        holdings=pd.DataFrame(snaps).set_index("date") if snaps else pd.DataFrame(),
        costs_total=cost_total,
    )
