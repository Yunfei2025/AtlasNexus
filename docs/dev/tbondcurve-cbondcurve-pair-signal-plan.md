# TBondCurve / CBondCurve: OFRk–OTR Instruments (OFROTR) — Improvement Plan

Status: **final draft v4** (reviewed 2026-12-19), to be implemented later.
Scope: Track A (OFRkOTR role-based instruments, §1–§5), Track B (fixed bond vs a
stable liquid hedge, §8b), BondSwap decision (§8c), OTRNIB signal and backtest (§8d).
Done so far: Phase 0 fixes and the New-Issue Event change (§8). Nothing else is implemented.

**Priority (decided 2026-12-19):** Track B is the primary traded set in BondCurve (broad coverage,
today's bond-vs-hedge structure with a pair signal and a stable hedge). Track A (OFRkOTR) is the
secondary structural overlay on the rank ladder. "Primary" is a build and design priority; risk
share between the tracks is set by holdout net Sharpe at T+1 (Phase 5 / §8b runs), not in advance.

**Build order (decided):** (1) shared engine work (Phase 4) and the Track B pair builder,
on the Mac with current data; (2) Phase 1 ladder rebuild on issue order (from definitions, no volume or data pull); (3) Track A builder
and validation; (4) OTRNIB backtest (§8d) on the rebuilt ladder; (5) rollout (Phase 6).

## 1. Decision

TBondCurve and CBondCurve each hold three kinds of rows:

| Rows | Purpose | Signal | Traded? |
|---|---|---|---|
| **Single bonds** (one row per bond, as today) | Curve rich/cheap display | Affine residual `r_i = ytm_act − ytm_quo` | No. Display and research only |
| **Track A: OFRkOTR instruments**, e.g. `OFR1OTR-5Y` | Tradable relative value between liquidity ranks in one tenor bucket | Rolling regression residual of OFRk's yield on the OTR's yield (no curve) | **Yes**. Backtested and traded |
| **Track B: bond vs hedge** `<X>-L`, e.g. `240203.IB-L` (§8b) | A specific bond X vs a stable liquid neighbour L | Curve residual of X minus curve residual of L | **Yes**. Backtested and traded |

- OFRkOTR instruments exist for buckets **5Y, 10Y, 30Y** and ranks **k = 1..depth**. They start with **k = 1, 2** (see §2.4).
- 30Y is covered for TBond only; CBond 30Y has no reconstructable history.
- The instrument is **role-based**: `OFR1OTR-10Y` always means "today's first off-the-run minus today's OTR in the 10Y bucket". Its legs change when the rank ladder changes; the instrument does not.
- **Trades go one way only:** long OFRk, short OTR, entered when OFRk is cheap against the regression fit. The OTR is sold from the beta-book holding.
- **OTRNIB** (new issue vs OTR) stays a separate, event-driven spread type. It is today's `BondNewIssue` reduced to its `nib_otr` stage. Its `otr_ofr1` stage moves into `OFR1OTR`, so the two never trade the same pair.
- The existing `otr_ofr_rv` module (bond-ID pairs `OFRk|OTR`, OFR2..5) is **replaced** by the OFRkOTR instruments.

Out of scope:
- Changing the affine model, `BondConfig.TERM_BUCKETS`, the reference-bond rule, or the hedge sensitivities.
- Butterflies.
- A bond against the **bucket OTR** chained across OTR rolls (dropped, see §2.3). Track B differs: its hedge is a stable liquid neighbour that rarely changes, and a hedge change closes the trade.

## 2. Why: findings from the 2026-12-19 investigation

### 2.1 Bugs found and already fixed (Phase 0)

| Fix | File | Effect |
|---|---|---|
| Removed `splice_reference_rolls` from the stats step. It zeroed **every** bond's daily change on any bucket's roll day (13–15% of days), turning mean-reverting residuals into random walks | `curves/calibration/stat.py` (`statAnalysis_BC`) | CBond live >1y: 55% → 86% stationary; TBond 1% → 12% |
| `StatInfo` is now replaced, not merged. `updatePKL`'s forward-fill down a bond-ID index had copied a neighbour's halflife into 100/109 (TBond) and 213/218 (CBond) NO rows, and kept matured bonds | `curves/generators/stat.py` (`compute_bond_and_swap_spreads`) | Clean per-bond stats |

Both edits are uncommitted. `{TBond,CBond}-spds.pkl` were recomputed once by hand;
the next EOD run rewrites them through the fixed path.

### 2.2 Why single-bond curve residuals stay non-stationary (display rows)

The curve is fit through one reference bond per bucket, so its level tracks those
9 bonds, not the market. When the references richen or cheapen against the other
bonds, every residual moves together:

- 5–10y TBond residuals drifted from about −1/−2bp to −7bp and back during 2026.
- About 61% of a TBond residual's variance is this shared move.
- A straight-line curve through the reference bonds' closes, with no model at all, shows the same drift, so it is not an affine-model problem.

That is acceptable for a **display** of rich/cheap. It is the reason the traded
instruments use their own two-leg signal instead of a single-bond residual.

### 2.3 Why not "bond vs a fixed OTR"

Tested and dropped:

- OTRs roll often. TBond 5Y changed OTR 16 times in 910 days (median 50 days per OTR), 10Y 12 times.
- Each roll steps a fixed bond-vs-OTR pair by 1.7–3.2bp, against 0.3–0.5bp on normal days.
- Chained across rolls, the pair is mostly non-stationary: TBond 5Y 20%, 10Y 12%; CBond 5Y 67%, 10Y 4% ADF pass.
- A fixed pair against today's OTR has only 45–141 days of history.
- An earlier "92% stationary" figure for this design was computed with look-ahead (each OTR segment demeaned by its own full-segment mean) and is **withdrawn**.

**Why curve pricing does not remove the need for the rank (OFR1, OFR2, ...).**
The curve adjusts a pair for **maturity** (slope and roll-down between the two bonds). It does not adjust for **liquidity**.
The gap between a bond and the OTR is mostly a liquidity premium, and that premium depends on the bond's place in the ranking.
As new bonds are issued, a bond slides from OFR1 to OFR2 and further down, and its premium to the OTR changes with it.
A per-bond series therefore drifts with the bond's own ageing and steps whenever the OTR rolls (the two failures listed above).
A rank-based series compares like with like: today's OFR1 against today's OTR is always the same kind of gap, which is why `OFR1OTR` is stationary over the full history in every bucket.
So "cover every bond near the OTR using the curve" is not used for trading. Bonds below the traded ranks stay in the single-bond rows as a curve rich/cheap display.

### 2.4 Evidence for OFRkOTR (rank ladder rebuilt from raw turnover, 2022 → 2026-12-17)

> **STALE (2026-12-19).** This table was built on a turnover-ranked ladder, which is replaced by the
> issue-order ladder (§3, decided 2026-12-19). Two defects were found in it: (1) the backfill did not
> exclude the NIB from the OFR rungs (OFR1 was the NIB on 4-38% of days: TBond 5Y 4%, 10Y 14%, 30Y 12%,
> CBond 5Y 11%, 10Y 38%); (2) the 5Y bucket is filtered by original term, so a bond about to mature
> (220002.IB, matures 2027-01-20, TTM 0.1y) won on turnover and is the OTR today. **Recompute §2.4 and
> §2.4b on the issue-order ladder before using any number here.** The shape conclusions (small, bounded
> spreads) are expected to hold but are unverified, and the leg-change count will change (see §3).

Source: `backfill_new_issue_universe_turnover(update=False)` from
`curves/calibration/otr_ofr_universe.py`. It uses daily volume ÷ as-of
outstanding balance with the live 3-day persistence rule. Spread = `ytm_OFRk −
ytm_OTR` in bp (positive = OFRk cheaper). ADF uses a constant and lag 1.

| Asset | Bucket | Leg | Days | Leg changes /yr | Median spread (p10, p90) | Normal daily move | Step at leg change | ADF p, full | ADF p, last 252d | Half-life |
|---|---|---|---|---|---|---|---|---|---|---|
| TBond | 5Y | **OFR1** | 1122 | 14.9 | −0.5 (−4.7, 1.0) | 0.26 | 1.75 | **0.000** | 0.083 | 6.4d |
| TBond | 5Y | OFR2 | 1055 | 14.2 | −1.8 (−9.0, 2.2) | 0.50 | 1.52 | 0.003 | 0.534 | 10.7d |
| TBond | 5Y | OFR3 | 1001 | 12.5 | −1.5 (−5.3, 3.0) | 0.50 | 2.00 | 0.000 | 0.006 | 6.9d |
| TBond | 5Y | OFR4 | 937 | 11.8 | −3.8 (−20.7, 0.2) | 0.50 | 2.00 | 0.106 | 0.802 | 19.9d |
| TBond | 5Y | OFR5 | 831 | 7.6 | −9.3 (−21.0, −0.5) | 0.58 | 2.23 | 0.341 | 0.853 | 16.6d |
| TBond | 10Y | **OFR1** | 1104 | 11.1 | 1.0 (−1.9, 4.2) | 0.20 | 1.70 | **0.000** | 0.030 | 10.0d |
| TBond | 10Y | OFR2 | 1040 | 14.9 | 1.6 (−3.6, 6.0) | 0.25 | 0.95 | 0.001 | 0.014 | 19.4d |
| TBond | 10Y | OFR3 | 1027 | 13.3 | 1.6 (−11.8, 5.6) | 0.30 | 1.03 | 0.047 | 0.117 | 44.8d |
| TBond | 10Y | OFR4 | 980 | 11.1 | 1.5 (−10.3, 5.2) | 0.30 | 0.80 | 0.280 | 0.199 | 66.2d |
| TBond | 10Y | OFR5 | 912 | 11.1 | 0.7 (−14.3, 5.2) | 0.31 | 1.19 | 0.546 | 0.065 | 64.6d |
| TBond | 30Y | **OFR1** | 995 | 9.3 | 1.8 (−1.3, 5.3) | 0.25 | 1.75 | **0.000** | **0.000** | 4.8d |
| TBond | 30Y | OFR2 | 831 | 16.1 | 3.8 (−2.0, 8.5) | 0.29 | 1.20 | 0.000 | 0.036 | 11.9d |
| TBond | 30Y | OFR3 | 707 | 14.3 | 4.5 (−1.5, 9.8) | 0.35 | 1.23 | 0.001 | 0.095 | 13.8d |
| TBond | 30Y | OFR4 | 589 | 10.8 | 4.8 (−1.4, 9.3) | 0.37 | 1.20 | 0.003 | 0.395 | 11.6d |
| TBond | 30Y | OFR5 | 526 | 11.0 | 5.7 (−1.8, 9.6) | 0.40 | 1.75 | 0.007 | 0.562 | 12.4d |
| CBond | 5Y | **OFR1** | 1072 | 7.0 | 0.0 (−3.0, 1.6) | 0.25 | 2.32 | **0.000** | **0.000** | 4.3d |
| CBond | 5Y | OFR2 | 930 | 11.4 | −1.8 (−10.0, 1.1) | 0.30 | 3.25 | 0.000 | 0.052 | 15.5d |
| CBond | 5Y | OFR3 | 843 | 8.6 | −4.0 (−10.6, 0.4) | 0.35 | 3.75 | 0.000 | 0.017 | 12.0d |
| CBond | 5Y | OFR4 | 639 | 7.0 | −8.9 (−16.0, 0.8) | 0.45 | 2.37 | 0.073 | 0.308 | 25.6d |
| CBond | 5Y | OFR5 | 516 | 5.1 | −7.7 (−14.5, 1.0) | 0.50 | 3.25 | 0.140 | 0.417 | 26.0d |
| CBond | 10Y | **OFR1** | 1108 | 9.3 | 1.2 (−3.5, 7.2) | 0.25 | 2.85 | **0.000** | 0.339 | 10.0d |
| CBond | 10Y | OFR2 | 1050 | 15.6 | 2.4 (−3.6, 8.0) | 0.30 | 1.75 | 0.001 | 0.320 | 17.2d |
| CBond | 10Y | OFR3 | 986 | 14.2 | 2.0 (−9.2, 8.7) | 0.35 | 1.55 | 0.027 | 0.074 | 31.9d |
| CBond | 10Y | OFR4 | 897 | 10.8 | 2.7 (−4.3, 8.5) | 0.30 | 0.88 | 0.020 | 0.103 | 30.3d |
| CBond | 10Y | OFR5 | 846 | 9.5 | 0.2 (−6.3, 8.4) | 0.35 | 1.67 | 0.082 | 0.433 | 45.2d |

CBond 30Y: the rebuild returned no rows.

Conclusions:
1. **The role-based series solves the short-history problem.** "Today's OFR1 minus today's OTR" is stationary over the full history in every bucket. The spread is small and bounded, and it resets at each leg change instead of drifting. No individual bond needs a long history.
2. **Start with OFR1 and OFR2.** OFR1 is strongest everywhere (half-life 4–10 days). OFR2 is stationary over the full history (p ≤ 0.003) with half-life 10–19 days. OFR3 is mixed. OFR4/5 are weak, with half-lives up to 66 days, and their wide spreads (down to −21bp) reflect a growing maturity gap to the OTR. Add OFR3+ only if Phase 5 supports it.
3. **Leg changes are frequent**: 7–16 times a year per instrument, each stepping the spread 1–4bp. The backtest must close and reopen at every change and charge the costs.
4. **TBond 30Y shows an age pattern**: the OTR richens against OFR1 as it ages (OTR − OFR1 about 0bp in its first 10 days, −1.1bp at 10–60 days, −3.3bp after 60 days). Report it as a diagnostic in Phase 5; it may justify an age term in the regression later.

### 2.4b Curve-adjusted signal for 5Y and 10Y (tested 2026-12-19)

The affine curve prices 1–10y, so for the 5Y and 10Y buckets the signal can also be the curve-adjusted spread
`(y1 − q1) − (y2 − q2)` (each leg's close yield minus its fair yield), compared with the raw spread and the regression residual.
Same rebuilt rank history; curve prices exist only from 2023, so about 880–950 days.
ADF p-values (constant, lag 1) are shown for the full history and the last 252 days:

| Series | Signal | ADF p, full | ADF p, last 252d | Half-life | Vol | Step at leg change |
|---|---|---|---|---|---|---|
| TBond 5Y OFR1 | Raw | 0.000 | 0.080 | 6.0d | 6.79bp | 2.20bp |
| | Curve | 0.044 | **0.802** | 8.8d | 4.22bp | 2.30bp |
| | Regression | 0.000 | **0.020** | 4.6d | 6.50bp | 2.16bp |
| TBond 5Y OFR2 | Raw | 0.004 | 0.464 | 10.7d | 6.74bp | 1.68bp |
| | Curve | **0.264** | 0.995 | 9.5d | 3.97bp | 2.08bp |
| | Regression | 0.000 | 0.066 | 7.3d | 6.26bp | 1.58bp |
| TBond 10Y OFR1 | Raw | 0.000 | 0.031 | 8.6d | 2.44bp | 1.38bp |
| | Curve | 0.000 | 0.028 | 7.7d | 2.40bp | 1.78bp |
| | Regression | 0.000 | 0.009 | 7.4d | 2.11bp | 1.27bp |
| CBond 5Y OFR1 | Raw | 0.000 | 0.000 | 7.4d | 2.32bp | 2.25bp |
| | Curve | 0.000 | 0.129 | 11.0d | 2.09bp | **1.36bp** |
| | Regression | 0.000 | 0.000 | 5.6d | 2.17bp | 2.43bp |
| CBond 5Y OFR2 | Raw | 0.000 | 0.061 | 14.9d | 5.45bp | 3.62bp |
| | Curve | 0.001 | **0.000** | 14.8d | 2.98bp | **1.82bp** |
| | Regression | 0.000 | 0.077 | 9.8d | 4.63bp | 3.38bp |
| CBond 10Y OFR1 | Raw | 0.001 | 0.390 | 16.1d | 3.64bp | 2.50bp |
| | Curve | 0.000 | 0.377 | 14.8d | 3.67bp | 2.12bp |
| | Regression | 0.000 | 0.182 | 14.3d | 3.36bp | 2.37bp |

(TBond 10Y OFR2–3, CBond 5Y OFR3 and CBond 10Y OFR2–3 were run too and show the same pattern.)

- **The curve removes the maturity gap.** Spread vol falls by up to 45%, and in CBond 5Y the step at a leg change roughly halves (OFR2: 3.62 → 1.82bp).
- **It costs stationarity in TBond 5Y.** The curve adds its own error between two nearby maturities (the same reference-driven drift as §2.2), and there that error exceeds the slope it removes. In TBond 10Y the curve and raw series are nearly identical.
- **The regression is the most consistent**: stationary or tied for best in nearly every row, with the shortest half-lives.
- 30Y is outside the curve's 1–10y pricing range, so it uses the regression only.

Caveats for using curve history in a backtest:
1. Curve prices exist only from 2023 (TBond 2023-01, CBond 2023-03), about a year less than the rank history.
2. The stored `ytm_quo` history mixes whichever model code version ran each day.
3. `_suppress_model_jumps` fills flagged days by interpolating between the days on either side, which uses the next day's value. A backtest needs a past-only version (carry the last value forward instead).

### 2.5 Alternatives tested and rejected (for the record)

| Alternative | Why rejected |
|---|---|
| Fit only ≥1.5y or ≥1y references | Drift unchanged; short end not the main cause |
| 7Y bucket under the current reference rule | No real gain (agrees with `affine-curve-improvement-plan.md` F7) |
| "Representative" references (closest to bucket median) | References become illiquid and switch more |
| Single-bond residual minus 3-factor fit / neighbours' median | Better stationarity (49% / 78% TBond) but not a tradable position |
| Bond vs fixed OTR | See §2.3 |
| All bonds near the OTR with the curve residual difference, no rank, **as a replacement for Track A** | See §2.3: curve fixes maturity, not liquidity; non-stationary across OTR rolls. Kept only in the Track B form (stable hedge, closes at a hedge change), §8b |

## 3. Definitions (point-in-time; only data available on date t)

**Rank ladder**
- **Roles follow issue order, not turnover (decided 2026-12-19, for stability).** Per (asset class, bucket, date): take the bucket's bonds (original term in `TENOR_BUCKETS`, outstanding), sort by value date (`起息日期`) newest first. **NIB = newest, OTR = second newest, OFR1 = third newest, ..., OFRk = (k+2)-th newest.** Roles start on the NIB's value date (`起息日期`; every role shifts at once, so all ranks share one start date and age); a bond is tradable from its first valid quote (`quote_ok_*`). A role changes only when a new bond is issued, so legs change 2-5 times a year per bucket (issues per year 2023-2026: TBond 5Y 3-5, 10Y 4-5, 30Y 2-5; CBond 5Y 2-3, 10Y 2-4), not 7-16.
- On 2026-12-18 this gives CGB 5Y: NIB 260024, OTR 260015, OFR1 260008, OFR2 260003, OFR3 250020. CGB 10Y: NIB 260023, OTR 260016, OFR1 260010. CGB 30Y: NIB 260021, OTR 2600006, OFR1 2600004. CDB 5Y: NIB 260208, OTR 260203, OFR1 250218. CDB 10Y: NIB 260210, OTR 260205, OFR1 250220.
- No volume, balance or persistence rule is used for the roles. Turnover stays as a diagnostic column and in the OTRNIB lag gate (§8d). `OTR_RANK_PERSISTENCE_DAYS` is no longer used for the ladder.
- Not tradable on a date if either leg has no valid close yield (`quote_ok_*` false).
- Buckets: `NewIssueConfig.TENOR_BUCKETS` (5Y [4,6], 10Y [8.5,10], 30Y [25,30]).

**Instrument**
- `OFR{k}OTR-{bucket}`, e.g. `OFR1OTR-10Y`, listed under TBondCurve (asset class TBond) or CBondCurve (CBond).
- Legs on date t: `leg1 = OFRk(t)`, `leg2 = OTR(t)`.
- Excluded on t if either leg's quote is missing (`quote_ok_*`), or if leg1 is that day's NIB.

**Role series**

    y1(t) = ytm of OFRk(t),  y2(t) = ytm of OTR(t)   (close yields, %)

**Signal: rolling regression, past-only**

    fit on the previous W days of the role series (default W = 120, minimum 60):
        y1(s) = a + b · y2(s) + e(s)
    e(t) = y1(t) − (a + b · y2(t))                        (bp)
    z(t) = e(t) / max(σ_e(t), 0.3bp),  σ_e = EWMA(span=MR_VOL_SPAN) of e

- `a`, `b` use only days before t.
- `b` is clipped to [0.8, 1.2] as a guard; within one bucket b should be close to 1.
- No affine curve is involved, so 5Y, 10Y and 30Y are treated identically.

**Entry and exit (one way)**
- Entry: z ≥ +entry_z, meaning OFRk is cheap against the fit. Position: long OFRk, short OTR.
- Exit: z ≤ +exit_z; stop at z ≥ +stop_z; existing MR rules and min_hold.
- No entries on the rich side.

**Hedge ratio**

    notional_OTR = b · (DV01_OFRk / DV01_OTR) · notional_OFRk

**Tradable P&L** (never computed from the role series' change across a leg change)

    P&L_t = DV01_OFRk · [ −Δy_OFRk(t) + b · Δy_OTR(t) ]      (same two bonds on t−1 and t)
          + package carry/roll − costs

- **Leg change while in a position:** on the day either leg changes, close the old package at that day's close and open the new package (if the signal still says hold). Costs are charged on every leg that changed.
- No borrow cost on the OTR short, since it is sold from the beta book. A flag switches borrow cost back on for a stand-alone test.

**Stats row (StatInfo)**, per instrument
- `OU_calibrate` on the last 252 days of e(t): stationary flag, halflife, mean, vol, ewm_vol.
- Plus: current legs, leg-change count, days since the last leg change, current b, OTR age.

## 4. Relation to existing code

- **`curves/refreshers/otr_ofr_rv.py` is rewritten** to build the role-based OFRkOTR instruments instead of bond-ID pairs (`<ofrk_id>|<otr_id>`):
  - It keeps the merge into `{btype}-spds.pkl['BondCurve']` and `MIN_ZSCORE_VOL`.
  - Old `|` rows are removed on the first run.
  - Daily (EOD) only; `refresh_otr_ofr_rv_realtime` is retired.
- **This supersedes one rule of `tbondcurve-30y-otr-ofr-plan.md`** ("Cold-Start Policy": never splice predecessor/successor pairs into one z-score history). That rule was written for bond-ID pairs.
  - A role-based instrument is a different object: by definition it continues across leg changes, and §2.4 shows it is stationary that way.
  - The P&L side still never crosses a leg change.
- **`BondNewIssue` becomes OTRNIB**: it keeps its `nib_otr` stage, event-driven, on `engine_event.py`. Its `otr_ofr1` stage is removed because `OFR1OTR` owns that pair. The rename is display-only: the internal ID stays `BondNewIssue`, so saved params, decision logs and tickets are untouched (§9).
- **Single-bond rows** in TBondCurve/CBondCurve are unchanged apart from Phase 0. They are display-only and are no longer offered as trade candidates; Track A instruments and Track B pairs are.
- **EOD order.** `compute_bond_and_swap_spreads` (EOD `curves` step) now replaces `BondCurve` StatInfo outright (Phase 0). Any rows added to StatInfo by Track A/B must therefore be written by a later step every EOD, as `otr_ofr_rv` already is (EOD `otr_ofr` step). Intraday refresh writes `*-spdsrt.pkl` only and is not affected.
- **IDs.** Track B instruments are named `<X>-L` (role-based hedge, §8b), so they never contain `|`. The Phase 2 clean-up can still remove old `otr_ofr_rv` bond-ID pairs by matching `|`. `legs.py` must resolve `<X>-L` to (X, L(t)) from the stored hedge column; check that no loader splits bond IDs on `-` (tenor-spread IDs such as `5s10s` do).

## 5. Phases

### Phase 1: rebuild the rank history on issue order (prerequisite for both OFROTR and OTRNIB)

Replaces the turnover rebuild, which was dropped after the 2026-12-19 dry run (NIB in OFR1; a bond
one month from maturity as the 5Y OTR; path-dependent identities, with TBond 5Y OTR matching the
live ladder on only 10% of days).

1. **BUILT 2026-12-19 (uncommitted), dry run done, not written.** `_issue_order_row` and `backfill_new_issue_universe_issue_order` in `curves/calibration/otr_ofr_universe.py`, switched by `NewIssueConfig.RANK_MODE = 'issue_order'` (default; `'turnover'` keeps the legacy ladder). The daily builder uses the same row function. Dry run: 2022 to 2026-12-18, 1008-1139 rows per bucket; role changes 3.4 (TBond 30Y), 4.4 (10Y), 3.9 (5Y), 3.0 (CBond 10Y), 2.0 (CBond 5Y) a year, **only on new-issue days**, no duplicate ids, the 2026-12-18 roles equal §3. Tests: 3 new issue-order tests, 2 turnover tests pinned to the legacy mode. **Until the rebuild is written, the next EOD run would append issue-order rows to the old turnover rows** (the daily builder already uses the new mode), so write the rebuild before the next EOD.
   Original spec: new function in `curves/calibration/otr_ofr_universe.py` that builds the ladder from the definition
   table only (value date, original term, maturity) plus the first-quote date per bond. Deterministic
   and identical for history and live, so a daily append reproduces the rebuilt rows. No volume data is
   needed for the ladder.
2. Fill the existing columns (`nib_id`, `otr_id`, `ofr1_id`..`ofr5_id`, `*_since_date`, `*_rank_age_days`,
   `ytm_*`, `otr_roll_flag`, `lag_gap`, `lag_exists`, `quote_ok_*`) so downstream code is unchanged. Keep the
   turnover columns (from `*-px.pkl` Volume where available) for the OTRNIB lag gate.
3. Back up `../input/{TBond,CBond}-newissue.pkl`, dry run (`update=False`), then write for TBond and CBond.
   The 40 live rows (2026-10-09 to 12-17) are replaced by the deterministic rows.
4. Checks: about 1000+ rows per bucket from 2022; roles change only on issue dates; no bond appears in two
   roles on one date; the rebuilt roles on 2026-12-18 equal the list in §3; CBond 30Y has no candidates
   (confirm); 2026-10-08 has a row.
5. Re-run §2.4 / §2.4b on the issue-order ladder. 6. Commit the rebuilt files (git-tracked `../input`).
7. The `nib_id` fix to the turnover backfill (uncommitted) is harmless but no longer on the critical path;
   keep it or revert it with the old function.

### Phase 2: OFRkOTR builder (`otr_ofr_rv.py`)

1. `build_role_series(btype, bucket, k)`: per date y1, y2, leg IDs, quote flags, leg-change flag, OTR age.
2. `rolling_regression(series, W=120)`: past-only a, b (clipped), e(t), z(t).
3. StatInfo rows for `OFR1OTR-*` and `OFR2OTR-*` (§3) and the time series (`Spread` = e, plus `Y1`, `Y2`, `Beta`, `LegChange`), merged into `{btype}-spds.pkl['BondCurve']`.
4. Wire into EOD after `compute_bond_and_swap_spreads`, using StatInfo replace-not-merge.
5. Config in `settings/fixed_income.py`:
   - `OFROTR_RANKS = (1, 2)`
   - `OFROTR_BUCKETS = ('5Y', '10Y', '30Y')`
   - `OFROTR_REG_WINDOW = 120`, `OFROTR_REG_MIN = 60`
   - `OFROTR_BETA_CLIP = (0.8, 1.2)`
   - `OFROTR_ONE_WAY = True`
6. Tests:
   - Regression uses no data at or after t.
   - The instrument continues across leg changes.
   - Leg-change flag set correctly.
   - NIB exclusion.
   - Old `|` rows removed.
   - CBond 30Y handled as empty.

### Phase 3: Spread view and candidates

- The TBondCurve/CBondCurve dropdown lists `OFR1OTR-5Y/10Y/30Y` and `OFR2OTR-…` next to the single bonds.
- Chart for an instrument:
  - y1 and y2.
  - The regression residual e(t) with its z bands.
  - For 5Y and 10Y: each leg's curve rich/cheap (r1, r2) and the curve-adjusted spread r1 − r2, so curve pricing stays visible. Not shown for 30Y (outside the curve's range).
  - Vertical markers at leg changes.
  - Current legs and OTR age in the header.
- Candidate table:
  - Instrument rows only, gated on `stationary == YES`, halflife ≤ 20d, z ≥ entry_z.
  - Columns: legs, b, DV01 ratio, carry/roll, days since last leg change.
- Single-bond rows stay in the dropdown for rich/cheap charts; they are not candidates.

### Phase 4: backtest engine (`web/tabs/alpha/backtest/engine_mr.py`)

1. **Separate signal and P&L.** The engine takes `signal_ts` (z or e) and a per-day P&L input, instead of one `spread_ts`. Default: unchanged behaviour for every other spread type.
2. **Leg-aware P&L.** The loader provides per-day legs and each leg's yield change on the same bond. Daily P&L follows §3. On a leg change, book close + reopen with costs on the changed legs.
3. **One-way mode**, a per-spread-type flag: only long OFRk / short OTR entries.
4. Costs: per leg, from the existing half bid-offer buckets. Fill: T+1 (current default).
5. Carry/roll: package = carry_roll(OFRk) − b · carry_roll(OTR), DV01-neutral.
6. Parameters: the existing MR preset, one per asset class at most, **no per-instrument tuning**.

### Phase 5: validation

Full rebuilt history, with a holdout (the last 12 months; nothing fitted on it).

| Run | Signal | Hedge |
|---|---|---|
| A | raw spread y1 − y2, z on rolling mean | 1:1 DV01 |
| B (proposed) | regression residual e | b × DV01 |
| C | regression residual e | 1:1 DV01 |
| D (5Y and 10Y only) | curve-adjusted spread r1 − r2, z on rolling mean | 1:1 DV01 |

- A vs B shows whether the regression helps.
- D vs B shows whether curve pricing earns anything beyond the regression. D uses curve history from 2023 only and must use past-only jump handling (§2.4b caveats). Decide it on net Sharpe, not ADF: it may still win in CBond 5Y, where it cuts vol and leg-change steps.
- B vs C separates the signal from the hedge ratio. Beta-weighted hedges hurt in an earlier test on bond pairs (TBond 81% → 55% stationary), so this is not assumed.

Report per asset class × bucket × k:
- Net Sharpe at T+1 after costs; price / carry / cost split.
- Trades, hit rate, average hold.
- Number of forced closes at leg changes and their cost.
- Max drawdown.

Also report:
- OTR short concentration: all instruments in a bucket short the same OTR, so report the net OTR short against the beta-book holding.
- P&L correlation across instruments.
- The 30Y OTR-age profile.

Go/no-go per (asset class, bucket): B or C beats A, positive net Sharpe in-sample **and** in the holdout. k = 2 is kept only if it adds to k = 1 at book level.

### Phase 6: OTRNIB and rollout

- DONE early (2026-12-19, section 8): the Alpha category and spread-type label read "New-Issue Event" (internal ID `BondNewIssue`), and only the `nib_otr` stage (OTRNIB) is published. The `otr_ofr1` and `ofr{k}_ofr1` stages are no longer scanned or listed. Until Track A is live this leaves two gaps: **OTR vs OFR1 in every bucket** and **the TBond 30Y ladder** (OFRk vs OFR1). The `otr_ofr_rv` bond-ID pairs (OFR2..5 vs OTR, TBond 5Y/10Y and all CBond buckets) are still scanned under BondCurve until Phase 2 replaces them.
- OTRNIB signal and event backtest: section 8d. Report trades per bucket and whether `MIN_COHORT_EPISODES` (3) is reached per bucket on the rebuilt history.
- Switch TBondCurve/CBondCurve candidates to the instruments that pass Phase 5.
- Books/Tickets: a two-leg package ticket (buy OFRk, sell OTR from the beta book), b × DV01-matched. On a leg change the ticket shows close + new package. Reuse `alpha-package-tickets`.
- Decision log entry; rerun the saved Alpha book.

## 6. Files expected to change

| File | Change |
|---|---|
| `curves/refreshers/otr_ofr_rv.py` | Rewritten: role-based OFRkOTR series, rolling regression, StatInfo rows; realtime path retired |
| `curves/generators/stat.py` / EOD pipeline step | Call the builder daily after BondCurve stats |
| `curves/calibration/otr_ofr_universe.py` | One-line fix: pass `nib_id` to `_rank_ladder_raw` in the turnover backfill (done, uncommitted); used for the Phase 1 rebuild |
| `settings/fixed_income.py` | `OFROTR_*` and Track B settings (hedge rank/hysteresis, X universe) |
| `web/tabs/alpha/data/loaders.py` | Instrument series and per-leg yield changes for the backtest |
| `web/tabs/alpha/backtest/engine_mr.py` | Signal/P&L split, leg-change handling, one-way mode, two-leg costs |
| `web/tabs/alpha/backtest/_carry.py` | Package carry/roll for OFRkOTR |
| `web/tabs/alpha/backtest/engine_event.py` | OTRNIB (§8d): sign check, DV01 P&L, T+1, costs, close at OTR roll; wire into the Backtest tab. (`nib_otr`-only publishing already done in `newissue_spreads.py`) |
| `curves/interface.py` (`calibrate_otr_ofr`) | Also append the daily all-bond turnover row to `{btype}-turnover.pkl` |
| New Track B builder (e.g. `curves/refreshers/bond_pairs.py`) | Point-in-time hedge selection, pair series, StatInfo rows, EOD step after `curves` |
| `web/tabs/alpha/callbacks/scan_callbacks.py`, `portfolio.py`, `layouts.py` | Dropdown, chart, candidate gating |
| `tests/` | Builder, no-lookahead, leg-change P&L, one-way, OTRNIB stage tests |

## 7. Risks

- **Leg-change costs.** Expected 2-5 forced re-hedges a year per instrument under the issue-order ladder (§3); to be confirmed in Phase 1. The old turnover ladder gave 7-16. If costs eat the edge, consider keeping the old legs until the next signal-driven exit (a "hold through" rule) as a Phase 5 variant.
- **OTR short capacity.** OFR1OTR and OFR2OTR in one bucket short the same OTR, so cap the total against the beta-book holding.
- **Regression instability.** Under the issue-order ladder a 120-day window spans only about 1-2 role changes (issues are 80-150 days apart), so the fit mostly sees one or two bond pairs and b can be poorly determined right after a roll. Monitor b; the clip guards against extremes. Phase 5 should also run a pure z-score (b = 1, no regression) as the baseline, which is run A/C.
- **Issue-order roles can be less liquid than turnover roles.** The OTR (second newest issue) may trade less than an older bond, so an OFR can be more liquid than the OTR on some days (e.g. CGB 5Y: 250020 and 260008 trade as much as 260015 on some days). Report turnover next to the role in Phase 5 and watch the OTR short leg's fill quality. Track B's hedge L is chosen by turnover independently of the roles (§8b), so it still finds the liquid bond.
- **Role start date.** Roles start on the new bond's value date; if the market treats a bond as OTR earlier or later than that, the leg change date shifts. Check on the first few rolls against your own records.
- **CBond 30Y** has no instrument until data exists.
- **Track B ageing drift.** §2.3's argument applies to X: its liquidity premium drifts as it ages. The 120-day rolling z absorbs slow drift only partly; watch for one-sided P&L in older X bonds.
- **Track B short leg (decided 2026-12-19).** No borrow cost in the strategy backtest; it is handled at the portfolio level. Still report P&L split by L = OTR vs L other so the exposure is visible.
- **Curve history** (Run D and Track B): shorter, a mix of model versions, and the jump fill uses the next day's value in its current form (§2.4b).

## 8. Already done, not yet committed

- `curves/calibration/stat.py`: splicing disabled in `statAnalysis_BC`, with a comment.
- `curves/generators/stat.py`: StatInfo replace after `updatePKL`.
- Test suite: 713 passed. 4 failures (layout, IRS date index, two startup-EOD tests) and one import error (`test_beta_book_capital_snapshot.py`) appear unrelated, but they were not checked against a clean tree.

- New-Issue Event (2026-12-19, ahead of Track A): `ACTIVE_STAGES = ('nib_otr',)` in `curves/refreshers/newissue_spreads.py`; OTROFR1 / OFR ladder history dropped from `load_newissue_stage_timeseries`; labels renamed in `web/tabs/alpha/layouts.py`, `web/tabs/alpha/data/constants.py`, `web/tabs/fixed_income/spreads/_layout.py`; `run_new_issue_backtest` default stage is `nib_otr`. `../input/BondNewIssue-spds.pkl` regenerated (old copy in the session scratchpad `bak/`). 132 related tests pass; the same 2 unrelated failures remain.

## 8b. Track B: fixed bond X vs a stable liquid hedge L (added 2026-12-19)

Track A (OFRkOTR) trades roles. Track B is today's bond-vs-hedge
structure with two changes: the signal is the **pair** (X residual minus L residual, not X's own
residual), and the hedge L is a stable liquid neighbour, not the bucket OTR. It is the primary
track (see Status). It trades a specific bond against a specific liquid neighbour. Both live under
BondCurve in the same registry.

**Definition (point-in-time).**
- X universe: 2-10y bonds (the curve prices up to `PRICING_MAX_TTM` = 10y) with at least 120 days of residual history.
- Hedge L(X, t), the rule that was tested (2026-12-19, §8b evidence):
  1. Candidates: bonds other than X with maturity within +-1y of X, a valid close yield
     and curve residual on t, and **higher turnover than X**. Turnover = 20-day mean of
     volume / outstanding balance, as of t.
  2. Shortlist the 3 candidates with the highest turnover.
  3. L = the one of the three nearest to X in maturity.
  4. Sticky: keep yesterday's L while it is still within +-1y and quoted; re-pick only
     when it leaves the band or loses its quote.
  5. No candidate (nothing more liquid within +-1y): X is not traded that day.
  The OTR gets no special treatment; it is L when it wins the rule. Test result
  (252 days, curve-adjusted, DV01-matched): 81% TBond / 90% CBond stationary, almost no
  hedge switches per pair; most-liquid-only gave 71% / 73%. A 60-day-volume or
  top-5-hysteresis variant was **not** tested; if wanted, run it as an extra variant
  (B4), not as the default.
- Spread = curve residual of X minus curve residual of L (curve-adjusted yield
  spread). The DV01-matched notional is used for the hedge, with no regression
  (beta-weighted hedges failed, section 2.5).
- Signal: z of the spread on a 120-day window. Entry long X / short L when X is cheap
  (one way). P&L is on the raw yield spread x DV01 (signal series and P&L series
  are separate, as in Track A).
- A hedge switch or an X leaving the universe closes the trade; the next trade
  reopens at the new pair. No P&L is carried across a switch.
- Stationarity gate: ADF on the pair's own history, evaluated point-in-time. The pair series can be computed back over both bonds' past residuals, so a newly formed pair has history without look-ahead.
- Curve residuals in a backtest need the past-only jump handling of §2.4b (caveat 3), since the signal is built from `ytm_quo`.

**Integration with Track A (one registry, no double trading).**
- Spread ID: Track A `OFR{k}OTR-{bucket}`; Track B `<X>-L` (e.g. `240203.IB-L`), X fixed and the hedge L(t) stored as a per-date column; shown in the header as `L = <bond> (OTR <bucket>)` when it is an OTR. The series continues across the rare hedge changes (the pair is X's residual minus L(t)'s residual each day); P&L never does. Both carry a
  `family` field (`A`/`B`) and are shown as sub-groups under BondCurve in the UI.
- Dedupe rule: a bond that is currently OTR/OFR1/OFR2 in the 5Y/10Y/30Y buckets is
  excluded from Track B as X, so the same bond is not traded in both tracks.
  Track B's L may be the OTR, which is allowed (netting below).
- Netting: positions are summed by bond ID at the book level (Tickets), so a short
  OTR leg shared by A and B appears once. The DV01 caps apply to the netted book.
- Cluster cap: Track B bonds share rate and liquidity risk. Limit Track B risk to a
  fixed share of the alpha book and cap per hedge bond (suggested at most 3 open
  pairs per L).

**Backtest.** Same engine work as Track A (Phase 4): signal_ts / pnl_ts split, leg-aware
P&L, one-way mode, T+1, no per-instrument tuning. Track B adds only a hedge
selection history, which needs per-bond turnover for **all** bonds (not only ladder roles).
Daily source: add an append-only panel `../input/{btype}-turnover.pkl` (date x bond, volume / balance),
written each EOD by the existing `otr_ofr` step from the same definition snapshot, so no new data
retrieval. Seed it once from `*-px.pkl` Volume (to 2026-09-30 on the Mac); the 2026-10-08 to today
stretch needs a one-time copy of the Windows `*-px.pkl` files (a file copy, not a Wind pull), or the Track B
history starts after the gap. Fallback with no turnover panel: L restricted to the ladder roles (OTR,
OFR1, OFR2...), at the cost of coverage (OTR within +-1y of only 13/42 TBond, 11/49 CBond bonds).

Runs: B1 raw yield spread / DV01; B2 curve-adjusted / DV01 (main); B3 B2 with the
most-liquid hedge only (to check the stable-neighbour rule). Holdout = last 12 months.

**Expectation, honestly.** The 81% / 90% stationary figures were measured on one 252-day window
and after choosing the hedge rule among four variants, so they are somewhat
optimistic. A 252-day ADF has low power (a true AR(1) of 0.96 passes only 31% of the time).
Stationarity of the pair is not guaranteed, so pairs that fail the gate are simply not
traded. The decision is made on out-of-sample P&L, not on the pass rate.

## 8c. TBondSwap / CBondSwap: not added to the scanner (decided 2026-12-19)

BondSwap (bond yield vs FR007 IRS) stays out of the Alpha scanner, as since
2026-09-19. It is not a track of this plan and nothing is combined with it.

**Why.** Bond vs swap decomposes into two spreads we already trade:
`OFRk vs OTR` (BondCurve, Track A) plus `OTR vs Repo7d-ky` (CrossAsset / TenorSpread).
Holding both nets the OTR leg by bond ID at the book level (section 8b netting rule) and
leaves long OFRk / pay Repo7d, which is the BondSwap trade. Scanning BondSwap as
well would count the same risk twice (the reason it was removed in September).

**Finding kept for reference.** `statAnalysis_BS` holds the swap rate at the 5y anchor
for bonds longer than 5y, so those spreads are not stationary (TBond live bonds, 252-day
ADF: 3-5y 87%, 5-7y 21%, 7-10.5y 0%; CBond 12% raw). `TBondSwap` / `CBondSwap`
remain in the code only so already-held positions still resolve legs, duration and carry
in Risk / Portfolio.

**Code change.** None. The earlier idea of restricting `Spread` to bonds up to 5y is
dropped because the type is not scanned. If BondSwap is ever scanned again, apply it first.

## 8d. OTRNIB: signal and backtest (added 2026-12-19)

**What is traded.** At each new issue (the NIB), the bond is first quoted away from the
OTR it will replace, then converges as turnover migrates to it. The instrument is role-based
per issuer and bucket: `NIBOTR-CGB5Y/10Y/30Y` and `NIBOTR-CDB5Y/10Y/30Y` (up to six). It is
never a specific bond: each NIB bond is only one sample episode inside its bucket's series.
Backtest results are reported per bucket and pooled, not per bond. Event clock = days since the NIB's role start (`nib_age_days`), not the calendar.

**Signal (what exists in the code today, unchanged).**
1. Existence-of-lag gate: OTR turnover minus NIB turnover above 0.01
   (`LAG_TURNOVER_GAP_THRESHOLD`); otherwise nothing to harvest.
2. Entry-age window: 0 to 90 days from the NIB start (`ENTRY_AGE_MIN/MAX_DAYS`).
3. Value gate: the current spread y_NIB - y_OTR is ranked against the spreads of
   earlier NIB episodes at the same age (plus or minus 5 days), using only earlier
   episodes (`cohort_percentile_causal`); at least 3 earlier episodes are needed.
   Enter on the first day in the window with percentile at or below 60.
4. Exit at the end of the age window (day 90). The engine has no earlier exit today; closing at an OTR roll is one of the changes listed below.

**Roles under the issue-order ladder (§3).** The NIB is the newest issue and becomes the OTR only when the
next bond is issued, so an OTRNIB episode lasts from the NIB's role start until the next issue (80-150
days) or day 90, whichever comes first; the trade closes at the next issue (the roll). The turnover lag gate
(item 1) is kept and still uses turnover, so it needs volume in the ladder rows (from `*-px.pkl` for
history, the daily snapshot after that).

**Anchor date.** The clock starts at the NIB's role start: the first quote on or after its value date.
Check on the first rolls that this matches the date you regard as the issue/listing date (e.g. 260024.IB,
value date 2026-11-25). If it differs by more than about 5 days, anchor on the date you use and re-measure
the cohort ages. This is the first task of the backtest.

**Backtest status.** `run_new_issue_backtest` exists but is not wired to the Backtest tab and
has only run on the 40-day history. The rank ladder rebuild (Phase 1) gives about 12-16
episodes per bucket since 2022, so a per-bucket result will rest on a small number of
trades. Treat it as a feasibility check, not a Sharpe estimate.

**Changes needed before the result is usable.**
- Sign fix (decided 2026-12-19: long NIB / short OTR). The engine currently books
  +(exit - entry) of y_NIB - y_OTR, which profits when the spread widens; that is the
  opposite trade. Correct the P&L to the long-NIB / short-OTR position, which profits when
  y_NIB falls relative to y_OTR (spread narrows): P&L = -(exit - entry) in yield terms, then
  DV01-weighted below. Add a test with a known narrowing path that must show a gain.
- P&L in DV01-weighted price terms with the two-leg DV01 ratio, not raw spread bp.
- T+1 fill (the Alpha default), bid-offer costs on both legs, no per-bucket tuning.
- Close at an OTR roll inside the window (`otr_roll_flag`), no P&L across the roll.
- Pool CGB and CDB and all buckets for the headline; show per bucket as a table.

**Runs.**
- N1: current rule (lag gate + window + causal percentile at most 60), fixed parameters.
- N2: baseline with no value gate: enter on day 1 after the lag gate and exit on day 90.
  N1 must beat N2 for the cohort gate to be worth keeping.
- N3: N1 with the percentile threshold at 40 and 80 (sensitivity only, not selection).
- Evaluate on episodes: mean P&L per episode, hit rate, bootstrap interval over episodes,
  and the share of episodes with no entry because of too few prior episodes.
  Holdout: the last 12 months of episodes.

**Decision rule.** Go live only if N1 beats N2 on the holdout, has at least 20 pooled trades,
and the sign fix and its test are in. Otherwise keep OTRNIB as a display-only watchlist.

## 9. Decisions and open questions

Decided (review 2026-12-19):
- OFRkOTR instruments live under TBondCurve/CBondCurve, not a new spread type.
- Buckets 5Y/10Y/30Y. The signal is a regression, not the curve.
- One direction: long OFRk / short OTR.
- OTRNIB (new issue vs OTR) is the separate event-driven type.
- Single bond vs the bucket OTR (earlier §9.6 coverage) is dropped; replaced by Track B's stable-hedge pairs.
- Ranks: k = 1, 2 only (`OFROTR_RANKS = (1, 2)`). k = 3 is not built.
- OTRNIB naming is display-only. The internal spread-type ID stays `BondNewIssue`
  (saved params, decision log and tickets keep working). Only labels in the
  Alpha UI show "OTRNIB".
- Regression window: 120 days (minimum 60), confirmed 2026-12-19, fixed for all instruments, not tuned.

- OTRNIB trade: long NIB / short OTR. The engine sign is corrected as part of the backtest work (§8d).
- Track B hedge funding: no borrow cost in this backtest; borrow cost is handled at the portfolio level (§7).
- Track A and Track B share one type: both appear in TBondCurve/CBondCurve (`family` A/B in the same registry and book). Examples: `OFR1OTR-5Y` (A) and `240203.IB-L` (B).
- Risk split between A and B is decided after the whole backtest.
- Interim gap (OTR vs OFR1 in all buckets, TBond 30Y ladder) is accepted until Track A is live; it then returns as `OFR1OTR-*` / `OFR2OTR-*` in BondCurve, not in New-Issue Event.
- Track B (§8b) is the primary track under BondCurve, Track A the secondary overlay. Build order: shared engine + Track B first, Track A after the ladder rebuild (see Status).
- **Rank ladder follows issue order (decided 2026-12-19, for stability):** NIB newest, OTR second newest, OFRk the (k+2)-th newest; roles change only when a new bond is issued (§3). Turnover no longer ranks the roles.
- BondSwap stays out of the scanner (§8c). New-Issue Event = OTRNIB only (§8d), done.

Open:
1. Role start date and OTRNIB anchor: first quote on or after the value date (default) vs your own issue/listing date; check on the first rolls (§3, §8d). Data check, not a decision.
1b. After Phase 1, recompute §2.4 / §2.4b on the issue-order ladder; the k = 1, 2 choice and the regression window (120d spans only 1-2 role changes now) may need a look.
2. Whether OTR, OFR1 and OFR2 stay out of Track B as X (current dedupe rule, §8b).

## Appendix: reproduction

The study scripts are in the session scratchpad
(`/private/tmp/claude-501/s/915938873900/scratchpad/`); they may be cleared.
- `s1.py` runs the ladder rebuild without saving.
- `s3.py` produces the §2.4 table.
- `r2.py` covers §2.3.

Phase 5 supersedes them.
