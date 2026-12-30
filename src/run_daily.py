"""Daily job: get today's data (from S3 if the cloud job already collected it, otherwise from YouTube),
load it into Postgres, rebuild the dbt models,
then push alerts to Discord (today's underdogs, or which step failed).

launchd runs this every day (see scripts/launchd/). Run by hand from the project root:
    .venv/bin/python -m src.run_daily
    .venv/bin/python -m src.run_daily --skip-search   # rerun without the expensive search

Exit code = the first step that failed (0 = everything ok, 3 = only dbt failed), so launchd/Airflow can see failures.
"""
import argparse
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import requests
from dotenv import load_dotenv

from src import alerts
from src.ingestion import extract, load, s3_store

log = logging.getLogger("run_daily")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
S3_LOOKBACK_DAYS = 30


def wait_for_db(timeout_s: int = 300) -> bool:
    """After the Mac wakes up, Docker may still be starting. Wait for Postgres instead of failing at once."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            psycopg.connect(
                host=os.getenv("POSTGRES_HOST"),
                port=os.getenv("POSTGRES_PORT"),
                user=os.getenv("POSTGRES_USER"),
                password=os.getenv("POSTGRES_PASSWORD"),
                dbname=os.getenv("POSTGRES_DB"),
                connect_timeout=5,
            ).close()
            return True
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                return False
            log.info("Postgres not ready yet, waiting 15s...")
            time.sleep(15)


def wait_for_network(timeout_s: int = 900) -> bool:
    """launchd fires right after the Mac wakes, often before Wi-Fi reconnects.
    This caused 5 missed days, so wait up to 15 minutes for Google to be reachable."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            requests.head("https://www.googleapis.com", timeout=5)  # any HTTP answer means we're online
            return True
        except requests.RequestException:
            if time.monotonic() > deadline:
                return False
            log.info("Network not ready yet, waiting 30s...")
            time.sleep(30)


def load_from_s3(today) -> bool:
    """Load every recent day that the cloud job collected but this database doesn't have yet.
    Returns True when today's data came from S3, so there is no need to call the API again."""
    s3 = s3_store.client()
    since = today - timedelta(days=S3_LOOKBACK_DAYS)
    with alerts.connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT snapshot_date FROM raw.video_stats WHERE snapshot_date >= %s", (since,)
        ).fetchall()
    loaded = {r[0] for r in rows} - {today}  # always refresh today
    wanted = sorted(d for d in s3_store.list_days(s3) if since <= d <= today and d not in loaded)
    log.info("days to load from S3: %s", [d.isoformat() for d in wanted] or "none")
    for day in wanted:
        s3_store.pull_day(s3, day)
        if load.main(["--date", day.isoformat()]) != 0:
            raise RuntimeError(f"loading {day} failed")
    return today in wanted


def main() -> int:
    parser = argparse.ArgumentParser(description="Daily extract -> load")
    parser.add_argument("--skip-search", action="store_true", help="passed through to extract")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv()
    # Fix the date once, so extract and load agree even if the run crosses midnight.
    today = datetime.now(extract.TH_TZ).date()
    log.info("=== daily run for %s ===", today)

    if not wait_for_db():
        log.error("Postgres is not reachable. Is Docker Desktop running?")
        alerts.send_failure("wait_for_db", 1)
        return 1
    if not wait_for_network():
        log.error("No network after 15 minutes; giving up for today")
        return 1  # no point alerting: Discord is unreachable too

    have_today = False
    if s3_store.bucket():
        try:
            have_today = load_from_s3(today)
        except Exception as exc:  # S3 trouble must not stop local collection
            log.warning("S3 sync failed, collecting locally instead: %s", exc)

    if not have_today:
        skip = ["--skip-search"] if args.skip_search else []
        rc = extract.main(["--date", today.isoformat(), *skip])
        if rc != 0:
            log.error("extract failed (exit %d); skipping load", rc)
            alerts.send_failure("extract", rc)
            return rc

        rc = load.main(["--date", today.isoformat()])
        if rc != 0:
            log.error("load failed (exit %d); skipping dbt", rc)
            alerts.send_failure("load", rc)
            return rc

        # Share what we collected: the cloud job needs every day's search file to know what to track.
        if s3_store.bucket():
            try:
                s3_store.push_day(s3_store.client(), today)
            except Exception as exc:
                log.warning("S3 upload failed, today's raw files are only on this machine: %s", exc)

    # Rebuild the dbt models so the marts (and the dashboard) include today's data.
    result = subprocess.run(["scripts/dbt.sh", "build", "--quiet"], cwd=PROJECT_ROOT)
    if result.returncode != 0:
        log.error("dbt build failed (exit %d). Raw data is loaded; rerun scripts/dbt.sh build", result.returncode)
        alerts.send_failure("dbt build", 3)
        return 3
    log.info("=== done (extract, load, dbt build all ok) ===")

    # Push today's underdogs to Discord. A failed alert must never fail the pipeline itself.
    try:
        with alerts.connect() as conn:
            alerts.send_underdogs(conn)
    except Exception as exc:
        log.warning("underdog alert skipped: %s", type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
