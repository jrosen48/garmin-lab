-- One local calendar day of minute-level series. Param: date (YYYY-MM-DD)
SELECT metric, ts, value
FROM intraday
WHERE date = CAST(? AS DATE) AND metric <> 'hrv'
ORDER BY metric, ts
