"""資料湖同步的合成斷言（假 S3，不需網路與憑證）。

雲端排程每天在全新機器上 pull → 更新 → push；這裡鎖住：
只傳有變動的檔、pull 還原完整內容、中斷不留半個檔、不刪遠端、只同步 raw 與 checkpoints。
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from twquant import storage


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.uploads = 0
        self.fail_download = False

    def get_paginator(self, _):
        outer = self

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k, "ETag": f'"{hashlib.md5(v).hexdigest()}"'}
                                    for k, v in outer.objects.items() if k.startswith(Prefix)]}
        return P()

    def upload_file(self, path, bucket, key, Config=None):
        self.objects[key] = Path(path).read_bytes()
        self.uploads += 1

    def download_file(self, bucket, key, path, Config=None):
        if self.fail_download:
            Path(path).write_bytes(b"half")
            raise ConnectionError("中斷")
        Path(path).write_bytes(self.objects[key])


def _tree(root: Path, files: dict[str, bytes]) -> None:
    for k, v in files.items():
        p = root / k
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(v)


def main() -> int:
    fails: list[str] = []

    def check(label, cond, detail=""):
        if not cond:
            fails.append(f"{label} {detail}")

    s3 = FakeS3()
    storage._client = lambda: (s3, "bucket", None)
    a = Path(tempfile.mkdtemp(prefix="lake_a_"))
    _tree(a, {"raw/price/year=2026/data.parquet": b"p26", "raw/price/year=2025/data.parquet": b"p25",
              "checkpoints/by_stock_price.json": b"{}", "meta/backtest_value/report.md": b"r"})

    p = storage.push(a)
    check("首次上傳 raw + checkpoints", len(p.transfer) == 3 and s3.uploads == 3, f"{p}")
    check("不同步 meta/", not any(k.startswith("lake/meta/") for k in s3.objects), f"{list(s3.objects)}")

    (a / "raw/price/year=2026/data.parquet").write_bytes(b"p26-new")
    p = storage.push(a)
    check("只上傳變動檔", p.transfer == ["raw/price/year=2026/data.parquet"] and s3.uploads == 4, f"{p}")

    b = Path(tempfile.mkdtemp(prefix="lake_b_"))
    p = storage.pull(b)
    check("新機器 pull 取回全部", len(p.transfer) == 3, f"{p}")
    check("內容一致", (b / "raw/price/year=2026/data.parquet").read_bytes() == b"p26-new", "")
    check("pull 冪等", storage.pull(b).transfer == [], "")

    (a / "raw/price/year=2025/data.parquet").write_bytes(b"p25-new")
    storage.push(a)
    s3.fail_download = True
    try:
        storage.pull(b)
        fails.append("下載中斷應拋出例外")
    except ConnectionError:
        pass
    check("中斷不覆蓋舊檔", (b / "raw/price/year=2025/data.parquet").read_bytes() == b"p25", "")
    s3.fail_download = False

    shutil.rmtree(a / "raw/price/year=2025")
    storage.push(a)
    check("不刪遠端", "lake/raw/price/year=2025/data.parquet" in s3.objects, "")

    if fails:
        for f in fails:
            print(f"  FAIL  {f}")
        return 1
    print("全部同步斷言通過 —— 增量上傳、完整還原、冪等、中斷保護、不刪遠端、只同步 raw 與 checkpoints。")
    return 0


def test_storage_sync():
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
