"""Thin interface for the pipeline layer to call futures analysis.

Every public function follows the signature ``(cfg, store) -> result``.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from engine.artifacts import ArtifactStore
    from engine.context import RunConfig

logger = logging.getLogger(__name__)


def calibrate(cfg: RunConfig, store: ArtifactStore) -> dict[str, Any] | None:
    """Run daily futures portfolio strategy analysis.

    Returns a JSON-serializable summary dict so ``engine.pipeline.eod`` can
    persist it as ``futures_result.json`` in the run dir. The web layer can
    then read this artifact via ``web.services.artifacts.load_step_result``
    instead of recomputing.

    Returns None on failure (pipeline continues best-effort).
    """
    logger.info("[futures] Starting daily analysis (asof=%s)", cfg.asof)
    try:
        from futures.daily.main import run_with_summary

        # Build a serializable summary for the run artifact (no full backtest for EOD).
        summary = run_with_summary()
        if summary:
            logger.info(
                "[futures] Summary built: symbol=%s period=%s→%s strategies=%s",
                summary.get("symbol"),
                summary.get("period_start"),
                summary.get("period_end"),
                list(summary.get("strategies", {}).keys()),
            )
            return {
                "asof": cfg.asof.isoformat(),
                "symbol": summary["symbol"],
                "period_start": summary["period_start"],
                "period_end": summary["period_end"],
                "strategies": summary["strategies"],
            }
        return None

    except Exception:
        logger.exception("[futures] Daily analysis failed")
        raise


def calibrate_desk_nights(cfg: RunConfig, store: ArtifactStore) -> dict[str, Any]:
    """Futures Desk night-history backfill: fetch any of the last 10 finished night sessions that are missing or
    cut short in ``live/night_history`` (the archive the live monitor only fills while it is running).

    A night + day Momentum approval needs a night on each of its 14 lookback dates; a night the monitor missed
    blanks its night bands and keeps it flat until the gap ages out. Nights already on file are skipped, so a
    repeat run costs nothing. Raises when Wind is disabled or a night failed, so the EOD step shows as failed."""
    from futures.backtest.live_bars import backfill_night

    res = backfill_night(days=10)
    logger.info("[futures desk] night backfill: fetched=%s skipped=%s errors=%s",
                res.get("fetched"), res.get("skipped"), res.get("errors"))
    if res.get("errors"):
        raise RuntimeError(f"night backfill incomplete: {res['errors']}")
    return {"asof": cfg.asof.isoformat(), **res}
