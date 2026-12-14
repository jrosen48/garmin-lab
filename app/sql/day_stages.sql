-- Sleep stage segments that fall inside one local day, clipped to that day.
-- Params: date, date
SELECT greatest(start_ts, CAST(? AS TIMESTAMP)) AS start_ts,
       least(end_ts, CAST(? AS TIMESTAMP) + INTERVAL 1 DAY) AS end_ts,
       stage
FROM sleep_stages
WHERE date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) + 1
  AND end_ts > CAST(? AS TIMESTAMP)
  AND start_ts < CAST(? AS TIMESTAMP) + INTERVAL 1 DAY
ORDER BY start_ts
