-- One row per channel per day.
select
    channel_id || '_' || snapshot_date      as channel_day_id,
    channel_id,
    snapshot_date,
    channel_title,
    subscriber_count,   -- NULL when the channel hides it. The API also rounds it to 3 significant figures.
    video_count,
    view_count          as channel_view_count
from {{ source('raw', 'channel_stats') }}
