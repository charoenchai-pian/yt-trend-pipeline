"""Copy raw JSON between data/raw/ and S3. S3 keys mirror the local paths:

    data/raw/youtube/videos/dt=2026-12-30/data.json
    s3://<bucket>/raw/youtube/videos/dt=2026-12-30/data.json

Set S3_BUCKET to turn it on. Without it, the pipeline runs fully locally, as before.
Uploading a day twice overwrites the same keys, so reruns never create duplicates.

One-time setup, from the project root: copy the days collected before S3 existed.
    .venv/bin/python -m src.ingestion.s3_store --push-missing
"""
import argparse
import logging
import os
import sys
from datetime import date

import boto3
from dotenv import load_dotenv

from src.ingestion.extract import RAW_DIR, raw_path

log = logging.getLogger("s3")

# Channels go last, so a day that has its channels file is complete.
ENTITIES = ["search", "videos", "channels"]
LAST_ENTITY = ENTITIES[-1]


def bucket() -> str:
    return os.getenv("S3_BUCKET", "").strip()


def client():
    return boto3.client("s3")


def key(entity: str, day: date) -> str:
    return raw_path(entity, day).as_posix().removeprefix("data/")


def list_days(s3, entity: str = LAST_ENTITY) -> set[date]:
    """Days that have this entity in S3. With the default entity: the complete days."""
    prefix = f"raw/youtube/{entity}/dt="
    days = set()
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket(), Prefix=prefix):
        for obj in page.get("Contents", []):
            days.add(date.fromisoformat(obj["Key"].removeprefix(prefix).split("/")[0]))
    return days


def push_day(s3, day: date) -> None:
    for entity in ENTITIES:
        path = raw_path(entity, day)
        if path.exists():
            s3.upload_file(str(path), bucket(), key(entity, day))
            log.info("uploaded s3://%s/%s", bucket(), key(entity, day))


def pull(s3, entity: str, day: date) -> None:
    path = raw_path(entity, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    s3.download_file(bucket(), key(entity, day), str(path))  # boto3 writes a temp file, then renames
    log.info("downloaded %s", path)


def pull_day(s3, day: date) -> None:
    for entity in ENTITIES:
        if entity == "search" and day not in list_days(s3, "search"):
            continue  # a --skip-search day may have no search file; load.py handles that
        pull(s3, entity, day)


def main() -> int:
    parser = argparse.ArgumentParser(description="Copy raw JSON to S3")
    parser.add_argument("--push-missing", action="store_true", required=True,
                        help="upload every complete local day that S3 doesn't have yet")
    parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv()
    if not bucket():
        log.error("S3_BUCKET is not set in .env")
        return 1
    s3 = client()
    local = {date.fromisoformat(p.parent.name.removeprefix("dt="))
             for p in (RAW_DIR / LAST_ENTITY).glob("dt=*/data.json")}
    missing = sorted(local - list_days(s3))
    for day in missing:
        push_day(s3, day)
    log.info("uploaded %d day(s); S3 now has %d", len(missing), len(list_days(s3)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
