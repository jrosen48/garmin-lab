-- The trace of one recorded workout. Param: workout id.
-- Template: {step} keeps every step-th reading (1 = all of them), so a recording
-- of many hours stays quick to draw. Speed is in m/s; ts is the local clock time.
SELECT p.t, w.start_local + to_seconds(p.t) AS ts, p.lat, p.lon,
       p.dist_m / 1000.0 AS km, p.speed * 3.6 AS kmh, p.speed, p.alt_m,
       p.hr, p.cadence, p.power, p.temp_c
FROM workout_points p JOIN workouts w USING (id)
WHERE p.id = ?
QUALIFY (row_number() OVER (ORDER BY p.t) - 1) % {step} = 0
ORDER BY p.t
