"""資料湖 ↔ 物件儲存（Cloudflare R2；任何 S3 相容服務皆可）同步。

雲端排程每次都在全新的機器上跑，資料湖必須放在機器之外：
  pull：下載遠端比本機新（或本機沒有）的檔案
  push：上傳本機內容與遠端不同的檔案
以 MD5 比對（單段上傳時 S3/R2 的 ETag 即 MD5），每日只會傳送被改寫的少數分區。
不做刪除 —— 分區檔只增不減，避免同步錯誤把遠端資料清空。

設定（環境變數或 .env）：
  R2_ACCOUNT_ID、R2_ACCESS_KEY_ID、R2_SECRET_ACCESS_KEY、R2_BUCKET
  S3_ENDPOINT_URL（選填；用 R2 以外的 S3 相容服務時覆寫端點，例如 Backblaze B2）
"""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from .settings import DATA_DIR

log = logging.getLogger(__name__)

SYNC_DIRS = ("raw", "checkpoints")          # meta/（回測報告、日誌）不同步
PREFIX = "lake/"
SINGLE_PART_LIMIT = 4 * 1024**3             # 小於此大小一律單段上傳，確保 ETag = MD5


@dataclass
class Plan:
    transfer: list[str]
    skipped: int


def _client():
    import boto3
    from boto3.s3.transfer import TransferConfig

    account = os.getenv("R2_ACCOUNT_ID", "").strip()
    endpoint = os.getenv("S3_ENDPOINT_URL", "").strip() or (
        f"https://{account}.r2.cloudflarestorage.com" if account else "")
    key, secret = os.getenv("R2_ACCESS_KEY_ID", "").strip(), os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    bucket = os.getenv("R2_BUCKET", "").strip()
    missing = [n for n, v in (("R2_ACCOUNT_ID 或 S3_ENDPOINT_URL", endpoint), ("R2_ACCESS_KEY_ID", key),
                              ("R2_SECRET_ACCESS_KEY", secret), ("R2_BUCKET", bucket)) if not v]
    if missing:
        raise RuntimeError(f"物件儲存設定不完整：缺 {', '.join(missing)}")
    s3 = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key,
                      aws_secret_access_key=secret, region_name="auto")
    return s3, bucket, TransferConfig(multipart_threshold=SINGLE_PART_LIMIT)


def _md5(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def local_index(root: Path = DATA_DIR) -> dict[str, Path]:
    out = {}
    for d in SYNC_DIRS:
        for p in (root / d).rglob("*"):
            if p.is_file() and not p.name.startswith("."):
                out[p.relative_to(root).as_posix()] = p
    return out


def remote_index(s3, bucket: str) -> dict[str, str]:
    """相對路徑 → ETag（MD5）。"""
    out: dict[str, str] = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for o in page.get("Contents", []):
            out[o["Key"][len(PREFIX):]] = o["ETag"].strip('"')
    return out


def plan_push(local: dict[str, Path], remote: dict[str, str]) -> Plan:
    todo = [k for k, p in local.items() if remote.get(k) != _md5(p)]
    return Plan(sorted(todo), len(local) - len(todo))


def plan_pull(local: dict[str, Path], remote: dict[str, str]) -> Plan:
    todo = [k for k, etag in remote.items() if k not in local or _md5(local[k]) != etag]
    return Plan(sorted(todo), len(remote) - len(todo))


def push(root: Path = DATA_DIR, dry_run: bool = False) -> Plan:
    s3, bucket, cfg = _client()
    plan = plan_push(local_index(root), remote_index(s3, bucket))
    if not dry_run:
        for k in plan.transfer:
            s3.upload_file(str(root / k), bucket, PREFIX + k, Config=cfg)
    log.info("push：上傳 %d、略過 %d", len(plan.transfer), plan.skipped)
    return plan


def pull(root: Path = DATA_DIR, dry_run: bool = False) -> Plan:
    s3, bucket, cfg = _client()
    plan = plan_pull(local_index(root), remote_index(s3, bucket))
    if not dry_run:
        for k in plan.transfer:
            dst = root / k
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(dst.suffix + ".part")
            s3.download_file(bucket, PREFIX + k, str(tmp), Config=cfg)
            tmp.replace(dst)          # 下載完成才替換，中斷不會留下半個 parquet
    log.info("pull：下載 %d、略過 %d", len(plan.transfer), plan.skipped)
    return plan
