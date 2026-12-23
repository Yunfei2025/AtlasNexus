# Alpha Book — Moving Judgement Earlier (Discretion → Rules)

Status: **proposal, nothing implemented.** Drafted 2026-12-01.
Scope: every point in the Alpha workflow (Candidates → Portfolio → Backtest →
Books) where a human choice changes what is traded, and how each one should be
handled so the backtest and live book answer the same question.

## 1. Principle

Judgement is not the problem. The problem is judgement that is **applied after
seeing the result** and **not reproduced in the backtest**. Either one makes the
backtest measure something other than what is traded.

Every decision point gets one of four treatments:

| Code | Treatment | When to use | What the backtest sees |
|---|---|---|---|
| **R** | Codify as a rule | The reason can be stated in data (history length, liquidity, shortability) | The same rule, applied point-in-time |
| **F** | Freeze a default; changing it needs a written reason | A dial with no data-driven answer, where free tweaking invites curve-fitting | The frozen value |
| **L** | Keep discretionary, but log every use | Information the model can't see (dealer axe, block offered, supply event) | Systematic baseline; the log measures the override's value afterwards |
| **D** | Leave as is | Low impact, or already handled | — |

Rules are written **before** they're tested and are judged on the whole book
and walk-forward, never by maximising one instrument
([[alpha-backtest-no-param-tuning]], [[alpha-single-spread-sharpe-ceiling]]).

## 2. Inventory of judgement points

Severity = how much it can make backtest and live disagree, or inflate the
backtest. Current state verified against code on 2026-12-01.

### A. Universe — which names can be traded at all

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| A1 | Core membership | Rule: ≥1200d history, no 7y leg (`build_default_category_portfolio`, `has_7y_leg`) | Low | D |
| A2 | Shortability | Rule: SELL dropped on LGB/MTN/NCD legs (`short_allowed`) | Low | D |
| A3 | Liquidity / tradability | **None.** `liquidity_score` hard-coded 50 (`scoring.py:579`) | **High** for thin tenors | R: turnover-based eligibility, point-in-time |
| A4 | Data-quality exclusions | Ad hoc, in `constants.py` (e.g. pre-2021-07 30y artifact) | Low | D, but list them in one place |
| A5 | Satellite categories scanned | Checkboxes, chosen per scan | Medium | F: a standing satellite set; changing it is a logged decision |
| A6 | Core name dismissed (×) | Session-only, unlogged | Medium | L |

### B. Signal parameters — how each name trades

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| B1 | **Per-instrument saved params** | **34 names** in `saved_alpha_state.pkl` (32 TenorSpread, 2 SwapSpread). entry_z ranges **1.0–2.5** against the book default of 2.0; exit_z mostly 0.25; stop_z 3–4; min_hold 7–10. Set by hand via "Save Parameters" | **Highest.** This is per-instrument tuning inside the "systematic" core, and it conflicts with [[alpha-backtest-no-param-tuning]] | Audit (Phase 1): keep only differences backed by a structural reason |
| B2 | Monthly MR/trend regime schedule | Saved per instrument with params | Medium (trend routing is mostly off, [[alpha-trend-leg-abandoned]]) | R: from the classifier only, never edited by hand |
| B3 | Book-wide defaults | entry 2.0 / exit 0.5 / stop 3.0 / min_hold 7 (`layouts.py:805-817`) | Medium | F |
| B4 | carry_z_weight | 0.5 default, can be saved per name | Low–Medium | F at the book level |

Note on B1: some differences have a stated structural reason. Long-only credit
names (LGB/MTN/NCD) were moved to a lower entry_z because they can't be shorted
and rarely reach −2.5 ([[alpha-long-only-entry-threshold]]). That is a
**family rule** ("long-only names use 1.5"), not per-name tuning, and should be
written as one. Values like `CGB-10s20s entry 1.75` or `CDB-1s2s5s entry 1.0`
have no recorded reason.

### C. Scan gates — what reaches the candidate list

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| C1 | Z-score threshold | Slider 1.0–3.5, default 2.0 | Medium | F at 2.0 (matches B3) |
| C2 | Direction filter | All / BUY / SELL | Low | F at All; a one-sided book is a logged decision |
| C3 | Momentum score gate | ≥ 1.0, editable | Low–Medium | F |
| C4 | Carry gate | ≥ 5bp, editable | Low–Medium | F |
| C5 | Seasonal gate | Toggle; thresholds already frozen (75%, p<0.10) | Low | F on or off; pick one |
| C6 | Composite score weights | 0.40 z / 0.30 MR / 0.15 vol / 0.15 liquidity (liquidity term is constant, so has no effect) | Low | R once A3 gives a real liquidity value |

### D. Selection — which candidates go into the pool

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| D1 | Max \|corr\| | Dropdown 0.3–0.7, default 0.5 | Medium | F |
| D2 | Candidate count | Free input, default 10 | Medium | F, tied to the satellite risk budget (E3) |
| D3 | Correlation lookback | 3M–2Y, default 1Y | Low | F |
| D4 | Approve proposed picks | "Add Selected Candidates to Pool" | Medium | L: record proposed vs accepted |
| D5 | Manual add trade | Portfolio subtab, any instrument | **High.** Bypasses every gate | L: requires a reason field |

