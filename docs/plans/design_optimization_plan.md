# AtlasNexus Design Optimization Plan

**Date:** 2026-12-06  
**Goal:** Refine the visual style, typography, and layout density of AtlasNexus (cover page and console tabs) to look and operate like an institutional in-house hedge fund trading and research platform, while keeping existing tab structures and workflows intact.

> **Relationship to existing plan:** Builds on [`docs/plans/ui_professional_polish.md`](../plans/ui_professional_polish.md). At this stage, structural tab-layout rewrites (e.g., reorganizing Alpha Candidates) are intentionally deferred in favor of low-risk visual, typographic, and cover-page improvements.

---

## 1. Completed Modifications

### 1.1 Global CSS, Typography & Sticky Header (`web/assets/design.css`)
- **Unified typeface:** Updated `--font-sans` and `--type-*` role tokens from `"Open Sans"` to `"IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif` so the cover, Dash UI, and Plotly charts share one cohesive font family alongside `"IBM Plex Mono"` for numeric data.
- **Sticky command bar:** Made `.app__header` sticky (`position: sticky; top: 0; z-index: 1000; backdrop-filter: blur(12px)`) with a `1px` bottom border (`var(--an-border2)`), keeping the title, status pills, live clock, and manual link pinned during scroll.
- **Tighter desk density & surface elevation:**
  - Reduced `--panel-pad` from `22px` to `16px`.
  - Tightened `DataTable` header/cell padding (`6px 8px` / `4px 8px`).
  - Added subtle border contrast (`rgba(42, 81, 127, 0.55)`) and top-edge highlight (`inset 0 1px 0 rgba(255, 255, 255, 0.03)`) on `.an-card`.

### 1.2 Plotly Chart Template (`web/tabs/ui/styles.py`)
- **Crosshair spike lines:** Enabled `showspikes: True`, `spikemode: "across"`, `spikesnap: "cursor"`, `spikethickness: 1`, `spikecolor: "rgba(164,182,210,0.35)"`, and `spikedash: "dot"` in `_AXIS` for the default `atlasnexus` template.
- **Compact margins:** Reduced `PLOTLY_LAYOUT_DEFAULTS["margin"]` to `{"t": 28, "b": 32, "l": 46, "r": 14}`.

### 1.3 Cover Page Visual Polish (`web/assets/cover.html`)
- **Calmer background layers:** Reduced opacity on `#curves` (`0.55` → `0.35`), `.grid` (`0.45` → `0.30`), and `#globe` (`0.88` → `0.82`) for cleaner foreground legibility.
- **Sharper institutional styling:** Tightened `.ac` card radius (`8px` → `4px`) with subtle top-edge highlight, updated `.cta` to high-contrast cyan (`#45b6e6` on `#060d1c`, `3px` radius), and added `font-variant-numeric: tabular-nums` to `.tick-info`.

### 1.4 Cover Bottom Ticker Update (`web/services/cover_status.py`, `web/assets/cover.html`)
- Replaced the previous ticker series with the six requested CN rates / spreads:
  1. **CGB 10Y** (`trend-fig.obj` → `中债国债到期收益率:10年`, `%`, 4dp)
  2. **CDBCGB-10Y** (`Tenor-spds.pkl` → `TenorSpread.Spread["CDBCGB-10y"]`, `bp`, 2dp)
  3. **CGB-10s30s** (`trend-fig.obj` → `中债国债到期收益率:30年-10年`, `bp`, 2dp)
  4. **FR001** (`trend-fig.obj` → `FR001.IR`, `%`, 4dp)
  5. **FR007** (`trend-fig.obj` → `FR007.IR`, `%`, 4dp)
  6. **FR007 5Y** (`trend-fig.obj` → `FR007S5Y.IR`, `%`, 4dp)
- Updated `cover.html` ticker rendering to format `unit === 'bp'` as `<val>bp` (2dp) and yield/rate series as `<val>%` (4dp).

