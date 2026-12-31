"""Background callbacks and utility routines for Dash server."""

from __future__ import annotations

import datetime
import json
import os
import sys
import pathlib
import time
import logging

logger = logging.getLogger(__name__)

# Optional import-time logging
if os.environ.get('WEB_LOG_TIMINGS','0') == '1':
    _import_start = time.time()
    logger.info('Importing web.core.scripts...')
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Mapping

import re
import pandas as pd
from dash.dependencies import Input, Output, State

# Setup paths
project_root = pathlib.Path(__file__).resolve().parent.parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from web.core.server import app  # noqa: E402
from web.core.load import t_int, DATA_PATH
from settings import account
from settings.fixed_income import BondConfig
from settings.general import DateConfig, TradingHoursConfig
from settings.paths import DIR_INPUT
from utils.pickle_compat import read_pickle_compat

# Curve refreshers are imported lazily inside _autoruns1_tick() so that this
# module loads in ~ms at startup. The first refresh tick pays the import cost
# once; subsequent ticks hit the already-loaded modules.
REFRESHERS_AVAILABLE = True

if os.environ.get('WEB_LOG_TIMINGS','0') == '1':
    logger.info('web.core.scripts import took %.3fs', time.time() - _import_start)

# ---------------------------------------------------------------------------
# Bounded pickle cache
# ---------------------------------------------------------------------------
# mtime-keyed: {path: (mtime_float, object)}. Capped at _PICKLE_CACHE_MAX
# entries (LRU by insertion order via dict) to prevent unbounded growth when
# many large pickle files are loaded over a long session.
_PICKLE_CACHE_MAX = 64
_PICKLE_CACHE: dict[str, tuple[float, Any]] = {}

BOND_TYPES = ("TBond", "CBond")


def _newissue_issuer_from_ticker(ticker: str) -> str | None:
    """Resolve 'CGB'/'CDB' for a NewIssue ticker from its leg bond codes."""
    m = re.match(r'^[^:]+:[^:]+:([^|]+)\|(.+)$', str(ticker))
    if not m:
        return None
    try:
        from web.tabs.alpha.data.loaders import _issuer_class_for_bond_id
    except Exception:
        return None
    return _issuer_class_for_bond_id(m.group(1)) or _issuer_class_for_bond_id(m.group(2))


def _short_newissue_label(ticker: str, issuer_class: str | None = None) -> str:
    """Map '<tenor>:<stage>:<leg1>|<leg2>' -> compact NewIssue label.

    *issuer_class* ('CGB'/'CDB', from the StatInfo row) qualifies the label as
    e.g. ``OTROFR1-CGB10Y`` so the CGB and CDB cohorts of one tenor stay
    distinct bars — they are different instruments. Omitted only when the
    issuer is unknown.
    """
    m = re.match(r'^([^:]+):([^:]+):([^|]+)\|(.+)$', str(ticker))
    if not m:
        return str(ticker)
    tenor, stage, _leg1, _leg2 = m.group(1), m.group(2), m.group(3), m.group(4)
    issuer = str(issuer_class) if issuer_class and pd.notna(issuer_class) else ''
    bucket = f"{issuer}{tenor}"
    return f"{_newissue_stage_display(stage)}-{bucket}"


def _newissue_stage_display(stage: str) -> str:
    """Compact display form of a NewIssue stage key, e.g. 'ofr2_ofr1' ->
    'OFR2OFR1'. Mirrors web/tabs/alpha/data/loaders.py's
    to_newissue_stage_label/_ofr_ladder_stage_label -- kept as a separate
    small function here (rather than importing that module, which pulls in
    the whole alpha data-loader layer) since this file's stage_map used to
    plainly stage.upper() unknown stages, which left the underscore in
    'ofr2_ofr1'.upper() == 'OFR2_OFR1' instead of collapsing it to
    'OFR2OFR1' the way NIBOTR/OTROFR1 already do.
    """
    stage_map = {
        'nib_otr': 'NIBOTR',
        'otr_ofr1': 'OTROFR1',
    }
    if stage in stage_map:
        return stage_map[stage]
    m = re.match(r'^ofr(\d+)_ofr1$', stage)
    if m:
        return f'OFR{m.group(1)}OFR1'
    return stage.replace('_', '').upper()

