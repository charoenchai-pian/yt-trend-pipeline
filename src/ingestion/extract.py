"""Extract step: call the YouTube API and save the raw JSON responses.

No database writes and no transformations here; load.py does that (ELT).

Run from the project root:
    .venv/bin/python -m src.ingestion.extract                 # full run (~4,000 quota units)
    .venv/bin/python -m src.ingestion.extract --skip-search   # stats only (<100 units), for reruns
"""
import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

from src.ingestion.youtube_client import QuotaExceededError, YouTubeAPIError, YouTubeClient

log = logging.getLogger("extract")

RAW_DIR = Path("data/raw/youtube")
TH_TZ = ZoneInfo("Asia/Bangkok")
TRACK_DAYS = 14      # keep refreshing a video's stats for 14 days after we first see it
DISCOVERY_DAYS = 3   # search only for videos published in the last 3 days
HISTORY_DAYS = TRACK_DAYS + DISCOVERY_DAYS  # enough past searches to know when a tracked video was first seen
BATCH_SIZE = 50      # videos.list / channels.list accept at most 50 IDs per call

# Copied from legacy/yt_api_colab.py (the duplicate "อร่อยบอกต่อ" removed: it wasted 400 units/day).
SEED_KEYWORDS = [
    "รีวิวของกิน", "พิกัดร้านอร่อย", "เปิดกล่องรีวิว", "รีวิวขนม", "อร่อยบอกต่อ",
    "สูตรลับเซเว่น", "จับคู่เซเว่น", "เมนูลับ", "ขนมนำเข้า", "ของกินนำเข้า",
]
EXCLUDE_KEYWORDS = [
    "หนังสั้น", "ละครคุณธรรม", "สปอยหนัง", "เรื่องเล่า", "เรื่องผี", "อนิเมะ",
    "รวมเพลง", "ไฮไลท์ฟุตบอล", "สตรีมเกม", "การเมือง", "ข่าววันนี้",
    "แต่งหน้า", "สกินแคร์", "ลิปสติก", "รีวิวบิวตี้", "ศัลยกรรม",
    "แจกสูตรฟรี", "วิธีทำ", "สอนทำอาหาร", "ขั้นตอนการทำ",
]
CATEGORIES = ["26", "22"]  # 26 = Howto & Style, 22 = People & Blogs
EXCLUDE_SUFFIX = " " + " ".join(f"-{w}" for w in EXCLUDE_KEYWORDS)  # "-word" = exclude in YouTube search


# ---------- steps ----------

def discover(client: YouTubeClient) -> list[dict]:
    """Step 1: search every keyword x category. Each result remembers which query found it."""
    since = datetime.now(timezone.utc) - timedelta(days=DISCOVERY_DAYS)
    published_after = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    results = []
    for keyword in SEED_KEYWORDS:
        for category in CATEGORIES:
            items = client.search_videos(keyword + EXCLUDE_SUFFIX, published_after, category_id=category)
            log.info("search %-16s cat=%s -> %d videos", keyword, category, len(items))
            results.append({"query": keyword, "category_id": category, "items": items})
    return results


def video_ids_from_search(search_results: list[dict]) -> set[str]:
    return {item["id"]["videoId"] for r in search_results for item in r["items"]}


def tracked_ids_from_db(today: date) -> set[str]:
    """Step 2: videos first seen within the tracking window (today counts as day 1)."""
    oldest = today - timedelta(days=TRACK_DAYS - 1)
    with psycopg.connect(
        host=os.getenv("POSTGRES_HOST"),
        port=os.getenv("POSTGRES_PORT"),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
        dbname=os.getenv("POSTGRES_DB"),
        connect_timeout=5,
    ) as conn:
        rows = conn.execute(
            "SELECT video_id FROM raw.videos WHERE first_seen_date >= %s", (oldest,)
        ).fetchall()
    return {r[0] for r in rows}


