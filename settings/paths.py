#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Path and directory configuration used across the project.
"""
from pathlib import Path
import os
import sys

# Base path is the project root (bin-new)
PATH = Path(__file__).parent.parent

# Ensure PATH is importable if needed by legacy code
if str(PATH) not in sys.path:
    sys.path.insert(0, str(PATH))

from settings import account

# Data/input/output directories (relative to project root)
DIR_INPUT = PATH.joinpath(r'../input').resolve()
DIR_OUTPUT = PATH.joinpath(r'../output').resolve()
DIR_DATA = PATH.joinpath(r'../database').resolve()

# One server per account (settings/account.py). Onshore keeps its files at the top of ../input; any other
# account keeps its own in ../input/accounts/<id>/, and writes the shared files only while onshore is off.
ACCOUNT = account.current_id()
DIR_ACCOUNT = DIR_INPUT if account.is_onshore() else DIR_INPUT / 'accounts' / ACCOUNT


def account_path(name: str) -> Path:
    """A file that belongs to this account: books, tickets, inventory, saved backtests, desk sizing.
    A new name must also be covered by account.ONSHORE_PRIVATE."""
    return DIR_ACCOUNT / name


if not account.is_onshore() and not (DIR_INPUT / 'accounts' / f'{ACCOUNT}.json').is_file():
    raise RuntimeError(f'No account profile {DIR_INPUT / "accounts" / (ACCOUNT + ".json")}')

# Holdings ledger, borrow book and code map written by Summary > Tickets. Inside ../input so they sync together with
# ticket_book.json and inventory.xlsx (the user's choice 2026-12-08). Override with FI_INVENTORY_DIR.
DIR_INVENTORY = (Path(os.environ.get('FI_INVENTORY_DIR') or PATH.joinpath(r'../input/inventory')).resolve()
                 if account.is_onshore() else account_path('inventory'))
DIR_MODELS = DIR_INPUT / 'models'  # trained model artefacts (.joblib)
DIR_MODELS.mkdir(parents=True, exist_ok=True)
DIR_ALPHA_PARAMS = DIR_INPUT / 'alpha_params'  # saved per-instrument backtest params/regime schedules
DIR_ALPHA_PARAMS.mkdir(parents=True, exist_ok=True)

if not account.is_onshore():
    from settings import write_guard
    (DIR_ACCOUNT / 'alpha_params').mkdir(parents=True, exist_ok=True)
    write_guard.install(protected=[DIR_INPUT, DIR_DATA], allowed=[DIR_ACCOUNT],
                        private=[DIR_INPUT / name for name in account.ONSHORE_PRIVATE],
                        shared_work=account.does_shared_work)
