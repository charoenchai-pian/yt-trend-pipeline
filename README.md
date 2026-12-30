# YouTube Thai Food Trend Pipeline

A daily batch pipeline that tracks Thai food YouTube Shorts, measures how fast each video really grows, and surfaces small channels that are taking off before they become obvious.

It started as a one-off Google Colab script (`legacy/`) that estimated growth from a single snapshot (views ÷ age). This project turns it into a pipeline that collects **daily snapshots**, so growth is measured from real day-over-day changes.

![Metabase dashboard](docs/images/dashboard.png)

**Data collected so far:** 36 days (2026-11-14 → 2026-12-30), 3,653 videos, 1,273 channels, 35,538 daily video snapshots.

---

## Architecture

```mermaid
flowchart LR
    API["YouTube Data API v3<br/>search · videos · channels"]
    subgraph GH ["GitHub Actions (daily, 15:17 Thai time)"]
        EX["extract.py<br/>quota-aware client,<br/>retries + backoff"]
    end
    RAW[("AWS S3 (private)<br/>raw/youtube/&lt;entity&gt;/<br/>dt=YYYY-MM-DD/data.json")]
    subgraph Mac ["Laptop (daily, launchd 15:30)"]
        LD["load.py<br/>loads every missing day,<br/>upsert, one transaction"]
    end
    subgraph PG ["PostgreSQL 16 (Docker)"]
        R["raw.*"]
        S["staging.* (views)"]
        M["marts.* (tables)"]
    end
    DBT["dbt<br/>models + tests"]
    MB["Metabase<br/>(read-only user)"]
    NB["Jupyter notebook"]
    AL["alerts.py<br/>Discord webhook"]

    API --> EX --> RAW --> LD --> R
    R --> DBT --> S --> M
    M --> MB
    M --> NB
    M --> AL
```

**Collection runs in the cloud.** Every day GitHub Actions runs `src/run_cloud.py`, which calls the YouTube API and saves the raw JSON to S3. **Processing runs on the laptop.** `src/run_daily.py` downloads any day Postgres doesn't have yet, then runs **load → dbt build → alert**. If the laptop is off for a week, no data is lost: the next run catches up from S3. If S3 has no data for today, the laptop collects it itself and uploads it.

The split exists because of a real failure: collection used to run only on the laptop, and network problems lost 22–27 December. 

If any step fails, the job exits with a non-zero code and posts which step failed to Discord.

The dashboard only helps if someone opens it, and most Shorts stop growing within a week. So after each successful run, `src/alerts.py` pushes the day's **underdogs** to Discord: up to 5 videos from channels under 10k subscribers that gain at least 1,000 views/day within their first 3 tracked days (thresholds are set in `.env`). Example from 2026-12-19:

> 🔥 **5 underdog video(s) on 2026-12-19**
> • Sushi gummy — 85 subs · **6,268 views/day** · day 3
> • tomato snowball — 6,540 subs · **26,370 views/day** · day 2

## Tech stack

| Layer | Tools |
|---|---|
| Ingestion | Python 3.13, `requests`, `psycopg` 3 |
| Storage | PostgreSQL 16 in Docker Compose; raw JSON in AWS S3, partitioned by date |
| Cloud access | CloudFormation (`infra/aws.yaml`), GitHub OIDC, least-privilege IAM |
| Transformation & tests | dbt Core 1.12 (`dbt-postgres`) |
| Serving | Metabase (dashboard built from code via its API), Jupyter + pandas |
| Scheduling | GitHub Actions (collection), macOS `launchd` (processing) |

## Data model

| Schema | Table | Grain | What it adds |
|---|---|---|---|
| `raw` | `videos` | 1 row / video | metadata, `first_seen_date`, keyword that found it |
| `raw` | `video_stats` | 1 row / video / day | views, likes, comments (`NULL` when hidden, not 0) |
| `raw` | `channel_stats` | 1 row / channel / day | subscribers, video count, channel views |
| `staging` | `stg_*` | same as raw | duration in seconds, `is_short`, `is_thai_title`, video URL |
| `marts` | `fct_video_daily` | 1 row / video / day | `views_gained`, `views_per_day` (gap-aware), `tracking_day`, engagement rate |
| `marts` | `mart_trending` | 1 row / video in latest snapshot | trending rank and **underdog score** (views/day per 1k subscribers) |

## Key design decisions

- **Quota-aware collection.** The free quota is 10,000 units a day. `search` costs 100 units per call and is used only to *discover* new videos (published in the last 3 days). Every tracked video is then refreshed with `videos.list`, which costs 1 unit per 50 IDs. A full daily run costs about 2,300 units.
- **14-day tracking window.** Each video is refreshed daily for 14 days after it is first seen, then dropped. `first_seen_date` is never overwritten on upsert (`LEAST(old, new)`).
- **ELT with a raw zone.** API responses are saved untouched as date-partitioned JSON before loading. A bug in loading or modelling can be fixed and replayed from the files. Past view counts can't be fetched again, so the raw files are the only copy.
- **Idempotent.** Raw files are written to a temp file and then renamed, so a rerun overwrites rather than appends. Loads are upserts on the natural keys `(video_id, snapshot_date)`, and each day loads in one transaction. Rerunning a day never creates duplicates, and dbt tests check this.
- **Missing days are handled, not hidden.** Eleven collection days were missed before collection moved to the cloud. `views_per_day` divides by the real number of days since the previous snapshot. For example, 850 views over a 4-day gap is 212.5 per day, not 850.
- **Least privilege for BI.** Metabase logs in as a read-only Postgres user that can only `SELECT` from `staging` and `marts`.
- **Tracking without a database.** The cloud job can't reach Postgres, so it works out which videos to follow from the last 17 days of search files in S3. On six test dates this gave exactly the same list as the database query.
- **No long-lived AWS keys in GitHub.** The workflow gets temporary credentials through OIDC, and only this repo's `main` branch can assume the role. The role can read and write raw files, but not delete them. Bucket versioning keeps overwritten files for 30 days.
- **Secrets stay out of code.** Local credentials live in `.env` and `~/.aws`, and the cloud job's in GitHub Secrets. The API key is sent in a header, not the URL, so it never appears in logs.

