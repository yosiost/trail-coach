# Trail Coach — what must never break

Every PR is checked against this list, not only against its own issue. QA marks each relevant item pass / fail / not checked, with evidence. A fail blocks the PR.
When Yosi finds a bug, the PR that fixes it adds a line here, so it can't come back. `[auto]` means a test covers it; the rest are checked by hand (screenshots, a real run).

## Everywhere
- **C1** No horizontal overflow and nothing overlapping at 320px, 390px and 1280px, on every tab.
- **C2** No JavaScript errors in the console on any tab.
- **C3** Every trend graph that existed stays, styled by `docs/DESIGN.md`.
- **C4** `docs/DESIGN.md` holds: one orange thing per screen, status as word plus colour, no coloured left borders, the Unslop rules.
- **C5** UI text in English; coach-written text follows the Content language setting and renders with `dir="auto"` (Hebrew tables open at their first column).
- **C6** Form fields stay inside their grid column, date and number fields included (iOS Safari, #65).
- **C7** When the server can't be reached, a screen says so and offers retry. It never shows an empty form with example values as if it were data.

## Today
- **C8** Loads with real data: verdict, recovery metrics with their graphs, today's and tomorrow's sessions, this week's totals.
- **C9** "Today" is the athlete's local date (timezone setting), not the server's (#33).

## Week
- **C10** Default view is the table: Day, Session, Planned, Actual, HR, with planned and actual visibly different.
- **C11** Every actual activity with an id links to Garmin, in the table and in Detail (#62).
- **C12** Missed sessions say "Missed"; extra activities say "Extra" and their sport; long sport names wrap inside their column.
- **C13** Detail view adds information (notes, each activity); the week controls fit one row.

## Plan
- **C14** The current week and today are highlighted; filtering and clearing the filter restores which weeks were open.

## Chat
- **C15** Replies stream; Markdown renders; Send is the only orange element.

## Race and course
- **C16** Every checkpoint cutoff shows on the course chart and in the race table (Lakeside, #59).
- **C17** Plan dates are computed by the app, never by the model.

## Settings and data
- **C18** Saving a race, timezone, language or persona persists after a reload.
- **C19** With auth enabled, every `/api/*` route requires a signed-in user.
- **C20** All tests pass; the count matches what the PR claims.
