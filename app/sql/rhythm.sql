-- Hour-of-day values for one series over a date range.
-- Params: metric, from date, to date
SELECT date, hour, value
FROM hourly
WHERE metric = ? AND date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
ORDER BY date, hour
