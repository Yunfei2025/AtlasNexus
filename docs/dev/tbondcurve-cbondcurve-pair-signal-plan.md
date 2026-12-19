# TBondCurve / CBondCurve: OFRk–OTR Instruments (OFROTR) — Improvement Plan

Status: **implemented 2026-12-19, uncommitted**. Final design differs from v4 where Phase 5 said so: Track A has no regression (curve-adjusted r1-r2 for 5Y/10Y, raw y1-y2 for 30Y, hedge ratio 1); Track B instruments are `<bond>-HDG`; OTRNIB is research-only (see 'Phase 5 results' and '8d result' at the end). Sections 1-3 and 5 below describe the v4 plan and are kept for the record.
Scope: Track A (OFRkOTR role-based instruments, §1–§5), Track B (fixed bond vs a
stable liquid hedge, §8b), BondSwap decision (§8c), OTRNIB signal and backtest (§8d).
Built: Phase 0-5 (ladder on issue order, Track A and B builders, engine, Backtest tab, candidate gate, chart, Books/Tickets hedge-change ticket). Open: see 'Remaining' at the end.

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
| **Track B: bond vs hedge** `<X>-HDG`, e.g. `240203.IB-HDG` (§8b) | A specific bond X vs a stable liquid neighbour L | Curve residual of X minus curve residual of L | **Yes**. Backtested and traded |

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

### 2.4 Evidence for OFRkOTR (issue-order ladder, 2022 → 2026-12-18; recomputed 2026-12-19)

Source: the issue-order ladder in `../input/{TBond,CBond}-newissue.pkl` (§3). Spread = `ytm_OFRk − ytm_OTR`
in bp (positive = OFRk cheaper); close yields from `*-px.pkl`. ADF uses a constant and lag 1. The earlier version
of this table was built on a turnover ladder with defects (the NIB sitting in OFR1; a near-maturity bond as the 5Y OTR) and is replaced.

