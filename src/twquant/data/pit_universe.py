"""Point-in-Time Universe —— 整個系統最容易做錯、也最貴的一塊。

問題：TaiwanStockInfo 只列出「現在還在市」的公司。任何以它為基礎的回測，
      都只在「最終活下來的公司」上測試策略，這叫倖存者偏差，
      會讓回測夏普值虛高 30–50%。華映、奇美電、英業達子公司這些
      一路跌到下市的股票，在回測裡會憑空消失。

解法：不相信任何一份清單，改用「事實」重建每一天的可交易宇宙 ——
      TaiwanStockPrice 逐日全市場查詢的結果，本身就是那一天真正有交易的股票。
      下市股票在下市前的每一天都會出現，下市後自然消失，不需要任何額外處理。

TaiwanStockDelisting 的角色不是資料來源，而是「稽核工具」：
      用它來驗證我們的宇宙裡確實有這些股票，若沒有就代表資料源本身有偏差。
"""
from __future__ import annotations

import logging

import pandas as pd

from ..settings import datasets_config, universe_config
from . import lake, twse

log = logging.getLogger(__name__)


# TaiwanStockInfo 一檔常有多列：大類＋細類（電子工業＋半導體業）、板別標籤（創新板）、
# 舊名稱（觀光事業→觀光餐旅）、以及轉板前後的市場別（emerging→twse）。
# 過去以「保留最後一列」去重，結果取決於 API 回傳順序 —— 2026-09-25 重抓後 125 檔產業別、
# 2 檔市場別改變，回測結果跟著變。這裡改為固定規則：
#   市場別：最新日期的列；同日依 twse > tpex > emerging
#   產業別：優先採細類（TWSE 現行官方分類），大類與板別標籤只在沒有細類時使用；同層依字母序
GENERIC_INDUSTRIES = frozenset({"電子工業", "化學生技醫療", "其他", "創新板股票", "創新版股票", "觀光事業"})
MARKET_PRIORITY = {"twse": 0, "tpex": 1, "emerging": 2}


def stock_attributes() -> pd.DataFrame:
    """stock_id → (stock_name, market, industry, date)，一檔一列、結果與 API 回傳順序無關。"""
    info = lake.read("stock_info")
    if info.empty:
        return pd.DataFrame(columns=["stock_id", "stock_name", "market", "industry", "date"])
    d = info.assign(stock_id=info["stock_id"].astype(str),
                    _mp=info["type"].map(MARKET_PRIORITY).fillna(9),
                    _d=info["date"].astype(str))
    mk = (d.sort_values(["stock_id", "_d", "_mp"], ascending=[True, False, True])
           .drop_duplicates("stock_id")[["stock_id", "stock_name", "type", "date"]]
           .rename(columns={"type": "market"}))
    ind = d.assign(_g=d["industry_category"].isin(GENERIC_INDUSTRIES).astype(int))
    ind = (ind.sort_values(["stock_id", "_g", "industry_category"])
              .drop_duplicates("stock_id")[["stock_id", "industry_category"]]
              .rename(columns={"industry_category": "industry"}))
    return mk.merge(ind, on="stock_id")


