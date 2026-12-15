"""TWSE 日更的合成斷言 —— 不需網路（以假 client 回放 TWSE 的回應格式）。

真實欄位對應由 scripts/verify_twse_daily.py 對 FinMind 同日資料逐欄比對；
這裡只鎖住解析規則與流程：民國日期、千分位、無成交、漲跌符號、休市略過、只留普通股、單位換算。
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.data import daily, lake, pit_universe, twse
from twquant.data import twse_daily as td

ROW = lambda sid, vol, o, c, sign, chg: [  # noqa: E731
    sid, "名稱", vol, "10", "1,000,000", o, o, o, c, sign, chg, "", "", "", "", "0.00"]


class FakeClient:
    def __init__(self):
        self.calls: list[str] = []

    def rwd(self, path, **p):
        self.calls.append(path)
        d = p.get("date")
        if path == "afterTrading/MI_INDEX":
            if d == "20260102":          # 休市
                return None
            return {"stat": "OK", "tables": [
                {"title": "價格指數(臺灣證券交易所)", "data": [["發行量加權股價指數", "30,000.50"]]},
                {"title": "報酬指數(臺灣證券交易所)", "data": [["發行量加權股價報酬指數", "70,000.25"]]},
                {"title": "每日收盤行情(全部)", "data": [
                    ROW("2330", "1,234,567", "1,000.00", "1,010.00", "<p style= color:red>+</p>", "10.00"),
                    ROW("1101", "0", "--", "--", "<p> </p>", "0.00"),
                    ROW("0050", "5,000", "150.00", "149.00", "<p style= color:green>-</p>", "1.00"),
                    ROW("2891B", "100", "60.00", "60.00", "<p> </p>", "0.00"),
                ]},
            ]}
        if path == "afterTrading/BWIBBU_d":
            return {"stat": "OK", "fields": ["證券代號", "證券名稱", "收盤價", "殖利率(%)", "股利年度",
                                             "本益比", "股價淨值比", "財報年/季"],
                    "data": [["2330", "台積電", "1010", "1.5", 114, "25.3", "8.1", "115/2"],
                             ["1101", "台泥", "25", "3.1", 114, "-", "0.8", "115/2"]]}
        return None     # 其餘資料集：尚未公布

    def openapi(self, path):
        if path == "opendata/t187ap05_L":
            return [{"出表日期": "1150917", "資料年月": "11508", "公司代號": "2330",
                     "營業收入-當月營收": "514,805,337"}]
        if path == "opendata/t187ap04_L":
            return [{"發言日期": "1150105", "發言時間": "173000", "公司代號": "2330", "公司名稱": "台積電",
                     "主旨 ": "公告董事會決議\r\n股利分派", "符合條款": "第14款", "事實發生日": "1150105",
                     "說明": "例行"}]
        if path == "announcement/punish":
            return [{"Code": "1101", "DispositionPeriod": "115/01/05～115/01/16", "ReasonsOfDisposition": "連續三次"}]
        if path == "opendata/t187ap09_L":
            return [{"百分比": "50 以上", "公司名稱": "2330      台積電  55.10\r\n"}]
        return []


def main() -> int:
    fails: list[str] = []

    def check(label, cond, detail=""):
        if not cond:
            fails.append(f"{label} {detail}")

    response = Mock()
    response.json.return_value = [
        {"DelistingDate": "115/09/01", "Company": "測試公司", "Code": "1234"},
        {"DelistingDate": "090/01/02", "Company": "舊測試公司", "Code": "5678"},
    ]
    with patch("twquant.data.twse.requests.get", return_value=response) as get:
        delisted = twse.fetch_delisted(timeout=17)
    get.assert_called_once_with(
        twse.DELISTED_URL,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
        timeout=17,
    )
    check("TWSE 下市 OpenAPI 與民國日期", delisted.to_dict("records") == [
        {"stock_id": "1234", "stock_name": "測試公司", "date": "2026-09-01"},
        {"stock_id": "5678", "stock_name": "舊測試公司", "date": "2001-01-02"},
    ], f"{delisted.to_dict('records')}")

    check("民國日期", td.roc_date("115/04/10") == "2026-04-10" and td.roc_date("115年09月01日") == "2026-09-01"
          and td.roc_date("1150917") == "2026-09-17", "")
    check("千分位與缺值", td.num("1,234.5") == 1234.5 and pd.isna(td.num("--")) and pd.isna(td.num("-")), "")

    tmp = Path(tempfile.mkdtemp(prefix="twquant_twse_"))
    lake.RAW_DIR = tmp
    c = FakeClient()
    out = daily.update_daily(date(2026, 1, 5), start=date(2026, 1, 1), c=c)   # 1/1 週四、1/2 休市、1/3–4 週末
    check("休市與週末略過", out["trading_days"] == 2, f"{out}")
    check("週末不發請求", c.calls.count("afterTrading/MI_INDEX") == 3, f"{c.calls.count('afterTrading/MI_INDEX')}")

    px = lake.read("price")
    check("只留普通股＋核心 ETF（特別股 2891B 排除）", sorted(px["stock_id"].unique()) == ["0050", "1101", "2330"],
          f"{sorted(px['stock_id'].unique())}")
    r = px[(px["stock_id"] == "2330") & (px["date"] == "2026-01-05")].iloc[0]
    check("股價解析", r["Trading_Volume"] == 1234567 and r["close"] == 1010.0 and r["spread"] == 10.0, f"{r.to_dict()}")
    z = px[px["stock_id"] == "1101"].iloc[0]
    check("無成交記為 0", z["close"] == 0.0 and z["Trading_Volume"] == 0, f"{z.to_dict()}")
    check("欄位與 FinMind 相同", list(px.columns[:10]) == ["date", "stock_id", "Trading_Volume", "Trading_money",
                                                         "open", "max", "min", "close", "spread", "Trading_turnover"],
          f"{list(px.columns)}")

    per = lake.read("per")
    check("無本益比記為 0", float(per[per["stock_id"] == "1101"]["PER"].iloc[0]) == 0.0, "")
    tx = lake.read("taiex")
    check("加權指數", len(tx) == 2 and float(tx["close"].iloc[0]) == 30000.5, f"{tx}")

    rev = lake.read("month_revenue")
    check("月營收單位 × 1000、date = 次月 1 日",
          int(rev["revenue"].iloc[0]) == 514805337000 and rev["date"].iloc[0] == "2026-09-01",
          f"{rev.to_dict('records')}")

    mi = lake.read("material_info")
    check("重大訊息累積（主旨去換行）", len(mi) == 1 and mi["subject"].iloc[0] == "公告董事會決議 股利分派",
          f"{mi.to_dict('records')}")
    rs = lake.read("risk_snapshot")
    check("風險快照", sorted(rs["flag"]) == ["disposition", "pledge"]
          and float(rs[rs["flag"] == "pledge"]["value"].iloc[0]) == 55.1, f"{rs.to_dict('records')}")

    # 重跑冪等：同一區間再跑一次，列數不變
    n0 = len(lake.read("price"))
    daily.update_daily(date(2026, 1, 5), start=date(2026, 1, 1), c=FakeClient())
    check("重跑冪等", len(lake.read("price")) == n0 and len(lake.read("taiex")) == 2
          and len(lake.read("material_info")) == 1 and len(lake.read("risk_snapshot")) == 2, "")

    # stock_info 一檔多列：結果不得依 API 回傳順序而變（2026-09-25 事故回歸）
    info = pd.DataFrame(
        [("2330", "twse", "電子工業", "2026-09-25"), ("2330", "twse", "半導體業", "2026-09-25"),
         ("7812", "emerging", "通信網路業", "2026-09-22"), ("7812", "twse", "創新板股票", "2026-09-25"),
         ("7812", "twse", "通信網路業", "2026-09-25")],
        columns=["stock_id", "type", "industry_category", "date"]).assign(stock_name="x")
    got = []
    for order in (info, info.iloc[::-1], info.sample(frac=1, random_state=3)):
        lake.write_flat("stock_info", order)
        got.append(pit_universe.stock_attributes().set_index("stock_id")[["market", "industry"]].to_dict("index"))
    check("屬性與順序無關", got[0] == got[1] == got[2], f"{got}")
    check("產業取細類、市場取最新", got[0] == {"2330": {"market": "twse", "industry": "半導體業"},
                                              "7812": {"market": "twse", "industry": "通信網路業"}}, f"{got[0]}")

    # 回看重抓失敗：已有的日子保留舊資料繼續跑；新的日子仍要失敗（2026-10-01 MI_QFIIS 事故回歸）
    QFIIS = ["2330", "台積電", "TW0002330009", "25,930,380,458", "1", "18,000,000,000", "50.0", "70.0",
             "100.0", "100.0", "", "115/01/02"]

    class QfiisClient(FakeClient):
        def rwd(self, path, **p):
            if path == "fund/MI_QFIIS":
                return {"stat": "OK", "data": [QFIIS]}
            return super().rwd(path, **p)

    class QfiisDown(FakeClient):
        def rwd(self, path, **p):
            if path == "fund/MI_QFIIS":
                raise RuntimeError("TWSE 連續 4 次失敗：fund/MI_QFIIS")
            return super().rwd(path, **p)

    daily.update_daily(date(2026, 1, 5), start=date(2026, 1, 5), c=QfiisClient())
    try:
        daily.update_daily(date(2026, 1, 5), start=date(2026, 1, 1), c=QfiisDown())
        sh = lake.read("shareholding")
        check("回看重抓失敗保留舊資料", sorted(sh["date"]) == ["2026-01-05"], f"{sh.to_dict('records')}")
    except RuntimeError as e:
        check("回看重抓失敗不應中止更新", False, str(e))
    try:
        daily.update_daily(date(2026, 1, 6), start=date(2026, 1, 5), c=QfiisDown())
        check("新的一天抓取失敗仍應中止", False, "")
    except RuntimeError:
        pass

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print("全部 TWSE 日更斷言通過 —— 日期、千分位、無成交、漲跌、休市、普通股、單位、冪等、股票屬性確定性。")
    return 0


def test_twse_daily():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