| Asset | Bucket | Leg | Days | Role changes /yr | Median spread (p10, p90) | Normal daily move | Step at role change | ADF p, full | ADF p, last 252d | Half-life |
|---|---|---|---|---|---|---|---|---|---|---|
| TBond | 5Y | **OFR1** | 1070 | 3.7 | -0.5 (-3.0, 1.8) | 0.30 | 1.74 | 0.000 | 0.196 | 8.4d |
| TBond | 5Y | OFR2 | 1015 | 3.5 | -1.5 (-6.2, 1.7) | 0.50 | 1.41 | 0.000 | 0.740 | 13.4d |
| TBond | 5Y | OFR3 | 951 | 3.3 | -3.0 (-8.0, 1.2) | 0.50 | 2.00 | 0.017 | 0.691 | 21.4d |
| TBond | 5Y | OFR4 | 892 | 3.1 | -4.8 (-11.2, -0.0) | 0.50 | 1.88 | 0.033 | 0.680 | 24.1d |
| TBond | 5Y | OFR5 | 832 | 2.9 | -6.8 (-15.2, -0.5) | 0.65 | 1.95 | 0.181 | 0.731 | 33.1d |
| TBond | 10Y | **OFR1** | 1055 | 4.2 | 0.1 (-2.1, 3.2) | 0.20 | 2.25 | 0.000 | 0.391 | 15.6d |
| TBond | 10Y | OFR2 | 1042 | 4.0 | 0.0 (-3.0, 3.9) | 0.25 | 2.46 | 0.004 | 0.166 | 27.5d |
| TBond | 10Y | OFR3 | 993 | 3.8 | 0.0 (-4.1, 3.4) | 0.27 | 2.15 | 0.010 | 0.117 | 27.6d |
| TBond | 10Y | OFR4 | 926 | 3.6 | -0.5 (-7.0, 3.3) | 0.30 | 2.77 | 0.128 | 0.287 | 41.8d |
| TBond | 10Y | OFR5 | 866 | 3.3 | -0.7 (-8.9, 3.2) | 0.30 | 2.45 | 0.173 | 0.005 | 53.8d |
| TBond | 30Y | **OFR1** | 892 | 3.2 | 1.9 (-3.8, 7.9) | 0.25 | 3.54 | 0.008 | 0.152 | 25.9d |
| TBond | 30Y | OFR2 | 773 | 3.0 | 3.0 (-2.0, 7.5) | 0.25 | 3.58 | 0.012 | 0.149 | 28.7d |
| TBond | 30Y | OFR3 | 629 | 2.7 | 2.9 (-0.7, 7.4) | 0.30 | 1.50 | 0.074 | 0.803 | 20.2d |
| TBond | 30Y | OFR4 | 582 | 2.5 | 2.5 (-2.0, 8.9) | 0.40 | 4.28 | 0.117 | 0.805 | 24.6d |
| TBond | 30Y | OFR5 | 540 | 2.2 | 3.0 (-1.0, 8.7) | 0.35 | 3.35 | 0.166 | 0.713 | 22.3d |
| CBond | 5Y | **OFR1** | 943 | 1.8 | -0.7 (-2.6, 0.8) | 0.25 | 2.13 | 0.000 | 0.093 | 11.9d |
| CBond | 5Y | OFR2 | 856 | 1.6 | -3.5 (-6.0, 0.2) | 0.30 | 2.25 | 0.001 | 0.093 | 14.9d |
| CBond | 5Y | OFR3 | 676 | 1.4 | -5.7 (-9.5, -0.6) | 0.35 | 0.90 | 0.062 | 0.211 | 25.8d |
| CBond | 5Y | OFR4 | 573 | 1.1 | -8.0 (-11.3, 0.1) | 0.50 | 1.10 | 0.097 | 0.050 | 24.7d |
| CBond | 5Y | OFR5 | 463 | 0.9 | -8.7 (-13.7, 0.5) | 0.50 | 2.28 | 0.312 | 0.207 | 39.3d |
| CBond | 10Y | **OFR1** | 1065 | 2.9 | 1.8 (-1.3, 5.8) | 0.25 | 2.75 | 0.005 | 0.443 | 18.3d |
| CBond | 10Y | OFR2 | 999 | 2.7 | 2.0 (-2.8, 7.0) | 0.25 | 2.57 | 0.039 | 0.363 | 23.9d |
| CBond | 10Y | OFR3 | 910 | 2.4 | 1.5 (-3.6, 7.3) | 0.27 | 2.45 | 0.160 | 0.306 | 47.0d |
| CBond | 10Y | OFR4 | 859 | 2.2 | 1.3 (-5.0, 7.6) | 0.30 | 2.73 | 0.205 | 0.304 | 62.1d |
| CBond | 10Y | OFR5 | 781 | 2.0 | 0.0 (-7.5, 8.0) | 0.35 | 2.05 | 0.350 | 0.322 | 80.2d |

CBond 30Y has no bonds in the bucket.

Conclusions:
1. **Still stationary over the full history for OFR1 and OFR2** (ADF p ≤ 0.039 in all five buckets for both), but with **longer half-lives than the old ladder showed**: OFR1 8-26 days (old figures 4-10), OFR2 13-29 days. Trades will be fewer and slower.
2. **The last-252-day ADF mostly fails** (p 0.09-0.74), because with half-lives of 8-28 days and only 2-4 role changes in the window the test has little power. **Do not gate candidates on a 252-day `stationary == YES`**; use the full-history test (expanding window) or let the backtest decide. This changes the Phase 3 gate.
3. **OFR3+ is weak**: p up to 0.35, half-lives 20-80 days, and spreads that trend with age (median −15bp for TBond 5Y OFR5). Keep k = 1, 2.
4. **Role changes are rare: 1-4 a year per instrument** (CBond 5Y 1.8, TBond 5Y 3.7, 10Y 4.2). Each steps the spread 1.4-3.6bp against a normal daily move of 0.2-0.5bp, so the backtest must still close and reopen at every change and charge the costs, but this costs far less than the 7-16 changes of the turnover ladder.
5. **Spreads are small and centred near zero for OFR1** (median −0.7 to +1.9bp, TBond 30Y +1.9), and drift more negative for TBond/CBond 5Y as k grows (older bonds with shorter maturity).

