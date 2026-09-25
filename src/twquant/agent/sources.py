"""Layer B 的免費資料來源（規格見 docs/phase4-agent-spec.md §2）。

TWSE OpenAPI 的風險清單與重大訊息都只提供「當下」快照，沒有歷史 ——
因此每日更新時呼叫 snapshot() 並累積存檔（material_info、risk_snapshot）。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import pandas as pd

from ..data.twse_daily import TwseClient, num, roc_date

NEWS_URL = "https://news.google.com/rss/search?q={q}+when:{days}d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"


def _clean(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def material_info(c: TwseClient) -> pd.DataFrame:
    """當日重大訊息（t187ap04_L）。"""
    rows = []
    for r in c.openapi("opendata/t187ap04_L"):
        g = {k.strip(): v for k, v in r.items()}          # 欄名「主旨 」帶尾端空白
        rows.append({
            "date": roc_date(g.get("發言日期")), "time": str(g.get("發言時間", "")).zfill(6),
            "stock_id": str(g.get("公司代號", "")).strip(), "stock_name": _clean(g.get("公司名稱")),
            "subject": _clean(g.get("主旨")), "clause": _clean(g.get("符合條款")),
            "fact_date": roc_date(g.get("事實發生日")), "detail": _clean(g.get("說明"))[:3000],
        })
    return pd.DataFrame(rows)


def _pledge(c: TwseClient) -> list[dict]:
    """董監質押比例：每級一個文字區塊 '3040  遠見  99.36\\r\\n…'。"""
    out = []
    for r in c.openapi("opendata/t187ap09_L"):
        for sid, pct in re.findall(r"(\d{4})\s+\S+\s+([\d.]+)", str(r.get("公司名稱", ""))):
            out.append({"stock_id": sid, "flag": "pledge", "value": float(pct), "detail": f"董監質押 {pct}%"})
    return out


def risk_snapshot(c: TwseClient, today: date) -> pd.DataFrame:
    rows: list[dict] = []
    for r in c.openapi("exchangeReport/TWT85U"):
        if r.get("Code", "").strip():
            rows.append({"stock_id": r["Code"].strip(), "flag": "full_delivery", "value": None,
                         "detail": "列入變更交易（全額交割）"})
    for r in c.openapi("exchangeReport/TWTAWU"):
        resume = roc_date(r.get("TradingResumptionDate", ""))
        if r.get("Code", "").strip() and (resume is None or resume > today.isoformat()):
            rows.append({"stock_id": r["Code"].strip(), "flag": "suspended", "value": None,
                         "detail": f"暫停交易（恢復日 {resume or '未定'}）"})
    for r in c.openapi("announcement/punish"):
        if r.get("Code", "").strip():
            period, reason = _clean(r.get("DispositionPeriod")), _clean(r.get("ReasonsOfDisposition"))
            rows.append({"stock_id": r["Code"].strip(), "flag": "disposition", "value": None,
                         "detail": f"處置股 {period}：{reason}"})
    for r in c.openapi("announcement/notice"):
        if r.get("Code", "").strip():
            rows.append({"stock_id": r["Code"].strip(), "flag": "notice", "value": None,
                         "detail": f"注意股：{_clean(r.get('TradingInfoForAttention'))[:200]}"})
    rows += _pledge(c)
    for r in c.openapi("opendata/t187ap10_L"):
        for k, v in r.items():
            if k.startswith("連續不足") and str(v).strip():
                for sid in re.findall(r"\d{4}", str(v)):
                    rows.append({"stock_id": sid, "flag": "director_shortfall", "value": None,
                                 "detail": f"董監持股不足法定成數（{k}）"})
    for r in c.openapi("opendata/t187ap23_L"):
        sid = str(r.get("股票代號", "")).strip()
        if sid:
            why = _clean(r.get("違規事由"))[:300]
            rows.append({"stock_id": sid, "flag": "violation", "value": num(r.get("裁罰金額(萬)")),
                         "detail": f"{roc_date(r.get('發函日期'))} 違反重大訊息規定：{why}"})
    df = pd.DataFrame(rows, columns=["stock_id", "flag", "value", "detail"])
    return df.assign(date=today.isoformat()).drop_duplicates(["stock_id", "flag", "detail"])


def news(query: str, days: int = 30, limit: int = 15, session=None) -> list[dict]:
    """Google News RSS 標題（免 key）。只取標題、來源、日期，不抓全文。"""
    import requests
    s = session or requests
    r = s.get(NEWS_URL.format(q=quote(query), days=days), timeout=20,
              headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    items = []
    for it in ET.fromstring(r.content).findall(".//item")[:limit]:
        try:
            d = parsedate_to_datetime(it.findtext("pubDate")).date().isoformat()
        except (TypeError, ValueError):
            d = None
        src = it.find("source")
        items.append({"date": d, "title": _clean(it.findtext("title")),
                      "source": src.text if src is not None else ""})
    return items


def recent_material(df: pd.DataFrame, stock_id: str, asof: date, days: int = 30) -> pd.DataFrame:
    start = (asof - timedelta(days=days)).isoformat()
    m = df[(df["stock_id"].astype(str) == stock_id) & (df["date"] >= start) & (df["date"] <= asof.isoformat())]
    return m.sort_values(["date", "time"], ascending=False)
