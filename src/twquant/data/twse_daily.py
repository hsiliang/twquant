"""TWSE 全市場單日端點 → FinMind 相同欄位格式（每日更新用）。

為什麼不用 FinMind 做日更：免費層只能逐股查詢，1,259 檔 × 10 資料集 ≈ 每天 12,590 requests
（約 23 小時）。TWSE 官方端點一次回傳全市場，每個資料集每天 1 request。FinMind 只留給歷史回補。

每個函式都輸出與 FinMind 完全相同的欄位名稱與單位，下游（lake、pit_universe、features）不需任何修改。
對應關係以 scripts/verify_twse_daily.py 對同一天的 FinMind 資料逐欄比對驗證。
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date

import numpy as np
import pandas as pd
import requests

log = logging.getLogger(__name__)

RWD = "https://www.twse.com.tw/rwd/zh/"
OPENAPI = "https://openapi.twse.com.tw/v1/"
MIN_INTERVAL = 3.0   # TWSE 對短時間大量請求會暫時封鎖 IP；保守每 3 秒 1 次


class TwseClient:
    def __init__(self, min_interval: float = MIN_INTERVAL, retries: int = 4):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0 (twquant daily update)"
        self.min_interval = min_interval
        self.retries = retries
        self._last = 0.0

    def _get(self, url: str, params: dict | None = None):
        for attempt in range(self.retries):
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.s.get(url, params=params, timeout=30)
                r.raise_for_status()
                return r.json()
            except (requests.RequestException, ValueError) as e:
                back = 5 * 2 ** attempt
                if isinstance(e, requests.JSONDecodeError):   # 非 JSON：記下 TWSE 實際回了什麼（維護頁？空白？）
                    e = f"{e}；HTTP {r.status_code}，{len(r.content)} bytes：{r.text[:120]!r}"
                log.warning("TWSE %s 失敗（%s），%ds 後重試", url, e, back)
                time.sleep(back)
        raise RuntimeError(f"TWSE 連續 {self.retries} 次失敗：{url} {params}")

    def rwd(self, path: str, **params) -> dict | None:
        """回傳 JSON；非交易日或查無資料時回傳 None。"""
        d = self._get(RWD + path, {**params, "response": "json"})
        return d if d.get("stat") == "OK" else None

    def openapi(self, path: str) -> list[dict]:
        return self._get(OPENAPI + path)


# ── 解析工具 ────────────────────────────────────────────────────────────────

def num(x) -> float:
    """'1,234.5' → 1234.5；'--'、'-'、''、'N/A' → NaN。"""
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return np.nan


def roc_date(s: str) -> str | None:
    """民國日期 '115/04/10'、'115年09月01日'、'1150917' → '2026-04-10'。"""
    s = str(s).strip()
    m = re.match(r"(\d{2,3})[/年](\d{1,2})[/月](\d{1,2})", s) or re.fullmatch(r"(\d{3})(\d{2})(\d{2})", s)
    if not m:
        return None
    y, mo, d = (int(g) for g in m.groups())
    return f"{y + 1911:04d}-{mo:02d}-{d:02d}"


def _sign(html: str) -> float:
    return 1.0 if "+" in html else -1.0 if "-" in html else 0.0


def _table(payload: dict, contains: str) -> dict | None:
    for t in payload.get("tables", []):
        if contains in (t.get("title") or "") and t.get("data"):
            return t
    return None


# ── 各資料集 ────────────────────────────────────────────────────────────────

def price_and_index(c: TwseClient, d: date) -> dict[str, pd.DataFrame] | None:
    """每日收盤行情（全部，不含權證）＋ 加權指數 ＋ 加權報酬指數。非交易日回傳 None。"""
    p = c.rwd("afterTrading/MI_INDEX", date=d.strftime("%Y%m%d"), type="ALLBUT0999")
    t = _table(p, "每日收盤行情") if p else None
    if t is None:
        return None
    ds = d.isoformat()
    rows = []
    for r in t["data"]:
        close = num(r[8])
        rows.append({
            "date": ds, "stock_id": r[0].strip(),
            "Trading_Volume": int(num(r[2]) or 0), "Trading_money": int(num(r[4]) or 0),
            # 無成交時 TWSE 為 '--'，FinMind 記為 0 —— 下游以 Trading_Volume > 0 過濾
            "open": np.nan_to_num(num(r[5])), "max": np.nan_to_num(num(r[6])),
            "min": np.nan_to_num(num(r[7])), "close": np.nan_to_num(close),
            "spread": _sign(r[9]) * np.nan_to_num(num(r[10])),
            "Trading_turnover": int(num(r[3]) or 0),
        })
    out = {"price": pd.DataFrame(rows)}
    for name, title, label in (("taiex", "價格指數(臺灣證券交易所)", "發行量加權股價指數"),
                               ("taiex_total_return", "報酬指數(臺灣證券交易所)", "發行量加權股價報酬指數")):
        it = _table(p, title)
        row = next((r for r in (it or {}).get("data", []) if r[0] == label), None)
        if row is None:
            raise RuntimeError(f"MI_INDEX 找不到 {label}，頁面格式可能已變更")
        v = num(row[1])
        out[name] = pd.DataFrame([{"date": ds, "stock_id": "TAIEX", "close": v}] if name == "taiex"
                                 else [{"date": ds, "stock_id": "TAIEX", "price": v}])
    return out


def per(c: TwseClient, d: date) -> pd.DataFrame:
    p = c.rwd("afterTrading/BWIBBU_d", date=d.strftime("%Y%m%d"), selectType="ALL")
    if not p:
        return pd.DataFrame()
    f = {k: i for i, k in enumerate(p["fields"])}
    return pd.DataFrame([{
        "date": d.isoformat(), "stock_id": r[f["證券代號"]].strip(),
        "dividend_yield": np.nan_to_num(num(r[f["殖利率(%)"]])),
        "PER": np.nan_to_num(num(r[f["本益比"]])),        # FinMind 以 0.0 表示無本益比（虧損）
        "PBR": np.nan_to_num(num(r[f["股價淨值比"]])),
    } for r in p["data"]])


def shareholding(c: TwseClient, d: date) -> pd.DataFrame:
    p = c.rwd("fund/MI_QFIIS", date=d.strftime("%Y%m%d"), selectType="ALLBUT0999")
    if not p:
        return pd.DataFrame()
    return pd.DataFrame([{
        "date": d.isoformat(), "stock_id": r[0].strip(), "stock_name": r[1].strip(),
        "InternationalCode": r[2].strip(),
        "ForeignInvestmentRemainingShares": int(num(r[4])),
        "ForeignInvestmentShares": int(num(r[5])),
        "ForeignInvestmentRemainRatio": num(r[6]),
        "ForeignInvestmentSharesRatio": num(r[7]),
        "ForeignInvestmentUpperLimitRatio": num(r[8]),
        "ChineseInvestmentUpperLimitRatio": num(r[9]),
        "NumberOfSharesIssued": int(num(r[3])),
        "RecentlyDeclareDate": roc_date(r[11]),
        "note": str(r[10]).strip(),
    } for r in p["data"]])


# T86 欄位 → FinMind name（長格式：每日每法人一列）
T86_MAP = {
    "Foreign_Investor": ("外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)"),
    "Foreign_Dealer_Self": ("外資自營商買進股數", "外資自營商賣出股數"),
    "Investment_Trust": ("投信買進股數", "投信賣出股數"),
    "Dealer_self": ("自營商買進股數(自行買賣)", "自營商賣出股數(自行買賣)"),
    "Dealer_Hedging": ("自營商買進股數(避險)", "自營商賣出股數(避險)"),
}


def inst_investors(c: TwseClient, d: date) -> pd.DataFrame:
    p = c.rwd("fund/T86", date=d.strftime("%Y%m%d"), selectType="ALLBUT0999")
    if not p:
        return pd.DataFrame()
    f = {k: i for i, k in enumerate(p["fields"])}
    rows = []
    for r in p["data"]:
        for name, (b, s) in T86_MAP.items():
            rows.append({"date": d.isoformat(), "stock_id": r[f["證券代號"]].strip(),
                         "buy": int(num(r[f[b]])), "name": name, "sell": int(num(r[f[s]]))})
    return pd.DataFrame(rows)


MARGIN_COLS = ["MarginPurchaseBuy", "MarginPurchaseSell", "MarginPurchaseCashRepayment",
               "MarginPurchaseYesterdayBalance", "MarginPurchaseTodayBalance", "MarginPurchaseLimit",
               "ShortSaleBuy", "ShortSaleSell", "ShortSaleCashRepayment",
               "ShortSaleYesterdayBalance", "ShortSaleTodayBalance", "ShortSaleLimit",
               "OffsetLoanAndShort"]


def margin(c: TwseClient, d: date) -> pd.DataFrame:
    p = c.rwd("marginTrading/MI_MARGN", date=d.strftime("%Y%m%d"), selectType="ALL")
    t = _table(p, "融資融券彙總") if p else None
    if t is None:
        return pd.DataFrame()
    rows = []
    for r in t["data"]:
        row = {"date": d.isoformat(), "stock_id": r[0].strip()}
        row.update({k: int(num(v)) for k, v in zip(MARGIN_COLS, r[2:15], strict=True)})
        row["Note"] = str(r[15]).strip()
        rows.append(row)
    return pd.DataFrame(rows)


def dividend_result(c: TwseClient, start: date, end: date) -> pd.DataFrame:
    """除權息計算結果（區間查詢）。"""
    p = c.rwd("exRight/TWT49U", startDate=start.strftime("%Y%m%d"), endDate=end.strftime("%Y%m%d"))
    if not p:
        return pd.DataFrame()
    f = {k: i for i, k in enumerate(p["fields"])}
    return pd.DataFrame([{
        "date": roc_date(r[f["資料日期"]]), "stock_id": r[f["股票代號"]].strip(),
        "before_price": num(r[f["除權息前收盤價"]]), "after_price": num(r[f["除權息參考價"]]),
        "stock_and_cache_dividend": num(r[f["權值+息值"]]),
        "stock_or_cache_dividend": str(r[f["權/息"]]).strip(),
        "max_price": num(r[f["漲停價格"]]), "min_price": num(r[f["跌停價格"]]),
        "open_price": num(r[f["開盤競價基準"]]), "reference_price": num(r[f["減除股利參考價"]]),
    } for r in p["data"]])


REDUCTION_REASON = {"退還股款": "Cash refund", "彌補虧損": "Making up losses"}


def capital_reduction(c: TwseClient, start: date, end: date) -> pd.DataFrame:
    """減資恢復買賣參考價（區間查詢）。"""
    p = c.rwd("reducation/TWTAUU", startDate=start.strftime("%Y%m%d"), endDate=end.strftime("%Y%m%d"))
    if not p:
        return pd.DataFrame()
    return pd.DataFrame([{
        "date": roc_date(r[0]), "stock_id": r[1].strip(),
        "ClosingPriceonTheLastTradingDay": num(r[3]), "PostReductionReferencePrice": num(r[4]),
        "LimitUp": num(r[5]), "LimitDown": num(r[6]), "OpeningReferencePrice": num(r[7]),
        "ExrightReferencePrice": -1.0 if np.isnan(num(r[8])) else num(r[8]),
        "ReasonforCapitalReduction": REDUCTION_REASON.get(str(r[9]).strip(), str(r[9]).strip()),
    } for r in p["data"]])


def month_revenue(c: TwseClient) -> pd.DataFrame:
    """上市公司最新一個月營收（OpenAPI 只提供最新月份；每日重抓可陸續補齊晚申報者）。

    單位：OpenAPI 為「千元」，FinMind 為「元」→ × 1000。
    date 採 FinMind 慣例 = 營收月份的次月 1 日（見 config/datasets.yaml）。
    """
    rows = []
    for r in c.openapi("opendata/t187ap05_L"):
        ym = str(r["資料年月"])
        y, m = int(ym[:-2]) + 1911, int(ym[-2:])
        nxt = pd.Timestamp(y, m, 1) + pd.offsets.MonthBegin(1)
        rows.append({
            "date": nxt.strftime("%Y-%m-%d"), "stock_id": str(r["公司代號"]).strip(),
            "country": "Taiwan", "revenue": int(num(r["營業收入-當月營收"]) * 1000),
            "revenue_month": m, "revenue_year": y,
            "create_time": roc_date(r["出表日期"]),
        })
    return pd.DataFrame(rows)


DAILY = {"per": per, "shareholding": shareholding, "inst_investors": inst_investors, "margin": margin}
