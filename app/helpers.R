# Helpers for the Garmin Lab app: data access, the metric catalogue, chart styling.

# ---- data access -----------------------------------------------------------
# The app reads only the Parquet files in data/, through an in-memory DuckDB.
open_data <- function(dir = "data") {
  if (!file.exists(file.path(dir, "daily.parquet"))) {
    stop("No data in app/data yet. Run `python -m garminlab demo` for simulated data, ",
         "or import your own export (see README.md).", call. = FALSE)
  }
  con <- DBI::dbConnect(duckdb::duckdb(), dbdir = ":memory:")
  for (t in c("daily", "intraday", "sleep_stages", "hourly", "activities",
              "signals", "episodes", "events",
              "workouts", "workout_points", "workout_laps")) {
    path <- normalizePath(file.path(dir, paste0(t, ".parquet")), winslash = "/", mustWork = TRUE)
    DBI::dbExecute(con, sprintf("CREATE VIEW %s AS SELECT * FROM read_parquet('%s')", t, path))
  }
  con
}

read_sql <- function(name) {
  paste(readLines(file.path("sql", paste0(name, ".sql")), warn = FALSE), collapse = "\n")
}

# Run a query from sql/. `params` fill the ? placeholders in order;
# `subs` replace {name} template slots (only ever with whitelisted values).
run_sql <- function(con, name, params = list(), subs = list()) {
  sql <- read_sql(name)
  for (key in names(subs)) {
    sql <- gsub(paste0("{", key, "}"), as.character(subs[[key]]), sql, fixed = TRUE)
  }
  if (length(params) == 0) {
    return(DBI::dbGetQuery(con, sql))
  }
  DBI::dbGetQuery(con, sql, params = unname(as.list(params)))
}

