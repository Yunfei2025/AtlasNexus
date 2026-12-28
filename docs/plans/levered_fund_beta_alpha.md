# Beta + Alpha for a levered fund (hedge-fund / private product mode)

Status: **plan only, not implemented.** No code or `../input` file was changed. Analysis 2026-12-24 to
2026-12-27, NAV 10 bn. Related: `portfolio_construction_beta_alpha.md` (how the two books combine
today), `beta_book_exposure_vs_capital.md` (risk vs capital in the beta backtest).

## 1. Summary

- **A levered fund can reach 5% a year, but at about half today's Sharpe: 3.2 → 1.6** (2025-26:
  2.5 → 1.2). That holds only if futures and IRS count against the 200% cap by their margin.
- **The return comes from levering rates beta** through futures and IRS: DV01 about 8 bp of NAV per bp,
  about 1.9× today's rates book. Vol is about 2.3% and max drawdown about 2.3%. Sized on 2025-26
  results instead, it needs 12 bp of NAV per bp and vol 3.2%.
- **The credit sleeve cannot be levered** (LGB/NCD/MTN 100% haircut), yet it gave about 75% of beta's
  return. Fully paid, it earns only 10-35 bp over cash.
- **Alpha is capped by the 200% asset limit, not by margin.** Its repo-financed long bonds hit the limit
  at about 0.6× today's pooled size. Margin use is only about 9% of NAV.
- **10% needs vol of about 6-8%** and drawdowns of about 7%.
- **Decisions that change the answer:** how compliance counts futures and IRS against the cap, and
  whether the rates-beta edge (the IRDL trend floor) holds when levered.

## 2. What changes in a levered fund

Today the platform sizes like an unlevered asset manager:
- **Beta:** holds cash bonds fully paid; futures and swaps are hedges only.
- **Alpha:** sized on a DV01 margin proxy (`estimate_margin_mm`, about 1.5% of notional), turned into
  notional by the "alpha margin share" slider.

A private or closed-end product works under four limits instead:

1. **Asset cap:** total assets / net assets ≤ **200%** (140% for an open-ended public fund). Gross
   assets = NAV + repo borrowing. Futures and IRS are assumed to count by margin only (**to confirm**).
2. **Capital = haircut, not notional:** a repo-financed bond ties up haircut × notional of equity.
3. **Funding depends on the collateral.**
4. **Shorts need borrowed bonds,** usually against pledged longs. NCD and MTN can hardly be borrowed.

Financing terms used (illustrative; replace with counterparty terms):

| Collateral | Haircut | Funding |
|---|---|---|
| CGB | 2% | FR007 + 10 bp |
| CDB | 5% | FR007 + 10 bp |
| LGB, NCD, MTN | **100%: not financeable, fully paid** (user, 2026-12-27) | own capital |
| Futures margin | TS 0.5%, TF 1.2%, T 2%, TL 3.5% | in the basis |
| IRS | initial margin (`estimate_margin_mm` proxy) | none |

## 3. Results (backtest 2021-01 to 2026-12; Sharpe on excess over FR007)

| Book | Return | Excess | Vol | Sharpe | Max DD | Sharpe 2025-26 |
|---|---|---|---|---|---|---|
| Platform today: beta fully paid + alpha at 20% margin share (119 bn notional) | 4.9% | 2.9% | 0.9% | **3.22** | −0.9% | 2.48 |
| Beta, credit + rates, fully paid | 3.4% | 1.4% | 0.7% | 1.96 | −1.3% | 1.02 |
| Beta, rates only (×1) | 3.5% | 1.6% | 1.2% | 1.28 | −1.2% | 0.99 |
| Alpha under fund limits (×0.62, see 3.1) | 2.8% | 0.8% | 0.4% | 2.20 | −0.2% | 1.81 |
| **Fund at 5%: rates beta ×1.85 + alpha ×0.62** | 5.6% | 3.7% | 2.3% | **1.59** | −2.3% | |
| Same 5% target, sized on 2025-26 results: rates beta ×2.7 | 5.3% | 3.7% | 3.2% | | −3.5% | **1.16** |

