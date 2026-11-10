-- Raw layer: data as loaded from the YouTube API, lightly typed.
-- dbt (Phase 2) reads from this schema; nothing else should write here except load.py.

CREATE SCHEMA IF NOT EXISTS raw;

-- One row per video. Metadata rarely changes.
-- first_seen_date drives the 14-day tracking window and must NOT be overwritten on upsert.
CREATE TABLE IF NOT EXISTS raw.videos (
    video_id         TEXT PRIMARY KEY,
    channel_id       TEXT        NOT NULL,
    title            TEXT,
    description      TEXT,
    published_at     TIMESTAMPTZ,
    duration         TEXT,            -- ISO 8601, e.g. PT45S (parsed later in dbt)
    category_id      TEXT,
    tags             JSONB,
    discovered_by    TEXT,            -- search keyword that first found the video
    first_seen_date  DATE        NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per video per day. This is the time series.
-- Composite primary key = the idempotency guarantee: reruns update, never duplicate.
CREATE TABLE IF NOT EXISTS raw.video_stats (
    video_id       TEXT   NOT NULL REFERENCES raw.videos (video_id),
    snapshot_date  DATE   NOT NULL,
    view_count     BIGINT,
    like_count     BIGINT,             -- NULL when the creator hides likes
    comment_count  BIGINT,             -- NULL when comments are disabled
    loaded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (video_id, snapshot_date)
);

-- One row per channel per day (subscriber growth).
CREATE TABLE IF NOT EXISTS raw.channel_stats (
    channel_id        TEXT NOT NULL,
    snapshot_date     DATE NOT NULL,
    channel_title     TEXT,
    subscriber_count  BIGINT,          -- NULL when the channel hides it
    video_count       BIGINT,
    view_count        BIGINT,
    loaded_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (channel_id, snapshot_date)
);
