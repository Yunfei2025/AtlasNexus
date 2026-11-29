# -*- coding: utf-8 -*-
"""Orchestration for the Factor tab's Train Model / Predict callback.

Split out of backtest_rfbt.py's train_factor_model_for_factor_tab, which was
~430 lines nested inside the single register_backtest_rfbt_callbacks
function. This module holds the branching train/predict logic as plain
functions; register.py wires it to the @app.callback and translates results
into Dash outputs."""

from __future__ import annotations

import os
from datetime import date as _date, datetime, timedelta

from dash import html

from settings.paths import DIR_INPUT

from ._rfbt_train_helpers import (
    _config_matches,
    _build_results_from_saved_artifact,
)
from ...data import THEME
from web.tabs.ui.components import status as ui_status


class NoModelForCurrentMonth(Exception):
    """Raised on Predict when no current-month model artifact exists yet."""

    def __init__(self, expected_key, stale_data_warning=None):
        self.expected_key = expected_key
        self.stale_data_warning = stale_data_warning


class SavedModelParamsMismatch(Exception):
    """Raised on Predict when the saved model's config != the UI's config."""


class FactorsNotInSavedModel(Exception):
    """Raised on Predict when selected factors are absent from the saved model."""

    def __init__(self, missing_factors):
        self.missing_factors = missing_factors


class NoResultsProduced(Exception):
    """Raised when the backtest/prediction produced no results at all."""


def maybe_refresh_factor_data():
    """Refreshing factor files can invoke external market-data work and
    block the Dash request long enough for the browser to abandon it.
    The saved current-month model remains immediately usable; opt in to
    the refresh (FI_REFRESH_FACTOR_DATA=1) when an interactive user
    explicitly needs it."""
    if os.environ.get("FI_REFRESH_FACTOR_DATA", "").strip().lower() not in {"1", "true", "yes", "on"}:
        return

    try:
        from multiasset.factor_backtest import update_factor_rates
        _, n_new = update_factor_rates(DIR_INPUT)
        if n_new:
            print(f"factor-rates.pkl: +{n_new} new day(s) appended before predict/train")
    except Exception as _ufr_exc:
        print(f"Warning: factor-rates incremental update failed: {_ufr_exc}")

    try:
        from multiasset.factor_backtest import update_factor_credit
        _, n_new_cr = update_factor_credit(DIR_INPUT)
        if n_new_cr:
            print(f"factor-credit.pkl: +{n_new_cr} new day(s) appended before predict/train")
    except Exception as _ufc_exc:
        print(f"Warning: factor-credit incremental update failed: {_ufc_exc}")


def factor_series_refresh_marker_path():
    """Return the cache marker written after a manual factor-series refresh."""
    return os.path.join(str(DIR_INPUT), '.factor-series-refreshed-at.txt')


def touch_factor_series_refresh_marker():
    """Create a fresh marker to suppress stale warnings after a manual update."""
    marker_path = factor_series_refresh_marker_path()
    with open(marker_path, 'w', encoding='utf-8') as fh:
        fh.write(datetime.utcnow().isoformat(timespec='seconds'))
    return marker_path


def _manual_factor_refresh_is_recent(max_age_hours: int = 24) -> bool:
    """Manual generation should clear stale alerts for a short window.

    This keeps the warning from lingering after the user has explicitly rebuilt
    the factor cache, while still warning again if the cache ages out without a
    fresh refresh.
    """
    marker_path = factor_series_refresh_marker_path()
    if not os.path.exists(marker_path):
        return False
    try:
        with open(marker_path, 'r', encoding='utf-8') as fh:
            ts_text = (fh.read() or '').strip()
        if not ts_text:
            return False
        refreshed_at = datetime.fromisoformat(ts_text)
        return datetime.utcnow() - refreshed_at < timedelta(hours=max_age_hours)
    except Exception:
        return False


