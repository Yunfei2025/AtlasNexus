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
- **Two fixes recover most of the loss (§3.3):**
  - **Keep the credit sleeve, fully paid, in the idle capital.** Bought with the fund's own cash, it adds
    nothing to the asset cap.
  - **Add foreign rates (US/DE/JP/UK) to the levered rates book through futures.** They have almost no
    correlation with CN rates.

  Together, Sharpe at 5% is **2.8** (2025-26: **1.65**), against 3.2 (2.5) today and 1.6 (1.2) without the
  fixes. That needs about 70% of NAV as capital, foreign futures access (an offshore account, §8), and
  margin-only cap counting. Commodities hurt and are rejected.
- **One app, two accounts is feasible:** pick the account on the cover page, one server per account,
  with shared market data and per-account books (§8).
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

Held fully paid, the sleeve's carry is positive but small: the backtest credit-only book earns 1.4% a year
over cash at Sharpe 2.2 (1.2 in 2025-26). It ties up capital, but the levered fund has capital to spare:
at 5% the margins use only about 9% of NAV. And a fully paid bond adds nothing to the 200% asset cap.
So the sleeve should stay, fully paid, sized to the idle capital (§3.3).

### 3.3 Ideas to recover Sharpe (tested 2026-12-29, same method as §7)

Target is 5% total (excess 3.7% over FR007 at 1.3%), alpha at its cap (×0.62).

| Mix | Capital used | Vol | Max DD | Sharpe | Sharpe 2025-26 |
|---|---|---|---|---|---|
| Rates ×1.85 + alpha (§3) | 9% NAV | 2.3% | −3.0% | 1.62 | 1.19 |
| + credit fully paid ×0.25, rates ×1.6 | 31% NAV | 2.1% | −2.5% | 1.79 | 1.28 |
| + credit fully paid ×0.5, rates ×1.4 | 53% NAV | 1.9% | −2.1% | 1.97 | 1.37 |
| **+ credit fully paid ×0.65, rates ×1.25** | 66% NAV | 1.8% | −1.9% | **2.10** | **1.44** |

(2025-26 columns need more rates: ×2.65 / 2.45 / 2.25 / 2.1.) Credit/rates daily correlation 0.30;
alpha/both about 0.1.

| Idea | Result | Verdict |
|---|---|---|
| **Credit sleeve fully paid in idle capital** | Sharpe 1.62 → 2.10 (2025-26: 1.19 → 1.44) | **adopt** |
| CN rates + CDB credit (repo-financeable at 5%) as the levered beta | Sharpe 1.38 vs 1.28 rates-only; uses the asset cap alpha needs | no |
| Swap spreads scaled up separately (margin-bound, no balance sheet) | Swap book Sharpe 0.92 (0.60 in 2025-26): no better than levering rates | no |
| Alpha bond names re-weighted by risk per unit of repo (top half) | Sharpe 2.28 → 1.48 | no |
| Vol-targeted rates sleeve (20-120 day windows) | Full sample 1.28 → 1.29-1.33, deeper DD; better only in 2025-26 | not robust |
| **Foreign rates (US/DE/JP/UK) added to CN rates** | Rates book alone 1.28 → 1.66 (2025-26: 0.99 → 1.14), vol 1.22% → 0.85%; at 5% with credit: **2.80** (1.65) | **adopt, if accessible** |
| Commodity factor sleeves (11 CMDL factors) | Commodities alone Sharpe −1.19; CN rates + commodities 0.12 | no |

**Best mix found: credit fully paid + CN and foreign rates in futures + alpha.**

| 5% target | Rates scale | Gross rates futures | Capital used | Vol | Max DD | Sharpe |
|---|---|---|---|---|---|---|
| Full sample | ×1.35 | 1.8× NAV | 69% NAV | 1.3% | −1.1% | **2.80** |
| Sized on 2025-26 results | ×2.6 | 3.4× NAV | 73% NAV | 2.3% | −1.6% | **1.65** |

How the foreign test was run (2026-12-29):
- the 23 factors were trained with the Individual Factors walk-forward (default settings: train 12 months,
  IC 0.05, top 8, continuous sizing, MR blend on);
- the training and both beta runs used a copy of `../input` in the scratchpad, and the real files were
  checked unchanged;
- a CN-rates control on the copy reproduced the earlier Sharpe exactly (1.348).

Caveats for foreign rates:
- **Access:** an onshore CN fund normally cannot trade UST/Bund/JGB/Gilt futures. This needs the offshore
  account (§8) or a QDII route.
- **Size:** the book is long and short at once, so gross notional is large (1.3× NAV per ×1). That only
  works if futures count by margin.
- **FX:** the backtest holds FX-hedged bonds, while futures carry FX only on margin and P&L. Hedge cost
  and margin assumptions (2.5%) need checking.
- **Commodities:** rejected at the default model settings. The FX/CMDL discrete-sizing override was not
  tried here.

Other untested sources of return, each using margin rather than balance sheet:
- treasury futures basis / IRR (`tl_cash_carry_basis_trading.md`);
- CGB curve trades as futures inter-contract spreads;
- the Futures Desk intraday book (small at the 300k margin cap).

