"""續跑檢查點：15 年回補約 25 小時，中斷是常態而非例外。"""
from __future__ import annotations

import json
from pathlib import Path

from ..settings import CHECKPOINT_DIR


class Checkpoint:
    def __init__(self, name: str):
        CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
        self.path: Path = CHECKPOINT_DIR / f"{name}.json"
        self._done: set[str] = set()
        if self.path.exists():
            self._done = set(json.loads(self.path.read_text()).get("done", []))

    def __contains__(self, key: str) -> bool:
        return key in self._done

    def add(self, key: str, flush: bool = False) -> None:
        self._done.add(key)
        if flush:
            self.save()

    def save(self) -> None:
        self.path.write_text(json.dumps({"done": sorted(self._done)}, ensure_ascii=False))

    @property
    def count(self) -> int:
        return len(self._done)
