"""Cloud half of the daily job: extract today's data and save the raw JSON to S3.

GitHub Actions runs this every day (.github/workflows/collect.yml), so collection no longer
depends on the laptop being awake and online. Loading, dbt and alerts stay in run_daily.py,
which picks up any day it doesn't have yet from S3.

There is no Postgres here, so the list of videos to track comes from past search files in S3.
"""
import logging
import sys
from datetime import datetime, timedelta

from src import alerts
from src.ingestion import extract, s3_store

log = logging.getLogger("run_cloud")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not s3_store.bucket():
        log.error("S3_BUCKET is not set")
        return 1
    today = datetime.now(extract.TH_TZ).date()  # fixed once, in case the run crosses midnight
    step = "S3 download"
    try:
        s3 = s3_store.client()
        history = {today - timedelta(days=n) for n in range(1, extract.HISTORY_DAYS + 1)}
        for day in sorted(history & s3_store.list_days(s3, "search")):
            s3_store.pull(s3, "search", day)

        step = "extract"
        rc = extract.main(["--tracked-from", "files", "--date", today.isoformat()])
        if rc == 0:
            step = "S3 upload"
            s3_store.push_day(s3, today)
    except Exception:
        log.exception("%s failed", step)
        rc = 1
    if rc != 0:
        alerts.send_failure(f"cloud: {step}", rc, logs="the GitHub Actions run")
    return rc


if __name__ == "__main__":
    sys.exit(main())
