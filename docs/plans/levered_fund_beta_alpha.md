# Beta + Alpha for a levered fund (hedge-fund / private product mode)

Status: **plan only, not implemented.** Diagnostic run 2026-12-24 on that day's saved books; no code
or `../input` file was changed. Complements `portfolio_construction_beta_alpha.md` (how the two books
combine today) and `beta_book_exposure_vs_capital.md` (risk vs capital in the beta backtest).

---

## 1. Why

The platform sizes the two books as an unlevered asset manager would:

- **Beta** holds cash bonds fully paid (`Capital (CNY)` = notional). Futures and swaps are hedge-only
  (memory: *beta book is unlevered*).
- **Alpha** is sized on a DV01-proxy *margin* (`estimate_margin_mm`, ~1.5% of notional). The Portfolio
  Summary then turns "alpha margin share" into notional with `w = ms × util / margin_ratio`.

A levered fund (private product, hedge fund) works under different limits:

1. **Balance sheet is capped.** Total assets / net assets ≤ **200%** for a private or closed-end product,
   140% for an open-ended public fund (asset-management rules). Repo-financed cash bonds count as assets.
   Futures and IRS count only through margin (to confirm with compliance).
2. **Capital is the haircut, not the notional.** A repo-financed bond ties up haircut × notional of equity.
3. **Funding is a cost per collateral type.** CGB funds near R007/FR007; credit funds wider, or not at all.
4. **Shorts need borrowed bonds.** Bond lending must be collateralised, usually by pledging the longs,
   which encumbers them.

So the question for a levered fund is "return per unit of **balance sheet** and per unit of
**equity**", under the cap. Return per unit of notional is not the right measure.

## 2. Diagnostic (2026-12-24, NAV = 10 bn, Portfolio Summary default)

Inputs: `beta_book_positions.parquet` (Risk tickets, 09:46), `summary_alpha_portfolio.parquet`
(alpha snapshot, 06:53), `alpha_portfolio_backtest_pooled.pkl`, yields and FR007 from
`database-px.pkl`. FR007 = 1.29%.

Illustrative financing terms for a non-bank fund. **These are assumptions; replace them with real
counterparty terms:**

| Collateral | Haircut | Funding = FR007 + |
|---|---|---|
| CGB | 2% | 10 bp |
| CDB | 5% | 10 bp |
| LGB | **100% (user, 2026-12-27): not financeable, full capital** | n/a |
| NCD | **100% (user, 2026-12-27): not financeable, full capital** | n/a |
| MTN | **100% (user, 2026-12-27): not financeable, full capital** | n/a |
| Futures margin | TS 0.5%, TF 1.2%, T 2%, TL 3.5% | — |

### 2.1 Beta book: funded carry

ROE if levered = f + (y − f) / haircut. This is carry only, with no roll-down or price moves.

**Correction 2026-12-27:** LGB, NCD and MTN carry a 100% haircut, so they cannot be levered. The
"ROE repo-levered" and "Funding" columns below, and the funding-spread rows, were computed with the old
10/10/25% assumption and **do not apply to these three**. For them ROE = yield (the "fully paid" column),
the benchmark is FR007 cash, and the funded-carry gate is the plain FR007 gate. Only CGB (2%) and CDB (5%)
can still be levered.

| Asset | Notional MM | Yield | Funding | Carry vs funding | ROE fully paid | ROE repo-levered |
|---|---|---|---|---|---|---|
| NCD1Y | 2,770 | 1.39% | 1.49% | **−10.5 bp** | 1.39% | **0.44%** |
| MTN1Y | 1,510 | 1.44% | 1.69% | **−24.6 bp** | 1.44% | **0.71%** |
| MTN2Y | 1,250 | 1.59% | 1.69% | **−10.4 bp** | 1.59% | 1.28% |
| MTN3Y | 50 | 1.64% | 1.69% | −5.0 bp | 1.64% | 1.49% |
| LGB10Y | 1,320 | 1.62% | 1.44% | +17.9 bp | 1.62% | 3.23% |
| CDB10Y | 80 | 1.62% | 1.39% | +22.8 bp | 1.62% | 5.96% |
| CN10Y | 500 | 1.54% | 1.39% | +14.7 bp | 1.54% | 8.73% |
| CN20Y | 90 | 1.95% | 1.39% | +56.0 bp | 1.95% | 29.4% |
| CN30Y | −60 (short) | | | | | |

- **74% of the beta book (NCD + MTN, 5.6 bn) earns less than its funding cost today.** Leverage
  *lowers* its return. In a levered fund this sleeve is held fully paid, or not held at all. That is the
  short-end carry gate applied to funding cost instead of FR007.
- Only LGB 10Y, CDB 10Y and CGB have positive funded carry. CGB duration is the cheapest to lever, but
  futures do it with no balance sheet.
- The beta book uses 7.57 bn of equity fully paid. With LGB/NCD/MTN at 100%, repo-financing helps only
  CGB and CDB (~0.67 bn of notional); the other ~6.9 bn stays fully paid, so beta equity is still about
  6.9 bn (69% of NAV), not 1.13 bn. DV01 is 2.40 bp of NAV per bp.

### 2.2 Alpha book: what the margin model hides

The 7 spread trades in today's snapshot are DV01-neutral **cash-bond** trades. One is an IRS swap
spread. The long side of the bonds is the half of bond notional; that split is approximate.

| | MM |
|---|---|
| Long cash bonds (on balance sheet) | **19,680** |
| Short bonds (must be borrowed) | **19,680** |
| IRS notional (off balance sheet) | 37,119 |
| Equity, current DV01-margin model | 1,958 |
| Equity, repo haircut on longs + swap IM | 907 |

