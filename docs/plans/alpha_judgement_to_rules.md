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
over because To Trade = Target − Holding. Max/day is typed by hand.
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

### Phase 3 — Point-in-time satellite replay (H3, D1–D3, C1–C5)

Backtest the *process*: on each historical date, run the scan gates and the
diversity selector with frozen settings, hold the selected names under the
standard engine, and size them under the satellite cap. Compare with:

- the core alone
- core plus satellites (replay)
- core plus the logged discretionary picks (from Phase 0, once enough exist)

If the replay doesn't add Sharpe over the core alone, satellites should stay
small or be dropped, whatever today's picks look like.

### Phase 4 — Core vs satellite risk budget (E3)

Set the satellite risk cap from Phase 3's evidence, not by feel. Enforce it in
the Portfolio optimiser.

### Phase 5 — UI enforcement

- Frozen settings show a "non-default" badge when changed, and the change goes
  to the decision log.
- Manual Add Trade asks for a reason.
- The backtest panel shows the standard reporting windows side by side (H1).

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
