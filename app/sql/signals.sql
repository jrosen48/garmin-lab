-- Nightly value, baseline and NightSignal level (0 green, 1 yellow, 2 red).
-- Params: series ('rhr' or 'night'), from date, to date
SELECT date, value, baseline, delta, level
FROM signals
WHERE series = ? AND date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
ORDER BY date