def _market_map() -> pd.DataFrame:
    """建立 stock_id → (market, industry, source) 對照。

    已下市股票通常不在 TaiwanStockInfo 中，因此需要多來源解析，
    並用 market_source 欄位誠實記錄「這筆屬性是怎麼來的」。
    無法解析者標記 unresolved，由 config 決定納入或排除 —— 但先量測比例，再決定政策。
    """
    frames = []
    attrs = stock_attributes()
    if not attrs.empty:
        frames.append(attrs[["stock_id", "market", "industry"]].assign(market_source="info"))
    for src, name in (("warrant", "stock_info_with_warrant"),):
        df = lake.read(name)
        if df.empty:
            continue
        cols = {c.lower(): c for c in df.columns}
        if "stock_id" not in cols:
            continue
        out = pd.DataFrame({"stock_id": df[cols["stock_id"]].astype(str)})
        out["market"] = df[cols["type"]].astype(str) if "type" in cols else pd.NA
        out["industry"] = df[cols["industry_category"]].astype(str) if "industry_category" in cols else pd.NA
        out["market_source"] = src
        frames.append(out)

    # 已實測：TaiwanStockDelisting 只有 date / stock_id / stock_name 三欄，
    # 沒有 type（市場別），所以市場別改由 TWSE 終止上市清單判定：
    #   在清單上 → twse；不在清單且下市日在清單涵蓋期內 → tpex（上櫃）。
    # 實測兩表共同的 262 檔下市日期完全一致，代號比對可靠。
    # 清單不存在、或下市早於清單涵蓋期者，市場別維持 NA，交由 unresolved 政策處理。
    delist = lake.read("delisting")
    if not delist.empty:
        cols = {c.lower(): c for c in delist.columns}
        if "stock_id" in cols:
            out = pd.DataFrame({"stock_id": delist[cols["stock_id"]].astype(str)})
            out["market"] = pd.NA
            out["industry"] = pd.NA
            out["market_source"] = "delisting"
            tw = lake.read("twse_delisted")
            if not tw.empty and "date" in cols:
                on_twse = out["stock_id"].isin(set(tw["stock_id"].astype(str)))
                covered = delist[cols["date"]].astype(str).values >= twse.COVERAGE_START
                out.loc[on_twse, "market"] = "twse"
                out.loc[~on_twse & covered, "market"] = "tpex"
                out.loc[on_twse | covered, "market_source"] = "twse_delisted"
            frames.append(out)

    if not frames:
        return pd.DataFrame(columns=["stock_id", "market", "industry", "market_source"])
    m = pd.concat(frames, ignore_index=True)
    # 優先序：info > warrant > delisting
    order = {"info": 0, "warrant": 1, "twse_delisted": 2, "delisting": 3}
    m["_o"] = m["market_source"].map(order).fillna(9)
    return m.sort_values("_o").drop_duplicates("stock_id", keep="first").drop(columns="_o")


def _disposition_flags() -> pd.DataFrame:
    """處置股期間 → (stock_id, date) 逐日展開。"""
    df = lake.read("disposition")
    if df.empty:
        return pd.DataFrame(columns=["stock_id", "date"])
    cols = {c.lower(): c for c in df.columns}
    sid = cols.get("stock_id")
    start = cols.get("start_date") or cols.get("date")
    end = cols.get("end_date") or start
    if not (sid and start):
        return pd.DataFrame(columns=["stock_id", "date"])
    rows = []
    for _, r in df.iterrows():
        try:
            rng = pd.date_range(str(r[start]), str(r[end]), freq="D")
        except (ValueError, TypeError) as e:
            log.warning("處置股期間解析失敗，略過該列：%s（%s）", dict(r), e)
            continue
        for d in rng:
            rows.append({"stock_id": str(r[sid]), "date": d.strftime("%Y-%m-%d")})
    return pd.DataFrame(rows).drop_duplicates()


def _market_cap() -> pd.DataFrame:
    """每日市值 = close × NumberOfSharesIssued（TaiwanStockShareholding）。

    發行股數以 ASOF join 取「當日或之前最近一筆」：實測合格檔次中 1.35% 當日無
    shareholding 紀錄（多為零星缺日），往前沿用最近值即可；發行股數只在增減資時變動。
    仍取不到者（實測 71 檔、合格檔次 1.2%，其中 32 檔已下市）market_cap 為 NA，
    交由 unknown_market_cap_policy 決定。
    """
    if not lake.exists("shareholding"):
        return pd.DataFrame(columns=["stock_id", "date", "market_cap"])
    df = lake.query("""
        WITH p AS (SELECT stock_id, date::DATE AS d, close FROM {price_clean}),
             s AS (SELECT stock_id, date::DATE AS d, NumberOfSharesIssued AS shares
                   FROM {shareholding} WHERE NumberOfSharesIssued > 0)
        SELECT p.stock_id, strftime(p.d, '%Y-%m-%d') AS date, p.close * s.shares AS market_cap
        FROM p ASOF LEFT JOIN s ON p.stock_id = s.stock_id AND p.d >= s.d
    """)
    df["stock_id"] = df["stock_id"].astype(str)
    return df


