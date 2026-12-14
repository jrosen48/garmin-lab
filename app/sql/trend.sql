-- A daily metric with a trailing rolling mean over calendar days.
-- Template: {col} = column in daily, {k1} = window length minus 1, {minn} = minimum
-- days of data needed inside the window. Params: from date, to date
WITH spine AS (
    SELECT CAST(d AS DATE) AS date
    FROM generate_series((SELECT CAST(min(date) AS TIMESTAMP) FROM daily),
                         (SELECT CAST(max(date) AS TIMESTAMP) FROM daily),
                         INTERVAL 1 DAY) t(d)
), s AS (
    SELECT x.date, CAST(d.{col} AS DOUBLE) AS value
    FROM spine x LEFT JOIN daily d USING (date)
), r AS (
    SELECT date, value, avg(value) OVER w AS smooth, count(value) OVER w AS n
    FROM s
    WINDOW w AS (ORDER BY date ROWS BETWEEN {k1} PRECEDING AND CURRENT ROW)
)
SELECT date, value, CASE WHEN n >= {minn} THEN smooth END AS smooth
FROM r
WHERE date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
ORDER BY date