def build_stale_data_warning():
    """Train/Predict only refresh factor-rates.pkl / factor-credit.pkl when
    FI_REFRESH_FACTOR_DATA is set — otherwise they train on whatever's
    cached, which can silently lag the raw market data by weeks and produce
    a model keyed to an earlier month than expected. Returns an html.Div
    warning, or None if the cache isn't stale (or its staleness can't be
    determined)."""
    try:
        if _manual_factor_refresh_is_recent():
            return None
        import pandas as _pd
        _rates_path = os.path.join(str(DIR_INPUT), 'factor-rates.pkl')
        if not os.path.exists(_rates_path):
            return None
        _last_date = None

        try:
            _rates_df = _pd.read_pickle(_rates_path)

            # Some cached files can carry a non-standard index representation.
            # Normalize to a clean DatetimeIndex before taking the latest date.
            _idx = _rates_df.index
            if isinstance(_idx, _pd.MultiIndex):
                _idx = _idx.get_level_values(0)
            _dt_idx = _pd.to_datetime(_idx, errors='coerce')
            _dt_idx = _dt_idx[~_pd.isna(_dt_idx)]
            if len(_dt_idx) > 0:
                _last_date = _dt_idx.max()
        except Exception:
            # Fallback for legacy/incompatible pickle payloads across pandas versions.
            _mtime = os.path.getmtime(_rates_path)
            _last_date = datetime.fromtimestamp(_mtime)

        if _last_date is None:
            return None

        _staleness_days = (_date.today() - _last_date.date()).days
        if _staleness_days <= 7:
            return None
        return html.Div([
            html.Div(
                ui_status("warn", f"factor-rates.pkl / factor-credit.pkl last updated "
                f"{_last_date.date().isoformat()} ({_staleness_days} days stale). "
                "Training now will produce a model keyed to that stale "
                "month, not the current month."),
                style={'marginBottom': '6px', 'fontWeight': '600'},
            ),
            html.Div(
                'Refresh first: click "Generate Factor Series" in Execution Center -> DataBACKFILL or run `python main.py update-data` in a terminal, '
                'or set FI_REFRESH_FACTOR_DATA=1 before starting the web app so '
                'Train Model refreshes the cache automatically.',
            ),
        ], style={
            'color': THEME['warning'], 'backgroundColor': 'rgba(240, 120, 40, 0.12)',
            'border': '1px solid rgba(240, 120, 40, 0.5)', 'borderRadius': '4px',
            'padding': '12px 14px', 'marginBottom': '12px', 'fontSize': '11px',
            'lineHeight': '1.5',
        })
    except Exception:
        return None


def collect_selected_factors(store_data) -> list:
    store_data = store_data or {}
    return list(dict.fromkeys(
        store_data.get('ir', []) +
        store_data.get('cr', []) +
        store_data.get('fx', []) +
        store_data.get('eq', []) +
        store_data.get('cmd', [])
    ))


def build_current_config(fm_train, fm_ic, fm_topn) -> dict:
    from multiasset.factor_model import FactorModelConfig as _FMCfgDefaults
    return {
        'train_months': int(fm_train or 12),
        'ic_threshold': float(fm_ic or 0.05),
        'top_n': int(fm_topn or 8),
        'sizing_mode': _FMCfgDefaults().sizing_mode,
        'position_smooth_window': 10,
    }