def build(unresolved_policy: str | None = None) -> pd.DataFrame:
    """重建每日 PIT universe 並寫入資料湖。

    unresolved_policy:
      "flag"    — 標記但不排除（預設；先量測 unresolved 比例）
      "exclude" — 排除無法確認市場別者（保守，但會重新引入輕微倖存者偏差）
    """
    cfg = universe_config()["universe_filter"]
    if unresolved_policy is None:
        unresolved_policy = cfg.get("unresolved_market_policy", "flag")

    # 滾動視窗與在市天數一律交給 DuckDB 的 window function。
    # 393 萬列用 pandas groupby+rolling 要數分鐘；DuckDB 走向量化執行只要數秒，
    # 而這段程式 Phase 5 之後每天都要在 Cloud Run 的有限 CPU 上跑。
    price = lake.query("""
        SELECT date, stock_id, close, Trading_money, Trading_Volume,
               CASE WHEN count(*) OVER w >= 10
                    THEN avg(Trading_money) OVER w END          AS turnover_ma20,
               row_number() OVER w_all - 1                      AS trading_days_listed
        FROM {price_clean}
        WINDOW w     AS (PARTITION BY stock_id ORDER BY date
                         ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
               w_all AS (PARTITION BY stock_id ORDER BY date)
        ORDER BY stock_id, date
    """)
    if price.empty:
        raise RuntimeError("尚未擷取 price 資料，請先執行 scripts/backfill.py --stage 1")
    price["date"] = price["date"].astype(str)
    price["stock_id"] = price["stock_id"].astype(str)

    # ── 市場別與產業
    mm = _market_map()
    price = price.merge(mm, on="stock_id", how="left")
    price["market_source"] = price["market_source"].fillna("unresolved")

    # ── 市值
    price = price.merge(_market_cap(), on=["stock_id", "date"], how="left")
    price["market_cap_known"] = price["market_cap"].notna()

    # ── 處置股
    disp = _disposition_flags()
    if not disp.empty:
        disp["_disp"] = True
        price = price.merge(disp, on=["stock_id", "date"], how="left")
        price["_disp"] = price["_disp"].fillna(False)
    else:
        price["_disp"] = False

    # 市場別是否「已知」，與它「來自哪張表」是兩件事：
    # TaiwanStockDelisting 能證明某檔股票存在過，卻沒有 type 欄位，
    # 所以 market_source="delisting" 但 market 仍是 NA。
    # 未知與否要看 market 本身，不能看 market_source，否則已下市股票會被市場別條件全數誤殺。
    price["market_known"] = price["market"].notna()

    # ── 逐條檢核（保留失敗原因，讓每一次排除都可以被追溯）
    checks: dict[str, pd.Series] = {
        "market": price["market"].isin(cfg["market"]) | (~price["market_known"]),
        "not_etf": ~price["industry"].fillna("").isin(cfg["exclude_types"]),
        "turnover": price["turnover_ma20"] >= cfg["min_avg_turnover_20d"],
        "market_cap": price["market_cap"] >= cfg["min_market_cap"],
        "listed_days": price["trading_days_listed"] >= cfg["min_trading_days"],
        "has_volume": price["Trading_Volume"] > 0,
        "not_disposition": ~price["_disp"],
    }
    if unresolved_policy == "exclude":
        checks["market"] = price["market"].isin(cfg["market"])
    # 市值未知：與市場別未解析同理，預設納入（偏悲觀）；exclude 會剔除 32 檔已下市股
    if cfg.get("unknown_market_cap_policy", "flag") == "flag":
        checks["market_cap"] = checks["market_cap"] | ~price["market_cap_known"]

    eligible = pd.Series(True, index=price.index)
    reasons = pd.Series("", index=price.index)
    for name, ok in checks.items():
        ok = ok.fillna(False)
        eligible &= ok
        reasons = reasons.mask(~ok, reasons + name + ";")

    out = price[["date", "stock_id", "close", "Trading_money", "turnover_ma20",
                 "trading_days_listed", "market_cap", "market_cap_known",
                 "market", "market_known", "industry", "market_source"]].copy()
    out["eligible"] = eligible.values
    out["fail_reasons"] = reasons.str.rstrip(";").values

    out["_year"] = out["date"].str[:4].astype(int)
    for y, part in out.groupby("_year"):
        lake.write_partition("pit_universe", part.drop(columns=["_year"]), int(y))

    n_days = out["date"].nunique()
    n_elig = int(out["eligible"].sum())
    unresolved = float((~out["market_known"]).mean())
    log.info(
        "PIT universe：%d 交易日 / %d 檔次，合格 %d（%.1f%%），市場別未解析 %.2f%%",
        n_days, len(out), n_elig, 100 * n_elig / max(len(out), 1), 100 * unresolved,
    )
    return out