**Why the Sharpe halves**, in order of size:
1. **Credit goes:** the credit sleeve was beta's high-Sharpe part (1.96 with credit vs 1.28 without).
2. **Alpha shrinks:** from 119 bn to about 53 bn of notional, so its excess falls from 1.6% to 0.8% of NAV.
3. **The weakest part is levered:** the return must come from scaling rates beta (Sharpe 1.3; 1.0 in
   2025-26). The bigger it gets, the closer the book's Sharpe moves to its own.

### 3.1 Alpha capacity

Rule-based cut, with no P&L ranking: names with an LGB, NCD or MTN leg are dropped. That is 9 of 43
names and 36% of the pooled weight: their long legs need full capital, and NCD/MTN shorts cannot be
borrowed.

| Alpha variant, at today's pooled size (133 bn) | Capital (p95) | Repo borrowing (p95) | Binding limit | Max scale | Excess on NAV |
|---|---|---|---|---|---|
| All 43 names, cash bonds | 20.9 bn | 24.2 bn | capital (NCD at 100%) | 0.34 | 0.62% |
| Without LGB/NCD/MTN names, cash bonds | 1.0 bn | 22.4 bn | 200% cap | 0.45 | 0.57% |
| Without LGB/NCD/MTN names, CGB legs in TS/TF/T/TL | 1.1 bn | 16.2 bn | 200% cap | 0.62 | 0.81% |

Alpha earns very little per unit of balance sheet: about 0.03% vol per unit of notional. Per bn of long
cash bonds, curve trades and flies earn about 2.5× what cross-product trades earn. The NCDRepo7d names
earn the least: 30% of the pooled weight and 29% of its balance sheet, for about 10 MM a year. Swap
spreads use no balance sheet, but each has a weak Sharpe (0.04-0.65).

### 3.2 Beta: what the credit sleeve earns fully paid (2026-12-24 snapshot, FR007 1.29%)

| Asset | Notional | Yield | Over FR007 cash | Leverage possible |
|---|---|---|---|---|
| NCD1Y | 2.8 bn | 1.39% | +10 bp | no |
| MTN1Y / 2Y | 1.5 / 1.3 bn | 1.44% / 1.59% | +15 / +30 bp | no |
| LGB10Y | 1.3 bn | 1.62% | +33 bp | no |
| CDB10Y | 0.1 bn | 1.62% | +23 bp over repo cost | yes (5%) |
| CN10Y / CN20Y | 0.5 / 0.1 bn | 1.54% / 1.95% | +15 / +56 bp over repo cost | yes (2%), or futures |

Held fully paid, the sleeve's carry is positive but small. It ties up about 69% of NAV in capital for
about 1% of NAV a year. In a fund targeting 5%+, that capital is better used as margin and haircut for
levered positions.

## 4. Target design (levered mode)

- **Constraints, one capital base (NAV):** maximise Sharpe on NAV, subject to:
  - NAV vol ≤ target;
  - (NAV + repo) / NAV ≤ 2.0;
  - capital used (haircuts + margins) ≤ about 70% of NAV;
  - DV01 / NAV ≤ limit;
  - days to unwind ≤ limit.

  This replaces the alpha-margin-share slider.
- **Beta:** IRDL/IRSL/IRCV.CN targets are filled with TS/TF/T/TL and FR007 IRS as main instruments,
  sized to the NAV vol target. Credit is off by default, or a small capped sleeve that is fully paid
  and gated on FR007.
- **Alpha:**
  - keep pooled risk parity with the 20% swap budget;
  - drop names with an LGB, NCD or MTN leg;
  - move CGB legs to futures where deliverable;
  - charge each trade its repo borrowing against the cap, and check borrow on short legs (start from
    the borrow book in `../input/inventory`).
- **Stress tests, each without a forced sale:**
  - repo +150 bp for 2 weeks;
  - haircuts ×2;
  - futures margin raised;
  - credit bid-offer ×3;
  - borrow recalled on the largest short legs.

## 5. Steps (one at a time)

1. **Settle the inputs (§6)** before building anything: cap treatment of derivatives, real haircuts and
   repo terms, and the target vol and drawdown.
2. **Capital-charge table** (`settings/`, new): haircut, funding spread, cap treatment, futures and IRS
   margin per instrument, each with a source and date.
