# -*- coding: utf-8 -*-
"""Futures Desk approvals: one approved intraday strategy per product, with the evidence it passed on."""

from __future__ import annotations

import json
from datetime import datetime

import pandas as pd

from settings import account
from settings.paths import DIR_INPUT, account_path

DESK_DIR = DIR_INPUT / 'futures_desk'   # wf_<PRODUCT>.json (walk-forward runs) and approved.json
APPROVED_PATH = DESK_DIR / 'approved.json'
DAILY_PATH = DESK_DIR / 'approved_daily.json'   # one approved daily-bar strategy per product, held overnight
RETIRED_PATH = DESK_DIR / 'retired.json'   # every strategy retired by the Monitor's rules, oldest first
# A retired (product, strategy) can be approved again only on evidence that ends this many calendar days after it
# was retired: re-approving it on the same backtest that approved it the first time would restart the loop.
RETIRE_COOLDOWN_DAYS = 180
PORTFOLIO_PATH = (DESK_DIR if account.is_onshore() else account_path('futures_desk')) / 'portfolio.json'   # the products traded: a list, in the order they were added

# 'paper': tracked by the Monitor but never traded (no book row, no tickets) until promoted; new daily approvals
# start here. 'watch' still trades. 'paused' sits out while the forward P&L is below the Monitor's band and returns
# by itself (Apply statuses) once it is back inside: a bad week never removes a strategy. 'halted' (retired by rule,
# or halted by hand) leaves the book until re-approved.
STATUSES = ('approved', 'paper', 'watch', 'paused', 'halted')
MIN_PROMOTE_TRADES = 10   # forward round trips a paper strategy needs (and forward P&L >= 0) before promotion


def account_desk_dir():
    """Where this account's desk sizing and trade log live. Approvals and walk-forward runs stay in DESK_DIR."""
    return DESK_DIR if account.is_onshore() else account_path('futures_desk')


def is_traded(rec):
    """True when an approval record trades with money: not on paper, paused or halted."""
    return rec.get('status', 'approved') not in ('paper', 'paused', 'halted')


def promote_check(fwd):
    """(ok, reason) of promoting a paper strategy given its forward replay {'series', 'trades'}: at least
    MIN_PROMOTE_TRADES forward round trips and a forward return of at least zero. A sanity check that the
    strategy behaves on data it never saw, not proof of an edge."""
    n, ret = int(fwd.get('trades') or 0), float(fwd['series'].sum()) if len(fwd.get('series', [])) else 0.0
    if n < MIN_PROMOTE_TRADES:
        return False, f"{n} forward round trips, {MIN_PROMOTE_TRADES} are needed"
    if ret < 0:
        return False, f"forward return {ret * 100:+.2f}% is below zero"
    return True, f"{n} forward round trips, forward return {ret * 100:+.2f}%"


def load_portfolio(path=None):
    """Products in the portfolio, in order, or None when no portfolio has been saved yet (the desk then trades
    every approved, non-halted product, as it did before the portfolio existed)."""
    try:
        data = json.loads((path or PORTFOLIO_PATH).read_text(encoding='utf-8'))
        return list(data['products'])
    except Exception:
        return None


def save_portfolio(products, path=None):
    path = path or PORTFOLIO_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps({'products': list(products), 'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M')},
                              indent=2), encoding='utf-8')
    tmp.replace(path)


def load_approved(path=None):
    path = path or APPROVED_PATH
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}


def load_approved_daily(path=None):
    return _read(path or DAILY_PATH)


