#!/usr/bin/env bash
# AtlasNexus — offshore account on its own (Mac)
# Runs only the offshore server. While the onshore server is off, this one refreshes the shared market data,
# runs EOD and the live monitor. START_mac.command starts both accounts instead.

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$SCRIPT_DIR"

# ── 1. Conda environment ─────────────────────────────────────────
echo "[1/2] Activating conda environment 'prod'..."

CONDA_BIN=""
if command -v conda >/dev/null 2>&1; then
    CONDA_BIN="$(command -v conda)"
elif [[ -x "$HOME/opt/anaconda3/bin/conda" ]]; then
    CONDA_BIN="$HOME/opt/anaconda3/bin/conda"
elif [[ -x "$HOME/anaconda3/bin/conda" ]]; then
    CONDA_BIN="$HOME/anaconda3/bin/conda"
elif [[ -x "$HOME/miniconda3/bin/conda" ]]; then
    CONDA_BIN="$HOME/miniconda3/bin/conda"
fi

if [[ -z "$CONDA_BIN" ]]; then
    echo "ERROR: Could not find conda. Install Anaconda or Miniconda first."
    read -rp "Press enter to exit..."; exit 1
fi

eval "$("$CONDA_BIN" shell.bash hook)" 2>/dev/null
if ! conda activate prod 2>/dev/null; then
    echo "ERROR: Could not activate conda env 'prod'."
    echo "       Run: conda create -n prod python=3.13"
    read -rp "Press enter to exit..."; exit 1
fi
echo "      OK"
echo ""

# ── 2. Offshore server (foreground) ──────────────────────────────
echo "[2/2] Starting the offshore server: http://127.0.0.1:8082"
echo "Press Ctrl+C to stop."
echo ""
FI_SHOW_LOG_WINDOW=0 FI_OPEN_BROWSER=1 python main.py daily-web --account offshore || true
echo ""
echo "Offshore server stopped. Press enter to close."
read -r