def run_predict(factors, current_cfg, end_date):
    """Predict action: load the current-month model artifact and predict
    from it. Returns (results, latest_artifact, persist_note, header_note).
    Raises NoModelForCurrentMonth / SavedModelParamsMismatch /
    FactorsNotInSavedModel on the same conditions the original inline
    callback returned early for."""
    from multiasset.factor_backtest import run_factor_backtest
    from multiasset.factor_model import load_current_month_model, current_month_model_key

    latest_artifact, latest_month_key = load_current_month_model()
    if not latest_artifact:
        raise NoModelForCurrentMonth(current_month_model_key())

    saved_cfg = latest_artifact.get('metadata', {}).get('config', {})
    if not _config_matches(saved_cfg, current_cfg):
        raise SavedModelParamsMismatch()
    # ── Split: factors with this month's full model vs not ──
    # A factor counts as covered only if the current month's file holds its full
    # multi-horizon ensemble (older files hold the 1-day model only and cannot
    # reproduce the backtest's positions).
    from multiasset.factor_model import has_horizon_models, build_live_factor_results
    covered_factors = [f for f in factors if has_horizon_models(latest_artifact.get(f))]
    missing_factors = [f for f in factors if f not in covered_factors]

    if missing_factors:
        raise FactorsNotInSavedModel(missing_factors)

    # Live positions = the backtest's positions: each saved monthly model predicts its
    # own month, then the shared sizing runs (multiasset.factor_model.build_live_factor_results).
    results, _live_info = build_live_factor_results(covered_factors)
    _stale = [f for f in covered_factors if not _live_info.get(f, {}).get('covers_latest')]
    if _stale:
        raise FactorsNotInSavedModel(_stale)
    active_artifact = latest_artifact  # passed to _build_top_drivers

    # (branch kept for legacy compatibility — missing_factors is always empty here now)
    if missing_factors:
        results_new, merged_artifact, _ = run_factor_backtest(
            factors=missing_factors,
            strategy='FactorModel',
            start_date=None,
            end_date=end_date,
            input_dir=DIR_INPUT,
            save=True,           # merges into existing .joblib on disk
            save_latest_only=True,
            **current_cfg,
        )
        results.update(results_new)
        if merged_artifact:
            # merged_artifact already contains old + new factors
            active_artifact = merged_artifact
            n_cached = len(covered_factors)
            n_new = len(missing_factors)
            persist_note = (
                f"saved model: {latest_month_key} · "
                f"{n_cached} from cache + {n_new} newly trained & merged"
            )
            header_note = (
                ui_status("info", f"{n_cached} factor(s) predicted from saved model · "
                f"{n_new} new factor(s) trained, saved & merged: "
                f"{', '.join(missing_factors)}")
            )
        else:
            persist_note = (
                f"saved model: {latest_month_key} · "
                f"warning: new factors may not have saved correctly"
            )
            header_note = (
                ui_status("info", f"Predicted from saved model; some new factors may be "
                f"missing (insufficient data or error).")
            )
    else:
        n_cached = len(covered_factors)
        persist_note = (
            f"saved model: {latest_month_key} · "
            f"all {n_cached} factor(s) from cache (no new factors)"
        )
        # latest_month_key = month-end of the TEST window (the month predicted),
        # not the training end. Training end comes from each horizon model's
        # 'data_through'.
        _thru = [
            hm.get('data_through')
            for f in covered_factors
            for hm in (latest_artifact.get(f, {}).get('horizon_models') or [])
            if hm.get('data_through')
        ]
        _train_txt = f"trained on data through {max(_thru)}" if _thru else "trained on prior months' data"
        _pred_month = f"{latest_month_key[:4]}-{latest_month_key[4:6]}"
        header_note = (
            ui_status("info", f"Predicted from saved model for {_pred_month} ({_train_txt}; "
            f"no retrain — all {n_cached} factors already trained).")
        )

    return results, active_artifact, persist_note, header_note


def run_train(factors, current_cfg, end_date):
    """Train action: retrain any factors not already covered by an
    up-to-date current-month model, reusing cached results for the rest.
    Returns (results, latest_artifact, persist_note, header_note)."""
    from multiasset.factor_backtest import run_factor_backtest
    from multiasset.factor_model import load_current_month_model

    existing_artifact, existing_month_key = load_current_month_model()
    if existing_artifact and _config_matches(
        existing_artifact.get('metadata', {}).get('config', {}), current_cfg
    ):
        from multiasset.factor_model import has_horizon_models
        artifact_factors = {k for k, v in existing_artifact.items()
                            if k != 'metadata' and has_horizon_models(v)}
        factors_to_train = [f for f in factors if f not in artifact_factors]
        cached_factors = [f for f in factors if f in artifact_factors]
    else:
        factors_to_train = factors
        cached_factors = []
        existing_artifact = None

    if factors_to_train:
        results_new, latest_artifact, _ = run_factor_backtest(
            factors=factors_to_train,
            strategy='FactorModel',
            start_date=None,
            end_date=end_date,
            input_dir=DIR_INPUT,
            save=True,
            save_latest_only=True,
            **current_cfg,
        )
    else:
        results_new, latest_artifact = {}, existing_artifact

    retrained_cached = []

    # Pull cached factor results from the saved artifact for display
    results = results_new.copy()
    if cached_factors and (latest_artifact or existing_artifact):
        art = latest_artifact or existing_artifact
        smooth_days = int(
            (art.get('metadata') or {}).get('config', {}).get('signal_smooth_days', 1)
        )
        from multiasset.factor_model import build_live_factor_results as _blfr
        cached_results, _ = _blfr(cached_factors)
        results.update(cached_results)

        # If a cached factor cannot be predicted from the saved artifact
        # (e.g. feature schema drift), retrain it now instead of returning
        # an empty result set to the UI.
        retrain_needed = [f for f in cached_factors if f not in cached_results]
        if retrain_needed:
            retry_results, retry_artifact, _ = run_factor_backtest(
                factors=retrain_needed,
                strategy='FactorModel',
                start_date=None,
                end_date=end_date,
                input_dir=DIR_INPUT,
                save=True,
                save_latest_only=True,
                **current_cfg,
            )
            if retry_results:
                results.update(retry_results)
                retrained_cached = list(retry_results.keys())
            if retry_artifact:
                latest_artifact = retry_artifact

    # Show every factor at its LIVE position (saved monthly models through the latest
    # data day), not the walk-forward's last row, which stops at the training cutoff.
    try:
        from multiasset.factor_model import build_live_factor_results as _blfr_all
        _live_all, _ = _blfr_all(factors)
        for _f, _df in _live_all.items():
            results[_f] = _df
    except Exception as _e:
        print(f"Warning: live rebuild after train failed ({_e}); showing walk-forward rows")

    mkey = (latest_artifact or {}).get('metadata', {}).get('train_end_date', '?')
    n_new = len(factors_to_train)
    n_cached = len(cached_factors)
    n_retrained = len(retrained_cached)
    if n_retrained:
        persist_note = (
            f"saved model: {mkey} · {n_retrained} cached factor(s) retrained due feature drift"
        )
        header_note = (
            ui_status("info", f"Retrained {n_retrained} cached factor(s) due feature drift "
            f"({', '.join(retrained_cached)}).")
        )
    elif n_cached and n_new:
        persist_note = (
            f"saved model: {mkey} · "
            f"{n_new} newly trained + {n_cached} from cache"
        )
        header_note = (
            ui_status("info", f"{n_new} factor(s) trained through {end_date} · "
            f"{n_cached} factor(s) loaded from saved model "
            f"({', '.join(cached_factors)})")
        )
    elif n_cached:
        persist_note = f"saved model: {mkey} · all {n_cached} factor(s) already trained (no retrain needed)"
        header_note = (
            ui_status("info", f"All {n_cached} selected factor(s) already exist in the saved model "
            f"({mkey}) — no retraining required.")
        )
    else:
        persist_note = f"saved model: {mkey}" if mkey != '?' else "model save not found"
        header_note = (
            ui_status("info", f"Model trained on data through {end_date} (month-start cutoff — "
            "no recent daily data used to avoid overfitting).")
        )

    return results, latest_artifact, persist_note, header_note


