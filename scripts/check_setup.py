"""Sanity check: is the API key valid and is Postgres reachable?

Run: .venv/bin/python scripts/check_setup.py
Costs 1 YouTube quota unit. Never prints the key.
"""
import os
import sys

import psycopg
import requests
from dotenv import load_dotenv

load_dotenv()
ok = True

# 1) YouTube API: videos.list with chart=mostPopular costs 1 unit.
key = os.getenv("YOUTUBE_API_KEY", "")
resp = requests.get(
    "https://www.googleapis.com/youtube/v3/videos",
    params={"part": "snippet", "chart": "mostPopular", "regionCode": "TH", "maxResults": 1},
    headers={"X-goog-api-key": key},  # header, not URL, so the key never shows up in logs
    timeout=15,
)
if resp.ok:
    title = resp.json()["items"][0]["snippet"]["title"]
    print(f"[OK] YouTube API key works. Sample trending video: {title[:60]}")
else:
    reason = resp.json().get("error", {}).get("errors", [{}])[0].get("reason", resp.status_code)
    print(f"[FAIL] YouTube API returned {resp.status_code}: {reason}")
    ok = False

# 2) Postgres: connect from the Mac through the mapped port.
try:
    with psycopg.connect(
        host=os.getenv("POSTGRES_HOST"),
        port=os.getenv("POSTGRES_PORT"),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
        dbname=os.getenv("POSTGRES_DB"),
        connect_timeout=5,
    ) as conn:
        tables = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'raw' ORDER BY 1"
        ).fetchall()
        print(f"[OK] Postgres reachable. raw tables: {[t[0] for t in tables]}")
except psycopg.OperationalError as e:
    print(f"[FAIL] Postgres: {e}")
    ok = False

sys.exit(0 if ok else 1)
