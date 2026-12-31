# Beta + Alpha in a levered fund: onshore CN and offshore USD

Status: **account separation built (2026-12-30, §4.1); levered sizing and the offshore terms are not.** The
offshore account runs on onshore parameters as placeholders. Analysis 2026-12-24 to
2026-12-30, NAV 10 bn, backtest 2021-01 to 2026-12, Sharpe on excess over FR007. Related:
`portfolio_construction_beta_alpha.md` (how the two books combine today).

## 1. Summary

- **Today the platform sizes like an unlevered manager:** beta holds bonds fully paid, and alpha is sized
  by the "alpha margin share" slider. Sharpe is 3.2 (2025-26: 2.5).
- **Neither fund has a leverage or asset cap** (user, 2026-12-30). Leverage is bounded by derivatives
  margin rates and repo haircuts, and by the return target.
- **Onshore CN fund:** alpha at 1.5× today's pooled size plus levered CN rates beta gives Sharpe **2.7**
  (2025-26: 1.8) at a 5% return target.
- **Offshore USD fund:** adding foreign rates futures gives **3.0-3.15** (1.8-2.0), assuming it is exempt
  from CN tax on bond interest (user, 2026-12-30).
  - It needs onshore repo access. Through bank TRS at +50 bp it is 2.7 (1.6).
- **One app serves both:** two entrances on the cover page, one server per account (§4.1).
- **What decides the answer:**
  - for the offshore fund, its financing cost, and how much duration it can hold outside
    CFFEX (QFII futures access is for hedging only);
  - for both, whether the rates-beta edge (the IRDL trend floor) and alpha hold at the larger size.

## 2. The two fund setups

| | Onshore CN private fund | Offshore USD fund (Cayman/HK) |
|---|---|---|
| Leverage or asset cap | none | none |
| What bounds leverage | margin rates and haircuts | margin rates and haircuts |
| Route into CN rates | direct | Bond Connect / CIBM Direct / QFII; FR007 IRS through Swap Connect |
| Alpha's long bonds | repo-financed | onshore repo if allowed, otherwise bank TRS |
| CN government bond futures | CFFEX | HKEX 5Y; CFFEX through QFII, **for hedging only** |
| Foreign rates futures | normally not (QDII only) | yes |
| CN tax on bond interest | not modelled | exempt (assumed) |
| Hurdle and reporting | FR007, CNY | SOFR, USD |

