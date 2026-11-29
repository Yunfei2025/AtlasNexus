# UI Professional Polish Plan

Goal: make the AtlasNexus dashboards look and read like an in-house prop-desk / hedge-fund trading platform. This is a visual change only: no strategy, calculation or artifact changes.

Status: planned 2026-11-29. Implement one step at a time. After each step, check the tab in `python main.py daily-web` before starting the next.

## Baseline (2026-11-29)

| Signal | Count |
|---|---|
| Inline `style={...}` blocks in `web/` | ~1,560 |
| Hard-coded hex colors in Python | 541 (145 distinct) |
| Separate `THEME = {...}` dicts | 7 (beta/data, alpha/data/constants, market/data, market/trend, market/pricer, volatility/dashboard, factors/dashboard) + 2 in `curves/utils/plot.py` |
| Plotly chart template | stock `plotly_dark` (does not match the navy panels) |
| Gain/loss greens and reds in use | 3 greens (`#34d399`, `#27ae60`, `#2ecc71`), 3 reds (`#f87171`, `#e74c3c`, `#d56b6b`) |
| Files with emoji / symbol glyphs in UI | 23 |
| Files using `DataTable` | 18 |

What already exists and stays: `web/assets/colors.css`, `typography.css` and `spacing.css` (navy ramp, IBM Plex Sans/Mono, per-book accents, semantic colors). This plan makes the Python side use those tokens.

## Rules for every step

- Preserve CRLF in files that use it (check `git ls-files --eol <file>`; see memory note). Use the Edit tool, not Python text-mode rewrites.
- Do not `git checkout` uncommitted files. Back them up to the scratchpad first.
- Visual changes only. If a callback's output shape changes, stop and flag it.
- Start with one pilot tab (**Alpha**), get it approved, then roll out tab by tab.

---

## Step 1: Single theme module

**What:** create `web/core/theme.py` as the only Python source of colors and fonts. Its values mirror the CSS tokens in `colors.css` and `typography.css`.

- `THEME` dict with the keys the existing tab dicts use (`bg_main`, `bg_card`, `text_main`, `text_muted`, `border`, `positive`, `negative`, `accent_*`, `chart_template`, ...), so existing `THEME['...']` lookups keep working.
- Helpers: `pnl_color(x)`, `side_color('BUY'|'SELL')`, `book_accent('alpha'|'beta'|'market'|...)`.
- Replace each of the 7 tab-level `THEME` dicts with `from web.core.theme import THEME`. Pass-through re-exports are fine for the first pass.
- Map the gain/loss hex literals to `THEME['positive']` / `THEME['negative']`.

**Files:** new `web/core/theme.py`. Edited: the 7 `THEME` definitions above. `curves/utils/plot.py` is optional (it is also used outside the web app).

**Done when:** `grep -rE "#(34d399|27ae60|2ecc71|f87171|e74c3c)" web` returns nothing, and every tab still renders.

## Step 2: AtlasNexus Plotly template

**What:** register a custom `atlasnexus` template in `theme.py` and set `pio.templates.default = "atlasnexus"`. Set `THEME['chart_template'] = 'atlasnexus'`.

- `paper_bgcolor` = `plot_bgcolor` = panel color (no visible seam)
- gridlines `rgba(255,255,255,0.06)`; zero line slightly stronger; no axis lines
- tick labels IBM Plex Mono 11px, `--text-muted`; titles Plex Sans 13px, left-aligned
- categorical colorway: muted, distinguishable, with positive/negative kept separate from series colors
- hover label: dark navy background, 1px border, mono font; `hovermode='x unified'` on time series
- legend horizontal, above the plot, no frame
- tight margins (`l=48, r=16, t=32, b=32`)
- modebar hidden by default (`config={'displayModeBar': False}`), or shown only on hover

**Done when:** every chart on the Alpha tab uses the template with no per-figure color overrides, and the charts match the surrounding panels.