3. **Rates-beta robustness check:** the fund levers this one strategy. Re-run it as a futures/IRS book,
   with basis, roll and CTD, and with no 1Y CGB future. Report 2025-26 separately.
4. **Read-only diagnostic panel** in Risk > Books: gross assets / NAV, capital used, and repo
   borrowing per alpha trade, live from the saved books.
5. **Levered-mode backtest:** turn the §3 one-off into code. Apply daily funding on the financed part
   and enforce the cap and capital limits each day.
6. **Beta in futures/IRS:** a DV01 map from factor targets to TS/TF/T/TL and FR007 IRS, with CTD/basis
   carry from the futures desk and `tl_cash_carry_basis_trading.md`.
7. **Alpha leg substitution:** CGB legs to futures, the name cut, and a borrow check.
8. **Combination under constraints and stress panel** (§4).

## 6. Open questions

- How compliance counts futures and IRS against the 200% cap. If by notional, rates beta at ×1.85 adds
  10.4 bn on top of about 10 bn of alpha repo, which is over the cap, and 5% is not reachable at this
  alpha size.
- Whether short-sale proceeds count as assets. If they do, alpha's room roughly halves.
- Real CGB/CDB haircuts and repo spreads. Interbank access, or exchange repo only?
- Bond borrow: size, fee and collateral terms for CGB/CDB short legs.
- Target NAV vol and maximum drawdown.
- Whether LGB/NCD/MTN go to a separate unlevered mandate.

## 7. Method and caveats

- **Beta:** the Portfolio backtest (`run_historical_allocation`, factor scaling, 10 bn) run twice, as
  saved and with the credit factors removed, with cache writes disabled. The rates-only book's excess
  over FR007 is taken as its futures/IRS version, scaled linearly. At ×1: DV01 4.5 MM per bp, gross
  5.6 bn, futures margin about 140 MM.
- **Alpha:** each of the 43 pooled names is re-run with `run_instrument_backtest` (lookback 2520). The
  weighted sum matches the saved pooled book (daily correlation 0.986). Legs are DV01-neutral at
  standard durations, averaged over both directions, and counted only on days in a trade. Limits are
  checked at the 95th percentile of daily use.
- **Not modelled:**
  - futures basis, roll and CTD switches;
  - impact cost at 2-3× size;
  - real leg signs;
  - the funding-spread risk of a levered book.

  The holdout is two years.
- The scripts were one-offs in the session scratchpad and are not kept.

---

## Appendix: onshore / offshore funding profiles (note added 2026-12-28, not yet analysed)

A separate idea from another session: treat funding as a per-account **profile**, not a display switch.
Signals stay shared; funding, FX hedging, capital limits and P&L change with the account.

- **Profiles:** onshore (CNY base: equity cash, eligible CNY repo) and offshore (USD base: USD cash or
  borrowing, FX swap, repo only where permitted). Each has its own capital, counterparties, eligible
  collateral, haircuts, limits and hedge policy. Switching must not overwrite another account's
  holdings, ledger or tickets.
- **Funding choice per bond long:** cash, repo, USD via FX swap, or mixed. Compare executable,
  tenor-matched all-in costs within liquidity, collateral and access limits. The note's illustrative
  quotes are about 0.69% CNH-equivalent for swapped USD vs 1.35% for overnight repo; refresh them
  with real quotes.
- **FX hedge from the whole balance sheet:** assets, cash, repo liabilities and existing FX
  derivatives, not gross bond notional. Keep CNY and CNH distinct.
- **One cash-flow model** for live and backtest: bond P&L + cash interest − repo/borrow interest − USD
  funding + FX P&L − costs. Do not also subtract a synthetic funding rate.
- **Gaps in today's code:**
  - beta funding is a Sharpe hurdle, not deducted from P&L;
  - alpha uses a TRS margin model, and its repo setting is inactive;
  - the FX overlay has no cross-currency basis;
  - the inventory is not a financing ledger.
- **Order:**
  1. profiles and quotes;
  2. read-only funding comparison;
  3. risk and backtest integration;
  4. optimiser and tickets;
  5. operational approval.
