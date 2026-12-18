"""Build the Metabase dashboard from code ("dashboard as code").

Run from the project root (Metabase must be running: docker compose up -d metabase):
    .venv/bin/python scripts/build_dashboard.py

Needs in .env: METABASE_API_KEY (an admin API key) and the read-only DB login
(METABASE_DB_USER / METABASE_DB_PASSWORD). Safe to rerun: the old dashboard and its
questions are archived and rebuilt from the definitions below.
"""
import os
import sys
import time

import requests
from dotenv import load_dotenv

load_dotenv(".env")
BASE = os.getenv("METABASE_URL", "http://localhost:3000")
DB_NAME = "YouTube Trends"
COLLECTION = "YouTube Trends"
DASHBOARD = "Thai Food Shorts — Trend Tracker"

session = requests.Session()
session.headers["x-api-key"] = os.getenv("METABASE_API_KEY", "")


def api(method: str, path: str, **kwargs):
    resp = session.request(method, f"{BASE}/api{path}", timeout=60, **kwargs)
    if not resp.ok:
        sys.exit(f"{method} {path} -> HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json() if resp.content else None


# ---------- the questions (one SQL query = one chart) ----------

CARDS = {
    "videos_tracked": dict(
        name="Videos tracked", display="scalar",
        sql="select count(distinct video_id) as videos from marts.fct_video_daily"),
    "days_collected": dict(
        name="Days of data collected", display="scalar",
        sql="select count(distinct snapshot_date) as days from marts.fct_video_daily"),
    "fastest_today": dict(
        name="Fastest video today (views / day)", display="scalar",
        sql="select max(views_per_day) as views_per_day from marts.mart_trending"),
    "trending": dict(
        name="Trending now: fastest-growing videos", display="table",
        sql="""
select trending_rank      as "Rank",
       left(title, 60)    as "Title",   -- shortened so the numbers stay visible
       channel_title      as "Channel",
       subscriber_count   as "Subscribers",
       views_per_day      as "Views / day",
       tracking_day       as "Day tracked",
       video_url          as "Link"
from marts.mart_trending
order by trending_rank
limit 15""",
        viz={"column_settings": {'["name","Link"]': {"view_as": "link", "link_text": "open"}}}),
    "underdogs": dict(
        name="Underdogs: small channels growing fast (≥ 500 views/day)", display="table",
        sql="""
select left(title, 60)  as "Title",
       channel_title    as "Channel",
       subscriber_count as "Subscribers",
       views_per_day    as "Views / day",
       underdog_score   as "Views/day per 1k subs",
       video_url        as "Link"
from marts.mart_trending
where subscriber_count is not null
  and views_per_day >= 500
order by underdog_score desc
limit 10""",
        viz={"column_settings": {'["name","Link"]': {"view_as": "link", "link_text": "open"}}}),
    "growth_curve": dict(
        name="How videos grow: views per day by day tracked (log scale)", display="line",
        sql="""
-- only rows exactly 1 day after the previous snapshot, so gaps don't blur the curve
select tracking_day as "Day tracked",
       percentile_cont(0.5) within group (order by views_per_day) as "Median video",
       percentile_cont(0.9) within group (order by views_per_day) as "Top 10% video"
from marts.fct_video_daily
where days_since_prev = 1 and views_per_day > 0
group by 1
order by 1""",
        viz={"graph.dimensions": ["Day tracked"],
             "graph.metrics": ["Median video", "Top 10% video"],
             "graph.y_axis.scale": "log",
             "graph.y_axis.auto_split": False}),   # one shared axis for both lines
    "daily_volume": dict(
        name="Videos tracked per day (gaps = days the collector missed)", display="bar",
        sql="""
select snapshot_date as "Date", count(*) as "Videos tracked"
from marts.fct_video_daily
group by 1
order by 1""",
        viz={"graph.dimensions": ["Date"], "graph.metrics": ["Videos tracked"]}),
    "keywords": dict(
        name="Which search keywords find videos? (each search costs 100 quota units)", display="row",
        sql="""
select coalesce(discovered_by, '(unknown)') as "Keyword", count(*) as "Videos found"
from staging.stg_videos
group by 1
order by 2 desc""",
        viz={"graph.dimensions": ["Keyword"], "graph.metrics": ["Videos found"]}),
}

# Grid is 24 columns wide: (card key, col, row, width, height)
LAYOUT = [
    ("videos_tracked", 0, 0, 8, 3), ("days_collected", 8, 0, 8, 3), ("fastest_today", 16, 0, 8, 3),
    ("trending", 0, 3, 24, 9),
    ("underdogs", 0, 12, 24, 8),
    ("growth_curve", 0, 20, 12, 7), ("daily_volume", 12, 20, 12, 7),
    ("keywords", 0, 27, 24, 6),
]


# ---------- steps ----------

def get_database_id() -> int:
    """Use the existing 'YouTube Trends' connection, or create it with the read-only login."""
    dbs = api("GET", "/database")
    dbs = dbs.get("data", dbs)
    for db in dbs:
        if db["name"] == DB_NAME:
            return db["id"]
    db = api("POST", "/database", json={
        "engine": "postgres", "name": DB_NAME, "is_full_sync": True,
        "details": {"host": "postgres", "port": 5432, "dbname": os.getenv("POSTGRES_DB"),
                    "user": os.getenv("METABASE_DB_USER"), "password": os.getenv("METABASE_DB_PASSWORD"),
                    "ssl": False},
    })
    time.sleep(5)  # give the first schema sync a moment
    return db["id"]


def get_collection_id() -> int:
    for c in api("GET", "/collection"):
        if c.get("name") == COLLECTION and not c.get("archived"):
            return c["id"]
    return api("POST", "/collection", json={"name": COLLECTION, "color": "#509EE3"})["id"]


def archive_old(collection_id: int) -> None:
    """Rerunning rebuilds everything, so archive what the last run made."""
    items = api("GET", f"/collection/{collection_id}/items")
    items = items.get("data", items)
    for item in items:
        if item["model"] == "dashboard":
            api("PUT", f"/dashboard/{item['id']}", json={"archived": True})
        elif item["model"] == "card":
            api("PUT", f"/card/{item['id']}", json={"archived": True})


def create_card(db_id: int, collection_id: int, spec: dict) -> int:
    card = api("POST", "/card", json={
        "name": spec["name"],
        "display": spec["display"],
        "collection_id": collection_id,
        "visualization_settings": spec.get("viz", {}),
        "dataset_query": {"type": "native", "database": db_id, "native": {"query": spec["sql"].strip()}},
    })
    return card["id"]


def main() -> None:
    if not session.headers["x-api-key"]:
        sys.exit("METABASE_API_KEY is missing from .env")
    db_id = get_database_id()
    collection_id = get_collection_id()
    archive_old(collection_id)

    card_ids = {key: create_card(db_id, collection_id, spec) for key, spec in CARDS.items()}

    dash = api("POST", "/dashboard", json={
        "name": DASHBOARD,
        "collection_id": collection_id,
        "description": "Daily snapshots of Thai food YouTube Shorts: what is growing fastest, "
                       "which small channels punch above their weight, and how videos grow over 14 days.",
    })
    dashcards = [
        {"id": -(i + 1), "card_id": card_ids[key], "col": col, "row": row,
         "size_x": w, "size_y": h, "parameter_mappings": [], "visualization_settings": {}}
        for i, (key, col, row, w, h) in enumerate(LAYOUT)
    ]
    api("PUT", f"/dashboard/{dash['id']}", json={"dashcards": dashcards})
    print(f"Dashboard ready: {BASE}/dashboard/{dash['id']}")


if __name__ == "__main__":
    main()