# ---- metric catalogue ------------------------------------------------------
# Daily metrics offered in Trends and Relationships: column -> label, unit, digits.
daily_metrics <- list(
  resting_hr    = list(label = "Resting heart rate", unit = "bpm", digits = 0),
  hrv_night     = list(label = "Overnight HRV", unit = "ms", digits = 0),
  hrv_weekly    = list(label = "HRV, Garmin's 7-day average", unit = "ms", digits = 0),
  sleep_h       = list(label = "Sleep duration", unit = "h", digits = 1),
  sleep_score   = list(label = "Sleep score", unit = "", digits = 0),
  deep_h        = list(label = "Deep sleep", unit = "h", digits = 1),
  rem_h         = list(label = "REM sleep", unit = "h", digits = 1),
  awake_h       = list(label = "Awake during night", unit = "h", digits = 1),
  bed_h         = list(label = "Bedtime (hours from midnight)", unit = "h", digits = 1),
  wake_h        = list(label = "Wake time (hours from midnight)", unit = "h", digits = 1),
  sleep_resp    = list(label = "Sleep breathing rate", unit = "br/min", digits = 1),
  avg_stress    = list(label = "Average stress", unit = "", digits = 0),
  bb_high       = list(label = "Body Battery high", unit = "", digits = 0),
  bb_low        = list(label = "Body Battery low", unit = "", digits = 0),
  steps         = list(label = "Steps", unit = "steps", digits = 0),
  intensity_min = list(label = "Intensity minutes", unit = "min", digits = 0),
  active_kcal   = list(label = "Active calories", unit = "kcal", digits = 0),
  vo2max        = list(label = "VO2 max", unit = "ml/kg/min", digits = 1),
  readiness     = list(label = "Training readiness", unit = "", digits = 0),
  load_acute    = list(label = "Acute training load", unit = "", digits = 0),
  load_chronic  = list(label = "Chronic training load", unit = "", digits = 0),
  activity_h    = list(label = "Activity time", unit = "h", digits = 1),
  activity_moving_h = list(label = "Activity moving time", unit = "h", digits = 1),
  activity_km   = list(label = "Activity distance", unit = "km", digits = 1),
  zone_easy_min = list(label = "Workout time in heart-rate zones 1 to 3", unit = "min", digits = 0),
  zone_hard_min = list(label = "Workout time in heart-rate zones 4 and 5", unit = "min", digits = 0),
  # running fitness from workout traces (see garminlab/fitness.py). These exist only on
  # days with a qualifying run, so a rolling mean needs just min_days of them.
  run_hr_at_pace = list(label = "Running heart rate at your usual pace", unit = "bpm", digits = 0,
                        min_days = 3),
  run_drift_pct  = list(label = "Drift in long runs, second half against first", unit = "%", digits = 1,
                        min_days = 2),
  # research-derived measures (see garminlab/research.py for sources and caveats)
  night_hr         = list(label = "Overnight heart rate, 00:00 to 07:00", unit = "bpm", digits = 1),
  illness_index    = list(label = "Combined deviation index", unit = "", digits = 1),
  hrv_7            = list(label = "HRV, 7-day mean", unit = "ms", digits = 1),
  hrv_cv7          = list(label = "HRV day-to-day variation, 7-day CV", unit = "%", digits = 1),
  sri_7            = list(label = "Sleep Regularity Index, 7 nights", unit = "", digits = 0),
  midsleep_h       = list(label = "Mid-sleep (hours from midnight)", unit = "h", digits = 1),
  midsleep_sd_7    = list(label = "Mid-sleep spread, 7-night SD", unit = "h", digits = 2),
  social_jetlag_28 = list(label = "Social jet lag, weekend minus weekday", unit = "h", digits = 2),
  is_7             = list(label = "Interdaily stability of activity", unit = "", digits = 2),
  iv_7             = list(label = "Intradaily variability of activity", unit = "", digits = 2),
  hr_mesor         = list(label = "Heart rate rhythm: 24-hour level", unit = "bpm", digits = 1),
  hr_amp           = list(label = "Heart rate rhythm: amplitude", unit = "bpm", digits = 1),
  hr_peak_h        = list(label = "Heart rate rhythm: hour of peak", unit = "h", digits = 1),
  dhrps_28         = list(label = "Heart rate per 1,000 steps, 28 days", unit = "", digits = 2)
)

metric_choices <- function() {
  stats::setNames(names(daily_metrics), vapply(daily_metrics, function(m) m$label, character(1)))
}

metric_title <- function(col) {
  m <- daily_metrics[[col]]
  if (nzchar(m$unit)) paste0(m$label, " (", m$unit, ")") else m$label
}

# Minute-level series shown in Day, Night and Rhythms.
series <- list(
  hr           = list(label = "Heart rate", unit = "bpm", color = "#ec4647", digits = 0, gap_min = 12),
  stress       = list(label = "Stress", unit = "", color = "#f47230", digits = 0, gap_min = 12),
  body_battery = list(label = "Body Battery", unit = "", color = "#257de0", digits = 0, gap_min = 20),
  steps        = list(label = "Steps per 15 min", unit = "steps", color = "#00b894", digits = 0, gap_min = 60),
  respiration  = list(label = "Breathing rate", unit = "br/min", color = "#6a4ce2", digits = 1, gap_min = 12),
  hrv          = list(label = "HRV (5-min)", unit = "ms", color = "#008a17", digits = 0, gap_min = 12)
)

series_choices <- function(keys) {
  stats::setNames(keys, vapply(series[keys], function(s) s$label, character(1)))
}

# Sleep stages, bottom to top on the hypnogram. Colours validated for
# colour-vision deficiency; position on the y axis carries the stage as well.
stages <- list(
  deep  = list(label = "Deep", color = "#1757ac"),
  light = list(label = "Light", color = "#84b9f3"),
  rem   = list(label = "REM", color = "#ee7fac"),
  awake = list(label = "Awake", color = "#f2a600")
)

