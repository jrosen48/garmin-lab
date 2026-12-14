-- Illnesses you logged, with the first red alert within 7 days either side.
-- lead_days > 0 means the alert came before the date you logged. Param: series
SELECT date, label, first_alert, lead_days
FROM events
WHERE series = ?
ORDER BY date DESC