## What the data shows

- **Most videos stop growing within a week.** The median video gains about 66 views/day on its 2nd tracked day and **about 1 view/day by day 7**. The top 10% are still gaining about 310 views/day on day 7.
- **Underdogs exist and are catchable early.** A channel with **131 subscribers** had a video go from 326 views (the day it was found) to 118,000 views a week later, at about 16,600 views/day. The pipeline flagged it on day 2.
- **Search keywords are very uneven.** "อร่อยบอกต่อ" found 1,815 videos. Others found fewer than 10 but still cost 100 quota units per search, so they are candidates to drop.
- **"Region = TH" doesn't mean Thai channels.** Most channels report no country. Thai-language titles (99.7% of videos) are a better signal.
- **View counts sometimes go down.** There were 682 day-over-day drops, most likely YouTube removing invalid views. A strict "views never decrease" test would fail every day, so it is a **warning**, not an error.
- **Ratios explode on tiny denominators.** Channels with 3–60 subscribers topped the underdog list while gaining only 1–20 views/day. The underdog view now requires at least 500 views/day.

## Data quality

`scripts/dbt.sh build` runs 15 data tests (14 must pass, 1 is a warning):

- `unique` and `not_null` on every grain key (`video_id`, `video_id + snapshot_date`, `channel_id + snapshot_date`)
- `relationships`: every stats row belongs to a known video
- `accepted_values`: `tracking_day` is between 1 and 14
- warning: day-over-day view decreases (see above)

## How to run

Requirements: Docker Desktop, Python 3.11+, and a YouTube Data API v3 key.

```bash
# 1. Configure
cp .env.example .env              # then fill in YOUTUBE_API_KEY and passwords

# 2. Start Postgres and Metabase
docker compose up -d
python -m venv .venv && .venv/bin/pip install -r requirements.txt
scripts/create_metabase_user.sh   # read-only DB user for the dashboard
.venv/bin/python scripts/check_setup.py

# 3. Run the pipeline once (about 2,300 quota units)
.venv/bin/python -m src.run_daily

# 4. Explore
scripts/dbt.sh build                                    # rebuild models + run tests
.venv/bin/jupyter notebook notebooks/explore.ipynb      # pandas + SQL exploration
# Metabase: http://localhost:3000 → create an admin + API key, add METABASE_API_KEY to .env, then:
.venv/bin/python scripts/build_dashboard.py

# 5. Alerts (optional): put a Discord webhook URL in .env as DISCORD_WEBHOOK_URL
.venv/bin/python -m src.alerts --dry-run                # preview today's message

# 6. Schedule daily at 15:30 (macOS)
scripts/launchd/install.sh

# 7. Collect in the cloud (optional): create a CloudFormation stack from infra/aws.yaml (set GitHubSubject to your repo)
#    GitHub secrets: AWS_ROLE_ARN, YOUTUBE_API_KEY, DISCORD_WEBHOOK_URL · variables: S3_BUCKET, AWS_REGION
aws configure --profile yt-trend                        # access key of the yt-trend-laptop user
.venv/bin/python -m src.ingestion.s3_store --push-missing   # after setting S3_BUCKET in .env
```

## Project structure

```
src/
  ingestion/youtube_client.py   API wrapper: header auth, retries with backoff + jitter, quota counting
  ingestion/extract.py          API → data/raw/youtube/<entity>/dt=YYYY-MM-DD/data.json
  ingestion/load.py             raw JSON → raw.* (typed, upserted, one transaction per day)
  ingestion/s3_store.py         copies raw files between data/raw/ and S3
  run_cloud.py                  cloud job: past searches from S3 → extract → S3
  run_daily.py                  laptop job: missing days from S3 (or extract) → load → dbt build → alerts
  alerts.py                     Discord alerts: today's underdogs, or which step failed
.github/workflows/collect.yml   runs the cloud job every day
infra/aws.yaml                  S3 bucket + IAM as code (CloudFormation)
dbt/models/staging/             cleaned views over raw.*
dbt/models/marts/               fct_video_daily, mart_trending (+ tests in *.yml)
sql/init/                       raw schema, created on first Postgres start
scripts/                        dbt wrapper, launchd job, Metabase user + dashboard-as-code
notebooks/explore.ipynb         exploration with pandas (rendered on GitHub)
legacy/                         the original Colab script this project replaces
```

## Limitations and next steps

- **Processing still runs on a laptop.** Collection is in the cloud, but Postgres, dbt and Metabase are not, so the dashboard is only as fresh as the last time the Mac was on. Next: move Postgres to a managed service.
- **GitHub's schedule is best effort.** Scheduled runs can start late or be skipped. The laptop collects as a fallback; EventBridge + Lambda would be more punctual.
- **Orchestration.** Replace launchd with an **Airflow** DAG (extract → load → dbt) for retries, backfills and run history.
- **Alerting gaps.** Discord alerts cover failed runs and underdogs, but a job that never starts (Mac off) sends nothing. Next: a freshness check that runs elsewhere and alerts when the latest snapshot is older than a day.
- **CI.** GitHub Actions running `ruff`, unit tests for the loaders, and `dbt build` against a throwaway Postgres.
- **NLP.** Bring back the legacy script's comment analysis (purchase intent, PyThaiNLP + TF-IDF clustering) as a separate task.