### 1.5 Bordered Pill Subtabs & Market Monitor Polish (`web/assets/design.css`, `web/tabs/market/`, `web/tabs/fixed_income/curves.py`, `surface/layout.py`)
- Styled `.tab.an-subtab--selected` as bordered pills (`var(--an-navy-600)` fill + `1px solid var(--book-accent)` border).
- Standardized `Data`, `Trend`, `Pricer`, `Curves`, and `Surface` outer padding (`10px 0 16px`), `4px` panel corner radius, `12px` grid gaps, responsive chart heights (`clamp(...)`), and `.an-card` toolbar framing in `Pricer`.

### 1.6 Portfolio Summary → Books & Backtest (`web/tabs/risk/layout.py`, `web/tabs/risk/books/controls.py`, `combination_callbacks.py`, `web/apps/atlasnexus_daily.py`)
- Promoted `Portfolio Combination` from a nested pill inside `Books` to a dedicated **Backtest** subtab under **Portfolio Summary** (`Books` | `Backtest` | `Risk` | `Tickets`).
- Added a **top 4-metric Book Summary Strip** (`Beta Capital`, `Alpha Margin`, `Active Positions`, `Book MtM P&L`) above the Allocation Snapshot blotter, and merged `Col: Volume` into the single unified toolbar (`Beta | Alpha`, `Refresh`, `Delete All`).
- Updated `Backtest` (`Portfolio Combination`) to a responsive metric-card grid, full-width equity curve, and an aligned 2-column split (`Diversification Frontier` | `120D Rolling Correlation`).

### 1.7 Execution Center (`web/apps/atlasnexus_daily.py`, `web/assets/imports.css`)
- Narrowed the left operations rail (`330px`), tightened panel/log-viewer spacing (`360px` log height), added a structured EOD pipeline step matrix (`curves`, `factors`, `pairs`, `futures`, `multiasset`, `derivatives`), and moved Data Viewer controls into a single unified **Data Viewer** panel on the right.

---

## 2. Planned / Deferred Optimizations

### 2.1 Market Monitor → Data (`web/tabs/market/data.py`) — *Finished 2026-12-06*
- **Top 4-Metric Snapshot Strip (`mkt-data-kpi-strip`):** Display `FR007`, `FR007 5Y`, `10Y OTR CGB`, and `T / TL Front` above the 2-column grid from already-loaded frames.
- **Flush Blotter Cards:** Remove inner `padding: 12px 14px` wrapper around tables inside `.an-card` so tables sit flush under `.an-card-hdr` (`padding: 8px 12px`).
- **Preserve In-Cell Proportional Bars:** Keep existing `_bar_styles_zscore` proportional cell bars on `Chg (bp)`, `CR (3m, bp)`, and `Zscore` columns across all tables.
- **IRS Shift Reset:** Add a compact `Reset` button next to `R7D shift (bp)` and `S3M shift (bp)` in the `IRS FORWARD RATES` header.

### 2.2 Alpha Portfolio → Portfolio (`web/tabs/alpha/layouts.py`) — *Finished 2026-12-13*
- **Keep `Candidates` unchanged:** Preserve the current `Alpha Portfolio → Candidates` layout and cards as-is.
- **Portfolio (`build_portfolio_layout`):**
  - Keep the 2-card structure (`Curated Basket & Saved Positions` + `Portfolio Allocation Results`) while tightening toolbar spacing and moving `Refresh Saved` / `Recalculate Corr` into the Card 1 header.
  - Add a slim **4-metric Result Strip** (`Total Margin`, `Utilization %`, `Net DV01`, `Est. Carry`) between the capital/margin configuration bar and the final allocation blotter.