_locks = {
    "initialise": threading.Lock(),
    "autoruns1": threading.Lock(),
    "autoruns2": threading.Lock(),
}

# Cached status strings exposed to UI callbacks. The periodic refresh thread
# writes here; Dash callbacks just read. Replaces the old DiskcacheManager
# subprocess flow, which deadlocked on Windows because multiprocess spawn
# re-imports this module in a fresh interpreter.
_status_state: dict[str, Any] = {
    "initialise": "",
    "autoruns1": "Initialising...",
    "autoruns2": None,
}
_status_lock = threading.Lock()

DIRECT_CALLS_AVAILABLE = REFRESHERS_AVAILABLE


def _wind_refresh_paused() -> bool:
    """Return True while the Wind cooldown is active and background refresh should be skipped."""
    try:
        from data.providers.retrieve import _wind_backoff_active
        return bool(_wind_backoff_active())
    except Exception:
        return False


def _set_status(key: str, value: Any) -> None:
    with _status_lock:
        _status_state[key] = value


def _get_status(key: str) -> Any:
    with _status_lock:
        return _status_state.get(key)


class Utils:
    """Utility functions for file operations and parallel execution."""

    @staticmethod
    def get_mtime_date(path_obj: pathlib.Path | str) -> datetime.date | None:
        try:
            # Accept either a pathlib.Path or a string path. Convert to Path to
            # ensure we can call .stat() without raising AttributeError when
            # callers pass a plain string (common with os.path.join calls).
            p = pathlib.Path(path_obj)
            return datetime.datetime.fromtimestamp(p.stat().st_mtime).date()
        except FileNotFoundError:
            return None

    @staticmethod
    def load_pickle_cached(path_obj: pathlib.Path | str) -> Any | None:
        path = str(path_obj)
        try:
            mtime = os.path.getmtime(path)
        except FileNotFoundError:
            return None

        cached = _PICKLE_CACHE.get(path)
        if cached and cached[0] == mtime:
            return cached[1]

        try:
            obj = read_pickle_compat(path)
            # Enforce LRU cap: evict oldest entry when limit is reached.
            if len(_PICKLE_CACHE) >= _PICKLE_CACHE_MAX and path not in _PICKLE_CACHE:
                oldest_key = next(iter(_PICKLE_CACHE))
                del _PICKLE_CACHE[oldest_key]
            _PICKLE_CACHE[path] = (mtime, obj)
            return obj
        except Exception as e:
            print(f"Error loading {path}: {e}")
            return None

    @staticmethod
    def run_parallel_tasks(tasks, max_workers=4):
        if not tasks:
            return

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(task) for task in tasks]
            for future in futures:
                try:
                    future.result()
                except Exception as e:
                    print(f"Task failed: {e}")

def is_business_hours() -> bool:
    now = datetime.datetime.now()
    return (9 <= now.hour <= 18) and (now.weekday() <= 5)


def run_initialise() -> str:
    if not _locks["initialise"].acquire(blocking=False):
        return "Initialising (already running)..."
    try:
        if not DIRECT_CALLS_AVAILABLE:
            return "Error: Direct API calls not available. Please check imports."

        t = datetime.datetime.today()
        in_init_window = (
            (t.hour >= TradingHoursConfig.START_HOUR)
            and (t.hour <= TradingHoursConfig.INIT_END_HOUR)
            and (t.weekday() <= 4)
        )

        if not in_init_window:
            logger.info(
                "Startup initialisation skipped: current time %02d:00 is outside trading window %02d:00-%02d:59.",
                t.hour,
                TradingHoursConfig.START_HOUR,
                TradingHoursConfig.INIT_END_HOUR,
            )
            return "Initialisation deferred until trading window."

        try:
            from engine.context import build_run_config
            from engine.data_update import ensure_daily_required_updates

            cfg = build_run_config(project_root=project_root, mode="data", asof=t.date())
            refreshed = ensure_daily_required_updates(cfg)
            if refreshed:
                print(f"Daily required data refreshed: {', '.join(refreshed)}")
        except Exception:
            logger.exception("WARNING: Daily required data refresh failed")

        try:
            from curves.utils.retrieve import updateInstrumentDef
            updateInstrumentDef(asof=None, on_demand=True)
        except Exception:
            logger.exception("WARNING: updateInstrumentDef failed")

        if in_init_window:
            print("Updating database and running generators...")
            try:
                from curves import initialise as curves_initialise
                status = curves_initialise.main()
                if isinstance(status, str) and status:
                    return status
            except ImportError as e:
                error_msg = f"Could not import curves.initialise: {e}"
                print(error_msg)
                return error_msg
        return "Finished Curve Initialisation."
    except Exception:
        error_msg = "Initialisation failed"
        logger.exception(error_msg)
        return error_msg
    finally:
        try:
            _locks["initialise"].release()
        except RuntimeError:
            pass