### E. Sizing

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| E1 | Allocation method | Hidden input, `risk_parity` | Low | D |
| E2 | Capital / margin / DV01 budget | Typed in | Low | D (a business decision, not a signal) |
| E3 | Core vs satellite risk split | **No rule.** Satellites share the pool and are sized by the same risk parity | **High.** Satellites have much weaker evidence than the core | R: a fixed satellite risk cap (e.g. a % of book risk) |
| E4 | Capacity per name | None | High for thin tenors | R: notional ≤ k × ADV (with A3) |

### F. Execution and costs

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| F1 | Transaction cost | Flat 1bp for every instrument (`backtest_tab.py:1050`) | **High.** Flatters thin tenors and high-turnover names | R: cost per liquidity bucket |
| F2 | Borrow cost | Per instrument (`backtest_borrow_cost_bp`) | Low | D |
| F3 | Proxy legs for illiquid tenors | Ad hoc | Medium | R where used; backtest the proxy, not the original |
| F4 | Execution timing | Scores from close ([[alpha-scores-use-close-not-realtime]]) | Low | D |

### G. Exits and live overrides

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| G1 | Stop / target levels | Solved from the backtest ([[alpha-books-stop-target-equals-backtest]]) | Low | D |
| G2 | Closing early or holding past a signal | By hand, unlogged | Medium | L |
| G3 | Not entering a signal the backtest takes | By hand, unlogged | Medium | L |

### H. Evaluation — how results are judged

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| H1 | Backtest window | 1Y–10Y dropdown or custom dates | **High** for decisions. A window chosen after seeing results is a hidden fit | F: a fixed set of reporting windows; decisions judged on all of them |
| H2 | Acceptance bar for a change | Case by case | High | R: pre-stated test (whole book, walk-forward, analogue instrument, beat ~1 SE) |
| H3 | Satellite backtest | Replays today's picks over past data | **High.** Selection bias | R: point-in-time scan replay (Phase 3) |

### I. Regime breaks and macro events — when the statistics may not apply

Added 2026-12-01 after the MTNCGB case: 3y/5y widened ~15bp from late
October (to 48/46bp, z 1.3/1.7) after a credit event, while 1y did not move.
The core backtest went **long MTNCGB-3y and -5y**, even though the snapshot
marks both as `stationary = NO` with no measurable half-life. The z-score only
looks unusual against the calm recent window: on 5 years of history both sit
near the middle (percentile 0.61 / 0.47), and the 10-year highs are 110 / 130bp.

| # | Decision | Current state | Severity | Proposed |
|---|---|---|---|---|
| I1 | Ignore the strategy's own non-stationarity flag | Scan needs `stationary = YES` for MR rows; the core follows the backtest and ignores it | **High** | R: a core name that fails stationarity gets reduced size or no new entries (test first) |
| I2 | Short window and long history disagree | Not checked | High | R: flag when \|z\| is high on the short window but the long-history percentile is ordinary |
| I3 | Jump / speed of move | Not checked (the ER gate is an optional backtest setting, off by default) | Medium | R: flag when the 20-day change exceeds k × normal vol; a test candidate, not a veto |
| I4 | Breadth of the move | Not checked | Medium | R (diagnostic): broad across a family (MTN + LGB, several tenors) vs. one name. Broad suggests repricing, one name suggests dislocation |
| I5 | Declared macro / credit event | Done in your head, unlogged | **High** | L + R: **you declare the event** (logged, with the family affected and your expected outcome); **the response is pre-set** (e.g. no new entries, existing positions halved, a review date in N weeks) |

The split in I5 is the key design choice. Judgement decides *whether* the
world has changed, which a model can't see. The response is fixed in advance,
so it can be backtested on past events and isn't improvised under stress.

Evidence step before adopting any I-rule: an event study on past China credit
episodes. The user is to confirm the list and dates. Candidates: 2014 Chaori,
2016 SOE defaults, 2018 private-sector wave, May 2019 Baoshang, Nov 2020
Yongmei, 2021 property developers, 2023 LGFV stress. For each one, ask: did
MR entries on credit spreads in the following 1–3 months lose money? Would a
pause or halved size have helped, net of the rebounds it missed? Small sample
(about 7 events), so it supports a coarse rule (pause / halve / ignore), not a
tuned one.

Caution: a turn-confirmation entry for long-only credit names was already
tested and rejected on the full sample (book Sharpe 1.69 → 1.15,
[[alpha-long-only-entry-threshold]]). An event-conditional version is a
different test, but it starts from that prior.

### J. Execution — orders sent at the close, filled (or not) tomorrow

Added 2026-12-01. Current mechanism (`web/tabs/risk/tickets.py`): the Beta and
Alpha books are netted per bond. Each ticket is a single-bond limit at the
latest close (buy: yield ≥ close; sell: yield ≤ close; `_TOL_BP = 0`).
Each day the limit re-pegs to the new close, and the unfilled remainder carries
over because To Trade = Target − Holding. ~~Max/day is typed by hand.~~ *(Removed 2026-12-23: the Max/day setting is gone from Tickets.)*
The backtest assumes every trade fills at the signal-day close.