# NightSignal levels. Each has a shape and a word as well as a colour.
alert_levels <- list(
  "0" = list(label = "Normal", mark = "\u25cf", color = "#0aac23"),
  "1" = list(label = "Elevated", mark = "\u25c6", color = "#fbb315"),
  "2" = list(label = "Alert", mark = "\u25b2", color = "#dc3c3d")
)

# ---- small utilities -------------------------------------------------------
ink <- "#191919"
ink_soft <- "#666666"
grid_col <- "#ececec"

# Insert NA rows where a series has a hole, so lines break instead of bridging it.
with_gaps <- function(df, max_gap_min) {
  df <- df[, c("ts", "value")]
  if (nrow(df) < 2) return(df)
  hole <- which(diff(as.numeric(df$ts)) > max_gap_min * 60)
  if (length(hole) == 0) return(df)
  filler <- data.frame(ts = df$ts[hole] + 1, value = NA_real_)
  out <- rbind(df, filler)
  out[order(out$ts), ]
}

fmt_num <- function(x, digits = 0, suffix = "") {
  if (length(x) == 0 || is.null(x) || is.na(x)) return("-")
  paste0(formatC(x, format = "f", digits = digits, big.mark = ","), suffix)
}

fmt_hm <- function(hours) {
  if (length(hours) == 0 || is.na(hours)) return("-")
  total <- round(hours * 60)
  sprintf("%dh %02dm", total %/% 60, total %% 60)
}

# Hours-from-midnight (can be negative for the evening before) -> "22:45"
fmt_clock <- function(hours) {
  if (length(hours) == 0 || is.na(hours)) return("-")
  mins <- round(hours * 60) %% 1440
  sprintf("%02d:%02d", mins %/% 60, mins %% 60)
}

# ---- chart styling ---------------------------------------------------------
axis_style <- function(title = "", ...) {
  list(title = list(text = title, font = list(size = 11, color = ink_soft)),
       gridcolor = grid_col, zeroline = FALSE, linecolor = grid_col,
       tickfont = list(size = 11, color = ink_soft), ...)
}

finish <- function(p, ...) {
  p <- plotly::layout(
    p,
    font = list(family = "system-ui, -apple-system, 'Segoe UI', sans-serif", color = ink, size = 12),
    paper_bgcolor = "rgba(0,0,0,0)", plot_bgcolor = "rgba(0,0,0,0)",
    margin = list(l = 48, r = 12, t = 12, b = 36),
    hoverlabel = list(bgcolor = "#ffffff", bordercolor = grid_col, font = list(color = ink)),
    ...
  )
  plotly::config(p, displaylogo = FALSE,
                 modeBarButtonsToRemove = c("lasso2d", "select2d", "autoScale2d"))
}

# One minute-level series as its own small panel (line, area or bars).
series_panel <- function(df, key, kind = "line", time_title = "") {
  s <- series[[key]]
  unit <- if (nzchar(s$unit)) paste0(" ", s$unit) else ""
  hover <- paste0("%{x|%H:%M}  <b>%{y:.", s$digits, "f}", unit, "</b><extra>", s$label, "</extra>")
  if (kind == "bar") {
    p <- plotly::plot_ly(df, x = ~ts, y = ~value, type = "bar", name = s$label,
                         marker = list(color = s$color), hovertemplate = hover,
                         showlegend = FALSE)
  } else {
    d <- with_gaps(df, s$gap_min)
    if (kind == "area") {
      rgb <- grDevices::col2rgb(s$color)[, 1]
      p <- plotly::plot_ly(d, x = ~ts, y = ~value, type = "scatter", mode = "lines",
                           name = s$label, connectgaps = FALSE,
                           line = list(color = s$color, width = 2),
                           fill = "tozeroy",
                           fillcolor = sprintf("rgba(%d,%d,%d,0.10)", rgb[1], rgb[2], rgb[3]),
                           hovertemplate = hover, showlegend = FALSE)
    } else {
      p <- plotly::plot_ly(d, x = ~ts, y = ~value, type = "scatter", mode = "lines",
                           name = s$label, connectgaps = FALSE,
                           line = list(color = s$color, width = 1.5),
                           hovertemplate = hover, showlegend = FALSE)
    }
  }
  plotly::layout(p,
                 xaxis = axis_style(time_title, tickformat = "%H:%M"),
                 yaxis = axis_style(s$label, rangemode = if (kind == "line") "normal" else "tozero"))
}

