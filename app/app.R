# Garmin Lab: a fine-grained view of Garmin data. Runs on this computer only.
# Reads data/*.parquet written by `python -m garminlab publish`.

library(shiny)
library(bslib)
library(plotly)

source("helpers.R", local = TRUE)

con <- open_data("data")
onStop(function() DBI::dbDisconnect(con, shutdown = TRUE))

meta <- jsonlite::fromJSON(file.path("data", "meta.json"))
daily <- DBI::dbGetQuery(con, "SELECT * FROM daily ORDER BY date")
daily$date <- as.Date(daily$date)

# Recorded workouts, oldest first. `kind` is the name shown for each.
workouts <- DBI::dbGetQuery(con, "SELECT * FROM workouts ORDER BY id")
workouts$kind <- pretty_sport(ifelse(
  !is.na(workouts$type), workouts$type,
  ifelse(is.na(workouts$sub_sport) | workouts$sub_sport == "generic", workouts$sport, workouts$sub_sport)))
workouts$label <- if (nrow(workouts) == 0) character(0) else paste0(
  format(workouts$start_local, "%Y-%m-%d %a %H:%M", tz = "UTC"), " \u00b7 ", workouts$kind,
  ifelse(is.na(workouts$distance_m) | workouts$distance_m < 1, "",
         sprintf(" \u00b7 %.1f km", workouts$distance_m / 1000)),
  " \u00b7 ", fmt_dur(workouts$timer_s))
sport_n <- sort(table(workouts$sport), decreasing = TRUE)
sport_choices <- c("All sports" = "all")
if (length(sport_n) > 0) {
  sport_choices <- c(sport_choices, stats::setNames(
    names(sport_n), paste0(pretty_sport(names(sport_n)), " (", sport_n, ")")))
}

# The pace that "heart rate at a set pace" refers to is the person's own (see fitness.py).
ref_pace <- if (is.null(meta$fitness$ref_pace_s)) NULL else
  sprintf("%d:%02d /km", meta$fitness$ref_pace_s %/% 60, meta$fitness$ref_pace_s %% 60)
if (!is.null(ref_pace)) {
  daily_metrics$run_hr_at_pace$label <- paste0("Running heart rate at ", ref_pace)
}

first_day <- min(daily$date)
last_day <- max(daily$date)
minute_last <- if (is.null(meta$minute_to)) last_day else as.Date(meta$minute_to)
is_demo <- isTRUE(meta$demo)

range_choices <- c("30 days" = "30", "90 days" = "90", "1 year" = "365",
                   "3 years" = "1095", "Everything" = "0")

range_start <- function(days) {
  days <- as.integer(days)
  if (is.na(days) || days == 0) first_day else max(first_day, last_day - days + 1)
}

# ---- UI pieces ---------------------------------------------------------------
tile <- function(title, value, note = NULL) {
  div(class = "border rounded p-2 bg-white", style = "flex: 1 1 130px; min-width: 130px;",
      div(class = "text-muted small", title),
      div(class = "fs-4 fw-semibold", value),
      if (!is.null(note)) div(class = "text-muted small", note))
}

tiles <- function(...) div(class = "d-flex flex-wrap gap-2 mb-3", ...)

controls <- function(...) div(class = "d-flex flex-wrap gap-3 align-items-end mb-2", ...)

date_bar <- function(id) {
  controls(
    actionButton(paste0(id, "_prev"), "← Earlier", class = "btn-outline-secondary mb-3"),
    dateInput(paste0(id, "_date"), NULL, value = minute_last, min = first_day,
              max = last_day, width = "150px"),
    actionButton(paste0(id, "_next"), "Later →", class = "btn-outline-secondary mb-3")
  )
}