def _save(data, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


def daily_gate(dd, candidate):
    """(passes, reason) of a daily candidate: its own full-history Sharpe must be positive on at least the minimum
    number of trades. The years-positive count is shown, not gated: daily series are short."""
    row = ((dd or {}).get('rows') or {}).get(candidate)
    if row is None:
        return False, f"{candidate} is not in the daily result"
    if row['trades'] < dd.get('min_trades', 30):
        return False, f"{candidate} has {row['trades']} trades, {dd.get('min_trades', 30)} are needed"
    if not row['pooled'] > 0:
        return False, f"{candidate} has a full-history Sharpe of {row['pooled']:+.2f}"
    return True, ''


def load_retired(path=None):
    """The retirement log: [{'key', 'product', 'candidate', 'daily', 'retired_at', 'reasons', ...}], oldest first."""
    path = path or RETIRED_PATH
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    except (OSError, ValueError):
        return []


def retired_block(product, candidate, evidence_end, daily=False, path=None):
    """Why `candidate` cannot be approved for `product` again yet (None when it can): it was retired by rule and
    the new evidence does not reach RETIRE_COOLDOWN_DAYS past the retirement."""
    hits = [r for r in load_retired(path) if r['product'] == product and r['candidate'] == candidate
            and bool(r.get('daily')) == bool(daily)]
    if not hits:
        return None
    last = hits[-1]
    until = pd.Timestamp(last['retired_at'][:10]) + pd.Timedelta(days=RETIRE_COOLDOWN_DAYS)
    if evidence_end is not None and pd.Timestamp(evidence_end) >= until:
        return None
    return (f"{candidate} was retired for {product} on {last['retired_at'][:10]} ({'; '.join(last['reasons'])}). "
            f"It can be approved again only on evidence that ends {until:%Y-%m-%d} or later: pick another "
            f"candidate, or wait")


def retire(key, reasons, fwd_days=None, path=None, log_path=None):
    """Retire a strategy (key 'IM' or 'IM|1D') by rule: it is halted (leaves the book) and logged, so it is not
    approved again on the same evidence (retired_block)."""
    daily = key.endswith('|1D')
    product = key[:-3] if daily else key
    why = 'retired by rule: ' + '; '.join(reasons)
    before = ((load_approved_daily(path) if daily else load_approved(path)).get(product) or {}).get('status', 'approved')
    rec = (set_status_daily(product, 'halted', why, path) if daily else set_status(product, 'halted', why, path))
    log_path = log_path or RETIRED_PATH
    log = load_retired(log_path)
    log.append({'key': key, 'product': product, 'candidate': rec['candidate'], 'daily': daily,
                'retired_at': datetime.now().strftime('%Y-%m-%d %H:%M'), 'reasons': list(reasons),
                'approved_at': rec.get('approved_at'), 'was': before, 'fwd_days': fwd_days})
    _save(log, log_path)
    return rec


def approve_daily(product, candidate, wf, path=None):
    """Record a daily-bar candidate (e.g. 'ATR@1D') as the product's daily strategy, next to its intraday one.
    The daily series' own evidence is stored (full-history Sharpe, years positive); the daily P&L is recomputed
    for the mean, std and longest losing run the Monitor needs. It starts on 'paper': the Monitor tracks it but it
    is not traded until promoted (promote_check), because a daily backtest's Sharpe was found not to predict the
    next six months."""
    from futures.backtest.walkforward import daily_pnl, max_units
    dd = current_daily(product, wf)
    ok, why = daily_gate(dd, candidate)
    if not ok:
        raise ValueError(why)
    blocked = retired_block(product, candidate, dd.get('end'), daily=True)
    if blocked:
        raise ValueError(blocked)
    row = dd['rows'][candidate]
    strategy, timeframe = candidate.split('@')
    units = max_units(strategy)
    # A daily strategy holds overnight: its cost is the daily run's (spread + ordinary close fee), not the intraday
    # cost_bp of the walk-forward (open + close-today). Older daily results carry neither: fall back to it.
    hs = dd.get('half_spread_bp')
    cost = dd.get('cost_bp', wf['cost_bp'])
    pnl = (daily_pnl(product, strategy, hs, dd.get('exits'), fees=product) if hs is not None
           else daily_pnl(product, strategy, cost, dd.get('exits'))) / units   # return on the full position
    path = path or DAILY_PATH
    data = _read(path)
    data[product] = {
        'strategy': strategy, 'timeframe': timeframe, 'candidate': candidate, 'session': 'daily',
        'approved_at': datetime.now().strftime('%Y-%m-%d %H:%M'), 'cost_bp': cost, 'half_spread_bp': hs,
        'exits': dd.get('exits'),
        'wf_run_at': wf['run_at'], 'wf_last_day': dd['end'], 'series_start': dd['start'],
        'pooled_sharpe': row['pooled'], 'sharpe_se': row['se'], 'recent_sharpe': row['recent'], 'days': row['days'],
        'years_positive': row['years_positive'], 'years': row['years'], 'trades': row['trades'], 'win': row['win'],
        'payoff': row['payoff'], 'expectancy_bp': row['expectancy_bp'], 'base_pooled': row.get('base_pooled'),
        'status': 'paper',
        'status_reason': 'new daily approval: paper until promoted in the Monitor',
        'status_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'daily_mean': float(pnl.mean()) if len(pnl) else None, 'daily_std': float(pnl.std()) if len(pnl) > 1 else None,
        'max_streak': _longest_losing_run(pnl), 'max_dd': max_drawdown(pnl), 'max_units': units,
    }
    _save(data, path)
    return data[product]


def current_daily(product, wf):
    """The walk-forward's daily result, recomputed with the daily safety stop when it predates it (no 'stop_rule'
    key: those rows were scored with no stop, so approving from them would store evidence of another strategy)."""
    from futures.backtest.walkforward import run_daily
    dd = wf.get('daily')
    if not dd or 'stop_rule' in dd:
        return dd
    hs = dd.get('half_spread_bp')
    recent = min((c['start'] for c in (wf.get('contracts') or {}).values() if c.get('start')), default=None)
    return run_daily(product, dd.get('cost_bp', wf.get('cost_bp')) if hs is None else wf.get('cost_bp'),
                     recent, half_spread=hs) or dd


def add_daily_stop(product, path=None):
    """Give an existing daily approval the daily safety stop (walkforward.daily_stop) and restate its backtest
    evidence with it. The forward start (wf_last_day), status and approval time are kept."""
    from futures.backtest.walkforward import daily_pnl, max_units, run_daily
    path = path or DAILY_PATH
    data = _read(path)
    rec = data.get(product)
    if rec is None:
        raise ValueError(f"{product} has no approved daily strategy")
    hs = rec.get('half_spread_bp')
    dd = run_daily(product, rec['cost_bp'], half_spread=hs)
    if dd is None or rec['candidate'] not in dd['rows']:
        raise ValueError(f"{product}: no daily result for {rec['candidate']}")
    row, units = dd['rows'][rec['candidate']], rec.get('max_units', max_units(rec['strategy']))
    pnl = (daily_pnl(product, rec['strategy'], hs, dd['exits'], fees=product) if hs is not None
           else daily_pnl(product, rec['strategy'], rec['cost_bp'], dd['exits'])) / units
    rec.update(
        exits=dd['exits'], pooled_sharpe=row['pooled'], sharpe_se=row['se'], days=row['days'],
        years_positive=row['years_positive'], years=row['years'], trades=row['trades'], win=row['win'],
        payoff=row['payoff'], expectancy_bp=row['expectancy_bp'], base_pooled=row['base_pooled'],
        daily_mean=float(pnl.mean()) if len(pnl) else None, daily_std=float(pnl.std()) if len(pnl) > 1 else None,
        max_streak=_longest_losing_run(pnl), max_dd=max_drawdown(pnl), stop_added_at=datetime.now().strftime('%Y-%m-%d %H:%M'))
    _save(data, path)
    return rec


def remove_daily(product, path=None):
    path = path or DAILY_PATH
    data = _read(path)
    if product not in data:
        raise ValueError(f"{product} has no approved daily strategy")
    rec = data.pop(product)
    _save(data, path)
    return rec


def set_status_daily(product, status, reason, path=None):
    if status not in STATUSES:
        raise ValueError(f"unknown status {status}")
    path = path or DAILY_PATH
    data = _read(path)
    if product not in data:
        raise ValueError(f"{product} has no approved daily strategy")
    data[product].update(status=status, status_reason=reason, status_at=datetime.now().strftime('%Y-%m-%d %H:%M'))
    _save(data, path)
    return data[product]


def candidate_exits(wf, candidate):
    """The stop / target a walk-forward candidate was scored with (its own when exits were searched)."""
    row = (wf.get('rows') or {}).get(candidate) or {}
    if 'exits' in row:
        return row['exits']
    return None if wf.get('exits') == 'search' else wf.get('exits')


def max_drawdown(pnl):
    """Largest peak-to-trough fall of the cumulative daily P&L (a positive fraction of notional; 0 when it never
    falls). The peak includes the start, so a loss from day one counts."""
    cum = pd.Series(pnl, dtype=float).fillna(0.0).cumsum().to_numpy()
    if not len(cum):
        return 0.0
    import numpy as np
    peak = np.maximum.accumulate(np.r_[0.0, cum])[1:]
    return float((peak - cum).max())


def _longest_losing_run(pnl):
    """Longest run of consecutive losing days in the walk-forward P&L (flat days skipped); None without P&L."""
    best = cur = 0
    for v in pnl[pnl != 0]:
        cur = cur + 1 if v < 0 else 0
        best = max(best, cur)
    return best if len(pnl) else None


def approve(product, candidate, wf, path=None, force=False):
    """Record `candidate` (e.g. 'SAR@30min') as the product's approved strategy. Refuses a candidate
    that did not pass the gates in the walk-forward run `wf`.

    A night + day run (wf['session']) approves the strategy on night + day bars. Its only extra gate is the
    number of trade days that had a night session; force=True overrides that one gate (and records the
    override), never the day gates."""
    row = (wf.get('rows') or {}).get(candidate)
    if row is None:
        raise ValueError(f"{candidate} is not in the walk-forward result")
    from futures.backtest.walkforward import max_units
    if max_units(candidate) > 1:
        raise ValueError(f"{candidate} scales in and out in units (up to {max_units(candidate):g}); the intraday "
                         f"tickets trade one position per signal, so only its daily version can be approved")
    night = wf.get('session') == 'night+day'
    if night:
        if not row.get('passes_ex_night'):
            raise ValueError(f"{candidate} fails the day gates: not even a forced approval is allowed")
        if not row['passes'] and not force:
            raise ValueError(f"{candidate} has {wf.get('night_days', 0)} night days, "
                             f"{(wf.get('gates') or {}).get('min_night_days')} are needed: use Force approve")
    elif not row['passes']:
        raise ValueError(f"{candidate} does not pass the approval gates")
    blocked = retired_block(product, candidate, wf.get('last_day'))
    if blocked:
        raise ValueError(blocked)
    path = path or APPROVED_PATH
    strategy, timeframe = candidate.split('@')
    pnl = pd.Series(((wf.get('daily_pnl') or {}).get(candidate)) or {}, dtype=float)
    data = load_approved(path)
    data[product] = {
        'strategy': strategy, 'timeframe': timeframe, 'candidate': candidate,
        'approved_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'cost_bp': wf['cost_bp'], 'exits': candidate_exits(wf, candidate), 'wf_run_at': wf['run_at'], 'wf_last_day': wf['last_day'],
        'pooled_sharpe': row['pooled'], 'sharpe_se': row['se'], 'per_contract': row['per_contract'],
        'trades': row['trades'], 'win': row['win'], 'payoff': row['payoff'],
        'expectancy_bp': row['expectancy_bp'], 'status': 'approved',
        'session': 'night+day' if night else 'day',
        **({'night_days': wf.get('night_days'), 'forced': not row['passes'],
            'continuous': bool(wf.get('continuous'))} if night else {}),
        'daily_mean': float(pnl.mean()) if len(pnl) else None, 'daily_std': float(pnl.std()) if len(pnl) > 1 else None,
        'max_streak': _longest_losing_run(pnl), 'max_dd': max_drawdown(pnl) if len(pnl) else None,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    return data[product]


def remove(product, path=None):
    """Delete a product's approval record entirely (unlike a halt, nothing is kept). Returns the removed
    record. It only returns through a fresh walk-forward and approve()."""
    path = path or APPROVED_PATH
    data = load_approved(path)
    if product not in data:
        raise ValueError(f"{product} is not approved")
    rec = data.pop(product)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    return rec


def set_status(product, status, reason, path=None):
    """Set an approved product's status ('approved' | 'paper' | 'watch' | 'halted'). A halted product only
    returns through a fresh walk-forward and approve()."""
    if status not in STATUSES:
        raise ValueError(f"unknown status {status}")
    path = path or APPROVED_PATH
    data = load_approved(path)
    if product not in data:
        raise ValueError(f"{product} is not approved")
    data[product].update(status=status, status_reason=reason, status_at=datetime.now().strftime('%Y-%m-%d %H:%M'))
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    return data[product]