# Sleep stages as thick horizontal segments. flat = TRUE draws one thin band
# (used above the Day view); otherwise a stepped hypnogram with a row per stage.
stage_panel <- function(st, flat = FALSE) {
  p <- plotly::plot_ly()
  for (key in names(stages)) {
    sub <- st[st$stage == key, , drop = FALSE]
    if (nrow(sub) == 0) next
    sub$y <- if (flat) "Sleep" else stages[[key]]$label
    sub$mins <- round(as.numeric(difftime(sub$end_ts, sub$start_ts, units = "mins")))
    sub$label <- paste0(stages[[key]]$label, ", ", sub$mins, " min")
    p <- plotly::add_segments(
      p, data = sub, x = ~start_ts, xend = ~end_ts, y = ~y, yend = ~y,
      name = stages[[key]]$label, legendgroup = key,
      line = list(color = stages[[key]]$color, width = if (flat) 14 else 18),
      text = ~label,
      hovertemplate = "%{x|%H:%M}  <b>%{text}</b><extra></extra>"
    )
  }
  order <- if (flat) list("Sleep") else unname(lapply(stages, function(s) s$label))
  plotly::layout(p,
                 xaxis = axis_style("", tickformat = "%H:%M"),
                 yaxis = axis_style("", type = "category", categoryorder = "array",
                                    categoryarray = order, showgrid = FALSE))
}

# One daily z-score (or index) as a small line panel, with an optional dashed reference.
z_panel <- function(df, col, label, color, ref = NULL) {
  d <- data.frame(date = df$date, value = df[[col]])
  p <- plotly::plot_ly(d, x = ~date, y = ~value, type = "scatter", mode = "lines",
                       name = label, connectgaps = FALSE,
                       line = list(color = color, width = 1.5), showlegend = FALSE,
                       hovertemplate = paste0("%{x|%b %d, %Y}  <b>%{y:.1f}</b><extra>", label, "</extra>"))
  if (!is.null(ref)) {
    p <- plotly::add_lines(p, x = range(d$date), y = c(ref, ref), inherit = FALSE,
                           line = list(color = ink_soft, width = 1.5, dash = "dash"),
                           hoverinfo = "skip", showlegend = FALSE)
  }
  plotly::layout(p, xaxis = axis_style(""), yaxis = axis_style(label))
}

# Dates print as numbers in renderTable unless turned into text first.
show_date <- function(x) ifelse(is.na(x), "-", format(as.Date(x), "%b %d, %Y"))

# ---- workouts ----------------------------------------------------------------
# The series in a workout's trace: column -> label, unit, colour, digits, panel height.
traces <- list(
  hr      = list(label = "Heart rate", unit = "bpm", color = "#ec4647", digits = 0, height = 1.6),
  kmh     = list(label = "Speed", unit = "km/h", color = "#257de0", digits = 1, height = 1.3),
  alt_m   = list(label = "Elevation", unit = "m", color = "#008a17", digits = 0, height = 1.1),
  cadence = list(label = "Cadence", unit = "per min", color = "#00b894", digits = 0, height = 1.0),
  power   = list(label = "Power", unit = "W", color = "#6a4ce2", digits = 0, height = 1.0),
  temp_c  = list(label = "Temperature", unit = "°C", color = "#f47230", digits = 0, height = 0.8)
)