def _autoruns1_tick() -> None:
    """One iteration of the periodic refresh — safe to call from a thread.

    Body of the original ``autoruns1`` Dash callback, hoisted out so it runs
    in a plain daemon thread instead of a Dash background-callback subprocess
    (which is unreliable on Windows under DiskcacheManager).

    Refreshers are imported lazily here (not at module level) so the web app
    starts in ~ms. The first tick pays the import cost once; Python's module
    cache means subsequent ticks are free.
    """
    if not _locks["autoruns1"].acquire(blocking=False):
        logger.info("Intraday refresh skipped: the previous refresh is still running.")
        return
    try:
        if _wind_refresh_paused():
            logger.warning("Intraday refresh skipped: Wind is in cooldown after repeated failures.")
            _set_status("autoruns1", "Wind refresh paused: retrying after cooldown")
            return

        if not DIRECT_CALLS_AVAILABLE:
            _set_status("autoruns1", "Error: Direct API calls not available")
            return

        t = datetime.datetime.today()
        date_m = Utils.get_mtime_date(os.path.join(DIR_INPUT, "macro-px.pkl"))
        in_trading_window = (
            TradingHoursConfig.START_HOUR <= t.hour <= TradingHoursConfig.END_HOUR
            and DateConfig.is_cn_workday(t.date())
        )
        in_credit_window = (
            TradingHoursConfig.CREDIT_START_HOUR <= t.hour <= TradingHoursConfig.CREDIT_END_HOUR
            and t.date() == date_m
        )

        if not in_trading_window:
            reasons = []
            if not TradingHoursConfig.START_HOUR <= t.hour <= TradingHoursConfig.END_HOUR:
                reasons.append(
                    f"outside trading window {TradingHoursConfig.START_HOUR:02d}:00–{TradingHoursConfig.END_HOUR:02d}:59"
                )
            if not DateConfig.is_cn_workday(t.date()):
                reasons.append(f"{t.date().isoformat()} is not a CN workday")
            message = "Intraday refresh deferred: " + "; ".join(reasons)
            logger.info(message)
            _set_status("autoruns1", message)
            return

        if t.date() != date_m:
            # A stale/missing daily macro file must not block live bond quotes:
            # the Pricer reads these rtquo artifacts, and the rates refreshers
            # can still obtain current Wind quotes using the last saved curve.
            logger.info(
                "macro-px.pkl date is %s (expected %s); refreshing live bond quotes only.",
                date_m or "missing", t.date().isoformat(),
            )
            failed = []
            from curves.refreshers.rates import BondCurveRefresher
            with ThreadPoolExecutor(max_workers=len(BOND_TYPES)) as executor:
                futures = {
                    executor.submit(BondCurveRefresher.main, bond_type=btype): btype
                    for btype in BOND_TYPES
                }
                for future, btype in futures.items():
                    try:
                        future.result()
                    except Exception:
                        failed.append(btype)
                        logger.exception("Live %s quote refresh failed", btype)
            if failed:
                message = "Live bond quote refresh incomplete: " + ", ".join(failed)
            else:
                message = "Live TBond/CBond quotes refreshed; broader refresh deferred until today's macro data is available."
            logger.info(message)
            _set_status("autoruns1", message)
            return

        # Lazy imports — paid once on the first full refresh, cached by Python.
        from curves.refreshers.rates import BondCurveRefresher
        from curves.refreshers.credit import CreditSpreadRefresher
        from curves.refreshers.irs import IRSRefresher
        from curves.refreshers.stat import StatRefresher

        logger.info(
            "Intraday refresh started: asof=%s, macro-px.pkl=%s, credit_window=%s",
            t.date().isoformat(), date_m, in_credit_window,
        )

        Utils.run_parallel_tasks([
            lambda btype=btype: BondCurveRefresher.main(bond_type=btype)
            for btype in BOND_TYPES
        ])

        if in_credit_window:
            Utils.run_parallel_tasks([
                lambda obtype=obtype: CreditSpreadRefresher.main(other_bond_type=obtype)
                for obtype in BondConfig.INCLUDE_FILTERS.keys()
            ])

        IRSRefresher.main()
        StatRefresher.main()
        message = (
            "This app generates prices and statistics of Bonds and Swaps every "
            + str(int(t_int / 60e3))
            + "min. Data refreshed at: "
            + datetime.datetime.today().strftime("%Y-%m-%d %H:%M:%S")
        )
        logger.info("Intraday refresh completed: %s", message)
        _set_status("autoruns1", message)
    except Exception:
        error_msg = "Auto refresh failed"
        logger.exception(error_msg)
        _set_status("autoruns1", error_msg)
    finally:
        try:
            _locks["autoruns1"].release()
        except RuntimeError:
            pass


