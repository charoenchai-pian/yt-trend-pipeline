-- One row per video per day, with real day-over-day growth.
--
-- Some days are missing (the Mac had no network), so "previous snapshot" can be 2-4 days back.
-- views_per_day divides by the real gap in days, so growth across a gap is not overstated.
with stats as (
    select * from {{ ref('stg_video_stats') }}
),

videos as (
    select video_id, first_seen_date, published_at from {{ ref('stg_videos') }}
),

with_previous as (
    select
        stats.*,
        videos.first_seen_date,
        videos.published_at,
        lag(stats.snapshot_date) over w as prev_snapshot_date,
        lag(stats.view_count)    over w as prev_view_count
    from stats
    join videos using (video_id)
    window w as (partition by stats.video_id order by stats.snapshot_date)
)

select
    video_day_id,
    video_id,
    snapshot_date,
    snapshot_date - first_seen_date + 1                       as tracking_day,     -- 1 = the day we found it
    snapshot_date - (published_at at time zone 'Asia/Bangkok')::date as video_age_days,
    view_count,
    like_count,
    comment_count,
    prev_snapshot_date,
    snapshot_date - prev_snapshot_date                        as days_since_prev,  -- 1 normally, more after a gap
    view_count - prev_view_count                              as views_gained,     -- can be negative (YouTube removes fake views)
    round((view_count - prev_view_count)::numeric
          / nullif(snapshot_date - prev_snapshot_date, 0), 1) as views_per_day,
    round((coalesce(like_count, 0) + coalesce(comment_count, 0))::numeric
          / nullif(view_count, 0), 4)                         as engagement_rate
from with_previous
