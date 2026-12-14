-- Overnight series: 5-minute HRV for the night, plus heart rate, stress and
-- breathing from 30 minutes before sleep to 30 minutes after waking.
-- Params: date x4
WITH w AS (
    SELECT sleep_start - INTERVAL 30 MINUTE AS a, sleep_end + INTERVAL 30 MINUTE AS b
    FROM daily WHERE date = CAST(? AS DATE)
)
SELECT i.metric, i.ts, i.value
FROM intraday i, w
WHERE i.date BETWEEN CAST(? AS DATE) - 1 AND CAST(? AS DATE)
  AND ((i.metric = 'hrv' AND i.date = CAST(? AS DATE))
       OR (i.metric IN ('hr', 'stress', 'respiration') AND i.ts BETWEEN w.a AND w.b))
ORDER BY i.metric, i.ts
