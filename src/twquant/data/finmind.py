"""FinMind API client。

三個設計重點：
1. 限流器以「滑動視窗」實作，而非固定睡眠 —— 回補 15 年要跑 25 小時，
   固定睡眠會浪費掉 30% 以上的可用額度。
2. 對 402（額度用盡）與 429 採指數退避；對 4xx 其他錯誤直接拋出，不盲目重試。
3. 呼叫端拿到的永遠是 DataFrame，空結果回傳空 DataFrame 而非 None，
   讓上游不需要到處寫 if x is None。
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field

import pandas as pd
import requests

from ..settings import datasets_config, finmind_token

log = logging.getLogger(__name__)


class FinMindQuotaExhausted(RuntimeError):
    """額度用盡且退避後仍未恢復 —— 呼叫端應存檔並稍後續跑。"""


@dataclass
class RateLimiter:
    """滑動視窗限流：確保任意 1 小時內的請求數不超過 max_per_hour。"""

    max_per_hour: int
    _stamps: deque[float] = field(default_factory=deque)

    def acquire(self) -> None:
        now = time.monotonic()
        window_start = now - 3600
        while self._stamps and self._stamps[0] < window_start:
            self._stamps.popleft()
        if len(self._stamps) >= self.max_per_hour:
            sleep_for = self._stamps[0] + 3600 - now + 1
            log.info("限流：等待 %.0f 秒（已用 %d/%d）", sleep_for, len(self._stamps), self.max_per_hour)
            time.sleep(max(sleep_for, 1))
            return self.acquire()
        self._stamps.append(time.monotonic())

    @property
    def used(self) -> int:
        return len(self._stamps)


class FinMindClient:
    def __init__(self, token: str | None = None, requests_per_hour: int | None = None):
        cfg = datasets_config()["api"]
        self.base_url: str = cfg["base_url"]
        self.timeout: int = cfg["timeout_seconds"]
        self.max_retries: int = cfg["max_retries"]
        self.backoff_base: int = cfg["backoff_base_seconds"]
        self.token = token if token is not None else finmind_token()
        rph = requests_per_hour or cfg["requests_per_hour"]
        if not self.token:
            rph = min(rph, 280)  # 未註冊上限 300/hr
            log.warning("未設定 FINMIND_TOKEN，速率降為 %d/hr。註冊可提升至 600/hr。", rph)
        self.limiter = RateLimiter(max_per_hour=rph)
        self.session = requests.Session()

    def get(
        self,
        dataset: str,
        *,
        data_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        **extra,
    ) -> pd.DataFrame:
        params: dict[str, str] = {"dataset": dataset}
        if data_id:
            params["data_id"] = data_id
        if start_date:
            params["start_date"] = start_date
        if end_date:
            params["end_date"] = end_date
        if self.token:
            params["token"] = self.token
        params.update({k: str(v) for k, v in extra.items() if v is not None})

        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            self.limiter.acquire()
            try:
                resp = self.session.get(self.base_url, params=params, timeout=self.timeout)
            except requests.RequestException as e:
                last_err = e
                self._backoff(attempt, f"網路錯誤 {e}")
                continue

            if resp.status_code in (402, 429):
                self._backoff(attempt, f"額度/頻率限制 HTTP {resp.status_code}")
                continue
            if resp.status_code >= 500:
                self._backoff(attempt, f"伺服器錯誤 HTTP {resp.status_code}")
                continue
            if resp.status_code != 200:
                raise RuntimeError(f"FinMind {dataset} HTTP {resp.status_code}: {resp.text[:200]}")

            payload = resp.json()
            if payload.get("status") not in (200, None):
                msg = str(payload.get("msg", ""))
                if "reach the limit" in msg.lower() or payload.get("status") == 402:
                    self._backoff(attempt, f"額度訊息：{msg}")
                    continue
                raise RuntimeError(f"FinMind {dataset} 回應異常：{payload.get('status')} {msg}")

            rows = payload.get("data") or []
            return pd.DataFrame(rows)

        raise FinMindQuotaExhausted(
            f"{dataset} 重試 {self.max_retries} 次後仍失敗；最後錯誤：{last_err}"
        )

    def _backoff(self, attempt: int, reason: str) -> None:
        wait = self.backoff_base * (2**attempt)
        log.warning("退避 %ds（第 %d 次）：%s", wait, attempt + 1, reason)
        time.sleep(wait)
