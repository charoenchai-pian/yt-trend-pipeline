-- "What is taking off right now?" One row per video seen in the latest snapshot, ranked by growth.
--
-- underdog_score = views gained per day per 1,000 subscribers: a small channel growing fast scores high.
with latest_day as (
    select max(snapshot_date) as snapshot_date from {{ ref('fct_video_daily') }}
),

today as (
    select f.*
    from {{ ref('fct_video_daily') }} f
    join latest_day using (snapshot_date)
    where f.views_per_day is not null          -- needs a previous snapshot to measure growth
),

channels as (
    select channel_id, snapshot_date, channel_title, subscriber_count
    from {{ ref('stg_channel_stats') }}
)

select
    rank() over (order by today.views_per_day desc)          as trending_rank,
    today.snapshot_date,
    today.video_id,
    v.title,
    channels.channel_title,
    channels.subscriber_count,
    today.tracking_day,
    today.video_age_days,
    today.view_count,
    today.views_per_day,
    today.engagement_rate,
    round(today.views_per_day * 1000.0 / nullif(channels.subscriber_count, 0), 1) as underdog_score,
    v.discovered_by,
    v.is_thai_title,
    v.video_url
from today
join {{ ref('stg_videos') }} v using (video_id)
left join channels
       on channels.channel_id = v.channel_id
      and channels.snapshot_date = today.snapshot_date
