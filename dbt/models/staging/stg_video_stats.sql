-- One row per video per day.
select
    video_id || '_' || snapshot_date        as video_day_id,   -- one key column, so it can be tested for uniqueness
    video_id,
    snapshot_date,
    view_count,
    like_count,      -- NULL when the creator hides likes (not 0)
    comment_count    -- NULL when comments are turned off (not 0)
from {{ source('raw', 'video_stats') }}