## Step 3: Shared blotter-style table helper

**What:** a `web/core/tables.py` with `blotter_table(id, columns, data, **overrides)` (or `table_style()` returning the style kwargs) used by all 18 `DataTable` files.

- numbers right-aligned in Plex Mono with `font-variant-numeric: tabular-nums`; text left-aligned in Plex Sans
- row height ~24px, 12–13px font, no zebra striping, hover row highlight
- sticky header: uppercase 11px label, `--ls-label` tracking, bottom border only
- 1px horizontal row separators, no vertical grid
- conditional P&L coloring on text (not cell background) via `style_data_conditional` helpers
- optional in-cell bars for P&L / DV01 / weight columns (use `--positive-bar` / `--negative-bar`)
- column formatter helpers: `fmt_bp(1)`, `fmt_px(3)`, `fmt_pct(1)`, `fmt_ratio(2)`, `fmt_money()`

**Done when:** Alpha tab tables use the helper, column decimals are consistent, and numbers line up vertically.

## Step 4: Compact header (keep the tab structure)

The navigation structure stays as it is: the 6 main tabs (Market Monitor, Beta Portfolio, Alpha Portfolio, Futures Desk, Portfolio Summary, Execution Center) and every subtab keep their names, order and `value`s. This step only restyles them.

The header already has AS OF and STATUS chips, a clock, a Wind pill and the Manual link (`build_header`, `_tick`, `_header_status` in `web/apps/atlasnexus_daily.py`). Keep all of them and:

- shrink the header to one ~40px row: small uppercase "AtlasNexus" on the left, status items inline on the right (no boxed chips)
- add a futures bar-cache freshness dot and a session label (PRE-OPEN / DAY / LUNCH / NIGHT / CLOSED)
- main tabs: flat text with an accent underline, instead of gradient boxes
- subtabs: unchanged behavior, slightly shorter row
- replace `✓` / `▶` in the status values with dots and badges

**Done when:** the header and both tab rows fit in about 110px, and you can still tell at a glance whether the data on screen is current.

## Step 5: Replace emoji with icons and status badges

**What:** remove emoji from the 23 files.

- Status → small pill badges: `LIVE`, `STALE`, `APPROVED`, `PENDING`, `ERROR`, `WARN` (CSS classes in `design.css`)
- Action icons → inline SVG from Lucide or Tabler (vendored into `web/assets/icons/`, no CDN dependency), or plain text buttons
- Keep `▶ / ■` only if they render consistently on Windows; otherwise use SVG

**Done when:** `grep` for emoji in `web/` returns nothing user-facing.

## Step 6: Layout density and panels

- enforce the 4/8px spacing scale from `spacing.css`
- panels: 1px `--border-default` border, 2–4px radius, no heavy shadows or gradients
- section titles: uppercase eyebrow style (`--fs-label`) instead of large H1/H2
- KPI tile row at the top of each tab: label, mono value, change, optional sparkline
- consistent control height (28px) for dropdowns, inputs and buttons
- move remaining inline styles into CSS classes as each tab is touched

## Step 7: Color discipline

- the interface stays mostly greyscale/navy; color only for meaning (P&L sign, alerts, BUY/SELL)
- the per-book accent appears only on the active tab underline, primary button and small highlights
- audit and remove decorative colors left over after Step 1

## Step 8: Finishing details

- number formatting: thin-space thousands separator, explicit sign (`+12.3`), true minus `−`
- units in column headers (`DV01 (¥k)`, `Carry (bp)`), not repeated in cells
- standard loading state: thin top progress bar instead of mixed spinners
- standard empty state: one muted line explaining why (e.g. "No signals — score gate not met")
- optional keyboard shortcuts for tab switching

---

## Rollout order (per step, after Alpha pilot)

1. Alpha
2. Risk / Books
3. Futures Desk
4. Beta
5. Market, Fixed Income, Volatility
6. Intraday app (`atlasnexus_intraday.py`)