### 2.3 Alpha Portfolio → Backtest (`web/tabs/alpha/layouts.py`) — *Finished 2026-12-06*
- **Compact Single-Row Mode Header:** Replace the tall `H1` + 2-line intro above `backtest-mode-tabs` with a single compact row (`Individual Spread | Portfolio` pill toggle on left, active spread/source summary on right).
- **Sticky Left Control Rail + 2-Column Secondary Actions:** Keep the left rail sticky (`top: 96px`) and pair secondary buttons (`Save Result | Export CSV`) into 2-column rows below the primary `Run Backtest` CTA.
- **Framed Chart Cards:** Wrap equity curve and Z-score/drawdown charts in titled `.an-card` panels below the KPI strip.
- *Implementation note:* the Individual panel has no export action, so only `Save Parameters` stays full-width there; the Portfolio rail pairs `Save Result | Download Data`. `bt-mode-summary` (callback in `backtest_tab.py`) fills the right side of the header row; `chart_card()` lives in `web/tabs/alpha/backtest/display.py`.

### 2.4 Beta Portfolio → Backtest (`web/tabs/beta/layouts/backtest.py`) — *Finished 2026-12-06*
- **Compact Single-Row Mode Header:** Replace the tall `H1` + 2-line intro above `beta-backtest-inner-tabs` with a single compact row (`Individual Factors | Portfolio` pill toggle + active strategy summary).
- **Sticky Left Rail + 2-Column Secondary Actions:** Pair `Save Result | Download Data` and `Gen Report | DL Report` below `Run Historical Analysis`.
- **Framed Chart Cards:** Wrap `historical-allocation-chart`, `pnl-attribution-chart`, and `asset-changes-container` in titled `.an-card` panels with `10px–12px` gaps.

### 2.5 Alpha Portfolio → Spread (`web/tabs/fixed_income/spreads/_layout.py`) — *Finished 2026-12-13*
- **Remove Redundant Header Block:** Drop the top `H1` + subtitle block so the `Controls` sidebar and `Daily Spread Statistics` / `Spread Time Series` start immediately at the top.
- **Sticky Controls Rail & Framed Cards:** Make the `240px` left `Controls` rail sticky (`top: 96px`), tighten gaps (`10px–12px`), and frame `Daily Spread Statistics`, `Spread Time Series`, and `Seasonal Pattern` in `.an-card` panels with flush table edges.

### 2.6 Alpha Portfolio → Pairs (`web/tabs/fixed_income/pairs.py`) — *Finished 2026-12-13*
- **Narrow Sticky Sidebar (`280px` → `240px`):** Give the 2×2 pair-card grid more horizontal room on 1440p screens.
- **Inline Z-Score Threshold Strip:** Condense the 3-row vertical `Z-Score Thresholds` legend into a single compact 3-pill strip (`<1.5 Neutral | 1.5–2.0 Watch | ≥2.0 Signal`).
- **Smart Pair Card Headers:** Display `Leg1 vs Leg2` on the left and threshold-colored `Z`, `β`, `R²` badges right-aligned in `IBM Plex Mono`.

### 2.7 Futures Desk (`web/tabs/futures_desk/layout.py`, `web/tabs/volatility/dashboard.py`) — *Finished 2026-12-06*
- **Standardize Outer Framing:** Unify all 4 subtabs (`Portfolio`, `Research`, `Monitor`, `Volatility`) to `padding: 10px 0 16px` (removing `margin: 10px`) with `10px–12px` card gaps.
- **Portfolio (`today`):** Tighten the top sizing strip (`Capital`, `Risk / product`, `Stop`, `Daily loss limit`, `Reload data`, `Sync bar cache`) into an aligned `.an-card` toolbar above the `1.55fr / 1fr` `Portfolio | Pool Correlation` split and `Pool Screen`.
- **Research:** Sticky `230px–250px` left walk-forward parameter rail paired with a top OOS KPI strip, equity curve, and candidate approval table.
- **Monitor:** Add a top **Live Session Status Strip** (`Session`, `Live Feed`, `Alerts`, `Flatten Countdown`) above `Orders` and `Live Monitor`, while keeping `Options Playbook` and `Strategy Health` collapsible.
- **Volatility:** Place `Ticker`, `Lookback`, `Num Std`, and `Run Analysis` in a single compact `.an-card` toolbar above a 2-column chart split (`IV Term Structure & Band` | `IV Band Z-Score`).
- *Implementation notes:* Research rail is `250px`, sticky, single-column, with the OOS KPI strip (`bf-perf-results-container`) above results and the approval table below the equity curve. Monitor status strip (`fd-st-*`) is a server callback `fd_status_strip` in `live_ui.py` (no Wind call). Volatility charts are a 2-column grid of the four existing cards; `Performance` is its own card under the toolbar.