ui <- page_navbar(
  title = "Garmin Lab",
  theme = bs_theme(version = 5, primary = "#257de0"),
  fillable = FALSE,

  nav_panel(
    "Day",
    date_bar("day"),
    uiOutput("day_tiles"),
    card(
      full_screen = TRUE,
      card_header("Every reading for the day, on one clock"),
      plotlyOutput("day_plot", height = "820px"),
      card_footer(class = "small text-muted",
                  "Drag across any panel to zoom all of them; double-click to reset. ",
                  downloadLink("day_csv", "Download this day's readings (CSV)"))
    )
  ),

  nav_panel(
    "Night",
    date_bar("night"),
    uiOutput("night_tiles"),
    card(
      full_screen = TRUE,
      card_header("The night that ended on this date"),
      plotlyOutput("night_plot", height = "760px")
    )
  ),

  nav_panel(
    "Workout",
    controls(
      selectInput("wk_sport", "Sport", sport_choices, width = "190px"),
      actionButton("wk_prev", "← Earlier", class = "btn-outline-secondary mb-3"),
      selectizeInput("wk_id", "Recording (type to search by date)", choices = NULL, width = "430px"),
      actionButton("wk_next", "Later →", class = "btn-outline-secondary mb-3"),
      radioButtons("wk_x", "Along", c("Time" = "ts", "Distance" = "km"), inline = TRUE)
    ),
    uiOutput("wk_tiles"),
    card(
      full_screen = TRUE,
      card_header(textOutput("wk_title", inline = TRUE)),
      plotlyOutput("wk_plot", height = "720px"),
      card_footer(class = "small text-muted",
                  textOutput("wk_note", inline = TRUE), " ",
                  downloadLink("wk_csv", "Download every reading (CSV)"))
    ),
    layout_columns(
      col_widths = c(7, 5),
      card(
        full_screen = TRUE,
        card_header(
          class = "d-flex justify-content-between align-items-center",
          "Route",
          selectInput("wk_colour", NULL,
                      c("Coloured by speed" = "kmh", "Coloured by heart rate" = "hr",
                        "Coloured by elevation" = "alt_m"), width = "230px")
        ),
        plotlyOutput("wk_route", height = "460px"),
        card_footer(class = "small text-muted",
                    "Drawn from the recorded positions on a kilometre grid, north up. No map is ",
                    "fetched, so your routes stay on this computer.")
      ),
      card(
        full_screen = TRUE,
        card_header("Time in heart-rate zones"),
        plotlyOutput("wk_zones", height = "460px"),
        card_footer(class = "small text-muted",
                    "As the watch counted it, with the zone limits set on the watch that day.")
      )
    ),
    card(card_header("Laps, as the watch marked them"), tableOutput("wk_laps"))
  ),

  nav_panel(
    "Illness watch",
    controls(
      selectInput("ill_series", "Signal",
                  c("Garmin resting heart rate" = "rhr",
                    "Overnight heart rate, 00:00 to 07:00" = "night"), width = "290px"),
      selectInput("ill_range", "Period", range_choices, selected = "365", width = "130px")
    ),
    uiOutput("ill_tiles"),
    card(
      full_screen = TRUE,
      card_header("Night-time heart rate against your own baseline"),
      plotlyOutput("ill_plot", height = "420px"),
      card_footer(class = "small text-muted",
                  "NightSignal rules (Alavi et al., Nature Medicine 2022): an alert needs two nights ",
                  "in a row at 4 bpm or more above baseline. In that study it flagged 80% of COVID-19 ",
                  "cases at or before symptoms, and also fired for alcohol, hard training, travel, ",
                  "poor sleep and vaccination. A screening signal, not a diagnosis.")
    ),
    card(
      full_screen = TRUE,
      card_header("How far each signal sits from your previous 28 days"),
      plotlyOutput("ill_z_plot", height = "560px"),
      card_footer(class = "small text-muted",
                  "Robust z-scores (median and MAD). Illness typically raises heart rate and ",
                  "breathing rate and lowers HRV (Natarajan et al., 2020). The combined index is ",
                  "this app's own average of the three, with HRV reversed; it has not been validated. ",
                  "Dashed line: 2.")
    ),
    card(card_header("Alert episodes in this period"), tableOutput("ill_episodes")),
    card(
      card_header("Illnesses you logged, and whether an alert came first"),
      tableOutput("ill_events"),
      card_footer(class = "small text-muted",
                  "Log your own illnesses in data/events.csv (columns: date,label), then run ",
                  "`python -m garminlab publish`. Lead is days from the first alert to the date you logged.")
    )
  ),

  nav_panel(
    "HRV balance",
    controls(selectInput("hrv_range", "Period", range_choices, selected = "90", width = "130px")),
    uiOutput("hrv_tiles"),
    card(
      full_screen = TRUE,
      card_header("7-day HRV against your own normal range"),
      plotlyOutput("hrv_plot", height = "440px"),
      card_footer(class = "small text-muted",
                  "After Plews et al. and Vesterinen et al.: judge the 7-day mean of log HRV, not ",
                  "single nights, against a band of your baseline mean plus or minus half a standard ",
                  "deviation (here, the 4 weeks before the current week). In those studies hard ",
                  "sessions were held back while the 7-day mean sat outside the band.")
    )
  ),

  nav_panel(
    "Trends",
    controls(
      selectInput("trend_metric", "Measure", metric_choices(), selected = "resting_hr", width = "240px"),
      selectInput("trend_window", "Rolling mean", c("7 days" = "7", "28 days" = "28", "90 days" = "90"),
                  selected = "28", width = "130px"),
      selectInput("trend_range", "Period", range_choices[-1], selected = "365", width = "130px"),
      radioButtons("trend_view", "View", c("Timeline" = "time", "Year over year" = "yoy"),
                   inline = TRUE)
    ),
    uiOutput("trend_tiles"),
    card(
      full_screen = TRUE,
      card_header(textOutput("trend_title", inline = TRUE)),
      plotlyOutput("trend_plot", height = "460px"),
      card_footer(class = "small text-muted",
                  downloadLink("trend_csv", "Download this series (CSV)"))
    )
  ),

  nav_panel(
    "Rhythms",
    controls(
      selectInput("rhythm_series", "Series",
                  series_choices(c("hr", "stress", "body_battery", "steps", "respiration")),
                  width = "200px"),
      selectInput("rhythm_range", "Period", range_choices, selected = "90", width = "130px")
    ),
    card(
      full_screen = TRUE,
      card_header(textOutput("rhythm_title", inline = TRUE)),
      plotlyOutput("rhythm_plot", height = "480px")
    ),
    card(
      full_screen = TRUE,
      card_header("When you slept: bedtime to wake time, each night"),
      plotlyOutput("sleep_timing_plot", height = "380px")
    )
  ),

  nav_panel(
    "Relationships",
    controls(
      selectInput("rel_x", "Horizontal", metric_choices(), selected = "activity_h", width = "220px"),
      selectInput("rel_y", "Vertical", metric_choices(), selected = "hrv_night", width = "220px"),
      selectInput("rel_lag", "Vertical measure taken",
                  c("the same day" = "0", "the next day" = "1", "two days later" = "2"),
                  selected = "1", width = "170px"),
      selectInput("rel_range", "Period", range_choices[-1], selected = "365", width = "130px")
    ),
    card(
      full_screen = TRUE,
      card_header(textOutput("rel_title", inline = TRUE)),
      plotlyOutput("rel_plot", height = "480px"),
      card_footer(class = "small text-muted", textOutput("rel_note", inline = TRUE))
    )
  ),

  nav_spacer(),
  nav_item(span(
    class = "navbar-text small",
    if (is_demo) span(class = "badge text-bg-warning me-2", "Demo data (simulated)"),
    paste0("Daily ", meta$daily_from, " to ", meta$daily_to,
           if (is.null(meta$minute_from)) " · no minute-level data yet"
           else paste0(" · minute-level from ", meta$minute_from),
           " · updated ", meta$generated)
  ))
)

