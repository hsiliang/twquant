"""資料品質檢查 —— Phase 1 的驗收標準就是這支程式全綠。

回測最危險的不是「策略不好」，而是「資料有問題但你不知道」。
這裡的每一項檢查都對應一種會讓回測結果失真的具體錯誤。
"""
from __future__ import annotations

import itertools
import logging
from dataclasses import dataclass

import pandas as pd

from . import lake

log = logging.getLogger(__name__)

# 台股漲跌幅限制：2015-06-01 起由 7% 放寬為 10%
LIMIT_CHANGE_DATE = "2015-06-01"


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    severity: str = "error"   # error | warn | info

    def __str__(self) -> str:
        mark = {"error": "FAIL", "warn": "WARN", "info": "INFO"}[self.severity]
        status = "PASS" if self.passed else mark
        return f"[{status:4}] {self.name}: {self.detail}"


def _skip(name: str, dataset: str) -> list[Check]:
    return [Check(name, True, f"{dataset} 尚未擷取，略過（請先執行 scripts/backfill.py）", "info")]


def check_coverage() -> list[Check]:
    """每個交易日的股票檔數是否穩定 —— 突然腰斬代表當日抓取不完整。"""
    if not lake.exists("price"):
        return _skip("coverage", "price")
    df = lake.query("SELECT date, count(*) n FROM {price} GROUP BY date ORDER BY date")
    if df.empty:
        return [Check("coverage", False, "price 資料集為空")]
    med = df["n"].median()
    bad = df[df["n"] < med * 0.5]
    checks = [Check("coverage.median", True, f"每日中位數 {int(med)} 檔，共 {len(df)} 個交易日", "info")]
    checks.append(Check(
        "coverage.partial_days",
        bad.empty,
        "全部交易日檔數正常" if bad.empty else
        f"{len(bad)} 日檔數低於中位數一半（可能抓取不完整）：{bad['date'].head(5).tolist()}",
    ))
    gaps = _calendar_gaps(df["date"].astype(str).tolist())
    checks.append(Check(
        "coverage.gaps",
        len(gaps) == 0,
        "無異常斷點（農曆春節休市已排除）" if not gaps
        else f"發現 {len(gaps)} 處無法以節假日解釋的缺口：{gaps[:5]}",
        "warn",
    ))
    return checks


def _calendar_gaps(days: list[str], max_gap_business_days: int = 5) -> list[tuple[str, str]]:
    """找出異常的交易日缺口。

    台股農曆春節連續休市可達 9 個工作日，落在 1–2 月且跨年節的缺口屬正常，
    不該報警 —— 否則每年都會有一筆假警報，久了就沒人看這個檢查了。
    """
    s = pd.to_datetime(pd.Series(sorted(days)))
    gaps = []
    for a, b in itertools.pairwise(s):
        if len(pd.bdate_range(a, b)) - 1 <= max_gap_business_days:
            continue
        lunar_new_year_window = a.month in (1, 2) and b.month in (1, 2)
        if lunar_new_year_window and len(pd.bdate_range(a, b)) - 1 <= 12:
            continue
        gaps.append((a.strftime("%Y-%m-%d"), b.strftime("%Y-%m-%d")))
    return gaps


def check_duplicates() -> list[Check]:
    out = []
    for name, keys in (("price", ["date", "stock_id"]), ("margin", ["date", "stock_id"])):
        if not lake.exists(name):
            out.extend(_skip(f"duplicates.{name}", name))
            continue
        k = ", ".join(keys)
        df = lake.query(f"SELECT {k}, count(*) c FROM {{{name}}} GROUP BY {k} HAVING c > 1")
        out.append(Check(f"duplicates.{name}", df.empty,
                         "無重複" if df.empty else f"{len(df)} 組重複主鍵"))
    return out


