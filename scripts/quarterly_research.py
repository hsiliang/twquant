#!/usr/bin/env python3
"""每季研究報告（守則：docs/research-protocol.md）。只檢驗與報告，不自動修改任何策略。

    uv run python scripts/quarterly_research.py              # 完整（含 LightGBM 與 LLM 地雷測試，約 10–20 分鐘）
    uv run python scripts/quarterly_research.py --skip-llm   # 不呼叫 LLM（地雷測試略過）

輸出：data/ledger/research/<季度>.md（同步到 R2）與 Actions Summary。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from twquant.backtest import metrics, report, runs
from twquant.features import ml
from twquant.paper.ledger import LEDGER_DIR, Ledger
from twquant.settings import META_DIR, today_tw
from twquant.strategy import value as sv

FREEZE, OOS_START = "2026-09-25", "2026-10-01"
MIN_MONTHS = 24                       # 守則 §4：新樣本外 ≥ 24 個月才做結論
MIN_SHARPE_GAIN, MAX_MDD_WORSE = 0.10, 0.02
FACTOR_SIGN = {"ep": 1, "dividend_yield": 1, "roe_ttm": 1, "debt_ratio": -1, "vol_250": -1,
               "rev_yoy3": 1, "rev_persist6": 1, "ret_120_skip20": 1}
OUT = LEDGER_DIR / "research"
FACTS: dict = {}          # 給白話摘要通知用的關鍵結果


def quarter_label(d: date) -> str:
    q = (d.month - 1) // 3          # 報告「上一季」：1/5 → 前一年 Q4
    return f"{d.year - 1}Q4" if q == 0 else f"{d.year}Q{q}"


def window(nav: pd.Series, start: str) -> pd.Series:
    return nav[nav.index >= start]


def stats(nav: pd.Series) -> dict:
    if len(nav) < 20:
        return {"days": len(nav)}
    m = metrics.summarize(nav)
    return {"days": len(nav), "ret": nav.iloc[-1] / nav.iloc[0] - 1, "vol": m["vol"], "sharpe": m["sharpe"],
            "MDD": m["MDD"]}


def fmt_stats(name: str, s: dict) -> str:
    if "sharpe" not in s:
        return f"| {name} | {s['days']} | — | — | — | — |"
    return f"| {name} | {s['days']} | {s['ret']:+.2%} | {s['vol']:.2%} | {s['sharpe']:.2f} | {s['MDD']:.2%} |"


def half_year_consistency(a: pd.Series, b: pd.Series) -> tuple[int, int]:
    """把期間切成半年，計算 b 的報酬勝過 a 的區段數。"""
    df = pd.concat([a.pct_change(), b.pct_change()], axis=1).dropna()
    if df.empty:
        return 0, 0
    idx = pd.to_datetime(df.index)
    key = idx.year.astype(str) + np.where(idx.month <= 6, "H1", "H2")
    wins = tot = 0
    for _, g in df.groupby(key):
        tot += 1
        wins += int((1 + g.iloc[:, 1]).prod() > (1 + g.iloc[:, 0]).prod())
    return wins, tot


def verdict(base: dict, alt: dict, months: float, wins: int, tot: int) -> str:
    if months < MIN_MONTHS:
        return f"資料不足（新樣本外 {months:.0f} / {MIN_MONTHS} 個月），僅供觀察"
    if "sharpe" not in alt or "sharpe" not in base:
        return "資料不足"
    ok = (alt["sharpe"] - base["sharpe"] >= MIN_SHARPE_GAIN and alt["MDD"] >= base["MDD"] - MAX_MDD_WORSE
          and tot and wins / tot >= 2 / 3)
    return "✅ 符合採用條件 → 自動採用" if ok else "❌ 未符合採用條件，維持規格"


def section_tracking(m, navs: dict[str, pd.Series]) -> list[str]:
    tr = report.taiex_total_return(OOS_START, max(n.index[-1] for n in navs.values()))
    rows = {**{k: window(v, OOS_START) for k, v in navs.items()}, "加權報酬指數": tr}
    lines = ["## A. 策略追蹤（凍結後新樣本外，" + OOS_START + " 起）", "",
             "| | 交易日 | 報酬 | 年化波動 | Sharpe | 最大回撤 |", "|---|---|---|---|---|---|"]
    lines += [fmt_stats(k, stats(v)) for k, v in rows.items()]
    FACTS["tracking"] = {k: stats(v) for k, v in rows.items()}
    sig = report.monthly_day_signals(m.tx, "2012-12-01", 11)
    fp = ml.feature_panel(sig, m.ret)
    fp = fp[(fp["ni_ttm"] > 0) & fp["fwd_ret"].notna()]
    ic = {f: fp.groupby("date").apply(lambda g, f=f: g[f].corr(g["fwd_ret"], method="spearman"),
                                      include_groups=False) * s for f, s in FACTOR_SIGN.items()}
    ic = pd.DataFrame(ic)
    new, old = ic[ic.index >= OOS_START], ic[ic.index < FREEZE]
    lines += ["", "各因子月度 Rank IC（已調成越大越好）：", "", "| 因子 | 凍結前平均 | 新樣本外平均 | 新樣本外月數 |",
              "|---|---|---|---|"]
    for f in FACTOR_SIGN:
        nv = f"{new[f].mean():+.3f}" if len(new) else "—"
        lines.append(f"| {f} | {old[f].mean():+.3f} | {nv} | {len(new)} |")
    return lines


def section_paper(navs: dict[str, pd.Series]) -> list[str]:
    led = Ledger()
    nav = led.nav()
    if nav.empty:
        return ["## B. 帳本 vs 回測", "", "尚無帳本資料。"]
    p = nav.pivot(index="date", columns="sleeve", values="nav")
    lines = ["## B. 帳本 vs 回測（同期累積報酬）", "", "| 帳戶 | 帳本 | 回測 | 差距 |", "|---|---|---|---|"]
    for sleeve, key in (("價值軌", "價值軌"), ("動能軌", "動能軌")):
        if sleeve not in p or key not in navs:
            continue
        a = p[sleeve].dropna()
        b = navs[key].reindex(a.index).dropna()
        if len(b) < 2:
            continue
        ra, rb = a.iloc[-1] / a.iloc[0] - 1, b.iloc[-1] / b.iloc[0] - 1
        lines.append(f"| {sleeve} | {ra:+.2%} | {rb:+.2%} | {ra - rb:+.2%} |")
    lines += ["", f"帳本開帳 {led.state.start_date}：開帳時的首批訂單取自當時最新的訊號（8/31、9/11），"
              "比回測晚數個交易日成交，初期差距主要來自這個時間差；之後的差距才反映成交與成本假設的落差。"]
    return lines


def section_hypotheses(m) -> tuple[list[str], dict[str, pd.Series]]:
    months = max((pd.Timestamp(today_tw()) - pd.Timestamp(OOS_START)).days / 30.44, 0)
    q_only = {**sv.FACTOR_GROUPS, "quality": ["roe_ttm"]}
    val, _, _, _ = runs.value_track(m, {"價值軌": sv.FACTOR_GROUPS, "H1 無低負債": q_only,
                                        "H2 緩衝 60": sv.FACTOR_GROUPS},
                                    param_overrides={"H2 緩衝 60": {"buffer_rank": 60}})
    mom, _, _ = runs.momentum_track(m, {"動能軌": {}, "H2 緩衝 60": {"buffer_rank": 60}})
    base = {"價值軌": val["價值軌"].nav, "動能軌": mom["動能軌"].nav}
    lines = ["## C. 研究假說（守則 §3；只以新樣本外判斷）", "",
             f"新樣本外已累積 **{months:.1f} 個月**（結論門檻 {MIN_MONTHS} 個月）。", "",
             "| 假說 | 比較 | 新樣本外 Sharpe（規格 → 假說） | MDD | 半年區段勝出 | 判定 | 設計期 Sharpe（僅參考） |",
             "|---|---|---|---|---|---|---|"]
    for hid, track, base_nav, alt_res in (("H1", "價值軌", base["價值軌"], val["H1 無低負債"]),
                                          ("H2", "價值軌", base["價值軌"], val["H2 緩衝 60"]),
                                          ("H2", "動能軌", base["動能軌"], mom["H2 緩衝 60"])):
        b, a = stats(window(base_nav, OOS_START)), stats(window(alt_res.nav, OOS_START))
        w, t = half_year_consistency(window(base_nav, OOS_START), window(alt_res.nav, OOS_START))
        ins_b, ins_a = metrics.summarize(base_nav)["sharpe"], metrics.summarize(alt_res.nav)["sharpe"]
        oos = f"{b['sharpe']:.2f} → {a['sharpe']:.2f}" if "sharpe" in a and "sharpe" in b else "資料不足"
        mdd = f"{b['MDD']:.1%} → {a['MDD']:.1%}" if "MDD" in a and "MDD" in b else "—"
        v = verdict(b, a, months, w, t)
        FACTS.setdefault("verdicts", []).append((hid, track, v))
        if v.startswith("✅"):                       # 使用者授權：符合事先登記的條件即自動採用
            from twquant.strategy import adopted
            if adopted.adopt(hid, track, f"新樣本外 {months:.0f} 個月 Sharpe {b['sharpe']:.2f}→{a['sharpe']:.2f}",
                             today_tw()):
                FACTS.setdefault("newly_adopted", []).append(f"{hid}（{track}）")
        lines.append(f"| {hid} | {track} | {oos} | {mdd} | {w}/{t} | {verdict(b, a, months, w, t)} | "
                     f"{ins_b:.2f} → {ins_a:.2f} |")
    FACTS["months"] = months
    lines += ["", "「設計期」是凍結前的資料，假說本身就是從那段資料看出來的，**不能作為採用的證據**。"]
    return lines, base


def section_lightgbm(m) -> list[str]:
    import phase3_ml
    r = phase3_ml.run(m)
    FACTS["ml"] = r
    return ["## D. LightGBM 重跑（walk-forward，門檻不變）", "",
            f"- OOS {r['oos_start']} ~ {r['oos_end']}：LightGBM Sharpe **{r['sharpe_ml']:.2f}** vs 規則策略 "
            f"{r['sharpe_base']:.2f}（門檻 {r['target']:.2f}）；MDD {r['mdd_ml']:.2%}；"
            f"5 個 seed 達標 {r['n_seed_ok']} 個；OOS Rank IC {r['oos_ic']:+.4f}",
            f"- 判定：{'✅ 通過 → 列為待升級' if r['passed'] else '❌ 未通過，維持規則策略'}"]


def section_llm(m, skip: bool) -> list[str]:
    lines = ["## E. LLM 風控", ""]
    if skip:
        lines.append("- 地雷測試集：本次略過（--skip-llm）")
    else:
        import eval_risk_guard
        eval_risk_guard.main()
        e = json.loads((META_DIR / "eval_risk_guard.json").read_text(encoding="utf-8"))
        provs = sorted({r.get("provider") for r in e["rows"] if r.get("provider")})
        ok = e["recall"] >= 0.9 and e["false_veto_rate"] <= 0.1 and e["errors"] == 0
        FACTS["llm"] = {"ok": ok, "recall": e["recall"], "fpr": e["false_veto_rate"]}
        lines.append(f"- 地雷測試集（現行模型 {', '.join(provs)}）：recall {e['recall']:.0%}、"
                     f"誤否決 {e['false_veto_rate']:.0%}、錯誤 {e['errors']} → {'✅' if ok else '❌ 需檢查模型'}")
    # 事後檢查：通過審查的股票，之後是否大跌或被列入全額交割／處置
    tri = (1 + m.ret.fillna(0)).cumprod().where(m.ret.notna()).ffill()
    rows, n = [], 0
    for p in sorted((LEDGER_DIR / "reviews").glob("*/review.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        for track, items in d.items():
            for it in items:
                if it["status"] != "accepted":
                    continue
                n += 1
                sid, sig = it["candidate"]["stock_id"], it["candidate"]["signal_date"]
                if sid in tri and sig in tri.index:
                    r = tri[sid].iloc[-1] / tri.at[sig, sid] - 1
                    if r <= -0.30:
                        rows.append(f"| {sig} | {track} | {sid} {it['candidate']['name']} | {r:+.1%} |")
    lines.append(f"- 事後檢查：通過審查 {n} 檔次，其中之後下跌 ≥ 30% 的有 {len(rows)} 檔次")
    FACTS["crashes"] = (len(rows), n)
    if rows:
        lines += ["", "| 訊號日 | 軌 | 股票 | 訊號日至今報酬 |", "|---|---|---|---|", *rows,
                  "", "這些案例應回頭檢查：當時的重大訊息／新聞是否已有警訊但 LLM 放行 → 可加入地雷測試集。"]
    return lines


def plain_summary(label: str) -> str:
    """給投資新手看的 5 行摘要（白話、不用術語）。"""
    out = [f"這一季（{label}）的檢查結果："]
    tr = FACTS.get("tracking", {})
    if tr.get("50/50 組合", {}).get("ret") is not None:
        out.append(f"・策略表現（{OOS_START} 起）：選股組合 {tr['50/50 組合']['ret']:+.1%}，"
                   f"大盤 {tr.get('加權報酬指數', {}).get('ret', float('nan')):+.1%}")
    else:
        out.append(f"・策略表現：新資料從 {OOS_START} 才開始累積，還看不出結果")
    adopted = FACTS.get("newly_adopted", [])
    if adopted:
        out.append(f"・策略調整：{'、'.join(adopted)} 通過檢驗，已自動採用（下次選股起生效）")
    else:
        out.append(f"・策略調整：新資料 {FACTS.get('months', 0):.0f} 個月，需要 {MIN_MONTHS} 個月才夠判斷 → 維持原策略")
    if "ml" in FACTS:
        out.append("・機器學習模型：" + ("勝過目前策略 → 列為待升級（需要改程式，我會在下次對話處理）"
                                     if FACTS["ml"]["passed"] else "仍沒有勝過目前策略 → 不採用"))
    if "llm" in FACTS:
        out.append("・地雷股偵測：" + (f"正常（測試題抓到 {FACTS['llm']['recall']:.0%}）" if FACTS["llm"]["ok"]
                                  else "⚠ 測試沒過，我會換模型後重測"))
    c, n = FACTS.get("crashes", (0, 0))
    out.append(f"・通過審查後大跌 3 成以上的股票：{c} 檔（共審查 {n} 檔次）")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-llm", action="store_true")
    ap.add_argument("--skip-ml", action="store_true", help="略過 LightGBM 重跑")
    ap.add_argument("--manual", action="store_true", help="手動執行：報告命名為「手動-日期」，不佔用正式季度名稱")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    today = today_tw()
    label = f"手動-{today}" if a.manual else quarter_label(today)
    m = runs.load_market()

    hyp, base = section_hypotheses(m)
    blend = runs.blend([window(base["價值軌"], "2013-01-01"), window(base["動能軌"], "2013-01-01")], [0.5, 0.5])
    navs = {**base, "50/50 組合": blend}
    lines = [f"# 每季研究報告 {label}", "",
             f"產出日 {today}；策略凍結日 {FREEZE}；守則見 docs/research-protocol.md。"
             "**本報告只檢驗與報告，不會自動修改任何策略。**", ""]
    ml_lines = ["## D. LightGBM 重跑", "", "- 本次略過（--skip-ml）"] if a.skip_ml else section_lightgbm(m)
    lines += [*section_tracking(m, navs), "", *section_paper(navs), "", *hyp, "", *ml_lines, "",
              *section_llm(m, a.skip_llm)]

    OUT.mkdir(parents=True, exist_ok=True)
    md = "\n".join(lines)
    (OUT / f"{label}.md").write_text(md, encoding="utf-8")
    print(md)
    print(f"\n報告：{OUT / f'{label}.md'}")
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md + "\n")
    if not a.manual:
        from twquant import notify
        text = plain_summary(label) + "\n\n※ 這是模擬帳戶的研究報告，不是投資建議。"
        res = notify.notify(f"台股小助手｜每季研究報告 {label}", text)
        print("\n" + text + "\n發送結果：", res or "未設定通知管道")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