| # | Problem | Severity | Proposed |
|---|---|---|---|
| J1 | **Adverse selection.** A limit at the close fills when the market moves further against the signal (e.g. credit keeps widening) and misses when it reverts, so live fills are tilted toward the losing trades. The backtest fills everything | **High** | Measure it (Phase 2c, step 1) before choosing a rule |
| J2 | **Chasing a missed entry.** The backtest "entered" at yesterday's close and keeps holding until exit_z, so the live target stays on even after the spread has reverted. The re-pegged limit then buys at a level where the strategy would not enter | **High** | R: a missed entry is re-sent only while today's level still meets the entry condition (within a tolerance); otherwise it is dropped and logged as missed. The backtest simulates the same rule |
| J3 | **Spread legs sent as separate bond yields.** A parallel gap of the whole curve overnight, which has nothing to do with the signal, blocks both legs or fills only one (legging risk) | **High** for Alpha | R: Alpha tickets carry a **spread-level** limit (e.g. MTN−CGB ≥ 46bp). Work the less liquid leg; hedge the liquid leg (CGB / IRS / futures) at market as soon as it fills. Use broker packages where available |
| J4 | Same limit style for every purpose | Medium | R: urgency classes. **Risk-reducing** orders (stop, exit, event pause, de-lever) are marketable at the open. **Entries** are patient limits. **Beta zone rebalances** are patient and may be skipped |
| J5 | Zero tolerance on the limit | Medium | R: tolerance = a fixed fraction of the trade's remaining expected edge (e.g. ≤25% of distance to the mean), not a fixed bp |
| J6 | Netting couples books | Medium | Keep netting (fewer tickets), but an Alpha spread's hedge leg is never left waiting on a Beta order: the Alpha package is executed as a package, and the netted remainder is a separate order |
| J7 | Overnight stop breach | Medium | Optional pre-open check: if the opening quote is beyond a stop, the exit goes out marketable |
| J8 | No fill record | High for measurement | L: log fill price/time vs close and missed trades (extends the Phase 0 log); monthly implementation-shortfall report |

**First measurement (2026-12-01, close-price proxy).** Data: 22 core names,
674 backtest entries over 10 years. Median daily spread vol 1.9bp; average
realised move per trade 5.3bp.

- After the signal close, price keeps moving in the trade's favour (it "runs
  away"): +0.13 / 0.26 / 0.39 / 0.50 daily vol after 1 / 2 / 3 / 5 days. That is
  +0.3 / 0.6 / 0.9 / 1.0bp.
- Adverse selection is real. A limit at the close fills only 45% of signals
  the next day, and the filled trades earn 4.1bp against 6.3bp for the missed
  ones.

Edge captured per signal, as a share of what the backtest assumes:

| Execution | Fill rate | Captured |
|---|---|---|
| Limit at close, 1 day (today's design) | 45% | **35%** |
| Limit at close + 0.5 vol, kept for 3 days | 78% | 54% |
| Market on T+1 | 100% | **94%** before bid-ask |
| Thirds on T+1..T+3 at market | 100% | 89% before bid-ask |

Caveats:
- T+1 close used as a fill proxy. Intraday ranges would raise limit fill
  rates, but they don't remove the adverse selection.
- Bid-ask and impact are not included.

Conclusion so far: for these slow mean-reverting spreads, missing the trade
costs far more than paying up a little. Entries should be priced off the
**next morning's market** with a pay-up cap, not rest at yesterday's close.
Splitting over 2–3 days costs only about 5% of the edge, so split when the size
needs it, not by default. Script:
`scratchpad/entry_study.py` (session scratchpad; to be moved into `tests/` or
`utils/` when Phase 2c is built).

**Staged entry study (2026-12-01, close-only data; user has no intraday
ranges).** Costs are 0.25bp per slice, the user's typical bid-ask; 0.01bp for
the most liquid bonds changes the ranking very little. Slices are filled at
that day's close and stop once the backtest trade has exited.

| Entry rule | Filled | Captured |
|---|---|---|
| Limit at signal close, 1 day (today) | 43% | 48% |
| All at market T+1 | 96% | 90% |
| Quarters T+1..T+4 every day (user's practice) | 91% | 84% |
| Quarters, skip a day if worse than signal close, quarter lost | 42% | 46% |
| Same, skipped quarter carried forward (≤8 days) | 64% | 68% |
| Quarters, slice only while signal ≥ 0.5× entry z, carried forward | 91% | 86% |
| **Front-load 50/25/25 T+1..T+3, slice while signal ≥ 0.5× entry z, carried forward** | 94% | **89%** |

- The next day is worse than the signal close 55% of the time. Those trades
  still have 4.5bp of edge left (against 5.6bp for the others), which is far
  above the 0.25bp cost. A "not ideal" price is mostly noise, not a reason to wait.
- Gating on price relative to the signal close throws away about half the edge.
  Gating on whether the **signal is still worth entering** (z ≥ 0.5× the entry
  z) costs almost nothing, and it stops the chase when the trade has mostly
  reverted.
- Skipped slices should carry forward, not be dropped.
- Differences within the top group (84–90%) are within noise. The 0.5 gate
  comes from a 3-point grid (1.0 / 0.75 / 0.5), so treat it as "about half",
  not a fitted value.
- Not modelled: market impact for large size, which is the only reason to
  split at all.

Proposed rule: front-load. Do 50% at T+1, then the rest over the next days. A
slice goes out only while today's signal is ≥ half the entry signal; otherwise
it waits, for up to ~8 days, then drops. On the ticket this becomes a
**do-not-cross spread level** (the level where z = 0.5 × entry z), computed
from close data, with each slice priced at the morning market. A size within
Max/day goes all at T+1. News-driven "bad days" are handled by the section I
event rule, not the execution rule.

**Does averaging help? (user splits partly to average, partly for size, e.g.
CGB 5y).** No, not risk-adjusted. Per-trade mean/std is flat across
schedules: 0.689 for all at T+1, 0.684 for 50/25/25, 0.680 for quarters and
0.686 for eighths. Spreading out does not reduce the uncertainty of the entry
price relative to the signal. The dispersion rises from 2.6bp to 3.4bp to
3.9bp, because the spread drifts toward the mean after the signal and a longer
entry is exposed to more of that drift. The lower P&L std of split entries
only comes from holding less on average. So splitting is the same as trading
smaller and gives no averaging benefit. **Split only for size.**

*(Removed 2026-12-23: Max/day no longer exists in the Tickets page, so this size rule has no place to live.)*

Size rule: slices = ceil(order / Max/day). The first slice is a full Max/day at
T+1, the remainder follows on the next days under the signal gate. Max/day
becomes a standing per-instrument table (F: set once, reviewed quarterly), not
a daily judgement, and Phase 2 later derives it from turnover. For a liquid
leg that binds (e.g. a large netted CGB 5y order), an option is to hedge the
excess with the matching bond future (TF for 5y) on day 1, then switch into the
bond over the following days.

**Decided with user (2026-12-01):** there is no Max/day table, so drop the
size-slicing rule for now. Default: **the whole entry goes out on T+1**. When
the user judges an order too big for one day (logged as an L event), the
excess is hedged on day 1 and switched into the bond over the following days,
under the signal gate:

- **CGB legs:** the matching bond future (TS 2y / TF 5y / T 10y / TL 30y).
  Closest match; the risk left over is futures basis.
- **Policy-bank, credit, and tenors with no future:** FR007 IRS. The risk left
  over is the bond-swap spread, which matters for the switch: it is the
  SwapSpread family's own risk, so for long switch periods it should be watched
  against the Alpha SwapSpread signals.

Scripts: `scratchpad/entry_study.py`, `scratchpad/staging_study.py`.

## 3. Phased plan

Ordered by risk removed per unit of effort. Each phase ends with a decision
by the user before the next one starts.

### Phase 0 — Decision log (first, because its value grows with time)

Record every **L** event: dismissal (A6), proposed vs accepted picks (D4),
manual adds (D5), skipped entries and early closes (G2/G3), and changes to any
frozen setting. Fields: timestamp, item, systematic suggestion, action taken,
short reason, market state (z, carry, regime).

- Storage: append-only parquet in `../input/alpha_decisions/` (shared input, so
  backed up and never rewritten by tests,
  [[feedback-harness-must-not-write-shared-input]]).
- Report: monthly P&L of the overrides against the systematic choice. After
  roughly 6–12 months this answers whether discretion adds value.
- Effort: small.

### Phase 1 — Audit per-instrument saved params (B1, B2)

Biggest single hidden judgement. Steps:

1. Write each saved difference into one of three groups:
   - **structural** (long-only, illiquid, can't short): becomes a family rule
   - **unexplained**: candidate for reset to the default
   - **tested** (with a memory or note behind it): keep, cite the test
2. Run the real book backtest (`build_default_category_portfolio` +
   `run_portfolio_backtest`) under three settings: as saved / family rules only /
   book default only. Report walk-forward, by year, and the 2024+ holdout.
3. Adopt the simplest setting within noise of the best. Store family rules in
   code, not in the pickle; the pickle keeps only tested exceptions.

Expected outcome: Sharpe may drop slightly. That drop is the part that was fit.

### Phase 2 — Liquidity as a rule (A3, E4, F1, F3)

1. Pick the liquidity source per leg type (bond turnover, IRS volume, futures
   volume). **Needs user input:** which data is reliable for thin tenors.
2. Point-in-time eligibility: trailing turnover above a threshold.
3. Capacity cap: notional ≤ k × ADV; unplaced weight goes to liquid names.
4. Cost per bucket (liquid / medium / thin) in the backtest instead of a flat 1bp.
5. Feed the real value into `liquidity_score` (C6).

### Phase 2b — Regime and event overlay (section I)

1. Add diagnostics to the Candidates / Open Positions (Core) cards: stationarity
   (I1), short-vs-long percentile (I2), move speed (I3), family breadth (I4).
   Display only, no trading effect yet.
2. Event register: a small form to declare an event (date, family, type,
   expected outcome, review date), stored with the Phase 0 log.
3. Event study on past episodes (list in section I). Choose the response rule.
4. Wire the chosen response into both the backtest (on historical event dates)
   and the live book, so the two stay identical.

#### Event study results (2026-12-02/03, step 3)

Data: 579 net-of-cost backtest trades on the 22-name core default book.
Credit names are CDBCGB (from 2015), LGBCGB and MTNCGB (from 2020-06): 155 trades.
Window: entries in the 90 days after the event date. Scripts in the session
scratchpad (ev1.py, ev2.py); see memory `alpha-event-study-2b`.

**Credit events: no response rule.**

| Event | Credit trades | Avg P&L | Win |
|---|---|---|---|
| 2016-04 SOE defaults, 2018-08 private wave, 2019-05 Baoshang | 0 (no credit entries in the windows) | – | – |
| 2020-11 Yongmei | 4 | +22.6bp | 100% |
| 2021-09 property | 6 | +26.1bp | 100% |
| 2023-07 LGFV | 11 | +32.8bp | 91% |
| All 3 windows | 21 | +28.9bp | 95% |
| Credit trades outside the windows | 134 | +36.5bp | – |

- The whole book (all names) is no worse inside the windows: +27.1 vs +26.5bp.
- The worst credit losses are outside every window: LGBCGB-30y 2024-11 (−204bp,
  6-month hold) and MTNCGB-5y 2024-08 (−122bp, stop).
- **Decision:** we do **not** exclude or shrink trades after a credit event, even
  at an extreme z. Credit-event dislocations have reverted and paid. With 3 testable
  events and 21 trades the evidence is thin, but it points the other way from a pause.

**Timing: rumours come before the official date.** The window start was shifted
from −60 to +30 days around each date. The result does not change:

| Window start | n | Avg P&L inside | Avg P&L outside |
|---|---|---|---|
| −60d | 19 | +38.8 | +35.0 |
| −30d | 20 | +34.5 | +35.6 |
| 0d | 21 | +28.9 | +36.5 |
| +30d | 21 | +28.5 | +36.6 |

Rule for the register: the event date is the date it is **declared**, i.e. the
first credible rumour you act on, and not the official announcement. In a backtest,
historical events are dated from the data (the first day of the abnormal move, I3)
rather than from the news, so rumour-driven pre-moves are inside the window.

**Tax event (2025 VAT on new CGB/LGB/financial-bond interest): one case, not a category.**
Announced around 2025-08-01, effective 2025-08-08 (user to confirm). CDBCGB-10y went from
4.3bp (2025-06-30) to 17.7bp (2025-09-30), 15.4bp at year end, and back to 4.8bp by
2026-06-30 (10.5bp now); CDBCGB-5y went 6.3 -> 19.7 -> 11.2bp. So the dislocation
peaked in about 2 months and mostly reverted within 9, i.e. no lasting structural
break (user, 2026-12-03). CDB-family entries from 2025-07-24 to 2025-09-11 (8 trades)
lost -49bp in total (CDB average about +20bp): CDB-2s5s -37, CDB-5s10s -40 (stop),
CDB-1s2s5s -23, CDBCGB-5y -27 (held 8 months), but CDBCGB-10y +42/+18 and CDB-2s5s10s +17.
With one case we cannot tell this from a bad patch, and we do not create a
"structural event" type or a pause rule for it. It is treated like any other event:
logged, no automatic trading effect.

#### Integration into the app (decided direction, 2026-12-03)

**Update 2026-12-03 (user): no event register or event tags.** The user already knows when an event
happens, so labelling it in the app adds nothing, and since the decision is to keep trading MR through
events there is no override to log. Items 1, 2 and 4 below are dropped; only the diagnostics (item 3)
remain as an option. Revisit only if events start being traded differently from the signal.

1. **Event register (log only).** Date declared, family affected, free-text note,
   expected outcome, review date. No automatic effect on signals or sizing.
2. **Banner on affected rows.** While an event is open, Candidates / Open Positions
   (Core) rows in that family show a tag with the event name and age. It is
   information for the human, nothing is blocked.
3. **Diagnostics columns (I1-I4)** on the same cards: stationarity, short-window z
   vs long-history percentile, 20-day move speed, family breadth. Display only.
4. **Override logging.** If the user skips or halves a signal in an affected family,
   the reason is logged against the event, so later reviews can tell what the
   judgement added (Phase 0 log feeds this).
5. **Revisit** the response rule only after more events are logged and reviewed;
   the study above is the baseline to compare against.

#### Follow-up tests (2026-12-03)

- **Maximum holding period (time stop): rejected.** Book Sharpe off 2.83; 240d 2.82, 180d 2.81,
  120d 2.76, 90d 2.81, 60d 2.70; max drawdown unchanged. The worst trade gets worse (a stopped name
  re-enters at once). Long losers end as 'target' exits at a loss because the rolling mean drifts to
  the spread. Switch `BACKTEST_MAX_HOLD_DAYS` (backtest_state.py) left off.
- **Stationarity (I1) as a size rule: rejected.** Point-in-time weekly ADF on 252 days, same test as the
  snapshot. 360 of 557 entries were non-stationary at entry (avg +23.8bp, win 78%) vs 197 stationary
  (+29.3bp, 87%). 7 of the 8 worst trades were non-stationary, but the group still pays. Book Sharpe:
  base 2.83; halve non-stationary entries 2.72 (drawdown 16.1 -> 9.1, P&L -32%); skip them 1.90.
  Ignoring the flag for sizing is correct. As a warning it fires on two thirds of entries, so the
  diagnostics line would add little.

### Phase 2c — Execution model (section J)

1. **Backtest the execution rule, before changing tickets.** Run the real book
   under three fill models:
   (a) fill at the signal close (today's assumption);
   (b) market order next day: fill at the T+1 level, whatever it is;
   (c) limit at the signal close, filled only if T+1 reaches it, with the J2
       re-send rule for misses.
   Report Sharpe, fill rate, and P&L of filled vs missed signals (the J1 adverse
   selection). Data caveat: CN bonds have daily closes/valuations only, so "T+1
   reaches the limit" uses the T+1 close as a proxy unless intraday CFETS
   ranges are available. Treat it as a bound, not an exact estimate.
2. Choose the entry rule from that result (J2, J5) and the urgency classes (J4).
3. Spread-level Alpha tickets with leg sequencing (J3, J6).
4. Fill log and shortfall report (J8), then the optional pre-open check (J7).

#### T+1 fills adopted (2026-12-03)

The user confirmed T+1 is the actual practice: the signal is read from the close and the order goes
out at market the next day. The backtest now fills every entry and exit at the next day's close
(`engine_monthly` `fill_lag=1`, switch `BACKTEST_FILL_LAG` in backtest_state.py, default 1).
22-name core book, net of cost: Sharpe 2.83 at the signal close -> **2.63 at T+1** (2024+ 2.51 -> 2.56),
P&L per trade 26.6 -> 25.4bp. From now on Alpha figures are quoted at T+1.

- LGB names lose the most (LGBCGB-10y 905 -> 307bp). The LGB leg is a ChinaBond valuation that lags
  traded prices, so its daily changes reverse the next day (lag-1 autocorrelation about -0.2), and part
  of the close-fill edge was never tradable. Options not yet taken: a T+2 test for LGB, a 2-day
  confirmed signal, and a pre-trade check of the dealer-quoted spread against a do-not-cross level.
- Live views: a signal on the last close is reported as `ENTRY PENDING` (counts as held, so the
  Candidates/Books target is the same as before), and an exit decided on the last close as
  `EXIT PENDING` (target flat; the Books close reminder fires the same day). On 2026-12-03 all 22 core
  names show the same live direction under both fill rules.
- Not covered: Portfolio backtest names without saved params run through `engine_mr` (still close fills).

**LGB follow-up tests (2026-12-03).** Total P&L in bp; the book Sharpe swaps only the LGB names.

| Setting (LGB names) | LGBCGB-5y | -10y | -30y | Trades | Avg/trade | Book Sharpe | 2024+ |
|---|---|---|---|---|---|---|---|
| T+0 close (old) | 728 | 905 | 1866 | 62 | 56.4 | 2.75 | 2.73 |
| **T+1 (rule)** | 573 | 307 | 1459 | 60 | 38.9 | **2.63** | 2.57 |
| T+2 | 562 | 149 | 1368 | 57 | 36.5 | 2.61 | 2.49 |
| T+1, 2-day confirmation | 617 | 153 | 1321 | 44 | 47.6 | 2.65 | 2.56 |
| T+2, 2-day confirmation | 640 | 229 | 1172 | 43 | 47.5 | 2.66 | 2.61 |

- The LGB edge is real: almost all the valuation-lag cost is in the first day, and a second day of delay
  costs only about 11% more. LGBCGB-10y is the weak name (905 -> 307 -> 149).
- 2-day confirmation: fewer, better trades, about the same total. Whole book at T+1: Sharpe 2.67 vs 2.63,
  trades 566 -> 448. Within noise and against the earlier turn-confirmation rejection: not adopted
  (`BACKTEST_CONFIRM_DAYS` stays 1). `fill_lag` now accepts any number of days.

#### Spread-level Alpha tickets built (2026-12-03, step 3)

> **Removed 2026-12-23.** The Alpha packages table, package tickets, the package Held bookkeeping and the one-time seed are gone from Summary > Tickets. Alpha legs are already inside the per-bond targets (Beta + Alpha netted), so they appear as ordinary bond orders in To do and the ticket text. The `__alpha_packages__` state was cleared. The text below is kept as history only.

Summary > Tickets now has an **Alpha packages** table above the bond table (`web/tabs/risk/tickets.py`).
- One row per Alpha trade in the latest snapshot: legs with target MM, Held (leg 1), To Trade, leg order,
  signal close, **do-not-cross** level and Room (bp). Do-not-cross = the level where the carry-adjusted signal
  is back to half the entry z (`mr_exit_levels_bp`, solved the same way as the Books stop/target).
- Entry ticket: `PACKAGE <name> BUY: bid A / offer B | Work <less liquid leg> first; hedge <liquid leg> at
  market on each fill | do not cross X bp ...`. Leg order: credit/LGB, then CDB, then CGB, then IRS; equal
  liquidity = one package. Exits: at market, all legs together (risk-reducing). No room = skip, log as missed.
- Bookkeeping (user choice): typing Held on a package moves every leg by the same share and adds the change
  to the bond holdings. The bond table's To Trade excludes package legs still to trade, so it shows only the
  Beta / netting remainder.
- CDB shorts (user choice): a package short in a bond the book can't short net uses the same substitute as the
  bond table (CGB 5/10/30 or FR007 payer); only the net-short residual moves, pro rata across packages.
- One-time seed on first load (user choice): every current package is marked held and its legs added to the
  bond holdings (the typed holdings did not contain the Alpha legs); packages whose backtest entry is
  ENTRY PENDING are left unheld, so they show as tickets. Lower Held on any package you don't actually hold.
- Pre-existing gap noticed: a bond held in the Tickets state but in no target (e.g. 230203.IB 5000, LGB3Y
  5000) is not listed in the bond table, so it never gets an exit ticket.

#### Fill log and execution report built (2026-12-03, step 4)

> **Removed 2026-12-23**, together with the package table it depended on (Moved, Skip, Done and Left columns, the execution report, and writes to `alpha_fill_log.csv`). Fills are now recorded only through the inventory files (Read files) or by typing Held in Inventory. Any existing `../input/alpha_fill_log.csv` is no longer read. The text below is kept as history only.

- Package table gains two inputs: **Moved at fill (bp)**, how far the spread had moved toward the mean since the
  signal close when you filled (positive = worse), typed with the Held change; and **Status = missed** for an
  entry you skipped (e.g. no room). Records go to `../input/alpha_fill_log.csv` (entry / exit / missed; one
  missed record per package per signal date).
- **Execution report** (collapsible, under the package table): per month, entries filled, missed, fill rate,
  average move at fill, the backtest's own T+1 move (model spread, signal close to next close), and
  shortfall = your move minus the backtest's (positive = worse than what the backtest assumes).
- Caveat: your move is read off dealer quotes on the actual bonds, the backtest move off the model curve
  spread, so a basis between them shows up in the shortfall. Judge it over many fills, not one.
- Still open from step 4: the optional pre-open stop check (J7).

### Phase 3 — Point-in-time satellite replay (H3, D1–D3, C1–C5)

Backtest the *process*: on each historical date, run the scan gates and the
diversity selector with frozen settings, hold the selected names under the
standard engine, and size them under the satellite cap. Compare with:

- the core alone
- core plus satellites (replay)
- core plus the logged discretionary picks (from Phase 0, once enough exist)

If the replay doesn't add Sharpe over the core alone, satellites should stay
small or be dropped, whatever today's picks look like.

#### Status 2026-12-03: satellites deferred; core + swap book combination tested

User: only the core and the swap book are backtested to a usable standard; the other satellite categories
(Bond-Curve, futures spreads, PCA, New-Issue) wait until their data issues are fixed. So the replay is deferred,
and the question becomes how to combine the core with the swap book (Phase 4 below).

Result at T+1 fills, net of cost (inverse-vol weights within each book; books combined by point-in-time
trailing-250d vol, from 2023-02):

| Swap book risk share | 0 | 0.25 | 0.33 | 0.5 | 0.75 | 1.0 |
|---|---|---|---|---|---|---|
| Combined Sharpe | **2.34** | 2.24 | 2.13 | 1.74 | 0.90 | 0.17 |

- The swap book alone is Sharpe 1.80 at the signal close but **0.26 at T+1** (0.17 at T+2): avg P&L per trade
  3.64 -> 1.01bp over 481 trades. Swap-spread daily changes have lag-1 autocorrelation of about -0.34 (median
  over the 35 names): the closing level reverses the next day, and most of the swap edge was that reversal.
- Correlation with the core is low (daily 0.05, monthly 0.28), but with ~0.2 Sharpe the swap book only
  dilutes. Any swap allocation lowers the combined Sharpe.
- 2026-12-03: flies restricted to the two traded ones (Repo7d-1y2y5y, Repo7d-3m6m9m; `_TRADED_FLIES`), swap book
  35 -> 17 names. T+1 Sharpe 0.26 -> 0.63 (1.76 at the close). Short-end slopes also reverse (9m1y -0.45,
  6m9m -0.41, 1y2y -0.39) and the two kept flies reverse most (1y2y5y -0.46). Combined with the core the
  best mix (~10% swap risk) gives 2.34 vs 2.33: still no real gain.
- 2026-12-03 (user): all flies dropped (`_TRADED_FLIES` empty). Swap book = 15 slopes / basis names: Sharpe 1.55
  at the close, **0.68 at T+1** (2024+ 0.47), 168 trades, 2.95bp per trade. Best mix with the core: 10% swap
  risk, 2.35 vs 2.33.
- 2026-12-03 swap parameter tests (15 names, T+1, net). Per-name tuning (entry x exit x carry, 18 sets) fails
  walk-forward: tuned on 2022-23, 2024+ Sharpe 0.40 vs 0.46 for the preset. Book-wide, one setting at a time:
  carry weight 2 is right (lower is much worse), exit 0 +0.19, and a shorter mean lookback helps on a plateau:
  40-90 days all about 1.0 vs 0.67 at 120 (2025 is about flat at every length). Same-window combination with the
  core from 2023-03: core alone 2.38; + swap at 120d best 2.40 (10%); + swap at 80d 2.56 (30%). Caveat: on
  2022-23 data alone 120d looked as good as 80d, so the choice rests mainly on 2024-25.
- 2026-12-03 rolling forward test (user rule: choose on data to the previous year end, test the next year, no
  gap; point-in-time inverse-vol name weights). Lookback picked each year from {40..180}: forward 2023-26
  Sharpe 0.28 (picks jump 90/90/40/90; the 2025 pick of 40 lost -0.47) vs fixed 120 at 0.07. Fixed 80 gives
  0.60 but 80 was itself chosen with hindsight. Swap share of risk picked each year (0-50%): combined
  2024-26 Sharpe 2.41 = core alone 2.41 at 80d; 2.21 when the lookback is also picked. **No forward gain from
  adding the swap book; the 80d result was hindsight. Keep 120d and leave the swap book unfunded.**
- 2026-12-03 decision (user): swap preset `mr_lookback` = 80 (80 beat 120 in 2023/24/25, tied 2026); the two
  saved swap entries set to 80 too (backup saved_alpha_state.before_swap_lb80_2026-12-03.pkl). Risk split with
  the core (PIT vol scaling, 2023-03 to 2026-11): core alone 2.39, swap 20% 2.43, 30% 2.39, **1:1 2.09** (2025
  1.61 vs 2.39), swap alone 0.60. Core-swap correlation 0.06. 1:1 is not similar; a 1:1 split costs ~0.3 Sharpe.
- 2026-12-03 sleeve test (2023-03 to 2026-11, T+1, net, point-in-time inverse-vol inside each sleeve, sleeves
  scaled to equal trailing 250d vol). Core split: cross-tenor = 14 CGB/CDB curves and flies, cross-product = 8
  CDBCGB/LGBCGB/MTNCGB. Alone: tenor 1.80, product 1.39 (2025 2.14, 2026 0.95), swap 0.60; pairwise correlations
  -0.06 to 0.12. Pooled core 2.32; pooled core 80 / swap 20 **2.37**; tenor/product/swap 50/40/10 2.34, 40/40/20
  2.31, 50/30/20 2.30; tenor 60 / product 40 without swaps 2.29. Mix picked each year from earlier data: 2.24
  forward. **Separate tenor/product budgets add nothing; keep the core pooled.**
- Built (user): `ALPHA_SLEEVE_RISK_BUDGET = {'SwapSpread': 0.20}` in web/tabs/alpha/scoring.py; the Portfolio
  risk-parity solver now targets 20% of risk on swap names together and 80% on core names, equal within each.
  On today's 22 core + 15 swap names: risk 81/19, but capital weight 34/66 (swaps are short duration).
- Conclusion at T+1: run the core alone; do not fund the swap book unless swaps can be executed at (or very
  near) the signal close, which only the user can confirm.

### Phase 4 — Core vs satellite risk budget (E3)

Set the satellite risk cap from Phase 3's evidence, not by feel. Enforce it in
the Portfolio optimiser.

### Phase 5 — UI enforcement

- Frozen settings show a "non-default" badge when changed, and the change goes
  to the decision log.
- Manual Add Trade asks for a reason.
- The backtest panel shows the standard reporting windows side by side (H1).

#### Phase 5 built (2026-12-03)

- **Decision log** `../input/alpha_decision_log.csv` (`web/tabs/alpha/decision_log.py`): time, kind, item, detail, reason.
- **Candidates card**: a warning badge lists any frozen scan setting changed from its default (z 2.0, direction All,
  momentum z 1.0, carry 5bp, seasonal off, corr lookback 1Y, max |corr| 0.5, candidates 10). A scan run with
  non-defaults is logged (`scan_non_default`).
- **Individual backtest**: badge when the parameters differ from the name's own preset / saved set ("Experiment:
  ... The book trades the defaults"); a run with them is logged (`backtest_experiment`). The panel now applies the
  book's execution rules (liquidity cost, entry block, T+1 fills) -- before, it showed gross close-fill numbers.
- **Manual Add Trade**: needs a reason; the add is refused without one and logged with it (`manual_add`).
- **Standard reporting windows (H1)**: both backtest panels show Full / Last 5Y / 3Y / 1Y / YTD side by side (Sharpe,
  P&L, max DD, trades). Portfolio panel: full-history re-run of the names on the shared instrument backtest, same
  weights, no capacity cap.
- Not done: logging Save Parameters and core-name dismissals (A6); the Phase 0 review view of the log.

## 4. Questions for the user before Phase 1

1. Which saved-param differences do you remember a reason for? This speeds up
   the grouping in Phase 1 step 1.
2. For thin tenors, what volume or turnover data do you trust (Wind bond
   turnover, CFETS IRS volume, broker data)?
3. Do you want discretion to stay in the book long-term, measured by the log,
   or should the end state be fully rule-based with overrides as rare
   exceptions?
4. Is the satellite tier worth keeping if Phase 3 shows no gain over the core
   alone?
5. Confirm or correct the list of past credit events for the section I event
   study, and say which families each one should affect.
6. Execution (section J): can your brokers take spread packages (e.g. MTN vs CGB,
   CDB vs CGB) at a spread level, or must every leg be worked separately? Do you
   have intraday trade ranges for the bonds, or only daily closes?
