#!/usr/bin/env python3
"""環境健檢 —— 不依賴 twquant 套件是否已安裝，任何情況下都能執行。

    uv run python scripts/doctor.py
    # 或未裝 uv：  python3 scripts/doctor.py
"""
from __future__ import annotations

import os
import platform
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))   # 即使專案未安裝也能匯入

OK, BAD, WARN = "  OK  ", " FAIL ", " WARN "
problems: list[str] = []


def line(status: str, msg: str) -> None:
    print(f"[{status}] {msg}")


print(f"專案路徑：{ROOT}\n")

# 1. Python 與平台
line(OK, f"Python {platform.python_version()} on {platform.system()} {platform.machine()}")
if sys.version_info < (3, 10):  # noqa: UP036 —— doctor 必須能在任何 Python 下執行
    problems.append("Python 版本低於 3.10，請用 uv 或 pyenv 安裝較新版本")
    line(BAD, "Python 版本過舊")

# 2. 虛擬環境是否為本機平台
venv_cfg = ROOT / ".venv" / "pyvenv.cfg"
in_venv = sys.prefix != sys.base_prefix
if not venv_cfg.exists():
    line(WARN, ".venv 不存在 —— 請執行 uv sync")
    problems.append("尚未建立 .venv：執行 `uv sync`")
else:
    so = list((ROOT / ".venv").rglob("*linux-gnu.so"))
    if so and platform.system() == "Darwin":
        line(BAD, f".venv 是 Linux 版（找到 {len(so)} 個 linux-gnu.so），macOS 無法使用")
        problems.append("刪掉重建：`rm -rf .venv && uv sync`")
    else:
        line(OK, f".venv 存在且平台相符（目前{'在' if in_venv else '不在'} venv 中執行）")

# 3. 依賴套件
missing = []
for mod in ("requests", "pandas", "pyarrow", "duckdb", "yaml", "dotenv", "tqdm"):
    try:
        __import__(mod)
    except ImportError:
        missing.append(mod)
if missing:
    line(BAD, f"缺少套件：{missing}")
    problems.append("安裝依賴：`uv sync`")
else:
    line(OK, "依賴套件齊全")

# 4. 專案套件是否已安裝（可 import twquant）
try:
    import twquant
    src = Path(twquant.__file__).parent
    line(OK, f"twquant 可匯入（{src}）")
except ImportError:
    line(WARN, "twquant 未安裝到環境中 —— scripts/ 內的腳本仍可執行（已自動加入 src 路徑），"
               "但 `python -c \"import twquant\"` 會失敗。執行 `uv sync` 可修正。")

# 5. .env 與 token（不印出內容）
env = ROOT / ".env"
if not env.exists():
    line(BAD, ".env 不存在 —— 執行 `cp .env.example .env` 後填入 token")
    problems.append("建立 .env")
else:
    raw = env.read_text(encoding="utf-8")
    m = re.search(r"^\s*FINMIND_TOKEN\s*=\s*(.*)$", raw, re.MULTILINE)
    val = (m.group(1) if m else "").strip()
    if not m:
        line(BAD, ".env 中找不到 FINMIND_TOKEN 這一行")
        problems.append("在 .env 加入 FINMIND_TOKEN=<你的key>")
    elif not val:
        line(WARN, "FINMIND_TOKEN 為空 —— 可執行但速率降為 300 req/hr（註冊後為 600）")
    else:
        issues = []
        if val[0] in "\"'" or val[-1] in "\"'":
            issues.append("含引號")
        if val != val.strip():
            issues.append("含空白")
        if len(val) < 20:
            issues.append(f"長度僅 {len(val)}，看起來不完整")
        if issues:
            line(BAD, f"FINMIND_TOKEN 格式有問題（{', '.join(issues)}）—— = 後面直接接 key，不要引號或空格")
            problems.append("修正 .env 中 FINMIND_TOKEN 的格式")
        else:
            line(OK, f"FINMIND_TOKEN 已設定（長度 {len(val)}）")

    # 確認 dotenv 真的讀得到（這才是程式實際走的路徑）
    try:
        from dotenv import load_dotenv
        load_dotenv(env)
        line(OK if os.getenv("FINMIND_TOKEN") else WARN,
             f"python-dotenv 讀取結果：{'成功' if os.getenv('FINMIND_TOKEN') else '讀到空值'}")
    except ImportError:
        pass

# 6. 設定檔
for f in ("config/universe.yaml", "config/datasets.yaml"):
    line(OK if (ROOT / f).exists() else BAD, f)
    if not (ROOT / f).exists():
        problems.append(f"缺少 {f}")

print()
if problems:
    print("待處理：")
    for i, p in enumerate(problems, 1):
        print(f"  {i}. {p}")
    sys.exit(1)
print("環境正常，可以執行 scripts/verify_finmind.py")
