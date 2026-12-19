"""Daily job: extract today's data from YouTube, load it into Postgres, rebuild the dbt models,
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
from datetime import datetime
from pathlib import Path

import psycopg
import requests
from dotenv import load_dotenv

from src import alerts
from src.ingestion import extract, load

log = logging.getLogger("run_daily")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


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

    rc = extract.main(["--skip-search"] if args.skip_search else [])
    if rc != 0:
        log.error("extract failed (exit %d); skipping load", rc)
        alerts.send_failure("extract", rc)
        return rc

    rc = load.main(["--date", today.isoformat()])
    if rc != 0:
        log.error("load failed (exit %d); skipping dbt", rc)
        alerts.send_failure("load", rc)
        return rc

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
