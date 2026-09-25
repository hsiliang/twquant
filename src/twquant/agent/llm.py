"""OpenAI 相容 LLM client ＋ 備援路由（規格見 docs/phase4-agent-spec.md §4）。

依 config/llm.yaml 的順序嘗試供應商；沒有 key 的略過。每個供應商：
  - 依 requests_per_minute 自行限速（免費層超速會被封鎖）
  - HTTP 429／5xx 指數退避
  - 回應不是合法 JSON 或未通過 validate() → 重試，仍失敗就換下一個供應商
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache

import requests
import yaml

from ..settings import CONFIG_DIR

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """所有供應商都失敗。"""


class QuotaExhausted(LLMError):
    """免費額度用完（HTTP 429 RESOURCE_EXHAUSTED）—— 重試無用，本次執行暫停使用該供應商。"""


BREAKER_SECONDS = 900   # 額度用完的供應商暫停 15 分鐘（實測：gemini-3-flash 免費層只有 20 次/日）


@cache
def config() -> dict:
    with open(CONFIG_DIR / "llm.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


@dataclass
class Provider:
    name: str
    base_url: str
    api_key: str
    model: str
    rpm: int
    _stamps: list[float] = field(default_factory=list)
    dead_until: float = 0.0

    def _throttle(self) -> None:
        now = time.monotonic()
        self._stamps = [t for t in self._stamps if now - t < 60]
        if len(self._stamps) >= self.rpm:
            time.sleep(60 - (now - self._stamps[0]) + 0.5)
        self._stamps.append(time.monotonic())

    def chat(self, messages: list[dict], temperature: float, timeout: int, session=None) -> str:
        s = session or requests
        for attempt in range(3):
            self._throttle()
            r = s.post(self.base_url.rstrip("/") + "/chat/completions", timeout=timeout,
                       headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                       json={"model": self.model, "messages": messages, "temperature": temperature,
                             "response_format": {"type": "json_object"}})
            if r.status_code == 429 and ("RESOURCE_EXHAUSTED" in r.text or "quota" in r.text.lower()):
                raise QuotaExhausted(f"{self.name} 免費額度用完：{r.text[:200]}")
            if r.status_code in (429, 500, 502, 503, 504):
                wait = 10 * 2 ** attempt
                log.warning("%s HTTP %d，%ds 後重試", self.name, r.status_code, wait)
                time.sleep(wait)
                continue
            if r.status_code != 200:
                raise LLMError(f"{self.name} HTTP {r.status_code}: {r.text[:300]}")
            return r.json()["choices"][0]["message"]["content"] or ""
        raise LLMError(f"{self.name} 連續限流／伺服器錯誤")


def providers() -> list[Provider]:
    out = []
    for p in config()["providers"]:
        key = os.getenv(p["api_key_env"], "").strip()
        if key:
            out.append(Provider(p["name"], p["base_url"], key, p["model"], int(p["requests_per_minute"])))
    return out


def parse_json(text: str) -> dict:
    """容忍模型把 JSON 包在 ```json 區塊裡。"""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("回應中沒有 JSON 物件")
    return json.loads(m.group(0))


@dataclass
class Completion:
    data: dict
    provider: str
    model: str
    attempts: int


def complete_json(messages: list[dict], validate: Callable[[dict], None],
                  chain: list[Provider] | None = None, session=None) -> Completion:
    cfg = config()
    chain = providers() if chain is None else chain
    if not chain:
        raise LLMError("沒有可用的 LLM 供應商：請在 .env 設定 GEMINI_API_KEY 或 GROQ_API_KEY")
    errors, attempts = [], 0
    for p in chain:
        if p.dead_until > time.monotonic():
            errors.append(f"{p.name}: 額度用完，暫停中")
            continue
        for _ in range(cfg["max_retries_per_provider"] + 1):
            attempts += 1
            try:
                data = parse_json(p.chat(messages, cfg["temperature"], cfg["timeout_seconds"], session))
                validate(data)
                return Completion(data, p.name, p.model, attempts)
            except (ValueError, KeyError, TypeError) as e:          # JSON／schema 不合格 → 重試
                errors.append(f"{p.name}: {e}")
            except QuotaExhausted as e:                               # 額度用完 → 熔斷
                p.dead_until = time.monotonic() + BREAKER_SECONDS
                log.warning("%s 免費額度用完，暫停 %d 秒", p.name, BREAKER_SECONDS)
                errors.append(str(e)[:120])
                break
            except (LLMError, requests.RequestException) as e:        # 供應商不可用 → 換下一個
                errors.append(f"{p.name}: {e}")
                break
    raise LLMError("所有供應商都失敗：" + " | ".join(errors[-6:]))