**CN futures access for the offshore fund:**
- **QFII:** CFFEX government bond futures opened to QFII/RQFII on 2026-04-24, for hedging only
  ([CFFEX notice](http://www.cffex.com.cn/en_new/Notices1/20260424/47682.html)). Short legs that hedge
  bonds qualify; long duration in CFFEX futures does not.
- **HKEX:** 5-year CGB futures, listed 2026-08-03
  ([HKEX release](https://www.hkex.com.hk/News/News-Release/2026/260803news?sc_lang=en)). One tenor, and
  liquidity is not yet checked.
- **So** long duration offshore comes from HKEX 5Y, FR007 IRS and repo- or TRS-financed cash bonds. The
  §3 runs assumed CGB legs in futures in both directions and have not been re-run without that.

**Rules common to both setups:**
- capital used = haircut × financed notional, plus margins, plus fully paid holdings;
- short legs need borrowed bonds (NCD and MTN can hardly be borrowed);
- financing terms (illustrative; replace with counterparty terms):

| Instrument | Capital | Funding |
|---|---|---|
| CGB | 2% haircut | FR007 + 10 bp (TRS: +50 bp tested) |
| CDB | 5% haircut | FR007 + 10 bp |
| LGB, NCD, MTN | **100%: fully paid** (user, 2026-12-27) | own capital |
| CN futures | margin TS 0.5%, TF 1.2%, T 2%, TL 3.5% | in the basis |
| Foreign rates futures | margin 2.5% (assumed) | in the basis |
| IRS | initial margin (`estimate_margin_mm` proxy) | none |

## 3. Results

All rows target 5% total return (excess 3.7% over FR007 at 1.3%). The 2025-26 column is sized on 2025-26
results separately. The repo spread is charged on alpha's financed bonds.

| Book | Fits | Alpha scale | Total assets / NAV | Capital | Vol | Max DD | Sharpe | 2025-26 |
|---|---|---|---|---|---|---|---|---|
| Platform today (unlevered; 4.9% return, not at target) | — | 0.9 | — | — | 0.9% | −0.9% | **3.22** | 2.48 |
| **CN rates only** | onshore | 1.5 | 3.4× | 70% | 1.4% | −1.3% | **2.74** | **1.79** |
| + foreign rates | offshore | 1.0 | 2.6× | 67% | 1.2% | −1.0% | 3.03 | 1.77 |
| **+ foreign rates** | offshore | 1.5 | 3.4× | 67% | 1.2% | −1.1% | **3.15** | **2.01** |
| + foreign rates, k = 2.0 | offshore | 2.0 | 4.3× | 62% | 1.3% | −1.2% | 2.85 | 2.21 |
| + foreign rates, alpha via TRS at +50 bp | offshore | 1.5 | 3.4× | 68% | 1.4% | −1.5% | 2.69 | 1.64 |
| + foreign rates, excess 5% (about SOFR + 5%) | offshore | 1.5 | 3.4× | 70% | 1.7% | −1.6% | 2.91 | 1.72 |

Alpha scale 1.0 is today's pooled book: 133 bn of notional, 13× NAV. All levered rows keep the credit
sleeve fully paid. An onshore fund with QDII foreign futures would match the "+ foreign rates" rows.

**CN tax:** the offshore rows assume no withholding tax or VAT on bond interest. The announced exemption
for overseas institutions runs from 2026-01-01 to **2027-12-31**
([State Council](https://english.www.gov.cn/news/202601/15/content_WS6968dee9c6d00ca5f9a08979.html)); whether
it is renewed after that is unknown.

**What the levers do:**
- **Alpha name cut:** names with an LGB, NCD or MTN leg are dropped: 9 of 43, 36% of the weight. Their
  long legs need full capital, and NCD/MTN shorts can't be borrowed. The cut is rule-based, with no P&L
  ranking.
- **Balance sheet:** at k = 1, the remaining names need 16.2 bn of repo with CGB legs in futures (22.4 bn
  in cash bonds), but only 1.1 bn of capital.
- **Credit sleeve, fully paid:** it uses idle capital. It was beta's high-Sharpe part (1.96 with credit,
  1.28 without).
- **Foreign rates (US/DE/JP/UK):**
  - **Effect:** the rates book alone goes from Sharpe 1.28 to 1.66 (2025-26: 0.99 → 1.14), and its vol
    from 1.22% to 0.85%.
  - **Why:** their correlation with CN rates is 0.29.
  - **Cost:** gross futures notional is 1.8× NAV (3.4× on the 2025-26 sizing).
- **Alpha size:** it grows until its capital crowds out the credit sleeve, at about k = 1-1.5. Past that,
  the book's Sharpe moves towards alpha's own 2.2 (1.8).
- **Financing cost:** this matters most offshore. At +50 bp, alpha's own Sharpe falls from 2.2 to 1.6.

**Tested and rejected (2026-12-29):**

| Idea | Result |
|---|---|
| CN rates + CDB credit as the levered beta | Sharpe 1.38 vs 1.28; uses capital that alpha and the credit sleeve need |
| Swap spreads scaled up separately | Swap book Sharpe 0.92 (0.60): no better than levering rates |
| Alpha bond names re-weighted by risk per unit of repo | Sharpe 2.28 → 1.48 |
| Vol-targeted rates sleeve (20-120 day windows) | 1.28 → 1.29-1.33 with deeper drawdowns; not robust |
| Commodity factor sleeves (11 CMDL factors, default settings) | alone −1.19; added to CN rates, 1.28 → 0.12 |

## 4. Design

### 4.1 One app, one server per account (built 2026-12-30)

- **Two entrances:** the cover page shows **Onshore** and **Offshore** when there is more than one profile in
  `../input/accounts/`. Each opens that account's server. The header shows the account.
- **One server per account:** `python main.py daily-web` is onshore on port 8080;
  `--account offshore` (or `FI_ACCOUNT`) is offshore on port 8082. `START_mac.command` and `START_win.bat`
  start both; `START_offshore.command` and `START_offshore.bat` start offshore alone.
- **Files:** onshore stays where it was, at the top of `../input`. Offshore writes only in
  `../input/accounts/offshore/`, through `settings.paths.account_path` (and in the shared files only while
  onshore is off, below).

| Shared (one copy) | Per account |
|---|---|
| Market data, curves, spreads | Beta/alpha books and summary snapshots |
| Factor signals and models | Ticket book, holdings ledger, inventory, confirmations, trade exports |
| Input spreads behind the Alpha scan | Alpha scan results (its spread snapshot and candidate list) |
| Alpha saved parameters | Alpha decision log, core seed, saved asset pools and backtest results |
| Futures Desk walk-forward runs, approvals, bar cache | Futures Desk sizing, product list, trade log |

- **Shared work** (data and EOD jobs, the periodic Wind refresh, model training, saving alpha parameters,
  futures research, approvals and the live fetch) is done by the onshore server. While it is off, offshore
  does it, and hands it back when onshore starts. Each server holds a lock file in `runs/`, freed by the
  operating system even after a crash. While both run, offshore shows what onshore produced.
- **Write guard** (`settings/write_guard.py`): in the offshore process, onshore's own files
  (`account.ONSHORE_PRIVATE`) are always refused; other shared files are refused while onshore runs. It is a
  safety net against missed paths, not a security boundary.
- **Not covered by the lock:** `main.py eod` / `scheduler` typed in a terminal, and a job already running
  when onshore starts. Don't run those alongside a server doing the same work.
- **Not set up:** a public hostname for port 8082. Until the profile's `public_urls` has one, the other
  account's button works on the local network only.
- **Why a server per account, not an in-app toggle:** paths are fixed at import and the background threads
  are global, so one missed call under a toggle would write one account's tickets into the other.

### 4.2 Account profile

One JSON file per account. Today it holds the label, port, header note and public addresses. To add:
- **Fund:** base currency, NAV, hurdle rate (FR007 or SOFR).
- **Limits:** capital limit (margins, haircuts and paid holdings at most about 70% of NAV; our cash
  buffer, not a rule), vol target, DV01 limit, days to unwind. No leverage or asset cap.
- **Instruments:** the ones the account may trade (onshore repo, bank TRS, CFFEX futures and whether
  hedge-only, HKEX futures, foreign futures, Swap Connect IRS).
- **Charges:** a capital, financing and tax row per instrument class (§2), each with a source and a date.

### 4.3 Levered sizing (replaces the alpha-margin-share slider)

Maximise Sharpe on NAV within the profile's limits.
- **Beta, rates:** IRDL/IRSL/IRCV targets, CN plus foreign where allowed. They are filled with CN and
  foreign futures and FR007 IRS through a DV01 map, with CTD/basis carry from the futures desk. Offshore,
  CFFEX futures are used only as hedges.
- **Beta, credit:** a fully paid sleeve sized to the capital left after margins and a cash buffer, gated
  on carry. No repo on LGB/NCD/MTN.
- **Alpha:**
  - pooled risk parity with the 20% swap budget;
  - the LGB/NCD/MTN name cut;
  - CGB legs moved to futures where allowed (offshore: short hedges only);
  - each trade charged its repo or TRS financing and its capital;
  - borrow checked for short legs, starting from `../input/inventory`.
- **Funding in the P&L:** one cash-flow model for live and backtest, net of costs:
  - bond P&L plus cash interest;
  - minus CN tax on interest, where an account pays it;
  - minus repo, TRS and borrow interest;
  - minus USD funding;
  - plus FX P&L.

  Today beta funding is only a Sharpe hurdle, and alpha's repo setting is inactive.
- **FX (offshore):**
  - the hedge is taken from the whole balance sheet, not gross bond notional;
  - CNY and CNH are kept apart;
  - the fully paid credit sleeve, hedged to USD, earns its yield minus the CNH implied rate, measured
    over SOFR.

  This needs USDCNH forward-point history: the app has SOFR, but its FX carry is a rate differential
  (`multiasset/data.py`).
- **Stress, each without a forced sale:**
  - repo +150 bp for 2 weeks;
  - haircuts ×2;
  - futures margin raised;
  - credit bid-offer ×3;
  - borrow recalled on the largest short legs;
  - TRS lines cut.

## 5. Steps (one at a time)

1. **Settle the inputs (§6):** access routes, real financing terms and margin rates.
2. **Accounts: done (2026-12-30)**, as in §4.1. Offshore starts with empty books and a copy of the onshore
   desk settings, product list and asset pool.
3. **Read-only diagnostic panel** in Risk > Books: total assets / NAV, capital used, and repo per alpha
   trade, against the profile's limits.
4. **Rates-beta robustness:**
   - re-run as a futures/IRS book, with basis, roll and CTD and no 1Y CGB future;
   - train and save the foreign factor signals in the real `../input`;
   - report 2025-26 separately.
5. **Levered-mode backtest:** turn the §3 one-off into code. Charge daily funding on the financed part
   and enforce the profile's limits each day.

   **Each account has its own portfolio-level backtest (required).** Offshore's is run with offshore's
   limits, instruments, charges, funding and currency, and saved under its own folder. It never reuses
   onshore's combined result. Market data, signals and saved parameters stay shared. Today saved results
   are already per account, but offshore runs on onshore's terms, so its figures are placeholders.
6. **Alpha leg substitution:** CGB legs to futures, the name cut, the financing charge per trade, and a
   borrow check.
7. **Combination under the profile's limits, and a stress panel (§4.3).**
8. **USD reporting:** a SOFR hurdle, USDCNH forward points, and the balance-sheet FX hedge.
9. **Later, untested:**
   - alpha on foreign curves (UST/SOFR, Bund/€STR, JGB) in futures and swaps, with no per-market tuning;
   - the onshore/offshore basis (CNH implied rate vs FR007);
   - commodities with discrete sizing;
   - treasury futures basis.

## 6. Open questions

**Onshore:**
- Whether short-sale proceeds and futures margin terms from the broker change the capital used.
- Tax the fund pays on bond interest (asset-management product VAT); not modelled.

**Offshore:**
- Onshore repo and bond borrowing, or bank TRS, and at what spread and margin.
- Whether the CN tax exemption is renewed after 2027-12-31.
- What counts as hedging for QFII futures, and whether HKEX 5Y is liquid enough for the size.

**Both:**
- Real haircuts, repo spreads and borrow terms.
- Futures margins for UST/Bund/JGB/Gilt, and the FX hedge cost.
- Target vol and drawdown, and the investors' redemption terms, which set the days-to-unwind limit.
- The cash buffer for margin calls, which sets the credit sleeve's size.
- Whether Wind's foreign-futures coverage is good enough for live use, or a broker feed is needed.

## 7. Method and caveats

**Beta:**
- **Backtest:** the Portfolio backtest (`run_historical_allocation`, factor scaling, 10 bn), run with the
  credit factors removed and cache writes disabled.
- **Scaling:** the rates book's excess over FR007 stands in for its futures/IRS version, scaled
  linearly. At ×1 (CN only) its DV01 is 4.5 MM per bp and its gross notional 5.6 bn.
- **Foreign and commodity factors:**
  - trained with the Individual Factors walk-forward at default settings (train 12 months, IC 0.05,
    top 8, continuous sizing, MR blend);
  - run on a scratchpad copy of `../input`, with the real files checked unchanged;
  - a CN-rates control reproduced the saved Sharpe (1.348).

**Alpha:**
- **Reconstruction:** each of the 43 pooled names is re-run with `run_instrument_backtest` (lookback
  2520). The weighted sum matches the saved pooled book (daily correlation 0.986).
- **Leg usage:** legs are DV01-neutral at standard durations, averaged over both directions, and counted
  only on days in a trade.
- **Limits:** checked at the 95th percentile of daily use.
- **Search:** each row picks the credit scale (≤ 0.65) and the rates scale with the best Sharpe that
  meets the target.

**Not modelled:**
- futures basis, roll and CTD switches;
- market impact (alpha above k = 1 is beyond any size tested);
- real leg signs;
- funding-spread risk;
- TRS margin (assumed equal to the repo haircut);
- the USD hedge on fully paid holdings.

**Other caveats:**
- Results are in CNY over FR007. For an offshore fund the levered positions' excess carries over almost
  unchanged, because only their P&L and margin need an FX hedge.
- Alpha's Sharpe partly reflects saved parameters chosen on the same history.
- The holdout is two years.
- **Scripts:** one-offs in the session scratchpad, not kept (the last is `lev/nocap.py`).
