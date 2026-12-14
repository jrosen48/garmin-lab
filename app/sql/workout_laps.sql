-- The laps of one recorded workout, as the watch marked them. Param: workout id
SELECT lap, start_s, timer_s, distance_m, avg_speed, avg_hr, max_hr,
       ascent_m, descent_m, cadence, avg_power
FROM workout_laps
WHERE id = ?
ORDER BY lap
