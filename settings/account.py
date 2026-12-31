"""Which account this process serves, and the account profiles.

One server per account: ``python main.py daily-web --account offshore`` (or ``FI_ACCOUNT=offshore``).
``onshore`` is the original setup; its files stay at the top of ``../input``. Every other account keeps its
own books, tickets, inventory, saved backtests and desk sizing in ``../input/accounts/<id>/`` and reads the
market data, models and saved parameters shared with onshore. ``../input/accounts/<id>.json`` is the profile.

Shared work (market data, EOD, model training, the live fetch) is done by the onshore server. When it is not
running, another account's server does it, and hands it back as soon as onshore starts. Each server holds a
lock file in ``runs/`` while it runs; the operating system frees it even after a crash.

No imports from ``settings.paths`` here: main.py reads this before anything else is loaded.
"""
import json
import os
import re
import time
from pathlib import Path

ONSHORE = 'onshore'
SHARED_WORK_MESSAGE = 'Onshore is running and does the shared work: do this from the Onshore entrance.'

# Onshore's own files, as name prefixes under ../input. No other account may ever write these, also when it
# does the shared work. A file saved through account_path() must be covered here (tests/test_accounts.py).
ONSHORE_PRIVATE = (
    'accounts', 'summary_', 'beta_book', 'alpha_book', 'ticket_', 'borrow_book', 'inventory', 'confirmations',
    'trade', 'positions.pkl', 'alpha_decision_log', 'alpha_core_seed', 'Alpha-candidates', 'asset_pool',
    'multiasset_backtest', 'rfbt_run_cache', 'alpha_params/alpha_portfolio_backtest', 'futures_desk/manual',
    'futures_desk/portfolio', 'futures_desk/desk_settings',
)
_LOCK_DIR = Path(__file__).resolve().parent.parent / 'runs'
_held = None
_checked = (float('-inf'), False)
_BUILTIN = {ONSHORE: {'label': 'Onshore', 'port': 8080}}


def current_id() -> str:
    account = (os.environ.get('FI_ACCOUNT') or ONSHORE).strip().lower()
    if not re.fullmatch(r'[a-z0-9_-]+', account):
        raise ValueError(f'FI_ACCOUNT must be letters, digits, - or _: {account!r}')
    return account


def is_onshore() -> bool:
    return current_id() == ONSHORE


def _try_lock(account: str):
    """The open, locked file, or None when another process holds it."""
    _LOCK_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(_LOCK_DIR / f'server_{account}.lock', 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def mark_running() -> bool:
    """Hold this account's lock until the process ends. False when another server of it already runs."""
    global _held
    for _ in range(20):   # another server may be looking at the lock at this very moment
        _held = _held or _try_lock(current_id())
        if _held:
            return True
        time.sleep(0.1)
    return False


def is_running(account: str) -> bool:
    if _held and account == current_id():
        return True
    fh = _try_lock(account)
    if fh is None:
        return True
    fh.close()   # frees it again
    return False


def does_shared_work() -> bool:
    """Whether this process may write the shared data now: onshore always, others while onshore is off."""
    global _checked
    if is_onshore():
        return True
    now = time.monotonic()
    if now - _checked[0] > 1.0:
        _checked = (now, not is_running(ONSHORE))
    return _checked[1]


def load_profiles(input_dir: Path) -> dict:
    """{id: profile} for every ``accounts/*.json``; onshore is always there and listed first."""
    profiles = {k: dict(v) for k, v in _BUILTIN.items()}
    for path in sorted((Path(input_dir) / 'accounts').glob('*.json')):
        profiles.setdefault(path.stem, {}).update(json.loads(path.read_text(encoding='utf-8')))
    for account, profile in profiles.items():
        profile.setdefault('label', account.title())
    return profiles


def switch_url(profiles: dict, current: str, scheme: str, host: str, running=is_running) -> str:
    """Where the header's account label goes: the other account's dashboard, or the cover page ('/') when
    there is no single other account, its server is off, or it has no address reachable from `host`."""
    others = [k for k, v in profiles.items() if k != current and v.get('port')]
    if len(others) != 1 or not running(others[0]):
        return '/'
    profile = profiles[others[0]]
    name = host if host.endswith(']') else host.rsplit(':', 1)[0]
    public = profile.get('public_urls', {}).get(name)
    if public:
        return public.rstrip('/') + '/dashboard/'
    if name == 'localhost' or name.endswith('.local') or re.fullmatch(r'[0-9.]+|\[.*\]', name):
        return f"{scheme}://{name}:{profile['port']}/dashboard/"
    return '/'