def _autoruns2_tick() -> None:
    """Long-interval refresh tick. Currently a no-op (legacy body disabled)."""
    if not _locks["autoruns2"].acquire(blocking=False):
        return
    try:
        if not DIRECT_CALLS_AVAILABLE:
            _set_status("autoruns2", "Error: Direct API calls not available")
            return
        # Legacy body intentionally left empty — preserves the previous
        # commented-out behavior of autoruns2.
    except Exception:
        error_msg = "Long auto refresh failed"
        logger.exception(error_msg)
        _set_status("autoruns2", error_msg)
    finally:
        try:
            _locks["autoruns2"].release()
        except RuntimeError:
            pass


_periodic_thread_started = threading.Event()


def start_periodic_refresh(interval_seconds: float | None = None) -> None:
    """Launch the daemon thread that drives autoruns1/autoruns2 periodically.

    Idempotent — calling more than once is a no-op. Runs entirely in-process,
    so it behaves identically on macOS and Windows (no subprocess spawn).
    """
    if _periodic_thread_started.is_set():
        return
    _periodic_thread_started.set()

    if interval_seconds is None:
        interval_seconds = max(1.0, t_int / 1000.0)

    long_interval_seconds = max(interval_seconds, 4.0 * interval_seconds)
    initial_delay_seconds = min(30.0, interval_seconds)
    logger.info(
        "Intraday refresh scheduler started: interval=%ss; first check in %ss.",
        int(interval_seconds), int(initial_delay_seconds),
    )

    def _loop() -> None:
        # Defer the first tick so startup `_bg_init` can finish first.
        time.sleep(initial_delay_seconds)
        last_long_tick = 0.0
        while True:
            try:
                if not account.does_shared_work():
                    _set_status("autoruns1", "Market data is refreshed by the onshore server")
                    time.sleep(interval_seconds)
                    continue
                if _wind_refresh_paused():
                    logger.warning("Periodic refresh paused: Wind is in cooldown after repeated failures.")
                    _set_status("autoruns1", "Wind refresh paused: retrying after cooldown")
                    time.sleep(max(5.0, interval_seconds))
                    continue
                _autoruns1_tick()
                now = time.monotonic()
                if now - last_long_tick >= long_interval_seconds:
                    _autoruns2_tick()
                    last_long_tick = now
            except Exception:
                logger.exception("Periodic refresh tick failed")
            time.sleep(interval_seconds)

    threading.Thread(
        target=_loop,
        daemon=True,
        name="atlas-periodic-refresh",
    ).start()


@app.callback(
    Output("container-button-1", "children"),
    Input("generate-button", "n_clicks"),
)
def initialise(n_clicks):
    """Manual re-init trigger. Runs work in a thread so the click returns fast."""
    if not n_clicks:
        return _get_status("initialise") or ""

    if not _locks["initialise"].locked():
        def _run() -> None:
            try:
                _set_status("initialise", run_initialise())
            except Exception as exc:
                _set_status("initialise", f"Initialisation failed: {exc}")

        threading.Thread(
            target=_run,
            daemon=True,
            name="atlas-manual-initialise",
        ).start()

    return _get_status("initialise") or "Initialising..."


@app.callback(
    Output("refresh-time", "children"),
    Input("data-refresh", "n_intervals"),
    State("container-button-1", "children"),
)
def autoruns1(interval, status_text):
    """UI-facing read of the latest periodic-refresh status."""
    if not status_text:
        return "Initialising..."
    return _get_status("autoruns1") or "Initialising..."


