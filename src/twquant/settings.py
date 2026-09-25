"""設定載入 —— 所有可調參數集中在 config/*.yaml，程式碼不硬編數字。"""
from __future__ import annotations

import os
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
CHECKPOINT_DIR = DATA_DIR / "checkpoints"
META_DIR = DATA_DIR / "meta"

load_dotenv(ROOT / ".env")


TZ_TAIPEI = ZoneInfo("Asia/Taipei")


def today_tw() -> date:
    """台北時區的今天。

    絕對不要用 date.today() —— 它取的是行程所在時區的日期。
    Cloud Run 預設跑在 UTC，台北 08:30 的盤前 Job 在 UTC 是前一天 00:30，
    會抓到錯誤的交易日區間，而且在台灣本機測試時完全正常，只有上雲後才出錯。
    """
    return datetime.now(TZ_TAIPEI).date()


def _load_yaml(name: str) -> dict[str, Any]:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return yaml.safe_load(f)


@cache
def universe_config() -> dict[str, Any]:
    return _load_yaml("universe.yaml")


@cache
def datasets_config() -> dict[str, Any]:
    return _load_yaml("datasets.yaml")


@cache
def account_config() -> dict[str, Any]:
    return _load_yaml("account.yaml")


def finmind_token() -> str:
    """未設 token 時仍可運作，但速率降為 300/hr。"""
    return os.getenv("FINMIND_TOKEN", "").strip()


def ensure_dirs() -> None:
    for d in (RAW_DIR, CHECKPOINT_DIR, META_DIR):
        d.mkdir(parents=True, exist_ok=True)