The pooled alpha backtest earns Sharpe 2.73, ROA 0.13% a year on gross notional, and ROE 8.8% a year
on model margin.

### 2.3 Balance sheet against the 200% cap

| Case | Gross assets | / NAV |
|---|---|---|
| A. As modelled now (beta fully paid, alpha on margin) | 27,250 MM | **2.72× — over the cap** |
| B. Beta CGB moved to futures, credit still cash | 26,660 MM | 2.67× — over the cap |
| Alpha alone | 19,680 MM | 1.97× |

### 2.4 Equity used

| Case | Equity | % NAV |
|---|---|---|
| Now (beta fully paid + alpha model margin) | 9,528 MM | 95% |
| Beta and alpha longs repo-financed | 2,034 MM | 20% |
| Beta rates via futures, credit repo, alpha repo | 2,037 MM | 20% |

### 2.5 What the diagnostic says

1. **Today's combined book is not feasible for a 200%-capped product.** The alpha bond spreads alone put
   about 2× NAV of long cash bonds on balance sheet. They also need 19.7 bn of borrowed bonds. The margin
   model counts neither.
2. **~~Equity is not the binding constraint.~~ Revised 2026-12-27:** the 20% equity figure assumed repo
   on LGB/NCD/MTN. At 100% haircut, every LGB/NCD/MTN long is fully paid, so for those lines equity binds
   as in the unlevered book, and the balance sheet cap binds only for CGB/CDB. Equity use in §2.4 and the
   alpha rows (907 MM, 2,034 MM, 2,037 MM) are understated. Redo with the leg split before relying on
   them: any alpha trade with an LGB or NCD long leg (LGBCGB-*, NCDRepo7d-*) needs full notional.
3. **The beta credit sleeve is negative carry after funding.** NCD and MTN should not be levered at
   today's spreads. A levered fund's beta book would be mostly rates via futures and IRS, plus a small
   funded LGB/CDB carry sleeve.
4. **Alpha trades differ a lot in balance-sheet cost.** IRS swap spreads use almost no balance sheet.
   CGB legs could be done with futures (TS/TF/T/TL). CDB and LGB curve trades have no futures, so they
   consume balance sheet. CDB-1s2s5s alone puts 7 bn of long bonds on balance sheet.

## 3. Target design

### 3.1 One capital base: NAV, with three constraints per position

| Resource | Cash bond (repo) | Short bond | Bond future | IRS |
|---|---|---|---|---|
| Equity | haircut × N | borrow collateral, or 0 if longs are pledged | margin × N | IM |
| Balance sheet (cap) | N | 0 (borrowed), but encumbers collateral | 0* | 0* |
| Funding cost | repo for that collateral | borrow fee | implicit in the basis | none |

\* to confirm how compliance counts derivatives against the 200% cap.

### 3.2 Beta book (levered mode)

- Duration and curve exposure through **futures** (TS/TF/T/TL) and **FR007 IRS** as the main
  instruments, not hedges. The factor-model targets (IRDL/IRSL/IRCV.CN) map to DV01 per tenor, filled
  with the instrument that has the lowest balance-sheet and equity cost.
- Spread and carry beta (CRDL/CRSL) in cash bonds **only where funded carry > margin**:
  yield − (FR007 + collateral spread) − haircut × cost of equity.
- LGB, NCD and MTN: **fully paid only (100% haircut, user 2026-12-27)**, size-capped, gated on FR007
  carry. No leverage on these three; leverage comes from CGB/CDB cash, futures and IRS.
- Sized to a **NAV volatility target**, not to a notional.

### 3.3 Alpha book (levered mode)

- Keep the pooled risk parity with the 20% swap budget.
- Each trade carries a **balance-sheet cost**: long cash-bond notional, after swapping CGB legs to
  futures where a deliverable contract exists. Rank and size trades on return per unit of balance sheet,
  as well as on risk.
- Bond borrow availability and cost per short leg (the borrow book in `../input/inventory` is a
  starting point).

### 3.4 Combination

Replace the single "alpha margin share" slider with an allocation that solves:

- maximise Sharpe on NAV
- subject to:
  - NAV vol ≤ target
  - gross assets / NAV ≤ 2.0
  - equity used ≤ ~70% of NAV (buffer for haircut and margin calls)
  - DV01 / NAV ≤ limit
  - liquidity: days to unwind under LGB / credit rules ≤ limit

### 3.5 Stress tests

Each should run without a forced sale:

- repo +150 bp for 2 weeks
- haircuts × 2
- futures margin raised
- LGB and credit bid-offer × 3
- borrow recalled on the largest short legs

## 4. Implementation steps (one at a time)

1. **Capital-charge table** (`settings/`, new): per collateral type, give haircut, funding spread,
   whether it counts toward the cap, and futures and IRS margin. Every number has a source and a date.
   Start from the §2 assumptions and replace them with real counterparty terms.
2. **Read-only diagnostic panel** in Risk > Books: the §2 tables, live from the saved books (gross
   assets / NAV, equity used, funded carry per beta line, balance sheet per alpha trade). No sizing
   changes.
3. **Funded carry in the beta optimiser**: replace the FR007 hurdle in the carry gate with
   FR007 + collateral spread. Add a `levered` mode flag; the default stays unlevered.
4. **Futures/IRS as beta instruments** in levered mode: a DV01 map from factor targets to TS/TF/T/TL and
   FR007 IRS, with the CTD/basis carry from the futures desk and `tl_cash_carry_basis_trading.md`.