# Heart-rate zones, low to high: one hue, light to dark, and a neutral below zone 1.
zone_colors <- c("#c4c4c4", "#84b9f3", "#519ced", "#257de0", "#1757ac", "#0e3d7e")

# One hue, light to dark, for colouring a route by a measure.
route_scale <- list(c(0, "#cce3fd"), c(0.35, "#84b9f3"), c(0.7, "#257de0"), c(1, "#0e3d7e"))

# "trail_running" -> "Trail running"
pretty_sport <- function(x) {
  x <- gsub("_", " ", gsub("_v2$", "", x))
  paste0(toupper(substring(x, 1, 1)), substring(x, 2))
}

# Sports whose speed people read as a pace (minutes per km).
uses_pace <- function(sport) !is.na(sport) & sport %in% c("running", "walking", "hiking")

# Seconds -> "38:20" or "1:06:15". Vectorised.
fmt_dur <- function(s) {
  ok <- is.finite(s)
  s <- as.integer(round(ifelse(ok, s, 0)))
  out <- ifelse(s >= 3600, sprintf("%d:%02d:%02d", s %/% 3600L, s %% 3600L %/% 60L, s %% 60L),
                sprintf("%d:%02d", s %/% 60L, s %% 60L))
  ifelse(ok, out, "-")
}

# Speed in m/s -> pace "5:32" (minutes per km). Vectorised.
fmt_pace <- function(speed) {
  ok <- is.finite(speed) & speed >= 0.3          # slower than 55 min/km reads as stopped
  p <- as.integer(round(1000 / ifelse(ok, speed, 1)))
  ifelse(ok, sprintf("%d:%02d", p %/% 60L, p %% 60L), "-")
}

# One series of a workout as its own panel. `xcol` is "ts" (clock time) or "km".
# With gap_s, the line breaks wherever the watch stopped logging for longer than that.
trace_panel <- function(d, xcol, key, unit = traces[[key]]$unit, gap_s = NULL, note = NULL) {
  s <- traces[[key]]
  df <- data.frame(x = d[[xcol]], y = as.numeric(d[[key]]), t = d$t,
                   note = if (is.null(note)) "" else note, stringsAsFactors = FALSE)
  df <- df[!is.na(df$x), , drop = FALSE]
  if (!is.null(gap_s) && nrow(df) > 1) {
    hole <- which(diff(df$t) > gap_s)
    if (length(hole) > 0) {
      filler <- df[hole, , drop = FALSE]
      filler$y <- NA_real_
      df <- rbind(df, filler)
      df <- df[order(df$t, is.na(df$y)), , drop = FALSE]
    }
  }
  where <- if (xcol == "ts") "%{x|%H:%M:%S}" else "%{x:.2f} km"
  hover <- paste0(where, "  <b>%{y:.", s$digits, "f} ", unit, "</b>%{text}<extra>", s$label, "</extra>")
  p <- plotly::plot_ly(df, x = ~x, y = ~y, text = ~note, type = "scatter", mode = "lines",
                       name = s$label, connectgaps = FALSE,
                       line = list(color = s$color, width = 1.5),
                       hovertemplate = hover, showlegend = FALSE)
  xaxis <- if (xcol == "ts") axis_style("", tickformat = "%H:%M") else axis_style("Distance (km)")
  plotly::layout(p, xaxis = xaxis, yaxis = axis_style(paste0(s$label, " (", unit, ")")))
}

