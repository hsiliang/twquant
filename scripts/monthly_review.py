#!/usr/bin/env python3
"""每月候選審查（Layer B）：候選 → 確定性風控 → LLM 論點與否決 → 備取遞補 → 報告。

    uv run python scripts/monthly_review.py              # 需要 GEMINI_API_KEY 或 GROQ_API_KEY
    uv run python scripts/monthly_review.py --dry-run    # 只跑確定性規則（不呼叫 LLM）
    uv run python scripts/monthly_review.py --if-new-signal   # 雲端每日執行：有新訊號日才審查

--if-new-signal 以 data/checkpoints/review_state.json 記錄已審查的訊號日（會同步到 R2）。

輸出：data/meta/reviews/<日期>/review.md 與 review.json
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from dataclasses import asdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant.agent import candidates, llm, pipeline, sources, thesis
from twquant.backtest import runs
from twquant.data import lake
from twquant.data.twse_daily import TwseClient
from twquant.settings import CHECKPOINT_DIR, META_DIR, today_tw

STATE = CHECKPOINT_DIR / "review_state.json"

STATUS = {"accepted": "✅ 入選", "rule_veto": "⛔ 規則否決", "llm_veto": "⛔ LLM 否決", "error": "⚠ 待人工確認"}


def load_evidence(today):
    """風險清單用當下快照；重大訊息 = 資料湖累積 ＋ 今日。"""
    c = TwseClient()
    snap = sources.risk_snapshot(c, today)
    mat = sources.material_info(c)
    if lake.exists("material_info"):
        mat = pd.concat([lake.read("material_info"), mat], ignore_index=True).drop_duplicates(
            ["date", "time", "stock_id", "subject"])
    mat["stock_id"] = mat["stock_id"].astype(str)
    return snap, mat


def news_query(c: candidates.Candidate) -> str:
    name = re.sub(r"[-*].*$|\*", "", c.name).strip() or c.stock_id
    return f"{name} {c.stock_id}"


def render(decisions: dict[str, list[pipeline.Decision]], today, dry: bool) -> str:
    lines = [f"# 每月候選審查 {today}", "",
             "Layer A（規則策略）選股 → 確定性風控 → " + ("（乾跑：未呼叫 LLM）" if dry else "LLM 論點與否決") +
             " → 備取依排名遞補。LLM 不選股、不調權重。", ""]
    for track, ds in decisions.items():
        acc = [d for d in ds if d.status in ("accepted", "error")]
        vet = [d for d in ds if d.status in ("rule_veto", "llm_veto")]
        lines += [f"## {track}（訊號日 {ds[0].cand.signal_date if ds else '-'}）", "",
                  f"入選 {len(acc)} 檔、否決 {len(vet)} 檔", ""]
        for d in ds:
            c = d.cand
            head = f"### {STATUS[d.status]} {c.stock_id} {c.name}（{c.industry}，排名 {c.rank}）"
            if d.replaces:
                head += f" ← 遞補 {d.replaces}"
            lines.append(head)
            for f in d.flags:
                lines.append(f"- {'⛔' if f.level == 'veto' else '⚠'} {f.rule}：{f.detail}")
            if d.review:
                r = d.review
                if r.veto:
                    lines.append(f"- **否決理由（{r.veto_category}）**：{'；'.join(r.evidence)}")
                lines += [f"- 論點：{t}" for t in r.thesis]
                lines += [f"- 風險：{t}" for t in r.risks]
                lines += [f"- 備註：{n}" for n in r.notes]
                lines.append(f"- 模型：{r.provider} / {r.model}，信心 {r.confidence}")
            if d.error:
                lines.append(f"- LLM 失敗：{d.error}")
            lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只跑確定性規則，不呼叫 LLM")
    ap.add_argument("--if-new-signal", action="store_true", help="兩軌訊號日都已審查過就跳過")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    today = today_tw()
    chain = [] if a.dry_run else llm.providers()
    if not a.dry_run and not chain:
        print("沒有 LLM key：請在 .env 設定 GEMINI_API_KEY 或 GROQ_API_KEY，或加 --dry-run")
        return 2

    m = runs.load_market()
    cands = candidates.current(m)
    signals = {c.track: c.signal_date for c in cands}
    state = json.loads(STATE.read_text() or "{}") if STATE.exists() else {}
    if a.if_new_signal and all(state.get(t) == d for t, d in signals.items()):
        print(f"沒有新的訊號日（已審查：{state}），跳過。")
        return 0
    snap, mat = load_evidence(today)
    review_fn = None if a.dry_run else (lambda ctx: thesis.review(ctx, chain=chain))

    def news_fn(c):
        try:
            return sources.news(news_query(c))
        except Exception as e:  # 新聞只是輔助證據，抓不到不影響審查
            logging.warning("新聞抓取失敗 %s：%s", c.stock_id, e)
            return []

    decisions = {t: pipeline.run_track([c for c in cands if c.track == t], snap, mat, news_fn, review_fn, today)
                 for t in ("價值軌", "動能軌")}

    out = META_DIR / "reviews" / today.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    md = render(decisions, today, a.dry_run)
    (out / "review.md").write_text(md, encoding="utf-8")
    (out / "review.json").write_text(json.dumps(
        {t: [{"status": d.status, "candidate": asdict(d.cand), "flags": [asdict(f) for f in d.flags],
              "review": asdict(d.review) if d.review else None, "replaces": d.replaces, "error": d.error,
              "llm_input": d.context}
             for d in ds] for t, ds in decisions.items()}, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")
    print(md)
    print(f"\n報告：{out / 'review.md'}")
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):       # 雲端執行時顯示在 Actions 頁面
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md)
    if not a.dry_run:
        # 同步到 R2 的副本：雲端每次都是新機器，下單步驟要讀得到審查結果（data/meta 不同步）
        from twquant.paper.ledger import LEDGER_DIR
        keep = LEDGER_DIR / "reviews" / today.isoformat()
        keep.mkdir(parents=True, exist_ok=True)
        for f in ("review.json", "review.md"):
            (keep / f).write_bytes((out / f).read_bytes())
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(signals, ensure_ascii=False))
    covered = all(d.review is not None for ds in decisions.values() for d in ds if d.status == "accepted")
    return 0 if (a.dry_run or covered) else 1


if __name__ == "__main__":
    raise SystemExit(main())
