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
| LGB | 10% | 15 bp |
| NCD | 10% | 20 bp |
| MTN (AAA) | 25%, often not accepted | 40 bp |
| Futures margin | TS 0.5%, TF 1.2%, T 2%, TL 3.5% | — |

### 2.1 Beta book: funded carry

ROE if levered = f + (y − f) / haircut. This is carry only, with no roll-down or price moves.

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
- The beta book uses 7.57 bn of equity fully paid. Repo-financed, the same positions need 1.13 bn.
  DV01 is 2.40 bp of NAV per bp.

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
2. **Equity is not the binding constraint. Balance sheet is.** Once positions are repo-financed, equity
   use falls to about 20% of NAV. What runs out is room under the cap, then borrow and funding lines.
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
- NCD and MTN: held fully paid only (if at all), size-capped, gated on funded carry.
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

- Real haircuts and funding spreads by collateral and counterparty. Does the fund have interbank access,
  or only exchange repo with standard-bond conversion ratios?
- How compliance counts futures and IRS against the 200% cap (margin, or notional exposure?).
- Bond borrow: available size, fee, and collateral terms for CDB/LGB/CGB short legs.
- Target NAV volatility and maximum drawdown for the levered product.
- Whether MTN/NCD stay in the levered book at all, or only in an unlevered mandate.

## 6. Caveats on the diagnostic

- Financing terms are illustrative. ROE figures move a lot with haircut and spread.
- Alpha long/short split is approximated as half of each trade's bond notional (DV01-neutral).
  The exact split needs leg signs.
- Carry figures are yield minus funding only: no roll-down, no price risk, no cost of equity.
- Two beta snapshots exist: Risk tickets 09:46 (used here, includes MTN 2.8 bn) and the Portfolio run
  06:47 (no MTN, LGB 2.4 bn, NCD 2.9 bn). The conclusions hold for both, since NCD alone is negative
  funded carry and the alpha balance sheet dominates.
