-- One row per video, with clean types and a few helper flags.
select
    video_id,
    channel_id,
    title,
    published_at,
    category_id,
    discovered_by,
    first_seen_date,
    -- duration arrives as ISO 8601 text, e.g. 'PT1M5S'. Postgres can cast that to an interval.
    extract(epoch from duration::interval)::int        as duration_seconds,
    extract(epoch from duration::interval) <= 180       as is_short,       -- YouTube Shorts are up to 3 minutes
    -- regionCode=TH does not mean the channel is Thai (most have no country), so check for Thai letters.
    title ~ '[ก-๙]'                                     as is_thai_title,
    'https://www.youtube.com/watch?v=' || video_id      as video_url
from {{ source('raw', 'videos') }}
