"""Push alerts to Discord: today's underdog videos, and a message when the daily job fails.

The dashboard only helps if someone opens it. Most Shorts stop growing within a week, so a
fast-rising small channel is worth knowing about on the day we see it.

Setup: in Discord, Channel settings -> Integrations -> Webhooks -> New Webhook -> Copy URL,
then put it in .env as DISCORD_WEBHOOK_URL. Without it, alerts are printed instead of sent.

Try it from the project root:
    .venv/bin/python -m src.alerts --dry-run   # print today's message, send nothing
    .venv/bin/python -m src.alerts             # send it
"""
import argparse
import logging
import os
import sys

import psycopg
import requests
from dotenv import load_dotenv

log = logging.getLogger("alerts")

DISCORD_LIMIT = 2000  # max characters in one Discord message

MAX_ITEMS = 5


def thresholds() -> dict:
    """What counts as an underdog worth an alert. Tunable from .env without touching code.
    Read at call time (not import time) so values from load_dotenv() are picked up."""
    return {
        "max_subs": int(os.getenv("ALERT_MAX_SUBSCRIBERS", "10000")),
        "min_vpd": int(os.getenv("ALERT_MIN_VIEWS_PER_DAY", "1000")),
        "max_day": int(os.getenv("ALERT_MAX_TRACKING_DAY", "3")),  # early = still worth acting on
    }

UNDERDOG_SQL = """
select title, channel_title, subscriber_count, views_per_day, tracking_day, video_url, snapshot_date
from marts.mart_trending
where subscriber_count < %(max_subs)s
  and views_per_day >= %(min_vpd)s
  and tracking_day <= %(max_day)s
order by views_per_day desc
limit %(limit)s
"""


def find_underdogs(conn: psycopg.Connection, t: dict) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(UNDERDOG_SQL, {**t, "limit": MAX_ITEMS})
        return cur.fetchall()


def format_underdogs(rows: list[tuple], t: dict) -> str | None:
    """One short Discord message. None when there is nothing worth sending."""
    if not rows:
        return None
    day = rows[0][6]
    lines = [f"🔥 **{len(rows)} underdog video(s) on {day}** "
             f"(< {t['max_subs']:,} subs, ≥ {t['min_vpd']:,} views/day, tracked ≤ {t['max_day']} days)"]
    for title, channel, subs, vpd, tracking_day, url, _ in rows:
        short_title = title if len(title) <= 60 else title[:57] + "..."
        # <url> stops Discord from adding a big preview card for every link.
        lines.append(f"• {short_title} — {channel} ({subs:,} subs) · **{vpd:,.0f} views/day** · day {tracking_day} · <{url}>")
    return "\n".join(lines)[:DISCORD_LIMIT]


def send(message: str, dry_run: bool = False) -> bool:
    """Send to Discord, or print when dry-running or no webhook is set. Never raises."""
    url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if dry_run or not url:
        print(message)
        if not url and not dry_run:
            log.info("DISCORD_WEBHOOK_URL not set; printed the alert instead of sending it")
        return True
    try:
        resp = requests.post(
            url,
            # Titles come from YouTube, so never let them ping @everyone or a role.
            json={"content": message[:DISCORD_LIMIT], "allowed_mentions": {"parse": []}},
            timeout=10,
        )
        resp.raise_for_status()
        return True
    except requests.RequestException as exc:
        # Don't log the URL: the webhook URL itself is the secret.
        log.warning("Discord alert failed: %s", type(exc).__name__)
        return False


def send_underdogs(conn: psycopg.Connection, dry_run: bool = False) -> None:
    t = thresholds()
    message = format_underdogs(find_underdogs(conn, t), t)
    if message is None:
        log.info("no underdogs today; no alert sent")
        return
    send(message, dry_run)


def send_failure(step: str, exit_code: int, dry_run: bool = False, logs: str = "logs/daily.log") -> None:
    send(f"❌ **yt-trend-pipeline failed** at `{step}` (exit {exit_code}). Check {logs}.", dry_run)


def connect() -> psycopg.Connection:
    return psycopg.connect(
        host=os.getenv("POSTGRES_HOST"),
        port=os.getenv("POSTGRES_PORT"),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
        dbname=os.getenv("POSTGRES_DB"),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send today's underdog alert to Discord")
    parser.add_argument("--dry-run", action="store_true", help="print the message instead of sending it")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    with connect() as conn:
        send_underdogs(conn, args.dry_run)
    return 0


if __name__ == "__main__":
    load_dotenv()
    sys.exit(main())