def tracked_ids_from_files(today: date) -> set[str]:
    """Step 2 without a database (cloud runs): work out first-seen dates from past search files.

    Search only finds videos up to DISCOVERY_DAYS old, so a video can show up again a few days after
    we first saw it. Reading HISTORY_DAYS back, not just TRACK_DAYS, finds the real first day."""
    first_seen: dict[str, date] = {}
    for n in range(HISTORY_DAYS, 0, -1):  # oldest first, so setdefault keeps the first sighting
        day = today - timedelta(days=n)
        path = raw_path("search", day)
        if path.exists():
            for video_id in video_ids_from_search(json.loads(path.read_text("utf-8"))["items"]):
                first_seen.setdefault(video_id, day)
    oldest = today - timedelta(days=TRACK_DAYS - 1)
    return {video_id for video_id, day in first_seen.items() if day >= oldest}


def fetch_in_batches(fetch, ids: set[str]) -> list[dict]:
    """Steps 3-4: call fetch() with 50 IDs at a time and combine the results."""
    ids = sorted(ids)  # stable order makes runs easier to compare
    items = []
    for i in range(0, len(ids), BATCH_SIZE):
        items.extend(fetch(ids[i:i + BATCH_SIZE]))
    return items


# ---------- raw files ----------

def raw_path(entity: str, today: date) -> Path:
    return RAW_DIR / entity / f"dt={today.isoformat()}" / "data.json"


def write_raw(entity: str, today: date, items: list, quota_used: int) -> None:
    """Write to a temp file, then rename. A crash never leaves a half-written data.json,
    and a rerun on the same day overwrites the file instead of appending (idempotent)."""
    path = raw_path(entity, today)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "quota_used": quota_used,
        "items": items,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    log.info("wrote %s (%d items)", path, len(items))


# ---------- main ----------

def run(client: YouTubeClient, today: date, skip_search: bool, tracked_from: str = "db") -> None:
    # 1) Discover. Saved right away, so the expensive part survives a later failure.
    if skip_search:
        path = raw_path("search", today)
        search_results = json.loads(path.read_text("utf-8"))["items"] if path.exists() else []
        log.info("skip search: reusing %d search results from %s", len(search_results), path)
    else:
        before = client.quota_used
        search_results = discover(client)
        write_raw("search", today, search_results, client.quota_used - before)

    # 2) Tracked set = new videos from today's search + videos still inside the 14-day window.
    #    Today's new videos aren't in the DB yet (load runs after extract), so add them here.
    new_ids = video_ids_from_search(search_results)
    old_ids = tracked_ids_from_files(today) if tracked_from == "files" else tracked_ids_from_db(today)
    video_ids = new_ids | old_ids
    log.info("tracking %d videos (%d from search, %d from %s)",
             len(video_ids), len(new_ids), len(old_ids), tracked_from)
    if not video_ids:
        log.warning("nothing to track today")
        return

    # 3) Video metadata + stats.
    before = client.quota_used
    videos = fetch_in_batches(client.get_videos, video_ids)
    write_raw("videos", today, videos, client.quota_used - before)

    # 4) Channel stats for every channel that owns a tracked video.
    before = client.quota_used
    channel_ids = {v["snippet"]["channelId"] for v in videos}
    channels = fetch_in_batches(client.get_channels, channel_ids)
    write_raw("channels", today, channels, client.quota_used - before)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract YouTube data to data/raw/")
    parser.add_argument("--skip-search", action="store_true",
                        help="don't call search (saves ~4,000 units); reuse today's search file if any")
    parser.add_argument("--tracked-from", choices=["db", "files"], default="db",
                        help="where the list of already-tracked videos comes from (files = past search files)")
    parser.add_argument("--date", type=date.fromisoformat, default=None,
                        help="snapshot date to file this run under (default: today, Thai time)")
    args = parser.parse_args(argv)  # argv=None means "read the real command line"

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv()
    client = YouTubeClient(os.getenv("YOUTUBE_API_KEY", ""))
    today = args.date or datetime.now(TH_TZ).date()  # snapshot date follows Thai time

    try:
        run(client, today, args.skip_search, args.tracked_from)
    except QuotaExceededError as e:
        log.error("%s. Quota resets at midnight Pacific (~15:00 Thai time).", e)
        return 2
    except (YouTubeAPIError, psycopg.OperationalError) as e:
        log.error("extract failed: %s", e)
        return 1
    finally:
        log.info("quota used this run: %d units", client.quota_used)
    return 0


if __name__ == "__main__":
    sys.exit(main())