def check_price_sanity() -> list[Check]:
    if not lake.exists("price"):
        return _skip("price.sanity", "price")

    raw = lake.query("""
        SELECT count(*) AS n_total,
               count(*) FILTER (WHERE close>0 AND ("max"<"min" OR close>"max" OR close<"min")) AS bad_close,
               count(*) FILTER (WHERE open>"max" OR open<"min")                               AS bad_open
        FROM {price}
    """).iloc[0]
    n_total, bad_close, bad_open = int(raw["n_total"]), int(raw["bad_close"]), int(raw["bad_open"])

    clean = lake.query("""
        SELECT count(*) FILTER (WHERE close>0 AND (open>"max" OR open<"min")) AS still_bad,
               count(*) FILTER (WHERE open_repaired) AS repaired
        FROM {price_clean}
    """).iloc[0]
    still_bad, repaired = int(clean["still_bad"]), int(clean["repaired"])

    over = lake.query(f"""
        WITH s AS (SELECT date, stock_id, close,
                          lag(close) OVER (PARTITION BY stock_id ORDER BY date) prev
                   FROM {{price_clean}})
        SELECT count(*) n FROM s
        WHERE prev > 0 AND abs(close/prev - 1) >
              CASE WHEN date < '{LIMIT_CHANGE_DATE}' THEN 0.075 ELSE 0.105 END
    """)
    n_limit = int(over.iloc[0]["n"]) if not over.empty else 0
    pct_limit = 100 * n_limit / max(n_total, 1)

    return [
        Check("price.close_ohlc", bad_close == 0,
              "close 與 max/min 完全自洽" if bad_close == 0 else f"{bad_close:,} 列 close 越界"),
        Check("price.open_raw", True,
              f"原始資料中 open 越界 {bad_open:,} 列（{100*bad_open/max(n_total,1):.2f}%）"
              f"—— FinMind 已知瑕疵，由 {{price_clean}} 夾回 [min,max]", "info"),
        Check("price.open_repaired", still_bad == 0,
              f"清洗後 open 越界 {still_bad} 列（已修復 {repaired:,} 列）"),
        Check("price.limit_move", pct_limit < 1.0,
              f"超出漲跌停幅度 {n_limit:,} 列（{pct_limit:.3f}%）—— 除權息與變更面額屬正常", "warn"),
    ]


def check_survivorship() -> list[Check]:
    """最重要的一項：已下市股票是否真的存在於歷史報價中。

    分母必須限定在「本來就該抓到」的範圍，否則會誤判：
      下市表涵蓋 1995–2026 共 725 檔，但我們的報價只從 2011 起、
      且只抓 4 位數普通股。把 2011 年前下市的、以及 ETF/權證直接算進分母，
      會得出 25% 這種毫無意義的數字。
    """
    if not (lake.exists("delisting") and lake.exists("price")):
        return _skip("survivorship", "delisting/price")
    d0 = lake.query("SELECT min(date) AS d FROM {price}").iloc[0]["d"]
    r = lake.query(f"""
        WITH d AS (
            SELECT stock_id FROM {{delisting}}
            WHERE date >= '{d0}' AND regexp_matches(stock_id, '^[1-9][0-9]{{3}}$')
        ), p AS (SELECT DISTINCT stock_id FROM {{price}})
        SELECT count(*) AS total, count(p.stock_id) AS found,
               string_agg(CASE WHEN p.stock_id IS NULL THEN d.stock_id END, ', ') AS missing
        FROM d LEFT JOIN p USING (stock_id)
    """).iloc[0]
    total, found = int(r["total"]), int(r["found"])
    ratio = found / max(total, 1)
    return [
        Check("survivorship.delisted_present", ratio >= 0.90,
              f"資料窗內下市的普通股 {total} 檔中，{found} 檔（{ratio:.1%}）存在於歷史報價。"
              + ("倖存者偏差已消除。" if ratio >= 0.90 else "比例過低，回測會失真。")),
        Check("survivorship.missing", True,
              f"未抓到者：{r['missing'] or '（無）'}", "info"),
    ]


def check_lookahead() -> list[Check]:
    """未來函數偵測：財報的『期間結束日』不等於『可取得日』。"""
    out = []
    for name, lag in (("income_statement", 45), ("month_revenue", 10)):
        if not lake.exists(name):
            out.extend(_skip(f"lookahead.{name}", name))
            continue
        df = lake.query(f"SELECT count(*) n FROM {{{name}}}")
        n = int(df.iloc[0]["n"]) if not df.empty else 0
        out.append(Check(
            f"lookahead.{name}", True,
            f"{n} 列；使用時必須套用 announce_lag={lag} 日（見 config/datasets.yaml），"
            "特徵工程階段由 features 層強制執行", "info"))
    return out


