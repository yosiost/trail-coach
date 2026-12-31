# Trail Coach — what must never break

Every PR is checked against this list, not only against its own issue. QA marks each relevant item pass / fail / not checked, with evidence. A fail blocks the PR.
When Yosi finds a bug, the PR that fixes it adds a line here, so it can't come back. `[auto]` means a test covers it; the rest are checked by hand (screenshots, a real run).

## Everywhere
- **C1** No horizontal overflow and nothing overlapping at 320px, 390px and 1280px, on every tab. `[auto]` horizontal overflow only, on demo data: `tests/browser/test_ui.py::test_c1_no_horizontal_overflow`. Overlapping is checked by hand.
- **C2** No JavaScript errors in the console on any tab. `[auto]` `tests/browser/test_ui.py::test_c2_no_console_errors`
- **C3** Every trend graph that existed stays, styled by `docs/DESIGN.md`.
- **C4** `docs/DESIGN.md` holds: one orange thing per screen, status as word plus colour, no coloured left borders, the Unslop rules.
- **C5** UI text in English; coach-written text follows the Content language setting and renders with `dir="auto"` (Hebrew tables open at their first column).
- **C6** Form fields stay inside their grid column, date and number fields included (iOS Safari, #65).
- **C7** When the server can't be reached, a screen says so and offers retry. It never shows an empty form with example values as if it were data. `[auto]` for Today, Week, Plan and Chat history: `tests/browser/test_loading.py::test_c7_*`; other screens by hand.

- **C21** Opening the app shows content or a skeleton within a moment, never an empty screen or a bare 'Loading...'. `[auto]` `tests/browser/test_loading.py`

## Today
- **C8** Loads with real data: verdict, recovery metrics with their graphs, today's and tomorrow's sessions, this week's totals.
- **C9** "Today" is the athlete's local date (timezone setting), not the server's (#33). `[auto]` `tests/test_checks.py::test_c9_today_is_the_athletes_local_date`

- **C22** The Today headline follows the multi-night trend; a single bad night only adds a note. `[auto]` `tests/test_today.py::test_one_bad_night_on_a_normal_trend_is_only_a_note`, `::test_trend_off_wins_over_a_normal_night`, `::test_one_extreme_night_does_not_move_the_trend`, `::test_three_moderately_bad_nights_change_the_headline`

- **C23** Recovery tiles never label a value outside its shown band when it is inside it; the words say good or bad, not above or below. `[auto]` `tests/test_today.py::test_band_edge_as_shown_is_normal`, `::test_outside_the_shown_band_says_good_or_bad`
- **C24** A check-in is made only for key sessions and once a week, stored, and never regenerated on open. `[auto]` `tests/test_checkins.py::test_c24_*`
- **C25** Check-in model calls are capped (2/day, 6/week) in the database; no automatic retry loop. `[auto]` `tests/test_checkins.py::test_c25_*`
- **C26** The line under "Good to go." never says nothing is worse than normal while a tile shows Watch or Off (#81). `[auto]` `tests/test_today.py::test_line_under_good_to_go`

- **C28** A failed Garmin or Strava fetch never turns a done session into not done; the last saved activities are shown with their time. A session with no saved activity is unknown, never missed. `[auto]` `tests/test_activity_log.py`
- **C29** The weekly brief is made on the athlete's first day of the week; a later one covers only the rest of the week. Rewrite on the brief rewrites the brief. The model is told today's date and the date of each coach note (#90). `[auto]` `tests/test_checkins.py::test_c29_*`

## Week
- **C10** Default view is the table: Day, Session, Planned, Actual, HR, with planned and actual visibly different. `[auto]` `tests/browser/test_ui.py::test_c10_week_table_columns`
- **C11** Every actual activity with an id links to Garmin, in the table and in Detail (#62). `[auto]` `tests/browser/test_ui.py::test_c11_every_activity_links_to_garmin`
- **C12** Missed sessions say "Missed"; extra activities say "Extra" and their sport; long sport names wrap inside their column. `[auto]` `tests/browser/test_ui.py::test_c12_missed_and_extra_labels`
- **C13** Detail view adds information (notes, each activity); the week controls fit one row.

## Plan
- **C14** The current week and today are highlighted; filtering and clearing the filter restores which weeks were open. `[auto]` `tests/browser/test_ui.py::test_c14_current_week_and_today_highlighted` (marked by label; the styling is checked by hand)

## Chat
- **C15** Replies stream; Markdown renders; Send is the only orange element.
- **C27** "Talk to the coach" on a check-in opens the same chat each time, and the check-in is at most 4 sentences plus one question. `[auto]` `tests/test_checkins.py::test_talk_to_the_coach_opens_the_same_chat`, `::test_the_stored_check_in_is_the_trimmed_reply`

## Race and course
- **C16** Every checkpoint cutoff shows on the course chart and in the race table (Lakeside, #59). `[auto]` `tests/browser/test_ui.py::test_c16_every_cutoff_on_course_chart`, `::test_c16_every_cutoff_in_race_table`
- **C17** Plan dates are computed by the app, never by the model.

## Settings and data
- **C18** Saving a race, timezone, language or persona persists after a reload.
- **C19** With auth enabled, every `/api/*` route requires a signed-in user. `[auto]` `tests/test_checks.py::test_c19_api_route_requires_login` (except `/api/strava/webhook`, which Strava calls without a login)
- **C20** All tests pass; the count matches what the PR claims.