# ---- server ------------------------------------------------------------------
server <- function(input, output, session) {

  # One selected date shared by the Day and Night pages.
  sel <- reactiveVal(minute_last)

  set_date <- function(d) {
    d <- as.Date(d)
    if (length(d) == 1 && !is.na(d)) sel(min(max(d, first_day), last_day))
  }

  lapply(c("day", "night"), function(id) {
    observeEvent(input[[paste0(id, "_date")]], set_date(input[[paste0(id, "_date")]]))
    observeEvent(input[[paste0(id, "_prev")]], set_date(sel() - 1))
    observeEvent(input[[paste0(id, "_next")]], set_date(sel() + 1))
  })

  observeEvent(sel(), {
    updateDateInput(session, "day_date", value = sel())
    updateDateInput(session, "night_date", value = sel())
  })

  day_row <- reactive(daily[daily$date == sel(), , drop = FALSE])

  # ---- Day -------------------------------------------------------------------
  day_data <- reactive(run_sql(con, "day_intraday", list(format(sel()))))

  output$day_tiles <- renderUI({
    r <- day_row()
    if (nrow(r) == 0) return(NULL)
    bb <- if (is.na(r$bb_low) || is.na(r$bb_high)) "-" else paste0(r$bb_low, " to ", r$bb_high)
    tiles(
      tile("Steps", fmt_num(r$steps)),
      tile("Resting heart rate", fmt_num(r$resting_hr, 0, " bpm"),
           paste0("range ", fmt_num(r$min_hr), " to ", fmt_num(r$max_hr))),
      tile("Average stress", fmt_num(r$avg_stress)),
      tile("Body Battery", bb, "low to high"),
      tile("Sleep last night", fmt_hm(r$sleep_h), paste0("score ", fmt_num(r$sleep_score))),
      tile("Overnight HRV", fmt_num(r$hrv_night, 0, " ms"))
    )
  })

  output$day_plot <- renderPlotly({
    d <- day_data()
    validate(need(nrow(d) > 0,
                  "No minute-level readings for this day yet. Run a backfill that covers it."))
    st <- run_sql(con, "day_stages", rep(format(sel()), 6))
    panels <- list()
    heights <- numeric(0)
    if (nrow(st) > 0) {
      panels[[1]] <- stage_panel(st, flat = TRUE)
      heights <- 0.5
    }
    specs <- list(list("hr", "line", 2.2), list("stress", "area", 1.3),
                  list("body_battery", "area", 1.3), list("steps", "bar", 1.2),
                  list("respiration", "line", 1.2))
    for (sp in specs) {
      sub <- d[d$metric == sp[[1]], , drop = FALSE]
      if (nrow(sub) > 0) {
        panels[[length(panels) + 1]] <- series_panel(sub, sp[[1]], sp[[2]])
        heights <- c(heights, sp[[3]])
      }
    }
    p <- subplot(panels, nrows = length(panels), shareX = TRUE, titleY = TRUE,
                 heights = heights / sum(heights), margin = 0.012)
    finish(p, hovermode = "x unified", bargap = 0.1,
           legend = list(orientation = "h", x = 0, y = 1.05))
  })

  output$day_csv <- downloadHandler(
    filename = function() paste0("garmin-day-", format(sel()), ".csv"),
    content = function(file) utils::write.csv(day_data(), file, row.names = FALSE)
  )

  # ---- Night -----------------------------------------------------------------
  output$night_tiles <- renderUI({
    r <- day_row()
    if (nrow(r) == 0 || is.na(r$sleep_h)) return(NULL)
    base <- if (is.na(r$hrv_base_low) || is.na(r$hrv_base_high)) NULL else
      paste0("your range ", fmt_num(r$hrv_base_low), " to ", fmt_num(r$hrv_base_high))
    tiles(
      tile("Asleep", fmt_hm(r$sleep_h), paste0("score ", fmt_num(r$sleep_score))),
      tile("In bed", paste0(fmt_clock(r$bed_h), " to ", fmt_clock(r$wake_h))),
      tile("Deep", fmt_hm(r$deep_h)),
      tile("REM", fmt_hm(r$rem_h)),
      tile("Awake", fmt_hm(r$awake_h)),
      tile("Overnight HRV", fmt_num(r$hrv_night, 0, " ms"), base),
      tile("Breathing", fmt_num(r$sleep_resp, 1, " br/min"))
    )
  })

  output$night_plot <- renderPlotly({
    day <- format(sel())
    st <- run_sql(con, "night_stages", list(day))
    d <- run_sql(con, "night_series", rep(day, 4))
    validate(need(nrow(st) > 0 || nrow(d) > 0,
                  "No minute-level sleep data for this night yet. Run a backfill that covers it."))
    panels <- list()
    heights <- numeric(0)
    if (nrow(st) > 0) {
      panels[[1]] <- stage_panel(st)
      heights <- 1.6
    }
    specs <- list(list("hrv", 1.4), list("hr", 1.4), list("stress", 1.0), list("respiration", 1.0))
    for (sp in specs) {
      sub <- d[d$metric == sp[[1]], , drop = FALSE]
      if (nrow(sub) > 0) {
        panels[[length(panels) + 1]] <- series_panel(sub, sp[[1]], "line")
        heights <- c(heights, sp[[2]])
      }
    }
    p <- subplot(panels, nrows = length(panels), shareX = TRUE, titleY = TRUE,
                 heights = heights / sum(heights), margin = 0.015)
    finish(p, hovermode = "x unified", showlegend = FALSE)
  })

  # ---- Workout ---------------------------------------------------------------
  no_workouts <- paste0("No workout recordings yet. They come from the FIT files inside a Garmin ",
                        "export: python -m garminlab import-export <export.zip>")

  wk_list <- reactive({
    req(input$wk_sport %in% sport_choices)
    if (input$wk_sport == "all") workouts else workouts[workouts$sport == input$wk_sport, , drop = FALSE]
  })

  # Fill the picker (newest first) and select one recording in it.
  wk_show <- function(id) {
    l <- wk_list()
    l <- l[rev(seq_len(nrow(l))), , drop = FALSE]
    updateSelectizeInput(session, "wk_id", choices = stats::setNames(as.character(l$id), l$label),
                         selected = as.character(id), server = TRUE)
  }

  observeEvent(wk_list(), {
    l <- wk_list()
    if (nrow(l) == 0) return()
    now <- suppressWarnings(as.integer(isolate(input$wk_id)))
    wk_show(if (length(now) == 1 && !is.na(now) && now %in% l$id) now else max(l$id))
  })

  wk_step <- function(by) {
    l <- wk_list()
    at <- match(suppressWarnings(as.integer(input$wk_id)), l$id)
    if (is.na(at)) return()
    wk_show(l$id[min(max(at + by, 1), nrow(l))])
  }
  observeEvent(input$wk_prev, wk_step(-1))
  observeEvent(input$wk_next, wk_step(1))

  wk_row <- reactive({
    validate(need(nrow(workouts) > 0, no_workouts))
    id <- suppressWarnings(as.integer(input$wk_id))
    req(length(id) == 1, !is.na(id), id %in% workouts$id)
    workouts[workouts$id == id, , drop = FALSE]
  })

  # Very long recordings are thinned for drawing; the CSV always has every reading.
  wk_thin <- reactive(max(1L, as.integer(ceiling(wk_row()$points / 6000))))
  wk_points <- reactive(run_sql(con, "workout_points", list(wk_row()$id), list(step = wk_thin())))

  output$wk_tiles <- renderUI({
    w <- wk_row()
    speed <- if (isTRUE(w$distance_m > 0) && isTRUE(w$timer_s > 0)) w$distance_m / w$timer_s else NA
    pace_tile <- if (is.na(speed)) NULL else if (uses_pace(w$sport)) {
      tile("Average pace", paste0(fmt_pace(speed), " /km"), fmt_num(speed * 3.6, 1, " km/h"))
    } else if (w$sport == "swimming") {
      tile("Average pace", paste0(fmt_pace(speed * 10), " /100 m"))
    } else tile("Average speed", fmt_num(speed * 3.6, 1, " km/h"))
    tiles(
      if (isTRUE(w$distance_m > 0)) tile("Distance", fmt_num(w$distance_m / 1000, 2, " km")),
      tile("Time", fmt_dur(w$timer_s),
           if (isTRUE(w$elapsed_s - w$timer_s > 30)) paste0(fmt_dur(w$elapsed_s), " start to finish")),
      pace_tile,
      if (!is.na(w$avg_hr)) tile("Average heart rate", fmt_num(w$avg_hr, 0, " bpm"),
                                 paste0("highest ", fmt_num(w$max_hr))),
      if (!is.na(w$ascent_m)) tile("Climbed", fmt_num(w$ascent_m, 0, " m"),
                                   paste0("descended ", fmt_num(w$descent_m, 0, " m"))),
      if (isTRUE(w$avg_power > 0)) tile("Average power", fmt_num(w$avg_power, 0, " W"),
                                        if (isTRUE(w$norm_power > 0)) paste0("normalized ", fmt_num(w$norm_power, 0, " W"))),
      if (!is.na(w$aerobic_te)) tile("Training effect", fmt_num(w$aerobic_te, 1),
                                     if (!is.na(w$anaerobic_te)) paste0("anaerobic ", fmt_num(w$anaerobic_te, 1))),
      if (!is.na(w$load)) tile("Training load", fmt_num(w$load, 0)),
      if (!is.na(w$hr_at_pace)) tile(paste0("Heart rate at ", ref_pace), fmt_num(w$hr_at_pace, 0, " bpm"),
                                     paste0("from ", fmt_num(w$run_min), " running minutes")),
      if (!is.na(w$drift_pct)) tile("Drift", paste0(if (w$drift_pct >= 0) "+" else "", fmt_num(w$drift_pct, 1), "%"),
                                    "heart rate for the same effort, second half against first")
    )
  })

  output$wk_title <- renderText({
    w <- wk_row()
    paste0(w$kind, if (!is.na(w$name) && nzchar(w$name)) paste0(": ", w$name),
           ", ", format(w$start_local, "%A %B %d, %Y at %H:%M", tz = "UTC"))
  })

  output$wk_note <- renderText({
    w <- wk_row()
    every <- if (is.na(w$interval_s)) "" else if (w$interval_s <= 1) "one reading a second" else
      paste0("a reading about every ", fmt_num(w$interval_s), " seconds")
    paste0(fmt_num(w$points), " readings, ", every,
           if (!is.na(w$device_name)) paste0(", recorded by ", gsub("_", " ", w$device_name)),
           if (wk_thin() > 1) paste0(". Drawn here: every ", wk_thin(), "th reading"), ".")
  })

  output$wk_plot <- renderPlotly({
    w <- wk_row()
    d <- wk_points()
    validate(need(nrow(d) > 0, "This recording has a summary but no readings."))
    xcol <- if (identical(input$wk_x, "km") && any(!is.na(d$km))) "km" else "ts"
    gap <- if (xcol == "ts") max(30, 5 * w$interval_s * wk_thin(), na.rm = TRUE) else NULL
    pace <- if (uses_pace(w$sport)) paste0(", ", fmt_pace(d$speed), " /km") else NULL
    cadence_unit <- if (w$sport == "cycling") "turns/min" else "steps/min"
    panels <- list()
    heights <- numeric(0)
    for (key in names(traces)) {
      if (sum(!is.na(d[[key]])) < 2) next
      if (key %in% c("cadence", "power") && !any(d[[key]] > 0, na.rm = TRUE)) next
      panels[[length(panels) + 1]] <- trace_panel(
        d, xcol, key, gap_s = gap,
        unit = if (key == "cadence") cadence_unit else traces[[key]]$unit,
        note = if (key == "kmh") pace else NULL)
      heights <- c(heights, traces[[key]]$height)
    }
    validate(need(length(panels) > 0, "This recording holds positions only: see the route below."))
    p <- subplot(panels, nrows = length(panels), shareX = TRUE, titleY = TRUE,
                 heights = heights / sum(heights), margin = 0.015)
    finish(p, hovermode = "x unified", showlegend = FALSE)
  })

  output$wk_csv <- downloadHandler(
    filename = function() paste0("garmin-workout-", format(wk_row()$start_local, "%Y-%m-%d-%H%M", tz = "UTC"), ".csv"),
    content = function(file) {
      utils::write.csv(run_sql(con, "workout_points", list(wk_row()$id), list(step = 1)), file, row.names = FALSE)
    }
  )

  output$wk_route <- renderPlotly({
    w <- wk_row()
    d <- wk_points()
    validate(need(sum(!is.na(d$lat) & !is.na(d$lon)) >= 2, "No positions were recorded for this workout."))
    req(input$wk_colour %in% c("kmh", "hr", "alt_m"))
    s <- traces[[input$wk_colour]]
    finish(route_plot(d, input$wk_colour, s$label, s$unit, s$digits), hovermode = "closest")
  })

  output$wk_zones <- renderPlotly({
    w <- wk_row()
    validate(need(!is.na(w$zone0_s), "The watch did not count heart-rate zones for this workout."))
    finish(zone_plot(w), margin = list(l = 110, r = 70, t = 12, b = 40))
  })

  output$wk_laps <- renderTable({
    w <- wk_row()
    l <- run_sql(con, "workout_laps", list(w$id))
    validate(need(nrow(l) > 0, "No laps in this recording."))
    out <- data.frame("Lap" = as.integer(l$lap), "Starts at" = fmt_dur(l$start_s),
                      "Time" = fmt_dur(l$timer_s), check.names = FALSE)
    add <- function(name, values, present = !all(is.na(values))) if (present) out[[name]] <<- values
    add("Distance (km)", ifelse(is.na(l$distance_m), "-", sprintf("%.2f", l$distance_m / 1000)),
        any(l$distance_m > 0, na.rm = TRUE))
    if (uses_pace(w$sport)) add("Pace (/km)", fmt_pace(l$avg_speed), any(l$avg_speed > 0, na.rm = TRUE))
    else add("Speed (km/h)", ifelse(is.na(l$avg_speed), "-", sprintf("%.1f", l$avg_speed * 3.6)),
             any(l$avg_speed > 0, na.rm = TRUE))
    whole <- function(x) ifelse(is.na(x), "-", sprintf("%.0f", x))
    add("Average heart rate", whole(l$avg_hr), !all(is.na(l$avg_hr)))
    add("Highest heart rate", whole(l$max_hr), !all(is.na(l$max_hr)))
    add("Climbed (m)", whole(l$ascent_m), !all(is.na(l$ascent_m)))
    add("Descended (m)", whole(l$descent_m), !all(is.na(l$descent_m)))
    add(if (w$sport == "cycling") "Cadence (turns/min)" else "Cadence (steps/min)", whole(l$cadence),
        any(l$cadence > 0, na.rm = TRUE))
    add("Power (W)", whole(l$avg_power), any(l$avg_power > 0, na.rm = TRUE))
    out
  }, align = "r")

  # ---- Illness watch ----------------------------------------------------------
  ill_series <- reactive({
    req(input$ill_series %in% c("rhr", "night"))
    input$ill_series
  })

  ill_from <- reactive(range_start(input$ill_range))

  ill_data <- reactive({
    d <- run_sql(con, "signals", list(ill_series(), format(ill_from()), format(last_day)))
    d$date <- as.Date(d$date)
    d
  })

  ill_episode_data <- reactive(run_sql(con, "episodes", list(ill_series(), format(ill_from()))))

  output$ill_tiles <- renderUI({
    d <- ill_data()
    if (nrow(d) == 0) return(NULL)
    last <- d[nrow(d), ]
    lv <- alert_levels[[as.character(last$level)]]
    delta <- if (is.na(last$delta)) "baseline still forming" else
      paste0(if (last$delta >= 0) "+" else "", fmt_num(last$delta), " bpm against baseline")
    recent <- d[d$date > max(d$date) - 30, , drop = FALSE]
    idx <- daily$illness_index[!is.na(daily$illness_index)]
    tiles(
      tile("Latest night",
           span(span(style = paste0("color:", lv$color, ";"), lv$mark), " ", lv$label),
           paste0(format(last$date, "%b %d"), ", ", delta)),
      tile("Flagged nights, last 30", fmt_num(sum(recent$level > 0)),
           paste0(sum(recent$level == 2), " at alert level")),
      tile("Alert episodes in period", fmt_num(nrow(ill_episode_data()))),
      tile("Combined deviation index", if (length(idx) == 0) "-" else fmt_num(idx[length(idx)], 1),
           "2 or more is unusual for you")
    )
  })

  output$ill_plot <- renderPlotly({
    d <- ill_data()
    validate(need(nrow(d) > 0, "No night-time heart rate for this signal in the chosen period."))
    p <- plot_ly()
    p <- add_markers(p, data = d, x = ~date, y = ~value, name = "Nightly value",
                     marker = list(color = "#9c9c9c", size = 4, opacity = 0.6),
                     hovertemplate = "%{x|%b %d, %Y}  <b>%{y:.0f} bpm</b><extra>Nightly</extra>")
    p <- add_lines(p, data = d, x = ~date, y = ~baseline, name = "Baseline (median of recent nights)",
                   connectgaps = FALSE, line = list(color = ink_soft, width = 1.5, dash = "dash"),
                   hovertemplate = "%{x|%b %d, %Y}  <b>%{y:.0f} bpm</b><extra>Baseline</extra>")
    yellow <- d[d$level == 1, , drop = FALSE]
    red <- d[d$level == 2, , drop = FALSE]
    if (nrow(yellow) > 0) {
      p <- add_markers(p, data = yellow, x = ~date, y = ~value,
                       name = "Elevated: 2 nights at +3 bpm",
                       marker = list(color = alert_levels[["1"]]$color, size = 9, symbol = "diamond",
                                     line = list(color = "#ffffff", width = 1.5)),
                       hovertemplate = "%{x|%b %d, %Y}  <b>%{y:.0f} bpm</b><extra>Elevated</extra>")
    }
    if (nrow(red) > 0) {
      p <- add_markers(p, data = red, x = ~date, y = ~value,
                       name = "Alert: 2 nights at +4 bpm",
                       marker = list(color = alert_levels[["2"]]$color, size = 11, symbol = "triangle-up",
                                     line = list(color = "#ffffff", width = 1.5)),
                       hovertemplate = "%{x|%b %d, %Y}  <b>%{y:.0f} bpm</b><extra>Alert</extra>")
    }
    ev <- run_sql(con, "events", list(ill_series()))
    ev$date <- as.Date(ev$date)
    ev <- ev[ev$date >= ill_from(), , drop = FALSE]
    if (nrow(ev) > 0) {
      ev$y <- max(d$value, na.rm = TRUE) + 2
      p <- add_markers(p, data = ev, x = ~date, y = ~y, text = ~label, name = "Illness you logged",
                       marker = list(color = ink, size = 10, symbol = "x"),
                       hovertemplate = "%{x|%b %d, %Y}  <b>%{text}</b><extra>Logged</extra>")
    }
    finish(p, hovermode = "closest",
           xaxis = axis_style(""), yaxis = axis_style("Heart rate (bpm)"),
           legend = list(orientation = "h", x = 0, y = 1.18))
  })

  output$ill_z_plot <- renderPlotly({
    d <- daily[daily$date >= ill_from(), , drop = FALSE]
    validate(need(any(!is.na(d$illness_index)), "Not enough history yet for 28-day baselines."))
    panels <- list(
      z_panel(d, "illness_index", "Combined index", "#257de0", ref = 2),
      z_panel(d, "z_rhr", "Resting heart rate", "#ec4647", ref = 0),
      z_panel(d, "z_resp", "Sleep breathing rate", "#6a4ce2", ref = 0),
      z_panel(d, "z_hrv", "Overnight HRV", "#008a17", ref = 0)
    )
    p <- subplot(panels, nrows = 4, shareX = TRUE, titleY = TRUE, margin = 0.02)
    finish(p, hovermode = "x unified", showlegend = FALSE)
  })

  output$ill_episodes <- renderTable({
    e <- ill_episode_data()
    validate(need(nrow(e) > 0, "No alert episodes in this period."))
    data.frame(
      "First alert night" = show_date(e$start_date),
      "Last alert night" = show_date(e$end_date),
      "Alert nights" = as.integer(e$nights),
      "Peak above baseline (bpm)" = as.integer(e$peak_delta),
      "Near a logged illness" = ifelse(is.na(e$near_logged_illness), "-",
                                       ifelse(e$near_logged_illness, "Yes", "No")),
      check.names = FALSE
    )
  })

  output$ill_events <- renderTable({
    ev <- run_sql(con, "events", list(ill_series()))
    validate(need(nrow(ev) > 0, "Nothing logged yet."))
    data.frame(
      "Logged date" = show_date(ev$date),
      "What" = ev$label,
      "First alert within 7 days" = show_date(ev$first_alert),
      "Lead (days)" = ifelse(is.na(ev$lead_days), "no alert", as.character(ev$lead_days)),
      check.names = FALSE
    )
  })

  # ---- HRV balance -------------------------------------------------------------
  hrv_data <- reactive(daily[daily$date >= range_start(input$hrv_range), , drop = FALSE])

  output$hrv_tiles <- renderUI({
    d <- hrv_data()
    d <- d[!is.na(d$hrv_7), , drop = FALSE]
    if (nrow(d) == 0) return(NULL)
    last <- d[nrow(d), ]
    zone <- if (is.na(last$hrv_zone)) "Baseline still forming" else
      c("Below your normal range", "Within your normal range", "Above your normal range")[last$hrv_zone + 2]
    band <- if (is.na(last$hrv_low)) "-" else
      paste0(fmt_num(last$hrv_low, 1), " to ", fmt_num(last$hrv_high, 1), " ms")
    tiles(
      tile("7-day HRV", fmt_num(last$hrv_7, 1, " ms"), format(last$date, "%b %d")),
      tile("Your normal range", band, "previous 4 weeks"),
      tile("Where you are", zone),
      tile("Day-to-day variation", fmt_num(last$hrv_cv7, 1, "%"), "7-day CV of log HRV")
    )
  })

  output$hrv_plot <- renderPlotly({
    d <- hrv_data()
    validate(need(any(!is.na(d$hrv_7)), "No overnight HRV in this period."))
    clear <- list(color = "rgba(0,0,0,0)", width = 0)
    p <- plot_ly()
    p <- add_lines(p, data = d, x = ~date, y = ~hrv_low, line = clear, connectgaps = FALSE,
                   hoverinfo = "skip", showlegend = FALSE, name = "Range, low")
    p <- add_lines(p, data = d, x = ~date, y = ~hrv_high, line = clear, connectgaps = FALSE,
                   fill = "tonexty", fillcolor = "rgba(0,138,23,0.12)",
                   hoverinfo = "skip", name = "Your normal range")
    pts <- d[!is.na(d$hrv_night), , drop = FALSE]
    p <- add_markers(p, data = pts, x = ~date, y = ~hrv_night, name = "Nightly value",
                     marker = list(color = "#9c9c9c", size = 4, opacity = 0.6),
                     hovertemplate = "%{x|%b %d, %Y}  <b>%{y:.0f} ms</b><extra>Nightly</extra>")
    p <- add_lines(p, data = d, x = ~date, y = ~hrv_7, name = "7-day mean", connectgaps = FALSE,
                   line = list(color = "#008a17", width = 2),
                   hovertemplate = "%{x|%b %d, %Y}  <b>%{y:.1f} ms</b><extra>7-day mean</extra>")
    finish(p, hovermode = "closest",
           xaxis = axis_style(""), yaxis = axis_style("Overnight HRV (ms)"),
           legend = list(orientation = "h", x = 0, y = 1.12))
  })

  # ---- Trends ----------------------------------------------------------------
  trend_col <- reactive({
    req(input$trend_metric %in% names(daily_metrics))
    input$trend_metric
  })

  trend_data <- reactive({
    k <- as.integer(input$trend_window)
    from <- if (input$trend_view == "yoy") first_day else range_start(input$trend_range)
    sparse <- daily_metrics[[trend_col()]]$min_days       # measures that exist on few days
    d <- run_sql(con, "trend", list(format(from), format(last_day)),
                 list(col = trend_col(), k1 = k - 1,
                      minn = if (is.null(sparse)) max(1, k %/% 4) else min(sparse, k)))
    d$date <- as.Date(d$date)
    d
  })

  output$trend_title <- renderText({
    paste0(metric_title(trend_col()), ": daily values and ", input$trend_window, "-day rolling mean")
  })

  output$trend_tiles <- renderUI({
    d <- trend_data()
    m <- daily_metrics[[trend_col()]]
    ok <- d[!is.na(d$smooth), , drop = FALSE]
    if (nrow(ok) == 0) return(NULL)
    now <- ok$smooth[nrow(ok)]
    year_ago <- d$smooth[match(ok$date[nrow(ok)] - 365, d$date)]
    change <- if (length(year_ago) == 0 || is.na(year_ago)) "-" else
      paste0(if (now >= year_ago) "+" else "", fmt_num(now - year_ago, max(1, m$digits)))
    tiles(
      tile(paste0("Latest ", input$trend_window, "-day mean"), fmt_num(now, max(1, m$digits)), m$unit),
      tile("Change from a year earlier", change, m$unit),
      tile("Lowest rolling mean", fmt_num(min(ok$smooth), max(1, m$digits)),
           format(ok$date[which.min(ok$smooth)], "%b %d, %Y")),
      tile("Highest rolling mean", fmt_num(max(ok$smooth), max(1, m$digits)),
           format(ok$date[which.max(ok$smooth)], "%b %d, %Y"))
    )
  })

  output$trend_plot <- renderPlotly({
    d <- trend_data()
    m <- daily_metrics[[trend_col()]]
    validate(need(any(!is.na(d$value)), "No data for this measure in the chosen period."))
    fmt <- paste0("%{y:.", max(1, m$digits), "f}")
    if (input$trend_view == "yoy") {
      d$year <- as.integer(format(d$date, "%Y"))
      d$xday <- as.Date(as.integer(format(d$date, "%j")) - 1, origin = "2000-01-01")
      years <- sort(unique(d$year[!is.na(d$smooth)]))
      validate(need(length(years) > 0, "Not enough data for a rolling mean yet."))
      latest <- max(years)
      p <- plot_ly()
      for (yr in years) {
        hot <- yr == latest
        p <- add_lines(
          p, data = d[d$year == yr, , drop = FALSE], x = ~xday, y = ~smooth,
          name = as.character(yr), connectgaps = FALSE,
          line = list(color = if (hot) "#257de0" else "#c4c4c4", width = if (hot) 2.5 else 1.2),
          hovertemplate = paste0("%{x|%b %d}  <b>", fmt, "</b><extra>", yr, "</extra>")
        )
      }
      return(finish(p, hovermode = "closest",
                    xaxis = axis_style("", tickformat = "%b", dtick = "M1"),
                    yaxis = axis_style(metric_title(trend_col())),
                    legend = list(orientation = "h", x = 0, y = 1.12)))
    }
    pts <- d[!is.na(d$value), , drop = FALSE]
    p <- plot_ly()
    p <- add_markers(p, data = pts, x = ~date, y = ~value, name = "Daily value",
                     marker = list(color = "#9c9c9c", size = 4, opacity = 0.55),
                     hovertemplate = paste0("%{x|%b %d, %Y}  <b>", fmt, "</b><extra>Daily</extra>"))
    p <- add_lines(p, data = d, x = ~date, y = ~smooth, connectgaps = FALSE,
                   name = paste0(input$trend_window, "-day mean"),
                   line = list(color = "#257de0", width = 2),
                   hovertemplate = paste0("%{x|%b %d, %Y}  <b>", fmt, "</b><extra>Rolling mean</extra>"))
    finish(p, hovermode = "closest",
           xaxis = axis_style(""), yaxis = axis_style(metric_title(trend_col())),
           legend = list(orientation = "h", x = 0, y = 1.12))
  })

  output$trend_csv <- downloadHandler(
    filename = function() paste0("garmin-", trend_col(), ".csv"),
    content = function(file) utils::write.csv(trend_data(), file, row.names = FALSE)
  )

  # ---- Rhythms ---------------------------------------------------------------
  rhythm_key <- reactive({
    req(input$rhythm_series %in% names(series))
    input$rhythm_series
  })

  output$rhythm_title <- renderText({
    s <- series[[rhythm_key()]]
    what <- if (rhythm_key() == "steps") "Steps per hour" else paste0(s$label, ", hourly mean")
    paste0(what, ": each column is a day, each row an hour of the day")
  })

  output$rhythm_plot <- renderPlotly({
    from <- range_start(input$rhythm_range)
    d <- run_sql(con, "rhythm", list(rhythm_key(), format(from), format(last_day)))
    validate(need(nrow(d) > 0, "No minute-level data in this period yet."))
    d$date <- as.Date(d$date)
    days <- seq(min(d$date), max(d$date), by = "day")
    z <- matrix(NA_real_, nrow = 24, ncol = length(days))
    z[cbind(d$hour + 1, match(d$date, days))] <- d$value
    s <- series[[rhythm_key()]]
    unit <- if (nzchar(s$unit)) paste0(" ", s$unit) else ""
    p <- plot_ly(
      x = days, y = 0:23, z = z, type = "heatmap",
      colors = grDevices::colorRamp(c("#eaf3fe", "#84b9f3", "#257de0", "#0e3d7e")),
      hovertemplate = paste0("%{x|%a %b %d}, %{y}:00  <b>%{z:.0f}", unit, "</b><extra></extra>"),
      colorbar = list(title = list(text = s$unit), thickness = 12, len = 0.8)
    )
    finish(p,
           xaxis = axis_style("", showgrid = FALSE),
           yaxis = axis_style("Hour of day", autorange = "reversed", dtick = 3, showgrid = FALSE))
  })

  output$sleep_timing_plot <- renderPlotly({
    from <- range_start(input$rhythm_range)
    s <- daily[daily$date >= from & !is.na(daily$bed_h) & !is.na(daily$wake_h), , drop = FALSE]
    validate(need(nrow(s) > 0, "No sleep data in this period."))
    s$label <- paste0(vapply(s$bed_h, fmt_clock, character(1)), " to ",
                      vapply(s$wake_h, fmt_clock, character(1)), ", ",
                      vapply(s$sleep_h, fmt_hm, character(1)), " asleep")
    ticks <- seq(-6, 12, by = 2)
    p <- plot_ly()
    p <- add_segments(p, data = s, x = ~date, xend = ~date, y = ~bed_h, yend = ~wake_h,
                      line = list(color = "#257de0", width = 3), text = ~label, name = "Night",
                      hovertemplate = "%{x|%a %b %d}  <b>%{text}</b><extra></extra>")
    finish(p, showlegend = FALSE, hovermode = "closest",
           xaxis = axis_style(""),
           yaxis = axis_style("Clock time", autorange = "reversed", tickmode = "array", tickvals = ticks,
                              ticktext = sprintf("%02d:00", ticks %% 24)))
  })

  # ---- Relationships ---------------------------------------------------------
  rel_data <- reactive({
    req(input$rel_x %in% names(daily_metrics), input$rel_y %in% names(daily_metrics))
    lag <- as.integer(input$rel_lag)
    d <- daily[daily$date >= range_start(input$rel_range), , drop = FALSE]
    x <- as.numeric(d[[input$rel_x]])
    y <- as.numeric(daily[[input$rel_y]][match(d$date + lag, daily$date)])
    ok <- !is.na(x) & !is.na(y)
    data.frame(date = d$date[ok], x = x[ok], y = y[ok])
  })

  output$rel_title <- renderText({
    when <- c("0" = "the same day", "1" = "the next day", "2" = "two days later")[[input$rel_lag]]
    paste0(daily_metrics[[input$rel_y]]$label, " ", when, ", against ",
           tolower(daily_metrics[[input$rel_x]]$label))
  })

  output$rel_note <- renderText({
    r <- rel_data()
    if (nrow(r) < 10) return("Too few days with both measures to say anything.")
    rho <- suppressWarnings(stats::cor(r$x, r$y, method = "spearman"))
    paste0(nrow(r), " days. Spearman correlation ", formatC(rho, format = "f", digits = 2),
           ". Dashed line: local average (lowess). A pattern across days, not proof of cause.")
  })

  output$rel_plot <- renderPlotly({
    r <- rel_data()
    validate(need(nrow(r) >= 3, "Not enough days with both measures in this period."))
    p <- plot_ly()
    p <- add_markers(p, data = r, x = ~x, y = ~y, text = ~format(date, "%b %d, %Y"), name = "Day",
                     marker = list(color = "#257de0", size = 7, opacity = 0.45,
                                   line = list(color = "#ffffff", width = 1)),
                     hovertemplate = "%{text}<br>%{x:.1f}, <b>%{y:.1f}</b><extra></extra>")
    if (nrow(r) >= 10 && length(unique(r$x)) > 3) {
      lw <- stats::lowess(r$x, r$y)
      p <- add_lines(p, x = lw$x, y = lw$y, name = "Local average", hoverinfo = "skip",
                     line = list(color = ink_soft, width = 1.5, dash = "dash"))
    }
    finish(p, showlegend = FALSE, hovermode = "closest",
           xaxis = axis_style(metric_title(input$rel_x)),
           yaxis = axis_style(metric_title(input$rel_y)))
  })
}

shinyApp(ui, server)