def check_universe() -> list[Check]:
    if not lake.exists("pit_universe"):
        return _skip("universe", "pit_universe")
    try:
        df = lake.query("""
            SELECT market_known, count(*) n,
                   count(*) FILTER (WHERE eligible) n_elig
            FROM {pit_universe} GROUP BY market_known
        """)
    except Exception:
        return [Check("universe", False, "尚未建立 pit_universe，請執行 scripts/build_universe.py")]
    if df.empty:
        return [Check("universe", False, "pit_universe 為空")]
    total = df["n"].sum()
    unresolved = int(df.loc[~df["market_known"].astype(bool), "n"].sum())
    pct = 100 * unresolved / max(total, 1)
    return [
        Check("universe.size", True, f"共 {int(total):,} 檔次，合格 {int(df['n_elig'].sum()):,}", "info"),
        Check("universe.unresolved_market", pct < 5,
              f"市場別未解析 {pct:.2f}%（已下市股由 TWSE 終止上市清單判定；>0 代表清單缺漏或未更新）",
              "warn"),
        *_check_market_cap_known(),
    ]


def _check_market_cap_known() -> list[Check]:
    try:
        r = lake.query("""
            SELECT count(*) FILTER (WHERE eligible) n_elig,
                   count(*) FILTER (WHERE eligible AND NOT market_cap_known) n_unknown
            FROM {pit_universe}
        """).iloc[0]
    except Exception:
        return [Check("universe.market_cap", False,
                      "pit_universe 缺 market_cap 欄位，請重跑 scripts/build_universe.py", "warn")]
    pct = 100 * r["n_unknown"] / max(r["n_elig"], 1)
    return [Check("universe.market_cap", pct < 5,
                  f"合格檔次中市值未知 {pct:.2f}%（缺 shareholding 發行股數，依 "
                  "unknown_market_cap_policy 處理）", "warn")]


# Phase 1 驗收必須存在的資料集 —— 沒有資料不算通過，
# 否則「全部略過」會被誤讀成「全部合格」。
REQUIRED_DATASETS = ("price", "inst_investors", "margin", "shareholding",
                     "stock_info", "delisting", "pit_universe")


def check_warmup() -> list[Check]:
    """回測起點當天，標的是否已累積足夠歷史。

    若回補起點 == 回測起點，所有股票在第一天的 trading_days_listed 都是 1，
    min_trading_days 門檻會讓前兩年完全沒有合格標的 —— 這個 bug 不會報錯，
    只會讓回測樣本安靜地少掉開頭兩年，所以必須自動檢查。
    """
    from ..settings import universe_config
    if not lake.exists("pit_universe"):
        return _skip("warmup", "pit_universe")
    ucfg = universe_config()
    bt_start = ucfg["backfill"].get("backtest_start")
    need = ucfg["universe_filter"]["min_trading_days"]
    if not bt_start:
        return [Check("warmup", True, "未設定 backtest_start，略過", "info")]
    df = lake.query(f"""
        SELECT count(*) FILTER (WHERE eligible) AS n_elig,
               median(trading_days_listed) AS med
        FROM {{pit_universe}}
        WHERE date BETWEEN '{bt_start}' AND '{bt_start[:4]}-01-31'
    """)
    if df.empty or df.iloc[0]["n_elig"] is None:
        return [Check("warmup", False, f"回測起點 {bt_start} 附近查無資料")]
    n_elig, med = int(df.iloc[0]["n_elig"]), float(df.iloc[0]["med"] or 0)
    ok = n_elig > 0 and med >= need
    return [Check(
        "warmup.sufficient", ok,
        f"回測起點 {bt_start} 當月：合格 {n_elig:,} 檔次，"
        f"trading_days_listed 中位數 {med:.0f}（需 ≥ {need}）"
        + ("" if ok else " ← 暖機不足！請將 backfill.start_date 提前並以 --force 重抓"),
    )]


def run_all() -> tuple[list[Check], bool]:
    checks: list[Check] = []
    missing = [d for d in REQUIRED_DATASETS if not lake.exists(d)]
    checks.append(Check(
        "prerequisite.datasets",
        not missing,
        "必要資料集齊備" if not missing else f"尚缺 {len(missing)} 個必要資料集：{missing}",
    ))
    for fn in (check_coverage, check_duplicates, check_price_sanity,
               check_survivorship, check_lookahead, check_universe, check_warmup):
        try:
            checks.extend(fn())
        except Exception as e:
            checks.append(Check(fn.__name__, False, f"檢查本身發生錯誤：{e}"))
    ok = all(c.passed for c in checks if c.severity == "error")
    return checks, ok
