"""Account separation: who may write where, and that onshore paths did not move."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from settings import account
from settings.paths import DIR_ACCOUNT, DIR_INPUT, DIR_INVENTORY, account_path
from settings.write_guard import AccountWriteError, make_check

ROOT = Path(__file__).resolve().parents[1]


def test_onshore_files_stay_where_they_were():
    assert DIR_ACCOUNT == DIR_INPUT
    assert account_path('ticket_book.json') == DIR_INPUT / 'ticket_book.json'
    if not os.environ.get('FI_INVENTORY_DIR'):
        assert DIR_INVENTORY == DIR_INPUT / 'inventory'


def test_check_allows_only_the_account_folder(tmp_path):
    shared, own = tmp_path / 'input', tmp_path / 'input' / 'accounts' / 'offshore'
    own.mkdir(parents=True)
    check = make_check(protected=[shared], allowed=[own])
    check(own / 'ticket_book.json')
    check(tmp_path / 'elsewhere.txt')
    check(3)   # an already open file descriptor
    for path in (shared / 'ticket_book.json', shared / 'accounts' / 'onshore.json',
                 own / '..' / '..' / 'ticket_book.json', shared / 'ACCOUNTS' / 'other' / 'x',
                 str(own) + '-old/x'):
        with pytest.raises(AccountWriteError):
            check(path)


def test_installed_guard_blocks_python_and_pyarrow_writes(tmp_path):
    # in a subprocess: an audit hook cannot be removed once installed
    code = '''
import os, sys
from pathlib import Path
import pandas as pd
from settings import write_guard
root = Path(sys.argv[1]); own = root / 'own'; own.mkdir()
(root / 'book.json').write_text('original')
write_guard.install(protected=[root], allowed=[own])
df = pd.DataFrame({'a': [1]})
for name, fn in {'text': lambda: (root / 'book.json').write_text('x'),
                 'parquet': lambda: df.to_parquet(root / 'b.parquet'),
                 'pickle': lambda: df.to_pickle(root / 'b.pkl'),
                 'remove': lambda: os.remove(root / 'book.json'),
                 'replace': lambda: os.replace(own / 'n', root / 'book.json'),
                 'mkdir': lambda: (root / 'new').mkdir()}.items():
    try:
        fn()
    except PermissionError:
        continue
    sys.exit('not blocked: ' + name)
assert (root / 'book.json').read_text() == 'original'
root.mkdir(exist_ok=True)
(own / 'mine.json').write_text('ok')
df.to_parquet(own / 'mine.parquet')
'''
    run = subprocess.run([sys.executable, '-c', code, str(tmp_path)], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ, 'FI_ACCOUNT': 'onshore'})
    assert run.returncode == 0, run.stderr


def test_account_ids_and_profiles(tmp_path, monkeypatch):
    monkeypatch.setenv('FI_ACCOUNT', '../onshore')
    with pytest.raises(ValueError):
        account.current_id()
    (tmp_path / 'accounts').mkdir()
    (tmp_path / 'accounts' / 'offshore.json').write_text('{"port": 8082}', encoding='utf-8')
    profiles = account.load_profiles(tmp_path)
    assert list(profiles) == ['onshore', 'offshore']
    assert profiles['offshore'] == {'port': 8082, 'label': 'Offshore'}


def test_shared_work_opens_shared_files_but_never_onshore_books(tmp_path):
    shared, own = tmp_path / 'input', tmp_path / 'input' / 'accounts' / 'offshore'
    own.mkdir(parents=True)
    working = {'on': True}
    check = make_check([shared], [own], [shared / n for n in account.ONSHORE_PRIVATE], lambda: working['on'])
    for name in ('factor-rates.pkl', 'TBond-spds.pkl', 'alpha_params/saved_alpha_state.pkl', 'models/m.joblib',
                 'futures_desk/approved.json', 'Alpha-spreadsrt.pkl'):
        check(shared / name)
    for name in ('ticket_book.json', 'inventory/ticket_ledger.csv', 'inventory.xlsx.bak', 'accounts/onshore.json',
                 'futures_desk/desk_settings.json.tmp', 'alpha_params/alpha_portfolio_backtest_core.pkl'):
        with pytest.raises(AccountWriteError):
            check(shared / name)
    working['on'] = False
    with pytest.raises(AccountWriteError):
        check(shared / 'factor-rates.pkl')


def test_every_per_account_file_is_on_the_private_list():
    import re
    from multiasset import storage
    from web.tabs.alpha.data import core_seed, saved_portfolio_backtest as spb
    from web.tabs.beta.callbacks.backtest_rfbt import _cache
    from web.tabs.futures_desk import approvals, live_desk
    from web.tabs.risk import holdings_ledger, inventory_files
    names = set()
    for folder in ('web', 'multiasset', 'utils', 'curves', 'futures', 'factors', 'pairs', 'derivatives'):
        for path in (ROOT / folder).rglob('*.py'):
            names |= set(re.findall(r"account_path\(f?'([^']*)'\)", path.read_text(encoding='utf-8-sig')))
    names -= {'', 'alpha_params', 'futures_desk'}   # folders; the files in them are listed below
    files = [spb._result_path(), core_seed._seed_path(), _cache._pkl_path(DIR_INPUT), storage.LAST_POOL_FILE,
             storage.HISTORY_DIR, storage.LAST_BACKTEST_FILE, approvals.PORTFOLIO_PATH, live_desk._settings_path(),
             approvals.account_desk_dir() / 'manual', holdings_ledger.LEDGER_FILE, inventory_files.BORROW_FILE]
    names |= {Path(f).relative_to(DIR_INPUT).as_posix() for f in files}
    names |= {Path(f).relative_to(DIR_INPUT).as_posix() for f in map(spb._result_path_for, spb._COMPONENT_FILES)}
    assert len(names) > 20
    assert [n for n in names if not n.startswith(account.ONSHORE_PRIVATE)] == []


def test_shared_work_is_handed_over(tmp_path, monkeypatch):
    monkeypatch.setattr(account, '_LOCK_DIR', tmp_path)
    monkeypatch.setenv('FI_ACCOUNT', 'offshore')

    def owns():
        monkeypatch.setattr(account, '_checked', (float('-inf'), False))
        return account.does_shared_work()

    assert owns()
    code = ('import sys; from pathlib import Path; from settings import account; '
            'account._LOCK_DIR = Path(sys.argv[1]); print(account.mark_running(), flush=True); sys.stdin.read()')
    onshore = subprocess.Popen([sys.executable, '-c', code, str(tmp_path)], cwd=ROOT, text=True,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               env={**os.environ, 'FI_ACCOUNT': 'onshore'})
    try:
        assert onshore.stdout.readline().strip() == 'True'
        assert not owns()
    finally:
        onshore.kill()   # a crash must free the lock too
        onshore.wait()
    assert owns()


def test_switch_url():
    from settings import account
    profiles = {'onshore': {'port': 8080, 'public_urls': {'off.example.org': 'https://on.example.org/'}},
                'offshore': {'port': 8082}}
    up, down = (lambda k: True), (lambda k: False)
    url = account.switch_url
    assert url(profiles, 'onshore', 'http', '127.0.0.1:8080', up) == 'http://127.0.0.1:8082/dashboard/'
    assert url(profiles, 'offshore', 'http', 'off.example.org', up) == 'https://on.example.org/dashboard/'
    assert url(profiles, 'onshore', 'https', 'unknown.example.org', up) == '/'
    assert url(profiles, 'onshore', 'http', 'localhost:8080', down) == '/'
    assert url({'onshore': {'port': 8080}}, 'onshore', 'http', 'localhost:8080', up) == '/'