Caveats for the credit sleeve:
- it is long-only and long duration (DV01 about 2 bp of NAV per bp at ×1);
- LGB/MTN liquidity is thin (memory: LGB 10Y/30Y only);
- at 66% of NAV the cash buffer for margin calls is smaller;
- its 2025-26 Sharpe is 1.2, half the full sample's.

## 4. Target design (levered mode)

- **Constraints, one capital base (NAV):** maximise Sharpe on NAV, subject to:
  - NAV vol ≤ target;
  - (NAV + repo) / NAV ≤ 2.0;
  - capital used (haircuts + margins) ≤ about 70% of NAV;
  - DV01 / NAV ≤ limit;
  - days to unwind ≤ limit.

  This replaces the alpha-margin-share slider.
- **Beta, rates:** IRDL/IRSL/IRCV.CN targets are filled with TS/TF/T/TL and FR007 IRS as main
  instruments, sized to the NAV vol target.
- **Beta, credit:** a fully paid sleeve sized to the capital left after margins and a cash buffer
  (about 50-65% of NAV), gated on FR007 carry. No repo on LGB/NCD/MTN.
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
9. **Foreign rates in the live book:** train and save the foreign factor signals (Individual Factors,
   which writes `factor-backtest.pkl`), add US/DE/JP/UK IRDL/IRSL/IRCV to the rates pool in levered mode,
   and map them to UST/Bund/JGB/Gilt futures, once offshore access is confirmed.
10. **Accounts (§8)**, if the offshore account goes ahead.

## 6. Open questions

- How compliance counts futures and IRS against the 200% cap. If by notional, rates beta at ×1.85 adds
  10.4 bn on top of about 10 bn of alpha repo, which is over the cap, and 5% is not reachable at this
  alpha size.
- Whether short-sale proceeds count as assets. If they do, alpha's room roughly halves.
- Real CGB/CDB haircuts and repo spreads. Interbank access, or exchange repo only?
- Bond borrow: size, fee and collateral terms for CGB/CDB short legs.
- Target NAV vol and maximum drawdown.
- Foreign futures access: offshore account or QDII? Margins and FX hedge cost for UST/Bund/JGB/Gilt.
- Cash buffer for margin calls: how much of NAV must stay in cash (sets the credit sleeve's size).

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

## 8. Onshore and offshore accounts in one app

**Yes, it is possible.** The signals and market data are the same for both; only the account's books,
capital rules and funding differ. The question is where the account is chosen.

### 8.1 What is shared and what is per account

| Shared (one copy) | Per account |
|---|---|
| Market data, curves, spreads (`../database`, `*-cvpx.pkl`, `*-spds.pkl`) | Account profile: base currency, NAV, haircuts, funding, cap rule, allowed instruments |
| Factor signals and models (`factor-backtest.pkl`, `models/`) | Beta/alpha books (`beta_book_positions.parquet`, `alpha_book_positions.parquet`, `summary_*_portfolio.parquet`) |
| Alpha saved params (`alpha_params/`) | Tickets and inventory (`ticket_book.json`, `inventory/`) |
| Futures Desk bar cache and approvals | Saved backtest results (capital- and mode-dependent) |
| EOD pipeline (`runs/`) | Desk sizing (`desk_settings.json`), capital defaults (`settings/general.py`) |

The per-account files are read or written in about 70 places in about 30 files (count of 2026-12-29).
That is small enough to route through one helper, `account_path(name)`.

### 8.2 Recommended: choose the account at launch, one server per account

- `python main.py daily-web --account onshore` (port 8080) and `--account offshore` (port 8082);
  `FI_ACCOUNT` does the same.
- Per-account files move to `../input/accounts/<id>/`. `onshore` starts as a copy of today's files, so
  nothing changes for the current setup.
- **Cover page (`web/assets/cover.html`):** one card per configured account, read from
  `../input/accounts/*.json`, each linking to its server. With one account it goes straight in, so two
  accounts are **not required at entry**.
- **Header:** the account name and base currency in a fixed colour on every page, so a ticket is never
  raised in the wrong account.
- **Why a server per account, not a toggle inside one server:** paths are fixed when the app starts
  (`DIR_INPUT` is imported in about 140 files). Background threads (Futures Desk live runner,
  scheduler) are global, not per browser tab. A toggle would need every loader to take an account
  argument, and one missed call would write one account's tickets into the other. A URL-based switch
  (`/dashboard/onshore/`) can come later, once all per-account paths go through `account_path`.

### 8.3 Things to settle

- **Shared jobs run once:** the Wind live runner, EOD market steps and the bar cache should run in one
  process only. The other account reads them.
- **Phone app (`/m`):** one per server (port), or an account picker on the phone.
- **Git sync of `../input`:** the `accounts/` folder syncs too. Secrets stay machine-local
  (`~/.atlasnexus/`).
- **Offshore access:** which instruments the account may trade (onshore repo, CFFEX futures, foreign
  futures) goes in its profile, and is verified with legal and operations. Foreign rates futures are
  the untested Sharpe idea in §3.3.

### 8.4 Funding profiles within an account (from a note of 2026-12-28, not yet analysed)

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
