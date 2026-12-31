# Trail Coach — design system

Trail Coach is a self-hosted AI coach for trail and ultra runners. It takes the planning load off: what to run next, whether last night's recovery changes that, and how the week is going. The look is **Topographic**: a deep mountain-green ground with contour lines, chunky rounded tiles, heavy numbers, and one hot orange card for what's next. It should feel like a trail map, not a spreadsheet.

Chosen on 2026-12-26 from three mockups of the Today tab (Instrument, Alpine editorial, Topographic). It replaces v1, which only tidied the app's old dark/orange look.

## Principles

1. **Say it first, then show it.** Every screen opens with a one-line verdict in `headline` ("Good to go.") and a sentence in `lead` under it. The numbers support the sentence.
2. **Light means look here.** A metric that is normal sits on a dark `tile`. One that needs attention (watch or off) turns into a light `tile-light`. The eye goes to what's unusual without reading.
3. **One orange thing.** `accent` fills exactly one card per screen: the next session (or the primary button where there is no session). Nothing else is orange.
4. **Status is a word plus a colour.** NORMAL, GOOD, WATCH, OFF, DONE, always as a word in `label` style. Colour alone never carries meaning.
5. **Chunky and round.** Big radii (`radius-tile`, `radius-card`), no hairline tables (the Week planned-vs-actual table uses spacing and row tiles, not lines), no drop shadows, no gradients. Separation comes from tile colour, not borders. The floating tab bar is the one exception: it is frosted glass with a border, so content shows through as colour and shape, never as letters, and the bar never reads as part of the content.
6. **One language per screen.** UI in English; coach-written text follows the Content language setting and renders with `dir="auto"`.
7. **Graphs stay.** Every trend graph the app has keeps its place, restyled to these tokens: a 2px line, a faint normal band, the last point solid, tap for date and value.
8. **Thumb-sized.** Every tap target is at least `touch-min`.
9. **A redesign loses nothing.** Every column, link and control a reworked screen had stays on the same view, or the PR lists it under "Moved or dropped".

## Colour

| Role | Token | Use |
| --- | --- | --- |
| Ground | `ground`, `contour` | Page background; contour lines behind the header only |
| Normal tile | `tile`, `tile-line` | Metrics in range, done sessions, the desktop rail |
| Tab bar | `tabbar-bg`, `tile-line` | The floating bar on a phone: 78% tint over a background blur, 1px border (opaque where blur is unsupported) |
| Attention tile | `tile-light` | A metric out of range |
| Text on dark | `ink`, `ink-muted`, `ink-soft` | Numbers and titles, body, labels and units |
| Text on light | `ink-dark`, `ink-dark-muted` | Numbers, captions |
| Next / primary | `accent`, `on-accent`, `accent-line` | The hero session card, primary button |
| Status on dark | `status-normal`, `status-better`, `status-watch`, `status-off` | Labels on ground and tile |
| Status on light | `status-better-on-light`, `status-watch-on-light`, `status-off-on-light` | Labels on tile-light |

All text pairs pass 4.5:1. `accent` is a fill only: as text on `tile` it is 4.3:1 and fails.

## Type

Archivo (Google Fonts), one family.

- `headline` 52/50, 900, tracking −0.03em: the screen's verdict.
- `metric` 40/44, 900, tabular figures: a tile's value. Units in `body` weight 500, `ink-soft`.
- `card-title` 26/28, 900: the session name on the hero card.
- `lead` 15/21: the sentence under the headline.
- `body` 14/20, 500: facts rows, list items.
- `caption` 12/16: ranges, notes.
- `label` 11/14, 700, uppercase, +0.08em: status words, tile names, dates.

Durations as `h:mm` ("9:32"), distances without decimals unless under 10.

## Layout (phone)

- Header: `space-7` top, `space-6` sides; date and goal in `label`, then headline and lead. Contour lines sit behind it.
- Content: `space-4` side margins; tiles two per row, `space-2` apart; blocks `space-3` apart.
- Floating tab bar: `tabbar-h`, `radius-pill`, frosted glass (`tabbar-bg` at 78%, `blur(24px) saturate(1.6)`) with a 1px `tile-line` border, `space-4` from the sides and the bottom safe area.
- Under the bar, a fixed fade from transparent to `ground` over the gap below it (`space-4` plus the safe area), above the content and click-through.
- Without `backdrop-filter`, the bar is filled with opaque `tabbar-bg` and the fade is 96px (plus the safe area).
- Scrolling content ends with `tabbar-h` + `space-4` + safe area + 24px of padding, so the last card clears the bar.
- Desktop: content max 960px; tiles four per row; the tab bar becomes a left rail.

## Navigation

Five items: Today, Chat, Week, Plan, More (Race, Profile, Course, Trails, Progress, Settings, Admin). The selected item is an `ink` pill with `ink-dark` text; the others are `ink-soft`.

## Texture

The contour pattern: 6–8 smooth parallel curves, `contour` 1.2px, behind the header only, never under tiles or text blocks. The hero card carries one thin elevation line in `accent-line`, bottom right. That is all the decoration there is.

## Unslop rules

Things that make a UI look AI-generated, and what to do instead. QA blocks a PR that breaks one.

1. **No coloured left borders.** No coloured stripe on a card's edge as an accent or status marker. Status is a word plus a colour (Principle 4) or a light tile (Principle 2).
2. **Delete extra text.** No explanations, sub-labels or helper sentences the user does not need to act. If a screen reads like a paragraph, cut it.
3. **Never nest modals.** No modal opened from a modal or sheet.
4. **Plain copy.** No slogans, cute headings or invented phrasing. A button says exactly what it does ("Save", "Translate plan notes"), nothing more.
5. **Critique, then delete more.** Before posting screenshots, look at each screen and remove one more element that is not needed. Say in the PR what you removed, or why nothing could go.
6. **Badges are for exceptions.** A badge or pill only for something unusual the user must notice (WATCH, OFF, Missed). Never for a normal state or metadata.
7. **No layout shift.** Reserve space for loading, hover, selected and error states, so nothing jumps when data arrives or a row is tapped.
8. **Whole row is the target.** A tappable row is tappable across its full width, with a visible cue (chevron or similar) that does not depend on hover.
9. **Copy real apps, not templates.** When unsure, follow how a well-designed real app handles the pattern (Strava, Garmin Connect, Apple Fitness), not a generic dashboard look.
10. **One skeleton.** One loading skeleton shaped like the final layout. No chained skeletons, and no empty state flashing while data is still loading.
11. **Say before you act.** A button that costs a model call or replaces what's on screen says so before it acts: a short hint line under it (never hover only), and an inline confirmation when it replaces something.

## Voice

Short and plain, second person, a verdict first: "Good to go.", "Take it easy.", "Rest day." Then one sentence of why. No exclamation marks, no emoji.

## Components

- **TodayHeader**: date, goal, verdict headline and lead over the contour texture.
- **MetricCard**: a recovery metric as a tile, dark when normal, light when it needs attention.
- **SessionCard**: the hero (next session, orange) and the row (done or later sessions, dark).
- **SectionHeader**: a `label` line above a group, used sparingly; tiles mostly need none.
- **TabBar**: the floating five-item pill.
- **Button**: primary (accent) and secondary (tile).

## Not synced

Previews are static HTML written for this system; trail-coach has no component library. Mockup canvas: "Trail Coach: 3 design directions", artboard C.