## Progress

| Step | Status | Date | Notes |
|---|---|---|---|
| 1 Theme module | done | 2026-11-29 | In `web/tabs/ui/styles.py` (not `web/core/theme.py`: importing `web.core` loads pickles). `book_theme()`, `POS`/`NEG`, `pnl_color`, `side_color`. 6 tab THEMEs replaced; `factors/dashboard.py` left (standalone app). Gain/loss literals replaced in 19 files; chart series colors (vol IV lines, futures overlay, trend legend), the Credit category color and the 5-step z-score scale in `web/core/graphs.py` left for Steps 2/7 |
| 2 Plotly template | done | 2026-11-29 | `atlasnexus` template (plotly_dark trace defaults + atlas layout) registered as default in `web/tabs/ui/styles.py`; 5 `'plotly_dark'` overrides and the THEME `chart_template` now point to it. Solid chart backgrounds → transparent (61 sites, 17 files); old grid colors → `GRID`/`ZERO_LINE`; z-score bar scale (`web/core/graphs.py`) → POS/NEG tints; EOD-pickled Trend figures restyled at display via `restyle_figure()`. NOT changed (content/behavior): per-figure legend positions, margins, hovermode, titles, trace colors. Known pre-existing: Trend "FUNDING RATES"/"CURVE FACTORS" labels sit inside the row above (y=0.685/0.355 vs row domains 0.6–1.0/0.3–0.5), awaiting user OK |
| 3 Table style | done | 2026-11-29 | User-approved formats applied: Market Data Close/Quote 4 dp, Chg/CR 2 dp (DataTable `Format`, values unchanged); Alpha scored table z-score 2 dp, weight shown as % (display format only, download keeps the fraction); Risk position charts get x-axis headroom so value labels don't collide/clip. | Done globally instead of a Python helper per table: `design.css` DataTable + `.app__container` table blocks rewritten (horizontal rules only, sans uppercase headers, mono tabular figures, label columns left). Removed `color: … !important` on cells, which had been hiding every inline green/red cell color since before this work. New `web/assets/an_table_align.js` right-aligns columns that are ≥80% numeric (tenors like 10Y stay labels). Also fixed Trend group labels (plot.py y=0.5/0.2 + display-time `_place_group_labels` for pickled figures). Decimal/format changes listed for user approval, not applied |
| 4 Compact header | done | 2026-11-29 | One-row header: small caps title; inline AS OF, "EOD completed HH:MM" (local time from UTC `generated_at`), session label (computed in Asia/Shanghai time: PRE-OPEN/DAY/LUNCH/NIGHT/CLOSED, holidays not known), local clock, Wind, new "Bars MM-DD" cache freshness (ok if ≥ previous CN workday), Manual. Glyphs ✓/▶ removed. Main tabs flat with book-accent underline; subtabs shorter. Phone layout (stacked tabs, from mobile.css) not changed |
| 5 Emoji → icons | done | 2026-11-29 | 18 Lucide line icons as CSS masks in `web/assets/icons.css`; helpers `icon()` / `status()` in `web/tabs/ui/components.py` (imported as `ui_icon` / `ui_status`, because some callbacks have a local named `status`). 42 button labels → icon + same text; 66 status messages → colored check / cross / triangle / info icon + same text; alpha close reminders → STOP / TARGET / TIME badges; alerts button JS returns icon + text. User kept: country flags + credit building icons (Beta Candidates), 🛡/💱 section icons, console log emoji, PDF report heading. Kept as typography: arrows, ▲▼, ★, legend glyphs, ■ FLAT, ✔ table marks, "Click ▶ Run…" prose. Exception/figure-title strings and jobs.py service text: glyph stripped, no component |
| 6 Layout density | done | 2026-11-29 | Radius 5/6/8px → 4px (74 inline + `--radius-sm` 3px / `--radius-md` 4px); `.an-card` top accent bar removed; 18 card titles → one uppercase 11px style (Futures Orders header: title only, so clock/button stay normal case); all subtab H1s 18px/600 via `.app__content h1`; dcc.Input double border fixed (inner `<input>` no border/padding) and inputs 34px = dropdown height (plan said 28px; 34 avoids restyling dropdown internals). Also fixed Summary › Books frontier marker labels (staggered rows). NOT done: a global spacing rewrite. Fix: `.dash-input-container` display must not be `!important` (it showed 14 hidden legacy inputs) |
| 6b KPI tiles | done | 2026-11-29 | User decision: tiles on backtest RESULTS only, not at the top of Portfolio subtabs (workflow screens). `kpi_row()` in components.py + restyled `.an-kpi-*` (one ruled strip, mono values, optional sub-line/badge). Applied: Alpha individual backtest (7 stats, Sharpe first), Alpha portfolio backtest (8 boxes → one row), Beta portfolio backtest (already used the classes), and the Alpha › Portfolio post-run summary (same numbers as tiles; DV01 shortfall = "13% SHORT" badge on the DV01 tile). Not tiles: Beta individual factors and Futures Research (multi-row comparison tables) |
| 7 Color discipline | done | 2026-11-29 | All CSS for buttons (design.css "Button colors"): plain buttons neutral outline; 21 primary run actions (listed by id) filled with `--book-accent`; destructive (Clear Basket, Delete All, Halt now, Remove, Force approve via `an-btn-danger`) red outline; state-carrying buttons exempt (book toggles, column pills, sort headers, × deletes, data viewer). Keep `#id` out of the exemption list (specificity). Mode toggles: selected = navy-500 + accent text. Values: Books Sharpe numbers white; Risk tiles Long POS / Short NEG / Net by sign / DV01 plain; Alpha Portfolio capital/DV01/leverage tiles and score column no longer amber. Kept: P&L/BUY/SELL, warnings, chart series, regime tags, Suggested Splits colors (match frontier lines) |
| 4 (follow-up) Tab row lines | done | 2026-11-29 | Old rules targeted `div[role="tablist"]`, which Dash 4 doesn't render, so no lines showed. Now `.tab-container.an-tabs` (line above + below, square ends) and `.tab-container:has(> .tab.an-subtab)` (line below); selected underline overlaps the row line (`margin-bottom: -1px`) |
| Cover page | done | 2026-11-29 | Ticker: hard-coded UST/CSI/DXY/Gold/WTI/VIX quotes with random-walk sparklines replaced by real EOD CN rates (FR007, SHIBOR 3M, CGB 1Y/10Y/30Y, IRS 5Y) from `trend-fig.obj` via `/cover-status.json` (`web/services/cover_status.py`): last value, 1-day bp change, static 60-day sparkline, neutral color. As-of line now live ("Data as of … · EOD completed HH:MM", was hard-coded June 17). Fonts → IBM Plex Sans/Mono; colors mapped to app palette; tagline "Systematic fixed income & multi-asset trading". Layout/animation unchanged by request; useful "morning status" cover deferred |
| 8 Finishing details | done | 2026-11-29 | Loading: all 26 `dcc.Loading` → `ui_loading()` (components.`loading`): 2px accent bar (`.an-loadbar`), content stays visible at 55% opacity, `delay_show=300`. Alpha Backtest "Please select…" prompt amber → muted. Numbers (user chose despite paste risk): `web/assets/an_numbers.js` shows a true minus before numbers and U+00A0 thousands groups on screen only (thin space U+2009 was invisible in Plex Sans); a copy handler turns them back into "-" and "," so pastes into the trading app/Excel still parse. Dates, instrument IDs (CGB-10s30s), MA(5,20), inputs, logs, SVG untouched. Skipped by agreement: units-in-headers rewrite, keyboard shortcuts |
