-- View counts should only go up, but real data shows YouTube sometimes lowers them
-- (likely removing fake views). So this is a WARNING to watch, not an error that stops the build.
{{ config(severity = 'warn') }}

select video_id, snapshot_date, views_gained
from {{ ref('fct_video_daily') }}
where views_gained < 0