def _bucket_label(c):
    if c == 0:
        return 'Neutral'
    mag = abs(c)
    strength = 'Strong ' if mag >= 0.8 else ('' if mag >= 0.4 else 'Mild ')
    return f"{strength}{'Long' if c > 0 else 'Short'}"


def build_snapshot_records(factor_stats) -> list:
    """Build records for the Portfolio tab's factor-signals-snapshot-store.

    Uses 'last_position' (the actual backtest-held exposure), not
    'last_signal' (mere sign of that exposure). They only coincide
    under sizing_mode='discrete'; the live default is 'continuous',
    where signal is just sign(position) and collapses every factor
    to exactly -1/0/+1 — which silently discarded all conviction
    sizing here and made Factor Model Scaling apply the same coeff
    to a barely-positive and a maximally-positive signal alike.
    last_position already lives on the backtest's own leverage
    scale (continuous: [-max_leverage, max_leverage]; discrete: the
    quantised level itself), matching what Candidates displays.
    """
    snapshot_records = []
    for _f, _s in factor_stats.items():
        _z = _s.get('z_score', 0.0)
        _lp = _s.get('last_position', _s.get('last_signal', 0.0))
        _icir = _s.get('icir', 0.0)
        _scalar = -float(_lp) if _f.startswith('IRSL.') else float(_lp)
        # IRSL is displayed as steepener on the positive side; flip the
        # stored scalar so Factor Model Scaling keeps the same convention.
        _bucket = _bucket_label(_scalar)
        _conf = (abs(_icir) >= 0.5) and 1.0 or (abs(_icir) >= 0.25) and 0.5 or 0.2
        snapshot_records.append({
            'risk_factor': _f,
            'scalar': _scalar,
            'signal': float(_z),
            'bucket_label': _bucket,
            'confidence': _conf,
            'risk_budget': 0.0,
        })
    return snapshot_records


def build_status_message(action, factor_stats, persist_note) -> str:
    mean_icir = (sum(s['icir'] for s in factor_stats.values()) /
                 len(factor_stats)) if factor_stats else 0.0
    status_prefix = "Model predicted" if action == 'predict' else "Model trained"
    _data_dates = [
        s['last_data_date'] for s in factor_stats.values()
        if s.get('last_data_date') is not None
    ]
    data_date_note = ""
    if _data_dates:
        _latest_data_date = max(_data_dates)
        try:
            _latest_data_date_str = _latest_data_date.strftime('%Y%m%d')
        except AttributeError:
            _latest_data_date_str = str(_latest_data_date)
        data_date_note = f" · using data on {_latest_data_date_str}"
    return f"{status_prefix}{data_date_note} · {persist_note} · Mean ICIR: {mean_icir:.2f}"