5. **Alpha leg substitution and balance-sheet cost**: CGB legs → futures where deliverable; a
   balance-sheet column per trade; a borrow check on short legs.
6. **Combination under constraints**: replace `alpha_margin_share` with the §3.4 allocation, and show
   which constraint binds.
7. **Backtest in levered mode**: daily funding cost on the financed part, haircut equity, and the
   leverage cap enforced each day. Compare with the unlevered book over the same window, and include
   2025–26 (memory: holdout validation).
8. **Stress panel** (§3.5).

## 5. Open questions (need the user / counterparties)

- LGB/NCD/MTN haircut is fixed at 100% (user). Real haircuts and funding spreads for CGB/CDB by counterparty. Does the fund have interbank access,
  or only exchange repo with standard-bond conversion ratios?
- How compliance counts futures and IRS against the 200% cap (margin, or notional exposure?).
- Bond borrow: available size, fee, and collateral terms for CDB/LGB/CGB short legs.
- Target NAV volatility and maximum drawdown for the levered product.
- Whether MTN/NCD stay in the levered book at all, or only in an unlevered mandate. At 100% they are
  not a balance-sheet issue but a capital one: the 4 NCDRepo7d long legs (§7) now cost full notional.

## 6. Caveats on the diagnostic

- Financing terms are illustrative. ROE figures move a lot with haircut and spread.
- Alpha long/short split is approximated as half of each trade's bond notional (DV01-neutral).
  The exact split needs leg signs.
- Carry figures are yield minus funding only: no roll-down, no price risk, no cost of equity.
- Two beta snapshots exist: Risk tickets 09:46 (used here, includes MTN 2.8 bn) and the Portfolio run
  06:47 (no MTN, LGB 2.4 bn, NCD 2.9 bn). The conclusions hold for both, since NCD alone is negative
  funded carry and the alpha balance sheet dominates.

---

## 7. Alpha vol per unit of notional is tiny: the leverage problem

### 7.1 The problem

The pooled alpha backtest (`alpha_portfolio_backtest_pooled.pkl`) in 2026: return 0.092% and vol
0.027% per unit of gross notional, Sharpe 3.4. On model margin that is 6.1% return and 1.8% vol.

At 10 bn NAV the backtested book is 133 bn gross notional (13× NAV) and gave 36 MM of P&L vol in 2026,
which is **0.36% of NAV**. Getting 1% NAV vol from alpha alone needs about 370 bn notional
(**37× NAV**). About 60% of it is cash-bond spreads, so the long legs alone would be about 11× NAV
against the 2× cap. That is not feasible.

### 7.2 Risk per unit of balance sheet, per name (read-only ranking, 2026-12-24)

Method:
- Each of the 43 pooled names is re-run through `run_instrument_backtest` with lookback 2520.
- Its P&L is scaled by weight × 132.7 bn. The sum matches the saved pooled book: daily correlation
  0.986, total 1,855 vs 1,763 MM.
- Balance sheet (BS) = long cash-bond notional. Legs are DV01-neutral, using standard durations per
  tenor, and the figure is averaged over BUY and SELL, because mean reversion trades both sides.
  Borrow = short cash-bond notional, the same size.
- Bond-vs-swap names (`XRepo7d-T`) put one bond leg on BS half the time. Swap spreads use no BS.

By group, at the pooled size (2 bn model margin):

| Group | Weight | BS | Borrow | P&L / yr (full) | Vol / yr | P&L 2026 | P&L per bn BS |
|---|---|---|---|---|---|---|---|
| Cross-tenor (CGB/CDB curve, flies) | 15% | 29.3 bn | 29.3 bn | 116 MM | 144 MM | 70 MM | **4.0 MM** |
| Cross-product (bond-bond, bond-swap) | 46% | 33.8 bn | 33.8 bn | 55 MM | 96 MM | 57 MM | 1.6 MM |
| Swap spreads | 39% | 0 | 0 | 15 MM | 50 MM | 26 MM | n/a (margin only) |
| **Book** | | **63.1 bn (6.3× NAV)** | 63.1 bn | | 67 MM (0.67% NAV) | | |

Names (selected), P&L per bn of BS per year:

| Most efficient | MM per bn BS | Least efficient | MM per bn BS |
|---|---|---|---|
| LGBCGB-30y | 12.7 | NCDRepo7d-1y | 0.42 |
| CGB-2s5s10s | 7.2 | NCDRepo7d-3m | 0.53 |
| CDB-2s5s10s | 6.6 | NCDRepo7d-6m | 0.59 |
| CDB-1s2s5s | 6.0 | NCDRepo7d-9m | 0.61 |
| CGB-5s10s20s | 5.5 | CGBRepo7d-5y | 1.45 |
| CDB-5s10s | 5.3 | CGB-10s20s | 1.63 |