# The route as a plain line on a kilometre grid, coloured by one measure. No map
# tiles are fetched, so nothing leaves this computer.
route_plot <- function(d, key, label, unit, digits) {
  g <- d[!is.na(d$lat) & !is.na(d$lon), , drop = FALSE]
  lat0 <- mean(range(g$lat))
  g$x <- (g$lon - mean(range(g$lon))) * cos(lat0 * pi / 180) * 111.32
  g$y <- (g$lat - lat0) * 110.57
  g$value <- as.numeric(g[[key]])
  g$where <- paste0(format(g$ts, "%H:%M:%S", tz = "UTC"),
                    ifelse(is.na(g$km), "", sprintf(", %.2f km", g$km)))
  p <- plotly::plot_ly()
  p <- plotly::add_trace(p, data = g, x = ~x, y = ~y, type = "scatter", mode = "lines",
                         line = list(color = "#c4c4c4", width = 1), hoverinfo = "skip",
                         showlegend = FALSE)
  shown <- g[!is.na(g$value), , drop = FALSE]
  if (nrow(shown) > 0) {
    p <- plotly::add_trace(
      p, data = shown, x = ~x, y = ~y, text = ~where, type = "scatter", mode = "markers",
      marker = list(color = ~value, colorscale = route_scale, size = 5, showscale = TRUE,
                    cmin = stats::quantile(shown$value, 0.02), cmax = stats::quantile(shown$value, 0.98),
                    colorbar = list(title = list(text = unit), thickness = 12, len = 0.8)),
      hovertemplate = paste0("%{text}  <b>%{marker.color:.", digits, "f} ", unit,
                             "</b><extra>", label, "</extra>"),
      showlegend = FALSE)
  }
  ends <- g[c(1, nrow(g)), , drop = FALSE]
  ends$name <- c("Start", "Finish")
  p <- plotly::add_trace(p, data = ends, x = ~x, y = ~y, text = ~name, type = "scatter",
                         mode = "markers+text", textposition = c("top center", "bottom center"),
                         textfont = list(color = ink, size = 12),
                         marker = list(color = "#ffffff", size = 11, symbol = c("circle", "square"),
                                       line = list(color = ink, width = 2)),
                         hovertemplate = "<b>%{text}</b><extra></extra>", showlegend = FALSE)
  plotly::layout(p,
                 xaxis = axis_style("", ticksuffix = " km"),
                 yaxis = axis_style("", ticksuffix = " km", scaleanchor = "x", scaleratio = 1))
}

# Minutes in each heart-rate zone as the watch counted them, one bar per zone.
zone_plot <- function(w) {
  secs <- as.numeric(unlist(w[paste0("zone", 0:5, "_s")]))
  starts <- suppressWarnings(as.integer(strsplit(w$hr_zone_starts, ",", fixed = TRUE)[[1]]))
  ranges <- if (length(starts) == 6 && !anyNA(starts)) {
    c(paste0("under ", starts[1]), paste0(starts[1:4], " to ", starts[2:5] - 1), paste0(starts[5], " and up"))
  } else rep("", 6)
  z <- data.frame(zone = c("Below zone 1", paste("Zone", 1:5)), mins = secs / 60, range = ranges,
                  stringsAsFactors = FALSE)
  z$share <- if (sum(secs) > 0) 100 * secs / sum(secs) else 0
  z$text <- ifelse(z$mins >= 0.5, sprintf("%.0f min, %.0f%%", z$mins, z$share), "")
  z$axis <- ifelse(nzchar(z$range), paste0(z$zone, "<br><span style='color:", ink_soft, "'>",
                                           z$range, " bpm</span>"), z$zone)
  p <- plotly::plot_ly(z, x = ~mins, y = ~axis, type = "bar", orientation = "h",
                       text = ~text, textposition = "outside", cliponaxis = FALSE,
                       textfont = list(color = ink, size = 11),
                       marker = list(color = zone_colors),
                       customdata = ~share,
                       hovertemplate = "%{y}<br><b>%{x:.1f} min</b>, %{customdata:.0f}% of the time<extra></extra>",
                       showlegend = FALSE)
  plotly::layout(p, bargap = 0.25,
                 xaxis = axis_style("Minutes", range = c(0, max(z$mins, 1) * 1.3)),   # room for the labels
                 yaxis = axis_style("", type = "category", categoryorder = "array",
                                    categoryarray = z$axis, showgrid = FALSE))
}
