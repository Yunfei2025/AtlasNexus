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

# Data/input/output directories (relative to project root)
DIR_INPUT = PATH.joinpath(r'../input').resolve()
DIR_OUTPUT = PATH.joinpath(r'../output').resolve()
DIR_DATA = PATH.joinpath(r'../database').resolve()
# Holdings ledger, borrow book and code map written by Summary > Tickets. Inside ../input so they sync together with
# ticket_book.json and inventory.xlsx (the user's choice 2026-12-08). Override with FI_INVENTORY_DIR.
DIR_INVENTORY = Path(os.environ.get('FI_INVENTORY_DIR') or PATH.joinpath(r'../input/inventory')).resolve()
DIR_MODELS = DIR_INPUT / 'models'  # trained model artefacts (.joblib)
DIR_MODELS.mkdir(parents=True, exist_ok=True)
DIR_ALPHA_PARAMS = DIR_INPUT / 'alpha_params'  # saved per-instrument backtest params/regime schedules
DIR_ALPHA_PARAMS.mkdir(parents=True, exist_ok=True)