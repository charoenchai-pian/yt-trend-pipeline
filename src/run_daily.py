"""Daily job: extract today's data from YouTube, then load it into Postgres.

launchd runs this every day (see scripts/launchd/). Run by hand from the project root:
    .venv/bin/python -m src.run_daily
    .venv/bin/python -m src.run_daily --skip-search   # rerun without the expensive search

Exit code = the first step that failed (0 = everything ok), so launchd/Airflow can see failures.
"""
import argparse
import logging
import os
import sys
import time
from datetime import datetime

import psycopg
from dotenv import load_dotenv

from src.ingestion import extract, load

log = logging.getLogger("run_daily")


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
        return 1

    rc = extract.main(["--skip-search"] if args.skip_search else [])
    if rc != 0:
        log.error("extract failed (exit %d); skipping load", rc)
        return rc

    rc = load.main(["--date", today.isoformat()])
    log.info("=== done (exit %d) ===", rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