def on_date(d: str, eligible_only: bool = True) -> pd.DataFrame:
    where = f"date = '{d}'" + (" AND eligible" if eligible_only else "")
    return lake.read("pit_universe", where=where)


def all_stock_ids_ever() -> list[str]:
    """曾經進入過宇宙的所有股票（含已下市）—— 逐股抓財報時的目標清單。"""
    df = lake.query("SELECT DISTINCT stock_id FROM {pit_universe} WHERE eligible")
    return sorted(df["stock_id"].astype(str).tolist()) if not df.empty else []


def universe_seed(common_stock_only: bool = True) -> pd.DataFrame:
    """回補用的股票種子清單 = 現存股票 ∪ 已下市股票。

    免費層無法「查某日全市場」，宇宙無法從資料中自然浮現，必須先有清單才能逐股抓。
    這份清單的完整性 == 倖存者偏差的有無：
      TaiwanStockInfo      4,323 檔，只含現存公司（有偏差）
      TaiwanStockDelisting   725 檔，1995–2026，補上已下市公司（消除偏差）

    common_stock_only=True 時只保留「1 開頭到 9 開頭的 4 位數字」代號（台股普通股為 1101–9962），
    藉此排除：ETF(0050、00878 —— 一律 0 開頭)、權證(6 碼)、TDR(91xxxx)、
    特別股(2891B 這類含英文字母)。另外再用 industry_category 濾掉現存清單中標記為 ETF/ETN 者。

    ⚠ 已知限制：下市表沒有 type 欄位，因此已下市的「上櫃」股票無法與「上市」區分，
      會以 market 未知的身分進入宇宙。這個比例由 quality.check_universe() 量測，
      若偏高則需接 TWSE「終止上市公司」清單來標記市場別。
    """
    info = stock_attributes()
    delist = lake.read("delisting")
    frames = []
    if not info.empty:
        frames.append(pd.DataFrame({
            "stock_id": info["stock_id"],
            "stock_name": info["stock_name"],
            "market": info["market"],
            "industry": info["industry"],
            "status": "listed",
            "delist_date": pd.NA,
        }))
    if not delist.empty:
        frames.append(pd.DataFrame({
            "stock_id": delist["stock_id"].astype(str),
            "stock_name": delist.get("stock_name"),
            "market": pd.NA,
            "industry": pd.NA,
            "status": "delisted",
            "delist_date": delist.get("date"),
        }))
    if not frames:
        return pd.DataFrame(columns=["stock_id", "stock_name", "market", "industry",
                                     "status", "delist_date"])

    seed = pd.concat(frames, ignore_index=True)
    # 代號同時出現在兩表時保留下市紀錄，才不會漏抓其歷史
    seed = seed.sort_values("status").drop_duplicates("stock_id", keep="first")

    if common_stock_only:
        is_common = seed["stock_id"].str.fullmatch(r"[1-9]\d{3}").fillna(False)
        seed = seed[is_common]
        excl = universe_config()["universe_filter"]["exclude_types"]
        seed = seed[~seed["industry"].fillna("").isin(excl)]

    # 現存股票中只留上市；已下市者市場別未知，一律保留（寧可多抓也不要製造偏差）
    keep = (seed["status"] == "delisted") | (seed["market"] == "twse")
    seed = seed[keep]
    return seed.sort_values("stock_id").reset_index(drop=True)


def prescreen_from_price() -> list[str]:
    """Stage 1 完成後，篩出值得深入抓取的股票。

    目的不是決定最終宇宙（那是 build() 的事），而是避免對那些
    「15 年來從未有過像樣成交量」的殭屍股，再花 8 個 request 抓財報與籌碼。
    門檻刻意設得比 universe.yaml 寬鬆，寧可多抓也不要提前排除掉未來可能合格的標的。
    """
    cfg = datasets_config()["stage1_prescreen"]
    df = lake.query(f"""
        SELECT stock_id,
               count(*) AS days,
               max(Trading_money) AS max_turnover
        FROM {{price}}
        GROUP BY stock_id
        HAVING days >= {cfg['min_trading_days']}
           AND max_turnover >= {cfg['min_ever_turnover']}
    """)
    return sorted(df["stock_id"].astype(str).tolist()) if not df.empty else []
