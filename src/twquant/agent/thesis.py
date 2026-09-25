"""投資論點與否決判斷（規格見 docs/phase4-agent-spec.md §4）。

LLM 只有否決權與說明義務：
  - 只能根據輸入資料判斷，不得使用對該公司的記憶
  - 否決必須引用輸入中的重大訊息主旨或新聞標題；引用對不上 → 否決無效、降為警示
"""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field

from . import llm

VETO_CATEGORIES = ("財務造假或會計疑慮", "繼續經營疑慮", "重大違法或主管機關處分",
                   "經營權或治理異常", "重大訴訟或資產凍結", "其他重大負面")
CONFIDENCE = ("high", "medium", "low")

SYSTEM = f"""你是台股投資組合的風險審查員。量化模型已選出候選股，你的工作只有兩件事：
1. 寫出投資論點（3–5 條，繁體中文），必須對應輸入中的因子數據或事件，不得憑空捏造。
2. 判斷是否「否決」這檔股票。

嚴格規則：
- 只能根據輸入 JSON 中的資料判斷。不得使用你對這家公司的任何記憶或外部知識。
- 論點用一般投資人看得懂的中文，不要寫變數名稱、模型分數或排名數字。
- 論點中的每個數字都必須原樣出自輸入（factors、重大訊息或新聞標題），不得自行推算或換算；
  引用新聞或重大訊息時註明「據新聞」或「據公告」。
- 你沒有選股權，不能建議其他股票，也不能調整權重。
- 只有在證據顯示下列重大負面事件時才否決：{"、".join(VETO_CATEGORIES)}。
  例如：會計師出具保留或無法表示意見、財報無法如期公告、聲請重整或破產、跳票或退票、
  董事長或高層涉案遭羈押或起訴、主管機關重大處分、銀行帳戶或資產遭凍結、大股東質押遭斷頭、
  經營權爭議導致董事會無法運作、重大訴訟可能影響繼續經營。
- 下列屬例行公告，不得據以否決：股利分派、股東會、法說會、取得或處分一般設備、更名、
  董事會例行決議、自結損益、澄清媒體報導且無實質負面、人事例行異動、背書保證或資金貸與的例行公告。
- 否決時 evidence 必須逐字引用輸入中重大訊息的「subject」或新聞的「title」。
- 輸出單一 JSON 物件，欄位：
  stock_id（字串）、thesis（字串陣列 1–5 條）、risks（字串陣列）、veto（布林）、
  veto_category（{"／".join(VETO_CATEGORIES)} 之一，或 null）、evidence（字串陣列）、
  confidence（high／medium／low）。"""


@dataclass
class Review:
    stock_id: str
    thesis: list[str]
    risks: list[str]
    veto: bool
    veto_category: str | None
    evidence: list[str]
    confidence: str
    provider: str = ""
    model: str = ""
    notes: list[str] = field(default_factory=list)
    ungrounded_numbers: list[str] = field(default_factory=list)


def validate(d: dict) -> None:
    """schema 驗證；不合格拋 ValueError → llm.complete_json 會重試。"""
    for k in ("stock_id", "thesis", "risks", "veto", "veto_category", "evidence", "confidence"):
        if k not in d:
            raise ValueError(f"缺欄位 {k}")
    if not isinstance(d["thesis"], list) or not 1 <= len(d["thesis"]) <= 6 or \
            not all(isinstance(x, str) and x.strip() for x in d["thesis"]):
        raise ValueError("thesis 必須是 1–5 條非空字串")
    if not isinstance(d["veto"], bool):
        raise ValueError("veto 必須是布林值")
    if d["veto"] and d["veto_category"] not in VETO_CATEGORIES:
        raise ValueError(f"veto_category 不在允許清單：{d['veto_category']}")
    if d["veto"] and not d["evidence"]:
        raise ValueError("否決必須附 evidence")
    if d["confidence"] not in CONFIDENCE:
        raise ValueError(f"confidence 不合法：{d['confidence']}")


def _norm(s: str) -> str:
    return re.sub(r"[\s「」『』（）()：:，,。.、\"'“”]", "", str(s))


def evidence_matches(ev: str, sources: list[str]) -> bool:
    e = _norm(ev)
    if len(e) < 4:
        return False
    for s in map(_norm, sources):
        if not s:
            continue
        if e in s or s[:30] in e or difflib.SequenceMatcher(None, e[:80], s[:80]).ratio() >= 0.6:
            return True
    return False


_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def ungrounded(texts: list[str], ctx: dict) -> list[str]:
    """論點中出現、但在輸入任何地方都找不到的數字（可能是模型捏造或自行換算）。"""
    src = json.dumps(ctx, ensure_ascii=False).replace(",", "")
    out = []
    for t in texts:
        for n in _NUM.findall(t):
            n2 = n.replace(",", "")
            if len(n2.replace(".", "")) < 2:      # 個位數（例如「6 個月」「第 3 名」）不檢查
                continue
            if n2 not in src and n2.rstrip("0").rstrip(".") not in src:
                out.append(n)
    return sorted(set(out))


def build_messages(ctx: dict) -> list[dict]:
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(ctx, ensure_ascii=False, default=str)}]


def review(ctx: dict, chain: list | None = None, session=None) -> Review:
    """ctx：stock_id、name、track、factors、guard_warnings、material_info[{date,subject,detail}]、news[{date,title,source}]。"""
    c = llm.complete_json(build_messages(ctx), validate, chain=chain, session=session)
    d = c.data
    r = Review(str(ctx["stock_id"]), d["thesis"][:5], list(d.get("risks") or []), d["veto"],
               d["veto_category"] if d["veto"] else None, list(d.get("evidence") or []),
               d["confidence"], c.provider, c.model)
    r.ungrounded_numbers = ungrounded(r.thesis + r.risks, ctx)
    if r.ungrounded_numbers:
        r.notes.append(f"論點中的數字在輸入資料裡找不到（需人工查證）：{'、'.join(r.ungrounded_numbers)}")
    if str(d["stock_id"]) != r.stock_id:
        r.notes.append(f"模型回傳的 stock_id（{d['stock_id']}）與輸入不符，已以輸入為準")
    if r.veto:
        sources = [m.get("subject", "") for m in ctx.get("material_info", [])] + \
                  [n.get("title", "") for n in ctx.get("news", [])]
        if not any(evidence_matches(e, sources) for e in r.evidence):
            r.notes.append("否決的引用對不上任何輸入證據 → 否決無效，降為警示")
            r.risks = [f"（未採納的否決：{r.veto_category}）", *r.risks]
            r.veto, r.veto_category = False, None
    return r
