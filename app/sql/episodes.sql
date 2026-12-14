-- Red-alert episodes, newest first. Params: series, from date
SELECT start_date, end_date, nights, peak_delta, near_logged_illness
FROM episodes
WHERE series = ? AND end_date >= CAST(? AS DATE)
ORDER BY start_date DESC
