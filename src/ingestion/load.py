"""Load step: read one day of raw JSON and upsert it into the raw.* tables.

No API calls here, so reruns are free. Safe to run many times for the same date.

Run from the project root:
    .venv/bin/python -m src.ingestion.load                     # today's files (Thai date)
    .venv/bin/python -m src.ingestion.load --date 2026-11-14   # any past day (backfill)
"""
import argparse
import json
import logging
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

from src.ingestion.extract import raw_path

log = logging.getLogger("load")
TH_TZ = ZoneInfo("Asia/Bangkok")


# ---------- type conversion ----------

def to_int(value: str | None) -> int | None:
    """The API sends numbers as strings ("1234") and leaves fields out when hidden.

    to_int("1234") -> 1234
    to_int(None)   -> None     (stored as NULL, not 0: "unknown" is not "zero")
    """
    if value is None:
        return None
    return int(value)


# ---------- SQL ----------

# One row per video. On conflict, refresh the metadata but keep the FIRST discovery facts:
# first_seen_date keeps the earliest date (LEAST), discovered_by keeps the first keyword (COALESCE).
VIDEOS_UPSERT = """
INSERT INTO raw.videos (video_id, channel_id, title, description, published_at,
                        duration, category_id, tags, discovered_by, first_seen_date)
VALUES (%(video_id)s, %(channel_id)s, %(title)s, %(description)s, %(published_at)s,
        %(duration)s, %(category_id)s, %(tags)s, %(discovered_by)s, %(first_seen_date)s)
ON CONFLICT (video_id) DO UPDATE SET
    channel_id      = EXCLUDED.channel_id,
    title           = EXCLUDED.title,
    description     = EXCLUDED.description,
    published_at    = EXCLUDED.published_at,
    duration        = EXCLUDED.duration,
    category_id     = EXCLUDED.category_id,
    tags            = EXCLUDED.tags,
    discovered_by   = COALESCE(raw.videos.discovered_by, EXCLUDED.discovered_by),
    first_seen_date = LEAST(raw.videos.first_seen_date, EXCLUDED.first_seen_date),
    updated_at      = now()
"""

# One row per video per day. Rerunning the same day must update the row, not add a second one.
# The conflict target is the composite primary key: the same video on a different day is a new row.
VIDEO_STATS_UPSERT = """
INSERT INTO raw.video_stats (video_id, snapshot_date, view_count, like_count, comment_count)
VALUES (%(video_id)s, %(snapshot_date)s, %(view_count)s, %(like_count)s, %(comment_count)s)
ON CONFLICT (video_id, snapshot_date) DO UPDATE SET
    view_count    = EXCLUDED.view_count,
    like_count    = EXCLUDED.like_count,
    comment_count = EXCLUDED.comment_count,
    loaded_at     = now()
"""

CHANNEL_STATS_UPSERT = """
INSERT INTO raw.channel_stats (channel_id, snapshot_date, channel_title,
                               subscriber_count, video_count, view_count)
VALUES (%(channel_id)s, %(snapshot_date)s, %(channel_title)s,
        %(subscriber_count)s, %(video_count)s, %(view_count)s)
ON CONFLICT (channel_id, snapshot_date) DO UPDATE SET
    channel_title    = EXCLUDED.channel_title,
    subscriber_count = EXCLUDED.subscriber_count,
    video_count      = EXCLUDED.video_count,
    view_count       = EXCLUDED.view_count,
    loaded_at        = now()
"""


# ---------- JSON -> rows ----------

def read_items(entity: str, day: date) -> list:
    path = raw_path(entity, day)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found. Run extract for {day} first.")
    return json.loads(path.read_text("utf-8"))["items"]


def discovered_by_map(search_results: list[dict]) -> dict[str, str]:
    """video_id -> the first keyword that found it (keyword order = SEED_KEYWORDS order)."""
    found = {}
    for result in search_results:
        for item in result["items"]:
            found.setdefault(item["id"]["videoId"], result["query"])
    return found


def video_rows(videos: list[dict], day: date, found_by: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """Split each API video into a metadata row (raw.videos) and a stats row (raw.video_stats)."""
    meta, stats = [], []
    for v in videos:
        sn, st = v["snippet"], v.get("statistics", {})
        tags = sn.get("tags")
        meta.append({
            "video_id": v["id"],
            "channel_id": sn["channelId"],
            "title": sn.get("title"),
            "description": sn.get("description"),
            "published_at": datetime.fromisoformat(sn["publishedAt"]),
            "duration": v.get("contentDetails", {}).get("duration"),
            "category_id": sn.get("categoryId"),
            "tags": Jsonb(tags) if tags is not None else None,
            "discovered_by": found_by.get(v["id"]),  # None for tracked videos not in today's search
            "first_seen_date": day,
        })
        stats.append({
            "video_id": v["id"],
            "snapshot_date": day,
            "view_count": to_int(st.get("viewCount")),
            "like_count": to_int(st.get("likeCount")),          # missing when likes are hidden
            "comment_count": to_int(st.get("commentCount")),    # missing when comments are off
        })
    return meta, stats


def channel_rows(channels: list[dict], day: date) -> list[dict]:
    rows = []
    for c in channels:
        st = c.get("statistics", {})
        hidden = st.get("hiddenSubscriberCount", False)
        rows.append({
            "channel_id": c["id"],
            "snapshot_date": day,
            "channel_title": c["snippet"].get("title"),
            "subscriber_count": None if hidden else to_int(st.get("subscriberCount")),
            "video_count": to_int(st.get("videoCount")),
            "view_count": to_int(st.get("viewCount")),
        })
    return rows


# ---------- main ----------

def load_day(conn: psycopg.Connection, day: date) -> None:
    found_by = discovered_by_map(read_items("search", day)) if raw_path("search", day).exists() else {}
    meta, stats = video_rows(read_items("videos", day), day, found_by)
    channels = channel_rows(read_items("channels", day), day)

    # One transaction: all three tables succeed together, or nothing is written.
    # raw.videos goes first because raw.video_stats has a FOREIGN KEY to it.
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(VIDEOS_UPSERT, meta)
        cur.executemany(VIDEO_STATS_UPSERT, stats)
        cur.executemany(CHANNEL_STATS_UPSERT, channels)
    log.info("loaded %s: %d videos, %d video_stats, %d channel_stats",
             day, len(meta), len(stats), len(channels))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load one day of raw JSON into Postgres")
    parser.add_argument("--date", type=date.fromisoformat, default=datetime.now(TH_TZ).date(),
                        help="YYYY-MM-DD (default: today, Thai time)")
    args = parser.parse_args(argv)  # argv=None means "read the real command line"

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv()
    try:
        with psycopg.connect(
            host=os.getenv("POSTGRES_HOST"),
            port=os.getenv("POSTGRES_PORT"),
            user=os.getenv("POSTGRES_USER"),
            password=os.getenv("POSTGRES_PASSWORD"),
            dbname=os.getenv("POSTGRES_DB"),
            connect_timeout=5,
        ) as conn:
            load_day(conn, args.date)
    except (FileNotFoundError, psycopg.Error) as e:
        log.error("load failed: %s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