- **The four NCDRepo7d names are 30% of the pooled weight and 18.4 bn of BS (29% of the book's), for
  about 10 MM a year.** Their DV01 per unit of notional is tiny, so risk parity gives them the most
  notional. They are also hard to run short: NCD can hardly be borrowed.
- Cross-tenor curve trades and flies earn about 2.5× more per unit of BS than cross-product trades.
- Swap spreads need no BS but have the weakest Sharpe (0.04–0.65 per name).

### 7.3 What fits in 1× NAV of balance sheet (10 bn)

Chosen names are scaled by one factor k so their BS = 10 bn. Swaps are scaled by the same k, which
understates them: they are margin-bound, not BS-bound.

| Variant | k | NAV vol | NAV return | Sharpe | 2026 vol |
|---|---|---|---|---|---|
| A. Whole pooled book, scaled down | 0.16 | 0.11% | 0.29% | 2.76 | 0.07% |
| B. Top 75% bond names by P&L/BS + swaps | 0.26 | 0.16% | 0.43% | 2.67 | 0.09% |
| B. Top 50% by P&L/BS + swaps | 0.46 | 0.26% | 0.56% | 2.20 | 0.14% |
| B. Top 25% by P&L/BS + swaps | 1.06 | 0.42% | 0.79% | 1.87 | 0.25% |
| C. Top 50% by **risk**/BS + swaps (no P&L in the ranking) | 0.60 | 0.30% | 0.58% | 1.95 | 0.18% |
| D. Swaps only, at pooled size (no BS) | 1.00 | 0.21% | 0.15% | 0.73 | 0.18% |

**Reading:** with cash bonds, 1× NAV of balance sheet supports about **0.3–0.4% of NAV vol** from alpha,
and 0.6–0.8% a year of return. It does not support 1%.

The B rows rank on in-sample P&L, so they are biased upward. Row C, which ranks on risk only, is the
fairer estimate.

### 7.4 How to deal with it (in this order)

1. **Make balance sheet a cost in the alpha allocation** (extends step 5). Rank and size on return and
   risk per unit of BS, not risk parity on notional. In levered mode, drop or cap the NCDRepo7d names
   first: high BS, low P&L, short side not borrowable. Favour curve trades and flies.
2. **Target vol for the fund, not for alpha.** Fund vol comes from beta duration in futures and IRS
   (margin only). Alpha is sized by its BS budget and judged by how much it raises fund Sharpe. At
   Sharpe about 2–3, 0.3% of NAV vol adds about 0.6–0.9% a year.
3. **Size on stress, not realised vol.** A vol of 0.03% per unit of notional hides tail risk. At high
   leverage, borrow fees, funding-spread errors and basis blowouts dominate:
   - 5 bp borrow on 20 bn of shorts is about 10 MM a year.
   - The limit: worst 10-day spread move × 2 must stay under X% of NAV, per group.
4. **Move capacity into derivatives where the edge survives:**
   - CGB curve and fly legs into TS/TF/T/TL inter-contract spreads.
   - IRS curve trades.
   - Futures basis.

   Re-test each substitute on its own instruments first. The swap spreads' weak standalone Sharpe is a
   warning that the edge may not carry over.
5. **Put the cash-bond relative-value book where the balance sheet is** (bank, insurance or broker
   proprietary capital). A capped fund carries the derivatives subset plus beta. If the product must hold
   cash spreads, plan on about 0.2–0.4% of NAV vol from alpha.

### 7.5 Caveats on the ranking

- Legs use standard durations per tenor and an average of both directions, not the actual
  per-trade leg signs over time.
- Each name is ranked on its full-history P&L, so the selection is in-sample (§7.3 B rows).
- 43 names, one universe, one set of saved params. The NCDRepo7d result is large enough not to depend
  on these details; the order within the middle of the list could change.
- The script was a one-off in the session scratchpad and is not kept in the repo.

---

## 8. Hedge-fund mode: Sharpe and a 5% return target (2026-12-27)

Replaces a first rough estimate that scaled the whole beta book. That was wrong: about 75% of beta's
return is the credit sleeve, which a levered fund cannot lever (100% haircut on LGB/NCD/MTN).

### 8.1 Method (one-off, scratchpad; no repo or `../input` file changed)

- **Beta, rates only:** the Portfolio backtest (`run_historical_allocation`, factor scaling,
  2021-01-04 to 2026-12-24, 10 bn) re-run with the credit factors removed (IRDL/IRSL/IRCV.CN only). Cache
  write disabled. Its excess over FR007 cash is taken as the futures/IRS version of the same risk, scaled
  by s. At s = 1: DV01 4.5 MM per bp (4.5 bp of NAV), gross 5.6 bn, futures margin about 140 MM.
- **Alpha:** each of the 43 pooled names re-run with `run_instrument_backtest` (lookback 2520). The
  weighted sum matches the saved pooled book (daily correlation 0.986). Every leg is charged:
  - long cash bonds: haircut as capital (CGB 2%, CDB 5%, LGB/NCD/MTN 100%), the financed part
    (1 − haircut) against the cap, plus repo at FR007 + 10 bp;
  - IRS initial margin from `estimate_margin_mm`;
  - CGB 2/5/10/30Y legs moved to TS/TF/T/TL, in the futures variant (margin 0.5/1.2/2/3.5%);
  - legs DV01-neutral, both directions averaged, and used only on days the name is in a trade.
- **Hedge-fund limits:** capital (haircuts + margins, beta included) ≤ 70% of NAV, and
  (NAV + repo borrowing) / NAV ≤ 2.0, both at the 95th percentile of daily use. Derivatives count by
  margin only. Alpha scale k is set to the largest value both limits allow.
- **Rule-based name cut, no P&L ranking:** names with an LGB, NCD or MTN leg are dropped (9 names, 36% of
  pooled weight). NCD/MTN shorts cannot be borrowed, and their long legs need full capital.

### 8.2 Results (Sharpe on excess over FR007; full sample 2021-26, holdout 2025-26)

| Book | Return | Excess | Vol | Sharpe | Max DD | Sharpe 2025-26 |
|---|---|---|---|---|---|---|
| Platform today: beta credit+rates fully paid, alpha 20% margin share (119 bn notional) | 4.9% | 2.9% | 0.9% | **3.22** | −0.9% | 2.48 |
| Beta credit+rates, alone | 3.4% | 1.4% | 0.7% | 1.96 | −1.3% | 1.02 |
| Beta rates only, alone (s = 1) | 3.5% | 1.6% | 1.2% | 1.28 | −1.2% | 0.99 |
| Alpha, hedge-fund rules, CGB legs in futures (k = 0.62, alone) | 2.8% | 0.8% | 0.4% | 2.20 | −0.2% | 1.81 |
| **Hedge fund at 5%: rates beta s = 1.85 + alpha k = 0.62** | 5.6% | 3.7% | 2.3% | **1.59** | −2.3% | |
| Same 5% target judged on 2025-26 only: s = 2.7 | 5.3% | 3.7% | 3.2% | | −3.5% | **1.16** |

Alpha capacity (at k = 1, the pooled size):

| Alpha variant | p95 capital | p95 financed | Binding limit | k | Alpha excess on NAV |
|---|---|---|---|---|---|
| All 43 names, cash bonds | 20.9 bn | 24.2 bn | capital (NCD at 100%) | 0.34 | 0.62% |
| Drop LGB/NCD/MTN names, cash bonds | 1.0 bn | 22.4 bn | leverage cap | 0.45 | 0.57% |
| Drop LGB/NCD/MTN names, CGB legs in futures | 1.1 bn | 16.2 bn | leverage cap | 0.62 | 0.81% |

### 8.3 Reading

1. **Sharpe roughly halves: 3.2 → 1.6 (holdout 2.5 → 1.2).** Three causes, in order:
   - the credit sleeve goes, and it was the high-Sharpe beta (1.96 vs 1.28 for rates);
   - alpha shrinks from 119 bn notional to about 53 bn (k 0.62 × 64% of the weight × 133 bn), so its
     excess falls from about 1.6% to 0.8% of NAV;
   - **the return has to come from levering the weakest part:** rates beta at Sharpe 1.3 (1.0 in
     2025-26). The more s grows, the closer book Sharpe gets to rates beta's own.
2. **5% is reachable under margin-only counting.** It needs rates DV01 of about **8 bp of NAV per bp**,
   about 1.9× today's rates book, at vol 2.3% and max DD 2.3%. On 2025-26 performance it needs about
   12 bp of NAV per bp, vol 3.2% and DD 3.5%.
3. **Margin is not what binds:** capital use at 5% is about 9% of NAV (beta margin 0.26 bn + alpha
   0.65 bn). The 200% asset cap binds on alpha's financed long bonds. Rates beta is limited only by how
   much risk you accept.
4. **10% (§1) is a stretch:** it needs s ≈ 5 (DV01 about 23 bp of NAV per bp), vol about 6% and DD
   about 7%. On 2025-26 performance, s ≈ 7 and vol about 8%, at Sharpe about 1.1-1.4.

### 8.4 Caveats

- **Futures counted by notional:** at s = 1.85 that is 10.4 bn plus 10 bn of alpha repo, over the cap.
  Then 5% is not reachable with this alpha size: alpha would have to give up the room.
- **Short-sale proceeds:** they are assumed not to count as assets. If they do, alpha room roughly halves.
- **Futures implementation:** the rates beta backtest trades cash bonds. Basis, roll, CTD switches and
  1Y CGB (no future) are not modelled. Linear scaling ignores impact costs at 2-3× size.
- **Leg approximations:** legs use standard durations and an average of both directions. IRS margin is
  the platform proxy. The holdout is only 2 years.
- **Rates beta edge:** it is the IRDL trend floor (memory: CN book audit). It is the one strategy the
  fund would be levering, so its robustness is the real question.

Script: `levered.py`, plus `run_beta.py` and `run_alpha.py`, in the session scratchpad (not kept in the repo).


today's note:
Inspect funding and leverage

Inspect portfolio and tickets

Read skill [python-fact-grounded-coding](file:///c%3A/Users/cmbc/.vscode/extensions/ms-python.vscode-pylance-2026.4.1/skills/python-fact-grounded-coding/SKILL.md?vscodeLinkType%3Dskill)

Read memory [](file:///c%3A/Users/cmbc/AppData/Roaming/Code/User/workspaceStorage/e2db4b68b86219987cee91bc684b4281/GitHub.copilot-chat/memory-tool/memories/repo/atlasnexus-runtime.md)

Read memory [](file:///c%3A/Users/cmbc/AppData/Roaming/Code/User/workspaceStorage/e2db4b68b86219987cee91bc684b4281/GitHub.copilot-chat/memory-tool/memories/repo/python-env.md)

Searched codebase for "portfolio summary risk tickets inventory collateral borrows currency FX cross currency hedge onshore offshore switch costs execution", no results

Searched codebase for "beta alpha portfolio optimization risk funding cost capital leverage repo financing foreign exchange FX margin carry budget parameters", no results

Searched for regex `collateral|borrow(s|ing)?|inventory|onshore|offshore|cross.currency|hedge|FX|forex` (`**/{web,portfolio,multiasset,engine,settings}/**`), 200 results

Searched for files matching `**/*{risk,ticket,portfolio,collateral,borrow,currency,hedge}*`, 43 matches

Read memory [](file:///c%3A/Users/cmbc/AppData/Roaming/Code/User/workspaceStorage/e2db4b68b86219987cee91bc684b4281/GitHub.copilot-chat/memory-tool/memories/repo/atlasnexus-runtime.md)

Searched for regex `funding|financ|leverage|\brepo\b|margin|capital|\bfx\b|currency|exchange.rate` (`**/multiasset/**`), 200 results

Searched for regex `funding|financ|leverage|\brepo\b|margin|capital|\bfx\b|currency|exchange.rate` (`**/web/tabs/alpha/**`), 200 results

Searched for regex `funding|financ|leverage|\brepo\b|margin|capital|\bfx\b|currency|exchange.rate` (`**/web/tabs/beta/**`), 200 results

Searched for regex `funding|financ|leverage|\brepo\b|margin|capital|\bfx\b|currency|exchange.rate` (`**/web/tabs/risk/**`), 200 results

Searched for regex `funding|financ|leverage|\brepo\b|margin|capital|\bfx\b|currency|exchange.rate` (`**/portfolio/**`), no results

Searched for regex `funding|financ|leverage|\brepo\b|margin|capital|\bfx\b|currency|exchange.rate` (`**/settings/**`), 25 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk)

Searched for regex `onshore|offshore|CNH|CNY.?CNH|cross.currency|cross currency|currency swap|CCS|FXSWAP`, 20 results

Searched for regex `^def |^class |fx_hedge|borrow|collateral|ticket|risk_figures` (`**/web/tabs/risk/*.py`), 200 results

Searched for regex `fxcurve|FXSWAP|fx_curve|FX_CURVE|FXDL|cross.currency` (`**/{data,multiasset,settings,factors,web}/**`), 130 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book)

Searched for files matching `**/*financ*.py`, no matches

Searched for files matching `**/*funding*.py`, 2 matches

Searched for files matching `**/*optimizer*.py`, 2 matches

Searched for regex `^(class |    [A-Z_]*(FUND|CAPITAL|LEVERAGE|MARGIN|BORROW|REPO|FX|DV01|SHORT)[A-Z_]*\s*=)|FUNDING|BORROW|REPO|LEVERAGE|CAPITAL|MARGIN` (`**/multiasset/config.py`), 46 results

Searched for regex `^(def |class )|financing|funding|repo_leverage|margin_rate|capital|netted_trs` (`**/web/tabs/alpha/callbacks/portfolio.py`), 124 results

Searched for regex `funding|financing|margin|capital|borrow|repo|leverage|\bfx\b` (`**/web/tabs/alpha/backtest/*.py`), 137 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/funding.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/fx.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/capital.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/config.py#120-120), lines 120 to 300

Read [](file:///d%3A/AtlasNexus/bin-v4.0/settings/general.py#105-105), lines 105 to 142

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/hedge_instruments.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/callbacks/portfolio.py#1-1), lines 1 to 265

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/data/duration.py#1-1), lines 1 to 300

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/fx.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/funding.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/actual_dv01.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/borrow.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/short_substitution.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/risk_loader.py#160-160), lines 160 to 245

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/callbacks/portfolio_run/_fx_hedge.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/tickets.py)

Searched for regex `funding_cost|financing_cost|TRS_SPREAD|trs_spread|funding_hurdle|funding_bp|financing_bp|repo_rate` (`**/web/tabs/alpha/**`), no results

Searched for regex `funding_cost|financing_cost|TRS_SPREAD|trs_spread|funding_hurdle|funding_bp|financing_bp|repo_rate` (`**/curves/**`), 8 results

Searched for regex `^(def |class )|_IRDL_FUNDING|funding_cost|load_funding_rate` (`**/multiasset/factor_backtest.py`), 47 results

Searched for regex `^(def |class )|funding|capital|dv01|leverage|\bfx\b` (`**/multiasset/factor_optimizer.py`), 103 results

Searched for regex `funding|financ|leverage|capital|margin|\bfx\b|\brepo\b` (`**/web/tabs/beta/callbacks/portfolio_run/**`), 150 results

Searched for regex `funding|financ|capital|margin|alpha_margin_share|\bfx\b` (`**/web/tabs/risk/*combo*.py`), no results

Searched for regex `ALPHA_TRS_SPREAD_BP|ALPHA_CARRY_GATE_ENABLED|BORROW_COST` (`**/*.py`), 100 results

Searched for regex `^def |short_sub|executable|net_pos|gross_pos|capital|fx|FX` (`**/web/tabs/risk/dashboard.py`), 62 results

Searched for regex `^def |risk_figures|build_risk_positions|actual_grid|executable|short_sub|Gross|Net` (`**/web/tabs/risk/{callbacks,charts,layout}.py`), 130 results

Searched for regex `fx_hedge_ticket|fx_ticket|fx_overlay|benchmark_hurdle_daily|short_bond_borrow_cost_daily` (`**/{multiasset,web}/**`), no results

Searched for regex `FXSWAP|fxswap|fx-swap|macro-px|MacroConfig|FX[ _]*=` (`**/{data,curves,settings,scripts,multiasset}/**`), 16 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/tickets_page.py#208-208), lines 208 to 410

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/inventory_files.py#1-1), lines 1 to 75

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/factor_backtest.py#135-135), lines 135 to 245

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/retrieve.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/callbacks/portfolio.py#580-580), lines 580 to 1010

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/factor_backtest.py#136-136), lines 136 to 315

Read [](file:///d%3A/AtlasNexus/bin-v4.0/curves/calibration/tenor_carry.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/curves/generators/stat.py#1080-1080), lines 1080 to 1155

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/callbacks/backtest_state.py#30-30), lines 30 to 105

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/callbacks/backtest_tab.py#1435-1435), lines 1435 to 1590

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/callbacks/backtest_tab.py#1690-1690), lines 1690 to 1900

Searched for regex `fx_hedge_ticket|fx_ticket|fx_overlay|benchmark_hurdle_daily|short_bond_borrow_cost_daily`, 49 results

Searched for regex `MacroConfig|FXSWAP|fxswap|MacroTicker|MacroSymbol`, 5 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/tickets_page.py#1-1), lines 1 to 48

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/config.py#190-190), lines 190 to 245

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/data.py#390-390), lines 390 to 585

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/data.py#350-350), lines 350 to 430

Read [](file:///d%3A/AtlasNexus/bin-v4.0/settings/wind.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/dashboard.py#53-53), lines 53 to 205

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/dashboard.py#385-385), lines 385 to 495

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/layouts/portfolio.py#305-305), lines 305 to 345

Searched for regex `USDCNY.IB|FXSWAP|fxswap|fxswap|FXSwap`, 13 results

Searched for regex `SHORT_BOND_BORROW_COST_BP|SWAP.*COST|TRANSACTION_COST|SLIPPAGE|BORROW_COST` (`**/{multiasset,settings}/**`), 6 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/data.py#430-430), lines 430 to 562

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/holdings_ledger.py#1-1), lines 1 to 34

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/inventory_files.py#595-595), lines 595 to 658

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/tickets_page.py#490-490), lines 490 to 577

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/callbacks/backtest_hist/orchestrator.py#670-670), lines 670 to 740

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/callbacks/portfolio_run/register.py#235-235), lines 235 to 270

Searched for regex `funding|financ|borrow|FR007|margin|capital` (`**/web/tabs/alpha/callbacks/backtest_tab.py`), 108 results

Searched for regex `alpha_margin_share|summary-combo-total-capital|cash_benchmark|funding_hurdle` (`**/web/**`), 38 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/callbacks/backtest_hist/orchestrator.py#560-560), lines 560 to 710

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/borrow.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/pnl.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/callbacks/scan_callbacks.py#835-835), lines 835 to 900

Read [](file:///d%3A/AtlasNexus/bin-v4.0/settings/fixed_income.py#88-88), lines 88 to 115

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/layouts.py#398-398), lines 398 to 420

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/tickets_page.py#38-38), lines 38 to 70

Searched for regex `compute_turnover_and_tx_cost|TX_COST|TRANSACTION_COST|TX_COST_BPS|transaction.cost|fx.*cost`, 80 results

Searched for regex `macro-px.pkl|Macro.*TICKER|MACRO_TICKERS|MACRO_SYMBOLS|retrieveMacro` (`**/{factors,data}/**`), 6 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/config.py#255-255), lines 255 to 286

Read [](file:///d%3A/AtlasNexus/bin-v4.0/factors/config/__init__.py#465-465), lines 465 to 535

Read [](file:///d%3A/AtlasNexus/bin-v4.0/curves/utils/loader.py#100-100), lines 100 to 160

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/inventory_files.py#35-35), lines 35 to 65

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/layouts.py#515-515), lines 515 to 570

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/callbacks/backtest_hist/orchestrator.py#785-785), lines 785 to 835

Searched for regex `funding|financ|borrow|\brepo\b` (`**/web/tabs/risk/books/combination.py`), 5 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/books/combination.py#1-1), lines 1 to 100

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/books/combination.py#245-245), lines 245 to 425

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/charts.py#370-370), lines 370 to 445

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/callbacks/portfolio_run/_run_analysis.py#247-247), lines 247 to 330

Searched for regex `def compute_turnover_and_tx_cost|TX_COST_BP|fx_ov.net_forward` (`**/web/tabs/beta/callbacks/backtest_hist/**`), 11 results

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/config.py#246-246), lines 246 to 255

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/book/hedge_instruments.py#1-1), lines 1 to 90

Read [](file:///d%3A/AtlasNexus/bin-v4.0/factors/utils/retrieve.py#38-38), lines 38 to 66

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/short_caps.py)

Read [](file:///d%3A/AtlasNexus/bin-v4.0/settings/liquidity.py#130-130), lines 130 to 142

Searched for regex `FXDL|FX exposure|currency exposure|foreign exchange|fx_hedge|fx_overlay|USDCNY` (`**/web/tabs/risk/**`), 1 result

Searched for regex `load_carry_roll_timeseries|CarryRoll3mSell|CarryRoll3m` (`**/web/tabs/alpha/data/**`), 10 results

Searched for regex `MAX_MARGIN_UTILIZATION|SUGGESTED_SPLIT_TICK|margin_ratio|borrow|financing` (`**/web/tabs/risk/books/combination.py`), 47 results

Searched for regex `def negative_carry_mask_daily|CARRY_GATE|load_funding_rate` (`**/multiasset/book/sizing.py`), 14 results

Searched for files matching `**/test*{funding,capital,margin,fx,combination,tenor_carry}*.py`, 9 matches

Searched for regex `(?i)repo|funding|financing|margin|leverage|\bfx\b` (`**/engine/schema.py`), no results

Searched for regex `def retrieveCNBDTS|WindConfig.FX|FXSWAP|['"]fxswap['"]|['"]fx['"]` (`**/curves/utils/retrieve.py`), 1 result

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/data/duration.py#510-510), lines 510 to 570

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/books/combination.py#438-438), lines 438 to 462

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/callbacks/portfolio.py#330-330), lines 330 to 352

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/risk/dashboard.py#228-228), lines 228 to 255

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/beta/callbacks/portfolio_run/register.py#245-245), lines 245 to 267

Read [](file:///d%3A/AtlasNexus/bin-v4.0/web/tabs/alpha/data/loaders.py#699-699), lines 699 to 766

Read [](file:///d%3A/AtlasNexus/bin-v4.0/multiasset/factor_optimizer.py#126-126), lines 126 to 160

Read [](file:///d%3A/AtlasNexus/bin-v4.0/settings/futures.py#17-17), lines 17 to 38

Read [](file:///d%3A/AtlasNexus/bin-v4.0/curves/utils/retrieve.py#307-307), lines 307 to 385

Read memory [](file:///c%3A/Users/cmbc/AppData/Roaming/Code/User/workspaceStorage/e2db4b68b86219987cee91bc684b4281/GitHub.copilot-chat/memory-tool/memories/repo/atlasnexus-runtime.md)

Read [](file:///c%3A/Users/cmbc/AppData/Roaming/Code/User/workspaceStorage/e2db4b68b86219987cee91bc684b4281/GitHub.copilot-chat/chat-session-resources/309f5dc1-23d3-4aec-bf0d-f75c8cd77767/call_23f9091251bf483a8343c95da430b983__vscode-1798420297515/content.txt)

I would design this as a **funding and reporting profile**, not merely an onshore/offshore display switch. The trading signals can remain shared, but funding, FX hedging, capital constraints and P&L must change with the selected account.

## 1. Define account profiles

| Setting | Onshore profile | Offshore profile |
|---|---|---|
| Base/reporting currency | CNY | USD |
| Available funding | Equity cash, eligible CNY repo | USD cash/borrowing, FX swap; repo only where permitted |
| Bond settlement | Onshore CNY | Depends on access and custody route |
| FX risk | CNY exposure to foreign assets | CNY/CNH exposure to Chinese assets and liabilities |
| Constraints | Repo eligibility, haircut, limits | Same, plus FX, conversion, custody and access constraints |

These are **configurable profiles**, not assumptions that every offshore account can repo onshore bonds or transfer CNH freely. Fund-specific legal and operational access must be verified.

Each profile should specify its own capital, counterparties, borrowing spreads, eligible collateral, haircuts, liquidity buffer, hedge policy and limits. Switching profiles should **not overwrite another account’s holdings, ledger or approved tickets**.

## 2. Add a funding choice for each position

For eligible Alpha and Beta bond longs, support:

- **Cash-funded**
- **Repo-funded**
- **USD-funded through FX swap**, where available
- **Mixed funding**, such as repo for the eligible portion and cash for the haircut

The system should compare the **executable, tenor-matched all-in costs**, but not automatically select the cheapest route if it breaches liquidity, collateral or access limits. Under our illustrative quotes, swapped USD funding is about **0.69% CNH-equivalent**, versus indicative **1.35% overnight repo**; that comparison must be refreshed with actual quotes and spreads.

For each repo position, record principal, collateral, haircut, rate, counterparty, start and maturity dates, and rollover assumptions. Collateral cannot be pledged twice.

## 3. Calculate the FX hedge from the whole balance sheet

For an offshore account, calculate currency exposure from **assets, cash, repo and other liabilities, and existing FX derivatives**. Then generate a hedge for the desired residual exposure—not automatically for the gross bond notional.

For example, a CNY bond funded partly by a CNY repo liability has less net CNY exposure than an otherwise identical fully USD-funded bond. The FX swap used to obtain funding is itself a derivative and must be included in the exposure calculation and marked to market.

Support configurable hedge ratios, maturities and rebalancing thresholds. Keep **CNY and CNH distinct**, including conversion and basis costs where relevant.

## 4. Change P&L and risk consistently

Introduce one shared cash-flow model for live portfolios and backtests:

**Bond P&L + cash interest − repo/borrow interest − USD funding interest + FX/forward P&L − transaction costs.**

The exact components depend on the selected funding route. **Do not additionally subtract a synthetic CNH funding rate if its USD loan interest and FX-swap cash flows are already included**; that would double-count the same financing.

Show by Alpha, Beta and combined book:

- Gross and net DV01, leverage and committed capital
- Repo principal, haircut cash and unencumbered collateral
- Funding by currency and maturity; rollover and margin-call requirements
- Gross and net CNY/CNH exposure, hedge notional and forward maturity
- Gross carry, financing, FX hedge P&L/cost and net carry

Stress repo-rate rises, increased haircuts, failed rollover, FX moves, FX-swap basis changes and collateral price falls. Missing or stale funding/FX quotes should produce a **visible warning and block an executable recommendation**, not silently become zero.

## 5. Changes needed in the current system

The existing code is a useful starting point, but it is **not yet a complete funding switch**:

- Beta already has capital and funding calculations, but its main funding hurdle is used for Sharpe rather than uniformly deducted from P&L: Beta funding.
- Alpha currently uses a **TRS margin model**; its physical repo leverage setting is inactive. Repo and TRS must be separate execution/funding models: Alpha portfolio sizing.
- The existing FX overlay assumes a fixed hedge and does not model observed cross-currency basis: FX overlay.
- Summary already tracks holdings, borrows and collateral, but that operational data is not yet a unified financing ledger feeding both optimizers: inventory import and borrow checks.

## Recommended implementation order

1. **Profiles and market-data inputs:** account settings, executable funding quotes, spot/forwards, provenance and freshness.
2. **Read-only comparison:** calculate cash, repo and swapped-USD financing side by side for existing positions; reconcile to manual examples.
3. **Risk and backtest integration:** common cash-flow accounting, hedge exposure, stresses and historical point-in-time inputs.
4. **Optimization and tickets:** apply funding/collateral constraints to Alpha and Beta sizing, then produce advisory repo and FX tickets.
5. **Operational approval:** only enable execution after account access, collateral and reconciliation controls are verified.

The key design decision is to **separate the investment decision from the funding decision**, then evaluate both together under the selected account’s constraints. No changes were made to the system yet.