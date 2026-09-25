"""Phase 4 敘事層的合成斷言 —— 假 LLM／假 HTTP，不需網路與 API key。

鎖住：確定性規則、schema 驗證、證據對不上時否決無效、供應商備援、否決後由備取依排名遞補。
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.agent import guard, llm, pipeline, thesis
from twquant.agent.candidates import Candidate


class FakeResp:
    def __init__(self, status, content):
        self.status_code, self._c = status, content
        self.text = str(content)

    def json(self):
        return {"choices": [{"message": {"content": self._c}}]}


class FakeSession:
    """依 URL 回傳預先排好的回應。"""
    def __init__(self, script: dict[str, list]):
        self.script, self.calls = script, []

    def post(self, url, **kw):
        self.calls.append(url)
        key = next(k for k in self.script if k in url)
        status, content = self.script[key].pop(0)
        return FakeResp(status, content)


def _ok(sid="2330", veto=False, evidence=None, cat=None):
    return json.dumps({"stock_id": sid, "thesis": ["營收年增 30%", "ROE 高"], "risks": ["景氣"],
                       "veto": veto, "veto_category": cat, "evidence": evidence or [], "confidence": "high"},
                      ensure_ascii=False)


def _cand(sid, rank, w):
    return Candidate("動能軌", sid, f"公司{sid}", "半導體業", "2026-09-11", rank, w,
                     {"rev_yoy3": 0.3, "debt_ratio": 0.4})


def main() -> int:
    fails: list[str] = []

    def check(label, cond, detail=""):
        if not cond:
            fails.append(f"{label} {detail}")

    # 1) 確定性規則
    snap = pd.DataFrame([
        {"stock_id": "1111", "flag": "full_delivery", "value": None, "detail": "全額交割"},
        {"stock_id": "2222", "flag": "pledge", "value": 62.0, "detail": "董監質押 62%"},
        {"stock_id": "3333", "flag": "pledge", "value": 35.0, "detail": "董監質押 35%"},
        {"stock_id": "4444", "flag": "disposition", "value": None, "detail": "處置"},
    ])
    check("全額交割否決", guard.vetoed(guard.check("1111", snap)))
    check("質押 ≥50% 否決", guard.vetoed(guard.check("2222", snap)))
    f3 = guard.check("3333", snap)
    check("質押 30–50% 警示不否決", not guard.vetoed(f3) and f3[0].level == guard.WARN)
    check("處置股否決", guard.vetoed(guard.check("4444", snap)))
    check("營收衰退警示", guard.check("5555", snap, {"rev_yoy3": -0.4})[0].rule == "營收大幅衰退")
    check("金融業不以負債比警示", guard.check("5555", snap, {"debt_ratio": 0.9, "is_financial": True}) == [])

    # 2) schema 驗證
    for bad, why in (({"stock_id": "1"}, "缺欄位"),
                     (json.loads(_ok(veto=True, cat="亂寫")), "類別不合法"),
                     (json.loads(_ok(veto=True, cat="繼續經營疑慮")), "否決無證據")):
        try:
            thesis.validate(bad)
            fails.append(f"schema 未攔下：{why}")
        except ValueError:
            pass

    # 3) 供應商備援：第一家連回 3 次壞 JSON → 換第二家
    p1 = llm.Provider("a", "https://a.example/v1", "k", "m", 999)
    p2 = llm.Provider("b", "https://b.example/v1", "k", "m", 999)
    sess = FakeSession({"a.example": [(200, "不是 JSON")] * 3, "b.example": [(200, _ok())]})
    ctx = {"stock_id": "2330", "material_info": [], "news": []}
    r = thesis.review(ctx, chain=[p1, p2], session=sess)
    check("備援到第二家", r.provider == "b" and len(sess.calls) == 4, f"{r.provider} {len(sess.calls)}")
    sess = FakeSession({"a.example": [(401, "bad key")], "b.example": [(200, _ok())]})
    check("401 直接換供應商", thesis.review(ctx, chain=[p1, p2], session=sess).provider == "b")

    # 3b) 額度用完 → 熔斷：之後的呼叫直接略過該供應商，不再浪費時間重試
    p1.dead_until = 0.0
    quota = '{"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota exceeded"}}'
    sess = FakeSession({"a.example": [(429, quota)], "b.example": [(200, _ok()), (200, _ok())]})
    thesis.review(ctx, chain=[p1, p2], session=sess)
    thesis.review(ctx, chain=[p1, p2], session=sess)
    check("額度用完熔斷", [u.split("/")[2] for u in sess.calls] == ["a.example", "b.example", "b.example"],
          f"{sess.calls}")
    p1.dead_until = 0.0

    # 4) 證據檢查：引用對得上 → 否決成立；對不上 → 降為警示
    subj = "本公司董事會決議向法院聲請重整及緊急處分"
    ctx = {"stock_id": "2330", "news": [], "material_info": [{"date": "2026-09-20", "subject": subj, "detail": ""}]}
    good = FakeSession({"a.example": [(200, _ok(veto=True, cat="繼續經營疑慮",
                                                evidence=["董事會決議向法院聲請重整及緊急處分"]))]})
    check("有效否決", thesis.review(ctx, chain=[p1], session=good).veto)
    fake = FakeSession({"a.example": [(200, _ok(veto=True, cat="財務造假或會計疑慮",
                                                evidence=["會計師出具無法表示意見"]))]})
    rv = thesis.review(ctx, chain=[p1], session=fake)
    check("捏造證據的否決無效", not rv.veto and rv.notes, f"{rv}")

    # 5) 遞補：正選 3 檔，其中 1 檔規則否決、1 檔 LLM 否決 → 依序由備取補上
    cands = [_cand("1111", 1, .1), _cand("2330", 2, .1), _cand("2454", 3, .1),
             _cand("3008", 4, 0), _cand("2317", 5, 0), _cand("2303", 6, 0)]

    def review_fn(c):
        return thesis.Review(c["stock_id"], ["x"], [], c["stock_id"] in ("2454", "3008"),
                             "其他重大負面" if c["stock_id"] in ("2454", "3008") else None, ["e"], "low")
    ds = pipeline.run_track(cands, snap, pd.DataFrame(), lambda c: [], review_fn, date(2026, 9, 25))
    acc = [d.cand.stock_id for d in ds if d.status == "accepted"]
    check("遞補結果", acc == ["2330", "2317", "2303"], f"{acc}")
    check("遞補記錄取代對象", [d.replaces for d in ds if d.status == "accepted" and d.replaces] == ["1111", "2454"],
          f"{[(d.cand.stock_id, d.replaces, d.status) for d in ds]}")
    check("備取 3008 也被否決", any(d.cand.stock_id == "3008" and d.status == "llm_veto" for d in ds))
    dry = pipeline.run_track(cands, snap, pd.DataFrame(), lambda c: [], None, date(2026, 9, 25))
    check("乾跑只用規則", [d.cand.stock_id for d in dry if d.status == "accepted"] == ["2330", "2454", "3008"],
          f"{[(d.cand.stock_id, d.status) for d in dry]}")

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print("全部敘事層斷言通過 —— 規則、schema、備援、證據檢查、遞補順序、乾跑。")
    return 0


def test_agent():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