@app.callback(
    Output("hidden-div", "children"),
    Input("data-refresh-long", "n_intervals"),
    State("container-button-1", "children"),
)
def autoruns2(interval, status_text):
    if not status_text:
        return None
    return _get_status("autoruns2")


@app.callback(
    Output("realtime-data", "data"),
    Input("data-refresh", "n_intervals"),
)
def _json_default(o):
    """Datetime-like cells (e.g. the pair rows' last_leg_change) and numpy scalars are not JSON native; one such
    cell used to make the whole payload fail and every spread type show 'Waiting for data'."""
    if o is pd.NaT:
        return None
    if isinstance(o, (pd.Timestamp, datetime.datetime, datetime.date)):
        return o.strftime('%Y-%m-%d')
    if hasattr(o, 'item'):
        return o.item()
    return str(o)


def refresh(interval):
    data_rt: dict[str, Any] = {}
    for btype in ["TBond", "CBond"]:
        datart_dict = Utils.load_pickle_cached(os.path.join(DIR_INPUT,f"{btype}-spdsrt.pkl"))
        if isinstance(datart_dict, Mapping):
            data_rt[f"{btype}Curve"] = datart_dict["BondCurve"]
            data_rt[f"{btype}Swap"] = datart_dict["BondSwap"]

    irs_rt = Utils.load_pickle_cached(os.path.join(DIR_INPUT,"IRS-spdsrt.pkl"))
    if isinstance(irs_rt, Mapping):
        _irs_spreads = irs_rt['spreads']
        if hasattr(_irs_spreads, 'index'):
            _irs_spreads = _irs_spreads[~_irs_spreads.index.str.endswith('.IR')]
        data_rt['SwapSpread'] = _irs_spreads

    for btype in BondConfig.INCLUDE_FILTERS.keys():
        spd = Utils.load_pickle_cached(os.path.join(DIR_INPUT,f"{btype}-spdsrt.pkl"))
        data_rt[f"{btype}Spread"] = spd

    portspds = Utils.load_pickle_cached(os.path.join(DIR_INPUT,"Portfolio-spds.pkl"))
    if isinstance(portspds, Mapping):
        data_rt['AssetPCASpread'] = portspds.get('StatInfo', None)

    miscspds = Utils.load_pickle_cached(os.path.join(DIR_INPUT,"Misc-spdsrt.pkl"))
    if isinstance(miscspds, Mapping):
        data_rt['SectorPCASpread'] = miscspds.get('PCASpread', None)
        data_rt['BinarySpread'] = miscspds.get('BinarySpread', None)
    # Fallback: if runtime pkl is unavailable, synthesize current rows from the
    # static snapshot so the bar charts still show live-looking data.
    _misc_static_loaded = False
    _misc_static = None

    def _load_misc_static():
        nonlocal _misc_static_loaded, _misc_static
        if not _misc_static_loaded:
            _misc_static = Utils.load_pickle_cached(os.path.join(DIR_INPUT, "Misc-spds.pkl"))
            _misc_static_loaded = True
        return _misc_static

    if data_rt.get('BinarySpread') is None:
        try:
            ms = _load_misc_static()
            if isinstance(ms, Mapping):
                _bs = ms.get('BinarySpread', {})
                if isinstance(_bs, dict):
                    _spread = _bs.get('Spread')
                    _stat = _bs.get('StatInfo')
                    if isinstance(_spread, pd.DataFrame) and isinstance(_stat, pd.DataFrame) and not _spread.empty:
                        _current = _spread.iloc[-1].rename('spread').to_frame()
                        _stat_cols = ['mean', 'vol'] + (['ewm_vol'] if 'ewm_vol' in _stat.columns else [])
                        _current = _current.join(_stat[_stat_cols], how='inner')
                        _vol = pd.to_numeric(_current.get('ewm_vol'), errors='coerce') if 'ewm_vol' in _current.columns else None
                        _static_vol = pd.to_numeric(_current['vol'], errors='coerce')
                        _vol = _vol.fillna(_static_vol) if _vol is not None else _static_vol
                        _vol = _vol.replace(0, float('nan'))
                        _current['Zscore'] = (pd.to_numeric(_current['spread'], errors='coerce') - pd.to_numeric(_current['mean'], errors='coerce')) / _vol
                        _current['color'] = 'grey'
                        data_rt['BinarySpread'] = _current
        except Exception:
            pass

    if data_rt.get('SectorPCASpread') is None:
        try:
            ms = _load_misc_static()
            if isinstance(ms, Mapping):
                _pca = ms.get('PCASpread', {})
                if isinstance(_pca, dict):
                    _spread = _pca.get('Spread')
                    _stat = _pca.get('StatInfo')
                    if isinstance(_spread, pd.DataFrame) and isinstance(_stat, pd.DataFrame) and not _spread.empty:
                        _current = _spread.iloc[-1].rename('spread').to_frame()
                        _stat_cols = ['mean', 'vol'] + (['ewm_vol'] if 'ewm_vol' in _stat.columns else [])
                        _current = _current.join(_stat[_stat_cols], how='inner')
                        _vol = pd.to_numeric(_current.get('ewm_vol'), errors='coerce') if 'ewm_vol' in _current.columns else None
                        _static_vol = pd.to_numeric(_current['vol'], errors='coerce')
                        _vol = _vol.fillna(_static_vol) if _vol is not None else _static_vol
                        _vol = _vol.replace(0, float('nan'))
                        _current['Zscore'] = (pd.to_numeric(_current['spread'], errors='coerce') - pd.to_numeric(_current['mean'], errors='coerce')) / _vol
                        _current['color'] = 'grey'
                        # Rename '1.0Y'-style tenors to '1Y' to match RT format
                        _current.index = [re.sub(r'(-\d+)\.0(Y)$', r'\1\2', idx) for idx in _current.index]
                        data_rt['SectorPCASpread'] = _current
        except Exception:
            pass

    futspds = Utils.load_pickle_cached(os.path.join(DIR_INPUT,"futures-spdsrt.pkl"))
    if isinstance(futspds, Mapping):
        data_rt['NetBasis'] = futspds.get('NetBasis', None)
        data_rt['TermBasis'] = futspds.get('TermBasis', None)

    # Static/event spread types have no live RT feed; synthesize bar-chart rows
    # from the latest daily-batch pickle so the bar chart doesn't show
    # "Waiting for data".
    try:
        tenor_static = Utils.load_pickle_cached(os.path.join(DIR_INPUT, 'Tenor-spds.pkl'))
        if isinstance(tenor_static, Mapping) and 'TenorSpread' in tenor_static:
            _ts = tenor_static['TenorSpread']
            if isinstance(_ts, dict):
                _spread = _ts.get('Spread')
                _stat   = _ts.get('StatInfo')
                if (isinstance(_spread, pd.DataFrame) and not _spread.empty
                        and isinstance(_stat, pd.DataFrame) and not _stat.empty):
                    _current = _spread.iloc[-1].rename('spread').to_frame()
                    _stat_cols = ['mean', 'vol'] + (['ewm_vol'] if 'ewm_vol' in _stat.columns else [])
                    _current = _current.join(_stat[_stat_cols], how='inner')
                    # Prefer EWMA(span=60) vol (matches Spread Time Series chart's
                    # Z-score convention); fall back to static full-window vol.
                    _vol = pd.to_numeric(_current.get('ewm_vol'), errors='coerce') if 'ewm_vol' in _current.columns else None
                    _static_vol = pd.to_numeric(_current['vol'], errors='coerce')
                    _vol = _vol.fillna(_static_vol) if _vol is not None else _static_vol
                    _vol = _vol.replace(0, float('nan'))
                    _mean = pd.to_numeric(_current['mean'], errors='coerce')
                    _current['Zscore'] = (pd.to_numeric(_current['spread'], errors='coerce') - _mean) / _vol
                    _current['color'] = 'grey'
                    data_rt['TenorSpread'] = _current
    except Exception:
        pass

    try:
        newissue_static = Utils.load_pickle_cached(os.path.join(DIR_INPUT, 'BondNewIssue-spds.pkl'))
        if isinstance(newissue_static, Mapping) and 'BondNewIssue' in newissue_static:
            _ni = newissue_static['BondNewIssue']
            if isinstance(_ni, dict):
                _spread = _ni.get('Spread')
                _stat = _ni.get('StatInfo')
                if (_spread is not None and isinstance(_spread, pd.DataFrame) and not _spread.empty
                        and isinstance(_stat, pd.DataFrame) and not _stat.empty):
                    _current = _spread.iloc[-1].rename('spread').to_frame()
                    _mean_src = _stat['mean'] if 'mean' in _stat.columns else pd.Series(index=_stat.index, dtype=float)
                    _vol_src = _stat['vol'] if 'vol' in _stat.columns else pd.Series(index=_stat.index, dtype=float)
                    _current = _current.join(
                        pd.DataFrame({'mean': _mean_src, 'vol': _vol_src}),
                        how='left',
                    )
                    _current['spread'] = pd.to_numeric(_current['spread'], errors='coerce')
                    _current['mean'] = pd.to_numeric(_current['mean'], errors='coerce')
                    _current['vol'] = pd.to_numeric(_current['vol'], errors='coerce')

                    # BondNewIssue is event-driven; on short history windows mean/vol
                    # may be unavailable. Fall back to per-instrument history stats so
                    # bars still render instead of disappearing.
                    for _col in _current.index:
                        if pd.notna(_current.at[_col, 'mean']) and pd.notna(_current.at[_col, 'vol']) and _current.at[_col, 'vol'] != 0:
                            continue
                        if _col in _spread.columns:
                            _hist = pd.to_numeric(_spread[_col], errors='coerce').dropna()
                            if _hist.shape[0] >= 2:
                                _current.at[_col, 'mean'] = float(_hist.mean())
                                _current.at[_col, 'vol'] = float(_hist.std(ddof=1))
                            elif _hist.shape[0] == 1:
                                _current.at[_col, 'mean'] = float(_hist.iloc[-1])
                                _current.at[_col, 'vol'] = float('nan')

                    _vol = pd.to_numeric(_current['vol'], errors='coerce').replace(0, float('nan'))
                    _mean = pd.to_numeric(_current['mean'], errors='coerce')
                    _current['Zscore'] = (pd.to_numeric(_current['spread'], errors='coerce') - _mean) / _vol
                    _current['Zscore'] = pd.to_numeric(_current['Zscore'], errors='coerce').fillna(0.0)

                    # Drop invalid same-leg synthetic IDs, e.g. 260010.IB|260010.IB.
                    _idx = _current.index.to_series().astype(str)
                    _same_leg = _idx.str.extract(r'^[^:]+:[^:]+:([^|]+)\|(.+)$')
                    if _same_leg.shape[1] == 2:
                        _valid = (_same_leg[0] != _same_leg[1]).values
                        _current = _current.loc[_valid]

                    # If all z-scores are flat (common when only 1 observation exists
                    # per instrument), derive a cross-sectional z-score from current
                    # spread so bars remain visible and rankable.
                    if not _current.empty:
                        _z = pd.to_numeric(_current['Zscore'], errors='coerce').fillna(0.0)
                        _spr = pd.to_numeric(_current['spread'], errors='coerce')
                        if _z.abs().sum() == 0 and _spr.notna().sum() >= 2:
                            _spr_std = float(_spr.std(ddof=1))
                            if pd.notna(_spr_std) and _spr_std > 0:
                                _current['Zscore'] = (_spr - float(_spr.mean())) / _spr_std

                    # Issuer class comes from StatInfo for live cohorts; for
                    # historical episodes not in StatInfo, resolve it from the
                    # leg bond code so the label is still issuer-qualified.
                    _issuers = (_stat['issuer_class'].astype(str)
                                if 'issuer_class' in _stat.columns
                                else pd.Series(dtype=str))
                    _labels = []
                    for _i in _current.index:
                        _issuer = _issuers.get(_i)
                        if not _issuer or _issuer == 'nan':
                            _issuer = _newissue_issuer_from_ticker(_i)
                        _labels.append(_short_newissue_label(_i, _issuer))
                    _current['label'] = _labels
                    _current['color'] = 'grey'
                    data_rt['BondNewIssue'] = _current
    except Exception:
        pass

    out_dict = {}
    for key, value in data_rt.items():
        if isinstance(value, pd.DataFrame):
            out_dict[key] = value.to_dict()
        elif isinstance(value, dict):
            out_dict[key] = {
                k: (v.to_dict() if isinstance(v, pd.DataFrame) else v)
                for k, v in value.items()
            }
        else:
            out_dict[key] = value
    return json.dumps(out_dict, default=_json_default)
