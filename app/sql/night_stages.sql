-- Sleep stages for the night that ended on this date. Param: date
SELECT start_ts, end_ts, stage
FROM sleep_stages
WHERE date = CAST(? AS DATE)
ORDER BY start_ts