### Phase 1: Remaining Low-Risk Polish (No Layout Changes)
1. **Self-host webfonts (`web/assets/fonts.css`, `web/assets/cover.html`):** Bundle `IBM Plex Sans` and `IBM Plex Mono` `.woff2` files under `web/assets/fonts/` so rendering is instant and immune to external CDN latency/blocks.
2. **Eliminate remaining legacy inline styles (`web/apps/atlasnexus_daily.py`, `web/tabs/ui/components.py`):**
   - Replace legacy hex constants (`#1a3a6e`, `#112e66`, `#2a5298`, `#aab0c0`, `#f39c12`) with CSS classes / `var(--*)` tokens so `design.css` requires fewer `!important` overrides.
3. **Unify intraday console shell (`web/apps/atlasnexus_intraday.py`):** Align its header markup with `atlasnexus_daily.py` (`an-header-chips`, `an-live-clock`, `an-header-status`, and an `INTRADAY` mode badge).
4. **Sticky main tab bar:** Optionally dock `.tab-container.an-tabs` directly beneath `.app__header` so top-level navigation remains accessible when scrolling long pages.

### Phase 2: Cover Page Launchpad Upgrade (Optional)
- Replace the 4 static asset-class cards (`Fixed Income`, `FX`, `Equities`, `Commodities`) in `web/assets/cover.html` with live operational readiness tiles pulled from `/cover-status.json`:
  - **EOD Pipeline** (last run time, step pass count, as-of date)
  - **Total Book / Risk** (NAV, Beta/Alpha split, ann. vol)
  - **Futures Desk** (active strategies, live monitor status, bar-cache status)
  - **Market Feeds** (Wind status, curve freshness)
- Add direct `#tab` deep links on each tile to jump straight to the relevant console tab.

### Phase 3: Incremental Tab & Blotter Enhancements (Optional, Per-Tab Sign-Off)
> *Status 2026-12-13:* Risk KPI strip and Execution Center durations implemented (partial, see notes); `dash-ag-grid` blotters not started (package not installed, needs approval).
- **Risk / Summary (`web/tabs/risk/layout.py`):** Compact top KPI strip (`Total NAV`, `Beta/Alpha Capital`, `Ann. Vol`, `VaR`, `Pending Tickets`) above a 2-column exposure/risk-contribution split.
  - *Done (partial):* strip is now `Beta Capital`, `Alpha Margin`, `Total Long`, `Total Short`, `Net Exposure`, `Total DV01` (`charts.py build_kpi_strip`). `Pending Tickets` added 2026-12-13 (same count as Tickets > To do; adds ~3s to a Risk refresh). `Book NAV` (fixed starting capital + cumulative backtest P&L, same capital / margin split / 90% utilisation as the Backtest tab), `Ann. Vol` (1y) and `VaR 95% 1d` (parametric, hist-sim alongside; reference only) added 2026-12-13 via `book_reference_stats()` in `books/combination.py`. Exposure/risk-contribution split deliberately left as is; `dash-ag-grid` dropped (user, 2026-12-13).
- **Execution Center (`web/apps/atlasnexus_daily.py`):** Structured pipeline step matrix (`curves`, `factors`, `pairs`, `futures`, `multiasset`, `derivatives`) with status badge and duration alongside the log tail.
  - *Done:* the step matrix already existed (1.7); each step now also shows its duration (`RunManifest.step_durations`, additive; timed in `engine/pipeline/eod.py`, shows after the next EOD run).
- **Blotter upgrades (`dash-ag-grid`):** Gradually adopt `dash-ag-grid` on high-density interactive tables (Alpha Candidates, Risk Tickets, Futures Desk Pool Screen) for pinned columns, multi-sort, and quick CSV export—preserving existing callback contracts and layouts until explicitly approved.
