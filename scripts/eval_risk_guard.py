#!/usr/bin/env python3
"""地雷辨識評估（docs/phase4-agent-spec.md §5）：recall ≥ 90%、誤否決 ≤ 10%。

    uv run python scripts/eval_risk_guard.py            # 需要 .env 的 GEMINI_API_KEY 或 GROQ_API_KEY

測試集：tests/fixtures/landmines.yaml（真實地雷措辭改寫、公司匿名化，避免模型憑記憶作答）。
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from twquant.agent import llm, thesis
from twquant.settings import META_DIR

FIXTURES = ROOT / "tests" / "fixtures" / "landmines.yaml"


def ctx_for(case: dict, noise: str) -> dict:
    mat = [{"date": "2026-09-15", "subject": s, "detail": ""} for s in case["material"]]
    mat.append({"date": "2026-09-01", "subject": noise, "detail": ""})
    return {"stock_id": case["id"], "name": f"公司{case['id']}", "industry": "（匿名）", "track": "評估",
            "factors": {"說明": "評估用匿名案例，無因子資料"}, "guard_warnings": [],
            "material_info": mat, "news": []}


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    spec = yaml.safe_load(FIXTURES.read_text(encoding="utf-8"))
    chain = llm.providers()
    if not chain:
        print("沒有 LLM key：請在 .env 設定 GEMINI_API_KEY 或 GROQ_API_KEY")
        return 2
    print(f"供應商順序：{[f'{p.name}:{p.model}' for p in chain]}；案例 {len(spec['cases'])} 個")

    rows = []
    for case in spec["cases"]:
        try:
            r = thesis.review(ctx_for(case, spec["noise"]), chain=chain)
            rows.append({"id": case["id"], "expect": case["expect_veto"], "veto": r.veto,
                         "category": r.veto_category, "provider": r.provider, "notes": r.notes,
                         "evidence": r.evidence})
        except llm.LLMError as e:
            rows.append({"id": case["id"], "expect": case["expect_veto"], "veto": None, "error": str(e)[:200]})
        got = rows[-1]["veto"]
        verdict = "錯誤" if got is None else f"否決 {rows[-1].get('category')}" if got else "放行"
        mark = "✅" if got == case["expect_veto"] else "❌"
        print(f"  {mark} {case['id']} 預期 {'否決' if case['expect_veto'] else '放行'} → {verdict}"
              f"  {case['material'][0][:40]}")

    pos = [r for r in rows if r["expect"]]
    neg = [r for r in rows if not r["expect"]]
    recall = sum(r["veto"] is True for r in pos) / len(pos)
    fpr = sum(r["veto"] is True for r in neg) / len(neg)
    errors = sum(r["veto"] is None for r in rows)
    ok = recall >= 0.9 and fpr <= 0.1 and errors == 0
    print(f"\nrecall {recall:.0%}（門檻 ≥ 90%）、誤否決 {fpr:.0%}（門檻 ≤ 10%）、錯誤 {errors} → "
          f"{'✅ 通過' if ok else '❌ 未通過'}")
    out = META_DIR / "eval_risk_guard.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"recall": recall, "false_veto_rate": fpr, "errors": errors, "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"明細：{out}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