### 2.4b Curve-adjusted signal for 5Y and 10Y (recomputed 2026-12-19)

The affine curve prices 1–10y, so for the 5Y and 10Y buckets the signal can also be the curve-adjusted spread
`(y1 − q1) − (y2 − q2)` (each leg's close yield minus its fair yield), compared with the raw spread and the 120-day
past-only regression residual. Curve prices exist only from 2023, so about 860-960 days.

| Series | Signal | ADF p, full | ADF p, last 252d | Half-life | Vol | Step at role change |
|---|---|---|---|---|---|---|
| TBond 5Y OFR1 | Raw | 0.000 | 0.196 | 9.2d | 1.78bp | 1.58bp |
|  | Curve | 0.000 | 0.067 | 7.6d | 1.66bp | 1.33bp |
|  | Regression | 0.000 | 0.023 | 7.1d | 1.55bp | 1.39bp |
| TBond 5Y OFR2 | Raw | 0.002 | 0.740 | 15.3d | 2.79bp | 1.16bp |
|  | Curve | 0.000 | 0.499 | 9.8d | 2.23bp | 1.31bp |
|  | Regression | 0.000 | 0.295 | 8.4d | 2.07bp | 0.81bp |
| TBond 5Y OFR3 | Raw | 0.013 | 0.691 | 18.5d | 3.64bp | 2.00bp |
|  | Curve | 0.000 | 0.147 | 9.9d | 2.71bp | 2.37bp |
|  | Regression | 0.000 | 0.348 | 8.5d | 2.42bp | 2.16bp |
| TBond 10Y OFR1 | Raw | 0.000 | 0.391 | 14.0d | 2.10bp | 2.25bp |
|  | Curve | 0.000 | 0.387 | 13.7d | 2.06bp | 2.04bp |
|  | Regression | 0.000 | 0.184 | 12.1d | 1.98bp | 1.94bp |
| TBond 10Y OFR2 | Raw | 0.008 | 0.166 | 22.0d | 2.60bp | 2.40bp |
|  | Curve | 0.006 | 0.151 | 20.8d | 2.54bp | 2.52bp |
|  | Regression | 0.003 | 0.385 | 20.8d | 2.45bp | 2.12bp |
| TBond 10Y OFR3 | Raw | 0.028 | 0.117 | 27.5d | 2.99bp | 2.15bp |
|  | Curve | 0.009 | 0.105 | 21.7d | 2.74bp | 1.86bp |
|  | Regression | 0.000 | 0.229 | 13.2d | 2.13bp | 2.03bp |
| CBond 5Y OFR1 | Raw | 0.000 | 0.093 | 12.3d | 1.52bp | 2.13bp |
|  | Curve | 0.000 | 0.074 | 12.8d | 1.53bp | 2.13bp |
|  | Regression | 0.000 | 0.102 | 10.6d | 1.46bp | 2.10bp |
| CBond 5Y OFR2 | Raw | 0.001 | 0.093 | 14.9d | 2.48bp | 2.25bp |
|  | Curve | 0.003 | 0.069 | 16.2d | 2.38bp | 2.31bp |
|  | Regression | 0.000 | 0.100 | 9.7d | 2.07bp | 2.06bp |
| CBond 5Y OFR3 | Raw | 0.062 | 0.211 | 25.8d | 3.54bp | 0.90bp |
|  | Curve | 0.080 | 0.061 | 26.3d | 3.06bp | 2.44bp |
|  | Regression | 0.011 | 0.120 | 18.2d | 2.89bp | 1.10bp |
| CBond 10Y OFR1 | Raw | 0.050 | 0.443 | 39.0d | 2.94bp | 2.75bp |
|  | Curve | 0.036 | 0.443 | 36.3d | 2.88bp | 2.67bp |
|  | Regression | 0.009 | 0.430 | 25.9d | 2.42bp | 2.31bp |
| CBond 10Y OFR2 | Raw | 0.097 | 0.363 | 42.2d | 3.74bp | 3.00bp |
|  | Curve | 0.057 | 0.374 | 36.2d | 3.49bp | 2.70bp |
|  | Regression | 0.009 | 0.602 | 22.2d | 2.74bp | 1.99bp |
| CBond 10Y OFR3 | Raw | 0.154 | 0.306 | 47.0d | 4.21bp | 2.45bp |
|  | Curve | 0.086 | 0.350 | 39.2d | 3.87bp | 3.14bp |
|  | Regression | 0.017 | 0.545 | 24.6d | 3.03bp | 1.84bp |

(CBond 10Y OFR3, TBond OFR3 and CBond 5Y OFR3 included; all rows are in the table.)

- **The regression is the most consistent**: full-history ADF p ≤ 0.017 in every row, and the shortest half-life in almost every row (for example CBond 10Y OFR1 39 → 26 days, OFR2 42 → 22 days; TBond 5Y OFR2 15 → 8 days) with the lowest vol.
- **The curve adds little.** It lowers vol by 5-20% in TBond 5Y, and in CBond 5Y and TBond 10Y it is nearly identical to the raw spread. It improves the last-252-day p-value in TBond 5Y OFR1 (0.196 → 0.067) and OFR3 (0.691 → 0.147), and is worse than the regression in most other rows. Run D (curve) stays only as a comparison in Phase 5.
- 30Y is outside the curve's 1-10y range, so it uses the regression only.
- Role-change steps are 0.8-3.1bp; the regression does not remove them (it is refit from past data only).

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
- `OU_calibrate` on the full history of e(t) (expanding window), plus the last-252-day values for reference: stationary flag, halflife, mean, vol, ewm_vol. The 252-day flag alone is not used for gating (§2.4).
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
- **IDs.** Track B instruments are named `<X>-HDG` (role-based hedge, §8b), so they never contain `|`. The Phase 2 clean-up can still remove old `otr_ofr_rv` bond-ID pairs by matching `|`. `legs.py` must resolve `<X>-HDG` to (X, L(t)) from the stored hedge column; check that no loader splits bond IDs on `-` (tenor-spread IDs such as `5s10s` do).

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
5. DONE 2026-12-19: §2.4 / §2.4b recomputed on the issue-order ladder (OFR1 and OFR2 still stationary over the full history; half-lives 8-29 days; the 252-day ADF has too little power to gate on). 6. Commit the rebuilt files (git-tracked `../input`).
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
  - Instrument rows only. Gate: full-history (expanding) ADF p ≤ 0.05 and half-life ≤ 30d, z ≥ entry_z. Not the 252-day `stationary` flag, which fails here for lack of power (§2.4, conclusion 2).
  - Columns: legs, b, DV01 ratio, carry/roll, days since last leg change.
- Single-bond rows stay in the dropdown for rich/cheap charts; they are not candidates.

### Phase 4: backtest engine (`web/tabs/alpha/backtest/engine_monthly.py`)

The production MR backtest is `run_monthly_style_backtest` (T+1 fills, costs, stop lockout), not `engine_mr.py` (used only by the trend scan). The work goes in `engine_monthly.py`.

1. **DONE 2026-12-19. Separate signal and P&L.** New `pnl_ts`: a level series that prices the position (same sign convention as `spread_ts`); z-scores still come from `spread_ts`. Only differences of `pnl_ts` matter. Default None = unchanged.
2. **DONE. Leg change.** New `force_close` (date-indexed bool) closes an open position at that bar's `pnl_ts` level with `exit_reason='leg_change'`, no fill lag, and (`reopen_on_force_close`, default True) reopens the same direction on the same bar if the signal has not reached the exit band, paying entry and exit costs. Tests: splitting a trade at a roll leaves total P&L unchanged at zero cost, and adds exactly two sides of cost otherwise.
3. **DONE. `min_sigma`** floor on the EWMA scale of the z-score (plan §3: 0.3bp floor).
4. **One-way mode needs no new code.** The engine trades a sign-normalised series (the caller passes `-raw` for yield spreads, so position +1 = the desk's LONG, profiting when the raw spread falls). Long OFRk / short OTR and long X / short L are therefore `allow_short=False` on `-e` (the regression residual) and `-(r_X - r_L)`.
5. Costs: per leg, from the existing half bid-offer buckets (`txn_cost_bp`, scalar or date-indexed Series; `entry_allowed` for thin quotes). Fill: T+1 (`fill_lag`, current default). Both exist already.
6. **DONE (`ofrotr_backtest_inputs`, `pair_backtest_inputs`).** Builder inputs: The caller (loader) must supply, per instrument, `spread_ts = -e(t)` (past-only regression residual, Track A) or `-(r_X - r_L)` (Track B), `pnl_ts` = cumulated daily `-(dy_1) + b dy_2` on the SAME two bonds as of the previous close (so the level never steps at a role change), `force_close` = role-change dates (Track A) or hedge-change dates (Track B), `duration_mult` = DV01 of the long leg, and the package carry/roll series.
7. Parameters: the existing MR preset, one per asset class at most, **no per-instrument tuning**.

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
| `web/tabs/alpha/backtest/engine_monthly.py` | DONE: `pnl_ts`, `force_close`, `min_sigma` (tests in `tests/test_engine_pnl_ts_force_close.py`) |
| `web/tabs/alpha/backtest/_carry.py` | Package carry/roll for OFRkOTR |
| `web/tabs/alpha/backtest/engine_event.py` | OTRNIB (§8d): sign check, DV01 P&L, T+1, costs, close at OTR roll; wire into the Backtest tab. (`nib_otr`-only publishing already done in `newissue_spreads.py`) |
| `curves/interface.py` (`calibrate_otr_ofr`) | Also append the daily all-bond turnover row to `{btype}-turnover.pkl` |
| New Track B builder (e.g. `curves/refreshers/bond_pairs.py`) | Point-in-time hedge selection, pair series, StatInfo rows, EOD step after `curves` |
| `web/tabs/alpha/callbacks/scan_callbacks.py`, `portfolio.py`, `layouts.py` | Dropdown, chart, candidate gating |
| `tests/` | Builder, no-lookahead, leg-change P&L, one-way, OTRNIB stage tests |

## 7. Risks

- **Leg-change costs.** Expected 2-5 forced re-hedges a year per instrument under the issue-order ladder (§3); to be confirmed in Phase 1. The old turnover ladder gave 7-16. If costs eat the edge, consider keeping the old legs until the next signal-driven exit (a "hold through" rule) as a Phase 5 variant.
- **OTR short capacity.** OFR1OTR and OFR2OTR in one bucket short the same OTR, so cap the total against the beta-book holding.
- **Regression instability.** Under the issue-order ladder a 120-day window spans only about 1-2 role changes (issues are 80-150 days apart), so the fit mostly sees one or two bond pairs and b can be poorly determined right after a roll. Monitor b; the clip guards against extremes. Phase 5 should also run a pure z-score (b = 1, no regression) as the baseline, which is run A/C. In the recomputed §2.4b the regression still gave the shortest half-lives and lowest vol, so it stays the main signal.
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
- Spread ID: Track A `OFR{k}OTR-{bucket}`; Track B `<X>-HDG` (e.g. `240203.IB-HDG`), X fixed and the hedge L(t) stored as a per-date column; shown in the header as `L = <bond> (OTR <bucket>)` when it is an OTR. The series continues across the rare hedge changes (the pair is X's residual minus L(t)'s residual each day); P&L never does. Both carry a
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
- Track A and Track B share one type: both appear in TBondCurve/CBondCurve (`family` A/B in the same registry and book). Examples: `OFR1OTR-5Y` (A) and `240203.IB-HDG` (B).
- Risk split between A and B is decided after the whole backtest.
- Interim gap (OTR vs OFR1 in all buckets, TBond 30Y ladder) is accepted until Track A is live; it then returns as `OFR1OTR-*` / `OFR2OTR-*` in BondCurve, not in New-Issue Event.
- Track B (§8b) is the primary track under BondCurve, Track A the secondary overlay. Build order: shared engine + Track B first, Track A after the ladder rebuild (see Status).
- **Rank ladder follows issue order (decided 2026-12-19, for stability):** NIB newest, OTR second newest, OFRk the (k+2)-th newest; roles change only when a new bond is issued (§3). Turnover no longer ranks the roles.
- BondSwap stays out of the scanner (§8c). New-Issue Event = OTRNIB only (§8d), done.

Open:
1. Role start date and OTRNIB anchor: first quote on or after the value date (default) vs your own issue/listing date; check on the first rolls (§3, §8d). Data check, not a decision.
1b. §2.4 / §2.4b recomputed (done): k = 1, 2 still holds; half-lives are 8-29 days; the 252-day stationarity gate is replaced by a full-history test. The 120-day regression window spans 1-2 role changes; no change made, Phase 5 compares it with b = 1.
2. Whether OTR, OFR1 and OFR2 stay out of Track B as X (current dedupe rule, §8b).

## Appendix: reproduction

The study scripts are in the session scratchpad
(`/private/tmp/claude-501/s/915938873900/scratchpad/`); they may be cleared.
- `s1.py` runs the ladder rebuild without saving.
- `s3.py` produces the §2.4 table.
- `r2.py` covers §2.3.

Phase 5 supersedes them.

### 8d result (2026-12-19, issue-order ladder, 80 episodes, 5 buckets)

- Engine sign fixed (long NIB / short OTR), T+1, 0.25bp per side. N1 (lag gate + percentile <= 60) loses in every bucket; N1 does not beat N2 (no value gate), so the cohort gate is not worth keeping.
- Event study of NIB - OTR by row: first quote +1.17bp, row 1 +0.17, row 2 -0.41, then flat to day 90. Pooled gain from row 0 to day 40 is 1.7bp (t 5.6), but from row 2 (the first T+1 fill after a day-1 signal) it is 0.3bp (t 1.2), below the 0.5bp round-trip cost. Holdout (last 12 months, 17 episodes) shows the same pattern.
- Conclusion: the NIB is about 1.2bp cheap at its first quote and the gap closes within two days. Not tradable from the secondary market after a signal. Only primary-market participation (buy at issue/auction) could capture it, which this data cannot test. New-Issue Event stays a research view, not a scanner strategy.

## Phase 5 results (2026-12-19)

Real Backtest path (`_run_monthly_style_switch_backtest`, default preset, no tuning), one-way, T+1, 0.25bp per side, long-leg duration, hedge change = force close, full history 2023+, holdout = last 12 months (from 2025-12-19), nothing fitted. Sharpe = pooled daily P&L of the instruments in the group (sum, not capital-weighted). Scripts: scratchpad `p5.py` (not committed).

**Track B (`<X>-HDG`), point-in-time universe** (bonds 2-10.5y, not NIB/OTR/OFR1/OFR2 on the date, contiguous eligible runs of 300+ days; TBond 37 runs, CBond 48):

| Group | A raw y1-y2 (IS / HO Sharpe) | C curve-residual (IS / HO) | C trades, hit |
|---|---|---|---|
| TBond all | 1.31 / 0.77 | **1.58 / 1.64** | 133, 76% |
| TBond 2-4.5y | 1.26 / 0.88 | 1.55 / 1.20 | 63 |
| TBond 4.5-7.5y | 0.83 / 0.70 | 0.70 / 1.78 | 56 |
| TBond 7.5-10.5y | 0.25 / 0.21 | 0.72 / 0.27 | 14 |
| CBond all | 1.14 / 1.04 | **1.58 / 1.76** | 149, 77% |
| CBond 2-4.5y | 1.08 / 1.56 | 0.84 / 1.44 | 72 |
| CBond 4.5-7.5y | 0.61 / 0.56 | 1.37 / 1.70 | 40 |
| CBond 7.5-10.5y | 0.72 / 0.59 | 0.98 / 0.81 | 37 |

- Curve residual (C) beats the raw spread (A) at book level in both asset classes, in sample and in the holdout. This is where curve pricing earns its place.
- Every C bucket is positive in sample and in the holdout. Average pairwise P&L correlation 0.01-0.05. Max drawdown -74 (TBond) / -79 (CBond) in the same pooled units; 12 / 7 forced closes.
- Go: all six (asset class x maturity band) groups. TBond 7.5-10.5y is the weakest (14 trades) and is a watch item.

**Track A (`OFR{k}OTR-*`), 2 ranks x buckets** (IS / HO Sharpe, pooled):

| Group | A raw | B regression | D curve-adjusted |
|---|---|---|---|
| TBond (5Y, 10Y, 30Y) | 0.26 / 1.50 | -0.02 / 0.97 | 0.59 / 0.96 (5Y, 10Y only) |
| CBond (5Y, 10Y) | 1.03 / 1.79 | 1.50 / 0.02 | 1.13 / 2.03 |

- The regression (B) does NOT beat the raw spread (A) overall; in TBond 10Y and 30Y it is worse. B vs A therefore fails the plan's go test: the regression is not worth keeping.
- P&L by bucket, summed over k = 1, 2 (IS / HO): TBond 30Y A raw +85 / +263; TBond 10Y D +64 / +16 (A +41 / +20); TBond 5Y about zero or negative in all variants; CBond 10Y A +180 / +60, D +160 / +68; CBond 5Y small (+26..36 / about 0).
- Go: CBond 10Y, TBond 30Y, TBond 10Y (marginal). No-go: TBond 5Y, CBond 5Y.
- Few trades (4-17 per bucket variant), so treat as indicative.

**Not yet reported:** OTR/L short concentration, 30Y OTR-age profile, price/carry/cost split, and whether k = 2 adds at book level. Caveats: the pooled Sharpe adds instruments' P&L without a capital or margin constraint, and a bond's eligible run is chosen with today's data on which bonds were listed.

### Parameter test and per-instrument Sharpe (2026-12-19)

Why one instrument's Sharpe is low: it is in a position about 10% of days (about 3 trades in 3 years at a 9-day half-life), the T+1 fill loses about 40% of the gross P&L (same-day fills double the gross), and 0.25bp per side takes about a third of what is left. Judge the strategy on the book (`pair_book_summary`, shown above a pair instrument's backtest in the Backtest tab).

One-at-a-time parameter test on the point-in-time Track B book (Sharpe in sample / holdout, TBond | CBond; default = entry 2.0, exit 0.5, min hold 7, lookback 120, stop 3.0):

| Variant | TBond | CBond |
|---|---|---|
| default | 1.43 / 1.64 | 1.48 / 1.76 |
| entry 1.0 | 1.53 / 1.79 | 0.63 / 0.99 |
| entry 1.5 | 1.69 / 2.10 | 1.16 / 1.11 |
| entry 2.5 | 1.37 / 0.66 | 1.03 / 1.97 |
| exit 0 | 1.32 / 1.86 | 1.66 / 2.02 |
| exit 0.25 | 1.43 / 1.95 | 1.56 / 2.07 |
| exit 1.0 | 1.38 / 1.23 | 1.60 / 1.67 |
| min hold 2 | 1.54 / 1.53 | 1.59 / 1.78 |
| min hold 15 | 1.12 / 1.68 | 1.50 / 1.22 |
| lookback 60 | 1.64 / 1.26 | 1.07 / 1.67 |
| lookback 250 | 1.15 / 0.97 | 1.41 / 1.44 |
| no stop | 1.70 / 1.67 | 1.54 / 1.77 |

No variant improves both asset classes in both periods by more than noise (entry 1.5 helps TBond and hurts CBond; no stop and exit 0.25 are within about 0.1-0.3). Keep the default preset, no per-asset-class tuning.


**Naming (2026-12-19):** Track B instruments are `<bond>-HDG` (bond vs its liquid hedge, usually the OTR); the earlier `-L` is retired.


## Remaining reports and decisions (2026-12-19, later the same day)

Point-in-time Track B book and Track A go buckets, default preset, 0.25bp per side, T+1 (units: duration-scaled yield bp):

- **Hedge = OTR vs other (Track B):** 25 of 282 trades (9 TBond, 16 CBond) were hedged against an OTR; the rest against another liquid bond. Net P&L: TBond 44 (OTR) vs 567 (other), CBond 19 vs 714. So the OTR short is a small part of the book and borrow concentration on it is limited today.
- **Price / carry / cost:** TBond net 612 = price 914 minus cost 302; CBond net 733 = price 1096 minus cost 363. Cost takes about a third of the price P&L. Package carry (yield pickup of the long bond over the hedge, quarter-year, as % of notional, not duration-scaled) is now built into the pair backtest through `carry_roll_ts`. The earlier estimate of +5% / +16% of net multiplied by duration and was too high; the corrected size is about +1% (TBond) and +4% (CBond). Pair rows in the scanner still show carry/roll as 0.
- **Does k = 2 add (Track A, go buckets)?** TBond Sharpe 0.40 (k=1) to 0.69 (k=1+2), P&L 158 to 429; CBond Sharpe unchanged 1.11, P&L 114 to 229 (k1/k2 correlation 0.44 and 0.78). Keep k = 2.
- **30Y OTR-age profile (TBond):** 11 trades; the P&L is earned early in the OTR's life (0-30d: 5 trades, +179; 30-60d: 3, +50; 60-90d: 1, +117; 90d+: 2, -28). Too few trades to act on.
- **Short caps (built 2026-12-19, portfolio level as decided):** `web/tabs/risk/short_caps.py`, caps in `ShortCapConfig` (`settings/liquidity.py`, placeholders: short <= 0.5% of a bond's outstanding balance; one bond <= 40% of the book's total short). Checked on the whole book net per real bond (Beta + Alpha, OTR and hedge shorts together), shown as Tickets alerts, report-only. Open: the 40% share rule fires on today's CGB-only short book by design of the short substitution, so set it per tenor or raise it.
- **No Track A/B risk split** (decided): one book, same sizing.

## Remaining (final review 2026-12-19)

Everything in the plan is built. Left:
1. Role start date against your own issue/listing records (data check, only the user can do it).
2. Set the short-cap levels (placeholders) and decide whether the share rule is per tenor.
3. Known small gaps: scanner rows show carry/roll 0 for pair instruments (the backtest includes carry); the candidate table has no `b` column because Track A has no regression (hedge ratio 1); `{btype}-turnover.pkl` is written by the pair builder when the database is present, not by `calibrate_otr_ofr`; k = 3 not built (decided).
4. Commit: second batch and carry are pushed (0d41009); turnover panel and short caps are not yet. The `../input` pair rows were refreshed by EOD on 2026-12-19.

## New-Issue Event book (2026-12-19)

Backtest tab > Portfolio > `Default: New-Issue Event book (OTRNIB)` (`web/tabs/alpha/backtest/new_issue_book.py`). OTRNIB is a calendar event, so the original data-dependent rules (cohort percentile <= 60, lag gate, T+1) were anti-selective: they skipped the first days and entered after the premium (80 episodes, 16 trades, gross -12bp, net -20bp, t = -2.9). Results over 80 episodes, 0.25bp per side:

| Rule | Net bp | Avg bp | Win | t | Avg first / second half |
|---|---|---|---|---|---|
| Event day: fill at the first quoted close, hold 5d (headline) | +74 | 0.93 | 74% | 3.9 | 1.55 / 0.31 |
| Event day, T+1 fill, hold 5d | +7 | 0.09 | 40% | 0.8 | 0.06 / 0.12 |
| Original gated T+1, hold to day 90 | -20 | -1.25 | 25% | -2.9 | -0.55 / -1.95 |

Gross per trade is 1.43bp with a same-day fill, so break-even is 0.72bp per side. Gross is flat from a 5-day to a 90-day hold; exits of 1-3 days are worse. By bucket all five go positive (0.8-1.2bp); the edge is concentrated in 2022-24 (t 5.8 in the first 40 trades, t 0.8 in the last 40; 2025 is -0.2bp). It depends on one assumption: that the first quoted close is executable. Not tested (no intraday or when-issued data).
